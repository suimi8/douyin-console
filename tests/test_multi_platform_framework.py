# -*- coding: utf-8 -*-
"""多平台聚合框架与平台专属插件生态回归测试。

验证项：
  1. PlatformRegistry 内置平台注册 (douyin + xiaohongshu/bilibili/kuaishou/wechat_channels)
     与动态注册第三方平台适配器 + 自动注册平台命名空间事件
  2. AccountStore 多平台与多租户双重隔离：
     - 非抖音账号新增/重载绝不调用抖音 fetch_webid_sync
     - list(platform=...) / default(platform=...) 严格隔离不串平台、不串租户
     - AccountClient.build 按 platform 分发至对应 PlatformAdapter
  3. Plugin Manifest v2 (platform / platforms) 校验与匹配规则：
     - 5 套官方内置插件 market/ 与 installed/ 字节一致且通过 validate_manifest
     - plugin_matches_platform 严格区分 global / douyin / xiaohongshu (含 strict 模式)
  4. FastAPI 端到端多平台路由测试：
     - GET /api/platforms (游客零租户泄露 vs 登录用户按本人账号统计)
     - GET /api/platforms/{pid}/plugins & GET /api/plugins/market?platform=...
     - POST /api/accounts {platform: "xiaohongshu"} & GET /api/accounts?platform=...
     - GET/PATCH /api/platforms/{pid}/settings (仅管理员 + 不破坏核心 184/13 面板约束)
     - POST /api/plugins/scaffold {platform: "xiaohongshu"} 生成带平台归属的合法插件骨架
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from console import accounts as acc_mod
from console import api as api_mod
from console import auth as auth_mod
from console import events as ev_mod
from console import plugin_manifest as pm_mod
from console import user_auth as user_auth_mod
from console.accounts import AccountClient, AccountStore
from console.platforms import (
    GenericCookiePlatformAdapter,
    PlatformRegistry,
    PlatformSpec,
    get_platform_registry,
)
from console.settings import Settings
from console.store import Store

REPO_ROOT = Path(__file__).resolve().parent.parent

_ADMIN_USER = {
    "id": "admin",
    "username": "admin",
    "role": "admin",
    "vip_level": 3,
    "status": "active",
}
_SUIMI_USER = {
    "id": "user-suimi-mp",
    "username": "suimi",
    "role": "user",
    "vip_level": 3,
    "status": "active",
    "quota_daily_limit": 1000,
    "quota_daily_used": 0,
}


# =====================================================================
# 1. PlatformRegistry & 动态事件命名空间
# =====================================================================

class TestPlatformRegistryAndEvents:
    def test_builtin_platforms_and_events_registered(self):
        reg = get_platform_registry()
        ids = [p["platform_id"] for p in reg.list_specs(include_planned=True)]
        assert ids[0] == "douyin"
        for expected in ("xiaohongshu", "bilibili", "kuaishou", "wechat_channels"):
            assert expected in ids

        # active 平台现已包含 douyin + xiaohongshu + bilibili（kuaishou/wechat_channels 为 planned 扩展槽）
        active_ids = [p["platform_id"] for p in reg.list_specs(include_planned=False)]
        assert active_ids == ["douyin", "xiaohongshu", "bilibili"]

        # 内置平台命名空间事件已自动注册到 events.EVENTS
        assert ev_mod.known_event("xhs.note.captured") is True
        assert ev_mod.known_event("xhs.*") is True
        assert ev_mod.known_event("bilibili.live.danmaku") is True
        assert ev_mod.known_event("kuaishou.video.captured") is True

        # 按平台过滤事件目录：只返回目标平台 + global 事件
        xhs_events = {e["name"] for e in ev_mod.event_registry(platform="xiaohongshu")}
        assert "xhs.note.captured" in xhs_events
        assert "alert.fired" in xhs_events
        assert "room.danmaku" not in xhs_events

    def test_custom_third_party_platform_registration(self):
        reg = PlatformRegistry()
        reg.ensure_builtin_registered()
        custom = GenericCookiePlatformAdapter(
            PlatformSpec(
                platform_id="tiktok",
                name="TikTok",
                name_en="TikTok",
                icon="🎬",
                color="#000000",
                status="beta",
                required_cookies=("sessionid",),
                capabilities=("parse", "comment_ai"),
                sort_order=60,
            ),
            events_to_register=[
                ("tiktok.video.captured", "TikTok video captured", ["account_id", "video_id"], False),
            ],
        )
        reg.register(custom)
        assert reg.has("tiktok")
        assert ev_mod.known_event("tiktok.video.captured") is True
        # beta 平台适配器可直接构造通用客户端
        acct = SimpleNamespace(
            account_id="tt_1",
            platform="tiktok",
            cookies={"sessionid": "abc"},
            sign_material={},
            proxy_url=None,
        )
        cli = custom.build_client(acct)
        assert cli.platform == "tiktok"
        assert cli.cookies["sessionid"] == "abc"
        assert reg.unregister("tiktok") is True
        assert reg.has("tiktok") is False
        # douyin 不可注销
        with pytest.raises(ValueError):
            reg.unregister("douyin")


# =====================================================================
# 2. AccountStore 多平台 + 多租户双重隔离
# =====================================================================

class TestMultiPlatformAccountStore:
    def test_non_douyin_account_never_triggers_douyin_webid_and_isolates_by_platform(self, tmp_path, monkeypatch):
        def _forbid_webid(*_a, **_kw):
            raise AssertionError("非抖音账号绝不能调用抖音 fetch_webid_sync!")

        monkeypatch.setattr(acc_mod, "fetch_webid_sync", _forbid_webid)
        path = str(tmp_path / "accounts.json")
        st = AccountStore(path)

        # 1) 添加小红书和 B站账号（含 sessionid 字段也不得触发抖音 webid 请求）
        xhs = st.add(
            label="小红书主号",
            cookies={"a1": "xhs_a1_val", "web_session": "xhs_sess_val"},
            account_id="xhs_001",
            owner_id="user-suimi-mp",
            platform="xiaohongshu",
        )
        bili = st.add(
            label="B站主号",
            cookies={"SESSDATA": "bili_sess", "bili_jct": "bili_csrf"},
            account_id="bili_001",
            owner_id="user-suimi-mp",
            platform="bilibili",
        )
        dy_admin = st.add(
            label="抖音管理员号",
            cookies={"sessionid": "dy_s", "UIFID": "dy_u", "webid": "7123456789012345678"},
            account_id="dy_admin_1",
            owner_id="admin",
            platform="douyin",
        )

        assert xhs.platform == "xiaohongshu"
        assert xhs.public()["platform"] == "xiaohongshu"
        assert xhs.material_report()["platform"] == "xiaohongshu"
        assert xhs.material_report()["missing_cookies"] == []

        assert bili.platform == "bilibili"
        assert dy_admin.platform == "douyin"

        # 2) 按平台 + 租户双重过滤
        assert [a.account_id for a in st.list(owner_id="user-suimi-mp", is_admin=False, platform="xiaohongshu")] == ["xhs_001"]
        assert [a.account_id for a in st.list(owner_id="user-suimi-mp", is_admin=False, platform="bilibili")] == ["bili_001"]
        assert st.list(owner_id="user-suimi-mp", is_admin=False, platform="douyin") == []
        assert st.default(owner_id="user-suimi-mp", is_admin=False, platform="douyin") is None
        assert st.default(owner_id="user-suimi-mp", is_admin=False, platform="xiaohongshu").account_id == "xhs_001"

        # 3) 重新从磁盘解密加载后 platform 保持原样且不触发抖音 webid
        st2 = AccountStore(path)
        assert st2.get("xhs_001").platform == "xiaohongshu"
        assert st2.get("bili_001").platform == "bilibili"
        assert st2.get("dy_admin_1").platform == "douyin"

        # 4) active 平台 (xiaohongshu) 构造真实 XiaohongshuClient，而 planned 平台 (kuaishou) 返回清晰提示
        xhs_cli = AccountClient.build(st2.get("xhs_001"))
        assert getattr(xhs_cli, "platform", "") == "xiaohongshu"

        ks = st2.add(
            label="快手扩展槽测试",
            cookies={"passToken": "pt", "userId": "1001"},
            account_id="ks_001",
            owner_id="user-suimi-mp",
            platform="kuaishou",
        )
        with pytest.raises(RuntimeError, match="快手"):
            AccountClient.build(ks)


# =====================================================================
# 3. Manifest v2 平台规范与 5 套官方插件一致性校验
# =====================================================================

class TestPluginManifestV2AndOfficialSuites:
    def test_manifest_platform_validation_and_matching(self):
        base = {
            "plugin_id": "xhs.note.matrix",
            "name": "小红书笔记矩阵",
            "version": "1.0.0",
            "author": "test",
            "description": "小红书专属插件",
            "entrypoint": "plugin.py",
            "permissions": ["read:store"],
            "platform": "xiaohongshu",
        }
        v = pm_mod.validate_manifest(base)
        assert v.ok, v.errors
        assert v.manifest["platform"] == "xiaohongshu"
        assert v.manifest["platforms"] == ["xiaohongshu"]

        # 匹配规则
        assert pm_mod.plugin_matches_platform(v.manifest, "xiaohongshu") is True
        assert pm_mod.plugin_matches_platform(v.manifest, "xiaohongshu", strict=True) is True
        assert pm_mod.plugin_matches_platform(v.manifest, "douyin") is False
        assert pm_mod.plugin_matches_platform(v.manifest, "global") is False
        assert pm_mod.plugin_matches_platform(v.manifest, "all") is True

        # 缺省无 platform 字段的老清单 -> 自动归类为 global / ["*"]
        legacy = dict(base)
        legacy.pop("platform")
        v2 = pm_mod.validate_manifest(legacy)
        assert v2.ok, v2.errors
        assert v2.manifest["platform"] == "global"
        assert v2.manifest["platforms"] == ["*"]
        assert pm_mod.plugin_matches_platform(v2.manifest, "douyin") is True
        assert pm_mod.plugin_matches_platform(v2.manifest, "xiaohongshu") is True
        assert pm_mod.plugin_matches_platform(v2.manifest, "xiaohongshu", strict=True) is False
        assert pm_mod.plugin_matches_platform(v2.manifest, "global") is True

        # 非法平台名被拒绝
        bad = dict(base, platform="BAD PLATFORM!")
        assert pm_mod.validate_manifest(bad).ok is False

    def test_five_official_suites_byte_identical_and_platform_tagged(self):
        expected = {
            "ai-proxy-hub": ("global", ["*"]),
            "live-ops-suite": ("douyin", ["douyin"]),
            "commerce-insights-suite": ("douyin", ["douyin"]),
            "douyin-engagement-suite": ("douyin", ["douyin"]),
            "growth-outbound-suite": ("global", ["douyin", "global"]),
        }
        for slug, (exp_plat, exp_plats) in expected.items():
            mkt_mf = REPO_ROOT / "console" / "plugins" / "market" / slug / "manifest.json"
            ins_mf = REPO_ROOT / "console" / "plugins" / "installed" / slug / "manifest.json"
            assert mkt_mf.exists(), f"missing market manifest for {slug}"
            if ins_mf.exists():
                assert mkt_mf.read_bytes() == ins_mf.read_bytes(), f"market vs installed drift for {slug}"
            raw = json.loads(mkt_mf.read_text("utf-8"))
            v = pm_mod.validate_manifest(raw)
            assert v.ok, f"{slug} invalid manifest: {v.errors}"
            assert v.manifest["platform"] == exp_plat
            assert v.manifest["platforms"] == exp_plats


# =====================================================================
# 4. 端到端 FastAPI 多平台 API 测试
# =====================================================================

class TestMultiPlatformApiEndToEnd:
    @pytest.fixture()
    def env(self, tmp_path, monkeypatch):
        acc_store = AccountStore(str(tmp_path / "accounts.json"))
        acc_store.add(
            label="admin抖音",
            cookies={"sessionid": "s1", "UIFID": "u1", "webid": "7123456789012345678"},
            account_id="dy_admin_acct",
            owner_id="admin",
            platform="douyin",
        )

        db_store = Store(str(tmp_path / "console.db"))
        asyncio.run(db_store.start())
        sg = Settings(db_store)
        sg.load()

        # 构造最小真实 PluginManager (只读 market 目录)
        from console.plugin_host import PluginManager
        pm = PluginManager(
            store=db_store,
            settings=sg,
            bus=ev_mod.EventBus(),
            supervisor=None,
        )
        # 用 tmp_path 的 market 目录覆盖写测试，同时保留原 official 市场读取
        monkeypatch.setattr(acc_mod, "store", lambda: acc_store)
        monkeypatch.setattr(api_mod, "store", lambda: acc_store)
        monkeypatch.setattr(api_mod, "_store", lambda: db_store)
        monkeypatch.setitem(api_mod._state, "store", db_store)
        monkeypatch.setitem(api_mod._state, "settings", sg)
        monkeypatch.setitem(api_mod._state, "plugin_manager", pm)

        token_map = {
            "saas.mp_admin": dict(_ADMIN_USER),
            "saas.mp_suimi": dict(_SUIMI_USER),
        }
        monkeypatch.setattr(user_auth_mod, "verify_user_token", lambda t: token_map.get(t))
        monkeypatch.setattr(user_auth_mod, "check_user_feature", lambda uid, feat: (True, "", {}))
        monkeypatch.setattr(user_auth_mod, "check_account_binding_limit", lambda uid, cnt: (True, ""))
        monkeypatch.setattr(auth_mod, "get_token", lambda: "admin_master_secret_token_32chars_0000")

        client = TestClient(api_mod.app, raise_server_exceptions=False)
        yield SimpleNamespace(client=client, sg=sg, acc_store=acc_store, tmp_path=tmp_path)
        asyncio.run(db_store.close())

    def test_platforms_endpoint_tenant_isolated_and_guest_safe(self, env):
        c = env.client
        # 1. 游客访问 GET /api/platforms -> 200，账号数恒为 0（绝不泄露 admin 的账号规模）
        r_guest = c.get("/api/platforms")
        assert r_guest.status_code == 200
        dg = r_guest.json()
        assert dg["ok"] is True
        assert dg["total_accounts"] == 0
        assert all(p["account_count"] == 0 for p in dg["platforms"])

        # 2. suimi 访问 GET /api/platforms -> 仅看到本人账号数 (0)，看不到 admin 的 dy_admin_acct
        h_suimi = {"X-Console-Token": "saas.mp_suimi"}
        r_suimi = c.get("/api/platforms", headers=h_suimi)
        assert r_suimi.status_code == 200
        assert r_suimi.json()["total_accounts"] == 0

        # 3. suimi 通过 POST /api/accounts 新增一个小红书账号
        r_add = c.post(
            "/api/accounts",
            headers=h_suimi,
            json={
                "label": "suimi小红书",
                "platform": "xiaohongshu",
                "cookies": {"a1": "a1_val", "web_session": "ws_val"},
            },
        )
        assert r_add.status_code == 200, r_add.text
        assert r_add.json()["account"]["platform"] == "xiaohongshu"

        # 4. GET /api/accounts?platform= 精确过滤
        assert len(c.get("/api/accounts?platform=xiaohongshu", headers=h_suimi).json()["accounts"]) == 1
        assert len(c.get("/api/accounts?platform=douyin", headers=h_suimi).json()["accounts"]) == 0

        # 5. GET /api/platforms 为 suimi 准确汇总小红书=1, 抖音=0
        ps = {p["platform_id"]: p for p in c.get("/api/platforms", headers=h_suimi).json()["platforms"]}
        assert ps["xiaohongshu"]["account_count"] == 1
        assert ps["douyin"]["account_count"] == 0

    def test_platform_scoped_plugin_market_and_settings_preserve_177_13(self, env, monkeypatch):
        c = env.client
        h_admin = {"X-Console-Token": "saas.mp_admin"}
        h_suimi = {"X-Console-Token": "saas.mp_suimi"}

        # 1. 市场按平台过滤
        douyin_all = c.get("/api/plugins/market?platform=douyin", headers=h_admin).json()["entries"]
        douyin_strict = c.get("/api/plugins/market?platform=douyin&strict_platform=true", headers=h_admin).json()["entries"]
        xhs_strict = c.get("/api/plugins/market?platform=xiaohongshu&strict_platform=true", headers=h_admin).json()["entries"]
        bili_strict = c.get("/api/plugins/market?platform=bilibili&strict_platform=true", headers=h_admin).json()["entries"]
        ks_strict = c.get("/api/plugins/market?platform=kuaishou&strict_platform=true", headers=h_admin).json()["entries"]
        global_only = c.get("/api/plugins/market?platform=global", headers=h_admin).json()["entries"]

        douyin_all_ids = {e["manifest_plugin_id"] for e in douyin_all}
        douyin_strict_ids = {e["manifest_plugin_id"] for e in douyin_strict}
        xhs_strict_ids = {e["manifest_plugin_id"] for e in xhs_strict}
        bili_strict_ids = {e["manifest_plugin_id"] for e in bili_strict}
        global_ids = {e["manifest_plugin_id"] for e in global_only}

        assert "live.ops.suite" in douyin_strict_ids
        assert "douyin.engagement.suite" in douyin_strict_ids
        assert "commerce.insights.suite" in douyin_strict_ids
        assert "xhs.ops.suite" not in douyin_strict_ids
        assert "bilibili.ops.suite" not in douyin_strict_ids
        assert "xhs.ops.suite" in xhs_strict_ids
        assert "bilibili.ops.suite" in bili_strict_ids
        assert "ai.proxy.hub" in global_ids
        assert "ai.proxy.hub" in douyin_all_ids
        assert "ai.proxy.hub" not in douyin_strict_ids
        assert ks_strict == []

        # 2. /api/platforms/{pid}/plugins 与市场过滤一致
        r_xp = c.get("/api/platforms/xiaohongshu/plugins", headers=h_admin)
        assert r_xp.status_code == 200
        # 非严格模式下包含小红书专属插件 (xhs.ops.suite) + global 插件 (ai.proxy.hub)，绝不含抖音或B站专属插件
        xhs_mkt_ids = {e["manifest_plugin_id"] for e in r_xp.json()["market"]}
        assert "xhs.ops.suite" in xhs_mkt_ids
        assert "ai.proxy.hub" in xhs_mkt_ids
        assert "douyin.engagement.suite" not in xhs_mkt_ids
        assert "bilibili.ops.suite" not in xhs_mkt_ids

        # 3. 平台独立配置权限 + 184/13 面板不变量
        assert c.get("/api/platforms/xiaohongshu/settings", headers=h_suimi).status_code == 403
        assert c.patch(
            "/api/platforms/xiaohongshu/settings",
            headers=h_suimi,
            json={"updates": {"rate_limit_qps": 2}},
        ).status_code == 403

        r_patch = c.patch(
            "/api/platforms/xiaohongshu/settings",
            headers=h_admin,
            json={"updates": {"rate_limit_qps": 2, "note_sync_enabled": True}},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["settings"]["rate_limit_qps"] == 2

        r_get = c.get("/api/platforms/xiaohongshu/settings", headers=h_admin)
        assert r_get.status_code == 200
        assert r_get.json()["settings"]["note_sync_enabled"] is True

        # 验证核心 Settings.as_panel() 严格维持 categories=13, visible=184
        panel = env.sg.as_panel()
        assert len(panel) == 13
        assert sum(len(cat["fields"]) for cat in panel) == 184

        # 4. 脚手架生成小红书专属插件（写入 tmp_path，不污染仓库 market 目录）
        monkeypatch.setattr(api_mod, "_market_dir", lambda: env.tmp_path / "market")
        (env.tmp_path / "market").mkdir(parents=True, exist_ok=True)
        r_sc = c.post(
            "/api/plugins/scaffold",
            headers=h_admin,
            json={
                "plugin_id": "xhs.note.watcher",
                "name": "小红书笔记监听",
                "description": "监听小红书笔记采集事件",
                "platform": "xiaohongshu",
                "events": ["xhs.note.captured"],
                "permissions": ["read:store", "events:subscribe"],
            },
        )
        assert r_sc.status_code == 200, r_sc.text
        assert r_sc.json()["platform"] == "xiaohongshu"
        mf_path = env.tmp_path / "market" / "xhs.note.watcher" / "manifest.json"
        mf = json.loads(mf_path.read_text("utf-8"))
        v = pm_mod.validate_manifest(mf)
        assert v.ok, v.errors
        assert v.manifest["platform"] == "xiaohongshu"
        assert v.manifest["platforms"] == ["xiaohongshu"]
