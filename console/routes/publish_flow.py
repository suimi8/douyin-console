# -*- coding: utf-8 -*-
"""全平台统一发布流程前置校验路由（`/api/publish/*`）。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import auth as auth_mod
from .. import media_library as ml_mod
from .. import media_preflight as mp_mod
from .. import publish_flow as pf_mod

router = APIRouter(prefix="/api/publish", tags=["publish-flow"])


def _require_actor(request: Request) -> tuple[str, bool]:
    u = auth_mod.current_user_var.get()
    if not u and request is not None:
        try:
            u = request.scope.get("state", {}).get("user")
        except Exception:
            u = None
    if not isinstance(u, dict):
        raise HTTPException(status_code=401, detail="请先登录账号")
    role = str(u.get("role") or "").strip().lower()
    uid = str(u.get("id") or "").strip()
    is_admin = role == "admin"
    if not uid and is_admin:
        uid = "admin"
    if not uid and not is_admin:
        raise HTTPException(status_code=401, detail="请先登录账号")
    return uid, is_admin


class PublishPreflightRequest(BaseModel):
    platform: str = "douyin"
    publish_type: str = "video"
    account_id: str = ""
    media_refs: List[str] = Field(default_factory=list)
    cover_ref: str = ""
    title: str = ""
    content: str = ""
    tags: List[str] = Field(default_factory=list)
    visibility: str = "仅自己可见"
    schedule_at: str = ""


@router.get("/schema")
def publish_flow_schema(request: Request, platform: str = "") -> Dict[str, Any]:
    """返回全平台统一 4 步发布流程规范与指定平台校验规则。"""
    _require_actor(request)
    if platform.strip():
        return {"ok": True, "rule": pf_mod.get_platform_publish_rule(platform.strip())}
    return {
        "ok": True,
        "steps_order": ["account", "media", "copy", "publish"],
        "platforms": {
            k: pf_mod.get_platform_publish_rule(k)
            for k in pf_mod.PLATFORM_PUBLISH_RULES
        },
    }


class FaststartRequest(BaseModel):
    asset_id: str = Field(..., min_length=1)


@router.post("/faststart")
async def publish_flow_faststart(body: FaststartRequest, request: Request) -> Dict[str, Any]:
    """对当前登录用户自己的 MP4 视频素材执行无损 faststart 优化（moov 前置）。"""
    owner_id, _is_admin = _require_actor(request)
    try:
        meta, fp = ml_mod.resolve_asset_path(owner_id, body.asset_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    if str(meta.get("kind") or "") != "video":
        raise HTTPException(status_code=400, detail="仅支持对视频素材执行 MP4 faststart 优化")

    res = await asyncio.to_thread(mp_mod.fix_mp4_faststart, str(fp))
    return {"asset_id": str(meta.get("id") or body.asset_id), **res}


@router.post("/preflight")
def publish_flow_preflight(body: PublishPreflightRequest, request: Request) -> Dict[str, Any]:
    """执行跨平台统一的 4 步发布前置条件严格门禁校验（第1步→第2步→第3步→第4步）。"""
    owner_id, is_admin = _require_actor(request)
    try:
        return pf_mod.evaluate_publish_preflight(
            owner_id=owner_id,
            is_admin=is_admin,
            platform=body.platform,
            publish_type=body.publish_type,
            account_id=body.account_id,
            media_refs=body.media_refs,
            cover_ref=body.cover_ref,
            title=body.title,
            content=body.content,
            tags=body.tags,
            visibility=body.visibility,
            schedule_at=body.schedule_at,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
