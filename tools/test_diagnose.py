#!/usr/bin/env python3
"""diagnose.py 테스트: 격리 환경 수집·비밀 미출력·죽은 릴레이에서도 JSON."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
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
    (relay_dir / "relay.py").write_text(
        '# relay\nVERSION = "0.10.40"\nBLUEPRINT_VERSION = "0.10.47"\n')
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
        "ok": True, "updated_at": time.time(),
        "trouble": {"reason": "wait_backoff", "failures": 2},
        # 상태 파일 beacon은 감독자 송출 결과 구조다(광고 상태 아님).
        "beacon": {"published": 1, "skipped": 0, "failed": 0},
    }))
    for name in ("bootstrap_relay.py", "keepalive.py",
                 "tunnel_supervisor.py", "diagnose.py", "install.py"):
        (config / name).write_text("# %s\n" % name)
    shell = config / "control-shell"
    shell.mkdir()
    (shell / "control-shell-reference.tsx").write_text("// shell\n")
    (shell / "control-shell-backend-reference.ts").write_text(
        "// backend\n")
    # 실제 런타임 사본은 주기별 하위 폴더 아래에 놓인다.
    cron = home / "workspace" / "cron.d" / "minutely"
    cron.mkdir(parents=True)
    (cron / "nyangson-keepalive__abc.md").write_text(
        "---\nid: nyangson-keepalive\nenabled: true\nschedule:\n"
        "  kind: interval\n  every: 1m\n---\n")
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
            relay_bytes = (home / "jarvis-phone-relay"
                           / "relay.py").read_bytes()
            manifest = {
                "relay_version": "0.10.40", "space_version": "0.10.48",
                "apk_version": "0.11.2", "protocol_version": "1.0",
                "relay_sha256": hashlib.sha256(relay_bytes).hexdigest(),
            }
            mfile = home / "MANIFEST.json"
            mfile.write_text(json.dumps(manifest))
            report = _diag.diagnose(home=home, env={}, port=9,
                                    manifest_file=str(mfile),
                                    public_probe_fn=lambda url: {"ok": True})
            dumped = json.dumps(report, ensure_ascii=False)
            self.assertNotIn(SECRET, dumped)
            self.assertEqual(report["relay"]["relay_path_source"],
                             "default_candidate")
            self.assertFalse(report["relay"]["lite_health"]["ok"])
            self.assertTrue(
                report["relay"]["body"]["manifest_sha256_match"])
            self.assertEqual(report["config"]["admin_token_file"]["mode"],
                             "0o600")
            self.assertTrue(
                report["config"]["admin_token_file"]["matches_spec"])
            # 광고 상태는 관리자 health가 닿지 않으면 비고, 송출 결과는
            # 상태 파일에서 온다.
            self.assertEqual(report["public"]["beacon"]["failures"], 0)
            self.assertEqual(
                report["public"]["beacon"]["state_publish"]["published"], 1)
            self.assertIsNone(report["public"]["beacon"]["verified"])
            self.assertEqual(len(report["keepalive_cron_copies"]), 1)
            self.assertEqual(report["keepalive_cron_copies"][0]["every"],
                             "1m")
            self.assertEqual(report["relay"]["body"]["file_version"],
                             "0.10.40")
            self.assertIsNone(
                report["relay"]["body"]["hash_mismatch_reason"])
            self.assertTrue(report["config"]["bootstrap"]["resident"])
            self.assertEqual(report["warnings"], [])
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

    def test_same_version_blueprint_string_hash_mismatch(self):
        # 껍데기만 범프된 MANIFEST: 릴레이 버전 같고 해시만 다름.
        with tempfile.TemporaryDirectory() as td:
            home = make_home(td)
            manifest = {"relay_version": "0.10.40",
                        "space_version": "0.10.49",
                        "relay_sha256": "0" * 64}
            mfile = home / "MANIFEST.json"
            mfile.write_text(json.dumps(manifest))
            report = _diag.diagnose(home=home, env={}, port=9,
                                    manifest_file=str(mfile),
                                    public_probe_fn=lambda url: {"ok": True})
            body = report["relay"]["body"]
            self.assertFalse(body["manifest_sha256_match"])
            self.assertEqual(body["file_blueprint_version"], "0.10.47")
            self.assertEqual(
                body["hash_mismatch_reason"],
                "same_relay_version_blueprint_string_differs")
            self.assertEqual(report["warnings"], [])

    def test_admin_token_elsewhere_and_resident_missing(self):
        with tempfile.TemporaryDirectory() as td:
            home = make_home(td)
            config = home / ".config" / "nyangson"
            (config / "admin-token").unlink()
            alt = home / "jarvis-phone-relay" / "admin-token"
            alt.write_text(SECRET)
            os.chmod(alt, 0o600)
            (config / "bootstrap_relay.py").unlink()
            (config / "keepalive.py").unlink()
            report = _diag.diagnose(home=home, env={}, port=9,
                                    no_network=True)
            dumped = json.dumps(report, ensure_ascii=False)
            self.assertNotIn(SECRET, dumped)
            token = report["config"]["admin_token_file"]
            self.assertEqual(token["found_path"], str(alt))
            self.assertFalse(token["matches_spec"])
            self.assertFalse(report["config"]["bootstrap"]["resident"])
            self.assertIn("상주 없음",
                          report["config"]["bootstrap"]["note"])
            self.assertTrue(any("상주 없음" in w
                                for w in report["warnings"]))
            self.assertTrue(any("관리자 토큰" in w
                                for w in report["warnings"]))
            self.assertIn("경고", report["summary"])

    def test_goals_cron_copy_found(self):
        with tempfile.TemporaryDirectory() as td:
            home = make_home(td)
            goal_cron = (home / "workspace" / "goals" / "jarvis-phone"
                         / "crons" / "minutely")
            goal_cron.mkdir(parents=True)
            (goal_cron / "nyangson-keepalive__def.md").write_text(
                "---\nid: nyangson-keepalive\nenabled: true\n"
                "schedule:\n  every: 1m\n---\n")
            copies = _diag.cron_copies(home)
            self.assertEqual(len(copies), 2)

    def test_control_mirror_stale_warned(self):
        with tempfile.TemporaryDirectory() as td:
            home = make_home(td)
            mirror = (home / ".config" / "nyangson"
                      / "control-mirror.json")
            mirror.write_text(json.dumps(
                {"public_url": "https://old.invalid"}))
            old = time.time() - 3600
            os.utime(mirror, (old, old))
            report = _diag.diagnose(
                home=home, env={}, port=9, no_network=True)
            info = report["public"]["control_mirror"]
            self.assertTrue(info["present"])
            self.assertTrue(info["files"][0]["stale"])
            self.assertFalse(info["files"][0]["url_matches_state"])
            self.assertTrue(any("미러" in w
                                for w in report["warnings"]))

    def test_control_mirror_fresh_not_warned(self):
        with tempfile.TemporaryDirectory() as td:
            home = make_home(td)
            mirror = (home / ".config" / "nyangson"
                      / "control-mirror.json")
            mirror.write_text(json.dumps({"public_url": None}))
            report = _diag.diagnose(
                home=home, env={}, port=9, no_network=True)
            info = report["public"]["control_mirror"]
            self.assertTrue(info["present"])
            self.assertTrue(info["fresh"])
            self.assertFalse(any("미러" in w
                                 for w in report["warnings"]))

    def test_mask_line(self):
        self.assertNotIn(SECRET, _diag.mask_line("token=%s" % SECRET))
        self.assertNotIn(SECRET, _diag.mask_line(
            "https://user:%s@host/x" % SECRET))


if __name__ == "__main__":
    unittest.main()
