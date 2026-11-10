# -*- coding: utf-8 -*-
"""AUD-13 单实例互斥锁单测 —— 全部用 ``tmp_path`` 隔离, 不碰真实锁文件。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from console import singleton


def _lock_path(tmp_path: Path) -> Path:
    return tmp_path / "console.lock"


def test_first_acquire_succeeds(tmp_path: Path) -> None:
    path = _lock_path(tmp_path)
    handle = singleton.acquire(path, port=8848)
    try:
        assert handle.ok is True
        assert bool(handle) is True
        assert handle.path == path
        assert handle.port == 8848

        info = singleton.read_info(path)
        assert info["pid"] == os.getpid()
        assert info["port"] == 8848
        assert info["started_at"]
        # 锁内容必须是 {pid, port, started_at} 三件套
        assert set(info) == {"pid", "port", "started_at"}
    finally:
        handle.release()


def test_second_acquire_fails_with_holder_info(tmp_path: Path) -> None:
    path = _lock_path(tmp_path)
    first = singleton.acquire(path, port=8848)
    assert first.ok
    try:
        second = singleton.acquire(path, port=8850)
        assert second.ok is False
        assert not second
        # 失败时返回持有者信息, 而不是抛异常
        assert second.holder.get("pid") == os.getpid()
        assert second.holder.get("port") == 8848
        assert "PID=%d" % os.getpid() in second.describe()
        assert "端口=8848" in second.describe()
        # 失败句柄可重复 release, 不影响仍被持有的锁
        second.release()
        third = singleton.acquire(path)
        assert third.ok is False
    finally:
        first.release()


def test_release_allows_reacquire(tmp_path: Path) -> None:
    path = _lock_path(tmp_path)
    first = singleton.acquire(path, port=1001)
    first.release()


    second = singleton.acquire(path, port=1002)
    try:
        assert second.ok is True
        assert second.port == 1002
    finally:
        second.release()


def test_stale_pid_is_reclaimed(tmp_path: Path) -> None:
    path = _lock_path(tmp_path)
    # 模拟被强杀的实例: 锁文件留着已死 pid, 但 OS 锁已随进程释放
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    dead_pid = proc.pid
    stale = {"pid": dead_pid, "port": 8848,
             "started_at": "2020-01-01T00:00:00"}
    path.write_bytes(b"\x00" * 32
                     + json.dumps(stale).encode("utf-8")
                     + b" " * 400)
    assert not singleton._pid_alive(dead_pid)

    handle = singleton.acquire(path, port=8851)
    try:
        assert handle.ok is True
        info = singleton.read_info(path)
        assert info["pid"] == os.getpid()
        assert info["port"] == 8851
    finally:
        handle.release()