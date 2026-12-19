# -*- coding: utf-8 -*-
"""WebSocket 弹幕解码: 真实 uid / sec_uid / gzip 帧。"""
from __future__ import annotations

import gzip
import unittest

from console.live_ws import decode_frame, parse_chat_payload, parse_push_frame
from console import live_ws as lw


def _vint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _fld(no: int, val) -> bytes:
    if isinstance(val, int):
        return _vint(no << 3) + _vint(val)
    b = val.encode() if isinstance(val, str) else bytes(val)
    return _vint((no << 3) | 2) + _vint(len(b)) + b


def _user(uid: str = "863200426", nick: str = "钟意-",
          f38: str | None = None) -> bytes:
    return (_fld(2, int(uid)) + _fld(3, nick) + _fld(38, f38 or uid)
            + _fld(46, "MS4wLjABAAAA-test-sec-uid") + _fld(68, nick))


def _ws_chat(text: str = "4号披萨是多大的") -> bytes:
    wrapper = _fld(1, "WebcastChatMessage") + _fld(2, 7698613402550473754)
    return (_fld(1, wrapper) + _fld(2, _user()) + _fld(3, text)
            + _fld(15, 1792473120))


def _http_chat(text: str = "hello") -> bytes:
    inner = (_fld(1, _fld(2, 123456789)) + _fld(2, _user("23908851", "文"))
             + _fld(3, text) + _fld(15, 1792473120))
    return _fld(1, "WebcastChatMessage") + _fld(2, inner)


def _frame(method: str, payload: bytes) -> bytes:
    response = _fld(1, _fld(1, method) + _fld(2, payload))
    return _fld(7, "msg") + _fld(8, gzip.compress(response))


class LiveWSTest(unittest.TestCase):
    def test_ws_direct_chat_has_real_uid_and_sec_uid(self):
        ev = parse_chat_payload(_ws_chat())
        self.assertIsNotNone(ev)
        self.assertEqual(ev["user_id"], "863200426")
        self.assertEqual(ev["nickname"], "钟意-")
        self.assertEqual(ev["content"], "4号披萨是多大的")
        self.assertEqual(ev["sec_uid"], "MS4wLjABAAAA-test-sec-uid")
        self.assertEqual(ev["msg_id"], "7698613402550473754")
        self.assertEqual(ev["ts"], 1792473120)
        self.assertEqual(ev["source"], "ws")

    def test_http_wrapper_chat_still_decodes(self):
        ev = parse_chat_payload(_http_chat())
        self.assertIsNotNone(ev)
        self.assertEqual(ev["user_id"], "23908851")
        self.assertEqual(ev["nickname"], "文")
        self.assertEqual(ev["content"], "hello")
        self.assertEqual(ev["msg_id"], "123456789")

    def test_ws_lottery_hint_and_tokens(self):
        ev = parse_chat_payload(_ws_chat("[赞] 福袋口令"))
        self.assertTrue(ev["is_lottery"])
        self.assertEqual(ev["tokens"], ["赞"])

    def test_non_numeric_f38_falls_back_to_numeric_uid(self):
        wrapper = _fld(1, "WebcastChatMessage") + _fld(2, 1)
        payload = (_fld(1, wrapper)
                   + _fld(2, _user("863200426", "主播", f38="WNN_WINONA"))
                   + _fld(3, "回复") + _fld(15, 1792473120))
        ev = parse_chat_payload(payload)
        self.assertEqual(ev["user_id"], "863200426")

    def test_placeholder_uid_is_not_exposed_as_real_user(self):
        placeholder = _fld(1, _fld(1, "WebcastChatMessage") + _fld(2, 1))
        payload = (_fld(1, placeholder)
                   + _fld(2, _user("111111", "迷**", f38="111111"))
                   + _fld(3, "双十一大促") + _fld(15, 1792473120))
        self.assertEqual(parse_chat_payload(payload)["user_id"], "")

    def test_real_uid_ok_allows_low_confidence_f1_only(self):
        # 长安浥 类房间: 只有 f1 短 id, 无 f38/sec_uid.
        user = (_fld(1, 608404394) + _fld(3, "无奈的等待") + _fld(68, "无奈的等待"))
        wrapper = _fld(1, "WebcastChatMessage") + _fld(2, 1)
        payload = (_fld(1, wrapper) + _fld(2, user)
                   + _fld(3, "15号地下室") + _fld(15, 1792473120))
        self.assertEqual(parse_chat_payload(payload)["user_id"], "")
        ev = parse_chat_payload(payload, real_uid_ok=True)
        self.assertEqual(ev["user_id"], "608404394")
        self.assertEqual(ev["nickname"], "无奈的等待")

    def test_real_uid_ok_still_skips_placeholder_and_zero(self):
        user = _fld(1, 111111) + _fld(3, "中转站") + _fld(68, "中转站")
        wrapper = _fld(1, "WebcastChatMessage") + _fld(2, 1)
        payload = (_fld(1, wrapper) + _fld(2, user)
                   + _fld(3, "欢迎") + _fld(15, 1792473120))
        self.assertEqual(parse_chat_payload(payload, real_uid_ok=True)
                         ["user_id"], "")

    def test_ws_room_stream_flags_real_uid_by_allowlist(self):
        import asyncio

        from console.live_ws import REAL_UID_ROOMS

        async def probe():
            return [lw.WSRoomStream(object(), "7698634242217397046", "42").real_uid_ok,
                    lw.WSRoomStream(object(), "7698494312233192202", "42").real_uid_ok]
        self.assertEqual(asyncio.run(probe()), [True, False])

    def test_gzip_push_frame_decodes_chat(self):
        frame = _fld(1, 1) + _frame("WebcastChatMessage", _ws_chat())
        seq, headers, pt, payload = parse_push_frame(frame)
        self.assertEqual(seq, 1)
        self.assertEqual(headers, {})
        self.assertEqual(pt, "msg")
        msgs = decode_frame(frame)
        self.assertEqual(msgs[0][0], "WebcastChatMessage")
        ev = parse_chat_payload(msgs[0][1])
        self.assertEqual(ev["user_id"], "863200426")


if __name__ == "__main__":
    unittest.main()
