#!/usr/bin/env python3
"""옛 릴레이를 최신으로 끌어올리는 부트스트랩 (한 줄 실행).

자동 업데이트가 없는 옛 릴레이(0.10.3 이하)나 자동 업데이트가 실패한
릴레이를, Muse가 설치·업데이트할 때 이 스크립트 한 번으로 최신
`relay.py`로 교체·재시작하고 health 버전 일치를 실측한다.

사용 (자기 VM에서):
  curl -fsSL https://forsys02.github.io/jarvis-phone/bootstrap_relay.py -o /tmp/bootstrap_relay.py
  python3 /tmp/bootstrap_relay.py

하는 일:
  1. MANIFEST를 읽어 최신 relay_version·relay_sha256을 확인한다.
  2. 지금 돌고 있는 relay.py 프로세스를 찾아(파일 경로·작업 폴더·환경
     그대로) health 버전을 실측한다.
  3. 이미 최신(health 버전 일치 + 파일 해시 일치)이면 아무것도 안 한다.
  4. 옛것이면 새 relay.py를 내려받아 SHA-256과 `--check` 실행 검사를
     통과할 때만 백업 후 원자 교체하고, 같은 명령·환경으로 재시작한다.
  5. 재시작 후 health relay_version이 MANIFEST와 일치할 때만 성공(exit 0).
     실패하면 옛 파일로 롤백하고 exit 1. relay_data.json(페어링)은
     건드리지 않는다.

옵션:
  --check-only        교체 없이 최신 여부만 보고 (옛것이면 exit 2)
  --relay-path PATH   돌고 있는 프로세스를 못 찾을 때 교체할 파일 지정
  --pid PID           릴레이 프로세스가 여럿일 때 지정
  --health-url URL    health 주소 직접 지정 (기본: 프로세스 환경의 포트)
  --relay-url URL     공개 릴레이 주소가 고정 주소인지 함께 판정
                      (퀵터널 임시 주소면 fixed_address=false로 보고)
  --no-restart        파일만 교체하고 재시작은 하지 않음
  --manifest-url URL  따를 MANIFEST (기본: 공식 Pages)
"""
import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_MANIFEST = "https://forsys02.github.io/jarvis-phone/MANIFEST.json"
QUICK_TUNNEL_SUFFIXES = (
    ".lhr.life", ".localhost.run", ".pinggy.io", ".serveo.net",
    ".trycloudflare.com", ".loca.lt", ".ngrok-free.app", ".ngrok.io",
)


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "nyangson-bootstrap"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_json(url, timeout=20):
    return json.loads(fetch(url, timeout).decode("utf-8"))


def health(url, timeout=5):
    try:
        return fetch_json(url, timeout)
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


def relaunch(proc_info):
    log = open(Path(proc_info["cwd"]) / "relay-bootstrap.log", "ab")
    p = subprocess.Popen(proc_info["argv"], cwd=proc_info["cwd"],
                         env=proc_info["env"], stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    return p.pid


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


def main():
    ap = argparse.ArgumentParser(description="옛 냥손 릴레이를 최신으로 교체·재시작·검증")
    ap.add_argument("--check-only", action="store_true")
    ap.add_argument("--relay-path")
    ap.add_argument("--pid", type=int)
    ap.add_argument("--health-url")
    ap.add_argument("--relay-url")
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--manifest-url", default=DEFAULT_MANIFEST)
    args = ap.parse_args()

    result = {"ok": False}
    if args.relay_url:
        result["relay_url"] = args.relay_url
        result["fixed_address"] = not is_quick_tunnel(args.relay_url)
        if not result["fixed_address"]:
            result["fixed_address_note"] = (
                "퀵터널 임시 주소다. 고정 주소(내 서버 리버스 프록시/Cloudflare "
                "네임드 터널)로 옮기고 fixed_relay.py ensure를 부팅+1분마다 "
                "돌리기 전에는 설치·업데이트 완료가 아니다.")

    manifest = fetch_json(args.manifest_url)
    want = str(manifest["relay_version"])
    result["manifest_relay_version"] = want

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
    if not procs:
        result["error"] = ("돌고 있는 relay.py를 못 찾았다. --relay-path로 "
                           "설치된 relay.py 경로를 지정해라.")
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
    result["manifest_relay_sha256"] = manifest.get("relay_sha256")

    up_to_date = before_version == want and file_sha == manifest.get("relay_sha256")
    result["up_to_date"] = up_to_date
    if up_to_date:
        result["ok"] = True
        result["action"] = "none"
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if args.check_only:
        result["action"] = "update_needed"
        print(json.dumps(result, ensure_ascii=False))
        return 2

    relay_url = urllib.parse.urljoin(args.manifest_url, manifest.get("relay_url", "relay.py"))
    data = fetch(relay_url)
    sha = hashlib.sha256(data).hexdigest()
    if sha != manifest.get("relay_sha256"):
        result["error"] = "내려받은 relay.py 해시가 MANIFEST와 다르다. 교체하지 않는다."
        print(json.dumps(result, ensure_ascii=False))
        return 1
    with tempfile.NamedTemporaryFile("wb", suffix=".py", delete=False) as tf:
        tf.write(data)
        tmp_check = tf.name
    try:
        chk = subprocess.run([sys.executable, tmp_check, "--check"],
                             capture_output=True, timeout=30)
        if chk.returncode != 0:
            result["error"] = "새 relay.py --check 실패. 교체하지 않는다."
            print(json.dumps(result, ensure_ascii=False))
            return 1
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

    if args.no_restart or not proc["pid"]:
        result["restart_needed"] = True
        result["ok"] = before_version == want  # 파일만 최신, 실행본은 재시작 후
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 2

    stop(proc["pid"])
    # 워치독이 새 파일로 먼저 되살렸으면 그걸로 충분하다.
    after = wait_health(health_url, want, timeout=8)
    if not (after and str(after.get("relay_version") or after.get("version")) == want):
        result["new_pid"] = relaunch(proc)
        after = wait_health(health_url, want, timeout=30)
    after_version = None
    if after:
        after_version = str(after.get("relay_version") or after.get("version"))
    result["health_relay_version_after"] = after_version
    if after_version == want:
        result["ok"] = True
        print(json.dumps(result, ensure_ascii=False))
        return 0

    # 롤백: 옛 파일로 되돌리고 다시 띄운다.
    result["error"] = "재시작 후 health 버전이 MANIFEST와 일치하지 않아 롤백했다."
    if backup and backup.exists():
        relay_path.write_bytes(backup.read_bytes())
    for p in discover_relays():
        if p["path"] == str(relay_path):
            stop(p["pid"])
    try:
        relaunch(proc)
        wait_health(health_url, before_version or "", timeout=15)
    except Exception:
        pass
    print(json.dumps(result, ensure_ascii=False))
    return 1


if __name__ == "__main__":
    sys.exit(main())
