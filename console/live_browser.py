# -*- coding: utf-8 -*-
"""多房间共享一个 Playwright / Chromium 实例。

背景 (2026-10-28 实测)
----------------------
旧实现里每个直播间 (弹幕 WS / 缩略窗) 都各自 ``async_playwright()`` +
``chromium.launch()``，一个房间约 11 个 Chromium 进程、~1.4 GB 内存；
8 路监控就是 ~11 GB，而且删除房间时若协程被取消，浏览器进程会残留。

现在统一由本模块持有 **一个** Playwright + **一个** Chromium，每个房间只
新建一个隔离的 ``BrowserContext``（cookies 互不串号）。同样 8 路监控，
Chromium 主进程 + 每房间渲染进程合计约 1.5–2.5 GB。

调用方约定::

    ctx = await live_browser.new_context(ua, cookies=[...])
    try:
        page = await ctx.new_page()
        ...
    finally:
        await live_browser.close_context(ctx)

``shutdown()`` 在应用退出时调用，关闭 browser 与 playwright。
"""
from __future__ import annotations

import asyncio
import glob
import os
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from .session_guard import CANONICAL_WEB_UA as DEFAULT_UA


def _playwright_chrome_hints() -> List[str]:
    local_app_data = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
    pattern = os.path.join(local_app_data, "ms-playwright", "chromium-*", "chrome-win*", "chrome.exe")
    return sorted(glob.glob(pattern), reverse=True)


_CHROME_HINTS = (
    os.environ.get("CONSOLE_CHROME_PATH") or "",
    os.environ.get("GOOGLE_CHROME_PATH") or "",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)

_LAUNCH_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--mute-audio",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
]

_pw: Any = None
_browser: Any = None
_contexts = 0
_lock = asyncio.Lock()
_last_error = ""


def _find_chrome() -> str:
    for path in (*_CHROME_HINTS[:2], *_playwright_chrome_hints(), *_CHROME_HINTS[2:]):
        if path and os.path.isfile(path):
            return path
    return ""


async def _launch(pw: Any) -> Any:
    """优先用 Playwright 自带 Chromium，失败再回退系统 Chrome。"""
    try:
        return await pw.chromium.launch(headless=True, args=_LAUNCH_ARGS)
    except Exception:
        path = _find_chrome()
        if not path:
            raise
        return await pw.chromium.launch(executable_path=path, headless=True,
                                        args=_LAUNCH_ARGS)


async def _ensure() -> Any:
    """返回已连接的共享 browser；必要时启动 Playwright 与 Chromium。"""
    global _pw, _browser, _last_error
    browser = _browser
    if browser is not None and browser.is_connected():
        return browser
    _browser = None
    try:
        from playwright.async_api import async_playwright  # noqa: PLC0415
    except Exception as exc:                              # noqa: BLE001
        _last_error = "playwright unavailable: %s" % exc
        raise
    if _pw is None:
        _pw = await async_playwright().start()
    try:
        _browser = await _launch(_pw)
    except Exception as exc:                              # noqa: BLE001
        _last_error = "%s: %s" % (type(exc).__name__, exc)
        # Playwright 偶发首启失败，重试一次再放弃。
        _browser = await _launch(_pw)
    _last_error = ""
    return _browser


def _cookies_for(acct: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for k, v in (getattr(acct, "cookies", {}) or {}).items():
        if not k or v is None:
            continue
        out.append({"name": str(k), "value": str(v),
                    "domain": ".douyin.com", "path": "/",
                    "secure": True, "httpOnly": False,
                    "sameSite": "Lax"})
    return out


def account_ua(acct: Any) -> str:
    return ((getattr(acct, "sign_material", {}) or {}).get("user_agent")
            or DEFAULT_UA)


async def new_context(ua: Optional[str] = None,
                      viewport: Optional[Dict[str, int]] = None,
                      acct: Any = None) -> Any:
    """新建隔离 context（同一浏览器内 cookies 互不影响）。"""
    global _contexts
    async with _lock:
        browser = await _ensure()
        kwargs: Dict[str, Any] = {"locale": "zh-CN",
                                  "user_agent": ua or account_ua(acct)}
        if viewport:
            kwargs["viewport"] = viewport
        # 账号独立代理沙箱: 隔离至当前 BrowserContext 出口
        if acct is not None:
            pw_proxy = None
            if hasattr(acct, "get_playwright_proxy"):
                pw_proxy = acct.get_playwright_proxy()
            elif getattr(acct, "proxy_url", None):
                p = getattr(acct, "proxy_url")
                import urllib.parse
                parsed = urllib.parse.urlsplit(p)
                server = f"{parsed.scheme}://{parsed.hostname}"
                if parsed.port:
                    server += f":{parsed.port}"
                pw_proxy = {"server": server}
                if parsed.username:
                    pw_proxy["username"] = urllib.parse.unquote(parsed.username)
                if parsed.password:
                    pw_proxy["password"] = urllib.parse.unquote(parsed.password)
            if pw_proxy:
                kwargs["proxy"] = pw_proxy
        context = await browser.new_context(**kwargs)
        _contexts += 1
    cookies = _cookies_for(acct) if acct is not None else []
    if cookies:
        try:
            await context.add_cookies(cookies)
        except Exception:                                # noqa: BLE001
            pass
    return context


async def close_context(context: Any) -> None:
    """关闭 context。shield 防止上层协程被取消时漏关 (旧版泄漏根因)。"""
    global _contexts
    if context is None:
        return
    try:
        await asyncio.shield(context.close())
    except Exception:                                    # noqa: BLE001
        pass
    finally:
        _contexts = max(0, _contexts - 1)


@asynccontextmanager
async def guard(context: Any):
    """``async with live_browser.guard(ctx):`` 保证任何退出路径都关闭 context。"""
    try:
        yield context
    finally:
        await close_context(context)


async def shutdown() -> None:
    """应用退出：关闭浏览器与 Playwright。"""
    global _pw, _browser, _contexts
    browser, _browser = _browser, None
    pw, _pw = _pw, None
    _contexts = 0
    if browser is not None:
        try:
            await asyncio.shield(browser.close())
        except Exception:                                # noqa: BLE001
            pass
    if pw is not None:
        try:
            await pw.stop()
        except Exception:                                # noqa: BLE001
            pass


def stats() -> Dict[str, Any]:
    """运行态：共享浏览器状态 + Python/Chromium 实际内存占用。"""
    browser = _browser
    out: Dict[str, Any] = {
        "shared": True,
        "connected": bool(browser is not None and browser.is_connected()),
        "contexts": _contexts,
        "last_error": _last_error,
    }
    try:
        import psutil  # noqa: PLC0415
        me = psutil.Process()
        out["python_rss_mb"] = round(me.memory_info().rss / (1024 ** 2), 1)
        procs = []
        for child in me.children(recursive=True):
            try:
                name = (child.name() or "").lower()
            except Exception:                            # noqa: BLE001
                continue
            if "chrome" in name or "headless" in name:
                procs.append(child)
        rss = 0
        alive = 0
        for proc in procs:
            try:
                rss += proc.memory_info().rss
                alive += 1
            except Exception:                            # noqa: BLE001
                continue
        out["chromium_procs"] = alive
        out["chromium_rss_mb"] = round(rss / (1024 ** 2), 1)
    except Exception:                                    # noqa: BLE001
        pass
    return out
