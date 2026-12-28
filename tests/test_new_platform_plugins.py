# -*- coding: utf-8 -*-
"""官方新平台专属插件套件回归测试（小红书 xhs.ops.suite + B站 bilibili.ops.suite）。

验证项：
  1. market/ 与 installed/ 三件套（manifest.json / plugin.py / README.md）100% 字节一致
  2. get_platform_registry() 注册平台命名空间事件后，validate_manifest() 0 errors & 0 warnings
  3. PluginMarket.static_check("xhs-ops-suite") 与 static_check("bilibili-ops-suite")
     均返回 ok=True、0 errors、0 AST 代码扫描违规/警告
  4. plugin_matches_platform 与 PluginMarket.search 严格执行平台隔离：
     - xhs.ops.suite 仅属于 xiaohongshu（绝不混入 douyin / bilibili / global）
     - bilibili.ops.suite 仅属于 bilibili（绝不混入 douyin / xiaohongshu / global）
  5. 在隔离 PluginManager（临时 SQLite Store + Settings + EventBus + AccountStore）中加载并启用双套件：
     - resolve_panels 全部组件成功渲染（无 error），且 kpi_accounts 严格按租户 + 平台统计
     - 派发 xhs.note.captured / xhs.comment.received / bilibili.video.captured /
       bilibili.live.danmaku / bilibili.comment.received 后，事件处理器实时刷新 KPI 与表格
     - 全部 RPC action_*（含无 LLM 兜底与 Mock LLM 两条路径 + 事件广播无重复计数）均通过验证
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
from typing import Any, Dict, List

import pytest

from console import accounts as acc_mod
from console.accounts import AccountStore
from console.events import EventBus
from console.platforms import get_platform_registry
from console.plugin_host import PluginManager
from console.plugin_manifest import plugin_matches_platform, validate_manifest
from console.plugin_market import PluginMarket
from console.settings import Settings
from console.store import Store

REPO_ROOT = Path(__file__).resolve().parent.parent
MARKET_ROOT = REPO_ROOT / "console" / "plugins" / "market"
INSTALLED_ROOT = REPO_ROOT / "console" / "plugins" / "installed"

NEW_SUITES = (
    ("xhs-ops-suite", "xhs.ops.suite", "xiaohongshu"),
    ("bilibili-ops-suite", "bilibili.ops.suite", "bilibili"),
)


class _FakeSupervisor:
    stats: Dict[str, Any] = {}

    @staticmethod
    def spawn(*_a: Any, **_k: Any) -> None:
        return None

    @staticmethod
    async def stop_one(*_a: Any, **_k: Any) -> None:
        return None

    def status(self) -> Dict[str, Any]:
        return {}

    def get(self, *_a: Any, **_k: Any) -> None:
        return None


class _FakeLLMRouter:
    """可控 Mock LLM 路由器，用于验证插件调用 ctx.call_llm 路径。"""

    def __init__(self, responses: Dict[str, str]):
        self.responses = dict(responses)
        self.calls: List[List[Dict[str, str]]] = []

    async def chat(self, messages: List[Dict[str, str]], **_kw: Any) -> Dict[str, Any]:
        self.calls.append(list(messages))
        joined = "\n".join(str(m.get("content") or "") for m in messages)
        for marker, content in self.responses.items():
            if marker in joined:
                return {
                    "ok": True,
                    "content": content,
                    "model_name": "mock-llm-v1",
                    "provider_name": "mock",
                }
        return {
            "ok": True,
            "content": "默认 Mock LLM 回复内容",
            "model_name": "mock-llm-v1",
            "provider_name": "mock",
        }


def _find_component(panel: Dict[str, Any], key: str) -> Dict[str, Any]:
    for comp in panel.get("components") or []:
        if comp.get("key") == key:
            return comp
    raise AssertionError(f"component {key!r} not found in panel {panel.get('panel_key')!r}")


# =====================================================================
# 1. 字节一致镜像、Manifest 零告警校验、AST 静态审计、平台隔离
# =====================================================================

class TestNewPlatformPluginPackagingAndSecurity:
    def test_market_and_installed_are_byte_identical(self):
        expected_files = {"manifest.json", "plugin.py", "README.md"}
        for slug, _pid, _plat in NEW_SUITES:
            mkt_dir = MARKET_ROOT / slug
            ins_dir = INSTALLED_ROOT / slug
            assert mkt_dir.is_dir(), f"missing market dir: {mkt_dir}"
            if not ins_dir.is_dir():
                continue

            mkt_files = sorted(
                str(p.relative_to(mkt_dir)).replace("\\", "/")
                for p in mkt_dir.rglob("*")
                if p.is_file() and "__pycache__" not in p.parts
            )
            ins_files = sorted(
                str(p.relative_to(ins_dir)).replace("\\", "/")
                for p in ins_dir.rglob("*")
                if p.is_file() and "__pycache__" not in p.parts
            )
            assert set(mkt_files) == expected_files, f"{slug} market files mismatch: {mkt_files}"
            assert set(ins_files) == expected_files, f"{slug} installed files mismatch: {ins_files}"

            for fname in sorted(expected_files):
                assert (mkt_dir / fname).read_bytes() == (ins_dir / fname).read_bytes(), (
                    f"byte drift between market and installed for {slug}/{fname}"
                )

    def test_manifests_validate_with_zero_errors_and_zero_warnings(self):
        # 确保平台适配器已注册 xhs.* 与 bilibili.* 事件命名空间
        get_platform_registry()

        for slug, expected_pid, expected_plat in NEW_SUITES:
            raw = json.loads((MARKET_ROOT / slug / "manifest.json").read_text("utf-8"))
            v = validate_manifest(raw, known_plugin_ids=None)
            assert v.ok is True, f"{slug} manifest errors: {v.errors}"
            assert v.errors == [], f"{slug} unexpected errors: {v.errors}"
            assert v.warnings == [], f"{slug} unexpected warnings: {v.warnings}"
            assert v.manifest["plugin_id"] == expected_pid
            assert v.manifest["platform"] == expected_plat
            assert v.manifest["platforms"] == [expected_plat]

    def test_plugin_market_static_check_passes_cleanly(self, tmp_path):
        get_platform_registry()
        db_store = Store(str(tmp_path / "market_check.db"))
        asyncio.run(db_store.start())
        try:
            sg = Settings(db_store).load()
            market = PluginMarket(sg.get, db_store)

            for slug, _pid, _plat in NEW_SUITES:
                res = market.static_check(slug)
                assert res["ok"] is True, f"{slug} static_check failed: {res}"
                assert res["errors"] == [], f"{slug} static_check errors: {res['errors']}"
                assert res["code_scan"] == [], f"{slug} AST code scan findings: {res['code_scan']}"

            # 市场按平台严格筛选验证
            xhs_strict_ids = {
                e["manifest_plugin_id"]
                for e in market.search(platform="xiaohongshu", strict_platform=True)
            }
            bili_strict_ids = {
                e["manifest_plugin_id"]
                for e in market.search(platform="bilibili", strict_platform=True)
            }
            dy_strict_ids = {
                e["manifest_plugin_id"]
                for e in market.search(platform="douyin", strict_platform=True)
            }
            assert "xhs.ops.suite" in xhs_strict_ids
            assert "bilibili.ops.suite" not in xhs_strict_ids
            assert "bilibili.ops.suite" in bili_strict_ids
            assert "xhs.ops.suite" not in bili_strict_ids
            assert "xhs.ops.suite" not in dy_strict_ids
            assert "bilibili.ops.suite" not in dy_strict_ids
        finally:
            asyncio.run(db_store.close())

    def test_plugin_matches_platform_strict_isolation(self):
        xhs_mf = json.loads((MARKET_ROOT / "xhs-ops-suite" / "manifest.json").read_text("utf-8"))
        bili_mf = json.loads((MARKET_ROOT / "bilibili-ops-suite" / "manifest.json").read_text("utf-8"))

        # 小红书插件仅匹配 xiaohongshu 与 all
        assert plugin_matches_platform(xhs_mf, "xiaohongshu") is True
        assert plugin_matches_platform(xhs_mf, "xiaohongshu", strict=True) is True
        assert plugin_matches_platform(xhs_mf, "all") is True
        for other in ("douyin", "bilibili", "kuaishou", "wechat_channels", "global"):
            assert plugin_matches_platform(xhs_mf, other) is False, f"xhs leaked to {other}"
            assert plugin_matches_platform(xhs_mf, other, strict=True) is False

        # B站插件仅匹配 bilibili 与 all
        assert plugin_matches_platform(bili_mf, "bilibili") is True
        assert plugin_matches_platform(bili_mf, "bilibili", strict=True) is True
        assert plugin_matches_platform(bili_mf, "all") is True
        for other in ("douyin", "xiaohongshu", "kuaishou", "wechat_channels", "global"):
            assert plugin_matches_platform(bili_mf, other) is False, f"bilibili leaked to {other}"
            assert plugin_matches_platform(bili_mf, other, strict=True) is False


# =====================================================================
# 2. 隔离 PluginManager 运行时、声明式 UI、事件流与 RPC 动作端到端测试
# =====================================================================

class TestNewPlatformPluginsRuntime:
    def test_xhs_and_bilibili_end_to_end_lifecycle_ui_events_and_actions(
        self, tmp_path, monkeypatch
    ):
        asyncio.run(self._run_e2e(tmp_path, monkeypatch))

    async def _run_e2e(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        get_platform_registry()

        # 防止抖音账号测试意外触发外网 webid
        monkeypatch.setattr(
            acc_mod,
            "fetch_webid_sync",
            lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("unexpected fetch_webid_sync")),
        )

        # 构造隔离的多租户多平台账号库
        acc_store = AccountStore(str(tmp_path / "accounts.json"))
        acc_store.add(
            label="租户小红书1",
            cookies={"a1": "xhs_a1_1", "web_session": "xhs_ws_1"},
            account_id="xhs_t1_a",
            owner_id="tenant-a",
            platform="xiaohongshu",
        )
        acc_store.add(
            label="租户小红书2",
            cookies={"a1": "xhs_a1_2", "web_session": "xhs_ws_2"},
            account_id="xhs_t1_b",
            owner_id="tenant-a",
            platform="xiaohongshu",
        )
        acc_store.add(
            label="其他租户小红书",
            cookies={"a1": "xhs_a1_other", "web_session": "xhs_ws_other"},
            account_id="xhs_t2_a",
            owner_id="tenant-b",
            platform="xiaohongshu",
        )
        acc_store.add(
            label="租户B站主号",
            cookies={"SESSDATA": "bili_sess_1", "bili_jct": "bili_jct_1"},
            account_id="bili_t1_a",
            owner_id="tenant-a",
            platform="bilibili",
        )
        acc_store.add(
            label="租户抖音号",
            cookies={"sessionid": "dy_s", "UIFID": "dy_u", "webid": "7123456789012345678"},
            account_id="dy_t1_a",
            owner_id="tenant-a",
            platform="douyin",
        )
        monkeypatch.setattr(acc_mod, "store", lambda: acc_store)

        db_store = Store(str(tmp_path / "runtime.db"))
        await db_store.start()
        try:
            sg = Settings(db_store).load()
            bus = EventBus()

            # 将双官方插件复制到隔离临时目录加载，避免测试在仓库目录残留 __pycache__
            iso_install_dir = tmp_path / "installed"
            iso_install_dir.mkdir(parents=True, exist_ok=True)
            for slug, _pid, _plat in NEW_SUITES:
                src_dir = (INSTALLED_ROOT / slug) if (INSTALLED_ROOT / slug).is_dir() else (MARKET_ROOT / slug)
                shutil.copytree(
                    src_dir,
                    iso_install_dir / slug,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                )

            # 可动态切换的 LLM router（先测无 LLM 优雅兜底，再测 Mock LLM）
            llm_holder: Dict[str, Any] = {"router": None}
            pm = PluginManager(
                store=db_store,
                settings=sg,
                bus=bus,
                supervisor=_FakeSupervisor(),
                install_dir=str(iso_install_dir),
                llm_getter=lambda: llm_holder["router"],
            )

            # 为双套件设定租户归属（tenant-a）并加载启用
            pm.set_pending_owner("xhs.ops.suite", "tenant-a")
            pm.set_pending_owner("bilibili.ops.suite", "tenant-a")

            await pm.load("xhs.ops.suite")
            await pm.enable("xhs.ops.suite")
            await pm.load("bilibili.ops.suite")
            await pm.enable("bilibili.ops.suite")

            xhs_rec = pm.get_record("xhs.ops.suite")
            bili_rec = pm.get_record("bilibili.ops.suite")
            assert xhs_rec is not None and xhs_rec.enabled is True
            assert bili_rec is not None and bili_rec.enabled is True

            # -------------------------------------------------- 1) 初始声明式 UI 面板校验
            xhs_ui = await pm.resolve_panels("xhs.ops.suite")
            assert xhs_ui["ok"] is True
            assert len(xhs_ui["panels"]) == 1
            xhs_panel = xhs_ui["panels"][0]
            assert xhs_panel["ok"] is True
            assert xhs_panel["panel_key"] == "xhs_overview"
            for comp in xhs_panel["components"]:
                assert comp["error"] is None, f"xhs component error: {comp}"

            # 仅统计 tenant-a 的小红书账号（2 个），绝不含 tenant-b 或 B站/抖音账号
            assert _find_component(xhs_panel, "kpi_accounts")["data"]["value"] == 2
            assert _find_component(xhs_panel, "kpi_captured_notes")["data"]["value"] == 0
            assert _find_component(xhs_panel, "kpi_generated_drafts")["data"]["value"] == 0
            xhs_form = _find_component(xhs_panel, "xhs_settings_form")["data"]
            assert xhs_form["values"]["default_tone"] == "种草真诚风"
            assert xhs_form["values"]["max_hashtags"] == 6
            assert xhs_form["values"]["auto_capture_log"] is True
            assert "xhs.ops.suite" in _find_component(xhs_panel, "guide_markdown")["data"]["markdown"]

            bili_ui = await pm.resolve_panels("bilibili.ops.suite")
            assert bili_ui["ok"] is True
            assert len(bili_ui["panels"]) == 1
            bili_panel = bili_ui["panels"][0]
            assert bili_panel["ok"] is True
            assert bili_panel["panel_key"] == "bilibili_overview"
            for comp in bili_panel["components"]:
                assert comp["error"] is None, f"bilibili component error: {comp}"

            # 仅统计 tenant-a 的 B站账号（1 个）
            assert _find_component(bili_panel, "kpi_accounts")["data"]["value"] == 1
            assert _find_component(bili_panel, "kpi_tracked_videos")["data"]["value"] == 0
            assert _find_component(bili_panel, "kpi_danmaku_hits")["data"]["value"] == 0
            bili_form = _find_component(bili_panel, "bili_settings_form")["data"]
            assert bili_form["values"]["summary_style"] == "结构化要点"
            assert bili_form["values"]["track_live_alerts"] is True
            assert "bilibili.ops.suite" in _find_component(bili_panel, "guide_markdown")["data"]["markdown"]

            # -------------------------------------------------- 2) 事件总线分发 & 面板实时更新
            assert bus.publish(
                "xhs.note.captured",
                {
                    "account_id": "xhs_t1_a",
                    "note_id": "note_6688",
                    "title": "秋冬敏感肌修护面霜实测",
                    "author": "成分党小鱼",
                    "likes": 1280,
                },
            ) >= 1
            assert bus.publish(
                "xhs.comment.received",
                {
                    "account_id": "xhs_t1_a",
                    "note_id": "note_6688",
                    "comment_id": "cmt_001",
                    "content": "请问干敏皮冬天用够保湿吗？",
                },
            ) >= 1

            assert bus.publish(
                "bilibili.video.captured",
                {
                    "account_id": "bili_t1_a",
                    "bvid": "BV1xx411c7mD",
                    "aid": "170001",
                    "title": "Python异步架构深度拆解",
                    "up_name": "代码研究局",
                    "views": 54320,
                },
            ) >= 1
            assert bus.publish(
                "bilibili.live.danmaku",
                {
                    "account_id": "bili_t1_a",
                    "room_id": "22637261",
                    "uid": "889900",
                    "uname": "前端摸鱼侠",
                    "content": "前方高能！UP主这波架构讲得太清楚了",
                },
            ) >= 1
            assert bus.publish(
                "bilibili.comment.received",
                {
                    "account_id": "bili_t1_a",
                    "oid": "170001",
                    "rpid": "90001",
                    "content": "已三连，求下一期源码解析！",
                },
            ) >= 1

            await bus.drain()

            # 复检小红书面板 KPI 与表格
            xhs_panel2 = (await pm.resolve_panels("xhs.ops.suite"))["panels"][0]
            assert _find_component(xhs_panel2, "kpi_captured_notes")["data"]["value"] == 1
            xhs_rows = _find_component(xhs_panel2, "recent_notes_table")["data"]["rows"]
            assert len(xhs_rows) == 1
            assert xhs_rows[0]["note_id"] == "note_6688"
            assert xhs_rows[0]["likes"] == 1280

            # 复检 B站面板 KPI 与表格
            bili_panel2 = (await pm.resolve_panels("bilibili.ops.suite"))["panels"][0]
            assert _find_component(bili_panel2, "kpi_tracked_videos")["data"]["value"] == 1
            assert _find_component(bili_panel2, "kpi_danmaku_hits")["data"]["value"] == 1
            bili_rows = _find_component(bili_panel2, "recent_videos_table")["data"]["rows"]
            assert any(r["bvid"] == "BV1xx411c7mD" and r["views"] == 54320 for r in bili_rows)
            assert any(r["bvid"] == "LIVE:22637261" for r in bili_rows)

            # -------------------------------------------------- 3) 小红书 RPC 动作测试（无 LLM 兜底 + LLM 模式）
            xhs_inst = xhs_rec.instance
            note_fb = await xhs_inst.action_generate_note_copy(
                topic="通勤防晒隔离推荐",
                style="避坑测评风",
                keywords=["不搓泥", "油皮友好"],
            )
            assert note_fb["ok"] is True
            assert note_fb["used_llm"] is False
            assert note_fb["fallback"] is True
            assert len(note_fb["titles"]) == 3
            assert note_fb["title"]
            assert note_fb["body"]
            assert len(note_fb["hashtags"]) <= 6
            assert all(tag.startswith("#") for tag in note_fb["hashtags"])

            reply_fb = await xhs_inst.action_reply_comment(
                note_title="通勤防晒隔离推荐",
                comment_text="姐妹求问大油皮夏天用会暗沉吗？",
                persona="闺蜜聊天风",
            )
            assert reply_fb["ok"] is True
            assert reply_fb["used_llm"] is False
            assert reply_fb["reply"]

            # 录入并广播笔记（验证广播给外部订阅者且自身不重复计数）
            xhs_bus_seen: List[Dict[str, Any]] = []
            bus.subscribe("xhs.note.captured", lambda ev: xhs_bus_seen.append(ev.payload))
            rec_note_res = xhs_inst.action_record_note(
                note_id="note_9900",
                title="早八极速妆容5分钟出门",
                author="化妆师阿乐",
                likes=660,
            )
            await bus.drain()
            assert rec_note_res["ok"] is True
            assert rec_note_res["emitted"] is True
            assert len(xhs_bus_seen) == 1
            assert xhs_bus_seen[0]["note_id"] == "note_9900"
            assert xhs_inst.kpi_captured_notes()["value"] == 2  # 1 外部事件 + 1 action_record_note，无双计

            xhs_status = xhs_inst.action_status()
            assert xhs_status["ok"] is True
            assert xhs_status["platform"] == "xiaohongshu"
            assert xhs_status["account_count"] == 2
            assert xhs_status["captured_notes"] == 2
            assert xhs_status["received_comments"] == 1
            assert xhs_status["generated_drafts"] == 2

            # -------------------------------------------------- 4) B站 RPC 动作测试（无 LLM 兜底 + 弹幕过滤 + 广播）
            bili_inst = bili_rec.instance
            sum_fb = await bili_inst.action_summarize_video(
                title="2026前端工程化实战全流程",
                desc="涵盖 Vite 构架优化、Monorepo 与自动化测试。",
                bvid="BV1ab411c7xy",
            )
            assert sum_fb["ok"] is True
            assert sum_fb["used_llm"] is False
            assert sum_fb["summary"]
            assert len(sum_fb["highlights"]) >= 3
            assert len(sum_fb["danmaku_prompts"]) >= 2

            pin_fb = await bili_inst.action_draft_pinned_comment(
                title="2026前端工程化实战全流程",
                goal="三连引导",
            )
            assert pin_fb["ok"] is True
            assert pin_fb["used_llm"] is False
            assert "三连" in pin_fb["pinned_comment"]

            bili_bus_seen: List[Dict[str, Any]] = []
            bus.subscribe("bilibili.video.captured", lambda ev: bili_bus_seen.append(ev.payload))
            rec_vid_res = bili_inst.action_record_video(
                bvid="BV1zz411k899",
                title="零基础搭建高并发事件总线",
                up_name="架构师老周",
                views=8800,
            )
            await bus.drain()
            assert rec_vid_res["ok"] is True
            assert rec_vid_res["emitted"] is True
            assert len(bili_bus_seen) == 1
            assert bili_bus_seen[0]["bvid"] == "BV1zz411k899"
            assert bili_inst.kpi_tracked_videos()["value"] == 2  # 1 外部事件 + 1 action_record_video

            # 验证弹幕关键词过滤生效
            bili_rec.ctx.config["danmaku_keyword_filter"] = "抽奖,福利"
            bus.publish("bilibili.live.danmaku", {"room_id": "22637261", "uid": "1", "content": "普通路过弹幕"})
            bus.publish("bilibili.live.danmaku", {"room_id": "22637261", "uid": "2", "content": "参与抽奖拉满！"})
            await bus.drain()
            assert bili_inst.kpi_danmaku_hits()["value"] == 2  # 之前 1 条 + 命中「抽奖」1 条

            bili_status = bili_inst.action_status()
            assert bili_status["ok"] is True
            assert bili_status["platform"] == "bilibili"
            assert bili_status["account_count"] == 1
            assert bili_status["tracked_videos"] == 2
            assert bili_status["danmaku_hits"] == 2
            assert bili_status["received_comments"] == 1
            assert bili_status["summaries_generated"] == 1

            # -------------------------------------------------- 5) 接入 Mock LLM 路由器验证 AI 路径
            llm_holder["router"] = _FakeLLMRouter(
                {
                    "笔记主题：咖啡机选购": json.dumps(
                        {
                            "titles": ["家用咖啡机怎么选？3款实测不踩雷☕️", "咖啡脑袋必看选购清单"],
                            "body": "实测三款入门半自动咖啡机，从萃取压力到打奶泡体验全拆解～",
                            "hashtags": ["#咖啡机推荐", "#居家咖啡角", "#好物测评"],
                        },
                        ensure_ascii=False,
                    ),
                    "粉丝评论：": "宝子太懂了🥰 入门款控温确实最关键，建议先看带 PID 的机型呀～",
                    "视频简介：": json.dumps(
                        {
                            "summary": "### Rust 并发核心要点\n- 所有权与 Send/Sync 约束\n- Tokio 异步调度实践",
                            "highlights": ["Send/Sync 零成本线程安全", "Tokio 多线程工作窃取模型"],
                            "danmaku_prompts": ["学过 Rust 的同学弹幕扣个 1！"],
                        },
                        ensure_ascii=False,
                    ),
                    "运营目标：": "📌 UP主置顶：本期源码已同步仓库，觉得硬核记得一键三连支持一下！",
                }
            )

            note_ai = await xhs_inst.action_generate_note_copy(topic="咖啡机选购", keywords=["半自动"])
            assert note_ai["ok"] is True
            assert note_ai["used_llm"] is True
            assert note_ai["model"] == "mock-llm-v1"
            assert "咖啡机" in note_ai["title"]
            assert "#咖啡机推荐" in note_ai["hashtags"]

            reply_ai = await xhs_inst.action_reply_comment(
                note_title="咖啡机选购",
                comment_text="入门款控温稳不稳？",
            )
            assert reply_ai["ok"] is True
            assert reply_ai["used_llm"] is True
            assert "PID" in reply_ai["reply"]

            sum_ai = await bili_inst.action_summarize_video(
                title="Rust并发编程实战",
                bvid="BV1rs999999",
            )
            assert sum_ai["ok"] is True
            assert sum_ai["used_llm"] is True
            assert "Tokio" in sum_ai["summary"]

            pin_ai = await bili_inst.action_draft_pinned_comment(
                title="Rust并发编程实战",
                goal="三连引导",
            )
            assert pin_ai["ok"] is True
            assert pin_ai["used_llm"] is True
            assert "一键三连" in pin_ai["pinned_comment"]

            # -------------------------------------------------- 6) 干净停用生命周期
            await pm.disable("xhs.ops.suite")
            await pm.disable("bilibili.ops.suite")
            assert xhs_rec.enabled is False
            assert bili_rec.enabled is False
            assert xhs_inst.action_status()["enabled"] is False
            assert bili_inst.action_status()["enabled"] is False
            await bus.drain()
            await asyncio.sleep(0.05)
            await db_store.flush()
        finally:
            await db_store.close()
