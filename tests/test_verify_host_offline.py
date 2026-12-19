# -*- coding: utf-8 -*-
"""官方验证通道离线用例：白名单、头剥离、缺字段 400、1066、零短信。"""
import asyncio
import pathlib
import time

import pytest
from fastapi import HTTPException

from console import api as apimod
from console import verify_official as vo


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
        "auth.verify_official_enabled": True,
    }))
    apimod._DESKTOP_SESSIONS.clear()
    yield
    apimod._DESKTOP_SESSIONS.clear()


def test_proxy_rejects_unknown_host():
    proxy = vo.make_proxy(None)
    with pytest.raises(RuntimeError, match="拒绝代理未知主机"):
        proxy({"url": "https://evil.example.com/x", "method": "GET"})


def test_proxy_rejects_non_https():
    proxy = vo.make_proxy(None)
    with pytest.raises(RuntimeError, match="拒绝代理未知主机"):
        proxy({"url": "http://imdesktop.douyin.com/x", "method": "GET"})


def test_strip_ticket_headers():
    safe = vo._safe_headers({"set-cookie": "sid=1", "bd-ticket-guard-1": "x",
                             "content-type": "application/json"})
    assert safe == {"content-type": "application/json"}


def test_module_never_sends_sms():
    src = pathlib.Path(vo.__file__).read_text(encoding="utf-8")
    assert "mfa_send_code" not in src
    assert "/passport/web/send_code" not in src
    assert "validate_code" not in src


def test_official_start_missing_binding_400():
    apimod._DESKTOP_SESSIONS["k"] = {
        "last_active": time.time(), "mfa": {"biz_params": {}},
        "official": None, "passport": None, "sess": None,
    }
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.auth_official_start(None, {"key": "k"}))
    assert ei.value.status_code == 400
    assert "std_verify_flow_id" in str(ei.value.detail)


def test_official_start_without_challenge_400():
    apimod._DESKTOP_SESSIONS["k"] = {
        "last_active": time.time(), "mfa": None,
        "official": None, "passport": None, "sess": None,
    }
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.auth_official_start(None, {"key": "k"}))
    assert ei.value.status_code == 400
    assert "2046" in str(ei.value.detail)


def test_official_disabled_400(monkeypatch):
    monkeypatch.setattr(apimod, "_settings", lambda: _Cfg({
        "auth.desktop_session_ttl_s": 1800,
        "auth.desktop_session_max": 100,
        "auth.verify_official_enabled": False,
    }))
    apimod._DESKTOP_SESSIONS["k"] = {
        "last_active": time.time(), "mfa": {"biz_params": {"std_verify_token": "t"}},
        "official": None, "passport": None, "sess": None,
    }
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.auth_official_start(None, {"key": "k"}))
    assert ei.value.status_code == 400
    assert "未启用" in str(ei.value.detail)


def test_official_poll_without_flow_400():
    apimod._DESKTOP_SESSIONS["k"] = {
        "last_active": time.time(), "mfa": None,
        "official": None, "passport": None, "sess": None,
    }
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.auth_official_poll({"key": "k"}))
    assert ei.value.status_code == 400
    assert "没有进行中的官方验证" in str(ei.value.detail)


def test_official_cancel_idempotent():
    apimod._DESKTOP_SESSIONS["k"] = {
        "last_active": time.time(), "mfa": {"x": 1},
        "official": None, "passport": None, "sess": None,
    }
    out = asyncio.run(apimod.auth_official_cancel({"key": "k"}))
    assert out == {"ok": True, "cancelled": True}
    assert apimod._DESKTOP_SESSIONS["k"]["mfa"] == {"x": 1}


def test_replay_without_token_reports_error():
    class _PP:
        pass

    out = vo.replay_qr_login(_PP(), {"biz_params": {}}, "dev")
    assert out["ok"] is False
    assert "扫码 token" in out["error"]


def test_stop_all_hosts_is_safe_when_empty():
    assert vo.stop_all_official_hosts() >= 0