# -*- coding: utf-8 -*-
"""creator-ctl CLI 单元测试（基于 httpx.MockTransport，零真实网络依赖）。"""
from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import httpx
import pytest

from console import creator_ctl as ctl

SAMPLE_PAT = "pat.tok_test01.super_secret_value_xyz"


def _run_cli(
    argv: List[str],
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    env: Dict[str, str] | None = None,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> Tuple[int, str, str, List[httpx.Request]]:
    recorded: List[httpx.Request] = []

    def _wrapped(request: httpx.Request) -> httpx.Response:
        recorded.append(request)
        return handler(request)

    if monkeypatch is not None:
        monkeypatch.delenv("CREATOR_PAT", raising=False)
        monkeypatch.delenv("CREATOR_BASE_URL", raising=False)
        for k, v in (env or {}).items():
            monkeypatch.setenv(k, v)

    out = io.StringIO()
    err = io.StringIO()
    code = ctl.main(argv, transport=httpx.MockTransport(_wrapped), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue(), recorded


def _json_resp(payload: Dict[str, Any], status_code: int = 200) -> httpx.Response:
    return httpx.Response(status_code=status_code, json=payload)


def _assert_bearer_only(req: httpx.Request, token: str = SAMPLE_PAT) -> None:
    assert req.headers.get("authorization") == f"Bearer {token}"
    assert token not in str(req.url)
    assert "pat." not in str(req.url)
    assert "token=" not in str(req.url)


def test_health_and_overview_with_env_pat_and_json(monkeypatch: pytest.MonkeyPatch) -> None:
    def _handler(req: httpx.Request) -> httpx.Response:
        _assert_bearer_only(req)
        if req.url.path == "/api/health":
            assert req.method == "GET"
            return _json_resp({"ok": True, "version": "1.2.3", "accounts": 2, "db": {"path": "console.db"}})
        if req.url.path == "/api/overview":
            assert req.method == "GET"
            assert req.url.params.get("platform") == "douyin"
            return _json_resp({
                "ok": True,
                "platform": "douyin",
                "platform_label": "抖音",
                "summary": {"accounts_total": 1, "accounts_enabled": 1, "publish_jobs_total": 3},
            })
        return _json_resp({"detail": "not found"}, 404)

    code1, out1, err1, reqs1 = _run_cli(
        ["--json", "health"], _handler, env={"CREATOR_PAT": SAMPLE_PAT}, monkeypatch=monkeypatch,
    )
    assert code1 == ctl.EXIT_OK and not err1
    assert json.loads(out1)["version"] == "1.2.3"
    assert len(reqs1) == 1

    code2, out2, err2, reqs2 = _run_cli(
        ["overview", "--platform", "douyin", "--json"],
        _handler,
        env={"CREATOR_PAT": SAMPLE_PAT},
        monkeypatch=monkeypatch,
    )
    assert code2 == ctl.EXIT_OK and not err2
    data2 = json.loads(out2)
    assert data2["platform"] == "douyin"
    assert data2["summary"]["publish_jobs_total"] == 3
    assert len(reqs2) == 1


def test_manifest_compile_success_and_gate_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    brief = tmp_path / "brief.md"
    brief.write_text("# 实测标题\n正文内容\n#AI效率\n", encoding="utf-8")
    media_dir = tmp_path / "assets"
    media_dir.mkdir()
    (media_dir / "cover.png").write_bytes(b"png")
    (media_dir / "clip01.mp4").write_bytes(b"mp4")

    def _ok_handler(req: httpx.Request) -> httpx.Response:
        _assert_bearer_only(req)
        assert req.method == "POST" and req.url.path == "/api/manifest/compile"
        body = json.loads(req.content.decode("utf-8"))
        assert "实测标题" in body["markdown_brief"]
        assert body["platforms"] == ["douyin", "xiaohongshu"]
        assert body["cover_ref"].endswith("cover.png")
        assert len(body["media_refs"]) == 1 and body["media_refs"][0].endswith("clip01.mp4")
        return _json_resp({
            "ok": True,
            "manifest_id": "mf_ok01",
            "platforms": ["douyin", "xiaohongshu"],
            "bundles": {"douyin": {"platform": "douyin", "title": "实测标题"}},
            "errors": [],
            "warnings": [],
            "fix_hints": [],
        })

    code, out, err, _ = _run_cli(
        [
            "--token", SAMPLE_PAT, "manifest", "compile", str(brief),
            "--platforms", "douyin,xiaohongshu", "--media-dir", str(media_dir), "--json",
        ],
        _ok_handler,
        monkeypatch=monkeypatch,
    )
    assert code == ctl.EXIT_OK and not err
    assert json.loads(out)["manifest_id"] == "mf_ok01"

    def _fail_handler(req: httpx.Request) -> httpx.Response:
        _assert_bearer_only(req)
        return _json_resp({
            "ok": False,
            "manifest_id": "mf_bad01",
            "platforms": ["xiaohongshu"],
            "bundles": {},
            "errors": [{"platform": "xiaohongshu", "code": "TITLE_TOO_LONG", "field": "title", "message": "标题超过 20 字"}],
            "warnings": [],
            "fix_hints": ["请将小红书标题精简至 20 字以内"],
        })

    code_bad, out_bad, err_bad, _ = _run_cli(
        ["--token", SAMPLE_PAT, "manifest", "compile", str(brief), "--platforms", "xiaohongshu"],
        _fail_handler,
        monkeypatch=monkeypatch,
    )
    assert code_bad == ctl.EXIT_VALIDATION_ERROR and not err_bad
    assert "TITLE_TOO_LONG" in out_bad and "精简至 20 字以内" in out_bad


def test_publish_submit_conservative_and_compile_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    brief = tmp_path / "post.md"
    brief.write_text("# 多平台发布测试\n正文内容\n", encoding="utf-8")

    def _handler(req: httpx.Request) -> httpx.Response:
        _assert_bearer_only(req)
        if req.url.path == "/api/manifest/compile":
            return _json_resp({
                "ok": True,
                "manifest_id": "mf_pub01",
                "platforms": ["douyin", "channels"],
                "bundles": {
                    "douyin": {"platform": "douyin", "title": "抖音标题", "body": "内容"},
                    "channels": {"platform": "channels", "title": "视频号标题", "body": "内容"},
                },
                "errors": [],
            })
        if req.url.path == "/api/publish/jobs":
            assert req.method == "POST"
            body = json.loads(req.content.decode("utf-8"))
            assert body["schedule_at"] == "2026-12-25 18:00"
            assert body["dag"]["mode"] == "conservative"
            plats = [j["platform"] for j in body["jobs"]]
            assert plats == ["douyin", "wechat_channels"]
            assert all(j["state"] == "planned" and j["payload"]["conservative"] is True for j in body["jobs"])
            return _json_resp({"ok": True, "batch_id": "pbat_01", "jobs": [{"job_id": "pj_1", "platform": "douyin", "state": "planned"}]}, 202)
        return _json_resp({"detail": "unexpected"}, 404)

    code, out, err, reqs = _run_cli(
        [
            "--token", SAMPLE_PAT, "publish", "submit", str(brief),
            "--platforms", "douyin,channels", "--schedule", "2026-12-25 18:00",
            "--conservative", "--account-map", "douyin=acc_dy,wechat_channels=acc_wx", "--json",
        ],
        _handler,
        monkeypatch=monkeypatch,
    )
    assert code == ctl.EXIT_OK and not err
    assert [r.url.path for r in reqs] == ["/api/manifest/compile", "/api/publish/jobs"]
    assert json.loads(out)["submission"]["batch_id"] == "pbat_01"

    def _gate_fail(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/manifest/compile"
        return _json_resp({"ok": False, "manifest_id": "mf_fail", "errors": [{"platform": "douyin", "code": "NO_MEDIA", "field": "media_refs", "message": "缺少视频素材"}]})

    code2, out2, _, reqs2 = _run_cli(
        ["--token", SAMPLE_PAT, "publish", "submit", str(brief), "--json"],
        _gate_fail,
        monkeypatch=monkeypatch,
    )
    assert code2 == ctl.EXIT_VALIDATION_ERROR
    assert len(reqs2) == 1
    assert json.loads(out2)["errors"][0]["code"] == "NO_MEDIA"


def test_publish_list_detail_insights_doctor_and_demo(monkeypatch: pytest.MonkeyPatch) -> None:
    def _handler(req: httpx.Request) -> httpx.Response:
        _assert_bearer_only(req)
        if req.url.path == "/api/publish/jobs" and req.method == "GET":
            assert req.url.params.get("platform") == "douyin"
            assert req.url.params.get("state") == "queued"
            return _json_resp({"ok": True, "platform": "douyin", "count": 1, "jobs": [{"job_id": "pj_100", "platform": "douyin", "state": "queued", "account_id": "acc_1"}]})
        if req.url.path == "/api/publish/jobs/pj_100" and req.method == "GET":
            return _json_resp({"ok": True, "job": {"job_id": "pj_100", "platform": "douyin", "state": "published", "account_id": "acc_1"}, "events": [{"from_state": "queued", "to_state": "published", "stage": "done"}]})
        if req.url.path == "/api/attribution/funnel" and req.method == "GET":
            assert req.url.params.get("platform") == "xiaohongshu"
            assert req.url.params.get("days") == "14"
            return _json_resp({"ok": True, "platform": "xiaohongshu", "totals": {"views": 1200, "leads": 15}})
        if req.url.path == "/api/insights/summary" and req.method == "GET":
            assert req.url.params.get("platform") == "xiaohongshu"
            return _json_resp({"ok": True, "platform": "xiaohongshu", "cards": [{"title": "稳步增长", "summary": "CTR 提升"}]})
        if req.url.path == "/api/platforms/doctor" and req.method == "POST":
            body = json.loads(req.content.decode("utf-8"))
            assert body["platform"] == "douyin"
            return _json_resp({"ok": True, "platform": "douyin", "summary": {"total": 1, "healthy": 1, "expired": 0, "error": 0}, "accounts": []})
        if req.url.path == "/api/demo/status" and req.method == "GET":
            return _json_resp({"ok": True, "initialized": True, "db_path": "data/demo_sandbox.db", "counts": {"demo_accounts": 5}})
        if req.url.path == "/api/demo/seed-sandbox" and req.method == "POST":
            body = json.loads(req.content.decode("utf-8"))
            return _json_resp({"ok": True, "reset": body["reset"], "db_path": "data/demo_sandbox.db", "counts": {"accounts": 5}})
        return _json_resp({"detail": "unexpected"}, 404)

    env = {"CREATOR_PAT": SAMPLE_PAT}
    c1, o1, _, _ = _run_cli(["publish", "list", "--platform", "douyin", "--state", "queued", "--json"], _handler, env=env, monkeypatch=monkeypatch)
    assert c1 == ctl.EXIT_OK and json.loads(o1)["jobs"][0]["job_id"] == "pj_100"

    c2, o2, _, _ = _run_cli(["publish", "detail", "pj_100", "--json"], _handler, env=env, monkeypatch=monkeypatch)
    assert c2 == ctl.EXIT_OK and len(json.loads(o2)["events"]) == 1

    c3, o3, _, _ = _run_cli(["insights", "funnel", "--platform", "xiaohongshu", "--days", "14", "--json"], _handler, env=env, monkeypatch=monkeypatch)
    d3 = json.loads(o3)
    assert c3 == ctl.EXIT_OK and d3["days"] == 14 and d3["funnel"]["totals"]["views"] == 1200 and d3["summary"]["cards"][0]["title"] == "稳步增长"

    c4, o4, _, _ = _run_cli(["doctor", "--platform", "douyin", "--json"], _handler, env=env, monkeypatch=monkeypatch)
    assert c4 == ctl.EXIT_OK and json.loads(o4)["summary"]["healthy"] == 1

    c5, o5, _, _ = _run_cli(["demo", "status", "--json"], _handler, env=env, monkeypatch=monkeypatch)
    assert c5 == ctl.EXIT_OK and json.loads(o5)["initialized"] is True

    c6, o6, _, _ = _run_cli(["demo", "seed", "--json"], _handler, env=env, monkeypatch=monkeypatch)
    assert c6 == ctl.EXIT_OK and json.loads(o6)["reset"] is False

    c7, o7, _, _ = _run_cli(["demo", "reset", "--json"], _handler, env=env, monkeypatch=monkeypatch)
    assert c7 == ctl.EXIT_OK and json.loads(o7)["reset"] is True


@pytest.mark.parametrize("status_code", [401, 403])
def test_auth_errors_return_exit_3_and_redact_token(status_code: int, monkeypatch: pytest.MonkeyPatch) -> None:
    def _handler(req: httpx.Request) -> httpx.Response:
        _assert_bearer_only(req)
        return _json_resp(
            {"detail": f"denied for {SAMPLE_PAT} / Bearer {SAMPLE_PAT}"},
            status_code=status_code,
        )

    code, out, err, _ = _run_cli(
        ["--token", SAMPLE_PAT, "--json", "overview", "--platform", "all"],
        _handler,
        monkeypatch=monkeypatch,
    )
    assert code == ctl.EXIT_AUTH_ERROR
    assert not out
    assert SAMPLE_PAT not in err
    assert "super_secret_value_xyz" not in err
    err_data = json.loads(err)
    assert err_data["exit_code"] == ctl.EXIT_AUTH_ERROR
    assert err_data["status_code"] == status_code


def test_network_and_server_errors_return_exit_1_and_redact_token(monkeypatch: pytest.MonkeyPatch) -> None:
    def _net_err(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"dial failed with Bearer {SAMPLE_PAT}", request=req)

    code1, out1, err1, _ = _run_cli(
        ["--token", SAMPLE_PAT, "health"],
        _net_err,
        monkeypatch=monkeypatch,
    )
    assert code1 == ctl.EXIT_NETWORK_ERROR and not out1
    assert SAMPLE_PAT not in err1
    assert "[REDACTED" in err1

    def _server_500(req: httpx.Request) -> httpx.Response:
        _assert_bearer_only(req)
        return _json_resp({"detail": "internal error"}, status_code=500)

    code2, _, err2, _ = _run_cli(
        ["--token", SAMPLE_PAT, "--json", "health"],
        _server_500,
        monkeypatch=monkeypatch,
    )
    assert code2 == ctl.EXIT_NETWORK_ERROR
    assert json.loads(err2)["status_code"] == 500


def test_demo_status_fallback_on_404_and_missing_brief_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_db = tmp_path / "demo_sandbox.db"

    def _not_found(req: httpx.Request) -> httpx.Response:
        _assert_bearer_only(req)
        return _json_resp({"detail": "Not Found"}, status_code=404)

    code, out, err, _ = _run_cli(
        ["--token", SAMPLE_PAT, "demo", "status", "--db-path", str(missing_db), "--json"],
        _not_found,
        monkeypatch=monkeypatch,
    )
    assert code == ctl.EXIT_OK and not err
    data = json.loads(out)
    assert data["source"] == "local_sandbox_db"
    assert data["initialized"] is False

    code2, _, err2, _ = _run_cli(
        ["--token", SAMPLE_PAT, "manifest", "compile", str(tmp_path / "missing.md")],
        _not_found,
        monkeypatch=monkeypatch,
    )
    assert code2 == ctl.EXIT_VALIDATION_ERROR
    assert "不存在" in err2
