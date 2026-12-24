#!/usr/bin/env python3
"""keepalive.py 테스트: 살아 있음(빠름)·죽음+복구·죽음+bootstrap 없음·잠금."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
KEEPALIVE = HERE / "keepalive.py"

import sys as _sys
_sys.path.insert(0, str(HERE))
import bootstrap_relay as _boot
import keepalive as _keep


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ok": True, "relay_version": "9.9.9"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def run_keepalive(port, config_dir, bootstrap=None, extra_env=None):
    env = dict(os.environ, NYANGSON_CONFIG_DIR=str(config_dir),
               HOME=str(config_dir))
    if extra_env:
        env.update(extra_env)
    cmd = [sys.executable, str(KEEPALIVE), "--port", str(port)]
    if bootstrap:
        cmd += ["--bootstrap", str(bootstrap)]
    started = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)
    return proc, time.monotonic() - started


class CandidateSyncTest(unittest.TestCase):
    def test_candidate_list_matches_bootstrap(self):
        self.assertEqual(_keep.DEFAULT_RELAY_CANDIDATES,
                         _boot.DEFAULT_RELAY_CANDIDATES)
        self.assertIn("jarvis-phone-relay/relay.py",
                      _keep.DEFAULT_RELAY_CANDIDATES)

    def test_blueprint_install_map_candidates_match(self):
        # 설계도 설치 지도 후보 목록과 코드 상수가 어긋나면 실패한다.
        # (2026-12-25: 실제 설치 경로가 후보에 없어 복구 실패한 실측)
        import re
        blueprint = (HERE.parent / "docs" / "blueprint.md").read_text(
            encoding="utf-8")
        section = blueprint.split("## 설치 지도", 1)[1].split("\n## ", 1)[0]
        listed = re.findall(r"^\d+\. `~/([^`]+)`", section, flags=re.M)
        self.assertEqual(tuple(listed), _keep.DEFAULT_RELAY_CANDIDATES)

    def test_find_jarvis_phone_relay_dir(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            real = home / "jarvis-phone-relay/relay.py"
            real.parent.mkdir(parents=True)
            real.write_text("# real\n")
            (real.parent / "relay_data.json").write_text("{}")
            self.assertEqual(_keep.find_default_relay({}, home), real)


class KeepaliveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_alive_is_fast_and_ok(self):
        server = HTTPServer(("127.0.0.1", 0), HealthHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            proc, elapsed = run_keepalive(server.server_address[1], self.config)
        finally:
            server.shutdown()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["ok"])
        self.assertLess(elapsed, 2.0)  # 매분 실행이 가벼워야 한다

    def test_dead_recovers_via_local_bootstrap(self):
        # bootstrap이 health 서버를 띄우는 가짜 복구 스크립트
        server_holder = {}

        def fake_bootstrap():
            server = HTTPServer(("127.0.0.1", 18787), HealthHandler)
            server_holder["server"] = server
            threading.Thread(target=server.serve_forever, daemon=True).start()
            print('{"ok": true, "recovered": true}')

        # 별도 프로세스에서 서버가 살아 있어야 하므로 bootstrap이 서버를
        # 백그라운드로 띄우고 종료하는 형태로 만든다.
        boot = self.config / "bootstrap_relay.py"
        boot.write_text(
            "import json, subprocess, sys\n"
            "code = (\n"
            " 'import json\\n'\n"
            " 'from http.server import BaseHTTPRequestHandler, HTTPServer\\n'\n"
            " 'class H(BaseHTTPRequestHandler):\\n'\n"
            " ' def do_GET(self):\\n'\n"
            " '  b=json.dumps({\"ok\":True,\"relay_version\":\"9.9.9\"}).encode()\\n'\n"
            " '  self.send_response(200); self.send_header(\"Content-Length\",str(len(b))); self.end_headers(); self.wfile.write(b)\\n'\n"
            " ' def log_message(self,*a): pass\\n'\n"
            " 'HTTPServer((\"127.0.0.1\",18787),H).serve_forever()\\n'\n"
            ")\n"
            "subprocess.Popen([sys.executable,'-c',code],\n"
            "                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,\n"
            "                 start_new_session=True)\n"
            "print(json.dumps({'ok': True}))\n",
            encoding="utf-8")
        proc, _ = run_keepalive(18787, self.config, bootstrap=boot)
        subprocess.run(["fuser", "-k", "18787/tcp"],
                       capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload.get("recovered"))

    def test_dead_without_bootstrap_fails_one_line(self):
        proc, _ = run_keepalive(18788, self.config,
                                bootstrap=self.config / "missing.py")
        # 명시 경로가 없어도 같은 폴더 후보가 없으면 실패 1줄
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn("reason", payload)


class MirrorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Path(self.tmp.name)
        self.server = HTTPServer(("127.0.0.1", 0), HealthHandler)
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.tmp.cleanup()

    def make_mirror(self, body):
        script = (self.config / "workspace" / "ts-spaces" / "space1"
                  / "mirror-control.py")
        script.parent.mkdir(parents=True)
        script.write_text(body, encoding="utf-8")
        return script

    def test_alive_refreshes_mirror(self):
        marker = self.config / "mirror-ran.txt"
        self.make_mirror(
            "open(%r, 'w').write('ran')\n" % str(marker))
        proc, _ = run_keepalive(self.port, self.config)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["mirror_scripts"], 1)
        self.assertEqual(payload["mirror_ok"], 1)
        self.assertEqual(marker.read_text(), "ran")

    def test_no_mirror_script_skips_quietly(self):
        proc, _ = run_keepalive(self.port, self.config)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("mirror_scripts", json.loads(proc.stdout))

    def test_mirror_failure_reported_once_then_suppressed(self):
        self.make_mirror("import sys; print('boom'); sys.exit(1)\n")
        proc1, _ = run_keepalive(self.port, self.config)
        self.assertEqual(proc1.returncode, 1)
        self.assertIn("mirror", json.loads(proc1.stdout)["reason"])
        proc2, _ = run_keepalive(self.port, self.config)
        self.assertEqual(proc2.returncode, 0, proc2.stdout)
        self.assertTrue(json.loads(proc2.stdout)["mirror_error_suppressed"])

    def test_mirror_can_be_disabled(self):
        marker = self.config / "mirror-ran.txt"
        self.make_mirror("open(%r, 'w').write('ran')\n" % str(marker))
        proc, _ = run_keepalive(self.port, self.config,
                                extra_env={"NYANGSON_MIRROR": "0"})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
