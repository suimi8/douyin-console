# -*- coding: utf-8 -*-
"""发布前安全与稳定性加固回归单测（logcfg / healthz / health / log rotation）。"""
from __future__ import annotations

import logging
from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient

import console.api as api
from console import logcfg, web_service
from console.store import Store


def test_httpx_url_redacted_and_default_level(monkeypatch):
    monkeypatch.delenv("DY_CONSOLE_HTTPX_LOG_LEVEL", raising=False)
    logcfg.setup()
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING

    url = httpx.URL(
        "https://www.douyin.com/aweme/v1/web/aweme/detail/?aid=6383"
        "&msToken=sec_ms_123%3D&a_bogus=sec_ab_456%2F&uifid=sec_uif_789&X-Bogus=sec_xb_000"
    )
    rec = logging.LogRecord(
        "httpx", logging.INFO, __file__, 1, 'HTTP Request: %s %s "HTTP/1.1 200 OK"', ("GET", url), None,
    )
    assert logcfg.RedactFilter().filter(rec) is True
    rendered = rec.getMessage()
    for secret in ("sec_ms_123", "sec_ab_456", "sec_uif_789", "sec_xb_000"):
        assert secret not in rendered
    assert "aid=6383" in rendered and "msToken=***" in rendered and "a_bogus=***" in rendered


def test_healthz_returns_json_and_503_on_db_failure(monkeypatch, tmp_path):
    st = Store(str(tmp_path / "healthz_probe.db"))
    try:
        monkeypatch.setattr(api, "_store", lambda: st)
        client = TestClient(api.app)
        resp = client.get("/healthz")
        assert resp.status_code == 200 and "application/json" in resp.headers.get("content-type", "")
        assert resp.json() == {"ok": True, "status": "ok", "version": api.app.version}
        monkeypatch.setattr(api, "_store", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
        assert client.get("/healthz").status_code == 503 and client.get("/healthz").json()["ok"] is False
        assert client.get("/api/health").status_code == 503 and client.get("/api/health").json()["ok"] is False
    finally:
        st._conn.close()


def test_api_health_loopback_vs_public_ip_redaction(monkeypatch, tmp_path):
    st = Store(str(tmp_path / "console.db"))
    try:
        monkeypatch.setattr(api, "_store", lambda: st)
        monkeypatch.setattr(api, "store", lambda: SimpleNamespace(list=lambda: [1, 2]))
        assert api.health()["db"]["path"] == st.path

        local_body = TestClient(api.app).get("/api/health").json()
        assert local_body["db"]["path"] == st.path and local_body["accounts"] == 2

        pub_body = TestClient(api.app, client=("203.0.113.42", 54321)).get("/api/health").json()
        assert pub_body["db"]["path"] == "console.db" and pub_body["accounts"] == 0
        assert str(tmp_path) not in pub_body["db"]["path"]
    finally:
        st._conn.close()


def test_web_service_log_rotation_default_10mb(monkeypatch, tmp_path):
    monkeypatch.delenv("DY_WEB_LOG_MAX_BYTES", raising=False)
    log_file = tmp_path / "web_server.log"
    log_file.write_bytes(b"x" * (10 * 1024 * 1024))
    web_service._rotate_log_if_needed(log_file)
    assert not log_file.exists() and (tmp_path / "web_server.log.1").exists()


def test_api_health_blocks_xff_leftmost_spoofing_and_x_real_ip(monkeypatch, tmp_path):
    st = Store(str(tmp_path / "console.db"))
    try:
        monkeypatch.setattr(api, "_store", lambda: st)
        monkeypatch.setattr(api, "store", lambda: SimpleNamespace(list=lambda: [1, 2]))
        client = TestClient(api.app)
        spoof_xff = client.get(
            "/api/health",
            headers={"X-Forwarded-For": "127.0.0.1, 198.51.100.77"},
        ).json()
        assert spoof_xff["db"]["path"] == "console.db" and spoof_xff["accounts"] == 0
        spoof_real = client.get(
            "/api/health",
            headers={"X-Real-IP": "198.51.100.88"},
        ).json()
        assert spoof_real["db"]["path"] == "console.db" and spoof_real["accounts"] == 0
    finally:
        st._conn.close()


def test_scoped_pat_forbids_llm_key_reveal_and_mutation():
    from console import auth as auth_mod

    user_info = {"id": "u_1", "role": "admin", "pat_scopes": ["read:insights", "ai:gen"]}
    for method, path in (
        ("POST", "/api/llm/keys/cr_abc123/reveal"),
        ("POST", "/api/accounts/acc_1/reveal"),
        ("POST", "/api/llm/keys"),
        ("DELETE", "/api/llm/keys/cr_abc123"),
    ):
        ok, _, code = auth_mod._verify_pat_scope(user_info, method, path)
        assert ok is False and code == "PAT_ENDPOINT_FORBIDDEN", (method, path)


def test_alerts_webhook_env_fallback(monkeypatch):
    from console.routes import alerts_ext

    monkeypatch.setattr(alerts_ext, "get_alerter", lambda: None)
    monkeypatch.setitem(api._state, "alerter", None)
    monkeypatch.setitem(api._state, "settings", None)
    monkeypatch.setenv("DY_ALERTS_WEBHOOK_URL", "https://open.feishu.cn/open-apis/bot/v2/hook/demo")
    _, url = alerts_ext._resolve_alerter_and_default_url()
    assert url == "https://open.feishu.cn/open-apis/bot/v2/hook/demo"


def test_auto_edit_capabilities_ttl_cache(monkeypatch):
    from console.routes import auto_edit as ae

    calls = {"enc": 0}

    def fake_enc():
        calls["enc"] += 1
        return {"encoders": {"libx264": True}, "preferred": "libx264"}

    monkeypatch.setattr(ae.ff_utils, "find_ffmpeg", lambda: "/usr/bin/ffmpeg")
    monkeypatch.setattr(ae.ff_utils, "find_ffprobe", lambda: "/usr/bin/ffprobe")
    monkeypatch.setattr(ae.ff_utils, "detect_video_encoders", fake_enc)
    monkeypatch.setattr(ae.ff_utils, "find_cjk_font", lambda: "")
    monkeypatch.setattr(ae, "_CAPS_STATIC_CACHE", None)
    monkeypatch.setattr(ae, "_CAPS_CACHE_TS", 0.0)

    first = ae._probe_static_caps(force_refresh=False)
    second = ae._probe_static_caps(force_refresh=False)
    refreshed = ae._probe_static_caps(force_refresh=True)
    assert first["preferred_encoder"] == "libx264" and second["ok"] is True and refreshed["ok"] is True
    assert calls["enc"] == 2


def test_reset_prod_safe_gates_script_and_gpl_notices(tmp_path):
    import json
    from pathlib import Path
    from scripts.reset_prod_safe_gates import PROD_SAFE_GATES, inspect_and_reset

    db_file = tmp_path / "prod_copy.db"
    st = Store(str(db_file))
    try:
        for k, v in (
            ("cfg.security.allow_write", True),
            ("cfg.im.kill_switch", False),
            ("cfg.im.mode", "auto_full"),
            ("cfg.im.auto_reply_dry_run", False),
            ("cfg.comment_ai.dry_run", False),
        ):
            st._conn.execute(
                "INSERT INTO settings(key, value, updated_at, updated_by) VALUES(?, ?, 1.0, 'test')",
                (k, json.dumps(v)),
            )
        st._conn.commit()
    finally:
        st._conn.close()

    dry = inspect_and_reset(db_file, apply=False)
    assert dry["changed_count"] == 11 and dry["changes"]["cfg.security.allow_write"]["before"] is True
    assert dry["integrity_check"] == "ok"
    applied = inspect_and_reset(db_file, apply=True)
    assert applied["changed_count"] == 11 and applied["integrity_check"] == "ok"
    recheck = inspect_and_reset(db_file, apply=False)
    assert recheck["changed_count"] == 0 and len(PROD_SAFE_GATES) == 11

    notices = Path("THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert "GPL-3.0-or-later" in notices and "ffmpeg" in notices.lower()
    assert "THIRD_PARTY_NOTICES.md" in dockerfile
