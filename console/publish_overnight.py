# -*- coding: utf-8 -*-
"""跨日/隔夜无人值守排期续跑队列与批量发布健康报告引擎。

基于 ``console.db_paths.console_db_path()`` 的 SQLite WAL 持久化实现：
1. 账号级每日配额、发布时间窗口（北京时间 UTC+8）、最小间隔与跨日自动顺延策略。
2. 跨午夜/超窗队列自动顺延（``rollover_expired_items``）并联动 ``notify_hub`` 发送站内/Webhook 通知。
3. 7 日批量发布健康报告（总体成功率、状态分布与按账号明细）。
"""
from __future__ import annotations

import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import notify_hub
from .db_paths import console_db_path

BJ_TZ = timezone(timedelta(hours=8))
VALID_STATUSES = frozenset({"queued", "rolled_over", "running", "done", "need_verify", "failed"})
_ACTIVE_SLOT_STATUSES = ("queued", "rolled_over", "running", "done", "need_verify")
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

_DB_LOCK = threading.RLock()
_INITIALIZED_DBS: set[str] = set()


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else console_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    _ensure_schema(conn, str(path.resolve()))
    return conn


def _ensure_schema(conn: sqlite3.Connection, key: str) -> None:
    if key in _INITIALIZED_DBS:
        return
    with _DB_LOCK:
        if key in _INITIALIZED_DBS:
            return
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS publish_account_rules (
                owner_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                daily_quota INTEGER NOT NULL DEFAULT 5,
                window_start_hhmm TEXT NOT NULL DEFAULT '09:00',
                window_end_hhmm TEXT NOT NULL DEFAULT '22:00',
                min_interval_min INTEGER NOT NULL DEFAULT 30,
                rollover_enabled INTEGER NOT NULL DEFAULT 1,
                updated_at REAL NOT NULL,
                PRIMARY KEY (owner_id, account_id)
            );

            CREATE TABLE IF NOT EXISTS publish_overnight_queue (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT 'douyin',
                title TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL DEFAULT '',
                media_path TEXT NOT NULL DEFAULT '',
                goods_id TEXT NOT NULL DEFAULT '',
                scheduled_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                aweme_id TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_overnight_owner_acc_sched
                ON publish_overnight_queue(owner_id, account_id, scheduled_at);
            CREATE INDEX IF NOT EXISTS idx_overnight_owner_status
                ON publish_overnight_queue(owner_id, status, scheduled_at);
            """
        )
        conn.commit()
        _INITIALIZED_DBS.add(key)


def _parse_hhmm(raw: str, default: str) -> Tuple[int, int, str]:
    val = str(raw or "").strip() or default
    m = _HHMM_RE.match(val)
    if not m:
        raise ValueError(f"时间格式无效（应为 HH:MM）：{val}")
    return int(m.group(1)), int(m.group(2)), val


def _to_bj_dt(value: Optional[Any] = None) -> datetime:
    if value is None:
        return datetime.now(BJ_TZ)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=BJ_TZ)
        return value.astimezone(BJ_TZ)
    raw = str(value).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(raw[:19], fmt).replace(tzinfo=BJ_TZ)
        except ValueError:
            continue
    raise ValueError(f"无法解析北京时间：{value}")


def _fmt_bj(dt: datetime) -> str:
    return dt.astimezone(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _row_to_rule(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "owner_id": row["owner_id"],
        "account_id": row["account_id"],
        "daily_quota": int(row["daily_quota"]),
        "window_start_hhmm": row["window_start_hhmm"],
        "window_end_hhmm": row["window_end_hhmm"],
        "min_interval_min": int(row["min_interval_min"]),
        "rollover_enabled": bool(row["rollover_enabled"]),
        "updated_at": row["updated_at"],
    }


def upsert_account_rule(
    owner_id: str,
    account_id: str,
    *,
    daily_quota: int = 5,
    window_start_hhmm: str = "09:00",
    window_end_hhmm: str = "22:00",
    min_interval_min: int = 30,
    rollover_enabled: bool = True,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    oid = str(owner_id or "").strip()
    aid = str(account_id or "").strip()
    if not oid or not aid:
        raise ValueError("owner_id 与 account_id 不能为空")
    quota = max(1, min(int(daily_quota), 200))
    interval = max(1, min(int(min_interval_min), 1440))
    sh, sm, s_str = _parse_hhmm(window_start_hhmm, "09:00")
    eh, em, e_str = _parse_hhmm(window_end_hhmm, "22:00")
    if (eh, em) <= (sh, sm):
        raise ValueError("窗口结束时间必须晚于开始时间（同一自然日 HH:MM）")
    now_ts = time.time()
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO publish_account_rules
                (owner_id, account_id, daily_quota, window_start_hhmm, window_end_hhmm,
                 min_interval_min, rollover_enabled, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_id, account_id) DO UPDATE SET
                daily_quota = excluded.daily_quota,
                window_start_hhmm = excluded.window_start_hhmm,
                window_end_hhmm = excluded.window_end_hhmm,
                min_interval_min = excluded.min_interval_min,
                rollover_enabled = excluded.rollover_enabled,
                updated_at = excluded.updated_at
            """,
            (oid, aid, quota, s_str, e_str, interval, 1 if rollover_enabled else 0, now_ts),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM publish_account_rules WHERE owner_id = ? AND account_id = ?",
            (oid, aid),
        ).fetchone()
    return _row_to_rule(row)


def get_account_rule(
    owner_id: str,
    account_id: str,
    *,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    oid = str(owner_id or "").strip()
    aid = str(account_id or "").strip()
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM publish_account_rules WHERE owner_id = ? AND account_id = ?",
            (oid, aid),
        ).fetchone()
    if row:
        return _row_to_rule(row)
    return {
        "owner_id": oid,
        "account_id": aid,
        "daily_quota": 5,
        "window_start_hhmm": "09:00",
        "window_end_hhmm": "22:00",
        "min_interval_min": 30,
        "rollover_enabled": True,
        "updated_at": 0.0,
    }


def list_account_rules(owner_id: str, *, db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    oid = str(owner_id or "").strip()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM publish_account_rules WHERE owner_id = ? ORDER BY updated_at DESC",
            (oid,),
        ).fetchall()
    return [_row_to_rule(r) for r in rows]


def _row_to_item(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "owner_id": row["owner_id"],
        "account_id": row["account_id"],
        "platform": row["platform"],
        "title": row["title"],
        "content": row["content"],
        "media_path": row["media_path"],
        "goods_id": row["goods_id"],
        "scheduled_at": row["scheduled_at"],
        "status": row["status"],
        "attempts": int(row["attempts"]),
        "last_error": row["last_error"],
        "aweme_id": row["aweme_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def plan_next_slot(
    owner_id: str,
    account_id: str,
    *,
    now: Optional[Any] = None,
    exclude_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> str:
    """按北京时间计算下一个合法发布时间槽（尊重日配额、窗口、最小间隔与跨日自动顺延）。"""
    oid = str(owner_id or "").strip()
    aid = str(account_id or "").strip()
    rule = get_account_rule(oid, aid, db_path=db_path)
    sh, sm, _ = _parse_hhmm(rule["window_start_hhmm"], "09:00")
    eh, em, _ = _parse_hhmm(rule["window_end_hhmm"], "22:00")
    quota = int(rule["daily_quota"])
    interval = timedelta(minutes=int(rule["min_interval_min"]))
    rollover = bool(rule["rollover_enabled"])

    now_dt = _to_bj_dt(now).replace(second=0, microsecond=0)
    placeholders = ",".join("?" for _ in _ACTIVE_SLOT_STATUSES)

    with _connect(db_path) as conn:
        for day_offset in range(0, 60):
            if day_offset > 0 and not rollover:
                raise ValueError("当日发布配额已满或已超出发布窗口，且未开启跨日自动顺延")
            day_date = (now_dt + timedelta(days=day_offset)).date()
            day_prefix = day_date.strftime("%Y-%m-%d")
            win_start = datetime(day_date.year, day_date.month, day_date.day, sh, sm, 0, tzinfo=BJ_TZ)
            win_end = datetime(day_date.year, day_date.month, day_date.day, eh, em, 0, tzinfo=BJ_TZ)

            sql = (
                f"SELECT scheduled_at FROM publish_overnight_queue "
                f"WHERE owner_id = ? AND account_id = ? AND status IN ({placeholders}) "
                f"AND scheduled_at LIKE ?"
            )
            params: List[Any] = [oid, aid, *_ACTIVE_SLOT_STATUSES, f"{day_prefix}%"]
            if exclude_id:
                sql += " AND id != ?"
                params.append(exclude_id)
            sql += " ORDER BY scheduled_at ASC"
            rows = conn.execute(sql, params).fetchall()

            if len(rows) >= quota:
                continue

            candidate = win_start if day_offset > 0 else max(now_dt, win_start)
            if rows:
                last_dt = _to_bj_dt(rows[-1]["scheduled_at"])
                candidate = max(candidate, last_dt + interval)

            if candidate <= win_end:
                return _fmt_bj(candidate)

    raise ValueError("未来 60 天内均无可用发布排期槽位")


def enqueue_overnight_item(
    owner_id: str,
    account_id: str,
    *,
    platform: str = "douyin",
    title: str = "",
    content: str = "",
    media_path: str = "",
    goods_id: str = "",
    scheduled_at: str = "",
    now: Optional[Any] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    oid = str(owner_id or "").strip()
    aid = str(account_id or "").strip()
    if not oid or not aid:
        raise ValueError("owner_id 与 account_id 不能为空")
    slot = _fmt_bj(_to_bj_dt(scheduled_at)) if str(scheduled_at or "").strip() else plan_next_slot(
        oid, aid, now=now, db_path=db_path
    )
    item_id = f"ovq_{secrets.token_hex(8)}"
    now_ts = time.time()
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO publish_overnight_queue
                (id, owner_id, account_id, platform, title, content, media_path, goods_id,
                 scheduled_at, status, attempts, last_error, aweme_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 0, '', '', ?, ?)
            """,
            (item_id, oid, aid, str(platform or "douyin").strip() or "douyin",
             str(title or "").strip(), str(content or "").strip(),
             str(media_path or "").strip(), str(goods_id or "").strip(),
             slot, now_ts, now_ts),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM publish_overnight_queue WHERE id = ?", (item_id,)
        ).fetchone()
    return _row_to_item(row)


def list_overnight_queue(
    owner_id: str,
    account_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 100,
    *,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    oid = str(owner_id or "").strip()
    lim = max(1, min(int(limit or 100), 500))
    sql = "SELECT * FROM publish_overnight_queue WHERE owner_id = ?"
    params: List[Any] = [oid]
    if account_id:
        sql += " AND account_id = ?"
        params.append(str(account_id).strip())
    if status:
        sql += " AND status = ?"
        params.append(str(status).strip())
    sql += " ORDER BY scheduled_at ASC, created_at ASC LIMIT ?"
    params.append(lim)
    with _connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_item(r) for r in rows]


def delete_overnight_item(
    owner_id: str,
    item_id: str,
    *,
    db_path: Optional[Path] = None,
) -> bool:
    oid = str(owner_id or "").strip()
    iid = str(item_id or "").strip()
    with _connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM publish_overnight_queue WHERE owner_id = ? AND id = ?",
            (oid, iid),
        )
        conn.commit()
        return int(cur.rowcount or 0) > 0


def rollover_expired_items(
    owner_id: str,
    *,
    now: Optional[Any] = None,
    dispatch_webhooks: bool = True,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """将已过期/跨午夜未执行的 queued 任务顺延至次日或下一个合法窗口，并发送通知。"""
    oid = str(owner_id or "").strip()
    now_dt = _to_bj_dt(now)
    now_str = _fmt_bj(now_dt)
    now_ts = time.time()

    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM publish_overnight_queue
            WHERE owner_id = ? AND status = 'queued' AND scheduled_at < ?
            ORDER BY scheduled_at ASC
            """,
            (oid, now_str),
        ).fetchall()

    moved: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for row in rows:
        item = _row_to_item(row)
        rule = get_account_rule(oid, item["account_id"], db_path=db_path)
        if not rule.get("rollover_enabled", True):
            skipped.append({"id": item["id"], "reason": "rollover_disabled"})
            continue
        item_dt = _to_bj_dt(item["scheduled_at"])
        # 若跨午夜或已超过今日窗口结束时间，从次日 00:00 或当前时间起计算新槽位
        next_day_floor = datetime(
            item_dt.year, item_dt.month, item_dt.day, 0, 0, 0, tzinfo=BJ_TZ
        ) + timedelta(days=1)
        base_dt = max(now_dt, next_day_floor)
        new_slot = plan_next_slot(
            oid, item["account_id"], now=base_dt, exclude_id=item["id"], db_path=db_path
        )
        with _connect(db_path) as conn:
            conn.execute(
                """
                UPDATE publish_overnight_queue
                SET scheduled_at = ?, status = 'rolled_over', updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (new_slot, now_ts, item["id"], oid),
            )
            conn.commit()
        item["old_scheduled_at"] = item["scheduled_at"]
        item["scheduled_at"] = new_slot
        item["status"] = "rolled_over"
        moved.append(item)

    if moved:
        notify_hub.emit_notification(
            oid,
            level="info",
            category="publish",
            title=f"隔夜排期自动顺延 {len(moved)} 条",
            message=f"已将 {len(moved)} 条跨日/超窗待发任务顺延至下一个合法发布窗口。",
            payload={"rolled_over_count": len(moved), "item_ids": [m["id"] for m in moved]},
            dispatch_webhooks=dispatch_webhooks,
            db_path=db_path,
        )
    return {"rolled_over_count": len(moved), "items": moved, "skipped": skipped}


def build_batch_report(
    owner_id: str,
    *,
    days: int = 7,
    now: Optional[Any] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """统计最近 N 天批量发布健康指标（总数、各状态分布、按账号明细与成功率）。"""
    oid = str(owner_id or "").strip()
    span_days = max(1, min(int(days or 7), 90))
    now_dt = _to_bj_dt(now)
    cutoff_ts = now_dt.timestamp() - span_days * 86400

    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT account_id, status FROM publish_overnight_queue
            WHERE owner_id = ? AND (created_at >= ? OR updated_at >= ?)
            """,
            (oid, cutoff_ts, cutoff_ts),
        ).fetchall()

    counts: Dict[str, int] = {
        "total": 0,
        "done": 0,
        "queued": 0,
        "rolled_over": 0,
        "running": 0,
        "need_verify": 0,
        "failed": 0,
    }
    by_acc: Dict[str, Dict[str, Any]] = {}

    for r in rows:
        acc = str(r["account_id"] or "unknown")
        st = str(r["status"] or "queued")
        counts["total"] += 1
        if st in counts:
            counts[st] += 1
        entry = by_acc.setdefault(
            acc,
            {
                "account_id": acc,
                "total": 0,
                "done": 0,
                "queued": 0,
                "rolled_over": 0,
                "running": 0,
                "need_verify": 0,
                "failed": 0,
                "success_rate": 0.0,
            },
        )
        entry["total"] += 1
        if st in entry:
            entry[st] += 1

    def _calc_rate(done_n: int, failed_n: int, verify_n: int) -> float:
        settled = done_n + failed_n + verify_n
        if settled <= 0:
            return 0.0
        return round((done_n / settled) * 100.0, 2)

    accounts_list: List[Dict[str, Any]] = []
    for acc_id in sorted(by_acc.keys()):
        e = by_acc[acc_id]
        e["success_rate"] = _calc_rate(e["done"], e["failed"], e["need_verify"])
        accounts_list.append(e)

    return {
        "days": span_days,
        **counts,
        "success_rate": _calc_rate(counts["done"], counts["failed"], counts["need_verify"]),
        "by_account": accounts_list,
    }
