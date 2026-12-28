# -*- coding: utf-8 -*-
"""绝对多租户隔离与防越权回归测试。

覆盖核心场景 (复现并根治 suimi 看到 admin 账号 1b9ac1a68e1b 触发 HTTP 403 问题):
  1. AccountStore.list / AccountStore.default fail-closed:
     - 非 admin 且 owner_id="" 时返回 [] / None (绝不回退 admin 默认账号)
  2. client_for() 区分真实后台协程 (current_user_var=None 且不在 HTTP 中) 与匿名 HTTP 请求:
     - 匿名 HTTP 必须抛 PermissionError，绝不拿 admin 账号
     - 非 admin 传他人 account_id 必须抛 PermissionError
     - 非 admin 且无账号时抛 RuntimeError，绝不借用他人账号
  3. TokenAuthMiddleware 中间件级统一账号属主校验:
     - 路径 /api/accounts/{other_id}/... 无论是否显式检查都返回 HTTP 403 (ACCOUNT_FORBIDDEN)
     - 查询串 ?account_id={other_id} 返回 HTTP 403
     - 未登录游客带 ?account_id=... 访问公开状态端点返回 HTTP 403 (AUTH_REQUIRED)
     - 未登录游客访问公开路径时 in_http_request_var=True 且 current_user_var 保持 None
  4. Store 资料库删除/清空租户隔离:
     - library_delete / library_delete_many / library_clear 严格按 owner_id 过滤
     - 租户 B 无法删除或清空 admin / 租户 A 的资料库记录
  5. HTTP API 端到端全链路测试 (admin / suimi(0账号) / bob(自有账号) / guest):
     - GET /api/accounts: suimi 拿到 [] & default_id=None，不暴露 store_path/mstoken
     - GET /api/accounts/fingerprints: suimi 拿到 []，bob 只拿到自己的指纹
     - GET /api/accounts/{admin_acct}/tasks|material|POST fingerprint|im_check|im_session_diag: suimi 全部 403
     - GET /api/me/identity?account_id={admin_acct}: suimi 403
     - GET /api/user/batch/tasks: suimi 拿到 []，传 admin_acct 返回 403
     - GET /api/alerts/status & /api/alerts/recent & /api/ai/stats: guest 拿到空壳不泄密，suimi 不泄露 admin 记录
     - GET /api/ai/reports & /api/ai/reports/{id} & DELETE /api/ai/reports/{id}: 跨租户不可见且 403
     - DELETE /api/library/{admin_rid} & POST /api/library/clear: suimi 无法删 admin 记录
     - POST /api/comment_ai/recognize_video & /api/ai/analyze 带他人 body.account_id: 返回 403
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from types import SimpleNamespace
from typing import Any, List

import pytest
from starlette.testclient import TestClient

from console import accounts as acc_mod
from console import api as api_mod
from console import auth as auth_mod
from console import user_auth as user_auth_mod
from console.accounts import AccountStore, client_for
from console.auth import (
    ANONYMOUS_USER,
    TokenAuthMiddleware,
    current_user_var,
    in_http_request_var,
)
from console.store import Store, TenantScope


_ADMIN_USER = {
    "id": "admin",
    "username": "admin",
    "role": "admin",
    "vip_level": 3,
    "status": "active",
}
_SUIMI_USER = {
    "id": "user-suimi-001",
    "username": "suimi",
    "role": "user",
    "vip_level": 3,
    "status": "active",
    "quota_daily_limit": 1000,
    "quota_daily_used": 0,
}
_BOB_USER = {
    "id": "user-bob-002",
    "username": "bob",
    "role": "user",
    "vip_level": 3,
    "status": "active",
    "quota_daily_limit": 1000,
    "quota_daily_used": 0,
}


def _seed_accounts(st: AccountStore) -> None:
    st.add(
        label="扫码-admin",
        cookies={"sessionid": "sess_1b9ac1a68e1b", "ttwid": "ttwid_admin"},
        account_id="1b9ac1a68e1b",
        owner_id="admin",
    )
    st.add(
        label="扫码-bob",
        cookies={"sessionid": "sess_bob_acct_001", "ttwid": "ttwid_bob"},
        account_id="bob_acct_001",
        owner_id="user-bob-002",
    )
    st.set_default("1b9ac1a68e1b")


def _http_scope(path: str, query: str = "", token: str = "") -> dict:
    headers = [(b"host", b"testserver")]
    if token:
        headers.append((b"x-console-token", token.encode("utf-8")))
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "method": "GET",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query.encode("utf-8"),
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
        "scheme": "http",
        "state": {},
    }


def _run_asgi(app: Any, scope: dict) -> List[dict]:
    msgs: List[dict] = []

    async def send(msg: dict) -> None:
        msgs.append(msg)

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    asyncio.run(app(scope, receive, send))
    return msgs


# =====================================================================
# 1. AccountStore & client_for fail-closed 单元测试
# =====================================================================

class TestAccountStoreAndClientForFailClosed:
    def _build_store(self, tmp_path) -> AccountStore:
        st = AccountStore(str(tmp_path / "accounts.json"))
        _seed_accounts(st)
        return st

    def test_empty_owner_id_non_admin_never_sees_admin_accounts(self, tmp_path):
        st = self._build_store(tmp_path)
        assert st.list(owner_id="", is_admin=False) == []
        assert st.list(owner_id="   ", is_admin=False) == []
        assert st.default(owner_id="", is_admin=False) is None
        assert st.default(owner_id="   ", is_admin=False) is None
        # suimi (0 accounts) 必须为空，不能回退到 admin 默认账号
        assert st.list(owner_id="user-suimi-001", is_admin=False) == []
        assert st.default(owner_id="user-suimi-001", is_admin=False) is None
        # bob 只能看到自己的账号
        assert [a.account_id for a in st.list(owner_id="user-bob-002", is_admin=False)] == ["bob_acct_001"]
        assert st.default(owner_id="user-bob-002", is_admin=False).account_id == "bob_acct_001"
        # admin 看全量
        assert len(st.list(owner_id="admin", is_admin=True)) == 2
        assert st.default(owner_id="admin", is_admin=True).account_id == "1b9ac1a68e1b"

    def test_client_for_blocks_anonymous_http_and_cross_tenant(self, tmp_path, monkeypatch):
        st = self._build_store(tmp_path)
        monkeypatch.setattr(acc_mod, "store", lambda: st)
        monkeypatch.setattr(
            acc_mod.AccountClient,
            "build",
            classmethod(lambda cls, a, **kw: object()),
        )

        # 匿名 HTTP 请求 (in_http_request_var=True, current_user_var=None): 绝不允许调用任何托管账号
        h_tok = in_http_request_var.set(True)
        u_tok = current_user_var.set(None)
        try:
            with pytest.raises(PermissionError):
                client_for(None)
            with pytest.raises(PermissionError):
                client_for("1b9ac1a68e1b")
        finally:
            current_user_var.reset(u_tok)
            in_http_request_var.reset(h_tok)

        # 显式 ANONYMOUS_USER 同样拒绝
        u_tok = current_user_var.set(dict(ANONYMOUS_USER))
        try:
            with pytest.raises(PermissionError):
                client_for(None)
        finally:
            current_user_var.reset(u_tok)

        # suimi (0 账号): 传 admin 账号必须 PermissionError，不传必须 RuntimeError
        u_tok = current_user_var.set(dict(_SUIMI_USER))
        try:
            with pytest.raises(PermissionError):
                client_for("1b9ac1a68e1b")
            with pytest.raises(RuntimeError):
                client_for(None)
        finally:
            current_user_var.reset(u_tok)

        # bob: 传 admin 账号必须 PermissionError，传自己账号 OK
        u_tok = current_user_var.set(dict(_BOB_USER))
        try:
            with pytest.raises(PermissionError):
                client_for("1b9ac1a68e1b")
            _c, a = client_for("bob_acct_001")
            assert a.account_id == "bob_acct_001"
        finally:
            current_user_var.reset(u_tok)

        # 后台守护进程 (current_user_var=None 且不在 HTTP 请求链中): 兼容旧语义可拿到默认账号
        h_tok = in_http_request_var.set(False)
        u_tok = current_user_var.set(None)
        try:
            _c, a = client_for(None)
            assert a.account_id == "1b9ac1a68e1b"
        finally:
            current_user_var.reset(u_tok)
            in_http_request_var.reset(h_tok)


# =====================================================================
# 2. TokenAuthMiddleware 中间件统一 account_id 属主校验
# =====================================================================

class TestMiddlewareAccountScopeGuard:
    def test_middleware_blocks_cross_tenant_account_in_path_and_query(self, tmp_path, monkeypatch):
        st = AccountStore(str(tmp_path / "accounts.json"))
        _seed_accounts(st)
        monkeypatch.setattr(acc_mod, "store", lambda: st)
        monkeypatch.setattr(
            user_auth_mod,
            "verify_user_token",
            lambda t: dict(_SUIMI_USER) if t == "saas.tok_suimi" else None,
        )

        reached = []

        async def downstream(scope, receive, send):
            reached.append((
                scope["path"],
                auth_mod.current_user_var.get(),
                auth_mod.in_http_request_var.get(),
            ))
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b'{"ok":true}'})

        mw = TokenAuthMiddleware(downstream)

        # suimi 访问 admin 账号路径 -> 403 ACCOUNT_FORBIDDEN，且未进入下游 handler
        msgs = _run_asgi(mw, _http_scope("/api/accounts/1b9ac1a68e1b/tasks", token="saas.tok_suimi"))
        assert msgs[0]["status"] == 403
        body = json.loads(msgs[1]["body"].decode("utf-8"))
        assert body["code"] == "ACCOUNT_FORBIDDEN"
        assert reached == []

        # suimi 通过 query 传 admin 账号 -> 403 ACCOUNT_FORBIDDEN
        msgs = _run_asgi(mw, _http_scope("/api/me/identity", query="account_id=1b9ac1a68e1b", token="saas.tok_suimi"))
        assert msgs[0]["status"] == 403
        assert json.loads(msgs[1]["body"].decode("utf-8"))["code"] == "ACCOUNT_FORBIDDEN"
        assert reached == []

        # suimi 通过公开路径的 query 传 admin 账号 -> 403 ACCOUNT_FORBIDDEN
        msgs = _run_asgi(mw, _http_scope("/api/collector/status", query="account_id=1b9ac1a68e1b", token="saas.tok_suimi"))
        assert msgs[0]["status"] == 403
        assert reached == []

        # 匿名游客访问受保护状态端点 /api/collector/status -> 必须 401 拒绝（已移出公开白名单）
        msgs = _run_asgi(mw, _http_scope("/api/collector/status", query="account_id=1b9ac1a68e1b", token=""))
        assert msgs[0]["status"] == 401
        assert reached == []

        msgs = _run_asgi(mw, _http_scope("/api/collector/status", query="", token=""))
        assert msgs[0]["status"] == 401
        assert reached == []

        # 匿名游客访问公开路径 /api/features -> 200，current_user_var=None 且 in_http_request_var=True
        msgs = _run_asgi(mw, _http_scope("/api/features", query="", token=""))
        assert msgs[0]["status"] == 200
        assert len(reached) == 1
        assert reached[0][1] is None
        assert reached[0][2] is True

        # 非账号 ID 保留路由段 (/api/accounts/fingerprints) 不误拦截
        msgs = _run_asgi(mw, _http_scope("/api/accounts/fingerprints", token="saas.tok_suimi"))
        assert msgs[0]["status"] == 200


# =====================================================================
# 3. Store 资料库删除/清空严格按 owner_id 隔离
# =====================================================================

class TestStoreLibraryDeleteIsolation:
    def test_cross_tenant_delete_and_clear_blocked(self):
        async def _run():
            tmpdir = tempfile.mkdtemp(prefix="dy-lib-iso-")
            st = Store(os.path.join(tmpdir, "console.db"))
            await st.start()
            try:
                # admin 写入两条
                st.set_tenant_scope(TenantScope(account_ids=("1b9ac1a68e1b",), owner_id="admin", is_admin=True))
                st.library_upsert_sync("video", "aw-admin-1", "admin作品1", {"id": 1})
                st.library_upsert_sync("video", "aw-admin-2", "admin作品2", {"id": 2})
                admin_ids = {x["item_id"]: x["id"] for x in st.library_list()}
                r_admin_1 = admin_ids["aw-admin-1"]
                r_admin_2 = admin_ids["aw-admin-2"]

                # suimi 写入一条
                st.set_tenant_scope(TenantScope(account_ids=(), owner_id="user-suimi-001", is_admin=False))
                st.library_upsert_sync("video", "aw-suimi-1", "suimi作品1", {"id": 3})
                suimi_items = st.library_list()
                assert len(suimi_items) == 1
                r_suimi_1 = suimi_items[0]["id"]

                # suimi 尝试单删 admin 的记录 -> 必须返回 False 且 admin 记录完好
                assert await st.library_delete(r_admin_1) is False
                # suimi 尝试批量删除 admin 的记录 -> 必须返回 0
                assert await st.library_delete_many([r_admin_1, r_admin_2]) == 0
                # suimi 执行 library_clear -> 只删 suimi 自己的 1 条，绝不删 admin 的 2 条!
                await st.library_clear()
                await st.flush()

                # 验证 suimi 自己被清空
                assert len(st.library_list()) == 0

                # 切回 admin 验证 admin 两条记录毫发无损
                st.set_tenant_scope(TenantScope(account_ids=("1b9ac1a68e1b",), owner_id="admin", is_admin=True))
                admin_rows = st.library_list()
                assert len(admin_rows) == 2
                assert {x["id"] for x in admin_rows} == {r_admin_1, r_admin_2}
                # 确认 r_suimi_1 已被 suimi 清掉
                assert r_suimi_1 not in {x["id"] for x in admin_rows}
            finally:
                st.clear_tenant_scope()
                await st.close()

        asyncio.run(_run())


# =====================================================================
# 4. 端到端 FastAPI TestClient 全路由多租户隔离验证
# =====================================================================

class TestEndToEndApiTenantIsolation:
    @pytest.fixture()
    def env(self, tmp_path, monkeypatch):
        acc_store = AccountStore(str(tmp_path / "accounts.json"))
        _seed_accounts(acc_store)

        db_store = Store(str(tmp_path / "console.db"))
        asyncio.run(db_store.start())

        # 写入 admin 的资料库记录、AI 报告、批量任务
        db_store.set_tenant_scope(TenantScope(account_ids=("1b9ac1a68e1b",), owner_id="admin", is_admin=True))
        db_store.library_upsert_sync("video", "777000111", "admin私密作品", {"desc": "secret"})
        admin_lib_id = db_store.library_list()[0]["id"]
        admin_rep_id = "rep-admin-001"
        asyncio.run(
            db_store.submit(
                "INSERT INTO ai_reports(id,task,room_id,account_id,output_format,summary,rendered,payload,created_at) "
                "VALUES(__PH__)",
                (admin_rep_id, "daily_summary", "room-admin", "1b9ac1a68e1b",
                 "markdown", "admin secret", "# secret", '{"summary":"admin secret"}', 1000.0),
            )
        )
        asyncio.run(db_store.flush())
        db_store.user_batch_put(
            {
                "task_id": "task-admin-1",
                "account_id": "1b9ac1a68e1b",
                "target": "target-a",
                "sec_uid": "sec-a",
                "nickname": "作者A",
                "state": "done",
                "updated_at": 1000.0,
            },
            {},
        )
        db_store.clear_tenant_scope()

        fake_alerter = SimpleNamespace(
            status=lambda: {
                "active": True,
                "sent": 5,
                "suppressed": 1,
                "errors": 0,
                "webhook": True,
                "cooldown_keys": 2,
                "recent": [
                    {"account_id": "1b9ac1a68e1b", "msg": "admin-alert"},
                    {"account_id": "bob_acct_001", "msg": "bob-alert"},
                ],
            },
            recent=[
                {"account_id": "1b9ac1a68e1b", "msg": "admin-alert"},
                {"account_id": "bob_acct_001", "msg": "bob-alert"},
            ],
        )
        reports_db = {
            admin_rep_id: {
                "id": admin_rep_id,
                "task": "daily_summary",
                "account_id": "1b9ac1a68e1b",
                "summary": "admin secret",
            },
        }
        fake_analyzer = SimpleNamespace(
            stats=lambda: {"runs": 99, "ok": 98, "failed": 1},
            list_reports=lambda task=None, limit=50, account_id=None: [
                r for r in reports_db.values()
                if (not account_id or r["account_id"] == account_id)
            ][:limit],
            get_report=lambda rid, account_id=None: reports_db.get(rid),
            delete_report=lambda rid: bool(reports_db.pop(rid, None)),
        )

        monkeypatch.setattr(acc_mod, "store", lambda: acc_store)
        monkeypatch.setattr(api_mod, "store", lambda: acc_store)
        monkeypatch.setattr(api_mod, "_store", lambda: db_store)
        monkeypatch.setitem(api_mod._state, "store", db_store)
        monkeypatch.setattr(api_mod, "_al", lambda: fake_alerter)
        monkeypatch.setitem(api_mod._state, "ai_analyzer", fake_analyzer)
        monkeypatch.setitem(api_mod._state, "ai_scheduler", None)
        monkeypatch.setitem(api_mod._state, "mgr", None)

        token_map = {
            "saas.tok_admin": dict(_ADMIN_USER),
            "saas.tok_suimi": dict(_SUIMI_USER),
            "saas.tok_bob": dict(_BOB_USER),
        }
        monkeypatch.setattr(user_auth_mod, "verify_user_token", lambda t: token_map.get(t))
        monkeypatch.setattr(user_auth_mod, "check_user_feature", lambda uid, feat: (True, "", {}))
        monkeypatch.setattr(auth_mod, "get_token", lambda: "admin_master_secret_token_32chars_0000")

        client = TestClient(api_mod.app, raise_server_exceptions=False)
        yield SimpleNamespace(
            client=client,
            db_store=db_store,
            acc_store=acc_store,
            admin_lib_id=admin_lib_id,
            admin_rep_id=admin_rep_id,
        )
        asyncio.run(db_store.close())

    def test_accounts_list_and_fingerprints_strictly_isolated(self, env):
        c = env.client
        # suimi (0 账号) 拿到空列表和 default_id=None，绝不包含 admin 的 1b9ac1a68e1b
        r = c.get("/api/accounts", headers={"X-Console-Token": "saas.tok_suimi"})
        assert r.status_code == 200
        d = r.json()
        assert d["accounts"] == []
        assert d["default_id"] is None
        assert not d.get("store_path")
        assert not d.get("mstoken")

        r_fp = c.get("/api/accounts/fingerprints", headers={"X-Console-Token": "saas.tok_suimi"})
        assert r_fp.status_code == 200
        fp_data = r_fp.json()
        fp_list = fp_data["accounts"] if isinstance(fp_data, dict) else fp_data
        assert fp_list == []

        # bob 只拿到 bob_acct_001，且 is_default=True 是 bob 自己的默认账号
        r_bob = c.get("/api/accounts", headers={"X-Console-Token": "saas.tok_bob"})
        assert r_bob.status_code == 200
        db = r_bob.json()
        assert [a["account_id"] for a in db["accounts"]] == ["bob_acct_001"]
        assert db["default_id"] == "bob_acct_001"
        assert db["accounts"][0]["is_default"] is True

        r_bob_fp = c.get("/api/accounts/fingerprints", headers={"X-Console-Token": "saas.tok_bob"})
        assert r_bob_fp.status_code == 200
        bob_fp_data = r_bob_fp.json()
        bob_fp_list = bob_fp_data["accounts"] if isinstance(bob_fp_data, dict) else bob_fp_data
        assert [a["account_id"] for a in bob_fp_list] == ["bob_acct_001"]

    def test_cross_tenant_account_endpoints_all_403(self, env):
        c = env.client
        h_suimi = {"X-Console-Token": "saas.tok_suimi"}
        h_bob = {"X-Console-Token": "saas.tok_bob"}

        endpoints = [
            ("GET", "/api/accounts/1b9ac1a68e1b/tasks"),
            ("GET", "/api/accounts/1b9ac1a68e1b/material"),
            ("POST", "/api/accounts/1b9ac1a68e1b/fingerprint"),
            ("POST", "/api/accounts/1b9ac1a68e1b/im_check"),
            ("POST", "/api/accounts/1b9ac1a68e1b/im_session_diag"),
            ("POST", "/api/accounts/1b9ac1a68e1b/im_session_clear"),
            ("GET", "/api/me/identity?account_id=1b9ac1a68e1b"),
            ("GET", "/api/me/content?account_id=1b9ac1a68e1b&kind=posts"),
            ("GET", "/api/user/batch/tasks?account_id=1b9ac1a68e1b"),
            ("GET", "/api/alerts/status?account_id=1b9ac1a68e1b"),
        ]
        for method, url in endpoints:
            for hdr in (h_suimi, h_bob):
                resp = c.request(method, url, headers=hdr)
                assert resp.status_code == 403, f"{method} {url} should be 403, got {resp.status_code}: {resp.text}"

    def test_post_body_cross_tenant_account_id_blocked_403(self, env):
        c = env.client
        h_suimi = {"X-Console-Token": "saas.tok_suimi"}

        # POST /api/comment_ai/recognize_video 带他人 body.account_id -> 403
        r1 = c.post(
            "/api/comment_ai/recognize_video",
            headers=h_suimi,
            json={"account_id": "1b9ac1a68e1b", "target": "7713434190134806890"},
        )
        assert r1.status_code == 403

        # POST /api/ai/analyze 带他人 body.account_id -> 403
        r2 = c.post(
            "/api/ai/analyze",
            headers=h_suimi,
            json={"task": "daily_summary", "account_id": "1b9ac1a68e1b"},
        )
        assert r2.status_code == 403

    def test_guest_and_suimi_zero_leak_on_alerts_ai_batch_and_library(self, env):
        c = env.client
        h_suimi = {"X-Console-Token": "saas.tok_suimi"}
        h_bob = {"X-Console-Token": "saas.tok_bob"}
        h_admin = {"X-Console-Token": "saas.tok_admin"}

        # 1. Guest 访问内部状态端点全部返回 401（已移出 _PUBLIC_API_PATHS）
        assert c.get("/api/alerts/status").status_code == 401
        assert c.get("/api/ai/stats").status_code == 401
        assert c.get("/api/collector/status").status_code == 401
        assert c.get("/api/alerts/status?account_id=1b9ac1a68e1b").status_code == 401
        assert c.get("/api/collector/status?account_id=1b9ac1a68e1b").status_code == 401

        # 2. suimi 看不到 admin 的告警、AI 报告、批量采集任务、资料库
        assert c.get("/api/alerts/status", headers=h_suimi).json()["recent"] == []
        # /api/alerts/recent 属于系统运维监控接口，非管理员直接 403 阻断
        assert c.get("/api/alerts/recent", headers=h_suimi).status_code == 403
        assert c.get("/api/ai/reports", headers=h_suimi).json()["reports"] == []
        assert c.get(f"/api/ai/reports/{env.admin_rep_id}", headers=h_suimi).status_code == 403
        assert c.delete(f"/api/ai/reports/{env.admin_rep_id}", headers=h_suimi).status_code == 403
        assert c.get("/api/ai/reports", headers=h_bob).json()["reports"] == []
        assert c.get(f"/api/ai/reports/{env.admin_rep_id}", headers=h_bob).status_code == 403
        assert c.get("/api/user/batch/tasks", headers=h_suimi).json()["tasks"] == []

        # bob 在 /api/alerts/status 中只看到自己的 bob-alert，看不到 admin-alert
        bob_alerts = c.get("/api/alerts/status", headers=h_bob).json()["recent"]
        assert [x["msg"] for x in bob_alerts] == ["bob-alert"]
        assert c.get("/api/alerts/recent", headers=h_bob).status_code == 403

        # 3. suimi 无法删除或清空 admin 的资料库记录
        assert c.delete(f"/api/library/{env.admin_lib_id}", headers=h_suimi).status_code == 404
        assert c.post("/api/library/clear", headers=h_suimi, json={"confirm": True}).status_code == 200
        # 确认 admin 的记录仍在
        admin_lib = c.get("/api/library", headers=h_admin).json()
        assert any(it["id"] == env.admin_lib_id for it in admin_lib["items"])
