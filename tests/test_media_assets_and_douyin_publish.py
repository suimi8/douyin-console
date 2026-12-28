# -*- coding: utf-8 -*-
"""全平台统一媒体素材库 + 小红书/Muse 互通 + 抖音视频/图文/日常发布多租户离线测试。"""
from __future__ import annotations

import base64
import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from console import accounts as acc_mod
from console import auth as auth_mod
from console import media_library as ml_mod
from console import store as store_mod
from console.platforms import douyin_publish as dy_pub
from console.platforms import xhs_protocol, xhs_studio
from console.routes.douyin_publish import router as dy_pub_router
from console.routes.media_assets import router as media_router
from console.routes.publish_flow import router as publish_flow_router
from console.routes.xhs_studio import router as xhs_router


def _make_png_bytes(width: int = 120, height: int = 160) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"


def _make_mp4_bytes(extra_len: int = 64) -> bytes:
    # 标准 ISO BMFF ftypisom 头部 + moov 占位字节
    return b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + (b"\x00" * extra_len)


def _setup_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    st = store_mod.Store(path=str(tmp_path / "vault_test.db"))
    monkeypatch.setattr(store_mod, "_store", st)
    monkeypatch.setattr(store_mod, "get_store", lambda: st)

    acct_store = acc_mod.AccountStore(path=str(tmp_path / "accounts.enc"))
    monkeypatch.setattr(acc_mod, "store", lambda: acct_store)
    monkeypatch.setattr(ml_mod, "MEDIA_ASSETS_ROOT", tmp_path / "media_assets")
    monkeypatch.setattr(xhs_studio, "XHS_UPLOAD_ROOT", tmp_path / "xhs_uploads")

    app = FastAPI()
    actor_box: Dict[str, Any] = {"user": None}

    @app.middleware("http")
    async def _inject_actor(request, call_next):
        tok = auth_mod.current_user_var.set(actor_box["user"])
        try:
            return await call_next(request)
        finally:
            auth_mod.current_user_var.reset(tok)

    app.include_router(media_router)
    app.include_router(dy_pub_router)
    app.include_router(publish_flow_router)
    app.include_router(xhs_router)
    return TestClient(app), actor_box, acct_store, st


def test_douyin_schedule_validation():
    assert dy_pub.validate_douyin_schedule("") == (None, "")

    bj = timezone(timedelta(hours=8))
    good_dt = datetime.now(bj) + timedelta(hours=4)
    ts, norm = dy_pub.validate_douyin_schedule(good_dt.strftime("%Y-%m-%dT%H:%M"))
    assert ts is not None and norm == good_dt.strftime("%Y-%m-%d %H:%M")

    too_soon = datetime.now(bj) + timedelta(minutes=30)
    with pytest.raises(ValueError, match="2 小时"):
        dy_pub.validate_douyin_schedule(too_soon.strftime("%Y-%m-%d %H:%M"))

    too_far = datetime.now(bj) + timedelta(days=20)
    with pytest.raises(ValueError, match="14 天"):
        dy_pub.validate_douyin_schedule(too_far.strftime("%Y-%m-%d %H:%M"))

    with pytest.raises(ValueError, match="格式无效"):
        dy_pub.validate_douyin_schedule("not-a-date")


def test_media_assets_vault_multitenant_range_and_muse_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    client, actor_box, _acct_store, _st = _setup_app(tmp_path, monkeypatch)

    # 1) 匿名访问全部 401
    for method, path, payload in (
        ("GET", "/api/media_assets", None),
        ("GET", "/api/media_assets/stats", None),
        ("POST", "/api/media_assets/upload", {"filename": "a.png", "data_b64": "abc"}),
        ("POST", "/api/media_assets/import_from_muse", {"b64_json": "abc"}),
        ("GET", "/api/media_assets/ma_1234567890abcdef/file", None),
    ):
        r = client.request(method, path, json=payload) if payload is not None else client.request(method, path)
        assert r.status_code == 401, f"{method} {path} -> {r.status_code}"

    # 2) User A 上传 PNG 图片 + MP4 视频 + 拒绝伪装扩展名脚本
    actor_box["user"] = {"id": "user_a", "username": "alice", "role": "user"}

    bad_resp = client.post(
        "/api/media_assets/upload",
        json={
            "filename": "evil.png",
            "data_b64": base64.b64encode(b"<script>alert(1)</script>").decode(),
        },
    )
    assert bad_resp.status_code == 400

    png_bytes = _make_png_bytes(320, 480)
    img_resp = client.post(
        "/api/media_assets/upload",
        json={
            "filename": "cover.png",
            "data_b64": base64.b64encode(png_bytes).decode(),
            "title": "封面图",
            "tags": ["封面", "#小红书"],
            "source": "manual",
            "source_platform": "xiaohongshu",
        },
    )
    assert img_resp.status_code == 200
    img_item = img_resp.json()["item"]
    assert img_item["kind"] == "image"
    assert img_item["width"] == 320 and img_item["height"] == 480
    assert img_item["tags"] == ["封面", "小红书"]

    # Multipart 流式上传 MP4 视频
    mp4_bytes = _make_mp4_bytes(120)
    vid_resp = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("demo.mp4", mp4_bytes, "video/mp4")},
        data={"title": "实拍短视频", "tags": "抖音, 日常", "source": "douyin_upload", "source_platform": "douyin"},
    )
    assert vid_resp.status_code == 200
    vid_item = vid_resp.json()["item"]
    assert vid_item["kind"] == "video"
    assert vid_item["mime"] == "video/mp4"

    # Range 206 视频字节分片读取
    range_resp = client.get(vid_item["url"], headers={"Range": "bytes=0-15"})
    assert range_resp.status_code == 206
    assert range_resp.content == mp4_bytes[:16]
    assert range_resp.headers["content-range"] == f"bytes 0-15/{len(mp4_bytes)}"

    # 全量读取 200
    full_resp = client.get(img_item["url"])
    assert full_resp.status_code == 200
    assert full_resp.content == png_bytes

    # 3) 从 Muse 本地 data/media 导入新视频 + 从 b64_json 导入新图片（使用不同字节内容，与上方上传区分）
    fake_muse_dir = tmp_path / "muse_data"
    (fake_muse_dir / "media").mkdir(parents=True)
    muse_mp4_bytes = _make_mp4_bytes(188)
    muse_png_bytes = _make_png_bytes(512, 512)
    (fake_muse_dir / "media" / "muse_clip_01.mp4").write_bytes(muse_mp4_bytes)

    class _FakeMuseSidecar:
        data_dir = fake_muse_dir

    class _FakeProxyMgr:
        muse = _FakeMuseSidecar()

    monkeypatch.setattr("console.routes.media_assets.get_ai_proxy_manager", lambda: _FakeProxyMgr())

    muse_vid = client.post(
        "/api/media_assets/import_from_muse",
        json={"media_url": "/api/ai_proxies/muse/v1/media/muse_clip_01.mp4", "prompt": "秋日枫叶慢镜头"},
    )
    assert muse_vid.status_code == 200
    assert muse_vid.json()["item"]["kind"] == "video"
    assert muse_vid.json()["item"]["source"] == "muse_video"

    muse_img = client.post(
        "/api/media_assets/import_from_muse",
        json={"b64_json": base64.b64encode(muse_png_bytes).decode(), "prompt": "霓虹街头"},
    )
    assert muse_img.status_code == 200
    assert muse_img.json()["item"]["kind"] == "image"
    assert muse_img.json()["item"]["source"] == "muse_image"

    # 列表与统计
    stats_r = client.get("/api/media_assets/stats")
    assert stats_r.status_code == 200
    st_js = stats_r.json()
    assert st_js["total"] == 4 and st_js["images"] == 2 and st_js["videos"] == 2

    # 编辑重命名
    patch_r = client.patch(
        f"/api/media_assets/{img_item['id']}",
        json={"title": "重命名封面", "tags": ["爆款", "种草"]},
    )
    assert patch_r.status_code == 200
    assert patch_r.json()["item"]["title"] == "重命名封面"

    # 4) User B 严格多租户隔离（不可列表、不可读文件、不可改、不可删 User A 素材）
    actor_box["user"] = {"id": "user_b", "username": "bob", "role": "user"}
    assert client.get("/api/media_assets").json()["total"] == 0
    assert client.get(img_item["url"]).status_code == 404
    assert client.patch(f"/api/media_assets/{img_item['id']}", json={"title": "hack"}).status_code == 404
    assert client.delete(f"/api/media_assets/{img_item['id']}").status_code == 404

    # User A 删除自身素材成功
    actor_box["user"] = {"id": "user_a", "username": "alice", "role": "user"}
    del_r = client.delete(f"/api/media_assets/{img_item['id']}")
    assert del_r.status_code == 200
    assert client.get(img_item["url"]).status_code == 404


def test_xhs_media_mirror_and_unified_asset_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    client, actor_box, acct_store, _st = _setup_app(tmp_path, monkeypatch)
    actor_box["user"] = {"id": "user_x", "username": "xhsuser", "role": "user"}

    # 为 user_x 创建小红书托管账号
    xhs_acct = acct_store.add(
        "测试小红书",
        {"web_session": "s1", "a1": "a1"},
        owner_id="user_x",
        platform="xiaohongshu",
    )

    # 通过小红书旧上传接口上传图片 -> 自动镜像进统一素材库
    png_b64 = base64.b64encode(_make_png_bytes(400, 533)).decode()
    up = client.post(
        "/api/platforms/xiaohongshu/media/upload",
        json={"filename": "xhs_cover_demo.png", "data_b64": png_b64},
    )
    assert up.status_code == 200
    item0 = up.json()["items"][0]
    assert item0.get("asset_id", "").startswith("ma_")
    assert item0.get("asset_url", "").startswith("/api/media_assets/ma_")

    # 在统一素材库中可见且来源自动标为 xhs_cover
    vault_items = client.get("/api/media_assets", params={"source": "xhs_cover"}).json()["items"]
    assert len(vault_items) == 1
    assert vault_items[0]["id"] == item0["asset_id"]

    # 同时往统一素材库传一个 MP4 视频，验证小红书发布拒绝视频但允许统一素材库图片
    vid_up = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("clip.mp4", _make_mp4_bytes(), "video/mp4")},
    ).json()["item"]

    bad_pub = client.post(
        "/api/platforms/xiaohongshu/publish",
        json={
            "account_id": xhs_acct.account_id,
            "title": "标题",
            "content": "正文",
            "images": [vid_up["url"]],
        },
    )
    assert bad_pub.status_code == 400
    assert "仅支持图片" in bad_pub.json()["detail"]

    # Mock 小红书协议会话，验证传入统一素材库图片 URL 可直接发布
    captured: Dict[str, Any] = {}

    class _FakeXhsSess:
        async def publish_note(self, **kw: Any) -> Dict[str, Any]:
            captured.update(kw)
            return {"ok": True, "note_id": "note_ok_1", "share_link": "https://www.xiaohongshu.com/explore/note_ok_1", "detail": "ok"}

    class _FakeXhsMgr:
        async def get_session(self, **kw: Any):
            return _FakeXhsSess()

    monkeypatch.setattr("console.routes.xhs_studio.get_xhs_protocol_manager", lambda: _FakeXhsMgr())
    monkeypatch.setattr("console.routes.xhs_studio._check_user_quota", lambda *a, **k: None)

    ok_pub = client.post(
        "/api/platforms/xiaohongshu/publish",
        json={
            "account_id": xhs_acct.account_id,
            "title": "跨库选图测试",
            "content": "从全平台统一素材库直接发布",
            "images": [item0["asset_url"]],
        },
    )
    assert ok_pub.status_code == 200
    assert ok_pub.json()["ok"] is True
    assert len(captured["image_paths"]) == 1
    assert Path(captured["image_paths"][0]).is_file()


def test_douyin_publish_video_image_text_daily_and_idor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    client, actor_box, acct_store, _st = _setup_app(tmp_path, monkeypatch)

    # 1) 匿名访问全部 401
    for method, path, payload in (
        ("GET", "/api/platforms/douyin/publish/status", None),
        ("POST", "/api/platforms/douyin/publish/ai_copy", {"topic": "测试"}),
        ("POST", "/api/platforms/douyin/publish/submit", {"publish_type": "video", "media_asset_ids": ["ma_1234567890ab"]}),
        ("GET", "/api/platforms/douyin/publish/history", None),
        ("GET", "/api/platforms/douyin/publish/drafts", None),
        ("POST", "/api/platforms/douyin/publish/drafts", {"title": "草稿"}),
    ):
        r = client.request(method, path, json=payload) if payload is not None else client.request(method, path)
        assert r.status_code == 401, f"{method} {path} -> {r.status_code}"

    # 准备多租户账号
    dy_a = acct_store.add("Alice抖音", {"sessionid": "ck_a", "UIFID": "u_a"}, owner_id="user_a", platform="douyin")
    dy_b = acct_store.add("Bob抖音", {"sessionid": "ck_b", "UIFID": "u_b"}, owner_id="user_b", platform="douyin")
    xhs_a = acct_store.add("Alice小红书", {"web_session": "xs_a"}, owner_id="user_a", platform="xiaohongshu")

    monkeypatch.setattr("console.routes.douyin_publish._check_user_quota", lambda *a, **k: None)

    # User A 上传 1 个视频 + 2 张图片，User B 上传 1 张图片
    actor_box["user"] = {"id": "user_b", "username": "bob", "role": "user"}
    b_img = client.post(
        "/api/media_assets/upload",
        json={"filename": "b.png", "data_b64": base64.b64encode(_make_png_bytes()).decode()},
    ).json()["item"]

    actor_box["user"] = {"id": "user_a", "username": "alice", "role": "user"}
    a_vid = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("a.mp4", _make_mp4_bytes(), "video/mp4")},
    ).json()["item"]
    a_img1 = client.post(
        "/api/media_assets/upload",
        json={"filename": "a1.png", "data_b64": base64.b64encode(_make_png_bytes()).decode()},
    ).json()["item"]
    a_img2 = client.post(
        "/api/media_assets/upload",
        json={"filename": "a2.png", "data_b64": base64.b64encode(_make_png_bytes()).decode()},
    ).json()["item"]

    # 2) 状态接口：禁止跨租户账号 (403) & 禁止非抖音平台账号 (400)
    st_ok = client.get("/api/platforms/douyin/publish/status", params={"live_check": "false"})
    assert st_ok.status_code == 200
    assert [a["account_id"] for a in st_ok.json()["accounts"]] == [dy_a.account_id]

    assert client.get(
        "/api/platforms/douyin/publish/status",
        params={"account_id": dy_b.account_id, "live_check": "false"},
    ).status_code == 403

    assert client.get(
        "/api/platforms/douyin/publish/status",
        params={"account_id": xhs_a.account_id, "live_check": "false"},
    ).status_code == 400

    # 3) AI 抖音文案生成：无可用大模型时必须 fail-closed（绝不返回伪造模板文案）
    for pt in ("video", "image_text", "daily"):
        cp = client.post(
            "/api/platforms/douyin/publish/ai_copy",
            json={"topic": "【自动切片】秋季极简穿搭 · 12-21 13:16", "publish_type": pt},
        )
        assert cp.status_code == 200
        js = cp.json()
        assert js["ok"] is False
        assert js["used_llm"] is False
        assert js["parsed"] is None
        assert js["compliance"] is None
        assert js["error_kind"] == "llm_unavailable"
        assert js["error"]

    # 4) 严格媒体类型与跨租户素材拦截
    # 跨租户素材 -> 404
    assert client.post(
        "/api/platforms/douyin/publish/submit",
        json={"account_id": dy_a.account_id, "publish_type": "image_text", "media_asset_ids": [b_img["id"]]},
    ).status_code == 404
    # 跨租户账号 -> 403
    assert client.post(
        "/api/platforms/douyin/publish/submit",
        json={"account_id": dy_b.account_id, "publish_type": "video", "media_asset_ids": [a_vid["id"]]},
    ).status_code == 403
    # 视频模式传图片 -> 400
    assert client.post(
        "/api/platforms/douyin/publish/submit",
        json={"account_id": dy_a.account_id, "publish_type": "video", "media_asset_ids": [a_img1["id"]]},
    ).status_code == 400
    # 图文模式传视频 -> 400
    assert client.post(
        "/api/platforms/douyin/publish/submit",
        json={"account_id": dy_a.account_id, "publish_type": "image_text", "media_asset_ids": [a_vid["id"]]},
    ).status_code == 400
    # 日常模式混传视频+图片 -> 400
    assert client.post(
        "/api/platforms/douyin/publish/submit",
        json={"account_id": dy_a.account_id, "publish_type": "daily", "media_asset_ids": [a_vid["id"], a_img1["id"]]},
    ).status_code == 400

    # 5) 正常提交 video / image_text / daily（Mock 创作者发布引擎）
    calls: List[Dict[str, Any]] = []

    async def _fake_publish(**kw: Any) -> Dict[str, Any]:
        calls.append(kw)
        idx = len(calls)
        return {
            "ok": True,
            "need_verify": False,
            "aweme_id": f"740000000{idx}",
            "share_link": f"https://www.douyin.com/video/740000000{idx}",
            "detail": f"mock submitted #{idx}",
        }

    monkeypatch.setattr(dy_pub, "publish_to_douyin_creator", _fake_publish)

    # 5a) 视频 + 封面
    r_vid = client.post(
        "/api/platforms/douyin/publish/submit",
        json={
            "account_id": dy_a.account_id,
            "publish_type": "video",
            "title": "实拍测评",
            "content": "三步搞定",
            "tags": ["测评", "#干货"],
            "media_asset_ids": [a_vid["id"]],
            "cover_asset_id": a_img1["id"],
            "visibility": "仅自己可见",
        },
    )
    assert r_vid.status_code == 200 and r_vid.json()["ok"] is True
    assert calls[-1]["publish_type"] == "video"
    assert calls[-1]["cover_path"] and Path(calls[-1]["cover_path"]).is_file()

    # 5b) 图文多图
    r_it = client.post(
        "/api/platforms/douyin/publish/submit",
        json={
            "account_id": dy_a.account_id,
            "publish_type": "image_text",
            "title": "图文合集",
            "content": "左滑看详情",
            "tags": ["图文来了"],
            "media_asset_ids": [a_img1["id"], a_img2["id"]],
            "visibility": "公开可见",
        },
    )
    assert r_it.status_code == 200 and r_it.json()["ok"] is True
    assert len(calls[-1]["file_paths"]) == 2

    # 5c) 日常 (24h)
    r_dy = client.post(
        "/api/platforms/douyin/publish/submit",
        json={
            "account_id": dy_a.account_id,
            "publish_type": "daily",
            "title": "今天随手拍",
            "content": "周末好天气",
            "tags": ["随手拍"],
            "media_asset_ids": [a_img2["id"]],
            "visibility": "仅互关好友可见",
        },
    )
    assert r_dy.status_code == 200 and r_dy.json()["ok"] is True
    assert calls[-1]["is_daily"] is True

    # 6) 历史记录按类型筛选 + 租户隔离
    hist_all = client.get("/api/platforms/douyin/publish/history").json()["items"]
    assert len(hist_all) == 3
    hist_daily = client.get("/api/platforms/douyin/publish/history", params={"publish_type": "daily"}).json()["items"]
    assert len(hist_daily) == 1 and hist_daily[0]["is_daily"] is True

    # 7) 草稿箱 CRUD + 跨租户隔离
    d_create = client.post(
        "/api/platforms/douyin/publish/drafts",
        json={
            "publish_type": "image_text",
            "title": "待发图文草稿",
            "content": "正文草稿",
            "tags": ["草稿"],
            "media_asset_ids": [a_img1["id"]],
        },
    )
    assert d_create.status_code == 200
    did = d_create.json()["draft"]["id"]

    d_upd = client.post(
        "/api/platforms/douyin/publish/drafts",
        json={"id": did, "publish_type": "daily", "title": "改成日常草稿", "media_asset_ids": [a_img1["id"]]},
    )
    assert d_upd.status_code == 200 and d_upd.json()["draft"]["publish_type"] == "daily"

    # User B 看不到 User A 的历史与草稿，且不可改/删 User A 草稿
    actor_box["user"] = {"id": "user_b", "username": "bob", "role": "user"}
    assert len(client.get("/api/platforms/douyin/publish/history").json()["items"]) == 0
    assert len(client.get("/api/platforms/douyin/publish/drafts").json()["items"]) == 0
    assert client.post("/api/platforms/douyin/publish/drafts", json={"id": did, "title": "hack"}).status_code == 404
    assert client.delete(f"/api/platforms/douyin/publish/drafts/{did}").status_code == 404

    # User A 正常删除草稿
    actor_box["user"] = {"id": "user_a", "username": "alice", "role": "user"}
    assert client.delete(f"/api/platforms/douyin/publish/drafts/{did}").status_code == 200
    assert len(client.get("/api/platforms/douyin/publish/drafts").json()["items"]) == 0


def test_muse_oneclick_image_text_and_video_multitenant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """验证 Muse 一键图文 / 一键视频、零账号禁启守卫、自动归档素材库及任务跨租户防越权。"""
    import json as _json

    client, actor_box, _acct_store, _st = _setup_app(tmp_path, monkeypatch)

    # 匿名访问全部 401
    for method, path, payload in (
        ("GET", "/api/media_assets/muse/readiness", None),
        ("POST", "/api/media_assets/muse/generate_image_text", {"topic": "测试"}),
        ("POST", "/api/media_assets/muse/generate_video", {"topic": "测试"}),
        ("GET", "/api/media_assets/muse/video_job/job_123", None),
    ):
        r = client.request(method, path, json=payload) if payload is not None else client.request(method, path)
        assert r.status_code == 401

    actor_box["user"] = {"id": "user_m1", "username": "muse_alice", "role": "user"}

    # 1) 零账号守卫：accounts_count=0 时绝不允许启动反代，返回 ready=False & 503
    start_called = {"n": 0}
    fake_media_dir = tmp_path / "muse_runtime_data" / "media"
    fake_media_dir.mkdir(parents=True)
    (fake_media_dir / "gen_1.png").write_bytes(_make_png_bytes(540, 720))
    (fake_media_dir / "gen_2.png").write_bytes(_make_png_bytes(540, 720))
    (fake_media_dir / "cov_1.png").write_bytes(_make_png_bytes(540, 720))
    (fake_media_dir / "vid_1.mp4").write_bytes(_make_mp4_bytes(200))

    class _FakeMuseSidecar:
        def __init__(self, accts: int):
            self.accts = accts
            self.running = accts > 0
            self.data_dir = tmp_path / "muse_runtime_data"
            self.img_call = 0
            self.poll_call = 0

        def status(self):
            return {
                "running": self.running,
                "accounts_count": self.accts,
                "driver": "mock",
            }

        async def start(self):
            start_called["n"] += 1
            self.running = True
            return self.status()

        async def request(self, method: str, path: str, **kw: Any):
            if path == "/v1/chat/completions":
                user_txt = str((kw.get("json_body") or {}).get("messages", [{}])[-1].get("content", ""))
                if "短视频" in user_txt:
                    body = {
                        "choices": [
                            {
                                "message": {
                                    "content": _json.dumps(
                                        {
                                            "title": "Muse雨夜实拍大片",
                                            "content": "一条Muse直出短视频测试正文",
                                            "tags": ["Muse", "雨夜氛围"],
                                            "video_prompt": "cinematic neon rain night",
                                            "cover_prompt": "neon night poster",
                                            "hook_tip": "前3秒强反差",
                                        },
                                        ensure_ascii=False,
                                    )
                                }
                            }
                        ]
                    }
                else:
                    body = {
                        "choices": [
                            {
                                "message": {
                                    "content": _json.dumps(
                                        {
                                            "title": "Muse出租屋改造灵感",
                                            "content": "Muse一键生成的干货正文",
                                            "tags": ["租房改造", "极简家居"],
                                            "image_prompts": ["cozy room shot 1", "warm lamp shot 2"],
                                            "hook_tip": "首图强对比",
                                        },
                                        ensure_ascii=False,
                                    )
                                }
                            }
                        ]
                    }
                return 200, {"content-type": "application/json"}, _json.dumps(body).encode("utf-8")

            if path == "/v1/images/generations":
                self.img_call += 1
                fname = "gen_1.png" if self.img_call == 1 else ("gen_2.png" if self.img_call == 2 else "cov_1.png")
                return (
                    200,
                    {"content-type": "application/json"},
                    _json.dumps({"data": [{"url": f"/v1/media/{fname}", "revised_prompt": "ok"}]}).encode("utf-8"),
                )

            if method == "POST" and path == "/v1/videos":
                return (
                    200,
                    {"content-type": "application/json"},
                    _json.dumps({"id": "muse_vid_job_001", "status": "processing", "progress": 0.25}).encode("utf-8"),
                )

            if method == "GET" and path == "/v1/videos/muse_vid_job_001":
                self.poll_call += 1
                if self.poll_call == 1:
                    return (
                        200,
                        {"content-type": "application/json"},
                        _json.dumps({"id": "muse_vid_job_001", "status": "processing", "progress": 0.6}).encode("utf-8"),
                    )
                return (
                    200,
                    {"content-type": "application/json"},
                    _json.dumps(
                        {
                            "id": "muse_vid_job_001",
                            "status": "completed",
                            "progress": 1.0,
                            "result": {"url": "/v1/media/vid_1.mp4"},
                        }
                    ).encode("utf-8"),
                )

            return 404, {}, b"{}"

    zero_muse = _FakeMuseSidecar(accts=0)
    monkeypatch.setattr("console.muse_creator.get_ai_proxy_manager", lambda: type("M", (), {"muse": zero_muse})())

    r_rd0 = client.get("/api/media_assets/muse/readiness")
    assert r_rd0.status_code == 200 and r_rd0.json()["ready"] is False
    r_refuse = client.post("/api/media_assets/muse/generate_image_text", json={"topic": "测试", "image_count": 2})
    assert r_refuse.status_code == 503
    assert start_called["n"] == 0  # 零账号严禁拉起反代

    # 2) 绑定账号后：一键生成图文（2 张图自动入素材库）
    ready_muse = _FakeMuseSidecar(accts=1)
    monkeypatch.setattr("console.muse_creator.get_ai_proxy_manager", lambda: type("M", (), {"muse": ready_muse})())

    r_rd1 = client.get("/api/media_assets/muse/readiness")
    assert r_rd1.status_code == 200 and r_rd1.json()["ready"] is True

    r_it = client.post(
        "/api/media_assets/muse/generate_image_text",
        json={"platform": "xiaohongshu", "topic": "10平出租屋改造", "image_count": 2, "image_size": "3:4"},
    )
    assert r_it.status_code == 200
    it_js = r_it.json()
    assert it_js["ok"] is True
    assert it_js["title"] == "Muse出租屋改造灵感"
    assert len(it_js["assets"]) == 2
    assert all(a["source"] == "muse_image" for a in it_js["assets"])

    # 3) 一键生成视频（含封面自动入库 + 异步轮询自动幂等归档 MP4 + 跨租户 403 拦截）
    r_vid = client.post(
        "/api/media_assets/muse/generate_video",
        json={"platform": "douyin", "topic": "雨夜东京实拍", "video_size": "9:16", "duration": 5, "generate_cover": True},
    )
    assert r_vid.status_code == 200
    v_js = r_vid.json()
    assert v_js["task_id"] == "muse_vid_job_001"
    assert v_js["cover_asset"] is not None and v_js["cover_asset"]["kind"] == "image"

    # 首次轮询 processing
    p1 = client.get("/api/media_assets/muse/video_job/muse_vid_job_001")
    assert p1.status_code == 200 and p1.json()["status"] == "processing" and p1.json()["asset"] is None

    # User B 越权轮询 User A 的视频任务 -> 403
    actor_box["user"] = {"id": "user_m2", "username": "muse_bob", "role": "user"}
    assert client.get("/api/media_assets/muse/video_job/muse_vid_job_001").status_code == 403

    # User A 第二次轮询完成 -> 自动归档 MP4 到素材库
    actor_box["user"] = {"id": "user_m1", "username": "muse_alice", "role": "user"}
    p2 = client.get("/api/media_assets/muse/video_job/muse_vid_job_001")
    assert p2.status_code == 200
    p2_js = p2.json()
    assert p2_js["status"] == "completed"
    assert p2_js["asset"] is not None and p2_js["asset"]["kind"] == "video" and p2_js["asset"]["source"] == "muse_video"
    first_asset_id = p2_js["asset"]["id"]

    # 第三次轮询幂等返回同一个已归档素材（不重复写入素材库）
    p3 = client.get("/api/media_assets/muse/video_job/muse_vid_job_001")
    assert p3.status_code == 200 and p3.json()["asset"]["id"] == first_asset_id


def test_xhs_video_publish_and_douyin_ai_enhancements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """验证小红书视频笔记发布与抖音 AI 标题裂变/精修/合规/全发布参数。"""
    client, actor_box, acct_store, _st = _setup_app(tmp_path, monkeypatch)
    monkeypatch.setattr("console.routes.xhs_studio._check_user_quota", lambda *a, **k: None)
    monkeypatch.setattr("console.routes.douyin_publish._check_user_quota", lambda *a, **k: None)

    xhs_a = acct_store.add("XHS视频号", {"web_session": "ws_1", "a1": "a1"}, owner_id="u_v", platform="xiaohongshu")
    dy_a = acct_store.add("DY全量号", {"sessionid": "ck_1", "UIFID": "u1"}, owner_id="u_v", platform="douyin")

    # User B 传一个视频（验证跨租户 404）
    actor_box["user"] = {"id": "u_other", "username": "other", "role": "user"}
    other_vid = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("other.mp4", _make_mp4_bytes(), "video/mp4")},
    ).json()["item"]

    # User A 传 1 个视频 + 1 张封面图
    actor_box["user"] = {"id": "u_v", "username": "creator", "role": "user"}
    my_vid = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("v.mp4", _make_mp4_bytes(), "video/mp4")},
    ).json()["item"]
    my_cov = client.post(
        "/api/media_assets/upload",
        json={"filename": "cov.png", "data_b64": base64.b64encode(_make_png_bytes()).decode()},
    ).json()["item"]

    # 1) 小红书视频笔记：拒绝跨租户视频(404)、拒绝拿图片当视频(400)
    assert client.post(
        "/api/platforms/xiaohongshu/publish",
        json={"account_id": xhs_a.account_id, "note_type": "video", "title": "视频", "video": other_vid["url"]},
    ).status_code == 404
    assert client.post(
        "/api/platforms/xiaohongshu/publish",
        json={"account_id": xhs_a.account_id, "note_type": "video", "title": "视频", "video": my_cov["url"]},
    ).status_code == 400

    # Mock publish_video_note 验证成功路径
    xhs_vid_calls: List[Dict[str, Any]] = []

    class _FakeXhsSess:
        async def publish_video_note(self, **kw: Any):
            xhs_vid_calls.append(kw)
            return {"ok": True, "need_verify": False, "note_id": "xhs_vid_99", "share_link": "https://www.xiaohongshu.com/explore/xhs_vid_99", "detail": "ok"}

    monkeypatch.setattr(
        "console.routes.xhs_studio.get_xhs_protocol_manager",
        lambda: type("M", (), {"get_session": staticmethod(lambda **kw: asyncio.sleep(0, result=_FakeXhsSess()))})(),
    )
    import asyncio

    r_xv = client.post(
        "/api/platforms/xiaohongshu/publish",
        json={
            "account_id": xhs_a.account_id,
            "note_type": "video",
            "title": "小红书视频实测",
            "content": "Muse生成视频直接发布",
            "video": my_vid["url"],
            "cover_image": my_cov["url"],
            "location": "上海安福路",
            "tags": ["生活日常"],
        },
    )
    assert r_xv.status_code == 200
    assert r_xv.json()["ok"] is True and r_xv.json()["via"] == "creator_video" and r_xv.json()["note_type"] == "video"
    assert len(xhs_vid_calls) == 1 and xhs_vid_calls[0]["location"] == "上海安福路"
    assert Path(xhs_vid_calls[0]["video_path"]).is_file() and Path(xhs_vid_calls[0]["cover_path"]).is_file()

    # 2) 抖音 AI 标题裂变 / 6 模式精修：无可用大模型时 fail-closed；合规体检使用抖音 30 字规则
    r_titles = client.post(
        "/api/platforms/douyin/publish/titles",
        json={"topic": "秋季显瘦穿搭", "publish_type": "video", "count": 5},
    )
    assert r_titles.status_code == 200
    assert r_titles.json()["ok"] is False and r_titles.json()["used_llm"] is False
    assert r_titles.json()["error_kind"] == "llm_unavailable"

    r_comp = client.post(
        "/api/platforms/douyin/publish/compliance",
        json={"title": "全网最低绝对第一神器", "content": "加微信立刻根治"},
    )
    assert r_comp.status_code == 200 and r_comp.json()["hit_count"] >= 1

    # 26 字标题在抖音（≤30字）下不应触发超长提醒
    r_comp_26 = client.post(
        "/api/platforms/douyin/publish/compliance",
        json={"title": "一" * 26, "content": "正常测试正文"},
    )
    assert r_comp_26.status_code == 200 and r_comp_26.json()["hit_count"] == 0

    r_rw = client.post(
        "/api/platforms/douyin/publish/rewrite",
        json={"title": "全网最低绝对第一神器", "content": "100%最好用，快加微信", "mode": "safe_fix"},
    )
    assert r_rw.status_code == 200
    assert r_rw.json()["ok"] is False and r_rw.json()["used_llm"] is False
    assert r_rw.json()["error_kind"] == "llm_unavailable"

    # 2b) 模拟可用大模型：验证清洗主题前缀/时间戳、注入关联素材上下文、以及成功返回 30 字抖音合规结果
    captured_prompts: List[str] = []

    class _FakeRouter:
        async def chat(self, messages, **kw):
            captured_prompts.append(str(messages[-1]["content"]))
            return {
                "model": "mock-llm",
                "content": (
                    '{"title":"二十六个字以内的测试抖音标题一二三四五",'
                    '"content":"结合真实素材上下文生成的抖音正文",'
                    '"tags":["实测","复盘"],"hook_tip":"前3秒抛亮点"}'
                ),
            }

    monkeypatch.setattr("console.llm_router.get_router", lambda: _FakeRouter())
    r_ai_ok = client.post(
        "/api/platforms/douyin/publish/ai_copy",
        json={
            "topic": "【整晚复盘】主播战果剪辑 · 12-21 13:16",
            "publish_type": "video",
            "media_asset_ids": [my_vid["id"]],
            "media_context": "整晚复盘摘要：三局连胜高能反转",
        },
    )
    assert r_ai_ok.status_code == 200
    ai_js = r_ai_ok.json()
    assert ai_js["ok"] is True and ai_js["used_llm"] is True and ai_js["model"] == "mock-llm"
    assert "【整晚复盘】" not in captured_prompts[-1]
    assert "12-21 13:16" not in captured_prompts[-1]
    assert "主播战果剪辑" in captured_prompts[-1]
    assert "三局连胜高能反转" in captured_prompts[-1]
    assert ai_js["compliance"]["ok"] is True

    # 3) 抖音发布完整透传 location / is_original / allow_comment / allow_save
    dy_calls: List[Dict[str, Any]] = []

    async def _fake_dy_pub(**kw: Any):
        dy_calls.append(kw)
        return {"ok": True, "need_verify": False, "aweme_id": "74123456", "share_link": "https://www.douyin.com/video/74123456", "detail": "ok"}

    monkeypatch.setattr(dy_pub, "publish_to_douyin_creator", _fake_dy_pub)

    r_dp = client.post(
        "/api/platforms/douyin/publish/submit",
        json={
            "account_id": dy_a.account_id,
            "publish_type": "video",
            "title": "全量参数测试",
            "content": "测试正文",
            "media_asset_ids": [my_vid["id"]],
            "cover_asset_id": my_cov["id"],
            "location": "北京三里屯",
            "is_original": True,
            "allow_comment": False,
            "allow_save": False,
        },
    )
    assert r_dp.status_code == 200 and r_dp.json()["ok"] is True
    assert dy_calls[-1]["location"] == "北京三里屯"
    assert dy_calls[-1]["is_original"] is True
    assert dy_calls[-1]["allow_comment"] is False
    assert dy_calls[-1]["allow_save"] is False


def test_unified_publish_flow_preflight_all_platforms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """验证全平台（抖音 / 小红书 / B站 / 快手 / 视频号）统一 4 步前置门禁与逐步解锁逻辑。"""
    client, actor_box, acct_store, _st = _setup_app(tmp_path, monkeypatch)

    # 1) 匿名 401
    assert client.get("/api/publish/schema").status_code == 401
    assert client.post("/api/publish/preflight", json={"platform": "douyin"}).status_code == 401

    # 2) Schema 涵盖全部 5 个平台且统一 4 步顺序
    actor_box["user"] = {"id": "u_pf", "username": "pf_user", "role": "user"}
    sc = client.get("/api/publish/schema")
    assert sc.status_code == 200
    sc_js = sc.json()
    assert sc_js["steps_order"] == ["account", "media", "copy", "publish"]
    for plat in ("douyin", "xiaohongshu", "bilibili", "kuaishou", "wechat_channels"):
        assert plat in sc_js["platforms"]

    # 准备测试视频与跨租户账号
    vid = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("demo.mp4", _make_mp4_bytes(), "video/mp4")},
    ).json()["item"]
    other_bili = acct_store.add("他人B站号", {"SESSDATA": "s_other"}, owner_id="u_other", platform="bilibili")

    # 3) 跨租户账号 IDOR -> 403
    assert client.post(
        "/api/publish/preflight",
        json={"platform": "bilibili", "publish_type": "video", "account_id": other_bili.account_id},
    ).status_code == 403

    # 4) 逐步前置门禁验证（以 B站视频发布为例，所有平台同逻辑）：
    # 阶段 A：无账号 -> 第 1 步未完成，第 2/3/4 步全锁定
    r0 = client.post(
        "/api/publish/preflight",
        json={"platform": "bilibili", "publish_type": "video", "media_refs": [vid["id"]], "title": "好标题"},
    ).json()
    assert r0["can_publish"] is False
    assert r0["first_blocking_step"] == "account"
    assert [s["unlocked"] for s in r0["steps"]] == [True, False, False, False]

    # 阶段 B：绑定 B站账号，但未给视频 -> 第 1 步完成，第 2 步解锁，第 3/4 步锁定
    my_bili = acct_store.add("我的B站号", {"SESSDATA": "s_mine"}, owner_id="u_pf", platform="bilibili")
    r1 = client.post(
        "/api/publish/preflight",
        json={"platform": "bilibili", "publish_type": "video", "account_id": my_bili.account_id, "title": "好标题"},
    ).json()
    assert r1["can_publish"] is False
    assert r1["first_blocking_step"] == "media"
    assert [s["done"] for s in r1["steps"]] == [True, False, False, False]
    assert [s["unlocked"] for s in r1["steps"]] == [True, True, False, False]

    # 阶段 C：补齐视频，但正文含高危违禁词（level == danger）-> 第 1/2 步完成，第 3 步阻塞，第 4 步锁定
    r2 = client.post(
        "/api/publish/preflight",
        json={
            "platform": "bilibili",
            "publish_type": "video",
            "account_id": my_bili.account_id,
            "media_refs": [vid["id"]],
            "title": "全网最低绝对第一神器",
            "content": "100%根治包治百病，立刻加微信私信我购买",
        },
    ).json()
    assert r2["can_publish"] is False
    assert r2["first_blocking_step"] == "copy"
    assert [s["unlocked"] for s in r2["steps"]] == [True, True, True, False]

    # 阶段 D：修正为合规文案，但给非法定时（30分钟后）-> 第 1/2/3 步完成，第 4 步解锁但定时未通过
    bj = timezone(timedelta(hours=8))
    bad_sched = (datetime.now(bj) + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M")
    r3 = client.post(
        "/api/publish/preflight",
        json={
            "platform": "bilibili",
            "publish_type": "video",
            "account_id": my_bili.account_id,
            "media_refs": [vid["id"]],
            "title": "秋季极简桌面改造实拍分享",
            "content": "分享一下我的书桌布置思路，欢迎弹幕交流！",
            "visibility": "公开可见",
            "schedule_at": bad_sched,
        },
    ).json()
    assert r3["can_publish"] is False
    assert r3["first_blocking_step"] == "publish"
    assert [s["unlocked"] for s in r3["steps"]] == [True, True, True, True]
    assert [s["done"] for s in r3["steps"]] == [True, True, True, False]

    # 阶段 E：定时改为合法（+4h）-> 4 步全部通过，can_publish=True
    good_sched = (datetime.now(bj) + timedelta(hours=4)).strftime("%Y-%m-%d %H:%M")
    r4 = client.post(
        "/api/publish/preflight",
        json={
            "platform": "bilibili",
            "publish_type": "video",
            "account_id": my_bili.account_id,
            "media_refs": [vid["id"]],
            "title": "秋季极简桌面改造实拍分享",
            "content": "分享一下我的书桌布置思路，欢迎弹幕交流！",
            "visibility": "公开可见",
            "schedule_at": good_sched,
        },
    ).json()
    assert r4["can_publish"] is True
    assert r4["first_blocking_step"] is None
    assert [s["done"] for s in r4["steps"]] == [True, True, True, True]


def test_media_assets_sha256_dedup_check_hash_concurrency_and_legacy_backfill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import asyncio
    import hashlib

    client, actor_box, _acct_store, st = _setup_app(tmp_path, monkeypatch)

    # 1) 匿名调用 check_hash 必须 401
    assert client.post("/api/media_assets/check_hash", json={"sha256": "a" * 64}).status_code == 401

    actor_box["user"] = {"id": "dedup_user_a", "username": "alice", "role": "user"}
    vid_bytes = _make_mp4_bytes(256)
    vid_hash = hashlib.sha256(vid_bytes).hexdigest()

    # 2) 上传前查重：库内尚无该哈希
    pre0 = client.post("/api/media_assets/check_hash", json={"sha256": vid_hash})
    assert pre0.status_code == 200
    assert pre0.json()["matched_count"] == 0

    # 3) 首次二进制流式上传 -> 新建记录，deduplicated=False
    u1 = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("first_clip.mp4", vid_bytes, "video/mp4")},
        data={"title": "原始视频", "source": "manual", "source_platform": "douyin"},
    )
    assert u1.status_code == 200
    j1 = u1.json()
    assert j1["deduplicated"] is False
    first_id = j1["item"]["id"]
    assert j1["item"]["sha256"] == vid_hash

    # 4) 再次上传相同字节（哪怕换了文件名）-> 命中去重，返回相同 asset_id 且不新增文件/记录
    u2 = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("renamed_copy.mp4", vid_bytes, "video/mp4")},
        data={"title": "重命名副本", "source": "manual", "source_platform": "xiaohongshu"},
    )
    assert u2.status_code == 200
    j2 = u2.json()
    assert j2["deduplicated"] is True
    assert j2["item"]["id"] == first_id
    assert client.get("/api/media_assets/stats").json()["total"] == 1
    owner_dir = ml_mod.safe_owner_dir("dedup_user_a")
    assert len(list(owner_dir.rglob("ma_*"))) == 1
    assert len(list((owner_dir / "manual").glob("ma_*"))) == 1

    # 5) 上传前秒传预检命中该租户，但对其他租户完全隔离
    pre1 = client.post("/api/media_assets/check_hash", json={"hashes": [vid_hash]})
    assert pre1.status_code == 200
    assert pre1.json()["matched_count"] == 1
    assert pre1.json()["existing"][vid_hash]["id"] == first_id

    actor_box["user"] = {"id": "dedup_user_b", "username": "bob", "role": "user"}
    pre_b = client.post("/api/media_assets/check_hash", json={"sha256": vid_hash})
    assert pre_b.status_code == 200
    assert pre_b.json()["matched_count"] == 0

    # 6) 同一租户高并发异步同时上传相同图片 -> 原子锁保证只落盘 1 份
    png_bytes = _make_png_bytes(640, 853)

    async def _concurrent_saves():
        return await asyncio.gather(
            *[
                ml_mod.save_media_asset("dedup_user_b", png_bytes, f"same_{i}.png")
                for i in range(5)
            ]
        )

    results = asyncio.run(_concurrent_saves())
    ids = {r["id"] for r in results}
    assert len(ids) == 1
    assert sum(1 for r in results if not r.get("deduplicated")) == 1
    assert sum(1 for r in results if r.get("deduplicated")) == 4

    # 7) 兼容旧记录惰性回填：清空数据库中的 sha256 列后重传同字节，依然精准去重并回填 sha256
    the_id = next(iter(ids))
    st._conn.execute("UPDATE media_assets SET sha256='' WHERE id=?", (the_id,))
    st._conn.commit()
    res_legacy = asyncio.run(ml_mod.save_media_asset("dedup_user_b", png_bytes, "legacy_reupload.png"))
    assert res_legacy["id"] == the_id
    assert res_legacy["deduplicated"] is True
    assert st.media_asset_get("dedup_user_b", the_id)["sha256"] == hashlib.sha256(png_bytes).hexdigest()
