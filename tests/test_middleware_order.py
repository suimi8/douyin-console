# -*- coding: utf-8 -*-
"""中间件注册顺序自检与租户作用域身份传递 (2026-11-06 审计 P0-1 回归)。

背景: Starlette 的 ``add_middleware`` 是 ``insert(0)`` —— **后注册者位于
最外层、最先执行**。历史上 TenantScopeMiddleware 被最后注册, 实际成了最
外层最先执行: 此时鉴权还没写入身份, ``_tenant_scope()`` 兜底成 admin,
Store 改写器对 admin 全量放行 → 租户隔离对所有普通用户失效。

本文件覆盖:
  1. app.user_middleware 注册顺序断言 (TenantScope 最内层 / CORS 最外层);
  2. ASGI 级证明: 带合法 token 时 TenantScope 拿到的是**鉴权后**的身份;
  3. ASGI 级反证: 未鉴权请求 401, 根本到不了 TenantScope (顺序错误的
     直接表征就是 401 请求也会先经过 TenantScope);
  4. 公开路径无身份 → 空租户 ("", False) fail-closed, 不再回退 admin。

测试用**纯 ASGI 栈** (TenantScope → TokenAuth → 录制器), 不走 FastAPI
路由 —— 观察点全在中间件层, 端点业务副作用完全绕开。
"""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace

# 必须在 import console.api 之前固定 token: auth.get_token() 每次读环境
# 变量, 但 import 时模块级自检要能完整跑完 (与 token 无关, 仅为后面
# TokenAuth 校验准备)。
os.environ.setdefault("DY_CONSOLE_TOKEN", "test-mw-order-token-0123456789-abcdef")

import console.api as api_mod                      # noqa: E402
import console.audit_log as audit_mod              # noqa: E402
from console.api import TenantScopeMiddleware      # noqa: E402
from console.auth import (                         # noqa: E402
    TokenAuthMiddleware, current_user_var)

_TOKEN = os.environ["DY_CONSOLE_TOKEN"]


class ProbeDataStore:
    """console.store.Store 的最小替身: 只记录 set/clear 与当前 scope。"""

    def __init__(self):
        self.set_calls = []
        self.clear_calls = 0

    def set_tenant_scope(self, scope):
        self.set_calls.append(scope)

    def clear_tenant_scope(self):
        self.clear_calls += 1

    @property
    def tenant_scope(self):
        return self.set_calls[-1] if self.set_calls else None


class FakeAccountStore:
    """console.accounts.store 的替身: 返回空账号列表 (足够中间件构造 scope)。"""

    def __init__(self):
        self.calls = []

    def list(self, owner_id=None, is_admin=False):
        self.calls.append((owner_id, is_admin))
        return []


class MiddlewareOrderTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.probe = ProbeDataStore()
        self.acct_store = FakeAccountStore()
        # 替换模块级依赖: TenantScopeMiddleware 读 api_mod._state 与
        # api_mod.store (账号库); TokenAuth 主路径 finally 会 record_audit,
        # 换成空实现避免测试进程写真实审计库。
        self._orig_state = api_mod._state
        self._orig_store = api_mod.store
        self._orig_audit = audit_mod.record_audit
        api_mod._state = {"store": self.probe}
        api_mod.store = lambda: self.acct_store
        audit_mod.record_audit = lambda **kw: None

    def tearDown(self):
        api_mod._state = self._orig_state
        api_mod.store = self._orig_store
        audit_mod.record_audit = self._orig_audit

    # ------------------------------------------------------------- 注册顺序
    def test_middleware_registered_exactly_once(self):
        """回归: 每个中间件在 user_middleware 中恰好出现一次 (2026-11-06 审计)。

        api.py 曾把 TokenAuthMiddleware / CORSMiddleware 注册了两遍: 由于
        add_middleware 是 insert(0), 执行链变成
        CORS → TokenAuth → TenantScope → CORS → TokenAuth, 鉴权与 CORS
        各跑两次 (重复鉴权 = 额外一次 token 比对与审计写入)。原自检用
        list.index() 只取首个命中, 对重复完全无感, 故单独断言 count == 1。
        """
        order = [mw.cls for mw in api_mod.app.user_middleware]
        from fastapi.middleware.cors import CORSMiddleware
        for name, cls in (
                ("TenantScopeMiddleware", TenantScopeMiddleware),
                ("TokenAuthMiddleware", TokenAuthMiddleware),
                ("CORSMiddleware", CORSMiddleware)):
            self.assertEqual(
                order.count(cls), 1,
                "%s 在 app.user_middleware 中出现 %d 次, 必须恰好 1 次"
                "(重复注册会让鉴权/CORS 执行多遍)" % (name, order.count(cls)))

    def test_user_middleware_registration_order(self):
        """user_middleware 列表顺序 = 执行顺序 (不是注册顺序!)。

        add_middleware 是 insert(0): 后注册者插到列表**头部** = 外层最先
        执行, 所以列表顺序 = 执行顺序 = 注册顺序的逆序。必须满足
        CORS@头 < TokenAuth < TenantScope@尾 (索引越大越内层):
        TenantScope 最内层 → 于鉴权之后执行、拿到真实身份; TokenAuth 在
        CORS 内层 → 401 能补跨域头。api.py 模块级自检做同样断言, 这里是
        回归防线。
        """
        order = [mw.cls for mw in api_mod.app.user_middleware]
        i_scope = order.index(TenantScopeMiddleware)
        i_auth = order.index(TokenAuthMiddleware)
        from fastapi.middleware.cors import CORSMiddleware
        i_cors = order.index(CORSMiddleware)
        self.assertGreater(i_scope, i_auth,
                           "TenantScope 必须最后注册 (列表尾=最内层、"
                           "后于鉴权执行)")
        self.assertGreater(i_auth, i_cors,
                           "TokenAuth 必须先于 CORS 注册 (CORS 最外层先"
                           "执行, 401 补跨域头)")

    # ------------------------------------------------------------- ASGI 栈
    def _make_stack(self, captured):
        """TokenAuth → TenantScope → 录制器 的纯 ASGI 栈 (执行顺序)。

        ⚠ 构造顺序即执行顺序: 外层先执行。必须是 TokenAuth 在外
        (先执行、写入身份), TenantScope 在内 (后执行、读到真实身份) ——
        与真实 app 的注册顺序 (TenantScope 先注册 → 最内层) 对齐。
        """

        async def recorder(scope, receive, send):
            # 最内层: 此时 TenantScope 已 set, current_user_var 已由
            # TokenAuth 写入 —— 两者的快照就是本测试的证据。
            captured.append({
                "user": current_user_var.get(),
                "store_scope": self.probe.tenant_scope,
            })
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-length", b"2")]})
            await send({"type": "http.response.body", "body": b"ok"})

        return TokenAuthMiddleware(TenantScopeMiddleware(recorder))

    @staticmethod
    def _scope(path, token=None):
        headers = [(b"host", b"testserver")]
        if token:
            headers.append((b"x-console-token", token.encode("utf-8")))
        return {
            "type": "http", "asgi": {"version": "3.0"},
            "method": "GET", "path": path, "raw_path": path.encode(),
            "query_string": b"", "headers": headers,
            "client": ("127.0.0.1", 12345), "server": ("testserver", 80),
            "scheme": "http", "state": {},
        }

    @staticmethod
    async def _receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _run(self, app, path, token=None):
        messages = []

        async def send(msg):
            messages.append(msg)

        # 传协程函数而不是协程对象: 401 短路路径不会 await receive,
        # 预先创建协程对象会留下 "never awaited" RuntimeWarning。
        await app(self._scope(path, token), self._receive, send)
        return messages

    async def test_tenant_scope_gets_authenticated_identity(self):
        """带合法 admin token: TenantScope 拿到的是鉴权后写入的真实身份。"""
        captured = []
        app = self._make_stack(captured)
        messages = await self._run(app, "/api/stats", token=_TOKEN)
        self.assertEqual(messages[0]["status"], 200)
        self.assertEqual(len(captured), 1, "录制器应被执行一次")
        user = captured[0]["user"]
        self.assertIsNotNone(user, "TenantScope 执行时 current_user_var 为空")
        self.assertEqual(user.get("role"), "admin")
        scope = captured[0]["store_scope"]
        self.assertIsNotNone(scope, "TenantScope 未设置 store 租户上下文")
        self.assertEqual(scope.owner_id, "admin")
        self.assertTrue(scope.is_admin)

    async def test_unauthorized_request_never_reaches_tenant_scope(self):
        """无 token 请求 401, TenantScope 不应执行 (反证注册顺序)。

        若 TenantScope 在 TokenAuth 外层 (P0-1 修复前的实际顺序),
        401 请求也会先经过它 → probe.set_calls 非空 → 本测试失败。
        """
        captured = []
        app = self._make_stack(captured)
        messages = await self._run(app, "/api/stats", token=None)
        self.assertEqual(messages[0]["status"], 401)
        self.assertEqual(captured, [], "401 请求不应到达鉴权内层")
        self.assertEqual(self.probe.set_calls, [],
                         "TenantScope 不应在鉴权之前设置租户上下文")

    async def test_public_path_without_identity_gets_empty_tenant(self):
        """公开路径 (无身份): 空租户 ("", False), 不再 fail-open 成 admin。"""
        captured = []
        app = self._make_stack(captured)
        # /api/auth/status 在公开白名单, 无 token 也放行到内层
        messages = await self._run(app, "/api/auth/status", token=None)
        self.assertEqual(messages[0]["status"], 200)
        self.assertEqual(len(captured), 1)
        scope = captured[0]["store_scope"]
        self.assertIsNotNone(scope)
        self.assertEqual(scope.owner_id, "", "无身份必须是空租户, 不是 admin")
        self.assertFalse(scope.is_admin)
        self.assertEqual(scope.account_ids, ())


if __name__ == "__main__":
    unittest.main()