# -*- coding: utf-8 -*-
"""多渠道卡片告警（飞书/钉钉/企微/通用 + 降级 + SSRF）与批量 Doctor 体检测试。"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from console import accounts as acc_mod
from console import alerting as alert_mod
from console import api as api_mod
from console import netguard
from console.auth import current_user_var
from console.platforms import get_platform_registry
from console.routes import alerts_ext


def _make_test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(alerts_ext.router)
    return app


def test_detect_webhook_channel() -> None:
    assert alert_mod.detect_webhook_channel("https://open.feishu.cn/open-apis/bot/v2/hook/abc") == "feishu"
    assert alert_mod.detect_webhook_channel("https://open.larksuite.com/open-apis/bot/v2/hook/xyz") == "feishu"
    assert alert_mod.detect_webhook_channel("https://oapi.dingtalk.com/robot/send?access_token=123") == "dingtalk"
    assert alert_mod.detect_webhook_channel("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=123") == "wecom"
    assert alert_mod.detect_webhook_channel("https://hooks.example.com/notify") == "generic"
    assert alert_mod.detect_webhook_channel("") == "generic"


def test_build_webhook_payload_channels_and_feishu_colors() -> None:
    color_cases = [
        ("critical", "red"),
        ("bad", "red"),
        ("warn", "orange"),
        ("ok", "green"),
        ("info", "blue"),
        ("custom", "blue"),
    ]
    for sev, expected_color in color_cases:
        item = {
            "key": "gift_burst",
            "label": "礼物爆发告警",
            "severity": sev,
            "room_id": "room_1001",
            "value": 8800,
            "unit": "音币",
            "ts": 1700000000,
            "summary": {"online": 120, "nested": {"skip": 1}},
        }
        p = alert_mod.build_webhook_payload("feishu", item)
        assert p["msg_type"] == "interactive"
        assert p["card"]["header"]["template"] == expected_color
        assert p["card"]["header"]["title"]["content"] == "礼物爆发告警"
        assert any("8800" in str(el) for el in p["card"]["elements"])

    fb = alert_mod.build_feishu_text_fallback({"label": "测试标题", "severity": "warn", "content": "正文内容"})
    assert fb["msg_type"] == "text"
    assert "测试标题" in fb["content"]["text"]
    assert "正文内容" in fb["content"]["text"]

    dt = alert_mod.build_webhook_payload("dingtalk", {"label": "钉钉测试", "severity": "critical", "content": "详情"})
    assert dt["msgtype"] == "markdown"
    assert dt["markdown"]["title"] == "钉钉测试"
    assert "详情" in dt["markdown"]["text"]

    wc = alert_mod.build_webhook_payload("wecom", {"label": "企微测试", "severity": "ok", "content": "恢复"})
    assert wc["msgtype"] == "markdown"
    assert "企微测试" in wc["markdown"]["content"]
    assert "恢复" in wc["markdown"]["content"]

    gen = alert_mod.build_webhook_payload("generic", {"key": "k1", "value": 10, "summary": {"a": 1, "b": [1, 2]}})
    assert gen == {"key": "k1", "value": 10, "summary": {"a": 1}}


class _FakeResp:
    def __init__(self, status_code: int, body: Dict[str, Any]) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> Dict[str, Any]:
        return self._body


def test_feishu_card_rejected_auto_fallback_to_text(monkeypatch: pytest.MonkeyPatch) -> None:
    sent_payloads: List[Dict[str, Any]] = []
    responses = [
        _FakeResp(200, {"code": 19024, "msg": "interactive card rejected"}),
        _FakeResp(200, {"code": 0, "msg": "success"}),
    ]

    class _FakeClient:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeClient":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, url: str, json: Dict[str, Any]) -> _FakeResp:
            sent_payloads.append({"url": url, "json": json})
            return responses.pop(0)

    monkeypatch.setattr(netguard, "resolved_ips_ok", lambda host: (True, ""))
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    al = alert_mod.Alerter(store=None)  # type: ignore[arg-type]
    url = "https://open.feishu.cn/open-apis/bot/v2/hook/test-token"
    res = asyncio.run(al.test_webhook(url=url, title="卡片降级测试", content="检查文本降级"))

    assert res["ok"] is True
    assert res["channel"] == "feishu"
    assert res["status_code"] == 200
    assert res["fallback_used"] is True
    assert len(sent_payloads) == 2
    assert sent_payloads[0]["json"]["msg_type"] == "interactive"
    assert sent_payloads[1]["json"]["msg_type"] == "text"
    assert "卡片降级测试" in sent_payloads[1]["json"]["content"]["text"]


def test_test_webhook_blocks_ssrf_and_requires_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False

    class _ForbidClient:
        def __init__(self, *a: Any, **kw: Any) -> None:
            nonlocal called
            called = True

    monkeypatch.setattr(httpx, "AsyncClient", _ForbidClient)

    al = alert_mod.Alerter(store=None)  # type: ignore[arg-type]
    for bad_url in (
        "http://127.0.0.1:9999/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://localhost:8080/alert",
        "file:///etc/passwd",
    ):
        r = asyncio.run(al.test_webhook(url=bad_url))
        assert r["ok"] is False, bad_url
        assert r["status_code"] == 0, bad_url
        assert not called, f"SSRF URL {bad_url} must not invoke httpx"

    app = _make_test_app()
    client = TestClient(app)
    resp_unauth = client.post("/api/alerts/test-webhook", json={"url": "http://127.0.0.1:9999"})
    assert resp_unauth.status_code == 401

    tok = current_user_var.set({"id": "tenant-a", "role": "user"})
    try:
        resp_ssrf = client.post("/api/alerts/test-webhook", json={"url": "http://127.0.0.1:9999"})
        assert resp_ssrf.status_code == 200
        data = resp_ssrf.json()
        assert data["ok"] is False
        assert data["status_code"] == 0
        assert not called
    finally:
        current_user_var.reset(tok)


def test_post_test_webhook_uses_configured_default_url(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: List[Dict[str, Any]] = []

    class _OkClient:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_OkClient":
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        async def post(self, url: str, json: Dict[str, Any]) -> _FakeResp:
            sent.append({"url": url, "json": json})
            return _FakeResp(200, {"errcode": 0, "errmsg": "ok"})

    monkeypatch.setattr(netguard, "resolved_ips_ok", lambda host: (True, ""))
    monkeypatch.setattr(httpx, "AsyncClient", _OkClient)

    al = alert_mod.Alerter(store=None)  # type: ignore[arg-type]
    al.webhook_url = "https://oapi.dingtalk.com/robot/send?access_token=abc"
    prev_al = alert_mod.get_alerter()
    alert_mod.set_alerter(al)
    try:
        app = _make_test_app()
        client = TestClient(app)
        tok = current_user_var.set({"id": "admin", "role": "admin"})
        try:
            resp = client.post("/api/alerts/test-webhook", json={"title": "钉钉连通性"})
            assert resp.status_code == 200
            data = resp.json()
            assert data["ok"] is True
            assert data["channel"] == "dingtalk"
            assert data["fallback_used"] is False
            assert len(sent) == 1
            assert sent[0]["json"]["msgtype"] == "markdown"
        finally:
            current_user_var.reset(tok)
    finally:
        alert_mod.set_alerter(prev_al)


def _seed_doctor_store(tmp_path: Path) -> acc_mod.AccountStore:
    st = acc_mod.AccountStore(str(tmp_path / "accounts.json"))
    st.add(
        label="管理员抖音",
        cookies={"sessionid": "secret_dy_admin"},
        account_id="dy_admin",
        owner_id="admin",
        platform="douyin",
    )
    st.add(
        label="管理员小红书",
        cookies={"a1": "secret_xhs_admin", "web_session": "ws1"},
        account_id="xhs_admin",
        owner_id="admin",
        platform="xiaohongshu",
    )
    st.add(
        label="租户A抖音",
        cookies={"sessionid": "secret_dy_ta"},
        account_id="dy_ta",
        owner_id="tenant-a",
        platform="douyin",
    )
    st.add(
        label="租户A小红书",
        cookies={"a1": "secret_xhs_ta", "web_session": "ws2"},
        account_id="xhs_ta",
        owner_id="tenant-a",
        platform="xiaohongshu",
    )
    st.add(
        label="租户B B站",
        cookies={"SESSDATA": "secret_bili_tb"},
        account_id="bili_tb",
        owner_id="tenant-b",
        platform="bilibili",
    )
    return st


def test_platforms_doctor_platform_and_tenant_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = _seed_doctor_store(tmp_path)
    monkeypatch.setattr(acc_mod, "store", lambda: st)
    alerts_ext._DOCTOR_STATE.clear()

    checked_ids: List[str] = []

    async def _fake_dy_check(aid: str) -> Dict[str, Any]:
        checked_ids.append(aid)
        if aid == "dy_admin":
            return {"ok": True, "logged_in": True, "nickname": "抖音大号"}
        return {"ok": False, "logged_in": False, "hint": "Cookie 已失效"}

    class _FakeXhsClient:
        def __init__(self, acct: Any) -> None:
            self.acct = acct

        def check_account(self) -> Dict[str, Any]:
            checked_ids.append(self.acct.account_id)
            if self.acct.account_id == "xhs_ta":
                raise RuntimeError("模拟单账号接口崩溃")
            return {"ok": True, "logged_in": True, "nickname": "小红书大号"}

    class _FakeBiliClient:
        def __init__(self, acct: Any) -> None:
            self.acct = acct

        def check_account(self) -> Dict[str, Any]:
            checked_ids.append(self.acct.account_id)
            return {"ok": True, "logged_in": True, "nickname": "B站UP主"}

    monkeypatch.setattr(api_mod, "account_login_check", _fake_dy_check)
    reg = get_platform_registry()
    monkeypatch.setattr(reg.get("xiaohongshu"), "build_client", lambda acct: _FakeXhsClient(acct))
    monkeypatch.setattr(reg.get("bilibili"), "build_client", lambda acct: _FakeBiliClient(acct))

    app = _make_test_app()
    client = TestClient(app)

    # 1) 未登录 401
    assert client.post("/api/platforms/doctor", json={"platform": "all"}).status_code == 401

    # 2) 红线1 平台隔离：管理员仅选 douyin，即使传入 xhs_admin 也不得检测或返回其他平台账号
    tok = current_user_var.set({"id": "admin", "role": "admin"})
    try:
        checked_ids.clear()
        r_dy = client.post(
            "/api/platforms/doctor",
            json={"platform": "douyin", "account_ids": ["dy_admin", "xhs_admin"]},
        )
        assert r_dy.status_code == 200
        d_dy = r_dy.json()
        assert d_dy["ok"] is True
        assert d_dy["platform"] == "douyin"
        assert [a["account_id"] for a in d_dy["accounts"]] == ["dy_admin"]
        assert checked_ids == ["dy_admin"]
        assert d_dy["summary"] == {"total": 1, "healthy": 1, "expired": 0, "error": 0}
        assert "secret_dy_admin" not in r_dy.text
    finally:
        current_user_var.reset(tok)

    # 3) 租户隔离 + 单账号异常不中断整批 + offline_since 追踪
    tok_ta = current_user_var.set({"id": "tenant-a", "role": "user"})
    try:
        checked_ids.clear()
        r_ta = client.post("/api/platforms/doctor", json={"platform": "all"})
        assert r_ta.status_code == 200
        d_ta = r_ta.json()
        got_ids = {a["account_id"] for a in d_ta["accounts"]}
        assert got_ids == {"dy_ta", "xhs_ta"}
        assert "dy_admin" not in got_ids and "bili_tb" not in got_ids
        assert d_ta["summary"] == {"total": 2, "healthy": 0, "expired": 1, "error": 1}
        by_id = {a["account_id"]: a for a in d_ta["accounts"]}
        assert by_id["dy_ta"]["status"] == "expired"
        assert by_id["dy_ta"]["offline_since"] is not None
        assert by_id["xhs_ta"]["status"] == "error"
        assert by_id["xhs_ta"]["offline_since"] is not None

        # 第二次巡检：offline_since 保持首次掉线时间戳不变
        first_off = by_id["dy_ta"]["offline_since"]
        r_ta2 = client.post("/api/platforms/doctor", json={"platform": "douyin"})
        assert r_ta2.status_code == 200
        d_ta2 = r_ta2.json()
        assert [a["account_id"] for a in d_ta2["accounts"]] == ["dy_ta"]
        assert d_ta2["accounts"][0]["offline_since"] == first_off
    finally:
        current_user_var.reset(tok_ta)
