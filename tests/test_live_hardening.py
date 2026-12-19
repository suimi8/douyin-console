# -*- coding: utf-8 -*-
"""live 族多租户安全加固回归测试（全部离线，不依赖真实网络/真实抖音账号）。

覆盖四条主线：

1. ``live_rank``   —— 按租户取账号（不借管理员默认账号）、状态文件隔离；
2. ``live_push``   —— 推流凭据（sign/t_id/token）不出现在任何对外内容里；
3. ``live_recorder``—— 磁盘治理：保留期/配额/上限、正在录制的文件不被删、
                     磁盘不足时回收历史文件、跨租户互删；
4. ``live_hub`` / ``live_bridge`` —— 后台任务/线程/子进程的异常路径清理。

所有用例都靠假客户端/假文件/假子进程驱动，不碰真实服务。
"""
from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from console import live_bridge
from console import live_hub as hub_mod
from console import live_push
from console import live_rank
from console import live_recorder as lr


# ==================================================================== 工具


class _FakeAccount:
    """最小账号替身（只带 live_rank / live_recorder 用到的字段）。"""

    def __init__(self, account_id: str, owner_id: str = "admin",
                 label: str = "") -> None:
        self.account_id = account_id
        self.owner_id = owner_id
        self.label = label or account_id
        self.cookies = {"sessionid": "SHOULD-NOT-LEAK"}


def _as_tenant(owner_id: str, role: str = "user"):
    """把租户身份写进 auth 的 ContextVar，返回可用于 with 的上下文管理器。"""
    from console.auth import current_user_var

    return current_user_var.set({
        "id": owner_id, "username": owner_id,
        "role": role, "status": "active",
    })


@pytest.fixture()
def tenant_ctx():
    """提供 ``with _as_tenant("u1"):`` 形式的租户上下文切换。"""
    from console.auth import current_user_var

    tokens = []

    def _set(owner_id: str, role: str = "user"):
        tok = current_user_var.set({
            "id": owner_id, "username": owner_id,
            "role": role, "status": "active",
        })
        tokens.append(tok)
        return tok

    yield _set
    for tok in reversed(tokens):
        current_user_var.reset(tok)


# ==================================================================== 问题 1
# live_rank：不按租户取账号 / 状态串数据


def test_rank_tenant_client_uses_own_account(monkeypatch):
    """普通租户采集榜单时只能用**自己名下**的账号，不能借管理员默认号。"""
    seen = {}

    class _FakeStore:
        def default(self, owner_id=None, is_admin=False):
            seen["default_args"] = (owner_id, is_admin)
            if owner_id != "u1":
                return None
            return _FakeAccount("acct-u1", owner_id="u1")

    def _fake_client_for(account_id=None, **_kw):
        seen["client_for"] = account_id
        return object(), _FakeAccount(account_id or "", owner_id="u1")

    monkeypatch.setattr(live_rank.accounts_mod, "store", lambda: _FakeStore())
    monkeypatch.setattr(live_rank.accounts_mod, "client_for", _fake_client_for)

    client, acct = live_rank._tenant_client("u1", False)

    assert acct.account_id == "acct-u1"
    # store().default 必须带 owner 参数，且 is_admin 恒为 False：
    # is_admin=True 会让 default() 越过 owner 过滤取到别人的账号。
    assert seen["default_args"] == ("u1", False)
    # client_for 必须带显式 account_id（走它自带的越权校验分支）。
    assert seen["client_for"] == "acct-u1"


def test_rank_tenant_client_rejects_cross_tenant(monkeypatch):
    """账号不属于本租户时必须报错，而不是悄悄用别人的账号。"""

    class _FakeStore:
        def default(self, owner_id=None, is_admin=False):
            return _FakeAccount("acct-admin", owner_id="admin")

    monkeypatch.setattr(live_rank.accounts_mod, "store", lambda: _FakeStore())

    def _fake_client_for(account_id=None, **_kw):
        if account_id != "acct-u1":
            raise PermissionError("无权使用此账号: %s" % account_id)
        return object(), _FakeAccount(account_id, owner_id="u1")

    monkeypatch.setattr(live_rank.accounts_mod, "client_for", _fake_client_for)

    with pytest.raises(PermissionError):
        live_rank._tenant_client("u1", False)


def test_rank_state_path_is_tenant_scoped():
    """榜单状态文件按租户分开，避免 A 租户的峰值出现在 B 租户页面。"""
    p_u1 = live_rank._tenant_state_path("u1")
    p_u2 = live_rank._tenant_state_path("u2")
    assert p_u1 != p_u2
    assert p_u1.name != live_rank.DEFAULT_STATE_PATH.name
    # admin 沿用既有文件（兼容老数据）。
    assert live_rank._tenant_state_path("admin") == live_rank.DEFAULT_STATE_PATH
    # 文件名里的非法字符必须被清洗（不能拼出目录穿越）。
    assert "/" not in live_rank._tenant_state_path("../../etc").name


def test_rank_hub_per_tenant_instance(tenant_ctx):
    """不同租户拿到不同的 Hub（不同账号、不同状态文件）。"""
    hubs = live_rank.LiveRankHubs()
    tenant_ctx("u1")
    h1 = hubs._current()
    tenant_ctx("u2")
    h2 = hubs._current()
    assert h1 is not h2
    assert h1.owner_id == "u1"
    assert h2.owner_id == "u2"
    assert h1.state_path != h2.state_path


# ==================================================================== 问题 2
# live_push：推流凭据外泄


def test_push_public_target_drops_credentials():
    """对外视图里不能有任何可用的推流地址。"""
    target = {
        "ok": True,
        "push_url": "rtmp://host/live?sign=SECRETSIGN&t_id=SECRETTID",
        "rtmps_push_url": "rtmps://host/live?sign=SECRETSIGN",
        "push_urls": ["rtmp://host/live?sign=SECRETSIGN&expire=1"],
        "masked": "rtmp://host/live?sign=***",
        "room_id": "123",
        "living": True,
    }
    pub = live_push._public_target(target)
    blob = repr(pub)
    assert "SECRETSIGN" not in blob
    assert "SECRETTID" not in blob
    assert "push_url" not in pub
    assert "rtmps_push_url" not in pub
    assert "push_urls" not in pub
    # 非凭据字段照常返回，前端还要用。
    assert pub["room_id"] == "123"
    # 对外入口也要脱敏 (api 层可直接用)。
    assert live_push.public_target(target) == pub


def test_push_redact_masks_inline_url_and_bare_kv():
    """任意文本里的凭据都要抹掉（ffmpeg stderr 会把地址夹在句子中间）。"""
    line = ("Output #0, flv, to 'rtmp://host/live?sign=DEADBEEF&t_id=CAFEBABE':")
    out = live_push.redact(line)
    assert "DEADBEEF" not in out
    assert "CAFEBABE" not in out
    assert "flv" in out            # 日志正文不能被整行吞掉

    out2 = live_push.redact("failed sign=DEADBEEF t_id=CAFEBABE")
    assert "DEADBEEF" not in out2
    assert "CAFEBABE" not in out2


def test_push_start_response_has_no_credentials(monkeypatch):
    """start() 的返回体（成功 / 失败 / 过期）都不能带出凭据。"""
    secret_url = "rtmp://host/live?sign=SECRETSIGN&t_id=SECRETTID"
    monkeypatch.setattr(live_push, "read_push_target", lambda: {
        "ok": True, "source": "store", "push_url": secret_url,
        "rtmps_push_url": secret_url, "push_urls": [secret_url],
        "masked": "rtmp://host/live?sign=***",
        "room_id": "9", "title": "t", "status": "living",
        "living": True, "expire_at": None, "expired": False,
        "fetched_at": 0, "store": "", "error": "",
    })
    svc = live_push.LivePushService()
    monkeypatch.setattr(svc, "build_command",
                        lambda *a, **k: (["ffmpeg", "-i", "desktop",
                                          secret_url], {"region": {}, "audio": "none"}))

    class _Proc:
        pid = 1
        stderr = None

        def poll(self):
            return None

    monkeypatch.setattr(live_push.subprocess, "Popen", lambda *a, **k: _Proc())

    res = svc.start(dry_run=False)
    assert res["ok"] is True
    assert "SECRETSIGN" not in repr(res)
    assert "SECRETTID" not in repr(res)
    # 命令行（回给前端）也必须脱敏。
    assert "SECRETSIGN" not in repr(res.get("command"))


def test_push_start_error_paths_hide_credentials(monkeypatch):
    """目标不可用 / 已过期时，返回体同样不能带凭据。"""
    secret_url = "rtmp://host/live?sign=SECRETSIGN"
    monkeypatch.setattr(live_push, "read_push_target", lambda: {
        "ok": False, "source": "store", "push_url": secret_url,
        "rtmps_push_url": secret_url, "push_urls": [secret_url],
        "masked": "", "room_id": "", "title": "", "status": "",
        "living": False, "expire_at": None, "expired": True,
        "fetched_at": 0, "store": "", "error": "stream_url_missing",
    })
    svc = live_push.LivePushService()
    res = svc.start()
    assert res["ok"] is False
    assert "SECRETSIGN" not in repr(res)


def test_push_stderr_tail_is_redacted(monkeypatch):
    """ffmpeg stderr 落到 tail / error 里时必须已脱敏。"""
    svc = live_push.LivePushService()

    class _Stream:
        def __init__(self, lines):
            self._lines = list(lines)

        def __iter__(self):
            return iter(self._lines)

    class _Proc:
        stderr = _Stream([
            "Output #0, flv, to 'rtmp://host/live?sign=SECRETSIGN&t_id=TID':\n",
            "Error: something went wrong sign=SECRETSIGN\n",
        ])

    svc._read_stderr(_Proc())
    blob = repr(svc._tail) + repr(svc._error)
    assert "SECRETSIGN" not in blob


# ==================================================================== 问题 3
# live_recorder：磁盘治理


class _Cfg:
    def __init__(self, values=None):
        self.values = values or {}

    def get(self, path, default=None):
        if path.startswith("record."):
            return self.values.get(path[len("record."):], default)
        return self.values.get(path, default)


class _Store:
    async def log_event(self, kind, payload):
        pass

    def list_library(self, account_id=None):
        return []


def _recorder(tmp_path, **cfg):
    values = {"auto": False, "min_free_gb": 0.0, "stop_on_offline": False,
              "disk_warn_gb": 0.0, "cleanup_interval_s": 86400,
              "dir": str(tmp_path), "max_concurrent": 8,
              "retention_days": 0, "anchor_quota_gb": 0}
    values.update(cfg)
    rec = lr.LiveRecorder(_Store(), _Cfg(values))
    rec._last_cleanup = time.time()
    return rec


def _write_video(root: Path, rel: str, size: int = 1024, age_days: float = 0.0) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"0" * size)
    if age_days:
        stamp = time.time() - age_days * 86400
        os.utime(path, (stamp, stamp))
    return path


def test_recorder_cleanup_caps_files_and_bytes(tmp_path):
    """清理有条数/容量上限：一次最多删 N 个、最多释放 M 字节。"""
    rec = _recorder(tmp_path, retention_days=1, cleanup_max_files=2,
                    cleanup_max_gb=0.0001)
    for i in range(6):
        _write_video(tmp_path, "acct/anchor/a_%d.mp4" % i, age_days=10)

    res = rec.auto_cleanup()
    assert res["deleted"] <= 2                 # 条数上限
    assert res["freed_bytes"] <= int(0.0001 * (1024 ** 3)) + 4096
    assert res["capped"] is True
    # 没删完的留给下一轮，磁盘上仍有文件。
    assert (tmp_path / "acct/anchor").exists()


def test_recorder_cleanup_never_deletes_active_file(tmp_path):
    """正在录制的分段不能被清理删掉（路径形态不一致时也要认得出来）。"""
    rec = _recorder(tmp_path)
    seg = tmp_path / "acct" / "anchor" / "主播_123_20260101_120000.mp4"
    _write_video(tmp_path, "acct/anchor/主播_123_20260101_120000.mp4")

    class _AliveProc:
        returncode = None

        def poll(self):
            return None

    session = lr._Session("acct", "123", "主播",
                           tmp_path / "acct" / "anchor",
                           "主播_123_%Y%m%d_%H%M%S.mp4", "manual")
    session.status = "running"
    session.proc = _AliveProc()
    rec.sessions[session.key] = session

    res = rec.cleanup_files(before=time.time() + 1)
    assert res["deleted"] == 0
    assert res["blocked"], "正在录制的文件必须被拒绝删除"
    assert seg.exists()


def test_recorder_delete_files_guards_active(tmp_path):
    """delete_files 也必须拒绝正在录制的文件。"""
    rec = _recorder(tmp_path)
    _write_video(tmp_path, "acct/anchor/主播_123_20260101_120000.mp4")

    class _AliveProc:
        returncode = None

        def poll(self):
            return None

    session = lr._Session("acct", "123", "主播",
                           tmp_path / "acct" / "anchor",
                           "主播_123_%Y%m%d_%H%M%S.mp4", "manual")
    session.status = "running"
    session.proc = _AliveProc()
    rec.sessions[session.key] = session

    res = rec.delete_files(["acct/anchor/主播_123_20260101_120000.mp4"])
    assert res["deleted"] == 0
    assert res["blocked"]


def test_recorder_reclaim_frees_space(tmp_path, monkeypatch):
    """磁盘不足时要回收历史文件（只停录不删文件，磁盘会一直满着）。"""
    rec = _recorder(tmp_path)
    for i in range(4):
        _write_video(tmp_path, "acct/anchor/old_%d.mp4" % i, size=4096,
                     age_days=30)
    # 模拟"磁盘只剩 0.5GB，需要 1GB"。
    monkeypatch.setattr(lr, "_free_gb", lambda _p: 0.5)
    res = rec.reclaim_for_disk(1.0)
    assert res["deleted"] >= 1
    assert res["freed_bytes"] > 0


def test_recorder_reclaim_skips_recent_and_active(tmp_path, monkeypatch):
    """回收时新文件与正在录制的文件都要跳过。"""
    rec = _recorder(tmp_path)
    _write_video(tmp_path, "acct/anchor/new.mp4", age_days=0)
    _write_video(tmp_path, "acct/anchor/old.mp4", age_days=30)
    monkeypatch.setattr(lr, "_free_gb", lambda _p: 0.0)
    rec.reclaim_for_disk(1.0)
    assert (tmp_path / "acct/anchor/new.mp4").exists()
    assert not (tmp_path / "acct/anchor/old.mp4").exists()


def test_recorder_tick_reclaims_before_stopping(tmp_path, monkeypatch):
    """磁盘不足的 tick：先回收历史文件，仍不足才停录。"""
    rec = _recorder(tmp_path, min_free_gb=10.0)
    for i in range(3):
        _write_video(tmp_path, "acct/anchor/old_%d.mp4" % i, age_days=30)
    monkeypatch.setattr(lr, "_free_gb", lambda _p: 0.5)
    monkeypatch.setattr(rec, "_monitored", lambda: {})

    called = {"reclaim": 0}
    orig_reclaim = rec.reclaim_for_disk

    def _spy(target_gb, **kw):
        called["reclaim"] += 1
        return orig_reclaim(target_gb, **kw)

    monkeypatch.setattr(rec, "reclaim_for_disk", _spy)
    # 回收有节流, 首次允许执行。
    rec._last_reclaim = 0.0
    asyncio.run(rec._tick())
    assert called["reclaim"] == 1


def test_recorder_last_cleanup_is_used(tmp_path, monkeypatch):
    """``_last_cleanup`` 确实被用起来（节流自动清理的闸门）。"""
    rec = _recorder(tmp_path, cleanup_interval_s=60)
    calls = {"n": 0}

    def _fake_cleanup():
        calls["n"] += 1
        return {"deleted": 0}

    monkeypatch.setattr(rec, "auto_cleanup", _fake_cleanup)
    monkeypatch.setattr(lr, "_free_gb", lambda _p: 500.0)
    monkeypatch.setattr(rec, "_monitored", lambda: {})

    # 刚跑过 → 本轮不跑。
    rec._last_cleanup = time.time()
    asyncio.run(rec._tick())
    assert calls["n"] == 0

    # 超过间隔 → 跑一次。
    rec._last_cleanup = time.time() - 3600
    asyncio.run(rec._tick())
    assert calls["n"] == 1


def test_recorder_cross_tenant_cleanup_blocked(tmp_path, tenant_ctx, monkeypatch):
    """普通租户不能删别的租户的录像（目录按归属隔离）。"""
    rec = _recorder(tmp_path)
    _write_video(tmp_path, "acctA/anchor/a.mp4")
    _write_video(tmp_path, "acctB/anchor/b.mp4")

    monkeypatch.setattr(lr.LiveRecorder, "_all_accounts", staticmethod(lambda: [
        _FakeAccount("acctA", owner_id="u1", label="acctA"),
        _FakeAccount("acctB", owner_id="u2", label="acctB"),
    ]))
    tenant_ctx("u1", role="user")
    res = rec.cleanup_files(before=time.time() + 1)
    # u1 只能删自己目录下的: acctA 被删, acctB 原封不动。
    assert res["deleted"] == 1
    assert not (tmp_path / "acctA/anchor/a.mp4").exists()
    assert (tmp_path / "acctB/anchor/b.mp4").exists()

    # 显式指定别人的路径也删不掉。
    res2 = rec.delete_files(["acctB/anchor/b.mp4"])
    assert res2["deleted"] == 0
    assert res2["blocked"]
    assert (tmp_path / "acctB/anchor/b.mp4").exists()


def test_recorder_cross_tenant_list_blocked(tmp_path, tenant_ctx, monkeypatch):
    """普通租户看不到别的租户的录像清单。"""
    rec = _recorder(tmp_path)
    _write_video(tmp_path, "acctA/anchor/a.mp4")
    _write_video(tmp_path, "acctB/anchor/b.mp4")
    monkeypatch.setattr(lr.LiveRecorder, "_all_accounts", staticmethod(lambda: [
        _FakeAccount("acctA", owner_id="u1", label="acctA"),
        _FakeAccount("acctB", owner_id="u2", label="acctB"),
    ]))
    tenant_ctx("u1", role="user")
    files = rec.list_files()["files"]
    names = [f["path"] for f in files]
    assert not any(n.startswith("acctB/") for n in names)
    assert any(n.startswith("acctA/") for n in names)


def test_recorder_cross_tenant_label_collision_isolated(tmp_path, tenant_ctx, monkeypatch):
    """两个租户用同一个 label 时，录像目录必须分开（否则互相可见互相删）。"""
    rec = _recorder(tmp_path)
    monkeypatch.setattr(lr.LiveRecorder, "_all_accounts", staticmethod(lambda: [
        _FakeAccount("acctA", owner_id="u1", label="默认账号"),
        _FakeAccount("acctB", owner_id="u2", label="默认账号"),
    ]))
    dmap = rec._account_dir_map()
    assert dmap["acctA"][0] != dmap["acctB"][0]
    assert dmap["acctA"][0].startswith("默认账号")
    assert dmap["acctA"][0].endswith("acctA"[:8])
    assert dmap["acctB"][0].endswith("acctB"[:8])


def test_recorder_account_dir_names_are_globally_unique(tmp_path, monkeypatch):
    """目录名必须全局唯一：后缀名也不能撞上别人的 label。"""
    rec = _recorder(tmp_path)
    monkeypatch.setattr(lr.LiveRecorder, "_all_accounts", staticmethod(lambda: [
        _FakeAccount("acctA", owner_id="u1", label="默认账号"),
        _FakeAccount("acctB", owner_id="u2", label="默认账号"),
        # 第三个账号的 label 恰好等于第一个账号会生成的后缀名。
        _FakeAccount("acctC", owner_id="u3", label="默认账号_acctA"),
    ]))
    dmap = rec._account_dir_map()
    names = [v[0] for v in dmap.values()]
    assert len(set(names)) == len(names), names


def test_recorder_merge_output_protected(tmp_path):
    """合并中的成片不能被删（ffmpeg 正在往里写）。"""
    rec = _recorder(tmp_path)
    out = tmp_path / "acct" / "anchor" / "主播_123_20260101_120000_完整.mp4"
    _write_video(tmp_path, "acct/anchor/主播_123_20260101_120000_完整.mp4")
    with rec._merge_lock:
        rec._merge_outputs.add(str(out.resolve()))
    assert rec._file_active(out) is True


def test_recorder_forbidden_account_dir_deletes_nothing(tmp_path, monkeypatch):
    """越权账号拿到的目录名必须是"匹配不到任何目录"的哨兵值。"""
    rec = _recorder(tmp_path)
    _write_video(tmp_path, "acctA/anchor/a.mp4")

    class _Perm:
        def get(self, *a, **k):
            raise KeyError("账号不存在: X")

    def _boom(account_id=None, **_kw):
        raise PermissionError("无权使用此账号: %s" % account_id)

    monkeypatch.setattr(lr.LiveRecorder, "_all_accounts", staticmethod(lambda: [
        _FakeAccount("acctA", owner_id="u1", label="acctA"),
    ]))
    import console.accounts as accts_mod
    monkeypatch.setattr(accts_mod, "client_for", _boom)
    name = rec.account_dir_name("acctA")
    assert name == lr._FORBIDDEN_DIR
    # 用这个哨兵去清理: 什么也不该被删。
    res = rec.cleanup_files(account=name)
    assert res["deleted"] == 0
    assert (tmp_path / "acctA/anchor/a.mp4").exists()


# ==================================================================== 问题 4
# live_hub / live_bridge：连接与任务泄漏


def test_hub_bind_none_cancels_background_task():
    """账号被删除时，bind(None, None) 必须把后台轮询任务一起停掉。"""

    async def _run():
        hub = hub_mod.LiveHub.for_account("acct-x")
        hub.bind(object(), SimpleNamespace(account_id="acct-x"))
        hub._start()
        task = hub._task
        assert task is not None
        hub.bind(None, None)
        await asyncio.sleep(0)
        # 任务已被取消/取消中，不会再空转。
        assert task.cancelled() or task.done()
        assert hub._client is None
        assert hub._acct is None
        await hub.stop()

    asyncio.run(_run())


def test_hub_stop_releases_credentials():
    """stop() 之后不能还攥着该账号的 cookie 引用。"""

    async def _run():
        hub = hub_mod.LiveHub.for_account("acct-y")
        hub.bind(object(), SimpleNamespace(account_id="acct-y"))
        await hub.stop()
        assert hub._client is None
        assert hub._acct is None
        assert hub._rooms == {}

    asyncio.run(_run())


def test_hub_stop_from_inside_own_task_does_not_deadlock():
    """stop() 若在 Hub 自己的协程里被调用，不能自 await 死锁。"""

    async def _run():
        hub = hub_mod.LiveHub.for_account("acct-z")
        hub.bind(object(), SimpleNamespace(account_id="acct-z"))
        # 直接验证 _cancel_and_wait 的自 await 保护：把当前任务塞进 _task。
        cur = asyncio.current_task()
        hub._task = cur
        await hub.stop()          # 不应抛异常 / 死锁
        assert hub._task is None

    asyncio.run(asyncio.wait_for(_run(), timeout=5))


def test_hub_unregister_on_account_removal():
    """账号删除后 Hub 必须从注册表摘除（否则会捞回已删账号的 Hub）。"""
    hub = hub_mod.LiveHub.for_account("acct-del")
    hub.bind(object(), SimpleNamespace(account_id="acct-del"))
    hub.bind(None, None)
    assert "acct-del" not in hub_mod.LiveHub._instances
    hub_mod.LiveHub._instances.clear()
    hub_mod.LiveHub._default_hub = None


def test_hub_prunes_stale_subscribers():
    """失联订阅者要被摘除，否则房间永不回收、还会一直占账号额度轮询。"""
    now = time.time()
    room = hub_mod._HubRoom("rid", SimpleNamespace())
    q = hub_mod._TrackedQueue()
    room.subs[q] = now
    assert room.alive is True
    # 假装订阅者 10 分钟没取过消息。
    q.last_get = now - 600
    assert room.prune_subs(now) == 1
    assert room.alive is False


def test_bridge_redact_masks_env_tokens():
    """大肥鱼日志里的环境变量型凭据也要脱敏。"""
    out = live_bridge._redact("CONSOLE_GATEWAY_TOKEN=abcdef123456")
    assert "abcdef123456" not in out
    out2 = live_bridge._redact("WHALE_CONSOLE_TOKEN=zzz")
    assert "zzz" not in out2
    # 普通变量名不能被误脱敏。
    assert live_bridge._redact("DESIGN=blue") == "DESIGN=blue"
    assert live_bridge._redact("port=8017") == "port=8017"


def test_bridge_redact_masks_sign_params():
    """直播签名参数（sign/t_id/sessionid）也要脱敏。"""
    out = live_bridge._redact("url?sign=DEADBEEF&t_id=CAFEBABE")
    assert "DEADBEEF" not in out
    assert "CAFEBABE" not in out
    out2 = live_bridge._redact("sessionid=SECRETSESSION")
    assert "SECRETSESSION" not in out2


def test_bridge_spawn_exception_terminates_child(tmp_path, monkeypatch):
    """健康检查抛异常时子进程必须被收掉，否则留下占端口的孤儿进程。"""
    host = live_bridge.Host()
    killed = {"n": 0}

    class _FakeProc:
        pid = 4242
        stdout = None

        def __init__(self):
            self._alive = True

        def poll(self):
            return None if self._alive else -1

        def terminate(self):
            self._alive = False
            killed["n"] += 1

        def wait(self, timeout=None):
            self._alive = False
            return 0

        def kill(self):
            self._alive = False

    root = tmp_path / "whale"
    (root / "backend" / "app").mkdir(parents=True)
    (root / "backend" / "app" / "main.py").write_text("x", encoding="utf-8")

    monkeypatch.setattr(live_bridge, "_resolve_python",
                        lambda: ("python", "path"))
    monkeypatch.setattr(live_bridge, "_whale_root", lambda: root)
    monkeypatch.setattr(live_bridge, "_python_version", lambda _py: "3.13 64bit")
    monkeypatch.setattr(live_bridge.subprocess, "Popen",
                        lambda *a, **k: _FakeProc())
    monkeypatch.setattr(live_bridge.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(stdout="", stderr="",
                                                        returncode=0))
    monkeypatch.setattr(host, "_wait_healthy",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))

    ok = host._spawn()
    assert ok is False
    assert killed["n"] >= 1, "子进程必须被终止，不能留孤儿"
    assert host._proc is None


def test_bridge_stop_joins_threads(monkeypatch):
    """stop() 之后监管线程与日志泵线程都要退出。"""
    host = live_bridge.Host()
    alive = {"sup": True}

    def _fake_supervise():
        while alive["sup"]:
            time.sleep(0.01)

    th = threading.Thread(target=_fake_supervise, daemon=True)
    host._supervisor = th
    th.start()
    host._closing.set()
    host._stop_threads(timeout=1.0)
    alive["sup"] = False
    th.join(timeout=2.0)
    assert not th.is_alive()
    assert host._supervisor is None
    host._closing.clear()


def test_bridge_kill_tree_posix_fallback(monkeypatch):
    """非 Windows 下 kill_tree 不能只依赖 taskkill（容器里会留孤儿）。"""
    host = live_bridge.Host()
    calls = {"killpg": 0, "kill": 0}

    monkeypatch.setattr(live_bridge.os, "name", "posix")
    # getpgid/killpg 是 POSIX 专有, Windows 上 os 模块没有这些属性,
    # 所以用 raising=False 注入假实现。
    monkeypatch.setattr(live_bridge.os, "getpgid", lambda _pid: 1000,
                        raising=False)
    monkeypatch.setattr(live_bridge.os, "killpg",
                        lambda _pg, _sig: calls.__setitem__("killpg",
                                                           calls["killpg"] + 1),
                        raising=False)
    monkeypatch.setattr(live_bridge.os, "kill",
                        lambda _pid, _sig: calls.__setitem__("kill",
                                                             calls["kill"] + 1),
                        raising=False)
    host._kill_tree(123)
    assert calls["killpg"] == 1
