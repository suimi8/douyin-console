# -*- coding: utf-8 -*-
"""Worker 1 regression tests: sidecar orphan cleanup/pooling, streaming media/signed URLs/posters,
storage bounded pruning, user_auth WAL caching, and im_store WAL mode."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from console import ai_proxy_manager as apm
from console import auth as auth_mod
from console import media_library as ml_mod
from console import store as store_mod
from console import user_auth as user_auth_mod
from console.im_store import IMMessageStore
from console.routes.media_assets import router as media_router


def _make_mp4_bytes(extra_len: int = 128) -> bytes:
    return b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + (b"\x11" * extra_len)


def test_managed_proc_pid_persistence_and_stale_cleanup(tmp_path: Path) -> None:
    mp = apm._ManagedProc("test-worker1", pid_dir=tmp_path)
    mp.spawn([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path, os.environ.copy())
    try:
        assert mp.is_running()
        pid = mp.pid
        assert pid is not None
        assert mp.pid_file.is_file()
        meta = json.loads(mp.pid_file.read_text(encoding="utf-8"))
        assert meta["pid"] == pid
        assert meta["cmd_hint"]
        assert meta["created_at"] > 0
    finally:
        mp.stop()
    assert not mp.is_running()
    assert not mp.pid_file.exists()

    # Simulate an orphan python process whose PID was left behind in a .pid file
    orphan = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=(os.name != "nt"),
    )
    try:
        mp.pid_file.write_text(
            json.dumps({"pid": orphan.pid, "cmd_hint": Path(sys.executable).name, "created_at": time.time()}),
            encoding="utf-8",
        )
        killed = mp.cleanup_stale_pid()
        assert killed is True
        assert not mp.pid_file.exists()
        orphan.wait(timeout=5)
        assert orphan.poll() is not None
    finally:
        if orphan.poll() is None:
            orphan.kill()
            orphan.wait(timeout=5)


def test_sidecar_http_client_pooling(tmp_path: Path) -> None:
    async def _run() -> None:
        sc = apm.ClaudeSidecar(data_dir=tmp_path / "claude")
        c1 = sc._get_http_client()
        c2 = sc._get_http_client()
        assert c1 is c2
        assert not c1.is_closed
        await sc.stop()
        assert c1.is_closed
        assert sc._http_client is None

    asyncio.run(_run())


def test_media_signed_urls_streaming_range_cap_and_poster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = store_mod.Store(path=str(tmp_path / "media_test.db"))
    monkeypatch.setattr(store_mod, "_store", st)
    monkeypatch.setattr(store_mod, "get_store", lambda: st)
    monkeypatch.setattr(ml_mod, "MEDIA_ASSETS_ROOT", tmp_path / "media_assets")

    app = FastAPI()
    actor_box: Dict[str, Any] = {"user": None}

    @app.middleware("http")
    async def _inject_actor(request, call_next):
        tok = auth_mod.current_user_var.set(actor_box["user"])
        try:
            return await call_next(request)
        finally:
            auth_mod.current_user_var.reset(tok)

    app.include_router(media_router)
    client = TestClient(app)

    # 1) Signed access helper checks
    sig_info = ml_mod.sign_media_access("u_alice", "ma_0123456789abcdef", ttl_s=60)
    assert ml_mod.verify_media_access("u_alice", "ma_0123456789abcdef", sig_info["exp"], sig_info["sig"]) is True
    assert ml_mod.verify_media_access("u_bob", "ma_0123456789abcdef", sig_info["exp"], sig_info["sig"]) is False
    assert ml_mod.verify_media_access("u_alice", "ma_0123456789abcdef", int(time.time()) - 5, sig_info["sig"]) is False
    assert ml_mod.verify_media_access("u_alice", "ma_0123456789abcdef", sig_info["exp"], "0" * 64) is False

    # 2) Streaming upload_raw -> saves without leaving .tmp files & attaches signed_url + poster_url
    actor_box["user"] = {"id": "u_alice", "username": "alice", "role": "user"}
    big_mp4 = _make_mp4_bytes(5 * 1024 * 1024)  # 5 MB video to verify 4MB range cap
    r1 = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("clip.mp4", big_mp4, "video/mp4")},
        data={"title": "长视频"},
    )
    assert r1.status_code == 200
    item = r1.json()["item"]
    assert item["deduplicated"] is False
    assert item["signed_url"].startswith(f"/api/media_assets/{item['id']}/file?uid=u_alice&exp=")
    assert item["poster_url"].startswith(f"/api/media_assets/{item['id']}/poster?uid=u_alice&exp=")

    owner_dir = ml_mod.safe_owner_dir("u_alice")
    assert not list(owner_dir.glob(".upload_*.tmp"))

    # Duplicate streaming upload deduplicates cleanly and removes temp file
    r2 = client.post(
        "/api/media_assets/upload_raw",
        files={"file": ("clip_dup.mp4", big_mp4, "video/mp4")},
    )
    assert r2.status_code == 200
    assert r2.json()["deduplicated"] is True
    assert r2.json()["item"]["id"] == item["id"]
    assert not list(owner_dir.glob(".upload_*.tmp"))

    # 3) Anonymous playback using signed_url succeeds + Range 206 capped at 4MB
    actor_box["user"] = None
    range_r = client.get(item["signed_url"], headers={"Range": "bytes=0-200000000"})
    assert range_r.status_code == 206
    assert len(range_r.content) == 4 * 1024 * 1024
    assert range_r.headers["content-range"] == f"bytes 0-{4 * 1024 * 1024 - 1}/{len(big_mp4)}"

    # Tampered signature rejected with 401 when anonymous
    bad_url = item["signed_url"][:-4] + "0000"
    assert client.get(bad_url).status_code == 401

    # 4) Poster endpoint with cached JPEG (and cleaned up upon delete)
    poster_fp = owner_dir / f"{item['id']}.poster.jpg"
    fake_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 32
    poster_fp.write_bytes(fake_jpg)

    poster_r = client.get(item["poster_url"])
    assert poster_r.status_code == 200
    assert poster_r.content == fake_jpg
    assert "max-age=86400" in poster_r.headers.get("cache-control", "")

    # Delete removes both video file and cached poster
    actor_box["user"] = {"id": "u_alice", "username": "alice", "role": "user"}
    del_r = client.delete(f"/api/media_assets/{item['id']}")
    assert del_r.status_code == 200
    assert not poster_fp.exists()


def test_store_prune_bounded_retention_and_im_store_wal(tmp_path: Path) -> None:
    # 1) Store.prune bounded retention on llm_probe_log, event_log, audit_logs
    st = store_mod.Store(path=str(tmp_path / "prune_test.db"))
    now = time.time()
    with st._lock:
        cur = st._conn.cursor()
        # Create audit_logs table matching console/audit_log.py schema
        cur.execute(
            """CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                user_id TEXT NOT NULL,
                username TEXT NOT NULL,
                action_group TEXT NOT NULL
            )"""
        )
        # Insert 1 old (>7d) + 5005 recent llm_probe_log rows
        cur.execute(
            "INSERT INTO llm_probe_log(ts, target_type, target_id, ok) VALUES (?, 'provider', 'p1', 1)",
            (now - 10 * 86400,),
        )
        cur.executemany(
            "INSERT INTO llm_probe_log(ts, target_type, target_id, ok) VALUES (?, 'provider', 'p1', 1)",
            [(now - i, ) for i in range(5005)],
        )
        # Insert 2 old (>30d) + 5 recent event_log rows
        cur.executemany(
            "INSERT INTO event_log(ts, topic, payload) VALUES (?, 't', '{}')",
            [(now - 40 * 86400,), (now - 35 * 86400,)] + [(now - i,) for i in range(5)],
        )
        # Insert 2 old (>90d) + 3 recent audit_logs rows
        cur.executemany(
            "INSERT INTO audit_logs(created_at, user_id, username, action_group) VALUES (?, 'u1', 'a', 'g')",
            [(now - 100 * 86400,), (now - 95 * 86400,)] + [(now - i,) for i in range(3)],
        )
        st._conn.commit()

    pruned = st.prune(raw_days=30)
    assert pruned["llm_probe_log"] == 6  # 1 old + 5 over 5000 cap
    assert pruned["event_log"] == 2
    assert pruned["audit_logs"] == 2
    assert (st.query_one("SELECT COUNT(*) AS c FROM llm_probe_log") or {})["c"] == 5000
    assert (st.query_one("SELECT COUNT(*) AS c FROM event_log") or {})["c"] == 5
    assert (st.query_one("SELECT COUNT(*) AS c FROM audit_logs") or {})["c"] == 3
    asyncio.run(st.close())

    # 2) IMMessageStore enables WAL mode on im_send.db
    im_db = tmp_path / "im_send.db"
    ims = IMMessageStore(str(im_db))
    try:
        mode = ims._conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"
    finally:
        ims.close()


def test_user_auth_wal_cache_respects_db_path_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db1 = tmp_path / "u1.db"
    db2 = tmp_path / "u2.db"
    monkeypatch.setenv("DY_ADMIN_INITIAL_PASSWORD", "testpass12345")

    monkeypatch.setattr(user_auth_mod, "DB_PATH", db1)
    user_auth_mod.init_user_db()
    u1 = user_auth_mod.create_user("alice_w1", "secret123456")
    assert user_auth_mod.get_user_by_id(u1["id"]) is not None

    monkeypatch.setattr(user_auth_mod, "DB_PATH", db2)
    user_auth_mod.init_user_db()
    assert user_auth_mod.get_user_by_id(u1["id"]) is None
    with sqlite3.connect(str(db2)) as c:
        assert str(c.execute("PRAGMA journal_mode;").fetchone()[0]).lower() == "wal"
