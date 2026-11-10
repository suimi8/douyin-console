# -*- coding: utf-8 -*-
"""帧库 (im_ws_store) 的隐私脱敏。

背景: 帧库存的是**真实私信帧** —— body_json 里是明文消息正文,
payload_b64 里是完整 protobuf (含真实 uid / sec_uid)。实测样本里能读到
"还挺会选" 这类真实聊天内容。帧库是调试旁路, 不是业务数据源, 所以
落库前必须脱敏。

覆盖:
  1. uid / 长数字串被掩码 (保留前 3 后 2, 等长)
  2. 明文消息正文被替换
  3. payload_b64 里的数字段被掩码且**长度不变** (不破坏 protobuf 边界)
  4. 开关: IM_WS_MASK_PII=0 可关闭
  5. 脱敏不破坏 JSON 结构 (仍可解析)
"""
from __future__ import annotations

import base64
import importlib
import os
import unittest


def _reload_store(**env):
    """按给定环境变量重载 im_ws_store (模块级读环境变量)。"""
    old = {k: os.environ.get(k) for k in env}
    for k, v in env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    try:
        import console.im_ws_store as mod
        return importlib.reload(mod)
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class MaskingBase(unittest.TestCase):
    def setUp(self):
        self.mod = _reload_store()


class UidMasking(MaskingBase):
    def test_long_digits_masked_keeping_length(self):
        out = self.mod._mask_uids_text("uid=2351864965")
        self.assertNotIn("2351864965", out)
        self.assertEqual(len(out), len("uid=2351864965"))
        self.assertTrue(out.startswith("uid=235"))

    def test_short_numbers_untouched(self):
        """短数字 (房间号/数量) 不该被掩码 —— 掩码会让调试没法看。"""
        self.assertEqual(self.mod._mask_uids_text("count=123 room=456"),
                         "count=123 room=456")

    def test_non_string_passthrough(self):
        self.assertEqual(self.mod._mask_uids_text(""), "")
        self.assertIsNone(self.mod._mask_uids_text(None))


class BodyMasking(MaskingBase):
    def test_plain_message_body_replaced(self):
        body = '{"content": "还挺会选"}'
        out = self.mod._mask_body(body)
        self.assertNotIn("还挺会选", out)
        self.assertIn("脱敏", out)

    def test_uid_in_body_masked(self):
        body = '{"from": 2351864965, "content": "x"}'
        out = self.mod._mask_body(body)
        self.assertNotIn("2351864965", out)

    def test_stays_valid_json(self):
        body = '{"content": "私信内容", "f1": 2351864965}'
        out = self.mod._mask_body(body)
        import json
        parsed = json.loads(out)          # 不抛异常即通过
        self.assertIn("f1", parsed)

    def test_mask_disabled_keeps_original(self):
        mod = _reload_store(IM_WS_MASK_PII="0")
        body = '{"content": "原文保留"}'
        self.assertEqual(mod._mask_body(body), body)

    def test_uids_only_keeps_text(self):
        mod = _reload_store(IM_WS_MASK_UIDS_ONLY="1")
        body = '{"content": "正文保留"}'
        out = mod._mask_body(body)
        self.assertIn("正文保留", out)


class PayloadMasking(MaskingBase):
    def test_payload_digits_masked_length_preserved(self):
        """protobuf 的长度前缀不能变 —— 掩码必须等长。"""
        raw = b"\x08\x01\x12\x0a2351864965"
        b64 = base64.b64encode(raw).decode("ascii")
        out = self.mod._mask_payload_b64(b64)
        decoded = base64.b64decode(out)
        self.assertEqual(len(decoded), len(raw))
        self.assertNotIn(b"2351864965", decoded)

    def test_payload_disabled_keeps_original(self):
        mod = _reload_store(IM_WS_MASK_PII="0")
        raw = b"2351864965"
        b64 = base64.b64encode(raw).decode("ascii")
        self.assertEqual(mod._mask_payload_b64(b64), b64)

    def test_invalid_base64_passthrough(self):
        self.assertEqual(self.mod._mask_payload_b64("not-base64!!"), "not-base64!!")
        self.assertEqual(self.mod._mask_payload_b64(""), "")


class WritePathMasking(MaskingBase):
    def test_write_rows_applies_masking(self):
        """端到端: 走 _write_rows 落库, 检查库里存的是脱敏后的内容。"""
        import sqlite3
        import tempfile
        d = tempfile.mkdtemp(prefix="dy-wsmask-")
        path = os.path.join(d, "frames.sqlite3")
        body = '{"content": "真实私信内容", "f1": 2351864965}'
        b64 = base64.b64encode(b"2351864965").decode("ascii")
        self.mod._write_rows(path, [{
            "ts": 1.0, "wall": "w", "channel": "c", "dir": "RECV",
            "command": "text:1", "service": "s", "msg_id": "m",
            "body_json": body, "payload_b64": b64, "raw_len": 10,
            "account_id": "acct",
        }])
        conn = sqlite3.connect(path)
        try:
            got_body, got_b64 = conn.execute(
                "SELECT body_json, payload_b64 FROM im_ws_frames").fetchone()
        finally:
            conn.close()
        self.assertNotIn("真实私信内容", got_body)
        self.assertNotIn("2351864965", got_body)
        self.assertNotIn(b"2351864965", base64.b64decode(got_b64))


if __name__ == "__main__":
    unittest.main()
