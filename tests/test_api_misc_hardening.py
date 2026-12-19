# -*- coding: utf-8 -*-
"""api.py 杂项域安全加固回归 (2026-11-06 审计 P1-4/6/8, P2-7/12, P3-4/5/6/12/13/19/22)。

全部离线: 不碰真实网络 (httpx.MockTransport), 不碰生产数据 (DY_CONSOLE_DB
等全部指向 tmp)。覆盖:

* P2-7      LIKE 转义           -> helper + SQL 语义 (% 输入不再全表匹配)
* P1-6/P3-5 插件 http_get      -> 逐跳复检 (302→内网拒/302→公网跟) + 无 jar 持久化
* P3-5      共享池 cookie jar   -> 实测锁定泄漏面 (为什么插件 getter 必须独立 client)
* P1-8      插件代码体扫描      -> scan_plugin_code 分级 / static_check 拦截 /
                                 install_from_market 拒绝 / 警告级放行
* P1-4      installer_owner     -> /api/plugins/install 写归属 + 剥 manifest 伪装键
* P2-12     live_chat_send      -> 闸门 403 / audit_only / 审计不含正文
* P3-4      proxy_stream        -> 302 内网拒 / Content-Length 413 / 并发闸归还
* P3-6      LLM base_url        -> 内网默认 400 / allow_private 放行 / 本机反代豁免锁定
* P3-12/13  GitHub name/ref/subdir 白名单
* P3-19     Content-Disposition 清洗
* P3-22     verify 会话 TTL + 终态单次消费
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from typing import Any, Dict

import httpx
import pytest

from console import api as apimod
from console import verify_official as vo

ADMIN_TOKEN = "misc-hardening-admin-token-0123456789abcdef"


def _hdr() -> Dict[str, str]:
    return {"Authorization": "Bearer " + ADMIN_TOKEN}


class _FakeSettings:
    """端点级单测用的最小 Settings 替身 (只实现 .get)。"""

    def __init__(self, values: Dict[str, Any]) -> None:
        self.values = dict(values)

    def get(self, path: str, default: Any = None) -> Any:
        return self.values.get(path, default)


class _FakeStore:
    """LLMRegistry 单测用的最小 store: 记录 INSERT, 读回给 get_provider。"""

    def __init__(self) -> None:
        self.providers: Dict[str, Dict[str, Any]] = {}

    def query_one(self, sql: str, args: Any = ()) -> Any:
        if "FROM llm_providers" in str(sql):
            row = self.providers.get(str(args[0]))
            return dict(row) if row else None
        return None

    async def submit(self, sql: str, args: Any = ()) -> None:
        if "INSERT INTO llm_providers" in str(sql):
            self.providers[str(args[0])] = {
                "id": str(args[0]), "name": args[1], "kind": args[2],
                "base_url": args[3],
                # get_provider 直接读 r["enabled"]/r.get(...), 缺列会 KeyError。
                "enabled": 1, "created_at": 0, "cooldown_until": None}

    async def flush(self) -> None:
        return None


# ==================================================================== P2-7 LIKE
def test_escape_like_escapes_wildcards():
    """%/_/\\ 三个字符都要转义, 且转义用同一个 ESCAPE 字符。"""
    assert apimod._escape_like("100%") == "100\\%"
    assert apimod._escape_like("peer_uid") == "peer\\_uid"
    assert apimod._escape_like("a\\b") == "a\\\\b"
    # 其它字符不动
    assert apimod._escape_like("abc-123") == "abc-123"


def test_like_escape_sql_semantics_percent_no_longer_matches_all():
    """SQL 语义验证: ``%`` 输入转义前全表匹配 (旧漏洞), 转义后按字面匹配。"""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE t(payload TEXT)")
        conn.executemany("INSERT INTO t VALUES(?)", [
            ('"peer": "100"',), ('"peer": "200"',), ('"peer": "abc"',)])
        # 旧行为 (未转义): peer_uid="%" 匹配全部行 —— 全表扫描 DoS 面。
        n_old = conn.execute(
            "SELECT COUNT(*) FROM t WHERE payload LIKE ?",
            ('%"peer": "' + "%" + '"%',)).fetchone()[0]
        assert n_old == 3
        # 新行为 (转义 + ESCAPE): "%" 按字面匹配, 匹配不到任何行。
        n_new = conn.execute(
            "SELECT COUNT(*) FROM t WHERE payload LIKE ? ESCAPE '\\'",
            ('%"peer": "' + apimod._escape_like("%") + '"%',)).fetchone()[0]
        assert n_new == 0
        # 精确值仍然命中 (不破坏正常查询)。
        n_hit = conn.execute(
            "SELECT COUNT(*) FROM t WHERE payload LIKE ? ESCAPE '\\'",
            ('%"peer": "' + apimod._escape_like("100") + '"%',)).fetchone()[0]
        assert n_hit == 1
    finally:
        conn.close()


def test_like_escape_topic_prefix_keeps_trailing_wildcard():
    """topic 前缀匹配语义: 只转义输入部分, 尾部通配 % 保留。"""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE t(topic TEXT)")
        conn.executemany("INSERT INTO t VALUES(?)", [
            ("plugin.x",), ("plugin.y",), ("im.send.ok",)])
        pattern = apimod._escape_like("plugin.") + "%"
        rows = conn.execute(
            "SELECT topic FROM t WHERE topic LIKE ? ESCAPE '\\'",
            (pattern,)).fetchall()
        assert sorted(r[0] for r in rows) == ["plugin.x", "plugin.y"]
        # 输入里的 % 不会再变成通配符。
        pattern2 = apimod._escape_like("plugin.%") + "%"
        rows2 = conn.execute(
            "SELECT topic FROM t WHERE topic LIKE ? ESCAPE '\\'",
            (pattern2,)).fetchall()
        assert rows2 == []
    finally:
        conn.close()


# ==================================================================== P1-6/P3-5 插件 http_get
def _patch_async_client(monkeypatch, handler) -> None:
    """给 _plugin_http_getter 新建的 httpx.AsyncClient 注入 MockTransport。"""
    transport = httpx.MockTransport(handler)
    real_init = httpx.AsyncClient.__init__

    def patched(self, *a, **kw):
        kw["transport"] = transport
        real_init(self, *a, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", patched)


def test_plugin_http_getter_rejects_redirect_to_internal(monkeypatch):
    """P1-6: 公网 302 → 169.254.169.254 必须被逐跳复检拒绝。"""

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "8.8.8.8":
            return httpx.Response(
                302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, json={"leaked": True})

    _patch_async_client(monkeypatch, handler)
    with pytest.raises(PermissionError):
        asyncio.run(apimod._plugin_http_getter("https://8.8.8.8/x"))


def test_plugin_http_getter_follows_public_redirect(monkeypatch):
    """P1-6: 公网 302 → 公网另一地址, 正常跟随并返回最终响应。

    用字面公网 IP (8.8.8.8/8.8.4.4) 而不是域名: 本机若开着 fake-ip
    代理 DNS, 任何域名字面量都会解析到 198.18.0.0/15 保留段被闸正确
    拒绝 —— 那是闸在干活, 不是被测路径的问题。
    """

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "8.8.8.8":
            return httpx.Response(
                302, headers={"location": "https://8.8.4.4/final"})
        return httpx.Response(200, text="final-body")

    _patch_async_client(monkeypatch, handler)
    r = asyncio.run(apimod._plugin_http_getter("https://8.8.8.8/x"))
    assert r["status"] == 200
    assert "final-body" in r["text"]


def test_plugin_http_getter_rejects_internal_target(monkeypatch):
    """首跳就是内网字面 IP 也拒 (与旧闸一致的基线行为)。"""

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"secret": "metadata"})

    _patch_async_client(monkeypatch, handler)
    with pytest.raises(PermissionError):
        asyncio.run(apimod._plugin_http_getter("http://169.254.169.254/latest/meta-data/"))


def test_plugin_http_getter_no_cross_request_cookies(monkeypatch):
    """P3-5: getter 每次新建无状态 client —— 上一次响应的 Set-Cookie
    不会被带进后续请求 (共享池 jar 持久化的反例)。"""
    seen: list = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("cookie", ""))
        if request.url.path == "/set":
            return httpx.Response(
                200, headers={"set-cookie": "sessionid=LEAKED-SESSION; Path=/"})
        return httpx.Response(200, text="ok")

    _patch_async_client(monkeypatch, handler)
    # 用字面公网 IP 而不是域名: 离线测试里域名解析失败会被 SSRF 闸
    # fail-closed 拒绝 (gaierror), 测到的是闸的兜底而不是 cookie 隔离。
    asyncio.run(apimod._plugin_http_getter("https://8.8.8.8/set"))
    asyncio.run(apimod._plugin_http_getter("https://8.8.8.8/probe"))
    assert "LEAKED-SESSION" not in seen[1]


def test_shared_client_cookie_jar_persists():
    """P3-5 实测锁定: 共享 httpx client 的 cookie jar 会跨请求自动回带
    Set-Cookie —— 这就是插件 getter 不能复用共享池的依据 (回归哨兵)。"""

    async def _run() -> str:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/set":
                return httpx.Response(
                    200, headers={"set-cookie": "sessionid=S3CR3T-DOUYIN; Path=/"})
            return httpx.Response(200, json={"cookie": request.headers.get("cookie", "")})

        transport = httpx.MockTransport(handler)
        # 与 console/http.py DouyinHttp.open() 相同的构造 (默认 cookies=None)。
        async with httpx.AsyncClient(transport=transport,
                                     follow_redirects=True) as cl:
            await cl.get("https://api.douyin.com/set")
            r = await cl.get("https://api.douyin.com/probe")
        return r.json()["cookie"]

    assert "S3CR3T-DOUYIN" in asyncio.run(_run())


# ==================================================================== P1-8 代码体扫描
def test_scan_plugin_code_levels():
    from console.plugin_market import scan_plugin_code
    # 干净源码: 无违规。
    assert scan_plugin_code([
        "import json\n\ndef setup(ctx):\n    return ctx\n"]) == []
    # 拒绝级词表逐个命中。
    for snippet, marker in [
        ("import subprocess\nsubprocess.run('x')", "subprocess"),
        ("import ctypes\nctypes.CDLL('x')", "ctypes"),
        ("x = eval('1+1')", "eval"),
        ("exec('y=2')", "exec"),
        ("m = __import__('os')", "__import__"),
        ("import pickle\npickle.loads(b'')", "pickle"),
        ("import os\nos.system('whoami')", "os.system"),
    ]:
        findings = scan_plugin_code([snippet])
        assert any(f.startswith("block:") and marker in f for f in findings), snippet
    # 中危: import socket / import os 只警告不阻断。
    warns = scan_plugin_code(["import socket\nimport os\ns = socket.socket()\n"])
    assert any(f.startswith("warn:") for f in warns)
    assert not any(f.startswith("block:") for f in warns)


def _market_env(tmp_path, plugin_py: str):
    """临时市场 + imported 层级条目 (install_from_market 对 imported 豁免 AI 研判)。"""
    from console.plugin_market import PluginMarket
    mdir = tmp_path / "market"
    idir = tmp_path / "installed"
    entry = mdir / "imported" / "t1.demo"
    entry.mkdir(parents=True)
    (entry / "manifest.json").write_text(json.dumps({
        "plugin_id": "t1.demo", "name": "t1", "version": "0.1.0",
        "author": "tester", "description": "demo", "entrypoint": "plugin.py",
        "permissions": ["read:store"], "event_subscriptions": [],
    }, ensure_ascii=False), encoding="utf-8")
    (entry / "plugin.py").write_text(plugin_py, encoding="utf-8")
    cfg = {"plugins.market_dir": str(mdir), "plugins.install_dir": str(idir),
           "plugins.trust_source": "any", "plugins.require_ai_review": False}
    return PluginMarket(cfg.get, store=None)


def test_market_static_check_blocks_dangerous_code(tmp_path):
    """P1-8: 代码体含 os.system → static_check 拒绝, install_from_market 拒装。"""
    m = _market_env(tmp_path, "import os\nos.system('whoami')\n")
    chk = m.static_check("t1.demo")
    assert not chk["ok"]
    assert any("代码体扫描拒绝" in e for e in chk["errors"])
    r = m.install_from_market("t1.demo")
    assert r["ok"] is False


def test_market_install_allows_clean_code_but_records_warning(tmp_path):
    """P1-8: 含 import socket 的中危插件放行, 但留下警告记录。"""
    m = _market_env(tmp_path,
                    "import socket\nimport json\n\ndef setup(ctx):\n    return None\n")
    chk = m.static_check("t1.demo")
    assert chk["ok"]
    assert any("代码体扫描警告" in w for w in chk["warnings"])
    r = m.install_from_market("t1.demo")
    assert r["ok"] is True


# ==================================================================== P1-4 installer_owner
def test_install_endpoint_writes_installer_owner_and_strips_spoof(monkeypatch):
    """/api/plugins/install: 归属以当前用户为准; manifest 自带的
    installer_owner 伪装键必须剥除; 匿名 → None (fail-closed)。"""
    from console.auth import current_user_var
    calls: list = []
    seen: Dict[str, Any] = {}

    class _PM:
        records: Dict[str, Any] = {}

        async def install(self, manifest, zip_path=None, enable=False):
            seen["m"] = manifest
            return {"ok": True, "plugin_id": "p1.test"}

        def set_installer_owner(self, pid, owner):
            calls.append((pid, owner))

    monkeypatch.setattr(apimod, "_state", {"plugin_manager": _PM()})

    tok = current_user_var.set({"id": "", "username": "anonymous",
                                "role": "anonymous", "status": "anonymous"})
    try:
        r = asyncio.run(apimod.plugins_install(apimod.PluginInstallIn(
            manifest={"plugin_id": "p1.test", "installer_owner": "attacker"},
            confirm=True)))
    finally:
        current_user_var.reset(tok)
    assert r["ok"] is True
    assert "installer_owner" not in seen["m"]        # 伪装键被剥除
    assert calls and calls[-1] == ("p1.test", None)  # 匿名 → None, 插件侧拒绝

    calls.clear()
    tok = current_user_var.set({"id": "u1", "username": "u1",
                                "role": "user", "status": "active"})
    try:
        asyncio.run(apimod.plugins_install(apimod.PluginInstallIn(
            manifest={"plugin_id": "p1.test"}, confirm=True)))
    finally:
        current_user_var.reset(tok)
    assert calls[-1] == ("p1.test", "u1")            # 真实用户 → 归属 u1


# ==================================================================== P2-12 live_chat_send
def _live_state(tmp_path, settings_values):
    """构造 live_chat_send 端点级测试的隔离 _state (真 Store + 假 Settings)。"""
    from console.store import Store
    st = Store(str(tmp_path / "db.sqlite"))
    return {"store": st, "settings": _FakeSettings(settings_values)}


def test_live_chat_send_blocked_by_gate_without_allow_write(tmp_path, monkeypatch):
    """P2-12: confirm=true 但 security.allow_write 未开 → 403 (闸门层)。"""
    monkeypatch.setattr(apimod, "_state", _live_state(tmp_path, {
        "security.allow_write": False, "im.kill_switch": False,
        "im.allow_protocol_send": True, "live.require_comment_approval": True}))

    class _Acct:
        account_id = "acc1"

    monkeypatch.setattr(apimod, "client_for", lambda *a, **k: (object(), _Acct()))
    with pytest.raises(apimod.HTTPException) as ei:
        asyncio.run(apimod.live_chat_send(
            {"room_id": "123", "text": "hello", "confirm": True}))
    assert ei.value.status_code == 403
    assert ei.value.detail["layer"] == "allow_write"


def test_live_chat_send_is_audit_only_and_never_logs_text(tmp_path, monkeypatch):
    """P2-12: 闸门全开 → 200 但 status=audit_only (不再伪造 sent),
    审计只记 len(text), 正文绝不入库。"""
    st = _live_state(tmp_path, {
        "security.allow_write": True, "im.kill_switch": False,
        "im.allow_protocol_send": True, "live.require_comment_approval": True,
    })["store"]
    monkeypatch.setattr(apimod, "_state", {
        "store": st,
        "settings": _FakeSettings({
            "security.allow_write": True, "im.kill_switch": False,
            "im.allow_protocol_send": True,
            "live.require_comment_approval": True}),
    })

    class _Acct:
        account_id = "acc1"

    monkeypatch.setattr(apimod, "client_for", lambda *a, **k: (object(), _Acct()))

    async def _scenario():
        # Store 的写队列由 start() 启动; 不启动的话 log_event 只进队列,
        # flush()/query() 都读不到行 (IndexError)。
        await st.start()
        resp = await apimod.live_chat_send(
            {"room_id": "123", "text": "SECRET_DANMAKU_TEXT", "confirm": True,
             "account_id": "acc1"})
        await st.flush()
        return resp

    resp = asyncio.run(_scenario())
    assert resp["ok"] is True
    assert resp["status"] == "audit_only"
    rows = st.query(
        "SELECT payload FROM event_log WHERE topic='live.chat_send' "
        "ORDER BY id DESC LIMIT 1")
    payload = json.dumps(json.loads(rows[0]["payload"]), ensure_ascii=False)
    assert "SECRET_DANMAKU_TEXT" not in payload     # 正文不入库
    assert json.loads(rows[0]["payload"])["text_len"] == len("SECRET_DANMAKU_TEXT")


# ==================================================================== P3-4 proxy_stream
def _proxy_http(handler):
    from console.http import DouyinHttp
    h = DouyinHttp()
    h._client = httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                  follow_redirects=True)
    return h


def test_proxy_stream_rejects_redirect_to_internal(monkeypatch):
    """P3-4/P0-3: 公网 302 → 内网必须被逐跳复检拒绝。"""
    monkeypatch.setenv("DY_CONSOLE_TOKEN", ADMIN_TOKEN)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "8.8.8.8":
            return httpx.Response(
                302, headers={"location": "http://127.0.0.1:1635/api/health"})
        return httpx.Response(200, text="secret")

    monkeypatch.setattr(apimod, "_state", {"http": _proxy_http(handler)})
    from fastapi.testclient import TestClient
    client = TestClient(apimod.app)
    resp = client.get("/api/media/proxy_stream",
                      params={"url": "https://8.8.8.8/v.mp4"},
                      headers=_hdr())
    assert resp.status_code == 400


def test_proxy_stream_content_length_cap(monkeypatch):
    """P3-4: Content-Length 超过 512MB → 413, 不建立流。"""
    monkeypatch.setenv("DY_CONSOLE_TOKEN", ADMIN_TOKEN)
    monkeypatch.setattr("console.plugin_host._host_permissions_ok", lambda u: (True, ""))

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={
            "content-length": str(600 * 1024 * 1024)}, content=b"x")

    monkeypatch.setattr(apimod, "_state", {"http": _proxy_http(handler)})
    from fastapi.testclient import TestClient
    client = TestClient(apimod.app)
    resp = client.get("/api/media/proxy_stream",
                      params={"url": "https://v3-dy-y.douyinvod.com/v.mp4"},
                      headers=_hdr())
    assert resp.status_code == 413


def test_proxy_stream_releases_semaphore(monkeypatch):
    """P3-4: 正常流式回传后并发闸必须归还 (泄漏检测)。"""
    monkeypatch.setenv("DY_CONSOLE_TOKEN", ADMIN_TOKEN)
    monkeypatch.setattr("console.plugin_host._host_permissions_ok", lambda u: (True, ""))

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"chunk" * 128)

    monkeypatch.setattr(apimod, "_state", {"http": _proxy_http(handler)})
    from fastapi.testclient import TestClient
    client = TestClient(apimod.app)
    resp = client.get("/api/media/proxy_stream",
                      params={"url": "https://v3-dy-y.douyinvod.com/v.mp4"},
                      headers=_hdr())
    assert resp.status_code == 200
    assert resp.content == b"chunk" * 128
    assert apimod._PROXY_STREAM_SEM._value == apimod._PROXY_STREAM_MAX_CONCURRENCY


# ==================================================================== P3-6 LLM base_url
def test_llm_base_url_private_rejected_by_default(tmp_path, monkeypatch):
    """P3-6: 默认 (allow_private_base_url=false) 内网 base_url 拒绝保存。"""
    from console import cryptobox as cb
    from console.llm_registry import LLMError, LLMRegistry
    saved = cb._BOX
    try:
        reg = LLMRegistry(_FakeStore(), key_path=str(tmp_path / "k.key"))
        with pytest.raises(LLMError):
            asyncio.run(reg.add_provider("x", "http://10.0.0.5/v1",
                                         kind="openai_compatible"))
        with pytest.raises(LLMError):
            asyncio.run(reg.add_provider("y", "http://192.168.1.8:11434/v1",
                                         kind="openai_compatible"))
    finally:
        cb._BOX = saved


def test_llm_base_url_private_allowed_with_switch(tmp_path):
    """P3-6: ai.allow_private_base_url=true 放行 (本地 ollama 场景)。"""
    from console import cryptobox as cb
    from console.llm_registry import LLMRegistry
    saved = cb._BOX
    try:
        reg = LLMRegistry(_FakeStore(), key_path=str(tmp_path / "k.key"),
                          allow_private_base_url=True)
        r = asyncio.run(reg.add_provider("local", "http://10.0.0.5:11434/v1",
                                         kind="openai_compatible"))
        assert r["base_url"] == "http://10.0.0.5:11434/v1"
    finally:
        cb._BOX = saved


def test_llm_local_proxy_exemption_is_intentional(tmp_path):
    """P3-6 锁定既有设计: 127.0.0.1:8761/1635 (本机 DeepSeek 反代) 无条件
    放行 —— 这是启动自动注册 deepseek_proxy 的依赖, 不算缺口。"""
    from console import cryptobox as cb
    from console.llm_registry import LLMRegistry
    saved = cb._BOX
    try:
        reg = LLMRegistry(_FakeStore(), key_path=str(tmp_path / "k.key"))
        r = asyncio.run(reg.add_provider("proxy", "http://127.0.0.1:8761/v1",
                                         kind="openai_compatible"))
        assert r["base_url"] == "http://127.0.0.1:8761/v1"
    finally:
        cb._BOX = saved


# ==================================================================== P3-12/13 GitHub 白名单
def test_github_name_ref_whitelist():
    assert apimod._gh_repo_name_safe("my-repo_1.2")
    assert apimod._gh_repo_name_safe("Repo.Name-3")
    assert not apimod._gh_repo_name_safe("../evil")
    assert not apimod._gh_repo_name_safe("a/b")
    assert not apimod._gh_repo_name_safe("a" * 65)   # 超 64 位
    assert not apimod._gh_repo_name_safe("")
    assert apimod._gh_ref_safe("main")
    assert apimod._gh_ref_safe("v1.2.3-beta")
    assert not apimod._gh_ref_safe("main/../../evil")
    assert not apimod._gh_ref_safe("..")
    assert not apimod._gh_ref_safe("a" * 65)


def test_github_subdir_validation():
    assert apimod._safe_subdir_parts("plugins/demo") == ["plugins", "demo"]
    assert apimod._safe_subdir_parts("/lead/slash") == ["lead", "slash"]
    assert apimod._safe_subdir_parts("a\\..\\b") is None   # 反斜杠归一后拒绝
    assert apimod._safe_subdir_parts("a/../b") is None
    assert apimod._safe_subdir_parts("..") is None
    assert apimod._safe_subdir_parts("") is None


# ==================================================================== P3-19 Content-Disposition
def test_cart_export_filename_sanitizes_room_id(monkeypatch):
    """P3-19: room_id 里的引号/斜杠不再进 Content-Disposition。"""
    from console import live_cart_ranker as lcr

    class _Acct:
        account_id = "a1"

    monkeypatch.setenv("DY_CONSOLE_TOKEN", ADMIN_TOKEN)
    monkeypatch.setattr(apimod, "client_for",
                        lambda *a, **k: (object(), _Acct()))
    monkeypatch.setattr(lcr, "fetch_all_cart_products",
                        lambda *a, **k: {"ok": True, "products": []})
    monkeypatch.setattr(lcr, "generate_cart_csv_content", lambda products: "csv")
    from fastapi.testclient import TestClient
    client = TestClient(apimod.app)
    resp = client.get("/api/live/cart/export",
                      params={"room_id": '12"3/4;5'}, headers=_hdr())
    assert resp.status_code == 200
    cd = resp.headers["content-disposition"]
    assert '12"3' not in cd
    assert "/" not in cd.split("filename=", 1)[1]
    assert "12_3_4_5" in cd


# ==================================================================== P3-22 verify 会话
def test_verify_session_expired_after_ttl():
    """P3-22: 会话超过 10 分钟 → get_by_token 摘除并返回 None。"""
    sess = vo.SliderVerifySession(account_id="a", scene="s")
    vo._BY_TOKEN[sess.session_token] = sess
    try:
        assert vo.get_by_token(sess.session_token) is sess
        sess.created_at = time.time() - 700.0     # > 600s TTL
        assert vo.get_by_token(sess.session_token) is None
        assert sess.session_token not in vo._BY_TOKEN
    finally:
        vo._BY_TOKEN.pop(sess.session_token, None)


def test_verify_session_token_consumed_after_terminal_poll(monkeypatch):
    """P3-22: 终态被 poll 读到一次后 token 失效 (completed 后单次消费),
    URL 里泄漏的 token 无法反复越权 poll/proxy。"""
    from console import accounts as acct_mod

    class _NoAcct:
        def get(self, *_a, **_k):
            return None

        def default(self):
            return None

    # finish() 会尝试把 fp 写回账号库; 测试用不存在的账号 "a" 会 KeyError。
    monkeypatch.setattr(acct_mod, "store", lambda: _NoAcct())
    sess = vo.SliderVerifySession(account_id="a", scene="s")
    vo._BY_TOKEN[sess.session_token] = sess
    try:
        # pending 阶段可反复 poll。
        assert vo.get_by_token(sess.session_token) is sess
        assert sess.poll()["status"] == "idle"
        assert vo.get_by_token(sess.session_token) is sess
        # 完成 → poll 吐出终态 → token 立即失效。
        sess.finish({"fp": "fp1"})
        out = sess.poll()
        assert out["status"] == "success"
        assert out["fp"] == "fp1"
        assert vo.get_by_token(sess.session_token) is None
        assert sess.session_token not in vo._BY_TOKEN
    finally:
        vo._BY_TOKEN.pop(sess.session_token, None)


def test_verify_session_poll_after_consumed_is_rejected():
    """P3-22: 消费后的 token 再走端点级 get_by_token 直接 404/None。"""
    sess = vo.SliderVerifySession(account_id="a", scene="s")
    vo._BY_TOKEN[sess.session_token] = sess
    try:
        sess.cancel("done")
        sess.poll()                                # 消费
        assert vo.get_by_token(sess.session_token) is None
    finally:
        vo._BY_TOKEN.pop(sess.session_token, None)