# -*- coding: utf-8 -*-
"""发布防呆、MP4 faststart 预检/修复、图片封面比例建议与发布互斥防重锁单元测试。"""
from __future__ import annotations

import asyncio
import base64
import struct
import subprocess
import sys
import threading
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from console import accounts as acc_mod
from console import auth as auth_mod
from console import media_library as ml_mod
from console import media_preflight as mp_mod
from console import publish_guard as pg_mod
from console import store as store_mod
from console.platforms import douyin_publish as dy_pub
from console.platforms import xhs_studio
from console.routes.douyin_publish import router as dy_pub_router
from console.routes.media_assets import router as media_router
from console.routes.publish_flow import router as publish_flow_router
from console.routes.xhs_studio import router as xhs_router


def _box(btype: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(payload), btype) + payload


def _box64(btype: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I4sQ", 1, btype, 16 + len(payload)) + payload


def _make_faststart_mp4() -> bytes:
    return _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2") + _box(b"moov", b"\x00" * 32) + _box(b"mdat", b"\x11" * 64)


def _make_tail_moov_mp4() -> bytes:
    return _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2") + _box(b"mdat", b"\x11" * 64) + _box(b"moov", b"\x00" * 32)


def test_mp4_faststart_check_positive_negative_and_64bit(tmp_path: Path):
    good = tmp_path / "good.mp4"
    good.write_bytes(_make_faststart_mp4())
    r_good = mp_mod.check_mp4_faststart(str(good))
    assert r_good["is_mp4"] is True and r_good["checked"] is True and r_good["faststart"] is True
    assert r_good["moov_offset"] < r_good["mdat_offset"]

    bad = tmp_path / "bad.mp4"
    bad.write_bytes(_make_tail_moov_mp4())
    r_bad = mp_mod.check_mp4_faststart(str(bad))
    assert r_bad["is_mp4"] is True and r_bad["checked"] is True and r_bad["faststart"] is False
    assert r_bad["mdat_offset"] < r_bad["moov_offset"]

    bad64 = tmp_path / "bad64.mp4"
    bad64.write_bytes(_box(b"ftyp", b"isom\x00\x00\x02\x00") + _box64(b"mdat", b"\x22" * 40) + _box(b"moov", b"\x00" * 16))
    r_64 = mp_mod.check_mp4_faststart(str(bad64))
    assert r_64["is_mp4"] is True and r_64["faststart"] is False
    assert r_64["mdat_offset"] == 16 and r_64["moov_offset"] == 16 + 16 + 40

    not_mp4 = tmp_path / "hello.txt"
    not_mp4.write_bytes(b"hello world not mp4 container")
    r_txt = mp_mod.check_mp4_faststart(str(not_mp4))
    assert r_txt["is_mp4"] is False and r_txt["faststart"] is None


def test_fix_mp4_faststart_noop_success_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    good = tmp_path / "already.mp4"
    good.write_bytes(_make_faststart_mp4())
    r_noop = mp_mod.fix_mp4_faststart(str(good))
    assert r_noop["ok"] is True and r_noop["changed"] is False and r_noop["already_faststart"] is True

    bad = tmp_path / "tail.mp4"
    bad.write_bytes(_make_tail_moov_mp4())
    monkeypatch.setattr(mp_mod, "_resolve_ffmpeg_bin", lambda: "ffmpeg-mock")

    def _fake_fail(cmd, **kw):
        Path(cmd[-1]).write_bytes(b"partial")
        return subprocess.CompletedProcess(cmd, 1, b"", b"mux error")

    monkeypatch.setattr(mp_mod.subprocess, "run", _fake_fail)
    r_fail = mp_mod.fix_mp4_faststart(str(bad))
    assert r_fail["ok"] is False and "mux error" in r_fail["detail"]
    assert list(tmp_path.glob("*.tmp.mp4")) == []

    def _fake_ok(cmd, **kw):
        assert "-movflags" in cmd and "+faststart" in cmd
        Path(cmd[-1]).write_bytes(_make_faststart_mp4())
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(mp_mod.subprocess, "run", _fake_ok)
    r_ok = mp_mod.fix_mp4_faststart(str(bad))
    assert r_ok["ok"] is True and r_ok["changed"] is True
    assert mp_mod.check_mp4_faststart(str(bad))["faststart"] is True
    assert list(tmp_path.glob("*.tmp.mp4")) == []


def _make_png(w: int, h: int) -> bytes:
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"


def _make_jpeg(w: int, h: int) -> bytes:
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + b"\xff\xe0\x00\x04\x00\x00" + sof0 + b"\xff\xd9"


def _make_webp_vp8x(w: int, h: int) -> bytes:
    chunk = b"VP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00" + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def _make_webp_vp8l(w: int, h: int) -> bytes:
    bits = ((w - 1) & 0x3FFF) | (((h - 1) & 0x3FFF) << 14)
    chunk = b"VP8L" + struct.pack("<I", 5) + b"\x2f" + struct.pack("<I", bits)
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def test_inspect_image_dimensions_png_jpeg_webp(tmp_path: Path):
    p_png = tmp_path / "bili.png"
    p_png.write_bytes(_make_png(1920, 1080))
    d_png = mp_mod.inspect_image_dimensions(str(p_png), platform="bilibili")
    assert d_png["ok"] is True and d_png["format"] == "png" and (d_png["width"], d_png["height"]) == (1920, 1080)
    assert d_png["advice"]["suitable"] is True and d_png["platform_advice"]["xiaohongshu"]["suitable"] is False

    p_jpg = tmp_path / "xhs.jpg"
    p_jpg.write_bytes(_make_jpeg(900, 1200))
    d_jpg = mp_mod.inspect_image_dimensions(str(p_jpg), platform="xiaohongshu")
    assert d_jpg["ok"] is True and d_jpg["format"] == "jpeg" and (d_jpg["width"], d_jpg["height"]) == (900, 1200)
    assert d_jpg["advice"]["suitable"] is True and d_jpg["platform_advice"]["bilibili"]["suitable"] is False

    p_wx = tmp_path / "dy.webp"
    p_wx.write_bytes(_make_webp_vp8x(1080, 1920))
    d_wx = mp_mod.inspect_image_dimensions(str(p_wx), platform="douyin")
    assert d_wx["ok"] is True and d_wx["format"] == "webp" and (d_wx["width"], d_wx["height"]) == (1080, 1920)
    assert d_wx["advice"]["suitable"] is True

    p_wl = tmp_path / "ks.webp"
    p_wl.write_bytes(_make_webp_vp8l(750, 1000))
    d_wl = mp_mod.inspect_image_dimensions(str(p_wl), platform="kuaishou")
    assert d_wl["ok"] is True and (d_wl["width"], d_wl["height"]) == (750, 1000) and d_wl["advice"]["suitable"] is True


def test_publish_guard_lifecycle_dedupe_force_and_concurrency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "guard.db"
    monkeypatch.setenv("DY_CONSOLE_DB", str(db_file))

    h1 = pg_mod.compute_payload_hash("douyin", "acct_1", "video", " 标题 ", " 正文 ", ["ma_1", ""], "")
    h2 = pg_mod.compute_payload_hash("DOUYIN", "acct_1", "VIDEO", "标题", "正文", ["ma_1"], "")
    assert h1 == h2 and len(h1) == 64

    # 1) 并发获取：第一个成功，第二个报 duplicate_in_progress
    g1 = pg_mod.acquire_publish_guard("u1", "douyin", "acct_1", h1, ttl_s=60, dedupe_window_s=600)
    assert g1["ok"] is True
    g2 = pg_mod.acquire_publish_guard("u1", "douyin", "acct_1", h1, ttl_s=60, dedupe_window_s=600)
    assert g2["ok"] is False and g2["code"] == "duplicate_in_progress"

    # 2) 失败释放后允许立即重试
    rel_f = pg_mod.release_publish_guard(g1["lock_key"], status="failed")
    assert rel_f["ok"] is True and rel_f["updated"] is True
    g3 = pg_mod.acquire_publish_guard("u1", "douyin", "acct_1", h1, ttl_s=60, dedupe_window_s=600)
    assert g3["ok"] is True

    # 3) published 状态保留防重窗口，普通重发被拒，force=True 放行
    pg_mod.release_publish_guard(g3["lock_key"], status="published")
    g4 = pg_mod.acquire_publish_guard("u1", "douyin", "acct_1", h1, ttl_s=60, dedupe_window_s=600, force=False)
    assert g4["ok"] is False and g4["code"] == "duplicate_published"
    g5 = pg_mod.acquire_publish_guard("u1", "douyin", "acct_1", h1, ttl_s=60, dedupe_window_s=600, force=True)
    assert g5["ok"] is True
    pg_mod.release_publish_guard(g5["lock_key"], status="released")

    # 4) 过期或死进程锁自动接管
    h_stale = pg_mod.compute_payload_hash("douyin", "acct_1", "video", "死锁", "测试", ["ma_2"], "")
    gs = pg_mod.acquire_publish_guard("u1", "douyin", "acct_1", h_stale, ttl_s=0.05)
    assert gs["ok"] is True
    time.sleep(0.08)
    gs2 = pg_mod.acquire_publish_guard("u1", "douyin", "acct_1", h_stale, ttl_s=60)
    assert gs2["ok"] is True
    pg_mod.release_publish_guard(gs2["lock_key"], status="released")

    # 5) 多线程同时竞争同一指纹，严格仅 1 线程获锁
    h_race = pg_mod.compute_payload_hash("xiaohongshu", "acct_2", "image", "并发", "正文", ["ma_9"], "")
    results: List[Dict[str, Any]] = []
    barrier = threading.Barrier(6)

    def _worker():
        barrier.wait()
        results.append(pg_mod.acquire_publish_guard("u1", "xiaohongshu", "acct_2", h_race, ttl_s=60))

    threads = [threading.Thread(target=_worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ok_list = [r for r in results if r["ok"]]
    dup_list = [r for r in results if not r["ok"] and r["code"] == "duplicate_in_progress"]
    assert len(ok_list) == 1 and len(dup_list) == 5
    pg_mod.release_publish_guard(ok_list[0]["lock_key"], status="released")


def test_douyin_publish_schedule_failure_aborts_without_clicking_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    video = tmp_path / "demo.mp4"
    video.write_bytes(_make_faststart_mp4())
    clicked_selectors: List[str] = []

    class _FakeLocator:
        def __init__(self, sel: str):
            self.sel = sel

        @property
        def first(self):
            return self

        @property
        def last(self):
            return self

        async def count(self) -> int:
            return 1 if 'input[type="file"]' in self.sel else 0

        async def is_visible(self, timeout: int = 1000) -> bool:
            if "定时发布" in self.sel or "日期" in self.sel or "时间" in self.sel:
                return False
            return 'button:has-text("发布")' in self.sel

        async def set_input_files(self, paths: Any) -> None:
            return None

        async def fill(self, text: str) -> None:
            return None

        async def click(self) -> None:
            clicked_selectors.append(self.sel)

    class _FakePage:
        url = "https://creator.douyin.com/creator-micro/content/upload"
        keyboard = types.SimpleNamespace(press=lambda _k: asyncio.sleep(0))

        def on(self, _ev: str, _cb: Any) -> None:
            return None

        async def goto(self, _u: str, **_kw: Any) -> None:
            return None

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

        def locator(self, sel: str) -> _FakeLocator:
            return _FakeLocator(sel)

    class _FakeContext:
        async def add_cookies(self, _c: Any) -> None:
            return None

        async def new_page(self) -> _FakePage:
            return _FakePage()

        async def close(self) -> None:
            return None

    class _FakeBrowser:
        async def new_context(self, **_kw: Any) -> _FakeContext:
            return _FakeContext()

        async def close(self) -> None:
            return None

    class _FakePW:
        chromium = types.SimpleNamespace(launch=lambda **_kw: asyncio.sleep(0, result=_FakeBrowser()))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    fake_mod = types.ModuleType("playwright.async_api")
    fake_mod.async_playwright = lambda: _FakePW()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_mod)
    monkeypatch.setattr(dy_pub, "_detect_login_or_verify", lambda _p: asyncio.sleep(0, result=None))

    bj = timezone(timedelta(hours=8))
    sched = (datetime.now(bj) + timedelta(hours=5)).strftime("%Y-%m-%d %H:%M")
    res = asyncio.run(
        dy_pub.publish_to_douyin_creator(
            cookies={"sessionid": "mock_cookie"},
            publish_type="video",
            title="定时测试作品",
            content="定时发布防呆验证",
            tags=["定时测试"],
            file_paths=[str(video)],
            schedule_at=sched,
        )
    )
    assert res["ok"] is False
    assert "定时发布时间设置失败" in res["detail"] and "已自动中止发布以防误发为即时作品" in res["detail"]
    assert isinstance(res.get("warnings"), list)
    assert not any("发布" in s and "button" in s for s in clicked_selectors)


def _setup_test_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DY_CONSOLE_DB", str(tmp_path / "guard_route.db"))
    st = store_mod.Store(path=str(tmp_path / "vault.db"))
    monkeypatch.setattr(store_mod, "_store", st)
    monkeypatch.setattr(store_mod, "get_store", lambda: st)
    acct_store = acc_mod.AccountStore(path=str(tmp_path / "accounts.enc"))
    monkeypatch.setattr(acc_mod, "store", lambda: acct_store)
    monkeypatch.setattr(ml_mod, "MEDIA_ASSETS_ROOT", tmp_path / "media_assets")
    monkeypatch.setattr(xhs_studio, "XHS_UPLOAD_ROOT", tmp_path / "xhs_uploads")

    app = FastAPI()
    actor_box: Dict[str, Any] = {"user": None}

    @app.middleware("http")
    async def _inject(request, call_next):
        tok = auth_mod.current_user_var.set(actor_box["user"])
        try:
            return await call_next(request)
        finally:
            auth_mod.current_user_var.reset(tok)

    for r in (media_router, publish_flow_router, dy_pub_router, xhs_router):
        app.include_router(r)
    return TestClient(app), actor_box, acct_store


def test_preflight_faststart_warning_and_faststart_route(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    client, actor_box, acct_store = _setup_test_app(tmp_path, monkeypatch)
    assert client.post("/api/publish/faststart", json={"asset_id": "ma_111111111111"}).status_code == 401

    actor_box["user"] = {"id": "u_a", "username": "ua", "role": "user"}
    acct_a = acct_store.add(label="dy-a", cookies={"sessionid": "ck"}, owner_id="u_a", platform="douyin")
    vid = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("tail.mp4", _make_tail_moov_mp4(), "video/mp4")},
    ).json()["item"]
    cov = client.post(
        "/api/media_assets/upload",
        json={"filename": "cov.png", "data_b64": base64.b64encode(_make_png(1920, 1080)).decode()},
    ).json()["item"]

    pf = client.post(
        "/api/publish/preflight",
        json={
            "platform": "douyin",
            "publish_type": "video",
            "account_id": acct_a.account_id,
            "media_refs": [vid["id"]],
            "cover_ref": cov["id"],
            "title": "测试标题",
            "content": "测试正文",
        },
    ).json()
    assert pf["ok"] is True and pf["can_publish"] is True
    assert len(pf["media_preflight"]["non_faststart_assets"]) == 1
    assert any("faststart" in w for w in pf["warnings"])

    # 跨租户 404，非视频 400，本人视频成功优化
    assert client.post("/api/publish/faststart", json={"asset_id": cov["id"]}).status_code == 400
    actor_box["user"] = {"id": "u_b", "username": "ub", "role": "user"}
    assert client.post("/api/publish/faststart", json={"asset_id": vid["id"]}).status_code == 404

    actor_box["user"] = {"id": "u_a", "username": "ua", "role": "user"}
    monkeypatch.setattr(mp_mod, "_resolve_ffmpeg_bin", lambda: "ffmpeg-mock")
    monkeypatch.setattr(
        mp_mod.subprocess,
        "run",
        lambda cmd, **kw: (Path(cmd[-1]).write_bytes(_make_faststart_mp4()), subprocess.CompletedProcess(cmd, 0, b"", b""))[1],
    )
    r_fix = client.post("/api/publish/faststart", json={"asset_id": vid["id"]})
    assert r_fix.status_code == 200 and r_fix.json()["ok"] is True and r_fix.json()["changed"] is True


def test_douyin_and_xhs_routes_publish_guard_409_and_force(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    client, actor_box, acct_store = _setup_test_app(tmp_path, monkeypatch)
    actor_box["user"] = {"id": "u_g", "username": "ug", "role": "admin"}
    dy_a = acct_store.add(label="dy-g", cookies={"sessionid": "ck"}, owner_id="u_g", platform="douyin")
    xhs_a = acct_store.add(label="xhs-g", cookies={"web_session": "ck"}, owner_id="u_g", platform="xiaohongshu")

    vid = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("ok.mp4", _make_faststart_mp4(), "video/mp4")},
    ).json()["item"]
    img = client.post(
        "/api/media_assets/upload",
        json={"filename": "p.png", "data_b64": base64.b64encode(_make_png(900, 1200)).decode()},
    ).json()["item"]

    async def _fake_dy(**_kw: Any) -> Dict[str, Any]:
        return {"ok": True, "need_verify": False, "aweme_id": "741", "share_link": "", "detail": "ok"}

    monkeypatch.setattr(dy_pub, "publish_to_douyin_creator", _fake_dy)
    dy_payload = {
        "account_id": dy_a.account_id,
        "publish_type": "video",
        "title": "防重测试",
        "content": "抖音正文",
        "media_asset_ids": [vid["id"]],
    }
    assert client.post("/api/platforms/douyin/publish/submit", json=dy_payload).status_code == 200
    r_dup_dy = client.post("/api/platforms/douyin/publish/submit", json=dy_payload)
    assert r_dup_dy.status_code == 409 and "防重" in r_dup_dy.json()["detail"]
    assert client.post("/api/platforms/douyin/publish/submit", json={**dy_payload, "force": True}).status_code == 200

    class _FakeXhs:
        async def publish_note(self, **_kw: Any) -> Dict[str, Any]:
            return {"ok": True, "need_verify": False, "note_id": "n1", "share_link": "", "detail": "ok"}

    monkeypatch.setattr(
        "console.routes.xhs_studio.get_xhs_protocol_manager",
        lambda: type("M", (), {"get_session": staticmethod(lambda **_kw: asyncio.sleep(0, result=_FakeXhs()))})(),
    )
    xhs_payload = {
        "account_id": xhs_a.account_id,
        "note_type": "image",
        "title": "小红书防重",
        "content": "笔记正文",
        "images": [img["url"]],
    }
    assert client.post("/api/platforms/xiaohongshu/publish", json=xhs_payload).status_code == 200
    r_dup_xhs = client.post("/api/platforms/xiaohongshu/publish", json=xhs_payload)
    assert r_dup_xhs.status_code == 409 and "防重" in r_dup_xhs.json()["detail"]
    assert client.post("/api/platforms/xiaohongshu/publish", json={**xhs_payload, "force": True}).status_code == 200
