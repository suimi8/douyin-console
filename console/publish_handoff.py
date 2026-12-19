# -*- coding: utf-8 -*-
"""发布风控 / 安全模式半自动人工接管会话池。

当发布命中 ``need_verify``（滑块/短信验证码）或显式启用 ``safe_mode=True``（只填表截屏留证、
待人工确认点发布）时，按 ``(owner_id, platform, account_id)`` 登记带 TTL（默认 600s）的
接管句柄 ``handoff_id``，保留浏览器现场避免一碰风控即销毁，同时通过 CDP ``Target.closeTarget``
与安全关闭回调规避 ``beforeunload`` 弹窗导致的清理卡死。
"""
from __future__ import annotations

import asyncio
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

DEFAULT_HANDOFF_TTL_S = 600.0


@dataclass
class _HandoffEntry:
    handoff_id: str
    owner_id: str
    platform: str
    account_id: str
    reason: str
    status: str
    screenshot_path: str
    detail: str
    page_url: str
    created_at: float
    expires_at: float
    ttl_s: float
    metadata: Dict[str, Any] = field(default_factory=dict)
    close_cb: Optional[Callable[[], Any]] = field(default=None, repr=False)
    page: Any = field(default=None, repr=False)
    closed: bool = field(default=False, repr=False)

    def to_public_dict(self, now: Optional[float] = None) -> Dict[str, Any]:
        ts = time.time() if now is None else float(now)
        remaining = max(0.0, round(self.expires_at - ts, 2))
        return {
            "handoff_id": self.handoff_id,
            "owner_id": self.owner_id,
            "platform": self.platform,
            "account_id": self.account_id,
            "reason": self.reason,
            "status": self.status,
            "screenshot_path": self.screenshot_path,
            "detail": self.detail,
            "page_url": self.page_url,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "ttl_s": self.ttl_s,
            "remaining_s": remaining,
            "metadata": dict(self.metadata),
        }


_LOCK = threading.RLock()
_ENTRIES: Dict[str, _HandoffEntry] = {}
_KEY_INDEX: Dict[Tuple[str, str, str], str] = {}


async def safe_close_page_cdp(page: Any) -> bool:
    """尝试通过 CDP Target.closeTarget 绕开 beforeunload 弹窗强制安全关闭页面。"""
    if page is None:
        return False
    try:
        ctx = getattr(page, "context", None)
        if ctx is None or not hasattr(ctx, "new_cdp_session"):
            return False
        cdp = await ctx.new_cdp_session(page)
        try:
            info = await cdp.send("Target.getTargetInfo")
            target_id = ""
            if isinstance(info, dict):
                tinfo = info.get("targetInfo")
                if isinstance(tinfo, dict):
                    target_id = str(tinfo.get("targetId") or "").strip()
            if target_id:
                await cdp.send("Target.closeTarget", {"targetId": target_id})
                return True
        finally:
            if hasattr(cdp, "detach"):
                try:
                    await cdp.detach()
                except Exception:
                    pass
    except Exception:
        return False
    return False


async def _arun_entry_close(entry: _HandoffEntry) -> None:
    if entry.closed:
        return
    entry.closed = True
    try:
        if entry.page is not None:
            await safe_close_page_cdp(entry.page)
    except Exception:
        pass
    cb = entry.close_cb
    entry.close_cb = None
    entry.page = None
    if cb is None:
        return
    try:
        res = cb()
        if hasattr(res, "__await__"):
            await res
    except Exception:
        pass


def _run_entry_close_sync(entry: _HandoffEntry) -> None:
    if entry.closed:
        return
    needs_async = entry.page is not None or asyncio.iscoroutinefunction(entry.close_cb)
    if not needs_async:
        entry.closed = True
        cb = entry.close_cb
        entry.close_cb = None
        entry.page = None
        if cb is None:
            return
        try:
            res = cb()
            if hasattr(res, "__await__"):
                _dispatch_coro(res)
        except Exception:
            pass
        return
    _dispatch_coro(_arun_entry_close(entry))


def _dispatch_coro(coro: Any) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            asyncio.run(coro)
        except Exception:
            pass
        return
    try:
        loop.create_task(coro)
    except Exception:
        pass


def _norm_key(owner_id: str, platform: str, account_id: str) -> Tuple[str, str, str]:
    return (
        str(owner_id or "").strip(),
        str(platform or "").strip().lower(),
        str(account_id or "").strip(),
    )


def _pop_expired_locked(now: float) -> List[_HandoffEntry]:
    expired: List[_HandoffEntry] = []
    for hid, entry in list(_ENTRIES.items()):
        if now >= entry.expires_at:
            _ENTRIES.pop(hid, None)
            k = _norm_key(entry.owner_id, entry.platform, entry.account_id)
            if _KEY_INDEX.get(k) == hid:
                _KEY_INDEX.pop(k, None)
            entry.status = "expired"
            expired.append(entry)
    return expired


def cleanup_expired_handoffs(now: Optional[float] = None) -> List[str]:
    """清理已超过 TTL 的接管会话并安全触发关闭回调，返回已清理的 handoff_id 列表。"""
    ts = time.time() if now is None else float(now)
    with _LOCK:
        expired = _pop_expired_locked(ts)
    for entry in expired:
        _run_entry_close_sync(entry)
    return [e.handoff_id for e in expired]


async def acleanup_expired_handoffs(now: Optional[float] = None) -> List[str]:
    """异步清理超时接管会话（完整 await CDP Target.closeTarget 与异步关闭回调）。"""
    ts = time.time() if now is None else float(now)
    with _LOCK:
        expired = _pop_expired_locked(ts)
    for entry in expired:
        await _arun_entry_close(entry)
    return [e.handoff_id for e in expired]


def register_handoff(
    *,
    owner_id: str,
    platform: str,
    account_id: str,
    reason: str = "safe_mode",
    status: str = "awaiting_user",
    screenshot_path: str = "",
    detail: str = "",
    page_url: str = "",
    ttl_s: float = DEFAULT_HANDOFF_TTL_S,
    close_cb: Optional[Callable[[], Any]] = None,
    page: Any = None,
    metadata: Optional[Dict[str, Any]] = None,
    replace_existing: bool = True,
) -> Dict[str, Any]:
    """按 (owner_id, platform, account_id) 登记人工接管会话句柄。"""
    now = time.time()
    ttl = max(0.01, float(ttl_s))
    key = _norm_key(owner_id, platform, account_id)
    handoff_id = f"hoff_{secrets.token_hex(8)}"
    entry = _HandoffEntry(
        handoff_id=handoff_id,
        owner_id=key[0],
        platform=key[1],
        account_id=key[2],
        reason=str(reason or "safe_mode"),
        status=str(status or "awaiting_user"),
        screenshot_path=str(screenshot_path or ""),
        detail=str(detail or ""),
        page_url=str(page_url or ""),
        created_at=now,
        expires_at=now + ttl,
        ttl_s=ttl,
        metadata=dict(metadata or {}),
        close_cb=close_cb,
        page=page,
    )
    to_close: List[_HandoffEntry] = []
    with _LOCK:
        to_close.extend(_pop_expired_locked(now))
        if replace_existing and key in _KEY_INDEX:
            old_id = _KEY_INDEX.pop(key, None)
            if old_id and old_id in _ENTRIES:
                old = _ENTRIES.pop(old_id)
                old.status = "replaced"
                to_close.append(old)
        _ENTRIES[handoff_id] = entry
        _KEY_INDEX[key] = handoff_id
    for old_entry in to_close:
        _run_entry_close_sync(old_entry)
    return entry.to_public_dict(now=now)


def _can_access(entry: _HandoffEntry, owner_id: str, is_admin: bool) -> bool:
    if is_admin:
        return True
    oid = str(owner_id or "").strip()
    return bool(oid) and entry.owner_id == oid


def get_handoff(
    handoff_id: str,
    owner_id: str,
    is_admin: bool = False,
) -> Optional[Dict[str, Any]]:
    """按 handoff_id 获取接管会话详情（严格租户隔离：非管理员无法跨租户访问）。"""
    cleanup_expired_handoffs()
    now = time.time()
    with _LOCK:
        entry = _ENTRIES.get(str(handoff_id or "").strip())
        if entry is None or not _can_access(entry, owner_id, is_admin):
            return None
        return entry.to_public_dict(now=now)


def list_handoffs(
    owner_id: str,
    is_admin: bool = False,
    platform: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """列出当前租户（或管理员视角全部）的活跃人工接管会话。"""
    cleanup_expired_handoffs()
    now = time.time()
    plat = str(platform or "").strip().lower()
    with _LOCK:
        items = [
            e.to_public_dict(now=now)
            for e in _ENTRIES.values()
            if _can_access(e, owner_id, is_admin) and (not plat or e.platform == plat)
        ]
    items.sort(key=lambda x: x["created_at"], reverse=True)
    return items


def _pop_for_close_locked(handoff_id: str, owner_id: str, is_admin: bool) -> Optional[_HandoffEntry]:
    hid = str(handoff_id or "").strip()
    entry = _ENTRIES.get(hid)
    if entry is None or not _can_access(entry, owner_id, is_admin):
        return None
    _ENTRIES.pop(hid, None)
    k = _norm_key(entry.owner_id, entry.platform, entry.account_id)
    if _KEY_INDEX.get(k) == hid:
        _KEY_INDEX.pop(k, None)
    entry.status = "closed"
    return entry


def close_handoff(
    handoff_id: str,
    owner_id: str,
    is_admin: bool = False,
) -> Dict[str, Any]:
    """关闭并回收指定接管会话（严格租户隔离 + CDP Target.closeTarget / 安全关闭回调）。"""
    cleanup_expired_handoffs()
    with _LOCK:
        entry = _pop_for_close_locked(handoff_id, owner_id, is_admin)
    if entry is None:
        return {"ok": False, "error": "not_found", "handoff_id": str(handoff_id or "")}
    _run_entry_close_sync(entry)
    return {"ok": True, "handoff_id": entry.handoff_id, "status": "closed"}


async def aclose_handoff(
    handoff_id: str,
    owner_id: str,
    is_admin: bool = False,
) -> Dict[str, Any]:
    """异步关闭并回收指定接管会话（完整 await 浏览器清理回调）。"""
    await acleanup_expired_handoffs()
    with _LOCK:
        entry = _pop_for_close_locked(handoff_id, owner_id, is_admin)
    if entry is None:
        return {"ok": False, "error": "not_found", "handoff_id": str(handoff_id or "")}
    await _arun_entry_close(entry)
    return {"ok": True, "handoff_id": entry.handoff_id, "status": "closed"}


def clear_all_handoffs() -> int:
    """清空全部活跃会话并触发回调（主要用于进程退出或测试清理）。"""
    with _LOCK:
        entries = list(_ENTRIES.values())
        _ENTRIES.clear()
        _KEY_INDEX.clear()
    for entry in entries:
        entry.status = "closed"
        _run_entry_close_sync(entry)
    return len(entries)
