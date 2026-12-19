# -*- coding: utf-8 -*-
"""P0-e: 异步 HTTP 层 (httpx 连接池)。

为什么需要
----------
现有 ``live.py`` / ``chat.py`` 用同步 ``urllib``。要实现"多直播间并发
且互不占用", 必须换成异步 IO:

* **连接复用**: 一条 ``httpx.AsyncClient`` 对全进程共享, 避免每个请求
  新建 TLS (实测握手是 webcast 请求里最大的一块开销)。
* **连接池上限**: 防止并发房间数一高就打满本地端口/句柄。
* **信号量**: 全局并发闸, 与设置项 ``scheduler.max_concurrent`` 联动。
* **令牌桶**: 每账号限流直接挂在发送前, 天然做到"账号级不超速"。
* **重试**: 只对连接错误与 5xx 重试 (业务错误如 0 字节不重试), 指数退避。

同步兼容
--------
``DouyinHttp`` 只负责"发出去 + 拿回来"。参数拼装与签名由 ``live.py``
里的纯函数完成, 因此同步实现可以完全复用同一套参数, 保证行为一致。
"""
from __future__ import annotations

import asyncio
import json
import os
import ssl
import time
from typing import Any, Dict, Mapping, Optional, Tuple

import httpx

DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36")


class Resp:
    """轻量响应包装。"""

    __slots__ = ("status", "body", "headers", "elapsed", "url")

    def __init__(self, status: int, body: bytes, headers: Mapping[str, str],
                 elapsed: float, url: str):
        self.status = status
        self.body = body
        self.headers = headers
        self.elapsed = elapsed
        self.url = url

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8", "replace"))

    def __len__(self) -> int:
        return len(self.body)

    def info(self) -> Dict[str, Any]:
        return {"status": self.status, "bytes": len(self.body),
                "content_type": self.headers.get("content-type"),
                "elapsed_ms": int(self.elapsed * 1000),
                "url": self.url}


class DouyinHttp:
    """全进程共享的异步 HTTP 客户端。"""

    def __init__(self, max_connections: int = 32, max_concurrent: int = 8,
                 timeout: float = 30.0, connect_timeout: float = 10.0,
                 retries: int = 2, backoff: float = 0.6,
                 proxy: Optional[str] = None):
        self.max_connections = max_connections
        self.max_concurrent = max_concurrent
        self.timeout = timeout
        self.connect_timeout = connect_timeout
        self.retries = retries
        self.backoff = backoff
        self.proxy = (proxy or "").strip() or None
        self._client: Optional[httpx.AsyncClient] = None
        self._sem: Optional[asyncio.Semaphore] = None
        self._lock = asyncio.Lock()
        # 连接池自愈 (2026-10-18, ws 探针实测): 进程跑久了 httpx 连接池可能
        # 进入坏状态 —— 之后所有 fetch 持续抛网络异常且重试无效, 唯一恢复
        # 手段是新建 DouyinHttp 实例或重启进程。这里加自动重建让它自愈:
        # 连续 8 次网络级失败 → 丢弃底层 AsyncClient, 下次 fetch 重新 open()。
        self._net_fail_streak = 0
        self.HEAL_AFTER = 8
        self.metrics: Dict[str, Any] = {
            "requests": 0, "ok": 0, "http_error": 0, "exc": 0,
            "retries": 0, "empty_body": 0, "bytes": 0,
            "total_ms": 0.0, "max_ms": 0.0,
        }

    # ---------------------------------------------------------------- 生命周期
    async def open(self) -> "DouyinHttp":
        async with self._lock:
            if self._client is None:
                limits = httpx.Limits(
                    max_connections=self.max_connections,
                    max_keepalive_connections=self.max_connections,
                    keepalive_expiry=30.0)
                client_kwargs = {
                    "limits": limits,
                    "timeout": httpx.Timeout(self.timeout, connect=self.connect_timeout),
                    "follow_redirects": True,
                    "verify": ssl.create_default_context(),
                    "http2": False,
                    "headers": {"Accept-Language": "zh-CN,zh;q=0.9"},
                }
                if self.proxy:
                    client_kwargs["proxy"] = self.proxy
                self._client = httpx.AsyncClient(**client_kwargs)
                self._sem = asyncio.Semaphore(self.max_concurrent)
        return self

    async def close(self) -> None:
        async with self._lock:
            if self._client is not None:
                await self._client.aclose()
                self._client = None

    def configure(self, max_concurrent: Optional[int] = None,
                  max_connections: Optional[int] = None) -> None:
        """热更新并发上限 (下次 open 或立即生效于信号量外的部分)。

        注意: 已在飞行中的连接池大小变更需要重建 client, 这里只调整
        外部并发闸, 避免中断进行中的请求。
        """
        if max_concurrent:
            self.max_concurrent = int(max_concurrent)
            self._sem = asyncio.Semaphore(self.max_concurrent)

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("DouyinHttp 未 open(); 请先 await open()")
        return self._client

    # ---------------------------------------------------------------- 请求
    async def fetch(self, url: str, *, method: str = "GET",
                    headers: Optional[Dict[str, str]] = None,
                    params: Optional[Dict[str, Any]] = None,
                    body: Optional[bytes] = None,
                    timeout: Optional[float] = None,
                    limiter: Any = None) -> Resp:
        """发送一次请求。limiter 为 RateLimiter 时会在发送前取令牌。"""
        headers, params = ensure_mstoken(headers, params)
        if self._client is None:
            await self.open()
        sem = self._sem or asyncio.Semaphore(self.max_concurrent)
        last_exc: Optional[Exception] = None
        attempt = 0
        while attempt <= self.retries:
            waited = 0.0
            if limiter is not None:
                waited = await limiter.acquire()
            t0 = time.monotonic()
            try:
                async with sem:
                    r = await self.client.request(
                        method, url, headers=headers, params=params,
                        content=body,
                        timeout=httpx.Timeout(timeout or self.timeout,
                                              connect=self.connect_timeout))
                el = time.monotonic() - t0 + waited
                resp = Resp(r.status_code, r.content, dict(r.headers), el, url)
                m = self.metrics
                m["requests"] += 1
                m["total_ms"] += el * 1000
                m["max_ms"] = max(m["max_ms"], el * 1000)
                m["bytes"] += len(r.content)
                if resp.ok:
                    m["ok"] += 1
                else:
                    m["http_error"] += 1
                # 任何成功响应 (哪怕 4xx/5xx) 都证明连接池是活的, 清零失败连击
                self._net_fail_streak = 0
                if not r.content:
                    m["empty_body"] += 1
                return resp
            except (httpx.ConnectError, httpx.ReadTimeout, httpx.PoolTimeout,
                    httpx.RemoteProtocolError, httpx.WriteError) as exc:
                last_exc = exc
                attempt += 1
                self.metrics["retries"] += 1
                self._note_net_fail()
                if attempt > self.retries:
                    break
                await asyncio.sleep(self.backoff * (2 ** (attempt - 1)))
            except asyncio.CancelledError:
                raise
            except Exception as exc:      # noqa: BLE001
                last_exc = exc
                self.metrics["exc"] += 1
                break
        self.metrics["requests"] += 1
        self.metrics["exc"] += 1
        raise last_exc if last_exc else RuntimeError("request failed")

    def _note_net_fail(self) -> None:
        """网络级失败连击累计; 达到阈值就丢弃底层连接池 (下次 fetch 重建)。

        重建时机刻意放在**下一次 fetch** 而不是这里: 这里可能正处在
        异常处理栈里, 同步换池容易踩 asyncio 生命周期; 而 `client` property
        本来就有 `if self._client is None: await self.open()` 的懒加载路径。
        """
        self._net_fail_streak += 1
        if self._net_fail_streak < self.HEAL_AFTER:
            return
        self._net_fail_streak = 0
        if self._client is not None:
            old = self._client
            self._client = None
            self.metrics["heals"] = self.metrics.get("heals", 0) + 1

            async def _drain() -> None:
                try:
                    await old.aclose()
                except Exception:                       # noqa: BLE001
                    pass
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(_drain())
            except RuntimeError:
                pass                                    # 无事件循环 (进程退出)

    def stats(self) -> Dict[str, Any]:
        m = dict(self.metrics)
        n = max(1, m["requests"])
        m["avg_ms"] = round(m["total_ms"] / n, 1)
        m["ok_rate"] = round(m["ok"] / n, 4)
        for k in ("total_ms", "max_ms"):
            m[k] = round(m[k], 1)
        m["max_concurrent"] = self.max_concurrent
        m["max_connections"] = self.max_connections
        return m


# ====================================================================== 进程级单例
_http: Optional[DouyinHttp] = None
_PROXY_HTTP_CACHE: Dict[str, DouyinHttp] = {}


def get_http(max_concurrent: int = 8, max_connections: int = 32) -> DouyinHttp:
    global _http
    if _http is None:
        _http = DouyinHttp(max_connections=max_connections,
                           max_concurrent=max_concurrent)
    return _http


async def open_http(max_concurrent: int = 8, max_connections: int = 32) -> DouyinHttp:
    return await get_http(max_concurrent, max_connections).open()


async def close_http() -> None:
    global _http
    if _http is not None:
        await _http.close()
        _http = None
    for p_http in list(_PROXY_HTTP_CACHE.values()):
        try:
            await p_http.close()
        except Exception:
            pass
    _PROXY_HTTP_CACHE.clear()


# ====================================================================== 参数拼装
# 以下为纯函数, 同步与异步实现共用, 保证两种模式参数完全一致。

def cookie_header(cookies: Mapping[str, Any]) -> str:
    return "; ".join("%s=%s" % (k, v) for k, v in cookies.items() if v is not None)


def sign_params(signer: Any, params: Mapping[str, Any]) -> Tuple[str, Dict[str, str]]:
    """返回 (query_string, 附加签名头)。"""
    import urllib.parse
    qs = urllib.parse.urlencode(params)
    sig = signer.sign(qs)
    return qs, {"X-Bogus": sig["X-Bogus"], "X-MS-STUB": sig["msStub"]}


def build_url(host: str, path: str, qs: str, x_bogus: str) -> str:
    import urllib.parse
    return "https://%s%s?%s&a_bogus=%s" % (
        host, path, qs, urllib.parse.quote(x_bogus, safe=""))


def ensure_mstoken(headers: Optional[Dict[str, str]],
                   params: Optional[Dict[str, Any]]):
    """Optionally fill an empty ``msToken`` from console.mstoken.

    Gated by ``DY_MSTOKEN=1`` (default OFF) so existing chains are untouched.
    Only fills the non-cookie ``msToken`` header/query; never rewrites Cookie,
    X-MS-STUB, X-Bogus or a_bogus.  If the Cookie already carries msToken we
    leave everything alone (the server sees the cookie value anyway).
    """
    if os.environ.get("DY_MSTOKEN", "").strip().lower() not in (
            "1", "true", "yes", "on"):
        return headers, params
    h = dict(headers) if headers else None
    p = dict(params) if params else None
    cookie = ""
    if h:
        cookie = h.get("Cookie") or h.get("cookie") or ""
    if "msToken=" in cookie:
        return headers, params
    needs = False
    if h is not None:
        if "msToken" in h and not h.get("msToken"):
            needs = True
        if "X-MS-STUB" in h and not h.get("msToken"):
            needs = True
    if p is not None and "msToken" in p and not p.get("msToken"):
        needs = True
    if not needs:
        return headers, params
    try:
        from .mstoken import get_ms_token
        token = (get_ms_token() or {}).get("token")
    except Exception:
        token = None
    if not token:
        return headers, params
    if h is not None:
        h.setdefault("msToken", token)
    if p is not None and "msToken" in p and not p.get("msToken"):
        p["msToken"] = token
    return h, p


# 全局 UA 覆盖器：api 启动时注入（读设置里的 collection.user_agent），
# 避免 http.py 反向依赖 settings 的单例。
_UA_PROVIDER = None


def set_global_ua_provider(fn) -> None:
    """注册全局 User-Agent 提供函数（返回字符串或 None）。"""
    global _UA_PROVIDER
    _UA_PROVIDER = fn


def _global_ua() -> str:
    if _UA_PROVIDER is not None:
        try:
            v = _UA_PROVIDER()
            if isinstance(v, str) and v.strip():
                return v.strip()
        except Exception:
            pass
    return DEFAULT_UA


# 公开直播/开播探测/弹幕拉取等高频只读接口禁止携带主号敏感登录态，避免单号被风控踢线 (status_code=8)
SENSITIVE_LOGIN_COOKIE_KEYS = frozenset({
    "sessionid", "sessionid_ss", "sid_tt", "sid_guard", "sid_ucp_v1", "ssid_ucp_v1",
    "uid_tt", "uid_tt_ss", "passport_csrf_token", "passport_csrf_token_default",
    "passport_auth_status", "passport_auth_status_ss", "passport_fe_beating_status",
    "login_time", "store-region", "store-region-src", "d_ticket", "odin_tt",
    "n_mh", "sso_uid_tt", "sso_uid_tt_ss", "toutiao_sso_user", "toutiao_sso_user_ss",
    "passport_assist_user", "is_staff_user", "bd_ticket_guard_client_data",
    "bd_ticket_guard_client_web_domain",
})


def strip_login_cookies(cookies: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """剔除账号登录凭证（sessionid 等），仅保留匿名游客身份（ttwid / msToken 等）。"""
    if not cookies:
        return {}
    return {
        k: v for k, v in cookies.items()
        if str(k or "").strip().lower() not in SENSITIVE_LOGIN_COOKIE_KEYS
    }


def web_headers(cookies: Mapping[str, Any], sig_headers: Mapping[str, str],
                referer: str, ua: Optional[str] = None,
                *, guest: bool = False) -> Dict[str, str]:
    eff_cookies = strip_login_cookies(cookies) if guest else cookies
    h = {"User-Agent": ua or _global_ua(), "Referer": referer,
         "Cookie": cookie_header(eff_cookies),
         "Accept": "application/json, text/plain, */*"}
    h.update(sig_headers)
    return h

# ---------------------------------------------------------------- 账号级独立代理连接池


def get_http_for_account(acct: Any = None) -> DouyinHttp:
    """获取与账号全局绑定的独立代理 DouyinHttp 实例。未设代理时复用默认直连池。"""
    if acct is None:
        return get_http()
    proxy = None
    if hasattr(acct, "get_proxy_url"):
        proxy = acct.get_proxy_url()
    elif isinstance(acct, dict):
        proxy = (acct.get("proxy_url") or "").strip() or None
    else:
        proxy = (getattr(acct, "proxy_url", None) or "").strip() or None

    if not proxy:
        return get_http()

    proxy_key = str(proxy).strip()
    if proxy_key not in _PROXY_HTTP_CACHE:
        _PROXY_HTTP_CACHE[proxy_key] = DouyinHttp(proxy=proxy_key)
    return _PROXY_HTTP_CACHE[proxy_key]
