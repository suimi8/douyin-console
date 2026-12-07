"""AUTH 域路由（从 console.api 抽出）。"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from typing import Annotated, Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, BeforeValidator

from ..boolq import bool_parser

router = APIRouter()
logger = logging.getLogger("console.api")


def _h():
    """运行期取宿主模块：测试 monkeypatch apimod 的全局名必须生效。"""
    from .. import api as _api
    return _api


__all__ = [
    "auth_qr_start",
    "auth_protocol_start",
    "auth_protocol_status",
    "auth_protocol_sessions",
    "auth_protocol_mfa_send",
    "auth_protocol_mfa_verify",
    "auth_protocol_import",
    "_sms_err_detail",
    "_DESKTOP_SESSIONS",
    "_DS_TTL_DEFAULT",
    "_DS_CAP_DEFAULT",
    "_ds_limits",
    "_stop_official_host",
    "_sweep_desktop_sessions",
    "_enforce_desktop_session_cap",
    "auth_protocol_sms_start",
    "_desktop_session",
    "_expire_mfa",
    "_import_desktop_session",
    "auth_protocol_sms_send",
    "auth_protocol_sms_login",
    "auth_protocol_sms_mfa_send",
    "auth_protocol_sms_mfa_verify",
    "auth_protocol_sms_verify_qr_start",
    "auth_protocol_sms_verify_qr_poll",
    "_official_enabled",
    "_official_of",
    "auth_official_start",
    "auth_official_poll",
    "auth_official_cancel",
    "auth_protocol_sms_retry",
    "auth_protocol_nudge",
    "auth_protocol_cancel",
    "_free_cdp_port",
    "_LOGIN_SESSION_COOKIES",
    "_has_login_cookie",
    "_qr_fingerprint",
    "_default_account",
    "_bind_qr_fingerprint",
    "_import_qr_account",
    "_kick_im_sync_after_login",
    "auth_qr_status",
    "auth_qr_cancel",
    "auth_qr_import",
    "auth_live_start",
    "auth_live_status",
    "auth_live_cancel",
    "AuthLoginIn",
    "AuthRegisterIn",
    "ChangePasswordIn",
    "AdminCreateUserIn",
    "AdminUpdateUserIn",
    "AdminUpdateUserVipIn",
    "auth_login",
    "auth_register",
    "auth_me",
    "auth_change_password",
    "auth_status",
    "admin_list_users",
    "admin_create_user",
    "admin_update_user",
    "admin_delete_user",
    "get_user_vip_api",
    "admin_set_user_vip_api",
    "AdminBatchUserVipIn",
    "AdminBatchUserStatusIn",
    "AdminBatchResetQuotaIn",
    "admin_batch_set_user_vip_api",
    "admin_batch_set_user_status_api",
    "admin_batch_reset_quota_api",
    "PcSessionIn",
    "auth_pc_probe",
    "auth_pc_import",
]


# ==========================================================================
# 多租户登录会话归属与参数校验辅助
# ==========================================================================

def _actor_of(request: Optional[Request] = None) -> Tuple[str, bool]:
    """提取当前请求的 (uid, is_admin)。"""
    u = _h()._current_user(request) if request is not None else _h().get_current_user()
    if not isinstance(u, dict):
        return "", False
    uid = str(u.get("id") or "").strip()
    is_admin = (u.get("role") == "admin")
    return uid, is_admin


def _check_session_owner(session_owner: Any, uid: str, is_admin: bool) -> None:
    """校验登录会话归属：非管理员不可操作其他租户的会话。"""
    so = str(session_owner or "").strip()
    if not is_admin and so and so != uid:
        raise HTTPException(status_code=403, detail="无权操作其他用户的登录会话")


def _parse_cdp_port(raw_port: Any) -> int:
    """严格解析 cdp_port：留空/0 分配空闲端口，非整数直接 400。"""
    if raw_port is None or raw_port == "":
        return _free_cdp_port()
    if isinstance(raw_port, bool):
        raise HTTPException(status_code=400, detail="cdp_port 必须为整数")
    try:
        port = int(raw_port)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="cdp_port 必须为整数")
    return port if port != 0 else _free_cdp_port()


# ==========================================================================
# 扫码登录
# --------------------------------------------------------------------------
# 协议只有两步: get_qrcode (出码) -> check_qrconnect (轮询 new/scanned/confirmed)。
# 两条通道:
#   backend  —— 纯 httpx 直连。get_qrcode 免签可通; check_qrconnect 会被
#               风控拦成 4031, 保留作为"哪天风控松了就能直连"的快路径。
#   browser  —— 让页面自己 fetch (真实 TLS 指纹 + 页面 jssdk 自动加签),
#               实测 4031 消失, 是当前唯一可用通道。
#
# 会话态 (含短期 token) 只在内存, 不落盘。cookie 仅在登录成功后由浏览器
# 种下并导出, 直接进 AccountStore。
# ==========================================================================

@router.post("/api/auth/qr/start")
async def auth_qr_start(body: Dict[str, Any] = None,
                        request: Request = None) -> Dict[str, Any]:
    """发起扫码登录, 返回二维码 (data URL) 与会话 key。

    body: ``{"mode":"browser"|"backend", "headless":bool, "label":str}``

    - ``backend``: 只出码, 不轮询。check 阶段大概率 4031, 供快速验证链路。
    - ``browser``(默认): 起临时 Chrome 出码 + 后台轮询, 用 GET
      ``/api/auth/qr/status?key=...`` 查进度。
    """
    body = body or {}
    uid, is_admin = _actor_of(request)
    mode = str(body.get("mode") or "browser").lower()
    login_source = str(body.get("login_source") or "web").lower()
    headless = _h()._as_bool_or_400(body.get("headless"), "headless", False)
    label = str(body.get("label") or "").strip()

    # F1: 扫码指纹不再取默认账号 —— body.account_id 指向已有账号且被绑定时
    # 沿用其绑定指纹; 否则随机生成 (导入成功后写进该账号的绑定)。
    qrfp = _qr_fingerprint(body)
    fp = qrfp["fp"]
    verify_fp = qrfp["verify_fp"]
    _fp_bound = qrfp["kind"] == "bound"

    if mode == "backend":
        from ..passport_qr import QRClient, QRError, RiskBlocked
        try:
            async with QRClient(fp=fp, verify_fp=verify_fp) as c:
                s = await c.fetch_qrcode()
        except QRError as e:
            raise HTTPException(status_code=502, detail={"error": str(e)})
        key = uuid.uuid4().hex
        try:
            setattr(s, "owner_id", uid)
        except Exception:                                   # noqa: BLE001
            pass
        _h().put_session(key, s)
        snaps = _h()._state.setdefault("_qr_snaps", {})
        snaps[key] = {"key": key, "owner_id": uid, **s.public()}

        # ⚠ 旧实现**只出码不轮询** —— 前端拿到 key 后每 2s 查 status,
        #   拿到的永远是初始的 ``new``, 于是界面一直停在「等待扫码」。
        #   用户在手机上明明确认了, 却完全没反应。轮询是必须的。
        #
        #   不过 B 通道的 check_qrconnect 实测会被风控拦成 4031(10 组对照全拦),
        #   所以这里把 4031 当**可容忍**的中间态继续重试, 让「间歇性放行」也能过。
        async def _backend_worker() -> None:
            def _refresh(s: Dict[str, Any]) -> None:
                snaps[key] = {"key": key, "owner_id": uid, **s}
            try:
                async with QRClient(fp=fp, verify_fp=verify_fp,
                                    source=login_source) as c:
                    s2 = await c.poll(s, interval=float(body.get("interval") or 5.0),
                                      timeout=float(body.get("timeout") or 180.0),
                                      on_update=_refresh)
                _refresh(s2.public())
                if s2.status == "confirmed" and s2.cookies:
                    if _has_login_cookie(s2.cookies):
                        snaps[key].update(
                            _import_qr_account({"cookies": s2.cookies,
                                                 "user": s2.user}, label,
                                                fingerprint=(fp, verify_fp),
                                                owner_id=uid,
                                                is_admin=is_admin))
                    else:
                        # confirmed 但 cookie 里没有 session —— backend 通道
                        # 只拿到 get_qrcode 的次级响应 cookie。这种"账号"
                        # 既不能采集也不能签名, 导入只会污染账号库。
                        snaps[key].update({
                            "status": "error", "ok": False,
                            "message": "手机已确认, 但后端通道没拿到会话 cookie "
                                       "(sessionid) —— 该通道只导出装饰性 cookie, "
                                       "请改用「浏览器通道」或「交互式登录」拿取完整登录态",
                            "cookie_count": len(s2.cookies)})
            except RiskBlocked as e:
                snaps[key] = {"key": key, "owner_id": uid, **s.public(),
                              "status": "error", "error_code": 4031, "ok": False,
                              "message": "被风控拦截 (4031)",
                              "description": str(e)}
            except Exception as e:                      # pragma: no cover
                snaps[key] = {"key": key, "owner_id": uid, **s.public(),
                              "status": "error", "ok": False,
                              "message": "异常: %s" % e, "error": str(e)}

        task = asyncio.create_task(_backend_worker())
        _h()._state.setdefault("_qr_tasks", {})[key] = task
        return {"mode": "backend", "key": key, **s.public(),
                "note": "backend 模式已启动轮询; check_qrconnect 大概率被风控拦 "
                        "(4031) —— 撞了就切「浏览器通道」或「交互式登录」"}

    # ---- browser 模式: 后台跑, 前端轮询状态 ----
    from ..auth_qr_browser import run_browser_login

    cdp_port = _parse_cdp_port(body.get("cdp_port"))
    key = uuid.uuid4().hex
    snaps = _h()._state.setdefault("_qr_snaps", {})
    snaps[key] = {"status": "starting", "message": "正在启动浏览器",
                  "key": key, "owner_id": uid}

    def _on_update(s: Dict[str, Any]) -> None:
        snaps[key] = dict(s)
        snaps[key]["key"] = key
        snaps[key]["owner_id"] = uid

    async def _worker() -> None:
        try:
            res = await run_browser_login(
                fp=fp, verify_fp=verify_fp,
                interval=float(body.get("interval") or 5.0),
                timeout=float(body.get("timeout") or 240.0),
                headless=headless,
                source=login_source,
                # 未显式指定就用当次空闲端口: 多场并发登录各用各的
                # profile (端口→profile 隔离), 不再共用 9333 互踩。
                port=cdp_port,
                on_update=_on_update)
            _on_update(res)
            if res.get("ok") and res.get("cookies"):
                if _has_login_cookie(res["cookies"]):
                    imported = _import_qr_account(res, label,
                                                  fingerprint=(fp, verify_fp),
                                                  owner_id=uid,
                                                  is_admin=is_admin)
                    snaps[key] = dict(res)
                    snaps[key].update(imported)
                    snaps[key]["key"] = key
                    snaps[key]["owner_id"] = uid
                else:
                    _on_update({"ok": False, "status": "error",
                                "message": "浏览器登录已确认但未导出 session cookie, "
                                           "不导入 (防止产生不可用的空账号)"})
        except Exception as e:                      # pragma: no cover
            _on_update({"status": "error", "ok": False,
                        "message": "异常: %s" % e, "error": str(e)})

    task = asyncio.create_task(_worker())
    _h()._state.setdefault("_qr_tasks", {})[key] = task
    return {"mode": "browser", "key": key, "status": "starting",
            "message": "正在启动浏览器, 稍后用 /api/auth/qr/status 查进度"}


# ---------------- 纯协议扫码登录（WebUI） ----------------

@router.post("/api/auth/protocol/start")
async def auth_protocol_start(body: Optional[Dict[str, Any]] = None,
                              request: Request = None) -> Dict[str, Any]:
    from .. import protocol_login as pl
    body = body or {}
    uid, _is_admin = _actor_of(request)
    key = uuid.uuid4().hex
    try:
        s = await pl.start(key, owner_id=uid)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(e))
    return {"mode": "protocol", **s.public()}


@router.get("/api/auth/protocol/status")
async def auth_protocol_status(key: str = "",
                               request: Request = None) -> Dict[str, Any]:
    from .. import protocol_login as pl
    uid, is_admin = _actor_of(request)
    s = pl.get_session(key)
    if s is None:
        raise HTTPException(status_code=404, detail="协议登录会话不存在")
    _check_session_owner(getattr(s, "owner_id", ""), uid, is_admin)
    return s.public()


@router.get("/api/auth/protocol/sessions")
async def auth_protocol_sessions(request: Request = None) -> Dict[str, Any]:
    from .. import protocol_login as pl
    uid, is_admin = _actor_of(request)
    if is_admin:
        sessions = [s.public() for s in pl._SESSIONS.values()]
    else:
        sessions = [
            s.public() for s in pl._SESSIONS.values()
            if str(getattr(s, "owner_id", "") or "").strip() == uid
        ]
    return {"sessions": sessions}


@router.post("/api/auth/protocol/mfa/send")
async def auth_protocol_mfa_send(key: str = "",
                                 request: Request = None) -> Dict[str, Any]:
    from .. import protocol_login as pl
    uid, is_admin = _actor_of(request)
    s = pl.get_session(key)
    if s is not None:
        _check_session_owner(getattr(s, "owner_id", ""), uid, is_admin)
    r = await pl.mfa_send(key)
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    return r


@router.post("/api/auth/protocol/mfa/verify")
async def auth_protocol_mfa_verify(key: str = "",
                                   body: Optional[Dict[str, Any]] = None,
                                   request: Request = None) -> Dict[str, Any]:
    from .. import protocol_login as pl
    uid, is_admin = _actor_of(request)
    s = pl.get_session(key)
    if s is not None:
        _check_session_owner(getattr(s, "owner_id", ""), uid, is_admin)
    code = str((body or {}).get("code") or "")
    r = await pl.mfa_verify(key, code)
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    return r


@router.post("/api/auth/protocol/import")
async def auth_protocol_import(key: str = "",
                               body: Optional[Dict[str, Any]] = None,
                               request: Request = None) -> Dict[str, Any]:
    from .. import protocol_login as pl
    uid, is_admin = _actor_of(request)
    s = pl.get_session(key)
    if s is not None:
        _check_session_owner(getattr(s, "owner_id", ""), uid, is_admin)
    body = body or {}
    try:
        r = await pl.import_session(
            key, str(body.get("label") or ""),
            owner_id=uid, is_admin=is_admin)
    except HTTPException:
        raise
    except Exception as exc:                                # noqa: BLE001
        err = "%s: %s" % (type(exc).__name__, exc)
        try:
            await _h()._store().log_event("auth.account_save_error",
                                     {"key": key, "error": err})
        except Exception:                                   # noqa: BLE001
            pass
        raise HTTPException(status_code=500, detail={
            "error": "扫码已验证，但账号写入账号库失败",
            "reason": err,
            "hint": "账号库文件可能不可写或无法解密，请检查账号页 store_error 提示",
        })
    if not r.get("ok"):
        raise HTTPException(status_code=int(r.get("status_code") or 400), detail=r)
    return r


def _sms_err_detail(e: Exception) -> Any:
    """把 SMS 协议错误转成 HTTP detail；2156 时带上页面通道失败原因。

    2156「系统繁忙」的真实含义通常是设备证明缺失 —— 页面证明通道
    （attested）挂了才回退纯协议。只报 2156 用户完全无法定位
    （曾导致「发验证码一直转圈」排障困难）。
    """
    msg = str(e)
    att = ""
    if hasattr(e, "args") and e.args and isinstance(e.args[0], dict):
        att = str(e.args[0].get("_attested_error") or "")
    if not att and "_attested_error" in msg:
        att = msg
    if att:
        return {"error": msg, "attested_error": att}
    return msg


# 桌面身份链登录会话表（进程内）：key →
#   {sess, passport, mobile, mfa, last_active, official}
# last_active 用于 TTL 判定与 LRU 淘汰；official 记录官方验证通道状态。
_DESKTOP_SESSIONS: Dict[str, Dict[str, Any]] = {}

_DS_TTL_DEFAULT = 1800.0
_DS_CAP_DEFAULT = 100


def _ds_limits() -> Tuple[float, int]:
    """读取会话 TTL 与上限；配置异常时回退默认值。"""
    ttl: float = _DS_TTL_DEFAULT
    cap: int = _DS_CAP_DEFAULT
    try:
        sess_cfg = _h()._settings()
        ttl = float(sess_cfg.get("auth.desktop_session_ttl_s", _DS_TTL_DEFAULT)
                    or _DS_TTL_DEFAULT)
        cap = int(sess_cfg.get("auth.desktop_session_max", _DS_CAP_DEFAULT)
                  or _DS_CAP_DEFAULT)
    except Exception:                                       # noqa: BLE001
        ttl, cap = _DS_TTL_DEFAULT, _DS_CAP_DEFAULT
    return max(60.0, ttl), max(1, cap)


def _stop_official_host(ent: Dict[str, Any]) -> None:
    """尽力释放官方验证宿主端口（P5 之前 official 恒为 None）。"""
    off = ent.get("official")
    if not isinstance(off, dict):
        return
    host = off.get("host")
    stop = getattr(host, "stop", None)
    if callable(stop):
        try:
            stop()
        except Exception:                                   # noqa: BLE001
            pass


def _sweep_desktop_sessions(now: Optional[float] = None) -> int:
    """清理超过 TTL 的会话，返回清理数量。"""
    ttl, _cap = _ds_limits()
    ts = float(now if now is not None else time.time())
    expired = [k for k, ent in list(_DESKTOP_SESSIONS.items())
               if ts - float(ent.get("last_active") or 0.0) > ttl]
    for key in expired:
        ent = _DESKTOP_SESSIONS.pop(key, None)
        if ent is not None:
            _stop_official_host(ent)
    return len(expired)


def _enforce_desktop_session_cap() -> None:
    """会话数达到上限时按 last_active 淘汰最久未活动的一条。"""
    _ttl, cap = _ds_limits()
    while _DESKTOP_SESSIONS and len(_DESKTOP_SESSIONS) >= cap:
        key, ent = min(_DESKTOP_SESSIONS.items(),
                       key=lambda kv: float(kv[1].get("last_active") or 0.0))
        _DESKTOP_SESSIONS.pop(key, None)
        _stop_official_host(ent)


@router.post("/api/auth/protocol/sms/start")
async def auth_protocol_sms_start(body: Optional[Dict[str, Any]] = None,
                                  request: Request = None) -> Dict[str, Any]:
    """开一个短信登录会话（桌面身份链：设备注册 + passport 上下文）。

    2026-10-23 起走 imdesktop.douyin.com（aid=339757）——
    web 通道（aid=6383）发码会被风控成 2156，且签发的 session
    IM 端点不认。前端契约不变。
    """
    from .. import im_desktop as idd
    import uuid as _uuid
    uid, _is_admin = _actor_of(request)
    key = _uuid.uuid4().hex
    try:
        sess = idd.DesktopIMSession()
        await sess.ensure_device()
        pp = idd.DesktopPassport(sess.device_id, sess.install_id)
        _sweep_desktop_sessions()
        _enforce_desktop_session_cap()
        _DESKTOP_SESSIONS[key] = {"sess": sess, "passport": pp,
                                  "mobile": "", "mfa": None,
                                  "last_active": time.time(),
                                  "official": None,
                                  "owner_id": uid}
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=500,
                            detail="桌面设备准备失败: %s" % str(e)[:200])
    return {"key": key, "status": "sms_ready", "mode": "desktop",
            "device_id": sess.device_id}


def _desktop_session(key: str,
                     request: Optional[Request] = None) -> Dict[str, Any]:
    _sweep_desktop_sessions()
    ent = _DESKTOP_SESSIONS.get(key)
    if not ent:
        raise HTTPException(status_code=404,
                            detail="登录会话不存在或已过期, 请重新开始")
    if request is not None or ent.get("owner_id"):
        uid, is_admin = _actor_of(request)
        _check_session_owner(ent.get("owner_id"), uid, is_admin)
    ent["last_active"] = time.time()
    return ent


def _expire_mfa(ent: Dict[str, Any]) -> Dict[str, Any]:
    """1066 统一出口：清挑战、停宿主、置官方通道过期。"""
    ent["mfa"] = None
    off = ent.get("official")
    if isinstance(off, dict):
        off["status"] = "expired"
    _stop_official_host(ent)
    return {"error_code": 1066, "error": "验证已过期，请重新开始登录"}


async def _import_desktop_session(sess,
                                  mobile: str = "",
                                  owner_id: str = "",
                                  is_admin: Optional[bool] = None) -> Dict[str, Any]:
    """把桌面身份会话导入账号库（im_sessionid 供 IM 信封通道使用）。

    返回 ``{account_id, error}``。**不再吞异常**：以前这里静默返回空串，
    导致 UI 显示"登录成功"但账号根本没落盘（accounts.json 不可写/解密失败
    时尤其隐蔽）。
    """
    from ..accounts import store as _store_fn
    _st = _store_fn()          # ⚠ store 是函数, 不能直接 _st.list()
    jar = dict(sess.jar or {})
    sid = jar.get("sessionid") or ""
    if not sid:
        return {"account_id": "",
                "error": "登录成功但未拿到 sessionid，账号未保存"}
    # 桌面短信登录只下发 passport 会话，没有网页设备物料 (UIFID/webid)。
    # 这类账号能进账号库、能走 IM，但网页接口仍会被判"未登录"，
    # 必须如实告诉 UI，别让用户以为网页功能已经好了。
    web_ready = bool((jar.get("UIFID") or jar.get("UIFID_TEMP"))
                     and jar.get("webid"))
    uid = str(sess.uid or "")
    label = "桌面IM-" + (uid or (mobile or "账号"))
    eff_owner = str(owner_id or "").strip()
    if is_admin is None:
        u = _h().get_current_user()
        if not eff_owner:
            eff_owner = str((u or {}).get("id") or "").strip()
        eff_is_admin = bool(
            (u or {}).get("role") == "admin" or (not eff_owner) or eff_owner == "admin"
        )
    else:
        eff_is_admin = bool(is_admin)
    store_owner = eff_owner or "admin"
    try:
        candidates = (
            _st.list()
            if eff_is_admin
            else [
                a for a in _st.list()
                if (getattr(a, "owner_id", "admin") or "admin") == eff_owner
            ]
        )
        existing = None
        for a in candidates:
            sm = a.sign_material or {}
            if uid and str(sm.get("uid") or "") == uid:
                existing = a
                break
        if existing is not None:
            _st.set_im_session(existing.account_id, sid, uid=uid,
                               source="imdesktop-sms")
            return {"account_id": existing.account_id, "error": "",
                    "web_ready": web_ready}
        if not eff_is_admin and eff_owner:
            from ..user_auth import check_account_binding_limit
            ok_lim, lim_msg = check_account_binding_limit(eff_owner, len(candidates))
            if not ok_lim:
                return {"account_id": "", "error": lim_msg, "status_code": 403}
        a = _st.add(label, dict(jar) or {"sessionid": sid}, uid=uid or None,
                    note="桌面聊天身份登录(imdesktop)", owner_id=store_owner)
        _st.set_im_session(a.account_id, sid, uid=uid,
                           source="imdesktop-sms")
        return {"account_id": a.account_id, "error": "", "web_ready": web_ready}
    except Exception as exc:                                # noqa: BLE001
        err = "%s: %s" % (type(exc).__name__, exc)
        try:
            await _h()._store().log_event("auth.account_save_error",
                                     {"uid": uid, "mobile": mobile,
                                      "error": err})
        except Exception:                                   # noqa: BLE001
            pass
        return {"account_id": "", "error": err}


@router.post("/api/auth/protocol/sms/send")
async def auth_protocol_sms_send(body: Optional[Dict[str, Any]] = None,
                                 request: Request = None) -> Dict[str, Any]:
    body = body or {}
    key = str(body.get("key") or "")
    mobile = str(body.get("mobile") or "")
    if not key or not mobile:
        raise HTTPException(status_code=400, detail="key/mobile 必填")
    ent = _desktop_session(key, request)
    pp = ent["passport"]
    try:
        r = await pp.send_code(mobile)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=_sms_err_detail(e))
    d = r.get("data") or {}
    ec = int(d.get("error_code") or 0)
    if ec != 0:
        raise HTTPException(status_code=400, detail={
            "error": str(d.get("description") or "发送失败"),
            "error_code": ec})
    ent["mobile"] = mobile
    return {"ok": True, "mobile": d.get("mobile") or "",
            "retry_time": d.get("retry_time") or 60}


@router.post("/api/auth/protocol/sms/login")
async def auth_protocol_sms_login(body: Optional[Dict[str, Any]] = None,
                                  request: Request = None) -> Dict[str, Any]:
    from .. import im_desktop as idd
    body = body or {}
    key = str(body.get("key") or "")
    mobile = str(body.get("mobile") or "")
    code = str(body.get("code") or "")
    if not (key and mobile and code):
        raise HTTPException(status_code=400, detail="key/mobile/code 必填")
    ent = _desktop_session(key, request)
    uid, is_admin = _actor_of(request)
    pp = ent["passport"]
    try:
        r = await pp.sms_login(mobile, code)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=_sms_err_detail(e))
    d = r.get("data") or {}
    ec = int(d.get("error_code") or 0)
    if ec == 2046:
        # 风控二次验证：challenge 存进会话, 交给 mfa 端点处理
        ent["mfa"] = dict(d)
        ent["mfa"]["_mobile"] = mobile
        ent["mfa"]["_code"] = code
        ways = d.get("verify_ways") or []
        way_names = [str(w.get("verify_way") or w.get("name") or "")
                     for w in ways if isinstance(w, dict)]
        only_strong = bool(way_names) and all(
            ("face" in n.lower() or "device" in n.lower()
             or "scan" in n.lower()) for n in way_names)
        return {"ok": False, "need_mfa": True,
                "error": str(d.get("description") or ""),
                "verify_ways": way_names,
                "only_strong_verify": only_strong,
                "hint": ("该账号需要人脸验证或原设备扫码，网页端无法完成；"
                         "请用抖音 PC 客户端登录后「从 PC 客户端导入」"
                         if only_strong else
                         "需要短信安全验证，请点「发送验证码」")}
    if ec != 0:
        raise HTTPException(status_code=400, detail={
            "error": str(d.get("description") or "登录失败"),
            "error_code": ec})
    # 登录成功：落地会话 + 导入账号库
    sess: idd.DesktopIMSession = ent["sess"]
    sess.jar = dict(pp.jar)
    try:
        info = await pp.account_info()
        sess.uid = str(info.get("user_id") or info.get("uid") or "")
    except Exception:                                       # noqa: BLE001
        info, sess.uid = {}, ""
    sess.save()
    imp = await _import_desktop_session(sess, mobile, owner_id=uid, is_admin=is_admin)
    acct = str(imp.get("account_id") or "")
    if not acct:
        if int(imp.get("status_code") or 500) == 403:
            raise HTTPException(status_code=403, detail=str(imp.get("error") or "已达账号绑定上限"))
        raise HTTPException(status_code=500, detail={
            "error": "登录成功，但账号未写入账号库，WebUI 不会出现该账号",
            "reason": str(imp.get("error") or "未知原因"),
            "hint": "账号库文件可能不可写或无法解密，请检查 console/data/accounts.json "
                    "与账号页的 store_error 提示",
        })
    return {"ok": True,
            "user": {k: info.get(k) for k in
                     ("user_id", "screen_name", "sec_user_id", "mobile")
                     if info.get(k)},
            "cookie_count": len(sess.jar),
            "has_sessionid": bool(sess.jar.get("sessionid")),
            "account_id": acct,
            "web_ready": bool(imp.get("web_ready")),
            "warning": "" if imp.get("web_ready") else
                       ("桌面短信登录只拿到 IM 会话：账号已保存，但网页能力"
                        "（小黄车/关注列表/我的内容）仍需「扫码登录（协议）」"
                        "补齐 UIFID/webid 后才能用。")}


@router.post("/api/auth/protocol/sms/mfa/send")
async def auth_protocol_sms_mfa_send(body: Optional[Dict[str, Any]] = None,
                                     request: Request = None) -> Dict[str, Any]:
    """2046 二次验证：发送安全验证短信（桌面通道）。"""
    body = body or {}
    key = str(body.get("key") or "")
    ent = _desktop_session(key, request)
    challenge = ent.get("mfa")
    if not challenge:
        raise HTTPException(status_code=400,
                            detail="当前没有待验证的 2046 流程")
    try:
        r = await ent["passport"].mfa_send_code(challenge)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=_sms_err_detail(e))
    d = r.get("data") or {}
    ec = int(d.get("error_code") or 0)
    if ec != 0:
        raise HTTPException(status_code=400, detail={
            "error": str(d.get("description") or "发送失败"),
            "error_code": ec})
    return {"ok": True, "mobile": d.get("mobile") or "",
            "retry_time": d.get("retry_time") or 60}


@router.post("/api/auth/protocol/sms/mfa/verify")
async def auth_protocol_sms_mfa_verify(body: Optional[Dict[str, Any]] = None,
                                       request: Request = None) -> Dict[str, Any]:
    """2046 二次验证：校验安全验证码 → 带 ticket 重试登录。"""
    from .. import im_desktop as idd
    body = body or {}
    key = str(body.get("key") or "")
    code = str(body.get("code") or "")
    if not (key and code):
        raise HTTPException(status_code=400, detail="key/code 必填")
    ent = _desktop_session(key, request)
    uid, is_admin = _actor_of(request)
    challenge = ent.get("mfa")
    if not challenge:
        raise HTTPException(status_code=400,
                            detail="当前没有待验证的 2046 流程")
    pp = ent["passport"]
    try:
        ticket = await pp.mfa_validate(challenge, code)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=_sms_err_detail(e))
    # 带 ticket 重试 sms_login
    mobile = str(challenge.get("_mobile") or ent.get("mobile") or "")
    try:
        r = await pp.sms_login(mobile, str(challenge.get("_code") or ""),
                               extra={"verify_ticket": ticket,
                                      "passport_mfa_retry_tag": "1"})
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=_sms_err_detail(e))
    d = r.get("data") or {}
    ec = int(d.get("error_code") or 0)
    if ec != 0:
        if ec == 1066:
            raise HTTPException(status_code=400, detail=_expire_mfa(ent))
        raise HTTPException(status_code=400, detail={
            "error": str(d.get("description") or "重试登录失败"),
            "error_code": ec})
    sess: idd.DesktopIMSession = ent["sess"]
    sess.jar = dict(pp.jar)
    try:
        info = await pp.account_info()
        sess.uid = str(info.get("user_id") or info.get("uid") or "")
    except Exception:                                       # noqa: BLE001
        info, sess.uid = {}, ""
    sess.save()
    imp = await _import_desktop_session(sess, mobile, owner_id=uid, is_admin=is_admin)
    acct = str(imp.get("account_id") or "")
    if not acct:
        if int(imp.get("status_code") or 500) == 403:
            raise HTTPException(status_code=403, detail=str(imp.get("error") or "已达账号绑定上限"))
        raise HTTPException(status_code=500, detail={
            "error": "登录成功，但账号未写入账号库，WebUI 不会出现该账号",
            "reason": str(imp.get("error") or "未知原因"),
            "hint": "账号库文件可能不可写或无法解密，请检查 console/data/accounts.json "
                    "与账号页的 store_error 提示",
        })
    return {"ok": True,
            "user": {k: info.get(k) for k in
                     ("user_id", "screen_name", "sec_user_id", "mobile")
                     if info.get(k)},
            "cookie_count": len(sess.jar),
            "has_sessionid": bool(sess.jar.get("sessionid")),
            "account_id": acct,
            "web_ready": bool(imp.get("web_ready")),
            "warning": "" if imp.get("web_ready") else
                       ("桌面短信登录只拿到 IM 会话：账号已保存，但网页能力"
                        "（小黄车/关注列表/我的内容）仍需「扫码登录（协议）」"
                        "补齐 UIFID/webid 后才能用。")}


@router.post("/api/auth/protocol/sms/verify/qr/start")
async def auth_protocol_sms_verify_qr_start(body: Optional[Dict[str, Any]] = None,
                                            request: Request = None) -> Dict[str, Any]:
    """2046 强验证：出「用已登录设备扫码」的二维码（桌面通道）。"""
    body = body or {}
    key = str(body.get("key") or "")
    ent = _desktop_session(key, request)
    challenge = ent.get("mfa")
    if not challenge:
        raise HTTPException(status_code=400,
                            detail="当前没有待验证的 2046 流程")
    try:
        r = await ent["passport"].mfa_verify_qr_start(challenge)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=_sms_err_detail(e))
    # QR token 存进会话（前端 poll 只传 key，与旧契约一致）
    challenge["_verify"] = {"token": str(r.get("token") or ""),
                            "expire_at": int(r.get("expire_at") or 0)}
    return r


@router.post("/api/auth/protocol/sms/verify/qr/poll")
async def auth_protocol_sms_verify_qr_poll(body: Optional[Dict[str, Any]] = None,
                                           request: Request = None) -> Dict[str, Any]:
    body = body or {}
    key = str(body.get("key") or "")
    ent = _desktop_session(key, request)
    challenge = ent.get("mfa")
    if not challenge:
        raise HTTPException(status_code=400,
                            detail="当前没有待验证的 2046 流程")
    token = str((challenge.get("_verify") or {}).get("token")
                or body.get("token") or "")
    if not token:
        raise HTTPException(status_code=400, detail="验证二维码未生成")
    try:
        j = await ent["passport"].mfa_verify_qr_poll(challenge, token)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=_sms_err_detail(e))
    d = j.get("data") or {}
    if str(d.get("status") or "") == "confirmed":
        challenge["_verify_ticket"] = str(d.get("ticket") or "")
    return {"ok": int(d.get("error_code") or 0) == 0,
            "status": str(d.get("status") or ""),
            "error_code": int(d.get("error_code") or 0),
            "description": str(d.get("description") or ""),
            "raw": {k: d.get(k) for k in
                    ("status", "error_code", "description", "ticket",
                     "redirect_url") if k in d}}


def _official_enabled() -> bool:
    try:
        return bool(_h()._settings().get("auth.verify_official_enabled", True))
    except Exception:                                       # noqa: BLE001
        return True


def _official_of(ent: Dict[str, Any]) -> Any:
    off = ent.get("official")
    if not isinstance(off, dict):
        return None
    return off.get("ov")


@router.post("/api/auth/protocol/sms/mfa/official/start")
async def auth_official_start(request: Request,
                              body: Optional[Dict[str, Any]] = None
                              ) -> Dict[str, Any]:
    """2046 第三条通道：官方 verify-center 验证页。"""
    from .. import verify_official as vo
    body = body or {}
    key = str(body.get("key") or "")
    if not key:
        raise HTTPException(status_code=400, detail="key 必填")
    if not _official_enabled():
        raise HTTPException(status_code=400,
                            detail="官方验证通道未启用，请使用短信或扫码验证")
    ent = _desktop_session(key, request)
    challenge = ent.get("mfa")
    if not challenge:
        raise HTTPException(status_code=400,
                            detail="当前没有待完成的 2046 流程")
    biz = challenge.get("biz_params") or {}
    missing = [k for k in ("std_verify_flow_id", "std_verify_token")
               if not biz.get(k)]
    if missing:
        raise HTTPException(status_code=400, detail={
            "error": "2046 挑战缺少会话绑定字段，无法走官方通道",
            "missing": missing})
    old = _official_of(ent)
    if old is not None:
        try:
            old.stop()
        except Exception:                                   # noqa: BLE001
            pass
    ov = vo.OfficialVerify(ent["sess"], ent["passport"], challenge)
    try:
        info = await asyncio.to_thread(ov.start)
    except Exception as exc:                                # noqa: BLE001
        raise HTTPException(
            status_code=503,
            detail="官方验证组件不可用，已切换短信验证: %s" % str(exc)[:160])
    ttl, _cap = _ds_limits()
    ent["official"] = {"ov": ov, "host": ov.host, "status": "pending"}
    ent["last_active"] = time.time()

    token = info.get("token") or ov.session_token
    public_url = f"/verify-official/?token={token}"

    return {"ok": True, "url": public_url, "port": info.get("port") or 0,
            "verify_ways": ["qr_code_verify", "mobile_sms_verify"],
            "expires_in": int(ttl)}


@router.post("/api/auth/protocol/sms/mfa/official/poll")
async def auth_official_poll(body: Optional[Dict[str, Any]] = None,
                             request: Request = None) -> Dict[str, Any]:
    """只读轮询官方验证状态；重放由 start 时的后台任务完成且只做一次。"""
    body = body or {}
    ent = _desktop_session(str(body.get("key") or ""), request)
    ov = _official_of(ent)
    if ov is None:
        raise HTTPException(status_code=400, detail="当前没有进行中的官方验证")
    snap = ov.poll()
    off = ent.get("official")
    if isinstance(off, dict):
        off["status"] = snap.get("status")
    if snap.get("status") == "success":
        ent["mfa"] = None
    return {"ok": True, **snap}


@router.post("/api/auth/protocol/sms/mfa/official/cancel")
async def auth_official_cancel(body: Optional[Dict[str, Any]] = None,
                               request: Request = None) -> Dict[str, Any]:
    """取消官方验证：停宿主但保留挑战（TTL 内可再次 start）。"""
    body = body or {}
    ent = _desktop_session(str(body.get("key") or ""), request)
    ov = _official_of(ent)
    if ov is None:
        return {"ok": True, "cancelled": True}
    ov.cancel()
    return {"ok": True, "cancelled": True}


@router.post("/api/auth/protocol/sms/retry")
async def auth_protocol_sms_retry(body: Optional[Dict[str, Any]] = None,
                                  request: Request = None) -> Dict[str, Any]:
    """二维码验证通过后重试 sms_login（桌面通道）。"""
    from .. import im_desktop as idd
    body = body or {}
    key = str(body.get("key") or "")
    ent = _desktop_session(key, request)
    uid, is_admin = _actor_of(request)
    challenge = ent.get("mfa")
    if not challenge:
        raise HTTPException(status_code=400,
                            detail="当前没有待验证的 2046 流程")
    pp = ent["passport"]
    ticket = str(challenge.get("_verify_ticket") or "")
    mobile = str(challenge.get("_mobile") or ent.get("mobile") or "")
    extra: Dict[str, Any] = {"passport_mfa_retry_tag": "1"}
    if ticket:
        extra["verify_ticket"] = ticket
    if (challenge.get("_verify") or {}).get("token"):
        extra["std_verify_way"] = "qr_code_verify"
    else:
        extra.setdefault("std_verify_way", "mobile_sms_verify")
    bp = challenge.get("biz_params") or {}
    for k in ("std_verify_flow_id", "std_verify_scene",
              "std_verify_template", "std_verify_token", "std_verify_type"):
        if bp.get(k):
            extra[k] = str(bp[k])
    try:
        r = await pp.sms_login(mobile, str(challenge.get("_code") or ""),
                               extra=extra)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=_sms_err_detail(e))
    d = r.get("data") or {}
    ec = int(d.get("error_code") or 0)
    if ec != 0:
        if ec == 1066:
            raise HTTPException(status_code=400, detail=_expire_mfa(ent))
        raise HTTPException(status_code=400, detail={
            "error": str(d.get("description") or "重试登录失败"),
            "error_code": ec})
    sess: idd.DesktopIMSession = ent["sess"]
    sess.jar = dict(pp.jar)
    try:
        info = await pp.account_info()
        sess.uid = str(info.get("user_id") or info.get("uid") or "")
    except Exception:                                       # noqa: BLE001
        info, sess.uid = {}, ""
    sess.save()
    imp = await _import_desktop_session(sess, mobile, owner_id=uid, is_admin=is_admin)
    acct = str(imp.get("account_id") or "")
    if not acct:
        if int(imp.get("status_code") or 500) == 403:
            raise HTTPException(status_code=403, detail=str(imp.get("error") or "已达账号绑定上限"))
        raise HTTPException(status_code=500, detail={
            "error": "登录成功，但账号未写入账号库，WebUI 不会出现该账号",
            "reason": str(imp.get("error") or "未知原因"),
            "hint": "账号库文件可能不可写或无法解密，请检查 console/data/accounts.json "
                    "与账号页的 store_error 提示",
        })
    return {"ok": True,
            "user": {k: info.get(k) for k in
                     ("user_id", "screen_name", "sec_user_id", "mobile")
                     if info.get(k)},
            "cookie_count": len(sess.jar),
            "has_sessionid": bool(sess.jar.get("sessionid")),
            "account_id": acct,
            "web_ready": bool(imp.get("web_ready")),
            "warning": "" if imp.get("web_ready") else
                       ("桌面短信登录只拿到 IM 会话：账号已保存，但网页能力"
                        "（小黄车/关注列表/我的内容）仍需「扫码登录（协议）」"
                        "补齐 UIFID/webid 后才能用。")}


@router.post("/api/auth/protocol/nudge")
async def auth_protocol_nudge(key: str = "",
                              body: Optional[Dict[str, Any]] = None,
                              request: Request = None) -> Dict[str, Any]:
    """UI 上「我已扫码，立即查询」：打断等待，马上发起一次 check_qrconnect。"""
    from .. import protocol_login as pl
    uid, is_admin = _actor_of(request)
    key = key or str((body or {}).get("key") or "")
    s = pl.get_session(key)
    if not s:
        raise HTTPException(status_code=404, detail="session not found")
    _check_session_owner(getattr(s, "owner_id", ""), uid, is_admin)
    s.nudge = True
    return {"ok": True, "status": s.status}


@router.post("/api/auth/protocol/cancel")
async def auth_protocol_cancel(key: str = "",
                               body: Optional[Dict[str, Any]] = None,
                               request: Request = None) -> Dict[str, Any]:
    from .. import protocol_login as pl
    uid, is_admin = _actor_of(request)
    key = key or str((body or {}).get("key") or "")
    s = pl.get_session(key)
    if s is not None:
        _check_session_owner(getattr(s, "owner_id", ""), uid, is_admin)
    pl.drop_session(key)
    return {"ok": True}


def _free_cdp_port() -> int:
    """分配一个当前空闲的 CDP 调试端口 (本机 127.0.0.1)。

    扫码/交互式登录的 Chrome 都按「端口 → profile 目录」派生隔离; 固定缺省
    端口 (QR 9333 / live 9444) 意味着**同时段的多个登录会话共用同一个
    profile 和同一个调试端口**: 第二个 Chrome 绑不上调试端口, attach 还会
    连到第一个浏览器的 CDP —— 两场登录互相踩 (并发登录互踩的根因)。
    每次分配当前空闲端口后, 各会话拿到各自的 profile, 天然隔离;
    显式传 ``cdp_port`` 的旧用法不受影响。
    """
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# 登录导出 cookie 里, 拿到这些之一才算"真的有登录态" (backend 通道的
# get_qrcode 响应里可能只有装饰性 cookie, 那种直接导入只会造出一条废账号)。
_LOGIN_SESSION_COOKIES = ("sessionid", "sessionid_ss", "sid_tt")


def _has_login_cookie(cookies: Dict[str, str]) -> bool:
    return any((cookies or {}).get(k) for k in _LOGIN_SESSION_COOKIES)


def _qr_fingerprint(body: Dict[str, Any] = None) -> Dict[str, str]:
    """本次扫码出码使用的设备指纹 (F1)。

    * body 可带 ``account_id`` (重登已有账号): 该账号有指纹绑定 → 沿用绑定;
    * 其它任何情况 → 随机生成 (fingerprint.random_fingerprint), 调用方在
      导入阶段把它绑定到 resulting 账号 (仅当该账号尚无绑定时)。

    ⚠ 绝不允许退回到复用"默认账号" fp/verifyFp 的旧行为 —— 共享设备指纹会
      把多个账号在风控面关联成同一设备, 与 G1 物料隔离同理。
    """
    target = str((body or {}).get("account_id") or "").strip()
    return _h().store().login_fingerprint(target or None)


def _default_account():
    """历史 helper (旧扫码流程曾用默认账号的 fp/verifyFp)。

    F1 之后扫码指纹一律走 :func:`_qr_fingerprint`; 本函数仅为兼容保留,
    不再被扫码路径调用。
    """
    try:
        return _h().store().default()
    except Exception:
        return None


def _bind_qr_fingerprint(aid: str, fingerprint: Any) -> None:
    """F1: 把本次扫码会话使用的 (fp, verify_fp) 绑进账号 —— 仅当该账号
    尚无绑定时写入; 已绑定 (重登场景) 保持原绑定不动。失败只记日志键,
    绝不影响扫码导入本身。"""
    if not fingerprint:
        return
    if isinstance(fingerprint, dict):
        fpv, vfpv = fingerprint.get("fp"), fingerprint.get("verify_fp")
    else:
        try:
            fpv, vfpv = fingerprint
        except (TypeError, ValueError):
            return
    fpv, vfpv = str(fpv or ""), str(vfpv or "")
    if not fpv:
        return
    try:
        st = _h().store()
        if st.fingerprint_of(aid) is None:
            st.set_fingerprint(aid, "random", fp=fpv,
                               verify_fp=vfpv or fpv)
    except Exception as e:                                  # noqa: BLE001
        _h()._state.setdefault("_fingerprint_bind_errors", []).append(
            {"account_id": aid, "error": "%s: %s" % (type(e).__name__, e)})


def _import_qr_account(res: Dict[str, Any],
                       label: str = "",
                       fingerprint: Any = None,
                       owner_id: str = "",
                       is_admin: Optional[bool] = None) -> Dict[str, Any]:
    """把扫码导出的 cookie 落进账号库。同 webid/uid 仅在当前租户名下覆盖更新。

    fingerprint (F1): 本次扫码会话使用的 (fp, verify_fp), 仅在该账号尚无
    指纹绑定时写进绑定 —— 保证"后续同一账号再登录使用同一指纹"。
    """
    cookies = dict(res.get("cookies") or {})
    if not cookies:
        return {}
    ud = res.get("user") or {}
    uid = str(res.get("uid") or ud.get("user_id")
              or ud.get("user_id_str") or "")
    default_label = ("扫码-" + (ud.get("screen_name") or uid or "账号")
                     ) if (uid or ud.get("screen_name")) else "扫码账号"
    lbl = (label or default_label)[:60]
    st = _h().store()
    eff_owner = str(owner_id or "").strip()
    if is_admin is None:
        u = _h().get_current_user()
        if not eff_owner:
            eff_owner = str((u or {}).get("id") or "").strip()
        eff_is_admin = bool(
            (u or {}).get("role") == "admin" or (not eff_owner) or eff_owner == "admin"
        )
    else:
        eff_is_admin = bool(is_admin)
    store_owner = eff_owner or "admin"
    candidates = (
        st.list()
        if eff_is_admin
        else [
            x for x in st.list()
            if (getattr(x, "owner_id", "admin") or "admin") == eff_owner
        ]
    )
    # 仅在当前租户名下账号中按 webid / uid 匹配更新（管理员匹配全量），绝不覆盖他人账号
    webid = cookies.get("webid") or ""
    matched = None
    if webid:
        for a in candidates:
            if (a.cookies or {}).get("webid") == webid:
                matched = a
                break
    if matched is None and uid:
        for a in candidates:
            if str((a.sign_material or {}).get("uid") or "") == uid:
                matched = a
                break
    sec_mat = res.get("security_material") if isinstance(res.get("security_material"), dict) else None
    if matched is not None:
        st.update(matched.account_id, cookies=cookies, label=lbl or matched.label,
                  uid=uid or None,
                  security_material=sec_mat,
                  note="扫码登录更新 %s" % time.strftime("%Y-%m-%d %H:%M"))
        st.touch(matched.account_id)
        _bind_qr_fingerprint(matched.account_id, fingerprint)
        _h()._rebind_account_runtime(matched.account_id)
        # 任务 11: 登录后先拉一轮私信, 聊天页立刻有内容
        _kick_im_sync_after_login(matched.account_id, lbl or matched.label)
        return {"account_id": matched.account_id, "label": lbl,
                "updated": True, "cookie_count": len(cookies),
                "uid": uid or matched.sign_material.get("uid")}
    if not eff_is_admin and eff_owner:
        from ..user_auth import check_account_binding_limit
        ok, limit_msg = check_account_binding_limit(eff_owner, len(candidates))
        if not ok:
            raise HTTPException(status_code=403, detail=limit_msg)
    a = st.add(lbl, cookies, uid=uid or None,
               note="扫码登录 %s" % time.strftime("%Y-%m-%d %H:%M"),
               owner_id=store_owner,
               security_material=sec_mat)
    st.touch(a.account_id)
    _bind_qr_fingerprint(a.account_id, fingerprint)
    _h()._rebind_account_runtime(a.account_id)
    # 任务 11: 登录后先拉一轮私信, 聊天页立刻有内容
    _kick_im_sync_after_login(a.account_id, lbl)
    return {"account_id": a.account_id, "label": a.label,
            "updated": False, "cookie_count": len(cookies),
            "uid": uid or a.sign_material.get("uid")}


def _kick_im_sync_after_login(account_id: str, label: str = "") -> None:
    """账号导入/更新后先拉一轮私信, 让「登录后私信不显示」不再停在空态。

    后台任务, 失败只记 event_log, 不打扰扫码流程本身 (任务 11)。
    """
    async def _warm() -> None:
        try:
            await asyncio.sleep(1.5)                       # 等 rebind 收尾
            out = await _h().im_sync(_h().IMSyncIn(
                account_id=account_id,
                conversations=40, messages=100,
                max_conv_pages=3, persist=True))
            await _h()._store().log_event("im.after_login_sync", {
                "account_id": account_id, "label": label,
                "conversations": out.get("conversations"),
                "messages": out.get("messages")})
        except Exception as e:                             # noqa: BLE001
            try:
                await _h()._store().log_event("im.after_login_sync_error", {
                    "account_id": account_id, "label": label,
                    "error": "%s: %s" % (type(e).__name__, e)})
            except Exception:                              # noqa: BLE001
                pass
    try:
        task = asyncio.get_running_loop().create_task(_warm())
        _h()._state.setdefault("_im_warm_tasks", []).append(task)
    except RuntimeError:
        threading.Thread(target=asyncio.run, args=(_warm(),),
                         daemon=True).start()


@router.get("/api/auth/qr/status")
def auth_qr_status(key: str = "", request: Request = None) -> Dict[str, Any]:
    """查扫码进度 (浏览器模式)。

    登录成功时后端已自动把 cookie 导入账号库, 返回里的 ``account_id`` 可直接用。
    """
    uid, is_admin = _actor_of(request)
    raw_snap = _h()._state.get("_qr_snaps", {}).get(key)
    if raw_snap:
        _check_session_owner(raw_snap.get("owner_id"), uid, is_admin)
    task = _h()._state.get("_qr_tasks", {}).get(key)
    snap: Dict[str, Any] = dict(raw_snap or {})
    snap["key"] = key
    snap["running"] = bool(task is not None and not task.done())
    # backend 模式的会话是同步取到的, 直接查注册表
    if not snap or (snap.get("status") in (None, "starting") and not snap["running"]):
        sess = _h().get_session(key)
        if sess is not None:
            _check_session_owner(getattr(sess, "owner_id", ""), uid, is_admin)
            snap = {"key": key, **sess.public()}
            snap["running"] = sess.status in ("new", "scanned")
    return snap


@router.post("/api/auth/qr/cancel")
def auth_qr_cancel(key: str = "", body: Optional[Dict[str, Any]] = None,
                   request: Request = None) -> Dict[str, Any]:
    """取消一次扫码会话 (关掉后台浏览器)。

    ⚠ ``key`` **同时**接受 query 与 JSON body 两种传法。
    写成裸 ``key: str = ""`` 会被 FastAPI 当作 **query** 参数解析,
    前端 ``api.post(path, {key})`` 发的 JSON body 就收不到 → key 为空 →
    取消静默失效 (返回 ``cancelled: false``)。已踩过。
    """
    uid, is_admin = _actor_of(request)
    key = str((body or {}).get("key") or key or "")
    raw_snap = _h()._state.get("_qr_snaps", {}).get(key)
    if raw_snap:
        _check_session_owner(raw_snap.get("owner_id"), uid, is_admin)
    else:
        sess = _h().get_session(key)
        if sess is not None:
            _check_session_owner(getattr(sess, "owner_id", ""), uid, is_admin)
    task = _h()._state.get("_qr_tasks", {}).pop(key, None)
    if task is not None and not task.done():
        task.cancel()
    _h()._state.get("_qr_snaps", {}).pop(key, None)
    return {"key": key, "cancelled": bool(task is not None)}


@router.post("/api/auth/qr/import")
def auth_qr_import(body: Dict[str, Any],
                   request: Request = None) -> Dict[str, Any]:
    """把扫码得到的 cookie 手动导入账号库 (浏览器模式已自动做, 这里给手工兜底)。

    ⚠ 与 :func:`add_account` 用**同一套**空值判定 (全为空白也算空) ——
    两处口径不一致时, 前端某个入口能塞进空账号、另一个不能, 很难查。
    """
    raw_cookies = body.get("cookies")
    if not isinstance(raw_cookies, dict):
        raise HTTPException(status_code=400, detail="cookies 必须为 JSON 对象")
    cookies = {k: v for k, v in raw_cookies.items()
               if str(k).strip() and str(v).strip()}
    if not cookies:
        raise HTTPException(
            status_code=400,
            detail="cookies 不能为空 (全为空白也算空) —— 扫码成功后后端会自动入库, "
                   "这个接口只是手工兜底")
    uid_actor, is_admin = _actor_of(request)
    store_owner = uid_actor or "admin"
    st = _h().store()
    label = str(body.get("label") or "").strip() or ("扫码账号-%s" % time.strftime("%m%d"))
    note = str(body.get("note") or "扫码登录导入")
    req_uid = str(body.get("uid") or "").strip()
    webid = str(cookies.get("webid") or "").strip()
    candidates = (
        st.list()
        if is_admin
        else [
            x for x in st.list()
            if (getattr(x, "owner_id", "admin") or "admin") == uid_actor
        ]
    )
    matched = None
    if webid:
        for acct in candidates:
            if (acct.cookies or {}).get("webid") == webid:
                matched = acct
                break
    if matched is None and req_uid:
        for acct in candidates:
            if str((acct.sign_material or {}).get("uid") or "") == req_uid:
                matched = acct
                break
    if matched is not None:
        a = st.update(matched.account_id, cookies=cookies, label=label,
                      uid=req_uid or None, note=note)
    else:
        if not is_admin and uid_actor:
            from ..user_auth import check_account_binding_limit
            ok_lim, limit_msg = check_account_binding_limit(uid_actor, len(candidates))
            if not ok_lim:
                raise HTTPException(status_code=403, detail=limit_msg)
        a = st.add(label, cookies, uid=req_uid or None,
                   note=note, owner_id=store_owner)
    st.touch(a.account_id)
    _h()._rebind_account_runtime(a.account_id)
    return {"account_id": a.account_id, "label": a.label,
            "cookie_count": len(a.cookies), "public": a.public()}


# ====================================================================== 交互式登录
# 撞 error_code=2046 (风控二次验证) 时的兜底通道。
#
# 2046 的官方处理在 out/acrawler/f_00631d_raw.js:
#   _ = n.sms_code_key;
#   y = 2046===h && _ ? {sms_code_key:_, sms_code_key_not_mix:1} : void 0;
#   sliderView.show({verifyData:d}).then(r => this.request({..., params:{..., isResend:true}, data:n}))
# 也就是弹 rc-verifycenter 的验证 UI (短信/滑块), 通过后把 sms_code_key 拼回
# 原请求重发。逆向它性价比极低 —— **直接让官方页面自己跑这套逻辑**最稳。
@router.post("/api/auth/live/start")
async def auth_live_start(body: Dict[str, Any],
                          request: Request = None) -> Dict[str, Any]:
    """启动交互式登录 (可见浏览器 + 官方登录页)。

    后台跑, 前端用 ``GET /api/auth/live/status?key=`` 轮询。
    登录成功后 cookie **自动导入账号库**。
    """
    from ..auth_live import run_live_login
    key = uuid.uuid4().hex
    # 未显式指定 CDP 端口时, 给这次登录分配一个当次空闲端口:
    # profile 目录按端口派生 → 每场登录一个独立浏览器会话/独立设备物料,
    # 多账号并发/先后登录不再共用 9444 的同一个 profile (旧 profile 里的
    # 上一个账号登录态会被误判成"这次登录成功"而写错账号)。
    port = _parse_cdp_port(body.get("cdp_port"))
    owner_id, is_admin = _actor_of(request)
    snap: Dict[str, Any] = {"status": "starting", "message": "正在启动浏览器",
                            "key": key, "cdp_port": port, "owner_id": owner_id}
    _h()._state.setdefault("_live_snaps", {})[key] = snap

    async def _worker() -> None:
        def on(s: Dict[str, Any]) -> None:
            snap.clear()
            snap.update(s)
            snap["key"] = key
            snap["owner_id"] = owner_id
        try:
            res = await run_live_login(
                port=port,
                timeout=float(body.get("timeout") or 300.0),
                reset_profile=_h()._as_bool_or_400(body.get("reset_profile"),
                                              "reset_profile", False),
                on_update=on)
            snap.clear()
            snap.update(res)
            snap["key"] = key
            snap["owner_id"] = owner_id
            if res.get("ok") and res.get("cookies"):
                if _has_login_cookie(res["cookies"]):
                    imported = _import_qr_account(
                        res, str(body.get("label") or "") or None,
                        owner_id=owner_id, is_admin=is_admin)
                    if isinstance(imported, dict) and imported.get("account_id"):
                        snap["account_id"] = imported["account_id"]
                else:
                    snap.update({"status": "error", "ok": False,
                                 "message": "浏览器已拿到 cookie 但没有会话 cookie "
                                            "(sessionid), 未导入账号库"})
            else:
                try:
                    await _h()._store().log_event("auth.live_no_import", {
                        "key": key, "cdp_port": port,
                        "status": res.get("status"),
                        "message": str(res.get("message") or "")[:200],
                        "stale_session": bool(res.get("stale_session"))})
                except Exception:                       # noqa: BLE001
                    pass
        except Exception as e:                          # pragma: no cover
            snap.clear()
            snap.update({"status": "error", "ok": False,
                         "key": key, "owner_id": owner_id,
                         "message": "异常: %s" % e, "error": str(e)})

    task = asyncio.create_task(_worker())
    _h()._state.setdefault("_live_tasks", {})[key] = task
    return {"key": key, "status": "starting", "cdp_port": port,
            "message": "正在启动浏览器，稍后轮询 /api/auth/live/status 看进度"}


@router.get("/api/auth/live/status")
def auth_live_status(key: str = "", request: Request = None) -> Dict[str, Any]:
    """查交互式登录进度。含 ``screenshot_b64`` (页面实时截图, jpeg)。"""
    raw_snap = _h()._state.get("_live_snaps", {}).get(key)
    if not raw_snap:
        return {"key": key, "status": "unknown"}
    snap = dict(raw_snap)

    user_id, is_admin = _actor_of(request)
    _check_session_owner(snap.get("owner_id"), user_id, is_admin)

    task = _h()._state.get("_live_tasks", {}).get(key)
    if task is not None and task.done():
        try:
            task.result()
        except Exception:
            pass
    snap.setdefault("key", key)
    snap.setdefault("status", "unknown")
    if "cookies" in snap:
        cookies_val = snap.pop("cookies")
        snap["cookie_count"] = len(cookies_val) if isinstance(cookies_val, dict) else 0
    return snap


@router.post("/api/auth/live/cancel")
def auth_live_cancel(key: str = "",
                     body: Optional[Dict[str, Any]] = None,
                     request: Request = None) -> Dict[str, Any]:
    """取消交互式登录 (关掉浏览器)。**保留 profile** —— 里面存着设备指纹。

    ⚠ ``key`` 同时接受 query 与 JSON body (同 :func:`auth_qr_cancel` 的坑)。
    """
    key = str((body or {}).get("key") or key or "")
    raw_snap = _h()._state.get("_live_snaps", {}).get(key)
    if raw_snap:
        user_id, is_admin = _actor_of(request)
        _check_session_owner(raw_snap.get("owner_id"), user_id, is_admin)

    task = _h()._state.get("_live_tasks", {}).pop(key, None)
    if task is not None and not task.done():
        task.cancel()
    _h()._state.get("_live_snaps", {}).pop(key, None)
    return {"key": key, "cancelled": bool(task is not None)}


class AuthLoginIn(BaseModel):
    username: str
    password: str

class AuthRegisterIn(BaseModel):
    username: str
    password: str

class ChangePasswordIn(BaseModel):
    old_password: str
    new_password: str

class AdminCreateUserIn(BaseModel):
    username: str
    password: str
    role: str = "user"
    note: str = ""
    vip_level: int = 0
    vip_days: Optional[int] = None

class AdminUpdateUserIn(BaseModel):
    role: Optional[str] = None
    status: Optional[str] = None
    note: Optional[str] = None
    password: Optional[str] = None

class AdminUpdateUserVipIn(BaseModel):
    vip_level: int = 0
    duration_days: Optional[int] = None
    expire_at: Optional[float] = None
    custom_quota: Optional[int] = None
    custom_max_accounts: Optional[int] = None
    reset_today_quota: bool = False


@router.post("/api/auth/login")
def auth_login(b: AuthLoginIn, request: Request) -> Dict[str, Any]:
    """SaaS 租户用户登录。"""
    from ..user_auth import authenticate_user, create_user_token
    from ..audit_log import record_audit
    from ..login_guard import (check_locked, is_default_seed_password,
                               record_fail, record_success)
    # P1-1: 先查锁定再验密 —— 爆破者即使试中密码也拿不到 token。
    ip = getattr(getattr(request, "client", None), "host", None) or "unknown"
    remain = check_locked(ip, b.username)
    if remain is not None:
        record_audit(
            user_id="anonymous",
            username=b.username,
            role="guest",
            action_group="AUTH",
            action_name="USER_LOGIN_LOCKED",
            target_res=b.username,
            status="REJECTED",
            details={"reason": "失败次数过多, 处于锁定期", "remain_s": remain},
            request=request,
        )
        raise HTTPException(status_code=429, detail="尝试次数过多, 账号已锁定, 请 %d 秒后重试" % remain)
    u = authenticate_user(b.username, b.password)
    if not u:
        # P1-1: 按 (ip, username) 记失败, 5 次锁 15 分钟并指数退避
        record_fail(ip, b.username)
        record_audit(
            user_id="anonymous",
            username=b.username,
            role="guest",
            action_group="AUTH",
            action_name="USER_LOGIN_FAILED",
            target_res=b.username,
            status="FAILED",
            details={"reason": "用户名或密码错误，或账号已被禁用"},
            request=request,
        )
        raise HTTPException(status_code=400, detail="用户名或密码错误，或账号已被禁用")
    record_success(ip, b.username)
    token = create_user_token(u["id"])
    record_audit(
        user_id=u["id"],
        username=u["username"],
        role=u.get("role", "user"),
        action_group="AUTH",
        action_name="USER_LOGIN",
        target_res=u["id"],
        status="SUCCESS",
        details={"vip_badge": u.get("vip_badge")},
        request=request,
    )
    resp = {
        "ok": True,
        "token": token,
        "user": u,
    }
    # P1-1: 播种默认口令仅提示不阻断 —— 现网 admin/admin123456 仍在用,
    # 强制改密会锁死本人; 这里给前端一个提醒信号并留审计痕迹。
    if is_default_seed_password(b.username):
        resp["password_warning"] = True
        record_audit(
            user_id=u["id"],
            username=u["username"],
            role=u.get("role", "user"),
            action_group="AUTH",
            action_name="DEFAULT_PASSWORD_WARNING",
            target_res=u["id"],
            status="WARNING",
            request=request,
        )
    return resp


@router.post("/api/auth/register")
def auth_register(b: AuthRegisterIn, request: Request) -> Dict[str, Any]:
    """SaaS 新用户注册。"""
    from ..user_auth import create_user, create_user_token
    from ..audit_log import record_audit
    from ..login_guard import register_quota_consume
    # P2-16: 注册按 IP 限速 (尝试即占格), 缓解批量注册刷 AI 配额的脚本攻击面
    ip = getattr(getattr(request, "client", None), "host", None) or "unknown"
    remain = register_quota_consume(ip)
    if remain is not None:
        record_audit(
            user_id="anonymous",
            username=b.username,
            role="guest",
            action_group="AUTH",
            action_name="USER_REGISTER_RATE_LIMITED",
            target_res=b.username,
            status="REJECTED",
            details={"reason": "同 IP 注册过于频繁", "remain_s": remain},
            request=request,
        )
        raise HTTPException(status_code=429, detail="注册过于频繁, 请 %d 秒后重试" % remain)
    try:
        u = create_user(b.username, b.password, role="user", vip_level=0)
    except ValueError as e:
        record_audit(
            user_id="anonymous",
            username=b.username,
            role="guest",
            action_group="AUTH",
            action_name="USER_REGISTER_FAILED",
            target_res=b.username,
            status="FAILED",
            details={"reason": str(e)},
            request=request,
        )
        raise HTTPException(status_code=400, detail=str(e))
    token = create_user_token(u["id"])
    record_audit(
        user_id=u["id"],
        username=u["username"],
        role=u.get("role", "user"),
        action_group="AUTH",
        action_name="USER_REGISTER",
        target_res=u["id"],
        status="SUCCESS",
        details={"vip_badge": u.get("vip_badge")},
        request=request,
    )
    return {
        "ok": True,
        "token": token,
        "user": u,
    }


@router.get("/api/auth/me")
def auth_me(request: Request) -> Dict[str, Any]:
    """获取当前登录用户信息 (包含最新会员等级与可用配额)。"""
    u = _h()._current_user(request)
    return {"user": u}


@router.post("/api/auth/change_password")
def auth_change_password(b: ChangePasswordIn, request: Request) -> Dict[str, Any]:
    """当前用户修改自身密码。"""
    from ..user_auth import authenticate_user, update_user_password
    from ..audit_log import record_audit
    from ..login_guard import check_locked, record_fail, record_success
    u = _h()._current_user(request)
    ip = getattr(getattr(request, "client", None), "host", None) or "unknown"
    guard_key = f"chpwd:{u['id']}"
    remain = check_locked(ip, guard_key)
    if remain is not None:
        record_audit(
            user_id=u["id"],
            username=u["username"],
            role=u.get("role", "user"),
            action_group="AUTH",
            action_name="PASSWORD_CHANGE_LOCKED",
            target_res=u["id"],
            status="REJECTED",
            details={"reason": "原密码错误次数过多，处于锁定期", "remain_s": remain},
            request=request,
        )
        raise HTTPException(status_code=429, detail="原密码尝试次数过多，已临时锁定，请 %d 秒后重试" % remain)
    auth_check = authenticate_user(u["username"], b.old_password)
    if not auth_check:
        record_fail(ip, guard_key)
        record_audit(
            user_id=u["id"],
            username=u["username"],
            role=u.get("role", "user"),
            action_group="AUTH",
            action_name="PASSWORD_CHANGE_FAILED",
            target_res=u["id"],
            status="FAILED",
            details={"reason": "原密码不正确"},
            request=request,
        )
        raise HTTPException(status_code=400, detail="原密码不正确")
    record_success(ip, guard_key)
    try:
        update_user_password(u["id"], b.new_password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    record_audit(
        user_id=u["id"],
        username=u["username"],
        role=u.get("role", "user"),
        action_group="AUTH",
        action_name="PASSWORD_CHANGE",
        target_res=u["id"],
        status="SUCCESS",
        request=request,
    )
    return {"ok": True, "message": "密码修改成功"}


@router.get("/api/auth/status")
def auth_status() -> Dict[str, Any]:
    """查询控制台鉴权状态 (P2-17: 不再公开用户数, 收敛部署侦察面)。"""
    from ..auth import auth_enabled
    return {
        "auth_enabled": auth_enabled(),
    }


@router.get("/api/admin/users")
def admin_list_users(request: Request) -> Dict[str, Any]:
    """管理员列出所有 SaaS 用户及关联的账号统计。"""
    _h()._require_admin(request)
    from ..user_auth import list_users
    users = list_users()
    all_accounts = _h().store().list()
    counts: Dict[str, int] = {}
    for a in all_accounts:
        oid = getattr(a, "owner_id", "admin") or "admin"
        counts[oid] = counts.get(oid, 0) + 1
    for u in users:
        u["account_count"] = counts.get(u["id"], 0)
    return {"users": users}


@router.post("/api/admin/users")
def admin_create_user(b: AdminCreateUserIn, request: Request) -> Dict[str, Any]:
    """管理员手动创建新用户。"""
    _h()._require_admin(request)
    admin_u = _h()._current_user(request)
    from ..user_auth import create_user
    from ..audit_log import record_audit
    try:
        u = create_user(
            b.username, b.password, role=b.role, note=b.note,
            vip_level=b.vip_level, vip_days=b.vip_days
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    record_audit(
        user_id=admin_u["id"],
        username=admin_u["username"],
        role="admin",
        action_group="ADMIN",
        action_name="ADMIN_CREATE_USER",
        target_res=f"{u['username']}({u['id']})",
        status="SUCCESS",
        details={"created_user": u["username"], "role": b.role, "vip_level": b.vip_level},
        request=request,
    )
    return {"ok": True, "user": u}


@router.patch("/api/admin/users/{user_id}")
def admin_update_user(user_id: str, b: AdminUpdateUserIn, request: Request) -> Dict[str, Any]:
    """管理员修改用户信息、启用/禁用、或重置密码。"""
    _h()._require_admin(request)
    admin_u = _h()._current_user(request)
    from ..user_auth import update_user_profile, update_user_password
    from ..audit_log import record_audit
    if b.password:
        try:
            update_user_password(user_id, b.password)
            record_audit(
                user_id=admin_u["id"],
                username=admin_u["username"],
                role="admin",
                action_group="ADMIN",
                action_name="ADMIN_RESET_PASSWORD",
                target_res=user_id,
                status="SUCCESS",
                request=request,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    try:
        u = update_user_profile(user_id, role=b.role, status=b.status, note=b.note)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not u:
        raise HTTPException(status_code=404, detail="用户不存在")
    record_audit(
        user_id=admin_u["id"],
        username=admin_u["username"],
        role="admin",
        action_group="ADMIN",
        action_name="ADMIN_UPDATE_USER",
        target_res=f"{u['username']}({user_id})",
        status="SUCCESS",
        details={"role": b.role, "status": b.status, "note": b.note},
        request=request,
    )
    return {"ok": True, "user": u}


@router.delete("/api/admin/users/{user_id}")
def admin_delete_user(user_id: str, request: Request) -> Dict[str, Any]:
    """管理员删除用户并级联清理其名下账号。"""
    _h()._require_admin(request)
    admin_u = _h()._current_user(request)
    from ..user_auth import delete_user
    from ..audit_log import record_audit
    try:
        ok = delete_user(user_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="用户不存在")
    st = _h().store()
    user_accts = [a for a in st.list() if getattr(a, "owner_id", "admin") == user_id]
    for a in user_accts:
        try:
            st.delete(a.account_id)
        except Exception:
            pass
    record_audit(
        user_id=admin_u["id"],
        username=admin_u["username"],
        role="admin",
        action_group="ADMIN",
        action_name="ADMIN_DELETE_USER",
        target_res=user_id,
        status="SUCCESS",
        details={"accounts_deleted": len(user_accts)},
        request=request,
    )
    return {"ok": True, "deleted": user_id, "accounts_deleted": len(user_accts)}


@router.get("/api/user/vip")
def get_user_vip_api(request: Request) -> Dict[str, Any]:
    """获取当前登录用户的会员等级、特权配额与等级对比。"""
    from ..user_auth import get_user_vip_profile
    u = _h()._current_user(request)
    prof = get_user_vip_profile(u["id"])
    return {"ok": True, "vip": prof}


@router.patch("/api/admin/users/{user_id}/vip")
def admin_set_user_vip_api(user_id: str, b: AdminUpdateUserVipIn, request: Request) -> Dict[str, Any]:
    """管理员调整租户的 VIP 会员等级、有效期与配额上限。"""
    _h()._require_admin(request)
    from ..user_auth import admin_update_user_vip
    from ..audit_log import record_audit
    admin_u = _h()._current_user(request)
    try:
        updated = admin_update_user_vip(
            user_id=user_id,
            vip_level=b.vip_level,
            duration_days=b.duration_days,
            expire_at=b.expire_at,
            custom_quota=b.custom_quota,
            custom_max_accounts=b.custom_max_accounts,
            reset_today_quota=b.reset_today_quota,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not updated:
        raise HTTPException(status_code=404, detail="用户不存在")

    record_audit(
        user_id=admin_u["id"],
        username=admin_u["username"],
        role="admin",
        action_group="VIP",
        action_name="VIP_GRADE_UPDATE",
        target_res=f"{updated['username']}({user_id})",
        status="SUCCESS",
        details={
            "target_user": updated["username"],
            "new_vip_level": b.vip_level,
            "vip_badge": updated.get("vip_badge"),
            "daily_quota": updated.get("quota_daily_limit"),
            "max_accounts": updated.get("max_accounts"),
            "reset_quota": b.reset_today_quota,
        },
        request=request,
    )
    return {"ok": True, "user": updated}

class AdminBatchUserVipIn(BaseModel):
    user_ids: List[str]
    vip_level: int = 0
    duration_days: Optional[int] = 30
    expire_at: Optional[float] = None
    custom_quota: Optional[int] = None
    custom_max_accounts: Optional[int] = None
    reset_today_quota: bool = False


class AdminBatchUserStatusIn(BaseModel):
    user_ids: List[str]
    status: str = "active"


class AdminBatchResetQuotaIn(BaseModel):
    user_ids: List[str]


@router.post("/api/admin/users/batch_vip")
def admin_batch_set_user_vip_api(b: AdminBatchUserVipIn, request: Request) -> Dict[str, Any]:
    """管理员批量配置租户的 VIP 会员等级与特权配额"""
    _h()._require_admin(request)
    from ..user_auth import admin_update_user_vip
    from ..audit_log import record_audit
    admin_u = _h()._current_user(request)
    success_count = 0
    errors = []

    for uid in b.user_ids:
        try:
            updated = admin_update_user_vip(
                user_id=uid,
                vip_level=b.vip_level,
                duration_days=b.duration_days,
                expire_at=b.expire_at,
                custom_quota=b.custom_quota,
                custom_max_accounts=b.custom_max_accounts,
                reset_today_quota=b.reset_today_quota,
            )
            if updated:
                success_count += 1
        except Exception as e:
            errors.append({"user_id": uid, "error": str(e)})

    record_audit(
        user_id=admin_u["id"],
        username=admin_u["username"],
        role="admin",
        action_group="VIP",
        action_name="BATCH_VIP_UPDATE",
        target_res=f"{success_count}_users",
        status="SUCCESS" if success_count > 0 else "FAILED",
        details={
            "user_count": len(b.user_ids),
            "success_count": success_count,
            "new_vip_level": b.vip_level,
            "duration_days": b.duration_days,
            "reset_quota": b.reset_today_quota,
            "errors": errors,
        },
        request=request,
    )
    return {"ok": True, "success_count": success_count, "total": len(b.user_ids), "errors": errors}


@router.post("/api/admin/users/batch_status")
def admin_batch_set_user_status_api(b: AdminBatchUserStatusIn, request: Request) -> Dict[str, Any]:
    """管理员批量启用/禁用租户"""
    _h()._require_admin(request)
    if b.status not in ("active", "disabled"):
        raise HTTPException(status_code=400, detail="status 必须为 active 或 disabled")
    from ..user_auth import update_user_profile, get_user_by_id
    from ..audit_log import record_audit
    admin_u = _h()._current_user(request)
    success_count = 0

    for uid in b.user_ids:
        u = get_user_by_id(uid)
        if u and u.get("username") != "admin" and u.get("id") != "admin":
            try:
                updated = update_user_profile(uid, status=b.status)
                if updated:
                    success_count += 1
            except ValueError:
                pass

    record_audit(
        user_id=admin_u["id"],
        username=admin_u["username"],
        role="admin",
        action_group="ACCOUNT",
        action_name="BATCH_STATUS_UPDATE",
        target_res=f"{success_count}_users",
        status="SUCCESS",
        details={"status": b.status, "success_count": success_count, "total": len(b.user_ids)},
        request=request,
    )
    return {"ok": True, "success_count": success_count, "total": len(b.user_ids)}


@router.post("/api/admin/users/batch_reset_quota")
def admin_batch_reset_quota_api(b: AdminBatchResetQuotaIn, request: Request) -> Dict[str, Any]:
    """管理员批量重置租户今日已用配额"""
    _h()._require_admin(request)
    from ..user_auth import reset_user_today_quota
    from ..audit_log import record_audit
    admin_u = _h()._current_user(request)
    success_count = 0

    for uid in b.user_ids:
        try:
            if reset_user_today_quota(uid):
                success_count += 1
        except Exception:
            pass

    record_audit(
        user_id=admin_u["id"],
        username=admin_u["username"],
        role="admin",
        action_group="VIP",
        action_name="BATCH_QUOTA_RESET",
        target_res=f"{success_count}_users",
        status="SUCCESS",
        details={"success_count": success_count, "total": len(b.user_ids)},
        request=request,
    )
    return {"ok": True, "success_count": success_count, "total": len(b.user_ids)}


class PcSessionIn(BaseModel):
    appdata: Optional[str] = None
    account_id: Optional[str] = None
    label: Optional[str] = None
    dry_run: Annotated[bool, BeforeValidator(
        bool_parser("dry_run", True))] = True


@router.post("/api/auth/pc/probe")
async def auth_pc_probe(request: Request,
                        b: Optional[PcSessionIn] = None) -> Dict[str, Any]:
    """读取本机抖音 PC 客户端 Cookie 并做只读校验（不导入）。

    W4b: 客户端运行时 Cookies 库被独占锁定, 读不到活库时自动
    回退最新可读快照 ( Cookies.bak_* ), 并在结果里告知来源与可能的滞后。
    """
    _h()._require_admin(request)
    from ..pc_session import (PCSessionError, read_pc_cookies_any,
                              uid_from_cookies, validate)
    b = b or PcSessionIn()
    try:
        src = read_pc_cookies_any(b.appdata)
        cookies = src["cookies"]
    except PCSessionError as e:
        return {"ok": False, "code": "pc_cookie_unavailable",
                "error": str(e),
                "hint": ("请确认抖音 PC 客户端已安装并登录；"
                         "若提示 v20 App-Bound，请改用官方页面 SDK 扫码登录;"
                         "若客户端正在运行, 关闭后再试一次 (活库读取需要客户端退出)")}
    res = await validate(cookies, uid_from_cookies(cookies))
    out = {"ok": bool(res.get("ok")), "code": res.get("code"),
           "uid": res.get("uid"), "cookie_count": len(cookies),
           "heartbeat": res.get("heartbeat"), "im": res.get("im"),
           "detail": res.get("detail"),
           "pc_source": str(src.get("source") or ""),
           "hint": ("PC 客户端会话可用，可导入" if res.get("ok")
                    else "PC 客户端会话也未被 IM 接受；请先在客户端重新登录")}
    if str(src.get("source") or "").startswith("snapshot:"):
        out["hint"] = (
            "当前读到的是快照 (%s) —— 客户端运行中锁住了活库; "
            "快照可能滞后于客户端会话" % src.get("source"))
    return out


@router.post("/api/auth/pc/import")
async def auth_pc_import(request: Request,
                         b: Optional[PcSessionIn] = None) -> Dict[str, Any]:
    """读取 PC Cookie → 只读校验 → 按 uid 合并进账号库。

    W4b: 活库被客户端锁住时自动回退最新快照 (结果带 pc_source 与提示)。
    """
    _h()._require_admin(request)
    from ..pc_session import (PCSessionError, import_session, read_pc_cookies_any,
                              uid_from_cookies, validate)
    b = b or PcSessionIn()
    try:
        src = read_pc_cookies_any(b.appdata)
        cookies = src["cookies"]
    except PCSessionError as e:
        return {"ok": False, "code": "pc_cookie_unavailable",
                "error": str(e),
                "hint": "请确认 PC 客户端已登录；v20 App-Bound 时改用官方页面扫码。"}
    uid = uid_from_cookies(cookies)
    res = await validate(cookies, uid)
    # PC 的 PhoneResumeUidCacheV1 不是 uid；以 IM 会话 ID 里的 self uid 为准。
    uid = str(res.get("uid") or uid)
    out_extra: Dict[str, Any] = {}
    if str(src.get("source") or "").startswith("snapshot:"):
        out_extra["pc_source"] = src.get("source")
        out_extra["note"] = ("活 Cookie 库被运行中的客户端锁定, 本次读到"
                             "最新快照 %s (可能滞后)" % src.get("source"))
    if not res.get("ok"):
        return {"ok": False, "code": res.get("code"),
                "uid": uid, "cookie_count": len(cookies),
                "heartbeat": res.get("heartbeat"), "im": res.get("im"),
                "detail": res.get("detail"), **out_extra,
                "hint": "校验未通过，未写入账号库；请先在 PC 客户端重新登录"}
    plan = import_session(cookies, account_id=b.account_id, label=b.label,
                          uid=uid,
                          dry_run=_h()._as_bool_or_400(b.dry_run, "dry_run", True))
    plan.update({"ok": True, "validate": res, **out_extra})
    return plan
