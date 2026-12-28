# -*- coding: utf-8 -*-
"""新增开源集成插件回归测试：
1. agent-reach-radar (agent.reach.radar) — 提炼自 Agent-Reach 零登录公开 HTTPS API
2. multi-platform-publisher (multi.platform.publisher) — 提炼自 social-auto-upload 预检与发布计划模型

验证项：
- validate_manifest() 0 errors & 0 warnings
- PluginMarket.static_check() ok=True、0 errors、0 AST block/warn
- 全局跨平台作用域匹配 (global / *)
- 插件真实加载、声明式 UI 面板渲染、核心 RPC 动作（含 Mock http_get、白名单拦截、dry_run 与校验边界）
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from console.plugin_manifest import plugin_matches_platform, validate_manifest
from console.plugin_market import PluginMarket
from console.settings import Settings
from console.store import Store

REPO_ROOT = Path(__file__).resolve().parent.parent
MARKET_ROOT = REPO_ROOT / "console" / "plugins" / "market"

INTEGRATED_PLUGINS = (
    ("agent-reach-radar", "agent.reach.radar"),
    ("multi-platform-publisher", "multi.platform.publisher"),
)


def _load_plugin_module(slug: str):
    import importlib.util

    path = MARKET_ROOT / slug / "plugin.py"
    spec = importlib.util.spec_from_file_location(f"test_{slug.replace('-', '_')}", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeCtx:
    def __init__(self, config: Dict[str, Any] | None = None, http_handler=None):
        self._config = dict(config or {})
        self._http_handler = http_handler
        self.http_calls: List[str] = []

    def get_config(self) -> Dict[str, Any]:
        return dict(self._config)

    async def http_get(self, url: str, params=None, headers=None, timeout=None):
        self.http_calls.append(url)
        if self._http_handler is None:
            raise RuntimeError("no mock http handler")
        return await self._http_handler(url, params=params, headers=headers, timeout=timeout)


class TestIntegratedPluginsSecurityAndManifest:
    @pytest.mark.parametrize("slug,pid", INTEGRATED_PLUGINS)
    def test_manifest_zero_errors_and_warnings(self, slug: str, pid: str):
        manifest_path = MARKET_ROOT / slug / "manifest.json"
        assert manifest_path.is_file()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest["plugin_id"] == pid

        res = validate_manifest(manifest)
        errors = getattr(res, "errors", None)
        warnings = getattr(res, "warnings", None)
        if isinstance(res, tuple):
            errors, warnings = res[0], res[1]
        assert not errors, f"{slug} manifest errors: {errors}"
        assert not warnings, f"{slug} manifest warnings: {warnings}"

        assert plugin_matches_platform(manifest, "global") is True
        assert plugin_matches_platform(manifest, "douyin") is True
        assert plugin_matches_platform(manifest, "bilibili") is True

    @pytest.mark.parametrize("slug,_pid", INTEGRATED_PLUGINS)
    def test_static_check_passes_with_zero_findings(self, slug: str, _pid: str, tmp_path: Path):
        db_store = Store(str(tmp_path / f"{slug}.db"))
        try:
            sg = Settings(db_store).load()
            market = PluginMarket(sg.get, db_store)
            report = market.static_check(slug)
            assert report["ok"] is True, f"{slug} static_check failed: {report}"
            assert report.get("errors") == [], f"{slug} errors: {report.get('errors')}"
            assert report.get("code_scan") == [], f"{slug} AST code scan findings: {report.get('code_scan')}"
        finally:
            asyncio.run(db_store.close())


class TestAgentReachRadarPlugin:
    def test_ui_datasources_and_v2ex_github_mocked_flow(self):
        mod = _load_plugin_module("agent-reach-radar")
        manifest = json.loads((MARKET_ROOT / "agent-reach-radar" / "manifest.json").read_text(encoding="utf-8"))

        async def _mock_http(url: str, **_kw):
            if "/api/topics/hot.json" in url:
                return {
                    "status": 200,
                    "json": [
                        {
                            "id": 1001,
                            "title": "Python 异步爬虫实践",
                            "url": "https://www.v2ex.com/t/1001",
                            "replies": 42,
                            "member": {"username": "alice"},
                            "node": {"name": "python"},
                        }
                    ],
                }
            if "/repos/openai/tiktoken" in url:
                return {
                    "status": 200,
                    "json": {
                        "full_name": "openai/tiktoken",
                        "description": "Fast BPE tokeniser",
                        "owner": {"login": "openai"},
                        "stargazers_count": 15000,
                        "forks_count": 1200,
                        "open_issues_count": 88,
                        "language": "Python",
                        "html_url": "https://github.com/openai/tiktoken",
                    },
                }
            return {"status": 404, "json": {}}

        ctx = _FakeCtx(http_handler=_mock_http)
        plugin = mod.AgentReachRadarPlugin(ctx)
        plugin.on_enable()

        # Verify every UI data_source exists and runs cleanly
        for panel in manifest["ui"]:
            for comp in panel["components"]:
                ds = getattr(plugin, comp["data_source"])
                out = ds()
                assert isinstance(out, dict)

        hot = asyncio.run(plugin.action_v2ex_hot(limit=5))
        assert hot["ok"] is True
        assert hot["count"] == 1
        assert hot["items"][0]["author"] == "alice"

        repo = asyncio.run(plugin.action_github_repo("https://github.com/openai/tiktoken"))
        assert repo["ok"] is True
        assert repo["repo"]["stars"] == 15000

        bad_node = asyncio.run(plugin.action_v2ex_node("../evil"))
        assert bad_node["ok"] is False

        bad_repo = asyncio.run(plugin.action_github_repo("not-a-repo"))
        assert bad_repo["ok"] is False

        table = plugin.recent_items_table()
        assert len(table["rows"]) == 2
        assert plugin.action_status()["queries_total"] == 2


class TestMultiPlatformPublisherPlugin:
    def test_validation_and_dry_run_plan_generation(self):
        mod = _load_plugin_module("multi-platform-publisher")
        manifest = json.loads((MARKET_ROOT / "multi-platform-publisher" / "manifest.json").read_text(encoding="utf-8"))

        ctx = _FakeCtx()
        plugin = mod.MultiPlatformPublisherPlugin(ctx)
        plugin.on_enable()

        for panel in manifest["ui"]:
            for comp in panel["components"]:
                ds = getattr(plugin, comp["data_source"])
                out = ds()
                assert isinstance(out, dict)

        assert plugin.action_list_platforms()["count"] == 10

        assert plugin.action_validate_media("demo.mp4", "video")["valid"] is True
        assert plugin.action_validate_media("demo.exe", "video")["valid"] is False
        assert plugin.action_validate_media("cover.png", "image")["valid"] is True

        too_soon = (datetime.now() + timedelta(minutes=30)).isoformat()
        assert plugin.action_validate_schedule(too_soon)["valid"] is False

        valid_time = (datetime.now() + timedelta(hours=4)).isoformat()
        assert plugin.action_validate_schedule(valid_time)["valid"] is True

        bad_plan = plugin.action_build_publish_plan(
            platform="xiaohongshu",
            title="这是一个明显超过小红书二十个字标题上限的测试标题文本哦哦哦哦哦",
            media_files=["clip.mp4"],
        )
        assert bad_plan["ok"] is False
        assert bad_plan["issues"]

        ok_plan = plugin.action_build_publish_plan(
            platform="bilibili",
            title="B站自动化发布预检测试",
            media_files=["demo.mp4"],
            tags=["科技", "Python", "效率工具"],
            publish_at=valid_time,
        )
        assert ok_plan["ok"] is True
        assert ok_plan["plan"]["dry_run"] is True
        assert ok_plan["plan"]["executor_mode"] == "external_worker"
        assert ok_plan["plan"]["status"] == "dry_run_ready"
        assert len(plugin.action_list_plans()["plans"]) == 1
