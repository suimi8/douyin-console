# -*- coding: utf-8 -*-
"""72h 每 6h 采样 + 30d 日更 + Fiber/DOM 低风控提取闭环单元测试。"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from console import attribution_graph as ag_mod
from console import metrics_sampler as ms_mod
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
def sampler_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "metrics_sampler_test.db"
    monkeypatch.setenv("DY_CONSOLE_DB", str(db_file))
    ms_mod._LAST_RUN_BY_SCOPE.clear()
    ms_mod._ACCOUNT_LAST_CALL.clear()
    return db_file


def test_evaluate_sampling_schedule_windows() -> None:
    t0 = 1700000000.0

    # 1) 0~72h 热窗期：从未采样立即到期
    s_never = ms_mod.evaluate_sampling_schedule(t0, None, now=t0 + 2 * 3600)
    assert s_never["active"] is True
    assert s_never["due"] is True
    assert s_never["bucket"] == "6h"
    assert s_never["reason"] == "never_sampled"

    # 0~72h：距上次采样 5h 未到期，满 6h 到期
    s_5h = ms_mod.evaluate_sampling_schedule(t0, t0 + 10 * 3600, now=t0 + 15 * 3600)
    assert s_5h["active"] is True and s_5h["due"] is False and s_5h["bucket"] == "6h"
    s_6h = ms_mod.evaluate_sampling_schedule(t0, t0 + 10 * 3600, now=t0 + 16 * 3600)
    assert s_6h["active"] is True and s_6h["due"] is True and s_6h["bucket"] == "6h"

    # 2) 72h~30d 长尾期：每 24h 到期一次
    t_5d = t0 + 5 * 24 * 3600
    s_tail_wait = ms_mod.evaluate_sampling_schedule(t0, t_5d - 23 * 3600, now=t_5d)
    assert s_tail_wait["active"] is True and s_tail_wait["due"] is False and s_tail_wait["bucket"] == "daily"
    s_tail_due = ms_mod.evaluate_sampling_schedule(t0, t_5d - 24 * 3600, now=t_5d)
    assert s_tail_due["active"] is True and s_tail_due["due"] is True and s_tail_due["bucket"] == "daily"

    # 3) >30d：停止自动高频采样（active=False, due=False）
    t_31d = t0 + 31 * 24 * 3600
    s_expired = ms_mod.evaluate_sampling_schedule(t0, None, now=t_31d)
    assert s_expired["active"] is False
    assert s_expired["due"] is False
    assert s_expired["reason"] == "expired_30d"


def test_js_extractors_and_metric_normalization() -> None:
    # 只读提取器约束校验：零 fetch/XHR/edith 私域接口调用
    assert "__reactFiber" in ms_mod.DOUYIN_FIBER_STATS_JS
    assert ".return" in ms_mod.DOUYIN_FIBER_STATS_JS
    assert "fetch(" not in ms_mod.DOUYIN_FIBER_STATS_JS
    assert ".note-card" in ms_mod.XHS_DOM_STATS_JS
    assert "edith" not in ms_mod.XHS_DOM_STATS_JS
    assert "__vue__" in ms_mod.KUAISHOU_VUE_STATS_JS
    assert ms_mod.get_extractor_script("xhs") == ms_mod.XHS_DOM_STATS_JS
    assert ms_mod.get_extractor_script("dy") == ms_mod.DOUYIN_FIBER_STATS_JS
    assert ms_mod.get_extractor_script("ks") == ms_mod.KUAISHOU_VUE_STATS_JS

    raw = [
        {
            "aweme_id": "73001",
            "play_count": "1.2万",
            "digg_count": "1,234",
            "comment_count": -5,       # 异常负数应被过滤
            "collect_count": "--",     # 空占位应被过滤
            "share_count": "3.5k",
        },
        {
            "aweme_id": "73002",
            "play_count": -100,
            "digg_count": None,
            "comment_count": float("nan"),
        },  # 全非法记录应整条丢弃
        {"aweme_id": "73003", "views": True, "likes": "N/A"},  # 布尔/无效值整条丢弃
        "not_a_dict",
    ]
    cleaned = ms_mod.normalize_extracted_metrics("douyin", raw)
    assert len(cleaned) == 1
    row = cleaned[0]
    assert row["platform"] == "douyin"
    assert row["external_id"] == "73001"
    assert row["views"] == 12000
    assert row["likes"] == 1234
    assert row["comments"] == 0
    assert row["collects"] == 0
    assert row["shares"] == 3500
    assert "comments" in row["filtered_fields"]
    assert "collects" in row["filtered_fields"]

    # 小红书 note_id 别名与亿/w 单位解析
    xhs_cleaned = ms_mod.normalize_extracted_metrics(
        "xhs",
        [{"note_id": "66ab12cd", "view_count": "2.5w", "liked_count": 88, "collected_count": "120"}],
    )
    assert len(xhs_cleaned) == 1
    assert xhs_cleaned[0]["platform"] == "xiaohongshu"
    assert xhs_cleaned[0]["external_id"] == "66ab12cd"
    assert xhs_cleaned[0]["views"] == 25000
    assert xhs_cleaned[0]["likes"] == 88
    assert xhs_cleaned[0]["collects"] == 120


def test_sample_failure_empty_and_zero_never_overwrite_snapshot(sampler_db: Path) -> None:
    t0 = 1700000000.0
    ep = ag_mod.create_episode("tenant_a", "防归零测试作品", created_at=t0)
    pub = ag_mod.upsert_publication(
        "tenant_a", ep["id"], "douyin", "acc_dy_1", external_id="aw_999", published_at=t0
    )
    # 先写入一条有效历史快照
    ag_mod.record_metric_sample_atomic(
        "tenant_a", pub["id"], "6h", t0 + 6 * 3600, views=5000, likes=320, comments=40
    )

    t_due = t0 + 12 * 3600
    # 1) fetcher 抛出异常：绝不覆盖或归零旧快照
    def _boom(_pub: Dict[str, Any]) -> Any:
        raise RuntimeError("upstream_timeout")

    res_err = ms_mod.sample_due_publications(
        owner_id="tenant_a", platform="douyin", fetcher=_boom, now=t_due, min_interval_per_account_s=0.0
    )
    assert res_err["checked"] == 1 and res_err["failed"] == 1 and res_err["sampled"] == 0

    # 2) fetcher 返回 None / 空字典 / 全零退化：均跳过且保留旧快照
    for bad_val in (None, {}, [], {"views": -1, "likes": None}, {"views": 0, "likes": 0}):
        res_skip = ms_mod.sample_due_publications(
            owner_id="tenant_a",
            platform="douyin",
            fetcher=lambda _p, v=bad_val: v,
            now=t_due,
            min_interval_per_account_s=0.0,
        )
        assert res_skip["skipped"] == 1 and res_skip["sampled"] == 0

    funnel_before = ag_mod.build_attribution_funnel("tenant_a", False, platform="douyin")
    assert funnel_before["funnel"]["views"] == 5000
    assert funnel_before["funnel"]["likes"] == 320

    # 3) 正常拉取到有效新指标后写入成功，且随后立即查询不再到期
    res_ok = ms_mod.sample_due_publications(
        owner_id="tenant_a",
        platform="douyin",
        fetcher=lambda _p: [{"aweme_id": "aw_999", "play_count": "8.2k", "digg_count": 510}],
        now=t_due,
        min_interval_per_account_s=0.0,
    )
    assert res_ok["sampled"] == 1 and res_ok["failed"] == 0
    funnel_after = ag_mod.build_attribution_funnel("tenant_a", False, platform="douyin")
    assert funnel_after["funnel"]["views"] == 8200
    assert funnel_after["funnel"]["likes"] == 510
    assert ms_mod.list_due_publications(owner_id="tenant_a", platform="douyin", now=t_due + 60) == []

    # 4) 账号日粉丝采样：前一日基线 -> 今日新增自动算 gain；重复跑不覆盖；异常/归零跳过
    ag_mod.upsert_account_follower_daily("tenant_a", "douyin", "acc_dy_1", "2023-11-13", total=10000)
    f_err = ms_mod.sample_account_followers_daily(
        owner_id="tenant_a",
        platform="douyin",
        fetcher=lambda _a: (_ for _ in ()).throw(RuntimeError("offline")),
        now=t_due,
    )
    assert f_err["failed"] == 1 and f_err["sampled"] == 0
    f_zero = ms_mod.sample_account_followers_daily(
        owner_id="tenant_a", platform="douyin", fetcher=lambda _a: {"total": 0}, now=t_due
    )
    assert f_zero["skipped"] == 1 and f_zero["sampled"] == 0
    f_ok = ms_mod.sample_account_followers_daily(
        owner_id="tenant_a", platform="douyin", fetcher=lambda _a: {"follower_count": 10260}, now=t_due
    )
    assert f_ok["sampled"] == 1
    assert f_ok["items"][0]["total"] == 10260 and f_ok["items"][0]["gain"] == 260
    # 同一天再次运行自动跳过
    f_dup = ms_mod.sample_account_followers_daily(
        owner_id="tenant_a", platform="douyin", fetcher=lambda _a: {"follower_count": 99999}, now=t_due + 600
    )
    assert f_dup["sampled"] == 0 and f_dup["skipped"] == 1
    _ = sampler_db


def test_multi_tenant_and_platform_strict_isolation(sampler_db: Path) -> None:
    t0 = 1700000000.0
    now_ts = t0 + 10 * 3600

    # 租户 A：抖音（热窗）+ 小红书（热窗）+ 抖音（超过 30 天停采）
    ep_a1 = ag_mod.create_episode("tenant_a", "A-抖音热窗", created_at=t0)
    pub_a_dy = ag_mod.upsert_publication("tenant_a", ep_a1["id"], "douyin", "acc_a_dy", external_id="dy_a1", published_at=t0)
    ep_a2 = ag_mod.create_episode("tenant_a", "A-小红书热窗", created_at=t0)
    pub_a_xhs = ag_mod.upsert_publication("tenant_a", ep_a2["id"], "xiaohongshu", "acc_a_xhs", external_id="xhs_a1", published_at=t0)
    ep_a_old = ag_mod.create_episode("tenant_a", "A-抖音超30天", created_at=t0 - 35 * 86400)
    ag_mod.upsert_publication("tenant_a", ep_a_old["id"], "douyin", "acc_a_dy", external_id="dy_old", published_at=t0 - 35 * 86400)

    # 租户 B：抖音热窗（绝不可串入租户 A）
    ep_b1 = ag_mod.create_episode("tenant_b", "B-机密抖音", created_at=t0)
    pub_b_dy = ag_mod.upsert_publication("tenant_b", ep_b1["id"], "douyin", "acc_b_dy", external_id="dy_b1", published_at=t0)

    due_a_dy = ms_mod.list_due_publications(owner_id="tenant_a", platform="douyin", now=now_ts)
    assert [p["publication_id"] for p in due_a_dy] == [pub_a_dy["id"]]

    due_a_xhs = ms_mod.list_due_publications(owner_id="tenant_a", platform="xhs", now=now_ts)
    assert [p["publication_id"] for p in due_a_xhs] == [pub_a_xhs["id"]]

    due_b_dy = ms_mod.list_due_publications(owner_id="tenant_b", platform="douyin", now=now_ts)
    assert [p["publication_id"] for p in due_b_dy] == [pub_b_dy["id"]]

    # 写入 tenant_a 的 aweme_stats 只读本地快照，验证默认 fetcher 可安全读取且不读租户 B
    conn = sqlite3.connect(str(sampler_db))
    conn.execute(
        "CREATE TABLE aweme_stats ("
        "aweme_id TEXT, collected_at REAL, play_count INTEGER, digg_count INTEGER, "
        "comment_count INTEGER, collect_count INTEGER, share_count INTEGER, owner_id TEXT)"
    )
    conn.execute(
        "INSERT INTO aweme_stats VALUES ('dy_a1', ?, 4321, 210, 19, 33, 8, 'tenant_a')",
        (now_ts - 100,),
    )
    conn.commit()
    conn.close()

    tick_a = ms_mod.run_metrics_sampling_tick(owner_id="tenant_a", platform="douyin", now=now_ts)
    assert tick_a["platform"] == "douyin"
    assert tick_a["publications"]["sampled"] == 1
    assert tick_a["publications"]["items"][0]["views"] == 4321

    # 状态隔离：tenant_a/douyin 有 last_run，但 tenant_a/xiaohongshu 与 tenant_b/douyin 均为 None
    st_a_dy = ms_mod.get_sampler_status(owner_id="tenant_a", platform="douyin", now=now_ts + 60)
    assert st_a_dy["queue"]["total_publications"] == 2
    assert st_a_dy["queue"]["expired_30d"] == 1
    assert st_a_dy["queue"]["due_now"] == 0
    assert st_a_dy["last_run"]["publications_sampled"] == 1

    st_a_xhs = ms_mod.get_sampler_status(owner_id="tenant_a", platform="xiaohongshu", now=now_ts + 60)
    assert st_a_xhs["queue"]["total_publications"] == 1
    assert st_a_xhs["queue"]["due_now"] == 1
    assert st_a_xhs["last_run"] is None

    st_b_dy = ms_mod.get_sampler_status(owner_id="tenant_b", platform="douyin", now=now_ts + 60)
    assert st_b_dy["queue"]["total_publications"] == 1
    assert st_b_dy["queue"]["due_now"] == 1
    assert st_b_dy["last_run"] is None


def test_sampler_routes_401_and_200_isolation(sampler_db: Path) -> None:
    _ = sampler_db
    # 1) 未登录 fail-closed 401
    anon = _make_client(None)
    assert anon.get("/api/attribution/sample/status").status_code == 401
    assert anon.post("/api/attribution/sample/run").status_code == 401

    # 2) 已登录 200 + 平台隔离
    cli_a = _make_client({"id": "tenant_a", "role": "user"})
    ep = ag_mod.create_episode("tenant_a", "路由测试作品")
    ag_mod.upsert_publication("tenant_a", ep["id"], "douyin", "acc_1", external_id="aw_r1")
    ep_x = ag_mod.create_episode("tenant_a", "路由小红书作品")
    ag_mod.upsert_publication("tenant_a", ep_x["id"], "xiaohongshu", "acc_x1", external_id="note_r1")

    st_res = cli_a.get("/api/attribution/sample/status?platform=douyin")
    assert st_res.status_code == 200
    st_body = st_res.json()
    assert st_body["ok"] is True
    assert st_body["platform"] == "douyin"
    assert st_body["queue"]["total_publications"] == 1
    assert st_body["queue"]["due_6h"] == 1
    assert st_body["schedule_policy"]["hot_interval_hours"] == 6
    assert st_body["schedule_policy"]["long_tail_interval_hours"] == 24

    run_res = cli_a.post("/api/attribution/sample/run", json={"platform": "douyin", "limit": 10})
    assert run_res.status_code == 200
    run_body = run_res.json()
    assert run_body["ok"] is True
    assert run_body["platform"] == "douyin"
    assert run_body["publications"]["checked"] == 1
    assert run_body["publications"]["skipped"] == 1  # 账号离线无数据源时优雅跳过不报错

    # 租户 B 访问同一接口看不到租户 A 的任何待采记录或运行摘要
    cli_b = _make_client({"id": "tenant_b", "role": "user"})
    st_b = cli_b.get("/api/attribution/sample/status?platform=douyin").json()
    assert st_b["queue"]["total_publications"] == 0
    assert st_b["last_run"] is None
