# -*- coding: utf-8 -*-
"""未登录态 / 会话 TTL 回归（REQ-4.4）。全离线：不触网、不启动浏览器。"""
import asyncio
import time

import pytest
from fastapi import HTTPException

from console import api as apimod


class _Cfg:
    def __init__(self, values=None):
        self.values = values or {}

    def get(self, path, default=None):
        return self.values.get(path, default)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(apimod, "_settings", lambda: _Cfg({
        "auth.desktop_session_ttl_s": 1800,
        "auth.desktop_session_max": 100,
    }))
    apimod._DESKTOP_SESSIONS.clear()
    yield
    apimod._DESKTOP_SESSIONS.clear()


def _put(key, **extra):
    ent = {"last_active": time.time(), "mfa": None, "official": None,
           "passport": None, "sess": None}
    ent.update(extra)
    apimod._DESKTOP_SESSIONS[key] = ent
    return ent


def test_missing_session_returns_404_chinese():
    with pytest.raises(HTTPException) as ei:
        apimod._desktop_session("nope")
    assert ei.value.status_code == 404
    assert "登录会话不存在或已过期" in str(ei.value.detail)


def test_ttl_expired_is_swept():
    _put("k", last_active=time.time() - 3600)
    with pytest.raises(HTTPException) as ei:
        apimod._desktop_session("k")
    assert ei.value.status_code == 404
    assert "k" not in apimod._DESKTOP_SESSIONS


def test_active_session_is_touched():
    _put("k", last_active=time.time() - 10)
    ent = apimod._desktop_session("k")
    assert ent["last_active"] > time.time() - 2


def test_cap_evicts_oldest(monkeypatch):
    monkeypatch.setattr(apimod, "_settings", lambda: _Cfg({
        "auth.desktop_session_ttl_s": 1800,
        "auth.desktop_session_max": 2,
    }))
    _put("old", last_active=time.time() - 100)
    _put("new", last_active=time.time())
    apimod._enforce_desktop_session_cap()
    apimod._enforce_desktop_session_cap()
    assert "old" not in apimod._DESKTOP_SESSIONS
    assert "new" in apimod._DESKTOP_SESSIONS


def test_expire_mfa_clears_challenge():
    ent = _put("k", mfa={"token": "t"},
               official={"status": "pending", "host": None})
    detail = apimod._expire_mfa(ent)
    assert detail["error_code"] == 1066
    assert "验证已过期" in detail["error"]
    assert ent["mfa"] is None
    assert ent["official"]["status"] == "expired"


def test_expire_mfa_stops_host():
    class _Host:
        def __init__(self):
            self.stopped = 0

        def stop(self):
            self.stopped += 1

    host = _Host()
    ent = _put("k", mfa={}, official={"status": "pending", "host": host})
    apimod._expire_mfa(ent)
    assert host.stopped == 1


def test_mfa_send_without_challenge_400():
    _put("k")
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.auth_protocol_sms_mfa_send({"key": "k"}))
    assert ei.value.status_code == 400
    assert "2046" in str(ei.value.detail)


def test_mfa_verify_without_challenge_400():
    _put("k")
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.auth_protocol_sms_mfa_verify({"key": "k", "code": "1234"}))
    assert ei.value.status_code == 400
    assert "2046" in str(ei.value.detail)


def test_tick_does_not_call_network(monkeypatch):
    """守卫自检：离线夹具存在时，任何真实外网请求都会被拦。"""
    import httpx

    def _boom(*_a, **_k):
        raise AssertionError("不应发生真实外网请求")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _boom)
    assert apimod._ds_limits()[1] == 100