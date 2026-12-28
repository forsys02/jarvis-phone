#!/usr/bin/env python3
"""냥손 keepalive — 1분 크론이 에이전트 판단 없이 한 번에 끝내는 가벼운 스크립트.

설계 원칙 (2026-12-25 실측 반영):
- 크론 본문은 이 파일 한 줄 실행뿐이다. 에이전트가 매분 다운로드·해시
  검증·관리자 토큰 조회를 반복하면 실행이 3분 넘게 길어져 1분 주기를
  못 따라가고 다음 실행이 취소되는 구조 문제가 있었다.
- 살아 있으면: 로컬 lite health 한 번(타임아웃 2초) → {"ok": true} 출력,
  종료 코드 0. 외부 네트워크·다운로드·토큰 사용 없음. 수십 ms 안에 끝난다.
- 관제 미러 갱신(2026-12-25 실측): 미러 방식 공간은 상태 파일이 5분
  신선할 때만 온라인으로 보이는데, 가벼운 한 줄로 바꾸며 매분 미러
  갱신이 빠져 릴레이가 살아 있어도 확인 실패로 떨어졌다. 그래서
  공간 폴더의 mirror-control.py가 있으면(레거시 미러 공간만) 살아
  있을 때와 복구 직후에 그 스크립트를 한 번 실행해 미러를 프레시하게
  유지한다. 미러 스크립트가 없는 프레시 라이브 공간은 건너뛰므로
  가벼움이 유지된다. 미러 실패는 상태가 바뀔 때만 종료 코드 1로
  보고하고 같은 실패 반복은 조용히 넘긴다(매분 보고 스팸 방지).
  끄려면 NYANGSON_MIRROR=0 또는 --no-mirror.
- 죽어 있으면: 설치·업데이트 때 서명 MANIFEST 해시로 검증해 같은 폴더
  (~/.config/nyangson/)에 둔 로컬 bootstrap_relay.py를 실행해 되살리고
  health를 재확인한다. 매분 외부에서 받아오지 않는다. bootstrap은
  설치된 relay.py로 먼저 띄우고(로컬 우선) 다운로드는 재시도하며,
  다운로드가 실패해도 살아난 릴레이는 그대로 두고 업데이트만 연기한다.
- 단일 비행 잠금: 앞 실행이 아직 돌고 있으면 겹쳐 실행하지 않고
  {"ok": true, "skipped": "locked"}로 즉시 종료한다.
- 종료 코드: 0 = 정상/복구됨/건너뜀(크론은 조용히 종료),
  1 = 복구 실패(크론이 사유 한 줄만 보고).

사용:
  python3 keepalive.py                 # 기본 포트 8787
  python3 keepalive.py --port 8787 --bootstrap ~/.config/nyangson/bootstrap_relay.py
환경변수: NYANGSON_RELAY_PORT, NYANGSON_BOOTSTRAP, NYANGSON_CONFIG_DIR,
  NYANGSON_MIRROR_SCRIPT(명시 경로), NYANGSON_MIRROR=0(미러 갱신 끄기)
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

KEEPALIVE_VERSION = "3"
HEALTH_TIMEOUT = 2.0
# bootstrap은 로컬 우선 기동(최대 15초) 뒤 MANIFEST·relay.py
# 다운로드를 재시도하므로 45초로는 중간에 잘릴 수 있다. 단일 비행
# 잠금이 겹침을 막으니 90초까지 기다린다(다음 분 실행은 건너뜀).
BOOTSTRAP_TIMEOUT = 90.0
RECHECK_SECONDS = 10.0
MIRROR_TIMEOUT = 20.0

# bootstrap_relay.py의 DEFAULT_RELAY_CANDIDATES와 반드시 동일하게
# 유지한다(테스트로 고정). 죽은 릴레이 복구 때 여기서 찾은 설치본을
# --relay-path로 bootstrap에 명시해, 후보 목록이 어긋나 복구가
# 실패하는 일을 막는다(2026-12-25 ~/jarvis-phone-relay/ 누락 실측).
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


def find_default_relay(env=None, home=None):
    """bootstrap과 같은 규칙: 환경변수 명시 경로 우선, 그 외에는
    relay_data.json(2점)+run-relay.sh(1점) 증거 점수, 동점은 후보 순서."""
    env = os.environ if env is None else env
    home = Path(home) if home else Path.home()
    for key in ("NYANGSON_RELAY_PATH", "RELAY_PATH"):
        if env.get(key):
            explicit = Path(env[key]).expanduser()
            if explicit.is_file():
                return explicit
    existing = [home / rel for rel in DEFAULT_RELAY_CANDIDATES
                if (home / rel).is_file()]
    if not existing:
        return None

    def score(path):
        value = 0
        if (path.parent / "relay_data.json").exists():
            value += 2
        if (path.parent / "run-relay.sh").exists():
            value += 1
        return value

    return max(existing, key=score)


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
    candidates.append(Path.home() / "jarvis-phone-relay" / "bootstrap_relay.py")
    candidates.append(Path(__file__).resolve().parent / "bootstrap_relay.py")
    for path in candidates:
        if path.is_file():
            return path
    return None


def find_mirror_scripts(env=None, home=None):
    """레거시 미러 공간의 mirror-control.py 목록. 없으면 빈 목록.

    명시 환경변수 NYANGSON_MIRROR_SCRIPT가 있으면 그것만 본다.
    NYANGSON_MIRROR=0이면 끈다. 기본 탐색은 공간 폴더 규격
    ~/workspace/ts-spaces/*/mirror-control.py 뿐이다(엉뚱한 스크립트
    실행 방지)."""
    env = os.environ if env is None else env
    if str(env.get("NYANGSON_MIRROR", "")).strip() in ("0", "off", "no"):
        return []
    explicit = env.get("NYANGSON_MIRROR_SCRIPT")
    if explicit:
        path = Path(explicit).expanduser()
        return [path] if path.is_file() else []
    home = Path(home) if home else Path.home()
    base = home / "workspace" / "ts-spaces"
    try:
        return sorted(p for p in base.glob("*/mirror-control.py")
                      if p.is_file())
    except OSError:
        return []


def refresh_mirrors(scripts=None):
    """미러 스크립트들을 한 번씩 실행. (성공 수, 실패 사유 목록) 반환."""
    if scripts is None:
        scripts = find_mirror_scripts()
    ok = 0
    failures = []
    for script in scripts:
        try:
            proc = subprocess.run(
                [sys.executable, str(script)], capture_output=True,
                text=True, timeout=MIRROR_TIMEOUT)
        except subprocess.TimeoutExpired:
            failures.append("%s timeout %ds" % (script.name, MIRROR_TIMEOUT))
            continue
        except Exception as exc:
            failures.append("%s run failed: %s" % (script.name, exc))
            continue
        if proc.returncode == 0:
            ok += 1
        else:
            tail = (proc.stdout or proc.stderr or "").strip().splitlines()
            detail = tail[-1][:200] if tail else "exit %d" % proc.returncode
            failures.append("%s: %s" % (script.parent.name, detail))
    return ok, failures


def mirror_report(scripts=None):
    """미러 갱신 + 실패 보고 중복 억제.

    반환: (payload에 섞을 dict 또는 None, 보고해야 할 실패 사유 또는 None)
    같은 실패가 이어지면 사유를 다시 보고하지 않는다. 성공하면 기록을
    지워 다음 실패는 다시 보고된다."""
    if scripts is None:
        scripts = find_mirror_scripts()
    if not scripts:
        return None, None
    ok, failures = refresh_mirrors(scripts)
    info = {"mirror_scripts": len(scripts), "mirror_ok": ok}
    state_path = config_dir() / "mirror-fail-state.json"
    if not failures:
        try:
            state_path.unlink()
        except OSError:
            pass
        return info, None
    reason = "control mirror refresh failed: " + "; ".join(failures)
    previous = None
    try:
        previous = json.loads(state_path.read_text("utf-8")).get("reason")
    except Exception:
        pass
    info["mirror_error"] = reason
    if previous == reason:
        info["mirror_error_suppressed"] = True
        return info, None
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(
            {"reason": reason, "at": int(time.time())}), encoding="utf-8")
    except OSError:
        pass
    return info, reason


# ---- 냥손PC exe 채팅 전달 -------------------------------------------
# 관제판 [냥손PC exe 받기]가 직접 다운로드를 못 하면 릴레이가
# pc-exe-request.json에 pending 요청을 남긴다. keepalive가 매분
# 알아채 릴레이 8788로 개인화 exe를 만들어 your_files에 두고,
# 출력에 pc_exe_ready를 실어 크론이 채팅방 파일로 전달하게 한다.
PC_EXE_REQUEST_MAX_AGE = 900


def _pc_exe_request_path():
    return config_dir() / "pc-exe-request.json"


def _pc_exe_request_load():
    try:
        data = json.loads(_pc_exe_request_path().read_text(
            encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _pc_exe_request_save(data):
    path = _pc_exe_request_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(data, ensure_ascii=False).encode())
    finally:
        os.close(fd)
    os.replace(tmp, path)


def process_pc_exe_request(payload):
    """pending 요청 처리. (payload, 실패사유 or None) 반환."""
    req = _pc_exe_request_load()
    if req.get("status") != "pending":
        return payload, None
    age = int(time.time()) - int(req.get("requested_at") or 0)
    if age > PC_EXE_REQUEST_MAX_AGE:
        req.update(status="failed", error="request_expired")
        _pc_exe_request_save(req)
        return payload, "pc exe chat request expired without delivery"
    import base64
    import hashlib
    body = json.dumps({"action": "pc_exe_personalized",
                       "network_mode": "tailscale"}).encode()
    http_req = urllib.request.Request(
        "http://127.0.0.1:8788/control/action", data=body,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(http_req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:
        payload["pc_exe_error"] = type(exc).__name__
        return payload, None  # 다음 분 재시도
    inner = result.get("result") if isinstance(
        result.get("result"), dict) else result
    if not inner.get("ok") or not inner.get("exe_base64"):
        payload["pc_exe_error"] = inner.get("error") or "unknown"
        return payload, None
    data = base64.b64decode(inner["exe_base64"])
    filename = inner.get("filename") or \
        "pc-nyangson-personalized.exe"
    out_dir = Path.home() / "workspace" / "your_files"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / filename
    tmp = out_path.with_suffix(".exe.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, out_path)
    req.update(status="done", filename=filename,
               sha256=hashlib.sha256(data).hexdigest(),
               expires_at=inner.get("expires_at"),
               delivered_at=int(time.time()))
    _pc_exe_request_save(req)
    payload.update(
        pc_exe_ready=True,
        pc_exe_file="sandbox://workspace/your_files/" + filename,
        pc_exe_filename=filename,
        pc_exe_expires_at=inner.get("expires_at"),
        pc_exe_version=inner.get("pc_exe_version"))
    return payload, None


def emit(payload):
    print(json.dumps(payload, ensure_ascii=False))


def run(port, bootstrap_arg=None, mirror=True):
    started = time.monotonic()
    health = lite_health(port)
    if health:
        payload = {"ok": True, "relay_version": health.get("relay_version")}
        if mirror:
            info, reason = mirror_report()
            if info:
                payload.update(info)
            if reason:
                payload["ok"] = False
                payload["reason"] = reason
                payload["ms"] = round((time.monotonic() - started) * 1000)
                emit(payload)
                return 1
        payload, pc_reason = process_pc_exe_request(payload)
        payload["ms"] = round((time.monotonic() - started) * 1000)
        if pc_reason:
            payload["ok"] = False
            payload["reason"] = pc_reason
            emit(payload)
            return 1
        emit(payload)
        return 0

    bootstrap = find_bootstrap(bootstrap_arg)
    if bootstrap is None:
        emit({"ok": False, "reason": "relay dead and local bootstrap_relay.py not found"})
        return 1
    cmd = [sys.executable, str(bootstrap)]
    relay = find_default_relay()
    if relay is not None:
        cmd += ["--relay-path", str(relay)]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=BOOTSTRAP_TIMEOUT)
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
            payload = {"ok": True, "recovered": True,
                       "relay_version": health.get("relay_version")}
            if mirror:
                info, reason = mirror_report()
                if info:
                    payload.update(info)
                if reason:
                    payload["reason"] = reason
            payload["ms"] = round((time.monotonic() - started) * 1000)
            emit(payload)
            return 0
        time.sleep(0.5)
    emit({"ok": False, "reason": "relay still dead after bootstrap: " + detail})
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="냥손 keepalive (가벼운 한 줄 실행)")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("NYANGSON_RELAY_PORT", "8787")))
    parser.add_argument("--no-mirror", action="store_true",
                        help="관제 미러 갱신을 하지 않는다")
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
        return run(args.port, args.bootstrap, mirror=not args.no_mirror)
    finally:
        lock_file.close()


if __name__ == "__main__":
    sys.exit(main())
