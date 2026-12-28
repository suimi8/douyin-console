# -*- coding: utf-8 -*-
"""统一通知中心与多渠道 Webhook 推送引擎（企微 / 钉钉 / 飞书 / 通用 Webhook）。

基于 ``console.db_paths.console_db_path()`` 的 SQLite WAL 持久化，严格按 ``owner_id`` 隔离，
并复用 ``console.netguard`` 防护 Webhook SSRF（阻断非 http(s)、回环/私网/云元数据地址）。
"""
from __future__ import annotations

import json
import logging
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlparse

import httpx

from . import netguard
from .db_paths import console_db_path

logger = logging.getLogger(__name__)

VALID_LEVELS = frozenset({"info", "success", "warn", "error"})
VALID_MIN_LEVELS = frozenset({"info", "warn", "error"})
_LEVEL_RANK: Dict[str, int] = {"info": 1, "success": 2, "warn": 3, "error": 4}

ALL_CATEGORIES: tuple[str, ...] = (
    "publish",
    "risk_control",
    "auto_edit",
    "live",
    "parse_collect",
    "engagement",
    "growth_outbound",
    "ecommerce",
    "ai_proxy",
    "analytics",
    "media_assets",
    "account_system",
    "system",
)
VALID_CATEGORIES = frozenset(ALL_CATEGORIES)
VALID_CHANNEL_TYPES = frozenset({"wecom", "dingtalk", "feishu", "webhook"})

CATEGORY_META: List[Dict[str, str]] = [
    {"key": "publish", "zh": "发布与排期", "en": "Publish & Schedule"},
    {"key": "risk_control", "zh": "风控与审核", "en": "Risk Control"},
    {"key": "auto_edit", "zh": "自动剪辑", "en": "Auto Edit"},
    {"key": "live", "zh": "直播监控", "en": "Live Streaming"},
    {"key": "parse_collect", "zh": "解析与采集", "en": "Parse & Collect"},
    {"key": "engagement", "zh": "互动与私信", "en": "Engagement & IM"},
    {"key": "growth_outbound", "zh": "拓客与外呼", "en": "Growth & Outbound"},
    {"key": "ecommerce", "zh": "电商与带货", "en": "E-Commerce"},
    {"key": "ai_proxy", "zh": "AI 反代网关", "en": "AI Proxy Gateway"},
    {"key": "analytics", "zh": "数据与报表", "en": "Analytics & Reports"},
    {"key": "media_assets", "zh": "素材与媒体库", "en": "Media Assets"},
    {"key": "account_system", "zh": "账号与系统", "en": "Account & System"},
    {"key": "system", "zh": "系统通用", "en": "System General"},
]

_DB_LOCK = threading.RLock()
_INITIALIZED_DBS: set[str] = set()
_DEDUP_LOCK = threading.Lock()
_DEDUP_CACHE: Dict[tuple[str, str, str], float] = {}


def list_categories() -> List[Dict[str, str]]:
    """返回所有受支持的通知业务分类元数据（中英双语）。"""
    return [dict(item) for item in CATEGORY_META]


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
            CREATE TABLE IF NOT EXISTS console_notifications (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                level TEXT NOT NULL DEFAULT 'info',
                category TEXT NOT NULL DEFAULT 'system',
                title TEXT NOT NULL,
                message TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL DEFAULT '{}',
                read_at REAL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_console_notif_owner_created
                ON console_notifications(owner_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_console_notif_owner_read
                ON console_notifications(owner_id, read_at);

            CREATE TABLE IF NOT EXISTS console_notify_channels (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                channel_type TEXT NOT NULL,
                name TEXT NOT NULL,
                webhook_url TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                events_json TEXT NOT NULL DEFAULT '[]',
                min_level TEXT NOT NULL DEFAULT 'info',
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_console_channels_owner
                ON console_notify_channels(owner_id, updated_at DESC);
            """
        )
        try:
            conn.execute(
                "ALTER TABLE console_notify_channels ADD COLUMN min_level TEXT NOT NULL DEFAULT 'info'"
            )
        except sqlite3.OperationalError:
            pass
        conn.commit()
        _INITIALIZED_DBS.add(key)


def validate_webhook_url(url: str, *, resolve_dns: bool = False) -> str:
    """校验 Webhook URL：仅允许 http/https，并复用 netguard 拦阻私网、回环与云元数据地址。"""
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("Webhook URL 不能为空")
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError("Webhook URL 仅支持 http 或 https 协议")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Webhook URL 缺少有效主机名")
    if host in ("localhost", "169.254.169.254", "metadata.google.internal") or host.endswith(".local"):
        raise ValueError(f"Webhook 主机被 SSRF 防护策略拦截：{host}")
    lit = netguard.literal_ip_ok(host)
    if lit is not None:
        ok, why = lit
        if not ok:
            raise ValueError(f"Webhook IP 被 SSRF 防护策略拦截：{why}")
    elif resolve_dns:
        ok, why = netguard.resolved_ips_ok(host)
        if not ok:
            raise ValueError(f"Webhook 域名解析被 SSRF 防护策略拦截：{why}")
    return raw


def _level_badge(level: str) -> str:
    return {
        "info": "INFO",
        "success": "SUCCESS",
        "warn": "WARN",
        "error": "ERROR",
    }.get(level, "INFO")


def build_webhook_payload(
    channel_type: str,
    title: str,
    message: str,
    level: str = "info",
    *,
    category: str = "system",
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """按渠道类型构造企微 / 钉钉 / 飞书 / 通用 JSON Webhook 报文。"""
    ctype = str(channel_type or "webhook").strip().lower()
    lvl = str(level or "info").strip().lower()
    if lvl not in VALID_LEVELS:
        lvl = "info"
    badge = _level_badge(lvl)
    safe_title = str(title or "").strip() or "系统通知"
    safe_msg = str(message or "").strip()

    if ctype == "wecom":
        color = {"success": "info", "warn": "warning", "error": "warning"}.get(lvl, "comment")
        content = f"### [{badge}] {safe_title}\n> <font color=\"{color}\">{safe_msg}</font>"
        return {"msgtype": "markdown", "markdown": {"content": content}}

    if ctype == "dingtalk":
        text = f"### [{badge}] {safe_title}\n\n{safe_msg}"
        return {"msgtype": "markdown", "markdown": {"title": f"[{badge}] {safe_title}", "text": text}}

    if ctype == "feishu":
        template = {"success": "green", "warn": "orange", "error": "red"}.get(lvl, "blue")
        return {
            "msgtype": "interactive",
            "msg_type": "interactive",
            "card": {
                "header": {
                    "template": template,
                    "title": {"tag": "plain_text", "content": f"[{badge}] {safe_title}"},
                },
                "elements": [
                    {"tag": "markdown", "content": safe_msg or safe_title},
                ],
            },
        }

    return {
        "level": lvl,
        "category": category,
        "title": safe_title,
        "message": safe_msg,
        "payload": dict(payload or {}),
        "timestamp": int(time.time()),
    }


def _row_to_notification(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except Exception:
        payload = {}
    return {
        "id": row["id"],
        "owner_id": row["owner_id"],
        "level": row["level"],
        "category": row["category"],
        "title": row["title"],
        "message": row["message"],
        "payload": payload if isinstance(payload, dict) else {},
        "read_at": row["read_at"],
        "is_read": row["read_at"] is not None,
        "created_at": row["created_at"],
    }


def _row_to_channel(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        events = json.loads(row["events_json"] or "[]")
    except Exception:
        events = []
    keys = row.keys()
    raw_min = str(row["min_level"] or "info").strip().lower() if "min_level" in keys else "info"
    min_level = raw_min if raw_min in VALID_MIN_LEVELS else "info"
    return {
        "id": row["id"],
        "owner_id": row["owner_id"],
        "channel_type": row["channel_type"],
        "name": row["name"],
        "webhook_url": row["webhook_url"],
        "enabled": bool(row["enabled"]),
        "events": events if isinstance(events, list) else [],
        "min_level": min_level,
        "updated_at": row["updated_at"],
    }


def emit_notification(
    owner_id: str,
    level: str,
    category: str,
    title: str,
    message: str,
    payload: Optional[Dict[str, Any]] = None,
    dispatch_webhooks: bool = True,
    *,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """写入一条站内通知，并在启用时异步/容错分发至匹配的 Webhook 渠道。"""
    oid = str(owner_id or "").strip()
    if not oid:
        raise ValueError("owner_id 不能为空")
    lvl = str(level or "info").strip().lower()
    if lvl not in VALID_LEVELS:
        lvl = "info"
    cat = str(category or "system").strip().lower()
    if cat not in VALID_CATEGORIES:
        cat = "system"
    nid = f"ntf_{secrets.token_hex(8)}"
    now_ts = time.time()
    payload_obj = dict(payload or {})
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO console_notifications
                (id, owner_id, level, category, title, message, payload_json, read_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (nid, oid, lvl, cat, str(title or "").strip(), str(message or "").strip(),
             json.dumps(payload_obj, ensure_ascii=False), now_ts),
        )
        conn.commit()
    record = {
        "id": nid,
        "owner_id": oid,
        "level": lvl,
        "category": cat,
        "title": str(title or "").strip(),
        "message": str(message or "").strip(),
        "payload": payload_obj,
        "read_at": None,
        "is_read": False,
        "created_at": now_ts,
    }
    if dispatch_webhooks:
        _dispatch_matching_webhooks(oid, record, db_path=db_path)
    return record


def safe_emit(
    owner_id: str,
    level: str,
    category: str,
    title: str,
    message: str,
    payload: Optional[Dict[str, Any]] = None,
    *,
    dispatch_webhooks: bool = True,
    dedup_key: str = "",
    dedup_window_s: float = 60,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """防刷屏去重 + 异步 Webhook 分发 + 永不抛异常的业务通知入口。"""
    try:
        oid = str(owner_id or "").strip()
        if not oid:
            return None
        cat = str(category or "system").strip().lower()
        if cat not in VALID_CATEGORIES:
            cat = "system"
        dkey = str(dedup_key or "").strip()
        if dkey and dedup_window_s > 0:
            now_mono = time.monotonic()
            cache_k = (oid, cat, dkey)
            with _DEDUP_LOCK:
                last_ts = _DEDUP_CACHE.get(cache_k)
                if last_ts is not None and (now_mono - last_ts) < dedup_window_s:
                    return None
                _DEDUP_CACHE[cache_k] = now_mono
                if len(_DEDUP_CACHE) > 2048:
                    cutoff = now_mono - max(dedup_window_s, 300.0)
                    stale = [k for k, ts in _DEDUP_CACHE.items() if ts < cutoff]
                    for k in stale:
                        _DEDUP_CACHE.pop(k, None)
        record = emit_notification(
            oid,
            level,
            cat,
            title,
            message,
            payload=payload,
            dispatch_webhooks=False,
            db_path=db_path,
        )
        if dispatch_webhooks:
            def _async_dispatch() -> None:
                try:
                    _dispatch_webhooks(oid, record, db_path=db_path, sync=True)
                except Exception as exc:
                    logger.debug("safe_emit async webhook dispatch failed: %s", exc)

            t = threading.Thread(target=_async_dispatch, name="notify-hub-safe-emit", daemon=True)
            t.start()
        return record
    except Exception as exc:
        logger.debug("safe_emit suppressed error: %s", exc)
        return None


def list_notifications(
    owner_id: str,
    unread_only: bool = False,
    limit: int = 50,
    *,
    category: str = "",
    level: str = "",
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    oid = str(owner_id or "").strip()
    lim = max(1, min(int(limit or 50), 200))
    sql = "SELECT * FROM console_notifications WHERE owner_id = ?"
    params: List[Any] = [oid]
    if unread_only:
        sql += " AND read_at IS NULL"
    cat = str(category or "").strip().lower()
    if cat and cat != "all":
        sql += " AND category = ?"
        params.append(cat)
    lvl = str(level or "").strip().lower()
    if lvl and lvl != "all":
        sql += " AND level = ?"
        params.append(lvl)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(lim)
    with _connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_notification(r) for r in rows]


def mark_read(
    owner_id: str,
    notification_id: Optional[str] = None,
    *,
    db_path: Optional[Path] = None,
) -> int:
    oid = str(owner_id or "").strip()
    now_ts = time.time()
    with _connect(db_path) as conn:
        if notification_id:
            cur = conn.execute(
                "UPDATE console_notifications SET read_at = ? WHERE owner_id = ? AND id = ? AND read_at IS NULL",
                (now_ts, oid, str(notification_id).strip()),
            )
        else:
            cur = conn.execute(
                "UPDATE console_notifications SET read_at = ? WHERE owner_id = ? AND read_at IS NULL",
                (now_ts, oid),
            )
        conn.commit()
        return int(cur.rowcount or 0)


def unread_count(owner_id: str, *, db_path: Optional[Path] = None) -> int:
    oid = str(owner_id or "").strip()
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(1) AS cnt FROM console_notifications WHERE owner_id = ? AND read_at IS NULL",
            (oid,),
        ).fetchone()
    return int(row["cnt"] if row else 0)


def upsert_channel(
    owner_id: str,
    channel_type: str,
    name: str,
    webhook_url: str,
    enabled: bool = True,
    events: Optional[Sequence[str]] = None,
    channel_id: Optional[str] = None,
    min_level: str = "info",
    *,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    oid = str(owner_id or "").strip()
    if not oid:
        raise ValueError("owner_id 不能为空")
    ctype = str(channel_type or "").strip().lower()
    if ctype not in VALID_CHANNEL_TYPES:
        raise ValueError(f"不支持的通知渠道类型：{ctype}")
    mlvl = str(min_level or "info").strip().lower()
    if mlvl not in VALID_MIN_LEVELS:
        raise ValueError(f"不支持的最低推送级别：{mlvl}")
    safe_name = str(name or "").strip() or f"{ctype}-webhook"
    safe_url = validate_webhook_url(webhook_url, resolve_dns=False)
    ev_list = [str(e).strip() for e in (events or []) if str(e).strip()]
    cid = str(channel_id or "").strip() or f"ch_{secrets.token_hex(6)}"
    now_ts = time.time()
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO console_notify_channels
                (id, owner_id, channel_type, name, webhook_url, enabled, events_json, min_level, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                channel_type = excluded.channel_type,
                name = excluded.name,
                webhook_url = excluded.webhook_url,
                enabled = excluded.enabled,
                events_json = excluded.events_json,
                min_level = excluded.min_level,
                updated_at = excluded.updated_at
            WHERE console_notify_channels.owner_id = excluded.owner_id
            """,
            (cid, oid, ctype, safe_name, safe_url, 1 if enabled else 0,
             json.dumps(ev_list, ensure_ascii=False), mlvl, now_ts),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM console_notify_channels WHERE id = ? AND owner_id = ?",
            (cid, oid),
        ).fetchone()
    if not row:
        raise ValueError("渠道保存失败或无权操作该渠道")
    return _row_to_channel(row)


def list_channels(owner_id: str, *, db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    oid = str(owner_id or "").strip()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM console_notify_channels WHERE owner_id = ? ORDER BY updated_at DESC",
            (oid,),
        ).fetchall()
    return [_row_to_channel(r) for r in rows]


def delete_channel(owner_id: str, channel_id: str, *, db_path: Optional[Path] = None) -> bool:
    oid = str(owner_id or "").strip()
    cid = str(channel_id or "").strip()
    with _connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM console_notify_channels WHERE owner_id = ? AND id = ?",
            (oid, cid),
        )
        conn.commit()
        return int(cur.rowcount or 0) > 0


def _send_webhook_sync(url: str, body: Dict[str, Any], timeout_s: float = 8.0) -> Dict[str, Any]:
    safe_url = validate_webhook_url(url, resolve_dns=True)
    with httpx.Client(timeout=timeout_s, follow_redirects=False) as client:
        resp = client.post(safe_url, json=body)
    ok = 200 <= resp.status_code < 300
    return {
        "ok": ok,
        "status_code": resp.status_code,
        "detail": resp.text[:300] if not ok else "推送成功",
    }


def _channel_matches(channel: Dict[str, Any], notification: Dict[str, Any]) -> bool:
    if not channel.get("enabled"):
        return False
    cat = str(notification.get("category") or "system").strip().lower()
    events = channel.get("events") or []
    if events and "*" not in events and cat not in events:
        return False
    lvl = str(notification.get("level") or "info").strip().lower()
    min_lvl = str(channel.get("min_level") or "info").strip().lower()
    return _LEVEL_RANK.get(lvl, 1) >= _LEVEL_RANK.get(min_lvl, 1)


def _dispatch_webhooks(
    owner_id: str,
    notification: Dict[str, Any],
    *,
    db_path: Optional[Path] = None,
    sync: bool = False,
) -> List[Dict[str, Any]]:
    channels = list_channels(owner_id, db_path=db_path)
    matched = [c for c in channels if _channel_matches(c, notification)]
    if not matched:
        return []
    cat = str(notification.get("category") or "system")

    def _worker() -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for ch in matched:
            try:
                body = build_webhook_payload(
                    ch["channel_type"],
                    notification["title"],
                    notification["message"],
                    level=notification["level"],
                    category=cat,
                    payload=notification.get("payload"),
                )
                res = _send_webhook_sync(ch["webhook_url"], body)
                results.append({"channel_id": ch["id"], **res})
            except Exception as exc:
                logger.warning("notify_hub webhook dispatch failed (%s): %s", ch.get("id"), exc)
                results.append({"channel_id": ch["id"], "ok": False, "detail": str(exc)})
        return results

    if sync:
        return _worker()
    t = threading.Thread(target=_worker, name="notify-hub-webhook", daemon=True)
    t.start()
    return []


def _dispatch_matching_webhooks(
    owner_id: str,
    notification: Dict[str, Any],
    *,
    db_path: Optional[Path] = None,
) -> None:
    _dispatch_webhooks(owner_id, notification, db_path=db_path, sync=False)


def test_channel(
    owner_id: str,
    channel_id: str,
    *,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """向指定通知渠道发送测试消息（含 SSRF 校验）。"""
    oid = str(owner_id or "").strip()
    cid = str(channel_id or "").strip()
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM console_notify_channels WHERE owner_id = ? AND id = ?",
            (oid, cid),
        ).fetchone()
    if not row:
        raise ValueError("通知渠道不存在或无权访问")
    ch = _row_to_channel(row)
    body = build_webhook_payload(
        ch["channel_type"],
        "通知渠道连通性测试",
        f"渠道「{ch['name']}」({ch['channel_type']}) 连通性测试成功。",
        level="success",
        category="system",
        payload={"channel_id": ch["id"], "test": True},
    )
    try:
        res = _send_webhook_sync(ch["webhook_url"], body)
        return {**res, "channel_id": ch["id"], "channel_type": ch["channel_type"]}
    except Exception as exc:
        return {
            "ok": False,
            "status_code": 0,
            "channel_id": ch["id"],
            "channel_type": ch["channel_type"],
            "detail": str(exc),
        }
