# -*- coding: utf-8 -*-
"""博主历史快照持久化（creator_history）最小单测：全离线，零网络。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from console import creator_history as ch

SEC_UID = "MS4wLjABAAAAtestsecuid0000000000000000000000000000000"


class CreatorHistoryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="creator_hist_")
        self._dir = os.path.join(self._tmp, "creator_snapshots")
        self._orig_dir = ch.SNAPSHOT_DIR
        ch.SNAPSHOT_DIR = self._dir

    def tearDown(self):
        ch.SNAPSHOT_DIR = self._orig_dir

    def _profile_out(self, followers, awemes=10, nick="测试博主"):
        return {
            "identity": {"sec_uid": SEC_UID, "uid": "1234567890",
                         "nickname": nick},
            "profile": {"sec_uid": SEC_UID, "nickname": nick,
                        "follower_count": followers, "aweme_count": awemes,
                        "following_count": 5, "total_favorited": 99,
                        "ip_location": "上海"},
            "upstream_status": "ok",
        }

    def test_record_creates_dir_and_appends_jsonl(self):
        self.assertFalse(os.path.isdir(self._dir))
        s1 = ch.record_from_profile(self._profile_out(1000), source="profile")
        self.assertIsNotNone(s1)
        self.assertTrue(os.path.isdir(self._dir))
        path = ch.snapshot_path(SEC_UID)
        self.assertTrue(os.path.isfile(path))
        ch.record_from_profile(self._profile_out(1500), source="profile")
        with open(path, "r", encoding="utf-8") as f:
            lines = [json.loads(x) for x in f if x.strip()]
        self.assertEqual(len(lines), 2)                       # append-only
        self.assertEqual(lines[0]["sec_uid"], SEC_UID)
        self.assertEqual(lines[0]["nickname"], "测试博主")
        self.assertEqual(lines[0]["follower_count"], 1000)
        self.assertEqual(lines[0]["aweme_count"], 10)
        self.assertIn("captured_at", lines[0])
        self.assertEqual(lines[0]["kpi"]["total_favorited"], 99)
        self.assertLessEqual(lines[0]["captured_at"], lines[1]["captured_at"])

    def test_history_sorted_with_follower_diffs(self):
        ch.record_snapshot(SEC_UID, nickname="a", follower_count=100,
                           captured_at=30.0)
        ch.record_snapshot(SEC_UID, nickname="b", follower_count=250,
                           captured_at=10.0)
        ch.record_snapshot(SEC_UID, nickname="c", follower_count=300,
                           captured_at=20.0)
        out = ch.history_with_diffs(SEC_UID)
        self.assertEqual(out["sec_uid"], SEC_UID)
        self.assertEqual(out["count"], 3)
        caps = [s["captured_at"] for s in out["snapshots"]]
        self.assertEqual(caps, sorted(caps))                   # 按时间升序
        self.assertEqual(out["snapshots"][0]["nickname"], "b")
        # 时间序 10(250) -> 20(300) -> 30(100)
        self.assertEqual(out["follower_diffs"], [None, 50, -200])
        self.assertEqual(out["follower_growth_total"], -150)

    def test_invalid_sec_uid_rejected_and_missing_empty(self):
        self.assertIsNone(ch.record_snapshot("12345", follower_count=1))
        self.assertIsNone(ch.record_snapshot("../evil", follower_count=1))
        self.assertEqual(ch.history(SEC_UID), [])
        self.assertEqual(ch.history_with_diffs(SEC_UID)["count"], 0)

    def test_bad_lines_skipped(self):
        os.makedirs(self._dir, exist_ok=True)
        with open(ch.snapshot_path(SEC_UID), "a", encoding="utf-8") as f:
            f.write("not json\n")
            f.write(json.dumps({"sec_uid": SEC_UID, "follower_count": 7,
                                "captured_at": 1.0}) + "\n")
        snaps = ch.history(SEC_UID)
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0]["follower_count"], 7)

    def test_record_from_identity(self):
        ident = {"sec_uid": SEC_UID, "nickname": "x", "uid": "1",
                 "follower_count": 42, "aweme_count": 3}
        self.assertIsNotNone(ch.record_from_identity(ident, source="posts"))
        snaps = ch.history(SEC_UID)
        self.assertEqual(len(snaps), 1)
        self.assertEqual(snaps[0]["source"], "posts")
        self.assertEqual(snaps[0]["follower_count"], 42)


if __name__ == "__main__":
    unittest.main()
