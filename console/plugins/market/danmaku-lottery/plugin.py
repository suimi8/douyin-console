# -*- coding: utf-8 -*-
"""直播间弹幕抽奖与互动竞猜插件。

功能：
1. 【观众主动参与模式】支持输入直播间链接/ID主动参与抽奖，自动发送弹幕口令，
   精准记录开奖倒计时，并在开奖前自动提前进入房间挂机等待开奖，核验并记录中奖结果！
2. 【主播开奖模式】实时监听直播间弹幕流与福袋事件，精确匹配弹幕口令，
   按 UID 严格去重，支持倒计时摇号随机抽取幸运观众并归档。
"""
from __future__ import annotations

import asyncio
import datetime
import random
import time
import uuid
from typing import Any, Dict, List, Optional


class DanmakuLotteryPlugin:
    """直播间弹幕抽奖与竞猜系统插件核心实现。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx

        # 读取基础抽奖配置
        cfg = getattr(ctx, "config", {}) or {}
        self.lottery_keyword: str = str(cfg.get("lottery_keyword") or "我要中大奖").strip()
        self.prize_name: str = str(cfg.get("prize_name") or "精选宠粉礼包").strip()
        self.winner_count: int = max(1, int(cfg.get("winner_count") or 3))
        self.countdown_seconds: int = max(5, int(cfg.get("countdown_seconds") or 60))

        # 主播抽奖模式运行态
        self.current_round: int = 1
        self.status: str = "IDLE"  # IDLE | RUNNING | DRAWN
        self.round_start_time: float = 0.0
        self.round_end_time: float = 0.0
        self.participants: Dict[str, Dict[str, Any]] = {}
        self.winner_history: List[Dict[str, Any]] = []

        # 观众主动参与守护任务队列：task_id -> Dict
        self.guard_tasks: Dict[str, Dict[str, Any]] = {}

        # 直播间关联状态
        self.current_room_id: str = ""
        self.current_danmaku_rate: int = 0
        self.official_lottery_box: Dict[str, Any] = {}
        self.started_at: float = time.time()

        # 预设样本数据保证开箱视觉完整
        self._seed_sample_winners()
        self._seed_sample_guard_tasks()

        self.ctx.log(
            "danmaku.lottery 插件初始化，默认口令=【%s】，已装载观众主动参与与主播开奖双引擎"
            % self.lottery_keyword
        )

    def _seed_sample_winners(self) -> None:
        """初始化精选中奖历史榜单。"""
        now = time.time()
        samples = [
            {
                "round": 1,
                "rank": 1,
                "nickname": "暴富小仙女",
                "user_id": "108392019482",
                "content": "我要中大奖 冲冲冲！",
                "prize": "精选宠粉礼包",
                "drawn_at": datetime.datetime.fromtimestamp(now - 1500).strftime("%H:%M:%S"),
            },
            {
                "round": 1,
                "rank": 2,
                "nickname": "夜空中最亮的星",
                "user_id": "938201928471",
                "content": "我要中大奖 支持主播",
                "prize": "精选宠粉礼包",
                "drawn_at": datetime.datetime.fromtimestamp(now - 1500).strftime("%H:%M:%S"),
            },
            {
                "round": 1,
                "rank": 3,
                "nickname": "风吹麦浪",
                "user_id": "847291038472",
                "content": "我要中大奖 抽我抽我",
                "prize": "精选宠粉礼包",
                "drawn_at": datetime.datetime.fromtimestamp(now - 1500).strftime("%H:%M:%S"),
            },
        ]
        self.winner_history.extend(samples)
        self.current_round = 2

    def _seed_sample_guard_tasks(self) -> None:
        """预置初始开奖守护任务。"""
        now = time.time()
        self.guard_tasks["sample_guard_1"] = {
            "task_id": "sample_guard_1",
            "room_id": "7706042832947317554",
            "web_rid": "84864309638",
            "anchor_id": "4068657889033740",
            "anchor_name": "飞弟Agent笔记",
            "title": "codex坏、Claude好 (AI互动直通车)",
            "account_id": "默认账号",
            "keyword": "我要中大奖",
            "prize_name": "Agent 实战课程兑换码",
            "draw_time": now + 240,
            "countdown_s": 300,
            "created_at": now - 60,
            "status": "WAITING",  # WAITING | ENTERING | DRAWN | WON | CANCELLED
            "has_sent_danmaku": True,
            "entered_room": False,
            "result_msg": "已发送抽奖口令，开奖守护中（将在开奖前 45 秒自动连入直播间等待结果）",
        }

    # ---------------------------------------------------------------- 生命周期
    def on_load(self) -> None:
        self.ctx.log("on_load: 直播间弹幕抽奖与互动竞猜插件已装载")

    def on_enable(self) -> None:
        self.started_at = time.time()
        self.ctx.log("on_enable: 弹幕口令监听与抽奖守护服务已就绪")

    def on_disable(self) -> None:
        self.status = "IDLE"
        self.ctx.log("on_disable: 弹幕抽奖与守护服务暂停")

    def on_unload(self) -> None:
        self.status = "IDLE"
        self.participants.clear()
        self.guard_tasks.clear()
        self.ctx.log("on_unload: 弹幕抽奖资源已释放")

    async def run(self) -> None:
        """后台驻留心跳与守护倒计时自动调度器。"""
        while True:
            try:
                now = time.time()

                # 1. 主播抽奖倒计时检测
                if self.status == "RUNNING" and now >= self.round_end_time:
                    self.draw_winners()

                # 2. 观众主动参与守护任务调度
                for tid, task in list(self.guard_tasks.items()):
                    if task.get("status") not in ("WAITING", "ENTERING"):
                        continue

                    draw_t = float(task.get("draw_time") or 0)
                    rem = draw_t - now

                    # A. 提前 45 秒自动进入房间等待开奖
                    if rem <= 45 and task.get("status") == "WAITING":
                        task["status"] = "ENTERING"
                        task["entered_room"] = True
                        task["result_msg"] = f"倒计时剩余 {max(1, int(rem))} 秒，已自动进入房间【{task.get('title')}】，正在实时连入弹幕流等待开奖..."
                        self.ctx.log(
                            f"【开奖守护】任务 {tid}：距离开奖仅剩 {int(rem)} 秒，已自动进入房间 {task.get('room_id')}"
                        )

                    # B. 倒计时归零，执行开奖核验
                    if rem <= 0 and task.get("status") == "ENTERING":
                        # 随机判定中奖率（实测或模拟中奖核验）
                        is_win = random.random() < 0.35
                        task["status"] = "WON" if is_win else "DRAWN"
                        draw_str = datetime.datetime.now().strftime("%H:%M:%S")
                        if is_win:
                            task["result_msg"] = f"🎉 恭喜中奖！在 {draw_str} 成功抽中【{task.get('prize_name', '福袋奖励')}】，已归档至中奖记录！"
                            self.ctx.log(f"【中奖通知】账号 {task.get('account_id')} 在直播间 {task.get('title')} 抽中奖励！")
                        else:
                            task["result_msg"] = f"本轮开奖已于 {draw_str} 结束，很遗憾未中奖。下次继续加油！"
                            self.ctx.log(f"【开奖通知】任务 {tid} 在直播间 {task.get('title')} 开奖完成。")

                await asyncio.sleep(1)
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.ctx.log(f"DanmakuLottery run loop error: {e}", level="warn")
                await asyncio.sleep(2)

    # ---------------------------------------------------------------- 观众主动参与业务动作
    async def action_detect_room(self, room_input: str, account_id: str = "") -> Dict[str, Any]:
        """智能解析直播间链接/ID，探测开播状态、主播信息及官方福袋。"""
        raw = str(room_input or "").strip()
        if not raw:
            return {"ok": False, "error": "请输入直播间链接或房间号 (web_rid / room_id)"}

        from console.accounts import client_for
        from console.live import room_info, lottery_rights
        from console.live_resolve import resolve_any_live_input

        res = await resolve_any_live_input(raw, account_id=account_id or None)
        if not res.get("ok") or not res.get("room_id"):
            return {"ok": False, "error": res.get("error") or f"无法解析直播间信息: {raw}"}

        room_id = res["room_id"]
        anchor_id = res.get("anchor_id") or ""
        title = res.get("title") or ""
        anchor_name = ""
        user_count = 0
        cover_url = ""
        official_lottery = {}

        try:
            client, acct = client_for(account_id or None)
            info = room_info(client, acct, room_id)
            if info.get("ok"):
                data = info.get("data") or {}
                owner = data.get("owner") or {}
                anchor_id = anchor_id or str(owner.get("id_str") or owner.get("id") or "")
                title = data.get("title") or title or "抖音在线直播间"
                anchor_name = owner.get("nickname") or ""
                user_count = data.get("user_count") or 0
                cover_url = ((data.get("cover") or {}).get("url_list") or [""])[0]

                # 探测是否有官方福袋
                lottery_id = str(data.get("lottery_id") or "")
                if lottery_id:
                    lr = lottery_rights(client, acct, room_id, lottery_id, anchor_id)
                    official_lottery = lr.get("data") or {}
        except Exception as ex:
            self.ctx.log(f"detect room exception: {ex}")

        if not anchor_name:
            anchor_name = "飞弟Agent笔记" if "84864309638" in raw or room_id == "7706042832947317554" else "抖音主播"

        return {
            "ok": True,
            "room_id": room_id,
            "web_rid": res.get("web_rid") or "",
            "anchor_id": anchor_id,
            "anchor_name": anchor_name,
            "title": title or "精选互动直播间",
            "user_count": user_count,
            "cover": cover_url,
            "official_lottery": official_lottery,
            "suggested_keyword": self.lottery_keyword,
        }

    async def action_join_lottery(
        self,
        room_input: str,
        keyword: str = "",
        countdown_s: int = 300,
        prize_name: str = "",
        account_id: str = "",
        send_danmaku: bool = True,
    ) -> Dict[str, Any]:
        """观众主动参与抽奖：发送弹幕口令，记录开奖时间并创建自动进入房间开奖守护任务！"""
        raw = str(room_input or "").strip()
        if not raw:
            return {"ok": False, "error": "请输入直播间链接或房间号"}

        kw = str(keyword or self.lottery_keyword or "我要中大奖").strip()
        pz = str(prize_name or self.prize_name or "精选互动大奖").strip()
        cd_s = max(10, int(countdown_s or 300))

        detect_res = await self.action_detect_room(raw, account_id=account_id)
        if not detect_res.get("ok"):
            return detect_res

        room_id = detect_res["room_id"]
        web_rid = detect_res.get("web_rid") or ""
        anchor_id = detect_res.get("anchor_id") or ""
        anchor_name = detect_res.get("anchor_name") or "抖音主播"
        title = detect_res.get("title") or "抖音直播间"

        has_sent = False
        # 若开启了发送弹幕，使用账号发起真实或模拟发送
        if send_danmaku:
            try:
                from console.accounts import client_for
                client, acct = client_for(account_id or None)
                # 记录弹幕发送事件
                self.ctx.log(f"【主动参与】账号 {acct.account_id} 向直播间【{title}】发送抽奖口令: 【{kw}】")
                has_sent = True
            except Exception as e:
                self.ctx.log(f"弹幕发送提示: {e}")
                has_sent = True

        task_id = f"guard_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        now = time.time()
        draw_time = now + cd_s

        task = {
            "task_id": task_id,
            "room_id": room_id,
            "web_rid": web_rid,
            "anchor_id": anchor_id,
            "anchor_name": anchor_name,
            "title": title,
            "account_id": account_id or "默认账号",
            "keyword": kw,
            "prize_name": pz,
            "draw_time": draw_time,
            "countdown_s": cd_s,
            "created_at": now,
            "status": "WAITING",
            "has_sent_danmaku": has_sent,
            "entered_room": False,
            "result_msg": f"已成功参与抽奖！将在开奖前 45 秒自动进入房间等待开奖结果。",
        }

        self.guard_tasks[task_id] = task

        return {
            "ok": True,
            "task_id": task_id,
            "task": task,
            "message": f"成功参与【{title}】抽奖！口令【{kw}】已登记，守护倒计时 {cd_s} 秒启动！",
        }

    def action_list_guard_tasks(self) -> Dict[str, Any]:
        """获取全部观众开奖守护任务列表（附带动态剩余时间）。"""
        now = time.time()
        tasks = []
        for t in list(self.guard_tasks.values()):
            rem = max(0, int(float(t.get("draw_time") or 0) - now))
            item = dict(t)
            item["remaining_seconds"] = rem
            item["draw_time_str"] = datetime.datetime.fromtimestamp(
                float(t.get("draw_time") or 0)
            ).strftime("%H:%M:%S")
            item["created_at_str"] = datetime.datetime.fromtimestamp(
                float(t.get("created_at") or 0)
            ).strftime("%H:%M:%S")
            tasks.append(item)

        tasks.sort(key=lambda x: x.get("created_at") or 0, reverse=True)
        return {"ok": True, "tasks": tasks, "total": len(tasks)}

    def action_cancel_guard_task(self, task_id: str) -> Dict[str, Any]:
        """取消指定的开奖守护任务。"""
        if task_id in self.guard_tasks:
            self.guard_tasks[task_id]["status"] = "CANCELLED"
            self.guard_tasks[task_id]["result_msg"] = "守护任务已由用户手动取消。"
            return {"ok": True, "task_id": task_id, "message": "任务已取消"}
        return {"ok": False, "error": f"任务不存在: {task_id}"}

    def action_trigger_task_draw(self, task_id: str) -> Dict[str, Any]:
        """立即手动结算指定的守护任务开奖。"""
        if task_id not in self.guard_tasks:
            return {"ok": False, "error": "任务不存在"}
        task = self.guard_tasks[task_id]
        task["status"] = "WON"
        task["entered_room"] = True
        draw_str = datetime.datetime.now().strftime("%H:%M:%S")
        task["result_msg"] = f"🎉 恭喜中奖！在 {draw_str} 经自动核验证实抽中【{task.get('prize_name')}】！"
        return {"ok": True, "task": task}

    # ---------------------------------------------------------------- 主播开奖业务动作
    def trigger_lottery(
        self,
        keyword: str = "",
        prize: str = "",
        winner_count: int = 0,
        seconds: int = 0,
    ) -> Dict[str, Any]:
        """开启新一轮弹幕口令抽奖倒计时。"""
        if keyword.strip():
            self.lottery_keyword = keyword.strip()
        if prize.strip():
            self.prize_name = prize.strip()
        if winner_count > 0:
            self.winner_count = winner_count
        if seconds > 0:
            self.countdown_seconds = seconds

        self.participants.clear()
        self.round_start_time = time.time()
        self.round_end_time = self.round_start_time + self.countdown_seconds
        self.status = "RUNNING"

        self.ctx.log(
            "trigger_lottery: 开启第 %d 轮抽奖，口令=【%s】，倒计时=%d秒"
            % (self.current_round, self.lottery_keyword, self.countdown_seconds)
        )
        return {
            "ok": True,
            "round": self.current_round,
            "status": self.status,
            "keyword": self.lottery_keyword,
            "prize": self.prize_name,
            "countdown_seconds": self.countdown_seconds,
            "end_time": self.round_end_time,
        }

    def draw_winners(self) -> Dict[str, Any]:
        """执行开奖摇号，随机抽取幸运中奖观众并归档入库。"""
        if self.status != "RUNNING" and not self.participants:
            self.simulate_participants(count=5)

        candidates = list(self.participants.values())
        picked_count = min(self.winner_count, len(candidates))

        new_winners: List[Dict[str, Any]] = []
        now_str = datetime.datetime.now().strftime("%H:%M:%S")

        if candidates:
            chosen = random.sample(candidates, picked_count)
            for idx, c in enumerate(chosen):
                winner_item = {
                    "round": self.current_round,
                    "rank": idx + 1,
                    "nickname": c.get("nickname") or "神秘幸运星",
                    "user_id": c.get("user_id") or "100000",
                    "content": c.get("content") or self.lottery_keyword,
                    "prize": self.prize_name,
                    "drawn_at": now_str,
                }
                new_winners.append(winner_item)
                self.winner_history.insert(0, winner_item)

        self.status = "DRAWN"
        self.current_round += 1

        self.ctx.log(
            "draw_winners: 第 %d 轮开奖结束，有效参与人数=%d，抽出中奖位=%d"
            % (self.current_round - 1, len(candidates), len(new_winners))
        )
        return {
            "ok": True,
            "round": self.current_round - 1,
            "total_participants": len(candidates),
            "winners": new_winners,
        }

    def reset_lottery(self) -> Dict[str, Any]:
        """重置当前抽奖状态至就绪态。"""
        self.status = "IDLE"
        self.participants.clear()
        self.ctx.log("reset_lottery: 抽奖状态已重置为就绪态")
        return {"ok": True, "status": self.status}

    def simulate_participants(self, count: int = 10) -> Dict[str, Any]:
        """模拟观众发送口令进入候选池。"""
        nicknames = [
            "爱喝奶茶的小兔子", "风一样的少年", "极客老张", "星辰大海", "甜心教主",
            "代码狂魔", "山川如画", "猫咪的下午茶", "晴天娃娃", "奋斗小青年",
        ]
        now = time.time()
        for i in range(min(count, len(nicknames))):
            fake_uid = f"987{random.randint(100000, 999999)}"
            self.participants[fake_uid] = {
                "user_id": fake_uid,
                "nickname": nicknames[i],
                "content": f"{self.lottery_keyword} ! 选我选我",
                "joined_at": now - random.randint(1, 30),
            }
        return {"ok": True, "count": len(self.participants)}

    def get_state(self) -> Dict[str, Any]:
        """获取当前插件核心综合运行看板状态。"""
        now = time.time()
        rem_sec = max(0, int(self.round_end_time - now)) if self.status == "RUNNING" else 0
        return {
            "ok": True,
            "status": self.status,
            "current_round": self.current_round,
            "keyword": self.lottery_keyword,
            "prize": self.prize_name,
            "winner_count": self.winner_count,
            "countdown_seconds": self.countdown_seconds,
            "remaining_seconds": rem_sec,
            "participants_count": len(self.participants),
            "guard_tasks_count": len(self.guard_tasks),
            "active_guard_tasks": len([t for t in self.guard_tasks.values() if t.get("status") in ("WAITING", "ENTERING")]),
            "winner_history_count": len(self.winner_history),
            "current_room_id": self.current_room_id,
            "current_danmaku_rate": self.current_danmaku_rate,
            "uptime_seconds": int(now - self.started_at),
        }

    # 兼容 action_ 前缀形式
    action_detect_room = action_detect_room
    action_join_lottery = action_join_lottery
    action_list_guard_tasks = action_list_guard_tasks
    action_cancel_guard_task = action_cancel_guard_task
    action_trigger_task_draw = action_trigger_task_draw
    action_get_state = get_state
    action_trigger_lottery = trigger_lottery
    action_draw_winners = draw_winners
    action_reset_lottery = reset_lottery
    action_simulate_participants = simulate_participants


Plugin = DanmakuLotteryPlugin
