# -*- coding: utf-8 -*-
"""小红书协议引擎、AI 创作工坊与多租户路由集成离线测试。"""
from __future__ import annotations

import asyncio
import base64
import json
import struct
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from console import accounts as acc_mod
from console import auth as auth_mod
from console import store as store_mod
from console.platforms import xhs_protocol, xhs_sign, xhs_studio
from console.routes.xhs_studio import router as xhs_router


def _make_png_bytes(width: int = 128, height: int = 256) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"


def _make_gif_bytes(width: int = 320, height: int = 240) -> bytes:
    return b"GIF89a" + struct.pack("<HH", width, height) + b"\x00\x00\x00\x00\x00\x00"


def _make_jpeg_bytes(width: int = 640, height: int = 480) -> bytes:
    # SOI + SOF0 (length 11, precision 8, height, width, components) + EOI
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 3) + b"\x01\x11\x00"
    return b"\xff\xd8" + sof0 + b"\xff\xd9"


def _make_webp_vp8x_bytes(width: int = 800, height: int = 600) -> bytes:
    w_m1 = (width - 1).to_bytes(3, "little")
    h_m1 = (height - 1).to_bytes(3, "little")
    return b"RIFF\x24\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00" + w_m1 + h_m1


# ---------------- 1. xhs_sign 基线与版本漂移测试 ----------------


def test_xhs_sign_baseline_and_drift():
    qr_path = "/api/sns/web/v1/login/qrcode/create"
    qr_body = {"qr_type": 1}
    qr_u = "f6a462b6b0226d11b4c461e220029951"

    prep = xhs_sign.prepare(qr_path, qr_body)
    assert prep["body_str"] == '{"qr_type":1}'
    assert prep["u"] == qr_u
    assert prep["body_type"] == "object"

    base_no_ssk = (
        "XYS_2UQhPsHCH0c1+shlHjIj2erjwjQhyoPTqBPT49pjHjIj2eHjwjQgynEDJ74AHj"
        "Ij2ePjwjQTJdPIP/Zlg7+SJB8F8g+FHjIj2ecjwjQ6GfkSG7cjNsQh+aHCHfG9G/c9"
        "PfH9G0ZUP08DP/bj+BPF+0bSP0HIPeHEw/LlHdF="
    )
    base_ssk = (
        "XYS_2UQhPsHCH0c1+shlHjIj2erjwjQhyoPTqBPT49pjHjIj2eHjwjQgynEDJ74AHj"
        "Ij2ePjwjQTJdPIPAZlg7+SJB8F8g+FHjIj2ecjwjQ6GfkSG7cjNsQh+aHCHfG9G/c9"
        "PfH9G0ZUP08DP/bj+BPF+0bSP0HIPeHEw/LlHjIj2eGjwdVj2BYANgm0Ng4SGjHCHf"
        "8Yy9LTq9SdJjQRKc=="
    )
    assert xhs_sign.build_xys_from(prep, "mns0101_selftest") == base_no_ssk
    assert xhs_sign.build_xys(qr_path, qr_body, "mns0101_selftest")[0] == base_no_ssk
    assert (
        xhs_sign.build_xys_from(prep, "mns0301_selftest", ssk_sign="fake-sign")
        == base_ssk
    )

    # x-s-common 解码 + a1 同源校验 + 脱敏
    fake_json = (
        '{"s0":5,"s1":"","x0":"1","x1":"4.4.3","x2":"Linux",'
        '"x3":"xhs-pc-web-next","x4":"6.45.7","x5":"fake-a1-value"}'
    )
    fake_common = xhs_sign.b64_encode_custom(xhs_sign.encode_utf8(fake_json) + [0, 0])
    lp = xhs_sign.live_sign_params(fake_common)
    assert lp == {
        "sign_ver": "4.4.3",
        "platform": "Linux",
        "app_id": "xhs-pc-web-next",
        "web_build": "6.45.7",
        "source": "live",
    }
    chk_ok = xhs_sign.check_xs_common(fake_common, "webId=zz; a1=fake-a1-value")
    assert chk_ok["ok"] is True
    assert chk_ok["x5"] == "fake-a1-…(13)"

    chk_bad = xhs_sign.check_xs_common(fake_common, "a1=other-a1")
    assert chk_bad["ok"] is False

    # 脏值逐字段回退
    dirty_common = xhs_sign.b64_encode_custom(
        xhs_sign.encode_utf8(json.dumps({"x1": "bad", "x2": "Windows", "x3": "xhs\nbad"}))
    )
    lp_dirty = xhs_sign.live_sign_params(dirty_common)
    assert lp_dirty["sign_ver"] == xhs_sign.SIGN_VER
    assert lp_dirty["source"] == "fallback"
    assert lp_dirty["platform"] == "Windows"
    assert lp_dirty["app_id"] == xhs_sign.APP_ID


# ---------------- 2. xhs_protocol 纯函数、图片尺寸与 SSRF 校验 ----------------


def test_xhs_protocol_pure_helpers_and_ssrf():
    # _classify_permit
    r_ok = xhs_protocol.XHSProtocolSession._classify_permit(
        {"code": 0, "data": {"uploadTempPermits": [{"fileIds": ["f1"]}]}}
    )
    assert r_ok["ok"] is True and r_ok["can_publish"] is True

    r_401 = xhs_protocol.XHSProtocolSession._classify_permit(
        {"code": -1, "http_status": 401}
    )
    assert r_401["ok"] is True and r_401["can_publish"] is False

    r_expired = xhs_protocol.XHSProtocolSession._classify_permit(
        {"code": -100, "msg": "登录已过期"}
    )
    assert r_expired["ok"] is True and r_expired["can_publish"] is False

    r_406 = xhs_protocol.XHSProtocolSession._classify_permit(
        {"code": -1, "http_status": 406, "error": "HTTP 406"}
    )
    assert r_406["ok"] is False and r_406["can_publish"] is False

    # parse_schedule
    bj = timezone(timedelta(hours=8))
    valid_dt = (datetime.now(bj) + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")
    ms, err = xhs_protocol.XHSProtocolSession.parse_schedule(valid_dt)
    assert err == "" and ms > 0 and ms % 60000 == 0

    too_soon = (datetime.now(bj) + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M")
    ms_s, err_s = xhs_protocol.XHSProtocolSession.parse_schedule(too_soon)
    assert ms_s == 0 and "1 小时" in err_s

    too_far = (datetime.now(bj) + timedelta(days=20)).strftime("%Y-%m-%dT%H:%M")
    ms_f, err_f = xhs_protocol.XHSProtocolSession.parse_schedule(too_far)
    assert ms_f == 0 and "14 天" in err_f

    # dig_login_info
    assert xhs_protocol.dig_login_info({"data": {"login_info": {"session": "0400xxx"}}}) == {
        "session": "0400xxx"
    }
    assert xhs_protocol.dig_login_info(None) == {}

    # 纯 Python 图片尺寸解析（PNG / GIF / JPEG / WebP）
    assert xhs_protocol.read_image_size(_make_png_bytes(128, 256)) == (128, 256)
    assert xhs_protocol.read_image_size(_make_gif_bytes(320, 240)) == (320, 240)
    assert xhs_protocol.read_image_size(_make_jpeg_bytes(640, 480)) == (640, 480)
    assert xhs_protocol.read_image_size(_make_webp_vp8x_bytes(800, 600)) == (800, 600)

    # 上传域名 SSRF 拦截
    for bad in (
        "127.0.0.1",
        "169.254.169.254",
        "evil.example.com",
        "ros-upload.xiaohongshu.com:8080",
        "ros-upload.xiaohongshu.com/evil",
    ):
        with pytest.raises(ValueError):
            xhs_protocol.assert_safe_upload_host(bad)


def test_xhs_protocol_manager_tenant_isolation():
    mgr = xhs_protocol.XHSProtocolManager(max_sessions=4)

    async def _run():
        s_a = await mgr.get_session(owner_id="user_a", session_key="login")
        s_b = await mgr.get_session(owner_id="user_b", session_key="login")
        assert s_a is not s_b
        assert s_a.owner_id == "user_a"
        assert s_b.owner_id == "user_b"
        await mgr.close_all()

    asyncio.run(_run())


# ---------------- 3. xhs_studio 容错 JSON 与租户隔离图片存储 ----------------


def test_xhs_studio_loose_json_and_storage(tmp_path: Path):
    # 含代码块、未转义正文双引号、裸换行、尾随逗号
    messy = """```json
{
  "title": "租房改造神操作",
  "content": "最绝的是那句"花小钱办大事"
亲测有效！",
  "tags": ["#租房改造", "独居好物",],
  "images": ["图1 改造前对比", "图2 灯光氛围",],
}
```"""
    parsed = xhs_studio.parse_note_json(messy)
    assert parsed["title"] == "租房改造神操作"
    assert "花小钱办大事" in parsed["content"]
    assert "\n" in parsed["content"]
    assert parsed["tags"] == ["租房改造", "独居好物"]
    assert len(parsed["images"]) == 2

    # 选题去重
    a = {"title": "独居租房10平低成本改造", "tags": ["租房改造", "独居"]}
    b = {"title": "独居租房10平低成本改造攻略", "tags": ["租房改造", "独居"]}
    assert xhs_studio.is_similar(a, b) is True

    # 租户隔离图片存储 + 拒绝伪造 HTML
    with pytest.raises(ValueError):
        xhs_studio.save_tenant_image("u1", b"<html><script>alert(1)</script></html>", "x.png", base_dir=tmp_path)

    meta = xhs_studio.save_tenant_image("u1", _make_png_bytes(100, 150), "ok.png", base_dir=tmp_path)
    assert meta["width"] == 100 and meta["height"] == 150
    p1 = xhs_studio.resolve_tenant_image_path("u1", meta["file_id"], base_dir=tmp_path)
    assert p1.is_file()
    with pytest.raises(FileNotFoundError):
        xhs_studio.resolve_tenant_image_path("u2", meta["file_id"], base_dir=tmp_path)
    with pytest.raises(ValueError):
        xhs_studio.resolve_tenant_image_path("u1", "../../etc/passwd", base_dir=tmp_path)


# ---------------- 4. FastAPI 路由端到端与多租户防越权测试 ----------------


def test_xhs_studio_routes_multitenant_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # 隔离临时 SQLite / AccountStore / 上传目录
    st = store_mod.Store(path=str(tmp_path / "test_xhs.db"))
    monkeypatch.setattr(store_mod, "_store", st)
    monkeypatch.setattr(store_mod, "get_store", lambda: st)

    acct_store = acc_mod.AccountStore(path=str(tmp_path / "accounts.enc"))
    monkeypatch.setattr(acc_mod, "store", lambda: acct_store)
    monkeypatch.setattr(xhs_studio, "XHS_UPLOAD_ROOT", tmp_path / "xhs_uploads")

    # 构造带模拟身份切换的最小 FastAPI 应用
    app = FastAPI()
    actor_box: Dict[str, Any] = {"user": None}

    @app.middleware("http")
    async def _inject_actor(request, call_next):
        tok = auth_mod.current_user_var.set(actor_box["user"])
        try:
            return await call_next(request)
        finally:
            auth_mod.current_user_var.reset(tok)

    app.include_router(xhs_router)
    client = TestClient(app)

    # 1) 匿名访问所有端点均返回 401
    for method, path, payload in (
        ("POST", "/api/platforms/xiaohongshu/protocol/qrcode", {}),
        ("POST", "/api/platforms/xiaohongshu/protocol/poll", {"qr_id": "x", "code": "y"}),
        ("POST", "/api/platforms/xiaohongshu/protocol/save", {}),
        ("GET", "/api/platforms/xiaohongshu/publish/capability", None),
        ("POST", "/api/platforms/xiaohongshu/publish", {"title": "t", "images": ["img_1234.png"]}),
        ("GET", "/api/platforms/xiaohongshu/publish/history", None),
        ("GET", "/api/platforms/xiaohongshu/studio/ideas", None),
        ("POST", "/api/platforms/xiaohongshu/studio/ideas", {"domain": "效率"}),
        ("POST", "/api/platforms/xiaohongshu/studio/generate", {"topic": "测试"}),
        ("GET", "/api/platforms/xiaohongshu/media/img_12345678.png", None),
    ):
        resp = client.request(method, path, json=payload) if payload is not None else client.request(method, path)
        assert resp.status_code == 401, f"{method} {path} should be 401, got {resp.status_code}"

    # 2) User A 登录：生成选题、笔记成稿、上传图片
    actor_box["user"] = {"id": "user_a", "username": "alice", "role": "user"}
    monkeypatch.setattr(
        "console.user_auth.consume_user_quota",
        lambda uid, cost=1: (True, "", 99),
    )

    r_ideas = client.post(
        "/api/platforms/xiaohongshu/studio/ideas",
        json={"domain": "租房改造", "style": "干货教程", "count": 3},
    )
    assert r_ideas.status_code == 200
    d_ideas = r_ideas.json()
    assert d_ideas["ok"] is True and len(d_ideas["ideas"]) >= 1
    idea_id = d_ideas["ideas"][0]["id"]

    r_gen = client.post(
        "/api/platforms/xiaohongshu/studio/generate",
        json={"topic": "10平米出租屋改造", "style": "种草干货", "gen_mode": "both", "img_count": 4},
    )
    assert r_gen.status_code == 200
    assert r_gen.json()["ok"] is True
    assert r_gen.json()["parsed"]["title"]

    r_up = client.post(
        "/api/platforms/xiaohongshu/media/upload",
        json={
            "filename": "cover.png",
            "data_b64": base64.b64encode(_make_png_bytes(400, 600)).decode("ascii"),
        },
    )
    assert r_up.status_code == 200
    up_item = r_up.json()["items"][0]
    fid = up_item["file_id"]
    assert client.get(f"/api/platforms/xiaohongshu/media/{fid}").status_code == 200

    # 3) 模拟 User A 协议扫码保存 -> 自动写入 User A 加密 AccountStore (platform=xiaohongshu)
    class _FakeSession:
        async def finalize_login_cookies(self, session: str = ""):
            return {
                "ok": True,
                "cookies": {"a1": "a1_user_a", "web_session": "0400_user_a_secret"},
                "cookie_count": 2,
                "user_id": "xhs_uid_a",
                "nickname": "小红书Alice",
            }

        async def check_publish_channel(self):
            return {"ok": True, "can_publish": True, "detail": "已取得上传凭证"}

        async def publish_note(self, **kw):
            return {
                "ok": True,
                "note_id": "6600aabbccddeeff00112233",
                "share_link": "https://www.xiaohongshu.com/explore/6600aabbccddeeff00112233",
                "detail": "发布成功（1 张图 · 仅自己可见）",
                "raw": '{"result":0}',
            }

        async def get_diagnostics(self, *, init_if_needed: bool = True):
            return {
                "ok": True,
                "ready": True,
                "mnsv2_ready": True,
                "has_xs_common": True,
                "xs_common_age_s": 1.2,
                "xs_common_check": {"ok": True, "reason": "x-s-common 与 Cookie 同源"},
                "sign_params": {"sign_ver": "4.4.3", "web_build": "6.62.10", "source": "live"},
                "cookie_count": 6,
                "has_web_session": True,
                "fallback_engine_present": True,
            }

        async def search_topics(self, keyword: str, limit: int = 12):
            return {
                "ok": True,
                "topics": [{"id": "tp1", "name": f"{keyword}指南", "view_num": 123456, "link": ""}],
            }

        async def search_notes(self, keyword: str, **kw):
            return {
                "ok": True,
                "notes": [
                    {
                        "note_id": "6600aabbccddeeff00112233",
                        "xsec_token": "tok_demo",
                        "title": f"{keyword}爆款实测",
                        "type": "normal",
                        "cover": "https://sns-webpic-qc.xhscdn.com/demo.jpg",
                        "url": "https://www.xiaohongshu.com/explore/6600aabbccddeeff00112233",
                        "author": {"uid": "u1", "name": "博主A", "avatar": ""},
                        "liked_count": "1.2万",
                    }
                ],
                "has_more": False,
                "total": 1,
            }

        async def homefeed(self, category: str = "推荐", **kw):
            return {"ok": True, "category": category, "cursor_score": "100", "notes": [], "total": 0}

        async def get_note_comments(self, note_id: str, **kw):
            return {
                "ok": True,
                "comments": [
                    {
                        "id": "cm_1",
                        "content": "求链接！",
                        "nickname": "热心网友",
                        "user_id": "u_c1",
                        "avatar": "",
                        "ip_location": "上海",
                        "like_count": "12",
                        "create_time": 1730000000000,
                        "sub_comments": [],
                    }
                ],
                "has_more": False,
                "cursor": "",
            }

        async def post_comment(self, note_id: str, content: str, *, target_comment_id: str = ""):
            return {"ok": True, "comment_id": "cm_new_1", "detail": "评论发表成功"}

        async def get_user_notes(self, user_id: str, **kw):
            return {"ok": True, "notes": [], "has_more": False, "cursor": ""}

    class _FakeMgr:
        async def get_session(self, **kw):
            return _FakeSession()

        async def drop_session(self, *a, **kw):
            pass

    monkeypatch.setattr("console.routes.xhs_studio.get_xhs_protocol_manager", lambda: _FakeMgr())

    r_save = client.post("/api/platforms/xiaohongshu/protocol/save", json={"label": "Alice小红书"})
    assert r_save.status_code == 200
    d_save = r_save.json()
    assert d_save["ok"] is True
    acct_a_id = d_save["account"]["account_id"]
    assert d_save["account"]["platform"] == "xiaohongshu"
    # 确认响应绝不回显 web_session 明文
    assert "0400_user_a_secret" not in r_save.text

    # User A 发布成功并写入历史
    r_pub = client.post(
        "/api/platforms/xiaohongshu/publish",
        json={
            "account_id": acct_a_id,
            "title": "租房改造实录",
            "content": "低成本打造温馨小窝",
            "images": [up_item["url"]],
            "tags": ["租房改造"],
            "visibility": "仅自己可见",
        },
    )
    assert r_pub.status_code == 200
    assert r_pub.json()["ok"] is True
    assert r_pub.json()["note_id"] == "6600aabbccddeeff00112233"

    r_hist_a = client.get("/api/platforms/xiaohongshu/publish/history")
    assert r_hist_a.status_code == 200 and r_hist_a.json()["total"] == 1

    # 4) 切换到 User B：验证全链路严格多租户隔离（防越权！）
    actor_box["user"] = {"id": "user_b", "username": "bob", "role": "user"}

    # 看不到 User A 的选题、历史与图片
    assert client.get("/api/platforms/xiaohongshu/studio/ideas").json()["total"] == 0
    assert client.post(f"/api/platforms/xiaohongshu/studio/ideas/{idea_id}/mark", json={"status": "used"}).status_code == 404
    assert client.delete(f"/api/platforms/xiaohongshu/studio/ideas/{idea_id}").status_code == 404
    assert client.get(f"/api/platforms/xiaohongshu/media/{fid}").status_code == 404
    assert client.get("/api/platforms/xiaohongshu/publish/history").json()["total"] == 0

    # 尝试越权探测或使用 User A 的小红书账号 -> 403
    assert client.get(f"/api/platforms/xiaohongshu/publish/capability?account_id={acct_a_id}").status_code == 403
    r_idor = client.post(
        "/api/platforms/xiaohongshu/publish",
        json={
            "account_id": acct_a_id,
            "title": "越权发布",
            "content": "越权测试",
            "images": [up_item["url"]],
        },
    )
    assert r_idor.status_code == 403

    # 5) 生图服务多租户加密管理、SSRF 拦截、AI 生图与小红书概览接口验收
    actor_box["user"] = None
    assert client.get("/api/platforms/xiaohongshu/overview").status_code == 401
    assert client.get("/api/platforms/xiaohongshu/image_services").status_code == 401
    assert client.post("/api/platforms/xiaohongshu/studio/imggen", json={"prompt": "test"}).status_code == 401

    actor_box["user"] = {"id": "user_a", "username": "alice", "role": "user"}
    # SSRF 拒绝内网/云元数据 Base URL
    for bad_url in ("http://127.0.0.1:8848", "http://169.254.169.254/latest"):
        r_bad = client.post(
            "/api/platforms/xiaohongshu/image_services",
            json={"name": "bad", "base_url": bad_url, "model": "gpt-image-1", "api_key": "sk-bad"},
        )
        assert r_bad.status_code == 400

    # 跳过 DNS 解析以支持离线单测创建外部生图服务
    monkeypatch.setattr(xhs_studio, "assert_safe_http_endpoint", lambda u: u)
    secret_key = "sk-xhs-super-secret-987654321"
    r_svc = client.post(
        "/api/platforms/xiaohongshu/image_services",
        json={
            "name": "OpenAI 竖图",
            "protocol": "openai",
            "base_url": "https://api.openai.com",
            "model": "gpt-image-1",
            "api_key": secret_key,
        },
    )
    assert r_svc.status_code == 200
    assert secret_key not in r_svc.text  # 绝不回显明文 Key
    svc_id = r_svc.json()["service"]["id"]
    assert r_svc.json()["service"]["has_api_key"] is True
    assert r_svc.json()["service"]["api_key_masked"].startswith("sk-x")

    # 模拟 AI 生图并自动落盘至 User A 租户图库
    async def _fake_gen_img(cfg, prompt, *, owner_id, override_ref_image=""):
        assert cfg["api_key"] == secret_key
        assert owner_id == "user_a"
        return _make_png_bytes(300, 400), ".png"

    monkeypatch.setattr(xhs_studio, "generate_image_bytes", _fake_gen_img)
    r_ig = client.post(
        "/api/platforms/xiaohongshu/studio/imggen",
        json={"prompt": "温馨出租屋书桌实拍", "image_service_id": svc_id},
    )
    assert r_ig.status_code == 200
    gen_item = r_ig.json()["item"]
    assert gen_item["width"] == 300 and gen_item["height"] == 400
    assert client.get(gen_item["url"]).status_code == 200

    # 概览统计正确聚合 User A 自身数据
    r_ov_a = client.get("/api/platforms/xiaohongshu/overview").json()
    assert r_ov_a["ok"] is True
    assert r_ov_a["account_count"] == 1
    assert r_ov_a["ideas_count"] >= 1
    assert r_ov_a["publish_count"] == 1 and r_ov_a["publish_ok_count"] == 1
    assert r_ov_a["image_service_count"] == 1

    # 切换到 User B：完全看不到 User A 的生图服务、概览全 0、且无法越权使用或删除
    actor_box["user"] = {"id": "user_b", "username": "bob", "role": "user"}
    assert client.get("/api/platforms/xiaohongshu/image_services").json()["total"] == 0
    assert client.delete(f"/api/platforms/xiaohongshu/image_services/{svc_id}").status_code == 404
    assert client.post(
        "/api/platforms/xiaohongshu/studio/imggen",
        json={"prompt": "越权生图", "image_service_id": svc_id},
    ).status_code == 400
    r_ov_b = client.get("/api/platforms/xiaohongshu/overview").json()
    assert r_ov_b["account_count"] == 0 and r_ov_b["ideas_count"] == 0 and r_ov_b["image_service_count"] == 0

    # 6) 进阶创作（标题裂变/正文改写/违禁词体检/评论AI回复/模型列表/草稿箱）+ 扩展协议接口 + 越权隔离验收
    actor_box["user"] = None
    for method, path, payload in (
        ("GET", "/api/platforms/xiaohongshu/studio/models", None),
        ("POST", "/api/platforms/xiaohongshu/studio/titles", {"topic": "测试"}),
        ("POST", "/api/platforms/xiaohongshu/studio/rewrite", {"content": "测试正文", "mode": "polish"}),
        ("POST", "/api/platforms/xiaohongshu/studio/compliance", {"title": "t", "content": "c"}),
        ("POST", "/api/platforms/xiaohongshu/studio/comment_reply", {"comment_text": "求链接"}),
        ("GET", "/api/platforms/xiaohongshu/studio/drafts", None),
        ("POST", "/api/platforms/xiaohongshu/studio/drafts", {"title": "草稿"}),
        ("GET", "/api/platforms/xiaohongshu/protocol/diagnostics", None),
        ("GET", "/api/platforms/xiaohongshu/protocol/topics?keyword=租房", None),
        ("POST", "/api/platforms/xiaohongshu/protocol/search", {"keyword": "租房"}),
        ("POST", "/api/platforms/xiaohongshu/protocol/homefeed", {"category": "家居"}),
        ("GET", "/api/platforms/xiaohongshu/protocol/comments?note_id=6600aabbccddeeff00112233", None),
        ("POST", "/api/platforms/xiaohongshu/protocol/comment", {"note_id": "6600aabbccddeeff00112233", "content": "赞"}),
        ("GET", "/api/platforms/xiaohongshu/protocol/user_notes?user_id=u1", None),
    ):
        resp = client.request(method, path, json=payload) if payload is not None else client.request(method, path)
        assert resp.status_code == 401, f"{method} {path} should be 401, got {resp.status_code}"

    # User A 完整调用全部新接口
    actor_box["user"] = {"id": "user_a", "username": "alice", "role": "user"}
    assert client.get("/api/platforms/xiaohongshu/studio/models").status_code == 200

    # 覆盖 img_count=0 与受众/Emoji/10风格
    r_gen0 = client.post(
        "/api/platforms/xiaohongshu/studio/generate",
        json={
            "topic": "职场效率清单",
            "style": "保姆级教程",
            "audience": "职场打工人",
            "emoji_level": "low",
            "gen_mode": "both",
            "img_count": 0,
            "content_words": 500,
        },
    )
    assert r_gen0.status_code == 200
    d_gen0 = r_gen0.json()
    assert d_gen0["ok"] is True
    assert d_gen0["parsed"]["images"] == []
    assert "compliance" in d_gen0 and d_gen0["compliance"]["ok"] is True

    # 标题裂变 / 正文改写 / 违禁词体检 / 评论 AI 回复
    r_titles = client.post(
        "/api/platforms/xiaohongshu/studio/titles",
        json={"topic": "出租屋低成本改造", "style": "保姆级教程", "count": 5},
    )
    assert r_titles.status_code == 200 and len(r_titles.json()["titles"]) == 5

    r_comp = client.post(
        "/api/platforms/xiaohongshu/studio/compliance",
        json={"title": "全网第一神器推荐给你绝对有效超长标题超出二十字限制啦", "content": "想领资料直接加V私信领，三天见效根治！"},
    )
    assert r_comp.status_code == 200
    d_comp = r_comp.json()
    assert d_comp["level"] == "danger" and d_comp["score"] < 60 and d_comp["hit_count"] >= 4

    r_rw = client.post(
        "/api/platforms/xiaohongshu/studio/rewrite",
        json={"title": "实测分享", "content": "这是全网第一的实用工具，加V领取", "mode": "safe_fix"},
    )
    assert r_rw.status_code == 200
    assert "全网第一" not in r_rw.json()["content"]
    assert "加V" not in r_rw.json()["content"]

    r_cr = client.post(
        "/api/platforms/xiaohongshu/studio/comment_reply",
        json={"note_title": "租房改造", "comment_text": "请问小灯在哪买的？"},
    )
    assert r_cr.status_code == 200 and r_cr.json()["reply"]

    # 草稿箱 CRUD + 严格租户隔离
    r_dr = client.post(
        "/api/platforms/xiaohongshu/studio/drafts",
        json={
            "title": "我的租房改造草稿",
            "content": "正文草稿内容",
            "tags": ["租房改造"],
            "images": [up_item],
            "image_prompts": ["封面图"],
        },
    )
    assert r_dr.status_code == 200
    draft_id = r_dr.json()["draft"]["id"]
    assert client.get("/api/platforms/xiaohongshu/studio/drafts").json()["total"] == 1

    # 扩展协议接口
    r_diag = client.get(f"/api/platforms/xiaohongshu/protocol/diagnostics?account_id={acct_a_id}")
    assert r_diag.status_code == 200 and r_diag.json()["mnsv2_ready"] is True
    r_tp = client.get("/api/platforms/xiaohongshu/protocol/topics?keyword=租房")
    assert r_tp.status_code == 200 and len(r_tp.json()["topics"]) == 1
    r_srch = client.post("/api/platforms/xiaohongshu/protocol/search", json={"keyword": "租房"})
    assert r_srch.status_code == 200 and r_srch.json()["total"] == 1
    r_hf = client.post("/api/platforms/xiaohongshu/protocol/homefeed", json={"category": "家居"})
    assert r_hf.status_code == 200 and r_hf.json()["ok"] is True
    r_cms = client.get("/api/platforms/xiaohongshu/protocol/comments?note_id=6600aabbccddeeff00112233")
    assert r_cms.status_code == 200 and len(r_cms.json()["comments"]) == 1
    r_pc = client.post(
        "/api/platforms/xiaohongshu/protocol/comment",
        json={"account_id": acct_a_id, "note_id": "6600aabbccddeeff00112233", "content": "谢谢支持！"},
    )
    assert r_pc.status_code == 200 and r_pc.json()["ok"] is True

    # User B 严格隔离：看不到/改不了/删不了 User A 的草稿，也不能越权用 User A 账号发评论或搜爆文
    actor_box["user"] = {"id": "user_b", "username": "bob", "role": "user"}
    assert client.get("/api/platforms/xiaohongshu/studio/drafts").json()["total"] == 0
    assert client.post(
        "/api/platforms/xiaohongshu/studio/drafts",
        json={"id": draft_id, "title": "越权修改"},
    ).status_code == 404
    assert client.delete(f"/api/platforms/xiaohongshu/studio/drafts/{draft_id}").status_code == 404
    assert client.post(
        "/api/platforms/xiaohongshu/protocol/comment",
        json={"account_id": acct_a_id, "note_id": "6600aabbccddeeff00112233", "content": "越权发评"},
    ).status_code == 403
    assert client.post(
        "/api/platforms/xiaohongshu/protocol/search",
        json={"account_id": acct_a_id, "keyword": "越权搜索"},
    ).status_code == 403

    # User A 删除草稿
    actor_box["user"] = {"id": "user_a", "username": "alice", "role": "user"}
    assert client.delete(f"/api/platforms/xiaohongshu/studio/drafts/{draft_id}").status_code == 200
    assert client.get("/api/platforms/xiaohongshu/studio/drafts").json()["total"] == 0


def test_xhs_compliance_and_feed_normalizer_and_poll_race_unit():
    """纯离线单测：违禁词引擎、笔记流归一化、扫码竞态二次补拉。"""
    # 1) 干净文案满分 100
    clean = xhs_studio.check_xhs_compliance("10平出租屋改造实测", "分享几个亲测好用的平价收纳技巧～", ["租房改造"])
    assert clean["score"] == 100 and clean["level"] == "safe" and clean["findings"] == []

    # 1b) 非小红书平台使用各自标题上限与平台名，默认小红书 20 字上限保持不变
    title_27 = "春季户外徒步轻量化装备选购清单与新手避坑实用分享全攻略"
    assert len(title_27) == 27
    dy_ok = xhs_studio.check_xhs_compliance(
        title_27, "分享实用装备清单", [], max_title_len=30, platform_name="抖音"
    )
    assert dy_ok["score"] == 100 and dy_ok["level"] == "safe" and dy_ok["findings"] == []
    xhs_warn = xhs_studio.check_xhs_compliance(title_27, "分享实用装备清单", [])
    assert xhs_warn["level"] == "warn"
    assert any(
        f["category"] == "标题超长提醒" and "小红书标题上限 20 字" in f["suggestion"]
        for f in xhs_warn["findings"]
    )

    # 2) _normalize_feed_items 兼容 note_card / noteCard / 直接卡片
    raw_items = [
        {
            "id": "660011223344556677889900",
            "xsec_token": "tok_abc",
            "note_card": {
                "display_title": "爆款家居分享",
                "type": "normal",
                "user": {"user_id": "u9", "nickname": "小丸子", "avatar": "https://img/a.jpg"},
                "interact_info": {"liked_count": "3.5万"},
                "cover": {"url_default": "https://img/cover.jpg"},
            },
        }
    ]
    norm = xhs_protocol.XHSProtocolSession._normalize_feed_items(raw_items)
    assert len(norm) == 1
    assert norm[0]["note_id"] == "660011223344556677889900"
    assert norm[0]["title"] == "爆款家居分享"
    assert "xsec_token=tok_abc" in norm[0]["url"]
    assert norm[0]["liked_count"] == "3.5万"

    # 3) poll_status 竞态补拉：第一次 qrcode/status 返回 codeStatus=1（无 login_info），
    #    随后 userinfo 返回 codeStatus=2，poll_status 立即二次补拉 qrcode/status 拿到 session
    sess = xhs_protocol.XHSProtocolSession(owner_id="test_u", session_key="login")
    calls = []

    async def _fake_call(path, body=None, query=""):
        calls.append(path)
        if path == "/api/sns/web/v1/login/qrcode/status":
            if calls.count(path) == 1:
                return {"code": 0, "data": {"codeStatus": 1}}
            return {
                "code": 0,
                "data": {"codeStatus": 2, "login_info": {"session": "0400_recovered", "user_id": "u_rec"}},
            }
        if path == "/api/qrcode/userinfo":
            return {"code": 0, "data": {"codeStatus": 2}}
        return {"code": 0, "data": {}}

    sess.call = _fake_call  # type: ignore[method-assign]
    r = asyncio.run(sess.poll_status("qr1", "c1", "pub1"))
    assert r["ok"] is True
    assert r["confirmed"] is True
    assert r["has_login_info"] is True
    assert r["user_id"] == "u_rec"
    assert sess._login_info.get("session") == "0400_recovered"


