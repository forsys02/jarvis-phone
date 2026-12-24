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

    def test_finds_jarvis_phone_relay_dir(self):
        # 2026-12-25 실측 재현: 실제 설치 경로 ~/jarvis-phone-relay/가
        # 후보에 없어 keepalive 복구가 exit 1로 실패했다.
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            real = home / "jarvis-phone-relay/relay.py"
            real.parent.mkdir(parents=True)
            real.write_text("# real\n")
            (real.parent / "relay_data.json").write_text("{}")
            (real.parent / "run-relay.sh").write_text("#!/bin/sh\n")
            self.assertEqual(boot.find_default_relay({}, home), real)

    def test_data_file_beats_run_script_only(self):
        # 데이터 파일 있는 설치본이 run-relay.sh만 있는 앞 후보보다 우선.
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            launcher_only = home / "jarvis-phone-relay/relay.py"
            launcher_only.parent.mkdir(parents=True)
            launcher_only.write_text("# old copy\n")
            (launcher_only.parent / "run-relay.sh").write_text("#!/bin/sh\n")
            real = home / "workspace/nyangson/relay.py"
            real.parent.mkdir(parents=True)
            real.write_text("# real\n")
            (real.parent / "relay_data.json").write_text("{}")
            self.assertEqual(boot.find_default_relay({}, home), real)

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


class JarvisPhoneRelayDirReviveTest(unittest.TestCase):
    """~/jarvis-phone-relay/relay.py만 있는 환경에서 인자 없이
    (--relay-path 없이) bootstrap이 찾아 복구하는 케이스.
    실제 VM 릴레이를 건드리지 않게 프로세스 탐색만 격리한다."""

    def test_revive_without_args_from_jarvis_phone_relay_dir(self):
        import contextlib
        import io
        from unittest import mock
        manifest = json.loads(
            (ROOT / "docs/MANIFEST.json").read_text(encoding="utf-8"))
        want = manifest["relay_version"]
        port = free_port()
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            install = home / "jarvis-phone-relay"
            install.mkdir(parents=True)
            shutil.copy(ROOT / "docs/relay.py", install / "relay.py")
            (install / "relay_data.json").write_text("{}")
            (install / "run-relay.sh").write_text(
                "#!/bin/sh\nexec python3 \"$(dirname \"$0\")/relay.py\"\n")
            env = {
                "HOME": str(home),
                "RELAY_PORT": str(port),
                "RELAY_BOARD": "0",
                "RELAY_AUTOUPDATE": "0",
            }
            buf = io.StringIO()
            started = time.time()
            with mock.patch.dict(os.environ, env), \
                    mock.patch.object(boot, "discover_relays",
                                      return_value=[]), \
                    mock.patch.object(
                        sys, "argv",
                        ["bootstrap_relay.py", "--manifest-url",
                         (ROOT / "docs/MANIFEST.json").as_uri()]), \
                    contextlib.redirect_stdout(buf):
                os.environ.pop("NYANGSON_RELAY_PATH", None)
                os.environ.pop("RELAY_PATH", None)
                code = boot.main()
            elapsed = time.time() - started
            result = json.loads(buf.getvalue().strip().splitlines()[-1])
            try:
                self.assertEqual(code, 0, buf.getvalue())
                self.assertTrue(result["ok"])
                self.assertEqual(result["relay_path_source"],
                                 "default_candidate")
                self.assertEqual(Path(result["relay_path"]),
                                 (install / "relay.py").resolve())
                self.assertEqual(result["action"], "revived")
                self.assertEqual(result["health_relay_version_after"], want)
                print("jarvis-phone-relay revive: %.2fs pid=%s version=%s"
                      % (elapsed, result["new_pid"], want))
            finally:
                if result.get("new_pid"):
                    try:
                        os.killpg(os.getpgid(result["new_pid"]), 9)
                    except (ProcessLookupError, PermissionError):
                        pass


class FetchRetryTest(unittest.TestCase):
    """IncompleteRead 재시도: 2026-12-25 03:18·05:50 실측 재현."""

    def test_incomplete_read_retried_then_success(self):
        import http.client
        from unittest import mock

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"ok-body"

        calls = []

        def flaky(req, timeout=None):
            calls.append(1)
            if len(calls) < 3:
                raise http.client.IncompleteRead(b"partial")
            return Resp()

        with mock.patch.object(boot.urllib.request, "urlopen", flaky):
            data = boot.fetch(
                "https://forsys02.github.io/jarvis-phone/MANIFEST.json",
                sleep=lambda s: None)
        self.assertEqual(data, b"ok-body")
        self.assertEqual(len(calls), 3)

    def test_404_not_retried(self):
        import urllib.error
        from unittest import mock
        calls = []

        def not_found(req, timeout=None):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)

        with mock.patch.object(boot.urllib.request, "urlopen", not_found):
            with self.assertRaises(urllib.error.HTTPError):
                boot.fetch("https://forsys02.github.io/jarvis-phone/x",
                           sleep=lambda s: None)
        self.assertEqual(len(calls), 1)

    def test_exhausts_attempts(self):
        import http.client
        from unittest import mock
        calls = []

        def always(req, timeout=None):
            calls.append(1)
            raise http.client.IncompleteRead(b"")

        with mock.patch.object(boot.urllib.request, "urlopen", always):
            with self.assertRaises(http.client.IncompleteRead):
                boot.fetch("https://forsys02.github.io/jarvis-phone/x",
                           sleep=lambda s: None)
        self.assertEqual(len(calls), boot.FETCH_ATTEMPTS)


class LocalFirstTest(unittest.TestCase):
    """MANIFEST를 못 받아도 로컬 relay.py로 먼저 살린다."""

    def _run_bootstrap(self, install, home, port, manifest_url):
        env = dict(os.environ)
        env.update({"HOME": str(home), "RELAY_PORT": str(port),
                    "RELAY_BOARD": "0", "RELAY_AUTOUPDATE": "0"})
        env.pop("NYANGSON_RELAY_PATH", None)
        env.pop("RELAY_PATH", None)
        return subprocess.run(
            [sys.executable, str(ROOT / "tools/bootstrap_relay.py"),
             "--relay-path", str(install / "relay.py"),
             "--manifest-url", manifest_url],
            capture_output=True, text=True, env=env, timeout=90)

    def test_dead_relay_revived_locally_when_manifest_unreachable(self):
        port = free_port()
        dead_manifest_port = free_port()
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            install = home / "jarvis-phone-relay"
            install.mkdir(parents=True)
            shutil.copy(ROOT / "docs/relay.py", install / "relay.py")
            (install / "relay_data.json").write_text("{}")
            (install / "run-relay.sh").write_text(
                "#!/bin/sh\nexec python3 \"$(dirname \"$0\")/relay.py\"\n")
            proc = self._run_bootstrap(
                install, home, port,
                "http://127.0.0.1:%d/MANIFEST.json" % dead_manifest_port)
            result = json.loads(proc.stdout.strip().splitlines()[-1])
            try:
                self.assertEqual(proc.returncode, 0,
                                 proc.stdout + proc.stderr)
                self.assertTrue(result["ok"])
                self.assertTrue(result["local_first"])
                self.assertEqual(result["action"], "revived")
                self.assertTrue(result["update_deferred"])
                self.assertEqual(result["error_code"],
                                 "manifest_fetch_failed")
                with urllib.request.urlopen(
                        "http://127.0.0.1:%d/health" % port,
                        timeout=5) as r:
                    self.assertTrue(json.loads(r.read().decode())["ok"])
            finally:
                if result.get("new_pid"):
                    try:
                        os.killpg(os.getpgid(result["new_pid"]), 9)
                    except (ProcessLookupError, PermissionError):
                        pass

    def test_no_local_file_and_manifest_unreachable_fails(self):
        port = free_port()
        dead_manifest_port = free_port()
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            install = home / "jarvis-phone-relay"
            install.mkdir(parents=True)
            proc = self._run_bootstrap(
                install, home, port,
                "http://127.0.0.1:%d/MANIFEST.json" % dead_manifest_port)
            result = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertFalse(result["ok"])
            self.assertEqual(result["error_code"], "manifest_fetch_failed")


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
