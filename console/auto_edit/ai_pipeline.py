# -*- coding: utf-8 -*-
"""AI 自动剪辑分析与语音合成管线（Faster-Whisper ASR + 静音检测 + LLM Map-Reduce 高光编排 + Edge-TTS）。"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from console.ffmpeg_utils import find_ffmpeg, probe_media, register_cuda_dlls
from . import director as dir_mod

_log = logging.getLogger("console.auto_edit.ai_pipeline")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9.+-]+)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9.+-]+)\s*\|\s*silence_duration:\s*([0-9.+-]+)")


def _emit(
    cb: Optional[Callable[..., Any]],
    pct: float,
    stage: str,
    message: str = "",
) -> None:
    if cb is None:
        return
    p = max(0.0, min(1.0, float(pct)))
    try:
        cb(p, stage, message)
    except TypeError:
        try:
            cb(p, {"stage": stage, "message": message})
        except Exception:
            pass
    except Exception:
        pass


def _detect_silences_sync(
    media_path: Union[str, Path],
    *,
    noise_db: str = "-32dB",
    min_duration: float = 0.45,
) -> List[Dict[str, float]]:
    """调用 FFmpeg silencedetect 识别静音气口区间。"""
    ffmpeg = find_ffmpeg()
    p = Path(media_path)
    if not ffmpeg or not p.is_file():
        return []
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-i", str(p),
        "-af", f"silencedetect=noise={noise_db}:d={min_duration:.2f}",
        "-f", "null",
        "-",
    ]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except Exception as exc:
        _log.debug("[auto_edit.ai] silencedetect skipped for %s: %s", p.name, exc)
        return []

    silences: List[Dict[str, float]] = []
    cur_start: Optional[float] = None
    for line in (res.stderr or "").splitlines():
        m_start = _SILENCE_START_RE.search(line)
        if m_start:
            try:
                cur_start = max(0.0, float(m_start.group(1)))
            except ValueError:
                cur_start = None
            continue
        m_end = _SILENCE_END_RE.search(line)
        if m_end:
            try:
                end_t = float(m_end.group(1))
                dur_t = float(m_end.group(2))
                st_t = cur_start if cur_start is not None else max(0.0, end_t - dur_t)
                silences.append({
                    "start": round(st_t, 3),
                    "end": round(end_t, 3),
                    "duration": round(max(0.0, dur_t), 3),
                })
            except ValueError:
                pass
            cur_start = None
    return silences


_WHISPER_MODEL_CACHE: Dict[str, Any] = {}


def _transcribe_faster_whisper_sync(
    media_path: Union[str, Path],
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[List[Dict[str, Any]], bool, str]:
    """使用 faster_whisper 提取词级时间戳（优先命中本地缓存，未缓存时自动通过镜像拉取）。"""
    if cancel_event is not None and cancel_event.is_set():
        return [], False, "cancelled"

    try:
        register_cuda_dlls()
    except Exception:
        pass

    try:
        from faster_whisper import WhisperModel  # type: ignore
    except Exception as exc:
        return [], False, f"faster_whisper 未安装: {exc}"

    model_name = (os.environ.get("AUTO_EDIT_WHISPER_MODEL") or "base").strip()
    model = _WHISPER_MODEL_CACHE.get(model_name)
    last_err = ""
    if model is None:
        allow_download = os.environ.get("AUTO_EDIT_WHISPER_OFFLINE", "").strip().lower() not in ("1", "true", "yes")
        modes = (True, False) if allow_download else (True,)
        for local_only in modes:
            if not local_only:
                os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
            for device, compute_type in (("cuda", "float16"), ("cpu", "int8")):
                try:
                    model = WhisperModel(
                        model_name,
                        device=device,
                        compute_type=compute_type,
                        local_files_only=local_only,
                    )
                    _WHISPER_MODEL_CACHE[model_name] = model
                    break
                except Exception as exc:
                    last_err = str(exc)
                    continue
            if model is not None:
                break

    if model is None:
        return [], False, f"本地 Whisper 模型未缓存或初始化失败: {last_err[:200]}"

    try:
        audio_input: Any = str(media_path)
        ff_bin = find_ffmpeg()
        if ff_bin:
            import numpy as np  # type: ignore

            pcm_proc = subprocess.run(
                [
                    ff_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-i", str(media_path),
                    "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=180,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
            if pcm_proc.returncode == 0 and pcm_proc.stdout:
                audio_input = np.frombuffer(pcm_proc.stdout, dtype=np.float32).copy()

        def _run_transcribe(mdl: Any) -> List[Dict[str, Any]]:
            segments_iter, _info = mdl.transcribe(
                audio_input,
                word_timestamps=True,
                vad_filter=True,
                condition_on_previous_text=False,
                language="zh",
                initial_prompt="普通话简体中文字幕。",
            )
            items: List[Dict[str, Any]] = []
            for seg in segments_iter:
                if cancel_event is not None and cancel_event.is_set():
                    break
                words: List[Dict[str, Any]] = []
                for w in (getattr(seg, "words", None) or []):
                    w_txt = str(getattr(w, "word", "") or "").strip()
                    if not w_txt:
                        continue
                    words.append({
                        "word": w_txt,
                        "text": w_txt,
                        "start": round(float(getattr(w, "start", seg.start)), 3),
                        "end": round(float(getattr(w, "end", seg.end)), 3),
                    })
                txt = str(getattr(seg, "text", "") or "").strip()
                if not txt and not words:
                    continue
                items.append({
                    "start": round(float(getattr(seg, "start", 0.0)), 3),
                    "end": round(float(getattr(seg, "end", 0.0)), 3),
                    "text": txt or "".join(x["word"] for x in words),
                    "words": words,
                })
            return items

        try:
            out = _run_transcribe(model)
        except Exception as cuda_exc:
            msg_low = str(cuda_exc).lower()
            if any(k in msg_low for k in ("cublas", "cudnn", "cuda", "dll", "gpu")):
                _log.warning("[auto_edit.ai] Whisper CUDA 推理失败，自动降级 CPU int8 重试: %s", cuda_exc)
                _WHISPER_MODEL_CACHE.pop(model_name, None)
                cpu_model = WhisperModel(model_name, device="cpu", compute_type="int8", local_files_only=True)
                _WHISPER_MODEL_CACHE[model_name] = cpu_model
                out = _run_transcribe(cpu_model)
            else:
                raise
        return _split_short_video_cues(out, max_units=12.0), True, ""
    except Exception as exc:
        return [], False, f"Whisper 转写失败: {exc}"


_BREAK_PUNCT = set("，。！？；：、,!?;")


def _cjk_units(text: str) -> float:
    return sum(0.35 if ch.isspace() else (0.58 if ord(ch) < 128 else 1.0) for ch in text)


def _split_short_video_cues(
    segments: List[Dict[str, Any]],
    max_units: float = 12.0,
) -> List[Dict[str, Any]]:
    """按标点与词级时间戳将长转写句拆分为适合竖屏短视频的紧凑短句（单屏 ≤12 字）。"""
    out: List[Dict[str, Any]] = []
    for seg in segments:
        words = seg.get("words") or []
        if not words:
            out.append(seg)
            continue
        buf: List[Dict[str, Any]] = []
        buf_u = 0.0

        def _flush() -> None:
            nonlocal buf, buf_u
            if not buf:
                return
            txt = "".join(str(x.get("word") or "") for x in buf).strip()
            txt_clean = txt.rstrip("，,、")
            if txt_clean:
                out.append({
                    "start": round(float(buf[0]["start"]), 3),
                    "end": round(max(float(buf[0]["start"]) + 0.1, float(buf[-1]["end"])), 3),
                    "text": txt_clean,
                    "words": list(buf),
                })
            buf = []
            buf_u = 0.0

        for w in words:
            wt = str(w.get("word") or "").strip()
            if not wt:
                continue
            wu = _cjk_units(wt)
            ends_punct = wt[-1] in _BREAK_PUNCT
            if buf and (buf_u + wu > max_units) and not (len(wt) == 1 and ends_punct):
                _flush()
            buf.append(w)
            buf_u += wu
            if ends_punct and buf_u >= 4.0:
                _flush()
        _flush()
    return out


_EXCITE_WORDS = (
    "绝了", "漂亮", "关键", "重点", "注意", "干货", "教学", "思路", "节奏", "操作",
    "直接", "秒了", "大招", "打野", "反杀", "一波", "单杀", "五杀", "兄弟", "老铁",
    "起飞", "必看", "秘诀", "方法", "第一", "核心", "千万", "一定", "福利", "限时",
    "闪现", "带走", "一血", "人头", "杀死", "舒服", "细节", "刷野", "反野", "连胜",
)
_DMK_HYPE_WORDS = ("666", "牛", "帅", "细", "绝", "卧槽", "厉害", "强", "学废", "太细", "离谱", "秀")


def _load_segment_danmaku_offsets(clip: Dict[str, Any]) -> List[Tuple[float, float]]:
    """若片段来自直播录播，拉取该时间窗内的弹幕相对秒数与情绪加权分，辅助高光定位。"""
    seg_id = str(clip.get("segment_id") or "").strip()
    if not seg_id:
        return []
    try:
        from console import store as store_mod
        st = store_mod.get_store()
        seg = st.query_one("SELECT room_id, started_at, ended_at FROM recording_segments WHERE id=?", (seg_id,))
        if not seg or not seg.get("room_id") or not float(seg.get("started_at") or 0):
            return []
        st_at = float(seg["started_at"])
        ed_at = float(seg.get("ended_at") or (st_at + 1200.0))
        rows = st.query(
            "SELECT ts, content FROM danmaku WHERE room_id=? AND ts>=? AND ts<=? ORDER BY ts ASC LIMIT 2000",
            (str(seg["room_id"]), st_at, ed_at),
        )
        out: List[Tuple[float, float]] = []
        for r in rows or []:
            rel = float(r.get("ts") or 0) - st_at
            txt = str(r.get("content") or "")
            w = 1.0 + (2.5 if any(k in txt for k in _DMK_HYPE_WORDS) else 0.0)
            out.append((rel, w))
        return out
    except Exception:
        return []


def _select_speech_highlight_window(
    base_clip: Dict[str, Any],
    max_dur: float,
    segs: List[Dict[str, Any]],
    target_s: float = 45.0,
) -> Dict[str, Any]:
    """在长直播分段（如 5~10 分钟）中融合「语速密度 + 击杀/教学热词 + 弹幕刷屏峰值」挑选最精彩 35~55s。"""
    win = min(max_dur, max(25.0, target_s))
    dmk_pts = _load_segment_danmaku_offsets(base_clip)
    best_s, best_e, best_score = max(0.0, max_dur * 0.15), min(max_dur, max_dur * 0.15 + win), -1.0
    if segs:
        for i, first in enumerate(segs):
            ws = max(0.0, float(first.get("start", 0.0)))
            we = ws
            chars = 0
            bonus = 0.0
            for j in range(i, len(segs)):
                se = float(segs[j].get("end", we))
                if se - ws > win + 6.0 and j > i:
                    break
                we = min(max_dur, se)
                txt = str(segs[j].get("text") or "")
                chars += len(txt)
                bonus += sum(6.0 for kw in _EXCITE_WORDS if kw in txt)
                bonus += txt.count("！") * 3.0 + txt.count("!") * 3.0
                if we - ws >= 28.0:
                    dur_w = max(1.0, we - ws)
                    dmk_boost = sum(w for rel, w in dmk_pts if ws <= rel <= we + 8.0) * 1.8
                    sc = (chars / dur_w) * 12.0 + bonus + dmk_boost
                    if sc > best_score:
                        best_score, best_s, best_e = sc, ws, we
    else:
        best_s = max(0.0, min(max_dur - win, max_dur * 0.2))
        best_e = min(max_dur, best_s + win)

    c = dict(base_clip)
    c["id"] = f"{base_clip.get('id') or 'clip'}_hl_best"
    c["trim_start"] = round(max(0.0, best_s - 0.15), 3)
    c["trim_end"] = round(min(max_dur, best_e + 0.25), 3)
    c["start"] = c["trim_start"]
    c["end"] = c["trim_end"]
    c["_src_idx"] = 0
    return c


def _rule_based_cut_segments(
    clip: Dict[str, Any],
    duration_s: float,
    silences: List[Dict[str, float]],
    mode: str,
) -> List[Dict[str, Any]]:
    """无 LLM 时的规则切分：去除长静音气口，保留有声有效片段。"""
    dur = max(0.2, float(duration_s or 0.0))
    if not silences or dur <= 2.0:
        c = dict(clip)
        c["trim_start"] = round(float(clip.get("trim_start", clip.get("start", 0.0)) or 0.0), 3)
        c["trim_end"] = round(float(clip.get("trim_end", clip.get("end", dur)) or dur), 3)
        if c["trim_end"] <= c["trim_start"]:
            c["trim_end"] = round(dur, 3)
        c["start"] = c["trim_start"]
        c["end"] = c["trim_end"]
        return [c]

    keep: List[Tuple[float, float]] = []
    cursor = 0.0
    pad = 0.12
    for s in silences:
        st = max(0.0, float(s.get("start", 0.0)))
        en = min(dur, float(s.get("end", st)))
        if (en - st) < 0.65:
            continue
        seg_end = min(dur, st + pad)
        if seg_end - cursor >= 0.45:
            keep.append((cursor, seg_end))
        cursor = max(cursor, en - pad)
    if dur - cursor >= 0.45:
        keep.append((cursor, dur))

    if not keep:
        keep = [(0.0, dur)]

    # highlight 模式下若总片段过多，优先保留最紧凑的前 6 段
    if mode == "highlight" and len(keep) > 6:
        keep = keep[:6]

    out: List[Dict[str, Any]] = []
    for idx, (st, en) in enumerate(keep):
        c = dict(clip)
        c["id"] = f"{clip.get('id') or 'clip'}_seg{idx + 1}"
        c["trim_start"] = round(st, 3)
        c["trim_end"] = round(en, 3)
        c["start"] = round(st, 3)
        c["end"] = round(en, 3)
        out.append(c)
    return out


async def _llm_curate_highlights(
    transcript: List[Dict[str, Any]],
    total_dur: float,
    mode: str,
    platform: str,
    owner_id: str,
    project_id: str,
    existing_title: str,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """通过 LLMRouter（带租户隔离 user_key）做分段 Map-Reduce 高光编排与三段式标题生成。"""
    try:
        from console.llm_router import get_router
    except Exception as exc:
        return None, f"无法导入 LLMRouter: {exc}"

    router = get_router()
    if router is None:
        return None, "未配置全局 LLMRouter，已降级为规则切分"

    user_key = f"auto_edit:{owner_id}:{project_id}"

    # Map 阶段：当口播文本较长时按块压缩摘要
    chunk_size = 25
    chunks = [transcript[i:i + chunk_size] for i in range(0, len(transcript), chunk_size)]
    mapped_notes: List[str] = []

    if len(chunks) > 1:
        for idx, ch in enumerate(chunks[:8]):
            lines = [f"[{s['start']:.1f}s-{s['end']:.1f}s] {s['text']}" for s in ch]
            try:
                resp, _meta = await router.chat_json(
                    [
                        {
                            "role": "system",
                            "content": (
                                "你是短视频高光剪辑编导。请从给定口播片段中挑出最有信息密度与情绪钩子的时间段，"
                                "返回 JSON: {\"highlights\": [{\"start\": 0.0, \"end\": 5.0, \"reason\": \"...\"}]}"
                            ),
                        },
                        {"role": "user", "content": "\n".join(lines)},
                    ],
                    user_key=user_key,
                    max_tokens=400,
                    temperature=0.3,
                    total_timeout_s=25.0,
                )
                if isinstance(resp, dict):
                    mapped_notes.append(json.dumps(resp, ensure_ascii=False))
            except Exception as exc:
                return None, f"LLM Map 阶段失败: {exc}"
    else:
        for s in transcript:
            mapped_notes.append(f"[{s['start']:.1f}s-{s['end']:.1f}s] {s['text']}")

    reduce_prompt = (
        f"目标平台: {platform}，剪辑模式: {mode}，原始总时长: {total_dur:.1f}s，原工程标题: {existing_title or '未命名'}。\n"
        f"请基于以下素材内容编排最终高光片段与三段式顶部横幅标题，严格输出 JSON：\n"
        f"{{\"banner_title\": \"不超过16字的爆款主标题\", \"banner_subtitle\": \"不超过18字的副标题\", "
        f"\"segments\": [{{\"start\": 0.0, \"end\": 5.0, \"reason\": \"高光理由\"}}]}}\n\n"
        + ("\n".join(mapped_notes)[:6000] if mapped_notes else "（无口播字幕，请结合标题生成通用三段式主副标题）")
    )

    try:
        result, _meta = await router.chat_json(
            [
                {"role": "system", "content": "你是资深短视频剪辑总监，只输出合法 JSON 对象。"},
                {"role": "user", "content": reduce_prompt},
            ],
            user_key=user_key,
            max_tokens=600,
            temperature=0.4,
            total_timeout_s=30.0,
        )
        if isinstance(result, dict):
            return result, ""
        return None, "LLM 返回非 JSON 对象"
    except Exception as exc:
        return None, f"LLM Reduce 阶段失败: {exc}"


async def analyze_project_media(
    edl: Dict[str, Any],
    owner_id: str,
    project_id: str,
    mode: str = "highlight",
    progress_cb: Optional[Callable[..., Any]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """执行 AI 自动剪辑分析管线：探测 -> Whisper ASR -> 静音检测 -> LLM 编排/规则降级。"""
    t0 = time.monotonic()
    new_edl = copy.deepcopy(edl if isinstance(edl, dict) else {})
    clips = list(new_edl.get("clips") or [])
    platform = str(new_edl.get("platform") or "douyin").strip().lower()
    stages: List[Dict[str, Any]] = []

    _emit(progress_cb, 0.05, "probe", "正在探测素材元信息")
    clip_infos: List[Tuple[Dict[str, Any], Dict[str, Any], Path]] = []
    total_dur = 0.0
    for clip in clips:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("任务已取消")
        raw_src = clip.get("source") or clip.get("path") or clip.get("src") or ""
        p = Path(str(raw_src))
        info = await asyncio.to_thread(probe_media, p) if raw_src else {"ok": False}
        dur = float(info.get("duration_s") or 0.0)
        total_dur += dur
        clip_infos.append((clip, info, p))

    stages.append({"stage": "probe", "clips": len(clip_infos), "total_dur": round(total_dur, 3)})

    # 1) Whisper ASR + FFmpeg silencedetect + 音频能量峰值 + 视觉切镜/运动强度
    _emit(progress_cb, 0.18, "asr_and_silence", "正在执行语音识别、音频爆发与画面切镜分析")
    all_transcript: List[Dict[str, Any]] = []
    per_clip_transcripts: Dict[int, List[Dict[str, Any]]] = {}
    all_silences: Dict[int, List[Dict[str, float]]] = {}
    audio_peaks_all: List[Dict[str, float]] = []
    scene_cuts_all: List[float] = []
    motion_peaks_all: List[Dict[str, float]] = []
    asr_used = False
    asr_notes: List[str] = []
    timeline_offset = 0.0

    for idx, (clip, info, p) in enumerate(clip_infos):
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("任务已取消")
        dur = max(0.0, float(info.get("duration_s") or 0.0))
        if info.get("ok") and info.get("has_video") and dur > 0.5:
            vis = await asyncio.to_thread(dir_mod.analyze_visual_scenes_sync, p, dur)
            scene_cuts_all.extend(round(t + timeline_offset, 2) for t in (vis.get("scene_cuts") or []))
            motion_peaks_all.extend(
                {"t": round(float(m["t"]) + timeline_offset, 2), "score": m["score"], "z": m["z"]}
                for m in (vis.get("motion_peaks") or [])
            )
        if info.get("ok") and info.get("has_audio"):
            sil, a_eng = await asyncio.gather(
                asyncio.to_thread(_detect_silences_sync, p),
                asyncio.to_thread(dir_mod.analyze_audio_energy_sync, p),
            )
            all_silences[idx] = sil
            audio_peaks_all.extend(
                {"t": round(float(pk["t"]) + timeline_offset, 2), "db": pk["db"], "z": pk["z"]}
                for pk in (a_eng.get("peaks") or [])
            )

            segs, ok_asr, note = await asyncio.to_thread(
                _transcribe_faster_whisper_sync, p, cancel_event
            )
            if ok_asr:
                asr_used = True
                per_clip_transcripts[idx] = segs
                for s in segs:
                    shifted_words = [
                        {
                            "word": w["word"],
                            "text": w["text"],
                            "start": round(w["start"] + timeline_offset, 3),
                            "end": round(w["end"] + timeline_offset, 3),
                        }
                        for w in (s.get("words") or [])
                    ]
                    all_transcript.append({
                        "clip_index": idx,
                        "start": round(s["start"] + timeline_offset, 3),
                        "end": round(s["end"] + timeline_offset, 3),
                        "text": s["text"],
                        "words": shifted_words,
                    })
            elif note:
                asr_notes.append(note)
        else:
            all_silences[idx] = []
        timeline_offset += dur
        _emit(progress_cb, 0.18 + 0.42 * ((idx + 1) / max(1, len(clip_infos))), "asr_and_silence",
              f"已完成素材 {idx + 1}/{len(clip_infos)} 音画多模态分析")

    stages.append({
        "stage": "asr_and_silence",
        "asr_used": asr_used,
        "segments": len(all_transcript),
        "audio_peaks": len(audio_peaks_all),
        "scene_cuts": len(scene_cuts_all),
        "motion_peaks": len(motion_peaks_all),
        "note": asr_notes[0] if asr_notes else "",
    })

    # 2) AI 导演内容理解与多节奏高光编排（LLMRouter -> Muse Chat -> 本地五维导演引擎）
    _emit(progress_cb, 0.65, "curate", "AI 导演正在理解画面与内容，设计分镜剪辑方案")
    dmk_pts = _load_segment_danmaku_offsets(clip_infos[0][0]) if len(clip_infos) == 1 else []
    dmk_peaks = sorted({round(rel, 1) for rel, w in dmk_pts if w >= 2.0})[:12]
    llm_plan, llm_engine, llm_err = await dir_mod.call_director_llm(
        title=str(new_edl.get("title") or ""),
        platform=platform,
        mode=mode,
        total_dur=total_dur,
        transcript=all_transcript,
        audio_peaks=audio_peaks_all,
        scene_cuts=scene_cuts_all,
        motion_peaks=motion_peaks_all,
        danmaku_peaks=dmk_peaks,
        owner_id=owner_id,
        project_id=project_id,
    )
    llm_used = llm_plan is not None
    fallback_reason = "" if llm_used else llm_err

    # 3) 生成导演级多段 clips / 调色转场配置 / ai_analysis / 金句字幕
    curated_clips: List[Dict[str, Any]] = []
    hook_quotes: List[str] = []
    ai_analysis: Dict[str, Any] = {}
    if len(clip_infos) == 1:
        base_clip, info, _p = clip_infos[0]
        max_dur = max(0.2, float(info.get("duration_s") or 0.0))
        chor = dir_mod.choreograph_director_edl(
            base_clip=base_clip,
            max_dur=max_dur,
            mode=mode,
            title=str(new_edl.get("title") or ""),
            transcript=per_clip_transcripts.get(0) or [],
            silences=all_silences.get(0) or [],
            audio_peaks=audio_peaks_all,
            scene_cuts=scene_cuts_all,
            motion_peaks=motion_peaks_all,
            danmaku_pts=dmk_pts,
            llm_plan=llm_plan,
            llm_engine=llm_engine,
            excite_words=_EXCITE_WORDS,
        )
        curated_clips = chor["clips"]
        hook_quotes = chor["hook_quotes"]
        ai_analysis = chor["ai_analysis"]
        banner_cfg = dict(new_edl.get("banner") or {})
        banner_cfg["title"] = chor["banner_title"]
        banner_cfg["subtitle"] = chor["banner_subtitle"]
        new_edl["banner"] = banner_cfg
        concat_cfg = dict(new_edl.get("concat") or {})
        if not concat_cfg.get("filter"):
            concat_cfg["filter"] = chor["color_filter"]
        if not concat_cfg.get("transition"):
            concat_cfg["transition"] = chor["default_transition"]
        concat_cfg.setdefault("enhance_voice", chor["enhance_voice"])
        new_edl["concat"] = concat_cfg
    else:
        for idx, (clip, info, _p) in enumerate(clip_infos):
            dur = max(0.2, float(info.get("duration_s") or 0.0))
            for seg_c in _rule_based_cut_segments(clip, dur, all_silences.get(idx) or [], mode):
                seg_c["_src_idx"] = idx
                seg_c.setdefault("zoom", 1.12 if idx == 0 else (1.15 if idx == len(clip_infos) // 2 else 1.0))
                seg_c.setdefault("speed", 1.0)
                seg_c.setdefault("transition_in", "none" if len(curated_clips) == 0 else "flash")
                seg_c.setdefault("sfx", "impact" if len(curated_clips) == 0 else "whoosh")
                seg_c.setdefault("role", "hook" if len(curated_clips) == 0 else "buildup")
                seg_c.setdefault("role_label", "高光混剪" if len(curated_clips) == 0 else f"镜头 #{len(curated_clips) + 1}")
                curated_clips.append(seg_c)
        genre, flt, tr, enh = dir_mod.detect_genre_and_look(str(new_edl.get("title") or ""), all_transcript)
        ai_analysis = {
            "genre": genre,
            "summary": f"多素材混剪（共 {len(clip_infos)} 段原始素材，总长 {total_dur:.1f}s），自动去除静音气口并编排多镜节奏。",
            "edit_strategy": f"对 {len(curated_clips)} 段切片自动施加推镜、闪白转场与冲击音效，并匹配「{flt}」调色。",
            "highlights": [],
            "metrics": {
                "orig_duration_s": round(total_dur, 2),
                "edited_duration_s": round(sum(max(0.1, float(c.get("trim_end", 0)) - float(c.get("trim_start", 0))) for c in curated_clips), 2),
                "cuts_count": len(curated_clips),
                "audio_peaks_count": len(audio_peaks_all),
                "scene_cuts_count": len(scene_cuts_all),
                "motion_peaks_count": len(motion_peaks_all),
                "hook_added": False,
                "llm_engine": llm_engine,
            },
        }
        concat_cfg = dict(new_edl.get("concat") or {})
        concat_cfg.setdefault("filter", flt)
        concat_cfg.setdefault("transition", tr)
        concat_cfg.setdefault("enhance_voice", enh)
        new_edl["concat"] = concat_cfg

    # 按裁剪/重排/变速后的最终 clips 时间轴精确重映射字幕与词级时间戳（毫秒级音画同步）
    remapped_subs: List[Dict[str, Any]] = []
    if per_clip_transcripts and curated_clips:
        out_cursor = 0.0
        for c in curated_clips:
            src_idx = int(c.get("_src_idx", 0))
            cs = float(c.get("trim_start", c.get("start", 0.0)) or 0.0)
            ce = float(c.get("trim_end", c.get("end", cs)) or cs)
            spd = max(0.5, min(2.0, float(c.get("speed") or 1.0)))
            cdur_eff = max(0.0, (ce - cs) / spd)
            c_role = str(c.get("role") or "")
            for s in per_clip_transcripts.get(src_idx) or []:
                ss, se = float(s["start"]), float(s["end"])
                ov_s, ov_e = max(ss, cs), min(se, ce)
                if ov_e - ov_s < 0.08:
                    continue
                kept_words = []
                for w in (s.get("words") or []):
                    ws, we = float(w["start"]), float(w["end"])
                    if we <= cs or ws >= ce:
                        continue
                    kept_words.append({
                        "word": w["word"],
                        "text": w["text"],
                        "start": round(out_cursor + (max(ws, cs) - cs) / spd, 3),
                        "end": round(out_cursor + (min(we, ce) - cs) / spd, 3),
                    })
                txt = "".join(w["word"] for w in kept_words).strip() if kept_words else str(s["text"]).strip()
                if not txt:
                    continue
                is_hook_line = (
                    c_role in ("hook", "climax", "punchline")
                    and (any(q in txt for q in hook_quotes) or any(kw in txt for kw in _EXCITE_WORDS))
                )
                remapped_subs.append({
                    "id": f"sub_{len(remapped_subs) + 1}",
                    "start": round(out_cursor + (ov_s - cs) / spd, 3),
                    "end": round(out_cursor + (ov_e - cs) / spd, 3),
                    "text": txt,
                    "words": kept_words,
                    "is_hook": is_hook_line,
                })
            out_cursor += cdur_eff

    for c in curated_clips:
        c.pop("_src_idx", None)

    if curated_clips:
        new_edl["clips"] = curated_clips
    if ai_analysis:
        new_edl["ai_analysis"] = ai_analysis
    if remapped_subs:
        new_edl["subtitles"] = remapped_subs
    elif all_transcript and not new_edl.get("subtitles"):
        new_edl["subtitles"] = [
            {
                "id": f"sub_{i + 1}",
                "start": s["start"],
                "end": s["end"],
                "text": s["text"],
                "words": s.get("words") or [],
            }
            for i, s in enumerate(all_transcript)
        ]
    new_edl["mode"] = mode

    stages.append({
        "stage": "curate",
        "llm_used": llm_used,
        "fallback_reason": fallback_reason,
        "clips_out": len(new_edl.get("clips") or []),
    })
    _emit(progress_cb, 1.0, "done", "AI 分析编排完成")

    return {
        "ok": True,
        "edl": new_edl,
        "ai_analysis": ai_analysis,
        "transcript": all_transcript,
        "silences": all_silences,
        "asr_used": asr_used,
        "llm_used": llm_used,
        "fallback_reason": fallback_reason,
        "elapsed_s": round(time.monotonic() - t0, 3),
        "stages": stages,
    }


async def synthesize_tts_audio(
    text: str,
    output_path: Union[str, Path],
    voice: str = "zh-CN-XiaoxiaoNeural",
    rate: str = "+0%",
    style_prompt: str = "",
) -> Dict[str, Any]:
    """优先调用小米 MiMo-V2.5-TTS（已配置 Key 时），未配置或异常时自动降级 edge-tts。"""
    clean = str(text or "").strip()
    if not clean:
        raise ValueError("TTS 合成文本不能为空")

    out_p = Path(output_path).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    try:
        from .mimo_tts import synthesize_mimo_tts_audio
        mimo_res = await synthesize_mimo_tts_audio(clean, out_p, voice=voice, style_prompt=style_prompt)
        if mimo_res and mimo_res.get("ok") and float(mimo_res.get("duration_s") or 0.0) > 0.2:
            return mimo_res
    except Exception as exc:
        _log.warning("[auto_edit.ai] 小米 MiMo TTS 失败，自动降级 edge-tts: %s", exc)

    try:
        import edge_tts  # type: ignore
    except Exception as exc:
        raise RuntimeError(f"未安装 edge-tts 依赖: {exc}") from exc

    tmp_p = out_p.with_suffix(out_p.suffix + ".part")

    comm = edge_tts.Communicate(clean, voice=voice, rate=rate)
    words: List[Dict[str, Any]] = []
    audio_bytes = 0

    try:
        with tmp_p.open("wb") as fp:
            async for chunk in comm.stream():
                ctype = chunk.get("type")
                if ctype == "audio":
                    data = chunk.get("data") or b""
                    if data:
                        fp.write(data)
                        audio_bytes += len(data)
                elif ctype == "WordBoundary":
                    offset_ticks = float(chunk.get("offset") or 0.0)
                    dur_ticks = float(chunk.get("duration") or 0.0)
                    w_txt = str(chunk.get("text") or "").strip()
                    if w_txt:
                        st_s = offset_ticks / 10_000_000.0
                        du_s = dur_ticks / 10_000_000.0
                        words.append({
                            "word": w_txt,
                            "text": w_txt,
                            "start": round(st_s, 3),
                            "end": round(st_s + max(0.02, du_s), 3),
                        })

        if audio_bytes <= 0 or not tmp_p.is_file():
            raise RuntimeError("edge-tts 未返回有效音频数据")

        os.replace(str(tmp_p), str(out_p))
        probed = await asyncio.to_thread(probe_media, out_p)
        dur_s = float(probed.get("duration_s") or 0.0)
        return {
            "ok": True,
            "output_path": str(out_p),
            "voice": voice,
            "rate": rate,
            "duration_s": dur_s,
            "duration": dur_s,
            "size_bytes": int(probed.get("size_bytes") or audio_bytes),
            "words": words,
        }
    finally:
        try:
            if tmp_p.is_file():
                tmp_p.unlink()
        except OSError:
            pass


__all__ = ["analyze_project_media", "synthesize_tts_audio"]
