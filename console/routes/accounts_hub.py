"""多账号 CRUD、登录态体检、个人资料自动补全、指纹与 PC IM 会话导入路由（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Annotated, Any, Dict, List, Optional
import httpx

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, BeforeValidator, Field
from ..boolq import bool_parser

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

__all__ = [
    "AccountIn",
    "AccountPatch",
    "MatrixDispatchIn",
    "ImportIn",
    "AccountRevealIn",
    "_resolve_cookie_file",
    "_sync_default_manager",
    "_rebind_account_runtime",
    "_stop_account_runtime",
    "_mstoken_public",
    "get_matrix_summary",
    "dispatch_matrix_tasks",
    "list_accounts",
    "add_account",
    "import_account",
    "patch_account",
    "delete_account",
    "set_default_account",
    "account_tasks",
    "TaskSyncIn",
    "account_tasks_sync",
    "list_account_fingerprints",
    "FingerprintIn",
    "set_account_fingerprint",
    "account_material",
    "account_proxy_check",
    "fetch_and_save_account_profile",
    "account_refresh_profile",
    "account_login_check",
    "account_im_check",
    "_im_last_sync",
    "account_im_session_diag",
    "account_im_session_clear",
    "ImSessionImportIn",
    "_im_session_import_core",
    "account_im_session_import",
    "reveal_account",
]

# ---------------- models ----------------

class AccountIn(BaseModel):
    label: str = Field(..., description="账号备注名")
    cookies: Dict[str, str] = Field(default_factory=dict)
    note: str = ""
    uid: Optional[str] = Field(None, description="账号 UID (扫码/导入时可显式提供)")
    proxy_url: Optional[str] = None
    role_tags: Optional[List[str]] = None
    group_name: Optional[str] = "默认矩阵分组"
    daily_quota: Optional[Dict[str, int]] = None
    platform: str = Field("douyin", description="所属平台 ID (douyin/xiaohongshu/bilibili/kuaishou/...)")


class AccountPatch(BaseModel):
    label: Optional[str] = None
    cookies: Optional[Dict[str, str]] = None
    note: Optional[str] = None
    uid: Optional[str] = None
    enabled: Optional[bool] = None
    proxy_url: Optional[str] = None
    role_tags: Optional[List[str]] = None
    group_name: Optional[str] = None
    daily_quota: Optional[Dict[str, int]] = None

class MatrixDispatchIn(BaseModel):
    room_ids: List[str]
    role: str = "monitor" 


class ImportIn(BaseModel):
    label: str = "默认账号"
    cookie_file: Optional[str] = None
    note: str = ""


class AccountRevealIn(BaseModel):
    reason: str = Field("", max_length=500, description="导出用途说明(仅入审计日志)")



# ---------------- accounts ----------------

def _resolve_cookie_file(p: str) -> Path:
    """import 端点 cookie_file 路径白名单 (CRIT-04)。

    仅允许:
      1. ``console/data/imports/`` 目录内的 ``.json`` 文件;
      2. 向后兼容: 直接位于 ``console/data/`` 根目录且文件名以 ``cookie`` 开头的 ``.json`` 文件。
    严禁访问 ``plugins/``、``attested_profile/``、``accounts.json*``、
    ``im_desktop_state.json``、``mstoken.json``、``mstok_body.json``、
    ``protocol_profile.json``、``live_*.json`` 及符号链接外链。
    """
    raw_p = str(p or "").strip()
    if not raw_p or "\x00" in raw_p:
        raise ValueError("cookie_file 路径非法")
    base = Path(_h()._state.get("_data_dir") or "console/data").resolve()
    imports_dir = (base / "imports").resolve()
    cand = Path(raw_p)
    if cand.is_symlink():
        raise ValueError("cookie_file 不允许使用符号链接")
    rp = cand.resolve()
    if rp.suffix.lower() != ".json":
        raise ValueError("cookie_file 必须是 .json 文件")
    if rp.is_dir():
        raise ValueError("cookie_file 不能是目录")
    try:
        rel = rp.relative_to(base)
    except ValueError:
        raise ValueError("cookie_file 必须位于 console/data/imports/ 目录内")
    denied_dirs = {"plugins", "attested_profile", "verify_assets"}
    denied_files = {
        "accounts.json",
        "im_desktop_state.json",
        "mstoken.json",
        "mstok_body.json",
        "protocol_profile.json",
    }
    parts_lower = [part.lower() for part in rel.parts]
    fname = rp.name.lower()
    if any(seg in denied_dirs for seg in parts_lower[:-1]):
        raise ValueError("cookie_file 禁止访问受保护的内部目录")
    if (
        fname in denied_files
        or fname.startswith("accounts.json")
        or fname.startswith("live_")
    ):
        raise ValueError("cookie_file 禁止读取系统状态/凭据文件")
    in_imports = rp.is_relative_to(imports_dir)
    direct_cookie = (rp.parent == base and fname.startswith("cookie"))
    if not (in_imports or direct_cookie):
        raise ValueError("cookie_file 必须位于 console/data/imports/ 目录内")
    return rp


def _sync_default_manager() -> None:
    d = _h().store().default()
    m = _h().get_manager(d.account_id) if d is not None else None
    if m is not None:
        _h().set_manager(m)
    ms = _h().all_managers()
    _h()._state["manager"] = m or (ms[0] if ms else None)


def _rebind_account_runtime(account_id: Optional[str] = None) -> None:
    """只刷新指定账号的采集器/Hub；绝不把在采任务热切到别的账号。"""
    sup = _h()._state.get("supervisor")
    for a in _h().store().list():
        if account_id is not None and a.account_id != account_id:
            continue
        if not a.enabled:
            continue
        try:
            client, acct = _h().client_for(a.account_id)
        except Exception:
            continue
        mgr = _h().get_manager(a.account_id)
        if mgr is None:
            mgr = _h().CollectorManager(_h()._store(), _h()._settings(), sup,
                                   _h()._state.get("http"),
                                   account_id=acct.account_id)
            mgr.alerter = _h()._state.get("alerter")
        try:
            mgr.bind(client, acct)
        except Exception:
            continue
        _h().set_manager(mgr)
        limiter = None
        if sup is not None:
            try:
                limiter = sup.limiters.peek(acct.account_id)
            except Exception:
                limiter = None
        try:
            _h().LiveHub.for_account(acct.account_id).bind(
                client, acct, limiter=limiter)
        except Exception:
            pass
        # cookie 更新后，运行中的 IM WS 必须重建才会用新凭据。
        try:
            from .. import im_ws as _imws
            _imws.stop_ws_client(acct.account_id)
        except Exception:
            pass
    _sync_default_manager()


async def _stop_account_runtime(account_id: str) -> None:
    m = _h().remove_manager(account_id)
    if m is not None:
        try:
            await m.stop_all()
        except Exception:
            pass
    try:
        h = _h().LiveHub.for_account(account_id)
        await h.stop()
        h.bind(None, None)
    except Exception:
        pass
    try:
        from .. import im_ws as _imws
        _imws.stop_ws_client(account_id)
    except Exception:
        pass
    try:
        from .. import live_thumb as _thumb
        await _thumb.stop_account(account_id)
    except Exception:
        pass
    _sync_default_manager()


def _mstoken_public() -> Dict[str, Any]:
    """给 UI 的 msToken 供应总览 (只读、脱敏: 只有存在性/长度/时间, 无明文)。

    R10: msToken 由全局 mstoken.json 缓存 + 常驻 auto_refresher 轮换,
    账号自身又有 cookies 里的私有 msToken —— 两层状态一起下发, 账号卡
    才能同时显示「本账号是否带 msToken」与「全局轮换缓存还剩多久」。
    """
    from .. import mstoken
    st = mstoken.status()
    ar = st.get("auto_refresher") or {}
    return {
        "cached": st.get("cached"),
        "token_len": st.get("token_len"),
        "obtained_at": st.get("obtained_at"),
        "source": st.get("source"),
        "expires_at": st.get("expires_at"),
        "expires_in": st.get("expires_in"),
        "auto_refresher": {
            "task_alive": ar.get("task_alive"),
            "in_flight": ar.get("in_flight"),
            "next_run_in": ar.get("next_run_in"),
            "last_run_at": ar.get("last_run_at"),
            "last_ok": ar.get("last_ok"),
            "attempts": ar.get("attempts"),
            "consecutive_fail": ar.get("consecutive_fail"),
            "margin_seconds": ar.get("margin_seconds"),
        },
    }



@router.get("/api/accounts/matrix/summary")
def get_matrix_summary(request: Request) -> Dict[str, Any]:
    from ..accounts import MatrixDispatcher
    st = _h().store()
    u = _h()._current_user(request)
    is_adm = (u.get("role") == "admin")
    owner_id = "" if is_adm else (u.get("id") or "")
    disp = MatrixDispatcher(st, owner_id=owner_id, is_admin=is_adm)
    return {"ok": True, "matrix": disp.get_matrix_summary()}


@router.post("/api/accounts/matrix/dispatch")
def dispatch_matrix_tasks(body: MatrixDispatchIn, request: Request) -> Dict[str, Any]:
    from ..accounts import MatrixDispatcher
    st = _h().store()
    u = _h()._current_user(request)
    is_adm = (u.get("role") == "admin")
    owner_id = "" if is_adm else (u.get("id") or "")
    disp = MatrixDispatcher(st, owner_id=owner_id, is_admin=is_adm)
    allocation = disp.dispatch_rooms(body.room_ids, role=body.role)
    return {"ok": True, "allocation": allocation}


@router.get("/api/accounts")
def list_accounts(request: Request, platform: str = "") -> Dict[str, Any]:
    st = _h().store()
    u = _h()._current_user(request)
    is_adm = (u.get("role") == "admin")
    uid = str(u.get("id") or "").strip()
    if not is_adm and not uid:
        return {"accounts": [], "default_id": None,
                "store_path": "", "store_error": None, "mstoken": {}}
    plat = str(platform or "").strip().lower()
    plat_arg = plat if (plat and plat != "all") else None
    accts = st.list(owner_id=uid, is_admin=is_adm, platform=plat_arg)
    d = st.default(owner_id=uid, is_admin=is_adm, platform=plat_arg)
    return {"accounts": [a.public(is_default=(d is not None and a.account_id == d.account_id)) for a in accts],
            "default_id": d.account_id if d is not None else None,
            "platform": plat_arg or "all",
            "store_path": st.path if is_adm else "",
            "store_error": st.load_error if is_adm else None,
            "mstoken": _mstoken_public() if is_adm else {}}


@router.post("/api/accounts")
async def add_account(body: AccountIn, request: Request) -> Dict[str, Any]:
    """新增账号（入库后自动尝试拉取平台个人基本信息：头像、昵称、平台号、粉丝/作品数）。

    ⚠ **空 cookies 一律拒绝**。``AccountIn.cookies`` 默认是 ``{}``,
    UI 的「添加账号」弹窗如果用户没粘贴就提交, 旧代码会
    ``add(label, {})`` → 写一条**空账号**并立即 ``_save()``。
    这条空账号没有任何用处, 却会让「物料齐备」的判断失真,
    也会在后续被当成默认账号去跑采集/登录(全是 401)。

    判定口径与 :func:`auth_qr_import` 保持一致 (全为空白也算空)。
    """
    cookies = {k: v for k, v in (body.cookies or {}).items()
               if str(k).strip() and str(v).strip()}
    if not cookies:
        raise HTTPException(
            status_code=400,
            detail="cookies 不能为空 (全为空白也算空) —— 请粘贴 cookie, "
                   "或改用「从文件导入」(POST /api/accounts/import)")
    u = _h()._current_user(request)
    from ..user_auth import check_account_binding_limit
    from ..audit_log import record_audit
    from ..accounts import _STORE_LOCK
    st = _h().store()
    from ..platforms import get_platform_registry, is_valid_platform_id, normalize_platform_id
    plat = normalize_platform_id(body.platform, default="douyin")
    if not is_valid_platform_id(plat):
        raise HTTPException(status_code=400, detail=f"非法 platform: {body.platform!r}")
    if not get_platform_registry().has(plat):
        raise HTTPException(status_code=400, detail=f"未注册的平台: {plat}")
    # SEC-16: 在 _STORE_LOCK 内原子完成配额检查与账号添加，消除并发绑定竞态
    with _STORE_LOCK:
        user_accts = [a for a in st.list() if getattr(a, "owner_id", "admin") == u["id"]]
        ok, limit_msg = check_account_binding_limit(u["id"], len(user_accts))
        if not ok:
            record_audit(
                user_id=u["id"], username=u["username"], role=u.get("role", "user"),
                action_group="ACCOUNT", action_name="ACCOUNT_BIND_BLOCKED",
                target_res=body.label, status="BLOCKED", details={"reason": limit_msg}, request=request
            )
            raise HTTPException(status_code=403, detail=limit_msg)
        try:
            a = st.add(body.label, cookies, note=body.note, uid=body.uid, owner_id=u["id"], proxy_url=body.proxy_url, role_tags=body.role_tags, group_name=body.group_name or "默认矩阵分组", daily_quota=body.daily_quota, platform=plat)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    if a.platform == "douyin":
        _h()._rebind_account_runtime(a.account_id)
    # 登录后立即自动拉取一次平台个人基本信息（超时安全兜底，绝不阻塞或导致导入失败）
    try:
        await asyncio.wait_for(_h().fetch_and_save_account_profile(a.account_id), timeout=8.0)
        a = st.get(a.account_id)
    except Exception:                                       # noqa: BLE001
        pass
    record_audit(
        user_id=u["id"], username=u["username"], role=u.get("role", "user"),
        action_group="ACCOUNT", action_name="ACCOUNT_ADD",
        target_res=f"{a.label}({a.account_id})", status="SUCCESS",
        details={"uid": body.uid, "note": body.note, "platform": a.platform}, request=request
    )
    return {"account": a.public()}


@router.post("/api/accounts/import")
def import_account(body: ImportIn, request: Request) -> Dict[str, Any]:
    u = _h()._require_admin(request)
    cookie_file: Optional[str] = None
    if body.cookie_file:
        try:
            cookie_file = str(_resolve_cookie_file(body.cookie_file))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    from ..user_auth import check_account_binding_limit
    from ..audit_log import record_audit
    st = _h().store()
    user_accts = [a for a in st.list() if getattr(a, "owner_id", "admin") == u["id"]]
    ok, limit_msg = check_account_binding_limit(u["id"], len(user_accts))
    if not ok:
        record_audit(
            user_id=u["id"], username=u["username"], role=u.get("role", "user"),
            action_group="ACCOUNT", action_name="ACCOUNT_BIND_BLOCKED",
            target_res=body.label, status="BLOCKED", details={"reason": limit_msg}, request=request
        )
        raise HTTPException(status_code=403, detail=limit_msg)
    try:
        a = st.import_current(label=body.label, note=body.note, owner_id=u["id"]) \
            if not cookie_file else \
            st.import_cookie_file(body.label, cookie_file, note=body.note, owner_id=u["id"])
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    _h()._rebind_account_runtime(a.account_id)
    record_audit(
        user_id=u["id"], username=u["username"], role=u.get("role", "user"),
        action_group="ACCOUNT", action_name="ACCOUNT_IMPORT",
        target_res=f"{body.label}({a.account_id})", status="SUCCESS",
        details={"note": body.note}, request=request
    )
    return {"account": a.public()}


@router.patch("/api/accounts/{account_id}")
async def patch_account(account_id: str, body: AccountPatch, request: Request) -> Dict[str, Any]:
    _h()._verify_account_owner(account_id, request)
    try:
        a = _h().store().update(account_id, **body.model_dump(exclude_unset=True))
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if a.enabled:
        _h()._rebind_account_runtime(account_id)
    else:
        await _h()._stop_account_runtime(account_id)
    return {"account": a.public()}


@router.delete("/api/accounts/{account_id}")
async def delete_account(account_id: str, request: Request) -> Dict[str, Any]:
    _h()._verify_account_owner(account_id, request)
    u = _h()._current_user(request)
    from ..audit_log import record_audit
    try:
        _h().store().delete(account_id)
        record_audit(
            user_id=u["id"], username=u["username"], role=u.get("role", "user"),
            action_group="ACCOUNT", action_name="ACCOUNT_DELETE",
            target_res=account_id, status="SUCCESS", request=request
        )
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    await _h()._stop_account_runtime(account_id)
    return {"deleted": account_id}


@router.post("/api/accounts/{account_id}/default")
def set_default_account(account_id: str, request: Request) -> Dict[str, Any]:
    try:
        a = _h()._verify_account_owner(account_id, request)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if not a.enabled:
        raise HTTPException(status_code=409, detail="禁用账号不能设为默认")
    u = _h()._current_user(request)
    is_admin = ((u or {}).get("role") == "admin")
    uid = str((u or {}).get("id") or "").strip()
    if is_admin:
        _h().store().set_default(account_id, owner_id=uid or "admin", is_admin=True)
        _h()._rebind_account_runtime(account_id)
        _sync_default_manager()
    else:
        if not uid:
            raise HTTPException(status_code=401, detail="需要登录")
        _h().store().set_default(account_id, owner_id=uid, is_admin=False)
        _h()._rebind_account_runtime(account_id)
    return {"ok": True, "default_id": account_id,
            "account": a.public(is_default=True)}


@router.get("/api/accounts/{account_id}/tasks")
def account_tasks(account_id: str, request: Request) -> Dict[str, Any]:
    a = _h()._verify_account_owner(account_id, request)
    m = _h().get_manager(account_id)
    max_rooms = int(_h()._settings().get("scheduler.max_rooms", 20))
    collector = m.status() if m else {
        "account_id": account_id, "active_rooms": 0,
        "max_rooms": max_rooms, "rooms": []}
    from ..routes.collector_schedule import _schedule_cfg
    u = _h()._current_user(request)
    is_adm = (u.get("role") == "admin")
    return {
        "account_id": account_id,
        "default": bool(_h().store().is_default(account_id, owner_id=u.get("id"), is_admin=is_adm)),
        "enabled": bool(a.enabled),
        "running": bool(m and m.client),
        "collector": collector,
        "schedule": _schedule_cfg(account_id),
    }


class TaskSyncIn(BaseModel):
    target_account_ids: List[str] = Field(default_factory=list)
    mode: str = "merge"


@router.post("/api/accounts/{account_id}/tasks/sync")
async def account_tasks_sync(account_id: str, body: TaskSyncIn
                             ) -> Dict[str, Any]:
    """把一个账号的在采房间和追更配置同步到其它账号。"""
    if body.mode not in ("merge", "replace"):
        raise HTTPException(status_code=400, detail="mode 必须是 merge 或 replace")
    try:
        src = _h().store().get(account_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if not src.enabled:
        raise HTTPException(status_code=409, detail="源账号已禁用")
    sm = _h()._mgr(account_id)
    rooms = [
        {"room_id": rc.room_id, "lottery_id": rc.lottery_id,
         "anchor_id": rc.anchor_id, "sec_anchor_id": rc.sec_anchor_id}
        for rc in list(sm.rooms.values())
        if not rc.stop_event.is_set()
    ]
    from ..routes.collector_schedule import _schedule_cfg, _schedule_path
    schedule = _schedule_cfg(account_id)
    default_rooms = _h()._default_rooms_ids(account_id)
    targets: List[Dict[str, Any]] = []
    for tid in dict.fromkeys(body.target_account_ids or []):
        item: Dict[str, Any] = {"account_id": tid, "ok": False,
                                "added": 0, "removed": 0}
        tm = None
        snap_rooms: List[Dict[str, Any]] = []
        snap_default: List[str] = []
        snap_schedule: Dict[str, Any] = {}
        added_ids: List[str] = []
        try:
            if tid == account_id:
                raise ValueError("源账号不能作为同步目标")
            ta = _h().store().get(tid)
            if not ta.enabled:
                raise ValueError("目标账号已禁用")
            tm = _h()._mgr(tid)
            snap_rooms = [
                {"room_id": rc.room_id, "lottery_id": rc.lottery_id,
                 "anchor_id": rc.anchor_id, "sec_anchor_id": rc.sec_anchor_id}
                for rc in list(tm.rooms.values())
                if not rc.stop_event.is_set()
            ]
            snap_default = _h()._default_rooms_ids(tid)
            snap_schedule = _schedule_cfg(tid)
            if body.mode == "replace":
                item["removed"] = await tm.stop_all()
            for room in rooms:
                if room["room_id"] in tm.rooms and \
                        not tm.rooms[room["room_id"]].stop_event.is_set():
                    continue
                res = await tm.add_room(
                    room["room_id"], room["lottery_id"],
                    room["anchor_id"], room["sec_anchor_id"])
                if res.get("ok"):
                    item["added"] += 1
                    added_ids.append(room["room_id"])
                else:
                    raise ValueError("房间 %s: %s"
                                     % (room["room_id"], res.get("error")))
            sg = _h()._settings()
            r = await sg.set(_h()._default_rooms_key(tid), default_rooms, by="api")
            if not r.get("ok"):
                raise ValueError("默认房间保存失败: %s" % r.get("error"))
            for field, value in schedule.items():
                r = await sg.set(_schedule_path(tid, field), value, by="api")
                if not r.get("ok"):
                    raise ValueError("追更配置保存失败: %s" % r.get("error"))
            item["ok"] = True
        except Exception as e:                          # noqa: BLE001
            item["error"] = "%s: %s" % (type(e).__name__, e)
            if tm is not None:
                rollback_errors: List[str] = []
                try:
                    if body.mode == "replace":
                        await tm.stop_all()
                    else:
                        for rid in added_ids:
                            await tm.remove_room(rid)
                    for room in snap_rooms:
                        rc = tm.rooms.get(room["room_id"])
                        if rc is not None and not rc.stop_event.is_set():
                            continue
                        res = await tm.add_room(
                            room["room_id"], room["lottery_id"],
                            room["anchor_id"], room["sec_anchor_id"])
                        if not res.get("ok"):
                            rollback_errors.append(
                                "恢复房间 %s 失败: %s"
                                % (room["room_id"], res.get("error")))
                    sg = _h()._settings()
                    r = await sg.set(_h()._default_rooms_key(tid),
                                     snap_default, by="api")
                    if not r.get("ok"):
                        rollback_errors.append("恢复默认房间失败")
                    for field, value in snap_schedule.items():
                        r = await sg.set(_schedule_path(tid, field),
                                         value, by="api")
                        if not r.get("ok"):
                            rollback_errors.append(
                                "恢复追更配置 %s 失败" % field)
                except Exception as re:                 # noqa: BLE001
                    rollback_errors.append("%s: %s"
                                           % (type(re).__name__, re))
                item["rolled_back"] = not rollback_errors
                if rollback_errors:
                    item["rollback_errors"] = rollback_errors
        targets.append(item)
    return {"ok": bool(targets) and all(t["ok"] for t in targets),
            "source_account_id": account_id, "targets": targets,
            "rooms": len(rooms), "default_rooms": default_rooms,
            "schedule": schedule}


@router.get("/api/accounts/fingerprints")
def list_account_fingerprints(request: Request, platform: str = "") -> List[Dict[str, Any]]:
    """各账号的设备指纹绑定一览 (F1)。严格按当前租户与平台过滤，禁止泄露其他租户账号。"""
    st = _h().store()
    u = _h()._current_user(request)
    is_adm = (u.get("role") == "admin")
    uid = str(u.get("id") or "").strip()
    if not is_adm and not uid:
        return []
    plat = str(platform or "").strip().lower()
    plat_arg = plat if (plat and plat != "all") else None
    out: List[Dict[str, Any]] = []
    for a in st.list(owner_id=uid, is_admin=is_adm, platform=plat_arg):
        f = a.fingerprint or {}
        bound = bool(f.get("fp"))
        out.append({
            "account_id": a.account_id,
            "platform": getattr(a, "platform", "douyin") or "douyin",
            "label": a.label,
            "fp": str(f.get("fp") or ""),
            "verify_fp": str(f.get("verify_fp") or ""),
            "kind": str(f.get("kind") or ""),
            "updated_at": f.get("updated_at"),
            "bound": bound,
            "bordered": bound,          # 同期任务字段名别名, 等值
        })
    return out


class FingerprintIn(BaseModel):
    mode: str                        # 'random' | 'custom'
    fp: Optional[str] = None         # custom 必填; random 缺省则自动生成
    verify_fp: Optional[str] = None  # custom 必填; random 缺省取 fp


@router.post("/api/accounts/{account_id}/fingerprint")
async def set_account_fingerprint(account_id: str, b: FingerprintIn,
                                  request: Request) -> Dict[str, Any]:
    """绑定/修改账号设备指纹 (random|custom)。严格校验证账号归属。"""
    _h()._verify_account_owner(account_id, request)
    try:
        a = _h().store().set_fingerprint(account_id, b.mode,
                                    fp=b.fp, verify_fp=b.verify_fp)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    mode = ((a.fingerprint or {}).get("kind") or str(b.mode))
    try:
        await _h()._store().log_event(
            "accounts.fingerprint_set",
            {"by": "fingerprint:%s" % mode,
             "account_id": a.account_id, "label": a.label,
             "kind": mode,
             "fp_len": len(a.fingerprint.get("fp") or ""),
             "verify_fp_len": len(a.fingerprint.get("verify_fp") or "")},
            account_id=a.account_id)
    except Exception:                                       # noqa: BLE001
        pass
    try:
        if a.enabled:
            _h()._rebind_account_runtime(a.account_id)
    except Exception:                                       # noqa: BLE001
        pass
    return {"ok": True, "account_id": a.account_id,
            "fingerprint": dict(a.fingerprint)}


@router.get("/api/accounts/{account_id}/material")
def account_material(account_id: str, request: Request) -> Dict[str, Any]:
    a = _h()._verify_account_owner(account_id, request)
    return {"material": a.material_report()}


@router.post("/api/accounts/{account_id}/proxy_check")
async def account_proxy_check(account_id: str, request: Request) -> Dict[str, Any]:
    """通过该账号的专属网络隔离舱探测实际对外出口 IP，校验代理有效性与防泄露状态。"""
    a = _h()._verify_account_owner(account_id, request)

    proxy_url = a.get_proxy_url() if hasattr(a, "get_proxy_url") else (getattr(a, "proxy_url", None) or None)

    # 1. 获取宿主机真实直接出口 IP 作为对照基准
    host_ip = None
    try:
        raw_client = httpx.AsyncClient(timeout=6.0, trust_env=False)
        async with raw_client:
            res_host = await raw_client.get("https://api.ipify.org?format=json")
            if res_host.status_code == 200:
                host_ip = res_host.json().get("ip")
    except Exception:
        pass

    # 2. 通过该账号全局绑定的 DouyinHttp 穿透代理探测
    from ..http import get_http_for_account
    h = get_http_for_account(a)
    t0 = time.time()
    probe_ip = None
    err_msg = None
    try:
        await h.open()
        resp = await h.fetch("https://api.ipify.org?format=json", timeout=10.0)
        t_cost = int((time.time() - t0) * 1000)
        if resp.ok:
            probe_ip = resp.json().get("ip")
        else:
            err_msg = f"HTTP {resp.status}"
    except Exception as e:
        t_cost = int((time.time() - t0) * 1000)
        err_msg = f"{type(e).__name__}: {e}"

    # 3. 研判隔离状态
    if proxy_url:
        if probe_ip and probe_ip != host_ip:
            verdict = "ISOLATED_OK"
            desc = "独立代理生效中，出口 IP 与宿主机已彻底隔离 (零泄漏)"
        elif probe_ip and probe_ip == host_ip:
            verdict = "LEAK_DETECTED"
            desc = "严重告警：探测到的出口 IP 与宿主机真实 IP 一致，代理未生效或发生穿透泄漏！"
        else:
            verdict = "PROXY_FAILED"
            desc = f"代理连接失败: {err_msg}"
    else:
        verdict = "DIRECT_LOCAL"
        desc = "当前账号未配置独立代理，已按预期采用本机直连"

    u = _h()._current_user(request)
    is_admin = (u.get("role") == "admin")
    exposed_host_ip = host_ip if is_admin else None
    exposed_egress_ip = (
        (probe_ip or host_ip)
        if is_admin
        else (probe_ip if (proxy_url and probe_ip and probe_ip != host_ip) else None)
    )

    return {
        "ok": True,
        "account_id": account_id,
        "label": a.label,
        "configured_proxy": proxy_url,
        "has_proxy": bool(proxy_url),
        "egress_ip": exposed_egress_ip,
        "host_ip": exposed_host_ip,
        "latency_ms": t_cost if probe_ip else None,
        "verdict": verdict,
        "description": desc,
        "error": err_msg,
    }


async def fetch_and_save_account_profile(account_id: str) -> Dict[str, Any]:
    """统一多平台抓取并持久化托管账号的个人基本信息（头像、昵称、平台号、简介、粉丝/作品数）。"""
    st = _h().store()
    a = st.get(account_id)
    plat = str(getattr(a, "platform", "douyin") or "douyin").strip().lower() or "douyin"
    if plat == "douyin":
        ac, _c, acct = await _h()._aw(account_id)
        r = await ac.self_profile()
        sc = r.get("status_code")
        prof = r.get("profile") or {}
        ok = bool(r.get("ok")) and sc in (0, None) and isinstance(prof, dict) and bool(prof)
        if ok:
            updated = st.update_profile(acct.account_id, prof, auto_rename_placeholder=True)
            return {
                "ok": True,
                "account_id": acct.account_id,
                "platform": "douyin",
                "profile": (updated.profile if updated else prof),
                "account": (updated.public() if updated else acct.public()),
            }
        return {
            "ok": False,
            "account_id": acct.account_id,
            "platform": "douyin",
            "status_code": sc,
            "error": r.get("status_msg") or r.get("hint") or "未能获取抖音个人资料",
            "profile": acct.profile or {},
        }

    # 小红书优先走 XYS_ + mnsv2 签名协议通道，完整拉取 user/me + user/otherinfo（含个人简介 desc / 粉丝 / 关注 / 获赞）
    if plat == "xiaohongshu":
        try:
            from ..platforms.xhs_protocol import get_xhs_protocol_manager
            mgr = get_xhs_protocol_manager()
            owner_id = str(getattr(a, "owner_id", "admin") or "admin")
            sess = await mgr.get_session(
                owner_id=owner_id,
                session_key=f"acct:{a.account_id}",
                cookies=dict(a.cookies or {}),
                proxy_url=a.get_proxy_url() if hasattr(a, "get_proxy_url") else None,
            )
            st_res = await sess.get_status(include_profile=True)
            if st_res.get("logged_in"):
                raw_p = dict(st_res.get("profile") or {}) if isinstance(st_res.get("profile"), dict) else {}
                if not raw_p and isinstance(st_res.get("user"), dict):
                    raw_p = dict(st_res["user"])
                if raw_p:
                    updated = st.update_profile(a.account_id, raw_p, auto_rename_placeholder=True)
                    return {
                        "ok": True,
                        "account_id": a.account_id,
                        "platform": "xiaohongshu",
                        "profile": (updated.profile if updated else raw_p),
                        "account": (updated.public() if updated else a.public()),
                    }
        except Exception:                                   # noqa: BLE001
            pass

    # 非抖音平台（及小红书协议通道不可用时的轻量兜底）：通过平台适配器 check_account 拉取昵称/头像/简介/UID/粉丝等基本信息
    from ..platforms import get_platform_registry
    reg = get_platform_registry()
    adapter = reg.get(plat) if reg.has(plat) else None
    if adapter is None or adapter.spec.status == "planned":
        return {
            "ok": False,
            "account_id": a.account_id,
            "platform": plat,
            "error": "该平台暂未启用在线资料抓取",
            "profile": a.profile or {},
        }
    client = adapter.build_client(a)
    check_fn = getattr(client, "check_account", None)
    if not callable(check_fn):
        return {
            "ok": False,
            "account_id": a.account_id,
            "platform": plat,
            "error": "该平台客户端未提供资料查询接口",
            "profile": a.profile or {},
        }
    res = await asyncio.to_thread(check_fn)
    if isinstance(res, dict) and (res.get("logged_in") or res.get("ok")):
        raw_p = dict(res.get("profile") or {}) if isinstance(res.get("profile"), dict) else {}
        for k in ("nickname", "uname", "username", "avatar", "avatar_url", "face", "images", "uid", "mid", "user_id", "red_id", "desc", "sign", "signature", "fans", "follower_count", "follows", "following_count", "vip_label"):
            if k not in raw_p and res.get(k) is not None and res.get(k) != "":
                raw_p[k] = res.get(k)
        updated = st.update_profile(a.account_id, raw_p, auto_rename_placeholder=True) if raw_p else a
        return {
            "ok": True,
            "account_id": a.account_id,
            "platform": plat,
            "profile": (updated.profile if updated else {}),
            "account": (updated.public() if updated else a.public()),
        }
    return {
        "ok": False,
        "account_id": a.account_id,
        "platform": plat,
        "error": (res.get("message") or res.get("error") or "登录态无效或已过期") if isinstance(res, dict) else "抓取失败",
        "profile": a.profile or {},
    }


@router.post("/api/accounts/{account_id}/refresh_profile")
async def account_refresh_profile(account_id: str, request: Request) -> Dict[str, Any]:
    """手动/自动刷新指定托管账号的平台个人基本信息并持久化。"""
    _h()._verify_account_owner(account_id, request)
    try:
        return await _h().fetch_and_save_account_profile(account_id)
    except Exception as e:                                   # noqa: BLE001
        return {
            "ok": False,
            "account_id": account_id,
            "error": f"{type(e).__name__}: {str(e)[:160]}",
        }


@router.get("/api/accounts/{account_id}/login_check")
async def account_login_check(account_id: str) -> Dict[str, Any]:
    """实测该账号的**网页登录态**，并在有效时同步落库个人基本信息（头像/昵称/抖音号/粉丝数）。

    返回值: ``{ok, status_code, degraded, hint, uid, nickname, profile, account}``。
    """
    peeked = _h()._peek_account(account_id)
    plat = _h()._account_platform(peeked)
    if plat != "douyin":
        res = await _h().fetch_and_save_account_profile(peeked.account_id)
        prof = res.get("profile") if isinstance(res.get("profile"), dict) else {}
        ok = bool(res.get("ok"))
        if not ok:
            _notify(
                str(getattr(peeked, "owner_id", "") or ""), "warn", "account_system",
                f"托管账号登录态已失效 ({peeked.label or peeked.account_id})",
                str(res.get("error") or f"{_h()._platform_label(plat)}账号 Cookie 无效或已过期，请重新扫码登录")[:200],
                payload={"account_id": peeked.account_id, "platform": plat},
                dedup_key=f"acct_expired:{peeked.account_id}",
            )
        return {
            "account_id": peeked.account_id,
            "platform": plat,
            "ok": ok,
            "status_code": 0 if ok else None,
            "degraded": not ok,
            "uid": str(prof.get("uid") or prof.get("user_id") or prof.get("red_id") or ""),
            "nickname": str(prof.get("nickname") or peeked.label or ""),
            "profile": prof,
            "account": res.get("account") or peeked.public(),
            "status_msg": "" if ok else str(res.get("error") or ""),
            "hint": "" if ok else str(res.get("error") or f"{_h()._platform_label(plat)}账号登录态无效或已过期，请重新扫码登录"),
        }
    ac, _c, a = await _h()._aw(peeked.account_id)
    try:
        r = await ac.self_profile()
    except Exception as e:                                   # noqa: BLE001
        return {"account_id": a.account_id, "ok": False, "status_code": None,
                "degraded": True, "uid": "", "nickname": "",
                "error": "%s: %s" % (type(e).__name__, str(e)[:120]),
                "hint": "登录态探测请求失败，请检查网络/代理后重试"}
    sc = r.get("status_code")
    prof = r.get("profile") or {}
    ok = bool(r.get("ok")) and sc in (0, None)
    updated_acct = None
    if ok and isinstance(prof, dict) and prof:
        try:
            updated_acct = _h().store().update_profile(a.account_id, prof, auto_rename_placeholder=True)
        except Exception:                                   # noqa: BLE001
            updated_acct = None
    hint = ""
    if not ok:
        hint = ("账号网页登录态已失效 (status_code=%s)。请到「账号」页重新扫码登录; "
                "小黄车/关注列表/私信/我的内容等依赖登录的能力都会失败。"
                % sc)
        _notify(
            str(getattr(a, "owner_id", "") or ""), "warn", "account_system",
            f"抖音账号登录态已失效 ({a.label or a.account_id})",
            hint[:200],
            payload={"account_id": a.account_id, "platform": "douyin", "status_code": sc},
            dedup_key=f"acct_expired:{a.account_id}",
        )
    return {"account_id": a.account_id, "ok": ok, "status_code": sc,
            "degraded": bool(r.get("degraded")) or not ok,
            "uid": str(prof.get("uid") or ""),
            "nickname": str(prof.get("nickname") or ""),
            "profile": (updated_acct.profile if updated_acct else prof),
            "account": (updated_acct.public() if updated_acct else a.public()),
            "status_msg": r.get("status_msg") or "",
            "hint": hint}


@router.post("/api/accounts/{account_id}/im_check")
async def account_im_check(account_id: str, request: Request) -> Dict[str, Any]:
    """用一次只读 get_list 验证该账号是否能被 IM HTTP 接受。

    用于 PC 扫码/导入 Cookie 后自检，不发送任何消息。
    """
    _h()._verify_account_owner(account_id, request)
    try:
        aid, client = _h()._im_clients(account_id)
        async with client:
            r = await client.conversations(limit=1)
        return {"ok": True, "account_id": aid,
                "count": int(r.get("count") or 0),
                "hint": "IM HTTP 会话可用"}
    except Exception as e:                                  # noqa: BLE001
        msg = "%s: %s" % (type(e).__name__, e)
        return {"ok": False, "account_id": account_id, "error": msg,
                "hint": ("IM HTTP 仍拒绝该会话。Web 扫码会话通常不可用；"
                         "请用 PC 会话扫码或导入 PC 客户端 Cookie。")}


def _im_last_sync(account_id: str) -> Dict[str, Any]:
    """该账号最近一次**成功** IM 同步 (im.sync 事件只在成功路径写)。"""
    row = _h()._store().query_one(
        "SELECT ts, payload FROM event_log WHERE topic='im.sync'"
        " AND account_id=? ORDER BY ts DESC LIMIT 1", (account_id,))
    if not row:
        return {"ts": None, "conversations": None, "messages": None}
    try:
        p = json.loads(row.get("payload") or "{}")
    except Exception:                                       # noqa: BLE001
        p = {}
    return {"ts": row.get("ts"),
            "conversations": p.get("conversations"),
            "messages": p.get("messages")}


def _effective_request(request: Optional[Request]) -> Any:
    """兼容离线单测无参直调；真实 HTTP 请求或已设 ContextVar 时严格走原鉴权上下文。"""
    if request is not None:
        return request
    from types import SimpleNamespace
    from ..auth import current_user_var, in_http_request_var
    if in_http_request_var.get() or current_user_var.get() is not None:
        return SimpleNamespace(state=SimpleNamespace(user=current_user_var.get()))
    return SimpleNamespace(
        state=SimpleNamespace(user={"id": "admin", "username": "admin", "role": "admin"})
    )


@router.post("/api/accounts/{account_id}/im_session_diag")
async def account_im_session_diag(account_id: str, request: Request = None) -> Dict[str, Any]:
    """IM 会话诊断: beat + get_list 各 1 次只读探测, 归一成确定结论。"""
    from ..pc_session import classify_session_probes, probe_im, probe_passport
    req = _effective_request(request)
    acct = _h()._verify_account_owner(account_id, req)
    u = _h()._current_user(req)
    is_adm = (u.get("role") == "admin")
    uid_owner = str(u.get("id") or "")
    cookies, uid = _h()._im_account_cookies(acct)
    sm = acct.sign_material or {}
    sm_direct = str(sm.get("im_sessionid") or "")
    web_sid = str((acct.cookies or {}).get("sessionid") or "")
    source = "im_sessionid" if sm_direct else (
        "web_cookies" if web_sid else "none")
    sid_all = str(cookies.get("sessionid") or "")
    if not sid_all:
        return {"account_id": acct.account_id, "uid": uid, "ok": False,
                "source": source, "no_session_cookie": True,
                "verdict": classify_session_probes(None, None)["verdict"],
                "hint": ("该账号既没有 IM 专用会话也没有网页 sessionid;"
                         "先完成登录再诊断")}
    hb = await probe_passport(cookies)
    im = await probe_im(cookies, uid)
    scan = classify_session_probes(im, hb)
    same_uid = sorted({a.account_id for a in _h().store().list(owner_id=uid_owner, is_admin=is_adm)
                       if str(a.sign_material.get("uid") or "") == uid
                       and a.account_id != acct.account_id})
    out: Dict[str, Any] = {
        "ok": bool(scan["verdict"] == "im_ok"),
        "account_id": acct.account_id, "label": acct.label,
        "uid": uid, "source": source,
        "sid_len": len(sid_all),
        "heartbeat": hb, "im_probe": {
            "ok": bool(im.get("ok")), "code": im.get("code"),
            "count": int(im.get("count") or 0),
            "sample_convs": list(im.get("sample_convs") or []),
            "error": str(im.get("error") or "")},
        "verdict": scan["verdict"],
        "reason_code": scan["reason_code"], "hint": scan["hint"],
        "last_sync": _im_last_sync(acct.account_id),
        "same_uid_accounts": same_uid,
    }
    try:
        await _h()._store().log_event(
            "accounts.im_session_diag",
            {"account_id": acct.account_id, "source": source,
             "verdict": scan["verdict"],
             "im_code": scan["im_code"],
             "heartbeat_code": scan["heartbeat_code"],
             "sid_len": len(sid_all), "same_uid_accounts": same_uid},
            account_id=acct.account_id)
    except Exception:                                       # noqa: BLE001
        pass
    return out


@router.post("/api/accounts/{account_id}/im_session_clear")
async def account_im_session_clear(account_id: str, request: Request = None) -> Dict[str, Any]:
    """清掉 IM 专用 sessionid (网页 cookies 保持不动), 回退默认通道。"""
    req = _effective_request(request)
    acct = _h()._verify_account_owner(account_id, req)
    had = bool(str((acct.sign_material or {}).get("im_sessionid") or ""))
    if had:
        _h().store().clear_im_session(account_id)
        try:
            await _h()._store().log_event(
                "accounts.im_session_clear",
                {"account_id": account_id, "label": acct.label,
                 "by": "api"},
                account_id=account_id)
        except Exception:                                   # noqa: BLE001
            pass
    return {"ok": True, "account_id": account_id, "cleared": had,
            "hint": ("已清除 IM 专用会话, 之后 IM 走账号网页 cookies"
                     "(网页 cookies 未改动)" if had else
                     "该账号本来就没有 IM 专用会话, 无需清除")}


class ImSessionImportIn(BaseModel):
    content: str = ""
    dry_run: Annotated[bool, BeforeValidator(
        bool_parser("dry_run", True))] = False
    create_if_missing: Annotated[bool, BeforeValidator(
        bool_parser("create_if_missing", False))] = False
    label: str = ""


async def _im_session_import_core(content: str, *, account_id: str = "",
                                  create: bool = False, label: str = "",
                                  dry_run: bool = False,
                                  owner_id: str = "admin",
                                  is_admin: Optional[bool] = None) -> Dict[str, Any]:
    """导入一条仍存活的登录态到「现号或新号」的共同实现 (W4b 收束)。

    与账号库为空/省略账号时的语义: ``create=True`` (或账号库全空且未显式
    指定已存在账号) 则**导入即建号**, uid 取自 IM 探测响应本身
    (会话列表会话 ID 的 self uid —— 由服务端数据反推, 无需猜测);
    ``account_id`` 指向已存在账号时则导入到现号, 并做归属核对。
    校验不过不改任何存储; 管理员导入期间 im.mode 压成 draft, 同步后还原。
    """
    eff_owner = str(owner_id or "").strip()
    eff_is_admin = (eff_owner == "admin") if is_admin is None else bool(is_admin)
    if not eff_is_admin and not eff_owner:
        raise HTTPException(status_code=401, detail="需要登录")
    from ..pc_session import parse_cookie_text, probe_im, probe_passport, \
        uid_from_cookies
    cookies = parse_cookie_text(content)
    sid = str(cookies.get("sessionid") or "").strip()
    base: Dict[str, Any] = {"cookie_count": len(cookies), "sid_len": len(sid)}
    if not str(content or "").strip():
        return dict(base, ok=False, code="empty_content",
                    hint=("把仍在有效期内的登录态粘贴进来: 整段 Cookie 头、"
                          "k=v; 串、多行 k=v 或 JSON 均可"))
    if not sid:
        return dict(base, ok=False, code="no_sessionid",
                    hint=("解析到 %d 个非空 cookie，但没有 sessionid —— "
                          "这份内容无法直连 imapi；请粘贴包含 sessionid 的"
                          "登录态" % len(cookies)))
    cookie_uid = uid_from_cookies(cookies)
    im = await probe_im({"sessionid": sid}, cookie_uid)
    hb = await probe_passport({"sessionid": sid})
    convs = [str(x) for x in (im.get("sample_convs") or [])]
    probe_uid = cookie_uid or str(im.get("self_uid") or "")
    out = dict(base, heartbeat=hb,
               im_probe={"ok": bool(im.get("ok")), "count": int(im.get("count") or 0),
                         "code": im.get("code")})
    if not im.get("ok"):
        return dict(out, ok=False,
                    code=str(im.get("code") or "im_upstream_error"),
                    detail=str(im.get("error") or ""),
                    hint="IM 接口拒绝该 sessionid（会话可能已失效）；未写入任何数据")
    pairs = [c for c in convs if c.startswith("0:1:")]
    st = _h().store()
    existing: Optional[Any] = None
    if account_id and account_id != "new":
        try:
            existing = st.get(account_id)
        except KeyError:
            existing = None
        if existing is not None and not eff_is_admin:
            if str(getattr(existing, "owner_id", "admin") or "admin").strip() != eff_owner:
                raise HTTPException(status_code=403, detail="无权操作其他租户的账号")
    target_uid = ""
    if existing is not None:
        target_uid = str(existing.sign_material.get("uid") or "")
        # 归属核对: 已知账号 uid 与探测 self uid 不一致 → 是别人的会话
        if target_uid and probe_uid and target_uid != probe_uid:
            return dict(out, ok=False, code="session_owner_mismatch",
                        account_id=existing.account_id,
                        account_uid_len=len(target_uid), probe_uid_len=len(probe_uid),
                        hint=("IM 会话归属是 uid %s..%s, 与当前账号 (%s..%s) "
                              "不符 —— 这可能是其他账号的会话; 未写入") % (
                            probe_uid[:3], probe_uid[-4:] if len(probe_uid) > 7 else "",
                            target_uid[:3], target_uid[-4:] if len(target_uid) > 7 else ""))
        if not probe_uid and pairs and not any(target_uid in p.split(":") for p in pairs):
            return dict(out, ok=False, code="session_owner_mismatch",
                        account_id=existing.account_id,
                        hint="会话列表里找不到本账号 uid —— 粘贴的可能是其他账号的会话；未写入")
    else:
        # 建号路径: probe_uid 就是本服务端认定的会话主人; 空会话 newborn
        # 账号拿不到会话 ID, 降级用 cookie 里的显式 uid 字段。
        if not probe_uid:
            probe_uid = str(uid_from_cookies(cookies) or "")
        if not probe_uid:
            return dict(out, ok=False, code="no_self_uid",
                        hint=("IM 探测成功但没有会话可反推会话主人 uid"
                              "(新号空会话?), cookies 里也没有显式 uid; "
                              "建号需要 uid; 未写入"))
        # HIGH-03: 仅在当前租户自己的账号列表中匹配现号，绝不跨租户匹配或覆写他人账号
        for a0 in st.list(owner_id=eff_owner, is_admin=eff_is_admin):
            if str(a0.sign_material.get("uid") or "") == probe_uid:
                existing = a0
                break
        if existing is None and not create:
            return dict(out, ok=False, code="account_missing",
                        account_id=account_id or "",
                        hint=("账号库中没有 uid 与该会话一致的账号, 且未允许"
                              "建号 (create=false); 未写入数据"))
    out["ok"] = True
    if dry_run:
        out.update({"dry_run": True,
                    "account_action": "create" if existing is None else "import",
                    "probe_uid_len": len(probe_uid),
                    "hint": "校验通过（dry_run 未写盘）。确认无误后再次调用（dry_run=false）导入"})
        return out
    created = existing is None
    try:
        if created:
            existing = st.add(label or ("IM 导入-" + probe_uid), dict(cookies),
                              note="im_session_import 手动导入（IM-only 会话）",
                              uid=probe_uid, owner_id=eff_owner or "admin")
            target_uid = probe_uid
        a = st.set_im_session(existing.account_id, sid, uid=target_uid or probe_uid,
                              source="manual_paste")
        out["account_id"] = a.account_id
        out["account_action"] = "create" if created else "import"
    except Exception as e:                                  # noqa: BLE001
        return dict(out, ok=False, code="store_write_failed",
                    error="%s: %s" % (type(e).__name__, e),
                    hint="写入账号库失败; 导入中止")
    try:
        await _h()._store().log_event(
            "accounts.im_session_import",
            {"by": "manual_paste", "account_id": existing.account_id,
             "label": existing.label, "created": created,
             "sid_len": len(sid), "cookie_count": len(cookies),
             "conv_count": int(im.get("count") or 0),
             "heartbeat_code": hb.get("code")},
            account_id=existing.account_id)
    except Exception:                                       # noqa: BLE001
        pass
    _s = _h()._settings()
    old_mode = _s.get("im.mode")
    # HIGH-03: 仅管理员导入时允许临时切换全局 im.mode，严禁普通租户篡改全站全局设置
    draft_tmp = bool(eff_is_admin and old_mode != "draft")
    if draft_tmp:
        await _s.set("im.mode", "draft", by="im_session_import")
    try:
        out["sync"] = await _h().im_sync(_h().IMSyncIn(  # noqa: F821 (routes.im 回填)
            account_id=existing.account_id, conversations=40, messages=50,
            persist=True))
    except Exception as e:                                  # noqa: BLE001
        out["sync"] = {"error": "%s: %s" % (type(e).__name__, e)}
    finally:
        if draft_tmp:
            # ⚠ 还原原值依赖 settings._INTERNAL_BY 里的 "im_session_import"
            # 豁免 —— auto_full 命中危险方向表, 走普通 by 会被确认闸拦下,
            # 导入后自动回复就被静默压死在 draft (2026-11-06 实测回归)。
            await _s.set("im.mode", old_mode, by="im_session_import")
    out["probe_uid_len"] = len(probe_uid)
    out["hint"] = ("已%s (uid=%s..%s)%s" % (
        "新建账号并导入" if created else "导入到现号",
        probe_uid[:3], probe_uid[-4:] if len(probe_uid) > 7 else "",
        "；IM 专用会话已写入, 网页 cookies 未改动"
        if not created else "；新号网页 cookies = 粘贴内容"))
    return out


@router.post("/api/accounts/{account_id}/im_session_import")
async def account_im_session_import(
        account_id: str, b: ImSessionImportIn, request: Request = None) -> Dict[str, Any]:
    req = _effective_request(request)
    u = _h()._current_user(req)
    uid = str((u or {}).get("id") or "").strip()
    is_admin = ((u or {}).get("role") == "admin")
    if not is_admin and (not uid or (u or {}).get("role") == "anonymous"):
        raise HTTPException(status_code=401, detail="需要登录")
    if account_id and account_id != "new":
        # 若账号已存在，严格校验归属；不存在且允许 create_if_missing 才建新号
        try:
            _h().store().get(account_id)
        except KeyError:
            pass
        else:
            _h()._verify_account_owner(account_id, req)
    try:
        return await _im_session_import_core(
            b.content, account_id="new" if account_id == "new" else account_id,
            create=_h()._as_bool_or_400(b.create_if_missing, "create_if_missing",
                                   False) or account_id == "new",
            label=b.label or "",
            dry_run=_h()._as_bool_or_400(b.dry_run, "dry_run", True),
            owner_id=(uid or "admin"),
            is_admin=is_admin)
    except HTTPException:
        raise


@router.post("/api/accounts/{account_id}/reveal")
async def reveal_account(account_id: str, b: AccountRevealIn,
                         request: Request) -> Dict[str, Any]:
    """从加密存储解密返回账号凭据 (cookies / 签名物料)。

    accounts.json 已为密文存储, 本端点是获取明文凭据的唯一 API 通道,
    每次调用写审计事件 (不落凭据明文)。

    租户隔离: 只有管理员或账号归属者可以解密该账号的凭据 —— 否则
    任意登录租户都能取走他人抖音会话 cookie。
    """
    a = _h()._verify_account_owner(account_id, request)
    try:
        await _h()._store().log_event("accounts.cookies_revealed",
                                 {"account_id": a.account_id,
                                  "label": a.label,
                                  "reason": (b.reason or "")[:200]})
    except Exception:
        pass
    return {"account_id": a.account_id, "label": a.label,
            "cookies": dict(a.cookies),
            "sign_material": dict(a.sign_material)}

