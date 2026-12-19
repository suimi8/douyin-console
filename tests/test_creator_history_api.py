# -*- coding: utf-8 -*-
"""api._resolve_target（数字 UID / 抖音号 -> sec_uid）最小单测：零网络。

直接导入 console.api（与 tests/test_user_batch_results 等一致的惯例），
mock 掉 _store / _state，不发任何真实请求。
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from console import api as apimod

SEC_UID = "MS4wLjABAAAAtestsecuid0000000000000000000000000000000"


class _FakeStore:
    """仅实现 creator_insights._local_identity / _is_known_aweme_id 用到的 query。"""

    def __init__(self, uid=None, sec_uid=None, aweme_id=None):
        self.uid = uid
        self.sec_uid = sec_uid
        self.aweme_id = aweme_id

    def query(self, sql, args=()):
        s = sql.upper()
        if self.uid and "FROM USER_PROFILES" in s and "USER_ID=?" in s:
            return [{"user_id": self.uid, "collected_at": 1.0,
                     "sec_uid": self.sec_uid, "nickname": "n", "raw": "{}"}]
        if self.aweme_id and "FROM LIBRARY_ITEMS" in s and "ITEM_ID=?" in s:
            return [{"item_id": self.aweme_id}]
        if self.aweme_id and "FROM AWEME_STATS" in s:
            return [{"aweme_id": self.aweme_id}]
        return []


class ResolveTargetTests(unittest.TestCase):
    def setUp(self):
        self.api = apimod
        self._tmp = tempfile.mkdtemp(prefix="resolve_target_")
        self._saved_state = dict(self.api._state)
        self.api._state["_data_dir"] = self._tmp
        self.api._state.pop("_uid_map", None)

    def tearDown(self):
        self.api._state.clear()
        self.api._state.update(self._saved_state)

    def _resolve(self, target, store):
        with patch.object(self.api, "_store", lambda: store):
            return asyncio.run(self.api._resolve_target(target, None))

    def test_sec_uid_and_urls_pass_through(self):
        store = _FakeStore()
        for t in (SEC_UID,
                  "https://www.douyin.com/user/%s" % SEC_UID,
                  "https://v.douyin.com/abc123/",
                  "v.douyin.com/abc123/"):
            self.assertEqual(self._resolve(t, store), t)

    def test_numeric_uid_resolved_and_cached(self):
        store = _FakeStore(uid="1234567890", sec_uid=SEC_UID)
        self.assertEqual(self._resolve(" 1234567890 ", store), SEC_UID)
        # 命中缓存: 第二次即使 store 空也直接返回（零外网、零查询）
        self.assertEqual(self._resolve("1234567890", _FakeStore()), SEC_UID)
        # 缓存落盘 creator_uid_map.json
        map_path = os.path.join(self._tmp, "creator_uid_map.json")
        self.assertTrue(os.path.isfile(map_path))
        with open(map_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["1234567890"], SEC_UID)

    def test_known_aweme_id_rejected_422(self):
        store = _FakeStore(aweme_id="7300000000000000000")
        with self.assertRaises(HTTPException) as ctx:
            self._resolve("7300000000000000000", store)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("作品 ID", ctx.exception.detail)

    def test_unknown_identifier_rejected_422(self):
        with self.assertRaises(HTTPException) as ctx:
            self._resolve("nobody_here", _FakeStore())
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("本地无历史记录", ctx.exception.detail)

    def test_empty_target_rejected(self):
        with self.assertRaises(HTTPException) as ctx:
            self._resolve("  ", _FakeStore())
        self.assertEqual(ctx.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
