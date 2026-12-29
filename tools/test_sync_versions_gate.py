#!/usr/bin/env python3
"""sync_versions 전수 검색 게이트 판정 테스트."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import sync_versions

CURRENTS = {"apk": "0.11.47", "relay": "0.10.89",
            "space": "0.10.80", "pc": "0.4.15"}


def scan(text, label="README.md", showcase=False):
    return sync_versions.scan_gate_text(label, text, CURRENTS,
                                        showcase=showcase)


class GateTest(unittest.TestCase):
    def test_current_and_x_pass(self):
        _, fails, _ = scan("APK 0.11.47 · PC 0.4.x · 릴레이 0.10.x")
        self.assertEqual(fails, [])

    def test_old_detail_fails(self):
        _, fails, _ = scan("APK 0.11.46")
        self.assertEqual([f[1] for f in fails], ["0.11.46"])

    def test_static_fallback_exact_also_fails(self):
        _, fails, _ = scan(
            '<b data-manifest-version="relay_version">0.10.89</b>',
            label="docs/index.html")
        self.assertEqual(len(fails), 1)
        _, fails, _ = scan(
            '<b data-manifest-version="relay_version">0.10.x</b>',
            label="docs/index.html")
        self.assertEqual(fails, [])

    def test_history_listed_not_failed(self):
        _, fails, history = scan(
            "- 실측 (2026-12-24): APK 0.10.9\n"
            "### 설치 모드 허가증 (0.6.0)\n"
            "자동 업데이트가 없는 옛 릴레이(0.10.3 이하)")
        self.assertEqual(fails, [])
        self.assertEqual(len(history), 3)

    def test_claims_current_old_fails_despite_history(self):
        _, fails, _ = scan("버전 표시(0.9.1 도입, 현재 0.10.1)")
        self.assertEqual([f[1] for f in fails], ["0.10.1"])

    def test_manifest_notes_history_but_machine_field_fails(self):
        text = ('{\n  "notes": [\n    "0.11.46 (2026-12-29): 이력"\n  ],\n'
                '  "apk_version": "0.11.46"\n}')
        _, fails, history = scan(text, label="docs/MANIFEST.json")
        self.assertEqual([f[1] for f in fails], ["0.11.46"])
        self.assertEqual(len(history), 1)

    def test_showcase_only_nyangson_entries(self):
        text = ('{ name: "다른앱",\n  version: "v0.2.0", },\n'
                 '{ name: "냥손PC",\n  version: "v0.4.x", },\n'
                 '{ name: "냥손 (자비스 폰)",\n  version: "v0.11.46",\n'
                 '  subver: "릴레이 0.10.x", }')
        _, fails, _ = scan(text, label="apps_showcase.html", showcase=True)
        self.assertEqual([f[1] for f in fails], ["0.11.46"])

    def test_ip_not_version(self):
        checked, fails, _ = scan("로컬 릴레이(127.0.0.1) 조회")
        self.assertEqual((checked, fails), (0, []))


if __name__ == "__main__":
    unittest.main()
