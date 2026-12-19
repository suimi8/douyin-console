# -*- coding: utf-8 -*-
"""第一波（W1-C）协议 TLS 指纹伪装、发布反风控细节与人工接管会话池单元测试。"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import types
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from console import http_impersonate as imp_mod
from console import netguard as netguard_mod
from console import publish_handoff as hoff_mod
from console.platforms import douyin_publish as dy_pub
from console.platforms import xiaohongshu as xhs_mod


def test_http_impersonate_curl_cffi_and_degradation(monkeypatch: pytest.MonkeyPatch):
    captured: Dict[str, Any] = {}

    class _FakeCurlSession:
        def __init__(self, **kw: Any) -> None:
            captured["curl_init"] = dict(kw)

        def __enter__(self):
            return self

        def __exit__(self, *_a: Any):
            return False

        def request(self, method: str, url: str, **kw: Any):
            captured["curl_req"] = {"method": method, "url": url, **kw}
            return types.SimpleNamespace(
                status_code=200,
                content=b'{"ok":true,"via":"curl"}',
                headers={"X-Via": "curl"},
                url=url,
            )

    class _FakeCurlAsyncSession:
        def __init__(self, **kw: Any) -> None:
            captured["curl_async_init"] = dict(kw)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a: Any):
            return False

        async def request(self, method: str, url: str, **kw: Any):
            captured["curl_async_req"] = {"method": method, "url": url, **kw}
            return types.SimpleNamespace(status_code=200, content=b"ok", headers={}, url=url)

    fake_curl = types.SimpleNamespace(Session=_FakeCurlSession, AsyncSession=_FakeCurlAsyncSession)
    monkeypatch.setattr(imp_mod, "_curl_requests", fake_curl)
    assert imp_mod.has_curl_cffi() is True

    r1 = imp_mod.sync_request("GET", "https://example.com/api", params={"a": "1"}, timeout=9.0)
    assert r1.backend == "curl_cffi" and r1.status_code == 200 and r1.json()["via"] == "curl"
    assert captured["curl_init"]["impersonate"] == "chrome"
    assert captured["curl_init"]["trust_env"] is False
    assert captured["curl_init"]["allow_redirects"] is False

    async def _run_async_curl():
        async with imp_mod.async_client(timeout=8.0, impersonate="chrome") as cli:
            assert cli.backend == "curl_cffi"
            resp = await cli.get("https://example.com/async", follow_redirects=False)
            assert resp.status_code == 200

    asyncio.run(_run_async_curl())
    assert captured["curl_async_init"]["impersonate"] == "chrome"
    assert captured["curl_async_init"]["trust_env"] is False
    assert captured["curl_async_init"]["allow_redirects"] is False
    assert captured["curl_async_req"]["allow_redirects"] is False


def test_http_impersonate_degrades_to_httpx_and_urllib(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(imp_mod, "_curl_requests", None)
    assert imp_mod.has_curl_cffi() is False

    seen: Dict[str, Any] = {}
    real_client = httpx.Client

    def _fake_httpx_client(**kw: Any) -> httpx.Client:
        seen["httpx_init"] = dict(kw)
        kw["transport"] = httpx.MockTransport(lambda req: httpx.Response(200, json={"via": "httpx"}))
        return real_client(**kw)

    monkeypatch.setattr(imp_mod._httpx, "Client", _fake_httpx_client)
    r_httpx = imp_mod.sync_request("GET", "https://example.com/fallback", timeout=6.0)
    assert r_httpx.backend == "httpx" and r_httpx.json()["via"] == "httpx"
    assert seen["httpx_init"]["trust_env"] is False
    assert seen["httpx_init"]["follow_redirects"] is False

    async def _run_async_httpx():
        async with imp_mod.async_client(timeout=6.0) as cli:
            assert cli.backend == "httpx"

    asyncio.run(_run_async_httpx())

    # 进一步降级到 urllib（无 curl_cffi 且无 httpx）
    monkeypatch.setattr(imp_mod, "_httpx", None)

    class _FakeResp:
        status = 201
        headers = {"X-Via": "urllib"}

        def read(self) -> bytes:
            return b'{"via":"urllib"}'

        def geturl(self) -> str:
            return "https://example.com/u"

        def __enter__(self):
            return self

        def __exit__(self, *_a: Any):
            return False

    class _FakeOpener:
        def open(self, req: Any, timeout: float = 15.0):
            seen["urllib_url"] = req.full_url
            seen["urllib_timeout"] = timeout
            return _FakeResp()

    monkeypatch.setattr(imp_mod.urllib.request, "build_opener", lambda *_h: _FakeOpener())
    r_urllib = imp_mod.sync_request("POST", "https://example.com/u", json={"k": 1}, timeout=7.5)
    assert r_urllib.backend == "urllib" and r_urllib.status_code == 201 and r_urllib.json()["via"] == "urllib"
    assert seen["urllib_timeout"] == 7.5


def test_protocol_clients_impersonate_and_fallback(monkeypatch: pytest.MonkeyPatch):
    # 1) DouyinClient._transport_request: curl_cffi 可用走指纹，不可用回退 urllib
    proto_dir = str(Path(__file__).resolve().parents[1] / "protocol")
    if proto_dir not in sys.path:
        sys.path.insert(0, proto_dir)
    import douyin_client_v5 as dv5

    cli = object.__new__(dv5.DouyinClient)
    cli.proxy_url = None
    cli._opener = None
    cli.ctx = dv5.CTX

    monkeypatch.setattr(imp_mod, "has_curl_cffi", lambda: True)
    monkeypatch.setattr(
        imp_mod,
        "sync_request",
        lambda m, u, **kw: imp_mod.ImpersonatedResponse(200, b'{"status_code":0,"via":"imp"}', {}, u, "curl_cffi"),
    )
    body, code = cli._transport_request("https://www.douyin.com/test", "GET", {"User-Agent": "UA"}, None)
    assert code == 200 and json.loads(body)["via"] == "imp"

    monkeypatch.setattr(imp_mod, "has_curl_cffi", lambda: False)

    class _FakeUrlopenResp:
        status = 200

        def read(self) -> bytes:
            return b'{"status_code":0,"via":"urllib"}'

        def __enter__(self):
            return self

        def __exit__(self, *_a: Any):
            return False

    monkeypatch.setattr(dv5.urllib.request, "urlopen", lambda req, **_kw: _FakeUrlopenResp())
    body2, code2 = cli._transport_request("https://www.douyin.com/test", "GET", {"User-Agent": "UA"}, None)
    assert code2 == 200 and json.loads(body2)["via"] == "urllib"

    # 2) XiaohongshuClient 指纹客户端 & netguard SSRF 校验不削弱
    xcli = xhs_mod.XiaohongshuClient()
    monkeypatch.setattr(imp_mod, "has_curl_cffi", lambda: True)
    with xcli._build_http_client(xhs_mod.DEFAULT_XHS_API_HEADERS) as sc:
        assert getattr(sc, "backend", "") == "curl_cffi"
    ac = xcli._build_async_http_client(xhs_mod.DEFAULT_XHS_API_HEADERS)
    assert getattr(ac, "backend", "") == "curl_cffi"

    monkeypatch.setattr(imp_mod, "has_curl_cffi", lambda: False)
    with xcli._build_http_client(xhs_mod.DEFAULT_XHS_API_HEADERS) as sc2:
        assert isinstance(sc2, httpx.Client)
    monkeypatch.setattr(netguard_mod, "resolved_ips_ok", lambda _h: (False, "私网 IP"))
    with pytest.raises(ValueError, match="SSRF"):
        xhs_mod._assert_safe_redirect_url("https://xhslink.com/a/test")


def test_publish_handoff_isolation_ttl_and_cdp_close():
    hoff_mod.clear_all_handoffs()
    closed_tags: List[str] = []
    cdp_calls: List[tuple] = []

    class _FakeCDP:
        async def send(self, method: str, params: Any = None):
            cdp_calls.append((method, params))
            if method == "Target.getTargetInfo":
                return {"targetInfo": {"targetId": "TGT_9527"}}
            return {"success": True}

        async def detach(self) -> None:
            cdp_calls.append(("detach", None))

    class _FakePageWithCDP:
        context = types.SimpleNamespace(new_cdp_session=lambda _p: asyncio.sleep(0, result=_FakeCDP()))

    h_a = hoff_mod.register_handoff(
        owner_id="tenant_a",
        platform="douyin",
        account_id="acc_1",
        reason="safe_mode",
        screenshot_path="/tmp/a.png",
        ttl_s=300.0,
        close_cb=lambda: closed_tags.append("a"),
        page=_FakePageWithCDP(),
    )
    h_b = hoff_mod.register_handoff(
        owner_id="tenant_b",
        platform="xiaohongshu",
        account_id="acc_2",
        reason="need_verify",
        screenshot_path="/tmp/b.png",
        ttl_s=0.05,
        close_cb=lambda: closed_tags.append("b"),
    )

    # 严格租户隔离
    assert hoff_mod.get_handoff(h_a["handoff_id"], "tenant_a") is not None
    assert hoff_mod.get_handoff(h_a["handoff_id"], "tenant_b") is None
    assert hoff_mod.get_handoff(h_a["handoff_id"], "admin_u", is_admin=True) is not None
    assert [x["handoff_id"] for x in hoff_mod.list_handoffs("tenant_a")] == [h_a["handoff_id"]]
    assert len(hoff_mod.list_handoffs("admin_u", is_admin=True, platform="douyin")) == 1
    assert hoff_mod.close_handoff(h_a["handoff_id"], "tenant_b")["ok"] is False

    # TTL 过期自动清理并触发关闭回调
    time.sleep(0.08)
    expired_ids = hoff_mod.cleanup_expired_handoffs()
    assert h_b["handoff_id"] in expired_ids
    assert "b" in closed_tags
    assert hoff_mod.get_handoff(h_b["handoff_id"], "tenant_b") is None

    # 异步关闭触发 CDP Target.closeTarget + 回调幂等
    res_close = asyncio.run(hoff_mod.aclose_handoff(h_a["handoff_id"], "tenant_a"))
    assert res_close["ok"] is True and res_close["status"] == "closed"
    assert ("Target.closeTarget", {"targetId": "TGT_9527"}) in cdp_calls
    assert closed_tags.count("a") == 1
    assert hoff_mod.get_handoff(h_a["handoff_id"], "tenant_a") is None


def test_fill_body_and_topics_mention_warning():
    typed_tokens: List[str] = []
    pressed_keys: List[str] = []

    class _MockLoc:
        def __init__(self, mention_count: int, suggest_visible: bool = False):
            self._mention_count = mention_count
            self._suggest_visible = suggest_visible
            self.filled: List[str] = []

        @property
        def first(self):
            return self

        async def click(self) -> None:
            return None

        async def fill(self, text: str) -> None:
            self.filled.append(text)

        async def is_visible(self, timeout: int = 500) -> bool:
            return self._suggest_visible

        async def count(self) -> int:
            return self._mention_count

        def locator(self, sel: str):
            return _MockLoc(self._mention_count if "data-mention" in sel else 0)

    class _MockKeyboard:
        async def type(self, text: str, delay: int = 0) -> None:
            typed_tokens.append(text)

        async def press(self, key: str) -> None:
            pressed_keys.append(key)

    class _MockPage:
        keyboard = _MockKeyboard()

        def __init__(self, mention_count: int):
            self._mention_count = mention_count

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

        def locator(self, sel: str):
            return _MockLoc(self._mention_count if "data-mention" in sel else 0, suggest_visible=False)

    # 1) 识别数量低于预期：必须返回清晰 warning（不静默吞掉）
    body_loc = _MockLoc(mention_count=1)
    r_warn = asyncio.run(dy_pub._fill_body_and_topics(_MockPage(1), body_loc, "正文测试", ["话题A", "#话题B"]))
    assert body_loc.filled == ["正文测试"]
    assert "#话题A" in typed_tokens and "#话题B" in typed_tokens
    assert "Enter" in pressed_keys
    assert r_warn["expected_topics"] == 2 and r_warn["recognized_topics"] == 1
    assert len(r_warn["warnings"]) == 1 and "[data-mention]" in r_warn["warnings"][0]

    # 2) 识别数量达标：无 warning
    body_loc_ok = _MockLoc(mention_count=2)
    r_ok = asyncio.run(dy_pub._fill_body_and_topics(_MockPage(2), body_loc_ok, "正文", ["话题A", "话题B"]))
    assert r_ok["recognized_topics"] == 2 and r_ok["warnings"] == []


def _make_fake_pw_harness(state: Dict[str, Any], *, mention_count: int = 1):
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
                return mention_count
            return 0

        async def is_visible(self, timeout: int = 1000) -> bool:
            return any(k in self.sel for k in ("contenteditable", 'button:has-text("发布")', 'input[placeholder*="标题"]'))

        async def set_input_files(self, paths: Any) -> None:
            state["uploaded"] = list(paths)

        async def fill(self, text: str) -> None:
            state.setdefault("fills", []).append((self.sel, text))

        async def click(self) -> None:
            state.setdefault("clicks", []).append(self.sel)

        def locator(self, sel: str):
            return _FakeLoc(sel)

    class _FakeCDP:
        async def send(self, method: str, params: Any = None):
            state.setdefault("cdp", []).append(method)
            return {"targetInfo": {"targetId": "T_DY"}} if method == "Target.getTargetInfo" else {}

        async def detach(self) -> None:
            return None

    class _FakeKeyboard:
        async def type(self, text: str, delay: int = 0) -> None:
            state.setdefault("typed", []).append(text)

        async def press(self, key: str) -> None:
            state.setdefault("pressed", []).append(key)

    class _FakePage:
        url = "https://creator.douyin.com/creator-micro/content/upload"
        keyboard = _FakeKeyboard()

        def __init__(self, ctx: Any):
            self.context = ctx

        def on(self, ev: str, cb: Any) -> None:
            state.setdefault("events", {})[ev] = cb

        async def goto(self, _u: str, **_kw: Any) -> None:
            return None

        async def wait_for_timeout(self, _ms: int) -> None:
            return None

        def locator(self, sel: str):
            return _FakeLoc(sel)

        async def screenshot(self, path: str, **_kw: Any) -> None:
            Path(path).write_bytes(b"\x89PNG\r\n\x1a\nMOCK_EVIDENCE")
            state.setdefault("screenshots", []).append(path)

    class _FakeContext:
        async def add_cookies(self, _c: Any) -> None:
            return None

        async def new_page(self):
            p = _FakePage(self)
            state["page"] = p
            return p

        async def new_cdp_session(self, _p: Any):
            return _FakeCDP()

        async def close(self) -> None:
            state["context_closed"] = True

    class _FakeBrowser:
        async def new_context(self, **_kw: Any):
            return _FakeContext()

        async def close(self) -> None:
            state["browser_closed"] = True

    class _FakePW:
        chromium = types.SimpleNamespace(launch=lambda **_kw: asyncio.sleep(0, result=_FakeBrowser()))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a: Any):
            state["pw_exited"] = True
            return False

    fake_mod = types.ModuleType("playwright.async_api")
    fake_mod.async_playwright = lambda: _FakePW()  # type: ignore[attr-defined]
    return fake_mod


def test_douyin_publish_safe_mode_evidence_and_dialog_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hoff_mod.clear_all_handoffs()
    monkeypatch.setattr(dy_pub, "PUBLISH_EVIDENCE_ROOT", tmp_path / "publish_evidence")
    monkeypatch.setattr(dy_pub, "_detect_login_or_verify", lambda _p: asyncio.sleep(0, result=None))

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake_mp4")
    state: Dict[str, Any] = {}
    monkeypatch.setitem(sys.modules, "playwright.async_api", _make_fake_pw_harness(state, mention_count=1))

    async def _run():
        res = await dy_pub.publish_to_douyin_creator(
            cookies={"sessionid": "ck_safe"},
            publish_type="video",
            title="安全模式测试",
            content="正文内容",
            tags=["话题一", "话题二"],
            file_paths=[str(video)],
            safe_mode=True,
            owner_id="tenant_safe",
            account_id="dy_acc_01",
        )
        # 校验 dialog 防卡死守卫已挂载且能自动 accept
        assert "dialog" in state["events"]
        accepted: List[bool] = []
        fake_dialog = types.SimpleNamespace(accept=lambda: asyncio.sleep(0, result=accepted.append(True)))
        state["events"]["dialog"](fake_dialog)
        await asyncio.sleep(0.01)
        assert accepted == [True]
        return res

    res = asyncio.run(_run())
    assert res["ok"] is True
    assert res["status"] == "awaiting_user"
    assert res["safe_mode"] is True
    assert res["handoff_id"].startswith("hoff_")
    assert res["evidence_screenshot"] and Path(res["evidence_screenshot"]).is_file()
    assert "tenant_safe" in res["evidence_screenshot"]
    # 安全模式绝不点击发布按钮，且浏览器现场保活未关闭
    assert not any('button:has-text("发布")' in c for c in state.get("clicks", []))
    assert state.get("browser_closed") is not True and state.get("pw_exited") is not True
    # [data-mention] 仅识别 1/2 时携带明确警告
    assert any("[data-mention]" in w for w in res.get("warnings", []))

    # 通过 publish_handoff 可查询并关闭，触发 CDP Target.closeTarget + 回收浏览器
    assert hoff_mod.get_handoff(res["handoff_id"], "tenant_safe") is not None
    assert hoff_mod.get_handoff(res["handoff_id"], "other_tenant") is None
    closed = asyncio.run(hoff_mod.aclose_handoff(res["handoff_id"], "tenant_safe"))
    assert closed["ok"] is True
    assert "Target.closeTarget" in state.get("cdp", [])
    assert state.get("context_closed") is True and state.get("browser_closed") is True and state.get("pw_exited") is True


def test_douyin_publish_keep_session_on_verify(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hoff_mod.clear_all_handoffs()
    monkeypatch.setattr(dy_pub, "PUBLISH_EVIDENCE_ROOT", tmp_path / "publish_evidence")
    monkeypatch.setattr(
        dy_pub,
        "_detect_login_or_verify",
        lambda _p: asyncio.sleep(0, result="抖音创作者中心触发了「滑动拼图」"),
    )

    video = tmp_path / "v.mp4"
    video.write_bytes(b"fake_mp4")
    state: Dict[str, Any] = {}
    monkeypatch.setitem(sys.modules, "playwright.async_api", _make_fake_pw_harness(state))

    res = asyncio.run(
        dy_pub.publish_to_douyin_creator(
            cookies={"sessionid": "ck_v"},
            publish_type="video",
            title="风控保活",
            content="内容",
            tags=[],
            file_paths=[str(video)],
            keep_session_on_verify=True,
            owner_id="u_verify",
            account_id="dy_acc_02",
        )
    )
    assert res["ok"] is False and res["need_verify"] is True and res["status"] == "awaiting_user"
    assert res["handoff_id"].startswith("hoff_")
    assert Path(res["evidence_screenshot"]).is_file()
    assert state.get("browser_closed") is not True
    asyncio.run(hoff_mod.aclose_handoff(res["handoff_id"], "u_verify"))
    assert state.get("browser_closed") is True
