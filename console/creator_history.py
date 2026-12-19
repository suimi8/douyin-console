# -*- coding: utf-8 -*-
"""博主历史快照持久化（append-only JSONL）。

每次 ``/api/user/profile``（以及作品列表拉取）成功后，把博主的
{sec_uid, nickname, follower_count, aweme_count, 抓取时间, 核心KPI}
追加写入 ``console/data/creator_snapshots/<sec_uid>.jsonl``：

* 目录不存在自动创建（Windows / POSIX 通用，全用 os.path 拼接）；
* 只追加、不覆盖，天然保留完整时间线；
* 读取端 ``history()`` 按抓取时间升序返回，并给出 follower 增长差分。

模块自身零网络、零外部依赖，便于单测；``record_*`` 吞掉内部异常
（快照失败绝不影响采集主链路），``history()`` 把坏行跳过。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional

__all__ = [
    "SNAPSHOT_DIR",
    "snapshot_path",
    "record_snapshot",
    "record_from_profile",
    "record_from_identity",
    "history",
    "history_with_diffs",
]

# console/creator_history.py -> console/data/creator_snapshots
SNAPSHOT_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "creator_snapshots")

_LOCK = threading.Lock()
_SEC_UID_RE = re.compile(r"^MS4wLjAB[A-Za-z0-9_\-]{10,}$")

# 核心KPI: 随快照落盘的关键指标（字段名与 slim_user 保持一致）
_KPI_FIELDS = (
    "follower_count", "following_count", "aweme_count", "total_favorited",
    "room_id", "ip_location", "is_verified",
)


def _valid_sec_uid(sec_uid: Any) -> bool:
    return bool(isinstance(sec_uid, str) and _SEC_UID_RE.match(sec_uid))


_OWNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}$")


def _valid_owner_id(owner_id: Any) -> bool:
    return isinstance(owner_id, str) and bool(_OWNER_RE.fullmatch(owner_id)) and owner_id not in {".", ".."}


def snapshot_path(sec_uid: str, owner_id: Optional[str] = None) -> str:
    """Return a safe snapshot path.

    ``owner_id`` is mandatory for production storage. The unscoped form is
    retained only for the legacy unit-test API and is never used by HTTP
    routes.
    """
    if not _valid_sec_uid(sec_uid):
        return os.path.join(SNAPSHOT_DIR, "")
    if owner_id is None:
        return os.path.join(SNAPSHOT_DIR, "%s.jsonl" % sec_uid)
    if not _valid_owner_id(owner_id):
        raise ValueError("invalid owner_id")
    return os.path.join(SNAPSHOT_DIR, owner_id, "%s.jsonl" % sec_uid)


def _num(value: Any):
    """KPI 数值归一: int 可转，str 数字可转，其余 None。"""
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None


def record_snapshot(sec_uid: str, nickname: Any = None,
                    follower_count: Any = None, aweme_count: Any = None,
                    kpi: Optional[Dict[str, Any]] = None,
                    source: str = "profile",
                    captured_at: Optional[float] = None,
                    owner_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """追加一条快照；sec_uid 非法或写盘失败返回 None（绝不抛异常）。"""
    if not _valid_sec_uid(sec_uid) or (owner_id is not None and not _valid_owner_id(owner_id)):
        return None
    snap: Dict[str, Any] = {
        "sec_uid": sec_uid,
        "nickname": nickname if nickname not in (None, "") else None,
        "follower_count": _num(follower_count),
        "aweme_count": _num(aweme_count),
        "captured_at": float(captured_at if captured_at is not None else time.time()),
        "source": str(source or "profile"),
    }
    if isinstance(kpi, dict):
        core = {}
        for field in _KPI_FIELDS:
            v = kpi.get(field)
            if v not in (None, ""):
                core[field] = v
        if core:
            snap["kpi"] = core
    line = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
    try:
        with _LOCK:
            directory = os.path.join(SNAPSHOT_DIR, owner_id) if owner_id is not None else SNAPSHOT_DIR
            os.makedirs(directory, exist_ok=True)
            with open(snapshot_path(sec_uid, owner_id), "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except OSError:
        return None
    return snap


def _pick(prof: Dict[str, Any], ident: Dict[str, Any], field: str):
    v = prof.get(field)
    if v in (None, ""):
        v = ident.get(field)
    return v


def record_from_profile(out: Any, source: str = "profile", owner_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """从 ``AwemeClient.profile_batch`` 的返回值提取快照并落盘。

    输出形态: {"identity": {..., sec_uid}, "profile": slim_user, ...}
    identity 是 resolve() 的输出、同样带 slim 字段，双路兜底取值。
    """
    if not isinstance(out, dict):
        return None
    ident = out.get("identity") or {}
    prof = out.get("profile") or {}
    if not isinstance(ident, dict):
        ident = {}
    if not isinstance(prof, dict):
        prof = {}
    sec_uid = str(ident.get("sec_uid") or prof.get("sec_uid") or "")
    kpi_src: Dict[str, Any] = {}
    for field in _KPI_FIELDS:
        v = _pick(prof, ident, field)
        if v not in (None, ""):
            kpi_src[field] = v
    return record_snapshot(
        sec_uid, nickname=_pick(prof, ident, "nickname"),
        follower_count=_num(kpi_src.get("follower_count")),
        aweme_count=_num(kpi_src.get("aweme_count")),
        kpi=kpi_src, source=source, owner_id=owner_id)


def record_from_identity(identity: Any, source: str = "posts", owner_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """从 ``ac.resolve()`` 的 identity（含 slim 字段）落一条轻量快照。"""
    if not isinstance(identity, dict):
        return None
    return record_from_profile({"identity": identity, "profile": identity},
                               source=source, owner_id=owner_id)


def history(sec_uid: str, owner_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """读取某博主全部快照，按 captured_at 升序（坏行跳过）。"""
    if not _valid_sec_uid(sec_uid) or (owner_id is not None and not _valid_owner_id(owner_id)):
        return []
    path = snapshot_path(sec_uid, owner_id)
    out: List[Dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("sec_uid"):
                    out.append(obj)
    except OSError:
        return []
    out.sort(key=lambda x: float(x.get("captured_at") or 0))
    return out


def history_with_diffs(sec_uid: str, owner_id: Optional[str] = None) -> Dict[str, Any]:
    """历史快照 + follower 增长差分。

    返回: {"sec_uid", "count", "snapshots", "follower_diffs",
           "follower_growth_total"}
    follower_diffs 与 snapshots 等长: 第 i 项 = f[i]-f[i-1]（首条/缺值为 None）。
    """
    snaps = history(sec_uid, owner_id=owner_id)
    diffs: List[Optional[int]] = []
    prev: Optional[int] = None
    for s in snaps:
        cur = _num(s.get("follower_count"))
        if prev is None or cur is None:
            diffs.append(None)
        else:
            diffs.append(cur - prev)
        if cur is not None:
            prev = cur
    first = next((_num(s.get("follower_count")) for s in snaps
                  if _num(s.get("follower_count")) is not None), None)
    last = next((_num(s.get("follower_count")) for s in reversed(snaps)
                 if _num(s.get("follower_count")) is not None), None)
    total = None if (first is None or last is None) else last - first
    return {"sec_uid": sec_uid, "count": len(snaps), "snapshots": snaps,
            "follower_diffs": diffs, "follower_growth_total": total}
