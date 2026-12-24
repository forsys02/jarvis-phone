#!/usr/bin/env python3
"""프록시 자동 챙김: bootstrap/fixed_relay가 프록시 파일(600)을 쓴다."""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import bootstrap_relay as boot
import fixed_relay as fr


class WriteProxyFileTest(unittest.TestCase):
    def _check(self, write_fn):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nyangson" / "proxy.env"
            env = {"HTTPS_PROXY": "http://proxy.test:3128",
                   "no_proxy": "127.0.0.1"}
            self.assertTrue(write_fn(env=env, path=path))
            text = path.read_text(encoding="utf-8")
            self.assertIn("https_proxy=http://proxy.test:3128", text)
            self.assertIn("no_proxy=127.0.0.1", text)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            # 프록시 없는 환경에서는 기존 파일을 지우지 않는다
            self.assertFalse(write_fn(env={}, path=path))
            self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_bootstrap_writes_proxy_file_600(self):
        self._check(boot.write_proxy_file)

    def test_fixed_relay_writes_proxy_file_600(self):
        self._check(fr.write_proxy_file)


if __name__ == "__main__":
    unittest.main()
