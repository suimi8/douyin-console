# -*- coding: utf-8 -*-
"""Phase 2 回归测试: SQLite 多平台列幂等迁移、资料库平台+租户双维隔离、SaaS 认证路由解耦。"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from typing import Dict, Set, Tuple

from console import api as api_mod
from console.routes import auth as auth_routes_mod
from console.routes import saas_auth as saas_auth_mod
from console.store import (
    Store,
    TenantScope,
    _PLATFORM_INDEX_TABLES,
    _PLATFORM_MIGRATE_TABLES,
)


# 17 张旧版表结构（刻意不含 platform 列），用于模拟存量老库升级
_LEGACY_17_TABLES_SQL = """
CREATE TABLE cursors (
    account_id TEXT NOT NULL DEFAULT '',
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (account_id, key)
);
CREATE TABLE collection_tasks (
    task_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    account_id TEXT,
    state TEXT NOT NULL,
    error TEXT,
    stats TEXT,
    started_at REAL,
    updated_at REAL NOT NULL
);
CREATE TABLE user_profiles (
    user_id TEXT NOT NULL,
    collected_at REAL NOT NULL,
    sec_uid TEXT,
    nickname TEXT,
    signature TEXT,
    aweme_count INTEGER,
    follower_count INTEGER,
    following_count INTEGER,
    total_favorited INTEGER,
    ip_location TEXT,
    raw TEXT,
    owner_id TEXT,
    PRIMARY KEY (user_id, collected_at)
);
CREATE TABLE library_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    title TEXT,
    payload TEXT NOT NULL,
    source TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    owner_id TEXT,
    UNIQUE(owner_id, kind, item_id)
);
CREATE TABLE user_batch_tasks (
    task_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL,
    sec_uid TEXT,
    nickname TEXT,
    display_id TEXT,
    state TEXT NOT NULL,
    posts_state TEXT,
    fav_state TEXT,
    mix_state TEXT,
    posts_count INTEGER,
    fav_count INTEGER,
    mix_count INTEGER,
    posts_claimed INTEGER,
    posts_diff TEXT,
    posts_limit_hit INTEGER NOT NULL DEFAULT 0,
    over_claimed INTEGER NOT NULL DEFAULT 0,
    mix_truncated INTEGER NOT NULL DEFAULT 0,
    err_posts TEXT,
    err_fav TEXT,
    err_mix TEXT,
    err TEXT,
    started_at REAL NOT NULL,
    finished_at REAL,
    elapsed_ms INTEGER,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE user_batch_results (
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    created_at REAL NOT NULL,
    owner_id TEXT,
    PRIMARY KEY (task_id, kind, item_id)
);
CREATE TABLE my_content (
    account_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    title TEXT,
    payload TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (account_id, kind, item_id)
);
CREATE TABLE ai_reports (
    id TEXT PRIMARY KEY,
    task TEXT NOT NULL,
    room_id TEXT,
    account_id TEXT,
    output_format TEXT NOT NULL,
    model TEXT,
    provider TEXT,
    summary TEXT,
    rendered TEXT,
    payload TEXT,
    elapsed_ms INTEGER,
    created_at REAL NOT NULL
);
CREATE TABLE im_conversations (
    account_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    peer_uid TEXT,
    peer_sec_uid TEXT,
    conversation_short_id INTEGER,
    conv_type INTEGER,
    ext TEXT,
    create_time REAL,
    update_time REAL,
    synced_at REAL NOT NULL,
    nickname TEXT,
    avatar TEXT,
    profile_at REAL,
    pinned INTEGER NOT NULL DEFAULT 0,
    pinned_at REAL,
    muted INTEGER,
    favorite INTEGER,
    PRIMARY KEY (account_id, conversation_id)
);
CREATE TABLE im_messages (
    account_id TEXT NOT NULL,
    server_message_id TEXT NOT NULL,
    conversation_id TEXT,
    conversation_short_id INTEGER,
    message_type INTEGER,
    sender_uid TEXT,
    sec_sender TEXT,
    content TEXT,
    ext TEXT,
    create_time REAL,
    msg_version INTEGER,
    status INTEGER,
    synced_at REAL NOT NULL,
    PRIMARY KEY (account_id, server_message_id)
);
CREATE TABLE im_auto_replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    conversation_id TEXT,
    peer_uid TEXT,
    in_message_id TEXT,
    in_text TEXT,
    out_text TEXT,
    status TEXT NOT NULL,
    reason TEXT,
    model TEXT,
    error TEXT,
    created_at REAL NOT NULL,
    sent_at REAL,
    resolved_at REAL,
    resolved_by TEXT
);
CREATE TABLE im_reply_log (
    account_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    msg_id TEXT NOT NULL,
    in_create_time REAL,
    engine TEXT,
    text_hash TEXT,
    status TEXT NOT NULL,
    sent_at REAL,
    created_at REAL NOT NULL,
    PRIMARY KEY (account_id, conversation_id, msg_id)
);
CREATE TABLE followed_anchors (
    account_id TEXT NOT NULL,
    anchor_id TEXT NOT NULL,
    nickname TEXT,
    avatar TEXT,
    web_rid TEXT,
    room_id TEXT,
    auto_record INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    live_status INTEGER,
    last_check REAL,
    last_live_at REAL,
    last_error TEXT,
    created_at REAL NOT NULL,
    PRIMARY KEY (account_id, anchor_id)
);
CREATE TABLE anchor_live_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    anchor_id TEXT NOT NULL,
    nickname TEXT,
    room_id TEXT,
    started_at REAL NOT NULL,
    ended_at REAL,
    duration_s REAL,
    recorded INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE recording_library (
    account_id TEXT NOT NULL,
    anchor_id TEXT NOT NULL,
    nickname TEXT,
    room_id TEXT,
    web_rid TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    PRIMARY KEY (account_id, anchor_id)
);
CREATE TABLE lead_campaigns (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL DEFAULT '',
    account_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    industry TEXT NOT NULL DEFAULT 'ride_hailing',
    status TEXT NOT NULL DEFAULT 'active',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE lead_captures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL DEFAULT '',
    account_id TEXT NOT NULL DEFAULT '',
    campaign_id TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT 'video_search',
    aweme_id TEXT NOT NULL DEFAULT '',
    cid TEXT NOT NULL DEFAULT '',
    comment_id TEXT NOT NULL DEFAULT '',
    peer_uid TEXT DEFAULT '',
    peer_sec_uid TEXT DEFAULT '',
    comment_text TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL DEFAULT 0,
    reply_status TEXT NOT NULL DEFAULT 'new',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(campaign_id, comment_id)
);
"""


def _route_signatures(router) -> Set[Tuple[str, str]]:
    sigs: Set[Tuple[str, str]] = set()
    for r in getattr(router, "routes", ()):
        path = getattr(r, "path", None)
        methods = getattr(r, "methods", None) or set()
        if not path:
            continue
        for m in methods:
            if m in ("HEAD", "OPTIONS"):
                continue
            sigs.add((m.upper(), path))
    return sigs


class TestPlatformDimensionMigration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="dy-phase2-mig-")
        self.db_path = os.path.join(self.tmp.name, "legacy.db")

    async def asyncTearDown(self) -> None:
        self.tmp.cleanup()

    def _build_legacy_db(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.executescript(_LEGACY_17_TABLES_SQL)
            conn.execute(
                "INSERT INTO library_items(kind,item_id,title,payload,source,created_at,updated_at,owner_id) "
                "VALUES('video','legacy-aw-1','老视频','{\"k\":1}','parse',100.0,100.0,'tenant-legacy')"
            )
            conn.execute(
                "INSERT INTO ai_reports(id,task,room_id,account_id,output_format,summary,created_at) "
                "VALUES('rep-1','daily_summary','room-1','acct-1','markdown','old report',100.0)"
            )
            conn.execute(
                "INSERT INTO im_conversations(account_id,conversation_id,peer_uid,synced_at) "
                "VALUES('acct-1','conv-1','peer-1',100.0)"
            )
            conn.execute(
                "INSERT INTO cursors(account_id,key,value,updated_at) "
                "VALUES('acct-1','cursor-1','{}',100.0)"
            )
            conn.execute(
                "INSERT INTO user_batch_tasks(task_id,batch_id,account_id,target,state,started_at,created_at,updated_at) "
                "VALUES('ub-1','b-1','acct-1','t-1','done',100.0,100.0,100.0)"
            )
            conn.execute(
                "INSERT INTO lead_campaigns(id,owner_id,account_id,name,created_at,updated_at) "
                "VALUES('lc-1','tenant-legacy','acct-1','老线索计划',100.0,100.0)"
            )
            conn.commit()
        finally:
            conn.close()

    async def test_legacy_db_migration_adds_platform_preserves_rows_and_is_idempotent(self) -> None:
        self._build_legacy_db()

        # 迁移前确认 17 张表全部没有 platform 列
        raw = sqlite3.connect(self.db_path)
        try:
            for tbl in _PLATFORM_MIGRATE_TABLES:
                cols = {r[1] for r in raw.execute(f"PRAGMA table_info({tbl})").fetchall()}
                self.assertNotIn("platform", cols, f"legacy {tbl} should not have platform yet")
        finally:
            raw.close()

        st = Store(self.db_path)
        await st.start()
        try:
            # 1) 17 张表全部具备 platform TEXT NOT NULL DEFAULT 'douyin'，且 _cols_of 感知到新列
            self.assertEqual(len(_PLATFORM_MIGRATE_TABLES), 17)
            for tbl in _PLATFORM_MIGRATE_TABLES:
                info = st.query(f"PRAGMA table_info({tbl})")
                by_name: Dict[str, dict] = {str(r["name"]): r for r in info}
                self.assertIn("platform", by_name, f"{tbl} missing platform column")
                col = by_name["platform"]
                self.assertEqual(str(col["type"]).upper(), "TEXT")
                self.assertEqual(int(col["notnull"]), 1)
                self.assertEqual(str(col["dflt_value"]).strip("'\""), "douyin")
                self.assertIn("platform", st._cols_of(tbl))

            # 2) 5 张核心表索引已建好
            self.assertEqual(len(_PLATFORM_INDEX_TABLES), 5)
            idx_names = {
                r["name"]
                for r in st.query("SELECT name FROM sqlite_master WHERE type='index'")
            }
            for tbl in _PLATFORM_INDEX_TABLES:
                self.assertIn(f"ix_{tbl}_platform", idx_names)

            # 3) 所有存量历史行均完好保留且默认 platform='douyin'
            lib = st.query_one("SELECT item_id, title, owner_id, platform FROM library_items WHERE item_id='legacy-aw-1'")
            self.assertIsNotNone(lib)
            self.assertEqual(lib["platform"], "douyin")
            self.assertEqual(lib["title"], "老视频")
            self.assertEqual(lib["owner_id"], "tenant-legacy")

            rep = st.query_one("SELECT id, platform FROM ai_reports WHERE id='rep-1'")
            self.assertEqual(rep["platform"], "douyin")

            conv = st.query_one("SELECT conversation_id, platform FROM im_conversations WHERE conversation_id='conv-1'")
            self.assertEqual(conv["platform"], "douyin")

            cur = st.query_one("SELECT key, platform FROM cursors WHERE key='cursor-1'")
            self.assertEqual(cur["platform"], "douyin")

            ubt = st.query_one("SELECT task_id, platform FROM user_batch_tasks WHERE task_id='ub-1'")
            self.assertEqual(ubt["platform"], "douyin")

            lc = st.query_one("SELECT id, platform FROM lead_campaigns WHERE id='lc-1'")
            self.assertEqual(lc["platform"], "douyin")

            # 4) 模拟 _cols_cache 过期并第二次调用 Store.start() —— 幂等无错且刷新缓存
            st._cols_cache["library_items"] = frozenset({"id", "kind"})
            await st.start()
            self.assertIn("platform", st._cols_of("library_items"))
            self.assertEqual(
                st.query_one("SELECT COUNT(*) c FROM library_items")["c"],
                1,
            )
        finally:
            await st.close()

        # 5) 关闭后重新打开再次 start() —— 二次启动仍为干净 no-op
        st2 = Store(self.db_path)
        await st2.start()
        try:
            lib2 = st2.query_one("SELECT item_id, platform FROM library_items WHERE item_id='legacy-aw-1'")
            self.assertEqual(lib2["platform"], "douyin")
        finally:
            await st2.close()


class TestLibraryPlatformAndTenantIsolation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="dy-phase2-lib-")
        self.st = Store(os.path.join(self.tmp.name, "console.db"))
        await self.st.start()

    async def asyncTearDown(self) -> None:
        self.st.clear_tenant_scope()
        await self.st.close()
        self.tmp.cleanup()

    async def test_library_platform_filter_without_tenant_scope(self) -> None:
        self.st.clear_tenant_scope()
        # 兼容旧位置参数调用（不传 platform -> 默认 douyin）
        self.st.library_upsert_sync("video", "dy-1", "抖音视频1", {"v": 1}, "parse")
        self.st.library_upsert_sync(
            "image_text", "xhs-1", "小红书笔记1", {"v": 2}, "parse", platform="xiaohongshu"
        )
        await self.st.library_upsert(
            "video", "bili-1", "B站视频1", {"v": 3}, "parse", platform="bilibili"
        )
        await self.st.flush()

        xhs_rows = self.st.library_list(platform="xiaohongshu")
        self.assertEqual([r["item_id"] for r in xhs_rows], ["xhs-1"])
        self.assertEqual(xhs_rows[0]["platform"], "xiaohongshu")

        dy_rows = self.st.library_list(platform="douyin")
        self.assertEqual([r["item_id"] for r in dy_rows], ["dy-1"])
        self.assertEqual(dy_rows[0]["platform"], "douyin")

        bili_rows = self.st.library_list(platform="bilibili")
        self.assertEqual([r["item_id"] for r in bili_rows], ["bili-1"])
        self.assertEqual(bili_rows[0]["platform"], "bilibili")

        all_none = self.st.library_list(platform=None)
        self.assertEqual({r["item_id"] for r in all_none}, {"dy-1", "xhs-1", "bili-1"})
        self.assertEqual(
            {r["item_id"]: r["platform"] for r in all_none},
            {"dy-1": "douyin", "xhs-1": "xiaohongshu", "bili-1": "bilibili"},
        )

        all_kw = self.st.library_list(platform="all")
        self.assertEqual({r["item_id"] for r in all_kw}, {"dy-1", "xhs-1", "bili-1"})

        self.assertEqual(self.st.library_count(platform="xiaohongshu"), 1)
        self.assertEqual(self.st.library_count(platform="douyin"), 1)
        self.assertEqual(self.st.library_count(platform=None), 3)

    async def test_library_platform_and_tenant_scope_combined(self) -> None:
        # 租户 A 写入抖音 + 小红书
        self.st.set_tenant_scope(TenantScope(account_ids=("acct-a",), owner_id="tenant-a", is_admin=False))
        self.st.library_upsert_sync("video", "shared-id-1", "A抖音", {"owner": "a"}, "parse", platform="douyin")
        self.st.library_upsert_sync("image_text", "shared-id-2", "A小红书", {"owner": "a"}, "parse", platform="xiaohongshu")

        # 租户 B 写入相同 item_id 的抖音 + 小红书
        self.st.set_tenant_scope(TenantScope(account_ids=("acct-b",), owner_id="tenant-b", is_admin=False))
        self.st.library_upsert_sync("video", "shared-id-1", "B抖音", {"owner": "b"}, "parse", platform="douyin")
        self.st.library_upsert_sync("image_text", "shared-id-2", "B小红书", {"owner": "b"}, "parse", platform="xiaohongshu")

        # 租户 A 视角：只能看到 A 的行，且按 platform 精确隔离
        self.st.set_tenant_scope(TenantScope(account_ids=("acct-a",), owner_id="tenant-a", is_admin=False))
        a_xhs = self.st.library_list(platform="xiaohongshu")
        self.assertEqual([(r["title"], r["platform"], r["owner_id"]) for r in a_xhs], [("A小红书", "xiaohongshu", "tenant-a")])
        a_dy = self.st.library_list(platform="douyin")
        self.assertEqual([(r["title"], r["platform"], r["owner_id"]) for r in a_dy], [("A抖音", "douyin", "tenant-a")])
        a_all = self.st.library_list(platform=None)
        self.assertEqual({r["title"] for r in a_all}, {"A抖音", "A小红书"})
        self.assertEqual(self.st.library_count(platform="xiaohongshu"), 1)

        # 租户 B 视角：只能看到 B 的行
        self.st.set_tenant_scope(TenantScope(account_ids=("acct-b",), owner_id="tenant-b", is_admin=False))
        b_xhs = self.st.library_list(platform="xiaohongshu")
        self.assertEqual([(r["title"], r["platform"], r["owner_id"]) for r in b_xhs], [("B小红书", "xiaohongshu", "tenant-b")])
        b_dy = self.st.library_list(platform="douyin")
        self.assertEqual([(r["title"], r["platform"], r["owner_id"]) for r in b_dy], [("B抖音", "douyin", "tenant-b")])

        # 无身份 fail-closed：返回空集
        self.st.set_tenant_scope(TenantScope(account_ids=(), owner_id="", is_admin=False))
        self.assertEqual(self.st.library_list(platform="xiaohongshu"), [])
        self.assertEqual(self.st.library_list(platform=None), [])

        # 管理员视角：跨租户看全量，同时仍支持 platform 过滤
        self.st.set_tenant_scope(TenantScope(account_ids=(), owner_id="admin", is_admin=True))
        adm_xhs = self.st.library_list(platform="xiaohongshu")
        self.assertEqual({r["title"] for r in adm_xhs}, {"A小红书", "B小红书"})
        adm_all = self.st.library_list(platform=None)
        self.assertEqual({r["title"] for r in adm_all}, {"A抖音", "A小红书", "B抖音", "B小红书"})


class TestSaasAuthRouteDecoupling(unittest.TestCase):
    _EXPECTED_SAAS_ROUTES: Set[Tuple[str, str]] = {
        ("POST", "/api/auth/login"),
        ("POST", "/api/auth/register"),
        ("GET", "/api/auth/me"),
        ("POST", "/api/auth/change_password"),
        ("GET", "/api/auth/status"),
        ("GET", "/api/user/vip"),
        ("GET", "/api/admin/users"),
        ("POST", "/api/admin/users"),
        ("PATCH", "/api/admin/users/{user_id}"),
        ("DELETE", "/api/admin/users/{user_id}"),
        ("PATCH", "/api/admin/users/{user_id}/vip"),
        ("POST", "/api/admin/users/batch_vip"),
        ("POST", "/api/admin/users/batch_status"),
        ("POST", "/api/admin/users/batch_reset_quota"),
    }

    def test_saas_auth_router_exposes_all_14_core_routes_cleanly(self) -> None:
        saas_sigs = _route_signatures(saas_auth_mod.router)
        self.assertEqual(len(self._EXPECTED_SAAS_ROUTES), 14)
        self.assertEqual(saas_sigs, self._EXPECTED_SAAS_ROUTES)
        self.assertEqual(len(saas_auth_mod.router.routes), 14)

    def test_auth_router_and_api_app_still_include_all_saas_routes(self) -> None:
        auth_sigs = _route_signatures(auth_routes_mod.router)
        self.assertTrue(
            self._EXPECTED_SAAS_ROUTES.issubset(auth_sigs),
            f"missing routes in auth.router: {self._EXPECTED_SAAS_ROUTES - auth_sigs}",
        )
        # 抖音侧路由仍保留在 console.routes.auth.router 中
        self.assertIn(("POST", "/api/auth/qr/start"), auth_sigs)
        self.assertIn(("POST", "/api/auth/pc/probe"), auth_sigs)

        # FastAPI 主应用也完整挂载了 14 条 SaaS 核心路由
        app_sigs = _route_signatures(api_mod.app.router)
        self.assertTrue(
            self._EXPECTED_SAAS_ROUTES.issubset(app_sigs),
            f"missing routes in api.app: {self._EXPECTED_SAAS_ROUTES - app_sigs}",
        )

    def test_reexports_preserved_on_auth_and_api_modules(self) -> None:
        moved_symbols = [
            "AuthLoginIn",
            "AuthRegisterIn",
            "ChangePasswordIn",
            "AdminCreateUserIn",
            "AdminUpdateUserIn",
            "AdminUpdateUserVipIn",
            "AdminBatchUserVipIn",
            "AdminBatchUserStatusIn",
            "AdminBatchResetQuotaIn",
            "auth_login",
            "auth_register",
            "auth_me",
            "auth_change_password",
            "auth_status",
            "admin_list_users",
            "admin_create_user",
            "admin_update_user",
            "admin_delete_user",
            "get_user_vip_api",
            "admin_set_user_vip_api",
            "admin_batch_set_user_vip_api",
            "admin_batch_set_user_status_api",
            "admin_batch_reset_quota_api",
        ]
        for sym in moved_symbols:
            self.assertIn(sym, saas_auth_mod.__all__)
            self.assertIn(sym, auth_routes_mod.__all__)
            target = getattr(saas_auth_mod, sym)
            self.assertIs(getattr(auth_routes_mod, sym), target)
            self.assertIs(getattr(api_mod, sym), target)


if __name__ == "__main__":
    unittest.main()
