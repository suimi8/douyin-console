# -*- coding: utf-8 -*-
"""小红书专属创作工坊、协议扫码登录与协议发布路由 (`/api/platforms/xiaohongshu/*`)。

多租户与安全约束（零例外）：
  * 所有端点均强制要求已登录用户（匿名一律返回 HTTP 401）；
  * 任何传入的 ``account_id`` 均严格校验归属（非管理员严禁操作他人账号，返回 HTTP 403）
    且校验 ``platform == "xiaohongshu"``（跨平台账号返回 HTTP 400）；
  * 协议扫码登录会话按 ``(owner_id, "login")`` 严格隔离，扫码确认后加密写入当前用户本人的
    ``AccountStore``（``platform="xiaohongshu"``，永不泄露 ``web_session`` 明文给前端）；
  * 上传的图片严格隔离在 ``console/data/xhs_uploads/<owner_hash>/``，仅允许上传者本人访问或发布；
  * 选题思路库与发布历史按 ``owner_id`` 存储在 SQLite ``xhs_ideas`` / ``xhs_publish_history``。
"""
from __future__ import annotations

import asyncio
import base64
import mimetypes
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import accounts as acc_mod
from .. import events as events_mod
from .. import media_library as ml_mod
from .. import publish_guard as pg_mod
from .. import store as store_mod
from .. import user_auth
from ..platforms import normalize_platform_id, xhs_studio
from ..platforms.xhs_protocol import get_xhs_protocol_manager

router = APIRouter(prefix="/api/platforms/xiaohongshu", tags=["xiaohongshu-studio"])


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


# ---------------- 身份与账号多租户校验 ----------------


def _require_actor(request: Request) -> tuple[str, bool, Dict[str, Any]]:
    """Fail-closed 身份提取，未登录直接抛出 HTTP 401。"""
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


def _resolve_owned_xhs_account(
    owner_id: str,
    is_admin: bool,
    account_id: Optional[str] = None,
    *,
    required: bool = True,
) -> Optional[Any]:
    """解析当前用户有权使用的小红书托管账号（强校验归属与平台）。"""
    st = acc_mod.store()
    aid = (account_id or "").strip()
    if aid:
        try:
            acct = st.get(aid)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"账号不存在: {aid}")
        if not is_admin and str(getattr(acct, "owner_id", "") or "") != owner_id:
            raise HTTPException(status_code=403, detail=f"无权操作此账号: {aid}")
        acct_plat = normalize_platform_id(getattr(acct, "platform", "douyin"))
        if acct_plat != "xiaohongshu":
            raise HTTPException(
                status_code=400,
                detail=f"账号 {aid} 属于 {acct_plat} 平台，不能用于小红书操作",
            )
        return acct

    owned = st.list(owner_id=owner_id, is_admin=is_admin, platform="xiaohongshu")
    enabled = [a for a in owned if getattr(a, "enabled", True)]
    pool = enabled or owned
    if not pool:
        if required:
            raise HTTPException(
                status_code=400,
                detail="尚未绑定小红书托管账号，请先通过「协议扫码登录」或「导入 Cookie」添加账号",
            )
        return None
    # 优先选默认账号
    for a in pool:
        if getattr(a, "is_default", False):
            return a
    return pool[0]


def _check_user_quota(actor_user: Dict[str, Any], is_admin: bool, cost: int = 1) -> None:
    if is_admin:
        return
    uid = str(actor_user.get("id") or "").strip()
    if not uid:
        return
    ok_quota, quota_msg, _rem = user_auth.consume_user_quota(uid, cost)
    if not ok_quota:
        raise HTTPException(status_code=429, detail=quota_msg or "今日配额已用尽")


# ---------------- 请求体模型 ----------------


class ProtocolPollRequest(BaseModel):
    qr_id: str = ""
    code: str = ""
    pub_key: str = ""


class ProtocolSaveRequest(BaseModel):
    label: str = ""
    account_id: Optional[str] = None
    session: str = ""


class ProtocolAccountRequest(BaseModel):
    account_id: Optional[str] = None


class IdeasGenerateRequest(BaseModel):
    domain: str = ""
    style: str = "通用爆款"
    count: int = Field(default=6, ge=1, le=12)
    extra: str = ""


class IdeaMarkRequest(BaseModel):
    status: str = "used"


class NoteGenerateRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=200)
    style: str = "种草干货"
    audience: str = ""
    emoji_level: str = "medium"
    extra: str = ""
    ref_url: str = ""
    ref_text: str = ""
    gen_mode: str = "both"
    img_count: int = Field(default=6, ge=0, le=10)
    content_words: int = Field(default=300, ge=50, le=2000)
    model_id: str = ""


class TitleVariantsRequest(BaseModel):
    topic: str = ""
    content: str = ""
    style: str = "种草干货"
    count: int = Field(default=5, ge=3, le=8)


class ContentRewriteRequest(BaseModel):
    title: str = ""
    content: str = Field(..., min_length=1, max_length=2500)
    mode: str = "polish"


class ComplianceCheckRequest(BaseModel):
    title: str = ""
    content: str = ""
    tags: List[str] = Field(default_factory=list)


class CommentReplyAIRequest(BaseModel):
    note_title: str = ""
    comment_text: str = Field(..., min_length=1, max_length=500)
    tone: str = "真诚热情"


class DraftSaveRequest(BaseModel):
    id: Optional[str] = None
    title: str = ""
    content: str = ""
    tags: List[str] = Field(default_factory=list)
    images: List[Any] = Field(default_factory=list)
    image_prompts: List[str] = Field(default_factory=list)
    visibility: str = "仅自己可见"
    is_original: bool = True
    schedule_at: str = ""
    meta: Dict[str, Any] = Field(default_factory=dict)


class ProtocolSearchRequest(BaseModel):
    keyword: str = Field(..., min_length=1, max_length=100)
    account_id: Optional[str] = None
    page: int = Field(default=1, ge=1, le=20)
    page_size: int = Field(default=20, ge=5, le=30)
    sort: str = "general"
    note_type: int = 0


class ProtocolHomefeedRequest(BaseModel):
    category: str = "推荐"
    account_id: Optional[str] = None
    cursor_score: str = ""
    num: int = Field(default=20, ge=6, le=30)


class ProtocolPostCommentRequest(BaseModel):
    note_id: str = Field(..., min_length=6, max_length=64)
    content: str = Field(..., min_length=1, max_length=500)
    target_comment_id: str = ""
    account_id: Optional[str] = None


class NotePublishRequest(BaseModel):
    account_id: Optional[str] = None
    note_type: str = "image"  # image | video
    title: str = Field(default="", max_length=60)
    content: str = Field(default="", max_length=2500)
    images: List[str] = Field(default_factory=list)
    video: str = ""
    cover_image: str = ""
    location: str = ""
    tags: List[str] = Field(default_factory=list)
    visibility: str = "仅自己可见"
    is_original: bool = True
    schedule_at: str = ""
    force: bool = False


class UploadFileItem(BaseModel):
    filename: str = ""
    data_b64: str = ""


class MediaUploadRequest(BaseModel):
    filename: str = ""
    data_b64: str = ""
    files: List[UploadFileItem] = Field(default_factory=list)


class ImageServiceIn(BaseModel):
    id: Optional[str] = None
    name: str = "生图服务"
    protocol: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    size: str = ""
    ref_image: str = ""


class ImageGenRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=2000)
    image_service_id: str = ""
    ref_image: str = ""


def _decode_b64_payload(raw_b64: str) -> bytes:
    s = (raw_b64 or "").strip()
    if "," in s and s[:40].lower().startswith("data:"):
        s = s.split(",", 1)[1].strip()
    if not s:
        raise ValueError("上传文件内容为空")
    try:
        return base64.b64decode(s, validate=True)
    except Exception as exc:
        raise ValueError("Base64 文件编码无效") from exc


# ---------------- 1. 协议扫码登录（按租户隔离，直接加密写入 AccountStore） ----------------


@router.post("/protocol/qrcode")
async def xhs_protocol_qrcode(request: Request) -> Dict[str, Any]:
    """创建小红书协议登录二维码（返回 URL 由前端本地渲染二维码，不经第三方）。"""
    owner_id, _is_admin, _u = _require_actor(request)
    mgr = get_xhs_protocol_manager()
    try:
        sess = await mgr.get_session(owner_id=owner_id, session_key="login")
        return await sess.create_qrcode()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.post("/protocol/poll")
async def xhs_protocol_poll(
    body: ProtocolPollRequest, request: Request
) -> Dict[str, Any]:
    """轮询扫码状态（仅 codeStatus=2 为确认，真凭据保留在服务端内存）。"""
    owner_id, _is_admin, _u = _require_actor(request)
    mgr = get_xhs_protocol_manager()
    try:
        sess = await mgr.get_session(owner_id=owner_id, session_key="login")
        return await sess.poll_status(body.qr_id, body.code, body.pub_key)
    except Exception as exc:
        return {
            "ok": False,
            "confirmed": False,
            "error": f"{type(exc).__name__}: {exc}",
        }


@router.post("/protocol/save")
async def xhs_protocol_save(
    body: ProtocolSaveRequest, request: Request
) -> Dict[str, Any]:
    """验证扫码登录态 (guest=false) 并直接加密存入当前用户的 AccountStore。"""
    owner_id, is_admin, _u = _require_actor(request)
    target_acct = None
    if body.account_id:
        target_acct = _resolve_owned_xhs_account(
            owner_id, is_admin, body.account_id, required=True
        )

    mgr = get_xhs_protocol_manager()
    try:
        sess = await mgr.get_session(owner_id=owner_id, session_key="login")
        fin = await sess.finalize_login_cookies(session=body.session)
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    if not fin.get("ok"):
        return {"ok": False, "error": fin.get("error") or "无法保存登录态"}

    cookies_dict = fin.get("cookies") or {}
    xhs_uid = str(fin.get("user_id") or "")
    nickname = str(fin.get("nickname") or "")
    label = (
        (body.label or "").strip()
        or (f"小红书-{nickname}" if nickname else "")
        or (f"小红书-{xhs_uid[:8]}" if xhs_uid else "小红书扫码账号")
    )

    st = acc_mod.store()
    if target_acct is not None:
        acct = st.update(
            target_acct.account_id,
            cookies=cookies_dict,
            label=label if body.label.strip() else target_acct.label,
            uid=xhs_uid or None,
        )
        updated = True
    else:
        # 若该用户下已有同 UID 小红书账号，优先原地刷新 Cookie，避免重复堆叠
        existing_same = None
        if xhs_uid:
            for item in st.list(
                owner_id=owner_id, is_admin=is_admin, platform="xiaohongshu"
            ):
                if str((item.sign_material or {}).get("uid") or "") == xhs_uid:
                    existing_same = item
                    break
        if existing_same is not None:
            acct = st.update(
                existing_same.account_id,
                cookies=cookies_dict,
                label=label if body.label.strip() else existing_same.label,
                uid=xhs_uid,
            )
            updated = True
        else:
            acct = st.add(
                label=label,
                cookies=cookies_dict,
                note="小红书协议扫码登录",
                uid=xhs_uid or None,
                owner_id=owner_id,
                platform="xiaohongshu",
            )
            updated = False

    # 立即持久化小红书个人基本信息（昵称、UID、头像、小红书号、个人简介 desc、粉丝/关注/获赞等）
    try:
        xhs_prof: Dict[str, Any] = dict(fin.get("profile") or {}) if isinstance(fin.get("profile"), dict) else {}
        if not xhs_prof and isinstance(fin.get("user"), dict):
            xhs_prof.update(fin["user"])
        if nickname and not xhs_prof.get("nickname"):
            xhs_prof["nickname"] = nickname
        if xhs_uid and not xhs_prof.get("uid"):
            xhs_prof["uid"] = xhs_uid
        for k in ("avatar", "avatar_url", "images", "imageb", "red_id", "desc", "fans", "follows"):
            if fin.get(k) and not xhs_prof.get(k):
                xhs_prof[k] = fin.get(k)
        if xhs_prof:
            saved_p = st.update_profile(acct.account_id, xhs_prof, auto_rename_placeholder=not body.label.strip())
            if saved_p is not None:
                acct = saved_p
    except Exception:
        pass

    # 同步刷新该账号对应的协议会话缓存
    try:
        await mgr.drop_session(owner_id, f"acct:{acct.account_id}")
    except Exception:
        pass

    return {
        "ok": True,
        "updated": updated,
        "account": acct.public(),
        "cookie_count": int(fin.get("cookie_count") or len(cookies_dict)),
        "user_id": xhs_uid,
        "nickname": nickname,
        "msg": f"已{'更新' if updated else '入库'}小红书托管账号「{acct.label}」（{len(cookies_dict)} 项 Cookie，已加密存储）",
    }


@router.post("/protocol/status")
async def xhs_protocol_status(
    body: ProtocolAccountRequest, request: Request
) -> Dict[str, Any]:
    """通过小红书协议通道 (mnsv2 + XYS_) 实时检测指定托管账号或扫码会话的 ``user/me`` 登录态。"""
    owner_id, is_admin, _u = _require_actor(request)
    acct = _resolve_owned_xhs_account(
        owner_id, is_admin, body.account_id, required=False
    )
    mgr = get_xhs_protocol_manager()
    try:
        if acct is not None:
            sess = await mgr.get_session(
                owner_id=owner_id,
                session_key=f"acct:{acct.account_id}",
                cookies=dict(acct.cookies or {}),
                proxy_url=acct.get_proxy_url() if hasattr(acct, "get_proxy_url") else None,
            )
            res = await sess.get_status(include_profile=True)
            if res.get("logged_in"):
                p_payload = dict(res.get("profile") or {}) if isinstance(res.get("profile"), dict) else {}
                if not p_payload and isinstance(res.get("user"), dict):
                    p_payload = dict(res["user"])
                if p_payload:
                    try:
                        updated_a = acc_mod.store().update_profile(
                            acct.account_id, p_payload, auto_rename_placeholder=True
                        )
                        if updated_a is not None:
                            res["account"] = updated_a.public()
                    except Exception:
                        pass
            res["account_id"] = acct.account_id
            res["account_label"] = acct.label
            return res
        sess = await mgr.get_session(owner_id=owner_id, session_key="login")
        return await sess.get_status()
    except Exception as exc:
        return {"ok": False, "logged_in": False, "error": f"{type(exc).__name__}: {exc}"}


@router.post("/protocol/reset")
async def xhs_protocol_reset(request: Request) -> Dict[str, Any]:
    """重置当前租户的小红书协议扫码临时会话（不影响已加密入库的托管账号）。"""
    owner_id, _is_admin, _u = _require_actor(request)
    mgr = get_xhs_protocol_manager()
    try:
        sess = await mgr.get_session(owner_id=owner_id, session_key="login")
        return await sess.reset_session()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# ---------------- 2. 发布通道探测、协议发布与定时状态查验 ----------------


@router.get("/publish/capability")
async def xhs_publish_capability(
    request: Request, account_id: Optional[str] = None
) -> Dict[str, Any]:
    """毫秒级发布通道能力探测：向小红书申请一次图片上传凭证 (permit)。"""
    owner_id, is_admin, _u = _require_actor(request)
    acct = _resolve_owned_xhs_account(owner_id, is_admin, account_id, required=True)
    mgr = get_xhs_protocol_manager()
    try:
        sess = await mgr.get_session(
            owner_id=owner_id,
            session_key=f"acct:{acct.account_id}",
            cookies=dict(acct.cookies or {}),
            proxy_url=acct.get_proxy_url() if hasattr(acct, "get_proxy_url") else None,
        )
        res = await sess.check_publish_channel()
        res["account_id"] = acct.account_id
        res["account_label"] = acct.label
        return res
    except Exception as exc:
        return {
            "ok": False,
            "can_publish": False,
            "detail": f"探测异常：{type(exc).__name__}: {exc}",
            "error": f"{type(exc).__name__}: {exc}",
        }


@router.post("/publish")
async def xhs_publish_note(
    body: NotePublishRequest, request: Request
) -> Dict[str, Any]:
    """发布小红书图文笔记（纯协议 permit->COS->v2/note）或视频笔记（创作平台视频流），支持定时与可见性。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    acct = _resolve_owned_xhs_account(
        owner_id, is_admin, body.account_id, required=True
    )
    if not getattr(acct, "cookies", None):
        raise HTTPException(status_code=400, detail="前置条件未就绪（第 1 步）：所选小红书账号缺少登录 Cookie，请先完成协议扫码登录")
    if not (body.title.strip() or body.content.strip()):
        raise HTTPException(status_code=400, detail="前置条件未就绪（第 3 步）：标题或正文不能同时为空")

    ntype = (body.note_type or "image").strip().lower()
    if ntype not in ("image", "video"):
        raise HTTPException(status_code=400, detail="不支持的小红书笔记类型，仅支持 image / video")

    resolved_paths: List[str] = []
    clean_refs: List[str] = []
    video_path = ""
    cover_path = ""

    if ntype == "video":
        if not body.video.strip():
            raise HTTPException(status_code=400, detail="发布小红书视频笔记需要选择 1 个视频素材")
        try:
            vkind, vp = ml_mod.resolve_any_media_for_owner(owner_id, body.video.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        if vkind != "video":
            raise HTTPException(status_code=400, detail="小红书视频笔记必须选择视频素材（MP4/MOV/WebM）")
        video_path = str(vp)
        clean_refs.append(
            body.video.strip()
            if body.video.strip().startswith("/api/media_assets/")
            else f"/api/media_assets/{vp.stem}/file"
        )
        if body.cover_image.strip():
            try:
                ckind, cp = ml_mod.resolve_any_media_for_owner(owner_id, body.cover_image.strip())
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc))
            if ckind != "image":
                raise HTTPException(status_code=400, detail="视频封面必须是图片素材")
            cover_path = str(cp)
    else:
        if not body.images:
            raise HTTPException(status_code=400, detail="至少需要上传 1 张图片才能发布小红书图文笔记")
        # 严格解析为当前租户自己的图片文件（支持统一素材库 /api/media_assets/{id}/file 与历史小红书图库，防跨租户与路径穿越）
        for ref in body.images:
            try:
                kind, p = ml_mod.resolve_any_media_for_owner(owner_id, ref)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            except FileNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc))
            if kind != "image":
                raise HTTPException(status_code=400, detail="小红书图文发布仅支持图片素材，请移除视频素材")
            resolved_paths.append(str(p))
            raw_ref = str(ref or "").strip()
            if raw_ref.startswith("/api/media_assets/"):
                clean_refs.append(raw_ref)
            elif p.stem.startswith("ma_"):
                clean_refs.append(f"/api/media_assets/{p.stem}/file")
            else:
                clean_refs.append(f"/api/platforms/xiaohongshu/media/{p.name}")

    payload_hash = pg_mod.compute_payload_hash(
        "xiaohongshu",
        acct.account_id,
        ntype,
        body.title.strip(),
        body.content.strip(),
        clean_refs,
        body.schedule_at.strip(),
    )
    guard = pg_mod.acquire_publish_guard(
        owner_id,
        "xiaohongshu",
        acct.account_id,
        payload_hash,
        force=bool(body.force),
    )
    if not guard.get("ok"):
        raise HTTPException(
            status_code=409,
            detail=str(guard.get("detail") or "相同内容正在发布或近期已发布，已拦截重复提交"),
        )

    mgr = get_xhs_protocol_manager()
    via = "creator_video" if ntype == "video" else "protocol"
    guard_status = "failed"
    try:
        _check_user_quota(actor_user, is_admin, cost=1)
        try:
            sess = await mgr.get_session(
                owner_id=owner_id,
                session_key=f"acct:{acct.account_id}",
                cookies=dict(acct.cookies or {}),
                proxy_url=acct.get_proxy_url() if hasattr(acct, "get_proxy_url") else None,
            )
            if ntype == "video":
                res = await sess.publish_video_note(
                    title=body.title.strip(),
                    desc=body.content.strip(),
                    video_path=video_path,
                    cover_path=cover_path,
                    tags=[t.strip().lstrip("#") for t in body.tags if str(t).strip()],
                    visibility=body.visibility,
                    is_original=bool(body.is_original),
                    schedule_at=body.schedule_at.strip(),
                    location=body.location.strip(),
                )
            else:
                res = await sess.publish_note(
                    title=body.title.strip(),
                    desc=body.content.strip(),
                    image_paths=resolved_paths,
                    tags=[t.strip().lstrip("#") for t in body.tags if str(t).strip()],
                    visibility=body.visibility,
                    is_original=bool(body.is_original),
                    schedule_at=body.schedule_at.strip(),
                )
        except Exception as exc:
            res = {
                "ok": False,
                "need_verify": False,
                "note_id": "",
                "share_link": "",
                "detail": f"发布异常：{type(exc).__name__}: {exc}",
                "raw": "",
            }
        if res.get("ok"):
            guard_status = "published"
    finally:
        pg_mod.release_publish_guard(guard["lock_key"], status=guard_status)

    detail = str(res.get("detail") or "")
    if res.get("warn"):
        detail = f"{detail}（{res['warn']}）" if detail else str(res["warn"])

    rec = await store_mod.get_store().xhs_publish_history_add(
        owner_id,
        account_id=acct.account_id,
        title=body.title.strip(),
        content=body.content.strip(),
        tags=[t.strip().lstrip("#") for t in body.tags if str(t).strip()],
        images=clean_refs,
        visibility=body.visibility,
        is_original=bool(body.is_original),
        schedule_at=str(res.get("scheduled_at") or body.schedule_at.strip()),
        via=via,
        ok=bool(res.get("ok")),
        note_id=str(res.get("note_id") or ""),
        share_link=str(res.get("share_link") or ""),
        detail=detail,
    )

    if res.get("ok"):
        try:
            from .. import api as api_mod

            bus = api_mod._state.get("bus")
            if bus is not None and hasattr(bus, "publish"):
                bus.publish(
                    events_mod.Event.make(
                        "xhs.note.captured",
                        {
                            "note_id": str(res.get("note_id") or ""),
                            "note_type": ntype,
                            "title": body.title.strip(),
                            "tags": body.tags,
                            "source": via,
                            "owner_id": owner_id,
                            "account_id": acct.account_id,
                        },
                        source="xhs_studio",
                        account_id=acct.account_id,
                    )
                )
        except Exception:
            pass

    if res.get("ok"):
        _notify(
            owner_id,
            "success",
            "publish",
            f"小红书笔记发布成功：{body.title.strip()[:30] or '无标题'}",
            detail[:200] or f"账号 {acct.label} 已通过 {via} 发布（note_id: {res.get('note_id') or '-'}）",
            payload={"platform": "xiaohongshu", "account_id": acct.account_id, "note_id": str(res.get("note_id") or ""), "note_type": ntype, "share_link": str(res.get("share_link") or "")},
            dedup_key=f"xhs:publish:ok:{res.get('note_id') or rec.get('id', '')}",
        )
    elif res.get("need_verify"):
        _notify(
            owner_id,
            "warn",
            "risk_control",
            f"小红书发布触发风控验证：{body.title.strip()[:30] or '无标题'}",
            detail[:200] or f"账号 {acct.label} 发布小红书笔记触发验证",
            payload={"platform": "xiaohongshu", "account_id": acct.account_id, "note_type": ntype, "need_verify": True},
            dedup_key=f"xhs:publish:risk:{acct.account_id}:{rec.get('id', '')}",
        )
    else:
        _notify(
            owner_id,
            "error",
            "publish",
            f"小红书笔记发布失败：{body.title.strip()[:30] or '无标题'}",
            detail[:200] or f"账号 {acct.label} 发布小红书笔记失败",
            payload={"platform": "xiaohongshu", "account_id": acct.account_id, "note_type": ntype, "error": detail[:300]},
            dedup_key=f"xhs:publish:err:{rec.get('id', '')}",
        )

    return {
        "ok": bool(res.get("ok")),
        "via": via,
        "note_type": ntype,
        "need_verify": bool(res.get("need_verify")),
        "account_id": acct.account_id,
        "account_label": acct.label,
        "note_id": str(res.get("note_id") or ""),
        "share_link": str(res.get("share_link") or ""),
        "scheduled_at": str(res.get("scheduled_at") or ""),
        "detail": detail,
        "warn": str(res.get("warn") or ""),
        "raw": str(res.get("raw") or ""),
        "record": rec,
    }


@router.get("/publish/note_status")
async def xhs_publish_note_status(
    request: Request, note_id: str = "", account_id: Optional[str] = None
) -> Dict[str, Any]:
    """查询自己已发布/定时笔记的 ``business_binds`` 与 ``notePostTiming`` 状态。"""
    owner_id, is_admin, _u = _require_actor(request)
    acct = _resolve_owned_xhs_account(owner_id, is_admin, account_id, required=True)
    mgr = get_xhs_protocol_manager()
    try:
        sess = await mgr.get_session(
            owner_id=owner_id,
            session_key=f"acct:{acct.account_id}",
            cookies=dict(acct.cookies or {}),
            proxy_url=acct.get_proxy_url() if hasattr(acct, "get_proxy_url") else None,
        )
        res = await sess.note_status(note_id)
        res["account_id"] = acct.account_id
        return res
    except Exception as exc:
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}


@router.get("/publish/history")
def xhs_publish_history(request: Request, limit: int = 50) -> Dict[str, Any]:
    """列出当前用户本人的小红书协议发布记录。"""
    owner_id, _is_admin, _u = _require_actor(request)
    rows = store_mod.get_store().xhs_publish_history_list(owner_id, limit=limit)
    return {"ok": True, "records": rows, "total": len(rows)}


# ---------------- 3. AI 创作工坊（选题思路库 / 图文成稿 / 参考文件解析） ----------------


@router.post("/studio/ideas")
async def xhs_studio_ideas_generate(
    body: IdeasGenerateRequest, request: Request
) -> Dict[str, Any]:
    """AI 批量产出小红书选题并自动去重入库（严格按 owner_id 隔离）。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    _check_user_quota(actor_user, is_admin, cost=1)
    st = store_mod.get_store()
    existing = st.xhs_ideas_list(owner_id, limit=300)
    res = await xhs_studio.generate_ideas(
        owner_id=owner_id,
        domain=body.domain,
        style=body.style,
        count=body.count,
        extra=body.extra,
        existing_ideas=existing,
    )
    kept = res.get("ideas") or []
    if kept:
        await st.xhs_ideas_insert_many(owner_id, kept)
    total = len(st.xhs_ideas_list(owner_id, limit=500))
    return {
        "ok": True,
        "ideas": kept,
        "filtered": int(res.get("filtered") or 0),
        "total": total,
        "used_llm": bool(res.get("used_llm")),
        "model": str(res.get("model") or ""),
        "warn": str(res.get("warn") or ""),
    }


@router.get("/studio/ideas")
def xhs_studio_ideas_list(
    request: Request, status: Optional[str] = None, limit: int = 200
) -> Dict[str, Any]:
    """查询当前用户本人的小红书选题思路历史。"""
    owner_id, _is_admin, _u = _require_actor(request)
    ideas = store_mod.get_store().xhs_ideas_list(owner_id, status=status, limit=limit)
    return {"ok": True, "ideas": ideas, "total": len(ideas)}


@router.post("/studio/ideas/{idea_id}/mark")
async def xhs_studio_ideas_mark(
    idea_id: str, body: IdeaMarkRequest, request: Request
) -> Dict[str, Any]:
    """更新选题状态（仅允许操作本人创建的选题）。"""
    owner_id, _is_admin, _u = _require_actor(request)
    ok = await store_mod.get_store().xhs_ideas_mark(owner_id, idea_id, body.status)
    if not ok:
        raise HTTPException(status_code=404, detail="思路不存在或无权操作")
    return {"ok": True, "id": idea_id, "status": body.status}


@router.delete("/studio/ideas/{idea_id}")
async def xhs_studio_ideas_delete(idea_id: str, request: Request) -> Dict[str, Any]:
    """删除选题（仅允许删除本人创建的选题）。"""
    owner_id, _is_admin, _u = _require_actor(request)
    ok = await store_mod.get_store().xhs_ideas_delete(owner_id, idea_id)
    if not ok:
        raise HTTPException(status_code=404, detail="思路不存在或无权操作")
    return {"ok": True, "id": idea_id}


@router.post("/studio/generate")
async def xhs_studio_note_generate(
    body: NoteGenerateRequest, request: Request
) -> Dict[str, Any]:
    """AI 一键生成小红书笔记（标题/正文/标签/配图建议），支持参考链接或文档改写。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    _check_user_quota(actor_user, is_admin, cost=1)
    try:
        return await xhs_studio.generate_note_draft(
            owner_id=owner_id,
            topic=body.topic,
            style=body.style,
            audience=body.audience,
            emoji_level=body.emoji_level,
            extra=body.extra,
            ref_url=body.ref_url,
            ref_text=body.ref_text,
            gen_mode=body.gen_mode,
            img_count=body.img_count,
            content_words=body.content_words,
            model_id=body.model_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/studio/upload_ref")
async def xhs_studio_upload_ref(
    body: UploadFileItem, request: Request
) -> Dict[str, Any]:
    """上传参考素材文件（txt/md/csv/pdf/docx，JSON Base64）并提取纯文本。"""
    _require_actor(request)
    try:
        data = _decode_b64_payload(body.data_b64)
        text = await asyncio.to_thread(
            xhs_studio.extract_text_from_ref_bytes, body.filename or "", data
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "ok": True,
        "name": body.filename or "reference.txt",
        "text": text,
        "size": len(text.encode("utf-8", "ignore")),
    }


# ---------------- 4. 租户隔离图片上传与预览服务 ----------------


@router.post("/media/upload")
async def xhs_media_upload(
    body: MediaUploadRequest, request: Request
) -> Dict[str, Any]:
    """上传小红书配图至当前用户的租户隔离目录（JSON Base64，魔数校验，免 multipart 依赖）。"""
    owner_id, _is_admin, _u = _require_actor(request)
    batch: List[UploadFileItem] = list(body.files or [])
    if not batch and body.data_b64:
        batch = [UploadFileItem(filename=body.filename or "image.png", data_b64=body.data_b64)]
    if not batch:
        raise HTTPException(status_code=400, detail="请选择至少一张图片")
    if len(batch) > xhs_studio.MAX_IMAGE_FILES:
        raise HTTPException(
            status_code=400,
            detail=f"单次最多上传 {xhs_studio.MAX_IMAGE_FILES} 张图片",
        )
    items: List[Dict[str, Any]] = []
    for f in batch:
        try:
            data = _decode_b64_payload(f.data_b64)
            meta = await asyncio.to_thread(
                xhs_studio.save_tenant_image, owner_id, data, f.filename or ""
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        # 自动同步入全平台统一媒体素材库（跨小红书/抖音/Muse 共享）
        try:
            fn_low = (f.filename or "").lower()
            src_tag = "xhs_cover" if fn_low.startswith("xhs_cover") else "xhs_upload"
            tags = ["小红书", "文字封面"] if src_tag == "xhs_cover" else ["小红书"]
            asset = await ml_mod.save_media_asset(
                owner_id,
                data,
                f.filename or meta.get("file_id") or "xhs.png",
                tags=tags,
                source=src_tag,
                source_platform="xiaohongshu",
                meta={"xhs_file_id": meta.get("file_id", "")},
            )
            meta["asset_id"] = asset["id"]
            meta["asset_url"] = asset["url"]
        except Exception:
            pass
        items.append(meta)
    return {
        "ok": True,
        "items": items,
        "paths": [it["url"] for it in items],
    }


@router.get("/media/{file_id}")
async def xhs_media_serve(file_id: str, request: Request) -> Response:
    """仅向图片所属租户本人提供图片字节预览（严格隔离，绝不跨租户访问）。"""
    owner_id, _is_admin, _u = _require_actor(request)
    try:
        path = xhs_studio.resolve_tenant_image_path(owner_id, file_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="图片不存在或无权访问")
    data = await asyncio.to_thread(path.read_bytes)
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return Response(
        content=data,
        media_type=mime,
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/media/{file_id}")
async def xhs_media_delete(file_id: str, request: Request) -> Dict[str, Any]:
    """删除当前租户自己上传的图片。"""
    owner_id, _is_admin, _u = _require_actor(request)
    try:
        await asyncio.to_thread(xhs_studio.delete_tenant_image, owner_id, file_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="图片不存在或无权访问")
    return {"ok": True, "file_id": file_id}


# ---------------- 5. 小红书专属总览统计 & 生图服务管理 & AI 配图生成 ----------------


@router.get("/overview")
def xhs_platform_overview(request: Request) -> Dict[str, Any]:
    """返回当前租户的小红书平台概览指标（账号/选题/发布/生图服务/模型状态）。"""
    owner_id, is_admin, _u = _require_actor(request)
    st = store_mod.get_store()
    xhs_accounts = acc_mod.store().list(
        owner_id=owner_id, is_admin=is_admin, platform="xiaohongshu"
    )
    ideas = st.xhs_ideas_list(owner_id, limit=500)
    pubs = st.xhs_publish_history_list(owner_id, limit=200)
    img_svcs = st.xhs_image_services_list(owner_id, include_secret=False)
    return {
        "ok": True,
        "platform": "xiaohongshu",
        "account_count": len(xhs_accounts),
        "ideas_count": len(ideas),
        "ideas_new_count": sum(1 for x in ideas if x.get("status") == "new"),
        "publish_count": len(pubs),
        "publish_ok_count": sum(1 for x in pubs if x.get("ok")),
        "image_service_count": len(img_svcs),
        "default_image_service": img_svcs[0]["name"] if img_svcs else "",
    }


@router.get("/image_services")
def xhs_image_services_list(request: Request) -> Dict[str, Any]:
    """列出当前租户配置的小红书生图服务（API Key 仅返回脱敏掩码）。"""
    owner_id, _is_admin, _u = _require_actor(request)
    svcs = store_mod.get_store().xhs_image_services_list(owner_id, include_secret=False)
    return {"ok": True, "services": svcs, "total": len(svcs)}


@router.post("/image_services")
async def xhs_image_services_save(
    body: ImageServiceIn, request: Request
) -> Dict[str, Any]:
    """新增或编辑当前租户的生图服务（API Key 经 SecretBox 密文落库）。"""
    owner_id, _is_admin, _u = _require_actor(request)
    if body.base_url.strip():
        try:
            await asyncio.to_thread(xhs_studio.assert_safe_http_endpoint, body.base_url.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    try:
        svc = await store_mod.get_store().xhs_image_service_upsert(
            owner_id,
            service_id=body.id,
            name=body.name,
            protocol=body.protocol,
            base_url=body.base_url,
            api_key=body.api_key,
            model=body.model,
            size=body.size,
            ref_image=body.ref_image,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True, "service": svc}


@router.delete("/image_services/{service_id}")
async def xhs_image_services_delete(
    service_id: str, request: Request
) -> Dict[str, Any]:
    """删除当前租户的生图服务。"""
    owner_id, _is_admin, _u = _require_actor(request)
    ok = await store_mod.get_store().xhs_image_service_delete(owner_id, service_id)
    if not ok:
        raise HTTPException(status_code=404, detail="生图服务不存在或无权操作")
    return {"ok": True, "id": service_id}


@router.post("/image_services/{service_id}/set_default")
async def xhs_image_services_set_default(
    service_id: str, request: Request
) -> Dict[str, Any]:
    """将指定生图服务设为当前租户默认。"""
    owner_id, _is_admin, _u = _require_actor(request)
    ok = await store_mod.get_store().xhs_image_service_set_default(owner_id, service_id)
    if not ok:
        raise HTTPException(status_code=404, detail="生图服务不存在或无权操作")
    return {"ok": True, "id": service_id}


@router.post("/image_services/{service_id}/test")
async def xhs_image_services_test(
    service_id: str, request: Request
) -> Dict[str, Any]:
    """实测当前租户指定生图服务的连通性与耗时。"""
    import time as _time

    owner_id, _is_admin, _u = _require_actor(request)
    cfg = store_mod.get_store().xhs_image_service_get(
        owner_id, service_id, include_secret=True
    )
    if not cfg:
        raise HTTPException(status_code=404, detail="生图服务不存在或无权操作")
    t0 = _time.time()
    try:
        raw, _ext = await xhs_studio.generate_image_bytes(
            cfg,
            "a simple clean minimalist test image: one red circle on pure white background",
            owner_id=owner_id,
        )
        return {
            "ok": True,
            "latency_ms": int((_time.time() - t0) * 1000),
            "model": cfg.get("model", ""),
            "size_kb": max(1, len(raw) // 1024),
        }
    except Exception as exc:
        return {
            "ok": False,
            "latency_ms": int((_time.time() - t0) * 1000),
            "model": cfg.get("model", ""),
            "error": str(exc)[:300],
        }


@router.post("/studio/imggen")
async def xhs_studio_imggen(
    body: ImageGenRequest, request: Request
) -> Dict[str, Any]:
    """按配图提示词调用生图服务生成配图并自动落盘至当前用户的租户隔离图库。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    svcs = store_mod.get_store().xhs_image_services_list(owner_id, include_secret=True)
    if not svcs:
        raise HTTPException(
            status_code=400,
            detail="尚未配置生图服务，请先在「🖼 生图服务」页签添加 OpenAI / Gemini / SenseNova 生图配置",
        )
    if body.image_service_id.strip():
        cfg = next((s for s in svcs if s["id"] == body.image_service_id.strip()), None)
        if cfg is None:
            raise HTTPException(status_code=404, detail="指定的生图服务不存在或无权使用")
    else:
        cfg = svcs[0]

    _check_user_quota(actor_user, is_admin, cost=1)
    try:
        raw, ext = await xhs_studio.generate_image_bytes(
            cfg,
            body.prompt,
            owner_id=owner_id,
            override_ref_image=body.ref_image.strip(),
        )
        meta = await asyncio.to_thread(
            xhs_studio.save_tenant_image, owner_id, raw, f"ai_gen{ext}"
        )
        try:
            asset = await ml_mod.save_media_asset(
                owner_id,
                raw,
                f"xhs_ai{ext}",
                title=(body.prompt.strip()[:40] or "小红书 AI 配图"),
                tags=["小红书", "AI配图"],
                source="xhs_ai",
                source_platform="xiaohongshu",
                prompt=body.prompt.strip(),
                meta={"xhs_file_id": meta.get("file_id", ""), "model": cfg.get("model", "")},
            )
            meta["asset_id"] = asset["id"]
            meta["asset_url"] = asset["url"]
        except Exception:
            pass
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI 生图失败：{exc}")

    return {
        "ok": True,
        "item": meta,
        "service_name": cfg.get("name", ""),
        "model": cfg.get("model", ""),
    }


# ---------------- 6. 进阶创作工具（标题裂变 / 正文改写 / 违禁词体检 / 模型列表 / 草稿箱） ----------------


@router.get("/studio/models")
def xhs_studio_models(request: Request) -> Dict[str, Any]:
    """列出当前 SaaS 大模型路由中可用的已激活模型名称供创作自由选择。"""
    _require_actor(request)
    models: List[Dict[str, str]] = []
    try:
        from ..llm_router import get_router

        rt = get_router()
        reg = getattr(rt, "registry", None) or getattr(rt, "reg", None)
        if reg is not None and hasattr(reg, "list_models"):
            for m in reg.list_models():
                if not isinstance(m, dict):
                    continue
                if m.get("enabled") is False:
                    continue
                mid = str(m.get("model_id") or m.get("name") or "").strip()
                if mid:
                    models.append(
                        {
                            "id": mid,
                            "label": str(m.get("display_name") or mid),
                            "provider": str(m.get("provider_name") or m.get("provider_id") or ""),
                        }
                    )
    except Exception:
        pass
    return {"ok": True, "models": models}


@router.post("/studio/titles")
async def xhs_studio_titles(
    body: TitleVariantsRequest, request: Request
) -> Dict[str, Any]:
    """AI 爆款标题裂变器（一次产出 5 种不同点击钩子备选标题）。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    _check_user_quota(actor_user, is_admin, cost=1)
    try:
        return await xhs_studio.generate_title_variants(
            owner_id=owner_id,
            topic=body.topic,
            content=body.content,
            style=body.style,
            count=body.count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/studio/rewrite")
async def xhs_studio_rewrite(
    body: ContentRewriteRequest, request: Request
) -> Dict[str, Any]:
    """AI 正文一键润色 / 去 AI 味 / 扩写 / 精简 / 增补 Emoji / 违禁词替换。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    _check_user_quota(actor_user, is_admin, cost=1)
    try:
        return await xhs_studio.rewrite_note_content(
            owner_id=owner_id,
            content=body.content,
            mode=body.mode,
            title=body.title,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/studio/compliance")
def xhs_studio_compliance(
    body: ComplianceCheckRequest, request: Request
) -> Dict[str, Any]:
    """小红书违禁词、极限词与导流限流词实时体检（零延迟本地校验）。"""
    _require_actor(request)
    return xhs_studio.check_xhs_compliance(body.title, body.content, body.tags)


@router.post("/studio/comment_reply")
async def xhs_studio_comment_reply(
    body: CommentReplyAIRequest, request: Request
) -> Dict[str, Any]:
    """为小红书评论区生成自然真人感回复草稿。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    _check_user_quota(actor_user, is_admin, cost=1)
    try:
        return await xhs_studio.generate_comment_reply(
            owner_id=owner_id,
            note_title=body.note_title,
            comment_text=body.comment_text,
            tone=body.tone,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/studio/drafts")
def xhs_studio_drafts_list(request: Request, limit: int = 50) -> Dict[str, Any]:
    """列出当前用户本人的小红书笔记草稿箱。"""
    owner_id, _is_admin, _u = _require_actor(request)
    drafts = store_mod.get_store().xhs_drafts_list(owner_id, limit=limit)
    return {"ok": True, "drafts": drafts, "total": len(drafts)}


@router.post("/studio/drafts")
async def xhs_studio_draft_save(
    body: DraftSaveRequest, request: Request
) -> Dict[str, Any]:
    """保存或更新当前用户的小红书笔记草稿。"""
    owner_id, _is_admin, _u = _require_actor(request)
    try:
        draft = await store_mod.get_store().xhs_draft_upsert(
            owner_id,
            draft_id=body.id,
            title=body.title,
            content=body.content,
            tags=body.tags,
            images=body.images,
            image_prompts=body.image_prompts,
            visibility=body.visibility,
            is_original=body.is_original,
            schedule_at=body.schedule_at,
            meta=body.meta,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True, "draft": draft}


@router.delete("/studio/drafts/{draft_id}")
async def xhs_studio_draft_delete(draft_id: str, request: Request) -> Dict[str, Any]:
    """删除当前用户的指定笔记草稿。"""
    owner_id, _is_admin, _u = _require_actor(request)
    ok = await store_mod.get_store().xhs_draft_delete(owner_id, draft_id)
    if not ok:
        raise HTTPException(status_code=404, detail="草稿不存在或无权操作")
    return {"ok": True, "id": draft_id}


# ---------------- 7. 协议扩展能力（引擎诊断 / 官方话题 / 站内搜爆文 / 频道热点 / 评论采集与发评 / 主页笔记） ----------------


async def _get_protocol_session_for_actor(
    owner_id: str,
    is_admin: bool,
    account_id: Optional[str] = None,
    *,
    require_account: bool = False,
) -> tuple[Any, Optional[Any]]:
    acct = _resolve_owned_xhs_account(
        owner_id, is_admin, account_id, required=require_account
    )
    mgr = get_xhs_protocol_manager()
    if acct is not None:
        sess = await mgr.get_session(
            owner_id=owner_id,
            session_key=f"acct:{acct.account_id}",
            cookies=dict(acct.cookies or {}),
            proxy_url=acct.get_proxy_url() if hasattr(acct, "get_proxy_url") else None,
        )
        return sess, acct
    sess = await mgr.get_session(owner_id=owner_id, session_key="login")
    return sess, None


@router.get("/protocol/diagnostics")
async def xhs_protocol_diagnostics(
    request: Request,
    account_id: Optional[str] = None,
    probe: bool = True,
) -> Dict[str, Any]:
    """实时诊断小红书协议签名引擎状态（Playwright / mnsv2 / live_sign_ver / x-s-common 与 a1 同源）。"""
    owner_id, is_admin, _u = _require_actor(request)
    sess, acct = await _get_protocol_session_for_actor(
        owner_id, is_admin, account_id, require_account=False
    )
    try:
        diag = await sess.get_diagnostics(init_if_needed=bool(probe))
        diag["account_id"] = acct.account_id if acct is not None else ""
        diag["account_label"] = acct.label if acct is not None else ""
        return diag
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.get("/protocol/topics")
async def xhs_protocol_topics(
    request: Request,
    keyword: str = "",
    account_id: Optional[str] = None,
) -> Dict[str, Any]:
    """协议联想小红书官方真实话题（返回话题 ID 与浏览量）。"""
    owner_id, is_admin, _u = _require_actor(request)
    sess, _acct = await _get_protocol_session_for_actor(
        owner_id, is_admin, account_id, require_account=False
    )
    try:
        return await sess.search_topics(keyword)
    except Exception as exc:
        return {"ok": False, "topics": [], "error": f"{type(exc).__name__}: {exc}"}


@router.post("/protocol/search")
async def xhs_protocol_search(
    body: ProtocolSearchRequest, request: Request
) -> Dict[str, Any]:
    """协议站内搜索小红书爆款笔记。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    sess, acct = await _get_protocol_session_for_actor(
        owner_id, is_admin, body.account_id, require_account=False
    )
    _check_user_quota(actor_user, is_admin, cost=1)
    try:
        res = await sess.search_notes(
            body.keyword,
            page=body.page,
            page_size=body.page_size,
            sort=body.sort,
            note_type=body.note_type,
        )
        res["account_id"] = acct.account_id if acct is not None else ""
        return res
    except Exception as exc:
        return {"ok": False, "notes": [], "error": f"{type(exc).__name__}: {exc}"}


@router.post("/protocol/homefeed")
async def xhs_protocol_homefeed(
    body: ProtocolHomefeedRequest, request: Request
) -> Dict[str, Any]:
    """协议获取小红书频道热门发现流。"""
    owner_id, is_admin, _u = _require_actor(request)
    sess, _acct = await _get_protocol_session_for_actor(
        owner_id, is_admin, body.account_id, require_account=False
    )
    try:
        return await sess.homefeed(
            body.category, cursor_score=body.cursor_score, num=body.num
        )
    except Exception as exc:
        return {"ok": False, "notes": [], "error": f"{type(exc).__name__}: {exc}"}


@router.get("/protocol/comments")
async def xhs_protocol_comments(
    request: Request,
    note_id: str = "",
    xsec_token: str = "",
    cursor: str = "",
    account_id: Optional[str] = None,
) -> Dict[str, Any]:
    """协议采集指定笔记的评论区与子回复。"""
    owner_id, is_admin, _u = _require_actor(request)
    sess, _acct = await _get_protocol_session_for_actor(
        owner_id, is_admin, account_id, require_account=False
    )
    try:
        return await sess.get_note_comments(
            note_id, xsec_token=xsec_token, cursor=cursor
        )
    except Exception as exc:
        return {"ok": False, "comments": [], "error": f"{type(exc).__name__}: {exc}"}


@router.post("/protocol/comment")
async def xhs_protocol_post_comment(
    body: ProtocolPostCommentRequest, request: Request
) -> Dict[str, Any]:
    """协议在小红书指定笔记下发表评论或回复指定评论（严格要求所属托管账号）。"""
    owner_id, is_admin, actor_user = _require_actor(request)
    sess, acct = await _get_protocol_session_for_actor(
        owner_id, is_admin, body.account_id, require_account=True
    )
    _check_user_quota(actor_user, is_admin, cost=1)
    try:
        res = await sess.post_comment(
            body.note_id, body.content, target_comment_id=body.target_comment_id
        )
        res["account_id"] = acct.account_id if acct is not None else ""
        return res
    except Exception as exc:
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}


@router.get("/protocol/user_notes")
async def xhs_protocol_user_notes(
    request: Request,
    user_id: str = "",
    cursor: str = "",
    account_id: Optional[str] = None,
) -> Dict[str, Any]:
    """协议查询指定小红书博主或当前账号的已发布笔记列表。"""
    owner_id, is_admin, _u = _require_actor(request)
    sess, acct = await _get_protocol_session_for_actor(
        owner_id, is_admin, account_id, require_account=False
    )
    uid = (user_id or "").strip()
    if not uid and acct is not None:
        uid = str((acct.sign_material or {}).get("uid") or "")
    try:
        return await sess.get_user_notes(uid, cursor=cursor)
    except Exception as exc:
        return {"ok": False, "notes": [], "error": f"{type(exc).__name__}: {exc}"}
