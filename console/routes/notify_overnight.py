# -*- coding: utf-8 -*-
"""统一通知中心、多渠道 Webhook 与隔夜批量发布排期路由。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .. import auth as auth_mod
from .. import notify_hub
from .. import publish_overnight as ov_mod

router = APIRouter(tags=["notify_overnight"])


def _require_actor(request: Request) -> Tuple[str, bool]:
    """Fail-closed 租户身份提取：未登录或无租户 ID 一律返回 401。"""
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


class MarkReadIn(BaseModel):
    notification_id: Optional[str] = Field(default=None, max_length=128)


class UpsertChannelIn(BaseModel):
    id: Optional[str] = Field(default=None, max_length=128)
    channel_type: str = Field(..., max_length=32)
    name: str = Field(..., max_length=128)
    webhook_url: str = Field(..., max_length=1024)
    enabled: bool = True
    events: List[str] = Field(default_factory=list)
    min_level: str = Field(default="info", max_length=16)


class UpsertOvernightRuleIn(BaseModel):
    account_id: str = Field(..., min_length=1, max_length=128)
    daily_quota: int = Field(default=5, ge=1, le=200)
    window_start_hhmm: str = Field(default="09:00", max_length=8)
    window_end_hhmm: str = Field(default="22:00", max_length=8)
    min_interval_min: int = Field(default=30, ge=1, le=1440)
    rollover_enabled: bool = True


class EnqueueOvernightIn(BaseModel):
    account_id: str = Field(..., min_length=1, max_length=128)
    platform: str = Field(default="douyin", max_length=32)
    title: str = Field(default="", max_length=300)
    content: str = Field(default="", max_length=5000)
    media_path: str = Field(default="", max_length=1000)
    goods_id: str = Field(default="", max_length=128)
    scheduled_at: str = Field(default="", max_length=64)


@router.get("/api/notifications/categories")
def list_notification_categories_route(request: Request) -> Dict[str, Any]:
    _require_actor(request)
    return {"ok": True, "categories": notify_hub.list_categories()}


@router.get("/api/notifications")
def list_notifications_route(
    request: Request,
    unread_only: bool = Query(default=False),
    category: str = Query(default=""),
    level: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    items = notify_hub.list_notifications(
        owner_id,
        unread_only=unread_only,
        category=category,
        level=level,
        limit=limit,
    )
    return {
        "ok": True,
        "items": items,
        "unread_count": notify_hub.unread_count(owner_id),
    }


@router.post("/api/notifications/read")
def mark_notifications_read_route(body: MarkReadIn, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    updated = notify_hub.mark_read(owner_id, notification_id=body.notification_id)
    return {
        "ok": True,
        "updated": updated,
        "unread_count": notify_hub.unread_count(owner_id),
    }


@router.get("/api/notifications/channels")
def list_notify_channels_route(request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    return {"ok": True, "items": notify_hub.list_channels(owner_id)}


@router.post("/api/notifications/channels")
def upsert_notify_channel_route(body: UpsertChannelIn, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    try:
        ch = notify_hub.upsert_channel(
            owner_id,
            channel_type=body.channel_type,
            name=body.name,
            webhook_url=body.webhook_url,
            enabled=body.enabled,
            events=body.events,
            channel_id=body.id,
            min_level=body.min_level,
        )
        return {"ok": True, "channel": ch}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/notifications/channels")
def delete_notify_channel_query_route(
    request: Request,
    channel_id: str = Query(..., min_length=1),
) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    return {"ok": True, "deleted": notify_hub.delete_channel(owner_id, channel_id)}


@router.delete("/api/notifications/channels/{channel_id}")
def delete_notify_channel_route(channel_id: str, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    return {"ok": True, "deleted": notify_hub.delete_channel(owner_id, channel_id)}


@router.post("/api/notifications/channels/{channel_id}/test")
def test_notify_channel_route(channel_id: str, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    try:
        return notify_hub.test_channel(owner_id, channel_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/api/publish/overnight/rules")
def list_overnight_rules_route(request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    return {"ok": True, "items": ov_mod.list_account_rules(owner_id)}


@router.post("/api/publish/overnight/rules")
def upsert_overnight_rule_route(body: UpsertOvernightRuleIn, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    try:
        rule = ov_mod.upsert_account_rule(
            owner_id,
            body.account_id,
            daily_quota=body.daily_quota,
            window_start_hhmm=body.window_start_hhmm,
            window_end_hhmm=body.window_end_hhmm,
            min_interval_min=body.min_interval_min,
            rollover_enabled=body.rollover_enabled,
        )
        return {"ok": True, "rule": rule}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/publish/overnight/queue")
def list_overnight_queue_route(
    request: Request,
    account_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    items = ov_mod.list_overnight_queue(owner_id, account_id=account_id, status=status, limit=limit)
    return {"ok": True, "items": items}


@router.post("/api/publish/overnight/queue")
def enqueue_overnight_route(body: EnqueueOvernightIn, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    try:
        item = ov_mod.enqueue_overnight_item(
            owner_id,
            body.account_id,
            platform=body.platform,
            title=body.title,
            content=body.content,
            media_path=body.media_path,
            goods_id=body.goods_id,
            scheduled_at=body.scheduled_at,
        )
        return {"ok": True, "item": item}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/publish/overnight/queue")
def delete_overnight_query_route(
    request: Request,
    item_id: str = Query(..., min_length=1),
) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    return {"ok": True, "deleted": ov_mod.delete_overnight_item(owner_id, item_id)}


@router.delete("/api/publish/overnight/queue/{item_id}")
def delete_overnight_item_route(item_id: str, request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    return {"ok": True, "deleted": ov_mod.delete_overnight_item(owner_id, item_id)}


@router.post("/api/publish/overnight/rollover")
def rollover_overnight_route(request: Request) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    res = ov_mod.rollover_expired_items(owner_id)
    return {"ok": True, **res}


@router.get("/api/publish/batch_report")
def batch_report_route(
    request: Request,
    days: int = Query(default=7, ge=1, le=90),
) -> Dict[str, Any]:
    owner_id, _ = _require_actor(request)
    return {"ok": True, "report": ov_mod.build_batch_report(owner_id, days=days)}
