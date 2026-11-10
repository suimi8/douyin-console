# -*- coding: utf-8 -*-
"""直播人气榜纯单元测试：不联网、不启动后台任务。"""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict

from console.live_rank import (
    PARTITIONS,
    LiveRankHub,
    build_feed_params,
    parse_feed_item,
)


def feed_item(**overrides: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "id": 7697264865148144424,
        "id_str": "7697264865148144424",
        "status": 2,
        "title": "深夜练歌房",
        "user_count": 13834,
        "start_time": 1792527800,
        "create_time": 1792527795,
        "like_count": 417,
        "stats": {"total_user": 800, "follow_count": 8, "like_count": 0},
        "owner": {
            "id": 123456,
            "id_str": "123456",
            "nickname": "小满",
            "short_id": 76317308,
            "web_rid": "76317308",
            "avatar_thumb": {"url_list": ["https://img.example/avatar.jpg"]},
        },
        "cover": {"url_list": ["https://img.example/cover.jpg"]},
        "base_category": 416,
        "category": 2522,
        "tags": ["音乐", "聊天"],
    }
    data.update(overrides)
    return {"type": 1, "rid": "rid-1", "data": data}


def board_row(
    room_id: str,
    user_count: int,
    *,
    started_at: int = 1000,
    like_count: int = 0,
    follow_count: int = 0,
    total_user: int | None = None,
    preview: bool = False,
) -> Dict[str, Any]:
    return {
        "room_id": room_id,
        "web_rid": room_id,
        "url": "https://live.douyin.com/%s" % room_id,
        "title": "房间 %s" % room_id,
        "anchor_id": "anchor-%s" % room_id,
        "anchor_name": "主播 %s" % room_id,
        "avatar": "",
        "cover": "",
        "user_count": user_count,
        "total_user": user_count * 2 if total_user is None else total_user,
        "like_count": like_count,
        "follow_count": follow_count,
        "started_at": started_at,
        "category": 416,
        "tags": [],
        "live": True,
        "preview": preview,
        "quality": "preview" if preview else "full",
    }


class ParseFeedItemTest(unittest.TestCase):
    def test_parse_synthetic_item(self) -> None:
        row = parse_feed_item(feed_item())
        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row["room_id"], "7697264865148144424")
        self.assertEqual(row["web_rid"], "76317308")
        self.assertEqual(row["url"], "https://live.douyin.com/76317308")
        self.assertEqual(row["title"], "深夜练歌房")
        self.assertEqual(row["anchor_id"], "123456")
        self.assertEqual(row["anchor_name"], "小满")
        self.assertEqual(row["avatar"], "https://img.example/avatar.jpg")
        self.assertEqual(row["cover"], "https://img.example/cover.jpg")
        self.assertEqual(row["user_count"], 13834)
        self.assertEqual(row["total_user"], 800)
        self.assertEqual(row["like_count"], 417)
        self.assertEqual(row["follow_count"], 8)
        self.assertEqual(row["started_at"], 1792527800)
        self.assertEqual(row["category"], 416)
        self.assertEqual(row["tags"], ["音乐", "聊天"])
        self.assertTrue(row["live"])
        self.assertFalse(row["preview"])
        self.assertEqual(row["quality"], "full")

    def test_rejects_invalid_items(self) -> None:
        self.assertIsNone(parse_feed_item(None))
        self.assertIsNone(parse_feed_item({"type": 1}))
        self.assertIsNone(parse_feed_item(feed_item(status=4)))
        self.assertIsNone(parse_feed_item(feed_item(user_count=0)))
        self.assertIsNone(parse_feed_item(feed_item(id_str="", id="")))
        self.assertIsNone(parse_feed_item(feed_item(status="bad")))

    def test_accepts_preview_status_zero_and_marks_preview(self) -> None:
        # 热门流的 preview 卡片 status=0，room_view_stats 仍显示 N 在线观众。
        row = parse_feed_item(feed_item(status=0, user_count=2526))
        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row["user_count"], 2526)
        self.assertTrue(row["preview"])
        self.assertEqual(row["quality"], "preview")

    def test_missing_stats_marks_preview_even_with_status_two(self) -> None:
        row = parse_feed_item(feed_item(stats=None))
        self.assertIsNotNone(row)
        assert row is not None
        self.assertTrue(row["preview"])
        self.assertEqual(row["quality"], "preview")
        self.assertEqual(row["total_user"], 0)
        self.assertEqual(row["follow_count"], 0)

        empty = parse_feed_item(feed_item(stats={}))
        self.assertIsNotNone(empty)
        assert empty is not None
        self.assertTrue(empty["preview"])


class RankingAndPeakTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.hub = LiveRankHub(
            interval_s=8, state_path=Path(self.tmp.name) / "state.json"
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_threshold_ranking_and_candidates(self) -> None:
        now = time.time()
        self.hub._ingest_rows(
            [
                board_row("a", 150_000, started_at=int(now) - 100),
                board_row("b", 120_000, started_at=int(now) - 100),
                board_row("c", 50_000, started_at=int(now) - 100),
            ],
            now=now,
        )
        top = self.hub.top(100_000)
        self.assertEqual(top["threshold"], 100_000)
        self.assertEqual(top["pool_size"], 3)
        self.assertEqual(top["qualified_count"], 2)
        self.assertEqual(top["full_count"], 3)
        self.assertEqual(top["preview_count"], 0)
        self.assertEqual([r["room_id"] for r in top["rooms"]], ["a", "b"])
        self.assertEqual([r["rank"] for r in top["rooms"]], [1, 2])
        self.assertEqual([r["room_id"] for r in top["candidates"]], ["c"])
        self.assertEqual(top["candidates"][0]["rank"], 3)
        self.assertEqual(top["max_user_count"], 150_000)

        all_rows = self.hub.top(0)
        self.assertEqual([r["rank"] for r in all_rows["rooms"]], [1, 2, 3])
        self.assertEqual(all_rows["candidates"], [])
        self.assertEqual(all_rows["qualified_count"], 3)

        clamped = self.hub.top(-500, limit=999)
        self.assertEqual(clamped["threshold"], 0)
        self.assertEqual(len(clamped["rooms"]), 3)

    def test_peak_session_resets_only_for_new_session(self) -> None:
        self.hub._ingest_rows([board_row("r", 100, started_at=1000)], now=1000)
        self.hub._ingest_rows([board_row("r", 150, started_at=1000)], now=1060)
        state = self.hub._rooms["r"]
        self.assertEqual(state.peak_session, 150)
        self.assertEqual(state.peak_all, 150)

        self.hub._ingest_rows([board_row("r", 90, started_at=2000)], now=1120)
        self.assertEqual(state.peak_session, 90)
        self.assertEqual(state.peak_all, 150)

    def test_second_appearance_updates_peak_and_samples(self) -> None:
        now = time.time()
        self.hub._ingest_rows(
            [board_row("r", 100, started_at=1000, like_count=10)],
            now=now - 60,
        )
        state = self.hub._rooms["r"]
        self.assertEqual(len(state.samples), 1)
        # 只有一条样本时不能伪造赞速/涨速。
        first = self.hub.top(0)["rooms"][0]
        self.assertEqual(first["likes_per_min"], 0)
        self.assertEqual(first["viewers_per_min"], 0)

        self.hub._ingest_rows(
            [board_row("r", 160, started_at=1000, like_count=70)],
            now=now,
        )
        self.assertEqual(len(state.samples), 2)
        self.assertEqual(state.peak_session, 160)
        self.assertEqual(state.peak_all, 160)
        row = {r["room_id"]: r for r in self.hub.top(0)["rooms"]}["r"]
        self.assertEqual(row["likes_per_min"], 60)
        self.assertEqual(row["viewers_per_min"], 60)

    def test_refresh_fetches_two_pages_and_survives_one_failure(self) -> None:
        calls = []

        def fetch_page(variant: int, offset: int, partition: int) -> Dict[str, Any]:
            calls.append((variant, offset, partition))
            if len(calls) == 1:
                raise RuntimeError("page one down")
            return {"status_code": 0, "data": [feed_item()]}

        async def skip_top(_now: float | None = None) -> int:
            return 0

        self.hub._fetch_page = fetch_page  # type: ignore[method-assign]
        self.hub._refresh_top_rooms = skip_top  # type: ignore[method-assign]
        ok = asyncio.run(self.hub.refresh())
        self.assertTrue(ok)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][2], 0)
        self.assertEqual(calls[1][2], 0)
        self.assertEqual(self.hub._requests, 2)
        self.assertEqual(self.hub._cycles, 1)
        self.assertIsNone(self.hub._last_error)
        self.assertEqual(self.hub.top(0)["pool_size"], 1)

        def fail_page(variant: int, offset: int, partition: int) -> Dict[str, Any]:
            raise RuntimeError("both pages down")

        self.hub._fetch_page = fail_page  # type: ignore[method-assign]
        ok = asyncio.run(self.hub.refresh())
        self.assertFalse(ok)
        self.assertIsNotNone(self.hub._last_error)

    def test_rates_and_negative_clamp(self) -> None:
        now = time.time()
        self.hub._ingest_rows(
            [board_row("up", 100, started_at=int(now) - 120, like_count=10, follow_count=1)],
            now=now - 60,
        )
        self.hub._ingest_rows(
            [board_row("up", 160, started_at=int(now) - 120, like_count=130, follow_count=31)],
            now=now,
        )
        self.hub._ingest_rows(
            [board_row("down", 500, started_at=int(now) - 120, like_count=500, follow_count=5)],
            now=now - 60,
        )
        self.hub._ingest_rows(
            [board_row("down", 400, started_at=int(now) - 120, like_count=400, follow_count=4)],
            now=now,
        )
        rows = {r["room_id"]: r for r in self.hub.top(0)["rooms"]}
        self.assertEqual(rows["up"]["likes_per_min"], 120)
        self.assertEqual(rows["up"]["follows_per_min"], 30)
        self.assertEqual(rows["up"]["viewers_per_min"], 60)
        self.assertGreaterEqual(rows["up"]["duration_s"], 119)
        self.assertEqual(rows["down"]["likes_per_min"], 0)
        self.assertEqual(rows["down"]["follows_per_min"], 0)
        self.assertEqual(rows["down"]["viewers_per_min"], 0)

    def test_preview_row_does_not_overwrite_full_metrics(self) -> None:
        now = time.time()
        self.hub._ingest_rows(
            [board_row("mix", 100, started_at=1000, like_count=50, total_user=900)],
            now=now - 60,
        )
        self.hub._ingest_rows(
            [board_row("mix", 140, started_at=0, preview=True, like_count=0, total_user=0)],
            now=now,
        )
        state = self.hub._rooms["mix"]
        self.assertEqual(state.info["user_count"], 140)
        self.assertEqual(state.info["like_count"], 50)
        self.assertEqual(state.info["total_user"], 900)
        self.assertEqual(state.info["quality"], "full")
        self.assertEqual(state.session_started_at, 1000)
        # 预览采样没有可信累计赞，不能参与 likes_per_min 计算。
        row = self.hub.top(0)["rooms"][0]
        self.assertEqual(row["likes_per_min"], 0)
        self.assertTrue(row["preview"] is False)

    def test_stale_flag_and_age_but_still_sorted(self) -> None:
        now = time.time()
        self.hub._ingest_rows([board_row("old", 100)], now=now - 200)
        self.hub._ingest_rows([board_row("new", 50)], now=now)
        rows = {r["room_id"]: r for r in self.hub.top(0)["rooms"]}
        self.assertTrue(rows["old"]["stale"])
        self.assertGreaterEqual(rows["old"]["age_s"], 199)
        self.assertFalse(rows["new"]["stale"])
        self.assertLessEqual(rows["new"]["age_s"], 1)
        # stale 行仍按在线人数参与排序，不会掉到榜尾。
        self.assertEqual([r["room_id"] for r in self.hub.top(0)["rooms"]], ["old", "new"])

    def test_state_persistence_keeps_snapshot_and_restores_rooms(self) -> None:
        path = Path(self.tmp.name) / "persist" / "state.json"
        first = LiveRankHub(interval_s=8, state_path=path)
        now = time.time()
        first._ingest_rows(
            [
                board_row(
                    "keep",
                    777,
                    started_at=int(now) - 10,
                    like_count=321,
                    total_user=4567,
                    follow_count=12,
                )
            ],
            now=now,
        )
        first._save_state(now)
        self.assertTrue(path.exists())
        payload = json.loads(path.read_text(encoding="utf-8"))
        record = payload["rooms"]["keep"]
        self.assertEqual(record["peak_all"], 777)
        self.assertEqual(record["peak_session"], 777)
        self.assertEqual(record["user_count"], 777)
        self.assertEqual(record["like_count"], 321)
        self.assertEqual(record["total_user"], 4567)
        self.assertEqual(record["follow_count"], 12)
        self.assertEqual(record["started_at"], int(now) - 10)
        self.assertEqual(record["web_rid"], "keep")
        self.assertTrue(record["url"].endswith("/keep"))

        second = LiveRankHub(interval_s=8, state_path=path)
        self.assertIn("keep", second._rooms)
        restored = second._rooms["keep"]
        self.assertEqual(restored.info["user_count"], 777)
        self.assertEqual(restored.peak_session, 777)
        self.assertEqual(restored.peak_all, 777)
        self.assertEqual(len(restored.samples), 1)
        row = second.top(0)["rooms"][0]
        self.assertEqual(row["room_id"], "keep")
        self.assertFalse(row["stale"])

        # 同一场直播继续出现：峰值沿用持久化的 777，不因本次 100 人而降。
        second._ingest_rows([board_row("keep", 100, started_at=int(now) - 10)], now=now)
        self.assertEqual(second._rooms["keep"].peak_session, 777)
        self.assertEqual(second._rooms["keep"].peak_all, 777)

    def test_state_restore_skips_rooms_older_than_15_minutes(self) -> None:
        path = Path(self.tmp.name) / "old" / "state.json"
        first = LiveRankHub(interval_s=8, state_path=path)
        now = time.time()
        first._ingest_rows(
            [
                board_row("fresh", 200),
                board_row("expired", 300),
            ],
            now=now - 1000,
        )
        # fresh 单独在 5 分钟前再出现一次，expired 保持 16 分钟前。
        first._ingest_rows([board_row("fresh", 220)], now=now - 300)
        first._save_state(now)
        second = LiveRankHub(interval_s=8, state_path=path)
        self.assertIn("fresh", second._rooms)
        self.assertNotIn("expired", second._rooms)

    def test_feed_variants_cover_partitions_and_offsets(self) -> None:
        self.assertEqual(len(PARTITIONS), 41)
        self.assertEqual(len(self.hub._poll_specs), 41 * 6 * 3)
        self.assertEqual(
            self.hub._poll_specs[:3], ((0, 0, 0), (1, 0, 0), (2, 0, 0))
        )
        first_layer = self.hub._poll_specs[: 41 * 3]
        self.assertEqual({spec[2] for spec in first_layer}, set(range(41)))
        self.assertTrue(all(spec[1] == 0 for spec in first_layer))

        p0, d0 = build_feed_params(0, 6, 7, now_ms=123)
        self.assertEqual(d0, "webapp")
        self.assertEqual(p0["req_from"], "web_live")
        self.assertEqual(p0["offset"], "6")
        self.assertEqual(p0["partition"], "7")
        p1, d1 = build_feed_params(1, 12, 23, now_ms=123)
        self.assertEqual(d1, "webapp")
        self.assertEqual(p1["req_from"], "web_home")
        self.assertEqual(p1["partition"], "23")
        p2, d2 = build_feed_params(2, 18, 40, now_ms=123)
        self.assertEqual(d2, "web")
        self.assertEqual(p2["action"], "load_more")
        self.assertEqual(p2["device_platform"], "web")
        self.assertEqual(p2["partition"], "40")
        self.assertEqual(p2["offset"], "18")
        self.assertEqual(p2["max_time"], "123")

        default_params, _ = build_feed_params(0, 0)
        self.assertEqual(default_params["partition"], "0")

    def test_top_room_refresh_merges_room_info_and_adds_viewer_sample(self) -> None:
        now = time.time()
        self.hub._ingest_rows(
            [board_row("top", 100, started_at=int(now) - 600)],
            now=now - 60,
        )

        def fake_room_info(room_id: str) -> Dict[str, Any]:
            self.assertEqual(room_id, "top")
            return {
                "status_code": 0,
                "data": {
                    "user_count": 160,
                    "title": "room_info 新标题",
                    "start_time": int(now) - 600,
                    "owner": {
                        "id_str": "anchor-top",
                        "nickname": "新主播名",
                        "web_rid": "top",
                        "avatar_thumb": {"url_list": ["https://img.example/new.jpg"]},
                    },
                    "cover": {"url_list": ["https://img.example/new-cover.jpg"]},
                },
            }

        self.hub._fetch_room_info = fake_room_info  # type: ignore[method-assign]
        self.hub._last_top_refresh = 0.0
        updated = asyncio.run(self.hub._refresh_top_rooms(now))
        self.assertEqual(updated, 1)

        self.assertEqual(len(self.hub._rooms["top"].samples), 2)
        row = self.hub.top(0)["rooms"][0]
        self.assertEqual(row["user_count"], 160)
        self.assertEqual(row["title"], "room_info 新标题")
        self.assertEqual(row["anchor_name"], "新主播名")
        self.assertEqual(row["avatar"], "https://img.example/new.jpg")
        self.assertEqual(row["cover"], "https://img.example/new-cover.jpg")
        # room_info 不提供累计赞，不能凭空产生赞速。
        self.assertEqual(row["likes_per_min"], 0)
        self.assertEqual(row["viewers_per_min"], 60)


if __name__ == "__main__":
    unittest.main()
