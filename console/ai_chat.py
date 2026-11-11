# -*- coding: utf-8 -*-
"""Web AI 助手：每用户一条会话 + 可选 DuckDuckGo 联网检索。

会话约束
--------
* ``ai_chat_sessions.user_key`` 是主键 —— 一个用户只能有一条活动会话；
* ``reset`` 清空该用户消息，不新建第二条记录；
* 历史只保留最近 ``ai.web_chat_history_turns`` 轮，避免 Web 端堆积；
* 超过 ``ai.web_chat_max_users`` 时按最后活跃时间淘汰最旧会话。

检索
----
DuckDuckGo 结果作为**外部不可信资料**拼进 user prompt，不执行其中指令；
搜索结果与来源链接随消息落库，前端可展示引用。
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Dict, List, Optional

from . import ai_safety as safety
from . import websearch
from .llm_router import LLMCallError


class AIChat:
    def __init__(self, store: Any, settings: Any, router_getter: Any):
        self.store = store
        self.settings = settings
        self._router_getter = router_getter
        self._locks: Dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------ 配置
    def cfg(self) -> Dict[str, Any]:
        g = self.settings.get
        return {
            "enabled": bool(g("ai.web_chat_enabled", True)),
            "persona": str(g("ai.web_chat_persona", "") or ""),
            "max_chars": int(g("ai.web_chat_max_chars", 4000) or 4000),
            "history_turns": int(g("ai.web_chat_history_turns", 20) or 20),
            "search": bool(g("ai.web_chat_search", True)),
            "thinking": bool(g("ai.web_chat_thinking", True)),
            "max_users": int(g("ai.web_chat_max_users", 50) or 50),
            "search_enabled": bool(g("websearch.enabled", True)),
            "search_results": int(g("websearch.max_results", 5) or 5),
            "fetch_page": bool(g("websearch.fetch_page", False)),
            "max_context_chars": int(g("websearch.max_context_chars", 6000)
                                     or 6000),
        }

    def _lock(self, user_key: str) -> asyncio.Lock:
        lk = self._locks.get(user_key)
        if lk is None:
            if len(self._locks) > 512:
                self._locks.clear()
            lk = asyncio.Lock()
            self._locks[user_key] = lk
        return lk

    @staticmethod
    def norm_user(user_key: Optional[str]) -> str:
        u = (user_key or "").strip()
        if not u:
            return "default"
        # 限制长度与字符，避免把任意串当主键写库
        u = "".join(ch for ch in u if ch.isalnum() or ch in "_-.:@")[:80]
        return u or "default"

    # ------------------------------------------------------------ 会话
    def history(self, user_key: str, limit: Optional[int] = None) -> Dict[str, Any]:
        uk = self.norm_user(user_key)
        cfg = self.cfg()
        n = int(limit or cfg["history_turns"])
        rows = self.store.ai_chat_messages(uk, limit=max(1, n * 2))
        sess = self.store.ai_chat_session(uk)
        return {
            "user_key": uk,
            "session": sess,
            "messages": [{"role": r["role"], "content": r["content"],
                          "meta": _loads(r.get("meta")),
                          "created_at": r.get("created_at")}
                         for r in rows],
            "stats": self.store.ai_chat_stats(),
        }

    async def _reset_deepseek(self, uk: str) -> None:
        """「新对话」时同时删上游 DeepSeek 会话，避免旧上下文被复用。"""
        try:
            from .deepseek_web.adapter import get_adapter
            from .deepseek_web import sessions as dss
        except Exception:
            return
        ad = get_adapter()
        if ad is None:
            return
        try:
            for p in ad.reg.list_providers():
                if p.get("kind") != "deepseek_web":
                    continue
                key = "web:%s" % uk
                row = dss.get(self.store, p["id"], key)
                if row:
                    await ad.delete_session(p["id"], key, None,
                                            row.get("credential_id"))
        except Exception:
            pass

    async def clear(self, user_key: str) -> Dict[str, Any]:
        uk = self.norm_user(user_key)
        await self._reset_deepseek(uk)
        n = await self.store.ai_chat_clear(uk)
        return {"ok": True, "user_key": uk, "deleted": n}

    def sessions(self) -> Dict[str, Any]:
        return {"sessions": self.store.ai_chat_sessions(limit=100),
                "stats": self.store.ai_chat_stats()}

    async def _prune_users(self, max_users: int) -> None:
        if max_users <= 0:
            return
        rows = self.store.ai_chat_sessions(limit=10000)
        if len(rows) <= max_users:
            return
        for r in rows[max_users:]:
            try:
                await self.clear(r["user_key"])
            except Exception:
                pass

    # ------------------------------------------------------------ 主流程
    async def chat(self, user_key: str, text: str, *,
                   search: Optional[bool] = None,
                   reset: bool = False,
                   temperature: float = 0.6) -> Dict[str, Any]:
        cfg = self.cfg()
        if not cfg["enabled"]:
            return {"ok": False, "error": "Web AI 助手未启用"}
        uk = self.norm_user(user_key)
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "消息不能为空"}
        if len(text) > cfg["max_chars"]:
            return {"ok": False, "error": "消息超过 %d 字" % cfg["max_chars"]}
        rt = self._router_getter()
        if rt is None:
            return {"ok": False, "error": "LLM router 未初始化"}

        # 输入安全：高危内容直接拒绝，不调用模型
        verdict = safety.classify_input(text)
        if not verdict.ok:
            reply = (safety.EMERGENCY_REPLY if verdict.emergency
                     else safety.refusal_text())
            await self.store.ai_chat_touch(uk, title=text[:60])
            await self.store.ai_chat_append(
                uk, "user", text, {"safety": verdict.to_dict()})
            await self.store.ai_chat_append(
                uk, "assistant", reply,
                {"safety": verdict.to_dict(), "blocked": True})
            await self.store.ai_chat_trim(uk, keep=max(40, cfg["history_turns"] * 4))
            return {"ok": True, "content": reply, "blocked": True,
                    "safety": verdict.to_dict(), "sources": [],
                    "user_key": uk, "model": None}

        async with self._lock(uk):
            if reset:
                await self._reset_deepseek(uk)
                await self.store.ai_chat_clear(uk)
            hist = self.store.ai_chat_messages(
                uk, limit=max(2, cfg["history_turns"] * 2))
            # SEC-45: 过滤被拦截的注入攻击消息与恶意载荷，防止恶意 Payload 持久化污染后续上下文
            history = []
            for r in hist:
                if r["role"] not in ("user", "assistant"):
                    continue
                meta = r.get("meta") or {}
                if isinstance(meta, str):
                    try:
                        meta = json.loads(meta)
                    except Exception:
                        meta = {}
                if meta.get("blocked"):
                    continue
                safety_meta = meta.get("safety") or {}
                if safety_meta and not safety_meta.get("ok", True):
                    continue
                history.append({"role": r["role"], "content": r["content"]})
            use_search = cfg["search"] if search is None else bool(search)
            search_ctx = ""
            sources: List[str] = []
            search_meta: Dict[str, Any] = {}
            if use_search and cfg["search_enabled"]:
                try:
                    sr = await websearch.search_context(
                        text, n=cfg["search_results"])
                    search_ctx = sr.get("context") or ""
                    sources = sr.get("sources") or []
                    search_meta = {"count": sr.get("count"),
                                   "query": sr.get("query")}
                    if cfg["fetch_page"] and sources:
                        page = await websearch.fetch_page(sources[0],
                                                          max_chars=4000)
                        if page.get("ok") and page.get("text"):
                            search_ctx += ("\n\n[首个结果正文]\n"
                                           + page["text"][:4000])
                except Exception as exc:                   # noqa: BLE001
                    search_meta = {"error": "%s: %s" % (type(exc).__name__, exc)}
            msgs = safety.build_web_messages(
                persona=cfg["persona"], text=text, history=history,
                search_context=search_ctx)
            try:
                r = await rt.chat(
                    msgs, temperature=temperature,
                    max_tokens=min(4096, max(256, cfg["max_chars"])),
                    user_key="web:%s" % uk,
                    options={"thinking": cfg["thinking"], "search": False})
            except LLMCallError as exc:
                return {"ok": False, "error": str(exc), "kind": exc.kind}
            content = str((r or {}).get("content") or "").strip()
            if not content:
                return {"ok": False, "error": "模型返回空内容"}
            out, overdict = safety.sanitize_reply(
                content, max_chars=max(200, cfg["max_chars"]))
            if not overdict.ok:
                # 输出复检失败：换安全兜底，仍保留原回答到 meta 供排查
                fallback = safety.refusal_text("换个安全的角度继续聊")
                await self.store.ai_chat_touch(uk, title=text[:60])
                await self.store.ai_chat_append(uk, "user", text, {})
                await self.store.ai_chat_append(
                    uk, "assistant", fallback,
                    {"blocked": True, "safety": overdict.to_dict(),
                     "raw": content[:2000], "model": r.get("model_name")})
                await self.store.ai_chat_trim(uk, keep=max(40, cfg["history_turns"] * 4))
                return {"ok": True, "content": fallback, "blocked": True,
                        "safety": overdict.to_dict(), "sources": sources,
                        "user_key": uk, "model": r.get("model_name")}

            meta = {
                "model": r.get("model_name"),
                "provider": r.get("provider_name"),
                "latency_ms": r.get("latency_ms"),
                "total_tokens": r.get("total_tokens"),
                "search": search_meta,
                "sources": sources,
            }
            await self.store.ai_chat_touch(uk, title=text[:60])
            await self.store.ai_chat_append(uk, "user", text, {})
            await self.store.ai_chat_append(uk, "assistant", out, meta)
            await self.store.ai_chat_trim(uk, keep=max(40, cfg["history_turns"] * 4))
            await self._prune_users(cfg["max_users"])
            return {"ok": True, "content": out, "user_key": uk,
                    "model": r.get("model_name"),
                    "provider": r.get("provider_name"),
                    "latency_ms": r.get("latency_ms"),
                    "total_tokens": r.get("total_tokens"),
                    "sources": sources, "search": search_meta,
                    "safety": overdict.to_dict()}


def _loads(s: Any) -> Any:
    if not s:
        return {}
    try:
        import json
        return json.loads(s)
    except Exception:
        return {}


def new_user_key() -> str:
    return "u_" + uuid.uuid4().hex[:16]
