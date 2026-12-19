# -*- coding: utf-8 -*-
"""抖音博主分析历史快照持久化 (离线回归)。

覆盖:
  1. 建表幂等 + 迁移安全 (旧库缺列时自动补齐);
  2. 落库只含精简后的公开字段 —— Cookie / Authorization / 原始上游响应 /
     密钥 一律不落库;
  3. 租户隔离: 列表 / 详情 / 删除 都只认本人数据;
  4. 端点 fail-closed: 无有效身份 → 401; 无会员权限 → 403;
  5. 派生指标走 compute_creator_metrics 纯函数。

全部离线: 不联网, 不触碰真实抖音, 不依赖真实登录态。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

import console.api as api_mod
from console import user_auth
from console.auth import current_user_var
from console.store import Store, TenantScope
from console.routes import creator_insights as ci
from fastapi import HTTPException


SEC_UID = "MS4wLjABAAAAtestsecuid0000000000000000000000"
OTHER_SEC_UID = "MS4wLjABAAAAother00000000000000000000000"

# 作品时间戳必须落在 compute_creator_metrics 的 30 天窗口内, 否则
# post_count / content_mix 全为 0 —— 这里用相对当前时间构造, 与运行时刻无关。
NOW = time.time()
RECENT = NOW - 3600.0

PROFILE = {
    "uid": "1234567890",
    "sec_uid": SEC_UID,
    "nickname": "碎米",
    "signature": "签名",
    "follower_count": 1000,
    "following_count": 50,
    "total_favorited": 8888,
    "aweme_count": 42,
    "avatar": "https://example.invalid/a.jpg",
    # ↓ 以下字段**不得**落库
    "cookie": "sessionid=LEAKED-COOKIE",
    "sessionid": "LEAKED-SESSION",
    "authorization": "Bearer LEAKED-TOKEN",
    "raw": {"user": {"secret": "RAW-UPSTREAM"}},
}

POSTS = [
    {
        "aweme_id": "aw1",
        "kind": "video",
        "desc": "作品一",
        "create_time": RECENT,
        "duration_ms": 15000,
        "stats": {
            "digg_count": 100,
            "comment_count": 10,
            "share_count": 5,
            "collect_count": 3,
            "play_count": 1000,
        },
        "author": {"uid": "1234567890", "sec_uid": SEC_UID, "nickname": "碎米"},
        "share_url": "https://www.douyin.com/video/aw1",
        # ↓ 以下字段**不得**落库
        "cookie": "LEAKED-POST-COOKIE",
        "authorization": "Bearer LEAKED-POST-TOKEN",
        "raw_response": {"status_code": 0},
    },
    {
        "aweme_id": "aw2",
        "kind": "image_text",
        "desc": "作品二",
        "create_time": RECENT,
        "stats": {
            "digg_count": 20,
            "comment_count": 2,
            "share_count": 1,
            "collect_count": 0,
            "play_count": 200,
        },
    },
]


class StoreLayerTest(unittest.IsolatedAsyncioTestCase):
    """数据层: 建表幂等 / 迁移 / 落库口径 / 租户隔离。"""

    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-creator-snap-")
        self.db = os.path.join(self.dir, "console.db")
        self.st = Store(self.db)
        await self.st.start()

    async def asyncTearDown(self):
        self.st.clear_tenant_scope()
        await self.st.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def _cols(self):
        rows = self.st._conn.execute(
            "PRAGMA table_info(creator_snapshots)").fetchall()
        return {r[1] for r in rows}

    async def test_table_created_with_expected_columns(self):
        cols = self._cols()
        for name in ("id", "owner_id", "account_id", "sec_uid", "nickname",
                     "created_at", "max_items", "payload", "metrics"):
            self.assertIn(name, cols)

    async def test_reopen_is_idempotent_and_migrates_missing_columns(self):
        """旧库同名残表缺列 -> 重开时幂等补齐, 不炸启动。"""
        await self.st.close()
        # 造一个"残表": 只有 id + payload, 其余列缺失
        conn = sqlite3.connect(self.db)
        conn.execute("DROP TABLE IF EXISTS creator_snapshots")
        conn.execute("CREATE TABLE creator_snapshots ("
                     "id TEXT PRIMARY KEY, payload TEXT)")
        conn.commit()
        conn.close()

        st2 = Store(self.db)
        await st2.start()
        try:
            cols = {r[1] for r in st2._conn.execute(
                "PRAGMA table_info(creator_snapshots)").fetchall()}
            for name in ("owner_id", "account_id", "sec_uid", "nickname",
                         "created_at", "max_items", "metrics"):
                self.assertIn(name, cols)
            # 索引在迁移之后补上
            idx = {r[0] for r in st2._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND name LIKE 'ix_creator_snap%'").fetchall()}
            self.assertTrue(idx)
        finally:
            await st2.close()

    async def test_save_and_get_roundtrip(self):
        row = await self.st.creator_snapshot_save(
            "tenant-a", account_id="acct-1", sec_uid=SEC_UID,
            nickname="碎米", max_items=50,
            payload={"profile": {"nickname": "碎米"}, "posts": []},
            metrics={"followers": 1000})
        self.assertTrue(row["id"].startswith("cs_"))
        got = self.st.creator_snapshot_get("tenant-a", row["id"])
        self.assertIsNotNone(got)
        self.assertEqual(got["sec_uid"], SEC_UID)
        self.assertEqual(got["nickname"], "碎米")
        self.assertEqual(got["payload"]["profile"]["nickname"], "碎米")
        self.assertEqual(got["metrics"]["followers"], 1000)

    async def test_owner_isolation_on_list_get_delete(self):
        a = await self.st.creator_snapshot_save("tenant-a", sec_uid=SEC_UID,
                                                 payload={}, metrics={})
        b = await self.st.creator_snapshot_save("tenant-b", sec_uid=SEC_UID,
                                                 payload={}, metrics={})
        # 列表: 只见本人
        rows = self.st.creator_snapshots_list("tenant-a")
        self.assertEqual([r["id"] for r in rows], [a["id"]])
        # 详情: 别人的不可见
        self.assertIsNone(self.st.creator_snapshot_get("tenant-b", a["id"]))
        # 删除: 删不到别人的
        self.assertFalse(await self.st.creator_snapshot_delete("tenant-b", a["id"]))
        self.assertIsNotNone(self.st.creator_snapshot_get("tenant-a", a["id"]))
        self.assertTrue(await self.st.creator_snapshot_delete("tenant-a", a["id"]))
        self.assertIsNone(self.st.creator_snapshot_get("tenant-a", a["id"]))
        self.assertIsNotNone(self.st.creator_snapshot_get("tenant-b", b["id"]))

    async def test_list_pagination_and_sec_uid_filter(self):
        for i in range(5):
            await self.st.creator_snapshot_save(
                "tenant-a", sec_uid=SEC_UID if i % 2 == 0 else OTHER_SEC_UID,
                payload={"i": i}, metrics={})
        page1 = self.st.creator_snapshots_list("tenant-a", limit=2, offset=0)
        page2 = self.st.creator_snapshots_list("tenant-a", limit=2, offset=2)
        self.assertEqual(len(page1), 2)
        self.assertEqual(len(page2), 2)
        ids1 = {r["id"] for r in page1}
        ids2 = {r["id"] for r in page2}
        self.assertFalse(ids1 & ids2)
        only = self.st.creator_snapshots_list("tenant-a", sec_uid=SEC_UID)
        self.assertEqual(len(only), 3)
        self.assertEqual(self.st.creator_snapshots_count("tenant-a"), 5)
        self.assertEqual(
            self.st.creator_snapshots_count("tenant-a", sec_uid=SEC_UID), 3)

    async def test_tenant_scope_filters_by_owner_only(self):
        """租户改写器只按 owner_id 过滤 —— 租户名下没账号也看得到自己的快照。

        creator_snapshots 的 account_id 只是溯源信息, 若按它过滤, 属主
        自己的数据会被整片隐藏 (fail-closed 变成"自己看不到自己的数据")。
        """
        await self.st.creator_snapshot_save("tenant-a", sec_uid=SEC_UID,
                                             payload={}, metrics={})
        await self.st.creator_snapshot_save("tenant-b", sec_uid=SEC_UID,
                                             payload={}, metrics={})
        self.st.set_tenant_scope(TenantScope(account_ids=(),
                                              owner_id="tenant-a",
                                              is_admin=False))
        rows = self.st.query(
            "SELECT id, owner_id FROM creator_snapshots ORDER BY owner_id")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["owner_id"], "tenant-a")

    async def test_empty_owner_is_rejected_fail_closed(self):
        with self.assertRaises(ValueError):
            await self.st.creator_snapshot_save("", sec_uid=SEC_UID,
                                                payload={}, metrics={})
        self.assertEqual(self.st.creator_snapshots_list(""), [])
        self.assertEqual(self.st.creator_snapshots_count(""), 0)


class ScrubTest(unittest.TestCase):
    """落库口径: 白名单 + 敏感键黑名单。"""

    def test_profile_scrub_drops_sensitive_keys(self):
        out = ci._clean_profile(PROFILE)
        self.assertEqual(out.get("nickname"), "碎米")
        self.assertEqual(out.get("follower_count"), 1000)
        for bad in ("cookie", "sessionid", "authorization", "raw"):
            self.assertNotIn(bad, out)
        blob = json.dumps(out, ensure_ascii=False)
        for leak in ("LEAKED-COOKIE", "LEAKED-SESSION", "LEAKED-TOKEN",
                     "RAW-UPSTREAM"):
            self.assertNotIn(leak, blob)

    def test_posts_scrub_drops_sensitive_keys(self):
        posts = ci._clean_posts(POSTS)
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0]["aweme_id"], "aw1")
        for bad in ("cookie", "authorization", "raw_response"):
            self.assertNotIn(bad, posts[0])
        blob = json.dumps(posts, ensure_ascii=False)
        self.assertNotIn("LEAKED-POST-COOKIE", blob)
        self.assertNotIn("LEAKED-POST-TOKEN", blob)

    def test_scrub_is_recursive_and_case_insensitive(self):
        out = ci._scrub({"Authorization": "x", "nested": {"Cookie": "y",
                                                          "ok": 1}})
        self.assertEqual(out, {"nested": {"ok": 1}})

    def test_metrics_derived_from_clean_payload(self):
        m = ci._compute_metrics(ci._clean_profile(PROFILE),
                                ci._clean_posts(POSTS))
        self.assertEqual(m["followers"], 1000)
        self.assertEqual(m["post_count"], 2)
        self.assertEqual(m["content_mix"]["video_count"], 1)
        self.assertEqual(m["content_mix"]["image_count"], 1)


class RouteLayerTest(unittest.IsolatedAsyncioTestCase):
    """端点层: 租户隔离 + fail-closed (全部直调, 不联网)。"""

    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-creator-route-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()
        self._old_store = api_mod._store
        api_mod._store = lambda: self.st
        self.addCleanup(setattr, api_mod, "_store", self._old_store)

        # 会员权限校验走 user_auth 的真实用户库 —— 指向临时库, 建一个
        # VIP1 用户 (batch_scrape 需要 VIP1+), 离线且不碰仓库里的用户库。
        self._old_db = user_auth.DB_PATH
        user_auth.DB_PATH = Path(self.dir) / "users.db"
        self.addCleanup(setattr, user_auth, "DB_PATH", self._old_db)
        self._old_pwd = os.environ.get("DY_ADMIN_INITIAL_PASSWORD")
        os.environ["DY_ADMIN_INITIAL_PASSWORD"] = "offline-test-password"
        self.addCleanup(self._restore_env)
        user_auth.init_user_db()
        u = user_auth.create_user("creator_tester", "pass123456",
                                   vip_level=1)
        self.user_id = str(u.get("id") or "")
        # 另一个真实租户 (同样 VIP1) —— 用来验证跨租户隔离。
        # 必须是库里真实存在的用户: 会员特权校验先于归属校验,
        # 虚构的 owner_id 会在 _require_feature 阶段就被拒 (403)。
        u2 = user_auth.create_user("creator_other", "pass123456",
                                    vip_level=1)
        self.other_user_id = str(u2.get("id") or "")

        self._cv = current_user_var.set(
            {"id": self.user_id, "username": "creator_tester",
             "role": "user", "status": "active"})
        self.addCleanup(current_user_var.reset, self._cv)
        self.req = None

    def _restore_env(self):
        if self._old_pwd is None:
            os.environ.pop("DY_ADMIN_INITIAL_PASSWORD", None)
        else:
            os.environ["DY_ADMIN_INITIAL_PASSWORD"] = self._old_pwd

    async def asyncTearDown(self):
        await self.st.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def _as_tenant(self, tenant_id):
        current_user_var.set({"id": tenant_id, "username": tenant_id,
                               "role": "user", "status": "active"})

    async def _persist(self, sec_uid=SEC_UID):
        body = ci.CreatorSnapshotPersist(
            sec_uid=sec_uid, nickname="碎米", max_items=50,
            profile=PROFILE, posts=POSTS)
        return await ci.persist_snapshot(body, self.req)

    async def test_persist_list_get_delete_roundtrip(self):
        saved = await self._persist()
        sid = saved["snapshot"]["id"]
        self.assertTrue(sid.startswith("cs_"))

        listed = ci.list_snapshots(self.req, sec_uid="", limit=20, offset=0)
        self.assertTrue(listed["ok"])
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["items"][0]["id"], sid)

        detail = ci.get_snapshot(sid, self.req)
        self.assertTrue(detail["ok"])
        self.assertEqual(detail["snapshot"]["sec_uid"], SEC_UID)
        self.assertEqual(detail["snapshot"]["payload"]["total"], 2)
        self.assertEqual(detail["snapshot"]["metrics"]["followers"], 1000)

        deleted = await ci.delete_snapshot(sid, self.req)
        self.assertTrue(deleted["ok"])
        with self.assertRaises(HTTPException) as ctx:
            ci.get_snapshot(sid, self.req)
        self.assertEqual(ctx.exception.status_code, 404)

    async def test_persisted_payload_has_no_sensitive_fields(self):
        saved = await self._persist()
        sid = saved["snapshot"]["id"]
        row = self.st.creator_snapshot_get(self.user_id, sid)
        blob = json.dumps(row, ensure_ascii=False)
        for leak in ("LEAKED-COOKIE", "LEAKED-SESSION", "LEAKED-TOKEN",
                     "RAW-UPSTREAM", "LEAKED-POST-COOKIE",
                     "LEAKED-POST-TOKEN"):
            self.assertNotIn(leak, blob)
        self.assertNotIn("cookie", blob.lower())

    async def test_list_filters_by_sec_uid(self):
        await self._persist(SEC_UID)
        await self._persist(OTHER_SEC_UID)
        listed = ci.list_snapshots(self.req, sec_uid=SEC_UID, limit=20,
                                   offset=0)
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["items"][0]["sec_uid"], SEC_UID)

    async def test_other_tenant_cannot_read_or_delete(self):
        saved = await self._persist()
        sid = saved["snapshot"]["id"]
        self._as_tenant(self.other_user_id)
        try:
            listed = ci.list_snapshots(self.req, sec_uid="", limit=20,
                                       offset=0)
            self.assertEqual(listed["total"], 0)
            self.assertEqual(listed["items"], [])
            with self.assertRaises(HTTPException) as ctx:
                ci.get_snapshot(sid, self.req)
            self.assertEqual(ctx.exception.status_code, 404)
            with self.assertRaises(HTTPException) as ctx:
                await ci.delete_snapshot(sid, self.req)
            self.assertEqual(ctx.exception.status_code, 404)
        finally:
            self._as_tenant(self.user_id)
        # 原租户的数据仍在
        self.assertIsNotNone(self.st.creator_snapshot_get(self.user_id, sid))

    async def test_anonymous_is_fail_closed_401(self):
        current_user_var.set(None)
        try:
            with self.assertRaises(HTTPException) as ctx:
                await self._persist()
            self.assertEqual(ctx.exception.status_code, 401)
            with self.assertRaises(HTTPException) as ctx:
                ci.list_snapshots(self.req, sec_uid="", limit=20, offset=0)
            self.assertEqual(ctx.exception.status_code, 401)
        finally:
            self._as_tenant(self.user_id)

    async def test_feature_gate_is_enforced(self):
        """无对应会员特权 -> 403 (路由必须走 _require_feature)。"""
        calls = []

        def _deny(feature, request=None, **kwargs):
            calls.append(feature)
            raise HTTPException(status_code=403, detail="功能未开放")

        old = api_mod._require_feature
        api_mod._require_feature = _deny
        try:
            with self.assertRaises(HTTPException) as ctx:
                await self._persist()
            self.assertEqual(ctx.exception.status_code, 403)
            self.assertTrue(calls)
            with self.assertRaises(HTTPException) as ctx:
                ci.list_snapshots(self.req, sec_uid="", limit=20, offset=0)
            self.assertEqual(ctx.exception.status_code, 403)
            with self.assertRaises(HTTPException) as ctx:
                ci.get_snapshot("cs_whatever", self.req)
            self.assertEqual(ctx.exception.status_code, 403)
            with self.assertRaises(HTTPException) as ctx:
                await ci.delete_snapshot("cs_whatever", self.req)
            self.assertEqual(ctx.exception.status_code, 403)
        finally:
            api_mod._require_feature = old


if __name__ == "__main__":
    unittest.main()
