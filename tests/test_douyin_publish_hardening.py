# -*- coding: utf-8 -*-
"""抖音发布可靠性加固单元测试（上传完成轮询、发前核对栅栏、回执对账、未决验证阻断与持久化 Profile）。"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from console import publish_handoff
from console.platforms import douyin_publish as dy_pub


def test_wait_upload_ready_video_and_image_happy_and_timeout():
    calls: List[Dict[str, Any]] = []

    class _OkPage:
        async def wait_for_function(self, fn: str, arg: Any = None, timeout: int = 0) -> None:
            calls.append({"fn": fn, "arg": arg, "timeout": timeout})

    class _TimeoutPage:
        async def wait_for_function(self, fn: str, arg: Any = None, timeout: int = 0) -> None:
            raise TimeoutError("timed out waiting for upload")

    v_ok = asyncio.run(dy_pub._wait_video_upload_ready(_OkPage(), local_duration_s=12.5, timeout_ms=5000))
    assert v_ok["ready"] is True and v_ok["timed_out"] is False and v_ok["warning"] == ""
    assert calls[-1]["arg"] == {"localDuration": 12.5}
    assert "重新上传" in calls[-1]["fn"] and "1.5" in calls[-1]["fn"]

    v_to = asyncio.run(dy_pub._wait_video_upload_ready(_TimeoutPage(), local_duration_s=12.5, timeout_ms=2000))
    assert v_to["ready"] is False and v_to["timed_out"] is True and "超时" in v_to["warning"]

    i_ok = asyncio.run(dy_pub._wait_image_upload_ready(_OkPage(), expected_count=3, timeout_ms=4000))
    assert i_ok["ready"] is True and i_ok["timed_out"] is False
    assert calls[-1]["arg"] == 3

    i_to = asyncio.run(dy_pub._wait_image_upload_ready(_TimeoutPage(), expected_count=3, timeout_ms=2000))
    assert i_to["ready"] is False and i_to["timed_out"] is True and "3 张" in i_to["warning"]


def test_verify_ready_before_submit_pass_fail_and_schedule():
    captured_args: List[Any] = []

    class _MockPage:
        def __init__(self, result: Any, raise_exc: bool = False):
            self._result = result
            self._raise = raise_exc

        async def evaluate(self, script: str, arg: Any = None) -> Any:
            captured_args.append((script, arg))
            if self._raise:
                raise RuntimeError("page crashed")
            return self._result

    ok_res = asyncio.run(
        dy_pub._verify_ready_before_submit(_MockPage({"ok": True, "reasons": []}), sched_norm="2026-12-30 18:00")
    )
    assert ok_res["ok"] is True and ok_res["reasons"] == []
    assert captured_args[-1][1] == {"schedNorm": "2026-12-30 18:00"}
    assert "aria-disabled" in captured_args[-1][0] and "定时发布" in captured_args[-1][0]

    fail_res = asyncio.run(
        dy_pub._verify_ready_before_submit(
            _MockPage({"ok": False, "reasons": ["「发布」按钮当前处于禁用状态", "定时发布时间输入框未匹配目标时间"]}),
            sched_norm="2026-12-30 18:00",
        )
    )
    assert fail_res["ok"] is False
    assert len(fail_res["reasons"]) == 2
    assert "禁用状态" in fail_res["detail"]

    err_res = asyncio.run(dy_pub._verify_ready_before_submit(_MockPage(None, raise_exc=True)))
    assert err_res["ok"] is False and "page crashed" in err_res["detail"]


def test_reconcile_publish_receipt_matches_work_list_and_closes_page():
    class _FakeResp:
        def __init__(self, url: str, payload: Dict[str, Any], status: int = 200):
            self.url = url
            self._payload = payload
            self.status = status

        async def json(self) -> Dict[str, Any]:
            return self._payload

    class _FakePage:
        def __init__(self, resp_payload: Dict[str, Any]):
            self._handlers: Dict[str, List[Callable[..., Any]]] = {}
            self._resp_payload = resp_payload
            self.closed = False
            self.visited_urls: List[str] = []

        def on(self, event: str, handler: Callable[..., Any]) -> None:
            self._handlers.setdefault(event, []).append(handler)

        async def goto(self, url: str, **kwargs: Any) -> None:
            self.visited_urls.append(url)
            resp = _FakeResp(
                "https://creator.douyin.com/janus/douyin/creator/pc/work_list?status=0",
                self._resp_payload,
            )
            for h in self._handlers.get("response", []):
                res = h(resp)
                if asyncio.iscoroutine(res):
                    await res

        async def close(self) -> None:
            self.closed = True

    class _FakeContext:
        def __init__(self, payload: Dict[str, Any]):
            self.pages: List[_FakePage] = []
            self._payload = payload

        async def new_page(self) -> _FakePage:
            p = _FakePage(self._payload)
            self.pages.append(p)
            return p

    # 1) 命中定时发布（status=140）
    ctx_sched = _FakeContext(
        {
            "aweme_list": [
                {"aweme_id": "7499000111222", "desc": "旧作品", "item_status": 102},
                {"aweme_id": "7499000333444", "desc": "秋季穿搭实测干货 #穿搭", "item_status": 140},
            ]
        }
    )
    rec = asyncio.run(
        dy_pub._reconcile_publish_receipt(ctx_sched, title="秋季穿搭实测干货", content="正文", timeout_ms=3000)
    )
    assert rec["reconciled"] is True
    assert rec["aweme_id"] == "7499000333444"
    assert rec["status_code"] == 140
    assert rec["status_label"] == "定时发布"
    assert ctx_sched.pages[0].closed is True
    assert "creator-micro/content/manage" in ctx_sched.pages[0].visited_urls[0]

    # 2) 未匹配到目标作品 -> reconciled=False，同样安全关闭只读页
    ctx_miss = _FakeContext({"aweme_list": [{"aweme_id": "7499000999", "desc": "完全无关作品", "status": 102}]})
    miss = asyncio.run(dy_pub._reconcile_publish_receipt(ctx_miss, title="找不到的标题", timeout_ms=3000))
    assert miss["reconciled"] is False and miss["aweme_id"] == ""
    assert ctx_miss.pages[0].closed is True


def test_has_pending_handoff_and_publish_blocking(tmp_path: Path):
    publish_handoff.clear_all_handoffs()
    try:
        assert publish_handoff.has_pending_handoff("acc_dy_1") is None

        # safe_mode 会话不视为 need_verify 阻断
        publish_handoff.register_handoff(
            owner_id="u1",
            platform="douyin",
            account_id="acc_safe",
            reason="safe_mode",
            ttl_s=120,
        )
        assert publish_handoff.has_pending_handoff("acc_safe") is None

        # need_verify 会话命中阻断
        nv = publish_handoff.register_handoff(
            owner_id="u1",
            platform="douyin",
            account_id="acc_dy_1",
            reason="need_verify",
            ttl_s=120,
        )
        assert publish_handoff.has_pending_handoff("acc_dy_1") == nv["handoff_id"]
        assert publish_handoff.has_pending_handoff("acc_dy_1", owner_id="u2") is None

        # 发起新发布应被未决验证直接阻断（不启动浏览器）
        dummy_vid = tmp_path / "clip.mp4"
        dummy_vid.write_bytes(b"\x00\x00\x00\x18ftypisom")
        blocked = asyncio.run(
            dy_pub.publish_to_douyin_creator(
                cookies={"sessionid": "s1"},
                publish_type="video",
                title="测试标题",
                content="测试正文",
                tags=[],
                file_paths=[str(dummy_vid)],
                owner_id="u1",
                account_id="acc_dy_1",
            )
        )
        assert blocked["ok"] is False
        assert blocked["need_verify"] is True
        assert blocked["blocked_by_pending_verify"] is True
        assert blocked["handoff_id"] == nv["handoff_id"]

        # 关闭会话后解除阻断
        publish_handoff.close_handoff(nv["handoff_id"], owner_id="u1")
        assert publish_handoff.has_pending_handoff("acc_dy_1") is None
    finally:
        publish_handoff.clear_all_handoffs()


def test_account_profile_dir_sanitization_and_creation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(dy_pub, "DOUYIN_BROWSER_PROFILES_ROOT", tmp_path / "browser_profiles")
    p = dy_pub._account_profile_dir("owner/1:2", "acc@dy#99")
    assert p.is_dir()
    assert p.parent == tmp_path / "browser_profiles"
    assert p.name == "douyin_owner_1_2_acc_dy_99"
    # 空值安全兜底
    p_def = dy_pub._account_profile_dir("", "")
    assert p_def.is_dir() and p_def.name == "douyin_default_acct"
