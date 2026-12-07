# -*- coding: utf-8 -*-
"""抖音会话防掉线底座：统一浏览器 UA、安全 Cookie 续期回写、掉线自动熔断。

设计目标：
1. **统一 UA 指纹（CANONICAL_WEB_UA）**：
   全链路 Web / IM / msToken / 浏览器通道统一使用与 ``protocol/douyin_client_v5.py``
   一致的 ``Chrome/136.0.7103.59`` UA，消除同一 ``sessionid`` 在 Chrome 126 / 131 /
   136 / 155 之间来回跳变触发的风控踢线。
2. **安全 Cookie 全量续期回写**：
   抖音在正常响应头 ``Set-Cookie`` 或真实浏览器页面运行期间会定期轮换续签
   ``sid_guard / sessionid / sessionid_ss / sid_tt / ttwid / passport_csrf_token /
   UIFID / msToken / bd_ticket_guard_*``。本模块严格过滤空值与 ``Max-Age=0`` 删除指令，
   安全增量合并并持久化回 ``accounts.json``，避免旧快照过期掉线。
3. **掉线自动熔断（Session Circuit Breaker）**：
   一旦检测到账号返回 ``status_code=8 (用户未登录)``、``unexepcted session length``
   或 ``KICK``，立刻对该账号熔断：后台自动扫描（评论 AI / 私信自动回复）暂停空转，
   不再拿失效 Cookie 反复撞风控；当用户重新扫码/导入 Cookie 或手动恢复成功时自动复位。
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger("console.session_guard")

# 与 protocol/douyin_client_v5.py 及 bdms 签名环境严格对齐的统一桌面 Chrome UA
CANONICAL_WEB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36"
)

# 允许自动续期回写的抖音会话/风控/签名 Cookie 白名单
RENEWABLE_COOKIE_KEYS = frozenset({
    "UIFID",
    "UIFID_TEMP",
    "msToken",
    "ttwid",
    "webid",
    "passport_csrf_token",
    "passport_csrf_token_default",
    "sessionid",
    "sessionid_ss",
    "sid_guard",
    "sid_tt",
    "uid_tt",
    "uid_tt_ss",
    "odin_tt",
    "d_ticket",
    "sid_ucp_v1",
    "ssid_ucp_v1",
    "_bd_ticket_crypt_cookie",
    "_bd_ticket_crypt_doamin",
    "n_mh",
})

RENEWABLE_COOKIE_PREFIXES = ("bd_ticket_guard_",)

# 关键身份票据最小合法长度（防止服务端下发占位符或清空值覆盖有效会话）
_MIN_LEN_BY_KEY = {
    "sessionid": 16,
    "sessionid_ss": 16,
    "sid_guard": 20,
    "sid_tt": 16,
    "ttwid": 20,
    "msToken": 40,
    "UIFID": 20,
}

_INVALID_VALUES = frozenset({"", "deleted", "expired", "none", "null", "undefined", '""', "''"})

# 按非 Expires 内的逗号切分合并后的 Set-Cookie 字符串
_SET_COOKIE_SPLIT_RE = re.compile(
    r",\s*(?=[A-Za-z0-9_.\-]+=)"
)


def is_renewable_cookie_key(name: str) -> bool:
    k = str(name or "").strip()
    if not k:
        return False
    if k in RENEWABLE_COOKIE_KEYS:
        return True
    return any(k.startswith(p) for p in RENEWABLE_COOKIE_PREFIXES)


def is_safe_cookie_value(name: str, value: str) -> bool:
    """校验新值安全非空，防止空值/删除占位符误清有效 Cookie。"""
    v = str(value or "").strip()
    if not v or v.lower() in _INVALID_VALUES:
        return False
    min_len = _MIN_LEN_BY_KEY.get(name, 2)
    return len(v) >= min_len


def parse_set_cookie_headers(headers: Any) -> Dict[str, str]:
    """从 HTTP 响应头安全提取可续期的 Cookie 字典（自动跳过 Max-Age=0 / 空值）。"""
    raw_items: List[str] = []
    if headers is None:
        return {}
    if hasattr(headers, "get_list"):
        try:
            raw_items.extend(str(x) for x in headers.get_list("set-cookie") if x)
        except Exception:
            pass
    if not raw_items and isinstance(headers, dict):
        for k, v in headers.items():
            if str(k).lower() == "set-cookie" and v:
                if isinstance(v, (list, tuple)):
                    raw_items.extend(str(x) for x in v if x)
                else:
                    # 合并后的多条 Set-Cookie 头部：先屏蔽 Expires=Wdy, DD ... 内的逗号再切分
                    raw_items.extend(_split_combined_set_cookie(str(v)))
    elif not raw_items and hasattr(headers, "get"):
        val = headers.get("set-cookie") or headers.get("Set-Cookie")
        if val:
            raw_items.extend(_split_combined_set_cookie(str(val)))

    found: Dict[str, str] = {}
    for item in raw_items:
        parts = [p.strip() for p in item.split(";") if p.strip()]
        if not parts or "=" not in parts[0]:
            continue
        name, val = parts[0].split("=", 1)
        name = name.strip()
        val = val.strip()
        if not is_renewable_cookie_key(name):
            continue
        # 若响应显式要求删除该 Cookie（Max-Age<=0），绝不写入覆盖
        is_delete = False
        for attr in parts[1:]:
            low = attr.lower()
            if low.startswith("max-age="):
                try:
                    if int(low.split("=", 1)[1].strip()) <= 0:
                        is_delete = True
                        break
                except ValueError:
                    pass
        if is_delete:
            continue
        if is_safe_cookie_value(name, val):
            found[name] = val
    return found


def _split_combined_set_cookie(raw: str) -> List[str]:
    """安全切分以逗号合并的多条 Set-Cookie 字符串，保留 Expires=Wed, ... 内的逗号。"""
    # 保护 Expires=<Weekday>, 中的逗号
    protected = re.sub(
        r"(expires=[A-Za-z]{3}),(\s)",
        lambda m: m.group(1) + "\x00" + m.group(2),
        raw,
        flags=re.IGNORECASE,
    )
    chunks = _SET_COOKIE_SPLIT_RE.split(protected)
    return [c.replace("\x00", ",").strip() for c in chunks if c.strip()]


def merge_refreshed_cookies(
    current_cookies: Dict[str, str],
    incoming: Dict[str, str],
    sign_material: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, str], List[str]]:
    """把安全的新 Cookie 增量合并进账号 Cookie 字典，返回 (merged, changed_keys)。"""
    merged = dict(current_cookies or {})
    changed: List[str] = []
    for k, v in (incoming or {}).items():
        if not is_renewable_cookie_key(k):
            continue
        if not is_safe_cookie_value(k, v):
            continue
        if merged.get(k) != v:
            merged[k] = v
            changed.append(k)
            if sign_material is not None:
                if k == "UIFID":
                    sign_material["uifid"] = v
                elif k == "msToken":
                    sign_material["msToken"] = v
                elif k == "webid":
                    sign_material["webid"] = v
    return merged, changed


def persist_refreshed_cookies_sync(
    account_id: str,
    incoming: Dict[str, str],
    *,
    uid: Optional[str] = None,
    acct_obj: Any = None,
) -> List[str]:
    """同步持久化增量刷新后的 Cookie 到 accounts.json，返回发生变化的键列表。"""
    aid = str(account_id or "").strip()
    if not aid or not incoming:
        return []
    try:
        from .accounts import store as account_store
        st = account_store()
        try:
            acct = st.get(aid)
        except Exception:
            acct = acct_obj
        if acct is None:
            return []
        merged, changed = merge_refreshed_cookies(
            dict(getattr(acct, "cookies", {}) or {}),
            incoming,
            sign_material=getattr(acct, "sign_material", None),
        )
        if not changed:
            return []
        if acct_obj is not None and acct_obj is not acct:
            merge_refreshed_cookies(
                dict(getattr(acct_obj, "cookies", {}) or {}),
                incoming,
                sign_material=getattr(acct_obj, "sign_material", None),
            )
            acct_obj.cookies.update({k: merged[k] for k in changed})
        eff_uid = uid or (getattr(acct, "sign_material", {}) or {}).get("uid")
        st.update(aid, cookies=merged, uid=eff_uid)
        logger.info("[session_guard] account=%s 自动续期回写 %d 个 Cookie: %s",
                    aid, len(changed), ",".join(changed))
        if any(k in ("sessionid", "sessionid_ss", "sid_guard") for k in changed):
            mark_session_healthy(aid)
        return changed
    except Exception as exc:
        logger.debug("[session_guard] 回写续期 Cookie 跳过 (%s): %s", aid, exc)
        return []


def extract_playwright_cookies(pw_cookies: Iterable[Dict[str, Any]]) -> Dict[str, str]:
    """从 Playwright context.cookies() 提取所有可续期的 .douyin.com Cookie。"""
    out: Dict[str, str] = {}
    for c in pw_cookies or []:
        if not isinstance(c, dict):
            continue
        dom = str(c.get("domain") or "").lower()
        if "douyin.com" not in dom:
            continue
        name = str(c.get("name") or "").strip()
        val = str(c.get("value") or "").strip()
        if is_renewable_cookie_key(name) and is_safe_cookie_value(name, val):
            out[name] = val
    return out


# ---------------------------------------------------------------- 掉线熔断器
class SessionCircuitBreaker:
    """按账号隔离的会话掉线熔断器，防止失效 Cookie 持续高频撞接口。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: Dict[str, Dict[str, Any]] = {}
        self._revisions: Dict[str, int] = {}

    def mark_invalid(
        self,
        account_id: str,
        reason: str,
        *,
        code: str = "session_expired",
        cooldown_s: float = 0.0,
    ) -> Dict[str, Any]:
        aid = str(account_id or "").strip()
        if not aid:
            return {}
        now = time.time()
        with self._lock:
            cur = self._state.get(aid) or {}
            fails = int(cur.get("consecutive_failures") or 0) + 1
            entry = {
                "account_id": aid,
                "tripped": True,
                "code": str(code or "session_expired"),
                "reason": str(reason or "抖音登录态已失效，请重新扫码或导入 Cookie")[:260],
                "tripped_at": float(cur.get("tripped_at") or now) if cur.get("tripped") else now,
                "updated_at": now,
                "last_ok_at": cur.get("last_ok_at"),
                "consecutive_failures": fails,
                "auto_resume_at": (now + cooldown_s) if cooldown_s > 0 else 0.0,
            }
            self._state[aid] = entry
            return dict(entry)

    def mark_healthy(self, account_id: str) -> Dict[str, Any]:
        aid = str(account_id or "").strip()
        if not aid:
            return {}
        now = time.time()
        with self._lock:
            entry = {
                "account_id": aid,
                "tripped": False,
                "code": "ok",
                "reason": "",
                "tripped_at": 0.0,
                "updated_at": now,
                "last_ok_at": now,
                "consecutive_failures": 0,
                "auto_resume_at": 0.0,
            }
            self._state[aid] = entry
            self._revisions[aid] = int(self._revisions.get(aid) or 0) + 1
            return dict(entry)

    def clear_account(self, account_id: str) -> None:
        aid = str(account_id or "").strip()
        if not aid:
            return
        with self._lock:
            self._state.pop(aid, None)
            self._revisions[aid] = int(self._revisions.get(aid) or 0) + 1

    def revision(self, account_id: str) -> int:
        aid = str(account_id or "").strip()
        if not aid:
            return 0
        with self._lock:
            return int(self._revisions.get(aid) or 0)

    def is_tripped(self, account_id: str) -> bool:
        aid = str(account_id or "").strip()
        if not aid:
            return False
        with self._lock:
            entry = self._state.get(aid)
            if not entry or not entry.get("tripped"):
                return False
            resume_at = float(entry.get("auto_resume_at") or 0.0)
            if resume_at > 0 and time.time() >= resume_at:
                entry["tripped"] = False
                entry["code"] = "ok"
                entry["reason"] = ""
                return False
            return True

    def status(self, account_id: str) -> Dict[str, Any]:
        aid = str(account_id or "").strip()
        if not aid:
            return {"account_id": "", "tripped": False, "code": "ok", "reason": ""}
        # 触发自动过期检查
        _ = self.is_tripped(aid)
        with self._lock:
            entry = self._state.get(aid)
            if not entry:
                return {
                    "account_id": aid,
                    "tripped": False,
                    "code": "ok",
                    "reason": "",
                    "tripped_at": 0.0,
                    "consecutive_failures": 0,
                }
            return dict(entry)

    def all_status(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in self._state.items()}


_BREAKER = SessionCircuitBreaker()


def mark_session_invalid(
    account_id: str,
    reason: str,
    *,
    code: str = "session_expired",
    cooldown_s: float = 0.0,
) -> Dict[str, Any]:
    return _BREAKER.mark_invalid(account_id, reason, code=code, cooldown_s=cooldown_s)


def mark_session_healthy(account_id: str) -> Dict[str, Any]:
    return _BREAKER.mark_healthy(account_id)


def clear_account_session(account_id: str) -> None:
    _BREAKER.clear_account(account_id)


def is_session_tripped(account_id: str) -> bool:
    return _BREAKER.is_tripped(account_id)


def get_session_health(account_id: str) -> Dict[str, Any]:
    return _BREAKER.status(account_id)


def all_session_health() -> Dict[str, Dict[str, Any]]:
    return _BREAKER.all_status()


def session_revision(account_id: str) -> int:
    return _BREAKER.revision(account_id)
