#!/usr/bin/env python3
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import fixed_relay as fr


class FakeResp:
    def __init__(self, text):
        self._b = io.BytesIO(text.encode())

    def read(self):
        return self._b.read()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FixedRelayTest(unittest.TestCase):
    def test_validate_rejects_http_fixed_and_non_loopback_local(self):
        with self.assertRaises(ValueError):
            fr.validate_config({"mode": "external", "fixed_url": "http://x.myrelay.duckdns.org"})
        with self.assertRaises(ValueError):
            fr.validate_config({"mode": "external", "fixed_url": "https://x.myrelay.duckdns.org",
                                "local_url": "http://192.168.0.2:8787"})

    def test_ssh_command_reverse_only_loopback(self):
        cfg = {"mode": "ssh-reverse", "fixed_url": "https://relay.myrelay.duckdns.org/phone-relay",
               "local_url": "http://127.0.0.1:8787",
               "ssh": {"host": "server.myrelay.duckdns.org", "user": "me", "remote_port": 18787}}
        cmd = fr.ssh_command(cfg)
        self.assertIn("127.0.0.1:18787:127.0.0.1:8787", cmd)
        self.assertIn("ExitOnForwardFailure=yes", cmd)
        self.assertEqual(cmd[-1], "me@server.myrelay.duckdns.org")

    def test_cloudflare_command_uses_token_file_not_token(self):
        cfg = {"mode": "cloudflare-named", "fixed_url": "https://relay.myrelay.duckdns.org",
               "cloudflare": {"token_file": "~/.config/nyangson/cf-token"}}
        cmd = fr.cloudflare_command(cfg)
        self.assertIn("--token-file", cmd)
        self.assertNotIn("--token", cmd)

    def test_duckdns_update_never_returns_token(self):
        with tempfile.TemporaryDirectory() as td:
            token_file = Path(td) / "token"
            token_file.write_text("secret-token-value", encoding="utf-8")
            cfg = {"mode": "duckdns", "fixed_url": "https://me.duckdns.org",
                   "duckdns": {"domain": "me", "token_file": str(token_file)}}
            seen = {}

            def opener(url):
                seen["url"] = url
                return FakeResp("OK\n1.2.3.4\n\nUPDATED\n")

            result = fr.duckdns_update(cfg, opener=opener)
            self.assertEqual(result, {"domain": "me.duckdns.org", "updated": True})
            self.assertNotIn("secret-token-value", json.dumps(result))

    def test_ensure_starts_connector_only_when_fixed_down(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = {"mode": "ssh-reverse", "fixed_url": "https://relay.myrelay.duckdns.org",
                   "local_url": "http://127.0.0.1:8787", "state_dir": td,
                   "ssh": {"host": "server.myrelay.duckdns.org", "remote_port": 18787}}
            calls = {"fixed": 0}
            spawned = []

            def health_fn(url):
                if "127.0.0.1" in url:
                    return True, {}
                calls["fixed"] += 1
                return calls["fixed"] > 1, {}

            def spawn_fn(cmd, log_path, pid_path):
                spawned.append(cmd)
                pid_path.write_text("424242", encoding="utf-8")
                return 424242

            result = fr.ensure(cfg, Path(td) / "cfg.json", wait_seconds=4,
                               health_fn=health_fn, spawn_fn=spawn_fn,
                               sleep_fn=lambda s: None)
            self.assertTrue(result["ok"])
            self.assertEqual(result["action"], "connector_started")
            self.assertEqual(len(spawned), 1)
            status = json.loads((Path(td) / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(status["fixed_url"], "https://relay.myrelay.duckdns.org")

    def test_ensure_reports_failure_not_success(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = {"mode": "external", "fixed_url": "https://relay.myrelay.duckdns.org",
                   "local_url": "http://127.0.0.1:8787", "state_dir": td}
            result = fr.ensure(cfg, Path(td) / "cfg.json", wait_seconds=2,
                               health_fn=lambda url: ("127.0.0.1" in url, {}),
                               sleep_fn=lambda s: None)
            self.assertFalse(result["ok"])
            self.assertIn("DDNS", result["hint"])


if __name__ == "__main__":
    unittest.main()


class PlaceholderGuardTest(unittest.TestCase):
    def test_example_fixed_url_rejected(self):
        with self.assertRaises(ValueError):
            fr.validate_config({"mode": "external",
                                "fixed_url": "https://relay.example.com"})
    def test_health_placeholder_no_connect(self):
        ok, detail = fr.health("https://relay.example.com")
        self.assertFalse(ok)
        self.assertEqual(detail["error"], "placeholder_url")
