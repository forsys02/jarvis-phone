#!/usr/bin/env python3
"""재접속 연습 루프 전 시나리오가 통과하는지 고정하는 테스트."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import reconnect_practice as rp


class ReconnectPracticeTest(unittest.TestCase):
    def test_all_scenarios_recover(self):
        results = rp.run_round()
        failures = ["%s: %s" % (r.name, r.detail)
                    for r in results if not r.ok]
        self.assertEqual(failures, [])
        self.assertEqual(len(results), 12)


if __name__ == "__main__":
    unittest.main()
