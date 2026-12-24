#!/usr/bin/env python3
"""bootstrap 죽은 릴레이 복구: 기본 후보 탐색·기동·포트 가드·실측 시뮬레이션.

2026-12-25 00:15 KST 척척이 실측 재현: 릴레이 프로세스 없음 + 파일
최신이어도 옛 bootstrap은 못 찾거나 restart_needed(exit 2)로 끝나
keepalive 한 줄이 복구하지 못했다. 이 테스트는 그 상태를 만들어
bootstrap 한 번으로 health ok·버전 일치까지 가는지를 값으로 본다.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bootstrap_relay as boot

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class DefaultCandidateTest(unittest.TestCase):
    def test_finds_candidate_with_data(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            plain = home / ".config/nyangson/relay.py"
            plain.parent.mkdir(parents=True)
            plain.write_text("# plain\n")
            real = home / "workspace/nyangson/relay.py"
            real.parent.mkdir(parents=True)
            real.write_text("# real\n")
            (real.parent / "relay_data.json").write_text("{}")
            self.assertEqual(boot.find_default_relay({}, home), real)

    def test_env_path_wins(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            custom = home / "elsewhere/relay.py"
            custom.parent.mkdir(parents=True)
            custom.write_text("# custom\n")
            (custom.parent / "run-relay.sh").write_text("#!/bin/sh\n")
            found = boot.find_default_relay(
                {"NYANGSON_RELAY_PATH": str(custom)}, home)
            self.assertEqual(found, custom)

    def test_none_when_missing(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(boot.find_default_relay({}, Path(td)))

    def test_prepare_env_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            relay = Path(td) / "relay.py"
            env = boot.prepare_relay_env(
                {"path": str(relay), "env": {"RELAY_PORT": "9999"}})
            self.assertEqual(env["RELAY_PORT"], "9999")  # 기존 값 보존
            self.assertEqual(env["RELAY_DATA"],
                             str(Path(td) / "relay_data.json"))
            self.assertTrue(env["RELAY_PROXY_FILE"].endswith(
                ".config/nyangson/proxy.env"))


class DeadRelayReviveSimulationTest(unittest.TestCase):
    """keepalive 한 줄 실측: 죽은 릴레이(프로세스 없음, 파일 최신,
    run-relay.sh 옆에 있음) 상태에서 bootstrap 실행 → health 복귀."""

    def test_revive_dead_relay_via_run_relay_sh(self):
        manifest = json.loads(
            (ROOT / "docs/MANIFEST.json").read_text(encoding="utf-8"))
        want = manifest["relay_version"]
        port = free_port()
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            install = home / ".config/nyangson"
            install.mkdir(parents=True)
            shutil.copy(ROOT / "docs/relay.py", install / "relay.py")
            (install / "relay_data.json").write_text("{}")
            (install / "run-relay.sh").write_text(
                "#!/bin/sh\nexec python3 \"$(dirname \"$0\")/relay.py\"\n")
            env = dict(os.environ)
            env.update({
                "HOME": str(home),
                "RELAY_PORT": str(port),
                "RELAY_BOARD": "0",
                "RELAY_AUTOUPDATE": "0",
            })
            env.pop("NYANGSON_RELAY_PATH", None)
            env.pop("RELAY_PATH", None)
            started = time.time()
            # --relay-path로 격리한다(테스트 VM에 실제 릴레이가 돌고
            # 있어 discover가 그걸 잡으면 안 된다). 기본 후보 탐색은
            # 위 단위 테스트가, pid 없음+기동은 여기서 검증한다.
            proc = subprocess.run(
                [sys.executable, str(ROOT / "tools/bootstrap_relay.py"),
                 "--relay-path", str(install / "relay.py"),
                 "--manifest-url",
                 (ROOT / "docs/MANIFEST.json").as_uri()],
                capture_output=True, text=True, env=env, timeout=90)
            elapsed = time.time() - started
            result = json.loads(proc.stdout.strip().splitlines()[-1])
            try:
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertTrue(result["ok"])
                self.assertEqual(result["action"], "revived")
                self.assertEqual(result["launch_method"], "run-relay.sh")
                self.assertEqual(result["health_relay_version_after"], want)
                self.assertIsNotNone(result["new_pid"])
                with urllib.request.urlopen(
                        "http://127.0.0.1:%d/health" % port,
                        timeout=5) as r:
                    health = json.loads(r.read().decode("utf-8"))
                self.assertTrue(health["ok"])
                self.assertEqual(health["relay_version"], want)
                print("dead-relay revive: %.2fs pid=%s version=%s"
                      % (elapsed, result["new_pid"], want))
                # 두 번째 실행은 이미 최신+health ok라 아무것도 안 한다
                again = subprocess.run(
                    [sys.executable, str(ROOT / "tools/bootstrap_relay.py"),
                     "--relay-path", str(install / "relay.py"),
                     "--manifest-url",
                     (ROOT / "docs/MANIFEST.json").as_uri()],
                    capture_output=True, text=True, env=env, timeout=90)
                again_result = json.loads(
                    again.stdout.strip().splitlines()[-1])
                self.assertEqual(again.returncode, 0, again.stdout)
                self.assertEqual(again_result["action"], "none")
            finally:
                if result.get("new_pid"):
                    try:
                        os.killpg(os.getpgid(result["new_pid"]), 9)
                    except (ProcessLookupError, PermissionError):
                        pass


class PortGuardTest(unittest.TestCase):
    def test_port_occupied_health_dead_no_duplicate_launch(self):
        with tempfile.TemporaryDirectory() as td:
            relay = Path(td) / "relay.py"
            relay.write_text("# dead\n")
            listener = socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            try:
                result = {"ok": False}
                proc = {"pid": None, "argv": None, "cwd": td,
                        "env": {"RELAY_PORT": str(port)},
                        "path": str(relay)}
                import io, contextlib
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = boot.revive(
                        result, proc,
                        "http://127.0.0.1:%d/health" % port, "9.9.9")
                self.assertEqual(code, 1)
                self.assertEqual(result["error_code"],
                                 "port_occupied_health_dead")
                self.assertNotIn("new_pid", result)
            finally:
                listener.close()


if __name__ == "__main__":
    unittest.main()
