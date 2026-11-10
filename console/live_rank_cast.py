# -*- coding: utf-8 -*-
"""人气榜播报编排：Top10 文稿生成、大肥鱼 TTS 投递、播完自动回切。

数据由 API 层注入（本模块不碰抖音协议，避免和 ``api.py`` 循环依赖）。
状态机：``idle → showing → idle``；TTS 拒绝或关闭时降级为纯展示。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

DEFAULT_TTS_BASE = "http://127.0.0.1:8017"
DEFAULT_HEADLINE = "本场人气榜前十"
TEXT_LIMIT = 1800
MIN_SHOW_S = 5.0
MAX_SHOW_S = 90.0
SEC_PER_CHAR = 0.22
TRAIL_S = 1.6

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ------------------------------------------------------------------ 纯函数


def normalize_rows(users: List[Dict[str, Any]], limit: int = 10) -> List[Dict[str, Any]]:
    """把 ``audience_ranklist`` 的 users 规整为榜单行（无值不臆造）。"""
    rows: List[Dict[str, Any]] = []
    for i, u in enumerate((users or [])[: max(1, limit)], start=1):
        if not isinstance(u, dict):
            continue
        nickname = str(u.get("nickname") or "").strip() or "神秘观众"
        uid = str(u.get("uid") or u.get("user_id") or "")
        masked = uid in ("", "0", "111111")
        diamond = u.get("diamond_total")
        rows.append({
            "rank": i,
            "nickname": nickname,
            "uid": uid,
            "masked": masked,
            "pay_level": _as_int(u.get("pay_level")),
            "fans_level": _as_int(u.get("fans_level")),
            "gifts": _as_int(u.get("gifts")),
            "diamond": _as_int(diamond),
            "avatar": str(u.get("avatar") or ""),
        })
    return rows


def _as_int(v: Any) -> Optional[int]:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def build_speech(rows: List[Dict[str, Any]], headline: str = DEFAULT_HEADLINE) -> str:
    """生成播报稿；无数据时返回空串（调用方据此不投递 TTS）。"""
    if not rows:
        return ""
    head = (headline or DEFAULT_HEADLINE).rstrip("：:") + "："
    items: List[str] = []
    for r in rows:
        seg = "第%d名，%s" % (int(r.get("rank") or 0), r.get("nickname") or "神秘观众")
        lv = r.get("pay_level")
        if lv and int(r.get("rank") or 99) <= 3:
            seg += "，消费等级%d" % int(lv)
        items.append(seg)
    text = head + "；".join(items) + "。播报完毕。"
    return text[:TEXT_LIMIT]


def estimate_seconds(text: str) -> float:
    if not text:
        return MIN_SHOW_S
    return max(MIN_SHOW_S, min(MAX_SHOW_S, len(text) * SEC_PER_CHAR + TRAIL_S))


# ------------------------------------------------------------------ TTS 客户端


def _post_tts(base: str, text: str, timeout: float = 6.0) -> Dict[str, Any]:
    body = json.dumps({"text": text, "source": "reply", "policy": "cut"},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base.rstrip("/") + "/api/tts", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read(65536).decode("utf-8", "replace")
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {"accepted": False, "reason": "bad_response"}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"accepted": False, "reason": "%s" % type(exc).__name__}


def _tts_queue_len(base: str, timeout: float = 2.0) -> Optional[int]:
    try:
        with _OPENER.open(base.rstrip("/") + "/api/tts/state", timeout=timeout) as resp:
            raw = resp.read(65536).decode("utf-8", "replace")
        obj = json.loads(raw)
        v = obj.get("queue_len")
        return int(v) if v is not None else None
    except (urllib.error.URLError, OSError, ValueError, TypeError):
        return None


# ------------------------------------------------------------------ 服务


class RankCastService:
    """单例：同一时刻只保留一份榜单层。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: List[Dict[str, Any]] = []
        self._headline = DEFAULT_HEADLINE
        self._active = False
        self._started_at = 0.0
        self._ends_at = 0.0
        self._speech = "idle"
        self._reason = ""
        self._error = ""
        self._trigger = ""
        self._job_id = ""
        self._thread: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()

    def start(self, rows: List[Dict[str, Any]], *,
              headline: str = DEFAULT_HEADLINE,
              speak: bool = True,
              tts_base: str = DEFAULT_TTS_BASE,
              trigger: str = "manual",
              show_seconds: Optional[float] = None) -> Dict[str, Any]:
        self.stop()
        text = build_speech(rows, headline)
        est = float(show_seconds) if show_seconds else estimate_seconds(text)
        est = max(MIN_SHOW_S, min(MAX_SHOW_S, est))
        now = time.time()

        with self._lock:
            self._rows = list(rows)
            self._headline = headline or DEFAULT_HEADLINE
            self._active = True
            self._started_at = now
            self._ends_at = now + est
            self._speech = "pending" if (speak and text) else "skipped"
            self._reason = "" if (speak and text) else ("empty" if not text else "speak_off")
            self._error = ""
            self._trigger = trigger
            self._job_id = ""
            self._stop_evt = threading.Event()
            evt = self._stop_evt

        if speak and text:
            res = _post_tts(tts_base, text)
            with self._lock:
                if res.get("accepted"):
                    self._speech = "speaking"
                    self._job_id = str(res.get("job_id") or "")
                else:
                    self._speech = "skipped"
                    self._reason = str(res.get("reason") or "tts_rejected")

        if text and self._speech == "speaking":
            self._thread = threading.Thread(
                target=self._watch_tts, args=(evt, tts_base, est), name="rank-cast-tts",
                daemon=True)
            self._thread.start()
        else:
            self._thread = threading.Thread(
                target=self._sleep_done, args=(evt, est), name="rank-cast-hold",
                daemon=True)
            self._thread.start()

        return self.status()

    def _sleep_done(self, evt: threading.Event, seconds: float) -> None:
        if evt.wait(max(0.1, seconds)):
            return
        self._finish()

    def _watch_tts(self, evt: threading.Event, base: str, est: float) -> None:
        """队列非空就顺延；空且展示时长已到即结束（最多顺延 3 次）。"""
        extensions = 0
        idle_hits = 0
        while not evt.is_set():
            if evt.wait(0.6):
                return
            now = time.time()
            with self._lock:
                ends_at = self._ends_at
            if now < ends_at - 0.5:
                continue
            qlen = _tts_queue_len(base)
            if qlen is None:
                continue
            if qlen > 0 and extensions < 3:
                extensions += 1
                with self._lock:
                    self._ends_at = max(self._ends_at, now + 2.5)
                idle_hits = 0
                continue
            idle_hits = idle_hits + 1 if qlen == 0 else 0
            if idle_hits >= 2:
                self._finish(extensions)
                return
        self._finish()

    def _finish(self, extensions: int = 0) -> None:
        with self._lock:
            if not self._active:
                return
            self._active = False
            self._ends_at = time.time()
            if self._speech == "speaking":
                self._speech = "done"
            if extensions:
                self._reason = self._reason or "extended"

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            was = self._active
            self._active = False
            self._speech = "stopped" if was else self._speech
            self._ends_at = time.time()
            evt = self._stop_evt
        evt.set()
        return {"ok": True, "stopped": was}

    def status(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            total = max(0.001, self._ends_at - self._started_at)
            left = max(0.0, self._ends_at - now)
            return {
                "active": self._active,
                "phase": "showing" if self._active else "idle",
                "headline": self._headline,
                "rows": list(self._rows),
                "started_at": self._started_at,
                "ends_at": self._ends_at,
                "remain_s": round(left, 2),
                "progress": round(min(1.0, max(0.0, 1.0 - left / total)), 3),
                "speech": self._speech,
                "speech_reason": self._reason,
                "job_id": self._job_id,
                "trigger": self._trigger,
                "error": self._error,
            }


_SERVICE: Optional[RankCastService] = None
_SERVICE_LOCK = threading.Lock()


def get_service() -> RankCastService:
    global _SERVICE
    if _SERVICE is None:
        with _SERVICE_LOCK:
            if _SERVICE is None:
                _SERVICE = RankCastService()
    return _SERVICE