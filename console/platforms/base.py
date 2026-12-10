# -*- coding: utf-8 -*-
"""Platform SDK 抽象基类与规格定义。

任意社媒/内容平台只需实现 ``PlatformAdapter``（或继承
``GenericCookiePlatformAdapter``）即可接入多平台聚合 SaaS 底座：
  * 账号模型自动按 ``account.platform`` 隔离；
  * 签名材料派生与健康体检按平台分发，非抖音账号绝不触发抖音专属网络请求；
  * 事件总线自动注册该平台的事件命名空间；
  * 插件市场与工作台自动按 ``manifest.platform`` / ``manifest.platforms`` 过滤展示。
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

DEFAULT_PLATFORM = "douyin"
GLOBAL_PLATFORM = "global"
ALL_PLATFORMS = "all"

PLATFORM_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
VALID_PLATFORM_STATUSES = ("active", "beta", "planned")


def is_valid_platform_id(pid: Any) -> bool:
    if not isinstance(pid, str):
        return False
    return bool(PLATFORM_ID_RE.match(pid.strip().lower()))


def normalize_platform_id(pid: Any, default: str = DEFAULT_PLATFORM) -> str:
    """规范化平台 ID；为空时回落至 ``default`` (默认 ``douyin`` 以兼容老数据)。"""
    raw = str(pid or "").strip().lower()
    if not raw:
        return default
    return raw


@dataclass(frozen=True)
class PlatformSpec:
    """平台声明式元数据，供后端注册表、插件筛选与前端平台切换器共用。"""

    platform_id: str
    name: str
    name_en: str
    icon: str = "🌐"
    color: str = "#6366f1"
    status: str = "active"                 # active | beta | planned
    description: str = ""
    description_en: str = ""
    auth_methods: Tuple[str, ...] = ("cookie",)
    capabilities: Tuple[str, ...] = ()
    required_cookies: Tuple[str, ...] = ()
    optional_cookies: Tuple[str, ...] = ()
    api_prefix: str = ""
    plugin_namespace: str = ""
    sort_order: int = 100

    def public(self) -> Dict[str, Any]:
        return {
            "platform_id": self.platform_id,
            "name": self.name,
            "name_en": self.name_en,
            "icon": self.icon,
            "color": self.color,
            "status": self.status,
            "description": self.description,
            "description_en": self.description_en or self.description,
            "auth_methods": list(self.auth_methods),
            "capabilities": list(self.capabilities),
            "required_cookies": list(self.required_cookies),
            "optional_cookies": list(self.optional_cookies),
            "api_prefix": self.api_prefix or f"/api/platforms/{self.platform_id}",
            "plugin_namespace": self.plugin_namespace or self.platform_id,
            "sort_order": int(self.sort_order),
        }


class PlatformAdapter(ABC):
    """单平台适配器抽象契约。"""

    spec: PlatformSpec

    def register_events(self) -> None:
        """可选钩子：向 ``console.events`` 注册本平台命名空间事件。"""
        return None

    def validate_cookies(self, cookies: Dict[str, str]) -> Dict[str, Any]:
        """校验 Cookie 关键字段是否齐全（纯本地无网络调用）。"""
        ck = cookies or {}
        missing = [k for k in self.spec.required_cookies if not ck.get(k)]
        present_opt = [k for k in self.spec.optional_cookies if ck.get(k)]
        return {
            "ok": not missing,
            "platform": self.spec.platform_id,
            "missing_cookies": missing,
            "present_optional": present_opt,
        }

    def derive_sign_material(
        self,
        cookies: Dict[str, str],
        uid: Any = None,
    ) -> Dict[str, str]:
        """由 Cookie 派生平台签名材料（默认不发外网请求，子类可覆盖）。"""
        sm: Dict[str, str] = {}
        if uid is not None and str(uid).strip():
            sm["uid"] = str(uid).strip()
        return sm

    @abstractmethod
    def material_report(self, account: Any) -> Dict[str, Any]:
        """返回该账号凭据/材料完整度体检报告（绝不泄露 Cookie 原文）。"""

    @abstractmethod
    def build_client(self, account: Any, **kw: Any) -> Any:
        """基于账号构造本平台的业务客户端实例。"""


class GenericCookiePlatformAdapter(PlatformAdapter):
    """通用 Cookie 型平台适配器基类。

    适用于小红书 / B站 / 快手 / 视频号等尚未编写独立协议栈或通过插件扩展的平台：
      * 完整支持账号加密存储、Cookie 必填键校验、材料体检报告与平台事件注册；
      * 绝不调用抖音 ``registerWebId`` 或实例化 ``DouyinClient``。
    """

    def __init__(
        self,
        spec: PlatformSpec,
        events_to_register: Optional[Iterable[Tuple[str, str, List[str], bool]]] = None,
    ) -> None:
        self.spec = spec
        self._events = list(events_to_register or [])

    def register_events(self) -> None:
        if not self._events:
            return
        from .. import events as ev_mod
        for ev_name, desc, payload, high_rate in self._events:
            ev_mod.register_event(
                ev_name,
                desc,
                payload,
                platform=self.spec.platform_id,
                high_rate=high_rate,
            )

    def material_report(self, account: Any) -> Dict[str, Any]:
        ck = getattr(account, "cookies", None) or {}
        missing_c = [k for k in self.spec.required_cookies if not ck.get(k)]
        cookie_flags = {
            k: bool(ck.get(k))
            for k in list(self.spec.required_cookies) + list(self.spec.optional_cookies)
        }
        return {
            "platform": self.spec.platform_id,
            "cookie_count": len(ck),
            "cookies": cookie_flags,
            "sign": {},
            "missing_cookies": missing_c,
            "missing_sign": [],
            "ready": (not missing_c) and self.spec.status in ("active", "beta"),
            "platform_status": self.spec.status,
            "note": (
                ""
                if self.spec.status != "planned"
                else f"平台「{self.spec.name}」处于扩展就绪态，可先托管账号凭据并安装对应平台插件"
            ),
        }

    def build_client(self, account: Any, **kw: Any) -> Any:
        if self.spec.status == "planned":
            raise RuntimeError(
                f"平台「{self.spec.name}」({self.spec.platform_id}) 尚未启用内置协议客户端，"
                f"请先接入该平台适配器或安装对应平台插件"
            )
        # beta/active 通用占位客户端：提供只读 cookie/proxy/account 视图供插件使用
        return _GenericPlatformClient(self.spec, account, **kw)


class _GenericPlatformClient:
    """通用 Cookie 平台轻量客户端包装，供自定义/插件驱动平台直接复用。"""

    def __init__(self, spec: PlatformSpec, account: Any, **kw: Any) -> None:
        self.platform = spec.platform_id
        self.spec = spec
        self._account = account
        self.cookies = dict(getattr(account, "cookies", None) or {})
        self.sign_material = dict(getattr(account, "sign_material", None) or {})
        self.proxy_url = (
            account.get_proxy_url()
            if hasattr(account, "get_proxy_url")
            else getattr(account, "proxy_url", None)
        )
        self.options = dict(kw)
