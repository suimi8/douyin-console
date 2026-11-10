# -*- coding: utf-8 -*-
"""一键直推守护：等直播伴侣开播 → 自动拉推流页 → ffmpeg 直推大肥鱼 → 下播自动停。

用法（双击 `一键直推.cmd` 等价）：
    python scripts/live_autopush.py

行为：
* 每 2 s 读一次直播伴侣 roomStore；检测到 `status=living` 且地址未过期即起推；
* 推流页窗口（标题「鲸鱼娘推流画面」）不存在时自动用 Edge `--app` 拉起；
* 房间转入 finished/pause 时自动停推；
* 起停一律走控制台 HTTP 接口，状态归属 8848 进程（面板能看到、能手动停）；
* 只在内存持有推流地址，日志全部脱敏。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console import live_push  # noqa: E402

BASE = "http://127.0.0.1:8848"
CAST_URL = BASE + "/#/live/whale-cast"
CAST_TITLE = "鲸鱼娘推流画面"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_ALT = r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
LOG = ROOT / "_work" / "live_autopush.log"
TOKEN_FILE = ROOT / "console" / "data" / "console.token"


def log(msg: str) -> None:
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _token() -> str:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def api(path: str, payload: dict | None = None, timeout: float = 15.0) -> dict:
    """调控制台接口；payload 非 None 时用 POST。"""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method="POST" if data is not None else "GET",
        headers={"X-Console-Token": _token(), "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ensure_cast_window() -> None:
    """推流页窗口不在就拉起来（已存在则不动）。"""
    if live_push.find_window_rect(CAST_TITLE):
        return
    exe = EDGE if os.path.isfile(EDGE) else (EDGE_ALT if os.path.isfile(EDGE_ALT) else "")
    if not exe:
        log("未找到 Edge，无法打开推流页")
        return
    try:
        subprocess.Popen(
            [exe, "--app=%s" % CAST_URL, "--window-size=540,960", "--window-position=0,0",
             "--no-first-run", "--no-default-browser-check"],
            creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
        )
        log("已拉起推流页窗口，等待渲染…")
        time.sleep(8)
    except OSError as exc:
        log("拉起推流页失败: %s" % exc)


def console_ready(timeout: float = 3.0) -> bool:
    """推流页由控制台托管，8848 不通时拉起来的只会是白屏。"""
    try:
        with urllib.request.urlopen(BASE + "/api/health", timeout=timeout):
            return True
    except (urllib.error.URLError, OSError):
        return False


def main() -> int:
    if not console_ready():
        log("控制台未启动（127.0.0.1:8848）：请先运行 python -m console.run，再重试")
        return 2
    log("直推守护启动：等待直播伴侣开播…")
    last_state = ""
    while True:
        try:
            target = live_push.read_push_target()
        except Exception as exc:  # noqa: BLE001
            log("读取推流地址异常: %s" % type(exc).__name__)
            time.sleep(2)
            continue

        state = "%s/%s" % (target.get("status"), target.get("expired"))
        if state != last_state:
            log("房间状态=%s expired=%s 地址=%s"
                % (target.get("status"), target.get("expired"), target.get("masked")))
            last_state = state

        try:
            st = api("/api/live_push/status")
        except Exception as exc:  # noqa: BLE001
            log("控制台接口不可用: %s" % type(exc).__name__)
            time.sleep(2)
            continue

        living = bool(target.get("ok")) and not target.get("expired") and target.get("living")

        if living and not st.get("running"):
            ensure_cast_window()
            try:
                res = api("/api/live_push/start",
                          {"window_title": CAST_TITLE, "fps": 30, "bitrate_kbps": 4000})
            except Exception as exc:  # noqa: BLE001
                log("起推请求失败: %s" % type(exc).__name__)
                time.sleep(3)
                continue
            if res.get("ok"):
                info = res.get("info") or {}
                region = info.get("region") or {}
                log("开始直推：%sx%s fps=%s bitrate=%sk audio=%s"
                    % (region.get("w", 0), region.get("h", 0),
                       info.get("fps"), info.get("bitrate_kbps"), info.get("audio")))
            else:
                log("直推失败：%s" % (res.get("error") or "unknown"))
                time.sleep(3)

        if st.get("running") and not living and target.get("status") in ("finished", "pause", "prepare"):
            try:
                api("/api/live_push/stop", {})
            except Exception as exc:  # noqa: BLE001
                log("停推请求失败: %s" % type(exc).__name__)
            log("房间已下播/暂停，停止推流")

        if st.get("status") == "error" and st.get("error"):
            log("ffmpeg 异常：%s，5 s 后重试" % st.get("error"))
            try:
                api("/api/live_push/stop", {})
            except Exception:  # noqa: BLE001
                pass
            time.sleep(5)

        time.sleep(2)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        try:
            api("/api/live_push/stop", {})
        except Exception:  # noqa: BLE001
            pass
        log("手动退出，已停止推流")