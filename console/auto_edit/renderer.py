# -*- coding: utf-8 -*-
"""EDL 自动剪辑核心渲染引擎（适配 FFmpeg 9.0.2，两段式归一化 + 硬编自动降级 + 原子落盘）。"""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from console.ffmpeg_utils import (
    detect_video_encoders,
    probe_media,
    run_ffmpeg_with_progress,
)
from .ass_builder import generate_ass_file
from .banner import render_top_banner_png
from .concat_bridge import (
    get_concat_sidecar,
    render_edl_with_concat,
    resolve_output_dimensions,
)
from .process_guard import (
    compute_segment_fingerprint,
    detect_leading_picture_gap,
    ensure_disk_headroom,
    find_reusable_segment,
    safe_local_input_flags,
    verify_rendered_mp4,
)

_log = logging.getLogger("console.auto_edit.renderer")


def _even(val: int, minimum: int = 16) -> int:
    v = max(minimum, int(val))
    return v if v % 2 == 0 else v - 1


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _emit_progress(
    cb: Optional[Callable[..., Any]],
    pct: float,
    stage: str,
    message: str = "",
) -> None:
    if cb is None:
        return
    clamped = max(0.0, min(1.0, float(pct)))
    try:
        cb(clamped, stage, message)
    except TypeError:
        try:
            cb(clamped, {"stage": stage, "message": message})
        except Exception:
            pass
    except Exception:
        pass


def _encoder_args(encoder: str, quality: str) -> List[str]:
    is_proxy = str(quality or "proxy").strip().lower() == "proxy"
    if encoder == "h264_nvenc":
        return [
            "-c:v", "h264_nvenc",
            "-preset", "p1" if is_proxy else "p4",
            "-rc", "vbr",
            "-cq", "28" if is_proxy else "23",
            "-b:v", "0",
        ]
    if encoder == "h264_qsv":
        return [
            "-c:v", "h264_qsv",
            "-global_quality", "28" if is_proxy else "23",
        ]
    if encoder == "h264_amf":
        return [
            "-c:v", "h264_amf",
            "-rc", "cqp",
            "-qp_i", "28" if is_proxy else "23",
            "-qp_p", "28" if is_proxy else "23",
        ]
    return [
        "-c:v", "libx264",
        "-preset", "ultrafast" if is_proxy else "veryfast",
        "-crf", "26" if is_proxy else "21",
    ]


def _build_reframe_vfilter(
    mode: str,
    width: int,
    height: int,
    fps: float,
    *,
    zoom: float = 1.0,
    speed: float = 1.0,
    transition_in: str = "",
) -> str:
    m = str(mode or "blur_bg").strip().lower()
    fps_s = f"{fps:.3f}".rstrip("0").rstrip(".")
    z = max(1.0, min(1.6, float(zoom or 1.0)))
    spd = max(0.5, min(2.0, float(speed or 1.0)))
    tin = str(transition_in or "").strip().lower()

    pre = f"setpts=PTS/{spd:.4f}," if abs(spd - 1.0) > 0.01 else ""
    post_fx = ""
    if tin == "flash":
        post_fx = ",fade=t=in:st=0:d=0.18:color=white"
    elif tin == "fade":
        post_fx = ",fade=t=in:st=0:d=0.20:color=black"

    if m == "crop_fill":
        zw, zh = _even(int(round(width * z))), _even(int(round(height * z)))
        return (
            f"[0:v]{pre}scale={zw}:{zh}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps={fps_s}{post_fx},format=yuv420p[vout]"
        )
    if m == "fit_black":
        return (
            f"[0:v]{pre}scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"setsar=1,fps={fps_s}{post_fx},format=yuv420p[vout]"
        )
    if m == "three_stage":
        # 爆款 9:16 竖屏三段式：高级深色毛玻璃模糊背景 + 中间 100% 完整原画（绝不裁切）+ 精致暗金微边框
        mid_max_h = _even(max(64, int(round(height * 0.44))))
        fg_chain = (
            f"[fg]scale={width - 16}:{mid_max_h}:force_original_aspect_ratio=decrease,"
            f"eq=contrast=1.05:saturation=1.10,pad=iw+8:ih+8:4:4:color=0xffd84d@0.65,setsar=1[fg_out];"
        )
        return (
            f"[0:v]{pre}split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},gblur=sigma=32,eq=brightness=-0.34:saturation=0.82,setsar=1[bg_out];"
            f"{fg_chain}"
            f"[bg_out][fg_out]overlay=(W-w)/2:(H-h)/2,fps={fps_s}{post_fx},format=yuv420p[vout]"
        )
    # 默认 blur_bg：高斯模糊背景 + 前景等比居中叠加
    return (
        f"[0:v]{pre}split=2[bg][fg];"
        f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},gblur=sigma=24,eq=brightness=-0.08:saturation=1.1,setsar=1[bg_out];"
        f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease,setsar=1[fg_out];"
        f"[bg_out][fg_out]overlay=(W-w)/2:(H-h)/2,fps={fps_s}{post_fx},format=yuv420p[vout]"
    )


def _normalize_single_clip(
    clip: Dict[str, Any],
    idx: int,
    tmp_dir: Path,
    *,
    width: int,
    height: int,
    fps: float,
    default_reframe: str,
    cancel_event: Optional[threading.Event],
    on_clip_progress: Optional[Callable[[float], None]] = None,
) -> Tuple[Path, float]:
    raw_src = clip.get("source") or clip.get("path") or clip.get("src") or ""
    src_path = Path(str(raw_src))
    if not src_path.is_file():
        raise FileNotFoundError(f"素材片段 #{idx + 1} 不存在: {src_path}")

    info = probe_media(src_path)
    if not info.get("ok"):
        raise RuntimeError(f"素材片段 #{idx + 1} 探测失败: {info.get('error') or src_path}")

    src_dur = max(0.1, float(info.get("duration_s") or 0.0))
    trim_start = max(0.0, _safe_float(clip.get("trim_start", clip.get("start", 0.0)), 0.0))
    raw_end = clip.get("trim_end", clip.get("end", 0.0))
    trim_end = _safe_float(raw_end, 0.0)
    if trim_end <= trim_start or trim_end > src_dur + 0.05:
        trim_end = src_dur

    gap_start = detect_leading_picture_gap(src_path, trim_start)
    if gap_start is not None and gap_start > trim_start and gap_start < trim_end - 0.1:
        _log.info(
            "[auto_edit.renderer] clip #%d leading picture gap: shift %.3fs -> %.3fs",
            idx + 1, trim_start, gap_start,
        )
        trim_start = gap_start
    clip_dur = max(0.1, trim_end - trim_start)

    reframe_mode = str(clip.get("reframe_mode") or default_reframe or "blur_bg").strip().lower()
    volume = max(0.0, min(4.0, _safe_float(clip.get("volume", 1.0), 1.0)))
    zoom = max(1.0, min(1.6, _safe_float(clip.get("zoom", 1.0), 1.0)))
    speed = max(0.5, min(2.0, _safe_float(clip.get("speed", 1.0), 1.0)))
    transition_in = str(clip.get("transition_in") or "").strip().lower()
    sfx = str(clip.get("sfx") or "").strip().lower()

    vfilter = _build_reframe_vfilter(
        reframe_mode, width, height, fps,
        zoom=zoom, speed=speed, transition_in=transition_in,
    )
    out_clip = tmp_dir / f"norm_{idx:03d}.mov"
    seg_fp = compute_segment_fingerprint(
        src_path,
        trim_start,
        trim_end,
        f"{width}x{height}@{fps:.3f}|{reframe_mode}|v={volume:.3f}|z={zoom:.3f}|s={speed:.3f}|{transition_in}|{sfx}|pcm48k",
    )
    reusable = find_reusable_segment(out_clip, seg_fp)
    if reusable is not None:
        norm_info = probe_media(reusable)
        actual_dur = float(norm_info.get("duration_s") or (clip_dur / speed))
        return reusable, max(0.1, actual_dur)

    cmd: List[str] = ["-y", *safe_local_input_flags()]
    if trim_start > 0.001:
        cmd.extend(["-ss", f"{trim_start:.3f}"])
    cmd.extend(["-t", f"{clip_dur:.3f}", "-i", str(src_path)])

    eff_dur = max(0.1, clip_dur / speed)
    has_audio = bool(info.get("has_audio"))
    if has_audio:
        afilter = (
            "[0:a]aresample=48000:async=1:first_pts=0,"
            "aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=stereo"
        )
        if abs(speed - 1.0) > 0.01:
            afilter += f",atempo={speed:.4f}"
        if abs(volume - 1.0) > 0.001:
            afilter += f",volume={volume:.3f}"
        if eff_dur > 0.2:
            afilter += f",afade=t=in:d=0.03,afade=t=out:st={max(0.0, eff_dur - 0.04):.3f}:d=0.04"
        afilter += "[abase]"
        sfx_base_idx = 1
    else:
        cmd.extend([
            "-f", "lavfi",
            "-t", f"{eff_dur:.3f}",
            "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
        ])
        afilter = "[1:a]aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=stereo[abase]"
        sfx_base_idx = 2

    if sfx in ("impact", "ding", "whoosh"):
        if sfx == "ding":
            expr = "0.28*sin(2*PI*1046.5*t)*exp(-10*t)+0.18*sin(2*PI*1567.98*t)*exp(-14*t)"
        elif sfx == "whoosh":
            expr = "0.22*(random(0)*2-1)*sin(PI*t/0.25)*exp(-4*t)"
        else:
            expr = "0.38*sin(2*PI*(120-70*t)*t)*exp(-9*t)+0.16*sin(2*PI*660*t)*exp(-16*t)"
        cmd.extend(["-f", "lavfi", "-t", "0.32", "-i", f"aevalsrc={expr}:s=48000:c=stereo"])
        afilter += (
            f";[{sfx_base_idx}:a]aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=stereo[asfx];"
            "[abase][asfx]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[aout]"
        )
    else:
        afilter += ";[abase]anull[aout]"

    filter_complex = f"{vfilter};{afilter}"
    cmd.extend([
        "-filter_complex", filter_complex,
        "-map", "[vout]",
        "-map", "[aout]",
        "-fps_mode", "cfr",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-c:a", "pcm_s16le",
        "-ar", "48000",
        "-ac", "2",
        "-metadata", f"comment={seg_fp}",
        "-shortest",
        str(out_clip),
    ])

    def _p(pct: float, _kv: Dict[str, str]) -> None:
        if on_clip_progress is not None:
            on_clip_progress(pct)

    rc, err = run_ffmpeg_with_progress(
        cmd,
        cwd=tmp_dir,
        duration_s=clip_dur,
        on_progress=_p,
        cancel_event=cancel_event,
        timeout_s=600.0,
    )
    if rc != 0 or not out_clip.is_file():
        raise RuntimeError(f"片段 #{idx + 1} 归一化失败 (rc={rc}): {err}")

    norm_info = probe_media(out_clip)
    actual_dur = float(norm_info.get("duration_s") or clip_dur)
    return out_clip, max(0.1, actual_dur)


def _resolve_audio_ref(cfg: Any) -> Optional[Path]:
    if not isinstance(cfg, dict):
        return None
    if cfg.get("enabled") is False:
        return None
    for key in ("path", "source", "src", "file_path"):
        val = cfg.get(key)
        if val:
            p = Path(str(val))
            if p.is_file():
                return p
    return None


def render_edl_project(
    edl: Dict[str, Any],
    output_path: Union[str, Path],
    work_dir: Optional[Union[str, Path]] = None,
    quality: str = "proxy",
    progress_cb: Optional[Callable[..., Any]] = None,
    cancel_event: Optional[threading.Event] = None,
    force_software: bool = False,
) -> Dict[str, Any]:
    """将 EDL 工程渲染为目标 MP4（两段式归一化 + 横幅/字幕 + 音轨混音 + 原子落盘）。"""
    t0 = time.monotonic()
    if not isinstance(edl, dict):
        raise ValueError("EDL 配置必须为字典")

    raw_clips = edl.get("clips") or []
    if not isinstance(raw_clips, list):
        raise ValueError("EDL 缺少可渲染的 clips 列表")
    clips = [
        c for c in raw_clips
        if isinstance(c, dict) and not c.get("deleted") and c.get("enabled") is not False
    ]
    if not clips:
        raise ValueError("EDL 中没有保留的有效片段（请至少保留 1 个视频片段）")

    ensure_disk_headroom(output_path, min_mb=512)

    q = str(quality or edl.get("quality") or "proxy").strip().lower()
    is_proxy = q in ("proxy", "proxy_540p", "540p", "low")
    width, height, resolved_aspect, default_reframe = resolve_output_dimensions(edl, clips, q)
    fps = max(10.0, min(60.0, _safe_float(edl.get("fps") or (edl.get("canvas") or {}).get("fps") or 30.0, 30.0)))
    platform = str(edl.get("platform") or "douyin").strip().lower()

    engine_pref = str(
        edl.get("engine") or (edl.get("concat") or {}).get("engine") or "auto"
    ).strip().lower()
    use_concat = (
        not force_software
        and engine_pref in ("auto", "concat", "concat_gpu")
        and get_concat_sidecar().is_available()
    )
    if use_concat:
        try:
            return render_edl_with_concat(
                edl,
                output_path,
                work_dir=work_dir,
                quality=q,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
            )
        except Exception as concat_exc:
            if cancel_event is not None and cancel_event.is_set():
                raise
            if engine_pref in ("concat", "concat_gpu"):
                raise
            _log.warning("[auto_edit.renderer] Concat GPU 渲染降级至 FFmpeg: %s", concat_exc)
            _emit_progress(progress_cb, 0.02, "fallback_ffmpeg", "Concat 引擎回退至 FFmpeg 兼容渲染")

    out_p = Path(output_path).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    part_p = out_p.with_name(f"{out_p.stem}.{uuid.uuid4().hex[:8]}.part.mp4")

    owns_work_dir = work_dir is None
    if work_dir is not None:
        base_work = Path(work_dir).resolve()
        base_work.mkdir(parents=True, exist_ok=True)
        tmp_dir = base_work / f".ae_tmp_{uuid.uuid4().hex[:8]}"
        tmp_dir.mkdir(parents=True, exist_ok=True)
    else:
        tmp_dir = Path(tempfile.mkdtemp(prefix="auto_edit_render_"))

    stages: List[Dict[str, Any]] = []
    fallback_used = False
    used_encoder = "libx264"

    try:
        # ------------------------------------------------------------------ Stage 1: 异构片段归一化
        s1_t0 = time.monotonic()
        _emit_progress(progress_cb, 0.02, "normalize", f"开始归一化 {len(clips)} 个素材片段")
        norm_clips: List[Path] = []
        total_dur = 0.0

        for idx, clip in enumerate(clips):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("任务已取消")
            base_pct = 0.02 + 0.43 * (idx / len(clips))
            span_pct = 0.43 / len(clips)

            def _clip_cb(p: float, _b: float = base_pct, _s: float = span_pct, _i: int = idx) -> None:
                _emit_progress(
                    progress_cb,
                    _b + _s * p,
                    "normalize",
                    f"正在归一化片段 {_i + 1}/{len(clips)}",
                )

            norm_path, clip_dur = _normalize_single_clip(
                clip,
                idx,
                tmp_dir,
                width=width,
                height=height,
                fps=fps,
                default_reframe=default_reframe,
                cancel_event=cancel_event,
                on_clip_progress=_clip_cb,
            )
            norm_clips.append(norm_path)
            total_dur += clip_dur

        stages.append({
            "stage": "normalize",
            "clips": len(norm_clips),
            "duration_s": round(time.monotonic() - s1_t0, 3),
        })

        # ------------------------------------------------------------------ Stage 2: 准备字幕与顶部横幅
        s2_t0 = time.monotonic()
        _emit_progress(progress_cb, 0.48, "prepare_overlays", "生成字幕与视觉叠加层")

        raw_subtitles = edl.get("subtitles") or []
        subtitles = [
            s for s in raw_subtitles
            if isinstance(s, dict) and not s.get("deleted") and s.get("enabled") is not False
        ] if isinstance(raw_subtitles, list) else []
        ass_rel_name: Optional[str] = None
        chapter_items: List[Dict[str, Any]] = []
        _ch_cur = 0.0
        for _c in clips:
            _cs = float(_c.get("trim_start", _c.get("start", 0.0)) or 0.0)
            _ce = float(_c.get("trim_end", _c.get("end", _cs)) or _cs)
            _cd = max(0.1, _ce - _cs)
            _ct = str(_c.get("callout") or "").strip()
            if _ct:
                chapter_items.append({"start": round(_ch_cur + 0.08, 2), "end": round(_ch_cur + min(2.2, _cd * 0.7), 2), "text": _ct})
            _ch_cur += _cd
        if subtitles or chapter_items:
            ass_path = tmp_dir / "subtitles.ass"
            sub_style = dict(edl.get("subtitle_style_cfg") or {}) if isinstance(edl.get("subtitle_style_cfg"), dict) else {}
            sub_style.setdefault("style", str(edl.get("subtitle_style") or edl.get("style") or "viral_yellow"))
            if chapter_items:
                sub_style["chapters"] = chapter_items
            generate_ass_file(
                subtitles,
                ass_path,
                platform=platform,
                width=width,
                height=height,
                style=sub_style,
                word_highlight=True,
                karaoke=True,
            )
            if ass_path.is_file() and ass_path.stat().st_size > 0:
                ass_rel_name = ass_path.name

        banner_cfg = edl.get("banner") if isinstance(edl.get("banner"), dict) else {}
        banner_enabled = bool(banner_cfg.get("enabled"))
        banner_title = str(banner_cfg.get("title") or (edl.get("title") if banner_enabled else "") or "").strip()
        banner_sub = str(banner_cfg.get("subtitle") or "").strip()
        banner_style = str(banner_cfg.get("style") or "viral_gold").strip()
        banner_path: Optional[Path] = None
        if banner_enabled and banner_title:
            banner_h = _even(max(96, int(round(height * 0.14))))
            banner_path = tmp_dir / "top_banner.png"
            render_top_banner_png(
                title=banner_title,
                output_path=banner_path,
                subtitle=banner_sub,
                width=width,
                height=banner_h,
                platform=platform,
                style=banner_style,
            )

        stages.append({
            "stage": "prepare_overlays",
            "has_ass": bool(ass_rel_name),
            "has_banner": bool(banner_path),
            "duration_s": round(time.monotonic() - s2_t0, 3),
        })

        # ------------------------------------------------------------------ Stage 3: 拼接、混音与成片编码
        s3_t0 = time.monotonic()
        _emit_progress(progress_cb, 0.55, "compose", "合成视频、字幕与音轨")

        base_inputs: List[str] = []
        if len(norm_clips) == 1:
            base_inputs.extend(["-i", norm_clips[0].name])
        else:
            concat_file = tmp_dir / "concat.txt"
            concat_lines = [f"file '{p.name}'" for p in norm_clips]
            concat_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
            base_inputs.extend(["-f", "concat", "-safe", "0", "-i", concat_file.name])

        next_input_idx = 1
        banner_idx: Optional[int] = None
        if banner_path is not None and banner_path.is_file():
            base_inputs.extend(["-i", banner_path.name])
            banner_idx = next_input_idx
            next_input_idx += 1

        bgm_cfg = edl.get("bgm") if isinstance(edl.get("bgm"), dict) else {}
        bgm_path = _resolve_audio_ref(bgm_cfg)
        bgm_idx: Optional[int] = None
        if bgm_path is not None:
            base_inputs.extend(["-stream_loop", "-1", "-i", str(bgm_path)])
            bgm_idx = next_input_idx
            next_input_idx += 1

        tts_cfg = edl.get("tts") if isinstance(edl.get("tts"), dict) else (
            edl.get("voiceover") if isinstance(edl.get("voiceover"), dict) else {}
        )
        tts_path = _resolve_audio_ref(tts_cfg)
        tts_idx: Optional[int] = None
        if tts_path is not None:
            base_inputs.extend(["-i", str(tts_path)])
            tts_idx = next_input_idx
            next_input_idx += 1

        fc_parts: List[str] = []
        v_cur = "[0:v]"
        if banner_idx is not None:
            top_y = max(12, int(round(height * (0.085 if default_reframe == "three_stage" else 0.055))))
            en_expr = "" if default_reframe == "three_stage" else ":enable='between(t,0,4.2)'"
            fc_parts.append(f"{v_cur}[{banner_idx}:v]overlay=(W-w)/2:{top_y}:format=auto{en_expr}[v_ban]")
            v_cur = "[v_ban]"
        if ass_rel_name:
            # 使用纯相对文件名 + cwd=tmp_dir，彻底规避 Windows 盘符冒号与中文路径转义坑
            fc_parts.append(f"{v_cur}ass={ass_rel_name}[v_sub]")
            v_cur = "[v_sub]"
        fc_parts.append(f"{v_cur}format=yuv420p[vfinal]")

        # 音频混音管线：原声 + 可选 TTS + 可选 BGM（含淡出与人声闪避）
        a_voice = "[0:a]"
        if tts_idx is not None:
            tts_vol = max(0.0, min(4.0, _safe_float(tts_cfg.get("volume", 1.0), 1.0)))
            tts_start_ms = max(0, int(round(_safe_float(tts_cfg.get("start", 0.0), 0.0) * 1000.0)))
            tts_chain = (
                f"[{tts_idx}:a]aresample=48000:async=1:first_pts=0,"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"volume={tts_vol:.3f}"
            )
            if tts_start_ms > 0:
                tts_chain += f",adelay={tts_start_ms}|{tts_start_ms}"
            tts_chain += "[a_tts]"
            fc_parts.append(tts_chain)
            fc_parts.append(
                f"{a_voice}[a_tts]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[a_voice_mix]"
            )
            a_voice = "[a_voice_mix]"

        if bgm_idx is not None:
            bgm_vol = max(0.0, min(2.0, _safe_float(bgm_cfg.get("volume", 0.22), 0.22)))
            fade_out = max(0.2, min(total_dur * 0.5, _safe_float(bgm_cfg.get("fade_out", 1.2), 1.2)))
            fade_st = max(0.0, total_dur - fade_out)
            ducking = bgm_cfg.get("ducking", True) is not False
            fc_parts.append(
                f"[{bgm_idx}:a]atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                f"aresample=48000:async=1:first_pts=0,"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"volume={bgm_vol:.3f},afade=t=out:st={fade_st:.3f}:d={fade_out:.3f}[a_bgm_pre]"
            )
            if ducking:
                fc_parts.append(f"{a_voice}asplit=2[a_v_main][a_v_sc]")
                fc_parts.append(
                    "[a_bgm_pre][a_v_sc]sidechaincompress=threshold=0.05:ratio=4:attack=20:release=250[a_bgm_duck]"
                )
                fc_parts.append(
                    "[a_v_main][a_bgm_duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[afinal]"
                )
            else:
                fc_parts.append(
                    f"{a_voice}[a_bgm_pre]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[afinal]"
                )
        else:
            fc_parts.append(f"{a_voice}loudnorm=I=-16:TP=-1.5:LRA=11[afinal]")

        filter_complex_final = ";".join(fc_parts)

        if force_software:
            candidate_encoders = ["libx264"]
        else:
            enc_info = detect_video_encoders()
            preferred = str(enc_info.get("preferred") or "libx264")
            candidate_encoders = [preferred] if preferred == "libx264" else [preferred, "libx264"]

        final_fp = compute_segment_fingerprint(
            norm_clips[0],
            0.0,
            total_dur,
            f"final|{len(norm_clips)}|{width}x{height}@{fps:.3f}|{q}|{bool(ass_rel_name)}|{bool(banner_path)}|{bool(bgm_idx)}|{bool(tts_idx)}",
        )

        last_err = ""
        last_rc = -1
        for attempt_idx, enc in enumerate(candidate_encoders):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("任务已取消")
            if part_p.is_file():
                try:
                    part_p.unlink()
                except OSError:
                    pass

            cmd_final = [
                "-y",
                *base_inputs,
                "-filter_complex", filter_complex_final,
                "-map", "[vfinal]",
                "-map", "[afinal]",
                "-fps_mode", "cfr",
                *_encoder_args(enc, q),
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                "-ar", "48000",
                "-ac", "2",
                "-b:a", "128k" if q == "proxy" else "192k",
                "-metadata", f"comment={final_fp}",
                "-movflags", "+faststart",
                str(part_p),
            ]

            def _compose_cb(p: float, _kv: Dict[str, str], _e: str = enc) -> None:
                _emit_progress(progress_cb, 0.55 + 0.42 * p, "compose", f"正在编码 ({_e})")

            rc, err = run_ffmpeg_with_progress(
                cmd_final,
                cwd=tmp_dir,
                duration_s=total_dur,
                on_progress=_compose_cb,
                cancel_event=cancel_event,
                timeout_s=1800.0,
            )
            last_rc, last_err = rc, err
            if rc == 0 and part_p.is_file() and part_p.stat().st_size > 0:
                ok_v, reason_v = verify_rendered_mp4(part_p)
                if ok_v:
                    used_encoder = enc
                    if attempt_idx > 0:
                        fallback_used = True
                    break
                last_rc, last_err = -1, f"成品解码验真失败 ({enc}): {reason_v}"
                _log.warning(
                    "[auto_edit.renderer] %s output failed decode verification (%s), fallback=%s",
                    enc, reason_v, attempt_idx + 1 < len(candidate_encoders),
                )
                continue
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("任务已取消")
            _log.warning("[auto_edit.renderer] encoder %s failed (rc=%s), fallback=%s: %s",
                         enc, rc, attempt_idx + 1 < len(candidate_encoders), err[:300])

        if last_rc != 0 or not part_p.is_file() or part_p.stat().st_size <= 0:
            raise RuntimeError(f"最终视频渲染失败 (rc={last_rc}): {last_err}")

        probed_out = probe_media(part_p)
        if not probed_out.get("ok"):
            raise RuntimeError(f"渲染产物校验失败: {probed_out.get('error') or '无效媒体文件'}")

        os.replace(str(part_p), str(out_p))
        stages.append({
            "stage": "compose",
            "encoder": used_encoder,
            "fallback_used": fallback_used,
            "duration_s": round(time.monotonic() - s3_t0, 3),
        })
        _emit_progress(progress_cb, 1.0, "done", "渲染完成")

        return {
            "ok": True,
            "engine": "ffmpeg",
            "output_path": str(out_p),
            "width": int(probed_out.get("width") or width),
            "height": int(probed_out.get("height") or height),
            "aspect_ratio": resolved_aspect,
            "duration_s": float(probed_out.get("duration_s") or total_dur),
            "duration": float(probed_out.get("duration_s") or total_dur),
            "has_video": bool(probed_out.get("has_video")),
            "has_audio": bool(probed_out.get("has_audio")),
            "size_bytes": int(probed_out.get("size_bytes") or out_p.stat().st_size),
            "encoder": used_encoder,
            "fallback_used": fallback_used,
            "quality": q,
            "reframe_mode": default_reframe,
            "elapsed_s": round(time.monotonic() - t0, 3),
            "stages": stages,
        }
    finally:
        try:
            if part_p.is_file():
                part_p.unlink()
        except OSError:
            pass
        if owns_work_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        else:
            shutil.rmtree(tmp_dir, ignore_errors=True)


__all__ = ["render_edl_project"]
