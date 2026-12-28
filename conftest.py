"""pytest 全局夹具：默认禁止测试访问真实网络。

约定：
- 需要真实外网的用例加 ``@pytest.mark.network``，``pytest.ini`` 默认 deselect；
- 其余用例若访问非本机地址立即失败，避免测试意外打真实接口；
- 本机回环地址放行，便于本地临时服务端口测试。

拦截面 (2026-11 补齐)
----------------------
只拦 ``httpx`` 是不够的 —— 测试进程还有三条能绕开 httpx 传输层直接出网的
路径，漏掉任何一条，"离线测试"就只是假象：

1. ``requests``          —— 同步库 (``requests.get`` / ``requests.Session.get``)；
2. ``curl_cffi``         —— 同步 + 异步 (``Session.request`` / ``AsyncSession.request``)；
3. ``websockets``        —— ``websockets.connect`` / ``websockets.client.connect``
   (CDP 调试通道与 IM 长连接都走它, URL 是第一个位置参数, 可能是 ws:// 或 wss://)。

三条与 httpx 共用同一套放行规则：只放行 ``_LOCAL_HOSTS``，其余抛 RuntimeError。
"""
from __future__ import annotations

import os
import warnings
from typing import Any, Callable

import pytest

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


def _is_local_url(url: Any) -> bool:
    raw = str(url)
    rest = raw.split("://", 1)[1] if "://" in raw else raw
    authority = rest.split("/", 1)[0].rsplit("@", 1)[-1]
    if authority.startswith("["):
        host = authority.split("]", 1)[0].strip("[]")
    elif ":" in authority:
        host = authority.split(":", 1)[0]
    else:
        host = authority
    return host.strip().lower() in _LOCAL_HOSTS


def _block(where: str, url: Any) -> None:
    raise RuntimeError(
        "测试默认禁止访问真实网络（%s）：%s；"
        "确需真实网络请标记 @pytest.mark.network" % (where, url)
    )


def _guard_url(where: str, url: Any) -> None:
    if not _is_local_url(url):
        _block(where, url)


def _pick_url(args: tuple, kwargs: dict, url_index: int) -> Any:
    """从调用实参里取出目标 URL。

    ``url_index`` 是"绑定方法"形态下 URL 的位置 (self 不计入), 形参
    ``method``/``url`` 走关键字传入时以关键字为准。
    """
    url = kwargs.get("url")
    if url is None and len(args) > url_index:
        url = args[url_index]
    return url if url is not None else ""


def _sync_guard(where: str, orig: Callable, url_index: int) -> Callable:
    def _guard(*args, **kwargs):
        _guard_url(where, _pick_url(args, kwargs, url_index))
        return orig(*args, **kwargs)
    return _guard


def _async_guard(where: str, orig: Callable, url_index: int) -> Callable:
    async def _guard(*args, **kwargs):
        _guard_url(where, _pick_url(args, kwargs, url_index))
        return await orig(*args, **kwargs)
    return _guard


def _guard_requests(monkeypatch) -> None:
    """拦截 requests (同步)。

    ``requests`` 不在依赖清单里 (装了也可能没装), 所以装不上就直接跳过 ——
    但代码路径要留着, 否则哪天把 requests 加回依赖就又漏了。
    """
    try:
        import requests
    except Exception:
        return
    # 模块级 API: requests.get(url, ...) —— URL 是第 0 个位置参数。
    for name in ("get", "post", "put", "delete", "head", "patch", "options"):
        orig = getattr(requests, name, None)
        if orig is None:
            continue
        monkeypatch.setattr(
            requests, name, _sync_guard("requests %s" % name, orig, 0))
    # Session 方法: requests.Session.get(self, url, ...) —— URL 是第 1 个位置参数。
    for name in ("get", "post", "put", "delete", "head", "patch", "options"):
        orig = getattr(requests.Session, name, None)
        if orig is None:
            continue
        monkeypatch.setattr(
            requests.Session, name,
            _sync_guard("requests.Session.%s" % name, orig, 1))
    # Session.request(self, method, url, ...) —— requests 全部动词的最终出口。
    orig = getattr(requests.sessions.Session, "request", None)
    if orig is not None:
        monkeypatch.setattr(
            requests.sessions.Session, "request",
            _sync_guard("requests.Session.request", orig, 2))


def _guard_curl_cffi(monkeypatch) -> None:
    """拦截 curl_cffi (同步 + 异步)。

    ``Session.request`` / ``AsyncSession.request`` 是 curl_cffi 的唯一出口:
    ``Session.get`` / ``AsyncSession.post`` / 模块级 ``get`` 全都转调它。
    """
    try:
        from curl_cffi import requests as cffi_requests
    except Exception:
        return
    orig_sync = getattr(cffi_requests.Session, "request", None)
    if orig_sync is not None:
        monkeypatch.setattr(
            cffi_requests.Session, "request",
            _sync_guard("curl_cffi 同步", orig_sync, 2))
    orig_async = getattr(cffi_requests.AsyncSession, "request", None)
    if orig_async is not None:
        monkeypatch.setattr(
            cffi_requests.AsyncSession, "request",
            _async_guard("curl_cffi 异步", orig_async, 2))


def _guard_websockets(monkeypatch) -> None:
    """拦截 websockets.connect (ws:// / wss://)。

    ``connect`` 是个类 (既能 ``await`` 也能 ``async with``), 直接换成普通
    函数会破坏这些用法, 所以改为**在构造时校验 URI**: 校验放在 ``__init__``
    里, 对象本身仍然是原来那个类, 语义完全不变, 且连接动作发生在校验之后。
    """
    try:
        import websockets
    except Exception:
        return
    seen = set()

    def _patch(cls, where: str) -> None:
        if cls is None or id(cls) in seen:
            return
        seen.add(id(cls))
        orig_init = cls.__init__

        def guarded_init(self, uri, *args, **kwargs):
            _guard_url(where, uri)
            return orig_init(self, uri, *args, **kwargs)
        monkeypatch.setattr(cls, "__init__", guarded_init)

    # 现行入口: websockets.connect (17.x 起是 websockets.asyncio.client.connect)
    _patch(getattr(websockets, "connect", None), "websockets.connect")
    # 旧版入口: websockets.client.connect -> websockets.legacy.client.Connect。
    # 直接取 legacy 类, 避开 14+ 的 deprecated alias (取它会打 DeprecationWarning)。
    legacy_cls = None
    with warnings.catch_warnings():
        # websockets 14+ 把 legacy 包标记为弃用, 这里只是取它的 connect 类
        warnings.simplefilter("ignore")
        for mod_name in ("websockets.legacy.client", "websockets.client"):
            try:
                mod = __import__(mod_name, fromlist=["connect"])
            except Exception:
                continue
            legacy_cls = getattr(mod, "connect", None)
            if legacy_cls is not None:
                break
    _patch(legacy_cls, "websockets.client.connect")


@pytest.fixture(autouse=True)
def offline_guard(request, monkeypatch):
    """拦截 httpx / requests / curl_cffi / websockets 的出网, 非本机请求一律失败。"""
    if request.node.get_closest_marker("network") is not None:
        return
    httpx = pytest.importorskip("httpx")

    orig_sync = httpx.HTTPTransport.handle_request
    orig_async = httpx.AsyncHTTPTransport.handle_async_request

    def guard_sync(self, request):
        if not _is_local_url(request.url):
            _block("httpx 同步", request.url)
        return orig_sync(self, request)

    async def guard_async(self, request):
        if not _is_local_url(request.url):
            _block("httpx 异步", request.url)
        return await orig_async(self, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", guard_sync)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", guard_async)

    _guard_requests(monkeypatch)
    _guard_curl_cffi(monkeypatch)
    _guard_websockets(monkeypatch)


def normalize_lexical_path(raw: Any) -> str:
    """纯字符串路径规范化（防 \\\\?\\ 前缀、.. 跳转与 8.3 ~ 短名绕过红线校验）。"""
    text = str(raw or "").strip().replace("/", "\\")
    for prefix in ("\\\\?\\", "\\\\.\\", "\\??\\"):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    if os.name == "nt":
        if len(text) < 3 or not text[0].isalpha() or text[1:3] != ":\\":
            text = os.path.abspath(text)
        drive = text[0].upper()
        parts = []
        for part in text[3:].split("\\"):
            if not part or part == ".":
                continue
            if part == "..":
                if parts:
                    parts.pop()
                continue
            if "~" in part:
                raise RuntimeError(f"测试路径含 8.3 短名符号 '~'，无法做红线判定: {raw}")
            cleaned = part.rstrip(". ")
            if cleaned:
                parts.append(cleaned)
        return f"{drive}:\\" + "\\".join(parts).upper()
    posix_text = text.replace("\\", "/")
    if any("~" in part for part in posix_text.split("/")):
        raise RuntimeError(f"测试路径含 8.3 短名符号 '~'，无法做红线判定: {raw}")
    return os.path.normpath(os.path.abspath(posix_text))


def assert_not_production_data_path(raw: Any) -> None:
    """红线守卫：拒绝任何测试环境变量指向仓库真实生产数据目录 console/data。"""
    if not raw:
        return
    repo_root = os.path.dirname(os.path.abspath(__file__))
    prod_root = normalize_lexical_path(os.path.join(repo_root, "console", "data"))
    cand = normalize_lexical_path(raw)
    sep = "\\" if os.name == "nt" else "/"
    if cand == prod_root or cand.startswith(prod_root + sep):
        raise RuntimeError(f"拒绝在测试中访问仓库生产数据目录: {raw}")


@pytest.fixture(scope="session", autouse=True)
def _isolate_default_data_dir(tmp_path_factory):
    """默认将 SQLite 数据库隔离到临时目录，防止未手动 mock DB 的测试污染生产库。"""
    for env_key in ("DY_CONSOLE_DB", "DY_DATA_DIR"):
        if os.environ.get(env_key):
            assert_not_production_data_path(os.environ.get(env_key))
    if os.environ.get("DY_CONSOLE_DB"):
        yield
        return
    data_dir = tmp_path_factory.mktemp("console_test_data")
    db_file = data_dir / "console.db"
    mp = pytest.MonkeyPatch()
    mp.setenv("DY_CONSOLE_DB", str(db_file))
    try:
        try:
            from console.user_auth import init_user_db

            had_init_pwd = "DY_ADMIN_INITIAL_PASSWORD" in os.environ
            if not had_init_pwd:
                os.environ["DY_ADMIN_INITIAL_PASSWORD"] = "admin123456"
            try:
                init_user_db()
            finally:
                if not had_init_pwd:
                    os.environ.pop("DY_ADMIN_INITIAL_PASSWORD", None)
        except Exception:
            pass
        yield db_file
    finally:
        mp.undo()

