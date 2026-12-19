# -*- coding: utf-8 -*-
"""POST /api/creator/ai/analyze offline integration tests (all mocked, no network).

Covers: offline profile/posts mode response shape (radar/ces/diagnosis/topics/
schedule/forecast), empty data and missing-field tolerance, use_llm mock
success/failure/unconfigured branches, 404 for unknown snapshot_id, 422
without input, and a persisted ID for the first analysis.
"""
from __future__ import annotations

from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

NOW = datetime.now(timezone.utc)

PROFILE = {"nickname": "测试博主", "followers": 50000, "likes": 1_000_000}


def _post(i, hours_ago, title, likes=100, comments=10, shares=5, collects=3, views=5000):
    return {
        "aweme_id": f"aweme_{i}", "id": f"aweme_{i}", "type": "video",
        "title": title, "likes": likes, "comments": comments,
        "shares": shares, "collects": collects, "views": views,
        "created_at": (NOW - timedelta(hours=hours_ago)).isoformat(),
    }


def _payload(posts):
    return {"profile": PROFILE, "posts": posts, "window_days": 30}


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Mount only these routes. No production lifespan, credentials, network or shared database.
    from console import analysis_history as history
    from console.routes import creator_ai, creator_insights

    store = SimpleNamespace(creator_snapshot_get=lambda owner, sid: None)
    api = SimpleNamespace(_state={}, _store=lambda: store, _tenant_scope=lambda: ('sample', False),
                          _require_feature=lambda *args, **kwargs: None)
    monkeypatch.setattr(creator_insights, '_api', lambda: api)
    monkeypatch.setattr(history, '_conn', None)
    monkeypatch.setattr(history, '_db_path', str(tmp_path / 'history.db'))
    app = FastAPI()
    app.include_router(creator_ai.router)
    try:
        with TestClient(app, base_url='http://localhost') as c:
            yield c
    finally:
        history.close_db()


# ---------------------------------------------------------------- shape asserts
def _assert_report_shape(report: dict) -> None:
    for section in ("overview", "radar", "ces", "diagnosis", "topics",
                    "schedule", "forecast", "disclaimer"):
        assert section in report, f"missing section: {section}"

    radar = report["radar"]
    assert isinstance(radar, dict)
    assert isinstance(radar.get("dimensions"), list) and radar["dimensions"]
    for d in radar["dimensions"]:
        assert isinstance(d["score"], (int, float)) and 0.0 <= d["score"] <= 100.0
    assert isinstance(radar.get("overall"), (int, float))

    ces = report["ces"]
    assert isinstance(ces, dict)
    assert isinstance(ces.get("score"), (int, float))
    assert isinstance(ces.get("total_interactions"), int)
    assert isinstance(ces.get("parts"), dict)

    diag = report["diagnosis"]
    assert isinstance(diag.get("strengths"), list)
    assert isinstance(diag.get("weaknesses"), list)
    assert isinstance(diag.get("dimension_evidence"), dict)

    topics = report["topics"]
    assert isinstance(topics.get("clusters"), list)
    assert isinstance(topics.get("has_data"), bool)

    schedule = report["schedule"]
    assert isinstance(schedule.get("recommended_windows"), list)
    assert isinstance(schedule.get("has_data"), bool)

    forecast = report["forecast"]
    assert isinstance(forecast.get("ok"), bool)
    if forecast["ok"]:
        for series in ("engagement", "views"):
            assert forecast[series]["lower"] <= forecast[series]["predicted"] <= forecast[series]["upper"]

    overview = report["overview"]
    assert isinstance(overview.get("summary"), str) and overview["summary"]
    assert overview.get("summary_source") in ("template", "llm")


# ---------------------------------------------------------------- basic paths
def test_analyze_offline_report_shape(client):
    posts = [
        _post(1, 2, "美食探店：这家火锅店太绝了", likes=1000, comments=100, views=20000),
        _post(2, 26, "美食教程：三分钟早餐", likes=800, comments=80, views=15000),
        _post(3, 50, "火锅店隐藏吃法", likes=500, comments=50, views=10000),
        _post(4, 74, "旅行vlog：川西环线", likes=200, comments=20, views=5000),
        _post(5, 98, "旅行vlog：川西美食", likes=300, comments=30, views=6000),
    ]
    r = client.post("/api/creator/ai/analyze", json=_payload(posts))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["mode"] == "template" and body["analysis_id"] == body["report_id"]
    from console import analysis_history as history
    assert history.get_history('sample', body['analysis_id'])['report'] == body['report']
    _assert_report_shape(body["report"])
    assert body["report"]["overview"]["nickname"] == "测试博主"
    assert body["report"]["overview"]["summary_source"] == "template"


def test_analyze_empty_posts_degrades_gracefully(client):
    # 只有 profile、无作品：compute_radar 的 has_data 语义是
    # "有 profile 或有作品"，所以这里为 True；各维度应退化为低分而非报错。
    r = client.post("/api/creator/ai/analyze", json=_payload([]))
    assert r.status_code == 200, r.text
    report = r.json()["report"]
    assert isinstance(report["radar"]["dimensions"], list) and report["radar"]["dimensions"]
    for d in report["radar"]["dimensions"]:
        assert 0.0 <= d["score"] <= 100.0
    assert report["forecast"]["ok"] is False
    # profile 存在时 has_data=True，模板走正常分支而非"无数据"分支，
    # 只断言 summary 非空即可。
    assert isinstance(report["overview"]["summary"], str) and report["overview"]["summary"]
    assert report["overview"]["summary_source"] == "template"


def test_analyze_missing_fields_tolerance(client):
    junk = [
        {"title": "只有标题"},
        {"likes": "not-a-number", "comments": None, "created_at": "garbage"},
        "not-a-dict",
        None,
        _post(9, 5, "正常作品", likes=200, views=8000),
    ]
    r = client.post("/api/creator/ai/analyze", json=_payload(junk))
    assert r.status_code == 200, r.text
    _assert_report_shape(r.json()["report"])


# ---------------------------------------------------------------- use_llm branches
class _FakeRouter:
    """离线假 LLM 路由：chat() 返回可控行为，绝不联网。"""

    def __init__(self, behavior="ok"):
        self.behavior = behavior
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        if self.behavior == "error":
            raise RuntimeError("simulated llm failure")
        if self.behavior == "empty":
            return {"content": ""}
        return {"content": "【模拟LLM】该博主数据表现良好。"}


def test_analyze_use_llm_success(client, monkeypatch):
    from console.routes import creator_insights
    fake = _FakeRouter("ok")
    monkeypatch.setitem(creator_insights._api()._state, "llm_router", fake)
    r = client.post("/api/creator/ai/analyze",
                    json={**_payload([_post(1, 3, "作品A", likes=100, views=2000)]),
                          "use_llm": True})
    assert r.status_code == 200, r.text
    report = r.json()["report"]
    assert fake.calls == 1
    assert r.json()["mode"] == "llm" and r.json()["analysis_id"]
    assert report["overview"]["summary_source"] == "llm"
    assert "模拟LLM" in report["overview"]["summary"]


def test_analyze_use_llm_failure_falls_back(client, monkeypatch):
    from console.routes import creator_insights
    fake = _FakeRouter("error")
    monkeypatch.setitem(creator_insights._api()._state, "llm_router", fake)
    r = client.post("/api/creator/ai/analyze",
                    json={**_payload([_post(1, 3, "作品A", likes=100, views=2000)]),
                          "use_llm": True})
    assert r.status_code == 200, r.text  # LLM 失败必须回退模板而非 5xx
    report = r.json()["report"]
    assert r.json()["mode"] == "fallback" and r.json()["analysis_id"]
    assert report["overview"]["summary_source"] == "template"


def test_analyze_use_llm_empty_content_falls_back(client, monkeypatch):
    from console.routes import creator_insights
    fake = _FakeRouter("empty")
    monkeypatch.setitem(creator_insights._api()._state, "llm_router", fake)
    r = client.post("/api/creator/ai/analyze",
                    json={**_payload([_post(1, 3, "作品A", likes=100, views=2000)]),
                          "use_llm": True})
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "fallback" and r.json()["analysis_id"]
    assert r.json()["report"]["overview"]["summary_source"] == "template"


def test_analyze_use_llm_unconfigured_falls_back(client, monkeypatch):
    from console.routes import creator_insights
    monkeypatch.setitem(creator_insights._api()._state, "llm_router", None)
    r = client.post("/api/creator/ai/analyze",
                    json={**_payload([_post(1, 3, "作品A", likes=100, views=2000)]),
                          "use_llm": True})
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "fallback" and r.json()["analysis_id"]
    assert r.json()["report"]["overview"]["summary_source"] == "template"


def test_judge_missing_snapshot(client):
    response = client.post('/api/creator/ai/judge', json={'snapshot_id': 'cs_missing', 'use_llm': False})
    assert response.status_code == 404


def test_snapshot_cannot_be_combined_with_untrusted_input(client):
    response = client.post('/api/creator/ai/analyze', json={'snapshot_id': 'cs_missing', 'posts': []})
    assert response.status_code == 422


def test_analyze_validation_errors(client):
    r = client.post("/api/creator/ai/analyze", json={"snapshot_id": "snap_1"})
    assert r.status_code == 404
    r = client.post("/api/creator/ai/analyze", json={})
    assert r.status_code == 422
    r = client.post("/api/creator/ai/analyze",
                    json={"profile": PROFILE, "posts": [], "window_days": 9999})
    assert r.status_code == 422
