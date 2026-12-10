# -*- coding: utf-8 -*-
"""多平台聚合治理路由 (`/api/platforms/*`)。

接口清单
--------
* ``GET  /api/platforms`` — 公开平台目录（匿名仅返回元信息，零租户泄露；
  已登录用户附带本人名下各平台托管账号数与可用插件数）。
* ``GET  /api/platforms/{platform_id}`` — 单平台详情、能力清单与本人绑定统计。
* ``GET  /api/platforms/{platform_id}/plugins`` — 按平台过滤的插件视图（含平台专属 + 全局插件，
  严格遵循管理员/普通用户双层多租户隔离）。
* ``GET  /api/platforms/{platform_id}/settings`` — 管理员读取平台独立配置 (`cfg.platforms.<pid>.*`)。
* ``PATCH /api/platforms/{platform_id}/settings`` — 管理员更新平台独立配置（不触碰核心 177/13 面板约束）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .. import accounts as acc_mod
from .. import plugin_manifest as pm_mod
from ..platforms import (
    ALL_PLATFORMS,
    GLOBAL_PLATFORM,
    get_platform_registry,
    normalize_platform_id,
)

router = APIRouter(prefix="/api/platforms", tags=["platforms"])

_SAFE_SETTING_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


def _actor_from_request(request: Request) -> tuple[str, bool, bool]:
    """返回 ``(owner_id, is_admin, authenticated)``（fail-closed）。"""
    from ..auth import current_user_var
    u = current_user_var.get()
    if not u and request is not None:
        try:
            u = request.scope.get("state", {}).get("user")
        except Exception:
            u = None
    if not isinstance(u, dict):
        return "", False, False
    role = str(u.get("role") or "").strip().lower()
    uid = str(u.get("id") or "").strip()
    is_admin = (role == "admin")
    if is_admin and not uid:
        uid = "admin"
    if not uid and not is_admin:
        return "", False, False
    return uid, is_admin, True


def _visible_plugins_for_platform(
    request: Request,
    platform_id: str,
    *,
    strict: bool = False,
) -> Dict[str, Any]:
    """复用 api.py 的双层多租户插件可见性规则，按平台筛选已安装与市场插件。"""
    from .. import api as api_mod
    owner_id, is_admin, authed = _actor_from_request(request)
    if not authed:
        return {"installed": [], "market": []}

    installed_resp = api_mod.plugins_list(request, platform=platform_id, strict_platform=strict)
    market_resp = api_mod.plugins_market(
        request=request,
        q="",
        limit=200,
        platform=platform_id,
        strict_platform=strict,
    )
    return {
        "installed": installed_resp.get("plugins") or [],
        "market": market_resp.get("entries") or [],
    }


@router.get("")
def list_platforms(
    request: Request,
    include_planned: bool = True,
) -> Dict[str, Any]:
    """返回所有已注册平台列表；已登录时附加当前租户自身的各平台账号数与可见插件数。"""
    reg = get_platform_registry()
    specs = reg.list_specs(include_planned=include_planned)
    owner_id, is_admin, authed = _actor_from_request(request)

    acct_counts: Dict[str, int] = {}
    if authed:
        try:
            for a in acc_mod.store().list(owner_id=owner_id, is_admin=is_admin):
                pid = normalize_platform_id(getattr(a, "platform", "douyin"))
                acct_counts[pid] = acct_counts.get(pid, 0) + 1
        except Exception:
            pass

    # 计算每个平台匹配到的市场/已装插件数（仅登录态展示计数；未登录统一 0，零泄露）
    installed_all: List[Dict[str, Any]] = []
    market_all: List[Dict[str, Any]] = []
    if authed:
        try:
            from .. import api as api_mod
            installed_all = api_mod.plugins_list(request).get("plugins") or []
            market_all = api_mod.plugins_market(request=request, q="", limit=200).get("entries") or []
        except Exception:
            pass

    enriched: List[Dict[str, Any]] = []
    for sp in specs:
        pid = sp["platform_id"]
        item = dict(sp)
        if authed:
            item["account_count"] = acct_counts.get(pid, 0)
            item["installed_plugin_count"] = sum(
                1 for p in installed_all
                if pm_mod.plugin_matches_platform(p, pid, strict=False)
            )
            item["dedicated_plugin_count"] = sum(
                1 for p in market_all
                if pm_mod.plugin_matches_platform(p, pid, strict=True)
            )
            item["market_plugin_count"] = sum(
                1 for p in market_all
                if pm_mod.plugin_matches_platform(p, pid, strict=False)
            )
        else:
            item["account_count"] = 0
            item["installed_plugin_count"] = 0
            item["dedicated_plugin_count"] = 0
            item["market_plugin_count"] = 0
        enriched.append(item)

    global_plugin_count = (
        sum(1 for p in market_all if pm_mod.plugin_matches_platform(p, GLOBAL_PLATFORM, strict=True))
        if authed else 0
    )
    return {
        "ok": True,
        "default_platform": "douyin",
        "global_platform": GLOBAL_PLATFORM,
        "global_plugin_count": global_plugin_count,
        "total_accounts": sum(acct_counts.values()) if authed else 0,
        "platforms": enriched,
    }


@router.get("/{platform_id}")
def get_platform_detail(platform_id: str, request: Request) -> Dict[str, Any]:
    """查询单个平台元数据、能力、当前租户账号数与对应插件列表。"""
    owner_id, is_admin, authed = _actor_from_request(request)
    if not authed:
        raise HTTPException(status_code=401, detail="请先登录账号")
    reg = get_platform_registry()
    pid = normalize_platform_id(platform_id, default="")
    adapter = reg.get(pid) if reg.has(pid) else None
    if adapter is None:
        raise HTTPException(status_code=404, detail=f"未找到平台: {platform_id}")
    accounts = [
        a.public()
        for a in acc_mod.store().list(owner_id=owner_id, is_admin=is_admin, platform=pid)
    ]
    plugins_view = _visible_plugins_for_platform(request, pid, strict=False)
    return {
        "ok": True,
        "platform": adapter.spec.public(),
        "account_count": len(accounts),
        "accounts": accounts,
        "installed_plugins": plugins_view["installed"],
        "market_plugins": plugins_view["market"],
    }


@router.get("/{platform_id}/plugins")
def get_platform_plugins(
    platform_id: str,
    request: Request,
    strict: bool = False,
) -> Dict[str, Any]:
    """按平台过滤返回已安装插件与市场插件（strict=True 时只返回该平台专属插件，不含全局插件）。"""
    _, _, authed = _actor_from_request(request)
    if not authed:
        raise HTTPException(status_code=401, detail="请先登录账号")
    pid = normalize_platform_id(platform_id, default="")
    reg = get_platform_registry()
    if pid not in (ALL_PLATFORMS, GLOBAL_PLATFORM) and not reg.has(pid):
        raise HTTPException(status_code=404, detail=f"未找到平台: {platform_id}")
    view = _visible_plugins_for_platform(request, pid, strict=bool(strict))
    return {
        "ok": True,
        "platform_id": pid,
        "strict": bool(strict),
        "installed": view["installed"],
        "market": view["market"],
    }


class PlatformSettingsPatchIn(BaseModel):
    updates: Dict[str, Any] = {}


@router.get("/{platform_id}/settings")
def get_platform_settings(platform_id: str, request: Request) -> Dict[str, Any]:
    """管理员读取平台独立配置（存储在 cfg.platforms.<platform_id>.*，零影响核心 177/13 面板）。"""
    _, is_admin, authed = _actor_from_request(request)
    if not authed:
        raise HTTPException(status_code=401, detail="请先登录账号")
    if not is_admin:
        raise HTTPException(status_code=403, detail="平台配置管理仅限系统管理员操作")
    pid = normalize_platform_id(platform_id, default="")
    reg = get_platform_registry()
    if not reg.has(pid):
        raise HTTPException(status_code=404, detail=f"未找到平台: {platform_id}")
    from .. import api as api_mod
    sg = api_mod._state.get("settings")
    raw = sg.get(f"platforms.{pid}", {}) if sg is not None else {}
    return {
        "ok": True,
        "platform_id": pid,
        "settings": dict(raw) if isinstance(raw, dict) else {},
    }


@router.patch("/{platform_id}/settings")
async def patch_platform_settings(
    platform_id: str,
    body: PlatformSettingsPatchIn,
    request: Request,
) -> Dict[str, Any]:
    """管理员更新平台独立配置（写入 settings 表 cfg.platforms.<platform_id>.*）。"""
    owner_id, is_admin, authed = _actor_from_request(request)
    if not authed:
        raise HTTPException(status_code=401, detail="请先登录账号")
    if not is_admin:
        raise HTTPException(status_code=403, detail="平台配置管理仅限系统管理员操作")
    pid = normalize_platform_id(platform_id, default="")
    reg = get_platform_registry()
    if not reg.has(pid):
        raise HTTPException(status_code=404, detail=f"未找到平台: {platform_id}")
    updates = body.updates or {}
    if not isinstance(updates, dict) or not updates:
        raise HTTPException(status_code=400, detail="updates 不能为空")
    for k in updates:
        if not isinstance(k, str) or not _SAFE_SETTING_KEY_RE.match(k):
            raise HTTPException(status_code=400, detail=f"非法配置键: {k!r}")
    from .. import api as api_mod
    sg = api_mod._state.get("settings")
    if sg is None:
        raise HTTPException(status_code=409, detail="设置子系统未初始化")
    applied: Dict[str, Any] = {}
    for k, v in updates.items():
        await sg.set(f"platforms.{pid}.{k}", v, by=owner_id or "admin")
        applied[k] = v
    cur = sg.get(f"platforms.{pid}", {})
    return {
        "ok": True,
        "platform_id": pid,
        "applied": applied,
        "settings": dict(cur) if isinstance(cur, dict) else {},
    }
