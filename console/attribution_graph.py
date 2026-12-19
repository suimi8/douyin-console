# -*- coding: utf-8 -*-
"""5 表商业血缘与 ROI 归因图谱引擎（严格按 owner_id 与 platform 隔离）。

表结构（懒初始化于 console_db_path()）：
1. content_episodes
2. episode_publications
3. publication_metric_samples（事务内 active=0/1 原子替换，失败回滚不归零）
4. account_follower_daily
5. attribution_events（手机号强制 SHA-256 脱敏）
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from .db_paths import console_db_path

VALID_GRANULARITIES = ("6h", "daily")
VALID_STAGES = (
    "comment_lead",
    "dm_inbound",
    "driver_lead",
    "outbound_call",
    "order_paid",
    "order_refund",
)

_PLATFORM_ALIASES: Dict[str, str] = {
    "xhs": "xiaohongshu",
    "red": "xiaohongshu",
    "dy": "douyin",
    "bili": "bilibili",
    "ks": "kuaishou",
    "wx": "wechat_channels",
    "wechat": "wechat_channels",
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PHONE_META_KEYS = frozenset({"phone", "mobile", "tel", "phone_number", "contact_phone"})


def normalize_platform(platform: Optional[str], *, allow_all: bool = False) -> str:
    """规范化平台标识；allow_all=False 时禁止空值或 all。"""
    raw = str(platform or "").strip().lower()
    if not raw or raw == "all":
        if allow_all:
            return "all"
        raise ValueError("platform 不能为空且不能为 all")
    return _PLATFORM_ALIASES.get(raw, raw)


def _require_owner_id(owner_id: str) -> str:
    oid = str(owner_id or "").strip()
    if not oid:
        raise ValueError("owner_id 不能为空")
    return oid


def hash_phone(phone: Optional[str]) -> str:
    """将手机号规范化后做 SHA-256 哈希；空值返回空串，严禁存储明文。"""
    raw = str(phone or "").strip()
    if not raw:
        return ""
    if _SHA256_RE.match(raw):
        return raw
    digits = re.sub(r"\D+", "", raw)
    normalized = digits or raw
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _connect(db_path: Optional[str] = None, *, manual_tx: bool = False) -> sqlite3.Connection:
    path = console_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0)
    if manual_tx:
        conn.isolation_level = None
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS content_episodes (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    series TEXT DEFAULT '',
    episode_no TEXT DEFAULT '',
    title TEXT NOT NULL,
    brief_snapshot_json TEXT DEFAULT '{}',
    asset_ids_json TEXT DEFAULT '[]',
    utm_campaign TEXT DEFAULT '',
    scheduled_at TEXT DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_ce_owner_created
    ON content_episodes(owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_ce_owner_series
    ON content_episodes(owner_id, series, episode_no);

CREATE TABLE IF NOT EXISTS episode_publications (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    account_id TEXT NOT NULL,
    publish_type TEXT DEFAULT '',
    state TEXT DEFAULT 'published',
    external_id TEXT DEFAULT '',
    share_link TEXT DEFAULT '',
    published_at REAL,
    legacy_ref TEXT DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    UNIQUE(owner_id, episode_id, platform, account_id)
);
CREATE INDEX IF NOT EXISTS ix_ep_owner_plat_pub
    ON episode_publications(owner_id, platform, published_at DESC);
CREATE INDEX IF NOT EXISTS ix_ep_owner_ext
    ON episode_publications(owner_id, platform, external_id);
CREATE INDEX IF NOT EXISTS ix_ep_owner_legacy
    ON episode_publications(owner_id, legacy_ref);

CREATE TABLE IF NOT EXISTS publication_metric_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id TEXT NOT NULL,
    publication_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    granularity TEXT NOT NULL,
    bucket_ts REAL NOT NULL,
    views INTEGER DEFAULT 0,
    likes INTEGER DEFAULT 0,
    comments INTEGER DEFAULT 0,
    collects INTEGER DEFAULT 0,
    shares INTEGER DEFAULT 0,
    active INTEGER DEFAULT 1,
    extra_json TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_pms_owner_pub_act
    ON publication_metric_samples(owner_id, publication_id, granularity, active, bucket_ts DESC);
CREATE INDEX IF NOT EXISTS ix_pms_owner_plat_act
    ON publication_metric_samples(owner_id, platform, active, bucket_ts DESC);

CREATE TABLE IF NOT EXISTS account_follower_daily (
    owner_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    account_id TEXT NOT NULL,
    day TEXT NOT NULL,
    total INTEGER DEFAULT 0,
    gain INTEGER DEFAULT 0,
    loss INTEGER DEFAULT 0,
    source TEXT DEFAULT 'live',
    updated_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY(owner_id, platform, account_id, day)
);
CREATE INDEX IF NOT EXISTS ix_afd_owner_plat_day
    ON account_follower_daily(owner_id, platform, day DESC);

CREATE TABLE IF NOT EXISTS attribution_events (
    id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    episode_id TEXT DEFAULT '',
    publication_id TEXT DEFAULT '',
    platform TEXT NOT NULL,
    stage TEXT NOT NULL,
    source_table TEXT DEFAULT '',
    source_id TEXT DEFAULT '',
    peer_uid TEXT DEFAULT '',
    phone_hash TEXT DEFAULT '',
    amount_cents INTEGER DEFAULT 0,
    occurred_at REAL NOT NULL,
    meta_json TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_ae_owner_plat_stage
    ON attribution_events(owner_id, platform, stage, occurred_at DESC);
CREATE INDEX IF NOT EXISTS ix_ae_owner_ep
    ON attribution_events(owner_id, episode_id, stage);
CREATE INDEX IF NOT EXISTS ix_ae_owner_pub
    ON attribution_events(owner_id, publication_id, stage);
CREATE INDEX IF NOT EXISTS ix_ae_owner_src
    ON attribution_events(owner_id, source_table, source_id);
"""


def ensure_attribution_schema(conn: sqlite3.Connection) -> None:
    """懒初始化 5 张归因核心表及索引。"""
    conn.executescript(_SCHEMA_DDL)


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _loads_json(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _episode_row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": str(row["id"]),
        "owner_id": str(row["owner_id"]),
        "series": str(row["series"] or ""),
        "episode_no": str(row["episode_no"] or ""),
        "title": str(row["title"] or ""),
        "brief_snapshot": _loads_json(row["brief_snapshot_json"], {}),
        "asset_ids": _loads_json(row["asset_ids_json"], []),
        "utm_campaign": str(row["utm_campaign"] or ""),
        "scheduled_at": str(row["scheduled_at"] or ""),
        "created_at": float(row["created_at"] or 0),
        "updated_at": float(row["updated_at"] or 0),
    }


def create_episode(
    owner_id: str,
    title: str,
    *,
    series: str = "",
    episode_no: str = "",
    brief_snapshot: Optional[Dict[str, Any]] = None,
    asset_ids: Optional[List[str]] = None,
    utm_campaign: str = "",
    scheduled_at: str = "",
    episode_id: Optional[str] = None,
    created_at: Optional[float] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """创建一条内容期数主记录（content_episodes）。"""
    oid = _require_owner_id(owner_id)
    clean_title = str(title or "").strip()
    if not clean_title:
        raise ValueError("title 不能为空")
    eid = str(episode_id or f"ep_{uuid.uuid4().hex[:16]}").strip()
    now = float(created_at) if created_at is not None else time.time()
    brief_json = json.dumps(brief_snapshot or {}, ensure_ascii=False)
    assets_json = json.dumps(list(asset_ids or []), ensure_ascii=False)
    with _connect(db_path) as conn:
        ensure_attribution_schema(conn)
        conn.execute(
            "INSERT INTO content_episodes "
            "(id, owner_id, series, episode_no, title, brief_snapshot_json, "
            "asset_ids_json, utm_campaign, scheduled_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                eid, oid, str(series or "").strip(), str(episode_no or "").strip(),
                clean_title, brief_json, assets_json,
                str(utm_campaign or "").strip(), str(scheduled_at or "").strip(),
                now, now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM content_episodes WHERE id=? AND owner_id=?",
            (eid, oid),
        ).fetchone()
    return _episode_row_to_dict(row)


def _pub_row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": str(row["id"]),
        "owner_id": str(row["owner_id"]),
        "episode_id": str(row["episode_id"]),
        "platform": str(row["platform"]),
        "account_id": str(row["account_id"]),
        "publish_type": str(row["publish_type"] or ""),
        "state": str(row["state"] or ""),
        "external_id": str(row["external_id"] or ""),
        "share_link": str(row["share_link"] or ""),
        "published_at": float(row["published_at"]) if row["published_at"] is not None else None,
        "legacy_ref": str(row["legacy_ref"] or ""),
        "created_at": float(row["created_at"] or 0),
    }


def list_episodes(
    owner_id: str,
    is_admin: bool = False,
    platform: str = "all",
    limit: int = 30,
    *,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """按租户与平台列出内容期数；单平台模式下绝不返回其他平台记录。"""
    _ = is_admin
    oid = _require_owner_id(owner_id)
    plat = normalize_platform(platform, allow_all=True)
    cap = max(1, min(int(limit), 200))
    with _connect(db_path) as conn:
        ensure_attribution_schema(conn)
        if plat == "all":
            ep_rows = conn.execute(
                "SELECT * FROM content_episodes WHERE owner_id=? "
                "ORDER BY created_at DESC LIMIT ?",
                (oid, cap),
            ).fetchall()
        else:
            ep_rows = conn.execute(
                "SELECT e.* FROM content_episodes e "
                "WHERE e.owner_id=? AND EXISTS ("
                "  SELECT 1 FROM episode_publications p "
                "  WHERE p.owner_id=e.owner_id AND p.episode_id=e.id AND p.platform=?"
                ") ORDER BY e.created_at DESC LIMIT ?",
                (oid, plat, cap),
            ).fetchall()
        if not ep_rows:
            return []
        ep_ids = [str(r["id"]) for r in ep_rows]
        placeholders = ",".join("?" for _ in ep_ids)
        pub_sql = (
            f"SELECT * FROM episode_publications WHERE owner_id=? "
            f"AND episode_id IN ({placeholders})"
        )
        params: List[Any] = [oid, *ep_ids]
        if plat != "all":
            pub_sql += " AND platform=?"
            params.append(plat)
        pub_sql += " ORDER BY COALESCE(published_at, created_at) DESC"
        pub_rows = conn.execute(pub_sql, params).fetchall()
        pubs_by_ep: Dict[str, List[Dict[str, Any]]] = {}
        for pr in pub_rows:
            pubs_by_ep.setdefault(str(pr["episode_id"]), []).append(_pub_row_to_dict(pr))
    result: List[Dict[str, Any]] = []
    for er in ep_rows:
        item = _episode_row_to_dict(er)
        item["publications"] = pubs_by_ep.get(item["id"], [])
        result.append(item)
    return result


def upsert_publication(
    owner_id: str,
    episode_id: str,
    platform: str,
    account_id: str,
    *,
    publish_type: str = "",
    state: str = "published",
    external_id: str = "",
    share_link: str = "",
    published_at: Optional[float] = None,
    legacy_ref: str = "",
    publication_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """幂等写入或更新单平台发布记录（UNIQUE(owner_id, episode_id, platform, account_id)）。"""
    oid = _require_owner_id(owner_id)
    eid = str(episode_id or "").strip()
    if not eid:
        raise ValueError("episode_id 不能为空")
    plat = normalize_platform(platform, allow_all=False)
    acc = str(account_id or "").strip()
    if not acc:
        raise ValueError("account_id 不能为空")
    pid = str(publication_id or f"pub_{uuid.uuid4().hex[:16]}").strip()
    now = time.time()
    pub_ts = float(published_at) if published_at is not None else now
    with _connect(db_path) as conn:
        ensure_attribution_schema(conn)
        ep = conn.execute(
            "SELECT 1 FROM content_episodes WHERE id=? AND owner_id=?",
            (eid, oid),
        ).fetchone()
        if ep is None:
            raise LookupError("episode_id 不存在或无权限")
        conn.execute(
            "INSERT INTO episode_publications "
            "(id, owner_id, episode_id, platform, account_id, publish_type, state, "
            "external_id, share_link, published_at, legacy_ref, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(owner_id, episode_id, platform, account_id) DO UPDATE SET "
            "publish_type=CASE WHEN excluded.publish_type<>'' THEN excluded.publish_type ELSE episode_publications.publish_type END, "
            "state=CASE WHEN excluded.state<>'' THEN excluded.state ELSE episode_publications.state END, "
            "external_id=CASE WHEN excluded.external_id<>'' THEN excluded.external_id ELSE episode_publications.external_id END, "
            "share_link=CASE WHEN excluded.share_link<>'' THEN excluded.share_link ELSE episode_publications.share_link END, "
            "published_at=COALESCE(excluded.published_at, episode_publications.published_at), "
            "legacy_ref=CASE WHEN excluded.legacy_ref<>'' THEN excluded.legacy_ref ELSE episode_publications.legacy_ref END",
            (
                pid, oid, eid, plat, acc, str(publish_type or "").strip(),
                str(state or "published").strip(), str(external_id or "").strip(),
                str(share_link or "").strip(), pub_ts, str(legacy_ref or "").strip(), now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM episode_publications WHERE owner_id=? AND episode_id=? AND platform=? AND account_id=?",
            (oid, eid, plat, acc),
        ).fetchone()
    return _pub_row_to_dict(row)


def upsert_account_follower_daily(
    owner_id: str,
    platform: str,
    account_id: str,
    day: str,
    *,
    total: int = 0,
    gain: int = 0,
    loss: int = 0,
    source: str = "live",
    updated_at: Optional[float] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """写入或更新账号日维度粉丝快照（account_follower_daily）。"""
    oid = _require_owner_id(owner_id)
    plat = normalize_platform(platform, allow_all=False)
    acc = str(account_id or "").strip()
    day_s = str(day or "").strip()
    if not acc or not day_s:
        raise ValueError("account_id 与 day 不能为空")
    now = float(updated_at) if updated_at is not None else time.time()
    with _connect(db_path) as conn:
        ensure_attribution_schema(conn)
        conn.execute(
            "INSERT INTO account_follower_daily "
            "(owner_id, platform, account_id, day, total, gain, loss, source, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(owner_id, platform, account_id, day) DO UPDATE SET "
            "total=excluded.total, gain=excluded.gain, loss=excluded.loss, "
            "source=excluded.source, updated_at=excluded.updated_at",
            (oid, plat, acc, day_s, int(total), int(gain), int(loss), str(source or "live"), now),
        )
    return {
        "owner_id": oid, "platform": plat, "account_id": acc, "day": day_s,
        "total": int(total), "gain": int(gain), "loss": int(loss),
        "source": str(source or "live"), "updated_at": now,
    }


def _sample_row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": int(row["id"]),
        "owner_id": str(row["owner_id"]),
        "publication_id": str(row["publication_id"]),
        "platform": str(row["platform"]),
        "granularity": str(row["granularity"]),
        "bucket_ts": float(row["bucket_ts"]),
        "views": int(row["views"] or 0),
        "likes": int(row["likes"] or 0),
        "comments": int(row["comments"] or 0),
        "collects": int(row["collects"] or 0),
        "shares": int(row["shares"] or 0),
        "active": int(row["active"] or 0),
        "extra": _loads_json(row["extra_json"], {}),
    }


def record_metric_sample_atomic(
    owner_id: str,
    publication_id: str,
    granularity: str,
    bucket_ts: float,
    *,
    platform: Optional[str] = None,
    views: int = 0,
    likes: int = 0,
    comments: int = 0,
    collects: int = 0,
    shares: int = 0,
    extra: Optional[Dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """在事务内执行 active=0 -> 插入 active=1 原子替换；失败自动回滚不归零历史数据。"""
    oid = _require_owner_id(owner_id)
    pid = str(publication_id or "").strip()
    if not pid:
        raise ValueError("publication_id 不能为空")
    gran = str(granularity or "").strip().lower()
    if gran not in VALID_GRANULARITIES:
        raise ValueError(f"granularity 必须是 {VALID_GRANULARITIES} 之一")
    bts = float(bucket_ts)
    if bts <= 0:
        raise ValueError("bucket_ts 必须大于 0")
    vals = (int(views), int(likes), int(comments), int(collects), int(shares))
    if any(v < 0 for v in vals):
        raise ValueError("指标数值不能为负数")
    extra_json = json.dumps(extra or {}, ensure_ascii=False)
    conn = _connect(db_path, manual_tx=True)
    try:
        ensure_attribution_schema(conn)
        pub = conn.execute(
            "SELECT platform FROM episode_publications WHERE id=? AND owner_id=?",
            (pid, oid),
        ).fetchone()
        if pub is None:
            raise LookupError("publication_id 不存在或无权限")
        plat = str(pub["platform"])
        if platform is not None and str(platform).strip():
            req_plat = normalize_platform(platform, allow_all=False)
            if req_plat != plat:
                raise ValueError(f"platform({req_plat}) 与发布记录平台({plat})不一致")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "UPDATE publication_metric_samples SET active=0 "
                "WHERE owner_id=? AND publication_id=? AND granularity=? AND bucket_ts=? AND active=1",
                (oid, pid, gran, bts),
            )
            cur = conn.execute(
                "INSERT INTO publication_metric_samples "
                "(owner_id, publication_id, platform, granularity, bucket_ts, "
                "views, likes, comments, collects, shares, active, extra_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                (oid, pid, plat, gran, bts, *vals, extra_json),
            )
            new_id = int(cur.lastrowid)
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        row = conn.execute("SELECT * FROM publication_metric_samples WHERE id=?", (new_id,)).fetchone()
        return _sample_row_to_dict(row)
    finally:
        conn.close()


def _sanitize_event_meta(
    meta: Optional[Dict[str, Any]],
    phone: Optional[str],
    phone_hash: Optional[str],
) -> Tuple[str, Dict[str, Any]]:
    """剥离 meta 中的明文手机号字段，返回 (sha256_phone_hash, clean_meta)。"""
    clean_meta: Dict[str, Any] = {}
    extracted_phone = str(phone or "").strip()
    for k, v in (meta or {}).items():
        if str(k).strip().lower() in _PHONE_META_KEYS:
            if not extracted_phone and v:
                extracted_phone = str(v).strip()
            continue
        clean_meta[k] = v
    raw_phone = extracted_phone or str(phone_hash or "").strip()
    return hash_phone(raw_phone), clean_meta


def _event_row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": str(row["id"]),
        "owner_id": str(row["owner_id"]),
        "episode_id": str(row["episode_id"] or ""),
        "publication_id": str(row["publication_id"] or ""),
        "platform": str(row["platform"]),
        "stage": str(row["stage"]),
        "source_table": str(row["source_table"] or ""),
        "source_id": str(row["source_id"] or ""),
        "peer_uid": str(row["peer_uid"] or ""),
        "phone_hash": str(row["phone_hash"] or ""),
        "amount_cents": int(row["amount_cents"] or 0),
        "occurred_at": float(row["occurred_at"]),
        "meta": _loads_json(row["meta_json"], {}),
    }


def record_attribution_event(
    owner_id: str,
    platform: str,
    stage: str,
    *,
    episode_id: str = "",
    publication_id: str = "",
    source_table: str = "",
    source_id: str = "",
    peer_uid: str = "",
    phone: Optional[str] = None,
    phone_hash: Optional[str] = None,
    amount_cents: int = 0,
    occurred_at: Optional[float] = None,
    meta: Optional[Dict[str, Any]] = None,
    event_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """写入归因漏斗事件（自动 SHA-256 脱敏手机号，严禁保存明文手机号）。"""
    oid = _require_owner_id(owner_id)
    plat = normalize_platform(platform, allow_all=False)
    stg = str(stage or "").strip().lower()
    if stg not in VALID_STAGES:
        raise ValueError(f"stage 必须是 {VALID_STAGES} 之一")
    amt = int(amount_cents or 0)
    if amt < 0:
        raise ValueError("amount_cents 不能为负数")
    ev_id = str(event_id or f"ev_{uuid.uuid4().hex[:16]}").strip()
    occ = float(occurred_at) if occurred_at is not None else time.time()
    eid = str(episode_id or "").strip()
    pid = str(publication_id or "").strip()
    p_hash, clean_meta = _sanitize_event_meta(meta, phone, phone_hash)
    with _connect(db_path) as conn:
        ensure_attribution_schema(conn)
        if pid:
            pub = conn.execute(
                "SELECT episode_id, platform FROM episode_publications WHERE id=? AND owner_id=?",
                (pid, oid),
            ).fetchone()
            if pub is None:
                raise LookupError("publication_id 不存在或无权限")
            if str(pub["platform"]) != plat:
                raise ValueError(f"platform({plat}) 与发布记录平台({pub['platform']})不一致")
            if not eid:
                eid = str(pub["episode_id"])
        elif eid:
            ep = conn.execute(
                "SELECT 1 FROM content_episodes WHERE id=? AND owner_id=?",
                (eid, oid),
            ).fetchone()
            if ep is None:
                raise LookupError("episode_id 不存在或无权限")
        conn.execute(
            "INSERT INTO attribution_events "
            "(id, owner_id, episode_id, publication_id, platform, stage, source_table, "
            "source_id, peer_uid, phone_hash, amount_cents, occurred_at, meta_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ev_id, oid, eid, pid, plat, stg, str(source_table or "").strip(),
                str(source_id or "").strip(), str(peer_uid or "").strip(),
                p_hash, amt, occ, json.dumps(clean_meta, ensure_ascii=False),
            ),
        )
        row = conn.execute("SELECT * FROM attribution_events WHERE id=?", (ev_id,)).fetchone()
    return _event_row_to_dict(row)


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(r["name"]) for r in rows}


def _legacy_id(prefix: str, owner_id: str, legacy_ref: str) -> str:
    digest = hashlib.sha256(f"{owner_id}:{legacy_ref}".encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def _sync_publish_table(
    conn: sqlite3.Connection,
    oid: str,
    table_name: str,
    platform: str,
) -> Tuple[int, int, int]:
    """桥接 douyin_publish_history / xhs_publish_history 到 episodes + publications。"""
    if not _table_exists(conn, table_name):
        return 0, 0, 0
    cols = _table_columns(conn, table_name)
    rows = conn.execute(f"SELECT * FROM {table_name} WHERE owner_id=?", (oid,)).fetchall()
    ep_created = pub_created = skipped = 0
    ext_col = "aweme_id" if platform == "douyin" else "note_id"
    for r in rows:
        row_id = str(r["id"] or "").strip()
        if not row_id:
            continue
        legacy_ref = f"{table_name}:{row_id}"
        exists = conn.execute(
            "SELECT 1 FROM episode_publications WHERE owner_id=? AND legacy_ref=?",
            (oid, legacy_ref),
        ).fetchone()
        if exists is not None:
            skipped += 1
            continue
        title = str(r["title"] or "").strip() if "title" in cols else ""
        if not title and "content" in cols:
            title = str(r["content"] or "").strip()[:60]
        title = title or f"{platform}:{row_id}"
        created_ts = float(r["created_at"] or 0) if "created_at" in cols else time.time()
        sched = str(r["schedule_at"] or "").strip() if "schedule_at" in cols else ""
        acc = (str(r["account_id"] or "").strip() if "account_id" in cols else "") or "default"
        ok_flag = int(r["ok"] or 0) if "ok" in cols else 1
        ext_id = str(r[ext_col] or "").strip() if ext_col in cols else ""
        share = str(r["share_link"] or "").strip() if "share_link" in cols else ""
        if platform == "douyin":
            ptype = str(r["publish_type"] or "video") if "publish_type" in cols else "video"
        else:
            via = str(r["via"] or "").lower() if "via" in cols else ""
            ptype = "video" if "video" in via else "image_text"
        ep_id = _legacy_id("ep_leg", oid, legacy_ref)
        pub_id = _legacy_id("pub_leg", oid, legacy_ref)
        cur_ep = conn.execute(
            "INSERT OR IGNORE INTO content_episodes "
            "(id, owner_id, series, episode_no, title, brief_snapshot_json, "
            "asset_ids_json, utm_campaign, scheduled_at, created_at, updated_at) "
            "VALUES (?, ?, '', '', ?, '{}', '[]', '', ?, ?, ?)",
            (ep_id, oid, title, sched, created_ts, created_ts),
        )
        cur_pub = conn.execute(
            "INSERT OR IGNORE INTO episode_publications "
            "(id, owner_id, episode_id, platform, account_id, publish_type, state, "
            "external_id, share_link, published_at, legacy_ref, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                pub_id, oid, ep_id, platform, acc, ptype,
                "published" if ok_flag else "failed",
                ext_id, share, created_ts, legacy_ref, created_ts,
            ),
        )
        ep_created += max(0, cur_ep.rowcount)
        pub_created += max(0, cur_pub.rowcount)
    return ep_created, pub_created, skipped


def _sync_lead_captures(conn: sqlite3.Connection, oid: str) -> Tuple[int, int]:
    """桥接 lead_captures 到 attribution_events（comment_lead / dm_inbound），幂等去重。"""
    if not _table_exists(conn, "lead_captures"):
        return 0, 0
    cols = _table_columns(conn, "lead_captures")
    rows = conn.execute("SELECT * FROM lead_captures WHERE owner_id=?", (oid,)).fetchall()
    ev_created = skipped = 0
    for r in rows:
        row_id = str(r["id"] or "").strip()
        if not row_id:
            continue
        raw_plat = str(r["platform"] or "douyin") if "platform" in cols else "douyin"
        plat = normalize_platform(raw_plat, allow_all=False)
        aweme_id = str(r["aweme_id"] or "").strip() if "aweme_id" in cols else ""
        ep_id = pub_id = ""
        if aweme_id:
            matched = conn.execute(
                "SELECT id, episode_id FROM episode_publications "
                "WHERE owner_id=? AND platform=? AND external_id=? LIMIT 1",
                (oid, plat, aweme_id),
            ).fetchone()
            if matched is not None:
                pub_id = str(matched["id"])
                ep_id = str(matched["episode_id"])
        peer_uid = str(r["peer_uid"] or "").strip() if "peer_uid" in cols else ""
        occ = float(r["created_at"] or 0) if "created_at" in cols else time.time()
        stages = [("comment_lead", f"comment:{row_id}", occ)]
        if "dm_inbound" in cols and int(r["dm_inbound"] or 0) > 0:
            dm_ts = float(r["dm_inbound_at"] or 0) if "dm_inbound_at" in cols else 0.0
            stages.append(("dm_inbound", f"dm:{row_id}", dm_ts or occ))
        for stage, src_id, ts_val in stages:
            exists = conn.execute(
                "SELECT 1 FROM attribution_events "
                "WHERE owner_id=? AND source_table='lead_captures' AND source_id=?",
                (oid, src_id),
            ).fetchone()
            if exists is not None:
                skipped += 1
                continue
            ev_id = _legacy_id("ev_leg", oid, f"lead_captures:{src_id}")
            cur = conn.execute(
                "INSERT OR IGNORE INTO attribution_events "
                "(id, owner_id, episode_id, publication_id, platform, stage, "
                "source_table, source_id, peer_uid, phone_hash, amount_cents, occurred_at, meta_json) "
                "VALUES (?, ?, ?, ?, ?, ?, 'lead_captures', ?, ?, '', 0, ?, '{}')",
                (ev_id, oid, ep_id, pub_id, plat, stage, src_id, peer_uid, ts_val or time.time()),
            )
            ev_created += max(0, cur.rowcount)
    return ev_created, skipped


def sync_legacy_data(
    owner_id: str,
    is_admin: bool = False,
    *,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """非破坏性幂等扫描旧发布历史与线索表，桥接生成归因图谱主干数据。"""
    _ = is_admin
    oid = _require_owner_id(owner_id)
    scanned: List[str] = []
    ep_total = pub_total = ev_total = skip_total = 0
    with _connect(db_path) as conn:
        ensure_attribution_schema(conn)
        for tbl, plat in (
            ("douyin_publish_history", "douyin"),
            ("xhs_publish_history", "xiaohongshu"),
        ):
            if _table_exists(conn, tbl):
                scanned.append(tbl)
                e_c, p_c, sk = _sync_publish_table(conn, oid, tbl, plat)
                ep_total += e_c
                pub_total += p_c
                skip_total += sk
        if _table_exists(conn, "lead_captures"):
            scanned.append("lead_captures")
            ev_c, sk = _sync_lead_captures(conn, oid)
            ev_total += ev_c
            skip_total += sk
    return {
        "owner_id": oid,
        "scanned_tables": scanned,
        "episodes_created": ep_total,
        "publications_created": pub_total,
        "events_created": ev_total,
        "skipped": skip_total,
    }


def _safe_rate(num: int, den: int) -> Optional[float]:
    if den <= 0:
        return None
    return round(num / den, 4)


def _sample_engagements(sample: Dict[str, Any]) -> int:
    return (
        int(sample.get("likes", 0))
        + int(sample.get("comments", 0))
        + int(sample.get("collects", 0))
        + int(sample.get("shares", 0))
    )


def _evaluate_baseline(samples: List[Dict[str, Any]]) -> Dict[str, Any]:
    """麦田反幻觉口径：单快照标 first_snapshot_only 绝不虚构涨跌幅；<4 点标 curve_ready=False。"""
    buckets = sorted({float(s["bucket_ts"]): s for s in samples}.items(), key=lambda x: x[0])
    count = len(buckets)
    if count == 0:
        return {
            "sample_count": 0,
            "baseline_status": "no_samples",
            "curve_ready": False,
            "views_growth_delta": None,
            "views_growth_pct": None,
        }
    if count == 1:
        return {
            "sample_count": 1,
            "baseline_status": "first_snapshot_only",
            "curve_ready": False,
            "views_growth_delta": None,
            "views_growth_pct": None,
        }
    first_views = int(buckets[0][1]["views"])
    last_views = int(buckets[-1][1]["views"])
    delta = last_views - first_views
    return {
        "sample_count": count,
        "baseline_status": "ready" if count >= 4 else "insufficient_curve_points",
        "curve_ready": count >= 4,
        "views_growth_delta": delta,
        "views_growth_pct": round(delta / first_views, 4) if first_views > 0 else None,
    }


def _compute_cohort_comparison(
    conn: sqlite3.Connection,
    oid: str,
    target_pub: Dict[str, Any],
    target_samples: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """同平台上一期可比作品的同龄 T+N 小时累计对比（绝不跨平台）。"""
    plat = str(target_pub["platform"])
    pub_ts = float(target_pub.get("published_at") or target_pub.get("created_at") or 0)
    if not target_samples or pub_ts <= 0:
        return {"available": False, "platform": plat, "reason": "no_target_samples"}
    latest = max(target_samples, key=lambda s: (float(s["bucket_ts"]), int(s["id"])))
    age_h = max(0.0, (float(latest["bucket_ts"]) - pub_ts) / 3600.0)
    prev_rows = conn.execute(
        "SELECT * FROM episode_publications "
        "WHERE owner_id=? AND platform=? AND id<>? AND episode_id<>? "
        "AND COALESCE(published_at, created_at) < ? "
        "ORDER BY COALESCE(published_at, created_at) DESC LIMIT 20",
        (oid, plat, target_pub["id"], target_pub["episode_id"], pub_ts),
    ).fetchall()
    for pr in prev_rows:
        prev_ts = float(pr["published_at"] or pr["created_at"] or 0)
        if prev_ts <= 0:
            continue
        ps_rows = conn.execute(
            "SELECT * FROM publication_metric_samples "
            "WHERE owner_id=? AND publication_id=? AND platform=? AND active=1 "
            "ORDER BY bucket_ts ASC, id ASC",
            (oid, str(pr["id"]), plat),
        ).fetchall()
        candidates: List[Tuple[float, float, Dict[str, Any]]] = []
        for srow in ps_rows:
            sdict = _sample_row_to_dict(srow)
            s_age = (sdict["bucket_ts"] - prev_ts) / 3600.0
            if 0.0 <= s_age <= age_h + 3.0:
                candidates.append((abs(s_age - age_h), s_age, sdict))
        if not candidates:
            continue
        _, prev_age_h, prev_s = min(candidates, key=lambda x: x[0])
        curr_v, prev_v = int(latest["views"]), int(prev_s["views"])
        curr_e, prev_e = _sample_engagements(latest), _sample_engagements(prev_s)
        return {
            "available": True,
            "platform": plat,
            "age_hours": round(age_h, 2),
            "age_label": f"T+{round(age_h, 1):g}h",
            "current_publication_id": str(target_pub["id"]),
            "current_episode_id": str(target_pub["episode_id"]),
            "previous_publication_id": str(pr["id"]),
            "previous_episode_id": str(pr["episode_id"]),
            "previous_age_hours": round(prev_age_h, 2),
            "current_views": curr_v,
            "previous_views": prev_v,
            "views_delta": curr_v - prev_v,
            "views_delta_pct": round((curr_v - prev_v) / prev_v, 4) if prev_v > 0 else None,
            "current_engagements": curr_e,
            "previous_engagements": prev_e,
            "engagements_delta": curr_e - prev_e,
            "engagements_delta_pct": round((curr_e - prev_e) / prev_e, 4) if prev_e > 0 else None,
        }
    return {"available": False, "platform": plat, "reason": "no_comparable_previous_episode"}


def _load_funnel_events(
    conn: sqlite3.Connection,
    oid: str,
    plat: str,
    ep_id: str,
) -> Dict[str, int]:
    sql = (
        "SELECT stage, COUNT(*) AS cnt, COALESCE(SUM(amount_cents), 0) AS amt "
        "FROM attribution_events WHERE owner_id=?"
    )
    params: List[Any] = [oid]
    if plat != "all":
        sql += " AND platform=?"
        params.append(plat)
    if ep_id:
        sql += " AND episode_id=?"
        params.append(ep_id)
    sql += " GROUP BY stage"
    counts = {s: 0 for s in VALID_STAGES}
    amounts = {s: 0 for s in VALID_STAGES}
    for r in conn.execute(sql, params).fetchall():
        stg = str(r["stage"])
        if stg in counts:
            counts[stg] = int(r["cnt"] or 0)
            amounts[stg] = int(r["amt"] or 0)
    gross = amounts["order_paid"]
    refund = amounts["order_refund"]
    return {
        "comment_leads": counts["comment_lead"],
        "dm_inbound": counts["dm_inbound"],
        "driver_leads": counts["driver_lead"],
        "outbound_calls": counts["outbound_call"],
        "paid_orders": counts["order_paid"],
        "refund_orders": counts["order_refund"],
        "gross_revenue_cents": gross,
        "refund_amount_cents": refund,
        "net_revenue_cents": gross - refund,
    }


def _load_scoped_publications(
    conn: sqlite3.Connection,
    oid: str,
    plat: str,
    ep_id: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    pub_sql = "SELECT * FROM episode_publications WHERE owner_id=?"
    params: List[Any] = [oid]
    if plat != "all":
        pub_sql += " AND platform=?"
        params.append(plat)
    if ep_id:
        pub_sql += " AND episode_id=?"
        params.append(ep_id)
    pub_sql += " ORDER BY COALESCE(published_at, created_at) DESC"
    pubs = [_pub_row_to_dict(r) for r in conn.execute(pub_sql, params).fetchall()]
    samples_by_pub: Dict[str, List[Dict[str, Any]]] = {p["id"]: [] for p in pubs}
    if not pubs:
        return pubs, samples_by_pub
    p_ids = [p["id"] for p in pubs]
    ph = ",".join("?" for _ in p_ids)
    s_sql = (
        f"SELECT * FROM publication_metric_samples "
        f"WHERE owner_id=? AND active=1 AND publication_id IN ({ph})"
    )
    s_params: List[Any] = [oid, *p_ids]
    if plat != "all":
        s_sql += " AND platform=?"
        s_params.append(plat)
    s_sql += " ORDER BY bucket_ts ASC, id ASC"
    for sr in conn.execute(s_sql, s_params).fetchall():
        sd = _sample_row_to_dict(sr)
        samples_by_pub.setdefault(sd["publication_id"], []).append(sd)
    return pubs, samples_by_pub


def build_attribution_funnel(
    owner_id: str,
    is_admin: bool = False,
    *,
    platform: str = "all",
    episode_id: str = "",
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """计算全链路商业漏斗、净营收、反幻觉基线状态与同平台同龄 T+N 对比。"""
    _ = is_admin
    oid = _require_owner_id(owner_id)
    plat = normalize_platform(platform, allow_all=True)
    ep_id = str(episode_id or "").strip()
    with _connect(db_path) as conn:
        ensure_attribution_schema(conn)
        pubs, samples_by_pub = _load_scoped_publications(conn, oid, plat, ep_id)
        ev = _load_funnel_events(conn, oid, plat, ep_id)
        views = likes = comments = collects = shares = 0
        pub_items: List[Dict[str, Any]] = []
        best_base: Dict[str, Any] = _evaluate_baseline([])
        cohort_target: Optional[Dict[str, Any]] = None
        for pub in pubs:
            p_samples = samples_by_pub.get(pub["id"], [])
            base = _evaluate_baseline(p_samples)
            if base["sample_count"] > best_base["sample_count"]:
                best_base = base
            latest = max(p_samples, key=lambda s: (s["bucket_ts"], s["id"])) if p_samples else None
            if latest is not None:
                views += int(latest["views"])
                likes += int(latest["likes"])
                comments += int(latest["comments"])
                collects += int(latest["collects"])
                shares += int(latest["shares"])
                if cohort_target is None:
                    cohort_target = pub
            pub_items.append({
                "publication_id": pub["id"],
                "episode_id": pub["episode_id"],
                "platform": pub["platform"],
                "account_id": pub["account_id"],
                "published_at": pub["published_at"],
                "latest_views": int(latest["views"]) if latest else 0,
                "latest_engagements": _sample_engagements(latest) if latest else 0,
                **base,
            })
        if cohort_target is not None:
            cohort = _compute_cohort_comparison(
                conn, oid, cohort_target, samples_by_pub.get(cohort_target["id"], [])
            )
        else:
            cohort = {"available": False, "platform": plat, "reason": "no_publications_with_samples"}
    engagements = likes + comments + collects + shares
    total_leads = ev["comment_leads"] + ev["dm_inbound"] + ev["driver_leads"]
    funnel = {
        "views": views,
        "likes": likes,
        "comments": comments,
        "collects": collects,
        "shares": shares,
        "engagements": engagements,
        **ev,
    }
    rates = {
        "engagement_rate": _safe_rate(engagements, views),
        "comment_lead_rate": _safe_rate(ev["comment_leads"], views),
        "dm_rate": _safe_rate(ev["dm_inbound"], ev["comment_leads"]),
        "outbound_rate": _safe_rate(ev["outbound_calls"], ev["driver_leads"]),
        "paid_order_rate": _safe_rate(ev["paid_orders"], total_leads),
        "refund_rate": _safe_rate(ev["refund_orders"], ev["paid_orders"]),
    }
    return {
        "platform": plat,
        "episode_id": ep_id,
        "publication_count": len(pubs),
        "funnel": funnel,
        "conversion_rates": rates,
        "sample_count": best_base["sample_count"],
        "baseline_status": best_base["baseline_status"],
        "curve_ready": best_base["curve_ready"],
        "views_growth_delta": best_base["views_growth_delta"],
        "views_growth_pct": best_base["views_growth_pct"],
        "cohort_comparison": cohort,
        "publications": pub_items,
    }
