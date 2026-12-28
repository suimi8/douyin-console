# -*- coding: utf-8 -*-
"""多租户异步发布作业与人工接管会话路由（`/api/publish/*`）。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Body, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .. import auth as auth_mod
from .. import publish_executor as exec_mod
from .. import publish_handoff as hoff_mod
from .. import publish_jobs as pj_mod

router = APIRouter(prefix="/api/publish", tags=["publish-jobs"])


def _notify(owner_id: str, level: str, category: str, title: str, message: str, payload: Optional[Dict[str, Any]] = None, dedup_key: str = "") -> None:
    try:
        from console import notify_hub
        fn = getattr(notify_hub, "safe_emit", None)
        if fn:
            fn(owner_id or "", level, category, title, message, payload=payload, dedup_key=dedup_key)
        else:
            notify_hub.emit_notification(owner_id or "", level, category, title, message, payload=payload, dispatch_webhooks=False)
    except Exception:
        pass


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


class CreatePublishJobsRequest(BaseModel):
    title: str = Field(default="", max_length=300)
    schedule_at: str = Field(default="", max_length=64)
    dag: Optional[Dict[str, Any]] = None
    force: bool = False
    jobs: Optional[List[Dict[str, Any]]] = None
    platform: str = Field(default="", max_length=32)
    account_id: str = Field(default="", max_length=128)
    scheduled_at: str = Field(default="", max_length=64)
    state: str = Field(default="planned", max_length=32)
    payload: Optional[Dict[str, Any]] = None
    idempotency_key: str = Field(default="", max_length=128)


class ConfirmPublishJobRequest(BaseModel):
    target_state: str = Field(default="verifying", max_length=32)
    remote_id: str = Field(default="", max_length=128)
    remote_url: str = Field(default="", max_length=1000)
    remote_scheduled_at: str = Field(default="", max_length=64)
    note: str = Field(default="", max_length=1000)


class CancelPublishJobRequest(BaseModel):
    reason: str = Field(default="", max_length=500)


class DispatchPublishJobRequest(BaseModel):
    conservative_mode: Optional[bool] = None
    lease_ttl_s: float = Field(default=exec_mod.DEFAULT_LEASE_TTL_S, ge=1.0, le=3600.0)
    worker_id: str = Field(default="", max_length=128)


@router.post("/jobs", status_code=202)
def create_publish_jobs_route(
    body: CreatePublishJobsRequest,
    request: Request,
) -> Dict[str, Any]:
    """创建单条或多平台发布批次作业，秒返 202 Accepted（含幂等去重标识）。"""
    owner_id, _ = _require_actor(request)
    if body.jobs is not None:
        jobs_spec = list(body.jobs)
    else:
        single: Dict[str, Any] = {
            "platform": body.platform,
            "account_id": body.account_id,
            "scheduled_at": body.scheduled_at or body.schedule_at,
            "state": body.state or "planned",
            "payload": dict(body.payload or {}),
        }
        if body.idempotency_key:
            single["idempotency_key"] = body.idempotency_key
        jobs_spec = [single]
    try:
        batch = pj_mod.create_publish_batch(
            owner_id=owner_id,
            title=body.title,
            jobs_spec=jobs_spec,
            schedule_at=body.schedule_at,
            dag=body.dag,
            force=body.force,
        )
    except ValueError as exc:
        _notify(owner_id, "error", "publish", "批量发布作业创建失败", str(exc)[:200], payload={"title": body.title, "count": len(jobs_spec)})
        raise HTTPException(status_code=400, detail=str(exc))
    jobs_out = batch.get("jobs") or []
    if len(jobs_out) > 1:
        _notify(
            owner_id,
            "info",
            "publish",
            f"批量发布批次已创建（{len(jobs_out)} 条作业）",
            f"批次 {batch.get('batch_id', '')} 已入队，涉及 {len({j.get('platform', '') for j in jobs_out})} 个平台",
            payload={"batch_id": batch.get("batch_id", ""), "count": len(jobs_out)},
            dedup_key=f"publish:batch:create:{batch.get('batch_id', '')}",
        )
    return batch


@router.get("/jobs")
def list_publish_jobs_route(
    request: Request,
    platform: str = Query(default="all", max_length=32),
    state: str = Query(default="", max_length=32),
    limit: int = Query(default=50, ge=1, le=200),
) -> Dict[str, Any]:
    """查询当前租户（或管理员视角）的发布作业列表，严格执行平台隔离。"""
    owner_id, is_admin = _require_actor(request)
    norm_plat = pj_mod.normalize_platform(platform)
    try:
        items = pj_mod.list_publish_jobs(
            owner_id=owner_id,
            is_admin=is_admin,
            platform=norm_plat,
            state=state,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "platform": norm_plat, "count": len(items), "jobs": items}


@router.post("/jobs/reconcile")
def reconcile_publish_jobs_route(request: Request) -> Dict[str, Any]:
    """手动触发孤儿作业安全对账（非管理员仅对账自己租户的作业）。"""
    owner_id, is_admin = _require_actor(request)
    return pj_mod.reconcile_orphaned_jobs(
        owner_id=None if is_admin else owner_id,
        is_admin=is_admin,
    )


@router.get("/jobs/{job_id}")
def get_publish_job_detail_route(
    job_id: str,
    request: Request,
    platform: str = Query(default="all", max_length=32),
) -> Dict[str, Any]:
    """查询单条发布作业详情及完整审计时间线（严格租户+平台隔离）。"""
    owner_id, is_admin = _require_actor(request)
    detail = pj_mod.get_publish_job_detail(
        job_id=job_id,
        owner_id=owner_id,
        is_admin=is_admin,
        platform=platform,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="发布作业不存在或无权访问")
    return {"ok": True, "job": detail, "events": detail.get("events", [])}


@router.post("/jobs/{job_id}/confirm")
async def confirm_publish_job_route(
    job_id: str,
    request: Request,
    body: Optional[ConfirmPublishJobRequest] = Body(default=None),
) -> Dict[str, Any]:
    """人工确认 awaiting_user 作业继续流转至 verifying / published / scheduled。"""
    owner_id, is_admin = _require_actor(request)
    req = body or ConfirmPublishJobRequest()
    target = str(req.target_state or "verifying").strip()
    if target not in ("verifying", "published", "scheduled"):
        raise HTTPException(status_code=400, detail="confirm 仅支持流转至 verifying / published / scheduled")
    try:
        job = pj_mod.transition_job_state(
            job_id=job_id,
            owner_id=owner_id,
            to_state=target,
            expected_from="awaiting_user",
            stage="user_confirmed",
            detail={"note": req.note, "target_state": target},
            updates={"lease_owner": None, "lease_until": None},
            is_admin=is_admin,
        )
    except (pj_mod.JobNotFoundError, pj_mod.JobPermissionError):
        raise HTTPException(status_code=404, detail="发布作业不存在或无权操作")
    except pj_mod.JobStateConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    drift_seconds = int(job.get("drift_seconds") or 0)
    drift_alert = False
    if req.remote_id or req.remote_url or req.remote_scheduled_at:
        ver = pj_mod.record_remote_verification(
            job_id=job_id,
            owner_id=owner_id,
            remote_id=req.remote_id,
            remote_url=req.remote_url,
            remote_scheduled_at=req.remote_scheduled_at,
            is_admin=is_admin,
        )
        job = ver["job"]
        drift_seconds = int(ver["drift_seconds"])
        drift_alert = bool(ver["drift_alert"])
    if job.get("handoff_id"):
        try:
            await hoff_mod.aclose_handoff(str(job["handoff_id"]), owner_id=owner_id, is_admin=is_admin, outcome="done")
        except Exception:
            pass
    if target in ("published", "scheduled"):
        _notify(
            str(job.get("owner_id") or owner_id),
            "success",
            "publish",
            f"发布作业已人工确认完成（{job.get('platform', '')}）",
            f"作业 {job_id} 状态已流转至 {target}",
            payload={"job_id": job_id, "platform": job.get("platform", ""), "state": target, "remote_id": req.remote_id},
            dedup_key=f"publish:confirm:{job_id}:{target}",
        )
    return {"ok": True, "job": job, "drift_seconds": drift_seconds, "drift_alert": drift_alert}


@router.post("/jobs/{job_id}/cancel")
async def cancel_publish_job_route(
    job_id: str,
    request: Request,
    body: Optional[CancelPublishJobRequest] = Body(default=None),
) -> Dict[str, Any]:
    """安全取消未进入终态的发布作业，并释放租约与关联人工接管会话。"""
    owner_id, is_admin = _require_actor(request)
    req = body or CancelPublishJobRequest()
    try:
        job = pj_mod.transition_job_state(
            job_id=job_id,
            owner_id=owner_id,
            to_state="cancelled",
            stage="user_cancelled",
            detail={"reason": req.reason},
            updates={"lease_owner": None, "lease_until": None},
            is_admin=is_admin,
        )
    except (pj_mod.JobNotFoundError, pj_mod.JobPermissionError):
        raise HTTPException(status_code=404, detail="发布作业不存在或无权操作")
    except pj_mod.JobStateConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if job.get("handoff_id"):
        try:
            await hoff_mod.aclose_handoff(str(job["handoff_id"]), owner_id=owner_id, is_admin=is_admin)
        except Exception:
            pass
    return {"ok": True, "job": job}


@router.post("/jobs/{job_id}/dispatch")
async def dispatch_publish_job_route(
    job_id: str,
    request: Request,
    platform: str = Query(default="all", max_length=32),
    body: Optional[DispatchPublishJobRequest] = Body(default=None),
) -> Dict[str, Any]:
    """立即异步派发当前租户单条发布作业（严格租户+平台隔离）。"""
    owner_id, is_admin = _require_actor(request)
    req = body or DispatchPublishJobRequest()
    norm_plat = pj_mod.normalize_platform(platform)
    if norm_plat != "all":
        detail = pj_mod.get_publish_job_detail(job_id, owner_id, is_admin=is_admin, platform=norm_plat)
        if detail is None:
            raise HTTPException(status_code=404, detail="发布作业不存在、无权操作或不属于当前平台")
    try:
        return await exec_mod.dispatch_publish_job(
            job_id,
            owner_id=owner_id,
            worker_id=req.worker_id or None,
            lease_ttl_s=req.lease_ttl_s,
            is_admin=is_admin,
            conservative_mode=req.conservative_mode,
        )
    except (pj_mod.JobNotFoundError, pj_mod.JobPermissionError):
        raise HTTPException(status_code=404, detail="发布作业不存在或无权操作")
    except pj_mod.JobStateConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/jobs/{job_id}/verify")
async def verify_publish_job_route(
    job_id: str,
    request: Request,
    platform: str = Query(default="all", max_length=32),
) -> Dict[str, Any]:
    """立即对当前租户单条发布作业执行只读远端对账（Fail-Closed，严格租户+平台隔离）。"""
    owner_id, is_admin = _require_actor(request)
    norm_plat = pj_mod.normalize_platform(platform)
    if norm_plat != "all":
        detail = pj_mod.get_publish_job_detail(job_id, owner_id, is_admin=is_admin, platform=norm_plat)
        if detail is None:
            raise HTTPException(status_code=404, detail="发布作业不存在、无权操作或不属于当前平台")
    try:
        return await exec_mod.verify_publish_job(
            job_id,
            owner_id=owner_id,
            is_admin=is_admin,
        )
    except (pj_mod.JobNotFoundError, pj_mod.JobPermissionError):
        raise HTTPException(status_code=404, detail="发布作业不存在或无权操作")
    except pj_mod.JobStateConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/handoffs")
def list_publish_handoffs_route(
    request: Request,
    platform: str = Query(default="all", max_length=32),
) -> Dict[str, Any]:
    """列出当前租户（或管理员视角）的活跃人工接管会话，严格平台隔离。"""
    owner_id, is_admin = _require_actor(request)
    norm_plat = pj_mod.normalize_platform(platform)
    items = hoff_mod.list_handoffs(
        owner_id=owner_id,
        is_admin=is_admin,
        platform=None if norm_plat == "all" else norm_plat,
    )
    return {"ok": True, "platform": norm_plat, "count": len(items), "handoffs": items}


@router.post("/handoffs/{handoff_id}/close")
async def close_publish_handoff_route(
    handoff_id: str,
    request: Request,
    platform: str = Query(default="all", max_length=32),
) -> Dict[str, Any]:
    """安全关闭并回收指定人工接管会话（严格租户+平台隔离）。"""
    owner_id, is_admin = _require_actor(request)
    norm_plat = pj_mod.normalize_platform(platform)
    if norm_plat != "all":
        entry = hoff_mod.get_handoff(handoff_id, owner_id=owner_id, is_admin=is_admin)
        if entry is None or pj_mod.normalize_platform(entry.get("platform")) != norm_plat:
            raise HTTPException(status_code=404, detail="接管会话不存在或不属于当前平台")
    res = await hoff_mod.aclose_handoff(handoff_id, owner_id=owner_id, is_admin=is_admin)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail="接管会话不存在或无权操作")
    return res
