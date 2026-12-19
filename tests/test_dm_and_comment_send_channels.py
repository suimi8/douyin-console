# -*- coding: utf-8 -*-
"""私信防 KICK 传输通道（桌面 + 官方浏览器）与评论发布容灾回归测试。"""
from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from console import aweme_async as AA
from console import douyin_browser_channel as DBC
from console import im_desktop as IDD
from console import im_limits
from console import im_send
from console.im_store import IMMessageStore


def _all_open_cfg(**over):
    cfg = {
        "security.allow_write": True,
        "security.allow_order": False,
        "im.kill_switch": False,
        "im.mode": "auto_full",
        "im.rate_limit_per_min": 5,
        "im.daily_limit": 50,
        "im.require_human_confirm": False,
        "im.allow_protocol_send": True,
    }
    cfg.update(over)
    return lambda k, d=None: cfg.get(k, d)


class TestDesktopGatedProof(unittest.IsolatedAsyncioTestCase):
    """P2-13 不可绕过：公开 send_text 永远拒绝，内部 _send_text_gated 必须校验凭证。"""

    async def test_public_send_text_still_blocked(self):
        c = IDD.DesktopIMClient({"sessionid": "s"}, device_id="d1", install_id="i1")
        with self.assertRaises(im_send.SendBlocked) as cm:
            await c.send_text("0:1:1:2", 1, 100, "hi", ticket="t")
        self.assertEqual(cm.exception.layer, "desktop_send_disabled")

    async def test_gated_send_rejects_forged_proof(self):
        c = IDD.DesktopIMClient({"sessionid": "s"}, device_id="d1", install_id="i1")
        with self.assertRaises(im_send.SendBlocked) as cm:
            await c._send_text_gated("0:1:1:2", 1, 100, "hi", ticket="t", gate_proof=object())
        self.assertEqual(cm.exception.layer, "desktop_send_disabled")

    async def test_gated_send_accepts_valid_proof(self):
        c = IDD.DesktopIMClient({"sessionid": "s"}, device_id="d1", install_id="i1")
        body_100 = IDD.pb_encode([
            (1, 0, 987654321),
            (3, 0, 0),
        ])
        resp_body = IDD.pb_encode([(100, 2, body_100)])
        c.send_cookie_proto = AsyncMock(return_value={
            "cmd": 100, "sequence_id": 1, "status_code": 0,
            "error_desc": "", "body": resp_body, "log_id": "log-desk-1",
        })
        proof = im_send._SendGateProof(im_send._GATE_PROOF_SECRET, "0:1:1:2", "acc1")
        res = await c._send_text_gated("0:1:1:2", 1, 100, "hello", ticket="tk", gate_proof=proof)
        self.assertEqual(res["status_code"], 0)
        self.assertEqual(res["server_message_id"], 987654321)


class TestIMSenderAntiKickPriority(unittest.IsolatedAsyncioTestCase):
    """验证生产发送优先走桌面/官方浏览器通道，且浏览器明确报错时绝不撞纯协议 KICK。"""

    async def asyncSetUp(self):
        self._tmp = tempfile.mkdtemp(prefix="dy-antikick-")
        self._old_shared = im_limits._SHARED
        im_limits._SHARED = IMMessageStore(os.path.join(self._tmp, "lim.db"))
        self.addCleanup(setattr, im_limits, "_SHARED", self._old_shared)

    async def test_browser_channel_used_before_protocol_and_no_kick_fallback(self):
        sender = im_send.IMSender(
            {"sessionid": "web-sid"},
            self_uid="78385063547",
            settings_get=_all_open_cfg(),
            account_id="acc1",
        )
        # 模拟真实 IMClient 未被替换，只 patch ticket_from_conversation 和 send
        with (
            patch.object(
                im_send._ORIG_IM_CLIENT, "ticket_from_conversation",
                new=AsyncMock(return_value=[{
                    "conversation_id": "0:1:78385063547:93188385460",
                    "conversation_short_id": 123456,
                    "conversation_type": 1,
                    "ticket": "real-ticket",
                }]),
            ),
            patch.object(
                im_send._ORIG_IM_CLIENT, "send",
                new=AsyncMock(side_effect=AssertionError("绝不应触发 KICK 纯协议直连")),
            ) as mock_proto_send,
            patch.object(IDD, "load_desktop_im_for_uid", return_value=None),
            patch.object(DBC, "is_available", return_value=True),
            patch.object(
                DBC, "send_dm_via_browser",
                new=AsyncMock(return_value={
                    "ok": True,
                    "status": 0,
                    "message": "OK",
                    "server_message_id": "777888999",
                    "log_id": "log-br-1",
                    "transport": "browser_web_ui",
                }),
            ) as mock_browser_send,
        ):
            res = await sender.send_text(
                peer_uid="93188385460",
                text="你好测试",
                conversation_id_="0:1:78385063547:93188385460",
                dry_run=False,
                confirm=True,
                peer_sec_uid="MS4wLjAB_peer",
                peer_nickname="测试好友",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["server_message_id"], "777888999")
            self.assertEqual(res["transport"], "browser_web_ui")
            mock_browser_send.assert_awaited_once()
            mock_proto_send.assert_not_called()

    async def test_browser_session_expired_does_not_fall_back_to_kick_protocol(self):
        sender = im_send.IMSender(
            {"sessionid": "expired-sid"},
            self_uid="78385063547",
            settings_get=_all_open_cfg(),
            account_id="acc1",
        )
        with (
            patch.object(
                im_send._ORIG_IM_CLIENT, "ticket_from_conversation",
                new=AsyncMock(return_value=[{
                    "conversation_id": "0:1:78385063547:93188385460",
                    "conversation_short_id": 123456,
                    "conversation_type": 1,
                    "ticket": "real-ticket",
                }]),
            ),
            patch.object(
                im_send._ORIG_IM_CLIENT, "send",
                new=AsyncMock(side_effect=AssertionError("会话失效时绝不可再撞纯协议 KICK")),
            ) as mock_proto_send,
            patch.object(IDD, "load_desktop_im_for_uid", return_value=None),
            patch.object(DBC, "is_available", return_value=True),
            patch.object(
                DBC, "send_dm_via_browser",
                new=AsyncMock(side_effect=DBC.BrowserChannelError("session_expired", "登录态已失效，请重新扫码")),
            ),
        ):
            with self.assertRaises(im_send.SendError) as cm:
                await sender.send_text(
                    peer_uid="93188385460",
                    text="你好",
                    conversation_id_="0:1:78385063547:93188385460",
                    dry_run=False,
                    confirm=True,
                )
            self.assertIn("登录态已失效", str(cm.exception))
            mock_proto_send.assert_not_called()
        from console import session_guard as _sg
        _sg.clear_account_session("acc1")

    async def test_unexpected_session_length_humanized(self):
        sender = im_send.IMSender(
            {"sessionid": "kicked-sid"},
            self_uid="78385063547",
            settings_get=_all_open_cfg(),
            account_id="acc1",
        )
        with patch.object(
            im_send._ORIG_IM_CLIENT, "ticket_from_conversation",
            new=AsyncMock(side_effect=im_send.IMError("/v2/conversation/get_info_list -> status=1 b'unexepcted session length'")),
        ):
            with self.assertRaises(im_send.SendError) as cm:
                await sender.send_text(
                    peer_uid="93188385460",
                    text="你好",
                    conversation_id_="0:1:78385063547:93188385460",
                    dry_run=False,
                    confirm=True,
                )
            self.assertIn("登录态已失效", str(cm.exception))
        from console import session_guard as _sg
        _sg.clear_account_session("acc1")


class TestCommentPublishResilience(unittest.IsolatedAsyncioTestCase):
    """验证评论发布先修双签与主机重试，403/non-json 时自动切官方浏览器通道。"""

    def _make_aw(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        priv_pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("utf-8")
        acct = SimpleNamespace(
            account_id="acc-cmt",
            cookies={"sessionid": "s1", "passport_csrf_token": "csrf1"},
            sign_material={"uid": "12345", "webid": "7123456", "tg_priv_key": priv_pem},
            get_proxy_url=lambda: None,
        )
        client = SimpleNamespace(abogus=None, signer=None)
        http = AA.DouyinHttp()
        return AA.AwemeClient(client, acct, http=http)

    async def test_comment_publish_retries_main_host_on_403(self):
        aw = self._make_aw()
        calls = []

        async def _fake_post(name, body, extra=None, timeout=30.0, host=None):
            calls.append(host)
            if len(calls) == 1:
                return {"status_code": -1, "status_msg": "non-json", "_http_status": 403, "_post_signed": True}
            return {
                "status_code": 0,
                "status_msg": "",
                "comment": {"cid": "9990001", "text": body["text"]},
                "_http_status": 200,
                "_post_signed": True,
            }

        aw.post = _fake_post  # type: ignore[assignment]
        res = await aw.comment_publish("7600000000000000001", "这条视频真不错")
        self.assertTrue(res["ok"])
        self.assertEqual(res["cid"], "9990001")
        self.assertEqual(len(calls), 2)
        await aw.http.close()

    async def test_comment_publish_falls_back_to_browser_when_both_hosts_403(self):
        aw = self._make_aw()
        aw.post = AsyncMock(return_value={
            "status_code": -1, "status_msg": "non-json", "_http_status": 403, "_post_signed": True,
        })
        with (
            patch.object(DBC, "is_available", return_value=True),
            patch.object(
                DBC, "publish_comment_via_browser",
                new=AsyncMock(return_value={
                    "ok": True,
                    "status_code": 0,
                    "status_msg": "",
                    "cid": "888777666",
                    "comment": {"cid": "888777666", "text": "赞"},
                    "signed": True,
                    "transport": "browser_dom",
                    "raw": None,
                }),
            ) as mock_bc,
        ):
            res = await aw.comment_publish("7600000000000000001", "赞")
            self.assertTrue(res["ok"])
            self.assertEqual(res["cid"], "888777666")
            self.assertEqual(res["transport"], "browser_dom")
            mock_bc.assert_awaited_once()
        await aw.http.close()

    async def test_comment_publish_uses_protocol_first_and_stops_on_sc8_without_browser(self):
        aw = self._make_aw()
        # 协议优先：先走主站纯协议 POST /comment/publish；返回 status_code=8 (未登录) 时直接返回，不拉浏览器
        aw.post = AsyncMock(return_value={
            "comment": None, "status_code": 8, "_post_signed": True, "_http_status": 200,
        })
        with (
            patch.object(DBC, "is_available", return_value=True),
            patch.object(DBC, "publish_comment_via_browser", new=AsyncMock()) as mock_bc,
        ):
            res = await aw.comment_publish("7713434190134806890", "测试评论")
            self.assertFalse(res["ok"])
            self.assertEqual(res["status_code"], 8)
            self.assertEqual(res["transport"], "protocol")
            self.assertIn("登录态已失效", res["status_msg"])
            aw.post.assert_awaited_once()
            # 确认打的是主站 www.douyin.com（而非 www-hj.douyin.com）
            _, kwargs = aw.post.call_args
            self.assertEqual(kwargs.get("host"), "www.douyin.com")
            mock_bc.assert_not_called()
        await aw.http.close()

    async def test_comment_publish_protocol_builds_csrf_and_ticket_guard_headers(self):
        import base64
        import json as _json
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        priv = ec.generate_private_key(ec.SECP256R1())
        priv_pem = priv.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("utf-8")
        pub_b64 = base64.b64encode(
            priv.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        ).decode("ascii")

        aw = self._make_aw()
        aw.acct.cookies.update({
            "is_dbsc": "true",
            "bd_ticket_guard_pubKey": _json.dumps({"value": pub_b64}),
            "bd_ticket_guard_ticket": "hash.test-ticket-123",
            "bd_ticket_guard_tssign": _json.dumps({"value": "ts.2.deadbeef"}),
        })
        aw.acct.sign_material.update({
            "tg_priv_key": priv_pem,
            "tg_ticket": "hash.test-ticket-123",
            "tg_ts_sign": "ts.2.deadbeef",
            "tg_aes_sign_safari": "AES_TEST_TOKEN",
        })
        hdrs = aw._build_ticket_guard_headers("/aweme/v1/web/comment/publish")
        self.assertIn("bd-ticket-guard-client-data", hdrs)
        self.assertEqual(hdrs.get("bd-ticket-guard-ree-public-key"), pub_b64)
        self.assertEqual(hdrs.get("bd-ticket-guard-web-sign-type"), "1")
        self.assertEqual(hdrs.get("bd-ticket-guard-version"), "2")
        self.assertEqual(hdrs.get("bd-ticket-guard-iteration-version"), "1")
        decoded = _json.loads(base64.b64decode(hdrs["bd-ticket-guard-client-data"]).decode("utf-8"))
        self.assertEqual(decoded.get("t_trust"), 1)
        self.assertEqual(decoded.get("aes_sign_safari"), "AES_TEST_TOKEN")
        self.assertNotIn("from_pc", decoded)
        self.assertEqual(decoded.get("req_content"), "ticket,path,timestamp")
        await aw.http.close()

    async def test_comment_publish_anti_kick_blocks_cookie_import_missing_tg_priv_key(self):
        """Cookie 导入带 bd_ticket_guard_ticket 但缺 EC 私钥时，必须在发包前本地拦截以防秒踢线。"""
        import json as _json
        from console import session_guard as _sg

        aw = self._make_aw()
        aw.acct.sign_material.pop("tg_priv_key", None)
        aw.acct.account_id = "acct_cookie_import_antikick"
        _sg.clear_account_session(aw.acct.account_id)
        aw.acct.cookies.update({
            "is_dbsc": "true",
            "__security_server_data_status": "1",
            "bd_ticket_guard_ticket": "hash.TePDA+TEST=",
            "bd_ticket_guard_pubKey": _json.dumps({"value": "BCLelapa9HopTDOaxzmV0JiyydiwepWzbMDAyFscOuy2LBc0zW/kUu5/abShRIEWH81IZ5c+Q1YPRVYmErYu3kk="}),
            "bd_ticket_guard_tssign": _json.dumps({"value": "ts.2.bea05676db5d8675"}),
        })
        # 严禁再吐出无 client-data 的半残 ree-public-key 头
        self.assertEqual(aw._build_ticket_guard_headers("/aweme/v1/web/comment/publish"), {})

        aw.post = AsyncMock()
        res = await aw.comment_publish("7713434190134806890", "测试评论")
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason_code"], "missing_ticket_guard_key")
        self.assertEqual(res["transport"], "protocol_guard")
        self.assertIn("防掉线保护", res["status_msg"])
        # 关键：绝未向抖音发任何 POST 请求，且账号未被误标掉线
        aw.post.assert_not_called()
        self.assertFalse(_sg.is_session_tripped(aw.acct.account_id))
        await aw.http.close()

    async def test_comment_publish_anti_kick_blocks_mismatched_tg_priv_key(self):
        """本地保存的 EC 私钥与 Cookie 绑定公钥不一致时，必须在发包前本地拦截。"""
        import base64
        import json as _json
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        priv1 = ec.generate_private_key(ec.SECP256R1())
        priv2 = ec.generate_private_key(ec.SECP256R1())
        priv1_pem = priv1.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("utf-8")
        pub2_b64 = base64.b64encode(
            priv2.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        ).decode("ascii")

        aw = self._make_aw()
        aw.acct.cookies.update({
            "bd_ticket_guard_ticket": "hash.MISMATCH=",
            "bd_ticket_guard_pubKey": _json.dumps({"value": pub2_b64}),
            "bd_ticket_guard_tssign": _json.dumps({"value": "ts.2.mismatch"}),
        })
        aw.acct.sign_material.update({
            "tg_priv_key": priv1_pem,
            "tg_ticket": "hash.MISMATCH=",
            "tg_ts_sign": "ts.2.mismatch",
        })
        self.assertEqual(aw._build_ticket_guard_headers("/aweme/v1/web/comment/publish"), {})
        aw.post = AsyncMock()
        res = await aw.comment_publish("7713434190134806890", "测试评论")
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason_code"], "ticket_guard_key_mismatch")
        aw.post.assert_not_called()
        await aw.http.close()


class TestTicketGuardAndEnvInvariants(unittest.TestCase):
    def test_ticket_guard_pc_vs_web_payload(self):
        import base64
        import json as _json
        from console.ticket_guard import TicketGuard

        tg = TicketGuard()
        cd_web, hdrs_web = tg.build_client_data(
            "hash.t1", "/aweme/v1/web/comment/publish", "ts.2.abc",
            timestamp=1796605000, hmac_key=b"\x11" * 32, host="web",
            aes_sign_safari="AES_WEB",
        )
        p_web = _json.loads(base64.b64decode(cd_web).decode("utf-8"))
        self.assertEqual(hdrs_web["bd-ticket-guard-web-sign-type"], "1")
        self.assertEqual(p_web["t_trust"], 1)
        self.assertEqual(p_web["aes_sign_safari"], "AES_WEB")
        self.assertNotIn("from_pc", p_web)

        cd_pc, _ = tg.build_client_data(
            "hash.t1", "/v1/message/send", "ts.2.abc",
            timestamp=1796605000, hmac_key=b"\x11" * 32, host="pc",
        )
        p_pc = _json.loads(base64.b64decode(cd_pc).decode("utf-8"))
        self.assertEqual(p_pc["from_pc"], 1)
        self.assertNotIn("t_trust", p_pc)

    def test_account_store_clears_stale_tg_key_on_session_replace_and_reports_readiness(self):
        import base64
        import json as _json
        import tempfile
        from pathlib import Path
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from console.accounts import AccountStore

        priv = ec.generate_private_key(ec.SECP256R1())
        priv_pem = priv.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("utf-8")
        pub_b64 = base64.b64encode(
            priv.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        ).decode("ascii")

        with tempfile.TemporaryDirectory() as td:
            st = AccountStore(path=str(Path(td) / "accounts.json"))
            acct = st.add(
                "qr_acct",
                {
                    "sessionid": "sid_old_1234567890",
                    "UIFID": "uifid_12345678901234567890",
                    "webid": "7680625520153921070",
                    "is_dbsc": "true",
                    "bd_ticket_guard_pubKey": _json.dumps({"value": pub_b64}),
                    "bd_ticket_guard_ticket": "hash.t1",
                    "bd_ticket_guard_tssign": _json.dumps({"value": "ts.2.old"}),
                },
                security_material={
                    "tg_priv_key": priv_pem,
                    "tg_ticket": "hash.t1",
                    "tg_ts_sign": "ts.2.old",
                    "tg_aes_sign_safari": "AES_1",
                },
            )
            rep1 = acct.material_report()
            self.assertTrue(rep1["protocol_comment"]["ready"])
            self.assertTrue(rep1["protocol_comment"]["key_matched"])

            # 用新的 Cookie 覆盖（不含新私钥），旧私钥必须被自动清理以防公钥不匹配
            acct2 = st.update(
                acct.account_id,
                cookies={
                    "sessionid": "sid_new_9999999999",
                    "UIFID": "uifid_12345678901234567890",
                    "webid": "7680625520153921070",
                    "is_dbsc": "true",
                    "bd_ticket_guard_pubKey": _json.dumps({"value": "DIFFERENT_PUBKEY_VALUE"}),
                    "bd_ticket_guard_ticket": "hash.t2",
                    "bd_ticket_guard_tssign": _json.dumps({"value": "ts.2.new"}),
                },
            )
            self.assertNotIn("tg_priv_key", acct2.sign_material)
            rep2 = acct2.material_report()
            self.assertFalse(rep2["protocol_comment"]["ready"])
            self.assertEqual(rep2["protocol_comment"]["reason_code"], "missing_ticket_guard_key")

    def test_browser_env_js_ua_aligned_with_canonical_web_ua(self):
        from pathlib import Path
        from console.session_guard import CANONICAL_WEB_UA
        src = (Path(__file__).resolve().parents[1] / "protocol" / "browser_env.js").read_text(encoding="utf-8")
        self.assertIn(CANONICAL_WEB_UA, src)

    def test_classify_detail_headers_decodes_base64_bdturing_slide(self):
        import base64
        import json as _json
        from console.aweme_async import classify_detail_headers
        raw_b64 = base64.b64encode(
            _json.dumps({"code": "10000", "type": "verify", "subtype": "slide"}).encode("utf-8")
        ).decode("ascii")
        self.assertEqual(
            classify_detail_headers({"x-vc-bdturing-parameters": raw_b64}),
            "slide_verify",
        )
        self.assertEqual(
            classify_detail_headers({"X-Vc-Bdturing-Parameters": '{"code":"10000","type":"verify"}'}),
            "slide_verify",
        )
        self.assertIsNone(classify_detail_headers({}))


class TestBrowserChannelStatusProbe(unittest.TestCase):
    def test_status_returns_structured_dict(self):
        st = DBC.browser_channel_status()
        self.assertIn("available", st)
        self.assertIn("playwright_installed", st)
        self.assertIn("executable_path", st)


class TestAutoUidResolution(unittest.TestCase):
    """验证 Cookie 导入账号缺 UID 时可从会话列表自动反推，避免 409 账号缺少 UID。"""

    def test_infer_uid_from_convs_list(self):
        from console.routes.im import _infer_uid_from_convs_list
        convs = [
            {"conversation_id": "0:1:78385063547:93188385460", "peer_uid": "93188385460"},
            {"conversation_id": "0:1:11223344:78385063547", "peer_uid": "11223344"},
            {"conversation_id": "7627132529182589499", "peer_uid": ""},
        ]
        self.assertEqual(_infer_uid_from_convs_list(convs), "78385063547")

    def test_infer_uid_single_conv_with_peer_uid(self):
        from console.routes.im import _infer_uid_from_convs_list
        convs = [
            {"conversation_id": "0:1:78385063547:93188385460", "peer_uid": "93188385460"},
        ]
        self.assertEqual(_infer_uid_from_convs_list(convs), "78385063547")


if __name__ == "__main__":
    unittest.main()
