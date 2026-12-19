# -*- coding: utf-8 -*-
import uuid
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from console.guest_quota import (
    get_guest_quota,
    consume_guest_quota,
    get_client_ip,
    get_guest_settings,
    extract_visitor_signals,
)


def _rnd(prefix=""):
    return f"{prefix}{uuid.uuid4().hex[:8]}"


def test_visitor_signals_extraction():
    # Test synthetic signals for bare IP
    sig = extract_visitor_signals("198.51.100.5", ua="Mozilla/5.0 TestUA", device_fp="dfp_abc123456789")
    assert sig["ip"] == "198.51.100.5"
    assert sig["ua"] == "Mozilla/5.0 TestUA"
    assert sig["device_fp"] == "dfp_abc123456789"
    assert len(sig["composite_id"]) == 32


def test_multi_signal_consumption():
    ip = f"198.51.{_rnd()}"
    ua = "Mozilla/5.0 Chrome/120.0"
    dfp = f"dfp_{_rnd()}"
    limit = 3

    # Initial check
    status = get_guest_quota(ip, limit=limit, ua=ua, device_fp=dfp)
    assert status["is_guest"] is True
    assert status["limit"] == 3
    assert status["remaining"] == 3

    # Consume 2
    ok1, msg1, rem1 = consume_guest_quota(ip, amount=1, limit=limit, ua=ua, device_fp=dfp)
    assert ok1 is True
    assert rem1 == 2

    ok2, msg2, rem2 = consume_guest_quota(ip, amount=1, limit=limit, ua=ua, device_fp=dfp)
    assert ok2 is True
    assert rem2 == 1

    # 3rd consume
    ok3, msg3, rem3 = consume_guest_quota(ip, amount=1, limit=limit, ua=ua, device_fp=dfp)
    assert ok3 is True
    assert rem3 == 0

    # 4th should be blocked
    ok4, msg4, rem4 = consume_guest_quota(ip, amount=1, limit=limit, ua=ua, device_fp=dfp)
    assert ok4 is False
    assert rem4 == 0
    assert "已用完" in msg4


def test_anti_abuse_proxy_rotation():
    """Verify that a user rotating IP with the same device fingerprint is blocked."""
    dfp = f"dfp_fixed_hardware_{_rnd()}"
    ua = "Mozilla/5.0 Chrome/120.0"
    limit = 2

    ip1 = f"10.0.{_rnd()}"
    ip2 = f"10.1.{_rnd()}"

    # IP 1 consumes 2
    ok, _, _ = consume_guest_quota(ip1, limit=limit, ua=ua, device_fp=dfp)
    assert ok is True
    ok, _, _ = consume_guest_quota(ip1, limit=limit, ua=ua, device_fp=dfp)
    assert ok is True

    # User switches to proxy IP 2 with same device fingerprint
    ok_proxy, msg_proxy, _ = consume_guest_quota(ip2, limit=limit, ua=ua, device_fp=dfp)
    assert ok_proxy is False
    assert "设备" in msg_proxy or "已用完" in msg_proxy


def test_anti_abuse_fingerprint_spoofing():
    """Verify that a user randomizing fingerprint on the same IP is blocked."""
    ip = f"198.51.{_rnd()}"
    ua = "Mozilla/5.0 Chrome/120.0"
    limit = 2

    # Fingerprint 1 consumes 2
    ok, _, _ = consume_guest_quota(ip, limit=limit, ua=ua, device_fp=f"dfp_browser_{_rnd()}")
    assert ok is True
    ok, _, _ = consume_guest_quota(ip, limit=limit, ua=ua, device_fp=f"dfp_browser_{_rnd()}")
    assert ok is True

    # User opens incognito/clears storage to generate new dfp on same IP
    ok_incognito, msg_incognito, _ = consume_guest_quota(ip, limit=limit, ua=ua, device_fp=f"dfp_browser_{_rnd()}")
    assert ok_incognito is False
    assert "网络" in msg_incognito or "IP" in msg_incognito or "已用完" in msg_incognito


def test_admin_custom_limit_dynamic():
    """Verify admin dynamic limit customization via Settings."""
    import asyncio
    from console.store import get_store
    from console.settings import Settings

    st = get_store()
    s = Settings(st).load()
    # Save custom admin limit 5
    asyncio.run(s.set("guest.daily_limit", 5))
    asyncio.run(s.set("guest.ip_daily_limit", 5))
    asyncio.run(s.set("guest.fp_daily_limit", 5))

    ip = f"172.16.{_rnd()}"
    dfp = f"dfp_admin_{_rnd()}"

    # Query without explicit limit argument
    status = get_guest_quota(ip, device_fp=dfp)
    assert status["limit"] == 5
    assert status["remaining"] == 5

    # Consume 5
    for i in range(5):
        ok, _, rem = consume_guest_quota(ip, device_fp=dfp)
        assert ok is True

    # 6th must fail
    ok6, msg6, rem6 = consume_guest_quota(ip, device_fp=dfp)
    assert ok6 is False
    assert rem6 == 0

    # Restore default 30
    asyncio.run(s.set("guest.daily_limit", 30))
    asyncio.run(s.set("guest.ip_daily_limit", 30))
    asyncio.run(s.set("guest.fp_daily_limit", 30))


def test_guest_status_api():
    from console.api import app
    client = TestClient(app)

    unique_ip = f"203.0.{_rnd()}"
    unique_fp = f"dfp_api_{_rnd()}"
    res = client.get(
        "/api/guest/status",
        headers={
            "CF-Connecting-IP": unique_ip,
            "User-Agent": "TestBrowser/1.0",
            "X-Device-Fingerprint": unique_fp,
        }
    )
    assert res.status_code == 200
    data = res.json()
    assert data["is_guest"] is True
    assert data["ip"] == unique_ip
    assert "limit" in data
    assert "remaining" in data
    assert data["device_fp"] == unique_fp
    assert data["visitor_id"] is not None
    assert "anti_abuse_level" in data
