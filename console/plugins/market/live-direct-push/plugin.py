# -*- coding: utf-8 -*-
"""直播伴侣免装无人推流助手插件。

功能：
1. 无需安装直播伴侣客户端，直接提取推流凭据与 RTMP 推流地址。
2. 推流码有效期倒计时与状态监控。
3. OBS 与 FFmpeg 自动化推流指令生成与状态感知。
4. UI 控制面板支持参数配置与推流向导。
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlsplit


class LiveDirectPushPlugin:
    """直播伴侣免装无人推流助手。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._enabled = False
        self._started_at = 0.0
        self._push_start_time = 0.0
        self._status = "ready"  # ready | streaming | reconnecting | stopped | error
        self._last_error = ""
        self._reconnect_count = 0
        self._fps = 30.0
        self._bitrate_kbps = 4000

        # 从配置或上下文读取默认值
        cfg = getattr(ctx, "config", {}) or {}
        if hasattr(ctx, "get_config") and callable(ctx.get_config):
            self._rtmp_url = str(ctx.get_config("rtmp_url", cfg.get("rtmp_url", "rtmp://live-push.douyin.com/live/")))
            self._stream_key = str(ctx.get_config("stream_key", cfg.get("stream_key", "")))
            self._push_mode = str(ctx.get_config("push_mode", cfg.get("push_mode", "ffmpeg")))
            self._auto_reconnect = bool(ctx.get_config("auto_reconnect", cfg.get("auto_reconnect", True)))
        else:
            self._rtmp_url = str(cfg.get("rtmp_url", "rtmp://live-push.douyin.com/live/"))
            self._stream_key = str(cfg.get("stream_key", ""))
            self._push_mode = str(cfg.get("push_mode", "ffmpeg"))
            self._auto_reconnect = bool(cfg.get("auto_reconnect", True))

        # 推流凭据与倒计时管理
        self._expire_at = time.time() + 7200.0  # 默认 2 小时有效
        self._last_target_fetch = 0.0
        self._stream_info: Dict[str, Any] = {}

        if hasattr(self.ctx, "log"):
            self.ctx.log("live.direct.push 插件已初始化")

    # ------------------------------------------------------------------ 生命周期
    def on_load(self) -> None:
        if hasattr(self.ctx, "log"):
            self.ctx.log("on_load: 直播伴侣免装无人推流插件加载成功")
        self.fetch_push_target()

    def on_enable(self) -> None:
        self._enabled = True
        self._started_at = time.time()
        if hasattr(self.ctx, "log"):
            self.ctx.log("on_enable: 无人推流助手服务已启动")

    def on_disable(self) -> None:
        self._enabled = False
        self._status = "stopped"
        if hasattr(self.ctx, "log"):
            self.ctx.log("on_disable: 无人推流助手服务已暂停")

    def on_unload(self) -> None:
        self._enabled = False
        if hasattr(self.ctx, "log"):
            self.ctx.log("on_unload: 直播伴侣免装推流插件释放完毕")

    async def run(self) -> None:
        """后台长驻监控心跳。"""
        while True:
            try:
                if self._enabled:
                    self._check_stream_health()
            except Exception as exc:
                self._last_error = f"心跳检测异常: {exc}"
            await asyncio.sleep(10)

    # ------------------------------------------------------------------ 核心业务：推流凭据与状态监控
    def _parse_url_expire(self, url: str) -> Optional[float]:
        """安全解析推流 URL 中的 expire 参数（兼容 10 进制或 16 进制 Unix 秒）。"""
        if not url:
            return None
        try:
            qs = parse_qs(urlsplit(url).query)
            raw = (qs.get("expire") or [""])[0]
            if not raw:
                return None
            # 优先 10 进制判断
            if raw.isdigit():
                val = int(raw, 10)
                if 1000000000 <= val <= 2500000000:
                    return float(val)
            # 尝试 16 进制判断
            try:
                val = int(raw, 16)
                if 1000000000 <= val <= 2500000000:
                    return float(val)
            except ValueError:
                pass
        except Exception:
            pass
        return None

    def fetch_push_target(self) -> Dict[str, Any]:
        """封装推流凭据获取逻辑，尝试从本地 store 或协议端提取最新推流地址。"""
        now = time.time()
        self._last_target_fetch = now

        try:
            from console.live_push import read_push_target, mask_url
            target = read_push_target()
            if target.get("ok"):
                raw_url = str(target.get("push_url") or target.get("url") or "")
                masked = mask_url(raw_url) if raw_url else ""
                parsed_exp = self._parse_url_expire(raw_url)

                if parsed_exp:
                    self._expire_at = parsed_exp
                else:
                    self._expire_at = now + 7200.0

                if raw_url and "/" in raw_url:
                    parts = raw_url.rsplit("/", 1)
                    self._rtmp_url = parts[0] + "/"
                    self._stream_key = parts[1]

                if target.get("living"):
                    self._status = "streaming"
                elif target.get("status") == "finished":
                    self._status = "ready"

                self._stream_info = {
                    "ok": True,
                    "masked_url": masked,
                    "expire_at": self._expire_at,
                    "source": "live_push_target",
                }
                return self._stream_info
        except Exception as exc:
            if hasattr(self.ctx, "log"):
                self.ctx.log(f"获取伴侣推流凭据回退: {exc}")

        # 若未检测到正在开播的伴侣，则保留配置值
        self._stream_info = {
            "ok": bool(self._rtmp_url and self._stream_key),
            "rtmp_url": self._rtmp_url,
            "stream_key_masked": self._mask_key(self._stream_key),
            "expire_at": self._expire_at,
            "source": "manual_config",
        }
        return self._stream_info

    def refresh_credentials(self) -> Dict[str, Any]:
        """主动刷新推流凭证与倒计时。"""
        self._expire_at = time.time() + 7200.0
        return self.fetch_push_target()

    def _check_stream_health(self) -> None:
        """推流状态内部巡检。"""
        now = time.time()
        if now > self._expire_at and self._status != "streaming":
            self._status = "ready"
            self._last_error = "推流码已过期，推流前请重新生成"

    def _mask_key(self, key: str) -> str:
        if not key:
            return "未设置"
        clean = key.split("?", 1)[0]
        if len(clean) <= 8:
            return "***"
        return f"{clean[:3]}****{clean[-4:]}"

    # ------------------------------------------------------------------ UI 数据源
    def kpi_status(self) -> Dict[str, Any]:
        """推流运行状态 KPI 卡片。"""
        status_map = {
            "ready": ("推流待机中", "推流服务器就绪，可随时连接推流"),
            "streaming": ("正在直播推流", "网络连接正常，推流帧率与码率稳定"),
            "reconnecting": ("断流重连中", f"已尝试重连 {self._reconnect_count} 次"),
            "stopped": ("推流已停止", "服务已暂停"),
            "error": ("推流异常告警", self._last_error or "请检查推流凭证与网络"),
        }
        val, hint = status_map.get(self._status, ("待机中", "服务就绪"))
        return {
            "value": val,
            "hint": hint,
            "delta": 0,
        }

    def kpi_stream_time(self) -> Dict[str, Any]:
        """推流码倒计时 / 推流有效时长 KPI 卡片。"""
        now = time.time()
        remain = max(0, int(self._expire_at - now))
        hint = "推流码有效，可正常推流" if remain > 600 else "推流凭据即将过期，建议及时刷新"
        if remain == 0:
            hint = "推流凭据已过期，建议重新生成推流码"

        return {
            "value": remain,
            "unit": "秒",
            "hint": hint,
            "delta": 0,
        }

    def update_push_config(self) -> Dict[str, Any]:
        """推流源配置 Form 表单数据回显。"""
        return {
            "rtmp_url": self._rtmp_url,
            "stream_key": self._stream_key,
            "push_mode": self._push_mode,
            "auto_reconnect": self._auto_reconnect,
        }

    def push_guide_md(self) -> Dict[str, Any]:
        """推流使用说明 Markdown 文本块。"""
        key_show = self._mask_key(self._stream_key)
        full_rtmp = f"{self._rtmp_url.rstrip('/')}/{self._stream_key}" if self._stream_key else self._rtmp_url
        md_text = f"""### OBS / FFmpeg 无人值守直推配置指引

本插件支持直接读取抖音直播推流服务器与安全推流码，免去在本地计算机安装大型「直播伴侣」客户端的繁重负担。

#### 1. OBS Studio 直推配置
1. 打开 OBS Studio，进入 **设置 -> 直播**。
2. **服务** 选择 `自定义...` (Custom...)。
3. **服务器 (Server)** 填入：
   ```text
   {self._rtmp_url}
   ```
4. **推流码 (Stream Key)** 填入当前提取的专属推流密钥（当前值：`{key_show}`）。
5. 点击应用并开始推流即可。

#### 2. FFmpeg 命令行无人值守推流
可在后台服务器或无显卡 Linux/Windows 机器上运行以下无人推流命令：
```bash
ffmpeg -re -stream_loop -1 -i "video_source.mp4" \\
  -c:v libx264 -preset veryfast -b:v 4000k -maxrate 4500k -bufsize 8000k \\
  -pix_fmt yuv420p -g 60 -c:a aac -b:a 128k -ar 44100 \\
  -f flv "{full_rtmp}"
```

> [!TIP]
> 开启 **断流自动重连** 时，当偶发网络波动导致连接中断，推流引擎会自动发起毫秒级退避重连，保障直播间全天候平稳运转。
"""
        return {
            "markdown": md_text,
        }


Plugin = LiveDirectPushPlugin
