//! Optional ipTIME iUX3 JSON-RPC port-forwarding fallback module.
//! Ported from C:\srt\korea.srt.py (AX2004T verified: POST http://{host}/cgi/service.cgi).
//! Security:
//! - Credentials are NEVER hardcoded, logged, or stored in plaintext config.json.
//! - Supply credentials via session memory or environment variables (or DPAPI wrapper).
//! - Foreign rules targeting another LAN IP are NEVER deleted or overwritten.

use serde_json::{json, Value};

#[derive(Clone)]
pub struct IpTimeCreds {
    pub host: String,
    pub user: String,
    pass: String,
    pub allow_service_reset: bool,
}

impl std::fmt::Debug for IpTimeCreds {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("IpTimeCreds")
            .field("host", &self.host)
            .field("user", &self.user)
            .field("pass", &"[REDACTED]")
            .field("allow_service_reset", &self.allow_service_reset)
            .finish()
    }
}

impl IpTimeCreds {
    pub fn from_env() -> Option<Self> {
        let host = std::env::var("PC_NYANGSON_IPTIME_HOST").ok().filter(|s| !s.trim().is_empty())?;
        let user = std::env::var("PC_NYANGSON_IPTIME_USER").ok().filter(|s| !s.trim().is_empty())?;
        let pass = std::env::var("PC_NYANGSON_IPTIME_PASS").ok().filter(|s| !s.is_empty())?;
        let allow_reset = matches!(
            std::env::var("PC_NYANGSON_IPTIME_ALLOW_RESET").as_deref(),
            Ok("1") | Ok("true") | Ok("yes")
        );
        Some(Self { host, user, pass, allow_service_reset: allow_reset })
    }
}

fn b64_encode(input: &[u8]) -> String {
    const T: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity((input.len() + 2) / 3 * 4);
    for chunk in input.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = if chunk.len() > 1 { chunk[1] as u32 } else { 0 };
        let b2 = if chunk.len() > 2 { chunk[2] as u32 } else { 0 };
        let n = (b0 << 16) | (b1 << 8) | b2;
        out.push(T[((n >> 18) & 63) as usize] as char);
        out.push(T[((n >> 12) & 63) as usize] as char);
        out.push(if chunk.len() > 1 { T[((n >> 6) & 63) as usize] as char } else { '=' });
        out.push(if chunk.len() > 2 { T[(n & 63) as usize] as char } else { '=' });
    }
    out
}

pub fn jsonrpc(creds: &IpTimeCreds, method: &str, params: Option<Value>) -> Result<Value, String> {
    let host_clean = creds.host.replace("http://", "").replace("https://", "");
    let host_clean = host_clean.trim_matches('/');
    let url = format!("http://{}/cgi/service.cgi", host_clean);
    let auth = format!("Basic {}", b64_encode(format!("{}:{}", creds.user, creds.pass).as_bytes()));
    let mut payload = json!({ "method": method });
    if let Some(p) = params {
        payload["params"] = p;
    }
    let resp = ureq::post(&url)
        .set("Content-Type", "application/json; charset=utf-8")
        .set("Referer", &format!("http://{}/ui/", host_clean))
        .set("Origin", &format!("http://{}", host_clean))
        .set("Authorization", &auth)
        .set("Cache-Control", "no-store")
        .timeout(std::time::Duration::from_secs(10))
        .send_string(&payload.to_string())
        .map_err(|e| format!("iptime_rpc({}): request failed ({})", method, e.kind()))?;
    let text = resp.into_string().map_err(|e| format!("iptime_rpc_read: {}", e))?;
    let v: Value = serde_json::from_str(&text).map_err(|e| format!("iptime_rpc_json: {}", e))?;
    if let Some(err) = v.get("error") {
        return Err(format!("iptime_rpc_err({}): {}", method, err));
    }
    Ok(v)
}

pub fn list_user_rules(creds: &IpTimeCreds) -> Result<Vec<Value>, String> {
    let r = jsonrpc(creds, "portforward/get", None)?;
    Ok(r.pointer("/result/user")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default())
}

pub fn rule_name(hostname: &str, port: u16) -> String {
    let clean: String = hostname
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '-')
        .take(24)
        .collect();
    let tag = if clean.is_empty() { "pc" } else { &clean };
    format!("nyangson-{}-{}", tag, port)
}

#[derive(Debug)]
pub enum OpenOutcome {
    Reused(String),
    Created(String),
    ConflictOtherHost(String),
}

pub fn ensure_port_open(creds: &IpTimeCreds, port: u16, local_ip: &str, hostname: &str)
    -> Result<OpenOutcome, String> {
    let rules = list_user_rules(creds)?;
    for r in &rules {
        let src = r.pointer("/src/start").and_then(|v| v.as_u64()).unwrap_or(0) as u16;
        let active = r.get("active").and_then(|v| v.as_bool()).unwrap_or(false);
        if src == port && active {
            let target = r.get("target").and_then(|v| v.as_str()).unwrap_or("");
            let name = r.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
            if target == local_ip {
                return Ok(OpenOutcome::Reused(name));
            }
            return Ok(OpenOutcome::ConflictOtherHost(target.to_string()));
        }
    }
    let name = rule_name(hostname, port);
    let next_prio = rules
        .iter()
        .filter_map(|r| r.get("priority").and_then(|v| v.as_u64()))
        .max()
        .unwrap_or(0) + 1;
    let rule = json!({
        "name": name,
        "active": true,
        "protocol": "tcp",
        "target": local_ip,
        "priority": next_prio,
        "src": { "start": port },
        "dst": { "start": port }
    });
    jsonrpc(creds, "portforward/add", Some(rule))?;
    if creds.allow_service_reset {
        let _ = jsonrpc(creds, "portforward/config", Some(json!({ "enable": false })));
        std::thread::sleep(std::time::Duration::from_millis(1200));
        let _ = jsonrpc(creds, "portforward/config", Some(json!({ "enable": true })));
    }
    Ok(OpenOutcome::Created(name))
}

pub fn delete_owned_rule(creds: &IpTimeCreds, owned_name: &str) -> Result<(), String> {
    if !owned_name.starts_with("nyangson-") {
        return Err("refusing_to_delete_non_nyangson_rule".into());
    }
    let _ = jsonrpc(creds, "portforward/del", Some(json!({ "type": "user", "list": [owned_name] })))?;
    Ok(())
}
