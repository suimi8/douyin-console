# -*- coding: utf-8 -*-
"""统一 AI 反代聚合出口 (Claude + Mistral + DeepSeek -> 单一免 Key 出口) 单元测试。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from console import ai_proxy_unified as unified
from console.auth import _verify_zero_trust_access
from console.llm_registry import LLMError, LLMRegistry, validate_base_url
from console.llm_router import LLMRouter
from console.store import Store


class _FakeClaudeSidecar:
    def __init__(self, *, running: bool = True, accounts: int = 10, models=None, chat_resp=None, chat_code: int = 200):
        self._running = running
        self._accounts = accounts
        self._models = models or [{"id": "claude-sonnet-4-5"}, {"id": "claude-opus-4-6"}]
        self._chat_resp = chat_resp or {
            "id": "chatcmpl-claude-1",
            "object": "chat.completion",
            "model": "claude-sonnet-4-5",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "hello from claude"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 6, "total_tokens": 11},
        }
        self._chat_code = chat_code
        self.calls = []

    def status(self):
        return {
            "running": self._running,
            "runtime_ready": True,
            "accounts_count": self._accounts,
            "port": 8787,
            "pid": 1234 if self._running else None,
        }

    async def start(self):
        self._running = True
        return self.status()

    async def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if path == "/v1/models":
            return 200, {"content-type": "application/json"}, json.dumps({"object": "list", "data": self._models}).encode("utf-8")
        if path == "/v1/chat/completions":
            return self._chat_code, {"content-type": "application/json"}, json.dumps(self._chat_resp).encode("utf-8")
        return 404, {}, b"{}"

    async def stream_request(self, method, path, **kwargs):
        self.calls.append(("STREAM", path, kwargs))
        yield b'data: {"choices":[{"index":0,"delta":{"content":"stream claude"}}]}\n\n'
        yield b"data: [DONE]\n\n"


class _FakeMistralSidecar:
    def __init__(self, *, running: bool = True, accounts: int = 8, models=None, chat_resp=None, chat_code: int = 200):
        self._running = running
        self._accounts = accounts
        self._models = models or [{"id": "mistral-large-4-0"}, {"id": "zai-glm-5-3"}]
        self._chat_resp = chat_resp or {
            "id": "chatcmpl-mistral-1",
            "object": "chat.completion",
            "model": "mistral-large-4-0",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "hello from mistral"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 7, "total_tokens": 11},
        }
        self._chat_code = chat_code
        self.calls = []

    def status(self):
        return {
            "running": self._running,
            "proxy_running": self._running,
            "gui_running": False,
            "runtime_ready": True,
            "accounts_count": self._accounts,
            "pro_accounts_count": 2,
            "proxy_port": 8799,
            "proxy_pid": 2345 if self._running else None,
        }

    async def start(self, **kwargs):
        self._running = True
        return self.status()

    async def proxy_request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if path == "/v1/models":
            return 200, {"content-type": "application/json"}, json.dumps({"object": "list", "data": self._models}).encode("utf-8")
        if path == "/v1/chat/completions":
            return self._chat_code, {"content-type": "application/json"}, json.dumps(self._chat_resp).encode("utf-8")
        return 404, {}, b"{}"

    async def proxy_stream(self, method, path, **kwargs):
        self.calls.append(("STREAM", path, kwargs))
        yield b'data: {"choices":[{"index":0,"delta":{"content":"stream mistral"}}]}\n\n'
        yield b"data: [DONE]\n\n"


class _FakeDeepSeekWeb:
    async def chat(self, provider, cred_id, token, model_name, messages, **kwargs):
        return {
            "content": f"hello from deepseek:{model_name}",
            "reasoning": "step 1 -> step 2",
            "prompt_tokens": 3,
            "completion_tokens": 5,
        }


def test_resolve_model_provider_rules():
    unified._LIVE_MODEL_OWNER.clear()
    assert unified.resolve_model_provider("auto") == ("auto", "auto")
    assert unified.resolve_model_provider("claude-sonnet-4-5") == ("claude", "claude-sonnet-4-5")
    assert unified.resolve_model_provider("claude/claude-opus-4-6") == ("claude", "claude-opus-4-6")
    assert unified.resolve_model_provider("mistral-large-4-0") == ("mistral", "mistral-large-4-0")
    assert unified.resolve_model_provider("zai-glm-5-3") == ("mistral", "zai-glm-5-3")
    assert unified.resolve_model_provider("deepseek-v4.1-flash") == ("mistral", "deepseek-v4.1-flash")
    assert unified.resolve_model_provider("default") == ("deepseek", "default")
    assert unified.resolve_model_provider("expert") == ("deepseek", "expert")
    assert unified.resolve_model_provider("vision") == ("deepseek", "vision")
    assert unified.resolve_model_provider("deepseek-chat") == ("deepseek", "deepseek-chat")
    assert unified.resolve_model_provider("deepseek-reasoner") == ("deepseek", "deepseek-reasoner")
    assert unified.resolve_model_provider("muse-chat") == ("muse", "muse-chat")
    assert unified.resolve_model_provider("muse/muse-chat") == ("muse", "muse-chat")
    assert unified.resolve_model_provider("custom-model", explicit_provider="mistral") == ("mistral", "custom-model")
    assert unified.resolve_model_provider("custom-model", explicit_provider="muse") == ("muse", "custom-model")


def test_validate_base_url_ai_proxy_hub():
    assert validate_base_url("", False, "ai_proxy_hub") == "internal://ai_proxy_hub"
    assert validate_base_url("internal://ai_proxy_hub", False, "ai_proxy_hub") == "internal://ai_proxy_hub"
    with pytest.raises(LLMError):
        validate_base_url("http://127.0.0.1:9999/v1", False, "ai_proxy_hub")


def test_rbac_unified_routes():
    user_info = {"id": "u_member_1", "username": "member1", "role": "user"}
    admin_info = {"id": "admin", "username": "admin", "role": "admin"}

    # 普通用户可访问聚合出口状态、全模型列表、对话测试与启动
    for method, path in (
        ("GET", "/api/ai_proxies/unified/status"),
        ("GET", "/api/ai_proxies/unified/v1/models"),
        ("POST", "/api/ai_proxies/unified/v1/chat/completions"),
        ("POST", "/api/ai_proxies/unified/start-all"),
    ):
        ok, _, _ = _verify_zero_trust_access(user_info, method, path)
        assert ok is True, f"user should be allowed on {method} {path}"

    # 设为全站默认出口仅限管理员
    ok_u, _, code_u = _verify_zero_trust_access(user_info, "POST", "/api/ai_proxies/unified/admin/activate")
    assert ok_u is False
    assert code_u == "ADMIN_REQUIRED"

    ok_a, _, _ = _verify_zero_trust_access(admin_info, "POST", "/api/ai_proxies/unified/admin/activate")
    assert ok_a is True


def test_unified_models_and_routing_and_failover(monkeypatch, tmp_path):
    asyncio.run(_run_unified_models_and_routing_and_failover(monkeypatch, tmp_path))


async def _run_unified_models_and_routing_and_failover(monkeypatch, tmp_path):
    fake_claude = _FakeClaudeSidecar(running=True, accounts=12)
    fake_mistral = _FakeMistralSidecar(running=False, accounts=6)
    fake_mgr = SimpleNamespace(claude=fake_claude, mistral=fake_mistral)
    monkeypatch.setattr(unified, "get_ai_proxy_manager", lambda: fake_mgr)
    monkeypatch.setattr(unified, "_probe_deepseek_proxy", AsyncMock(return_value=(False, [], "http://127.0.0.1:8761/v1")))

    store = Store(str(tmp_path / "u.db"))
    await store.start()
    try:
        reg = LLMRegistry(store, key_path=str(tmp_path / "k.key"))
        await reg.add_provider("DeepSeek Web", "https://chat.deepseek.com", kind="deepseek_web", provider_id="deepseek_web")
        await reg.add_credential("deepseek_web", "ds-token-1234567890", label="[u:u1] ds-acc")
        ds_web = _FakeDeepSeekWeb()

        # 1. 聚合模型列表涵盖 auto + Claude(实时) + Mistral(离线兜底) + DeepSeek
        mlist = await unified.unified_list_models(uid="u1", is_admin=False, reg=reg, ds_web=ds_web, live_probe=True)
        providers_seen = {m["provider"] for m in mlist["data"]}
        assert providers_seen == {"auto", "claude", "mistral", "deepseek"}
        ids = {m["id"] for m in mlist["data"]}
        assert "auto" in ids
        assert "claude-opus-4-6" in ids
        assert "mistral-large-4-0" in ids
        assert "expert" in ids

        # 2. 按模型自动路由到 3 个不同通道
        r_c = await unified.unified_chat_non_stream(
            {"model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "hi"}]},
            uid="u1", is_admin=False, reg=reg, ds_web=ds_web,
        )
        assert r_c["ok"] is True and r_c["provider"] == "claude"
        assert r_c["data"]["choices"][0]["message"]["content"] == "hello from claude"

        r_m = await unified.unified_chat_non_stream(
            {"model": "mistral-large-4-0", "messages": [{"role": "user", "content": "hi"}]},
            uid="u1", is_admin=False, reg=reg, ds_web=ds_web,
        )
        assert r_m["ok"] is True and r_m["provider"] == "mistral"
        assert r_m["data"]["choices"][0]["message"]["content"] == "hello from mistral"

        r_d = await unified.unified_chat_non_stream(
            {"model": "expert", "messages": [{"role": "user", "content": "hi"}]},
            uid="u1", is_admin=False, reg=reg, ds_web=ds_web,
        )
        assert r_d["ok"] is True and r_d["provider"] == "deepseek"
        assert r_d["data"]["choices"][0]["message"]["content"] == "hello from deepseek:expert"
        assert r_d["data"]["choices"][0]["message"]["reasoning_content"] == "step 1 -> step 2"

        # 3. auto 模式跨号池故障切换：Claude 429 失败 -> 自动降级到 Mistral/DeepSeek
        fake_claude._chat_code = 429
        fake_claude._chat_resp = {"error": {"type": "rate_limit_error", "message": "exceeded_limit"}}
        fake_mistral._running = True
        r_auto = await unified.unified_chat_non_stream(
            {"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
            uid="u1", is_admin=False, reg=reg, ds_web=ds_web,
        )
        assert r_auto["ok"] is True
        assert r_auto["provider"] == "mistral"
        assert r_auto["data"]["choices"][0]["message"]["content"] == "hello from mistral"

        # 4. 流式 SSE 路由与普通用户报错脱敏
        prov, cmodel, gen = await unified.unified_prepare_stream(
            {"model": "mistral-large-4-0", "messages": [{"role": "user", "content": "hi"}], "stream": True},
            uid="u1", is_admin=False, reg=reg, ds_web=ds_web,
        )
        assert prov == "mistral" and cmodel == "mistral-large-4-0"
        chunks = [c async for c in gen]
        assert any(b"stream mistral" in c for c in chunks)

        sanitized = unified._sanitize_sse_error_chunk(
            b'data: {"error":{"status":429,"message":"{\\"type\\":\\"rate_limit_error\\",\\"resetsAt\\":1796500000}"}}\n\n'
        )
        assert b"rate_limit_error" not in sanitized
        assert "限流".encode("utf-8") in sanitized
    finally:
        await store.close()


def test_llm_router_in_process_ai_proxy_hub(monkeypatch, tmp_path):
    asyncio.run(_run_llm_router_in_process_ai_proxy_hub(monkeypatch, tmp_path))


async def _run_llm_router_in_process_ai_proxy_hub(monkeypatch, tmp_path):
    fake_claude = _FakeClaudeSidecar(running=True, accounts=5)
    fake_mistral = _FakeMistralSidecar(running=True, accounts=5)
    fake_mgr = SimpleNamespace(claude=fake_claude, mistral=fake_mistral)
    monkeypatch.setattr(unified, "get_ai_proxy_manager", lambda: fake_mgr)
    monkeypatch.setattr(unified, "_probe_deepseek_proxy", AsyncMock(return_value=(False, [], "http://127.0.0.1:8761/v1")))

    store = Store(str(tmp_path / "r.db"))
    await store.start()
    try:
        reg = LLMRegistry(store, key_path=str(tmp_path / "k2.key"))
        act = await unified.activate_unified_outlet(reg, uid="admin", is_admin=True, ds_web=None, sync_all_models=True)
        assert act["ok"] is True
        assert act["provider_id"] == unified.UNIFIED_PROVIDER_ID
        assert act["base_url"] == "internal://ai_proxy_hub"
        assert act["total_enabled_models"] >= 5

        router = LLMRouter(reg)
        # 1. 测活返回 ok=True
        creds = reg.list_credentials(unified.UNIFIED_PROVIDER_ID)
        assert len(creds) == 1
        pr = await router.probe_credential(unified.UNIFIED_PROVIDER_ID, creds[0]["id"])
        assert pr["ok"] is True and pr["via"] == "ai_proxy_hub"

        # 2. LLMRouter.chat 零 Key / 零 Base URL 直接进程内调度统一聚合出口
        res = await router.chat([{"role": "user", "content": "测试统一聚合出口"}])
        assert res["ok"] is True
        assert res["mode"] == "ai_proxy_hub"
        assert res["content"] == "hello from claude"
        assert res["unified_provider"] == "claude"

        # 3. 即使下游返回 401，内部托管凭据绝不被永久封禁（revoked）
        fake_claude._chat_code = 401
        fake_claude._chat_resp = {"error": {"message": "invalid_session"}}
        fake_mistral._chat_code = 401
        fake_mistral._chat_resp = {"error": {"message": "invalid_session"}}
        with pytest.raises(Exception):
            await router.chat([{"role": "user", "content": "fail test"}])
        cred_after = reg.get_credential(creds[0]["id"])
        assert cred_after is not None and cred_after["state"] == "active"
    finally:
        await store.close()


def test_unified_start_all_skips_zero_account_pools(monkeypatch):
    """零账号号池在 unified_start_all() 中必须被严格跳过，绝不启动空反代。"""
    started = []

    class _MockSidecar:
        def __init__(self, name: str, accts: int, is_mistral: bool = False):
            self.name = name
            self.accts = accts
            self.is_mistral = is_mistral

        def status(self):
            if self.is_mistral:
                return {"proxy_running": False, "accounts_count": self.accts, "proxy_port": 8799, "proxy_pid": 99}
            return {"running": False, "accounts_count": self.accts, "port": 18610, "pid": 88}

        async def start(self, **kw):
            started.append(self.name)
            st = self.status()
            if self.is_mistral:
                st["proxy_running"] = True
            else:
                st["running"] = True
            return st

    # 场景 1：全部 0 账号 -> 一个都不启动
    mgr_empty = SimpleNamespace(
        claude=_MockSidecar("claude", 0),
        mistral=_MockSidecar("mistral", 0, is_mistral=True),
        muse=_MockSidecar("muse", 0),
    )
    monkeypatch.setattr(unified, "get_ai_proxy_manager", lambda: mgr_empty)
    r_empty = asyncio.run(unified.unified_start_all())
    assert r_empty["ok"] is False
    assert r_empty["all_skipped"] is True
    assert r_empty["claude"]["skipped"] is True
    assert r_empty["mistral"]["skipped"] is True
    assert r_empty["muse"]["skipped"] is True
    assert started == []

    # 场景 2：仅 Muse 有 1 个账号 -> 只启动 Muse，Claude/Mistral 严格跳过
    mgr_partial = SimpleNamespace(
        claude=_MockSidecar("claude", 0),
        mistral=_MockSidecar("mistral", 0, is_mistral=True),
        muse=_MockSidecar("muse", 1),
    )
    monkeypatch.setattr(unified, "get_ai_proxy_manager", lambda: mgr_partial)
    r_part = asyncio.run(unified.unified_start_all())
    assert r_part["ok"] is True
    assert r_part["all_skipped"] is False
    assert r_part["claude"]["skipped"] is True
    assert r_part["mistral"]["skipped"] is True
    assert r_part["muse"]["ok"] is True
    assert started == ["muse"]


def test_llm_router_diversifies_ai_proxy_hub_chain(monkeypatch, tmp_path):
    """When max_models=3, router skips duplicate Claude models so Mistral is reachable."""
    asyncio.run(_run_llm_router_diversifies_ai_proxy_hub_chain(monkeypatch, tmp_path))


async def _run_llm_router_diversifies_ai_proxy_hub_chain(monkeypatch, tmp_path):
    fake_claude = _FakeClaudeSidecar(
        running=True,
        accounts=5,
        chat_code=429,
        chat_resp={"error": {"type": "rate_limit_error", "message": "exceeded_limit"}},
    )
    fake_mistral = _FakeMistralSidecar(running=True, accounts=5)
    fake_mgr = SimpleNamespace(claude=fake_claude, mistral=fake_mistral)
    monkeypatch.setattr(unified, "get_ai_proxy_manager", lambda: fake_mgr)
    monkeypatch.setattr(unified, "_probe_deepseek_proxy", AsyncMock(return_value=(False, [], "[http://127.0.0.1:8761/v1](http://127.0.0.1:8761/v1)")))

    store = Store(str(tmp_path / "div.db"))
    await store.start()
    try:
        reg = LLMRegistry(store, key_path=str(tmp_path / "kdiv.key"))
        await reg.add_provider(
            "Unified",
            unified.UNIFIED_BASE_URL,
            kind=unified.UNIFIED_PROVIDER_KIND,
            provider_id=unified.UNIFIED_PROVIDER_ID,
            enabled=True,
        )
        await reg.add_credential(
            unified.UNIFIED_PROVIDER_ID,
            unified.UNIFIED_INTERNAL_SECRET,
            label=unified.UNIFIED_INTERNAL_CRED_LABEL,
        )
        # Populate chain matching production priority order: auto -> multiple claude -> mistral
        await reg.add_model(unified.UNIFIED_PROVIDER_ID, "auto", enabled=True, priority=10)
        await reg.add_model(unified.UNIFIED_PROVIDER_ID, "claude-sonnet-5-5", enabled=True, priority=15)
        await reg.add_model(unified.UNIFIED_PROVIDER_ID, "claude-haiku-5-5", enabled=True, priority=17)
        await reg.add_model(unified.UNIFIED_PROVIDER_ID, "mistral-large-4-0", enabled=True, priority=25)

        router = LLMRouter(reg, max_models=3)
        # Force auto to fail with 429 so router must traverse fallback nodes
        orig_auto = unified.resolve_auto_candidates
        monkeypatch.setattr(unified, "resolve_auto_candidates", AsyncMock(return_value=[("claude", "claude-sonnet-5-5")]))
        res = await router.chat([{"role": "user", "content": "copy test"}])
        monkeypatch.setattr(unified, "resolve_auto_candidates", orig_auto)

        assert res["ok"] is True
        assert res["unified_provider"] == "mistral"
        assert res["unified_model"] == "mistral-large-4-0"
    finally:
        await store.close()


