#!/usr/bin/env python3
"""냥손 keepalive — 1분 크론이 에이전트 판단 없이 한 번에 끝내는 가벼운 스크립트.

설계 원칙 (2026-12-25 실측 반영):
- 크론 본문은 이 파일 한 줄 실행뿐이다. 에이전트가 매분 다운로드·해시
  검증·관리자 토큰 조회를 반복하면 실행이 3분 넘게 길어져 1분 주기를
  못 따라가고 다음 실행이 취소되는 구조 문제가 있었다.
- 살아 있으면: 로컬 lite health 한 번(타임아웃 2초) → {"ok": true} 출력,
  종료 코드 0. 외부 네트워크·다운로드·토큰 사용 없음. 수십 ms 안에 끝난다.
- 죽어 있으면: 설치·업데이트 때 서명 MANIFEST 해시로 검증해 같은 폴더
  (~/.config/nyangson/)에 둔 로컬 bootstrap_relay.py를 실행해 되살리고
  health를 재확인한다. 매분 외부에서 받아오지 않는다.
- 단일 비행 잠금: 앞 실행이 아직 돌고 있으면 겹쳐 실행하지 않고
  {"ok": true, "skipped": "locked"}로 즉시 종료한다.
- 종료 코드: 0 = 정상/복구됨/건너뜀(크론은 조용히 종료),
  1 = 복구 실패(크론이 사유 한 줄만 보고).

사용:
  python3 keepalive.py                 # 기본 포트 8787
  python3 keepalive.py --port 8787 --bootstrap ~/.config/nyangson/bootstrap_relay.py
환경변수: NYANGSON_RELAY_PORT, NYANGSON_BOOTSTRAP, NYANGSON_CONFIG_DIR
"""
import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

KEEPALIVE_VERSION = "1"
HEALTH_TIMEOUT = 2.0
BOOTSTRAP_TIMEOUT = 45.0
RECHECK_SECONDS = 10.0


def config_dir():
    return Path(os.environ.get("NYANGSON_CONFIG_DIR")
                or Path.home() / ".config" / "nyangson")


def lite_health(port, timeout=HEALTH_TIMEOUT):
    """로컬 lite health. ok면 dict, 아니면 None. 토큰·외부 네트워크 없음."""
    url = "http://127.0.0.1:%d/health?lite=1" % port
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None
    return data if isinstance(data, dict) and data.get("ok") else None


def find_bootstrap(explicit=None):
    if explicit:  # 명시 경로는 그것만 본다(엉뚱한 후보 실행 방지)
        path = Path(explicit).expanduser()
        return path if path.is_file() else None
    candidates = []
    env = os.environ.get("NYANGSON_BOOTSTRAP")
    if env:
        candidates.append(Path(env).expanduser())
    candidates.append(config_dir() / "bootstrap_relay.py")
    candidates.append(Path(__file__).resolve().parent / "bootstrap_relay.py")
    for path in candidates:
        if path.is_file():
            return path
    return None


def emit(payload):
    print(json.dumps(payload, ensure_ascii=False))


def run(port, bootstrap_arg=None):
    started = time.monotonic()
    health = lite_health(port)
    if health:
        emit({"ok": True, "relay_version": health.get("relay_version"),
              "ms": round((time.monotonic() - started) * 1000)})
        return 0

    bootstrap = find_bootstrap(bootstrap_arg)
    if bootstrap is None:
        emit({"ok": False, "reason": "relay dead and local bootstrap_relay.py not found"})
        return 1
    try:
        proc = subprocess.run(
            [sys.executable, str(bootstrap)],
            capture_output=True, text=True, timeout=BOOTSTRAP_TIMEOUT)
        tail = (proc.stdout or proc.stderr or "").strip().splitlines()
        detail = tail[-1][:300] if tail else "exit %d" % proc.returncode
    except subprocess.TimeoutExpired:
        emit({"ok": False, "reason": "bootstrap timeout %ds" % BOOTSTRAP_TIMEOUT})
        return 1
    except Exception as exc:  # 실행 자체 실패
        emit({"ok": False, "reason": "bootstrap run failed: %s" % exc})
        return 1

    deadline = time.monotonic() + RECHECK_SECONDS
    while time.monotonic() < deadline:
        health = lite_health(port)
        if health:
            emit({"ok": True, "recovered": True,
                  "relay_version": health.get("relay_version"),
                  "ms": round((time.monotonic() - started) * 1000)})
            return 0
        time.sleep(0.5)
    emit({"ok": False, "reason": "relay still dead after bootstrap: " + detail})
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="냥손 keepalive (가벼운 한 줄 실행)")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("NYANGSON_RELAY_PORT", "8787")))
    parser.add_argument("--bootstrap", default=None,
                        help="로컬 bootstrap_relay.py 경로 (기본: ~/.config/nyangson/)")
    args = parser.parse_args(argv)

    # 단일 비행: 앞 실행이 돌고 있으면 겹치지 않고 즉시 종료.
    lock_path = config_dir() / "keepalive.lock"
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = open(lock_path, "w")
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, IOError):
        emit({"ok": True, "skipped": "locked"})
        return 0
    try:
        return run(args.port, args.bootstrap)
    finally:
        lock_file.close()


if __name__ == "__main__":
    sys.exit(main())
