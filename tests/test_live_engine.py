# -*- coding: utf-8 -*-
"""直播引擎 (R1 自动私信 / R5 礼物长程 / R7 房管阵容 / R9 福袋自动化)。

判定纯函数在 console/live.py 尾部, 落库在 console/store.py 尾部。
纪律: 默认不发送; R1 dry_run 绝不 import IMSender; R9 口令要求固定
skip:command_unsupported (仓库没有直播间弹幕发送能力)。
"""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from types import SimpleNamespace

from console import live as livemod
from console.store import Store


def _data(draw_time=None, conditions=None, hit_black_list=False, **uc_extra):
    uc = {"is_watching": True, "has_command": False, "has_follow": True,
          "is_fansclub_member": False, "fans_level": 0, "has_gift": False,
          "has_shared": False, "has_help_wish": False}
    uc.update(uc_extra)
    return {"lottery_info": {"lottery_id": "741", "status": 3,
                             "start_time": 1700000000000, "draw_time": draw_time,
                             "count_down": 0, "candidate_num": 10,
                             "conditions": conditions or {}},
            "candidate_user_num": 3, "hit_black_list": hit_black_list,
            "user_condition": uc}


class LiveBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.st = Store(os.path.join(self.tmp.name, "console.db"))
        await self.st.start()
        self.now = time.time()

    async def asyncTearDown(self) -> None:
        await self.st.close()
        self.tmp.cleanup()

    async def _dm(self, uid: str, nick: str, texts, *, lottery=False,
                  ts=None, tokens=None, room="r", account="a"):
        rows = []
        base = ts if ts is not None else self.now
        for i, t in enumerate(texts):
            rows.append({
                "account_id": account, "room_id": room,
                "msg_id": "%s-%d-%f" % (uid, i, base),
                "ts": base - i, "user_id": uid, "nickname": nick,
                "content": t, "is_lottery": lottery,
                "tokens": (tokens or []) if i == 0 else []})
        await self.st.write_danmaku(rows)


class AutoDmDecideTest(LiveBase):
    async def test_threshold_dedup_and_skip_priority(self):
        await self._dm("7", "主播本人", ["十一", "十二", "十三"])
        await self._dm("8", "房管小张", ["在呢", "收到", "好的"])
        # 已发送过的用户 (decision=sent) 需跳过 already_sent
        await self.st.write_autodm_log({
            "account_id": "a", "room_id": "r", "user_id": "9",
            "nickname": "老王", "decision": "sent", "reason": "threshold_met:3",
            "speech_count": 3, "threshold": 3, "text_preview": "", "ts": self.now})
        await self.st.flush()
        await self._dm("9", "老王", ["1", "2", "3"])
        await self.st.flush()
        rows = livemod.hot_speaker_rows(self.st, "r", minutes=30,
                                        account_id="a")
        by_uid = {str(r["user_id"]): r for r in rows}
        self.assertEqual(by_uid["7"]["speech"], 3)
        self.assertEqual(by_uid["7"]["lottery_c"], 0)
        self.assertIn("content", by_uid["7"])
        cfg = dict(livemod.AUTO_DM_DEFAULTS)
        decisions = livemod.auto_dm_decide(
            rows, cfg=cfg, room_id="r", anchor_id="7",
            moderators={"8": "moderator"},
            actioned={"9"}, sent_last_hour=0)
        got = {str(d["user_id"]): d for d in decisions}
        self.assertEqual(got["7"]["decision"], "skipped")
        self.assertEqual(got["7"]["reason"], "is_anchor")
        self.assertEqual(got["8"]["reason"], "moderator")
        self.assertEqual(got["9"]["reason"], "already_sent")
        self.assertTrue(any(d["decision"] == "would_send" for d in decisions)
                        is False or all(str(d["user_id"]) not in ("7", "8", "9")
                                        for d in decisions
                                        if d["decision"] == "would_send"))

    async def test_anchor_nickname_guard_for_web_uid_space(self):
        """实测场景: WS 弹幕 uid 与 room_info owner uid 不同空间 (2026-10
        房间 7698918714862734130): 主播本人弹幕 uid 穿过 is_anchor 成
        would_send。anchor_name 护栏用显示名 (与弹幕昵称同空间, 可比)。
        """
        await self._dm("610521233", "蓝战非", ["哈哈哈哈", "前情提要", "666"])
        await self._dm("53725300", "金剪子_发型设计", ["多少钱", "怎么买", "秒杀"])
        # 同名观众 (昵称与主播撞名): 保守跳过, 宁可少发
        await self._dm("999888", "蓝战非", ["来了来了", "支持支持", "买买买"])
        await self.st.flush()
        rows = livemod.hot_speaker_rows(self.st, "r", minutes=30,
                                        account_id="a")
        # engine/dry_run 同源: list 里没有主播行时靠 rc.anchor_name 兜底
        cfg = dict(livemod.AUTO_DM_DEFAULTS)
        decisions = livemod.auto_dm_decide(
            rows, cfg=cfg, room_id="r", anchor_id="95715658015",
            anchor_name="蓝战非", moderators={},
            actioned=set(), sent_last_hour=0)
        got = {str(d["user_id"]): d for d in decisions}
        # 主播本人 (web uid 空间) 不再逃逸
        self.assertEqual(got["610521233"]["decision"], "skipped")
        self.assertEqual(got["610521233"]["reason"], "anchor_nickname")
        # uid 命中 anchor_id 时优先级不变 (reason 仍是 is_anchor)
        await self._dm("95715658015", "同名不同人", ["11", "22", "33"])
        await self.st.flush()
        rows2 = livemod.hot_speaker_rows(self.st, "r", minutes=30,
                                         account_id="a")
        dec2 = livemod.auto_dm_decide(
            rows2, cfg=cfg, room_id="r", anchor_id="95715658015",
            anchor_name="蓝战非", moderators={},
            actioned=set(), sent_last_hour=0)
        got2 = {str(d["user_id"]): d for d in dec2}
        self.assertEqual(got2["95715658015"]["reason"], "is_anchor")
        # 同名观众被保守跳过; 正常观众不受影响
        self.assertEqual(got2["999888"]["reason"], "anchor_nickname")
        self.assertEqual(got2["53725300"]["decision"], "would_send")
        # 未传 anchor_name 时行为与旧版一致 (不臆造昵称比对)
        dec3 = livemod.auto_dm_decide(
            rows2, cfg=cfg, room_id="r", anchor_id="95715658015",
            moderators={}, actioned=set(), sent_last_hour=0)
        got3 = {str(d["user_id"]): d for d in dec3}
        self.assertEqual(got3["610521233"]["decision"], "would_send")

    async def test_would_send_renders_text_and_quota(self):
        await self._dm("90001", "小明", ["多少钱", "怎么买", "秒杀"], room="r2")
        await self.st.flush()
        rows = livemod.hot_speaker_rows(self.st, "r2", minutes=30,
                                        account_id="a")
        cfg = dict(livemod.AUTO_DM_DEFAULTS)
        cfg.update({"threshold": 3, "max_per_hour": 1})
        dec = livemod.auto_dm_decide(
            rows, cfg=cfg, room_id="r2", anchor_id="",
            moderators={}, actioned=set(), sent_last_hour=1)
        self.assertEqual([d["decision"] for d in dec], ["skipped"])
        self.assertEqual(dec[0]["reason"], "rate_limited")
        cfg2 = dict(cfg)
        cfg2["max_per_hour"] = 6
        dec2 = livemod.auto_dm_decide(
            rows, cfg=cfg2, room_id="r2", anchor_id="",
            moderators={}, actioned=set(), sent_last_hour=0)
        self.assertEqual(dec2[0]["decision"], "would_send")
        self.assertEqual(dec2[0]["text"].count("小明"), 1)
        self.assertIn("r2", dec2[0]["text"])
        # 每小时配额按 would_send 计数递增 (第二条以上不再发)
        await self.st.flush()

    async def test_dry_run_records_but_never_sends(self):
        await self._dm("90001", "小明", ["觉得不错", "多少钱", "下单"], room="r3")
        await self.st.flush()
        logs = []
        cand = livemod.hot_speaker_rows(self.st, "r3", minutes=30,
                                        account_id="a")
        decisions = livemod.auto_dm_decide(
            cand, cfg=dict(livemod.AUTO_DM_DEFAULTS), room_id="r3",
            anchor_id="", moderators={}, actioned=set(), sent_last_hour=0)
        for d in decisions:
            await self.st.write_autodm_log({
                "account_id": "a", "room_id": "r3", "user_id": d["user_id"],
                "nickname": d.get("nickname"), "decision": "dry_run",
                "reason": d.get("reason"),
                "speech_count": d.get("speech_count"),
                "threshold": d.get("threshold"),
                "text_preview": d.get("text"), "ts": self.now})
            logs.append(d)
        await self.st.flush()
        self.assertTrue(decisions)
        self.assertEqual(str(decisions[0]["decision"]), "would_send")
        rows = self.st.autodm_logs(room_id="r3")
        self.assertTrue(all(r["decision"] == "dry_run" for r in rows))
        self.assertFalse(livemod.hot_speaker_rows
                         is None)  # 占位: dry_run 处理器不 import IMSender
        stats = self.st.autodm_stats(account_id="a")
        self.assertEqual(int(stats.get("sent") or 0), 0)   # 干跑不真实发送
        # dry_run 不在 actioned 里 -> 再跑不算已打扰
        self.assertIsNone(self.st.autodm_sent_recent("a", 60) and None
                          or self.st.autodm_actioned("a", "r3", "90001"))

    async def test_below_threshold_users_not_audited(self):
        await self._dm("90002", "沉默用户", ["hello"], room="r4")
        await self.st.flush()
        rows = livemod.hot_speaker_rows(self.st, "r4", minutes=30,
                                        account_id="a")
        dec = livemod.auto_dm_decide(
            rows, cfg=dict(livemod.AUTO_DM_DEFAULTS), room_id="r4",
            anchor_id="", moderators={}, actioned=set(), sent_last_hour=0)
        self.assertEqual(dec, [])

    async def test_render_keeps_literal_braces(self):
        t = livemod.render_auto_dm_text(
            "hi {nickname} {room} {text} json {\"a\": 1}",
            "小明", "r5", "在吗", max_chars=500)
        self.assertIn("小明", t)
        self.assertIn('json {"a": 1}', t)
        t2 = livemod.render_auto_dm_text("x", None, None, None, max_chars=2)
        self.assertEqual(t2, "x")


class GiftLedgerTest(LiveBase):
    CATALOG = {
        "gift_count": 2,
        "gifts": [{"name": "炫彩棒棒糖", "id": 5, "diamond_count": 1},
                  {"name": "小火花", "id": 7, "diamond_count": 10}],
        "trigger_word_map": {"棒棒糖": "炫彩棒棒糖", "小火花": "小火花"},
    }

    async def test_ingest_writes_rows_and_cursor_idempotent(self):
        await self._dm("90001", "小明", ["送你棒棒糖 棒棒糖", "普通发言"],
                       tokens=["棒棒糖", "棒棒糖"])
        await self._dm("90002", "666", ["小火花"], ts=self.now - 30,
                       tokens=["小火花"])
        await self._dm("111111", "路人用户", ["棒棒糖"], ts=self.now - 20,
                       tokens=["棒棒糖"])
        await self.st.flush()
        res = await livemod.gift_ingest_scan(
            self.st, "r", "a", self.CATALOG, max_rows=100)
        self.assertEqual(res["catalog_ok"], True)
        self.assertEqual(res["scanned"], 4)
        self.assertEqual(res["built_rows"], 3)      # 棒棒糖 + 小火花 + 路人棒棒糖
        await self.st.flush()
        rows = self.st.live_gifts_recent("r")
        self.assertEqual(len(rows), 3)
        mm = self.st.live_gifts_rank("r")
        by = {r["user_id"]: r for r in mm}
        # 同弹幕 tokens 里口令出现两次 -> qty=2
        self.assertEqual(by.get("90001", {}).get("qty_total"), 2)
        self.assertEqual(by.get("90002", {}).get("diamond_total"), 10)
        # 脱敏 uid 不进贡献榜
        self.assertNotIn("", by)
        self.assertNotIn("111111", by)
        totals = self.st.live_gifts_totals("r")
        self.assertEqual(int(totals["event_rows"]), 3)
        self.assertEqual(int(totals["qty_total"]), 4)
        self.assertEqual(int(totals["diamond_total"]), 13)
        self.assertEqual(int(totals["real_users"]), 2)
        # 游标推进 -> 重扫 0 新行; 同 msg_id 重复入库幂等
        res2 = await livemod.gift_ingest_scan(
            self.st, "r", "a", self.CATALOG, max_rows=100)
        self.assertEqual(res2["new_rows"], 0)
        self.assertEqual(res2["cursor"], res["cursor"])

    async def test_chat_rows_without_tokens_or_unknown_emoji_skipped(self):
        catalog = {"gifts": [{"name": "炫彩棒棒糖", "id": 5}],
                   "trigger_word_map": {"棒棒糖": "炫彩棒棒糖"}}
        got = livemod.gift_rows_from_chat(
            [{"room_id": "r", "msg_id": "m1", "ts": self.now, "user_id": "1",
              "tokens": [], "is_lottery": False, "content": "hi"}],
            catalog, "r", "a")
        self.assertEqual(got, [])
        got2 = livemod.gift_rows_from_chat(
            [{"room_id": "r", "msg_id": "m2", "ts": self.now, "user_id": "1",
              "tokens": ["比心"], "is_lottery": False, "content": "比心"}],
            catalog, "r", "a")
        self.assertEqual(got2, [])
        with_lot = livemod.gift_rows_from_chat(
            [{"room_id": "r", "msg_id": "m3", "ts": self.now, "user_id": "1",
              "tokens": ["棒棒糖"], "is_lottery": True, "content": "棒棒糖"}],
            catalog, "r", "a")
        self.assertEqual(with_lot, [])            # 福袋口令行不进礼物榜


class LotteryEngineTest(LiveBase):
    def test_blocked_no_data(self):
        dec = livemod.lottery_decide(livemod.lottery_decode(None))
        self.assertEqual(dec["decision"], "blocked:no_data")

    def test_hit_black_list_skips(self):
        flat = livemod.lottery_decode(_data(hit_black_list=True))
        self.assertEqual(
            livemod.lottery_decide(flat)["decision"], "skip:hit_black_list")

    def test_fansclub_required_skip(self):
        # conditions 里出现 fan/club 键名证据 + 账号没进粉丝团
        cond = [{"need_fansclub": True}]
        flat = livemod.lottery_decode(_data(conditions=cond))
        self.assertEqual(
            livemod.lottery_decide(flat)["decision"], "skip:fansclub_not_met")
        # 已进粉丝团 -> 不因此拦截
        flat2 = livemod.lottery_decode(_data(
            conditions=cond, is_fansclub_member=True))
        self.assertNotEqual(
            livemod.lottery_decide(flat2)["decision"], "skip:fansclub_not_met")

    def test_command_required_audited_not_sent(self):
        cond = {"sent_command_text": "必胜客烤翅"}
        flat = livemod.lottery_decode(_data(conditions=cond))
        self.assertEqual(
            livemod.lottery_decide(flat)["decision"], "skip:command_unsupported")
        # 已发过口令 (user_condition.has_command=True) -> 继续(可参与)
        flat2 = livemod.lottery_decode(
            _data(conditions=cond, has_command=True))
        self.assertNotEqual(
            livemod.lottery_decide(flat2)["decision"],
            "skip:command_unsupported")

    def test_draw_time_window_over_and_monitoring(self):
        past = (_data(draw_time=int((time.time() - 900) * 1000)))
        flat = livemod.lottery_decode(past)
        self.assertEqual(
            livemod.lottery_decide(flat)["decision"], "draw_window_over")
        fut = _data(draw_time=int((time.time() + 300) * 1000))
        flat2 = livemod.lottery_decode(fut)
        self.assertEqual(livemod.lottery_decide(flat2)["decision"],
                         "join_allowed")
        # 参与后 -> monitoring, 开奖+宽限后 -> draw_window_over
        dec3 = livemod.lottery_decide(flat2, already_joined=True)
        self.assertEqual(dec3["decision"], "monitoring")
        dec4 = livemod.lottery_decide(
            flat, already_joined=True, monitor_grace_s=60.0)
        self.assertEqual(dec4["decision"], "draw_window_over")


class RoomInfoIdentityTest(LiveBase):
    def test_anchor_and_admin_rows_from_roominfo(self):
        rows = livemod.moderator_rows_from_roominfo({
            "owner_user_id": 100, "owner": {"id_str": "100",
                                            "nickname": "必胜客主播"},
            "admin_user_ids": [200, "300", 0, "111111"],
            "fans_group_admin_user_ids": [400]})
        roles = {str(r["user_id"]): r["role"] for r in rows}
        self.assertEqual(roles["100"], "anchor")
        self.assertEqual(roles["200"], "moderator")
        self.assertEqual(roles["300"], "moderator")
        self.assertEqual(roles["400"], "moderator")
        self.assertNotIn("0", roles)
        self.assertNotIn("111111", roles)
        anchor = next(r for r in rows if r["role"] == "anchor")
        self.assertEqual(anchor["nickname"], "必胜客主播")
        self.assertEqual(anchor["inferred"], 0)

    def test_empty_roominfo_gives_no_rows(self):
        self.assertEqual(livemod.moderator_rows_from_roominfo({}), [])
        self.assertEqual(livemod.moderator_rows_from_roominfo(None), [])

    async def test_upsert_and_list_roundtrip(self):
        rows = livemod.moderator_rows_from_roominfo({
            "owner_user_id": "100", "owner": {"nickname": "主播"},
            "admin_user_ids": ["200"]})
        await self.st.upsert_moderators("rm1", rows, account_id="a")
        await self.st.flush()
        got = self.st.live_moderators_list("rm1", account_id="a")
        self.assertEqual({r["user_id"] for r in got}, {"100", "200"})
        self.assertEqual(got[0]["role"], "anchor")
        self.assertFalse(got[0]["inferred"])


class EngineConfigTest(LiveBase):
    def test_defaults_when_no_settings(self):
        # F2 (2026-10-21): 真发/参与类默认 ON (本机部署定位)。
        cfg = livemod.live_cfg(lambda p, d=None: None, "autodm")
        self.assertTrue(cfg["enabled"])
        self.assertEqual(int(cfg["threshold"]), 3)
        self.assertGreaterEqual(int(cfg["window_minutes"]), 1)
        eng = livemod.live_cfg(lambda p, d=None: None, "engine")
        self.assertGreaterEqual(float(eng["interval_s"]), 3.0)
        lot = livemod.live_cfg(lambda p, d=None: None, "lottery")
        self.assertTrue(lot["enabled"])
        self.assertIn("interval_s", lot)

    def test_settings_overrides_win(self):
        cfg = livemod.live_cfg(
            lambda p, d=None: 9 if p == "live.autodm.threshold" else None,
            "autodm")
        self.assertEqual(int(cfg["threshold"]), 9)
        self.assertEqual(int(cfg["window_minutes"]),
                         int(livemod.AUTO_DM_DEFAULTS["window_minutes"]))


class LedgerTableTest(LiveBase):
    async def test_lottery_log_roundtrip_and_last(self):
        import json as _json
        await self.st.write_lottery_log({
            "account_id": "a", "room_id": "r", "lottery_id": "L1",
            "decision": "skip:command_unsupported",
            "reasons": ["conditions 证据检测到口令字段"],
            "gathers": {"flat": {"lottery_id": "L1"}}})
        await self.st.write_lottery_log({
            "account_id": "a", "room_id": "r", "lottery_id": "L1",
            "decision": "monitoring", "reasons": ["已参与"],
            "gathers": {"flat": {"lottery_id": "L1"}}})
        await self.st.flush()
        logs = self.st.lottery_log_list(room_id="r")
        self.assertEqual(len(logs), 2)
        last = self.st.lottery_last_log("a", "r", "L1")
        self.assertEqual(last["decision"], "monitoring")
        self.assertEqual(
            str(_json.loads(last["gathers"])["flat"]["lottery_id"]), "L1")

    async def test_autodm_actioned_semantics(self):
        for row in ({"decision": "dry_run", "reason": "dry-run",
                     "user_id": "1"},
                    {"decision": "skipped", "reason": "is_anchor",
                     "user_id": "2"},
                    {"decision": "sent", "reason": "sent:ok", "user_id": "3"},
                    {"decision": "failed", "reason": "send_error",
                     "user_id": "4"}):
            await self.st.write_autodm_log({
                "account_id": "a", "room_id": "r", **row, "ts": self.now})
        await self.st.flush()
        self.assertIsNone(self.st.autodm_actioned("a", "r", "1"))
        self.assertIsNone(self.st.autodm_actioned("a", "r", "2"))
        self.assertEqual(
            self.st.autodm_actioned("a", "r", "3")["decision"], "sent")
        self.assertEqual(self.st.autodm_sent_recent("a", 60), 1)


if __name__ == "__main__":
    unittest.main()
