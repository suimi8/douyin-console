# -*- coding: utf-8 -*-
"""抖音官方网页浏览器真实发送通道（Playwright + 本机 Chrome/Edge）。

设计动机：
1. **私信真发（防 KICK）**：
   实测表明，对 ``imapi.douyin.com/v1/message/send``（Web ``aid=6383``）直接发起
   合成 Protobuf HTTP 请求（即便经 CDP 转发）会被服务端返回 ``{"decision":"KICK"}``
   并立刻作废当前账号的整个登录会话。
   本通道复用本机真实 Chrome/Edge 加载 ``https://www.douyin.com`` 官方网页，通过抖音
   官方前端界面（主页「私信」按钮或顶栏私信抽屉）输入并发送消息，由抖音官方 JS +
   IM SDK + ``bdms`` + ``securitySDK`` 完成签名与加密传输，同时监听真实
   ``/v1/message/send`` 网络响应提取 ``server_message_id``，避免合成协议 KICK。

2. **评论发布容灾（防 HTTP 403 / non-json）**：
   当纯协议 ``POST /aweme/v1/web/comment/publish`` 遭遇 403 / 非 JSON / 风控拦截时，
   自动切入真实打开的 ``https://www.douyin.com/video/{aweme_id}`` 页面：
   - 一级评论优先走真实 DOM 评论框提交，并监听 ``/aweme/v1/web/comment/publish`` 响应；
   - 楼中楼回复（指定 ``reply_id`` / ``reply_to_reply_id``）或 DOM 兜底走页内同源
     ``XMLHttpRequest``，由页面已加载的 ``window.bdms`` 与 ``window.securitySDK``
     自动挂钩追加真实 ``a_bogus`` / ``x-secsdk-web-signature`` / ``bd-ticket-guard-*``
     与 ``x-secsdk-csrf-token``。

安全与合规约束：
- 本模块只提供底层传输能力，**绝不绕过上层安全闸门**（调用前必须由 ``SendGate`` /
  ``security.allow_write`` / 限频配额放行）。
- 检测到登录失效（``status_code=8`` / 未登录）时立即中止并返回明确重登提示。
- 检测到滑块/验证码（CAPTCHA）时**绝不尝试破解或绕过**，立即中止并提示人工处理。
- 每个账号独立上下文 + 独立异步锁 + 闲置超时自动回收，避免浏览器进程泄漏。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import session_guard as _sg

logger = logging.getLogger("console.browser_channel")

DEFAULT_UA = _sg.CANONICAL_WEB_UA

# 闲置回收时间（秒）：无发送请求超过 5 分钟自动关闭 Chromium 释放内存
IDLE_TTL_SECONDS = 300.0


class BrowserChannelError(RuntimeError):
    """浏览器通道执行失败的结构化异常。"""

    def __init__(self, code: str, message: str, detail: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = str(code or "browser_error")
        self.message = str(message or "浏览器通道发送失败")
        self.detail = detail or {}


def _find_browser_executable() -> str:
    """查找本机可用的 Chrome / Edge / Chromium 可执行文件路径（不启动进程）。"""
    env_path = (os.environ.get("DY_BROWSER_EXECUTABLE") or "").strip()
    if env_path and Path(env_path).is_file():
        return env_path

    candidates: List[str] = []
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA") or ""
        prog_files = os.environ.get("PROGRAMFILES") or r"C:\Program Files"
        prog_x86 = os.environ.get("PROGRAMFILES(X86)") or r"C:\Program Files (x86)"
        candidates.extend([
            os.path.join(prog_files, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(prog_x86, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(local_app, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(prog_x86, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(prog_files, "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(local_app, "Microsoft", "Edge", "Application", "msedge.exe"),
        ])
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                candidates.append(found)

    for p in candidates:
        if p and Path(p).is_file():
            return p
    return ""


def _playwright_installed() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("playwright.async_api") is not None
    except Exception:
        return False


def browser_channel_status() -> Dict[str, Any]:
    """快速探测浏览器发送通道是否可用（<2ms，不启动任何浏览器）。"""
    disabled = (os.environ.get("DY_DISABLE_BROWSER_SEND") or "").strip().lower() in ("1", "true", "yes")
    if disabled:
        return {
            "available": False,
            "playwright_installed": _playwright_installed(),
            "executable_path": "",
            "active_sessions": 0,
            "reason": "环境变量 DY_DISABLE_BROWSER_SEND 已禁用浏览器发送通道",
        }
    pw_ok = _playwright_installed()
    exe = _find_browser_executable()
    available = bool(pw_ok and exe)
    reason = ""
    if not pw_ok:
        reason = "未安装 playwright 依赖"
    elif not exe:
        reason = "本机未找到 Chrome/Edge 浏览器可执行文件"
    mgr = _MANAGER
    active = len(mgr._sessions) if mgr is not None else 0
    return {
        "available": available,
        "playwright_installed": pw_ok,
        "executable_path": exe,
        "active_sessions": active,
        "reason": reason,
    }


def is_available() -> bool:
    return bool(browser_channel_status().get("available"))


def _cookie_fingerprint(cookies: Dict[str, str]) -> str:
    """对账号关键会话 Cookie 计算摘要，Cookie 更新时自动刷新浏览器会话。"""
    keys = ("sessionid", "sessionid_ss", "sid_guard", "sid_tt", "ttwid", "passport_csrf_token")
    parts = [f"{k}={cookies.get(k, '')}" for k in keys]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _to_playwright_cookies(cookies: Dict[str, str]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for k, v in (cookies or {}).items():
        name = str(k or "").strip()
        if not name or v is None:
            continue
        out.append({
            "name": name,
            "value": str(v),
            "domain": ".douyin.com",
            "path": "/",
            "secure": True,
        })
    return out


class _AccountSession:
    def __init__(self, account_id: str):
        self.account_id = account_id
        self.lock = asyncio.Lock()
        self.pw = None
        self.browser = None
        self.context = None
        self.page = None
        self.cookie_fp = ""
        self.proxy = ""
        self.last_used = time.time()
        self.loop = None

    async def close(self) -> None:
        for obj, meth in (
            (self.page, "close"),
            (self.context, "close"),
            (self.browser, "close"),
            (self.pw, "stop"),
        ):
            if obj is not None:
                try:
                    await getattr(obj, meth)()
                except Exception:
                    pass
        self.page = None
        self.context = None
        self.browser = None
        self.pw = None
        self.cookie_fp = ""


class DouyinBrowserManager:
    """管理每个账号复用的 Playwright Chromium 页面上下文。"""

    def __init__(self):
        self._sessions: Dict[str, _AccountSession] = {}

    def _get_slot(self, account_id: str) -> _AccountSession:
        key = str(account_id or "default")
        slot = self._sessions.get(key)
        cur_loop = asyncio.get_running_loop()
        if slot is None:
            slot = _AccountSession(key)
            slot.loop = cur_loop
            self._sessions[key] = slot
        elif slot.loop is not None and slot.loop is not cur_loop:
            # Event loop changed (e.g. asyncio.run across calls): reset slot cleanly
            slot = _AccountSession(key)
            slot.loop = cur_loop
            self._sessions[key] = slot
        return slot

    async def sweep_idle(self) -> None:
        now = time.time()
        for key, slot in list(self._sessions.items()):
            if slot.page is not None and (now - slot.last_used) > IDLE_TTL_SECONDS:
                if not slot.lock.locked():
                    try:
                        await slot.close()
                    except Exception:
                        pass

    async def close_account(self, account_id: str) -> None:
        slot = self._sessions.pop(str(account_id or "default"), None)
        if slot is not None:
            await slot.close()

    async def close_all(self) -> None:
        for slot in list(self._sessions.values()):
            await slot.close()
        self._sessions.clear()

    async def _ensure_page(
        self,
        slot: _AccountSession,
        cookies: Dict[str, str],
        proxy: Optional[str] = None,
    ):
        st = browser_channel_status()
        if not st["available"]:
            raise BrowserChannelError(
                "browser_unavailable",
                f"本机浏览器发送通道不可用：{st.get('reason') or '缺少 Playwright 或 Chrome/Edge'}",
            )
        fp = _cookie_fingerprint(cookies)
        proxy_str = str(proxy or "").strip()

        # 如果已有页面且代理与 Cookie 摘要均未变化、页面未关闭，则直接复用；
        # 一旦 Cookie 发生变化（例如重新扫码/导入新 Cookie），彻底重建上下文与页面，
        # 避免旧页面仍停留在未登录 DOM 状态。
        if slot.page is not None:
            try:
                if not slot.page.is_closed() and slot.proxy == proxy_str and slot.cookie_fp == fp:
                    slot.last_used = time.time()
                    return slot.page
            except Exception:
                pass
            await slot.close()

        from playwright.async_api import async_playwright

        # 打开真实浏览器前，先避让同账号正在运行的 frontier-im WS 长连接，避免两套连接互踢
        await self._yield_im_ws(slot.account_id)

        headless = (os.environ.get("DY_BROWSER_HEADLESS") or "1").strip().lower() not in ("0", "false", "no")
        launch_kwargs: Dict[str, Any] = {
            "executable_path": st["executable_path"],
            "headless": headless,
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-infobars",
                "--mute-audio",
            ],
        }
        if proxy_str:
            launch_kwargs["proxy"] = {"server": proxy_str}

        pw = await async_playwright().start()
        try:
            browser = await pw.chromium.launch(**launch_kwargs)
            context = await browser.new_context(
                viewport={"width": 1366, "height": 860},
                user_agent=DEFAULT_UA,
                extra_http_headers={
                    "Sec-CH-UA": '"Chromium";v="136", "Not.A/Brand";v="24", "Google Chrome";v="136"',
                    "Sec-CH-UA-Mobile": "?0",
                    "Sec-CH-UA-Platform": '"Windows"',
                },
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
            )
            await context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            pw_cookies = _to_playwright_cookies(cookies)
            if pw_cookies:
                await context.add_cookies(pw_cookies)
            page = await context.new_page()
            slot.pw = pw
            slot.browser = browser
            slot.context = context
            slot.page = page
            slot.cookie_fp = fp
            slot.proxy = proxy_str
            slot.last_used = time.time()
            return page
        except Exception as exc:
            try:
                await pw.stop()
            except Exception:
                pass
            raise BrowserChannelError(
                "browser_launch_failed",
                f"启动本机 Chrome/Edge 通道失败: {exc}",
            )

    async def _yield_im_ws(self, account_id: str) -> None:
        """浏览器通道打开抖音网页前主动暂停同账号 IM WS，防止双长连接互踢掉线。"""
        aid = str(account_id or "").strip()
        if not aid or aid == "default":
            return
        try:
            from . import im_ws as _imws
            cli = _imws._CLIENTS.get(aid)
            if cli is not None and bool(cli.status().get("running")):
                logger.info("[browser_channel] account=%s 发信前自动暂停 IM WS 避免与网页互踢", aid)
                await asyncio.to_thread(_imws.stop_ws_client, aid, 4.0)
        except Exception:
            pass

    async def _sync_cookies_back(self, slot: _AccountSession, account_id: str) -> None:
        """将浏览器内抖音自动续签/刷新的 Cookie 安全回写到账号库，延长会话寿命。"""
        if slot.context is None:
            return
        aid = str(account_id or "").strip()
        if not aid or aid == "default":
            return
        try:
            pw_cks = await slot.context.cookies(["https://www.douyin.com", "https://imapi.douyin.com"])
            refreshed = _sg.extract_playwright_cookies(pw_cks)
            if refreshed:
                await asyncio.to_thread(_sg.persist_refreshed_cookies_sync, aid, refreshed)
            # 顺便把页面内 security-sdk 的 TicketGuard EC 私钥与 ticket 回写账号，
            # 让后续纯协议 POST /comment/publish 也能离线生成完整 bd-ticket-guard-client-data。
            if slot.page is not None and not slot.page.is_closed():
                sec_mat = await slot.page.evaluate(r"""async () => {
                    function readLS(k){
                        try {
                            const v = localStorage.getItem(k);
                            if (!v) return '';
                            try { const o = JSON.parse(v); return (o && o.data) ? o.data : v; } catch(_) { return v; }
                        } catch(_) { return ''; }
                    }
                    const out = {};
                    try {
                        const c = window.securitySDK && window.securitySDK.cryptoSDK;
                        if (c && typeof c.getKeysInfo === 'function') {
                            for (const ct of ['cookie', 'header']) {
                                try {
                                    const ki = await c.getKeysInfo({certType: ct, scene: 'web_protect'});
                                    if (ki && ki.crypt && ki.crypt.ec_privateKey && !out.tg_priv_key) {
                                        out.tg_priv_key = String(ki.crypt.ec_privateKey);
                                    }
                                    if (ki && ki.sign) {
                                        if (ki.sign.ticket && !out.tg_ticket) out.tg_ticket = String(ki.sign.ticket);
                                        if (ki.sign.ts_sign && !out.tg_ts_sign) out.tg_ts_sign = String(ki.sign.ts_sign);
                                        if (ki.sign.aes_sign_safari && !out.tg_aes_sign_safari) out.tg_aes_sign_safari = String(ki.sign.aes_sign_safari);
                                    }
                                } catch(_) {}
                            }
                            if (typeof c.getServerCert === 'function') {
                                try {
                                    const sc = await c.getServerCert();
                                    if (sc && String(sc).includes('BEGIN CERTIFICATE')) out.tg_server_cert = String(sc);
                                } catch(_) {}
                            }
                        }
                    } catch(_) {}
                    try {
                        const s = JSON.parse(readLS('security-sdk/s_sdk_sign_data_key/web_protect') || '{}');
                        if (s.ticket && !out.tg_ticket) out.tg_ticket = String(s.ticket);
                        if (s.ts_sign && !out.tg_ts_sign) out.tg_ts_sign = String(s.ts_sign);
                        if (s.aes_sign_safari && !out.tg_aes_sign_safari) out.tg_aes_sign_safari = String(s.aes_sign_safari);
                    } catch(_) {}
                    try {
                        const c = JSON.parse(readLS('security-sdk/s_sdk_crypt_sdk') || '{}');
                        if (c.ec_privateKey && !out.tg_priv_key) out.tg_priv_key = String(c.ec_privateKey);
                    } catch(_) {}
                    if (!out.tg_server_cert) {
                        try {
                            for (const k of ['security-sdk/s_sdk_server_cert_key', 'dtrait-sdk/s_sdk_server_cert_key']) {
                                const cv = localStorage.getItem(k);
                                if (!cv) continue;
                                try { const co = JSON.parse(cv); if (co && co.cert) { out.tg_server_cert = String(co.cert); break; } } catch(_) {}
                                if (cv.includes('BEGIN CERTIFICATE')) { out.tg_server_cert = String(cv); break; }
                            }
                        } catch(_) {}
                    }
                    return out;
                }""")
                if isinstance(sec_mat, dict) and any(sec_mat.values()):
                    from .accounts import store as _acct_store
                    await asyncio.to_thread(_acct_store().update, aid, security_material=sec_mat)
        except Exception:
            pass

    async def _wait_page_settled(self, page, timeout_s: float = 8.0) -> None:
        """等待页面完成 SPA/重定向（如 /video/ -> /note/ 跳转），避免 evaluate 撞上上下文销毁。"""
        deadline = time.time() + max(1.0, float(timeout_s))
        settled_ticks = 0
        while time.time() < deadline:
            try:
                title = str(await page.title() or "").strip()
                ready = await page.evaluate("() => document.readyState")
                if title and not title.lower().startswith("loading") and ready in ("interactive", "complete"):
                    settled_ticks += 1
                    if settled_ticks >= 2:
                        break
                else:
                    settled_ticks = 0
            except Exception:
                settled_ticks = 0
            await page.wait_for_timeout(400)
        await page.wait_for_timeout(400)

    async def _eval_resilient(self, page, script: str, arg: Any = None, retries: int = 2) -> Any:
        """在可能发生 SPA 重定向的页面内安全执行 evaluate，遇到上下文销毁时等待稳定后重试。"""
        last_exc: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                if arg is None:
                    return await page.evaluate(script)
                return await page.evaluate(script, arg)
            except Exception as exc:
                msg = str(exc)
                last_exc = exc
                if attempt < retries and (
                    "Execution context was destroyed" in msg
                    or "Cannot find context" in msg
                    or "navigation" in msg.lower()
                ):
                    await self._wait_page_settled(page, timeout_s=5.0)
                    continue
                raise
        raise last_exc  # pragma: no cover

    async def _check_guard_and_login(self, page, account_id: str = "") -> Dict[str, Any]:
        """检查页面是否存在验证码拦截或登录态失效。绝不绕过验证码。"""
        # 1. 检测 CAPTCHA / 安全验证弹窗
        captcha_hit = await self._eval_resilient(page, """() => {
            const sels = [
                '#captcha_container',
                '.captcha_verify_container',
                '.secsdk-captcha-drag-wrapper',
                'iframe[src*="verify"]',
                'iframe[src*="captcha"]'
            ];
            for (const s of sels) {
                const el = document.querySelector(s);
                if (el) {
                    const r = el.getBoundingClientRect();
                    if (r.width > 40 && r.height > 40) return s;
                }
            }
            const txt = (document.body && document.body.innerText) ? document.body.innerText.slice(0, 1200) : '';
            if (txt.includes('请完成下列验证') || txt.includes('拖动下方滑块完成拼图') || txt.includes('验证通过后继续访问')) {
                return 'captcha_text';
            }
            return '';
        }""")
        if captcha_hit:
            msg_cap = "抖音触发了安全验证（滑块/验证码），已自动暂停发送；请手动完成验证后再试。"
            if account_id:
                _sg.mark_session_invalid(account_id, msg_cap, code="captcha_required", cooldown_s=1800.0)
            raise BrowserChannelError(
                "captcha_required",
                msg_cap,
                {"selector": captcha_hit},
            )

        # 2. 在同源页面内验证当前会话是否真实登录
        prof = await self._eval_resilient(page, """async () => {
            try {
                const r = await fetch('/aweme/v1/web/user/profile/self/?device_platform=webapp&aid=6383&channel=channel_pc_web', {
                    method: 'GET',
                    credentials: 'include'
                });
                const t = await r.text();
                try {
                    const j = JSON.parse(t);
                    const u = j.user || {};
                    return {
                        http: r.status,
                        sc: j.status_code,
                        msg: j.status_msg || '',
                        uid: String(u.uid || ''),
                        nickname: String(u.nickname || '')
                    };
                } catch (_) {
                    return { http: r.status, sc: -1, msg: t.slice(0, 120), uid: '', nickname: '' };
                }
            } catch (e) {
                return { http: -1, sc: -1, msg: String(e), uid: '', nickname: '' };
            }
        }""")
        sc = prof.get("sc")
        msg = str(prof.get("msg") or "")
        uid = str(prof.get("uid") or "")
        if sc == 8 or "未登录" in msg or (sc == 0 and not uid):
            msg_exp = (
                "当前抖音账号登录态已失效（可能因 Cookie 过期或此前触发 KICK 踢线），"
                "请在「个人中心 → 托管抖音号」重新扫码或导入 Cookie 后重试。"
            )
            if account_id:
                _sg.mark_session_invalid(account_id, msg_exp, code="session_expired")
            raise BrowserChannelError(
                "session_expired",
                msg_exp,
                {"profile_check": prof},
            )
        if account_id and uid:
            _sg.mark_session_healthy(account_id)
        return prof

    # ---------------------------------------------------------------- 私信发送
    async def send_dm(
        self,
        *,
        account_id: str,
        cookies: Dict[str, str],
        self_uid: str,
        peer_uid: str,
        text: str,
        conversation_id: str = "",
        peer_sec_uid: str = "",
        peer_nickname: str = "",
        proxy: Optional[str] = None,
        timeout: float = 35.0,
    ) -> Dict[str, Any]:
        """通过抖音官方 Web 私信 UI 发送文本消息，并拦截真实 /v1/message/send 响应。"""
        from .im_resp import parse_send_response

        slot = self._get_slot(account_id)
        async with slot.lock:
            page = await self._ensure_page(slot, cookies, proxy=proxy)
            slot.last_used = time.time()

            captured: List[Dict[str, Any]] = []
            send_event = asyncio.Event()

            async def _on_response(resp):
                try:
                    u = resp.url or ""
                    if "imapi.douyin.com/v1/message/send" in u and resp.request.method.upper() == "POST":
                        raw = await resp.body()
                        captured.append({
                            "status": resp.status,
                            "url": u,
                            "raw": raw,
                            "headers": dict(resp.headers or {}),
                        })
                        send_event.set()
                except Exception:
                    pass

            page.on("response", _on_response)
            try:
                # Step 1: 打开目标页面并校验登录态
                target_url = (
                    f"https://www.douyin.com/user/{peer_sec_uid}"
                    if peer_sec_uid
                    else "https://www.douyin.com/"
                )
                if not page.url.startswith(target_url):
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=min(timeout * 1000, 30000))
                    await page.wait_for_timeout(2500)

                await self._check_guard_and_login(page, account_id=account_id)

                # Step 2: 打开对应会话的官方私信输入框
                composer_ready = False
                if peer_sec_uid:
                    composer_ready = await self._open_chat_from_profile(page)
                if not composer_ready:
                    composer_ready = await self._open_chat_from_header_drawer(
                        page,
                        peer_nickname=peer_nickname,
                        peer_uid=peer_uid,
                    )
                if not composer_ready:
                    raise BrowserChannelError(
                        "peer_not_found",
                        f"未能定位到目标会话（{peer_nickname or peer_uid}）的抖音官方私信输入框；"
                        "请确认对方未设置私信隐私限制，且会话列表已刷新。",
                        {"peer_uid": peer_uid, "peer_sec_uid": peer_sec_uid, "peer_nickname": peer_nickname},
                    )

                # 再次检测点击私信后是否弹出验证码
                await self._check_guard_and_login(page, account_id=account_id)

                # Step 3: 在官方私信输入框键入并发送
                sent_trigger = await self._type_and_submit_dm(page, text)
                if not sent_trigger:
                    raise BrowserChannelError(
                        "ui_rejected",
                        "已打开私信窗口，但未能激活输入框或触发发送动作。",
                    )

                # Step 4: 等待拦截 /v1/message/send 响应（最长 12 秒）
                try:
                    await asyncio.wait_for(send_event.wait(), timeout=12.0)
                except asyncio.TimeoutError:
                    # 再查一次页面内抖音提示文案（例如“对方设置了私信限制”/“非互关仅可发一条”）
                    ui_toast = await self._read_douyin_toast(page)
                    await self._check_guard_and_login(page, account_id=account_id)
                    if ui_toast:
                        raise BrowserChannelError(
                            "ui_rejected",
                            f"抖音网页端拒绝发送：{ui_toast}",
                            {"toast": ui_toast},
                        )
                    raise BrowserChannelError(
                        "timeout",
                        "已触发页面发送，但 12 秒内未捕获到抖音 /v1/message/send 响应，请检查网络或对方私信设置。",
                    )

                hit = captured[-1]
                raw = hit.get("raw") or b""
                parsed = parse_send_response(raw)
                if parsed.get("kind") == "json":
                    dec = str(parsed.get("decision") or parsed.get("raw_text") or "KICK")[:120]
                    raise BrowserChannelError(
                        "upstream_error",
                        f"抖音服务端返回拦截判定：{dec}",
                        {"parsed": parsed},
                    )
                st_code = parsed.get("status")
                smi = parsed.get("server_message_id")
                if st_code not in (0, None):
                    raise BrowserChannelError(
                        "upstream_error",
                        f"抖音服务端返回错误 status={st_code}: {parsed.get('message') or ''}",
                        {"parsed": parsed},
                    )
                if not smi:
                    ui_toast = await self._read_douyin_toast(page)
                    raise BrowserChannelError(
                        "upstream_error",
                        f"抖音响应未返回 server_message_id{('：' + ui_toast) if ui_toast else ''}",
                        {"parsed": parsed, "toast": ui_toast},
                    )
                slot.last_used = time.time()
                await self._sync_cookies_back(slot, account_id)
                _sg.mark_session_healthy(account_id)
                return {
                    "ok": True,
                    "status": 0,
                    "message": "OK",
                    "server_message_id": str(smi),
                    "log_id": parsed.get("log_id") or "",
                    "transport": "browser_web_ui",
                    "conversation_id": conversation_id,
                }
            finally:
                try:
                    page.remove_listener("response", _on_response)
                except Exception:
                    pass

    async def _find_dm_composer_box(self, page) -> Optional[Dict[str, float]]:
        """在当前页面查找位于私信对话框/抽屉内的可见输入框（严格排除顶部搜索栏）。"""
        return await page.evaluate("""() => {
            const isVisible = (el) => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                if (r.width < 80 || r.height < 18) return false;
                const st = window.getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false;
                return r.top > 80 && r.bottom <= window.innerHeight + 10;
            };
            const cands = Array.from(document.querySelectorAll(
                '[contenteditable="true"], textarea'
            )).filter((el) => {
                if (!isVisible(el)) return false;
                const ph = (el.getAttribute('placeholder') || el.getAttribute('aria-label') || '').toLowerCase();
                if (ph.includes('搜索') || ph.includes('search')) return false;
                if (el.closest('header') && !el.closest('[class*="chat"], [class*="im"], [class*="message"], [class*="Message"], [role="dialog"]')) {
                    return false;
                }
                // 优先排除视频评论区输入框（评论框 placeholder 通常含“善语”/“评论”）
                if (ph.includes('善语') || ph.includes('评论')) return false;
                const near = (el.parentElement ? el.parentElement.innerText : '') || '';
                if (near.includes('善语结善缘') || near.includes('留下你的精彩评论')) return false;
                return true;
            });
            if (!cands.length) return null;
            // 优先选带 DraftEditor / im / chat / message 上下文的最后一个可见输入区
            cands.sort((a, b) => {
                const score = (el) => {
                    let s = 0;
                    if (el.closest('[class*="im"], [class*="IM"], [class*="chat"], [class*="Chat"], [class*="message"], [class*="Message"], [role="dialog"]')) s += 10;
                    if (el.getAttribute('contenteditable') === 'true') s += 3;
                    const r = el.getBoundingClientRect();
                    s += r.right / 1000;
                    return s;
                };
                return score(b) - score(a);
            });
            const best = cands[0];
            const r = best.getBoundingClientRect();
            return { x: r.x + Math.min(r.width / 2, 60), y: r.y + r.height / 2, width: r.width, height: r.height };
        }""")

    async def _open_chat_from_profile(self, page) -> bool:
        """在用户主页点击官方「私信」按钮打开聊天窗口。"""
        # 如果输入框已经在视口内直接复用
        if await self._find_dm_composer_box(page):
            return True
        btn_box = await page.evaluate("""() => {
            const byAttr = document.querySelector('[data-e2e="user-info-message-btn"]');
            if (byAttr) {
                const r = byAttr.getBoundingClientRect();
                if (r.width > 10 && r.height > 10) return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
            }
            const nodes = Array.from(document.querySelectorAll('button, [role="button"], div, span'));
            for (const el of nodes) {
                const t = (el.innerText || '').trim();
                if (t !== '私信') continue;
                const r = el.getBoundingClientRect();
                // 跳过顶栏 y < 70 的全局按钮，只点主页操作区里的「私信」按钮
                if (r.top >= 70 && r.width >= 30 && r.width <= 200 && r.height >= 20 && r.height <= 64) {
                    return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
                }
            }
            return null;
        }""")
        if not btn_box:
            return False
        await page.mouse.click(btn_box["x"], btn_box["y"])
        for _ in range(10):
            await page.wait_for_timeout(500)
            if await self._find_dm_composer_box(page):
                return True
        return False

    async def _open_chat_from_header_drawer(
        self,
        page,
        *,
        peer_nickname: str = "",
        peer_uid: str = "",
    ) -> bool:
        """点击顶栏「私信」图标打开私信抽屉并选择对应会话。"""
        if not page.url.startswith("https://www.douyin.com"):
            await page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=25000)
            await page.wait_for_timeout(2500)

        header_btn = await page.evaluate("""() => {
            const nodes = Array.from(document.querySelectorAll('a, button, div, span'));
            for (const label of ['私信', '消息']) {
                for (const el of nodes) {
                    const t = (el.innerText || '').trim();
                    if (t !== label) continue;
                    const r = el.getBoundingClientRect();
                    if (r.top < 80 && r.width > 12 && r.height > 12 && r.left > 600) {
                        return { x: r.x + r.width / 2, y: r.y + r.height / 2, label };
                    }
                }
            }
            return null;
        }""")
        if not header_btn:
            return False
        await page.mouse.click(header_btn["x"], header_btn["y"])
        await page.wait_for_timeout(2000)

        target_name = (peer_nickname or "").strip()
        if not target_name and not peer_uid:
            return bool(await self._find_dm_composer_box(page))

        # 尝试在已展开的会话列表中直接匹配昵称
        clicked = await page.evaluate("""(target) => {
            if (!target) return false;
            const nodes = Array.from(document.querySelectorAll('div, span, p, li'));
            let best = null;
            for (const el of nodes) {
                const t = (el.innerText || '').trim();
                if (!t || t.length > 80) continue;
                if (t === target || t.startsWith(target)) {
                    const r = el.getBoundingClientRect();
                    if (r.width > 20 && r.height > 12 && r.top > 60 && r.left > 400) {
                        best = { x: r.x + r.width / 2, y: r.y + r.height / 2 };
                        break;
                    }
                }
            }
            if (!best) return false;
            return best;
        }""", target_name)
        if isinstance(clicked, dict) and "x" in clicked:
            await page.mouse.click(clicked["x"], clicked["y"])
            for _ in range(8):
                await page.wait_for_timeout(450)
                if await self._find_dm_composer_box(page):
                    return True
        return False

    async def _type_and_submit_dm(self, page, text: str) -> bool:
        box = await self._find_dm_composer_box(page)
        if not box:
            return False
        await page.mouse.click(box["x"], box["y"])
        await page.wait_for_timeout(150)
        # 清空可能残留的草稿
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Backspace")
        await page.wait_for_timeout(80)
        await page.keyboard.insert_text(text)
        await page.wait_for_timeout(200)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(600)

        # 若页面是按钮提交形态（Enter 仅换行未发出），再点一次可见的「发送」按钮
        send_btn = await page.evaluate("""() => {
            const nodes = Array.from(document.querySelectorAll('button, [role="button"], span, div'));
            for (const el of nodes) {
                const t = (el.innerText || '').trim();
                if (t !== '发送') continue;
                const r = el.getBoundingClientRect();
                if (r.width >= 24 && r.width <= 120 && r.height >= 18 && r.height <= 48 && r.top > 120) {
                    return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
                }
            }
            return null;
        }""")
        if send_btn:
            # 只有输入框里仍有待发正文时才点击发送按钮，避免重复发两条
            still_has_text = await page.evaluate("""(expected) => {
                const els = Array.from(document.querySelectorAll('[contenteditable="true"], textarea'));
                for (const el of els) {
                    const v = (el.value !== undefined ? el.value : el.innerText || '').trim();
                    if (v && expected && v.includes(expected.slice(0, Math.min(8, expected.length)))) {
                        return true;
                    }
                }
                return false;
            }""", text.strip())
            if still_has_text:
                await page.mouse.click(send_btn["x"], send_btn["y"])
        return True

    async def _read_douyin_toast(self, page) -> str:
        try:
            txt = await page.evaluate("""() => {
                const sels = [
                    '[class*="toast"]',
                    '[class*="Toast"]',
                    '[role="alert"]',
                    '.semi-toast-content-text'
                ];
                for (const s of sels) {
                    const els = Array.from(document.querySelectorAll(s));
                    for (const el of els) {
                        const r = el.getBoundingClientRect();
                        const t = (el.innerText || '').trim();
                        if (t && r.width > 20 && r.height > 10) return t.slice(0, 160);
                    }
                }
                return '';
            }""")
            return str(txt or "").strip()
        except Exception:
            return ""

    # ---------------------------------------------------------------- 评论发布
    async def publish_comment(
        self,
        *,
        account_id: str,
        cookies: Dict[str, str],
        aweme_id: str,
        text: str,
        reply_id: str = "0",
        reply_to_reply_id: str = "0",
        text_extra: Optional[List[Dict[str, Any]]] = None,
        proxy: Optional[str] = None,
        timeout: float = 35.0,
    ) -> Dict[str, Any]:
        """在真实打开的抖音视频页内发布评论/回复。

        - 一级评论（无 reply_id）优先走真实 DOM 评论框输入提交并捕获真实响应；
        - 楼中楼回复（含 reply_id / reply_to_reply_id）或 DOM 失败时，走页内同源
          ``XMLHttpRequest``，由页面真实的 ``window.bdms`` + ``window.securitySDK``
          自动签名并附带 ``bd-ticket-guard-*`` / ``x-secsdk-csrf-token``。
        """
        slot = self._get_slot(account_id)
        rid = str(reply_id or "").strip()
        rrid = str(reply_to_reply_id or "").strip()
        is_top_level = (not rid or rid == "0") and (not rrid or rrid == "0")

        async with slot.lock:
            page = await self._ensure_page(slot, cookies, proxy=proxy)
            slot.last_used = time.time()

            video_url = f"https://www.douyin.com/video/{aweme_id}"
            note_url = f"https://www.douyin.com/note/{aweme_id}"
            if not (page.url.startswith(video_url) or page.url.startswith(note_url)):
                await page.goto(video_url, wait_until="domcontentloaded", timeout=min(timeout * 1000, 30000))
                await self._wait_page_settled(page, timeout_s=8.0)

            await self._check_guard_and_login(page, account_id=account_id)

            # 等待 bdms 与 securitySDK 完成初始化（最多 6 秒）
            for _ in range(12):
                try:
                    sdk_ready = await self._eval_resilient(
                        page, "() => Boolean(window.bdms && window.securitySDK)"
                    )
                    if sdk_ready:
                        break
                except Exception:
                    pass
                await page.wait_for_timeout(500)

            # 路径 A：一级评论优先走官方 DOM 评论输入框
            if is_top_level:
                dom_res = await self._try_publish_comment_dom(page, text)
                if dom_res is not None:
                    slot.last_used = time.time()
                    await self._sync_cookies_back(slot, account_id)
                    return dom_res

            # 路径 B：页内同源 XMLHttpRequest（页面 bdms + securitySDK 自动 hook 签名）
            xhr_res = await self._publish_comment_in_page_xhr(
                page,
                aweme_id=aweme_id,
                text=text,
                reply_id=rid,
                reply_to_reply_id=rrid,
                text_extra=text_extra or [],
                account_id=account_id,
            )
            slot.last_used = time.time()
            await self._sync_cookies_back(slot, account_id)
            return xhr_res

    async def _try_publish_comment_dom(self, page, text: str) -> Optional[Dict[str, Any]]:
        captured: List[Dict[str, Any]] = []
        done = asyncio.Event()

        async def _on_resp(resp):
            try:
                if "/aweme/v1/web/comment/publish" in (resp.url or "") and resp.request.method.upper() == "POST":
                    body_txt = await resp.text()
                    captured.append({"status": resp.status, "text": body_txt})
                    done.set()
            except Exception:
                pass

        page.on("response", _on_resp)
        try:
            box = await self._eval_resilient(page, """() => {
                const selectors = [
                    '[data-e2e="comment-input"] [contenteditable="true"]',
                    '[class*="comment-input"] [contenteditable="true"]',
                    '.public-DraftEditor-content[contenteditable="true"]',
                    '.DraftEditor-root [contenteditable="true"]',
                    '[class*="comment"] [contenteditable="true"]',
                    '[class*="Comment"] [contenteditable="true"]'
                ];
                for (const sel of selectors) {
                    for (const el of document.querySelectorAll(sel)) {
                        const r0 = el.getBoundingClientRect();
                        if (r0.width >= 60 && r0.height >= 16) {
                            el.scrollIntoView({ block: 'center', inline: 'nearest' });
                            const r = el.getBoundingClientRect();
                            if (r.top >= 40 && r.bottom <= window.innerHeight + 10) {
                                return { x: r.x + Math.min(r.width / 2, 60), y: r.y + r.height / 2 };
                            }
                        }
                    }
                }
                return null;
            }""")
            if not box:
                return None

            await page.mouse.click(box["x"], box["y"])
            await page.wait_for_timeout(250)
            await page.keyboard.insert_text(text)
            await page.wait_for_timeout(250)
            await page.keyboard.press("Enter")

            try:
                await asyncio.wait_for(done.wait(), timeout=3.5)
            except asyncio.TimeoutError:
                # 兼容图文 /note/ 或新版评论框需要显式点击发布图标按钮的场景
                try:
                    clicked_btn = await self._eval_resilient(page, """() => {
                        const sels = [
                            '[data-e2e="comment-post"]',
                            '[class*="comment-input"] [class*="submit"]',
                            '[class*="comment-input"] button',
                            '[class*="commentInput"] button'
                        ];
                        for (const s of sels) {
                            const el = document.querySelector(s);
                            if (el) {
                                const r = el.getBoundingClientRect();
                                if (r.width >= 16 && r.height >= 16) {
                                    el.click();
                                    return true;
                                }
                            }
                        }
                        return false;
                    }""")
                    if clicked_btn:
                        await asyncio.wait_for(done.wait(), timeout=5.0)
                    else:
                        await asyncio.wait_for(done.wait(), timeout=3.5)
                except asyncio.TimeoutError:
                    return None

            hit = captured[-1]
            try:
                j = json.loads(hit.get("text") or "{}")
            except Exception:
                j = {"status_code": -1, "status_msg": "non-json", "_http_status": hit.get("status"), "raw": (hit.get("text") or "")[:300]}
            c = (j or {}).get("comment") or {}
            return {
                "ok": (j or {}).get("status_code") == 0 and bool(c.get("cid")),
                "status_code": (j or {}).get("status_code"),
                "status_msg": (j or {}).get("status_msg"),
                "cid": c.get("cid"),
                "comment": c,
                "signed": True,
                "transport": "browser_dom",
                "raw": None if (j or {}).get("status_code") == 0 else j,
            }
        finally:
            try:
                page.remove_listener("response", _on_resp)
            except Exception:
                pass

    async def _publish_comment_in_page_xhr(
        self,
        page,
        *,
        aweme_id: str,
        text: str,
        reply_id: str = "",
        reply_to_reply_id: str = "",
        text_extra: Optional[List[Dict[str, Any]]] = None,
        account_id: str = "",
    ) -> Dict[str, Any]:
        body: Dict[str, str] = {
            "aweme_id": str(aweme_id),
            "text": str(text or ""),
            "text_extra": json.dumps(text_extra or [], ensure_ascii=False),
            "comment_send_celltime": "0",
            "comment_video_celltime": "0",
        }
        if reply_id and reply_id != "0":
            body["reply_id"] = reply_id
        if reply_to_reply_id and reply_to_reply_id != "0":
            body["reply_to_reply_id"] = reply_to_reply_id
        body_str = urllib.parse.urlencode(body, safe="|")

        query_params = {
            "app_name": "aweme",
            "enter_from": "video_detail",
            "previous_page": "video_detail",
            "device_platform": "webapp",
            "aid": "6383",
            "channel": "channel_pc_web",
            "pc_client_type": "1",
            "version_code": "170400",
            "version_name": "17.4.0",
            "cookie_enabled": "true",
            "platform": "PC",
            "downlink": "10",
        }
        rel_url = "/aweme/v1/web/comment/publish?" + urllib.parse.urlencode(query_params)

        res = await page.evaluate("""([url, bodyStr]) => new Promise((resolve) => {
            try {
                const xhr = new XMLHttpRequest();
                xhr.open('POST', url, true);
                xhr.withCredentials = true;
                xhr.setRequestHeader('Content-Type', 'application/x-www-form-urlencoded; charset=UTF-8');
                xhr.setRequestHeader('Accept', 'application/json, text/plain, */*');
                xhr.timeout = 20000;
                xhr.onload = () => {
                    resolve({ status: xhr.status, text: (xhr.responseText || '').slice(0, 12000) });
                };
                xhr.onerror = () => resolve({ status: -1, text: 'xhr_network_error' });
                xhr.ontimeout = () => resolve({ status: -1, text: 'xhr_timeout' });
                xhr.send(bodyStr);
            } catch (e) {
                resolve({ status: -1, text: String(e) });
            }
        })""", [rel_url, body_str])

        http_status = int((res or {}).get("status") or -1)
        raw_text = str((res or {}).get("text") or "")
        try:
            j = json.loads(raw_text) if raw_text else {}
        except Exception:
            j = {
                "status_code": -1,
                "status_msg": "non-json",
                "_http_status": http_status,
                "raw": raw_text[:400],
            }
        if not isinstance(j, dict):
            j = {"status_code": -1, "status_msg": "non-json", "_http_status": http_status, "raw": raw_text[:400]}
        j.setdefault("_http_status", http_status)
        c = j.get("comment") or {}
        sc = j.get("status_code")
        status_msg = j.get("status_msg") or (f"HTTP {http_status}" if sc is None else None)
        if sc == 8 or "未登录" in str(status_msg or ""):
            status_msg = "当前抖音账号登录态已失效（用户未登录），请前往「个人中心 → 托管抖音号」重新扫码或导入 Cookie 后重试"
            if account_id:
                _sg.mark_session_invalid(account_id, status_msg, code="session_expired")
        elif http_status == 403 and sc == -1:
            status_msg = "抖音网页端评论接口返回 HTTP 403 风控拦截（请确认账号在抖音网页端可正常评论，或重新扫码登录）"
        return {
            "ok": sc == 0 and bool(c.get("cid")),
            "status_code": sc,
            "status_msg": status_msg,
            "cid": c.get("cid"),
            "comment": c,
            "signed": True,
            "transport": "browser_xhr",
            "raw": None if sc == 0 else j,
        }


_MANAGER: Optional[DouyinBrowserManager] = None


def get_manager() -> DouyinBrowserManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = DouyinBrowserManager()
    return _MANAGER


async def send_dm_via_browser(**kwargs) -> Dict[str, Any]:
    return await get_manager().send_dm(**kwargs)


async def publish_comment_via_browser(**kwargs) -> Dict[str, Any]:
    return await get_manager().publish_comment(**kwargs)
