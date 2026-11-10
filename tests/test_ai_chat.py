# -*- coding: utf-8 -*-
"""Web AI 助手：每用户一条会话 / 安全拦截 / 历史与重置。"""
import os
import tempfile
import unittest

from console.ai_chat import AIChat
from console.store import Store


class _Cfg:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class _Router:
    def __init__(self):
        self.calls = []

    async def chat(self, messages, **kw):
        self.calls.append((messages, kw))
        return {"content": "这是助手回答。", "model_name": "fake",
                "provider_name": "fake-p", "latency_ms": 12,
                "total_tokens": 20}


class AIChatTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        path = os.path.join(tempfile.mkdtemp(prefix="dy-aichat-test-"), "c.db")
        self.st = Store(path)
        await self.st.start()
        self.router = _Router()
        self.cfg = {
            "ai.web_chat_enabled": True,
            "ai.web_chat_search": False,
            "ai.web_chat_history_turns": 20,
            "ai.web_chat_max_chars": 4000,
            "ai.web_chat_max_users": 50,
            "websearch.enabled": False,
        }
        self.ai = AIChat(self.st, _Cfg(self.cfg), lambda: self.router)

    async def asyncTearDown(self):
        await self.st.close()

    async def test_single_session_and_history(self):
        r1 = await self.ai.chat("u1", "你好")
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["content"], "这是助手回答。")
        r2 = await self.ai.chat("u1", "继续")
        self.assertTrue(r2["ok"])
        h = self.ai.history("u1")
        self.assertEqual(len(h["messages"]), 4)
        self.assertEqual(len(self.st.ai_chat_sessions()), 1)
        # 第二次调用应把第一轮作为历史传给模型
        self.assertEqual(len(self.router.calls[1][0]), 4)

    async def test_reset_keeps_one_session(self):
        await self.ai.chat("u1", "第一句")
        await self.ai.chat("u1", "第二句", reset=True)
        h = self.ai.history("u1")
        self.assertEqual(len(h["messages"]), 2)
        self.assertEqual(len(self.st.ai_chat_sessions()), 1)

    async def test_high_risk_blocked_without_llm(self):
        r = await self.ai.chat("u1", "我现在就想死，准备跳楼")
        self.assertTrue(r["ok"])
        self.assertTrue(r.get("blocked"))
        self.assertEqual(self.router.calls, [])
        self.assertIn("110", r["content"])
        self.assertEqual(len(self.st.ai_chat_messages("u1")), 2)

    async def test_clear(self):
        await self.ai.chat("u1", "你好")
        r = await self.ai.clear("u1")
        self.assertTrue(r["ok"])
        self.assertEqual(self.st.ai_chat_messages("u1"), [])
        self.assertIsNone(self.st.ai_chat_session("u1"))

    async def test_user_key_sanitized(self):
        r = await self.ai.chat("../../etc/passwd", "你好")
        self.assertTrue(r["ok"])
        self.assertNotIn("/", r["user_key"])


if __name__ == "__main__":
    unittest.main()
