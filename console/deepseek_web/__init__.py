# -*- coding: utf-8 -*-
"""DeepSeek 网页端接入（重构自 `deepseek网页端/reverse_proxy`）。

模块边界
--------
* ``pow``       DeepSeekHashV1 PoW（wasmtime + 官方 sha3 wasm）
* ``sse``       DeepSeek JSON-Patch SSE → 文本/思考/token 统计
* ``client``    chat.deepseek.com 协议客户端（curl_cffi，同步）
* ``login``     密码 / 短信 / 微信登录（httpx，同步）
* ``sessions``  每个用户一条会话的持久化（SQLite，异步）
* ``adapter``   给 LLMRouter 用的异步门面（线程池 + 会话锁 + 错误映射）

所有对外 AI 调用仍然走 ``console.llm_router.LLMRouter``；本包只负责
``kind=deepseek_web`` 这一种 provider 的实际传输。
"""
from __future__ import annotations

__all__ = ["DeepSeekError", "DeepSeekWebAdapter", "get_adapter"]


def __getattr__(name: str):
    """惰性导出：避免 import 包时拉起 curl_cffi/wasmtime。"""
    if name == "DeepSeekError":
        from .client import DeepSeekError
        return DeepSeekError
    if name == "DeepSeekWebAdapter":
        from .adapter import DeepSeekWebAdapter
        return DeepSeekWebAdapter
    if name == "get_adapter":
        from .adapter import get_adapter
        return get_adapter
    raise AttributeError(name)


def get_adapter():
    """延迟导入，避免 import 本包时拉起 wasmtime/curl_cffi。"""
    from .adapter import get_adapter as _get
    return _get()
