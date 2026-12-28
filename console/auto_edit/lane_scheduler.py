# -*- coding: utf-8 -*-
"""5 泳道 SQLite WAL 租约调度器（支持崩溃租约超时自动回收与高优抢占）。"""
from __future__ import annotations

import json
import secrets
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

from ..db_paths import console_db_path

LANES: Tuple[str, ...] = ("capture", "transcode", "asr", "director", "export")
_VALID_LANES = frozenset(LANES)

_DDL = """
CREATE TABLE IF NOT EXISTS auto_edit_lane_leases (
    task_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    priority INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued',
    worker_id TEXT NOT NULL DEFAULT '',
    lease_expires_at REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    last_error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ae_lane_status_prio
    ON auto_edit_lane_leases(lane, status, priority DESC, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_ae_lane_owner
    ON auto_edit_lane_leases(owner_id, lane, status);
CREATE INDEX IF NOT EXISTS idx_ae_lane_lease_exp
    ON auto_edit_lane_leases(lane, status, lease_expires_at);
"""


def _validate_lane(lane: str) -> str:
    lv = str(lane or "").strip().lower()
    if lv not in _VALID_LANES:
        raise ValueError(f"无效泳道 {lane!r}，允许值: {', '.join(LANES)}")
    return lv


def _connect(db_path: Optional[str] = None) -> sqlite3.Connection:
    p = console_db_path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(_DDL)
    return conn


def _row_to_task(row: sqlite3.Row) -> Dict[str, Any]:
    raw_payload = row["payload_json"]
    try:
        payload = json.loads(raw_payload) if raw_payload else {}
    except Exception:
        payload = {}
    return {
        "task_id": row["task_id"],
        "lane": row["lane"],
        "owner_id": row["owner_id"],
        "payload": payload,
        "priority": int(row["priority"]),
        "status": row["status"],
        "worker_id": row["worker_id"],
        "lease_expires_at": float(row["lease_expires_at"] or 0.0),
        "attempts": int(row["attempts"] or 0),
        "max_attempts": int(row["max_attempts"] or 3),
        "last_error": row["last_error"] or "",
        "created_at": float(row["created_at"] or 0.0),
        "updated_at": float(row["updated_at"] or 0.0),
    }


def enqueue_task(
    lane: str,
    owner_id: str,
    payload: Optional[Dict[str, Any]] = None,
    priority: int = 0,
    max_attempts: int = 3,
    *,
    task_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    lv = _validate_lane(lane)
    oid = str(owner_id or "").strip()
    if not oid:
        raise ValueError("owner_id 不能为空")
    tid = str(task_id or "").strip() or f"lane_{lv}_{secrets.token_hex(8)}"
    now = time.time()
    pjson = json.dumps(payload if isinstance(payload, dict) else {}, ensure_ascii=False)
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """
            INSERT INTO auto_edit_lane_leases(
                task_id, lane, owner_id, payload_json, priority, status,
                worker_id, lease_expires_at, attempts, max_attempts, last_error,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'queued', '', 0, 0, ?, '', ?, ?)
            """,
            (tid, lv, oid, pjson, int(priority), max(1, int(max_attempts)), now, now),
        )
        row = conn.execute("SELECT * FROM auto_edit_lane_leases WHERE task_id=?", (tid,)).fetchone()
        conn.execute("COMMIT")
        return _row_to_task(row)
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def claim_next(
    lane: str,
    worker_id: str,
    lease_ttl_s: float = 300.0,
    *,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    lv = _validate_lane(lane)
    wid = str(worker_id or "").strip()
    if not wid:
        raise ValueError("worker_id 不能为空")
    now = time.time()
    exp = now + max(1.0, float(lease_ttl_s))
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        # 1. 原子回收已过期租约（崩溃恢复）
        conn.execute(
            """
            UPDATE auto_edit_lane_leases
               SET status='failed', worker_id='', lease_expires_at=0,
                   last_error='lease_expired_max_attempts', updated_at=?
             WHERE lane=? AND status='leased' AND lease_expires_at <= ? AND attempts >= max_attempts
            """,
            (now, lv, now),
        )
        conn.execute(
            """
            UPDATE auto_edit_lane_leases
               SET status='queued', worker_id='', lease_expires_at=0, updated_at=?
             WHERE lane=? AND status='leased' AND lease_expires_at <= ? AND attempts < max_attempts
            """,
            (now, lv, now),
        )
        # 2. 按优先级 DESC + 入队时间 ASC 认领下一条
        cand = conn.execute(
            """
            SELECT task_id FROM auto_edit_lane_leases
             WHERE lane=? AND status='queued'
             ORDER BY priority DESC, created_at ASC
             LIMIT 1
            """,
            (lv,),
        ).fetchone()
        if cand is None:
            conn.execute("COMMIT")
            return None
        tid = cand["task_id"]
        conn.execute(
            """
            UPDATE auto_edit_lane_leases
               SET status='leased', worker_id=?, lease_expires_at=?,
                   attempts=attempts + 1, updated_at=?
             WHERE task_id=? AND status='queued'
            """,
            (wid, exp, now, tid),
        )
        row = conn.execute("SELECT * FROM auto_edit_lane_leases WHERE task_id=?", (tid,)).fetchone()
        conn.execute("COMMIT")
        return _row_to_task(row) if row else None
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def heartbeat_lease(
    task_id: str,
    worker_id: str,
    lease_ttl_s: float = 300.0,
    *,
    db_path: Optional[str] = None,
) -> bool:
    now = time.time()
    exp = now + max(1.0, float(lease_ttl_s))
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """
            UPDATE auto_edit_lane_leases
               SET lease_expires_at=?, updated_at=?
             WHERE task_id=? AND worker_id=? AND status='leased'
            """,
            (exp, now, str(task_id), str(worker_id)),
        )
        conn.execute("COMMIT")
        return cur.rowcount > 0
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def complete_task(
    task_id: str,
    worker_id: str,
    *,
    db_path: Optional[str] = None,
) -> bool:
    now = time.time()
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """
            UPDATE auto_edit_lane_leases
               SET status='done', lease_expires_at=0, last_error='', updated_at=?
             WHERE task_id=? AND worker_id=? AND status='leased'
            """,
            (now, str(task_id), str(worker_id)),
        )
        conn.execute("COMMIT")
        return cur.rowcount > 0
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def fail_task(
    task_id: str,
    worker_id: str,
    error: str = "",
    *,
    db_path: Optional[str] = None,
) -> bool:
    now = time.time()
    err_txt = str(error or "").strip()[:500]
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            """
            UPDATE auto_edit_lane_leases
               SET status='failed', lease_expires_at=0, last_error=?, updated_at=?
             WHERE task_id=? AND worker_id=? AND status='leased'
            """,
            (err_txt, now, str(task_id), str(worker_id)),
        )
        conn.execute("COMMIT")
        return cur.rowcount > 0
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def lanes_summary(
    owner_id: Optional[str] = None,
    *,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    now = time.time()
    conn = _connect(db_path)
    try:
        per_lane: Dict[str, Dict[str, int]] = {
            lv: {"queued": 0, "leased": 0, "done": 0, "failed": 0, "expired_reclaimable": 0}
            for lv in LANES
        }
        if owner_id:
            rows = conn.execute(
                "SELECT lane, status, lease_expires_at FROM auto_edit_lane_leases WHERE owner_id=?",
                (str(owner_id),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT lane, status, lease_expires_at FROM auto_edit_lane_leases"
            ).fetchall()
        for r in rows:
            lv = r["lane"]
            if lv not in per_lane:
                continue
            st = r["status"]
            if st in ("queued", "leased", "done", "failed"):
                per_lane[lv][st] += 1
            if st == "leased" and float(r["lease_expires_at"] or 0.0) <= now:
                per_lane[lv]["expired_reclaimable"] += 1
        totals = {
            k: sum(per_lane[lv][k] for lv in LANES)
            for k in ("queued", "leased", "done", "failed", "expired_reclaimable")
        }
        return {"lanes": per_lane, "totals": totals, "lane_names": list(LANES)}
    finally:
        conn.close()
