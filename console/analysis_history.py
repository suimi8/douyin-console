# -*- coding: utf-8 -*-
"""AI 分析历史持久化（独立模块，自带 SQLite 迁移，幂等）。

设计说明（2026-12 分析历史任务）：
* 另一模块正在 store.py 上并发加 creator_snapshots 表，为避免同文件
  冲突，本模块**独立管理**自己的表 ``ai_analysis_history``，存放在
  console/data/analysis_history.db（独立连接，WAL 模式），不动 store.py。
* 所有查询/删除**强制**按 owner_id 过滤（fail-closed）：非 admin 只能
  访问 owner_id 完全等于自己的行；owner_id 为空时匹配不到任何行。
* 分析输入在落库前统一经 :func:`sanitize_payload` 递归脱敏：任何键名
  含 cookie / authorization / token / secret / password / api_key 的
  字段一律删除，绝不落盘。
* created_at 同时保存毫秒时间戳与 ISO 字符串，便于前端展示与排序。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from .db_paths import console_db_path

_SCHEMA_VERSION = 1

# 敏感键黑名单：命中任意子串即整键删除（大小写不敏感）
_SENSITIVE_KEY_RE = re.compile(
    r"(cookie|authorization|token|secret|password|passwd|api[_-]?key|"
    r"access[_-]?key|session[_-]?id|bearer)", re.I)

_DEFAULT_DB = str(console_db_path().resolve().with_name('analysis_history.db'))

_lock = threading.RLock()
_conn: Optional[sqlite3.Connection] = None
_db_path: str = _DEFAULT_DB


# ---------------------------------------------------------------- 脱敏
def sanitize_payload(value: Any, _depth: int = 0) -> Any:
    """递归脱敏：删除所有敏感键（cookie/authorization/token 等）。"""
    if _depth > 8:
        return None
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            if _SENSITIVE_KEY_RE.search(str(k)):
                continue
            out[str(k)] = sanitize_payload(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_payload(v, _depth + 1) for v in value]
    return value


# ---------------------------------------------------------------- 连接与迁移
def init_db(db_path: Optional[str] = None) -> str:
    """幂等初始化（可重复调用；测试可传入临时路径重置连接）。"""
    global _conn, _db_path
    with _lock:
        if db_path:
            _db_path = db_path
        d = os.path.dirname(os.path.abspath(_db_path))
        os.makedirs(d, exist_ok=True)
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
            _conn = None
        conn = sqlite3.connect(_db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except Exception:
            pass
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ai_analysis_history ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " report_id TEXT NOT NULL,"
            " owner_id TEXT NOT NULL,"
            " scope TEXT NOT NULL DEFAULT 'creator',"  # creator=博主级 / post=作品级
            " sec_uid TEXT,"
            " aweme_id TEXT,"
            " model_name TEXT,"
            " window_days INTEGER,"
            " input_json TEXT NOT NULL,"
            " report_json TEXT NOT NULL,"
            " is_replay INTEGER NOT NULL DEFAULT 0,"
            " replay_of_report_id TEXT,"
            " created_at_ms INTEGER NOT NULL,"
            " created_at_iso TEXT NOT NULL,"
            " UNIQUE(owner_id, report_id))")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_aah_owner_scope "
                     "ON ai_analysis_history(owner_id, scope, created_at_ms)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_aah_sec "
                     "ON ai_analysis_history(owner_id, sec_uid, created_at_ms)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_aah_aweme "
                     "ON ai_analysis_history(owner_id, aweme_id, created_at_ms)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_aah_replay_of "
                     "ON ai_analysis_history(replay_of_report_id)")
        conn.commit()
        _conn = conn
        return _db_path


def _ensure() -> sqlite3.Connection:
    if _conn is None:
        init_db()
    assert _conn is not None
    return _conn


def _now_pair() -> Tuple[int, str]:
    ms = int(time.time() * 1000)
    iso = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat()
    return ms, iso


def _row_to_record(row: sqlite3.Row, full: bool = False) -> Dict[str, Any]:
    rec = {
        "report_id": row["report_id"],
        "analysis_id": row["report_id"],
        "owner_id": row["owner_id"],
        "scope": row["scope"],
        "sec_uid": row["sec_uid"],
        "aweme_id": row["aweme_id"],
        "model_name": row["model_name"],
        "window_days": row["window_days"],
        "is_replay": bool(row["is_replay"]),
        "replay_of_report_id": row["replay_of_report_id"],
        "created_at_ms": row["created_at_ms"],
        "created_at_iso": row["created_at_iso"],
    }
    if full:
        def _loads(text: Any) -> Any:
            try:
                return json.loads(text)
            except Exception:
                return None
        rec["input"] = _loads(row["input_json"])
        rec["report"] = _loads(row["report_json"])
    return rec


# ---------------------------------------------------------------- 写入
def save_analysis(owner_id: str, scope: str, sec_uid: Optional[str],
                  aweme_id: Optional[str], model_name: Optional[str],
                  input_payload: Any, report: Any, window_days: int = 30,
                  is_replay: bool = False, replay_of_report_id: Optional[str] = None,
                  report_id: Optional[str] = None) -> Dict[str, Any]:
    """全量保存一次分析（输入脱敏后落库）。返回轻量记录（含 report_id）。"""
    owner = str(owner_id or "").strip()
    if not owner:
        raise ValueError("owner_id 不能为空（fail-closed）")
    if scope not in ("creator", "post"):
        raise ValueError("scope 必须是 creator 或 post")
    safe_input = sanitize_payload(input_payload)
    ms, iso = _now_pair()
    rid = str(report_id) if report_id else "rpt_%s" % uuid4().hex[:20]
    with _lock:
        conn = _ensure()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO ai_analysis_history(report_id, owner_id, scope, sec_uid, "
            "aweme_id, model_name, window_days, input_json, report_json, "
            "is_replay, replay_of_report_id, created_at_ms, created_at_iso) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, owner, scope,
             str(sec_uid) if sec_uid else None,
             str(aweme_id) if aweme_id else None,
             str(model_name) if model_name else None,
             int(window_days),
             json.dumps(safe_input, ensure_ascii=False, default=str),
             json.dumps(sanitize_payload(report), ensure_ascii=False, default=str),
             1 if is_replay else 0,
             str(replay_of_report_id) if replay_of_report_id else None,
             ms, iso))
        conn.commit()
        cur.close()
    return {"report_id": rid, "analysis_id": rid, "owner_id": owner, "scope": scope,
            "created_at_ms": ms, "created_at_iso": iso,
            "is_replay": is_replay,
            "replay_of_report_id": replay_of_report_id}


# ---------------------------------------------------------------- 查询（租户 fail-closed）
def list_history(owner_id: str, *, is_admin: bool = False,
                 scope: Optional[str] = None, account_id: Optional[str] = None,
                 sec_uid: Optional[str] = None, aweme_id: Optional[str] = None,
                 start_ms: Optional[int] = None, end_ms: Optional[int] = None,
                 page: int = 1, page_size: int = 20) -> Dict[str, Any]:
    """分页列表（按 owner/scope/sec_uid/aweme_id/时间范围过滤，新→旧）。"""
    owner = str(owner_id or "").strip()
    where: List[str] = []
    args: List[Any] = []
    if not owner:
        return {"items": [], "total": 0, "page": 1, "page_size": page_size}
    if not is_admin:
        where.append("owner_id=?")
        args.append(owner)
    if account_id:
        # Filter before pagination. Old records with no known source are not attributed to any account.
        where.append("CASE WHEN json_valid(input_json) THEN json_extract(input_json, '$.account_id') END=?")
        args.append(account_id)
    if scope:
        where.append("scope=?")
        args.append(scope)
    if sec_uid:
        where.append("sec_uid=?")
        args.append(sec_uid)
    if aweme_id:
        where.append("aweme_id=?")
        args.append(aweme_id)
    if start_ms is not None:
        where.append("created_at_ms>=?")
        args.append(int(start_ms))
    if end_ms is not None:
        where.append("created_at_ms<=?")
        args.append(int(end_ms))
    cond = ("WHERE " + " AND ".join(where)) if where else ""
    limit = max(1, min(int(page_size), 100))
    off = (max(1, int(page)) - 1) * limit
    with _lock:
        conn = _ensure()
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM ai_analysis_history %s" % cond,
                    tuple(args))
        total = int((cur.fetchone() or [0])[0])
        cur.execute("SELECT report_id, owner_id, scope, sec_uid, aweme_id, model_name, window_days, "
                    "is_replay, replay_of_report_id, created_at_ms, created_at_iso FROM ai_analysis_history %s "
                    "ORDER BY created_at_ms DESC, id DESC LIMIT ? OFFSET ?"
                    % cond, tuple(args) + (limit, off))
        rows = cur.fetchall()
        cur.close()
    items = [_row_to_record(r, full=False) for r in rows]
    return {"items": items, "total": total, "page": max(1, int(page)),
            "page_size": limit}


def get_history(owner_id: str, report_id: str, *,
                is_admin: bool = False) -> Optional[Dict[str, Any]]:
    """单条详情（含完整输入/输出）。非 admin 严格限定 owner_id。"""
    owner = str(owner_id or "").strip()
    if not owner or not report_id:
        return None
    with _lock:
        conn = _ensure()
        cur = conn.cursor()
        if is_admin:
            cur.execute("SELECT * FROM ai_analysis_history WHERE report_id=?",
                        (str(report_id),))
        else:
            cur.execute("SELECT * FROM ai_analysis_history "
                        "WHERE report_id=? AND owner_id=?",
                        (str(report_id), owner))
        row = cur.fetchone()
        cur.close()
    return _row_to_record(row, full=True) if row is not None else None


def delete_history(owner_id: str, report_id: str, *,
                   is_admin: bool = False) -> bool:
    """删除单条。非 admin 严格限定 owner_id；返回是否真的删除。"""
    owner = str(owner_id or "").strip()
    if not owner or not report_id:
        return False
    with _lock:
        conn = _ensure()
        cur = conn.cursor()
        if is_admin:
            cur.execute("DELETE FROM ai_analysis_history WHERE report_id=?",
                        (str(report_id),))
        else:
            cur.execute("DELETE FROM ai_analysis_history "
                        "WHERE report_id=? AND owner_id=?",
                        (str(report_id), owner))
        deleted = cur.rowcount > 0
        conn.commit()
        cur.close()
    return deleted


def close_db() -> None:
    """测试收尾用：关闭并重置连接（下次访问会自动重建）。"""
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
        _conn = None