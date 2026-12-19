# -*- coding: utf-8 -*-
"""Runtime host proxies so monkeypatching ``console.lead_radar.*`` propagates."""
from __future__ import annotations

import asyncio as _stdlib_asyncio
import random as _stdlib_random
import sys
import time as _stdlib_time
from typing import Any, Optional

from .. import ai_safety as _ai_safety

_asyncio_to_thread = _stdlib_asyncio.to_thread
_asyncio_wait_for = _stdlib_asyncio.wait_for
_AsyncioTimeoutError = _stdlib_asyncio.TimeoutError


def host_module() -> Any:
    """Return the loaded ``console.lead_radar`` host module if present."""
    return sys.modules.get("console.lead_radar")


class _HostAttrProxy:
    """Delegate attribute access to ``console.lead_radar.<attr>`` at call time."""

    __slots__ = ("_attr", "_fallback")

    def __init__(self, attr: str, fallback: Any) -> None:
        self._attr = attr
        self._fallback = fallback

    def __getattr__(self, name: str) -> Any:
        host = host_module()
        target = getattr(host, self._attr, self._fallback) if host is not None else self._fallback
        return getattr(target, name)


asyncio: Any = _HostAttrProxy("asyncio", _stdlib_asyncio)
time: Any = _HostAttrProxy("time", _stdlib_time)
random: Any = _HostAttrProxy("random", _stdlib_random)
safety: Any = _HostAttrProxy("safety", _ai_safety)


async def _to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
    host = host_module()
    mod = getattr(host, "asyncio", _stdlib_asyncio) if host is not None else _stdlib_asyncio
    fn = getattr(mod, "to_thread", None) or _asyncio_to_thread
    return await fn(func, *args, **kwargs)


async def _wait_for(coro: Any, timeout: Optional[float]) -> Any:
    host = host_module()
    mod = getattr(host, "asyncio", _stdlib_asyncio) if host is not None else _stdlib_asyncio
    fn = getattr(mod, "wait_for", None) or _asyncio_wait_for
    return await fn(coro, timeout=timeout)
