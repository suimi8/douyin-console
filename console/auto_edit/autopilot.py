# -*- coding: utf-8 -*-
"""直播无人值守全自动剪辑引擎：录像分段落盘 → 自动价值判断 → AI 识别拆句 → 自动 1080p 成片入库。"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from console import media_library as ml_mod
from console import store as store_mod
from console.ffmpeg_utils import probe_media
from .ai_pipeline import analyze_project_media
from .manager import get_auto_edit_manager

_log = logging.getLogger("console.auto_edit.autopilot")

_HOOK_KEYWORDS = (
    "干货", "重点", "注意", "秘诀", "核心", "方法", "技巧", "总结", "第一", "第二",
    "千万", "一定要", "揭秘", "实战", "限时", "福利", "秒杀", "老板", "赚钱", "变现",
    "AI", "效率", "爆款", "流量", "推荐", "避坑", "真相",
)


def evaluate_highlight_value(
    orig_dur: float,
    curated_clips: List[Dict[str, Any]],
    subtitles: List[Dict[str, Any]],
    *,
    asr_used: bool,
    llm_used: bool,
    rule: Dict[str, Any],
) -> Tuple[bool, float, str, str]:
    """自动判断该录播分段是否具备成片价值，返回 (approved, score_0_100, reason, auto_title)。"""
    active_dur = sum(
        max(0.0, float(c.get("trim_end", c.get("end", 0)) or 0) - float(c.get("trim_start", c.get("start", 0)) or 0))
        for c in (curated_clips or [])
    )
    speech_ratio = active_dur / max(0.5, float(orig_dur or 0.5))
    all_text = "".join(str(s.get("text") or "").strip() for s in (subtitles or []))
    speech_chars = len(all_text)
    min_ratio = float(rule.get("min_speech_ratio", 0.15) or 0.15)
    min_chars = int(rule.get("min_speech_chars", 10) or 10)

    if active_dur < 4.0:
        return False, 10.0, f"去静音后有效画面仅 {active_dur:.1f}s，不足最低成片时长，自动跳过", ""
    if speech_ratio < min_ratio:
        return False, 18.0, f"有效人声/画面占比仅 {speech_ratio * 100:.0f}%（低于阈值 {min_ratio * 100:.0f}%），判定为冷场/静音段并跳过", ""
    if asr_used and speech_chars < min_chars:
        return False, 25.0, f"语音仅识别到 {speech_chars} 字（低于阈值 {min_chars} 字），判定无口播干货并跳过", ""

    # 综合高光分计算（0~100）：人声密度 + 语速信息量 + 爆款关键词命中 + LLM 认可
    cps = speech_chars / max(1.0, active_dur)
    hits = [kw for kw in _HOOK_KEYWORDS if kw in all_text]
    score = 45.0
    score += min(20.0, speech_ratio * 24.0)
    score += min(18.0, cps * 4.5) if asr_used else 8.0
    score += min(12.0, len(hits) * 4.0)
    if llm_used:
        score += 5.0
    score = round(min(99.0, max(35.0, score)), 1)

    # 自动提取吸引人的顶部横幅标题（优先命中高光词的短句）
    best_line = ""
    for s in (subtitles or []):
        t = str(s.get("text") or "").strip("，。！？,!? ")
        if len(t) >= 5 and any(kw in t for kw in _HOOK_KEYWORDS):
            best_line = t[:20]
            break
    if not best_line and subtitles:
        best_line = str(subtitles[0].get("text") or "").strip("，。！？,!? ")[:20]

    hit_desc = f"，命中高光词「{'/'.join(hits[:3])}」" if hits else ""
    reason = (
        f"自动质检通过（高光分 {score:.0f}）：有效内容 {active_dur:.1f}s（占比 {speech_ratio * 100:.0f}%）"
        + (f"，识别 {speech_chars} 字" if asr_used else "，规则有效片段")
        + hit_desc
    )
    return True, score, reason, best_line


class LiveAutoEditAutopilot:
    """监听录播分段落盘，自动完成价值判断、AI 编排与 1080p 自动成片。"""

    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._inflight: Set[str] = set()
        self._lock = threading.Lock()
        self._sem: Optional[asyncio.Semaphore] = None
        self._sem_loop: Optional[asyncio.AbstractEventLoop] = None

    def bind_loop(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        try:
            self._loop = loop or asyncio.get_running_loop()
        except RuntimeError:
            pass

    def _get_sem(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._sem is None or self._sem_loop is not loop:
            self._sem = asyncio.Semaphore(1)
            self._sem_loop = loop
        return self._sem

    def schedule_segment(
        self,
        owner_id: str,
        *,
        segment_id: str,
        file_path: str,
        room_id: str = "",
        anchor: str = "",
        force: bool = False,
    ) -> Optional[str]:
        """线程安全地将一个已落盘录播分段投递到无人值守自动剪辑队列。"""
        oid = str(owner_id or "").strip()
        sid = str(segment_id or "").strip()
        if not oid or not sid or not file_path:
            return None
        st = store_mod.get_store()
        rule = st.get_autopilot_rule(oid)
        if not force and (not rule.get("enabled") or not rule.get("auto_edit_on_segment", True)):
            return None
        if not force and st.get_autopilot_run_by_segment(oid, sid):
            return None

        key = f"{oid}:{sid}"
        with self._lock:
            if key in self._inflight:
                return None
            self._inflight.add(key)

        run = st.create_autopilot_run(
            oid,
            segment_id=sid,
            room_id=room_id,
            anchor=anchor,
            source_path=str(file_path),
            status="queued",
            decision_reason="已接收录播分段，等待自动价值评估",
        )
        run_id = str(run["id"])

        coro = self._execute_run(run_id, oid, sid, str(file_path), room_id, anchor, rule, key)
        try:
            running = asyncio.get_running_loop()
            self._loop = running
            running.create_task(coro, name=f"ae-autopilot-{run_id}")
        except RuntimeError:
            if self._loop and self._loop.is_running():
                asyncio.run_coroutine_threadsafe(coro, self._loop)
            else:
                with self._lock:
                    self._inflight.discard(key)
                st.update_autopilot_run(run_id, status="failed", decision_reason="事件循环未就绪，无法调度")
                return None
        return run_id

    async def _execute_run(
        self,
        run_id: str,
        owner_id: str,
        segment_id: str,
        file_path: str,
        room_id: str,
        anchor: str,
        rule: Dict[str, Any],
        inflight_key: str,
    ) -> None:
        st = store_mod.get_store()
        try:
            async with self._get_sem():
                st.update_autopilot_run(run_id, status="judging", decision_reason="正在检测录播分段画质与音轨")
                fp = Path(file_path).resolve()
                if not fp.is_file():
                    st.update_autopilot_run(run_id, status="skipped", decision_reason="录播文件已不存在，跳过")
                    return

                info = await asyncio.to_thread(probe_media, fp)
                orig_dur = float(info.get("duration_s") or 0.0)
                min_seg = float(rule.get("min_segment_s", 12.0) or 12.0)
                if not info.get("ok") or not info.get("has_video"):
                    st.update_autopilot_run(run_id, status="skipped", decision_reason="分段视频损坏或无画面，自动跳过")
                    return
                if not info.get("has_audio"):
                    st.update_autopilot_run(run_id, status="skipped", decision_reason="录播分段无音轨，自动跳过")
                    return
                if orig_dur < min_seg:
                    st.update_autopilot_run(
                        run_id, status="skipped", duration_s=orig_dur,
                        decision_reason=f"录播分段仅 {orig_dur:.1f}s（低于阈值 {min_seg:.0f}s），自动跳过",
                    )
                    return

                # 构建初始工程与 EDL
                stamp = dt.datetime.now().strftime("%m-%d %H:%M")
                label = (anchor or room_id or fp.stem)[:20]
                proj_title = f"【自动切片】{label} · {stamp}"
                mode = str(rule.get("mode") or "highlight")
                platform = str(rule.get("platform") or "douyin")
                aspect_ratio = str(rule.get("aspect_ratio") or "auto").strip() or "auto"
                raw_reframe = str(rule.get("reframe_mode") or "").strip().lower()
                if not raw_reframe or raw_reframe == "auto":
                    reframe = "three_stage" if (mode == "three_stage" and aspect_ratio == "9:16") else "auto"
                else:
                    reframe = raw_reframe

                init_edl: Dict[str, Any] = {
                    "title": proj_title,
                    "mode": mode,
                    "platform": platform,
                    "aspect_ratio": aspect_ratio,
                    "reframe_mode": reframe,
                    "engine": str(rule.get("engine") or "auto"),
                    "subtitle_style": str(rule.get("subtitle_style") or "viral_yellow"),
                    "clips": [{
                        "id": f"seg_{segment_id[-8:]}",
                        "segment_id": segment_id,
                        "path": str(fp),
                        "source": str(fp),
                        "title": label,
                        "duration_s": orig_dur,
                    }],
                    "banner": {
                        "enabled": bool(rule.get("banner_enabled", True)),
                        "title": f"{label} 直播高光",
                        "subtitle": "AI 无人值守自动剪辑 · 逐词高亮字幕",
                        "style": str(rule.get("banner_style") or "viral_gold"),
                    },
                }

                # 附加可选 BGM
                bgm_aid = str(rule.get("bgm_asset_id") or "").strip()
                if bgm_aid:
                    try:
                        _m, bgm_fp = ml_mod.resolve_asset_path(owner_id, bgm_aid)
                        init_edl["bgm"] = {
                            "enabled": True,
                            "asset_id": bgm_aid,
                            "path": str(bgm_fp),
                            "volume": float(rule.get("bgm_volume", 0.18) or 0.18),
                            "ducking": True,
                            "fade_out": 1.5,
                        }
                    except Exception:
                        pass

                proj = st.upsert_auto_edit_project(
                    owner_id=owner_id, title=proj_title, mode=mode, status="analyzing",
                    edl_json=init_edl, source_summary=f"直播自动切片 · {label} ({orig_dur:.0f}s)",
                )
                pid = str(proj["id"])
                st.update_autopilot_run(run_id, status="analyzing", project_id=pid, decision_reason="正在 AI 识别语音与评估高光价值")

                an_res = await analyze_project_media(
                    init_edl, owner_id=owner_id, project_id=pid, mode=mode,
                )
                edl_out = dict(an_res.get("edl") or init_edl)
                curated_clips = edl_out.get("clips") or []
                subtitles = edl_out.get("subtitles") or []

                approved, score, reason, auto_title = evaluate_highlight_value(
                    orig_dur, curated_clips, subtitles,
                    asr_used=bool(an_res.get("asr_used")),
                    llm_used=bool(an_res.get("llm_used")),
                    rule=rule,
                )
                if not approved:
                    st.upsert_auto_edit_project(owner_id, project_id=pid, status="draft", edl_json=edl_out, error=reason)
                    st.update_autopilot_run(
                        run_id, status="skipped", score=score, decision_reason=reason,
                        duration_s=orig_dur, subtitles_count=len(subtitles),
                    )
                    return

                if auto_title and isinstance(edl_out.get("banner"), dict):
                    edl_out["banner"]["title"] = auto_title
                st.upsert_auto_edit_project(owner_id, project_id=pid, status="rendering", edl_json=edl_out, error="")
                st.update_autopilot_run(
                    run_id, status="rendering", score=score, decision_reason=reason,
                    subtitles_count=len(subtitles),
                )

                # 提交 1080p 成片渲染并等待自动归档素材库
                mgr = get_auto_edit_manager()
                render_job = await mgr.submit_render_job(
                    owner_id, pid, edl_out,
                    quality="master_1080p",
                    force_software=bool(rule.get("force_software")),
                )
                jid = str(render_job["id"])
                while True:
                    await asyncio.sleep(1.0)
                    jrow = st.get_auto_edit_job(jid, owner_id=owner_id) or {}
                    jst = str(jrow.get("status") or "")
                    if jst in ("done", "completed", "succeeded"):
                        out_aid = str(jrow.get("output_asset_id") or "")
                        proj_final = st.get_auto_edit_project(pid, owner_id=owner_id) or {}
                        st.update_autopilot_run(
                            run_id, status="done", score=score, decision_reason=reason,
                            output_asset_id=out_aid,
                            duration_s=float(proj_final.get("duration_s") or orig_dur),
                            subtitles_count=len(subtitles),
                            detail_json={"job_id": jid, "asr_used": bool(an_res.get("asr_used"))},
                        )
                        _log.info("[auto_edit.autopilot] DONE run=%s project=%s asset=%s score=%.1f", run_id, pid, out_aid, score)
                        break
                    if jst in ("failed", "error", "cancelled", "canceled"):
                        err = str(jrow.get("error") or jrow.get("message") or "渲染失败")
                        st.update_autopilot_run(run_id, status="failed", score=score, decision_reason=f"渲染失败: {err[:200]}")
                        break
        except Exception as exc:
            _log.exception("[auto_edit.autopilot] run %s failed", run_id)
            st.update_autopilot_run(run_id, status="failed", decision_reason=f"自动流水线异常: {str(exc)[:200]}")
        finally:
            with self._lock:
                self._inflight.discard(inflight_key)


_autopilot_singleton: Optional[LiveAutoEditAutopilot] = None


def get_autopilot() -> LiveAutoEditAutopilot:
    global _autopilot_singleton
    if _autopilot_singleton is None:
        _autopilot_singleton = LiveAutoEditAutopilot()
    return _autopilot_singleton


__all__ = ["LiveAutoEditAutopilot", "evaluate_highlight_value", "get_autopilot"]
