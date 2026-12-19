# -*- coding: utf-8 -*-
"""博主分析：仅凭数字 UID / 抖音号解析（离线）。

覆盖:
  1. 本地反查命中 (uid / unique_id / short_id / 抖音号) -> 直接给 sec_uid, 零外网;
  2. 本地未命中且协议层没有可靠的用户搜索端点 -> 明确报错;
  3. 作品 ID (aweme_id) 不会被误判成用户 (本地已收录作品、或搜索候选只对上 aweme_id);
  4. 任意 URL / 非抖音域名的拒绝行为保持不变。
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from console.routes import creator_insights as ci
from console.store import Store

SEC_UID = "MS4wLjABAAAAtestsecuid0000000000000000000000000000000"
SEC_UID2 = "MS4wLjABAAAAothersecuid000000000000000000000000000000"
AWEME_ID = "7300000000000000000"


class _FakeApi:
    """替代 console.api: 只提供本路由真正用到的两个入口。"""

    def __init__(self, store):
        self._st = store
        self.feature_calls = []
        self.aw_called = 0

    def _require_feature(self, feature, request=None, **kwargs):
        self.feature_calls.append(feature)

    def _store(self):
        return self._st

    async def _aw(self, account_id=None):
        # 任何走到外网采集链路的调用都视为失败 (本用例要求零外网)
        self.aw_called += 1
        raise AssertionError("本地反查路径不得发起外网请求")


class _NoStoreApi(_FakeApi):
    def _store(self):
        return None


class CreatorUidResolveTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="creator_uid_")
        self.st = Store(os.path.join(self._tmp, "console.db"))
        self.api = _FakeApi(self.st)

    def _write_profile(self, uid, sec_uid, short_id=None, unique_id=None,
                       nickname="测试博主"):
        slim = {"uid": uid, "sec_uid": sec_uid, "nickname": nickname}
        if short_id is not None:
            slim["short_id"] = short_id
        if unique_id is not None:
            slim["unique_id"] = unique_id
            slim["display_id"] = unique_id
        elif short_id is not None:
            slim["display_id"] = short_id

        async def _run():
            await self.st.write_user_profile(str(uid), slim)
            await self.st.flush()

        asyncio.run(_run())

    def _resolve(self, target, api=None):
        api = api or self.api
        body = ci.CreatorTarget(target=target)
        with patch.object(ci, "_api", lambda: api):
            return asyncio.run(ci.resolve(body, None))

    # ---------------------------------------------------------- 本地命中
    def test_local_hit_by_numeric_uid(self):
        self._write_profile("1234567890", SEC_UID, short_id="365348517",
                            unique_id="douyin_user_1")
        out = self._resolve("1234567890")
        ident = out["identity"]
        self.assertTrue(out["ok"])
        self.assertEqual(ident["sec_uid"], SEC_UID)
        self.assertEqual(ident["via"], "local_cache")
        self.assertEqual(ident.get("uid"), "1234567890")
        # 全程零外网
        self.assertEqual(self.api.aw_called, 0)

    def test_local_hit_by_douyin_unique_id(self):
        self._write_profile("1234567890", SEC_UID, short_id="365348517",
                            unique_id="douyin_user_1")
        ident = self._resolve("douyin_user_1")["identity"]
        self.assertEqual(ident["sec_uid"], SEC_UID)
        self.assertEqual(ident.get("unique_id"), "douyin_user_1")
        self.assertEqual(self.api.aw_called, 0)

    def test_local_hit_by_short_id(self):
        self._write_profile("1234567890", SEC_UID, short_id="365348517")
        ident = self._resolve("365348517")["identity"]
        self.assertEqual(ident["sec_uid"], SEC_UID)
        self.assertEqual(self.api.aw_called, 0)

    def test_local_hit_from_library_user_payload(self):
        self.st.library_upsert_sync(
            "user", SEC_UID2, "资料库博主",
            {"identity": {"uid": "999888777", "sec_uid": SEC_UID2,
                          "short_id": "111222333", "display_id": "lib_user"}},
            "user_batch")
        ident = self._resolve("lib_user")["identity"]
        self.assertEqual(ident["sec_uid"], SEC_UID2)
        self.assertEqual(self.api.aw_called, 0)

    def test_local_hit_from_im_conversation_peer_uid(self):
        with self.st._lock:
            self.st._conn.execute(
                "INSERT OR REPLACE INTO im_conversations"
                "(account_id, conversation_id, peer_uid, peer_sec_uid, "
                " conv_type, create_time, update_time, synced_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                ("acct1", "conv1", "556677889", SEC_UID2, 1, 0.0, 0.0, 1.0))
            self.st._conn.commit()
        ident = self._resolve("556677889")["identity"]
        self.assertEqual(ident["sec_uid"], SEC_UID2)
        self.assertEqual(self.api.aw_called, 0)

    # ------------------------------------------- 本地未命中且无搜索端点
    def test_local_miss_without_search_endpoint(self):
        with self.assertRaises(HTTPException) as ctx:
            self._resolve("987654321")
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.detail,
                         "暂不支持仅凭数字 UID/抖音号解析（本地无历史记录），"
                         "请粘贴抖音主页或作品链接")
        # 没有可靠搜索端点 -> 不发起外网请求
        self.assertEqual(self.api.aw_called, 0)

    def test_local_miss_douyin_id_without_store(self):
        api = _NoStoreApi(self.st)
        with self.assertRaises(HTTPException) as ctx:
            self._resolve("nobody_here", api=api)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("本地无历史记录", ctx.exception.detail)
        self.assertEqual(api.aw_called, 0)

    # --------------------------------------------------- 防作品 ID 误判
    def test_known_aweme_id_is_not_treated_as_user(self):
        self.st.library_upsert_sync("post", AWEME_ID, "作品标题",
                                    {"aweme_id": AWEME_ID}, "user_batch")
        with self.assertRaises(HTTPException) as ctx:
            self._resolve(AWEME_ID)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("作品 ID", ctx.exception.detail)
        self.assertEqual(self.api.aw_called, 0)

    def test_known_aweme_id_in_aweme_stats_is_not_user(self):
        with self.st._lock:
            self.st._conn.execute(
                "INSERT OR REPLACE INTO aweme_stats"
                "(aweme_id, collected_at, author_id, nickname) VALUES(?,?,?,?)",
                (AWEME_ID, 1.0, "1234567890", "作者"))
            self.st._conn.commit()
        with self.assertRaises(HTTPException) as ctx:
            self._resolve(AWEME_ID)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("作品 ID", ctx.exception.detail)

    def test_search_candidate_matching_requires_exact_identifier(self):
        # 只对上 aweme_id 的候选一律不接受
        cand = {"uid": "1234567890", "sec_uid": SEC_UID,
                "aweme_id": AWEME_ID, "display_id": "douyin_user_1"}
        self.assertIsNone(ci._match_user_candidate([cand], AWEME_ID))
        self.assertFalse(ci._candidate_matches(cand, AWEME_ID))
        # uid 完全一致才接受
        self.assertIsNotNone(ci._match_user_candidate([cand], "1234567890"))
        self.assertIsNotNone(ci._match_user_candidate([cand], "douyin_user_1"))
        # 前缀 / 包含关系不接受
        self.assertIsNone(ci._match_user_candidate([cand], "123456789"))
        self.assertIsNone(ci._match_user_candidate([cand], "douyin_user"))
        # 缺 sec_uid 的候选不接受
        self.assertIsNone(ci._match_user_candidate(
            [{"uid": "1234567890"}], "1234567890"))

    def test_extract_user_candidates_ignores_aweme_items(self):
        payload = {"data": [
            {"aweme_info": {"aweme_id": AWEME_ID,
                            "author": {"uid": "1234567890"}}},
            {"user_info": {"uid": "1234567890", "sec_uid": SEC_UID,
                           "unique_id": "douyin_user_1"}},
        ]}
        cands = ci._extract_user_candidates(payload)
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["sec_uid"], SEC_UID)

    def test_resolve_identifier_with_searcher_rejects_mismatch(self):
        # 只对上 aweme_id 的作品候选 -> 不接受（防把作品 ID 当成用户）
        async def _bad_searcher(_ident):
            return [{"uid": "999888777", "sec_uid": SEC_UID,
                     "aweme_id": AWEME_ID}]

        # uid / unique_id 与输入完全一致 -> 接受
        async def _good_searcher(_ident):
            return [{"uid": "1234567890", "sec_uid": SEC_UID,
                     "unique_id": "douyin_user_1"}]

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(ci._resolve_identifier(AWEME_ID, None, _bad_searcher))
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("本地无历史记录", ctx.exception.detail)

        hit = asyncio.run(ci._resolve_identifier("1234567890", None, _good_searcher))
        self.assertEqual(hit["sec_uid"], SEC_UID)
        self.assertEqual(hit["via"], "search")

    # ------------------------------------------- URL / 域名拒绝行为不变
    def test_target_rejects_non_douyin_url(self):
        for url in ("https://example.com/user/abc",
                    "http://evil.douyin.com.evil.com/x",
                    "https://tiktok.com/@x"):
            with self.assertRaises(HTTPException) as ctx:
                ci._target(url)
            self.assertEqual(ctx.exception.status_code, 422)
            self.assertEqual(ctx.exception.detail, "仅支持抖音主页或作品链接")

    def test_target_accepts_douyin_url_sec_uid_and_identifiers(self):
        self.assertEqual(ci._target("https://www.douyin.com/user/MS4wLjABxxx"),
                         "https://www.douyin.com/user/MS4wLjABxxx")
        self.assertEqual(ci._target("https://v.douyin.com/abc123/"),
                         "https://v.douyin.com/abc123/")
        self.assertEqual(ci._target(SEC_UID), SEC_UID)
        self.assertEqual(ci._target(" 1234567890 "), "1234567890")
        self.assertEqual(ci._target("douyin_user_1"), "douyin_user_1")

    def test_target_rejects_garbage(self):
        for bad in ("", "   ", "a\nb", "a\rb", "not a target!"):
            with self.assertRaises(HTTPException) as ctx:
                ci._target(bad)
            self.assertEqual(ctx.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
