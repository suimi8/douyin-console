# -*- coding: utf-8 -*-
"""发布作业真实派发、心跳防双写、风控保活、真实话题核验与发后对账闭环测试。"""
from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from console import auth as auth_mod
from console import events as events_mod
from console import publish_executor as exec_mod
from console import publish_handoff as hoff_mod
from console import publish_jobs as pj_mod
from console.platforms import douyin_publish as dy_pub
from console.platforms import xhs_protocol as xhs_proto
from console.routes.publish_jobs import router as publish_jobs_router


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "publish_executor_test.db"
    monkeypatch.setenv("DY_CONSOLE_DB", str(db_file))
    hoff_mod.clear_all_handoffs()
    yield db_file
    hoff_mod.clear_all_handoffs()


def _make_client(actor: Optional[Dict[str, Any]] = None) -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_actor(request, call_next):
        tok = auth_mod.current_user_var.set(actor)
        try:
            return await call_next(request)
        finally:
            auth_mod.current_user_var.reset(tok)

    app.include_router(publish_jobs_router)
    return TestClient(app)


def test_full_closed_loop_dispatch_verify_and_batch_scanners(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    emitted: List[Dict[str, Any]] = []
    monkeypatch.setattr(events_mod, "emit", lambda name, payload=None, **kw: emitted.append({"name": name, "payload": payload}) or 1)

    batch = pj_mod.create_publish_batch(
        owner_id="u_alice",
        title="全链路闭环",
        jobs_spec=[
            {"platform": "douyin", "account_id": "dy_1", "state": "queued", "payload": {"title": "抖音视频1"}},
            {"platform": "xiaohongshu", "account_id": "xhs_1", "state": "preflight_ok", "payload": {"title": "小红书笔记2"}},
        ],
    )
    j1, j2 = batch["jobs"][0]["job_id"], batch["jobs"][1]["job_id"]

    async def _fake_pub(job: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "ok": True,
            "remote_id": f"rm_{job['platform']}_{job['account_id']}",
            "remote_url": f"https://example.com/{job['platform']}/{job['account_id']}",
            "evidence_screenshot": f"/tmp/{job['job_id']}.png",
            "verified_topics": ["闭环测试"],
        }

    # 1) 批量扫描到期作业并派发 -> 均进入 verifying
    due_res = asyncio.run(exec_mod.dispatch_due_publish_jobs(db_path=str(isolated_db), max_jobs=5, publisher=_fake_pub))
    assert due_res["ok"] is True and due_res["dispatched_count"] == 2
    d1 = pj_mod.get_publish_job_detail(j1, "u_alice", db_path=str(isolated_db))
    d2 = pj_mod.get_publish_job_detail(j2, "u_alice", db_path=str(isolated_db))
    assert d1 is not None and d1["state"] == "verifying" and d1["remote_id"] == "rm_douyin_dy_1"
    assert d1["evidence_screenshot"] == f"/tmp/{j1}.png"
    assert d2 is not None and d2["state"] == "verifying" and d2["remote_id"] == "rm_xiaohongshu_xhs_1"
    assert sum(1 for e in emitted if e["name"] == "publish.submitted") == 2

    # 2) 批量对账 -> 均进入 published
    async def _fake_ver(job: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "found": True, "remote_id": job["remote_id"], "remote_url": job["remote_url"]}

    ver_res = asyncio.run(exec_mod.verify_submitted_publish_jobs(db_path=str(isolated_db), max_jobs=5, verifier=_fake_ver))
    assert ver_res["ok"] is True and ver_res["checked_count"] == 2 and ver_res["verified_count"] == 2
    assert ver_res["alert_count"] == 0
    assert pj_mod.get_publish_job_detail(j1, "u_alice", db_path=str(isolated_db))["state"] == "published"
    assert pj_mod.get_publish_job_detail(j2, "u_alice", db_path=str(isolated_db))["state"] == "published"


def test_conservative_and_need_verify_handoff_and_error_classification(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    emitted: List[Dict[str, Any]] = []
    monkeypatch.setattr(events_mod, "emit", lambda name, payload=None, **kw: emitted.append({"name": name, "payload": payload}) or 1)

    b = pj_mod.create_publish_batch(
        owner_id="u_alice",
        title="风控与异常分类",
        jobs_spec=[
            {"platform": "douyin", "account_id": "dy_1", "state": "queued", "payload": {"k": "handoff", "conservative_mode": True}},
            {"platform": "douyin", "account_id": "dy_1", "state": "queued", "payload": {"k": "auth_err"}},
            {"platform": "xiaohongshu", "account_id": "xhs_1", "state": "queued", "payload": {"k": "retry_err"}},
            {"platform": "bilibili", "account_id": "b_1", "state": "queued", "payload": {"k": "hard_fail"}},
        ],
    )
    j_hoff, j_auth, j_retry, j_fail = [j["job_id"] for j in b["jobs"]]

    # 1) 保守模式 / 风控命中保留 handoff_id -> awaiting_user + 事件通知
    async def _pub_handoff(job: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "ok": False,
            "need_verify": True,
            "awaiting_user": True,
            "status": "awaiting_user",
            "handoff_id": "hoff_deadbeef1234",
            "evidence_screenshot": "/tmp/verify_shot.png",
            "detail": "命中滑块验证，已保留浏览器现场",
        }

    r_hoff = asyncio.run(exec_mod.dispatch_publish_job(j_hoff, owner_id="u_alice", db_path=str(isolated_db), publisher=_pub_handoff))
    assert r_hoff["ok"] is True and r_hoff["state"] == "awaiting_user"
    d_hoff = pj_mod.get_publish_job_detail(j_hoff, "u_alice", db_path=str(isolated_db))
    assert d_hoff["handoff_id"] == "hoff_deadbeef1234"
    assert d_hoff["evidence_screenshot"] == "/tmp/verify_shot.png"
    assert any(e["name"] == "publish.awaiting_user" and e["payload"]["handoff_id"] == "hoff_deadbeef1234" for e in emitted)

    # 2) 异常分类：waiting_auth / retry_wait / failed
    async def _pub_auth(_job: Dict[str, Any]) -> Dict[str, Any]:
        raise RuntimeError("Cookie 过期未登录 401")

    async def _pub_retry(_job: Dict[str, Any]) -> Dict[str, Any]:
        raise TimeoutError("upstream 504 timeout")

    async def _pub_fail(_job: Dict[str, Any]) -> Dict[str, Any]:
        raise ValueError("不支持的参数格式")

    r_a = asyncio.run(exec_mod.dispatch_publish_job(j_auth, owner_id="u_alice", db_path=str(isolated_db), publisher=_pub_auth))
    r_r = asyncio.run(exec_mod.dispatch_publish_job(j_retry, owner_id="u_alice", db_path=str(isolated_db), publisher=_pub_retry))
    r_f = asyncio.run(exec_mod.dispatch_publish_job(j_fail, owner_id="u_alice", db_path=str(isolated_db), publisher=_pub_fail))
    assert r_a["state"] == "waiting_auth" and "401" in r_a["job"]["last_error"]
    assert r_r["state"] == "retry_wait" and "timeout" in r_r["job"]["last_error"].lower()
    assert r_f["state"] == "failed" and "参数" in r_f["job"]["last_error"]
    assert any(e["stage"] == "exception_retry_wait" for e in pj_mod.get_publish_job_detail(j_retry, "u_alice", db_path=str(isolated_db))["events"])


def test_heartbeat_renewal_and_lease_loss_aborts_to_prevent_double_write(isolated_db: Path):
    b = pj_mod.create_publish_batch(
        owner_id="u_alice",
        title="心跳防双写",
        jobs_spec=[
            {"platform": "douyin", "account_id": "dy_1", "state": "queued", "payload": {"k": "renew"}},
            {"platform": "douyin", "account_id": "dy_1", "state": "queued", "payload": {"k": "lost"}},
        ],
    )
    j_renew, j_lost = b["jobs"][0]["job_id"], b["jobs"][1]["job_id"]

    # 1) 后台心跳续租多次，任务顺利推进至 verifying
    async def _slow_ok_pub(_job: Dict[str, Any]) -> Dict[str, Any]:
        await asyncio.sleep(0.14)
        return {"ok": True, "remote_id": "rm_renew_1"}

    r_ok = asyncio.run(
        exec_mod.dispatch_publish_job(
            j_renew,
            owner_id="u_alice",
            db_path=str(isolated_db),
            worker_id="w_alive",
            publisher=_slow_ok_pub,
            lease_ttl_s=0.3,
            heartbeat_interval_s=0.04,
        )
    )
    assert r_ok["ok"] is True and r_ok["state"] == "verifying" and r_ok["renew_count"] >= 2

    # 2) 执行中途外部抢占/失租 -> 心跳立刻感知并中止，绝不落库覆盖为 verifying/published
    submit_finished = False

    async def _stolen_lease_pub(_job: Dict[str, Any]) -> Dict[str, Any]:
        nonlocal submit_finished
        # 模拟另一 worker 在数据库抢走租约
        conn = pj_mod._connect(str(isolated_db))
        try:
            conn.execute(
                "UPDATE publish_jobs SET lease_owner='w_other', lease_until=? WHERE job_id=?",
                (9999999999.0, j_lost),
            )
            conn.commit()
        finally:
            conn.close()
        await asyncio.sleep(0.3)
        submit_finished = True
        return {"ok": True, "remote_id": "should_never_write"}

    r_lost = asyncio.run(
        exec_mod.dispatch_publish_job(
            j_lost,
            owner_id="u_alice",
            db_path=str(isolated_db),
            worker_id="w_old",
            publisher=_stolen_lease_pub,
            lease_ttl_s=1.0,
            heartbeat_interval_s=0.03,
        )
    )
    assert r_lost["ok"] is False and r_lost["aborted"] is True and r_lost["reason"] == "lease_lost"
    assert submit_finished is False
    d_lost = pj_mod.get_publish_job_detail(j_lost, "u_alice", db_path=str(isolated_db))
    assert d_lost["remote_id"] == "" and d_lost["state"] == "submitting"
    assert any(e["stage"] == "lease_lost_aborted" for e in d_lost["events"])


def test_verify_schedule_drift_alert_and_fail_closed(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    emitted: List[Dict[str, Any]] = []
    monkeypatch.setattr(events_mod, "emit", lambda name, payload=None, **kw: emitted.append({"name": name, "payload": payload}) or 1)

    b = pj_mod.create_publish_batch(
        owner_id="u_alice",
        title="对账与告警",
        jobs_spec=[
            {"platform": "douyin", "account_id": "dy_1", "state": "queued", "scheduled_at": "2026-12-21T10:00:00+08:00", "payload": {"k": "drift"}},
            {"platform": "xiaohongshu", "account_id": "xhs_1", "state": "queued", "payload": {"k": "fail_closed"}},
        ],
    )
    j_drift, j_fc = b["jobs"][0]["job_id"], b["jobs"][1]["job_id"]
    for jid in (j_drift, j_fc):
        pj_mod.transition_job_state(jid, "u_alice", "running", db_path=str(isolated_db))
        pj_mod.transition_job_state(jid, "u_alice", "verifying", updates={"remote_id": f"rm_{jid}"}, db_path=str(isolated_db))

    # 1) 偏差 150s > 60s -> scheduled + alert_needed=True + publish.schedule_drift & alert.fired
    r_dr = asyncio.run(
        exec_mod.verify_publish_job(
            j_drift,
            owner_id="u_alice",
            db_path=str(isolated_db),
            verifier=lambda _j: {"ok": True, "remote_id": f"rm_{j_drift}", "remote_scheduled_at": "2026-12-21T10:02:30+08:00"},
        )
    )
    assert r_dr["ok"] is True and r_dr["verified"] is True and r_dr["drift_seconds"] == 150
    assert r_dr["drift_alert"] is True and r_dr["alert_needed"] is True
    assert r_dr["job"]["state"] == "scheduled"
    names = [e["name"] for e in emitted]
    assert "publish.schedule_drift" in names and "alert.fired" in names

    # 2) 对账读空或抛异常 -> Fail-Closed 绝不误标 published
    r_empty = asyncio.run(exec_mod.verify_publish_job(j_fc, owner_id="u_alice", db_path=str(isolated_db), verifier=lambda _j: {}))
    assert r_empty["ok"] is False and r_empty["fail_closed"] is True and r_empty["job"]["state"] == "verifying"

    def _boom(_j: Dict[str, Any]) -> Dict[str, Any]:
        raise RuntimeError("remote API 500")

    r_err = asyncio.run(exec_mod.verify_publish_job(j_fc, owner_id="u_alice", db_path=str(isolated_db), verifier=_boom))
    assert r_err["ok"] is False and r_err["fail_closed"] is True
    d_fc = pj_mod.get_publish_job_detail(j_fc, "u_alice", db_path=str(isolated_db))
    assert d_fc["state"] == "verifying"
    assert any(e["stage"] == "verify_failed_fail_closed" for e in d_fc["events"])


def test_real_topic_typing_mention_verification_and_fallback():
    typed_dy: List[str] = []
    typed_xhs: List[str] = []

    class _MockLoc:
        def __init__(self, texts: List[str], *, suggest: bool = False):
            self._texts = texts
            self._suggest = suggest
            self.filled: List[str] = []
            self.clicked = 0

        @property
        def first(self):
            return self

        async def click(self) -> None:
            self.clicked += 1

        async def fill(self, text: str) -> None:
            self.filled.append(text)

        async def is_visible(self, timeout: int = 500) -> bool:
            return self._suggest

        async def count(self) -> int:
            return len(self._texts)

        async def all_inner_texts(self) -> List[str]:
            return list(self._texts)

        def locator(self, sel: str):
            return _MockLoc(self._texts if "data-mention" in sel else [])

    class _MockKB:
        def __init__(self, sink: List[str], *, fail: bool = False):
            self.sink = sink
            self.fail = fail

        async def type(self, text: str, delay: int = 0) -> None:
            if self.fail:
                raise RuntimeError("keyboard disabled")
            self.sink.append(text)

        async def press(self, key: str) -> None:
            if self.fail:
                raise RuntimeError("keyboard disabled")

    class _MockPage:
        def __init__(self, kb: Any, texts: List[str]):
            self.keyboard = kb
            self._texts = texts

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

        def locator(self, sel: str):
            return _MockLoc(self._texts if "data-mention" in sel else [], suggest="suggest" in sel)

    # 1) 抖音真实键入 + [data-mention] 文本回读
    dy_loc = _MockLoc(["#AI创作", "#效率工具"])
    r_dy = asyncio.run(dy_pub._fill_body_and_topics(_MockPage(_MockKB(typed_dy), ["#AI创作", "#效率工具"]), dy_loc, "正文", ["AI创作", "效率工具"]))
    assert "#AI创作" in typed_dy and "#效率工具" in typed_dy
    assert r_dy["verified_topics"] == ["AI创作", "效率工具"] and r_dy["verified_topics_count"] == 2
    assert r_dy["fallback_used"] is False and r_dy["warnings"] == []

    # 2) 小红书模拟键入失败 -> 安全回退到原有 fill 逻辑
    xhs_loc = _MockLoc(["#穿搭"])
    r_xhs_fb = asyncio.run(xhs_proto._xhs_fill_body_and_topics(_MockPage(_MockKB(typed_xhs, fail=True), ["#穿搭"]), xhs_loc, "小红书正文", ["穿搭", "日常"]))
    assert r_xhs_fb["fallback_used"] is True
    assert any("#穿搭 #日常" in f for f in xhs_loc.filled)
    assert r_xhs_fb["verified_topics"] == ["穿搭"] and r_xhs_fb["verified_topics_count"] == 1
    assert len(r_xhs_fb["warnings"]) == 1


def test_evidence_screenshot_tolerance_and_xhs_conservative_handoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hoff_mod.clear_all_handoffs()
    monkeypatch.setattr(dy_pub, "PUBLISH_EVIDENCE_ROOT", tmp_path / "evidence_dy")
    monkeypatch.setattr(xhs_proto, "PUBLISH_EVIDENCE_ROOT", tmp_path / "evidence_xhs")

    # 1) 截屏抛异常时容错返回空串，绝不阻断发布
    class _BrokenShotPage:
        async def screenshot(self, path: str, **_kw: Any) -> None:
            raise RuntimeError("gpu lost")

    assert asyncio.run(dy_pub._capture_publish_evidence(_BrokenShotPage(), "u1", "acc1")) == ""
    assert asyncio.run(xhs_proto._xhs_capture_publish_evidence(_BrokenShotPage(), "u1", "acc1")) == ""

    # 2) 小红书视频保守模式：模拟话题键入、发前截屏、保留 handoff_id、不点发布、关闭触发 CDP Target.closeTarget
    state: Dict[str, Any] = {}

    class _FakeLoc:
        def __init__(self, sel: str):
            self.sel = sel

        @property
        def first(self):
            return self

        @property
        def last(self):
            return self

        async def count(self) -> int:
            if 'input[type="file"]' in self.sel:
                return 1
            if "data-mention" in self.sel:
                return 2
            return 0

        async def all_inner_texts(self) -> List[str]:
            return ["#种草", "#测评"]

        async def is_visible(self, timeout: int = 1000) -> bool:
            return any(k in self.sel for k in ("contenteditable", 'button:has-text("发布")', 'input[placeholder*="标题"]'))

        async def set_input_files(self, _p: Any) -> None:
            return None

        async def fill(self, _t: str) -> None:
            return None

        async def click(self) -> None:
            state.setdefault("clicks", []).append(self.sel)

        def locator(self, sel: str):
            return _FakeLoc(sel)

    class _FakeCDP:
        async def send(self, method: str, params: Any = None):
            state.setdefault("cdp", []).append(method)
            return {"targetInfo": {"targetId": "T_XHS"}} if method == "Target.getTargetInfo" else {}

        async def detach(self) -> None:
            return None

    class _FakeKB:
        async def type(self, text: str, delay: int = 0) -> None:
            state.setdefault("typed", []).append(text)

        async def press(self, key: str) -> None:
            return None

    class _FakePage:
        url = "https://creator.xiaohongshu.com/publish/publish?target=video"
        keyboard = _FakeKB()

        def __init__(self, ctx: Any):
            self.context = ctx

        def on(self, _ev: str, _cb: Any) -> None:
            return None

        async def goto(self, _u: str, **_kw: Any) -> None:
            return None

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

        async def evaluate(self, _script: str) -> str:
            return "小红书创作服务平台"

        def locator(self, sel: str):
            return _FakeLoc(sel)

        async def screenshot(self, path: str, **_kw: Any) -> None:
            Path(path).write_bytes(b"\x89PNG\r\n\x1a\nXHS")

    class _FakeCtx:
        async def add_cookies(self, _c: Any) -> None:
            return None

        async def new_page(self):
            return _FakePage(self)

        async def new_cdp_session(self, _p: Any):
            return _FakeCDP()

        async def close(self) -> None:
            state["ctx_closed"] = True

    class _FakeBrowser:
        async def new_context(self, **_kw: Any):
            return _FakeCtx()

        async def close(self) -> None:
            state["browser_closed"] = True

    class _FakePW:
        chromium = types.SimpleNamespace(launch=lambda **_kw: asyncio.sleep(0, result=_FakeBrowser()))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    fake_mod = types.ModuleType("playwright.async_api")
    fake_mod.async_playwright = lambda: _FakePW()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_mod)

    vid = tmp_path / "xhs.mp4"
    vid.write_bytes(b"fake_video")
    sess = xhs_proto.XHSProtocolSession(owner_id="u_xhs", session_key="acct:x1", initial_cookies={"web_session": "ws_1"})
    res = asyncio.run(
        sess.publish_video_note(
            title="保守视频测试",
            desc="正文",
            video_path=str(vid),
            tags=["种草", "测评"],
            conservative_mode=True,
            owner_id="u_xhs",
            account_id="x1",
        )
    )
    assert res["ok"] is True and res["awaiting_user"] is True and res["handoff_id"].startswith("hoff_")
    assert res["verified_topics"] == ["种草", "测评"] and res["verified_topics_count"] == 2
    assert Path(res["evidence_screenshot"]).is_file()
    assert not any('button:has-text("发布")' in c for c in state.get("clicks", []))
    assert state.get("browser_closed") is not True
    closed = asyncio.run(hoff_mod.aclose_handoff(res["handoff_id"], "u_xhs"))
    assert closed["ok"] is True and "Target.closeTarget" in state.get("cdp", []) and state.get("browser_closed") is True


def test_routes_dispatch_verify_and_tenant_isolation(isolated_db: Path, monkeypatch: pytest.MonkeyPatch):
    c_anon = _make_client(None)
    c_alice = _make_client({"id": "u_alice", "role": "user"})
    c_bob = _make_client({"id": "u_bob", "role": "user"})

    # 1) 未登录 401 Fail-Closed
    assert c_anon.post("/api/publish/jobs/pjob_x/dispatch").status_code == 401
    assert c_anon.post("/api/publish/jobs/pjob_x/verify").status_code == 401

    # 2) Alice 创建作业
    r_create = c_alice.post(
        "/api/publish/jobs",
        json={"platform": "douyin", "account_id": "dy_a", "state": "queued", "payload": {"title": "路由闭环"}},
    )
    assert r_create.status_code == 202
    jid = r_create.json()["jobs"][0]["job_id"]

    # 3) 跨租户 Bob 访问 dispatch / verify 严格返回 404
    assert c_bob.post(f"/api/publish/jobs/{jid}/dispatch").status_code == 404
    assert c_bob.post(f"/api/publish/jobs/{jid}/verify").status_code == 404

    # 4) 平台隔离：传错 platform=xiaohongshu 返回 404
    assert c_alice.post(f"/api/publish/jobs/{jid}/dispatch?platform=xiaohongshu").status_code == 404

    # 5) 注入默认适配器桩 -> Alice 派发进入 verifying，对账进入 published
    async def _stub_pub(job: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "aweme_id": "dy_778899", "share_link": "https://www.douyin.com/video/dy_778899"}

    async def _stub_ver(job: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "found": True, "remote_id": job["remote_id"], "remote_url": job["remote_url"]}

    monkeypatch.setattr(exec_mod, "_default_publish_adapter", _stub_pub)
    monkeypatch.setattr(exec_mod, "_default_verify_adapter", _stub_ver)

    # 处于 queued 时调 verify 应返回 409 状态冲突
    assert c_alice.post(f"/api/publish/jobs/{jid}/verify").status_code == 409

    r_disp = c_alice.post(f"/api/publish/jobs/{jid}/dispatch?platform=douyin", json={"conservative_mode": False})
    assert r_disp.status_code == 200 and r_disp.json()["ok"] is True and r_disp.json()["state"] == "verifying"

    r_ver = c_alice.post(f"/api/publish/jobs/{jid}/verify?platform=douyin")
    assert r_ver.status_code == 200 and r_ver.json()["ok"] is True and r_ver.json()["verified"] is True
    assert r_ver.json()["job"]["state"] == "published"
    assert r_ver.json()["job"]["remote_id"] == "dy_778899"
