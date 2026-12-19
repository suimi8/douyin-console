# -*- coding: utf-8 -*-
"""防掉线加固测试：统一 Chrome UA、安全 Cookie 全量续期回写、掉线自动熔断与 WS 避让。"""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from console import aweme_async as AA
from console import douyin_browser_channel as DBC
from console import im as IM
from console import im_ws as IMWS
from console import mstoken as MST
from console import session_guard as SG
from protocol import douyin_client_v5 as V


class TestCanonicalUAAlignment(unittest.TestCase):
    """全链路 Web/IM/WS/msToken/浏览器通道统一使用同一套 Chrome UA，杜绝跨版本跳变。"""

    def test_all_web_modules_share_canonical_ua(self):
        self.assertEqual(V.UA, SG.CANONICAL_WEB_UA)
        self.assertEqual(MST.UA, SG.CANONICAL_WEB_UA)
        self.assertEqual(IM.UA, SG.CANONICAL_WEB_UA)
        self.assertEqual(IMWS._UA, SG.CANONICAL_WEB_UA)
        self.assertEqual(DBC.DEFAULT_UA, SG.CANONICAL_WEB_UA)


class TestSafeCookieRenewal(unittest.TestCase):
    """安全解析 Set-Cookie 并过滤空值 / Max-Age=0 删除指令，防误清有效会话。"""

    def test_parse_set_cookie_handles_expires_commas_and_ignores_deletes(self):
        headers = {
            "Set-Cookie": (
                "sid_guard=fresh_sid_guard_value_1234567890; Expires=Wed, 06 Dec 2026 12:00:00 GMT; Path=/; HttpOnly, "
                "sessionid=; Max-Age=0; Path=/, "
                "sessionid_ss=deleted; Path=/, "
                "ttwid=1%7Cabcdef12345678901234567890; Expires=Thu, 07 Dec 2026 08:00:00 GMT; Path=/, "
                "bd_ticket_guard_ticket=live_tg_ticket_abc; Path=/, "
                "passport_csrf_token=csrf_99887766; Path=/, "
                "irrelevant_tracker=xyz123; Path=/"
            )
        }
        parsed = SG.parse_set_cookie_headers(headers)
        self.assertEqual(parsed.get("sid_guard"), "fresh_sid_guard_value_1234567890")
        self.assertEqual(parsed.get("ttwid"), "1%7Cabcdef12345678901234567890")
        self.assertEqual(parsed.get("bd_ticket_guard_ticket"), "live_tg_ticket_abc")
        self.assertEqual(parsed.get("passport_csrf_token"), "csrf_99887766")
        self.assertNotIn("sessionid", parsed)
        self.assertNotIn("sessionid_ss", parsed)
        self.assertNotIn("irrelevant_tracker", parsed)

    def test_merge_preserves_existing_session_when_incoming_short(self):
        cur = {"sessionid": "a" * 32, "ttwid": "1%7C" + "b" * 30}
        merged, changed = SG.merge_refreshed_cookies(
            cur,
            {"sessionid": "short", "sid_guard": "g" * 32, "msToken": "m" * 64},
        )
        self.assertEqual(merged["sessionid"], "a" * 32)
        self.assertEqual(merged["sid_guard"], "g" * 32)
        self.assertEqual(sorted(changed), ["msToken", "sid_guard"])

    def test_extract_playwright_cookies_filters_domains(self):
        pw = [
            {"domain": ".douyin.com", "name": "sid_guard", "value": "x" * 32},
            {"domain": ".evil.example", "name": "sid_guard", "value": "y" * 32},
            {"domain": ".douyin.com", "name": "sessionid", "value": ""},
        ]
        out = SG.extract_playwright_cookies(pw)
        self.assertEqual(out, {"sid_guard": "x" * 32})


class TestSessionCircuitBreaker(unittest.IsolatedAsyncioTestCase):
    """掉线自动熔断：暂停后台轮询，重登/成功后自动复位。"""

    def setUp(self):
        SG.clear_account_session("acc-cb-1")
        self.addCleanup(SG.clear_account_session, "acc-cb-1")

    def test_trip_and_recover(self):
        self.assertFalse(SG.is_session_tripped("acc-cb-1"))
        SG.mark_session_invalid("acc-cb-1", "登录态失效", code="session_expired")
        self.assertTrue(SG.is_session_tripped("acc-cb-1"))
        st = SG.get_session_health("acc-cb-1")
        self.assertTrue(st["tripped"])
        self.assertEqual(st["code"], "session_expired")
        SG.clear_account_session("acc-cb-1")
        self.assertFalse(SG.is_session_tripped("acc-cb-1"))

    async def test_browser_channel_yields_running_im_ws(self):
        fake_cli = SimpleNamespace(status=lambda: {"running": True})
        mgr = DBC.DouyinBrowserManager()
        with (
            patch.dict(IMWS._CLIENTS, {"acc-ws-yield": fake_cli}, clear=False),
            patch.object(IMWS, "stop_ws_client") as mock_stop,
        ):
            await mgr._yield_im_ws("acc-ws-yield")
            mock_stop.assert_called_once_with("acc-ws-yield", 4.0)

    async def test_aweme_capture_cookies_writes_sid_guard(self):
        acct = SimpleNamespace(
            account_id="acc-cap-1",
            cookies={"sessionid": "a" * 32},
            sign_material={"uid": "1001"},
        )
        aw = AA.AwemeClient(SimpleNamespace(), acct, http=SimpleNamespace())
        resp = SimpleNamespace(headers={
            "set-cookie": "sid_guard=new_guard_token_123456789012; Path=/, passport_csrf_token=csrf_xyz99; Path=/"
        })
        with patch.object(SG, "persist_refreshed_cookies_sync", return_value=["sid_guard", "passport_csrf_token"]) as mock_p:
            await aw._capture_cookies(resp)
            self.assertEqual(acct.cookies.get("sid_guard"), "new_guard_token_123456789012")
            self.assertEqual(acct.cookies.get("passport_csrf_token"), "csrf_xyz99")
            mock_p.assert_called_once()


if __name__ == "__main__":
    unittest.main()
