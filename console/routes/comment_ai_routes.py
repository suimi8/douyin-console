"""评论 AI 自动化、Web AI 助手与联网搜索路由（从 console.api 抽出）。"""
from __future__ import annotations

import re
from typing import Annotated, Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, BeforeValidator, Field
from ..boolq import as_bool

def _bool_parser_optional(field: str):
    def _parse(value: Any) -> Optional[bool]:
        return None if value is None else as_bool(value, field, False)
    return _parse

router = APIRouter()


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


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api

__all__ = [
    "CommentAIConfigIn",
    "CommentAIResolveIn",
    "_comment_ai",
    "comment_ai_status",
    "comment_ai_config",
    "CommentAIScanIn",
    "CommentAITargetToggleIn",
    "CommentAIPreviewIn",
    "CommentAIRecognizeVideoIn",
    "OtherVideoSearchIn",
    "OtherVideoPreviewBatchIn",
    "OtherVideoPublishBatchIn",
    "comment_ai_scan",
    "comment_ai_discover",
    "comment_ai_target_toggle",
    "comment_ai_recognize_video",
    "comment_ai_other_videos_search",
    "comment_ai_other_videos_preview_batch",
    "comment_ai_other_videos_publish_batch",
    "comment_ai_preview",
    "comment_ai_pending",
    "comment_ai_resolve",
    "AIPersonaIn",
    "ai_persona",
    "ai_set_persona",
    "_scoped_ai_user_key",
    "AIChatIn",
    "ai_chat",
    "ai_chat_history",
    "ai_chat_clear",
    "ai_chat_sessions",
    "websearch_api",
]

# ---------------- 评论 AI ----------------

class CommentAIConfigIn(BaseModel):
    enabled: Annotated[Optional[bool], BeforeValidator(
        _bool_parser_optional("enabled"))] = None
    auto_send: Annotated[Optional[bool], BeforeValidator(
        _bool_parser_optional("auto_send"))] = None
    dry_run: Annotated[Optional[bool], BeforeValidator(
        _bool_parser_optional("dry_run"))] = None
    persona: Optional[str] = None
    prompt: Optional[str] = None
    auto_discover: Optional[bool] = None
    targets: Optional[List[str]] = None
    scan_interval_s: Optional[int] = None
    max_works: Optional[int] = None
    comments_per_work: Optional[int] = None
    max_replies_per_run: Optional[int] = None
    max_replies_per_hour: Optional[int] = None
    max_chars: Optional[int] = None
    reply_to_replies: Optional[bool] = None
    reply_to_self: Optional[bool] = None
    require_approval: Optional[bool] = None
    public_refusal: Optional[bool] = None
    context_turns: Optional[int] = None
    min_comment_chars: Optional[int] = None
    skip_keywords: Optional[List[str]] = None


class CommentAIResolveIn(BaseModel):
    action: str = "dismiss"          # send | dismiss
    text: str = ""


def _comment_ai():
    ca = _h()._state.get("comment_ai")
    if ca is None:
        raise HTTPException(status_code=409, detail="评论 AI 未初始化")
    return ca



@router.get("/api/comment_ai/status")
def comment_ai_status(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _h()._account_or_409(account_id)
    st_data = _h()._comment_ai().status(a.account_id)
    plat = _h()._account_platform(a)
    if plat != "douyin":
        st_data = {
            **st_data,
            "platform": plat,
            "unsupported_platform": True,
            "can_publish": False,
            "gate_reason": f"当前账号为{_h()._platform_label(plat)}平台账号，抖音评论 AI 仅支持抖音账号",
        }
    return st_data


@router.patch("/api/comment_ai/config")
async def comment_ai_config(b: CommentAIConfigIn,
                            request: Request,
                            account_id: Optional[str] = None
                            ) -> Dict[str, Any]:
    # SEC-07: 修改评论 AI 全局设置必须管理员权限
    _h()._require_admin(request)
    _h()._require_feature("ai_copywriting", request=request)
    a = _h()._account_or_409(account_id)
    sg = _h()._settings()
    patch = {k: v for k, v in b.model_dump().items() if v is not None}
    if "auto_send" in patch or "dry_run" in patch:
        auto = patch.get("auto_send")
        if auto is None:
            # auto_send 与 dry_run 互为反义; dry_run 缺省按 True(只预览)兜底。
            auto = not _h()._as_bool_or_400(patch.get("dry_run"), "dry_run", True)
        auto_bool = _h()._as_bool_or_400(auto, "auto_send", False)
        # 只保留规范键 dry_run 写入（若历史库中已存有 auto_send，Settings.set
        # 会自动镜像同步），同时避免 auto_send 先落库后 dry_run 被拦截导致状态分裂。
        patch.pop("auto_send", None)
        patch["dry_run"] = not auto_bool
    changed = []
    for key, val in patch.items():
        r = await sg.set("comment_ai.%s" % key, val, by="api")
        if not r.get("ok"):
            raise HTTPException(status_code=400,
                                detail=r.get("error") or "设置失败")
        changed.append(key)
    return {"ok": True, "changed": changed,
            **_h()._comment_ai().status(a.account_id)}


class CommentAIScanIn(BaseModel):
    target: Optional[str] = None


class CommentAITargetToggleIn(BaseModel):
    enabled: bool = True
    account_id: Optional[str] = None
    desc: str = ""


class CommentAIPreviewIn(BaseModel):
    comment_text: str = ""
    aweme_desc: str = ""
    author: str = "网友"
    mode: str = "own_reply"
    topic_prompt: str = ""
    video_url: str = ""
    auto_recognize: bool = True
    persona_override: Optional[str] = None
    prompt_override: Optional[str] = None
    account_id: Optional[str] = None


class CommentAIRecognizeVideoIn(BaseModel):
    target: str
    with_vision: bool = True
    force_refresh: bool = False
    account_id: Optional[str] = None


class OtherVideoSearchIn(BaseModel):
    keyword: str
    count: int = 12
    account_id: Optional[str] = None


class OtherVideoPreviewBatchIn(BaseModel):
    videos: List[Dict[str, Any]]
    reply_mode: str = "ai_topic"
    topic_prompt: str = ""
    templates: List[str] = Field(default_factory=list)
    persona_override: str = ""
    prompt_override: str = ""
    auto_recognize: bool = True
    with_vision: bool = True
    account_id: Optional[str] = None


class OtherVideoPublishBatchIn(BaseModel):
    items: List[Dict[str, Any]]
    confirm: bool = False
    min_interval_s: float = 4.0
    max_interval_s: float = 8.0
    account_id: Optional[str] = None


@router.post("/api/comment_ai/scan")
async def comment_ai_scan(request: Request,
                          b: Optional[CommentAIScanIn] = None,
                          account_id: Optional[str] = None,
                          force: bool = True) -> Dict[str, Any]:
    _h()._require_feature("ai_copywriting", request=request)
    a = _h()._account_or_409(account_id)
    plat = _h()._account_platform(a)
    if plat != "douyin":
        return {
            "ok": False,
            "account_id": a.account_id,
            "platform": plat,
            "unsupported_platform": True,
            "error": f"当前账号为{_h()._platform_label(plat)}平台账号，抖音评论 AI 扫描仅支持抖音账号",
        }
    target_aweme_id: Optional[str] = None
    raw_target = (b.target or "").strip() if b and b.target else ""
    if raw_target:
        m = re.search(r"(\d{18,20})", raw_target)
        if m:
            target_aweme_id = m.group(1)
        elif "douyin.com" in raw_target or "iesdouyin.com" in raw_target:
            try:
                ac, _c, _a = await _h()._aw(a.account_id)
                resolved = await ac.resolve_aweme_id(raw_target)
                if resolved:
                    target_aweme_id = str(resolved)
            except Exception:
                pass
    owner_id = str(getattr(a, "owner_id", "") or "")
    try:
        res = await _h()._comment_ai().scan(
            a.account_id, manual=True, force=force, target_aweme_id=target_aweme_id
        )
    except Exception as exc:                              # noqa: BLE001
        _notify(
            owner_id,
            "error",
            "engagement",
            "评论 AI 扫描回复失败",
            "账号 %s 扫描异常：%s: %s" % (a.account_id, type(exc).__name__, str(exc)[:120]),
            payload={"account_id": a.account_id, "error": str(exc)[:200]},
        )
        raise
    if isinstance(res, dict):
        ok_flag = res.get("ok") is not False
        replied = int(res.get("replied") or res.get("sent") or 0)
        queued = int(res.get("queued") or res.get("pending") or 0)
        _notify(
            owner_id,
            "success" if ok_flag else "error",
            "engagement",
            "评论 AI 扫描完成" if ok_flag else "评论 AI 扫描异常",
            ("账号 %s 扫描完成：已回复 %d 条，待审核 %d 条" % (a.account_id, replied, queued))
            if ok_flag else str(res.get("error") or "扫描返回失败")[:160],
            payload={"account_id": a.account_id, "replied": replied, "queued": queued, "ok": ok_flag},
        )
    return res


@router.post("/api/comment_ai/discover")
async def comment_ai_discover(request: Request,
                              account_id: Optional[str] = None) -> Dict[str, Any]:
    """主动拉取并刷新当前账号自己的全部最新作品清单。"""
    _h()._require_feature("ai_copywriting", request=request)
    a = _h()._account_or_409(account_id)
    plat = _h()._account_platform(a)
    if plat != "douyin":
        return {
            "ok": False,
            "account_id": a.account_id,
            "platform": plat,
            "unsupported_platform": True,
            "discovered": 0,
            "targets": [],
            "hint": f"当前账号为{_h()._platform_label(plat)}平台账号，抖音作品自动发现仅支持抖音账号。",
        }
    ac, _c, _a = await _h()._aw(a.account_id)
    found = await _h()._comment_ai().discover(a.account_id, ac)
    return {
        "ok": True,
        "account_id": a.account_id,
        "discovered": len(found),
        "targets": _h()._store().comment_ai_targets(a.account_id),
    }


@router.post("/api/comment_ai/targets/{aweme_id}/toggle")
async def comment_ai_target_toggle(aweme_id: str,
                                   b: CommentAITargetToggleIn,
                                   request: Request) -> Dict[str, Any]:
    """为指定自己的作品开启或暂停 AI 自动回复。"""
    _h()._require_feature("ai_copywriting", request=request)
    a = _h()._account_or_409(b.account_id)
    return await _h()._comment_ai().set_target_enabled(
        a.account_id, aweme_id, bool(b.enabled), desc=b.desc
    )


@router.post("/api/comment_ai/recognize_video")
async def comment_ai_recognize_video(b: CommentAIRecognizeVideoIn,
                                     request: Request) -> Dict[str, Any]:
    """粘贴抖音视频链接/分享文案/视频ID，自动识别视频标题、标签、画面内容与热评焦点。"""
    _h()._require_feature("ai_copywriting", request=request)
    u = _h()._current_user(request)
    uid = str(u.get("id") or "")
    is_admin = (u.get("role") == "admin")
    aid = ""
    if b.account_id:
        aid = _h()._account_or_409(b.account_id).account_id
    else:
        try:
            aid = _h()._account_or_409(None).account_id
        except HTTPException as he:
            if he.status_code == 403:
                raise
            aid = ""
        except Exception:
            aid = ""
    return await _h()._comment_ai().recognize_video_target(
        aid,
        b.target,
        with_vision=bool(b.with_vision),
        force_refresh=bool(b.force_refresh),
        uid=uid,
        is_admin=is_admin,
    )


@router.post("/api/comment_ai/other_videos/search")
async def comment_ai_other_videos_search(b: OtherVideoSearchIn,
                                         request: Request) -> Dict[str, Any]:
    """独立流程「评论他人视频」：按关键词搜索他人视频列表。"""
    _h()._require_feature("ai_copywriting", request=request)
    a = _h()._account_or_409(b.account_id)
    return await _h()._comment_ai().search_other_videos(a.account_id, b.keyword, count=b.count)


@router.post("/api/comment_ai/other_videos/preview_batch")
async def comment_ai_other_videos_preview_batch(b: OtherVideoPreviewBatchIn,
                                                request: Request) -> Dict[str, Any]:
    """独立流程「评论他人视频」：批量自动识别视频内容并生成观众视角评论预览（不外发）。"""
    _h()._require_feature("ai_copywriting", request=request)
    u = _h()._current_user(request)
    uid = str(u.get("id") or "admin")
    is_admin = (u.get("role") == "admin")
    a = _h()._account_or_409(b.account_id)
    return await _h()._comment_ai().preview_other_videos_batch(
        a.account_id,
        b.videos,
        reply_mode=b.reply_mode,
        topic_prompt=b.topic_prompt,
        templates=b.templates,
        persona_override=b.persona_override,
        prompt_override=b.prompt_override,
        auto_recognize=bool(b.auto_recognize),
        with_vision=bool(b.with_vision),
        uid=uid,
        is_admin=is_admin,
    )


@router.post("/api/comment_ai/other_videos/publish_batch")
async def comment_ai_other_videos_publish_batch(b: OtherVideoPublishBatchIn,
                                                request: Request) -> Dict[str, Any]:
    """独立流程「评论他人视频」：通过写闸门安全批量发表一级公开评论。"""
    _h()._require_feature("ai_copywriting", request=request)
    a = _h()._account_or_409(b.account_id)
    owner_id = str(getattr(a, "owner_id", "") or "")
    try:
        res = await _h()._comment_ai().publish_other_videos_batch(
            a.account_id,
            b.items,
            confirm=bool(b.confirm),
            min_interval_s=b.min_interval_s,
            max_interval_s=b.max_interval_s,
        )
    except Exception as exc:                              # noqa: BLE001
        _notify(
            owner_id,
            "error",
            "engagement",
            "批量评论他人视频执行失败",
            "账号 %s 批量发评异常：%s: %s" % (a.account_id, type(exc).__name__, str(exc)[:120]),
            payload={"account_id": a.account_id, "error": str(exc)[:200]},
        )
        raise
    if isinstance(res, dict):
        sent = int(res.get("sent") or res.get("published") or res.get("ok_count") or 0)
        failed = int(res.get("failed") or res.get("failed_count") or 0)
        blocked = bool(res.get("blocked"))
        if blocked:
            lvl, title = "warn", "批量评论他人视频被安全闸门拦截"
        elif res.get("ok") is False or (failed > 0 and sent == 0):
            lvl, title = "error", "批量评论他人视频失败"
        elif failed > 0:
            lvl, title = "warn", "批量评论他人视频部分失败"
        else:
            lvl, title = "success", "批量评论他人视频完成"
        _notify(
            owner_id,
            lvl,
            "engagement",
            title,
            str(res.get("error") or ("账号 %s：成功 %d 条，失败 %d 条" % (a.account_id, sent, failed)))[:180],
            payload={"account_id": a.account_id, "sent": sent, "failed": failed, "blocked": blocked},
        )
    return res


@router.post("/api/comment_ai/preview")
async def comment_ai_preview(b: CommentAIPreviewIn,
                             request: Request) -> Dict[str, Any]:
    """试测 AI 评论生成效果（支持自动识别视频内容及「给别人视频写评论」与「回复自己作品评论」双视角，绝不对外发布）。"""
    _h()._require_feature("ai_copywriting", request=request)
    u = _h()._current_user(request)
    uid = str(u.get("id") or "admin")
    is_admin = (u.get("role") == "admin")
    a = _h()._account_or_409(b.account_id)
    return await _h()._comment_ai().preview_reply(
        a.account_id,
        b.comment_text,
        aweme_desc=b.aweme_desc,
        author=b.author or "网友",
        mode=b.mode or "own_reply",
        topic_prompt=b.topic_prompt or "",
        video_url=b.video_url or "",
        auto_recognize=bool(b.auto_recognize),
        persona_override=b.persona_override,
        prompt_override=b.prompt_override,
        uid=uid,
        is_admin=is_admin,
    )


@router.get("/api/comment_ai/pending")
def comment_ai_pending(account_id: Optional[str] = None,
                       limit: int = 100) -> Dict[str, Any]:
    a = _h()._account_or_409(account_id)
    rows = _h()._store().comment_ai_jobs(a.account_id, status="pending", limit=limit)
    return {"account_id": a.account_id, "count": len(rows), "items": rows}


@router.post("/api/comment_ai/pending/{rid}/resolve")
async def comment_ai_resolve(rid: int, b: CommentAIResolveIn) -> Dict[str, Any]:
    job = _h()._store().comment_ai_job(rid)
    if not job:
        return {"ok": False, "error": "记录不存在"}
    # 严格校验证该待审评论任务归属当前租户，禁止越权操作他人待审队列
    _h()._account_or_409(str(job.get("account_id") or ""))
    return await _h()._comment_ai().resolve(rid, b.action, b.text, by="api")


# ---------------- Web AI 助手（每用户一条会话） ----------------

class AIPersonaIn(BaseModel):
    persona: str = ""


@router.get("/api/ai/persona")
def ai_persona(request: Request = None) -> Dict[str, Any]:
    """获取机器人人设（普通用户读取个人专属人设并回退全局默认，管理员读取全局配置）。"""
    from .. import ai_safety as safety
    sg = _h()._state.get("settings")
    st = _h()._state.get("store") or (getattr(sg, "store", None) if sg is not None else None)
    global_custom = str(sg.get("ai.web_chat_persona", "") or "") if sg else ""
    u = _h()._current_user(request) if request is not None else _h().get_current_user()
    uid = str((u or {}).get("id") or "").strip()
    is_admin = ((u or {}).get("role") == "admin")
    scope = "global"
    custom = global_custom
    if not is_admin and uid:
        scope = "user"
        user_val = None
        if st is not None:
            user_val = st.get_setting(f"ai.web_chat_persona.{uid}", None)
        elif sg is not None:
            user_val = sg.get(f"ai.web_chat_persona_users.{uid}", None)
        if user_val is not None and str(user_val).strip():
            custom = str(user_val)
    summary = safety.safety_policy_summary()
    return {
        "ok": True,
        "scope": scope,
        "persona_name": safety.PERSONA_NAME,
        "default_persona": safety.DEFAULT_PERSONA,
        "custom_persona": custom,
        "current_persona": custom.strip() or safety.DEFAULT_PERSONA,
        **summary,
    }


@router.post("/api/ai/persona")
async def ai_set_persona(b: AIPersonaIn, request: Request) -> Dict[str, Any]:
    """管理员保存全局 AI 人设；普通用户仅保存个人租户专属人设，绝不覆盖全局配置。"""
    sg = _h()._state.get("settings")
    if not sg:
        raise HTTPException(status_code=500, detail="Settings 未就绪")
    u = _h()._current_user(request)
    uid = str((u or {}).get("id") or "").strip()
    is_admin = ((u or {}).get("role") == "admin")
    val = (b.persona or "").strip()
    from .. import ai_safety as safety
    if is_admin:
        await sg.set("ai.web_chat_persona", val)
        return {
            "ok": True,
            "scope": "global",
            "custom_persona": val,
            "current_persona": val or safety.DEFAULT_PERSONA,
            "message": "全局 AI 人设配置已保存并立即生效！后续对话将默认采用此设定",
        }
    if not uid:
        raise HTTPException(status_code=401, detail="请先登录账号后再自定义 AI 人设")
    st = _h()._state.get("store") or getattr(sg, "store", None)
    if st is not None:
        await st.set_setting(f"ai.web_chat_persona.{uid}", val, by=f"user:{uid}")
    else:
        await sg.set(f"ai.web_chat_persona_users.{uid}", val, by=f"user:{uid}")
    global_custom = str(sg.get("ai.web_chat_persona", "") or "")
    return {
        "ok": True,
        "scope": "user",
        "custom_persona": val,
        "current_persona": val or global_custom.strip() or safety.DEFAULT_PERSONA,
        "message": "个人 AI 人设配置已保存并立即生效！仅对当前账号生效，不影响其他用户",
    }


def _scoped_ai_user_key(request: Request, raw_key: Optional[str]) -> str:
    """计算租户隔离的 AI 会话键，杜绝不同用户之间串号/相互污染会话历史。"""
    u = _h()._current_user(request)
    uid = str(u.get("id") or "admin").strip()
    raw = (raw_key or "default").strip() or "default"
    if raw.startswith(f"{uid}:"):
        return raw
    return f"{uid}:{raw}"


class AIChatIn(BaseModel):
    message: str
    user_key: Optional[str] = None
    search: Optional[bool] = None
    reset: bool = False
    temperature: float = 0.6


@router.post("/api/ai/chat")
async def ai_chat(b: AIChatIn, request: Request) -> Dict[str, Any]:
    ca = _h()._state.get("ai_chat")
    if ca is None:
        raise HTTPException(status_code=409, detail="AI 助手未初始化")
    scoped_key = _scoped_ai_user_key(request, b.user_key)
    r = await ca.chat(scoped_key, b.message,
                      search=b.search, reset=b.reset,
                      temperature=b.temperature)
    if not r.get("ok"):
        raise HTTPException(status_code=400,
                            detail={"error": r.get("error"),
                                    "kind": r.get("kind")})
    r["client_user_key"] = b.user_key or "default"
    return r


@router.get("/api/ai/chat/history")
def ai_chat_history(request: Request,
                    user_key: Optional[str] = None,
                    limit: Optional[int] = None) -> Dict[str, Any]:
    ca = _h()._state.get("ai_chat")
    if ca is None:
        raise HTTPException(status_code=409, detail="AI 助手未初始化")
    scoped_key = _scoped_ai_user_key(request, user_key)
    res = ca.history(scoped_key, limit=limit)
    res["client_user_key"] = user_key or "default"
    return res


@router.post("/api/ai/chat/clear")
async def ai_chat_clear(request: Request, user_key: Optional[str] = None) -> Dict[str, Any]:
    ca = _h()._state.get("ai_chat")
    if ca is None:
        raise HTTPException(status_code=409, detail="AI 助手未初始化")
    scoped_key = _scoped_ai_user_key(request, user_key)
    res = await ca.clear(scoped_key)
    res["client_user_key"] = user_key or "default"
    return res


@router.get("/api/ai/chat/sessions")
def ai_chat_sessions(request: Request) -> Dict[str, Any]:
    ca = _h()._state.get("ai_chat")
    if ca is None:
        raise HTTPException(status_code=409, detail="AI 助手未初始化")
    u = _h()._current_user(request)
    uid = str(u.get("id") or "admin").strip()
    is_admin = (u.get("role") == "admin")
    data = ca.sessions()
    all_sess = data.get("sessions") or []
    if is_admin:
        return data
    prefix = f"{uid}:"
    user_sess = []
    for s in all_sess:
        uk = str(s.get("user_key") or "")
        if uk.startswith(prefix):
            sc = dict(s)
            sc["client_key"] = uk[len(prefix):]
            user_sess.append(sc)
    return {"sessions": user_sess, "stats": {"count": len(user_sess)}}


@router.get("/api/websearch")
async def websearch_api(q: str, n: int = 5) -> Dict[str, Any]:
    """DuckDuckGo 搜索（无需 API Key）。"""
    from .. import websearch as ws
    r = await ws.search_context(q, n=max(1, min(int(n or 5), 10)))
    return r

