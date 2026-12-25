#!/usr/bin/env python3
"""냥손 자비스 재접속 연습 루프 — 끊김 주입 → 자동 복구 반복 연습.

연습 원칙(2026-12-24): 안전한 범위에서 반복 연습하고, 구간 시간을
기록하고, 헤맨 지점을 스크립트/분기문으로 굳힌다. 예상 밖이면 멈추고
보고한다. 이 루프는 실기기 없이 시뮬레이션으로 전 시나리오를 돌린다:
실제 릴레이(HTTP 서버)와 실제 감독자 ensure를 쓰고, 터널·비콘 저장소·
폰만 가짜로 대체한다. 폰 시뮬레이션은 APK RelayClient/RelayService와
같은 규칙(폴링 실패 3회 후 랑데부, 백오프 2/4/8/16/30초, 비콘 seq
단조·7일 신선도·HMAC·AES-GCM 복호화)으로 판정한다.

시나리오: 터널 강제 종료 / 주소 회전 / 릴레이 재시작 / 자동업데이트
exec / 프록시 없음·교체 / 비콘 송출 실패 / 비콘 만료 임박 / seq 역행 /
폰 백오프 중 주소 변경 / 관리자 토큰 자동 생성 / 상태 파일 깨짐 /
감독자 스레드 생존.

사용:
  python3 tools/reconnect_practice.py            # 전 시나리오 1회전 + 표
  python3 tools/reconnect_practice.py --rounds 3 # 3회전 반복 연습
  python3 tools/reconnect_practice.py --json     # 기계 판독용
구간 시간은 tools/reconnect_practice_history.jsonl에 누적해 병목을 본다
(커밋 대상 아님, .gitignore).
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import subprocess
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "relay"))
sys.path.insert(0, str(ROOT / "tools"))
import relay as relay_mod  # noqa: E402
import tunnel_supervisor as ts  # noqa: E402

HISTORY = Path(__file__).parent / "reconnect_practice_history.jsonl"
POLL_BACKOFF = [2, 4, 8, 16, 30]          # RelayService.POLL_BACKOFF_MS
RENDEZVOUS_AFTER = 3                       # RelayService.RENDEZVOUS_AFTER_FAILURES
SUPERVISOR_TICK = 15                       # 릴레이 내장 감독자 주기(초)


# ---------------------------------------------------------------- 가짜들
class FakeBoard:
    """Firebase RTDB 비콘 저장소 대체. fail=True면 송출/계정 생성 실패."""
    base_url = "https://board.example.com"

    def __init__(self):
        self.cells = {}
        self.accounts = 0
        self.fail = False

    def pointer_url(self, uid):
        return "%s/pointers/%s.json" % (self.base_url, uid)

    def create_account(self):
        if self.fail:
            raise RuntimeError("board_down")
        self.accounts += 1
        return {"uid": "uid%d" % self.accounts,
                "refresh_token": "refresh-%d" % self.accounts}

    def publish(self, uid, refresh_token, value):
        if self.fail:
            raise RuntimeError("board_down")
        assert isinstance(value, str) and len(value) <= 4096
        self.cells[uid] = value
        return True


def decrypt_pointer(secret_hex, pointer):
    """폰 RelayClient v3와 같은 유도/복호화."""
    secret = bytes.fromhex(secret_hex)
    enc_key = hashlib.sha256(secret + b"nyangson-rendezvous-v3-enc").digest()
    nonce = base64.b64decode(pointer["nonce"])
    ct_tag = base64.b64decode(pointer["ct"])
    ct, tag = ct_tag[:-16], ct_tag[-16:]
    words = relay_mod._aes256_round_keys(enc_key)
    h_int = int.from_bytes(
        relay_mod._aes256_encrypt_block(words, b"\0" * 16), "big")
    aad = ("nyangson-rendezvous-v3\n%s\n%d\n%d" % (
        pointer["pair_id"], pointer["seq"], pointer["issued_at"])).encode()
    s = relay_mod._ghash(h_int, aad, ct)
    mask = int.from_bytes(relay_mod._aes256_encrypt_block(
        words, nonce + b"\0\0\0\x01"), "big")
    if (s ^ mask).to_bytes(16, "big") != tag:
        raise ValueError("gcm_tag_mismatch")
    plain = bytearray()
    counter = 2
    for i in range(0, len(ct), 16):
        stream = relay_mod._aes256_encrypt_block(
            words, nonce + counter.to_bytes(4, "big"))
        plain.extend(b ^ k for b, k in zip(ct[i:i + 16], stream))
        counter += 1
    return bytes(plain).decode()


class SimPhone:
    """APK 폴링/랑데부 규칙 시뮬레이션. hello는 실제 HTTP로 릴레이에 친다."""

    def __init__(self, env, device_token, pair_id, rendezvous_url, relay_url, rendezvous_secret=None):
        self.env = env
        self.device_token = device_token
        self.pair_id = pair_id
        self.rendezvous_url = rendezvous_url
        self.relay_url = relay_url
        self.rendezvous_secret = rendezvous_secret
        self.last_seq = 0
        self.failures = 0
        self.last_error = None

    def hello(self):
        if not self.env.tunnel_alive(self.relay_url):
            self.last_error = "hello_tunnel_down"
            return False
        # 토큰 보내기 전 릴레이 신원 증명 확인(주소 재활용 탈취 방지)
        nonce = "simnonce0123456789abcdef"
        try:
            with urllib.request.urlopen(
                    self.env.local_url + "/identity?pair_id=" + self.pair_id
                    + "&nonce=" + nonce, timeout=5) as resp:
                ident = json.loads(resp.read().decode())
            key = hashlib.sha256(self.device_token.encode()).digest()
            proof = hmac.new(key, ("nyangson-identity-v1\n%s\n%s"
                                   % (self.pair_id, nonce)).encode(),
                             hashlib.sha256).hexdigest()
            if not hmac.compare_digest(proof, ident.get("proof") or ""):
                self.last_error = "relay_identity_failed"
                return False
        except Exception as e:
            self.last_error = "relay_identity_" + type(e).__name__
            return False
        req = urllib.request.Request(self.env.local_url + "/hello",
                                     method="POST",
                                     data=json.dumps(
                                         {"device": "sim-phone"}).encode())
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", "Bearer " + self.device_token)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = json.loads(resp.read().decode())
            if body.get("rendezvous_url"):
                self.rendezvous_url = body["rendezvous_url"]
            self.last_error = None
            return True
        except Exception as e:
            self.last_error = "hello_" + type(e).__name__
            return False

    def try_rendezvous(self):
        """RelayClient.fetchRendezvous와 같은 검증. (성공, 사유)"""
        uid = self.rendezvous_url.rstrip("/").split("/")[-1].replace(
            ".json", "") if self.rendezvous_url else None
        cell = self.env.board.cells.get(uid) if uid else None
        if not cell:
            return False, "rendezvous_empty"
        try:
            pointer = json.loads(cell)
            if isinstance(pointer, str):
                pointer = json.loads(pointer)
        except ValueError:
            return False, "rendezvous_bad_json"
        if pointer.get("v") != 3:
            return False, "rendezvous_bad_version"
        seq = int(pointer.get("seq") or 0)
        issued = int(pointer.get("issued_at") or 0)
        if pointer.get("pair_id") != self.pair_id:
            return False, "rendezvous_pair_mismatch"
        if seq <= self.last_seq:
            return False, "rendezvous_stale_seq"
        now = int(time.time())
        if issued <= 0 or issued > now + 3600 or issued < now - 7 * 86400:
            return False, "rendezvous_stale_pointer"
        secret = bytes.fromhex(self.rendezvous_secret or "")
        key = hashlib.sha256(secret + b"nyangson-rendezvous-v3-sig").digest()
        message = "nyangson-rendezvous-v3\n%s\n%d\n%d\n%s\n%s" % (
            pointer["pair_id"], seq, issued, pointer["nonce"],
            pointer["ct"])
        sig = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, pointer.get("sig") or ""):
            return False, "rendezvous_bad_signature"
        try:
            relay_url = decrypt_pointer(self.rendezvous_secret, pointer)
        except Exception:
            return False, "rendezvous_decrypt_failed"
        self.relay_url = relay_url
        self.last_seq = seq
        return True, "switched_seq_%d" % seq

    def poll_until_hello(self, max_virtual=600):
        """가상 시간으로 폴링 백오프를 돌려 hello 재개까지 초를 잰다.
        감독자 개입은 호출자가 가상 시각에 맞춰 ensure를 돌려준다."""
        virtual = 0
        while virtual <= max_virtual:
            if self.hello():
                self.failures = 0
                return virtual, None
            self.failures += 1
            if self.failures >= RENDEZVOUS_AFTER:
                ok, reason = self.try_rendezvous()
                if ok:
                    self.failures = 0
                    continue
                self.last_error = reason
            wait = POLL_BACKOFF[min(self.failures - 1, len(POLL_BACKOFF) - 1)]
            virtual += wait
            self.env.advance_virtual(wait)
        return None, self.last_error or "hello_timeout"


class Env:
    """시나리오 1개 분량의 세계: 릴레이+감독자+가짜 터널+폰."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.data_path = str(base / "relay_data.json")
        self.board = FakeBoard()
        self.admin_token = "practice-admin-token"
        self.token_file = base / "admin-token"
        self.token_file.write_text(self.admin_token + "\n", encoding="utf-8")
        os.chmod(self.token_file, 0o600)
        self.tunnels = {}          # url -> {"alive": bool, "pending": int}
        self.tunnel_counter = 0
        self.relay_alive = True
        self.virtual_now = int(time.time())
        self.next_tick_at = self.virtual_now + SUPERVISOR_TICK
        self.supervisor_ticks = 0
        self.start_relay()
        self.cfg = {"provider": "localhost-run",
                    "local_url": self.local_url,
                    "state_dir": str(base / "supervisor-state"),
                    "state_file": str(base / "relay-state.json"),
                    "admin_token_file": str(self.token_file)}
        self.phone = None
        self.pair_id = None

    # -- 릴레이 수명
    def start_relay(self):
        self.relay = relay_mod.Relay(self.data_path,
                                     admin_token=self.admin_token,
                                     board_client=self.board)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), relay_mod.make_handler(self.relay))
        self.local_url = "http://127.0.0.1:%d" % self.server.server_address[1]
        if hasattr(self, "cfg"):
            self.cfg["local_url"] = self.local_url
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.relay_alive = True

    def stop_relay(self):
        self.relay_alive = False
        self.server.shutdown()
        self.server.server_close()

    def restart_relay(self):
        self.stop_relay()
        self.start_relay()

    def close(self):
        try:
            self.stop_relay()
        except Exception:
            pass
        for t in self.tunnels.values():
            proc = t.get("proc")
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
        self.tmp.cleanup()

    # -- 가짜 터널
    def new_tunnel(self, pending=0):
        self.tunnel_counter += 1
        url = "https://t%d.lhr.life" % self.tunnel_counter
        # 로컬 체크 원칙: 감독자는 공개 주소 fetch 없이 터널
        # 프로세스 생존+로그 주소로 판정한다. 가짜 터널도 실제
        # 프로세스(cmdline에 ssh localhost.run)로 모델링한다.
        proc = subprocess.Popen(
            [sys.executable, "-c",
             "import time; time.sleep(600)  # ssh localhost.run"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.tunnels[url] = {"alive": True, "pending": pending,
                             "proc": proc}
        return url

    def tunnel_alive(self, url):
        t = self.tunnels.get(url)
        return bool(t and t["alive"] and t["pending"] <= 0)

    def kill_tunnel(self, url):
        if url in self.tunnels:
            self.tunnels[url]["alive"] = False
            proc = self.tunnels[url].get("proc")
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass

    def health_fn(self, url):
        if "127.0.0.1" in url:
            return self.relay_alive, {"public_url":
                                      self.relay.store.data.get("public_url")}
        t = self.tunnels.get(url)
        if not t or not t["alive"]:
            return False, {"error": "tunnel_down"}
        if t["pending"] > 0:
            t["pending"] -= 1
            return False, {"error": "tunnel_pending"}
        return True, {"public_url": url}

    def spawn_fn(self, cmd, log_path, pid_path):
        url = self.new_tunnel(pending=getattr(self, "spawn_pending", 0))
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("tunneled %s\n" % url)
        pid = self.tunnels[url]["proc"].pid
        Path(pid_path).write_text(str(pid), encoding="utf-8")
        return pid

    # -- 감독자 1틱 (가상 시계)
    def supervisor_tick(self, force=False):
        self.supervisor_ticks += 1
        return ts.ensure(self.cfg, wait_seconds=3, health_fn=self.health_fn,
                         spawn_fn=self.spawn_fn,
                         publish_fn=ts.publish_beacon,
                         sleep_fn=lambda s: time.sleep(0.01),
                         now_fn=lambda: self.virtual_now, force=force)

    def advance_virtual(self, seconds):
        """가상 시간 전진. 감독자 틱 경계를 넘으면 ensure를 돌린다."""
        target = self.virtual_now + seconds
        while self.next_tick_at <= target:
            self.virtual_now = self.next_tick_at
            self.next_tick_at += SUPERVISOR_TICK
            if self.relay_alive:
                self.supervisor_tick()
        self.virtual_now = target

    # -- 초기 페어링
    def setup_pair(self):
        url = self.new_tunnel()
        created = self.relay.pair_new(relay_url=url)
        claimed, err = self.relay.pair_claim(created["code"], "sim-phone")
        assert err is None, err
        self.pair_id = created["pair_id"]
        outcome = self.relay.publish_all_board(url, force=True)
        assert outcome["published"] == 1, outcome
        self.phone = SimPhone(self, claimed["device_token"], self.pair_id,
                              claimed["rendezvous_url"], url,
                              claimed.get("rendezvous_secret"))
        ok, reason = self.phone.try_rendezvous()
        assert ok, reason
        assert self.phone.hello()
        # 감독자 상태/관제 기록을 현재 주소로 맞춰 둔다
        paths = ts.state_paths(self.cfg)
        with open(paths["tunnel_log"], "a", encoding="utf-8") as f:
            f.write("tunneled %s\n" % url)
        paths["tunnel_pid"].write_text(
            str(self.tunnels[url]["proc"].pid), encoding="utf-8")
        self.supervisor_tick()
        return url

    def beacon_seq(self):
        pair = self.relay.store.data["pairs"].get(self.pair_id) or {}
        return pair.get("rendezvous_seq")

    def record_url(self):
        return ts.load_json(Path(self.cfg["state_file"])).get("public_url")


class Result:
    def __init__(self, name):
        self.name = name
        self.ok = False
        self.wall_s = None
        self.recovery_virtual_s = None
        self.seq_before = None
        self.seq_after = None
        self.detail = ""
        self.hole = None      # 발견한 구멍/개선 메모

    def row(self):
        return {"scenario": self.name, "ok": self.ok,
                "wall_s": round(self.wall_s, 3) if self.wall_s else None,
                "recovery_virtual_s": self.recovery_virtual_s,
                "seq_before": self.seq_before, "seq_after": self.seq_after,
                "detail": self.detail, "hole": self.hole}


def scenario(fn):
    def wrapped():
        env = Env()
        r = Result(fn.__name__)
        started = time.time()
        try:
            fn(env, r)
        except Exception as e:  # 예상 밖이면 멈추고 보고(연습 원칙)
            r.ok = False
            r.detail = "예외 %s: %s" % (type(e).__name__, e)
        finally:
            r.wall_s = time.time() - started
            env.close()
        return r
    wrapped.__name__ = fn.__name__
    return wrapped


# ---------------------------------------------------------------- 시나리오
@scenario
def tunnel_kill(env, r):
    """터널 강제 종료 → 감독자 틱이 새 터널+비콘, 폰 hello 재개."""
    url = env.setup_pair()
    r.seq_before = env.beacon_seq()
    env.kill_tunnel(url)
    virtual, err = env.phone.poll_until_hello()
    r.recovery_virtual_s = virtual
    r.seq_after = env.beacon_seq()
    r.ok = virtual is not None and env.record_url() == env.phone.relay_url \
        and env.phone.relay_url != url
    r.detail = "새 주소 %s, 관제 기록 일치=%s" % (
        env.phone.relay_url, env.record_url() == env.phone.relay_url)
    if err:
        r.detail += ", err=" + err


@scenario
def tunnel_rotation(env, r):
    """제공자가 주소를 회전(로그에 새 URL, 옛 주소 사망) → 감독자가 채택."""
    url = env.setup_pair()
    r.seq_before = env.beacon_seq()
    new_url = env.new_tunnel()
    # 회전은 같은 터널 프로세스에서 주소만 바뀐다: 옛 주소는 폰
    # 기준 사망, 프로세스는 살아 있어 감독자가 로그 주소 채택.
    env.tunnels[url]["alive"] = False
    env.tunnels[new_url]["proc"] = env.tunnels[url]["proc"]
    paths = ts.state_paths(env.cfg)
    with open(paths["tunnel_log"], "a", encoding="utf-8") as f:
        f.write("tunneled %s\n" % new_url)
    tick = env.supervisor_tick()
    virtual, err = env.phone.poll_until_hello()
    r.recovery_virtual_s = virtual
    r.seq_after = env.beacon_seq()
    r.ok = tick["ok"] and env.phone.relay_url == new_url \
        and env.record_url() == new_url
    r.detail = "감독자 action=%s, 폰 주소=%s" % (tick["action"],
                                                env.phone.relay_url)


@scenario
def relay_restart(env, r):
    """릴레이 재시작 → 페어링·public_url·seq 영속, hello 재개."""
    url = env.setup_pair()
    r.seq_before = env.beacon_seq()
    env.restart_relay()
    r.ok = env.relay.store.data.get("public_url") == url \
        and env.phone.hello()
    env.relay.publish_all_board(url, force=True)
    r.seq_after = env.beacon_seq()
    r.ok = r.ok and r.seq_after > r.seq_before and env.phone.hello()
    r.recovery_virtual_s = 0
    r.detail = "public_url 영속, seq 단조 증가"


@scenario
def autoupdate_exec(env, r):
    """자동업데이트 적용+exec 재시작 시뮬레이션: 새 소스 교체 후 재기동해도
    페어링이 살아 hello가 이어진다."""
    url = env.setup_pair()
    r.seq_before = env.beacon_seq()
    target = Path(env.tmp.name) / "relay_copy.py"
    source = (ROOT / "relay" / "relay.py").read_text(encoding="utf-8")
    import re
    new_version = "99.0.0"
    source = re.sub(r'^VERSION = "[^"]*"', 'VERSION = "%s"' % new_version,
                    source, flags=re.M)
    target.write_text(source.replace(new_version, relay_mod.VERSION),
                      encoding="utf-8")
    manifest = {"relay_version": new_version,
                "protocol_version": relay_mod.PROTOCOL_VERSION,
                "relay_url": "relay.py",
                "relay_sha256": hashlib.sha256(
                    source.encode()).hexdigest()}
    restarted = []
    updater = relay_mod.SelfUpdater(
        env.relay, manifest_url="https://example.com/MANIFEST.json",
        target_path=str(target),
        # 연습 픽스처는 릴리스 개인키로 서명할 수 없다. 서명 검증 자체는
        # test_relay/test_sign_manifest가 위조 거부까지 검증하므로, 이
        # 시나리오는 교체·재기동 복구만 본다.
        manifest_verifier=lambda m: m,
        fetch=lambda u, n: (json.dumps(manifest).encode()
                            if u.endswith("MANIFEST.json")
                            else source.encode()),
        restart=lambda: restarted.append(True))
    outcome = updater.check_once()
    env.restart_relay()  # exec 재시작 대체
    r.seq_after = env.beacon_seq()
    r.ok = outcome == "updated_to_" + new_version and restarted \
        and env.phone.hello() \
        and env.relay.store.data.get("public_url") == url
    r.recovery_virtual_s = 0
    r.detail = "check_once=%s, 재기동 후 hello=%s" % (outcome, env.phone.hello())


@scenario
def proxy_missing_or_rotated(env, r):
    """프록시 없음→후보 순서, 자격 교체→파일 갱신(600), 빈 환경은 보존."""
    proxy_file = Path(env.tmp.name) / "proxy.env"
    env.setup_pair()
    r.seq_before = env.beacon_seq()
    # 없음: 파일 후보 없이 etc→direct만
    cands = relay_mod._proxy_candidates(proxy_file=str(proxy_file),
                                        etc_path="/nonexistent")
    no_file_ok = cands == [{}]  # 직접 시도 후보 하나만
    # 교체: 새 자격 기록
    written = ts.write_proxy_file(
        env={"https_proxy": "http://user:pass@proxy.example:8080"},
        path=proxy_file)
    mode = os.stat(proxy_file).st_mode & 0o777
    cands = relay_mod._proxy_candidates(proxy_file=str(proxy_file),
                                        etc_path="/nonexistent")
    rotated_ok = written and mode == 0o600 and cands[0] and \
        "proxy.example" in json.dumps(cands[0])
    # 빈 환경: 기존 파일 삭제 안 함
    kept = ts.write_proxy_file(env={}, path=proxy_file) is False \
        and proxy_file.exists()
    r.seq_after = env.beacon_seq()
    r.ok = no_file_ok and rotated_ok and kept
    r.detail = "없음=%s 교체=%s(600) 빈환경보존=%s" % (
        no_file_ok, rotated_ok, kept)


@scenario
def beacon_publish_failure(env, r):
    """비콘 송출 실패 → 백오프 기록, 저장소 복구 후 다음 틱에 송출·갈아타기."""
    url = env.setup_pair()
    r.seq_before = env.beacon_seq()
    env.board.fail = True
    env.kill_tunnel(url)
    tick = env.supervisor_tick()
    failed_recorded = bool(tick.get("beacon_error")) and not tick["ok"]
    env.board.fail = False
    virtual, err = env.phone.poll_until_hello()
    r.recovery_virtual_s = virtual
    r.seq_after = env.beacon_seq()
    r.ok = failed_recorded and virtual is not None \
        and env.record_url() == env.phone.relay_url
    r.detail = "실패 기록=%s, 복구 후 주소=%s" % (
        failed_recorded, env.phone.relay_url)
    if err:
        r.detail += ", err=" + err


@scenario
def beacon_expiry_imminent(env, r):
    """비콘 만료 임박(6.9일) → 하루 재송출 규칙이 신선하게 갱신.
    7일 지난 비콘은 폰이 거부하는 것도 함께 확인."""
    url = env.setup_pair()
    r.seq_before = env.beacon_seq()
    pair = env.relay.store.data["pairs"][env.pair_id]
    pair["board_published_at"] = time.time() - 6.9 * 86400
    outcome = env.relay.publish_all_board(url)  # force 아님: 낡아서 재송출
    r.seq_after = env.beacon_seq()
    fresh_ok = outcome["published"] == 1 and r.seq_after > r.seq_before
    # 7일 지난 비콘을 칸에 심으면 폰 거부
    env.relay.publish_board_pointer(
        env.pair_id, url, seq=r.seq_after + 100,
        issued_at=int(time.time()) - 8 * 86400)
    ok, reason = env.phone.try_rendezvous()
    expired_rejected = not ok and reason == "rendezvous_stale_pointer"
    r.ok = fresh_ok and expired_rejected
    r.detail = "임박 재송출=%s, 만료 거부=%s" % (fresh_ok, expired_rejected)


@scenario
def seq_regression(env, r):
    """릴레이 상태 초기화로 seq가 리셋돼도 폰이 새 비콘을 받아야 한다.
    (구멍 후보: seq가 1부터 다시 시작하면 폰이 영원히 stale로 거부)"""
    url = env.setup_pair()
    # 폰이 이미 높은 seq를 본 상태
    env.relay.publish_all_board(url, force=True)
    env.phone.try_rendezvous()
    r.seq_before = env.phone.last_seq
    # 릴레이 데이터 초기화 시뮬레이션: 같은 페어링인데 seq만 0으로
    pair = env.relay.store.data["pairs"][env.pair_id]
    pair["rendezvous_seq"] = 0
    pair["board_published_at"] = 0
    pair["board_relay_url"] = None
    new_url = env.new_tunnel()
    env.kill_tunnel(url)
    env.relay.publish_all_board(new_url, force=True)
    r.seq_after = env.beacon_seq()
    virtual, err = env.phone.poll_until_hello()
    r.recovery_virtual_s = virtual
    r.ok = virtual is not None and env.phone.relay_url == new_url
    r.detail = "폰 last_seq=%s, 리셋 후 비콘 seq=%s, err=%s" % (
        r.seq_before, r.seq_after, err)
    if not r.ok:
        r.hole = "seq 리셋 시 폰이 stale_seq로 영원히 거부 — seq 하한 필요"


@scenario
def phone_backoff_address_change(env, r):
    """폰 백오프(30초 상한) 도중 주소 변경 → 비콘 읽고 갈아타기."""
    url = env.setup_pair()
    r.seq_before = env.beacon_seq()
    env.kill_tunnel(url)
    # 감독자 틱 없이 폰만 백오프 진행(실패 누적), 중간에 감독자 복구
    virtual, err = env.phone.poll_until_hello()
    r.recovery_virtual_s = virtual
    r.seq_after = env.beacon_seq()
    # 백오프 상한 30 + 감독자 틱 60 이내 복구 기대
    r.ok = virtual is not None and virtual <= SUPERVISOR_TICK + 30
    r.detail = "복구 가상 %s초 (감독자 틱 15+백오프 상한 30 이내)" % virtual


@scenario
def admin_token_autocreate(env, r):
    """관리자 토큰 없음 → 자동 생성(600), 재호출 동일, 루프백 무토큰 거부."""
    env.setup_pair()
    r.seq_before = env.beacon_seq()
    token_path = Path(env.tmp.name) / "fresh-admin-token"
    old = relay_mod.ADMIN_TOKEN_FILE
    old_env = os.environ.pop("RELAY_ADMIN_TOKEN", None)
    try:
        relay_mod.ADMIN_TOKEN_FILE = str(token_path)
        first = relay_mod.load_or_create_admin_token()
        second = relay_mod.load_or_create_admin_token()
    finally:
        relay_mod.ADMIN_TOKEN_FILE = old
        if old_env is not None:
            os.environ["RELAY_ADMIN_TOKEN"] = old_env
    mode = os.stat(token_path).st_mode & 0o777
    relay = relay_mod.Relay(str(Path(env.tmp.name) / "x.json"),
                            admin_token=first)
    loopback_no_token = relay.admin_ok(None, "127.0.0.1")
    with_token = relay.admin_ok(first, "203.0.113.9")
    r.seq_after = env.beacon_seq()
    r.ok = first == second and mode == 0o600 and not loopback_no_token \
        and with_token
    r.detail = "자동생성·600·동일=%s, 루프백무토큰거부=%s" % (
        first == second and mode == 0o600, not loopback_no_token)


@scenario
def state_file_corrupt(env, r):
    """상태 파일 깨짐: 감독자 status/record 깨짐은 ensure가 복구.
    릴레이 데이터 깨짐은 백업에서 페어링 복원이 돼야 한다(구멍 후보)."""
    url = env.setup_pair()
    r.seq_before = env.beacon_seq()
    paths = ts.state_paths(env.cfg)
    paths["status"].write_text("{깨진 json", encoding="utf-8")
    Path(env.cfg["state_file"]).write_text("not json", encoding="utf-8")
    tick = env.supervisor_tick()
    supervisor_recovered = tick["ok"] and env.record_url() == url
    # 릴레이 데이터 깨짐
    env.stop_relay()
    Path(env.data_path).write_text("{corrupt", encoding="utf-8")
    env.start_relay()
    pairing_survived = env.pair_id in env.relay.store.data["pairs"]
    hello_ok = env.phone.hello() if pairing_survived else False
    r.seq_after = env.beacon_seq()
    r.ok = supervisor_recovered and pairing_survived and hello_ok
    r.detail = "감독자 복구=%s, 릴레이 페어링 생존=%s, hello=%s" % (
        supervisor_recovered, pairing_survived, hello_ok)
    if not pairing_survived:
        r.hole = "relay_data.json 깨지면 페어링 소실 — 백업 복원 필요"


@scenario
def supervisor_thread_alive(env, r):
    """감독자 스레드 생존: 틱 루프가 돌며 죽은 터널을 반복 복구한다."""
    url = env.setup_pair()
    r.seq_before = env.beacon_seq()
    stop = threading.Event()
    ticks = []

    def loop():
        while not stop.is_set():
            ticks.append(env.supervisor_tick())
            stop.wait(0.05)

    thread = threading.Thread(target=loop, daemon=True,
                              name="tunnel-supervisor-sim")
    thread.start()
    env.kill_tunnel(url)
    deadline = time.time() + 5
    recovered = False
    while time.time() < deadline:
        if env.phone.hello():
            recovered = True
            break
        ok, _ = env.phone.try_rendezvous()
        time.sleep(0.05)
    alive = thread.is_alive()
    stop.set()
    thread.join(timeout=2)
    r.seq_after = env.beacon_seq()
    r.ok = alive and recovered and len(ticks) >= 2
    r.detail = "스레드 생존=%s, 틱 %d회, 복구=%s" % (
        alive, len(ticks), recovered)


SCENARIOS = [tunnel_kill, tunnel_rotation, relay_restart, autoupdate_exec,
             proxy_missing_or_rotated, beacon_publish_failure,
             beacon_expiry_imminent, seq_regression,
             phone_backoff_address_change, admin_token_autocreate,
             state_file_corrupt, supervisor_thread_alive]


def run_round():
    return [fn() for fn in SCENARIOS]


def print_table(results, round_no):
    print("== 재접속 연습 %d회전 ==" % round_no)
    print("%-28s %-4s %-10s %-8s %s" % ("시나리오", "판정", "복구(가상초)",
                                         "seq", "상세"))
    for r in results:
        print("%-28s %-4s %-10s %-8s %s" % (
            r.name, "OK" if r.ok else "실패",
            r.recovery_virtual_s if r.recovery_virtual_s is not None else "-",
            "%s→%s" % (r.seq_before, r.seq_after), r.detail))
        if r.hole:
            print("    구멍: %s" % r.hole)
    passed = sum(1 for r in results if r.ok)
    print("합계 %d/%d 통과" % (passed, len(results)))
    return passed


def main(argv=None):
    ap = argparse.ArgumentParser(description="냥손 자비스 재접속 연습 루프")
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-history", action="store_true")
    args = ap.parse_args(argv)
    all_ok = True
    for round_no in range(1, args.rounds + 1):
        results = run_round()
        if args.json:
            print(json.dumps([r.row() for r in results],
                             ensure_ascii=False, indent=2))
        else:
            print_table(results, round_no)
        all_ok = all_ok and all(r.ok for r in results)
        if not args.no_history:
            with open(HISTORY, "a", encoding="utf-8") as f:
                for r in results:
                    row = r.row()
                    row["round"] = round_no
                    row["at"] = int(time.time())
                    row["relay_version"] = relay_mod.VERSION
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
