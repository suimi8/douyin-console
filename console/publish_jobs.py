# -*- coding: utf-8 -*-
"""多租户异步发布 10 态状态机、心跳租约与守护巡检引擎。

基于 ``console.db_paths.console_db_path()`` 的 SQLite WAL 持久化实现：
1. 严格多租户隔离（``owner_id``）与平台隔离（``platform != 'all'`` 绝不串平台）。
2. CAS 原子状态迁移（``BEGIN IMMEDIATE``）+ 完整审计事件时间线 ``publish_job_events``。
3. 确定性 SHA-256 幂等键防重（支持 ``force=True`` 强制新开任务）。
4. 心跳租约防失租双写；孤儿任务严禁盲目重发，一律安全转入 ``verifying`` / ``awaiting_user``。
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

from .db_paths import console_db_path

TZ_CN = timezone(timedelta(hours=8))

VALID_STATES: frozenset[str] = frozenset({
    "planned",
    "preflight_ok",
    "queued",
    "running",
    "awaiting_user",
    "submitting",
    "verifying",
    "scheduled",
    "published",
    "waiting_auth",
    "retry_wait",
    "failed",
    "cancelled",
})

TERMINAL_STATES: frozenset[str] = frozenset({"published", "failed", "cancelled"})

ALLOWED_TRANSITIONS: Dict[str, frozenset[str]] = {
    "planned": frozenset({"preflight_ok", "queued", "waiting_auth", "failed", "cancelled"}),
    "preflight_ok": frozenset({"queued", "running", "waiting_auth", "failed", "cancelled"}),
    "queued": frozenset({"running", "waiting_auth", "retry_wait", "failed", "cancelled"}),
    "running": frozenset({
        "awaiting_user", "submitting", "verifying", "scheduled", "published",
        "waiting_auth", "retry_wait", "failed", "cancelled",
    }),
    "awaiting_user": frozenset({
        "running", "submitting", "verifying", "scheduled", "published",
        "waiting_auth", "failed", "cancelled",
    }),
    "submitting": frozenset({
        "verifying", "awaiting_user", "scheduled", "published",
        "waiting_auth", "retry_wait", "failed", "cancelled",
    }),
    "verifying": frozenset({"scheduled", "published", "awaiting_user", "retry_wait", "failed", "cancelled"}),
    "scheduled": frozenset({"verifying", "published", "running", "failed", "cancelled"}),
    "waiting_auth": frozenset({"preflight_ok", "queued", "running", "retry_wait", "failed", "cancelled"}),
    "retry_wait": frozenset({"queued", "running", "waiting_auth", "failed", "cancelled"}),
    "published": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}

_PLATFORM_ALIASES: Dict[str, str] = {
    "xhs": "xiaohongshu",
    "red": "xiaohongshu",
    "dy": "douyin",
    "bili": "bilibili",
    "ks": "kuaishou",
    "wx": "wechat_channels",
    "wechat": "wechat_channels",
}

_UPDATABLE_JOB_COLS: frozenset[str] = frozenset({
    "lease_owner",
    "lease_until",
    "attempt",
    "scheduled_at",
    "remote_id",
    "remote_url",
    "remote_scheduled_at",
    "drift_seconds",
    "evidence_screenshot",
    "handoff_id",
    "last_error",
    "payload_json",
})


class JobNotFoundError(LookupError):
    """发布作业不存在。"""


class JobPermissionError(PermissionError):
    """跨租户无权操作该发布作业。"""


class JobStateConflictError(ValueError):
    """发布作业状态流转冲突或非法迁移。"""


_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS publish_batches (
    batch_id   TEXT PRIMARY KEY,
    owner_id   TEXT NOT NULL,
    title      TEXT,
    schedule_at TEXT,
    dag_json   TEXT,
    state      TEXT NOT NULL,
    created_at REAL,
    updated_at REAL
);

CREATE TABLE IF NOT EXISTS publish_jobs (
    job_id              TEXT PRIMARY KEY,
    batch_id            TEXT,
    owner_id            TEXT NOT NULL,
    platform            TEXT NOT NULL,
    account_id          TEXT NOT NULL,
    idempotency_key     TEXT NOT NULL,
    state               TEXT NOT NULL,
    lease_owner         TEXT,
    lease_until         REAL,
    attempt             INTEGER DEFAULT 0,
    scheduled_at        TEXT,
    remote_id           TEXT,
    remote_url          TEXT,
    remote_scheduled_at TEXT,
    drift_seconds       INTEGER DEFAULT 0,
    evidence_screenshot TEXT,
    handoff_id          TEXT,
    last_error          TEXT,
    payload_json        TEXT,
    created_at          REAL,
    updated_at          REAL,
    UNIQUE(owner_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS publish_job_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT NOT NULL,
    owner_id    TEXT NOT NULL,
    from_state  TEXT,
    to_state    TEXT NOT NULL,
    stage       TEXT,
    detail_json TEXT,
    ts          REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_publish_batches_owner_created
    ON publish_batches(owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_publish_jobs_owner_plat_state
    ON publish_jobs(owner_id, platform, state, updated_at DESC);
CREATE INDEX IF NOT EXISTS ix_publish_jobs_batch
    ON publish_jobs(batch_id);
CREATE INDEX IF NOT EXISTS ix_publish_jobs_state_lease
    ON publish_jobs(state, lease_until);
CREATE INDEX IF NOT EXISTS ix_publish_jobs_sched
    ON publish_jobs(state, scheduled_at);
CREATE INDEX IF NOT EXISTS ix_publish_job_events_job
    ON publish_job_events(job_id, id ASC);
"""


def normalize_platform(platform: Optional[str] = "all") -> str:
    """规范化平台名称；空值或 all 返回 'all'。"""
    raw = str(platform or "").strip().lower()
    if not raw or raw == "all":
        return "all"
    return _PLATFORM_ALIASES.get(raw, raw)


def _require_owner_id(owner_id: str) -> str:
    oid = str(owner_id or "").strip()
    if not oid:
        raise ValueError("owner_id 不能为空")
    return oid


def _connect(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = console_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.executescript(_SCHEMA_DDL)
    return conn


def ensure_publish_job_tables(db_path: Optional[str] = None) -> None:
    """显式触发懒建表与索引初始化。"""
    conn = _connect(db_path)
    conn.close()


def _safe_emit(event_name: str, payload: Dict[str, Any]) -> int:
    """通过 console.events.emit 发送事件，异常时安全降级不影响主流程。"""
    try:
        from . import events as events_mod

        return int(events_mod.emit(event_name, payload))
    except Exception:
        return 0


def _json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _parse_iso_ts(value: Optional[str]) -> Optional[float]:
    """解析 ISO-8601 或本地常见时间串为 Unix 秒（无时区默认按东八区处理）。"""
    text = str(value or "").strip()
    if not text:
        return None
    norm = text.replace(" ", "T")
    if norm.endswith("Z") or norm.endswith("z"):
        norm = norm[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ_CN)
    return dt.timestamp()


def _canonicalize_value(val: Any) -> Any:
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, dict):
        return {str(k).strip(): _canonicalize_value(v) for k, v in sorted(val.items(), key=lambda x: str(x[0]))}
    if isinstance(val, (list, tuple)):
        return [_canonicalize_value(v) for v in val]
    return val


def compute_idempotency_key(
    *,
    platform: str,
    account_id: str,
    scheduled_at: str = "",
    payload: Optional[Dict[str, Any]] = None,
) -> str:
    """基于归一化 payload 生成确定性 SHA-256 幂等键。"""
    body = {
        "platform": normalize_platform(platform),
        "account_id": str(account_id or "").strip(),
        "scheduled_at": str(scheduled_at or "").strip(),
        "payload": _canonicalize_value(payload or {}),
    }
    return hashlib.sha256(_json_dumps(body).encode("utf-8")).hexdigest()


def _row_to_job(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "job_id": row["job_id"],
        "batch_id": row["batch_id"] or "",
        "owner_id": row["owner_id"],
        "platform": row["platform"],
        "account_id": row["account_id"],
        "idempotency_key": row["idempotency_key"],
        "state": row["state"],
        "lease_owner": row["lease_owner"] or "",
        "lease_until": row["lease_until"],
        "attempt": int(row["attempt"] or 0),
        "scheduled_at": row["scheduled_at"] or "",
        "remote_id": row["remote_id"] or "",
        "remote_url": row["remote_url"] or "",
        "remote_scheduled_at": row["remote_scheduled_at"] or "",
        "drift_seconds": int(row["drift_seconds"] or 0),
        "evidence_screenshot": row["evidence_screenshot"] or "",
        "handoff_id": row["handoff_id"] or "",
        "last_error": row["last_error"] or "",
        "payload": _json_loads(row["payload_json"], {}),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_event(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": int(row["id"]),
        "job_id": row["job_id"],
        "owner_id": row["owner_id"],
        "from_state": row["from_state"] or "",
        "to_state": row["to_state"],
        "stage": row["stage"] or "",
        "detail": _json_loads(row["detail_json"], {}),
        "ts": float(row["ts"]),
    }


def _insert_event(
    conn: sqlite3.Connection,
    *,
    job_id: str,
    owner_id: str,
    from_state: Optional[str],
    to_state: str,
    stage: str = "",
    detail: Optional[Dict[str, Any]] = None,
    ts: Optional[float] = None,
) -> None:
    conn.execute(
        """
        INSERT INTO publish_job_events(job_id, owner_id, from_state, to_state, stage, detail_json, ts)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            job_id,
            owner_id,
            from_state or "",
            to_state,
            str(stage or ""),
            _json_dumps(detail or {}),
            time.time() if ts is None else float(ts),
        ),
    )


def _refresh_batch_state(conn: sqlite3.Connection, batch_id: str, now: float) -> str:
    if not batch_id:
        return "planned"
    rows = conn.execute("SELECT state FROM publish_jobs WHERE batch_id=?", (batch_id,)).fetchall()
    states = [str(r["state"]) for r in rows]
    if not states:
        bstate = "planned"
    elif all(s == "cancelled" for s in states):
        bstate = "cancelled"
    elif all(s in TERMINAL_STATES for s in states):
        bstate = "failed" if any(s == "failed" for s in states) else "published"
    elif any(s in ("running", "submitting", "verifying") for s in states):
        bstate = "running"
    elif any(s == "awaiting_user" for s in states):
        bstate = "awaiting_user"
    elif all(s == "scheduled" for s in states):
        bstate = "scheduled"
    elif any(s == "queued" for s in states):
        bstate = "queued"
    else:
        bstate = states[0]
    conn.execute(
        "UPDATE publish_batches SET state=?, updated_at=? WHERE batch_id=?",
        (bstate, now, batch_id),
    )
    return bstate


def _extract_job_spec(spec: Dict[str, Any], default_schedule: str) -> Dict[str, Any]:
    if not isinstance(spec, dict):
        raise ValueError("jobs_spec 元素必须为对象")
    plat = normalize_platform(spec.get("platform"))
    if not plat or plat == "all":
        raise ValueError("每条发布作业必须指定具体平台 platform")
    account_id = str(spec.get("account_id") or "").strip()
    if not account_id:
        raise ValueError("每条发布作业必须指定 account_id")
    scheduled_at = str(spec.get("scheduled_at") or spec.get("schedule_at") or default_schedule or "").strip()
    initial_state = str(spec.get("state") or spec.get("initial_state") or "planned").strip()
    if initial_state not in ("planned", "preflight_ok", "queued"):
        raise ValueError(f"非法的初始状态: {initial_state}")
    if isinstance(spec.get("payload"), dict):
        payload = dict(spec["payload"])
    else:
        excluded = {"platform", "account_id", "scheduled_at", "schedule_at", "state", "initial_state", "idempotency_key"}
        payload = {k: v for k, v in spec.items() if k not in excluded}
    explicit_key = str(spec.get("idempotency_key") or "").strip()
    base_key = explicit_key or compute_idempotency_key(
        platform=plat,
        account_id=account_id,
        scheduled_at=scheduled_at,
        payload=payload,
    )
    return {
        "platform": plat,
        "account_id": account_id,
        "scheduled_at": scheduled_at,
        "initial_state": initial_state,
        "payload": payload,
        "base_key": base_key,
    }


def create_publish_batch(
    owner_id: str,
    title: str,
    jobs_spec: Sequence[Dict[str, Any]],
    schedule_at: str = "",
    dag: Optional[Dict[str, Any]] = None,
    force: bool = False,
    *,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """创建单条或多平台发布批次，按归一化 payload SHA-256 幂等防重并写审计事件。"""
    oid = _require_owner_id(owner_id)
    if not jobs_spec:
        raise ValueError("jobs_spec 不能为空")
    parsed = [_extract_job_spec(s, schedule_at) for s in jobs_spec]
    now = time.time()
    new_batch_id = f"pbat_{secrets.token_hex(8)}"
    result_jobs: List[Dict[str, Any]] = []
    created_count = 0
    deduped_count = 0
    existing_batch_id = ""
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        batch_inserted = False
        for item in parsed:
            base_key = item["base_key"]
            existing = conn.execute(
                "SELECT * FROM publish_jobs WHERE owner_id=? AND idempotency_key=?",
                (oid, base_key),
            ).fetchone()
            if existing is not None and existing["state"] not in ("cancelled", "failed") and not force:
                job_dict = _row_to_job(existing)
                job_dict["deduped"] = True
                result_jobs.append(job_dict)
                deduped_count += 1
                if not existing_batch_id:
                    existing_batch_id = str(existing["batch_id"] or "")
                continue
            effective_key = base_key
            if existing is not None:
                if existing["state"] in ("cancelled", "failed"):
                    archived_key = f"{base_key}:superseded:{existing['job_id']}"
                    conn.execute(
                        "UPDATE publish_jobs SET idempotency_key=?, updated_at=? WHERE job_id=?",
                        (archived_key, now, existing["job_id"]),
                    )
                else:
                    effective_key = f"{base_key}:force:{secrets.token_hex(4)}"
            if not batch_inserted:
                conn.execute(
                    """
                    INSERT INTO publish_batches(batch_id, owner_id, title, schedule_at, dag_json, state, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (new_batch_id, oid, str(title or "").strip(), str(schedule_at or "").strip(), _json_dumps(dag or {}), "planned", now, now),
                )
                batch_inserted = True
            job_id = f"pjob_{secrets.token_hex(8)}"
            conn.execute(
                """
                INSERT INTO publish_jobs(
                    job_id, batch_id, owner_id, platform, account_id, idempotency_key,
                    state, attempt, scheduled_at, drift_seconds, payload_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, 0, ?, ?, ?)
                """,
                (
                    job_id, new_batch_id, oid, item["platform"], item["account_id"], effective_key,
                    item["initial_state"], item["scheduled_at"], _json_dumps(item["payload"]), now, now,
                ),
            )
            _insert_event(
                conn,
                job_id=job_id,
                owner_id=oid,
                from_state="",
                to_state=item["initial_state"],
                stage="created",
                detail={"batch_id": new_batch_id, "force": bool(force), "base_idempotency_key": base_key},
                ts=now,
            )
            row = conn.execute("SELECT * FROM publish_jobs WHERE job_id=?", (job_id,)).fetchone()
            job_dict = _row_to_job(row)
            job_dict["deduped"] = False
            result_jobs.append(job_dict)
            created_count += 1
        final_batch_id = new_batch_id if batch_inserted else existing_batch_id
        batch_state = _refresh_batch_state(conn, new_batch_id, now) if batch_inserted else (result_jobs[0]["state"] if result_jobs else "planned")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    return {
        "ok": True,
        "batch_id": final_batch_id,
        "title": str(title or "").strip(),
        "schedule_at": str(schedule_at or "").strip(),
        "state": batch_state,
        "deduped": created_count == 0 and deduped_count > 0,
        "deduped_count": deduped_count,
        "created_count": created_count,
        "jobs": result_jobs,
    }


def transition_job_state(
    job_id: str,
    owner_id: str,
    to_state: str,
    *,
    expected_from: Optional[Union[str, Sequence[str]]] = None,
    stage: str = "",
    detail: Optional[Dict[str, Any]] = None,
    updates: Optional[Dict[str, Any]] = None,
    is_admin: bool = False,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """使用 BEGIN IMMEDIATE + CAS 原子校验流转作业状态并追加审计事件。"""
    target = str(to_state or "").strip()
    if target not in VALID_STATES:
        raise ValueError(f"非法发布状态: {target}")
    jid = str(job_id or "").strip()
    oid = str(owner_id or "").strip()
    if not jid:
        raise ValueError("job_id 不能为空")
    if not is_admin and not oid:
        raise ValueError("owner_id 不能为空")
    clean_updates: Dict[str, Any] = {}
    for col, val in (updates or {}).items():
        if col not in _UPDATABLE_JOB_COLS:
            raise ValueError(f"禁止更新受保护字段: {col}")
        clean_updates[col] = _json_dumps(val) if (col == "payload_json" and not isinstance(val, str)) else val
    now = time.time()
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM publish_jobs WHERE job_id=?", (jid,)).fetchone()
        if row is None:
            raise JobNotFoundError(f"发布作业不存在: {jid}")
        if not is_admin and row["owner_id"] != oid:
            raise JobPermissionError("无权操作其他租户的发布作业")
        from_state = str(row["state"])
        if expected_from is not None:
            allowed_from: Set[str] = {expected_from} if isinstance(expected_from, str) else set(expected_from)
            if from_state not in allowed_from:
                raise JobStateConflictError(f"CAS 校验失败: 当前状态 {from_state} 不在预期 {sorted(allowed_from)}")
        if target not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
            raise JobStateConflictError(f"非法状态流转: {from_state} -> {target}")
        set_parts = ["state=?", "updated_at=?"]
        params: List[Any] = [target, now]
        for col, val in clean_updates.items():
            set_parts.append(f"{col}=?")
            params.append(val)
        params.extend([jid, from_state])
        cur = conn.execute(
            f"UPDATE publish_jobs SET {', '.join(set_parts)} WHERE job_id=? AND state=?",
            params,
        )
        if cur.rowcount != 1:
            raise JobStateConflictError("CAS 并发状态冲突，请重试")
        _insert_event(
            conn,
            job_id=jid,
            owner_id=row["owner_id"],
            from_state=from_state,
            to_state=target,
            stage=stage or f"transition:{target}",
            detail=detail,
            ts=now,
        )
        _refresh_batch_state(conn, str(row["batch_id"] or ""), now)
        updated = conn.execute("SELECT * FROM publish_jobs WHERE job_id=?", (jid,)).fetchone()
        conn.execute("COMMIT")
        return _row_to_job(updated)
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def acquire_job_lease(
    job_id: str,
    worker_id: str,
    ttl_s: float = 120.0,
    *,
    now: Optional[float] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """为作业原子获取心跳租约；仅当无主、同 worker 续租或前租约已过期时允许获取。"""
    jid = str(job_id or "").strip()
    wid = str(worker_id or "").strip()
    ttl = float(ttl_s)
    if not jid or not wid or ttl <= 0:
        raise ValueError("job_id、worker_id 不能为空且 ttl_s 必须大于 0")
    ts = time.time() if now is None else float(now)
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM publish_jobs WHERE job_id=?", (jid,)).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            return {"ok": False, "acquired": False, "reason": "not_found", "job_id": jid}
        if row["state"] in TERMINAL_STATES:
            conn.execute("ROLLBACK")
            return {"ok": False, "acquired": False, "reason": "terminal_state", "state": row["state"]}
        cur_owner = str(row["lease_owner"] or "")
        cur_until = row["lease_until"]
        held_by_other = bool(cur_owner and cur_owner != wid and cur_until is not None and float(cur_until) > ts)
        if held_by_other:
            conn.execute("ROLLBACK")
            return {
                "ok": False,
                "acquired": False,
                "reason": "lease_held",
                "lease_owner": cur_owner,
                "lease_until": float(cur_until),
            }
        new_until = ts + ttl
        reentrant = cur_owner == wid and cur_until is not None and float(cur_until) > ts
        new_attempt = int(row["attempt"] or 0) if reentrant else int(row["attempt"] or 0) + 1
        conn.execute(
            "UPDATE publish_jobs SET lease_owner=?, lease_until=?, attempt=?, updated_at=? WHERE job_id=?",
            (wid, new_until, new_attempt, ts, jid),
        )
        _insert_event(
            conn,
            job_id=jid,
            owner_id=row["owner_id"],
            from_state=row["state"],
            to_state=row["state"],
            stage="lease_acquired",
            detail={"worker_id": wid, "lease_until": new_until, "attempt": new_attempt},
            ts=ts,
        )
        conn.execute("COMMIT")
        return {
            "ok": True,
            "acquired": True,
            "job_id": jid,
            "worker_id": wid,
            "lease_until": new_until,
            "attempt": new_attempt,
        }
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def renew_job_lease(
    job_id: str,
    worker_id: str,
    ttl_s: float = 120.0,
    *,
    now: Optional[float] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """续约心跳租约；若租约已过期或已被其他 worker 接管则严格失败（防失租双写）。"""
    jid = str(job_id or "").strip()
    wid = str(worker_id or "").strip()
    ttl = float(ttl_s)
    if not jid or not wid or ttl <= 0:
        raise ValueError("job_id、worker_id 不能为空且 ttl_s 必须大于 0")
    ts = time.time() if now is None else float(now)
    new_until = ts + ttl
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT lease_owner, lease_until, state FROM publish_jobs WHERE job_id=?",
            (jid,),
        ).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            return {"ok": False, "renewed": False, "reason": "not_found", "job_id": jid}
        cur = conn.execute(
            """
            UPDATE publish_jobs
               SET lease_until=?, updated_at=?
             WHERE job_id=? AND lease_owner=? AND lease_until IS NOT NULL AND lease_until > ?
            """,
            (new_until, ts, jid, wid, ts),
        )
        if cur.rowcount != 1:
            conn.execute("ROLLBACK")
            return {
                "ok": False,
                "renewed": False,
                "reason": "lease_lost",
                "job_id": jid,
                "lease_owner": row["lease_owner"] or "",
                "lease_until": row["lease_until"],
            }
        conn.execute("COMMIT")
        return {
            "ok": True,
            "renewed": True,
            "job_id": jid,
            "worker_id": wid,
            "lease_until": new_until,
        }
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def check_job_lease(
    job_id: str,
    worker_id: str,
    *,
    now: Optional[float] = None,
    db_path: Optional[str] = None,
) -> bool:
    """检查当前 worker 是否仍持有未过期的有效租约（提交前防失租双写必检）。"""
    jid = str(job_id or "").strip()
    wid = str(worker_id or "").strip()
    if not jid or not wid:
        return False
    ts = time.time() if now is None else float(now)
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT lease_owner, lease_until FROM publish_jobs WHERE job_id=?",
            (jid,),
        ).fetchone()
        if row is None:
            return False
        return (
            str(row["lease_owner"] or "") == wid
            and row["lease_until"] is not None
            and float(row["lease_until"]) > ts
        )
    finally:
        conn.close()


def reconcile_orphaned_jobs(
    now: Optional[float] = None,
    *,
    owner_id: Optional[str] = None,
    is_admin: bool = True,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """扫描租约过期的 running/submitting 孤儿作业并安全对账，严禁盲目重发。"""
    ts = time.time() if now is None else float(now)
    oid = str(owner_id or "").strip()
    items: List[Dict[str, Any]] = []
    affected_batches: Set[str] = set()
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        sql = """
            SELECT * FROM publish_jobs
             WHERE state IN ('running', 'submitting')
               AND lease_until IS NOT NULL
               AND lease_until < ?
        """
        params: List[Any] = [ts]
        if not is_admin:
            oid = _require_owner_id(oid)
            sql += " AND owner_id=?"
            params.append(oid)
        elif oid:
            sql += " AND owner_id=?"
            params.append(oid)
        rows = conn.execute(sql, params).fetchall()
        for row in rows:
            from_state = str(row["state"])
            has_form_evidence = bool(row["evidence_screenshot"] or row["handoff_id"])
            has_submit_receipt = bool(row["remote_id"] or row["remote_url"])
            if from_state == "running" and has_form_evidence and not has_submit_receipt:
                target_state = "awaiting_user"
                reason = "form_filled_without_submit_receipt"
            else:
                target_state = "verifying"
                reason = "lease_expired_require_remote_verify"
            conn.execute(
                """
                UPDATE publish_jobs
                   SET state=?, lease_owner=NULL, lease_until=NULL, updated_at=?
                 WHERE job_id=? AND state=?
                """,
                (target_state, ts, row["job_id"], from_state),
            )
            detail = {
                "reason": reason,
                "previous_state": from_state,
                "target_state": target_state,
                "previous_lease_owner": row["lease_owner"] or "",
                "previous_lease_until": row["lease_until"],
            }
            _insert_event(
                conn,
                job_id=row["job_id"],
                owner_id=row["owner_id"],
                from_state=from_state,
                to_state=target_state,
                stage="orphan_reconciled",
                detail=detail,
                ts=ts,
            )
            if row["batch_id"]:
                affected_batches.add(str(row["batch_id"]))
            items.append({"job_id": row["job_id"], "owner_id": row["owner_id"], "platform": row["platform"], **detail})
        for bid in affected_batches:
            _refresh_batch_state(conn, bid, ts)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    for item in items:
        _safe_emit("publish.orphan_reconciled", item)
    return {"ok": True, "checked_at": ts, "reconciled_count": len(items), "items": items}


def record_remote_verification(
    job_id: str,
    owner_id: str,
    *,
    remote_id: str = "",
    remote_url: str = "",
    remote_scheduled_at: str = "",
    is_admin: bool = False,
    now: Optional[float] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """写入远端核验结果；定时绝对偏差 >60s 时记录 drift_seconds、审计事件并发漂移告警。"""
    jid = str(job_id or "").strip()
    oid = str(owner_id or "").strip()
    if not jid:
        raise ValueError("job_id 不能为空")
    if not is_admin and not oid:
        raise ValueError("owner_id 不能为空")
    ts = time.time() if now is None else float(now)
    rid = str(remote_id or "").strip()
    rurl = str(remote_url or "").strip()
    rsched = str(remote_scheduled_at or "").strip()
    drift_alert_payload: Optional[Dict[str, Any]] = None
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM publish_jobs WHERE job_id=?", (jid,)).fetchone()
        if row is None:
            raise JobNotFoundError(f"发布作业不存在: {jid}")
        if not is_admin and row["owner_id"] != oid:
            raise JobPermissionError("无权核验其他租户的发布作业")
        from_state = str(row["state"])
        expected_sched = str(row["scheduled_at"] or "").strip()
        effective_rsched = rsched or str(row["remote_scheduled_at"] or "").strip()
        signed_drift = 0
        abs_drift = 0
        exp_ts = _parse_iso_ts(expected_sched)
        rem_ts = _parse_iso_ts(effective_rsched)
        if exp_ts is not None and rem_ts is not None:
            signed_drift = int(round(rem_ts - exp_ts))
            abs_drift = abs(signed_drift)
        drift_alert = abs_drift > 60
        target_state = from_state
        if effective_rsched and from_state not in TERMINAL_STATES:
            target_state = "scheduled"
        elif (rid or rurl) and from_state not in TERMINAL_STATES:
            target_state = "published"
        final_rid = rid or str(row["remote_id"] or "")
        final_rurl = rurl or str(row["remote_url"] or "")
        conn.execute(
            """
            UPDATE publish_jobs
               SET state=?, remote_id=?, remote_url=?, remote_scheduled_at=?,
                   drift_seconds=?, updated_at=?
             WHERE job_id=?
            """,
            (target_state, final_rid, final_rurl, effective_rsched, abs_drift, ts, jid),
        )
        _insert_event(
            conn,
            job_id=jid,
            owner_id=row["owner_id"],
            from_state=from_state,
            to_state=target_state,
            stage="remote_verified",
            detail={"remote_id": final_rid, "remote_url": final_rurl, "remote_scheduled_at": effective_rsched, "drift_seconds": abs_drift},
            ts=ts,
        )
        if drift_alert:
            drift_alert_payload = {
                "job_id": jid,
                "owner_id": row["owner_id"],
                "platform": row["platform"],
                "account_id": row["account_id"],
                "scheduled_at": expected_sched,
                "remote_scheduled_at": effective_rsched,
                "drift_seconds": abs_drift,
                "signed_drift_seconds": signed_drift,
                "threshold_seconds": 60,
            }
            _insert_event(
                conn,
                job_id=jid,
                owner_id=row["owner_id"],
                from_state=target_state,
                to_state=target_state,
                stage="schedule_drift",
                detail=drift_alert_payload,
                ts=ts,
            )
        _refresh_batch_state(conn, str(row["batch_id"] or ""), ts)
        updated = conn.execute("SELECT * FROM publish_jobs WHERE job_id=?", (jid,)).fetchone()
        conn.execute("COMMIT")
        job_dict = _row_to_job(updated)
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    if drift_alert_payload is not None:
        _safe_emit("publish.schedule_drift", drift_alert_payload)
    return {"ok": True, "job": job_dict, "drift_seconds": abs_drift, "drift_alert": drift_alert}


def list_evening_preflight_candidates(
    owner_id: Optional[str] = None,
    horizon_hours: float = 24.0,
    *,
    now: Optional[float] = None,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """筛出未来 horizon_hours 小时内待发定时作业关联的 (owner_id, platform, account_id) 清单。"""
    ts = time.time() if now is None else float(now)
    horizon_s = max(0.0, float(horizon_hours)) * 3600.0
    deadline = ts + horizon_s
    oid = str(owner_id or "").strip()
    conn = _connect(db_path)
    try:
        sql = """
            SELECT job_id, owner_id, platform, account_id, state, scheduled_at
              FROM publish_jobs
             WHERE state IN ('planned', 'preflight_ok', 'queued', 'scheduled', 'waiting_auth', 'retry_wait')
               AND scheduled_at IS NOT NULL
               AND scheduled_at != ''
        """
        params: List[Any] = []
        if oid:
            sql += " AND owner_id=?"
            params.append(oid)
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    grouped: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for row in rows:
        sched_str = str(row["scheduled_at"] or "").strip()
        sched_ts = _parse_iso_ts(sched_str)
        if sched_ts is None or sched_ts < ts or sched_ts > deadline:
            continue
        key = (str(row["owner_id"]), str(row["platform"]), str(row["account_id"]))
        bucket = grouped.get(key)
        if bucket is None:
            grouped[key] = {
                "owner_id": key[0],
                "platform": key[1],
                "account_id": key[2],
                "earliest_scheduled_at": sched_str,
                "earliest_ts": sched_ts,
                "job_count": 1,
                "job_ids": [str(row["job_id"])],
            }
        else:
            bucket["job_count"] += 1
            bucket["job_ids"].append(str(row["job_id"]))
            if sched_ts < bucket["earliest_ts"]:
                bucket["earliest_ts"] = sched_ts
                bucket["earliest_scheduled_at"] = sched_str
    items = sorted(grouped.values(), key=lambda x: (x["earliest_ts"], x["owner_id"], x["platform"], x["account_id"]))
    for item in items:
        item.pop("earliest_ts", None)
    return items


def list_publish_jobs(
    owner_id: str,
    is_admin: bool = False,
    *,
    platform: str = "all",
    state: str = "",
    limit: int = 50,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """按租户与平台严格隔离查询发布作业列表（红线 1：指定平台时绝不混入其他平台）。"""
    oid = str(owner_id or "").strip()
    if not is_admin and not oid:
        raise ValueError("owner_id 不能为空")
    norm_plat = normalize_platform(platform)
    st = str(state or "").strip()
    if st and st not in VALID_STATES:
        raise ValueError(f"非法查询状态: {st}")
    lim = max(1, min(200, int(limit or 50)))
    clauses: List[str] = []
    params: List[Any] = []
    if not is_admin:
        clauses.append("owner_id=?")
        params.append(oid)
    if norm_plat != "all":
        clauses.append("platform=?")
        params.append(norm_plat)
    if st:
        clauses.append("state=?")
        params.append(st)
    where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(lim)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            f"SELECT * FROM publish_jobs{where_sql} ORDER BY updated_at DESC, created_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [_row_to_job(r) for r in rows]
    finally:
        conn.close()


def get_publish_job_detail(
    job_id: str,
    owner_id: str,
    is_admin: bool = False,
    *,
    platform: str = "all",
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """获取单条发布作业详情及完整审计事件时间线（严格租户隔离 + 可选平台隔离）。"""
    jid = str(job_id or "").strip()
    oid = str(owner_id or "").strip()
    if not jid or (not is_admin and not oid):
        return None
    norm_plat = normalize_platform(platform)
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM publish_jobs WHERE job_id=?", (jid,)).fetchone()
        if row is None:
            return None
        if not is_admin and str(row["owner_id"]) != oid:
            return None
        if norm_plat != "all" and str(row["platform"]) != norm_plat:
            return None
        ev_rows = conn.execute(
            "SELECT * FROM publish_job_events WHERE job_id=? ORDER BY id ASC",
            (jid,),
        ).fetchall()
        job = _row_to_job(row)
        job["events"] = [_row_to_event(e) for e in ev_rows]
        return job
    finally:
        conn.close()
