# -*- coding: utf-8 -*-
"""多渠道告警测试与跨平台账号一键 Doctor 体检扩展路由。

接口清单
--------
* ``POST /api/alerts/test-webhook`` — 告警 Webhook 连通性测试（SSRF 校验 + 飞书/钉钉/企微/通用格式化）。
* ``POST /api/platforms/doctor`` — 非破坏性批量巡检托管账号登录态（严格租户隔离与平台视图隔离）。
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .. import accounts as acc_mod
from .. import auth as auth_mod
from ..alerting import Alerter, get_alerter
from ..platforms import get_platform_registry, normalize_platform_id

router = APIRouter(tags=["alerts-doctor-ext"])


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

_DOCTOR_STATE: Dict[str, Dict[str, Any]] = {}
_DOCTOR_CONCURRENCY = 4
_PROFILE_KEYS = (
    "nickname", "uname", "username", "avatar", "avatar_url", "face", "images",
    "uid", "mid", "user_id", "red_id", "desc", "sign", "signature",
    "fans", "follower_count", "follows", "following_count", "vip_label",
)


class TestWebhookIn(BaseModel):
    url: Optional[str] = None
    title: str = ""
    content: str = ""


class PlatformDoctorIn(BaseModel):
    platform: str = "all"
    account_ids: Optional[List[str]] = None
    timeout_s: float = 12.0


def _require_actor(request: Request) -> Tuple[str, bool]:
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


def _resolve_alerter_and_default_url() -> Tuple[Alerter, str]:
    """获取当前 Alerter 实例与已配置的默认 Webhook 地址。"""
    al = get_alerter()
    default_url = ""
    try:
        from .. import api as api_mod

        if al is None:
            al = api_mod._state.get("alerter")
        if al is not None and getattr(al, "webhook_url", None):
            default_url = str(al.webhook_url).strip()
        if not default_url:
            sg = api_mod._state.get("settings")
            if sg is None and hasattr(api_mod, "_settings"):
                try:
                    sg = api_mod._settings()
                except Exception:
                    sg = None
            if sg is not None and hasattr(sg, "get"):
                default_url = str(sg.get("alerts.webhook_url") or "").strip()
    except Exception:
        pass
    if al is None:
        al = Alerter(store=None, settings=None)  # type: ignore[arg-type]
    if not default_url and getattr(al, "webhook_url", None):
        default_url = str(al.webhook_url).strip()
    if not default_url:
        default_url = os.environ.get("DY_ALERTS_WEBHOOK_URL", "").strip()
    return al, default_url


@router.post("/api/alerts/test-webhook")
async def alerts_test_webhook(body: TestWebhookIn, request: Request) -> Dict[str, Any]:
    """测试告警 Webhook 连通性（强制登录鉴权 + netguard SSRF 校验）。"""
    owner_id, _is_admin = _require_actor(request)
    al, default_url = _resolve_alerter_and_default_url()
    target_url = (body.url or "").strip() or default_url
    res = await al.test_webhook(url=target_url, title=body.title, content=body.content)
    ok_flag = bool(res.get("ok")) if isinstance(res, dict) else False
    _notify(
        owner_id,
        "warn",
        "live",
        (body.title or "").strip() or "告警 Webhook 测试触发",
        (body.content or "").strip()
        or ("告警测试推送%s" % ("成功" if ok_flag else "失败")),
        payload={"ok": ok_flag, "has_url": bool(target_url)},
    )
    return res


def _update_doctor_state(account_id: str, status: str, checked_at: float) -> Optional[float]:
    prev = _DOCTOR_STATE.get(account_id) or {}
    if status == "healthy":
        offline_since: Optional[float] = None
    else:
        prev_off = prev.get("offline_since")
        offline_since = float(prev_off) if isinstance(prev_off, (int, float)) else checked_at
    _DOCTOR_STATE[account_id] = {
        "status": status,
        "checked_at": checked_at,
        "offline_since": offline_since,
    }
    return offline_since


def _classify_check_result(res: Any) -> Tuple[str, bool, str]:
    """把各平台 check_account 返回值归一化为 ``(status, logged_in, detail)``。"""
    if not isinstance(res, dict):
        return "error", False, "检测返回结构异常"
    has_logged_in = "logged_in" in res
    logged_in = bool(res.get("logged_in")) if has_logged_in else bool(res.get("ok"))
    detail = str(
        res.get("hint") or res.get("message") or res.get("detail") or res.get("error") or ""
    ).strip()
    if logged_in:
        return "healthy", True, detail or "登录态正常"
    low = detail.lower()
    err_signals = ("超时", "异常", "网络", "连接", "timeout", "error", "exception", "502", "503", "504")
    if res.get("error") or (res.get("ok") is False and any(s in low for s in err_signals)):
        return "error", False, detail or "登录态检测异常"
    return "expired", False, detail or "登录态已失效或未登录"


def _sync_profile_if_present(acct: Any, res: Dict[str, Any]) -> Dict[str, Any]:
    raw_p = dict(res.get("profile") or {}) if isinstance(res.get("profile"), dict) else {}
    for k in _PROFILE_KEYS:
        if k not in raw_p and res.get(k) not in (None, ""):
            raw_p[k] = res.get(k)
    if raw_p:
        try:
            updated = acc_mod.store().update_profile(
                acct.account_id, raw_p, auto_rename_placeholder=True
            )
            if updated is not None and isinstance(getattr(updated, "profile", None), dict):
                return dict(updated.profile)
        except Exception:
            pass
    return dict(getattr(acct, "profile", None) or {})


async def _check_single_account(
    acct: Any,
    pid: str,
    timeout_s: float,
    sem: asyncio.Semaphore,
) -> Dict[str, Any]:
    async with sem:
        t0 = time.monotonic()
        status, logged_in, detail = "error", False, ""
        profile = dict(getattr(acct, "profile", None) or {})
        try:
            if pid == "douyin":
                from .. import api as api_mod

                res = await asyncio.wait_for(
                    api_mod.account_login_check(acct.account_id),
                    timeout=timeout_s,
                )
            else:
                reg = get_platform_registry()
                adapter = reg.get(pid) if reg.has(pid) else None
                if adapter is None or adapter.spec.status == "planned":
                    res = {"ok": False, "logged_in": False, "error": f"平台 {pid} 暂不支持自动体检"}
                else:
                    client = adapter.build_client(acct)
                    check_fn = getattr(client, "check_account", None)
                    if not callable(check_fn):
                        res = {"ok": False, "logged_in": False, "error": f"平台 {pid} 未实现 check_account"}
                    else:
                        maybe = check_fn() if asyncio.iscoroutinefunction(check_fn) else asyncio.to_thread(check_fn)
                        res = await asyncio.wait_for(maybe, timeout=timeout_s)
            status, logged_in, detail = _classify_check_result(res)
            if logged_in and isinstance(res, dict):
                profile = _sync_profile_if_present(acct, res)
        except asyncio.TimeoutError:
            status, logged_in, detail = "error", False, f"检测超时 (>{timeout_s:.1f}s)"
        except Exception as exc:                        # noqa: BLE001
            status, logged_in, detail = "error", False, f"检测异常 ({type(exc).__name__}): {str(exc)[:140]}"

        checked_at = time.time()
        offline_since = _update_doctor_state(acct.account_id, status, checked_at)
        return {
            "account_id": acct.account_id,
            "label": getattr(acct, "label", acct.account_id),
            "platform": pid,
            "owner_id": getattr(acct, "owner_id", "admin"),
            "enabled": bool(getattr(acct, "enabled", True)),
            "status": status,
            "logged_in": logged_in,
            "checked_at": checked_at,
            "offline_since": offline_since,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "detail": detail,
            "profile": profile,
        }


@router.post("/api/platforms/doctor")
async def platforms_doctor(body: PlatformDoctorIn, request: Request) -> Dict[str, Any]:
    """非破坏性批量巡检托管账号登录态（强制租户隔离与单平台视图严格隔离）。"""
    owner_id, is_admin = _require_actor(request)
    raw_plat = (body.platform or "all").strip().lower()
    target_platform = "all" if raw_plat in ("", "all") else normalize_platform_id(raw_plat, default=raw_plat)
    per_timeout = max(1.0, min(float(body.timeout_s or 12.0), 30.0))

    st = acc_mod.store()
    accts = st.list(
        owner_id=owner_id,
        is_admin=is_admin,
        platform=None if target_platform == "all" else target_platform,
    )
    wanted = {str(x).strip() for x in (body.account_ids or []) if str(x).strip()}
    scoped: List[Tuple[Any, str]] = []
    for a in accts:
        a_owner = (getattr(a, "owner_id", "admin") or "admin").strip()
        if not is_admin and a_owner != owner_id:
            continue
        a_plat = normalize_platform_id(getattr(a, "platform", "douyin"))
        if target_platform != "all" and a_plat != target_platform:
            continue
        if wanted and a.account_id not in wanted:
            continue
        scoped.append((a, a_plat))

    sem = asyncio.Semaphore(_DOCTOR_CONCURRENCY)
    results = list(
        await asyncio.gather(
            *[_check_single_account(a, pid, per_timeout, sem) for a, pid in scoped]
        )
    )
    summary = {
        "total": len(results),
        "healthy": sum(1 for r in results if r["status"] == "healthy"),
        "expired": sum(1 for r in results if r["status"] == "expired"),
        "error": sum(1 for r in results if r["status"] == "error"),
    }
    return {
        "ok": True,
        "platform": target_platform,
        "checked_at": time.time(),
        "summary": summary,
        "accounts": results,
    }
