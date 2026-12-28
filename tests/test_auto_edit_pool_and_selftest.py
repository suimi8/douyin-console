# -*- coding: utf-8 -*-
"""常驻 Whisper 模型池、5 泳道租约调度器、成片发布桥接与一键全栈自检单元测试。"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from console.auto_edit import asr_pool, clip_publish_bridge, lane_scheduler
from console import self_test


def test_whisper_model_pool_cache_hit_miss_eviction_and_serialization():
    created: list[tuple[str, str, str]] = []

    def _fake_factory(model_size: str, *, device: str, compute_type: str, local_files_only: bool = True):
        created.append((model_size, device, compute_type))
        return {"model": model_size, "device": device, "compute_type": compute_type, "id": len(created)}

    pool = asr_pool.WhisperModelPool(concurrency=1, model_factory=_fake_factory)
    m1 = pool.acquire_model("small", "cpu", "int8")
    m2 = pool.acquire_model("small", "cpu", "int8")
    m3 = pool.acquire_model("medium", "cuda", "float16")

    assert m1 is m2
    assert m1 is not m3
    assert len(created) == 2

    stats = pool.pool_stats()
    assert stats["loaded_models"] == 2
    assert stats["hits"] == 1
    assert stats["misses"] == 2
    assert stats["active_jobs"] == 0
    assert stats["queued_jobs"] == 0

    # 串行化验证：并发度为 1 时不会重叠执行
    active_now = 0
    max_concurrent = 0
    lock = threading.Lock()

    def _work():
        nonlocal active_now, max_concurrent
        with lock:
            active_now += 1
            max_concurrent = max(max_concurrent, active_now)
        time.sleep(0.03)
        with lock:
            active_now -= 1
        return "ok"

    results: list[str] = []
    threads = [threading.Thread(target=lambda: results.append(pool.run_serialized(_work))) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == ["ok", "ok", "ok"]
    assert max_concurrent == 1

    # 模拟空闲驱逐
    for entry in pool._entries.values():
        entry.last_used_at -= 3600.0
    evicted = pool.evict_idle(max_idle_s=1800.0)
    assert evicted == 2
    assert pool.pool_stats()["loaded_models"] == 0


def test_lane_scheduler_claim_expire_reclaim_complete_and_fail(tmp_path: Path):
    db = str(tmp_path / "lanes.db")
    t_low = lane_scheduler.enqueue_task("asr", "u1", {"clip": "low"}, priority=1, max_attempts=3, db_path=db)
    t_high = lane_scheduler.enqueue_task("asr", "u1", {"clip": "high"}, priority=10, max_attempts=3, db_path=db)

    # 优先级高的先被认领
    claimed1 = lane_scheduler.claim_next("asr", "worker-A", lease_ttl_s=60, db_path=db)
    assert claimed1 is not None
    assert claimed1["task_id"] == t_high["task_id"]
    assert claimed1["status"] == "leased"
    assert claimed1["attempts"] == 1
    assert lane_scheduler.heartbeat_lease(claimed1["task_id"], "worker-A", lease_ttl_s=120, db_path=db) is True

    # 人为将租约过期，模拟 worker-A 崩溃
    conn = sqlite3.connect(db)
    conn.execute("UPDATE auto_edit_lane_leases SET lease_expires_at=? WHERE task_id=?", (time.time() - 10.0, claimed1["task_id"]))
    conn.commit()
    conn.close()

    summary_before = lane_scheduler.lanes_summary(owner_id="u1", db_path=db)
    assert summary_before["lanes"]["asr"]["expired_reclaimable"] == 1

    # worker-B 认领时自动回收过期租约并重新分配高优任务
    reclaimed = lane_scheduler.claim_next("asr", "worker-B", lease_ttl_s=60, db_path=db)
    assert reclaimed is not None
    assert reclaimed["task_id"] == t_high["task_id"]
    assert reclaimed["worker_id"] == "worker-B"
    assert reclaimed["attempts"] == 2
    assert lane_scheduler.complete_task(reclaimed["task_id"], "worker-B", db_path=db) is True

    # 认领低优任务并标记失败
    claimed2 = lane_scheduler.claim_next("asr", "worker-B", lease_ttl_s=60, db_path=db)
    assert claimed2 is not None and claimed2["task_id"] == t_low["task_id"]
    assert lane_scheduler.fail_task(claimed2["task_id"], "worker-B", "oom_error", db_path=db) is True

    summary_after = lane_scheduler.lanes_summary(owner_id="u1", db_path=db)
    assert summary_after["lanes"]["asr"]["done"] == 1
    assert summary_after["lanes"]["asr"]["failed"] == 1
    assert summary_after["lanes"]["asr"]["queued"] == 0


def test_clip_publish_bridge_payload_validation_and_push(tmp_path: Path):
    mp4 = tmp_path / "final_highlight.mp4"
    mp4.write_bytes(b"fake-mp4-binary-payload")

    proj = {
        "id": "proj_001",
        "owner_id": "tenant_a",
        "title": "团战五杀高光 #王者荣耀",
        "output_path": str(mp4),
        "duration_s": 32.5,
        "edl": {
            "summary": "神级绕后瞬秒后排 #高光时刻",
            "hashtags": ["游戏剪辑", "#王者荣耀"],
        },
    }
    payload = clip_publish_bridge.build_publish_payload_from_project(
        proj,
        account_id="acc_88",
        platform="douyin",
        sku_code="SKU-998",
        topics=["直播切片"],
    )
    assert payload["media_path"] == str(mp4.resolve())
    assert payload["sku_code"] == "SKU-998"
    assert payload["platform"] == "douyin"
    assert payload["account_id"] == "acc_88"
    assert "直播切片" in payload["topics"]
    assert "游戏剪辑" in payload["topics"]
    assert "王者荣耀" in payload["topics"]
    assert payload["topics"].count("王者荣耀") == 1

    # 缺失成片文件必须报错
    with pytest.raises(FileNotFoundError):
        clip_publish_bridge.build_publish_payload_from_project({"id": "p2", "output_path": str(tmp_path / "missing.mp4")})
    with pytest.raises(ValueError):
        clip_publish_bridge.build_publish_payload_from_project({"id": "p3", "output_path": ""})

    # 端到端推送到 publish_jobs（使用临时 SQLite 库）
    db = str(tmp_path / "pub.db")

    class _FakeStore:
        def get_auto_edit_project(self, pid: str, owner_id: str = ""):
            return proj if (pid == "proj_001" and owner_id == "tenant_a") else None

    with patch("console.store.get_store", return_value=_FakeStore()):
        res = clip_publish_bridge.push_project_to_publish_queue(
            "tenant_a",
            "proj_001",
            account_id="acc_88",
            platform="douyin",
            sku_code="SKU-998",
            db_path=db,
        )
    assert res["ok"] is True
    assert res["project_id"] == "proj_001"
    assert res["queue_target"] in ("publish_overnight_queue", "publish_jobs")
    assert res["job_id"]


def test_run_self_test_structured_output(tmp_path: Path):
    db = str(tmp_path / "selftest.db")
    with (
        patch("console.ffmpeg_utils.find_ffmpeg", return_value="C:/ffmpeg/ffmpeg.exe"),
        patch("console.ffmpeg_utils.find_ffprobe", return_value="C:/ffmpeg/ffprobe.exe"),
        patch(
            "console.ffmpeg_utils.detect_video_encoders",
            return_value={"preferred": "h264_nvenc", "available": ["h264_nvenc", "libx264"]},
        ),
    ):
        report = self_test.run_self_test(db_path=db, min_disk_mb=1)

    assert isinstance(report["ok"], bool)
    assert isinstance(report["checked_at"], float)
    assert set(report["summary"].keys()) == {"passed", "warn", "failed"}
    ids = [c["id"] for c in report["checks"]]
    assert ids == [
        "ffmpeg_encoders",
        "python_packages",
        "disk_headroom",
        "sqlite_wal",
        "asr_and_lanes",
        "plugins_scan",
    ]
    for chk in report["checks"]:
        assert chk["status"] in ("passed", "warn", "failed")
        assert chk["name"]
        assert chk["detail"]
    assert "asr_pool" in report["runtime"]
    assert "lanes" in report["runtime"]
