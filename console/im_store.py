"""SQLite-backed send log and quota source of truth.

One row per send attempt (status ok/blocked/error/dry_run). Daily quota counts
`ok` rows for the local calendar date; the minute window counts `ok` rows
newer than ts - 60 so refused attempts never consume.

Rows are partitioned by ``account_id`` (empty string = legacy/default account),
so one account exhausting its quota never blocks another account.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from typing import Optional, Tuple

_SCHEMA = """
CREATE TABLE IF NOT EXISTS im_send_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    ts REAL NOT NULL,
    account_id TEXT NOT NULL DEFAULT '',
    conv_key TEXT NOT NULL DEFAULT '',
    conv_id_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    chars INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_im_send_log_date_ts ON im_send_log (date, ts);
"""

_ACCOUNT_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_im_send_log_account_date_ts"
    " ON im_send_log (account_id, date, ts)")

_DEFAULT_DB = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "im_send.db"
)

_STATUSES = ("ok", "blocked", "error", "dry_run", "reserved")


def local_date(ts: float) -> str:
    """Local calendar date (YYYY-MM-DD) for a timestamp."""
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def conv_hash(conv_key: str) -> str:
    """First 16 hex chars of sha256(conv_key); empty string for empty key."""
    if not conv_key:
        return ""
    return hashlib.sha256(conv_key.encode("utf-8")).hexdigest()[:16]


def _migrate(conn: sqlite3.Connection) -> None:
    """Idempotently add account_id and its index to pre-multi-account DBs."""
    cols = {str(row[1]) for row in conn.execute(
        "PRAGMA table_info(im_send_log)").fetchall()}
    if "account_id" not in cols:
        conn.execute(
            "ALTER TABLE im_send_log"
            " ADD COLUMN account_id TEXT NOT NULL DEFAULT ''")
    conn.execute(_ACCOUNT_INDEX)


class IMMessageStore:
    """Thread-safe, persistent send log backed by one SQLite file."""

    def __init__(self, path: Optional[str] = None):
        path = path or os.environ.get("DY_IM_DB_PATH") or _DEFAULT_DB
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.Lock()
        self._reservation_ttl = max(
            0.0, float(os.environ.get("IM_RESERVATION_TTL_S", "600") or 600))
        self._conn = sqlite3.connect(path, timeout=5, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.executescript(_SCHEMA)
        _migrate(self._conn)
        self._conn.commit()

    def record(self, status: str, ts: float, conv_key: str = "",
               reason: str = "", chars: int = 0,
               account_id: str = "") -> int:
        """Append one attempt row; the calendar date is derived from ts."""
        if status not in _STATUSES:
            status = "error"
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO im_send_log"
                "(date, ts, account_id, conv_key, conv_id_hash, status,"
                " reason, chars) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (local_date(ts), float(ts), str(account_id or ""), conv_key,
                 conv_hash(conv_key), status, reason, int(chars)),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def set_status(self, row_id: int, status: str, reason: str = "",
                   account_id: Optional[str] = None) -> None:
        """Move a reservation to its final status.

        When ``account_id`` is given the update is scoped to that account so a
        caller can never mutate another account's reservation by row id.
        """
        if status not in _STATUSES:
            status = "error"
        # SEC-22: 增加 AND status='reserved' 约束，防止乱序错误回调覆盖已成功的终态
        sql = "UPDATE im_send_log SET status=?, reason=? WHERE id=? AND status='reserved'"
        args = [status, reason or "", int(row_id)]
        if account_id is not None:
            sql += " AND account_id=?"
            args.append(str(account_id or ""))
        with self._lock:
            self._conn.execute(sql, tuple(args))
            self._conn.commit()

    def delete(self, row_id: int, account_id: Optional[str] = None) -> None:
        """Remove a reservation (used when no request was ever attempted)."""
        sql = "DELETE FROM im_send_log WHERE id=?"
        args = [int(row_id)]
        if account_id is not None:
            sql += " AND account_id=?"
            args.append(str(account_id or ""))
        with self._lock:
            self._conn.execute(sql, tuple(args))
            self._conn.commit()

    def status_counts(self, now: float,
                      account_id: str = "") -> Tuple[int, int]:
        """(day_used, minute_used) including pending reservations."""
        date = local_date(now)
        acct = str(account_id or "")
        with self._lock:
            day = self._conn.execute(
                "SELECT COUNT(*) FROM im_send_log"
                " WHERE account_id=? AND date=?"
                " AND status IN ('ok','reserved')", (acct, date)
            ).fetchone()[0]
            minute = self._conn.execute(
                "SELECT COUNT(*) FROM im_send_log"
                " WHERE account_id=? AND ts > ?"
                " AND status IN ('ok','reserved')",
                (acct, float(now) - 60.0),
            ).fetchone()[0]
        return int(day), int(minute)

    def reserve(self, now: float, limit_per_day: int, limit_per_minute: int,
                conv_key: str = "", chars: int = 0, account_id: str = ""
                ) -> Tuple[bool, str, int, int, int]:
        """Atomically check quotas and insert a pending reservation.

        Returns (ok, reason, row_id, day_used, minute_used). The reservation is
        counted until commit()/set_status() moves it out of `reserved`.
        Quota checks only see rows for ``account_id``.
        """
        date = local_date(now)
        acct = str(account_id or "")
        with self._lock:
            # 进程崩溃留下的 reserved 行不能永久占额度; 超过 TTL 视为失败。
            # 清理同样限定账号, 避免一个账号的陈旧行影响其他账号。
            if self._reservation_ttl > 0:
                self._conn.execute(
                    "UPDATE im_send_log SET status='error',"
                    " reason='stale_reservation'"
                    " WHERE account_id=? AND status='reserved' AND ts < ?",
                    (acct, float(now) - self._reservation_ttl))
            day = self._conn.execute(
                "SELECT COUNT(*) FROM im_send_log"
                " WHERE account_id=? AND date=?"
                " AND status IN ('ok','reserved')", (acct, date)
            ).fetchone()[0]
            minute = self._conn.execute(
                "SELECT COUNT(*) FROM im_send_log"
                " WHERE account_id=? AND ts > ?"
                " AND status IN ('ok','reserved')",
                (acct, float(now) - 60.0),
            ).fetchone()[0]
            if limit_per_minute > 0 and minute >= limit_per_minute:
                self._conn.execute(
                    "INSERT INTO im_send_log"
                    "(date, ts, account_id, conv_key, conv_id_hash, status,"
                    " reason, chars)"
                    " VALUES (?, ?, ?, ?, ?, 'blocked', 'minute_limit', ?)",
                    (date, float(now), acct, conv_key, conv_hash(conv_key),
                     int(chars)),
                )
                self._conn.commit()
                return False, "minute_limit", 0, int(day), int(minute)
            if limit_per_day > 0 and day >= limit_per_day:
                self._conn.execute(
                    "INSERT INTO im_send_log"
                    "(date, ts, account_id, conv_key, conv_id_hash, status,"
                    " reason, chars)"
                    " VALUES (?, ?, ?, ?, ?, 'blocked', 'day_limit', ?)",
                    (date, float(now), acct, conv_key, conv_hash(conv_key),
                     int(chars)),
                )
                self._conn.commit()
                return False, "day_limit", 0, int(day), int(minute)
            cur = self._conn.execute(
                "INSERT INTO im_send_log"
                "(date, ts, account_id, conv_key, conv_id_hash, status,"
                " reason, chars)"
                " VALUES (?, ?, ?, ?, ?, 'reserved', '', ?)",
                (date, float(now), acct, conv_key, conv_hash(conv_key),
                 int(chars)),
            )
            self._conn.commit()
            return True, "", int(cur.lastrowid or 0), int(day) + 1, int(minute) + 1

    def day_count(self, date: str, status: str = "ok",
                  account_id: str = "") -> int:
        """Rows for one local date, status and account."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM im_send_log"
                " WHERE account_id=? AND date = ? AND status = ?",
                (str(account_id or ""), date, status),
            ).fetchone()
        return int(row[0])

    def minute_count(self, ts: float, account_id: str = "") -> int:
        """`ok` rows newer than ts - 60 for one account."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM im_send_log"
                " WHERE account_id=? AND ts > ? AND status = 'ok'",
                (str(account_id or ""), float(ts) - 60.0),
            ).fetchone()
        return int(row[0])

    def last_sent_ts(self, account_id: str = "") -> Optional[float]:
        """Latest `ok` row timestamp for one account, or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT ts FROM im_send_log"
                " WHERE account_id=? AND status = 'ok'"
                " ORDER BY id DESC LIMIT 1", (str(account_id or ""),)
            ).fetchone()
        return float(row[0]) if row else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()
