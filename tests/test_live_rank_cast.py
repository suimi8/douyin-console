# -*- coding: utf-8 -*-
"""人气榜播报回归：行规整、播报稿、时长估算、状态机与自动回切。"""

from __future__ import annotations

import time
import unittest

from console import live_rank_cast as rc


def _users(n: int) -> list:
    return [
        {"rank": i, "nickname": "观众%d" % i, "uid": str(1000 + i),
         "pay_level": i, "fans_level": (i % 3) + 1, "diamond_total": i * 10}
        for i in range(1, n + 1)
    ]


class NormalizeTest(unittest.TestCase):
    def test_limits_and_fills_placeholder(self) -> None:
        rows = rc.normalize_rows(_users(12), limit=10)
        self.assertEqual(len(rows), 10)
        self.assertEqual([r["rank"] for r in rows], list(range(1, 11)))
        self.assertEqual(rows[0]["pay_level"], 1)

    def test_masked_and_nickname_fallback(self) -> None:
        rows = rc.normalize_rows([{"rank": 1, "nickname": "", "uid": "111111"}])
        self.assertEqual(rows[0]["nickname"], "神秘观众")
        self.assertTrue(rows[0]["masked"])

    def test_zero_levels_become_none(self) -> None:
        rows = rc.normalize_rows([{"rank": 1, "nickname": "A", "pay_level": 0,
                                   "fans_level": 0, "diamond_total": 0}])
        self.assertIsNone(rows[0]["pay_level"])
        self.assertIsNone(rows[0]["diamond"])


class SpeechTest(unittest.TestCase):
    def test_speech_contains_all_ranks_and_limits_length(self) -> None:
        rows = rc.normalize_rows(_users(10))
        text = rc.build_speech(rows, "本场人气榜前十")
        self.assertTrue(text.startswith("本场人气榜前十："))
        for r in rows:
            self.assertIn(r["nickname"], text)
        self.assertLessEqual(len(text), rc.TEXT_LIMIT)

    def test_empty_rows_produce_empty_speech(self) -> None:
        self.assertEqual(rc.build_speech([]), "")

    def test_estimate_bounds(self) -> None:
        self.assertGreaterEqual(rc.estimate_seconds("短"), rc.MIN_SHOW_S)
        self.assertLessEqual(rc.estimate_seconds("长" * 5000), rc.MAX_SHOW_S)


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = rc.RankCastService()

    def tearDown(self) -> None:
        self.svc.stop()

    def test_silent_cast_activates_then_reverts(self) -> None:
        rows = rc.normalize_rows(_users(3))
        prev_min = rc.MIN_SHOW_S
        rc.MIN_SHOW_S = 0.2
        try:
            st = self.svc.start(rows, speak=False, show_seconds=0.3, trigger="test")
            self.assertTrue(st["active"])
            self.assertEqual(st["speech"], "skipped")
            self.assertEqual(len(st["rows"]), 3)
            deadline = time.time() + 3
            while time.time() < deadline and self.svc.status()["active"]:
                time.sleep(0.05)
            self.assertFalse(self.svc.status()["active"])
        finally:
            rc.MIN_SHOW_S = prev_min

    def test_stop_immediately_deactivates(self) -> None:
        self.svc.start(rc.normalize_rows(_users(2)), speak=False, show_seconds=30)
        self.assertTrue(self.svc.status()["active"])
        self.svc.stop()
        self.assertFalse(self.svc.status()["active"])

    def test_second_start_replaces_previous_rows(self) -> None:
        self.svc.start(rc.normalize_rows(_users(5)), speak=False, show_seconds=30)
        st = self.svc.start(rc.normalize_rows(_users(2)), speak=False, show_seconds=30)
        self.assertEqual(len(st["rows"]), 2)


if __name__ == "__main__":
    unittest.main()