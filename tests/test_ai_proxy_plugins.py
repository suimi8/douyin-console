# -*- coding: utf-8 -*-
"""内置 AI 反代插件 (claude.free.proxy / mistral.pool.proxy / deepseek.web.proxy) 综合测试：

覆盖：
1. Manifest 校验与仓库隐私数据卫生（market 中绝不含个人私有文件）。
2. PluginManager 真实加载、启用、面板解析、停用生命周期（覆盖全部 3 个 AI 反代插件）。
3. 零信任中间件 + FastAPI 路由双重 RBAC 门禁：
   - 普通用户放行共享反代端点（含 DeepSeek status/models/chat/search）；
   - 普通用户调用所有管理员专属端点均返回 403 ADMIN_REQUIRED（含 DeepSeek admin 集群配置与同步底座）；
   - Claude /v1/tools/fetch 对内网/回环/元数据 URL 执行 SSRF 拦截；
   - LLMRegistry 本地回环反代端口 8761 / 8787 / 8799 白名单放行。
4. 真实 Node.js Sidecar 端到端冒烟（隔离临时数据目录 + 随机空闲端口 + 干净退出）：
   - Claude Sidecar: start -> /readyz -> /v1/models -> /v1/keys -> stop
   - Mistral Sidecar: start (reverse_proxy + gui) -> /health -> /v1/models ->
     /api/overview -> /api/accounts/import -> /mcp tools/list -> stop
"""
from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from console import api as apimod
from console.ai_proxy_manager import ClaudeSidecar, MistralSidecar, MuseSidecar
from console.routes.ai_proxies import _rewrite_muse_media_urls
from console.auth import _verify_zero_trust_access
from console.events import EventBus
from console.llm_registry import validate_base_url
from console.plugin_host import PluginManager
from console.plugin_manifest import validate_manifest
from console.settings import Settings
from console.store import Store


class _FakeSupervisor:
    stats: dict = {}

    @staticmethod
    def spawn(*a: Any, **k: Any) -> None:
        return None

    @staticmethod
    async def stop_one(*a: Any, **k: Any) -> None:
        return None

    def status(self) -> Dict[str, Any]:
        return {}

    def get(self, *_a: Any, **_k: Any) -> None:
        return None

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGINS_ROOT = REPO_ROOT / "console" / "plugins"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _has_node_undici() -> bool:
    import shutil

    if not shutil.which("node"):
        return False
    return (
        (PLUGINS_ROOT / "installed" / "node_modules" / "undici").is_dir()
        or (REPO_ROOT / "console" / "data" / "plugins" / "node_modules" / "undici").is_dir()
    )


def test_manifests_valid_and_no_private_data_in_market() -> None:
    forbidden = {
        "accounts.json",
        "config.json",
        "cards.txt",
        "feimao_tokens.txt",
        "proxy_key.txt",
        "usage_stats.json",
        "batch_results.json",
    }
    buckets = ["market"]
    if (PLUGINS_ROOT / "installed").is_dir():
        buckets.append("installed")
    for bucket in buckets:
        for slug in (
            "live-ops-suite",
            "commerce-insights-suite",
            "douyin-engagement-suite",
            "growth-outbound-suite",
            "ai-proxy-hub",
        ):
            mpath = PLUGINS_ROOT / bucket / slug / "manifest.json"
            assert mpath.is_file(), f"缺少 manifest: {mpath}"
            data = json.loads(mpath.read_text(encoding="utf-8"))
            res = validate_manifest(data)
            assert res.ok, f"{bucket}/{slug} manifest 校验失败: {res.errors}"
            assert not res.errors
            assert not res.warnings

    for engine in ("claude", "mistral", "muse"):
        rt = PLUGINS_ROOT / "market" / "ai-proxy-hub" / "runtime" / engine
        assert rt.is_dir(), f"缺少 ai-proxy-hub/runtime/{engine}"
        for f in rt.iterdir():
            assert f.name not in forbidden and f.name not in {"api_key", "keys.json", "requests.db", "data"}, (
                f"market/ai-proxy-hub/runtime/{engine} 不应包含私有数据文件 {f.name}"
            )


def test_llm_registry_allows_local_plugin_proxy_ports() -> None:
    assert validate_base_url("http://127.0.0.1:8761/v1", allow_private=False) == "http://127.0.0.1:8761/v1"
    assert validate_base_url("http://127.0.0.1:8787/v1", allow_private=False) == "http://127.0.0.1:8787/v1"
    assert validate_base_url("http://127.0.0.1:8799/v1", allow_private=False) == "http://127.0.0.1:8799/v1"
    assert validate_base_url("http://127.0.0.1:18610/v1", allow_private=False) == "http://127.0.0.1:18610/v1"


def test_zero_trust_rbac_split() -> None:
    regular_user = {"id": "u_vip0", "username": "alice", "role": "user"}
    admin_user = {"id": "u_admin", "username": "root", "role": "admin"}

    shared_paths = [
        ("GET", "/api/ai_proxies/status"),
        ("GET", "/api/ai_proxies/claude/status"),
        ("POST", "/api/ai_proxies/claude/start"),
        ("GET", "/api/ai_proxies/claude/v1/models"),
        ("POST", "/api/ai_proxies/claude/v1/chat/completions"),
        ("GET", "/api/ai_proxies/claude/v1/accounts"),
        ("GET", "/api/ai_proxies/claude/v1/keys"),
        ("GET", "/api/ai_proxies/claude/v1/usage"),
        ("GET", "/api/ai_proxies/mistral/status"),
        ("POST", "/api/ai_proxies/mistral/start"),
        ("GET", "/api/ai_proxies/mistral/v1/models"),
        ("POST", "/api/ai_proxies/mistral/v1/chat/completions"),
        ("GET", "/api/ai_proxies/mistral/accounts"),
        ("GET", "/api/ai_proxies/mistral/usage"),
        ("GET", "/api/ai_proxies/deepseek/status"),
        ("GET", "/api/ai_proxies/deepseek/v1/models"),
        ("POST", "/api/ai_proxies/deepseek/v1/chat/completions"),
        ("POST", "/api/ai_proxies/deepseek/v1/tools/search"),
        ("DELETE", "/api/ai_proxies/deepseek/credentials/c1"),
        ("POST", "/api/ai_proxies/deepseek/credentials/c1/probe"),
        ("GET", "/api/ai_proxies/muse/status"),
        ("GET", "/api/ai_proxies/muse/v1/models"),
        ("POST", "/api/ai_proxies/muse/v1/chat/completions"),
        ("POST", "/api/ai_proxies/muse/v1/images/generations"),
        ("POST", "/api/ai_proxies/muse/v1/videos"),
        ("GET", "/api/ai_proxies/muse/v1/media/img_abc.png"),
    ]
    for method, path in shared_paths:
        ok, _, _ = _verify_zero_trust_access(regular_user, method, path)
        assert ok, f"普通用户应允许访问共享反代路由: {method} {path}"

    admin_only_paths = [
        # Claude admin-only
        ("GET", "/api/ai_proxies/claude/admin/version"),
        ("POST", "/api/ai_proxies/claude/admin/version/check"),
        ("POST", "/api/ai_proxies/claude/admin/version/install"),
        ("POST", "/api/ai_proxies/claude/admin/cfverify/batch"),
        ("GET", "/api/ai_proxies/claude/admin/cfverify/f1/state"),
        ("POST", "/api/ai_proxies/claude/admin/cfverify/f1/cancel"),
        ("POST", "/api/ai_proxies/claude/admin/accounts/a1/cf-verify"),
        ("POST", "/api/ai_proxies/claude/admin/accounts/a1/cfverify"),
        ("POST", "/api/ai_proxies/claude/admin/accounts/a1/open-web"),
        ("POST", "/api/ai_proxies/claude/admin/sync-llm"),
        ("POST", "/api/ai_proxies/claude/admin/import-local"),
        # Mistral admin-only
        ("GET", "/api/ai_proxies/mistral/admin/cards"),
        ("POST", "/api/ai_proxies/mistral/admin/cards"),
        ("GET", "/api/ai_proxies/mistral/admin/mail/tokens"),
        ("POST", "/api/ai_proxies/mistral/admin/mail/tokens"),
        ("POST", "/api/ai_proxies/mistral/admin/mail/tokens/test"),
        ("GET", "/api/ai_proxies/mistral/admin/register"),
        ("POST", "/api/ai_proxies/mistral/admin/register"),
        ("GET", "/api/ai_proxies/mistral/admin/register/job1"),
        ("POST", "/api/ai_proxies/mistral/admin/register/job1/stop"),
        ("POST", "/api/ai_proxies/mistral/admin/run"),
        ("GET", "/api/ai_proxies/mistral/admin/tasks"),
        ("GET", "/api/ai_proxies/mistral/admin/tasks/t1/stream"),
        ("POST", "/api/ai_proxies/mistral/admin/tasks/t1/stop"),
        ("GET", "/api/ai_proxies/mistral/admin/results"),
        ("GET", "/api/ai_proxies/mistral/admin/logs"),
        ("GET", "/api/ai_proxies/mistral/admin/logs/reg_1.log"),
        ("GET", "/api/ai_proxies/mistral/admin/configs"),
        ("GET", "/api/ai_proxies/mistral/admin/config/detail"),
        ("POST", "/api/ai_proxies/mistral/admin/config/save"),
        ("POST", "/api/ai_proxies/mistral/admin/mcp"),
        ("POST", "/api/ai_proxies/mistral/admin/sync-llm"),
        ("POST", "/api/ai_proxies/mistral/admin/import-local"),
        # DeepSeek admin-only
        ("POST", "/api/ai_proxies/deepseek/admin/proxy-config"),
        ("POST", "/api/ai_proxies/deepseek/admin/sync-llm"),
        # Muse admin-only
        ("GET", "/api/ai_proxies/muse/admin/config"),
        ("POST", "/api/ai_proxies/muse/admin/config"),
        ("GET", "/api/ai_proxies/muse/admin/accounts"),
        ("POST", "/api/ai_proxies/muse/admin/accounts"),
        ("DELETE", "/api/ai_proxies/muse/admin/accounts/acc1"),
        ("GET", "/api/ai_proxies/muse/admin/keys"),
        ("POST", "/api/ai_proxies/muse/admin/keys"),
        ("GET", "/api/ai_proxies/muse/admin/extension.zip"),
        ("POST", "/api/ai_proxies/muse/admin/sync-llm"),
        ("POST", "/api/ai_proxies/muse/admin/import-local"),
        # Plugin global governance admin-only
        ("POST", "/api/plugins/ai.proxy.hub/admin/policy"),
        ("POST", "/api/plugins/ai.proxy.hub/reload"),
        ("POST", "/api/plugins/ai.proxy.hub/upgrade"),
        ("POST", "/api/plugins/install"),
        ("POST", "/api/plugins/import/local"),
        ("POST", "/api/plugins/scaffold"),
    ]
    for method, path in admin_only_paths:
        ok_u, _, code_u = _verify_zero_trust_access(regular_user, method, path)
        assert not ok_u and code_u == "ADMIN_REQUIRED", f"普通用户必须被拒绝: {method} {path}"
        ok_a, _, _ = _verify_zero_trust_access(admin_user, method, path)
        assert ok_a, f"管理员应允许访问: {method} {path}"


def test_fastapi_routes_rbac_and_ssrf_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DY_CONSOLE_AUTH", "0")
    monkeypatch.setenv("DY_DISABLE_SINGLETON_LOCK", "1")
    monkeypatch.setenv("DY_CONSOLE_NO_BRIDGE", "1")

    # 模拟普通登录用户
    monkeypatch.setattr(
        apimod,
        "_current_user",
        lambda req: {"id": "u_regular", "username": "bob", "role": "user"},
    )

    client = TestClient(apimod.app)
    # 共享状态接口对普通用户返回 200
    r_c = client.get("/api/ai_proxies/claude/status")
    assert r_c.status_code == 200
    assert r_c.json()["is_admin"] is False

    r_m = client.get("/api/ai_proxies/mistral/status")
    assert r_m.status_code == 200
    assert r_m.json()["is_admin"] is False

    r_d = client.get("/api/ai_proxies/deepseek/status")
    assert r_d.status_code == 200
    assert r_d.json()["ok"] is True
    assert r_d.json()["is_admin"] is False

    r_dm = client.get("/api/ai_proxies/deepseek/v1/models")
    assert r_dm.status_code == 200
    assert any(m["id"] == "default" for m in r_dm.json().get("data", []))

    r_mu = client.get("/api/ai_proxies/muse/status")
    assert r_mu.status_code == 200
    mu_body = r_mu.json()
    assert mu_body["ok"] is True and mu_body["is_admin"] is False
    # 非管理员必须剔除宿主机路径与敏感配置
    assert "data_dir" not in mu_body and "chromium_detected" not in mu_body and "config" not in mu_body

    r_mum = client.get("/api/ai_proxies/muse/v1/models")
    assert r_mum.status_code == 200
    assert any(m["id"] == "muse-chat" for m in r_mum.json().get("data", []))

    # 普通用户访问 Muse 管理员路由返回 403
    for method, path in (
        ("POST", "/api/ai_proxies/muse/start"),
        ("POST", "/api/ai_proxies/muse/stop"),
        ("GET", "/api/ai_proxies/muse/admin/config"),
        ("POST", "/api/ai_proxies/muse/admin/config"),
        ("GET", "/api/ai_proxies/muse/admin/accounts"),
        ("POST", "/api/ai_proxies/muse/admin/accounts"),
        ("POST", "/api/ai_proxies/muse/admin/sync-llm"),
        ("POST", "/api/ai_proxies/muse/admin/import-local"),
    ):
        resp = client.request(method, path)
        assert resp.status_code == 403, f"Muse admin route must deny regular user: {method} {path}"

    # 普通用户访问管理员专属路由均 403
    for method, path in (
        ("GET", "/api/ai_proxies/claude/admin/version"),
        ("POST", "/api/ai_proxies/claude/admin/version/check"),
        ("POST", "/api/ai_proxies/claude/admin/version/install"),
        ("POST", "/api/ai_proxies/claude/admin/cfverify/batch"),
        ("POST", "/api/ai_proxies/claude/admin/accounts/a1/cf-verify"),
        ("POST", "/api/ai_proxies/claude/admin/accounts/a1/cfverify"),
        ("POST", "/api/ai_proxies/claude/admin/accounts/a1/open-web"),
        ("POST", "/api/ai_proxies/claude/v1/accounts/a1/cf-verify"),
        ("POST", "/api/ai_proxies/claude/v1/accounts/a1/cfverify"),
        ("POST", "/api/ai_proxies/claude/v1/accounts/a1/open-web"),
        ("GET", "/api/ai_proxies/mistral/admin/cards"),
        ("POST", "/api/ai_proxies/mistral/admin/cards"),
        ("GET", "/api/ai_proxies/mistral/admin/mail/tokens"),
        ("POST", "/api/ai_proxies/mistral/admin/register"),
        ("POST", "/api/ai_proxies/mistral/admin/run"),
        ("POST", "/api/ai_proxies/mistral/admin/mcp"),
        ("POST", "/api/ai_proxies/deepseek/admin/proxy-config"),
        ("POST", "/api/ai_proxies/deepseek/admin/sync-llm"),
    ):
        r = client.request(method, path, json={})
        assert r.status_code == 403, f"预期 403，实际 {r.status_code}: {method} {path} -> {r.text}"

    # SSRF 拦截：/claude/v1/tools/fetch 阻断回环、云元数据与非 HTTP 协议
    for bad_url in (
        "http://127.0.0.1:8848/api/health",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/secret",
        "file:///C:/Windows/win.ini",
    ):
        r = client.post("/api/ai_proxies/claude/v1/tools/fetch", json={"url": bad_url})
        assert r.status_code in (400, 403), f"SSRF 未拦截 {bad_url}: {r.status_code} {r.text}"


def test_plugin_manager_lifecycle_for_all_consolidated_suites(tmp_path: Path) -> None:
    async def _run() -> None:
        st = Store(str(tmp_path / "test.db"))
        await st.start()
        try:
            sg = Settings(st).load()
            bus = EventBus(maxlen=64)
            sup = _FakeSupervisor()
            # 直接对仓库受跟踪的 market/ 套件运行宿主加载生命周期，确保在 CI 洁净检出（无 gitignored installed/）下同样稳定通过
            pm = PluginManager(st, sg, bus, sup, install_dir=str(PLUGINS_ROOT / "market"))
            expected_ids = (
                "live.ops.suite",
                "commerce.insights.suite",
                "douyin.engagement.suite",
                "growth.outbound.suite",
                "ai.proxy.hub",
                "xhs.ops.suite",
                "bilibili.ops.suite",
                "video.auto.editor",
                "media.image.toolkit",
                "douyin.ecommerce.suite",
                "agent.reach.radar",
                "multi.platform.publisher",
            )
            found_ids = {d.get("plugin_id") for d in pm.discover() if d.get("plugin_id")}
            for pid in expected_ids:
                assert pid in found_ids, f"缺少合并后的官方插件: {pid}"
            assert len(found_ids) == len(expected_ids), f"预期严格 {len(expected_ids)} 个官方插件，实际: {sorted(found_ids)}"

            for pid in expected_ids:
                await pm.load(pid)
                await pm.enable(pid)
                rec = pm.get_record(pid)
                assert rec is not None and rec.enabled is True
                panels_res = await pm.resolve_panels(pid)
                assert panels_res["ok"] is True
                assert len(panels_res["panels"]) >= 1
                for comp in panels_res["panels"][0]["components"]:
                    assert comp.get("error") is None, comp
                # 验证合并后的动作透传不丢失
                if pid == "live.ops.suite":
                    assert callable(getattr(rec.instance, "action_get_state", None))
                    assert callable(getattr(rec.instance, "kpi_pushed_count", None))
                elif pid == "douyin.engagement.suite":
                    assert callable(getattr(rec.instance, "action_get_active_rooms", None))
                elif pid == "commerce.insights.suite":
                    assert callable(getattr(rec.instance, "kpi_balance", None))
                elif pid == "video.auto.editor":
                    assert callable(getattr(rec.instance, "kpi_projects", None))
                await pm.disable(pid)
                assert pm.get_record(pid).enabled is False
        finally:
            await st.close()

    asyncio.run(_run())


def test_multitenant_plugin_governance_and_market_lifecycle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """全面验证双层多租户插件治理：
    1. 普通用户初始已装插件为空，且市场可见全部 5 个官方套件；
    2. 普通用户可自行安装、停用、启用、删除与重新安装，租户间与管理员完全隔离，且绝不删宿主机文件；
    3. 管理员拥有最高权限：全局禁用普通用户策略后，普通用户无法安装/启用/访问，且无权篡改策略；
    4. 管理员可全局卸载（删独立临时目录文件）并从市场一键重新安装恢复。
    """
    import httpx
    import shutil

    monkeypatch.setenv("DY_CONSOLE_AUTH", "0")
    monkeypatch.setenv("DY_DISABLE_SINGLETON_LOCK", "1")
    monkeypatch.setenv("DY_CONSOLE_NO_BRIDGE", "1")

    iso_inst = tmp_path / "installed"
    iso_inst.mkdir(parents=True, exist_ok=True)
    for slug in (
        "live-ops-suite",
        "commerce-insights-suite",
        "douyin-engagement-suite",
        "growth-outbound-suite",
        "ai-proxy-hub",
        "xhs-ops-suite",
        "bilibili-ops-suite",
        "video-auto-editor",
    ):
        shutil.copytree(PLUGINS_ROOT / "market" / slug, iso_inst / slug)

    current_actor = {"id": "u_alice", "username": "alice", "role": "user"}
    monkeypatch.setattr(apimod, "_current_user", lambda _req: dict(current_actor))

    async def _run() -> None:
        st = Store(str(tmp_path / "test_console.db"))
        await st.start()
        pm = None
        try:
            sg = Settings(st).load()
            await sg.set("plugins.install_dir", str(iso_inst), by="api")
            await sg.set("plugins.market_dir", str(PLUGINS_ROOT / "market"), by="api")
            bus = EventBus(maxlen=64)
            sup = _FakeSupervisor()
            pm = PluginManager(st, sg, bus, sup, install_dir=str(iso_inst))
            await pm.load_all(enable_db_state=False)
            for pid in (*apimod._OFFICIAL_SUITE_IDS, "video.auto.editor"):
                if pm.get_record(pid) is not None and not pm.get_record(pid).enabled:
                    await pm.enable(pid)
            await apimod._seed_official_market_reviews(st, sg)

            monkeypatch.setitem(apimod._state, "store", st)
            monkeypatch.setitem(apimod._state, "settings", sg)
            monkeypatch.setitem(apimod._state, "plugin_bus", bus)
            monkeypatch.setitem(apimod._state, "plugin_manager", pm)

            transport = httpx.ASGITransport(app=apimod.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # 1) 普通用户 Alice 初始插件列表为空；市场包含全部 5 个套件
                r_list = await client.get("/api/plugins")
                assert r_list.status_code == 200
                assert r_list.json()["role"] == "user"
                assert r_list.json()["plugins"] == []

                r_mkt = await client.get("/api/plugins/market")
                assert r_mkt.status_code == 200
                mkt_ids = {e["manifest_plugin_id"] for e in r_mkt.json()["entries"]}
                assert mkt_ids == {
                    "live.ops.suite",
                    "commerce.insights.suite",
                    "douyin.engagement.suite",
                    "growth.outbound.suite",
                    "ai.proxy.hub",
                    "xhs.ops.suite",
                    "bilibili.ops.suite",
                    "video.auto.editor",
                    "media.image.toolkit",
                    "douyin.ecommerce.suite",
                    "agent.reach.radar",
                    "multi.platform.publisher",
                }
                assert all(e["installed"] is False for e in r_mkt.json()["entries"])

                # 2) 普通用户 Alice 未安装前调用插件面板/动作被拒绝 (403)
                assert (await client.get("/api/plugins/live.ops.suite/ui")).status_code == 403
                assert (await client.post("/api/plugins/danmaku.lottery/action/get_state", json={})).status_code == 403

                # 3) Alice 在市场安装 live.ops.suite -> 仅 Alice 可见且立即可用（兼容旧别名 danmaku.lottery）
                r_ins = await client.post("/api/plugins/market/install", json={"plugin_id": "live.ops.suite", "confirm": True})
                assert r_ins.status_code == 200, r_ins.text
                assert [p["plugin_id"] for p in (await client.get("/api/plugins")).json()["plugins"]] == ["live.ops.suite"]
                r_act = await client.post("/api/plugins/danmaku.lottery/action/get_state", json={})
                assert r_act.status_code == 200 and r_act.json()["ok"] is True

                # 另一普通用户 Bob 仍为空（租户严格隔离）
                current_actor.update({"id": "u_bob", "username": "bob", "role": "user"})
                assert (await client.get("/api/plugins")).json()["plugins"] == []

                # 4) Alice 停用 -> 仅 Alice 停用；管理员仍全局启用
                current_actor.update({"id": "u_alice", "username": "alice", "role": "user"})
                assert (await client.post("/api/plugins/live.ops.suite/disable")).status_code == 200
                assert (await client.get("/api/plugins")).json()["plugins"][0]["enabled"] is False
                assert (await client.get("/api/plugins/live.ops.suite/ui")).status_code == 403

                current_actor.update({"id": "admin", "username": "root", "role": "admin"})
                admin_live = next(p for p in (await client.get("/api/plugins")).json()["plugins"] if p["plugin_id"] == "live.ops.suite")
                assert admin_live["enabled"] is True

                # 5) Alice 删除（卸载） -> 仅移除 Alice 列表，宿主机目录仍在，且 Alice 可从市场重装
                current_actor.update({"id": "u_alice", "username": "alice", "role": "user"})
                assert (await client.post("/api/plugins/live.ops.suite/uninstall")).status_code == 200
                assert (await client.get("/api/plugins")).json()["plugins"] == []
                assert (iso_inst / "live-ops-suite").is_dir()
                assert (await client.post("/api/plugins/market/install", json={"plugin_id": "live.ops.suite", "confirm": True})).status_code == 200
                assert (await client.get("/api/plugins")).json()["plugins"][0]["enabled"] is True

                # 6) 普通用户试图篡改管理员策略 -> 403
                assert (await client.post("/api/plugins/ai.proxy.hub/admin/policy", json={"allow_users": False})).status_code == 403

                # 7) 管理员全局禁用 ai.proxy.hub 对普通用户开放 -> Alice 无法安装也无法访问反代
                current_actor.update({"id": "admin", "username": "root", "role": "admin"})
                r_pol = await client.post("/api/plugins/ai.proxy.hub/admin/policy", json={"allow_users": False, "note": "维护中"})
                assert r_pol.status_code == 200 and r_pol.json()["policy"]["allow_users"] is False

                current_actor.update({"id": "u_alice", "username": "alice", "role": "user"})
                assert (await client.post("/api/plugins/market/install", json={"plugin_id": "ai.proxy.hub", "confirm": True})).status_code == 403
                assert (await client.get("/api/ai_proxies/claude/status")).status_code == 403

                # 管理员恢复开放 -> Alice 未安装前仍被拒绝 (403)，安装后可访问 (200)，但宿主机停服/删号仍 403
                current_actor.update({"id": "admin", "username": "root", "role": "admin"})
                assert (await client.post("/api/plugins/ai.proxy.hub/admin/policy", json={"allow_users": True})).status_code == 200
                current_actor.update({"id": "u_alice", "username": "alice", "role": "user"})
                assert (await client.get("/api/ai_proxies/claude/status")).status_code == 403
                assert (await client.post("/api/plugins/market/install", json={"plugin_id": "ai.proxy.hub", "confirm": True})).status_code == 200
                assert (await client.get("/api/ai_proxies/claude/status")).status_code == 200
                for m_blk, p_blk in (
                    ("POST", "/api/ai_proxies/claude/stop"),
                    ("POST", "/api/ai_proxies/claude/restart"),
                    ("POST", "/api/ai_proxies/mistral/stop"),
                    ("POST", "/api/ai_proxies/mistral/restart"),
                    ("DELETE", "/api/ai_proxies/claude/v1/accounts/a1"),
                    ("POST", "/api/ai_proxies/mistral/proxy/key"),
                ):
                    assert (await client.request(m_blk, p_blk, json={})).status_code == 403, f"普通用户必须被阻断: {m_blk} {p_blk}"
                # Alice 停用自己的 ai.proxy.hub -> 立即阻断反代接口 (403)，再重新启用恢复 (200)
                assert (await client.post("/api/plugins/ai.proxy.hub/disable")).status_code == 200
                assert (await client.get("/api/ai_proxies/claude/status")).status_code == 403
                assert (await client.post("/api/plugins/ai.proxy.hub/enable")).status_code == 200
                assert (await client.get("/api/ai_proxies/claude/status")).status_code == 200

                # 8) 管理员物理卸载 -> 市场一键重新安装恢复
                current_actor.update({"id": "admin", "username": "root", "role": "admin"})
                r_un = await client.post("/api/plugins/douyin.engagement.suite/uninstall?remove_files=true")
                assert r_un.status_code == 200
                assert not (iso_inst / "douyin-engagement-suite").exists()
                r_re = await client.post("/api/plugins/market/install", json={"plugin_id": "douyin.engagement.suite", "confirm": True})
                assert r_re.status_code == 200, r_re.text
                assert (iso_inst / "douyin-engagement-suite").is_dir()
                assert pm.get_record("douyin.engagement.suite").enabled is True
        finally:
            if pm is not None:
                await pm.stop_all()
            await st.close()

    asyncio.run(_run())


@pytest.mark.skipif(not _has_node_undici(), reason="Node.js or undici runtime unavailable in minimal CI environment")
def test_claude_sidecar_live_smoke(tmp_path: Path) -> None:
    async def _run() -> None:
        port = _free_port()
        sidecar = ClaudeSidecar(data_dir=tmp_path / "claude_data", port=port)
        try:
            # 0) 零账号禁止启动反代；支持先离线导入账号后再启动
            assert sidecar.accounts_count() == 0
            with pytest.raises(ValueError, match="尚未绑定任何账号"):
                await sidecar.start(port=port)
            assert sidecar.status()["running"] is False

            added = sidecar.offline_add_account({"label": "smoke-claude", "sessionKey": "sk-ant-sid02-smoke-test"})
            assert added["ok"] is True and sidecar.accounts_count() == 1

            st = await sidecar.start(port=port)
            assert st["running"] is True
            assert st["port"] == port
            assert sidecar.get_admin_key().startswith("sk-")

            code, _, body = await sidecar.request("GET", "/readyz", use_admin=False)
            assert code == 200

            code, _, body = await sidecar.request("GET", "/v1/models", use_admin=False)
            assert code == 200
            models = json.loads(body.decode("utf-8"))
            assert models.get("object") == "list"
            assert len(models.get("data") or []) >= 1

            code, _, body = await sidecar.request("GET", "/v1/keys", use_admin=True)
            assert code == 200
            keys_data = json.loads(body.decode("utf-8"))
            assert isinstance(keys_data.get("keys"), list)
            assert len(keys_data["keys"]) >= 1
        finally:
            st_after = await sidecar.stop()
            assert st_after["running"] is False

    asyncio.run(_run())


@pytest.mark.skipif(not _has_node_undici(), reason="Node.js or undici runtime unavailable in minimal CI environment")
def test_mistral_sidecar_live_smoke(tmp_path: Path) -> None:
    async def _run() -> None:
        proxy_port = _free_port()
        gui_port = _free_port()
        sidecar = MistralSidecar(
            data_dir=tmp_path / "mistral_data",
            proxy_port=proxy_port,
            gui_port=gui_port,
        )
        try:
            # 0) 零账号禁止启动反代进程；先仅启动 GUI 导入首个账号后再启动反代
            assert sidecar.accounts_count() == 0
            with pytest.raises(ValueError, match="尚未绑定任何账号"):
                await sidecar.start(proxy_port=proxy_port, gui_port=gui_port, start_proxy=True)
            assert sidecar.status()["proxy_running"] is False

            st_gui = await sidecar.start(proxy_port=proxy_port, gui_port=gui_port, start_proxy=False, start_gui=True)
            assert st_gui["gui_running"] is True
            assert st_gui["proxy_running"] is False

            # 1) GUI /api/overview & /api/accounts/import
            code, _, body = await sidecar.gui_request("GET", "/api/overview")
            assert code == 200
            ov = json.loads(body.decode("utf-8"))
            assert ov["accounts"] == 0

            code, _, body = await sidecar.gui_request(
                "POST",
                "/api/accounts/import",
                json_body={"text": "ory_session_test=dummy_cookie_value; csrftoken=abc"},
            )
            assert code == 200
            imp = json.loads(body.decode("utf-8"))
            assert imp["ok"] is True
            assert imp["added"] == 1
            assert sidecar.accounts_count() == 1

            # 2) 绑号后启动反代进程 -> /health & /v1/models
            st = await sidecar.start(proxy_port=proxy_port, gui_port=gui_port, start_proxy=True, start_gui=True)
            assert st["proxy_running"] is True
            assert st["gui_running"] is True
            assert sidecar.get_proxy_key().startswith("sk-mistral-")

            code, _, body = await sidecar.proxy_request("GET", "/health")
            assert code == 200
            assert json.loads(body.decode("utf-8")).get("service") == "mistral-reverse-proxy"

            code, _, body = await sidecar.proxy_request("GET", "/v1/models")
            assert code == 200
            models = [m["id"] for m in json.loads(body.decode("utf-8")).get("data", [])]
            assert "mistral-large-4-0" in models
            assert "deepseek-v4.1-flash" in models

            # 3) Local FS MCP JSON-RPC tools/list
            mcp_req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode("utf-8")
            code, _, body = await sidecar.proxy_request(
                "POST",
                "/mcp",
                raw_body=mcp_req,
                extra_headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            )
            assert code == 200
            assert b"tools" in body
        finally:
            st_after = await sidecar.stop()
            assert st_after["proxy_running"] is False
            assert st_after["gui_running"] is False

    asyncio.run(_run())


def test_muse_media_url_rewrite() -> None:
    payload = {
        "data": [{"url": "http://127.0.0.1:18610/v1/media/img_abc123.png"}],
        "result": {"url": "http://localhost:18612/v1/media/vid_xyz.mp4"},
        "external": "https://example.com/v1/media/keep.png",
    }
    rewritten = _rewrite_muse_media_urls(payload)
    assert rewritten["data"][0]["url"] == "/api/ai_proxies/muse/v1/media/img_abc123.png"
    assert rewritten["result"]["url"] == "/api/ai_proxies/muse/v1/media/vid_xyz.mp4"
    assert rewritten["external"] == "https://example.com/v1/media/keep.png"


def test_muse_sidecar_live_smoke(tmp_path: Path) -> None:
    """真实启动托管 MuseSidecar：验证零账号禁启 -> 离线扩展与离线导号 -> 启动全链路端到端冒烟。"""
    async def _run() -> None:
        port = _free_port()
        sidecar = MuseSidecar(data_dir=tmp_path / "muse_data", port=port)
        try:
            # 0) 零账号禁止启动反代（即使 mock 驱动也不可绕过）；且离线可下载扩展与导入首个账号
            assert sidecar.accounts_count() == 0
            with pytest.raises(ValueError, match="尚未绑定任何账号"):
                await sidecar.start(port=port, driver="mock")
            assert sidecar.status()["running"] is False

            ext_zip = sidecar.offline_extension_zip()
            assert len(ext_zip) > 200 and ext_zip[:2] == b"PK"

            off_add = sidecar.offline_add_account({
                "label": "offline-first",
                "cookies": "hatch_sess=sess_init; hatch_native_auth_device=dev_init",
            })
            assert off_add["missing_cookies"] == []
            assert sidecar.accounts_count() == 1
            assert len(sidecar.offline_list_accounts()["data"]) == 1

            st = await sidecar.start(port=port, driver="mock")
            assert st["running"] is True
            assert st["port"] == port
            assert st["driver"] == "mock"
            assert sidecar.get_api_key().startswith("m2a-")

            # 1) /healthz & /v1/models
            code, _, body = await sidecar.request("GET", "/healthz")
            assert code == 200 and json.loads(body.decode("utf-8")).get("ok") is True

            code, _, body = await sidecar.request("GET", "/v1/models")
            assert code == 200
            mids = [m["id"] for m in json.loads(body.decode("utf-8")).get("data", [])]
            assert "muse-chat" in mids and "muse-image" in mids and "muse-video" in mids

            # 2) /v1/chat/completions
            code, _, body = await sidecar.request(
                "POST",
                "/v1/chat/completions",
                json_body={"model": "muse-chat", "messages": [{"role": "user", "content": "Hello Muse"}], "stream": False},
            )
            assert code == 200
            chat_data = json.loads(body.decode("utf-8"))
            assert chat_data["choices"][0]["message"]["content"]

            # 3) /v1/images/generations & /v1/media/{name}
            code, _, body = await sidecar.request(
                "POST",
                "/v1/images/generations",
                json_body={"model": "muse-image", "prompt": "a cute cat", "size": "1:1", "response_format": "url"},
            )
            assert code == 200
            img_data = json.loads(body.decode("utf-8"))
            img_url = img_data["data"][0]["url"]
            assert "/v1/media/" in img_url
            media_name = img_url.rsplit("/", 1)[-1]
            mcode, _, mbytes = await sidecar.request("GET", f"/v1/media/{media_name}")
            assert mcode == 200 and len(mbytes) > 0

            # 4) /v1/videos
            code, _, body = await sidecar.request(
                "POST",
                "/v1/videos",
                json_body={"model": "muse-video", "prompt": "autumn leaves", "duration": 5, "size": "16:9"},
            )
            assert code == 200
            vid_task = json.loads(body.decode("utf-8"))
            assert vid_task.get("id")

            # 5) /admin/accounts 导入与查询
            code, _, body = await sidecar.request(
                "POST",
                "/admin/accounts",
                json_body={"label": "smoke-muse", "cookies": "hatch_sess=abc; hatch_native_auth_device=dev1"},
            )
            assert code == 200
            assert json.loads(body.decode("utf-8")).get("missing_cookies") == []
        finally:
            st_after = await sidecar.stop()
            assert st_after["running"] is False

    asyncio.run(_run())
