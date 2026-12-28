# -*- coding: utf-8 -*-
"""Creator diagnostics and judgment over online, persisted or offline samples."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..ai_analysis.llm import DEFAULT_MODEL, list_models
from ..creator_service import run_analysis
from . import creator_insights

router = APIRouter(prefix="/api/creator/ai", tags=["creator-ai"])


def _notify(owner_id, level, category, title, message, payload=None, dedup_key=""):
    try:
        from console import notify_hub
        fn = getattr(notify_hub, "safe_emit", None)
        if fn:
            fn(owner_id or "", level, category, title, message, payload=payload, dedup_key=dedup_key)
        else:
            notify_hub.emit_notification(owner_id or "", level, category, title, message, payload=payload, dispatch_webhooks=False)
    except Exception:
        pass


class CreatorAIAnalyze(BaseModel):
    target: Optional[str] = Field(default=None, min_length=1, max_length=2048)
    snapshot_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    account_id: Optional[str] = Field(default=None, max_length=128)
    window_days: int = Field(default=30, ge=0, le=365)
    max_items: int = Field(default=50, ge=1, le=200)
    page_size: int = Field(default=24, ge=1, le=50)
    time_from: Optional[str] = Field(default=None, max_length=7)
    time_to: Optional[str] = Field(default=None, max_length=7)
    profile: Optional[Dict[str, Any]] = None
    posts: Optional[list] = None
    use_llm: bool = False


class CreatorAIJudge(CreatorAIAnalyze):
    """Legacy judge requests opt into model generation unless explicitly disabled."""
    model: Optional[str] = Field(default=None, max_length=64)
    use_llm: bool = True


@router.get("/models")
async def judge_models() -> Dict[str, Any]:
    return {"ok": True, "models": list_models(), "default_model": DEFAULT_MODEL}


@router.get("/status")
async def ai_status(request: Request) -> Dict[str, Any]:
    creator_insights._require(request, "ai_copywriting")
    router_obj = creator_insights._llm_gateway()
    return {"ok": True, "llm_available": router_obj is not None,
            "models": list_models(), "default_model": DEFAULT_MODEL}


async def _resolve_input(body: CreatorAIAnalyze, request: Request) -> dict:
    """Select exactly one source; only the target path may initiate collection."""
    account_id = creator_insights._account_id(request, body.account_id)
    offline = body.profile is not None or body.posts is not None
    if sum((offline, body.snapshot_id is not None, body.target is not None)) != 1:
        raise HTTPException(422, '请仅提供 target、snapshot_id 或 profile/posts 其中一种输入')

    def local_posts(posts: list) -> list:
        if len(posts) > 200:
            raise HTTPException(422, '单次分析最多 200 条作品')
        if body.time_from or body.time_to:
            return creator_insights._filter_posts([p for p in posts if isinstance(p, dict)], body, limit=200)
        return posts

    if offline:
        return {'profile': body.profile or {}, 'posts': local_posts(body.posts or []), 'account_id': account_id}
    if body.snapshot_id is not None:
        row = creator_insights.get_snapshot(body.snapshot_id, request)['snapshot']
        creator_insights._check_source_account(account_id, row.get('account_id'))
        data = row['payload']
        if not isinstance(data.get('profile'), dict) or not isinstance(data.get('posts'), list):
            raise HTTPException(422, '快照数据不完整')
        profile = dict(data['profile'])
        # Snapshot metadata is authoritative even for legacy payloads with sparse profiles.
        for field in ('sec_uid', 'nickname'):
            if row.get(field):
                profile[field] = row[field]
        return {'profile': profile, 'posts': local_posts(data['posts']), 'snapshot_id': row['id'],
                'account_id': row.get('account_id')}
    snapshot = await creator_insights.snapshot(creator_insights.CreatorSnapshot(
        target=body.target, account_id=account_id, max_items=body.max_items,
        page_size=body.page_size, time_from=body.time_from, time_to=body.time_to), request)
    return {'profile': snapshot['profile'], 'posts': snapshot['posts'], 'account_id': account_id}


async def _run(body: CreatorAIAnalyze, request: Request) -> Dict[str, Any]:
    owner_id = creator_insights._owner(request)
    creator_insights._require(request, 'ai_copywriting')
    is_judge = isinstance(body, CreatorAIJudge)
    label = "博主 AI 诊断评判" if is_judge else "博主 AI 深度分析"
    data = await _resolve_input(body, request)
    try:
        res = await run_analysis(owner_id, data, body.window_days, use_llm=body.use_llm,
                                 gateway=creator_insights._llm_gateway() if body.use_llm else None,
                                 judge=is_judge, model=getattr(body, 'model', None))
        nick = str((data.get("profile") or {}).get("nickname") or body.target or body.snapshot_id or "")[:40]
        _notify(owner_id, "success", "analytics", f"{label}完成", f"已完成对 {nick or '目标博主'} 的{label}", payload={"judge": is_judge, "use_llm": body.use_llm})
        return res
    except Exception as exc:
        _notify(owner_id, "error", "analytics", f"{label}失败", str(exc)[:200], payload={"judge": is_judge})
        raise


@router.post("/judge")
async def judge(body: CreatorAIJudge, request: Request) -> Dict[str, Any]:
    return await _run(body, request)


@router.post("/analyze")
async def analyze(body: CreatorAIAnalyze, request: Request) -> Dict[str, Any]:
    return await _run(body, request)
