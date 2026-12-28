# -*- coding: utf-8 -*-
"""小红书多租户协议服务层（Playwright ``mnsv2`` 签名环境 + 协议扫码登录 + 协议化发布）。

核心工程不变量（源自独立小红书协议工作台并升级为多租户隔离）
------------------------------------------------------------
1. **Body 单一序列化入口**：严格使用 ``xhs_sign.prepare()`` 产出的 ``body_str`` 原样发送，
   下游绝不二次 ``json.dumps``（防止 ``x5`` 错配触发 406）。
2. **GET Query 参与签名**：``sign_path = path + query``。
3. **无头导航摘除 ``web_session``（``_park_web_session``）**：每次 ``goto`` / ``reload`` 前
   摘下 ``web_session``，并在 ``finally`` 且释放 ``_nav_lock`` 之前还原，避免触发无头风控作废登录态。
4. **导航与签名互斥（``_lock -> _nav_lock``）**：``_nav_lock`` 仅包裹单行 ``mnsv2`` evaluate，
   绝不包裹兜底 ``ensure_ready()`` 或 ``context.cookies()``，避免 ``asyncio.Lock`` 自死锁。
5. **多租户严格隔离**：由 ``XHSProtocolManager`` 按 ``(owner_id, session_key)`` 维护独立会话池
   （带 LRU 淘汰与空闲回收），绝不在不同租户或不同账号间共享 Cookie、浏览器上下文或登录暂存凭据；
   登录成功后直接落库到对应租户加密的 ``AccountStore``（``platform="xiaohongshu"``）。
"""
from __future__ import annotations

import asyncio
import base64
import glob
import json
import logging
import os
import re
import secrets
import struct
import time
import urllib.parse
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .. import netguard
from .. import publish_handoff
from . import xhs_sign

logger = logging.getLogger("console.platforms.xhs_protocol")

PUBLISH_EVIDENCE_ROOT = Path(__file__).resolve().parents[2] / "data" / "publish_evidence"
_XHS_BJ_TZ = timezone(timedelta(hours=8))
_XHS_TOPIC_SUGGEST_SELECTORS = (
    ".mention-suggest-item",
    ".topic-item",
    ".ql-mention-list-item",
    '[class*="topic"] [class*="item"]',
    '[class*="mention"] [class*="item"]',
    'div[role="option"]',
)


def _xhs_safe_path_token(raw: str, default: str = "default") -> str:
    tok = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(raw or "").strip()).strip("._-")
    return tok[:64] if tok else default


async def _xhs_accept_dialog_safe(dialog: Any) -> None:
    try:
        await dialog.accept()
    except Exception:
        pass


def _xhs_attach_dialog_guard(page: Any) -> None:
    def _on_dialog(dialog: Any) -> None:
        try:
            asyncio.create_task(_xhs_accept_dialog_safe(dialog))
        except Exception:
            pass

    try:
        page.on("dialog", _on_dialog)
    except Exception:
        pass


async def _xhs_capture_publish_evidence(
    page: Any,
    owner_id: str = "default",
    account_id: str = "",
    stage: str = "pre_publish",
) -> str:
    """点击发布前或命中风控停步时截屏留证（失败容错不阻断发布）。"""
    if page is None or not hasattr(page, "screenshot"):
        return ""
    try:
        safe_owner = _xhs_safe_path_token(owner_id, "default")
        safe_acct = _xhs_safe_path_token(account_id, "acct")
        safe_stage = _xhs_safe_path_token(stage, "pre_publish")
        out_dir = PUBLISH_EVIDENCE_ROOT / safe_owner
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(_XHS_BJ_TZ).strftime("%Y%m%d_%H%M%S")
        out_path = out_dir / f"xhs_{safe_acct}_{safe_stage}_{ts}_{secrets.token_hex(4)}.png"
        await page.screenshot(path=str(out_path))
        return str(out_path)
    except Exception:
        return ""


def _iter_ms_playwright_candidates() -> List[str]:
    """扫描本机 ms-playwright 目录中已安装的 chromium_headless_shell-* / chromium-* 二进制（按版本新到旧）。"""
    roots: List[str] = []
    env_browsers = (os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if env_browsers and env_browsers != "0":
        roots.append(env_browsers)
    local_app_data = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
    for cand in (
        os.path.join(local_app_data, "ms-playwright"),
        os.path.expanduser("~/.cache/ms-playwright"),
        os.path.expanduser("~/Library/Caches/ms-playwright"),
    ):
        if cand not in roots:
            roots.append(cand)

    patterns = (
        ("chromium_headless_shell-*", "*", "chrome-headless-shell.exe"),
        ("chromium_headless_shell-*", "*", "headless_shell.exe"),
        ("chromium_headless_shell-*", "*", "chrome-headless-shell"),
        ("chromium_headless_shell-*", "*", "headless_shell"),
        ("chromium-*", "*", "chrome.exe"),
        ("chromium-*", "*", "chrome"),
    )
    found: List[str] = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        for parts in patterns:
            found.extend(glob.glob(os.path.join(root, *parts)))

    def _sort_key(path: str) -> Tuple[int, str]:
        m = re.search(r"chromium(?:_headless_shell)?-(\d+)", path)
        return (int(m.group(1)) if m else -1, path)

    return sorted(found, key=_sort_key, reverse=True)


def _find_chromium_fallbacks() -> List[str]:
    """收集备用 Chrome/Edge 与已安装的 ms-playwright Chromium 可执行文件路径。"""
    candidates: List[str] = []
    seen: set[str] = set()

    def _add(p: str) -> None:
        norm = str(p or "").strip()
        if not norm:
            return
        key = os.path.normcase(os.path.normpath(norm))
        if key in seen:
            return
        if os.path.isfile(norm):
            seen.add(key)
            candidates.append(norm)

    try:
        from ..douyin_browser_channel import _find_browser_executable  # noqa: PLC0415

        _add(_find_browser_executable())
    except Exception:
        pass

    try:
        from ..live_browser import _playwright_chrome_hints  # noqa: PLC0415

        for p in _playwright_chrome_hints():
            _add(p)
    except Exception:
        pass

    for p in _iter_ms_playwright_candidates():
        _add(p)

    return candidates


async def _launch_chromium(pw: Any, launch_kw: Dict[str, Any]) -> Any:
    """启动 Chromium：优先使用 Playwright 默认二进制，仅在可执行文件缺失时回退本机浏览器或其他修订版。"""
    try:
        return await pw.chromium.launch(**launch_kw)
    except Exception as orig_exc:
        msg = str(orig_exc).lower()
        if not any(
            tok in msg
            for tok in ("executable doesn't exist", "executable does not exist", "not found")
        ):
            raise
        last_exc: Exception = orig_exc
        for exe_path in _find_chromium_fallbacks():
            try:
                logger.warning(
                    "[xhs_protocol] Playwright 默认 Chromium 缺失，尝试回退可执行文件: %s",
                    exe_path,
                )
                return await pw.chromium.launch(**{**launch_kw, "executable_path": exe_path})
            except Exception as fb_exc:
                last_exc = fb_exc
                logger.warning(
                    "[xhs_protocol] 回退 Chromium 启动失败 (%s): %s",
                    exe_path,
                    fb_exc,
                )
        raise last_exc


async def _xhs_fill_body_and_topics(
    page: Any,
    body_loc: Any,
    body: str,
    tags: List[str],
) -> Dict[str, Any]:
    """小红书正文填入 + 真实键盘键入 #话题 + 下拉候选/回车 + DOM [data-mention] 回读核验。"""
    clean_body = (body or "").strip()
    clean_tags = [re.sub(r"[\s#]+", "", str(t)).strip() for t in (tags or []) if str(t).strip()][:10]
    warnings: List[str] = []

    await body_loc.click()
    if clean_body:
        await body_loc.fill(clean_body)

    keyboard = getattr(page, "keyboard", None)
    fallback_tags: List[str] = []
    for idx, tag in enumerate(clean_tags):
        sep = "\n" if (idx == 0 and clean_body) else (" " if idx > 0 else "")
        if sep and keyboard is not None:
            try:
                if sep == "\n" and hasattr(keyboard, "press"):
                    await keyboard.press("Enter")
                elif hasattr(keyboard, "type"):
                    await keyboard.type(sep, delay=20)
            except Exception:
                pass
        token = f"#{tag}"
        typed = False
        for method in ("type", "insert_text"):
            if keyboard is not None and hasattr(keyboard, method):
                try:
                    fn = getattr(keyboard, method)
                    await (fn(token, delay=40) if method == "type" else fn(token))
                    typed = True
                    break
                except Exception:
                    continue
        if not typed and hasattr(body_loc, "type"):
            try:
                await body_loc.type(token)
                typed = True
            except Exception:
                typed = False
        if not typed:
            fallback_tags.append(tag)
            continue
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(350)
        picked = False
        for sel in _XHS_TOPIC_SUGGEST_SELECTORS:
            try:
                cand = page.locator(sel).first
                if await cand.is_visible(timeout=500):
                    await cand.click()
                    picked = True
                    break
            except Exception:
                continue
        if not picked and keyboard is not None and hasattr(keyboard, "press"):
            try:
                await keyboard.press("Enter")
                await keyboard.press("Space")
            except Exception:
                pass

    fallback_used = False
    if fallback_tags:
        tag_str = " ".join(f"#{t}" for t in clean_tags)
        combined = f"{clean_body}\n{tag_str}".strip() if clean_body else tag_str
        try:
            await body_loc.fill(combined)
            fallback_used = True
        except Exception:
            pass

    recognized = 0
    verified_topics: List[str] = []
    if clean_tags:
        for sel in ("[data-mention]", "a.tag", "[data-topic]"):
            try:
                mloc = body_loc.locator(sel) if hasattr(body_loc, "locator") else page.locator(sel)
                cnt = int(await mloc.count())
                if cnt > 0:
                    recognized = cnt
                    if hasattr(mloc, "all_inner_texts"):
                        raw_txts = await mloc.all_inner_texts()
                        verified_topics = [re.sub(r"[\s#]+", "", str(t)).strip() for t in (raw_txts or []) if str(t).strip()]
                    break
            except Exception:
                continue
        if recognized > 0 and not verified_topics:
            verified_topics = clean_tags[:recognized]
        if recognized < len(clean_tags):
            warnings.append(
                f"小红书话题识别不完整：预期 {len(clean_tags)} 个话题，页面仅识别 {recognized} 个 [data-mention] 节点"
            )

    return {
        "expected_topics": len(clean_tags),
        "recognized_topics": recognized,
        "verified_topics": verified_topics,
        "verified_topics_count": recognized,
        "fallback_used": fallback_used,
        "warnings": warnings,
    }

XHS_HOME = "https://www.xiaohongshu.com/"
API_BASE = "https://edith.xiaohongshu.com"
XS_COMMON_TTL = 600.0
XS_COMMON_RETRY = 60.0

_SIGN_ENGINE_PATH = Path(__file__).resolve().parent / "xhs_sign_engine.js"
_SIGN_ENGINE_JS_CACHE: Optional[str] = None

# COS / ROS 对象存储上传域名白名单后缀（防 SSRF）
_ALLOWED_UPLOAD_SUFFIXES = (
    "xiaohongshu.com",
    "xhscdn.com",
    "myqcloud.com",
    "aliyuncs.com",
    "qcloud.com",
    "volces.com",
)


def dig_login_info(status_resp: Any) -> Dict[str, Any]:
    """从 ``qrcode/status`` 响应里提取 ``data.login_info``（真正的登录凭据）。"""
    if not isinstance(status_resp, dict):
        return {}
    d = status_resp.get("data")
    if not isinstance(d, dict):
        return {}
    li = d.get("login_info")
    return li if isinstance(li, dict) else {}


def detect_image_mime_and_ext(data: bytes) -> Tuple[str, str]:
    """从图片魔数推断 ``(mime, ext)``。"""
    head = data[:12]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if head.startswith(b"\xff\xd8"):
        return "image/jpeg", ".jpg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", ".gif"
    return "image/png", ".png"


def read_image_size(data: bytes) -> Tuple[int, int]:
    """纯 Python 读取 PNG / JPEG / GIF / WebP 图片尺寸（不依赖 Pillow）。"""
    if not data or len(data) < 16:
        return 1080, 1440

    # PNG: signature (8) + IHDR len (4) + 'IHDR' (4) + width (4) + height (4)
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24 and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        if w > 0 and h > 0:
            return int(w), int(h)

    # GIF: 'GIF87a' / 'GIF89a' + width (2 LE) + height (2 LE)
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        w, h = struct.unpack("<HH", data[6:10])
        if w > 0 and h > 0:
            return int(w), int(h)

    # WebP: RIFF .... WEBP + (VP8  / VP8L / VP8X)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        chunk = data[12:16]
        if chunk == b"VP8X" and len(data) >= 30:
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            if w > 0 and h > 0:
                return w, h
        elif chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
            w, h = struct.unpack("<HH", data[26:30])
            w &= 0x3FFF
            h &= 0x3FFF
            if w > 0 and h > 0:
                return int(w), int(h)
        elif chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
            bits = struct.unpack("<I", data[21:25])[0]
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            if w > 0 and h > 0:
                return int(w), int(h)

    # JPEG: walk markers until SOF0..SOF3 / SOF5..SOF7 / SOF9..SOF11 / SOF13..SOF15
    if data[:2] == b"\xff\xd8":
        i = 2
        n = len(data)
        sof_markers = {
            0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
        }
        while i + 4 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", data[i : i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in sof_markers and seg_len >= 7:
                h, w = struct.unpack(">HH", data[i + 3 : i + 7])
                if w > 0 and h > 0:
                    return int(w), int(h)
                break
            i += seg_len

    # 可选 Pillow 兜底
    try:
        import io
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(data)) as img:
            return int(img.size[0]), int(img.size[1])
    except Exception:
        return 1080, 1440


def assert_safe_upload_host(addr: str) -> str:
    """校验小红书返回的对象存储上传主机，阻断 SSRF / 内网地址。"""
    raw = (addr or "").strip()
    if not raw or "/" in raw or "\\" in raw or "@" in raw or "?" in raw or "#" in raw:
        raise ValueError(f"非法上传域名: {raw!r}")
    # 兼容 host:port 形态，仅允许标准 443 端口或不带端口
    host = raw
    if ":" in raw:
        host, port = raw.rsplit(":", 1)
        if port != "443":
            raise ValueError(f"拒绝非 443 上传端口: {raw!r}")
    host_l = host.lower().rstrip(".")
    if not host_l:
        raise ValueError("上传域名为空")
    lit = netguard.literal_ip_ok(host_l)
    if lit is not None:
        raise ValueError(f"拒绝直接向 IP 上传: {host_l}")
    if not any(host_l == s or host_l.endswith("." + s) for s in _ALLOWED_UPLOAD_SUFFIXES):
        raise ValueError(f"上传域名不在白名单内: {host_l}")
    ok, why = netguard.resolved_ips_ok(host_l)
    if not ok:
        raise ValueError(f"上传域名解析到非法地址 ({host_l}): {why}")
    return raw


def _load_sign_engine_js_sync() -> str:
    """惰性加载本地 ``xhs_sign_engine.js``（仅在页面未注册 ``window.mnsv2`` 时兜底）。"""
    global _SIGN_ENGINE_JS_CACHE
    if _SIGN_ENGINE_JS_CACHE is None:
        try:
            _SIGN_ENGINE_JS_CACHE = (
                _SIGN_ENGINE_PATH.read_text(encoding="utf-8")
                if _SIGN_ENGINE_PATH.is_file()
                else ""
            )
        except Exception:
            _SIGN_ENGINE_JS_CACHE = ""
    return _SIGN_ENGINE_JS_CACHE


async def _load_sign_engine_js() -> Optional[str]:
    js = await asyncio.to_thread(_load_sign_engine_js_sync)
    return js or None


class XHSProtocolSession:
    """单租户 / 单账号隔离的小红书协议会话（Playwright ``mnsv2`` 签名 + HTTP 调用）。"""

    NOT_LOGGED_IN_CODES = (-101, -100)
    UNAUTHORIZED_HTTP = (401, 403)

    PERMIT_PATH = "/api/media/v1/upload/creator/permit"
    PERMIT_QUERY = (
        "?biz_name=spectrum&scene=image&file_count=1"
        "&subsystem=web_resource&version=1&source=web"
    )

    NOTE_PATH = "/web_api/sns/v2/note"
    TOPIC_PATH = "/web_api/sns/v1/search/topic"
    NOTE_DETAIL_PATH = "/web_api/sns/capa/postgw/note/detail"
    NOTE_BIND_PATH = "/web_api/sns/capa/postgw/note/business_bind"

    VISIBILITY: Dict[str, int] = {
        "公开可见": 0,
        "仅自己可见": 1,
        "仅互关好友可见": 4,
    }

    SCHEDULE_MIN_AHEAD = 3600
    SCHEDULE_MAX_AHEAD = 14 * 86400
    BEIJING = timezone(timedelta(hours=8))
    _SCHED_RE = re.compile(
        r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})"
        r"(?::(\d{2}))?\s*(Z|[+-]\d{2}:?\d{2})?$"
    )

    def __init__(
        self,
        *,
        owner_id: str,
        session_key: str,
        initial_cookies: Optional[Dict[str, str]] = None,
        proxy_url: Optional[str] = None,
    ) -> None:
        self.owner_id = owner_id
        self.session_key = session_key
        self.proxy_url = (proxy_url or "").strip() or None
        self._seed_cookies: Dict[str, str] = dict(initial_cookies or {})
        self._cookie_fingerprint: str = self._calc_cookie_fp(self._seed_cookies)
        self.last_used: float = time.time()

        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._ready: bool = False
        self._lock = asyncio.Lock()
        self._nav_lock = asyncio.Lock()

        self._cookie: str = ""
        self._xs_common: str = ""
        self._xs_common_at: float = 0.0
        self._xs_common_retry_at: float = 0.0
        self._xs_common_check: Dict[str, Any] = {}
        self._xs_common_warn_reason: Optional[str] = None
        self._sign_params: Dict[str, str] = xhs_sign.live_sign_params("")

        self._priv: Any = None
        self._pub_b64: str = ""
        self._login_info: Dict[str, Any] = {}
        self._qr_id: str = ""
        self._code: str = ""
        self._http: Optional[httpx.AsyncClient] = None
        self._req_hooked: bool = False

    @staticmethod
    def _calc_cookie_fp(cookies: Dict[str, str]) -> str:
        if not cookies:
            return ""
        items = sorted((str(k), str(v)) for k, v in cookies.items() if k)
        raw = json.dumps(items, separators=(",", ":"), ensure_ascii=False)
        return xhs_sign.md5_hex(raw)

    def touch(self) -> None:
        self.last_used = time.time()

    async def sync_account_cookies(
        self,
        cookies: Optional[Dict[str, str]],
        *,
        proxy_url: Optional[str] = None,
    ) -> None:
        """账号 Cookie 或代理变更时安全刷新会话种子（绝不串号）。"""
        new_ck = dict(cookies or {})
        new_fp = self._calc_cookie_fp(new_ck)
        new_proxy = (proxy_url or "").strip() or None
        if new_fp == self._cookie_fingerprint and new_proxy == self.proxy_url:
            return
        async with self._lock:
            self._seed_cookies = new_ck
            self._cookie_fingerprint = new_fp
            if new_proxy != self.proxy_url:
                self.proxy_url = new_proxy
                await self._teardown()
                return
            if self._page is not None and await self._alive():
                try:
                    await self._page.context.clear_cookies()
                except Exception:
                    pass
            self._xs_common = ""
            self._xs_common_at = 0.0
            self._xs_common_retry_at = 0.0
            self._xs_common_check = {}
            self._xs_common_warn_reason = None
            self._sign_params = xhs_sign.live_sign_params("")
            self._ready = False

    async def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            kw: Dict[str, Any] = {"timeout": 60.0, "follow_redirects": False}
            if self.proxy_url:
                kw["proxy"] = self.proxy_url
            self._http = httpx.AsyncClient(**kw)
        return self._http

    async def _alive(self) -> bool:
        try:
            if self._browser is None or not self._browser.is_connected():
                return False
            if self._page is None or self._page.is_closed():
                return False
            await self._page.evaluate("1")
            return True
        except Exception:
            return False

    async def _teardown(self) -> None:
        for closer in (
            lambda: self._http.aclose() if self._http else None,
            lambda: self._page.close() if self._page else None,
            lambda: self._context.close() if self._context else None,
            lambda: self._browser.close() if self._browser else None,
            lambda: self._pw.stop() if self._pw else None,
        ):
            try:
                r = closer()
                if r is not None:
                    await r
            except Exception:
                pass
        self._http = None
        self._page = None
        self._context = None
        self._browser = None
        self._pw = None
        self._ready = False
        self._req_hooked = False
        self._xs_common = ""
        self._xs_common_at = 0.0
        self._xs_common_retry_at = 0.0

    async def close(self) -> None:
        async with self._lock:
            await self._teardown()

    async def _current_web_session(self) -> str:
        try:
            for c in await self._page.context.cookies():
                if c.get("name") == "web_session":
                    return str(c.get("value") or "")
        except Exception:
            pass
        return ""

    async def _park_web_session(self) -> Tuple[str, bool]:
        held = await self._current_web_session()
        if not held:
            return "", True
        try:
            await self._page.context.clear_cookies(name="web_session")
            return held, True
        except Exception:
            return held, False

    async def _restore_web_session(self, value: str) -> None:
        try:
            if value:
                await self._page.context.add_cookies(
                    [
                        {
                            "name": "web_session",
                            "value": value,
                            "domain": ".xiaohongshu.com",
                            "path": "/",
                        }
                    ]
                )
            else:
                await self._page.context.clear_cookies(name="web_session")
            await self._cookie_header()
        except Exception:
            pass

    async def _inject_seed_cookies(self, *, with_session: bool = False) -> str:
        held = ""
        if not self._seed_cookies or self._page is None:
            return held
        play_cks: List[Dict[str, Any]] = []
        for k, v in self._seed_cookies.items():
            name = str(k or "").strip()
            val = str(v or "")
            if not name:
                continue
            if not with_session and name == "web_session":
                held = val
                continue
            play_cks.append(
                {
                    "name": name,
                    "value": val,
                    "domain": ".xiaohongshu.com",
                    "path": "/",
                }
            )
        if play_cks:
            try:
                await self._page.context.add_cookies(play_cks)
            except Exception:
                pass
        return held

    def _xs_common_expired(self) -> bool:
        return (not self._xs_common) or (time.time() - self._xs_common_at > XS_COMMON_TTL)

    def _sync_sign_params(self, xs_common: str) -> None:
        if not xs_common:
            return
        try:
            lp = xhs_sign.live_sign_params(xs_common)
            if not isinstance(lp, dict) or not lp.get("sign_ver"):
                return
        except Exception:
            return
        cur = self._sign_params if isinstance(self._sign_params, dict) else {}
        if lp.get("sign_ver") != cur.get("sign_ver"):
            logger.info(
                "[xhs_sign] 线上签名版本变化: %s -> %s (source=%s)",
                cur.get("sign_ver"),
                lp.get("sign_ver"),
                lp.get("source"),
            )
        self._sign_params = lp

    async def ensure_ready(self) -> None:
        """初始化 Playwright 签名环境（幂等，自动从崩溃恢复）。"""
        self.touch()
        async with self._lock:
            if self._ready and await self._alive():
                return
            if self._ready:
                logger.warning("[xhs_protocol] 浏览器/driver 已失效，重建签名环境")
                await self._teardown()
            if self._pw is None:
                from playwright.async_api import async_playwright

                self._pw = await async_playwright().start()
                launch_kw: Dict[str, Any] = {"headless": True}
                if self.proxy_url:
                    launch_kw["proxy"] = {"server": self.proxy_url}
                self._browser = await _launch_chromium(self._pw, launch_kw)
                self._context = await self._browser.new_context()
                self._page = await self._context.new_page()

            async def on_request(req: Any) -> None:
                try:
                    if "edith.xiaohongshu.com" not in req.url:
                        return
                    v = req.headers.get("x-s-common", "")
                    if v and self._xs_common_expired():
                        self._xs_common = v
                        self._xs_common_at = time.time()
                        self._sync_sign_params(v)
                except Exception:
                    pass

            if not self._req_hooked:
                self._page.on("request", on_request)
                self._req_hooked = True

            live_session, parked = await self._park_web_session()
            if live_session and not parked:
                logger.warning("[xhs_protocol] web_session 摘除失败，本次导航可能影响登录态")
            saved_session = await self._inject_seed_cookies(with_session=False)

            async with self._nav_lock:
                try:
                    for _attempt in range(4):
                        try:
                            await self._page.goto(
                                XHS_HOME, timeout=30000, wait_until="domcontentloaded"
                            )
                        except Exception:
                            pass
                        for _ in range(6):
                            await self._page.wait_for_timeout(2500)
                            try:
                                if await self._page.evaluate(
                                    'typeof window.mnsv2 === "function"'
                                ):
                                    self._ready = True
                                    break
                            except Exception:
                                pass
                        if self._ready:
                            break
                        try:
                            await self._page.reload(wait_until="domcontentloaded")
                        except Exception:
                            pass

                    if not self._ready:
                        try:
                            js = await _load_sign_engine_js()
                            if js:
                                await self._page.add_script_tag(content=js)
                                await self._page.wait_for_timeout(2500)
                                self._ready = bool(
                                    await self._page.evaluate(
                                        'typeof window.mnsv2 === "function"'
                                    )
                                )
                        except Exception:
                            self._ready = False
                finally:
                    sess = live_session or saved_session
                    if sess:
                        await self._restore_web_session(sess)

            await self._cookie_header()

    async def _refresh_xs_common(self) -> None:
        if not self._xs_common_expired():
            return
        if time.time() < self._xs_common_retry_at:
            return
        async with self._lock:
            if not self._xs_common_expired() or time.time() < self._xs_common_retry_at:
                return
            old, self._xs_common = self._xs_common, ""
            async with self._nav_lock:
                live_session, parked = await self._park_web_session()
                if live_session and not parked:
                    self._xs_common = old
                    self._xs_common_retry_at = time.time() + XS_COMMON_RETRY
                    logger.warning("[xhs_protocol] 摘除 web_session 失败，跳过 x-s-common 刷新")
                    return
                try:
                    await self._page.reload(timeout=30000, wait_until="domcontentloaded")
                    for _ in range(16):
                        await self._page.wait_for_timeout(500)
                        if not self._xs_common:
                            continue
                        try:
                            if await self._page.evaluate(
                                'typeof window.mnsv2 === "function"'
                            ):
                                break
                        except Exception:
                            pass
                except Exception:
                    pass
                finally:
                    if live_session:
                        await self._restore_web_session(live_session)
            if self._xs_common:
                self._xs_common_at = time.time()
                self._xs_common_retry_at = 0.0
                self._sync_sign_params(self._xs_common)
            else:
                self._xs_common = old
                self._xs_common_retry_at = time.time() + XS_COMMON_RETRY
                self._sync_sign_params(old)

    async def _cookie_header(self) -> str:
        try:
            cks = await self._page.context.cookies()
            self._cookie = "; ".join(f"{c['name']}={c['value']}" for c in cks)
        except Exception:
            pass
        return self._cookie

    async def _eval_mnsv2(self, c: str, u: str, p: str) -> str:
        async with self._nav_lock:
            return await self._page.evaluate(
                "([cc,uu,pp]) => window.mnsv2(cc,uu,pp)", [c, u, p]
            )

    async def sign(self, path: str, body: Any, query: str = "") -> Tuple[str, int, str]:
        """生成 ``XYS_`` 签名，返回 ``(xs, xt_ms, body_str)``。"""
        sign_path = path + query
        prep = xhs_sign.prepare(sign_path, body)
        c, u, p = prep["c"], prep["u"], prep["p"]
        try:
            v = await self._eval_mnsv2(c, u, p)
        except Exception:
            self._ready = False
            await self.ensure_ready()
            v = await self._eval_mnsv2(c, u, p)
        lp = self._sign_params if isinstance(self._sign_params, dict) else {}
        xs = xhs_sign.build_xys_from(
            prep,
            v,
            sign_ver=lp.get("sign_ver") or xhs_sign.SIGN_VER,
            platform=lp.get("platform") or xhs_sign.PLATFORM,
            app_id=lp.get("app_id") or xhs_sign.APP_ID,
        )
        return xs, int(time.time() * 1000), prep["body_str"]

    async def call(self, path: str, body: Any = None, query: str = "") -> Dict[str, Any]:
        """带签名调用 ``edith.xiaohongshu.com`` 接口，返回响应 dict。"""
        self.touch()
        await self.ensure_ready()
        await self._refresh_xs_common()
        xs, xt, body_str = await self.sign(path, body, query)
        cookie = await self._cookie_header()
        url = API_BASE + path + query
        headers: Dict[str, str] = {
            "Content-Type": "application/json;charset=UTF-8",
            "Origin": "https://www.xiaohongshu.com",
            "Referer": "https://www.xiaohongshu.com/",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/151.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "X-s": xs,
            "X-t": str(xt),
            "X-b3-Traceid": os.urandom(8).hex(),
            "Cookie": cookie,
        }
        if self._xs_common:
            try:
                chk = xhs_sign.check_xs_common(self._xs_common, cookie)
                if not isinstance(chk, dict):
                    chk = {"ok": False, "reason": "自检返回值异常"}
            except Exception as exc:
                chk = {"ok": False, "reason": f"自检异常: {type(exc).__name__}"}
            self._xs_common_check = chk
            if not chk.get("ok"):
                reason = chk.get("reason") or "未知原因"
                if reason != self._xs_common_warn_reason:
                    self._xs_common_warn_reason = reason
                    logger.warning(
                        "[xhs_protocol] x-s-common 自检未通过: %s | path=%s x5=%s a1=%s",
                        reason,
                        path,
                        chk.get("x5") or "-",
                        chk.get("a1") or "-",
                    )
            else:
                self._xs_common_warn_reason = None
            headers["X-s-common"] = self._xs_common

        data = body_str.encode("utf-8") if body is not None else None
        method = "POST" if body is not None else "GET"
        cli = await self._client()
        try:
            r = await cli.request(method, url, content=data, headers=headers)
        except Exception as exc:
            return {"code": -1, "error": f"{type(exc).__name__}: {exc}"[:200]}
        if r.status_code // 100 != 2:
            return {
                "code": -1,
                "http_status": r.status_code,
                "error": f"HTTP {r.status_code}",
                "body": r.text[:500],
            }
        try:
            parsed = json.loads(r.text)
            return parsed if isinstance(parsed, dict) else {"code": -1, "error": "响应非对象"}
        except Exception as exc:
            return {
                "code": -1,
                "error": f"响应非 JSON: {type(exc).__name__}",
                "body": r.text[:500],
            }

    # ---------------- 协议扫码登录状态机 ----------------

    async def create_qrcode(self) -> Dict[str, Any]:
        """生成 X25519 密钥对并申请小红书协议登录二维码。"""
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        self._priv = X25519PrivateKey.generate()
        self._pub_b64 = base64.b64encode(
            self._priv.public_key().public_bytes_raw()
        ).decode()
        self._login_info = {}
        resp = await self.call("/api/sns/web/v1/login/qrcode/create", {"qr_type": 1})
        if resp.get("code") != 0:
            return {"ok": False, "error": json.dumps(resp, ensure_ascii=False)[:300]}
        data = resp.get("data") or {}
        if not isinstance(data, dict) or not data.get("qr_id"):
            return {
                "ok": False,
                "error": "响应缺少 qr_id: " + json.dumps(resp, ensure_ascii=False)[:250],
            }
        self._qr_id = str(data.get("qr_id") or "")
        self._code = str(data.get("code") or "")
        return {
            "ok": True,
            "qr_id": self._qr_id,
            "code": self._code,
            "url": str(data.get("url") or ""),
            "pub_key": self._pub_b64,
        }

    async def poll_status(
        self, qr_id: str, code: str, pub_b64: str = ""
    ) -> Dict[str, Any]:
        """轮询扫码状态（仅认 ``codeStatus == 2`` 为已确认，真凭据留在服务端内存）。"""
        res: Dict[str, Any] = {
            "ok": False,
            "confirmed": False,
            "code_status": None,
            "user_id": "",
            "expired": False,
            "has_login_info": False,
            "detail": "",
            "error": "",
        }
        reg_note = ""

        def _ret(r: Dict[str, Any]) -> Dict[str, Any]:
            if reg_note:
                r["detail"] = (
                    (r["detail"] + " | " + reg_note) if r["detail"] else reg_note
                )[:300]
            return r

        if not qr_id or not code:
            res["error"] = "qr_id / code 为空，请先创建二维码"
            res["detail"] = "参数缺失"
            return _ret(res)

        use_pub = pub_b64 or self._pub_b64
        status_raw = None
        if use_pub:
            try:
                q = (
                    f"?qr_id={urllib.parse.quote(qr_id)}"
                    f"&code={urllib.parse.quote(code)}"
                    f"&client_public_key_base64={urllib.parse.quote(use_pub)}"
                )
                sr = await self.call("/api/sns/web/v1/login/qrcode/status", None, q)
                status_raw = sr
                if sr.get("code") != 0:
                    reg_note = "公钥注册异常: " + json.dumps(sr, ensure_ascii=False)[:120]
            except Exception as exc:
                reg_note = f"公钥注册失败: {type(exc).__name__}: {exc}"[:150]

        try:
            resp = await self.call(
                "/api/qrcode/userinfo", {"qrId": qr_id, "code": code}
            )
        except Exception as exc:
            res["error"] = f"{type(exc).__name__}: {exc}"[:200]
            res["detail"] = "轮询请求异常"
            return _ret(res)

        ds = resp.get("data") if isinstance(resp, dict) else None
        cs = ds.get("codeStatus") if isinstance(ds, dict) else None
        if cs is None:
            res["error"] = json.dumps(resp, ensure_ascii=False)[:250]
            res["detail"] = "轮询失败：响应里没有 codeStatus"
            return _ret(res)

        res["ok"] = True
        res["code_status"] = cs
        res["user_id"] = str(ds.get("userId") or ds.get("user_id") or "")

        li = dig_login_info(status_raw)
        if li.get("session"):
            self._login_info = dict(li)
            if li.get("user_id"):
                res["user_id"] = str(li["user_id"])
            res["has_login_info"] = True

        # 防竞态：若 step 1 查 qrcode/status 时用户尚未点确认、200ms 后 step 2 查 userinfo 恰好变为 cs==2，
        # 此时立刻补调一次 qrcode/status 抓取真凭据 login_info，避免 confirmed=True 但暂存为空。
        if cs == 2 and not self._login_info.get("session") and use_pub:
            try:
                q2 = (
                    f"?qr_id={urllib.parse.quote(qr_id)}"
                    f"&code={urllib.parse.quote(code)}"
                    f"&client_public_key_base64={urllib.parse.quote(use_pub)}"
                )
                sr2 = await self.call("/api/sns/web/v1/login/qrcode/status", None, q2)
                li2 = dig_login_info(sr2)
                if li2.get("session"):
                    self._login_info = dict(li2)
                    if li2.get("user_id"):
                        res["user_id"] = str(li2["user_id"])
                    res["has_login_info"] = True
            except Exception:
                pass

        if cs == 2:
            res["confirmed"] = True
            res["detail"] = (
                "扫码已确认 (codeStatus=2)，已捕获真登录凭据"
                if res["has_login_info"]
                else "扫码已确认 (codeStatus=2)，正在同步凭据"
            )
        elif cs == 3:
            res["expired"] = True
            res["detail"] = "二维码已过期或失效 (codeStatus=3)"
        elif cs == 1:
            res["detail"] = "已扫码，等待手机端确认 (codeStatus=1)"
        elif cs == 0:
            res["detail"] = "等待扫码 (codeStatus=0)"
        else:
            res["detail"] = f"未知状态 codeStatus={cs}"
        return _ret(res)

    @staticmethod
    def _parse_xhs_count(val: Any) -> Optional[int]:
        if val is None or val == "":
            return None
        if isinstance(val, (int, float)):
            return max(0, int(val))
        s = str(val).strip().lower().replace(",", "").replace("+", "")
        if not s:
            return None
        try:
            if s.endswith("万") or s.endswith("w"):
                return max(0, int(float(s[:-1]) * 10000))
            if s.endswith("千") or s.endswith("k"):
                return max(0, int(float(s[:-1]) * 1000))
            return max(0, int(float(s)))
        except (TypeError, ValueError):
            return None

    async def fetch_profile_detail(self, user_id: str, base_user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """合并 ``user/me`` 与 ``/api/sns/web/v1/user/otherinfo`` 提取小红书完整个人资料（含个人简介 desc / 粉丝 / 关注 / 获赞与收藏 / IP 属地）。"""
        data = dict(base_user or {})
        uid = str(user_id or data.get("user_id") or "").strip()
        prof: Dict[str, Any] = {
            "uid": uid,
            "nickname": str(data.get("nickname") or data.get("red_id") or "").strip(),
            "handle": str(data.get("red_id") or "").strip(),
            "red_id": str(data.get("red_id") or "").strip(),
            "avatar_url": str(data.get("imageb") or data.get("images") or data.get("avatar") or "").strip(),
            "desc": str(data.get("desc") or "").strip(),
            "signature": str(data.get("desc") or "").strip(),
            "ip_location": str(data.get("ip_location") or "").strip(),
        }
        if not uid:
            return prof
        try:
            q = f"?target_user_id={urllib.parse.quote(uid)}"
            other = await self.call("/api/sns/web/v1/user/otherinfo", None, q)
            if isinstance(other, dict) and other.get("code") in (0, None):
                od = other.get("data") if isinstance(other.get("data"), dict) else {}
                basic = od.get("basic_info") if isinstance(od.get("basic_info"), dict) else {}
                if basic:
                    if basic.get("nickname"):
                        prof["nickname"] = str(basic.get("nickname")).strip()
                    if basic.get("red_id"):
                        prof["handle"] = str(basic.get("red_id")).strip()
                        prof["red_id"] = prof["handle"]
                    if basic.get("imageb") or basic.get("images"):
                        prof["avatar_url"] = str(basic.get("imageb") or basic.get("images")).strip()
                    if basic.get("desc") is not None and str(basic.get("desc")).strip():
                        prof["desc"] = str(basic.get("desc")).strip()
                        prof["signature"] = prof["desc"]
                    if basic.get("ip_location"):
                        prof["ip_location"] = str(basic.get("ip_location")).strip()
                interactions = od.get("interactions") if isinstance(od.get("interactions"), list) else []
                for it in interactions:
                    if not isinstance(it, dict):
                        continue
                    itype = str(it.get("type") or "").strip().lower()
                    cnt = self._parse_xhs_count(it.get("count"))
                    if cnt is None:
                        continue
                    if itype == "fans":
                        prof["follower_count"] = cnt
                    elif itype == "follows":
                        prof["following_count"] = cnt
                    elif itype == "interaction":
                        prof["favorited_count"] = cnt
        except Exception:
            pass
        return prof

    async def get_status(self, *, include_profile: bool = True) -> Dict[str, Any]:
        """调 ``/api/sns/web/v2/user/me`` 确证登录态（必须 ``guest === false``），可选补全 ``user/otherinfo`` 个人简介与统计。"""
        await self.ensure_ready()
        me = await self.call("/api/sns/web/v2/user/me", None)
        code = me.get("code")
        raw = json.dumps(me, ensure_ascii=False)[:300]

        if code == 0:
            data = me.get("data") or {}
            if not isinstance(data, dict):
                return {
                    "ok": False,
                    "logged_in": False,
                    "guest": True,
                    "user_id": "",
                    "nickname": "",
                    "user": {},
                    "profile": {},
                    "raw": raw,
                    "error": "user/me 返回的 data 结构异常",
                }
            guest = bool(data.get("guest", True))
            logged_in = (not guest) and bool(data)
            uid = str(data.get("user_id") or "")
            prof: Dict[str, Any] = {}
            if logged_in and include_profile:
                prof = await self.fetch_profile_detail(uid, data)
            elif logged_in:
                prof = {
                    "uid": uid,
                    "nickname": str(data.get("nickname") or data.get("red_id") or ""),
                    "handle": str(data.get("red_id") or ""),
                    "avatar_url": str(data.get("imageb") or data.get("images") or ""),
                    "signature": str(data.get("desc") or ""),
                    "desc": str(data.get("desc") or ""),
                }
            return {
                "ok": True,
                "logged_in": logged_in,
                "guest": guest,
                "user_id": uid,
                "nickname": str(prof.get("nickname") or data.get("nickname") or data.get("red_id") or ""),
                "desc": str(prof.get("desc") or data.get("desc") or ""),
                "red_id": str(prof.get("red_id") or data.get("red_id") or ""),
                "avatar_url": str(prof.get("avatar_url") or data.get("imageb") or data.get("images") or ""),
                "user": data,
                "profile": prof,
                "raw": raw,
                "error": "",
            }

        if code in self.NOT_LOGGED_IN_CODES:
            return {
                "ok": True,
                "logged_in": False,
                "guest": True,
                "user_id": "",
                "nickname": "",
                "user": {},
                "raw": raw,
                "error": "",
                "reason": str(me.get("msg") or "")[:60],
            }

        err = me.get("error") or me.get("msg") or f"user/me 返回未知业务码 code={code}"
        return {
            "ok": False,
            "logged_in": False,
            "guest": True,
            "user_id": "",
            "nickname": "",
            "user": {},
            "raw": raw,
            "error": str(err)[:200],
        }

    async def finalize_login_cookies(self, session: str = "") -> Dict[str, Any]:
        """校验暂存 ``web_session`` 并提取完整 Cookie 字典供加密落库（绝不触发页面导航）。"""
        await self.ensure_ready()
        sess = (session or "").strip() or str((self._login_info or {}).get("session") or "")
        # 兜底：若轮询竞态导致 _login_info 尚未落入内存但 qr_id/code/pub_b64 仍在，补拉一次 qrcode/status
        if not sess and self._qr_id and self._code and self._pub_b64:
            try:
                q = (
                    f"?qr_id={urllib.parse.quote(self._qr_id)}"
                    f"&code={urllib.parse.quote(self._code)}"
                    f"&client_public_key_base64={urllib.parse.quote(self._pub_b64)}"
                )
                sr = await self.call("/api/sns/web/v1/login/qrcode/status", None, q)
                li = dig_login_info(sr)
                if li.get("session"):
                    self._login_info = dict(li)
                    sess = str(li["session"])
            except Exception:
                pass
        if not sess:
            return {
                "ok": False,
                "error": "没有可用的登录凭据（服务端暂存为空，请重新扫码登录）",
            }
        await self._page.context.add_cookies(
            [
                {
                    "name": "web_session",
                    "value": sess,
                    "domain": ".xiaohongshu.com",
                    "path": "/",
                }
            ]
        )
        await self._cookie_header()

        st = await self.get_status()
        if not st.get("ok"):
            return {
                "ok": False,
                "error": f"无法证实登录态，已拒绝入库：{st.get('error') or '检测失败'}",
            }
        if st.get("guest", True):
            return {
                "ok": False,
                "error": "当前是游客会话 (guest=true)，已拒绝写入账号库",
            }

        cookies_list = await self._page.context.cookies()
        cookies_dict: Dict[str, str] = {}
        for c in cookies_list:
            nm = str(c.get("name") or "").strip()
            if nm:
                cookies_dict[nm] = str(c.get("value") or "")
        if "web_session" not in cookies_dict:
            cookies_dict["web_session"] = sess

        self._seed_cookies = dict(cookies_dict)
        self._cookie_fingerprint = self._calc_cookie_fp(self._seed_cookies)
        self._login_info = {}
        return {
            "ok": True,
            "cookies": cookies_dict,
            "cookie_count": len(cookies_dict),
            "user_id": st.get("user_id") or "",
            "nickname": st.get("nickname") or "",
            "desc": st.get("desc") or "",
            "red_id": st.get("red_id") or "",
            "avatar_url": st.get("avatar_url") or "",
            "user": st.get("user") or {},
            "profile": st.get("profile") or {},
        }

    async def reset_session(self) -> Dict[str, Any]:
        """清空当前会话的浏览器 Cookie 与登录暂存状态。"""
        cleared: List[str] = []
        notes: List[str] = []
        try:
            if self._page is not None:
                await self._page.context.clear_cookies()
                cleared.append("browser")
            else:
                notes.append("浏览器尚未启动")
        except Exception as exc:
            notes.append(f"清浏览器 cookie 失败: {type(exc).__name__}")

        self._seed_cookies = {}
        self._cookie_fingerprint = ""
        self._cookie = ""
        self._xs_common = ""
        self._xs_common_at = 0.0
        self._xs_common_retry_at = 0.0
        self._xs_common_check = {}
        self._xs_common_warn_reason = None
        self._sign_params = xhs_sign.live_sign_params("")
        self._ready = False
        self._priv = None
        self._pub_b64 = ""
        self._login_info = {}
        self._qr_id = ""
        self._code = ""
        cleared.append("memory")
        msg = "已重置小红书协议登录会话" + (f"（{'；'.join(notes)}）" if notes else "")
        return {"ok": True, "msg": msg[:300], "cleared": cleared}

    # ---------------- 发布通道探测与协议化发布 ----------------

    @classmethod
    def _classify_permit(cls, r: Dict[str, Any]) -> Dict[str, Any]:
        """把 permit 响应分成三类（纯函数，可离线单测）。"""
        code = r.get("code")
        if code == 0:
            permits = (r.get("data") or {}).get("uploadTempPermits") or []
            got = bool(permits and permits[0].get("fileIds"))
            return {
                "ok": True,
                "can_publish": got,
                "detail": (
                    "已取得上传凭证，发布凭据链路正常"
                    if got
                    else "code=0 但未返回上传凭证，链路异常"
                ),
            }
        if r.get("http_status") in cls.UNAUTHORIZED_HTTP:
            return {
                "ok": True,
                "can_publish": False,
                "detail": (
                    f"未登录 / 凭据已失效（HTTP {r.get('http_status')}），"
                    "发布通道不可用 —— 请重新扫码登录或更新 Cookie"
                ),
            }
        if code in cls.NOT_LOGGED_IN_CODES:
            return {
                "ok": True,
                "can_publish": False,
                "detail": (
                    f"未登录（code={code}"
                    + (f"：{r.get('msg')}" if r.get("msg") else "")
                    + "），发布通道不可用 —— 请重新扫码登录或更新 Cookie"
                ),
            }
        err = r.get("error") or r.get("msg") or f"code={code}"
        return {"ok": False, "can_publish": False, "detail": f"探测失败：{err}"}

    async def check_publish_channel(self) -> Dict[str, Any]:
        """协议化发布通道探测：申请一次图片上传凭证（热态 ~0.1s）。"""
        await self.ensure_ready()
        r = await self.call(self.PERMIT_PATH, None, self.PERMIT_QUERY)
        out = self._classify_permit(r)
        out["raw"] = json.dumps(r, ensure_ascii=False)[:300]
        return out

    @classmethod
    def parse_schedule(cls, s: str) -> Tuple[int, str]:
        """定时字符串 -> ``(对齐整分钟的绝对毫秒时间戳, 错误说明)``（北京时间 UTC+8，区间 1h~14d）。"""
        raw = (s or "").strip()
        if not raw:
            return 0, ""
        m = cls._SCHED_RE.match(raw)
        if not m:
            return 0, f"定时时间无法识别：{raw!r}（示例：2026-12-10T10:30）"
        y, mo, d, h, mi, sec, off = m.groups()
        if off == "Z":
            tz = timezone.utc
        elif off:
            off_clean = off.replace(":", "")
            sign = 1 if off_clean[0] == "+" else -1
            tz = timezone(
                sign * timedelta(hours=int(off_clean[1:3]), minutes=int(off_clean[3:5]))
            )
        else:
            tz = cls.BEIJING
        try:
            dt = datetime(
                int(y), int(mo), int(d), int(h), int(mi), int(sec or 0), tzinfo=tz
            )
        except ValueError as exc:
            return 0, f"定时时间不是合法日期：{raw}（{exc}）"
        ms = int(round(dt.timestamp() * 1000 / 60000.0)) * 60000
        now_ms = int(time.time() * 1000)
        lo = now_ms + cls.SCHEDULE_MIN_AHEAD * 1000
        hi = now_ms + cls.SCHEDULE_MAX_AHEAD * 1000
        shown = datetime.fromtimestamp(ms / 1000, cls.BEIJING).strftime("%Y-%m-%d %H:%M")
        if ms < lo:
            return 0, f"定时时间必须在 1 小时之后（北京时间 {shown}）"
        if ms > hi:
            return 0, f"定时时间不能超过 14 天（北京时间 {shown}）"
        return ms, ""

    async def _upload_one_image(self, path: str) -> Dict[str, Any]:
        """permit -> COS PUT 上传单张图片，返回 ``{'file_id','width','height','size_kb','mime'}``。"""
        data = await asyncio.to_thread(lambda: Path(path).read_bytes())
        mime, _ext = detect_image_mime_and_ext(data)
        w, h = await asyncio.to_thread(read_image_size, data)

        r = await self.call(self.PERMIT_PATH, None, self.PERMIT_QUERY)
        if r.get("code") != 0:
            raise RuntimeError(
                f"取上传凭证失败: {json.dumps(r, ensure_ascii=False)[:200]}"
            )
        p = ((r.get("data") or {}).get("uploadTempPermits") or [{}])[0]
        fid = str((p.get("fileIds") or [""])[0] or "")
        addr = str(p.get("uploadAddr") or "")
        tok = str(p.get("token") or "")
        if not (fid and addr and tok):
            raise RuntimeError("上传凭证不完整")

        safe_addr = await asyncio.to_thread(assert_safe_upload_host, addr)
        safe_fid = urllib.parse.quote(fid, safe="/-_.")

        cli = await self._client()
        resp = await cli.put(
            f"https://{safe_addr}/{safe_fid}",
            content=data,
            headers={
                "Content-Type": mime,
                "x-cos-security-token": tok,
                "Origin": "https://creator.xiaohongshu.com",
                "Referer": "https://creator.xiaohongshu.com/",
            },
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"图片上传失败 HTTP {resp.status_code}: {resp.text[:150]}"
            )
        return {
            "file_id": fid,
            "width": w,
            "height": h,
            "size_kb": len(data) / 1024.0,
            "mime": mime,
        }

    async def _resolve_topics(
        self, names: List[str]
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        got: List[Dict[str, Any]] = []
        missing: List[str] = []
        for name in names:
            n = (name or "").strip().lstrip("#")
            if not n:
                continue
            try:
                q = "?keyword=" + urllib.parse.quote(n)
                r = await self.call(self.TOPIC_PATH, None, q)
            except Exception as exc:
                missing.append(f"{n}（话题接口异常：{type(exc).__name__}）")
                continue
            if r.get("error"):
                missing.append(f"{n}（话题接口失败：{str(r['error'])[:80]}）")
                continue
            if r.get("code") not in (0, None) or r.get("success") is False:
                missing.append(
                    f"{n}（话题接口返回 code={r.get('code')} "
                    f"msg={str(r.get('msg') or '')[:60]}）"
                )
                continue
            data = r.get("data") or {}
            items = data.get("topic_info_dtos") or data.get("topicInfoDtos") or []
            if not items:
                missing.append(f"{n}（话题搜索无结果）")
                continue
            hit = next(
                (it for it in items if (it.get("name") or "").strip() == n),
                items[0],
            )
            if not hit.get("id"):
                missing.append(f"{n}（命中话题缺少 id）")
                continue
            got.append(
                {
                    "id": hit["id"],
                    "name": hit.get("name", n),
                    "link": hit.get("link", ""),
                    "type": "topic",
                }
            )
        return got, missing

    async def publish_note(
        self,
        title: str,
        desc: str,
        image_paths: List[str],
        tags: Optional[List[str]] = None,
        visibility: str = "仅自己可见",
        is_original: bool = False,
        schedule_at: str = "",
        *,
        conservative_mode: bool = False,
        owner_id: str = "",
        account_id: str = "",
        handoff_ttl_s: float = publish_handoff.DEFAULT_HANDOFF_TTL_S,
    ) -> Dict[str, Any]:
        """协议化发布小红书图文笔记（permit -> COS PUT -> POST ``/web_api/sns/v2/note``）。"""
        await self.ensure_ready()
        st = await self.get_status()
        if not st.get("ok"):
            return {
                "ok": False,
                "detail": f"无法确认登录态：{st.get('error') or '检测失败'}",
            }
        if st.get("guest", True):
            return {"ok": False, "detail": "当前账号未登录 (guest)，请先扫码登录或更新 Cookie"}
        uid = str(st.get("user_id") or "")

        paths = [p for p in (image_paths or []) if p]
        if not paths:
            return {"ok": False, "detail": "至少需要一张图片"}
        if visibility not in self.VISIBILITY:
            return {"ok": False, "detail": f"不支持的可见性：{visibility}"}

        sched_ms, sched_err = self.parse_schedule(schedule_at)
        if sched_err:
            return {"ok": False, "detail": sched_err}

        images: List[Dict[str, Any]] = []
        warns: List[str] = []
        for idx, path in enumerate(paths, 1):
            try:
                images.append(await self._upload_one_image(path))
            except Exception as exc:
                return {
                    "ok": False,
                    "detail": f"第 {idx}/{len(paths)} 张图片上传失败：{type(exc).__name__}: {exc}",
                }

        hash_tag, missing = await self._resolve_topics(tags or [])
        if missing:
            warns.append("部分标签未解析为话题链接，已忽略：" + "；".join(missing))

        opts: List[Dict[str, Any]] = []
        if is_original:
            opts.append(
                {
                    "type": "ORIGINAL_STATEMENT",
                    "relationList": [
                        {
                            "bizType": "ORIGINAL_STATEMENT",
                            "bizId": uid,
                            "extraInfo": "{}",
                        }
                    ],
                }
            )

        business_binds = json.dumps(
            {
                "version": 1,
                "noteId": 0,
                "bizType": 13 if sched_ms else 0,
                "noteOrderBind": {},
                "notePostTiming": {"postTime": sched_ms} if sched_ms else {},
                "noteCollectionBind": {"id": ""},
                "noteSketchCollectionBind": {"id": ""},
                "coProduceBind": {"enable": True},
                "noteCopyBind": {"copyable": True},
                "interactionPermissionBind": {"commentPermission": 0},
                "optionRelationList": opts,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        )

        body = {
            "common": {
                "type": "normal",
                "note_id": "",
                "source": json.dumps(
                    {
                        "type": "web",
                        "ids": "",
                        "extraInfo": json.dumps(
                            {"subType": "official", "systemId": "web"},
                            separators=(",", ":"),
                        ),
                    },
                    separators=(",", ":"),
                ),
                "title": title or "",
                "desc": desc or "",
                "ats": [],
                "hash_tag": hash_tag,
                "business_binds": business_binds,
                "privacy_info": {
                    "op_type": 1,
                    "type": self.VISIBILITY[visibility],
                    "user_ids": [],
                },
                "goods_info": {},
                "biz_relations": [],
                "capa_trace_info": {
                    "contextJson": json.dumps(
                        {
                            "recommend_title": {
                                "recommend_title_id": "",
                                "is_use": 3,
                                "used_index": -1,
                            },
                            "recommendTitle": [],
                            "recommend_topics": {"used": []},
                        },
                        separators=(",", ":"),
                        ensure_ascii=False,
                    )
                },
            },
            "image_info": {
                "images": [
                    {
                        "file_id": im["file_id"],
                        "width": im["width"],
                        "height": im["height"],
                        "metadata": {"source": -1},
                        "stickers": {"version": 2, "floating": []},
                        "extra_info_json": json.dumps(
                            {
                                "mimeType": im.get("mime") or "image/png",
                                "image_metadata": {
                                    "bg_color": "",
                                    "origin_size": im["size_kb"],
                                },
                            },
                            separators=(",", ":"),
                        ),
                    }
                    for im in images
                ]
            },
            "video_info": None,
        }

        verified_topics = [str(t.get("name") or "").strip() for t in hash_tag if str(t.get("name") or "").strip()]
        if conservative_mode:
            eff_owner = str(owner_id or self.owner_id or "").strip() or "default"
            hoff = publish_handoff.register_handoff(
                owner_id=eff_owner,
                platform="xiaohongshu",
                account_id=str(account_id or ""),
                reason="conservative_mode",
                status="awaiting_user",
                detail="已开启保守模式：图片已上传且话题已校验，未提交最终发布请求，请人工确认",
                ttl_s=handoff_ttl_s,
                metadata={"publish_type": "image_text", "image_count": len(images)},
            )
            return {
                "ok": True,
                "status": "awaiting_user",
                "awaiting_user": True,
                "conservative_mode": True,
                "need_verify": False,
                "handoff_id": hoff["handoff_id"],
                "note_id": "",
                "share_link": "",
                "verified_topics": verified_topics,
                "verified_topics_count": len(verified_topics),
                "warn": "；".join(warns),
                "detail": "已开启保守模式：图文素材与话题已准备就绪，待人工确认发布",
            }

        r = await self.call(self.NOTE_PATH, body)
        raw = json.dumps(r, ensure_ascii=False)[:400]
        ok = (r.get("result") == 0) or (r.get("success") is True)
        d = r.get("data") or {}
        out: Dict[str, Any] = {
            "ok": bool(ok),
            "awaiting_user": False,
            "note_id": str(d.get("id") or ""),
            "share_link": str(r.get("share_link") or ""),
            "verified_topics": verified_topics,
            "verified_topics_count": len(verified_topics),
            "raw": raw,
        }
        if warns:
            out["warn"] = "；".join(warns)
        if ok and sched_ms:
            when = datetime.fromtimestamp(sched_ms / 1000, self.BEIJING).strftime(
                "%Y-%m-%d %H:%M"
            )
            out["scheduled_at"] = when
            out["detail"] = (
                f"已设为定时发布：北京时间 {when}（{len(images)} 张图 · {visibility}）\n"
                "发布前可在小红书创作平台「笔记管理 → 待发布」修改或删除。"
            )
        elif ok:
            out["detail"] = f"发布成功（{len(images)} 张图 · {visibility}）"
        else:
            out["detail"] = f"发布失败：{r.get('msg') or r.get('error') or raw}"
        return out

    async def publish_video_note(
        self,
        title: str,
        desc: str,
        video_path: str,
        cover_path: str = "",
        tags: Optional[List[str]] = None,
        visibility: str = "仅自己可见",
        is_original: bool = False,
        schedule_at: str = "",
        location: str = "",
        *,
        safe_mode: bool = False,
        conservative_mode: bool = False,
        keep_session_on_verify: bool = False,
        owner_id: str = "",
        account_id: str = "",
        handoff_ttl_s: float = publish_handoff.DEFAULT_HANDOFF_TTL_S,
    ) -> Dict[str, Any]:
        """发布小红书视频笔记（基于小红书创作服务平台视频上传流，支持自定义封面、定时发布、可见性与原创声明）。"""
        vp = Path(video_path or "")
        if not vp.is_file():
            return {"ok": False, "need_verify": False, "detail": "视频文件不存在"}
        if cover_path and not Path(cover_path).is_file():
            return {"ok": False, "need_verify": False, "detail": "封面图片文件不存在"}
        if visibility not in self.VISIBILITY:
            return {"ok": False, "need_verify": False, "detail": f"不支持的可见性：{visibility}"}

        sched_ms, sched_err = self.parse_schedule(schedule_at)
        if sched_err:
            return {"ok": False, "need_verify": False, "detail": sched_err}
        sched_shown = (
            datetime.fromtimestamp(sched_ms / 1000, self.BEIJING).strftime("%Y-%m-%d %H:%M")
            if sched_ms
            else ""
        )

        cookies_dict = dict(self._seed_cookies or {})
        if not cookies_dict:
            return {
                "ok": False,
                "need_verify": True,
                "detail": "账号未包含有效小红书 Cookie，请先协议扫码绑定账号",
            }

        try:
            from playwright.async_api import async_playwright
        except Exception:
            return {
                "ok": False,
                "need_verify": False,
                "detail": "本机未安装 Playwright 浏览器环境，无法启动小红书视频发布引擎",
            }

        clean_tags = [re.sub(r"[\s#]+", "", str(t)).strip() for t in (tags or []) if str(t).strip()]
        clean_desc = (desc or "").strip()
        eff_owner = str(owner_id or self.owner_id or "").strip() or "default"
        eff_conservative = bool(safe_mode or conservative_mode)
        keep_on_verify = bool(keep_session_on_verify or eff_conservative)

        pw_cookies: List[Dict[str, Any]] = []
        for k, v in cookies_dict.items():
            name = str(k or "").strip()
            val = str(v or "").strip()
            if not name or not val:
                continue
            for dom in (".xiaohongshu.com", ".creator.xiaohongshu.com"):
                pw_cookies.append(
                    {"name": name, "value": val, "domain": dom, "path": "/", "secure": True}
                )

        captured_note_id = ""
        warns: List[str] = []
        evidence_screenshot = ""
        verified_topics: List[str] = []
        verified_topics_count = 0

        async def _check_blocked(page: Any) -> Optional[str]:
            try:
                u = (page.url or "").lower()
                if "login" in u:
                    return "小红书创作平台登录态已过期，请重新协议扫码绑定小红书账号"
                txt = str(
                    await page.evaluate(
                        "() => (document.body && document.body.innerText ? document.body.innerText.slice(0, 1200) : '')"
                    )
                    or ""
                )
                for kw in ("扫码登录", "短信登录", "安全验证", "请完成验证", "滑块验证", "人机验证"):
                    if kw in txt:
                        return f"小红书创作平台触发了「{kw}」，请本人完成验证或重新扫码刷新 Cookie 后重试"
            except Exception:
                pass
            return None

        pw_cm = async_playwright()
        pw = await pw_cm.__aenter__()
        keep_alive = False
        session_closed = False
        browser: Any = None
        context: Any = None
        page: Any = None

        async def _close_session() -> None:
            nonlocal session_closed
            if session_closed:
                return
            session_closed = True
            try:
                if page is not None:
                    await publish_handoff.safe_close_page_cdp(page)
            except Exception:
                pass
            for obj in (context, browser):
                if obj is not None:
                    try:
                        await obj.close()
                    except Exception:
                        pass
            try:
                await pw_cm.__aexit__(None, None, None)
            except Exception:
                pass

        async def _register_awaiting_user(
            *,
            ok: bool,
            need_verify: bool,
            reason: str,
            detail: str,
            stage: str,
            shot_path: str = "",
        ) -> Dict[str, Any]:
            nonlocal keep_alive, evidence_screenshot
            shot = shot_path or await _xhs_capture_publish_evidence(page, eff_owner, account_id, stage=stage)
            if shot:
                evidence_screenshot = shot
            hoff = publish_handoff.register_handoff(
                owner_id=eff_owner,
                platform="xiaohongshu",
                account_id=str(account_id or ""),
                reason=reason,
                status="awaiting_user",
                screenshot_path=evidence_screenshot,
                detail=detail,
                page_url=str(getattr(page, "url", "") or ""),
                ttl_s=handoff_ttl_s,
                close_cb=_close_session,
                page=page,
                metadata={"publish_type": "video", "conservative_mode": eff_conservative},
            )
            keep_alive = True
            return {
                "ok": ok,
                "status": "awaiting_user",
                "awaiting_user": True,
                "safe_mode": eff_conservative,
                "conservative_mode": eff_conservative,
                "need_verify": need_verify,
                "handoff_id": hoff["handoff_id"],
                "evidence_screenshot": evidence_screenshot,
                "verified_topics": list(verified_topics),
                "verified_topics_count": verified_topics_count,
                "note_id": "",
                "share_link": "",
                "scheduled_at": sched_shown,
                "warnings": list(warns),
                "warn": "；".join(warns),
                "detail": detail,
            }

        try:
            browser = await _launch_chromium(
                pw,
                {
                    "headless": True,
                    "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                },
            )
            try:
                ctx_kw: Dict[str, Any] = {
                    "user_agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                    "viewport": {"width": 1440, "height": 900},
                    "locale": "zh-CN",
                }
                if self.proxy_url:
                    ctx_kw["proxy"] = {"server": self.proxy_url}
                context = await browser.new_context(**ctx_kw)
                if pw_cookies:
                    await context.add_cookies(pw_cookies)
                page = await context.new_page()
                _xhs_attach_dialog_guard(page)

                async def _on_resp(resp: Any) -> None:
                    nonlocal captured_note_id
                    try:
                        if "/web_api/sns/v2/note" in (resp.url or "") and resp.status == 200:
                            js = await resp.json()
                            if isinstance(js, dict):
                                nid = str(((js.get("data") or {}).get("id")) or "").strip()
                                if nid:
                                    captured_note_id = nid
                    except Exception:
                        pass

                page.on("response", _on_resp)

                await page.goto(
                    "https://creator.xiaohongshu.com/publish/publish?from=menu&target=video",
                    wait_until="domcontentloaded",
                    timeout=45000,
                )
                await page.wait_for_timeout(2500)
                blocked = await _check_blocked(page)
                if blocked:
                    if keep_on_verify:
                        return await _register_awaiting_user(
                            ok=False,
                            need_verify=True,
                            reason="need_verify",
                            detail=blocked,
                            stage="need_verify_init",
                        )
                    return {
                        "ok": False,
                        "awaiting_user": False,
                        "need_verify": True,
                        "note_id": "",
                        "share_link": "",
                        "detail": blocked,
                    }

                # 确保位于「上传视频」页签
                for sel in ('text="上传视频"', 'span:has-text("上传视频")'):
                    try:
                        loc = page.locator(sel).first
                        if await loc.is_visible(timeout=1500):
                            await loc.click()
                            await page.wait_for_timeout(800)
                            break
                    except Exception:
                        continue

                # 注入视频文件
                vid_input = None
                for sel in ('input[type="file"][accept*="video"]', 'input[type="file"]'):
                    try:
                        loc = page.locator(sel).first
                        if await loc.count() > 0:
                            vid_input = loc
                            break
                    except Exception:
                        continue
                if vid_input is None:
                    return {
                        "ok": False,
                        "need_verify": False,
                        "note_id": "",
                        "share_link": "",
                        "detail": "未在小红书创作平台找到视频上传控件，请确认登录态是否有效",
                    }

                await vid_input.set_input_files(str(vp))
                await page.wait_for_timeout(5500)

                blocked = await _check_blocked(page)
                if blocked:
                    if keep_on_verify:
                        return await _register_awaiting_user(
                            ok=False,
                            need_verify=True,
                            reason="need_verify",
                            detail=blocked,
                            stage="need_verify_upload",
                        )
                    return {
                        "ok": False,
                        "awaiting_user": False,
                        "need_verify": True,
                        "note_id": "",
                        "share_link": "",
                        "detail": blocked,
                    }

                # 可选自定义封面上传
                if cover_path:
                    cov_ok = False
                    for sel in ('text="修改封面"', 'text="上传封面"', 'text="选择封面"'):
                        try:
                            btn = page.locator(sel).first
                            if await btn.is_visible(timeout=1500):
                                await btn.click()
                                await page.wait_for_timeout(800)
                                img_inp = page.locator('input[type="file"][accept*="image"]').last
                                if await img_inp.count() > 0:
                                    await img_inp.set_input_files(cover_path)
                                    await page.wait_for_timeout(1500)
                                    confirm_btn = page.locator('button:has-text("确定"), button:has-text("完成")').last
                                    if await confirm_btn.is_visible(timeout=1500):
                                        await confirm_btn.click()
                                    cov_ok = True
                                break
                        except Exception:
                            continue
                    if not cov_ok:
                        warns.append("未能定位小红书视频封面上传控件，已使用视频自动截帧封面")

                # 填写标题（≤20字）
                clean_title = (title or "").strip()[:20]
                if clean_title:
                    for sel in ('input[placeholder*="填写标题"]', 'input[placeholder*="标题"]'):
                        try:
                            loc = page.locator(sel).first
                            if await loc.is_visible(timeout=2000):
                                await loc.fill(clean_title)
                                break
                        except Exception:
                            continue

                # 填写正文 + 模拟真实键入 #话题并核验 [data-mention]
                if clean_desc or clean_tags:
                    for sel in ('div[contenteditable="true"]', '.ql-editor', 'textarea[placeholder*="正文"]'):
                        try:
                            loc = page.locator(sel).first
                            if await loc.is_visible(timeout=2000):
                                topic_res = await _xhs_fill_body_and_topics(page, loc, clean_desc, clean_tags[:10])
                                verified_topics = list(topic_res.get("verified_topics") or [])
                                verified_topics_count = int(topic_res.get("verified_topics_count") or 0)
                                warns.extend(topic_res.get("warnings") or [])
                                break
                        except Exception:
                            continue

                # 可选地点 POI
                if location.strip():
                    for sel in ('input[placeholder*="地点"]', 'input[placeholder*="位置"]'):
                        try:
                            loc = page.locator(sel).first
                            if await loc.is_visible(timeout=1200):
                                await loc.fill(location.strip()[:40])
                                await page.wait_for_timeout(600)
                                break
                        except Exception:
                            continue

                # 可见性
                vis_map = {
                    "公开可见": ("公开可见", "公开"),
                    "仅自己可见": ("仅自己可见", "私密"),
                    "仅互关好友可见": ("仅互关好友可见", "互关好友可见"),
                }
                for vt in vis_map.get(visibility, ()):
                    try:
                        loc = page.locator(f'label:has-text("{vt}"), span:has-text("{vt}")').first
                        if await loc.is_visible(timeout=1200):
                            await loc.click()
                            break
                    except Exception:
                        continue

                # 原创声明
                if is_original:
                    for ot in ("原创声明", "声明原创"):
                        try:
                            loc = page.locator(f'label:has-text("{ot}"), span:has-text("{ot}")').first
                            if await loc.is_visible(timeout=1000):
                                await loc.click()
                                break
                        except Exception:
                            continue

                # 定时发布
                if sched_shown:
                    sched_ok = False
                    try:
                        st_btn = page.locator('label:has-text("定时发布"), span:has-text("定时发布")').first
                        if await st_btn.is_visible(timeout=1500):
                            await st_btn.click()
                            await page.wait_for_timeout(600)
                            dt_inp = page.locator('input[placeholder*="日期"], input[placeholder*="时间"]').first
                            if await dt_inp.is_visible(timeout=1500):
                                await dt_inp.fill(sched_shown)
                                await page.keyboard.press("Enter")
                                sched_ok = True
                    except Exception:
                        pass
                    if not sched_ok:
                        warns.append(f"未能定位小红书定时输入框（目标时间 {sched_shown}），请在创作者后台核对")

                # 发前截屏留证（保守/安全模式或正式点击发布前均保存）
                evidence_screenshot = await _xhs_capture_publish_evidence(
                    page,
                    eff_owner,
                    account_id,
                    stage="safe_mode" if eff_conservative else "pre_publish",
                )
                if eff_conservative:
                    return await _register_awaiting_user(
                        ok=True,
                        need_verify=False,
                        reason="conservative_mode" if (conservative_mode and not safe_mode) else "safe_mode",
                        detail="已开启安全模式：小红书视频素材与文案已填入并截屏留证，未点击发布按钮，请人工确认后完成发布",
                        stage="safe_mode",
                        shot_path=evidence_screenshot,
                    )

                # 点击发布
                pub_clicked = False
                for sel in ('button:has-text("发布")', 'button.publishBtn'):
                    try:
                        btn = page.locator(sel).last
                        if await btn.is_visible(timeout=3000):
                            await btn.click()
                            pub_clicked = True
                            break
                    except Exception:
                        continue
                if not pub_clicked:
                    return {
                        "ok": False,
                        "awaiting_user": False,
                        "need_verify": False,
                        "note_id": "",
                        "share_link": "",
                        "evidence_screenshot": evidence_screenshot,
                        "verified_topics": list(verified_topics),
                        "verified_topics_count": verified_topics_count,
                        "warnings": list(warns),
                        "detail": "视频与文案已填入，但未找到可点击的「发布」按钮（可能视频仍在转码中）",
                    }

                await page.wait_for_timeout(4500)
                post_blocked = await _check_blocked(page)
                if post_blocked:
                    if keep_on_verify:
                        return await _register_awaiting_user(
                            ok=False,
                            need_verify=True,
                            reason="need_verify",
                            detail=post_blocked,
                            stage="need_verify_post",
                        )
                    return {
                        "ok": False,
                        "awaiting_user": False,
                        "need_verify": True,
                        "note_id": "",
                        "share_link": "",
                        "evidence_screenshot": evidence_screenshot,
                        "verified_topics": list(verified_topics),
                        "verified_topics_count": verified_topics_count,
                        "warnings": list(warns),
                        "detail": post_blocked,
                    }

                cur_url = (page.url or "").lower()
                ok_flag = bool(captured_note_id) or ("success" in cur_url) or ("manage" in cur_url)
                share_link = f"https://www.xiaohongshu.com/explore/{captured_note_id}" if captured_note_id else ""
                warn_str = "；".join(warns)
                detail = (
                    f"视频笔记已提交至小红书创作平台（{visibility}"
                    + (f" · 定时 {sched_shown}" if sched_shown else "")
                    + "）"
                    + (f"（{warn_str}）" if warn_str else "")
                )
                return {
                    "ok": ok_flag,
                    "awaiting_user": False,
                    "need_verify": False,
                    "note_id": captured_note_id,
                    "share_link": share_link,
                    "scheduled_at": sched_shown,
                    "evidence_screenshot": evidence_screenshot,
                    "verified_topics": list(verified_topics),
                    "verified_topics_count": verified_topics_count,
                    "warnings": list(warns),
                    "warn": warn_str,
                    "detail": detail,
                }
            finally:
                if not keep_alive:
                    await _close_session()
        finally:
            if not keep_alive:
                await _close_session()

    async def note_status(self, note_id: str) -> Dict[str, Any]:
        """查一篇自己笔记的定时/绑定状态（只读 GET）。"""
        nid = (note_id or "").strip()
        if not nid:
            return {"ok": False, "detail": "缺少 note_id"}
        await self.ensure_ready()

        out: Dict[str, Any] = {
            "ok": False,
            "note_id": nid,
            "post_time_ms": 0,
            "scheduled_at": "",
            "biz_type": None,
            "title": "",
            "privacy_type": None,
            "detail": "",
            "raw_bind": "",
            "raw_detail": "",
        }

        q = f"?note_id={urllib.parse.quote(nid)}"
        bind = await self.call(self.NOTE_BIND_PATH, None, q)
        out["raw_bind"] = json.dumps(bind, ensure_ascii=False)[:400]
        if bind.get("code") not in (0, None) and not bind.get("success"):
            out["detail"] = f"business_bind 失败：{bind.get('msg') or out['raw_bind']}"
            return out

        d = bind.get("data") or {}
        bb = d.get("business_binds") or d.get("businessBinds") or d
        if isinstance(bb, str):
            try:
                bb = json.loads(bb)
            except Exception:
                bb = {}
        if isinstance(bb, dict):
            out["biz_type"] = bb.get("bizType", bb.get("biz_type"))
            timing = bb.get("notePostTiming") or bb.get("note_post_timing") or {}
            ms = int(timing.get("postTime") or timing.get("post_time") or 0)
            out["post_time_ms"] = ms
            if ms:
                out["scheduled_at"] = datetime.fromtimestamp(
                    ms / 1000, self.BEIJING
                ).strftime("%Y-%m-%d %H:%M")

        det = await self.call(self.NOTE_DETAIL_PATH, None, q + "&source=&edit_mode=1")
        out["raw_detail"] = json.dumps(det, ensure_ascii=False)[:400]
        dd = det.get("data") or {}
        common = dd.get("common") or dd
        out["title"] = str(common.get("title") or "")
        pinfo = common.get("privacy_info") or common.get("privacyInfo") or {}
        out["privacy_type"] = pinfo.get("type")

        out["ok"] = True
        if out["scheduled_at"]:
            out["detail"] = (
                f"定时笔记：北京时间 {out['scheduled_at']} 发布（bizType={out['biz_type']}）"
            )
        else:
            out["detail"] = f"非定时笔记（bizType={out['biz_type']}）"
        return out

    # ---------------- 7 大扩展协议能力（诊断 / 话题联想 / 搜爆文 / 热点流 / 评论采集与发评 / 主页笔记） ----------------

    HOMEFEED_CATEGORIES: Dict[str, str] = {
        "推荐": "homefeed_recommend",
        "穿搭": "homefeed.fashion_v3",
        "美食": "homefeed.food_v3",
        "彩妆": "homefeed.cosmetics_v3",
        "影视": "homefeed.movie_and_tv_v3",
        "职场": "homefeed.career_v3",
        "情感": "homefeed.love_v3",
        "家居": "homefeed.household_product_v3",
        "游戏": "homefeed.gaming_v3",
        "旅行": "homefeed.travel_v3",
        "健身": "homefeed.fitness_v3",
    }

    async def get_diagnostics(self, *, init_if_needed: bool = True) -> Dict[str, Any]:
        """返回协议引擎实时健康诊断（脱敏，绝不输出 Cookie 明文）。"""
        if init_if_needed:
            await self.ensure_ready()
            await self._refresh_xs_common()
        alive = await self._alive()
        mns_ok = False
        if alive and self._page is not None:
            try:
                async with self._nav_lock:
                    mns_ok = bool(
                        await self._page.evaluate('typeof window.mnsv2 === "function"')
                    )
            except Exception:
                mns_ok = False
        cookie_str = await self._cookie_header() if alive else self._cookie
        ck_count = len([x for x in cookie_str.split(";") if "=" in x]) if cookie_str else 0
        xs_chk = (
            xhs_sign.check_xs_common(self._xs_common, cookie_str)
            if self._xs_common
            else {"ok": False, "reason": "尚未捕获 x-s-common"}
        )
        self._xs_common_check = xs_chk
        return {
            "ok": bool(alive and mns_ok),
            "ready": bool(self._ready and alive),
            "mnsv2_ready": mns_ok,
            "has_xs_common": bool(self._xs_common),
            "xs_common_age_s": round(time.time() - self._xs_common_at, 1)
            if self._xs_common_at
            else None,
            "xs_common_check": xs_chk,
            "sign_params": dict(self._sign_params or {}),
            "cookie_count": ck_count,
            "has_web_session": bool(xhs_sign._cookie_value(cookie_str, "web_session")),
            "fallback_engine_present": _SIGN_ENGINE_PATH.is_file(),
        }

    async def search_topics(self, keyword: str, limit: int = 12) -> Dict[str, Any]:
        """实时联想小红书官方话题（返回真实话题 ID、名称与热度，供发布生成可点话题链接）。"""
        kw = (keyword or "").strip().lstrip("#")
        if not kw:
            return {"ok": True, "topics": []}
        q = "?keyword=" + urllib.parse.quote(kw)
        r = await self.call(self.TOPIC_PATH, None, q)
        if r.get("error") or (r.get("code") not in (0, None) and r.get("success") is not True):
            return {
                "ok": False,
                "topics": [],
                "error": str(r.get("error") or r.get("msg") or f"code={r.get('code')}"),
            }
        data = r.get("data") or {}
        raw_items = data.get("topic_info_dtos") or data.get("topicInfoDtos") or []
        topics: List[Dict[str, Any]] = []
        for it in raw_items[: max(1, min(limit, 30))]:
            if not isinstance(it, dict):
                continue
            nm = str(it.get("name") or "").strip()
            if not nm:
                continue
            topics.append(
                {
                    "id": str(it.get("id") or ""),
                    "name": nm,
                    "view_num": int(it.get("view_num") or it.get("viewNum") or 0),
                    "link": str(it.get("link") or ""),
                }
            )
        return {"ok": True, "topics": topics}

    @staticmethod
    def _normalize_feed_items(raw_items: Any) -> List[Dict[str, Any]]:
        notes: List[Dict[str, Any]] = []
        if not isinstance(raw_items, list):
            return notes
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            card = entry.get("note_card") or entry.get("noteCard") or entry
            if not isinstance(card, dict):
                continue
            nid = str(entry.get("id") or card.get("note_id") or card.get("id") or "").strip()
            if not nid:
                continue
            user = card.get("user") if isinstance(card.get("user"), dict) else {}
            interact = (
                card.get("interact_info")
                if isinstance(card.get("interact_info"), dict)
                else {}
            )
            cover_obj = card.get("cover") if isinstance(card.get("cover"), dict) else {}
            cover_url = str(
                cover_obj.get("url_default")
                or cover_obj.get("url_pre")
                or cover_obj.get("url")
                or ""
            )
            xsec_token = str(entry.get("xsec_token") or card.get("xsec_token") or "")
            url = f"https://www.xiaohongshu.com/explore/{nid}"
            if xsec_token:
                url += f"?xsec_token={urllib.parse.quote(xsec_token)}&xsec_source=pc_search"
            notes.append(
                {
                    "note_id": nid,
                    "xsec_token": xsec_token,
                    "title": str(card.get("display_title") or card.get("title") or ""),
                    "type": str(card.get("type") or "normal"),
                    "cover": cover_url,
                    "url": url,
                    "author": {
                        "uid": str(user.get("user_id") or user.get("userId") or ""),
                        "name": str(user.get("nickname") or user.get("nick_name") or ""),
                        "avatar": str(user.get("avatar") or ""),
                    },
                    "liked_count": str(
                        interact.get("liked_count") or interact.get("likedCount") or "0"
                    ),
                }
            )
        return notes

    async def search_notes(
        self,
        keyword: str,
        *,
        page: int = 1,
        page_size: int = 20,
        sort: str = "general",
        note_type: int = 0,
    ) -> Dict[str, Any]:
        """协议站内搜索爆款笔记（``POST /api/sns/web/v1/search/notes``）。"""
        kw = (keyword or "").strip()
        if not kw:
            return {"ok": False, "notes": [], "error": "搜索关键词不能为空"}
        sort_val = sort if sort in ("general", "popularity_descending", "time_descending") else "general"
        nt = int(note_type) if int(note_type or 0) in (0, 1, 2) else 0
        search_id = f"{int(time.time() * 1000):x}{os.urandom(5).hex()}"[:21]
        body = {
            "keyword": kw,
            "page": max(1, min(int(page or 1), 20)),
            "page_size": max(5, min(int(page_size or 20), 30)),
            "search_id": search_id,
            "sort": sort_val,
            "note_type": nt,
            "ext_flags": [],
            "image_formats": ["jpg", "webp", "avif"],
        }
        r = await self.call("/api/sns/web/v1/search/notes", body)
        if r.get("code") != 0 and r.get("success") is not True:
            return {
                "ok": False,
                "notes": [],
                "error": str(r.get("msg") or r.get("error") or f"搜索接口返回 code={r.get('code')}"),
                "hint": "小红书站内搜索通常需要已登录托管账号（Cookie 有效）",
            }
        data = r.get("data") or {}
        notes = self._normalize_feed_items(data.get("items"))
        return {
            "ok": True,
            "notes": notes,
            "has_more": bool(data.get("has_more")),
            "total": len(notes),
        }

    async def homefeed(
        self, category: str = "推荐", *, cursor_score: str = "", num: int = 20
    ) -> Dict[str, Any]:
        """协议拉取小红书频道热门发现流（``POST /api/sns/web/v1/homefeed``）。"""
        cat_code = self.HOMEFEED_CATEGORIES.get(category, category or "homefeed_recommend")
        if not cat_code.startswith("homefeed"):
            cat_code = "homefeed_recommend"
        body = {
            "cursor_score": str(cursor_score or ""),
            "num": max(6, min(int(num or 20), 30)),
            "refresh_type": 1,
            "note_index": 0,
            "unread_begin_note_id": "",
            "unread_end_note_id": "",
            "unread_note_count": 0,
            "category": cat_code,
            "search_key": "",
            "need_num": max(6, min(int(num or 20), 30)),
            "image_formats": ["jpg", "webp", "avif"],
            "need_filter_image": False,
        }
        r = await self.call("/api/sns/web/v1/homefeed", body)
        if r.get("code") != 0 and r.get("success") is not True:
            return {
                "ok": False,
                "notes": [],
                "error": str(r.get("msg") or r.get("error") or f"发现流返回 code={r.get('code')}"),
            }
        data = r.get("data") or {}
        notes = self._normalize_feed_items(data.get("items"))
        return {
            "ok": True,
            "category": category,
            "cursor_score": str(data.get("cursor_score") or ""),
            "notes": notes,
            "total": len(notes),
        }

    async def get_note_comments(
        self, note_id: str, *, xsec_token: str = "", cursor: str = ""
    ) -> Dict[str, Any]:
        """协议采集指定笔记评论区（``GET /api/sns/web/v2/comment/page``）。"""
        nid = (note_id or "").strip()
        if not nid:
            return {"ok": False, "comments": [], "error": "缺少 note_id"}
        q = (
            f"?note_id={urllib.parse.quote(nid)}"
            f"&cursor={urllib.parse.quote(cursor or '')}"
            f"&top_comment_id=&image_formats=jpg,webp,avif"
        )
        if xsec_token:
            q += f"&xsec_token={urllib.parse.quote(xsec_token)}"
        r = await self.call("/api/sns/web/v2/comment/page", None, q)
        if r.get("code") != 0 and r.get("success") is not True:
            return {
                "ok": False,
                "comments": [],
                "error": str(r.get("msg") or r.get("error") or f"评论接口返回 code={r.get('code')}"),
            }
        data = r.get("data") or {}
        raw_comments = data.get("comments") or []
        out: List[Dict[str, Any]] = []
        for c in raw_comments:
            if not isinstance(c, dict):
                continue
            u = c.get("user_info") if isinstance(c.get("user_info"), dict) else {}
            subs = []
            for sc in (c.get("sub_comments") or [])[:5]:
                if not isinstance(sc, dict):
                    continue
                su = sc.get("user_info") if isinstance(sc.get("user_info"), dict) else {}
                subs.append(
                    {
                        "id": str(sc.get("id") or ""),
                        "content": str(sc.get("content") or ""),
                        "nickname": str(su.get("nickname") or ""),
                        "user_id": str(su.get("user_id") or ""),
                        "like_count": str(sc.get("like_count") or "0"),
                        "create_time": int(sc.get("create_time") or 0),
                    }
                )
            out.append(
                {
                    "id": str(c.get("id") or ""),
                    "content": str(c.get("content") or ""),
                    "nickname": str(u.get("nickname") or ""),
                    "user_id": str(u.get("user_id") or ""),
                    "avatar": str(u.get("image") or ""),
                    "ip_location": str(c.get("ip_location") or ""),
                    "like_count": str(c.get("like_count") or "0"),
                    "create_time": int(c.get("create_time") or 0),
                    "sub_comments": subs,
                }
            )
        return {
            "ok": True,
            "comments": out,
            "cursor": str(data.get("cursor") or ""),
            "has_more": bool(data.get("has_more")),
            "total": len(out),
        }

    async def post_comment(
        self, note_id: str, content: str, *, target_comment_id: str = ""
    ) -> Dict[str, Any]:
        """协议发表小红书评论或回复指定评论（``POST /api/sns/web/v1/comment/post``）。"""
        nid = (note_id or "").strip()
        txt = (content or "").strip()
        if not nid or not txt:
            return {"ok": False, "error": "note_id 和评论内容不能为空"}
        body: Dict[str, Any] = {
            "note_id": nid,
            "content": txt[:500],
            "at_users": [],
        }
        if (target_comment_id or "").strip():
            body["target_comment_id"] = target_comment_id.strip()
        r = await self.call("/api/sns/web/v1/comment/post", body)
        ok = (r.get("code") == 0) or (r.get("success") is True)
        return {
            "ok": bool(ok),
            "comment_id": str(((r.get("data") or {}).get("comment") or {}).get("id") or ""),
            "detail": "评论发送成功" if ok else str(r.get("msg") or r.get("error") or f"发送失败 code={r.get('code')}"),
            "raw": json.dumps(r, ensure_ascii=False)[:300],
        }

    async def get_user_notes(
        self, user_id: str, *, cursor: str = "", num: int = 20
    ) -> Dict[str, Any]:
        """协议查询指定博主或自己发布的笔记列表（``GET /api/sns/web/v1/user_posted``）。"""
        uid = (user_id or "").strip()
        if not uid:
            return {"ok": False, "notes": [], "error": "缺少 user_id"}
        q = (
            f"?num={max(5, min(int(num or 20), 30))}"
            f"&cursor={urllib.parse.quote(cursor or '')}"
            f"&user_id={urllib.parse.quote(uid)}"
            f"&image_scenes=FD_WM_WEBP"
        )
        r = await self.call("/api/sns/web/v1/user_posted", None, q)
        if r.get("code") != 0 and r.get("success") is not True:
            return {
                "ok": False,
                "notes": [],
                "error": str(r.get("msg") or r.get("error") or f"主页笔记返回 code={r.get('code')}"),
            }
        data = r.get("data") or {}
        notes = self._normalize_feed_items(data.get("notes"))
        return {
            "ok": True,
            "notes": notes,
            "cursor": str(data.get("cursor") or ""),
            "has_more": bool(data.get("has_more")),
            "total": len(notes),
        }


class XHSProtocolManager:
    """多租户小红书协议会话池：按 ``(owner_id, session_key)`` 严格隔离，带 LRU 回收。"""

    def __init__(self, max_sessions: int = 6) -> None:
        self._max_sessions = max(1, int(max_sessions))
        self._sessions: "OrderedDict[Tuple[str, str], XHSProtocolSession]" = OrderedDict()
        self._pool_lock = asyncio.Lock()

    async def get_session(
        self,
        *,
        owner_id: str,
        session_key: str,
        cookies: Optional[Dict[str, str]] = None,
        proxy_url: Optional[str] = None,
    ) -> XHSProtocolSession:
        oid = str(owner_id or "").strip()
        skey = str(session_key or "").strip()
        if not oid or not skey:
            raise ValueError("owner_id 和 session_key 不能为空")
        key = (oid, skey)
        evicted: Optional[XHSProtocolSession] = None
        async with self._pool_lock:
            sess = self._sessions.get(key)
            if sess is not None:
                self._sessions.move_to_end(key)
                sess.touch()
            else:
                if len(self._sessions) >= self._max_sessions:
                    _old_k, evicted = self._sessions.popitem(last=False)
                sess = XHSProtocolSession(
                    owner_id=oid,
                    session_key=skey,
                    initial_cookies=cookies,
                    proxy_url=proxy_url,
                )
                self._sessions[key] = sess

        if evicted is not None:
            try:
                await evicted.close()
            except Exception:
                pass
        if cookies is not None:
            await sess.sync_account_cookies(cookies, proxy_url=proxy_url)
        return sess

    async def drop_session(self, owner_id: str, session_key: str) -> None:
        key = (str(owner_id or "").strip(), str(session_key or "").strip())
        async with self._pool_lock:
            sess = self._sessions.pop(key, None)
        if sess is not None:
            try:
                await sess.close()
            except Exception:
                pass

    async def close_all(self) -> None:
        async with self._pool_lock:
            items = list(self._sessions.values())
            self._sessions.clear()
        for sess in items:
            try:
                await sess.close()
            except Exception:
                pass


_PROTOCOL_MANAGER = XHSProtocolManager(max_sessions=6)


def get_xhs_protocol_manager() -> XHSProtocolManager:
    return _PROTOCOL_MANAGER
