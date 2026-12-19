# -*- coding: utf-8 -*-
"""纯 SaaS 核心认证、会员配额与多租户管理路由（从 console/routes/auth.py 剥离）。

本模块不包含任何抖音/第三方社交平台协议代码，仅承接 SaaS 平台核心账号治理：
  * 租户登录 / 注册 / 当前用户 / 改密 / 鉴权状态 (`/api/auth/{login,register,me,change_password,status}`)
  * 会员等级与配额 (`/api/user/vip`)
  * 管理员租户 CRUD 与批量治理 (`/api/admin/users*`)
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter()


def _h():
    """运行期取宿主模块：测试 monkeypatch apimod 的全局名必须生效。"""
    from .. import api as _api
    return _api


__all__ = [
    "router",
    "AuthLoginIn",
    "AuthRegisterIn",
    "ChangePasswordIn",
    "AdminCreateUserIn",
    "AdminUpdateUserIn",
    "AdminUpdateUserVipIn",
    "AdminBatchUserVipIn",
    "AdminBatchUserStatusIn",
    "AdminBatchResetQuotaIn",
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
    "admin_batch_set_user_vip_api",
    "admin_batch_set_user_status_api",
    "admin_batch_reset_quota_api",
]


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


@router.post("/api/auth/login")
def auth_login(b: AuthLoginIn, request: Request) -> Dict[str, Any]:
    """SaaS 租户用户登录。"""
    from ..user_auth import (authenticate_user, create_user_token,
                             is_seed_or_initial_admin_password)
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
    # 首启密码不再使用硬编码默认值；未配置时由 user_auth 生成并保存随机密码。
    if is_default_seed_password(b.username) or is_seed_or_initial_admin_password(b.username, b.password):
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
