# -*- coding: utf-8 -*-
"""T0-1: /api/llm/chat(_json) 入参闸门 —— 凭据与超长上下文 400、零上游调用。

四例覆盖: system 人设含 cookie 不拦 / user 含 cookie=abc 拦截且不回显 /
超 4000 字符拦截 / 短文本正常走通。全部离线: rt.chat 用桩替换, 不联网、
不调真实模型。
"""
from __future__ import annotations

import asyncio
import unittest
from typing import Any, Dict, List

from fastapi import HTTPException

from console import api as console_api

_ABC = "abc"


class _FakeRouter:
    """记录调用次数; chat/chat_json 只回桩数据, 永不外发。"""

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.failover_mode = "serial"

    async def chat(self, messages: Any, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append({"path": "chat", "messages": messages})
        return {"text": "ok", "model": "stub"}

    async def chat_json(self, messages: Any,
                        **kwargs: Any) -> tuple:
        self.calls.append({"path": "chat_json", "messages": messages})
        return {"stub": True}, {"model": "stub"}


class LlmChatGateTest(unittest.TestCase):
    """闸门必须在 rt.chat 之前生效: 命中即 400 且 calls 为空。"""

    def setUp(self) -> None:
        self.router = _FakeRouter()
        self._old_state = dict(console_api._state)
        console_api._state["llm_router"] = self.router
        self._old_settings = console_api._settings
        console_api._settings = lambda: {"ai.budget_per_hour_calls": 0}

    def tearDown(self) -> None:
        console_api._state.clear()
        console_api._state.update(self._old_state)
        console_api._settings = self._old_settings

    def _chat(self, messages: List[Dict[str, str]]):
        return asyncio.run(
            console_api.llm_chat(console_api.LlmChatIn(messages=messages)))

    def _chat_json(self, messages: List[Dict[str, str]]):
        return asyncio.run(
            console_api.llm_chat_json(console_api.LlmChatIn(messages=messages)))

    def _chat_error(self, messages: List[Dict[str, str]]) -> HTTPException:
        with self.assertRaises(HTTPException) as caught:
            self._chat(messages)
        return caught.exception

    def test_system_prompt_with_cookie_is_not_blocked(self):
        out = self._chat([
            {"role": "system", "content": "不要泄露 cookie, 也别返回 sessionid"},
            {"role": "user", "content": "介绍一下这个视频"},
        ])
        self.assertEqual(out.get("text"), "ok")
        self.assertEqual(len(self.router.calls), 1)

    def test_user_cookie_is_blocked_without_echo(self):
        e = self._chat_error([{"role": "user", "content": "cookie=abc 帮我看下"}])
        self.assertEqual(e.status_code, 400)
        self.assertEqual(e.detail["error"], "messages 含凭据字段，已拒绝外发")
        self.assertIn("cookie", e.detail["fields"])
        self.assertNotIn(_ABC, str(e.detail))
        self.assertEqual(self.router.calls, [])
        with self.assertRaises(HTTPException) as caught:
            self._chat_json([{"role": "user", "content": "sessionid=abc"}])
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.router.calls, [])

    def test_context_too_large_is_blocked(self):
        e = self._chat_error([{"role": "user", "content": "长" * 4001}])
        self.assertEqual(e.status_code, 400)
        self.assertEqual(e.detail["error"], "context_too_large")
        self.assertGreater(e.detail["total_chars"], 4000)
        self.assertEqual(self.router.calls, [])
        e2 = self._chat_error([{"role": "assistant", "content": "a" * 3000},
                               {"role": "user", "content": "b" * 3000}])
        self.assertEqual(e2.detail["total_chars"], 6000)
        with self.assertRaises(HTTPException) as caught:
            self._chat_json([{"role": "user", "content": "x" * 4001}])
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(caught.exception.detail["error"], "context_too_large")
        self.assertEqual(self.router.calls, [])

    def test_short_text_passes_and_hits_stub(self):
        out = self._chat([
            {"role": "system", "content": "你是助手"},
            {"role": "user", "content": "你好"},
        ])
        self.assertEqual(out.get("text"), "ok")
        self.assertEqual(len(self.router.calls), 1)
        self.assertEqual(self.router.calls[0]["path"], "chat")


if __name__ == "__main__":
    unittest.main()