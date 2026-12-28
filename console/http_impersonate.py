# -*- coding: utf-8 -*-
"""统一 HTTP 指纹伪装层（优先 curl_cffi 真实 Chrome TLS/HTTP2 指纹，自动优雅降级至 httpx / urllib）。"""
from __future__ import annotations

import json as _json
import os as _os
import shutil as _shutil
import ssl
import tempfile as _tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional

_ASCII_CA_BUNDLE: Optional[str] = None


def _get_ascii_ca_bundle() -> Optional[str]:
    """Windows 下中文目录会导致 libcurl (77) 无法加载 certifi 证书，自动复制到 ASCII 临时路径。"""
    global _ASCII_CA_BUNDLE
    if _ASCII_CA_BUNDLE and _os.path.exists(_ASCII_CA_BUNDLE):
        return _ASCII_CA_BUNDLE
    try:
        import certifi
        src = certifi.where()
        if src and not src.isascii():
            dst = _os.path.join(_tempfile.gettempdir(), "douyin_console_cacert.pem")
            if not _os.path.exists(dst) or _os.path.getsize(dst) != _os.path.getsize(src):
                _shutil.copyfile(src, dst)
            _ASCII_CA_BUNDLE = dst
            return dst
    except Exception:
        pass
    return None

try:
    from curl_cffi import requests as _curl_requests
except Exception:
    _curl_requests = None

try:
    import httpx as _httpx
except Exception:
    _httpx = None

DEFAULT_IMPERSONATE = "chrome"
DEFAULT_TIMEOUT = 15.0


def has_curl_cffi() -> bool:
    """检测当前运行环境是否可用 curl_cffi（支持测试动态 monkeypatch）。"""
    return _curl_requests is not None


@dataclass
class ImpersonatedResponse:
    """跨 curl_cffi / httpx / urllib 的统一响应对象。"""

    status_code: int
    content: bytes
    headers: Dict[str, str] = field(default_factory=dict)
    url: str = ""
    backend: str = "urllib"
    encoding: str = "utf-8"

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")

    def json(self) -> Any:
        return _json.loads(self.text)


def _norm_headers(raw_headers: Any) -> Dict[str, str]:
    if not raw_headers:
        return {}
    if isinstance(raw_headers, Mapping):
        return {str(k): str(v) for k, v in raw_headers.items()}
    try:
        return {str(k): str(v) for k, v in dict(raw_headers).items()}
    except Exception:
        return {}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _urllib_sync_request(
    method: str,
    url: str,
    *,
    headers: Optional[Mapping[str, str]] = None,
    params: Optional[Mapping[str, Any]] = None,
    data: Any = None,
    json: Any = None,
    proxy: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT,
    follow_redirects: bool = False,
) -> ImpersonatedResponse:
    req_url = url
    if params:
        qs = urllib.parse.urlencode(list(params.items()), doseq=True)
        sep = "&" if "?" in req_url else "?"
        req_url = f"{req_url}{sep}{qs}"
    req_headers = dict(headers or {})
    body_bytes: Optional[bytes] = None
    if json is not None:
        body_bytes = _json.dumps(json, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
    elif data is not None:
        if isinstance(data, (bytes, bytearray)):
            body_bytes = bytes(data)
        elif isinstance(data, str):
            body_bytes = data.encode("utf-8")
        elif isinstance(data, Mapping):
            body_bytes = urllib.parse.urlencode(list(data.items()), doseq=True).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")

    handlers: list[Any] = [urllib.request.HTTPSHandler(context=ssl.create_default_context())]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))
    if not follow_redirects:
        handlers.append(_NoRedirectHandler())
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(req_url, data=body_bytes, headers=req_headers, method=method.upper())
    try:
        with opener.open(req, timeout=float(timeout)) as resp:
            return ImpersonatedResponse(
                status_code=int(getattr(resp, "status", 200)),
                content=resp.read(),
                headers=_norm_headers(resp.headers),
                url=str(resp.geturl() or req_url),
                backend="urllib",
            )
    except urllib.error.HTTPError as exc:
        return ImpersonatedResponse(
            status_code=int(exc.code),
            content=exc.read() if hasattr(exc, "read") else b"",
            headers=_norm_headers(getattr(exc, "headers", None)),
            url=str(getattr(exc, "url", req_url) or req_url),
            backend="urllib",
        )


def sync_request(
    method: str,
    url: str,
    *,
    headers: Optional[Mapping[str, str]] = None,
    params: Optional[Mapping[str, Any]] = None,
    data: Any = None,
    json: Any = None,
    cookies: Optional[Mapping[str, str]] = None,
    proxy: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT,
    impersonate: Optional[str] = DEFAULT_IMPERSONATE,
    follow_redirects: bool = False,
    trust_env: bool = False,
) -> ImpersonatedResponse:
    """发起同步 HTTP 请求：优先 curl_cffi (Chrome TLS/HTTP2)，否则优雅降级到 httpx / urllib。"""
    meth = (method or "GET").upper()
    hdrs = dict(headers or {})
    if has_curl_cffi() and impersonate:
        sess_kw: Dict[str, Any] = {
            "impersonate": impersonate,
            "timeout": float(timeout),
            "trust_env": bool(trust_env),
            "allow_redirects": bool(follow_redirects),
        }
        ca_bundle = _get_ascii_ca_bundle()
        if ca_bundle:
            sess_kw["verify"] = ca_bundle
        if proxy:
            sess_kw["proxy"] = proxy
        with _curl_requests.Session(**sess_kw) as sess:
            resp = sess.request(
                meth,
                url,
                headers=hdrs or None,
                params=params,
                data=data,
                json=json,
                cookies=dict(cookies) if cookies else None,
            )
            return ImpersonatedResponse(
                status_code=int(resp.status_code),
                content=bytes(resp.content or b""),
                headers=_norm_headers(resp.headers),
                url=str(getattr(resp, "url", url) or url),
                backend="curl_cffi",
            )

    if _httpx is not None:
        cli_kw: Dict[str, Any] = {
            "timeout": float(timeout),
            "trust_env": bool(trust_env),
            "follow_redirects": bool(follow_redirects),
        }
        if proxy:
            cli_kw["proxy"] = proxy
        if cookies:
            cli_kw["cookies"] = dict(cookies)
        with _httpx.Client(**cli_kw) as cli:
            resp = cli.request(meth, url, headers=hdrs or None, params=params, data=data, json=json)
            return ImpersonatedResponse(
                status_code=int(resp.status_code),
                content=bytes(resp.content or b""),
                headers=_norm_headers(resp.headers),
                url=str(getattr(resp, "url", url) or url),
                backend="httpx",
            )

    if cookies and "Cookie" not in hdrs and "cookie" not in hdrs:
        hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    return _urllib_sync_request(
        meth,
        url,
        headers=hdrs,
        params=params,
        data=data,
        json=json,
        proxy=proxy,
        timeout=timeout,
        follow_redirects=follow_redirects,
    )


class _CompatSyncClient:
    """统一同步客户端适配器（屏蔽 curl_cffi.Session 与 httpx.Client 细微参数差异）。"""

    def __init__(self, inner: Any, backend: str) -> None:
        self._inner = inner
        self.backend = backend

    def __enter__(self) -> "_CompatSyncClient":
        self._inner.__enter__()
        return self

    def __exit__(self, *exc_info: Any) -> Any:
        return self._inner.__exit__(*exc_info)

    def close(self) -> None:
        self._inner.close()

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        if self.backend == "curl_cffi" and "follow_redirects" in kwargs:
            kwargs["allow_redirects"] = kwargs.pop("follow_redirects")
        return self._inner.request(method, url, **kwargs)

    def get(self, url: str, **kwargs: Any) -> Any:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Any:
        return self.request("POST", url, **kwargs)


class _CompatAsyncClient:
    """统一异步客户端适配器（屏蔽 curl_cffi.AsyncSession 与 httpx.AsyncClient 细微参数差异）。"""

    def __init__(self, inner: Any, backend: str) -> None:
        self._inner = inner
        self.backend = backend

    async def __aenter__(self) -> "_CompatAsyncClient":
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc_info: Any) -> Any:
        return await self._inner.__aexit__(*exc_info)

    async def aclose(self) -> None:
        if hasattr(self._inner, "aclose"):
            await self._inner.aclose()
        elif hasattr(self._inner, "close"):
            res = self._inner.close()
            if hasattr(res, "__await__"):
                await res

    async def request(self, method: str, url: str, **kwargs: Any) -> Any:
        if self.backend == "curl_cffi" and "follow_redirects" in kwargs:
            kwargs["allow_redirects"] = kwargs.pop("follow_redirects")
        return await self._inner.request(method, url, **kwargs)

    async def get(self, url: str, **kwargs: Any) -> Any:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> Any:
        return await self.request("POST", url, **kwargs)


def sync_client(
    *,
    headers: Optional[Mapping[str, str]] = None,
    cookies: Optional[Mapping[str, str]] = None,
    proxy: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT,
    impersonate: Optional[str] = DEFAULT_IMPERSONATE,
    follow_redirects: bool = False,
    trust_env: bool = False,
) -> _CompatSyncClient:
    """构造同步 HTTP 客户端（默认 trust_env=False, follow_redirects=False）。"""
    if has_curl_cffi() and impersonate:
        kw: Dict[str, Any] = {
            "impersonate": impersonate,
            "timeout": float(timeout),
            "trust_env": bool(trust_env),
            "allow_redirects": bool(follow_redirects),
        }
        if headers:
            kw["headers"] = dict(headers)
        if cookies:
            kw["cookies"] = dict(cookies)
        if proxy:
            kw["proxy"] = proxy
        return _CompatSyncClient(_curl_requests.Session(**kw), backend="curl_cffi")
    if _httpx is None:
        raise RuntimeError("Neither curl_cffi nor httpx is installed")
    kw = {
        "timeout": float(timeout),
        "trust_env": bool(trust_env),
        "follow_redirects": bool(follow_redirects),
    }
    if headers:
        kw["headers"] = dict(headers)
    if cookies:
        kw["cookies"] = dict(cookies)
    if proxy:
        kw["proxy"] = proxy
    return _CompatSyncClient(_httpx.Client(**kw), backend="httpx")


def async_client(
    *,
    headers: Optional[Mapping[str, str]] = None,
    cookies: Optional[Mapping[str, str]] = None,
    proxy: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT,
    impersonate: Optional[str] = DEFAULT_IMPERSONATE,
    follow_redirects: bool = False,
    trust_env: bool = False,
) -> _CompatAsyncClient:
    """构造异步 HTTP 客户端（优先 curl_cffi.AsyncSession，降级 httpx.AsyncClient；严格 trust_env=False, follow_redirects=False）。"""
    if has_curl_cffi() and impersonate:
        kw: Dict[str, Any] = {
            "impersonate": impersonate,
            "timeout": float(timeout),
            "trust_env": bool(trust_env),
            "allow_redirects": bool(follow_redirects),
        }
        if headers:
            kw["headers"] = dict(headers)
        if cookies:
            kw["cookies"] = dict(cookies)
        if proxy:
            kw["proxy"] = proxy
        return _CompatAsyncClient(_curl_requests.AsyncSession(**kw), backend="curl_cffi")
    if _httpx is None:
        raise RuntimeError("Neither curl_cffi nor httpx is installed")
    kw = {
        "timeout": float(timeout),
        "trust_env": bool(trust_env),
        "follow_redirects": bool(follow_redirects),
    }
    if headers:
        kw["headers"] = dict(headers)
    if cookies:
        kw["cookies"] = dict(cookies)
    if proxy:
        kw["proxy"] = proxy
    return _CompatAsyncClient(_httpx.AsyncClient(**kw), backend="httpx")
