# -*- coding: utf-8 -*-
"""F3 V3 审计修复回归: 决策矩阵白名单口径 + 并发双发送防重 + 上下文轮次。

对应缺陷 (2026-10-21 V3 静态深梳):
* D1 高危: `AutoReplier._allowed` 里的白名单检查不考虑 im.mode, 导致
  "auto_full + 白名单非空 + 陌生人" 的 F3 陌生人 auto_full 通道被堵死
  (与 should_reply 决策矩阵、模块 docstring、前端开关语意全部矛盾)。
* D2 高危: 防重三层 (auto_reply_exists / im_reply_seen / 水位) 都是
  "读-判-后记账", 记账发生在 LLM+发送之后; 并发 handle 同一条消息会
  双发送双计配额 → 进程内占位 (in-flight) 堵住竞态窗口。
* D5 中低: context_turns 配置 6 轮 → 收集 12 条, 但 build_dm_messages
  硬编码 [-8:] 再截成 4 轮, 用户配置与实际上下文不一致 → dm 场景改为
  不二次截断 (收集侧已精确取数)。

全部离线, 不联网。
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import console.im_reply as im_reply
from console import ai_safety as safety
from console.im_reply import AutoReplier
from console.store import Store

ME = "90000000001"
PEER = "96300000001"
STRANGER = "73000000002"
CID_OK = "0:1:%s:%s" % (ME, PEER)
CID_STRANGER = "0:1:%s:%s" % (ME, STRANGER)


class _CfgObj:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


def base_cfg(**over):
    v = {
        "im.mode": "auto_full",
        "security.allow_write": True,
        "im.kill_switch": False,
        "im.auto_reply_enabled": True,
        "im.auto_reply_engine": "template",
        "im.auto_reply_persona": "",
        "im.auto_reply_prompt": "",
        "im.auto_reply_max_per_hour": 20,
        "im.auto_reply_peer_cooldown_s": 0,
        "im.auto_reply_max_chars": 200,
        "im.auto_reply_context_turns": 6,
        "im.auto_reply_whitelist": "",
        "im.auto_reply_allow_refusal": True,
    }
    v.update(over)
    return _CfgObj(v)


class _FakeAcct:
    account_id = "a1"
    cookies = {"sessionid_snippet": "offline-test-only"}
    sign_material = {"uid": ME}


class _FakeAcctStore:
    def get(self, account_id):
        return _FakeAcct()


def _msg(mid, cid, sender, text, ts, mtype=7):
    return {"server_message_id": str(mid), "conversation_id": cid,
            "message_type": mtype, "sender_uid": sender, "content": text,
            "create_time": ts}


class DecisionMatrixWhitelistTest(unittest.TestCase):
    """D1: 白名单 × im.mode 与 should_reply 决策矩阵必须同口径。"""

    def setUp(self):
        self.ar = AutoReplier(None, None)

        class FakeStore:
            def auto_reply_peer_last(self, a, p):
                return 0.0

            def auto_reply_sent_since(self, a, since):
                return 0
        self.ar.store = FakeStore()

    def _should(self, mode, whitelist, peer):
        cfg = {"enabled": True, "kill_switch": False, "mode": mode,
               "whitelist": whitelist, "peer_cooldown_s": 0,
               "max_per_hour": 20, "allow_refusal": True, "engine": "template",
               "persona": "", "prompt": "", "max_chars": 200,
               "context_turns": 6, "allow_write": True}
        return self.ar.should_reply(
            "a1", _msg("m1", "cid", peer, "hi", time.time() * 1000), cfg,
            me=ME)

    def test_stranger_replies_in_auto_full_even_with_nonempty_whitelist(self):
        can, code, _ = self._should("auto_full", PEER, STRANGER)
        self.assertTrue(can, "auto_full 陌生人通道必须可用 (复现缺陷前被堵死)")

    def test_stranger_still_blocked_in_auto_whitelist(self):
        can, code, reason = self._should("auto_whitelist", PEER, STRANGER)
        self.assertFalse(can)
        self.assertEqual(code, "not_in_whitelist")

    def test_whitelist_member_replies_in_both_auto_modes(self):
        for mode in ("auto_whitelist", "auto_full"):
            can, code, _ = self._should(mode, PEER, PEER)
            self.assertTrue(can, mode)

    def test_empty_whitelist_is_all_peers(self):
        for mode in ("auto_whitelist", "auto_full"):
            can, _, _ = self._should(mode, "", STRANGER)
            self.assertTrue(can, mode)

    def test_allowed_reason_carried_back_when_block(self):
        # 触发冷却的条目仍给 _REASON_CODES 映射 (防白名单修复破坏限速路径)
        cfg = {"enabled": True, "kill_switch": False, "mode": "auto_full",
               "whitelist": "", "peer_cooldown_s": 3600,
               "max_per_hour": 20, "allow_refusal": True, "engine": "template",
               "persona": "", "prompt": "", "max_chars": 200,
               "context_turns": 6, "allow_write": True}
        self.ar._last[("a1", PEER)] = time.time()
        reason = self.ar._allowed("a1", PEER, cfg)
        self.assertEqual(reason, "同一会话冷却中")
        can, code, _ = self.ar.should_reply(
            "a1", _msg("m2", "cid", PEER, "hi", time.time() * 1000), cfg,
            me=ME)
        self.assertFalse(can)
        self.assertEqual(code, "peer_cooldown")


class InFlightDoubleSendTest(unittest.IsolatedAsyncioTestCase):
    """D2: 同一消息并发 handle 只允许一条完整流程。"""

    async def asyncSetUp(self):
        self.db = os.path.join(tempfile.mkdtemp(prefix="dy-v3-"), "c.db")
        self.st = Store(self.db)
        await self.st.start()
        await self.st.flush()
        self.calls = []

        async def fake_send(cookies, cid, text, **kw):
            await asyncio.sleep(0.05)          # 放大竞态窗口
            self.calls.append((cid, text))
            return {"ok": True, "server_message_id": 777}

        def router():
            class R:
                reg = type("reg", (), {
                    "resolve_chain": staticmethod(lambda x: "c")})()

                async def chat(self, msgs, **kw):
                    return {"content": "在的呦", "model_name": "fake"}
            return R()

        for p in (
            mock.patch.object(im_reply, "account_store", _FakeAcctStore),
            mock.patch.object(im_reply, "reply_in_conversation", fake_send),
            mock.patch.object(im_reply, "get_router", router),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.ar = AutoReplier(self.st, base_cfg(**{
            "im.auto_reply_engine": "ai"}))

    async def asyncTearDown(self):
        await self.st.close()

    async def test_concurrent_same_message_sends_once(self):
        m = _msg("mm1", CID_STRANGER, STRANGER, "你好呀", time.time() * 1000)
        rs = await asyncio.gather(self.ar.handle("a1", m),
                                  self.ar.handle("a1", m))
        await self.st.flush()
        oks = [r.get("ok") for r in rs]
        self.assertEqual(len(self.calls), 1, "双发送 = 重复打扰 + 双计配额")
        self.assertEqual(oks.count(True), 1)
        lost = [r for r in rs if not r.get("ok")]
        self.assertTrue(lost)
        self.assertEqual(lost[0].get("reason_code"), "in_flight")

    async def test_sequential_replay_after_done_is_deduped(self):
        m = _msg("mm2", CID_STRANGER, STRANGER, "你好呀", time.time() * 1000)
        await self.ar.handle("a1", m)
        await self.st.flush()
        r = await self.ar.handle("a1", m)
        await self.st.flush()
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(r["ok"])
        self.assertIn("已处理", r["skipped"])
        # 占位清理: 无残留
        self.assertEqual(self.ar._inflight, {})

    async def test_no_reply_log_rows_from_inflight_skip(self):
        """被并发防重挡下的那次调用**不落账** (记账归真正完成的那条流)。"""
        m = _msg("mm3", CID_STRANGER, STRANGER, "你好呀", time.time() * 1000)
        await asyncio.gather(self.ar.handle("a1", m),
                             self.ar.handle("a1", m))
        await self.st.flush()
        conn = sqlite3.connect(self.db)
        try:
            rows = conn.execute(
                "SELECT msg_id, count(*) c FROM im_reply_log GROUP BY msg_id"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(rows, [(str(m["server_message_id"]), 1)])

    async def test_two_concurrent_run_cycles_different_msgs(self):
        """不同消息并发不互相误伤 (占位键按 mid 区分)。"""
        base = time.time() * 1000
        m1 = _msg("cc1", CID_STRANGER, STRANGER, "第一句", base)
        m2 = _msg("cc2", CID_STRANGER, STRANGER, "第二句", base + 1000)
        rs = await asyncio.gather(self.ar.handle("a1", m1),
                                  self.ar.handle("a1", m2))
        await self.st.flush()
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all(r.get("ok") for r in rs), rs)


class DmContextTurnsTest(unittest.TestCase):
    """D5: dm 上下文条数不再被硬编码 8 条二次截断。"""

    def test_full_history_passes_through(self):
        history = [{"role": "user", "content": "user消息%d" % i}
                   for i in range(12)]
        msgs = safety.build_dm_messages(persona="", peer_name="路人",
                                        text="现在这条", history=history,
                                        extra="", max_history_msgs=None)
        hist = [m for m in msgs
                if m["role"] != "system" and m["content"] != "现在这条"]
        self.assertEqual(len(hist), 12)

    def test_default_cap_still_8_for_other_callers(self):
        history = [{"role": "user", "content": "u%d" % i} for i in range(12)]
        msgs = safety.build_dm_messages(persona="", peer_name="x", text="t",
                                        history=history, extra="")
        hist = [m for m in msgs if m["role"] != "system"
                and m["content"] != "t"]
        self.assertEqual(len(hist), 8)


if __name__ == "__main__":
    unittest.main()
