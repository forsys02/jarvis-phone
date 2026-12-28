#!/usr/bin/env python3
"""퀵터널 감독자 — Muse가 손 안 써도 랑데부가 자동으로 돈다.

2026-12-24 실측 구멍: 퀵터널 주소가 회전했는데 아무도 새 터널을 띄워
랑데부 비콘을 재송출하지 않아, 폰은 hello 502로 폴링하고 관제판 기록은
옛 주소로 남아 "확인 실패"로 보였다. 복구에 Muse 수동 개입이 필요했다.

감독자 본체는 릴레이 내장 스레드가 15초마다 ensure를 돌린다(Muse VM엔 OS crontab 없음). 이 CLI는 수동 점검용:

  터널 생존 점검(공개 주소에 접속하지 않는다 — 아래 로컬 체크 원칙)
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

터널 제공자: localhost-run(기본, 전용 SSH 키로 ssh -R 80:... localhost.run
— 키에 묶인 주소가 재연결에도 유지돼 권한 팝업이 반복되지 않는다.
nokey 익명은 재연결마다 주소가 바뀌어 폴백으로만 쓴다),
cloudflared(cloudflared tunnel --url ...), custom(tunnel_command+url_regex).
설정·상태는 홈 폴더(~/.config/nyangson/)에 둬 VM 교체에도 남는다.
공개 주소의 단일 원본은 상태 파일 relay-state.json이다. 옛
tunnel-url.txt는 ensure/init 때 제거한다(두 원본이 어긋나는 것 방지).
무인증 health는 {ok,version,relay_version,protocol_version,lite}만
나오므로 감독자는 공개 주소에서 ok/버전만 보고, 상세(public_url/board)는
루프백 주소+관리자 토큰 파일로만 조회한다. 관리자 토큰을 터널 너머
공개 주소로 보내지 않는다.

로컬 체크 원칙(2026-12-26 사용자 지시 "로컬 체크로 바꿔서 카드 없애줘"):
Muse 승인 카드는 호스트 단위라, VM 쪽이 자기 퀵터널 공개 주소
(lhr.life 등)에 접속할 때마다 주소 회전마다 새 카드가 뜬다. 폰이
릴레이에 접속하는 건 카드와 무관하다. 그래서 퀵터널 생존 판정은
공개 주소 fetch 없이 로컬 증거로만 한다: 로컬 릴레이 health ok +
터널 프로세스 생존(pid_is_tunnel, ssh는 ServerAlive·
ExitOnForwardFailure라 프로세스 생존≈포워딩 생존) + 터널 로그/상태에
기록된 현재 주소. 제공자 회전으로 로그에 새 주소가 찍히면 fetch
없이 그 주소를 채택한다. 새 터널 검증도 로그 주소 확보+프로세스
생존으로 끝낸다. 공개 주소 fetch가 남는 곳은 fixed provider뿐이다
(고정 호스트라 승인 카드는 평생 1회).
"""
import argparse
import fcntl
import inspect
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
PROVIDERS = ("localhost-run", "cloudflared", "custom", "fixed")
URL_PATTERNS = {
    "localhost-run": r"https://[A-Za-z0-9.-]+\.lhr\.life",
    "cloudflared": r"https://[A-Za-z0-9.-]+\.trycloudflare\.com",
    "custom": r"https://[A-Za-z0-9.-]+(?::\d+)?",
    "fixed": r"https://[A-Za-z0-9.-]+(?::\d+)?",
}
BACKOFF_BASE = 60
BACKOFF_MAX = 600
# ensure 한 번의 전체 상한. 예전에는 로컬 health 15초 + 공개 health 15초
# + 새 터널 대기 90초(반복마다 health 15초가 마감 뒤로 넘침) + 마지막
# health 15초 + 비콘 송출 20초가 합산돼 170초를 넘길 수 있었고, 상태
# 파일은 맨 끝에만 써서 호출자 타임아웃(60초 실측)에 죽으면 상태가
# new_tunnel_health_pending에 얼어붙었다(2026-12-24 척척이 실측).
# 이제 모든 단계 타임아웃을 남은 예산에서 배분하고, 진행 상태를
# 중간중간 기록해 어떤 경우에도 상한 안에 끝나고 상태가 전진한다.
ENSURE_BUDGET_SECONDS = 50
HEALTH_TIMEOUT = 15
LOCAL_HEALTH_TIMEOUT = 5
PUBLISH_TIMEOUT = 10
PUBLISH_RESERVE_SECONDS = 6
# 후보 터널이 이만큼 넘게 health를 못 받으면 죽은 것으로 보고 교체한다.
CANDIDATE_MAX_AGE_SECONDS = 180
# 터널 프로세스는 살아 있는데 현재 주소를 아직 모르는 상태(기동 직후
# 로그에 주소가 찍히기 전 등)를 이 횟수만큼은 기다린다. 새 터널 =
# 새 lhr.life 주소 = 승인 카드 반복이라, 살아 있는 터널을 성급히
# 갈아타지 않는다(2026-12-26 사용자 신고). 프로세스가 죽었으면
# 즉시 재시작한다.
PUBLIC_FAIL_RESTART_THRESHOLD = 2


def expand(path):
    return Path(os.path.expandvars(str(path))).expanduser()


_PLACEHOLDER_SUFFIXES = (".example.com", ".example.net", ".example.org",
                         ".example", ".invalid", ".test")


def is_placeholder_url(url):
    host = (urllib.parse.urlparse(url or "").hostname or "").lower().rstrip(".")
    return (host in ("example.com", "example.net", "example.org")
            or host.endswith(_PLACEHOLDER_SUFFIXES))


def clean_url(url):
    url = (url or "").strip().rstrip("/") if isinstance(url, str) else ""
    return None if not url or is_placeholder_url(url) else url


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
    if provider == "fixed":
        # 고정 주소 모드: 퀵터널을 띄우지 않는다. 자기 도메인/고정
        # 경로가 이미 릴레이로 닿는 구성(예: 리버스 프록시 경유)용.
        # 주소가 영원히 같아 origin 단위 승인 카드가 한 번만 뜬다.
        # 일반 사용자 기본값은 여전히 퀵터널+랑데부다.
        url = clean_url(cfg.get("public_url"))
        if not url or not url.startswith("https://"):
            raise ValueError("fixed provider에는 https public_url이 필요해요")
    return cfg


def tunnel_identity_path(cfg):
    """localhost.run 주소 고정용 전용 SSH 키 경로.

    nokey(익명) 무료 터널은 재연결마다 새 lhr.life 주소를 받고
    몇 시간 단위로도 회전한다(제공자 설계). 주소가 바뀌면 폰/브라우저가
    새 origin으로 봐서 사이트 권한을 다시 묻는다. 전용 키로 접속하면
    키에 묶인 같은 서브도메인이 재연결에도 유지된다(2026-12-26 실측:
    같은 키 2회 접속 → 같은 주소). 계정 가입은 필요 없다."""
    if cfg.get("tunnel_identity"):
        return expand(cfg["tunnel_identity"])
    base = expand(cfg.get("state_dir") or CONFIG_DIR)
    # state_dir는 .../supervisor-state, 키는 설정 폴더에 둔다.
    if cfg.get("state_dir"):
        base = base.parent
    return base / "tunnel_ed25519"


def ensure_tunnel_identity(cfg):
    """전용 키가 없으면 만든다(실패하면 None → nokey 폴백)."""
    if cfg.get("tunnel_nokey"):
        return None
    path = tunnel_identity_path(cfg)
    if path.exists():
        return path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "",
                        "-f", str(path), "-q"],
                       check=True, capture_output=True, timeout=15)
        os.chmod(path, 0o600)
        return path
    except Exception:
        return None


def tunnel_command(cfg):
    local = urllib.parse.urlparse(cfg.get("local_url") or "http://127.0.0.1:8787")
    port = local.port or 80
    provider = cfg.get("provider") or "localhost-run"
    if provider == "localhost-run":
        cmd = ["ssh", "-o", "StrictHostKeyChecking=accept-new",
               "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
               "-o", "ExitOnForwardFailure=yes", "-o", "BatchMode=yes"]
        identity = None if cfg.get("tunnel_nokey") \
            else tunnel_identity_path(cfg)
        if identity is not None and identity.exists():
            cmd += ["-i", str(identity), "-o", "IdentitiesOnly=yes"]
            target = "localhost.run"
        else:
            target = "nokey@localhost.run"
        return cmd + ["-R", "80:127.0.0.1:%d" % port, target]
    if provider == "cloudflared":
        return [cfg.get("cloudflared_binary") or "cloudflared",
                "tunnel", "--no-autoupdate", "--url",
                "http://127.0.0.1:%d" % port]
    return [str(a).replace("{port}", str(port)) for a in cfg["tunnel_command"]]


def parse_tunnel_url(text, cfg):
    pattern = cfg.get("url_regex") or URL_PATTERNS[cfg.get("provider") or "localhost-run"]
    matches = re.findall(pattern, text or "")
    return matches[-1].rstrip("/") if matches else None


def _read_json_deadline(resp, timeout):
    """응답 본문을 총 timeout 안에 읽는다.

    urllib timeout은 소켓 연산마다 걸려, 조금씩 흘려보내는 응답은
    전체로는 무한히 늘어날 수 있다. 청크마다 남은 시간을 소켓
    타임아웃으로 다시 걸고 마감 검사를 해 총 시간을 묶는다."""
    deadline = time.monotonic() + max(0.1, timeout)
    chunks = []
    total = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("response_deadline")
        sock = getattr(getattr(getattr(resp, "fp", None), "raw", None),
                       "_sock", None)
        if sock is not None:
            try:
                sock.settimeout(remaining)
            except OSError:
                pass
        chunk = resp.read(8192)
        if not chunk:
            break
        total += len(chunk)
        if total > 262144:
            raise ValueError("response_too_large")
        chunks.append(chunk)
    return json.loads(b"".join(chunks).decode("utf-8", "replace"))


def _is_loopback_url(base_url):
    host = urllib.parse.urlparse(base_url or "").hostname
    return host in ("127.0.0.1", "localhost", "::1")


def _proxies_from_file(path):
    """KEY=VALUE 프록시 파일에서 http/https/all 프록시만 읽는다(값 비공개)."""
    proxies = {}
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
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


def _proxies_from_env(env=None):
    env = os.environ if env is None else env
    proxies = {}
    for key in ("http_proxy", "https_proxy", "all_proxy"):
        value = env.get(key) or env.get(key.upper())
        if value:
            proxies[key[:-6]] = value
    return proxies


def _public_proxy_candidates(proxy_file=None, etc_path="/etc/environment",
                             env=None):
    """공개 주소 조회 후보: 프록시 파일 → /etc/environment → 환경 → 직접.

    Muse VM은 egress 프록시가 필수라 공개 주소 직접 연결은 항상
    실패할 수 있다(2026-12-24 척척이 실측: curl 프록시 경유는 정상,
    감독자 직접 health만 실패해 pending 누적·옛 주소 잔류). 릴레이
    비콘/자동업데이트와 같은 순서로 프록시를 먼저 쓰고, 프록시가
    없거나 일찍 실패하면 직접 연결로 폴백한다. 빈/중복 후보 제외."""
    env = os.environ if env is None else env
    if proxy_file is None:
        proxy_file = env.get("RELAY_PROXY_FILE") or CONFIG_DIR / "proxy.env"
    candidates = []
    for proxies in (_proxies_from_file(proxy_file),
                    _proxies_from_file(etc_path),
                    _proxies_from_env(env)):
        if proxies and proxies not in candidates:
            candidates.append(proxies)
    candidates.append({})
    return candidates


def _loopback_admin_token(admin_token=None, admin_token_file=None,
                          env=None):
    """루프백 상세 health용 관리자 토큰. 환경변수 → 토큰 파일 순.
    env를 명시로 넘긴 호출(테스트)은 파일까지 읽지 않는다."""
    if admin_token:
        return admin_token
    env_map = os.environ if env is None else env
    token = env_map.get("RELAY_ADMIN_TOKEN")
    if token:
        return token
    if admin_token_file is None and env is not None:
        return None
    path = expand(admin_token_file or CONFIG_DIR / "admin-token")
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def health(base_url, timeout=15, proxy_file=None,
           etc_path="/etc/environment", env=None,
           admin_token=None, admin_token_file=None):
    """(ok, detail) — lite health의 ok와 relay_version/public_url을 본다.

    전체 /health(capabilities 약 13KB)를 퀵터널 너머로 5초 타임아웃으로
    찌르면 터널 지연(약 10초 실측)과 겹쳐 정상 터널을 죽은 것으로
    오판하고 감독자가 터널을 계속 갈아타는 churn이 생긴다(2026-12-24).
    lite health+15초로 그 오판을 막는다. 옛 릴레이는 lite 파라미터를
    무시하고 전체 health를 주므로 호환된다.

    연결 경로: 루프백은 직접 연결만(프록시 금지)이고, 상세 health가
    필요하면 관리자 토큰 파일의 토큰을 루프백에만 실어 보낸다. 공개
    주소에는 관리자 토큰을 절대 보내지 않는다(ok/버전만으로 판정).
    공개 조회는 토큰이 실리지 않으므로 프록시 파일 경유를 허용하고,
    프록시가 없거나 일찍 실패하면 직접 연결로 폴백한다. 전체 시도는
    timeout 안에 묶는다(ensure 예산을 넘기지 않는다)."""
    if not base_url or is_placeholder_url(base_url):
        return False, {"error": "placeholder_url" if base_url else "no_url"}
    if _is_loopback_url(base_url):
        candidates = [{}]
    else:
        candidates = _public_proxy_candidates(proxy_file, etc_path, env)
    deadline = time.monotonic() + max(0.1, timeout)
    last_error = None
    for proxies in candidates:
        remaining = deadline - time.monotonic()
        if remaining <= 0.05:
            break
        try:
            headers = {"User-Agent": "nyangson-supervisor"}
            if _is_loopback_url(base_url):
                token = _loopback_admin_token(admin_token,
                                              admin_token_file, env)
                if token:
                    headers["Authorization"] = "Bearer " + token
            req = urllib.request.Request(
                base_url.rstrip("/") + "/health?lite=1", headers=headers)
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler(proxies))
            with opener.open(req, timeout=remaining) as resp:
                body = _read_json_deadline(resp, remaining)
            return bool(body.get("ok")), {
                "relay_version": body.get("relay_version") or body.get("version"),
                "public_url": body.get("public_url"),
                "board": body.get("board") or {},
                "via": "proxy" if proxies else "direct",
            }
        except Exception as e:
            last_error = type(e).__name__
    return False, {"error": last_error or "health_timeout"}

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
          "wait_backoff" / "wait_public_retry"(일시 실패 유예) /
          "local_down"(릴레이부터)"""
    if not local_ok:
        return "local_down"
    if public_ok:
        # public_ok는 로컬 증거 판정(로컬 health+터널 프로세스+로그
        # 주소) 또는 fixed 공개 health 결과다. 공개 주소 fetch 아님.
        return "ok"
    if state.get("next_retry_at") and now < state["next_retry_at"] \
            and not public_ok:
        return "wait_backoff"
    if tunnel_alive and int(state.get("public_fail_streak") or 0) \
            < PUBLIC_FAIL_RESTART_THRESHOLD:
        # 살아 있는 터널은 주소 미확보 일시 상태로 갈아타지 않는다.
        # 갈아타면 주소가 바뀌어 승인 카드가 반복된다.
        return "wait_public_retry"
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


def publish_beacon(cfg, public_url, timeout=PUBLISH_TIMEOUT):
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
    with opener.open(req, timeout=timeout) as resp:
        return _read_json_deadline(resp, timeout)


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


def cleanup_legacy_tunnel_url_files(paths=None, config_dir=None):
    """옛 tunnel-url.txt 제거. 공개 주소 단일 원본은 상태 파일
    (relay-state.json)이다. 지운 경로 목록을 반환한다."""
    candidates = []
    if config_dir is not None:
        candidates.append(Path(config_dir) / "tunnel-url.txt")
    if paths is not None:
        candidates.append(Path(paths["dir"]) / "tunnel-url.txt")
        candidates.append(Path(paths["record"]).parent / "tunnel-url.txt")
    removed = []
    for candidate in dict.fromkeys(candidates):
        try:
            candidate.unlink()
            removed.append(str(candidate))
        except OSError:
            pass
    return removed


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


def _accepts_timeout(fn):
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "timeout" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def ensure(cfg, wait_seconds=None, health_fn=health, spawn_fn=spawn_detached,
           publish_fn=publish_beacon, sleep_fn=time.sleep, now_fn=time.time,
           force=False):
    """점검·복구 한 번. 전체 예산(기본 50초) 안에 반드시 끝난다.

    wait_seconds를 주면 그 값이 전체 예산이다(연습 하네스의 가상 시계용).
    단계별 타임아웃은 남은 예산에서 배분하고, 진행 상태를 중간중간
    상태 파일에 기록해 호출자가 중간에 죽여도 상태가 얼어붙지 않는다.
    동시 ensure(릴레이 내장 스레드+수동 CLI)는 잠금으로 한 번에 하나만
    돈다. 예전에는 스레드가 잠금을 안 잡아 터널을 여럿 띄우고 서로의
    상태 기록을 덮었다."""
    validate_config(cfg)
    paths = state_paths(cfg)
    # 옛 tunnel-url.txt 정리: 상태 파일이 단일 원본이다. 기본 경로를
    # 쓰는 경우에만 ~/.config/nyangson 쪽도 함께 지운다(테스트 등
    # 사용자 지정 경로에서는 그 폴더들만 지운다).
    custom_paths = bool(cfg.get("state_dir") or cfg.get("state_file"))
    cleanup_legacy_tunnel_url_files(
        paths, config_dir=None if custom_paths else CONFIG_DIR)
    budget = float(wait_seconds) if wait_seconds else float(
        cfg.get("ensure_budget_seconds") or ENSURE_BUDGET_SECONDS)
    budget = max(1.0, budget)
    start = now_fn()
    deadline = start + budget
    real_deadline = time.monotonic() + budget
    now = int(start)

    lock_fd = os.open(paths["dir"] / "supervisor.lock",
                      os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock_fd)
        state = load_json(paths["status"])
        return {"checked_at": now, "action": "skipped_locked",
                "ok": bool(state.get("ok")),
                "public_url": state.get("public_url"),
                "error": "ensure_in_progress",
                "budget_seconds": budget}
    try:
        return _ensure_locked(cfg, paths, budget, deadline, real_deadline,
                              health_fn, spawn_fn, publish_fn, sleep_fn,
                              now_fn, force)
    finally:
        os.close(lock_fd)


def _ensure_locked(cfg, paths, budget, deadline, real_deadline,
                   health_fn, spawn_fn, publish_fn, sleep_fn, now_fn, force):
    state = load_json(paths["status"])
    record = load_json(paths["record"])
    now = int(now_fn())
    result = {"checked_at": now, "provider": cfg.get("provider") or "localhost-run",
              "action": "none", "ok": False, "budget_seconds": budget}
    try:
        result["proxy_file_written"] = write_proxy_file()
    except OSError:
        result["proxy_file_written"] = False

    def remaining():
        # 가상 시계(연습)와 실제 시계 중 먼저 닿는 마감을 따른다.
        return min(deadline - now_fn(), real_deadline - time.monotonic())

    # 송출 몫 예약은 예산에 비례한다(연습 하네스 예산 3초에서도 검증
    # 루프가 돌 수 있게).
    publish_reserve = min(PUBLISH_RESERVE_SECONDS, budget * 0.2)
    health_takes_timeout = _accepts_timeout(health_fn)
    publish_takes_timeout = _accepts_timeout(publish_fn)

    def call_health(url, cap):
        left = remaining()
        if left <= 0.2:
            return False, {"error": "ensure_budget_exhausted"}
        timeout = max(0.2, min(cap, left))
        if health_takes_timeout:
            return health_fn(url, timeout=timeout)
        return health_fn(url)

    def call_publish(url):
        left = remaining()
        if left <= 0.2:
            raise TimeoutError("ensure_budget_exhausted")
        timeout = max(0.2, min(PUBLISH_TIMEOUT, left))
        if publish_takes_timeout:
            return publish_fn(cfg, url, timeout=timeout)
        return publish_fn(cfg, url)

    failures = int(state.get("failures") or 0)
    public_fail_streak = int(state.get("public_fail_streak") or 0)
    candidate_url = state.get("candidate_url")
    candidate_since = state.get("candidate_since")
    trouble_since = state.get("trouble_since")
    tunnel_pid = state.get("tunnel_pid")
    if paths["tunnel_pid"].exists():
        tunnel_pid = paths["tunnel_pid"].read_text(
            encoding="utf-8").strip() or tunnel_pid

    def write_progress(public_url, action, error=None, beacon=None,
                       ok=False, next_retry_at=None):
        # 중간 기록: ensure가 중간에 죽어도 checked_at·후보 주소·사유가
        # 전진해 있어 다음 ensure와 관제판이 현재 상태를 안다.
        checked = int(now_fn())
        trouble = None
        if error:
            trouble = {"reason": error, "failures": failures,
                       "since": trouble_since or checked,
                       "next_retry_at": next_retry_at,
                       "hint_for_muse": _trouble_hint(error)}
        write_json_atomic(paths["status"], {
            "public_url": public_url, "candidate_url": candidate_url,
            "candidate_since": candidate_since, "tunnel_pid": tunnel_pid,
            "failures": failures, "public_fail_streak": public_fail_streak,
            "next_retry_at": next_retry_at,
            "checked_at": checked, "ok": ok, "action": action,
            "trouble": trouble,
            "trouble_since": trouble["since"] if trouble else None})
        write_json_atomic(paths["record"], {
            "public_url": public_url, "relay_url": public_url,
            "updated_at": checked, "ok": ok, "trouble": trouble,
            "beacon": beacon,
            "supervisor": {"action": action, "checked_at": checked,
                           "failures": failures}})

    local = (cfg.get("local_url") or "http://127.0.0.1:8787").rstrip("/")
    local_ok, local_detail = call_health(local, LOCAL_HEALTH_TIMEOUT)
    if not local_ok and cfg.get("relay_command"):
        spawn_fn([str(a) for a in cfg["relay_command"]],
                 paths["dir"] / "relay.log", paths["dir"] / "relay.pid")
        result["relay_started"] = True
        for _ in range(30):
            if remaining() <= publish_reserve:
                break
            sleep_fn(min(2, max(0.1, remaining() - publish_reserve)))
            local_ok, local_detail = call_health(local, LOCAL_HEALTH_TIMEOUT)
            if local_ok:
                break
    result["local_ok"] = local_ok

    # 현재 주소 원본: 후보(검증 대기 중 새 터널) > 감독자 상태 > 관제
    # 기록 > 릴레이 health > 터널 로그. 로그를 먼저 보면 여럿 뜬 옛
    # 터널 중 마지막 주소로 오인할 수 있어 맨 뒤로 내렸다.
    log_url = None
    try:
        log_url = parse_tunnel_url(
            paths["tunnel_log"].read_text(encoding="utf-8", errors="replace"), cfg)
    except OSError:
        pass
    if (cfg.get("provider") or "") == "fixed":
        # 고정 주소가 원본이다. 옛 퀵터널 주소 기록에 끌려가지 않는다.
        current_url = clean_url(cfg.get("public_url"))
        candidate_url = None
        candidate_since = None
    else:
        current_url = next((u for u in (clean_url(candidate_url),
                                         clean_url(state.get("public_url")),
                                         clean_url(record.get("public_url")),
                                         clean_url(local_detail.get("public_url")),
                                         clean_url(log_url),
                                         clean_url(cfg.get("public_url"))) if u),
                           None)
    candidate_url = clean_url(candidate_url)
    tunnel_alive = pid_is_tunnel(tunnel_pid) if tunnel_pid else False
    provider = cfg.get("provider") or "localhost-run"
    if provider == "fixed":
        # 고정 호스트는 승인 카드가 평생 1회라 공개 health로 고정
        # 경로 자체의 생존을 확인한다(퀵터널과 다른 판단 근거).
        public_cap = max(1.0, min(HEALTH_TIMEOUT,
                                  remaining() - publish_reserve))
        public_ok, public_detail = (call_health(current_url, public_cap)
                                    if current_url and local_ok
                                    else (False, {"error": "no_url"}))
        result["public_evidence"] = "fixed_public_health"
    else:
        # 로컬 체크 원칙: 퀵터널 공개 주소에는 접속하지 않는다.
        # 제공자가 같은 터널에서 주소를 회전시키면 로그에 새 주소가
        # 찍힌다 — 살아 있는 터널의 로그 주소는 그 자체가 증거라
        # fetch 없이 채택한다.
        if local_ok and tunnel_alive and log_url \
                and log_url != current_url:
            current_url = log_url
            result["adopted_log_url"] = log_url
        public_ok = bool(local_ok and current_url and tunnel_alive)
        public_detail = {"evidence": "local_health+tunnel_process+log_url"}
        result["public_evidence"] = public_detail["evidence"]
    result["public_url_before"] = current_url
    result["public_ok_before"] = public_ok
    result["tunnel_alive"] = tunnel_alive
    # 연속 실패 횟수: 성공하면 0, 실패하면 +1. decide가 이 값으로
    # 일시 실패 유예(wait_public_retry)와 재시작을 가른다.
    public_fail_streak = 0 if public_ok else public_fail_streak + 1
    result["public_fail_streak"] = public_fail_streak
    decide_state = dict(state, public_fail_streak=public_fail_streak)

    action = decide(decide_state, local_ok, public_ok, tunnel_alive, now)
    # 후보 터널이 살아 있으면 백오프 중이어도 health 재확인은 한다.
    # 예전에는 백오프(60~600초)가 재확인까지 막아 상태가 pending에
    # 머물렀고, --force는 새 터널을 또 띄워 주소만 회전시켰다.
    candidate_reusable = bool(
        candidate_url and tunnel_alive
        and (not candidate_since
             or now - int(candidate_since) <= CANDIDATE_MAX_AGE_SECONDS))
    if force and local_ok and action == "wait_backoff":
        action = "restart_tunnel"
    if action == "wait_backoff" and candidate_reusable:
        action = "restart_tunnel"
    result["decision"] = action
    public_url = current_url
    beacon = None

    def beacon_failed(outcome):
        if not isinstance(outcome, dict):
            return False
        if outcome.get("failed"):
            return True
        # 옛 릴레이는 이미 최신이라 건너뛴 경우도 error로 냈다.
        # 실제 실패(failed>0)가 없으면 정상 스킵으로 본다.
        if outcome.get("error") == "already_fresh_use_force":
            return False
        return bool(outcome.get("error"))

    def publish_and_count(url):
        nonlocal beacon, failures
        try:
            beacon = call_publish(url)
            if beacon_failed(beacon):
                result["beacon_error"] = "beacon_publish_failed"
                failures += 1
            else:
                failures = 0
        except Exception as e:
            result["beacon_error"] = type(e).__name__
            failures += 1

    if action == "ok":
        # 검증 끝난 주소다. 후보 표시는 지운다.
        candidate_url = None
        candidate_since = None
        publish_and_count(public_url)
        result["action"] = "none"
    elif action == "restart_tunnel" and (cfg.get("provider") or "") != "fixed":
        write_progress(public_url, "restarting_tunnel",
                       error="new_tunnel_health_pending")
        new_url = None
        new_pid = None
        old_tunnel_pid = None
        if candidate_reusable and candidate_url:
            # 살아 있는 후보 재사용: 새 터널을 띄우지 않는다.
            new_url = candidate_url
            new_pid = tunnel_pid
            result["candidate_reused"] = True
        else:
            if candidate_url and tunnel_alive:
                # 오래 health를 못 받은 후보는 교체한다.
                try:
                    os.kill(int(tunnel_pid), signal.SIGTERM)
                except (OSError, ValueError, TypeError):
                    pass
            candidate_url = None
            candidate_since = None
            try:
                log_offset = paths["tunnel_log"].stat().st_size
            except OSError:
                log_offset = 0
            # 주소 고정 키 준비(없으면 생성). 키가 있으면 재연결에도
            # 같은 lhr.life 주소가 유지돼 권한 팝업이 반복되지 않는다.
            if (cfg.get("provider") or "localhost-run") == "localhost-run":
                ensure_tunnel_identity(cfg)
            old_tunnel_pid = tunnel_pid
            new_pid = spawn_fn(tunnel_command(cfg), paths["tunnel_log"],
                               paths["tunnel_pid"])
            tunnel_pid = new_pid
            result["tunnel_pid"] = new_pid
            write_progress(public_url, "tunnel_spawned",
                           error="new_tunnel_health_pending")
        result["action"] = "tunnel_restarted"
        verified = False
        # 주소 확보+health 검증 루프. 반복 상한과 예산 마감이 둘 다 있어
        # 가상 시계가 멈춰 있어도 무한히 돌지 않는다.
        for _ in range(30):
            if remaining() <= publish_reserve:
                break
            if not candidate_reusable:
                try:
                    raw = paths["tunnel_log"].read_bytes()[log_offset:]
                    found = parse_tunnel_url(raw.decode("utf-8", "replace"), cfg)
                except OSError:
                    found = None
                if found and found != new_url:
                    # 대기 중 주소가 또 회전하면 최신 주소로 갈아탄다.
                    new_url = found
                    candidate_url = found
                    candidate_since = candidate_since or int(now_fn())
                    write_progress(new_url, "new_tunnel_health_pending",
                                   error="new_tunnel_health_pending")
            if new_url and new_pid and pid_alive(new_pid):
                # 로컬 체크 원칙: 새 주소에 접속해 검증하지 않는다.
                # 제공자가 로그에 주소를 찍었다는 것+터널 프로세스
                # 생존이 포워딩 성립의 증거다(승인 카드 0회).
                verified = True
                break
            if new_pid and not pid_alive(new_pid):
                break
            left = remaining() - publish_reserve
            if left <= 0:
                break
            sleep_fn(min(2, left))
        if new_url and verified:
            # 옛 터널 정리: 예전에는 tunnel_pid를 새 PID로 먼저 덮어써
            # 이 비교가 항상 거짓이라 옛 터널이 쌓였다(주소 여럿 공존).
            if old_tunnel_pid and str(old_tunnel_pid) != str(new_pid):
                try:
                    os.kill(int(old_tunnel_pid), signal.SIGTERM)
                except (OSError, ValueError, TypeError):
                    pass
            tunnel_pid = new_pid
            public_url = new_url
            public_ok = True
            public_fail_streak = 0
            candidate_url = None
            candidate_since = None
            publish_and_count(public_url)
        elif new_url:
            # 느린 터널: 후보를 상태에 남기고 다음 ensure가 재확인한다.
            # 터널 프로세스는 죽이지 않고, 다음번에 새로 띄우지도 않는다.
            result["error"] = "new_tunnel_health_pending"
            result["candidate_url"] = new_url
            candidate_url = new_url
            candidate_since = candidate_since or int(now_fn())
            public_url = new_url
            failures += 1
        else:
            result["error"] = "new_tunnel_url_not_found"
            failures += 1
    elif action == "wait_backoff":
        result["action"] = "wait_backoff"
    elif action == "wait_public_retry":
        # 일시 실패 유예: 터널·주소 그대로, 다음 틱에 재확인한다.
        # failures를 올리지 않아 백오프도 걸리지 않는다.
        result["action"] = "wait_public_retry"
    elif action == "restart_tunnel" and (cfg.get("provider") or "") == "fixed":
        # 고정 주소 모드에서는 퀵터널을 띄우지 않는다. 주소가 죽으면
        # 장애로 기록만 하고 고정 경로 복구를 기다린다(주소 불변).
        result["action"] = "fixed_unhealthy"
        result["error"] = "fixed_address_unhealthy"
        failures += 1
    else:  # local_down
        result["error"] = "local_relay_down"
        failures += 1

    result["public_url"] = public_url
    result["public_ok"] = bool(public_ok and action != "local_down")
    if beacon is not None:
        result["beacon"] = beacon
    result["failures"] = failures
    if not failures:
        result["next_retry_at"] = None
    elif action == "wait_backoff" and state.get("next_retry_at"):
        # 백오프 대기 중에는 기존 재시도 시각을 연장하지 않는다.
        # 매 틱(15초) now+backoff로 다시 쓰면 now < next_retry_at이
        # 영원히 참이 돼 restart_tunnel에 도달하지 못한다
        # (2026-12-26 척척이 약 40분 오프라인 장애).
        result["next_retry_at"] = state["next_retry_at"]
    else:
        result["next_retry_at"] = now + backoff_seconds(failures)
    result["ok"] = bool(local_ok and result["public_ok"]
                        and not result.get("beacon_error")
                        and not result.get("error"))
    result["elapsed_seconds"] = round(budget - remaining(), 2)

    trouble = None
    if not result["ok"] and action != "wait_public_retry":
        # 일시 실패 유예 1틱은 장애로 기록하지 않는다(관제 경고 깜빡임 방지).
        reason = (result.get("error") or result.get("beacon_error") or action)
        trouble = {"reason": reason, "failures": failures,
                   "since": trouble_since or now,
                   "next_retry_at": result["next_retry_at"],
                   "hint_for_muse": _trouble_hint(reason)}
        result["trouble"] = trouble
    trouble_since = trouble["since"] if trouble else None
    write_progress(public_url, result["action"],
                   error=(trouble or {}).get("reason"), beacon=beacon,
                   ok=result["ok"], next_retry_at=result["next_retry_at"])
    return result


def _trouble_hint(reason):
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
            "새 터널 health 대기 중. 감독자가 후보 터널을 재사용해 "
            "다음 ensure에서 재확인한다(새 터널을 또 띄우지 않음). "
            "후보가 3분 넘게 응답 없으면 자동 교체",
        "wait_backoff":
            "실패 백오프 대기 중. next_retry_at 이후 자동 재시도",
        "fixed_address_unhealthy":
            "고정 주소 health 실패. 퀵터널로 갈아타지 않는다(주소 불변). "
            "고정 경로(리버스 프록시/역터널) 복구를 확인",
    }
    return hints.get(reason, "health와 상태 파일을 읽고 조치")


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
    cleanup_legacy_tunnel_url_files(config_dir=CONFIG_DIR)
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
    # 잠금은 ensure 자체가 잡는다(내장 스레드와 CLI 공통).
    result = ensure(cfg, force=args.force)
    if result.get("action") == "skipped_locked":
        print("다른 ensure가 실행 중이라 건너뜁니다")
        return 0
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
