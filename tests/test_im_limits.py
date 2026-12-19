# -*- coding: utf-8 -*-
"""IM 配额预留协议: reserve -> release 不扣额度, commit 才计入。"""
from __future__ import annotations

import os
import tempfile
import unittest

from console import im_limits
from console.im_store import IMMessageStore


class ImLimitsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = IMMessageStore(os.path.join(self.tmp.name, "im.db"))

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_release_does_not_consume_quota(self) -> None:
        now = 1_000_000.0
        ok, reason, rid, _ = im_limits.reserve(
            10, 5, conv_key="c1", store=self.store, now=now)
        self.assertTrue(ok, reason)
        self.assertTrue(rid)
        im_limits.release(rid, reason="network", store=self.store)

        ok2, reason2, rid2, counts = im_limits.reserve(
            10, 5, conv_key="c2", store=self.store, now=now + 1)
        self.assertTrue(ok2, reason2)
        self.assertTrue(rid2)
        self.assertEqual(counts["day_used"], 1)
        self.assertEqual(counts["minute_used"], 1)
        im_limits.commit(rid2, store=self.store)
        self.assertEqual(self.store.status_counts(now + 2), (1, 1))

    def test_stale_reservation_is_released(self) -> None:
        now = 2_000_000.0
        ok, _reason, _rid, _ = im_limits.reserve(
            10, 10, store=self.store, now=now - 1000)
        self.assertTrue(ok)
        # 崩溃后遗留的 reserved 超过 TTL(600s) 不再占额度
        ok2, reason2, rid2, counts = im_limits.reserve(
            10, 10, store=self.store, now=now)
        self.assertTrue(ok2, reason2)
        self.assertEqual(counts["day_used"], 1)
        im_limits.commit(rid2, store=self.store)

    def test_minute_limit_blocks_without_consuming_day(self) -> None:
        now = 2_000_000.0
        for i in range(2):
            ok, reason, rid, _ = im_limits.reserve(
                10, 2, conv_key="c%d" % i, store=self.store, now=now + i)
            self.assertTrue(ok, reason)
            im_limits.commit(rid, store=self.store)

        ok, reason, rid, counts = im_limits.reserve(
            10, 2, conv_key="c3", store=self.store, now=now + 2)
        self.assertFalse(ok)
        self.assertEqual(reason, "minute_limit")
        self.assertEqual(rid, 0)
        self.assertEqual(counts["day_used"], 2)
        self.assertEqual(counts["minute_used"], 2)


if __name__ == "__main__":
    unittest.main()
