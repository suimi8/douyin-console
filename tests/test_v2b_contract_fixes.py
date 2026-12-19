# -*- coding: utf-8 -*-
"""V2b 契约对齐回归 (2026-10-21 实测复现的三处缺陷):

* D-A (im_reply.py): dry_run 决策行完全不产出 ``peer_nickname``, 且
  ``engine`` 只在 can_reply=True 的行才有值 (非可回行恒空串, 面板整列
  空白) —— 实测响应: {"peer_nickname present: False", "engine": ""}。
  修复: 决策行总是带 peer_nickname (im_conversations 反查, 反查的实现
  同时补进 LLM prompt 的 peer_name —— db 行没有 sender_nickname 列)。
* D-B (store.im_messages): ``since`` 直接与毫秒列比较, 调用方传秒级
  (与输出行 create_time 同单位) 时比较恒真 → since 过滤静默失效。
  修复: 秒级 (<1e11) 自动 ×1000, 与 before 毫秒游标同口径。

全部离线, 不联网。
"""
from __future__ import annotations

import os
import tempfile
import time
import unittest

from console.im_reply import AutoReplier
from console.store import Store
import console.im_reply as mod

ME = "90000000001"
PEER = "96300000002"
CID = "0:1:%s:%s" % (ME, PEER)


class _CfgObj:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


def base_cfg(**over):
    v = {
        "im.mode": "auto_full",
        "security.allow_write": False,
        "im.kill_switch": False,
        "im.auto_reply_enabled": True,
        "im.auto_reply_engine": "template",
        "im.auto_reply_persona": "",
        "im.auto_reply_prompt": "",
        "im.auto_reply_max_per_hour": 20,
        "im.auto_reply_peer_cooldown_s": 0,
        "im.auto_reply_max_chars": 120,
        "im.auto_reply_context_turns": 6,
        "im.auto_reply_whitelist": "",
        "im.auto_reply_allow_refusal": True,
    }
    v.update(over)
    return _CfgObj(v)


def _msg(mid, sender=PEER, mtype=7, text="你好", ts_ms=None):
    return {"server_message_id": str(mid), "conversation_id": CID,
            "message_type": mtype, "sender_uid": sender,
            "content": text, "create_time": ts_ms or time.time() * 1000}


class ImMessagesSinceTest(unittest.IsolatedAsyncioTestCase):
    """D-B: since 秒/毫秒双单位等价。"""

    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "console.db")
        self.st = Store(self.path)
        await self.st.start()
        rows = [{"server_message_id": "m%d" % i,
                 "conversation_id": CID, "message_type": 7,
                 "sender_uid": PEER, "sec_sender": {},
                 "content": "c%d" % i, "ext": {},
                 "create_time": float(1700000000000 + i * 1000),
                 "version": 1, "status": 0, "content_obj": None}
                for i in range(6)]
        await self.st.write_im_messages("a1", rows)
        await self.st.flush()

    async def asyncTearDown(self) -> None:
        await self.st.close()
        self.tmp.cleanup()

    async def test_since_seconds_and_ms_agree(self) -> None:
        # 全部行 create_time = (1700000000000..1700000005000) ms
        anchor_s = 1700000002500 / 1000.0     # 秒
        anchor_ms = 1700000002500.0           # 毫秒
        out_s = self.st.im_messages("a1", CID, limit=10, since=anchor_s)
        out_ms = self.st.im_messages("a1", CID, limit=10, since=anchor_ms)
        self.assertEqual({r["server_message_id"] for r in out_s},
                         {r["server_message_id"] for r in out_ms})
        for r in out_s:
            self.assertGreaterEqual(r["create_time"] * 1000.0, anchor_ms,
                                    "since 过滤必须严格生效 (修复前传秒恒真)")
        self.assertEqual(len(out_s), 3)

    async def test_since_zero_kept_as_absolute_epoch(self) -> None:
        # 0 是合法绝对时间 (1970), 不当作"未传"; 秒 0 不放大, 直接比较。
        out = self.st.im_messages("a1", CID, limit=10, since=0)
        self.assertEqual(len(out), 6)


class DryRunDecisionSchemaTest(unittest.IsolatedAsyncioTestCase):
    """D-A: dry_run 决策行的 peer_nickname / engine 必须填充。"""

    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "console.db")
        self.st = Store(self.path)
        await self.st.start()

        class FakeAcct:
            account_id = "a1"
            cookies: dict = {}
            sign_material = {"uid": ME}

            def get(self, account_id):
                return self

        class FakeAcctStore:
            def __call__(self, *a, **k):
                return FakeAcct()

        self._old_account_store = mod.account_store
        mod.account_store = FakeAcctStore()
        self.ar = AutoReplier(self.st, base_cfg())
        await self.st.write_im_conversations("a1", [
            {"conversation_id": CID, "peer_uid": PEER,
             "peer_sec_uid": "MS4wLjABfake", "conversation_short_id": 123,
             "conv_type": 1, "create_time": time.time(),
             "update_time": time.time()}])
        await self.st.im_update_conv_profile("a1", CID, "测试昵称", "")
        rows = [_msg("n1", text="入住打了个招呼", ts_ms=time.time() * 1000),
                _msg("n2", mtype=50001, text="", ts_ms=time.time() * 1000 - 1000),
                _msg("n3", mtype=105, text="", ts_ms=time.time() * 1000 - 2000)]
        await self.st.write_im_messages("a1", rows)
        await self.st.flush()

    async def asyncTearDown(self) -> None:
        mod.account_store = self._old_account_store
        await self.st.close()
        self.tmp.cleanup()

    async def test_decisions_carry_nickname_and_engine(self) -> None:
        ds = await self.ar.dry_run_rows("a1", [], limit=1)  # sanity: no crash
        self.assertEqual(ds, [])
        rows = self.st.im_messages("a1", limit=50)
        ds = await self.ar.dry_run_rows(
            "a1", rows or [], limit=10)
        self.assertTrue(ds)
        ok_rows = [d for d in ds if d.get("peer_uid") == PEER]
        self.assertTrue(ok_rows, "入站文本消息必须出现在决策里")
        d = ok_rows[0]
        self.assertEqual(d.get("peer_nickname"), "测试昵称",
                         "决策行必须带上会话表已回填的昵称")
        self.assertEqual(d.get("can_reply"), True)
        self.assertEqual(d.get("engine"), "template",
                         "can_reply 行标注评估引擎")
        # 非 can_reply 行 (系统信令/卡片) 也要有 engine 标注, 不再空串
        bad = [x for x in ds if not x.get("can_reply")]
        self.assertTrue(bad)
        for x in bad:
            self.assertIn("engine", x)
        non_text = [x for x in bad if x.get("reason_code") == "not_text_msg"]
        self.assertTrue(non_text)
        self.assertEqual(non_text[0].get("engine"), "template",
                         "不可回行的 engine 也应标注 (修复前为空串)")

    async def test_nick_resolves_by_cid_or_peer_uid(self) -> None:
        # 反查 SQL 是 conversation_id OR peer_uid 双路; 本行两条都命中
        ds = await self.ar.dry_run_rows(
            "a1", [_msg("n9", text="单条", ts_ms=time.time() * 1000)
                   ], limit=5)
        self.assertTrue(ds)
        self.assertEqual(ds[0].get("peer_nickname"), "测试昵称")

    async def test_unknown_peer_gets_empty_nickname(self) -> None:
        fake_peer = "70000000003"
        unc = "0:1:%s:%s" % (ME, fake_peer)
        ds = await self.ar.dry_run_rows(
            "a1", [{"server_message_id": "n10", "conversation_id": unc,
                    "message_type": 7, "sender_uid": fake_peer,
                    "content": "hi", "create_time": time.time() * 1000}],
            limit=5)
        self.assertTrue(ds)
        self.assertEqual(ds[0].get("peer_nickname"), "",
                         "查不到昵称给空串, 不虚构")


if __name__ == "__main__":
    unittest.main()
