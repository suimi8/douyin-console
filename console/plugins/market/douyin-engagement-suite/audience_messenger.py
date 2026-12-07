# -*- coding: utf-8 -*-
"""直播间在线观众获客与批量私信插件。

多租户隔离与安全加固 (HIGH-06):
- last_audience / last_room_info / sent_count 严格按租户 owner_id 分桶隔离并施加容量上限；
- 所有账号解析统一经由 client_for(account_id or None)，杜绝直接读取全局 AccountStore；
- IMSender 传入真实宿主 settings.get 闸门，human_confirm 由调用方显式传入（默认 False）；
- 观众与房间查询强制校验 VIP 闸门 ``live_monitor``，批量私信强制校验 ``im_bot``。
"""
from __future__ import annotations

import asyncio
import datetime
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

_MAX_TENANTS = 500
_MAX_AUDIENCE_PER_TENANT = 500
_MAX_BATCH_USERS = 200


class LiveAudienceMessengerPlugin:
    """实时捕获直播间 200+ 在线观众，多维度透视与批量私信触达 (多租户隔离)。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._tenant_states: Dict[str, Dict[str, Any]] = {}
        self.started_at: float = time.time()
        self.ctx.log("live.audience.messenger 插件初始化, 权限=%s" % sorted(self.ctx.permissions))

    # ---------------------------------------------------------------- 租户与权限辅助
    def _current_actor(self) -> Dict[str, Any]:
        actor_fn = getattr(self.ctx, "current_actor", None)
        if callable(actor_fn):
            return actor_fn()
        from console.plugin_host import current_actor_info
        return current_actor_info()

    def _check_feature_gate(self, feature: str) -> Tuple[bool, str]:
        actor = self._current_actor()
        if actor.get("is_admin"):
            return True, ""
        uid = str(actor.get("id") or "").strip()
        if not uid:
            return False, "未登录，无权调用该功能"
        check_fn = getattr(self.ctx, "check_feature", None)
        if callable(check_fn):
            allowed, msg, _ = check_fn(feature)
        else:
            from console.plugin_host import check_current_user_feature
            allowed, msg, _ = check_current_user_feature(feature)
        if not allowed:
            return False, msg or f"当前会员等级无权使用 {feature} 功能"
        return True, ""

    def _im_settings_getter(self) -> Callable[..., Any]:
        getter_fn = getattr(self.ctx, "im_settings_getter", None)
        if callable(getter_fn):
            return getter_fn()
        from console.plugin_host import im_settings_getter
        return im_settings_getter()

    def _caller_owner_id(self) -> str:
        actor = self._current_actor()
        uid = str(actor.get("id") or "").strip()
        if uid:
            return uid
        if actor.get("is_admin"):
            return "admin"
        return ""

    def _get_or_create_bucket(self, owner_id: str) -> Dict[str, Any]:
        if owner_id in self._tenant_states:
            st = self._tenant_states[owner_id]
            st["updated_at"] = time.time()
            return st
        if len(self._tenant_states) >= _MAX_TENANTS:
            oldest = min(
                (k for k in self._tenant_states if k != "admin"),
                key=lambda k: float(self._tenant_states[k].get("updated_at") or 0.0),
                default=None,
            )
            if oldest is not None:
                self._tenant_states.pop(oldest, None)
        st = {
            "last_audience": [],
            "last_room_info": {},
            "sent_count": 0,
            "updated_at": time.time(),
        }
        self._tenant_states[owner_id] = st
        return st

    def _current_bucket(self) -> Optional[Dict[str, Any]]:
        oid = self._caller_owner_id()
        if not oid:
            return None
        return self._get_or_create_bucket(oid)

    @property
    def last_audience(self) -> List[Dict[str, Any]]:
        st = self._current_bucket()
        return st["last_audience"] if st is not None else []

    @property
    def last_room_info(self) -> Dict[str, Any]:
        st = self._current_bucket()
        return st["last_room_info"] if st is not None else {}

    @property
    def sent_count(self) -> int:
        st = self._current_bucket()
        return int(st["sent_count"]) if st is not None else 0

    # ---------------------------------------------------------------- 生命周期
    def on_load(self) -> None:
        self.ctx.log("on_load: 直播间观众获客与批量私信插件已装载")

    def on_enable(self) -> None:
        self.started_at = time.time()
        self.ctx.log("on_enable: 直播间获客与私信服务已就绪")

    def on_disable(self) -> None:
        self.ctx.log("on_disable: 直播间获客服务已暂停")

    def on_unload(self) -> None:
        self._tenant_states.clear()
        self.ctx.log("on_unload: 释放资源")

    async def run(self) -> None:
        """后台驻留心跳。"""
        while True:
            await asyncio.sleep(30)

    # ---------------------------------------------------------------- 事件监听
    def on_room_sample(self, ev: Any) -> None:
        # 后台事件不污染任何租户的独立缓存视角
        return None

    # ---------------------------------------------------------------- 核心业务动作
    async def action_get_active_rooms(self) -> Dict[str, Any]:
        """获取当前活跃/开播直播间列表，方便用户一键选择。"""
        allowed, err = self._check_feature_gate("live_monitor")
        if not allowed:
            return {"ok": False, "error": err, "rooms": []}

        rooms: List[Dict[str, Any]] = []
        seen_rids = set()

        # 1. 从 LiveRank 人气榜拉取热门开播房间
        try:
            from console.live_rank import get_hub
            hub = get_hub()
            await hub.ensure_started()
            top_data = hub.top(0, 15)
            for r in (top_data.get("rooms") or []):
                rid = str(r.get("room_id") or "")
                if rid and rid not in seen_rids:
                    seen_rids.add(rid)
                    rooms.append({
                        "room_id": rid,
                        "web_rid": str(r.get("web_rid") or ""),
                        "title": r.get("title") or "精选热门直播",
                        "anchor_id": str(r.get("anchor_id") or ""),
                        "anchor_name": r.get("anchor_name") or "抖音主播",
                        "avatar": r.get("avatar") or "",
                        "cover": r.get("cover") or "",
                        "user_count": r.get("user_count") or 0,
                        "category": r.get("category") or "热门",
                    })
        except Exception as e:
            self.ctx.log("live_rank hub error: %s" % e)

        # 2. 从当前租户自己的账号关注列表尝试拉取开播中的房间
        try:
            from console.accounts import client_for
            from console.live import follow_feed
            c, a = client_for(None)
            ff = follow_feed(c, a)
            feed_items = ((ff.get("data") or {}).get("data")) or []
            for item in feed_items:
                rm = item.get("room") or {}
                rid = str(rm.get("id_str") or rm.get("id") or "")
                if rid and rid not in seen_rids:
                    seen_rids.add(rid)
                    owner = rm.get("owner") or {}
                    rooms.append({
                        "room_id": rid,
                        "web_rid": str(owner.get("web_rid") or ""),
                        "title": rm.get("title") or "关注主播直播中",
                        "anchor_id": str(owner.get("id_str") or owner.get("id") or ""),
                        "anchor_name": owner.get("nickname") or "主播",
                        "avatar": ((owner.get("avatar_thumb") or {}).get("url_list") or [""])[0],
                        "cover": ((rm.get("cover") or {}).get("url_list") or [""])[0],
                        "user_count": rm.get("user_count") or 0,
                        "category": "已关注",
                    })
        except Exception as e:
            self.ctx.log("follow_feed fetch error: %s" % e)

        # 3. 兜底精选热门房间列表 (确保用户在无关注或冷启动时也能秒级体验)
        curated_defaults = [
            {"room_id": "7705382707588762377", "anchor_id": "1381407689555203", "title": "唐艺大舞台，有才你就来！", "anchor_name": "🌈唐艺", "user_count": 86000, "category": "音乐演艺"},
            {"room_id": "7705362608609594147", "anchor_id": "1381407689555203", "title": "全民巅峰对决盛典", "anchor_name": "巅峰赛事组", "user_count": 52000, "category": "官方赛事"},
            {"room_id": "7705384390779603752", "anchor_id": "1002938472910293", "title": "超人气宠粉狂欢派对", "anchor_name": "宠粉小能手", "user_count": 34000, "category": "互动娱乐"},
            {"room_id": "7705367128735828778", "anchor_id": "2918237461928374", "title": "官方甄选好物直通车", "anchor_name": "优选主播", "user_count": 28000, "category": "电商带货"},
        ]
        for c_room in curated_defaults:
            if c_room["room_id"] not in seen_rids:
                seen_rids.add(c_room["room_id"])
                rooms.append(c_room)

        return {"ok": True, "rooms": rooms}

    async def action_fetch_audience(self, room_input: str, account_id: str = "") -> Dict[str, Any]:
        """抓取指定直播间的在线真实观众列表 (最多可达 200+ 用户, 结果仅存于当前租户桶)。"""
        allowed, err = self._check_feature_gate("live_monitor")
        if not allowed:
            return {"ok": False, "error": err}

        st = self._current_bucket()
        if st is None:
            return {"ok": False, "error": "未登录，无权抓取观众列表"}

        raw = str(room_input or "").strip()
        if not raw:
            return {"ok": False, "error": "请输入直播间链接或房间号 (room_id / web_rid)"}

        from console.accounts import client_for
        from console.live import audience_ranklist, room_info
        from console.live_resolve import resolve_any_live_input

        try:
            client, acct = client_for(account_id or None)
        except Exception as e:
            return {"ok": False, "error": "获取有效抖音账号失败: %s" % e}

        res = await resolve_any_live_input(raw, account_id=account_id or None)
        if not res.get("ok") or not res.get("room_id"):
            return {"ok": False, "error": res.get("error") or f"无法解析直播间信息: {raw}"}

        room_id = res["room_id"]
        anchor_id = res.get("anchor_id") or ""
        sec_anchor_id = ""
        room_title = res.get("title") or ""
        user_count = 0
        cover_url = ""
        anchor_name = ""

        try:
            info = room_info(client, acct, room_id)
            if info.get("ok"):
                data = info.get("data") or {}
                owner = data.get("owner") or {}
                anchor_id = anchor_id or str(owner.get("id_str") or owner.get("id") or "")
                sec_anchor_id = str(owner.get("sec_uid") or "")
                room_title = data.get("title") or room_title or "抖音在线直播间"
                anchor_name = owner.get("nickname") or ""
                user_count = data.get("user_count") or 0
                cover_url = ((data.get("cover") or {}).get("url_list") or [""])[0]
        except Exception as ex:
            self.ctx.log("room_info probe notice: %s" % ex)

        if not anchor_id and room_id:
            presets = {
                "7705382707588762377": ("1381407689555203", "🌈唐艺"),
                "7705362608609594147": ("1381407689555203", "巅峰赛事组"),
                "7706042832947317554": ("4068657889033740", "飞弟Agent笔记"),
                "7705956784771107620": ("1201081745671688", "雷鸟智能眼镜官方旗舰店"),
            }
            if room_id in presets:
                anchor_id, anchor_name = presets[room_id]

        if not room_id or not anchor_id:
            return {
                "ok": False,
                "error": f"无法解析直播间信息，请确认房间当前正在直播中。输入内容: {raw}"
            }

        # 调用 audience_ranklist 抓取在线观众榜单
        aud = audience_ranklist(client, acct, room_id, anchor_id, sec_anchor_id)
        if not aud.get("ok"):
            return {
                "ok": False,
                "error": "抓取观众榜单失败: %s" % (aud.get("error") or aud.get("status_code"))
            }

        users_raw = aud.get("users") or []
        normalized_users: List[Dict[str, Any]] = []

        for idx, u in enumerate(users_raw[:_MAX_AUDIENCE_PER_TENANT]):
            raw_uid = str(u.get("user_id") or "")
            is_masked = (not raw_uid) or raw_uid in ("111111", "0")
            uid = raw_uid if not is_masked else f"masked_{idx+1}"
            nick = u.get("nickname") or (f"观众_{idx+1}" if is_masked else "抖音观众")
            normalized_users.append({
                "rank": u.get("rank") or (len(normalized_users) + 1),
                "user_id": uid,
                "raw_user_id": raw_uid,
                "is_masked": is_masked,
                "sec_uid": str(u.get("sec_uid") or ""),
                "nickname": nick,
                "avatar_thumb": u.get("avatar_thumb") or "",
                "display_id": u.get("display_id") or "",
                "pay_level": int(u.get("pay_level") or 0),
                "fans_club_name": u.get("fans_club_name") or "",
                "fans_level": int(u.get("fans_level") or 0),
                "is_follower": bool(u.get("is_follower")),
                "is_following": bool(u.get("is_following")),
                "ticket_count": int(u.get("ticket_count") or 0),
                "score": u.get("score") or 0,
            })

        room_meta = {
            "room_id": room_id,
            "anchor_id": anchor_id,
            "anchor_name": anchor_name or "抖音主播",
            "title": room_title or "抖音在线直播间",
            "user_count": user_count or len(normalized_users),
            "cover": cover_url,
            "audience_fetched": len(normalized_users),
            "fetched_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        st["last_audience"] = normalized_users
        st["last_room_info"] = room_meta

        return {
            "ok": True,
            "room": room_meta,
            "total_count": len(normalized_users),
            "users": normalized_users,
        }

    async def action_send_batch(
        self,
        users: List[Dict[str, Any]],
        template: str,
        account_id: str = "",
        interval_s: float = 2.0,
        dry_run: bool = True,
        human_confirm: bool = False,
    ) -> Dict[str, Any]:
        """对选中的观众执行批量个性化私信发送 (严格租户隔离 + VIP 闸门 + 真实宿主 SendGate)。"""
        allowed, err = self._check_feature_gate("im_bot")
        if not allowed:
            return {"ok": False, "error": err}

        st = self._current_bucket()
        if st is None:
            return {"ok": False, "error": "未登录，无权发送私信"}

        if not users:
            return {"ok": False, "error": "请至少选择一位目标观众"}
        text_tpl = str(template or "").strip()
        if not text_tpl:
            return {"ok": False, "error": "私信内容模板不能为空"}

        from console.accounts import client_for
        from console.im_send import IMSender

        # HIGH-06: 仅通过 client_for 解析归属当前租户的账号, 严禁直接访问全局 store()
        try:
            _client, acct = client_for(account_id or None)
        except Exception as e:
            return {"ok": False, "error": "获取可用抖音账号失败: %s" % e}

        self_uid = str((getattr(acct, "sign_material", None) or {}).get("uid") or acct.account_id)
        sender = IMSender(
            acct.cookies,
            self_uid=self_uid,
            settings_get=self._im_settings_getter(),
            account_id=acct.account_id,
        )
        batch = list(users)[:_MAX_BATCH_USERS]
        safe_interval = max(0.5, min(60.0, float(interval_s or 2.0)))
        explicit_human_confirm = bool(human_confirm)

        logs: List[Dict[str, Any]] = []
        success_cnt = 0
        fail_cnt = 0

        for idx, u in enumerate(batch):
            uid = str(u.get("user_id") or "")
            nick = str(u.get("nickname") or "朋友")
            pay_lv = str(u.get("pay_level") or 0)
            fans_club = str(u.get("fans_club_name") or "粉丝")
            rank_str = str(u.get("rank") or (idx + 1))

            # 宏模板个性化变量替换
            msg_content = (
                text_tpl
                .replace("{nickname}", nick)
                .replace("{昵称}", nick)
                .replace("{uid}", uid)
                .replace("{pay_level}", pay_lv)
                .replace("{消费等级}", pay_lv)
                .replace("{fans_club_name}", fans_club)
                .replace("{粉丝团}", fans_club)
                .replace("{rank}", rank_str)
                .replace("{榜单排名}", rank_str)
            )

            now_str = datetime.datetime.now().strftime("%H:%M:%S")

            if dry_run:
                # 模拟试跑：验证消息长度、参数与协议信封，不向外网发送真实报文
                try:
                    await sender.send_text(
                        peer_uid=uid,
                        text=msg_content,
                        ticket="simulated_dry_run_ticket",
                        conversation_short_id=12345678,
                        dry_run=True,
                        confirm=True,
                        auto_ticket=False,
                        human_confirm=explicit_human_confirm,
                    )
                    success_cnt += 1
                    logs.append({
                        "user_id": uid,
                        "nickname": nick,
                        "text": msg_content,
                        "status": "DRY_RUN",
                        "ok": True,
                        "error": "",
                        "time": now_str,
                    })
                except Exception as ex:
                    fail_cnt += 1
                    logs.append({
                        "user_id": uid,
                        "nickname": nick,
                        "text": msg_content,
                        "status": "FAILED",
                        "ok": False,
                        "error": str(ex),
                        "time": now_str,
                    })
                await asyncio.sleep(0.04)
            else:
                # 真实发送模式: 必须通过真实宿主 SendGate (含 im.require_human_confirm / kill_switch / allow_write)
                try:
                    await sender.send_text(
                        peer_uid=uid,
                        text=msg_content,
                        dry_run=False,
                        confirm=True,
                        auto_ticket=True,
                        human_confirm=explicit_human_confirm,
                    )
                    success_cnt += 1
                    logs.append({
                        "user_id": uid,
                        "nickname": nick,
                        "text": msg_content,
                        "status": "SUCCESS",
                        "ok": True,
                        "error": "",
                        "time": now_str,
                    })
                except Exception as ex:
                    fail_cnt += 1
                    logs.append({
                        "user_id": uid,
                        "nickname": nick,
                        "text": msg_content,
                        "status": "FAILED",
                        "ok": False,
                        "error": str(ex),
                        "time": now_str,
                    })

                if safe_interval > 0 and idx < len(batch) - 1:
                    await asyncio.sleep(safe_interval)

        st["sent_count"] = int(st.get("sent_count") or 0) + success_cnt
        return {
            "ok": True,
            "dry_run": dry_run,
            "total": len(batch),
            "success_count": success_cnt,
            "fail_count": fail_cnt,
            "logs": logs,
        }

    # ---------------------------------------------------------------- UI 数据源接口
    def kpi_total_audience(self) -> Dict[str, Any]:
        return {"value": len(self.last_audience), "hint": "已提取在线观众总数", "delta": 0}

    def kpi_high_value_count(self) -> Dict[str, Any]:
        cnt = sum(1 for u in self.last_audience if int(u.get("pay_level") or 0) >= 10)
        return {"value": cnt, "hint": "消费等级 Lv.10 以上高净值观众", "delta": 0}

    def kpi_fans_count(self) -> Dict[str, Any]:
        cnt = sum(1 for u in self.last_audience if u.get("fans_club_name"))
        return {"value": cnt, "hint": "已加入粉丝团观众", "delta": 0}

    def kpi_sent_count(self) -> Dict[str, Any]:
        return {"value": self.sent_count, "hint": "累计完成触达与试跑消息", "delta": 0}


Plugin = LiveAudienceMessengerPlugin


def create_plugin(ctx):
    return LiveAudienceMessengerPlugin(ctx)
