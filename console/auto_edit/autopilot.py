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
    if speech_ratio < min_ratio and active_dur < 12.0:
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
        if not force:
            prev_run = st.get_autopilot_run_by_segment(oid, sid)
            if prev_run:
                prev_st = str(prev_run.get("status") or "")
                prev_rsn = str(prev_run.get("decision_reason") or "")
                # 若之前是因未封尾/损坏跳过或重启中断，允许重新调度；否则去重拦截
                recoverable = prev_st == "failed" or ("损坏" in prev_rsn) or ("中断" in prev_rsn)
                if not recoverable:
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

                # AI 分析完成后再根据题材 genre 自动匹配/合成免版权 BGM（零人工找歌）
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
                ai_ana = edl_out.get("ai_analysis") if isinstance(edl_out.get("ai_analysis"), dict) else {}
                ai_metrics = ai_ana.get("metrics") if isinstance(ai_ana.get("metrics"), dict) else {}
                base_detail: Dict[str, Any] = {
                    "asr_used": bool(an_res.get("asr_used")),
                    "llm_used": bool(an_res.get("llm_used")),
                    "llm_engine": str(ai_metrics.get("llm_engine") or ("llm" if an_res.get("llm_used") else "local_rules")),
                    "fallback_reason": str(an_res.get("fallback_reason") or ""),
                    "genre": str(ai_ana.get("genre") or ""),
                    "summary": str(ai_ana.get("summary") or "")[:240],
                    "edit_strategy": str(ai_ana.get("edit_strategy") or "")[:240],
                    "orig_duration_s": round(orig_dur, 1),
                    "edited_duration_s": float(ai_metrics.get("edited_duration_s") or 0.0),
                    "cut_saved_s": float(ai_metrics.get("cut_saved_s") or 0.0),
                    "cuts_count": len(curated_clips),
                    "publish_meta": edl_out.get("publish_meta") or ai_ana.get("publish_meta") or {},
                }
                if not approved:
                    st.upsert_auto_edit_project(owner_id, project_id=pid, status="draft", edl_json=edl_out, error=reason)
                    st.update_autopilot_run(
                        run_id, status="skipped", score=score, decision_reason=reason,
                        duration_s=orig_dur, subtitles_count=len(subtitles), detail_json=base_detail,
                    )
                    return

                pm_title = str((edl_out.get("publish_meta") or {}).get("title") or "").strip() if isinstance(edl_out.get("publish_meta"), dict) else ""
                best_banner_title = pm_title or auto_title
                if best_banner_title and isinstance(edl_out.get("banner"), dict):
                    edl_out["banner"]["title"] = best_banner_title[:24]
                # 零人工情绪配乐：仅在明确启用 auto_bgm 或指定真实 bgm_asset_id 时混音（默认保持纯净人声）
                if bool(rule.get("auto_bgm", False)) or str(rule.get("bgm_asset_id") or "").strip():
                    try:
                        from .bgm_synth import resolve_or_auto_bgm
                        bgm_aid, bgm_fp = await resolve_or_auto_bgm(
                            owner_id,
                            genre=str(ai_ana.get("genre") or ""),
                            preferred_asset_id=str(rule.get("bgm_asset_id") or "").strip(),
                        )
                        if bgm_fp and Path(bgm_fp).is_file():
                            edl_out["bgm"] = {
                                "enabled": True,
                                "asset_id": bgm_aid,
                                "path": str(bgm_fp),
                                "volume": float(rule.get("bgm_volume", 0.18) or 0.18),
                                "ducking": True,
                                "fade_out": 1.5,
                            }
                            base_detail["bgm_asset_id"] = bgm_aid
                    except Exception as bgm_exc:
                        _log.debug("[auto_edit.autopilot] auto_bgm skipped: %s", bgm_exc)
                st.upsert_auto_edit_project(owner_id, project_id=pid, status="rendering", edl_json=edl_out, error="")

                # 提交 1080p 成片渲染（若硬编/GPU失败则自动软编重试 1 次，最大限度保证无人值守自动出片）
                mgr = get_auto_edit_manager()
                force_sw = bool(rule.get("force_software"))
                attempts = [force_sw] if force_sw else [False, True]
                for attempt_idx, use_sw in enumerate(attempts):
                    render_job = await mgr.submit_render_job(
                        owner_id, pid, edl_out,
                        quality="master_1080p",
                        force_software=use_sw,
                    )
                    jid = str(render_job["id"])
                    run_detail = {**base_detail, "job_id": jid, "force_software": use_sw, "attempt": attempt_idx + 1}
                    st.update_autopilot_run(
                        run_id, status="rendering", score=score,
                        decision_reason=(f"{reason}（软编自动重试）" if attempt_idx > 0 else reason),
                        subtitles_count=len(subtitles), detail_json=run_detail,
                    )
                    final_ok = False
                    last_err = ""
                    while True:
                        await asyncio.sleep(1.0)
                        jrow = st.get_auto_edit_job(jid, owner_id=owner_id) or {}
                        jst = str(jrow.get("status") or "")
                        if jst in ("done", "completed", "succeeded"):
                            out_aid = str(jrow.get("output_asset_id") or "")
                            proj_final = st.get_auto_edit_project(pid, owner_id=owner_id) or {}
                            out_asset = st.media_asset_get(owner_id, out_aid) if out_aid else None
                            out_meta = (out_asset or {}).get("meta") if isinstance((out_asset or {}).get("meta"), dict) else {}
                            cov_aid = str(out_meta.get("cover_asset_id") or "")
                            cov_url = str(out_meta.get("cover_signed_url") or "")
                            pub_batch_id = ""
                            if out_aid and bool(rule.get("auto_queue_publish")) and str(rule.get("publish_account_id") or "").strip():
                                try:
                                    from console.publish_jobs import TZ_CN, create_publish_batch
                                    delay_min = max(0, int(rule.get("publish_delay_minutes") or 15))
                                    sched_iso = (dt.datetime.now(TZ_CN) + dt.timedelta(minutes=delay_min)).isoformat(timespec="seconds")
                                    pm = base_detail.get("publish_meta") if isinstance(base_detail.get("publish_meta"), dict) else {}
                                    pub_title = str(pm.get("title") or auto_title or proj_title)[:40]
                                    pb = create_publish_batch(
                                        owner_id,
                                        title=pub_title,
                                        schedule_at=sched_iso,
                                        jobs_spec=[{
                                            "platform": platform,
                                            "account_id": str(rule.get("publish_account_id")).strip(),
                                            "scheduled_at": sched_iso,
                                            "state": "planned",
                                            "payload": {
                                                "title": pub_title,
                                                "desc": str(pm.get("desc") or base_detail.get("summary") or "")[:180],
                                                "tags": pm.get("hashtags") or [],
                                                "media_asset_ids": [out_aid],
                                                "cover_asset_id": cov_aid,
                                                "media_type": "video",
                                                "source": "auto_edit_autopilot",
                                            },
                                        }],
                                    )
                                    pub_batch_id = str(pb.get("batch_id") or "")
                                except Exception as pb_exc:
                                    _log.warning("[auto_edit.autopilot] auto_queue_publish skipped: %s", pb_exc)
                            done_detail = {**run_detail, "cover_asset_id": cov_aid, "cover_signed_url": cov_url, "publish_batch_id": pub_batch_id}
                            st.update_autopilot_run(
                                run_id, status="done", score=score, decision_reason=reason,
                                output_asset_id=out_aid,
                                duration_s=float(proj_final.get("duration_s") or orig_dur),
                                subtitles_count=len(subtitles),
                                detail_json=done_detail,
                            )
                            _log.info("[auto_edit.autopilot] DONE run=%s project=%s asset=%s cover=%s pub=%s score=%.1f", run_id, pid, out_aid, cov_aid, pub_batch_id, score)
                            final_ok = True
                            break
                        if jst in ("failed", "error", "cancelled", "canceled"):
                            last_err = str(jrow.get("error") or jrow.get("message") or "渲染失败")
                            break
                    if final_ok:
                        break
                    if attempt_idx == len(attempts) - 1:
                        st.update_autopilot_run(
                            run_id, status="failed", score=score,
                            decision_reason=f"渲染失败: {last_err[:200]}",
                            detail_json=run_detail,
                        )
        except Exception as exc:
            _log.exception("[auto_edit.autopilot] run %s failed", run_id)
            st.update_autopilot_run(run_id, status="failed", decision_reason=f"自动流水线异常: {str(exc)[:200]}")
        finally:
            with self._lock:
                self._inflight.discard(inflight_key)

    def start_daemon(self, interval_s: float = 45.0) -> None:
        """启动后台零人工守护巡检协程（自动补扫录播分段、监控目录新视频、失败任务自动退避重试）。"""
        if getattr(self, "_daemon_task", None) is not None and not self._daemon_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            self._loop = loop
            self._daemon_task = loop.create_task(self._daemon_loop(max(15.0, float(interval_s))), name="ae-autopilot-daemon")
        except RuntimeError:
            pass

    async def _daemon_loop(self, interval_s: float) -> None:
        await asyncio.sleep(12.0)
        while True:
            try:
                await self.scan_once()
            except Exception as exc:
                _log.debug("[auto_edit.autopilot] daemon scan error: %s", exc)
            await asyncio.sleep(interval_s)

    async def scan_once(self, only_owner_id: str = "") -> Dict[str, Any]:
        """执行一次全盘巡检：未处理封闭录播分段 + 监控目录新视频 + 失败任务自动重试。"""
        st = store_mod.get_store()
        rules = [st.get_autopilot_rule(only_owner_id)] if only_owner_id else st.list_enabled_autopilot_rules()
        now = time.time()
        queued_seg, queued_watch, retried = 0, 0, 0
        for rule in rules:
            oid = str(rule.get("owner_id") or "").strip()
            if not oid or not rule.get("enabled"):
                continue
            # 1) 补扫近 24 小时已封闭但未处理的录播分段
            if rule.get("auto_edit_on_segment", True):
                try:
                    segs = st.query(
                        "SELECT id, file_path, room_id, anchor, ended_at FROM recording_segments "
                        "WHERE owner_id=? AND duration_s >= ? AND ended_at >= ? ORDER BY ended_at DESC LIMIT 8",
                        (oid, float(rule.get("min_segment_s") or 12.0), now - 86400.0),
                    )
                    for seg in segs:
                        fp = Path(str(seg.get("file_path") or ""))
                        if not fp.is_file() or (now - fp.stat().st_mtime) < 15.0:
                            continue
                        if self.schedule_segment(
                            oid, segment_id=str(seg["id"]), file_path=str(fp),
                            room_id=str(seg.get("room_id") or ""), anchor=str(seg.get("anchor") or fp.stem),
                        ):
                            queued_seg += 1
                except Exception:
                    pass
            # 2) 扫描可选本地监控目录 watch_dir（用户丢入视频即自动剪辑）
            wdir = str(rule.get("watch_dir") or "").strip()
            if wdir and Path(wdir).is_dir():
                for ext in ("*.mp4", "*.mov", "*.mkv"):
                    for vp in list(Path(wdir).glob(ext))[:10]:
                        try:
                            stat = vp.stat()
                            if (now - stat.st_mtime) < 10.0 or stat.st_size < 100_000:
                                continue
                            sid = f"watch_{abs(hash((str(vp.resolve()), stat.st_size))) % 10**12}"
                            if self.schedule_segment(oid, segment_id=sid, file_path=str(vp.resolve()), anchor=vp.stem):
                                queued_watch += 1
                        except Exception:
                            continue
            # 3) 瞬时失败任务自动重试（距上次更新 90s~1800s 且同分段总失败 <=2 次）
            try:
                failed_runs = st.query(
                    "SELECT id, segment_id, source_path, room_id, anchor, updated_at FROM auto_edit_autopilot_runs "
                    "WHERE owner_id=? AND status='failed' AND updated_at BETWEEN ? AND ? ORDER BY updated_at DESC LIMIT 3",
                    (oid, now - 1800.0, now - 90.0),
                )
                for fr in failed_runs:
                    sid = str(fr.get("segment_id") or "")
                    cnt_row = st.query_one(
                        "SELECT COUNT(*) AS c FROM auto_edit_autopilot_runs WHERE owner_id=? AND segment_id=? AND status='failed'",
                        (oid, sid),
                    ) or {}
                    if int(cnt_row.get("c") or 0) <= 2 and Path(str(fr.get("source_path") or "")).is_file():
                        if self.schedule_segment(
                            oid, segment_id=sid, file_path=str(fr["source_path"]),
                            room_id=str(fr.get("room_id") or ""), anchor=str(fr.get("anchor") or ""), force=True,
                        ):
                            retried += 1
            except Exception:
                pass
        return {"queued_segments": queued_seg, "queued_watch": queued_watch, "auto_retried": retried}


_autopilot_singleton: Optional[LiveAutoEditAutopilot] = None


def get_autopilot() -> LiveAutoEditAutopilot:
    global _autopilot_singleton
    if _autopilot_singleton is None:
        _autopilot_singleton = LiveAutoEditAutopilot()
    return _autopilot_singleton


__all__ = ["LiveAutoEditAutopilot", "evaluate_highlight_value", "get_autopilot"]
