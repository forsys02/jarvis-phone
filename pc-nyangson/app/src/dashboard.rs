//! 냥손PC 트레이 발바닥 아이콘 렌더러 & 루프백 전용 로컬 웹 대시보드(/ui)
//! - 외부/테일넷/LAN 접근 전면 차단(127.0.0.1 / ::1 루프백 전용)
//! - 상태 변경 POST(/ui/api/toggle)는 프로세스 시작 시 생성한 CSPRNG 논스 헤더 필수(CSRF 차단)

use serde_json::{json, Value};
use std::fs;
use std::path::Path;
use std::sync::OnceLock;

static UI_NONCE: OnceLock<String> = OnceLock::new();

pub fn ui_nonce() -> &'static str {
    UI_NONCE.get_or_init(|| {
        let mut buf = [0u8; 24];
        let _ = getrandom::getrandom(&mut buf);
        buf.iter().map(|b| format!("{:02x}", b)).collect()
    })
}

pub fn verify_ui_nonce(provided: &str) -> bool {
    let expected = ui_nonce();
    if provided.len() != expected.len() {
        return false;
    }
    provided
        .bytes()
        .zip(expected.bytes())
        .fold(0u8, |acc, (a, b)| acc | (a ^ b))
        == 0
}

/// 32x32 RGBA 고양이 발바닥 + 우하단 상태 뱃지 아이콘 렌더링.
/// - 배경: 다크 네이비 둥근 사각형 (#1A1E2B)
/// - 발바닥: 활성 시 따뜻한 오렌지 (#FFB057), 일시정지 시 차분한 슬레이트 (#94A3B8)
/// - 우하단 상태 점: 상태 색(보라=테일스케일 / 파랑=다이렉트 / 초록=릴레이 / 주황=끊김 / 빨강=일시정지)
pub fn render_tray_icon(state_color: [u8; 4], paused: bool) -> Vec<u8> {
    const W: usize = 32;
    const H: usize = 32;
    let mut rgba = vec![0u8; W * H * 4];
    let bg = [0x1Au8, 0x1Eu8, 0x2Bu8];
    let paw = if paused {
        [0x94u8, 0xA3u8, 0xB8u8]
    } else {
        [0xFFu8, 0xB0u8, 0x57u8]
    };
    let dot = if paused {
        [0xEFu8, 0x44u8, 0x44u8]
    } else {
        [state_color[0], state_color[1], state_color[2]]
    };

    let blend = |dst: &mut [u8], rgb: [u8; 3], alpha: f32| {
        if alpha <= 0.0 {
            return;
        }
        let a = alpha.clamp(0.0, 1.0);
        let da = dst[3] as f32 / 255.0;
        let out_a = a + da * (1.0 - a);
        if out_a <= 0.0 {
            return;
        }
        for i in 0..3 {
            let c = (rgb[i] as f32 * a + dst[i] as f32 * da * (1.0 - a)) / out_a;
            dst[i] = c.round().clamp(0.0, 255.0) as u8;
        }
        dst[3] = (out_a * 255.0).round().clamp(0.0, 255.0) as u8;
    };

    let ellipse_cov = |x: f32, y: f32, cx: f32, cy: f32, rx: f32, ry: f32| -> f32 {
        let dx = (x - cx) / rx;
        let dy = (y - cy) / ry;
        let d = (dx * dx + dy * dy).sqrt();
        let edge = 1.0 / rx.min(ry).max(1.0);
        ((1.0 + edge * 0.5 - d) / edge).clamp(0.0, 1.0)
    };

    let rrect_cov = |x: f32, y: f32, pad: f32, radius: f32| -> f32 {
        let min_x = pad + radius;
        let max_x = (W as f32) - pad - radius;
        let min_y = pad + radius;
        let max_y = (H as f32) - pad - radius;
        let qx = if x < min_x {
            min_x - x
        } else if x > max_x {
            x - max_x
        } else {
            0.0
        };
        let qy = if y < min_y {
            min_y - y
        } else if y > max_y {
            y - max_y
        } else {
            0.0
        };
        let dist = (qx * qx + qy * qy).sqrt() - radius;
        (0.5 - dist).clamp(0.0, 1.0)
    };

    for py in 0..H {
        for px in 0..W {
            let x = px as f32 + 0.5;
            let y = py as f32 + 0.5;
            let idx = (py * W + px) * 4;
            let cell = &mut rgba[idx..idx + 4];

            // 1) 다크 네이비 둥근 사각형 배경
            let bg_a = rrect_cov(x, y, 1.0, 7.0);
            blend(cell, bg, bg_a);

            // 2) 고양이 발바닥 (큰 패드 + 발가락 4개)
            let mut paw_a = ellipse_cov(x, y, 15.0, 19.5, 6.2, 5.0);
            paw_a = paw_a.max(ellipse_cov(x, y, 7.5, 13.0, 2.5, 3.2));
            paw_a = paw_a.max(ellipse_cov(x, y, 12.2, 9.2, 2.5, 3.5));
            paw_a = paw_a.max(ellipse_cov(x, y, 18.0, 9.2, 2.5, 3.5));
            paw_a = paw_a.max(ellipse_cov(x, y, 22.8, 13.0, 2.5, 3.2));
            blend(cell, paw, paw_a);

            // 3) 우하단 상태 뱃지 점 (어두운 링 + 선명한 상태 색)
            let ring_a = ellipse_cov(x, y, 25.0, 25.0, 6.0, 6.0);
            blend(cell, [0x0Fu8, 0x13u8, 0x1Cu8], ring_a);
            let dot_a = ellipse_cov(x, y, 25.0, 25.0, 4.3, 4.3);
            blend(cell, dot, dot_a);
        }
    }
    rgba
}

/// 최근 감사 로그 N건을 최신순 JSON 배열로 읽는다.
pub fn read_recent_audit(log_path: &Path, limit: usize) -> Vec<Value> {
    let text = fs::read_to_string(log_path).unwrap_or_default();
    let lines: Vec<&str> = text.lines().filter(|l| !l.trim().is_empty()).collect();
    let start = lines.len().saturating_sub(limit);
    lines[start..]
        .iter()
        .rev()
        .map(|line| {
            let mut parts = line.splitn(4, ' ');
            let ts = parts.next().unwrap_or("").parse::<u64>().unwrap_or(0);
            let tool = parts
                .next()
                .unwrap_or("")
                .strip_prefix("tool=")
                .unwrap_or("");
            let ok_raw = parts
                .next()
                .unwrap_or("")
                .strip_prefix("ok=")
                .unwrap_or("false");
            let detail = parts.next().unwrap_or("");
            json!({
                "ts": ts,
                "tool": tool,
                "ok": ok_raw == "true",
                "detail": detail,
            })
        })
        .collect()
}

pub fn render_dashboard_html() -> String {
    DASHBOARD_HTML.replace("__UI_NONCE__", ui_nonce())
}

const DASHBOARD_HTML: &str = r##"<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>냥손PC 로컬 관제 대시보드</title>
<style>
:root{
  --bg:#fbf8f3;--card:rgba(255,255,255,.92);--text:#18202c;--muted:#526074;--dim:#7b889c;
  --border:rgba(15,23,42,.09);--accent:#ea580c;--accent2:#f59e0b;--ok:#047857;
  --bad:#dc2626;--purple:#7c3aed;--blue:#2563eb;--chip:rgba(30,41,59,.06);
  --code:#f3efe8;--shadow:0 12px 32px rgba(15,23,42,.07);--radius:18px
}
body.dark{
  --bg:#0c0e14;--card:rgba(22,27,40,.88);--text:#eef1f7;--muted:#98a3b8;--dim:#6e7a91;
  --border:rgba(255,255,255,.09);--accent:#ff7a3d;--accent2:#ffb347;--ok:#34d399;
  --bad:#f87171;--purple:#c084fc;--blue:#60a5fa;--chip:rgba(255,255,255,.07);
  --code:rgba(8,10,16,.75);--shadow:0 16px 40px rgba(0,0,0,.38)
}
*{box-sizing:border-box}
body{
  margin:0;background:var(--bg);color:var(--text);
  font-family:system-ui,-apple-system,"Segoe UI","Malgun Gothic",sans-serif;
  padding:20px 16px 36px;min-height:100vh
}
.wrap{max-width:860px;margin:0 auto;display:grid;gap:14px}
.card{
  position:relative;background:var(--card);border:1px solid var(--border);
  border-radius:var(--radius);padding:18px;box-shadow:var(--shadow)
}
.card::before{
  content:"";position:absolute;left:0;top:16px;bottom:16px;width:4px;
  border-radius:0 4px 4px 0;background:var(--bar,transparent)
}
.t-orange{--bar:linear-gradient(180deg,#ff7a3d,#ffb347)}
.t-purple{--bar:linear-gradient(180deg,#c084fc,#7c3aed)}
.t-blue{--bar:linear-gradient(180deg,#60a5fa,#2563eb)}
.t-green{--bar:linear-gradient(180deg,#34d399,#047857)}
.hero{padding-top:22px;overflow:hidden}
.hero::before{
  left:0;right:0;top:0;bottom:auto;width:auto;height:4px;border-radius:0;
  background:linear-gradient(90deg,var(--accent),var(--accent2))
}
.row{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
h1{
  margin:0;font-size:21px;font-weight:800;
  background:linear-gradient(120deg,var(--accent),var(--accent2));
  -webkit-background-clip:text;background-clip:text;color:transparent
}
h2{margin:0 0 12px;font-size:15px;font-weight:700;display:flex;align-items:center;gap:8px}
.muted{color:var(--muted);font-size:13px}
.pill{
  display:inline-flex;align-items:center;gap:6px;padding:6px 12px;border-radius:999px;
  font-size:12px;font-weight:700;background:var(--chip)
}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block}
.grid3{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px}
.stat{background:var(--chip);border-radius:12px;padding:12px}
.stat .k{font-size:12px;color:var(--muted);margin-bottom:4px}
.stat .v{font-size:15px;font-weight:700}
.controls{display:flex;gap:8px;flex-wrap:wrap}
button{
  border:1px solid var(--border);border-radius:11px;padding:9px 14px;font-size:13px;
  font-weight:600;cursor:pointer;background:var(--chip);color:var(--text);transition:.15s
}
button:hover{filter:brightness(.95)}
button.primary{background:linear-gradient(120deg,var(--accent),var(--accent2));color:#fff;border:none}
button.danger{background:rgba(220,38,38,.12);color:var(--bad);border-color:rgba(220,38,38,.25)}
button.ok{background:rgba(4,120,87,.12);color:var(--ok);border-color:rgba(4,120,87,.25)}
.filters{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:10px}
.filters input{
  flex:1;min-width:160px;padding:7px 10px;border-radius:10px;border:1px solid var(--border);
  background:var(--code);color:var(--text);font-size:13px
}
.loglist{
  max-height:360px;overflow:auto;border:1px solid var(--border);border-radius:12px;
  background:var(--code);font-family:ui-monospace,Consolas,monospace;font-size:12px
}
.logrow{
  display:grid;grid-template-columns:76px 52px 136px 1fr;gap:8px;padding:7px 10px;
  border-bottom:1px solid var(--border);align-items:start
}
.logrow:last-child{border-bottom:none}
.badge-ok{color:var(--ok);font-weight:700}
.badge-bad{color:var(--bad);font-weight:700}
.detail{word-break:break-all;color:var(--muted)}
.warn-banner{
  margin-top:10px;padding:10px 12px;border-radius:12px;font-size:13px;font-weight:600;
  background:rgba(220,38,38,.1);color:var(--bad);border:1px solid rgba(220,38,38,.25);display:none
}
.tp-form{display:grid;grid-template-columns:1.2fr 1fr 110px;gap:8px;margin-bottom:8px}
@media(max-width:640px){.tp-form{grid-template-columns:1fr}}
.tp-form input,.tp-form select{
  padding:8px 10px;border-radius:10px;border:1px solid var(--border);
  background:var(--code);color:var(--text);font-size:13px
}
.tp-row{
  display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;
  background:var(--chip);border-radius:12px;padding:10px 12px;margin-top:8px
}
.tp-badge{
  display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;margin-left:6px
}
.tp-ro{background:rgba(4,120,87,.14);color:var(--ok)}
.tp-rw{background:rgba(234,88,12,.14);color:var(--accent)}
.token-box{
  display:none;margin-top:10px;padding:12px;border-radius:12px;
  background:rgba(4,120,87,.08);border:1px solid rgba(4,120,87,.3)
}
.token-code{
  font-family:ui-monospace,Consolas,monospace;font-size:12px;word-break:break-all;
  background:var(--code);padding:8px 10px;border-radius:8px;margin:6px 0;border:1px solid var(--border)
}
.chk{display:inline-flex;align-items:center;gap:6px;font-size:13px;color:var(--muted);cursor:pointer}
</style>
</head>
<body>
<div class="wrap">
  <div class="card hero">
    <div class="row">
      <div>
        <h1>🐾 냥손PC 로컬 관제 대시보드</h1>
        <div class="muted" id="sub">불러오는 중...</div>
      </div>
      <div class="row">
        <span class="pill" id="statePill"><span class="dot" id="stateDot"></span><span id="stateText">확인 중</span></span>
        <button id="themeBtn" onclick="toggleTheme()">🌙 다크</button>
      </div>
    </div>
    <div class="warn-banner" id="flapWarn">⚠️ 최근 릴레이 주소가 짧은 간격으로 반복 변경(플랩핑)되고 있어요. VM 릴레이/터널 중복 실행 여부를 확인해 주세요.</div>
  </div>

  <div class="card t-purple">
    <h2>📡 연결 경로 · 보안 상태</h2>
    <div class="grid3">
      <div class="stat"><div class="k">1순위 · 테일스케일 (18790)</div><div class="v" id="tsStat">-</div></div>
      <div class="stat"><div class="k">2순위 · 다이렉트 HTTPS</div><div class="v" id="dirStat">-</div></div>
      <div class="stat"><div class="k">3순위 · 릴레이 (SSE)</div><div class="v" id="relStat">-</div></div>
      <div class="stat"><div class="k">소유자 전용 바인딩</div><div class="v" id="bindStat">-</div></div>
      <div class="stat"><div class="k">민감 파일 보호 가드</div><div class="v" id="guardStat">🛡️ 활성화됨</div></div>
      <div class="stat"><div class="k">병렬 애드온 (CUA Driver)</div><div class="v" id="cuaStat">-</div></div>
    </div>
  </div>

  <div class="card t-orange">
    <h2>🎛️ 즉시 제어 (루프백 전용)</h2>
    <div class="controls">
      <button id="pauseBtn" onclick="doToggle('paused')">⏸ 일시정지 전환</button>
      <button id="writeBtn" onclick="doToggle('allow_write')">✏️ 쓰기 도구 전환</button>
      <button onclick="refreshAll()">🔄 새로고침</button>
    </div>
    <div class="muted" style="margin-top:8px">이 화면은 내 PC(127.0.0.1)에서만 열리며 외부·테일넷에서는 접근할 수 없어요.</div>
  </div>

  <div class="card t-green">
    <h2>⏱️ 임시 출발지 IP 허용 (TTL · 메모리 전용)</h2>
    <div class="muted" style="margin-bottom:10px">상시 바인딩(config.json)은 건드리지 않고, 지정한 IP/CIDR + 1회용 전용 토큰을 일정 시간만 열어둬요. 재시작하거나 만료되면 자동 차단돼요.</div>
    <div class="tp-form">
      <input id="tpCidr" placeholder="IP 또는 CIDR (예: 100.88.1.10 또는 x.x.x.x/32)">
      <input id="tpLabel" placeholder="라벨 (예: Claude 임시 점검)">
      <select id="tpTtl">
        <option value="15">15분</option>
        <option value="60" selected>1시간</option>
        <option value="360">6시간</option>
        <option value="1440">24시간</option>
      </select>
    </div>
    <div class="row">
      <label class="chk"><input type="checkbox" id="tpReadOnly" checked> 🔒 읽기 전용만 허용 (권장)</label>
      <button class="primary" onclick="addTempPeer()">+ 임시 허용 · 전용 토큰 발급</button>
    </div>
    <div class="token-box" id="tpTokenBox">
      <div style="font-size:13px;font-weight:700;color:var(--ok)">✅ 임시 전용 토큰이 발급됐어요 (다시 볼 수 없으니 지금 복사하세요!)</div>
      <div class="token-code" id="tpTokenVal"></div>
      <div class="controls">
        <button class="ok" onclick="copyTempToken()">📋 토큰 복사</button>
        <button onclick="hideTempToken()">닫기</button>
      </div>
    </div>
    <div id="tpErr" class="muted" style="color:var(--bad);margin-top:6px;display:none"></div>
    <div id="tpList" style="margin-top:8px"></div>
  </div>

  <div class="card t-blue">
    <h2>📋 최근 감사 로그 (최대 80건)</h2>
    <div class="filters">
      <button onclick="setFilter('all')" id="fAll" class="primary">전체</button>
      <button onclick="setFilter('ok')" id="fOk">성공</button>
      <button onclick="setFilter('bad')" id="fBad">거부·실패</button>
      <input id="q" placeholder="도구명·IP·내용 검색..." oninput="renderLogs()">
    </div>
    <div class="loglist" id="loglist"><div class="logrow">불러오는 중...</div></div>
  </div>
</div>
<script>
const NONCE = "__UI_NONCE__";
let lastData = null;
let filterMode = "all";

if (localStorage.getItem("nyangson_pc_theme") === "dark") {
  document.body.classList.add("dark");
  document.getElementById("themeBtn").textContent = "☀️ 라이트";
}
function toggleTheme(){
  const d = document.body.classList.toggle("dark");
  localStorage.setItem("nyangson_pc_theme", d ? "dark" : "light");
  document.getElementById("themeBtn").textContent = d ? "☀️ 라이트" : "🌙 다크";
}
function fmtUptime(sec){
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h > 0 ? `${h}시간 ${m}분` : (m > 0 ? `${m}분 ${s}초` : `${s}초`);
}
function fmtTime(ts){
  if(!ts) return "-";
  const d = new Date(ts * 1000);
  return d.toTimeString().slice(0,8);
}
function setFilter(mode){
  filterMode = mode;
  ["fAll","fOk","fBad"].forEach(id => document.getElementById(id).classList.remove("primary"));
  document.getElementById(mode==="all"?"fAll":mode==="ok"?"fOk":"fBad").classList.add("primary");
  renderLogs();
}
function renderLogs(){
  const box = document.getElementById("loglist");
  if(!lastData || !lastData.audit) return;
  const q = (document.getElementById("q").value || "").toLowerCase();
  const rows = lastData.audit.filter(r => {
    if(filterMode === "ok" && !r.ok) return false;
    if(filterMode === "bad" && r.ok) return false;
    if(q && !(`${r.tool} ${r.detail}`.toLowerCase().includes(q))) return false;
    return true;
  });
  if(!rows.length){
    box.innerHTML = `<div style="padding:14px;color:var(--muted)">표시할 로그가 없어요.</div>`;
    return;
  }
  box.innerHTML = rows.map(r => {
    const cls = r.ok ? "badge-ok" : "badge-bad";
    const lbl = r.ok ? "OK" : "DENY";
    const esc = s => String(s||"").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
    return `<div class="logrow"><span>${fmtTime(r.ts)}</span><span class="${cls}">${lbl}</span><span>${esc(r.tool)}</span><span class="detail">${esc(r.detail)}</span></div>`;
  }).join("");
}
async function refreshAll(){
  try{
    const res = await fetch("/ui/api/status", {cache:"no-store"});
    if(!res.ok) return;
    const d = await res.json();
    lastData = d;
    document.getElementById("sub").textContent =
      `v${d.version} · 매뉴얼 ${d.manual_version} · 업타임 ${fmtUptime(d.uptime_sec || 0)} · HTTP :${d.http_port}`;
    const stateMap = {
      paused: ["#ef4444", "⏸ 일시정지 중"],
      tailscale: ["#9b59b6", "테일스케일 연결됨"],
      direct: ["#2e86de", "다이렉트 연결됨"],
      relay: ["#2ecc71", "릴레이 연결됨"],
      disconnected: ["#e88b3a", "연결 대기/끊김"],
    };
    const key = d.paused ? "paused" : (d.tray_state || "disconnected");
    const [col, txt] = stateMap[key] || stateMap.disconnected;
    document.getElementById("stateDot").style.background = col;
    document.getElementById("stateText").textContent = txt;

    document.getElementById("tsStat").textContent = d.tailscale_available
      ? (d.last_tailscale_age_sec != null ? `● 활성 (${Math.floor(d.last_tailscale_age_sec/60)}분 전)` : "● 망 활성 (대기)")
      : "○ 미연결";
    document.getElementById("dirStat").textContent = d.https_enabled
      ? `● 리슨 :${d.https_port}` : "○ 비활성";
    document.getElementById("relStat").textContent = d.relay_connected
      ? "● SSE 연결됨" : (d.relay_url_set ? "○ 주소 설정됨(대기)" : "○ 미설정");
    document.getElementById("bindStat").textContent = d.owner_only
      ? `🔒 ${(d.bound_peer_ips||[]).join(", ")} (${d.bound_label||"owner"})`
      : "일반 모드";
    document.getElementById("cuaStat").textContent = d.bg_addon && d.bg_addon.installed
      ? `✅ v${d.bg_addon.pinned_version || ""}` : "미설치";

    const pBtn = document.getElementById("pauseBtn");
    pBtn.textContent = d.paused ? "▶ 일시정지 해제" : "⏸ 일시정지";
    pBtn.className = d.paused ? "ok" : "danger";

    const wBtn = document.getElementById("writeBtn");
    wBtn.textContent = d.allow_write ? "✏️ 쓰기 허용: 켜짐" : "🔒 쓰기 허용: 꺼짐";
    wBtn.className = d.allow_write ? "primary" : "";

    document.getElementById("flapWarn").style.display = d.relay_flapping ? "block" : "none";
    renderTempPeers(d.temp_peers || []);
    renderLogs();
  }catch(e){}
}
function fmtRemain(sec){
  if(sec <= 0) return "만료됨";
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h > 0 ? `${h}시간 ${m}분 남음` : (m > 0 ? `${m}분 ${s}초 남음` : `${s}초 남음`);
}
function renderTempPeers(list){
  const box = document.getElementById("tpList");
  if(!list.length){
    box.innerHTML = `<div class="muted">현재 활성화된 임시 허용이 없어요 (상시 바인딩만 허용 중).</div>`;
    return;
  }
  const esc = s => String(s||"").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  box.innerHTML = list.map(item => {
    const roBadge = item.read_only
      ? `<span class="tp-badge tp-ro">읽기 전용</span>`
      : `<span class="tp-badge tp-rw">쓰기 허용</span>`;
    return `<div class="tp-row">
      <div>
        <strong>${esc(item.label)}</strong>${roBadge}
        <div class="muted" style="margin-top:2px">${esc(item.cidr)} · ${fmtRemain(item.remaining_sec||0)} · 호출 ${item.uses||0}회</div>
      </div>
      <button class="danger" onclick="revokeTempPeer('${esc(item.id)}')">즉시 해제</button>
    </div>`;
  }).join("");
}
async function addTempPeer(){
  const errEl = document.getElementById("tpErr");
  errEl.style.display = "none";
  const cidr = document.getElementById("tpCidr").value.trim();
  const label = document.getElementById("tpLabel").value.trim() || "임시 AI";
  const ttl_minutes = Number(document.getElementById("tpTtl").value || 60);
  const read_only = document.getElementById("tpReadOnly").checked;
  const res = await fetch("/ui/api/temp_peers/add", {
    method:"POST",
    headers:{"Content-Type":"application/json","X-Nyangson-UI-Nonce":NONCE},
    body:JSON.stringify({cidr, label, ttl_minutes, read_only})
  });
  const d = await res.json();
  if(!res.ok || !d.ok){
    errEl.textContent = "추가 실패: " + (d.error || res.status);
    errEl.style.display = "block";
    return;
  }
  document.getElementById("tpCidr").value = "";
  document.getElementById("tpLabel").value = "";
  document.getElementById("tpTokenVal").textContent = d.token_once;
  document.getElementById("tpTokenBox").style.display = "block";
  await refreshAll();
}
function copyTempToken(){
  const t = document.getElementById("tpTokenVal").textContent;
  navigator.clipboard.writeText(t).catch(()=>{});
}
function hideTempToken(){
  document.getElementById("tpTokenVal").textContent = "";
  document.getElementById("tpTokenBox").style.display = "none";
}
async function revokeTempPeer(id){
  await fetch("/ui/api/temp_peers/revoke", {
    method:"POST",
    headers:{"Content-Type":"application/json","X-Nyangson-UI-Nonce":NONCE},
    body:JSON.stringify({id})
  });
  await refreshAll();
}
async function doToggle(key){
  if(!lastData) return;
  const nextVal = !lastData[key];
  await fetch("/ui/api/toggle", {
    method:"POST",
    headers:{"Content-Type":"application/json","X-Nyangson-UI-Nonce":NONCE},
    body:JSON.stringify({key, value:nextVal})
  });
  await refreshAll();
}
refreshAll();
setInterval(refreshAll, 4000);
</script>
</body>
</html>
"##;
