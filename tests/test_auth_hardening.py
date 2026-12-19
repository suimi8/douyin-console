# -*- coding: utf-8 -*-
"""auth 域安全加固回归 (2026-11-06 审计 auth 域 11 项)。全离线: 不触网。

覆盖项与本文件断言的对应关系:
  P1-2  get_current_user 无上下文返回匿名 (fail-closed), 不再回退 admin
  P1-3  AUTH=0 不再注入 admin 身份 / 非回环绑定拒绝启动 (双落点)
  P2-1  公开路径 token 常量时间比较 (源码残留 == 清除)
  P2-2  验证会话 token 改 CSPRNG (毫秒时间戳^对象地址 已清除)
  P2-5  saas token 撤销纪元: 改密码/禁用即整体失效, 旧格式兼容
  P2-6  PBKDF2 600k 新哈希 / 旧 100k 哈希兼容 / 登录静默升级
  P3-1  DY_CONSOLE_TOKEN 弱值 (<32) 拒绝采用并回退文件 token
  P3-9  v3 迁移补齐 im.auto_reply_enabled 与 live.* 3 键
  P3-20 websocket scope 显式拒绝 (close 1008)
  P3-21 零信任黑名单兜底放行记审计流水
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import secrets
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import pytest

from console import auth as auth_mod
from console import user_auth as user_mod
from console.auth import (
    ANONYMOUS_USER,
    TokenAuthMiddleware,
    current_user_var,
    get_current_user,
)

_ADMIN_OK = {"id": "admin", "username": "admin", "role": "admin",
             "status": "active"}


# ---------------------------------------------------------------- ASGI 工具
def _http_scope(path: str, token: str = None) -> dict:
    headers = [(b"host", b"testserver")]
    if token:
        headers.append((b"x-console-token", token.encode("utf-8")))
    return {
        "type": "http", "asgi": {"version": "3.0"},
        "method": "GET", "path": path, "raw_path": path.encode("utf-8"),
        "query_string": b"", "headers": headers,
        "client": ("127.0.0.1", 12345), "server": ("testserver", 80),
        "scheme": "http", "state": {},
    }


def _run_asgi(app: Any, scope: dict) -> List[dict]:
    """同步驱动一次 ASGI 调用, 返回 send 捕获的消息序列。"""
    messages: List[dict] = []

    async def send(msg: dict) -> None:
        messages.append(msg)

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    asyncio.run(app(scope, receive, send))
    return messages


def _clear_user_ctx() -> Tuple[Any, Any]:
    """显式清空身份上下文 (防御其它用例残留的 ContextVar 值)。"""
    tok = current_user_var.set(None)

    def _restore() -> None:
        current_user_var.reset(tok)

    return tok, _restore


# ================================================================= P1-2
class TestP12AnonymousFailClosed:
    def test_no_context_returns_anonymous(self):
        _tok, restore = _clear_user_ctx()
        try:
            u = get_current_user()
            assert u["role"] == "anonymous"
            assert u["id"] == ""
            assert u["role"] != "admin", "无上下文不得回退 admin (fail-open)"
        finally:
            restore()

    def test_anonymous_never_passes_admin_check(self):
        # api 层所有 is_admin 判定均为 `u.get("role") == "admin"`;
        # 匿名角色让它恒为 False —— 公开商城端点 ?include_all=true
        # 拿不到管理员视图, 未上架草稿不再泄露。
        _tok, restore = _clear_user_ctx()
        try:
            is_admin = get_current_user().get("role") == "admin"
            assert is_admin is False
        finally:
            restore()

    def test_zero_trust_guard_blocks_anonymous_on_admin_paths(self):
        ok, err, code = auth_mod._verify_zero_trust_access(
            dict(ANONYMOUS_USER), "GET", "/api/admin/users")
        assert ok is False
        assert code == "ADMIN_REQUIRED"

    def test_real_admin_identity_unaffected(self):
        _tok, restore = _clear_user_ctx()
        try:
            tok = current_user_var.set(dict(_ADMIN_OK))
            try:
                assert get_current_user()["role"] == "admin"
            finally:
                current_user_var.reset(tok)
        finally:
            restore()


# ================================================================= P1-3
class TestP13AuthZeroSafety:
    def test_non_loopbind_rejected(self, monkeypatch):
        monkeypatch.setenv("DY_CONSOLE_AUTH", "0")
        monkeypatch.setenv("DY_CONSOLE_HOST", "0.0.0.0")
        with pytest.raises(RuntimeError, match="拒绝启动"):
            auth_mod.ensure_auth_off_bind_safety()

    def test_port_env_implies_wildcard_default_rejected(self, monkeypatch):
        # run.py 在存在 PORT 时默认绑 0.0.0.0 (云托管) —— 推断逻辑必须一致
        monkeypatch.setenv("DY_CONSOLE_AUTH", "0")
        monkeypatch.delenv("DY_CONSOLE_HOST", raising=False)
        monkeypatch.setenv("PORT", "8080")
        with pytest.raises(RuntimeError):
            auth_mod.ensure_auth_off_bind_safety()

    def test_loopbind_allowed(self, monkeypatch):
        monkeypatch.setenv("DY_CONSOLE_AUTH", "0")
        for host in ("127.0.0.1", "localhost", "::1"):
            monkeypatch.setenv("DY_CONSOLE_HOST", host)
            auth_mod.ensure_auth_off_bind_safety()          # 不抛即通过

    def test_auth_enabled_skips_bind_check(self, monkeypatch):
        # 鉴权开启时任意绑定都放行 (公网部署本来就必须开鉴权)
        monkeypatch.delenv("DY_CONSOLE_AUTH", raising=False)
        monkeypatch.setenv("DY_CONSOLE_HOST", "0.0.0.0")
        auth_mod.ensure_auth_off_bind_safety()

    def test_middleware_init_enforces_safety(self, monkeypatch):
        # 兜底落点: 不经 run.py 的构建方式 (uvicorn --factory 等) 也会
        # 实例化中间件, __init__ 必须复检。
        monkeypatch.setenv("DY_CONSOLE_AUTH", "0")
        monkeypatch.setenv("DY_CONSOLE_HOST", "192.168.1.5")
        with pytest.raises(RuntimeError):
            TokenAuthMiddleware(lambda scope, receive, send: None)

    def test_auth_zero_keeps_anonymous_semantics(self, monkeypatch):
        """AUTH=0: 请求直通但**不注入任何身份** (scope.state 与 ContextVar)。"""
        monkeypatch.setenv("DY_CONSOLE_AUTH", "0")
        monkeypatch.setenv("DY_CONSOLE_HOST", "127.0.0.1")
        seen: List[Tuple[Any, Any]] = []

        async def recorder(scope, receive, send):
            seen.append((scope.get("state", {}).get("user"),
                         current_user_var.get()))
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-length", b"0")]})
            await send({"type": "http.response.body", "body": b""})

        mw = TokenAuthMiddleware(recorder)
        msgs = _run_asgi(mw, _http_scope("/api/admin/users"))
        assert msgs[0]["status"] == 200, "中间件层直通, 不做身份注入"
        assert seen[0][0] is None, "scope['state']['user'] 不得写入 admin"
        assert seen[0][1] is None, "ContextVar 不得写入 admin"

    def test_auth_zero_admin_endpoint_403(self, monkeypatch):
        """AUTH=0 下 admin 级 API 以匿名身份到达端点 → 端点内权限闸 403。

        ⚠ 行为变更: AUTH=0 模式原先能用 (自动注入 admin) 的 admin API
        现在 403 —— 这是 P1-3 的修复目标, 不是回归。
        """
        from fastapi import HTTPException

        from console import api as apimod

        class _EmptyAccStore:
            def list(self, owner_id=None, is_admin=False):
                return []

        # _current_user 的账号计数逻辑替换为空实现, 避免触碰真实账号库
        monkeypatch.setattr("console.accounts.store", lambda: _EmptyAccStore())
        request = SimpleNamespace(state=SimpleNamespace(user=None))
        with pytest.raises(HTTPException) as ei:
            apimod._require_admin(request)
        assert ei.value.status_code == 403


# ================================================================= P2-1
class TestP21ConstantTimeCompare:
    def test_source_has_no_eq_token_compare(self):
        src = Path("console/auth.py").read_text(encoding="utf-8")
        assert "token_str == get_token()" not in src, \
            "公开路径分支残留 == 非常量时间比较 (时序侧信道)"
        # verify() / 主路径 / 白名单兜底 至少 3 处 compare_digest
        assert src.count("compare_digest") >= 3

    def test_public_path_admin_token_still_grants_admin(self, monkeypatch,
                                                        tmp_path):
        tok = "p" * 40
        f = tmp_path / "console.token"
        f.write_text(tok + "\n", encoding="utf-8")
        monkeypatch.setattr(auth_mod, "TOKEN_FILE", f)
        # 本用例测「文件 token 场景」: 必须清掉 env —— 其它测试文件在
        # import 时会 setdefault 一个 >=32 字符的强 env token, 而
        # get_token() 是 env 优先, 不清会被它劫持 (批量跑才复现的污染)。
        monkeypatch.delenv("DY_CONSOLE_TOKEN", raising=False)
        auth_mod.reset_cache()
        try:
            seen: List[Any] = []

            async def recorder(scope, receive, send):
                seen.append(current_user_var.get())
                await send({"type": "http.response.start", "status": 200,
                            "headers": [(b"content-length", b"0")]})
                await send({"type": "http.response.body", "body": b""})

            mw = TokenAuthMiddleware(recorder)
            msgs = _run_asgi(mw, _http_scope("/api/health", token=tok))
            assert msgs[0]["status"] == 200
            assert seen[0] is not None and seen[0]["role"] == "admin"
        finally:
            auth_mod.reset_cache()

    def test_public_path_wrong_token_stays_anonymous(self, monkeypatch,
                                                     tmp_path):
        f = tmp_path / "console.token"
        f.write_text("q" * 40 + "\n", encoding="utf-8")
        monkeypatch.setattr(auth_mod, "TOKEN_FILE", f)
        # 同上: 清掉 env, 保证测的是文件 token 不匹配 → 匿名 (而非 env 优先)。
        monkeypatch.delenv("DY_CONSOLE_TOKEN", raising=False)
        auth_mod.reset_cache()
        try:
            seen: List[Any] = []

            async def recorder(scope, receive, send):
                seen.append(current_user_var.get())
                await send({"type": "http.response.start", "status": 200,
                            "headers": [(b"content-length", b"0")]})
                await send({"type": "http.response.body", "body": b""})

            mw = TokenAuthMiddleware(recorder)
            _run_asgi(mw, _http_scope("/api/health", token="wrong-token"))
            assert seen[0] is None
        finally:
            auth_mod.reset_cache()


# ================================================================= P2-2
class TestP22SessionTokenCsprng:
    def test_official_verify_token_unpredictable(self):
        from console.verify_official import OfficialVerify
        a = OfficialVerify(SimpleNamespace(), SimpleNamespace(), {})
        b = OfficialVerify(SimpleNamespace(), SimpleNamespace(), {})
        assert a.session_token != b.session_token
        assert len(a.session_token) >= 43          # token_urlsafe(32)
        # 旧格式是纯 hex (毫秒时间戳 ^ 对象地址), 新格式必须不是
        assert not re.fullmatch(r"[0-9a-f]+", a.session_token)

    def test_slider_session_token_unpredictable(self):
        from console.verify_official import SliderVerifySession
        a = SliderVerifySession()
        b = SliderVerifySession()
        assert a.token.startswith("slide_")
        assert a.session_token != b.session_token
        body = a.token.removeprefix("slide_")
        assert len(body) >= 43
        assert not re.fullmatch(r"[0-9a-f]+", body)


# ================================================================= P2-5
@pytest.fixture()
def user_db(tmp_path, monkeypatch):
    """隔离的用户库: DB 指向临时文件, 测试结束自动丢弃。"""
    monkeypatch.setattr(user_mod, "DB_PATH", tmp_path / "console.db")
    user_mod.init_user_db()
    yield


def _sign(mod: Any, payload: str) -> str:
    return hmac.new(mod._get_secret_key(), payload.encode("utf-8"),
                    hashlib.sha256).hexdigest()[:32]


class TestP25TokenEpochRevocation:
    def test_change_password_revokes_existing_tokens(self, user_db):
        u = user_mod.create_user("tokuser", "pass123456", role="user")
        tok = user_mod.create_user_token(u["id"])
        assert user_mod.verify_user_token(tok) is not None
        assert user_mod.update_user_password(u["id"], "newpass789")
        assert user_mod.verify_user_token(tok) is None, \
            "改密码后旧 token 必须失效 (P2-5)"
        fresh = user_mod.create_user_token(u["id"])
        assert user_mod.verify_user_token(fresh) is not None

    def test_disable_revokes_tokens_even_after_reenable(self, user_db):
        u = user_mod.create_user("disuser", "pass123456", role="user")
        tok = user_mod.create_user_token(u["id"])
        assert user_mod.verify_user_token(tok) is not None
        user_mod.update_user_profile(u["id"], status="disabled")
        assert user_mod.verify_user_token(tok) is None
        # 重新启用后旧 token 依然失效 —— 证明是 epoch 撤销在起作用,
        # 而不是 verify 里的 status 检查
        user_mod.update_user_profile(u["id"], status="active")
        assert user_mod.verify_user_token(tok) is None
        fresh = user_mod.create_user_token(u["id"])
        assert user_mod.verify_user_token(fresh) is not None

    def test_legacy_4part_token_still_valid(self, user_db):
        """旧格式 (载荷无 epoch) 视为 epoch=0 —— 存量令牌不批量失效。"""
        u = user_mod.create_user("legacy", "pass123456", role="user")
        expires = int(time.time() + 3600)
        legacy = "saas.%s.%d.%s" % (
            u["id"], expires, _sign(user_mod, "%s:%d" % (u["id"], expires)))
        assert user_mod.verify_user_token(legacy) is not None

    def test_legacy_token_invalid_after_password_change(self, user_db):
        u = user_mod.create_user("legacy2", "pass123456", role="user")
        expires = int(time.time() + 3600)
        legacy = "saas.%s.%d.%s" % (
            u["id"], expires, _sign(user_mod, "%s:%d" % (u["id"], expires)))
        assert user_mod.verify_user_token(legacy) is not None
        user_mod.update_user_password(u["id"], "newpass789")
        assert user_mod.verify_user_token(legacy) is None, \
            "改密码后旧格式令牌 (隐含 epoch=0) 也必须被撤销"

    def test_epoch_mismatch_rejected(self, user_db):
        """epoch 与库内当前值不一致 (落后) 的令牌 = 已撤销, 必须拒绝。"""
        u = user_mod.create_user("epochuser", "pass123456", role="user")
        expires = int(time.time() + 3600)
        stale = "saas.%s.%d.99.%s" % (
            u["id"], expires,
            _sign(user_mod, "%s:%d:99" % (u["id"], expires)))
        assert user_mod.verify_user_token(stale) is None

    def test_new_token_format_has_epoch_segment(self, user_db):
        u = user_mod.create_user("fmtuser", "pass123456", role="user")
        tok = user_mod.create_user_token(u["id"])
        parts = tok.split(".")
        assert len(parts) == 5
        assert parts[3] == "0"      # 新用户 epoch 从 0 开始


# ================================================================= P2-6
class TestP26Pbkdf2Rounds:
    def test_new_hash_uses_600k(self):
        h = user_mod.hash_password("whatever1")
        assert ":600000:" in h
        assert user_mod.verify_password("whatever1", h)
        assert not user_mod.verify_password("wrong-pass", h)

    def test_legacy_100k_hash_still_verifies(self):
        # verify 按字段值取轮数: 旧哈希自然兼容 (渐进升级的前提)
        salt = secrets.token_hex(16)
        kdf = hashlib.pbkdf2_hmac("sha256", b"legacy123456",
                                  salt.encode("utf-8"), 100_000)
        legacy = "pbkdf2:sha256:100000:%s:%s" % (salt, kdf.hex())
        assert user_mod.verify_password("legacy123456", legacy)
        assert not user_mod.verify_password("wrong-pass", legacy)

    def test_login_silently_upgrades_legacy_hash(self, user_db):
        u = user_mod.create_user("upguser", "pass123456", role="user")
        salt = secrets.token_hex(16)
        kdf = hashlib.pbkdf2_hmac("sha256", b"pass123456",
                                  salt.encode("utf-8"), 100_000)
        legacy = "pbkdf2:sha256:100000:%s:%s" % (salt, kdf.hex())
        with user_mod._DB_LOCK:
            conn = user_mod._get_conn()
            try:
                with conn:
                    conn.execute(
                        "UPDATE users SET password_hash = ? WHERE id = ?",
                        (legacy, u["id"]))
            finally:
                conn.close()
        assert user_mod.authenticate_user("upguser", "pass123456") is not None
        with user_mod._DB_LOCK:
            conn = user_mod._get_conn()
            try:
                row = conn.execute(
                    "SELECT password_hash FROM users WHERE id = ?",
                    (u["id"],)).fetchone()
            finally:
                conn.close()
        assert ":600000:" in row["password_hash"], \
            "登录成功时应把旧 100k 哈希静默升级到 600k"
        # 升级后密码仍可正常登录
        assert user_mod.authenticate_user("upguser", "pass123456") is not None


# ================================================================= P3-1
class TestP31WeakEnvToken:
    def test_weak_env_token_falls_back_to_file(self, monkeypatch, tmp_path,
                                               caplog):
        strong = "f" * 48
        f = tmp_path / "console.token"
        f.write_text(strong + "\n", encoding="utf-8")
        monkeypatch.setattr(auth_mod, "TOKEN_FILE", f)
        monkeypatch.setattr(auth_mod, "_warned_weak_env_token", False)
        monkeypatch.setenv("DY_CONSOLE_TOKEN", "1")
        auth_mod.reset_cache()
        try:
            with caplog.at_level(logging.WARNING, logger="console.auth"):
                tok = auth_mod.get_token()
            assert tok == strong, "弱值 env token 不得被采用, 应回退文件 token"
            assert any("弱值" in r.message for r in caplog.records)
        finally:
            auth_mod.reset_cache()

    def test_strong_env_token_accepted(self, monkeypatch):
        monkeypatch.setenv("DY_CONSOLE_TOKEN", "a" * 32)
        assert auth_mod.get_token() == "a" * 32

    def test_boundary_32_chars_accepted(self, monkeypatch):
        monkeypatch.setenv("DY_CONSOLE_TOKEN", "b" * 31)
        monkeypatch.setattr(auth_mod, "TOKEN_FILE",
                            Path(auth_mod.TOKEN_FILE).parent / "__none__")
        auth_mod.reset_cache()
        try:
            tok = auth_mod.get_token()
            assert tok != "b" * 31, "31 字符是弱值, 不得直接采用"
        finally:
            auth_mod.reset_cache()


# ================================================================= P3-9
class TestP39V3MigrationCompleted:
    def test_v3_covers_missing_keys(self):
        from console.settings import _MIGRATE_ON_V3
        m = {p: (o, n) for p, o, n in _MIGRATE_ON_V3}
        # v2 把这三个键翻成 True, v3 必须把它们收回 False
        for path in ("im.auto_reply_enabled", "live.autodm.enabled",
                     "live.lottery.enabled"):
            assert m.get(path) == (True, False), path

    def test_v3_never_touches_allow_order(self):
        from console.settings import _MIGRATE_ON_V3
        assert "security.allow_order" not in {p for p, _o, _n in _MIGRATE_ON_V3}


# ================================================================= P3-20
class TestP20WebsocketRejected:
    def test_ws_scope_closed_with_policy_violation(self):
        inner_seen: List[dict] = []
        sent: List[dict] = []

        async def recorder(scope, receive, send):
            inner_seen.append(scope)                    # pragma: no cover

        async def receive():
            return {"type": "websocket.connect"}

        async def send(msg):
            sent.append(msg)

        mw = TokenAuthMiddleware(recorder)
        scope = {"type": "websocket", "path": "/api/ws", "headers": [],
                 "query_string": b"", "state": {}}
        asyncio.run(mw(scope, receive, send))
        assert sent == [{"type": "websocket.close", "code": 1008}]
        assert inner_seen == [], "WS 握手不得到达内层 (显式拒绝)"

    def test_ws_with_valid_token_still_rejected(self):
        # 即使带合法 token 也拒绝 —— 全库零 WS 端点, 白名单未来显式放开
        sent: List[dict] = []

        async def recorder(scope, receive, send):
            pass                                        # pragma: no cover

        async def receive():
            return {"type": "websocket.connect"}

        async def send(msg):
            sent.append(msg)

        mw = TokenAuthMiddleware(recorder)
        scope = {"type": "websocket", "path": "/api/ws",
                 "headers": [(b"x-console-token", b"a" * 40)],
                 "query_string": b"", "state": {}}
        asyncio.run(mw(scope, receive, send))
        assert sent == [{"type": "websocket.close", "code": 1008}]


# ================================================================= P3-21
class TestP21ZeroTrustFallbackAudit:
    def test_fallback_allow_records_audit(self, monkeypatch):
        from console import audit_log as audit_mod

        captured: List[Dict[str, Any]] = []
        monkeypatch.setattr(audit_mod, "record_audit",
                            lambda **kw: captured.append(kw))
        user = {"id": "u_t", "username": "tester", "role": "user"}
        ok, err, code = auth_mod._verify_zero_trust_access(
            user, "GET", "/api/definitely/unlisted")
        assert ok is True and err == "" and code == ""
        assert len(captured) == 1, "兜底放行必须留审计痕迹"
        rec = captured[0]
        assert rec["action_name"] == "ZERO_TRUST_FALLBACK_ALLOW"
        assert rec["target_res"] == "/api/definitely/unlisted"
        assert rec["user_id"] == "u_t"
        assert rec["status"] == "ALLOWED"

    def test_listed_paths_do_not_hit_fallback_audit(self, monkeypatch):
        from console import audit_log as audit_mod

        captured: List[Dict[str, Any]] = []
        monkeypatch.setattr(audit_mod, "record_audit",
                            lambda **kw: captured.append(kw))
        user = {"id": "u_t", "username": "tester", "role": "user"}
        # 名单内路径 (基础放行路由) 不应产生兜底审计
        auth_mod._verify_zero_trust_access(user, "GET", "/api/stats")
        assert captured == []


if __name__ == "__main__":
    pytest.main([__file__, "-q"])