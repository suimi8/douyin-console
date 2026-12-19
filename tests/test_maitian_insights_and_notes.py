# -*- coding: utf-8 -*-
"""发布日历、反幻觉经营洞察、同龄复盘与本地非破坏性档案笔记单元测试。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from console import publish_insights as pi_mod
from console.routes.publish_insights import router as insights_router

TZ_CN = timezone(timedelta(hours=8))

_TEST_TABLES_DDL = """
CREATE TABLE douyin_publish_history (
    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, account_id TEXT NOT NULL DEFAULT '',
    publish_type TEXT NOT NULL DEFAULT 'video', title TEXT DEFAULT '', content TEXT DEFAULT '',
    tags_json TEXT DEFAULT '[]', media_ids_json TEXT DEFAULT '[]', visibility TEXT DEFAULT '公开可见',
    is_daily INTEGER NOT NULL DEFAULT 0, schedule_at TEXT DEFAULT '', via TEXT DEFAULT 'creator_web',
    ok INTEGER NOT NULL DEFAULT 0, aweme_id TEXT DEFAULT '', share_link TEXT DEFAULT '',
    detail TEXT DEFAULT '', created_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE xhs_publish_history (
    id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, account_id TEXT DEFAULT '',
    title TEXT DEFAULT '', content TEXT DEFAULT '', tags_json TEXT DEFAULT '[]',
    images_json TEXT DEFAULT '[]', visibility TEXT DEFAULT '公开可见',
    is_original INTEGER NOT NULL DEFAULT 1, schedule_at TEXT DEFAULT '', via TEXT DEFAULT 'protocol',
    ok INTEGER NOT NULL DEFAULT 0, note_id TEXT DEFAULT '', share_link TEXT DEFAULT '',
    detail TEXT DEFAULT '', created_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE aweme_stats (
    aweme_id TEXT NOT NULL, collected_at REAL NOT NULL, author_id TEXT, nickname TEXT,
    media_type INTEGER, title TEXT, create_time REAL, duration_ms INTEGER,
    digg_count INTEGER, comment_count INTEGER, share_count INTEGER, collect_count INTEGER,
    play_count INTEGER, download_count INTEGER, forward_count INTEGER, owner_id TEXT,
    PRIMARY KEY (aweme_id, collected_at)
);
"""


def _make_client(user: Optional[Dict[str, Any]]) -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_user(request: Request, call_next):
        if user is not None:
            request.scope.setdefault("state", {})["user"] = user
        return await call_next(request)

    app.include_router(insights_router)
    return TestClient(app)


@pytest.fixture()
def seeded_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "insights_test.db"
    monkeypatch.setenv("DY_CONSOLE_DB", str(db_file))
    now = datetime.now(TZ_CN).replace(minute=0, second=0, microsecond=0)
    conn = sqlite3.connect(str(db_file))
    conn.executescript(_TEST_TABLES_DDL)
    # 租户 A：抖音 3 条已发（D+0, D+2, D+8）+ 1 条未来定时 + 1 条同日冲突排期 + 小红书 2 条
    conn.executemany(
        "INSERT INTO douyin_publish_history (id, owner_id, account_id, publish_type, title, content, schedule_at, ok, aweme_id, share_link, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("dy1", "tenant_a", "acc_dy_a", "video", "抖音今日新片", "抖音原始正文1", "", 1, "aw_1", "https://v.douyin.com/1", "", now.timestamp()),
            ("dy2", "tenant_a", "acc_dy_a", "video", "抖音两天前作品", "抖音原始正文2", "", 1, "aw_2", "https://v.douyin.com/2", "", (now - timedelta(days=2)).timestamp()),
            ("dy3", "tenant_a", "acc_dy_a", "image_text", "抖音八天前老片", "抖音原始正文3", "", 1, "aw_3", "https://v.douyin.com/3", "", (now - timedelta(days=8)).timestamp()),
            ("dy_sched1", "tenant_a", "acc_dy_a", "video", "抖音定时1", "定时正文1", (now + timedelta(days=2, hours=1)).strftime("%Y-%m-%d %H:%M:%S"), 1, "", "", "", now.timestamp()),
            ("dy_sched2", "tenant_a", "acc_dy_a", "video", "抖音定时2冲突", "定时正文2", (now + timedelta(days=2, hours=1, minutes=10)).strftime("%Y-%m-%d %H:%M:%S"), 1, "", "", "", now.timestamp()),
            ("dy_b1", "tenant_b", "acc_dy_b", "video", "租户B的私密抖音视频", "租户B正文", "", 1, "aw_b1", "", "", now.timestamp()),
        ],
    )
    conn.executemany(
        "INSERT INTO xhs_publish_history (id, owner_id, account_id, title, content, schedule_at, ok, note_id, share_link, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("xhs1", "tenant_a", "acc_xhs_a", "小红书爆文攻略", "小红书原始正文1", "", 1, "note_1", "https://xhslink.com/1", "", (now - timedelta(days=4)).timestamp()),
            ("xhs_b1", "tenant_b", "acc_xhs_b", "租户B的小红书笔记", "租户B小红书", "", 1, "note_b1", "", "", now.timestamp()),
        ],
    )
    conn.executemany(
        "INSERT INTO aweme_stats (aweme_id, collected_at, play_count, digg_count, comment_count, share_count, collect_count, owner_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("aw_1", now.timestamp(), 5200, 310, 45, 20, 80, "tenant_a"),
            ("aw_2", now.timestamp(), 4000, 200, 30, 10, 50, "tenant_a"),
        ],
    )
    conn.commit()
    conn.close()
    return db_file


def test_unauthenticated_requests_return_401(seeded_db: Path) -> None:
    _ = seeded_db
    client = _make_client(None)
    assert client.get("/api/insights/calendar").status_code == 401
    assert client.get("/api/insights/summary").status_code == 401
    assert client.get("/api/insights/episode-review").status_code == 401
    assert client.get("/api/insights/archive-notes/douyin:dy1").status_code == 401
    assert client.put("/api/insights/archive-notes/douyin:dy1", json={"series": "S1"}).status_code == 401


def test_platform_douyin_strictly_isolates_xiaohongshu(seeded_db: Path) -> None:
    _ = seeded_db
    client = _make_client({"id": "tenant_a", "role": "user"})

    cal = client.get("/api/insights/calendar?platform=douyin&days_back=10&days_forward=7").json()
    assert cal["ok"] is True
    all_items = [it for d in cal["days"] for it in d["items"]]
    assert len(all_items) == 5
    assert all(it["platform"] == "douyin" for it in all_items)
    assert not any("小红书" in it["title"] for it in all_items)
    assert cal["summary"]["scheduled"] == 2
    assert cal["summary"]["failed"] == 0
    assert cal["summary"]["conflict_days"] >= 1

    summary = client.get("/api/insights/summary?platform=douyin").json()
    assert summary["ok"] is True
    assert 2 <= len(summary["insights"]) <= 4
    blob = str(summary)
    assert "小红书" not in blob and "xiaohongshu" not in blob and "xhs" not in blob
    assert summary["stats"]["scheduled"] == 2
    assert summary["stats"]["failed"] == 0

    review = client.get("/api/insights/episode-review?platform=douyin&limit=10").json()
    assert review["ok"] is True
    assert review["total"] == 3
    assert all(ep["platform"] == "douyin" for ep in review["episodes"])
    milestones = [ep["milestone_label"] for ep in review["episodes"]]
    assert milestones == ["D+0 新发布", "D+1 首日复盘", "D+7 完整复盘"]
    # 第 1 条与第 2 条具备真实 aweme_stats 快照，应输出真实差值
    cmp0 = review["episodes"][0]["peer_comparison"]
    assert cmp0["available"] is True
    assert cmp0["play_delta"] == 1200
    assert cmp0["digg_delta"] == 110


def test_empty_db_missing_tables_does_not_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DY_CONSOLE_DB", str(tmp_path / "brand_new_empty.db"))
    cal = pi_mod.build_publish_calendar("new_user", False, platform="all")
    assert cal["summary"]["total"] == 0
    ins = pi_mod.build_dashboard_insights("new_user", False, platform="douyin")
    assert 2 <= len(ins["insights"]) <= 4
    rev = pi_mod.build_episode_review("new_user", False, platform="xiaohongshu")
    assert rev["episodes"] == []


def test_tenant_isolation_for_calendar_and_notes(seeded_db: Path) -> None:
    _ = seeded_db
    client_a = _make_client({"id": "tenant_a", "role": "user"})
    client_b = _make_client({"id": "tenant_b", "role": "user"})

    # 租户 A 日历绝不出现租户 B 的作品
    cal_a = client_a.get("/api/insights/calendar?platform=all&days_back=10&days_forward=7").json()
    titles_a = [it["title"] for d in cal_a["days"] for it in d["items"]]
    assert not any("租户B" in t for t in titles_a)
    assert "抖音今日新片" in titles_a and "小红书爆文攻略" in titles_a

    # 租户 B 日历仅包含租户 B 自己的作品
    cal_b = client_b.get("/api/insights/calendar?platform=all&days_back=10&days_forward=7").json()
    titles_b = [it["title"] for d in cal_b["days"] for it in d["items"]]
    assert set(titles_b) == {"租户B的私密抖音视频", "租户B的小红书笔记"}

    # 租户 B 保存笔记，租户 A 无法读取
    put_b = client_b.put(
        "/api/insights/archive-notes/douyin:dy_b1",
        json={"series": "B专属系列", "review_note": "租户B机密复盘"},
    )
    assert put_b.status_code == 200
    get_a = client_a.get("/api/insights/archive-notes/douyin:dy_b1").json()
    assert get_a["exists"] is False
    assert get_a["note"] is None


def test_single_record_anti_hallucination_no_fake_growth(seeded_db: Path) -> None:
    _ = seeded_db
    client_a = _make_client({"id": "tenant_a", "role": "user"})
    # 租户 A 在小红书仅有 1 条已发布记录
    res = client_a.get("/api/insights/summary?platform=xiaohongshu").json()
    assert res["ok"] is True
    text_all = " ".join(c["title"] + " " + c["detail"] + " " + c["metric_badge"] for c in res["insights"])
    assert "尚缺对比基线" in text_all
    assert "环比增长" not in text_all
    assert "增长%" not in text_all
    assert "抖音" not in str(res) and "douyin" not in str(res)

    rev = client_a.get("/api/insights/episode-review?platform=xiaohongshu").json()
    assert rev["total"] == 1
    assert rev["episodes"][0]["milestone_label"] == "D+3 发酵期"
    assert rev["episodes"][0]["peer_comparison"]["available"] is False


def test_archive_note_optimistic_lock_and_restore_original(seeded_db: Path) -> None:
    _ = seeded_db
    client = _make_client({"id": "tenant_a", "role": "user"})

    # 1. 创建本地非破坏性修订笔记
    r1 = client.put(
        "/api/insights/archive-notes/douyin:dy1",
        json={
            "series": "增长实战",
            "episode_no": "EP01",
            "review_note": "开头前 3 秒节奏偏慢",
            "edited_title": "本地修订版标题",
            "edited_content": "本地修订版正文",
        },
    )
    assert r1.status_code == 200
    rev1 = r1.json()["note"]["revision"]
    assert len(rev1) == 64

    # 2. 复盘接口保留原文并叠加修订版
    ep_before = client.get("/api/insights/episode-review?platform=douyin").json()["episodes"][0]
    assert ep_before["original_title"] == "抖音今日新片"
    assert ep_before["effective_title"] == "本地修订版标题"
    assert ep_before["note"]["series"] == "增长实战"

    # 3. 使用过期/错误 expected_revision 触发乐观锁 HTTP 409
    conflict = client.put(
        "/api/insights/archive-notes/douyin:dy1",
        json={"series": "被冲突修改", "expected_revision": "stale_revision_hex"},
    )
    assert conflict.status_code == 409

    # 4. 传入正确 expected_revision + edited_title=null 恢复原文标题（保留正文与其他字段）
    r2 = client.put(
        "/api/insights/archive-notes/douyin:dy1",
        json={"edited_title": None, "expected_revision": rev1},
    )
    assert r2.status_code == 200
    note2 = r2.json()["note"]
    assert note2["edited_title"] is None
    assert note2["edited_content"] == "本地修订版正文"
    assert note2["series"] == "增长实战"
    assert note2["revision"] != rev1

    # 5. 传入 edited_content=null 恢复原文正文
    r3 = client.put(
        "/api/insights/archive-notes/douyin:dy1",
        json={"edited_content": None, "expected_revision": note2["revision"]},
    )
    assert r3.status_code == 200
    assert r3.json()["note"]["edited_content"] is None
    ep_after = client.get("/api/insights/episode-review?platform=douyin").json()["episodes"][0]
    assert ep_after["effective_title"] == "抖音今日新片"
    assert ep_after["effective_content"] == "抖音原始正文1"
