#!/usr/bin/env python3
"""릴레이 고정 주소 관리자 — DDNS처럼, 폰은 주소 하나만 안다.

퀵터널은 VM이 교체될 때마다 주소가 바뀐다. 이 도구는 고정 HTTPS 호스트네임
하나를 정해 두고, 부팅 직후와 1분 간격 keepalive에서 그 주소가 지금 VM의
릴레이로 닿는지 확인해, 끊겼으면 커넥터(역 SSH 터널 / Cloudflare 네임드
터널)를 다시 띄우고, DDNS(DuckDNS)면 DNS 레코드를 갱신한다. 폰은 처음
페어링한 고정 주소만 계속 쓰므로 재페어링·링크 탭이 필요 없다.

중요: DDNS 자체는 DNS 레코드만 바꿀 뿐 인바운드 길을 만들지 않는다.
VM에 공인 IP+포트포워딩+TLS가 없으면 DuckDNS 이름만으로는 닿지 않는다.
그래서 이 도구는 고정 주소를 가진 사람용 옵션이다(① 내 서버 리버스
프록시+역 SSH 터널 ② Cloudflare 네임드 터널). 도메인이 없는 일반
사용자 기본값은 퀵터널+랑데부 비콘(릴레이가 알아서 송출)이고,
DuckDNS는 공인 인바운드가 실측될 때만 쓴다.
어느 방식이든 마지막에 고정 주소 health를 실제로 확인해야 "고정됐다"고
말한다. 확인 실패를 성공으로 속이지 않는다.

설정·키·토큰 파일은 홈 폴더 아래(~/.config/nyangson/)에 둔다. VM이
교체돼도 홈은 남으므로, 교체 뒤 첫 keepalive가 같은 고정 주소를 같은
릴레이 데이터로 다시 연결한다. 비밀값은 설정 파일에 직접 넣지 않고
token_file 경로만 적는다. 로그·상태 파일에 비밀값을 쓰지 않는다.

사용법:
  python3 tools/fixed_relay.py init --mode ssh-reverse \
      --fixed-url https://<내-릴레이-주소>/phone-relay \
      --ssh-host <내-서버> --ssh-user me --remote-port 18787
  python3 tools/fixed_relay.py init --mode cloudflare-named \
      --fixed-url https://<내-릴레이-주소> \
      --cloudflare-token-file ~/.config/nyangson/cloudflare-token
  python3 tools/fixed_relay.py ensure   # 부팅 직후 + 1분 cron에서 실행
  python3 tools/fixed_relay.py status
"""
import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_CONFIG = Path.home() / ".config" / "nyangson" / "fixed-relay.json"
MODES = ("ssh-reverse", "cloudflare-named", "duckdns", "external")


def expand(path):
    return Path(os.path.expandvars(str(path))).expanduser()


_PLACEHOLDER_SUFFIXES = (".example.com", ".example.net", ".example.org",
                         ".example", ".invalid", ".test")


def is_placeholder_host(host):
    host = (host or "").lower().rstrip(".")
    return (host in ("example.com", "example.net", "example.org")
            or host.endswith(_PLACEHOLDER_SUFFIXES))


def validate_config(cfg):
    mode = cfg.get("mode")
    if mode not in MODES:
        raise ValueError("mode는 %s 중 하나여야 해요" % "/".join(MODES))
    fixed = (cfg.get("fixed_url") or "").rstrip("/")
    parsed = urllib.parse.urlparse(fixed)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("fixed_url은 공개 HTTPS 주소여야 해요: %r" % fixed)
    if is_placeholder_host(parsed.hostname):
        raise ValueError("fixed_url에 예시 주소(example.com 등)를 쓸 수 없어요")
    local = (cfg.get("local_url") or "http://127.0.0.1:8787").rstrip("/")
    lp = urllib.parse.urlparse(local)
    if lp.scheme != "http" or lp.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("local_url은 루프백 http 주소여야 해요: %r" % local)
    if mode == "ssh-reverse":
        ssh = cfg.get("ssh") or {}
        if is_placeholder_host(ssh.get("host")):
            raise ValueError("ssh.host에 예시 주소를 쓸 수 없어요")
        if not ssh.get("host") or not ssh.get("remote_port"):
            raise ValueError("ssh-reverse에는 ssh.host와 ssh.remote_port가 필요해요")
    if mode == "cloudflare-named":
        cf = cfg.get("cloudflare") or {}
        if not cf.get("token_file"):
            raise ValueError("cloudflare-named에는 cloudflare.token_file이 필요해요")
    if mode == "duckdns":
        dd = cfg.get("duckdns") or {}
        if not dd.get("domain") or not dd.get("token_file"):
            raise ValueError("duckdns에는 duckdns.domain과 duckdns.token_file이 필요해요")
    return cfg


def load_config(path):
    path = expand(path)
    with open(path, encoding="utf-8") as f:
        return validate_config(json.load(f))


def health(base_url, timeout=5):
    """(ok, detail) — health JSON의 ok와 relay_version을 본다."""
    if is_placeholder_host(urllib.parse.urlparse(base_url or "").hostname):
        return False, {"error": "placeholder_url"}
    url = base_url.rstrip("/") + "/health"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "nyangson-fixed-relay"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace"))
        return bool(body.get("ok")), {"relay_version": body.get("relay_version") or body.get("version")}
    except Exception as e:  # 연결 실패·502·JSON 아님 전부 "안 닿음"
        return False, {"error": type(e).__name__}


def ssh_command(cfg):
    ssh = cfg["ssh"]
    local = urllib.parse.urlparse(cfg.get("local_url") or "http://127.0.0.1:8787")
    local_port = local.port or 80
    cmd = ["ssh", "-N",
           "-o", "ExitOnForwardFailure=yes",
           "-o", "ServerAliveInterval=15",
           "-o", "ServerAliveCountMax=3",
           "-o", "StrictHostKeyChecking=accept-new",
           "-o", "BatchMode=yes"]
    if ssh.get("port"):
        cmd += ["-p", str(ssh["port"])]
    if ssh.get("identity_file"):
        cmd += ["-i", str(expand(ssh["identity_file"]))]
    cmd += ["-R", "127.0.0.1:%d:127.0.0.1:%d" % (int(ssh["remote_port"]), local_port)]
    target = ssh["host"]
    if ssh.get("user"):
        target = "%s@%s" % (ssh["user"], target)
    cmd.append(target)
    return cmd


def cloudflare_command(cfg):
    cf = cfg["cloudflare"]
    return [cf.get("binary") or "cloudflared", "tunnel", "--no-autoupdate",
            "run", "--token-file", str(expand(cf["token_file"]))]


def connector_command(cfg):
    if cfg["mode"] == "ssh-reverse":
        return ssh_command(cfg)
    if cfg["mode"] == "cloudflare-named":
        return cloudflare_command(cfg)
    return None


def duckdns_update(cfg, opener=None):
    """DuckDNS 레코드 갱신. 토큰은 파일에서 읽고 어디에도 출력하지 않는다."""
    dd = cfg["duckdns"]
    token = expand(dd["token_file"]).read_text(encoding="utf-8").strip()
    domain = dd["domain"].removesuffix(".duckdns.org")
    params = {"domains": domain, "token": token, "ip": dd.get("ip") or "", "verbose": "true"}
    url = "https://www.duckdns.org/update?" + urllib.parse.urlencode(params)
    open_fn = opener or (lambda u: urllib.request.urlopen(u, timeout=10))
    with open_fn(url) as resp:
        text = resp.read().decode("utf-8", "replace").strip()
    first = text.splitlines()[0].strip() if text else ""
    if first != "OK":
        raise RuntimeError("DuckDNS 갱신 거부 (응답 첫 줄: %s)" % (first or "빈 응답"))
    return {"domain": domain + ".duckdns.org", "updated": "UPDATED" in text}


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def spawn_detached(cmd, log_path, pid_path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "ab")
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)
    pid_path.write_text(str(proc.pid), encoding="utf-8")
    return proc.pid


def state_paths(cfg, config_path):
    base = expand(cfg.get("state_dir") or (Path(config_path).expanduser().parent / "fixed-relay-state"))
    base.mkdir(parents=True, exist_ok=True)
    return base / "status.json", base / "connector.pid", base / "connector.log"


def publish_pointer(cfg):
    """고정 주소가 살아난 뒤 랑데부 포인터도 자동 송출한다(폴백 폰용)."""
    rv = cfg.get("rendezvous") or {}
    out = rv.get("pointer_out")
    if not out:
        return None
    local = (cfg.get("local_url") or "http://127.0.0.1:8787").rstrip("/")
    body = json.dumps({"relay_url": cfg["fixed_url"].rstrip("/")}).encode("utf-8")
    req = urllib.request.Request(local + "/rendezvous/pointer", method="POST", data=body)
    req.add_header("Content-Type", "application/json")
    token_env = rv.get("admin_token_env") or "RELAY_ADMIN_TOKEN"
    if os.environ.get(token_env):
        req.add_header("Authorization", "Bearer " + os.environ[token_env])
    with urllib.request.urlopen(req, timeout=10) as resp:
        pointer = json.loads(resp.read().decode("utf-8"))
    out_path = expand(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(pointer, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    publish = rv.get("publish_command")
    if publish:
        argv = [str(a).replace("{pointer}", str(out_path)) for a in publish]
        subprocess.run(argv, check=True, timeout=120)
    return {"pointer_out": str(out_path), "seq": pointer.get("seq")}


PROXY_KEYS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


def write_proxy_file(env=None, path=None):
    """에이전트 환경 프록시를 릴레이용 파일(600)에 기록한다.

    systemd 등 서비스 환경에는 프록시 자격이 없어 릴레이 비콘 연결이
    실패할 수 있다(2026-12-24 실측). ensure(keepalive)가 돌 때마다
    기록해 자격 교체에도 따라간다. 환경에 프록시가 없으면 기존 파일을
    건드리지 않고, 값은 출력·로그에 남기지 않는다.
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
        env.get("RELAY_PROXY_FILE")
        or Path.home() / ".config" / "nyangson" / "proxy.env").expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return True


def publish_board(cfg):
    """랑데부 비콘 재송출 요청(주소 변경·하루 경과 시에만 실제 송출).
    ensure가 1분마다 불러도 릴레이가 낡은 것만 골라 송출한다."""
    local = (cfg.get("local_url") or "http://127.0.0.1:8787").rstrip("/")
    body = json.dumps({"relay_url": cfg["fixed_url"].rstrip("/")}).encode("utf-8")
    req = urllib.request.Request(local + "/rendezvous/publish",
                                 method="POST", data=body)
    req.add_header("Content-Type", "application/json")
    rv = cfg.get("rendezvous") or {}
    token_env = rv.get("admin_token_env") or "RELAY_ADMIN_TOKEN"
    if os.environ.get(token_env):
        req.add_header("Authorization", "Bearer " + os.environ[token_env])
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ensure(cfg, config_path=DEFAULT_CONFIG, wait_seconds=25, health_fn=health,
           spawn_fn=spawn_detached, duckdns_fn=duckdns_update, sleep_fn=time.sleep):
    validate_config(cfg)
    status_path, pid_path, log_path = state_paths(cfg, config_path)
    fixed = cfg["fixed_url"].rstrip("/")
    local = (cfg.get("local_url") or "http://127.0.0.1:8787").rstrip("/")
    result = {"fixed_url": fixed, "mode": cfg["mode"], "checked_at": int(time.time()),
              "local_ok": False, "fixed_ok": False, "action": "none"}
    try:
        result["proxy_file_written"] = write_proxy_file()
    except OSError:
        result["proxy_file_written"] = False

    local_ok, local_detail = health_fn(local)
    result["local_ok"], result["local"] = local_ok, local_detail
    if not local_ok and cfg.get("relay_command"):
        relay_pid = status_path.parent / "relay.pid"
        spawn_fn([str(a) for a in cfg["relay_command"]],
                 status_path.parent / "relay.log", relay_pid)
        result["action"] = "relay_started"
        for _ in range(max(1, wait_seconds // 2)):
            sleep_fn(2)
            local_ok, local_detail = health_fn(local)
            if local_ok:
                break
        result["local_ok"], result["local"] = local_ok, local_detail

    fixed_ok, fixed_detail = health_fn(fixed)
    if not fixed_ok and local_ok:
        if cfg["mode"] == "duckdns":
            result["duckdns"] = duckdns_fn(cfg)
            result["action"] = "duckdns_updated"
        else:
            cmd = connector_command(cfg)
            if cmd:
                old_pid = pid_path.read_text(encoding="utf-8").strip() if pid_path.exists() else ""
                if old_pid and pid_alive(old_pid):
                    # 커넥터는 떠 있는데 고정 주소가 안 닿으면 매달린 것으로 보고 교체
                    try:
                        os.kill(int(old_pid), signal.SIGTERM)
                    except OSError:
                        pass
                result["connector_pid"] = spawn_fn(cmd, log_path, pid_path)
                result["action"] = "connector_started"
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            sleep_fn(2)
            fixed_ok, fixed_detail = health_fn(fixed)
            if fixed_ok:
                break
    result["fixed_ok"], result["fixed"] = fixed_ok, fixed_detail

    if fixed_ok:
        try:
            result["board"] = publish_board(cfg)
        except Exception as e:
            result["board_error"] = type(e).__name__
        try:
            pointer = publish_pointer(cfg)
            if pointer:
                result["rendezvous"] = pointer
        except Exception as e:
            result["rendezvous_error"] = type(e).__name__
    result["ok"] = bool(local_ok and fixed_ok)
    if not result["ok"]:
        result["hint"] = ("고정 주소 health가 실패했어요. DDNS 이름만으로는 인바운드가 "
                          "생기지 않으니 역터널/네임드 터널/리버스 프록시 설정을 확인하세요.")
    status_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def cmd_init(args):
    path = expand(args.config)
    if path.exists() and not args.force:
        print("설정이 이미 있어요: %s (--force로 덮어쓰기)" % path, file=sys.stderr)
        return 1
    cfg = {"mode": args.mode, "fixed_url": args.fixed_url.rstrip("/"),
           "local_url": args.local_url.rstrip("/")}
    if args.mode == "ssh-reverse":
        cfg["ssh"] = {"host": args.ssh_host, "user": args.ssh_user,
                      "port": args.ssh_port, "remote_port": args.remote_port,
                      "identity_file": args.identity_file}
    if args.mode == "cloudflare-named":
        cfg["cloudflare"] = {"token_file": args.cloudflare_token_file, "binary": "cloudflared"}
    if args.mode == "duckdns":
        cfg["duckdns"] = {"domain": args.duckdns_domain, "token_file": args.duckdns_token_file}
    validate_config(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    print("고정 주소 설정 저장: %s (mode=%s, fixed_url=%s)" % (path, cfg["mode"], cfg["fixed_url"]))
    print("다음: python3 tools/fixed_relay.py ensure  # 이후 부팅+1분 cron에서 같은 명령")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="릴레이 고정 주소 관리자 (DDNS처럼 주소 고정)")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    sub = ap.add_subparsers(dest="cmd", required=True)
    init = sub.add_parser("init", help="고정 주소 설정 만들기 (홈 폴더, VM 교체에도 남음)")
    init.add_argument("--mode", choices=MODES, required=True)
    init.add_argument("--fixed-url", required=True, help="폰이 영원히 쓸 공개 HTTPS 주소")
    init.add_argument("--local-url", default="http://127.0.0.1:8787")
    init.add_argument("--ssh-host"); init.add_argument("--ssh-user")
    init.add_argument("--ssh-port", type=int); init.add_argument("--remote-port", type=int)
    init.add_argument("--identity-file")
    init.add_argument("--cloudflare-token-file")
    init.add_argument("--duckdns-domain"); init.add_argument("--duckdns-token-file")
    init.add_argument("--force", action="store_true")
    sub.add_parser("ensure", help="고정 주소 확인·필요하면 커넥터/DDNS 복구 (cron용)")
    sub.add_parser("status", help="로컬·고정 주소 health와 마지막 상태")
    args = ap.parse_args(argv)

    if args.cmd == "init":
        return cmd_init(args)
    cfg = load_config(args.config)
    if args.cmd == "status":
        local_ok, local_detail = health(cfg.get("local_url") or "http://127.0.0.1:8787")
        fixed_ok, fixed_detail = health(cfg["fixed_url"])
        print(json.dumps({"mode": cfg["mode"], "fixed_url": cfg["fixed_url"],
                          "local_ok": local_ok, "local": local_detail,
                          "fixed_ok": fixed_ok, "fixed": fixed_detail},
                         ensure_ascii=False, indent=2))
        return 0 if (local_ok and fixed_ok) else 1
    # ensure: 동시 실행 잠금 (cron 겹침 방지)
    lock_path = expand(args.config).parent / "fixed-relay.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("다른 ensure가 실행 중이라 건너뜁니다")
            return 0
        result = ensure(cfg, args.config)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
