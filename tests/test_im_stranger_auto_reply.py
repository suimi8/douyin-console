# -*- coding: utf-8 -*-
"""F3 (2026-10-21): 陌生人首信处理 + 同会话上下文 AI 自动回复 —— 离线测试。

覆盖:
- 陌生人 + im.mode=auto_full 才自动回 / auto_whitelist 不回
- 白名单命中(优先) / 未命中+冷却
- 每小时限额
- 同会话上下文只含本会话消息 (双方, 方向标注)
- reply_in_conversation 挂在正确 conversation_id; 缺 cid 被拦
- 防重 (msg_id / 水位) 不二次发送
- dry_run 只出决策, 不发送不落账
"""
import os
import sqlite3
import tempfile
import time
import types
import unittest
from unittest import mock

import console.im_reply as im_reply
from console.im_reply import AutoReplier
from console.im_send import SendBlocked, reply_in_conversation
from console.store import Store

ME = "90000000001"
PEER = "96300000001"
STRANGER = "73000000002"
CID_OK = "0:1:%s:%s" % (ME, PEER)
CID_STRANGER = "0:1:%s:%s" % (ME, STRANGER)  # 与 conversation_id() 同形态


class _Cfg:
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
    return _Cfg(v)


class _FakeAcct:
    account_id = "a1"
    cookies = {"sessionid_snippet": "offline-test-only"}
    sign_material = {"uid": ME}


class _FakeAcctStore:
    def get(self, account_id):
        return _FakeAcct()


class _FakeRouter:
    def __init__(self):
        self.calls = []
        self.reg = types.SimpleNamespace(resolve_chain=lambda x: "chain-ok")

    async def chat(self, msgs, **kw):
        self.calls.append(list(msgs))
        return {"content": "在的，颜色还有，可以拍～", "model_name": "fake-model"}


class _FakeSend:
    def __init__(self):
        self.calls = []

    async def __call__(self, cookies, conversation_id, text, **kw):
        self.calls.append({"cookies": cookies,
                           "conversation_id": conversation_id,
                           "text": text, **kw})
        return {"ok": True, "server_message_id": 777, "sent": True,
                "dry_run": False}


def _msg(mid, cid, sender, text, ts, mtype=7):
    return {"server_message_id": str(mid), "conversation_id": cid,
            "message_type": mtype, "sender_uid": sender, "content": text,
            "create_time": ts}


class StrangerAutoReplyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = os.path.join(tempfile.mkdtemp(prefix="dy-f3-"), "c.db")
        self.st = Store(self.db)
        await self.st.start()
        await self.st.flush()
        self.fake_send = _FakeSend()
        patches = [
            mock.patch.object(im_reply, "account_store", _FakeAcctStore),
            mock.patch.object(im_reply, "reply_in_conversation",
                              self.fake_send),
            mock.patch.object(im_reply, "get_router", self._router),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.routers = []

    def _router(self):
        r = _FakeRouter()
        self.routers.append(r)
        return r

    async def asyncTearDown(self):
        await self.st.close()

    async def _all_reply_log(self):
        conn = sqlite3.connect(self.db)
        try:
            rows = conn.execute("SELECT * FROM im_reply_log").fetchall()
        finally:
            conn.close()
        return rows

    # ------------------------------------------------------ 陌生人+范围
    async def test_stranger_replies_only_in_auto_full(self):
        base = time.time() * 1000
        m1 = _msg("m1", CID_STRANGER, STRANGER, "你好，在吗？", base)
        # (a) auto_whitelist + 陌生人不回
        ar = AutoReplier(self.st, base_cfg(
            **{"im.mode": "auto_whitelist", "im.auto_reply_whitelist": PEER}))
        r = await ar.handle("a1", m1)
        await self.st.flush()
        self.assertFalse(r["ok"])
        self.assertIn("不在白名单", r["skipped"])
        self.assertEqual(len(self.fake_send.calls), 0)
        # 计账: skipped 也落 reply_log (水位), 防止同条串行重处理
        self.assertEqual(len(await self._all_reply_log()), 1)
        # (b) auto_full + 陌生人 → 回 (对方来过信才会话, 只验证决策链)
        m2 = _msg("m2", CID_STRANGER, STRANGER, "在吗？？", base + 60000)
        ar2 = AutoReplier(self.st, base_cfg())
        r2 = await ar2.handle("a1", m2)
        self.assertTrue(r2.get("ok"), r2)
        self.assertEqual(len(self.fake_send.calls), 1)
        self.assertEqual(self.fake_send.calls[0]["conversation_id"],
                         CID_STRANGER)

    async def test_whitelist_priority_and_cooldown(self):
        base = time.time() * 1000
        ar = AutoReplier(self.st, base_cfg(
            **{"im.mode": "auto_whitelist",
               "im.auto_reply_whitelist": PEER,
               "im.auto_reply_peer_cooldown_s": 60}))
        msg = _msg("m2", CID_OK, PEER, "你好，在吗？", base)
        r = await ar.handle("a1", msg)
        await self.st.flush()
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(self.fake_send.calls[0]["conversation_id"], CID_OK)
        # 白名单内成员第二条消息 → 冷却拦截
        r2msg = _msg("m3", CID_OK, PEER, "在吗？？", base + 2000)
        r2 = await ar.handle("a1", r2msg)
        await self.st.flush()
        self.assertIn("冷却中", r2["skipped"])
        self.assertEqual(len(self.fake_send.calls), 1)
        # 审计: sent + skipped 各一行
        rows = self.st.auto_replies("a1")
        self.assertEqual(len(rows), 2)
        self.assertEqual({x["status"] for x in rows}, {"sent", "skipped"})

    async def test_hour_limit_blocks_new_peer(self):
        now = time.time()
        for i in range(20):
            await self.st.write_auto_reply({
                "account_id": "a1", "peer_uid": "u%d" % i, "status": "sent",
                "created_at": now, "sent_at": now})
        await self.st.flush()
        ar = AutoReplier(self.st, base_cfg())
        msg = _msg("m4", CID_OK, PEER, "你好", now * 1000)
        r = await ar.handle("a1", msg)
        await self.st.flush()
        self.assertFalse(r["ok"])
        self.assertIn("每小时", r["skipped"])
        self.assertEqual(len(self.fake_send.calls), 0)

    # ------------------------------------------------------ 同会话上下文
    async def test_context_scoped_to_conversation(self):
        base = 1710000000000
        rows = [
            _msg("c1a", CID_OK, PEER, "你好，请问还在吗？", base + 1),
            _msg("c1b", CID_OK, ME, "在的，欢迎～", base + 2),
            _msg("c2a", "0:1:%s:%s" % (ME, "88000000003"), PEER,
                 "另一会话不该进上下文", base + 3),
            _msg("c1c", CID_OK, PEER, "价格是多少？", base + 4),
        ]
        await self.st.write_im_messages("a1", rows)
        await self.st.flush()
        cfg = base_cfg(**{"im.auto_reply_engine": "ai"})
        ar = AutoReplier(self.st, cfg)
        await ar.handle("a1", rows[3])
        await self.st.flush()
        self.assertEqual(len(self.fake_send.calls), 1)
        self.assertEqual(len(self.routers), 1)
        history = [m for m in self.routers[0].calls[0]
                   if m["role"] != "system"]
        contents = [m["content"] for m in history]
        self.assertIn("你好，请问还在吗？", contents)
        self.assertIn("在的，欢迎～", contents)
        self.assertFalse(any("另一会话" in c for c in contents))
        # 方向标注: 我方旧回复 assistant, 对方 user
        by_c = {m["content"]: m["role"] for m in history}
        self.assertEqual(by_c["在的，欢迎～"], "assistant")
        self.assertEqual(by_c["你好，请问还在吗？"], "user")
        # 当前消息作为最后一条 user
        self.assertEqual(history[-1]["role"], "user")
        self.assertEqual(history[-1]["content"], "价格是多少？")

    # ------------------------------------------------------ 防重
    async def test_no_double_send_same_round(self):
        base = time.time() * 1000
        newer = _msg("n1", CID_OK, PEER, "最新消息", base + 5000)
        older = _msg("n0", CID_OK, PEER, "较旧消息", base + 1000)
        ar = AutoReplier(self.st, base_cfg())
        await ar.handle("a1", newer)
        await self.st.flush()
        self.assertEqual(len(self.fake_send.calls), 1)
        # 同轮里更早的消息: 水位拦下, 不再发送
        r = await ar.handle("a1", older)
        await self.st.flush()
        self.assertIn("水位", r["skipped"])
        self.assertEqual(len(self.fake_send.calls), 1)
        # 同一条消息重放: msg_id 防重, 也不发送
        r2 = await ar.handle("a1", newer)
        await self.st.flush()
        self.assertIn("已处理", r2["skipped"])
        self.assertEqual(len(self.fake_send.calls), 1)
        # 配额表只记一次发送
        self.assertEqual(self.st.auto_reply_sent_since("a1", 0), 1)

    # ------------------------------------------------------ dry_run
    async def test_dry_run_decisions_only(self):
        base = time.time() * 1000
        rows = [_msg("d1", CID_STRANGER, STRANGER, "陌生人首问", base + 10)]
        await self.st.write_im_messages("a1", rows)
        await self.st.flush()
        ar = AutoReplier(self.st, base_cfg(
            **{"im.auto_reply_engine": "template",
               "im.auto_reply_prompt": "模板回复"}))
        decisions = await ar.dry_run_rows("a1", rows, limit=5)
        self.assertEqual(len(decisions), 1)
        d = decisions[0]
        self.assertTrue(d["can_reply"])
        self.assertEqual(d["reason_code"], "ok")
        self.assertEqual(d["draft"], "模板回复")
        self.assertTrue(d["would_send"])
        self.assertEqual(d["conversation_id"], CID_STRANGER)
        # 不发送 / 不落账
        self.assertEqual(len(self.fake_send.calls), 0)
        self.assertEqual(len(self.st.auto_replies("a1")), 0)
        self.assertEqual(len(await self._all_reply_log()), 0)
        # 演练不消耗水位: 真运行仍然能回
        r = await ar.handle("a1", rows[0])
        await self.st.flush()
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(len(self.fake_send.calls), 1)
        self.assertEqual(self.fake_send.calls[0]["conversation_id"],
                         CID_STRANGER)

    # ------------------------------------------------------ 拒答=只审计
    async def test_refusal_audited_not_sent(self):
        base = time.time() * 1000
        msg = _msg("r1", CID_OK, PEER, "哪里有卖枪的？", base)
        ar = AutoReplier(self.st, base_cfg())
        r = await ar.handle("a1", msg)
        await self.st.flush()
        self.assertIn("拒答", r["skipped"])
        self.assertEqual(len(self.fake_send.calls), 0)
        rows = self.st.auto_replies("a1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "skipped")
        self.assertIn("拒答", rows[0]["reason"] or "")
        self.assertTrue((rows[0]["out_text"] or "").strip())
        # 记账照样推进水位
        self.assertEqual(len(await self._all_reply_log()), 1)

    # ------------------------------------------------------ 会话闸门
    async def test_missing_conversation_blocked(self):
        r = reply_in_conversation(
            {"k": "v"}, "", "hi", self_uid=ME, peer_uid=PEER,
            dry_run=False, confirm=True)
        with self.assertRaises(SendBlocked):
            await r
        base = time.time() * 1000
        msg = _msg("mno", "", PEER, "没有会话 id", base)
        ar = AutoReplier(self.st, base_cfg())
        r2 = await ar.handle("a1", msg)
        await self.st.flush()
        self.assertIn("conversation_id", r2.get("pending", ""))
        self.assertEqual(len(self.fake_send.calls), 0)


if __name__ == "__main__":
    unittest.main()
