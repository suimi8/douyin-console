# -*- coding: utf-8 -*-
"""抖音平台适配器 (`platform_id = "douyin"`)。

将现有抖音协议栈、凭据体检与 ``DouyinClient`` 构造封装为标准 ``PlatformAdapter``，
使抖音成为多平台聚合 SaaS 架构中的一级平等平台模块，同时保持 100% 向后兼容。
"""
from __future__ import annotations

from typing import Any, Dict

from .base import PlatformAdapter, PlatformSpec

DOUYIN_SPEC = PlatformSpec(
    platform_id="douyin",
    name="抖音",
    name_en="Douyin",
    icon="🎵",
    color="#fe2c55",
    status="active",
    description="抖音短视频/图文解析、视频/图文/日常发布、主页批量采集、直播间监控录制、私信与评论区 AI 互动、线索获客雷达",
    description_en="Douyin video/note parsing, video/image-text/daily publishing, creator batch scraping, live ops & recording, IM/comment AI, and lead radar",
    auth_methods=("qr", "cookie", "protocol", "sms", "pc"),
    capabilities=(
        "parse",
        "publish",
        "batch_scrape",
        "library",
        "my_content",
        "live_monitor",
        "live_record",
        "im_bot",
        "comment_ai",
        "lead_radar",
        "analytics",
    ),
    required_cookies=("sessionid", "UIFID"),
    optional_cookies=(
        "ttwid",
        "msToken",
        "s_v_web_id",
        "odin_tt",
        "passport_csrf_token",
        "uid_tt",
    ),
    api_prefix="/api",
    plugin_namespace="douyin",
    sort_order=10,
)


class DouyinPlatformAdapter(PlatformAdapter):
    """抖音官方一级平台适配器（零破坏委托至现有抖音能力实现）。"""

    spec = DOUYIN_SPEC

    def derive_sign_material(
        self,
        cookies: Dict[str, str],
        uid: Any = None,
    ) -> Dict[str, str]:
        from .. import accounts as acc_mod
        return acc_mod._derive_douyin_sign_material(cookies or {}, uid=uid)

    def material_report(self, account: Any) -> Dict[str, Any]:
        from .. import accounts as acc_mod
        rep = acc_mod._douyin_material_report(account)
        rep.setdefault("platform", "douyin")
        return rep

    def build_client(self, account: Any, **kw: Any) -> Any:
        from .. import accounts as acc_mod
        return acc_mod._build_douyin_client(account, **kw)
