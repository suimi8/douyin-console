# -*- coding: utf-8 -*-
"""HTTP 层回归: 用 TestClient 把端点真跑一遍, 锁住状态码与响应结构。

为什么要有这个文件
------------------
全仓 325 个路由里只有 43 个被当普通函数直接调用 (``asyncio.run(fn(...))``)。
直接调函数绕过了 **鉴权中间件 / 依赖注入 / 响应模型 / 异常处理 / 状态码映射**,
于是下面这些回归全都不会被任何用例挡住:

* 真发闸门少一层拦截 -> 200 直接把消息发出去;
* 跨租户越权 -> 500 或 200 而不是 403;
* 未带 token -> 不是 401。

本文件覆盖:
* ``GET  /api/health``               -> 200 + 响应体结构
* ``POST /api/im/send``               -> 闸门状态码契约 (dry_run 短路 / 缺 confirm 428 /
                                        非法 confirm 400 / 缺授权 403)
* ``POST /api/accounts/{id}/reveal``  -> 跨租户 403
* ``POST /api/llm/keys/{id}/reveal`` -> 跨租户 403
* 无 token / 错 token                 -> 401

隔离 (测试数据绝不落生产 console/data/)
----------------------------------------
* SQLite 主库 (console/store.py)   -> ``DY_CONSOLE_DB`` 指向 tmp 目录
* 用户库 / 审计库                  -> monkeypatch ``DB_PATH`` 指向 tmp 目录
* 账号库 accounts.json + master.key -> tmp 目录
* 真实 lifespan 会起后台任务/联网/恢复采集器, 这里换成**最小 lifespan**,
  只做 HTTP 层必需的初始化 (起 store writer + 挂 llm 注册表);
  中间件链与路由本身仍是生产代码。
* ``DY_CONSOLE_AUTH`` 显式清掉: 降级模式会让中间件直接放行 admin, 用例就白测了。
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List

import pytest

from console import accounts as accounts_mod
from console import api as apimod
from console import cryptobox as cryptobox_mod
from console import store as store_mod
from console.accounts import AccountStore
from console.cryptobox import SecretBox
from console.llm_registry import LLMRegistry
from console.settings import Settings
from console.store import Store

# 管理员 token 走环境变量注入: 不读也不写 console/data/console.token
# (P3-1: 环境变量 token 必须 >=32 字符, 弱值会被 auth.get_token 拒绝采用)
ADMIN_TOKEN = "http-layer-admin-token-0123456789abcdef"
TENANT_A_PWD = "tenant-a-pass-123"
OTHER_TENANT_SECRET = "sk-http-layer-tenant-b-0001"
OWN_TENANT_SECRET = "sk-http-layer-tenant-a-0002"


@pytest.fixture()
def http_env(tmp_path, monkeypatch):
    """搭一套隔离的 HTTP 测试环境, 返回 client + 后端对象。"""
    # 鉴权必须开着: 降级模式 (DY_CONSOLE_AUTH=0) 会让中间件直接放行 admin。
    monkeypatch.delenv("DY_CONSOLE_AUTH", raising=False)
    monkeypatch.setenv("DY_CONSOLE_TOKEN", ADMIN_TOKEN)

    # --- SQLite 主库: console/store.py 读 DY_CONSOLE_DB ---
    monkeypatch.setenv("DY_CONSOLE_DB", str(tmp_path / "console.db"))
    store = Store()
    monkeypatch.setattr(store_mod, "_store", store)

    # --- 用户库 / 审计库: 各自独立文件, 绝不写生产的 console/data/console.db ---
    from console import audit_log as audit_mod
    from console import user_auth as user_mod

    monkeypatch.setattr(user_mod, "DB_PATH", tmp_path / "users.db")
    monkeypatch.setattr(user_mod, "_SECRET_KEY", b"http-layer-test-secret")
    user_mod.init_user_db()
    monkeypatch.setattr(audit_mod, "DB_PATH", tmp_path / "audit.db")
    audit_mod.init_audit_db()

    # --- 账号库: 临时 accounts.json + 临时 master.key ---
    acct_box = SecretBox(str(tmp_path / "master.key"))
    acct_store = AccountStore(str(tmp_path / "accounts.json"), box=acct_box)
    monkeypatch.setattr(accounts_mod, "_STORE", acct_store)

    # --- LLM 注册表: 临时 key; 建完把全局 box 还原 (别影响别的用例) ---
    saved_box = cryptobox_mod._BOX
    registry = LLMRegistry(store, key_path=str(tmp_path / "llm.key"))
    cryptobox_mod._BOX = saved_box

    # --- api 模块状态: 换成干净的一份, 用完自动还原 ---
    monkeypatch.setattr(apimod, "_state", {})

    # --- 租户用户 + 两个归属不同租户的账号 ---
    tenant_a = user_mod.create_user("tenant_a", TENANT_A_PWD, role="user", vip_level=2)
    tenant_a_token = user_mod.create_user_token(tenant_a["id"], expire_days=1)
    acct_store.add("管理员账号", {"webid": "w-admin", "sessionid": "s-admin"},
                   account_id="acc-admin", uid="10000000001", owner_id="admin")
    acct_store.add("B 租户账号", {"webid": "w-b", "sessionid": "s-b"},
                   account_id="acc-b", uid="20000000002", owner_id="tenant-b")
    acct_store.add("A 租户账号", {"webid": "w-a", "sessionid": "s-a"},
                   account_id="acc-a", uid="30000000003", owner_id=tenant_a["id"])

    @asynccontextmanager
    async def _minimal_lifespan(app):
        """替代真实 lifespan: 只起 HTTP 层必需的东西。"""
        apimod._state["store"] = store
        apimod._state["llm_reg"] = registry
        await store.start()
        try:
            await registry.add_provider(
                "测试厂商", "https://chat.deepseek.com",
                kind="deepseek_web", provider_id="pv-http-layer")
            await registry.add_credential(
                "pv-http-layer", OTHER_TENANT_SECRET,
                label="[u:tenant-b] 别人的 key", cred_id="cred-other")
            await registry.add_credential(
                "pv-http-layer", OWN_TENANT_SECRET,
                label="[u:%s] 我的 key" % tenant_a["id"], cred_id="cred-mine")
            yield {}
        finally:
            await store.close()

    monkeypatch.setattr(apimod.app.router, "lifespan_context", _minimal_lifespan)

    from fastapi.testclient import TestClient

    with TestClient(apimod.app) as client:
        yield {
            "client": client,
            "store": store,
            "accounts": acct_store,
            "tenant_a": tenant_a,
            "tenant_a_token": tenant_a_token,
            "db_path": str(store.path),
        }


# ------------------------------------------------------------------ 辅助
def _admin() -> Dict[str, str]:
    return {"Authorization": "Bearer " + ADMIN_TOKEN}


def _as_tenant(token: str) -> Dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _write_settings(store: Store, **values: Any) -> None:
    """直接改 settings 表 (键带 cfg. 前缀), 随后让 api 层重新 load。"""
    conn = sqlite3.connect(str(store.path))
    try:
        with conn:
            for path, value in values.items():
                conn.execute(
                    "INSERT OR REPLACE INTO settings(key,value,updated_at,updated_by) "
                    "VALUES(?,?,?,?)",
                    ("cfg." + path, json.dumps(value), time.time(), "http-layer"))
    finally:
        conn.close()
    apimod._state["settings"] = Settings(store).load()


def _blocked_events(store: Store, topic: str = "im.send_blocked") -> List[Dict[str, Any]]:
    rows = store.query(
        "SELECT payload FROM event_log WHERE topic=? ORDER BY id", (topic,))
    return [json.loads(r["payload"]) for r in rows]


# ------------------------------------------------------------------ /api/health
def test_health_ok_and_body_shape(http_env):
    """健康检查: 200, 字段齐全, 且读的是隔离库 (证明没碰生产 console.db)。"""
    resp = http_env["client"].get("/api/health")
    assert resp.status_code == 200

    body = resp.json()
    assert body["ok"] is True
    assert body["version"] == apimod.app.version
    assert set(body) == {"ok", "version", "accounts", "features", "db",
                         "settings_revision", "runtime"}
    assert body["db"]["path"] == http_env["db_path"]
    assert body["accounts"] == 3          # 隔离账号库里的账号数
    assert body["features"]["total"] > 0


def test_health_is_public_path_needs_no_token(http_env):
    """/api/health 在公开路径白名单里: 不带 token 也能拿到 200。"""
    resp = http_env["client"].get("/api/health")
    assert resp.status_code == 200


# ------------------------------------------------------------------ 鉴权
def test_protected_endpoint_without_token_is_401(http_env):
    """受保护端点不带 token -> 401, 且带 WWW-Authenticate 头。"""
    resp = http_env["client"].get("/api/accounts")
    assert resp.status_code == 401
    assert resp.json() == {"detail": "unauthorized"}
    assert resp.headers.get("www-authenticate") == 'Bearer realm="console"'


def test_protected_endpoint_with_wrong_token_is_401(http_env):
    resp = http_env["client"].get("/api/accounts",
                                  headers={"Authorization": "Bearer wrong-token"})
    assert resp.status_code == 401
    assert resp.json() == {"detail": "unauthorized"}


def test_admin_token_is_accepted(http_env):
    """带管理员 token -> 200 (鉴权中间件放行)。"""
    resp = http_env["client"].get("/api/accounts", headers=_admin())
    assert resp.status_code == 200
    assert "accounts" in resp.json()


# ------------------------------------------------------------------ 真发闸门
def test_im_send_dry_run_short_circuits_gate(http_env):
    """dry_run=True 直接短路闸门: 即便没 confirm、也没开 allow_write 也不拦。"""
    resp = http_env["client"].post("/api/im/send", headers=_admin(), json={
        "dry_run": True,
        "text": "你好",
        "peer_uid": "999",
        "account_id": "acc-admin",
        "ticket": "tk",
        "conversation_short_id": 1,
        "auto_ticket": False,
    })
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["sent"] is False
    assert body["dry_run"] is True
    # 闸门层记的是 dry_run, 没有落到 confirm/authorization
    assert _blocked_events(http_env["store"]) == []


def test_im_send_missing_confirm_is_428(http_env):
    """dry_run=False 且没 confirm -> 428 (confirm 层), 并落审计事件。"""
    resp = http_env["client"].post("/api/im/send", headers=_admin(), json={
        "dry_run": False,
        "text": "你好",
        "peer_uid": "999",
    })
    assert resp.status_code == 428
    detail = resp.json()["detail"]
    assert detail["layer"] == "confirm"
    assert detail["code"] == "missing_confirm"

    events = _blocked_events(http_env["store"])
    assert events and events[-1]["layer"] == "confirm"


def test_im_send_invalid_confirm_is_400(http_env):
    """非法 confirm 取值 -> 400 (参数解析层), 不进闸门, 不落拦截事件。"""
    resp = http_env["client"].post("/api/im/send", headers=_admin(), json={
        "dry_run": False,
        "confirm": "yes",
        "text": "你好",
        "peer_uid": "999",
    })
    assert resp.status_code == 400
    assert "confirm" in resp.json()["detail"]
    assert _blocked_events(http_env["store"]) == []


def test_im_send_without_authorization_is_403(http_env):
    """allow_write 开、kill_switch 关, 但没开 im.allow_protocol_send -> 403。"""
    _write_settings(http_env["store"],
                    **{"security.allow_write": True,
                       "im.kill_switch": False,
                       "im.allow_protocol_send": False})
    resp = http_env["client"].post("/api/im/send", headers=_admin(), json={
        "dry_run": False,
        "confirm": True,
        "text": "你好",
        "peer_uid": "999",
        "account_id": "acc-admin",
    })
    assert resp.status_code == 403
    detail = resp.json()["detail"]
    assert detail["layer"] == "authorization"
    assert detail["code"] == "no_authorization"

    events = _blocked_events(http_env["store"])
    assert events and events[-1]["layer"] == "authorization"


# ------------------------------------------------------------------ 跨租户
def test_reveal_account_of_other_tenant_is_403(http_env):
    """非 admin 取别人租户的账号凭据 -> 403。"""
    resp = http_env["client"].post(
        "/api/accounts/acc-b/reveal",
        headers=_as_tenant(http_env["tenant_a_token"]),
        json={"reason": "http-layer"})
    assert resp.status_code == 403
    assert resp.json()["detail"] == "无权操作其他租户的账号"


def test_reveal_own_account_is_allowed(http_env):
    """同一租户取自己的账号凭据 -> 200 (对照组: 403 确实是租户隔离, 不是全禁)。"""
    resp = http_env["client"].post(
        "/api/accounts/acc-a/reveal",
        headers=_as_tenant(http_env["tenant_a_token"]),
        json={"reason": "http-layer"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["account_id"] == "acc-a"
    assert body["cookies"]["sessionid"] == "s-a"


def test_llm_reveal_credential_of_other_tenant_is_403(http_env):
    """非 admin 取别人命名空间的 LLM 凭据 -> 403。"""
    resp = http_env["client"].post(
        "/api/llm/keys/cred-other/reveal",
        headers=_as_tenant(http_env["tenant_a_token"]),
        json={"confirm_tail": OTHER_TENANT_SECRET[-4:]})
    assert resp.status_code == 403
    assert resp.json()["detail"] == "无权查看其他租户的凭据"


def test_llm_reveal_own_credential_is_allowed(http_env):
    """自己命名空间的凭据 -> 200 (对照组)。"""
    resp = http_env["client"].post(
        "/api/llm/keys/cred-mine/reveal",
        headers=_as_tenant(http_env["tenant_a_token"]),
        json={"confirm_tail": OWN_TENANT_SECRET[-4:]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == "cred-mine"
    assert body["secret"] == OWN_TENANT_SECRET
    assert body["masked"] != OWN_TENANT_SECRET      # 列表侧永远不给明文


def test_llm_reveal_with_wrong_confirm_tail_is_400(http_env):
    """后 4 位对不上 -> 400 (先过租户校验, 再校验尾部)。"""
    resp = http_env["client"].post(
        "/api/llm/keys/cred-mine/reveal",
        headers=_as_tenant(http_env["tenant_a_token"]),
        json={"confirm_tail": "0000"})
    assert resp.status_code == 400
    assert "后4位" in resp.json()["detail"]
