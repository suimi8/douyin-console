# -*- coding: utf-8 -*-
"""Wave 2-C 单测：多平台母稿编译、Scoped PAT、隔离演示沙箱、MCP Server 与路由鉴权。"""
from __future__ import annotations

import json
import sqlite3
import struct
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from console import auth as auth_mod
from console import demo_sandbox as demo_mod
from console import manifest_compiler as mc_mod
from console import mcp_server as mcp_mod
from console import user_auth as ua_mod
from console.routes.manifest_compiler import router as manifest_router

TZ_CN = timezone(timedelta(hours=8))


def _future_bj_str(hours: int = 12) -> str:
    return (datetime.now(TZ_CN) + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")


def _make_non_faststart_mp4(path: Path) -> Path:
    ftyp = struct.pack(">I4s", 16, b"ftyp") + b"isom\x00\x00\x02\x00"
    mdat = struct.pack(">I4s", 16, b"mdat") + b"\x00" * 8
    moov = struct.pack(">I4s", 16, b"moov") + b"\x00" * 8
    path.write_bytes(ftyp + mdat + moov)
    return path


def _make_png(path: Path, width: int, height: int) -> Path:
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = struct.pack(">I4s", len(ihdr_data), b"IHDR") + ihdr_data + b"\x00\x00\x00\x00"
    path.write_bytes(sig + ihdr)
    return path


@pytest.fixture()
def isolated_user_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "test_console.db"
    monkeypatch.setenv("DY_CONSOLE_DB", str(db_file))
    monkeypatch.setenv("DY_ADMIN_INITIAL_PASSWORD", "StrongPass!2026")
    monkeypatch.setattr(ua_mod, "DB_PATH", db_file)
    monkeypatch.setattr(ua_mod, "INITIAL_PASSWORD_FILE", tmp_path / "admin_pwd.txt")
    ua_mod.init_user_db()
    return db_file


def test_parse_markdown_brief_and_five_platform_compile(tmp_path: Path) -> None:
    sched = _future_bj_str(24)
    xhs_sched = _future_bj_str(30)
    md = f"""# 超级实用本地多平台自动化工作流完整拆解分享给创作者
**定时：** {sched}

这是全局正文内容，介绍如何高效管理五平台内容发布。
#AI工具 #效率提升 #内容矩阵

## 小红书
**标题：** 小红书专属超长测试标题一二三四五六七八九十甲乙丙丁
**定时：** {xhs_sched}
小红书专属干货正文。
#小红书运营

## 快手
skip
"""
    parsed = mc_mod.parse_markdown_brief(md)
    assert parsed["title"].startswith("超级实用本地多平台")
    assert "AI工具" in parsed["tags"]
    assert parsed["platform_overrides"]["kuaishou"]["skip"] is True
    assert parsed["platform_overrides"]["xiaohongshu"]["schedule_at"] == xhs_sched

    mp4 = _make_non_faststart_mp4(tmp_path / "demo.mp4")
    cover = _make_png(tmp_path / "cover.png", 1080, 1920)  # 9:16 竖版，B站应提示 16:9 比例不匹配
    res = mc_mod.compile_multiplatform_manifest(
        owner_id="u_test",
        markdown_brief=md,
        media_refs=[str(mp4)],
        cover_ref=str(cover),
    )
    assert res["ok"] is True
    assert set(res["platforms"]) == {"douyin", "xiaohongshu", "bilibili", "channels"}
    assert res["skipped_platforms"] == ["kuaishou"]
    assert len(res["bundles"]["xiaohongshu"]["title"]) == 20
    assert res["bundles"]["douyin"]["schedule_at"].endswith("+08:00")
    assert any(w["code"] == "MP4_NO_FASTSTART" for w in res["warnings"])
    assert any(w["platform"] == "bilibili" and w["code"] == "COVER_RATIO_MISMATCH" for w in res["warnings"])


def test_manifest_forbidden_words_and_single_platform_isolation() -> None:
    res = mc_mod.compile_multiplatform_manifest(
        owner_id="u_iso",
        title="全网第一神器，加微信免费领",
        body="私信领资料，百分百有效！",
        tags=["测试", "效率"],
        platforms=["douyin"],
        schedule_at=_future_bj_str(8),
    )
    assert res["ok"] is False
    assert res["platforms"] == ["douyin"]
    assert list(res["bundles"].keys()) == ["douyin"]
    for plat in ("xiaohongshu", "bilibili", "kuaishou", "channels"):
        assert plat not in res["bundles"]
        assert all(e["platform"] != plat for e in res["errors"])
    assert any(e["code"] == "COMPLIANCE_FORBIDDEN_WORDS" for e in res["errors"])
    assert res["fix_hints"]
    bundle = res["bundles"]["douyin"]
    assert "加微信" not in bundle["title"]
    assert "全网第一" not in bundle["title"]
    assert bundle["ready"] is False


def test_scoped_pat_lifecycle_epoch_and_revocation(isolated_user_db: Path) -> None:
    u1 = ua_mod.create_user("pat_alice", "AlicePass!123")
    u2 = ua_mod.create_user("pat_bob", "BobPass!12345")

    created = ua_mod.create_pat(
        u1["id"], "codex-planner", ["read:insights", "publish:plan"], expires_days=15
    )
    raw_token = created["token"]
    assert raw_token.startswith(f"pat.{created['token_id']}.")

    # 库内仅存哈希，不存明文
    conn = sqlite3.connect(str(isolated_user_db))
    row = conn.execute(
        "SELECT token_hash FROM user_api_tokens WHERE token_id = ?", (created["token_id"],)
    ).fetchone()
    conn.close()
    assert row is not None and row[0] != raw_token and len(row[0]) == 64

    # 列表绝不泄露明文或哈希
    listed = ua_mod.list_pats(u1["id"])
    assert len(listed) == 1
    assert "token" not in listed[0] and "token_hash" not in listed[0]
    assert listed[0]["active"] is True

    # 权限域校验：匹配放行，不匹配拒绝
    verified = ua_mod.verify_pat(raw_token, required_scope="publish:plan")
    assert verified is not None and verified["id"] == u1["id"]
    assert ua_mod.verify_pat(raw_token, required_scope="publish:submit") is None

    # 跨租户不可撤销他人 PAT
    assert ua_mod.revoke_pat(u2["id"], created["token_id"]) is False
    assert ua_mod.verify_pat(raw_token, required_scope="read:insights") is not None

    # 单个撤销立即生效
    assert ua_mod.revoke_pat(u1["id"], created["token_id"]) is True
    assert ua_mod.verify_pat(raw_token, required_scope="read:insights") is None

    # 新签 PAT，测试改密触发 token_epoch 全局失效
    p2 = ua_mod.create_pat(u1["id"], "epoch-test", ["doctor:run"], expires_days=10)
    assert ua_mod.verify_pat(p2["token"], required_scope="doctor:run") is not None
    assert ua_mod.update_user_password(u1["id"], "AliceNewPass!456") is True
    assert ua_mod.verify_pat(p2["token"], required_scope="doctor:run") is None

    # 过期 PAT 立即拒绝
    p3 = ua_mod.create_pat(u2["id"], "expire-test", ["read:insights"], expires_days=1)
    conn = sqlite3.connect(str(isolated_user_db))
    with conn:
        conn.execute(
            "UPDATE user_api_tokens SET expires_at = ? WHERE token_id = ?",
            (time.time() - 60, p3["token_id"]),
        )
    conn.close()
    assert ua_mod.verify_pat(p3["token"], required_scope="read:insights") is None


def test_demo_sandbox_isolated_and_never_pollutes_prod(
    isolated_user_db: Path, tmp_path: Path
) -> None:
    prod_before = isolated_user_db.read_bytes()
    demo_db = tmp_path / "isolated_demo_sandbox.db"

    # 明确拒绝向生产库播种
    with pytest.raises(ValueError):
        demo_mod.seed_demo_database(db_path=str(isolated_user_db))

    summary = demo_mod.seed_demo_database(db_path=str(demo_db), reset=True)
    assert summary["ok"] is True
    assert summary["counts"]["accounts"] == 5
    assert summary["counts"]["episodes"] == 6
    assert summary["counts"]["publish_jobs"] == 30
    assert summary["counts"]["daily_metrics"] == 150
    assert summary["counts"]["funnel_records"] == 25
    assert demo_db.is_file()

    # 生产库未被写入 demo 表或污染
    assert isolated_user_db.read_bytes() == prod_before
    conn = sqlite3.connect(str(demo_db))
    ep_cnt = conn.execute("SELECT COUNT(*) FROM content_episodes").fetchone()[0]
    acc_cnt = conn.execute("SELECT COUNT(*) FROM demo_accounts").fetchone()[0]
    conn.close()
    assert ep_cnt == 6 and acc_cnt == 5


def test_mcp_server_jsonrpc_tools_list_and_call(
    isolated_user_db: Path, tmp_path: Path
) -> None:
    user = ua_mod.create_user("mcp_agent", "AgentPass!123")
    plan_pat = ua_mod.create_pat(user["id"], "plan-only", ["publish:plan"])["token"]
    demo_db = tmp_path / "mcp_demo.db"

    server = mcp_mod.MCPServer(db_path=str(demo_db))
    init_resp = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp is not None and init_resp["result"]["serverInfo"]["name"] == "local-creator-ops"

    list_resp = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    names = {t["name"] for t in list_resp["result"]["tools"]}
    assert names == {"compile_manifest", "list_publish_jobs", "get_attribution_funnel", "seed_demo_sandbox"}

    # PAT 权限域不足（plan-only 不能调用 doctor:run 的 seed_demo_sandbox）
    denied = server.handle({
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "seed_demo_sandbox", "arguments": {"pat": plan_pat}},
    })
    assert "error" in denied and denied["error"]["code"] == -32001

    # 有效 PAT 编译 manifest
    comp = server.handle({
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {
            "name": "compile_manifest",
            "arguments": {"pat": plan_pat, "title": "实用AI技巧", "body": "客观分享本地自动化流程", "platforms": ["douyin"]},
        },
    })
    assert comp["result"]["isError"] is False
    parsed = json.loads(comp["result"]["content"][0]["text"])
    assert parsed["ok"] is True and parsed["platforms"] == ["douyin"]

    # 显式 owner_id 播种沙箱并查询任务与归因漏斗（单平台隔离）
    seeded = server.handle({
        "jsonrpc": "2.0", "id": 5, "method": "tools/call",
        "params": {"name": "seed_demo_sandbox", "arguments": {"owner_id": demo_mod.DEMO_OWNER_ID, "db_path": str(demo_db), "reset": True}},
    })
    assert seeded["result"]["structuredContent"]["ok"] is True

    jobs = server.handle({
        "jsonrpc": "2.0", "id": 6, "method": "tools/call",
        "params": {"name": "list_publish_jobs", "arguments": {"owner_id": demo_mod.DEMO_OWNER_ID, "platform": "douyin"}},
    })
    job_items = jobs["result"]["structuredContent"]["items"]
    assert len(job_items) == 6 and all(j["platform"] == "douyin" for j in job_items)

    funnel = server.handle({
        "jsonrpc": "2.0", "id": 7, "method": "tools/call",
        "params": {"name": "get_attribution_funnel", "arguments": {"owner_id": demo_mod.DEMO_OWNER_ID, "platform": "bilibili"}},
    })
    f_data = funnel["result"]["structuredContent"]
    assert f_data["totals"]["conversions"] > 0
    assert all(item["platform"] == "bilibili" for item in f_data["items"])


def test_manifest_pat_demo_http_routes(
    isolated_user_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = FastAPI()
    app.include_router(manifest_router)
    client = TestClient(app)

    # 未登录全部 401
    assert client.post("/api/manifest/compile", json={"title": "t"}).status_code == 401
    assert client.get("/api/auth/pats").status_code == 401
    assert client.post("/api/demo/seed-sandbox", json={}).status_code == 401

    user = ua_mod.create_user("route_user", "RoutePass!123")
    monkeypatch.setattr(demo_mod, "DEFAULT_DEMO_DB_PATH", tmp_path / "route_demo.db")
    monkeypatch.delenv("CONSOLE_DEMO_MODE", raising=False)

    tok = auth_mod.current_user_var.set({"id": user["id"], "username": user["username"], "role": "user"})
    try:
        r_comp = client.post(
            "/api/manifest/compile",
            json={"title": "效率工具实测", "body": "客观内容分享", "platforms": ["xiaohongshu"]},
        )
        assert r_comp.status_code == 200
        assert r_comp.json()["platforms"] == ["xiaohongshu"]

        r_pat = client.post("/api/auth/pats", json={"name": "cli", "scopes": ["read:insights"]})
        assert r_pat.status_code == 200
        tid = r_pat.json()["pat"]["token_id"]
        assert r_pat.json()["pat"]["token"].startswith(f"pat.{tid}.")

        r_list = client.get("/api/auth/pats")
        assert r_list.status_code == 200 and len(r_list.json()["items"]) == 1

        r_del = client.delete(f"/api/auth/pats/{tid}")
        assert r_del.status_code == 200 and r_del.json()["revoked"] is True

        # 普通用户未开 CONSOLE_DEMO_MODE 时 403
        assert client.post("/api/demo/seed-sandbox", json={"reset": True}).status_code == 403

        # 开启 CONSOLE_DEMO_MODE=1 后放行
        monkeypatch.setenv("CONSOLE_DEMO_MODE", "1")
        r_demo = client.post("/api/demo/seed-sandbox", json={"reset": True})
        assert r_demo.status_code == 200
        assert r_demo.json()["counts"]["episodes"] == 6
    finally:
        auth_mod.current_user_var.reset(tok)
