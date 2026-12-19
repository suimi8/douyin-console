# -*- coding: utf-8 -*-
"""统一 L1 总览聚合路由（``GET /api/overview``）。

严格遵守多租户隔离（``owner_id``）与多平台视图隔离红线：
- 当 ``platform != "all"`` 时，仅返回目标平台的账号、发布作业、人工接管会话、
  近期任务与统计汇总，绝不混入任何其他平台的键、计数或条目。
- 当 ``platform == "all"`` 时，返回全平台汇总及按平台分组的概览。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query, Request

from .. import auth as auth_mod

router = APIRouter(tags=["overview"])

CANONICAL_PLATFORMS: Tuple[str, ...] = (
    "douyin",
    "xiaohongshu",
    "bilibili",
    "kuaishou",
    "wechat_channels",
)

_PLATFORM_ALIASES: Dict[str, str] = {
    "all": "all",
    "dy": "douyin",
    "douyin": "douyin",
    "xhs": "xiaohongshu",
    "red": "xiaohongshu",
    "xiaohongshu": "xiaohongshu",
    "bili": "bilibili",
    "bilibili": "bilibili",
    "ks": "kuaishou",
    "kuaishou": "kuaishou",
    "wx": "wechat_channels",
    "wechat": "wechat_channels",
    "channels": "wechat_channels",
    "wechat_channels": "wechat_channels",
}

_PLATFORM_LABELS: Dict[str, str] = {
    "all": "全平台",
    "douyin": "抖音",
    "xiaohongshu": "小红书",
    "bilibili": "B站",
    "kuaishou": "快手",
    "wechat_channels": "视频号",
}

_ACTIVE_JOB_STATES = frozenset({
    "planned", "preflight_ok", "queued", "running",
    "awaiting_user", "submitting", "verifying", "waiting_auth", "retry_wait",
})


def _h():
    """运行期取宿主模块，保持测试对 console.api 的 monkeypatch 生效。"""
    from .. import api as _api
    return _api


def normalize_overview_platform(platform: Optional[str] = "all", *, strict: bool = True) -> str:
    """规范化总览查询平台标识；空值或 ``all`` 返回 ``all``。"""
    raw = str(platform or "").strip().lower()
    if not raw or raw == "all":
        return "all"
    mapped = _PLATFORM_ALIASES.get(raw)
    if mapped:
        return mapped
    if strict:
        raise ValueError(f"不支持的平台标识: {platform}")
    return raw


def _require_actor(request: Request) -> Tuple[str, bool]:
    """Fail-closed 租户身份提取：优先校验 _tenant_scope / current_user_var，未登录回 401。"""
    u = auth_mod.current_user_var.get()
    if not u and request is not None:
        try:
            u = request.scope.get("state", {}).get("user")
        except Exception:
            u = None
    if not isinstance(u, dict):
        raise HTTPException(status_code=401, detail="请先登录账号")
    role = str(u.get("role") or "").strip().lower()
    if role == "anonymous":
        raise HTTPException(status_code=401, detail="请先登录账号")
    uid, is_admin = _h()._tenant_scope()
    if not uid and not is_admin:
        uid = str(u.get("id") or "").strip()
        is_admin = role == "admin"
    if not uid and is_admin:
        uid = "admin"
    if not uid and not is_admin:
        raise HTTPException(status_code=401, detail="请先登录账号")
    return uid, is_admin


def _load_accounts(owner_id: str, is_admin: bool, target_platform: str) -> List[Dict[str, Any]]:
    try:
        acct_store = _h().store()
        raw_list = acct_store.list(owner_id=owner_id, is_admin=is_admin)
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for acct in raw_list or []:
        plat = normalize_overview_platform(getattr(acct, "platform", "douyin"), strict=False)
        if target_platform != "all" and plat != target_platform:
            continue
        prof = getattr(acct, "profile", None)
        prof_dict = dict(prof) if isinstance(prof, dict) else {}
        out.append({
            "account_id": str(getattr(acct, "account_id", "") or ""),
            "label": str(getattr(acct, "label", "") or ""),
            "platform": plat,
            "enabled": bool(getattr(acct, "enabled", True)),
            "owner_id": str(getattr(acct, "owner_id", "admin") or "admin"),
            "last_used": getattr(acct, "last_used", None),
            "nickname": str(prof_dict.get("nickname") or getattr(acct, "label", "") or ""),
            "avatar": str(prof_dict.get("avatar") or prof_dict.get("avatar_url") or ""),
            "desc": str(prof_dict.get("desc") or prof_dict.get("signature") or prof_dict.get("sign") or ""),
        })
    return out


def _load_publish_jobs(
    owner_id: str, is_admin: bool, target_platform: str, limit: int
) -> List[Dict[str, Any]]:
    try:
        from .. import publish_jobs as pj_mod
        rows = pj_mod.list_publish_jobs(
            owner_id=owner_id, is_admin=is_admin, platform=target_platform, limit=limit,
        )
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for row in rows or []:
        plat = normalize_overview_platform(row.get("platform"), strict=False)
        if target_platform != "all" and plat != target_platform:
            continue
        out.append({**row, "platform": plat})
    return out


def _load_handoffs(owner_id: str, is_admin: bool, target_platform: str) -> List[Dict[str, Any]]:
    try:
        from .. import publish_handoff as hoff_mod
        rows = hoff_mod.list_handoffs(
            owner_id=owner_id, is_admin=is_admin,
            platform=None if target_platform == "all" else target_platform,
        )
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for row in rows or []:
        plat = normalize_overview_platform(row.get("platform"), strict=False)
        if target_platform != "all" and plat != target_platform:
            continue
        out.append({**row, "platform": plat})
    return out


def _load_upcoming_preflight(owner_id: str, is_admin: bool, target_platform: str) -> List[Dict[str, Any]]:
    try:
        from .. import publish_jobs as pj_mod
        rows = pj_mod.list_evening_preflight_candidates(
            owner_id=None if is_admin else owner_id, horizon_hours=24.0,
        )
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for row in rows or []:
        plat = normalize_overview_platform(row.get("platform"), strict=False)
        if target_platform != "all" and plat != target_platform:
            continue
        out.append({**row, "platform": plat})
    return out


def _infer_proxy_task_platform(endpoint: str) -> str:
    ep = str(endpoint or "").strip().lower()
    if "/platforms/" in ep:
        seg = ep.split("/platforms/", 1)[1].split("/", 1)[0].strip()
        mapped = _PLATFORM_ALIASES.get(seg)
        if mapped and mapped != "all":
            return mapped
    return ""


def _load_recent_tasks(
    owner_id: str, is_admin: bool, target_platform: str, jobs: List[Dict[str, Any]], limit: int
) -> List[Dict[str, Any]]:
    tasks: List[Dict[str, Any]] = []
    for j in jobs[:limit]:
        payload = j.get("payload") if isinstance(j.get("payload"), dict) else {}
        tasks.append({
            "task_id": str(j.get("job_id") or ""),
            "source": "publish_job",
            "platform": str(j.get("platform") or ""),
            "account_id": str(j.get("account_id") or ""),
            "status": str(j.get("state") or ""),
            "title": str(payload.get("title") or j.get("job_id") or ""),
            "created_at": float(j.get("created_at") or 0.0),
            "updated_at": float(j.get("updated_at") or j.get("created_at") or 0.0),
        })
    try:
        from .. import proxy_tasks as pt_mod
        res = pt_mod.list_tasks(owner_id, is_admin, limit=limit)
        for item in (res.get("items") if isinstance(res, dict) else []) or []:
            inferred = _infer_proxy_task_platform(str(item.get("endpoint") or ""))
            if target_platform != "all":
                if inferred != target_platform:
                    continue
                item_plat = target_platform
            else:
                item_plat = inferred or "global"
            tasks.append({
                "task_id": str(item.get("task_id") or ""),
                "source": "ai_proxy",
                "platform": item_plat,
                "provider": str(item.get("provider") or ""),
                "status": str(item.get("status") or ""),
                "title": str(item.get("title") or ""),
                "created_at": float(item.get("created_at") or 0.0),
                "updated_at": float(item.get("updated_at") or item.get("created_at") or 0.0),
            })
    except Exception:
        pass
    tasks.sort(key=lambda x: (x.get("updated_at") or 0.0, x.get("created_at") or 0.0), reverse=True)
    return tasks[:limit]


def _empty_bucket(plat: str) -> Dict[str, Any]:
    return {
        "platform": plat,
        "label": _PLATFORM_LABELS.get(plat, plat),
        "accounts_total": 0,
        "accounts_enabled": 0,
        "publish_jobs_total": 0,
        "publish_jobs_active": 0,
        "publish_jobs_scheduled": 0,
        "publish_jobs_published": 0,
        "publish_jobs_failed": 0,
        "pending_handoffs_total": 0,
        "upcoming_preflight_total": 0,
    }


def _build_platform_buckets(
    target_platform: str,
    accounts: List[Dict[str, Any]],
    jobs: List[Dict[str, Any]],
    handoffs: List[Dict[str, Any]],
    preflight: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    keys = [target_platform] if target_platform != "all" else list(CANONICAL_PLATFORMS)
    buckets: Dict[str, Dict[str, Any]] = {k: _empty_bucket(k) for k in keys}

    def _slot(p: str) -> Optional[Dict[str, Any]]:
        if target_platform != "all":
            return buckets.get(target_platform) if p == target_platform else None
        return buckets.setdefault(p, _empty_bucket(p))

    for a in accounts:
        b = _slot(a["platform"])
        if b is not None:
            b["accounts_total"] += 1
            if a.get("enabled"):
                b["accounts_enabled"] += 1
    for j in jobs:
        b = _slot(j["platform"])
        if b is not None:
            b["publish_jobs_total"] += 1
            st = str(j.get("state") or "")
            if st in _ACTIVE_JOB_STATES:
                b["publish_jobs_active"] += 1
            elif st == "scheduled":
                b["publish_jobs_scheduled"] += 1
            elif st == "published":
                b["publish_jobs_published"] += 1
            elif st == "failed":
                b["publish_jobs_failed"] += 1
    for h in handoffs:
        b = _slot(h["platform"])
        if b is not None:
            b["pending_handoffs_total"] += 1
    for pf in preflight:
        b = _slot(pf["platform"])
        if b is not None:
            b["upcoming_preflight_total"] += int(pf.get("job_count") or 1)
    return buckets


@router.get("/api/overview")
def get_overview(
    request: Request,
    platform: str = Query(default="all", max_length=32),
    limit: int = Query(default=20, ge=1, le=100),
) -> Dict[str, Any]:
    """统一 L1 总览聚合接口：严格按租户隔离，且单平台视图严禁泄露其他平台任何信息。"""
    owner_id, is_admin = _require_actor(request)
    try:
        norm_plat = normalize_overview_platform(platform, strict=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    accounts = _load_accounts(owner_id, is_admin, norm_plat)
    publish_jobs = _load_publish_jobs(owner_id, is_admin, norm_plat, limit)
    pending_handoffs = _load_handoffs(owner_id, is_admin, norm_plat)
    upcoming_preflight = _load_upcoming_preflight(owner_id, is_admin, norm_plat)
    recent_tasks = _load_recent_tasks(owner_id, is_admin, norm_plat, publish_jobs, limit)
    platforms_map = _build_platform_buckets(
        norm_plat, accounts, publish_jobs, pending_handoffs, upcoming_preflight
    )
    summary = {
        "accounts_total": len(accounts),
        "accounts_enabled": sum(1 for a in accounts if a.get("enabled")),
        "publish_jobs_total": len(publish_jobs),
        "publish_jobs_active": sum(1 for j in publish_jobs if str(j.get("state") or "") in _ACTIVE_JOB_STATES),
        "publish_jobs_scheduled": sum(1 for j in publish_jobs if j.get("state") == "scheduled"),
        "publish_jobs_published": sum(1 for j in publish_jobs if j.get("state") == "published"),
        "publish_jobs_failed": sum(1 for j in publish_jobs if j.get("state") == "failed"),
        "pending_handoffs_total": len(pending_handoffs),
        "upcoming_preflight_total": sum(int(p.get("job_count") or 1) for p in upcoming_preflight),
        "recent_tasks_total": len(recent_tasks),
    }
    return {
        "ok": True,
        "platform": norm_plat,
        "platform_label": _PLATFORM_LABELS.get(norm_plat, norm_plat),
        "generated_at": time.time(),
        "summary": summary,
        "platforms": platforms_map,
        "accounts": accounts,
        "publish_jobs": publish_jobs,
        "pending_handoffs": pending_handoffs,
        "upcoming_preflight": upcoming_preflight,
        "recent_tasks": recent_tasks,
    }



