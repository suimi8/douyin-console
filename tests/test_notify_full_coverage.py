# -*- coding: utf-8 -*-
"""统一通知中心全功能域覆盖、防刷屏去重、min_level/events 过滤、PluginContext.notify 与 LiveEventBus 桥接测试。"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List

import pytest

from console import live_bus, notify_hub
from console.plugin_host import PluginContext


def test_list_categories_covers_all_12_domains_and_system() -> None:
    cats = notify_hub.list_categories()
    keys = [c["key"] for c in cats]
    expected = [
        "publish", "risk_control", "auto_edit", "live",
        "parse_collect", "engagement", "growth_outbound", "ecommerce",
        "ai_proxy", "analytics", "media_assets", "account_system", "system",
    ]
    assert keys == expected
    assert tuple(keys) == notify_hub.ALL_CATEGORIES
    for item in cats:
        assert item["zh"] and item["en"]


def test_safe_emit_dedup_and_never_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "notify_dedup.db"
    notify_hub._DEDUP_CACHE.clear()

    r1 = notify_hub.safe_emit(
        "u_dedup", "warn", "live", "开播提醒", "房间 101 开播",
        dispatch_webhooks=False, dedup_key="room_101", dedup_window_s=60, db_path=db,
    )
    assert r1 is not None
    assert r1["category"] == "live"

    # 同一 dedup_key 在窗口内被去重
    r2 = notify_hub.safe_emit(
        "u_dedup", "warn", "live", "开播提醒", "重复事件",
        dispatch_webhooks=False, dedup_key="room_101", dedup_window_s=60, db_path=db,
    )
    assert r2 is None

    # 不同 dedup_key 或不同 category 正常写入
    r3 = notify_hub.safe_emit(
        "u_dedup", "info", "live", "另一房间", "房间 102 开播",
        dispatch_webhooks=False, dedup_key="room_102", dedup_window_s=60, db_path=db,
    )
    assert r3 is not None
    assert len(notify_hub.list_notifications("u_dedup", db_path=db)) == 2

    # 内部异常必须被吞掉，永不抛出
    def _boom(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        raise RuntimeError("db disk full")

    monkeypatch.setattr(notify_hub, "emit_notification", _boom)
    assert notify_hub.safe_emit("u_dedup", "error", "system", "t", "m", db_path=db) is None


def test_webhook_min_level_events_filter_and_legacy_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 模拟不含 min_level 列的历史旧表，验证无缝 ALTER TABLE 迁移
    db = tmp_path / "legacy_notify.db"
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            """
            CREATE TABLE console_notify_channels (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                channel_type TEXT NOT NULL,
                name TEXT NOT NULL,
                webhook_url TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                events_json TEXT NOT NULL DEFAULT '[]',
                updated_at REAL NOT NULL
            )
            """
        )
        conn.commit()
    notify_hub._INITIALIZED_DBS.discard(str(db.resolve()))

    # 渠道1：仅订阅 ai_proxy 且 min_level=warn
    ch1 = notify_hub.upsert_channel(
        "u_f", "webhook", "ai-warn", "https://example.com/hook1",
        events=["ai_proxy"], min_level="warn", db_path=db,
    )
    assert ch1["min_level"] == "warn"
    # 渠道2：订阅全部（events=[]）且 min_level=error
    ch2 = notify_hub.upsert_channel(
        "u_f", "webhook", "all-err", "https://example.com/hook2",
        events=[], min_level="error", db_path=db,
    )
    assert ch2["min_level"] == "error"

    sent: List[str] = []
    monkeypatch.setattr(
        notify_hub, "_send_webhook_sync",
        lambda url, body, timeout_s=8.0: (sent.append(url) or {"ok": True, "status_code": 200, "detail": "ok"}),
    )

    # ai_proxy + success -> 均低于 warn/error，不推送
    notify_hub._dispatch_webhooks("u_f", {"category": "ai_proxy", "level": "success", "title": "ok", "message": "m"}, db_path=db, sync=True)
    assert sent == []

    # ai_proxy + warn -> 仅匹配 ch1
    notify_hub._dispatch_webhooks("u_f", {"category": "ai_proxy", "level": "warn", "title": "w", "message": "m"}, db_path=db, sync=True)
    assert sent == ["https://example.com/hook1"]

    # ecommerce + error -> 仅匹配 ch2（ch1 分类不匹配）
    sent.clear()
    notify_hub._dispatch_webhooks("u_f", {"category": "ecommerce", "level": "error", "title": "e", "message": "m"}, db_path=db, sync=True)
    assert sent == ["https://example.com/hook2"]


def test_list_notifications_category_and_level_filters(tmp_path: Path) -> None:
    db = tmp_path / "filter_list.db"
    notify_hub.emit_notification("u_list", "info", "analytics", "报表完成", "日报已生成", dispatch_webhooks=False, db_path=db)
    notify_hub.emit_notification("u_list", "warn", "analytics", "指标异常", "转化下降", dispatch_webhooks=False, db_path=db)
    notify_hub.emit_notification("u_list", "error", "ecommerce", "挂车失败", "商品已下架", dispatch_webhooks=False, db_path=db)

    assert len(notify_hub.list_notifications("u_list", category="analytics", db_path=db)) == 2
    assert len(notify_hub.list_notifications("u_list", level="error", db_path=db)) == 1
    both = notify_hub.list_notifications("u_list", category="analytics", level="warn", db_path=db)
    assert len(both) == 1
    assert both[0]["title"] == "指标异常"


class _DummyBridge:
    def installer_owner_of(self, plugin_id: str) -> str:
        return "tenant_p1"


def test_plugin_context_notify_and_live_bus_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: List[Dict[str, Any]] = []

    def _fake_safe_emit(owner_id, level, category, title, message, payload=None, **kwargs):
        rec = {
            "owner_id": owner_id, "level": level, "category": category,
            "title": title, "message": message, "payload": payload, **kwargs,
        }
        captured.append(rec)
        return rec

    monkeypatch.setattr(notify_hub, "safe_emit", _fake_safe_emit)

    ctx = PluginContext(_DummyBridge(), "demo_plugin", {"id": "demo_plugin", "permissions": []})  # type: ignore[arg-type]
    res = ctx.notify("warn", "engagement", "私信限流", "触发每分钟上限", payload={"room": "r1"}, dedup_key="im_limit")
    assert res is not None
    assert captured[-1]["owner_id"] == "tenant_p1"
    assert captured[-1]["category"] == "engagement"
    assert captured[-1]["payload"]["plugin_id"] == "demo_plugin"
    assert captured[-1]["payload"]["room"] == "r1"
    assert captured[-1]["dedup_key"] == "im_limit"

    # LiveEventBus 高信号事件桥接 & 普通弹幕不桥接
    captured.clear()
    bus = live_bus.LiveEventBus()
    bus.publish("acc1", "room99", {"kind": "chat", "text": "hello"})
    assert captured == []

    bus.publish("acc1", "room99", {"kind": "stream_error", "owner_id": "u_live", "reason": "WS 断开"})
    assert len(captured) == 1
    assert captured[0]["owner_id"] == "u_live"
    assert captured[0]["category"] == "live"
    assert captured[0]["level"] == "error"
    assert captured[0]["dedup_window_s"] == 120
