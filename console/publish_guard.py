# -*- coding: utf-8 -*-
"""跨平台发布互斥锁与重复提交防重门禁（基于 SQLite `BEGIN IMMEDIATE` 原子事务）。"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, Optional

from .db_paths import console_db_path

_INIT_LOCK = threading.Lock()


def _connect(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = console_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    with _INIT_LOCK:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS publish_guard_locks (
                lock_key TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                account_id TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                pid INTEGER NOT NULL,
                status TEXT NOT NULL,
                expires_at REAL NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_publish_guard_owner ON publish_guard_locks(owner_id, platform, updated_at)"
        )
    return conn


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = k32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return ctypes.get_last_error() == 5
            try:
                code = ctypes.c_ulong(0)
                ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok and code.value == 259)
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def compute_payload_hash(
    platform: str,
    account_id: str,
    publish_type: str,
    title: str,
    content: str,
    media_refs: Optional[Iterable[str]],
    schedule_at: str = "",
) -> str:
    """对发布核心字段做归一化 SHA-256 摘要，用于并发防抖与窗口期防重。"""
    norm_refs = [str(x).strip() for x in (media_refs or []) if str(x).strip()]
    payload = {
        "platform": (platform or "").strip().lower(),
        "account_id": (account_id or "").strip(),
        "publish_type": (publish_type or "").strip().lower(),
        "title": (title or "").strip(),
        "content": (content or "").strip(),
        "media_refs": norm_refs,
        "schedule_at": (schedule_at or "").strip(),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def acquire_publish_guard(
    owner_id: str,
    platform: str,
    account_id: str,
    payload_hash: str,
    *,
    ttl_s: float = 180.0,
    dedupe_window_s: float = 600.0,
    force: bool = False,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """基于 SQLite `BEGIN IMMEDIATE` 原子获取发布互斥锁与近期防重校验。"""
    oid = (owner_id or "").strip()
    plat = (platform or "").strip().lower()
    aid = (account_id or "").strip()
    phash = (payload_hash or "").strip().lower()
    lock_key = f"{oid}:{plat}:{aid}:{phash}"
    now = time.time()
    exp = now + max(0.01, float(ttl_s))
    pid = os.getpid()

    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT pid, status, expires_at, updated_at FROM publish_guard_locks WHERE lock_key = ?",
            (lock_key,),
        ).fetchone()

        if row is not None:
            st = str(row["status"] or "")
            row_pid = int(row["pid"] or 0)
            row_exp = float(row["expires_at"] or 0.0)
            row_upd = float(row["updated_at"] or 0.0)

            if st == "in_progress" and row_exp > now and _is_pid_alive(row_pid):
                conn.execute("ROLLBACK")
                return {
                    "ok": False,
                    "code": "duplicate_in_progress",
                    "lock_key": lock_key,
                    "detail": "相同内容正在发布中，请勿重复提交，等待当前发布完成或稍后再试",
                }
            if st == "published" and (now - row_upd) < float(dedupe_window_s) and not force:
                conn.execute("ROLLBACK")
                mins = max(1, int(round(float(dedupe_window_s) / 60.0)))
                return {
                    "ok": False,
                    "code": "duplicate_published",
                    "lock_key": lock_key,
                    "detail": f"相同内容在最近 {mins} 分钟内已发布成功，已自动拦截防重（如确需再次发布请开启强制发布 force=true）",
                }

        conn.execute(
            """
            INSERT INTO publish_guard_locks
                (lock_key, owner_id, platform, account_id, payload_hash, pid, status, expires_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'in_progress', ?, ?, ?)
            ON CONFLICT(lock_key) DO UPDATE SET
                pid = excluded.pid,
                status = 'in_progress',
                expires_at = excluded.expires_at,
                updated_at = excluded.updated_at
            """,
            (lock_key, oid, plat, aid, phash, pid, exp, now, now),
        )
        conn.execute("COMMIT")
        return {"ok": True, "lock_key": lock_key, "payload_hash": phash, "expires_at": exp}
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()


def release_publish_guard(
    lock_key: str,
    *,
    status: str = "released",
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """释放发布锁：`published` 保留防重窗口；`failed`/`released` 立即允许重试。"""
    key = (lock_key or "").strip()
    norm_status = status if status in ("released", "published", "failed") else "released"
    if not key:
        return {"ok": False, "lock_key": "", "status": norm_status, "updated": False}

    now = time.time()
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE publish_guard_locks SET status = ?, expires_at = ?, updated_at = ? WHERE lock_key = ?",
            (norm_status, now, now, key),
        )
        conn.execute("COMMIT")
        return {"ok": True, "lock_key": key, "status": norm_status, "updated": cur.rowcount > 0}
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()
