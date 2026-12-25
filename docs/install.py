#!/usr/bin/env python3
"""냥손 설치 스크립트 — 소스 복제 방식으로 똑같은 틀을 깐다.

설계도만 보고 설치 Muse가 파일 배치·런처·설정을 손으로 재구현하면
설치마다 어긋난다(설치 경로·토큰 위치·상주 파일 누락 실측). 그래서
설치 본체는 이 스크립트다: 서명 MANIFEST를 검증한 뒤, 해시가 일치하는
소스 파일 그대로를 설치 지도 규격 위치에 깔고 릴레이를 기동해 health
버전 일치를 확인한다. 설치 Muse는 이 스크립트 실행, 승인, 크론 등록,
관제 공간 생성, 페어링만 맡고 파일 배치를 임의로 판단하지 않는다.
설계도(docs/blueprint.md)는 이해·수정용이다.

사용 (자기 VM에서):
  curl -fsSL https://forsys02.github.io/jarvis-phone/install.py -o /tmp/install.py
  python3 /tmp/install.py
  # 내려받은 install.py 자체는 서명 MANIFEST install_sha256과 대조한
  # 뒤에만 실행한다(설치 안내의 한 줄 명령이 그 대조까지 한다).

하는 일:
  1. MANIFEST RSA-3072 서명 검증. 실패/누락이면 아무것도 깔지 않는다.
  2. relay/bootstrap/keepalive/supervisor/diagnose/install 파일을 전부
     내려받아 서명 payload의 sha256과 대조한다. 하나라도 다르면
     아무것도 교체하지 않는다(전부 검증 후에만 배치).
  3. 설치 지도 규격 그대로 배치한다:
       ~/jarvis-phone-relay/relay.py + run-relay.sh(내용 규격 고정)
       ~/.config/nyangson/{bootstrap_relay,keepalive,tunnel_supervisor,
                           diagnose,install}.py 상주
       ~/.config/nyangson/admin-token (없으면 생성 600, 있으면 유지)
       ~/.config/nyangson/proxy.env (환경 프록시 기록 600, 값 출력 금지)
       ~/.config/nyangson/relay-state.json (없으면 빈 자리, 있으면 유지)
       ~/.config/nyangson/supervisor.json (없으면 규격 기본값, 있으면 유지)
     기존 설치본의 데이터(relay_data.json·비밀 파일)·페어링·토큰은
     보존하고 코드 파일만 해시 일치본으로 교체한다(다르면 백업 남김).
     멱등: 두 번 실행해도 같은 결과다.
  4. 릴레이 기동(run-relay.sh) + health relay_version 일치 확인.
     이미 같은 버전이 돌고 있으면 중복 기동하지 않는다.
  5. 터널 감독자 ensure 한 번(감독자 본체는 릴레이 내장 스레드).
     --skip-tunnel이면 건너뛰고 다음 단계로 출력한다.
  6. 스크립트가 직접 못 만드는 것(keepalive 크론은 Muse 런타임 예약
     작업, 관제 공간 껍데기, 페어링)은 복사 가능한 본문·다음 단계로
     JSON에 출력한다. 설치 Muse는 그 본문을 그대로 등록한다.

출력: stdout JSON 한 덩어리 + stderr 한 줄 요약. 비밀 값은 출력하지
않는다. 종료 코드 0=설치·기동 확인, 1=실패(사유는 JSON error).
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

INSTALL_VERSION = "1"
DEFAULT_MANIFEST = "https://forsys02.github.io/jarvis-phone/MANIFEST.json"

# ---- MANIFEST 서명 검증 (bootstrap_relay.py와 같은 규격) --
SIGNING_KEY_FINGERPRINT = \
    "25528c1463c93d5620cc378aa59ec54338780c44fd97060206018412a1dcdb1e"
SIGNING_PUBLIC_EXPONENT = 65537
SIGNING_PUBLIC_MODULUS = int(
    "d16096c69f208787d028c0786a35f7bf0fcb5a614f15b10fcc49f0eb3f095a15774a658bd5331eee5e4669ba95c18f9c4bd35e0372e18e8b4b1ee391ae0574461a248c8898a32198cff244844d0638b498f8616a6815fac6c29c2314b402c3b1463f2da718040499945a67de09e1e28cb1bf5d8c6da6adf01266feb0d9966f5fc70ba7d3446318c786e0cba8b46c1ebce5e683eaff710d40517baf66382ecf1c54a785182d743c8a4a3da2cdec7e9caf00659122a122899e87030bf32e114318a1563c9e9335cfa5b8634e82b243fe91c11712917c0e20fb16411ea0b1d64b4a6e9c170e54db0f7858ee2a32c6b6895f6c3e63c9863f7e6f3f33663c4f717ca3226c175bc29f387600f1c96dc7f66bd7cdff7fe078eeb3f94a17e2f6833ed2df51e579f89fd9fbb20b9ea630cd414fc41bec1d6a1527d6c30865acfab2a6e6ba0412303bd1ff4fc5154c8c7debb58111a7fdd85fe84e5d559aad09e3bd655abf7d744a936c014de5a316fd9f268a1b9ea31c8c50f82adf6d05de99cd42d4b883",
    16)
_SIGNATURE_FIELDS = ("signature", "signature_b64", "signed_payload_b64")
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex(
    "3031300d060960864801650304020105000420")


def manifest_payload_bytes(manifest):
    payload = {k: v for k, v in manifest.items()
               if k not in _SIGNATURE_FIELDS}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def verify_manifest_signature(manifest, modulus=None, exponent=None,
                              fingerprint=None):
    """서명이 맞으면 payload dict, 아니면 None (bootstrap과 동일)."""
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
        signature = base64.b64decode(manifest["signature_b64"],
                                     validate=True)
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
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
    expected = b"\x00\x01" + b"\xff" * padding_len + b"\x00" + digest_info
    if not hmac.compare_digest(encoded, expected):
        return None
    return payload


# 설치 지도 규격: (MANIFEST url 필드, sha 필드, 배치 상대경로, 권한)
# 상대경로는 홈 기준. relay만 ~/jarvis-phone-relay/, 나머지는
# ~/.config/nyangson/ 상주다.
FILES = (
    ("relay_url", "relay_sha256", "jarvis-phone-relay/relay.py", 0o644),
    ("bootstrap_url", "bootstrap_sha256",
     ".config/nyangson/bootstrap_relay.py", 0o644),
    ("keepalive_url", "keepalive_sha256",
     ".config/nyangson/keepalive.py", 0o644),
    ("supervisor_url", "supervisor_sha256",
     ".config/nyangson/tunnel_supervisor.py", 0o644),
    ("diagnose_url", "diagnose_sha256",
     ".config/nyangson/diagnose.py", 0o644),
    ("install_url", "install_sha256",
     ".config/nyangson/install.py", 0o644),
    # 관제 껍데기 소스 번들(프론트+백엔드): 공간 생성 때 해시 검증된
    # 이 상주본을 그대로 복사한다. 손구현·상태 미러 금지.
    ("control_shell_url", "control_shell_sha256",
     ".config/nyangson/control-shell/control-shell-reference.tsx", 0o644),
    ("control_backend_url", "control_backend_sha256",
     ".config/nyangson/control-shell/control-shell-backend-reference.ts",
     0o644),
)

# 런처 내용 규격 고정. install.py가 생성하고, 내용이 다르면 백업 후
# 이 내용으로 되돌린다(설치마다 런처가 달라지는 어긋남 방지).
RUN_RELAY_SH = """#!/bin/sh
# 냥손 릴레이 런처 — install.py가 생성하는 규격 파일. 직접 고치지 마세요.
# 고칠 일이 있으면 환경변수로 덮어쓰세요(아래 기본값은 환경이 우선).
set -eu
cd "$(dirname "$0")"
export RELAY_PORT="${RELAY_PORT:-8787}"
export RELAY_CONTROL_PORT="${RELAY_CONTROL_PORT:-8788}"
export RELAY_HOST="${RELAY_HOST:-127.0.0.1}"
export RELAY_DATA="${RELAY_DATA:-$PWD/relay_data.json}"
export RELAY_ADMIN_TOKEN_FILE="${RELAY_ADMIN_TOKEN_FILE:-$HOME/.config/nyangson/admin-token}"
export RELAY_PROXY_FILE="${RELAY_PROXY_FILE:-$HOME/.config/nyangson/proxy.env}"
export RELAY_STATE_FILE="${RELAY_STATE_FILE:-$HOME/.config/nyangson/relay-state.json}"
export PYTHONUNBUFFERED="${PYTHONUNBUFFERED:-1}"
exec python3 "$PWD/relay.py"
"""

KEEPALIVE_CRON = {
    "id": "nyangson-keepalive",
    "interval": "1m",
    "runtime": "Muse 런타임 예약 작업(OS crontab 아님)",
    "body": ("냥손 keepalive: python3 ~/.config/nyangson/keepalive.py "
             "한 줄만 실행한다. 종료 코드 0이면 조용히 끝내고, 1이면 "
             "reason 한 줄만 보고한다. 매분 다운로드·해시 검증·관리자 "
             "토큰 조회 금지."),
}

PROXY_KEYS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


def fetch(url, timeout=20):
    """http(s) URL 또는 로컬 파일 경로(오프라인 미러·테스트)."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme in ("http", "https"):
        req = urllib.request.Request(
            url, headers={"User-Agent": "nyangson-install"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    path = Path(urllib.parse.unquote(parsed.path if parsed.scheme == "file"
                                     else url)).expanduser()
    return path.read_bytes()


def resolve(manifest_url, rel):
    if urllib.parse.urlparse(rel).scheme in ("http", "https", "file"):
        return rel
    if urllib.parse.urlparse(manifest_url).scheme in ("http", "https"):
        return urllib.parse.urljoin(manifest_url, rel)
    return str(Path(manifest_url).expanduser().parent / rel)


def atomic_write(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def place_file(path, data, mode, stamp):
    """규격 파일 배치. 같으면 그대로, 다르면 백업 후 교체.
    반환: 'unchanged' | 'created' | 'replaced'(+백업 경로)."""
    if path.exists():
        if path.read_bytes() == data:
            if (path.stat().st_mode & 0o777) != mode:
                os.chmod(path, mode)
            return "unchanged", None
        backup = path.with_name("%s.bak-%s" % (path.name, stamp))
        backup.write_bytes(path.read_bytes())
        atomic_write(path, data, mode)
        return "replaced", str(backup)
    atomic_write(path, data, mode)
    return "created", None


def ensure_private_file(path, create_bytes):
    """비밀/상태 파일 자리: 있으면 유지(권한만 600으로), 없으면 생성.
    반환: 'kept' | 'created'. 내용은 출력하지 않는다."""
    if path.exists():
        if (path.stat().st_mode & 0o777) != 0o600:
            os.chmod(path, 0o600)
        return "kept"
    atomic_write(path, create_bytes, 0o600)
    return "created"


def write_proxy_file(env, path):
    """환경 프록시를 proxy.env(600)에 기록. 환경에 없으면 기존 파일
    유지, 파일도 없으면 빈 자리만 만든다. 값은 출력하지 않는다."""
    lines = []
    for key in PROXY_KEYS:
        value = env.get(key) or env.get(key.upper())
        if value:
            lines.append("%s=%s" % (key, value))
    if lines:
        data = ("\n".join(lines) + "\n").encode("utf-8")
        if path.exists() and path.read_bytes() == data:
            os.chmod(path, 0o600)
            return "kept"
        atomic_write(path, data, 0o600)
        return "written"
    return ensure_private_file(path, b"")


def health(port, timeout=3):
    # 루프백 조회는 프록시 금지(egress 프록시 환경에서 127.0.0.1이
    # 프록시로 새면 health가 항상 실패로 보인다).
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            "http://127.0.0.1:%d/health?lite=1" % port,
            headers={"User-Agent": "nyangson-install"})
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def relay_processes(relay_path):
    """규격 경로 relay.py 프로세스 pid 목록 (/proc 기준)."""
    pids = []
    proc = Path("/proc")
    if not proc.is_dir():
        return pids
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            argv = [a.decode("utf-8", "replace")
                    for a in (entry / "cmdline").read_bytes().split(b"\0")
                    if a]
            if not argv or "python" not in Path(argv[0]).name:
                continue
            for arg in argv[1:]:
                p = Path(arg)
                if p.name != "relay.py":
                    continue
                if not p.is_absolute():
                    p = Path(os.readlink(entry / "cwd")) / p
                if str(p.resolve()) == str(relay_path.resolve()):
                    pids.append(int(entry.name))
        except Exception:
            continue
    return pids


def stop_pid(pid, timeout=10):
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.2)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def start_relay(home, relay_dir, port, want_version, env,
                force_restart=False, restart_reason=None):
    """릴레이 기동 + health 버전 일치. 이미 같은 버전이면 그대로 둔다.
    단 파일이 교체됐거나 관리자 토큰이 새로 생겼으면(force_restart)
    같은 버전이어도 재시작한다: 옛 프로세스는 옛 코드·옛 토큰을 들고
    있어 관제 detail_unavailable의 원인이 된다."""
    result = {"port": port}
    if force_restart:
        result["restart_reason"] = restart_reason
    before = health(port)
    before_version = None
    if before:
        before_version = str(before.get("relay_version")
                             or before.get("version"))
    result["health_version_before"] = before_version
    pids = relay_processes(relay_dir / "relay.py")
    if before_version == want_version and pids and not force_restart:
        result.update(action="already_running", pid=pids[0],
                      health_version_after=want_version)
        return result
    if before is not None and not pids:
        # 포트를 다른 프로세스가 잡고 있다. 중복 기동하지 않는다.
        result.update(action="port_occupied", pid=None,
                      error="포트 %d를 규격 릴레이가 아닌 프로세스가 "
                            "잡고 있다. 중복 기동하지 않는다." % port)
        return result
    for pid in pids:  # 옛 코드로 도는 규격 릴레이 재시작
        stop_pid(pid)
    run_env = dict(env)
    run_env["HOME"] = str(home)
    run_env.setdefault("RELAY_PORT", str(port))
    log_path = relay_dir / "relay-install.log"
    with open(log_path, "ab") as log:
        proc = subprocess.Popen(
            ["sh", str(relay_dir / "run-relay.sh")],
            cwd=str(relay_dir), env=run_env, stdout=log, stderr=log,
            stdin=subprocess.DEVNULL, start_new_session=True)
    deadline = time.time() + 30
    after_version = None
    while time.time() < deadline:
        now = health(port)
        if now:
            after_version = str(now.get("relay_version")
                                or now.get("version"))
            if after_version == want_version:
                break
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    result.update(action="restarted" if pids else "started",
                  pid=proc.pid, log_path=str(log_path),
                  health_version_after=after_version)
    if after_version != want_version:
        result["error"] = ("기동 후 health 버전이 MANIFEST와 다르다"
                           "(기대 %s, 실제 %s). 로그 %s 확인."
                           % (want_version, after_version, log_path))
    return result


def install(home, manifest, manifest_url=DEFAULT_MANIFEST, env=None,
            port=8787, start=True, skip_tunnel=False, fetch_fn=fetch):
    """서명 검증된 manifest payload로 규격 틀을 깐다.

    manifest는 verify_manifest_signature를 통과한 payload여야 한다
    (main이 검증한다). 전부 내려받아 해시를 대조한 뒤에만 배치한다."""
    home = Path(home).expanduser()
    env = dict(os.environ if env is None else env)
    result = {"ok": False, "install_version": INSTALL_VERSION,
              "home": str(home),
              "versions": {k: manifest.get(k) for k in
                           ("apk_version", "relay_version",
                            "space_version", "protocol_version")}}
    # 1) 전부 내려받아 해시 대조 (하나라도 다르면 아무것도 안 깐다)
    downloads = []
    for url_field, sha_field, rel, mode in FILES:
        url = manifest.get(url_field)
        want_sha = str(manifest.get(sha_field) or "").lower()
        if not url or not want_sha:
            result["error"] = ("MANIFEST에 %s/%s가 없다. 옛 MANIFEST로는 "
                               "소스 복제 설치를 하지 않는다."
                               % (url_field, sha_field))
            result["error_code"] = "manifest_field_missing"
            return result
        try:
            data = fetch_fn(resolve(manifest_url, url))
        except Exception as e:
            result["error"] = "%s 다운로드 실패: %s" % (url_field, e)
            result["error_code"] = "download_failed"
            return result
        if hashlib.sha256(data).hexdigest() != want_sha:
            result["error"] = ("%s 해시가 서명 MANIFEST와 다르다. "
                               "아무것도 교체하지 않는다." % url_field)
            result["error_code"] = "hash_mismatch"
            return result
        downloads.append((rel, data, mode))
    # 2) 규격 배치 (데이터·토큰 보존, 코드만 교체+백업)
    stamp = time.strftime("%Y%m%d%H%M%S")
    relay_dir = home / "jarvis-phone-relay"
    config_dir = home / ".config" / "nyangson"
    relay_dir.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)
    placed = {}
    for rel, data, mode in downloads:
        action, backup = place_file(home / rel, data, mode, stamp)
        placed[rel] = {"action": action}
        if backup:
            placed[rel]["backup"] = backup
    action, backup = place_file(relay_dir / "run-relay.sh",
                                RUN_RELAY_SH.encode("utf-8"), 0o755, stamp)
    placed["jarvis-phone-relay/run-relay.sh"] = {"action": action}
    if backup:
        placed["jarvis-phone-relay/run-relay.sh"]["backup"] = backup
    result["files"] = placed
    # 3) 비밀/상태 자리 (값 출력 금지, 기존 유지)
    result["admin_token_file"] = ensure_private_file(
        config_dir / "admin-token",
        (secrets.token_urlsafe(32) + "\n").encode("utf-8"))
    result["proxy_file"] = write_proxy_file(env, config_dir / "proxy.env")
    result["state_file"] = ensure_private_file(
        config_dir / "relay-state.json", b"{}\n")
    supervisor_cfg = {
        "provider": "localhost-run",
        "local_url": "http://127.0.0.1:%d" % port,
        "state_file": str(config_dir / "relay-state.json"),
    }
    result["supervisor_config"] = ensure_private_file(
        config_dir / "supervisor.json",
        (json.dumps(supervisor_cfg, ensure_ascii=False, indent=2)
         + "\n").encode("utf-8"))
    # 옛 주소 원본 제거(상태 파일 단일 원본 규격)
    legacy = config_dir / "tunnel-url.txt"
    if legacy.exists():
        legacy.unlink()
        result["legacy_tunnel_url_removed"] = True
    # 4) 릴레이 기동 + health 확인
    want_version = str(manifest.get("relay_version"))
    if start:
        reasons = []
        if placed.get("jarvis-phone-relay/relay.py", {}).get(
                "action") == "replaced":
            reasons.append("relay_file_replaced")
        if placed.get("jarvis-phone-relay/run-relay.sh", {}).get(
                "action") == "replaced":
            reasons.append("launcher_replaced")
        if result["admin_token_file"] == "created":
            reasons.append("admin_token_created")
        relay = start_relay(
            home, relay_dir, port, want_version, env,
            force_restart=bool(reasons),
            restart_reason="+".join(reasons) or None)
        result["relay"] = relay
        if relay.get("error"):
            result["error"] = relay["error"]
            result["error_code"] = "relay_start_failed"
            return result
    else:
        result["relay"] = {"action": "skipped", "port": port}
    # 5) 터널 감독자 ensure 한 번 (본체는 릴레이 내장 스레드)
    if start and not skip_tunnel:
        sup_env = dict(env)
        sup_env["HOME"] = str(home)
        try:
            proc = subprocess.run(
                [sys.executable, str(config_dir / "tunnel_supervisor.py"),
                 "--config", str(config_dir / "supervisor.json"), "ensure"],
                capture_output=True, text=True, timeout=70, env=sup_env)
            try:
                sup = json.loads(proc.stdout or "{}")
            except Exception:
                sup = {}
            state = {}
            try:
                state = json.loads(
                    (config_dir / "relay-state.json").read_text(
                        encoding="utf-8"))
            except Exception:
                pass
            result["tunnel"] = {
                "ensure_ok": bool(sup.get("ok")),
                "action": sup.get("action"),
                "public_url": state.get("public_url"),
            }
            if not sup.get("ok"):
                result.setdefault("warnings", []).append(
                    "터널 ensure가 아직 ok가 아니다. 감독자 내장 스레드가 "
                    "15초마다 재시도하니 상태 파일 public_url과 진단 "
                    "JSON으로 확인해라.")
        except Exception as e:
            result["tunnel"] = {"ensure_ok": False, "error": str(e)}
            result.setdefault("warnings", []).append(
                "터널 ensure 실행 실패. 감독자 내장 스레드 재시도와 "
                "진단 JSON으로 확인해라.")
    else:
        result["tunnel"] = {"ensure_ok": None, "action": "skipped"}
    # 6) 스크립트가 못 만드는 것: 복사 가능한 본문·다음 단계
    result["keepalive_cron"] = KEEPALIVE_CRON
    result["next_steps"] = [
        "keepalive 크론 등록: 위 keepalive_cron id·1m·body 그대로 Muse "
        "런타임 예약 작업을 만든다(스크립트는 크론을 직접 만들 수 없다). "
        "이미 있으면 본문·주기만 대조한다.",
        "관제 공간 껍데기: 참조 구현 소스를 그대로 복사해 만든다"
        "(파일 배치·런처를 손으로 재구현하지 않는다).",
        "APK 설치·접근성·배터리 예외는 사용자가 직접, 그 뒤 페어링 "
        "링크 발급과 첫 snapshot.",
        "완료 게이트: python3 ~/.config/nyangson/diagnose.py 실행해 "
        "warnings 0 확인 후에만 완료 선언.",
    ]
    result["ok"] = True
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="냥손 소스 복제 설치 (서명 MANIFEST 검증 후 규격 배치)")
    ap.add_argument("--manifest-url", default=DEFAULT_MANIFEST)
    ap.add_argument("--manifest-file",
                    help="로컬 MANIFEST 파일(서명 검증은 동일하게 한다)")
    ap.add_argument("--home", default=str(Path.home()))
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--no-start", action="store_true",
                    help="파일 배치만 하고 릴레이를 기동하지 않는다")
    ap.add_argument("--skip-tunnel", action="store_true",
                    help="터널 ensure를 건너뛴다(감독자 스레드가 맡음)")
    args = ap.parse_args(argv)

    manifest_url = args.manifest_url
    try:
        if args.manifest_file:
            manifest_url = str(Path(args.manifest_file).expanduser())
            raw = json.loads(Path(manifest_url).read_text(
                encoding="utf-8"))
        else:
            raw = json.loads(fetch(manifest_url).decode("utf-8"))
    except Exception as e:
        print(json.dumps({"ok": False, "error": "MANIFEST 읽기 실패: %s" % e,
                          "error_code": "manifest_fetch_failed"},
                         ensure_ascii=False))
        return 1
    manifest = verify_manifest_signature(raw)
    if manifest is None:
        print(json.dumps(
            {"ok": False,
             "error": "MANIFEST 서명 검증 실패. 아무것도 깔지 않는다.",
             "error_code": "manifest_signature_invalid"},
            ensure_ascii=False))
        return 1
    result = install(args.home, manifest, manifest_url=manifest_url,
                     port=args.port, start=not args.no_start,
                     skip_tunnel=args.skip_tunnel)
    result["manifest_signature"] = "verified"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    relay = result.get("relay") or {}
    print("냥손 설치 %s · 릴레이 %s · health %s" % (
        "완료" if result["ok"] else "실패",
        relay.get("action"), relay.get("health_version_after")),
        file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
