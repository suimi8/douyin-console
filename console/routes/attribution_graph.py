# -*- coding: utf-8 -*-
"""5 表商业血缘与 ROI 归因图谱 API（`/api/attribution/*`）。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Body, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .. import attribution_graph as ag_mod
from .. import auth as auth_mod
from .. import metrics_sampler as sampler_mod

router = APIRouter(prefix="/api/attribution", tags=["attribution-graph"])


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


class EpisodeCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    series: str = Field(default="", max_length=120)
    episode_no: str = Field(default="", max_length=40)
    brief_snapshot: Dict[str, Any] = Field(default_factory=dict)
    asset_ids: List[str] = Field(default_factory=list)
    utm_campaign: str = Field(default="", max_length=160)
    scheduled_at: str = Field(default="", max_length=64)
    episode_id: Optional[str] = Field(default=None, max_length=80)


class PublicationUpsertRequest(BaseModel):
    episode_id: str = Field(..., min_length=1, max_length=80)
    platform: str = Field(..., min_length=1, max_length=32)
    account_id: str = Field(..., min_length=1, max_length=120)
    publish_type: str = Field(default="", max_length=40)
    state: str = Field(default="published", max_length=32)
    external_id: str = Field(default="", max_length=128)
    share_link: str = Field(default="", max_length=512)
    published_at: Optional[float] = None
    legacy_ref: str = Field(default="", max_length=200)
    publication_id: Optional[str] = Field(default=None, max_length=80)


class MetricSampleRequest(BaseModel):
    publication_id: str = Field(..., min_length=1, max_length=80)
    granularity: str = Field(..., min_length=1, max_length=16)
    bucket_ts: float = Field(..., gt=0)
    platform: Optional[str] = Field(default=None, max_length=32)
    views: int = Field(default=0, ge=0)
    likes: int = Field(default=0, ge=0)
    comments: int = Field(default=0, ge=0)
    collects: int = Field(default=0, ge=0)
    shares: int = Field(default=0, ge=0)
    extra: Dict[str, Any] = Field(default_factory=dict)


class AttributionEventRequest(BaseModel):
    platform: str = Field(..., min_length=1, max_length=32)
    stage: str = Field(..., min_length=1, max_length=32)
    episode_id: str = Field(default="", max_length=80)
    publication_id: str = Field(default="", max_length=80)
    source_table: str = Field(default="", max_length=64)
    source_id: str = Field(default="", max_length=128)
    peer_uid: str = Field(default="", max_length=128)
    phone: Optional[str] = Field(default=None, max_length=64)
    phone_hash: Optional[str] = Field(default=None, max_length=128)
    amount_cents: int = Field(default=0, ge=0)
    occurred_at: Optional[float] = None
    meta: Dict[str, Any] = Field(default_factory=dict)
    event_id: Optional[str] = Field(default=None, max_length=80)


@router.get("/episodes")
def list_episodes_route(
    request: Request,
    platform: str = Query(default="all", max_length=32),
    limit: int = Query(default=30, ge=1, le=200),
) -> Dict[str, Any]:
    """按租户与平台列出内容期数。"""
    owner_id, is_admin = _require_actor(request)
    items = ag_mod.list_episodes(owner_id, is_admin, platform=platform, limit=limit)
    return {
        "ok": True,
        "platform": ag_mod.normalize_platform(platform, allow_all=True),
        "count": len(items),
        "items": items,
    }


@router.post("/episodes")
def create_episode_route(body: EpisodeCreateRequest, request: Request) -> Dict[str, Any]:
    """创建内容期数主记录。"""
    owner_id, _ = _require_actor(request)
    try:
        item = ag_mod.create_episode(
            owner_id=owner_id,
            title=body.title,
            series=body.series,
            episode_no=body.episode_no,
            brief_snapshot=body.brief_snapshot,
            asset_ids=body.asset_ids,
            utm_campaign=body.utm_campaign,
            scheduled_at=body.scheduled_at,
            episode_id=body.episode_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "episode": item}


@router.post("/publications")
def upsert_publication_route(body: PublicationUpsertRequest, request: Request) -> Dict[str, Any]:
    """幂等写入或更新单平台发布记录。"""
    owner_id, _ = _require_actor(request)
    try:
        pub = ag_mod.upsert_publication(
            owner_id=owner_id,
            episode_id=body.episode_id,
            platform=body.platform,
            account_id=body.account_id,
            publish_type=body.publish_type,
            state=body.state,
            external_id=body.external_id,
            share_link=body.share_link,
            published_at=body.published_at,
            legacy_ref=body.legacy_ref,
            publication_id=body.publication_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "publication": pub}


@router.post("/samples")
def record_metric_sample_route(body: MetricSampleRequest, request: Request) -> Dict[str, Any]:
    """原子写入指标采样快照（事务内 active=0/1 切换）。"""
    owner_id, _ = _require_actor(request)
    try:
        sample = ag_mod.record_metric_sample_atomic(
            owner_id=owner_id,
            publication_id=body.publication_id,
            granularity=body.granularity,
            bucket_ts=body.bucket_ts,
            platform=body.platform,
            views=body.views,
            likes=body.likes,
            comments=body.comments,
            collects=body.collects,
            shares=body.shares,
            extra=body.extra,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "sample": sample}


@router.post("/events")
def record_attribution_event_route(body: AttributionEventRequest, request: Request) -> Dict[str, Any]:
    """写入商业漏斗归因事件（自动对手机号做 SHA-256 脱敏）。"""
    owner_id, _ = _require_actor(request)
    try:
        event = ag_mod.record_attribution_event(
            owner_id=owner_id,
            platform=body.platform,
            stage=body.stage,
            episode_id=body.episode_id,
            publication_id=body.publication_id,
            source_table=body.source_table,
            source_id=body.source_id,
            peer_uid=body.peer_uid,
            phone=body.phone,
            phone_hash=body.phone_hash,
            amount_cents=body.amount_cents,
            occurred_at=body.occurred_at,
            meta=body.meta,
            event_id=body.event_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "event": event}


@router.get("/funnel")
def get_attribution_funnel_route(
    request: Request,
    platform: str = Query(default="all", max_length=32),
    episode_id: str = Query(default="", max_length=80),
) -> Dict[str, Any]:
    """查询全链路商业漏斗、净营收、反幻觉基线状态与同平台同龄对比。"""
    owner_id, is_admin = _require_actor(request)
    data = ag_mod.build_attribution_funnel(
        owner_id=owner_id,
        is_admin=is_admin,
        platform=platform,
        episode_id=episode_id,
    )
    return {"ok": True, **data}


@router.post("/sync-legacy")
def sync_legacy_data_route(request: Request) -> Dict[str, Any]:
    """非破坏性幂等桥接旧发布历史与线索数据到 5 表归因图谱。"""
    owner_id, is_admin = _require_actor(request)
    summary = ag_mod.sync_legacy_data(owner_id=owner_id, is_admin=is_admin)
    return {"ok": True, **summary}


class SampleRunRequest(BaseModel):
    platform: Optional[str] = Field(default=None, max_length=32)
    limit: int = Field(default=15, ge=1, le=200)


@router.post("/sample/run")
def run_metrics_sample_route(
    request: Request,
    platform: Optional[str] = Query(default=None, max_length=32),
    limit: int = Query(default=15, ge=1, le=200),
    body: Optional[SampleRunRequest] = Body(default=None),
) -> Dict[str, Any]:
    """手动立即为当前租户执行一轮作品与粉丝指标采样（严格按 owner_id 与 platform 隔离）。"""
    owner_id, _ = _require_actor(request)
    raw_platform = (body.platform if body and body.platform else platform) or "all"
    run_limit = body.limit if body is not None else limit
    try:
        summary = sampler_mod.run_metrics_sampling_tick(
            owner_id=owner_id,
            platform=raw_platform,
            limit=run_limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, **summary}


@router.get("/sample/status")
def get_metrics_sample_status_route(
    request: Request,
    platform: str = Query(default="all", max_length=32),
) -> Dict[str, Any]:
    """查询当前租户的采样节奏规则、待采队列统计与最近一次采样摘要。"""
    owner_id, _ = _require_actor(request)
    try:
        status = sampler_mod.get_sampler_status(owner_id=owner_id, platform=platform)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, **status}
