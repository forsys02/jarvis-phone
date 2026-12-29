//! CUA Driver 애드온 (사용자 동작과 무관한 병렬 작업).
//!
//! 결정 근거 (2026-12-29 검토):
//! - 내장(바이너리를 exe에 포함) 대신 애드온(옆에 둔 별도 실행 파일)으로 간다.
//!   드라이버 zip이 약 25MB로 exe보다 훨씬 크고, 릴리스 속도가 빨라
//!   (21일에 마이너 15단계) exe와 따로 고정·교체할 수 있어야 한다.
//!   라이선스는 MIT라 재배포 가능하지만, 바이너리는 저장소에 올리지 않는다.
//! - exe가 자식 프로세스로 `cua-driver mcp --direct --legacy-mcp`를 띄우고
//!   stdio JSON-RPC로만 말한다. 드라이버에는 네트워크 포트를 열지 않으며,
//!   토큰·출발지 바인딩·owner_only는 exe 앞단에서 그대로 강제된다.
//! - 버전은 고정한다(PINNED_VERSION). latest 자동 추적 금지.
//!   설치 zip의 SHA-256을 함께 기록해 교체 시 대조한다.
//! - background 강제: delivery_mode를 받는 도구는 background로 고정하고,
//!   run_steps의 foreground_fallback은 끈다. foreground로 떨어진 결과는
//!   성공으로 표시하지 않는다. 호출 전후 커서 좌표와 포그라운드 창을
//!   기록해 불변 여부를 값으로 반환한다.

use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{channel, Receiver};
use std::sync::Mutex;
use std::time::{Duration, Instant};

pub const PINNED_VERSION: &str = "0.88.0";
/// cua-driver-rs-0.88.0-windows-x86_64-binary.zip SHA-256 (공식 checksums.txt 대조 실측).
pub const PINNED_ZIP_SHA256: &str =
    "2a0ef06e7daf2ad653a978a4bf9e11d0dcc6da8a25f5cd40fb59ac76d8fcbfcd";
/// 압축 해제된 cua-driver.exe SHA-256 (실측).
pub const PINNED_EXE_SHA256: &str =
    "9b7e46e59312ef9a23b1f359707efaf5609a878d89313880aadaee9633870d02";

/// delivery_mode를 받는 도구들 (0.88.0 legacy 37개 실측).
const DELIVERY_TOOLS: &[&str] = &[
    "invoke_menu", "click", "hover", "drag", "type_text", "press_key",
    "set_value", "scroll", "browser_prepare", "browser_cdp", "run_steps",
];
/// 병렬 작업을 깨는 도구: 포그라운드를 뺏거나 사용자 클립보드를 덮는다.
const PARALLEL_BREAKING: &[&str] = &["bring_to_front", "clipboard_write", "set_window_frame"];

struct Driver {
    child: Child,
    stdin: std::process::ChildStdin,
    rx: Receiver<String>,
    next_id: u64,
    path: PathBuf,
    version: String,
    tools: Vec<String>,
}

static DRIVER: Mutex<Option<Driver>> = Mutex::new(None);

/// 드라이버 실행 파일 탐색. 우선순위: 환경변수 > exe 옆 애드온 폴더 >
/// %LOCALAPPDATA%\pc-nyangson\cua-driver\<고정버전> > ~/.cua-driver 패키지.
pub fn find_driver() -> Option<PathBuf> {
    if let Ok(p) = std::env::var("PC_NYANGSON_CUA_DRIVER") {
        let p = PathBuf::from(p);
        if p.is_file() { return Some(p); }
    }
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("cua-driver").join(PINNED_VERSION).join("cua-driver.exe"));
            candidates.push(dir.join("cua-driver").join("cua-driver.exe"));
            candidates.push(dir.join("cua-driver.exe"));
        }
    }
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        candidates.push(PathBuf::from(local).join("pc-nyangson").join("cua-driver")
            .join(PINNED_VERSION).join("cua-driver.exe"));
    }
    for c in candidates {
        if c.is_file() { return Some(c); }
    }
    // ~/.cua-driver/packages/releases/<버전>-.../cua-driver.exe 중 가장 새 것.
    let home = std::env::var("USERPROFILE").or_else(|_| std::env::var("HOME")).ok()?;
    let releases = PathBuf::from(home).join(".cua-driver").join("packages").join("releases");
    let mut dirs: Vec<PathBuf> = std::fs::read_dir(&releases).ok()?
        .flatten().map(|e| e.path()).filter(|p| p.is_dir()).collect();
    dirs.sort();
    dirs.into_iter().rev()
        .map(|d| d.join("cua-driver.exe"))
        .find(|p| p.is_file())
}

fn spawn_driver(path: PathBuf) -> Result<Driver, String> {
    let mut cmd = Command::new(&path);
    cmd.args(["mcp", "--direct", "--legacy-mcp"])
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    let mut child = cmd.spawn().map_err(|e| format!("cua_driver_spawn_failed: {}", e))?;
    let stdin = child.stdin.take().ok_or("cua_driver_no_stdin")?;
    let stdout = child.stdout.take().ok_or("cua_driver_no_stdout")?;
    let (tx, rx) = channel::<String>();
    std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines() {
            match line {
                Ok(l) => { if tx.send(l).is_err() { break; } }
                Err(_) => break,
            }
        }
    });
    let mut d = Driver { child, stdin, rx, next_id: 1, path,
        version: String::new(), tools: Vec::new() };
    let init = d.request("initialize", json!({
        "protocolVersion": "2024-11-05", "capabilities": {},
        "clientInfo": {"name": "pc-nyangson", "version": env!("CARGO_PKG_VERSION")},
    }), Duration::from_secs(30))?;
    d.version = init.get("serverInfo").and_then(|s| s.get("version"))
        .and_then(|v| v.as_str()).unwrap_or("").to_string();
    d.notify("notifications/initialized");
    let list = d.request("tools/list", json!({}), Duration::from_secs(30))?;
    d.tools = list.get("tools").and_then(|t| t.as_array())
        .map(|arr| arr.iter()
            .filter_map(|t| t.get("name").and_then(|n| n.as_str()).map(|s| s.to_string()))
            .collect())
        .unwrap_or_default();
    Ok(d)
}

impl Driver {
    fn notify(&mut self, method: &str) {
        let _ = writeln!(self.stdin, "{}", json!({"jsonrpc": "2.0", "method": method}));
        let _ = self.stdin.flush();
    }
    fn request(&mut self, method: &str, params: Value, timeout: Duration)
        -> Result<Value, String> {
        let id = self.next_id;
        self.next_id += 1;
        writeln!(self.stdin, "{}",
            json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params}))
            .map_err(|e| format!("cua_driver_write_failed: {}", e))?;
        self.stdin.flush().map_err(|e| format!("cua_driver_write_failed: {}", e))?;
        let deadline = Instant::now() + timeout;
        loop {
            let remain = deadline.saturating_duration_since(Instant::now());
            if remain.is_zero() {
                return Err(format!("cua_driver_timeout: {} {}초", method, timeout.as_secs()));
            }
            let line = self.rx.recv_timeout(remain)
                .map_err(|_| format!("cua_driver_timeout: {} {}초", method, timeout.as_secs()))?;
            let v: Value = match serde_json::from_str(&line) {
                Ok(v) => v,
                Err(_) => continue,
            };
            if v.get("id").and_then(|i| i.as_u64()) != Some(id) { continue; }
            if let Some(err) = v.get("error") {
                return Err(format!("cua_driver_error: {}", err));
            }
            return Ok(v.get("result").cloned().unwrap_or(Value::Null));
        }
    }
    fn alive(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }
}

fn with_driver<T>(f: impl FnOnce(&mut Driver) -> Result<T, String>) -> Result<T, String> {
    let mut guard = DRIVER.lock().map_err(|_| "cua_driver_lock_poisoned".to_string())?;
    let need_spawn = match guard.as_mut() {
        Some(d) => !d.alive(),
        None => true,
    };
    if need_spawn {
        let path = find_driver().ok_or_else(|| format!(
            "cua_driver_not_found: 애드온 {}이 없습니다. %LOCALAPPDATA%\\pc-nyangson\\cua-driver\\{}\\cua-driver.exe 에 설치하거나 PC_NYANGSON_CUA_DRIVER를 지정하세요",
            PINNED_VERSION, PINNED_VERSION))?;
        *guard = Some(spawn_driver(path)?);
    }
    let d = guard.as_mut().unwrap();
    match f(d) {
        Ok(v) => Ok(v),
        Err(e) => {
            // 죽은 자식은 다음 호출에서 다시 띄운다.
            if !d.alive() { *guard = None; }
            Err(e)
        }
    }
}

/// 커서 좌표와 포그라운드 창 핸들. 병렬 작업이 사용자 동작을 건드렸는지
/// 값으로 확인하는 기준점이다.
#[cfg(windows)]
fn user_state() -> Value {
    use windows_sys::Win32::Foundation::POINT;
    use windows_sys::Win32::UI::WindowsAndMessaging::{GetCursorPos, GetForegroundWindow};
    unsafe {
        let mut pt = POINT { x: 0, y: 0 };
        let ok = GetCursorPos(&mut pt) != 0;
        let fg = GetForegroundWindow();
        json!({
            "cursor": if ok { json!([pt.x, pt.y]) } else { Value::Null },
            "foreground_hwnd": fg as isize,
        })
    }
}
#[cfg(not(windows))]
fn user_state() -> Value {
    json!({"cursor": Value::Null, "foreground_hwnd": Value::Null})
}

/// 결과 본문에서 delivery_mode 실제값을 찾는다(문자열 JSON 포함 재귀 탐색).
fn find_delivery_mode(v: &Value) -> Option<String> {
    match v {
        Value::Object(map) => {
            if let Some(dm) = map.get("delivery_mode").and_then(|d| d.as_str()) {
                return Some(dm.to_string());
            }
            // 0.88.0 structuredContent는 delivery: {mode: ...} 형태다.
            if let Some(dm) = map.get("delivery")
                .and_then(|d| d.get("mode")).and_then(|d| d.as_str()) {
                return Some(dm.to_string());
            }
            map.values().find_map(find_delivery_mode)
        }
        Value::Array(arr) => arr.iter().find_map(find_delivery_mode),
        Value::String(s) => serde_json::from_str::<Value>(s).ok()
            .and_then(|inner| find_delivery_mode(&inner)),
        _ => None,
    }
}

pub fn status() -> Value {
    let found = find_driver();
    let running = DRIVER.lock().map(|mut g| match g.as_mut() {
        Some(d) => d.alive(),
        None => false,
    }).unwrap_or(false);
    json!({
        "addon": "cua-driver",
        "pinned_version": PINNED_VERSION,
        "pinned_zip_sha256": PINNED_ZIP_SHA256,
        "pinned_exe_sha256": PINNED_EXE_SHA256,
        "found": found.is_some(),
        "path": found.map(|p| p.to_string_lossy().into_owned()),
        "running": running,
        "network_port_open": false,
        "transport": "stdio-json-rpc-child-process",
    })
}

/// 드라이버를 띄워(없으면) 버전과 도구 목록을 확인한다.
pub fn tools() -> Result<Value, String> {
    with_driver(|d| Ok(json!({
        "driver_version": d.version,
        "pinned_version": PINNED_VERSION,
        "version_match": d.version == PINNED_VERSION,
        "path": d.path.to_string_lossy(),
        "tools_count": d.tools.len(),
        "tools": d.tools,
    })))
}

/// 백그라운드 병렬 호출. allow_foreground=false(기본)면 background 강제,
/// foreground로 떨어지면 ok=false로 반환한다(거짓 성공 금지).
pub fn call(tool: &str, mut arguments: Value, allow_foreground: bool)
    -> Result<Value, String> {
    if !allow_foreground && PARALLEL_BREAKING.contains(&tool) {
        return Err(format!(
            "parallel_breaking_tool: {}는 사용자 포커스/클립보드를 건드립니다. allow_foreground=true를 명시해야 합니다", tool));
    }
    if !arguments.is_object() {
        arguments = json!({});
    }
    if !allow_foreground && DELIVERY_TOOLS.contains(&tool) {
        if let Some(obj) = arguments.as_object_mut() {
            obj.insert("delivery_mode".into(), json!("background"));
            if tool == "run_steps" {
                obj.insert("foreground_fallback".into(), json!(false));
                // 단계 안의 delivery_mode도 background로 고정한다.
                if let Some(steps) = obj.get_mut("steps").and_then(|s| s.as_array_mut()) {
                    for step in steps.iter_mut() {
                        if let Some(args) = step.get_mut("args").and_then(|a| a.as_object_mut()) {
                            args.insert("delivery_mode".into(), json!("background"));
                        }
                    }
                }
            }
        }
    }
    let before = user_state();
    let started = Instant::now();
    let result = with_driver(|d| {
        if !d.tools.is_empty() && !d.tools.iter().any(|t| t == tool) {
            return Err(format!("cua_driver_unknown_tool: {} (도구 {}개)", tool, d.tools.len()));
        }
        d.request("tools/call",
            json!({"name": tool, "arguments": arguments}),
            Duration::from_secs(120))
    })?;
    let elapsed = started.elapsed().as_secs_f64();
    let after = user_state();
    let delivery = find_delivery_mode(&result);
    let driver_error = result.get("isError").and_then(|v| v.as_bool()).unwrap_or(false);
    let foreground_used = delivery.as_deref() == Some("foreground");
    let ok = !driver_error && (allow_foreground || !foreground_used);
    Ok(json!({
        "ok": ok,
        "tool": tool,
        "delivery_mode": delivery,
        "foreground_used": foreground_used,
        "driver_is_error": driver_error,
        "elapsed_sec": (elapsed * 10.0).round() / 10.0,
        "user_state_before": before,
        "user_state_after": after,
        "cursor_unchanged": before.get("cursor") == after.get("cursor"),
        "foreground_unchanged": before.get("foreground_hwnd") == after.get("foreground_hwnd"),
        "result": result,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn delivery_mode_found_in_nested_text() {
        let v = json!({"content": [{"type": "text",
            "text": "{\"delivery_mode\":\"background\",\"ok\":true}"}]});
        assert_eq!(find_delivery_mode(&v).as_deref(), Some("background"));
        let v2 = json!({"delivery_mode": "foreground"});
        assert_eq!(find_delivery_mode(&v2).as_deref(), Some("foreground"));
        assert_eq!(find_delivery_mode(&json!({"x": 1})), None);
        let v3 = json!({"structuredContent": {"delivery": {"mode": "background"}}});
        assert_eq!(find_delivery_mode(&v3).as_deref(), Some("background"));
    }

    #[test]
    fn parallel_breaking_blocked_without_allow() {
        let r = call("bring_to_front", json!({"pid": 1}), false);
        assert!(r.unwrap_err().contains("parallel_breaking_tool"));
    }

    #[test]
    fn pinned_hashes_are_hex() {
        assert_eq!(PINNED_ZIP_SHA256.len(), 64);
        assert_eq!(PINNED_EXE_SHA256.len(), 64);
        assert!(PINNED_EXE_SHA256.chars().all(|c| c.is_ascii_hexdigit()));
    }
}
