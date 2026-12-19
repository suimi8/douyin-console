# -*- coding: utf-8 -*-
"""发布日历、反幻觉经营洞察、同龄复盘与本地非破坏性档案笔记 API（`/api/insights/*`）。"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .. import auth as auth_mod
from .. import publish_insights as pi_mod

router = APIRouter(prefix="/api/insights", tags=["publish-insights"])


def _require_actor(request: Request) -> Tuple[str, bool]:
    """Fail-closed 身份提取：未登录或缺少租户 ID 一律返回 HTTP 401。"""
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


class ArchiveNoteUpdateRequest(BaseModel):
    platform: Optional[str] = Field(default=None, max_length=32)
    series: Optional[str] = Field(default=None, max_length=120)
    episode_no: Optional[str] = Field(default=None, max_length=40)
    review_note: Optional[str] = Field(default=None, max_length=4000)
    edited_title: Optional[str] = Field(default=None, max_length=300)
    edited_content: Optional[str] = Field(default=None, max_length=20000)
    expected_revision: Optional[str] = Field(default=None, max_length=128)


@router.get("/calendar")
def get_publish_calendar(
    request: Request,
    platform: str = Query(default="all", max_length=32),
    days_back: int = Query(default=7, ge=0, le=90),
    days_forward: int = Query(default=14, ge=0, le=90),
) -> Dict[str, Any]:
    """返回指定平台与时间窗的分发日历。"""
    owner_id, is_admin = _require_actor(request)
    data = pi_mod.build_publish_calendar(
        owner_id=owner_id,
        is_admin=is_admin,
        platform=platform,
        days_back=days_back,
        days_forward=days_forward,
    )
    return {"ok": True, **data}


@router.get("/summary")
def get_dashboard_summary(
    request: Request,
    platform: str = Query(default="all", max_length=32),
) -> Dict[str, Any]:
    """返回当前视图下的 2-4 条反幻觉经营洞察结论卡片。"""
    owner_id, is_admin = _require_actor(request)
    data = pi_mod.build_dashboard_insights(
        owner_id=owner_id,
        is_admin=is_admin,
        platform=platform,
    )
    return {"ok": True, **data}


@router.get("/episode-review")
def get_episode_review(
    request: Request,
    platform: str = Query(default="all", max_length=32),
    limit: int = Query(default=12, ge=1, le=100),
) -> Dict[str, Any]:
    """返回最近发布作品的 D+0/D+1/D+3/D+7 同龄复盘与本地档案笔记。"""
    owner_id, is_admin = _require_actor(request)
    data = pi_mod.build_episode_review(
        owner_id=owner_id,
        is_admin=is_admin,
        platform=platform,
        limit=limit,
    )
    return {"ok": True, **data}


@router.get("/archive-notes/{item_key}")
def get_archive_note_route(item_key: str, request: Request) -> Dict[str, Any]:
    """读取当前租户对某条作品的本地归档笔记。"""
    owner_id, _ = _require_actor(request)
    try:
        note = pi_mod.get_archive_note(owner_id=owner_id, item_key=item_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "item_key": item_key, "exists": note is not None, "note": note}


@router.put("/archive-notes/{item_key}")
def put_archive_note_route(
    item_key: str,
    body: ArchiveNoteUpdateRequest,
    request: Request,
) -> Dict[str, Any]:
    """保存本地非破坏性归档笔记；传 ``null`` 恢复原文，乐观锁冲突返回 HTTP 409。"""
    owner_id, _ = _require_actor(request)
    provided = getattr(body, "model_fields_set", None)
    if provided is None:
        provided = getattr(body, "__fields_set__", set())
    kwargs: Dict[str, Any] = {"expected_revision": body.expected_revision}
    for field_name in ("platform", "series", "episode_no", "review_note", "edited_title", "edited_content"):
        if field_name in provided:
            kwargs[field_name] = getattr(body, field_name)
    try:
        note = pi_mod.save_archive_note(owner_id=owner_id, item_key=item_key, **kwargs)
    except ValueError as exc:
        if str(exc) == "revision_conflict":
            raise HTTPException(
                status_code=409,
                detail="归档笔记修订版本冲突（revision_conflict），请刷新最新内容后重试",
            )
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "item_key": item_key, "note": note}
