# -*- coding: utf-8 -*-
"""多平台聚合底座 (Platform SDK & Registry)。

架构边界
--------
* SaaS 内核 (`auth`, `user_auth`, `audit_log`, `store`, `plugin_host`, `llm_router`)
  不直接耦合任何具体平台；
* 抖音 (`douyin`) 与未来扩展平台 (`xiaohongshu`, `bilibili`, `kuaishou`,
  `wechat_channels`, ...) 均通过本包的 ``PlatformAdapter`` + ``PlatformRegistry``
  平等注册，并各自拥有独立的账号池隔离维度、平台事件命名空间、平台参数空间与
  平台专属插件生态。
"""
from __future__ import annotations

from .base import (
    ALL_PLATFORMS,
    DEFAULT_PLATFORM,
    GLOBAL_PLATFORM,
    PLATFORM_ID_RE,
    GenericCookiePlatformAdapter,
    PlatformAdapter,
    PlatformSpec,
    is_valid_platform_id,
    normalize_platform_id,
)
from .registry import PlatformRegistry, get_platform_registry

__all__ = [
    "ALL_PLATFORMS",
    "DEFAULT_PLATFORM",
    "GLOBAL_PLATFORM",
    "PLATFORM_ID_RE",
    "PlatformSpec",
    "PlatformAdapter",
    "GenericCookiePlatformAdapter",
    "PlatformRegistry",
    "get_platform_registry",
    "is_valid_platform_id",
    "normalize_platform_id",
]
