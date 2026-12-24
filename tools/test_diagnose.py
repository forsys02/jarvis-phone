#!/usr/bin/env python3
"""diagnose.py 테스트: 격리 환경 수집·비밀 미출력·죽은 릴레이에서도 JSON."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bootstrap_relay as _boot
import diagnose as _diag
import keepalive as _keep

SECRET = "super-secret-value-12345"


def make_home(td):
    home = Path(td)
    relay_dir = home / "jarvis-phone-relay"
    relay_dir.mkdir(parents=True)
    (relay_dir / "relay.py").write_text("# relay\n")
    (relay_dir / "run-relay.sh").write_text("#!/bin/sh\n")
    (relay_dir / "relay_data.json").write_text("{}")
    secrets = relay_dir / "relay_data.json.secrets.json"
    secrets.write_text(json.dumps({"token": SECRET}))
    os.chmod(secrets, 0o600)
    (relay_dir / "relay-bootstrap.log").write_text(
        "started ok\nAuthorization: Bearer %s\n" % SECRET)
    config = home / ".config" / "nyangson"
    config.mkdir(parents=True)
    token = config / "admin-token"
    token.write_text(SECRET)
    os.chmod(token, 0o600)
    proxy = config / "proxy.env"
    proxy.write_text("https_proxy=http://user:%s@proxy.invalid:8080\n"
                     % SECRET)
    os.chmod(proxy, 0o600)
    (config / "relay-state.json").write_text(json.dumps({
        "public_url": "https://example.invalid/relay",
        "ok": False, "updated_at": 123,
        "trouble": {"reason": "wait_backoff", "failures": 2},
        "beacon": {"failures": 1, "verified": 3, "seq": 7},
    }))
    for name in ("bootstrap_relay.py", "keepalive.py",
                 "tunnel_supervisor.py", "diagnose.py"):
        (config / name).write_text("# %s\n" % name)
    cron = home / "workspace" / "cron.d"
    cron.mkdir(parents=True)
    (cron / "nyangson-keepalive__abc.md").write_text(
        "---\nid: nyangson-keepalive\nenabled: true\nevery: 1m\n---\n")
    return home


class DiagnoseTest(unittest.TestCase):
    def test_candidate_list_matches_bootstrap_and_keepalive(self):
        self.assertEqual(_diag.DEFAULT_RELAY_CANDIDATES,
                         _boot.DEFAULT_RELAY_CANDIDATES)
        self.assertEqual(_diag.DEFAULT_RELAY_CANDIDATES,
                         _keep.DEFAULT_RELAY_CANDIDATES)

    def test_dead_relay_still_json_and_no_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            home = make_home(td)
            manifest = {
                "relay_version": "0.10.40", "space_version": "0.10.48",
                "apk_version": "0.11.2", "protocol_version": "1.0",
                "relay_sha256": hashlib.sha256(b"# relay\n").hexdigest(),
            }
            mfile = home / "MANIFEST.json"
            mfile.write_text(json.dumps(manifest))
            report = _diag.diagnose(home=home, env={}, port=9,
                                    manifest_file=str(mfile))
            dumped = json.dumps(report, ensure_ascii=False)
            self.assertNotIn(SECRET, dumped)
            self.assertEqual(report["relay"]["relay_path_source"],
                             "default_candidate")
            self.assertFalse(report["relay"]["lite_health"]["ok"])
            self.assertTrue(
                report["relay"]["body"]["manifest_sha256_match"])
            self.assertEqual(report["config"]["admin_token_file"]["mode"],
                             "0o600")
            self.assertEqual(report["public"]["beacon"]["failures"], 1)
            self.assertEqual(len(report["keepalive_cron_copies"]), 1)
            self.assertIn("health 무응답", report["summary"])
            self.assertIn("***", dumped)  # 로그 마스킹 흔적

    def test_empty_home_no_network(self):
        with tempfile.TemporaryDirectory() as td:
            report = _diag.diagnose(home=td, env={}, port=9,
                                    no_network=True)
            self.assertIsNone(report["relay"]["path"])
            self.assertEqual(report["relay"]["relay_path_source"], "none")
            self.assertEqual(report["manifest"]["source"], "skipped")

    def test_cli_json_stdout_summary_stderr(self):
        with tempfile.TemporaryDirectory() as td:
            home = make_home(td)
            proc = subprocess.run(
                [sys.executable, str(HERE / "diagnose.py"),
                 "--home", str(home), "--port", "9", "--no-network"],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0)
            report = json.loads(proc.stdout)
            self.assertNotIn(SECRET, proc.stdout + proc.stderr)
            self.assertEqual(report["summary"], proc.stderr.strip())

    def test_mask_line(self):
        self.assertNotIn(SECRET, _diag.mask_line("token=%s" % SECRET))
        self.assertNotIn(SECRET, _diag.mask_line(
            "https://user:%s@host/x" % SECRET))


if __name__ == "__main__":
    unittest.main()
