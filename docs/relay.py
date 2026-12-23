#!/usr/bin/env python3
"""Jarvis phone stage-1 relay: outbound-only task queue between Muse and phone.

Stdlib only. The phone polls out; nothing connects into the phone.
Tokens are stored only as SHA-256 hashes. State persists to a JSON file.

Env:
  RELAY_PORT            listen port (default 8787)
  RELAY_HOST            listen host (default 127.0.0.1)
  RELAY_DATA            JSON state file (default ./relay_data.json next to cwd)
  RELAY_PAIR_TTL        pairing code lifetime seconds (default 600)
  RELAY_TASK_TTL        default task lifetime seconds (default 600)
  RELAY_ADMIN_TOKEN     if set, POST /pair/new requires this Bearer token;
                        if unset, /pair/new is loopback-only (never public)
  RELAY_PUBLIC_URL      public HTTPS relay URL; used to build one-tap pairing_link
  RELAY_RESULT_TTL      seconds a completed result is kept before purge
                        (default 3600; also purged once Muse reads it)
  RELAY_AUTOUPDATE      1 (default) = relay updates itself from the
                        MANIFEST (newer relay_version only, same protocol
                        major, SHA-256 verified, idle only, backup +
                        self-check + restart). 0 disables.
  RELAY_AUTOUPDATE_INTERVAL  seconds between checks (default 21600)
  RELAY_AUTOUPDATE_INITIAL_DELAY  seconds after boot before first
                        check (default 20)
  RELAY_UPDATE_MANIFEST_URL  MANIFEST to follow (default: official Pages)
  RELAY_RENDEZVOUS_URL  fixed HTTPS URL of the signed rendezvous pointer
                        file (e.g. a GitHub Pages JSON). Included in the
                        pairing link so the phone can find the relay again
                        after a VM reset / quick-tunnel address change,
                        without re-pairing. See README "랑데부 포인터".

API (JSON, Authorization: Bearer <token>):
  GET  /health                     -> {ok, version, capabilities, ...counts}
  GET  /status                     -> device last-seen/online + autoupdate
                                      state (admin only: loopback or
                                      RELAY_ADMIN_TOKEN, never public)
  POST /pair/new {relay_url?, rendezvous_url?}
                                   -> {pair_id, code, muse_token, expires_at,
                                       pairing_link, pairing_text}  (one-tap pairing)
  POST /pair/claim {code, device}  -> {pair_id, device_token, device,
                                       rendezvous_url}
  POST /rendezvous/pointer {relay_url, pair_id?}   (admin only)
                                   -> signed pointer JSON to publish at the
                                      fixed rendezvous URL. The phone verifies
                                      the HMAC before switching relay address.
  POST /hello          (device)    -> 광고 패킷: 앱 실행/활성화/접근성 변경
                                       즉시 {apk_version, version_code,
                                       accessibility_enabled, desired_on,
                                       service_running} 보고. 관제는 health
                                       device_summary로 바로 읽는다
  POST /tasks          (muse)      -> task   (idempotency_key supported)
  GET  /tasks/next     (device)    -> task | 204   (?timeout=5 long-poll, max 10)
  POST /tasks/{id}/result (device) -> task
  GET  /tasks/{id}     (muse)      -> task

Stage-1+routine guard: snapshot/tap/type/search/tap_best/scroll_find_tap/
scroll/wait/wait_text/wait_package/back/home/open_app/deep_link/batch + system actions (wifi/bluetooth/dnd/volume/
brightness/flashlight/youtube_play/notify) + routine_create/list/delete/
set_enabled/run (Muse-authored time routines stored on phone, checkpoint
steps pause for Muse decision via /checkpoints); dangerous tap/type targets
(purchase/payment/delete/transfer/password, Korean equivalents) are
rejected at enqueue time and cannot be unlocked by any flag.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError
from urllib.parse import urlparse, parse_qs, quote, urljoin
from urllib.request import ProxyHandler, Request, build_opener, urlopen

VERSION = "0.10.9"
BLUEPRINT_VERSION = "0.10.15"  # 관제 공간 안내 버전. 안내가 바뀔 때만 올리고, 그때만 공간 갱신 대상
SPACE_VERSION = BLUEPRINT_VERSION  # 같은 값의 별칭
PROTOCOL_VERSION = "1.0"  # APK-릴레이 규약. 메이저가 다르면 호환 불가
UPDATE_MANIFEST_URL = os.environ.get(
    "RELAY_UPDATE_MANIFEST_URL",
    "https://forsys02.github.io/jarvis-phone/MANIFEST.json")
ALLOWED_ACTIONS = {"snapshot", "tap", "type", "search", "tap_best",
                   "scroll_find_tap", "scroll", "wait",
                   "wait_text", "wait_package", "back", "home", "open_app",
                   "deep_link", "batch",
                   "wifi_on", "wifi_off", "bluetooth_on", "bluetooth_off",
                   "dnd_on", "dnd_off", "volume_set", "brightness_set",
                   "flashlight_on", "flashlight_off", "youtube_play", "notify",
                   "routine_create", "routine_list", "routine_delete",
                   "routine_set_enabled", "routine_run",
                   # page2 고급 부스터 (필요한 사람만, 앱 허용 게이트)
                   "booster_status", "booster_open", "adb_pair", "adb_connect",
                   "adb_shell", "adb_grant_self", "wireless_debug_on",
                   "wireless_debug_off", "tailscale_on", "tailscale_off"}
# 관제 Muse가 GET /health 한 번으로 실제 제공 기능을 확인하는 카탈로그.
# 설명은 구현과 같은 파일에 둬서 기능 추가 시 함께 갱신한다.
CAPABILITIES = {
    "catalog_version": BLUEPRINT_VERSION,  # 카탈로그=관제 안내. 바뀌면 space 버전을 올린다
    "how_to_use": "작업 전 GET /health의 capabilities를 읽고, 여기 없는 액션은 없다고 판단한다. 한 작업은 batch 한큐로 완결하고 결과는 GET /tasks/{id}?timeout=10 롱폴링으로 받는다.",
    "screen": {
        "snapshot": {"payload": {"mode": "diff|compact|touchable|summary|full (기본 full, 관제 기본은 diff/compact)"},
                     "returns": "화면 구조·라벨·클릭 영역·generation·screen_hash·captured_at, 비밀번호 마스킹, 최대 200노드 우선순위 절단",
                     "note": "이미지 분석이 아니라 접근성 구조 분석. 스크린샷 없음"},
        "tap": {"payload": {"label": "정확한 라벨 우선", "exact": True, "x/y": "좌표는 최후수단"}},
        "type": {"payload": {"value": "최대 2000자", "target/label/hint": "입력칸 지정", "clear": "true면 교체"},
                 "note": "키보드 앱과 무관하게 ACTION_SET_TEXT 직접 입력, 비밀번호/위험 라벨 칸 차단"},
        "search": {"payload": {"value": "검색어", "target/label/hint": "검색칸 지정"},
                   "speed": "잔제 교체 입력(재클릭 없음)+IME 엔터/검색 제출 한큐"},
        "tap_best": {"payload": {"query": "후보 핵심어"},
                     "speed": "폰 안에서 후보 점수(토큰·가격·평점·카드 면적, 편집칸/헤더/위험 제외) 매겨 바로 탭"},
        "scroll_find_tap": {"payload": {"query": "후보 핵심어", "max_scrolls": "0~20, 기본 8", "direction": "down|up|left|right"},
                            "speed": "스크롤 탐색+후보 선택+탭을 폰 안에서 완결"},
        "scroll": {"payload": {"direction": "down|up|left|right"}},
        "wait": {"payload": {"ms": "고정 대기, 가능하면 expect/wait_text로 대체"}},
        "wait_text": {"payload": {"text": "기다릴 문구"}, "speed": "접근성 이벤트 generation으로 즉시 깨어남"},
        "wait_package": {"payload": {"package": "기다릴 앱 패키지"}, "speed": "이벤트 기반"},
        "back": {}, "home": {},
        "open_app": {"payload": {"package": "앱 패키지명"}},
        "deep_link": {"payload": {"uri": "URI, file/content/intent/javascript/data/blob/about 차단"}},
        "batch": {"payload": {"steps": "최대 50단계, 중첩 금지, snapshot 최대 2", "observe": "diff 기본|compact|touchable|full|summary|none"},
                  "speed": "act+observe 한큐, 단계마다 expect_text/expect_absent_text/expect_package 신호·if_package 창 조건, 실패 지점 관찰 동봉·전체 재실행 금지, 단계별 elapsed_ms"},
    },
    "system": {
        "wifi_on/wifi_off": "패널+접근성 토글 후 실제 상태 검증",
        "bluetooth_on/bluetooth_off": "패널+접근성 토글 후 실제 상태 검증",
        "dnd_on/dnd_off": "방해금지", "volume_set": {"percent": "0~100"},
        "brightness_set": {"percent": "0~100"},
        "flashlight_on/flashlight_off": "손전등",
        "youtube_play": {"payload": {"query": "검색어(최대 200자)|url|video_id"}, "note": "검색 결과 카드 뜨는 즉시 탭, 광고/로그인 판단은 checkpoint"},
        "notify": {"payload": {"text": "알림 문구"}},
    },
    "routines": {
        "routine_create": {"payload": {"routine": {"id": "영숫자_- 1~64", "name": "최대 100자",
            "trigger": {"type": "time", "time": "HH:MM", "days": "1~7 배열(선택)"},
            "missed_policy": "skip|run_late", "steps": "1~20단계, batch/routine_* 제외, checkpoint 허용"}}},
        "routine_list": {}, "routine_delete": {"payload": {"id": "루틴 id"}},
        "routine_set_enabled": {"payload": {"id": "루틴 id", "enabled": True}},
        "routine_run": {"payload": {"id": "루틴 id"}},
        "checkpoint": {"where": "루틴 단계 전용", "payload": {"question": "판단 질문", "on_timeout": "stop_and_report 기본|continue"},
                       "flow": "폰이 snapshot+질문 업로드→Muse 롱폴링 판단(continue/branch/stop/ask_user)→재개, 판단 후 snapshot 삭제"},
        "note": "폰 저장·AlarmManager·재부팅/시간대 복구·정확알람 없으면 부정확 폴백 표시·감사 로그. 수정/새 액션/대상 변경은 재승인",
    },
    "speed_rules_for_muse": [
        "단계마다 snapshot 왕복 금지: batch 최대 50단계 한큐 + observe=diff + expect 신호로 완결",
        "검색은 search, 후보 선택은 tap_best/scroll_find_tap으로 폰 안에서 끝내기",
        "고정 sleep 대신 wait_text/wait_package/expect_* 이벤트 대기",
        "snapshot은 diff/compact/touchable 먼저, full은 필요할 때만",
        "결과·체크포인트는 ?timeout=10 롱폴링, 짧은 폴링 금지",
        "실패하면 실패 지점 관찰로 그 단계부터 이어가기, 전체 재실행 금지",
        "단계별 elapsed_ms로 느린 구간을 숫자로 확인",
    ],
    "guards": {
        "danger_blocked": "구매·결제·삭제·송금·이체·비밀번호·인증번호 라벨 탭/입력은 릴레이+APK 양쪽 차단, 해제 스위치 없음",
        "window_guard": "target_package 불일치 시 즉시 중단(if_package 단계는 건너뜀)",
        "task_permit": "대상 앱·허용 액션·만료(기본 10분)·멱등 키, 만료 작업 실행 안 함",
        "install_mode": "사용자가 앱에서 직접 켠 10분만 허용 패키지 전이 창가드 완화, 요약·마스킹 snapshot 최대 30회, 입력/좌표탭 금지, 위험가드 고정",
        "keyword_limit": "아이콘/이미지 버튼·다른 표현은 키워드 가드가 놓칠 수 있음. 승인 카드에 대상 앱·라벨 표시",
    },
    "connection": {
        "pairing": "pairing_link 한 번 탭/복사로 자동 연결, URL·코드 따로 입력 없음",
        "rendezvous": "VM 리셋·터널 주소 변경 시 서명 포인터 검증 후 재페어링 없이 주소만 교체",
        "update_check": "구성요소별 대조: 앱 표시 버전 vs MANIFEST apk_version, health relay_version vs MANIFEST relay_version, 공간 안내 버전 vs MANIFEST space_version. 숫자 동일 여부는 보지 않는다. 관제는 열 때와 보이는 동안 30초마다 health+MANIFEST를 다시 읽어 저장 기록이 아니라 지금 값을 보여주고, 조회 실패 시 기록 시각을 붙여 흐리게 표시한다",
        "autoupdate": "릴레이가 스스로 업데이트한다(Muse 신경 불필요): 부팅 20초 뒤와 6시간마다 MANIFEST 확인, relay_version이 더 새것이고 프로토콜 메이저가 같을 때만, relay_sha256 검증+구문/--check 통과+작업 큐·체크포인트가 비었을 때만 백업 후 원자 교체하고 재시작한다. 실패하면 옛 파일 그대로. RELAY_AUTOUPDATE=0으로 끌 수 있다. 자동 업데이트가 없는 옛 릴레이(0.10.3 이하)는 bootstrap_relay.py 한 줄 실행으로 끌어올린다(curl -fsSL https://forsys02.github.io/jarvis-phone/bootstrap_relay.py -o /tmp/bootstrap_relay.py && python3 /tmp/bootstrap_relay.py). 설치·업데이트 완료는 health relay_version이 MANIFEST와 일치하고 공개 주소가 고정 주소일 때만 선언한다",
        "hello": "냥손은 업데이트 후 실행·앱 열기·활성화 버튼 터치·접근성 켜짐/꺼짐·릴레이 서비스 시작 때 POST /hello 광고 패킷을 스스로 보낸다(apk_version/version_code/accessibility_enabled/desired_on/service_running). 폴링 헤더만 기다리지 않는다. 공개 프록시 허용목록에는 POST /hello(기기 토큰)를 health/pair claim/tasks와 함께 열고, pair/new·status는 열지 않는다",
        "status": "GET /status(관리자 전용: 루프백 또는 RELAY_ADMIN_TOKEN) = 폰별 마지막 접속·온라인·APK 보고 버전·접근성·hello 시각·자동 업데이트 상태. 폰 수는 정확히 나눈다: online_devices=최근 90초 안에 닿은 폰만(연결된 폰 수), paired_devices=페어링 완료 누적, offline_devices=페어링됐지만 지금 안 닿는 폰, pending_pairs=아직 claim 안 된 유효 코드, pairs=옛 호환용 전체 기록 수(연결 수로 표시 금지). 만료된 미claim 코드는 집계 때 정리한다. 공개 health에는 기기명 없이 device_summary(같은 개수+가장 최근 폰 상태)만 나간다. 관제는 열 때+30초마다 health device_summary를 읽고 '연결된 폰'은 online_devices만 쓴다",
        "onboarding": "접근성 마법사(제한된 설정 허용)→배터리 예외→페어링, 앱 화면 실제 버전 표시",
    },
    "page2_booster": {
        "note": "필요한 사람만 여는 고급 부스터. 기본 온보딩에 넣지 않는다. booster_status(읽기) 외 액션은 사용자가 냥손 앱 page2에서 \"고급 부스터 허용\"을 켠 경우에만 실행된다. A 먼저 권장(ADB가 켜지면 B 설정 일부를 대신할 수 있음).",
        "booster_status": {"returns": "consent, 개발자 옵션, 무선디버깅 on/off·지원, WRITE_SECURE_SETTINGS 부여, ADB 페어링/접속, 재부팅 복구, Tailscale 설치/버전/VPN 활성/always-on(Android 12+ 읽기 불가 시 always_on_readable=false, always_on_tailscale=null)/tailnet IP(100.64/10)"},
        "booster_open": {"payload": {"screen": "device_info|developer|wireless_debug|vpn|tailscale_install|tailscale_app|tailscale_app_info"},
                         "note": "개발자 옵션이 꺼져 있으면 정보 화면(빌드번호 7연타)으로 보냄. PIN은 사람 직접"},
        "adb_pair": {"payload": {"code": "사용자가 설정 다이얼로그에서 본 6자리"},
                     "note": "mDNS로 페어링 포트 자동 발견, 코드는 저장 안 함. snapshot으로 코드를 읽어 자동 페어링하지 않는다(본인 존재 증명). 페어링 직후 접속+자기 권한 부여 시도"},
        "adb_connect": {"note": "127.0.0.1 자기 adbd에만 접속. 외부 주소 연결 없음"},
        "adb_shell": {"payload": {"command": "화이트리스트만: id, getprop, settings get, adb_wifi_enabled/접근성 복구 put, 자기 pm grant, input tap/swipe/keyevent 숫자, dumpsys accessibility, cmd package list packages"},
                      "note": "셸 메타문자·임의 명령 거부, 출력 8000자 절단"},
        "adb_grant_self": {"note": "WRITE_SECURE_SETTINGS 자기 부여. 샤오미는 USB 디버깅(보안 설정) 추가 토글 필요할 수 있음"},
        "wireless_debug_on/wireless_debug_off": "권한 부여 후 직접 토글, 없으면 개발자 옵션 화면 열고 사람 게이트. 재부팅 후 자동 재켜기+재접속(30초~5분 재시도)",
        "tailscale_on/tailscale_off": "공개 자동화 인텐트(AutomationActivity→IPNReceiver 폴백) 후 VPN 활성 실제 검증. 최초 로그인/VPN 동의는 사람 직접. auth key는 일회용으로 발급해 복사 가능한 한 줄로 주고 사용자가 직접 붙여넣는 것을 기본으로 한다(릴레이 payload에 키를 싣지 않음)",
        "human_gates": ["개발자 옵션 PIN", "이 네트워크에서 무선 디버깅 허용", "페어링 코드 직접 입력(알림 답장/앱 입력칸)", "Tailscale 설치 확인", "VPN 연결 요청 OK", "로그인 SSO/auth key", "기기 승인(켜진 tailnet)"],
        "undo": "wireless_debug_off, tailscale_off, 앱 page2 되돌리기 버튼, 부스터 허용 끄기",
        "warnings": ["개발자 옵션을 켜면 일부 은행·결제 앱이 막을 수 있음", "Wi-Fi 없으면 무선디버깅 시작 불가", "Android 11~12는 허용 네트워크를 재부팅 후 잊을 수 있음", "VPN은 1개만이라 다른 VPN·광고차단과 충돌 가능", "\"VPN 없이 연결 차단\"은 기본 끔 유지"],
    },
    "not_supported": ["임의 셸 명령(화이트리스트 외)", "스크린샷·이미지 분석", "구매·결제·삭제·송금·비밀번호/인증번호 자동 입력",
                      "자동 전화 걸기·통화 중 음성 재생", "음성 인식/TTS(냥손 자체)", "외부 주소 adbd 연결", "iOS"],
}

ROUTINE_STEP_ACTIONS = (ALLOWED_ACTIONS - {"batch", "routine_create", "routine_list",
                        "routine_delete", "routine_set_enabled", "routine_run",
                        # page2 페어링/셸/화면 이동은 예약 실행하지 않는다.
                        "adb_pair", "adb_shell", "adb_grant_self",
                        "booster_open"}) | {"checkpoint"}
BLOCKED_SCHEMES = {"file", "content", "intent", "javascript", "data", "blob", "about"}
DANGER_WORDS = (
    "구매", "결제", "삭제", "송금", "이체", "비밀번호", "인증번호",
    "purchase", "payment", "pay now", "delete", "transfer", "password",
    "checkout", "buy now",
)
MAX_BODY = 256 * 1024


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now() -> float:
    return time.time()


class Store:
    def __init__(self, path: str):
        self.path = path
        # RLock+Condition: 폴링 sleep 없이 작업/판단 도착 순간 깨운다.
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.data = {"pairs": {}, "tasks": {}, "checkpoints": {}}
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self.data["pairs"] = loaded.get("pairs", {})
                    self.data["tasks"] = loaded.get("tasks", {})
                    self.data["checkpoints"] = loaded.get("checkpoints", {})
            except (OSError, ValueError):
                pass  # corrupt state file: start empty rather than crash

    def save_locked(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False)
        os.replace(tmp, self.path)


class Relay:
    def __init__(self, data_path: str, pair_ttl: int = 600, task_ttl: int = 600,
                 admin_token: str = None, result_ttl: int = 3600,
                 claim_max_failures: int = 10, claim_window: int = 600):
        self.store = Store(data_path)
        self.pair_ttl = pair_ttl
        self.task_ttl = task_ttl
        self.admin_token = admin_token or None
        self.result_ttl = result_ttl
        self.claim_max_failures = claim_max_failures
        self.claim_window = claim_window
        self._claim_failures = {}  # client_ip -> [failure timestamps]
        self._seen_saved_at = {}   # pair_id -> last persisted last_seen_at
        self.autoupdate_state = {"enabled": False, "last_check_at": None,
                                 "last_result": "not_started",
                                 "pending_version": None}

    def admin_ok(self, token, client_ip):
        """Pairing-code issuance is admin-only: Bearer RELAY_ADMIN_TOKEN if
        configured, otherwise loopback callers only. Never public."""
        if self.admin_token:
            return bool(token) and hmac.compare_digest(token, self.admin_token)
        return client_ip in ("127.0.0.1", "::1", "localhost")

    # ---- auth helpers -------------------------------------------------
    def _pair_by_token(self, token, field):
        if not token:
            return None
        digest = _hash(token)
        for pair in self.store.data["pairs"].values():
            stored = pair.get(field)
            if stored and hmac.compare_digest(stored, digest):
                return pair
        return None

    def pair_for_muse(self, token):
        return self._pair_by_token(token, "muse_token_hash")

    def pair_for_device(self, token):
        return self._pair_by_token(token, "device_token_hash")

    # ---- pairing ------------------------------------------------------
    @staticmethod
    def _valid_https_url(url):
        return (isinstance(url, str) and url.startswith("https://")
                and len(url) <= 2048 and not any(c.isspace() for c in url))

    def pair_new(self, relay_url=None, rendezvous_url=None):
        rendezvous = (rendezvous_url
                      or os.environ.get("RELAY_RENDEZVOUS_URL") or "").strip().rstrip("/")
        if rendezvous and not self._valid_https_url(rendezvous):
            rendezvous = ""  # bad pointer URL: pairing still works, no auto-reconnect
        code = "%06d" % secrets.randbelow(1_000_000)
        muse_token = secrets.token_urlsafe(32)
        pair_id = uuid.uuid4().hex
        expires_at = _now() + self.pair_ttl
        with self.store.lock:
            self.store.data["pairs"][pair_id] = {
                "pair_id": pair_id,
                "code_hash": _hash(code),
                "code_expires_at": expires_at,
                "code_used": False,
                "muse_token_hash": _hash(muse_token),
                "device_token_hash": None,
                "device": None,
                "rendezvous_url": rendezvous or None,
                "rendezvous_seq": 0,
                "created_at": _now(),
            }
            self.store.save_locked()
        result = {"pair_id": pair_id, "code": code, "muse_token": muse_token,
                  "expires_at": expires_at}
        # 한 번에 페어링: 사용자는 URL과 코드를 따로 입력하지 않는다.
        # Muse/공간은 pairing_link 하나만 탭 가능한 링크/복사 버튼/QR로 보여준다.
        public = (relay_url or os.environ.get("RELAY_PUBLIC_URL") or "").strip().rstrip("/")
        if public.startswith(("https://", "http://")):
            link = "nyangson://pair?relay=%s&code=%s" % (quote(public, safe=""), code)
            if rendezvous:
                link += "&rendezvous=" + quote(rendezvous, safe="")
                result["rendezvous_url"] = rendezvous
            result["relay_url"] = public
            result["pairing_link"] = link
            result["pairing_text"] = "냥손 한 번에 연결: " + link
        return result

    def _claim_rate_limited(self, client_ip):
        now = _now()
        fails = [t for t in self._claim_failures.get(client_ip, [])
                 if now - t < self.claim_window]
        self._claim_failures[client_ip] = fails
        return len(fails) >= self.claim_max_failures

    def _claim_failed(self, client_ip):
        self._claim_failures.setdefault(client_ip, []).append(_now())

    def pair_claim(self, code, device, client_ip="unknown", apk_version=None):
        if not code or not device:
            return None, (400, "code_and_device_required")
        if self._claim_rate_limited(client_ip):
            return None, (429, "too_many_claim_attempts")
        digest = _hash(str(code))
        with self.store.lock:
            for pair in self.store.data["pairs"].values():
                if not hmac.compare_digest(pair["code_hash"], digest):
                    continue
                if pair["code_used"]:
                    self._claim_failed(client_ip)
                    return None, (409, "code_already_used")
                if _now() > pair["code_expires_at"]:
                    self._claim_failed(client_ip)
                    return None, (410, "code_expired")
                device_token = secrets.token_urlsafe(32)
                pair["code_used"] = True
                pair["device_token_hash"] = _hash(device_token)
                pair["device"] = str(device)[:128]
                pair["claimed_at"] = _now()
                pair["last_seen_at"] = _now()
                if apk_version:
                    pair["apk_version"] = str(apk_version)[:32]
                self.store.save_locked()
                self._claim_failures.pop(client_ip, None)
                return {"pair_id": pair["pair_id"],
                        "device_token": device_token,
                        "device": pair["device"],
                        "rendezvous_url": pair.get("rendezvous_url")}, None
        self._claim_failed(client_ip)
        return None, (404, "code_not_found")

    # ---- rendezvous pointer (VM reset / tunnel address change) --------
    def rendezvous_pointer(self, relay_url, pair_id=None):
        """Signed pointer the phone can trust from a fixed public URL.

        The VM may be reset and a quick-tunnel address changes with it; the
        phone only knows the old address. Muse republishes this JSON at the
        fixed rendezvous URL (own domain / GitHub Pages) after every boot or
        address change. The phone fetches it after repeated poll failures,
        verifies the HMAC, and swaps only the relay address — the device
        token in relay_data.json survives the reset, so no re-pairing and
        no user tap is needed.

        Key: SHA-256(device_token) raw bytes. The phone derives it from its
        token; the relay already stores exactly that hash, so no new secret
        is stored. Anyone who can merely write the public pointer file
        cannot forge a signature and redirect the phone (which would leak
        the device token to a fake relay). seq is monotonic per pair so an
        old pointer cannot be replayed over a newer one.
        """
        public = (relay_url or "").strip().rstrip("/")
        if not self._valid_https_url(public):
            return None, (400, "rendezvous_relay_url_must_be_https")
        with self.store.lock:
            pair = None
            if pair_id:
                pair = self.store.data["pairs"].get(str(pair_id))
            else:
                claimed = [p for p in self.store.data["pairs"].values()
                           if p.get("device_token_hash")]
                if claimed:
                    pair = max(claimed, key=lambda p: p.get("claimed_at", 0))
            if not pair:
                return None, (404, "pair_not_found")
            if not pair.get("device_token_hash"):
                return None, (409, "pair_not_claimed_yet")
            pair["rendezvous_seq"] = int(pair.get("rendezvous_seq", 0)) + 1
            seq = pair["rendezvous_seq"]
            issued_at = int(_now())
            message = "nyangson-rendezvous-v1\n%s\n%s\n%d\n%d" % (
                pair["pair_id"], public, seq, issued_at)
            sig = hmac.new(bytes.fromhex(pair["device_token_hash"]),
                           message.encode("utf-8"), hashlib.sha256).hexdigest()
            self.store.save_locked()
            return {"v": 1, "pair_id": pair["pair_id"], "relay_url": public,
                    "seq": seq, "issued_at": issued_at, "sig": sig}, None

    # ---- tasks --------------------------------------------------------
    @classmethod
    def _danger_check(cls, action, payload):
        if action not in ALLOWED_ACTIONS and action != "checkpoint":
            return "action_not_allowed_stage1"
        if action == "batch":
            steps = payload.get("steps")
            if not isinstance(steps, list) or not steps:
                return "batch_needs_steps"
            if len(steps) > 50:
                return "batch_too_many_steps"
            if sum(1 for st in steps if isinstance(st, dict)
                   and st.get("action") == "snapshot") > 2:
                return "batch_too_many_snapshots"
            for st in steps:
                if not isinstance(st, dict):
                    return "batch_step_must_be_object"
                step_action = str(st.get("action", ""))
                if step_action == "batch":
                    return "nested_batch_not_allowed"
                step_payload = st.get("payload") or {}
                if not isinstance(step_payload, dict):
                    return "payload_must_be_object"
                err = cls._danger_check(step_action, step_payload)
                if err:
                    return err
            return None
        if action == "tap":
            text = " ".join(str(payload.get(k, "")) for k in
                            ("label", "text", "target", "content_description"))
            if payload.get("is_password"):
                return "danger_blocked_password_field"
            if any(w in text.lower() for w in DANGER_WORDS):
                return "danger_blocked"
        elif action == "type":
            if payload.get("is_password"):
                return "danger_blocked_password_field"
            # 입력칸 라벨만 검사한다. 쓸 글자(value) 자체는 검사하지 않는다.
            label = " ".join(str(payload.get(k, "")) for k in
                             ("label", "target", "content_description", "hint"))
            if any(w in label.lower() for w in DANGER_WORDS):
                return "danger_blocked"
            value = payload.get("value", payload.get("text_to_type", ""))
            if not isinstance(value, str):
                return "value_must_be_string"
            if not value and not payload.get("clear"):
                return "value_required"
            if len(value) > 2000:
                return "value_too_long"
        elif action == "search":
            if payload.get("is_password"):
                return "danger_blocked_password_field"
            label = " ".join(str(payload.get(k, "")) for k in
                             ("label", "target", "content_description", "hint"))
            if any(w in label.lower() for w in DANGER_WORDS):
                return "danger_blocked"
            value = payload.get("value", payload.get("query", ""))
            if not isinstance(value, str) or not value.strip():
                return "search_needs_value"
            if len(value) > 2000:
                return "value_too_long"
        elif action in ("tap_best", "scroll_find_tap"):
            query = " ".join(str(payload.get(k, "")) for k in
                             ("query", "label", "text", "target"))
            if not query.strip():
                return "tap_best_needs_query"
            if any(w in query.lower() for w in DANGER_WORDS):
                return "danger_blocked"
            try:
                max_scrolls = int(payload.get("max_scrolls", 8))
            except (TypeError, ValueError):
                return "bad_max_scrolls"
            if not 0 <= max_scrolls <= 20:
                return "bad_max_scrolls"
            if str(payload.get("direction", "down")).lower() not in (
                    "down", "up", "left", "right"):
                return "bad_direction"
        elif action == "wait_package":
            pkg = str(payload.get("package") or payload.get("pkg")
                      or payload.get("target_package") or "")
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+", pkg):
                return "bad_package"
        elif action == "snapshot":
            if str(payload.get("mode", "full")) not in (
                    "full", "compact", "touchable", "diff", "summary"):
                return "bad_snapshot_mode"
        elif action == "scroll":
            if str(payload.get("direction", "down")).lower() not in (
                    "down", "up", "left", "right"):
                return "bad_direction"
        elif action == "wait_text":
            if not str(payload.get("text", "")).strip():
                return "wait_text_needs_text"
        elif action == "open_app":
            pkg = str(payload.get("package") or payload.get("pkg")
                      or payload.get("target_package") or "")
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+", pkg):
                return "bad_package"
        elif action == "deep_link":
            uri = str(payload.get("uri") or payload.get("url") or "")
            if not uri or len(uri) > 2048:
                return "bad_uri"
            scheme = uri.split(":", 1)[0].lower() if ":" in uri else ""
            if not re.fullmatch(r"[a-z][a-z0-9+.-]*", scheme):
                return "bad_uri_scheme"
            if scheme in BLOCKED_SCHEMES:
                return "danger_blocked_scheme"
        elif action in ("volume_set", "brightness_set"):
            try:
                pct = int(payload.get("percent"))
            except (TypeError, ValueError):
                return "bad_percent"
            if not 0 <= pct <= 100:
                return "bad_percent"
        elif action == "youtube_play":
            if not any(str(payload.get(k, "")).strip() for k in ("query", "url", "video_id")):
                return "youtube_needs_query_or_url"
            if len(str(payload.get("query", ""))) > 200:
                return "bad_query"
        elif action == "notify":
            if not str(payload.get("text", "")).strip():
                return "notify_needs_text"
        elif action == "checkpoint":
            if str(payload.get("on_timeout", "stop_and_report")) not in (
                    "stop_and_report", "continue"):
                return "bad_on_timeout"
        elif action == "booster_open":
            if str(payload.get("screen", "")) not in (
                    "device_info", "developer", "wireless_debug", "vpn",
                    "tailscale_install", "tailscale_app", "tailscale_app_info"):
                return "bad_booster_screen"
        elif action == "adb_pair":
            if not re.fullmatch(r"\d{6}", str(payload.get("code", "")).strip()):
                return "bad_pair_code"
        elif action == "adb_shell":
            if not cls._adb_shell_allowed(str(payload.get("command", ""))):
                return "adb_shell_not_allowed"
        elif action.startswith("routine_"):
            return cls._routine_check(action, payload)
        return None

    _ADB_SHELL_PATTERNS = [re.compile(p) for p in (
        r"^id$",
        r"^getprop [A-Za-z0-9._-]+$",
        r"^settings get (global|secure|system) [A-Za-z0-9_]+$",
        r"^settings put global adb_wifi_enabled [01]$",
        r"^settings put secure enabled_accessibility_services [A-Za-z0-9_./:]+$",
        r"^settings put secure accessibility_enabled [01]$",
        r"^pm grant com\.binu\.nyangson android\.permission\.(WRITE_SECURE_SETTINGS|POST_NOTIFICATIONS)$",
        r"^input (tap|swipe) \d{1,5} \d{1,5}( \d{1,5} \d{1,5}( \d{1,5})?)?$",
        r"^input keyevent \d{1,4}$",
        r"^dumpsys accessibility$",
        r"^cmd package list packages$",
    )]

    @classmethod
    def _adb_shell_allowed(cls, command):
        cmd = command.strip()
        if not cmd or len(cmd) > 300:
            return False
        if re.search(r"[;|&$`\\<>\n\r\"\'(){}!#*?~]", cmd):
            return False
        return any(p.match(cmd) for p in cls._ADB_SHELL_PATTERNS)

    @classmethod
    def _routine_check(cls, action, payload):
        if action == "routine_list":
            return None
        if action in ("routine_delete", "routine_set_enabled", "routine_run"):
            rid = str(payload.get("id", ""))
            return None if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rid) else "bad_routine_id"
        routine = payload.get("routine")
        if not isinstance(routine, dict):
            return "routine_required"
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(routine.get("id", ""))):
            return "bad_routine_id"
        if not str(routine.get("name", "")).strip() or len(str(routine["name"])) > 100:
            return "bad_routine_name"
        trigger = routine.get("trigger") or {}
        if trigger.get("type") != "time" or not re.fullmatch(
                r"([01]\d|2[0-3]):[0-5]\d", str(trigger.get("time", ""))):
            return "bad_trigger_time"
        days = trigger.get("days") or []
        if not isinstance(days, list) or any(
                not isinstance(d, int) or d < 1 or d > 7 for d in days):
            return "bad_trigger_days"
        if routine.get("missed_policy", "skip") not in ("skip", "run_late"):
            return "bad_missed_policy"
        steps = routine.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
            return "bad_routine_steps"
        for st in steps:
            if not isinstance(st, dict):
                return "routine_step_must_be_object"
            step_action = str(st.get("action", ""))
            if step_action not in ROUTINE_STEP_ACTIONS:
                return "routine_action_not_allowed: " + step_action
            step_payload = st.get("payload") or {}
            if not isinstance(step_payload, dict):
                return "payload_must_be_object"
            err = cls._danger_check(step_action, step_payload) \
                if step_action != "checkpoint" else cls._danger_check("checkpoint", step_payload)
            if err:
                return err
        return None

    def task_create(self, pair, body):
        action = str(body.get("action", "snapshot"))
        payload = body.get("payload") or {}
        if not isinstance(payload, dict):
            return None, (400, "payload_must_be_object")
        danger = self._danger_check(action, payload)
        if danger:
            status = 400 if danger.startswith((
                "value_", "bad_", "batch_needs", "batch_too", "batch_step",
                "wait_text_needs", "payload_must")) else 403
            return None, (status, danger)
        idem = body.get("idempotency_key")
        ttl = body.get("ttl_seconds", self.task_ttl)
        try:
            ttl = max(10, min(int(ttl), 3600))
        except (TypeError, ValueError):
            return None, (400, "bad_ttl_seconds")
        with self.store.lock:
            if idem:
                for task in self.store.data["tasks"].values():
                    if (task["pair_id"] == pair["pair_id"]
                            and task.get("idempotency_key") == idem):
                        return self._public(task), None  # idempotent replay
            task = {
                "id": uuid.uuid4().hex,
                "pair_id": pair["pair_id"],
                "action": action,
                "payload": payload,
                "target_package": body.get("target_package"),
                "observe": body.get("observe") or payload.get("observe"),
                "allowed_actions": sorted(ALLOWED_ACTIONS),
                "idempotency_key": idem,
                "status": "queued",
                "result": None,
                "created_at": _now(),
                "expires_at": _now() + ttl,
                "delivered_at": None,
                "completed_at": None,
            }
            self.store.data["tasks"][task["id"]] = task
            self.store.save_locked()
            self.store.cond.notify_all()  # 폰 롱폴링 즉시 깨움
            return self._public(task), None

    def _expire_locked(self, task):
        if task["status"] in ("queued", "delivered") and _now() > task["expires_at"]:
            task["status"] = "expired"
            return True
        return False

    def task_next(self, pair, timeout):
        deadline = _now() + timeout
        with self.store.cond:
            while True:
                changed = False
                candidate = None
                for task in sorted(self.store.data["tasks"].values(),
                                   key=lambda t: t["created_at"]):
                    if task["pair_id"] != pair["pair_id"]:
                        continue
                    if self._expire_locked(task):
                        changed = True
                        continue
                    if task["status"] == "queued" and candidate is None:
                        candidate = task
                if candidate is not None:
                    candidate["status"] = "delivered"
                    candidate["delivered_at"] = _now()
                    self.store.save_locked()
                    return self._public(candidate)
                if changed:
                    self.store.save_locked()
                left = deadline - _now()
                if left <= 0:
                    return None
                self.store.cond.wait(left)  # sleep 폴링 없음

    def task_result(self, pair, task_id, body):
        with self.store.lock:
            task = self.store.data["tasks"].get(task_id)
            if not task or task["pair_id"] != pair["pair_id"]:
                return None, (404, "task_not_found")
            if self._expire_locked(task):
                self.store.save_locked()
                return None, (410, "task_expired")
            if task["status"] in ("done", "failed"):
                return self._public(task), None  # idempotent result replay
            ok = body.get("ok", True)
            task["status"] = "done" if ok else "failed"
            task["result"] = body.get("result")
            task["completed_at"] = _now()
            self.store.save_locked()
            self.store.cond.notify_all()  # Muse 결과 롱폴링 즉시 깨움
            return self._public(task), None

    def _purge_result_locked(self, task):
        """Screen content does not linger: drop result+payload, keep metadata."""
        if task.get("result") is not None or task.get("payload"):
            task["result"] = None
            task["payload"] = {}
            task["result_purged"] = True
            return True
        return False

    def _purge_old_results_locked(self):
        changed = False
        for task in self.store.data["tasks"].values():
            done_at = task.get("completed_at")
            if (task["status"] in ("done", "failed") and done_at
                    and _now() - done_at > self.result_ttl):
                changed = self._purge_result_locked(task) or changed
        return changed

    def task_get(self, pair, task_id, timeout=0):
        """timeout>0이면 완료까지 롱폴링한다(Muse 쪽 폴링 왕복 제거)."""
        deadline = _now() + max(0.0, timeout)
        with self.store.cond:
            while True:
                task = self.store.data["tasks"].get(task_id)
                if not task or task["pair_id"] != pair["pair_id"]:
                    return None, (404, "task_not_found")
                self._expire_locked(task)
                if task["status"] in ("done", "failed", "expired"):
                    public = self._public(task)
                    if task["status"] in ("done", "failed"):
                        self._purge_result_locked(task)
                    self.store.save_locked()
                    return public, None
                left = deadline - _now()
                if left <= 0:
                    self.store.save_locked()
                    return self._public(task), None
                self.store.cond.wait(left)

    @staticmethod
    def _public(task):
        return {k: task.get(k) for k in (
            "id", "action", "payload", "target_package", "observe",
            "allowed_actions",
            "idempotency_key", "status", "result", "result_purged", "created_at",
            "expires_at", "delivered_at", "completed_at")}

    # ---- checkpoints (routine brain intervention) ----------------------
    def checkpoint_create(self, pair, body):
        question = str(body.get("question", ""))[:500]
        cp = {"id": uuid.uuid4().hex, "pair_id": pair["pair_id"],
              "routine_id": str(body.get("routine_id", ""))[:64],
              "question": question, "snapshot": body.get("snapshot"),
              "status": "pending", "decision": None, "branch_steps": None,
              "created_at": _now()}
        with self.store.lock:
            self.store.data.setdefault("checkpoints", {})[cp["id"]] = cp
            self.store.save_locked()
            self.store.cond.notify_all()
        return {k: cp[k] for k in ("id", "routine_id", "question", "status", "created_at")}

    def checkpoint_list(self, pair, timeout=0):
        deadline = _now() + max(0.0, timeout)
        with self.store.cond:
            while True:
                pending = [{k: cp.get(k) for k in ("id", "routine_id", "question",
                                                     "snapshot", "status",
                                                     "created_at")}
                           for cp in self.store.data.get("checkpoints", {}).values()
                           if cp["pair_id"] == pair["pair_id"]
                           and cp["status"] == "pending"]
                if pending:
                    return pending
                left = deadline - _now()
                if left <= 0:
                    return pending
                self.store.cond.wait(left)

    def checkpoint_decide(self, pair, cp_id, body):
        decision = str(body.get("decision", ""))
        if decision not in ("continue", "branch", "stop", "ask_user"):
            return None, (400, "bad_decision")
        branch = body.get("branch_steps") or []
        if decision == "branch":
            if not isinstance(branch, list) or not 1 <= len(branch) <= 10:
                return None, (400, "bad_branch_steps")
            for st in branch:
                if not isinstance(st, dict) or str(st.get("action", "")) not in ROUTINE_STEP_ACTIONS - {"checkpoint"}:
                    return None, (403, "branch_action_not_allowed")
                err = self._danger_check(str(st["action"]), st.get("payload") or {})
                if err:
                    return None, (403, err)
        with self.store.lock:
            cp = self.store.data.get("checkpoints", {}).get(cp_id)
            if not cp or cp["pair_id"] != pair["pair_id"]:
                return None, (404, "checkpoint_not_found")
            cp["status"] = "decided"; cp["decision"] = decision
            cp["branch_steps"] = branch if decision == "branch" else None
            cp["snapshot"] = None  # screen content does not linger
            self.store.save_locked()
            self.store.cond.notify_all()  # 폰 판단 롱폴링 즉시 깨움
            return {"id": cp_id, "status": "decided", "decision": decision}, None

    def checkpoint_get_device(self, pair, cp_id, timeout=0):
        deadline = _now() + max(0.0, timeout)
        with self.store.cond:
            while True:
                cp = self.store.data.get("checkpoints", {}).get(cp_id)
                if not cp or cp["pair_id"] != pair["pair_id"]:
                    return None, (404, "checkpoint_not_found")
                if cp["status"] == "decided":
                    out = {"id": cp_id, "status": cp["status"],
                           "decision": cp["decision"],
                           "branch_steps": cp["branch_steps"]}
                    del self.store.data["checkpoints"][cp_id]
                    self.store.save_locked()
                    return out, None
                left = deadline - _now()
                if left <= 0:
                    return {"id": cp_id, "status": cp["status"],
                            "decision": None, "branch_steps": None}, None
                self.store.cond.wait(left)

    # ---- live device status (관제 상태 카드 실시간화) -------------------
    ONLINE_WINDOW = 90  # 폰 롱폴링 10초+재시도 백오프 최대 30초를 덮는다

    def touch_device(self, pair, apk_version=None):
        """폰이 닿을 때마다 마지막 접속을 기록한다. 디스크 저장은 15초에
        한 번으로 묶어 폴링마다 파일을 쓰지 않는다."""
        now = _now()
        with self.store.lock:
            pair["last_seen_at"] = now
            changed = False
            if apk_version and str(apk_version)[:32] != pair.get("apk_version"):
                pair["apk_version"] = str(apk_version)[:32]
                changed = True
            if changed or now - self._seen_saved_at.get(pair["pair_id"], 0) >= 15:
                self._seen_saved_at[pair["pair_id"]] = now
                self.store.save_locked()

    def device_hello(self, pair, body, header_version=None):
        """광고 패킷: 앱 실행/활성화 터치/접근성 변경 즉시 폰이 스스로
        현재 상태를 알린다. 폴링이 시작되지 않았거나 접근성이 꺼져 있어도
        관제가 새 버전·상태를 바로 볼 수 있게 하는 것이 목적이다.
        받는 값은 상태 표시용으로만 쓰고, 작업 권한은 넓어지지 않는다."""
        body = body if isinstance(body, dict) else {}
        now = _now()
        def clean_bool(key):
            value = body.get(key)
            return value if isinstance(value, bool) else None
        with self.store.lock:
            pair["last_seen_at"] = now
            pair["hello_at"] = now
            version = body.get("apk_version") or header_version
            if version:
                pair["apk_version"] = str(version)[:32]
            try:
                code = int(body.get("version_code") or 0)
            except (TypeError, ValueError):
                code = 0
            if 0 < code < 10_000_000:
                pair["version_code"] = code
            for key in ("accessibility_enabled", "battery_exempt",
                        "desired_on", "service_running"):
                value = clean_bool(key)
                if value is not None:
                    pair[key] = value
            device = str(body.get("device") or "")[:80].strip()
            if device:
                pair["device"] = device
            protocol = str(body.get("protocol_version") or "")[:16].strip()
            if protocol:
                pair["protocol_version"] = protocol
            self._seen_saved_at[pair["pair_id"]] = now
            self.store.save_locked()
            device_state = {
                "online": True,
                "apk_version": pair.get("apk_version"),
                "version_code": pair.get("version_code"),
                "accessibility_enabled": pair.get("accessibility_enabled"),
                "battery_exempt": pair.get("battery_exempt"),
                "desired_on": pair.get("desired_on"),
                "service_running": pair.get("service_running"),
                "last_seen_at": pair.get("last_seen_at"),
                "hello_at": pair.get("hello_at"),
            }
        return {"ok": True, "relay_version": VERSION,
                "space_version": BLUEPRINT_VERSION,
                "protocol_version": PROTOCOL_VERSION,
                "checked_at": now, "device": device_state}

    def _devices_locked(self):
        now = _now()
        devices = []
        for pair in self.store.data["pairs"].values():
            if not pair.get("device_token_hash"):
                continue
            seen = pair.get("last_seen_at")
            devices.append({
                "device": pair.get("device"),
                "claimed_at": pair.get("claimed_at"),
                "last_seen_at": seen,
                "online": bool(seen and now - seen <= self.ONLINE_WINDOW),
                "apk_version": pair.get("apk_version"),
                "version_code": pair.get("version_code"),
                "accessibility_enabled": pair.get("accessibility_enabled"),
                "battery_exempt": pair.get("battery_exempt"),
                "desired_on": pair.get("desired_on"),
                "service_running": pair.get("service_running"),
                "hello_at": pair.get("hello_at"),
            })
        devices.sort(key=lambda d: d["last_seen_at"] or 0, reverse=True)
        return devices

    def _purge_expired_pending_locked(self):
        """만료된 미claim 페어링 기록 정리. 안 지우면 pairs가 계속 불어나
        '연결된 폰 13대'처럼 누적 기록을 연결 수로 오인하게 된다.
        claim 완료 폰은 오프라인이어도 지우지 않는다(돌아올 수 있다)."""
        now = _now()
        dead = [pid for pid, pair in self.store.data["pairs"].items()
                if not pair.get("device_token_hash")
                and now > pair.get("code_expires_at", 0)]
        for pid in dead:
            del self.store.data["pairs"][pid]
        return len(dead)

    def _counts_locked(self):
        """폰 수 정확 집계. 연결됨=online_devices 하나뿐이다."""
        self._purge_expired_pending_locked()
        devices = self._devices_locked()
        online = sum(1 for d in devices if d["online"])
        pending = sum(1 for pair in self.store.data["pairs"].values()
                      if not pair.get("device_token_hash"))
        return {
            "online_devices": online,
            "paired_devices": len(devices),
            "offline_devices": len(devices) - online,
            "pending_pairs": pending,
            "pairs": len(self.store.data["pairs"]),
        }

    def _device_summary_locked(self):
        devices = self._devices_locked()
        latest = devices[0] if devices else {}
        counts = self._counts_locked()
        return {
            "online": counts["online_devices"],
            **counts,
            "apk_version": latest.get("apk_version"),
            "version_code": latest.get("version_code"),
            "accessibility_enabled": latest.get("accessibility_enabled"),
            "desired_on": latest.get("desired_on"),
            "service_running": latest.get("service_running"),
            "last_seen_at": latest.get("last_seen_at"),
            "hello_at": latest.get("hello_at"),
        }

    def status(self):
        """관리자 전용 상세 상태. 공개 health에는 집계만 나간다."""
        with self.store.lock:
            counts = self._counts_locked()
            devices = self._devices_locked()
            tasks = self.store.data["tasks"].values()
            return {"ok": True, "relay_version": VERSION,
                    "space_version": BLUEPRINT_VERSION,
                    "protocol_version": PROTOCOL_VERSION,
                    "checked_at": _now(),
                    **counts,
                    "devices": devices,
                    "online": counts["online_devices"],
                    "queued": sum(1 for t in tasks if t["status"] == "queued"),
                    "autoupdate": dict(self.autoupdate_state)}

    def is_idle(self):
        """자동 업데이트를 적용해도 되는 때: 실행 중/대기 작업과 판단 대기
        체크포인트가 없을 때만."""
        with self.store.lock:
            now = _now()
            for task in self.store.data["tasks"].values():
                if task["status"] in ("queued", "delivered") \
                        and now <= task.get("expires_at", 0):
                    return False
            return not any(cp.get("status") == "pending"
                           for cp in self.store.data.get("checkpoints", {}).values())

    def health(self):
        with self.store.lock:
            counts = self._counts_locked()
            if self._purge_old_results_locked():
                self.store.save_locked()
            tasks = self.store.data["tasks"].values()
            return {"ok": True, "version": VERSION,
                    "relay_version": VERSION,
                    "blueprint_version": BLUEPRINT_VERSION,
                    "space_prompt_version": BLUEPRINT_VERSION,
                    "space_version": BLUEPRINT_VERSION,
                    "protocol_version": PROTOCOL_VERSION,
                    "components": {"relay": VERSION,
                                   "space": BLUEPRINT_VERSION,
                                   "protocol": PROTOCOL_VERSION},
                    "update_manifest_url": UPDATE_MANIFEST_URL,
                    "capabilities": CAPABILITIES,
                    **counts,
                    "online": counts["online_devices"],
                    # 관제가 관리자 토큰 없이도 광고 패킷 결과를 바로 읽는
                    # 공개 요약. 기기명·pair_id·토큰은 넣지 않는다.
                    "device_summary": self._device_summary_locked(),
                    "checked_at": _now(),
                    "autoupdate": dict(self.autoupdate_state),
                    "queued": sum(1 for t in tasks if t["status"] == "queued"),
                    "safeguards": {
                        "pair_new_admin_only": True,
                        "claim_rate_limit": self.claim_max_failures,
                        "result_purge_after_read": True,
                        "result_ttl_seconds": self.result_ttl,
                        "allowed_actions": sorted(ALLOWED_ACTIONS),
                        "routines": True, "checkpoints": True,
                        "rendezvous_pointer": True,
                        "page2_booster": True,
                        "self_autoupdate": True,
                        "live_device_status": True,
                        "speed": {"event_wait": True,
                                  "act_and_observe": True,
                                  "snapshot_modes": ["full", "compact",
                                                     "touchable", "diff",
                                                     "summary"],
                                  "second_cue_tap_best": True,
                                  "search_one_shot": True,
                                  "condition_long_poll": True}}}



def _version_tuple(v):
    try:
        return tuple(int(x) for x in str(v).strip().split("."))
    except ValueError:
        return None


def _proxies_from_etc_environment(path="/etc/environment"):
    """시스템 프록시 설정을 지금 값으로 다시 읽는다.

    Muse VM의 egress 프록시 자격은 교체될 수 있어, 오래 사는 릴레이
    프로세스가 시작 때 받은 환경변수 프록시는 낡아서 실패한다. 값은
    로그·상태에 남기지 않는다.
    """
    proxies = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip().lower()
                if key in ("http_proxy", "https_proxy", "all_proxy"):
                    proxies[key[:-6]] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return proxies


def _fetch_bytes(url, max_bytes, timeout=15):
    req = Request(url, headers={"User-Agent": "nyangson-relay-autoupdate"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
    except URLError:
        # 낡은 프록시 환경변수로 실패했을 수 있다: 시스템 설정을 새로
        # 읽어 다시 시도하고, 그래도 안 되면 프록시 없이 직접 시도한다.
        # 어느 경로든 HTTPS+해시 검증을 거치므로 안전 규칙은 그대로다.
        last_exc = None
        for proxies in (_proxies_from_etc_environment(), {}):
            if proxies is None:
                continue
            try:
                opener = build_opener(ProxyHandler(proxies))
                req = Request(url, headers={
                    "User-Agent": "nyangson-relay-autoupdate"})
                with opener.open(req, timeout=timeout) as resp:
                    data = resp.read(max_bytes + 1)
                break
            except URLError as exc:
                last_exc = exc
        else:
            raise last_exc
    if len(data) > max_bytes:
        raise ValueError("too_large")
    return data


class SelfUpdater:
    """릴레이 자체 업데이트 — Muse가 신경 쓰지 않아도 최신으로 붙는다.

    안전 규칙(하나라도 어긋나면 옛 파일 그대로 두고 다음 주기에 재시도):
    - MANIFEST relay_version이 지금보다 새것일 때만 (다운그레이드·같은
      버전 해시 교체 없음)
    - protocol_version 메이저가 같을 때만 (호환 불가면 자동 적용 금지)
    - relay_url은 MANIFEST와 같은 호스트의 HTTPS(루프백 http만 예외)
    - 내려받은 파일 SHA-256이 MANIFEST relay_sha256과 일치
    - 파일 안 VERSION이 MANIFEST relay_version과 일치, 구문 검사와
      `relay.py --check` 실행 검사를 통과
    - 작업 큐·체크포인트가 비었을 때만 적용 (바쁘면 60초 뒤 재시도)
    - 백업(.bak-<옛버전>)을 남기고 원자 교체 후 프로세스 재시작.
      재시작이 실패하면 백업으로 되돌린다.
    """

    def __init__(self, relay, manifest_url=None, interval=21600,
                 initial_delay=20, target_path=None, fetch=None,
                 restart=None):
        self.relay = relay
        self.manifest_url = manifest_url or UPDATE_MANIFEST_URL
        self.interval = max(60, int(interval))
        self.initial_delay = max(0, int(initial_delay))
        self.target_path = os.path.abspath(target_path or __file__)
        self.fetch = fetch or _fetch_bytes
        self.restart = restart or self._exec_restart
        self._stop = threading.Event()

    def _exec_restart(self):
        os.execv(sys.executable,
                 [sys.executable, self.target_path] + sys.argv[1:])

    def _record(self, result, pending=None):
        self.relay.autoupdate_state.update({
            "enabled": True, "last_check_at": _now(),
            "last_result": result, "pending_version": pending})
        return result

    @staticmethod
    def _url_allowed(url, manifest_url):
        u, m = urlparse(url), urlparse(manifest_url)
        if u.hostname != m.hostname:
            return False
        if u.scheme == "https":
            return True
        return u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1")

    def check_once(self):
        try:
            manifest = json.loads(self.fetch(self.manifest_url, 64 * 1024)
                                  .decode("utf-8"))
        except Exception as exc:  # 네트워크/JSON 실패는 조용히 다음 주기
            reason = str(getattr(exc, "reason", exc))[:80]
            return self._record("check_failed:%s:%s"
                                % (type(exc).__name__, reason))
        new_version = str(manifest.get("relay_version") or "")
        new_t, cur_t = _version_tuple(new_version), _version_tuple(VERSION)
        if not new_t or not cur_t:
            return self._record("bad_manifest_version")
        if new_t <= cur_t:
            return self._record("up_to_date")
        proto = str(manifest.get("protocol_version") or "")
        if not proto or proto.split(".")[0] != PROTOCOL_VERSION.split(".")[0]:
            return self._record("protocol_major_mismatch", new_version)
        relay_url = urljoin(self.manifest_url,
                            str(manifest.get("relay_url") or ""))
        want_hash = str(manifest.get("relay_sha256") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", want_hash) \
                or not self._url_allowed(relay_url, self.manifest_url):
            return self._record("bad_manifest_relay_url_or_hash", new_version)
        if not self.relay.is_idle():
            return self._record("deferred_busy", new_version)
        try:
            data = self.fetch(relay_url, 2 * 1024 * 1024)
        except Exception as exc:
            return self._record("download_failed:" + type(exc).__name__,
                                new_version)
        if hashlib.sha256(data).hexdigest() != want_hash:
            return self._record("hash_mismatch", new_version)
        try:
            source = data.decode("utf-8")
            compile(source, self.target_path, "exec")
        except (UnicodeDecodeError, SyntaxError):
            return self._record("bad_source", new_version)
        m = re.search(r'^VERSION = "([^"]+)"', source, re.M)
        if not m or m.group(1) != new_version:
            return self._record("version_mismatch", new_version)
        tmp = self.target_path + ".update-tmp"
        backup = "%s.bak-%s" % (self.target_path, VERSION)
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            out = subprocess.run([sys.executable, tmp, "--check"],
                                 capture_output=True, text=True, timeout=15)
            checked = json.loads(out.stdout or "{}")
            if out.returncode != 0 or checked.get("relay_version") != new_version:
                return self._record("self_check_failed", new_version)
            with open(self.target_path, "rb") as f:
                old = f.read()
            with open(backup, "wb") as f:
                f.write(old)
            os.replace(tmp, self.target_path)
        except Exception as exc:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return self._record("apply_failed:" + type(exc).__name__,
                                new_version)
        self._record("updated_to_" + new_version)
        try:
            self.restart()  # 성공하면 돌아오지 않는다
        except Exception:
            try:  # 재시작 실패: 백업으로 되돌리고 옛 버전으로 계속
                os.replace(backup, self.target_path)
            except OSError:
                pass
            return self._record("restart_failed_rolled_back", new_version)
        return "updated_to_" + new_version

    def run_forever(self):
        if self._stop.wait(self.initial_delay):
            return
        while not self._stop.is_set():
            result = self.check_once()
            if result == "deferred_busy":
                wait = 60
            elif result.startswith(("check_failed", "download_failed")):
                wait = 600  # 일시 실패는 6시간 기다리지 않고 10분 뒤 재시도
            else:
                wait = self.interval
            if self._stop.wait(wait):
                return

    def start(self):
        self.relay.autoupdate_state["enabled"] = True
        threading.Thread(target=self.run_forever, daemon=True,
                         name="relay-autoupdate").start()


def make_handler(relay: Relay):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _send(self, status, obj=None):
            body = b"" if obj is None else json.dumps(
                obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return None
            raw = self.rfile.read(length) if length else b"{}"
            try:
                parsed = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                return None
            return parsed if isinstance(parsed, dict) else None

        def _token(self):
            auth = self.headers.get("Authorization", "")
            return auth[7:].strip() if auth.lower().startswith("bearer ") else None

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            if path == "/health":
                return self._send(200, relay.health())
            if path == "/status":
                if not relay.admin_ok(self._token(), self.client_address[0]):
                    return self._send(403, {"error": "admin_only"})
                return self._send(200, relay.status())
            if path == "/tasks/next":
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                relay.touch_device(pair, self.headers.get("X-Nyangson-Version"))
                qs = parse_qs(parsed.query)
                try:
                    timeout = float(qs.get("timeout", ["5"])[0])
                except ValueError:
                    timeout = 5.0
                task = relay.task_next(pair, max(0.0, min(timeout, 10.0)))
                return self._send(204) if task is None else self._send(200, task)
            qs = parse_qs(parsed.query)
            try:
                timeout = max(0.0, min(float(qs.get("timeout", ["0"])[0]), 10.0))
            except ValueError:
                timeout = 0.0
            if path == "/checkpoints":
                pair = relay.pair_for_muse(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_muse_token"})
                return self._send(200, {"checkpoints":
                                        relay.checkpoint_list(pair, timeout)})
            if path.startswith("/checkpoints/"):
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                relay.touch_device(pair, self.headers.get("X-Nyangson-Version"))
                cp, err = relay.checkpoint_get_device(
                    pair, path[len("/checkpoints/"):], timeout)
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, cp)
            if path.startswith("/tasks/"):
                pair = relay.pair_for_muse(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_muse_token"})
                task, err = relay.task_get(pair, path[len("/tasks/"):], timeout)
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, task)
            return self._send(404, {"error": "not_found"})

        def do_POST(self):
            path = urlparse(self.path).path.rstrip("/") or "/"
            body = self._body()
            if body is None:
                return self._send(400, {"error": "bad_json_or_too_large"})
            if path == "/pair/new":
                if not relay.admin_ok(self._token(), self.client_address[0]):
                    return self._send(403, {"error": "admin_only"})
                return self._send(201, relay.pair_new(
                    body.get("relay_url"), body.get("rendezvous_url")))
            if path == "/rendezvous/pointer":
                # Admin-only like /pair/new: never expose via public proxy.
                if not relay.admin_ok(self._token(), self.client_address[0]):
                    return self._send(403, {"error": "admin_only"})
                pointer, err = relay.rendezvous_pointer(
                    body.get("relay_url"), body.get("pair_id"))
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, pointer)
            if path == "/pair/claim":
                result, err = relay.pair_claim(
                    body.get("code"), body.get("device"),
                    self.client_address[0],
                    self.headers.get("X-Nyangson-Version"))
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, result)
            if path == "/hello":
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                return self._send(200, relay.device_hello(
                    pair, body, self.headers.get("X-Nyangson-Version")))
            if path == "/checkpoints":
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                relay.touch_device(pair, self.headers.get("X-Nyangson-Version"))
                return self._send(201, relay.checkpoint_create(pair, body))
            if path.startswith("/checkpoints/") and path.endswith("/decision"):
                pair = relay.pair_for_muse(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_muse_token"})
                cp_id = path[len("/checkpoints/"):-len("/decision")]
                cp, err = relay.checkpoint_decide(pair, cp_id, body)
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, cp)
            if path == "/tasks":
                pair = relay.pair_for_muse(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_muse_token"})
                task, err = relay.task_create(pair, body)
                return self._send(err[0], {"error": err[1]}) if err else self._send(201, task)
            if path.startswith("/tasks/") and path.endswith("/result"):
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                relay.touch_device(pair, self.headers.get("X-Nyangson-Version"))
                task_id = path[len("/tasks/"):-len("/result")]
                task, err = relay.task_result(pair, task_id, body)
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, task)
            return self._send(404, {"error": "not_found"})

    return Handler


def main():
    if "--check" in sys.argv[1:]:
        # 자동 업데이트 적용 전 실행 검사: 서버를 띄우지 않고 버전만 보고.
        print(json.dumps({"ok": True, "version": VERSION,
                          "relay_version": VERSION,
                          "space_version": BLUEPRINT_VERSION,
                          "protocol_version": PROTOCOL_VERSION}))
        return
    port = int(os.environ.get("RELAY_PORT", "8787"))
    host = os.environ.get("RELAY_HOST", "127.0.0.1")
    data = os.environ.get("RELAY_DATA", "relay_data.json")
    relay = Relay(data,
                  pair_ttl=int(os.environ.get("RELAY_PAIR_TTL", "600")),
                  task_ttl=int(os.environ.get("RELAY_TASK_TTL", "600")),
                  admin_token=os.environ.get("RELAY_ADMIN_TOKEN"),
                  result_ttl=int(os.environ.get("RELAY_RESULT_TTL", "3600")))
    server = ThreadingHTTPServer((host, port), make_handler(relay))
    if os.environ.get("RELAY_AUTOUPDATE", "1") != "0":
        SelfUpdater(
            relay,
            interval=int(os.environ.get("RELAY_AUTOUPDATE_INTERVAL", "21600")),
            initial_delay=int(os.environ.get(
                "RELAY_AUTOUPDATE_INITIAL_DELAY", "20"))).start()
    print(f"jarvis relay {VERSION} listening on {host}:{port} data={data}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
