# -*- coding: utf-8 -*-
"""第二波（W2-B）5 表商业血缘与 ROI 归因图谱单元测试。"""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from console import attribution_graph as ag_mod
from console.routes.attribution_graph import router as attribution_router


def _make_client(user: Optional[Dict[str, Any]]) -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_user(request: Request, call_next):
        if user is not None:
            request.scope.setdefault("state", {})["user"] = user
        return await call_next(request)

    app.include_router(attribution_router)
    return TestClient(app)


@pytest.fixture()
def attr_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "attribution_test.db"
    monkeypatch.setenv("DY_CONSOLE_DB", str(db_file))
    return db_file


def test_all_attribution_routes_fail_closed_401(attr_db: Path) -> None:
    _ = attr_db
    cli = _make_client(None)
    assert cli.get("/api/attribution/episodes").status_code == 401
    assert cli.post("/api/attribution/episodes", json={"title": "t"}).status_code == 401
    assert cli.post(
        "/api/attribution/publications",
        json={"episode_id": "ep1", "platform": "douyin", "account_id": "a1"},
    ).status_code == 401
    assert cli.post(
        "/api/attribution/samples",
        json={"publication_id": "p1", "granularity": "6h", "bucket_ts": 1000},
    ).status_code == 401
    assert cli.post(
        "/api/attribution/events",
        json={"platform": "douyin", "stage": "comment_lead"},
    ).status_code == 401
    assert cli.get("/api/attribution/funnel").status_code == 401
    assert cli.post("/api/attribution/sync-legacy").status_code == 401


def test_five_tables_net_revenue_and_phone_hashing(attr_db: Path) -> None:
    cli = _make_client({"id": "tenant_a", "role": "user"})
    ep_res = cli.post(
        "/api/attribution/episodes",
        json={"title": "冬季轮胎测评", "series": "测评季", "episode_no": "E01", "utm_campaign": "winter_01"},
    )
    assert ep_res.status_code == 200
    ep_id = ep_res.json()["episode"]["id"]

    pub_res = cli.post(
        "/api/attribution/publications",
        json={
            "episode_id": ep_id, "platform": "douyin", "account_id": "acc_dy_1",
            "publish_type": "video", "external_id": "aweme_1001", "published_at": 1700000000.0,
        },
    )
    assert pub_res.status_code == 200
    pub_id = pub_res.json()["publication"]["id"]

    # 幂等 upsert 不产生重复行
    pub_res2 = cli.post(
        "/api/attribution/publications",
        json={
            "episode_id": ep_id, "platform": "douyin", "account_id": "acc_dy_1",
            "share_link": "https://v.douyin.com/1001",
        },
    )
    assert pub_res2.status_code == 200
    assert pub_res2.json()["publication"]["id"] == pub_id

    # 第 4 表：account_follower_daily
    f_row = ag_mod.upsert_account_follower_daily(
        "tenant_a", "douyin", "acc_dy_1", "2026-12-18", total=12000, gain=150, loss=12
    )
    assert f_row["total"] == 12000

    # 第 3 表：指标采样
    s_res = cli.post(
        "/api/attribution/samples",
        json={
            "publication_id": pub_id, "granularity": "6h", "bucket_ts": 1700021600.0,
            "views": 10000, "likes": 400, "comments": 60, "collects": 30, "shares": 10,
        },
    )
    assert s_res.status_code == 200

    # 第 5 表：全漏斗事件 + 含退款的净营收 + 手机号脱敏
    raw_phone = "138-0013-8000"
    expected_hash = hashlib.sha256(b"13800138000").hexdigest()
    for payload in [
        {"platform": "douyin", "stage": "comment_lead", "publication_id": pub_id, "peer_uid": "u1"},
        {"platform": "douyin", "stage": "dm_inbound", "publication_id": pub_id, "peer_uid": "u1"},
        {
            "platform": "douyin", "stage": "driver_lead", "publication_id": pub_id,
            "phone": raw_phone, "meta": {"phone": raw_phone, "city": "上海"},
        },
        {"platform": "douyin", "stage": "outbound_call", "publication_id": pub_id, "phone": raw_phone},
        {"platform": "douyin", "stage": "order_paid", "publication_id": pub_id, "amount_cents": 29900},
        {"platform": "douyin", "stage": "order_paid", "publication_id": pub_id, "amount_cents": 19900},
        {"platform": "douyin", "stage": "order_refund", "publication_id": pub_id, "amount_cents": 9900},
    ]:
        r = cli.post("/api/attribution/events", json=payload)
        assert r.status_code == 200

    # 校验数据库绝无明文手机号，仅存 SHA-256 哈希
    conn = sqlite3.connect(str(attr_db))
    rows = conn.execute("SELECT phone_hash, meta_json FROM attribution_events WHERE stage='driver_lead'").fetchall()
    conn.close()
    assert len(rows) == 1
    assert rows[0][0] == expected_hash
    assert "13800138000" not in rows[0][1] and raw_phone not in rows[0][1]

    f_res = cli.get(f"/api/attribution/funnel?platform=douyin&episode_id={ep_id}")
    assert f_res.status_code == 200
    body = f_res.json()
    funnel = body["funnel"]
    assert funnel["views"] == 10000
    assert funnel["engagements"] == 500
    assert funnel["comment_leads"] == 1 and funnel["dm_inbound"] == 1
    assert funnel["driver_leads"] == 1 and funnel["outbound_calls"] == 1
    assert funnel["paid_orders"] == 2 and funnel["refund_orders"] == 1
    assert funnel["gross_revenue_cents"] == 49800
    assert funnel["refund_amount_cents"] == 9900
    assert funnel["net_revenue_cents"] == 39900
    assert body["conversion_rates"]["engagement_rate"] == 0.05
    assert body["conversion_rates"]["refund_rate"] == 0.5


def test_atomic_sample_swap_and_rollback_preserves_history(attr_db: Path) -> None:
    ep = ag_mod.create_episode("tenant_a", "原子快照测试")
    pub = ag_mod.upsert_publication("tenant_a", ep["id"], "douyin", "acc1", published_at=1700000000.0)
    s1 = ag_mod.record_metric_sample_atomic(
        "tenant_a", pub["id"], "6h", 1700021600.0, views=1200, likes=80
    )
    assert s1["active"] == 1 and s1["views"] == 1200

    # 正常替换：旧记录变 active=0，新记录为 active=1
    s2 = ag_mod.record_metric_sample_atomic(
        "tenant_a", pub["id"], "6h", 1700021600.0, views=2500, likes=160
    )
    assert s2["active"] == 1 and s2["views"] == 2500

    conn = sqlite3.connect(str(attr_db))
    rows = conn.execute(
        "SELECT id, views, active FROM publication_metric_samples ORDER BY id ASC"
    ).fetchall()
    assert rows == [(s1["id"], 1200, 0), (s2["id"], 2500, 1)]

    # 注入 INSERT 触发器制造事务失败，验证回滚后 s2 仍保持 active=1 绝不归零！
    conn.execute(
        "CREATE TRIGGER fail_sample_insert BEFORE INSERT ON publication_metric_samples "
        "WHEN NEW.views = 9999 BEGIN SELECT RAISE(ABORT, 'injected_failure'); END;"
    )
    conn.commit()
    conn.close()

    with pytest.raises(sqlite3.IntegrityError, match="injected_failure"):
        ag_mod.record_metric_sample_atomic(
            "tenant_a", pub["id"], "6h", 1700021600.0, views=9999, likes=500
        )

    funnel = ag_mod.build_attribution_funnel("tenant_a", False, platform="douyin")
    assert funnel["funnel"]["views"] == 2500
    conn = sqlite3.connect(str(attr_db))
    active_rows = conn.execute(
        "SELECT id, views FROM publication_metric_samples WHERE active=1"
    ).fetchall()
    conn.close()
    assert active_rows == [(s2["id"], 2500)]


def test_anti_hallucination_baseline_and_curve_readiness(attr_db: Path) -> None:
    _ = attr_db
    ep = ag_mod.create_episode("tenant_a", "反幻觉节奏测试")
    pub = ag_mod.upsert_publication("tenant_a", ep["id"], "douyin", "acc1", published_at=1700000000.0)

    # 1 条快照：first_snapshot_only，不虚构涨跌幅，curve_ready=False
    ag_mod.record_metric_sample_atomic("tenant_a", pub["id"], "6h", 1700021600.0, views=800)
    f1 = ag_mod.build_attribution_funnel("tenant_a", False, platform="douyin", episode_id=ep["id"])
    assert f1["sample_count"] == 1
    assert f1["baseline_status"] == "first_snapshot_only"
    assert f1["views_growth_delta"] is None
    assert f1["views_growth_pct"] is None
    assert f1["curve_ready"] is False

    # 3 条快照（<4）：curve_ready 仍为 False
    ag_mod.record_metric_sample_atomic("tenant_a", pub["id"], "6h", 1700043200.0, views=1400)
    ag_mod.record_metric_sample_atomic("tenant_a", pub["id"], "6h", 1700064800.0, views=2000)
    f3 = ag_mod.build_attribution_funnel("tenant_a", False, platform="douyin", episode_id=ep["id"])
    assert f3["sample_count"] == 3
    assert f3["curve_ready"] is False
    assert f3["views_growth_delta"] == 1200

    # 第 4 条快照：curve_ready=True
    ag_mod.record_metric_sample_atomic("tenant_a", pub["id"], "6h", 1700086400.0, views=2800)
    f4 = ag_mod.build_attribution_funnel("tenant_a", False, platform="douyin", episode_id=ep["id"])
    assert f4["sample_count"] == 4
    assert f4["baseline_status"] == "ready"
    assert f4["curve_ready"] is True


def test_cohort_comparison_same_platform_t_plus_n(attr_db: Path) -> None:
    _ = attr_db
    t0 = 1700000000.0
    ep_old = ag_mod.create_episode("tenant_a", "上一期抖音作品", created_at=t0)
    pub_old = ag_mod.upsert_publication("tenant_a", ep_old["id"], "douyin", "acc1", published_at=t0)
    # 上一期在 T+6h 播放 1000，在 T+48h 播放 9000
    ag_mod.record_metric_sample_atomic("tenant_a", pub_old["id"], "6h", t0 + 6 * 3600, views=1000, likes=50)
    ag_mod.record_metric_sample_atomic("tenant_a", pub_old["id"], "daily", t0 + 48 * 3600, views=9000, likes=450)

    # 干扰项：小红书旧作品（绝不能跨平台参与抖音同龄对比）
    ep_xhs = ag_mod.create_episode("tenant_a", "小红书旧作品", created_at=t0 + 24 * 3600)
    pub_xhs = ag_mod.upsert_publication("tenant_a", ep_xhs["id"], "xiaohongshu", "acc_x", published_at=t0 + 24 * 3600)
    ag_mod.record_metric_sample_atomic("tenant_a", pub_xhs["id"], "6h", t0 + 30 * 3600, views=50000, likes=3000)

    # 新一期抖音作品在 T+6h 播放 1500
    t_new = t0 + 72 * 3600
    ep_new = ag_mod.create_episode("tenant_a", "最新一期抖音作品", created_at=t_new)
    pub_new = ag_mod.upsert_publication("tenant_a", ep_new["id"], "douyin", "acc1", published_at=t_new)
    ag_mod.record_metric_sample_atomic("tenant_a", pub_new["id"], "6h", t_new + 6 * 3600, views=1500, likes=90)

    funnel = ag_mod.build_attribution_funnel("tenant_a", False, platform="douyin", episode_id=ep_new["id"])
    cohort = funnel["cohort_comparison"]
    assert cohort["available"] is True
    assert cohort["platform"] == "douyin"
    assert cohort["age_label"] == "T+6h"
    assert cohort["previous_episode_id"] == ep_old["id"]
    assert cohort["previous_views"] == 1000
    assert cohort["current_views"] == 1500
    assert cohort["views_delta"] == 500
    assert cohort["views_delta_pct"] == 0.5
    # 单快照自身基线仍严守反幻觉口径
    assert funnel["baseline_status"] == "first_snapshot_only"
    assert funnel["curve_ready"] is False


def test_tenant_and_platform_strict_isolation(attr_db: Path) -> None:
    _ = attr_db
    # 租户 A：抖音 + 小红书数据
    ep_a_dy = ag_mod.create_episode("tenant_a", "A-抖音专享内容")
    pub_a_dy = ag_mod.upsert_publication("tenant_a", ep_a_dy["id"], "douyin", "dy_a", published_at=1700000000.0)
    ag_mod.record_metric_sample_atomic("tenant_a", pub_a_dy["id"], "daily", 1700086400.0, views=3000, likes=100)
    ag_mod.record_attribution_event("tenant_a", "douyin", "order_paid", publication_id=pub_a_dy["id"], amount_cents=10000)

    ep_a_xhs = ag_mod.create_episode("tenant_a", "A-小红书独有笔记")
    pub_a_xhs = ag_mod.upsert_publication("tenant_a", ep_a_xhs["id"], "xiaohongshu", "xhs_a", published_at=1700000000.0)
    ag_mod.record_metric_sample_atomic("tenant_a", pub_a_xhs["id"], "daily", 1700086400.0, views=88888, likes=5555)
    ag_mod.record_attribution_event("tenant_a", "xiaohongshu", "order_paid", publication_id=pub_a_xhs["id"], amount_cents=99900)

    # 租户 B：抖音数据（绝不可泄露给租户 A）
    ep_b_dy = ag_mod.create_episode("tenant_b", "B-机密抖音视频")
    pub_b_dy = ag_mod.upsert_publication("tenant_b", ep_b_dy["id"], "douyin", "dy_b", published_at=1700000000.0)
    ag_mod.record_metric_sample_atomic("tenant_b", pub_b_dy["id"], "daily", 1700086400.0, views=77777, likes=4444)
    ag_mod.record_attribution_event("tenant_b", "douyin", "order_paid", publication_id=pub_b_dy["id"], amount_cents=77700)

    cli_a = _make_client({"id": "tenant_a", "role": "user"})
    ep_resp = cli_a.get("/api/attribution/episodes?platform=douyin").json()
    assert ep_resp["count"] == 1
    assert ep_resp["items"][0]["title"] == "A-抖音专享内容"
    assert "小红书" not in str(ep_resp) and "B-机密" not in str(ep_resp)

    f_dy = cli_a.get("/api/attribution/funnel?platform=douyin").json()
    assert f_dy["funnel"]["views"] == 3000
    assert f_dy["funnel"]["net_revenue_cents"] == 10000
    assert all(p["platform"] == "douyin" for p in f_dy["publications"])
    assert "xiaohongshu" not in str(f_dy)

    # 租户 B 无法向租户 A 的发布记录写入采样或事件
    cli_b = _make_client({"id": "tenant_b", "role": "user"})
    bad_s = cli_b.post(
        "/api/attribution/samples",
        json={"publication_id": pub_a_dy["id"], "granularity": "6h", "bucket_ts": 1700090000.0, "views": 1},
    )
    assert bad_s.status_code == 404
    bad_e = cli_b.post(
        "/api/attribution/events",
        json={"platform": "douyin", "stage": "order_paid", "publication_id": pub_a_dy["id"], "amount_cents": 100},
    )
    assert bad_e.status_code == 404


def test_sync_legacy_data_idempotent_and_missing_tables_safe(attr_db: Path) -> None:
    # 1) 旧表不存在时安全跳过，不报错
    cli_a = _make_client({"id": "tenant_a", "role": "user"})
    empty_res = cli_a.post("/api/attribution/sync-legacy")
    assert empty_res.status_code == 200
    assert empty_res.json()["scanned_tables"] == []
    assert empty_res.json()["publications_created"] == 0

    # 2) 注入旧表数据（含 tenant_a 与 tenant_b）
    conn = sqlite3.connect(str(attr_db))
    conn.executescript(
        """
        CREATE TABLE douyin_publish_history (
            id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, account_id TEXT DEFAULT '',
            publish_type TEXT DEFAULT 'video', title TEXT DEFAULT '', content TEXT DEFAULT '',
            schedule_at TEXT DEFAULT '', ok INTEGER DEFAULT 1, aweme_id TEXT DEFAULT '',
            share_link TEXT DEFAULT '', created_at REAL DEFAULT 0
        );
        CREATE TABLE xhs_publish_history (
            id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, account_id TEXT DEFAULT '',
            title TEXT DEFAULT '', content TEXT DEFAULT '', schedule_at TEXT DEFAULT '',
            via TEXT DEFAULT 'protocol', ok INTEGER DEFAULT 1, note_id TEXT DEFAULT '',
            share_link TEXT DEFAULT '', created_at REAL DEFAULT 0
        );
        CREATE TABLE lead_captures (
            id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id TEXT NOT NULL,
            aweme_id TEXT DEFAULT '', peer_uid TEXT DEFAULT '',
            dm_inbound INTEGER DEFAULT 0, dm_inbound_at REAL,
            created_at REAL DEFAULT 0, platform TEXT DEFAULT 'douyin'
        );
        """
    )
    conn.execute(
        "INSERT INTO douyin_publish_history VALUES "
        "('dy_old_1','tenant_a','acc_dy','video','旧抖音作品','','',1,'aw_old_1','https://v.douyin.com/o1',1700001000)"
    )
    conn.execute(
        "INSERT INTO douyin_publish_history VALUES "
        "('dy_old_b','tenant_b','acc_b','video','租户B旧抖音','','',1,'aw_old_b','',1700001000)"
    )
    conn.execute(
        "INSERT INTO xhs_publish_history VALUES "
        "('xhs_old_1','tenant_a','acc_xhs','旧小红书笔记','','','protocol',1,'note_old_1','https://xhs.com/1',1700002000)"
    )
    conn.execute(
        "INSERT INTO lead_captures (owner_id, aweme_id, peer_uid, dm_inbound, dm_inbound_at, created_at, platform) "
        "VALUES ('tenant_a','aw_old_1','peer_1',1,1700003000,1700002500,'douyin')"
    )
    conn.execute(
        "INSERT INTO lead_captures (owner_id, aweme_id, peer_uid, dm_inbound, dm_inbound_at, created_at, platform) "
        "VALUES ('tenant_b','aw_old_b','peer_b',1,1700003000,1700002500,'douyin')"
    )
    conn.commit()
    conn.close()

    first = cli_a.post("/api/attribution/sync-legacy").json()
    assert first["ok"] is True
    assert first["episodes_created"] == 2
    assert first["publications_created"] == 2
    assert first["events_created"] == 2  # comment_lead + dm_inbound
    assert first["skipped"] == 0

    # 3) 重复同步幂等：0 新增，全部跳过
    second = cli_a.post("/api/attribution/sync-legacy").json()
    assert second["episodes_created"] == 0
    assert second["publications_created"] == 0
    assert second["events_created"] == 0
    assert second["skipped"] == 4

    # 4) 验证单平台漏斗已关联旧线索，且仅含抖音不含小红书和租户 B
    dy_funnel = cli_a.get("/api/attribution/funnel?platform=douyin").json()
    assert dy_funnel["publication_count"] == 1
    assert dy_funnel["funnel"]["comment_leads"] == 1
    assert dy_funnel["funnel"]["dm_inbound"] == 1
    assert "xhs" not in str(dy_funnel)
