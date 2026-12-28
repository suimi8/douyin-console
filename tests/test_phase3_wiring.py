# -*- coding: utf-8 -*-
"""Phase 3 接线验收测试：Scoped PAT 中间件、publish_jobs 周期守护巡检与 L1 /api/overview。"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from console import api as api_mod
from console import publish_handoff as hoff_mod
from console import publish_jobs as pj_mod
from console import user_auth as ua_mod


@dataclass
class _FakeAccount:
    account_id: str
    label: str
    owner_id: str
    platform: str = "douyin"
    enabled: bool = True
    last_used: Optional[float] = None
    profile: Dict[str, Any] = field(default_factory=dict)


class _FakeAccountStore:
    def __init__(self, accounts: List[_FakeAccount]):
        self._accounts = list(accounts)

    def list(self, owner_id: Optional[str] = None, is_admin: bool = False) -> List[_FakeAccount]:
        if is_admin:
            return list(self._accounts)
        oid = str(owner_id or "").strip()
        if not oid:
            return []
        return [a for a in self._accounts if a.owner_id == oid]

    def get(self, account_id: str) -> _FakeAccount:
        for a in self._accounts:
            if a.account_id == account_id:
                return a
        raise KeyError(account_id)


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "phase3_wiring.db"
    monkeypatch.setenv("DY_CONSOLE_DB", str(db_file))
    monkeypatch.setenv("DY_ADMIN_INITIAL_PASSWORD", "Phase3Strong!2026")
    monkeypatch.delenv("DY_CONSOLE_AUTH", raising=False)
    monkeypatch.setattr(ua_mod, "DB_PATH", db_file)
    monkeypatch.setattr(ua_mod, "INITIAL_PASSWORD_FILE", tmp_path / "admin_pwd.txt")
    ua_mod.init_user_db()
    hoff_mod.clear_all_handoffs()
    yield db_file
    hoff_mod.clear_all_handoffs()


def test_scoped_pat_auth_scope_enforcement_revocation_and_tenant(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = ua_mod.create_user("p3_alice", "AlicePass!2026")
    bob = ua_mod.create_user("p3_bob", "BobPass!2026")
    admin_user = ua_mod.get_user_by_username("admin")
    assert admin_user is not None

    fake_store = _FakeAccountStore([
        _FakeAccount("acc_a_dy", "Alice 抖音", alice["id"], "douyin"),
        _FakeAccount("acc_b_dy", "Bob 抖音", bob["id"], "douyin"),
    ])
    monkeypatch.setattr(api_mod, "store", lambda: fake_store)
    pj_mod.create_publish_batch(
        alice["id"], "Alice 任务",
        [{"platform": "douyin", "account_id": "acc_a_dy", "payload": {"title": "Alice 视频"}}],
    )
    pj_mod.create_publish_batch(
        bob["id"], "Bob 任务",
        [{"platform": "douyin", "account_id": "acc_b_dy", "payload": {"title": "Bob 视频"}}],
    )

    ro_pat = ua_mod.create_pat(alice["id"], "alice-ro", ["read:insights"], expires_days=7)
    plan_pat = ua_mod.create_pat(alice["id"], "alice-plan", ["publish:plan"], expires_days=7)
    admin_ro_pat = ua_mod.create_pat(admin_user["id"], "admin-ro", ["read:insights"], expires_days=7)

    client = TestClient(api_mod.app, raise_server_exceptions=False)
    ro_hdr = {"Authorization": f"Bearer {ro_pat['token']}"}

    # 1) 合法只读 PAT 访问读接口 200，且严格按 owner_id 隔离并设置 request.state.user
    r_me = client.get("/api/auth/me", headers=ro_hdr)
    assert r_me.status_code == 200
    assert r_me.json()["user"]["id"] == alice["id"]

    r_jobs = client.get("/api/publish/jobs", headers=ro_hdr)
    assert r_jobs.status_code == 200
    body_jobs = r_jobs.json()
    assert body_jobs["count"] == 1
    assert all(j["owner_id"] == alice["id"] for j in body_jobs["jobs"])

    r_ov = client.get("/api/overview?platform=douyin", headers=ro_hdr)
    assert r_ov.status_code == 200
    assert [a["account_id"] for a in r_ov.json()["accounts"]] == ["acc_a_dy"]

    # 2) 只读 PAT 访问未授权写接口 / 管理员接口 / PAT 管理接口 -> 403
    r_w_job = client.post(
        "/api/publish/jobs",
        headers=ro_hdr,
        json={"platform": "douyin", "account_id": "acc_a_dy", "payload": {"title": "blocked"}},
    )
    assert r_w_job.status_code == 403
    assert r_w_job.json()["code"] == "PAT_SCOPE_DENIED"

    r_w_compile = client.post("/api/manifest/compile", headers=ro_hdr, json={"title": "test", "body": "b"})
    assert r_w_compile.status_code == 403
    assert r_w_compile.json()["code"] == "PAT_SCOPE_DENIED"

    for admin_ep in ("/api/admin/users", "/api/settings", "/api/auth/pats"):
        r_adm = client.get(admin_ep, headers=ro_hdr)
        assert r_adm.status_code == 403, f"expected 403 for {admin_ep}, got {r_adm.status_code}"
        assert r_adm.json()["code"] == "PAT_ENDPOINT_FORBIDDEN"
        # 即便是管理员签发的 PAT 也绝不允许绕过 PAT 禁止边界访问管理接口
        r_adm2 = client.get(admin_ep, headers={"Authorization": f"Bearer {admin_ro_pat['token']}"})
        assert r_adm2.status_code == 403

    # 3) publish:plan PAT 可调用 /api/manifest/compile，但仍被拦截于 publish:submit 接口
    plan_hdr = {"Authorization": f"Bearer {plan_pat['token']}"}
    r_ok_plan = client.post(
        "/api/manifest/compile",
        headers=plan_hdr,
        json={"title": "合法标题", "body": "测试正文内容", "platforms": ["douyin"]},
    )
    assert r_ok_plan.status_code == 200
    assert client.post(
        "/api/publish/jobs", headers=plan_hdr,
        json={"platform": "douyin", "account_id": "acc_a_dy", "payload": {"title": "no-submit"}},
    ).status_code == 403

    # 4) 伪造 / 已撤销 PAT 返回 401
    assert client.get("/api/overview", headers={"Authorization": "Bearer pat.fake_id.invalid_secret"}).status_code == 401
    assert ua_mod.revoke_pat(alice["id"], ro_pat["token_id"]) is True
    assert client.get("/api/overview", headers=ro_hdr).status_code == 401


def test_publish_jobs_guardian_tick_reconcile_fault_tolerance_and_cancel(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch = pj_mod.create_publish_batch(
        "u_guard",
        "孤儿巡检测试",
        [
            {"platform": "douyin", "account_id": "acc_g1", "payload": {"title": "失租提交"}},
            {
                "platform": "xiaohongshu",
                "account_id": "acc_g2",
                "scheduled_at": (datetime.now(timezone(timedelta(hours=8))) + timedelta(hours=4)).isoformat(),
                "payload": {"title": "未来定时"},
            },
        ],
    )
    orphan_id = batch["jobs"][0]["job_id"]
    pj_mod.transition_job_state(orphan_id, "u_guard", "queued")
    pj_mod.transition_job_state(orphan_id, "u_guard", "running")
    pj_mod.acquire_job_lease(orphan_id, "w-dead", ttl_s=10.0, now=time.time() - 120.0)
    pj_mod.transition_job_state(orphan_id, "u_guard", "submitting")

    # 登记一个立刻超时的 handoff 会话，验证 tick 一并回收
    hoff_mod.register_handoff(
        owner_id="u_guard", platform="douyin", account_id="acc_g1", ttl_s=0.01
    )
    time.sleep(0.03)

    res = asyncio.run(api_mod._run_publish_jobs_tick())
    assert res["ok"] is True
    assert res["reconciled_count"] == 1
    assert res["expired_handoffs"] >= 1
    assert res["upcoming_preflight_count"] >= 1
    detail = pj_mod.get_publish_job_detail(orphan_id, "u_guard")
    assert detail is not None and detail["state"] == "verifying"

    # 单次异常绝不崩溃，循环可继续运行并在取消时优雅退出
    calls = {"n": 0}

    def _flaky_reconcile(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated sqlite lock")
        return {"ok": True, "reconciled_count": 0, "items": []}

    monkeypatch.setattr(pj_mod, "reconcile_orphaned_jobs", _flaky_reconcile)
    monkeypatch.setenv("PUBLISH_JOBS_TICK_SEC", "0.05")

    async def _exercise_loop() -> None:
        task = asyncio.create_task(api_mod._publish_jobs_guardian_loop())
        await asyncio.sleep(0.18)
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_exercise_loop())
    assert calls["n"] >= 2


def test_overview_auth_platform_isolation_and_tenant_isolation(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = ua_mod.create_user("ov_alice", "AlicePass!2026")
    bob = ua_mod.create_user("ov_bob", "BobPass!2026")
    alice_tok = ua_mod.create_user_token(alice["id"])
    bob_tok = ua_mod.create_user_token(bob["id"])

    fake_store = _FakeAccountStore([
        _FakeAccount("a_dy_1", "Alice 抖音号", alice["id"], "douyin"),
        _FakeAccount("a_xhs_1", "Alice 小红书号", alice["id"], "xiaohongshu"),
        _FakeAccount("a_wx_1", "Alice 视频号", alice["id"], "channels"),
        _FakeAccount("b_dy_1", "Bob 抖音号", bob["id"], "douyin"),
    ])
    monkeypatch.setattr(api_mod, "store", lambda: fake_store)

    pj_mod.create_publish_batch(
        alice["id"], "Alice 多平台",
        [
            {"platform": "douyin", "account_id": "a_dy_1", "payload": {"title": "抖音首发"}},
            {"platform": "xiaohongshu", "account_id": "a_xhs_1", "payload": {"title": "小红书笔记"}},
        ],
    )
    pj_mod.create_publish_batch(
        bob["id"], "Bob 抖音",
        [{"platform": "douyin", "account_id": "b_dy_1", "payload": {"title": "Bob 独享"}}],
    )
    hoff_mod.register_handoff(owner_id=alice["id"], platform="douyin", account_id="a_dy_1", detail="dy风控")
    hoff_mod.register_handoff(owner_id=alice["id"], platform="xiaohongshu", account_id="a_xhs_1", detail="xhs风控")
    hoff_mod.register_handoff(owner_id=bob["id"], platform="douyin", account_id="b_dy_1", detail="bob风控")

    client = TestClient(api_mod.app, raise_server_exceptions=False)

    # 1) 未登录 401；非法 platform 400
    assert client.get("/api/overview").status_code == 401
    alice_hdr = {"Authorization": f"Bearer {alice_tok}"}
    bob_hdr = {"Authorization": f"Bearer {bob_tok}"}
    assert client.get("/api/overview?platform=invalid_plat", headers=alice_hdr).status_code == 400

    # 2) platform=douyin / dy 严格单平台隔离，绝不含其他平台任何键或信息
    r_dy = client.get("/api/overview?platform=dy", headers=alice_hdr)
    assert r_dy.status_code == 200
    d_dy = r_dy.json()
    assert d_dy["platform"] == "douyin"
    assert list(d_dy["platforms"].keys()) == ["douyin"]
    assert [a["account_id"] for a in d_dy["accounts"]] == ["a_dy_1"]
    assert len(d_dy["publish_jobs"]) == 1 and d_dy["publish_jobs"][0]["platform"] == "douyin"
    assert len(d_dy["pending_handoffs"]) == 1 and d_dy["pending_handoffs"][0]["platform"] == "douyin"
    raw_dy = json.dumps(d_dy, ensure_ascii=False)
    for forbidden in ("xiaohongshu", "bilibili", "kuaishou", "wechat_channels", "小红书", "b_dy_1"):
        assert forbidden not in raw_dy

    # 3) platform=xiaohongshu / xhs 严格隔离，绝不含 douyin
    r_xhs = client.get("/api/overview?platform=xhs", headers=alice_hdr)
    assert r_xhs.status_code == 200
    d_xhs = r_xhs.json()
    assert d_xhs["platform"] == "xiaohongshu"
    assert list(d_xhs["platforms"].keys()) == ["xiaohongshu"]
    assert [a["account_id"] for a in d_xhs["accounts"]] == ["a_xhs_1"]
    raw_xhs = json.dumps(d_xhs, ensure_ascii=False)
    for forbidden in ("douyin", "bilibili", "kuaishou", "wechat_channels", "抖音", "a_dy_1"):
        assert forbidden not in raw_xhs

    # 4) channels / wx 别名归一化为 wechat_channels
    r_wx = client.get("/api/overview?platform=channels", headers=alice_hdr)
    assert r_wx.status_code == 200
    assert r_wx.json()["platform"] == "wechat_channels"
    assert [a["account_id"] for a in r_wx.json()["accounts"]] == ["a_wx_1"]

    # 5) platform=all 全平台聚合 + 跨租户严格隔离
    r_all_a = client.get("/api/overview?platform=all", headers=alice_hdr)
    assert r_all_a.status_code == 200
    d_all_a = r_all_a.json()
    assert d_all_a["summary"]["accounts_total"] == 3
    assert d_all_a["summary"]["publish_jobs_total"] == 2
    assert d_all_a["summary"]["pending_handoffs_total"] == 2
    assert set(d_all_a["platforms"].keys()) >= {"douyin", "xiaohongshu", "bilibili", "kuaishou", "wechat_channels"}
    assert "b_dy_1" not in json.dumps(d_all_a, ensure_ascii=False)

    r_all_b = client.get("/api/overview?platform=all", headers=bob_hdr)
    assert r_all_b.status_code == 200
    d_all_b = r_all_b.json()
    assert d_all_b["summary"]["accounts_total"] == 1
    assert [a["account_id"] for a in d_all_b["accounts"]] == ["b_dy_1"]
    assert d_all_b["summary"]["publish_jobs_total"] == 1
    assert "a_dy_1" not in json.dumps(d_all_b, ensure_ascii=False)



