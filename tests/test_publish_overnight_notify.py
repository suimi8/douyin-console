# -*- coding: utf-8 -*-
"""隔夜排期续跑、统一通知中心、Webhook 格式化与抖音发前封面/文案核验测试。"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from console import notify_hub
from console import publish_overnight as ov
from console.platforms import douyin_publish as dp

BJ_TZ = timezone(timedelta(hours=8))


def test_plan_next_slot_within_window_and_interval(tmp_path: Path) -> None:
    db = tmp_path / "console.db"
    ov.upsert_account_rule(
        "u1", "acc_a",
        daily_quota=3,
        window_start_hhmm="09:00",
        window_end_hhmm="22:00",
        min_interval_min=45,
        rollover_enabled=True,
        db_path=db,
    )
    now = datetime(2026, 6, 1, 10, 0, 0, tzinfo=BJ_TZ)
    slot1 = ov.plan_next_slot("u1", "acc_a", now=now, db_path=db)
    assert slot1 == "2026-06-01 10:00:00"

    ov.enqueue_overnight_item("u1", "acc_a", title="t1", now=now, db_path=db)
    slot2 = ov.plan_next_slot("u1", "acc_a", now=now, db_path=db)
    assert slot2 == "2026-06-01 10:45:00"


def test_plan_next_slot_quota_full_and_past_window_rollover(tmp_path: Path) -> None:
    db = tmp_path / "console.db"
    ov.upsert_account_rule(
        "u1", "acc_b",
        daily_quota=2,
        window_start_hhmm="09:30",
        window_end_hhmm="21:00",
        min_interval_min=30,
        rollover_enabled=True,
        db_path=db,
    )
    now = datetime(2026, 6, 1, 10, 0, 0, tzinfo=BJ_TZ)
    ov.enqueue_overnight_item("u1", "acc_b", title="t1", now=now, db_path=db)
    ov.enqueue_overnight_item("u1", "acc_b", title="t2", now=now, db_path=db)

    # 今日配额已满(2/2) -> 自动顺延至次日 09:30
    slot3 = ov.plan_next_slot("u1", "acc_b", now=now, db_path=db)
    assert slot3 == "2026-06-02 09:30:00"

    # 超过今日窗口结束时间(21:30 > 21:00) -> 自动顺延至次日 09:30
    late = datetime(2026, 6, 1, 21, 30, 0, tzinfo=BJ_TZ)
    ov.upsert_account_rule(
        "u1", "acc_c",
        daily_quota=5,
        window_start_hhmm="09:30",
        window_end_hhmm="21:00",
        min_interval_min=30,
        rollover_enabled=True,
        db_path=db,
    )
    slot_late = ov.plan_next_slot("u1", "acc_c", now=late, db_path=db)
    assert slot_late == "2026-06-02 09:30:00"

    # 关闭顺延时应报错
    ov.upsert_account_rule(
        "u1", "acc_c",
        daily_quota=5,
        window_start_hhmm="09:30",
        window_end_hhmm="21:00",
        min_interval_min=30,
        rollover_enabled=False,
        db_path=db,
    )
    with pytest.raises(ValueError):
        ov.plan_next_slot("u1", "acc_c", now=late, db_path=db)


def test_rollover_expired_items_and_emit_notification(tmp_path: Path) -> None:
    db = tmp_path / "console.db"
    ov.upsert_account_rule(
        "u1", "acc_roll",
        daily_quota=5,
        window_start_hhmm="09:00",
        window_end_hhmm="22:00",
        min_interval_min=30,
        rollover_enabled=True,
        db_path=db,
    )
    item = ov.enqueue_overnight_item(
        "u1", "acc_roll",
        title="missed-item",
        scheduled_at="2026-06-01 21:00:00",
        db_path=db,
    )
    assert item["status"] == "queued"

    # 午夜过后执行顺延（2026-06-02 01:00）
    after_midnight = datetime(2026, 6, 2, 1, 0, 0, tzinfo=BJ_TZ)
    res = ov.rollover_expired_items("u1", now=after_midnight, dispatch_webhooks=False, db_path=db)
    assert res["rolled_over_count"] == 1
    assert res["items"][0]["status"] == "rolled_over"
    assert res["items"][0]["scheduled_at"] == "2026-06-02 09:00:00"

    # 应自动写入一条通知
    notifs = notify_hub.list_notifications("u1", unread_only=True, db_path=db)
    assert len(notifs) == 1
    assert notifs[0]["category"] == "publish"
    assert "顺延" in notifs[0]["title"]


def test_build_batch_report_summary_and_breakdown(tmp_path: Path) -> None:
    db = tmp_path / "console.db"
    now = datetime(2026, 6, 5, 12, 0, 0, tzinfo=BJ_TZ)
    i1 = ov.enqueue_overnight_item("u1", "acc1", title="a", now=now, db_path=db)
    i2 = ov.enqueue_overnight_item("u1", "acc1", title="b", now=now, db_path=db)
    i3 = ov.enqueue_overnight_item("u1", "acc2", title="c", now=now, db_path=db)
    i4 = ov.enqueue_overnight_item("u1", "acc2", title="d", now=now, db_path=db)

    with sqlite3.connect(str(db)) as conn:
        conn.execute("UPDATE publish_overnight_queue SET status = 'done' WHERE id = ?", (i1["id"],))
        conn.execute("UPDATE publish_overnight_queue SET status = 'failed' WHERE id = ?", (i2["id"],))
        conn.execute("UPDATE publish_overnight_queue SET status = 'need_verify' WHERE id = ?", (i3["id"],))
        conn.execute("UPDATE publish_overnight_queue SET status = 'rolled_over' WHERE id = ?", (i4["id"],))
        conn.commit()

    rep = ov.build_batch_report("u1", days=7, now=now, db_path=db)
    assert rep["total"] == 4
    assert rep["done"] == 1
    assert rep["failed"] == 1
    assert rep["need_verify"] == 1
    assert rep["rolled_over"] == 1
    # 1 / (1 + 1 + 1) = 33.33%
    assert rep["success_rate"] == 33.33
    assert len(rep["by_account"]) == 2


def test_notify_hub_crud_ssrf_and_payload_formats(tmp_path: Path) -> None:
    db = tmp_path / "console.db"
    n1 = notify_hub.emit_notification("u2", "warn", "risk_control", "触发风控", "请完成安全校验", dispatch_webhooks=False, db_path=db)
    n2 = notify_hub.emit_notification("u2", "success", "publish", "发布成功", "作品已上线", dispatch_webhooks=False, db_path=db)
    assert notify_hub.unread_count("u2", db_path=db) == 2
    assert len(notify_hub.list_notifications("u2", unread_only=True, db_path=db)) == 2

    assert notify_hub.mark_read("u2", notification_id=n1["id"], db_path=db) == 1
    assert notify_hub.unread_count("u2", db_path=db) == 1
    assert notify_hub.mark_read("u2", notification_id=None, db_path=db) == 1
    assert notify_hub.unread_count("u2", db_path=db) == 0
    assert n2["id"] in {x["id"] for x in notify_hub.list_notifications("u2", db_path=db)}

    # SSRF 拦截校验
    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8848/hook",
        "http://localhost:9000/hook",
        "ftp://example.com/hook",
    ):
        with pytest.raises(ValueError):
            notify_hub.upsert_channel("u2", "webhook", "bad", bad_url, db_path=db)

    ch = notify_hub.upsert_channel("u2", "wecom", "运营群", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo", db_path=db)
    assert len(notify_hub.list_channels("u2", db_path=db)) == 1
    assert notify_hub.delete_channel("u2", ch["id"], db_path=db) is True
    assert len(notify_hub.list_channels("u2", db_path=db)) == 0


def test_webhook_payload_builders() -> None:
    wecom = notify_hub.build_webhook_payload("wecom", "发布完成", "作品A已发布", level="success")
    assert wecom["msgtype"] == "markdown"
    assert "发布完成" in wecom["markdown"]["content"]

    ding = notify_hub.build_webhook_payload("dingtalk", "风控提醒", "需人工验证", level="warn")
    assert ding["msgtype"] == "markdown"
    assert "风控提醒" in ding["markdown"]["title"]
    assert "需人工验证" in ding["markdown"]["text"]

    feishu = notify_hub.build_webhook_payload("feishu", "任务失败", "网络超时", level="error")
    assert feishu["msgtype"] == "interactive"
    assert feishu["card"]["header"]["template"] == "red"

    generic = notify_hub.build_webhook_payload("webhook", "系统事件", "ok", level="info", category="system")
    assert generic["level"] == "info"
    assert generic["title"] == "系统事件"


class _MockPage:
    def __init__(self, result):
        self._result = result
        self.calls = []

    async def evaluate(self, script, arg=None):
        self.calls.append((script, arg))
        return self._result


def test_douyin_cover_blank_check_and_caption_readback() -> None:
    blank_page = _MockPage({"found": True, "source": "canvas", "non_black_ratio": 0.0, "rgb_variance": 0.0})
    res_blank = asyncio.run(dp._check_cover_not_blank(blank_page, sample_w=18, sample_h=24))
    assert res_blank["ok"] is False
    assert res_blank["is_blank"] is True
    assert blank_page.calls[0][1] == {"w": 18, "h": 24}

    ok_page = _MockPage({"found": True, "source": "img", "non_black_ratio": 0.86, "rgb_variance": 512.4})
    res_ok = asyncio.run(dp._check_cover_not_blank(ok_page))
    assert res_ok["ok"] is True
    assert res_ok["is_blank"] is False

    cap_ok_page = _MockPage("爆款口播实测干货\n今天分享三个实用技巧 #口播干货 #效率工具")
    r_cap_ok = asyncio.run(
        dp._verify_caption_readback(cap_ok_page, expected_title="爆款口播实测干货", expected_topics=["口播干货", "#效率工具"])
    )
    assert r_cap_ok["ok"] is True
    assert r_cap_ok["title_matched"] is True
    assert r_cap_ok["missing_topics"] == []

    cap_bad_page = _MockPage("不相关正文内容 #口播干货")
    r_cap_bad = asyncio.run(
        dp._verify_caption_readback(cap_bad_page, expected_title="爆款口播实测干货", expected_topics=["口播干货", "丢失话题"])
    )
    assert r_cap_bad["ok"] is False
    assert r_cap_bad["title_matched"] is False
    assert r_cap_bad["missing_topics"] == ["#丢失话题"]
