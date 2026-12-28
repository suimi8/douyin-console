# -*- coding: utf-8 -*-
"""回归测试：Muse 驱动纯文本/错类型拒收自动纠偏 + muse_creator 状态进度归一化与诊断反馈。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

from console import muse_creator as mc

_MUSE_SRC = (
    Path(__file__).resolve().parents[1]
    / "console"
    / "plugins"
    / "installed"
    / "ai-proxy-hub"
    / "runtime"
    / "muse"
    / "src"
)
if not _MUSE_SRC.is_dir():
    pytest.skip("optional muse2api runtime not installed in CI/clean checkout", allow_module_level=True)
if str(_MUSE_SRC) not in sys.path:
    sys.path.insert(0, str(_MUSE_SRC))

from muse2api.config import Settings  # noqa: E402
from muse2api.drivers.browser.driver import BrowserDriver, _Tab  # noqa: E402
from muse2api.errors import UpstreamRefused  # noqa: E402


class _FakeCDPSession:
    closed = False

    async def evaluate(self, _expr: str, **_kw: Any) -> Dict[str, Any]:
        return {"links": [], "html": ""}


def _make_driver(states: List[Dict[str, Any]], sent: List[str]) -> BrowserDriver:
    drv = BrowserDriver(Settings(driver="browser"))
    drv._MEDIA_GRACE = {"video": 0.01, "image": 0.01}
    drv._HARD_REFUSAL_GRACE = 0.01
    idx = {"i": 0}

    async def _fake_state(_tab: Any) -> Dict[str, Any]:
        i = min(idx["i"], len(states) - 1)
        idx["i"] += 1
        return states[i]

    async def _fake_send(_tab: Any, prompt: str) -> None:
        sent.append(prompt)

    drv._state = _fake_state  # type: ignore[method-assign]
    drv._send = _fake_send  # type: ignore[method-assign]
    return drv


def test_driver_rejects_text_only_and_wrong_media_and_instructs_muse(monkeypatch: pytest.MonkeyPatch):
    """Muse 回复纯文本或错给图片时必须拒收并向 Muse 发送明确纠偏指令，直到拿到视频或报清晰原因。"""
    _real_sleep = asyncio.sleep
    monkeypatch.setattr("muse2api.drivers.browser.driver.asyncio.sleep", lambda _s: _real_sleep(0.015))
    sent: List[str] = []
    states = [
        {"agentCount": 1, "lastText": "这是你的分镜脚本文字...", "generating": False, "attachments": []},
        {"agentCount": 1, "lastText": "这是你的分镜脚本文字...", "generating": False, "attachments": []},
        {"agentCount": 2, "lastText": "我先给你生成了一张图片", "generating": False, "attachments": [{"kind": "image", "src": "blob:img1", "tid": "img"}]},
        {"agentCount": 2, "lastText": "我先给你生成了一张图片", "generating": False, "attachments": [{"kind": "image", "src": "blob:img1", "tid": "img"}]},
        {"agentCount": 3, "lastText": "视频已生成", "generating": False, "attachments": [{"kind": "image", "src": "blob:img1", "tid": "img"}, {"kind": "video", "src": "blob:vid1", "tid": "vid"}]},
    ]
    drv = _make_driver(states, sent)
    tab = _Tab("a1", "ctx", "t1", _FakeCDPSession())  # type: ignore[arg-type]
    att = asyncio.run(drv._wait_media(tab, {"agentCount": 0, "attachments": []}, "video", 30.0, None, None))
    assert att["kind"] == "video" and att["src"] == "blob:vid1"
    assert len(sent) == 2
    assert "Do NOT reply with plain text" in sent[0]
    assert "image" in sent[1] and "video" in sent[1]


def test_driver_fast_fails_on_region_refusal_with_full_reply(monkeypatch: pytest.MonkeyPatch):
    """地区/账号硬拒时立即结束并保留 Muse 完整原文回复，不无谓干等或反复催促。"""
    _real_sleep = asyncio.sleep
    monkeypatch.setattr("muse2api.drivers.browser.driver.asyncio.sleep", lambda _s: _real_sleep(0.015))
    sent: List[str] = []
    refusal = "Video generation isn't available for your account in its country or region, so no file was created."
    states = [
        {"agentCount": 1, "lastText": refusal, "generating": False, "attachments": []},
        {"agentCount": 1, "lastText": refusal, "generating": False, "attachments": []},
    ]
    drv = _make_driver(states, sent)
    tab = _Tab("a1", "ctx", "t1", _FakeCDPSession())  # type: ignore[arg-type]
    with pytest.raises(UpstreamRefused) as exc_info:
        asyncio.run(drv._wait_media(tab, {"agentCount": 0, "attachments": []}, "video", 30.0, None, None))
    assert "country or region" in str(exc_info.value)
    assert sent == []


def test_muse_creator_status_progress_and_error_diagnosis():
    """验证 succeeded→completed、0..100→0..1 归一化与中文原因+原始回复提取。"""
    assert mc._normalize_muse_status("succeeded") == "completed"
    assert mc._normalize_muse_status("running") == "running"
    assert mc._normalize_muse_status("failed") == "failed"
    assert mc._normalize_muse_progress(64, "running") == 0.64
    assert mc._normalize_muse_progress(0.45, "running") == 0.45
    assert mc._normalize_muse_progress(10, "completed") == 1.0

    friendly, up_reply = mc._diagnose_muse_upstream_error(
        "upstream replied with text only (no video generated): Video generation isn't available for your account in its country or region.",
        "upstream_refused",
        media_kind="video",
    )
    assert "地区" in friendly and "图文" in friendly
    assert "country or region" in up_reply

    friendly2, up_reply2 = mc._diagnose_muse_upstream_error(
        "upstream replied with image instead of video: Here is a still frame instead",
        "upstream_refused",
        media_kind="video",
    )
    assert "其他媒体类型" in friendly2
    assert "still frame" in up_reply2


def test_muse_poll_handles_succeeded_and_missing_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """验证 muse2api 返回 status='succeeded' + progress=100 正常归档，且无 URL 时明确标为 failed。"""
    mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64

    class _FakeMuse:
        data_dir = tmp_path

        def __init__(self, payloads: Dict[str, Any]) -> None:
            self.payloads = payloads

        async def request(self, method: str, path: str, **_kw: Any):
            if path in self.payloads:
                return 200, {}, json.dumps(self.payloads[path]).encode("utf-8")
            if path == "/v1/media/vid_ok.mp4":
                return 200, {}, mp4
            return 404, {}, b"{}"

    saved_assets: List[Dict[str, Any]] = []

    async def _fake_save(owner_id: str, data: bytes, fname: str, **kw: Any) -> Dict[str, Any]:
        rec = {"id": "ma_test_vid", "url": "/api/media_assets/ma_test_vid/file", "kind": "video", "source": kw.get("source")}
        saved_assets.append(rec)
        return rec

    async def _noop(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr("console.muse_creator.ml_mod.save_media_asset", _fake_save)
    monkeypatch.setattr("console.muse_creator.ptasks.update_upstream_task", _noop)
    fake = _FakeMuse({
        "/v1/videos/job_ok": {"id": "job_ok", "status": "succeeded", "progress": 100, "result": {"url": "/v1/media/vid_ok.mp4"}},
        "/v1/videos/job_nourl": {"id": "job_nourl", "status": "succeeded", "progress": 100, "result": {}},
    })
    monkeypatch.setattr("console.muse_creator.get_ai_proxy_manager", lambda: type("M", (), {"muse": fake})())

    mc._VIDEO_JOBS["job_ok"] = {"owner_id": "u1", "platform": "douyin", "platform_name": "抖音", "topic": "测试", "title": "测试", "video_prompt": "p", "archived_asset": None, "created_at": 1.0}
    mc._VIDEO_JOBS["job_nourl"] = {"owner_id": "u1", "platform": "douyin", "platform_name": "抖音", "topic": "测试", "title": "测试", "video_prompt": "p", "archived_asset": None, "created_at": 1.0}
    try:
        r_ok = asyncio.run(mc.muse_poll_video_job("u1", "job_ok"))
        assert r_ok["status"] == "completed" and r_ok["progress"] == 1.0 and r_ok["asset"]["id"] == "ma_test_vid"
        assert len(saved_assets) == 1

        r_bad = asyncio.run(mc.muse_poll_video_job("u1", "job_nourl"))
        assert r_bad["status"] == "failed" and "链接" in r_bad["error"]
    finally:
        mc._VIDEO_JOBS.pop("job_ok", None)
        mc._VIDEO_JOBS.pop("job_nourl", None)


def test_driver_stalls_cleanly_and_emits_live_detail(monkeypatch: pytest.MonkeyPatch):
    """页面长时间无 DOM 进展（如 VM 卡死且 Stop 按钮常亮）时及时超时报错并保留实时进展文本。"""
    from muse2api.errors import UpstreamTimeout

    _real_sleep = asyncio.sleep
    monkeypatch.setattr("muse2api.drivers.browser.driver.asyncio.sleep", lambda _s: _real_sleep(0.015))
    sent: List[str] = []
    states = [
        {"agentCount": 1, "lastText": "Working on your request...", "generating": True, "attachments": [], "tail": ""},
    ]
    drv = _make_driver(states, sent)
    drv._MEDIA_NO_ACTIVITY_S = 0.04
    details: List[str] = []

    def _on_prog(_p: int, detail: str | None = None) -> None:
        if detail:
            details.append(detail)

    tab = _Tab("a1", "ctx", "t1", _FakeCDPSession())  # type: ignore[arg-type]
    with pytest.raises(UpstreamTimeout) as exc_info:
        asyncio.run(drv._wait_media(tab, {"agentCount": 0, "attachments": []}, "video", 30.0, _on_prog, None))
    assert "stalled with no page activity" in str(exc_info.value)
    assert any("Working on your request" in d for d in details)
    assert len(sent) == 1  # 卡死前自动尝试过 1 次纠偏催促


def test_muse_media_url_regex_accepts_full_sidecar_url():
    """验证 _MUSE_MEDIA_NAME_RE 接受完整本机 Sidecar URL 及相对路径，且拦截外部域名。"""
    for ok_url, exp in [
        ("http://127.0.0.1:18610/v1/media/img_abc.webp", "img_abc.webp"),
        ("http://localhost:18610/v1/media/vid_123.mp4", "vid_123.mp4"),
        ("/api/ai_proxies/muse/v1/media/vid_123.mp4", "vid_123.mp4"),
        ("/v1/media/vid_123.mp4", "vid_123.mp4"),
    ]:
        m = mc._MUSE_MEDIA_NAME_RE.match(ok_url)
        assert m is not None and m.group(1) == exp
    assert mc._MUSE_MEDIA_NAME_RE.match("https://evil.example.com/v1/media/a.mp4") is None
