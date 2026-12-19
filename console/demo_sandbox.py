# -*- coding: utf-8 -*-
"""零账号隔离演示沙箱播种引擎（借鉴麦田 demo.mjs 隔离库体验）。

严格隔离边界：
- 默认写入独立 SQLite ``data/demo_sandbox.db``；
- 显式禁止写入当前生产 ``console.db``（若目标路径与 ``console_db_path()`` 相同直接报错拒绝）；
- 播种 5 平台演示账号、6 期 ``content_episodes``、多平台发布记录、30 天粉丝/互动曲线与完整转化漏斗。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .db_paths import console_db_path

TZ_CN = timezone(timedelta(hours=8))
DEMO_OWNER_ID = "demo_creator"
DEFAULT_DEMO_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "demo_sandbox.db"

DEMO_PLATFORMS: Tuple[Dict[str, Any], ...] = (
    {"platform": "douyin", "account_id": "demo_acc_dy", "nickname": "极客麦田·抖音Lab", "handle": "@maitian_dy", "base_fans": 128400},
    {"platform": "xiaohongshu", "account_id": "demo_acc_xhs", "nickname": "麦田AI效率手账", "handle": "xhs_952710", "base_fans": 64200},
    {"platform": "bilibili", "account_id": "demo_acc_bili", "nickname": "麦田硬核工作流UP", "handle": "UID_402918", "base_fans": 89500},
    {"platform": "kuaishou", "account_id": "demo_acc_ks", "nickname": "麦田实测严选", "handle": "ks_882019", "base_fans": 43600},
    {"platform": "channels", "account_id": "demo_acc_wx", "nickname": "麦田数字工作室", "handle": "wx_studio_01", "base_fans": 51800},
)

DEMO_EPISODES: Tuple[Dict[str, Any], ...] = (
    {"episode_no": "EP01", "series": "AI生产力矩阵", "title": "10分钟搭建本地多平台发布流水线", "status": "published", "days_ago": 26},
    {"episode_no": "EP02", "series": "AI生产力矩阵", "title": "单一母稿裂变五平台文案的合规门禁", "status": "published", "days_ago": 21},
    {"episode_no": "EP03", "series": "AI生产力矩阵", "title": "MP4 Faststart 与封面比例避坑实测", "status": "published", "days_ago": 15},
    {"episode_no": "EP04", "series": "AI生产力矩阵", "title": "同龄复盘模型：用30天数据找爆款结构", "status": "published", "days_ago": 9},
    {"episode_no": "EP05", "series": "AI生产力矩阵", "title": "Scoped PAT + MCP 让 AI Agent 安全代运营", "status": "published", "days_ago": 4},
    {"episode_no": "EP06", "series": "AI生产力矩阵", "title": "下周预告：私域转化漏斗与跨平台归因实战", "status": "scheduled", "days_ago": -2},
)

_DEMO_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS demo_accounts (
    account_id   TEXT PRIMARY KEY,
    owner_id     TEXT NOT NULL,
    platform     TEXT NOT NULL,
    nickname     TEXT NOT NULL,
    handle       TEXT NOT NULL,
    followers    INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'active',
    is_demo      INTEGER NOT NULL DEFAULT 1,
    created_at   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS content_episodes (
    episode_id     TEXT PRIMARY KEY,
    owner_id       TEXT NOT NULL,
    series         TEXT NOT NULL,
    episode_no     TEXT NOT NULL,
    title          TEXT NOT NULL,
    brief_md       TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'published',
    platforms_json TEXT NOT NULL DEFAULT '[]',
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS publish_jobs (
    job_id       TEXT PRIMARY KEY,
    owner_id     TEXT NOT NULL,
    episode_id   TEXT NOT NULL,
    platform     TEXT NOT NULL,
    account_id   TEXT NOT NULL,
    publish_type TEXT NOT NULL DEFAULT 'video',
    title        TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'published',
    schedule_at  TEXT NOT NULL DEFAULT '',
    external_id  TEXT NOT NULL DEFAULT '',
    views        INTEGER NOT NULL DEFAULT 0,
    likes        INTEGER NOT NULL DEFAULT 0,
    comments     INTEGER NOT NULL DEFAULT 0,
    shares       INTEGER NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL
);
"""

_DEMO_METRICS_DDL = """
CREATE TABLE IF NOT EXISTS demo_daily_metrics (
    metric_date TEXT NOT NULL,
    owner_id    TEXT NOT NULL,
    platform    TEXT NOT NULL,
    followers   INTEGER NOT NULL DEFAULT 0,
    delta_fans  INTEGER NOT NULL DEFAULT 0,
    views       INTEGER NOT NULL DEFAULT 0,
    likes       INTEGER NOT NULL DEFAULT 0,
    comments    INTEGER NOT NULL DEFAULT 0,
    shares      INTEGER NOT NULL DEFAULT 0,
    collects    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (metric_date, owner_id, platform)
);
CREATE TABLE IF NOT EXISTS attribution_funnel (
    funnel_id      TEXT PRIMARY KEY,
    owner_id       TEXT NOT NULL,
    episode_id     TEXT NOT NULL,
    platform       TEXT NOT NULL,
    impressions    INTEGER NOT NULL DEFAULT 0,
    clicks         INTEGER NOT NULL DEFAULT 0,
    profile_visits INTEGER NOT NULL DEFAULT 0,
    lead_dms       INTEGER NOT NULL DEFAULT 0,
    conversions    INTEGER NOT NULL DEFAULT 0,
    gmv_cents      INTEGER NOT NULL DEFAULT 0,
    recorded_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS douyin_publish_history (
    id             TEXT PRIMARY KEY,
    owner_id       TEXT NOT NULL,
    account_id     TEXT NOT NULL DEFAULT '',
    publish_type   TEXT NOT NULL DEFAULT 'video',
    title          TEXT DEFAULT '',
    content        TEXT DEFAULT '',
    tags_json      TEXT DEFAULT '[]',
    media_ids_json TEXT DEFAULT '[]',
    visibility     TEXT DEFAULT '公开可见',
    is_daily       INTEGER NOT NULL DEFAULT 0,
    schedule_at    TEXT DEFAULT '',
    via            TEXT DEFAULT 'demo_sandbox',
    ok             INTEGER NOT NULL DEFAULT 1,
    aweme_id       TEXT DEFAULT '',
    share_link     TEXT DEFAULT '',
    detail         TEXT DEFAULT '',
    created_at     REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS xhs_publish_history (
    id          TEXT PRIMARY KEY,
    owner_id    TEXT NOT NULL,
    account_id  TEXT DEFAULT '',
    title       TEXT DEFAULT '',
    content     TEXT DEFAULT '',
    tags_json   TEXT DEFAULT '[]',
    images_json TEXT DEFAULT '[]',
    visibility  TEXT DEFAULT '公开可见',
    is_original INTEGER NOT NULL DEFAULT 1,
    schedule_at TEXT DEFAULT '',
    via         TEXT DEFAULT 'demo_sandbox',
    ok          INTEGER NOT NULL DEFAULT 1,
    note_id     TEXT DEFAULT '',
    share_link  TEXT DEFAULT '',
    detail      TEXT DEFAULT '',
    created_at  REAL NOT NULL DEFAULT 0
);
"""


def _resolve_demo_path(db_path: Optional[str] = None) -> Path:
    prod = console_db_path().resolve()
    target = Path(db_path).resolve() if db_path else DEFAULT_DEMO_DB_PATH.resolve()
    if target == prod:
        raise ValueError("禁止向生产 console.db 写入演示沙箱数据，请使用隔离的 demo_sandbox.db 路径")
    return target


def _seed_accounts_and_episodes(conn: sqlite3.Connection, now_dt: datetime) -> Dict[str, int]:
    now_ts = now_dt.timestamp()
    all_plats = [p["platform"] for p in DEMO_PLATFORMS]
    for idx, acc in enumerate(DEMO_PLATFORMS):
        conn.execute(
            """
            INSERT OR REPLACE INTO demo_accounts (
                account_id, owner_id, platform, nickname, handle, followers, status, is_demo, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'active', 1, ?)
            """,
            (acc["account_id"], DEMO_OWNER_ID, acc["platform"], acc["nickname"], acc["handle"], acc["base_fans"] + 30 * (120 + idx * 35), now_ts - 40 * 86400),
        )

    jobs_count = 0
    funnel_count = 0
    for ep_idx, ep in enumerate(DEMO_EPISODES, start=1):
        ep_id = f"ep_demo_{ep_idx:02d}"
        ep_dt = now_dt - timedelta(days=int(ep["days_ago"]))
        ep_ts = ep_dt.timestamp()
        brief = f"# {ep['title']}\n\n演示母稿内容：覆盖多平台内容创作与复盘实践。\n#AI效率 #内容矩阵 #多平台运营"
        conn.execute(
            """
            INSERT OR REPLACE INTO content_episodes (
                episode_id, owner_id, series, episode_no, title, brief_md,
                status, platforms_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ep_id, DEMO_OWNER_ID, ep["series"], ep["episode_no"], ep["title"], brief, ep["status"], json.dumps(all_plats), ep_ts, now_ts),
        )
        for p_idx, acc in enumerate(DEMO_PLATFORMS):
            plat = acc["platform"]
            job_id = f"job_{ep_id}_{plat}"
            sched_str = ep_dt.strftime("%Y-%m-%d %H:%M") if ep["status"] == "scheduled" else ""
            is_pub = ep["status"] == "published"
            views = (18000 + ep_idx * 4200 + p_idx * 3100) if is_pub else 0
            likes = int(views * (0.048 + p_idx * 0.004))
            comments = int(views * 0.009)
            shares = int(views * 0.012)
            ext_id = f"{plat[:2]}_{ep_idx:02d}{p_idx:02d}8899" if is_pub else ""
            conn.execute(
                """
                INSERT OR REPLACE INTO publish_jobs (
                    job_id, owner_id, episode_id, platform, account_id, publish_type,
                    title, status, schedule_at, external_id, views, likes, comments, shares, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (job_id, DEMO_OWNER_ID, ep_id, plat, acc["account_id"], "image" if plat == "xiaohongshu" else "video", ep["title"], ep["status"], sched_str, ext_id, views, likes, comments, shares, ep_ts),
            )
            jobs_count += 1
            if plat == "douyin":
                conn.execute(
                    """
                    INSERT OR REPLACE INTO douyin_publish_history (
                        id, owner_id, account_id, publish_type, title, content,
                        tags_json, schedule_at, via, ok, aweme_id, detail, created_at
                    ) VALUES (?, ?, ?, 'video', ?, ?, '["AI效率","多平台运营"]', ?, 'demo_sandbox', 1, ?, '', ?)
                    """,
                    (f"dy_{ep_id}", DEMO_OWNER_ID, acc["account_id"], ep["title"], brief, sched_str, ext_id, ep_ts),
                )
            elif plat == "xiaohongshu":
                conn.execute(
                    """
                    INSERT OR REPLACE INTO xhs_publish_history (
                        id, owner_id, account_id, title, content, tags_json,
                        schedule_at, via, ok, note_id, detail, created_at
                    ) VALUES (?, ?, ?, ?, ?, '["AI效率","效率工具"]', ?, 'demo_sandbox', 1, ?, '', ?)
                    """,
                    (f"xhs_{ep_id}", DEMO_OWNER_ID, acc["account_id"], ep["title"][:20], brief, sched_str, ext_id, ep_ts),
                )
            if is_pub:
                impr = views * 3
                clicks = views
                visits = int(clicks * 0.14)
                dms = int(visits * 0.18)
                convs = max(1, int(dms * 0.22))
                gmv = convs * (19900 + p_idx * 4000)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO attribution_funnel (
                        funnel_id, owner_id, episode_id, platform, impressions, clicks,
                        profile_visits, lead_dms, conversions, gmv_cents, recorded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (f"fn_{ep_id}_{plat}", DEMO_OWNER_ID, ep_id, plat, impr, clicks, visits, dms, convs, gmv, ep_ts),
                )
                funnel_count += 1

    return {"accounts": len(DEMO_PLATFORMS), "episodes": len(DEMO_EPISODES), "publish_jobs": jobs_count, "funnel_records": funnel_count}


def _seed_daily_metrics(conn: sqlite3.Connection, now_dt: datetime) -> int:
    rows = 0
    for p_idx, acc in enumerate(DEMO_PLATFORMS):
        plat = acc["platform"]
        fans = int(acc["base_fans"])
        for day_offset in range(29, -1, -1):
            d = (now_dt - timedelta(days=day_offset)).strftime("%Y-%m-%d")
            delta = 90 + ((29 - day_offset) * 7 + p_idx * 31) % 180
            fans += delta
            views = 6500 + delta * 42 + p_idx * 900
            likes = int(views * 0.052)
            comments = int(views * 0.008)
            shares = int(views * 0.011)
            collects = int(views * 0.021)
            conn.execute(
                """
                INSERT OR REPLACE INTO demo_daily_metrics (
                    metric_date, owner_id, platform, followers, delta_fans,
                    views, likes, comments, shares, collects
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (d, DEMO_OWNER_ID, plat, fans, delta, views, likes, comments, shares, collects),
            )
            rows += 1
    return rows


def seed_demo_database(db_path: Optional[str] = None, reset: bool = False) -> Dict[str, Any]:
    """在独立隔离 SQLite 路径播种完整多平台演示数据（绝不污染生产 console.db）。"""
    target = _resolve_demo_path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if reset:
        for suffix in ("", "-wal", "-shm"):
            fp = Path(str(target) + suffix)
            if fp.is_file():
                fp.unlink()

    now_dt = datetime.now(TZ_CN)
    conn = sqlite3.connect(str(target), timeout=10.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        with conn:
            conn.executescript(_DEMO_SCHEMA_DDL)
            conn.executescript(_DEMO_METRICS_DDL)
            counts = _seed_accounts_and_episodes(conn, now_dt)
            counts["daily_metrics"] = _seed_daily_metrics(conn, now_dt)
    finally:
        conn.close()

    return {
        "ok": True,
        "db_path": str(target),
        "reset": bool(reset),
        "owner_id": DEMO_OWNER_ID,
        "platforms": [p["platform"] for p in DEMO_PLATFORMS],
        "counts": counts,
        "seeded_at": now_dt.isoformat(timespec="seconds"),
    }
