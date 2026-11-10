# -*- coding: utf-8 -*-
"""任务 17: 直播间缩略窗在线播放 —— CDP Page.startScreencast 像素流。

为什么不直接 <video src=m3u8>:
  * console 前端依赖红线不装 hls.js / mpegts.js, Chrome 又不原生播 HLS;
  * 直播页 iframe 方案被实测的 CSP frame-ancestors 白名单拒绝
    (2026-10-20: frame-ancestors *.bytegecko.com *.douyin.com ..., 本站被拒)。

所以走真浏览器渲染 + CDP 抓帧: 只读播放 (不点击/不输入交互), 帧以 JPEG
base64 经 live_event_bus 推给前端 <img> 轮换; 放大/全屏都是纯 CSS 动作。

流程:
  launch headless chromium (cookies 注入同 live_ws) ->
  goto https://live.douyin.com/<web_rid> ->
  cdp Page.startScreencast(format=jpeg, everyNthFrame, maxWidth/Height) ->
  Page.screencastFrame 事件 -> 必须回 Page.screencastFrameAck 才能继续收帧 ->
  on_frame(base64 jpeg) -> api 层转投 live_event_bus (kind=thumb)。

抖动修复 (R8, 2026-10-21「像截图/不流畅/不完整」):
  * ack 在收到帧的第一时间是 always 发的 (收帧即回, 早于任何丢帧判断),
    不阻塞 Chrome 继续送帧;
  * 节流窗口内**不再直接丢弃**, 而是只保留最新一帧 (pending), 窗口到了
    立即投出去 —— 丢旧保新, 画面始终是页面此刻的最新状态;
  * 默认 min_interval 0.25 -> 0.2 (上限 ~5fps), quality 55 -> 62, 减少涂抹感。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, List, Optional


class ThumbFeed:
    """一个房间的缩略窗像素流。start(on_frame) 后回调收 JPEG base64 帧。"""

    def __init__(self, acct: Any, room_id: str, web_rid: str,
                 width: int = 640, height: int = 360,
                 quality: int = 62, every_nth: int = 1,
                 min_interval: float = 0.2):
        self.acct = acct
        self.room_id = str(room_id)
        self.web_rid = str(web_rid)
        self.width = max(320, min(int(width), 1280))
        self.height = max(180, min(int(height), 720))
        self.quality = max(20, min(int(quality), 90))
        self.every_nth = max(1, int(every_nth))
        self.min_interval = float(min_interval)
        # 运行态
        self.running = False
        self.frames = 0
        self.started_at: float = 0.0
        self.last_frame_at: float = 0.0
        self.last_error: Optional[str] = None
        self._task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()

    # ---------------------------------------------------------------- api
    def status(self) -> Dict[str, Any]:
        return {"room_id": self.room_id, "web_rid": self.web_rid,
                "running": self.running, "frames": self.frames,
                "started_at": self.started_at,
                "last_frame_at": self.last_frame_at,
                "last_error": self.last_error,
                "quality": self.quality,
                "min_interval": self.min_interval,
                "uptime_s": round(time.time() - self.started_at, 1)
                if self.started_at and self.running else 0}

    async def start(self, on_frame: Callable[[str], Any]) -> Dict[str, Any]:
        if self._task is not None and not self._task.done():
            return self.status()
        self._stop.clear()
        self._task = asyncio.create_task(self._run(on_frame),
                                         name="live-thumb-%s" % self.room_id)
        await asyncio.sleep(0.2)
        return self.status()

    async def stop(self) -> Dict[str, Any]:
        if self._task is None or self._task.done():
            return self.status()
        self._stop.set()
        try:
            await asyncio.wait_for(self._task, timeout=12.0)
        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
            pass
        self._task = None
        return self.status()

    # ------------------------------------------------------------- internals
    async def _run(self, on_frame: Callable[[str], Any]) -> None:
        try:
            from playwright.async_api import async_playwright  # noqa: PLC0415
        except Exception as exc:                            # noqa: BLE001
            self.last_error = "playwright unavailable: %s" % exc
            self.running = False
            return
        self.running = True
        self.started_at = time.time()
        self.frames = 0
        context = None
        try:
            from . import live_browser
            try:
                context = await live_browser.new_context(
                    acct=self.acct,
                    viewport={"width": max(960, self.width),
                              "height": max(540, self.height)})
            except Exception as exc:                     # noqa: BLE001
                self.last_error = "browser unavailable: %s" % exc
                self.running = False
                return
            async with live_browser.guard(context):
                page = await context.new_page()
                await page.goto("https://live.douyin.com/%s" % self.web_rid,
                                wait_until="domcontentloaded", timeout=45000)
                await page.wait_for_timeout(5000)            # 播放器起播
                cdp = await context.new_cdp_session(page)
                loop = asyncio.get_running_loop()
                last_emit = 0.0
                pending: List[Any] = [None]     # 节流窗口里只留最新一帧

                def emit_frame(data: str, now: float) -> None:
                    nonlocal last_emit
                    pending[0] = None
                    last_emit = now
                    self.frames += 1
                    self.last_frame_at = now
                    try:
                        cb = on_frame(data)
                        if asyncio.iscoroutine(cb):
                            loop.create_task(cb)
                    except Exception:                    # noqa: BLE001
                        pass

                def on_screen(evt: Dict[str, Any]) -> None:
                    # Playwright cdp session 的事件句柄收到的就是 params 本身
                    # (Py: {"data":..., "sessionId":...}); 同时兼容 {params:{...}} 包装。
                    params = (evt or {})
                    if isinstance(params, dict) and "params" in params \
                            and isinstance(params.get("params"), dict):
                        params = params["params"]
                    data = params.get("data")
                    sid = params.get("sessionId")
                    if sid:
                        # ack 必须在收帧时立刻回 (不等节流/不等解码), Chrome 只有
                        # 收到 ack 才继续送帧; 这里只 create_task, 不阻塞事件回调。
                        try:
                            loop.create_task(cdp.send(
                                "Page.screencastFrameAck", {"sessionId": sid}))
                        except Exception:                    # noqa: BLE001
                            pass
                    if not data or self._stop.is_set():
                        return
                    now = time.time()
                    pending[0] = data                        # 丢旧保新: 永远留最新帧
                    if now - last_emit >= self.min_interval:
                        emit_frame(data, now)

                cdp.on("Page.screencastFrame", on_screen)
                await cdp.send("Page.startScreencast",
                               {"format": "jpeg", "quality": self.quality,
                                "maxWidth": self.width,
                                "maxHeight": self.height,
                                "everyNthFrame": self.every_nth})
                await self._stop.wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:                             # noqa: BLE001
            self.last_error = "%s: %s" % (type(exc).__name__, exc)
        finally:
            self.running = False


# ---------------------------------------------------------------- registry

_FEEDS: Dict[str, ThumbFeed] = {}


def key_for(account_id: Optional[str], room_id: str) -> str:
    return "%s|%s" % (str(account_id or ''), str(room_id))


def get_feed(account_id: Optional[str], room_id: str) -> Optional[ThumbFeed]:
    return _FEEDS.get(key_for(account_id, room_id))


def remove_feed(account_id: Optional[str], room_id: str) -> None:
    _FEEDS.pop(key_for(account_id, room_id), None)


def put_feed(account_id: Optional[str], room_id: str, feed: ThumbFeed) -> None:
    _FEEDS[key_for(account_id, room_id)] = feed


def all_feeds() -> List[ThumbFeed]:
    return list(_FEEDS.values())


async def stop_account(account_id: Optional[str]) -> int:
    """删除/停用账号时, 停掉并清理该账号名下的全部画面流 (chromium 进程)."""
    prefix = "%s|" % str(account_id or "")
    n = 0
    for key in [k for k in _FEEDS if k.startswith(prefix)]:
        feed = _FEEDS.pop(key, None)
        if feed is None:
            continue
        try:
            await feed.stop()
        except Exception:
            pass
        n += 1
    return n
