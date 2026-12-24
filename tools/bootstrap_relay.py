#!/usr/bin/env python3
"""옛 릴레이를 최신으로 끌어올리고 죽은 릴레이를 되살리는 부트스트랩.

자동 업데이트가 없는 옛 릴레이(0.10.3 이하), 자동 업데이트가 실패한
릴레이, 그리고 프로세스 자체가 죽어 health가 무응답인 릴레이를
Muse가 설치·업데이트·keepalive 복구할 때 이 스크립트 한 번으로
최신 `relay.py`로 교체·기동하고 health 버전 일치를 실측한다.
keepalive 한 줄(인자 없이 실행)이 죽은 릴레이 복구까지 맡는다.

사용 (자기 VM에서):
  curl -fsSL https://forsys02.github.io/jarvis-phone/bootstrap_relay.py -o /tmp/bootstrap_relay.py
  python3 /tmp/bootstrap_relay.py

하는 일:
  1. 로컬 우선 기동: health가 무응답이고 설치된 relay.py가 있으면
     네트워크를 타기 전에 그 파일로 먼저 띄운다(keepalive 복구:
     relay.py 옆 run-relay.sh가 있으면 그걸로, 없으면 python3
     relay.py로). 복구 경로가 다운로드에 매달리면 다운로드가 끊길
     때(IncompleteRead 실측 2026-12-25 03:18·05:50) 죽은 릴레이를
     못 살리기 때문이다.
  2. MANIFEST를 읽고 RSA-3072 서명(RS256)을 검증한다. 서명 검증
     실패/누락이면 교체하지 않는다(payload 안 값만 신뢰).
     최신 relay_version·relay_sha256은 서명된 payload에서 읽는다.
     다운로드는 IncompleteRead·연결 끊김·타임아웃이면 재시도한다.
  3. 이미 최신(health 버전 일치 + 파일 해시 일치)이면 아무것도 안 한다.
  4. 옛것이면 새 relay.py를 내려받아 SHA-256과 `--check` 실행 검사를
     통과할 때만 백업 후 원자 교체하고, 같은 명령·환경으로 재시작한다.
     프로세스가 없어도 교체 후 기동까지 한다(restart_needed로 끝내지
     않는다).
  5. MANIFEST·다운로드가 재시도해도 실패하면, 로컬 파일로 이미
     살아난 릴레이는 그대로 두고 업데이트만 연기한다
     (update_deferred=true, exit 0). 살아 있는 릴레이를 업데이트
     실패 때문에 죽이지 않는다. 로컬 파일도 없고 다운로드도
     실패하면 exit 1이다.
  6. 교체 후 기동 실패면 옛 파일로 롤백하고 exit 1, 사유·new_pid·
     로그 경로를 JSON에 남긴다. relay_data.json(페어링)은 건드리지
     않는다.

옵션:
  --check-only        교체 없이 최신 여부만 보고 (옛것이면 exit 2)
  --relay-path PATH   돌고 있는 프로세스를 못 찾을 때 교체할 파일 지정
  --pid PID           릴레이 프로세스가 여럿일 때 지정
  --health-url URL    health 주소 직접 지정 (기본: 프로세스 환경의 포트)
  --relay-url URL     공개 릴레이 주소(랑데부 비콘 송출 확인용)
                      (퀵터널 임시 주소면 fixed_address=false로 보고)
  --no-restart        파일만 교체하고 재시작은 하지 않음
  --manifest-url URL  따를 MANIFEST (기본: 공식 Pages)
  --write-proxy-only  에이전트 환경 프록시를 프록시 파일(600)에만 기록
                      (keepalive용, 네트워크 없음)

프록시 자동 챙김: systemd 등 서비스 환경에는 에이전트 환경의 egress
프록시 자격이 없어 릴레이 비콘/자동업데이트 연결이 실패할 수 있다
(2026-12-24 실측). 이 스크립트는 실행할 때마다 에이전트 환경 프록시를
~/.config/nyangson/proxy.env(권한 600)에 기록하고, 릴레이는 재시도 때
그 파일을 먼저 읽는다. keepalive cron에서도 --write-proxy-only를 함께
돌리면 프록시 자격 교체에도 따라간다. 값은 출력·로그에 남기지 않는다.
"""
import argparse
import base64
import hmac
import hashlib
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_MANIFEST = "https://forsys02.github.io/jarvis-phone/MANIFEST.json"
QUICK_TUNNEL_SUFFIXES = (
    ".lhr.life", ".localhost.run", ".pinggy.io", ".serveo.net",
    ".trycloudflare.com", ".loca.lt", ".ngrok-free.app", ".ngrok.io",
)


# ---- MANIFEST 서명 검증 (relay.py/tools/sign_manifest.py와 같은 규격) --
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
    """서명이 맞으면 payload dict, 아니면 None. 서명 없는 옛 MANIFEST도
    거부한다. modulus 등 인자는 테스트 임시 키 전용이다."""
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


PROXY_KEYS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")
DEFAULT_PROXY_FILE = (Path.home() / ".config" / "nyangson" / "proxy.env")


def write_proxy_file(env=None, path=None):
    """에이전트 환경 프록시를 릴레이용 파일(600)에 기록한다.

    환경에 프록시가 하나도 없으면 기존 파일을 건드리지 않는다(서비스
    환경에서 실행돼도 좋은 값을 지우지 않게). 반환은 기록 여부만,
    값은 어디에도 출력하지 않는다.
    """
    env = os.environ if env is None else env
    lines = []
    for key in PROXY_KEYS:
        value = env.get(key) or env.get(key.upper())
        if value:
            lines.append("%s=%s" % (key, value))
    if not lines:
        return False
    path = Path(path) if path else Path(
        env.get("RELAY_PROXY_FILE") or DEFAULT_PROXY_FILE).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return True


_PLACEHOLDER_SUFFIXES = (".example.com", ".example.net", ".example.org",
                         ".example", ".invalid", ".test")


def is_placeholder_url(url):
    host = (urllib.parse.urlparse(url or "").hostname or "").lower().rstrip(".")
    return (host in ("example.com", "example.net", "example.org")
            or host.endswith(_PLACEHOLDER_SUFFIXES))


FETCH_ATTEMPTS = 3
FETCH_RETRY_DELAYS = (0.5, 1.5)


def fetch(url, timeout=10, attempts=FETCH_ATTEMPTS, sleep=time.sleep):
    """다운로드. IncompleteRead·연결 끊김·타임아웃·5xx는 재시도한다.

    2026-12-25 03:18·05:50 실측: MANIFEST 다운로드가 IncompleteRead로
    끊겨 keepalive 복구가 통째로 실패했다. 한 번 끊겼다고 포기하지
    않는다. 4xx(없는 파일 등)는 재시도해도 같으므로 바로 실패한다."""
    if is_placeholder_url(url):
        raise ValueError("placeholder_url")
    last_error = None
    for attempt in range(max(1, attempts)):
        if attempt:
            sleep(FETCH_RETRY_DELAYS[min(attempt - 1,
                                         len(FETCH_RETRY_DELAYS) - 1)])
        req = urllib.request.Request(
            url, headers={"User-Agent": "nyangson-bootstrap"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500:
                raise
            last_error = e
        except (http.client.HTTPException, urllib.error.URLError,
                ConnectionError, TimeoutError, OSError) as e:
            last_error = e
    raise last_error


def fetch_json(url, timeout=10, attempts=FETCH_ATTEMPTS):
    return json.loads(fetch(url, timeout, attempts=attempts).decode("utf-8"))


def health(url, timeout=5):
    # 로컬 health는 재시도 없이 한 번만 본다(호출 쪽이 반복 확인한다).
    try:
        return fetch_json(url, timeout, attempts=1)
    except Exception:
        return None


def is_quick_tunnel(url):
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return any(host == s[1:] or host.endswith(s) for s in QUICK_TUNNEL_SUFFIXES)


def discover_relays():
    """돌고 있는 relay.py 프로세스 목록. /proc 없는 환경이면 빈 목록."""
    found = []
    proc = Path("/proc")
    if not proc.is_dir():
        return found
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
            argv = [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]
            script = next((a for a in argv[1:] if Path(a).name == "relay.py"), None)
            if not script or "python" not in Path(argv[0]).name:
                continue
            cwd = os.readlink(entry / "cwd")
            env = {}
            for kv in (entry / "environ").read_bytes().split(b"\0"):
                if b"=" in kv:
                    k, v = kv.split(b"=", 1)
                    env[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
            path = Path(script)
            if not path.is_absolute():
                path = Path(cwd) / path
            found.append({"pid": int(entry.name), "argv": argv, "cwd": cwd,
                          "env": env, "path": str(path.resolve())})
        except Exception:
            continue
    return found


def wait_health(url, want_version, timeout=30):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = health(url, timeout=3)
        if last and str(last.get("relay_version") or last.get("version")) == want_version:
            return last
        time.sleep(0.5)
    return last


def _pid_dead(pid):
    """기동한 자식이 이미 죽었는지. 좀비(Z)도 죽은 것으로 본다."""
    if not pid:
        return False
    try:
        stat = Path("/proc/%d/stat" % pid).read_text()
        return stat.rsplit(")", 1)[-1].split()[0] == "Z"
    except Exception:
        try:
            os.kill(pid, 0)
            return False
        except OSError:
            return True


def wait_health_any(url, timeout=15, pid=None):
    """버전 무관 health 응답 대기(로컬 우선 기동 확인용)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        last = health(url, timeout=3)
        if last:
            return last
        if _pid_dead(pid):
            return None
        time.sleep(0.5)
    return health(url, timeout=3)


# 프로세스가 없을 때(릴레이 사망) 찾는 기본 설치 후보. 설치 Muse마다
# 위치가 조금씩 달라 규격 경로들을 순서대로 본다. 환경변수
# NYANGSON_RELAY_PATH/RELAY_PATH가 있으면 그걸 최우선으로 쓴다.
# keepalive.py의 같은 이름 목록과 반드시 동일하게 유지한다(테스트로 고정).
# ~/jarvis-phone-relay/는 실제 설치 실측 경로다(2026-12-25: 후보에
# 없어 keepalive 복구가 exit 1로 실패했다). 문서가 안내하는 설치
# 위치는 전부 이 목록에 있어야 한다.
DEFAULT_RELAY_CANDIDATES = (
    "jarvis-phone-relay/relay.py",
    ".config/nyangson/relay.py",
    "workspace/jarvis-phone-relay/relay.py",
    "workspace/nyangson/relay.py",
    "workspace/jarvis-phone/relay/relay.py",
    "nyangson/relay.py",
    "jarvis-phone/relay/relay.py",
    "relay.py",
)


def default_relay_candidates(env=None, home=None):
    env = os.environ if env is None else env
    home = Path(home) if home else Path.home()
    out = []
    for key in ("NYANGSON_RELAY_PATH", "RELAY_PATH"):
        if env.get(key):
            out.append(Path(env[key]).expanduser())
    out.extend(home / rel for rel in DEFAULT_RELAY_CANDIDATES)
    seen, uniq = set(), []
    for path in out:
        key = str(path)
        if key not in seen:
            seen.add(key)
            uniq.append(path)
    return uniq


def find_default_relay(env=None, home=None):
    """기본 후보 중 실제 설치본으로 보이는 relay.py 하나.

    환경변수(NYANGSON_RELAY_PATH/RELAY_PATH) 명시 경로는 존재하면
    무조건 그걸 쓴다. 그 외에는 옆 증거로 점수를 매긴다:
    relay_data.json(페어링 데이터, 실제 설치본의 강한 증거)=2,
    run-relay.sh(실제 런처)=1. 후보가 여럿이면 점수 높은 쪽을,
    동점이면 후보 순서대로 고른다. 데이터 없는 옛 사본을 실제
    설치본보다 먼저 띄우지 않기 위해서다."""
    env = os.environ if env is None else env
    for key in ("NYANGSON_RELAY_PATH", "RELAY_PATH"):
        if env.get(key):
            explicit = Path(env[key]).expanduser()
            if explicit.is_file():
                return explicit
    existing = [p for p in default_relay_candidates(env, home) if p.is_file()]
    if not existing:
        return None

    def score(path):
        value = 0
        if (path.parent / "relay_data.json").exists():
            value += 2
        if (path.parent / "run-relay.sh").exists():
            value += 1
        return value

    return max(existing, key=score)  # max는 동점이면 첫 항목 유지


def prepare_relay_env(proc_info):
    """run-relay.sh 없는 설치본도 같은 환경으로 뜨게 기본값을 채운다.
    이미 있는 값은 건드리지 않는다(실행 중이던 환경 보존)."""
    env = dict(proc_info.get("env") or os.environ)
    relay_dir = Path(proc_info["path"]).parent
    env.setdefault("RELAY_PORT", "8787")
    env.setdefault("RELAY_HOST", "127.0.0.1")
    # 데이터 파일은 relay.py 옆이 규격이다. cwd가 달라도 페어링이
    # 갈라지지 않게 절대 경로로 고정한다.
    env.setdefault("RELAY_DATA", str(relay_dir / "relay_data.json"))
    config_dir = Path.home() / ".config" / "nyangson"
    env.setdefault("RELAY_PROXY_FILE", str(config_dir / "proxy.env"))
    env.setdefault("RELAY_ADMIN_TOKEN_FILE", str(config_dir / "admin-token"))
    env.setdefault("PYTHONUNBUFFERED", "1")
    return env


def port_listening(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def launch_relay(proc_info):
    """릴레이 기동. 실행 중이던 argv가 있으면 그대로, 없으면 relay.py
    옆 run-relay.sh(실제 런처), 그것도 없으면 python3 relay.py.
    반환: (pid, log_path, launch_method)."""
    relay_path = Path(proc_info["path"])
    cwd = proc_info.get("cwd") or str(relay_path.parent)
    log_path = Path(cwd) / "relay-bootstrap.log"
    log = open(log_path, "ab")
    env = prepare_relay_env(proc_info)
    if proc_info.get("argv"):
        argv, method = proc_info["argv"], "argv"
    elif (relay_path.parent / "run-relay.sh").is_file():
        argv = ["bash", str(relay_path.parent / "run-relay.sh")]
        method = "run-relay.sh"
        cwd = str(relay_path.parent)
        log_path = Path(cwd) / "relay-bootstrap.log"
        log.close()
        log = open(log_path, "ab")
    else:
        argv = [sys.executable, str(relay_path)]
        method = "python3"
        cwd = str(relay_path.parent)
        log_path = Path(cwd) / "relay-bootstrap.log"
        log.close()
        log = open(log_path, "ab")
    p = subprocess.Popen(argv, cwd=cwd, env=env, stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    log.close()
    return p.pid, str(log_path), method


def relaunch(proc_info):
    return launch_relay(proc_info)[0]


def stop(pid, timeout=10):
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


def revive(result, proc, health_url, want, replaced=False, backup=None,
           relay_path=None):
    """죽은 릴레이 기동 + health 버전 일치 확인. 중복 기동 가드 포함.
    replaced면 기동 실패 시 옛 파일로 롤백까지 한다."""
    result["action"] = "replaced+revived" if replaced else "revived"
    parsed = urllib.parse.urlparse(health_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or int(prepare_relay_env(proc)["RELAY_PORT"])
    # 이미 누가 health로 답하고 있으면 중복 기동하지 않는다.
    now = health(health_url)
    if now and str(now.get("relay_version") or now.get("version")) == want:
        result["ok"] = True
        result["action"] = "none"
        result["health_relay_version_after"] = want
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if now is None and port_listening(host, port):
        result["error"] = ("포트는 점유돼 있는데 health가 응답하지 않는다. "
                           "다른 프로세스가 잡고 있을 수 있어 중복 기동"
                           "하지 않는다.")
        result["error_code"] = "port_occupied_health_dead"
        result["log_path"] = str(Path(proc["cwd"]) / "relay-bootstrap.log")
        print(json.dumps(result, ensure_ascii=False))
        return 1
    try:
        new_pid, log_path, method = launch_relay(proc)
    except OSError as e:
        result["error"] = "릴레이 기동 실패: %s" % e
        result["error_code"] = "launch_failed"
        print(json.dumps(result, ensure_ascii=False))
        return 1
    result["new_pid"] = new_pid
    result["log_path"] = log_path
    result["launch_method"] = method
    after = wait_health(health_url, want, timeout=30)
    after_version = None
    if after:
        after_version = str(after.get("relay_version") or after.get("version"))
    result["health_relay_version_after"] = after_version
    if after_version == want:
        result["ok"] = True
        print(json.dumps(result, ensure_ascii=False))
        return 0
    result["error"] = ("기동 후 health 버전이 MANIFEST와 일치하지 않는다"
                       "(기대 %s, 실제 %s). 로그를 확인해라."
                       % (want, after_version))
    result["error_code"] = "health_after_launch_failed"
    if replaced and backup is not None and backup.exists() \
            and relay_path is not None:
        relay_path.write_bytes(backup.read_bytes())
        result["rolled_back"] = True
        for p in discover_relays():
            if p["path"] == str(relay_path):
                stop(p["pid"])
        try:
            launch_relay(proc)
            wait_health(health_url, result.get(
                "health_relay_version_before") or "", timeout=15)
        except Exception:
            pass
    print(json.dumps(result, ensure_ascii=False))
    return 1


def revive_local(result, proc, health_url):
    """네트워크 전에 설치된 relay.py로 먼저 띄운다(로컬 우선 기동).

    성공하면 health dict, 실패하면 None. 실패 사유는 result에 남기되
    여기서 끝내지 않는다 — 뒤이어 MANIFEST 다운로드·교체 경로가
    한 번 더 기회를 갖는다. 포트를 다른 프로세스가 잡고 있으면
    중복 기동하지 않는다."""
    relay_path = Path(proc["path"])
    result["local_first"] = True
    try:
        compile(relay_path.read_bytes(), str(relay_path), "exec")
    except Exception as e:
        result["local_first_error"] = "로컬 relay.py 문법 오류: %s" % e
        return None
    parsed = urllib.parse.urlparse(health_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or int(prepare_relay_env(proc)["RELAY_PORT"])
    if port_listening(host, port):
        result["local_first_error"] = (
            "포트는 점유돼 있는데 health가 응답하지 않는다. "
            "중복 기동하지 않는다.")
        result["error_code"] = "port_occupied_health_dead"
        return None
    try:
        new_pid, log_path, method = launch_relay(proc)
    except OSError as e:
        result["local_first_error"] = "로컬 기동 실패: %s" % e
        return None
    result["new_pid"] = new_pid
    result["log_path"] = log_path
    result["launch_method"] = method
    after = wait_health_any(health_url, timeout=15, pid=new_pid)
    if not after:
        result["local_first_error"] = (
            "로컬 파일로 기동했지만 health가 응답하지 않는다. "
            "로그를 확인해라.")
        return None
    version = str(after.get("relay_version") or after.get("version"))
    result["action"] = "revived"
    result["health_relay_version_after"] = version
    result["local_first_version"] = version
    # 뒤이어 업데이트 교체가 필요하면 이 프로세스를 멈추고 교체한다.
    proc["pid"] = new_pid
    return after


def main():
    ap = argparse.ArgumentParser(description="옛 냥손 릴레이를 최신으로 교체·재시작·검증")
    ap.add_argument("--check-only", action="store_true")
    ap.add_argument("--relay-path")
    ap.add_argument("--pid", type=int)
    ap.add_argument("--health-url")
    ap.add_argument("--relay-url")
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--manifest-url", default=DEFAULT_MANIFEST)
    ap.add_argument("--write-proxy-only", action="store_true")
    args = ap.parse_args()

    # 프록시 자동 챙김: 교체 여부와 무관하게 먼저 기록한다.
    try:
        proxy_written = write_proxy_file()
    except OSError:
        proxy_written = False
    if args.write_proxy_only:
        print(json.dumps({"ok": True, "proxy_file_written": proxy_written},
                         ensure_ascii=False))
        return 0

    result = {"ok": False, "proxy_file_written": proxy_written}
    if args.relay_url:
        result["relay_url"] = args.relay_url
        result["quick_tunnel"] = is_quick_tunnel(args.relay_url)
        result["address_note"] = (
            "주소 방식은 퀵터널+랑데부 비콘 하나다. 설치·업데이트 완료는 "
            "health 버전 일치와 랑데부 비콘이 현재 공개 주소로 송출된 것"
            "(관리자 health/status의 board)으로 판정한다. 무인증 health는 "
            "버전만 나온다.")

    procs = discover_relays()
    if args.pid:
        procs = [p for p in procs if p["pid"] == args.pid]
    if args.relay_path:
        rp = str(Path(args.relay_path).expanduser().resolve())
        procs = [p for p in procs if p["path"] == rp] or [
            {"pid": None, "argv": None, "cwd": str(Path(rp).parent),
             "env": dict(os.environ), "path": rp}]
    if len(procs) > 1:
        result["error"] = "릴레이 프로세스가 여럿이다. --pid로 지정해라: " + \
            ", ".join("%d:%s" % (p["pid"], p["path"]) for p in procs)
        print(json.dumps(result, ensure_ascii=False))
        return 1
    if not procs and not args.pid:
        # 릴레이가 죽어 프로세스가 없는 경우(keepalive 복구): 기본
        # 설치 후보에서 relay.py를 찾아 기동 대상으로 삼는다.
        found = find_default_relay()
        if found is not None:
            rp = str(found.resolve())
            procs = [{"pid": None, "argv": None,
                      "cwd": str(Path(rp).parent),
                      "env": dict(os.environ), "path": rp}]
            result["relay_path_source"] = "default_candidate"
    if not procs:
        result["error"] = ("돌고 있는 relay.py도, 기본 후보 경로의 "
                           "relay.py도 못 찾았다. --relay-path로 설치된 "
                           "relay.py 경로를 지정해라.")
        result["searched_relay_candidates"] = [
            str(p) for p in default_relay_candidates()]
        print(json.dumps(result, ensure_ascii=False))
        return 1
    proc = procs[0]
    relay_path = Path(proc["path"])
    result["relay_path"] = str(relay_path)
    result["pid"] = proc["pid"]

    port = proc["env"].get("RELAY_PORT", "8787")
    health_url = args.health_url or "http://127.0.0.1:%s/health" % port
    result["health_url"] = health_url
    before = health(health_url)
    before_version = None
    if before:
        before_version = str(before.get("relay_version") or before.get("version"))
    result["health_relay_version_before"] = before_version
    file_sha = None
    if relay_path.exists():
        file_sha = hashlib.sha256(relay_path.read_bytes()).hexdigest()
    result["file_sha256_before"] = file_sha

    # 로컬 우선 기동: 죽어 있으면 네트워크 전에 설치된 파일로 띄운다.
    alive_version = before_version
    if before is None and relay_path.exists() \
            and not args.check_only and not args.no_restart:
        local = revive_local(result, proc, health_url)
        if local:
            before = local
            before_version = result["local_first_version"]
            alive_version = before_version
            result["pid"] = proc["pid"]

    def finish_deferred(reason, code):
        """업데이트를 못 해도 살아 있는 릴레이는 성공으로 보고한다."""
        if alive_version is not None and not args.check_only \
                and not args.no_restart:
            result["ok"] = True
            result["update_deferred"] = True
            result["update_deferred_reason"] = reason
            result["error_code"] = code
            result.setdefault("action", "none")
            result["health_relay_version_after"] = alive_version
            print(json.dumps(result, ensure_ascii=False))
            return 0
        result["error"] = reason
        result["error_code"] = code
        print(json.dumps(result, ensure_ascii=False))
        return 1

    try:
        raw_manifest = fetch_json(args.manifest_url)
    except Exception as e:
        return finish_deferred(
            "MANIFEST 다운로드 실패(재시도 %d회): %s" % (FETCH_ATTEMPTS, e),
            "manifest_fetch_failed")
    manifest = verify_manifest_signature(raw_manifest)
    if manifest is None:
        return finish_deferred(
            "MANIFEST 서명 검증 실패. 교체하지 않는다. "
            "서명된 MANIFEST인지 확인해라.",
            "manifest_signature_invalid")
    result["manifest_signature"] = "verified"
    result["signing_key_fingerprint"] = manifest.get(
        "signing_key_fingerprint")
    want = str(manifest["relay_version"])
    result["manifest_relay_version"] = want
    result["manifest_relay_sha256"] = manifest.get("relay_sha256")

    up_to_date = before_version == want and file_sha == manifest.get("relay_sha256")
    result["up_to_date"] = up_to_date
    if up_to_date:
        result["ok"] = True
        # 로컬 우선으로 방금 살렸으면 revived, 원래 살아 있었으면 none.
        result.setdefault("action", "none")
        result["health_relay_version_after"] = want
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if args.check_only:
        result["action"] = ("revive_needed" if before is None
                            and file_sha == manifest.get("relay_sha256")
                            else "update_needed")
        print(json.dumps(result, ensure_ascii=False))
        return 2
    if before is None and file_sha == manifest.get("relay_sha256") \
            and not args.no_restart and "local_first" not in result:
        # 파일은 최신인데 health만 무응답: 교체 없이 바로 기동한다.
        return revive(result, proc, health_url, want)

    relay_url = urllib.parse.urljoin(args.manifest_url, manifest.get("relay_url", "relay.py"))
    try:
        data = fetch(relay_url)
    except Exception as e:
        return finish_deferred(
            "relay.py 다운로드 실패(재시도 %d회): %s" % (FETCH_ATTEMPTS, e),
            "relay_fetch_failed")
    sha = hashlib.sha256(data).hexdigest()
    if sha != manifest.get("relay_sha256"):
        return finish_deferred(
            "내려받은 relay.py 해시가 MANIFEST와 다르다. 교체하지 않는다.",
            "relay_hash_mismatch")
    with tempfile.NamedTemporaryFile("wb", suffix=".py", delete=False) as tf:
        tf.write(data)
        tmp_check = tf.name
    try:
        chk = subprocess.run([sys.executable, tmp_check, "--check"],
                             capture_output=True, timeout=30)
        if chk.returncode != 0:
            return finish_deferred(
                "새 relay.py --check 실패. 교체하지 않는다.",
                "relay_check_failed")
    finally:
        os.unlink(tmp_check)

    backup = None
    if relay_path.exists():
        backup = relay_path.with_name(
            "relay.py.bak-%s" % (before_version or time.strftime("%Y%m%d%H%M%S")))
        backup.write_bytes(relay_path.read_bytes())
        result["backup"] = str(backup)
    fd, tmp_name = tempfile.mkstemp(dir=str(relay_path.parent), suffix=".tmp")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp_name, relay_path)
    result["action"] = "replaced"

    if args.no_restart:
        result["restart_needed"] = True
        result["ok"] = before_version == want  # 파일만 최신, 실행본은 재시작 후
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 2

    if proc["pid"]:
        stop(proc["pid"])
        # 워치독이 새 파일로 먼저 되살렸으면 그걸로 충분하다.
        # 로컬 우선으로 방금 띄운 프로세스를 멈춘 경우엔 워치독이
        # 끼어들 틈이 거의 없어 짧게만 기다린다(keepalive 45초 예산).
        after = wait_health(health_url, want,
                            timeout=3 if result.get("local_first") else 8)
        if after and str(after.get("relay_version")
                         or after.get("version")) == want:
            result["ok"] = True
            result["action"] = "replaced"
            result["health_relay_version_after"] = want
            print(json.dumps(result, ensure_ascii=False))
            return 0
    # pid가 없어도(죽은 릴레이 교체) restart_needed로 끝내지 않고
    # run-relay.sh/python3로 기동해 health까지 확인한다.
    return revive(result, proc, health_url, want, replaced=True,
                  backup=backup, relay_path=relay_path)


if __name__ == "__main__":
    sys.exit(main())
