#!/usr/bin/env python3
"""install.py 테스트: 빈 홈 소스 복제 설치·멱등·데이터 보존·서명 거부."""
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import install as _inst

SECRET = "test-secret-do-not-print-0123456789"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_manifest():
    """실제 배포 파일(docs/) 해시로 만든 payload (서명은 main이 검증)."""
    versions = json.loads((ROOT / "versions.json").read_text("utf-8"))
    manifest = {
        "apk_version": versions["apk"]["version"],
        "relay_version": versions["relay"]["version"],
        "space_version": versions["space"]["version"],
        "protocol_version": versions["protocol"]["version"],
    }
    sources = {
        "relay": ROOT / "relay" / "relay.py",
        "bootstrap": HERE / "bootstrap_relay.py",
        "keepalive": HERE / "keepalive.py",
        "supervisor": HERE / "tunnel_supervisor.py",
        "diagnose": HERE / "diagnose.py",
        "install": HERE / "install.py",
        "control_shell": ROOT / "docs" / "control-shell-reference.tsx",
        "control_backend": ROOT / "docs"
        / "control-shell-backend-reference.ts",
    }
    for name, path in sources.items():
        manifest[name + "_url"] = path.name
        manifest[name + "_sha256"] = hashlib.sha256(
            path.read_bytes()).hexdigest()
    return manifest, sources


def fetch_from(sources):
    by_name = {p.name: p for p in sources.values()}

    def fetch(url):
        return by_name[Path(url).name].read_bytes()
    return fetch


class InstallTest(unittest.TestCase):
    def test_empty_home_clone_start_idempotent_preserve(self):
        manifest, sources = make_manifest()
        port = free_port()
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            # 기존 설치 흔적: 페어링 데이터·토큰·옛 릴레이 코드
            relay_dir = home / "jarvis-phone-relay"
            relay_dir.mkdir(parents=True)
            data = json.dumps({"pairs": {}, "tasks": {},
                               "checkpoints": {}, "marker": "keep-me"})
            (relay_dir / "relay_data.json").write_text(data)
            (relay_dir / "relay.py").write_text("# old relay\n")
            config = home / ".config" / "nyangson"
            config.mkdir(parents=True)
            (config / "admin-token").write_text(SECRET + "\n")
            env = {"HOME": str(home), "PATH": os.environ["PATH"],
                   "RELAY_BOARD": "0", "RELAY_AUTOUPDATE": "0",
                   "https_proxy": "http://user:%s@proxy.invalid:8080"
                   % SECRET}
            pid = None
            try:
                result = _inst.install(
                    home, manifest, env=env, port=port, skip_tunnel=True,
                    fetch_fn=fetch_from(sources))
                self.assertTrue(result["ok"], result)
                pid = result["relay"]["pid"]
                self.assertEqual(result["relay"]["health_version_after"],
                                 manifest["relay_version"])
                self.assertEqual(result["files"][
                    "jarvis-phone-relay/relay.py"]["action"], "replaced")
                self.assertIn("backup", result["files"][
                    "jarvis-phone-relay/relay.py"])
                # 규격 트리·권한
                for rel in ("jarvis-phone-relay/relay.py",
                            "jarvis-phone-relay/run-relay.sh",
                            ".config/nyangson/bootstrap_relay.py",
                            ".config/nyangson/keepalive.py",
                            ".config/nyangson/tunnel_supervisor.py",
                            ".config/nyangson/diagnose.py",
                            ".config/nyangson/install.py",
                            ".config/nyangson/control-shell/"
                            "control-shell-reference.tsx",
                            ".config/nyangson/control-shell/"
                            "control-shell-backend-reference.ts",
                            ".config/nyangson/admin-token",
                            ".config/nyangson/proxy.env",
                            ".config/nyangson/relay-state.json",
                            ".config/nyangson/supervisor.json"):
                    self.assertTrue((home / rel).exists(), rel)
                self.assertEqual(
                    (relay_dir / "run-relay.sh").read_text(),
                    _inst.RUN_RELAY_SH)
                for rel in (".config/nyangson/admin-token",
                            ".config/nyangson/proxy.env"):
                    mode = (home / rel).stat().st_mode & 0o777
                    self.assertEqual(mode, 0o600, rel)
                # 데이터·토큰 보존, 비밀 미출력
                self.assertEqual(json.loads(
                    (relay_dir / "relay_data.json").read_text())["marker"],
                    "keep-me")
                self.assertEqual(
                    (config / "admin-token").read_text(), SECRET + "\n")
                self.assertNotIn(SECRET, json.dumps(result))
                self.assertEqual(result["keepalive_cron"]["id"],
                                 "nyangson-keepalive")
                # 재실행 멱등: 파일 unchanged, 릴레이 중복 기동 없음
                again = _inst.install(
                    home, manifest, env=env, port=port, skip_tunnel=True,
                    fetch_fn=fetch_from(sources))
                self.assertTrue(again["ok"], again)
                self.assertTrue(all(
                    v["action"] == "unchanged"
                    for v in again["files"].values()), again["files"])
                self.assertEqual(again["relay"]["action"],
                                 "already_running")
                self.assertEqual(again["relay"]["pid"], pid)
                self.assertEqual(again["admin_token_file"], "kept")
                # 같은 버전이어도 파일이 교체되면 재시작(옛 코드·토큰 방지)
                with open(relay_dir / "relay.py", "a") as f:
                    f.write("\n# local drift\n")
                third = _inst.install(
                    home, manifest, env=env, port=port, skip_tunnel=True,
                    fetch_fn=fetch_from(sources))
                self.assertTrue(third["ok"], third)
                self.assertEqual(third["relay"]["action"], "restarted")
                self.assertIn("relay_file_replaced",
                              third["relay"]["restart_reason"])
                self.assertNotEqual(third["relay"]["pid"], pid)
                pid = third["relay"]["pid"]
            finally:
                if pid:
                    _inst.stop_pid(pid)

    def test_hash_mismatch_places_nothing(self):
        manifest, sources = make_manifest()
        manifest["keepalive_sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as td:
            result = _inst.install(
                td, manifest, env={}, start=False,
                fetch_fn=fetch_from(sources))
            self.assertFalse(result["ok"])
            self.assertEqual(result["error_code"], "hash_mismatch")
            self.assertFalse((Path(td) / "jarvis-phone-relay").exists())

    def test_unsigned_manifest_refused_by_cli(self):
        manifest, _ = make_manifest()
        with tempfile.TemporaryDirectory() as td:
            mfile = Path(td) / "MANIFEST.json"
            mfile.write_text(json.dumps(manifest))
            home = Path(td) / "home"
            proc = subprocess.run(
                [sys.executable, str(HERE / "install.py"),
                 "--manifest-file", str(mfile), "--home", str(home),
                 "--no-start"],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("manifest_signature_invalid", proc.stdout)
            self.assertFalse((home / "jarvis-phone-relay").exists())


if __name__ == "__main__":
    unittest.main()
