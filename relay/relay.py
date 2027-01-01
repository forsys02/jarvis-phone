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
                        file (e.g. a GitHub Pages JSON). Optional override;
                        by default the Firebase rendezvous board below is
                        used. See README "랑데부 포인터".
  RELAY_BOARD           1 (default) = publish encrypted rendezvous
                        pointers to the maker's Firebase board so a quick
                        tunnel address change needs no domain, no signup
                        and no re-pairing. 0 disables the board.
  RELAY_BOARD_URL       board RTDB base URL (default: nyangson-board)
  RELAY_BOARD_API_KEY   Firebase web API key (public identifier)
  RELAY_ALLOW_REMOTE_MUSE
                        1이면 뮤즈·관리자 API의 출발지 바인딩을 끈다
                        (기본 0=켜짐: 직접 로컬 출발지만 허용. 터널·
                        프록시를 거쳐 온 요청은 muse_token·관리자
                        토큰이 맞아도 403 origin_not_bound. 폰 기기
                        API는 터널 경유가 정상이라 바인딩 대상 아님)

API (JSON, Authorization: Bearer <token>):
  GET  /health                     -> 무인증: {ok, version, relay_version,
                                      protocol_version, lite}만. 관리자 토큰
                                      Bearer가 맞을 때만 전체 상세
                                      (capabilities·counts·device_summary·
                                      board·supervisor·autoupdate 등)
  GET  /health?lite=1              -> 무인증: 위 최소 필드(lite=true)만.
                                      관리자 토큰이 맞을 때만 lite 상세
                                      (capabilities 제외)
  GET  /identity?pair_id=&nonce=   -> {ok, pair_id, proof} 릴레이 신원 증명
                                      (폰이 새 주소에 토큰 보내기 전 검증)
  GET  /status                     -> device last-seen/online + autoupdate
                                      state (admin only: loopback or
                                      RELAY_ADMIN_TOKEN, never public)
  GET  /control/ui                 -> 관제 UI 본체 HTML (관리자 토큰 필수,
                                      루프백만으로는 안 열림, 공개 금지).
                                      UI 버전 = 릴레이 버전이라 릴레이
                                      자동 업데이트로 관제도 같이 새것이 된다
  GET  /control/state              -> 관제 상태 카드용 lite 상태
                                      (관리자 토큰 필수)
  POST /control/action {action}    -> 관제 버튼 중계 허용목록만
                                      (state/pair_new/apk_personalized/
                                      pairs_cleanup/autoupdate_check/
                                      rendezvous_publish/media_*).
                                      pair_new·apk_personalized 응답에서
                                      muse_token·pair_id는 제거한다
                                      (include_muse_token을 넣어도 무시).
                                      apk_personalized는 서명 MANIFEST의
                                      공식 APK에 자기 페어링 링크를 서명
                                      블록으로 심어 base64로 돌려준다
                                      (각자 자기 릴레이에서만 발급)
  POST /pair/new {relay_url?, rendezvous_url?}
                                   -> {pair_id, code, muse_token, expires_at,
                                       pairing_link, pairing_text}  (one-tap pairing)
  POST /pair/claim {code, device, device_model?, e2e_claim?}
                                   -> {pair_id, device_token, device,
                                       rendezvous_url}. 모델 바인딩이
                                       있으면 device_model이 맞아야 한다.
                                       e2e_claim=1이면
                                       pairing_link의 일회성 s 비밀로
                                       암호화한 봉투로 응답(README 규격)
  POST /pair/revoke                -> 기기 토큰: 자기 페어링 폐기.
                                      관리자 토큰+{pair_id}: 해당 페어링 폐기
  POST /pair/rotate        (device)-> 새 device_token+rendezvous_secret 발급,
                                      옛 토큰·비밀 즉시 무효
  GET  /pairs              (admin) -> 페어링 목록(pair_id/device/claimed_at/
                                      last_seen/online)
  POST /pairs/cleanup      (admin) -> 만료 미claim+90일 무접속 페어링 정리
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
scroll_find/scroll_find_toggle/
scroll/wait/wait_text/wait_package/back/home/open_app/deep_link/batch + system actions (wifi/bluetooth/dnd/volume/
brightness/flashlight/youtube_play/notify) + routine_create/list/delete/
set_enabled/run (Muse-authored time routines stored on phone, checkpoint
steps pause for Muse decision via /checkpoints); dangerous tap/type targets
(purchase/payment/delete/transfer/password, Korean equivalents) are
rejected at enqueue time and cannot be unlocked by any flag.
"""
import base64
import gzip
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
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, parse_qs, quote, urljoin, urlencode
from urllib.request import (HTTPRedirectHandler, ProxyHandler, Request,
                            build_opener)


class _NoRedirect(HTTPRedirectHandler):
    """3xx를 따라가지 않는다: auth 쿼리/자격이 리다이렉트 대상(다른
    호스트일 수 있음)으로 새는 것을 막고, 3xx는 HTTPError로 표면화한다."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

PC_QUEUE = []
PC_RESULTS = {}
PC_LAST_SEEN = [0]
VERSION = "0.10.96"
BLUEPRINT_VERSION = "0.10.80"  # 관제 공간 안내 버전. 안내가 바뀔 때만 올리고, 그때만 공간 갱신 대상
SPACE_VERSION = BLUEPRINT_VERSION  # 같은 값의 별칭
PROTOCOL_VERSION = "1.0"  # APK-릴레이 규약. 메이저가 다르면 호환 불가
UPDATE_MANIFEST_URL = os.environ.get(
    "RELAY_UPDATE_MANIFEST_URL",
    "https://forsys02.github.io/jarvis-phone/MANIFEST.json")
# 랑데부 비콘: 제작자가 운영하는 Firebase RTDB. 서명+암호화된 주소
# 비콘만 중계하고 작업·결과 데이터는 폰↔릴레이 직접 간다. 페어링마다
# 익명 계정을 만들어 자기 칸(pointers/<uid>)에만 쓴다. 읽기는 공개지만
# 비콘은 AES-GCM 암호문이라 비콘 저장소 운영자도 릴레이 주소를 못 본다.
BOARD_URL = os.environ.get(
    "RELAY_BOARD_URL",
    "https://nyangson-board-default-rtdb.asia-southeast1.firebasedatabase.app"
).rstrip("/")
BOARD_API_KEY = os.environ.get(
    "RELAY_BOARD_API_KEY", "AIzaSyBa1_Ux0tHPembZwezC-I5cnI9JPhVkkgM")
# 미아 찾기 게시판 원칙(2026-12-24): 비콘은 한 번 송출하고 끝내지 않고
# 주기적으로 확실히 광고한다. 읽는 쪽(폰/관제)은 내부 기록보다 게시판
# 광고를 진실 원본으로 삼는다. 광고 루프는 감독자와 따로 돌아 감독자가
# pending에 멈춰도 광고가 계속된다.
BOARD_ADVERTISE_INTERVAL = int(os.environ.get(
    "RELAY_BOARD_ADVERTISE_INTERVAL", "600"))
BOARD_REPUBLISH_AFTER = BOARD_ADVERTISE_INTERVAL
# 프록시 자동 챙김: systemd 등 서비스 환경에는 에이전트 환경의 egress
# 프록시 자격이 없어 비콘/자동업데이트 연결이 URLError로 실패할 수
# 있다(2026-12-24 실측). bootstrap/keepalive가 에이전트 환경 프록시를
# 홈 아래 이 파일(권한 600)에 기록하고, 릴레이는 재시도 때 이 파일을
# /etc/environment보다 먼저 읽는다. 값은 로그·상태에 남기지 않는다.
PROXY_FILE = os.environ.get(
    "RELAY_PROXY_FILE",
    os.path.join(os.path.expanduser("~"), ".config", "nyangson",
                 "proxy.env"))
# 감독자 상태 파일(관제 기록): health가 요약을 실어 Muse가 트러블을
# 사용자 설명 없이 읽고 조치하게 한다(자동 자동 원칙).
STATE_FILE = os.environ.get(
    "RELAY_STATE_FILE",
    os.path.join(os.path.expanduser("~"), ".config", "nyangson",
                 "relay-state.json"))
# 냥손PC 토큰 전달 경로(2026-12-28): PC 토큰은 최초 표시/갱신 때
# PC 로컬 token-once.txt로만 나오고 원문을 다시 꺼내는 API가 없어,
# 소유자가 관제판 토큰 칸에 붙여넣어 등록한다. 릴레이는 PC에
# get_status로 검증한 뒤에만 이 파일(600, VM 로컬)에 저장하고,
# 토큰 원문은 응답·상태·로그·공간 DB에 절대 넣지 않는다. 사용은
# VM 로컬 도우미(~/.config/nyangson/pc.py)만 한다 — 관제 공유
# 권한(Use)으로 PC 도구를 열지 않는다.
PC_TOKEN_FILE = os.environ.get(
    "RELAY_PC_TOKEN_FILE",
    os.path.join(os.path.expanduser("~"), ".config", "nyangson",
                 "pc-token.json"))
# 냥손PC 출발지 바인딩(2026-12-28): 전용 바인딩 입력 메뉴는 없앴다.
# 대신 exe 발급 때 이 VM(소유자 Muse)의 테일넷 주소를 자동 고정한다.
# 주소는 환경변수 또는 이 파일에서 읽고, 모르면 발급을 막는다
# (바인딩 없는 exe를 내보내 출발지를 여는 거짓 성공 금지).
OWNER_TAILNET_IP_FILE = os.environ.get(
    "RELAY_OWNER_TAILNET_IP_FILE",
    os.path.join(os.path.expanduser("~"), ".config", "nyangson",
                 "owner-tailnet-ip"))
# 냥손PC 주소 고정(2026-12-28): 관제판은 토큰만 받는다. PC 테일넷
# 주소는 exe 발행 때 이 파일(600)에 고정해 두고, 토큰 등록은 그
# 주소로만 검증한다. 호출자가 pc_host를 넣어도 무시한다 — 공유
# Use가 토큰을 다른 테일넷 기기로 보내 검증시키는 길 차단.
PC_TAILNET_IP_FILE = os.environ.get(
    "RELAY_PC_TAILNET_IP_FILE",
    os.path.join(os.path.expanduser("~"), ".config", "nyangson",
                 "pc-tailnet-ip"))
# 냥손PC exe 채팅 전달(2026-12-28): 서명 MANIFEST에 비밀번호 없는
# 새 exe(0.4.4+)가 실리기 전에는, GitHub Actions로 빌드해 해시를
# 고정해 둔 로컬 베이스 exe로 개인화한다. 해시가 다르면 발급을
# 막는다(fail-closed). 관제판 버튼이 직접 다운로드를 못 하면
# pc_exe_chat_request로 요청 파일을 남기고, 1분 keepalive가
# 알아채 개인화 파일을 만들어 채팅으로 전달하게 한다.
PC_EXE_LOCAL_BASE_VERSION = "0.4.5"
PC_EXE_LOCAL_BASE_SHA256 = (
    "761cbf88249d0302d9a9ddc1f1088508e9168a115a136c54186f44bac792be96")
PC_EXE_LOCAL_BASE_FILE = os.environ.get(
    "RELAY_PC_EXE_LOCAL_BASE_FILE",
    os.path.join(os.path.expanduser("~"), ".config", "nyangson",
                 "pc-nyangson-0.4.4-base.exe"))
PC_EXE_REQUEST_FILE = os.environ.get(
    "RELAY_PC_EXE_REQUEST_FILE",
    os.path.join(os.path.expanduser("~"), ".config", "nyangson",
                 "pc-exe-request.json"))

# 출발지 바인딩(2026-12-28): 뮤즈·관리자 API는 릴레이가 사는 VM 안의
# 소유자 Muse만 쓴다. 터널(cloudflared 등)·프록시를 거쳐 온 요청도
# client_address는 루프백으로 보이므로 IP만으로는 못 가른다. 직접 로컬
# 호출은 (1) 루프백 출발지 (2) 로컬 Host (3) 프록시 헤더 없음, 셋 다
# 만족한다. 터널 경유는 Host가 공개 도메인이거나 X-Forwarded-*/Cf-*
# 헤더가 붙어 탈락한다 — 공격자가 헤더를 지울 수는 없고(프록시가
# 붙인다), Host를 루프백으로 위조하면 터널 라우팅 자체가 닿지 않는다.
# 토큰이 새도 다른 Muse·외부에서는 못 쓴다. 폰 기기 API는 터널
# 경유가 정상이라 대상이 아니다.
_PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host",
                  "x-forwarded-proto", "forwarded", "cf-connecting-ip",
                  "true-client-ip", "x-real-ip")
_LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")


def local_origin_ok(client_ip, headers):
    """직접 로컬 출발지인가. headers는 매핑(get) 또는 None."""
    if os.environ.get("RELAY_ALLOW_REMOTE_MUSE") == "1":
        return True
    if client_ip not in _LOOPBACK_HOSTS:
        return False
    if headers is None:
        return True
    get = headers.get
    for name in _PROXY_HEADERS:
        if get(name) or get(name.title()):
            return False
    host = (get("Host") or get("host") or "").strip().lower()
    if host:
        hostname = host[1:].split("]")[0] if host.startswith("[") \
            else host.split(":")[0]
        if hostname.rstrip(".") not in _LOOPBACK_HOSTS:
            return False
    return True


# 플레이스홀더(example.com 등) 주소는 실제 주소가 아니다. 배경 작업이
# 예시 주소로 연결을 시도해 허가 요청/피싱 표면을 만들지 않게 거부한다.
_PLACEHOLDER_SUFFIXES = (".example.com", ".example.net", ".example.org",
                         ".example", ".invalid", ".test")


def _is_placeholder_url(url):
    host = (urlparse(url or "").hostname or "").lower().rstrip(".")
    return (host in ("example.com", "example.net", "example.org")
            or host.endswith(_PLACEHOLDER_SUFFIXES))


def _clean_public_url(url):
    url = (url or "").strip().rstrip("/") if isinstance(url, str) else ""
    return None if not url or _is_placeholder_url(url) else url

# ---- MANIFEST 서명 검증 (RSA-3072 PKCS#1 v1.5 + SHA-256, RS256) ------
# 공개키 모듈러스는 공개값이라 상수로 고정한다. 개인키는 제작자만 가진다.
# 서명 대상 payload = MANIFEST top-level에서 서명 계열 필드
# (signature/signature_b64/signed_payload_b64)를 뺀 전체를 sort_keys,
# separators=(",", ":"), ensure_ascii=False로 직렬화한 바이트다.
# signature_alg/signing_key_fingerprint는 payload 안에 포함된다.
# 검증자는 payload 안 값만 신뢰하고, top-level 값이 payload와 다르면
# 거부한다. 서명 필드가 없는 옛 MANIFEST도 거부한다(마이그레이션은
# bootstrap 경로로만).
SIGNING_KEY_FINGERPRINT = \
    "a9ebd49837083529a2bdaddec3c672ee6917ecac5452f73e147e88eae55c4a72"
SIGNING_PUBLIC_EXPONENT = 65537
SIGNING_PUBLIC_MODULUS = int(
    "b509df2a468a0056504bbd86c782276f354551c187040efd019d40f6a4dc61e75eb43b8ce5d22f6618240b298b92458324358f0fde907476599fa591ff31bd0728fde209e4d0f8d196f2236c95454ecca652f736d83bae71ed78ca51e595c4ef3148244a44bd2e6bea3634525ca729a0b03e5e4f59ea0f6ff5731bc8cb0f5279f407005ede09983c92bd48ea44d7543524d56469645718c6941cdac7eddd03247abf205e68143efae537eb8b67eb39bd8f144b6448a21fb47743685fc63ba510a99733b383cb96ae6bf5559ef3fb053ec5de8c90c6cdb01aa8433c22461506d966a6bf523db027c115939ee5632767e5219d2c411a3c50a2e925016e518bf793f22dc7db24d4a8eff5b4e19faa9c71788bc31352581d6fbb45f418373e215564b710fa5481c77bb3852b0099f6c005409be6e4359cc8ccab261c1bf34552b3dd23aa0f66e242be0deda6cad214d5afc98573046225b82eeebb3c570fc77d13146b55f70c0ca8b30f6d9e169d0e4f92e9945ae19c658a425f02d461f57ba237b5", 16)
_SIGNATURE_FIELDS = ("signature", "signature_b64", "signed_payload_b64")
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex(
    "3031300d060960864801650304020105000420")


def manifest_payload_bytes(manifest):
    """서명 대상 바이트: 서명 계열 필드를 뺀 top-level 전체의 정규 JSON."""
    payload = {k: v for k, v in manifest.items()
               if k not in _SIGNATURE_FIELDS}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def verify_manifest_signature(manifest, modulus=None, exponent=None,
                              fingerprint=None):
    """서명이 맞으면 payload dict, 아니면 None. 표준 라이브러리만 쓴다.

    modulus/exponent/fingerprint 인자는 테스트에서 임시 키로 검증할 때만
    바꾼다. 기본값은 고정된 제작자 공개키다."""
    if not isinstance(manifest, dict):
        return None
    modulus = SIGNING_PUBLIC_MODULUS if modulus is None else modulus
    exponent = SIGNING_PUBLIC_EXPONENT if exponent is None else exponent
    fingerprint = (SIGNING_KEY_FINGERPRINT if fingerprint is None
                   else fingerprint)
    if manifest.get("signature_alg") != "RS256":
        return None
    if fingerprint and manifest.get("signing_key_fingerprint") != fingerprint:
        return None
    try:
        payload_bytes = base64.b64decode(
            manifest["signed_payload_b64"], validate=True)
        signature = base64.b64decode(manifest["signature_b64"], validate=True)
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    # payload 바이트가 정규 직렬화와 정확히 같아야 하고, top-level의
    # 비서명 필드가 payload와 하나라도 다르면 거부한다.
    if manifest_payload_bytes(manifest) != payload_bytes:
        return None
    if payload.get("signature_alg") != "RS256":
        return None
    if fingerprint and payload.get("signing_key_fingerprint") != fingerprint:
        return None
    key_len = (modulus.bit_length() + 7) // 8
    if len(signature) != key_len:
        return None
    sig_int = int.from_bytes(signature, "big")
    if sig_int >= modulus:
        return None
    encoded = pow(sig_int, exponent, modulus).to_bytes(key_len, "big")
    digest_info = (_SHA256_DIGEST_INFO_PREFIX
                   + hashlib.sha256(payload_bytes).digest())
    if len(encoded) < len(digest_info) + 11:
        return None
    padding_len = len(encoded) - len(digest_info) - 3
    expected = (b"\x00\x01" + b"\xff" * padding_len + b"\x00"
                + digest_info)
    if not hmac.compare_digest(encoded, expected):
        return None
    return payload


# ---- 개인화 APK (공간 배포 + 페어링 내장) ------------------------------
# 관제 공간에서 "키 심어진 APK 받기"를 누르면 릴레이가 자기 페어링
# 링크를 공식 APK 서명 블록 커스텀 쌍(ID "NYAN")에 심어 돌려준다.
# 폰은 미연결 상태일 때만 내장 링크로 자동 연결 확인을 띄우므로
# 최초 연동의 코드 복사·붙여넣기가 사라진다. 각자 자기 릴레이가
# 자기 키를 심으므로 제작자 키가 공개 패키지에 들어가지 않는다.
# 내장 코드는 1회용·1시간 만료다. 심어진 APK는 공유 금지.
EMBEDDED_PAIRING_ID = 0x4E59414E  # "NYAN"
EMBEDDED_PAIRING_TTL = 3600


def personalize_apk_bytes(apk, pairing_link):
    """서명 블록에 페어링 링크 쌍을 삽입한다. 재서명 불필요(v2/v3 유지)."""
    import struct
    value = pairing_link.encode("utf-8")
    if not value or len(value) > 2048:
        raise ValueError("pairing_link_too_long")
    data = bytearray(apk)
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0:
        raise ValueError("apk_eocd_not_found")
    cd_off = struct.unpack_from("<I", data, eocd + 16)[0]
    if data[cd_off - 16:cd_off] != b"APK Sig Block 42":
        raise ValueError("apk_sig_block_not_found")
    size = struct.unpack_from("<Q", data, cd_off - 24)[0]
    start = cd_off - 8 - size
    if start < 0:
        raise ValueError("apk_sig_block_bad")
    pair = struct.pack("<QI", 4 + len(value), EMBEDDED_PAIRING_ID) + value
    insert_at = cd_off - 24
    new = data[:insert_at] + pair + data[insert_at:]
    new_size = size + len(pair)
    struct.pack_into("<Q", new, start, new_size)
    struct.pack_into("<Q", new, cd_off + len(pair) - 24, new_size)
    struct.pack_into("<I", new, eocd + len(pair) + 16, cd_off + len(pair))
    return bytes(new)


def read_embedded_pairing(apk):
    """개인화 APK에서 내장 페어링 링크를 읽는다(테스트·진단용)."""
    import struct
    data = bytes(apk)
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0:
        return ""
    cd_off = struct.unpack_from("<I", data, eocd + 16)[0]
    if data[cd_off - 16:cd_off] != b"APK Sig Block 42":
        return ""
    size = struct.unpack_from("<Q", data, cd_off - 24)[0]
    p = cd_off - 8 - size + 8
    end = cd_off - 24
    while p + 12 <= end:
        pair_len = struct.unpack_from("<Q", data, p)[0]
        pair_id = struct.unpack_from("<I", data, p + 8)[0]
        if pair_len < 4 or p + 8 + pair_len > end:
            return ""
        if pair_id == EMBEDDED_PAIRING_ID:
            return data[p + 12:p + 8 + pair_len].decode("utf-8", "replace")
        p += 8 + pair_len
    return ""


# ---- 개인화 냥손PC exe (공간 배포 + 출발지 바인딩) -------------------
# 서명 MANIFEST의 공식 exe(sha256 검증)에 네트워크·출발지 바인딩 설정을
# 오버레이로 심어 돌려준다. 최초 설치 비밀번호는 없다. 첫 실행 때 PC가
# 토큰을 만들고, 소유자가 그 토큰을 관제판에 한 번 등록해 동기화한다.
# 오버레이 규격은 pc-nyangson 앱 read_overlay·tools/personalize_exe.py와 동일.
PC_EXE_MAGIC = b"NYPC1\0\0\0"
PC_EXE_TTL = 3600


def _strip_pc_overlay(data):
    import struct
    if len(data) >= 12 and data[-8:] == PC_EXE_MAGIC:
        length = struct.unpack("<I", data[-12:-8])[0]
        if 0 < length <= 8192 and len(data) >= 12 + length:
            return data[:len(data) - 12 - length]
    return data


def normalize_bound_peer_ips(value):
    """소유자 전용 바인딩 출발지 IP 정규화.

    테일넷 주소(IPv4 100.64.0.0/10, IPv6 fd7a:115c:a1e0::/48)만 허용하고
    최대 4개, 중복 제거. 하나라도 형식이 틀리거나 테일넷 밖이면
    ValueError — 바인딩을 조용히 약하게 만들지 않는다.
    """
    import ipaddress
    if value is None:
        return []
    if isinstance(value, str):
        value = [x for x in re.split(r"[\s,]+", value.strip()) if x]
    if not isinstance(value, (list, tuple)):
        raise ValueError("bad_bound_peer_ips")
    out = []
    for item in value:
        try:
            ip = ipaddress.ip_address(str(item).strip())
        except Exception:
            raise ValueError("bad_bound_peer_ips")
        if isinstance(ip, ipaddress.IPv4Address):
            ok = ip in ipaddress.ip_network("100.64.0.0/10")
        else:
            ok = ip in ipaddress.ip_network("fd7a:115c:a1e0::/48")
        if not ok:
            raise ValueError("bound_peer_not_tailnet")
        text = str(ip)
        if text not in out:
            out.append(text)
        if len(out) > 4:
            raise ValueError("too_many_bound_peers")
    return out


def _owner_bound_peer_ips():
    """소유자 Muse VM 테일넷 주소(자동 바인딩용). 모르면 빈 목록."""
    raw = os.environ.get("NYANGSON_OWNER_TAILNET_IP", "").strip()
    if not raw:
        try:
            with open(OWNER_TAILNET_IP_FILE, encoding="utf-8") as f:
                raw = f.read().strip()
        except OSError:
            raw = ""
    if not raw:
        # 토큰 등록 때 PC가 알려준 바인딩 주소가 저장돼 있으면 쓴다
        try:
            raw = ",".join(_pc_config_load().get("bound_peer_ips") or [])
        except Exception:
            raw = ""
    try:
        return normalize_bound_peer_ips(raw) if raw else []
    except ValueError:
        return []


def _remember_owner_bound_peer_ips(ips):
    try:
        bound = normalize_bound_peer_ips(ips)
    except ValueError:
        return
    if not bound:
        return
    try:
        directory = os.path.dirname(OWNER_TAILNET_IP_FILE)
        os.makedirs(directory, exist_ok=True)
        tmp = OWNER_TAILNET_IP_FILE + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (",".join(bound) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, OWNER_TAILNET_IP_FILE)
    except OSError:
        pass


def _pc_fixed_host():
    """발행 때 고정한 PC 테일넷 주소. 모르면 빈 문자열."""
    raw = os.environ.get("NYANGSON_PC_TAILNET_IP", "").strip()
    if not raw:
        try:
            with open(PC_TAILNET_IP_FILE, encoding="utf-8") as f:
                raw = f.read().strip()
        except OSError:
            raw = ""
    if not raw:
        # 옛 등록 기록에 주소가 있으면 그걸 고정값으로 승격한다.
        try:
            raw = str(_pc_config_load().get("pc_host") or "").strip()
        except Exception:
            raw = ""
    return raw if _is_tailnet_ipv4(raw) else ""


def _remember_pc_host(host):
    if not _is_tailnet_ipv4(host):
        return
    try:
        directory = os.path.dirname(PC_TAILNET_IP_FILE)
        os.makedirs(directory, exist_ok=True)
        tmp = PC_TAILNET_IP_FILE + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (host + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, PC_TAILNET_IP_FILE)
    except OSError:
        pass


def _pc_exe_local_base():
    """해시 고정된 로컬 베이스 exe. 없으면 None, 해시 다르면 False."""
    try:
        with open(PC_EXE_LOCAL_BASE_FILE, "rb") as f:
            data = f.read(32 * 1024 * 1024 + 1)
    except OSError:
        return None
    if len(data) > 32 * 1024 * 1024 or not data.startswith(b"MZ"):
        return False
    if hashlib.sha256(data).hexdigest() != PC_EXE_LOCAL_BASE_SHA256:
        return False
    return data


def _pc_exe_request_load():
    try:
        with open(PC_EXE_REQUEST_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _pc_exe_request_save(data):
    directory = os.path.dirname(PC_EXE_REQUEST_FILE)
    os.makedirs(directory, exist_ok=True)
    tmp = PC_EXE_REQUEST_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(data, ensure_ascii=False).encode())
    finally:
        os.close(fd)
    os.replace(tmp, PC_EXE_REQUEST_FILE)


def pc_exe_chat_request():
    """관제판 버튼 → 척척이 채팅 전달 요청을 파일로 남긴다.

    1분 keepalive가 pending 요청을 알아채 개인화 exe를 만들어
    채팅방 파일로 전달한다. 10분 안의 pending은 중복 만들지 않는다.
    """
    now = int(_now())
    cur = _pc_exe_request_load()
    if cur.get("status") == "pending" and \
            now - int(cur.get("requested_at") or 0) < 600:
        return {"ok": True, "status": "pending",
                "request_id": cur.get("request_id"),
                "requested_at": cur.get("requested_at"),
                "message": "이미 요청돼 있어요. 척척이가 채팅방으로 "
                           "파일을 보낼게요."}
    import uuid
    data = {"request_id": uuid.uuid4().hex[:16],
            "status": "pending", "requested_at": now}
    try:
        _pc_exe_request_save(data)
    except OSError as exc:
        return {"ok": False,
                "error": "pc_exe_request_write_failed:"
                + type(exc).__name__}
    return {"ok": True, "status": "pending",
            "request_id": data["request_id"],
            "requested_at": now,
            "message": "척척이에게 요청했어요. 채팅방으로 exe 파일을 "
                       "보낼게요(보통 1분 안)."}


def pc_exe_chat_status():
    cur = _pc_exe_request_load()
    if not cur:
        return {"ok": True, "status": "none"}
    return {"ok": True,
            "status": cur.get("status") or "none",
            "request_id": cur.get("request_id"),
            "requested_at": cur.get("requested_at"),
            "filename": cur.get("filename"),
            "expires_at": cur.get("expires_at"),
            "error": cur.get("error")}


def personalize_pc_exe_bytes(data, network_mode="tailscale",
                             ttl_seconds=PC_EXE_TTL, now=None,
                             bound_peer_ips=None, bound_label="",
                             pc_host=""):
    import struct
    if network_mode not in ("tailscale", "lan"):
        raise ValueError("bad_network_mode")
    bound = normalize_bound_peer_ips(bound_peer_ips)
    if bound and network_mode == "lan":
        # LAN 출발지 신원은 믿을 수 없어 바인딩과 양립 불가
        raise ValueError("bound_requires_tailscale")
    issued = int(now if now is not None else _now())
    payload = {
        "v": 1,
        "network_mode": network_mode,
        "allow_lan": network_mode == "lan" and not bound,
        "owner_only": bool(bound),
        "bound_peer_ips": bound,
        "bound_label": str(bound_label or "")[:64],
        # 발행 때 고정한 PC 주소. 관제판은 토큰만 받고, 릴레이는
        # 이 주소로만 토큰을 검증한다.
        "pc_host": pc_host if _is_tailnet_ipv4(pc_host) else "",
        "issued_at": issued, "expires_at": issued + int(ttl_seconds),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return (_strip_pc_overlay(bytes(data)) + raw
            + struct.pack("<I", len(raw)) + PC_EXE_MAGIC), payload


def read_pc_overlay(data):
    """개인화 exe 오버레이 payload를 읽는다(테스트·진단용)."""
    import struct
    data = bytes(data)
    if len(data) < 12 or data[-8:] != PC_EXE_MAGIC:
        return None
    length = struct.unpack("<I", data[-12:-8])[0]
    if not (0 < length <= 8192) or len(data) < 12 + length:
        return None
    try:
        return json.loads(data[len(data) - 12 - length:len(data) - 12])
    except Exception:
        return None


# ---- ChaCha20-Poly1305 (RFC 8439, 순수 Python) -------------------------
def _rotl32(value, shift):
    return ((value << shift) | (value >> (32 - shift))) & 0xFFFFFFFF


def _quarter_round(state, a, b, c, d):
    state[a] = (state[a] + state[b]) & 0xFFFFFFFF
    state[d] = _rotl32(state[d] ^ state[a], 16)
    state[c] = (state[c] + state[d]) & 0xFFFFFFFF
    state[b] = _rotl32(state[b] ^ state[c], 12)
    state[a] = (state[a] + state[b]) & 0xFFFFFFFF
    state[d] = _rotl32(state[d] ^ state[a], 8)
    state[c] = (state[c] + state[d]) & 0xFFFFFFFF
    state[b] = _rotl32(state[b] ^ state[c], 7)


def _chacha20_block(key, counter, nonce):
    constants = b"expand 32-byte k"
    state = [int.from_bytes(constants[i:i + 4], "little")
             for i in range(0, 16, 4)]
    state += [int.from_bytes(key[i:i + 4], "little")
              for i in range(0, 32, 4)]
    state.append(counter & 0xFFFFFFFF)
    state += [int.from_bytes(nonce[i:i + 4], "little")
              for i in range(0, 12, 4)]
    working = list(state)
    for _ in range(10):
        _quarter_round(working, 0, 4, 8, 12)
        _quarter_round(working, 1, 5, 9, 13)
        _quarter_round(working, 2, 6, 10, 14)
        _quarter_round(working, 3, 7, 11, 15)
        _quarter_round(working, 0, 5, 10, 15)
        _quarter_round(working, 1, 6, 11, 12)
        _quarter_round(working, 2, 7, 8, 13)
        _quarter_round(working, 3, 4, 9, 14)
    return b"".join(((working[i] + state[i]) & 0xFFFFFFFF).to_bytes(4, "little")
                    for i in range(16))


def _chacha20_xor(key, nonce, data, counter=1):
    out = bytearray()
    for offset in range(0, len(data), 64):
        keystream = _chacha20_block(key, counter, nonce)
        chunk = data[offset:offset + 64]
        out.extend(b ^ k for b, k in zip(chunk, keystream))
        counter += 1
    return bytes(out)


def _poly1305_mac(message, key):
    r = int.from_bytes(key[:16], "little") & 0x0ffffffc0ffffffc0ffffffc0fffffff
    s = int.from_bytes(key[16:], "little")
    prime = (1 << 130) - 5
    acc = 0
    for offset in range(0, len(message), 16):
        chunk = message[offset:offset + 16]
        acc += int.from_bytes(chunk, "little") + (1 << (8 * len(chunk)))
        acc = (r * acc) % prime
    return ((acc + s) % (1 << 128)).to_bytes(16, "little")


def _pad16(data):
    return b"" if len(data) % 16 == 0 else b"\x00" * (16 - len(data) % 16)


def chacha20_poly1305_encrypt(key, nonce, plaintext, aad=b""):
    """RFC 8439 AEAD. 반환: ciphertext + 16바이트 태그."""
    if len(key) != 32 or len(nonce) != 12:
        raise ValueError("bad_key_or_nonce")
    one_time_key = _chacha20_block(key, 0, nonce)[:32]
    ciphertext = _chacha20_xor(key, nonce, plaintext, counter=1)
    mac_data = (aad + _pad16(aad) + ciphertext + _pad16(ciphertext)
                + len(aad).to_bytes(8, "little")
                + len(ciphertext).to_bytes(8, "little"))
    return ciphertext + _poly1305_mac(mac_data, one_time_key)


def chacha20_poly1305_decrypt(key, nonce, ciphertext_and_tag, aad=b""):
    if len(key) != 32 or len(nonce) != 12 or len(ciphertext_and_tag) < 16:
        raise ValueError("bad_ciphertext")
    ciphertext, tag = ciphertext_and_tag[:-16], ciphertext_and_tag[-16:]
    one_time_key = _chacha20_block(key, 0, nonce)[:32]
    mac_data = (aad + _pad16(aad) + ciphertext + _pad16(ciphertext)
                + len(aad).to_bytes(8, "little")
                + len(ciphertext).to_bytes(8, "little"))
    if not hmac.compare_digest(_poly1305_mac(mac_data, one_time_key), tag):
        raise ValueError("e2e_decrypt_failed")
    return _chacha20_xor(key, nonce, ciphertext, counter=1)


# ---- E2E 봉투 (터널 구간 평문 방지) -------------------------------------
# 키 = SHA256(secret_bytes + b"nyangson-e2e-v1").
#  - task/result/hello: secret_bytes = rendezvous_secret hex 디코드.
#  - claim: secret_bytes = SHA256(pairing_secret utf8) 원본 바이트
#    (릴레이는 pairing_secret 해시만 저장하므로 해시 바이트가 키 재료다.
#     폰은 pairing_link의 s 값에서 같은 해시를 계산한다).
# 봉투 = {"e2e": 1, "nonce": b64(12바이트), "ct": b64(암호문+태그16)}.
# 평문 = JSON(ensure_ascii=False, separators=(",", ":")) utf8.
# AAD = (pair_id + "|" + direction) utf8. direction은
# task/result/hello/claim 중 하나(rotate 응답은 hello 방향을 쓴다).
# claim 봉투만 pair_id 필드를
# 함께 실어 폰이 AAD를 만들 수 있게 한다(pair_id는 비밀이 아니다).
def e2e_key(secret_bytes):
    return hashlib.sha256(secret_bytes + b"nyangson-e2e-v1").digest()


def e2e_encrypt_envelope(pair_id, secret_bytes, obj, direction,
                         include_pair_id=False):
    nonce = secrets.token_bytes(12)
    plaintext = json.dumps(obj, ensure_ascii=False,
                           separators=(",", ":")).encode("utf-8")
    aad = ("%s|%s" % (pair_id, direction)).encode("utf-8")
    ct = chacha20_poly1305_encrypt(e2e_key(secret_bytes), nonce,
                                   plaintext, aad)
    envelope = {"e2e": 1,
                "nonce": base64.b64encode(nonce).decode("ascii"),
                "ct": base64.b64encode(ct).decode("ascii")}
    if include_pair_id:
        envelope["pair_id"] = pair_id
    return envelope


def e2e_decrypt_envelope(pair_id, secret_bytes, envelope, direction):
    """봉투 복호화. 실패하면 ValueError(평문 폴백 금지)."""
    if not isinstance(envelope, dict) or envelope.get("e2e") != 1:
        raise ValueError("e2e_envelope_required")
    try:
        nonce = base64.b64decode(envelope["nonce"], validate=True)
        ct = base64.b64decode(envelope["ct"], validate=True)
    except Exception:
        raise ValueError("e2e_decrypt_failed")
    if len(nonce) != 12:
        raise ValueError("e2e_decrypt_failed")
    aad = ("%s|%s" % (pair_id, direction)).encode("utf-8")
    plaintext = chacha20_poly1305_decrypt(e2e_key(secret_bytes), nonce,
                                          ct, aad)
    try:
        obj = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("e2e_decrypt_failed")
    if not isinstance(obj, dict):
        raise ValueError("e2e_decrypt_failed")
    return obj


# ---- snapshot 결과 마스킹 (저장 전) --------------------------------------
_RRN_RE = re.compile(r"(?<!\d)(\d{6})-[1-4]\d{6}(?!\d)")
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")


def _mask_card_match(match):
    digits = re.sub(r"\D", "", match.group(0))
    if not 13 <= len(digits) <= 19:
        return match.group(0)
    return "*" * (len(digits) - 4) + digits[-4:]


def mask_sensitive(value):
    """카드번호(13~19자리 연속 숫자, 공백/하이픈 구분 포함)와 주민번호
    패턴(6자리-7자리)을 재귀적으로 마스킹한다. 마지막 4자리만 남긴다."""
    if isinstance(value, str):
        value = _RRN_RE.sub(r"\1-*******", value)
        return _CARD_RE.sub(_mask_card_match, value)
    if isinstance(value, dict):
        # 캡쳐/음성 base64는 숫자열 마스킹이 깨뜨리므로 그대로 둔다.
        return {k: (v if k in ("image_base64", "audio_base64")
                    else mask_sensitive(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [mask_sensitive(v) for v in value]
    return value


# ---- AES-256-GCM (stdlib에 없어 최소 구현; 암호화 전용 경로) ----------
def _gf_mul(a, b):
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _aes_sbox():
    box = []
    for x in range(256):
        inv = 0
        if x:
            # x^254 = 역원 (GF(2^8))
            result, base, exp = 1, x, 254
            while exp:
                if exp & 1:
                    result = _gf_mul(result, base)
                base = _gf_mul(base, base)
                exp >>= 1
            inv = result
        s = inv
        for shift in (1, 2, 3, 4):
            s ^= ((inv << shift) | (inv >> (8 - shift))) & 0xFF
        box.append((s ^ 0x63) & 0xFF)
    return box


_SBOX = _aes_sbox()
_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40]


def _aes256_round_keys(key):
    words = [list(key[i:i + 4]) for i in range(0, 32, 4)]
    for i in range(8, 60):
        temp = list(words[i - 1])
        if i % 8 == 0:
            temp = [_SBOX[temp[1]] ^ _RCON[i // 8 - 1],
                    _SBOX[temp[2]], _SBOX[temp[3]], _SBOX[temp[0]]]
        elif i % 8 == 4:
            temp = [_SBOX[b] for b in temp]
        words.append([words[i - 8][j] ^ temp[j] for j in range(4)])
    return words  # 60 words = 15 round keys x 4


def _aes256_encrypt_block(round_words, block):
    state = [[block[r + 4 * c] for c in range(4)] for r in range(4)]

    def add_round(rnd):
        for c in range(4):
            for r in range(4):
                state[r][c] ^= round_words[rnd * 4 + c][r]

    add_round(0)
    for rnd in range(1, 15):
        for r in range(4):
            for c in range(4):
                state[r][c] = _SBOX[state[r][c]]
        for r in range(4):  # ShiftRows
            state[r] = state[r][r:] + state[r][:r]
        if rnd < 14:  # MixColumns (마지막 라운드 제외)
            for c in range(4):
                a = [state[r][c] for r in range(4)]
                state[0][c] = _gf_mul(a[0], 2) ^ _gf_mul(a[1], 3) ^ a[2] ^ a[3]
                state[1][c] = a[0] ^ _gf_mul(a[1], 2) ^ _gf_mul(a[2], 3) ^ a[3]
                state[2][c] = a[0] ^ a[1] ^ _gf_mul(a[2], 2) ^ _gf_mul(a[3], 3)
                state[3][c] = _gf_mul(a[0], 3) ^ a[1] ^ a[2] ^ _gf_mul(a[3], 2)
        add_round(rnd)
    return bytes(state[r][c] for c in range(4) for r in range(4))


def _ghash(h_int, aad, ciphertext):
    def gf128_mul(x, y):
        z, v = 0, y
        for i in range(128):
            if (x >> (127 - i)) & 1:
                z ^= v
            if v & 1:
                v = (v >> 1) ^ 0xE1000000000000000000000000000000
            else:
                v >>= 1
        return z

    def blocks(data):
        for i in range(0, len(data), 16):
            chunk = data[i:i + 16]
            yield int.from_bytes(chunk.ljust(16, b"\0"), "big")

    acc = 0
    for block in blocks(aad):
        acc = gf128_mul(acc ^ block, h_int)
    for block in blocks(ciphertext):
        acc = gf128_mul(acc ^ block, h_int)
    lengths = (len(aad) * 8) << 64 | (len(ciphertext) * 8)
    return gf128_mul(acc ^ lengths, h_int)


def aes_gcm_encrypt(key, nonce, plaintext, aad):
    """AES-256-GCM 암호화. 반환: ciphertext+tag(16). nonce 12바이트."""
    words = _aes256_round_keys(key)
    h_int = int.from_bytes(_aes256_encrypt_block(words, b"\0" * 16), "big")
    j0 = nonce + b"\0\0\0\x01"
    ciphertext = bytearray()
    counter = 2
    for i in range(0, len(plaintext), 16):
        ctr_block = nonce + counter.to_bytes(4, "big")
        keystream = _aes256_encrypt_block(words, ctr_block)
        chunk = plaintext[i:i + 16]
        ciphertext.extend(b ^ k for b, k in zip(chunk, keystream))
        counter += 1
    s = _ghash(h_int, aad, bytes(ciphertext))
    tag_mask = int.from_bytes(_aes256_encrypt_block(words, j0), "big")
    tag = (s ^ tag_mask).to_bytes(16, "big")
    return bytes(ciphertext) + tag


class BoardClient:
    """Firebase 랑데부 비콘 REST 클라이언트 (익명 계정, 자기 칸만 쓰기).

    토큰 값은 반환·로그에 남기지 않는다. refresh token만 별도 비밀
    파일(권한 600, relay_data와 분리)에 저장되고 id token은 메모리
    캐시만 한다. HTTP 리다이렉트는 따라가지 않는다(auth 쿼리 유출 방지).
    """

    def __init__(self, base_url=None, api_key=None, timeout=5, http=None):
        self.base_url = (base_url or BOARD_URL).rstrip("/")
        self.api_key = api_key or BOARD_API_KEY
        self.timeout = timeout
        self._http = http or self._default_http
        self._id_cache = {}  # uid -> (id_token, expires_at)

    def pointer_url(self, uid):
        return "%s/pointers/%s.json" % (self.base_url, quote(uid, safe=""))

    def _default_http(self, method, url, body=None, headers=None, form=None):
        data = None
        hdrs = {"User-Agent": "nyangson-relay-board"}
        if form is not None:
            data = urlencode(form).encode("utf-8")
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json; charset=utf-8"
        if headers:
            hdrs.update(headers)
        req = Request(url, data=data, headers=hdrs, method=method)
        try:
            opener = build_opener(_NoRedirect())
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(64 * 1024)
                return resp.status, json.loads(raw.decode("utf-8") or "null")
        except HTTPError as exc:
            raw = exc.read(64 * 1024)
            try:
                return exc.code, json.loads(raw.decode("utf-8") or "null")
            except ValueError:
                return exc.code, None
        except Exception as exc:
            # 서비스 환경에 프록시가 없거나 낡았을 수 있다: 프록시 파일
            # →시스템 설정 재읽기→직접 순으로 재시도. _proxy_candidates는
            # 아래에 정의되지만 호출 시점엔 있다.
            last = exc
            for proxies in _proxy_candidates():
                try:
                    opener = build_opener(ProxyHandler(proxies),
                                          _NoRedirect())
                    req = Request(url, data=data, headers=hdrs, method=method)
                    with opener.open(req, timeout=self.timeout) as resp:
                        raw = resp.read(64 * 1024)
                        return resp.status, json.loads(
                            raw.decode("utf-8") or "null")
                except HTTPError as retry_exc:
                    raw = retry_exc.read(64 * 1024)
                    try:
                        return retry_exc.code, json.loads(
                            raw.decode("utf-8") or "null")
                    except ValueError:
                        return retry_exc.code, None
                except Exception as retry_exc:
                    last = retry_exc
            raise last

    def create_account(self):
        """익명 계정 1개. 반환 {uid, refresh_token} (id token은 캐시만)."""
        url = ("https://identitytoolkit.googleapis.com/v1/accounts:signUp?key="
               + quote(self.api_key, safe=""))
        status, body = self._http("POST", url,
                                  {"returnSecureToken": True})
        if status != 200 or not isinstance(body, dict) \
                or not body.get("localId") or not body.get("refreshToken"):
            raise RuntimeError("board_signup_http_%s" % status)
        uid = str(body["localId"])
        self._cache_id(uid, body)
        return {"uid": uid, "refresh_token": str(body["refreshToken"])}

    def _cache_id(self, uid, body):
        token = body.get("idToken") or body.get("id_token")
        if token:
            try:
                ttl = int(body.get("expiresIn") or body.get("expires_in")
                          or 3600)
            except (TypeError, ValueError):
                ttl = 3600
            self._id_cache[uid] = (str(token), _now() + max(60, ttl - 60))

    def _id_token(self, uid, refresh_token):
        cached = self._id_cache.get(uid)
        if cached and cached[1] > _now():
            return cached[0]
        url = ("https://securetoken.googleapis.com/v1/token?key="
               + quote(self.api_key, safe=""))
        status, body = self._http("POST", url, form={
            "grant_type": "refresh_token", "refresh_token": refresh_token})
        if status != 200 or not isinstance(body, dict) \
                or not (body.get("id_token") or body.get("idToken")):
            raise RuntimeError("board_refresh_http_%s" % status)
        self._cache_id(uid, body)
        return self._id_cache[uid][0]

    def publish(self, uid, refresh_token, value):
        """자기 칸에 문자열 비콘 송출. 규칙상 4096자 이하 문자열만."""
        if len(value) > 4096:
            raise RuntimeError("board_pointer_too_large")
        token = self._id_token(uid, refresh_token)
        # RTDB REST는 Bearer 헤더가 아니라 auth 쿼리로 인증한다(실측 401).
        status, _ = self._http(
            "PUT", self.pointer_url(uid) + "?auth=" + quote(token, safe=""),
            value)
        if status != 200:
            raise RuntimeError("board_publish_http_%s" % status)
        return True

    def read(self, uid):
        """자기 칸 광고 공개 읽기(읽기는 공개 규칙). 문자열 또는 None."""
        status, body = self._http("GET", self.pointer_url(uid))
        if status != 200 or not isinstance(body, str):
            return None
        return body


OBSERVE_MODES = ("none", "diff", "compact", "touchable", "full", "summary")
MEDIA_ACTIONS = ("media_play_pause", "media_play", "media_pause",
                 "media_next", "media_previous", "media_stop",
                 "media_fast_forward", "media_rewind",
                 "media_volume_up", "media_volume_down",
                 "media_volume_mute", "media_shuffle_all")
ALLOWED_ACTIONS = {"snapshot", "tap", "type", "search", "tap_best", "pick_and_tap",
                   "menu_tap", "menu_type", "menu_seq",
                   "scroll_find_tap", "scroll_find", "scroll_find_toggle",
                   "scroll", "wait",
                   "wait_text", "wait_package", "back", "home", "open_app",
                   "deep_link", "batch", "exception_resolve", "file_list", "file_read", "file_write",
                   "file_mkdir", "file_rename", "file_delete", "file_stat",
                   "wifi_on", "wifi_off", "bluetooth_on", "bluetooth_off",
                   "dnd_on", "dnd_off", "volume_set", "brightness_set",
                   "flashlight_on", "flashlight_off", "youtube_play", "notify",
                   *MEDIA_ACTIONS,
                   "screen_timeout_set", "auto_rotate_on", "auto_rotate_off",
                   "brightness_auto_on", "brightness_auto_off",
                   "airplane_on", "airplane_off", "location_on", "location_off",
                   "mobile_data_on", "mobile_data_off", "hotspot_on",
                   "hotspot_off", "settings_open", "settings_status", "screen_off", "wol_wake", "http_post",
                   # 눈귀손: 캡쳐(눈)·소리 재생/듣기/정지(귀·입)
                   "screenshot", "audio_play", "audio_listen", "audio_stop", "camera_capture",
                   "label_cache_get", "label_cache_put",
                   "routine_create", "routine_list", "routine_delete",
                   "routine_set_enabled", "routine_run", "program_run",
                   # page2 고급 부스터 (필요한 사람만, 앱 허용 게이트)
                   "booster_status", "booster_open", "adb_pair", "adb_connect",
                   "adb_shell", "adb_batch", "adb_one_cue", "adb_grant_self", "adb_fixed_5555",
                   "wireless_debug_on",
                   "wireless_debug_off", "tailscale_on", "tailscale_off"}
# ALLOWED_ACTIONS는 릴레이가 아는 액션 카탈로그이지 통과 게이트가 아니다.
# 폰(APK)에 새 액션이 먼저 들어가도 릴레이 업데이트를 기다리지 않게,
# 모르는 일반 액션은 폰으로 그대로 넘기고 최종 검증은 APK가 한다
# (APK stepFor에 없는 액션은 폰이 거부). 단, 전용 검증이 필요한
# 예약 네임스페이스(file_/adb_/routine_/booster_)의 모르는 액션과
# 셸·코드실행·결제류 이름은 릴레이가 계속 막는다. 예약 실행(루틴
# 저장)은 종전대로 아는 액션만 받는다.
KNOWN_ACTIONS = ALLOWED_ACTIONS
RESERVED_ACTION_PREFIXES = ("file_", "adb_", "routine_", "booster_")
BLOCKED_ACTION_TOKENS = {"shell", "exec", "eval", "code", "command",
                         "terminal", "purchase", "payment", "checkout",
                         "transfer", "password", "passwd", "secret",
                         "credential", "delete", "wipe", "format"}


def forwardable_action(action):
    """릴레이가 모르는 새 폰 액션을 그대로 넘겨도 되는 이름인가."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", action or ""):
        return False
    if action.startswith(RESERVED_ACTION_PREFIXES):
        return False
    return not (set(action.split("_")) & BLOCKED_ACTION_TOKENS)
# 관제 Muse가 GET /health 한 번으로 실제 제공 기능을 확인하는 카탈로그.
# 설명은 구현과 같은 파일에 둬서 기능 추가 시 함께 갱신한다.
CAPABILITIES = {
    "catalog_version": BLUEPRINT_VERSION,  # 카탈로그=관제 안내. 바뀌면 space 버전을 올린다
    "script_catalog": {"catalog_url": "https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/catalog.json", "page_url": "https://github.com/forsys02/jarvis-phone/tree/main/scripts",
                       "rule": "스크립트/스킬은 파일로 주고받지 않고 GitHub 링크로 받아 쓴다. 작업 전 카탈로그를 체크하고 있는 스크립트는 raw 링크+sha256 검증 후 사용, 새 스크립트는 개인정보 없이 카탈로그에 등록"},
    "keepalive_cron": {"id": "nyangson-keepalive", "runtime": "Muse 런타임 예약 작업(OS crontab 아님, tunnel_supervisor.py install-cron으로 대신 불가)", "interval": "1m", "body": "냥손 keepalive: python3 ~/.config/nyangson/keepalive.py 한 줄만 실행한다. 종료 코드 0이면 조용히 끝내고, 1이면 reason 한 줄만 보고한다. 매분 다운로드·해시 검증·관리자 토큰 조회 금지. keepalive.py가 없으면 고정 출처에서 keepalive.py·bootstrap_relay.py를 ~/.config/nyangson/에 내려받아 서명 MANIFEST keepalive_sha256·bootstrap_sha256 일치 시에만 두고 다시 실행한다.", "gate": "설치·업데이트·공간 갱신 완료 게이트: 크론 목록에서 id·1분·enabled와 가벼운 본문(keepalive.py 한 줄)을 값으로 확인하기 전 완료 선언 금지. 없거나 꺼져 있거나 본문이 무거우면 즉시 설치/교체한다."},
    "how_to_use": "작업 전 관리자 토큰 Bearer로 GET /health의 capabilities와 script_catalog(GitHub 스크립트/스킬 카탈로그)를 먼저 체크한다. 이미 있는 스크립트는 파일로 받지 말고 카탈로그 raw 링크로 내려받아 sha256 검증 후 쓰고, 여기 없는 새 폰 액션도 릴레이 업데이트 없이 그대로 제출할 수 있다(릴레이는 모르는 일반 액션을 폰으로 넘기고 APK가 최종 검증한다). 단 file_/adb_/routine_/booster_ 예약 네임스페이스의 새 액션과 루틴 저장 단계는 릴레이가 아는 액션만 받는다. 한 작업은 batch 한큐로 완결하고 결과는 GET /tasks/{id}?timeout=10 롱폴링으로 받는다.",
    "screen": {
        "snapshot": {"payload": {"mode": "menu|diff|compact|touchable|summary|full (기본 full, 관제 기본은 diff/compact)"},
                     "returns": "화면 구조·라벨·클릭 영역·generation·screen_hash·captured_at, 비밀번호 마스킹, 최대 200노드 우선순위 절단",
                     "note": "접근성 구조 분석. 이미지 캡쳐는 screenshot 액션(눈귀손)"},
        "tap": {"payload": {"label": "정확한 라벨 우선", "exact": True, "x/y": "좌표는 최후수단",
                            "user_approved_allow": "옛 호환 표시(필수 아님). 시스템 권한 창 허용은 묻지 말고 자동이다: 사용자에게 허용 눌러/아니야 선택권을 제시하지 마라. 작업 중 권한 창이 뜨면 APK가 앱 사용 중일 때만 허용(표기 변형 포함)을 우선 누르고, 그 옵션이 없을 때만 허용을 누른다. 이번만 허용은 팝업이 다시 뜨므로 절대 누르지 마라(릴레이+APK 거부). 직접 탭을 보낼 때도 같은 우선순위를 쓰고 허용 라벨 정확 일치만, 좌표 탭 금지. 권한 창이 아닌 화면에서는 APK가 거부하고 실행은 감사 로그에 남는다. 구매·결제·삭제·송금·비밀번호 등 다른 가드는 그대로다"}},

        "type": {"payload": {"value": "최대 2000자", "target/label/hint": "입력칸 지정", "clear": "true면 교체"},
                 "note": "키보드 앱과 무관하게 ACTION_SET_TEXT 직접 입력, 비밀번호/위험 라벨 칸 차단"},
        "search": {"payload": {"value": "검색어", "target/label/hint": "검색칸 지정"},
                   "speed": "잔제 교체 입력(재클릭 없음)+IME 엔터/검색 제출 한큐"},
        "tap_best": {"payload": {"query": "후보 핵심어"},
                     "speed": "폰 안에서 후보 점수(토큰·가격·평점·카드 면적, 편집칸/헤더/위험 제외) 매겨 바로 탭"},
        "scroll_find_tap": {"payload": {"query": "찾을 단어", "max_scrolls": "0~120, 기본 60", "direction": "down|up|left|right", "both_ways": "기본 true: 한쪽 끝(화면 서명 불변) 도달 후 반대 방향도 탐색", "memory": "기본 true: 앱+질의별 위치(방향·스크롤 횟수) 기억으로 다음엔 빠르게 감기"},
                            "speed": "찾을 단어를 한 번 지정하면 스크롤 탐색+후보 선택+탭을 폰 안에서 완결. 뇌가 스크롤-체크를 반복하지 않는다. 연습할수록 위치 기억으로 빨라진다"},
        "scroll_find": {"payload": {"query": "찾을 단어", "max_scrolls": "0~120, 기본 60", "direction": "down|up|left|right", "both_ways": "기본 true", "memory": "기본 true"},
                        "returns": "found_text·bounds·centered·scrolls·elapsed_ms·memory_used",
                        "speed": "탭 없이 항목을 화면 가운데로 세워만 둔다. 토글 행처럼 행 탭 결과가 앱마다 다를 때, 사람이 바로 켤 수 있게"},
        "scroll_find_toggle": {"payload": {"query": "행 라벨", "state": "on|off (생략=반전)", "max_scrolls": "0~120, 기본 60", "direction": "down|up|left|right", "both_ways": "기본 true", "memory": "기본 true"},
                               "returns": "state_before·state_after·changed·verified·scrolls·elapsed_ms",
                               "speed": "행의 스위치 자체를 겨냥해 원하는 상태로 맞추고 검증한다. 이미 원하는 상태면 누르지 않는다"},
        "scroll": {"payload": {"direction": "down|up|left|right"}},
        "wait": {"payload": {"ms": "고정 대기, 가능하면 expect/wait_text로 대체"}},
        "wait_text": {"payload": {"text": "기다릴 문구"}, "speed": "접근성 이벤트 generation으로 즉시 깨어남"},
        "wait_package": {"payload": {"package": "기다릴 앱 패키지"}, "speed": "이벤트 기반"},
        "back": {}, "home": {},
        "open_app": {"payload": {"package": "앱 패키지명"}},
        "deep_link": {"payload": {"uri": "URI 허용 목록(https/http/market/geo/지도/유튜브 등)만, 자기 스킴·tel/sms/file/content/intent 차단"}},
        "batch": {"payload": {"steps": "최대 50단계, 중첩 금지, snapshot 최대 2", "observe": "diff 기본|compact|touchable|full|summary|none"},
                  "speed": "act+observe 한큐, 단계마다 expect_text/expect_absent_text/expect_package 신호·if_package 창 조건, 실패 지점 관찰 동봉·전체 재실행 금지, 단계별 elapsed_ms"},
        "exception_resolve": {"payload": {"max_rounds": "1~3, 기본 3(겹친 팝업/권한 창 차례 처리)"},
                  "returns": "resolved·kind(permission|ad_popup|popup|none)·actions[]",
                  "note": "예외 루틴: 예상 화면이 안 나올 때 뇌(checkpoint) 호출 전에 폰 안에서 자동 분기한다. 시스템 권한 창이면 자동 허용, 광고/공지 팝업이면 x일간 열지 않기·오늘 하루 보지 않기 체크박스를 먼저 체크하고 닫기/나중에/건너뛰기로 닫는다. 둘 다 아니면 아무것도 누르지 않고 kind=none이라 checkpoint로 넘긴다. batch/program 단계 실패 시 APK가 자동으로 먼저 시도하고 원래 단계를 한 번 재시도하며, 그래도 안 되면 예외 처리 내역을 붙여 checkpoint로 간다. 구매·결제·삭제·동의 라벨은 절대 누르지 않고, 설치 모드·민감 앱·냥손 자기 화면은 건드리지 않는다"},
    },
    "senses": {
        "note": "눈귀손: 카메라(camera_capture, 실제 눈)+캡쳐+구조/터치(손)+소리 재생·듣기(귀·입). screenshot/audio_listen/camera_capture는 민감 액션이라 폰 확인(확인 토글 ON 기본)을 거치고, 루틴·명령집합(program) 예약 실행에서는 제외된다. 결과의 image_base64/audio_base64는 result_ttl 뒤 삭제되니 바로 가져간다",
        "screenshot": {"payload": {"max_width": "320~1440, 기본 720", "quality": "JPEG 40~90, 기본 70"},
                       "returns": "image_base64(JPEG)·width·height·bytes·pkg·generation·captured_at. Android 11+ 접근성 캡쳐, 민감 앱·설치 모드 차단, batch 최대 1",
                       "speed": "구조(snapshot diff/compact) 먼저, 아이콘·이미지·캔버스처럼 구조로 안 보일 때만 캡쳐"},
        "audio_play": {"payload": {"audio_base64": "Muse 음성 파일(mp3 등, 디코드 최대 3MB) 또는 text 중 하나", "format": "mp3|m4a|wav|ogg|aac|flac, 기본 mp3", "text": "기기 TTS로 읽을 문장(최대 1000자)", "language": "기본 ko-KR", "rate/pitch": "0.5~2.0", "wait": "true면 재생 끝까지 기다림"},
                       "returns": "source(audio_base64|tts)·duration_ms·playing·finished·verified. 삼성뮤직 등 외부 앱을 거치지 않고 냥손이 직접 재생"},
        "audio_listen": {"payload": {"duration_ms": "1000~30000, 기본 5000", "sample_rate": "8000|16000|44100|48000, 기본 16000"},
                         "returns": "audio_base64(WAV PCM16 mono)·duration_ms·rms·peak·captured_at. RECORD_AUDIO 권한 필요(없으면 권한 요청 화면을 열고 실패), 상시 녹음 없음, batch 최대 1"},
        "audio_stop": "audio_play 재생(음성 파일/TTS) 정지",
        "camera_capture": {"payload": {"facing": "back|front, 기본 back", "max_width": "320~1920, 기본 1280", "quality": "JPEG 40~90, 기본 80"},
                         "returns": "image_base64(JPEG)·width·height·bytes·facing·captured_at. CAMERA 권한 필요(없으면 권한 요청 화면을 열고 실패), 상시 촬영·동영상 없음, 한 장만, 설치 모드 차단, batch 최대 1"},
    },
    "system": {
        "wifi_on/wifi_off": "패널+접근성 토글 후 실제 상태 검증",
        "bluetooth_on/bluetooth_off": "패널+접근성 토글 후 실제 상태 검증",
        "dnd_on/dnd_off": "방해금지", "volume_set": {"percent": "0~100"},
        "brightness_set": {"percent": "0~100"},
        "flashlight_on/flashlight_off": "손전등",
        "youtube_play": {"payload": {"query": "검색어(최대 200자)|url|video_id"}, "note": "검색 결과 카드 뜨는 즉시 탭, 광고/로그인 판단은 checkpoint"},
        "notify": {"payload": {"text": "알림 문구"}},
        "media_play_pause/media_play/media_pause/media_next/media_previous/media_stop/media_fast_forward/media_rewind": "각종 미디어 버튼 시뮬레이션(KEYCODE_MEDIA_* DOWN/UP을 활성 미디어 세션으로 dispatch). payload 없음. 결과에 dispatched·verified·music_active_before/after. 활성 세션이 없으면 아무 일도 없을 수 있다. 관제 빠른 실행 버튼은 전부 JSON batch 원큐(action=batch, payload.steps=[media_*], observe=none)로 보내고, 키 dispatch가 안 먹으면 폰이 실제 재생앱을 전경으로 열어 화면 버튼을 탭하는 폴백까지 한 큐에서 완결해 실행 결과까지 기다려 표시한다(셔플만 되고 나머지 안 먹던 문제 수정)",
        "media_volume_up/media_volume_down/media_volume_mute": "미디어 볼륨 한 단계 올리기/내리기/음소거 토글(STREAM_MUSIC 직접 조절). payload 없음. 결과에 volume_before/after/max/percent",
        "media_shuffle_all": "폰에 실제 있는 재생앱으로 모든 음악 셔플 재생 한 번에: 삼성뮤직 고정 우선(곡 탭 셔플 재생), 없으면 제트오디오(서랍 음악->옵션 더보기->모두 셔플), 그 외 HiBy/AIMP/MIUI 셔플 라벨, 최후에만 냥손 직접 재생. 냥손 음악 읽기 권한이 없어도 재생앱 경로로 되며 permission_needed로 죽지 않는다. payload 없음. 결과에 player·player_package·verified(직접 재생이면 track_count·title). 관제 빠른 실행 음악셔플 버튼도 같은 batch 원큐",
        "settings_status": {"returns": "screen_on/wifi/bluetooth/airplane/location/mobile_data/auto_rotate/screen_timeout/brightness 현재 값+write_settings_granted"},
        "screen_off": {"payload": {}, "returns": "screen_on=false·verified·method=accessibility_lock, 이미 꺼져 있으면 already=true",
                       "note": "접근성 전역 잠금(GLOBAL_ACTION_LOCK_SCREEN, Android 9+)으로 화면을 끄고 isInteractive=false까지 검증한다. payload 없음. 잠금 해제/PIN은 사람 몫이라 screen_on은 없다. batch/program에서는 마지막 단계에 둔다(뒤 단계는 꺼진 화면에서 실패). 루틴 예약 실행 허용(취침 루틴). 설치 모드에서는 차단"},
        "screen_timeout_set": {"payload": {"seconds": "15~1800"}, "method": "직접 API(WRITE_SETTINGS 허용 필요, 없으면 허용 화면 열고 멈춤)"},
        "auto_rotate_on/off": "직접 API(WRITE_SETTINGS 필요)",
        "brightness_auto_on/off": "직접 API(WRITE_SETTINGS 필요)",
        "airplane_on/off": "WRITE_SECURE_SETTINGS(page2 부스터 부여)면 직접, 아니면 비행기 모드 설정 화면+접근성 탭+상태 검증",
        "location_on/off": "WRITE_SECURE_SETTINGS면 직접, 아니면 위치 설정 화면+탭+검증",
        "mobile_data_on/off": "WRITE_SECURE_SETTINGS면 직접 시도, 아니면 데이터 설정 화면+탭+검증(기기별 화면 차이로 실패할 수 있음)",
        "hotspot_on/off": "직접 API 없음. 테더링 설정 화면+탭 동선만, 상태 검증 API가 없어 verified=false로 보고",
        "settings_open": {"payload": {"screen": "wifi|bluetooth|display|sound|location|airplane|data|hotspot|battery|apps|accessibility|date|language|nfc"},
                          "note": "보안/잠금/개발자 옵션 화면은 허용 목록에서 제외(가드)"},
        "wifi_on/off_note": "Android 10+ 앱 직접 토글 불가: 시스템 패널+접근성 탭+실제 상태 검증. 블루투스도 설정 화면+탭+검증",
    },
    "files": {
        "file_list": {"payload": {"path": "허용 폴더 안 상대 경로(선택, 비우면 최상위)"},
                      "returns": "이름·경로·크기·수정시각만. 민감명/비허용 확장자는 목록에서도 숨김(hidden_count)"},
        "file_read": {"payload": {"path": "허용 폴더 안 상대 경로(필수)", "offset": "이어 읽기 바이트 위치", "max_bytes": "기본 65536, 최대 131072"},
                      "returns": "text(UTF-8 우선, 깨지면 EUC-KR)·size·bytes_read·truncated·next_offset"},
        "file_write": {"payload": {"path": "상대 경로(필수)", "text": "쓸 텍스트(최대 128KB)", "overwrite": "기존 파일 덮어쓰기 명시 플래그", "append": "true면 기존 내용 뒤에 이어쓰기(백업 없음)"},
                       "returns": "bytes_written·created·backup(덮어쓰기 전 <이름>.bak 백업 경로). 플래그 없이 기존 파일이면 file_exists_needs_overwrite_flag로 거부"},
        "file_stat": {"payload": {"path": "상대 경로", "sha256": "true면 SHA-256 해시 포함"},
                      "returns": "exists·is_dir·size·modified_at·sha256(선택). 내용 없이 확인만"},
        "file_mkdir": {"payload": {"path": "만들 폴더 상대 경로"}},
        "file_rename": {"payload": {"path": "상대 경로", "new_name": "같은 폴더 안 새 이름만, 덮어쓰기 없음"}},
        "file_delete": {"payload": {"path": "상대 경로(파일만)"},
                        "returns": "trashed_to·permanent=false. 영구 삭제 없음: 허용 폴더 안 .nyangson-trash로 옮기는 휴지통 방식이라 되돌릴 수 있다. 폴더 삭제는 받지 않는다"},
        "note": "사용자가 냥손 앱에서 직접 고른 폴더 하나(SAF) 안에서만 탐색·읽기·쓰기. 자동 권한 부여 없음. 허용 폴더 밖/절대 경로/.. 탈출 차단, 텍스트·코드 확장자만(txt/md/py/js/json 등), 민감 파일명(password/secret/token/.env/인증서 등) 거부, 바이너리 거부, 쓰기에도 같은 가드. 폴더 미허용이면 file_folder_not_granted, 읽기만 허용된 옛 허용이면 file_folder_write_not_granted로 멈추니 사용자에게 앱에서 폴더 허용을 (다시) 눌러달라고 한다",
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
    "program": {
        "format": "nyangson-program/1 (JSON) 또는 같은 의미의 XML <program><step action=.../></program>",
        "program_run": {"payload": {"program": "JSON 객체 또는 XML 문자열", "format": "json|xml (선택, 자동 판별)"},
                        "note": "안전 액션 목록만 해석한다(루틴 단계 액션과 동일: batch/routine_*/file_*/adb_*/booster/settings_open/연결 토글 제외). py·셸·임의 코드 실행 없음. 단계 기본 on_error=checkpoint: 실패하면 먼저 예외 루틴(권한 창 자동 허용/광고팝업 x일간 열지 않기 체크+닫기)으로 폰 안에서 처리하고 원래 단계를 한 번 재시도하며, 그래도 안 되면 폰이 snapshot+실패 단계·사유·예외 처리 내역을 /checkpoints에 올려 Muse 판단을 기다리고 continue=다음 단계, branch=대체 단계 실행 후 다음 단계, stop/ask_user/무응답=중단+보고. 단계별 on_error=stop|continue|checkpoint로 바꿀 수 있다"},
        "routine_create_program": "routine.steps 대신 routine.program(JSON/XML)을 주면 릴레이가 컴파일해 steps로 저장한다(루틴 상한 20단계)",
        "xml": "DOCTYPE/ENTITY 금지, 64KB·50단계 상한. step 속성 중 action/on_error 외는 payload가 되고 true/false/정수는 형 변환된다. Tasker XML 원본은 직접 실행하지 않고 Muse가 이 명령집합으로 변환한다",
    },
    "speed_rules_for_muse": [
        "눈감고 귀열고: 정상 경로는 덤프 없이 예측 실행, 단계마다 다음 분기에 나올 글자를 expect_texts(any=하나라도|all=전부)로 적어두고 접근성 이벤트로 감지 즉시 진행. 제한 시간 안에 안 나오면 그때만 예외 루틴->checkpoint(snapshot/diff+뇌 호출). program_run 기본 observe=none이라 정상 경로에서는 화면 전체를 보내지 않는다",
        "단계마다 snapshot 왕복 금지: batch 최대 50단계 한큐 + expect 신호로 완결, observe는 필요할 때만 명시",
        "폼 입력: snapshot 1회로 칸 전부를 파악해 type 전부 한 배치로 채우고 칸마다 클릭·입력·관찰 반복 금지. IME 전환은 폼당 1회, 검증 dump는 다 채운 뒤 1회만(실측 PC 등록폼 2.7초, 회원가입 10칸 4.7초)",
        "검색은 search, 후보 선택은 tap_best/scroll_find_tap으로 폰 안에서 끝내기. 긴 목록은 찾을 단어를 scroll_find(가운데 세우기)/scroll_find_toggle(스위치 겨냥, state=on/off)/scroll_find_tap에 한 번 지정하면 폰이 끝까지 스크롤해 찾는다(기본 60·상한 120, 양방향, 끝 감지, 위치 기억으로 연습할수록 빨라짐). 뇌가 스크롤-체크를 반복하지 않는다",
        "고정 sleep 대신 wait_text/wait_package/expect_* 이벤트 대기(wait에 expect가 있으면 고정 대기는 건너뜀)",
        "snapshot은 diff/compact/touchable 먼저, full은 필요할 때만",
        "결과·체크포인트는 ?timeout=10 롱폴링, 짧은 폴링 금지",
        "실패하면 실패 지점 관찰로 그 단계부터 이어가기, 전체 재실행 금지",
        "단계별 elapsed_ms로 느린 구간을 숫자로 확인",
        "연습→스크립트: 새 앱/새 작업은 처음 세 번 안전한 취소 지점까지 연습(실제 결제·삭제·발행 금지)해 순서·검증 신호를 익히고 헤맨 지점을 스크립트/분기문으로 굳힌다. 예상 밖이면 멈춰 사용자에게 넘기고, 구간 시간 기록·병목 개선으로 할수록 빨라진다",
        "자동 자동 원칙: 아무것도 모르는 사람이 설치해도 트러블슈팅 없이 쓰게 전부 자동. 트러블(터널 죽음·주소 회전·비콘 실패·릴레이 재시작)은 감독자 내장 스레드가 자동 복구하고, 자동 복구가 안 되면 상태 파일 relay-state.json과 health.supervisor.trouble에 사유(reason/failures/since)가 남으니 Muse가 사용자 설명 없이 읽고 조치·보고한다",
    ],
    "guards": {
        "danger_blocked": "구매·결제·삭제·송금·이체·비밀번호·인증번호 라벨 탭/입력은 릴레이+APK 양쪽 차단, 해제 스위치 없음",
        "window_guard": "target_package 불일치 시 즉시 중단(if_package 단계는 건너뜀)",
        "task_permit": "대상 앱·허용 액션·만료(기본 10분)·멱등 키, 만료 작업 실행 안 함",
        "install_mode": "사용자가 앱에서 직접 켠 10분만 허용 패키지 전이 창가드 완화, 요약·마스킹 snapshot 최대 30회, 입력/좌표탭 금지, 위험가드 고정",
        "keyword_limit": "아이콘/이미지 버튼·다른 표현은 키워드 가드가 놓칠 수 있음. 승인 카드에 대상 앱·라벨 표시",
    },
    "security": {
        "origin_binding": "뮤즈 API(작업 생성·조회, 체크포인트 목록·결정)와 관리자 API(페어링 발급·상태·관제·상세 health)는 출발지 바인딩: 직접 로컬 출발지(루프백+로컬 Host+프록시 헤더 없음)만 허용하고 터널·프록시 경유는 토큰이 맞아도 403 origin_not_bound. muse_token·관리자 토큰이 새도 다른 Muse·외부에서는 못 쓴다. 폰 기기 API는 터널 경유가 정상이라 대상 아님. 끄려면 RELAY_ALLOW_REMOTE_MUSE=1(권장 안 함)",
        "health_minimal": "무인증 GET /health와 /health?lite=1은 {ok,version,relay_version,protocol_version,lite}만 반환한다. 상세(device_summary/board/supervisor/capabilities/public_url/counts/autoupdate/safeguards)는 관리자 토큰 Bearer가 맞을 때만. 관리자 토큰을 터널 너머 공개 주소로 보내지 않는다(로컬 주소+토큰 파일로 조회)",
        "pair_revoke_rotate": "POST /pair/revoke(기기 토큰=자기 페어링, 관리자 토큰+pair_id=해당 페어링)는 페어링·비밀·대기 작업·체크포인트를 삭제한다. POST /pair/rotate(기기 토큰)는 새 device_token과 rendezvous_secret을 발급하고 옛것을 즉시 무효화한다. GET /pairs·POST /pairs/cleanup은 관리자 전용(미claim 만료+90일 무접속 정리)",
        "e2e_envelope": "ChaCha20-Poly1305(RFC 8439) 봉투 {e2e:1,nonce:b64(12B),ct:b64(암호문+태그16)}. 키=SHA256(secret_bytes+b'nyangson-e2e-v1'), secret_bytes=rendezvous_secret hex 디코드(claim은 SHA256(pairing_secret utf8) 원본). AAD=(pair_id+'|'+direction) utf8, direction=task/result/hello/claim(rotate 응답은 hello). 폰이 X-Nyangson-E2E: 1로 폴링하면 작업 응답이 봉투, 결과/hello는 봉투로 보내고 응답도 봉투, claim은 e2e_claim=1이면 pairing_link의 s 비밀로 응답 암호화(봉투에 pair_id 동봉). 복호화 실패는 400, 평문 폴백 없음. 헤더 없는 옛 폰은 기존 평문 경로",
        "manifest_signature": "MANIFEST는 RSA-3072 PKCS#1 v1.5+SHA-256(RS256) 서명(signed_payload_b64/signature_b64/signature_alg/signing_key_fingerprint). 릴레이 자동업데이트와 bootstrap은 서명 검증 실패/누락 시 교체 거부하고 payload 안 값만 신뢰한다",
        "retention": "결과는 첫 조회에서 지우지 않고(관제+Muse 이중 조회) result_ttl(기본 3600초) 뒤 삭제. 완료 작업 기록 7일, 체크포인트 pending 24시간/decided 1시간 뒤 삭제, 만료 미claim 페어링 자동 삭제. snapshot 결과는 저장 전 카드번호·주민번호 패턴 마스킹",
    },
    "connection": {
        "pairing": "공간 배포+내장 페어링: 관제 공간에서 키 심어진 APK 받기(apk_personalized)를 누르면 릴레이가 서명 MANIFEST 공식 APK(sha256 검증)에 자기 페어링 링크를 서명 블록 NYAN 쌍으로 심어 준다. 설치 후 앱을 열면 미연결일 때만 자동 연결 확인(동의 1탭)이 떠 코드 복사·붙여넣기가 없다. 내장 코드는 1회용·1시간 만료, 심어진 APK 공유 금지, 이미 페어링된 폰은 내장값 무시. 기존 pairing_link 한 번 탭/복사로 자동 연결, URL·코드 따로 입력 없음. 코드는 expires_at/expires_in 기준 10분·1회용: 관제판은 발급 즉시 유효기간 10분·남은 m:ss·만료 시각을 1초마다 갱신해 보여주고, 활성화(claim)되지 않은 채 만료되면 링크·코드·연결/복사 버튼·QR을 화면과 공간 상태에서 아예 제거해(공간 0, 복사·탭 불가) 다시 발급받게 한다. 새로고침·재방문 때도 만료 코드는 복원 금지. 활성화 완료된 페어링은 만료 표시 대상이 아니고 연결 상태 유지",
        "rendezvous": "기본 운용은 퀵터널+랑데부 비콘: VM 리셋·터널 주소 변경 시 폰이 제작자 운영 랑데부 비콘 공개 저장소(Firebase RTDB nyangson-board)에서 자기 칸의 서명+AES-GCM 암호화 비콘을 읽어 검증 후 재페어링·탭 없이 주소만 교체한다. 비콘 저장소는 비콘만 중계하고 작업·결과 데이터는 폰↔릴레이 직접 가며, 비콘은 암호문이라 비콘 저장소 운영자도 릴레이 주소를 못 본다. 페어링마다 익명 계정으로 자기 칸에만 쓰고 가입·도메인은 필요 없다. health.board와 status devices[].rendezvous_url/board_published_at로 송출 상태를 확인하고, 미아 찾기 게시판 원칙: 감독자와 분리된 광고 루프가 10분마다 비콘을 확실히 재송출하고 게시판을 다시 읽어 확인하며, 감독자가 pending에 멈춰도 상태 파일의 새 주소가 닿으면 그 주소를 광고한다. 읽는 쪽(폰/관제)은 내부 기록보다 게시판 광고를 진실 원본으로 삼고, 관제는 기록 주소 실패 시 광고에서 서명 검증 후 새 주소를 찾아 조회한다. 주소가 바뀌면 POST /rendezvous/pointer(관리자)로 즉시 재송출, POST /rendezvous/publish(관리자)는 전체 재송출(keepalive용)다",
        "control_ui": "얇은 껍데기 방식: 관제 UI 본체는 릴레이 내장(GET /control/ui, UI 버전=릴레이 버전)이고 Space는 껍데기만 남긴다. iframe 금지(Space 웹뷰에서 blob iframe 본문이 빈 화면이 되는 실측): 껍데기는 소스 번들(docs/control-shell-reference.tsx+docs/control-shell-backend-reference.ts, MANIFEST control_shell_sha256/control_backend_sha256 해시 검증 후 그대로 복사, 백엔드 손구현·상태 미러·캐시 금지) 절차 그대로 백엔드가 토큰 없이 로컬 관제 포트(127.0.0.1:8788, 터널 미연결)에서 라이브로 UI를 받아 정적 카드를 같은 문서에 직접 넣고, window.__nyangsonControlBridge로 POST /control/action(state/pair_new/pairs_cleanup/autoupdate_check/rendezvous_publish/media_*/media_status 허용목록, pair_new 응답 muse_token 제거)을 중계하며, 스크립트는 blob URL script로 실행하고 준비 신호(__nyangsonControlReady)가 없으면 확인 실패 카드로 닫는다. 상태는 GET /control/state. 본 포트(터널)에서는 관리자 토큰 필수, 로컬 관제 포트에서는 토큰 없음. 관제 포트를 터널에 연결 금지. 릴레이 자동 업데이트 한 번이면 관제 UI도 같이 새것이 되므로 UI만 바뀌면 공간을 다시 만들지 않는다. 껍데기는 space_version이 바뀔 때만 갱신하고, 릴레이가 죽으면 껍데기는 확인 실패로만 끝내지 않고 'keepalive 크론(nyangson-keepalive, 1분) 설치했나요?'라고 묻고, 백엔드가 크론 정의 사본으로 확인한 설치 상태와 Muse에게 그대로 보낼 설치 복사 문구·복사 버튼(문구 자체도 바로 복사 가능하게 표시)을 함께 띄운다. 릴레이가 살아 있어도 크론이 없거나 꺼져 있으면 같은 설치 안내를 펼치고, 정상이면 keepalive 크론 ✓ 칩만 표시한다",
        "update_check": "구성요소별 대조: 앱 표시 버전 vs MANIFEST apk_version, health relay_version vs MANIFEST relay_version, 껍데기 안내 버전 vs MANIFEST space_version. 관제 UI 버전은 릴레이 버전과 같아 따로 대조하지 않는다. 숫자 동일 여부는 보지 않는다. 관제는 열 때와 보이는 동안 30초마다 /control/state+MANIFEST를 다시 읽어 저장 기록이 아니라 지금 값을 보여주고, 조회 실패 시 기록 시각을 붙여 흐리게 표시한다",
        "autoupdate": "릴레이가 스스로 업데이트한다(Muse 신경 불필요): 부팅 20초 뒤와 30분마다 MANIFEST 확인, relay_version이 더 새것이고 프로토콜 메이저가 같을 때만, relay_sha256 검증+구문/--check 통과+작업 큐·체크포인트가 비었을 때만 백업 후 원자 교체하고 재시작한다. 실패하면 옛 파일 그대로. RELAY_AUTOUPDATE=0으로 끌 수 있다. 자동 업데이트가 없는 옛 릴레이(0.10.3 이하)는 bootstrap_relay.py 한 줄 실행으로 끌어올린다(curl -fsSL https://forsys02.github.io/jarvis-phone/bootstrap_relay.py -o /tmp/bootstrap_relay.py && python3 /tmp/bootstrap_relay.py). 설치·업데이트 완료는 health relay_version이 MANIFEST와 일치하고 랑데부 비콘이 현재 공개 주소로 송출됐을 때(health.board)만 선언한다",
        "hello": "냥손은 업데이트 후 실행·앱 열기·활성화 버튼 터치·접근성 켜짐/꺼짐·릴레이 서비스 시작 때 POST /hello 광고 패킷을 스스로 보낸다(apk_version/version_code/accessibility_enabled/desired_on/service_running). 폴링 헤더만 기다리지 않는다. 공개 프록시 허용목록에는 POST /hello(기기 토큰)와 GET /identity(신원 증명, 토큰 없음)를 health/pair claim/tasks와 함께 열고, pair/new·status는 열지 않는다. 폰은 토큰 전송 전 identity HMAC proof를 확인해 주소 재활용 가짜 릴레이에 토큰을 주지 않는다. 랑데부 비콘 v3는 페어링별 비밀(relay_data와 별도 0600 비밀 파일)로 서명·암호화한다",
        "status": "GET /status(관리자 전용: 관리자 토큰 필수, ~/.config/nyangson/admin-token) = 폰별 마지막 접속·온라인·APK 보고 버전·접근성·hello 시각·자동 업데이트 상태. 폰 수는 정확히 나눈다: online_devices=최근 90초 안에 닿았거나 전달된 작업을 실행 중인 폰(긴 작업 중 폴링이 멈춰도 오프라인 아님, device_summary.busy=true면 작업 중 표시), paired_devices=페어링 완료 누적, offline_devices=페어링됐지만 지금 안 닿는 폰, pending_pairs=아직 claim 안 된 유효 코드, pairs=옛 호환용 전체 기록 수(연결 수로 표시 금지). 만료된 미claim 코드는 집계 때 정리한다. 무인증 health는 {ok,version,relay_version,protocol_version,lite}만 나가고 device_summary·counts·public_url·board·supervisor·capabilities는 관리자 토큰 Bearer가 맞을 때만 나간다. 관제는 로컬 주소+관리자 토큰 파일로 상세 health를 읽고 '연결된 폰'은 online_devices만 쓴다. pending_pairs와 last_pair_created_at/last_pair_claimed_at도 관리자 health/status에만 나간다",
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
        "adb_batch": {"payload": {"commands": ["화이트리스트 명령 1~50개"]},
                      "note": "원큐 배치: 폰 안에서 한 번에 실행, 단계별 elapsed_ms+총 소요 반환. ADB=빠른 실행, 접근성=구조 판단"},
        "adb_shell": {"payload": {"command": "화이트리스트만: id, getprop, settings get, adb_wifi_enabled/접근성 복구 put, 자기 pm grant, input tap/swipe/keyevent 숫자, dumpsys accessibility, uiautomator dump+cat(고정 경로), cmd package list packages"},
                      "note": "셸 메타문자·임의 명령 거부, 출력 8000자 절단"},
        "adb_grant_self": {"note": "WRITE_SECURE_SETTINGS 자기 부여. 샤오미는 USB 디버깅(보안 설정) 추가 토글 필요할 수 있음"},
        "adb_fixed_5555": {"payload": {"on": True},
                      "note": "5555 고정 모드 토글. 켜면 즉시+부팅 복구 뒤 tcpip:5555 재적용. 고정 포트 상시 노출이라 앱 체크박스 기본 OFF, 부스터 허용 게이트"},
        "wireless_debug_on/wireless_debug_off": "권한 부여 후 직접 토글, 없으면 개발자 옵션 화면 열고 사람 게이트. 재부팅 후 자동 재켜기+재접속(30초~5분 재시도)",
        "tailscale_on/tailscale_off": "공개 자동화 인텐트(AutomationActivity→IPNReceiver 폴백) 후 VPN 활성 실제 검증. 최초 로그인/VPN 동의는 사람 직접. auth key는 일회용으로 발급해 복사 가능한 한 줄로 주고 사용자가 직접 붙여넣는 것을 기본으로 한다(릴레이 payload에 키를 싣지 않음)",
        "human_gates": ["개발자 옵션 PIN", "이 네트워크에서 무선 디버깅 허용", "페어링 코드 직접 입력(알림 답장/앱 입력칸)", "Tailscale 설치 확인", "VPN 연결 요청 OK", "로그인 SSO/auth key", "기기 승인(켜진 tailnet)"],
        "undo": "wireless_debug_off, tailscale_off, 앱 page2 되돌리기 버튼, 부스터 허용 끄기",
        "warnings": ["개발자 옵션을 켜면 일부 은행·결제 앱이 막을 수 있음", "Wi-Fi 없으면 무선디버깅 시작 불가", "Android 11~12는 허용 네트워크를 재부팅 후 잊을 수 있음", "VPN은 1개만이라 다른 VPN·광고차단과 충돌 가능", "\"VPN 없이 연결 차단\"은 기본 끔 유지"],
    },
    "not_supported": ["임의 셸 명령(화이트리스트 외)", "상시 녹음·백그라운드 청취·상시 촬영·동영상", "구매·결제·삭제·송금·비밀번호/인증번호 자동 입력",
                      "자동 전화 걸기·통화 중 음성 재생", "음성 인식(STT)은 릴레이 밖 Muse가 audio_listen WAV를 받아 처리", "외부 주소 adbd 연결", "iOS",
                      "파일 영구 삭제, 허용 폴더 밖 파일 읽기·쓰기"],
}

ROUTINE_STEP_ACTIONS = (ALLOWED_ACTIONS - {"batch", "routine_create", "routine_list",
                        "routine_delete", "routine_set_enabled", "routine_run",
                        # page2 페어링/셸/화면 이동은 예약 실행하지 않는다.
                        "adb_pair", "adb_shell", "adb_batch", "adb_one_cue", "adb_grant_self", "adb_fixed_5555",
                        "booster_open",
                        # 파일 액션은 예약 실행하지 않는다(반복 유출/변경 방지).
                        "file_list", "file_read", "file_write", "file_mkdir",
                        "file_rename", "file_delete", "file_stat",
                        "airplane_on", "airplane_off", "mobile_data_on",
                        "mobile_data_off", "hotspot_on", "hotspot_off",
                        "location_on", "location_off", "settings_open",
                        # 눈귀손 캡쳐/듣기/카메라는 예약·프로그램 실행 금지(반복 수집 방지).
                        "screenshot", "audio_listen", "camera_capture"}) | {"checkpoint"}
# ---- 명령집합(program): 안전한 액션 목록만 해석한다 -------------------
# py/셸/임의 코드는 실행하지 않는다. JSON과 XML은 같은 의미이며 릴레이가
# 컴파일(검증+정규화)해 steps로 폰에 보내고, APK가 다시 검증하며 실행한다.
# 단계 실패 기본 정책은 checkpoint: 폰이 snapshot+실패 사유를 올려
# Muse 판단을 기다린다(continue/branch/stop). 판단이 없으면 멈춘다.
PROGRAM_FORMAT = "nyangson-program/1"
PROGRAM_MAX_STEPS = 50
PROGRAM_MAX_BYTES = 64 * 1024
ON_ERROR_POLICIES = ("checkpoint", "stop", "continue")


def _xml_scalar(value):
    low = value.strip().lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return value


def compile_program(raw, max_steps=PROGRAM_MAX_STEPS, _depth=0):
    """JSON 객체/XML 문자열 -> (정규화 program dict, 오류 문자열)."""
    program = None
    if isinstance(raw, str):
        text = raw.strip()
        if len(text.encode("utf-8")) > PROGRAM_MAX_BYTES:
            return None, "program_too_large"
        if text.startswith("{"):
            try:
                program = json.loads(text)
            except ValueError:
                return None, "program_bad_json"
        elif text.startswith("<"):
            if re.search(r"<!DOCTYPE|<!ENTITY", text, re.I):
                return None, "program_xml_doctype_forbidden"
            try:
                root = ET.fromstring(text)
            except ET.ParseError:
                return None, "program_bad_xml"
            if root.tag != "program":
                return None, "program_xml_root_must_be_program"
            steps = []
            for el in root:
                if el.tag != "step":
                    return None, "program_xml_unknown_element: " + el.tag
                attrs = dict(el.attrib)
                step = {"action": attrs.pop("action", "")}
                if "on_error" in attrs:
                    step["on_error"] = attrs.pop("on_error")
                if "step_id" in attrs:
                    step["step_id"] = attrs.pop("step_id")
                # 중간진입 서명은 단계 최상위가 정식 위치다(payload도 허용).
                if "when_package" in attrs:
                    step["when_package"] = attrs.pop("when_package")
                if "when_text" in attrs:
                    step["when_text"] = attrs.pop("when_text")
                step["payload"] = {k: _xml_scalar(v) for k, v in attrs.items()}
                steps.append(step)
            program = {"id": root.attrib.get("id", ""),
                       "name": root.attrib.get("name", ""),
                       "on_error": root.attrib.get("on_error", "checkpoint"),
                       "steps": steps}
            # resume_auto/start_at_step 정식 위치는 program 루트다.
            if "resume_auto" in root.attrib:
                program["resume_auto"] = _xml_scalar(
                    root.attrib["resume_auto"])
            if "start_at_step" in root.attrib:
                program["start_at_step"] = _xml_scalar(
                    root.attrib["start_at_step"])
        else:
            return None, "program_unknown_format"
    elif isinstance(raw, dict):
        program = raw
    if not isinstance(program, dict):
        return None, "program_must_be_object_or_xml"
    fmt = str(program.get("format", PROGRAM_FORMAT))
    if fmt not in (PROGRAM_FORMAT, "xml", "json"):
        return None, "program_bad_format"
    pid = str(program.get("id", "") or "program")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", pid):
        return None, "bad_program_id"
    default_on_error = str(program.get("on_error", "checkpoint"))
    if default_on_error not in ON_ERROR_POLICIES:
        return None, "bad_on_error"
    steps = program.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= max_steps:
        return None, "bad_program_steps"
    out_steps = []
    seen_step_ids = set()
    for st in steps:
        if not isinstance(st, dict):
            return None, "program_step_must_be_object"
        action = str(st.get("action", ""))
        if action not in ROUTINE_STEP_ACTIONS and (
                action in KNOWN_ACTIONS or not forwardable_action(action)):
            # 아는 액션 중 프로그램 제외분(캡쳐/파일/연결 토글 등)은
            # 그대로 막고, 모르는 일반 액션만 폰 검증으로 넘긴다.
            return None, "program_action_not_allowed: " + action
        payload = st.get("payload") or {}
        if not isinstance(payload, dict):
            return None, "payload_must_be_object"
        on_error = str(st.get("on_error", payload.get("on_error",
                                                      default_on_error)))
        if on_error not in ON_ERROR_POLICIES:
            return None, "bad_on_error"
        payload = dict(payload)
        payload["on_error"] = on_error
        # 눈감고 귀열고 expect 정규화: expect_texts 목록(하나/전부).
        # XML에서는 expect_texts="글자1|글자2" 문자열로 온다.
        raw_texts = payload.get("expect_texts")
        if raw_texts is not None:
            if isinstance(raw_texts, str):
                texts = [t.strip() for t in raw_texts.split("|") if t.strip()]
            elif isinstance(raw_texts, list):
                texts = [str(t).strip() for t in raw_texts if str(t).strip()]
            else:
                return None, "bad_expect_texts"
            if not 1 <= len(texts) <= 8 or any(len(t) > 100 for t in texts):
                return None, "bad_expect_texts"
            payload["expect_texts"] = texts
        mode = str(payload.get("expect_mode", "") or "")
        if mode and mode not in ("any", "all"):
            return None, "bad_expect_mode"
        if mode:
            payload["expect_mode"] = mode
        # Unix expect 분기: 패턴 중 먼저 감지된 것의 steps 실행.
        branches = payload.get("expect_branches")
        if branches is not None:
            if _depth >= 1:
                return None, "expect_branches_nested_forbidden"
            if not isinstance(branches, list) or not 1 <= len(branches) <= 4:
                return None, "bad_expect_branches"
            clean_branches = []
            texts = list(payload.get("expect_texts") or [])
            for b in branches:
                if not isinstance(b, dict):
                    return None, "bad_expect_branches"
                b_text = str(b.get("text", "") or "").strip()
                b_steps = b.get("steps")
                if (not b_text or len(b_text) > 100
                        or not isinstance(b_steps, list)
                        or not 1 <= len(b_steps) <= 5):
                    return None, "bad_expect_branches"
                sub, err = compile_program(
                    {"format": PROGRAM_FORMAT, "id": pid,
                     "on_error": on_error, "steps": b_steps},
                    max_steps=5, _depth=_depth + 1)
                if err:
                    return None, err
                clean_branches.append({"text": b_text,
                                       "steps": sub["steps"]})
                if b_text not in texts:
                    texts.append(b_text)
            payload["expect_branches"] = clean_branches
            payload["expect_texts"] = texts
            payload.setdefault("expect_mode", "any")
        # 중간 재진입(resume entry) 선택 필드 검증·정규화
        step_id = str(st.get("step_id", payload.get("step_id", "")) or "").strip()
        if step_id:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", step_id):
                return None, "bad_step_id"
            if step_id in seen_step_ids:
                return None, "duplicate_step_id"
            seen_step_ids.add(step_id)
            payload["step_id"] = step_id
        # 서명 위치 통일: 단계 최상위(sec()가 다는 곳)를 먼저 보고,
        # payload에 실려 온 옛 형태도 fallback으로 받는다. 정규화 결과는
        # payload(폰 stepFor가 읽는 곳)와 단계 최상위 양쪽에 싣는다.
        when_pkg = str(st.get("when_package",
                              payload.get("when_package", "")) or "").strip()
        if when_pkg:
            if len(when_pkg) > 128 or not re.fullmatch(r"[A-Za-z0-9._-]+", when_pkg):
                return None, "bad_when_package"
            payload["when_package"] = when_pkg
        raw_when_text = st.get("when_text", payload.get("when_text"))
        if raw_when_text is not None:
            if isinstance(raw_when_text, str):
                w_texts = [t.strip() for t in raw_when_text.split("|") if t.strip()]
            elif isinstance(raw_when_text, list):
                w_texts = [str(t).strip() for t in raw_when_text if str(t).strip()]
            else:
                return None, "bad_when_text"
            if not 1 <= len(w_texts) <= 8 or any(len(t) > 100 for t in w_texts):
                return None, "bad_when_text"
            payload["when_text"] = w_texts
        entry = {"action": action, "payload": payload,
                 "on_error": on_error}
        if step_id:
            entry["step_id"] = step_id
        if when_pkg:
            entry["when_package"] = when_pkg
        if payload.get("when_text"):
            entry["when_text"] = payload["when_text"]
        out_steps.append(entry)
    compiled = {"format": PROGRAM_FORMAT, "id": pid,
                "name": str(program.get("name", ""))[:100],
                "on_error": default_on_error, "steps": out_steps}
    # resume_auto/start_at_step 위치 통일: program 루트가 정식 위치.
    # 컴파일 결과에도 보존해야 task payload로 정규화해 폰까지 간다
    # (예전엔 여기서 버려져 스크립트 resume_auto가 무효였다).
    if _depth == 0:
        resume_auto = program.get("resume_auto")
        if resume_auto is not None:
            if not isinstance(resume_auto, bool):
                return None, "bad_resume_auto"
            compiled["resume_auto"] = resume_auto
        start_at = program.get("start_at_step")
        if start_at is not None:
            if isinstance(start_at, bool):
                return None, "bad_start_at_step"
            if isinstance(start_at, int):
                if not 0 <= start_at < len(out_steps):
                    return None, "bad_start_at_step"
            elif isinstance(start_at, str):
                sv = start_at.strip()
                if not sv or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", sv):
                    return None, "bad_start_at_step"
                if sv.isdigit():
                    start_at = int(sv)
                    if not 0 <= start_at < len(out_steps):
                        return None, "bad_start_at_step"
                elif sv not in seen_step_ids:
                    return None, "bad_start_at_step"
                else:
                    start_at = sv
            else:
                return None, "bad_start_at_step"
            compiled["start_at_step"] = start_at
    return compiled, None



def normalize_batch_payload(payload):
    """batch 단계 정규화 + 중간진입(resume) 검증.

    원큐 스크립트는 단계를 평평하게({action, text, step_id,
    when_package, when_text}) 낸다. 폰이 읽는 {action, payload,
    step_id, when_*} 형태로 바꾸고, resume_auto/start_at_step를
    검증해 payload에 보존한다. 폰은 현재 화면 서명으로 step을
    판단해 가장 늦은 섹션에서 합류한다."""
    if not isinstance(payload, dict):
        return None, "payload_must_be_object"
    steps = payload.get("steps")
    if not isinstance(steps, list) or not steps:
        return None, "batch_needs_steps"
    if len(steps) > 50:
        return None, "batch_too_many_steps"
    out = []
    seen_ids = set()
    for st in steps:
        if not isinstance(st, dict):
            return None, "batch_step_must_be_object"
        action = str(st.get("action", ""))
        if action == "batch":
            return None, "nested_batch_not_allowed"
        raw_payload = st.get("payload")
        if raw_payload is None:
            raw_payload = {k: v for k, v in st.items()
                           if k not in ("action", "step_id",
                                        "when_package", "when_text",
                                        "on_error")}
        if not isinstance(raw_payload, dict):
            return None, "payload_must_be_object"
        sp = dict(raw_payload)
        # 평평한 원큐 표기 -> 폰 액션 표기
        if action == "tap_text":
            action = "tap"
            if "label" not in sp and sp.get("text"):
                sp["label"] = sp.pop("text")
        elif action == "type" and "value" not in sp and sp.get("text"):
            sp["value"] = sp.pop("text")
        elif action == "snapshot" and "mode" not in sp and sp.get("observe"):
            sp["mode"] = sp.pop("observe")
        entry = {"action": action, "payload": sp} if sp else {"action": action}
        step_id = str(st.get("step_id", sp.get("step_id", "")) or "").strip()
        if step_id:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", step_id):
                return None, "bad_step_id"
            if step_id in seen_ids:
                return None, "duplicate_step_id"
            seen_ids.add(step_id)
            entry["step_id"] = step_id
            sp["step_id"] = step_id
        when_pkg = str(st.get("when_package",
                              sp.get("when_package", "")) or "").strip()
        if when_pkg:
            if len(when_pkg) > 128 or not re.fullmatch(
                    r"[A-Za-z0-9._-]+", when_pkg):
                return None, "bad_when_package"
            entry["when_package"] = when_pkg
            sp["when_package"] = when_pkg
        raw_when = st.get("when_text", sp.get("when_text"))
        if raw_when is not None:
            if isinstance(raw_when, str):
                w_texts = [x.strip() for x in raw_when.split("|") if x.strip()]
            elif isinstance(raw_when, list):
                w_texts = [str(x).strip() for x in raw_when if str(x).strip()]
            else:
                return None, "bad_when_text"
            if not 1 <= len(w_texts) <= 8 or any(
                    len(x) > 100 for x in w_texts):
                return None, "bad_when_text"
            entry["when_text"] = w_texts
            sp["when_text"] = w_texts
        if sp:
            entry["payload"] = sp
        if st.get("on_error"):
            entry["on_error"] = st["on_error"]
            sp.setdefault("on_error", st["on_error"])
        out.append(entry)
    new_payload = dict(payload, steps=out)
    resume_auto = payload.get("resume_auto")
    if resume_auto is not None and not isinstance(resume_auto, bool):
        return None, "bad_resume_auto"
    start_at = payload.get("start_at_step")
    if start_at is not None:
        if isinstance(start_at, bool):
            return None, "bad_start_at_step"
        if isinstance(start_at, int):
            if not 0 <= start_at < len(out):
                return None, "bad_start_at_step"
        elif isinstance(start_at, str):
            sv = start_at.strip()
            if sv.isdigit():
                start_at = int(sv)
                if not 0 <= start_at < len(out):
                    return None, "bad_start_at_step"
                new_payload["start_at_step"] = start_at
            elif sv not in seen_ids:
                return None, "bad_start_at_step"
            else:
                new_payload["start_at_step"] = sv
        else:
            return None, "bad_start_at_step"
    return new_payload, None

BLOCKED_SCHEMES = {"file", "content", "intent", "javascript", "data", "blob", "about"}
# deep_link 허용 목록(99 검토 높음 4): 자기 스킴(nyangson)·전화/문자 자동 실행 차단.
ALLOWED_LINK_SCHEMES = {"https", "http", "market", "geo", "maps", "youtube",
                        "vnd.youtube", "spotify", "kakaomap", "nmap", "tmap"}
DANGER_WORDS = (
    "구매", "결제", "삭제", "송금", "이체", "비밀번호", "인증번호",
    "purchase", "payment", "pay now", "delete", "transfer", "password",
    "checkout", "buy now", "구입", "주문하기", "주문 완료", "결제하기",
    "송금하기", "이체하기", "삭제하기", "탈퇴", "해지하기",
)
# 시스템 권한 창 자동 허용(2026-12-25: 묻지 말고 자동). 우선순위는
# "앱 사용 중일 때만 허용"(표기 변형 포함) > "허용"이고, "이번만 허용"은
# 팝업이 다시 떠서 금지한다(APK HandService와 같은 목록).
PERMISSION_ALLOW_LABELS = {
    "앱 사용 중일 때만 허용", "앱 사용 중에만 허용",
    "while using the app", "허용", "allow",
}
PERMISSION_ONLY_THIS_TIME_LABELS = {"이번만 허용", "only this time"}
# 눈귀손 음성 파일(audio_play 최대 3MB→base64 약 4MB)과 캡쳐/녹음
# 결과(base64)를 실을 수 있게 6MB. 액션별 상한은 _danger_check가 건다.
MAX_BODY = 6 * 1024 * 1024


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
        self.recovered_from_backup = False
        loaded = self._load_file(path)
        if loaded is None and os.path.exists(path):
            # 본 파일이 깨졌으면 증거로 남기고 백업에서 복원한다.
            # (재접속 연습 2026-12-24: 깨진 파일로 빈 시작하면 페어링
            #  소실 → 폰 토큰 무효 → 재페어링 없이는 영원히 못 붙는다)
            try:
                os.replace(path, path + ".corrupt")
            except OSError:
                pass
            loaded = self._load_file(path + ".bak")
            self.recovered_from_backup = loaded is not None
        elif loaded is None:
            loaded = self._load_file(path + ".bak")
            self.recovered_from_backup = loaded is not None
        if isinstance(loaded, dict):
            self.data["pairs"] = loaded.get("pairs", {})
            self.data["tasks"] = loaded.get("tasks", {})
            self.data["checkpoints"] = loaded.get("checkpoints", {})
            for key in ("last_pair_created_at", "last_pair_claimed_at"):
                if isinstance(loaded.get(key), (int, float)):
                    self.data[key] = loaded[key]
            public_url = _clean_public_url(loaded.get("public_url"))
            if public_url:
                self.data["public_url"] = public_url
                if loaded.get("public_url_updated_at"):
                    self.data["public_url_updated_at"] = \
                        loaded["public_url_updated_at"]

    @staticmethod
    def _load_file(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            return loaded if isinstance(loaded, dict) else None
        except (OSError, ValueError):
            return None

    def _write_atomic(self, path):
        tmp = path + ".tmp"
        # 비콘 refresh token 포함: 생성 시점부터 0600, fsync 후 교체.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
        except BaseException:
            try: os.unlink(tmp)
            except OSError: pass
            raise
        os.replace(tmp, path)

    def save_locked(self, backup=True):
        self._write_atomic(self.path)
        if not backup:
            # 작업 큐 전이(생성/전달/결과)마다 백업 사본까지 다시 쓰면
            # fsync 2회+디렉터리 fsync가 큐 지연으로 쌓인다(공간 큐
            # 25~85초 실측). 본 파일 원자 교체는 그대로 하고 백업은
            # 페어링 등 중요 변경에서만 갱신한다.
            return
        # 백업 사본: 본 파일이 깨져도 페어링을 되살린다(같은 0600).
        try:
            self._write_atomic(self.path + ".bak")
        except OSError:
            pass  # 백업 실패가 본 저장을 막지 않는다
        try:
            dfd = os.open(os.path.dirname(os.path.abspath(self.path)), os.O_RDONLY)
            try: os.fsync(dfd)
            finally: os.close(dfd)
        except OSError:
            pass



def _public_health_ok(base_url, timeout=10, proxy_file=None,
                      etc_path="/etc/environment"):
    """공개 주소 lite health 확인(리다이렉트 금지).

    주의(2026-12-26 로컬 체크 원칙): 기본 광고 경로는 이 함수를
    부르지 않는다. VM 쪽이 자기 퀵터널 공개 주소에 접속하면 주소
    회전마다 Muse 승인 카드가 뜬다. 광고 판정은 감독자 상태 파일
    증거로 하고, 이 함수는 health_fn 명시 주입(테스트·수동 점검)
    전용으로만 남긴다.

    토큰이 실리지 않는 조회라 프록시 파일 경유를 허용한다. Muse VM은
    egress 프록시가 필수라 직접 연결만 하면 광고 루프가 새 주소를
    영원히 검증 못 해 옛 주소를 광고한다(2026-12-24 척척이 실측).
    후보 순서는 비콘/자동업데이트와 같은 프록시 파일 →
    /etc/environment → 직접이며, 전체 시도는 timeout 안에 묶는다.
    루프백 주소는 직접 연결만 한다."""
    if _is_placeholder_url(base_url):
        return False
    host = urlparse(base_url or "").hostname
    if host in ("127.0.0.1", "localhost", "::1"):
        candidates = [{}]
    else:
        candidates = _proxy_candidates(proxy_file, etc_path)
    deadline = time.monotonic() + max(0.1, timeout)
    for proxies in candidates:
        remaining = deadline - time.monotonic()
        if remaining <= 0.05:
            break
        try:
            req = Request(base_url.rstrip("/") + "/health?lite=1",
                          headers={"User-Agent": "nyangson-advertise"})
            opener = build_opener(ProxyHandler(proxies), _NoRedirect())
            with opener.open(req, timeout=remaining) as resp:
                body = json.loads(resp.read(65536).decode("utf-8", "replace"))
            return bool(body.get("ok"))
        except Exception:
            continue
    return False

class Relay:
    def __init__(self, data_path: str, pair_ttl: int = 600, task_ttl: int = 600,
                 admin_token: str = None, result_ttl: int = 3600,
                 claim_max_failures: int = 10, claim_window: int = 600,
                 board_client=None, secrets_path: str = None):
        self.store = Store(data_path)
        # 비밀 분리(99 검토 8): rendezvous_secret과 board_refresh_token은
        # relay_data.json이 아니라 별도 비밀 파일(0600)에만 둔다.
        # relay_data만 유출돼도 비콘 위조·비콘 칸 쓰기가 안 되게 한다.
        # 구조: {pair_id: {rendezvous_secret, board_refresh_token}}
        self.secrets_path = secrets_path or (data_path + ".secrets.json")
        self._secrets = self._load_secrets()
        with self.store.lock:
            self._migrate_secrets_locked()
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
                                 "pending_version": None,
                                 "previous_version": None,
                                 "new_version": None,
                                 "previous_sha256": None,
                                 "new_sha256": None,
                                 "last_update_at": None,
                                 "backup": None}
        # 랑데부 비콘 클라이언트: main()이 기본으로 켠다(RELAY_BOARD=0이면 끔).
        # 테스트는 가짜 클라이언트를 주입하고, None이면 랑데부 비콘 없음.
        self.board = board_client
        self._board_attempt_at = {}  # pair_id -> 마지막 송출 시도(스팸 방지)
        self.board_advertise_state = {"last_advertised_at": None,
                                      "verified": None, "address": None,
                                      "failures": 0, "next_retry_at": None}
        # PC 릴레이 주소 푸시 상태(값만, 토큰 없음). 주소 회전 때
        # exe relay.json을 relay_config_set으로 갱신한 마지막 결과.
        self.pc_relay_push_state = {"ok": None, "url": None, "at": None,
                                    "error": None, "reason": None}
        self._pc_relay_push_lock = threading.Lock()

    def admin_ok(self, token, client_ip, headers=None):
        """Pairing-code issuance is admin-only: direct local origin
        (출발지 바인딩) plus Bearer RELAY_ADMIN_TOKEN if configured.
        Tunnel/proxied callers are rejected even with the token."""
        if not local_origin_ok(client_ip, headers):
            return False
        if self.admin_token:
            return bool(token) and hmac.compare_digest(token, self.admin_token)
        return True

    def admin_token_ok(self, token):
        """관리자 토큰 Bearer가 정확히 맞을 때만 True(루프백만으로는 아님).
        상세 health는 이 판정으로만 연다."""
        return bool(self.admin_token and token) and hmac.compare_digest(
            token, self.admin_token)

    def _e2e_secret_bytes_locked(self, pair_id):
        secret = self._rendezvous_secret_locked(pair_id)
        return bytes.fromhex(secret) if secret else None

    def e2e_encrypt_for_pair(self, pair, obj, direction):
        with self.store.lock:
            secret_bytes = self._e2e_secret_bytes_locked(pair["pair_id"])
        if not secret_bytes:
            raise ValueError("e2e_secret_missing")
        return e2e_encrypt_envelope(pair["pair_id"], secret_bytes, obj,
                                    direction)

    def e2e_decrypt_for_pair(self, pair, envelope, direction):
        with self.store.lock:
            secret_bytes = self._e2e_secret_bytes_locked(pair["pair_id"])
        if not secret_bytes:
            raise ValueError("e2e_secret_missing")
        return e2e_decrypt_envelope(pair["pair_id"], secret_bytes,
                                    envelope, direction)

    # ---- secrets file (rendezvous_secret / board_refresh_token) -------
    def _load_secrets(self):
        try:
            with open(self.secrets_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            # 깨진 비밀 파일은 증거로 남긴다. secret/refresh는 hello
            # 마이그레이션·비콘 칸 재생성으로 복구된다(빈 시작이 안전).
            try:
                os.replace(self.secrets_path, self.secrets_path + ".corrupt")
            except OSError:
                pass
            return {}
        if not isinstance(loaded, dict):
            return {}
        return {str(pid): entry for pid, entry in loaded.items()
                if isinstance(entry, dict)}

    def _save_secrets_locked(self):
        """비밀 파일 원자 쓰기. 생성 시점부터 0600, fsync 후 교체."""
        tmp = self.secrets_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._secrets, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
        except BaseException:
            try: os.unlink(tmp)
            except OSError: pass
            raise
        os.replace(tmp, self.secrets_path)
        try:
            dfd = os.open(os.path.dirname(
                os.path.abspath(self.secrets_path)), os.O_RDONLY)
            try: os.fsync(dfd)
            finally: os.close(dfd)
        except OSError:
            pass

    def _migrate_secrets_locked(self):
        """옛 relay_data에 있던 board_refresh_token을 비밀 파일로 옮기고
        relay_data에서 제거한다(백업 사본까지 다시 써서 함께 청소)."""
        moved = False
        for pair in self.store.data["pairs"].values():
            refresh = pair.pop("board_refresh_token", None)
            if refresh:
                entry = self._secrets.setdefault(pair["pair_id"], {})
                if not entry.get("board_refresh_token"):
                    entry["board_refresh_token"] = refresh
                moved = True
        if moved:
            self._save_secrets_locked()
            self.store.save_locked()

    def _rendezvous_secret_locked(self, pair_id):
        secret = (self._secrets.get(pair_id) or {}).get("rendezvous_secret")
        if isinstance(secret, str) and re.fullmatch(r"[0-9a-f]{64}", secret):
            return secret
        return None

    def _ensure_rendezvous_secret_locked(self, pair_id):
        """페어링의 v3 비콘 비밀(32바이트 hex)을 보장한다."""
        secret = self._rendezvous_secret_locked(pair_id)
        if secret:
            return secret
        secret = secrets.token_hex(32)
        self._secrets.setdefault(pair_id, {})["rendezvous_secret"] = secret
        self._save_secrets_locked()
        return secret

    def _board_refresh_locked(self, pair_id):
        return (self._secrets.get(pair_id) or {}).get("board_refresh_token")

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

    def identity(self, pair_id, nonce):
        """릴레이 신원 증명: 폰이 새 주소(비콘으로 갈아탄 주소 등)에
        device_token을 보내기 전에, 그 주소가 진짜 릴레이인지 nonce
        HMAC으로 확인한다. 터널 주소가 남에게 재활용돼도 가짜 릴레이는
        device_token 해시를 모르니 proof를 못 만들고, 폰은 토큰을
        보내지 않는다. 키는 device_token 해시 원본(폰은 토큰에서 유도).
        반환: (result, None) | (None, (status, error))"""
        if not isinstance(nonce, str) \
                or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", nonce):
            return None, (400, "bad_nonce")
        with self.store.lock:
            pair = self.store.data["pairs"].get(str(pair_id or ""))
            if not pair or not pair.get("device_token_hash"):
                # 없는 pair와 미claim pair를 구분해 알려주지 않는다.
                return None, (404, "pair_not_found")
            message = "nyangson-identity-v1\n%s\n%s" % (pair["pair_id"], nonce)
            proof = hmac.new(bytes.fromhex(pair["device_token_hash"]),
                             message.encode("utf-8"),
                             hashlib.sha256).hexdigest()
            return {"ok": True, "pair_id": pair["pair_id"],
                    "proof": proof}, None

    # ---- rendezvous board (Firebase 포인터 랑데부 비콘) ---------------------
    def board_info_locked(self):
        pairs = [p for p in self.store.data["pairs"].values()
                 if p.get("board_uid")]
        published = [p.get("board_published_at") for p in pairs
                     if p.get("board_published_at")]
        return {"enabled": self.board is not None,
                "url": self.board.base_url if self.board else None,
                "pairs_with_board": len(pairs),
                "published_relay_url": self.store.data.get("public_url"),
                "last_published_at": max(published) if published else None,
                "advertise_interval_seconds": BOARD_ADVERTISE_INTERVAL,
                "advertise": dict(self.board_advertise_state)}

    def _ensure_board_account(self, pair_id):
        """페어링의 비콘 칸(익명 계정)을 보장한다. 실패하면 False.
        네트워크 호출은 잠금 밖에서 하고, 결과만 잠금 안에서 저장한다."""
        if not self.board:
            return False
        with self.store.lock:
            pair = self.store.data["pairs"].get(pair_id)
            if not pair:
                return False
            if pair.get("board_uid") and self._board_refresh_locked(pair_id):
                return True
        try:
            account = self.board.create_account()
        except Exception:
            return False
        with self.store.lock:
            pair = self.store.data["pairs"].get(pair_id)
            if not pair:
                return False
            if pair.get("board_uid") and self._board_refresh_locked(pair_id):
                return True  # 경합: 먼저 만든 칸을 쓴다
            # uid만 있고 refresh가 없으면(비밀 파일 소실 등) 옛 칸은
            # 쓸 수 없으니 새 칸으로 교체한다. 명시한 고정 포인터
            # 주소는 존중하고, 옛 칸 주소였을 때만 새 칸으로 바꾼다.
            old_url = (self.board.pointer_url(pair["board_uid"])
                       if pair.get("board_uid") else None)
            pair["board_uid"] = account["uid"]
            self._secrets.setdefault(pair_id, {})["board_refresh_token"] = \
                account["refresh_token"]
            if not pair.get("rendezvous_url") \
                    or pair["rendezvous_url"] == old_url:
                pair["rendezvous_url"] = self.board.pointer_url(
                    account["uid"])
            self._save_secrets_locked()
            self.store.save_locked()
            return True

    def _board_pointer_value(self, pair, public, seq, issued_at):
        """비콘: relay_url은 AES-GCM 암호문, 전체에 HMAC 서명.

        v3(기본): 페어링마다 따로 만든 rendezvous_secret(비밀 파일에만
        보관, claim/hello로 폰에 전달)에서 서명·암호 키를 도메인 분리해
        유도한다. relay_data.json(device_token 해시 포함)만 유출돼도
        비콘을 위조·복호화할 수 없다.
          sig_key = SHA-256(secret + "nyangson-rendezvous-v3-sig")
          enc_key = SHA-256(secret + "nyangson-rendezvous-v3-enc")
        v2(호환): secret이 없는 옛 페어링만. 키가 device_token 해시에서
        유도되므로, 폰이 hello로 secret을 받아 가면 v3로 올라간다."""
        secret = self._rendezvous_secret_locked(pair["pair_id"])
        if secret:
            secret_bytes = bytes.fromhex(secret)
            sig_key = hashlib.sha256(
                secret_bytes + b"nyangson-rendezvous-v3-sig").digest()
            enc_key = hashlib.sha256(
                secret_bytes + b"nyangson-rendezvous-v3-enc").digest()
            version, prefix = 3, "nyangson-rendezvous-v3"
        else:
            token_hash = bytes.fromhex(pair["device_token_hash"])
            sig_key = token_hash
            enc_key = hashlib.sha256(
                token_hash + b"nyangson-board-v2").digest()
            version, prefix = 2, "nyangson-rendezvous-v2"
        nonce = secrets.token_bytes(12)
        aad = ("%s\n%s\n%d\n%d"
               % (prefix, pair["pair_id"], seq, issued_at)).encode("utf-8")
        ct = aes_gcm_encrypt(enc_key, nonce, public.encode("utf-8"), aad)
        nonce_b64 = base64.b64encode(nonce).decode("ascii")
        ct_b64 = base64.b64encode(ct).decode("ascii")
        message = ("%s\n%s\n%d\n%d\n%s\n%s"
                   % (prefix, pair["pair_id"], seq, issued_at,
                      nonce_b64, ct_b64))
        sig = hmac.new(sig_key, message.encode("utf-8"),
                       hashlib.sha256).hexdigest()
        pointer = {"v": version, "pair_id": pair["pair_id"], "seq": seq,
                   "issued_at": issued_at, "nonce": nonce_b64,
                   "ct": ct_b64, "sig": sig}
        return json.dumps(pointer, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _next_seq(pair):
        """비콘 seq 발급. 하한을 현재 epoch 밀리초로 둔다: 릴레이 상태가
        초기화돼 seq가 1부터 다시 시작하면 폰이 stale_seq로 영원히
        거부하므로(재접속 연습 2026-12-24 실측), 시간 하한으로 리셋
        뒤에도 옛 seq보다 크게 만든다. 연속 송출은 +1로 단조."""
        seq = max(int(pair.get("rendezvous_seq", 0)) + 1, int(_now() * 1000))
        pair["rendezvous_seq"] = seq
        return seq

    def publish_board_pointer(self, pair_id, relay_url, seq=None,
                              issued_at=None):
        """랑데부 비콘 자기 칸에 비콘 송출(secret 있으면 v3, 없으면 v2).
        실패해도 예외 없이 결과만 반환. seq를 안 주면 새로 발급한다(단조 증가)."""
        if not self.board:
            return {"published": False, "error": "board_disabled"}
        public = (relay_url or "").strip().rstrip("/")
        if not self._valid_https_url(public):
            return {"published": False, "error": "relay_url_must_be_https"}
        if not self._ensure_board_account(pair_id):
            return {"published": False, "error": "board_account_failed"}
        with self.store.lock:
            pair = self.store.data["pairs"].get(pair_id)
            if not pair or not pair.get("device_token_hash"):
                return {"published": False, "error": "pair_not_claimed"}
            if seq is None:
                seq = self._next_seq(pair)
                issued_at = int(_now())
                self.store.save_locked()
            value = self._board_pointer_value(pair, public, seq, issued_at)
            uid = pair["board_uid"]
            refresh = self._board_refresh_locked(pair_id)
            url = self.board.pointer_url(uid)
        try:
            self.board.publish(uid, refresh, value)
        except Exception as exc:
            return {"published": False, "url": url, "seq": seq,
                    "error": type(exc).__name__}
        with self.store.lock:
            pair = self.store.data["pairs"].get(pair_id)
            if pair:
                # 명시한 고정 포인터(내 도메인 등)가 있으면 그걸 존중한다.
                if not pair.get("rendezvous_url") \
                        or pair["rendezvous_url"] == url:
                    pair["rendezvous_url"] = url
                pair["board_published_at"] = _now()
                pair["board_relay_url"] = public
                self.store.save_locked()
        return {"published": True, "url": url, "seq": seq}

    def publish_all_board(self, relay_url, force=False):
        """claim된 모든 페어링 비콘 재송출. force가 아니면 주소가 바뀌었거나
        하루 넘게 지난 것만(신선도 7일 만료 방지). keepalive/시작 시 호출."""
        public = (relay_url or "").strip().rstrip("/")
        if self._valid_https_url(public):
            # 감독자가 등록한 현재 공개 주소를 영속 기록한다. health가
            # 이 값을 내보내 관제 공간이 옛 주소를 들고 있지 않게 한다.
            with self.store.lock:
                if self.store.data.get("public_url") != public:
                    self.store.data["public_url"] = public
                    self.store.data["public_url_updated_at"] = _now()
                    self.store.save_locked()
        if self._valid_https_url(public):
            # 주소 회전 신호: PC exe relay.json도 새 주소로 갈아탄다.
            # 비콘 송출과 독립이라 실패해도 송출 결과를 바꾸지 않는다.
            self._pc_relay_push_async(public, reason="rendezvous_publish")
        if not self.board or not self._valid_https_url(public):
            return {"ok": False, "published": 0, "skipped": 0, "failed": 0,
                    "error": "board_disabled" if not self.board
                    else "public_url_unknown_or_not_https"}
        with self.store.lock:
            targets = []
            claimed = 0
            for pair in self.store.data["pairs"].values():
                if not pair.get("device_token_hash"):
                    continue
                claimed += 1
                stale = (_now() - (pair.get("board_published_at") or 0)
                         > BOARD_REPUBLISH_AFTER)
                if force or stale or pair.get("board_relay_url") != public:
                    targets.append(pair["pair_id"])
        result = {"ok": False, "published": 0,
                  "skipped": claimed - len(targets), "failed": 0}
        if not targets:
            if not claimed:
                result["error"] = "no_claimed_pairs"
            else:
                # 주소·신선도가 이미 맞아 건너뛴 것은 송출 실패가
                # 아니다. error로 내보내면 감독자가 매 틱 실패로 세어
                # beacon_publish_failed 거짓 경고를 띄운다(2026-12-28).
                result["reason"] = "already_fresh"
        for pair_id in targets:
            outcome = self.publish_board_pointer(pair_id, public)
            result["published" if outcome.get("published") else "failed"] += 1
        result["ok"] = not result["failed"] and bool(
            result["published"] or result.get("reason") == "already_fresh")
        return result


    def advertise_board_once(self, state_file=None, fallback_url=None,
                             health_fn=None, force=False):
        """비콘 광고 한 번: 감독자와 분리된 광고 루프가 주기 호출한다.

        주소 원본 우선순위: 감독자 상태 파일의 새 주소(신선한 상태
        증거) > 릴레이가 아는 현재 주소 > fallback. 감독자가 pending에
        멈춰 있어도 상태 파일에 남은 후보 주소가 신선하면 광고가
        그 주소를 게시판에 올려 폰/관제가 광고만 보고 찾을 수 있다.
        로컬 체크 원칙(2026-12-26): 공개 주소에 접속해 검증하지
        않는다(주소 회전마다 Muse 승인 카드). 판정은 감독자 상태
        파일 증거(ok·updated_at 신선도·trouble 사유)로만 하고,
        health_fn 명시 주입 시에만 그 함수를 쓴다(테스트·수동).
        송출 뒤에는 게시판을 다시 읽어 seq가 올라갔는지 확인한다
        (확실히 광고). 현재 주소가 마지막 광고 주소와 다르면 10분
        주기를 기다리지 않고 즉시 재송출한다(주소 회전 직후 광고가
        옛 주소로 남는 것 방지, 2026-12-24 실측). 송출 실패 시에는
        지수 백오프(60초→최대 600초)를 지키고 광고 주소를 옛 값으로
        남겨 다음 재시도에서 주소 변경을 다시 감지한다."""
        if not self.board:
            return {"advertised": 0, "skipped": True,
                    "error": "board_disabled"}
        state_url = None
        state_record = {}
        try:
            with open(state_file or STATE_FILE, encoding="utf-8") as f:
                record = json.load(f)
            if isinstance(record, dict):
                state_record = record
                state_url = (record.get("public_url") or "").strip().rstrip("/")
        except (OSError, ValueError):
            pass
        # 감독자 상태 증거: 신선한 기록(감독자 15초 틱, 여유 180초)만
        # 현재 상태로 믿는다. 낡은 기록은 감독자 사망일 수 있어
        # 채택·차단 어느 쪽 근거로도 쓰지 않는다.
        state_at = state_record.get("updated_at")
        state_fresh = isinstance(state_at, (int, float)) \
            and _now() - state_at <= 180
        state_reason = ((state_record.get("trouble") or {}).get("reason")
                        if isinstance(state_record.get("trouble"), dict)
                        else None)
        with self.store.lock:
            store_url = (self.store.data.get("public_url") or "").rstrip("/")
            published = [p.get("board_published_at")
                         for p in self.store.data["pairs"].values()
                         if p.get("board_published_at")]
            last_published = max(published) if published else None
        address = store_url or (fallback_url or "").strip().rstrip("/")
        adopted = False
        if state_url and state_url != address \
                and self._valid_https_url(state_url):
            if health_fn is not None:
                try:
                    healthy = bool(health_fn(state_url))
                except Exception:
                    healthy = False
            else:
                # 신선한 감독자 기록이 ok이거나 새 터널 후보 대기
                # 중이면 그 주소는 로그에서 확보한 현재 주소다.
                healthy = bool(state_fresh and (
                    state_record.get("ok")
                    or state_reason == "new_tunnel_health_pending"))
            if healthy:
                address = state_url
                adopted = True
        if not self._valid_https_url(address):
            return {"advertised": 0, "skipped": True, "error": "no_address"}
        now = _now()
        last_address = (self.board_advertise_state.get("address")
                        or "").rstrip("/") or None
        address_changed = last_address != address
        next_retry = self.board_advertise_state.get("next_retry_at")
        if not force and next_retry and now < next_retry:
            return {"advertised": 0, "skipped": True, "address": address,
                    "address_changed": address_changed,
                    "backoff_until": next_retry}
        due = (force or adopted or address_changed
               or last_published is None
               or now - last_published >= BOARD_ADVERTISE_INTERVAL)
        if not due:
            return {"advertised": 0, "skipped": True, "address": address}
        if not adopted:
            # 죽은 주소를 verified로 재송출하지 않는다(2026-12-26
            # 척척이 장애: 터널 사망 중 옛 주소를 계속 광고).
            # 공개 주소 fetch 대신 감독자 상태 증거로 판정한다:
            # 신선한 기록이 같은 주소를 가리키며 고정 경로 사망·
            # 로컬 릴레이 사망을 보고하면 광고를 중단하고, 감독자가
            # 새 주소를 만들면 주소 변경 감지로 즉시 재송출된다.
            # 퀵터널 사망은 감독자가 같은 틱에 재시작해 기록이
            # pending/새 주소로 전진하므로 옛 주소 재송출 창이 짧다.
            if health_fn is not None:
                try:
                    healthy = bool(health_fn(address))
                except Exception:
                    healthy = False
            else:
                healthy = not (
                    state_fresh and state_url == address
                    and not state_record.get("ok")
                    and state_reason in ("fixed_address_unhealthy",
                                         "local_relay_down"))
            if not healthy:
                self.board_advertise_state = {
                    "last_advertised_at":
                        self.board_advertise_state.get("last_advertised_at"),
                    "verified": 0, "address": last_address,
                    "failures": int(self.board_advertise_state.get(
                        "failures") or 0),
                    "next_retry_at": None,
                    "unhealthy_address": address}
                return {"advertised": 0, "skipped": True,
                        "error": "address_unhealthy",
                        "address": address,
                        "address_changed": address_changed}
        outcome = self.publish_all_board(address, force=True)
        verified = 0
        read = getattr(self.board, "read", None)
        if read is not None and outcome.get("published"):
            with self.store.lock:
                cells = [(p.get("board_uid"), p.get("rendezvous_seq") or 0)
                         for p in self.store.data["pairs"].values()
                         if p.get("board_uid") and p.get("device_token_hash")]
            for uid, seq in cells:
                try:
                    raw = read(uid)
                    pointer = json.loads(raw) if raw else {}
                except Exception:
                    pointer = {}
                if int(pointer.get("seq") or 0) >= int(seq):
                    verified += 1
        failed = outcome.get("failed", 0)
        if failed:
            failures = int(self.board_advertise_state.get("failures")
                           or 0) + 1
            backoff = min(60 * (2 ** (failures - 1)),
                          BOARD_ADVERTISE_INTERVAL)
            self.board_advertise_state = {
                "last_advertised_at":
                    self.board_advertise_state.get("last_advertised_at"),
                "verified": verified, "address": last_address,
                "failures": failures, "next_retry_at": _now() + backoff}
            return {"advertised": outcome.get("published", 0),
                    "failed": failed, "verified": verified,
                    "address": address, "address_changed": address_changed,
                    "adopted_state_url": adopted,
                    "backoff_seconds": backoff,
                    "backoff_until":
                        self.board_advertise_state["next_retry_at"]}
        self.board_advertise_state = {
            "last_advertised_at": _now(), "verified": verified,
            "address": address, "failures": 0, "next_retry_at": None}
        return {"advertised": outcome.get("published", 0),
                "failed": 0, "verified": verified,
                "address": address, "address_changed": address_changed,
                "adopted_state_url": adopted}

    def _board_publish_async(self, pair_id, relay_url):
        """claim/hello 응답을 늦추지 않게 백그라운드 송출. 10분 스로틀."""
        if not self.board or not relay_url:
            return
        now = _now()
        if now - self._board_attempt_at.get(pair_id, 0) < 600:
            return
        self._board_attempt_at[pair_id] = now
        threading.Thread(
            target=lambda: self.publish_all_board(relay_url),
            daemon=True, name="board-publish").start()

    # ---- pairing ------------------------------------------------------
    @staticmethod
    def _valid_https_url(url):
        return (isinstance(url, str) and url.startswith("https://")
                and len(url) <= 2048 and not any(c.isspace() for c in url)
                and not _is_placeholder_url(url))

    def pair_new(self, relay_url=None, rendezvous_url=None, ttl_seconds=None,
                 device_fp_hash=None, bind_password=None, bind_model=None):
        rendezvous = (rendezvous_url
                      or os.environ.get("RELAY_RENDEZVOUS_URL") or "").strip().rstrip("/")
        if rendezvous and not self._valid_https_url(rendezvous):
            rendezvous = ""  # bad pointer URL: pairing still works, no auto-reconnect
        code = "%08d" % secrets.randbelow(100_000_000)
        bind_salt = secrets.token_hex(16) if bind_password else None
        bind_pw_hash = (_hash(bind_salt + "|" + str(bind_password))
                        if bind_password else None)
        muse_token = secrets.token_urlsafe(32)
        # 일회성 pairing_secret: pairing_link의 &s= 로만 전달하고
        # 해시만 저장한다. claim 응답 E2E 암호화 키 재료다.
        pairing_secret = secrets.token_urlsafe(32)
        pair_id = uuid.uuid4().hex
        created_at = _now()
        ttl = self.pair_ttl if ttl_seconds is None else max(60, min(int(ttl_seconds), 86400))
        expires_at = created_at + ttl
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
                "created_at": created_at,
                "pairing_secret_hash": _hash(pairing_secret),
                # 기기 바인딩: 대상 폰 지문 해시가 있으면 그 폰만 claim 가능.
                "device_fp_hash": (device_fp_hash
                                   if device_fp_hash and re.fullmatch(
                                       r"[0-9a-f]{64}", device_fp_hash)
                                   else None),
                # 모델+비밀번호 바인딩: 비번 원문은 저장하지 않고
                # 솔트+해시 검증자만 둔다. APK에는 솔트·모델만 심는다.
                "bind_salt": bind_salt,
                "bind_pw_hash": bind_pw_hash,
                "bind_model": (str(bind_model)[:64].strip()
                               if bind_model else None),
            }
            self.store.data["last_pair_created_at"] = created_at
            # v3 비콘 비밀은 페어링 생성 때 만들어 비밀 파일에만 둔다.
            # 폰에는 claim 응답으로만 전달한다(pair_new 응답에 넣지 않음).
            self._ensure_rendezvous_secret_locked(pair_id)
            self.store.save_locked()
        if not rendezvous and self.board:
            # 기본값: 비콘 칸을 만들어 페어링 링크에 넣는다.
            # 비콘 저장소가 닿지 않아도 페어링 자체는 성공한다(폴백: 랑데부 없음,
            # claim/hello 때 다시 시도).
            if self._ensure_board_account(pair_id):
                with self.store.lock:
                    rendezvous = (self.store.data["pairs"][pair_id]
                                  .get("rendezvous_url") or "")
        result = {"pair_id": pair_id, "code": code, "muse_token": muse_token,
                  "created_at": created_at,
                  "expires_at": expires_at,
                  "expires_in": max(0, expires_at - _now())}
        if rendezvous:
            result["rendezvous_url"] = rendezvous
        # 한 번에 페어링: 사용자는 URL과 코드를 따로 입력하지 않는다.
        # Muse/공간은 pairing_link 하나만 탭 가능한 링크/복사 버튼/QR로 보여준다.
        # 관제판이 relay_url을 안 넣어도 발급이 빈손이 되지 않게, 릴레이가
        # 아는 현재 공개 주소(감독자가 기록한 public_url)를 스스로 채운다.
        public = (relay_url or os.environ.get("RELAY_PUBLIC_URL")
                  or self.store.data.get("public_url") or "").strip().rstrip("/")
        public = _clean_public_url(public)
        if self._valid_https_url(public):
            link = "nyangson://pair?relay=%s&code=%s" % (quote(public, safe=""), code)
            if rendezvous:
                link += "&rendezvous=" + quote(rendezvous, safe="")
                result["rendezvous_url"] = rendezvous
            link += "&s=" + quote(pairing_secret, safe="")
            result["relay_url"] = public
            result["pairing_link"] = link
            result["pairing_text"] = "냥손 한 번에 연결: " + link
        else:
            # 링크 없는 코드만 주면 관제가 URL·코드를 따로 보여주는
            # 옛 흐름으로 떨어진다. 이유를 명시해 실패로 보이게 한다.
            result["pairing_link_error"] = "public_url_unknown_or_not_https"
        return result


    def apk_personalized(self, relay_url=None, rendezvous_url=None,
                         fetch=None, manifest_url=None,
                         device_fp_hash=None, bind_password=None,
                         bind_model=None, include_muse_token=False):
        """공식 APK에 자기 페어링 링크를 심어 base64로 돌려준다.

        MANIFEST 서명 검증 + APK sha256 일치가 게이트다. 페어링 코드는
        응답에 따로 싣지 않는다(APK 안에만 있다). muse_token은 기본
        제외 — 발급한 Muse가 폰을 명령하려면 필요하므로 로컬/관리자
        호출에서 include_muse_token을 켰을 때만 돌려준다(공간 UI 경유
        호출은 켜지 않아 웹뷰에 토큰이 가지 않는다).
        """
        fetch = fetch or _fetch_bytes
        manifest_url = manifest_url or UPDATE_MANIFEST_URL
        try:
            manifest = _fetch_manifest_json(fetch, manifest_url)
        except Exception as exc:
            return {"ok": False, "error": "manifest_fetch_failed:"
                    + type(exc).__name__}
        payload = verify_manifest_signature(manifest)
        if payload is None:
            return {"ok": False, "error": "manifest_signature_invalid"}
        apk_url = urljoin(manifest_url, str(payload.get("apk_url") or ""))
        want = str(payload.get("sha256") or "").lower()
        if not SelfUpdater._url_allowed(apk_url, manifest_url) \
                or not re.fullmatch(r"[0-9a-f]{64}", want):
            return {"ok": False, "error": "manifest_apk_missing"}
        try:
            apk = fetch(apk_url, 16 * 1024 * 1024)
        except Exception as exc:
            return {"ok": False, "error": "apk_fetch_failed:"
                    + type(exc).__name__}
        if hashlib.sha256(apk).hexdigest() != want:
            return {"ok": False, "error": "apk_hash_mismatch"}
        fp = str(device_fp_hash or "").lower()
        if fp and not re.fullmatch(r"[0-9a-f]{64}", fp):
            fp = ""
        # 모델+비밀번호 바인딩 필수: 유출돼도 비번 모르면 인증 불가.
        # 기기 지문 해시는 있으면 추가 바인딩(더 강함).
        if not bind_password or len(str(bind_password)) < 4:
            return {"ok": False, "error": "bind_password_required"}
        model = str(bind_model or "")[:64].strip()
        result = self.pair_new(relay_url, rendezvous_url,
                               ttl_seconds=EMBEDDED_PAIRING_TTL,
                               device_fp_hash=fp or None,
                               bind_password=str(bind_password),
                               bind_model=model or None)
        link = result.get("pairing_link")
        if not link:
            return {"ok": False,
                    "error": result.get("pairing_link_error")
                    or "pairing_link_missing"}
        try:
            # 비번 해시는 APK에 넣지 않는다(추출해 그대로 보내는 우회 방지).
            # 솔트·모델만 심고, 비번은 첫 실행 입력값을 릴레이가 검증한다.
            with self.store.lock:
                salt = self.store.data["pairs"][result["pair_id"]].get(
                    "bind_salt")
            embedded = json.dumps(
                {"v": 1, "link": link, "device_fp": fp or None,
                 "model": model or None, "bind_salt": salt},
                separators=(",", ":"))
            personalized = personalize_apk_bytes(apk, embedded)
        except Exception as exc:
            return {"ok": False, "error": "personalize_failed:"
                    + type(exc).__name__}
        version = str(payload.get("apk_version") or "latest")
        out = {"ok": True,
                "filename": "nyangson-%s-personalized.apk" % version,
                "apk_version": version,
                "expires_at": result["expires_at"],
                "expires_in": result["expires_in"],
                "apk_base64": base64.b64encode(personalized).decode("ascii")}
        if include_muse_token:
            out["muse_token"] = result.get("muse_token")
            out["pair_id"] = result.get("pair_id")
        return out


    def pc_exe_personalized(self, network_mode=None,
                            bound_peer_ips=None, bound_label="",
                            fetch=None, manifest_url=None, exe_path=None):
        """공식 냥손PC exe에 출발지 바인딩+네트워크 설정을 심어 돌려준다.

        네트워크는 직접 HTTPS 8989(출발지 서명+토큰), allow_lan=False 고정이다.
        고르는 메뉴가 없고, network_mode="lan" 요청도 거부한다. 최초 설치
        비밀번호는 없으며, 첫 실행 토큰을 관제판에 한 번 등록한다. 공식
        exe는 서명 MANIFEST의 pc_exe_url·pc_exe_sha256 검증을 통과한
        것만 쓴다(exe_path는 로컬 개발·테스트용 명시 경로).
        """
        mode = str(network_mode or "tailscale").strip().lower()
        if mode == "lan":
            return {"ok": False, "error": "lan_not_allowed_tailscale_only"}
        if mode != "tailscale":
            return {"ok": False, "error": "bad_network_mode"}
        try:
            bound = normalize_bound_peer_ips(bound_peer_ips)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not bound:
            # 입력 메뉴 없음: 소유자 Muse 주소로 자동 고정한다.
            bound = _owner_bound_peer_ips()
            if bound and not bound_label:
                bound_label = "owner"
        pc_host = _pc_fixed_host()
        if pc_host:
            _remember_pc_host(pc_host)
        if not bound:
            return {"ok": False, "error": "owner_tailnet_ip_unknown",
                    "message": "소유자 Muse 테일넷 주소를 몰라 발급을 멈췄어요. 바인딩 없는 exe는 내보내지 않아요."}
        if bound and mode == "lan":
            return {"ok": False, "error": "bound_requires_tailscale"}
        version = "latest"
        if exe_path:
            try:
                with open(exe_path, "rb") as f:
                    exe = f.read(32 * 1024 * 1024 + 1)
            except Exception as exc:
                return {"ok": False,
                        "error": "pc_exe_read_failed:" + type(exc).__name__}
        else:
            fetch = fetch or _fetch_bytes
            manifest_url = manifest_url or UPDATE_MANIFEST_URL
            try:
                manifest = _fetch_manifest_json(fetch, manifest_url)
            except Exception as exc:
                return {"ok": False, "error": "manifest_fetch_failed:"
                        + type(exc).__name__}
            payload = verify_manifest_signature(manifest)
            if payload is None:
                return {"ok": False, "error": "manifest_signature_invalid"}
            # 비밀번호 없는 오버레이는 새 PC 빌드만 읽는다. 옛 exe에 심으면
            # 오버레이가 무시돼 출발지 바인딩이 조용히 풀리므로, 새 릴리스
            # 전까지 발급을 막는다(거짓 성공·바인딩 약화 금지).
            pc_ver = str(payload.get("pc_exe_version") or "")
            try:
                pc_ver_tuple = tuple(int(x) for x in pc_ver.split("."))
            except Exception:
                pc_ver_tuple = ()
            if pc_ver_tuple < (0, 4, 4):
                local = _pc_exe_local_base()
                if local is None:
                    return {"ok": False,
                            "error": "pc_exe_passwordless_release_pending",
                            "pc_exe_version": pc_ver or None}
                if local is False:
                    return {"ok": False,
                            "error": "pc_exe_local_base_hash_mismatch",
                            "pc_exe_version": pc_ver or None}
                exe = local
                version = PC_EXE_LOCAL_BASE_VERSION
                personalized, overlay = personalize_pc_exe_bytes(
                    exe, mode, bound_peer_ips=bound,
                    bound_label=bound_label, pc_host=pc_host)
                return {"ok": True,
                        "filename": "pc-nyangson-%s-personalized.exe"
                        % version,
                        "pc_exe_version": version,
                        "network_mode": mode,
                        "allow_lan": False,
                        "owner_only": bool(bound),
                        "bound_peer_ips": bound,
                        "pc_host": pc_host or None,
                        "bound_label": str(bound_label or "")[:64],
                        "expires_at": overlay["expires_at"],
                        "expires_in": max(
                            0, overlay["expires_at"] - _now()),
                        "sha256": hashlib.sha256(
                            personalized).hexdigest(),
                        "source": "local_base",
                        "exe_base64": base64.b64encode(
                            personalized).decode("ascii")}
            exe_url = urljoin(manifest_url,
                              str(payload.get("pc_exe_url") or ""))
            want = str(payload.get("pc_exe_sha256") or "").lower()
            if not SelfUpdater._url_allowed(exe_url, manifest_url) \
                    or not re.fullmatch(r"[0-9a-f]{64}", want):
                return {"ok": False, "error": "manifest_pc_exe_missing"}
            try:
                exe = fetch(exe_url, 32 * 1024 * 1024)
            except Exception as exc:
                return {"ok": False, "error": "pc_exe_fetch_failed:"
                        + type(exc).__name__}
            if hashlib.sha256(exe).hexdigest() != want:
                return {"ok": False, "error": "pc_exe_hash_mismatch"}
            version = str(payload.get("pc_exe_version") or "latest")
        if len(exe) > 32 * 1024 * 1024 or not exe.startswith(b"MZ"):
            return {"ok": False, "error": "pc_exe_invalid"}
        try:
            personalized, overlay = personalize_pc_exe_bytes(
                exe, mode,
                bound_peer_ips=bound, bound_label=bound_label,
                pc_host=pc_host)
        except Exception as exc:
            return {"ok": False,
                    "error": "personalize_failed:" + type(exc).__name__}
        return {"ok": True,
                "filename": "pc-nyangson-%s-personalized.exe" % version,
                "pc_exe_version": version,
                "network_mode": mode,
                "allow_lan": mode == "lan" and not bound,
                "owner_only": bool(bound),
                "bound_peer_ips": bound,
                "pc_host": pc_host or None,
                "bound_label": str(bound_label or "")[:64],
                "expires_at": overlay["expires_at"],
                "expires_in": max(0, overlay["expires_at"] - _now()),
                "sha256": hashlib.sha256(personalized).hexdigest(),
                "exe_base64": base64.b64encode(personalized).decode("ascii")}

    def _claim_rate_limited(self, client_ip):
        now = _now()
        fails = [t for t in self._claim_failures.get(client_ip, [])
                 if now - t < self.claim_window]
        self._claim_failures[client_ip] = fails
        return len(fails) >= self.claim_max_failures

    def _claim_failed(self, client_ip):
        self._claim_failures.setdefault(client_ip, []).append(_now())

    def pair_claim(self, code, device, client_ip="unknown", apk_version=None,
                   e2e_claim=False, device_fp_hash=None, bind_password=None,
                   device_model=None):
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
                if pair.get("bind_pw_hash"):
                    proof = _hash(pair.get("bind_salt", "") + "|"
                                  + str(bind_password or ""))
                    if not hmac.compare_digest(pair["bind_pw_hash"], proof):
                        self._claim_failed(client_ip)
                        return None, (403, "bind_password_mismatch")
                bound_model = str(pair.get("bind_model") or "").strip()
                if bound_model and bound_model.lower() != str(
                        device_model or "").strip().lower():
                    # 모델 바인딩: 앱 로컬 검사만으로는 직접 claim 호출을
                    # 막지 못하므로 릴레이가 최종 검사한다. 코드 소모 없음.
                    self._claim_failed(client_ip)
                    return None, (403, "bind_model_mismatch")
                bound_fp = pair.get("device_fp_hash")
                if bound_fp and not hmac.compare_digest(
                        bound_fp, str(device_fp_hash or "").lower()):
                    # 다른 폰에서 유출 APK로 인증 시도: 코드 소모 없이 거부.
                    self._claim_failed(client_ip)
                    return None, (403, "device_mismatch")
                pairing_secret_hash = pair.get("pairing_secret_hash")
                if e2e_claim and not pairing_secret_hash:
                    # 평문 폴백 금지: 옛 페어링은 새 코드로 다시 발급한다.
                    return None, (400, "e2e_claim_unavailable")
                device_token = secrets.token_urlsafe(32)
                pair["code_used"] = True
                pair["device_token_hash"] = _hash(device_token)
                pair["device"] = str(device)[:128]
                pair["claimed_at"] = _now()
                pair["last_seen_at"] = pair["claimed_at"]
                self.store.data["last_pair_claimed_at"] = pair["claimed_at"]
                # 일회성 비밀 해시는 claim 뒤 남기지 않는다.
                pair.pop("pairing_secret_hash", None)
                if apk_version:
                    pair["apk_version"] = str(apk_version)[:32]
                self.store.save_locked()
                self._claim_failures.pop(client_ip, None)
                claimed = {"pair_id": pair["pair_id"],
                           "device_token": device_token,
                           "device": pair["device"],
                           # v3 비콘 비밀: claim 때 폰에 한 번 전달한다.
                           # 옛 페어링(pair_new 때 secret 없음)도 여기서 보장.
                           "rendezvous_secret":
                               self._ensure_rendezvous_secret_locked(
                                   pair["pair_id"]),
                           "rendezvous_url": pair.get("rendezvous_url")}
                break
            else:
                claimed = None
        if claimed is None:
            self._claim_failed(client_ip)
            return None, (404, "code_not_found")
        # 비콘 칸이 아직 없으면 지금 만들고(실패해도 claim은 성공),
        # 공개 주소를 알면 첫 비콘을 백그라운드로 송출한다.
        if self.board and not claimed["rendezvous_url"]:
            if self._ensure_board_account(claimed["pair_id"]):
                with self.store.lock:
                    claimed["rendezvous_url"] = (
                        self.store.data["pairs"][claimed["pair_id"]]
                        .get("rendezvous_url"))
        public = (os.environ.get("RELAY_PUBLIC_URL") or "").strip().rstrip("/")
        if public:
            self._board_publish_async(claimed["pair_id"], public)
        if e2e_claim:
            # 키 재료는 저장했던 해시 원본 바이트다(폰은 s에서 계산).
            envelope = e2e_encrypt_envelope(
                claimed["pair_id"], bytes.fromhex(pairing_secret_hash),
                claimed, "claim", include_pair_id=True)
            return envelope, None
        return claimed, None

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

        Key: v3 when the pair has a rendezvous_secret (kept only in the
        separate secrets file, delivered to the phone at claim/hello):
        sig_key = SHA-256(secret + "nyangson-rendezvous-v3-sig"), message
        prefixed "nyangson-rendezvous-v3". Leaking relay_data.json alone
        then cannot forge a pointer. Legacy pairs without a secret keep
        v1 (key = SHA-256(device_token) raw bytes) until the phone picks
        up the secret via hello. Anyone who can merely write the public
        pointer file cannot forge a signature and redirect the phone
        (which would leak the device token to a fake relay). seq is
        monotonic per pair so an old pointer cannot be replayed.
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
            seq = self._next_seq(pair)
            issued_at = int(_now())
            secret = self._rendezvous_secret_locked(pair["pair_id"])
            if secret:
                version, prefix = 3, "nyangson-rendezvous-v3"
                sig_key = hashlib.sha256(
                    bytes.fromhex(secret)
                    + b"nyangson-rendezvous-v3-sig").digest()
            else:
                version, prefix = 1, "nyangson-rendezvous-v1"
                sig_key = bytes.fromhex(pair["device_token_hash"])
            message = "%s\n%s\n%s\n%d\n%d" % (
                prefix, pair["pair_id"], public, seq, issued_at)
            sig = hmac.new(sig_key, message.encode("utf-8"),
                           hashlib.sha256).hexdigest()
            self.store.save_locked()
            pointer = {"v": version, "pair_id": pair["pair_id"],
                       "relay_url": public, "seq": seq,
                       "issued_at": issued_at, "sig": sig}
            target_pair = pair["pair_id"]
        # 주소 변경 신호: 비콘 저장소에도 같은 seq로 비콘을 함께 송출한다.
        # 반환값은 기존 도구(파일 송출) 호환용 평문 포인터 그대로 둔다.
        if self.board:
            pointer["board"] = self.publish_board_pointer(
                target_pair, public, seq=seq, issued_at=issued_at)
        self._pc_relay_push_async(public, reason="rendezvous_pointer")
        return pointer, None

    # ---- tasks --------------------------------------------------------
    @classmethod
    def _unknown_action_check(cls, action, payload):
        """모르는 새 액션의 최소 가드. 이름 정책 + 위험 payload 차단.

        실제 실행 가능 여부와 액션별 검증은 폰(APK)이 최종 판정한다.
        릴레이는 셸/코드 키, 비밀번호 칸, 위험 라벨, 차단 스킴 URI처럼
        액션 종류와 무관하게 위험한 입력만 여기서 막는다.
        """
        if not forwardable_action(action):
            return "action_not_allowed_stage1"
        if payload.get("is_password"):
            return "danger_blocked_password_field"
        if any(k in payload for k in ("command", "cmd", "script", "code",
                                      "shell")):
            return "danger_blocked_code_payload"
        label = " ".join(str(payload.get(k, "")) for k in
                         ("label", "text", "target", "content_description",
                          "hint", "query"))
        if any(w in label.lower() for w in DANGER_WORDS):
            return "danger_blocked"
        for k in ("uri", "url"):
            uri = str(payload.get(k, "") or "")
            if uri and ":" in uri:
                scheme = uri.split(":", 1)[0].lower()
                if scheme in BLOCKED_SCHEMES:
                    return "danger_blocked_scheme"
        return None

    @classmethod
    def _danger_check(cls, action, payload):
        if action not in ALLOWED_ACTIONS and action != "checkpoint":
            return cls._unknown_action_check(action, payload)
        if action == "batch":
            steps = payload.get("steps")
            if not isinstance(steps, list) or not steps:
                return "batch_needs_steps"
            if len(steps) > 50:
                return "batch_too_many_steps"
            if sum(1 for st in steps if isinstance(st, dict)
                   and st.get("action") == "snapshot") > 2:
                return "batch_too_many_snapshots"
            if sum(1 for st in steps if isinstance(st, dict)
                   and st.get("action") == "screenshot") > 1:
                return "batch_too_many_screenshots"
            if sum(1 for st in steps if isinstance(st, dict)
                   and st.get("action") == "audio_listen") > 1:
                return "batch_too_many_audio_listen"
            if sum(1 for st in steps if isinstance(st, dict)
                   and st.get("action") == "camera_capture") > 1:
                return "batch_too_many_camera_capture"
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
        # expect 분기 단계도 같은 위험 가드를 통과해야 한다.
        branches = payload.get("expect_branches")
        if isinstance(branches, list):
            for b in branches:
                if not isinstance(b, dict):
                    return "bad_expect_branches"
                for st in b.get("steps") or []:
                    if not isinstance(st, dict):
                        return "bad_expect_branches"
                    err = cls._danger_check(
                        str(st.get("action", "")),
                        st.get("payload") or {})
                    if err:
                        return err
        if action == "tap":
            text = " ".join(str(payload.get(k, "")) for k in
                            ("label", "text", "target", "content_description"))
            if payload.get("is_password"):
                return "danger_blocked_password_field"
            if any(w in text.lower() for w in DANGER_WORDS):
                return "danger_blocked"
            _perm_label = ""
            for k in ("label", "text", "target", "content_description"):
                if str(payload.get(k, "")).strip():
                    _perm_label = str(payload[k]).strip()
                    break
            if _perm_label.lower() in PERMISSION_ONLY_THIS_TIME_LABELS:
                return "permission_only_this_time_forbidden"
            if payload.get("user_approved_allow"):
                # 옛 호환 표시는 시스템 권한 창 허용 라벨 정확 일치
                # 탭에만 붙을 수 있다. 좌표 탭이나 다른 라벨에 붙이면
                # 가드 우회 스위치가 되므로 거부한다.
                label = ""
                for k in ("label", "text", "target", "content_description"):
                    if str(payload.get(k, "")).strip():
                        label = str(payload[k]).strip()
                        break
                if label.lower() not in PERMISSION_ALLOW_LABELS \
                        or payload.get("x") is not None \
                        or payload.get("y") is not None:
                    return "user_approved_allow_bad_label"
            # 좌표 탭(x/y)은 화면 문맥(screen_text)이 위험하면 거부.
            if payload.get("x") is not None or payload.get("y") is not None:
                ctx = str(payload.get("screen_text", "")).lower()
                if any(w in ctx for w in DANGER_WORDS):
                    return "danger_blocked_screen_context"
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
        elif action in ("tap_best", "scroll_find_tap", "scroll_find",
                        "scroll_find_toggle"):
            query = " ".join(str(payload.get(k, "")) for k in
                             ("query", "label", "text", "target"))
            if not query.strip():
                return "tap_best_needs_query"
            if any(w in query.lower() for w in DANGER_WORDS):
                return "danger_blocked"
            try:
                max_scrolls = int(payload.get("max_scrolls", 60))
            except (TypeError, ValueError):
                return "bad_max_scrolls"
            if not 0 <= max_scrolls <= 120:
                return "bad_max_scrolls"
            if str(payload.get("direction", "down")).lower() not in (
                    "down", "up", "left", "right"):
                return "bad_direction"
            if str(payload.get("mode", "")).lower() not in (
                    "", "tap", "locate", "toggle"):
                return "bad_mode"
            if str(payload.get("state",
                               payload.get("desired_state", ""))).lower() not in (
                    "", "on", "off"):
                return "bad_state"
        elif action == "wait_package":
            pkg = str(payload.get("package") or payload.get("pkg")
                      or payload.get("target_package") or "")
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+", pkg):
                return "bad_package"
        elif action == "snapshot":
            if str(payload.get("mode", "full")) not in (
                    "full", "compact", "touchable", "diff", "summary", "menu"):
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
            if scheme in BLOCKED_SCHEMES or scheme not in ALLOWED_LINK_SCHEMES:
                return "danger_blocked_scheme"
        elif action in ("volume_set", "brightness_set"):
            try:
                pct = int(payload.get("percent"))
            except (TypeError, ValueError):
                return "bad_percent"
            if not 0 <= pct <= 100:
                return "bad_percent"
        elif action == "screen_timeout_set":
            try:
                sec = int(payload.get("seconds"))
            except (TypeError, ValueError):
                return "bad_screen_timeout_seconds"
            if not 15 <= sec <= 1800:
                return "bad_screen_timeout_seconds"
        elif action == "settings_open":
            if str(payload.get("screen", "")) not in (
                    "wifi", "bluetooth", "display", "sound", "location",
                    "airplane", "data", "hotspot", "battery", "apps",
                    "accessibility", "date", "language", "nfc"):
                return "settings_screen_not_allowed"
        elif action == "youtube_play":
            if not any(str(payload.get(k, "")).strip() for k in ("query", "url", "video_id")):
                return "youtube_needs_query_or_url"
            if len(str(payload.get("query", ""))) > 200:
                return "bad_query"
        elif action == "notify":
            if not str(payload.get("text", "")).strip():
                return "notify_needs_text"
        elif action == "screenshot":
            try:
                max_width = int(payload.get("max_width", 720))
                quality = int(payload.get("quality", 70))
            except (TypeError, ValueError):
                return "bad_screenshot_params"
            if not 320 <= max_width <= 1440 or not 40 <= quality <= 90:
                return "bad_screenshot_params"
            bounds = payload.get("bounds")
            if bounds is not None and not (
                    isinstance(bounds, list) and len(bounds) == 4
                    and all(isinstance(v, int) and 0 <= v <= 10000
                            for v in bounds)
                    and bounds[2] > bounds[0] and bounds[3] > bounds[1]):
                return "bad_crop_bounds"
        elif action == "audio_play":
            text = str(payload.get("text", "") or "").strip()
            b64 = str(payload.get("audio_base64", "") or "").strip()
            if bool(text) == bool(b64):
                return "audio_play_needs_text_or_audio_base64"
            if len(text) > 1000 or len(b64) > 4_200_000:
                return "audio_play_too_large"
            if str(payload.get("format", "mp3")).lower() not in (
                    "mp3", "m4a", "wav", "ogg", "aac", "flac"):
                return "bad_audio_format"
            if b64:
                import base64 as _b64
                try:
                    if len(_b64.b64decode(b64, validate=True)) > 3 * 1024 * 1024:
                        return "audio_play_too_large"
                except Exception:
                    return "bad_audio_base64"
        elif action == "audio_listen":
            try:
                duration = int(payload.get("duration_ms", 5000))
                sample_rate = int(payload.get("sample_rate", 16000))
            except (TypeError, ValueError):
                return "bad_audio_listen_params"
            if not 1000 <= duration <= 30_000 or sample_rate not in (
                    8000, 16000, 44100, 48000):
                return "bad_audio_listen_params"
        elif action == "camera_capture":
            try:
                max_width = int(payload.get("max_width", 1280))
                quality = int(payload.get("quality", 80))
            except (TypeError, ValueError):
                return "bad_camera_capture_params"
            if str(payload.get("facing", "back")).lower() not in ("back", "front") \
                    or not 320 <= max_width <= 1920 or not 40 <= quality <= 90:
                return "bad_camera_capture_params"
        elif action == "exception_resolve":
            try:
                rounds = int(payload.get("max_rounds", 3))
            except (TypeError, ValueError):
                return "bad_max_rounds"
            if not 1 <= rounds <= 3:
                return "bad_max_rounds"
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
        elif action == "adb_batch":
            cmds = payload.get("commands")
            if not isinstance(cmds, list) or not 1 <= len(cmds) <= 50:
                return "adb_batch_commands_1_to_50"
            for c in cmds:
                if not cls._adb_shell_allowed(str(c)):
                    return "adb_shell_not_allowed"
        elif action == "adb_one_cue":
            ops = payload.get("ops")
            if not isinstance(ops, list) or not 1 <= len(ops) <= 30:
                return "adb_one_cue_ops_1_to_30"
            for op in ops:
                if not isinstance(op, dict) or op.get("op") not in (
                        "open_app", "sleep", "tap_xy", "keyevent", "type_text",
                        "tap_text", "tap_text_optional", "wait_text",
                        "sheet_finish", "cart_badge"):
                    return "bad_one_cue_op"
                txt = str(op.get("text", ""))
                if any(d in txt for d in ("결제", "주문하기", "구매하기",
                                           "바로구매", "삭제", "송금", "비밀번호")):
                    return "danger_label"
        elif action in ("file_list", "file_read", "file_write", "file_mkdir",
                        "file_rename", "file_delete", "file_stat"):
            return cls._file_check(action, payload)
        elif action == "program_run":
            compiled, err = compile_program(payload.get("program"))
            if err:
                return err
            # 위치 통일: program 루트가 정식, task payload는 옛 형태
            # fallback(있으면 payload 우선). compile_program이 루트
            # 값을 이미 검증·보존했으므로 여기선 유효값만 본다.
            eff_resume = payload.get("resume_auto",
                                     compiled.get("resume_auto"))
            if eff_resume is not None and not isinstance(eff_resume, bool):
                return "bad_resume_auto"
            eff_start = payload.get("start_at_step",
                                    compiled.get("start_at_step"))
            if eff_start is not None:
                start_val = eff_start
                if isinstance(start_val, bool):
                    return "bad_start_at_step"
                if isinstance(start_val, int):
                    if not 0 <= start_val < len(compiled["steps"]):
                        return "bad_start_at_step"
                elif isinstance(start_val, str):
                    sv = start_val.strip()
                    if not sv or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", sv):
                        return "bad_start_at_step"
                    ids = {s.get("step_id", "") for s in compiled["steps"] if s.get("step_id")}
                    if sv not in ids:
                        return "bad_start_at_step"
                else:
                    return "bad_start_at_step"
            for st in compiled["steps"]:
                err = cls._danger_check(st["action"], st["payload"])
                if err:
                    return err
            return None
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
        r"^uiautomator dump /sdcard/nyangson_dump\.xml$",
        r"^cat /sdcard/nyangson_dump\.xml$",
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

    FILE_ALLOWED_EXT = frozenset(
        "txt md py js ts java kt c h cpp hpp json xml html htm css sh log "
        "csv tsv yaml yml toml ini cfg conf properties gradle sql r go rs "
        "php rb pl lua srt vtt".split())
    FILE_SENSITIVE = ("password", "passwd", "secret", "token", "credential",
                      "private", "id_rsa", "id_ed25519", "keystore", ".env",
                      "auth", "cookie", "session", "wallet", "seed",
                      "mnemonic", "recovery", "비밀번호", "인증서",
                      "공인인증", "복구키", "시드")
    FILE_MAX_READ = 128 * 1024

    @classmethod
    def _file_check(cls, action, payload):
        """파일 읽기 검증. APK FileAccess와 같은 규칙을 릴레이에서도 건다."""
        path = str(payload.get("path", "") or "").strip()
        if action != "file_list" and not path:
            return "file_path_required"
        if len(path) > 512:
            return "file_path_too_long"
        if path.startswith(("/", "\\")) or "\\" in path or "\0" in path \
                or re.match(r"^[A-Za-z]:", path) or "://" in path:
            return "file_path_escape_blocked"
        parts = [x for x in path.split("/") if x not in ("", ".")]
        if ".." in parts:
            return "file_path_escape_blocked"
        if len(parts) > 5:
            return "file_path_too_deep"
        if action in ("file_read", "file_write", "file_delete"):
            name = parts[-1] if parts else ""
            lower = name.lower()
            if any(w in lower for w in cls.FILE_SENSITIVE):
                return "file_sensitive_name_blocked"
            ext = name.rsplit(".", 1)[-1].lower() if "." in name[1:] else ""
            if ext not in cls.FILE_ALLOWED_EXT:
                return "file_extension_not_allowed"
            if action == "file_write":
                text = payload.get("text", "")
                if not isinstance(text, str) or "\0" in text:
                    return "file_binary_blocked"
                if len(text.encode("utf-8")) > cls.FILE_MAX_READ:
                    return "file_write_too_large"
                return None
            if action == "file_delete":
                return None
            try:
                offset = int(payload.get("offset", 0))
                max_bytes = int(payload.get("max_bytes", 65536))
            except (TypeError, ValueError):
                return "bad_file_range"
            if offset < 0 or not 1 <= max_bytes <= cls.FILE_MAX_READ:
                return "bad_file_range"
        if action == "file_mkdir":
            name = parts[-1].lower() if parts else ""
            if any(w in name for w in cls.FILE_SENSITIVE):
                return "file_sensitive_name_blocked"
        if action == "file_rename":
            new_name = str(payload.get("new_name", "") or "").strip()
            if not new_name or "/" in new_name or "\\" in new_name \
                    or new_name in (".", ".."):
                return "bad_file_new_name"
            lower = new_name.lower()
            if any(w in lower for w in cls.FILE_SENSITIVE):
                return "file_sensitive_name_blocked"
            ext = new_name.rsplit(".", 1)[-1].lower() \
                if "." in new_name[1:] else ""
            # 폴더 이름 바꾸기(확장자 없음)는 허용, 파일은 허용 확장자만.
            if ext and ext not in cls.FILE_ALLOWED_EXT:
                return "file_extension_not_allowed"
        return None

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
        if steps is None and routine.get("program") is not None:
            compiled, err = compile_program(routine.get("program"),
                                            max_steps=20)
            if err:
                return err
            steps = compiled["steps"]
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
        if action == "batch":
            payload, _berr = normalize_batch_payload(payload)
            if _berr:
                return None, (403 if _berr == "nested_batch_not_allowed"
                              else 400, _berr)
        danger = self._danger_check(action, payload)
        if not danger and action == "program_run":
            compiled, _err = compile_program(payload.get("program"))
            # 눈감고 귀열고: 정상 경로에서는 화면을 보내지 않는다.
            # observe를 명시했을 때만 관찰을 싣고, 예외는 checkpoint가 맡는다.
            new_payload = {"program": compiled, "steps": compiled["steps"],
                           "program_id": compiled["id"],
                           "observe": payload.get("observe", "none")}
            # 폰은 task payload 위치에서 읽는다. program 루트 정식
            # 위치 값을 여기로 정규화해 싣는다(payload 명시가 우선).
            eff_start = payload.get("start_at_step",
                                    compiled.get("start_at_step"))
            if eff_start is not None:
                new_payload["start_at_step"] = eff_start
            eff_resume = payload.get("resume_auto",
                                     compiled.get("resume_auto"))
            if isinstance(eff_resume, bool):
                new_payload["resume_auto"] = eff_resume
            payload = new_payload
        if not danger and action == "routine_create":
            routine = (payload.get("routine") or {})
            if routine.get("steps") is None and routine.get("program") is not None:
                compiled, _err = compile_program(routine.get("program"),
                                                 max_steps=20)
                routine = dict(routine, steps=compiled["steps"])
                routine.pop("program", None)
                payload = dict(payload, routine=routine)
        if danger:
            status = 400 if danger.startswith((
                "value_", "bad_", "batch_needs", "batch_too", "batch_step",
                "wait_text_needs", "payload_must")) else 403
            return None, (status, danger)
        # observe 없음/null은 기본값이다. 폰에 observe:null을 실어 보내면
        # APK optString이 문자열 "null"로 읽어 bad_observe: null로 죽었다
        # (미디어 액션 실측). 값이 있으면 여기서 먼저 검증한다.
        observe = body.get("observe") or payload.get("observe")
        if observe is not None and observe not in OBSERVE_MODES:
            return None, (400, "bad_observe: %s" % observe)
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
                "observe": observe,
                # 폰이 이 목록으로 다시 막지 않게, 요청 액션과 단계
                # 액션을 아는 카탈로그에 합쳐 보낸다(새 액션 포함).
                "allowed_actions": sorted(
                    ALLOWED_ACTIONS | {action} | {
                        str(st.get("action", ""))
                        for st in (payload.get("steps") or [])
                        if isinstance(st, dict)}),
                "idempotency_key": idem,
                "status": "queued",
                "result": None,
                "created_at": _now(),
                "expires_at": _now() + ttl,
                "delivered_at": None,
                "completed_at": None,
            }
            self.store.data["tasks"][task["id"]] = task
            # 끝난 작업이 무한히 쌓이면 저장 파일이 커져 모든 큐 전이가
            # 느려진다. 종료 상태 오래된 것부터 200개까지만 남긴다.
            terminal = [t for t in self.store.data["tasks"].values()
                        if t.get("status") in ("done", "failed", "expired")]
            if len(terminal) > 200:
                terminal.sort(key=lambda t: t.get("created_at", 0))
                for old in terminal[:-200]:
                    self.store.data["tasks"].pop(old["id"], None)
            self.store.save_locked(backup=False)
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
                    self.store.save_locked(backup=False)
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
            # snapshot 등 화면 내용은 저장 전에 마스킹한다.
            task["result"] = mask_sensitive(body.get("result"))
            task["completed_at"] = _now()
            self.store.save_locked(backup=False)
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
                    # 결과는 첫 조회에서 지우지 않는다: 관제 UI와 Muse가
                    # 같은 task를 각각 읽으면 두 번째 독자가 빈 결과를 받아
                    # control-result가 안 돌아온 것처럼 보였다(2026-12-25).
                    # 삭제는 result_ttl 뒤 _purge_old_results_locked가 한다.
                    public = self._public(task)
                    self.store.save_locked()
                    return public, None
                left = deadline - _now()
                if left <= 0:
                    self.store.save_locked()
                    return self._public(task), None
                self.store.cond.wait(left)

    @staticmethod
    def _public(task):
        public = {k: task.get(k) for k in (
            "id", "action", "payload", "target_package", "observe",
            "allowed_actions",
            "idempotency_key", "status", "result", "result_purged", "created_at",
            "expires_at", "delivered_at", "completed_at")}
        # null 필드는 폰으로 보내지 않는다. APK optString이 명시적 null을
        # 문자열 "null"로 읽는 함정(bad_observe: null) 차단.
        for key in ("target_package", "observe"):
            if public.get(key) is None:
                public.pop(key, None)
        return public

    # ---- checkpoints (routine brain intervention) ----------------------
    def checkpoint_create(self, pair, body):
        question = str(body.get("question", ""))[:500]
        cp = {"id": uuid.uuid4().hex, "pair_id": pair["pair_id"],
              "routine_id": str(body.get("routine_id", ""))[:64],
              "question": mask_sensitive(question),
              "snapshot": mask_sensitive(body.get("snapshot")),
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
                step_action = str(st.get("action", "")) if isinstance(st, dict) else ""
                if not isinstance(st, dict) or (
                        step_action not in ROUTINE_STEP_ACTIONS - {"checkpoint"}
                        and (step_action in KNOWN_ACTIONS
                             or not forwardable_action(step_action))):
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
            fp = str(body.get("device_fp_hash") or "").lower()
            if re.fullmatch(r"[0-9a-f]{64}", fp):
                pair["device_fp_hash"] = fp
            protocol = str(body.get("protocol_version") or "")[:16].strip()
            if protocol:
                pair["protocol_version"] = protocol
            self._seen_saved_at[pair["pair_id"]] = now
            self.store.save_locked()
            # v3 비밀 마이그레이션 전달: 폰이 명시로 원할 때만
            # (want_rendezvous_secret=true) 응답에 싣는다. 옛 페어링은
            # 이때 secret을 만들어 전달하고, 이후 비콘은 v3로 나간다.
            # 원하지 않는 hello 응답에는 절대 포함하지 않는다.
            rendezvous_secret = None
            if body.get("want_rendezvous_secret") is True:
                rendezvous_secret = self._ensure_rendezvous_secret_locked(
                    pair["pair_id"])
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
                "device_fp_hash": pair.get("device_fp_hash"),
                "rendezvous_url": pair.get("rendezvous_url"),
                "board_published_at": pair.get("board_published_at"),
            }
            pair_id = pair["pair_id"]
        # 기존 페어링 마이그레이션: 비콘 칸이 없거나 비콘이 낡았으면
        # 백그라운드로 만들고/재송출한다. 폰은 아래 rendezvous_url을
        # 저장해 다음 주소 변경부터 스스로 갈아탄다.
        public = (os.environ.get("RELAY_PUBLIC_URL") or "").strip().rstrip("/")
        if public:
            self._board_publish_async(pair_id, public)
        result = {"ok": True, "relay_version": VERSION,
                  "rendezvous_url": device_state["rendezvous_url"],
                  "space_version": BLUEPRINT_VERSION,
                  "protocol_version": PROTOCOL_VERSION,
                  "checked_at": now, "device": device_state}
        if rendezvous_secret:
            result["rendezvous_secret"] = rendezvous_secret
        return result

    def _devices_locked(self):
        now = _now()
        # 폰 워커는 단일 스레드라 긴 작업 실행 중에는 폴링/hello가 멈춘다.
        # 전달된(delivered) 작업이 만료 전이면 손이 일하는 중이므로
        # last_seen이 90초를 넘겨도 온라인(작업 중)으로 판정한다.
        busy_since = {}
        for task in self.store.data.get("tasks", {}).values():
            if task.get("status") == "delivered" \
                    and now <= task.get("expires_at", 0):
                at = task.get("delivered_at") or task.get("created_at") or now
                pid = task.get("pair_id")
                busy_since[pid] = min(busy_since.get(pid, at), at)
        for cp in self.store.data.get("checkpoints", {}).values():
            if cp.get("status") == "pending":
                at = cp.get("created_at") or now
                if now - at <= 600:
                    pid = cp.get("pair_id")
                    busy_since[pid] = min(busy_since.get(pid, at), at)
        devices = []
        for pair in self.store.data["pairs"].values():
            if not pair.get("device_token_hash"):
                continue
            seen = pair.get("last_seen_at")
            busy = busy_since.get(pair.get("pair_id"))
            activity = max([t for t in (seen, busy) if t] or [0]) or None
            devices.append({
                "device": pair.get("device"),
                "claimed_at": pair.get("claimed_at"),
                "last_seen_at": seen,
                "last_activity_at": activity,
                "busy": busy is not None,
                "busy_since": busy,
                "online": bool(busy is not None
                               or (seen and now - seen <= self.ONLINE_WINDOW)),
                "apk_version": pair.get("apk_version"),
                "version_code": pair.get("version_code"),
                "accessibility_enabled": pair.get("accessibility_enabled"),
                "battery_exempt": pair.get("battery_exempt"),
                "desired_on": pair.get("desired_on"),
                "service_running": pair.get("service_running"),
                "hello_at": pair.get("hello_at"),
                "device_fp_hash": pair.get("device_fp_hash"),
                "rendezvous_url": pair.get("rendezvous_url"),
                "board_published_at": pair.get("board_published_at"),
            })
        devices.sort(key=lambda d: d["last_activity_at"] or 0, reverse=True)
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
            self._secrets.pop(pid, None)  # 비밀 파일에도 잔재를 남기지 않는다
        if dead:
            self._save_secrets_locked()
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

    def _device_summary_locked(self, counts=None):
        devices = self._devices_locked()
        latest = devices[0] if devices else {}
        if counts is None:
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
            "last_activity_at": latest.get("last_activity_at"),
            "busy": bool(latest.get("busy")),
            "busy_since": latest.get("busy_since"),
            "hello_at": latest.get("hello_at"),
            # 관제에서 키 심어진 APK 대상 폰 선택용. 기기 지문 해시
            # 전체는 상태로 내보내지 않는다(릴레이가 이름으로 찾는다).
            "devices": [{"device": d.get("device"),
                         "online": d.get("online")}
                        for d in devices if d.get("device")],
        }

    # ---- pairing revoke / rotate / list / cleanup ---------------------
    def _delete_pair_locked(self, pair_id):
        if pair_id not in self.store.data["pairs"]:
            return False
        del self.store.data["pairs"][pair_id]
        self._secrets.pop(pair_id, None)
        self._seen_saved_at.pop(pair_id, None)
        self._board_attempt_at.pop(pair_id, None)
        for tid in [tid for tid, t in self.store.data["tasks"].items()
                    if t.get("pair_id") == pair_id]:
            del self.store.data["tasks"][tid]
        for cid in [cid for cid, c in
                    self.store.data.get("checkpoints", {}).items()
                    if c.get("pair_id") == pair_id]:
            del self.store.data["checkpoints"][cid]
        return True

    def pair_revoke(self, pair_id):
        """페어링·비밀·대기 작업·체크포인트를 전부 삭제한다."""
        with self.store.lock:
            if not self._delete_pair_locked(str(pair_id or "")):
                return None, (404, "pair_not_found")
            self._save_secrets_locked()
            self.store.save_locked()
            self.store.cond.notify_all()
            return {"ok": True, "revoked": str(pair_id)}, None

    def pair_rotate(self, pair):
        """기기 토큰과 rendezvous_secret을 함께 회전한다. 옛 해시·비밀은
        즉시 교체돼 옛 토큰/옛 비콘 키는 더 이상 통하지 않는다."""
        device_token = secrets.token_urlsafe(32)
        rendezvous_secret = secrets.token_hex(32)
        with self.store.lock:
            current = self.store.data["pairs"].get(pair["pair_id"])
            if not current:
                return None, (404, "pair_not_found")
            current["device_token_hash"] = _hash(device_token)
            current["rotated_at"] = _now()
            self._secrets.setdefault(pair["pair_id"], {})[
                "rendezvous_secret"] = rendezvous_secret
            self._save_secrets_locked()
            self.store.save_locked()
            result = {"ok": True, "pair_id": pair["pair_id"],
                      "device_token": device_token,
                      "rendezvous_secret": rendezvous_secret,
                      "rendezvous_url": current.get("rendezvous_url")}
        public = (os.environ.get("RELAY_PUBLIC_URL") or "").strip().rstrip("/")
        if public:
            # 새 비밀로 비콘을 다시 송출한다(옛 비콘은 폰이 못 읽는다).
            self._board_attempt_at.pop(pair["pair_id"], None)
            self._board_publish_async(pair["pair_id"], public)
        return result, None

    def pairs_list(self):
        """관리자 전용 페어링 목록. 토큰·비밀 해시는 넣지 않는다."""
        with self.store.lock:
            self._purge_expired_pending_locked()
            online_by_pair = {}
            now = _now()
            for pair in self.store.data["pairs"].values():
                seen = pair.get("last_seen_at")
                online_by_pair[pair["pair_id"]] = bool(
                    pair.get("device_token_hash") and seen
                    and now - seen <= self.ONLINE_WINDOW)
            out = []
            for pair in self.store.data["pairs"].values():
                out.append({
                    "pair_id": pair["pair_id"],
                    "device": pair.get("device"),
                    "claimed_at": pair.get("claimed_at"),
                    "created_at": pair.get("created_at"),
                    "last_seen": pair.get("last_seen_at"),
                    "last_seen_at": pair.get("last_seen_at"),
                    "online": online_by_pair.get(pair["pair_id"], False),
                    "pending": not pair.get("device_token_hash"),
                    "code_expires_at": pair.get("code_expires_at"),
                })
            out.sort(key=lambda x: x["last_seen"] or x["created_at"] or 0,
                     reverse=True)
            return {"ok": True, "pairs": out,
                    "pending_pairs": sum(1 for x in out if x["pending"]),
                    "last_pair_created_at":
                        self.store.data.get("last_pair_created_at"),
                    "last_pair_claimed_at":
                        self.store.data.get("last_pair_claimed_at")}

    def pairs_cleanup(self, now=None, max_idle_seconds=90 * 86400):
        """미claim 만료 + 마지막 접속 90일 초과 페어링 정리(관리자)."""
        now = _now() if now is None else now
        with self.store.lock:
            dead = []
            for pair_id, pair in list(self.store.data["pairs"].items()):
                if not pair.get("device_token_hash"):
                    if now > pair.get("code_expires_at", 0):
                        dead.append(pair_id)
                    continue
                # 마지막 접속 기준. 접속 기록이 없을 때만 claim/생성 시각.
                last = (pair.get("last_seen_at")
                        or pair.get("claimed_at")
                        or pair.get("created_at") or 0)
                if last and now - last > max_idle_seconds:
                    dead.append(pair_id)
            for pair_id in dead:
                self._delete_pair_locked(pair_id)
            if dead:
                self._save_secrets_locked()
                self.store.save_locked()
                self.store.cond.notify_all()
            return {"ok": True, "deleted": len(dead),
                    "deleted_pair_ids": dead}

    # ---- retention cleanup ---------------------------------------------
    TASK_RECORD_RETENTION_SECONDS = 7 * 86400
    CHECKPOINT_PENDING_RETENTION_SECONDS = 86400
    CHECKPOINT_DECIDED_RETENTION_SECONDS = 3600
    CHECKPOINT_SNAPSHOT_RETENTION_SECONDS = 3600

    def _cleanup_locked(self, now=None):
        """보관 정책: 결과 TTL 삭제, 완료 작업 기록 7일, 체크포인트
        pending 24시간/decided 1시간, 만료 미claim 페어링 삭제.
        화면 내용이 relay_data에 장기 잔존하지 않게 한다."""
        now = _now() if now is None else now
        changed = self._purge_old_results_locked()
        if self._purge_expired_pending_locked():
            changed = True
        deleted_tasks = 0
        for tid, task in list(self.store.data["tasks"].items()):
            if task["status"] in ("queued", "delivered") \
                    and now > task.get("expires_at", 0):
                task["status"] = "expired"
                changed = self._purge_result_locked(task) or changed
            if task["status"] in ("done", "failed", "expired"):
                ref = task.get("completed_at") or task.get("expires_at") or 0
                if ref and now - ref > self.TASK_RECORD_RETENTION_SECONDS:
                    del self.store.data["tasks"][tid]
                    deleted_tasks += 1
                    changed = True
        deleted_cps = 0
        for cid, cp in list(self.store.data.get("checkpoints", {}).items()):
            created = cp.get("created_at") or 0
            if cp.get("status") == "pending" and created \
                    and now - created > \
                    self.CHECKPOINT_SNAPSHOT_RETENTION_SECONDS \
                    and cp.get("snapshot") is not None:
                cp["snapshot"] = None
                changed = True
            limit = (self.CHECKPOINT_DECIDED_RETENTION_SECONDS
                     if cp.get("status") == "decided"
                     else self.CHECKPOINT_PENDING_RETENTION_SECONDS)
            if created and now - created > limit:
                del self.store.data["checkpoints"][cid]
                deleted_cps += 1
                changed = True
        if changed:
            self.store.save_locked()
        return {"deleted_tasks": deleted_tasks,
                "deleted_checkpoints": deleted_cps}

    def cleanup_once(self, now=None):
        with self.store.lock:
            return self._cleanup_locked(now)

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
                    "board": self.board_info_locked(),
                    "last_pair_created_at":
                        self.store.data.get("last_pair_created_at"),
                    "last_pair_claimed_at":
                        self.store.data.get("last_pair_claimed_at"),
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

    @staticmethod
    def _supervisor_summary():
        """감독자 상태 파일 요약(자동 복구 실패 시 Muse 조치용).
        health는 공개 정보라 trouble은 reason/failures/since만 내보낸다.
        hint_for_muse 같은 내부 조치 힌트는 공개하지 않는다."""
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                record = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(record, dict):
            return None
        trouble = record.get("trouble")
        if isinstance(trouble, dict):
            trouble = {k: trouble[k] for k in ("reason", "failures", "since")
                       if k in trouble}
        else:
            trouble = None
        return {"ok": record.get("ok"),
                "public_url": _clean_public_url(record.get("public_url")),
                "updated_at": record.get("updated_at"),
                "trouble": trouble}

    def _address_info_locked(self, supervisor):
        """공개 주소 후보(스토어/상태 파일/비콘 광고)를 대조한다.

        프레시 라이브 체크: 기록 주소 하나를 현재값으로 믿지 않는다.
        감독자 상태 파일이 신선하고 ok면 그 주소를, 아니면 더 최근에
        기록된 후보를 고르고, 후보 불일치·낡음(5분 초과)을 값으로
        분리해 관제가 옛 주소를 현재주소로 표시하지 않게 한다."""
        now = _now()
        store_url = _clean_public_url(self.store.data.get("public_url"))
        store_at = self.store.data.get("public_url_updated_at")
        state_url = _clean_public_url((supervisor or {}).get("public_url"))
        state_at = (supervisor or {}).get("updated_at")
        advertise = self.board_advertise_state or {}
        board_url = _clean_public_url(advertise.get("address"))
        candidates = {"store": store_url, "state_file": state_url,
                      "board_advertise": board_url}
        present = {v for v in candidates.values() if v}
        mismatch = len(present) > 1

        def age(at):
            return (now - at) if isinstance(at, (int, float)) else None

        state_age, store_age = age(state_at), age(store_at)
        chosen, chosen_at, source = None, None, None
        if state_url and (supervisor or {}).get("ok") \
                and state_age is not None and state_age <= 300:
            chosen, chosen_at, source = state_url, state_at, "state_file"
        elif store_url and (store_age is not None
                            and (state_age is None
                                 or store_age <= state_age)):
            chosen, chosen_at, source = store_url, store_at, "store"
        elif state_url:
            chosen, chosen_at, source = state_url, state_at, "state_file"
        elif store_url:
            chosen, chosen_at, source = store_url, store_at, "store"
        elif board_url:
            chosen, source = board_url, "board_advertise"
            chosen_at = advertise.get("last_advertised_at")
        chosen_age = age(chosen_at)
        stale = chosen is not None and (chosen_age is None
                                        or chosen_age > 300)
        return {"public_url": chosen,
                "public_url_updated_at": chosen_at,
                "public_url_source": source,
                "public_url_candidates": candidates,
                "public_url_mismatch": mismatch,
                "public_url_stale": stale,
                "public_url_age_seconds":
                    int(chosen_age) if chosen_age is not None else None,
                "tunnel_live": bool(
                    chosen and source == "state_file"
                    and (supervisor or {}).get("ok") and not stale)}

    def control_state(self):
        """관제 상태 카드용 lite 상태 + UI 정보(관리자 전용 경로에서만)."""
        state = self.health(lite=True, admin=True)
        state["control_ui"] = control_ui_info()
        state["pc_token"] = self.pc_token_status()
        return state

    def pc_token_status(self):
        """등록 여부만. 토큰 원문은 절대 반환하지 않는다."""
        cfg = _pc_config_load()
        if not cfg.get("token"):
            return {"registered": False,
                    "pc_host": _pc_fixed_host() or None}
        return {"registered": True, "pc_host": cfg.get("pc_host"),
                "pc_port": cfg.get("pc_port"),
                "registered_at": cfg.get("registered_at"),
                "last_verified_at": cfg.get("last_verified_at"),
                "pc_version": cfg.get("pc_version"),
                "relay_push": dict(self.pc_relay_push_state)}

    def pc_token_register(self, body):
        """소유자가 관제판에 붙여넣은 PC 토큰을 검증 후 로컬 저장.

        검증(get_status)이 성공할 때만 저장한다. 실패하면 저장하지
        않고 사유를 값으로 돌려준다(거짓 성공 금지)."""
        payload = body.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        merged = dict(payload); merged.update(
            {k: v for k, v in body.items() if k != "payload"})
        # 관제판은 토큰만 받는다. pc_host/pc_port는 호출자 값을
        # 무시하고 발행 때 고정한 PC 주소·기본 포트로만 검증한다.
        token = str(merged.get("pc_token") or "").strip()
        host = _pc_fixed_host()
        port = 18790
        if not re.fullmatch(r"[0-9a-fA-F]{64}", token):
            return {"ok": False, "error": "pc_token_format",
                    "message": "토큰 형식이 아니에요. PC token-once.txt의 64자리 값을 그대로 붙여넣어 주세요."}
        if not host:
            return {"ok": False, "error": "pc_host_unknown",
                    "message": "PC 주소가 아직 고정 안 됐어요. exe를 "
                               "발행하면 주소가 고정돼요."}
        # 옛 인스턴스가 옆 포트로 밀린 경우만 다음 포트를 본다.
        # 401/403이면 다른 포트로 토큰을 다시 보내지 않는다.
        status, result = 0, None
        for port in (18790, 18791, 18792):
            status, result = _pc_rpc(host, port, token, "tools/call",
                                     {"name": "get_status",
                                      "arguments": {}})
            if status != 0:
                break
        if status != 200 or not isinstance(result, dict):
            err = {401: "pc_unauthorized", 403: "pc_origin_forbidden"}.get(
                status, "pc_unreachable")
            return {"ok": False, "error": err, "pc_status": status,
                    "message": "PC 검증에 실패해 저장하지 않았어요 (%s, HTTP %s)." % (err, status)}
        info = _pc_tool_result(result)
        if not isinstance(info, dict) or info.get("name") != "pc-nyangson":
            return {"ok": False, "error": "pc_bad_response",
                    "message": "PC 응답이 냥손PC 형식이 아니라 저장하지 않았어요."}
        now = int(time.time())
        _remember_pc_host(host)
        _remember_owner_bound_peer_ips(info.get("bound_peer_ips"))
        _pc_config_save({"token": token.lower(), "pc_host": host,
                         "bound_peer_ips": info.get("bound_peer_ips"),
                         "pc_port": port, "registered_at": now,
                         "last_verified_at": now,
                         "pc_version": info.get("version")})
        # 등록 직후 현재 릴레이 주소를 exe에 심어 재시작 없이 붙게 한다.
        # 푸시 실패는 등록 실패가 아니다(값으로만 보고).
        relay_push = self.pc_relay_config_push(reason="pc_token_register",
                                               force=True)
        return {"ok": True, "registered": True, "pc_host": host,
                "relay_push": relay_push,
                "pc_port": port, "pc_version": info.get("version"),
                "owner_only": info.get("owner_only"),
                "bound_peer_ips": info.get("bound_peer_ips"),
                "allow_write": info.get("allow_write"),
                "paused": info.get("paused"), "registered_at": now,
                "message": "등록됐어요. PC에서 token-once.txt를 지워주세요."}

    def pc_token_verify(self):
        cfg = _pc_config_load()
        if not cfg.get("token"):
            return {"ok": False, "error": "pc_token_not_registered",
                    "registered": False}
        status, result = _pc_rpc(cfg["pc_host"], int(cfg["pc_port"]),
                                 cfg["token"], "tools/call",
                                 {"name": "get_status", "arguments": {}})
        info = _pc_tool_result(result) if status == 200 else None
        if not isinstance(info, dict):
            return {"ok": False, "registered": True,
                    "error": {401: "pc_unauthorized",
                              403: "pc_origin_forbidden"}.get(
                                  status, "pc_unreachable"),
                    "pc_status": status, "pc_host": cfg.get("pc_host")}
        cfg["last_verified_at"] = int(time.time())
        cfg["pc_version"] = info.get("version")
        cfg["bound_peer_ips"] = info.get("bound_peer_ips")
        _remember_owner_bound_peer_ips(info.get("bound_peer_ips"))
        _pc_config_save(cfg)
        relay_push = self.pc_relay_config_push(reason="pc_token_verify",
                                               force=True)
        return {"ok": True, "registered": True,
                "relay_push": relay_push,
                "pc_host": cfg.get("pc_host"),
                "pc_port": cfg.get("pc_port"),
                "pc_version": info.get("version"),
                "owner_only": info.get("owner_only"),
                "bound_peer_ips": info.get("bound_peer_ips"),
                "allow_write": info.get("allow_write"),
                "paused": info.get("paused"),
                "last_verified_at": cfg["last_verified_at"]}

    def pc_token_ok(self, token):
        try:
            with open(PC_TOKEN_FILE, encoding="utf-8") as f:
                saved = json.load(f).get("token", "")
        except (OSError, ValueError):
            return False
        return bool(saved) and bool(token) and hmac.compare_digest(saved, token)

    def manual_path_get(self):
        try:
            with open(os.path.expanduser("~/.config/nyangson/manual-path.json"), encoding="utf-8") as f:
                return {"ok": True, "manual_path": json.load(f).get("manual_path", "")}
        except (OSError, ValueError):
            return {"ok": True, "manual_path": ""}

    def manual_path_set(self, body):
        path = str((body or {}).get("manual_path") or "").strip()
        if len(path) > 500:
            return {"ok": False, "error": "manual_path_too_long"}
        target = os.path.expanduser("~/.config/nyangson/manual-path.json")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            json.dump({"manual_path": path}, f, ensure_ascii=False)
        os.chmod(target, 0o600)
        return {"ok": True, "manual_path": path}

    def pc_token_clear(self):
        try:
            os.remove(PC_TOKEN_FILE)
        except OSError:
            pass
        return {"ok": True, "registered": False}

    def _current_public_url(self):
        """지금 공개 주소(스토어/상태 파일/비콘 광고 대조 결과)."""
        with self.store.lock:
            info = self._address_info_locked(self._supervisor_summary())
        return info.get("public_url")

    def pc_relay_config_push(self, public_url=None, reason="manual",
                             force=False):
        """현재 공개 주소+등록 토큰을 테일넷 RPC로 exe에 푸시한다.

        exe는 relay_config_set으로 relay.json을 병합 기록하고 폴
        루프가 미접속 시 1분 안에 다시 읽어 붙는다(주소 회전 자동 발견, 접속 중 체크 skip).
        푸시 실패는 원래 동작(등록·비콘 송출)을 실패로 만들지 않고
        값으로만 기록한다. 토큰은 헤더·인자로만 보내고 반환값·
        상태·로그에 넣지 않는다. 같은 주소 재푸시는 force가 아니면
        건너뛴다(광고 루프 10분 주기 스팸 방지)."""
        public = _clean_public_url(
            public_url or self._current_public_url())
        if not public or not self._valid_https_url(public):
            return {"ok": False, "pushed": False,
                    "error": "public_url_unknown_or_not_https",
                    "reason": reason}
        cfg = _pc_config_load()
        if not cfg.get("token") or not cfg.get("pc_host"):
            return {"ok": False, "pushed": False,
                    "error": "pc_token_not_registered", "reason": reason}
        with self._pc_relay_push_lock:
            last = self.pc_relay_push_state
            if not force and last.get("ok") and last.get("url") == public:
                return {"ok": True, "pushed": False,
                        "reason": "already_pushed", "url": public}
            host, port, token = (cfg["pc_host"], int(cfg["pc_port"]),
                                 cfg["token"])
            # 쓰기 도구 ack용 매뉴얼 버전은 get_status 실제값으로 받는다.
            status, result = _pc_rpc(host, port, token, "tools/call",
                                     {"name": "get_status",
                                      "arguments": {}})
            info = _pc_tool_result(result) if status == 200 else None
            if not isinstance(info, dict):
                outcome = {"ok": False, "pushed": False,
                           "error": {401: "pc_unauthorized",
                                     403: "pc_origin_forbidden"}.get(
                                         status, "pc_unreachable"),
                           "pc_status": status, "url": public,
                           "reason": reason}
                self.pc_relay_push_state = {
                    "ok": False, "url": public, "at": int(time.time()),
                    "error": outcome["error"], "reason": reason}
                return outcome
            status, result = _pc_rpc(
                host, port, token, "tools/call",
                {"name": "relay_config_set",
                 "arguments": {
                     "url": public, "token": token,
                     "ack_manual_version":
                         info.get("manual_version") or ""}})
            pushed = _pc_tool_result(result) if status == 200 else None
            if not isinstance(pushed, dict) or not pushed.get("ok"):
                outcome = {"ok": False, "pushed": False,
                           "error": {401: "pc_unauthorized",
                                     403: "pc_origin_forbidden"}.get(
                                         status, "pc_relay_config_failed"),
                           "pc_status": status, "url": public,
                           "reason": reason}
                self.pc_relay_push_state = {
                    "ok": False, "url": public, "at": int(time.time()),
                    "error": outcome["error"], "reason": reason}
                return outcome
            self.pc_relay_push_state = {
                "ok": True, "url": public, "at": int(time.time()),
                "error": None, "reason": reason}
            return {"ok": True, "pushed": True, "url": public,
                    "reason": reason,
                    "relay_url_set": pushed.get("relay_url_set"),
                    "relay_token_set": pushed.get("relay_token_set")}

    def _pc_relay_push_async(self, public_url=None, reason="manual",
                             force=False):
        """주소 회전 경로에서 원래 응답을 늦추지 않게 백그라운드 푸시."""
        threading.Thread(
            target=lambda: self.pc_relay_config_push(
                public_url, reason=reason, force=force),
            daemon=True, name="pc-relay-config-push").start()

    def control_action(self, action, body=None):
        """관제 버튼 중계 허용목록. (result, error) 튜플 반환.

        muse_token·pair_id는 관제 UI로 내보내지 않는다. 특히
        apk_personalized의 include_muse_token은 body/payload에
        넣어도 무시한다 — muse_token은 로컬/관리자 직접 호출
        (apk_personalized 함수 인자)에서만 반환된다.
        """
        body = body or {}
        if action == "state":
            return self.control_state(), None
        if action == "pair_new":
            result = self.pair_new(body.get("relay_url"),
                                   body.get("rendezvous_url"))
            result = {k: v for k, v in result.items()
                      if k not in ("muse_token", "pair_id")}
            return result, None
        if action == "apk_personalized":
            payload = body.get("payload") or {}
            if not isinstance(payload, dict):
                payload = {}
            _fp = (body.get("device_fp_hash")
                   or payload.get("device_fp_hash"))
            _dev = body.get("device") or payload.get("device")
            if not _fp and _dev:
                with self.store.lock:
                    for _pair in self.store.data["pairs"].values():
                        if _pair.get("device") == _dev and \
                                _pair.get("device_fp_hash"):
                            _fp = _pair["device_fp_hash"]; break
            result = self.apk_personalized(
                body.get("relay_url"), body.get("rendezvous_url"),
                device_fp_hash=_fp,
                bind_password=(body.get("bind_password")
                               or payload.get("bind_password")),
                bind_model=(body.get("bind_model")
                            or payload.get("bind_model")),
                # 강제 strip: 관제 경유로는 토큰을 절대 내보내지 않는다.
                include_muse_token=False)
            if isinstance(result, dict):
                result = {k: v for k, v in result.items()
                          if k not in ("muse_token", "pair_id")}
            return result, None
        if action == "pc_exe_personalized":
            payload = body.get("payload") or {}
            if not isinstance(payload, dict):
                payload = {}
            # 바인딩 주소는 호출자가 정하지 못한다(공유 Use가 자기
            # 주소로 묶는 것 방지). 소유자 Muse 주소로 자동 고정.
            return self.pc_exe_personalized(
                network_mode=(body.get("network_mode")
                              or payload.get("network_mode"))), None
        if action == "pc_exe_chat_request":
            return pc_exe_chat_request(), None
        if action == "pc_exe_chat_status":
            return pc_exe_chat_status(), None
        if action == "pc_token_register":
            return self.pc_token_register(body), None
        if action == "pc_token_status":
            return self.pc_token_status(), None
        if action == "pc_token_verify":
            return self.pc_token_verify(), None
        if action == "pc_token_clear":
            return self.pc_token_clear(), None
        if action == "manual_path_get":
            return self.manual_path_get(), None
        if action == "manual_path_set":
            return self.manual_path_set(body), None
        if action == "pairs_cleanup":
            return self.pairs_cleanup(), None
        if action == "autoupdate_check":
            trigger = getattr(self, "autoupdate_trigger", None)
            if trigger is None:
                return {"ok": False, "error": "autoupdate_disabled",
                        "autoupdate": dict(self.autoupdate_state)}, None
            threading.Thread(target=trigger, daemon=True,
                             name="relay-autoupdate-now").start()
            last = str(self.autoupdate_state.get("last_result") or "")
            return {"ok": True, "started": True,
                    "last_error": last if last.startswith(
                        ("check_failed", "manifest_")) else "",
                    "autoupdate": dict(self.autoupdate_state)}, None
        if action == "media_status":
            payload = body.get("payload") or {}
            if not isinstance(payload, dict):
                payload = {}
            # 직접 호출 {task_id:...}도 허용(중첩 payload만 받으면 거부됨).
            return self._control_media_status(
                payload.get("task_id") or body.get("task_id"),
                payload.get("wait_seconds", body.get("wait_seconds")))
        if action in MEDIA_ACTIONS or action in (
                "quick_screen_off", "quick_audio_tts"):
            payload = body.get("payload") or {}
            if not isinstance(payload, dict):
                payload = {}
            merged = dict(body); merged.update(payload)
            return self._control_media(action, merged.get("wait_seconds"),
                                       merged)
        if action == "rendezvous_publish":
            payload = body.get("payload") or {}
            if not isinstance(payload, dict):
                payload = {}
            public = (body.get("relay_url") or payload.get("relay_url")
                      or os.environ.get("RELAY_PUBLIC_URL")
                      or self.store.data.get("public_url") or "")
            return self.publish_all_board(
                public, force=bool(body.get("force")
                                   or payload.get("force"))), None
        return None, (400, "unknown_control_action")

    def _control_media(self, action, wait_seconds=None, payload_in=None):
        """관제 빠른 실행: 온라인 폰 중 최근 활동 폰에 미디어 버튼 작업 접수.

        임의 액션 제출은 열지 않는다. MEDIA_ACTIONS 고정 액션만
        기존 작업 큐·위험 가드(task_create)를 그대로 거친다.
        셔플만 되고 나머지 버튼이 안 먹던 문제(2026-12-25): 셔플은
        재생앱을 전경으로 열고 탭하는 원큐 동선이라 먹었지만, 나머지는
        단일 액션으로 배경 미디어 키만 쏴서 활성 세션이 없으면 사라졌다.
        그래서 모든 관제 미디어 버튼을 JSON batch 원큐
        ({"action":"batch","payload":{"steps":[{"action":...}]}})로
        통일해 보내고, 폰 쪽 media_* 단계가 키 dispatch가 안 먹으면
        실제 재생앱을 전경으로 열어 화면 버튼을 탭하는 폴백까지
        한 큐 안에서 완결한다.
        큐 접수에서 끝내지 않고 폰 실행 결과까지 기다려(기본 5초, 최대 5초)
        done/failed와 결과 요약을 돌려준다. 빠른실행 실패 표시는
        버튼을 누른 뒤 10초 안에 끝나야 하는데, 중첩 타임아웃
        (UI 8.5초 > 껍데기 fetch 6.5초 > 릴레이 대기 5초)이 각자
        늦게 시작하므로 안쪽일수록 짧게 잡아 바깥쪽이 먼저 끊기지
        않게 한다(2026-12-25 10초 타임아웃 문제). 재생앱 폴백처럼
        5초를 넘는 실행은 queued/delivered+task_id로 돌려주고,
        UI가 media_status로 늦은 결과까지 폴링해 표시한다.
        """
        with self.store.lock:
            devices = self._devices_locked()
            online = [d for d in devices if d.get("online")]
            if not online:
                return None, (409, "no_online_device")
            latest = online[0]
            pair = None
            for candidate in self.store.data["pairs"].values():
                if not candidate.get("device_token_hash"):
                    continue
                if candidate.get("device") == latest.get("device") and \
                        candidate.get("claimed_at") == latest.get("claimed_at"):
                    pair = candidate
                    break
            if pair is None:
                return None, (409, "no_online_device")
            # 큐 쌓임 방지(2026-12-26 척척이 실측): 아직 전달 안 된
            # 옛 빠른실행 작업은 만료시키고, 실행 중인 빠른실행이
            # 있으면 새로 쌓지 않고 그 작업 id로 빠른 실패한다.
            for old in self.store.data["tasks"].values():
                if old.get("pair_id") != pair.get("pair_id"):
                    continue
                steps = ((old.get("payload") or {}).get("steps") or [])
                if not (old.get("action") == "batch" and len(steps) == 1
                        and steps[0].get("action") in
                        (*MEDIA_ACTIONS, "screen_off", "audio_play")):
                    continue
                if old.get("status") == "queued":
                    old["status"] = "expired"
                    old["result"] = {"ok": False,
                                     "error": "superseded_by_newer_quick"}
                elif old.get("status") == "delivered" and \
                        _now() <= old.get("expires_at", 0):
                    return {"ok": False, "queued": True, "busy": True,
                            "task_id": old["id"],
                            "action": steps[0].get("action"),
                            "status": "delivered",
                            "device": latest.get("device"),
                            "result": {"error": "quick_busy"}}, None
            self.store.save_locked()
        if action == "quick_screen_off":
            step = {"action": "screen_off"}
        elif action == "quick_audio_tts":
            text = str((payload_in or {}).get("text") or "").strip()[:1000]
            if not text:
                return None, (400, "audio_text_required")
            step = {"action": "audio_play",
                    "payload": {"text": text, "wait": False}}
        else:
            step = {"action": action}
        task, err = self.task_create(pair, {
            "action": "batch",
            "payload": {"steps": [step], "observe": "none"},
            "ttl_seconds": 30})
        if err:
            return None, err
        try:
            wait = 5.0 if wait_seconds is None else float(wait_seconds)
        except (TypeError, ValueError):
            wait = 5.0
        wait = max(0.0, min(wait, 5.0))
        done, err = self.task_get(pair, task["id"], timeout=wait)
        if err:
            return None, err
        result = done.get("result") if isinstance(done.get("result"), dict) else {}
        return {"ok": done["status"] == "done",
                "queued": done["status"] in ("queued", "delivered"),
                "task_id": task["id"], "action": action,
                "status": done["status"],
                "device": latest.get("device"),
                "result": result}, None

    def _control_media_status(self, task_id, wait_seconds=None):
        """느린 미디어 실행의 늦은 결과 조회(관제 UI 폴링용).

        관제 미디어 batch(단계 1개가 MEDIA_ACTIONS) 작업만 읽는다.
        임의 task 결과(화면 내용 등)는 관제 포트로 내보내지 않는다.
        대기는 최대 2초 롱폴링 — UI 폴링 bridge(4초)보다 짧게 둬
        중첩 타임아웃이 겹치지 않게 한다.
        """
        task_id = str(task_id or "")
        with self.store.lock:
            task = self.store.data["tasks"].get(task_id)
            steps = ((task or {}).get("payload") or {}).get("steps") or []
            if (task is None or task.get("action") != "batch"
                    or len(steps) != 1
                    or steps[0].get("action") not in (*MEDIA_ACTIONS, "screen_off", "audio_play")):
                return None, (404, "media_task_not_found")
            action = steps[0]["action"]
            pair = self.store.data["pairs"].get(task["pair_id"])
            if pair is None:
                return None, (404, "media_task_not_found")
            device = pair.get("device")
        try:
            wait = 2.0 if wait_seconds is None else float(wait_seconds)
        except (TypeError, ValueError):
            wait = 2.0
        wait = max(0.0, min(wait, 2.0))
        done, err = self.task_get(pair, task_id, timeout=wait)
        if err:
            return None, err
        result = done.get("result") if isinstance(done.get("result"), dict) else {}
        return {"ok": done["status"] == "done",
                "queued": done["status"] in ("queued", "delivered"),
                "task_id": task_id, "action": action,
                "status": done["status"], "device": device,
                "result": result}, None

    def health(self, lite=False, admin=False):
        if not admin:
            # 공개 health 최소: 버전만. counts/device_summary/public_url/
            # board/supervisor/capabilities/autoupdate/safeguards는
            # 관리자 토큰 Bearer가 맞을 때만 나간다.
            return {"ok": True, "version": VERSION,
                    "relay_version": VERSION,
                    "protocol_version": PROTOCOL_VERSION,
                    "lite": bool(lite)}
        with self.store.lock:
            counts = self._counts_locked()
            supervisor = self._supervisor_summary()
            address = self._address_info_locked(supervisor)
            if lite:
                # 관제 상태 카드 전용: capabilities(약 13KB)를 빼서 퀵터널
                # 지연과 겹쳐도 타임아웃에 안 걸리게 한다. 결과 정리 같은
                # 쓰기 작업도 하지 않는다(읽기 전용·빠르게).
                return {"ok": True, "lite": True, "version": VERSION,
                        "relay_version": VERSION,
                        "blueprint_version": BLUEPRINT_VERSION,
                        "space_prompt_version": BLUEPRINT_VERSION,
                        "space_version": BLUEPRINT_VERSION,
                        "protocol_version": PROTOCOL_VERSION,
                        "components": {"relay": VERSION,
                                       "space": BLUEPRINT_VERSION,
                                       "protocol": PROTOCOL_VERSION},
                        **counts,
                        "online": counts["online_devices"],
                        "device_summary": self._device_summary_locked(counts),
                        **address,
                        "board": self.board_info_locked(),
                        "store_recovered_from_backup":
                            self.store.recovered_from_backup,
                        "supervisor": supervisor,
                        "autoupdate": dict(self.autoupdate_state),
                        "last_pair_created_at":
                            self.store.data.get("last_pair_created_at"),
                        "last_pair_claimed_at":
                            self.store.data.get("last_pair_claimed_at"),
        "control_ui": "얇은 껍데기 방식: 관제 UI 본체는 릴레이 내장(GET /control/ui, UI 버전=릴레이 버전)이고 Space는 껍데기만 남긴다. iframe 금지(Space 웹뷰에서 blob iframe 본문이 빈 화면이 되는 실측): 껍데기는 소스 번들(docs/control-shell-reference.tsx+docs/control-shell-backend-reference.ts, MANIFEST control_shell_sha256/control_backend_sha256 해시 검증 후 그대로 복사, 백엔드 손구현·상태 미러·캐시 금지) 절차 그대로 백엔드가 토큰 없이 로컬 관제 포트(127.0.0.1:8788, 터널 미연결)에서 라이브로 UI를 받아 정적 카드를 같은 문서에 직접 넣고, window.__nyangsonControlBridge로 POST /control/action(state/pair_new/pairs_cleanup/autoupdate_check/rendezvous_publish/media_*/media_status 허용목록, pair_new 응답 muse_token 제거)을 중계하며, 스크립트는 blob URL script로 실행하고 준비 신호(__nyangsonControlReady)가 없으면 확인 실패 카드로 닫는다. 상태는 GET /control/state. 본 포트(터널)에서는 관리자 토큰 필수, 로컬 관제 포트에서는 토큰 없음. 관제 포트를 터널에 연결 금지. 릴레이 자동 업데이트 한 번이면 관제 UI도 같이 새것이 되므로 UI만 바뀌면 공간을 다시 만들지 않는다. 껍데기는 space_version이 바뀔 때만 갱신하고, 릴레이가 죽으면 껍데기는 확인 실패로만 끝내지 않고 'keepalive 크론(nyangson-keepalive, 1분) 설치했나요?'라고 묻고, 백엔드가 크론 정의 사본으로 확인한 설치 상태와 Muse에게 그대로 보낼 설치 복사 문구·복사 버튼(문구 자체도 바로 복사 가능하게 표시)을 함께 띄운다. 릴레이가 살아 있어도 크론이 없거나 꺼져 있으면 같은 설치 안내를 펼치고, 정상이면 keepalive 크론 ✓ 칩만 표시한다",
                        "checked_at": _now()}
            self._cleanup_locked()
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
                    "device_summary": self._device_summary_locked(counts),
                    **address,
                    "board": self.board_info_locked(),
                    "store_recovered_from_backup":
                        self.store.recovered_from_backup,
                    "supervisor": supervisor,
                    "checked_at": _now(),
                    "autoupdate": dict(self.autoupdate_state),
                    "last_pair_created_at":
                        self.store.data.get("last_pair_created_at"),
                    "last_pair_claimed_at":
                        self.store.data.get("last_pair_claimed_at"),
        "control_ui": "얇은 껍데기 방식: 관제 UI 본체는 릴레이 내장(GET /control/ui, UI 버전=릴레이 버전)이고 Space는 껍데기만 남긴다. iframe 금지(Space 웹뷰에서 blob iframe 본문이 빈 화면이 되는 실측): 껍데기는 소스 번들(docs/control-shell-reference.tsx+docs/control-shell-backend-reference.ts, MANIFEST control_shell_sha256/control_backend_sha256 해시 검증 후 그대로 복사, 백엔드 손구현·상태 미러·캐시 금지) 절차 그대로 백엔드가 토큰 없이 로컬 관제 포트(127.0.0.1:8788, 터널 미연결)에서 라이브로 UI를 받아 정적 카드를 같은 문서에 직접 넣고, window.__nyangsonControlBridge로 POST /control/action(state/pair_new/pairs_cleanup/autoupdate_check/rendezvous_publish/media_*/media_status 허용목록, pair_new 응답 muse_token 제거)을 중계하며, 스크립트는 blob URL script로 실행하고 준비 신호(__nyangsonControlReady)가 없으면 확인 실패 카드로 닫는다. 상태는 GET /control/state. 본 포트(터널)에서는 관리자 토큰 필수, 로컬 관제 포트에서는 토큰 없음. 관제 포트를 터널에 연결 금지. 릴레이 자동 업데이트 한 번이면 관제 UI도 같이 새것이 되므로 UI만 바뀌면 공간을 다시 만들지 않는다. 껍데기는 space_version이 바뀔 때만 갱신하고, 릴레이가 죽으면 껍데기는 확인 실패로만 끝내지 않고 'keepalive 크론(nyangson-keepalive, 1분) 설치했나요?'라고 묻고, 백엔드가 크론 정의 사본으로 확인한 설치 상태와 Muse에게 그대로 보낼 설치 복사 문구·복사 버튼(문구 자체도 바로 복사 가능하게 표시)을 함께 띄운다. 릴레이가 살아 있어도 크론이 없거나 꺼져 있으면 같은 설치 안내를 펼치고, 정상이면 keepalive 크론 ✓ 칩만 표시한다",
                    "queued": sum(1 for t in tasks if t["status"] == "queued"),
                    "safeguards": {
                        "pair_new_admin_only": True,
                        "claim_rate_limit": self.claim_max_failures,
                        "result_purge_after_read": True,
                        "result_ttl_seconds": self.result_ttl,
                        "allowed_actions": sorted(ALLOWED_ACTIONS),
                        "routines": True, "checkpoints": True,
                        "rendezvous_pointer": True,
                        "rendezvous_board": self.board is not None,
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


# ---- 관제 UI 본체 (얇은 껍데기 방식, 2026-12-24) ---------------------
# 관제판과 릴레이는 한 쌍이다. UI 본체는 릴레이 안에 두고 Space는
# 얇은 껍데기만 남긴다: 껍데기 백엔드가 관리자 토큰으로 로컬 릴레이
# GET /control/ui 를 받아 iframe 없이 같은 문서에 직접 렌더링한다
# (blob iframe은 Space 웹뷰에서 본문이 빈 화면이 되는 실측으로 금지).
# 정적 카드 먼저, 버튼은 window.__nyangsonControlBridge -> 껍데기
# 백엔드 -> POST /control/action, 스크립트는 blob URL script로 실행하고
# __nyangsonControlReady 준비 신호가 없으면 확인 실패 카드로 닫는다.
# 소스 번들: docs/control-shell-reference.tsx+docs/control-shell-backend-reference.ts(MANIFEST 해시 검증 후 그대로 복사, 미러·캐시 금지, 프레시 라이브 조회). 릴레이 자동 업데이트 한 번이면 관제 UI도 같이 새것이
# 되므로, 옛 관제가 새 릴레이 응답을 못 읽어 오프라인으로 떨어지는
# 일이 없다. 껍데기 자체는 거의 안 바뀌고, 릴레이가 죽으면 껍데기의
# 확인 실패+복구 문구 카드만 보인다. /control/* 는 터널이 닿는 본
# 포트에서는 관리자 토큰 Bearer 필수(터널 너머 요청도 루프백으로 보임),
# 공간 전용 로컬 포트(127.0.0.1:8788, 터널 미연결)에서는 토큰 없이
# 열린다(공간 샌드박스가 토큰 파일을 못 읽음, 2026-12-25).
CONTROL_ACTIONS = ("state", "pair_new", "apk_personalized",
                   "pc_exe_personalized", "pc_exe_chat_request",
                   "pc_exe_chat_status", "pc_token_register",
                   "pc_token_status", "pc_token_verify", "pc_token_clear",
                   "manual_path_get", "manual_path_set",
                   "pairs_cleanup",
                   "autoupdate_check", "rendezvous_publish",
                   "media_status", "quick_screen_off", "quick_audio_tts",
                   *MEDIA_ACTIONS)
CONTROL_UI_HTML = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>냥손 자비스 관제판</title>
<style>
:root{--bg:#fbf8f3;--bg-elev:#fff;--card:rgba(255,255,255,.9);--text:#18202c;--muted:#526074;
--dim:#7b889c;--border:rgba(15,23,42,.09);--border-strong:rgba(234,88,12,.42);
--accent:#ea580c;--accent2:#f59e0b;--accent-glow:rgba(234,88,12,.28);--ok:#047857;
--warn:#ea580c;--chip:rgba(30,41,59,.055);--code:#f3efe8;
--shadow:0 14px 36px rgba(15,23,42,.08);--orb:.16;--radius:18px}
.nyangson-control-root.dark{--bg:#0c0e14;--bg-elev:#131722;--card:rgba(22,27,40,.82);
--text:#eef1f7;--muted:#98a3b8;--dim:#6e7a91;--border:rgba(255,255,255,.08);
--accent:#ff7a3d;--accent2:#ffb347;--accent-glow:rgba(255,122,61,.38);
--chip:rgba(255,255,255,.06);--code:rgba(8,10,16,.72);
--shadow:0 18px 45px rgba(0,0,0,.36);--orb:.22}
.nyangson-control-root{position:relative;overflow:hidden;box-sizing:border-box;
background:var(--bg);color:var(--text);
font-family:system-ui,-apple-system,"Segoe UI",sans-serif;padding:18px 16px 22px;min-height:100%}
.nyangson-control-root *{box-sizing:border-box}
.orbs{position:absolute;inset:0;pointer-events:none;overflow:hidden}
.orb{position:absolute;border-radius:50%;filter:blur(95px);opacity:var(--orb)}
.orb.a{width:520px;height:520px;background:#ff7a3d;left:-180px;top:-220px}
.orb.b{width:460px;height:460px;background:#3b82f6;right:-200px;top:60px}
.orb.c{width:420px;height:420px;background:#a855f7;left:32%;bottom:-260px}
.wrap{position:relative;max-width:720px;margin:0 auto;display:grid;gap:14px}
.card{position:relative;background:var(--card);border:1px solid var(--border);
border-radius:var(--radius);padding:17px;box-shadow:var(--shadow);
backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px)}
.card::before{content:"";position:absolute;left:0;top:14px;bottom:14px;width:4px;
border-radius:0 4px 4px 0;background:var(--bar,transparent)}
.card.t-orange{--bar:linear-gradient(180deg,#ff7a3d,#ffb347)}
.card.t-blue{--bar:linear-gradient(180deg,#60a5fa,#6366f1)}
.card.t-purple{--bar:linear-gradient(180deg,#c084fc,#a855f7)}
.card.t-yellow{--bar:linear-gradient(180deg,#fbbf24,#f59e0b)}
.hero{padding-top:20px;overflow:hidden}
.hero::before{left:0;right:0;top:0;bottom:auto;width:auto;height:4px;border-radius:0;
background:linear-gradient(90deg,var(--accent),var(--accent2))}
.hero #title{font-size:20px;font-weight:800}
.section-head{margin:8px 2px -4px}
.section-head h2{font-size:18px;margin:0}
.section-head .muted{margin-top:3px}
h1{font-size:21px;margin:0;font-weight:800;
background:linear-gradient(120deg,var(--accent),var(--accent2));
-webkit-background-clip:text;background-clip:text;color:transparent}
h2{font-size:16px;margin:0 0 12px;display:flex;align-items:center;gap:8px}
.ic{display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;
border-radius:10px;font-size:15px;flex:none}
.ic.orange{background:linear-gradient(145deg,rgba(255,122,61,.2),rgba(255,179,71,.08))}
.ic.blue{background:linear-gradient(145deg,rgba(96,165,250,.2),rgba(99,102,241,.08))}
.ic.purple{background:linear-gradient(145deg,rgba(192,132,252,.2),rgba(168,85,247,.08))}
.ic.yellow{background:linear-gradient(145deg,rgba(251,191,36,.22),rgba(245,158,11,.08))}
.ic.green{background:rgba(61,220,132,.14)}
.row{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.spacer{flex:1}.muted{color:var(--muted);font-size:13px;line-height:1.55}
button{border:1px solid var(--border);color:var(--text);cursor:pointer;
background:linear-gradient(180deg,var(--bg-elev),var(--chip));
border-radius:12px;padding:10px 16px;font-size:14px;font-weight:600;
box-shadow:0 3px 10px rgba(15,23,42,.08),inset 0 1px 0 rgba(255,255,255,.55);
transition:transform .12s ease,box-shadow .12s ease,filter .12s ease}
button:hover:not(:disabled){transform:translateY(-1px);
box-shadow:0 7px 18px rgba(15,23,42,.13),inset 0 1px 0 rgba(255,255,255,.55)}
button:active:not(:disabled){transform:translateY(1px) scale(.985);
box-shadow:0 2px 6px rgba(15,23,42,.12)}
button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
button.primary{background:linear-gradient(135deg,var(--accent),var(--accent2));
color:#fff;border:1px solid rgba(255,255,255,.25);font-weight:700;
box-shadow:0 8px 22px var(--accent-glow),inset 0 1px 0 rgba(255,255,255,.45),
inset 0 -2px 0 rgba(0,0,0,.12)}
button.primary:hover:not(:disabled){filter:brightness(1.05);
box-shadow:0 12px 28px var(--accent-glow),inset 0 1px 0 rgba(255,255,255,.45)}
button.quick{font-size:16px;padding:15px 22px;border-radius:15px}
button:disabled{opacity:.5;cursor:default}
.dot{width:11px;height:11px;border-radius:50%;background:var(--dim);display:inline-block;
box-shadow:0 0 0 4px rgba(123,136,156,.14)}
.dot.on{background:#10b981;box-shadow:0 0 0 4px rgba(16,185,129,.16),0 0 12px rgba(16,185,129,.55)}
.warn{color:#c2410c;font-weight:600;background:rgba(234,88,12,.11);
border-radius:999px;padding:5px 12px;display:inline-block;margin:2px 0}
code{word-break:break-all;background:var(--code);border:1px solid var(--border);
padding:10px 12px;border-radius:12px;display:block;font-size:12px;margin:9px 0}
.big{font-size:23px;font-weight:800;letter-spacing:2px}
a.btn{display:inline-block;text-decoration:none;color:#fff;border-radius:12px;
padding:11px 18px;font-weight:700;
background:linear-gradient(135deg,var(--accent),var(--accent2));
box-shadow:0 8px 22px var(--accent-glow),inset 0 1px 0 rgba(255,255,255,.45)}
@media (prefers-reduced-motion:reduce){button{transition:none}}
</style></head><body style="margin:0"><div class="nyangson-control-root" id="nyangsonControlRoot">
<div class="orbs" aria-hidden="true"><span class="orb a"></span><span class="orb b"></span><span class="orb c"></span></div>
<div class="wrap">
<div class="row"><h1>🐾 냥손 자비스 관제판</h1><div class="spacer"></div>
<button id="theme" type="button">🌙 어둡게</button></div>
<section class="card hero" id="status"><div class="row">
<span class="dot" id="dot"></span><strong id="title">확인 중…</strong>
<div class="spacer"></div><button id="refresh" type="button">새로고침</button></div>
<div class="muted" id="versions" style="margin-top:8px"></div>
<div id="alert" style="margin-top:6px"></div>
<div class="muted" id="addr" style="margin-top:6px"></div>
<div class="muted" style="margin-top:6px">위 상태는 냥손mobile(폰) 연결 상태예요. 아래는 📱 냥손mobile · 💻 냥손PC · 공통으로 나눠 뒀어요.</div></section>
<div class="section-head"><h2>📱 냥손mobile</h2><div class="muted">폰을 움직이는 손이에요. Muse가 자기 VM 릴레이로 명령을 보내고, 폰 앱이 접근성으로 눌러요. 명령은 자기 Muse VM에서만 나가고, 토큰이 새도 다른 Muse·외부 출발지는 막혀요.</div></div>
<section class="card t-orange"><h2><span class="ic orange">⚡</span>냥손mobile 빠른 실행</h2>
<div class="muted" style="margin-bottom:10px">연결된 폰으로 바로 보내는 미디어·화면·음성 버튼이에요. 실행 결과는 버튼 아래에 값으로 표시돼요.</div>
<div class="row" id="mediaButtons">
<button class="quick" type="button" data-media="media_previous">⏮ 이전곡</button>
<button class="primary quick" id="mediaPlayPause" type="button" data-media="media_play_pause">⏯ 재생/일시정지</button>
<button class="quick" type="button" data-media="media_next">⏭ 다음곡</button>
<button class="quick" type="button" data-media="media_play">▶ 재생</button>
<button class="quick" type="button" data-media="media_pause">⏸ 일시정지</button>
<button class="quick" type="button" data-media="media_stop">⏹ 정지</button>
<button class="quick" type="button" data-media="media_rewind">⏪ 되감기</button>
<button class="quick" type="button" data-media="media_fast_forward">⏩ 빨리감기</button>
<button class="quick" type="button" data-media="media_volume_down">🔉 볼륨−</button>
<button class="quick" type="button" data-media="media_volume_mute">🔇 음소거</button>
<button class="quick" type="button" data-media="media_volume_up">🔊 볼륨+</button>
<button class="quick" type="button" data-media="media_shuffle_all">🔀 음악셔플</button>
<button class="quick" type="button" id="quickScreenOff">🌙 화면 끄기</button>
<button class="quick" type="button" id="quickAudioTts">🔊 음성 재생</button>
</div>
<div class="muted" id="quickMsg" style="margin-top:8px"></div></section>
<section class="card t-blue"><h2><span class="ic blue">🔗</span>냥손mobile 설치 · 한 번에 연결</h2>
<div class="muted" style="margin-bottom:10px">새 폰은 키 심어진 APK를 받아 설치하고, 앱에서 접근성을 켠 뒤 자동 연결 확인을 누르면 돼요. 모델+연결 비밀번호로 묶여 딴 폰에 유출돼도 인증되지 않아요.</div>
<div id="pairArea"></div>
<div class="muted" style="margin-top:8px">키 심어진 APK는 1시간·1회용이라 공유 금지예요. 페어링 코드 발급은 APK를 바로 못 받을 때 쓰는 폴백이에요.</div>
</section>
<div class="section-head"><h2>💻 냥손PC</h2><div class="muted">윈도우 PC를 움직이는 손이에요. 폰 빠른 실행과는 별개로, 자기 Muse가 PC exe 직접 HTTPS 서버 8989로 붙어 파일·앱·창·미디어를 다뤄요. 출발지 서명 헤더와 토큰이 둘 다 있어야 통과하고(서명 없으면 403, 인증 없거나 틀리면 401), 18790 테일넷은 바인딩된 출발지만 허용해요.</div></div>
<section class="card t-blue"><h2><span class="ic blue">💻</span>냥손PC 연결 · 토큰 등록</h2>
<div class="muted">비밀번호는 없어요. PC 첫 실행 때 생긴 토큰을 아래에 한 번 등록하면 연결이 끝나요.</div>
<div style="margin-top:10px"><b>PC 토큰 등록 (척척이 전용)</b>
<div class="muted" style="margin-top:6px">PC 트레이 [토큰 갱신 → 클립보드 복사]를 누르면 새 토큰이 클립보드에 복사돼요. 아래 칸에 붙여넣기(Ctrl+V)하고 [토큰 등록]을 누르면 릴레이가 발행 때 고정한 PC 주소로 검증한 뒤 이 VM에만 저장해요. 주소 입력은 없어요 — 토큰만 넣으면 돼요. 채팅·공간 DB에는 남지 않아요. (복사가 안 되는 옛 버전은 token-once.txt 값을 붙여넣고, 등록 후 그 파일을 지워주세요.)</div>
<input id="pcToken" type="password" autocomplete="off" placeholder="클립보드에 복사된 토큰 붙여넣기 (Ctrl+V)" style="width:100%;margin-top:8px;padding:10px;border-radius:12px;box-sizing:border-box">
<div class="row" style="margin-top:8px"><button class="primary" id="pcTokenRegister" type="button">토큰 등록</button><button id="pcTokenVerify" type="button">등록 확인</button><button id="pcTokenClear" type="button">등록 지우기</button></div>
<div class="muted" id="pcTokenMsg" style="margin-top:8px"></div>
<div style="margin-top:14px"><b>AI 정독 매뉴얼 파일 (PC 경로)</b>
<div class="muted" style="margin-top:6px">AI가 최초 접근 시 반드시 읽어야 하는 PC의 특정 파일을 지정해요. 기본값은 c:\\agents.md예요. 파일이 없으면 무시하고 exe 내장 매뉴얼을 쓰며, 경로는 바꿀 수 있어요.</div>
<input id="manualPath" type="text" placeholder="예: c:\\agents.md" style="width:100%;margin-top:8px;padding:10px;border-radius:12px;box-sizing:border-box">
<div class="row" style="margin-top:8px"><button class="primary" id="manualPathSave" type="button">매뉴얼 파일 지정</button></div>
<div class="muted" id="manualPathMsg" style="margin-top:8px"></div></div></div>
<details style="margin-top:14px;border-top:1px solid var(--border);padding-top:12px"><summary style="cursor:pointer"><b>새로 설치·재설치할 때만</b> — 냥손PC exe 받기</summary>
<div class="muted">exe를 받아 PC에서 실행하면 바로 활성화되고 토큰이 클립보드에 복사돼요. 위 토큰 등록 칸에 한 번 붙여넣으면 연결이 끝나요(1시간 안에 실행, 공유 금지). 처음 설치하면 바탕화면에 냥손PC 바로가기가 생기고 트레이에 상주해요.</div>
<div class="row" style="margin-top:8px"><button class="primary" id="pcExePersonalized" type="button">냥손PC exe 받기</button></div>
<div class="muted" id="pcMsg" style="margin-top:8px">PC는 직접 HTTPS 8989가 1순위예요. 트레이 아이콘은 다이렉트 파랑·릴레이 녹색·끊김 주황이고 툴팁/메뉴에 글자로도 표시돼요. 모바일은 PC를 쓸 수 있으면 PC 먼저, 아니면 life 릴레이로 붙는 설계 방향이며 PC 우선 전체 경로는 아직 미완이에요. 실행 뒤 토큰을 위 등록 칸에 한 번 붙여넣으면 연결이 끝나요. UPnP 자동 개방이 실패하면(공유기에 이미 매핑이 있어 거부되는 경우 포함) 기존 매핑은 건드리지 않아요. 그 매핑이 이 PC를 가리키면 그대로 쓰고, 아니면 공유기에서 외부 8989 → PC 내부 IP:8989 TCP 수동 포트포워딩을 해 주세요(PC 내부 IP는 DHCP 예약으로 고정 권장). 그 전까지는 테일넷/릴레이 폴백으로 붙고, 상태는 PC 상태의 upnp 값으로 확인할 수 있어요.</div>
</details></section>
<div class="section-head"><h2>🐾 공통</h2><div class="muted">냥손mobile·냥손PC 둘 다에 걸리는 관리와 설치 주소예요.</div></div>
<section class="card t-purple"><h2><span class="ic purple">🛠</span>관리</h2>
<div class="muted" style="margin-bottom:10px">랑데부 비콘은 냥손mobile 주소가 바뀌어도 폰이 릴레이를 다시 찾게 하는 광고예요. 옛 페어링 정리는 만료·미사용 연결 기록만 치워요.</div><div class="row">
<button id="beacon" type="button">랑데부 비콘 재송출</button>
<button id="cleanup" type="button">옛 페어링 정리</button></div>
<div class="muted" id="manageMsg" style="margin-top:8px"></div></section>
<section class="card t-yellow"><h2><span class="ic yellow">🐾</span>설치 주소</h2>
<div class="muted">친구에게 이 주소를 주고 자기 Muse에게 "설치해줘"라고 하면, 그 사람 자기 VM·자기 폰·자기 PC 기준으로 냥손mobile과 냥손PC를 설치해요 💕 이 관제판의 키·비밀번호는 공유하지 마세요.</div>
<code>https://forsys02.github.io/jarvis-phone/</code>
<button id="copyInstall" type="button">설치 주소 복사</button></section>
<section class="card t-orange"><h2><span class="ic green">🎁</span>제작자 초대코드</h2>
<div class="muted">초대코드 등록하면 10억 토큰을 받을 수 있어요.</div>
<div class="row" style="margin-top:8px"><span class="big">TGT4YH</span>
<button id="copyInvite" type="button">복사</button></div></section>
</div></div>
<script>
"use strict";
var seq=0,pending={},pair=null,pairTimer=null,lastState=null;
function bridge(action,payload,timeoutMs){
  var limit=timeoutMs||20000;
  var call;
  if(typeof window.__nyangsonControlBridge==="function"){
    call=Promise.resolve(window.__nyangsonControlBridge(action,payload||{}));
  }else{
    call=new Promise(function(resolve,reject){
      var id=++seq;pending[id]={resolve:resolve,reject:reject};
      parent.postMessage({type:"nyangson-control",id:id,action:action,
        payload:payload||{}},"*");
    });
  }
  return Promise.race([call,new Promise(function(resolve,reject){
    setTimeout(function(){
      // 타임아웃 난 pending을 남기면 늦게 온 control-result가
      // 죽은 Promise를 깨우고 큐가 쌓인다. 지우고 거부한다.
      for(var k in pending)delete pending[k];
      reject(new Error("bridge_timeout"));},limit);
  })]);
}
addEventListener("message",function(ev){
  if(ev.source!==parent&&ev.source!==window)return;
  var m=ev.data||{};
  if(m.type==="nyangson-control-result"&&pending[m.id]){
    var p=pending[m.id];delete pending[m.id];
    if(m.ok)p.resolve(m.result);else p.reject(new Error(m.error||"failed"));
  }
  if(m.type==="nyangson-control-theme")setTheme(m.theme);
});
function setTheme(t){
  var root=document.getElementById("nyangsonControlRoot");
  if(root)root.classList.toggle("dark",t==="dark");
  document.getElementById("theme").textContent=
    t==="dark"?"☀️ 밝게":"🌙 어둡게";
}
document.getElementById("theme").onclick=function(){
  var root=document.getElementById("nyangsonControlRoot");
  var dark=!(root&&root.classList.contains("dark"));
  setTheme(dark?"dark":"light");
  if(typeof window.__nyangsonThemeChanged==="function")
    window.__nyangsonThemeChanged(dark?"dark":"light");
  else if(window.parent!==window)
    parent.postMessage({type:"nyangson-control",action:"theme",
      payload:{theme:dark?"dark":"light"}},"*");
};
window.__nyangsonSetTheme=setTheme;
function esc(s){return String(s==null?"":s).replace(/[&<>"]/g,function(c){
  return{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c];});}
function renderDeviceOptions(st){
  var sel=document.getElementById("apkDevice");if(!sel||!st)return;
  var devices=(st.device_summary||{}).devices||[];
  var current=sel.value;
  sel.innerHTML=devices.length?devices.map(function(d){
    return '<option value="'+esc(d.device)+'">'+
      esc(d.device||"폰")+(d.online?" (온라인)":"")+'</option>';}).join("")
    :'<option value="">등록된 폰 없음 — 새 폰 기기 코드 입력</option>';
  if(current)sel.value=current;
}
function render(st){
  lastState=st;renderDeviceOptions(st);
  var online=st.online_devices||0,ds=st.device_summary||{};
  document.getElementById("dot").className="dot"+(online?" on":"");
  var onlineNames=(ds.devices||[]).filter(function(d){return d.online;})
    .map(function(d){return d.device||"폰";});
  document.getElementById("title").textContent=online?
    ("● 온라인 · "+onlineNames.join(", ")+(ds.busy?" · 작업 중":"")):"○ 오프라인";
  document.getElementById("versions").textContent=
    "냥손mobile 앱 "+(ds.apk_version||"?")+" · 릴레이 "+(st.relay_version||"?")+
    " · 관제 UI "+((st.control_ui||{}).ui_version||st.relay_version||"?")+
    " · 프로토콜 "+(st.protocol_version||"?")+
    (st.checked_at?(" · "+new Date(st.checked_at*1000)
      .toLocaleTimeString()+" 확인"):"");
  var alerts=[];
  if(online&&ds.accessibility_enabled===false)
    alerts.push("접근성 꺼짐 — 냥손 앱 맨 위 [▶ 냥손 활성화]를 눌러주세요");
  if(st.supervisor&&st.supervisor.trouble)
    alerts.push("감독자 문제: "+(st.supervisor.trouble.reason||"확인 필요"));
  var au=st.autoupdate||{};
  if(au.last_result&&/^(check_failed|manifest_)/.test(au.last_result))
    alerts.push("릴레이 자동 업데이트 확인 실패: "+au.last_result);
  if(st.public_url_mismatch)
    alerts.push("주소 기록 불일치 — 아래 주소는 확인이 필요해요");
  else if(st.public_url_stale)
    alerts.push("주소 기록이 낡았어요 — 현재주소로 믿지 마세요");
  document.getElementById("alert").innerHTML=alerts.map(function(a){
    return '<div class="warn">'+esc(a)+"</div>";}).join("");
  document.getElementById("addr").textContent=
    (st.public_url?(((st.public_url_mismatch||st.public_url_stale)?
      "기록주소(확인 필요) ":"현재주소 ")+st.public_url+" · "):"")+
    "온라인 "+online+(onlineNames.length?" ("+onlineNames.join(", ")+")":"")+"/페어링 "+(st.paired_devices||0)+
    (st.pending_pairs?(" · 대기 "+st.pending_pairs):"");
  if(pair&&st.last_pair_claimed_at&&
     st.last_pair_claimed_at>=pair.issued_at)clearPair("연결됐어요 ✅");
  // 연결됐으면 연결 카드 접기(펼친 폼이 계속 차지하지 않게).
  if(online&&!pair&&!window.__pairExpanded&&
     document.getElementById("apkPersonalized")){
    document.getElementById("pairArea").innerHTML=
      '<div class="row"><span>연결돼 있어요 ✅</span><div class="spacer"></div>'+
      '<button id="pairExpand" type="button">새 폰 연결</button></div>';
    document.getElementById("pairExpand").onclick=function(){
      window.__pairExpanded=true;clearPair("");};
  }
}
var KEEPALIVE_INSTALL_TEXT="냥손 릴레이가 죽어 있어. 먼저 keepalive 크론 "+
  "nyangson-keepalive(Muse 런타임 예약 작업, 1분마다)가 설치돼 있는지 "+
  "크론 목록으로 확인해줘. 없거나 꺼져 있거나 본문이 무거우면 가벼운 본문으로 "+
  "설치/교체해줘: python3 ~/.config/nyangson/keepalive.py 한 줄만 실행, "+
  "종료 코드 0이면 조용히 종료, 1이면 reason 한 줄만 보고. "+
  "keepalive.py가 없으면 고정 출처에서 keepalive.py와 bootstrap_relay.py를 "+
  "~/.config/nyangson/에 내려받아 서명 MANIFEST keepalive_sha256·bootstrap_sha256와 "+
  "일치할 때만 두고 실행해줘. 매분 다운로드·해시 검증·토큰 조회는 하지 마. "+
  "OS crontab이나 tunnel_supervisor.py install-cron으로 대신하지 마. "+
  "복구 후 health 값과 크론 id·주기·enabled를 값으로 보고해줘.";
function renderFail(){
  lastState=null;
  document.getElementById("dot").className="dot";
  document.getElementById("title").textContent="○ 확인 실패 — 릴레이가 멈춰 있어요";
  // 옛 성공 값(버전·주소)을 현재값처럼 남기지 않는다.
  document.getElementById("versions").textContent="";
  document.getElementById("addr").textContent="";
  document.getElementById("alert").innerHTML=
    '<div class="warn">릴레이 상태를 확인하지 못했어요.</div>'+
    '<div style="margin-top:8px"><strong>keepalive 크론'+
    '(nyangson-keepalive, 1분) 설치했나요?</strong></div>'+
    '<div class="muted" style="margin-top:4px">설치돼 있지 않으면 릴레이가 '+
    '죽어도 되살릴 감시가 없어요. 아래 문구를 복사해 Muse에게 그대로 '+
    '보내면 크론 설치 확인·설치와 릴레이 복구를 한 번에 해요.</div>'+
    '<code>'+esc(KEEPALIVE_INSTALL_TEXT)+'</code>'+
    '<button id="copyKeepalive" type="button">설치 문구 복사</button>';
  document.getElementById("copyKeepalive").onclick=function(){
    copyText(KEEPALIVE_INSTALL_TEXT,this);};
}
var inflight=false;
function refresh(){
  if(inflight)return Promise.resolve();inflight=true;
  return bridge("state").then(render).catch(renderFail)
    .then(function(){inflight=false;});
}
document.getElementById("refresh").onclick=refresh;
function clearPair(msg){
  pair=null;if(pairTimer)clearInterval(pairTimer);pairTimer=null;
  document.getElementById("pairArea").innerHTML=
    (msg?'<div style="margin-bottom:8px">'+esc(msg)+"</div>":"")+
    '<div class="row"><select id="apkDevice" style="max-width:100%;padding:10px;border-radius:12px"></select><button class="primary" id="apkPersonalized" type="button">키 심어진 APK 받기</button><button id="pairNew" type="button">페어링 코드 발급</button></div><input id="apkDeviceFp" placeholder="새 폰이면 냥손 앱 [기기 코드 복사]로 복사한 코드를 붙여넣기 (선택, 더 강함)" style="width:100%;margin-top:8px;padding:10px;border-radius:12px;box-sizing:border-box"><input id="apkBindPassword" type="password" placeholder="연결 비밀번호 정하기 (설치 후 첫 실행에서 입력)" style="width:100%;margin-top:8px;padding:10px;border-radius:12px;box-sizing:border-box"><div class="muted" id="apkMsg" style="margin-top:8px"></div>';
  renderDeviceOptions(lastState);
  document.getElementById("pairNew").onclick=issuePair;
  document.getElementById("apkPersonalized").onclick=downloadPersonalizedApk;
}
function downloadPersonalizedPcExe(){
  var btn=document.getElementById("pcExePersonalized");btn.disabled=true;
  var msg=document.getElementById("pcMsg");if(msg)msg.textContent="exe 만드는 중…";
  var mode="tailscale";
  bridge("pc_exe_personalized",{network_mode:mode}).then(function(r){
    if(!r.ok||!r.exe_base64)throw new Error(r.error||"pc_exe_failed");
    var bin=atob(r.exe_base64),bytes=new Uint8Array(bin.length);
    for(var i=0;i<bin.length;i++)bytes[i]=bin.charCodeAt(i);
    var url=URL.createObjectURL(new Blob([bytes],
      {type:"application/vnd.microsoft.portable-executable"}));
    var a=document.createElement("a");a.href=url;
    a.download=r.filename||"pc-nyangson-personalized.exe";
    document.body.appendChild(a);a.click();a.remove();
    setTimeout(function(){URL.revokeObjectURL(url);},60000);
    if(msg)msg.textContent="받았어요 — 1시간 안에 PC에서 실행하세요. 토큰이 복사되면 위 등록 칸에 한 번 붙여넣어 주세요. 네트워크: 직접 HTTPS 8989(출발지 서명+토큰)"+(r.owner_only?". 출발지는 소유자 Muse 주소로 고정됐어요":"")+". 이 파일은 공유하지 마세요.";
    btn.disabled=false;
  }).catch(function(e){
    // 직접 다운로드가 막히면 척척이에게 요청해 채팅방 파일로 받는다.
    bridge("pc_exe_chat_request",{}).then(function(r){
      if(msg)msg.textContent=(r&&r.ok)
        ?(r.message||"척척이에게 요청했어요. 채팅방으로 exe 파일을 보낼게요.")
        :"받기 실패: "+e.message;
      btn.disabled=false;
    }).catch(function(){
      if(msg)msg.textContent="받기 실패: "+e.message;
      btn.disabled=false;
    });
  });
}
document.getElementById("pcExePersonalized").onclick=downloadPersonalizedPcExe;
function pcTokenMsg(t){var m=document.getElementById("pcTokenMsg");if(m)m.textContent=t;}
document.getElementById("pcTokenRegister").onclick=function(){
  var tokEl=document.getElementById("pcToken");
  var tok=((tokEl||{}).value||"").trim();
  if(!/^[0-9a-fA-F]{64}$/.test(tok)){pcTokenMsg("토큰 형식이 아니에요. 클립보드에 복사된 64자리 값을 그대로 붙여넣어 주세요.");return;}
  pcTokenMsg("PC에 검증 중…");
  bridge("pc_token_register",{pc_token:tok}).then(function(r){
    if(tokEl)tokEl.value="";
    if(r&&r.ok){pcTokenMsg("등록됐어요 — 냥손PC "+(r.pc_version||"")+" · "+r.pc_host+":"+(r.pc_port||18790)+(r.owner_only?" · 출발지 고정":"")+" · 쓰기 "+(r.allow_write?"켜짐":"꺼짐")+". 클립보드에도 토큰이 남아 있으니 다른 걸 복사해서 덮어주세요.");}
    else{pcTokenMsg("등록 실패: "+((r&&(r.message||r.error))||"unknown"));}
  }).catch(function(e){if(tokEl)tokEl.value="";pcTokenMsg("등록 실패: "+e.message);});
};
document.getElementById("pcTokenVerify").onclick=function(){
  pcTokenMsg("확인 중…");
  bridge("pc_token_verify",{}).then(function(r){
    if(r&&r.ok){pcTokenMsg("등록돼 있어요 — 냥손PC "+(r.pc_version||"")+" · "+r.pc_host+":"+(r.pc_port||18790)+(r.owner_only?" · 출발지 고정":"")+" · 쓰기 "+(r.allow_write?"켜짐":"꺼짐")+(r.paused?" · 일시정지":""));}
    else{pcTokenMsg("확인 실패: "+((r&&r.error)||"unknown"));}
  }).catch(function(e){pcTokenMsg("확인 실패: "+e.message);});
};
document.getElementById("pcTokenClear").onclick=function(){
  bridge("pc_token_clear",{}).then(function(r){
    pcTokenMsg(r&&r.ok?"등록을 지웠어요. PC 토큰 자체는 트레이 [토큰 갱신]으로 바꿀 수 있어요.":"지우기 실패");
  }).catch(function(e){pcTokenMsg("지우기 실패: "+e.message);});
};
bridge("manual_path_get",{}).then(function(r){var e=document.getElementById("manualPath");if(e&&r)e.value=r.manual_path||"";}).catch(function(){});
document.getElementById("manualPathSave").onclick=function(){
  var v=(document.getElementById("manualPath").value||"").trim();
  bridge("manual_path_set",{manual_path:v}).then(function(r){
    document.getElementById("manualPathMsg").textContent=r&&r.ok?("지정됐어요: "+(r.manual_path||"(내장 매뉴얼 사용)")):"지정 실패";
  }).catch(function(e){document.getElementById("manualPathMsg").textContent="지정 실패: "+e.message;});
};
var MEDIA_LABELS={media_play_pause:"재생/일시정지",media_play:"재생",
  media_pause:"일시정지",media_next:"다음곡",media_previous:"이전곡",
  media_stop:"정지",media_fast_forward:"빨리감기",media_rewind:"되감기",
  media_volume_up:"볼륨+",media_volume_down:"볼륨−",
  media_volume_mute:"음소거",media_shuffle_all:"음악셔플",quick_screen_off:"화면 끄기",quick_audio_tts:"음성 재생"};
var mediaSeq=0;
function mediaButton(btn){
  var action=btn.getAttribute("data-media");
  var el=document.getElementById("quickMsg");
  var buttons=document.querySelectorAll("#mediaButtons button");
  var seq=++mediaSeq,started=Date.now(),released=false;
  function release(){if(!released){released=true;
    buttons.forEach(function(b){b.disabled=false;});}}
  function show(r){
    var res=r.result||{},steps=res.steps||[],step=steps[0]||{};
    if(r.status==="done"){
      var extra="";
      if(step.volume_percent!=null)extra=" · 볼륨 "+step.volume_percent+"%";
      else if(step.music_active_after!=null)
        extra=step.music_active_after?" · 재생 중":
          (action==="media_shuffle_all"?" · 현재 재생 중은 아니에요":" · 재생 안 함");
      if(step.error||step.verified===false){
        el.textContent="실행 안 됐어요: "+(MEDIA_LABELS[action]||action)+
          " ("+(step.error==="no_active_media_session"?
            "활성 재생 앱이 없어요":step.error==="superseded_by_newer_quick"?
            "새 명령에 대체돼 실행 안 됐어요":step.error==="quick_busy"?
            "앞 명령 실행 중이라 안 보냈어요":(step.error||"확인 안 됨"))+")";
      }else el.textContent=(action==="media_shuffle_all"?
        "셔플 적용됐어요 ✅":"실행됐어요 ✅ "+(MEDIA_LABELS[action]||action))+extra;
    }else if(r.busy||res.error==="quick_busy"){
      el.textContent="앞 명령 실행 중이라 새 명령은 안 보냈어요 — 앞 결과 확인 중…";
    }else if(r.status==="expired"&&res.error==="superseded_by_newer_quick"){
      el.textContent="앞 명령은 새 명령에 대체돼 실행 안 됐어요";
    }else if(r.status==="failed"||r.status==="expired"){
      el.textContent="실패: "+(res.error||r.status);
    }else{
      el.textContent="전달했어요 ⏯ "+(r.device||"폰")+" · 실행 확인 중…";
    }
  }
  function poll(taskId){
    // 느린 폴백(재생앱 열기+탭) 결과는 media_status로 늦게라도 받는다.
    // 10초가 지나면 실패로 표시하고 버튼부터 풀되, 폴링은 30초까지
    // 이어가 늦은 성공이 오면 문구를 바로잡는다(거짓 실패 방지).
    if(seq!==mediaSeq)return;
    if(Date.now()-started>30000){release();return;}
    bridge("media_status",{task_id:taskId,wait_seconds:2},4000)
    .then(function(r){
      if(seq!==mediaSeq)return;
      if(r.status==="done"||r.status==="failed"||r.status==="expired"){
        show(r);release();refresh();return;
      }
      if(Date.now()-started>10000){
        el.textContent="실패: 10초 안에 결과가 없어요 — 계속 확인 중…";
        release();
      }else show(r);
      setTimeout(function(){poll(taskId);},800);
    }).catch(function(){
      if(seq!==mediaSeq)return;
      if(Date.now()-started>10000){
        el.textContent="실패: 10초 안에 결과가 없어요 — 계속 확인 중…";
        release();
      }
      setTimeout(function(){poll(taskId);},800);
    });
  }
  buttons.forEach(function(b){b.disabled=true;});
  el.textContent=(MEDIA_LABELS[action]||action)+" 폰으로 보내는 중…";
  // 중첩 타임아웃 여유: UI 8.5초 > 껍데기 fetch 6.5초 > 릴레이 대기 5초.
  bridge(action,action==="quick_audio_tts"?{text:(document.getElementById("quickTtsText")||{}).value||""}:{},8500).then(function(r){
    if(seq!==mediaSeq)return;
    show(r);
    if(r.task_id&&(r.busy||r.status==="queued"||r.status==="delivered")){
      poll(r.task_id);
    }else{release();refresh();}
  }).catch(function(e){
    if(seq!==mediaSeq)return;
    el.textContent="실패: "+(e.message==="no_online_device"?"온라인 폰이 없어요":
      e.message==="bridge_timeout"?"10초 안에 응답이 없어요":e.message);
    release();
  });
}
document.querySelectorAll("#mediaButtons button[data-media]").forEach(function(btn){
  btn.onclick=function(){mediaButton(btn);};
});
document.getElementById("quickScreenOff").onclick=function(){
  this.setAttribute("data-media","quick_screen_off");mediaButton(this);};
document.getElementById("quickAudioTts").onclick=function(){
  var el=document.getElementById("quickMsg");
  if(!document.getElementById("quickTtsText")){
    var i=document.createElement("input");i.id="quickTtsText";
    i.placeholder="읽어줄 문장";i.style.cssText="width:100%;margin-top:8px;padding:10px;border-radius:12px;box-sizing:border-box";
    el.parentNode.insertBefore(i,el);i.focus();return;}
  this.setAttribute("data-media","quick_audio_tts");mediaButton(this);};
function tickPair(){
  if(!pair)return;
  var left=Math.round(pair.expires_at-Date.now()/1000);
  if(left<=0){clearPair("만료됐어요 — 다시 발급해 주세요");return;}
  var el=document.getElementById("pairLeft");
  if(el)el.textContent="유효기간 10분 · 남은 "+
    Math.floor(left/60)+":"+String(left%60).padStart(2,"0")+" · "+
    new Date(pair.expires_at*1000).toLocaleTimeString()+"까지";
}
function issuePair(){
  var btn=document.getElementById("pairNew");btn.disabled=true;
  bridge("pair_new").then(function(r){
    if(!r.pairing_link)throw new Error(r.pairing_link_error||"no_link");
    pair={expires_at:Date.now()/1000+(r.expires_in||600),
      issued_at:r.created_at||0};
    document.getElementById("pairArea").innerHTML=
      '<div class="big">'+esc(r.code)+'</div><code>'+esc(r.pairing_link)+
      '</code><div class="row"><a class="btn" href="'+esc(r.pairing_link)+
      '">냥손 연결하기</a><button id="copyPair" type="button">링크 복사</button>'+
      '</div><div class="muted" id="pairLeft" style="margin-top:8px"></div>';
    document.getElementById("copyPair").onclick=function(){
      copyText(r.pairing_link,this);};
    tickPair();pairTimer=setInterval(tickPair,1000);refresh();
  }).catch(function(e){clearPair("발급 실패: "+e.message+" — 다시 발급해 주세요");});
}
// pairNew/apkPersonalized 핸들러는 clearPair()가 바인딩한다. 정적 HTML에 없는 id를 여기서 잡으면 스크립트가 죽어 준비 신호가 안 간다.
function downloadPersonalizedApk(){
  var btn=document.getElementById("apkPersonalized");btn.disabled=true;
  var msg=document.getElementById("apkMsg");if(msg)msg.textContent="APK 만드는 중…";
  var sel=document.getElementById("apkDevice");
  var manual=(document.getElementById("apkDeviceFp")||{}).value.trim().toLowerCase();
  if(manual&&!/^[0-9a-f]{64}$/.test(manual)){
    if(msg)msg.textContent="기기 코드 형식이 달라요. 냥손 앱에서 복사한 코드를 그대로 붙여넣어 주세요.";
    btn.disabled=false;return;}
  var fp=manual||null,dev=manual?null:((sel?sel.value:"")||null);
  var pw=(document.getElementById("apkBindPassword")||{}).value||"";
  if(pw.length<4){
    if(msg)msg.textContent="연결 비밀번호를 4자 이상 정해주세요. 딴 폰에 설치돼도 비번 모르면 인증 안 돼요.";
    btn.disabled=false;return;}
  // 웹뷰 UA에서 모델만 뽑는다(기기 고유값은 웹뷰에서 못 가져온다).
  var ua=navigator.userAgent||"",model="";
  var mm=ua.match(/Android [^;]+;\\s*([^;)]+?)(?:\\s+Build\\/|;|\\))/);
  if(mm)model=mm[1].trim();
  bridge("apk_personalized",{device_fp_hash:fp,device:dev,
    bind_password:pw,bind_model:model||null}).then(function(r){
    if(!r.ok||!r.apk_base64)throw new Error(r.error||"apk_failed");
    var bin=atob(r.apk_base64),bytes=new Uint8Array(bin.length);
    for(var i=0;i<bin.length;i++)bytes[i]=bin.charCodeAt(i);
    var url=URL.createObjectURL(new Blob([bytes],
      {type:"application/vnd.android.package-archive"}));
    var a=document.createElement("a");a.href=url;
    a.download=r.filename||"nyangson-personalized.apk";
    document.body.appendChild(a);a.click();a.remove();
    setTimeout(function(){URL.revokeObjectURL(url);},60000);
    if(msg)msg.textContent="받았어요 — 1시간 안에 설치하고 앱을 열어주세요. 이 파일은 공유하지 마세요.";
    btn.disabled=false;refresh();
  }).catch(function(e){
    if(msg)msg.textContent="받기 실패: "+e.message;
    btn.disabled=false;
  });
}
// pairNew/apkPersonalized 핸들러는 clearPair()가 바인딩한다. 정적 HTML에 없는 id를 여기서 잡으면 스크립트가 죽어 준비 신호가 안 간다.
function copyText(text,btn){
  var orig=btn.textContent;
  function done(){btn.textContent="✓ 복사됐어요";
    setTimeout(function(){btn.textContent=orig;},1500);}
  function fail(){btn.textContent="복사 실패 — 길게 눌러 복사해 주세요";
    setTimeout(function(){btn.textContent=orig;},2000);}
  function fallback(){
    var ta=document.createElement("textarea");ta.value=text;
    ta.setAttribute("readonly","");
    ta.style.position="fixed";ta.style.opacity="0";
    document.body.appendChild(ta);ta.select();
    try{ta.setSelectionRange(0,text.length);}catch(e){}
    var ok=false;
    try{ok=document.execCommand("copy");}catch(e){ok=false;}
    ta.remove();
    if(ok)done();else fail();
  }
  if(navigator.clipboard&&navigator.clipboard.writeText)
    navigator.clipboard.writeText(text).then(done).catch(fallback);
  else fallback();
}
document.getElementById("copyInstall").onclick=function(){
  copyText("https://forsys02.github.io/jarvis-phone/",this);};
document.getElementById("copyInvite").onclick=function(){
  copyText("TGT4YH",this);};
function manage(action,msg,payload){
  var el=document.getElementById("manageMsg");el.textContent="처리 중…";
  bridge(action,payload||{}).then(function(r){
    // 실제 결과 기준으로만 성공 표시(거짓 성공 금지).
    if(action==="rendezvous_publish"){
      if(r&&r.published>0&&!r.failed)
        el.textContent="비콘 재송출 완료 ✅ "+r.published+"건";
      else if(r&&r.published>0)
        el.textContent="비콘 일부만 재송출됐어요: "+r.published+
          "건 성공 · 실패 "+r.failed+"건";
      else if(r&&r.reason==="already_fresh"&&!r.failed)
        el.textContent="비콘 이미 최신이라 재송출 생략 · 건너뜀 "+
          (r.skipped||0)+"건";
      else el.textContent="비콘 재송출 안 됐어요: "+
        ((r&&(r.error||("published 0"+(r.failed?" · 실패 "+r.failed+"건":""))))||"결과 없음");
    }else if(action==="pairs_cleanup"){
      el.textContent=(r&&r.ok)?("옛 페어링 정리 완료 ✅ "+(r.deleted||0)+"건 삭제")
        :"정리 실패: "+((r&&r.error)||"결과 없음");
    }else if(r&&r.ok===true)el.textContent=msg;
    else el.textContent="실패: "+((r&&r.error)||"결과 없음");
    refresh();})
    .catch(function(e){el.textContent="실패: "+e.message;});
}
document.getElementById("beacon").onclick=function(){
  manage("rendezvous_publish","비콘 재송출을 요청했어요",{force:true});};
document.getElementById("cleanup").onclick=function(){
  manage("pairs_cleanup","옛 페어링 정리를 마쳤어요");};
clearPair("");
window.__nyangsonControlReady=true;
refresh();setInterval(refresh,30000);
</script></body></html>
"""


def control_ui_info():
    return {"ui_version": VERSION, "shell_version": BLUEPRINT_VERSION,
            "ui_endpoint": "/control/ui",
            "state_endpoint": "/control/state",
            "action_endpoint": "/control/action",
            "actions": list(CONTROL_ACTIONS),
            "auth": "local_control_port_no_token", "control_port": CONTROL_PORT,
            "note": "관제 UI 본체는 릴레이 내장(UI 버전=릴레이 버전). "
                    "Space는 얇은 껍데기: 백엔드가 토큰 없이 로컬 관제 포트(127.0.0.1:8788, 터널 미연결)로 "
                    "/control/ui를 받아 iframe 없이 같은 문서에 직접 렌더링하고 "
                    "window.__nyangsonControlBridge로 /control/action을 중계한다. "
                    "릴레이 자동 업데이트로 관제도 같이 새것이 되며, "
                    "껍데기는 space_version이 바뀔 때만 갱신한다"}


def _version_tuple(v):
    try:
        return tuple(int(x) for x in str(v).strip().split("."))
    except ValueError:
        return None


def _proxies_from_file(path):
    """KEY=VALUE 프록시 파일에서 http/https/all 프록시만 읽는다."""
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


def _proxies_from_etc_environment(path="/etc/environment"):
    """시스템 프록시 설정을 지금 값으로 다시 읽는다.

    Muse VM의 egress 프록시 자격은 교체될 수 있어, 오래 사는 릴레이
    프로세스가 시작 때 받은 환경변수 프록시는 낡아서 실패한다. 값은
    로그·상태에 남기지 않는다.
    """
    return _proxies_from_file(path)


def _proxy_candidates(proxy_file=None, etc_path="/etc/environment"):
    """재시도 순서: 프록시 파일 → /etc/environment → 직접({}).

    bootstrap/keepalive가 에이전트 환경 프록시를 프록시 파일(600)에
    기록하므로, 서비스 환경에 프록시가 없어도 비콘/자동업데이트가
    닿는다. 빈 후보와 중복 후보는 건너뛴다(직접 시도는 마지막 1회).
    """
    candidates = []
    for proxies in (_proxies_from_file(proxy_file or PROXY_FILE),
                    _proxies_from_etc_environment(etc_path)):
        if proxies and proxies not in candidates:
            candidates.append(proxies)
    candidates.append({})
    return candidates


def _is_tailnet_ipv4(host):
    """테일넷 CGNAT 대역 100.64.0.0/10 IPv4만 허용."""
    parts = str(host or "").split(".")
    if len(parts) != 4:
        return False
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return False
    return (all(0 <= n <= 255 for n in nums) and nums[0] == 100
            and 64 <= nums[1] <= 127)


def _pc_config_load():
    try:
        with open(PC_TOKEN_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def _pc_config_save(cfg):
    """원자적 쓰기 + 600. 토큰 원문은 이 파일 밖으로 나가지 않는다."""
    directory = os.path.dirname(PC_TOKEN_FILE)
    os.makedirs(directory, exist_ok=True)
    tmp = PC_TOKEN_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(cfg).encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, PC_TOKEN_FILE)
    os.chmod(PC_TOKEN_FILE, 0o600)


def _tailnet_proxy_url():
    """Muse VM 테일넷 프록시: egress 프록시 호스트의 포트 3130.

    일반 프록시(3128)로는 테일넷 주소에 닿지 않는다(2026-12-28 실측:
    3128 경유 빈 응답, 3130 경유 health 200). 값은 로그에 남기지 않는다."""
    for proxies in (_proxies_from_file(PROXY_FILE),
                    _proxies_from_etc_environment()):
        for key in ("https", "http", "all"):
            url = proxies.get(key)
            if url:
                return re.sub(r":\d+$", ":3130", url.rstrip("/"))
    env = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if env:
        return re.sub(r":\d+$", ":3130", env.rstrip("/"))
    return None


def _pc_rpc(host, port, token, method, params, timeout=10):
    """냥손PC JSON-RPC 호출. (HTTP 상태, 파싱 결과|None) 반환.

    토큰은 Authorization 헤더로만 보내고 오류·로그에 넣지 않는다."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": params}).encode("utf-8")
    req = Request("http://%s:%d/" % (host, port), data=body, headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer " + token})
    proxy = _tailnet_proxy_url()
    opener = build_opener(
        ProxyHandler({"http": proxy, "https": proxy}) if proxy else {},
        _NoRedirect())
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(8_000_000)
            try:
                return resp.status, json.loads(raw.decode("utf-8"))
            except ValueError:
                return resp.status, None
    except HTTPError as exc:
        return exc.code, None
    except (URLError, OSError):
        return 0, None


def _pc_tool_result(rpc_result):
    """tools/call 응답 content[0].text(JSON 문자열)를 dict로 푼다."""
    try:
        content = rpc_result["result"]["content"]
        if rpc_result["result"].get("isError"):
            return None
        return json.loads(content[0]["text"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _fetch_bytes(url, max_bytes, timeout=15):
    # 리다이렉트 금지: MANIFEST/릴레이 파일은 지정 주소에서만 받는다.
    # 프록시가 본문을 중간에 잘라 주는 실측(2026-12-28, APK 168767 중
    # 49152만 도착)이 있어, 선언 길이보다 짧으면 Range로 이어받는다.
    # 해시 검증은 호출자 게이트라 이어받기가 안전 규칙을 바꾸지 않는다.
    def fetch_once(proxies):
        opener = build_opener(ProxyHandler(proxies), _NoRedirect()) \
            if proxies is not None else build_opener(_NoRedirect())
        data = b""
        total = None
        for _ in range(12):
            headers = {"User-Agent": "nyangson-relay-autoupdate",
                       "Accept-Encoding": "identity"}
            if data:
                headers["Range"] = "bytes=%d-" % len(data)
            req = Request(url, headers=headers)
            try:
                with opener.open(req, timeout=timeout) as resp:
                    if data and getattr(resp, "status", 200) == 200:
                        data = b""  # Range 무시 서버: 처음부터 다시
                    crange = resp.headers.get("Content-Range") or ""
                    m = re.search(r"/(\d+)$", crange)
                    if m:
                        total = int(m.group(1))
                    declared = resp.headers.get("Content-Length")
                    if total is None and declared and declared.isdigit():
                        total = len(data) + int(declared)
                    try:
                        chunk = resp.read(max_bytes + 1 - len(data))
                    except Exception as exc:  # IncompleteRead 등 부분 수신
                        chunk = getattr(exc, "partial", b"") or b""
                        if not chunk:
                            raise URLError("incomplete_body") from exc
                    data += chunk
            except HTTPError as exc:
                if exc.code == 416 and total and len(data) >= total:
                    break
                raise
            if total is not None and len(data) >= total:
                break
            if total is None or len(data) > max_bytes:
                break
        if total is not None and len(data) < total:
            raise URLError("incomplete_body_%d_of_%d" % (len(data), total))
        return data
    try:
        data = fetch_once(None)
    except (URLError, OSError):
        last_exc = None
        for proxies in _proxy_candidates():
            try:
                data = fetch_once(proxies)
                break
            except (URLError, OSError) as exc:
                last_exc = exc
        else:
            raise last_exc
    if len(data) > max_bytes:
        raise ValueError("too_large")
    return data


def _fetch_manifest_json(fetch, manifest_url, attempts=3):
    """MANIFEST JSON을 재시도+gzip/BOM 처리로 읽는다.

    척척이 실측: 업데이트 확인 JSONDecodeError·apk_personalized
    manifest_fetch_failed. 프록시/캐시가 gzip 본문이나 HTML 오류
    페이지를 한 번 섞어 주면 그대로 죽었다. gzip이면 풀고, JSON이
    아니면 캐시 우회 쿼리로 다시 받는다. 서명 검증은 호출자 몫이라
    재시도해도 안전 규칙은 그대로다."""
    # 척척이 재실측(0.10.69): char 7322 = signed_payload_b64 값 시작점.
    # 그 뒤 어디서 잘려도 "Unterminated string char 7322"가 된다.
    # 프록시가 gzip을 풀면서 Content-Length(압축 길이)를 안 고치면
    # 본문이 압축 길이만큼만 와서 정확히 이렇게 잘린다. 그래서
    # _fetch_bytes는 Accept-Encoding: identity로 변환 자체를 막고,
    # 그래도 잘리면 공식 Pages의 raw 미러로 폴백한다(서명 검증이
    # 호출자 게이트라 미러를 써도 안전 규칙은 그대로다).
    urls = [manifest_url]
    if "forsys02.github.io/jarvis-phone/" in manifest_url:
        urls.append("https://raw.githubusercontent.com/forsys02/"
                    "jarvis-phone/main/docs/MANIFEST.json")
    last = None
    for i in range(max(attempts, len(urls) + 1)):
        url = urls[min(i, len(urls) - 1)] if i < 2 else urls[-1]
        if i == 1 and len(urls) == 1:
            sep = "&" if "?" in url else "?"
            url = url + sep + "nyangson_retry=1"
        try:
            raw = fetch(url, 256 * 1024)
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            text = raw.decode("utf-8-sig").strip()
            if not text.startswith("{"):
                raise ValueError("manifest_not_json")
            return json.loads(text)
        except Exception as exc:
            last = exc
            if i + 1 < max(attempts, len(urls) + 1):
                time.sleep(0.4 * (i + 1))
    raise last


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

    def __init__(self, relay, manifest_url=None, interval=1800,
                 initial_delay=20, target_path=None, fetch=None,
                 restart=None, manifest_verifier=None):
        self.relay = relay
        self.manifest_url = manifest_url or UPDATE_MANIFEST_URL
        self.interval = max(60, int(interval))
        self.initial_delay = max(0, int(initial_delay))
        self.target_path = os.path.abspath(target_path or __file__)
        self.fetch = fetch or _fetch_bytes
        self.restart = restart or self._exec_restart
        # 기본은 고정 공개키 서명 검증. 테스트만 임시 검증기를 주입한다.
        self.manifest_verifier = manifest_verifier or verify_manifest_signature
        self._stop = threading.Event()

    def _exec_restart(self):
        os.execv(sys.executable,
                 [sys.executable, self.target_path] + sys.argv[1:])

    def _record(self, result, pending=None, extra=None):
        self.relay.autoupdate_state.update({
            "enabled": True, "last_check_at": _now(),
            "last_result": result, "pending_version": pending})
        if extra:
            self.relay.autoupdate_state.update(extra)
        return result

    @staticmethod
    def _url_allowed(url, manifest_url):
        u, m = urlparse(url), urlparse(manifest_url)
        if u.hostname != m.hostname:
            return False
        if u.scheme == "https":
            return True
        return u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1")

    def _sync_supervisor(self, manifest):
        """감독자 파일도 릴레이와 한 세트로 챙긴다.

        2026-12-24 실측 구멍: relay.py만 자동 업데이트되고
        tunnel_supervisor.py가 없거나 옛것이면 내장 감독자 스레드가
        ensure를 못 돌려 터널이 죽은 채 관제만 확인 실패로 남았다.
        MANIFEST supervisor_sha256이 일치할 때만
        ~/.config/nyangson/tunnel_supervisor.py로 원자 교체한다.
        실패해도 릴레이 업데이트 자체는 막지 않는다."""
        want = str(manifest.get("supervisor_sha256") or "").lower()
        url = urljoin(self.manifest_url,
                      str(manifest.get("supervisor_url") or ""))
        if not re.fullmatch(r"[0-9a-f]{64}", want) \
                or not self._url_allowed(url, self.manifest_url):
            return "supervisor_manifest_missing"
        dest = os.path.join(os.path.expanduser("~"), ".config",
                            "nyangson", "tunnel_supervisor.py")
        try:
            with open(dest, "rb") as f:
                if hashlib.sha256(f.read()).hexdigest() == want:
                    return "supervisor_up_to_date"
        except OSError:
            pass
        try:
            data = self.fetch(url, 2 * 1024 * 1024)
            if hashlib.sha256(data).hexdigest() != want:
                return "supervisor_hash_mismatch"
            compile(data.decode("utf-8"), dest, "exec")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = dest + ".update-tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, dest)
            return "supervisor_updated"
        except Exception as exc:
            return "supervisor_sync_failed:" + type(exc).__name__

    def check_once(self):
        try:
            manifest = _fetch_manifest_json(self.fetch, self.manifest_url)
        except Exception as exc:  # 네트워크/JSON 실패는 조용히 다음 주기
            reason = str(getattr(exc, "reason", exc))[:80]
            return self._record("check_failed:%s:%s"
                                % (type(exc).__name__, reason))
        # 서명 검증 실패/누락(옛 무서명 MANIFEST 포함)이면 업데이트와
        # 감독자 동기화 모두 거부한다. payload 안 값만 신뢰한다.
        payload = self.manifest_verifier(manifest)
        if not isinstance(payload, dict):
            return self._record("manifest_signature_invalid")
        manifest = payload
        # 릴레이가 최신이어도 감독자 파일은 매번 맞춘다(위 구멍 방지).
        # 감독자 해시도 서명된 payload 기준이다.
        self.relay.autoupdate_state["supervisor_sync"] = \
            self._sync_supervisor(manifest)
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
            diff = {"previous_version": VERSION,
                    "new_version": new_version,
                    "previous_sha256":
                        hashlib.sha256(old).hexdigest(),
                    "new_sha256": want_hash,
                    "last_update_at": _now(),
                    "backup": os.path.basename(backup)}
        except Exception as exc:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return self._record("apply_failed:" + type(exc).__name__,
                                new_version)
        self._record("updated_to_" + new_version, extra=diff)
        try:
            self.restart()  # 성공하면 돌아오지 않는다
        except Exception:
            try:  # 재시작 실패: 백업으로 되돌리고 옛 버전으로 계속
                os.replace(backup, self.target_path)
            except OSError:
                pass
            diff = dict(diff, rolled_back_at=_now())
            return self._record("restart_failed_rolled_back", new_version,
                                extra=diff)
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


CONTROL_PORT = int(os.environ.get("RELAY_CONTROL_PORT", "8788"))


def make_handler(relay: Relay, local_control=False):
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

        def _e2e_requested(self):
            return self.headers.get("X-Nyangson-E2E", "").strip() == "1"

        def _token(self):
            auth = self.headers.get("Authorization", "")
            return auth[7:].strip() if auth.lower().startswith("bearer ") else None

        def _muse_pair(self):
            """뮤즈 API 공통 가드: 출발지 바인딩 + muse_token.
            실패하면 오류 응답을 보내고 None을 돌려준다."""
            if not local_origin_ok(self.client_address[0], self.headers):
                self._send(403, {"error": "origin_not_bound"})
                return None
            pair = relay.pair_for_muse(self._token())
            if not pair:
                self._send(401, {"error": "bad_muse_token"})
            return pair

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            if path == "/health":
                qs = parse_qs(parsed.query)
                lite = qs.get("lite", ["0"])[0] in ("1", "true", "yes")
                # 상세는 관리자 토큰 Bearer가 맞을 때만. 루프백만으로는
                # 열지 않는다(터널 너머 요청도 루프백으로 보일 수 있다).
                return self._send(200, relay.health(
                    lite=lite, admin=relay.admin_token_ok(self._token())
                    and local_origin_ok(self.client_address[0],
                                        self.headers)))
            if path == "/identity":
                # 토큰 없이 호출한다(신원 확인이 토큰 전송보다 먼저다).
                # proof는 nonce HMAC이라 재사용할 수 없다.
                qs = parse_qs(parsed.query)
                result, err = relay.identity(
                    qs.get("pair_id", [None])[0], qs.get("nonce", [None])[0])
                return self._send(err[0], {"error": err[1]}) if err \
                    else self._send(200, result)
            if local_control and path not in ("/control/ui", "/control/state", "/health"):
                return self._send(404, {"error": "not_found"})
            if path in ("/control/ui", "/control/state"):
                # 터널이 닿는 본 포트에서는 관리자 토큰 필수(터널 너머
                # 요청도 루프백으로 보인다). 공간 전용 로컬 포트(8788,
                # 127.0.0.1 바인딩·터널 미연결)에서는 토큰 없이 연다:
                # 공간 샌드박스는 토큰 파일을 못 읽고 토큰은 수시로
                # 바뀌어 버튼이 폰에 닿지 않았다(2026-12-25 실측).
                if not local_control and not (relay.admin_token_ok(self._token())
                        and local_origin_ok(self.client_address[0],
                                            self.headers)):
                    return self._send(403, {"error": "admin_only"})
                if path == "/control/ui":
                    return self._send(200, {
                        "ok": True, "relay_version": VERSION,
                        "ui_version": VERSION,
                        "shell_version": BLUEPRINT_VERSION,
                        "html": CONTROL_UI_HTML})
                return self._send(200, relay.control_state())
            if path == "/pc/stream":
                if not relay.pc_token_ok(self._token()):
                    return self._send(401, {"error": "bad_pc_token"})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    beats = 0
                    while True:
                        PC_LAST_SEEN[0] = time.time()
                        if PC_QUEUE:
                            task = PC_QUEUE.pop(0)
                            self.wfile.write(("data: " + json.dumps(task) + "\n\n").encode())
                            self.wfile.flush()
                        elif beats % 100 == 0:
                            self.wfile.write(b": heartbeat\n\n")
                            self.wfile.flush()
                        beats += 1
                        time.sleep(0.05)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            if path == "/pc/next":
                if not relay.pc_token_ok(self._token()):
                    return self._send(401, {"error": "bad_pc_token"})
                PC_LAST_SEEN[0] = time.time()
                return self._send(200, {"task": PC_QUEUE.pop(0) if PC_QUEUE else None})
            if path.startswith("/pc/result/"):
                if not relay.admin_ok(self._token(), self.client_address[0], self.headers):
                    return self._send(403, {"error": "admin_only"})
                rid = path.rsplit("/", 1)[-1]
                return self._send(200, {"result": PC_RESULTS.get(rid),
                                        "pc_last_seen": PC_LAST_SEEN[0]})
            if path == "/pairs":
                if not relay.admin_ok(self._token(), self.client_address[0], self.headers):
                    return self._send(403, {"error": "admin_only"})
                return self._send(200, relay.pairs_list())
            if path == "/status":
                if not relay.admin_ok(self._token(), self.client_address[0], self.headers):
                    return self._send(403, {"error": "admin_only"})
                return self._send(200, relay.status())
            if path == "/tasks/next":
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                relay.touch_device(pair, self.headers.get("X-Nyangson-Version"))
                if self._e2e_requested():
                    # 작업 전달 전에 비밀 존재를 확인한다(전달 후 암호화
                    # 실패로 작업이 delivered에 묶이는 것 방지).
                    with relay.store.lock:
                        if not relay._e2e_secret_bytes_locked(
                                pair["pair_id"]):
                            return self._send(
                                409, {"error": "e2e_secret_missing"})
                qs = parse_qs(parsed.query)
                try:
                    timeout = float(qs.get("timeout", ["5"])[0])
                except ValueError:
                    timeout = 5.0
                task = relay.task_next(pair, max(0.0, min(timeout, 10.0)))
                if task is None:
                    return self._send(204)
                if self._e2e_requested():
                    try:
                        task = relay.e2e_encrypt_for_pair(pair, task, "task")
                    except ValueError as exc:
                        return self._send(409, {"error": str(exc)})
                return self._send(200, task)
            qs = parse_qs(parsed.query)
            try:
                timeout = max(0.0, min(float(qs.get("timeout", ["0"])[0]), 10.0))
            except ValueError:
                timeout = 0.0
            if path == "/checkpoints":
                pair = self._muse_pair()
                if not pair:
                    return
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
                pair = self._muse_pair()
                if not pair:
                    return
                task, err = relay.task_get(pair, path[len("/tasks/"):], timeout)
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, task)
            return self._send(404, {"error": "not_found"})

        def do_POST(self):
            path = urlparse(self.path).path.rstrip("/") or "/"
            body = self._body()
            if body is None:
                return self._send(400, {"error": "bad_json_or_too_large"})
            if local_control and path != "/control/action":
                return self._send(404, {"error": "not_found"})
            if path == "/control/action":
                if not local_control and not (relay.admin_token_ok(self._token())
                        and local_origin_ok(self.client_address[0],
                                            self.headers)):
                    return self._send(403, {"error": "admin_only"})
                result, err = relay.control_action(
                    body.get("action"), body)
                return self._send(err[0], {"error": err[1]}) if err \
                    else self._send(200, result)
            if path == "/pc/call":
                if not relay.admin_ok(self._token(), self.client_address[0], self.headers):
                    return self._send(403, {"error": "admin_only"})
                import uuid as _uuid
                task = {"id": _uuid.uuid4().hex, "tool": body.get("tool"),
                        "arguments": body.get("arguments") or {}}
                PC_QUEUE.append(task)
                return self._send(201, {"id": task["id"], "queued": len(PC_QUEUE),
                                        "pc_last_seen": PC_LAST_SEEN[0]})
            if path == "/pc/result":
                if not relay.pc_token_ok(self._token()):
                    return self._send(401, {"error": "bad_pc_token"})
                PC_LAST_SEEN[0] = time.time()
                PC_RESULTS[str(body.get("id"))] = body.get("result")
                return self._send(200, {"ok": True})
            if path == "/pair/new":
                if not relay.admin_ok(self._token(), self.client_address[0], self.headers):
                    return self._send(403, {"error": "admin_only"})
                return self._send(201, relay.pair_new(
                    body.get("relay_url"), body.get("rendezvous_url")))
            if path == "/rendezvous/pointer":
                # Admin-only like /pair/new: never expose via public proxy.
                if not relay.admin_ok(self._token(), self.client_address[0], self.headers):
                    return self._send(403, {"error": "admin_only"})
                pointer, err = relay.rendezvous_pointer(
                    body.get("relay_url"), body.get("pair_id"))
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, pointer)
            if path == "/autoupdate/check":
                # 관제 백엔드가 옛 버전을 봤을 때 30분 주기를 기다리지
                # 않고 즉시 확인을 찌른다. 관리자 전용, 공개 금지.
                if not relay.admin_ok(self._token(), self.client_address[0], self.headers):
                    return self._send(403, {"error": "admin_only"})
                trigger = getattr(relay, "autoupdate_trigger", None)
                if trigger is None:
                    return self._send(200, {"ok": False,
                                            "error": "autoupdate_disabled",
                                            "autoupdate": dict(relay.autoupdate_state)})
                threading.Thread(target=trigger, daemon=True,
                                 name="relay-autoupdate-now").start()
                return self._send(202, {"ok": True, "started": True,
                                        "autoupdate": dict(relay.autoupdate_state)})
            if path == "/rendezvous/publish":
                # keepalive/ensure용 전체 재송출. 관리자 전용, 공개 금지.
                if not relay.admin_ok(self._token(), self.client_address[0], self.headers):
                    return self._send(403, {"error": "admin_only"})
                public = (body.get("relay_url")
                          or os.environ.get("RELAY_PUBLIC_URL") or "")
                return self._send(200, relay.publish_all_board(
                    public, force=bool(body.get("force"))))
            if path == "/pairs/cleanup":
                if not relay.admin_ok(self._token(), self.client_address[0], self.headers):
                    return self._send(403, {"error": "admin_only"})
                return self._send(200, relay.pairs_cleanup())
            if path == "/pair/revoke":
                pair = relay.pair_for_device(self._token())
                if pair:
                    result, err = relay.pair_revoke(pair["pair_id"])
                elif relay.admin_ok(self._token(), self.client_address[0], self.headers):
                    if not body.get("pair_id"):
                        return self._send(400, {"error": "pair_id_required"})
                    result, err = relay.pair_revoke(body.get("pair_id"))
                else:
                    return self._send(401, {"error": "bad_device_token"})
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, result)
            if path == "/pair/rotate":
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                old_secret = None
                if self._e2e_requested():
                    with relay.store.lock:
                        old_secret = relay._e2e_secret_bytes_locked(
                            pair["pair_id"])
                    if not old_secret:
                        return self._send(409,
                                          {"error": "e2e_secret_missing"})
                result, err = relay.pair_rotate(pair)
                if err:
                    return self._send(err[0], {"error": err[1]})
                if old_secret:
                    # 새 토큰·비밀은 옛 비밀로 암호화해 돌려준다.
                    result = e2e_encrypt_envelope(
                        pair["pair_id"], old_secret, result, "hello")
                return self._send(200, result)
            if path == "/pair/claim":
                result, err = relay.pair_claim(
                    body.get("code"), body.get("device"),
                    self.client_address[0],
                    self.headers.get("X-Nyangson-Version"),
                    e2e_claim=body.get("e2e_claim") in (1, True, "1"),
                    device_fp_hash=body.get("device_fp_hash"),
                    bind_password=body.get("bind_password"),
                    device_model=(body.get("device_model")
                                  or body.get("bind_model")))
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, result)
            if path == "/hello":
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                e2e = body.get("e2e") == 1 or self._e2e_requested()
                if e2e:
                    try:
                        body = relay.e2e_decrypt_for_pair(pair, body, "hello")
                    except ValueError as exc:
                        return self._send(400, {"error": str(exc)})
                result = relay.device_hello(
                    pair, body, self.headers.get("X-Nyangson-Version"))
                if e2e:
                    try:
                        result = relay.e2e_encrypt_for_pair(
                            pair, result, "hello")
                    except ValueError as exc:
                        return self._send(409, {"error": str(exc)})
                return self._send(200, result)
            if path == "/checkpoints":
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                relay.touch_device(pair, self.headers.get("X-Nyangson-Version"))
                return self._send(201, relay.checkpoint_create(pair, body))
            if path.startswith("/checkpoints/") and path.endswith("/decision"):
                pair = self._muse_pair()
                if not pair:
                    return
                cp_id = path[len("/checkpoints/"):-len("/decision")]
                cp, err = relay.checkpoint_decide(pair, cp_id, body)
                return self._send(err[0], {"error": err[1]}) if err else self._send(200, cp)
            if path == "/tasks":
                pair = self._muse_pair()
                if not pair:
                    return
                task, err = relay.task_create(pair, body)
                return self._send(err[0], {"error": err[1]}) if err else self._send(201, task)
            if path.startswith("/tasks/") and path.endswith("/result"):
                pair = relay.pair_for_device(self._token())
                if not pair:
                    return self._send(401, {"error": "bad_device_token"})
                relay.touch_device(pair, self.headers.get("X-Nyangson-Version"))
                task_id = path[len("/tasks/"):-len("/result")]
                e2e = body.get("e2e") == 1 or self._e2e_requested()
                if e2e:
                    try:
                        body = relay.e2e_decrypt_for_pair(pair, body, "result")
                    except ValueError as exc:
                        # 복호화 실패는 평문 폴백 없이 거부한다.
                        return self._send(400, {"error": str(exc)})
                task, err = relay.task_result(pair, task_id, body)
                if err:
                    return self._send(err[0], {"error": err[1]})
                if e2e:
                    try:
                        task = relay.e2e_encrypt_for_pair(pair, task, "result")
                    except ValueError as exc:
                        return self._send(409, {"error": str(exc)})
                return self._send(200, task)
            return self._send(404, {"error": "not_found"})

    return Handler


def _load_supervisor():
    """tools/tunnel_supervisor.py를 같은 폴더/설정 폴더에서 찾는다."""
    import importlib.util
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [os.path.join(here, "tunnel_supervisor.py"),
                  os.path.join(os.path.expanduser("~"), ".config",
                               "nyangson", "tunnel_supervisor.py"),
                  os.path.join(here, "..", "tools", "tunnel_supervisor.py")]
    for path in candidates:
        if os.path.exists(path):
            try:
                spec = importlib.util.spec_from_file_location(
                    "nyangson_tunnel_supervisor", path)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            except Exception:
                return None
    return None


ADMIN_TOKEN_FILE = os.environ.get(
    "RELAY_ADMIN_TOKEN_FILE",
    os.path.join(os.path.expanduser("~"), ".config", "nyangson", "admin-token"))


def load_or_create_admin_token():
    """환경변수 우선, 없으면 파일(600)에서 읽고 없으면 자동 생성.
    공간 백엔드·감독자·도구는 이 파일을 읽어 관리자 호출한다."""
    env = os.environ.get("RELAY_ADMIN_TOKEN")
    if env:
        return env
    try:
        with open(ADMIN_TOKEN_FILE, encoding="utf-8") as f:
            token = f.read().strip()
        if token:
            return token
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    os.makedirs(os.path.dirname(ADMIN_TOKEN_FILE), exist_ok=True)
    fd = os.open(ADMIN_TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    return token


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
    board = None if os.environ.get("RELAY_BOARD", "1") == "0" \
        else BoardClient()
    relay = Relay(data,
                  pair_ttl=int(os.environ.get("RELAY_PAIR_TTL", "600")),
                  task_ttl=int(os.environ.get("RELAY_TASK_TTL", "600")),
                  admin_token=load_or_create_admin_token(),
                  result_ttl=int(os.environ.get("RELAY_RESULT_TTL", "3600")),
                  board_client=board)
    if "--publish-board" in sys.argv[1:]:
        # ensure/keepalive에서 부르는 재송출 CLI. 주소 인자가 없으면
        # RELAY_PUBLIC_URL을 쓴다. 결과 JSON만 출력(토큰 없음).
        args = [a for a in sys.argv[1:] if a != "--publish-board"]
        public = args[0] if args else os.environ.get("RELAY_PUBLIC_URL", "")
        # 상태 파일 동시 덮어쓰기 방지(높음 9): CLI는 실행 중 릴레이에
        # HTTP로만 요청한다. 릴레이가 안 떠 있으면 명확히 실패.
        import urllib.request as _u
        body = json.dumps({"relay_url": public}).encode("utf-8")
        req = _u.Request("http://127.0.0.1:%d/rendezvous/publish" % port,
                         method="POST", data=body)
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", "Bearer " + relay.admin_token)
        try:
            with _u.urlopen(req, timeout=20) as resp:
                print(resp.read().decode("utf-8"))
        except Exception as e:
            print(json.dumps({"ok": False, "error": type(e).__name__,
                              "hint": "릴레이가 떠 있어야 해요(HTTP 경유만)"},
                             ensure_ascii=False))
            sys.exit(1)
        return
    server = ThreadingHTTPServer((host, port), make_handler(relay))
    # 공간 전용 로컬 관제 포트: 127.0.0.1에만 바인딩하고 터널은 본
    # 포트만 포워딩하므로 공개 주소로는 닿지 않는다. 토큰 파일 읽기
    # 없이 공간 버튼이 닿게 하는 구조(토큰 교체와 무관).
    if CONTROL_PORT and CONTROL_PORT != port:
        try:
            control_server = ThreadingHTTPServer(
                ("127.0.0.1", CONTROL_PORT),
                make_handler(relay, local_control=True))
            threading.Thread(target=control_server.serve_forever,
                             daemon=True, name="relay-control-local").start()
        except OSError as exc:
            print(json.dumps({"ok": False,
                              "error": "control_port_bind_failed",
                              "control_port": CONTROL_PORT,
                              "detail": type(exc).__name__},
                             ensure_ascii=False))
    public = (os.environ.get("RELAY_PUBLIC_URL") or "").strip().rstrip("/")
    # 감독자 본체는 릴레이 내장 스레드(99 검토 높음 2): Muse VM엔
    # OS crontab/user systemd가 없어 외부 cron 상주가 안 된다.
    # 15초마다 터널 감독자 ensure를 돌려 죽음/회전 시 새 터널+비콘
    # 송출+상태 파일 갱신까지 자동. 비콘(board) 꺼짐과 무관하게 돈다.
    # 2026-12-24 구멍 수정: 감독자 모듈을 시작 때 한 번만 읽으면 파일이
    # 나중에 생겨도(자동업데이트 동기화) 영영 못 쓰고, 설정 파일이
    # 비어 있으면 ensure가 아예 안 돌아 터널이 죽은 채 남았다.
    # 이제 매 틱 모듈 존재를 다시 확인하고(없으면 재로드 시도),
    # 설정이 비면 기본값(localhost-run, 이 릴레이 포트)으로 돈다.
    def supervisor_loop():
        sup = None
        while True:
            try:
                if sup is None:
                    sup = _load_supervisor()
                if sup is not None:
                    cfg = sup.load_json(sup.expand(os.environ.get(
                        "RELAY_SUPERVISOR_CONFIG",
                        str(sup.DEFAULT_CONFIG)))) or {}
                    cfg.setdefault("provider", "localhost-run")
                    cfg.setdefault("local_url",
                                   "http://127.0.0.1:%d" % port)
                    sup.ensure(sup.validate_config(cfg))
            except Exception:
                sup = None  # 다음 틱에 모듈부터 다시 읽는다
            time.sleep(15)
    threading.Thread(target=supervisor_loop, daemon=True,
                     name="tunnel-supervisor").start()
    if board:
        # 미아 찾기 게시판 광고 루프: 감독자와 따로 돈다. 감독자가
        # pending에 멈춰도 비콘 광고는 주기적으로 확실히 재송출되고,
        # 상태 파일의 새 주소가 닿으면 그 주소를 광고한다.
        def beacon_advertise_loop():
            while True:
                try:
                    relay.advertise_board_once(fallback_url=public or None)
                except Exception:
                    pass
                time.sleep(60)
        threading.Thread(target=beacon_advertise_loop, daemon=True,
                         name="beacon-advertise").start()
    def retention_loop():
        while True:
            try:
                relay.cleanup_once()
            except Exception:
                pass
            time.sleep(600)
    threading.Thread(target=retention_loop, daemon=True,
                     name="retention-cleanup").start()
    if os.environ.get("RELAY_AUTOUPDATE", "1") != "0":
        updater = SelfUpdater(
            relay,
            interval=int(os.environ.get("RELAY_AUTOUPDATE_INTERVAL", "1800")),
            initial_delay=int(os.environ.get(
                "RELAY_AUTOUPDATE_INITIAL_DELAY", "20")))
        relay.autoupdate_trigger = updater.check_once
        updater.start()
    print(f"jarvis relay {VERSION} listening on {host}:{port} data={data}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
