# -*- coding: utf-8 -*-
"""高意向线索雷达与评论-私信获客路由（console/routes/lead.py）。"""
from __future__ import annotations

import logging
from typing import Annotated, Any, Dict, List, Optional, Tuple, Union

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from .. import ai_safety as safety
from ..boolq import bool_parser
from ..lead_radar import LEAD_PRESETS, LeadRadarService

router = APIRouter(prefix="/api/leads", tags=["leads"])
logger = logging.getLogger("console.api")


def _h():
    """运行期取宿主模块：测试 monkeypatch apimod 的全局名必须生效。"""
    from .. import api as _api
    return _api


__all__ = [
    "router",
    "LeadCampaignCreateIn",
    "LeadCampaignUpdateIn",
    "LeadScanIn",
    "LeadGenerateDraftsIn",
    "LeadPublishIn",
    "LeadStatusIn",
    "ProfileHookIn",
    "SyncImPersonaIn",
    "leads_presets",
    "leads_list_campaigns",
    "leads_create_campaign",
    "leads_update_campaign",
    "leads_delete_campaign",
    "leads_scan_campaign",
    "leads_list_items",
    "leads_generate_drafts",
    "leads_publish",
    "leads_update_item_status",
    "leads_generate_profile_hook",
    "leads_sync_im_persona",
    "leads_funnel",
]


def _bool_parser_optional(field: str):
    """三态布尔字段严格解析器（同 console/routes/im.py）。"""
    def _parse(value: Any) -> Optional[bool]:
        if value is None:
            return None
        return _h().as_bool(value, field, False)
    return _parse


def _user_ctx(request: Request) -> Tuple[str, bool]:
    u = _h()._current_user(request)
    uid = str((u or {}).get("id") or "").strip()
    is_admin = ((u or {}).get("role") == "admin")
    if not uid and not is_admin:
        raise HTTPException(status_code=403, detail="缺少有效用户上下文，请先登录")
    return uid, is_admin


def _account_or_409(account_id: Optional[str] = None):
    h = _h()
    fn = getattr(h, "_account_or_409", None) or getattr(h, "account_or_409", None)
    if not callable(fn):
        raise HTTPException(status_code=409, detail="账号解析服务不可用")
    return fn(account_id)


def _lead_service() -> LeadRadarService:
    h = _h()
    st = h._store()
    svc = h._state.get("lead_radar")
    if svc is None or getattr(svc, "store", None) is not st:
        async def _aw_getter(account_id: Optional[str] = None):
            ac, _c, _a = await h._aw(account_id)
            return ac

        def _router_getter():
            rt = h._state.get("llm_router")
            if rt is not None:
                return rt
            try:
                from ..llm_router import get_router
                return get_router()
            except Exception:
                return None

        svc = LeadRadarService(st, h._settings(), _router_getter, _aw_getter)
        h._state["lead_radar"] = svc
    return svc


# ====================================================================== Pydantic 模型
class LeadCampaignCreateIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., min_length=1, max_length=120)
    account_id: Optional[str] = ""
    industry: str = "ride_hailing"
    preset_key: Optional[str] = None
    status: str = "active"
    enabled: Annotated[Optional[bool], BeforeValidator(_bool_parser_optional("enabled"))] = None
    keywords: Optional[Union[List[str], str]] = None
    exclude_keywords: Optional[Union[List[str], str]] = None
    target_aweme_ids: Optional[Union[List[str], str]] = None
    target_awemes: Optional[Union[List[str], str]] = None
    target_rooms: Optional[Union[List[str], str]] = None
    source_modes: Optional[Union[List[str], str]] = None
    sources: Optional[Union[List[str], str]] = None
    reply_style: Optional[str] = None
    reply_prompt: Optional[str] = None
    persona: Optional[str] = None
    profile_hook: Optional[Union[str, Dict[str, Any]]] = None
    city: str = ""
    dry_run: Annotated[bool, BeforeValidator(bool_parser("dry_run", True))] = True
    max_per_hour: int = Field(8, ge=1, le=60)
    max_per_day: int = Field(30, ge=1, le=200)
    max_per_video: int = Field(2, ge=1, le=20)
    min_interval_s: float = Field(25.0, ge=0.0, le=600.0)
    max_interval_s: float = Field(55.0, ge=0.0, le=900.0)
    min_score: int = Field(20, ge=0, le=100)
    risk_config: Optional[Dict[str, Any]] = None


class LeadCampaignUpdateIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: Optional[str] = Field(None, min_length=1, max_length=120)
    account_id: Optional[str] = None
    industry: Optional[str] = None
    preset_key: Optional[str] = None
    status: Optional[str] = None
    enabled: Annotated[Optional[bool], BeforeValidator(_bool_parser_optional("enabled"))] = None
    keywords: Optional[Union[List[str], str]] = None
    exclude_keywords: Optional[Union[List[str], str]] = None
    target_aweme_ids: Optional[Union[List[str], str]] = None
    target_awemes: Optional[Union[List[str], str]] = None
    target_rooms: Optional[Union[List[str], str]] = None
    source_modes: Optional[Union[List[str], str]] = None
    sources: Optional[Union[List[str], str]] = None
    reply_style: Optional[str] = None
    reply_prompt: Optional[str] = None
    persona: Optional[str] = None
    profile_hook: Optional[Union[str, Dict[str, Any]]] = None
    city: Optional[str] = None
    dry_run: Annotated[Optional[bool], BeforeValidator(_bool_parser_optional("dry_run"))] = None
    max_per_hour: Optional[int] = Field(None, ge=1, le=60)
    max_per_day: Optional[int] = Field(None, ge=1, le=200)
    max_per_video: Optional[int] = Field(None, ge=1, le=20)
    min_interval_s: Optional[float] = Field(None, ge=0.0, le=600.0)
    max_interval_s: Optional[float] = Field(None, ge=0.0, le=900.0)
    min_score: Optional[int] = Field(None, ge=0, le=100)
    risk_config: Optional[Dict[str, Any]] = None


class LeadScanIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    account_id: Optional[str] = None
    max_keywords: int = Field(5, ge=1, le=20)
    max_videos_per_kw: int = Field(6, ge=1, le=30)
    comments_per_video: int = Field(25, ge=1, le=100)
    room_id: Optional[str] = None
    target_rooms: Optional[List[str]] = None


class LeadGenerateDraftsIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    campaign_id: Optional[str] = None
    lead_ids: Optional[List[int]] = None
    item_ids: Optional[List[Union[int, str]]] = None
    limit: int = Field(20, ge=1, le=100)
    persona: Optional[str] = None


class LeadPublishIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    lead_ids: Optional[List[int]] = None
    item_ids: Optional[List[Union[int, str]]] = None
    items: Optional[List[Dict[str, Any]]] = None
    confirm: Annotated[bool, BeforeValidator(bool_parser("confirm", False))] = False
    dry_run: Annotated[Optional[bool], BeforeValidator(_bool_parser_optional("dry_run"))] = None
    dry_run_override: Annotated[Optional[bool], BeforeValidator(_bool_parser_optional("dry_run_override"))] = None
    pace_sleep: Annotated[bool, BeforeValidator(bool_parser("pace_sleep", True))] = True


class LeadStatusIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str = Field(..., min_length=1, max_length=40)
    note: Optional[str] = Field(None, max_length=500)
    draft_reply: Optional[str] = Field(None, max_length=240)


class ProfileHookIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    industry: str = "ride_hailing"
    city: str = ""
    company: str = ""
    advantages: str = ""
    highlights: str = ""
    wechat_hint: str = ""
    contact_guide: str = ""
    account_id: Optional[str] = None


class SyncImPersonaIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    account_id: Optional[str] = None
    campaign_id: Optional[str] = None
    industry: str = "ride_hailing"
    persona: Optional[str] = None
    prompt: Optional[str] = None
    im_welcome: Optional[str] = None
    bio: Optional[str] = None
    pinned_comment: Optional[str] = None
    city: str = ""
    company: str = ""
    advantages: str = ""
    wechat_hint: str = ""


# ====================================================================== 路由端点
@router.get("/presets")
def leads_presets() -> Dict[str, Any]:
    return {
        "ok": True,
        "presets": LEAD_PRESETS,
        "items": list(LEAD_PRESETS.values()),
    }


@router.get("/campaigns")
def leads_list_campaigns(
    request: Request,
    account_id: Optional[str] = None,
) -> Dict[str, Any]:
    uid, is_admin = _user_ctx(request)
    if account_id:
        _account_or_409(account_id)
    svc = _lead_service()
    try:
        items = svc.list_campaigns(uid, is_admin, account_id=account_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except Exception as exc:
        logger.warning("leads_list_campaigns error: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="查询获客任务失败")
    for camp in items:
        camp["risk"] = svc.risk_assessment(camp.get("account_id"), camp)
    return {"ok": True, "campaigns": items, "count": len(items)}


@router.post("/campaigns")
def leads_create_campaign(
    request: Request,
    b: LeadCampaignCreateIn,
) -> Dict[str, Any]:
    uid, _is_admin = _user_ctx(request)
    payload = b.model_dump()
    if payload.get("account_id"):
        acct = _account_or_409(payload["account_id"])
        payload["account_id"] = acct.account_id
    svc = _lead_service()
    try:
        camp = svc.create_campaign(uid, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.warning("leads_create_campaign error: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="创建获客任务失败")
    return {
        "ok": True,
        "campaign": camp,
        "risk": svc.risk_assessment(camp.get("account_id"), camp),
    }


@router.patch("/campaigns/{cid}")
def leads_update_campaign(
    cid: str,
    request: Request,
    b: LeadCampaignUpdateIn,
) -> Dict[str, Any]:
    uid, is_admin = _user_ctx(request)
    patch = {k: v for k, v in b.model_dump().items() if v is not None}
    if patch.get("account_id"):
        acct = _account_or_409(patch["account_id"])
        patch["account_id"] = acct.account_id
    svc = _lead_service()
    try:
        camp = svc.update_campaign(cid, uid, is_admin, patch)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.warning("leads_update_campaign error: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="更新获客任务失败")
    if camp is None:
        raise HTTPException(status_code=404, detail="获客任务不存在")
    return {
        "ok": True,
        "campaign": camp,
        "risk": svc.risk_assessment(camp.get("account_id"), camp),
    }


@router.delete("/campaigns/{cid}")
def leads_delete_campaign(
    cid: str,
    request: Request,
) -> Dict[str, Any]:
    uid, is_admin = _user_ctx(request)
    svc = _lead_service()
    try:
        ok = svc.delete_campaign(cid, uid, is_admin)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except Exception as exc:
        logger.warning("leads_delete_campaign error: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="删除获客任务失败")
    if not ok:
        raise HTTPException(status_code=404, detail="获客任务不存在")
    return {"ok": True, "deleted": True, "id": cid}


@router.post("/campaigns/{cid}/scan")
async def leads_scan_campaign(
    cid: str,
    request: Request,
    b: Optional[LeadScanIn] = Body(default=None),
) -> Dict[str, Any]:
    uid, is_admin = _user_ctx(request)
    body = b or LeadScanIn()
    svc = _lead_service()
    try:
        camp = svc.get_campaign(cid, uid, is_admin)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    if camp is None:
        raise HTTPException(status_code=404, detail="获客任务不存在")

    eff_aid = str(body.account_id or camp.get("account_id") or "").strip() or None
    modes = list(camp.get("source_modes") or [])
    need_aw = any(m in ("video_search", "video_targets") for m in modes)
    if eff_aid is not None:
        acct = _account_or_409(eff_aid)
        eff_aid = acct.account_id
    elif need_aw and "live_danmaku" not in modes:
        acct = _account_or_409(None)
        eff_aid = acct.account_id
    else:
        try:
            acct = _account_or_409(None)
            eff_aid = acct.account_id
        except HTTPException:
            eff_aid = None

    room_id = body.room_id or ((body.target_rooms or [None])[0] if body.target_rooms else None)
    try:
        res = await svc.scan_campaign(
            cid,
            uid,
            is_admin,
            account_id=eff_aid,
            max_keywords=body.max_keywords,
            max_videos_per_kw=body.max_videos_per_kw,
            comments_per_video=body.comments_per_video,
            room_id=room_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.warning("leads_scan_campaign error: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="线索扫描失败，请稍后重试")

    if res.get("not_found"):
        raise HTTPException(status_code=404, detail=res.get("error") or "获客任务不存在")
    if not res.get("ok"):
        raise HTTPException(status_code=409, detail=res.get("error") or "扫描无法执行")
    return res


@router.get("/items")
def leads_list_items(
    request: Request,
    campaign_id: Optional[str] = None,
    account_id: Optional[str] = None,
    status: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = 100,
) -> Dict[str, Any]:
    uid, is_admin = _user_ctx(request)
    svc = _lead_service()
    if campaign_id:
        try:
            camp = svc.get_campaign(campaign_id, uid, is_admin)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        if camp is None:
            raise HTTPException(status_code=404, detail="获客任务不存在")
    if account_id:
        _account_or_409(account_id)
    try:
        items = svc.list_leads(
            uid,
            is_admin,
            campaign_id=campaign_id,
            account_id=account_id,
            status=status,
            q=q,
            limit=max(1, min(int(limit or 100), 500)),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except Exception as exc:
        logger.warning("leads_list_items error: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="查询线索列表失败")
    return {"ok": True, "items": items, "count": len(items)}


@router.post("/generate-drafts")
async def leads_generate_drafts(
    request: Request,
    b: Optional[LeadGenerateDraftsIn] = Body(default=None),
) -> Dict[str, Any]:
    uid, is_admin = _user_ctx(request)
    body = b or LeadGenerateDraftsIn()
    lead_ids = body.lead_ids
    if not lead_ids and body.item_ids:
        lead_ids = []
        for x in body.item_ids:
            try:
                lead_ids.append(int(x))
            except (TypeError, ValueError):
                pass
    svc = _lead_service()
    try:
        return await svc.generate_drafts(
            uid,
            is_admin,
            campaign_id=body.campaign_id,
            lead_ids=lead_ids,
            limit=body.limit,
            persona_override=body.persona,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.warning("leads_generate_drafts error: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="生成回复草稿失败")


@router.post("/publish")
async def leads_publish(
    request: Request,
    b: LeadPublishIn,
) -> Dict[str, Any]:
    uid, is_admin = _user_ctx(request)
    svc = _lead_service()

    ids: List[int] = list(b.lead_ids or [])
    if not ids and b.item_ids:
        for x in b.item_ids:
            try:
                ids.append(int(x))
            except (TypeError, ValueError):
                pass
    if not ids and b.items:
        for it in b.items:
            if isinstance(it, dict) and it.get("id") is not None:
                try:
                    ids.append(int(it["id"]))
                except (TypeError, ValueError):
                    pass
    if not ids:
        raise HTTPException(status_code=400, detail="请至少选择一条线索")

    # 若前端在 items 里附带了编辑后的回复正文，先校验并保存草稿
    if b.items:
        for it in b.items:
            if not isinstance(it, dict) or it.get("id") is None:
                continue
            txt = str(it.get("reply_text") or "").strip()
            if not txt:
                continue
            try:
                lid = int(it["id"])
                cur = svc._get_lead_checked(lid, uid, is_admin)
                if cur and txt != str(cur.get("reply_draft") or "").strip():
                    clean, verdict = safety.sanitize_reply(txt, max_chars=120)
                    if not verdict.ok:
                        raise HTTPException(status_code=400, detail="回复内容安全检查未通过: %s" % verdict.reason)
                    st = cur.get("reply_status")
                    next_st = "draft" if st in ("new", "captured", "draft", "drafted", "failed") else st
                    svc.update_lead_status(lid, uid, is_admin, status=str(next_st), draft_reply=clean)
            except HTTPException:
                raise
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))

    eff_dry_override = b.dry_run_override if b.dry_run_override is not None else b.dry_run
    try:
        res = await svc.publish_leads(
            uid,
            is_admin,
            lead_ids=ids,
            confirm=b.confirm,
            dry_run_override=eff_dry_override,
            pace_sleep=b.pace_sleep,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("leads_publish error: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="发布评论回复失败")

    if res.get("blocked"):
        reason = res.get("blocked_reason")
        if reason == "allow_write_disabled":
            raise HTTPException(status_code=403, detail=res.get("error") or "安全总闸未开启")
        raise HTTPException(status_code=400, detail=res.get("error") or "发布被拦截")
    return res


@router.post("/items/{lead_id}/status")
def leads_update_item_status(
    lead_id: int,
    request: Request,
    b: LeadStatusIn,
) -> Dict[str, Any]:
    uid, is_admin = _user_ctx(request)
    svc = _lead_service()
    try:
        item = svc.update_lead_status(
            lead_id,
            uid,
            is_admin,
            status=b.status,
            note=b.note,
            draft_reply=b.draft_reply,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.warning("leads_update_item_status error: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="更新线索状态失败")
    if item is None:
        raise HTTPException(status_code=404, detail="线索记录不存在")
    return {"ok": True, "item": item}


@router.post("/profile-hook/generate")
async def leads_generate_profile_hook(
    request: Request,
    b: Optional[ProfileHookIn] = Body(default=None),
) -> Dict[str, Any]:
    _user_ctx(request)
    body = b or ProfileHookIn()
    aid = body.account_id
    if aid:
        acct = _account_or_409(aid)
        aid = acct.account_id
    svc = _lead_service()
    try:
        return await svc.generate_profile_hook(
            industry=body.industry,
            city=body.city,
            company=body.company,
            advantages=body.advantages or body.highlights,
            wechat_hint=body.wechat_hint or body.contact_guide,
            account_id=aid,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("leads_generate_profile_hook error: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="生成主页钩子失败")


@router.post("/sync-im-persona")
async def leads_sync_im_persona(
    request: Request,
    b: Optional[SyncImPersonaIn] = Body(default=None),
) -> Dict[str, Any]:
    uid, is_admin = _user_ctx(request)
    body = b or SyncImPersonaIn()
    acct = _account_or_409(body.account_id)
    aid = acct.account_id

    svc = _lead_service()
    camp = None
    if body.campaign_id:
        try:
            camp = svc.get_campaign(body.campaign_id, uid, is_admin)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        if camp is None:
            raise HTTPException(status_code=404, detail="获客任务不存在")

    industry = str(
        (camp or {}).get("industry") or body.industry or "ride_hailing"
    ).strip()
    if industry not in LEAD_PRESETS:
        industry = "general"
    preset = LEAD_PRESETS[industry]

    city_s = str(body.city or (camp or {}).get("city") or "").strip()
    comp_s = str(body.company or "").strip()
    adv_s = str(body.advantages or "").strip()

    persona_text = str(body.persona or "").strip()
    if not persona_text:
        persona_text = preset["im_persona"]
        ctx_bits = []
        if city_s:
            ctx_bits.append(f"重点服务城市：{city_s}")
        if comp_s:
            ctx_bits.append(f"车队/机构：{comp_s}")
        if adv_s:
            ctx_bits.append(f"核心优势：{adv_s}")
        if ctx_bits:
            persona_text = persona_text + "\n补充账号定位：" + "；".join(ctx_bits)

    prompt_text = str(body.prompt or "").strip()
    if not prompt_text:
        parts = [preset["im_prompt"]]
        if body.im_welcome:
            parts.append("推荐首句欢迎语参考：%s" % str(body.im_welcome).strip()[:240])
        if body.bio or (camp or {}).get("profile_hook"):
            hk = str(body.bio or (camp or {}).get("profile_hook") or "").strip()[:300]
            parts.append("账号主页承接定位：%s" % hk)
        if body.pinned_comment:
            parts.append("置顶视频引导语：%s" % str(body.pinned_comment).strip()[:240])
        if (camp or {}).get("reply_prompt"):
            parts.append("补充沟通策略：%s" % str(camp["reply_prompt"])[:400])
        if body.wechat_hint:
            parts.append("引导说明：%s" % str(body.wechat_hint).strip()[:200])
        prompt_text = "\n".join(parts)

    sg = _h()._settings()
    base = "im.accounts.%s" % aid
    changed: List[str] = []
    for path, val in (
        (base + ".auto_reply_persona", persona_text),
        (base + ".auto_reply_prompt", prompt_text),
    ):
        r = await sg.set(path, val, by="api")
        if not r.get("ok"):
            raise HTTPException(status_code=400, detail=r.get("error") or "同步私信人设失败")
        changed.append(path)

    try:
        await _h()._store().log_event(
            "leads.sync_im_persona",
            {"account_id": aid, "industry": industry, "campaign_id": body.campaign_id},
            source="leads",
            account_id=aid,
        )
    except Exception:
        pass

    return {
        "ok": True,
        "account_id": aid,
        "industry": industry,
        "updated": True,
        "persona": persona_text,
        "prompt": prompt_text,
        "changed": changed,
        "message": "已将行业私信人设与引导策略同步至当前账号自动回复配置",
    }


@router.get("/funnel")
def leads_funnel(
    request: Request,
    account_id: Optional[str] = None,
    campaign_id: Optional[str] = None,
) -> Dict[str, Any]:
    uid, is_admin = _user_ctx(request)
    svc = _lead_service()
    if campaign_id:
        try:
            camp = svc.get_campaign(campaign_id, uid, is_admin)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        if camp is None:
            raise HTTPException(status_code=404, detail="获客任务不存在")
    if account_id:
        _account_or_409(account_id)
    try:
        summary = svc.funnel_summary(
            uid, is_admin, account_id=account_id, campaign_id=campaign_id
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except Exception as exc:
        logger.warning("leads_funnel error: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="获取转化漏斗失败")
    return {"ok": True, **summary}
