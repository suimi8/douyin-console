# -*- coding: utf-8 -*-
"""第二波（W2-A）多租户异步发布状态机、心跳租约、守护巡检与路由单元测试。"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from console import auth as auth_mod
from console import events as events_mod
from console import publish_handoff as hoff_mod
from console import publish_jobs as pj_mod
from console.routes.publish_jobs import router as publish_jobs_router


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "publish_jobs_test.db"
    monkeypatch.setenv("DY_CONSOLE_DB", str(db_file))
    hoff_mod.clear_all_handoffs()
    yield db_file
    hoff_mod.clear_all_handoffs()


def _make_client(actor: Optional[Dict[str, Any]] = None) -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_actor(request, call_next):
        token = auth_mod.current_user_var.set(actor)
        try:
            return await call_next(request)
        finally:
            auth_mod.current_user_var.reset(token)

    app.include_router(publish_jobs_router)
    return TestClient(app)


def test_cas_state_transitions_and_illegal_guards(isolated_db: Path):
    res = pj_mod.create_publish_batch(
        owner_id="u_alice",
        title="双平台首发",
        jobs_spec=[{"platform": "dy", "account_id": "acc_dy_1", "payload": {"title": "测试视频"}}],
    )
    assert res["ok"] is True and res["deduped"] is False and res["created_count"] == 1
    job_id = res["jobs"][0]["job_id"]
    assert res["jobs"][0]["platform"] == "douyin"
    assert res["jobs"][0]["state"] == "planned"

    # 非法状态名与跨步跳跃拦截
    with pytest.raises(ValueError):
        pj_mod.transition_job_state(job_id, "u_alice", "nonexistent_state")
    with pytest.raises(pj_mod.JobStateConflictError):
        pj_mod.transition_job_state(job_id, "u_alice", "published", expected_from="planned")
    with pytest.raises(pj_mod.JobStateConflictError):
        pj_mod.transition_job_state(job_id, "u_alice", "preflight_ok", expected_from="queued")
    with pytest.raises(pj_mod.JobPermissionError):
        pj_mod.transition_job_state(job_id, "u_bob", "preflight_ok", expected_from="planned")

    # 完整流转路径：planned -> preflight_ok -> queued -> running -> awaiting_user -> submitting -> verifying -> published
    chain = ["preflight_ok", "queued", "running", "awaiting_user", "submitting", "verifying", "published"]
    prev = "planned"
    for nxt in chain:
        updated = pj_mod.transition_job_state(job_id, "u_alice", nxt, expected_from=prev)
        assert updated["state"] == nxt
        prev = nxt

    # 终态禁止再迁移
    with pytest.raises(pj_mod.JobStateConflictError):
        pj_mod.transition_job_state(job_id, "u_alice", "cancelled")

    detail = pj_mod.get_publish_job_detail(job_id, "u_alice", is_admin=False)
    assert detail is not None
    assert [e["to_state"] for e in detail["events"]] == ["planned", *chain]


def test_idempotency_dedup_and_force_and_retry_after_cancel(isolated_db: Path):
    spec1 = [{"platform": "xhs", "account_id": "acc_xhs_1", "payload": {"b": "2 ", "a": " 1"}}]
    spec2 = [{"platform": "xiaohongshu", "account_id": "acc_xhs_1", "payload": {"a": "1", "b": "2"}}]
    r1 = pj_mod.create_publish_batch("u_alice", "批次1", spec1)
    r2 = pj_mod.create_publish_batch("u_alice", "批次1重复", spec2)
    assert r1["deduped"] is False and r2["deduped"] is True
    assert r2["jobs"][0]["job_id"] == r1["jobs"][0]["job_id"]
    assert r2["jobs"][0]["deduped"] is True

    # force=True 强制新建不同 job_id，不触发 UNIQUE 冲突
    r3 = pj_mod.create_publish_batch("u_alice", "批次1强发", spec2, force=True)
    assert r3["deduped"] is False and r3["created_count"] == 1
    assert r3["jobs"][0]["job_id"] != r1["jobs"][0]["job_id"]

    # 原任务取消后，再次正常提交（force=False）允许重新建单
    pj_mod.transition_job_state(r1["jobs"][0]["job_id"], "u_alice", "cancelled")
    r4 = pj_mod.create_publish_batch("u_alice", "取消后重发", spec2, force=False)
    assert r4["deduped"] is False and r4["jobs"][0]["job_id"] != r1["jobs"][0]["job_id"]


def test_lease_acquire_renew_and_loss_guard(isolated_db: Path):
    created = pj_mod.create_publish_batch(
        "u_alice", "租约测试", [{"platform": "douyin", "account_id": "acc1", "payload": {"t": "lease"}}]
    )
    jid = created["jobs"][0]["job_id"]
    t0 = 1_700_000_000.0

    a1 = pj_mod.acquire_job_lease(jid, "worker-A", ttl_s=60.0, now=t0)
    assert a1["ok"] is True and a1["acquired"] is True and a1["attempt"] == 1
    assert pj_mod.check_job_lease(jid, "worker-A", now=t0 + 30.0) is True
    assert pj_mod.check_job_lease(jid, "worker-B", now=t0 + 30.0) is False

    # 其他 worker 在租期内被拒绝
    blocked = pj_mod.acquire_job_lease(jid, "worker-B", ttl_s=60.0, now=t0 + 30.0)
    assert blocked["ok"] is False and blocked["reason"] == "lease_held"

    # 有效续约成功
    rn = pj_mod.renew_job_lease(jid, "worker-A", ttl_s=60.0, now=t0 + 50.0)
    assert rn["ok"] is True and rn["lease_until"] == pytest.approx(t0 + 110.0)

    # 过期后失租检测 False，续约失败，允许 worker-B 接管
    assert pj_mod.check_job_lease(jid, "worker-A", now=t0 + 115.0) is False
    lost = pj_mod.renew_job_lease(jid, "worker-A", ttl_s=60.0, now=t0 + 115.0)
    assert lost["ok"] is False and lost["reason"] == "lease_lost"

    a2 = pj_mod.acquire_job_lease(jid, "worker-B", ttl_s=60.0, now=t0 + 115.0)
    assert a2["ok"] is True and a2["attempt"] == 2
    assert pj_mod.check_job_lease(jid, "worker-A", now=t0 + 120.0) is False
    assert pj_mod.check_job_lease(jid, "worker-B", now=t0 + 120.0) is True


def test_reconcile_orphaned_jobs_never_blind_republish(isolated_db: Path):
    batch = pj_mod.create_publish_batch(
        "u_alice",
        "孤儿巡检",
        [
            {"platform": "douyin", "account_id": "a1", "payload": {"n": 1}},
            {"platform": "xiaohongshu", "account_id": "a2", "payload": {"n": 2}},
            {"platform": "bilibili", "account_id": "a3", "payload": {"n": 3}},
        ],
    )
    j_sub, j_run_ev, j_alive = [j["job_id"] for j in batch["jobs"]]
    t0 = 1_700_100_000.0

    for jid in (j_sub, j_run_ev, j_alive):
        pj_mod.transition_job_state(jid, "u_alice", "queued")
        pj_mod.transition_job_state(jid, "u_alice", "running")
        pj_mod.acquire_job_lease(jid, "w1", ttl_s=30.0, now=t0)

    # j_sub 正在 submitting 且失租 -> 必须迁至 verifying，绝不重发
    pj_mod.transition_job_state(j_sub, "u_alice", "submitting")
    # j_run_ev 在 running 已填表截屏留证且无提交凭证 -> 降级 awaiting_user
    pj_mod.transition_job_state(j_run_ev, "u_alice", "awaiting_user", updates={"evidence_screenshot": "/tmp/form.png"})
    pj_mod.transition_job_state(j_run_ev, "u_alice", "running")
    # j_alive 续租保持活跃 -> 不应被误对账
    pj_mod.renew_job_lease(j_alive, "w1", ttl_s=300.0, now=t0 + 10.0)

    rec = pj_mod.reconcile_orphaned_jobs(now=t0 + 60.0)
    assert rec["ok"] is True and rec["reconciled_count"] == 2
    d_sub = pj_mod.get_publish_job_detail(j_sub, "u_alice")
    d_run = pj_mod.get_publish_job_detail(j_run_ev, "u_alice")
    d_alive = pj_mod.get_publish_job_detail(j_alive, "u_alice")
    assert d_sub is not None and d_sub["state"] == "verifying" and d_sub["lease_owner"] == ""
    assert any(e["stage"] == "orphan_reconciled" for e in d_sub["events"])
    assert d_run is not None and d_run["state"] == "awaiting_user"
    assert any(e["stage"] == "orphan_reconciled" for e in d_run["events"])
    assert d_alive is not None and d_alive["state"] == "running" and d_alive["lease_owner"] == "w1"


def test_remote_verification_schedule_drift_alert_and_safe_emit(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    emitted: List[Dict[str, Any]] = []
    monkeypatch.setattr(events_mod, "emit", lambda name, payload=None, **kw: emitted.append({"name": name, "payload": payload}) or 1)

    b = pj_mod.create_publish_batch(
        "u_alice",
        "定时发布",
        [
            {"platform": "douyin", "account_id": "acc1", "scheduled_at": "2026-12-20T18:00:00+08:00", "payload": {"id": 1}},
            {"platform": "xiaohongshu", "account_id": "acc2", "scheduled_at": "2026-12-20T18:00:00+08:00", "payload": {"id": 2}},
        ],
    )
    j_ok, j_drift = b["jobs"][0]["job_id"], b["jobs"][1]["job_id"]

    # 偏差 30s <= 60s：不触发漂移告警
    v_ok = pj_mod.record_remote_verification(
        j_ok,
        "u_alice",
        remote_id="rm_1",
        remote_url="https://douyin.example/1",
        remote_scheduled_at="2026-12-20T18:00:30+08:00",
    )
    assert v_ok["drift_seconds"] == 30 and v_ok["drift_alert"] is False
    assert v_ok["job"]["state"] == "scheduled"
    assert len(emitted) == 0

    # 偏差 185s > 60s：写 drift_seconds、记 schedule_drift 审计事件并触发 emit 告警
    v_dr = pj_mod.record_remote_verification(
        j_drift,
        "u_alice",
        remote_id="rm_2",
        remote_scheduled_at="2026-12-20T18:03:05+08:00",
    )
    assert v_dr["drift_seconds"] == 185 and v_dr["drift_alert"] is True
    assert v_dr["job"]["drift_seconds"] == 185
    assert len(emitted) == 1 and emitted[0]["name"] == "publish.schedule_drift"
    assert emitted[0]["payload"]["drift_seconds"] == 185
    detail = pj_mod.get_publish_job_detail(j_drift, "u_alice")
    assert detail is not None and any(e["stage"] == "schedule_drift" for e in detail["events"])

    # emit 抛异常时安全降级不阻断状态持久化
    def _boom(*_a: Any, **_kw: Any) -> int:
        raise RuntimeError("bus broken")

    monkeypatch.setattr(events_mod, "emit", _boom)
    v_deg = pj_mod.record_remote_verification(
        j_drift,
        "u_alice",
        remote_scheduled_at="2026-12-20T17:55:00+08:00",
    )
    assert v_deg["ok"] is True and v_deg["drift_seconds"] == 300 and v_deg["drift_alert"] is True


def test_list_evening_preflight_candidates(isolated_db: Path):
    base_dt = datetime(2026, 12, 20, 20, 0, 0, tzinfo=pj_mod.TZ_CN)
    base_ts = base_dt.timestamp()
    in_3h = (base_dt + timedelta(hours=3)).isoformat()
    in_10h = (base_dt + timedelta(hours=10)).isoformat()
    in_30h = (base_dt + timedelta(hours=30)).isoformat()
    past_1h = (base_dt - timedelta(hours=1)).isoformat()

    b = pj_mod.create_publish_batch(
        "u_alice",
        "前夜巡检",
        [
            {"platform": "douyin", "account_id": "dy_1", "scheduled_at": in_10h, "payload": {"k": 1}},
            {"platform": "douyin", "account_id": "dy_1", "scheduled_at": in_3h, "payload": {"k": 2}},
            {"platform": "xiaohongshu", "account_id": "xhs_1", "scheduled_at": in_30h, "payload": {"k": 3}},
            {"platform": "bilibili", "account_id": "bili_1", "scheduled_at": past_1h, "payload": {"k": 4}},
            {"platform": "kuaishou", "account_id": "ks_1", "scheduled_at": in_3h, "payload": {"k": 5}},
        ],
    )
    # 取消快手作业，不应出现在前夜体检候选
    pj_mod.transition_job_state(b["jobs"][4]["job_id"], "u_alice", "cancelled")

    cands = pj_mod.list_evening_preflight_candidates(owner_id="u_alice", horizon_hours=24, now=base_ts)
    assert len(cands) == 1
    assert cands[0]["owner_id"] == "u_alice"
    assert cands[0]["platform"] == "douyin"
    assert cands[0]["account_id"] == "dy_1"
    assert cands[0]["job_count"] == 2
    assert cands[0]["earliest_scheduled_at"] == in_3h


def test_routes_fail_closed_401(isolated_db: Path):
    anon = _make_client(None)
    assert anon.post("/api/publish/jobs", json={"platform": "douyin", "account_id": "a1"}).status_code == 401
    assert anon.get("/api/publish/jobs").status_code == 401
    assert anon.get("/api/publish/jobs/pjob_missing").status_code == 401
    assert anon.post("/api/publish/jobs/pjob_missing/confirm").status_code == 401
    assert anon.post("/api/publish/jobs/pjob_missing/cancel").status_code == 401
    assert anon.post("/api/publish/jobs/reconcile").status_code == 401
    assert anon.get("/api/publish/handoffs").status_code == 401
    assert anon.post("/api/publish/handoffs/hoff_missing/close").status_code == 401


def test_routes_tenant_and_platform_isolation(isolated_db: Path):
    c_alice = _make_client({"id": "u_alice", "role": "user"})
    c_bob = _make_client({"id": "u_bob", "role": "user"})
    c_admin = _make_client({"id": "u_admin", "role": "admin"})

    # Alice 创建双平台批次（返回 202）
    r_create = c_alice.post(
        "/api/publish/jobs",
        json={
            "title": "跨平台测试",
            "jobs": [
                {"platform": "douyin", "account_id": "a_dy", "payload": {"title": "抖音视频"}},
                {"platform": "xiaohongshu", "account_id": "a_xhs", "payload": {"title": "小红书图文"}},
            ],
        },
    )
    assert r_create.status_code == 202
    body = r_create.json()
    assert body["ok"] is True and body["deduped"] is False and len(body["jobs"]) == 2
    dy_job_id = body["jobs"][0]["job_id"]
    xhs_job_id = body["jobs"][1]["job_id"]

    # Bob 创建抖音作业
    r_bob = c_bob.post(
        "/api/publish/jobs",
        json={"platform": "douyin", "account_id": "b_dy", "payload": {"title": "Bob 抖音"}},
    )
    assert r_bob.status_code == 202
    bob_job_id = r_bob.json()["jobs"][0]["job_id"]

    # 平台隔离（红线 1）：Alice 仅看 douyin 时绝不出现 xiaohongshu
    dy_list = c_alice.get("/api/publish/jobs?platform=douyin").json()
    assert dy_list["platform"] == "douyin" and dy_list["count"] == 1
    assert dy_list["jobs"][0]["job_id"] == dy_job_id
    xhs_list = c_alice.get("/api/publish/jobs?platform=xhs").json()
    assert xhs_list["platform"] == "xiaohongshu" and xhs_list["count"] == 1
    assert xhs_list["jobs"][0]["job_id"] == xhs_job_id

    # 租户隔离：Bob 不能读/确认/取消 Alice 的作业
    assert c_bob.get(f"/api/publish/jobs/{dy_job_id}").status_code == 404
    assert c_bob.post(f"/api/publish/jobs/{dy_job_id}/confirm").status_code == 404
    assert c_bob.post(f"/api/publish/jobs/{dy_job_id}/cancel").status_code == 404
    assert len(c_bob.get("/api/publish/jobs").json()["jobs"]) == 1
    assert c_bob.get("/api/publish/jobs").json()["jobs"][0]["job_id"] == bob_job_id

    # 管理员可见全部租户，但指定 platform 时仍严格执行平台隔离
    assert c_admin.get("/api/publish/jobs?platform=all").json()["count"] == 3
    admin_xhs = c_admin.get("/api/publish/jobs?platform=xiaohongshu").json()
    assert admin_xhs["count"] == 1 and admin_xhs["jobs"][0]["job_id"] == xhs_job_id


def test_routes_confirm_cancel_reconcile_and_handoffs(isolated_db: Path):
    c_alice = _make_client({"id": "u_alice", "role": "user"})
    c_bob = _make_client({"id": "u_bob", "role": "user"})

    # 登记分属不同平台与租户的人工接管会话
    closed_flags: List[str] = []
    h_dy = hoff_mod.register_handoff(
        owner_id="u_alice",
        platform="douyin",
        account_id="a_dy",
        reason="safe_mode",
        close_cb=lambda: closed_flags.append("alice_dy"),
    )
    h_xhs = hoff_mod.register_handoff(
        owner_id="u_alice",
        platform="xiaohongshu",
        account_id="a_xhs",
        reason="need_verify",
        close_cb=lambda: closed_flags.append("alice_xhs"),
    )
    h_bob = hoff_mod.register_handoff(
        owner_id="u_bob",
        platform="douyin",
        account_id="b_dy",
        reason="safe_mode",
    )

    # handoffs 平台+租户严格隔离
    r_h_dy = c_alice.get("/api/publish/handoffs?platform=douyin")
    assert r_h_dy.status_code == 200 and r_h_dy.json()["count"] == 1
    assert r_h_dy.json()["handoffs"][0]["handoff_id"] == h_dy["handoff_id"]
    assert c_bob.post(f"/api/publish/handoffs/{h_dy['handoff_id']}/close").status_code == 404
    assert c_alice.post(f"/api/publish/handoffs/{h_xhs['handoff_id']}/close?platform=douyin").status_code == 404
    assert c_alice.post(f"/api/publish/handoffs/{h_xhs['handoff_id']}/close?platform=xhs").status_code == 200
    assert "alice_xhs" in closed_flags

    # 创建两条作业：一条走 awaiting_user -> confirm -> published，一条走 cancel
    resp = c_alice.post(
        "/api/publish/jobs",
        json={
            "jobs": [
                {"platform": "douyin", "account_id": "a_dy", "payload": {"k": "confirm_me"}},
                {"platform": "xiaohongshu", "account_id": "a_xhs", "payload": {"k": "cancel_me"}},
            ]
        },
    )
    j1, j2 = resp.json()["jobs"][0]["job_id"], resp.json()["jobs"][1]["job_id"]
    # 非 awaiting_user 状态调用 confirm 返回 409
    assert c_alice.post(f"/api/publish/jobs/{j1}/confirm").status_code == 409

    pj_mod.transition_job_state(j1, "u_alice", "queued")
    pj_mod.transition_job_state(j1, "u_alice", "running")
    pj_mod.transition_job_state(j1, "u_alice", "awaiting_user", updates={"handoff_id": h_dy["handoff_id"]})
    r_conf = c_alice.post(
        f"/api/publish/jobs/{j1}/confirm",
        json={"target_state": "published", "remote_id": "aweme_999", "note": "人工已点发布"},
    )
    assert r_conf.status_code == 200 and r_conf.json()["job"]["state"] == "published"
    assert "alice_dy" in closed_flags

    # 终态取消返回 409；未终态取消成功
    assert c_alice.post(f"/api/publish/jobs/{j1}/cancel").status_code == 409
    r_can = c_alice.post(f"/api/publish/jobs/{j2}/cancel", json={"reason": "撤回重做"})
    assert r_can.status_code == 200 and r_can.json()["job"]["state"] == "cancelled"

    # 手动触发 reconcile 仅对账当前租户的过期孤儿作业
    r_b = c_bob.post("/api/publish/jobs", json={"platform": "douyin", "account_id": "b_dy", "payload": {"k": "orphan"}})
    jb = r_b.json()["jobs"][0]["job_id"]
    pj_mod.transition_job_state(jb, "u_bob", "queued")
    pj_mod.transition_job_state(jb, "u_bob", "running")
    pj_mod.transition_job_state(jb, "u_bob", "submitting")
    pj_mod.acquire_job_lease(jb, "wb", ttl_s=1.0, now=time.time() - 100.0)

    # Alice 手动 reconcile 不得碰 Bob 的作业
    assert c_alice.post("/api/publish/jobs/reconcile").json()["reconciled_count"] == 0
    rec_bob = c_bob.post("/api/publish/jobs/reconcile").json()
    assert rec_bob["reconciled_count"] == 1 and rec_bob["items"][0]["job_id"] == jb
    assert c_bob.get(f"/api/publish/jobs/{jb}").json()["job"]["state"] == "verifying"
    assert h_bob["handoff_id"]
