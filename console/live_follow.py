# -*- coding: utf-8 -*-
"""关注主播：开播检测 → 自动录制 + 加入「采集房间」监控。

检测走 ``/webcast/distribution/check_user_live_status/``（单 uid，实测
``data[0].user_live[0]`` 带 ``live_status`` / ``room_id_str``）。该接口
一次只接受一个 uid（逗号分隔会报 Request params error），所以按关注列表
串行检查，间隔 0.4s 控制单账号 QPS。

职责边界：
* 开播：确保房间进入采集器监控（自动录像由采集器钩子或这里兜底启动）；
* 下播：只停 ``source=follow`` 的录制，绝不误停用户手动录制；
* 状态落 ``followed_anchors`` 表，供页面展示与跨重启恢复。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

from . import live as livemod
from .accounts import client_for

CHECK_GAP_S = 0.4


def _parse_live(resp: Any, anchor_id: str) -> tuple[bool, str, str]:
    """返回 ``(live, room_id, error)``。"""
    if not isinstance(resp, dict):
        return False, "", "响应不是 JSON"
    code = resp.get("status_code")
    if code not in (0, None):
        return False, "", "status_code=%s" % code
    data = resp.get("data")
    entries = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        lives = entry.get("user_live")
        if not isinstance(lives, list):
            continue
        for item in lives:
            if not isinstance(item, dict):
                continue
            uid = str(item.get("user_id_str") or item.get("user_id") or "")
            if uid and uid != anchor_id:
                continue
            rid = str(item.get("room_id_str") or item.get("room_id") or "")
            try:
                status = int(item.get("live_status") or 0)
            except (TypeError, ValueError):
                status = 0
            return status == 1, rid, ""
    return False, "", ""


class FollowManager:
    """关注主播开播检查循环。"""

    def __init__(self, store: Any, settings: Any) -> None:
        self.store = store
        self.settings = settings
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self._lock = asyncio.Lock()
        self.last_error = ""

    def _interval(self) -> float:
        try:
            value = float(self.settings.get("record.follow_interval_s", 10.0))
        except Exception:                                # noqa: BLE001
            value = 20.0
        return max(10.0, min(300.0, value))

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(self._loop(), name="live-follow")

    async def stop(self) -> None:
        self._stopping = True
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _loop(self) -> None:
        await asyncio.sleep(1.0)
        while not self._stopping:
            try:
                await self.check_all()
            except asyncio.CancelledError:
                raise
            except Exception as exc:                     # noqa: BLE001
                self.last_error = "%s: %s" % (type(exc).__name__, exc)
            await asyncio.sleep(self._interval())

    # ------------------------------------------------------------------ 检查
    async def check_all(self, account_id: Optional[str] = None) -> Dict[str, Any]:
        async with self._lock:
            return await self._check_all(account_id)

    async def _check_all(self, account_id: Optional[str] = None) -> Dict[str, Any]:
        if account_id:
            return await self._check_account(account_id)
        out: Dict[str, Any] = {"checked": 0, "live": 0, "results": []}
        rows = self.store.query(
            "SELECT DISTINCT account_id FROM followed_anchors WHERE enabled=1")
        for row in rows:
            aid = str(row.get("account_id") or "")
            if not aid:
                continue
            res = await self._check_account(aid)
            out["checked"] += int(res.get("checked") or 0)
            out["live"] += int(res.get("live") or 0)
            out["results"].append(res)
        return out

    async def _check_account(self, account_id: str) -> Dict[str, Any]:
        rows = self.store.list_followed(account_id)
        result = {"account_id": account_id, "checked": 0, "live": 0,
                  "items": []}
        if not rows:
            return result
        try:
            client, acct = client_for(account_id)
        except Exception as exc:                         # noqa: BLE001
            self.last_error = "账号不可用: %s" % exc
            return {**result, "error": self.last_error}
        try:
            for row in rows:
                if not int(row.get("enabled") or 0):
                    continue
                result["checked"] += 1
                item = await self._check_one(client, acct, account_id, row)
                if item.get("live"):
                    result["live"] += 1
                result["items"].append(item)
                await asyncio.sleep(CHECK_GAP_S)
        finally:
            try:
                client.close()
            except Exception:                            # noqa: BLE001
                pass
        return result

    async def check_anchor(self, account_id: str,
                           anchor_id: str) -> Dict[str, Any]:
        async with self._lock:
            row = self.store.get_followed(account_id, anchor_id)
            if not row:
                return {"ok": False, "error": "未关注该主播"}
            try:
                client, acct = client_for(account_id)
            except Exception as exc:                     # noqa: BLE001
                return {"ok": False, "error": "账号不可用: %s" % exc}
            try:
                item = await self._check_one(client, acct, account_id, row)
            finally:
                try:
                    client.close()
                except Exception:                        # noqa: BLE001
                    pass
            return {"ok": True, **item}

    async def _check_one(self, client: Any, acct: Any, account_id: str,
                         row: Dict[str, Any]) -> Dict[str, Any]:
        anchor_id = str(row.get("anchor_id") or "")
        try:
            resp = await asyncio.to_thread(
                livemod.user_live_status, client, acct, anchor_id)
            live, room_id, err = _parse_live(resp, anchor_id)
        except Exception as exc:                         # noqa: BLE001
            live, room_id = False, ""
            err = "%s: %s" % (type(exc).__name__, exc)
        now = time.time()
        old_live = int(row.get("live_status") or 0)
        fields: Dict[str, Any] = {"last_check": now, "last_error": err or None}
        if live:
            fields["live_status"] = 1
            fields["last_live_at"] = now
            if room_id:
                fields["room_id"] = room_id
        else:
            fields["live_status"] = 0
        self.store.update_followed(account_id, anchor_id, **fields)
        if live and room_id:
            if old_live != 1:
                try:
                    self.store.open_live_session(
                        account_id, anchor_id, room_id,
                        nickname=str(row.get("nickname") or ""),
                        recorded=False)
                except Exception as exc:                 # noqa: BLE001
                    self.last_error = "session: %s" % exc
            if int(row.get("auto_record") or 0):
                await self._on_live(account_id, room_id, anchor_id,
                                    first=old_live != 1)
        elif old_live == 1:
            await self._on_offline(account_id, str(row.get("room_id") or ""))
            try:
                self.store.close_live_session(
                    account_id, anchor_id, str(row.get("room_id") or ""))
            except Exception as exc:                     # noqa: BLE001
                self.last_error = "session: %s" % exc
        return {"anchor_id": anchor_id, "live": live,
                "room_id": room_id or str(fields.get("room_id") or ""),
                "error": err}

    # ------------------------------------------------------------------ 动作
    async def _on_live(self, account_id: str, room_id: str,
                       anchor_id: str, first: bool) -> None:
        # 1) 加入监控（采集用）。
        try:
            from .collector import get_manager
            manager = get_manager(account_id)
            if manager is not None:
                await manager.add_room(room_id, anchor_id=anchor_id)
        except Exception as exc:                         # noqa: BLE001
            self.last_error = "add_room: %s" % exc
        # 2) 若当前账号所属租户已开启「直播无人值守自动录制」，开播立即自动拉起录制！
        try:
            from .accounts import store as acct_store_fn
            from .live_recorder import get_recorder
            acct = acct_store_fn().get(account_id)
            owner_id = str(getattr(acct, "owner_id", "") or "").strip() or "admin"
            rule = self.store.get_autopilot_rule(owner_id)
            if rule.get("enabled") and rule.get("auto_record_on_live", True):
                rec = get_recorder()
                if rec is not None:
                    already_rec = any(
                        getattr(s, "room_id", "") == room_id and s.running()
                        for s in rec.sessions.values()
                    )
                    if not already_rec:
                        res = await rec.start_rooms([room_id], account_id=account_id, source="auto")
                        evt_name = "live.autopilot.record_started" if res.get("ok") else "live.autopilot.record_rejected"
                        try:
                            await self.store.log_event(
                                evt_name,
                                {"owner_id": owner_id, "account_id": account_id,
                                 "anchor_id": anchor_id, "room_id": room_id,
                                 "reason": "" if res.get("ok") else str(res.get("error") or res.get("message") or "start_rejected")})
                        except Exception:            # noqa: BLE001
                            pass
        except Exception as exc:                         # noqa: BLE001
            self.last_error = "autopilot_record: %s" % exc
        if first:
            try:
                await self.store.log_event(
                    "live.follow.live",
                    {"account_id": account_id, "anchor_id": anchor_id,
                     "room_id": room_id})
            except Exception:                            # noqa: BLE001
                pass

    # ------------------------------------------------------------------ 导入
    async def import_anchors(self, account_id: str, source: str = "monitored",
                             limit: int = 50,
                             auto_record: bool = True) -> Dict[str, Any]:
        """从「现有监控房间 / 人气榜 / 关注列表」批量导入关注主播。

        去重规则: 同一账号下 anchor_id 已存在则跳过；缺 anchor_id 的条目
        若带 room_id 会用 room_info 反查补齐（较慢，受 limit 限制）。
        """
        cap = max(1, min(int(limit or 50), 200))
        if source == "rank":
            items = await self._from_rank(cap)
        elif source == "follow_feed":
            items = await self._from_follow_feed(account_id, cap)
        else:
            items = self._from_monitored(account_id, cap)
        imported: List[Dict[str, Any]] = []
        skipped = 0
        errors: List[str] = []
        for item in items[:cap]:
            anchor_id = str(item.get("anchor_id") or "")
            room_id = str(item.get("room_id") or "")
            if not anchor_id and room_id:
                anchor_id = await self._anchor_from_room(account_id, room_id,
                                                         errors)
            if not anchor_id:
                skipped += 1
                continue
            if self.store.get_followed(account_id, anchor_id):
                skipped += 1
                continue
            try:
                self.store.upsert_followed(
                    account_id, anchor_id,
                    str(item.get("nickname") or ""),
                    str(item.get("avatar") or ""),
                    str(item.get("web_rid") or ""),
                    bool(auto_record))
                if room_id:
                    self.store.update_followed(account_id, anchor_id,
                                               room_id=room_id)
                imported.append({"anchor_id": anchor_id, "room_id": room_id,
                                 "nickname": item.get("nickname") or ""})
            except Exception as exc:                     # noqa: BLE001
                errors.append("%s: %s" % (anchor_id, exc))
        return {"ok": True, "source": source, "found": len(items),
                "imported": len(imported), "skipped": skipped,
                "items": imported, "errors": errors[:10]}

    def _from_monitored(self, account_id: str, limit: int) -> List[Dict[str, Any]]:
        from .collector import get_manager
        out: List[Dict[str, Any]] = []
        manager = get_manager(account_id)
        if manager is None:
            return out
        for room_id, rc in list(getattr(manager, "rooms", {}).items()):
            if getattr(rc, "stop_event", None) is not None \
                    and rc.stop_event.is_set():
                continue
            out.append({"anchor_id": getattr(rc, "anchor_id", None),
                        "nickname": getattr(rc, "anchor_name", None),
                        "room_id": str(room_id),
                        "web_rid": getattr(rc, "web_rid", None)})
            if len(out) >= limit:
                break
        return out

    async def _from_rank(self, limit: int) -> List[Dict[str, Any]]:
        try:
            from .live_rank import get_hub
            hub = get_hub()
            await hub.ensure_started()
            data = hub.top(0, limit)
        except Exception as exc:                         # noqa: BLE001
            self.last_error = "rank: %s" % exc
            return []
        out = []
        for row in (data.get("rooms") or []):
            out.append({"anchor_id": row.get("anchor_id"),
                        "nickname": row.get("anchor_name"),
                        "room_id": row.get("room_id"),
                        "web_rid": row.get("web_rid")})
        return out

    async def _from_follow_feed(self, account_id: str,
                                limit: int) -> List[Dict[str, Any]]:
        try:
            client, acct = client_for(account_id)
        except Exception as exc:                         # noqa: BLE001
            self.last_error = "follow_feed: %s" % exc
            return []
        try:
            resp = await asyncio.to_thread(livemod.follow_feed, client, acct)
        except Exception as exc:                         # noqa: BLE001
            self.last_error = "follow_feed: %s" % exc
            return []
        finally:
            try:
                client.close()
            except Exception:                            # noqa: BLE001
                pass
        data = (resp or {}).get("data") or {}
        entries = data.get("data") if isinstance(data, dict) else data
        out: List[Dict[str, Any]] = []
        for entry in (entries or []):
            if not isinstance(entry, dict):
                continue
            room = entry.get("room") if isinstance(entry.get("room"), dict) \
                else entry
            owner = (room.get("owner") or entry.get("user")
                     or entry.get("author") or {})
            anchor_id = str(owner.get("id_str") or owner.get("id")
                            or entry.get("user_id") or "")
            room_id = str(room.get("id_str") or room.get("room_id_str")
                          or room.get("id") or "")
            out.append({"anchor_id": anchor_id,
                        "nickname": owner.get("nickname") or "",
                        "room_id": room_id,
                        "web_rid": owner.get("web_rid") or ""})
            if len(out) >= limit:
                break
        return out

    async def _anchor_from_room(self, account_id: str, room_id: str,
                                errors: List[str]) -> str:
        try:
            client, acct = client_for(account_id)
        except Exception as exc:                         # noqa: BLE001
            errors.append("账号不可用: %s" % exc)
            return ""
        try:
            info = await asyncio.to_thread(livemod.room_info, client, acct,
                                           room_id)
        except Exception as exc:                         # noqa: BLE001
            errors.append("room_info %s: %s" % (room_id, exc))
            return ""
        finally:
            try:
                client.close()
            except Exception:                            # noqa: BLE001
                pass
        owner = ((info or {}).get("data") or {}).get("owner") or {}
        return str(owner.get("id_str") or owner.get("id") or "")

    async def _on_offline(self, account_id: str, room_id: str) -> None:
        if not room_id:
            return
        try:
            from .live_recorder import get_recorder
            rec = get_recorder()
            if rec is not None:
                await rec.stop_room_if_source(account_id, room_id,
                                              source="follow",
                                              reason="follow_offline")
        except Exception as exc:                         # noqa: BLE001
            self.last_error = "stop: %s" % exc


_follow: Optional[FollowManager] = None


def set_follow(manager: Optional[FollowManager]) -> None:
    global _follow
    _follow = manager


def get_follow() -> Optional[FollowManager]:
    return _follow
