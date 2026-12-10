# -*- coding: utf-8 -*-
"""全局多平台注册表 (`PlatformRegistry`)。

职责
----
1. 管理所有已注册平台适配器 (`douyin` + 内置可扩展平台槽位 + 第三方动态注册平台)；
2. 注册平台时自动向 ``console.events`` 登记其平台事件命名空间；
3. 为 ``AccountStore`` / ``AccountClient`` / ``PluginMarket`` / ``/api/platforms``
   提供统一、线程安全的平台发现与校验接口。
"""
from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

from .base import (
    DEFAULT_PLATFORM,
    GLOBAL_PLATFORM,
    GenericCookiePlatformAdapter,
    PlatformAdapter,
    PlatformSpec,
    is_valid_platform_id,
    normalize_platform_id,
)
from .bilibili import BilibiliPlatformAdapter
from .douyin import DouyinPlatformAdapter
from .xiaohongshu import XiaohongshuPlatformAdapter


def _builtin_extension_adapters() -> List[PlatformAdapter]:
    """内置可扩展多平台槽位（诚实标注 status='planned'，随时可替换为真实协议实现或插件）。"""
    return [
        GenericCookiePlatformAdapter(
            PlatformSpec(
                platform_id="kuaishou",
                name="快手",
                name_en="Kuaishou",
                icon="⚡",
                color="#ff6600",
                status="planned",
                description="快手短视频解析、直播带货监控、评论与私信互动插件槽位",
                description_en="Kuaishou short video, live commerce monitor & engagement plugin slot",
                auth_methods=("cookie", "qr"),
                capabilities=("parse", "live_monitor", "comment_ai", "im_bot"),
                required_cookies=("passToken", "userId"),
                optional_cookies=("did", "kpf", "kpn"),
                api_prefix="/api/platforms/kuaishou",
                plugin_namespace="kuaishou",
                sort_order=40,
            ),
            events_to_register=[
                ("kuaishou.video.captured", "快手作品采集", ["account_id", "photo_id", "caption"], False),
                ("kuaishou.live.sample", "快手直播间采样", ["account_id", "live_stream_id", "online_count"], True),
            ],
        ),
        GenericCookiePlatformAdapter(
            PlatformSpec(
                platform_id="wechat_channels",
                name="视频号",
                name_en="WeChat Channels",
                icon="💬",
                color="#07c160",
                status="planned",
                description="微信视频号直播大盘监测、达人复盘与私域企微联动的插件槽位",
                description_en="WeChat Channels live analytics & private-domain plugin slot",
                auth_methods=("cookie", "qr"),
                capabilities=("live_monitor", "analytics", "comment_ai"),
                required_cookies=("sessionid",),
                optional_cookies=("wxuin",),
                api_prefix="/api/platforms/wechat_channels",
                plugin_namespace="wechat_channels",
                sort_order=50,
            ),
            events_to_register=[
                ("wechat_channels.live.sample", "视频号直播间采样", ["account_id", "room_id", "online_count"], True),
            ],
        ),
    ]


class PlatformRegistry:
    """线程安全的平台适配器注册表。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._adapters: Dict[str, PlatformAdapter] = {}
        self._bootstrapped = False

    def ensure_builtin_registered(self) -> None:
        with self._lock:
            if self._bootstrapped:
                return
            self._bootstrapped = True
            self.register(DouyinPlatformAdapter(), replace=True)
            self.register(XiaohongshuPlatformAdapter(), replace=True)
            self.register(BilibiliPlatformAdapter(), replace=True)
            for adapter in _builtin_extension_adapters():
                self.register(adapter, replace=False)

    def register(self, adapter: PlatformAdapter, *, replace: bool = True) -> PlatformSpec:
        spec = adapter.spec
        pid = normalize_platform_id(spec.platform_id, default="")
        if not is_valid_platform_id(pid) or pid in (GLOBAL_PLATFORM, "all"):
            raise ValueError(f"非法 platform_id: {spec.platform_id!r}")
        with self._lock:
            if not replace and pid in self._adapters:
                return self._adapters[pid].spec
            self._adapters[pid] = adapter
        try:
            adapter.register_events()
        except Exception:
            pass
        return spec

    def unregister(self, platform_id: str) -> bool:
        pid = normalize_platform_id(platform_id, default="")
        if pid == DEFAULT_PLATFORM:
            raise ValueError("内置主平台 douyin 不可注销")
        with self._lock:
            return self._adapters.pop(pid, None) is not None

    def get(self, platform_id: Optional[str]) -> Optional[PlatformAdapter]:
        self.ensure_builtin_registered()
        pid = normalize_platform_id(platform_id, default=DEFAULT_PLATFORM)
        with self._lock:
            return self._adapters.get(pid)

    def require(self, platform_id: str) -> PlatformAdapter:
        adapter = self.get(platform_id)
        if adapter is None:
            raise KeyError(f"未注册的平台: {platform_id}")
        return adapter

    def has(self, platform_id: str) -> bool:
        self.ensure_builtin_registered()
        pid = normalize_platform_id(platform_id, default="")
        with self._lock:
            return pid in self._adapters

    def list_adapters(self, include_planned: bool = True) -> List[PlatformAdapter]:
        self.ensure_builtin_registered()
        with self._lock:
            items = list(self._adapters.values())
        if not include_planned:
            items = [a for a in items if a.spec.status != "planned"]
        items.sort(key=lambda a: (int(a.spec.sort_order), a.spec.platform_id))
        return items

    def list_specs(self, include_planned: bool = True) -> List[Dict[str, Any]]:
        return [a.spec.public() for a in self.list_adapters(include_planned=include_planned)]


_REGISTRY: Optional[PlatformRegistry] = None
_REG_LOCK = threading.Lock()


def get_platform_registry() -> PlatformRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        with _REG_LOCK:
            if _REGISTRY is None:
                _REGISTRY = PlatformRegistry()
                _REGISTRY.ensure_builtin_registered()
    return _REGISTRY
