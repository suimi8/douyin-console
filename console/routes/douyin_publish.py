# -*- coding: utf-8 -*-
"""抖音作品发布路由（`/api/platforms/douyin/publish/*`）。

支持：
- 视频发布（`video`）、图文发布（`image_text`）、日常 24h 发布（`daily`）；
- 所有媒体素材统一从全平台媒体素材库（`/api/media_assets/*`）按当前租户 `owner_id` 严格解析；
- 创作者中心登录态体检、AI 抖音专属标题/正文/话题生成、草稿箱管理、发布历史留痕；
- 严格 Fail-Closed 多租户隔离（401 匿名拒绝 / 403 跨租户账号 IDOR / 404 跨租户素材 IDOR / 400 跨平台账号拒绝）。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import accounts as acc_mod
from .. import events as events_mod
from .. import media_library as ml_mod
from .. import publish_guard as pg_mod
from .. import store as store_mod
from .. import user_auth
from ..platforms import douyin_publish as dy_pub
from ..platforms import normalize_platform_id, xhs_studio

router = APIRouter(prefix="/api/platforms/douyin/publish", tags=["douyin-publish"])


def _require_actor(request: Request) -> tuple[str, bool, Dict[str, Any]]:
    from ..auth import current_user_var

    u = current_user_var.get()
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
    if is_admin and not uid:
        uid = "admin"
    if not uid and not is_admin:
        raise HTTPException(status_code=401, detail="请先登录账号")
    return uid, is_admin, u


def _resolve_owned_douyin_account(
    owner_id: str,
    is_admin: bool,
    account_id: Optional[str] = None,
    *,
    required: bool = True,
) -> Optional[Any]:
    st = acc_mod.store()
    aid = (account_id or "").strip()
    if aid:
        try:
            acct = st.get(aid)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"未找到账号：{aid}")
        acct_owner = str(getattr(acct, "owner_id", "") or "").strip()
        if not is_admin and acct_owner != owner_id:
            raise HTTPException(status_code=403, detail="无权操作他人托管的抖音账号")
        plat = normalize_platform_id(getattr(acct, "platform", "douyin"))
        if plat != "douyin":
            raise HTTPException(
                status_code=400,
                detail=f"账号 {aid} 属于平台 {plat}，请绑定或选择抖音账号",
            )
        return acct

    dy_accounts = st.list(owner_id=owner_id, is_admin=is_admin, platform="douyin")
    if dy_accounts:
        return next((a for a in dy_accounts if getattr(a, "enabled", True)), dy_accounts[0])
    if required:
        raise HTTPException(
            status_code=400,
            detail="尚未绑定任何抖音账号，请先在「账号管理」中扫码或导入抖音 Cookie",
        )
    return None


def _check_user_quota(actor_user: Dict[str, Any], is_admin: bool, cost: int = 1) -> None:
    if is_admin:
        return
    uid = str(actor_user.get("id") or "").strip()
    if not uid:
        return
    try:
        user_auth.check_and_consume_quota(uid, cost=cost)
    except Exception as exc:
        raise HTTPException(status_code=429, detail=str(exc))


class DouyinAICopyRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=200)
    publish_type: str = "video"
    style: str = "爆款短视频钩子"
    extra: str = ""
    model: str = ""
    media_asset_ids: List[str] = Field(default_factory=list)
    media_context: str = ""


class DouyinTitleVariantsRequest(BaseModel):
    topic: str = ""
    publish_type: str = "video"
    current_title: str = ""
    content: str = ""
    count: int = Field(default=5, ge=3, le=8)


class DouyinRewriteRequest(BaseModel):
    title: str = ""
    content: str = Field(..., min_length=1, max_length=2000)
    mode: str = "polish"
    publish_type: str = "video"


class DouyinComplianceRequest(BaseModel):
    title: str = ""
    content: str = ""
    tags: List[str] = Field(default_factory=list)


class DouyinPublishSubmitRequest(BaseModel):
    account_id: str = ""
    publish_type: str = "video"  # video | image_text | daily
    title: str = ""
    content: str = ""
    tags: List[str] = Field(default_factory=list)
    media_asset_ids: List[str] = Field(default_factory=list)
    cover_asset_id: str = ""
    visibility: str = "公开可见"
    is_daily: bool = False
    schedule_at: str = ""
    location: str = ""
    is_original: bool = False
    allow_comment: bool = True
    allow_save: bool = True
    force: bool = False


class DouyinDraftUpsertRequest(BaseModel):
    id: str = ""
    publish_type: str = "video"
    title: str = ""
    content: str = ""
    tags: List[str] = Field(default_factory=list)
    media_asset_ids: List[str] = Field(default_factory=list)
    cover_asset_id: str = ""
    visibility: str = "公开可见"
    is_daily: bool = False
    schedule_at: str = ""
    account_id: str = ""
    location: str = ""
    is_original: bool = False
    allow_comment: bool = True
    allow_save: bool = True


@router.get("/status")
async def douyin_publish_status(
    request: Request, account_id: str = "", live_check: bool = True
) -> Dict[str, Any]:
    """查询抖音发布工作台就绪度（可用抖音账号、创作者中心登录态、支持形态与文案风格）。"""
    owner_id, is_admin, _u = _require_actor(request)
    dy_accounts = acc_mod.store().list(owner_id=owner_id, is_admin=is_admin, platform="douyin")
    acct = _resolve_owned_douyin_account(
        owner_id, is_admin, account_id=account_id or None, required=False
    )

    creator_state: Dict[str, Any] = {
        "ok": True,
        "logged_in": False,
        "nickname": "",
        "uid": "",
        "detail": "尚未绑定抖音账号",
    }
    if acct is not None:
        if live_check:
            creator_state = await dy_pub.check_douyin_creator_status(
                dict(getattr(acct, "cookies", None) or {}),
                proxy_url=acct.get_proxy_url() if hasattr(acct, "get_proxy_url") else None,
            )
        else:
            has_ck = bool(getattr(acct, "cookies", None))
            creator_state = {
                "ok": True,
                "logged_in": has_ck,
                "nickname": getattr(acct, "name", ""),
                "uid": str(getattr(acct, "uid", "") or ""),
                "detail": "已加载本地账号凭据（未发起远端实测）" if has_ck else "账号缺少 Cookie",
            }

    return {
        "ok": True,
        "account_id": acct.account_id if acct else "",
        "accounts": [
            {
                "account_id": a.account_id,
                "name": getattr(a, "name", a.account_id),
                "enabled": bool(getattr(a, "enabled", True)),
                "has_cookie": bool(getattr(a, "cookies", None)),
            }
            for a in dy_accounts
        ],
        "creator": creator_state,
        "publish_types": list(dy_pub.DOUYIN_PUBLISH_TYPES),
        "visibility_options": list(dy_pub.DOUYIN_VISIBILITY_OPTIONS),
        "copy_styles": list(dy_pub.DOUYIN_COPY_STYLES),
    }


def _build_media_context(owner_id: str, media_asset_ids: List[str], extra_ctx: str = "") -> str:
    """按当前租户严格读取关联媒体素材元数据并拼装为 LLM 上下文（只读，忽略缺失/越权素材）。"""
    blocks: List[str] = []
    raw_ctx = (extra_ctx or "").strip()
    if raw_ctx:
        blocks.append(raw_ctx)

    st = store_mod.get_store()
    seen = set()
    for raw_id in (media_asset_ids or [])[:8]:
        aid = str(raw_id or "").strip()
        if not aid or aid in seen:
            continue
        seen.add(aid)
        try:
            meta_row = st.media_asset_get(owner_id, aid)
        except Exception:
            meta_row = None
        if not isinstance(meta_row, dict):
            continue

        lines: List[str] = []
        kind = str(meta_row.get("kind") or "").strip()
        title = str(meta_row.get("title") or "").strip()
        if title:
            lines.append(f"素材标题（{kind or 'media'}）：{title}")
        tags = meta_row.get("tags") or []
        if isinstance(tags, list) and tags:
            tag_str = "、".join(str(t).strip() for t in tags if str(t).strip())
            if tag_str:
                lines.append(f"素材标签：{tag_str}")
        prompt_txt = str(meta_row.get("prompt") or "").strip()
        if prompt_txt:
            lines.append(f"素材提示词：{prompt_txt[:300]}")

        sub_meta = meta_row.get("meta") if isinstance(meta_row.get("meta"), dict) else {}
        evening_summary = str(sub_meta.get("evening_summary") or "").strip()
        if evening_summary:
            lines.append(f"整晚复盘摘要：{evening_summary[:600]}")
        summary = str(sub_meta.get("summary") or "").strip()
        if summary and summary != evening_summary:
            lines.append(f"内容摘要：{summary[:600]}")
        transcript = str(sub_meta.get("transcript") or "").strip()
        if transcript:
            lines.append(f"字幕/口播摘录：{transcript[:900]}")

        if lines:
            blocks.append("\n".join(lines))

    return "\n\n".join(blocks)[:3000]


@router.post("/ai_copy")
async def douyin_publish_ai_copy(
    body: DouyinAICopyRequest, request: Request
) -> Dict[str, Any]:
    """AI 一键生成抖音视频/图文/日常标题、正文文案、话题标签与违禁词体检。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    _check_user_quota(actor_user, is_admin, cost=1)
    media_ctx = _build_media_context(owner_id, body.media_asset_ids, body.media_context)
    try:
        return await dy_pub.generate_douyin_copy(
            owner_id,
            topic=body.topic,
            publish_type=body.publish_type,
            style=body.style,
            extra=body.extra,
            model=body.model,
            media_context=media_ctx,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/titles")
async def douyin_publish_titles(
    body: DouyinTitleVariantsRequest, request: Request
) -> Dict[str, Any]:
    """AI 抖音爆款标题裂变器（一次产出 5 种不同点击钩子备选标题）。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    _check_user_quota(actor_user, is_admin, cost=1)
    try:
        return await dy_pub.generate_douyin_title_variants(
            owner_id,
            topic=body.topic,
            publish_type=body.publish_type,
            current_title=body.current_title,
            content=body.content,
            count=body.count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/rewrite")
async def douyin_publish_rewrite(
    body: DouyinRewriteRequest, request: Request
) -> Dict[str, Any]:
    """6 模式 AI 抖音正文快捷精修（润色 / 去 AI 味 / 扩写 / 精简 / 补 Emoji / 安全替词）。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    _check_user_quota(actor_user, is_admin, cost=1)
    try:
        return await dy_pub.rewrite_douyin_content(
            owner_id,
            title=body.title,
            content=body.content,
            mode=body.mode,
            publish_type=body.publish_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/compliance")
def douyin_publish_compliance(
    body: DouyinComplianceRequest, request: Request
) -> Dict[str, Any]:
    """抖音文案广告法极限词 / 导流限流词本地合规体检。"""
    _require_actor(request)
    return xhs_studio.check_xhs_compliance(
        body.title,
        body.content,
        tags=body.tags,
        max_title_len=30,
        platform_name="抖音",
    )


@router.post("/submit")
async def douyin_publish_submit(
    body: DouyinPublishSubmitRequest, request: Request
) -> Dict[str, Any]:
    """提交发布抖音视频 / 图文 / 日常（媒体素材统一从当前租户媒体素材库解析）。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    acct = _resolve_owned_douyin_account(
        owner_id, is_admin, body.account_id, required=True
    )

    ptype = (body.publish_type or "video").strip().lower()
    if ptype not in dy_pub.DOUYIN_PUBLISH_TYPES:
        raise HTTPException(status_code=400, detail="不支持的发布类型，仅支持 video / image_text / daily")
    if not getattr(acct, "cookies", None):
        raise HTTPException(status_code=400, detail="前置条件未就绪（第 1 步）：所选抖音账号缺少登录 Cookie，请先重新扫码绑定")
    if not body.media_asset_ids:
        raise HTTPException(status_code=400, detail="前置条件未就绪（第 2 步）：请先准备至少 1 个媒体素材")
    if body.visibility not in dy_pub.DOUYIN_VISIBILITY_OPTIONS:
        raise HTTPException(status_code=400, detail="无效的可见性选项")

    try:
        _sched_ts, sched_norm = dy_pub.validate_douyin_schedule(body.schedule_at)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # 严格解析当前租户素材（绝不跨租户）并按发布形态校验图片/视频类型
    resolved_paths: List[str] = []
    resolved_kinds: List[str] = []
    clean_ids: List[str] = []
    for ref in body.media_asset_ids:
        try:
            kind, fp = ml_mod.resolve_any_media_for_owner(owner_id, ref)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        resolved_kinds.append(kind)
        resolved_paths.append(str(fp))
        clean_ids.append(str(ref).strip())

    if ptype == "video":
        if len(resolved_paths) != 1 or resolved_kinds[0] != "video":
            raise HTTPException(status_code=400, detail="抖音「发布视频」需要且仅需选择 1 个视频素材（MP4/MOV/WebM）")
    elif ptype == "image_text":
        if any(k != "image" for k in resolved_kinds):
            raise HTTPException(status_code=400, detail="抖音「发布图文」仅支持图片素材，请移除视频素材")
        if len(resolved_paths) > 35:
            raise HTTPException(status_code=400, detail="抖音图文单次最多支持 35 张图片")
    elif ptype == "daily":
        has_vid = any(k == "video" for k in resolved_kinds)
        has_img = any(k == "image" for k in resolved_kinds)
        if has_vid and has_img:
            raise HTTPException(status_code=400, detail="抖音「发布日常」不支持同时混选视频与图片，请选 1 段短视频或 1~12 张图片")
        if has_vid and len(resolved_paths) > 1:
            raise HTTPException(status_code=400, detail="抖音「发布日常」视频模式每次仅支持 1 段短视频")
        if has_img and len(resolved_paths) > 12:
            raise HTTPException(status_code=400, detail="抖音「发布日常」图片模式最多支持 12 张图片")

    cover_path: Optional[str] = None
    if body.cover_asset_id.strip():
        try:
            ckind, cfp = ml_mod.resolve_any_media_for_owner(owner_id, body.cover_asset_id.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        if ckind != "image":
            raise HTTPException(status_code=400, detail="作品封面必须是图片素材")
        cover_path = str(cfp)

    # 第 3 步前置条件校验：标题或正文不能同时为空
    if not (body.title.strip() or body.content.strip()):
        raise HTTPException(status_code=400, detail="前置条件未就绪（第 3 步）：作品标题或正文不能同时为空")

    payload_hash = pg_mod.compute_payload_hash(
        "douyin",
        acct.account_id,
        ptype,
        body.title.strip(),
        body.content.strip(),
        clean_ids,
        sched_norm,
    )
    guard = pg_mod.acquire_publish_guard(
        owner_id,
        "douyin",
        acct.account_id,
        payload_hash,
        force=bool(body.force),
    )
    if not guard.get("ok"):
        raise HTTPException(
            status_code=409,
            detail=str(guard.get("detail") or "相同内容正在发布或近期已发布，已拦截重复提交"),
        )

    is_daily_flag = bool(body.is_daily or ptype == "daily")
    clean_tags = [str(t).strip().lstrip("#") for t in body.tags if str(t).strip()][:10]
    guard_status = "failed"
    try:
        _check_user_quota(actor_user, is_admin, cost=1)
        try:
            res = await dy_pub.publish_to_douyin_creator_interactive(
                cookies=dict(getattr(acct, "cookies", None) or {}),
                publish_type=ptype,
                title=body.title.strip(),
                content=body.content.strip(),
                tags=clean_tags,
                file_paths=resolved_paths,
                cover_path=cover_path,
                visibility=body.visibility,
                is_daily=is_daily_flag,
                schedule_at=sched_norm,
                location=body.location.strip(),
                is_original=bool(body.is_original),
                allow_comment=bool(body.allow_comment),
                allow_save=bool(body.allow_save),
                proxy_url=acct.get_proxy_url() if hasattr(acct, "get_proxy_url") else None,
                owner_id=owner_id,
                account_id=acct.account_id,
                interactive_on_verify=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            res = {
                "ok": False,
                "need_verify": False,
                "aweme_id": "",
                "share_link": "",
                "detail": f"发布引擎执行异常：{type(exc).__name__}: {exc}",
            }
        if res.get("ok"):
            guard_status = "published"
    finally:
        pg_mod.release_publish_guard(guard["lock_key"], status=guard_status)

    rec = await store_mod.get_store().douyin_publish_history_add(
        owner_id,
        account_id=acct.account_id,
        publish_type=ptype,
        title=body.title.strip(),
        content=body.content.strip(),
        tags=clean_tags,
        media_ids=clean_ids,
        visibility=body.visibility,
        is_daily=is_daily_flag,
        schedule_at=str(res.get("scheduled_at") or sched_norm),
        via="creator_web",
        ok=bool(res.get("ok")),
        aweme_id=str(res.get("aweme_id") or ""),
        share_link=str(res.get("share_link") or ""),
        detail=str(res.get("detail") or ""),
    )

    if res.get("ok"):
        try:
            from .. import api as api_mod

            bus = api_mod._state.get("bus")
            if bus is not None and hasattr(bus, "publish"):
                bus.publish(
                    events_mod.Event.make(
                        "douyin.publish.submitted",
                        {
                            "owner_id": owner_id,
                            "account_id": acct.account_id,
                            "publish_type": ptype,
                            "aweme_id": str(res.get("aweme_id") or ""),
                            "title": body.title.strip(),
                        },
                        source="douyin_publish",
                        account_id=acct.account_id,
                    )
                )
        except Exception:
            pass

    return {
        "ok": bool(res.get("ok")),
        "need_verify": bool(res.get("need_verify")),
        "handoff_id": str(res.get("handoff_id") or ""),
        "browser_opened": bool(res.get("browser_opened")),
        "aweme_id": str(res.get("aweme_id") or ""),
        "share_link": str(res.get("share_link") or ""),
        "detail": str(res.get("detail") or ""),
        "record": rec,
    }


@router.get("/history")
def douyin_publish_history(
    request: Request, publish_type: str = "", limit: int = 50
) -> Dict[str, Any]:
    owner_id, _is_admin, _u = _require_actor(request)
    items = store_mod.get_store().douyin_publish_history_list(
        owner_id, limit=limit
    )
    pt = (publish_type or "").strip().lower()
    if pt:
        items = [it for it in items if str(it.get("publish_type") or "").lower() == pt]
    return {"ok": True, "items": items, "total": len(items)}


class DouyinResumeVerifyRequest(BaseModel):
    handoff_id: str = Field(..., min_length=1, max_length=128)
    account_id: str = Field("", max_length=128)


@router.post("/resume_verify")
async def douyin_publish_resume_verify(
    body: DouyinResumeVerifyRequest,
    request: Request,
) -> Dict[str, Any]:
    """用户在弹出的可见浏览器完成短信/滑块验证后，同步最新 Cookie 并继续完成发布。"""
    owner_id, is_admin, _u = _require_actor(request)
    res = await dy_pub.resume_douyin_verify_handoff(
        body.handoff_id.strip(),
        owner_id=owner_id,
        is_admin=is_admin,
    )
    fresh_cookies = res.pop("fresh_cookies", None)
    if isinstance(fresh_cookies, dict) and fresh_cookies and body.account_id.strip():
        try:
            acct_st = acc_mod.store()
            acct = acct_st.get(body.account_id.strip())
            if acct is not None and (is_admin or str(getattr(acct, "owner_id", "")) == owner_id):
                merged = {**(getattr(acct, "cookies", None) or {}), **fresh_cookies}
                acct.cookies = merged
                if hasattr(acct_st, "save"):
                    acct_st.save()
        except Exception:
            pass
    return res


@router.get("/drafts")
def douyin_drafts_list(request: Request, limit: int = 50) -> Dict[str, Any]:
    owner_id, _is_admin, _u = _require_actor(request)
    items = store_mod.get_store().douyin_drafts_list(owner_id, limit=limit)
    return {"ok": True, "items": items, "total": len(items)}


@router.post("/drafts")
async def douyin_drafts_save(
    body: DouyinDraftUpsertRequest, request: Request
) -> Dict[str, Any]:
    owner_id, _is_admin, _u = _require_actor(request)
    ptype = body.publish_type if body.publish_type in dy_pub.DOUYIN_PUBLISH_TYPES else "video"
    try:
        draft = await store_mod.get_store().douyin_draft_upsert(
            owner_id,
            draft_id=body.id or None,
            publish_type=ptype,
            title=body.title,
            content=body.content,
            tags=[str(t).strip().lstrip("#") for t in body.tags if str(t).strip()][:10],
            media_ids=[str(x).strip() for x in body.media_asset_ids if str(x).strip()][:35],
            visibility=body.visibility if body.visibility in dy_pub.DOUYIN_VISIBILITY_OPTIONS else "公开可见",
            is_daily=bool(body.is_daily or ptype == "daily"),
            schedule_at=body.schedule_at.strip(),
            meta={
                "cover_asset_id": body.cover_asset_id.strip(),
                "account_id": body.account_id.strip(),
                "location": body.location.strip(),
                "is_original": bool(body.is_original),
                "allow_comment": bool(body.allow_comment),
                "allow_save": bool(body.allow_save),
            },
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True, "draft": draft}


@router.delete("/drafts/{draft_id}")
async def douyin_drafts_delete(draft_id: str, request: Request) -> Dict[str, Any]:
    owner_id, _is_admin, _u = _require_actor(request)
    ok = await store_mod.get_store().douyin_draft_delete(owner_id, draft_id)
    if not ok:
        raise HTTPException(status_code=404, detail="草稿不存在或无权操作")
    return {"ok": True, "id": draft_id}
