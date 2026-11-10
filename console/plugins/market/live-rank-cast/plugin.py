# -*- coding: utf-8 -*-
"""直播间人气榜投屏与语音 TTS 播报插件。

功能：
1. 实时监听直播间人气榜 (`room.rank`)、房间样本 (`room.sample`)、榜单异动 (`rank.changed`)。
2. 礼物大额打赏过滤与榜一大哥自动捕获。
3. 榜单前十语音 TTS 播报合成指令自动编排。
4. UI 看板提供榜首卡片、热度统计、实时榜单表格与 OBS 投屏指引。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional


class LiveRankCastPlugin:
    """直播间人气榜投屏与语音 TTS 播报服务。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._enabled = False
        self._started_at = 0.0

        # 从配置读取参数
        cfg = getattr(ctx, "config", {}) or {}
        if hasattr(ctx, "get_config") and callable(ctx.get_config):
            self._tts_enabled = bool(ctx.get_config("tts_enabled", cfg.get("tts_enabled", True)))
            self._thank_gift_threshold = int(ctx.get_config("thank_gift_threshold", cfg.get("thank_gift_threshold", 100)))
            self._overlay_theme = str(ctx.get_config("overlay_theme", cfg.get("overlay_theme", "dark")))
        else:
            self._tts_enabled = bool(cfg.get("tts_enabled", True))
            self._thank_gift_threshold = int(cfg.get("thank_gift_threshold", 100))
            self._overlay_theme = str(cfg.get("overlay_theme", "dark"))

        # 榜单状态机
        self._active_room_id = ""
        self._room_title = ""
        self._top_speaker = "暂无榜首"
        self._top_speaker_diamond = 0
        self._total_hot = 0
        self._rank_rows: List[Dict[str, Any]] = []
        self._tts_queue: List[Dict[str, Any]] = []
        self._last_tts_time = 0.0
        self._last_tts_text = ""

        # 生成默认展示样本，防止面板初次开启时空白
        self._init_mock_ranks()

        if hasattr(self.ctx, "log"):
            self.ctx.log("live.rank.cast 插件初始化完成")

    def _init_mock_ranks(self) -> None:
        """初始化基础排版，供无推流信号时回显。"""
        self._top_speaker = "热心大哥_888"
        self._top_speaker_diamond = 52000
        self._total_hot = 128900
        self._rank_rows = [
            {"rank": 1, "nickname": "热心大哥_888", "diamond": 52000, "pay_level": 32, "fans_level": 12},
            {"rank": 2, "nickname": "晴空万里", "diamond": 28000, "pay_level": 25, "fans_level": 9},
            {"rank": 3, "nickname": "微风徐来", "diamond": 16500, "pay_level": 18, "fans_level": 7},
            {"rank": 4, "nickname": "小星星_Official", "diamond": 9800, "pay_level": 15, "fans_level": 6},
            {"rank": 5, "nickname": "快乐星球", "diamond": 6600, "pay_level": 12, "fans_level": 5},
            {"rank": 6, "nickname": "追梦少年", "diamond": 5200, "pay_level": 10, "fans_level": 4},
            {"rank": 7, "nickname": "阳光灿烂", "diamond": 4100, "pay_level": 8, "fans_level": 3},
            {"rank": 8, "nickname": "深海潜水员", "diamond": 3300, "pay_level": 6, "fans_level": 2},
            {"rank": 9, "nickname": "极速风行", "diamond": 2100, "pay_level": 5, "fans_level": 2},
            {"rank": 10, "nickname": "幸运锦鲤", "diamond": 1300, "pay_level": 3, "fans_level": 1},
        ]

    # ------------------------------------------------------------------ 生命周期
    def on_load(self) -> None:
        if hasattr(self.ctx, "log"):
            self.ctx.log("on_load: 人气榜投屏与 TTS 播报插件已装载")

    def on_enable(self) -> None:
        self._enabled = True
        self._started_at = time.time()
        if hasattr(self.ctx, "log"):
            self.ctx.log("on_enable: 人气榜投屏与 TTS 播报已开启")

    def on_disable(self) -> None:
        self._enabled = False
        if hasattr(self.ctx, "log"):
            self.ctx.log("on_disable: 人气榜投屏服务已停止")

    def on_unload(self) -> None:
        self._enabled = False
        if hasattr(self.ctx, "log"):
            self.ctx.log("on_unload: 人气榜投屏插件已卸载")

    async def run(self) -> None:
        """后台轮询消费 TTS 播报队列。"""
        while True:
            try:
                if self._enabled and self._tts_enabled and self._tts_queue:
                    now = time.time()
                    if now - self._last_tts_time >= 8.0:
                        cmd = self._tts_queue.pop(0)
                        self._dispatch_tts(cmd)
            except Exception as exc:
                if hasattr(self.ctx, "log"):
                    self.ctx.log(f"TTS 消费循环异常: {exc}")
            await asyncio.sleep(2)

    # ------------------------------------------------------------------ 事件监听
    def on_room_rank(self, ev: Any) -> None:
        """监听观众榜/贡献榜快照事件。"""
        users = ev.get("users") if hasattr(ev, "get") else (ev.payload.get("users") if hasattr(ev, "payload") else [])
        if not users or not isinstance(users, list):
            return

        rid = str(ev.get("room_id") or "")
        if rid:
            self._active_room_id = rid

        new_rows: List[Dict[str, Any]] = []
        total_hot = 0

        for i, u in enumerate(users[:10], start=1):
            if not isinstance(u, dict):
                continue
            nick = str(u.get("nickname") or u.get("name") or "神秘观众").strip()
            dm = int(u.get("diamond_total") or u.get("diamond") or u.get("score") or 0)
            pay = int(u.get("pay_level") or u.get("level") or 0)
            fans = int(u.get("fans_level") or 0)
            total_hot += dm

            new_rows.append({
                "rank": i,
                "nickname": nick,
                "diamond": dm,
                "pay_level": pay,
                "fans_level": fans,
            })

        if new_rows:
            old_top = self._top_speaker
            self._rank_rows = new_rows
            self._total_hot = total_hot
            self._top_speaker = new_rows[0]["nickname"]
            self._top_speaker_diamond = new_rows[0]["diamond"]

            # 榜首变更触发特定 TTS 播报
            if old_top != self._top_speaker and self._tts_enabled:
                speech = f"恭喜 {self._top_speaker} 荣登本场榜一大哥，当前贡献 {self._top_speaker_diamond} 音浪！感谢支持！"
                self.generate_tts_command(speech, reason="top_speaker_change")

    def on_room_sample(self, ev: Any) -> None:
        """监听直播间采集采样事件，提取在线与房间标题。"""
        rid = str(ev.get("room_id") or "")
        if rid:
            self._active_room_id = rid
        title = str(ev.get("title") or "")
        if title:
            self._room_title = title

    def on_rank_changed(self, ev: Any) -> None:
        """监听榜单变动事件 (新进/名次上升)。"""
        entered = ev.get("entered") if hasattr(ev, "get") else []
        if isinstance(entered, list) and entered:
            for item in entered:
                if isinstance(item, dict):
                    rank = int(item.get("rank") or 99)
                    nick = str(item.get("nickname") or "神秘观众")
                    if rank <= 3 and self._tts_enabled:
                        speech = f"欢迎 {nick} 强势跻身人气榜前三，位列第 {rank} 名！"
                        self.generate_tts_command(speech, reason="entered_top3")

    # ------------------------------------------------------------------ 核心业务：礼物过滤与 TTS 播报
    def filter_gift(self, diamond: int, user_info: Optional[Dict[str, Any]] = None) -> bool:
        """过滤礼物打赏，仅当大于设定门槛时触发鸣谢。"""
        if diamond < self._thank_gift_threshold:
            return False

        if self._tts_enabled and user_info:
            nick = user_info.get("nickname", "热心观众")
            gname = user_info.get("gift_name", "精美礼物")
            speech = f"感谢 {nick} 送出的大气 {gname}，老板大气！"
            self.generate_tts_command(speech, reason="gift_threshold")
        return True

    def generate_tts_command(self, text: str, reason: str = "rank") -> Dict[str, Any]:
        """生成 TTS 播报语音合成指令。"""
        cmd = {
            "text": text,
            "source": "rank_cast",
            "priority": "high" if reason in ("top_speaker_change", "entered_top3") else "normal",
            "reason": reason,
            "created_at": time.time(),
        }
        self._tts_queue.append(cmd)
        if len(self._tts_queue) > 50:
            self._tts_queue.pop(0)
        return cmd

    def build_speech_text(self, rows: Optional[List[Dict[str, Any]]] = None) -> str:
        """生成全榜前十播报串。"""
        data = rows if rows is not None else self._rank_rows
        if not data:
            return "本场暂无人气排行数据。"

        items: List[str] = []
        for r in data[:10]:
            items.append(f"第{r.get('rank')}名：{r.get('nickname')}")
        return "本场人气榜前十分别是：" + "，".join(items) + "。感谢各位老铁的大力支持！"

    def _dispatch_tts(self, cmd: Dict[str, Any]) -> None:
        """尝试投递 TTS 语音合成服务。"""
        self._last_tts_time = time.time()
        self._last_tts_text = cmd.get("text", "")
        # 尝试通过现有 live_rank_cast 服务协同
        try:
            from console.live_rank_cast import _post_tts, DEFAULT_TTS_BASE
            _post_tts(DEFAULT_TTS_BASE, self._last_tts_text)
        except Exception:
            # 外部无 TTS 服务时本地安全记录
            pass

    # ------------------------------------------------------------------ UI 数据源
    def kpi_top_speaker(self) -> Dict[str, Any]:
        """当前榜一用户卡片。"""
        return {
            "value": self._top_speaker,
            "hint": f"累计贡献 {self._top_speaker_diamond:,} 音浪",
            "delta": 0,
        }

    def kpi_total_hot(self) -> Dict[str, Any]:
        """总贡献热度卡片。"""
        return {
            "value": self._total_hot,
            "hint": "前十累计贡献音浪总计",
            "delta": 0,
        }

    def top_rank_rows(self) -> List[Dict[str, Any]]:
        """人气榜 TOP 10 实时快照表格数据源。"""
        out: List[Dict[str, Any]] = []
        for r in self._rank_rows[:10]:
            pay = r.get("pay_level")
            fans = r.get("fans_level")
            dm = r.get("diamond", 0)
            out.append({
                "rank": f"#{r.get('rank')}",
                "nickname": r.get("nickname") or "神秘观众",
                "diamond_str": f"{dm:,} 钻",
                "pay_level": f"Lv.{pay}" if pay else "—",
                "fans_level": f"Lv.{fans}" if fans else "—",
            })
        return out

    def cast_settings(self) -> Dict[str, Any]:
        """OBS 浏览器源配置与 TTS 播报配置指引。"""
        tts_state = "开启" if self._tts_enabled else "关闭"
        md_text = f"""### 📺 OBS 浏览器源投屏配置与语音 TTS 播报指引

本插件支持将直播间实时人气榜、粉丝贡献榜渲染为高透明、高帧率的专业 OBS 投屏组件。

#### 1. OBS 浏览器源添加步骤
1. 打开 OBS Studio，在「来源」窗口点击 **+号 -> 浏览器**。
2. 命名为 `人气榜投屏`，在 URL 地址栏输入：
   ```text
   http://127.0.0.1:8000/cast/rank?room_id={self._active_room_id or "auto"}&theme={self._overlay_theme}
   ```
3. 设置投屏画布尺寸：
   - **竖屏直播**：宽度 `1080`，高度 `1920`
   - **侧边挂件**：宽度 `480`，高度 `800`
4. 勾选 **通过 OBS 控制音频** 与 **当场景变为活动时刷新浏览器**。

#### 2. 自定义 CSS 美化注入 (可选)
可在 OBS 浏览器源的「自定义 CSS」中粘贴如下半透明暗黑科技风样式：
```css
body {{
  background: transparent !important;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
}}
.rank-item-top1 {{
  background: linear-gradient(90deg, rgba(255, 215, 0, 0.4), transparent);
  border-left: 4px solid #ffd700;
}}
```

#### 3. 语音 TTS 播报联动
- **TTS 语音播报开关**：当前状态为 `{tts_state}`。
- **打赏播报阈值**：当前设定为 `≥ {self._thank_gift_threshold} 钻`。
- **最新播报文稿**：`{self._last_tts_text or "暂无播报记录"}`
"""
        return {
            "markdown": md_text,
        }


Plugin = LiveRankCastPlugin
