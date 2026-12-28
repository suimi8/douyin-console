# -*- coding: utf-8 -*-
"""回归测试：
1. 非抖音账号（小红书 / B站等）访问 /api/me/content、/api/me/identity 等只读端点时绝不 500，
   不传入抖音 AsyncAwemeClient / comment_ai.identity，而是返回 HTTP 200 空列表 + 基础资料 + 清晰提示；
2. xhs.ops.suite 的 kpi_accounts 在预装插件无 installer_owner 时，管理员 HTTP 请求应准确统计当前租户小红书账号，
   非管理员严格隔离，匿名与无归属后台调用仍严格 fail-closed。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import shutil
from types import SimpleNamespace
from typing import Any, Dict

from fastapi import HTTPException
import pytest

from console import accounts as acc_mod
from console import api as apimod
from console.auth import current_user_var, in_http_request_var
from console.comment_ai import CommentAI
from console.events import EventBus
from console.plugin_host import PluginManager
from console.settings import Settings
from console.store import Store, TenantScope


REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALLED_ROOT = REPO_ROOT / "console" / "plugins" / "installed"


class _FakeSupervisor:
    stats: Dict[str, Any] = {}

    @staticmethod
    def spawn(*_a: Any, **_k: Any) -> None:
        return None

    @staticmethod
    async def stop_one(*_a: Any, **_k: Any) -> None:
        return None

    def status(self) -> Dict[str, Any]:
        return {}

    def get(self, *_a: Any, **_k: Any) -> None:
        return None


def _make_store(tmp_path: Path) -> acc_mod.AccountStore:
    st = acc_mod.AccountStore(str(tmp_path / "accounts.json"))
    st.add(
        label="抖音测试号",
        cookies={"sessionid": "dy_s", "UIFID": "dy_u", "webid": "7123456789012345678"},
        account_id="dy_admin_1",
        owner_id="admin",
        platform="douyin",
    )
    st.add(
        label="阿泽聊AI",
        cookies={"a1": "xhs_a1", "web_session": "xhs_ws"},
        account_id="xhs_admin_1",
        owner_id="admin",
        platform="xiaohongshu",
    )
    st.update_profile(
        "xhs_admin_1",
        {
            "nickname": "阿泽聊AI",
            "uid": "xhs_u_1001",
            "desc": "小红书内容创作者",
            "follower_count": 321,
            "following_count": 12,
        },
    )
    st.add(
        label="租户A小红书",
        cookies={"a1": "a1_t", "web_session": "ws_t"},
        account_id="xhs_tenant_a_1",
        owner_id="tenant-a",
        platform="xiaohongshu",
    )
    st.add(
        label="租户A小红书2",
        cookies={"a1": "a1_t2", "web_session": "ws_t2"},
        account_id="xhs_tenant_a_2",
        owner_id="tenant-a",
        platform="xiaohongshu",
    )
    st.add(
        label="B站测试号",
        cookies={"SESSDATA": "bili_s", "bili_jct": "bili_j", "DedeUserID": "9988"},
        account_id="bili_admin_1",
        owner_id="admin",
        platform="bilibili",
    )
    return st


def test_me_content_and_readonly_endpoints_graceful_for_non_douyin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    acc_store = _make_store(tmp_path)
    monkeypatch.setattr(acc_mod, "store", lambda: acc_store)
    monkeypatch.setattr(apimod, "store", lambda: acc_store)

    # 若任何只读端点误把非抖音账号传给 _aw，立即报错断言失败
    async def _forbid_aw(_aid=None):
        raise AssertionError("_aw must NOT be called for non-douyin accounts")

    monkeypatch.setattr(apimod, "_aw", _forbid_aw)

    tok_u = current_user_var.set({"id": "admin", "role": "admin", "username": "admin"})
    tok_h = in_http_request_var.set(True)
    try:
        # 1) /api/me/content 切到小红书账号 -> HTTP 200 空列表 + 基础资料 + 清晰提示
        res = asyncio.run(apimod.me_content(kind="posts", account_id="xhs_admin_1"))
        assert res["ok"] is True
        assert res["account_id"] == "xhs_admin_1"
        assert res["platform"] == "xiaohongshu"
        assert res["unsupported_platform"] is True
        assert res["count"] == 0
        assert res["items"] == []
        assert res["identity"]["nickname"] == "阿泽聊AI"
        assert res["identity"]["uid"] == "xhs_u_1001"
        assert res["identity"]["follower_count"] == 321
        assert "小红书" in res["hint"]

        # 2) /api/me/identity 切到小红书 / B站账号 -> HTTP 200
        ident = asyncio.run(apimod.me_identity(account_id="xhs_admin_1"))
        assert ident["ok"] is True
        assert ident["platform"] == "xiaohongshu"
        assert ident["unsupported_platform"] is True
        assert ident["profile"]["nickname"] == "阿泽聊AI"

        ident_bili = asyncio.run(apimod.me_content(kind="likes", account_id="bili_admin_1"))
        assert ident_bili["ok"] is True
        assert ident_bili["platform"] == "bilibili"
        assert ident_bili["unsupported_platform"] is True
        assert ident_bili["items"] == []
        assert "B站" in ident_bili["hint"]

        # 3) /api/feed, /api/search, /api/hot_search, /api/aweme/comments 切到小红书账号 -> HTTP 200
        feed_res = asyncio.run(apimod.feed(account_id="xhs_admin_1"))
        assert feed_res["count"] == 0
        assert feed_res["items"] == []
        assert feed_res["unsupported_platform"] is True

        search_res = asyncio.run(apimod.search(keyword="AI", account_id="xhs_admin_1"))
        assert search_res["count"] == 0
        assert search_res["items"] == []
        assert search_res["unsupported_platform"] is True

        hot_res = asyncio.run(apimod.hot_search(account_id="xhs_admin_1"))
        assert hot_res["count"] == 0
        assert hot_res["word_list"] == []
        assert hot_res["unsupported_platform"] is True

        cmt_res = asyncio.run(apimod.aweme_comments(aweme_id="7000000000000000001", account_id="xhs_admin_1"))
        assert cmt_res["count"] == 0
        assert cmt_res["items"] == []
        assert cmt_res["unsupported_platform"] is True
    finally:
        current_user_var.reset(tok_u)
        in_http_request_var.reset(tok_h)


def test_aw_rejects_non_douyin_with_400_and_comment_ai_identity_guards_signer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    acc_store = _make_store(tmp_path)
    monkeypatch.setattr(acc_mod, "store", lambda: acc_store)
    monkeypatch.setattr(apimod, "store", lambda: acc_store)

    tok_u = current_user_var.set({"id": "admin", "role": "admin", "username": "admin"})
    tok_h = in_http_request_var.set(True)
    try:
        # _aw 遇到显式小红书账号时应抛 HTTP 400，绝不构造抖音 AsyncAwemeClient 触发 500 AttributeError
        with pytest.raises(HTTPException) as ei:
            asyncio.run(apimod._aw("xhs_admin_1"))
        assert ei.value.status_code == 400
        assert "xiaohongshu" in str(ei.value.detail) or "小红书" in str(ei.value.detail)
    finally:
        current_user_var.reset(tok_u)
        in_http_request_var.reset(tok_h)

    # CommentAI.identity 纵深防御：即使被误传入无 signer 的非抖音 client，也不得抛 AttributeError
    async def _check_ca_identity() -> None:
        st = Store(str(tmp_path / "ca.db"))
        await st.start()
        try:
            sg = Settings(st).load()
            ca = CommentAI(st, sg, lambda: None, None)

            class _FakeXhsClient:
                pass  # 无 signer 属性

            class _FakeAc:
                def __init__(self, acct, client):
                    self.acct = acct
                    self.client = client

                async def self_profile(self):
                    raise AssertionError("self_profile must not be called for non-douyin / no-signer client")

            xhs_acct = acc_store.get("xhs_admin_1")
            r1 = await ca.identity("xhs_admin_1", _FakeAc(xhs_acct, _FakeXhsClient()))
            assert r1["ok"] is False
            assert r1["unsupported_platform"] is True
            assert r1["platform"] == "xiaohongshu"

            # 即使 platform 伪装成 douyin，但 client 缺少 signer 同样安全拦截
            r2 = await ca.identity(
                "fake_id",
                _FakeAc(SimpleNamespace(platform="douyin"), _FakeXhsClient()),
            )
            assert r2["ok"] is False
            assert r2["unsupported_platform"] is True
        finally:
            await st.close()

    asyncio.run(_check_ca_identity())


def test_xhs_suite_kpi_accounts_admin_and_tenant_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    acc_store = _make_store(tmp_path)
    monkeypatch.setattr(acc_mod, "store", lambda: acc_store)

    async def _scenario() -> None:
        db_store = Store(str(tmp_path / "plugins.db"))
        await db_store.start()
        try:
            sg = Settings(db_store).load()
            bus = EventBus()
            iso_install_dir = tmp_path / "installed"
            iso_install_dir.mkdir(parents=True, exist_ok=True)
            src_xhs = INSTALLED_ROOT / "xhs-ops-suite"
            if not src_xhs.is_dir():
                src_xhs = REPO_ROOT / "console" / "plugins" / "market" / "xhs-ops-suite"
            shutil.copytree(
                src_xhs,
                iso_install_dir / "xhs-ops-suite",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            pm = PluginManager(
                store=db_store,
                settings=sg,
                bus=bus,
                supervisor=_FakeSupervisor(),
                install_dir=str(iso_install_dir),
            )
            # 模拟真实线上场景：未预先设置 installer_owner（直接 pm.load + pm.enable）
            await pm.load("xhs.ops.suite")
            await pm.enable("xhs.ops.suite")
            assert pm.get_record("xhs.ops.suite").installer_owner is None

            def _kpi_value(panel_resp: Dict[str, Any]) -> int:
                panel = panel_resp["panels"][0]
                for comp in panel["components"]:
                    if comp.get("key") == "kpi_accounts":
                        return int(comp["data"]["value"])
                raise AssertionError("kpi_accounts component not found")

            # 1) 后台/无 HTTP 上下文且无 installer_owner -> 保持 fail-closed (0 个)
            assert _kpi_value(await pm.resolve_panels("xhs.ops.suite")) == 0

            # 2) 匿名 HTTP 请求 -> 保持 fail-closed (0 个)
            tok_h = in_http_request_var.set(True)
            tok_u = current_user_var.set(None)
            try:
                assert _kpi_value(await pm.resolve_panels("xhs.ops.suite")) == 0
            finally:
                current_user_var.reset(tok_u)
                in_http_request_var.reset(tok_h)

            # 3) 管理员 HTTP 请求 -> 应读到有效小红书账号数（admin 权限可见所有小红书账号：admin 1 个 + tenant-a 2 个 = 3 个，
            #    且绝不含抖音/B站账号）
            tok_h = in_http_request_var.set(True)
            tok_u = current_user_var.set({"id": "admin", "role": "admin", "username": "admin"})
            db_store.set_tenant_scope(TenantScope(account_ids=(), owner_id="admin", is_admin=True))
            try:
                assert _kpi_value(await pm.resolve_panels("xhs.ops.suite")) == 3
            finally:
                db_store.set_tenant_scope(None)
                current_user_var.reset(tok_u)
                in_http_request_var.reset(tok_h)

            # 4) 普通租户 tenant-a HTTP 请求 -> 仅统计 tenant-a 自己的 2 个小红书账号（严格隔离）
            tok_h = in_http_request_var.set(True)
            tok_u = current_user_var.set({"id": "tenant-a", "role": "user", "username": "ta"})
            db_store.set_tenant_scope(
                TenantScope(account_ids=("xhs_tenant_a_1", "xhs_tenant_a_2"), owner_id="tenant-a", is_admin=False)
            )
            try:
                assert _kpi_value(await pm.resolve_panels("xhs.ops.suite")) == 2
            finally:
                db_store.set_tenant_scope(None)
                current_user_var.reset(tok_u)
                in_http_request_var.reset(tok_h)

            # 5) 无小红书账号的普通租户 tenant-b -> 必须返回 0，绝不泄漏 admin/tenant-a 数据
            tok_h = in_http_request_var.set(True)
            tok_u = current_user_var.set({"id": "tenant-b", "role": "user", "username": "tb"})
            db_store.set_tenant_scope(TenantScope(account_ids=(), owner_id="tenant-b", is_admin=False))
            try:
                assert _kpi_value(await pm.resolve_panels("xhs.ops.suite")) == 0
            finally:
                db_store.set_tenant_scope(None)
                current_user_var.reset(tok_u)
                in_http_request_var.reset(tok_h)
            await pm.disable("xhs.ops.suite")
            await db_store.flush()
        finally:
            await db_store.close()

    asyncio.run(_scenario())
