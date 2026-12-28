# -*- coding: utf-8 -*-
"""录像「必须手动启动」口径回归（REQ-3.1 ~ 3.6）。全离线：假 ffmpeg / 假会话表。"""
import asyncio
import time

import pytest
from fastapi import HTTPException

from console import api as apimod
from console import live_recorder as lr

from console.live_recorder import LiveRecorder, _Session


class _AliveProc:
    """假 ffmpeg 进程：poll() 返回 None 表示仍在运行。"""

    returncode = None
    stdin = None
    stderr = None

    def poll(self):
        return None

    def terminate(self):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0


class _Cfg:
    def __init__(self, values=None):
        self.values = values or {}

    def get(self, path, default=None):
        if path.startswith("record."):
            return self.values.get(path[len("record."):], default)
        return self.values.get(path, default)


class _Store:
    def __init__(self):
        self.events = []

    async def log_event(self, kind, payload):
        self.events.append((kind, payload))

    def list_library(self, account_id=None):
        return []

    def query_one(self, *_a, **_k):
        return None


def _recorder(tmp_path, **cfg):
    values = {"auto": False, "min_free_gb": 0.0, "stop_on_offline": False,
              "disk_warn_gb": 0.0, "cleanup_interval_s": 86400,
              "dir": str(tmp_path), "max_concurrent": 8}
    values.update(cfg)
    store = _Store()
    rec = LiveRecorder(store, _Cfg(values))
    rec._last_cleanup = time.time()
    return rec, store


def test_collector_added_does_not_start(tmp_path):
    rec, store = _recorder(tmp_path)
    asyncio.run(rec.on_collector_added("acct", "111"))
    assert rec.sessions == {}
    kinds = [k for k, _ in store.events]
    assert "live.record.available" in kinds
    assert "live.record.start" not in kinds


def test_status_reports_auto_disabled(tmp_path):
    rec, _ = _recorder(tmp_path)
    st = rec.status()
    assert st["auto"] is False
    assert st["auto_start_supported"] is False
    assert st["auto_start_hint"]


def test_auto_config_failure_reads_as_off(tmp_path):
    class _Bad:
        def get(self, *_a, **_k):
            raise RuntimeError("cfg broken")

    rec = LiveRecorder(_Store(), _Bad())
    assert rec._auto_enabled() is False


def test_tick_retires_existing_auto_sessions(tmp_path, monkeypatch):
    rec, store = _recorder(tmp_path)
    session = _Session("acct", "222", "主播", tmp_path, "%s.mp4", "auto")
    rec.sessions[session.key] = session
    monkeypatch.setattr(lr, "_free_gb", lambda _p: 500.0)
    monkeypatch.setattr(rec, "_monitored", lambda: {})
    monkeypatch.setattr(rec, "_check_disk_warn", _async_noop(rec))
    asyncio.run(rec._tick())
    assert rec.sessions == {}
    stops = [p for k, p in store.events if k == "live.record.stop"]
    assert any(p.get("reason") == "auto_start_retired" for p in stops)


def test_manual_session_survives_tick(tmp_path, monkeypatch):
    rec, _ = _recorder(tmp_path)
    session = _Session("acct", "333", "主播", tmp_path, "%s.mp4", "manual")
    session.status = "running"
    session.proc = _AliveProc()
    rec.sessions[session.key] = session
    monkeypatch.setattr(lr, "_free_gb", lambda _p: 500.0)
    monkeypatch.setattr(rec, "_monitored", lambda: {})
    monkeypatch.setattr(rec, "_check_disk_warn", _async_noop(rec))
    asyncio.run(rec._tick())
    assert rec.sessions


def test_auto_session_survives_when_not_monitored(tmp_path, monkeypatch):
    """无人值守录制：采集器未监控 (info is None) 不等于下播，不得误杀。"""
    rec, store = _recorder(tmp_path, stop_on_offline=True)
    session = _Session("acct", "777", "主播", tmp_path, "%s.mp4", "auto")
    session.status = "running"
    session.proc = _AliveProc()
    rec.sessions[session.key] = session
    monkeypatch.setattr(lr, "_free_gb", lambda _p: 500.0)
    monkeypatch.setattr(rec, "_monitored", lambda: {})
    monkeypatch.setattr(rec, "_account_dir_map", lambda: {"acct": ("d", "owner1")})

    class _RuleStore(_Store):
        def get_autopilot_rule(self, _oid):
            return {"enabled": True, "auto_record_on_live": True}

    rec.store = _RuleStore()
    monkeypatch.setattr(rec, "_check_disk_warn", _async_noop(rec))
    asyncio.run(rec._tick())
    assert session.key in rec.sessions
    assert not any(k == "live.record.stop" for k, _ in rec.store.events)


def test_auto_session_stops_when_explicitly_offline(tmp_path, monkeypatch):
    rec, store = _recorder(tmp_path, stop_on_offline=True)
    session = _Session("acct", "888", "主播", tmp_path, "%s.mp4", "auto")
    session.status = "running"
    session.proc = _AliveProc()
    rec.sessions[session.key] = session
    monkeypatch.setattr(lr, "_free_gb", lambda _p: 500.0)
    monkeypatch.setattr(rec, "_monitored", lambda: {
        "888": {"account_id": "acct", "anchor_id": "", "live": False,
                "offline": True}})
    monkeypatch.setattr(rec, "_account_dir_map", lambda: {"acct": ("d", "owner1")})

    class _RuleStore(_Store):
        def get_autopilot_rule(self, _oid):
            return {"enabled": True, "auto_record_on_live": True}

    rec.store = _RuleStore()
    monkeypatch.setattr(rec, "_check_disk_warn", _async_noop(rec))
    asyncio.run(rec._tick())
    assert session.key not in rec.sessions
    stops = [p for k, p in rec.store.events if k == "live.record.stop"]
    assert any(p.get("reason") == "offline" for p in stops)


def test_library_session_survives_when_not_monitored(tmp_path, monkeypatch):
    rec, store = _recorder(tmp_path, stop_on_offline=True)
    session = _Session("acct", "555", "主播", tmp_path, "%s.mp4", "library")
    session.status = "running"
    session.proc = _AliveProc()
    rec.sessions[session.key] = session
    monkeypatch.setattr(lr, "_free_gb", lambda _p: 500.0)
    monkeypatch.setattr(rec, "_monitored", lambda: {})
    monkeypatch.setattr(rec, "is_in_library", lambda *_a, **_k: True)
    monkeypatch.setattr(rec, "_check_disk_warn", _async_noop(rec))
    asyncio.run(rec._tick())
    assert session.key in rec.sessions
    assert not any(k == "live.record.stop" for k, _ in store.events)


def test_library_session_stops_when_explicitly_offline(tmp_path, monkeypatch):
    rec, store = _recorder(tmp_path, stop_on_offline=True)
    session = _Session("acct", "666", "主播", tmp_path, "%s.mp4", "library")
    session.status = "running"
    session.proc = _AliveProc()
    rec.sessions[session.key] = session
    monkeypatch.setattr(lr, "_free_gb", lambda _p: 500.0)
    monkeypatch.setattr(rec, "_monitored", lambda: {
        "666": {"account_id": "acct", "anchor_id": "", "live": False,
                "offline": True}})
    monkeypatch.setattr(rec, "is_in_library", lambda *_a, **_k: True)
    monkeypatch.setattr(rec, "_check_disk_warn", _async_noop(rec))
    asyncio.run(rec._tick())
    assert session.key not in rec.sessions
    stops = [p for k, p in store.events if k == "live.record.stop"]
    assert any(p.get("reason") == "offline" for p in stops)


def test_exited_session_is_not_restarted(tmp_path, monkeypatch):
    rec, store = _recorder(tmp_path)
    session = _Session("acct", "444", "主播", tmp_path, "%s.mp4", "library")
    session.status = "error"
    session.error = "ffmpeg exit=1"
    rec.sessions[session.key] = session
    monkeypatch.setattr(lr, "_free_gb", lambda _p: 500.0)
    monkeypatch.setattr(rec, "_monitored", lambda: {
        "444": {"account_id": "acct", "anchor_id": "", "live": True,
                "offline": False}})
    monkeypatch.setattr(rec, "_check_disk_warn", _async_noop(rec))
    monkeypatch.setattr(rec, "_alert", _async_noop(rec))
    asyncio.run(rec._tick())
    assert rec.sessions == {}
    assert not any(k == "live.record.start" for k, _ in store.events)


def test_record_start_requires_room_ids(monkeypatch):
    monkeypatch.setattr(apimod, "_recorder", lambda: object())
    with pytest.raises(HTTPException) as ei:
        asyncio.run(apimod.live_record_start(apimod.RecordStartIn()))
    assert ei.value.status_code == 400
    assert "必须显式指定 room_ids" in str(ei.value.detail)


def test_record_start_with_room_ids(monkeypatch):
    calls = []

    class _Rec:
        async def start_rooms(self, ids, account_id=None, source="manual"):
            calls.append((list(ids), source))
            return {"ok": True}

    monkeypatch.setattr(apimod, "_recorder", lambda: _Rec())
    out = asyncio.run(apimod.live_record_start(
        apimod.RecordStartIn(room_ids=["1", " 2 "], account_id="acct")))
    assert out == {"ok": True}
    assert calls == [(["1", "2"], "manual")]


def _async_noop(_self):
    async def _fn(*_a, **_k):
        return None
    return _fn