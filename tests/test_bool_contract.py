# -*- coding: utf-8 -*-
"""T0-3 / T0-4 离线回归：``confirm`` 严格解析 + 真发三层闸门。

覆盖 ADR-B 的 7 类输入语义，以及三处发送路径、``library_clear``、
``plugins/import`` 的拦截出口。全部用例零外发：真实发送路径要么在
参数解析阶段 400，要么在闸门阶段 403/428，绝不进入网络链路。
"""
from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from console import api as apimod
from console.boolq import as_bool


class _Cfg:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, path, default=None):
        return self.values.get(path, default)


class _Store:
    """最小 Store 替身：只承接审计写入。"""

    def __init__(self):
        self.submits = []
        self.flush_calls = 0

    async def submit(self, sql, args):
        self.submits.append((sql, tuple(args)))

    async def flush(self):
        self.flush_calls += 1

    def query_one(self, *_a, **_k):
        return None

    def list(self):
        return []

    def default(self):
        return None

    def library_stats(self):
        return {"total": 0, "by_kind": {}}


def _install(monkeypatch, cfg=None):
    st = _Store()
    monkeypatch.setattr(apimod, "_store", lambda: st)
    monkeypatch.setattr(apimod, "_settings", lambda: _Cfg(cfg or {}))
    return st


def _blocked_events(st):
    out = []
    for _sql, args in st.submits:
        if args[1] == "im.send_blocked":
            out.append(json.loads(args[2]))
    return out


# ---------------------------------------------------------------- ADR-B
@pytest.mark.parametrize("value,expected", [
    (True, True), (False, False),
    (1, True), (0, False),
    ("true", True), ("false", False),
    ("TRUE", True), ("  False  ", False),
    ("1", True), (" 0 ", False),
])
def test_as_bool_accepts_legal_forms(value, expected):
    assert as_bool(value, "confirm", not expected) is expected


@pytest.mark.parametrize("value", ["yes", "on", "fals", "no", 2, {}, [], 1.0])
def test_as_bool_rejects_unknown_forms(value):
    with pytest.raises(ValueError) as ei:
        as_bool(value, "confirm", False)
    assert "confirm" in str(ei.value)


def test_as_bool_null_uses_default():
    assert as_bool(None, "dry_run", True) is True
    assert as_bool(None, "confirm", False) is False


# ------------------------------------------------- ADR-A 闸门判定（纯函数）
def test_gate_dry_run_short_circuits_before_settings(monkeypatch):
    def _boom():
        raise AssertionError("dry_run 分支不得读设置")

    monkeypatch.setattr(apimod, "_settings", _boom)
    result = apimod._im_send_gate(dry_run=True, confirm=False)
    assert result["allowed"] is True
    assert result["layer"] == "dry_run"


def test_gate_layer_order(monkeypatch):
    st = _install(monkeypatch, {"security.allow_write": False,
                                "im.kill_switch": False})
    r = apimod._im_send_gate(dry_run=False, confirm=False)
    assert (r["allowed"], r["layer"]) == (False, "confirm")

    r = apimod._im_send_gate(dry_run=False, confirm=True)
    assert (r["allowed"], r["layer"]) == (False, "allow_write")

    monkeypatch.setattr(apimod, "_settings", lambda: _Cfg({
        "security.allow_write": True, "im.kill_switch": True}))
    r = apimod._im_send_gate(dry_run=False, confirm=True)
    assert (r["allowed"], r["layer"]) == (False, "kill_switch")

    monkeypatch.setattr(apimod, "_settings", lambda: _Cfg({
        "security.allow_write": True, "im.kill_switch": False,
        "im.allow_protocol_send": False}))
    r = apimod._im_send_gate(dry_run=False, confirm=True)
    assert (r["allowed"], r["layer"]) == (False, "authorization")

    monkeypatch.setattr(apimod, "_settings", lambda: _Cfg({
        "security.allow_write": True, "im.kill_switch": False,
        "im.allow_protocol_send": True}))
    r = apimod._im_send_gate(dry_run=False, confirm=True)
    assert r["allowed"] is True and r["layer"] == "all"


# ------------------------------------------------- POST /api/im/send
_SEND_CFG = {"security.allow_write": True, "im.kill_switch": False,
             "im.allow_protocol_send": True}


@pytest.mark.parametrize("confirm", [None, False, "false", "0", 0, " FALSE "])
def test_im_send_false_confirm_blocks_428(monkeypatch, confirm):
    st = _install(monkeypatch, _SEND_CFG)
    body = {"dry_run": False, "confirm": confirm, "text": "hi",
            "peer_uid": "1", "account_id": "acc1"}
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.im_send(body))
    assert ei.value.status_code == 428
    assert "confirm" in str(ei.value.detail)
    events = _blocked_events(st)
    assert events and events[-1]["layer"] == "confirm"
    assert events[-1]["account_id"] == "acc1"


@pytest.mark.parametrize("confirm", ["yes", "on", "fals", 2, {}])
def test_im_send_invalid_confirm_400(monkeypatch, confirm):
    st = _install(monkeypatch, _SEND_CFG)
    body = {"dry_run": False, "confirm": confirm, "text": "hi",
            "peer_uid": "1", "account_id": "acc1"}
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.im_send(body))
    assert ei.value.status_code == 400
    assert "confirm" in str(ei.value.detail)
    assert _blocked_events(st) == []


def test_im_send_confirm_true_hits_allow_write(monkeypatch):
    st = _install(monkeypatch, {"security.allow_write": False,
                                "im.kill_switch": False})
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.im_send({"dry_run": False, "confirm": True,
                                    "text": "hi", "peer_uid": "1",
                                    "account_id": "acc1"}))
    assert ei.value.status_code == 403
    assert "allow_write" in str(ei.value.detail)
    assert _blocked_events(st)[-1]["layer"] == "allow_write"


def test_im_send_missing_authorization_403(monkeypatch):
    st = _install(monkeypatch, {"security.allow_write": True,
                                "im.kill_switch": False})
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.im_send({"dry_run": False, "confirm": "true",
                                    "text": "hi", "peer_uid": "1",
                                    "account_id": "acc1"}))
    assert ei.value.status_code == 403
    assert "authorization" in str(ei.value.detail)
    assert _blocked_events(st)[-1]["layer"] == "authorization"


# -------------------------------------------- POST /api/im/send_to_uid
@pytest.mark.parametrize("confirm", [None, "false", "0", 0])
def test_send_to_uid_false_confirm_blocks_428(monkeypatch, confirm):
    st = _install(monkeypatch, _SEND_CFG)
    body = {"dry_run": False, "confirm": confirm, "text": "hi",
            "peer_uid": "9", "account_id": "acc1"}
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.im_send_to_uid(body))
    assert ei.value.status_code == 428
    assert _blocked_events(st)[-1]["layer"] == "confirm"


@pytest.mark.parametrize("confirm", ["yes", "on", 2, {}])
def test_send_to_uid_invalid_confirm_400(monkeypatch, confirm):
    st = _install(monkeypatch, _SEND_CFG)
    body = {"dry_run": False, "confirm": confirm, "text": "hi",
            "peer_uid": "9", "account_id": "acc1"}
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.im_send_to_uid(body))
    assert ei.value.status_code == 400
    assert "confirm" in str(ei.value.detail)
    assert _blocked_events(st) == []


# ----------------------------------------------- POST /api/im/send_bulk
def test_bulk_model_string_false_is_false():
    assert apimod.BulkSendIn(confirm="false").confirm is False
    assert apimod.BulkSendIn(confirm="0").confirm is False
    assert apimod.BulkSendIn().confirm is False
    assert apimod.BulkSendIn().dry_run is True


def test_bulk_model_rejects_unknown_confirm():
    with pytest.raises(ValidationError) as ei:
        apimod.BulkSendIn(confirm="yes")
    assert "confirm" in str(ei.value)


# ------------------------------------------------- auto_reply resolve 模型
def test_auto_reply_model_strict_bool_and_defaults():
    m = apimod.AutoReplyResolveIn(confirm="false", dry_run="false")
    assert m.confirm is False and m.dry_run is False
    assert apimod.AutoReplyResolveIn().dry_run is True
    assert apimod.AutoReplyResolveIn().confirm is False
    nulls = apimod.AutoReplyResolveIn(confirm=None, dry_run=None)
    assert nulls.dry_run is True and nulls.confirm is False
    with pytest.raises(ValidationError) as ei:
        apimod.AutoReplyResolveIn(confirm="yes")
    assert "confirm" in str(ei.value)


def test_auto_reply_openapi_still_boolean():
    props = apimod.AutoReplyResolveIn.model_json_schema()["properties"]
    assert props["dry_run"]["type"] == "boolean"
    assert props["confirm"]["type"] == "boolean"


def test_auto_reply_resolve_confirm_blocked_logs(monkeypatch):
    class _S(_Store):
        def query_one(self, *_a, **_k):
            return {"id": 1, "account_id": "acc1", "peer_uid": "p",
                    "conversation_id": "c", "out_text": "hi"}

    st = _S()
    monkeypatch.setattr(apimod, "_store", lambda: st)
    monkeypatch.setattr(apimod, "_settings", lambda: _Cfg(_SEND_CFG))
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.im_auto_reply_resolve(1, apimod.AutoReplyResolveIn(
            action="send", dry_run=False, confirm=False)))
    assert ei.value.status_code == 400
    assert "confirm=true" in str(ei.value.detail)
    assert _blocked_events(st)[-1]["layer"] == "confirm"


# ------------------------------------------------- POST /api/library/clear
class _LibStore(_Store):
    def __init__(self):
        super().__init__()
        self.deleted = None

    async def library_delete_many(self, ids):
        self.deleted = list(ids)
        return len(ids)


def test_library_clear_ids_requires_confirm(monkeypatch):
    st = _LibStore()
    monkeypatch.setattr(apimod, "_store", lambda: st)
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.library_clear({"ids": [1, 2]}))
    assert ei.value.status_code == 400
    assert "confirm=true" in str(ei.value.detail)
    assert st.deleted is None


@pytest.mark.parametrize("confirm", ["false", "0", 0, False])
def test_library_clear_ids_false_confirm_blocked(monkeypatch, confirm):
    st = _LibStore()
    monkeypatch.setattr(apimod, "_store", lambda: st)
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.library_clear({"ids": [1], "confirm": confirm}))
    assert ei.value.status_code == 400
    assert st.deleted is None


def test_library_clear_ids_invalid_confirm_400(monkeypatch):
    monkeypatch.setattr(apimod, "_store", lambda: _LibStore())
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.library_clear({"ids": [1], "confirm": "yes"}))
    assert ei.value.status_code == 400
    assert "confirm" in str(ei.value.detail)


def test_library_clear_ids_with_confirm_deletes(monkeypatch):
    st = _LibStore()
    monkeypatch.setattr(apimod, "_store", lambda: st)
    out = asyncio.run(apimod.library_clear({"ids": [3, 4],
                                            "confirm": "true"}))
    assert out["ok"] is True and st.deleted == [3, 4]


# ------------------------------------------- POST /api/plugins/import/local
@pytest.mark.parametrize("confirm", [None, "false", "0", 0])
def test_plugin_import_requires_confirm(monkeypatch, confirm):
    _install(monkeypatch)
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.plugins_import_local(
            {"confirm": confirm, "path": "nowhere"}))
    assert ei.value.status_code == 428


def test_plugin_import_invalid_confirm_400(monkeypatch):
    _install(monkeypatch)
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.plugins_import_local({"confirm": "yes"}))
    assert ei.value.status_code == 400
    assert "confirm" in str(ei.value.detail)