# -*- coding: utf-8 -*-
"""租户作用域的并发隔离 (2026-11-06 审计 P0-2 回归)。

背景: ``Store._tenant_scope`` 原本是普通实例属性。Store 是进程级单例,
两个并发请求在任意 await 点交错时, A 的 ``query()`` 会读到 B set 的
scope → 跨租户串数据。修复后 scope 存在模块级 ``ContextVar`` 里,
每个 asyncio task (HTTP 请求) 各持一份。

本文件覆盖 (复用 test_tenant_isolation.py 的临时 DB fixture 模式):
  1. 两个 asyncio 任务交错 set/query/clear, 各自读到自己的 scope
     (旧实现下本测试必挂 —— 实例属性被后 set 的任务覆盖);
  2. 从未 set 的上下文 (后台线程 / 当前协程) 查询不受影响,
     维持「无上下文=全量放行」的后台任务旧语义;
  3. set 空租户 ("", False) → 带租户列的表一律空集 (fail-closed);
  4. tenant_scope 属性的三态: 哨兵→None / set→对象 / clear→None。
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import unittest

from console.store import Store, TenantScope


class TenantScopeConcurrencyBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.mkdtemp(prefix="dy-tenant-conc-")
        self.st = Store(os.path.join(self.dir, "console.db"))
        await self.st.start()

    async def asyncTearDown(self):
        self.st.clear_tenant_scope()
        await self.st.close()

    async def _seed(self):
        """写入两个租户的数据 (与 test_tenant_isolation.py 同款)。"""
        await self.st.submit(
            "INSERT INTO room_samples(account_id,room_id,ts,online_user_count) "
            "VALUES(__PH__)", ("acct-a", "room-1", 1000.0, 10))
        await self.st.submit(
            "INSERT INTO room_samples(account_id,room_id,ts,online_user_count) "
            "VALUES(__PH__)", ("acct-b", "room-2", 2000.0, 20))
        await self.st.submit(
            "INSERT INTO im_conversations"
            "(account_id,conversation_id,peer_uid,synced_at) "
            "VALUES(__PH__)", ("acct-a", "conv-a", "peer-a", 1000.0))
        await self.st.submit(
            "INSERT INTO im_conversations"
            "(account_id,conversation_id,peer_uid,synced_at) "
            "VALUES(__PH__)", ("acct-b", "conv-b", "peer-b", 2000.0))
        await self.st.flush()


class ConcurrentScopeIsolation(TenantScopeConcurrencyBase):
    async def test_interleaved_tasks_each_see_own_scope(self):
        """★ 核心回归: 两个任务在 await 点交错, 各自读到自己的租户数据。

        时序 (asyncio 单线程): A.set → yield → B.set → A.query ...
        旧实现 (实例属性) 下 A.query 时属性已是 B 的 scope → A 读到
        acct-b 的行 → 本测试失败。ContextVar 化后各 task 一份, 互不覆盖。
        """
        await self._seed()
        st = self.st
        errors = []

        async def worker(acct, my_room, turns):
            try:
                for _ in range(turns):
                    st.set_tenant_scope(TenantScope(
                        (acct,), owner_id=acct, is_admin=False))
                    # 两个 yield 点: 让出控制权后另一个任务可能已 set 它
                    # 自己的 scope —— 恢复后查询必须仍按本任务 scope 改写。
                    await asyncio.sleep(0)
                    await asyncio.sleep(0)
                    rows = st.query("SELECT room_id FROM room_samples")
                    got = {r["room_id"] for r in rows}
                    if got != {my_room}:
                        errors.append("%s 读到 %r, 期望 %r"
                                      % (acct, got, {my_room}))
                    await asyncio.sleep(0)
                    st.clear_tenant_scope()
            except Exception as exc:  # pragma: no cover - 收集进断言
                errors.append("%s 异常: %r" % (acct, exc))

        await asyncio.gather(worker("acct-a", "room-1", 5),
                             worker("acct-b", "room-2", 5))
        self.assertEqual(errors, [], "并发租户互踩: %s" % errors)

    async def test_scope_survives_await_points(self):
        """同一任务内 set → await → query, scope 不被其它请求态污染。

        模拟 HTTP 请求真实的「中间件 set → 端点内多次 await → 查询」,
        期间另一个任务完整跑完 set/query/clear 生命周期。
        """
        await self._seed()
        st = self.st
        st.set_tenant_scope(TenantScope(("acct-a",), owner_id="tenant-a",
                                        is_admin=False))
        await asyncio.sleep(0)
        st.set_tenant_scope(TenantScope(("acct-b",), owner_id="tenant-b",
                                        is_admin=False))
        await asyncio.sleep(0)
        rows = st.query("SELECT account_id FROM im_conversations")
        self.assertEqual([r["account_id"] for r in rows], ["acct-b"])
        st.clear_tenant_scope()


class NoScopeBackgroundSemantics(TenantScopeConcurrencyBase):
    async def test_background_thread_without_scope_sees_all(self):
        """后台线程 (无任何 context) 查询 → 全量放行。

        _maintenance_loop 的 rollup/prune、写入队列、采集器都跑在没有
        HTTP 请求身份的线程/任务里 —— ContextVar 从未 set (哨兵) 必须
        维持「不过滤」旧行为, 否则维护任务读不到数据、采集写不进库。
        """
        await self._seed()
        out = []
        ready = threading.Event()

        def bg():
            out.append(self.st.query("SELECT account_id FROM room_samples"))
            ready.set()

        t = threading.Thread(target=bg)
        t.start()
        ready.wait(5)
        t.join(5)
        self.assertEqual(len(out[0]), 2, "无上下文的后台查询被误过滤")

    async def test_current_task_without_scope_sees_all(self):
        """当前协程从未 set (哨兵) → 同样全量放行 (请求链路禁止依赖它)。"""
        await self._seed()
        rows = self.st.query("SELECT account_id FROM room_samples")
        self.assertEqual(len(rows), 2)


class EmptyTenantFailClosed(TenantScopeConcurrencyBase):
    async def test_empty_tenant_returns_empty_set(self):
        """中间件异常路径 set 的空租户 ("", False) → 带租户列的表全空集。

        account_ids=() → account_id IN (NULL) 永假; owner_id="" 匹配不到
        正常租户的行 —— 两个改写分支都 fail-closed。注意空租户请求**自己**
        写入的 owner_id='' 行能被自己读到 (同值匹配), 这不构成泄露:
        正常租户 (owner_id 非空) 与空租户之间互不可见。
        """
        await self._seed()
        self.st.set_tenant_scope(TenantScope((), owner_id="", is_admin=False))
        # account_id 列的表 → account_ids 空 → 空集 (永假条件)
        self.assertEqual(
            self.st.query("SELECT room_id FROM room_samples"), [])
        self.assertEqual(
            self.st.query("SELECT conversation_id FROM im_conversations"), [])
        # owner_id 表: 正常租户先写入一行, 空租户读不到
        self.st.set_tenant_scope(TenantScope(("acct-a",),
                                             owner_id="tenant-a"))
        await self.st.library_upsert("video", "aweme-1", "t", {"x": 1})
        await self.st.flush()
        self.st.set_tenant_scope(TenantScope((), owner_id="", is_admin=False))
        self.assertEqual(
            self.st.query("SELECT item_id FROM library_items"), [])

    async def test_empty_tenant_admin_false_not_all(self):
        """空租户必须 NOT is_admin —— is_admin=True 会全量放行 (P0-1 根因)。"""
        await self._seed()
        self.st.set_tenant_scope(TenantScope((), owner_id="", is_admin=False))
        rows = self.st.query("SELECT account_id FROM room_samples")
        self.assertEqual(rows, [], "空租户看到了全量数据 —— 隔离失效!")


class ScopePropertyStates(TenantScopeConcurrencyBase):
    async def test_property_three_states(self):
        """tenant_scope 属性: 未 set → None; set → 对象; clear → None。"""
        self.assertIsNone(self.st.tenant_scope, "从未 set 应表现为 None")
        sc = TenantScope(("acct-a",), owner_id="tenant-a", is_admin=False)
        self.st.set_tenant_scope(sc)
        self.assertIs(self.st.tenant_scope, sc)
        self.st.clear_tenant_scope()
        self.assertIsNone(self.st.tenant_scope)

    async def test_set_none_equals_clear(self):
        """set_tenant_scope(None) 保持旧行为 = 清除 (回哨兵, 全量放行)。"""
        await self._seed()
        self.st.set_tenant_scope(TenantScope(("acct-a",)))
        self.assertEqual(len(self.st.query(
            "SELECT account_id FROM room_samples")), 1)
        self.st.set_tenant_scope(None)
        self.assertIsNone(self.st.tenant_scope)
        self.assertEqual(len(self.st.query(
            "SELECT account_id FROM room_samples")), 2)


if __name__ == "__main__":
    unittest.main()