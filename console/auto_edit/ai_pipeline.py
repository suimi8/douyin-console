# -*- coding: utf-8 -*-
"""AI 自动剪辑分析与语音合成管线（Faster-Whisper ASR + 静音检测 + LLM Map-Reduce 高光编排 + Edge-TTS）。"""
from __future__ import annotations

import array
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
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from console.ffmpeg_utils import find_ffmpeg, probe_media, register_cuda_dlls
from . import asr_pool as _asr_pool
from . import clip_guard as _clip_guard
from . import director as dir_mod

_log = logging.getLogger("console.auto_edit.ai_pipeline")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_WHISPER_RUN_LOCK = threading.Lock()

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


_WHISPER_WATERMARK_RE = re.compile(
    r"(?:中文字幕|字幕由|字幕组|字幕|amara\.org|amara|subtitles\s+by|thank\s+you\s+for\s+watching|谢谢观看|感谢观看|请订阅|请点赞关注)",
    re.IGNORECASE,
)
_CHAR_LOOP_PHRASE_RE = re.compile(r"(.{2,12}?)\1{3,}")
_CHAR_LOOP_SINGLE_RE = re.compile(r"(.)\1{5,}")
_NORM_STRIP_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def _norm_asr_text(text: str) -> str:
    return _NORM_STRIP_RE.sub("", str(text or "").strip().lower())


def detect_hallucination_spans(
    segments: Sequence[Dict[str, Any]],
) -> List[Tuple[float, float, str]]:
    """检测 Whisper 复读机幻觉区间：
    1) 周期 1~4 的连续复读句段；
    2) 单句内部字符/短语循环（如同一短语重复 >=4 次）；
    3) 常见 Whisper 水印幻觉（字幕/中文字幕/Amara/Subtitles by 等）。
    返回合并后的 [(start_s, end_s, reason), ...]。"""
    n = len(segments)
    if n == 0:
        return []
    norms = [_norm_asr_text(str(s.get("text") or "")) for s in segments]
    raw_hits: List[Tuple[float, float, str]] = []

    def _span(i0: int, i1: int) -> Tuple[float, float]:
        st = float(segments[i0].get("start") or 0.0)
        en = max(float(segments[k].get("end") or segments[k].get("start") or 0.0) for k in range(i0, i1 + 1))
        return round(st, 3), round(max(st + 0.05, en), 3)

    # 1) 单句水印与单句字符循环
    for i, seg in enumerate(segments):
        txt = str(seg.get("text") or "").strip()
        nt = norms[i]
        if txt and _WHISPER_WATERMARK_RE.search(txt):
            st, en = _span(i, i)
            raw_hits.append((st, en, "watermark"))
        elif nt and (_CHAR_LOOP_PHRASE_RE.search(nt) or _CHAR_LOOP_SINGLE_RE.search(nt)):
            st, en = _span(i, i)
            raw_hits.append((st, en, "char_loop"))

    # 2) 周期 1~4 连续复读句段
    for period in (1, 2, 3, 4):
        i = 0
        min_cycles = 3
        while i + period * min_cycles <= n:
            pat = norms[i : i + period]
            if not all(pat):
                i += 1
                continue
            j = i + period
            while j + period <= n and norms[j : j + period] == pat:
                j += period
            cycles = (j - i) // period
            if cycles >= min_cycles:
                st, en = _span(i, j - 1)
                raw_hits.append((st, en, f"repeat_p{period}"))
                i = j
            else:
                i += 1

    if not raw_hits:
        return []
    raw_hits.sort(key=lambda x: (x[0], x[1]))
    merged: List[Tuple[float, float, str]] = [raw_hits[0]]
    for st, en, reason in raw_hits[1:]:
        p_st, p_en, p_rsn = merged[-1]
        if st <= p_en + 1.0:
            parts = p_rsn.split("+")
            if reason not in parts:
                parts.append(reason)
            merged[-1] = (p_st, max(p_en, en), "+".join(parts))
        else:
            merged.append((st, en, reason))
    return merged


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = max(0.0, min(1.0, float(q))) * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def pcm_has_speech_energy(
    pcm_bytes: bytes,
    sample_rate: int = 16000,
    sample_width: int = 2,
) -> bool:
    """50ms 分块方差初筛：计算 P75 能量与 P90/P10 峰值比，过滤纯静音与平稳底噪。"""
    if not pcm_bytes or sample_width not in (2, 4) or sample_rate <= 0:
        return False
    n_bytes = len(pcm_bytes) - (len(pcm_bytes) % sample_width)
    if n_bytes <= 0:
        return False
    if sample_width == 2:
        arr = array.array("h")
        arr.frombytes(pcm_bytes[:n_bytes])
        scale = 32768.0
    else:
        arr = array.array("f")
        arr.frombytes(pcm_bytes[:n_bytes])
        scale = 1.0
    chunk_len = max(1, int(round(sample_rate * 0.05)))
    total_samples = len(arr)
    n_chunks = total_samples // chunk_len
    if n_chunks < 2:
        return False
    variances: List[float] = []
    for ci in range(n_chunks):
        off = ci * chunk_len
        seg = arr[off : off + chunk_len]
        inv_n = 1.0 / chunk_len
        mean = (sum(seg) * inv_n) / scale
        var = sum(((x / scale) - mean) ** 2 for x in seg) * inv_n
        variances.append(var)
    variances.sort()
    p10 = _percentile(variances, 0.10)
    p75 = _percentile(variances, 0.75)
    p90 = _percentile(variances, 0.90)
    if p75 < 1.5e-5:
        return False
    peak_ratio = p90 / max(p10, 1e-12)
    return peak_ratio >= 2.5


def detect_coverage_gaps(
    segments: Sequence[Dict[str, Any]],
    total_duration_s: float,
    min_gap_s: float = 4.0,
) -> List[Tuple[float, float]]:
    """检测 [0, total_duration_s] 内未被字幕覆盖且时长 >= min_gap_s 的空白缺口区间。"""
    dur = max(0.0, float(total_duration_s or 0.0))
    gap_lim = max(0.1, float(min_gap_s))
    if dur < gap_lim:
        return []
    spans: List[Tuple[float, float]] = []
    for s in segments:
        st = max(0.0, min(dur, float(s.get("start") or 0.0)))
        en = max(st, min(dur, float(s.get("end") or st)))
        if en > st:
            spans.append((st, en))
    if not spans:
        return [(0.0, round(dur, 3))]
    spans.sort()
    merged: List[Tuple[float, float]] = [spans[0]]
    for st, en in spans[1:]:
        if st <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], en))
        else:
            merged.append((st, en))
    gaps: List[Tuple[float, float]] = []
    cursor = 0.0
    for st, en in merged:
        if st - cursor >= gap_lim:
            gaps.append((round(cursor, 3), round(st, 3)))
        cursor = max(cursor, en)
    if dur - cursor >= gap_lim:
        gaps.append((round(cursor, 3), round(dur, 3)))
    return gaps


def bigram_overlap_ratio(a: str, b: str) -> float:
    """双字二元组（character bigram）交叉验真重叠度（Jaccard 系数，范围 [0.0, 1.0]）。"""
    na = _norm_asr_text(a)
    nb = _norm_asr_text(b)
    if not na and not nb:
        return 1.0
    if not na or not nb:
        return 0.0
    if len(na) == 1 or len(nb) == 1:
        return 1.0 if na == nb else 0.0
    ba = {na[i : i + 2] for i in range(len(na) - 1)}
    bb = {nb[i : i + 2] for i in range(len(nb) - 1)}
    union = ba | bb
    return len(ba & bb) / len(union) if union else 0.0


def _extract_pcm_s16le_sync(
    video_path: Union[str, Path],
    start_s: float,
    duration_s: float,
) -> bytes:
    """使用 FFmpeg 抽取指定时间窗的 16kHz 单声道 s16le PCM 字节。"""
    ff_bin = find_ffmpeg()
    p = Path(video_path)
    if not ff_bin or not p.is_file() or duration_s <= 0.1:
        return b""
    cmd = [
        ff_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, float(start_s)):.3f}",
        "-t", f"{max(0.1, float(duration_s)):.3f}",
        "-i", str(p),
        "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-",
    ]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
        return res.stdout if res.returncode == 0 and res.stdout else b""
    except Exception:
        return b""


def _retranscribe_pcm_window(
    model: Any,
    pcm_s16: bytes,
    offset_s: float,
    *,
    vad_filter: bool = True,
) -> List[Dict[str, Any]]:
    """对 16kHz s16le PCM 音频窗执行独立重听（强制 condition_on_previous_text=False）。"""
    if not pcm_s16 or model is None:
        return []
    try:
        import numpy as np  # type: ignore

        audio_f32: Any = np.frombuffer(pcm_s16, dtype=np.int16).astype(np.float32) / 32768.0
        n_samples = int(audio_f32.size)
    except ImportError:
        import array

        samples = array.array("h")
        samples.frombytes(pcm_s16[: (len(pcm_s16) // 2) * 2])
        audio_f32 = [s / 32768.0 for s in samples]
        n_samples = len(audio_f32)
    if n_samples < 1600:
        return []
    segs_iter, _info = model.transcribe(
        audio_f32,
        word_timestamps=True,
        vad_filter=vad_filter,
        condition_on_previous_text=False,
        no_speech_threshold=0.65,
        language="zh",
        initial_prompt="普通话简体中文字幕。",
    )
    out: List[Dict[str, Any]] = []
    for seg in segs_iter:
        txt = str(getattr(seg, "text", "") or "").strip()
        if not txt or _WHISPER_WATERMARK_RE.search(txt):
            continue
        words: List[Dict[str, Any]] = []
        for w in (getattr(seg, "words", None) or []):
            wt = str(getattr(w, "word", "") or "").strip()
            if not wt:
                continue
            words.append({
                "word": wt,
                "text": wt,
                "start": round(offset_s + float(getattr(w, "start", seg.start)), 3),
                "end": round(offset_s + float(getattr(w, "end", seg.end)), 3),
            })
        out.append({
            "start": round(offset_s + float(getattr(seg, "start", 0.0)), 3),
            "end": round(offset_s + float(getattr(seg, "end", 0.0)), 3),
            "text": txt,
            "words": words,
        })
    return out


def recheck_transcript_segments(
    video_path: Union[str, Path],
    segments: Sequence[Dict[str, Any]],
    model: Any,
    total_duration_s: float = 0.0,
    max_rechecks: int = 12,
) -> List[Dict[str, Any]]:
    """Whisper 复读幻觉与空白漏转二次重听自愈（异常时优雅降级保留原转写，绝不阻塞主流程）。"""
    orig = [dict(s) for s in (segments or []) if isinstance(s, dict)]
    if model is None or max_rechecks <= 0:
        return orig
    try:
        cur = list(orig)
        dur = float(total_duration_s or 0.0)
        if dur <= 0.0 and cur:
            dur = max(float(s.get("end") or 0.0) for s in cur)
        budget = int(max_rechecks)

        # 阶段 1：对命中的复读/字符循环/水印幻觉区间切 22s 错位窗重听替换
        hallucinations = detect_hallucination_spans(cur)
        for h_st, h_en, _reason in hallucinations:
            if budget <= 0:
                break
            win_s = max(0.0, h_st - 1.5)
            win_e = min(dur if dur > 0 else (h_en + 22.0), max(h_en + 1.5, win_s + 22.0))
            if win_e - win_s > 22.0:
                win_e = win_s + 22.0
            pcm = _extract_pcm_s16le_sync(video_path, win_s, win_e - win_s)
            budget -= 1
            if not pcm:
                continue
            fresh = _retranscribe_pcm_window(model, pcm, win_s, vad_filter=True)
            # 过滤重听中仍残留的幻觉，仅保留落在 [h_st - 0.5, h_en + 0.5] 的有效句
            fresh_bad = detect_hallucination_spans(fresh)
            clean_fresh = [
                s for s in fresh
                if (s["end"] > h_st - 0.5 and s["start"] < h_en + 0.5)
                and not any(s["start"] < be and bs < s["end"] for bs, be, _ in fresh_bad)
            ]
            kept = [s for s in cur if float(s.get("end") or 0.0) <= h_st or float(s.get("start") or 0.0) >= h_en]
            cur = sorted(kept + clean_fresh, key=lambda x: (float(x.get("start") or 0.0), float(x.get("end") or 0.0)))

        # 阶段 2：对 >=4s 空白段先用 PCM 语音能量初筛，有人声再切 18s 窗重听并交叉验真安全并入
        if dur >= 4.0 and budget > 0:
            gaps = detect_coverage_gaps(cur, dur, min_gap_s=4.0)
            for g_st, g_en in gaps:
                if budget <= 0:
                    break
                cursor = g_st
                while cursor < g_en - 0.5 and budget > 0:
                    seg_len = min(18.0, g_en - cursor)
                    pcm = _extract_pcm_s16le_sync(video_path, cursor, seg_len)
                    if not pcm or not pcm_has_speech_energy(pcm):
                        cursor += seg_len
                        continue
                    budget -= 1
                    recovered = _retranscribe_pcm_window(model, pcm, cursor, vad_filter=False)
                    rec_bad = detect_hallucination_spans(recovered)
                    for rs in recovered:
                        if any(rs["start"] < be and bs < rs["end"] for bs, be, _ in rec_bad):
                            continue
                        if rs["end"] <= g_st or rs["start"] >= g_en:
                            continue
                        # 与相邻已有字幕做 bigram 交叉验真，防止边界重复并入
                        dup = any(
                            abs(float(ex.get("start") or 0.0) - rs["start"]) <= 2.5
                            and bigram_overlap_ratio(str(ex.get("text") or ""), rs["text"]) >= 0.65
                            for ex in cur
                        )
                        if not dup:
                            cur.append(rs)
                    cursor += seg_len
            cur.sort(key=lambda x: (float(x.get("start") or 0.0), float(x.get("end") or 0.0)))
        return cur
    except Exception as exc:
        _log.warning("[auto_edit.ai] recheck_transcript_segments 异常，已优雅降级保留原转写: %s", exc)
        return orig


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

    model_name = (os.environ.get("AUTO_EDIT_WHISPER_MODEL") or "small").strip()
    model = None
    active_spec: Tuple[str, str] = ("cpu", "int8")
    last_err = ""
    allow_download = os.environ.get("AUTO_EDIT_WHISPER_OFFLINE", "").strip().lower() not in ("1", "true", "yes")
    modes = (True, False) if allow_download else (True,)
    for local_only in modes:
        if not local_only:
            os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
        for device, compute_type in (("cuda", "float16"), ("cpu", "int8")):
            try:
                model = _asr_pool.acquire_model(
                    model_name,
                    device=device,
                    compute_type=compute_type,
                    local_files_only=local_only,
                    loader=WhisperModel,
                )
                active_spec = (device, compute_type)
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

        _T2S_DICT = str.maketrans({
            "這": "这", "沒": "没", "死": "死", "傷": "伤", "害": "害", "絕": "绝", "對": "对",
            "夠": "够", "殺": "杀", "碼": "码", "來": "来", "說": "说", "為": "为", "麼": "么",
            "會": "会", "過": "过", "開": "开", "關": "关", "時": "时", "長": "长", "個": "个",
            "們": "们", "發": "发", "動": "动", "車": "车", "門": "门", "電": "电", "點": "点",
            "實": "实", "線": "线", "體": "体", "圖": "图", "樣": "样", "機": "机", "場": "场",
            "區": "区", "報": "报", "條": "条", "數": "数", "問": "问", "題": "题", "經": "经",
            "總": "总", "組": "组", "結": "结", "給": "给", "讓": "让", "變": "变", "轉": "转",
            "進": "进", "選": "选", "邊": "边", "錯": "错", "認": "认", "記": "记", "議": "议",
            "論": "论", "證": "证", "讀": "读", "講": "讲", "誰": "谁", "請": "请", "謝": "谢",
            "該": "该", "談": "谈", "課": "课", "誤": "误", "調": "调", "設": "设", "許": "许",
            "試": "试", "話": "话", "語": "语", "幹": "干", "應": "应", "無": "无", "頭": "头",
            "裡": "里", "後": "后", "萬": "万", "億": "亿", "塊": "块", "錢": "钱", "買": "买",
            "賣": "卖", "貨": "货", "價": "价", "歡": "欢", "樂": "乐", "聽": "听", "見": "见",
            "愛": "爱", "護": "护", "學": "学", "戰": "战", "勝": "胜", "敗": "败", "別": "别",
            "還": "还", "從": "从", "種": "种", "著": "着",
        })
        _HALLUCINATION_RE = re.compile(
            r"^(?:谢谢观看|感谢观看|请订阅|字幕由.+提供|字幕组|请点赞关注|Thank you for watching\.?)$",
            re.IGNORECASE,
        )

        def _run_transcribe(mdl: Any) -> List[Dict[str, Any]]:
            segments_iter, _info = mdl.transcribe(
                audio_input,
                word_timestamps=True,
                vad_filter=True,
                condition_on_previous_text=False,
                no_speech_threshold=0.65,
                language="zh",
                initial_prompt="普通话简体中文字幕。",
            )
            items: List[Dict[str, Any]] = []
            for seg in segments_iter:
                if cancel_event is not None and cancel_event.is_set():
                    break
                txt_raw = str(getattr(seg, "text", "") or "").strip().translate(_T2S_DICT)
                if txt_raw and _HALLUCINATION_RE.match(txt_raw):
                    continue
                words: List[Dict[str, Any]] = []
                for w in (getattr(seg, "words", None) or []):
                    w_txt = str(getattr(w, "word", "") or "").strip().translate(_T2S_DICT)
                    if not w_txt:
                        continue
                    words.append({
                        "word": w_txt,
                        "text": w_txt,
                        "start": round(float(getattr(w, "start", seg.start)), 3),
                        "end": round(float(getattr(w, "end", seg.end)), 3),
                    })
                txt = txt_raw
                if not txt and not words:
                    continue
                items.append({
                    "start": round(float(getattr(seg, "start", 0.0)), 3),
                    "end": round(float(getattr(seg, "end", 0.0)), 3),
                    "text": txt or "".join(x["word"] for x in words),
                    "words": words,
                })
            return items

        def _infer_and_recheck() -> List[Dict[str, Any]]:
            active_model = model
            try:
                out_segs = _run_transcribe(model)
            except Exception as cuda_exc:
                msg_low = str(cuda_exc).lower()
                if any(k in msg_low for k in ("cublas", "cudnn", "cuda", "dll", "gpu")):
                    _log.warning("[auto_edit.ai] Whisper CUDA 推理失败，自动降级 CPU int8 重试: %s", cuda_exc)
                    _asr_pool.invalidate_model(model_name, active_spec[0], active_spec[1])
                    cpu_model = _asr_pool.acquire_model(
                        model_name,
                        device="cpu",
                        compute_type="int8",
                        local_files_only=True,
                        loader=WhisperModel,
                    )
                    active_model = cpu_model
                    out_segs = _run_transcribe(cpu_model)
                else:
                    raise
            if cancel_event is None or not cancel_event.is_set():
                try:
                    dur_est = 0.0
                    if hasattr(audio_input, "size") and isinstance(getattr(audio_input, "size", None), int):
                        dur_est = float(audio_input.size) / 16000.0
                    out_segs = recheck_transcript_segments(media_path, out_segs, active_model, total_duration_s=dur_est)
                except Exception as rc_exc:
                    _log.warning("[auto_edit.ai] ASR 二次重听自愈异常，保留原转写: %s", rc_exc)
            return out_segs

        out = _asr_pool.run_serialized(_infer_and_recheck)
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
            txt_clean = re.sub(r"[\s,，、。.;；:：]+$", "", txt).strip()
            txt_clean = txt_clean.replace(",", " ").replace("，", " ")
            txt_clean = re.sub(r"\s{2,}", " ", txt_clean).strip()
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
    blocked_spans = _clip_guard.build_blocked_spans(transcript)
    safe_transcript = _clip_guard.filter_transcript_for_llm(transcript, blocked_spans)

    # Map 阶段：当口播文本较长时按块压缩摘要（仅发送带 1-based 编号且已剔除隐私/禁区的字幕）
    chunk_size = 25
    chunks = [safe_transcript[i:i + chunk_size] for i in range(0, len(safe_transcript), chunk_size)]
    mapped_notes: List[str] = []

    if len(chunks) > 1:
        for idx, ch in enumerate(chunks[:8]):
            lines = [f"[#{s['idx']} {s['start']:.1f}s-{s['end']:.1f}s] {s['text']}" for s in ch]
            try:
                resp, _meta = await router.chat_json(
                    [
                        {
                            "role": "system",
                            "content": (
                                "你是短视频高光剪辑编导。请从给定编号口播片段中挑出最有信息密度与情绪钩子的字幕索引区间，"
                                "严格返回 JSON: {\"highlights\": [{\"start_idx\": 1, \"end_idx\": 3, \"reason\": \"...\"}]}"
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
        for s in safe_transcript:
            mapped_notes.append(f"[#{s['idx']} {s['start']:.1f}s-{s['end']:.1f}s] {s['text']}")

    reduce_prompt = (
        f"目标平台: {platform}，剪辑模式: {mode}，原始总时长: {total_dur:.1f}s，原工程标题: {existing_title or '未命名'}。\n"
        f"请基于以下带编号的口播素材编排最终高光片段（优先使用字幕编号 start_idx/end_idx）与三段式顶部横幅标题，严格输出 JSON：\n"
        f"{{\"banner_title\": \"不超过16字的爆款主标题\", \"banner_subtitle\": \"不超过18字的副标题\", "
        f"\"segments\": [{{\"start_idx\": 1, \"end_idx\": 3, \"reason\": \"高光理由\"}}]}}\n\n"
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
            raw_segs = result.get("segments")
            if isinstance(raw_segs, list) and transcript:
                result = dict(result)
                result["segments"] = _clip_guard.ground_and_filter_segments(
                    raw_segs, transcript, blocked_spans
                )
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

    # 2) 优先使用融合版 LiveClip 引擎（参考 AIXKOM 索引接地架构：AI 只选 1-based 行号，时间 100% 由原始 Whisper 回溯）
    _emit(progress_cb, 0.65, "curate", "正在用融合版 LiveClip 引擎筛选完整高光事件")
    curated_clips: List[Dict[str, Any]] = []
    hook_quotes: List[str] = []
    ai_analysis: Dict[str, Any] = {}
    llm_plan: Optional[Dict[str, Any]] = None
    llm_engine = "local_fallback"
    llm_used = False
    fallback_reason = ""
    if len(clip_infos) == 1 and (per_clip_transcripts.get(0) or []):
        try:
            from .liveclip_engine import select_liveclip_events
            base_clip_lc, info_lc, _p_lc = clip_infos[0]
            dmk_lc = _load_segment_danmaku_offsets(base_clip_lc)
            lc_res = await select_liveclip_events(
                base_clip=base_clip_lc,
                transcript=per_clip_transcripts.get(0) or [],
                max_dur=max(0.2, float(info_lc.get("duration_s") or 0.0)),
                title=str(new_edl.get("title") or ""),
                mode=mode,
                owner_id=owner_id,
                danmaku_pts=dmk_lc,
                video_path=_p_lc,
                motion_peaks=motion_peaks_all,
            )
            if lc_res.get("ok") and lc_res.get("clips"):
                # 回写 AI 上下文字幕精校（彻底消除 ABC瞄了/大冒兴/Tm 等同音错字）
                lc_fixes = lc_res.get("subtitle_fixes") if isinstance(lc_res.get("subtitle_fixes"), dict) else {}
                per0 = per_clip_transcripts.get(0) or []
                for fk, fv in lc_fixes.items():
                    try:
                        idx_1 = int(str(fk).lstrip("#").strip())
                    except ValueError:
                        continue
                    fixed_t = re.sub(r"[\s,，、。.;；:：]+$", "", str(fv or "").strip()).strip()
                    if 1 <= idx_1 <= len(per0) and fixed_t and len(fixed_t) <= 36:
                        per0[idx_1 - 1]["text"] = fixed_t
                        per0[idx_1 - 1]["words"] = []
                curated_clips = lc_res["clips"]
                ai_analysis = lc_res.get("ai_analysis") or {}
                if lc_res.get("publish_meta"):
                    new_edl["publish_meta"] = lc_res["publish_meta"]
                llm_engine = str(lc_res.get("engine") or "liveclip")
                llm_used = llm_engine.startswith("liveclip:")
                # 9:16 竖屏三段式开启顶部毛玻璃区爆款标题（绝不挡中间主画面）；横屏模式保持关闭避免撞字
                b_cfg = dict(new_edl.get("banner") or {})
                is_portrait_three = (
                    str(new_edl.get("aspect_ratio") or "").strip() == "9:16"
                    or str(new_edl.get("reframe_mode") or "").strip().lower() == "three_stage"
                )
                if is_portrait_three:
                    pm_lc = lc_res.get("publish_meta") if isinstance(lc_res.get("publish_meta"), dict) else {}
                    tags_lc = pm_lc.get("hashtags") if isinstance(pm_lc.get("hashtags"), list) else []
                    b_cfg["enabled"] = True
                    b_cfg["title"] = str(pm_lc.get("title") or new_edl.get("title") or "高光时刻")[:24]
                    b_cfg["subtitle"] = " · ".join(f"#{str(x).lstrip('#')}" for x in tags_lc[:3] if str(x).strip()) or "AI 高能精剪"
                else:
                    b_cfg["enabled"] = False
                new_edl["banner"] = b_cfg
                c_cfg = dict(new_edl.get("concat") or {})
                c_cfg["filter"] = c_cfg.get("filter") or "concat.contrast-pop"
                c_cfg.setdefault("enhance_voice", True)
                new_edl["concat"] = c_cfg
                _log.info("[auto_edit.ai] LiveClip selected %d grounded event clips via %s (blocked=%s)", len(curated_clips), llm_engine, lc_res.get("blocked_count"))
        except Exception as lc_exc:
            _log.warning("[auto_edit.ai] LiveClip engine skipped, falling back: %s", lc_exc)

    if not curated_clips:
        blocked_spans = _clip_guard.build_blocked_spans(all_transcript) if all_transcript else []
        safe_transcript = _clip_guard.filter_transcript_for_llm(all_transcript, blocked_spans) if blocked_spans else all_transcript
        dmk_pts = _load_segment_danmaku_offsets(clip_infos[0][0]) if len(clip_infos) == 1 else []
        dmk_peaks = sorted({round(rel, 1) for rel, w in dmk_pts if w >= 2.0})[:12]
        llm_plan, llm_engine, llm_err = await dir_mod.call_director_llm(
            title=str(new_edl.get("title") or ""),
            platform=platform,
            mode=mode,
            total_dur=total_dur,
            transcript=safe_transcript,
            audio_peaks=audio_peaks_all,
            scene_cuts=scene_cuts_all,
            motion_peaks=motion_peaks_all,
            danmaku_peaks=dmk_peaks,
            owner_id=owner_id,
            project_id=project_id,
        )
        llm_used = llm_plan is not None
        fallback_reason = "" if llm_used else llm_err

        # 2.5) 若 AI 返回了字幕同音错别字校对（subtitle_fixes），回写到原始字幕并清掉逐字残词
        raw_fixes = (llm_plan or {}).get("subtitle_fixes") if isinstance(llm_plan, dict) else None
        if isinstance(raw_fixes, dict) and all_transcript:
            for k, v in raw_fixes.items():
                try:
                    idx_1 = int(str(k).lstrip("#").strip())
                except ValueError:
                    continue
                fixed_txt = re.sub(r"[\s,，、。.;；:：]+$", "", str(v or "").strip()).strip()
                if 1 <= idx_1 <= len(all_transcript) and fixed_txt and len(fixed_txt) <= 36:
                    seg_obj = all_transcript[idx_1 - 1]
                    seg_obj["text"] = fixed_txt
                    seg_obj["words"] = []
                    ci = int(seg_obj.get("clip_index", 0))
                    per_list = per_clip_transcripts.get(ci) or []
                    for ps in per_list:
                        if abs(float(ps.get("start", -9)) - float(seg_obj.get("start", -1))) < 0.06:
                            ps["text"] = fixed_txt
                            ps["words"] = []
                            break

    # 3) 若 LiveClip 未接管，则走原导演/多素材回退路径
    if curated_clips:
        pass
    elif len(clip_infos) == 1:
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
        if chor.get("publish_meta"):
            new_edl["publish_meta"] = chor["publish_meta"]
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
        # 多素材混剪：优先采用 LLM 导演编排（banner_title/segments/hook_quotes），
        # 把绝对时间轴片段映射回素材内裁剪点；LLM 未给出可用片段时，
        # 每段素材用「语速密度+热词+弹幕峰值」挑选最精彩 45s 窗口。
        # 不再退化为「去静音全保留」的规则连播。
        clip_offsets: List[float] = []
        _off = 0.0
        for _ci, (_bc, _binf, _bp) in enumerate(clip_infos):
            clip_offsets.append(_off)
            _off += max(0.2, float(_binf.get("duration_s") or 0.0))
        target_total_s = 150.0
        _ROLE_LABEL = {
            "hook": "倒叙钩子", "setup": "背景铺垫", "buildup": "节奏推进",
            "climax": "高潮爆发", "punchline": "金句点睛", "ending": "收尾",
        }
        plan_segments = []
        for s in ((llm_plan or {}).get("segments") or []):
            if not isinstance(s, dict):
                continue
            _ss = max(0.0, float(s.get("start") or 0.0))
            _se = float(s.get("end") or 0.0)
            if _se - _ss < 1.5:
                continue
            plan_segments.append({
                "start": _ss,
                "end": _se,
                "role": str(s.get("role") or "buildup").strip().lower(),
                "reason": str(s.get("reason") or "").strip(),
            })
        # 保留倒叙 hook 在首位，其余片段按时间正序排列
        hook_segs = [x for x in plan_segments if x["role"] == "hook"]
        other_segs = sorted([x for x in plan_segments if x["role"] != "hook"], key=lambda x: x["start"])
        plan_segments = hook_segs + other_segs
        used_total = 0.0
        if plan_segments:
            for seg in plan_segments:
                if used_total >= target_total_s:
                    break
                s_idx = None
                for _ci, _co in enumerate(clip_offsets):
                    _cd = max(0.2, float(clip_infos[_ci][1].get("duration_s") or 0.0))
                    if _co <= seg["start"] < _co + _cd:
                        s_idx = _ci
                        break
                if s_idx is None:
                    continue
                base_c, info_c, _p = clip_infos[s_idx]
                c_dur = max(0.2, float(info_c.get("duration_s") or 0.0))
                ts = max(0.0, seg["start"] - clip_offsets[s_idx])
                te = min(c_dur, seg["end"] - clip_offsets[s_idx])
                if te - ts < 1.5:
                    continue
                c = dict(base_c)
                c["id"] = f"{base_c.get('id') or 'clip'}_llm{len(curated_clips) + 1}"
                c["trim_start"] = round(ts, 3)
                c["trim_end"] = round(te, 3)
                c["start"] = c["trim_start"]
                c["end"] = c["trim_end"]
                c["_src_idx"] = s_idx
                c["zoom"] = 1.12
                c["speed"] = 1.0
                c["transition_in"] = "none" if not curated_clips else "flash"
                c["sfx"] = "impact" if seg["role"] in ("hook", "climax", "punchline") else "whoosh"
                c["role"] = seg["role"] if seg["role"] in _ROLE_LABEL else "buildup"
                c["role_label"] = _ROLE_LABEL.get(c["role"], "节奏推进")
                used_total += te - ts
                curated_clips.append(c)
        if not curated_clips:
            for idx, (clip, info, _p) in enumerate(clip_infos):
                dur = max(0.2, float(info.get("duration_s") or 0.0))
                seg_c = await asyncio.to_thread(
                    _select_speech_highlight_window, clip, dur, per_clip_transcripts.get(idx) or [], 45.0,
                )
                seg_c["_src_idx"] = idx
                seg_c["zoom"] = 1.12
                seg_c["speed"] = 1.0
                seg_c["transition_in"] = "none" if not curated_clips else "flash"
                seg_c["sfx"] = "impact" if not curated_clips else "whoosh"
                seg_c["role"] = "hook" if not curated_clips else "buildup"
                seg_c["role_label"] = _ROLE_LABEL.get(seg_c["role"], "节奏推进")
                curated_clips.append(seg_c)
        hook_quotes = [str(x).strip() for x in ((llm_plan or {}).get("hook_quotes") or []) if str(x).strip()][:3]
        banner_title = str((llm_plan or {}).get("banner_title") or "").strip()[:20] or (str(new_edl.get("title") or "").strip()[:20] or "直播高光精选")
        banner_sub = str((llm_plan or {}).get("banner_subtitle") or "").strip()[:26] or (f"{len(curated_clips)}段AI精剪 · 高能混剪" if curated_clips else "AI 高光混剪")
        if curated_clips:
            new_edl["banner"] = {"enabled": True, "title": banner_title, "subtitle": banner_sub}
        genre, flt, tr, enh = dir_mod.detect_genre_and_look(str(new_edl.get("title") or ""), all_transcript)
        ai_analysis = {
            "genre": genre,
            "summary": (
                f"多素材混剪（共 {len(clip_infos)} 段原始素材，总长 {total_dur:.1f}s），"
                + (f"AI 导演编排 {len(curated_clips)} 个高光片段并生成爆款标题条。" if plan_segments else f"每段素材自动挑选语速/热词/弹幕峰值最精彩窗口，共 {len(curated_clips)} 段。")
            ),
            "edit_strategy": (
                f"LLM 导演编排 {len(curated_clips)} 段高光（hook/climax 角色化节奏 + 顶部爆款标题条 + 推镜闪白音效），匹配「{flt}」调色。"
                if plan_segments else
                f"每段素材挑选最精彩 45s 窗口共 {len(curated_clips)} 段，匹配「{flt}」调色。"
            ),
            "highlights": [
                {"start": seg["start"], "end": seg["end"], "reason": seg["reason"]}
                for seg in plan_segments[:12]
            ],
            "metrics": {
                "orig_duration_s": round(total_dur, 2),
                "edited_duration_s": round(sum(max(0.1, float(c.get("trim_end", 0)) - float(c.get("trim_start", 0))) for c in curated_clips), 2),
                "cuts_count": len(curated_clips),
                "audio_peaks_count": len(audio_peaks_all),
                "scene_cuts_count": len(scene_cuts_all),
                "motion_peaks_count": len(motion_peaks_all),
                "hook_added": any(c.get("role") == "hook" for c in curated_clips),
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
                txt = re.sub(r"[\s,，、。.;；:：]+$", "", txt).strip()
                txt = re.sub(r"\s{2,}", " ", txt.replace(",", " ").replace("，", " ")).strip()
                if not txt:
                    continue
                st_mapped = round(out_cursor + (ov_s - cs) / spd, 3)
                en_mapped = round(out_cursor + (ov_e - cs) / spd, 3)
                # 丢弃切点腰斩产生的单字孤立残片（如倒叙切口里的「先」）
                if len(txt) <= 1 and (en_mapped - st_mapped) < 0.65:
                    continue
                # 合并紧邻过短断尾残片（如 ≤2 字且间隔 ≤0.30s），避免词语被拦腰切开
                if (
                    remapped_subs
                    and len(txt) <= 2
                    and (st_mapped - float(remapped_subs[-1]["end"])) <= 0.30
                    and len(str(remapped_subs[-1]["text"]) + txt) <= 15
                ):
                    remapped_subs[-1]["text"] = str(remapped_subs[-1]["text"]) + txt
                    remapped_subs[-1]["end"] = max(float(remapped_subs[-1]["end"]), en_mapped)
                    remapped_subs[-1]["words"] = list(remapped_subs[-1].get("words") or []) + kept_words
                    continue
                # 严格防相邻字幕时间戳重叠
                if remapped_subs and st_mapped < float(remapped_subs[-1]["end"]) + 0.02:
                    remapped_subs[-1]["end"] = round(max(float(remapped_subs[-1]["start"]) + 0.12, st_mapped - 0.02), 3)
                is_hook_line = (
                    c_role in ("hook", "climax", "punchline")
                    and (any(q in txt for q in hook_quotes) or any(kw in txt for kw in _EXCITE_WORDS))
                )
                emph_words = [kw for kw in _EXCITE_WORDS if kw in txt][:2]
                num_hits = re.findall(r"\d+(?:\.\d+)?[%万亿倍元块秒分]?", txt)
                for nh in num_hits[:2]:
                    if nh not in emph_words:
                        emph_words.append(nh)
                red_hits = [rw for rw in ("绝对", "千万别", "暴跌", "翻车", "离谱", "血亏", "拉满", "绝杀") if rw in txt][:2]
                remapped_subs.append({
                    "id": f"sub_{len(remapped_subs) + 1}",
                    "start": st_mapped,
                    "end": min(round(st_mapped + 3.6, 3), max(round(st_mapped + 0.18, 3), en_mapped)),
                    "text": txt,
                    "words": kept_words,
                    "is_hook": is_hook_line,
                    "emphasis": emph_words,
                    "red_words": red_hits,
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


__all__ = [
    "analyze_project_media",
    "synthesize_tts_audio",
    "detect_hallucination_spans",
    "pcm_has_speech_energy",
    "detect_coverage_gaps",
    "bigram_overlap_ratio",
    "recheck_transcript_segments",
]
