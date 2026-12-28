# -*- coding: utf-8 -*-
"""统一多平台业务操作路由 (`/api/platforms/{platform_id}/*`)。

接口清单
--------
* ``POST /api/platforms/{platform_id}/parse`` — 统一多平台内容解析（支持 B站 / 小红书 / 抖音；
  强制鉴权、跨租户账号 403 拦截、每日配额原子扣减 429、可选自动落本地资料库）。
* ``POST /api/platforms/{platform_id}/check_account`` — 统一多平台账号登录态探测（强制租户
  归属校验 403 与平台匹配校验 400，零 Cookie 明文泄露）。
* ``GET  /api/platforms/{platform_id}/capabilities`` — 返回平台规格、已注册命名空间事件与
  支持的操作清单。
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .. import accounts as acc_mod
from .. import events as ev_mod
from .. import user_auth as user_auth_mod
from ..platforms import get_platform_registry, normalize_platform_id

router = APIRouter(prefix="/api/platforms", tags=["platform_ops"])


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


class PlatformParseIn(BaseModel):
    target: str = ""
    account_id: Optional[str] = None
    save_to_library: bool = True


class PlatformCheckAccountIn(BaseModel):
    account_id: str = ""


def _actor_from_request(request: Request) -> tuple[str, bool, bool, Dict[str, Any]]:
    """返回 ``(owner_id, is_admin, authenticated, user_dict)``（fail-closed）。"""
    from ..auth import current_user_var

    u = current_user_var.get()
    if not u and request is not None:
        try:
            u = request.scope.get("state", {}).get("user")
        except Exception:
            u = None
    if not isinstance(u, dict):
        return "", False, False, {}
    role = str(u.get("role") or "").strip().lower()
    uid = str(u.get("id") or "").strip()
    is_admin = role == "admin"
    if is_admin and not uid:
        uid = "admin"
    if not uid and not is_admin:
        return "", False, False, {}
    return uid, is_admin, True, u


def _get_db_store() -> Any:
    """尝试获取控制台 SQLite Store 实例（未初始化时返回 None，不崩溃）。"""
    try:
        from .. import api as api_mod

        st = api_mod._state.get("store")
        if st is not None:
            return st
        if hasattr(api_mod, "_store"):
            return api_mod._store()
    except Exception:
        pass
    return None


def _save_result_to_library(pid: str, result: Dict[str, Any]) -> bool:
    """将解析成功的多平台内容幂等落库（兼容有无 ``platform=`` 关键字参数的新旧 Store）。"""
    if not result.get("ok"):
        return False
    db_st = _get_db_store()
    upsert = getattr(db_st, "library_upsert_sync", None) if db_st is not None else None
    if not callable(upsert):
        return False

    item_id = str(result.get("item_id") or "").strip()
    if not item_id:
        return False
    kind = str(result.get("content_type") or "video").strip() or "video"
    title = str(result.get("title") or result.get("desc") or "")[:200]
    source = f"platform_ops:{pid}"
    try:
        upsert(kind, item_id, title, result, source, platform=pid)
        return True
    except TypeError:
        try:
            upsert(kind, item_id, title, result, source)
            return True
        except Exception:
            return False
    except Exception:
        return False


def _publish_capture_event(pid: str, account_id: str, result: Dict[str, Any]) -> None:
    """尽力发布平台内容采集事件（事件总线未初始化时静默跳过）。"""
    if not result.get("ok"):
        return
    try:
        from .. import api as api_mod

        bus = api_mod._state.get("bus")
        if bus is None or not hasattr(bus, "publish"):
            return
        if pid == "bilibili" and result.get("content_type") == "video":
            bus.publish(
                ev_mod.Event.make(
                    "bilibili.video.captured",
                    {
                        "account_id": account_id,
                        "bvid": str(result.get("bvid") or result.get("item_id") or ""),
                        "aid": result.get("aid") or 0,
                        "title": str(result.get("title") or ""),
                    },
                    source="platform_ops",
                    account_id=account_id or None,
                )
            )
        elif pid == "xiaohongshu":
            bus.publish(
                ev_mod.Event.make(
                    "xhs.note.captured",
                    {
                        "account_id": account_id,
                        "note_id": str(result.get("item_id") or ""),
                        "title": str(result.get("title") or ""),
                        "author_id": str((result.get("author") or {}).get("uid") or ""),
                    },
                    source="platform_ops",
                    account_id=account_id or None,
                )
            )
    except Exception:
        pass


def _resolve_account_for_op(
    *,
    platform_id: str,
    account_id: Optional[str],
    owner_id: str,
    is_admin: bool,
    require_account: bool = False,
) -> Any:
    """查找并校验目标账号的租户归属与平台归属（fail-closed）。"""
    st = acc_mod.store()
    aid = (account_id or "").strip()
    if aid:
        try:
            acct = st.get(aid)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"未找到账号: {aid}")
        acct_owner = (getattr(acct, "owner_id", "admin") or "admin").strip()
        if not is_admin and acct_owner != owner_id:
            raise HTTPException(status_code=403, detail=f"无权操作此账号: {aid}")
        acct_plat = normalize_platform_id(getattr(acct, "platform", "douyin"))
        if acct_plat != platform_id:
            raise HTTPException(
                status_code=400,
                detail=f"账号 {aid} 属于平台 {acct_plat}，与请求的平台 {platform_id} 不匹配",
            )
        return acct

    if require_account:
        raise HTTPException(status_code=400, detail="account_id 不能为空")

    return st.default(owner_id=owner_id, is_admin=is_admin, platform=platform_id)


def _parse_douyin_target(target: str, acct: Any) -> Dict[str, Any]:
    """委托现有抖音协议栈完成统一结构化解析。"""
    st = acc_mod.store()
    used_acct = acct
    if used_acct is None:
        used_acct = st.default(owner_id="admin", is_admin=False, platform="douyin") or next(
            (
                a
                for a in st.list(platform="douyin")
                if (getattr(a, "owner_id", "admin") or "admin") == "admin" and getattr(a, "enabled", True)
            ),
            None,
        )
    if used_acct is None:
        raise HTTPException(
            status_code=409,
            detail="尚未导入任何可用抖音账号，请先在「账号」页导入 Cookie",
        )

    client = acc_mod.AccountClient.build(used_acct)
    try:
        from .. import api as api_mod
    except Exception:
        api_mod = None

    aweme_id = target if target.isdigit() else ""
    if not aweme_id and api_mod is not None:
        try:
            share_match = api_mod._match_target(target, "aweme")
            aweme_id = str(getattr(share_match, "aweme_id", "") or "")
            if not aweme_id:
                aweme_id = str(api_mod._resolve_share_id(target) or "")
        except Exception:
            aweme_id = ""

    try:
        if aweme_id:
            aw = client.detail(aweme_id)
        elif hasattr(client, "detail_by_short_url"):
            aw = client.detail_by_short_url(target)
        else:
            aw = client.detail(target)
    except HTTPException:
        raise
    except Exception as exc:
        return {
            "ok": False,
            "platform": "douyin",
            "content_type": "video",
            "item_id": aweme_id,
            "error": f"抖音解析失败 ({type(exc).__name__}): {str(exc)[:180]}",
        }

    if api_mod is not None and hasattr(api_mod, "_require_aweme") and hasattr(api_mod, "_slim_aweme"):
        aw = api_mod._require_aweme(client, aw, aweme_id or target, account_id=used_acct.account_id)
        slim = api_mod._slim_aweme(aw)
    else:
        slim = aw if isinstance(aw, dict) else {}

    item_id = str(slim.get("aweme_id") or aweme_id or "")
    author = slim.get("author") if isinstance(slim.get("author"), dict) else {}
    desc = str(slim.get("desc") or "")
    return {
        "ok": bool(item_id or desc),
        "platform": "douyin",
        "content_type": "image_text" if slim.get("has_images") else "video",
        "item_id": item_id,
        "title": desc[:120],
        "desc": desc,
        "cover": str(slim.get("cover") or ""),
        "url": f"https://www.douyin.com/video/{item_id}" if item_id else target,
        "author": {
            "uid": str(author.get("uid") or slim.get("author_uid") or ""),
            "name": str(author.get("nickname") or slim.get("author_name") or ""),
            "avatar": str(author.get("avatar") or ""),
        },
        "stats": {
            "likes": int(slim.get("digg_count") or 0),
            "comments": int(slim.get("comment_count") or 0),
            "favorites": int(slim.get("collect_count") or 0),
            "shares": int(slim.get("share_count") or 0),
        },
        "aweme": slim,
    }


@router.post("/{platform_id}/parse")
def platform_parse(
    platform_id: str,
    body: PlatformParseIn,
    request: Request,
) -> Dict[str, Any]:
    """统一多平台内容解析入口（B站 / 小红书 / 抖音 / 扩展平台）。"""
    owner_id, is_admin, authed, _user = _actor_from_request(request)
    if not authed:
        raise HTTPException(status_code=401, detail="请先登录账号")

    pid = normalize_platform_id(platform_id, default="")
    reg = get_platform_registry()
    adapter = reg.get(pid) if reg.has(pid) else None
    if adapter is None:
        raise HTTPException(status_code=404, detail=f"未找到平台: {platform_id}")
    if adapter.spec.status == "planned":
        raise HTTPException(
            status_code=501,
            detail=f"平台「{adapter.spec.name}」({pid}) 处于规划扩展态，暂未启用内置解析能力",
        )

    target = (body.target or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="target 不能为空")

    # 先校验显式指定的账号归属与平台匹配，避免非法请求白白扣减用户配额
    acct = _resolve_account_for_op(
        platform_id=pid,
        account_id=body.account_id,
        owner_id=owner_id,
        is_admin=is_admin,
        require_account=False,
    )

    ok_quota, quota_msg, rem_quota = user_auth_mod.consume_user_quota(owner_id, 1)
    if not ok_quota:
        raise HTTPException(status_code=429, detail=quota_msg or "今日解析配额已用尽")

    if pid == "douyin":
        result = _parse_douyin_target(target, acct)
    elif pid in ("bilibili", "xiaohongshu"):
        client = adapter.build_client(acct)
        result = client.parse_content(target)
    else:
        try:
            client = adapter.build_client(acct)
        except Exception as exc:
            raise HTTPException(status_code=501, detail=str(exc))
        parse_fn = getattr(client, "parse_content", None)
        if not callable(parse_fn):
            raise HTTPException(
                status_code=501,
                detail=f"平台「{adapter.spec.name}」({pid}) 客户端未实现 parse_content 能力",
            )
        result = parse_fn(target)

    if not isinstance(result, dict):
        result = {"ok": False, "platform": pid, "error": "平台解析器返回结构异常"}

    acct_id_used = getattr(acct, "account_id", "") if acct is not None else ""
    saved = _save_result_to_library(pid, result) if body.save_to_library else False
    _publish_capture_event(pid, acct_id_used, result)

    resp = dict(result)
    resp.setdefault("ok", bool(result.get("ok")))
    resp["platform"] = pid
    resp["account_id"] = acct_id_used
    resp["saved_to_library"] = saved
    resp["quota_remaining"] = rem_quota
    resp["data"] = result
    return resp


@router.post("/{platform_id}/check_account")
async def platform_check_account(
    platform_id: str,
    body: PlatformCheckAccountIn,
    request: Request,
) -> Dict[str, Any]:
    """统一多平台账号登录态健康检测（强校验租户隔离 403 与平台匹配 400）。"""
    owner_id, is_admin, authed, _user = _actor_from_request(request)
    if not authed:
        raise HTTPException(status_code=401, detail="请先登录账号")

    pid = normalize_platform_id(platform_id, default="")
    reg = get_platform_registry()
    adapter = reg.get(pid) if reg.has(pid) else None
    if adapter is None:
        raise HTTPException(status_code=404, detail=f"未找到平台: {platform_id}")
    if adapter.spec.status == "planned":
        raise HTTPException(
            status_code=501,
            detail=f"平台「{adapter.spec.name}」({pid}) 处于规划扩展态，暂未启用登录态检测",
        )

    acct = _resolve_account_for_op(
        platform_id=pid,
        account_id=body.account_id,
        owner_id=owner_id,
        is_admin=is_admin,
        require_account=True,
    )

    if pid == "douyin":
        from .. import api as api_mod

        res = await api_mod.account_login_check(acct.account_id)
        out = dict(res) if isinstance(res, dict) else {"ok": False}
        out["platform"] = "douyin"
        out["account_id"] = acct.account_id
        out.setdefault("logged_in", bool(out.get("ok")))
        out["material"] = acct.material_report()
        return out

    client = adapter.build_client(acct)
    check_fn = getattr(client, "check_account", None)
    if not callable(check_fn):
        raise HTTPException(
            status_code=501,
            detail=f"平台「{adapter.spec.name}」({pid}) 客户端未实现 check_account 能力",
        )

    res = await asyncio.to_thread(check_fn)
    out = dict(res) if isinstance(res, dict) else {"ok": False, "logged_in": False}
    if out.get("logged_in") or out.get("ok"):
        raw_p = dict(out.get("profile") or {}) if isinstance(out.get("profile"), dict) else {}
        for k in ("nickname", "uname", "username", "avatar", "avatar_url", "face", "images", "uid", "mid", "user_id", "red_id", "desc", "sign", "signature", "fans", "follower_count", "follows", "following_count", "vip_label"):
            if k not in raw_p and out.get(k) is not None and out.get(k) != "":
                raw_p[k] = out.get(k)
        if raw_p:
            try:
                updated_acct = acc_mod.store().update_profile(
                    acct.account_id, raw_p, auto_rename_placeholder=True
                )
                if updated_acct is not None:
                    out["profile"] = updated_acct.profile
                    out["account"] = updated_acct.public()
            except Exception:
                pass
    out["platform"] = pid
    out["account_id"] = acct.account_id
    out["material"] = acct.material_report()
    if not out.get("logged_in") and not out.get("ok"):
        _notify(
            owner_id,
            "warn",
            "publish",
            f"平台账号登录态异常（{pid}）",
            str(out.get("error") or out.get("detail") or f"账号 {acct.account_id} 登录态已失效，请重新扫码或更新 Cookie")[:200],
            payload={"platform": pid, "account_id": acct.account_id, "logged_in": False},
            dedup_key=f"platform:acct_invalid:{pid}:{acct.account_id}",
        )
    return out


@router.get("/{platform_id}/capabilities")
def platform_capabilities(platform_id: str) -> Dict[str, Any]:
    """返回单平台声明式规格、已注册平台事件与支持的操作清单。"""
    pid = normalize_platform_id(platform_id, default="")
    reg = get_platform_registry()
    adapter = reg.get(pid) if reg.has(pid) else None
    if adapter is None:
        raise HTTPException(status_code=404, detail=f"未找到平台: {platform_id}")

    spec_dict = adapter.spec.public()
    caps = set(adapter.spec.capabilities)
    is_ready = adapter.spec.status in ("active", "beta")
    plat_events = ev_mod.event_registry(platform=pid)

    operations: Dict[str, Dict[str, Any]] = {
        "parse": {
            "supported": is_ready and ("parse" in caps),
            "method": "POST",
            "path": f"/api/platforms/{pid}/parse",
        },
        "check_account": {
            "supported": is_ready,
            "method": "POST",
            "path": f"/api/platforms/{pid}/check_account",
        },
        "capabilities": {
            "supported": True,
            "method": "GET",
            "path": f"/api/platforms/{pid}/capabilities",
        },
        "live_monitor": {
            "supported": is_ready and ("live_monitor" in caps),
        },
        "comment_ai": {
            "supported": is_ready and ("comment_ai" in caps),
        },
        "im_bot": {
            "supported": is_ready and ("im_bot" in caps),
        },
        "lead_radar": {
            "supported": is_ready and ("lead_radar" in caps),
        },
        "analytics": {
            "supported": is_ready and ("analytics" in caps),
        },
    }

    return {
        "ok": True,
        "platform_id": pid,
        "spec": spec_dict,
        "platform": spec_dict,
        "capabilities": list(adapter.spec.capabilities),
        "events": plat_events,
        "operations": operations,
    }
