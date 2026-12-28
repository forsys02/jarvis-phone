#!/usr/bin/env python3
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import tunnel_supervisor as ts


class SupervisorTest(unittest.TestCase):
    def cfg(self, td):
        return {"provider": "localhost-run",
                "local_url": "http://127.0.0.1:8787",
                "state_dir": str(Path(td) / "state"),
                "state_file": str(Path(td) / "relay-state.json")}

    def test_decide_matrix(self):
        now = 1000
        self.assertEqual(ts.decide({}, True, True, True, now), "ok")
        self.assertEqual(ts.decide({}, False, True, True, now), "local_down")
        self.assertEqual(ts.decide({}, True, False, False, now), "restart_tunnel")
        # 살아 있는 터널의 일시 health 실패 1회는 갈아타지 않는다
        # (주소 변경 = 권한 팝업 반복). 연속 실패가 쌓이면 재시작.
        self.assertEqual(ts.decide({"public_fail_streak": 1}, True, False, True, now),
                         "wait_public_retry")
        self.assertEqual(ts.decide({"public_fail_streak": 2}, True, False, True, now),
                         "restart_tunnel")
        self.assertEqual(
            ts.decide({"next_retry_at": 2000}, True, False, False, now),
            "wait_backoff")
        self.assertEqual(ts.backoff_seconds(1), 60)
        self.assertEqual(ts.backoff_seconds(99), 600)

    def test_tunnel_command_uses_identity_key_not_nokey(self):
        # 전용 키가 있으면 nokey가 아닌 키 접속 → 주소 고정.
        with tempfile.TemporaryDirectory() as td:
            cfg = self.cfg(td)
            key = ts.ensure_tunnel_identity(cfg)
            self.assertIsNotNone(key)
            self.assertTrue(key.exists())
            cmd = ts.tunnel_command(cfg)
            self.assertIn("localhost.run", cmd)
            self.assertNotIn("nokey@localhost.run", cmd)
            self.assertIn(str(key), cmd)
            # 키를 지우면 nokey 폴백
            key.unlink()
            self.assertIn("nokey@localhost.run", ts.tunnel_command(cfg))
            # 명시적 nokey 설정은 키가 있어도 익명
            ts.ensure_tunnel_identity(cfg)
            cfg2 = dict(cfg, tunnel_nokey=True)
            self.assertIn("nokey@localhost.run", ts.tunnel_command(cfg2))

    def test_local_check_never_fetches_public_url(self):
        # 로컬 체크 원칙(2026-12-26): 퀵터널 공개 주소에는 접속하지
        # 않는다(주소 회전마다 Muse 승인 카드). 공개 health가
        # 실패할 상황이어도 호출 자체가 0회이고, 로컬 증거(로컬
        # health+터널 프로세스+기록 주소)로 ok 판정·주소 유지.
        import os
        with tempfile.TemporaryDirectory() as td:
            cfg = self.cfg(td)
            paths = ts.state_paths(cfg)
            ts.write_json_atomic(paths["status"], {
                "public_url": "https://stable.lhr.life",
                "tunnel_pid": os.getpid()})
            spawned = []
            calls = {"public": 0}

            def health_fn(url):
                if "127.0.0.1" in url:
                    return True, {}
                calls["public"] += 1
                return calls["public"] > 1, {}

            kw = dict(spawn_fn=lambda *a: spawned.append(a) or 1,
                      publish_fn=lambda c, u: {"published": 0},
                      sleep_fn=lambda s: None)
            orig = ts.pid_is_tunnel
            ts.pid_is_tunnel = lambda pid: True
            try:
                r1 = ts.ensure(cfg, health_fn=health_fn, now_fn=lambda: 7000, **kw)
            finally:
                ts.pid_is_tunnel = orig
            self.assertTrue(r1["ok"], r1)
            self.assertEqual(r1["action"], "none")
            self.assertEqual(spawned, [])
            self.assertEqual(r1["public_url"], "https://stable.lhr.life")
            self.assertNotIn("trouble", r1)
            self.assertEqual(calls["public"], 0)
            ts.pid_is_tunnel = lambda pid: True
            try:
                r2 = ts.ensure(cfg, health_fn=health_fn, now_fn=lambda: 7015, **kw)
            finally:
                ts.pid_is_tunnel = orig
            self.assertTrue(r2["ok"], r2)
            self.assertEqual(r2["public_fail_streak"], 0)
            self.assertEqual(spawned, [])
            self.assertEqual(calls["public"], 0)

    def test_fixed_provider_never_spawns_tunnel(self):
        # 고정 주소 모드: 옛 퀵터널 기록이 있어도 고정 주소만 쓰고,
        # health가 죽어도 퀵터널을 띄우지 않는다(주소 불변).
        with tempfile.TemporaryDirectory() as td:
            cfg = dict(self.cfg(td), provider="fixed",
                       public_url="https://relay.example.org/phone-relay")
            # placeholder 도메인은 clean_url이 거른다 → 실도메인 형태 사용
            cfg["public_url"] = "https://relay.fixed-host.dev/phone-relay"
            paths = ts.state_paths(cfg)
            ts.write_json_atomic(paths["status"], {
                "public_url": "https://old123.lhr.life", "tunnel_pid": 999999})
            spawned, published = [], []
            state = {"public_ok": True}

            def health_fn(url):
                if "127.0.0.1" in url:
                    return True, {}
                return state["public_ok"] and "fixed-host" in url, {}

            kw = dict(spawn_fn=lambda *a: spawned.append(a) or 1,
                      publish_fn=lambda c, u: published.append(u) or {"published": 1},
                      sleep_fn=lambda s: None)
            r1 = ts.ensure(cfg, health_fn=health_fn, now_fn=lambda: 8000, **kw)
            self.assertTrue(r1["ok"], r1)
            self.assertEqual(r1["public_url"], cfg["public_url"])
            self.assertEqual(published, [cfg["public_url"]])
            state["public_ok"] = False
            r2 = ts.ensure(cfg, health_fn=health_fn, now_fn=lambda: 8015, **kw)
            self.assertEqual(r2["action"], "fixed_unhealthy")
            r3 = ts.ensure(cfg, health_fn=health_fn, now_fn=lambda: 8030, **kw)
            self.assertIn(r3["action"], ("fixed_unhealthy", "wait_backoff"))
            self.assertEqual(r3["public_url"], cfg["public_url"])
            self.assertEqual(spawned, [])
            with self.assertRaises(ValueError):
                ts.validate_config(dict(cfg, public_url=""))

    def _fake_health_opener(self, seen, fail_first=0):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                if getattr(self, "_done", False):
                    return b""
                self._done = True
                return json.dumps({"ok": True, "relay_version": "0.10.21",
                                   "public_url": "https://x.lhr.life",
                                   "board": {}}).encode()

        class Opener:
            def __init__(self, proxies):
                self.proxies = proxies

            def open(self, req, timeout=None):
                seen.setdefault("attempts", []).append(
                    {"url": req.full_url, "timeout": timeout,
                     "proxies": self.proxies,
                     "auth": req.get_header("Authorization")})
                if len(seen["attempts"]) <= fail_first:
                    raise OSError("connect failed")
                return Resp()

        orig = ts.urllib.request.build_opener

        def fake_build_opener(*handlers):
            proxies = {}
            for h in handlers:
                proxies = getattr(h, "proxies", proxies)
            return Opener(proxies)

        ts.urllib.request.build_opener = fake_build_opener
        self.addCleanup(setattr, ts.urllib.request, "build_opener", orig)
        return seen

    def test_health_uses_lite_public_via_proxy_file(self):
        # 공개 health는 토큰 없는 조회라 프록시 파일 경유 허용.
        # VM egress 프록시 필수 환경에서 직접 연결만 하면 항상 실패해
        # pending 누적·옛 주소 잔류(2026-12-24 척척이 실측).
        with tempfile.TemporaryDirectory() as td:
            proxy_file = Path(td) / "proxy.env"
            proxy_file.write_text(
                "https_proxy=http://proxy.test:3128\n", encoding="utf-8")
            seen = self._fake_health_opener({})
            ok, detail = ts.health(
                "https://x.lhr.life", proxy_file=str(proxy_file),
                etc_path=str(Path(td) / "none"), env={})
            self.assertTrue(ok)
            self.assertEqual(detail["via"], "proxy")
            attempt = seen["attempts"][0]
            self.assertTrue(attempt["url"].endswith("/health?lite=1"))
            self.assertGreaterEqual(attempt["timeout"], 14)
            self.assertEqual(attempt["proxies"],
                             {"https": "http://proxy.test:3128"})
            self.assertIsNone(attempt["auth"])

    def test_health_loopback_direct_only(self):
        # 루프백은 프록시 파일이 있어도 직접 연결만.
        with tempfile.TemporaryDirectory() as td:
            proxy_file = Path(td) / "proxy.env"
            proxy_file.write_text(
                "https_proxy=http://proxy.test:3128\n", encoding="utf-8")
            seen = self._fake_health_opener({})
            ok, detail = ts.health(
                "http://127.0.0.1:8787", proxy_file=str(proxy_file),
                etc_path=str(Path(td) / "none"), env={})
            self.assertTrue(ok)
            self.assertEqual(detail["via"], "direct")
            self.assertEqual(seen["attempts"][0]["proxies"], {})

    def test_health_public_direct_fallback_without_proxy(self):
        with tempfile.TemporaryDirectory() as td:
            seen = self._fake_health_opener({})
            ok, detail = ts.health(
                "https://x.lhr.life",
                proxy_file=str(Path(td) / "none"),
                etc_path=str(Path(td) / "none2"), env={})
            self.assertTrue(ok)
            self.assertEqual(detail["via"], "direct")
            self.assertEqual([a["proxies"] for a in seen["attempts"]], [{}])

    def test_health_public_proxy_fail_falls_back_direct(self):
        with tempfile.TemporaryDirectory() as td:
            proxy_file = Path(td) / "proxy.env"
            proxy_file.write_text(
                "https_proxy=http://proxy.test:3128\n", encoding="utf-8")
            seen = self._fake_health_opener({}, fail_first=1)
            ok, detail = ts.health(
                "https://x.lhr.life", proxy_file=str(proxy_file),
                etc_path=str(Path(td) / "none"), env={})
            self.assertTrue(ok)
            self.assertEqual(detail["via"], "direct")
            self.assertEqual([a["proxies"] for a in seen["attempts"]],
                             [{"https": "http://proxy.test:3128"}, {}])

    def test_publish_beacon_token_never_via_proxy(self):
        # 관리자 토큰 실리는 루프백 호출은 프록시 금지 고정.
        import os
        seen = self._fake_health_opener({})
        cfg = {"local_url": "http://127.0.0.1:8787",
               "admin_token_env": "NYANGSON_TEST_ADMIN_TOKEN"}
        old = os.environ.get("NYANGSON_TEST_ADMIN_TOKEN")
        os.environ["NYANGSON_TEST_ADMIN_TOKEN"] = "test-token"
        try:
            ts.publish_beacon(cfg, "https://x.lhr.life")
        finally:
            if old is None:
                os.environ.pop("NYANGSON_TEST_ADMIN_TOKEN", None)
            else:
                os.environ["NYANGSON_TEST_ADMIN_TOKEN"] = old
        attempt = seen["attempts"][0]
        self.assertEqual(attempt["proxies"], {})
        self.assertEqual(attempt["auth"], "Bearer test-token")

    def test_health_public_never_sends_admin_token(self):
        # 관리자 토큰을 터널 너머 공개 주소로 보내지 않는다.
        with tempfile.TemporaryDirectory() as td:
            seen = self._fake_health_opener({})
            ok, detail = ts.health(
                "https://x.lhr.life", proxy_file=str(Path(td) / "none"),
                etc_path=str(Path(td) / "none2"), env={},
                admin_token="secret-admin-token")
            self.assertTrue(ok)
            self.assertIsNone(seen["attempts"][0]["auth"])

    def test_health_loopback_sends_admin_token_file(self):
        # 상세 health는 로컬 주소+관리자 토큰 파일로만 조회한다.
        with tempfile.TemporaryDirectory() as td:
            token_file = Path(td) / "admin-token"
            token_file.write_text("local-admin-token\n", encoding="utf-8")
            seen = self._fake_health_opener({})
            ok, detail = ts.health(
                "http://127.0.0.1:8787",
                proxy_file=str(Path(td) / "none"),
                etc_path=str(Path(td) / "none2"), env={},
                admin_token_file=str(token_file))
            self.assertTrue(ok)
            self.assertEqual(seen["attempts"][0]["auth"],
                             "Bearer local-admin-token")
            self.assertEqual(detail["public_url"], "https://x.lhr.life")

    def test_ensure_removes_legacy_tunnel_url_files(self):
        # 상태 파일(relay-state.json)이 단일 원본, tunnel-url.txt 제거.
        with tempfile.TemporaryDirectory() as td:
            cfg = self.cfg(td)
            paths = ts.state_paths(cfg)
            legacy_state = paths["dir"] / "tunnel-url.txt"
            legacy_record = Path(td) / "tunnel-url.txt"
            legacy_state.write_text("https://old.lhr.life", encoding="utf-8")
            legacy_record.write_text("https://old.lhr.life", encoding="utf-8")
            import os
            ts.write_json_atomic(paths["status"], {
                "public_url": "https://old.lhr.life",
                "tunnel_pid": os.getpid()})
            orig = ts.pid_is_tunnel
            ts.pid_is_tunnel = lambda pid: True
            try:
                result = ts.ensure(
                    cfg, health_fn=lambda url: (True, {}),
                    spawn_fn=lambda *a: 1,
                    publish_fn=lambda c, u: {"published": 0},
                    sleep_fn=lambda s: None, now_fn=lambda: 5000)
            finally:
                ts.pid_is_tunnel = orig
            self.assertTrue(result["ok"])
            self.assertFalse(legacy_state.exists())
            self.assertFalse(legacy_record.exists())

    def test_parse_tunnel_url(self):
        cfg = {"provider": "localhost-run"}
        text = "connecting...\nhttps://abc123.lhr.life tunneled\n"
        self.assertEqual(ts.parse_tunnel_url(text, cfg), "https://abc123.lhr.life")
        self.assertIsNone(ts.parse_tunnel_url("no url", cfg))

    def test_healthy_no_restart_and_record_written(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self.cfg(td)
            paths = ts.state_paths(cfg)
            ts.write_json_atomic(paths["status"], {
                "public_url": "https://old.lhr.life", "tunnel_pid": 999999})
            spawned, published = [], []

            def health_fn(url):
                return True, {}

            # pid 999999는 죽어 있을 수 있어 살아 있는 자기 pid로 교체
            import os
            ts.write_json_atomic(paths["status"], {
                "public_url": "https://old.lhr.life", "tunnel_pid": os.getpid()})
            orig = ts.pid_is_tunnel
            ts.pid_is_tunnel = lambda pid: True
            try:
                result = ts.ensure(
                    cfg, health_fn=health_fn,
                    spawn_fn=lambda *a: spawned.append(a) or 1,
                    publish_fn=lambda c, u: published.append(u) or {"published": 0},
                    sleep_fn=lambda s: None, now_fn=lambda: 5000)
            finally:
                ts.pid_is_tunnel = orig
            self.assertTrue(result["ok"])
            self.assertEqual(result["action"], "none")
            self.assertEqual(spawned, [])
            self.assertEqual(published, ["https://old.lhr.life"])
            record = json.loads(Path(cfg["state_file"]).read_text(encoding="utf-8"))
            self.assertEqual(record["public_url"], "https://old.lhr.life")

    def test_already_fresh_beacon_skip_is_not_trouble(self):
        # 옛 릴레이의 already_fresh_use_force(error+failed 0)는
        # 정상 스킵이라 beacon_publish_failed 경고를 띄우면 안 된다.
        with tempfile.TemporaryDirectory() as td:
            cfg = self.cfg(td)
            paths = ts.state_paths(cfg)
            import os
            ts.write_json_atomic(paths["status"], {
                "public_url": "https://old.lhr.life",
                "tunnel_pid": os.getpid(), "failures": 48})
            orig = ts.pid_is_tunnel
            ts.pid_is_tunnel = lambda pid: True
            try:
                result = ts.ensure(
                    cfg, health_fn=lambda url: (True, {}),
                    spawn_fn=lambda *a: 1,
                    publish_fn=lambda c, u: {
                        "ok": False, "published": 0, "skipped": 13,
                        "failed": 0, "error": "already_fresh_use_force"},
                    sleep_fn=lambda s: None, now_fn=lambda: 5000)
            finally:
                ts.pid_is_tunnel = orig
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["failures"], 0)
            self.assertNotIn("trouble", result)
            record = json.loads(
                Path(cfg["state_file"]).read_text(encoding="utf-8"))
            self.assertTrue(record["ok"])
            self.assertIsNone(record["trouble"])

    def test_dead_tunnel_restarts_publishes_and_updates_record(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self.cfg(td)
            paths = ts.state_paths(cfg)
            ts.write_json_atomic(paths["status"], {
                "public_url": "https://dead.lhr.life", "tunnel_pid": 999999})
            published = []

            def health_fn(url):
                if "127.0.0.1" in url:
                    return True, {}
                return "new123" in url, {}

            def spawn_fn(cmd, log_path, pid_path):
                log_path.write_text("https://new123.lhr.life\n", encoding="utf-8")
                import os
                pid_path.write_text(str(os.getpid()), encoding="utf-8")
                return os.getpid()

            result = ts.ensure(
                cfg, health_fn=health_fn, spawn_fn=spawn_fn,
                publish_fn=lambda c, u: published.append(u) or {"published": 1},
                sleep_fn=lambda s: None, now_fn=lambda: 6000)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["action"], "tunnel_restarted")
            self.assertEqual(result["public_url"], "https://new123.lhr.life")
            self.assertEqual(published, ["https://new123.lhr.life"])
            record = json.loads(Path(cfg["state_file"]).read_text(encoding="utf-8"))
            self.assertEqual(record["public_url"], "https://new123.lhr.life")
            self.assertEqual(record["beacon"], {"published": 1})

    def test_publish_failure_sets_backoff(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self.cfg(td)
            paths = ts.state_paths(cfg)
            ts.write_json_atomic(paths["status"], {
                "public_url": "https://dead.lhr.life", "tunnel_pid": 999999})

            def health_fn(url):
                if "127.0.0.1" in url:
                    return True, {}
                return "new123" in url, {}

            def spawn_fn(cmd, log_path, pid_path):
                log_path.write_text("https://new123.lhr.life\n", encoding="utf-8")
                import os
                pid_path.write_text(str(os.getpid()), encoding="utf-8")
                return os.getpid()

            def publish_fn(c, u):
                raise RuntimeError("board down")

            result = ts.ensure(
                cfg, health_fn=health_fn, spawn_fn=spawn_fn,
                publish_fn=publish_fn, sleep_fn=lambda s: None,
                now_fn=lambda: 7000)
            self.assertFalse(result["ok"])
            self.assertEqual(result["failures"], 1)
            self.assertEqual(result["next_retry_at"], 7060)
            self.assertNotIn("board down", json.dumps(result))

    def _virtual(self, td, health_impl, spawn_impl=None, state=None,
                 budget=50, force=False):
        cfg = self.cfg(td)
        paths = ts.state_paths(cfg)
        ts.write_json_atomic(paths["status"], state or {
            "public_url": "https://dead.lhr.life", "tunnel_pid": 999999})
        clock = {"now": 10000.0}
        published = []

        def health_fn(url, timeout=None):
            return health_impl(url, timeout, clock)

        def spawn_fn(cmd, log_path, pid_path):
            if spawn_impl:
                return spawn_impl(cmd, log_path, pid_path, clock)
            log_path.write_text("https://new123.lhr.life\n", encoding="utf-8")
            import os
            pid_path.write_text(str(os.getpid()), encoding="utf-8")
            return os.getpid()

        result = ts.ensure(
            cfg, wait_seconds=budget, health_fn=health_fn, spawn_fn=spawn_fn,
            publish_fn=lambda c, u, timeout=None: published.append(u) or {"published": 1},
            sleep_fn=lambda s: clock.update(now=clock["now"] + s),
            now_fn=lambda: clock["now"], force=force)
        return cfg, paths, clock, published, result

    def test_slow_health_still_within_budget_and_publishes(self):
        # 새 주소 health가 매번 10초 걸려도 예산 안에서 검증·송출까지.
        with tempfile.TemporaryDirectory() as td:
            calls = {"new": 0}

            def impl(url, timeout, clock):
                if "127.0.0.1" in url:
                    return True, {}
                if "new123" in url:
                    calls["new"] += 1
                    clock["now"] += min(10, timeout or 10)
                    return calls["new"] >= 2, {}
                clock["now"] += min(15, timeout or 15)
                return False, {"error": "slow_dead"}

            cfg, paths, clock, published, result = self._virtual(td, impl)
            self.assertTrue(result["ok"], result)
            self.assertLessEqual(clock["now"] - 10000, 50)
            self.assertEqual(published, ["https://new123.lhr.life"])
            record = json.loads(Path(cfg["state_file"]).read_text(encoding="utf-8"))
            self.assertEqual(record["public_url"], "https://new123.lhr.life")
            self.assertTrue(record["ok"])

    def test_public_health_never_called_new_tunnel_verified_by_log(self):
        # 로컬 체크 원칙: 공개 health가 응답 없이 타임아웃만 먹는
        # 상황이어도 호출 자체가 없어 새 터널 검증이 로그 주소+
        # 프로세스 생존으로 즉시 끝나고 예산을 먹지 않는다.
        with tempfile.TemporaryDirectory() as td:
            calls = {"public": 0}

            def impl(url, timeout, clock):
                if "127.0.0.1" in url:
                    return True, {}
                calls["public"] += 1
                clock["now"] += timeout or 15
                return False, {"error": "TimeoutError"}

            cfg, paths, clock, published, result = self._virtual(td, impl)
            self.assertTrue(result["ok"], result)
            self.assertEqual(calls["public"], 0)
            self.assertLessEqual(clock["now"] - 10000, 5)
            self.assertEqual(published, ["https://new123.lhr.life"])
            record = json.loads(Path(cfg["state_file"]).read_text(encoding="utf-8"))
            self.assertEqual(record["public_url"], "https://new123.lhr.life")
            self.assertTrue(record["ok"])

    def test_candidate_reused_not_respawned_despite_backoff(self):
        # pending 후보가 살아 있으면 백오프 중이어도 재확인만 하고
        # 새 터널을 또 띄우지 않는다(주소 회전 churn 방지).
        import os, subprocess
        proc = subprocess.Popen(
            ["python3", "-c", "import time; time.sleep(30)  # ssh localhost.run"])
        self.addCleanup(proc.kill)
        with tempfile.TemporaryDirectory() as td:
            spawned = []

            def impl(url, timeout, clock):
                if "127.0.0.1" in url:
                    return True, {}
                return "cand" in url, {}

            state = {"public_url": "https://cand.lhr.life",
                     "candidate_url": "https://cand.lhr.life",
                     "candidate_since": 9900, "tunnel_pid": proc.pid,
                     "failures": 3, "next_retry_at": 99999}
            # 공개 health 첫 확인에서 이미 ok면 action=ok 경로라 후보
            # 재사용 경로를 타려면 첫 확인만 실패해야 한다.
            seen = {"n": 0}

            def impl2(url, timeout, clock):
                if "127.0.0.1" in url:
                    return True, {}
                seen["n"] += 1
                return seen["n"] >= 2, {}

            cfg, paths, clock, published, result = self._virtual(
                td, impl2,
                spawn_impl=lambda *a: spawned.append(a) or 1,
                state=state)
            self.assertTrue(result["ok"], result)
            # 로컬 증거로 즉시 ok라 후보 재사용 경로까지 안 간다.
            self.assertEqual(spawned, [])
            self.assertEqual(published, ["https://cand.lhr.life"])
            status = json.loads(paths["status"].read_text(encoding="utf-8"))
            self.assertIsNone(status["candidate_url"])

    def test_wait_backoff_does_not_extend_next_retry(self):
        # 2026-12-26 척척이 장애 회귀: wait_backoff 틱마다
        # next_retry_at을 now+backoff로 다시 쓰면 15초 틱에서
        # 영원히 백오프에 갇혀 restart_tunnel에 도달하지 못한다.
        with tempfile.TemporaryDirectory() as td:
            cfg = self.cfg(td)
            paths = ts.state_paths(cfg)
            ts.write_json_atomic(paths["status"], {
                "public_url": "https://dead.lhr.life", "tunnel_pid": 999999,
                "failures": 1, "next_retry_at": 10060,
                "trouble_since": 10000})
            spawned = []

            def health_fn(url):
                if "127.0.0.1" in url:
                    return True, {}
                return "new123" in url, {}

            def spawn_fn(cmd, log_path, pid_path):
                spawned.append(cmd)
                log_path.write_text("https://new123.lhr.life\n",
                                    encoding="utf-8")
                import os
                pid_path.write_text(str(os.getpid()), encoding="utf-8")
                return os.getpid()

            for now in (10000, 10015, 10030, 10045):
                result = ts.ensure(
                    cfg, health_fn=health_fn, spawn_fn=spawn_fn,
                    publish_fn=lambda c, u: {"published": 1},
                    sleep_fn=lambda s: None, now_fn=lambda n=now: n)
                self.assertEqual(result["action"], "wait_backoff", result)
                self.assertEqual(result["next_retry_at"], 10060, result)
                status = json.loads(
                    paths["status"].read_text(encoding="utf-8"))
                self.assertEqual(status["next_retry_at"], 10060)
                self.assertEqual(status["trouble"]["next_retry_at"], 10060)
            self.assertEqual(spawned, [])
            # 백오프 만료 틱에서는 restart로 넘어간다.
            result = ts.ensure(
                cfg, health_fn=health_fn, spawn_fn=spawn_fn,
                publish_fn=lambda c, u: {"published": 1},
                sleep_fn=lambda s: None, now_fn=lambda: 10060)
            self.assertEqual(result["action"], "tunnel_restarted", result)
            self.assertTrue(result["ok"], result)
            self.assertEqual(len(spawned), 1)

    def test_address_rotation_adopted_from_log_without_fetch(self):
        # 제공자 회전: 로그에 새 주소가 찍히면 다음 틱에 fetch 없이
        # 채택·송출한다(공개 접속 0회 = 승인 카드 0회). 새 터널도
        # 띄우지 않는다.
        with tempfile.TemporaryDirectory() as td:
            calls = {"public": 0}

            def impl(url, timeout, clock):
                if "127.0.0.1" in url:
                    return True, {}
                calls["public"] += 1
                return False, {}

            def spawn_impl(cmd, log_path, pid_path, clock):
                log_path.write_text("https://first.lhr.life\n", encoding="utf-8")
                import os
                pid_path.write_text(str(os.getpid()), encoding="utf-8")
                return os.getpid()

            cfg = self.cfg(td)
            paths = ts.state_paths(cfg)
            ts.write_json_atomic(paths["status"], {
                "public_url": "https://dead.lhr.life", "tunnel_pid": 999999})
            clock = {"now": 10000.0}
            published, spawned = [], []

            def spawn_fn(c, l, p):
                spawned.append(c)
                return spawn_impl(c, l, p, clock)

            kw = dict(
                wait_seconds=50,
                health_fn=lambda url, timeout=None: impl(url, timeout, clock),
                spawn_fn=spawn_fn,
                publish_fn=lambda c, u, timeout=None: published.append(u) or {"published": 1},
                sleep_fn=lambda s: clock.update(now=clock["now"] + s),
                now_fn=lambda: clock["now"])
            result = ts.ensure(cfg, **kw)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["public_url"], "https://first.lhr.life")
            # 제공자가 같은 터널에서 주소를 회전시킴(로그에만 남음)
            with open(paths["tunnel_log"], "a", encoding="utf-8") as f:
                f.write("https://second.lhr.life\n")
            clock["now"] += 15
            orig = ts.pid_is_tunnel
            ts.pid_is_tunnel = lambda pid: True
            try:
                result = ts.ensure(cfg, **kw)
            finally:
                ts.pid_is_tunnel = orig
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["public_url"], "https://second.lhr.life")
            self.assertEqual(result.get("adopted_log_url"),
                             "https://second.lhr.life")
            self.assertEqual(published, ["https://first.lhr.life",
                                         "https://second.lhr.life"])
            self.assertEqual(len(spawned), 1)  # 회전으로 새 터널 안 띄움
            self.assertEqual(calls["public"], 0)

    def test_concurrent_ensure_skipped_by_lock(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = self.cfg(td)
            paths = ts.state_paths(cfg)
            import fcntl
            fd = ts.os.open(paths["dir"] / "supervisor.lock",
                            ts.os.O_WRONLY | ts.os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                result = ts.ensure(cfg, health_fn=lambda url: (True, {}),
                                   sleep_fn=lambda s: None,
                                   now_fn=lambda: 10000)
            finally:
                ts.os.close(fd)
            self.assertEqual(result["action"], "skipped_locked")

    def test_drip_response_read_deadline(self):
        # 조금씩 흘리는 응답도 총 마감 안에 끊긴다.
        import time as _time

        class Resp:
            def read(self, n=-1):
                _time.sleep(0.05)
                return b"x"

        start = _time.monotonic()
        with self.assertRaises((TimeoutError, ValueError)):
            ts._read_json_deadline(Resp(), 0.2)
        self.assertLess(_time.monotonic() - start, 1.0)

    def test_install_cron_idempotent(self):
        calls = []

        def run_fn(cmd, **kw):
            calls.append((cmd, kw.get("input")))
            class P:
                returncode = 0
                stdout = "0 3 * * * backup\n" + ts.cron_line("/old.py", "/old.json") + "\n"
                stderr = ""
            return P()

        line = ts.install_cron("/x/tunnel_supervisor.py", "/x/supervisor.json",
                               run_fn=run_fn)
        written = calls[-1][1]
        self.assertIn("backup", written)
        self.assertEqual(written.count(ts.CRON_MARKER), 1)
        self.assertIn(line, written)


class PlaceholderUrlTest(unittest.TestCase):
    def test_health_placeholder_no_connect(self):
        ok, detail = ts.health("https://relay.example.com")
        self.assertFalse(ok)
        self.assertEqual(detail["error"], "placeholder_url")
        self.assertIsNone(ts.clean_url("https://relay.example.com"))


if __name__ == "__main__":
    unittest.main()
