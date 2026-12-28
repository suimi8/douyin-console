# -*- coding: utf-8 -*-
"""AI 外呼机器人 & 司机线索库域路由。"""
from __future__ import annotations

import logging
import re
from email.parser import BytesParser
from email.policy import default as _EMAIL_POLICY
from typing import Annotated, Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, BeforeValidator, Field

from ..boolq import bool_parser
from ..outbound_bot import SAMPLE_DRIVERS_CSV

router = APIRouter(prefix="/api/outbound", tags=["outbound"])
logger = logging.getLogger("console.api")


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
    """运行期取宿主模块：确保测试 monkeypatch console.api 全局名时生效。"""
    from .. import api as _api
    return _api


def _bool_parser_optional(field: str):
    """三态布尔字段的严格解析器 (ADR-B)。"""
    def _parse(value: Any) -> Optional[bool]:
        if value is None:
            return None
        return _h().as_bool(value, field, False)
    return _parse


_GROWTH_PLUGIN_ID = "growth.outbound.suite"


def _enforce_growth_plugin(owner_id: str, is_admin: bool) -> None:
    """校验 growth.outbound.suite 插件治理策略与用户装启状态（非 admin 生效）。"""
    if is_admin:
        return
    h = _h()
    st = None
    try:
        svc = h._outbound_bot()
        st = getattr(svc, "store", None)
    except Exception:
        st = None
    if st is None:
        try:
            st = h._store()
        except Exception:
            st = None
    if st is not None and callable(getattr(st, "get_plugin_policy", None)):
        pol = st.get_plugin_policy(_GROWTH_PLUGIN_ID) or {}
        if not bool(pol.get("allow_users", True)):
            raise HTTPException(
                status_code=403,
                detail="管理员已禁止普通用户使用「%s」插件能力" % _GROWTH_PLUGIN_ID,
            )
    state = getattr(h, "_state", None)
    pm = state.get("plugin_manager") if isinstance(state, dict) else None
    if pm is not None:
        rec = (
            pm.get_record(_GROWTH_PLUGIN_ID)
            if callable(getattr(pm, "get_record", None))
            else None
        )
        if rec is not None and not getattr(rec, "enabled", False):
            raise HTTPException(
                status_code=403,
                detail="插件「%s」当前未启用，请联系管理员开启" % _GROWTH_PLUGIN_ID,
            )
        if (
            rec is not None
            and st is not None
            and callable(getattr(st, "get_user_plugins", None))
        ):
            up_map = st.get_user_plugins(owner_id) or {}
            up = up_map.get(_GROWTH_PLUGIN_ID) or {}
            if not (bool(up.get("installed")) and bool(up.get("enabled"))):
                raise HTTPException(
                    status_code=403,
                    detail="请先在插件市场安装并启用「%s」插件后再使用该功能" % _GROWTH_PLUGIN_ID,
                )


def _actor(request: Request) -> tuple[str, bool]:
    """提取当前请求租户 owner_id 与管理员标识（无身份 fail-closed 401）。"""
    u = _h()._current_user(request)
    is_admin = (u.get("role") == "admin")
    owner_id = str(u.get("id") or "")
    if not owner_id and not is_admin:
        raise HTTPException(status_code=401, detail="需要登录")
    if not owner_id and is_admin:
        owner_id = "admin"
    _enforce_growth_plugin(owner_id, is_admin)
    return owner_id, is_admin


def _raise_service_err(exc: Exception) -> None:
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=404, detail=str(exc)) from None
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=403, detail=str(exc)) from None
    if isinstance(exc, RuntimeError):
        raise HTTPException(status_code=503, detail=str(exc)) from None
    raise exc


__all__ = [
    "DriverCreateIn",
    "DriverUpdateIn",
    "DriverImportIn",
    "CampaignCreateIn",
    "CampaignUpdateIn",
    "CampaignDispatchIn",
    "SimStartIn",
    "SimTurnIn",
    "SimEndIn",
    "WebhookTurnIn",
    "outbound_presets",
    "outbound_drivers_list",
    "outbound_drivers_create",
    "outbound_drivers_import",
    "outbound_drivers_import_file",
    "outbound_drivers_template_csv",
    "outbound_drivers_update",
    "outbound_drivers_delete",
    "outbound_campaigns_list",
    "outbound_campaigns_create",
    "outbound_campaigns_update",
    "outbound_campaigns_delete",
    "outbound_campaigns_dispatch",
    "outbound_sim_start",
    "outbound_sim_turn",
    "outbound_sim_end",
    "outbound_webhook_turn",
    "outbound_calls_list",
    "outbound_stats",
]


class DriverCreateIn(BaseModel):
    name: str = ""
    phone: str
    city: str = ""
    vehicle_status: str = ""
    platform: str = ""
    tags: str = ""
    notes: str = ""
    status: str = "pending"


class DriverUpdateIn(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    city: Optional[str] = None
    vehicle_status: Optional[str] = None
    platform: Optional[str] = None
    tags: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[str] = None
    wechat_added: Annotated[Optional[bool], BeforeValidator(_bool_parser_optional("wechat_added"))] = None


class DriverImportIn(BaseModel):
    csv_text: Optional[str] = None
    text: Optional[str] = None
    rows: Optional[List[Dict[str, Any]]] = None


class CampaignCreateIn(BaseModel):
    name: str
    industry: str = "ride_hailing"
    mode: str = "simulator"
    opening_template: str = ""
    reward_policy: str = ""
    wechat_hook: str = ""
    persona_prompt: str = ""
    voice_style: str = "warm_colleague"
    gateway_url: str = ""
    gateway_token: str = ""
    call_window_start: str = "09:00"
    call_window_end: str = "20:00"
    max_concurrency: int = 3
    cooldown_days: int = 3
    max_turns: int = 8


class CampaignUpdateIn(BaseModel):
    name: Optional[str] = None
    industry: Optional[str] = None
    mode: Optional[str] = None
    opening_template: Optional[str] = None
    reward_policy: Optional[str] = None
    wechat_hook: Optional[str] = None
    persona_prompt: Optional[str] = None
    voice_style: Optional[str] = None
    gateway_url: Optional[str] = None
    gateway_token: Optional[str] = None
    clear_gateway_token: Annotated[
        Optional[bool], BeforeValidator(_bool_parser_optional("clear_gateway_token"))
    ] = None
    call_window_start: Optional[str] = None
    call_window_end: Optional[str] = None
    max_concurrency: Optional[int] = None
    cooldown_days: Optional[int] = None
    max_turns: Optional[int] = None
    status: Optional[str] = None


class CampaignDispatchIn(BaseModel):
    limit: int = 20
    ignore_window: Annotated[bool, BeforeValidator(bool_parser("ignore_window", False))] = False
    dry_run: Annotated[bool, BeforeValidator(bool_parser("dry_run", False))] = False


class SimStartIn(BaseModel):
    campaign_id: str
    driver_id: Optional[int] = None
    mock_driver: Optional[Dict[str, Any]] = None


class SimTurnIn(BaseModel):
    call_id: str
    driver_text: str


class SimEndIn(BaseModel):
    call_id: str
    outcome: Optional[str] = None
    summary: Optional[str] = None


class WebhookTurnIn(BaseModel):
    call_id: str
    driver_text: str
    campaign_id: Optional[str] = None


# ------------------------------------------------------------------ 预设与模板
@router.get("/presets")
def outbound_presets(request: Request) -> Dict[str, Any]:
    _actor(request)
    return _h()._outbound_bot().presets_info()


# ------------------------------------------------------------------ 司机线索库
@router.get("/drivers")
def outbound_drivers_list(
    request: Request,
    status: Optional[str] = None,
    q: Optional[str] = None,
    city: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    return _h()._outbound_bot().list_drivers(
        owner_id, is_admin, status=status, q=q, city=city, limit=limit, offset=offset
    )


@router.post("/drivers")
async def outbound_drivers_create(b: DriverCreateIn, request: Request) -> Dict[str, Any]:
    owner_id, _ = _actor(request)
    try:
        return await _h()._outbound_bot().create_driver(owner_id, b.model_dump())
    except Exception as exc:
        _raise_service_err(exc)


@router.post("/drivers/import")
async def outbound_drivers_import(b: DriverImportIn, request: Request) -> Dict[str, Any]:
    owner_id, _ = _actor(request)
    svc = _h()._outbound_bot()
    try:
        if b.rows is not None:
            return await svc.import_drivers_rows(owner_id, b.rows)
        raw_txt = b.csv_text if b.csv_text is not None else b.text
        if raw_txt is not None:
            return await svc.import_drivers_csv(owner_id, raw_txt)
        raise ValueError("请提供 rows 或 csv_text")
    except Exception as exc:
        _raise_service_err(exc)


async def _extract_uploaded_file(request: Request) -> Tuple[str, bytes]:
    """解析上传文件（优先兼容 Starlette form，缺失 python-multipart 时纯字节无损解析 multipart）。"""
    max_bytes = 10 * 1024 * 1024
    try:
        form = await request.form()
        up = form.get("file")
        if up is not None and hasattr(up, "read"):
            raw = await up.read()
            if len(raw) > max_bytes:
                raise HTTPException(status_code=413, detail="上传文件超过 10MB 限制")
            return str(getattr(up, "filename", "") or ""), raw
    except (RuntimeError, AssertionError) as exc:
        if "python-multipart" not in str(exc):
            raise

    body = await request.body()
    if len(body) > max_bytes + 64 * 1024:
        raise HTTPException(status_code=413, detail="上传文件超过 10MB 限制")

    ct = str(request.headers.get("content-type") or "")
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', ct, re.I)
    if not m:
        raise HTTPException(status_code=400, detail="请使用 multipart/form-data 上传 file 字段")
    boundary = (m.group(1) or m.group(2) or "").encode("latin-1")
    delim = b"--" + boundary
    chunks = body.split(delim)
    fallback_file: Optional[Tuple[str, bytes]] = None
    for chunk in chunks[1:]:
        if chunk.startswith(b"--"):
            break
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        elif chunk.startswith(b"\n"):
            chunk = chunk[1:]
        sep_idx = chunk.find(b"\r\n\r\n")
        sep_len = 4
        if sep_idx < 0:
            sep_idx = chunk.find(b"\n\n")
            sep_len = 2
        if sep_idx < 0:
            continue
        hdr_bytes = chunk[:sep_idx]
        payload = chunk[sep_idx + sep_len :]
        if payload.endswith(b"\r\n"):
            payload = payload[:-2]
        elif payload.endswith(b"\n"):
            payload = payload[:-1]
        msg = BytesParser(policy=_EMAIL_POLICY).parsebytes(hdr_bytes + b"\r\n\r\n")
        field_name = msg.get_param("name", header="content-disposition")
        filename = msg.get_filename() or msg.get_param("filename", header="content-disposition") or ""
        if field_name == "file":
            if len(payload) > max_bytes:
                raise HTTPException(status_code=413, detail="上传文件超过 10MB 限制")
            return str(filename), payload
        if filename and fallback_file is None:
            fallback_file = (str(filename), payload)
    if fallback_file is not None:
        if len(fallback_file[1]) > max_bytes:
            raise HTTPException(status_code=413, detail="上传文件超过 10MB 限制")
        return fallback_file
    raise HTTPException(status_code=400, detail="未找到上传文件字段 file")


@router.post("/drivers/import_file")
async def outbound_drivers_import_file(
    request: Request,
) -> Dict[str, Any]:
    owner_id, _ = _actor(request)
    fname_raw, raw = await _extract_uploaded_file(request)
    if len(raw) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="上传文件超过 10MB 限制")
    fname = fname_raw.lower()
    svc = _h()._outbound_bot()
    try:
        if fname.endswith(".xlsx") or raw[:4] == b"PK\x03\x04":
            return await svc.import_drivers_xlsx(owner_id, raw)
        if fname.endswith((".csv", ".txt")) or not fname:
            return await svc.import_drivers_csv(owner_id, raw)
        raise ValueError("仅支持 .csv 或 .xlsx 格式文件")
    except Exception as exc:
        _raise_service_err(exc)


@router.get("/drivers/template.csv")
def outbound_drivers_template_csv(request: Request) -> StreamingResponse:
    _actor(request)
    data = ("\ufeff" + SAMPLE_DRIVERS_CSV).encode("utf-8")
    return StreamingResponse(
        iter([data]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="driver_leads_template.csv"'},
    )


@router.patch("/drivers/{driver_id}")
async def outbound_drivers_update(
    driver_id: int, b: DriverUpdateIn, request: Request
) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    patch = {k: v for k, v in b.model_dump().items() if v is not None}
    try:
        return await _h()._outbound_bot().update_driver(owner_id, is_admin, driver_id, patch)
    except Exception as exc:
        _raise_service_err(exc)


@router.delete("/drivers/{driver_id}")
async def outbound_drivers_delete(driver_id: int, request: Request) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    try:
        return await _h()._outbound_bot().delete_driver(owner_id, is_admin, driver_id)
    except Exception as exc:
        _raise_service_err(exc)


# ------------------------------------------------------------------ 外呼活动
@router.get("/campaigns")
def outbound_campaigns_list(request: Request, limit: int = 100) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    return _h()._outbound_bot().list_campaigns(owner_id, is_admin, limit=limit)


@router.post("/campaigns")
async def outbound_campaigns_create(b: CampaignCreateIn, request: Request) -> Dict[str, Any]:
    owner_id, _ = _actor(request)
    try:
        return await _h()._outbound_bot().create_campaign(owner_id, b.model_dump())
    except Exception as exc:
        _raise_service_err(exc)


@router.patch("/campaigns/{cid}")
async def outbound_campaigns_update(
    cid: str, b: CampaignUpdateIn, request: Request
) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    patch = {k: v for k, v in b.model_dump().items() if v is not None}
    try:
        return await _h()._outbound_bot().update_campaign(owner_id, is_admin, cid, patch)
    except Exception as exc:
        _raise_service_err(exc)


@router.delete("/campaigns/{cid}")
async def outbound_campaigns_delete(cid: str, request: Request) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    try:
        return await _h()._outbound_bot().delete_campaign(owner_id, is_admin, cid)
    except Exception as exc:
        _raise_service_err(exc)


@router.post("/campaigns/{cid}/dispatch")
async def outbound_campaigns_dispatch(
    cid: str,
    request: Request,
    b: Optional[CampaignDispatchIn] = None,
) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    body = b or CampaignDispatchIn()
    try:
        res = await _h()._outbound_bot().dispatch_campaign(
            owner_id,
            is_admin,
            cid,
            limit=body.limit,
            ignore_window=body.ignore_window,
            dry_run=body.dry_run,
        )
    except Exception as exc:
        _notify(
            owner_id,
            "error",
            "growth_outbound",
            "AI 外呼批量派发失败",
            "外呼活动 %s 派发异常：%s" % (cid, str(exc)[:140]),
            payload={"campaign_id": cid, "dry_run": body.dry_run, "error": str(exc)[:200]},
        )
        _raise_service_err(exc)
    if isinstance(res, dict) and not body.dry_run:
        dispatched = int(res.get("dispatched") or res.get("created") or res.get("count") or 0)
        failed = int(res.get("failed") or res.get("errors_count") or len(res.get("errors") or []) or 0)
        _notify(
            owner_id,
            "warn" if failed > 0 else "success",
            "growth_outbound",
            "AI 外呼批量派发完成（含失败）" if failed > 0 else "AI 外呼批量派发完成",
            "活动 %s：派发 %d 通，失败 %d 通" % (cid, dispatched, failed),
            payload={"campaign_id": cid, "dispatched": dispatched, "failed": failed},
        )
    return res


# ------------------------------------------------------------------ 模拟器 & Webhook
@router.post("/sim/start")
async def outbound_sim_start(b: SimStartIn, request: Request) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    try:
        return await _h()._outbound_bot().start_simulation(
            owner_id,
            b.campaign_id,
            driver_id=b.driver_id,
            mock_driver=b.mock_driver,
            is_admin=is_admin,
        )
    except Exception as exc:
        _raise_service_err(exc)


@router.post("/sim/turn")
async def outbound_sim_turn(b: SimTurnIn, request: Request) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    try:
        return await _h()._outbound_bot().handle_turn(
            owner_id, b.call_id, b.driver_text, is_admin=is_admin
        )
    except Exception as exc:
        _raise_service_err(exc)


@router.post("/sim/end")
async def outbound_sim_end(b: SimEndIn, request: Request) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    try:
        return await _h()._outbound_bot().end_call(
            owner_id,
            b.call_id,
            outcome=b.outcome,
            is_admin=is_admin,
            summary=b.summary,
        )
    except Exception as exc:
        _raise_service_err(exc)


@router.post("/webhook/turn")
async def outbound_webhook_turn(b: WebhookTurnIn, request: Request) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    try:
        return await _h()._outbound_bot().webhook_turn(
            b.call_id,
            b.driver_text,
            campaign_id=b.campaign_id,
            owner_id=owner_id,
            is_admin=is_admin,
        )
    except Exception as exc:
        _raise_service_err(exc)


# ------------------------------------------------------------------ 记录与统计
@router.get("/calls")
def outbound_calls_list(
    request: Request,
    campaign_id: Optional[str] = None,
    driver_id: Optional[int] = None,
    call_status: Optional[str] = None,
    limit: int = 100,
) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    return _h()._outbound_bot().list_calls(
        owner_id,
        is_admin,
        campaign_id=campaign_id,
        driver_id=driver_id,
        call_status=call_status,
        limit=limit,
    )


@router.get("/stats")
def outbound_stats(request: Request) -> Dict[str, Any]:
    owner_id, is_admin = _actor(request)
    return _h()._outbound_bot().stats(owner_id, is_admin)
