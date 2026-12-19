# -*- coding: utf-8 -*-
"""登录域限速回归 (2026-11-06 审计 P1-1 / P2-16 / P2-17)。全离线: 不触网。

覆盖项与本文件断言的对应关系:
  P1-1  登录暴力破解防护: 5 次失败锁定 / 成功清零 / (ip,username) 隔离 /
        指数退避窗口递增 / LRU 淘汰 / 端点级 429
  P1-1  播种默认口令仅提示: password_warning=true 附加字段, 不阻断登录
  P2-16 注册按 IP 限速: 每小时每 IP 3 次, 超限 429
  P2-17 /api/auth/status 不再泄露 user_count
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import HTTPException

from console import login_guard as lg
from console import user_auth as user_mod
from console.api import AuthLoginIn, AuthRegisterIn, auth_login, auth_register


# ---------------------------------------------------------------- fixtures
@pytest.fixture(autouse=True)
def _isolated_guard():
    """每个用例独立限速状态, 防跨用例污染 (批量跑才复现的坑)。"""
    lg.reset_all()
    yield
    lg.reset_all()


@pytest.fixture()
def user_db(tmp_path, monkeypatch):
    """隔离的用户库: DB 指向临时文件, 测试结束自动丢弃。"""
    monkeypatch.setenv("DY_ADMIN_INITIAL_PASSWORD", "admin123456")
    monkeypatch.setattr(user_mod, "DB_PATH", tmp_path / "console.db")
    user_mod.init_user_db()
    yield


def _req(ip: str = "9.9.9.9") -> SimpleNamespace:
    return SimpleNamespace(client=SimpleNamespace(host=ip),
                           state=SimpleNamespace(user=None))


def _login(username: str, password: str, ip: str = "9.9.9.9") -> Dict[str, Any]:
    return auth_login(AuthLoginIn(username=username, password=password),
                      _req(ip))


def _register(username: str, password: str, ip: str = "7.7.7.7") -> Dict[str, Any]:
    return auth_register(AuthRegisterIn(username=username, password=password),
                         _req(ip))


@pytest.fixture()
def audit_capture(monkeypatch) -> List[Dict[str, Any]]:
    """端点内局部 `from .audit_log import record_audit` 每次取模块属性,
    monkeypatch 模块属性即可拦截, 不落真实审计库。"""
    captured: List[Dict[str, Any]] = []
    monkeypatch.setattr("console.audit_log.record_audit",
                        lambda **kw: captured.append(kw))
    return captured


# ================================================================= P1-1 单元
class TestLoginGuardUnit:
    def test_four_fails_no_lock(self):
        for _ in range(4):
            lg.record_fail("1.1.1.1", "u")
        assert lg.check_locked("1.1.1.1", "u") is None

    def test_five_fails_lock(self):
        for _ in range(5):
            lg.record_fail("1.1.1.1", "u")
        remain = lg.check_locked("1.1.1.1", "u")
        assert remain is not None and 0 < remain <= 900, "首次锁定 15 分钟"

    def test_success_clears_counter(self):
        for _ in range(4):
            lg.record_fail("1.1.1.1", "u")
        lg.record_success("1.1.1.1", "u")
        for _ in range(4):
            lg.record_fail("1.1.1.1", "u")
        assert lg.check_locked("1.1.1.1", "u") is None, \
            "成功登录清零: 偶发手误不应累积成锁"

    def test_isolation_by_ip_and_username(self):
        for _ in range(5):
            lg.record_fail("1.1.1.1", "alice")
        assert lg.check_locked("2.2.2.2", "alice") is None, "换 IP 不受牵连"
        assert lg.check_locked("1.1.1.1", "bob") is None, "换用户名不受牵连"

    def test_escalating_lock_window(self):
        # 三个独立 key 分别累积 5/6/7 次失败, 断言窗口 15→30→60 分钟递增
        for n, lo in ((5, 850), (6, 1750), (7, 3550)):
            key = ("3.3.3.3", "u%d" % n)
            for _ in range(n):
                lg.record_fail(*key)
            remain = lg.check_locked(*key)
            assert remain is not None and lo < remain <= 60 * 60, \
                "%d 次失败的锁定窗口应落在预期区间" % n

    def test_lock_cap_60_minutes(self):
        for _ in range(11):
            lg.record_fail("4.4.4.4", "u")
        remain = lg.check_locked("4.4.4.4", "u")
        assert remain is not None and remain <= 60 * 60, "封顶 60 分钟"

    def test_lru_eviction(self):
        for i in range(lg.MAX_ENTRIES):
            lg.record_fail("5.5.5.5", "k%d" % i)
        oldest = ("5.5.5.5", "k0")
        assert oldest in lg._FAIL_STORE
        lg.record_fail("6.6.6.6", "fresh")            # 第 10001 条
        assert oldest not in lg._FAIL_STORE, "超上限最旧条目被淘汰"
        assert ("6.6.6.6", "fresh") in lg._FAIL_STORE


class TestRegisterQuotaUnit:
    def test_three_allowed_then_blocked(self):
        for _ in range(3):
            assert lg.register_quota_consume("7.7.7.7") is None
        remain = lg.register_quota_consume("7.7.7.7")
        assert remain is not None and 0 < remain <= 3600

    def test_isolation_by_ip(self):
        for _ in range(3):
            lg.register_quota_consume("7.7.7.7")
        assert lg.register_quota_consume("8.8.8.8") is None, "换 IP 独立计数"


# ================================================================= P1-1 端点级
class TestLoginEndpointGuard:
    def test_sixth_attempt_rejected_even_with_correct_password(
            self, user_db, audit_capture):
        u = user_mod.create_user("ruser", "Pass12345678", role="user")
        for _ in range(5):
            with pytest.raises(HTTPException) as ei:
                _login("ruser", "wrong-password")
            assert ei.value.status_code == 400
        with pytest.raises(HTTPException) as ei:
            _login("ruser", "Pass12345678")               # 密码正确也拒绝
        assert ei.value.status_code == 429
        assert any(ch.isdigit() for ch in ei.value.detail), \
            "detail 须带剩余锁定秒数"
        assert user_mod.verify_user_token(
            user_mod.create_user_token(u["id"])) is not None, \
            "锁定只挡登录, 不影响已持 token 用户 (口径说明用)"

    def test_success_resets_failure_counter(self, user_db, audit_capture):
        user_mod.create_user("ruser2", "Pass12345678", role="user")
        for _ in range(3):
            with pytest.raises(HTTPException):
                _login("ruser2", "wrong-password")
        r = _login("ruser2", "Pass12345678")
        assert r["ok"] is True
        for _ in range(3):
            with pytest.raises(HTTPException):
                _login("ruser2", "wrong-password")
        # 又一轮 3+1 次仍未到 5 次阈值, 仍可登录
        assert _login("ruser2", "Pass12345678")["ok"] is True

    def test_ip_isolation_at_endpoint(self, user_db, audit_capture):
        user_mod.create_user("ruser3", "Pass12345678", role="user")
        for _ in range(5):
            with pytest.raises(HTTPException):
                _login("ruser3", "wrong-password", ip="10.0.0.1")
        with pytest.raises(HTTPException) as ei:
            _login("ruser3", "wrong-password", ip="10.0.0.1")
        assert ei.value.status_code == 429
        r = _login("ruser3", "Pass12345678", ip="10.0.0.2")
        assert r["ok"] is True, "另一 IP 的正确登录不受同用户名爆破牵连"

    def test_password_warning_appended_only_for_seed_password(
            self, user_db, audit_capture):
        # admin/admin123456 由 init_user_db 播种; 现网在用, 只提示不阻断
        r = _login("admin", "admin123456")
        assert r["ok"] is True and r.get("password_warning") is True
        assert any(rec["action_name"] == "DEFAULT_PASSWORD_WARNING"
                   for rec in audit_capture), "播种口令登录须留审计痕迹"
        user_mod.create_user("ruser4", "Pass12345678", role="user")
        assert "password_warning" not in _login("ruser4", "Pass12345678")
        user_mod.update_user_password(
            user_mod.get_user_by_username("admin")["id"], "NewPass987654")
        assert "password_warning" not in _login("admin", "NewPass987654")


# ================================================================= P2-16
class TestRegisterRateLimit:
    def test_fourth_register_429(self, user_db, audit_capture):
        for i in range(3):
            assert _register("reg%d" % i, "Pass12345678",
                             ip="7.7.7.7")["ok"] is True
        with pytest.raises(HTTPException) as ei:
            _register("reg3", "Pass12345678", ip="7.7.7.7")
        assert ei.value.status_code == 429
        assert any(ch.isdigit() for ch in ei.value.detail)

    def test_other_ip_unaffected(self, user_db, audit_capture):
        for i in range(3):
            _register("regb%d" % i, "Pass12345678", ip="7.7.7.7")
        assert _register("regc1", "Pass12345678",
                         ip="8.8.8.8")["ok"] is True, "另一 IP 不受限速牵连"


# ================================================================= P2-17
class TestAuthStatusNoUserCount:
    def test_response_has_no_user_count(self):
        from console.api import auth_status
        resp = auth_status()
        assert "auth_enabled" in resp, "保留鉴权开关状态"
        assert "user_count" not in resp, "公开端点不得泄露用户数 (部署侦察面)"

    def test_source_dropped_user_count(self):
        from pathlib import Path
        src = Path("console/routes/saas_auth.py").read_text(encoding="utf-8")
        assert '"/api/auth/status"' in src
        seg = src.split('@router.get("/api/auth/status")', 1)[1]
        seg = seg.split("@router.", 1)[0]               # 只看本端点函数体
        assert "user_count" not in seg
        assert "list_users" not in seg, "无用户的查询就不该执行"


if __name__ == "__main__":
    pytest.main([__file__, "-q"])