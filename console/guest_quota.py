# -*- coding: utf-8 -*-
"""Guest quota and multi-signal rate limiting for unauthenticated visitors.

Evaluates guest trial requests based on:
1. Client IP address (with Cloudflare CF-Connecting-IP / X-Real-IP support)
2. User-Agent string (normalized and hashed)
3. Client Device Fingerprint (Canvas/WebGL/Audio/Screen hash via X-Device-Fingerprint)
4. Composite Session Key (sha256(ip + ua + fp))

Customizable limits are dynamically managed via system settings:
- guest.enabled: (bool) Master toggle for guest access
- guest.daily_limit: (int) Max daily trial parses per visitor (customizable by admin)
- guest.ip_daily_limit: (int) Max daily trial parses per IP (anti-fingerprint spoofing)
- guest.fp_daily_limit: (int) Max daily trial parses per Device Fingerprint (anti-proxy rotating)
- guest.anti_abuse_level: strict | standard | loose
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, Optional, Set, Tuple, Union

from fastapi import Request

# Local timezone Beijing UTC+8 for consistent daily reset
BJ_TZ = timezone(timedelta(hours=8))

ROOT = Path(__file__).resolve().parent.parent
CONSOLE_DATA = ROOT / "console" / "data"
CONSOLE_DATA.mkdir(parents=True, exist_ok=True)
DB_PATH = str(CONSOLE_DATA / "guest_quota.sqlite3")

DEFAULT_GUEST_LIMIT = int(os.environ.get("GUEST_DAILY_LIMIT", "30"))

_DEFAULT_TRUSTED_PROXIES = frozenset({"127.0.0.1", "::1", "testclient"})
_INIT_LOCK = threading.Lock()
_INITIALIZED_PATHS: Set[str] = set()
_WRITE_LOCK = threading.Lock()


def _trusted_proxies() -> Set[str]:
    trusted = set(_DEFAULT_TRUSTED_PROXIES)
    extra = os.environ.get("DY_TRUSTED_PROXIES", "")
    for part in extra.split(","):
        p = part.strip()
        if p:
            trusted.add(p)
    return trusted


def _ensure_schema(db_path: str) -> None:
    if db_path in _INITIALIZED_PATHS:
        return
    with _INIT_LOCK:
        if db_path in _INITIALIZED_PATHS:
            return
        conn = sqlite3.connect(db_path, timeout=10.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            # Multi-dimensional quota storage
            conn.execute("""
                CREATE TABLE IF NOT EXISTS guest_quota_v2 (
                    subject_type TEXT,       -- 'composite' | 'fp' | 'ip'
                    subject_id TEXT,         -- hash or identifier
                    date TEXT,               -- YYYY-MM-DD (UTC+8)
                    count INTEGER DEFAULT 0,
                    meta TEXT,               -- json: ip, ua, fp info
                    updated_at REAL,
                    PRIMARY KEY (subject_type, subject_id, date)
                )
            """)
            # Compatibility table for existing legacy queries if any
            conn.execute("""
                CREATE TABLE IF NOT EXISTS guest_quota (
                    ip TEXT,
                    date TEXT,
                    count INTEGER DEFAULT 0,
                    updated_at REAL,
                    PRIMARY KEY (ip, date)
                )
            """)
            conn.commit()
            _INITIALIZED_PATHS.add(db_path)
        finally:
            conn.close()


def _get_conn(*, isolation_level: Optional[str] = "") -> sqlite3.Connection:
    db_path = str(DB_PATH)
    _ensure_schema(db_path)
    conn = sqlite3.connect(db_path, timeout=10.0, isolation_level=isolation_level)
    conn.row_factory = sqlite3.Row
    return conn


def _today_str() -> str:
    """Return date string in YYYY-MM-DD for Asia/Shanghai (UTC+8)."""
    return datetime.now(BJ_TZ).strftime("%Y-%m-%d")


def get_guest_settings() -> Dict[str, Any]:
    """Retrieve administrator configured guest limits dynamically from system settings."""
    try:
        s = None
        try:
            from console.api import _state
            s = _state.get("settings")
        except Exception:
            pass

        if s is None:
            from console.store import get_store
            from console.settings import Settings
            st = get_store()
            s = Settings(st).load()

        enabled = s.get("guest.enabled", True)
        daily_limit = s.get("guest.daily_limit", DEFAULT_GUEST_LIMIT)
        ip_limit = s.get("guest.ip_daily_limit", daily_limit)
        fp_limit = s.get("guest.fp_daily_limit", daily_limit)
        anti_abuse = s.get("guest.anti_abuse_level", "strict")
        return {
            "enabled": bool(enabled),
            "daily_limit": int(daily_limit),
            "ip_daily_limit": int(ip_limit),
            "fp_daily_limit": int(fp_limit),
            "anti_abuse_level": str(anti_abuse),
        }
    except Exception:
        return {
            "enabled": True,
            "daily_limit": DEFAULT_GUEST_LIMIT,
            "ip_daily_limit": DEFAULT_GUEST_LIMIT,
            "fp_daily_limit": DEFAULT_GUEST_LIMIT,
            "anti_abuse_level": "strict",
        }


def get_client_ip(request: Optional[Request]) -> str:
    """Extract real client IP, trusting proxy headers only from trusted peers."""
    if not request:
        return "127.0.0.1"

    peer_host = ""
    if request.client and request.client.host:
        peer_host = request.client.host.strip()

    if peer_host in _trusted_proxies():
        # 1. Cloudflare connecting IP
        cf_ip = request.headers.get("CF-Connecting-IP")
        if cf_ip and cf_ip.strip():
            return cf_ip.strip()

        # 2. X-Real-IP
        real_ip = request.headers.get("X-Real-IP")
        if real_ip and real_ip.strip():
            return real_ip.strip()

        # 3. X-Forwarded-For (first non-internal IP)
        xff = request.headers.get("X-Forwarded-For")
        if xff and xff.strip():
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if parts:
                return parts[0]

    # 4. Direct socket client host
    if peer_host:
        if peer_host == "::1":
            return "127.0.0.1"
        return peer_host

    return "127.0.0.1"


def get_client_ua(request: Optional[Request]) -> str:
    """Extract client User-Agent string."""
    if not request:
        return "Unknown"
    return (request.headers.get("User-Agent") or "Unknown").strip()[:512]


def get_device_fingerprint(request: Optional[Request], client_ip: str, ua: str) -> str:
    """Extract client device fingerprint from headers or synthesize a secure fallback."""
    if request:
        dfp = (
            request.headers.get("X-Device-Fingerprint")
            or request.headers.get("x-device-fingerprint")
            or request.query_params.get("device_fp")
            or ""
        ).strip()
        if dfp and len(dfp) >= 12 and len(dfp) <= 128:
            return dfp

    # Fallback synthetic fingerprint if client didn't supply one (e.g. script/curl)
    synth = hashlib.sha256(f"synth_fp:{client_ip}:{ua}".encode()).hexdigest()[:24]
    return f"syn_{synth}"


def extract_visitor_signals(
    request_or_ip: Union[Request, str, None],
    ua: Optional[str] = None,
    device_fp: Optional[str] = None
) -> Dict[str, str]:
    """Extract and normalize all evaluation signals (IP, UA, Device Fingerprint, Composite Key)."""
    if isinstance(request_or_ip, Request):
        ip = get_client_ip(request_or_ip)
        ua_str = get_client_ua(request_or_ip) if ua is None else ua
        dfp_str = get_device_fingerprint(request_or_ip, ip, ua_str) if device_fp is None else device_fp
    elif isinstance(request_or_ip, str):
        ip = request_or_ip.strip() or "127.0.0.1"
        ua_str = ua or "Direct-Client"
        dfp_str = device_fp or f"syn_{hashlib.sha256(f'{ip}:{ua_str}'.encode()).hexdigest()[:24]}"
    else:
        ip = "127.0.0.1"
        ua_str = ua or "Direct-Client"
        dfp_str = device_fp or "syn_local"

    ua_hash = hashlib.sha256(ua_str.encode()).hexdigest()[:16]
    composite_raw = f"{ip}|{ua_hash}|{dfp_str}"
    composite_id = hashlib.sha256(composite_raw.encode()).hexdigest()[:32]

    return {
        "ip": ip,
        "ua": ua_str,
        "ua_hash": ua_hash,
        "device_fp": dfp_str,
        "composite_id": composite_id,
    }


def get_guest_quota(
    request_or_ip: Union[Request, str, None],
    limit: Optional[int] = None,
    ua: Optional[str] = None,
    device_fp: Optional[str] = None,
) -> Dict[str, Any]:
    """Get current daily usage, limits, and remaining quota evaluated over IP + UA + Device Fingerprint."""
    signals = extract_visitor_signals(request_or_ip, ua=ua, device_fp=device_fp)
    settings = get_guest_settings()
    daily_limit = limit if limit is not None else settings["daily_limit"]
    ip_limit = settings["ip_daily_limit"] if limit is None else min(limit, settings["ip_daily_limit"])
    fp_limit = settings["fp_daily_limit"] if limit is None else min(limit, settings["fp_daily_limit"])
    anti_abuse = settings["anti_abuse_level"]
    enabled = settings["enabled"]

    date_str = _today_str()
    used_comp = 0
    used_fp = 0
    used_ip = 0

    conn = _get_conn()
    try:
        # 1. Composite count
        r1 = conn.execute(
            "SELECT count FROM guest_quota_v2 WHERE subject_type='composite' AND subject_id=? AND date=?",
            (signals["composite_id"], date_str)
        ).fetchone()
        if r1:
            used_comp = r1["count"]

        # 2. Device Fingerprint count
        r2 = conn.execute(
            "SELECT count FROM guest_quota_v2 WHERE subject_type='fp' AND subject_id=? AND date=?",
            (signals["device_fp"], date_str)
        ).fetchone()
        if r2:
            used_fp = r2["count"]

        # 3. IP count (also check legacy table if v2 has 0)
        r3 = conn.execute(
            "SELECT count FROM guest_quota_v2 WHERE subject_type='ip' AND subject_id=? AND date=?",
            (signals["ip"], date_str)
        ).fetchone()
        if r3:
            used_ip = r3["count"]
        else:
            r_old = conn.execute(
                "SELECT count FROM guest_quota WHERE ip=? AND date=?",
                (signals["ip"], date_str)
            ).fetchone()
            if r_old:
                used_ip = r_old["count"]
    finally:
        conn.close()

    if anti_abuse == "strict":
        used = max(used_comp, used_fp, used_ip)
    elif anti_abuse == "standard":
        used = max(used_comp, used_fp)
    else:  # loose
        used = used_comp

    remaining = max(0, daily_limit - used)
    allowed = enabled and remaining > 0

    return {
        "is_guest": True,
        "enabled": enabled,
        "ip": signals["ip"],
        "ua_hash": signals["ua_hash"],
        "device_fp": signals["device_fp"],
        "visitor_id": signals["composite_id"],
        "date": date_str,
        "limit": daily_limit,
        "used": used,
        "remaining": remaining,
        "allowed": allowed,
        "anti_abuse_level": anti_abuse,
        "details": {
            "composite": {"used": used_comp, "limit": daily_limit},
            "device_fp": {"used": used_fp, "limit": fp_limit},
            "ip": {"used": used_ip, "limit": ip_limit},
        },
    }


def consume_guest_quota(
    request_or_ip: Union[Request, str, None],
    amount: int = 1,
    limit: Optional[int] = None,
    ua: Optional[str] = None,
    device_fp: Optional[str] = None,
) -> Tuple[bool, str, int]:
    """Atomically consume guest quota evaluated over IP + UA + Device Fingerprint.

    Returns:
        (ok, message, remaining)
    """
    if isinstance(amount, bool) or amount <= 0:
        raise ValueError("amount must be > 0")

    signals = extract_visitor_signals(request_or_ip, ua=ua, device_fp=device_fp)
    settings = get_guest_settings()
    daily_limit = limit if limit is not None else settings["daily_limit"]
    ip_limit = settings["ip_daily_limit"] if limit is None else min(limit, settings["ip_daily_limit"])
    fp_limit = settings["fp_daily_limit"] if limit is None else min(limit, settings["fp_daily_limit"])
    anti_abuse = settings["anti_abuse_level"]
    enabled = settings["enabled"]

    if not enabled:
        return False, "系统当前未开启游客免登体验模式，请先登录或注册账号！", 0

    if daily_limit <= 0:
        return False, "系统当前未开放免费试用额度，请登录或注册账号以使用全部功能！", 0

    date_str = _today_str()
    now_ts = time.time()
    meta_json = json.dumps({"ip": signals["ip"], "ua_hash": signals["ua_hash"], "dfp": signals["device_fp"]})

    with _WRITE_LOCK:
        conn = _get_conn(isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            # Read current counts
            r_comp = conn.execute(
                "SELECT count FROM guest_quota_v2 WHERE subject_type='composite' AND subject_id=? AND date=?",
                (signals["composite_id"], date_str)
            ).fetchone()
            curr_comp = r_comp["count"] if r_comp else 0

            r_fp = conn.execute(
                "SELECT count FROM guest_quota_v2 WHERE subject_type='fp' AND subject_id=? AND date=?",
                (signals["device_fp"], date_str)
            ).fetchone()
            curr_fp = r_fp["count"] if r_fp else 0

            r_ip = conn.execute(
                "SELECT count FROM guest_quota_v2 WHERE subject_type='ip' AND subject_id=? AND date=?",
                (signals["ip"], date_str)
            ).fetchone()
            curr_ip = r_ip["count"] if r_ip else 0

            # Check limits
            if curr_comp + amount > daily_limit:
                conn.execute("ROLLBACK")
                rem = max(0, daily_limit - curr_comp)
                return False, f"今日游客试用次数已用完（{daily_limit}/{daily_limit} 次），登录后即可继续使用！", rem

            if anti_abuse in ("strict", "standard") and (curr_fp + amount > fp_limit):
                conn.execute("ROLLBACK")
                rem = max(0, fp_limit - curr_fp)
                return False, f"当前设备今日免费试用次数已用完（{fp_limit}/{fp_limit} 次），登录后即可继续使用！", rem

            if anti_abuse == "strict" and (curr_ip + amount > ip_limit):
                conn.execute("ROLLBACK")
                rem = max(0, ip_limit - curr_ip)
                return False, f"当前网络 IP 今日免费试用次数已用完（{ip_limit}/{ip_limit} 次），登录后即可继续使用！", rem

            # Increment all 3 dimensions atomically
            for stype, sid in [
                ("composite", signals["composite_id"]),
                ("fp", signals["device_fp"]),
                ("ip", signals["ip"]),
            ]:
                conn.execute("""
                    INSERT INTO guest_quota_v2 (subject_type, subject_id, date, count, meta, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(subject_type, subject_id, date) DO UPDATE SET
                        count = count + ?,
                        updated_at = ?
                """, (stype, sid, date_str, amount, meta_json, now_ts, amount, now_ts))

            # Also update legacy table for backward compatibility
            conn.execute("""
                INSERT INTO guest_quota (ip, date, count, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(ip, date) DO UPDATE SET
                    count = count + ?,
                    updated_at = ?
            """, (signals["ip"], date_str, amount, now_ts, amount, now_ts))

            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
            raise
        finally:
            if conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
            conn.close()

    new_comp = curr_comp + amount
    new_fp = curr_fp + amount
    new_ip = curr_ip + amount

    if anti_abuse == "strict":
        new_used = max(new_comp, new_fp, new_ip)
    elif anti_abuse == "standard":
        new_used = max(new_comp, new_fp)
    else:
        new_used = new_comp

    rem = max(0, daily_limit - new_used)
    return True, "OK", rem
