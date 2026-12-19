# -*- coding: utf-8 -*-
"""SaaS 租户配额与会员闸门的真实测试 (临时 SQLite, 不碰生产 console.db)。

为什么单独写这个文件
--------------------
``tests/test_parse_compat.py`` / ``tests/test_parse_media_v5.py`` 里把
``consume_user_quota`` 桩成了恒真 —— 那是为了让"解析契约"用例聚焦解析逻辑,
本身没错。代价是 **SaaS 唯一的收费约束与审计链从不被验证**: 哪天配额扣减写错
(比如扣成负数 / 不扣 / 扣了不落库), 没有一条用例会红。

这里补上真实覆盖:
* ``consume_user_quota``  —— 额度内成功、超额拒绝、管理员不限量;
* 日切 (``quota_reset_date`` 跨天) —— 配额归零重置;
* ``check_user_feature``   —— 各 VIP 等级的功能门槛;
* ``check_account_binding_limit`` —— 绑定账号数上限;
* ``hash_password`` / ``verify_password`` —— 加盐哈希往返;
* ``create_user_token`` / ``verify_user_token`` —— 签发/校验/过期/被禁用。

用临时库而不是生产库: 规则是"测试不碰生产数据"。
"""
from __future__ import annotations

import sqlite3
import time
from typing import Any, Dict

import pytest

from console import user_auth


@pytest.fixture()
def user_db(tmp_path, monkeypatch):
    """把 user_auth 的库指向临时文件并建好表, 返回该库路径。"""
    db = tmp_path / "users_test.db"
    monkeypatch.setattr(user_auth, "DB_PATH", db)
    user_auth.init_user_db()
    return db


def _mk_user(username: str, password: str = "pass123456",
             vip_level: int = 0, **kw: Any) -> Dict[str, Any]:
    return user_auth.create_user(username, password, vip_level=vip_level, **kw)


def _row(user_db, user_id: str) -> Dict[str, Any]:
    conn = sqlite3.connect(str(user_db))
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


# ------------------------------------------------------------------ 配额扣减

def test_consume_quota_within_limit(user_db):
    """额度内: 扣减成功, 剩余额度逐次递减。"""
    u = _mk_user("quota_ok")
    uid = u["id"]
    limit = int(u["quota_daily_limit"])
    assert limit == 20, "VIP0 基准配额应为 20"

    for i in range(limit):
        ok, msg, remaining = user_auth.consume_user_quota(uid, 1)
        assert ok, "第 %d 次扣减应成功: %s" % (i + 1, msg)
        assert remaining == limit - (i + 1)
    assert int(_row(user_db, uid)["quota_daily_used"]) == limit


def test_consume_quota_over_limit_denied(user_db):
    """超额: 返回 False 且不落库 (已用额度不因被拒而增加)。"""
    u = _mk_user("quota_over")
    uid = u["id"]
    limit = int(u["quota_daily_limit"])

    for _ in range(limit):
        ok, _, _ = user_auth.consume_user_quota(uid, 1)
        assert ok

    ok, msg, remaining = user_auth.consume_user_quota(uid, 1)
    assert not ok
    assert "配额" in msg
    assert remaining == 0
    # 关键: 被拒的那次不能把 used 推过限额 (否则日切前一直超支)
    assert int(_row(user_db, uid)["quota_daily_used"]) == limit


def test_consume_quota_admin_is_unlimited(user_db):
    """管理员: 不限额度, 剩余值恒为 -1。"""
    u = _mk_user("quota_admin", role="admin")
    uid = u["id"]
    for _ in range(30):
        ok, msg, remaining = user_auth.consume_user_quota(uid, 1)
        assert ok, msg
        assert remaining == -1


def test_consume_quota_unknown_user(user_db):
    """用户不存在: 拒绝而不是抛异常。"""
    ok, msg, remaining = user_auth.consume_user_quota("u_not_exist", 1)
    assert not ok
    assert "不存在" in msg
    assert remaining == 0


def test_quota_resets_after_day_rollover(user_db):
    """日切: quota_reset_date 跨天后配额归零, 当天重新可扣。"""
    u = _mk_user("quota_day")
    uid = u["id"]
    limit = int(u["quota_daily_limit"])

    for _ in range(limit):
        assert user_auth.consume_user_quota(uid, 1)[0]

    # 模拟"第二天": 日切标记停在昨天, 已用额度打满
    conn = sqlite3.connect(str(user_db))
    try:
        conn.execute(
            "UPDATE users SET quota_reset_date = '2000-01-01', "
            "quota_daily_used = ? WHERE id = ?", (limit, uid))
        conn.commit()
    finally:
        conn.close()

    ok, msg, remaining = user_auth.consume_user_quota(uid, 1)
    assert ok, "日切后配额应重置: %s" % msg
    assert remaining == limit - 1

    row = _row(user_db, uid)
    assert int(row["quota_daily_used"]) == 1
    assert row["quota_reset_date"] == user_auth._today_str()


# ------------------------------------------------------------------ 功能门槛

def test_check_user_feature_vip0(user_db):
    """VIP0: 只有基础解析与 AI 文案, 批量/导出/直播/私信全禁。"""
    u = _mk_user("feat_vip0")
    uid = u["id"]
    ok, reason, _ = user_auth.check_user_feature(uid, "base_parse")
    assert ok and reason == ""
    ok, _, _ = user_auth.check_user_feature(uid, "ai_copywriting")
    assert ok
    for feat in ("batch_scrape", "export_csv", "live_monitor", "live_record",
                 "im_bot"):
        ok, reason, _ = user_auth.check_user_feature(uid, feat)
        assert not ok, "VIP0 不该能用 %s" % feat
        assert reason


def test_check_user_feature_vip1(user_db):
    """VIP1: 批量采集/导出/直播监控解锁, 私信与长录像仍锁着。"""
    u = _mk_user("feat_vip1", vip_level=1)
    uid = u["id"]
    ok, reason, limits = user_auth.check_user_feature(uid, "batch_scrape", count=10)
    assert ok, reason
    assert limits.get("batch_max_items") == 50
    # 单次批量上限 50 条, 越界拒绝
    ok, reason, _ = user_auth.check_user_feature(uid, "batch_scrape", count=51)
    assert not ok and "50" in reason
    ok, _, _ = user_auth.check_user_feature(uid, "export_csv")
    assert ok
    ok, _, _ = user_auth.check_user_feature(uid, "live_monitor")
    assert ok
    for feat in ("im_bot", "live_record"):
        ok, reason, _ = user_auth.check_user_feature(uid, feat)
        assert not ok, "VIP1 不该能用 %s" % feat
        assert reason


def test_check_user_feature_vip2(user_db):
    """VIP2: 私信机器人与长录像解锁, 录像时长受 120 分钟限制。"""
    u = _mk_user("feat_vip2", vip_level=2)
    uid = u["id"]
    ok, reason, _ = user_auth.check_user_feature(uid, "im_bot")
    assert ok, reason
    ok, reason, _ = user_auth.check_user_feature(uid, "live_record", duration_minutes=120)
    assert ok, reason
    ok, reason, _ = user_auth.check_user_feature(uid, "live_record", duration_minutes=121)
    assert not ok and "120" in reason


def test_check_user_feature_admin_allows_all(user_db):
    """管理员: 全部功能放行, 走 99 级上限。"""
    u = _mk_user("feat_admin", role="admin")
    uid = u["id"]
    for feat in ("base_parse", "batch_scrape", "export_csv", "live_monitor",
                 "live_record", "im_bot", "ai_copywriting"):
        ok, reason, limits = user_auth.check_user_feature(uid, feat)
        assert ok, "管理员应放行 %s: %s" % (feat, reason)
    assert limits.get("record_max_minutes") == 99999


def test_check_user_feature_unknown_user(user_db):
    ok, reason, limits = user_auth.check_user_feature("u_nobody", "base_parse")
    assert not ok
    assert reason
    assert limits == {}


# ------------------------------------------------------------------ 账号绑定上限

def test_check_account_binding_limit(user_db):
    """绑定账号数达上限即拒绝 (VIP0 上限 1 / VIP1 上限 5)。"""
    vip0 = _mk_user("bind_vip0")
    ok, reason = user_auth.check_account_binding_limit(vip0["id"], 0)
    assert ok and reason == ""
    ok, reason = user_auth.check_account_binding_limit(vip0["id"], 1)
    assert not ok and "上限" in reason

    vip1 = _mk_user("bind_vip1", vip_level=1)
    ok, reason = user_auth.check_account_binding_limit(vip1["id"], 4)
    assert ok and reason == ""
    ok, reason = user_auth.check_account_binding_limit(vip1["id"], 5)
    assert not ok and "上限" in reason


def test_check_account_binding_limit_admin_unbounded(user_db):
    u = _mk_user("bind_admin", role="admin")
    ok, reason = user_auth.check_account_binding_limit(u["id"], 999)
    assert ok and reason == ""


# ------------------------------------------------------------------ 密码哈希

def test_hash_verify_password_roundtrip():
    """加盐哈希往返: 正确密码通过, 错误密码与畸形哈希都拒绝。"""
    hashed = user_auth.hash_password("correct horse")
    assert hashed != "correct horse"
    # P2-6 (2026-11-06): 轮数按 OWASP 建议提升到 600k (旧 100k 哈希仍兼容)
    assert hashed.startswith("pbkdf2:sha256:600000:")
    assert user_auth.verify_password("correct horse", hashed)
    assert not user_auth.verify_password("wrong horse", hashed)
    assert not user_auth.verify_password("correct horse", "not-a-hash")
    assert not user_auth.verify_password("correct horse", "")
    # 每次加不同的盐 -> 同一密码两次哈希结果不同, 但都能验过
    other = user_auth.hash_password("correct horse")
    assert other != hashed
    assert user_auth.verify_password("correct horse", other)


# ------------------------------------------------------------------ Token

def test_user_token_roundtrip(user_db):
    """Token 签发/校验往返: 校验通过并拿回用户信息。"""
    u = _mk_user("token_user")
    token = user_auth.create_user_token(u["id"], expire_days=1)
    assert token.startswith("saas.%s." % u["id"])
    got = user_auth.verify_user_token(token)
    assert got is not None
    assert got["id"] == u["id"]


def test_user_token_expired(user_db):
    """过期 Token: 校验失败返回 None。"""
    u = _mk_user("token_expired")
    expired = user_auth.create_user_token(u["id"], expire_days=-1)
    assert user_auth.verify_user_token(expired) is None


def test_user_token_tampered(user_db):
    """签名被改过的 Token: 校验失败。"""
    u = _mk_user("token_tampered")
    token = user_auth.create_user_token(u["id"], expire_days=1)
    assert user_auth.verify_user_token(token[:-1] + ("a" if token[-1] != "a" else "b")) is None
    assert user_auth.verify_user_token("saas.garbage.0.0") is None
    assert user_auth.verify_user_token("not-a-token") is None
    assert user_auth.verify_user_token("") is None


def test_user_token_disabled_user_rejected(user_db):
    """用户被停用: Token 立即失效。"""
    u = _mk_user("token_disabled")
    token = user_auth.create_user_token(u["id"], expire_days=1)
    assert user_auth.verify_user_token(token) is not None
    conn = sqlite3.connect(str(user_db))
    try:
        conn.execute("UPDATE users SET status = 'disabled' WHERE id = ?", (u["id"],))
        conn.commit()
    finally:
        conn.close()
    assert user_auth.verify_user_token(token) is None


def test_user_token_unknown_user(user_db):
    """Token 指向不存在的用户: 校验失败。"""
    token = user_auth.create_user_token("u_ghost", expire_days=1)
    assert user_auth.verify_user_token(token) is None


# ------------------------------------------------------------------ 等级到期降级

def test_expired_vip_downgrades_to_vip0(user_db):
    """会员到期: 自动降级为 VIP0, 高级功能随之收回。"""
    u = _mk_user("vip_expire", vip_level=2)
    uid = u["id"]
    assert user_auth.check_user_feature(uid, "im_bot")[0]

    conn = sqlite3.connect(str(user_db))
    try:
        conn.execute(
            "UPDATE users SET vip_expire_at = ? WHERE id = ?",
            (time.time() - 10, uid))
        conn.commit()
    finally:
        conn.close()

    ok, reason, _ = user_auth.check_user_feature(uid, "im_bot")
    assert not ok, "到期后不该还能用 im_bot"
    assert reason
