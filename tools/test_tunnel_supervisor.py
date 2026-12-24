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
        self.assertEqual(ts.decide({}, True, False, True, now), "restart_tunnel")
        self.assertEqual(
            ts.decide({"next_retry_at": 2000}, True, False, False, now),
            "wait_backoff")
        self.assertEqual(ts.backoff_seconds(1), 60)
        self.assertEqual(ts.backoff_seconds(99), 600)

    def test_health_uses_lite_and_no_proxy(self):
        # 전체 health+5초 타임아웃이면 터널 지연에 정상 터널을 죽은 것으로
        # 오판해 감독자가 터널을 계속 갈아탄다. lite+15초+프록시 금지 고정.
        seen = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"ok": True, "relay_version": "0.10.18",
                                   "public_url": "https://x.lhr.life",
                                   "board": {}}).encode()

        class Opener:
            def open(self, req, timeout=None):
                seen["url"] = req.full_url
                seen["timeout"] = timeout
                return Resp()

        orig = ts.urllib.request.build_opener
        ts.urllib.request.build_opener = lambda *a: (
            seen.update(handlers=a) or Opener())
        try:
            ok, detail = ts.health("https://x.lhr.life")
        finally:
            ts.urllib.request.build_opener = orig
        self.assertTrue(ok)
        self.assertTrue(seen["url"].endswith("/health?lite=1"))
        self.assertGreaterEqual(seen["timeout"], 15)
        self.assertEqual(detail["relay_version"], "0.10.18")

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
            result = ts.ensure(
                cfg, health_fn=health_fn,
                spawn_fn=lambda *a: spawned.append(a) or 1,
                publish_fn=lambda c, u: published.append(u) or {"published": 0},
                sleep_fn=lambda s: None, now_fn=lambda: 5000)
            self.assertTrue(result["ok"])
            self.assertEqual(result["action"], "none")
            self.assertEqual(spawned, [])
            self.assertEqual(published, ["https://old.lhr.life"])
            record = json.loads(Path(cfg["state_file"]).read_text(encoding="utf-8"))
            self.assertEqual(record["public_url"], "https://old.lhr.life")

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
                pid_path.write_text("4242", encoding="utf-8")
                return 4242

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
                pid_path.write_text("4242", encoding="utf-8")
                return 4242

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


if __name__ == "__main__":
    unittest.main()
