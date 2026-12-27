//! 냥손PC 0.2.0 — Rust 트레이 MCP 서버 (프로토타입)
//! 설계: ../DESIGN.md, 이슈 forsys02/jarvis-phone#3
//! - 동일 네트워크 전용 + Bearer 토큰 인증. 기본 네트워크는 테일스케일
//!   (테일넷+루프백만), LAN 허용은 개인화/설정에서 명시 선택할 때만
//! - 공간 개인화 exe: 파일 끝 오버레이(NYPC1)에 비밀번호 솔트+반복 해시와
//!   네트워크 모드를 심고, 첫 실행 때 비밀번호가 맞아야 활성화된다
//! - 권한 등급: 읽기/쓰기, 위험(삭제 등)은 도구 자체가 없음
//! - 감사 로그, 일시정지 파일(PAUSED 존재 시 전체 거부)

use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

static PAUSED: AtomicBool = AtomicBool::new(false);

#[derive(Clone)]
struct Config {
    bind: String,
    token_sha256: String,
    allow_write: bool,
    allow_lan: bool,
    network_mode: String,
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
/// 비밀번호 원문은 넣지 않는다. 솔트 + 반복 SHA-256 해시만 심어 첫 실행
/// 입력값과 대조한다(추출해도 원문을 바로 쓸 수 없고, 반복 해시가 무차별
/// 대입 비용을 올린다). 네트워크 모드 기본값은 tailscale이다.
const OVERLAY_MAGIC: &[u8; 8] = b"NYPC1\0\0\0";

struct Overlay {
    salt: String,
    pw_hash: String,
    iterations: u32,
    network_mode: String,
    allow_lan: bool,
    expires_at: u64,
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
    let allow_lan = network_mode == "lan"
        || v.get("allow_lan").and_then(|x| x.as_bool()).unwrap_or(false);
    Some(Overlay {
        salt: v.get("salt").and_then(|x| x.as_str())?.to_string(),
        pw_hash: v.get("pw_hash").and_then(|x| x.as_str())?.to_string(),
        iterations: v.get("iterations").and_then(|x| x.as_u64())
            .unwrap_or(200_000).clamp(1_000, 2_000_000) as u32,
        network_mode: if allow_lan { "lan".into() } else { "tailscale".into() },
        allow_lan,
        expires_at: v.get("expires_at").and_then(|x| x.as_u64()).unwrap_or(0),
    })
}

fn password_digest(salt: &str, password: &str, iterations: u32) -> String {
    let mut h = Sha256::new();
    h.update(format!("{}|{}", salt, password).as_bytes());
    let mut digest = h.finalize();
    for _ in 1..iterations {
        let mut h = Sha256::new();
        h.update(digest);
        digest = h.finalize();
    }
    digest.iter().map(|b| format!("{:02x}", b)).collect()
}

fn digest_eq(a: &str, b: &str) -> bool {
    if a.len() != b.len() { return false; }
    a.bytes().zip(b.bytes()).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0
}

/// 개인화 exe 첫 실행 비밀번호 확인. 맞으면 true.
/// 콘솔 입력이라 화면에 보일 수 있다 — 설치하는 본인 PC에서만 입력한다.
fn verify_overlay_password(overlay: &Overlay) -> bool {
    if overlay.expires_at > 0 && now() > overlay.expires_at {
        eprintln!("[pc-nyangson] 개인화 exe가 만료됐어요. 공간에서 다시 받아주세요.");
        return false;
    }
    print!("[pc-nyangson] 설치 비밀번호를 입력하세요: ");
    let _ = std::io::stdout().flush();
    let mut line = String::new();
    if std::io::stdin().read_line(&mut line).is_err() {
        return false;
    }
    let password = line.trim_end_matches(['\r', '\n']);
    digest_eq(&password_digest(&overlay.salt, password, overlay.iterations),
              &overlay.pw_hash)
}

fn random_token() -> String {
    use std::collections::hash_map::RandomState;
    use std::hash::{BuildHasher, Hasher};
    let mut out = String::new();
    for i in 0..4u64 {
        let mut hasher = RandomState::new().build_hasher();
        hasher.write_u64(now());
        hasher.write_u32(std::process::id());
        hasher.write_u64(i);
        out.push_str(&format!("{:016x}", hasher.finish()));
    }
    out
}

/// 설정 파일 config.json: {"bind":"0.0.0.0:18790","token_sha256":"...","allow_write":true}
/// 토큰 평문은 저장하지 않는다. 최초 실행 시 토큰을 생성해 한 번만 출력하고 해시만 남긴다.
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
    if let Ok(text) = fs::read_to_string(&path) {
        if let Ok(v) = serde_json::from_str::<Value>(&text) {
            if let Some(b) = v.get("bind").and_then(|x| x.as_str()) { bind = b.into(); }
            if let Some(w) = v.get("allow_write").and_then(|x| x.as_bool()) { allow_write = w; }
            if let Some(m) = v.get("network_mode").and_then(|x| x.as_str()) {
                network_mode = if m == "lan" { "lan".into() } else { "tailscale".into() };
            }
            if let Some(w) = v.get("allow_lan").and_then(|x| x.as_bool()) { allow_lan = w; }
            if network_mode == "lan" { allow_lan = true; }
            if let Some(t) = v.get("token_sha256").and_then(|x| x.as_str()) { token_sha256 = t.into(); }
        }
    }
    if token_sha256.is_empty() {
        // 개인화 exe면 비밀번호가 맞아야 활성화된다. 네트워크 설정도
        // 오버레이 값(기본 테일스케일, LAN은 선택했을 때만)을 따른다.
        if let Some(overlay) = read_overlay() {
            if !verify_overlay_password(&overlay) {
                eprintln!("[pc-nyangson] 비밀번호가 맞지 않아 설치를 중단합니다.");
                std::process::exit(2);
            }
            network_mode = overlay.network_mode.clone();
            allow_lan = overlay.allow_lan;
            println!("[pc-nyangson] 비밀번호 확인 완료. 네트워크 모드: {}",
                     network_mode);
        }
        // 최초 실행: 토큰 생성, 한 번만 표시
        let token = random_token();
        token_sha256 = sha256_hex(&token);
        let cfg = json!({"bind": bind, "token_sha256": token_sha256, "allow_write": allow_write, "network_mode": network_mode, "allow_lan": allow_lan, "activated_at": now()});
        let _ = fs::write(&path, cfg.to_string());
        println!("[pc-nyangson] 최초 실행 토큰 (한 번만 표시): {}", token);
        println!("[pc-nyangson] 이 토큰을 뮤즈 커넥터에 등록하세요. 파일에는 해시만 저장됐습니다.");
    }
    Config { bind, token_sha256, allow_write, allow_lan, network_mode, log_path: dir.join("audit.log"), started: now() }
}

fn audit(cfg: &Config, tool: &str, detail: &str, ok: bool) {
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&cfg.log_path) {
        let _ = writeln!(f, "{} tool={} ok={} {}", now(), tool, ok, detail.chars().take(200).collect::<String>());
    }
}

/// 테일넷 대역(100.64.0.0/10) 또는 루프백만 허용
fn peer_allowed(ip: &std::net::IpAddr, allow_lan: bool) -> bool {
    match ip {
        std::net::IpAddr::V4(v4) => {
            let o = v4.octets();
            v4.is_loopback() || (o[0] == 100 && (64..=127).contains(&o[1]))
                || (allow_lan && v4.is_private())
        }
        std::net::IpAddr::V6(v6) => v6.is_loopback(),
    }
}

fn tool_list() -> Value {
    let t = |name: &str, desc: &str, props: Value, req: Value| {
        json!({"name": name, "description": desc,
               "inputSchema": {"type": "object", "properties": props, "required": req}})
    };
    json!({"tools": [
        t("get_status", "서버 상태: 버전, 업타임, 권한 등급", json!({}), json!([])),
        t("view_file", "파일 읽기", json!({"file_path": {"type": "string"}}), json!(["file_path"])),
        t("list_dir", "폴더 목록", json!({"dir_path": {"type": "string"}}), json!(["dir_path"])),
        t("find_by_name", "이름으로 파일 찾기 (재귀, 최대 200)", json!({"dir_path": {"type": "string"}, "pattern": {"type": "string"}}), json!(["dir_path", "pattern"])),
        t("grep_search", "텍스트 검색 (재귀, 최대 200건)", json!({"dir_path": {"type": "string"}, "query": {"type": "string"}}), json!(["dir_path", "query"])),
        t("write_to_file", "파일 쓰기 (쓰기 등급)", json!({"file_path": {"type": "string"}, "content": {"type": "string"}}), json!(["file_path", "content"])),
        t("pc_action", "PC 조작: monitor_off|volume_up|volume_down|volume_mute|media_play_pause|media_next|media_prev|lock (쓰기 등급)", json!({"action": {"type": "string"}}), json!(["action"])),
        t("run_command", "명령 실행 (쓰기 등급). Windows는 PowerShell, 그 외 sh", json!({"command": {"type": "string"}, "timeout_sec": {"type": "integer"}}), json!(["command"])),
    ]})
}

fn is_write_tool(name: &str) -> bool {
    matches!(name, "write_to_file" | "run_command" | "pc_action")
}

fn call_tool(cfg: &Config, name: &str, args: &Value) -> Result<Value, String> {
    if PAUSED.load(Ordering::Relaxed) {
        return Err("paused: 트레이에서 일시정지 상태".into());
    }
    if is_write_tool(name) && !cfg.allow_write {
        return Err("write_disabled: 쓰기 등급 꺼짐".into());
    }
    let s = |k: &str| args.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string();
    match name {
        "get_status" => Ok(json!({
            "name": "pc-nyangson", "version": env!("CARGO_PKG_VERSION"),
            "uptime_sec": now() - cfg.started, "allow_write": cfg.allow_write,
            "paused": PAUSED.load(Ordering::Relaxed), "allow_lan": cfg.allow_lan,
            "network_mode": cfg.network_mode,
        })),
        "view_file" => {
            let p = s("file_path");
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
                if let Ok(text) = fs::read_to_string(path) {
                    for (i, line) in text.lines().enumerate() {
                        if line.contains(&q) {
                            out.push(json!({"file": path.to_string_lossy(), "line": i + 1,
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
            if let Some(parent) = Path::new(&p).parent() { let _ = fs::create_dir_all(parent); }
            fs::write(&p, s("content")).map_err(|e| e.to_string())?;
            Ok(json!({"file_path": p, "ok": true}))
        }
        "pc_action" => pc_action(&s("action")),
        "run_command" => {
            let cmd = s("command");
            #[cfg(windows)]
            let mut c = { let mut c = Command::new("powershell"); c.args(["-NoProfile", "-Command", &cmd]); c };
            #[cfg(not(windows))]
            let mut c = { let mut c = Command::new("sh"); c.args(["-c", &cmd]); c };
            let out = c.stdin(Stdio::null()).output().map_err(|e| e.to_string())?;
            let cap = |b: &[u8]| String::from_utf8_lossy(&b[..b.len().min(24_000)]).into_owned();
            Ok(json!({"exit_code": out.status.code(), "stdout": cap(&out.stdout), "stderr": cap(&out.stderr)}))
        }
        _ => Err(format!("unknown_tool: {}", name)),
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

fn handle_rpc(cfg: &Config, req: &Value) -> Value {
    let id = req.get("id").cloned().unwrap_or(Value::Null);
    let method = req.get("method").and_then(|v| v.as_str()).unwrap_or("");
    let result = match method {
        "initialize" => json!({
            "protocolVersion": "2025-03-26",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "pc-nyangson", "version": env!("CARGO_PKG_VERSION")},
        }),
        "tools/list" => tool_list(),
        "tools/call" => {
            let params = req.get("params").cloned().unwrap_or(json!({}));
            let name = params.get("name").and_then(|v| v.as_str()).unwrap_or("");
            let args = params.get("arguments").cloned().unwrap_or(json!({}));
            match call_tool(cfg, name, &args) {
                Ok(v) => { audit(cfg, name, &args.to_string(), true);
                           json!({"content": [{"type": "text", "text": v.to_string()}], "isError": false}) }
                Err(e) => { audit(cfg, name, &e, false);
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

fn serve(cfg: Config) {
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
    let runtime = json!({"bind": addr, "port": port, "pid": std::process::id(),
                         "port_candidates": PORT_CANDIDATES, "started": cfg.started});
    let _ = fs::write(config_dir().join("runtime.json"), runtime.to_string());
    println!("[pc-nyangson] listening on {} (네트워크 모드: {})", addr, cfg.network_mode);
    for mut req in server.incoming_requests() {
        let peer = req.remote_addr().map(|a| a.ip());
        if !peer.map(|ip| peer_allowed(&ip, cfg.allow_lan)).unwrap_or(false) {
            let _ = req.respond(tiny_http::Response::from_string("forbidden: same-network only").with_status_code(403));
            continue;
        }
        if req.url() == "/health" {
            let _ = req.respond(tiny_http::Response::from_string("{\"ok\":true}"));
            continue;
        }
        let auth_ok = req.headers().iter()
            .find(|h| h.field.as_str().to_ascii_lowercase() == "authorization")
            .map(|h| {
                let v = h.value.as_str();
                v.strip_prefix("Bearer ").map(|t| sha256_hex(t) == cfg.token_sha256).unwrap_or(false)
            })
            .unwrap_or(false);
        if !auth_ok {
            audit(&cfg, "auth", "rejected", false);
            let _ = req.respond(tiny_http::Response::from_string("unauthorized").with_status_code(401));
            continue;
        }
        let mut body = String::new();
        let _ = req.as_reader().take(4_000_000).read_to_string(&mut body);
        let parsed: Value = serde_json::from_str(&body).unwrap_or(json!({}));
        let resp = handle_rpc(&cfg, &parsed);
        let _ = req.respond(
            tiny_http::Response::from_string(resp.to_string())
                .with_header(tiny_http::Header::from_bytes(&b"Content-Type"[..], &b"application/json"[..]).unwrap()),
        );
    }
}

#[cfg(windows)]
fn tray_and_serve(cfg: Config) {
    use tray_icon::menu::{Menu, MenuEvent, MenuItem};
    use tray_icon::{Icon, TrayIconBuilder};
    use winit::event_loop::{ControlFlow, EventLoop};

    std::thread::spawn(move || serve(cfg));
    let event_loop = EventLoop::new().expect("event loop");
    let menu = Menu::new();
    let pause_item = MenuItem::new("일시정지/재개", true, None);
    let quit_item = MenuItem::new("종료", true, None);
    let _ = menu.append(&pause_item);
    let _ = menu.append(&quit_item);
    // 16x16 단색 아이콘 (RGBA)
    let rgba: Vec<u8> = (0..16 * 16).flat_map(|_| [0xE8u8, 0x8B, 0x3A, 0xFF]).collect();
    let icon = Icon::from_rgba(rgba, 16, 16).expect("icon");
    let _tray = TrayIconBuilder::new()
        .with_menu(Box::new(menu))
        .with_tooltip("냥손PC")
        .with_icon(icon)
        .build()
        .expect("tray");
    let pause_id = pause_item.id().clone();
    let quit_id = quit_item.id().clone();
    #[allow(deprecated)]
    let _ = event_loop.run(move |_event, elwt| {
        elwt.set_control_flow(ControlFlow::Wait);
        if let Ok(ev) = MenuEvent::receiver().try_recv() {
            if ev.id == pause_id {
                let now_paused = !PAUSED.load(Ordering::Relaxed);
                PAUSED.store(now_paused, Ordering::Relaxed);
                println!("[pc-nyangson] paused={}", now_paused);
            } else if ev.id == quit_id {
                elwt.exit();
            }
        }
    });
}

fn main() {
    let cfg = load_config();
    #[cfg(windows)]
    tray_and_serve(cfg);
    #[cfg(not(windows))]
    serve(cfg);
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
