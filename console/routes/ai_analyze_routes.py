"""msToken 观测与 AI 分析/定时分析路由（从 console.api 抽出）。"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter()


def _h():
    """Run-time host module lookup so monkeypatch on console.api stays effective."""
    from .. import api as _api
    return _api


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


def _safe_owner_id() -> str:
    try:
        oid, _ = _h()._tenant_scope()
        return str(oid or "")
    except Exception:
        return ""

__all__ = [
    "mstoken_status",
    "mstoken_refresh",
    "AnalyzeIn",
    "_analyzer",
    "ai_tasks",
    "ai_analyze",
    "ai_analyze_custom",
    "ai_reports",
    "ai_report",
    "ai_report_del",
    "ai_stats",
    "ai_schedule",
]

# ---------------- 任务 15: msToken 来源总览 (只给掩码信息, 不下发明文) ----------------

@router.get("/api/mstoken/status")
def mstoken_status() -> Dict[str, Any]:
    """msToken 供应链诊断: 缓存/来源/剩余有效期/node 可用性。无明文 token。"""
    from .. import mstoken
    st = mstoken.status()
    # status() 本身只有长度与时间, 再兜底确认无 token 字段
    st.pop("token", None)
    return st


@router.post("/api/mstoken/refresh")
def mstoken_refresh(request: Request = None) -> Dict[str, Any]:
    """强制刷新 msToken (node -> http 渠道), 返回结果摘要 (len/source/保质期), 不回传明文。"""
    if request is not None:
        _h()._require_admin(request)
    from .. import mstoken
    r = mstoken.get_ms_token(force=True)
    out: Dict[str, Any] = {
        "ok": bool(r.get("token")),
        "source": r.get("source"),
        "token_len": len(r["token"]) if r.get("token") else 0,
        "expires_at": r.get("expires_at"),
        "error": r.get("error"),
    }
    st = mstoken.status()
    st.pop("token", None)
    out["diag"] = st
    return out


# ---------------- P3-b: AI 分析 ----------------

class AnalyzeIn(BaseModel):
    task: str = "full"
    room_id: Optional[str] = None
    account_id: Optional[str] = None
    minutes: int = 1440
    output_format: str = "markdown"
    use_cache: bool = True
    persist: bool = True
    title: Optional[str] = None
    aweme_id: Optional[str] = None


def _analyzer():
    a = _h()._state.get("ai_analyzer")
    if a is None:
        raise HTTPException(status_code=409, detail="AI 分析器未初始化")
    return a


@router.get("/api/ai/analyze/tasks")
def ai_tasks() -> Dict[str, Any]:
    from ..ai_analyze import TASKS
    return {"tasks": list(TASKS),
            "output_formats": ["markdown", "html", "text"],
            "scheduler": (_h()._state.get("ai_scheduler").status()
                          if _h()._state.get("ai_scheduler") else None)}


@router.post("/api/ai/analyze")
async def ai_analyze(b: AnalyzeIn) -> Dict[str, Any]:
    """全量分析。返回结构化结果 + 按 output_format 渲染的成品。"""
    _h()._require_feature("ai_copywriting")
    eff_aid = _h()._account_or_409(b.account_id).account_id if b.account_id else None
    oid = _safe_owner_id()
    try:
        res = await _h()._analyzer().run(
            task=b.task, room_id=b.room_id, account_id=eff_aid,
            minutes=b.minutes, output_format=b.output_format,
            use_cache=b.use_cache, persist=b.persist, title=b.title)
    except _h().LLMCallError as e:
        _notify(oid, "error", "analytics", f"AI 复盘报告生成失败 ({b.task})", str(e)[:200], payload={"task": b.task, "room_id": b.room_id})
        raise HTTPException(status_code=503, detail=e.to_dict())
    except Exception as e:                             # noqa: BLE001
        _notify(oid, "error", "analytics", f"AI 复盘报告生成异常 ({b.task})", f"{type(e).__name__}: {e}"[:200], payload={"task": b.task})
        raise HTTPException(status_code=500,
                            detail=("%s: %s" % (type(e).__name__, e))[:300])
    _notify(oid, "success", "analytics", f"AI 复盘报告已生成 ({b.task})", f"任务 {b.task} 分析完成" + (f"（标题：{b.title}）" if b.title else ""), payload={"task": b.task, "report_id": (res or {}).get("report_id") if isinstance(res, dict) else None})
    return res


@router.post("/api/ai/analyze/custom")
async def ai_analyze_custom(body: Dict[str, Any],
                            account_id: Optional[str] = None
                            ) -> Dict[str, Any]:
    _h()._require_feature("ai_copywriting")
    """**自由 prompt 分析** —— 用户自己写分析要求, 输出自由 markdown。

    body:
      ``prompt``    必填, 分析要求 (≤4000 字)
      ``scope``     数据范围, 取 full/live/works/users/im/alerts, 默认 full
      ``room_id``   可选, 限定单个直播间
      ``aweme_id``  可选, 限定单个作品 (15~22 位数字), 进结果与报告 payload
      ``minutes``   数据窗口, 默认 1440
      ``persist``   是否落库成报告, 默认 True

    与 ``POST /api/ai/analyze`` 的区别: 那个走固定 6 种 task + JSON schema;
    这个接受任意 prompt, 结果是不受 schema 约束的文本。

    ⚠ 安全: 数据里的弹幕/评论是他人可控内容, 后端用
    ``CUSTOM_SYSTEM_PROMPT`` 的铁律约束模型, 并在响应里回
    ``injection_flags`` 让前端提示可信度。
    """
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt 不能为空")
    if len(prompt) > 4000:
        raise HTTPException(status_code=400, detail="prompt 超长 (最多 4000 字)")
    cred_fields = _h().scan_credentials(prompt)
    if cred_fields:
        raise HTTPException(status_code=400, detail={
            "error": "prompt 含凭据字段，已拒绝外发",
            "fields": list(cred_fields)})
    scope = str(body.get("scope") or "full")
    room_id = str(body.get("room_id") or "").strip() or None
    aweme_id = str(body.get("aweme_id") or "").strip() or None
    if aweme_id is not None and not re.fullmatch(r"\d{15,22}", aweme_id):
        raise HTTPException(status_code=400,
                            detail="aweme_id 格式非法 (15~22 位数字)")
    try:
        minutes = int(body.get("minutes") or 1440)
    except Exception:
        minutes = 1440
    minutes = max(1, min(minutes, 60 * 24 * 30))
    raw_aid = account_id or body.get("account_id")
    eff_aid = _h()._account_or_409(str(raw_aid)).account_id if raw_aid else None
    oid = _safe_owner_id()
    try:
        res = await _h()._analyzer().run_custom(
            prompt=prompt, scope=scope, room_id=room_id,
            account_id=eff_aid,
            minutes=minutes,
            persist=_h()._as_bool_or_400(body.get("persist"), "persist", True),
            title=body.get("title"),
            aweme_id=aweme_id)
        _notify(oid, "success", "analytics", "自定义 AI 分析报告已生成", f"范围 {scope} 分析完成" + (f"（{body.get('title')}）" if body.get("title") else ""), payload={"scope": scope, "report_id": (res or {}).get("report_id") if isinstance(res, dict) else None})
        return res
    except _h().LLMCallError as e:
        _notify(oid, "error", "analytics", "自定义 AI 分析失败", str(e)[:200], payload={"scope": scope})
        raise HTTPException(status_code=503, detail=e.to_dict())
    except Exception as e:                             # noqa: BLE001
        _notify(oid, "error", "analytics", "自定义 AI 分析异常", f"{type(e).__name__}: {e}"[:200], payload={"scope": scope})
        raise HTTPException(status_code=500,
                            detail=("%s: %s" % (type(e).__name__, e))[:300])


@router.get("/api/ai/reports")
def ai_reports(task: Optional[str] = None, limit: int = 50,
               account_id: Optional[str] = None) -> Dict[str, Any]:
    owner_id, is_admin = _h()._tenant_scope()
    if account_id:
        _h()._account_or_409(account_id)
    elif not is_admin:
        if not owner_id:
            return {"reports": []}
        owned_ids = {a.account_id for a in _h().store().list(owner_id=owner_id, is_admin=False)}
        if not owned_ids:
            return {"reports": []}
        rows = _h()._analyzer().list_reports(task, limit, None)
        return {"reports": [r for r in rows if str((r or {}).get("account_id") or "") in owned_ids]}
    return {"reports": _h()._analyzer().list_reports(task, limit, account_id)}


@router.get("/api/ai/reports/{report_id}")
def ai_report(report_id: str,
              account_id: Optional[str] = None) -> Dict[str, Any]:
    owner_id, is_admin = _h()._tenant_scope()
    if account_id:
        _h()._account_or_409(account_id)
    r = _h()._analyzer().get_report(report_id, account_id)
    if not r:
        raise HTTPException(status_code=404, detail="报告不存在")
    if not is_admin:
        owned_ids = {a.account_id for a in _h().store().list(owner_id=owner_id, is_admin=False)}
        if str(r.get("account_id") or "") not in owned_ids:
            raise HTTPException(status_code=403, detail="无权查看其他租户的报告")
    return r


@router.delete("/api/ai/reports/{report_id}")
async def ai_report_del(report_id: str,
                        account_id: Optional[str] = None) -> Dict[str, Any]:
    owner_id, is_admin = _h()._tenant_scope()
    if account_id:
        _h()._account_or_409(account_id)
    if not is_admin:
        r = _h()._analyzer().get_report(report_id, account_id)
        if not r:
            raise HTTPException(status_code=404, detail="报告不存在")
        owned_ids = {a.account_id for a in _h().store().list(owner_id=owner_id, is_admin=False)}
        if str(r.get("account_id") or "") not in owned_ids:
            raise HTTPException(status_code=403, detail="无权删除其他租户的报告")
    okk = await _h()._analyzer().delete_report(report_id, account_id)
    if not okk:
        raise HTTPException(status_code=404, detail="报告不存在")
    return {"ok": True}


@router.get("/api/ai/stats")
def ai_stats() -> Dict[str, Any]:
    owner_id, is_admin = _h()._tenant_scope()
    if not is_admin and not owner_id:
        return {"stats": {}, "scheduler": None}
    a = _h()._state.get("ai_analyzer")
    return {"stats": a.stats if a else {},
            "scheduler": (_h()._state.get("ai_scheduler").status()
                          if _h()._state.get("ai_scheduler") else None)}


@router.post("/api/ai/schedule")
async def ai_schedule(body: Dict[str, Any], request: Request = None) -> Dict[str, Any]:
    """开关定时自动分析 (可选功能, 默认关闭)。"""
    if request is not None:
        _h()._require_admin(request)
    s = _h()._state.get("ai_scheduler")
    if s is None:
        raise HTTPException(status_code=409, detail="调度器未初始化")
    if body.get("enabled") is not None:
        r = await _h()._settings().set("ai.schedule_enabled",
                                  _h()._as_bool_or_400(body.get("enabled"),
                                                  "enabled", False), by="api")
        if not r.get("ok"):
            raise HTTPException(status_code=400, detail=r.get("error"))
    await s.start() if s._cfg()["enabled"] else await s.stop()
    return s.status()

