// 릴리스 빌드는 GUI 서브시스템으로 링크해 exe 실행 시 콘솔창이 뜨지
// 않게 한다(트레이 상주 앱). CLI 모드(--rotate-token 등)에서는 main
// 시작 시 부모 콘솔에 붙어 출력을 보여준다. 디버그 빌드는 콘솔 유지.
#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]

//! 냥손PC — Rust 트레이 MCP 서버
//! 설계: ../DESIGN.md, 이슈 forsys02/jarvis-phone#3
//! - 동일 네트워크 전용 + Bearer 토큰 인증. 기본 네트워크는 테일스케일
//!   (테일넷+루프백만), LAN 허용은 개인화/설정에서 명시 선택할 때만
//! - 소유자 전용 바인딩(owner_only): 개인화 오버레이에 바인딩된 테일넷
//!   출발지 IP(/32)만 도구 호출 가능. 토큰이 새도 그 기기가 아니면 403,
   //!   루프백·LAN·다른 테일넷 노드(구름이 VM 포함)도 막힌다. /health만
//!   루프백+바인딩 기기에서 허용(상태 확인용, 도구 아님)
//! - 공간 개인화 exe: 파일 끝 오버레이(NYPC1)에 네트워크·출발지 바인딩을
//!   심는다. 최초 설치 비밀번호는 없고, 첫 실행 토큰을 관제판에 한 번 등록한다
//! - 권한 등급: 읽기/쓰기, 위험(삭제 등)은 도구 자체가 없음
//! - 감사 로그, 일시정지 파일(PAUSED 존재 시 전체 거부)

use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU16, AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};
mod cua_addon;
mod dashboard;
mod iptime_pf;
mod temp_peers;

static ACTIVE_HTTP_PORT: AtomicU16 = AtomicU16::new(18790);
static SESSION_SEQ: AtomicU64 = AtomicU64::new(1);
static RELAY_URL_HISTORY: std::sync::Mutex<Vec<(u64, String)>> = std::sync::Mutex::new(Vec::new());
const AUDIT_MAX_BYTES: u64 = 2 * 1024 * 1024;
const MAX_SESSIONS: usize = 8;
const SESSION_IDLE_TIMEOUT_SECS: u64 = 1800;

static PAUSED: AtomicBool = AtomicBool::new(false);
static ALLOW_LAN: AtomicBool = AtomicBool::new(false);
static ALLOW_WRITE: AtomicBool = AtomicBool::new(true);
static OWNER_ONLY: AtomicBool = AtomicBool::new(false);
/// 현재 토큰 해시. 트레이/CLI 토큰 갱신이 실행 중에도 반영되게 공유한다.
static TOKEN_HASH: std::sync::Mutex<Option<String>> = std::sync::Mutex::new(None);
/// 다이렉트(8989 직접 HTTPS) 인증 성공 마지막 시각(epoch 초). 0=없음.
/// 다이렉트는 상시 연결이 아니라 요청 단위라, 최근 성공을 연결로 본다.
static LAST_DIRECT_OK: AtomicU64 = AtomicU64::new(0);
/// 테일스케일(18790 테일넷 출발지) 인증 성공 마지막 시각(epoch 초). 0=없음.
/// 다이렉트와 마찬가지로 요청 단위라 최근 성공을 연결로 본다.
static LAST_TAILSCALE_OK: AtomicU64 = AtomicU64::new(0);
/// 테일스케일 망 사용 가능 여부(자체 점검). 유휴 상태에서도 1순위
/// 경로를 유지 표시하기 위해 1분마다 확인한다(2026-12-29 지시).
static TAILSCALE_AVAILABLE: AtomicBool = AtomicBool::new(false);
const TAILSCALE_CHECK_SECS: u64 = 60;
/// 다이렉트/테일스케일 최근 성공으로 보는 시간(초). 지나면 릴레이/끊김 표시로 돌아간다.
const DIRECT_RECENT_SEC: u64 = 600;

/// 트레이 표시 상태: (상태 이름, 아이콘 RGBA, 툴팁 글자).
/// 다이렉트·테일스케일은 둘 다 최근 성공 기준이라, 더 최근에 성공한
/// 경로가 지금 작동 중인 모드로 표시된다(동률이면 다이렉트).
/// 우선순위: 최근 경로(다이렉트 파랑/테일스케일 보라) > 릴레이 연결(녹색) > 끊김(주황).
/// 다이렉트로 붙었는데 주황으로 남던 문제(2026-12-29 지적) 수정.
/// 테일스케일 모드 보라·글자 표시 추가(2026-12-29 지시).
fn tray_state(relay_connected: bool, last_direct_ok: u64, last_tailscale_ok: u64, now_sec: u64)
    -> (&'static str, [u8; 4], &'static str) {
    tray_state_avail(relay_connected, last_direct_ok, last_tailscale_ok, now_sec,
                     TAILSCALE_AVAILABLE.load(Ordering::Relaxed))
}

/// 우선순위(2026-12-29 지시): 1순위 테일스케일 > 2순위 다이렉트 > 최종 릴레이.
/// 테일스케일 망이 가능하면 접속이 없는 유휴 상태에서도 보라로 유지한다.
fn tray_state_avail(relay_connected: bool, last_direct_ok: u64, last_tailscale_ok: u64,
                    now_sec: u64, tailscale_available: bool)
    -> (&'static str, [u8; 4], &'static str) {
    let direct_recent = last_direct_ok > 0
        && now_sec.saturating_sub(last_direct_ok) <= DIRECT_RECENT_SEC;
    let tailscale_recent = last_tailscale_ok > 0
        && now_sec.saturating_sub(last_tailscale_ok) <= DIRECT_RECENT_SEC;
    if tailscale_available || tailscale_recent {
        ("tailscale", [0x9Bu8, 0x59, 0xB6, 0xFF], "냥손PC · 테일스케일 연결됨")
    } else if direct_recent {
        ("direct", [0x2Eu8, 0x86, 0xDE, 0xFF], "냥손PC · 다이렉트 연결됨")
    } else if relay_connected {
        ("relay", [0x2Eu8, 0xCC, 0x71, 0xFF], "냥손PC · 릴레이 연결됨")
    } else {
        ("disconnected", [0xE8u8, 0x8B, 0x3A, 0xFF], "냥손PC · 끊김")
    }
}

/// 트레이 메뉴 경과 시간 글자. 초 단위로 쓰면 메뉴가 열려 있는 동안
/// 2초마다 글자가 바뀌어 메뉴가 번쩍인다(2026-12-29 지적).
/// 분 단위 구간으로만 바꿔, 같은 구간에서는 글자가 그대로다.
fn tray_age_text(age_sec: u64) -> String {
    if age_sec < 60 { "1분 이내".to_string() }
    else { format!("{}분 전", age_sec / 60) }
}

#[derive(Clone)]
struct Config {
    bind: String,
    token_sha256: String,
    allow_write: bool,
    allow_lan: bool,
    network_mode: String,
    owner_only: bool,
    bound_peer_ips: Vec<String>,
    https_bound_peer_ips: Vec<String>,
    bound_label: String,
    direct_enabled: bool,
    upnp_enabled: bool,
    mobile_relay_enabled: bool,
    mobile_token_sha256: String,
    log_path: PathBuf,
    started: u64,
}

fn now() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

fn sha256_hex(s: &str) -> String {
    let mut h = Sha256::new();
    h.update(s.as_bytes());
    h.finalize().iter().map(|b| format!("{:02x}", b)).collect()
}

fn config_dir() -> PathBuf {
    if let Ok(d) = std::env::var("PC_NYANGSON_HOME") {
        return PathBuf::from(d);
    }
    #[cfg(windows)]
    {
        let base = std::env::var("APPDATA").unwrap_or_else(|_| ".".into());
        PathBuf::from(base).join("pc-nyangson")
    }
    #[cfg(not(windows))]
    {
        let base = std::env::var("HOME").unwrap_or_else(|_| ".".into());
        PathBuf::from(base).join(".pc-nyangson")
    }
}


/// 공간 개인화 오버레이: exe 끝에 [JSON][u32 LE 길이][magic 8바이트]로 붙는다.
/// 네트워크·출발지 바인딩 설정만 심는다. 최초 설치 비밀번호는 없으며,
/// 첫 실행 때 만든 토큰을 소유자가 관제판에 한 번 등록한다.
const OVERLAY_MAGIC: &[u8; 8] = b"NYPC1\0\0\0";

struct Overlay {
    network_mode: String,
    allow_lan: bool,
    expires_at: u64,
    owner_only: bool,
    bound_peer_ips: Vec<String>,
    bound_label: String,
}

/// 테일넷 주소인지: IPv4 100.64.0.0/10, IPv6 fd7a:115c:a1e0::/48.
fn is_tailnet_ip(ip: &std::net::IpAddr) -> bool {
    match ip {
        std::net::IpAddr::V4(v4) => {
            let o = v4.octets();
            o[0] == 100 && (64..=127).contains(&o[1])
        }
        std::net::IpAddr::V6(v6) => {
            let seg = v6.segments();
            seg[0] == 0xfd7a && seg[1] == 0x115c && seg[2] == 0xa1e0
        }
    }
}

/// 바인딩 IP 목록 정규화: 테일넷 주소만, 중복 제거, 최대 4개.
/// 형식이 틀리거나 테일넷 밖이면 그 항목은 버린다(바인딩을 약하게
/// 만드는 방향으로는 절대 해석하지 않는다 — 전부 버려지면 바인딩 없음이
/// 아니라 호출 쪽에서 owner_only와 함께 검사한다).
fn normalize_bound_ips(v: Option<&Value>) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    if let Some(arr) = v.and_then(|x| x.as_array()) {
        for item in arr.iter().take(16) {
            if let Some(text) = item.as_str() {
                if let Ok(ip) = text.trim().parse::<std::net::IpAddr>() {
                    if is_tailnet_ip(&ip) {
                        let norm = ip.to_string();
                        if !out.contains(&norm) { out.push(norm); }
                    }
                }
            }
            if out.len() >= 4 { break; }
        }
    }
    out
}

/// 8989(공개 HTTPS) 출발지 허용 목록 정규화: IP 또는 CIDR, 최대 8개.
/// 테일넷 바인딩과 분리한다. 공개 HTTPS에서는 출발지가 egress IP로
/// 보이므로 테일넷 IP와 다르다. 형식이 틀린 항목은 버린다.
fn normalize_https_bound_ips(v: Option<&Value>) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    if let Some(arr) = v.and_then(|x| x.as_array()) {
        for item in arr.iter().take(32) {
            if let Some(text) = item.as_str() {
                let t = text.trim();
                let ok = if let Some((addr, prefix)) = t.split_once('/') {
                    addr.parse::<std::net::IpAddr>().is_ok()
                        && prefix.parse::<u8>().map(|n| n <= 128).unwrap_or(false)
                } else {
                    t.parse::<std::net::IpAddr>().is_ok()
                };
                if ok && !out.contains(&t.to_string()) { out.push(t.to_string()); }
            }
            if out.len() >= 8 { break; }
        }
    }
    out
}

/// 8989 출발지 판정: 루프백, 허용 목록 정확 일치/CIDR 포함,
/// 또는 mTLS 클라이언트 인증서가 검증된 출발지만 허용.
/// 목록이 비어 있고 인증서도 없으면 전부 거부(fail-closed).
/// egress IP가 바뀌면 거부되며 https_bound_peer_ips 재등록이 필요하다.
fn https_peer_allowed(ip: &std::net::IpAddr, bound: &[String], client_cert_verified: bool) -> bool {
    if ip.is_loopback() || client_cert_verified { return true; }
    bound.iter().any(|entry| {
        if let Some((addr, prefix)) = entry.split_once('/') {
            let (Ok(net), Ok(bits)) = (addr.parse::<std::net::IpAddr>(), prefix.parse::<u8>()) else { return false };
            match (ip, &net) {
                (std::net::IpAddr::V4(a), std::net::IpAddr::V4(n)) if bits <= 32 => {
                    let mask = if bits == 0 { 0u32 } else { u32::MAX << (32 - bits) };
                    (u32::from(*a) & mask) == (u32::from(*n) & mask)
                }
                (std::net::IpAddr::V6(a), std::net::IpAddr::V6(n)) if bits <= 128 => {
                    let mask = if bits == 0 { 0u128 } else { u128::MAX << (128 - bits) };
                    (u128::from(*a) & mask) == (u128::from(*n) & mask)
                }
                _ => false,
            }
        } else {
            entry == &ip.to_string()
        }
    })
}

fn read_overlay() -> Option<Overlay> {
    let exe = std::env::current_exe().ok()?;
    let data = fs::read(exe).ok()?;
    if data.len() < 12 || &data[data.len() - 8..] != OVERLAY_MAGIC {
        return None;
    }
    let len_bytes: [u8; 4] = data[data.len() - 12..data.len() - 8].try_into().ok()?;
    let len = u32::from_le_bytes(len_bytes) as usize;
    if len == 0 || len > 8192 || data.len() < 12 + len {
        return None;
    }
    let payload = &data[data.len() - 12 - len..data.len() - 12];
    let v: Value = serde_json::from_slice(payload).ok()?;
    if v.get("v").and_then(|x| x.as_u64()) != Some(1) {
        return None;
    }
    let network_mode = v.get("network_mode").and_then(|x| x.as_str())
        .unwrap_or("tailscale").to_string();
    let bound_peer_ips = normalize_bound_ips(v.get("bound_peer_ips"));
    // 바인딩 IP가 있으면 소유자 전용이 강제된다. LAN과 양립 불가 —
    // LAN 출발지 신원은 믿을 수 없기 때문이다.
    let owner_only = !bound_peer_ips.is_empty()
        || v.get("owner_only").and_then(|x| x.as_bool()).unwrap_or(false);
    let allow_lan = !owner_only && (network_mode == "lan"
        || v.get("allow_lan").and_then(|x| x.as_bool()).unwrap_or(false));
    Some(Overlay {
        network_mode: if allow_lan { "lan".into() } else { "tailscale".into() },
        allow_lan,
        expires_at: v.get("expires_at").and_then(|x| x.as_u64()).unwrap_or(0),
        owner_only,
        bound_peer_ips,
        bound_label: v.get("bound_label").and_then(|x| x.as_str())
            .unwrap_or("").chars().take(64).collect(),
    })
}

fn digest_eq(a: &str, b: &str) -> bool {
    if a.len() != b.len() { return false; }
    a.bytes().zip(b.bytes()).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0
}

/// 개인화 exe 만료 확인. 비밀번호 확인은 없다.
fn overlay_not_expired(overlay: &Overlay) -> bool {
    if overlay.expires_at > 0 && now() > overlay.expires_at {
        eprintln!("[pc-nyangson] 개인화 exe가 만료됐어요. 공간에서 다시 받아주세요.");
        return false;
    }
    true
}

fn random_token() -> String {
    // CSPRNG(OS 난수) 32바이트. 시각·PID 기반 예측 가능 토큰 금지.
    let mut buf = [0u8; 32];
    getrandom::getrandom(&mut buf).expect("OS 난수 실패");
    buf.iter().map(|b| format!("{:02x}", b)).collect()
}

/// 토큰 갱신: 새 토큰을 만들어 해시만 config에 남기고 원문을 돌려준다.
/// 옛 토큰은 즉시 무효가 된다(실행 중 서버 포함).
fn rotate_token() -> String {
    let token = random_token();
    let hash = sha256_hex(&token);
    *TOKEN_HASH.lock().unwrap() = Some(hash.clone());
    let path = config_dir().join("config.json");
    if let Ok(text) = fs::read_to_string(&path) {
        if let Ok(mut v) = serde_json::from_str::<Value>(&text) {
            v["token_sha256"] = json!(hash);
            v["token_rotated_at"] = json!(now());
            let _ = fs::write(&path, v.to_string());
        }
    }
    // relay.json 자동 기록: 토큰은 exe가 직접 심는다. 사용자는 수정하지 않는다.
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let f = dir.join("relay.json");
            let mut v: Value = fs::read_to_string(&f).ok()
                .and_then(|s| serde_json::from_str(&s).ok()).unwrap_or(json!({}));
            v["token"] = json!(token);
            let _ = fs::write(&f, v.to_string());
        }
    }
    token
}

/// Windows 클립보드에 유니코드 텍스트를 복사한다.
/// 토큰 갱신 직후 관제판 [PC 토큰 등록] 칸에 바로 붙여넣을 수 있게
/// 하기 위한 것이다. 토큰을 명령행 인자·파일로 넘기지 않는다.
/// 다른 앱이 클립보드를 잠깐 잡고 있을 수 있어 짧게 재시도한다.
#[cfg(windows)]
fn copy_to_clipboard(text: &str) -> bool {
    use windows_sys::Win32::Foundation::GlobalFree;
    use windows_sys::Win32::System::DataExchange::{
        CloseClipboard, EmptyClipboard, OpenClipboard, SetClipboardData,
    };
    use windows_sys::Win32::System::Memory::{GlobalAlloc, GlobalLock, GlobalUnlock, GMEM_MOVEABLE};
    const CF_UNICODETEXT: u32 = 13;
    let wide: Vec<u16> = text.encode_utf16().chain(std::iter::once(0)).collect();
    unsafe {
        let mut opened = false;
        for _ in 0..10 {
            if OpenClipboard(std::ptr::null_mut()) != 0 {
                opened = true;
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        if !opened {
            return false;
        }
        let mut ok = false;
        if EmptyClipboard() != 0 {
            let handle = GlobalAlloc(GMEM_MOVEABLE, wide.len() * 2);
            if !handle.is_null() {
                let ptr = GlobalLock(handle) as *mut u16;
                if ptr.is_null() {
                    GlobalFree(handle);
                } else {
                    std::ptr::copy_nonoverlapping(wide.as_ptr(), ptr, wide.len());
                    GlobalUnlock(handle);
                    // 성공하면 메모리 소유권이 시스템으로 넘어가므로 해제하지 않는다.
                    if SetClipboardData(CF_UNICODETEXT, handle).is_null() {
                        GlobalFree(handle);
                    } else {
                        ok = true;
                    }
                }
            }
        }
        CloseClipboard();
        ok
    }
}

#[cfg(not(windows))]
fn copy_to_clipboard(_text: &str) -> bool {
    false
}

/// 새 토큰을 사용자에게 전달한다. 1순위는 클립보드 복사(관제판에
/// 붙여넣기), 실패하면 token-once.txt 폴백, 그것도 안 되면 콘솔 표시.
/// 복사·파일 전달에 성공하면 토큰 원문을 콘솔에 찍지 않는다.
/// 반환값은 클립보드 복사 성공 여부.
fn deliver_token(token: &str, label: &str) -> bool {
    if copy_to_clipboard(token) {
        // 옛 평문 파일이 남아 있으면 지운다(클립보드가 전달 경로다).
        let _ = fs::remove_file(config_dir().join("token-once.txt"));
        println!("[pc-nyangson] {} 토큰을 클립보드에 복사했어요. 관제판 [PC 토큰 등록] 칸에 붙여넣어 주세요.", label);
        return true;
    }
    let path = config_dir().join("token-once.txt");
    if fs::write(&path, format!("{}\n", token)).is_ok() {
        println!("[pc-nyangson] {} 클립보드 복사에 실패해 토큰을 {} 에 썼어요. 관제판에 등록한 뒤 이 파일을 지워주세요.", label, path.display());
    } else {
        println!("[pc-nyangson] {} 토큰 (한 번만 표시): {}", label, token);
    }
    false
}

/// 바탕화면 바로가기 생성 PowerShell 스크립트(순수 함수 — 테스트 대상).
/// 바탕화면 경로는 GetFolderPath('Desktop')로 얻어 OneDrive 리디렉션에도
/// 실제 바탕화면에 만든다. desktop_dir가 있으면 그 폴더를 쓴다(테스트용).
fn desktop_shortcut_script(target: &Path, desktop_dir: Option<&Path>) -> String {
    let esc = |p: &Path| p.to_string_lossy().replace('\'', "''");
    let desktop = match desktop_dir {
        Some(d) => format!("$desktop = '{}'", esc(d)),
        None => "$desktop = [Environment]::GetFolderPath('Desktop')".to_string(),
    };
    let workdir = target.parent().map(|p| esc(p)).unwrap_or_default();
    format!(
        "{}; $lnk = Join-Path $desktop '냥손PC.lnk'; \
         $ws = New-Object -ComObject WScript.Shell; \
         $s = $ws.CreateShortcut($lnk); \
         $s.TargetPath = '{}'; $s.WorkingDirectory = '{}'; \
         $s.Description = '냥손PC — 트레이 MCP 서버'; \
         $s.IconLocation = '{},0'; $s.Save(); Write-Output $lnk",
        desktop, esc(target), workdir, esc(target))
}

/// 바탕화면에 「냥손PC」 바로가기를 만든다. 반환값은 (바로가기 경로, 대상 exe).
/// 다운로드 폴더에서 실행한 경우를 대비해, exe를 먼저 안정된 설치 위치
/// (%LOCALAPPDATA%\pc-nyangson\)로 복사하고 바로가기는 그 복사본을 가리킨다.
/// 개인화 오버레이도 파일 복사로 그대로 따라간다. 이미 설치 위치에서
/// 실행 중이면 복사 없이 자기 자신을 가리킨다.
#[cfg(windows)]
fn create_desktop_shortcut() -> Result<(String, PathBuf), String> {
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let mut target = exe.clone();
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        let install_dir = PathBuf::from(local).join("pc-nyangson");
        let install_exe = install_dir.join("pc-nyangson.exe");
        if exe != install_exe {
            fs::create_dir_all(&install_dir).map_err(|e| e.to_string())?;
            match fs::copy(&exe, &install_exe) {
                Ok(_) => target = install_exe,
                // 설치본이 이미 실행 중이면 덮어쓰기가 잠겨 실패한다.
                // 그때는 기존 설치본을 그대로 가리켜 바로가기는 만든다.
                Err(_) if install_exe.exists() => target = install_exe,
                Err(e) => return Err(e.to_string()),
            }
        }
    }
    let desktop_override = std::env::var("PC_NYANGSON_DESKTOP_DIR")
        .ok().map(PathBuf::from);
    let out = ps(&desktop_shortcut_script(&target, desktop_override.as_deref()))?;
    if out["exit_code"].as_i64() != Some(0) {
        return Err(out["stderr"].as_str().unwrap_or("바로가기 생성 실패").to_string());
    }
    let lnk = out["stdout"].as_str().unwrap_or("").trim().to_string();
    if lnk.is_empty() {
        return Err("바로가기 경로를 확인하지 못했어요".into());
    }
    Ok((lnk, target))
}

#[cfg(not(windows))]
fn create_desktop_shortcut() -> Result<(String, PathBuf), String> {
    Err("바탕화면 바로가기는 Windows 전용".into())
}

/// 설정 파일 config.json: {"bind":"0.0.0.0:18790","token_sha256":"...","allow_write":true}
/// 토큰 평문은 저장하지 않는다. 최초 실행 시 토큰을 생성해 한 번만 출력하고 해시만 남긴다.
/// config.json 읽기: PowerShell Set-Content -Encoding utf8이 붙이는
/// BOM이 있으면 serde_json 파싱이 실패해 설정이 초기화(토큰 교체)되므로
/// BOM을 제거하고 읽는다.
fn read_config_text() -> String {
    fs::read_to_string(config_dir().join("config.json"))
        .unwrap_or_default().trim_start_matches('\u{feff}').to_string()
}

fn load_config() -> Config {
    let dir = config_dir();
    let _ = fs::create_dir_all(&dir);
    let path = dir.join("config.json");
    let mut bind = std::env::var("PC_NYANGSON_BIND").unwrap_or_else(|_| "0.0.0.0:18790".into());
    let mut allow_write = true;
    // 기본 네트워크는 테일스케일 전용. LAN은 명시 선택일 때만 연다.
    let mut network_mode = "tailscale".to_string();
    let mut allow_lan = false;
    let mut token_sha256 = String::new();
    let mut owner_only = false;
    let mut bound_peer_ips: Vec<String> = Vec::new();
    let mut https_bound_peer_ips: Vec<String> = Vec::new();
    let mut bound_label = String::new();
    let env_flag = |k: &str| std::env::var(k).map(|v| matches!(v.trim(), "1"|"true"|"yes"|"on")).unwrap_or(false);
    let mut direct_enabled = env_flag("PC_NYANGSON_DIRECT");
    let mut upnp_enabled = env_flag("PC_NYANGSON_UPNP");
    let mut mobile_relay_enabled = env_flag("PC_NYANGSON_MOBILE_RELAY");
    let mut mobile_token_sha256 = std::env::var("PC_NYANGSON_MOBILE_TOKEN")
        .ok().filter(|v| !v.is_empty()).map(|v| sha256_hex(&v)).unwrap_or_default();
    if let Ok(text) = fs::read_to_string(&path) {
        let text = text.trim_start_matches('\u{feff}');
        if let Ok(v) = serde_json::from_str::<Value>(text) {
            if let Some(b) = v.get("bind").and_then(|x| x.as_str()) { bind = b.into(); }
            if let Some(w) = v.get("allow_write").and_then(|x| x.as_bool()) { allow_write = w; }
            if let Some(m) = v.get("network_mode").and_then(|x| x.as_str()) {
                network_mode = if m == "lan" { "lan".into() } else { "tailscale".into() };
            }
            if let Some(w) = v.get("allow_lan").and_then(|x| x.as_bool()) { allow_lan = w; }
            if network_mode == "lan" { allow_lan = true; }
            if let Some(t) = v.get("token_sha256").and_then(|x| x.as_str()) { token_sha256 = t.into(); }
            bound_peer_ips = normalize_bound_ips(v.get("bound_peer_ips"));
            https_bound_peer_ips = normalize_https_bound_ips(v.get("https_bound_peer_ips"));
            owner_only = !bound_peer_ips.is_empty()
                || v.get("owner_only").and_then(|x| x.as_bool()).unwrap_or(false);
            if let Some(l) = v.get("bound_label").and_then(|x| x.as_str()) {
                bound_label = l.chars().take(64).collect();
            }
            if let Some(x) = v.get("direct_enabled").and_then(|x| x.as_bool()) { direct_enabled = x; }
            if let Some(x) = v.get("upnp_enabled").and_then(|x| x.as_bool()) { upnp_enabled = x; }
            if let Some(x) = v.get("mobile_relay_enabled").and_then(|x| x.as_bool()) { mobile_relay_enabled = x; }
            if mobile_token_sha256.is_empty() {
                if let Some(x) = v.get("mobile_token_sha256").and_then(|x| x.as_str()) {
                    if x.len() == 64 && x.bytes().all(|b| b.is_ascii_hexdigit()) { mobile_token_sha256 = x.into(); }
                }
            }
            if v.get("network_mode").and_then(|x| x.as_str()) == Some("direct") { direct_enabled = true; }
        }
    }
    if token_sha256.is_empty() {
        // 개인화 exe면 만료만 확인하고 바로 활성화한다. 네트워크 설정은
        // 오버레이 값(기본 테일스케일)을 따른다.
        if let Some(overlay) = read_overlay() {
            if !overlay_not_expired(&overlay) {
                std::process::exit(2);
            }
            network_mode = overlay.network_mode.clone();
            allow_lan = overlay.allow_lan;
            owner_only = overlay.owner_only;
            bound_peer_ips = overlay.bound_peer_ips.clone();
            bound_label = overlay.bound_label.clone();
            println!("[pc-nyangson] 개인화 설정 적용. 네트워크 모드: {}",
                     network_mode);
            if owner_only {
                println!("[pc-nyangson] 소유자 전용 바인딩: {:?} ({}) 에서만 도구 호출 가능",
                         bound_peer_ips, bound_label);
            }
        }
        // 최초 실행: 토큰 생성, 한 번만 표시
        let token = random_token();
        token_sha256 = sha256_hex(&token);
        // 최초 설치 때 바탕화면 바로가기를 바로 만든다. 어디에 다운됐는지
        // 몰라 못 찾는 일이 없게, 설치 위치 복사본을 가리킨다.
        // 실패해도 설치 자체는 계속한다(경고만 표시).
        let (shortcut_path, installed_exe) = match create_desktop_shortcut() {
            Ok((lnk, target)) => {
                println!("[pc-nyangson] 바탕화면 바로가기 생성: {} → {}",
                         lnk, target.display());
                (lnk, target.to_string_lossy().into_owned())
            }
            Err(e) => {
                eprintln!("[pc-nyangson] 바탕화면 바로가기 생성 실패(설치는 계속): {}", e);
                (String::new(), String::new())
            }
        };
        let cfg = json!({"bind": bind, "token_sha256": token_sha256, "allow_write": allow_write, "network_mode": network_mode, "allow_lan": allow_lan, "owner_only": owner_only, "bound_peer_ips": bound_peer_ips, "bound_label": bound_label, "activated_at": now(), "desktop_shortcut": shortcut_path, "installed_exe": installed_exe});
        let _ = fs::write(&path, cfg.to_string());
        deliver_token(&token, "최초 실행");
        println!("[pc-nyangson] 파일에는 해시만 저장됐습니다.");
    }
    if !token_sha256.is_empty() {
        // 이미 설치된 PC에 바인딩 개인화 exe를 다시 실행한 경우:
        // 바인딩을 적용하고 토큰을 교체한다. 새 토큰을 관제판에 다시
        // 한 번 등록해야 하며, 옛 토큰은 여기서 무효가 된다.
        if let Some(overlay) = read_overlay() {
            if overlay.owner_only
                && (overlay.bound_peer_ips != bound_peer_ips || !owner_only) {
                if !overlay_not_expired(&overlay) {
                    std::process::exit(2);
                }
                owner_only = true;
                bound_peer_ips = overlay.bound_peer_ips.clone();
                bound_label = overlay.bound_label.clone();
                network_mode = "tailscale".into();
                allow_lan = false;
                let token = random_token();
                token_sha256 = sha256_hex(&token);
                if let Ok(text) = fs::read_to_string(&path) {
                    if let Ok(mut v) = serde_json::from_str::<Value>(&text) {
                        v["token_sha256"] = json!(token_sha256);
                        v["network_mode"] = json!("tailscale");
                        v["allow_lan"] = json!(false);
                        v["owner_only"] = json!(true);
                        v["bound_peer_ips"] = json!(bound_peer_ips);
                        v["bound_label"] = json!(bound_label);
                        v["token_rotated_at"] = json!(now());
                        let _ = fs::write(&path, v.to_string());
                    }
                }
                println!("[pc-nyangson] 소유자 전용 바인딩 적용: {:?} ({})",
                         bound_peer_ips, bound_label);
                deliver_token(&token, "바인딩 적용 새");
            }
        }
    }
    if owner_only && !direct_enabled {
        // 바인딩 모드에서는 LAN을 어떤 설정으로도 열지 않는다.
        // direct는 사용자가 명시로 켠 경우에만 출발지 바인딩 대신
        // 토큰 인증으로 직접 서버를 연다(자동으로 켜지지 않는다).
        allow_lan = false;
        network_mode = "tailscale".into();
    }
    if direct_enabled { network_mode = "direct".into(); }
    if upnp_enabled { direct_enabled = true; network_mode = "direct".into(); }
    Config { bind, token_sha256, allow_write, allow_lan, network_mode,
             owner_only, bound_peer_ips, https_bound_peer_ips, bound_label,
             direct_enabled, upnp_enabled, mobile_relay_enabled, mobile_token_sha256,
             log_path: dir.join("audit.log"), started: now() }
}

fn audit(cfg: &Config, tool: &str, detail: &str, ok: bool) {
    // 2MB 초과 시 audit.log.1로 자동 로테이션(디스크 무한 증가 방지)
    if let Ok(md) = fs::metadata(&cfg.log_path) {
        if md.len() > AUDIT_MAX_BYTES {
            let rotated = cfg.log_path.with_extension("log.1");
            let _ = fs::remove_file(&rotated);
            let _ = fs::rename(&cfg.log_path, &rotated);
        }
    }
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&cfg.log_path) {
        let _ = writeln!(f, "{} tool={} ok={} {}", now(), tool, ok, detail.chars().take(200).collect::<String>());
    }
}

/// 민감 경로 보호 가드(DESIGN.md §3.4): 자기 토큰/키 파일, SSH/AWS/GPG/Kube 비밀키,
/// Android 키스토어, 브라우저 자격증명 DB를 파일 읽기·쓰기·검색 도구에서 기본 차단한다.
fn is_sensitive_path(path: &str) -> Option<&'static str> {
    let norm = path.replace('\\', "/").to_ascii_lowercase();
    if norm.contains("/pc-nyangson/relay.json")
        || norm.contains("/pc-nyangson/token-once.txt")
        || norm.contains("/pc-nyangson/config.json")
        || norm.contains("/pc-nyangson/tls-key.pem")
    {
        return Some("pc_nyangson_secret_file");
    }
    if norm.contains("/.ssh/id_")
        || norm.ends_with("/.ssh/config")
        || norm.contains("/.aws/credentials")
        || norm.contains("/.gnupg/")
        || norm.contains("/.kube/config")
        || norm.ends_with("/keystore-pass.txt")
        || norm.ends_with(".keystore")
        || norm.ends_with("release-signing-key.pem")
    {
        return Some("credential_or_key_file");
    }
    if (norm.contains("/google/chrome/user data/")
        || norm.contains("/microsoft/edge/user data/")
        || norm.contains("/naver/naver whale/user data/"))
        && (norm.ends_with("/login data")
            || norm.ends_with("/cookies")
            || norm.ends_with("/web data")
            || norm.ends_with("/local state"))
    {
        return Some("browser_credential_db");
    }
    None
}

/// open_url 스킴 검증: http/https 만 허용하고 제어문자·줄바꿈을 거부한다.
fn valid_open_url(url: &str) -> Result<String, String> {
    let u = url.trim();
    if u.is_empty()
        || u.len() > 4096
        || u.chars().any(|c| c.is_control() || c == '\'' || c == '"' || c == '`')
    {
        return Err("open_url_invalid_chars".into());
    }
    let low = u.to_ascii_lowercase();
    if !(low.starts_with("https://") || low.starts_with("http://")) {
        return Err("open_url_scheme_must_be_http_or_https".into());
    }
    Ok(u.to_string())
}

/// adb_shell 시리얼 형식 검증(명령 인젝션 방지).
fn valid_adb_serial(serial: &str) -> Result<String, String> {
    let s = serial.trim();
    if s.is_empty()
        || s.len() > 128
        || !s
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | ':' | '-'))
    {
        return Err("adb_serial_invalid".into());
    }
    Ok(s.to_string())
}

/// 공백·따옴표 기반 안전한 CLI 인자 분리기(셸을 거치지 않고 직접 args 전달).
fn split_cli_args(input: &str) -> Result<Vec<String>, String> {
    let mut args = Vec::new();
    let mut cur = String::new();
    let mut quote: Option<char> = None;
    let mut in_token = false;
    for ch in input.chars() {
        match quote {
            Some(q) if ch == q => {
                quote = None;
            }
            Some(_) => {
                cur.push(ch);
            }
            None if ch == '\'' || ch == '"' => {
                quote = Some(ch);
                in_token = true;
            }
            None if ch.is_whitespace() => {
                if in_token {
                    args.push(std::mem::take(&mut cur));
                    in_token = false;
                }
            }
            None => {
                cur.push(ch);
                in_token = true;
            }
        }
    }
    if quote.is_some() {
        return Err("unterminated_quote".into());
    }
    if in_token {
        args.push(cur);
    }
    Ok(args)
}

/// 타임아웃을 실제로 강제하는 명령 실행기(기본 60초, 최대 600초).
fn run_command_with_timeout(cmd_str: &str, timeout_sec: u64) -> Result<Value, String> {
    let limit = timeout_sec.clamp(1, 600);
    #[cfg(windows)]
    let mut c = {
        let mut c = Command::new("powershell");
        c.args(["-NoProfile", "-Command", cmd_str]);
        no_window(&mut c);
        c
    };
    #[cfg(not(windows))]
    let mut c = {
        let mut c = Command::new("sh");
        c.args(["-c", cmd_str]);
        c
    };
    let mut child = c
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| e.to_string())?;
    let stdout_pipe = child.stdout.take();
    let stderr_pipe = child.stderr.take();
    let t_out = std::thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(p) = stdout_pipe {
            let _ = p.take(24_000).read_to_end(&mut buf);
        }
        buf
    });
    let t_err = std::thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(p) = stderr_pipe {
            let _ = p.take(24_000).read_to_end(&mut buf);
        }
        buf
    });
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(limit);
    let status = loop {
        match child.try_wait() {
            Ok(Some(st)) => break Some(st),
            Ok(None) => {
                if std::time::Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    break None;
                }
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
            Err(e) => return Err(e.to_string()),
        }
    };
    let out_bytes = t_out.join().unwrap_or_default();
    let err_bytes = t_err.join().unwrap_or_default();
    let stdout = String::from_utf8_lossy(&out_bytes).into_owned();
    let stderr = String::from_utf8_lossy(&err_bytes).into_owned();
    match status {
        Some(st) => Ok(json!({
            "exit_code": st.code(),
            "stdout": stdout,
            "stderr": stderr,
            "timeout_sec": limit,
        })),
        None => Err(format!(
            "command_timeout: {}초 초과로 종료됨 (stdout={}, stderr={})",
            limit,
            stdout.chars().take(400).collect::<String>(),
            stderr.chars().take(400).collect::<String>()
        )),
    }
}

/// 릴레이 주소 플랩핑(120초 내 3회 이상 서로 다른 주소 교차 변경) 추적.
fn record_relay_url_change(url: &str) -> bool {
    let ts = now();
    let mut g = RELAY_URL_HISTORY.lock().unwrap();
    g.retain(|(t, _)| ts.saturating_sub(*t) <= 120);
    if g.last().map(|(_, u)| u.as_str()) != Some(url) {
        g.push((ts, url.to_string()));
    }
    g.len() >= 3
}

fn is_relay_flapping() -> bool {
    let ts = now();
    let mut g = RELAY_URL_HISTORY.lock().unwrap();
    g.retain(|(t, _)| ts.saturating_sub(*t) <= 120);
    g.len() >= 3
}

/// 도구 호출 출발지 허용 판정.
/// 바인딩이 있으면 바인딩된 테일넷 IP(/32)와 정확히 일치할 때만 허용 —
/// 루프백·LAN·다른 테일넷 노드는 토큰이 맞아도 거부된다.
/// 바인딩이 없으면 기존 규칙(테일넷 대역 또는 루프백, LAN은 명시 허용 시).
fn peer_allowed(ip: &std::net::IpAddr, allow_lan: bool, bound: &[String], owner_only: bool) -> bool {
    if bound.is_empty() && owner_only { return false; }
    if !bound.is_empty() {
        return bound.iter().any(|b| b == &ip.to_string());
    }
    match ip {
        std::net::IpAddr::V4(v4) => {
            let o = v4.octets();
            v4.is_loopback() || (o[0] == 100 && (64..=127).contains(&o[1]))
                || (allow_lan && v4.is_private())
        }
        std::net::IpAddr::V6(v6) => v6.is_loopback(),
    }
}

/// /health는 도구 호출이 아니라 상태 확인이라, 바인딩 모드에서도
/// 루프백(PC 본인 확인)과 바인딩 기기에서만 허용한다.
fn health_allowed(ip: &std::net::IpAddr, allow_lan: bool, bound: &[String], owner_only: bool) -> bool {
    ip.is_loopback() || peer_allowed(ip, allow_lan, bound, owner_only)
}

/// 직접 서버 모드 출발지 판정. direct를 명시로 켰을 때만 공인 IP를
/// 허용하고, 실제 인증은 Bearer 토큰 해시 대조가 담당한다.
fn peer_allowed_direct(ip: &std::net::IpAddr, allow_lan: bool, bound: &[String], direct: bool, owner_only: bool) -> bool {
    // direct는 공개 포트 리스닝 뜻일 뿐 출발지 검사를 풀지 않는다.
    let _ = direct;
    ip.is_loopback() || peer_allowed(ip, allow_lan, bound, owner_only)
}

const MANUAL_VERSION: &str = "2026-12-30.1";
const MANUAL: &str = include_str!("../../../docs/nyangson-pc-manual.md");
const INSTRUCTIONS: &str = "냥손PC에 접속했습니다. 작업 전에 get_manual 도구를 호출해 기초 매뉴얼을 정독하세요. PC 작업 폴더의 규칙 파일도 먼저 확인하세요: 1) 작업 폴더 루트의 포인터 문서(예: DOCS_SUMMARY.md)가 가리키는 요약 문서의 핵심 규칙과 최근 기록, 2) 실수 기록 문서(예: CMD_MISTAKES.md). 원본 규칙 문서(예: AGENTS.md)가 있으면 그 내용이 우선하고, 아카이브 문서는 검색으로만 꺼냅니다. 🔁 스크립트 재사용 규칙: 작업 전 반드시 script_find로 중앙 스크립트 DB(C:\\srt\\data\\scripts_registry.db)를 조회하고, 있으면 script_run으로 재사용·개선하며, 새 반복 스크립트는 scripts/reusable/<카테고리>/에 저장 후 script_register로 등록하세요(temp·루트 1회성 난립 금지). 토큰·비밀번호 같은 비밀값은 로그·채팅·파일에 남기지 마세요. 쓰기 도구 호출에는 ack_manual_version에 매뉴얼 버전을 함께 보내야 하며, 없으면 서버가 거부합니다. 구매·결제·삭제·송금·비밀번호 입력은 자동으로 실행하지 마세요. 폼 입력 속도 규칙: 폼은 관찰 1회로 칸 전부를 파악해 한 배치로 채우고, 칸마다 클릭·입력·관찰을 반복하지 마세요. 검증은 다 채운 뒤 1회만 하세요(실측 PC 등록폼 2.7초, 회원가입 10칸 4.7초). 결과는 실제 값으로 보고하세요.";

fn tool_list() -> Value {
    let t = |name: &str, desc: &str, props: Value, req: Value| {
        json!({"name": name, "description": desc,
               "inputSchema": {"type": "object", "properties": props, "required": req}})
    };
    json!({"tools": [
        t("get_manual", "기초 매뉴얼 전문과 manual_version을 반환한다(읽기 등급). 작업 전 반드시 먼저 호출하라. 쓰기 도구는 ack_manual_version에 이 버전을 함께 보내야 한다.", json!({}), json!([])),
        t("get_status", "서버 상태 조회: 버전, 업타임(초), 쓰기 허용 여부, 일시정지, 네트워크 모드, 바인딩 정보를 반환한다. 작업 시작 전 연결 확인용으로 먼저 호출하라.", json!({}), json!([])),
        t("view_file", "파일 내용을 텍스트로 읽는다(최대 200,000바이트까지, 초과분은 잘림). 바이너리 파일은 file_download를 써라.", json!({"file_path": {"type": "string", "description": "읽을 파일의 절대 경로"}}), json!(["file_path"])),
        t("list_dir", "폴더 목록을 이름·폴더 여부·크기와 함께 반환한다(최대 500개).", json!({"dir_path": {"type": "string", "description": "목록을 볼 폴더의 절대 경로"}}), json!(["dir_path"])),
        t("find_by_name", "이름에 패턴이 포함된 파일을 재귀 검색한다(최대 200개, 깊이 8, .git/node_modules/target 제외).", json!({"dir_path": {"type": "string", "description": "검색 시작 폴더"}, "pattern": {"type": "string", "description": "파일 이름에 포함될 문자열"}}), json!(["dir_path", "pattern"])),
        t("grep_search", "텍스트 내용을 재귀 검색해 파일·줄번호·줄 내용을 반환한다(최대 200건). 큰 폴더에서는 범위를 좁혀라.", json!({"dir_path": {"type": "string", "description": "검색 시작 폴더"}, "query": {"type": "string", "description": "찾을 문자열(정규식 아님)"}}), json!(["dir_path", "query"])),
        t("write_to_file", "파일을 쓴다(쓰기 등급). 기존 파일은 덮어쓰며 append 모드는 없다. 부모 폴더는 자동 생성된다. 덮어쓰기 전에 view_file로 기존 내용을 확인하라.", json!({"file_path": {"type": "string", "description": "쓸 파일의 절대 경로"}, "content": {"type": "string", "description": "파일 전체 내용"}}), json!(["file_path", "content"])),
        t("screenshot", "PC 화면을 PNG base64로 캡처한다(읽기 등급). 화면에 비밀값이 보일 수 있으니 공유에 주의하라.", json!({}), json!([])),
        t("pc_action", "PC 조작(쓰기 등급): monitor_off(모니터 끄기), volume_up/volume_down/volume_mute, media_play_pause/media_next/media_prev, lock(잠금).", json!({"action": {"type": "string", "description": "위 동작 중 하나"}}), json!(["action"])),
        t("file_download", "파일을 base64 청크로 내려받는다(읽기 등급). 기본 청크 512KB, offset을 늘려가며 이어받아라.", json!({"file_path": {"type": "string", "description": "받을 파일 경로"}, "offset": {"type": "integer", "description": "시작 위치(바이트, 기본 0)"}, "length": {"type": "integer", "description": "청크 크기(바이트, 기본 524288)"}}), json!(["file_path"])),
        t("file_upload", "파일을 base64 청크로 올린다(쓰기 등급). append=true면 이어 붙이고, false면 새로 쓴다. 큰 파일은 청크로 나눠라.", json!({"file_path": {"type": "string", "description": "저장할 파일 경로"}, "base64": {"type": "string", "description": "청크의 base64 문자열"}, "append": {"type": "boolean", "description": "true면 기존 파일 뒤에 붙임"}}), json!(["file_path", "base64"])),
        t("session_start", "상주 셸 세션을 시작한다(쓰기 등급). 반복 명령은 run_command보다 세션이 빠르다. 끝나면 session_close로 닫아라.", json!({}), json!([])),
        t("session_input", "세션에 입력을 보내고 wait_ms만큼 기다린 뒤 출력을 반환한다(쓰기 등급).", json!({"session_id": {"type": "string", "description": "session_start가 준 세션 ID"}, "input": {"type": "string", "description": "보낼 명령/입력"}, "wait_ms": {"type": "integer", "description": "출력 대기 시간(ms)"}}), json!(["session_id", "input"])),
        t("session_read", "세션의 누적 출력을 읽는다(읽기 등급).", json!({"session_id": {"type": "string", "description": "세션 ID"}}), json!(["session_id"])),
        t("session_close", "세션을 종료한다(쓰기 등급).", json!({"session_id": {"type": "string", "description": "세션 ID"}}), json!(["session_id"])),
        t("git", "git 명령 실행(쓰기 등급): status/diff/log/branch/show/add/commit/pull/push. 커밋 전 status로 다른 세션 변경이 섞이지 않았는지 확인하라.", json!({"dir_path": {"type": "string", "description": "저장소 폴더"}, "command": {"type": "string", "description": "git 뒤에 붙일 명령 문자열"}}), json!(["dir_path", "command"])),
        t("clipboard_get", "클립보드 텍스트를 읽는다(읽기 등급). 비밀값이 들어 있을 수 있으니 노출에 주의하라.", json!({}), json!([])),
        t("clipboard_set", "클립보드에 텍스트를 쓴다(쓰기 등급). 사용자의 기존 클립보드를 덮어쓴다.", json!({"text": {"type": "string", "description": "넣을 텍스트"}}), json!(["text"])),
        t("windows_list", "열린 창 목록(pid·제목)을 반환한다(읽기 등급).", json!({}), json!([])),
        t("window_focus", "pid의 창을 앞으로 가져온다(쓰기 등급).", json!({"pid": {"type": "integer", "description": "windows_list에서 확인한 pid"}}), json!(["pid"])),
        t("app_launch", "앱을 실행한다(쓰기 등급). 실행 파일 경로 또는 앱 이름을 준다.", json!({"target": {"type": "string", "description": "실행할 앱 경로/이름"}}), json!(["target"])),
        t("open_url", "기본 브라우저로 URL을 연다(쓰기 등급).", json!({"url": {"type": "string", "description": "열 URL"}}), json!(["url"])),
        t("volume_set", "시스템 볼륨을 0-100으로 지정한다(쓰기 등급).", json!({"percent": {"type": "integer", "description": "0부터 100 사이 정수"}}), json!(["percent"])),
        t("sleep_pc", "PC를 절전으로 보낸다(쓰기 등급). 진행 중인 작업이 끊기니 사용자 확인 후에만 써라.", json!({}), json!([])),
        t("system_status", "CPU·메모리·디스크 등 시스템 상태를 반환한다(읽기 등급).", json!({}), json!([])),
        t("recycle_status", "휴지통 상태(항목 수·크기)를 반환한다(읽기 등급). 비우기는 하지 않는다.", json!({}), json!([])),
        t("adb_devices", "ADB로 연결된 폰 목록을 반환한다(읽기 등급).", json!({}), json!([])),
        t("adb_shell", "폰에서 ADB 셸 명령을 실행한다(쓰기 등급). 삭제·설정 변경 명령은 사용자 승인 후에만.", json!({"serial": {"type": "string", "description": "adb_devices에서 확인한 시리얼"}, "command": {"type": "string", "description": "실행할 셸 명령"}}), json!(["serial", "command"])),
        t("pc_click", "화면 좌표를 마우스로 클릭한다(쓰기 등급). screenshot으로 좌표를 먼저 확인하라.", json!({"x": {"type": "integer", "description": "가로 좌표(px)"}, "y": {"type": "integer", "description": "세로 좌표(px)"}}), json!(["x", "y"])),
        t("pc_key", "키 입력을 보낸다(쓰기 등급, SendKeys 형식). 포커스된 창에 들어간다.", json!({"keys": {"type": "string", "description": "SendKeys 문자열"}}), json!(["keys"])),
        t("pc_type", "본문 전체 한 번에 입력 (쓰기). mode=paste(기본): 클립보드 복사 후 Ctrl+V 한 번, 이전 클립보드 복원. mode=type: 유니코드 키 이벤트를 한 번의 SendInput으로 전송. PowerShell을 띄우지 않음", json!({"text": {"type": "string", "description": "입력할 본문 전체"}, "mode": {"type": "string", "enum": ["paste", "type"], "description": "paste=클립보드 붙여넣기(기본), type=유니코드 키 이벤트"}, "restore_clipboard": {"type": "boolean", "description": "paste 후 이전 클립보드 복원 여부"}}), json!(["text"])),
        t("autostart_set", "로그인 시 자동시작을 켜거나 끈다(쓰기 등급).", json!({"enabled": {"type": "boolean", "description": "true면 켜기, false면 끄기"}}), json!(["enabled"])),
        t("relay_config_set", "릴레이 주소 자동 발견용 설정 기록(쓰기 등급): exe 옆 relay.json에 url(https만, 루프백 http 허용)을 병합 기록한다. token을 주면 exe 토큰 해시와 일치할 때만 함께 기록하고 불일치면 거부한다. token을 생략하면 기존 토큰을 유지한다. 릴레이가 주소 회전·토큰 등록 때 테일넷 RPC로 푸시하는 경로이며, 사용자는 relay.json을 직접 수정하지 않는다.", json!({"url": {"type": "string", "description": "현재 릴레이 공개 주소(https)"}, "token": {"type": "string", "description": "PC 토큰 원문(선택). 해시가 exe와 일치할 때만 기록됨"}}), json!(["url"])),
        t("cua_observe", "CUA 관찰(읽기 등급): 스크린샷+창 목록+manual_version을 한 번에 반환한다. 화면에 비밀값이 보일 수 있으니 공유에 주의하라.", json!({}), json!([])),
        t("cua_act", "CUA 실행(쓰기 등급): steps 배열(최대 50)로 pc_click/pc_type/pc_key/wait를 순차 실행하고. 폼은 관찰 1회로 칸 전부 파악해 이 한 배치로 채우고 칸마다 클릭·입력·관찰 반복 금지, 검증은 끝나고 1회 단계별 결과를 반환한다. 실패 단계에서 멈춘다.", json!({"steps": {"type": "array", "description": "action 필드를 가진 단계 객체 배열"}}), json!(["steps"])),
        t("bg_status", "병렬 작업 애드온(CUA Driver) 상태(읽기 등급): 고정 버전·설치 여부·경로·실행 중 여부. 드라이버는 네트워크 포트를 열지 않고 exe 자식 프로세스 stdio로만 붙는다.", json!({}), json!([])),
        t("bg_tools", "병렬 작업 애드온 도구 목록(읽기 등급): 드라이버를 띄워 버전 일치와 도구 이름들을 반환한다. 엑셀·브라우저 병렬 작업 전에 먼저 확인하라.", json!({}), json!([])),
        t("bg_call", "사용자 동작과 무관한 병렬 GUI 작업(쓰기 등급): 애드온 도구(click/type_text/set_value/launch_app/get_window_state/browser_cdp/run_steps 등)를 background로 강제 실행한다. 결과에 delivery_mode 실제값과 호출 전후 커서 좌표·포그라운드 창 불변 여부가 들어간다. foreground로 떨어지면 ok=false다. bring_to_front/clipboard_write는 allow_foreground=true 없이는 거부된다.", json!({"tool": {"type": "string", "description": "애드온 도구 이름 (bg_tools로 확인)"}, "arguments": {"type": "object", "description": "도구 인자 객체"}, "allow_foreground": {"type": "boolean", "description": "true면 foreground 허용(사용자 포커스를 뺏을 수 있음). 기본 false"}}), json!(["tool"])),
        t("run_command", "명령을 한 번 실행한다(쓰기 등급). Windows는 PowerShell, 그 외 sh. stdout/stderr는 각 24,000자까지 반환된다. 반복 실행은 session_start가 빠르다.", json!({"command": {"type": "string", "description": "실행할 명령"}, "timeout_sec": {"type": "integer", "description": "제한 시간(초)"}}), json!(["command"])),
        t("script_find", "중앙 스크립트 DB(C:\\srt\\data\\scripts_registry.db)에서 기존 재사용 스크립트를 검색한다(읽기 등급). 새 스크립트를 짜기 전에 반드시 먼저 호출해 동일/유사 스크립트·경로·사용법·안전가드·최근 함정을 확인하라.", json!({"query": {"type": "string", "description": "검색 키워드(한글/영문/파일명/태그, 비우면 카테고리 통계+주요 목록)"}, "category": {"type": "string", "description": "hosting|deploy|showcase|browser_pc|phone_onecue|media_srt|ops_util"}, "status": {"type": "string", "description": "active(기본)|all"}, "limit": {"type": "integer", "description": "최대 반환 건수(기본 15)"}}), json!([])),
        t("script_register", "재사용 스크립트를 중앙 스크립트 DB에 등록/업데이트한다(쓰기 등급). 버전·sha256·변경이력과 JSON/MD 카탈로그 미러를 자동 갱신하며 시크릿 하드코딩을 차단한다.", json!({"id": {"type": "string", "description": "고유 식별자(소문자/언더스코어)"}, "name": {"type": "string", "description": "제목"}, "category": {"type": "string", "description": "hosting|deploy|showcase|browser_pc|phone_onecue|media_srt|ops_util"}, "file_path": {"type": "string", "description": "스크립트 경로"}, "summary": {"type": "string", "description": "한 줄 설명"}, "usage_cmd": {"type": "string", "description": "실행 커맨드 예시"}, "tags": {"type": "string", "description": "쉼표 구분 검색 태그"}, "safety_guard": {"type": "string", "description": "주의사항·안전 가드"}, "related_docs": {"type": "string", "description": "관련 .md/쇼케이스 문서"}, "change_note": {"type": "string", "description": "변경 사유"}, "status": {"type": "string", "description": "active|draft|deprecated|merged"}, "author_ai": {"type": "string", "description": "작성 AI 이름"}}), json!(["id", "name", "category", "file_path"])),
        t("script_run", "중앙 스크립트 DB에 등록된 스크립트를 id로 실행하고 결과·소요시간·함정(trap_found)을 자동 기록한다(쓰기 등급). dry_run=true로 실행 전 점검 가능.", json!({"id": {"type": "string", "description": "등록된 스크립트 ID"}, "args": {"description": "CLI 인자(문자열 또는 문자열 배열)"}, "timeout_sec": {"type": "integer", "description": "제한 시간(초, 기본 120)"}, "dry_run": {"type": "boolean", "description": "true면 실행 없이 명령·가드·드리프트만 확인"}, "ai_client": {"type": "string", "description": "호출 AI 식별자"}, "note": {"type": "string", "description": "실행 메모"}, "trap_found": {"type": "string", "description": "실행 중 발견한 함정 메모"}}), json!(["id"])),
    ]})
}

fn is_write_tool(name: &str) -> bool {
    matches!(name, "write_to_file" | "run_command" | "pc_action" | "file_upload" | "session_start" | "session_input" | "session_close" | "git" | "clipboard_set" | "window_focus" | "app_launch" | "open_url" | "volume_set" | "sleep_pc" | "adb_shell" | "pc_click" | "pc_key" | "pc_type" | "autostart_set" | "cua_act" | "bg_call" | "relay_config_set" | "script_register" | "script_run")
}

fn call_tool(cfg: &Config, name: &str, args: &Value) -> Result<Value, String> {
    call_tool_with_access(cfg, name, args, false)
}

fn call_tool_with_access(cfg: &Config, name: &str, args: &Value, read_only_grant: bool) -> Result<Value, String> {
    if PAUSED.load(Ordering::Relaxed) {
        return Err("paused: 트레이에서 일시정지 상태".into());
    }
    if read_only_grant && is_write_tool(name) {
        return Err("temp_peer_read_only: 임시 허용은 읽기 전용이에요".into());
    }
    if is_write_tool(name)
        && args.get("ack_manual_version").and_then(|v| v.as_str()) != Some(MANUAL_VERSION) {
        return Err(format!("manual_ack_required: 먼저 get_manual로 최신 기초 매뉴얼을 확인하고 ack_manual_version={} 을 보내세요", MANUAL_VERSION));
    }
    if is_write_tool(name) && !ALLOW_WRITE.load(Ordering::Relaxed) {
        return Err("write_disabled: 쓰기 등급 꺼짐".into());
    }
    let s = |k: &str| args.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string();
    match name {
        "cua_observe" => Ok(json!({
            "screenshot": call_tool(cfg, "screenshot", &json!({})).unwrap_or(json!(null)),
            "windows": call_tool(cfg, "windows_list", &json!({})).unwrap_or(json!(null)),
            "manual_version": MANUAL_VERSION,
        })),
        "cua_act" => {
            let steps = args.get("steps").and_then(|v| v.as_array()).cloned().unwrap_or_default();
            if steps.len() > 50 { return Err("cua_act_too_many_steps".into()); }
            let mut results = Vec::new();
            for step in &steps {
                let action = step.get("action").and_then(|v| v.as_str()).unwrap_or("");
                if action == "wait" {
                    let ms = step.get("ms").and_then(|v| v.as_u64()).unwrap_or(500).min(10000);
                    std::thread::sleep(std::time::Duration::from_millis(ms));
                    results.push(json!({"action": "wait", "ok": true, "ms": ms}));
                    continue;
                }
                if !matches!(action, "pc_click" | "pc_type" | "pc_key") {
                    return Err(format!("cua_act_bad_action: {}", action));
                }
                let mut sub = step.clone();
                if let Some(obj) = sub.as_object_mut() {
                    obj.insert("ack_manual_version".into(), json!(MANUAL_VERSION));
                }
                match call_tool(cfg, action, &sub) {
                    Ok(v) => results.push(json!({"action": action, "ok": true, "result": v})),
                    Err(e) => { results.push(json!({"action": action, "ok": false, "error": e})); break; }
                }
            }
            Ok(json!({"steps": results}))
        }
        "bg_status" => Ok(cua_addon::status()),
        "bg_tools" => cua_addon::tools(),
        "bg_call" => cua_addon::call(
            &s("tool"),
            args.get("arguments").cloned().unwrap_or(json!({})),
            args.get("allow_foreground").and_then(|v| v.as_bool()).unwrap_or(false)),
        "get_manual" => {
            // 지정 파일(기본 c:\agents.md)이 있으면 그 내용을, 없으면 내장 매뉴얼을 쓴다.
            let path = std::env::var("PC_NYANGSON_MANUAL_PATH")
                .unwrap_or_else(|_| "c:\\agents.md".to_string());
            match fs::read_to_string(&path) {
                Ok(text) if !text.trim().is_empty() =>
                    Ok(json!({"manual_version": MANUAL_VERSION, "manual": text,
                              "manual_source": path})),
                _ => Ok(json!({"manual_version": MANUAL_VERSION, "manual": MANUAL,
                               "manual_source": "embedded"})),
            }
        }
        "get_status" => Ok(json!({
            "name": "pc-nyangson", "version": env!("CARGO_PKG_VERSION"),
            "uptime_sec": now() - cfg.started, "allow_write": ALLOW_WRITE.load(Ordering::Relaxed),
            "paused": PAUSED.load(Ordering::Relaxed), "allow_lan": ALLOW_LAN.load(Ordering::Relaxed),
            "network_mode": cfg.network_mode,
            "owner_only": cfg.owner_only, "bound_peer_ips": cfg.bound_peer_ips,
            "https_bound_peer_ips": cfg.https_bound_peer_ips,
            "bound_label": cfg.bound_label, "manual_version": MANUAL_VERSION,
            "direct_enabled": cfg.direct_enabled, "upnp_enabled": cfg.upnp_enabled,
            "upnp": upnp_status_json(),
            "mobile_relay_enabled": cfg.mobile_relay_enabled,
            "mobile": mobile_status_json(),
            "relay_connected": RELAY_CONNECTED.load(Ordering::Relaxed),
            "relay_url_set": relay_url_status().0,
            "relay_token_set": relay_url_status().1,
            "relay_config_source": relay_url_status().2,
            "tray_state": tray_state(RELAY_CONNECTED.load(Ordering::Relaxed),
                LAST_DIRECT_OK.load(Ordering::Relaxed),
                LAST_TAILSCALE_OK.load(Ordering::Relaxed), now()).0,
            "direct_recent": tray_state(RELAY_CONNECTED.load(Ordering::Relaxed),
                LAST_DIRECT_OK.load(Ordering::Relaxed),
                LAST_TAILSCALE_OK.load(Ordering::Relaxed), now()).0 == "direct",
            "last_direct_age_sec": match LAST_DIRECT_OK.load(Ordering::Relaxed) {
                0 => Value::Null, t => json!(now().saturating_sub(t)) },
            "tailscale_recent": tray_state(RELAY_CONNECTED.load(Ordering::Relaxed),
                LAST_DIRECT_OK.load(Ordering::Relaxed),
                LAST_TAILSCALE_OK.load(Ordering::Relaxed), now()).0 == "tailscale",
            "last_tailscale_age_sec": match LAST_TAILSCALE_OK.load(Ordering::Relaxed) {
                0 => Value::Null, t => json!(now().saturating_sub(t)) },
            "tailscale_available": TAILSCALE_AVAILABLE.load(Ordering::Relaxed),
            "path_priority": ["tailscale", "direct", "relay"],
            "https_enabled": HTTPS_LISTENING.load(Ordering::Relaxed),
            "https_port": ACTIVE_HTTPS_PORT.load(Ordering::Relaxed),
            "http_port": ACTIVE_HTTP_PORT.load(Ordering::Relaxed),
            "relay_flapping": is_relay_flapping(),
            "sensitive_guard": true,
            "temp_peer_count": temp_peers::active_count(now()),
            "port_check": external_port_check_cached(),
            "bg_addon": cua_addon::status(),
        })),
        "relay_config_set" => {
            let token_arg = args.get("token");
            let token = match token_arg {
                None | Some(Value::Null) => None,
                Some(Value::String(t)) if !t.is_empty() => Some(t.as_str()),
                Some(_) => return Err("relay_token_format".into()),
            };
            let expected = TOKEN_HASH.lock().unwrap().clone()
                .unwrap_or_else(|| cfg.token_sha256.clone());
            let path = relay_config_path()
                .ok_or_else(|| "relay_config_path_unknown".to_string())?;
            merge_relay_config(&path, &s("url"), token, &expected)
        }
        "view_file" => {
            let p = s("file_path");
            if let Some(reason) = is_sensitive_path(&p) {
                return Err(format!("sensitive_path_blocked: {}", reason));
            }
            let data = fs::read(&p).map_err(|e| e.to_string())?;
            let text = String::from_utf8_lossy(&data[..data.len().min(200_000)]).into_owned();
            Ok(json!({"file_path": p, "bytes": data.len(), "content": text}))
        }
        "list_dir" => {
            let p = s("dir_path");
            let mut entries = Vec::new();
            for e in fs::read_dir(&p).map_err(|e| e.to_string())?.flatten() {
                let md = e.metadata().ok();
                entries.push(json!({
                    "name": e.file_name().to_string_lossy(),
                    "is_dir": md.as_ref().map(|m| m.is_dir()).unwrap_or(false),
                    "bytes": md.map(|m| m.len()).unwrap_or(0),
                }));
                if entries.len() >= 500 { break; }
            }
            Ok(json!({"dir_path": p, "entries": entries}))
        }
        "find_by_name" => {
            let mut out = Vec::new();
            walk(Path::new(&s("dir_path")), 0, &mut |path| {
                if out.len() < 200 && path.file_name().map(|n| n.to_string_lossy().contains(&s("pattern"))).unwrap_or(false) {
                    out.push(path.to_string_lossy().into_owned());
                }
            });
            Ok(json!({"matches": out}))
        }
        "grep_search" => {
            let q = s("query");
            let mut out = Vec::new();
            walk(Path::new(&s("dir_path")), 0, &mut |path| {
                if out.len() >= 200 { return; }
                let p_str = path.to_string_lossy();
                if is_sensitive_path(&p_str).is_some() { return; }
                if let Ok(text) = fs::read_to_string(path) {
                    for (i, line) in text.lines().enumerate() {
                        if line.contains(&q) {
                            out.push(json!({"file": p_str.as_ref(), "line": i + 1,
                                            "text": line.chars().take(200).collect::<String>()}));
                            if out.len() >= 200 { break; }
                        }
                    }
                }
            });
            Ok(json!({"matches": out}))
        }
        "write_to_file" => {
            let p = s("file_path");
            if let Some(reason) = is_sensitive_path(&p) {
                return Err(format!("sensitive_path_blocked: {}", reason));
            }
            if let Some(parent) = Path::new(&p).parent() { let _ = fs::create_dir_all(parent); }
            fs::write(&p, s("content")).map_err(|e| e.to_string())?;
            let mut out = json!({"file_path": p, "ok": true});
            let low = p.replace('\\', "/").to_lowercase();
            let base = Path::new(&p).file_name().map(|x| x.to_string_lossy().to_lowercase()).unwrap_or_default();
            if low.ends_with(".py") && (low.contains("/temp/") || base.starts_with('_')) {
                out["reuse_hint"] = json!("반복 업무 스크립트라면 temp/1회성 대신 script_find로 기존 등록 스크립트를 확인하고, 신규라면 scripts/reusable/<카테고리>/에 저장 후 script_register로 DB에 등록하세요.");
            }
            Ok(out)
        }
        "screenshot" => screenshot(),
        "pc_action" => pc_action(&s("action")),
        "run_command" => {
            let cmd = s("command");
            let timeout_sec = args.get("timeout_sec").and_then(|v| v.as_u64()).unwrap_or(60);
            run_command_with_timeout(&cmd, timeout_sec)
        }
        _ => extra_tool(name, args),
    }
}

fn walk(dir: &Path, depth: usize, f: &mut dyn FnMut(&Path)) {
    if depth > 8 { return; }
    if let Ok(rd) = fs::read_dir(dir) {
        for e in rd.flatten() {
            let p = e.path();
            let name = e.file_name().to_string_lossy().into_owned();
            if name == ".git" || name == "node_modules" || name == "target" { continue; }
            if p.is_dir() { walk(&p, depth + 1, f); } else { f(&p); }
        }
    }
}

fn handle_rpc(cfg: &Config, req: &Value, peer: &str) -> Value {
    handle_rpc_with_access(cfg, req, peer, false)
}

fn handle_rpc_with_access(cfg: &Config, req: &Value, peer: &str, read_only_grant: bool) -> Value {
    let id = req.get("id").cloned().unwrap_or(Value::Null);
    let method = req.get("method").and_then(|v| v.as_str()).unwrap_or("");
    let result = match method {
        "initialize" => json!({
            "protocolVersion": "2025-03-26",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "pc-nyangson", "version": env!("CARGO_PKG_VERSION")},
            "instructions": INSTRUCTIONS,
        }),
        "tools/list" => tool_list(),
        "tools/call" => {
            let params = req.get("params").cloned().unwrap_or(json!({}));
            let name = params.get("name").and_then(|v| v.as_str()).unwrap_or("");
            let args = params.get("arguments").cloned().unwrap_or(json!({}));
            match call_tool_with_access(cfg, name, &args, read_only_grant) {
                Ok(v) => { audit(cfg, name, &format!("peer={} {}", peer, redact_args_for_audit(&args)), true);
                           json!({"content": [{"type": "text", "text": v.to_string()}], "isError": false}) }
                Err(e) => { audit(cfg, name, &format!("peer={} {}", peer, e), false);
                            json!({"content": [{"type": "text", "text": e}], "isError": true}) }
            }
        }
        "ping" => json!({}),
        _ => return json!({"jsonrpc": "2.0", "id": id,
                           "error": {"code": -32601, "message": format!("method_not_found: {}", method)}}),
    };
    json!({"jsonrpc": "2.0", "id": id, "result": result})
}

/// 기본 포트 후보. 사람이 설정하지 않아도 되게, 점유돼 있으면 다음 후보로 자동 이동한다.
/// 실제 열린 포트는 runtime.json에 기록해 공간 앱·뮤즈가 읽어갈 수 있게 한다.
const PORT_CANDIDATES: [u16; 3] = [18790, 18791, 18792];

static RELAY_CONNECTED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
static SEEN_IDS: std::sync::Mutex<Option<std::collections::HashSet<String>>> = std::sync::Mutex::new(None);

/// exe 옆 relay.json 경로. 릴레이 주소·토큰은 사용자가 직접 수정하지
/// 않고, 릴레이가 relay_config_set 도구로 푸시하거나 토큰 갱신 때
/// exe가 직접 심는다.
fn relay_config_path() -> Option<PathBuf> {
    std::env::current_exe().ok()
        .and_then(|e| e.parent().map(|d| d.join("relay.json")))
}

/// 릴레이 주소 검증·정규화. https만 허용하고 http는 루프백만 허용한다
/// (로컬 테스트용). 자격 정보(userinfo)·쿼리·프래그먼트·공백은 거부해
/// 가짜 릴레이로 토큰이 새는 표면을 줄인다.
fn valid_relay_url(url: &str) -> Option<String> {
    let url = url.trim().trim_end_matches('/');
    if url.is_empty() || url.len() > 2048
        || url.chars().any(|c| c.is_whitespace() || c.is_control())
        || url.contains('?') || url.contains('#') {
        return None;
    }
    let (scheme, rest) = url.split_once("://")?;
    if scheme != "https" && scheme != "http" { return None; }
    let authority = rest.split('/').next().unwrap_or("");
    if authority.is_empty() || authority.contains('@') { return None; }
    let host = if let Some(stripped) = authority.strip_prefix('[') {
        stripped.split(']').next().unwrap_or("")
    } else {
        authority.rsplit_once(':').map(|(h, _)| h).unwrap_or(authority)
    };
    if host.is_empty()
        || !host.chars().all(|c| c.is_ascii_alphanumeric()
            || matches!(c, '.' | '-' | '_' | ':')) {
        return None;
    }
    if scheme == "http"
        && !matches!(host, "localhost" | "127.0.0.1" | "::1") {
        return None;
    }
    Some(url.to_string())
}

struct RelayConfig {
    url: String,
    token: String,
    source: &'static str,
}

fn read_relay_file() -> Value {
    relay_config_path()
        .and_then(|f| std::fs::read_to_string(f).ok())
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or(json!({}))
}

/// 지금 유효한 릴레이 설정(환경변수 우선, 없으면 relay.json).
/// 주소·토큰이 둘 다 있고 주소가 유효할 때만 Some이다.
fn read_relay_config() -> Option<RelayConfig> {
    let file_cfg = read_relay_file();
    let env_url = std::env::var("PC_NYANGSON_RELAY_URL").ok()
        .filter(|v| !v.trim().is_empty());
    let (raw_url, source) = match &env_url {
        Some(u) => (u.clone(), "env"),
        None => (file_cfg.get("url").and_then(|v| v.as_str())
            .unwrap_or("").to_string(), "relay_json"),
    };
    let url = valid_relay_url(&raw_url)?;
    let token = std::env::var("PC_NYANGSON_RELAY_TOKEN").ok()
        .filter(|v| !v.is_empty())
        .or_else(|| file_cfg.get("token").and_then(|v| v.as_str())
            .map(|s| s.to_string()))
        .unwrap_or_default();
    if token.is_empty() { return None; }
    Some(RelayConfig { url, token, source })
}

/// get_status용 비밀 아닌 값: (url 설정 여부, token 설정 여부, 출처).
fn relay_url_status() -> (bool, bool, &'static str) {
    let file_cfg = read_relay_file();
    let env_url = std::env::var("PC_NYANGSON_RELAY_URL").ok()
        .filter(|v| !v.trim().is_empty());
    let (raw_url, source) = match &env_url {
        Some(u) => (u.clone(), "env"),
        None => (file_cfg.get("url").and_then(|v| v.as_str())
            .unwrap_or("").to_string(), "relay_json"),
    };
    let url_set = valid_relay_url(&raw_url).is_some();
    let token_set = std::env::var("PC_NYANGSON_RELAY_TOKEN")
        .map(|v| !v.is_empty()).unwrap_or(false)
        || file_cfg.get("token").and_then(|v| v.as_str())
            .map(|t| !t.is_empty()).unwrap_or(false);
    (url_set, token_set, if url_set { source } else { "none" })
}

/// relay.json 병합 기록. token을 주면 해시가 exe 토큰 해시와 일치할
/// 때만 기록하고, 불일치면 아무것도 쓰지 않고 거부한다. token을
/// 생략하면 기존 토큰을 유지한다. 토큰 원문은 반환값·오류에 넣지 않는다.
fn merge_relay_config(path: &Path, url: &str, token: Option<&str>,
                      expected_token_sha256: &str)
    -> Result<Value, String> {
    let url = valid_relay_url(url)
        .ok_or_else(|| "relay_url_must_be_https".to_string())?;
    if let Some(t) = token {
        if expected_token_sha256.is_empty()
            || !digest_eq(&sha256_hex(t), expected_token_sha256) {
            return Err("relay_token_mismatch".into());
        }
    }
    let existing_text = fs::read_to_string(path).ok();
    let mut v: Value = match &existing_text {
        Some(text) => match serde_json::from_str::<Value>(
            text.trim_start_matches('\u{feff}')) {
            Ok(v) if v.is_object() => v,
            _ if token.is_some() => json!({}),
            _ => return Err("relay_config_corrupt".into()),
        },
        None => json!({}),
    };
    v["url"] = json!(url);
    if let Some(t) = token {
        v["token"] = json!(t);
    }
    v["updated_at"] = json!(now());
    let token_set = v.get("token").and_then(|x| x.as_str())
        .map(|t| !t.is_empty()).unwrap_or(false);
    // 임시 파일에 쓰고 교체해, 쓰는 도중 폴 루프가 반쪽 JSON을
    // 읽는 창을 없앤다. 교체가 안 되면 직접 쓰기로 폴백한다.
    let tmp = path.with_extension(format!("json.tmp-{}", std::process::id()));
    fs::write(&tmp, v.to_string()).map_err(|e| e.to_string())?;
    if fs::rename(&tmp, path).is_err() {
        let _ = fs::remove_file(&tmp);
        fs::write(path, v.to_string()).map_err(|e| e.to_string())?;
    }
    let flapping = record_relay_url_change(&url);
    Ok(json!({"ok": true, "relay_url": url, "relay_url_set": true,
              "relay_token_set": token_set,
              "relay_flapping": flapping,
              "relay_config_source": "relay_json"}))
}

/// 감사 로그용 인자 가리기: token/password/secret 계열 키 값은
/// 재귀적으로 가린다. relay_config_set 토큰이 audit.log에 남지 않게 한다.
fn redact_args_for_audit(args: &Value) -> Value {
    match args {
        Value::Object(map) => {
            let mut out = serde_json::Map::new();
            for (k, v) in map {
                let lower = k.to_ascii_lowercase();
                if lower.contains("token") || lower.contains("password")
                    || lower.contains("secret") {
                    out.insert(k.clone(), json!("<redacted>"));
                } else {
                    out.insert(k.clone(), redact_args_for_audit(v));
                }
            }
            Value::Object(out)
        }
        Value::Array(items) => Value::Array(
            items.iter().map(redact_args_for_audit).collect()),
        other => other.clone(),
    }
}

/// 릴레이 미접속 시 설정 재확인 간격(초). 접속 중에는 체크를
/// 건너뛴다(2026-12-29 사용자 지시: 5초는 심했다).
const RELAY_RECHECK_SECS: u64 = 60;

fn relay_poll_loop(cfg: Config) {
    // 모바일처럼 릴레이에 붙는다: PC가 먼저 나가서 명령을 받아온다.
    // 같은 네트워크가 아니어도 되고, PC 포트를 열지 않는다.
    // 설정이 없어도 종료하지 않는다: 미접속일 때만 relay.json/env를
    // 1분마다 다시 읽어, 릴레이가 relay_config_set으로 주소·토큰을
    // 푸시하면 재시작 없이 붙는다. 이미 접속 중이면 설정 체크를
    // 건너뛰고, SSE가 끊긴 뒤 재연결 전에 설정을 다시 읽는다.
    let mut last_logged_url = String::new();
    loop {
        let Some(rc) = read_relay_config() else {
            RELAY_CONNECTED.store(false, Ordering::Relaxed);
            std::thread::sleep(std::time::Duration::from_secs(RELAY_RECHECK_SECS));
            continue;
        };
        if rc.url != last_logged_url {
            println!("[pc-nyangson] relay poll: {} ({})", rc.url, rc.source);
            last_logged_url = rc.url.clone();
        }
        let next = ureq::get(&format!("{}/pc/stream", rc.url))
            .set("Authorization", &format!("Bearer {}", rc.token))
            .timeout(std::time::Duration::from_secs(3600)).call();
        match next {
            Ok(resp) => {
                RELAY_CONNECTED.store(true, Ordering::Relaxed);
                {
                    use std::io::BufRead;
                    let reader = std::io::BufReader::new(resp.into_reader());
                    for line in reader.lines() {
                        let line = match line { Ok(l) => l, Err(_) => break };
                        // 접속 중에는 설정 체크를 건너뛴다. 주소 회전은
                        // SSE가 끊긴 뒤 재연결 전 재확인에서 반영된다.
                        if line.is_empty() || line.starts_with(':') {
                            continue;
                        }
                        let Some(data) = line.strip_prefix("data: ") else { continue };
                        let Ok(task_v) = serde_json::from_str::<Value>(data) else { continue };
                        let task_v2 = task_v.clone();
                        let cfg2 = cfg.clone();
                        let relay2 = rc.url.clone();
                        let token2 = rc.token.clone();
                        std::thread::spawn(move || {
                        let task = &task_v2;
                        let cfg = &cfg2;
                        let relay = &relay2;
                        let token = &token2;
                        {
                        let id = task.get("id").and_then(|x| x.as_str()).unwrap_or("").to_string();
                        let tool = task.get("tool").and_then(|x| x.as_str()).unwrap_or("").to_string();
                        let args = task.get("arguments").cloned().unwrap_or(json!({}));
                        let dup = {
                            let mut g = SEEN_IDS.lock().unwrap();
                            let set = g.get_or_insert_with(Default::default);
                            !set.insert(id.clone())
                        };
                        let result = if dup {
                            json!({"ok": true, "result": {"duplicate": true, "id": id}})
                        } else { match call_tool(&cfg, &tool, &args) {
                            Ok(r) => {
                                audit(cfg, &tool, &format!("peer=relay {}",
                                    redact_args_for_audit(&args)), true);
                                json!({"ok": true, "result": r})
                            }
                            Err(e) => {
                                audit(cfg, &tool, &format!("peer=relay {}", e), false);
                                json!({"ok": false, "error": e})
                            }
                        } };
                        let _ = ureq::post(&format!("{}/pc/result", relay))
                            .set("Authorization", &format!("Bearer {}", token))
                            .send_json(json!({"id": id, "result": result}));
                        }
                        });
                    }
                }
                RELAY_CONNECTED.store(false, Ordering::Relaxed);
                std::thread::sleep(std::time::Duration::from_secs(RELAY_RECHECK_SECS));
            }
            Err(_) => {
                RELAY_CONNECTED.store(false, Ordering::Relaxed);
                std::thread::sleep(std::time::Duration::from_secs(RELAY_RECHECK_SECS));
            }
        }
    }
}

/// HTTPS(TLS) 직접 서버 포트. 뮤즈 VM 프록시는 https만 통과시키므로
/// MCP 서버처럼 https로 통신한다. 자체 서명 인증서는 최초 실행 시
/// 자동 생성해 config 폴더에 보관한다(개인키는 출력·공유 금지).
const HTTPS_PORT: u16 = 8989;
static HTTPS_LISTENING: AtomicBool = AtomicBool::new(false);

fn tls_cert_pems() -> Result<(String, String), String> {
    let dir = config_dir();
    let _ = fs::create_dir_all(&dir);
    // 실제 인증서(예: *.byus.net 와일드카드)가 있으면 우선 쓴다.
    // 프록시가 자체 서명을 거부하는 환경 대응. 경로는 config.json의
    // tls_cert_path/tls_key_path 또는 환경변수로 지정한다.
    let cfg_text = fs::read_to_string(dir.join("config.json")).unwrap_or_default();
    let cfg_v: Value = serde_json::from_str(&cfg_text).unwrap_or(json!({}));
    let ext_cert = std::env::var("PC_NYANGSON_TLS_CERT").ok()
        .or_else(|| cfg_v.get("tls_cert_path").and_then(|v| v.as_str()).map(|v| v.to_string()));
    let ext_key = std::env::var("PC_NYANGSON_TLS_KEY").ok()
        .or_else(|| cfg_v.get("tls_key_path").and_then(|v| v.as_str()).map(|v| v.to_string()));
    if let (Some(cp), Some(kp)) = (ext_cert, ext_key) {
        if let (Ok(cert), Ok(key)) = (fs::read_to_string(&cp), fs::read_to_string(&kp)) {
            if cert.contains("BEGIN CERTIFICATE") && key.contains("PRIVATE KEY") {
                println!("[pc-nyangson] HTTPS 실제 인증서 사용");
                return Ok((cert, key));
            }
        }
        eprintln!("[pc-nyangson] HTTPS 지정 인증서를 읽지 못해 자체 서명으로 대체");
    }
    let cert_path = dir.join("tls-cert.pem");
    let key_path = dir.join("tls-key.pem");
    if let (Ok(cert), Ok(key)) = (fs::read_to_string(&cert_path), fs::read_to_string(&key_path)) {
        if cert.contains("BEGIN CERTIFICATE") && key.contains("PRIVATE KEY") {
            return Ok((cert, key));
        }
    }
    let names = vec![
        "mcp.byus.net".to_string(), "jarvis.byus.net".to_string(),
        "localhost".to_string(), "127.0.0.1".to_string(),
    ];
    let generated = rcgen::generate_simple_self_signed(names)
        .map_err(|e| format!("tls_cert_gen: {}", e))?;
    let cert_pem = generated.cert.pem();
    let key_pem = generated.key_pair.serialize_pem();
    fs::write(&cert_path, &cert_pem).map_err(|e| e.to_string())?;
    fs::write(&key_path, &key_pem).map_err(|e| e.to_string())?;
    println!("[pc-nyangson] HTTPS 자체 서명 인증서 자동 생성 완료");
    Ok((cert_pem, key_pem))
}

fn https_serve(cfg: Config) {
    if matches!(std::env::var("PC_NYANGSON_HTTPS").as_deref(), Ok("0") | Ok("false") | Ok("off")) {
        return;
    }
    let port: u16 = std::env::var("PC_NYANGSON_HTTPS_PORT").ok()
        .and_then(|v| v.parse().ok()).unwrap_or(HTTPS_PORT);
    let (cert_pem, key_pem) = match tls_cert_pems() {
        Ok(v) => v,
        Err(e) => { eprintln!("[pc-nyangson] HTTPS 인증서 실패: {}", e); return; }
    };
    let certs: Vec<rustls::pki_types::CertificateDer<'static>> = match rustls_pemfile::certs(&mut cert_pem.as_bytes()).collect::<Result<Vec<_>, _>>() {
        Ok(v) if !v.is_empty() => v,
        _ => { eprintln!("[pc-nyangson] HTTPS 인증서 파싱 실패"); return; }
    };
    let key = match rustls_pemfile::private_key(&mut key_pem.as_bytes()) {
        Ok(Some(k)) => k,
        _ => { eprintln!("[pc-nyangson] HTTPS 개인키 파싱 실패"); return; }
    };
    // 출발지 바인딩: config의 tls_client_ca_path가 있으면 그 CA로 서명된
    // 클라이언트 인증서(척척이 전용)를 가진 출발지만 TLS가 성립한다.
    // 토큰만으로는 외부에서 통과할 수 없다.
    let client_ca = std::env::var("PC_NYANGSON_TLS_CLIENT_CA").ok().or_else(|| {
        let cfg_text = read_config_text();
        let cfg_v: Value = serde_json::from_str(&cfg_text).unwrap_or(json!({}));
        cfg_v.get("tls_client_ca_path").and_then(|v| v.as_str()).map(|v| v.to_string())
    });
    let builder = rustls::ServerConfig::builder();
    let builder = match client_ca.and_then(|path| fs::read_to_string(path).ok()) {
        Some(ca_pem) => {
            let mut roots = rustls::RootCertStore::empty();
            let mut ok = false;
            for cert in rustls_pemfile::certs(&mut ca_pem.as_bytes()).flatten() {
                if roots.add(cert).is_ok() { ok = true; }
            }
            if ok {
                match rustls::server::WebPkiClientVerifier::builder(std::sync::Arc::new(roots)).allow_unauthenticated().build() {
                    Ok(verifier) => { println!("[pc-nyangson] HTTPS 출발지 바인딩: 클라이언트 인증서 또는 허용 IP 필수 (없으면 403)"); builder.with_client_cert_verifier(verifier) }
                    Err(e) => { eprintln!("[pc-nyangson] 클라이언트 인증 설정 실패: {}", e); return; }
                }
            } else { eprintln!("[pc-nyangson] 클라이언트 CA 파싱 실패"); return; }
        }
        None => builder.with_no_client_auth(),
    };
    let tls_cfg = match builder.with_single_cert(certs, key) {
        Ok(v) => std::sync::Arc::new(v),
        Err(e) => { eprintln!("[pc-nyangson] HTTPS 설정 실패: {}", e); return; }
    };
    let fallback_count: u16 = std::env::var("PC_NYANGSON_HTTPS_FALLBACK_COUNT").ok()
        .and_then(|v| v.parse().ok()).unwrap_or(10);
    let lease_sec: u32 = std::env::var("PC_NYANGSON_UPNP_LEASE_SEC").ok()
        .and_then(|v| v.parse().ok()).unwrap_or(3600);
    let (listener, active_port) = match bind_https_with_upnp_fallback(port, fallback_count, cfg.upnp_enabled, lease_sec) {
        Ok(v) => v,
        Err(e) => { eprintln!("[pc-nyangson] HTTPS 포트 할당 실패: {}", e); return; }
    };
    ACTIVE_HTTPS_PORT.store(active_port, Ordering::Relaxed);
    HTTPS_LISTENING.store(true, Ordering::Relaxed);
    println!("[pc-nyangson] HTTPS listening on 0.0.0.0:{}", active_port);
    if cfg.upnp_enabled {
        std::thread::spawn(move || upnp_renew_loop(active_port));
    }
    for stream in listener.incoming() {
        let Ok(tcp) = stream else { continue };
        let peer = tcp.peer_addr().map(|a| a.ip().to_string()).unwrap_or_else(|_| "unknown".into());
        let cfg2 = cfg.clone();
        let tls2 = tls_cfg.clone();
        std::thread::spawn(move || https_handle(cfg2, tls2, tcp, peer));
    }
}

fn hmac_sha256_hex(key: &str, msg: &str) -> String {
    let mut k = key.as_bytes().to_vec();
    if k.len() > 64 { let h = Sha256::digest(&k); k = h.to_vec(); }
    k.resize(64, 0);
    let ipad: Vec<u8> = k.iter().map(|b| b ^ 0x36).collect();
    let opad: Vec<u8> = k.iter().map(|b| b ^ 0x5c).collect();
    let mut inner = Sha256::new(); inner.update(&ipad); inner.update(msg.as_bytes());
    let ih = inner.finalize();
    let mut outer = Sha256::new(); outer.update(&opad); outer.update(&ih);
    outer.finalize().iter().map(|b| format!("{:02x}", b)).collect()
}

fn origin_ok(header: &str, body: &str) -> bool {
    // 출발지 바인딩: 척척이만 아는 origin secret으로 서명한 요청만 통과.
    // 프록시가 클라이언트 인증서를 전달하지 못해 서명 헤더로 바인딩한다.
    let cfg_text = read_config_text();
    let cfg_v: Value = serde_json::from_str(&cfg_text).unwrap_or(json!({}));
    let Some(secret) = cfg_v.get("origin_secret").and_then(|v| v.as_str()).filter(|v| !v.is_empty()) else { return false };
    let Some((ts, sig)) = header.split_once(':') else { return false };
    let Ok(ts) = ts.parse::<u64>() else { return false };
    if now().abs_diff(ts) > 300 { return false; }
    digest_eq(&hmac_sha256_hex(secret, &format!("{}.{}", ts, body)), sig)
}

/// HTTP keep-alive 판정(순수 함수, 테스트 대상).
/// 응답 직후 서버가 먼저 FIN으로 닫으면 프록시/NAT 구간에서 응답
/// 데이터가 유실돼 빈응답(curl 52)이 간헐 발생했다(2026-12-29 실측:
/// 로컬·LAN·헤어핀 20/20, 프록시 경유 health 약 60%·tools/list 1/8).
/// 클라이언트가 닫을 때까지 연결을 유지하는 것이 기본이다.
fn https_keep_alive(http_version: &str, connection_header: &str) -> bool {
    let conn = connection_header.to_ascii_lowercase();
    if conn.split(',').any(|t| t.trim() == "close") {
        return false;
    }
    if http_version.eq_ignore_ascii_case("HTTP/1.0") {
        return conn.split(',').any(|t| t.trim() == "keep-alive");
    }
    true
}

fn https_handle(cfg: Config, tls_cfg: std::sync::Arc<rustls::ServerConfig>,
                tcp: std::net::TcpStream, peer: String) {
    let _ = tcp.set_nodelay(true);
    let _ = tcp.set_read_timeout(Some(std::time::Duration::from_secs(30)));
    let Ok(conn) = rustls::ServerConnection::new(tls_cfg) else { return };
    let mut stream = rustls::StreamOwned::new(conn, tcp);
    let mut buf: Vec<u8> = Vec::new();
    let mut chunk = [0u8; 8192];
    // keep-alive: 클라이언트가 닫거나 Connection: close를 보낼 때까지
    // 같은 연결에서 요청을 계속 받는다. 유휴 20초면 서버가 닫는다.
    for request_no in 0..100 {
        if request_no > 0 {
            let _ = stream.sock.set_read_timeout(
                Some(std::time::Duration::from_secs(20)));
        }
        let header_end = loop {
            if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") { break pos + 4; }
            if buf.len() > 65536 { return; }
            match stream.read(&mut chunk) {
                Ok(0) => return,
                Ok(n) => buf.extend_from_slice(&chunk[..n]),
                Err(_) => return,
            }
        };
        let head = String::from_utf8_lossy(&buf[..header_end]).to_string();
        let mut lines = head.lines();
        let first = lines.next().unwrap_or("");
        let mut first_parts = first.split_whitespace();
        let _method = first_parts.next().unwrap_or("");
        let path = first_parts.next().unwrap_or("/").to_string();
        let http_version = first_parts.next().unwrap_or("HTTP/1.1").to_string();
        let mut content_length = 0usize;
        let mut auth = String::new();
        let mut origin = String::new();
        let mut connection = String::new();
        for line in lines {
            if let Some((k, v)) = line.split_once(':') {
                match k.trim().to_ascii_lowercase().as_str() {
                    "content-length" => content_length = v.trim().parse().unwrap_or(0),
                    "authorization" => auth = v.trim().to_string(),
                    "x-nyangson-origin" => origin = v.trim().to_string(),
                    "connection" => connection = v.trim().to_string(),
                    _ => {}
                }
            }
        }
        if content_length > 4_000_000 { return; }
        while buf.len() - header_end < content_length {
            match stream.read(&mut chunk) {
                Ok(0) => break,
                Ok(n) => buf.extend_from_slice(&chunk[..n]),
                Err(_) => break,
            }
        }
        let body_end = (header_end + content_length).min(buf.len());
        let body = String::from_utf8_lossy(&buf[header_end..body_end]).to_string();
        buf.drain(..body_end);
        let client_cert_verified = stream.conn.peer_certificates()
            .map(|certs| !certs.is_empty()).unwrap_or(false);
        let peer_ip: Option<std::net::IpAddr> = peer.parse().ok();
        let now_sec = now();
        let perm_peer_ok = peer_ip
            .map(|ip| https_peer_allowed(&ip, &cfg.https_bound_peer_ips, client_cert_verified))
            .unwrap_or(false)
            || origin_ok(&origin, &body);
        let temp_peer_ok = peer_ip
            .map(|ip| temp_peers::peer_allowed(&ip, now_sec))
            .unwrap_or(false);
        let (code, payload) = if path == "/health" {
            (200, "{\"ok\":true,\"https\":true}".to_string())
        } else if !(perm_peer_ok || temp_peer_ok) {
            // 출발지 검사가 토큰 검사보다 먼저다. 토큰만으로 외부 통과 금지.
            audit(&cfg, "peer", &format!("peer={} https_forbidden", peer), false);
            (403, "forbidden: bound peer only".to_string())
        } else {
            let bearer_hash = auth.strip_prefix("Bearer ").map(sha256_hex);
            let perm_auth_ok = perm_peer_ok
                && bearer_hash
                    .as_deref()
                    .map(|h| {
                        let current = TOKEN_HASH.lock().unwrap().clone()
                            .unwrap_or_else(|| cfg.token_sha256.clone());
                        digest_eq(h, &current)
                    })
                    .unwrap_or(false);
            let temp_auth = if !perm_auth_ok {
                match (peer_ip, bearer_hash.as_deref()) {
                    (Some(ip), Some(h)) => temp_peers::authenticate(&ip, h, now_sec),
                    _ => None,
                }
            } else {
                None
            };
            if perm_auth_ok {
                // 다이렉트 인증 성공만 기록한다(health·거부는 연결로 안 침).
                LAST_DIRECT_OK.store(now_sec, Ordering::Relaxed);
                let parsed: Value = serde_json::from_str(&body).unwrap_or(json!({}));
                (200, handle_rpc_with_access(&cfg, &parsed, &peer, false).to_string())
            } else if let Some(ta) = temp_auth {
                let parsed: Value = serde_json::from_str(&body).unwrap_or(json!({}));
                let peer_tag = format!("{}[temp:{}:{}]", peer, ta.id, ta.label);
                (200, handle_rpc_with_access(&cfg, &parsed, &peer_tag, ta.read_only).to_string())
            } else {
                audit(&cfg, "auth", &format!("peer={} https_rejected", peer), false);
                (401, "unauthorized".to_string())
            }
        };
        let keep_alive = https_keep_alive(&http_version, &connection)
            && request_no + 1 < 100;
        let resp = format!(
            "HTTP/1.1 {} {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: {}\r\n\r\n{}",
            code, match code { 200 => "OK", 403 => "Forbidden", _ => "Unauthorized" },
            payload.len(), if keep_alive { "keep-alive" } else { "close" }, payload);
        if stream.write_all(resp.as_bytes()).is_err() { return; }
        if stream.flush().is_err() { return; }
        if !keep_alive { break; }
    }
    // 우아한 종료: close_notify 후 쓰기 쪽을 닫고, 클라이언트가 닫을
    // 때까지 최대 2초 읽어 버린다. 읽지 않은 데이터가 남은 채 소켓을
    // 버리면 RST가 나가 응답 데이터까지 유실될 수 있다.
    stream.conn.send_close_notify();
    let _ = stream.flush();
    let _ = stream.sock.shutdown(std::net::Shutdown::Write);
    let _ = stream.sock.set_read_timeout(Some(std::time::Duration::from_secs(2)));
    let mut drained = 0usize;
    loop {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => { drained += n; if drained > 65536 { break; } }
            Err(_) => break,
        }
    }
}

/// 테일스케일 망 가능 여부 자체 점검(1분 주기).
/// 바인딩된 테일넷 출발지 쪽으로 UDP 소켓을 연결해(패킷 전송 없음)
/// 로컬 주소가 테일넷 대역(100.64.0.0/10)이면 망이 살아 있다고 본다.
/// 바인딩이 없으면 테일넷 대역 대표 주소로 같은 판정을 한다.
/// 접속 중 여부와 무관하게 1분마다만 확인해 과한 체크를 피한다.
fn tailscale_check_once(cfg: &Config) -> bool {
    let target = cfg.bound_peer_ips.iter()
        .find(|ip| is_tailnet_ip_str(ip))
        .cloned()
        .unwrap_or_else(|| "100.100.100.100".to_string());
    let sock = match std::net::UdpSocket::bind("0.0.0.0:0") {
        Ok(s) => s, Err(_) => return false };
    if sock.connect(format!("{}:9", target)).is_err() { return false; }
    match sock.local_addr() {
        Ok(a) => is_tailnet_ip_str(&a.ip().to_string()),
        Err(_) => false,
    }
}

fn is_tailnet_ip_str(ip: &str) -> bool {
    let mut it = ip.split('.');
    let a: u32 = it.next().and_then(|v| v.parse().ok()).unwrap_or(0);
    let b: u32 = it.next().and_then(|v| v.parse().ok()).unwrap_or(0);
    a == 100 && (64..128).contains(&b)
}

fn tailscale_check_loop(cfg: Config) {
    loop {
        TAILSCALE_AVAILABLE.store(tailscale_check_once(&cfg), Ordering::Relaxed);
        std::thread::sleep(std::time::Duration::from_secs(TAILSCALE_CHECK_SECS));
    }
}

fn serve(cfg: Config) {
    {
        let relay_cfg = cfg.clone();
        std::thread::spawn(move || relay_poll_loop(relay_cfg));
    }
    {
        let https_cfg = cfg.clone();
        std::thread::spawn(move || https_serve(https_cfg));
    }
    {
        let ts_cfg = cfg.clone();
        std::thread::spawn(move || tailscale_check_loop(ts_cfg));
    }
    let host = cfg.bind.rsplit_once(':').map(|(h, _)| h.to_string()).unwrap_or_else(|| "127.0.0.1".into());
    let configured_port: u16 = cfg.bind.rsplit_once(':')
        .and_then(|(_, p)| p.parse().ok()).unwrap_or(PORT_CANDIDATES[0]);
    let mut candidates = vec![configured_port];
    for p in PORT_CANDIDATES { if p != configured_port { candidates.push(p); } }
    let mut bound = None;
    for port in &candidates {
        let addr = format!("{}:{}", host, port);
        match tiny_http::Server::http(&addr) {
            Ok(server) => { bound = Some((server, addr, *port)); break; }
            Err(e) => println!("[pc-nyangson] {} 사용 불가 ({}), 다음 후보로", addr, e),
        }
    }
    let (server, addr, port) = bound.expect("후보 포트 전부 사용 불가");
    ACTIVE_HTTP_PORT.store(port, Ordering::Relaxed);
    if cfg.upnp_enabled {
        std::thread::spawn(move || upnp_renew_loop(port));
        // HTTPS 포트는 https_serve()의 내림차순 할당자(8989 -> 8980)에서 바인딩 후 갱신한다.
    }
    let runtime = json!({"bind": addr, "port": port, "pid": std::process::id(),
                         "port_candidates": PORT_CANDIDATES, "started": cfg.started});
    let _ = fs::write(config_dir().join("runtime.json"), runtime.to_string());
    println!("[pc-nyangson] listening on {} (네트워크 모드: {})", addr, cfg.network_mode);
    for mut req in server.incoming_requests() {
        let peer = req.remote_addr().map(|a| a.ip());
        let peer_str = peer.map(|ip| ip.to_string()).unwrap_or_else(|| "unknown".into());
        // 루프백 전용 로컬 대시보드(/ui, /ui/api/*): 127.0.0.1 / ::1 에서만 허용
        if req.url() == "/ui" || req.url().starts_with("/ui/") {
            if !peer.map(|ip| ip.is_loopback()).unwrap_or(false) {
                audit(&cfg, "ui", &format!("peer={} ui_forbidden", peer_str), false);
                let _ = req.respond(tiny_http::Response::from_string("forbidden: loopback only").with_status_code(403));
                continue;
            }
            if req.url() == "/ui" {
                let html = dashboard::render_dashboard_html();
                let _ = req.respond(
                    tiny_http::Response::from_string(html)
                        .with_header(tiny_http::Header::from_bytes(&b"Content-Type"[..], &b"text/html; charset=utf-8"[..]).unwrap())
                        .with_header(tiny_http::Header::from_bytes(&b"Cache-Control"[..], &b"no-store"[..]).unwrap()),
                );
                continue;
            }
            if req.url() == "/ui/api/status" {
                let mut st = call_tool(&cfg, "get_status", &json!({})).unwrap_or_else(|_| json!({
                    "name": "pc-nyangson",
                    "version": env!("CARGO_PKG_VERSION"),
                    "uptime_sec": now().saturating_sub(cfg.started),
                    "allow_write": ALLOW_WRITE.load(Ordering::Relaxed),
                    "paused": PAUSED.load(Ordering::Relaxed),
                    "owner_only": cfg.owner_only,
                    "bound_peer_ips": cfg.bound_peer_ips,
                    "bound_label": cfg.bound_label,
                    "manual_version": MANUAL_VERSION,
                    "relay_connected": RELAY_CONNECTED.load(Ordering::Relaxed),
                    "relay_url_set": relay_url_status().0,
                    "tailscale_available": TAILSCALE_AVAILABLE.load(Ordering::Relaxed),
                    "https_enabled": HTTPS_LISTENING.load(Ordering::Relaxed),
                    "https_port": ACTIVE_HTTPS_PORT.load(Ordering::Relaxed),
                    "http_port": ACTIVE_HTTP_PORT.load(Ordering::Relaxed),
                    "relay_flapping": is_relay_flapping(),
                    "tray_state": tray_state(RELAY_CONNECTED.load(Ordering::Relaxed),
                        LAST_DIRECT_OK.load(Ordering::Relaxed),
                        LAST_TAILSCALE_OK.load(Ordering::Relaxed), now()).0,
                    "bg_addon": cua_addon::status(),
                }));
                if let Some(obj) = st.as_object_mut() {
                    obj.insert("audit".into(), json!(dashboard::read_recent_audit(&cfg.log_path, 80)));
                    obj.insert("temp_peers".into(), json!(temp_peers::list_grants(now())));
                }
                respond_json(req, 200, &st);
                continue;
            }
            if req.url() == "/ui/api/temp_peers" {
                respond_json(req, 200, &json!({
                    "ok": true,
                    "temp_peers": temp_peers::list_grants(now()),
                }));
                continue;
            }
            if req.url() == "/ui/api/temp_peers/add" {
                let nonce_ok = req.headers().iter()
                    .find(|h| h.field.as_str().to_ascii_lowercase() == "x-nyangson-ui-nonce")
                    .map(|h| dashboard::verify_ui_nonce(h.value.as_str().trim()))
                    .unwrap_or(false);
                if !nonce_ok {
                    respond_json(req, 403, &json!({"ok": false, "error": "invalid_ui_nonce"}));
                    continue;
                }
                let mut body = String::new();
                let _ = req.as_reader().take(8192).read_to_string(&mut body);
                let parsed: Value = serde_json::from_str(&body).unwrap_or(json!({}));
                let cidr = parsed.get("cidr").and_then(|v| v.as_str()).unwrap_or("");
                let label = parsed.get("label").and_then(|v| v.as_str()).unwrap_or("임시 AI");
                let ttl_minutes = parsed.get("ttl_minutes").and_then(|v| v.as_u64()).unwrap_or(60);
                let read_only = parsed.get("read_only").and_then(|v| v.as_bool()).unwrap_or(true);
                let raw_token = format!("nst_{}", random_token());
                let token_hash = sha256_hex(&raw_token);
                match temp_peers::add_grant(cidr, label, ttl_minutes, read_only, token_hash, now()) {
                    Ok(grant) => {
                        audit(
                            &cfg,
                            "temp_peer_add",
                            &format!(
                                "peer=loopback id={} cidr={} ttl={}m ro={}",
                                grant["id"].as_str().unwrap_or(""),
                                grant["cidr"].as_str().unwrap_or(""),
                                grant["ttl_minutes"].as_u64().unwrap_or(60),
                                read_only
                            ),
                            true,
                        );
                        respond_json(req, 200, &json!({
                            "ok": true,
                            "grant": grant,
                            "token_once": raw_token,
                        }));
                    }
                    Err(e) => {
                        respond_json(req, 400, &json!({"ok": false, "error": e}));
                    }
                }
                continue;
            }
            if req.url() == "/ui/api/temp_peers/revoke" {
                let nonce_ok = req.headers().iter()
                    .find(|h| h.field.as_str().to_ascii_lowercase() == "x-nyangson-ui-nonce")
                    .map(|h| dashboard::verify_ui_nonce(h.value.as_str().trim()))
                    .unwrap_or(false);
                if !nonce_ok {
                    respond_json(req, 403, &json!({"ok": false, "error": "invalid_ui_nonce"}));
                    continue;
                }
                let mut body = String::new();
                let _ = req.as_reader().take(8192).read_to_string(&mut body);
                let parsed: Value = serde_json::from_str(&body).unwrap_or(json!({}));
                let id = parsed.get("id").and_then(|v| v.as_str()).unwrap_or("");
                let removed = temp_peers::revoke_grant(id);
                audit(&cfg, "temp_peer_revoke", &format!("peer=loopback id={} removed={}", id, removed), removed);
                respond_json(req, 200, &json!({"ok": removed, "id": id}));
                continue;
            }
            if req.url() == "/ui/api/toggle" {
                let nonce_ok = req.headers().iter()
                    .find(|h| h.field.as_str().to_ascii_lowercase() == "x-nyangson-ui-nonce")
                    .map(|h| dashboard::verify_ui_nonce(h.value.as_str().trim()))
                    .unwrap_or(false);
                if !nonce_ok {
                    respond_json(req, 403, &json!({"ok": false, "error": "invalid_ui_nonce"}));
                    continue;
                }
                let mut body = String::new();
                let _ = req.as_reader().take(8192).read_to_string(&mut body);
                let parsed: Value = serde_json::from_str(&body).unwrap_or(json!({}));
                let key = parsed.get("key").and_then(|v| v.as_str()).unwrap_or("");
                let val = parsed.get("value").and_then(|v| v.as_bool()).unwrap_or(false);
                match key {
                    "paused" => {
                        PAUSED.store(val, Ordering::Relaxed);
                        audit(&cfg, "ui_toggle", &format!("peer=loopback paused={}", val), true);
                        respond_json(req, 200, &json!({"ok": true, "paused": val}));
                    }
                    "allow_write" => {
                        ALLOW_WRITE.store(val, Ordering::Relaxed);
                        persist_setting("allow_write", val);
                        audit(&cfg, "ui_toggle", &format!("peer=loopback allow_write={}", val), true);
                        respond_json(req, 200, &json!({"ok": true, "allow_write": val}));
                    }
                    _ => respond_json(req, 400, &json!({"ok": false, "error": "unknown_toggle_key"})),
                }
                continue;
            }
            respond_json(req, 404, &json!({"ok": false, "error": "ui_route_not_found"}));
            continue;
        }
        if req.url() == "/health" {
            if peer.map(|ip| health_allowed(&ip, ALLOW_LAN.load(Ordering::Relaxed), &cfg.bound_peer_ips, cfg.owner_only)).unwrap_or(false) {
                let _ = req.respond(tiny_http::Response::from_string("{\"ok\":true}"));
            } else {
                audit(&cfg, "peer", &format!("peer={} health_forbidden", peer_str), false);
                let _ = req.respond(tiny_http::Response::from_string("forbidden").with_status_code(403));
            }
            continue;
        }
        let now_sec = now();
        let perm_peer_ok = peer
            .map(|ip| peer_allowed_direct(&ip, ALLOW_LAN.load(Ordering::Relaxed), &cfg.bound_peer_ips, cfg.direct_enabled, cfg.owner_only))
            .unwrap_or(false);
        let temp_peer_ok = peer
            .map(|ip| temp_peers::peer_allowed(&ip, now_sec))
            .unwrap_or(false);
        if !(perm_peer_ok || temp_peer_ok) {
            audit(&cfg, "peer", &format!("peer={} forbidden", peer_str), false);
            let _ = req.respond(tiny_http::Response::from_string("forbidden: bound peer only").with_status_code(403));
            continue;
        }
        // 모바일 기생 중계: 폰은 별도 모바일 토큰으로 큐를 폴링한다.
        if perm_peer_ok && cfg.mobile_relay_enabled && req.url().starts_with("/mobile/") {
            handle_mobile(&cfg, req, &peer_str);
            continue;
        }
        let bearer_hash = req.headers().iter()
            .find(|h| h.field.as_str().to_ascii_lowercase() == "authorization")
            .and_then(|h| h.value.as_str().strip_prefix("Bearer "))
            .map(sha256_hex);
        let perm_auth_ok = perm_peer_ok
            && bearer_hash
                .as_deref()
                .map(|h| {
                    let current = TOKEN_HASH.lock().unwrap().clone()
                        .unwrap_or_else(|| cfg.token_sha256.clone());
                    digest_eq(h, &current)
                })
                .unwrap_or(false);
        let temp_auth = if !perm_auth_ok {
            match (peer, bearer_hash.as_deref()) {
                (Some(ip), Some(h)) => temp_peers::authenticate(&ip, h, now_sec),
                _ => None,
            }
        } else {
            None
        };
        if !perm_auth_ok && temp_auth.is_none() {
            audit(&cfg, "auth", &format!("peer={} rejected", peer_str), false);
            let _ = req.respond(tiny_http::Response::from_string("unauthorized").with_status_code(401));
            continue;
        }
        // 테일넷 출발지 영구 인증 성공만 테일스케일 모드로 기록한다
        // (health·거부·루프백·LAN·임시 허용은 연결로 안 침).
        if perm_auth_ok && peer.map(|ip| is_tailnet_ip(&ip)).unwrap_or(false) {
            LAST_TAILSCALE_OK.store(now_sec, Ordering::Relaxed);
        }
        let mut body = String::new();
        let _ = req.as_reader().take(4_000_000).read_to_string(&mut body);
        let parsed: Value = serde_json::from_str(&body).unwrap_or(json!({}));
        let resp = if let Some(ta) = temp_auth {
            let peer_tag = format!("{}[temp:{}:{}]", peer_str, ta.id, ta.label);
            handle_rpc_with_access(&cfg, &parsed, &peer_tag, ta.read_only)
        } else {
            handle_rpc_with_access(&cfg, &parsed, &peer_str, false)
        };
        let _ = req.respond(
            tiny_http::Response::from_string(resp.to_string())
                .with_header(tiny_http::Header::from_bytes(&b"Content-Type"[..], &b"application/json"[..]).unwrap()),
        );
    }
}

/// 트레이 토글 라벨: 체크 표시와 함께 켜짐/꺼짐을 글자로도 보여준다.
/// 체크 표시만으로는 켜진 건지 꺼진 건지 헷갈린다는 지적 반영.
fn toggle_label(name: &str, on: bool) -> String {
    if on { format!("{} — ● 켜짐", name) } else { format!("{} — ○ 꺼짐", name) }
}

#[cfg(all(windows, feature = "tray"))]
fn autostart_enabled() -> bool {
    ps("Get-ItemProperty -Path 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run' -Name NyangSonPC -ErrorAction SilentlyContinue | Select-Object -ExpandProperty NyangSonPC")
        .map(|v| v["stdout"].as_str().unwrap_or("").trim().len() > 0).unwrap_or(false)
}

#[cfg(all(windows, feature = "tray"))]
fn tray_and_serve(cfg: Config) {
    use tray_icon::menu::{CheckMenuItem, Menu, MenuEvent, MenuItem, PredefinedMenuItem};
    use tray_icon::{Icon, TrayIconBuilder};
    use winit::event_loop::{ControlFlow, EventLoop};

    let owner_only = cfg.owner_only;
    let log_path_for_tray = cfg.log_path.clone();
    std::thread::spawn(move || serve(cfg));
    let event_loop = EventLoop::new().expect("event loop");
    let menu = Menu::new();
    // 맨 위 상태 줄(누를 수 없음): 지금 실행 중인지 일시정지인지 바로 보인다.
    let status_item = MenuItem::new(
        format!("🐾 냥손PC {} · 실행 중", env!("CARGO_PKG_VERSION")), false, None);
    let relay_item = MenuItem::new("릴레이 ○ 끊김", false, None);
    let direct_item = MenuItem::new("다이렉트 ○ 최근 연결 없음", false, None);
    let tailscale_item = MenuItem::new("테일스케일 ○ 최근 연결 없음", false, None);
    let dashboard_item = MenuItem::new("📊 상태 대시보드 열기", true, None);
    let audit_log_item = MenuItem::new("📋 감사 로그 열기", true, None);
    let config_dir_item = MenuItem::new("📁 설정 폴더 열기", true, None);
    let pause_item = CheckMenuItem::new(
        toggle_label("일시정지", PAUSED.load(Ordering::Relaxed)),
        true, PAUSED.load(Ordering::Relaxed), None);
    // 소유자 전용 바인딩 중에는 LAN을 열 수 없으니 잠김으로 표시하고 비활성화한다.
    let lan_on = ALLOW_LAN.load(Ordering::Relaxed);
    let lan_item = CheckMenuItem::new(
        if owner_only { "로컬 LAN 허용 — 🔒 잠김 (소유자 전용 바인딩)".to_string() }
        else { toggle_label("로컬 LAN 허용", lan_on) },
        !owner_only, lan_on, None);
    let write_on = ALLOW_WRITE.load(Ordering::Relaxed);
    let write_item = CheckMenuItem::new(
        toggle_label("쓰기 도구 허용", write_on), true, write_on, None);
    let auto_on = autostart_enabled();
    let auto_item = CheckMenuItem::new(
        toggle_label("부팅 시 자동 실행", auto_on), true, auto_on, None);
    let shortcut_item = MenuItem::new("바탕화면 바로가기 만들기", true, None);
    let token_item = MenuItem::new("토큰 갱신 → 클립보드 복사 (옛 토큰 즉시 무효)", true, None);
    let quit_item = MenuItem::new("종료", true, None);
    let _ = menu.append(&status_item);
    let _ = menu.append(&relay_item);
    let _ = menu.append(&direct_item);
    let _ = menu.append(&tailscale_item);
    let _ = menu.append(&PredefinedMenuItem::separator());
    let _ = menu.append(&dashboard_item);
    let _ = menu.append(&audit_log_item);
    let _ = menu.append(&config_dir_item);
    let _ = menu.append(&PredefinedMenuItem::separator());
    let _ = menu.append(&pause_item);
    let _ = menu.append(&lan_item);
    let _ = menu.append(&write_item);
    let _ = menu.append(&auto_item);
    let _ = menu.append(&shortcut_item);
    let _ = menu.append(&PredefinedMenuItem::separator());
    let _ = menu.append(&token_item);
    let _ = menu.append(&quit_item);
    // 32x32 고양이 발바닥 + 상태 배지 아이콘 (RGBA)
    let rgba = dashboard::render_tray_icon([0xE8u8, 0x8B, 0x3A, 0xFF], false);
    let icon = Icon::from_rgba(rgba, 32, 32).expect("icon");
    let tray = TrayIconBuilder::new()
        .with_menu(Box::new(menu))
        .with_tooltip("냥손PC")
        .with_icon(icon)
        .build()
        .expect("tray");
    let dashboard_id = dashboard_item.id().clone();
    let audit_log_id = audit_log_item.id().clone();
    let config_dir_id = config_dir_item.id().clone();
    let pause_id = pause_item.id().clone();
    let lan_id = lan_item.id().clone();
    let write_id = write_item.id().clone();
    let auto_id = auto_item.id().clone();
    let shortcut_id = shortcut_item.id().clone();
    let token_id = token_item.id().clone();
    let quit_id = quit_item.id().clone();
    // 마지막으로 실제 반영한 표시값. 같은 값을 다시 쓰면 메뉴가 열려
    // 있을 때 번쩍이므로(2026-12-29 지적), 바뀐 것만 반영한다.
    let mut shown_relay = String::new();
    let mut shown_direct = String::new();
    let mut shown_tailscale = String::new();
    let mut shown_color: Option<[u8; 4]> = None;
    let mut shown_paused: Option<bool> = None;
    let mut shown_write: Option<bool> = None;
    let mut shown_tooltip = String::new();
    #[allow(deprecated)]
    let _ = event_loop.run(move |_event, elwt| {
        elwt.set_control_flow(ControlFlow::WaitUntil(
            std::time::Instant::now() + std::time::Duration::from_secs(2)));
        let connected = RELAY_CONNECTED.load(Ordering::Relaxed);
        let last_direct = LAST_DIRECT_OK.load(Ordering::Relaxed);
        let last_tailscale = LAST_TAILSCALE_OK.load(Ordering::Relaxed);
        let paused_now = PAUSED.load(Ordering::Relaxed);
        let write_now = ALLOW_WRITE.load(Ordering::Relaxed);
        let (state, color, base_tooltip) = tray_state(connected, last_direct, last_tailscale, now());
        let tooltip = if paused_now { "냥손PC · ⏸ 일시정지 중" } else { base_tooltip };
        if shown_paused != Some(paused_now) {
            pause_item.set_checked(paused_now);
            pause_item.set_text(toggle_label("일시정지", paused_now));
            status_item.set_text(format!(
                "🐾 냥손PC {} · {}", env!("CARGO_PKG_VERSION"),
                if paused_now { "⏸ 일시정지 중" } else { "실행 중" }));
        }
        if shown_write != Some(write_now) {
            write_item.set_checked(write_now);
            write_item.set_text(toggle_label("쓰기 도구 허용", write_now));
            shown_write = Some(write_now);
        }
        let relay_text = if connected {
            "릴레이 ● 연결됨 (SSE)".to_string() } else { "릴레이 ○ 끊김".to_string() };
        if relay_text != shown_relay {
            relay_item.set_text(&relay_text);
            shown_relay = relay_text;
        }
        let direct_text = if state == "direct" {
            format!("다이렉트 ● 연결됨 ({})",
                    tray_age_text(now().saturating_sub(last_direct)))
        } else if last_direct > 0 {
            format!("다이렉트 ○ 최근 연결 없음 (마지막 {})",
                    tray_age_text(now().saturating_sub(last_direct)))
        } else { "다이렉트 ○ 최근 연결 없음".to_string() };
        if direct_text != shown_direct {
            direct_item.set_text(&direct_text);
            shown_direct = direct_text;
        }
        let tailscale_text = if state == "tailscale" && last_tailscale > 0 {
            format!("테일스케일 ● 1순위 연결됨 ({})",
                    tray_age_text(now().saturating_sub(last_tailscale)))
        } else if state == "tailscale" {
            "테일스케일 ● 1순위 연결 유지 중".to_string()
        } else if last_tailscale > 0 {
            format!("테일스케일 ○ 최근 연결 없음 (마지막 {})",
                    tray_age_text(now().saturating_sub(last_tailscale)))
        } else { "테일스케일 ○ 최근 연결 없음".to_string() };
        if tailscale_text != shown_tailscale {
            tailscale_item.set_text(&tailscale_text);
            shown_tailscale = tailscale_text;
        }
        if shown_color != Some(color) || shown_paused != Some(paused_now) {
            let rgba = dashboard::render_tray_icon(color, paused_now);
            if let Ok(icon) = Icon::from_rgba(rgba, 32, 32) {
                let _ = tray.set_icon(Some(icon));
            }
            shown_color = Some(color);
            shown_paused = Some(paused_now);
        }
        if tooltip != shown_tooltip {
            let _ = tray.set_tooltip(Some(tooltip));
            shown_tooltip = tooltip.to_string();
        }
        if let Ok(ev) = MenuEvent::receiver().try_recv() {
            if ev.id == dashboard_id {
                let url = format!("http://127.0.0.1:{}/ui", ACTIVE_HTTP_PORT.load(Ordering::Relaxed));
                let _ = ps(&format!("Start-Process '{}'", url));
            } else if ev.id == audit_log_id {
                let p = log_path_for_tray.to_string_lossy().replace('\'', "''");
                let _ = ps(&format!("if (Test-Path '{}') {{ Start-Process '{}' }} else {{ Start-Process explorer '{}' }}", p, p, config_dir().to_string_lossy().replace('\'', "''")));
            } else if ev.id == config_dir_id {
                let p = config_dir().to_string_lossy().replace('\'', "''");
                let _ = ps(&format!("Start-Process explorer '{}'", p));
            } else if ev.id == pause_id {
                let now_paused = !PAUSED.load(Ordering::Relaxed);
                PAUSED.store(now_paused, Ordering::Relaxed);
                pause_item.set_checked(now_paused);
                pause_item.set_text(toggle_label("일시정지", now_paused));
                status_item.set_text(format!(
                    "🐾 냥손PC {} · {}", env!("CARGO_PKG_VERSION"),
                    if now_paused { "⏸ 일시정지 중" } else { "실행 중" }));
                println!("[pc-nyangson] paused={}", now_paused);
            } else if ev.id == shortcut_id {
                match create_desktop_shortcut() {
                    Ok((lnk, target)) =>
                        println!("[pc-nyangson] 바탕화면 바로가기 생성: {} → {}",
                                 lnk, target.display()),
                    Err(e) =>
                        eprintln!("[pc-nyangson] 바탕화면 바로가기 생성 실패: {}", e),
                }
            } else if ev.id == token_id {
                // 새 토큰은 클립보드로 전달한다. 관제판 토큰 칸에
                // 붙여넣으면 된다. 복사 실패 시에만 파일 폴백.
                let token = rotate_token();
                let copied = deliver_token(&token, "갱신된 새");
                status_item.set_text(format!(
                    "냥손PC {} · {}", env!("CARGO_PKG_VERSION"),
                    if copied { "토큰 복사됨 — 관제판에 붙여넣기" }
                    else { "토큰 갱신됨 — token-once.txt 확인" }));
            } else if ev.id == lan_id {
                if OWNER_ONLY.load(Ordering::Relaxed) {
                    // 비활성화라 보통 여기 안 오지만, 표시가 실제와 어긋나지 않게 되돌린다.
                    lan_item.set_checked(false);
                    lan_item.set_text("로컬 LAN 허용 — 🔒 잠김 (소유자 전용 바인딩)");
                    println!("[pc-nyangson] 소유자 전용 바인딩 중이라 LAN을 열 수 없어요");
                    return;
                }
                let v = !ALLOW_LAN.load(Ordering::Relaxed);
                ALLOW_LAN.store(v, Ordering::Relaxed);
                persist_setting("allow_lan", v);
                lan_item.set_checked(v);
                lan_item.set_text(toggle_label("로컬 LAN 허용", v));
                println!("[pc-nyangson] allow_lan={}", v);
            } else if ev.id == write_id {
                let v = !ALLOW_WRITE.load(Ordering::Relaxed);
                ALLOW_WRITE.store(v, Ordering::Relaxed);
                persist_setting("allow_write", v);
                write_item.set_checked(v);
                write_item.set_text(toggle_label("쓰기 도구 허용", v));
                println!("[pc-nyangson] allow_write={}", v);
            } else if ev.id == auto_id {
                let cur = autostart_enabled();
                let _ = extra_tool("autostart_set", &json!({"enabled": !cur}));
                // 표시가 실제와 어긋나지 않게 레지스트리를 다시 읽어 반영한다.
                let now_on = autostart_enabled();
                auto_item.set_checked(now_on);
                auto_item.set_text(toggle_label("부팅 시 자동 실행", now_on));
                println!("[pc-nyangson] autostart={}", now_on);
            } else if ev.id == quit_id {
                elwt.exit();
            }
        }
    });
}

/// GUI 서브시스템이라 기본은 콘솔이 없다. 터미널에서 CLI 모드로
/// 실행했을 때만 부모 콘솔에 붙어 println 출력을 보여준다.
/// 더블클릭·자동 실행(트레이 모드)에서는 호출하지 않으므로 창이 안 뜬다.
#[cfg(windows)]
fn attach_parent_console() {
    use windows_sys::Win32::System::Console::{AttachConsole, ATTACH_PARENT_PROCESS};
    unsafe { let _ = AttachConsole(ATTACH_PARENT_PROCESS); }
}

#[cfg(not(windows))]
fn attach_parent_console() {}

/// 자식 콘솔 프로세스(PowerShell 등)가 창을 번쩍 띄우지 않게 한다.
/// GUI 서브시스템 부모가 콘솔 자식을 만들면 새 콘솔창이 생기기 때문.
fn no_window(cmd: &mut Command) -> &mut Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd
}

fn main() {
    // CLI 모드에서만 부모 콘솔에 붙는다(트레이 실행 시 콘솔창 없음).
    if std::env::args().any(|a| a == "--desktop-shortcut" || a == "--rotate-token") {
        attach_parent_console();
    }
    if std::env::args().any(|a| a == "--desktop-shortcut") {
        // 바탕화면 바로가기만 만들고 종료(설정·토큰 건드리지 않음).
        match create_desktop_shortcut() {
            Ok((lnk, target)) =>
                println!("[pc-nyangson] 바탕화면 바로가기 생성: {} → {}",
                         lnk, target.display()),
            Err(e) => {
                eprintln!("[pc-nyangson] 바탕화면 바로가기 생성 실패: {}", e);
                std::process::exit(1);
            }
        }
        return;
    }
    let cfg = load_config();
    ALLOW_LAN.store(cfg.allow_lan, Ordering::Relaxed);
    ALLOW_WRITE.store(cfg.allow_write, Ordering::Relaxed);
    OWNER_ONLY.store(cfg.owner_only, Ordering::Relaxed);
    *TOKEN_HASH.lock().unwrap() = Some(cfg.token_sha256.clone());
    if std::env::args().any(|a| a == "--rotate-token") {
        // 토큰 갱신 메뉴(CLI): 옛 토큰 즉시 무효, 새 토큰 한 번만 표시.
        // 바인딩 기기 커넥터에만 등록하고, 실행 중 서버는 재시작해야
        // 새 해시를 읽는다(트레이 갱신은 실행 중에도 즉시 반영).
        let token = rotate_token();
        deliver_token(&token, "갱신된 새");
        println!("[pc-nyangson] 옛 토큰은 무효예요. 서버가 떠 있으면 재시작하세요.");
        return;
    }
    if std::env::args().any(|a| a == "manual" || a == "--manual") {
        println!("{}", MANUAL);
        return;
    }
    let headless = std::env::args().any(|a| a == "--headless");
    #[cfg(all(windows, feature = "tray"))]
    if headless { serve(cfg) } else { tray_and_serve(cfg) }
    #[cfg(not(all(windows, feature = "tray")))]
    serve(cfg);
}


/// 이전 클립보드 텍스트를 읽는다(paste 후 복원용). 텍스트가 없으면 None.
#[cfg(windows)]
fn read_clipboard_text() -> Option<String> {
    use windows_sys::Win32::System::DataExchange::{
        CloseClipboard, GetClipboardData, IsClipboardFormatAvailable, OpenClipboard,
    };
    use windows_sys::Win32::System::Memory::{GlobalLock, GlobalSize, GlobalUnlock};
    const CF_UNICODETEXT: u32 = 13;
    unsafe {
        if IsClipboardFormatAvailable(CF_UNICODETEXT) == 0 {
            return None;
        }
        let mut opened = false;
        for _ in 0..10 {
            if OpenClipboard(std::ptr::null_mut()) != 0 { opened = true; break; }
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        if !opened { return None; }
        let mut out = None;
        let handle = GetClipboardData(CF_UNICODETEXT);
        if !handle.is_null() {
            let ptr = GlobalLock(handle) as *const u16;
            if !ptr.is_null() {
                let max = GlobalSize(handle) / 2;
                let mut len = 0usize;
                while len < max && *ptr.add(len) != 0 { len += 1; }
                out = Some(String::from_utf16_lossy(std::slice::from_raw_parts(ptr, len)));
                GlobalUnlock(handle);
            }
        }
        CloseClipboard();
        out
    }
}

#[cfg(not(windows))]
fn read_clipboard_text() -> Option<String> { None }

/// 키 이벤트 묶음을 한 번의 SendInput으로 보낸다.
/// (vk, unicode_unit, key_up) 목록. PowerShell을 띄우지 않는다.
#[cfg(windows)]
fn send_key_events(events: &[(u16, u16, bool)]) -> Result<u32, String> {
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::{
        SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, KEYBDINPUT, KEYEVENTF_KEYUP,
        KEYEVENTF_UNICODE,
    };
    let inputs: Vec<INPUT> = events.iter().map(|&(vk, unit, up)| {
        let mut flags = if up { KEYEVENTF_KEYUP } else { 0 };
        if unit != 0 { flags |= KEYEVENTF_UNICODE; }
        INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: if unit != 0 { 0 } else { vk },
                    wScan: unit,
                    dwFlags: flags,
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        }
    }).collect();
    let sent = unsafe {
        SendInput(inputs.len() as u32, inputs.as_ptr(),
                  std::mem::size_of::<INPUT>() as i32)
    };
    if sent as usize == inputs.len() {
        Ok(sent)
    } else {
        Err(format!("send_input_partial: {}/{}", sent, inputs.len()))
    }
}

#[cfg(not(windows))]
fn send_key_events(_events: &[(u16, u16, bool)]) -> Result<u32, String> {
    Err("pc_type은 Windows 전용".into())
}

/// 본문 전체를 한 번에 입력한다.
/// - mode=paste(기본): 클립보드에 복사하고 Ctrl+V 한 번. 끝나면 이전
///   클립보드를 복원한다(restore_clipboard=false면 본문을 남긴다).
/// - mode=type: 유니코드 키 이벤트 전체를 한 번의 SendInput으로 보낸다.
///   붙여넣기를 막는 입력칸용. 줄바꿈·탭은 실제 키로 보낸다.
/// 호출마다 PowerShell을 띄우지 않으므로 글자 수와 무관하게 한 번에 끝난다.
/// 화면 확인은 호출자가 마지막에 한 번만 하면 된다.
fn pc_type(text: &str, mode: &str, restore_clipboard: bool) -> Result<Value, String> {
    if text.is_empty() {
        return Err("text_required".into());
    }
    let started = std::time::Instant::now();
    let chars = text.chars().count();
    match if mode.is_empty() { "paste" } else { mode } {
        "paste" => {
            let previous = if restore_clipboard { read_clipboard_text() } else { None };
            if !copy_to_clipboard(text) {
                return Err("clipboard_copy_failed".into());
            }
            // Ctrl+V 한 번 (VK_CONTROL=0x11, VK_V=0x56)
            let sent = send_key_events(&[
                (0x11, 0, false), (0x56, 0, false),
                (0x56, 0, true), (0x11, 0, true),
            ])?;
            // 붙여넣기를 처리할 틈을 준 뒤 이전 클립보드로 되돌린다.
            std::thread::sleep(std::time::Duration::from_millis(150));
            let restored = match &previous {
                Some(prev) => copy_to_clipboard(prev),
                None => false,
            };
            Ok(json!({"ok": true, "mode": "paste", "chars": chars,
                      "key_events": sent, "clipboard_restored": restored,
                      "elapsed_ms": started.elapsed().as_millis() as u64}))
        }
        "type" => {
            let mut events: Vec<(u16, u16, bool)> = Vec::with_capacity(text.len() * 2);
            let mut prev_cr = false;
            for ch in text.chars() {
                match ch {
                    '\r' => { events.push((0x0D, 0, false)); events.push((0x0D, 0, true)); prev_cr = true; }
                    '\n' => {
                        if !prev_cr {
                            events.push((0x0D, 0, false)); events.push((0x0D, 0, true));
                        }
                        prev_cr = false;
                    }
                    '\t' => { events.push((0x09, 0, false)); events.push((0x09, 0, true)); prev_cr = false; }
                    _ => {
                        prev_cr = false;
                        let mut buf = [0u16; 2];
                        for unit in ch.encode_utf16(&mut buf).iter() {
                            events.push((0, *unit, false));
                            events.push((0, *unit, true));
                        }
                    }
                }
            }
            // 너무 긴 본문도 한 번에 보내되, SendInput 한계에 걸리면
            // 2000 이벤트씩 나눠 보낸다(여전히 PowerShell 없음).
            let mut sent_total = 0u32;
            for chunk in events.chunks(2000) {
                sent_total += send_key_events(chunk)?;
            }
            Ok(json!({"ok": true, "mode": "type", "chars": chars,
                      "key_events": sent_total,
                      "elapsed_ms": started.elapsed().as_millis() as u64}))
        }
        other => Err(format!("unknown_pc_type_mode: {}", other)),
    }
}

/// PC 조작 메뉴 (냥리모컨·대화 공용): 모니터 끄기, 볼륨, 미디어, 잠금
#[cfg(windows)]
fn pc_action(action: &str) -> Result<Value, String> {
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::{keybd_event, KEYEVENTF_KEYUP};
    use windows_sys::Win32::UI::WindowsAndMessaging::{SendMessageW, HWND_BROADCAST, SC_MONITORPOWER, WM_SYSCOMMAND};
    let key = |vk: u8| unsafe {
        keybd_event(vk, 0, 0, 0);
        keybd_event(vk, 0, KEYEVENTF_KEYUP, 0);
    };
    match action {
        "monitor_off" => unsafe {
            SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER as usize, 2);
        },
        "volume_up" => key(0xAF),
        "volume_down" => key(0xAE),
        "volume_mute" => key(0xAD),
        "media_play_pause" => key(0xB3),
        "media_next" => key(0xB0),
        "media_prev" => key(0xB1),
        "lock" => {
            let _ = Command::new("rundll32").args(["user32.dll,LockWorkStation"]).spawn();
        }
        _ => return Err(format!("unknown_pc_action: {}", action)),
    }
    Ok(json!({"action": action, "ok": true}))
}

#[cfg(not(windows))]
fn pc_action(action: &str) -> Result<Value, String> {
    Err(format!("pc_action은 Windows 전용: {}", action))
}

/// 화면 스크린샷: PowerShell로 캡처해 PNG base64 반환
#[cfg(windows)]
fn screenshot() -> Result<Value, String> {
    // 네이티브 GDI 캡처: PowerShell을 거치지 않아 백신 AMSI에 막히지 않는다.
    use windows_sys::Win32::Graphics::Gdi::*;
    use windows_sys::Win32::UI::WindowsAndMessaging::GetSystemMetrics;
    unsafe {
        let x = GetSystemMetrics(76); // SM_XVIRTUALSCREEN
        let y = GetSystemMetrics(77); // SM_YVIRTUALSCREEN
        let w = GetSystemMetrics(78); // SM_CXVIRTUALSCREEN
        let h = GetSystemMetrics(79); // SM_CYVIRTUALSCREEN
        if w <= 0 || h <= 0 { return Err("screenshot_bad_screen_size".into()); }
        let screen_dc = GetDC(std::ptr::null_mut());
        if screen_dc.is_null() { return Err("screenshot_getdc_failed".into()); }
        let mem_dc = CreateCompatibleDC(screen_dc);
        let bmp = CreateCompatibleBitmap(screen_dc, w, h);
        let old = SelectObject(mem_dc, bmp as _);
        let ok = BitBlt(mem_dc, 0, 0, w, h, screen_dc, x, y, SRCCOPY | CAPTUREBLT);
        if ok == 0 {
            SelectObject(mem_dc, old); DeleteObject(bmp as _); DeleteDC(mem_dc);
            ReleaseDC(std::ptr::null_mut(), screen_dc);
            return Err("screenshot_bitblt_failed".into());
        }
        let mut info: BITMAPINFO = std::mem::zeroed();
        info.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
        info.bmiHeader.biWidth = w;
        info.bmiHeader.biHeight = -h; // top-down
        info.bmiHeader.biPlanes = 1;
        info.bmiHeader.biBitCount = 32;
        info.bmiHeader.biCompression = BI_RGB;
        let mut pixels = vec![0u8; (w * h * 4) as usize];
        let lines = GetDIBits(mem_dc, bmp, 0, h as u32, pixels.as_mut_ptr() as *mut _, &mut info, DIB_RGB_COLORS);
        SelectObject(mem_dc, old); DeleteObject(bmp as _); DeleteDC(mem_dc);
        ReleaseDC(std::ptr::null_mut(), screen_dc);
        if lines == 0 { return Err("screenshot_getdibits_failed".into()); }
        // 960 너비로 축소 (nearest) + BGRA -> RGB
        let tw = 960i32.min(w);
        let th = ((h as i64 * tw as i64) / w as i64).max(1) as i32;
        let mut rgb = vec![0u8; (tw * th * 3) as usize];
        for ty in 0..th {
            let sy = (ty as i64 * h as i64 / th as i64) as i32;
            for tx in 0..tw {
                let sx = (tx as i64 * w as i64 / tw as i64) as i32;
                let si = ((sy * w + sx) * 4) as usize;
                let di = ((ty * tw + tx) * 3) as usize;
                rgb[di] = pixels[si + 2];
                rgb[di + 1] = pixels[si + 1];
                rgb[di + 2] = pixels[si];
            }
        }
        let mut jpeg: Vec<u8> = Vec::new();
        jpeg_encoder::Encoder::new(&mut jpeg, 55)
            .encode(&rgb, tw as u16, th as u16, jpeg_encoder::ColorType::Rgb)
            .map_err(|e| e.to_string())?;
        Ok(json!({"jpeg_base64": base64_encode(&jpeg), "bytes": jpeg.len(), "width": tw, "height": th, "native": true}))
    }
}

#[cfg(not(windows))]
fn screenshot() -> Result<Value, String> {
    Err("screenshot은 Windows 전용".into())
}

fn base64_encode(data: &[u8]) -> String {
    const T: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::new();
    for chunk in data.chunks(3) {
        let b = [chunk[0], *chunk.get(1).unwrap_or(&0), *chunk.get(2).unwrap_or(&0)];
        out.push(T[(b[0] >> 2) as usize] as char);
        out.push(T[(((b[0] & 3) << 4) | (b[1] >> 4)) as usize] as char);
        out.push(if chunk.len() > 1 { T[(((b[1] & 15) << 2) | (b[2] >> 6)) as usize] as char } else { '=' });
        out.push(if chunk.len() > 2 { T[(b[2] & 63) as usize] as char } else { '=' });
    }
    out
}

/// 트레이 설정 토글을 config.json에 저장 (재시작 후 유지)
fn persist_setting(key: &str, value: bool) {
    let path = config_dir().join("config.json");
    if let Ok(text) = fs::read_to_string(&path) {
        if let Ok(mut v) = serde_json::from_str::<Value>(&text) {
            v[key] = json!(value);
            if key == "allow_lan" {
                v["network_mode"] = json!(if value { "lan" } else { "tailscale" });
            }
            let _ = fs::write(&path, v.to_string());
        }
    }
}


// ---- 확장 도구: 파일 전송, 세션, git, 클립보드, 창/앱, ADB, 입력 ----
use std::collections::HashMap;
use std::sync::Mutex;

struct Session {
    child: std::process::Child,
    out: std::sync::Arc<Mutex<String>>,
    last_used: u64,
}
static SESSIONS: Mutex<Option<HashMap<String, Session>>> = Mutex::new(None);

fn prune_idle_sessions(map: &mut HashMap<String, Session>) {
    let ts = now();
    let expired: Vec<String> = map
        .iter()
        .filter(|(_, s)| ts.saturating_sub(s.last_used) > SESSION_IDLE_TIMEOUT_SECS)
        .map(|(k, _)| k.clone())
        .collect();
    for k in expired {
        if let Some(mut s) = map.remove(&k) {
            let _ = s.child.kill();
            let _ = s.child.wait();
        }
    }
}

fn base64_decode(s: &str) -> Result<Vec<u8>, String> {
    let mut table = [255u8; 256];
    for (i, c) in b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/".iter().enumerate() {
        table[*c as usize] = i as u8;
    }
    let clean: Vec<u8> = s.bytes().filter(|b| !b.is_ascii_whitespace()).collect();
    let mut out = Vec::new();
    for chunk in clean.chunks(4) {
        if chunk.len() < 2 { return Err("base64 길이 오류".into()); }
        let v = |b: u8| -> Result<u32, String> {
            if b == b'=' { Ok(0) } else if table[b as usize] == 255 { Err("base64 문자 오류".into()) }
            else { Ok(table[b as usize] as u32) }
        };
        let n = (v(chunk[0])? << 18) | (v(chunk[1])? << 12)
            | (v(*chunk.get(2).unwrap_or(&b'='))? << 6) | v(*chunk.get(3).unwrap_or(&b'='))?;
        out.push((n >> 16) as u8);
        if chunk.get(2).map(|b| *b != b'=').unwrap_or(false) { out.push((n >> 8) as u8); }
        if chunk.get(3).map(|b| *b != b'=').unwrap_or(false) { out.push(n as u8); }
    }
    Ok(out)
}

fn ps(script: &str) -> Result<Value, String> {
    #[cfg(windows)]
    let out = { let mut c = Command::new("powershell"); c.args(["-NoProfile", "-Command", script]); no_window(&mut c);
        c.stdin(Stdio::null()).output().map_err(|e| e.to_string())? };
    #[cfg(not(windows))]
    let out = Command::new("sh").args(["-c", script])
        .stdin(Stdio::null()).output().map_err(|e| e.to_string())?;
    let cap = |b: &[u8]| String::from_utf8_lossy(&b[..b.len().min(24_000)]).into_owned();
    Ok(json!({"exit_code": out.status.code(), "stdout": cap(&out.stdout), "stderr": cap(&out.stderr)}))
}

fn extra_tool(name: &str, args: &Value) -> Result<Value, String> {
    let s = |k: &str| args.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string();
    let n = |k: &str| args.get(k).and_then(|v| v.as_u64()).unwrap_or(0);
    match name {
        "file_download" => {
            let p = s("file_path");
            if let Some(reason) = is_sensitive_path(&p) {
                return Err(format!("sensitive_path_blocked: {}", reason));
            }
            let data = fs::read(&p).map_err(|e| e.to_string())?;
            let offset = n("offset") as usize;
            let len = if n("length") == 0 { 512 * 1024 } else { n("length") as usize };
            let end = (offset + len).min(data.len());
            let slice = if offset < data.len() { &data[offset..end] } else { &[][..] };
            Ok(json!({"file_path": p, "total_bytes": data.len(),
                      "offset": offset, "next_offset": end, "eof": end >= data.len(),
                      "base64": base64_encode(slice)}))
        }
        "file_upload" => {
            let bytes = base64_decode(&s("base64"))?;
            let p = s("file_path");
            if let Some(reason) = is_sensitive_path(&p) {
                return Err(format!("sensitive_path_blocked: {}", reason));
            }
            if let Some(parent) = Path::new(&p).parent() { let _ = fs::create_dir_all(parent); }
            if args.get("append").and_then(|v| v.as_bool()).unwrap_or(false) {
                let mut f = OpenOptions::new().create(true).append(true).open(&p).map_err(|e| e.to_string())?;
                f.write_all(&bytes).map_err(|e| e.to_string())?;
            } else {
                fs::write(&p, &bytes).map_err(|e| e.to_string())?;
            }
            let total = fs::metadata(&p).map(|m| m.len()).unwrap_or(0);
            Ok(json!({"file_path": p, "written": bytes.len(), "total_bytes": total, "ok": true}))
        }
        "session_start" => {
            let mut g = SESSIONS.lock().unwrap();
            let map = g.get_or_insert_with(HashMap::new);
            prune_idle_sessions(map);
            if map.len() >= MAX_SESSIONS {
                return Err(format!("too_many_sessions: 최대 {}개까지 가능", MAX_SESSIONS));
            }
            let seq = SESSION_SEQ.fetch_add(1, Ordering::Relaxed);
            let id = format!("s{}_{}", now(), seq);
            #[cfg(windows)]
            let mut cmd = { let mut c = Command::new("powershell"); c.args(["-NoProfile", "-NoLogo"]); no_window(&mut c); c };
            #[cfg(not(windows))]
            let mut cmd = Command::new("sh");
            let mut child = cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped())
                .spawn().map_err(|e| e.to_string())?;
            let out = std::sync::Arc::new(Mutex::new(String::new()));
            for pipe in [child.stdout.take().map(|p| Box::new(p) as Box<dyn Read + Send>),
                         child.stderr.take().map(|p| Box::new(p) as Box<dyn Read + Send>)] {
                if let Some(mut pipe) = pipe {
                    let out = out.clone();
                    std::thread::spawn(move || {
                        let mut buf = [0u8; 4096];
                        loop {
                            match pipe.read(&mut buf) {
                                Ok(0) | Err(_) => break,
                                Ok(m) => {
                                    let mut g = out.lock().unwrap();
                                    g.push_str(&String::from_utf8_lossy(&buf[..m]));
                                    if g.len() > 200_000 { let cut = g.len() - 200_000; g.drain(..cut); }
                                }
                            }
                        }
                    });
                }
            }
            map.insert(id.clone(), Session { child, out, last_used: now() });
            Ok(json!({"session_id": id, "ok": true}))
        }
        "session_input" => {
            let mut g = SESSIONS.lock().unwrap();
            let map = g.as_mut().ok_or("세션 없음")?;
            prune_idle_sessions(map);
            let sess = map.get_mut(&s("session_id")).ok_or("세션 없음")?;
            sess.last_used = now();
            let stdin = sess.child.stdin.as_mut().ok_or("stdin 없음")?;
            writeln!(stdin, "{}", s("input")).map_err(|e| e.to_string())?;
            stdin.flush().map_err(|e| e.to_string())?;
            std::thread::sleep(std::time::Duration::from_millis(if n("wait_ms") == 0 { 800 } else { n("wait_ms").min(30_000) }));
            let mut out = sess.out.lock().unwrap();
            let text = std::mem::take(&mut *out);
            Ok(json!({"output": text}))
        }
        "session_read" => {
            let mut g = SESSIONS.lock().unwrap();
            let map = g.as_mut().ok_or("세션 없음")?;
            prune_idle_sessions(map);
            let sess = map.get_mut(&s("session_id")).ok_or("세션 없음")?;
            sess.last_used = now();
            let mut out = sess.out.lock().unwrap();
            Ok(json!({"output": std::mem::take(&mut *out)}))
        }
        "session_close" => {
            let mut g = SESSIONS.lock().unwrap();
            if let Some(map) = g.as_mut() {
                if let Some(mut sess) = map.remove(&s("session_id")) {
                    let _ = sess.child.kill();
                    let _ = sess.child.wait();
                }
            }
            Ok(json!({"ok": true}))
        }
        "git" => {
            let dir = s("dir_path");
            let sub = s("command");
            let parts = split_cli_args(&sub)?;
            let first = parts.first().map(|x| x.as_str()).unwrap_or("");
            if !matches!(first,
                         "status" | "diff" | "log" | "branch" | "show" | "add" | "commit" | "pull" | "push") {
                return Err("허용되지 않은 git 명령".into());
            }
            // PowerShell을 거치지 않고 git 바이너리에 인자 배열로 직접 실행(인젝션 차단)
            let mut c = Command::new("git");
            c.arg("-C").arg(&dir).args(&parts);
            no_window(&mut c);
            let out = c.stdin(Stdio::null()).output().map_err(|e| e.to_string())?;
            let cap = |b: &[u8]| String::from_utf8_lossy(&b[..b.len().min(24_000)]).into_owned();
            Ok(json!({"exit_code": out.status.code(), "stdout": cap(&out.stdout), "stderr": cap(&out.stderr)}))
        }
        "clipboard_get" => ps("Get-Clipboard"),
        "clipboard_set" => {
            // PowerShell을 띄우지 않고 네이티브 클립보드 API로 복사한다.
            if copy_to_clipboard(&s("text")) {
                Ok(json!({"ok": true, "chars": s("text").chars().count()}))
            } else {
                Err("clipboard_copy_failed".into())
            }
        }
        "windows_list" => ps("Get-Process | Where-Object MainWindowTitle | Select-Object Id,ProcessName,MainWindowTitle | ConvertTo-Json -Compress"),
        "window_focus" => ps(&format!(
            "$p = Get-Process -Id {}; Add-Type -Name W -Namespace N -MemberDefinition '[DllImport(\"user32.dll\")] public static extern bool SetForegroundWindow(IntPtr h);'; [N.W]::SetForegroundWindow($p.MainWindowHandle)",
            n("pid"))),
        "app_launch" => ps(&format!("Start-Process '{}'", s("target").replace('\'', "''"))),
        "open_url" => {
            let safe_url = valid_open_url(&s("url"))?;
            ps(&format!("Start-Process '{}'", safe_url))
        }
        "volume_set" => {
            let v = n("percent").min(100);
            ps(&format!("$o = New-Object -ComObject WScript.Shell; 1..50 | ForEach-Object {{ $o.SendKeys([char]174) }}; 1..{} | ForEach-Object {{ $o.SendKeys([char]175) }}", v / 2))
        }
        "sleep_pc" => ps("rundll32 powrprof.dll,SetSuspendState 0,1,0"),
        "system_status" => ps("Get-CimInstance Win32_OperatingSystem | Select-Object Caption,FreePhysicalMemory,TotalVisibleMemorySize,LastBootUpTime | ConvertTo-Json -Compress; Get-PSDrive C,D -ErrorAction SilentlyContinue | Select-Object Name,Used,Free | ConvertTo-Json -Compress"),
        "recycle_status" => ps("(New-Object -ComObject Shell.Application).NameSpace(0xA).Items() | Measure-Object | Select-Object Count | ConvertTo-Json -Compress"),
        "adb_devices" => {
            let mut c = Command::new("adb");
            c.args(["devices", "-l"]);
            no_window(&mut c);
            let out = c.stdin(Stdio::null()).output().map_err(|e| e.to_string())?;
            let cap = |b: &[u8]| String::from_utf8_lossy(&b[..b.len().min(24_000)]).into_owned();
            Ok(json!({"exit_code": out.status.code(), "stdout": cap(&out.stdout), "stderr": cap(&out.stderr)}))
        }
        "adb_shell" => {
            let serial = valid_adb_serial(&s("serial"))?;
            let cmd = s("command");
            if cmd.trim().is_empty() { return Err("adb_shell_command_empty".into()); }
            let mut c = Command::new("adb");
            c.args(["-s", &serial, "shell", &cmd]);
            no_window(&mut c);
            let out = c.stdin(Stdio::null()).output().map_err(|e| e.to_string())?;
            let cap = |b: &[u8]| String::from_utf8_lossy(&b[..b.len().min(24_000)]).into_owned();
            Ok(json!({"exit_code": out.status.code(), "stdout": cap(&out.stdout), "stderr": cap(&out.stderr)}))
        }
        "pc_click" => ps(&format!(
            "Add-Type -Name M -Namespace N -MemberDefinition '[DllImport(\"user32.dll\")] public static extern bool SetCursorPos(int x,int y); [DllImport(\"user32.dll\")] public static extern void mouse_event(uint f,uint x,uint y,uint d,IntPtr e);'; [N.M]::SetCursorPos({},{}); [N.M]::mouse_event(2,0,0,0,[IntPtr]::Zero); [N.M]::mouse_event(4,0,0,0,[IntPtr]::Zero)",
            n("x"), n("y"))),
        "pc_key" => ps(&format!("(New-Object -ComObject WScript.Shell).SendKeys('{}')", s("keys").replace('\'', "''"))),
        "pc_type" => pc_type(&s("text"), &s("mode"),
                             args.get("restore_clipboard").and_then(|v| v.as_bool()).unwrap_or(true)),
        "autostart_set" => {
            let on = args.get("enabled").and_then(|v| v.as_bool()).unwrap_or(true);
            if on {
                let exe = std::env::current_exe().map(|p| p.to_string_lossy().into_owned()).unwrap_or_default();
                ps(&format!("Set-ItemProperty -Path 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run' -Name NyangSonPC -Value '\"{}\"'", exe))
            } else {
                ps("Remove-ItemProperty -Path 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run' -Name NyangSonPC -ErrorAction SilentlyContinue")
            }
        }
        "script_find" => script_registry_bridge("find", args),
        "script_register" => script_registry_bridge("register", args),
        "script_run" => script_registry_bridge("run", args),
        _ => Err(format!("unknown_tool: {}", name)),
    }
}

fn script_registry_script_path() -> Option<PathBuf> {
    if let Ok(p) = std::env::var("SRT_SCRIPT_REGISTRY") {
        let pb = PathBuf::from(p);
        if pb.is_file() { return Some(pb); }
    }
    for cand in ["C:\\srt\\scripts\\script_registry.py", "scripts\\script_registry.py"] {
        let pb = PathBuf::from(cand);
        if pb.is_file() { return Some(pb); }
    }
    None
}

fn script_catalog_json_fallback(args: &Value) -> Result<Value, String> {
    let mut candidates = vec![PathBuf::from("C:\\srt\\data\\scripts_catalog.json")];
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("scripts_catalog.json"));
        }
    }
    let path = candidates.into_iter().find(|p| p.is_file())
        .ok_or_else(|| "script_registry_not_found: script_registry.py 및 scripts_catalog.json 없음".to_string())?;
    let raw = fs::read_to_string(&path).map_err(|e| e.to_string())?;
    let v: Value = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
    let q = args.get("query").and_then(|x| x.as_str()).unwrap_or("").trim().to_lowercase();
    let cat = args.get("category").and_then(|x| x.as_str()).unwrap_or("").trim().to_lowercase();
    let limit = args.get("limit").and_then(|x| x.as_u64()).unwrap_or(15).clamp(1, 100) as usize;
    let empty = Vec::new();
    let list = v.get("scripts").and_then(|x| x.as_array()).unwrap_or(&empty);
    let mut matched = Vec::new();
    for item in list {
        if !cat.is_empty() && item.get("category").and_then(|x| x.as_str()).unwrap_or("").to_lowercase() != cat {
            continue;
        }
        if !q.is_empty() {
            let hay = format!("{} {} {} {} {} {}",
                item.get("id").and_then(|x| x.as_str()).unwrap_or(""),
                item.get("name").and_then(|x| x.as_str()).unwrap_or(""),
                item.get("file_path").and_then(|x| x.as_str()).unwrap_or(""),
                item.get("summary").and_then(|x| x.as_str()).unwrap_or(""),
                item.get("tags").and_then(|x| x.as_str()).unwrap_or(""),
                item.get("related_docs").and_then(|x| x.as_str()).unwrap_or(""),
            ).to_lowercase();
            if !q.split_whitespace().any(|tok| hay.contains(tok)) {
                continue;
            }
        }
        matched.push(item.clone());
        if matched.len() >= limit { break; }
    }
    Ok(json!({
        "ok": true,
        "source": "json_fallback",
        "catalog_path": path.to_string_lossy(),
        "query": q,
        "count": matched.len(),
        "scripts": matched,
    }))
}

fn script_registry_bridge(subcmd: &str, args: &Value) -> Result<Value, String> {
    let script_path = match script_registry_script_path() {
        Some(p) => p,
        None => {
            if subcmd == "find" {
                return script_catalog_json_fallback(args);
            }
            return Err("script_registry_not_found: C:\\srt\\scripts\\script_registry.py 없음".into());
        }
    };
    let mut payload = args.clone();
    if let Some(obj) = payload.as_object_mut() {
        obj.remove("ack_manual_version");
        if subcmd == "register" && obj.get("author_ai").and_then(|v| v.as_str()).unwrap_or("").is_empty() {
            obj.insert("author_ai".into(), json!("pc-nyangson"));
        }
        if subcmd == "run" && obj.get("ai_client").and_then(|v| v.as_str()).unwrap_or("").is_empty() {
            obj.insert("ai_client".into(), json!("pc-nyangson"));
        }
    }
    let tmp_path = std::env::temp_dir().join(format!("nyangson_sreg_{}_{}.json", std::process::id(), now()));
    fs::write(&tmp_path, payload.to_string()).map_err(|e| e.to_string())?;
    let mut cmd = Command::new("python");
    cmd.args([
        script_path.to_string_lossy().as_ref(),
        subcmd,
        "--json-file",
        tmp_path.to_string_lossy().as_ref(),
    ]);
    #[cfg(windows)]
    no_window(&mut cmd);
    let out = cmd.stdin(Stdio::null()).output();
    let _ = fs::remove_file(&tmp_path);
    let out = match out {
        Ok(o) => o,
        Err(e) => {
            if subcmd == "find" {
                return script_catalog_json_fallback(args);
            }
            return Err(format!("script_registry_exec_failed: {}", e));
        }
    };
    let stdout = String::from_utf8_lossy(&out.stdout).trim().to_string();
    let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
    if let Ok(v) = serde_json::from_str::<Value>(&stdout) {
        if v.get("ok").and_then(|x| x.as_bool()) == Some(false) {
            return Err(v.to_string());
        }
        return Ok(v);
    }
    if !out.status.success() {
        return Err(format!("script_registry_exit_{}: {} {}", out.status.code().unwrap_or(-1), stdout, stderr));
    }
    Ok(json!({"ok": true, "stdout": stdout, "stderr": stderr}))
}


#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn relay_recheck_is_one_minute() {
        assert_eq!(RELAY_RECHECK_SECS, 60);
    }

    fn ip(s: &str) -> std::net::IpAddr { s.parse().unwrap() }


    #[test]
    fn script_registry_tools_registered() {
        let tools = tool_list();
        let names: Vec<&str> = tools["tools"].as_array().unwrap().iter()
            .filter_map(|t| t["name"].as_str()).collect();
        assert!(names.contains(&"script_find"));
        assert!(names.contains(&"script_register"));
        assert!(names.contains(&"script_run"));
        assert!(!is_write_tool("script_find"));
        assert!(is_write_tool("script_register"));
        assert!(is_write_tool("script_run"));
    }

    #[test]
    fn security_guards_block_sensitive_paths_and_injections() {
        assert!(is_sensitive_path("C:\\Users\\tinal\\AppData\\Local\\pc-nyangson\\relay.json").is_some());
        assert!(is_sensitive_path("C:\\Users\\tinal\\AppData\\Roaming\\pc-nyangson\\config.json").is_some());
        assert!(is_sensitive_path("C:\\Users\\tinal\\.ssh\\id_ed25519").is_some());
        assert!(is_sensitive_path("C:\\Users\\tinal\\.aws\\credentials").is_some());
        assert!(is_sensitive_path("C:\\Users\\tinal\\AppData\\Local\\Google\\Chrome\\User Data\\Default\\Login Data").is_some());
        assert!(is_sensitive_path("C:\\srt\\README.md").is_none());

        assert!(valid_open_url("https://forsys02.github.io/jarvis-phone/").is_ok());
        assert!(valid_open_url("http://127.0.0.1:18790/ui").is_ok());
        assert!(valid_open_url("file:///C:/Windows/System32/calc.exe").is_err());
        assert!(valid_open_url("calc.exe").is_err());
        assert!(valid_open_url("https://example.com/'calc").is_err());

        assert!(valid_adb_serial("192.168.100.68:5555").is_ok());
        assert!(valid_adb_serial("R3CW12345AB").is_ok());
        assert!(valid_adb_serial("192.168.100.68:5555; calc").is_err());
        assert!(valid_adb_serial("$(whoami)").is_err());

        let args = split_cli_args("commit -m \"hello world\" --stat").unwrap();
        assert_eq!(args, vec!["commit", "-m", "hello world", "--stat"]);
        assert!(split_cli_args("commit -m \"unterminated").is_err());
    }

    #[test]
    fn tray_paw_icon_and_dashboard_nonce() {
        let active = dashboard::render_tray_icon([0x9B, 0x59, 0xB6, 0xFF], false);
        let paused = dashboard::render_tray_icon([0x9B, 0x59, 0xB6, 0xFF], true);
        assert_eq!(active.len(), 32 * 32 * 4);
        assert_eq!(paused.len(), 32 * 32 * 4);
        assert_ne!(active, paused);

        let nonce = dashboard::ui_nonce();
        assert_eq!(nonce.len(), 48);
        assert!(dashboard::verify_ui_nonce(nonce));
        assert!(!dashboard::verify_ui_nonce("wrong"));
        assert!(dashboard::render_dashboard_html().contains(nonce));
    }

    #[test]
    fn run_command_enforces_timeout() {
        #[cfg(windows)]
        let res = run_command_with_timeout("Start-Sleep -Seconds 5", 1);
        #[cfg(not(windows))]
        let res = run_command_with_timeout("sleep 5", 1);
        assert!(res.is_err());
        assert!(res.unwrap_err().contains("command_timeout"));
    }

    #[test]
    fn temp_peer_ttl_isolation_and_read_only() {
        temp_peers::clear_for_test();
        // 전체 공개 대역 거부
        assert!(temp_peers::validate_cidr("0.0.0.0/0").is_err());
        assert!(temp_peers::validate_cidr("10.0.0.0/4").is_err());
        assert!(temp_peers::validate_cidr("not-an-ip").is_err());

        let tok_a = sha256_hex("nst_secret_a");
        let tok_b = sha256_hex("nst_secret_b");
        let g = temp_peers::add_grant("100.88.1.10", "Claude 임시", 10, true, tok_a.clone(), 1000).unwrap();
        let id = g["id"].as_str().unwrap().to_string();

        // 허용 IP + 일치 토큰만 통과
        assert!(temp_peers::peer_allowed(&ip("100.88.1.10"), 1200));
        assert!(!temp_peers::peer_allowed(&ip("100.88.1.11"), 1200));
        let auth = temp_peers::authenticate(&ip("100.88.1.10"), &tok_a, 1200).unwrap();
        assert_eq!(auth.read_only, true);
        // 다른 IP에서 같은 토큰 거부
        assert!(temp_peers::authenticate(&ip("100.88.1.11"), &tok_a, 1200).is_none());
        // 같은 IP에서 다른 토큰 거부
        assert!(temp_peers::authenticate(&ip("100.88.1.10"), &tok_b, 1200).is_none());
        // 만료 후 자동 거부
        assert!(!temp_peers::peer_allowed(&ip("100.88.1.10"), 1600));
        assert!(temp_peers::authenticate(&ip("100.88.1.10"), &tok_a, 1600).is_none());

        // 즉시 해제
        let g2 = temp_peers::add_grant("203.0.113.0/24", "NAT AI", 5, true, tok_b.clone(), 2000).unwrap();
        let id2 = g2["id"].as_str().unwrap();
        assert!(temp_peers::authenticate(&ip("203.0.113.42"), &tok_b, 2010).is_some());
        assert!(temp_peers::revoke_grant(id2));
        assert!(temp_peers::authenticate(&ip("203.0.113.42"), &tok_b, 2010).is_none());
        let _ = id;

        // read_only_grant=true는 쓰기 도구를 무조건 거부
        let cfg = Config {
            bind: "127.0.0.1:0".into(),
            token_sha256: sha256_hex("perm"),
            allow_write: true,
            allow_lan: false,
            network_mode: "tailscale".into(),
            owner_only: true,
            bound_peer_ips: vec!["100.117.7.13".into()],
            https_bound_peer_ips: vec![],
            bound_label: "test".into(),
            direct_enabled: false,
            upnp_enabled: false,
            mobile_relay_enabled: false,
            mobile_token_sha256: String::new(),
            log_path: std::env::temp_dir().join("nyangson_tp_audit.log"),
            started: 1000,
        };
        let err = call_tool_with_access(&cfg, "run_command", &json!({"command": "echo hi", "ack_manual_version": MANUAL_VERSION}), true).unwrap_err();
        assert!(err.contains("temp_peer_read_only"));
        let st = call_tool_with_access(&cfg, "get_status", &json!({}), true).unwrap();
        assert_eq!(st["name"], "pc-nyangson");
        temp_peers::clear_for_test();
    }

    #[test]
    fn pc_type_tool_registered_as_write() {
        let tools = tool_list();
        let names: Vec<&str> = tools["tools"].as_array().unwrap().iter()
            .filter_map(|t| t["name"].as_str()).collect();
        assert!(names.contains(&"pc_type"));
        assert!(is_write_tool("pc_type"));
        // 빈 본문·모르는 모드는 정직하게 거부 (거짓 성공 없음)
        assert!(pc_type("", "paste", true).is_err());
        assert!(pc_type("x", "bogus", true).is_err());
    }

    #[test]
    fn tray_state_colors_by_path() {
        // 다이렉트 최근 성공 = 파랑, 릴레이보다 우선
        let (s, c, t) = tray_state(true, 1000, 0, 1100);
        assert_eq!(s, "direct"); assert_eq!(c, [0x2E, 0x86, 0xDE, 0xFF]);
        assert!(t.contains("다이렉트"));
        // 테일스케일 최근 성공 = 보라, 글자 표시
        let (s, c, t) = tray_state(true, 0, 1000, 1100);
        assert_eq!(s, "tailscale"); assert_eq!(c, [0x9B, 0x59, 0xB6, 0xFF]);
        assert_eq!(t, "냥손PC · 테일스케일 연결됨");
        // 우선순위: 테일스케일 1순위 > 다이렉트 2순위 (최근 순서 무관)
        let (s, _, _) = tray_state(false, 1000, 1050, 1100);
        assert_eq!(s, "tailscale");
        let (s, _, _) = tray_state(false, 1050, 1000, 1100);
        assert_eq!(s, "tailscale");
        // 유휴(접속 없음)에도 망 가능하면 보라 유지, 릴레이보다 우선
        let (s, c, _) = tray_state_avail(true, 0, 0, 5000, true);
        assert_eq!(s, "tailscale"); assert_eq!(c, [0x9B, 0x59, 0xB6, 0xFF]);
        // 망 불가 + 다이렉트 최근 = 파랑, 망 불가+릴레이 = 녹색
        let (s, _, _) = tray_state_avail(true, 1000, 0, 1100, false);
        assert_eq!(s, "direct");
        assert!(is_tailnet_ip_str("100.98.87.43"));
        assert!(!is_tailnet_ip_str("192.168.0.1"));
        assert_eq!(TAILSCALE_CHECK_SECS, 60);
        // 다이렉트 오래됨 + 릴레이 연결 = 녹색
        let (s, c, t) = tray_state(true, 1000, 0, 1000 + DIRECT_RECENT_SEC + 1);
        assert_eq!(s, "relay"); assert_eq!(c, [0x2E, 0xCC, 0x71, 0xFF]);
        assert!(t.contains("릴레이"));
        // 테일스케일 오래됨 + 릴레이 없음 = 주황 끊김
        let (s, c, t) = tray_state(false, 0, 1000, 1000 + DIRECT_RECENT_SEC + 1);
        assert_eq!(s, "disconnected"); assert_eq!(c, [0xE8, 0x8B, 0x3A, 0xFF]);
        assert!(t.contains("끊김"));
        // 전부 없음 = 주황 끊김
        let (s, c, t) = tray_state(false, 0, 0, 5000);
        assert_eq!(s, "disconnected"); assert_eq!(c, [0xE8, 0x8B, 0x3A, 0xFF]);
        assert!(t.contains("끊김"));
    }

    #[test]
    fn tray_age_text_minute_buckets() {
        // 같은 분 구간에서는 글자가 같아야 메뉴가 번쩍이지 않는다.
        assert_eq!(tray_age_text(0), "1분 이내");
        assert_eq!(tray_age_text(2), tray_age_text(59));
        assert_eq!(tray_age_text(60), "1분 전");
        assert_eq!(tray_age_text(119), tray_age_text(60));
        assert_eq!(tray_age_text(600), "10분 전");
    }

    #[test]
    fn relay_url_validation() {
        assert_eq!(valid_relay_url("https://abc.lhr.life/").as_deref(),
                   Some("https://abc.lhr.life"));
        assert_eq!(valid_relay_url("http://127.0.0.1:8787").as_deref(),
                   Some("http://127.0.0.1:8787"));
        assert_eq!(valid_relay_url("http://localhost:8787").as_deref(),
                   Some("http://localhost:8787"));
        // http 공개 주소·자격 정보·쿼리는 거부
        assert!(valid_relay_url("http://abc.lhr.life").is_none());
        assert!(valid_relay_url("https://user:pw@abc.lhr.life").is_none());
        assert!(valid_relay_url("https://abc.lhr.life/?x=1").is_none());
        assert!(valid_relay_url("").is_none());
        assert!(valid_relay_url("ftp://abc.lhr.life").is_none());
    }

    #[test]
    fn relay_config_merge_token_gate() {
        let dir = std::env::temp_dir().join(format!(
            "nyangson-relay-test-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let path = dir.join("relay.json");
        let _ = fs::remove_file(&path);
        let token = "a".repeat(64);
        let hash = sha256_hex(&token);
        // 토큰 불일치는 아무것도 쓰지 않고 거부
        assert_eq!(merge_relay_config(&path, "https://a.lhr.life",
                                      Some(&"b".repeat(64)), &hash)
                   .unwrap_err(), "relay_token_mismatch");
        assert!(!path.exists());
        // http 공개 주소 거부
        assert!(merge_relay_config(&path, "http://a.lhr.life",
                                   Some(&token), &hash).is_err());
        assert!(!path.exists());
        // 일치하면 url+token 기록, 반환값에 토큰 없음
        let out = merge_relay_config(&path, "https://a.lhr.life/",
                                     Some(&token), &hash).unwrap();
        assert_eq!(out["relay_url"], "https://a.lhr.life");
        assert_eq!(out["relay_token_set"], true);
        assert!(!out.to_string().contains(&token));
        // 토큰 생략 시 기존 토큰 유지하고 주소만 교체
        let out = merge_relay_config(&path, "https://b.lhr.life",
                                     None, &hash).unwrap();
        assert_eq!(out["relay_token_set"], true);
        let saved: Value = serde_json::from_str(
            &fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!(saved["url"], "https://b.lhr.life");
        assert_eq!(saved["token"], token);
        // 도구 등록·쓰기 등급
        let tools = tool_list();
        let names: Vec<&str> = tools["tools"].as_array().unwrap().iter()
            .filter_map(|t| t["name"].as_str()).collect();
        assert!(names.contains(&"relay_config_set"));
        assert!(is_write_tool("relay_config_set"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn audit_redacts_token_keys() {
        let args = json!({"url": "https://a.lhr.life",
                          "token": "deadbeef",
                          "nested": {"pc_token": "cafe", "ok": 1},
                          "list": [{"password": "pw"}]});
        let redacted = redact_args_for_audit(&args).to_string();
        assert!(!redacted.contains("deadbeef"));
        assert!(!redacted.contains("cafe"));
        assert!(!redacted.contains("\"pw\""));
        assert!(redacted.contains("https://a.lhr.life"));
        assert!(redacted.contains("<redacted>"));
    }

    #[test]
    fn toggle_label_shows_state() {
        assert_eq!(toggle_label("쓰기 도구 허용", true), "쓰기 도구 허용 — ● 켜짐");
        assert_eq!(toggle_label("쓰기 도구 허용", false), "쓰기 도구 허용 — ○ 꺼짐");
    }

    #[test]
    fn desktop_shortcut_script_targets_installed_exe() {
        let target = Path::new("C:\\Users\\a'b\\AppData\\Local\\pc-nyangson\\pc-nyangson.exe");
        let script = desktop_shortcut_script(target, None);
        // 실제 바탕화면(OneDrive 리디렉션 포함)을 묻고, 이름은 냥손PC.lnk
        assert!(script.contains("[Environment]::GetFolderPath('Desktop')"));
        assert!(script.contains("'냥손PC.lnk'"));
        // 경로의 작은따옴표는 PowerShell식으로 이스케이프
        assert!(script.contains("C:\\Users\\a''b\\AppData\\Local\\pc-nyangson\\pc-nyangson.exe"));
        assert!(script.contains("$s.TargetPath"));
        assert!(script.contains("$s.Save()"));
        // 바탕화면 폴더 지정 시 그 폴더를 쓴다
        let script2 = desktop_shortcut_script(target, Some(Path::new("D:\\Desk")));
        assert!(script2.contains("$desktop = 'D:\\Desk'"));
        assert!(!script2.contains("GetFolderPath"));
    }

    #[test]
    fn bound_peer_only_exact_match() {
        let bound = vec!["100.88.10.20".to_string()];
        assert!(peer_allowed(&ip("100.88.10.20"), false, &bound, true));
        // 다른 테일넷 노드(구름이 VM 등), 루프백, LAN은 토큰과 무관하게 거부
        assert!(!peer_allowed(&ip("100.88.10.21"), false, &bound, true));
        assert!(!peer_allowed(&ip("127.0.0.1"), false, &bound, true));
        assert!(!peer_allowed(&ip("192.168.0.10"), true, &bound, true));
        // health는 루프백만 예외
        assert!(health_allowed(&ip("127.0.0.1"), false, &bound, true));
        assert!(!health_allowed(&ip("100.88.10.21"), false, &bound, true));
    }

    #[test]
    fn unbound_keeps_old_rules() {
        assert!(peer_allowed(&ip("100.100.1.2"), false, &[], false));
        assert!(peer_allowed(&ip("127.0.0.1"), false, &[], false));
        assert!(!peer_allowed(&ip("192.168.0.10"), false, &[], false));
        assert!(peer_allowed(&ip("192.168.0.10"), true, &[], false));
        assert!(!peer_allowed(&ip("8.8.8.8"), true, &[], false));
    }

    #[test]
    fn ssdp_and_upnp_parse() {
        let resp = "HTTP/1.1 200 OK\r\nLOCATION: http://192.168.0.1:1900/rootDesc.xml\r\nST: x\r\n";
        assert_eq!(ssdp_location(resp).unwrap(), "http://192.168.0.1:1900/rootDesc.xml");
        let xml = "<service><serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType><controlURL>/ctl/IPConn</controlURL></service>";
        let (url, svc) = upnp_control(xml, "http://192.168.0.1:1900/rootDesc.xml").unwrap();
        assert_eq!(url, "http://192.168.0.1:1900/ctl/IPConn");
        assert!(svc.contains("WANIPConnection"));
        assert_eq!(xml_tag("<NewInternalClient>192.168.0.10</NewInternalClient>", "NewInternalClient"), Some("192.168.0.10"));
    }

    #[test]
    fn direct_peer_gate() {
        // direct를 켜도 출발지 검사는 풀리지 않는다.
        assert!(!peer_allowed_direct(&ip("8.8.8.8"), false, &[], true, true));
        assert!(!peer_allowed_direct(&ip("8.8.8.8"), false, &[], true, false));
        let bound = vec!["100.88.10.20".to_string()];
        assert!(peer_allowed_direct(&ip("100.88.10.20"), false, &bound, true, true));
        assert!(!peer_allowed_direct(&ip("100.88.10.21"), false, &bound, true, true));
        // owner_only인데 bound가 비면 fail-closed
        assert!(!peer_allowed(&ip("100.100.1.2"), false, &[], true));
    }

    #[test]
    fn https_peer_gate() {
        // 목록 비고 인증서 없으면 전부 거부, 루프백만 예외
        assert!(!https_peer_allowed(&ip("8.8.8.8"), &[], false));
        assert!(https_peer_allowed(&ip("127.0.0.1"), &[], false));
        // mTLS 인증서 검증된 출발지는 egress IP와 무관하게 허용
        assert!(https_peer_allowed(&ip("8.8.8.8"), &[], true));
        // 정확 일치와 CIDR
        let bound = vec!["203.0.113.7".to_string(), "198.51.100.0/24".to_string()];
        assert!(https_peer_allowed(&ip("203.0.113.7"), &bound, false));
        assert!(https_peer_allowed(&ip("198.51.100.9"), &bound, false));
        assert!(!https_peer_allowed(&ip("203.0.113.8"), &bound, false));
        assert!(!https_peer_allowed(&ip("198.51.101.9"), &bound, false));
        let v = json!(["203.0.113.7", "junk", "198.51.100.0/24", "203.0.113.7"]);
        assert_eq!(normalize_https_bound_ips(Some(&v)),
                   vec!["203.0.113.7".to_string(), "198.51.100.0/24".to_string()]);
    }

    #[test]
    fn normalize_bound_ips_tailnet_only() {
        let v = json!(["100.88.10.20", "192.168.0.1", "8.8.8.8",
                       "100.88.10.20", "fd7a:115c:a1e0::1", "junk"]);
        assert_eq!(normalize_bound_ips(Some(&v)),
                   vec!["100.88.10.20".to_string(),
                        "fd7a:115c:a1e0::1".to_string()]);
    }

    #[test]
    fn https_keep_alive_rules() {
        assert!(https_keep_alive("HTTP/1.1", ""));
        assert!(https_keep_alive("HTTP/1.1", "keep-alive"));
        assert!(!https_keep_alive("HTTP/1.1", "close"));
        assert!(!https_keep_alive("HTTP/1.1", "Keep-Alive, Close"));
        assert!(!https_keep_alive("HTTP/1.0", ""));
        assert!(https_keep_alive("HTTP/1.0", "keep-alive"));
    }

    #[test]
    fn upnp_failure_hint_guides_fallback() {
        let conflict = upnp_failure_hint(8989, "upnp_code=Some(718) ConflictInMappingEntry");
        assert!(conflict.contains("8989"));
        assert!(conflict.contains("건드리지 않았"));
        assert!(conflict.contains("수동 포트포워딩"));
        assert!(conflict.contains("테일넷/릴레이 폴백"));
        let generic = upnp_failure_hint(8988, "ssdp_no_response");
        assert!(generic.contains("8988"));
        assert!(generic.contains("수동 포트포워딩"));
        assert!(generic.contains("테일넷/릴레이 폴백"));
    }
}


// ---- 직접 서버: UPnP 포트 매핑 + 모바일 기생 중계 ----
// UPnP IGD: SSDP 탐색 -> 장치 설명 XML -> WANIP/WANPPPConnection
// SOAP AddPortMapping -> GetSpecificPortMapping 검증 -> 주기 갱신.
// 성공은 검증 응답으로만 표시한다(거짓 성공 금지).

static UPNP_STATUS_BY_PORT: std::sync::Mutex<Option<std::collections::BTreeMap<u16, Value>>> = std::sync::Mutex::new(None);

/// UPnP 자동 개방 실패 시 사용자 안내(순수 함수, 테스트 대상).
/// ConflictInMappingEntry(718)는 기존 매핑(수동 포함)과의 충돌이라
/// 기존 매핑을 지우거나 덮지 않는다. 폴백 순서는 수동 포트포워딩
/// 안내 -> 테일넷 -> 릴레이이며, 실패를 mapped로 표시하지 않는다.
fn upnp_failure_hint(port: u16, error: &str) -> String {
    if error.contains("718") || error.contains("ConflictInMappingEntry")
        || error.contains("upnp_conflict_other_host") {
        format!("공유기에 포트 {} 매핑이 이미 있어 UPnP 자동 개방이 거부됐어요(ConflictInMappingEntry). 기존 매핑은 건드리지 않았어요. 그 매핑이 이 PC를 가리키면 그대로 쓰면 되고, 아니면 공유기에서 외부 {} -> 이 PC 내부 IP:{} TCP 수동 포트포워딩으로 바꿔 주세요. 그 전까지는 테일넷/릴레이 폴백으로 붙어요.", port, port, port)
    } else {
        format!("UPnP 자동 개방에 실패했어요. 공유기에서 외부 {} -> 이 PC 내부 IP:{} TCP 수동 포트포워딩을 해 주세요(PC 내부 IP는 DHCP 예약으로 고정 권장). 그 전까지는 테일넷/릴레이 폴백으로 붙어요.", port, port)
    }
}

fn upnp_status_json() -> Value {
    let g = UPNP_STATUS_BY_PORT.lock().unwrap();
    match &*g {
        Some(map) if !map.is_empty() => {
            let mut ports = serde_json::Map::new();
            let mut primary = None;
            for (p, v) in map.iter() {
                ports.insert(p.to_string(), v.clone());
                if primary.is_none() || *p == active_https_port_read() {
                    primary = Some(v.clone());
                }
            }
            let mut top = primary.unwrap_or_else(|| json!({"state": "off"}));
            if let Some(obj) = top.as_object_mut() {
                obj.insert("ports".into(), Value::Object(ports));
            }
            top
        }
        _ => json!({"state": "off"}),
    }
}
fn set_upnp_status_port(port: u16, v: Value) {
    let mut g = UPNP_STATUS_BY_PORT.lock().unwrap();
    g.get_or_insert_with(std::collections::BTreeMap::new).insert(port, v);
}
static ACTIVE_HTTPS_PORT: std::sync::atomic::AtomicU16 = std::sync::atomic::AtomicU16::new(HTTPS_PORT);
static OWNED_UPNP_LEASES: std::sync::Mutex<Option<Vec<(String, String, u16)>>> = std::sync::Mutex::new(None);

fn active_https_port_read() -> u16 {
    ACTIVE_HTTPS_PORT.load(Ordering::Relaxed)
}

fn record_owned_upnp_lease(control: &str, service: &str, port: u16) {
    let mut g = OWNED_UPNP_LEASES.lock().unwrap();
    let list = g.get_or_insert_with(Vec::new);
    let key = (control.to_string(), service.to_string(), port);
    if !list.contains(&key) {
        list.push(key);
    }
}

/// 종료 시 이 인스턴스가 직접 생성한 동적 UPnP 리스만 삭제한다(정적 lease=0 규칙 보존).
#[allow(dead_code)]
fn upnp_cleanup_owned() {
    let leases = OWNED_UPNP_LEASES.lock().unwrap().take().unwrap_or_default();
    for (ctrl, svc, port) in leases {
        let _ = soap_call_detailed(&ctrl, &svc, "DeletePortMapping", &format!(
            "<NewRemoteHost></NewRemoteHost><NewExternalPort>{}</NewExternalPort><NewProtocol>TCP</NewProtocol>",
            port
        ));
    }
}

fn xml_tag<'a>(xml: &'a str, tag: &str) -> Option<&'a str> {
    let open = format!("<{}>", tag);
    let close = format!("</{}>", tag);
    let s = xml.find(&open)? + open.len();
    let e = xml[s..].find(&close)? + s;
    Some(xml[s..e].trim())
}

/// SSDP 응답에서 LOCATION 헤더 추출(순수 함수, 테스트 대상).
fn ssdp_location(resp: &str) -> Option<String> {
    for line in resp.lines() {
        let mut parts = line.splitn(2, ':');
        if let (Some(k), Some(v)) = (parts.next(), parts.next()) {
            if k.trim().eq_ignore_ascii_case("location") {
                let v = v.trim();
                if v.starts_with("http://") || v.starts_with("https://") {
                    return Some(v.to_string());
                }
            }
        }
    }
    None
}

/// 활성 RFC1918 LAN IPv4 후보 탐색 (Tailscale 100.64/10, 루프백, APIPA 제외).
fn active_lan_ipv4s() -> Vec<std::net::Ipv4Addr> {
    let mut out = Vec::new();
    if let Ok(explicit) = std::env::var("PC_NYANGSON_UPNP_BIND_IP") {
        if let Ok(ip) = explicit.trim().parse::<std::net::Ipv4Addr>() {
            return vec![ip];
        }
    }
    for target in ["1.1.1.1:80", "8.8.8.8:80", "192.168.100.1:80", "192.168.0.1:80", "192.168.1.1:80"] {
        if let Ok(sock) = std::net::UdpSocket::bind("0.0.0.0:0") {
            if sock.connect(target).is_ok() {
                if let Ok(addr) = sock.local_addr() {
                    if let std::net::IpAddr::V4(v4) = addr.ip() {
                        let o = v4.octets();
                        let is_cgnat_or_ts = o[0] == 100 && (64..=127).contains(&o[1]);
                        let is_rfc1918 = o[0] == 10
                            || (o[0] == 172 && (16..=31).contains(&o[1]))
                            || (o[0] == 192 && o[1] == 168);
                        if is_rfc1918 && !is_cgnat_or_ts && !out.contains(&v4) {
                            out.push(v4);
                        }
                    }
                }
            }
        }
    }
    out
}

/// 장치 설명 XML의 <service> 블록 범위 안에서만 controlURL을 추출한다.
fn upnp_control(xml: &str, base: &str) -> Option<(String, String)> {
    let wanted = [
        "urn:schemas-upnp-org:service:WANIPConnection:2",
        "urn:schemas-upnp-org:service:WANIPConnection:1",
        "urn:schemas-upnp-org:service:WANPPPConnection:1",
    ];
    let mut blocks = Vec::new();
    let mut rest = xml;
    while let Some(s) = rest.find("<service>") {
        let after = &rest[s..];
        let Some(e) = after.find("</service>") else { break };
        blocks.push(&after[..e + "</service>".len()]);
        rest = &after[e + "</service>".len()..];
    }
    for svc in wanted {
        for blk in &blocks {
            if xml_tag(blk, "serviceType") == Some(svc) {
                if let Some(ctrl) = xml_tag(blk, "controlURL") {
                    let url = if ctrl.starts_with("http") { ctrl.to_string() }
                        else if let Some(scheme_end) = base.find("://") {
                            let r = &base[scheme_end + 3..];
                            let host = r.split('/').next().unwrap_or("");
                            format!("{}://{}{}", &base[..scheme_end], host,
                                    if ctrl.starts_with('/') { ctrl.to_string() }
                                    else { format!("/{}", ctrl) })
                        } else { return None; };
                    return Some((url, svc.to_string()));
                }
            }
        }
    }
    None
}

fn local_ip_toward(gateway_host: &str) -> Option<String> {
    use std::net::UdpSocket;
    let gw_ip: Option<std::net::Ipv4Addr> = gateway_host.rsplit_once(':')
        .and_then(|(h, _)| h.parse().ok());
    if let Ok(sock) = UdpSocket::bind("0.0.0.0:0") {
        if sock.connect(gateway_host).is_ok() {
            if let Ok(addr) = sock.local_addr() {
                if let std::net::IpAddr::V4(v4) = addr.ip() {
                    let o = v4.octets();
                    let is_cgnat = o[0] == 100 && (64..=127).contains(&o[1]);
                    let is_rfc1918 = o[0] == 10
                        || (o[0] == 172 && (16..=31).contains(&o[1]))
                        || (o[0] == 192 && o[1] == 168);
                    if is_rfc1918 && !is_cgnat {
                        return Some(v4.to_string());
                    }
                }
            }
        }
    }
    // 테일스케일 라우트가 LAN 대역을 가로채면 UDP connect가 테일넷 IP를
    // 골라 UPnP 소유권 검사가 자기 매핑을 남의 것으로 오판한다.
    // 게이트웨이와 같은 /24인 LAN IP를 우선 고른다.
    let lans = active_lan_ipv4s();
    if let Some(gw) = gw_ip {
        let g = gw.octets();
        if let Some(ip) = lans.iter().find(|ip| {
            let o = ip.octets(); o[0] == g[0] && o[1] == g[1] && o[2] == g[2]
        }) {
            return Some(ip.to_string());
        }
    }
    lans.first().map(|ip| ip.to_string())
}

#[derive(Debug)]
struct SoapFault {
    http_status: Option<u16>,
    error_code: Option<u16>,
    description: String,
}

impl std::fmt::Display for SoapFault {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "http={:?} upnp_code={:?} desc={}", self.http_status, self.error_code, self.description)
    }
}

fn soap_call_detailed(control: &str, service: &str, action: &str, args: &str)
    -> Result<String, SoapFault> {
    let body = format!(
        "<?xml version=\"1.0\"?><s:Envelope xmlns:s=\"http://schemas.xmlsoap.org/soap/envelope/\" s:encodingStyle=\"http://schemas.xmlsoap.org/soap/encoding/\"><s:Body><u:{a} xmlns:u=\"{svc}\">{args}</u:{a}></s:Body></s:Envelope>",
        a = action, svc = service, args = args);
    match ureq::post(control)
        .set("Content-Type", "text/xml; charset=\"utf-8\"")
        .set("SOAPAction", &format!("\"{}#{}\"", service, action))
        .timeout(std::time::Duration::from_secs(8))
        .send_string(&body)
    {
        Ok(resp) => resp.into_string().map_err(|e| SoapFault {
            http_status: None, error_code: None, description: e.to_string()
        }),
        Err(ureq::Error::Status(status, resp)) => {
            let text = resp.into_string().unwrap_or_default();
            let code = xml_tag(&text, "errorCode").and_then(|s| s.parse::<u16>().ok());
            let desc = xml_tag(&text, "errorDescription").unwrap_or("soap_error").to_string();
            Err(SoapFault { http_status: Some(status), error_code: code, description: desc })
        }
        Err(e) => Err(SoapFault { http_status: None, error_code: None, description: e.to_string() }),
    }
}

fn soap_call(control: &str, service: &str, action: &str, args: &str)
    -> Result<String, String> {
    soap_call_detailed(control, service, action, args)
        .map_err(|e| format!("soap_{}: {}", action, e))
}

/// UPnP 매핑 1회 시도. 검증(GetSpecificPortMapping)까지 통과해야 ok.
fn ssdp_discover_locations() -> Vec<String> {
    use std::net::UdpSocket;
    let mut locs = Vec::new();
    let mut bind_ips: Vec<std::net::IpAddr> = active_lan_ipv4s()
        .into_iter().map(std::net::IpAddr::V4).collect();
    if bind_ips.is_empty() {
        bind_ips.push(std::net::IpAddr::V4(std::net::Ipv4Addr::UNSPECIFIED));
    }
    for bind_ip in bind_ips {
        let Ok(sock) = UdpSocket::bind((bind_ip, 0)) else { continue };
        let _ = sock.set_read_timeout(Some(std::time::Duration::from_millis(1800)));
        for st in ["urn:schemas-upnp-org:device:InternetGatewayDevice:2",
                   "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
                   "urn:schemas-upnp-org:service:WANIPConnection:1"] {
            let msg = format!("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\nST: {}\r\n\r\n", st);
            let _ = sock.send_to(msg.as_bytes(), "239.255.255.250:1900");
            let mut buf = [0u8; 8192];
            for _ in 0..4 {
                match sock.recv_from(&mut buf) {
                    Ok((n, _)) => {
                        if let Some(loc) = ssdp_location(&String::from_utf8_lossy(&buf[..n])) {
                            if !locs.contains(&loc) { locs.push(loc); }
                        }
                    }
                    Err(_) => break,
                }
            }
            if !locs.is_empty() { break; }
        }
        if !locs.is_empty() { break; }
    }
    locs
}

fn upnp_map_once(port: u16) -> Result<Value, String> {
    let locs = ssdp_discover_locations();
    let location = locs.into_iter().next().ok_or("upnp_gateway_not_found")?;
    let desc = ureq::get(&location)
        .timeout(std::time::Duration::from_secs(8)).call()
        .map_err(|e| format!("upnp_desc: {}", e))?
        .into_string().map_err(|e| e.to_string())?;
    let (control, service) = upnp_control(&desc, &location)
        .ok_or("upnp_control_url_not_found")?;
    let hostport = location.split("://").nth(1)
        .and_then(|r| r.split('/').next()).unwrap_or("").to_string();
    let internal = local_ip_toward(&hostport).ok_or("upnp_local_ip_unknown")?;
    let lease: u32 = std::env::var("PC_NYANGSON_UPNP_LEASE_SEC").ok()
        .and_then(|v| v.parse().ok()).unwrap_or(3600);
    // 사전 소유권 검사: 다른 PC가 점유 중이면 절대 덮어쓰지 않는다.
    match soap_call_detailed(&control, &service, "GetSpecificPortMappingEntry", &format!(
        "<NewRemoteHost></NewRemoteHost><NewExternalPort>{}</NewExternalPort><NewProtocol>TCP</NewProtocol>", port)) {
        Ok(existing) => {
            let got_client = xml_tag(&existing, "NewInternalClient").unwrap_or("");
            let got_lease = xml_tag(&existing, "NewLeaseDuration").unwrap_or("0");
            if got_client != internal {
                return Err(format!("upnp_conflict_other_host: {} owns port {}", got_client, port));
            }
            if got_lease == "0" {
                let external_ip = soap_call(&control, &service, "GetExternalIPAddress", "")
                    .ok().and_then(|x| xml_tag(&x, "NewExternalIPAddress").map(|s| s.to_string()))
                    .unwrap_or_default();
                return Ok(json!({"state": "mapped", "external_port": port,
                                 "external_ip": external_ip, "internal_client": internal,
                                 "lease_sec": 0, "static_reused": true, "verified": true, "at": now()}));
            }
        }
        Err(fault) if fault.error_code == Some(714) => {}
        Err(_) => {}
    }
    if let Err(fault) = soap_call_detailed(&control, &service, "AddPortMapping", &format!(
        "<NewRemoteHost></NewRemoteHost><NewExternalPort>{p}</NewExternalPort><NewProtocol>TCP</NewProtocol><NewInternalPort>{p}</NewInternalPort><NewInternalClient>{ip}</NewInternalClient><NewEnabled>1</NewEnabled><NewPortMappingDescription>nyangson-pc</NewPortMappingDescription><NewLeaseDuration>{lease}</NewLeaseDuration>",
        p = port, ip = internal, lease = lease)) {
        return Err(format!("soap_AddPortMapping: {}", fault));
    }
    record_owned_upnp_lease(&control, &service, port);
    // 검증: 매핑이 실제로 조회되고 내부 클라이언트가 우리인지 확인.
    let check = soap_call(&control, &service, "GetSpecificPortMappingEntry", &format!(
        "<NewRemoteHost></NewRemoteHost><NewExternalPort>{}</NewExternalPort><NewProtocol>TCP</NewProtocol>", port))?;
    let got_client = xml_tag(&check, "NewInternalClient").unwrap_or("");
    if got_client != internal {
        return Err(format!("upnp_verify_mismatch: {}", got_client));
    }
    let external_ip = soap_call(&control, &service, "GetExternalIPAddress", "")
        .ok().and_then(|x| xml_tag(&x, "NewExternalIPAddress").map(|s| s.to_string()))
        .unwrap_or_default();
    Ok(json!({"state": "mapped", "external_port": port,
              "external_ip": external_ip, "internal_client": internal,
              "lease_sec": lease, "verified": true, "at": now()}))
}

/// 로컬 바인딩과 UPnP 소유권 검사를 묶은 내림차순 포트 할당자 (8989 -> 8980).
fn bind_https_with_upnp_fallback(base_port: u16, fallback_count: u16, use_upnp: bool, _lease_sec: u32)
    -> Result<(std::net::TcpListener, u16), String> {
    let min_port = base_port.saturating_sub(fallback_count).max(1024);
    let mut last_err = String::new();
    for p in (min_port..=base_port).rev() {
        let listener = match std::net::TcpListener::bind(("0.0.0.0", p)) {
            Ok(l) => l,
            Err(e) => {
                last_err = format!("bind {}: {}", p, e);
                continue;
            }
        };
        if !use_upnp {
            return Ok((listener, p));
        }
        match upnp_map_once(p) {
            Ok(v) => {
                set_upnp_status_port(p, v);
                return Ok((listener, p));
            }
            Err(e) if e.contains("upnp_conflict_other_host") || e.contains("upnp_code=Some(718)") => {
                last_err = e;
                drop(listener);
                continue;
            }
            Err(e) => {
                set_upnp_status_port(p, json!({"state": "failed", "port": p, "hint": upnp_failure_hint(p, &e), "fallback": "manual_port_forward_or_tailnet_or_relay", "error": e, "at": now()}));
                return Ok((listener, p));
            }
        }
    }
    Err(format!("all_ports_exhausted ({}-{}): {}", base_port, min_port, last_err))
}

fn upnp_renew_loop(port: u16) {
    loop {
        match upnp_map_once(port) {
            Ok(v) => {
                println!("[pc-nyangson] UPnP 매핑 검증 완료 port={}", port);
                set_upnp_status_port(port, v);
                std::thread::sleep(std::time::Duration::from_secs(1800));
            }
            Err(e) => {
                eprintln!("[pc-nyangson] UPnP 매핑 실패: {}", e);
                // ipTIME JSON-RPC 폴백: 환경변수로 자격이 주어진 경우에만.
                let mut fallback = json!({"state": "not_configured"});
                if let Some(creds) = iptime_pf::IpTimeCreds::from_env() {
                    if let Some(ip) = active_lan_ipv4s().first() {
                        let host = std::env::var("COMPUTERNAME")
                            .unwrap_or_else(|_| "pc".into());
                        match iptime_pf::ensure_port_open(&creds, port, &ip.to_string(), &host) {
                            Ok(outcome) => {
                                fallback = json!({"state": "ok", "outcome": format!("{:?}", outcome)});
                            }
                            Err(fe) => {
                                fallback = json!({"state": "failed", "error": fe});
                            }
                        }
                    }
                }
                set_upnp_status_port(port, json!({"state": "failed", "port": port,
                    "hint": upnp_failure_hint(port, &e),
                    "fallback": "manual_port_forward_or_tailnet_or_relay",
                    "error": e, "iptime_fallback": fallback, "at": now()}));
                std::thread::sleep(std::time::Duration::from_secs(60));
            }
        }
    }
}

// 모바일 기생 중계 큐: PC가 릴레이 역할을 한다.
// POST /mobile/tasks (PC 토큰) 작업 투입, GET /mobile/tasks/next
// (모바일 토큰) 폰 폴링, POST /mobile/tasks/{id}/result (모바일 토큰),
// GET /mobile/tasks/{id} (PC 토큰) 결과 조회. 메모리 큐, 만료 10분.
struct MobileQueue {
    tasks: Vec<Value>,
    last_seen: u64,
}
static MOBILE_QUEUE: std::sync::Mutex<Option<MobileQueue>> =
    std::sync::Mutex::new(None);

fn mobile_status_json() -> Value {
    let g = MOBILE_QUEUE.lock().unwrap();
    match &*g {
        Some(q) => json!({"queued": q.tasks.iter()
                .filter(|t| t["status"] == "queued").count(),
            "total": q.tasks.len(), "last_seen": q.last_seen}),
        None => json!({"queued": 0, "total": 0, "last_seen": 0}),
    }
}

fn bearer_ok(req: &tiny_http::Request, hash: &str) -> bool {
    if hash.is_empty() { return false; }
    req.headers().iter()
        .find(|h| h.field.as_str().to_ascii_lowercase() == "authorization")
        .and_then(|h| h.value.as_str().strip_prefix("Bearer "))
        .map(|t| digest_eq(&sha256_hex(t), hash))
        .unwrap_or(false)
}

fn respond_json(req: tiny_http::Request, code: u16, v: &Value) {
    let _ = req.respond(tiny_http::Response::from_string(v.to_string())
        .with_status_code(code)
        .with_header(tiny_http::Header::from_bytes(
            &b"Content-Type"[..], &b"application/json"[..]).unwrap()));
}

fn handle_mobile(cfg: &Config, mut req: tiny_http::Request, peer: &str) {
    let url = req.url().to_string();
    let method = format!("{:?}", req.method());
    let pc_hash = TOKEN_HASH.lock().unwrap().clone()
        .unwrap_or_else(|| cfg.token_sha256.clone());
    let is_pc = bearer_ok(&req, &pc_hash);
    let is_mobile = bearer_ok(&req, &cfg.mobile_token_sha256);
    let mut body = String::new();
    let _ = req.as_reader().take(4_000_000).read_to_string(&mut body);
    let parsed: Value = serde_json::from_str(&body).unwrap_or(json!({}));
    let mut g = MOBILE_QUEUE.lock().unwrap();
    let q = g.get_or_insert_with(|| MobileQueue { tasks: Vec::new(), last_seen: 0 });
    let cutoff = now().saturating_sub(600);
    q.tasks.retain(|t| t["created_at"].as_u64().unwrap_or(0) >= cutoff);

    if method == "Post" && url == "/mobile/tasks" {
        if !is_pc { drop(g); return respond_json(req, 401, &json!({"ok": false, "error": "unauthorized"})); }
        let id = random_token()[..32].to_string();
        let task = json!({"id": id, "status": "queued",
            "action": parsed.get("action").cloned().unwrap_or(json!(null)),
            "payload": parsed.get("payload").cloned().unwrap_or(json!({})),
            "created_at": now(), "result": null});
        q.tasks.push(task.clone());
        audit(cfg, "mobile_task", &format!("peer={} id={}", peer, id), true);
        drop(g);
        return respond_json(req, 200, &json!({"ok": true, "task": task}));
    }
    if method == "Get" && url.starts_with("/mobile/tasks/next") {
        if !is_mobile { drop(g); return respond_json(req, 401, &json!({"ok": false, "error": "unauthorized"})); }
        q.last_seen = now();
        if let Some(task) = q.tasks.iter_mut().find(|t| t["status"] == "queued") {
            task["status"] = json!("delivered");
            task["delivered_at"] = json!(now());
            let out = task.clone();
            drop(g);
            return respond_json(req, 200, &json!({"ok": true, "task": out}));
        }
        drop(g);
        return respond_json(req, 204, &json!({"ok": true, "task": null}));
    }
    if method == "Post" && url.starts_with("/mobile/tasks/") && url.ends_with("/result") {
        if !is_mobile { drop(g); return respond_json(req, 401, &json!({"ok": false, "error": "unauthorized"})); }
        q.last_seen = now();
        let id = url.trim_start_matches("/mobile/tasks/")
            .trim_end_matches("/result").to_string();
        if let Some(task) = q.tasks.iter_mut().find(|t| t["id"] == id.as_str()) {
            if task["status"] != "done" {
                task["status"] = json!("done");
                task["result"] = parsed.get("result").cloned().unwrap_or(parsed.clone());
                task["completed_at"] = json!(now());
            }
            let out = task.clone();
            drop(g);
            return respond_json(req, 200, &json!({"ok": true, "task": out}));
        }
        drop(g);
        return respond_json(req, 404, &json!({"ok": false, "error": "task_not_found"}));
    }
    if method == "Get" && url.starts_with("/mobile/tasks/") {
        if !is_pc { drop(g); return respond_json(req, 401, &json!({"ok": false, "error": "unauthorized"})); }
        let id = url.trim_start_matches("/mobile/tasks/").to_string();
        if let Some(task) = q.tasks.iter().find(|t| t["id"] == id.as_str()) {
            let out = task.clone();
            drop(g);
            return respond_json(req, 200, &json!({"ok": true, "task": out}));
        }
        drop(g);
        return respond_json(req, 404, &json!({"ok": false, "error": "task_not_found"}));
    }
    drop(g);
    respond_json(req, 404, &json!({"ok": false, "error": "mobile_route_not_found"}))
}

// ---- 외부 포트 개통 실측 프로브 + Double-NAT/CGNAT 판별 ----
static LAST_PORT_CHECK: std::sync::Mutex<Option<Value>> = std::sync::Mutex::new(None);

fn is_non_public_ipv4(ip: &str) -> bool {
    let Ok(v4) = ip.parse::<std::net::Ipv4Addr>() else { return false };
    let o = v4.octets();
    v4.is_private() || v4.is_loopback() || v4.is_link_local()
        || (o[0] == 100 && (64..=127).contains(&o[1]))
}

fn external_port_check_cached() -> Value {
    LAST_PORT_CHECK.lock().unwrap().clone()
        .unwrap_or_else(|| json!({"state": "not_run"}))
}

#[allow(dead_code)]
fn run_external_port_check(port: u16, router_wan_ip: &str) -> Value {
    let observed_public = ureq::get("https://api.ipify.org")
        .timeout(std::time::Duration::from_secs(5))
        .call().ok().and_then(|r| r.into_string().ok())
        .map(|s| s.trim().to_string()).unwrap_or_default();
    let double_nat = !router_wan_ip.is_empty() && (
        is_non_public_ipv4(router_wan_ip)
        || (!observed_public.is_empty() && observed_public != router_wan_ip)
    );
    let check_url = std::env::var("PC_NYANGSON_PORT_CHECK_URL").ok().unwrap_or_default();
    let probe = if !check_url.is_empty() {
        let sep = if check_url.contains('?') { "&" } else { "?" };
        let url = format!("{}{}port={}", check_url, sep, port);
        match ureq::get(&url).timeout(std::time::Duration::from_secs(8)).call() {
            Ok(r) => r.into_json::<Value>().unwrap_or_else(|_| json!({"ok": false, "error": "invalid_json"})),
            Err(e) => json!({"ok": false, "error": e.to_string()}),
        }
    } else {
        json!({"ok": Value::Null, "note": "PC_NYANGSON_PORT_CHECK_URL unset"})
    };
    let result = json!({
        "state": if double_nat { "double_nat" } else { "checked" },
        "port": port,
        "router_wan_ip": router_wan_ip,
        "observed_public_ip": observed_public,
        "double_nat_suspected": double_nat,
        "external_probe": probe,
        "at": now()
    });
    *LAST_PORT_CHECK.lock().unwrap() = Some(result.clone());
    result
}
