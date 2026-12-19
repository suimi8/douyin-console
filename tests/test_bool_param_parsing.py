# -*- coding: utf-8 -*-
"""API 层布尔参数解析回归 (ADR-B 严格解析)。

背景
----
``bool("false")`` 在 Python 里是 ``True`` —— 这正是「字符串 false 被当成
真发许可 / 真确认」的根因。本文件锁住三条契约:

1. **解析层** ``_as_bool_or_400`` / ``as_bool``: 合法的布尔写法一律解析成
   正确的 ``bool``; 非法写法 → ``400`` 且错误信息含**字段名**; 缺省 → 走
   **安全默认** (``confirm`` 缺省 ``False``, ``dry_run`` 缺省 ``True``)。
2. **模型层**: 走 Pydantic 的请求模型 (``confirm`` / ``dry_run`` / ``force``
   / ``perform``) 同样只接受严格写法 —— ``"false"`` 必须解析成 ``False``,
   ``"yes"`` / ``"on"`` 这类含混写法直接判非法。
3. **端点层**: ``POST /api/live/chat/send`` 的 ``confirm`` 曾经用
   ``bool(body.get("confirm", False))`` —— 传 ``{"confirm": "false"}``
   会被当成 True, **绕过「需用户显式确认」直接把评论发出去**。这里锁死
   「字符串 false ≠ 确认」。

全部用例零外发: 被测端点在真发之前就被闸门拦下, 不会触网。
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from console import api as apimod
from console.boolq import as_bool


# ---------------------------------------------------------------- 解析层
class _Cfg:
    """最小设置替身: 只提供 ``get(path, default)``。"""

    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, path, default=None):
        return self.values.get(path, default)


@pytest.mark.parametrize("value,expected", [
    (True, True), (False, False),
    (1, True), (0, False),
    ("true", True), ("false", False),
    ("TRUE", True), ("  False  ", False),
    ("1", True), (" 0 ", False),
])
def test_as_bool_or_400_accepts_legal_forms(value, expected):
    """合法写法 → 解析成正确的 bool, 不抛错。"""
    assert apimod._as_bool_or_400(value, "confirm", False) is expected


def test_as_bool_or_400_string_false_is_not_true():
    """**核心契约**: 字符串 "false" 必须解析成 False, 绝不能是 True。

    旧实现 ``bool(body.get("confirm", False))`` 在这里返回 True,
    等于「用户说 false, 系统当成同意」。
    """
    assert apimod._as_bool_or_400("false", "confirm", False) is False
    assert as_bool("false", "confirm", False) is False


@pytest.mark.parametrize("value", ["yes", "on", "no", "off", "maybe",
                                   "yes-please", 2, {}, [], 1.0])
def test_as_bool_or_400_rejects_unknown_forms(value):
    """非法写法 → 400, 且错误信息含字段名 (便于前端定位)。"""
    with pytest.raises(HTTPException) as ei:
        apimod._as_bool_or_400(value, "confirm", False)
    assert ei.value.status_code == 400
    assert "confirm" in str(ei.value.detail)


def test_as_bool_or_400_default_is_used_when_value_is_none():
    """缺省/None → 走安全默认: confirm=False, dry_run=True。"""
    assert apimod._as_bool_or_400(None, "confirm", False) is False
    assert apimod._as_bool_or_400(None, "dry_run", True) is True


def test_as_bool_rejects_ambiguous_tokens():
    """ADR-B 契约: 只认 true/1/false/0, "yes"/"no"/"on" 一律判非法。

    (boolq.as_bool 的既有约定, 这里显式锁住, 防止被悄悄放宽。)
    """
    for token in ("yes", "no", "on", "off", "fals"):
        with pytest.raises(ValueError) as ei:
            as_bool(token, "confirm", False)
        assert "confirm" in str(ei.value)


# ---------------------------------------------------------------- 模型层
def test_bulk_send_model_parses_strict_bools():
    m = apimod.BulkSendIn(confirm="false", dry_run="false",
                           allow_create="false")
    assert m.confirm is False
    assert m.dry_run is False
    assert m.allow_create is False
    # 缺省: dry_run 缺省 True(只预览), confirm 缺省 False
    d = apimod.BulkSendIn()
    assert d.dry_run is True
    assert d.confirm is False


def test_pc_session_model_parses_strict_bools():
    assert apimod.PcSessionIn(dry_run="false").dry_run is False
    assert apimod.PcSessionIn().dry_run is True
    with pytest.raises(ValidationError) as ei:
        apimod.PcSessionIn(dry_run="yes")
    assert "dry_run" in str(ei.value)


def test_im_session_import_models_parse_strict_bools():
    assert apimod.ImSessionImportIn(dry_run="false").dry_run is False
    assert apimod.ImSessionImportIn(
        create_if_missing="false").create_if_missing is False
    assert apimod.ImSessionImportStrong(dry_run="false").dry_run is False
    assert apimod.ImSessionImportStrong(create="false").create is False
    with pytest.raises(ValidationError) as ei:
        apimod.ImSessionImportIn(dry_run="on")
    assert "dry_run" in str(ei.value)


def test_confirm_gated_models_parse_strict_bools():
    """高危 confirm 门禁模型: 字符串 false → False, 含混写法 → 判非法。"""
    assert apimod.SettingsPatch(patch={}, confirm="false").confirm is False
    assert apimod.PluginInstallIn(confirm="false").confirm is False
    assert apimod.MarketInstallIn(plugin_id="p", confirm="false").confirm is False
    assert apimod.GithubImportIn(repo="o/r", confirm="false").confirm is False
    assert apimod.LotteryJoinIn(room_id="1", lottery_id="2", anchor_id="3",
                                confirm="false").confirm is False
    for model, kwargs in (
        (apimod.SettingsPatch, {"patch": {}}),
        (apimod.PluginInstallIn, {}),
        (apimod.MarketInstallIn, {"plugin_id": "p"}),
        (apimod.GithubImportIn, {"repo": "o/r"}),
        (apimod.LotteryJoinIn, {"room_id": "1", "lottery_id": "2",
                                "anchor_id": "3"}),
    ):
        with pytest.raises(ValidationError) as ei:
            model(confirm="yes", **kwargs)
        assert "confirm" in str(ei.value)


def test_force_and_perform_models_parse_strict_bools():
    assert apimod.ImResolveIn(force="false").force is False
    assert apimod.ImResolveIn().force is False
    assert apimod.LotteryEvaluateIn(perform="false").perform is False
    assert apimod.LotteryEvaluateIn().perform is False
    with pytest.raises(ValidationError) as ei:
        apimod.LotteryEvaluateIn(perform="yes")
    assert "perform" in str(ei.value)


def test_openapi_schema_stays_boolean():
    """BeforeValidator 不应把 OpenAPI 的 boolean 契约改成 string。"""
    props = apimod.BulkSendIn.model_json_schema()["properties"]
    for field in ("confirm", "dry_run", "allow_create"):
        assert props[field]["type"] == "boolean"
    props = apimod.LotteryEvaluateIn.model_json_schema()["properties"]
    assert props["perform"]["type"] == "boolean"


def test_tristate_patch_fields_keep_none_and_reject_ambiguous():
    """三态字段 (None=本次不修改): None 必须仍是 None, 不能被当成默认值。

    同时 ``"yes"`` / ``"no"`` 这类含混写法要判非法 —— Pydantic lax 模式
    默认把它们当布尔, 那正是绕过。
    """
    assert apimod.CommentAIConfigIn(dry_run=None).dry_run is None
    assert apimod.CommentAIConfigIn(dry_run="false").dry_run is False
    assert apimod.CommentAIConfigIn(auto_send="true").auto_send is True
    assert apimod.AutoReplyIn(dry_run=None).dry_run is None
    assert apimod.AutoReplyIn(dry_run="false").dry_run is False
    with pytest.raises(ValidationError) as ei:
        apimod.CommentAIConfigIn(dry_run="yes")
    assert "dry_run" in str(ei.value)
    with pytest.raises(ValidationError) as ei:
        apimod.AutoReplyIn(dry_run="no")
    assert "dry_run" in str(ei.value)


# ---------------------------------------------------------------- 端点层
class _Store:
    """最小 Store 替身: 记录审计事件, 不落库。"""

    def __init__(self):
        self.events = []

    async def log_event(self, topic, payload):
        self.events.append((topic, payload))

    def query_one(self, *_a, **_k):
        return None


class _Account:
    account_id = "acc-1"


@pytest.fixture()
def live_env(monkeypatch):
    """把 live/chat/send 依赖的设置/账号/审计换成替身 (零外发)。"""
    store = _Store()
    monkeypatch.setattr(apimod, "_store", lambda: store)
    monkeypatch.setattr(apimod, "_settings",
                        lambda: _Cfg({"live.require_comment_approval": True,
                                      # P2-12 (2026-11-06): live_chat_send 已接入
                                      # 五层闸门, confirm=True 之外还要这三层放行。
                                      "security.allow_write": True,
                                      "im.kill_switch": False,
                                      "im.allow_protocol_send": True}))
    monkeypatch.setattr(apimod, "client_for",
                        lambda account_id: (None, _Account()))
    return store


def _send(body):
    return asyncio.run(apimod.live_chat_send(body))


def test_live_chat_send_string_false_does_not_bypass_confirmation(live_env):
    """**核心回归**: ``{"confirm": "false"}`` 不得被当成 True。

    旧实现 ``bool(body.get("confirm", False))`` → True → 直接真发,
    绕过「需用户显式确认」。修复后必须回到待确认分支, 且不发出任何评论。
    """
    out = _send({"room_id": "123", "text": "你好", "confirm": "false"})
    assert out["status"] == "pending_approval"
    assert out["need_confirm"] is True
    assert live_env.events == []          # 没走到真发, 没有任何审计写入


def test_live_chat_send_missing_confirm_is_pending(live_env):
    """缺省 confirm → 安全默认 False → 待确认, 不真发。"""
    out = _send({"room_id": "123", "text": "你好"})
    assert out["status"] == "pending_approval"
    assert live_env.events == []


def test_live_chat_send_true_confirm_sends(live_env):
    """显式 True → 通过确认门禁并落审计 (产品当前无真实发送, audit_only)。"""
    out = _send({"room_id": "123", "text": "你好", "confirm": True})
    assert out["status"] == "audit_only"
    assert [t for t, _p in live_env.events] == ["live.chat_send"]


def test_live_chat_send_string_true_confirm_sends(live_env):
    """字符串 "true" 是合法写法 → 解析成 True → 通过确认门禁 (audit_only)。"""
    out = _send({"room_id": "123", "text": "你好", "confirm": "true"})
    assert out["status"] == "audit_only"


def test_live_chat_send_invalid_confirm_is_400(live_env):
    """非法写法 → 400 且信息含字段名, 不真发。"""
    with pytest.raises(HTTPException) as ei:
        _send({"room_id": "123", "text": "你好", "confirm": "yes-please"})
    assert ei.value.status_code == 400
    assert "confirm" in str(ei.value.detail)
    assert live_env.events == []
