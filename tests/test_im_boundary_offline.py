# -*- coding: utf-8 -*-
"""IM 发送边界离线回归（REQ-5.1 ~ 5.3）：零外发、默认 dry-run、白名单口径。"""
import asyncio

import pytest
from fastapi import HTTPException

from console import api as apimod
from console.im import IMClient, IMError


class _Cfg:
    def __init__(self, values=None):
        self.values = values or {}

    def get(self, path, default=None):
        return self.values.get(path, default)


def test_http_send_is_rejected_without_network():
    """HTTP 直发已按 IM_SEND_ROADMAP (2026-10-20) 放行——真实发送改走
    POST /v1/message/send；发送边界相应变为：未初始化 (未 async with) 的
    客户端在构造请求体之前即被拒绝，仍然零外发。"""
    client = IMClient({"sessionid": "x"}, "1")
    with pytest.raises(IMError, match="客户端未初始化"):
        asyncio.run(client.send("cid", 1, "hello"))
    # 拦截发生在获取网络客户端之前：没有任何网络客户端被使用
    assert client._c is None


def test_resolve_defaults_to_dry_run():
    model = apimod.AutoReplyResolveIn()
    assert model.dry_run is True
    assert model.confirm is False


def test_resolve_send_without_confirm_400(monkeypatch):
    class _Store2:
        def query_one(self, *_a, **_k):
            return {"id": 1, "account_id": "a", "peer_uid": "p",
                    "conversation_id": "c", "out_text": "hi"}

    monkeypatch.setattr(apimod, "_store", lambda: _Store2())
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.im_auto_reply_resolve(1, apimod.AutoReplyResolveIn(
            action="send", dry_run=False, confirm=False)))
    assert ei.value.status_code == 400
    assert "confirm=true" in str(ei.value.detail)


def test_auto_reply_model_accepts_dry_run():
    assert apimod.AutoReplyIn(dry_run=False).dry_run is False


def test_autodm_effective_config_is_closed_by_default(monkeypatch):
    monkeypatch.setattr(apimod, "_settings", lambda: _Cfg({}))
    monkeypatch.setattr(apimod.livemod, "live_cfg",
                        lambda _get, _group: {"enabled": True,
                                              "dry_run": False,
                                              "room_scope": "all"})
    cfg = apimod._le_cfg_effective("autodm")
    assert cfg["enabled"] is False
    assert cfg["dry_run"] is True


def test_autodm_effective_config_respects_explicit(monkeypatch):
    monkeypatch.setattr(apimod, "_settings", lambda: _Cfg({
        "live.autodm.enabled": True,
        "live.autodm.dry_run": False,
    }))
    monkeypatch.setattr(apimod.livemod, "live_cfg",
                        lambda _get, _group: {"enabled": True,
                                              "dry_run": False,
                                              "room_scope": "all"})
    cfg = apimod._le_cfg_effective("autodm")
    assert cfg["enabled"] is True
    assert cfg["dry_run"] is False


def test_room_scope_list_is_rejected(monkeypatch):
    monkeypatch.setattr(apimod, "_settings", lambda: _Cfg({}))

    def _no_set(*_a, **_k):
        raise AssertionError("校验失败时不应写库")

    monkeypatch.setattr(_Cfg, "set", _no_set, raising=False)
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.le_auto_dm_put(
            apimod.AutoDmCfgIn(room_scope=["123"])))
    assert ei.value.status_code == 400
    assert "白名单未实现" in str(ei.value.detail)


def test_send_gate_defaults_to_dry_run():
    from console.im_send import IMSender

    sender = IMSender({"sessionid": "x"}, "1",
                      settings_get=lambda _p, d=None: d)
    st = sender.gate.check(dry_run=True, confirm=False,
                           conv_key="c", chars=5)
    assert st["dry_run"] is True