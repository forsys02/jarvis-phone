#!/usr/bin/env python3
"""퀵터널 감독자 — Muse가 손 안 써도 랑데부가 자동으로 돈다.

2026-12-24 실측 구멍: 퀵터널 주소가 회전했는데 아무도 새 터널을 띄워
랑데부 비콘을 재송출하지 않아, 폰은 hello 502로 폴링하고 관제판 기록은
옛 주소로 남아 "확인 실패"로 보였다. 복구에 Muse 수동 개입이 필요했다.

감독자 본체는 릴레이 내장 스레드가 15초마다 ensure를 돌린다(Muse VM엔 OS crontab 없음). 이 CLI는 수동 점검용:

  터널 생존·공개 URL health 점검
    → 죽었거나 주소가 바뀌면 새 퀵터널을 띄워 새 URL 확보
    → 릴레이에 현재 공개 주소 등록 + 랑데부 비콘 송출
      (POST /rendezvous/publish, 주소 변경 시 릴레이가 즉시 재송출)
    → 상태 파일(~/.config/nyangson/relay-state.json) 갱신
      (관제 공간 상태 카드가 매 새로고침마다 이 파일을 읽어 현재 주소를
       얻는다. 옛 주소를 공간 기록에 박아 두지 않는다)
    → 폰은 비콘을 읽어 탭 없이 스스로 갈아탄다(기존 랑데부)

멱등·동시 실행 잠금(flock), 실패 시 지수 백오프(최대 10분), 로그·상태
파일에 비밀값 금지, 프록시 파일 기록(--write-proxy-only 연동과 같은
파일을 ensure마다 갱신) 유지.

사용:
  python3 tunnel_supervisor.py init            # 설정 만들기(기본 localhost.run)
  python3 tunnel_supervisor.py ensure          # 1분 cron에서 실행
  python3 tunnel_supervisor.py install-cron    # 1분 cron 등록(멱등)
  python3 tunnel_supervisor.py status

터널 제공자: localhost-run(기본, ssh -R 80:... nokey@localhost.run),
cloudflared(cloudflared tunnel --url ...), custom(tunnel_command+url_regex).
설정·상태는 홈 폴더(~/.config/nyangson/)에 둬 VM 교체에도 남는다.
"""
import argparse
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "nyangson"
DEFAULT_CONFIG = CONFIG_DIR / "supervisor.json"
DEFAULT_STATE_FILE = CONFIG_DIR / "relay-state.json"  # 관제 공간이 읽는 기록
PROVIDERS = ("localhost-run", "cloudflared", "custom")
URL_PATTERNS = {
    "localhost-run": r"https://[A-Za-z0-9.-]+\.lhr\.life",
    "cloudflared": r"https://[A-Za-z0-9.-]+\.trycloudflare\.com",
    "custom": r"https://[A-Za-z0-9.-]+(?::\d+)?",
}
BACKOFF_BASE = 60
BACKOFF_MAX = 600


def expand(path):
    return Path(os.path.expandvars(str(path))).expanduser()


def validate_config(cfg):
    provider = cfg.get("provider") or "localhost-run"
    if provider not in PROVIDERS:
        raise ValueError("provider는 %s 중 하나여야 해요" % "/".join(PROVIDERS))
    local = (cfg.get("local_url") or "http://127.0.0.1:8787").rstrip("/")
    lp = urllib.parse.urlparse(local)
    if lp.scheme != "http" or lp.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("local_url은 루프백 http 주소여야 해요: %r" % local)
    if provider == "custom" and not cfg.get("tunnel_command"):
        raise ValueError("custom provider에는 tunnel_command가 필요해요")
    return cfg


def tunnel_command(cfg):
    local = urllib.parse.urlparse(cfg.get("local_url") or "http://127.0.0.1:8787")
    port = local.port or 80
    provider = cfg.get("provider") or "localhost-run"
    if provider == "localhost-run":
        return ["ssh", "-o", "StrictHostKeyChecking=accept-new",
                "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
                "-o", "ExitOnForwardFailure=yes", "-o", "BatchMode=yes",
                "-R", "80:127.0.0.1:%d" % port, "nokey@localhost.run"]
    if provider == "cloudflared":
        return [cfg.get("cloudflared_binary") or "cloudflared",
                "tunnel", "--no-autoupdate", "--url",
                "http://127.0.0.1:%d" % port]
    return [str(a).replace("{port}", str(port)) for a in cfg["tunnel_command"]]


def parse_tunnel_url(text, cfg):
    pattern = cfg.get("url_regex") or URL_PATTERNS[cfg.get("provider") or "localhost-run"]
    matches = re.findall(pattern, text or "")
    return matches[-1].rstrip("/") if matches else None


def health(base_url, timeout=15):
    """(ok, detail) — lite health의 ok와 relay_version/public_url을 본다.

    전체 /health(capabilities 약 13KB)를 퀵터널 너머로 5초 타임아웃으로
    찌르면 터널 지연(약 10초 실측)과 겹쳐 정상 터널을 죽은 것으로
    오판하고 감독자가 터널을 계속 갈아타는 churn이 생긴다(2026-12-24).
    lite health+15초로 그 오판을 막는다. 옛 릴레이는 lite 파라미터를
    무시하고 전체 health를 주므로 호환된다."""
    if not base_url:
        return False, {"error": "no_url"}
    try:
        req = urllib.request.Request(base_url.rstrip("/") + "/health?lite=1",
                                     headers={"User-Agent": "nyangson-supervisor"})
        # 환경 프록시를 타면 루프백/터널 health가 프록시 경유로 느려지거나
        # 실패한다. 감독자 점검은 직접 연결이 원칙이다.
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace"))
        return bool(body.get("ok")), {
            "relay_version": body.get("relay_version") or body.get("version"),
            "public_url": body.get("public_url"),
            "board": body.get("board") or {},
        }
    except Exception as e:
        return False, {"error": type(e).__name__}


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def pid_is_tunnel(pid):
    """PID 재사용 방지: cmdline이 터널 명령일 때만 우리 것으로 본다."""
    if not pid_alive(pid):
        return False
    try:
        cmd = pathlib_read_cmdline(pid)
    except OSError:
        return True  # /proc 없는 환경은 생존만으로 판단
    return any(k in cmd for k in ("localhost.run", "cloudflared", "ssh"))


def pathlib_read_cmdline(pid):
    from pathlib import Path as _P
    return _P("/proc/%s/cmdline" % int(pid)).read_bytes().replace(
        b"\0", b" ").decode("utf-8", "replace")


def decide(state, local_ok, public_ok, tunnel_alive, now):
    """감독자 판정(순수 함수, 테스트 대상).

    반환: "ok"(정상, 비콘 신선도만 확인) / "restart_tunnel" /
          "wait_backoff" / "local_down"(릴레이부터)"""
    if not local_ok:
        return "local_down"
    if public_ok:
        # 공개 health 성공이 터널 생존의 증거다(PID 판정보다 우선).
        return "ok"
    if state.get("next_retry_at") and now < state["next_retry_at"] \
            and not public_ok:
        return "wait_backoff"
    return "restart_tunnel"


def backoff_seconds(failures):
    return min(BACKOFF_MAX, BACKOFF_BASE * (2 ** max(0, failures - 1)))


PROXY_KEYS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


def write_proxy_file(env=None, path=None):
    """에이전트 환경 프록시를 릴레이용 파일(600)에 기록(값 출력 금지)."""
    env = os.environ if env is None else env
    lines = []
    for key in PROXY_KEYS:
        value = env.get(key) or env.get(key.upper())
        if value:
            lines.append("%s=%s" % (key, value))
    if not lines:
        return False
    path = Path(path) if path else Path(
        env.get("RELAY_PROXY_FILE") or CONFIG_DIR / "proxy.env").expanduser()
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


def publish_beacon(cfg, public_url):
    """릴레이에 현재 공개 주소 등록 + 비콘 송출(주소 변경 시 즉시 재송출)."""
    local = (cfg.get("local_url") or "http://127.0.0.1:8787").rstrip("/")
    body = json.dumps({"relay_url": public_url}).encode("utf-8")
    req = urllib.request.Request(local + "/rendezvous/publish",
                                 method="POST", data=body)
    req.add_header("Content-Type", "application/json")
    token_env = cfg.get("admin_token_env") or "RELAY_ADMIN_TOKEN"
    token = os.environ.get(token_env)
    if not token:
        token_file = expand(cfg.get("admin_token_file")
                            or CONFIG_DIR / "admin-token")
        try:
            token = token_file.read_text(encoding="utf-8").strip()
        except OSError:
            token = None
    if token:
        req.add_header("Authorization", "Bearer " + token)
    # 루프백 호출에 관리자 토큰이 실리므로 환경 프록시 경유 금지.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def state_paths(cfg):
    base = expand(cfg.get("state_dir") or CONFIG_DIR / "supervisor-state")
    base.mkdir(parents=True, exist_ok=True)
    return {
        "dir": base,
        "status": base / "status.json",
        "tunnel_pid": base / "tunnel.pid",
        "tunnel_log": base / "tunnel.log",
        "record": expand(cfg.get("state_file") or DEFAULT_STATE_FILE),
    }


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {} if default is None else default


def write_json_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def spawn_detached(cmd, log_path, pid_path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "ab")
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)
    pid_path.write_text(str(proc.pid), encoding="utf-8")
    return proc.pid


def ensure(cfg, wait_seconds=90, health_fn=health, spawn_fn=spawn_detached,
           publish_fn=publish_beacon, sleep_fn=time.sleep, now_fn=time.time,
           force=False):
    validate_config(cfg)
    paths = state_paths(cfg)
    state = load_json(paths["status"])
    record = load_json(paths["record"])
    now = int(now_fn())
    result = {"checked_at": now, "provider": cfg.get("provider") or "localhost-run",
              "action": "none", "ok": False}
    try:
        result["proxy_file_written"] = write_proxy_file()
    except OSError:
        result["proxy_file_written"] = False

    local = (cfg.get("local_url") or "http://127.0.0.1:8787").rstrip("/")
    local_ok, local_detail = health_fn(local)
    if not local_ok and cfg.get("relay_command"):
        spawn_fn([str(a) for a in cfg["relay_command"]],
                 paths["dir"] / "relay.log", paths["dir"] / "relay.pid")
        result["relay_started"] = True
        deadline = now_fn() + wait_seconds
        while now_fn() < deadline:
            sleep_fn(2)
            local_ok, local_detail = health_fn(local)
            if local_ok:
                break
    result["local_ok"] = local_ok

    # 현재 주소의 원본 우선순위: 감독자 상태 > 관제 기록 파일 > 릴레이 health
    log_url = None
    try:
        log_url = parse_tunnel_url(
            paths["tunnel_log"].read_text(encoding="utf-8", errors="replace"), cfg)
    except OSError:
        pass
    current_url = (log_url or state.get("public_url") or record.get("public_url")
                   or local_detail.get("public_url") or cfg.get("public_url"))
    tunnel_pid = state.get("tunnel_pid")
    if paths["tunnel_pid"].exists():
        tunnel_pid = paths["tunnel_pid"].read_text(encoding="utf-8").strip() or tunnel_pid
    tunnel_alive = pid_is_tunnel(tunnel_pid) if tunnel_pid else False
    public_ok, public_detail = (health_fn(current_url) if current_url
                                else (False, {"error": "no_url"}))
    result["public_url_before"] = current_url
    result["public_ok_before"] = public_ok
    result["tunnel_alive"] = tunnel_alive

    action = decide(state, local_ok, public_ok, tunnel_alive, now)
    if force and local_ok and action == "wait_backoff":
        action = "restart_tunnel"
    result["decision"] = action

    failures = int(state.get("failures") or 0)
    public_url = current_url
    beacon = None

    def beacon_failed(outcome):
        # 송출 결과의 failed/error도 실패다. 예외만 실패로 보면 비콘
        # 저장소가 죽어도 감독자가 ok로 보고한다(연습 2026-12-24).
        return isinstance(outcome, dict) and bool(
            outcome.get("failed") or outcome.get("error"))

    if action == "ok":
        # 정상: 비콘 신선도만 확인(릴레이가 낡은 것만 골라 재송출)
        try:
            beacon = publish_fn(cfg, public_url)
            if beacon_failed(beacon):
                result["beacon_error"] = "beacon_publish_failed"
        except Exception as e:
            result["beacon_error"] = type(e).__name__
        failures = failures + 1 if result.get("beacon_error") else 0
        result["action"] = "none"
    elif action == "restart_tunnel":
        # 옛 터널은 새 URL 검증 후에만 종료(높음 7). 로그는 비우지 않고
        # 시작 오프셋 이후만 읽어 옛 URL 오인을 막는다.
        try:
            log_offset = paths["tunnel_log"].stat().st_size
        except OSError:
            log_offset = 0
        new_pid = spawn_fn(tunnel_command(cfg), paths["tunnel_log"],
                           paths["tunnel_pid"])
        result["tunnel_pid"] = new_pid
        result["action"] = "tunnel_restarted"
        new_url = None
        deadline = now_fn() + wait_seconds
        while now_fn() < deadline:
            sleep_fn(2)
            try:
                raw = paths["tunnel_log"].read_bytes()[log_offset:]
                text = raw.decode("utf-8", "replace")
            except OSError:
                text = ""
            new_url = parse_tunnel_url(text, cfg)
            if new_url:
                ok, _detail = health_fn(new_url)
                if ok:
                    break
                new_url = new_url  # 주소는 잡혔고 health만 기다리는 중
            if not pid_alive(new_pid):
                break
        if new_url:
            ok, _detail = health_fn(new_url)
            if ok:
                if tunnel_pid and tunnel_alive and str(tunnel_pid) != str(new_pid):
                    try:
                        os.kill(int(tunnel_pid), signal.SIGTERM)
                    except OSError:
                        pass
                public_url = new_url
                public_ok = True
                try:
                    beacon = publish_fn(cfg, public_url)
                    if beacon_failed(beacon):
                        result["beacon_error"] = "beacon_publish_failed"
                        failures += 1
                    else:
                        failures = 0
                except Exception as e:
                    result["beacon_error"] = type(e).__name__
                    failures += 1
            else:
                # 느린 터널: 주소 후보를 상태에 남기고 다음 ensure에서
                # 재확인한다. 새 터널 프로세스는 죽이지 않는다.
                result["error"] = "new_tunnel_health_pending"
                result["candidate_url"] = new_url
                public_url = new_url
                failures += 1
        else:
            result["error"] = "new_tunnel_url_not_found"
            failures += 1
    elif action == "wait_backoff":
        result["action"] = "wait_backoff"
    else:  # local_down
        result["error"] = "local_relay_down"
        failures += 1

    result["public_url"] = public_url
    result["public_ok"] = bool(public_ok and action != "local_down")
    if beacon is not None:
        result["beacon"] = beacon
    result["failures"] = failures
    result["next_retry_at"] = (now + backoff_seconds(failures)) if failures else None
    result["ok"] = bool(local_ok and result["public_ok"] and not result.get("beacon_error"))

    # 자동 자동 원칙: 자동 복구가 안 되면 사용자가 설명할 필요 없이
    # Muse가 상태 파일/health만 읽고 조치할 수 있게 사유와 다음 조치
    # 힌트를 기록한다. 연속 실패가 쌓이면 Muse 예약 작업 감시층이
    # 이 trouble을 읽어 되살리기/보고한다.
    trouble = None
    if not result["ok"]:
        reason = (result.get("error") or result.get("beacon_error")
                  or action)
        hints = {
            "local_relay_down":
                "릴레이 프로세스가 죽음. Muse가 릴레이를 다시 띄우고 "
                "health 버전·감독자 스레드 생존을 확인",
            "beacon_publish_failed":
                "비콘 저장소 송출 실패. 프록시 파일(proxy.env) 자격과 "
                "네트워크를 확인하고 POST /rendezvous/publish 재시도",
            "new_tunnel_url_not_found":
                "새 터널 주소 확보 실패. 터널 로그(supervisor-state/"
                "tunnel.log)와 제공자 상태를 확인",
            "new_tunnel_health_pending":
                "새 터널 health 대기 중. 다음 ensure에서 재확인, "
                "계속되면 터널 제공자 교체 검토",
            "wait_backoff":
                "실패 백오프 대기 중. next_retry_at 이후 자동 재시도",
        }
        trouble = {"reason": reason, "failures": failures,
                   "since": state.get("trouble_since") or now,
                   "next_retry_at": result["next_retry_at"],
                   "hint_for_muse": hints.get(
                       reason, "health와 상태 파일을 읽고 조치")}
        result["trouble"] = trouble

    new_state = {"public_url": public_url, "tunnel_pid": result.get("tunnel_pid") or tunnel_pid,
                 "failures": failures, "next_retry_at": result["next_retry_at"],
                 "checked_at": now, "ok": result["ok"], "action": result["action"],
                 "trouble": trouble,
                 "trouble_since": trouble["since"] if trouble else None}
    write_json_atomic(paths["status"], new_state)
    # 관제 공간이 읽는 기록: 주소가 바뀌면 여기서 자동 갱신된다.
    write_json_atomic(paths["record"], {
        "public_url": public_url,
        "relay_url": public_url,
        "updated_at": now,
        "ok": result["ok"],
        "trouble": trouble,
        "beacon": beacon,
        "supervisor": {"action": result["action"], "checked_at": now,
                       "failures": failures},
    })
    return result


CRON_MARKER = "# nyangson-tunnel-supervisor"


def cron_line(script_path, config_path):
    return ("* * * * * /usr/bin/env python3 %s --config %s ensure "
            ">> %s 2>&1 %s" % (script_path, config_path,
                                CONFIG_DIR / "supervisor-cron.log", CRON_MARKER))


def install_cron(script_path, config_path, run_fn=subprocess.run):
    """1분 cron 등록(멱등). 기존 감독자 줄은 교체하고 나머지는 보존."""
    line = cron_line(script_path, config_path)
    proc = run_fn(["crontab", "-l"], capture_output=True, text=True)
    if proc.returncode != 0 and "no crontab" not in (proc.stderr or "").lower():
        # crontab 부재/오류를 빈 목록으로 취급해 기존 cron을 지우지 않는다.
        raise RuntimeError(
            "crontab 사용 불가(%s). Muse VM엔 OS crontab이 없어요. "
            "감독자 본체는 릴레이 내장 스레드이고, Muse 예약 작업은 "
            "되살리기 감시층으로 쓰세요." % (proc.stderr or "").strip()[:120])
    existing = proc.stdout if proc.returncode == 0 else ""
    kept = [l for l in existing.splitlines() if CRON_MARKER not in l]
    kept.append(line)
    new = "\n".join(kept) + "\n"
    proc = run_fn(["crontab", "-"], input=new, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError("crontab 등록 실패: %s" % (proc.stderr or "").strip()[:200])
    return line


def cmd_init(args):
    path = expand(args.config)
    if path.exists() and not args.force:
        print("설정이 이미 있어요: %s (--force로 덮어쓰기)" % path, file=sys.stderr)
        return 1
    cfg = {"provider": args.provider, "local_url": args.local_url.rstrip("/"),
           "state_file": str(DEFAULT_STATE_FILE)}
    if args.relay_command:
        cfg["relay_command"] = args.relay_command
    validate_config(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    print("감독자 설정 저장: %s (provider=%s)" % (path, cfg["provider"]))
    print("다음: 릴레이를 (재)시작하면 내장 감독자 스레드가 15초마다 ensure를 돌립니다. 수동 확인: python3 tunnel_supervisor.py ensure")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="냥손 퀵터널 감독자 (랑데부 완전 자동화)")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    sub = ap.add_subparsers(dest="cmd", required=True)
    init = sub.add_parser("init", help="감독자 설정 만들기")
    init.add_argument("--provider", choices=PROVIDERS, default="localhost-run")
    init.add_argument("--local-url", default="http://127.0.0.1:8787")
    init.add_argument("--relay-command", nargs="+",
                      help="릴레이가 죽었을 때 다시 띄울 명령")
    init.add_argument("--force", action="store_true")
    ens = sub.add_parser("ensure", help="점검·복구 한 번 (1분 cron용)")
    ens.add_argument("--force", action="store_true", help="백오프 무시하고 즉시 복구 시도")
    sub.add_parser("install-cron", help="1분 cron 등록(멱등)")
    sub.add_parser("status", help="감독자 상태·관제 기록 표시")
    args = ap.parse_args(argv)

    if args.cmd == "init":
        return cmd_init(args)
    if args.cmd == "install-cron":
        line = install_cron(str(Path(__file__).resolve()), str(expand(args.config)))
        print(json.dumps({"ok": True, "cron": line}, ensure_ascii=False))
        return 0
    cfg = validate_config(load_json(expand(args.config)))
    if args.cmd == "status":
        paths = state_paths(cfg)
        print(json.dumps({"status": load_json(paths["status"]),
                          "record": load_json(paths["record"])},
                         ensure_ascii=False, indent=2))
        return 0
    lock_path = expand(args.config).parent / "supervisor.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("다른 ensure가 실행 중이라 건너뜁니다")
            return 0
        result = ensure(cfg, force=args.force)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
