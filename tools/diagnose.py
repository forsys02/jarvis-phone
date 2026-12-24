#!/usr/bin/env python3
"""냥손 진단 보고 — 설치 지도 기준으로 VM 상태를 JSON 한 덩어리로 수집한다.

목적: 다른 Muse VM을 직접 볼 수 없어도, 그쪽이 이 스크립트를 한 줄
실행해 JSON을 보내면 설치·복구 상태를 값으로 확인할 수 있게 한다.
릴레이가 죽어 있어도 돌아야 하므로 릴레이 내장이 아니라 독립 스크립트다.

규칙:
- 비밀 값(관리자 토큰·프록시 자격·페어링 비밀)은 어떤 경우에도 출력하지
  않는다. 비밀 파일은 존재·크기·권한·수정시각만 보고한다.
- 읽기 전용이다. 파일을 만들거나 고치거나 프로세스를 건드리지 않는다.
- 실패해도 JSON은 나온다(항목별 error 기록, 종료 코드 0).
  진단 자체가 불가능한 인자 오류만 종료 코드 2.

사용:
  python3 diagnose.py                  # MANIFEST까지 대조(네트워크 사용)
  python3 diagnose.py --no-network     # 로컬만
  python3 diagnose.py --manifest-file MANIFEST.json
환경변수: NYANGSON_RELAY_PATH, NYANGSON_RELAY_PORT, NYANGSON_CONFIG_DIR
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import stat
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DIAGNOSE_VERSION = "1"
DEFAULT_MANIFEST = "https://forsys02.github.io/jarvis-phone/MANIFEST.json"

# bootstrap·keepalive와 반드시 동일한 후보 목록(테스트로 고정).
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

# ---- MANIFEST 서명 검증 (bootstrap_relay.py와 같은 규격) ----
SIGNING_KEY_FINGERPRINT = \
    "25528c1463c93d5620cc378aa59ec54338780c44fd97060206018412a1dcdb1e"
SIGNING_PUBLIC_EXPONENT = 65537
SIGNING_PUBLIC_MODULUS = int(
    "d16096c69f208787d028c0786a35f7bf0fcb5a614f15b10fcc49f0eb3f095a15774a658bd5331eee5e4669ba95c18f9c4bd35e0372e18e8b4b1ee391ae0574461a248c8898a32198cff244844d0638b498f8616a6815fac6c29c2314b402c3b1463f2da718040499945a67de09e1e28cb1bf5d8c6da6adf01266feb0d9966f5fc70ba7d3446318c786e0cba8b46c1ebce5e683eaff710d40517baf66382ecf1c54a785182d743c8a4a3da2cdec7e9caf00659122a122899e87030bf32e114318a1563c9e9335cfa5b8634e82b243fe91c11712917c0e20fb16411ea0b1d64b4a6e9c170e54db0f7858ee2a32c6b6895f6c3e63c9863f7e6f3f33663c4f717ca3226c175bc29f387600f1c96dc7f66bd7cdff7fe078eeb3f94a17e2f6833ed2df51e579f89fd9fbb20b9ea630cd414fc41bec1d6a1527d6c30865acfab2a6e6ba0412303bd1ff4fc5154c8c7debb58111a7fdd85fe84e5d559aad09e3bd655abf7d744a936c014de5a316fd9f268a1b9ea31c8c50f82adf6d05de99cd42d4b883",
    16)
_SIGNATURE_FIELDS = ("signature", "signature_b64", "signed_payload_b64")
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex(
    "3031300d060960864801650304020105000420")


def verify_manifest_signature(manifest):
    """서명이 맞으면 True. bootstrap과 같은 RS256 검증."""
    if not isinstance(manifest, dict):
        return False
    if manifest.get("signature_alg") != "RS256":
        return False
    if manifest.get("signing_key_fingerprint") != SIGNING_KEY_FINGERPRINT:
        return False
    try:
        payload_bytes = base64.b64decode(
            manifest["signed_payload_b64"], validate=True)
        signature = base64.b64decode(manifest["signature_b64"],
                                     validate=True)
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        return False
    stripped = {k: v for k, v in manifest.items()
                if k not in _SIGNATURE_FIELDS}
    if json.dumps(stripped, sort_keys=True, separators=(",", ":"),
                  ensure_ascii=False).encode("utf-8") != payload_bytes:
        return False
    if not isinstance(payload, dict) \
            or payload.get("signature_alg") != "RS256" \
            or payload.get("signing_key_fingerprint") \
            != SIGNING_KEY_FINGERPRINT:
        return False
    modulus, exponent = SIGNING_PUBLIC_MODULUS, SIGNING_PUBLIC_EXPONENT
    key_len = (modulus.bit_length() + 7) // 8
    if len(signature) != key_len:
        return False
    sig_int = int.from_bytes(signature, "big")
    if sig_int >= modulus:
        return False
    encoded = pow(sig_int, exponent, modulus).to_bytes(key_len, "big")
    digest_info = (_SHA256_DIGEST_INFO_PREFIX
                   + hashlib.sha256(payload_bytes).digest())
    if len(encoded) < len(digest_info) + 11:
        return False
    padding_len = len(encoded) - len(digest_info) - 3
    expected = b"\x00\x01" + b"\xff" * padding_len + b"\x00" + digest_info
    return hmac.compare_digest(encoded, expected)


# ---- 비밀 마스킹 (로그 줄 전용) ----
_MASK_PATTERNS = (
    (re.compile(r"(?i)\bauthorization\b\s*[:=]?\s*(?:bearer\s+)?\S+"),
     "Authorization ***"),
    (re.compile(r"(?i)\bbearer\b\s+\S+"), "Bearer ***"),
    (re.compile(r"(?i)\b(token|password|passwd|secret|api[_-]?key|"
                r"proxy|credential)\b(\s*[:=]\s*)\S+"),
     r"\1\2***"),
    (re.compile(r"://[^/@\s]+@"), "://***@"),
    (re.compile(r"\b[0-9a-fA-F]{40,}\b"), "***"),
)


def mask_line(line):
    for pattern, repl in _MASK_PATTERNS:
        line = pattern.sub(repl, line)
    return line[:300]


def file_info(path):
    """존재·크기·권한·수정시각만. 내용은 읽지 않는다."""
    path = Path(path)
    info = {"path": str(path), "exists": path.is_file()}
    if info["exists"]:
        try:
            st = path.stat()
            info["size"] = st.st_size
            info["mode"] = oct(stat.S_IMODE(st.st_mode))
            info["mtime"] = datetime.fromtimestamp(
                st.st_mtime, timezone.utc).isoformat()
        except OSError as exc:
            info["error"] = type(exc).__name__
    return info


def sha256_of(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def find_relay(home, env):
    """bootstrap·keepalive와 같은 판정. (경로, source, 후보 존재 목록)"""
    for key in ("NYANGSON_RELAY_PATH", "RELAY_PATH"):
        if env.get(key):
            explicit = Path(env[key]).expanduser()
            if explicit.is_file():
                return explicit, "env", []
    existing = [home / rel for rel in DEFAULT_RELAY_CANDIDATES
                if (home / rel).is_file()]

    def score(path):
        value = 0
        if (path.parent / "relay_data.json").exists():
            value += 2
        if (path.parent / "run-relay.sh").exists():
            value += 1
        return value

    chosen = max(existing, key=score) if existing else None
    return chosen, ("default_candidate" if chosen else "none"), existing


def relay_processes():
    """실행 중인 relay.py 프로세스 pid 목록(/proc, 없으면 빈 목록)."""
    found = []
    proc = Path("/proc")
    if not proc.is_dir():
        return found
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes() \
                .replace(b"\x00", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if "relay.py" in cmdline and "diagnose" not in cmdline:
            found.append({"pid": int(entry.name),
                          "cmd": mask_line(cmdline.strip())})
    return found


def lite_health(port, timeout=2.0):
    url = "http://127.0.0.1:%d/health?lite=1" % port
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "nyangson-diagnose"})
        # 로컬 조회는 프록시를 타면 안 된다.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return {"ok": bool(body.get("ok")),
                "relay_version": body.get("relay_version")
                or body.get("version"),
                "protocol_version": body.get("protocol_version")}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


def load_manifest(url, manifest_file, timeout, proxy_file):
    """(manifest dict|None, source, error). 프록시 값은 출력하지 않는다."""
    if manifest_file:
        try:
            return (json.loads(Path(manifest_file).read_text("utf-8")),
                    "file", None)
        except Exception as exc:
            return None, "file", type(exc).__name__
    attempts = [None]  # 환경 프록시 기본 동작
    proxy = {}
    try:
        for line in Path(proxy_file).read_text("utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                if key.strip().lower() in ("http_proxy", "https_proxy"):
                    proxy[key.strip().lower().replace("_proxy", "")] = \
                        value.strip()
    except OSError:
        pass
    if proxy:
        attempts.append(proxy)
    last_error = None
    for proxies in attempts:
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler(proxies)) if proxies \
                else urllib.request.build_opener()
            req = urllib.request.Request(
                url, headers={"User-Agent": "nyangson-diagnose"})
            with opener.open(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8")), "url", None
        except Exception as exc:
            last_error = type(exc).__name__
    return None, "url", last_error


def cron_copies(home):
    """keepalive 크론 정의 사본(읽기 전용) 존재·frontmatter 핵심 값."""
    patterns = ("workspace/cron.d/nyangson-keepalive__*.md",
                "workspace/goals/*/crons/nyangson-keepalive__*.md",
                "workspace/system-cron.d/nyangson-keepalive__*.md")
    found = []
    for pattern in patterns:
        for path in sorted(home.glob(pattern)):
            entry = {"path": str(path)}
            try:
                head = path.read_text("utf-8", errors="replace")[:2000]
                for key in ("id", "enabled", "every"):
                    match = re.search(r"(?m)^%s:\s*(\S+)" % key, head)
                    if match:
                        entry[key] = match.group(1)
            except OSError:
                entry["error"] = "unreadable"
            found.append(entry)
    return found


def log_tail(paths, lines=5):
    """복구/keepalive 로그 마지막 줄(마스킹). 없으면 빈 목록."""
    tails = {}
    for label, path in paths.items():
        try:
            text = Path(path).read_text("utf-8", errors="replace")
        except OSError:
            continue
        tails[label] = [mask_line(line) for line in
                        text.splitlines()[-lines:] if line.strip()]
    return tails


def diagnose(home=None, env=None, port=None, manifest_url=DEFAULT_MANIFEST,
             manifest_file=None, no_network=False, timeout=10.0):
    env = os.environ if env is None else env
    home = Path(home).expanduser() if home else Path.home()
    config_dir = Path(env.get("NYANGSON_CONFIG_DIR")
                      or home / ".config" / "nyangson").expanduser()
    if port is None:
        try:
            port = int(env.get("NYANGSON_RELAY_PORT") or 8787)
        except ValueError:
            port = 8787

    relay_path, source, candidates = find_relay(home, env)
    relay_dir = relay_path.parent if relay_path else home / "jarvis-phone-relay"

    manifest, manifest_source, manifest_error = (None, "skipped", None) \
        if no_network and not manifest_file else load_manifest(
            manifest_url, manifest_file, timeout, config_dir / "proxy.env")

    def hash_check(path, manifest_key):
        info = file_info(path)
        if info["exists"]:
            info["sha256"] = sha256_of(path)
            expected = (manifest or {}).get(manifest_key)
            info["manifest_sha256_match"] = \
                bool(expected) and info["sha256"] == expected
        return info

    state = {}
    state_path = config_dir / "relay-state.json"
    try:
        state = json.loads(state_path.read_text("utf-8"))
        if not isinstance(state, dict):
            state = {}
    except Exception:
        state = {}
    beacon = state.get("beacon") if isinstance(state.get("beacon"), dict) \
        else {}
    trouble = state.get("trouble") if isinstance(state.get("trouble"), dict) \
        else {}

    health = lite_health(port)
    processes = relay_processes()
    manifest_versions = {
        key: (manifest or {}).get(key)
        for key in ("relay_version", "space_version", "apk_version",
                    "protocol_version")} if manifest else None

    report = {
        "diagnose_version": DIAGNOSE_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "home": str(home),
        "relay": {
            "path": str(relay_path) if relay_path else None,
            "relay_path_source": source,
            "candidates_existing": [str(p) for p in candidates],
            "body": hash_check(relay_dir / "relay.py", "relay_sha256"),
            "launcher": file_info(relay_dir / "run-relay.sh"),
            "data": file_info(relay_dir / "relay_data.json"),
            "secrets_file": file_info(
                relay_dir / "relay_data.json.secrets.json"),
            "processes": processes,
            "port": port,
            "lite_health": health,
        },
        "config": {
            "dir": str(config_dir),
            "admin_token_file": file_info(config_dir / "admin-token"),
            "proxy_file": file_info(config_dir / "proxy.env"),
            "state_file": file_info(state_path),
            "bootstrap": hash_check(config_dir / "bootstrap_relay.py",
                                    "bootstrap_sha256"),
            "keepalive": hash_check(config_dir / "keepalive.py",
                                    "keepalive_sha256"),
            "supervisor": hash_check(config_dir / "tunnel_supervisor.py",
                                     "supervisor_sha256"),
            "diagnose": hash_check(config_dir / "diagnose.py",
                                   "diagnose_sha256"),
        },
        "public": {
            "public_url": state.get("public_url"),
            "state_ok": state.get("ok"),
            "state_updated_at": state.get("updated_at"),
            "trouble": {k: trouble.get(k) for k in
                        ("reason", "failures", "since", "next_retry_at")},
            "beacon": {k: beacon.get(k) for k in
                       ("failures", "verified", "seq", "address",
                        "last_advertised_at", "next_retry_at")},
        },
        "keepalive_cron_copies": cron_copies(home),
        "manifest": {
            "source": manifest_source,
            "error": manifest_error,
            "signature_verified": bool(manifest)
            and verify_manifest_signature(manifest),
            "versions": manifest_versions,
            "health_version_matches_manifest": bool(
                manifest and health.get("relay_version")
                and health["relay_version"]
                == manifest.get("relay_version")),
        },
        "logs": log_tail({
            "relay_bootstrap": relay_dir / "relay-bootstrap.log",
            "keepalive": config_dir / "keepalive.log",
        }),
    }
    report["summary"] = summarize(report)
    return report


def summarize(report):
    relay = report["relay"]
    health = relay["lite_health"]
    versions = (report["manifest"].get("versions") or {})
    parts = [
        "릴레이 %s" % ("있음(%s)" % relay["relay_path_source"]
                       if relay["path"] else "없음"),
        "프로세스 %d개" % len(relay["processes"]),
        "health %s" % (health.get("relay_version") if health.get("ok")
                       else "무응답"),
        "공개주소 %s" % (report["public"].get("public_url") or "없음"),
        "keepalive 크론 사본 %d개" % len(report["keepalive_cron_copies"]),
        "MANIFEST 릴레이 %s" % (versions.get("relay_version") or "확인불가"),
    ]
    return " · ".join(parts)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--home", help="홈 폴더 (기본: 실제 홈)")
    ap.add_argument("--port", type=int, help="릴레이 로컬 포트 (기본 8787)")
    ap.add_argument("--manifest-url", default=DEFAULT_MANIFEST)
    ap.add_argument("--manifest-file", help="로컬 MANIFEST 파일로 대조")
    ap.add_argument("--no-network", action="store_true",
                    help="MANIFEST 조회 생략(로컬만)")
    ap.add_argument("--timeout", type=float, default=10.0)
    args = ap.parse_args(argv)
    report = diagnose(home=args.home, port=args.port,
                      manifest_url=args.manifest_url,
                      manifest_file=args.manifest_file,
                      no_network=args.no_network, timeout=args.timeout)
    print(report["summary"], file=sys.stderr)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
