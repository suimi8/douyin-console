# -*- coding: utf-8 -*-
"""融合版 AI 自动剪辑核心引擎（参考 AIXKOM liveclip-ai / liveclip-rules / quick_cut 架构，原创实现）。

核心机制：
1. 隐私与广告硬排除区间熔断（11 位数字 + 带货广告词，先屏蔽再送 LLM，后置交叉校验拒绝）。
2. AI 仅输出 1-based 字幕行号区间 [start, end] 与理由，严禁 AI 编造浮点时间戳。
3. 所有时间边界 100% 从原始 Whisper 转写时间戳接地回溯，并校验句间连续性与最少句数。
4. 强制完整原画（zoom=1.0，fit），默认无顶部撞字标题条、无合成噪音 BGM、无晃眼花字。
5. 同步原子写出 UTF-8 BOM 标准 .srt 字幕文件。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from console.atomic_io import atomic_write_text
from console.auto_edit.clip_guard import (
    find_cross_sentence_exclusion_ranges,
    strip_thinking_and_parse_json,
)

_log = logging.getLogger("console.auto_edit.liveclip_engine")

# 硬排除关键词：直播带货广告、售后话术、隐私/导流（游戏高光与事件剪辑一律熔断剔除）
_AD_EXCLUDE_WORDS: Tuple[str, ...] = (
    "牙膏", "小黄车", "购物车", "下单", "拍下", "链接", "优惠券", "补贴",
    "发货", "包邮", "退货", "售后", "七天无理由", "30天", "三十天", "秒杀",
    "抢购", "一号链接", "二号链接", "三号链接", "加微信", "私信领", "领券",
)


def _has_private_digits(text: str, run_len: int = 11) -> bool:
    digits = 0
    for ch in str(text or ""):
        if ch.isascii() and ch.isdigit():
            digits += 1
            if digits >= run_len:
                return True
        elif ch not in (" ", "\t", "-", "—", "–", "_", "·"):
            digits = 0
    return False


def build_hard_exclusion_index_ranges(
    transcript: Sequence[Dict[str, Any]],
    extra_exclude_words: Sequence[str] = (),
) -> List[Tuple[int, int]]:
    """在连续全文上匹配跨句 11 位数字（允许空格/短横线）、邮箱 @/＠ 与广告黑名单词，
    映射回原始 1-based 句索引区间 [(start_idx, end_idx), ...]。"""
    kws = tuple(w for w in (*_AD_EXCLUDE_WORDS, *extra_exclude_words) if w)
    return find_cross_sentence_exclusion_ranges(transcript, kws)


def build_hard_exclusions(
    transcript: Sequence[Dict[str, Any]],
    extra_exclude_words: Sequence[str] = (),
) -> List[Tuple[float, float]]:
    """构建合并后的硬排除时间区间（跨句隐私数字/邮箱 + 带货广告词），用于前置隐藏与后置熔断。"""
    idx_ranges = build_hard_exclusion_index_ranges(transcript, extra_exclude_words)
    if not idx_ranges:
        return []
    raw: List[Tuple[float, float]] = []
    for si, ei in idx_ranges:
        rows = transcript[si - 1 : ei]
        st = min(float(r.get("start") or 0.0) for r in rows)
        en = max(max(float(r.get("start") or 0.0) + 0.05, float(r.get("end") or float(r.get("start") or 0.0) + 0.5)) for r in rows)
        raw.append((st, en))
    raw.sort(key=lambda x: x[0])
    blocked: List[Tuple[float, float]] = []
    for st, en in raw:
        if blocked and blocked[-1][1] >= st - 0.5:
            blocked[-1] = (blocked[-1][0], max(blocked[-1][1], en))
        else:
            blocked.append((st, en))
    return blocked


def _overlaps_any(st: float, en: float, spans: Sequence[Tuple[float, float]]) -> bool:
    return any(st < b_en and b_st < en for b_st, b_en in spans)


def _format_srt_ts(sec: float) -> str:
    ms = max(0, int(round(sec * 1000.0)))
    h = ms // 3_600_000
    m = (ms // 60_000) % 60
    s = (ms // 1_000) % 60
    r = ms % 1_000
    return f"{h:02d}:{m:02d}:{s:02d},{r:03d}"


def write_srt_atomic(path: Path, subtitles: Sequence[Dict[str, Any]]) -> Optional[Path]:
    """原子写出 UTF-8 BOM 标准 .srt 字幕文件（参考 AIXKOM quick_cut/subtitles.rs）。"""
    cues: List[Tuple[float, float, str]] = []
    for row in subtitles:
        if not isinstance(row, dict):
            continue
        st = max(0.0, float(row.get("start") or 0.0))
        en = float(row.get("end") or 0.0)
        txt = str(row.get("text") or "").strip().replace("\0", "")
        if en > st + 0.05 and txt:
            cues.append((st, en, txt))
    if not cues:
        return None
    cues.sort(key=lambda x: (x[0], x[1]))
    lines: List[str] = []
    for i, (st, en, txt) in enumerate(cues, 1):
        lines.append(f"{i}\r\n{_format_srt_ts(st)} --> {_format_srt_ts(en)}\r\n{txt}\r\n")
    content = "\ufeff" + "\r\n".join(lines)
    atomic_write_text(path, content, encoding="utf-8")
    return path


def _filter_indexed_transcript(
    transcript: Sequence[Dict[str, Any]],
    blocked: Sequence[Tuple[float, float]],
) -> List[Dict[str, Any]]:
    """为未命中硬排除区间的字幕赋予 1-based 原始索引，绝不把隐私/广告送给模型。"""
    safe: List[Dict[str, Any]] = []
    for idx, row in enumerate(transcript, 1):
        txt = str(row.get("text") or "").strip()
        if not txt:
            continue
        st = float(row.get("start") or 0.0)
        en = max(st + 0.05, float(row.get("end") or st + 0.5))
        if _overlaps_any(st, en, blocked):
            continue
        safe.append({"idx": idx, "start": st, "end": en, "text": txt})
    return safe


def build_llm_subtitle_lines(
    segments: Sequence[Dict[str, Any]],
    min_dur_s: float = 25.0,
    ideal_dur_s: float = 40.0,
    max_dur_s: float = 65.0,
) -> List[List[Any]]:
    """为每行字幕预计算面向 LLM 的推荐落点导航列：
    [idx, start_ms, end_ms, text, min_end_idx, ideal_end_idx]。"""
    items: List[Tuple[int, float, float, str]] = []
    for pos, seg in enumerate(segments, 1):
        idx = int(seg.get("idx") or pos)
        st = float(seg.get("start") if seg.get("start") is not None else (float(seg.get("start_ms") or 0.0) / 1000.0))
        en = float(seg.get("end") if seg.get("end") is not None else (float(seg.get("end_ms") or (st * 1000.0 + 50.0)) / 1000.0))
        en = max(st, en)
        txt = str(seg.get("text") or "").strip()
        items.append((idx, st, en, txt))

    n = len(items)
    lines: List[List[Any]] = []
    for i, (idx, st, en, txt) in enumerate(items):
        min_end_idx = idx
        ideal_end_idx = idx
        found_min = False
        best_ideal_diff = float("inf")
        last_valid_idx = idx
        for j in range(i, n):
            j_idx, _j_st, j_en, _j_txt = items[j]
            span = j_en - st
            if span > max_dur_s and j > i:
                break
            last_valid_idx = j_idx
            if not found_min and span >= min_dur_s:
                min_end_idx = j_idx
                found_min = True
            diff = abs(span - ideal_dur_s)
            if diff < best_ideal_diff:
                best_ideal_diff = diff
                ideal_end_idx = j_idx
        if not found_min:
            min_end_idx = last_valid_idx
        if ideal_end_idx < min_end_idx:
            ideal_end_idx = min_end_idx
        lines.append([
            idx,
            int(round(st * 1000.0)),
            int(round(en * 1000.0)),
            txt,
            min_end_idx,
            ideal_end_idx,
        ])
    return lines


def split_subtitle_windows(
    segments: Sequence[Dict[str, Any]],
    max_segs: int = 160,
    max_chars: int = 4500,
    overlap_ratio: float = 0.25,
    max_overlap: int = 32,
) -> List[List[Dict[str, Any]]]:
    """长字幕按句数/字符数上限自动滑窗分批，批间保留 overlap_ratio（上限 max_overlap 句）重叠。"""
    segs = list(segments)
    n = len(segs)
    if n == 0:
        return []
    lim_segs = max(1, int(max_segs))
    lim_chars = max(64, int(max_chars))
    windows: List[List[Dict[str, Any]]] = []
    start = 0
    while start < n:
        end = start
        chars = 0
        while end < n and (end - start) < lim_segs:
            tlen = len(str(segs[end].get("text") or "")) + 24
            if end > start and chars + tlen > lim_chars:
                break
            chars += tlen
            end += 1
        if end == start:
            end = start + 1
        windows.append(segs[start:end])
        if end >= n:
            break
        win_len = end - start
        ov = min(int(max_overlap), int(round(win_len * max(0.0, float(overlap_ratio)))))
        if overlap_ratio > 0 and win_len > 1:
            ov = max(1, ov)
        ov = min(ov, win_len - 1)
        start = end - ov
    return windows


def _ground_index_picks(
    picks: Sequence[Dict[str, Any]],
    transcript: Sequence[Dict[str, Any]],
    blocked: Sequence[Tuple[float, float]],
    max_dur: float,
    *,
    min_seg_s: float = 4.0,
    max_seg_s: float = 45.0,
    max_gap_s: float = 14.0,
    min_sentences: int = 2,
) -> List[Dict[str, Any]]:
    """将 AI 返回的 1-based [start, end] 行号区间严格回溯到原始 Whisper 词级时间边界。"""
    total = len(transcript)
    if total == 0:
        return []
    out: List[Dict[str, Any]] = []
    for p in picks:
        if not isinstance(p, dict):
            continue
        try:
            si = int(p.get("start", 0))
            ei = int(p.get("end", 0))
        except (TypeError, ValueError):
            continue
        if si < 1 or ei < si or ei > total:
            continue
        rows = list(transcript[si - 1 : ei])
        if len(rows) < min_sentences and total >= min_sentences:
            continue
        t_start = max(0.0, float(rows[0].get("start") or 0.0) - 0.12)
        t_end = min(max_dur, max(float(r.get("end") or 0.0) for r in rows) + 0.18)
        # 交叉校验：绝不允许任何候选片段跨越硬排除区间（隐私/带货广告）
        if _overlaps_any(t_start, t_end, blocked):
            continue
        # 连续性校验：检查段内是否出现超长无声死寂断层
        cursor_end = float(rows[0].get("start") or 0.0)
        has_huge_gap = False
        for r in rows:
            rs = float(r.get("start") or 0.0)
            re_ = float(r.get("end") or rs)
            if rs - cursor_end > max_gap_s:
                has_huge_gap = True
                break
            cursor_end = max(cursor_end, re_)
        if has_huge_gap:
            continue
        dur = t_end - t_start
        if dur < min_seg_s or dur > max_seg_s:
            continue
        # 若单段超过 16s，按段内最大句间停顿自动切开，杜绝 30s 一刀不剪的流水账！
        if dur > 16.0 and len(rows) >= 4:
            best_split_i = -1
            best_gap = -1.0
            for ri in range(1, len(rows)):
                g = float(rows[ri].get("start") or 0.0) - float(rows[ri - 1].get("end") or 0.0)
                if g > best_gap:
                    best_gap = g
                    best_split_i = ri
            if best_split_i >= 1 and best_gap >= 0.6:
                part1 = rows[:best_split_i]
                part2 = rows[best_split_i:]
                p1_s, p1_e = max(0.0, float(part1[0]["start"]) - 0.10), min(max_dur, float(part1[-1]["end"]) + 0.12)
                p2_s, p2_e = max(0.0, float(part2[0]["start"]) - 0.10), min(max_dur, float(part2[-1]["end"]) + 0.15)
                if (p1_e - p1_s) >= 3.5 and (p2_e - p2_s) >= 3.5 and not _overlaps_any(p1_s, p1_e, blocked) and not _overlaps_any(p2_s, p2_e, blocked):
                    base_r = str(p.get("role") or "highlight").strip().lower()
                    base_rsn = str(p.get("reason") or "完整高光事件").strip()[:120]
                    if not any(p1_s < prev["trim_end"] and prev["trim_start"] < p1_e for prev in out):
                        out.append({"trim_start": round(p1_s, 3), "trim_end": round(p1_e, 3), "role": base_r, "reason": base_rsn, "start_idx": si, "end_idx": si + best_split_i - 1, "sentences": len(part1)})
                    if not any(p2_s < prev["trim_end"] and prev["trim_start"] < p2_e for prev in out):
                        out.append({"trim_start": round(p2_s, 3), "trim_end": round(p2_e, 3), "role": base_r, "reason": base_rsn, "start_idx": si + best_split_i, "end_idx": ei, "sentences": len(part2)})
                    continue
        # 防止与已有已选段重叠
        if any(t_start < prev["trim_end"] and prev["trim_start"] < t_end for prev in out):
            continue
        out.append({
            "trim_start": round(t_start, 3),
            "trim_end": round(t_end, 3),
            "role": str(p.get("role") or "highlight").strip().lower(),
            "label": str(p.get("label") or "").strip()[:8],
            "reason": str(p.get("reason") or "完整高光事件").strip()[:120],
            "start_idx": si,
            "end_idx": ei,
            "sentences": len(rows),
        })
    out.sort(key=lambda x: x["trim_start"])
    return out


def detect_danmaku_bursts(
    danmaku_pts: Sequence[Tuple[float, float]],
    *,
    window_s: float = 5.0,
    top_k: int = 8,
) -> List[Dict[str, float]]:
    """滑动窗口统计弹幕密度 Z-Score 突变点（参考 bili-autoclip 捕捉观众刷屏爆点）。"""
    if not danmaku_pts:
        return []
    buckets: Dict[int, float] = {}
    for rel_t, weight in danmaku_pts:
        if rel_t < 0:
            continue
        b = int(rel_t // window_s)
        buckets[b] = buckets.get(b, 0.0) + max(0.5, float(weight or 1.0))
    if len(buckets) < 3:
        return []
    vals = list(buckets.values())
    mean_v = sum(vals) / len(vals)
    var_v = sum((v - mean_v) ** 2 for v in vals) / len(vals)
    std_v = (var_v ** 0.5) + 1e-6
    bursts: List[Dict[str, float]] = []
    for b, v in buckets.items():
        z = (v - mean_v) / std_v
        if z >= 1.35 and v >= 3.0:
            bursts.append({"t": round(b * window_s + window_s * 0.5, 1), "z": round(z, 2), "score": round(v, 1)})
    bursts.sort(key=lambda x: x["z"], reverse=True)
    picked: List[Dict[str, float]] = []
    for item in bursts:
        if all(abs(item["t"] - p["t"]) >= 8.0 for p in picked):
            picked.append(item)
        if len(picked) >= top_k:
            break
    picked.sort(key=lambda x: x["t"])
    return picked


def _apply_jump_cut_trimmer(
    grounded: Sequence[Dict[str, Any]],
    transcript: Sequence[Dict[str, Any]],
    max_dur: float,
    *,
    dead_gap_s: float = 1.8,
    pad_s: float = 0.22,
) -> List[Dict[str, Any]]:
    """Jump-Cut 极速气口刀：切掉每个高光段内部超过 dead_gap_s 的无语音发呆/走路空窗，消除冷场。"""
    out: List[Dict[str, Any]] = []
    for g in grounded:
        si = max(1, int(g.get("start_idx") or 1))
        ei = min(len(transcript), int(g.get("end_idx") or si))
        rows = list(transcript[si - 1 : ei])
        if len(rows) < 2:
            out.append(g)
            continue
        sub_groups: List[List[Dict[str, Any]]] = [[rows[0]]]
        for r in rows[1:]:
            prev_end = float(sub_groups[-1][-1].get("end") or 0.0)
            cur_st = float(r.get("start") or prev_end)
            if (cur_st - prev_end) > dead_gap_s:
                sub_groups.append([r])
            else:
                sub_groups[-1].append(r)
        for gi, grp in enumerate(sub_groups):
            ts = max(0.0, float(grp[0].get("start") or 0.0) - pad_s)
            te = min(max_dur, max(float(x.get("end") or 0.0) for x in grp) + pad_s)
            if te - ts < 2.2:
                continue
            item = dict(g)
            item["trim_start"] = round(ts, 3)
            item["trim_end"] = round(te, 3)
            item["sentences"] = len(grp)
            # 仅首子段保留章节标签，避免切气口重复弹章节牌
            if gi > 0:
                item["label"] = ""
            out.append(item)
    return out


async def select_liveclip_events(
    *,
    base_clip: Dict[str, Any],
    transcript: Sequence[Dict[str, Any]],
    max_dur: float,
    title: str = "",
    mode: str = "highlight",
    owner_id: str = "admin",
    target_total_s: float = 34.0,
    danmaku_pts: Sequence[Tuple[float, float]] = (),
    video_path: Optional[Path] = None,
    motion_peaks: Sequence[Dict[str, float]] = (),
) -> Dict[str, Any]:
    """融合版主选段入口：AI 只选字幕行号区间 -> 原始时间戳接地回溯 -> 完整界面 zoom=1.0。"""
    blocked = build_hard_exclusions(transcript)
    safe_rows = _filter_indexed_transcript(transcript, blocked)
    if not safe_rows:
        return {"ok": False, "engine": "empty", "clips": [], "blocked_count": len(blocked)}

    # 使用 25% 重叠滑窗分批，并为每行附带推荐落点导航列 [idx, start_ms, end_ms, text, min_end_idx, ideal_end_idx]
    windows = split_subtitle_windows(
        safe_rows, max_segs=160, max_chars=4500, overlap_ratio=0.25, max_overlap=32
    )[:4]

    sys_p = (
        "你是严谨的短视频自动切片编辑（参考专业规则接地架构）。"
        "严禁编造时间秒数！你只能从用户提供的带编号台词中，挑选【原始起止编号 [start, end]】。"
        "台词每行格式为 [idx, start_ms, end_ms, text, min_end_idx, ideal_end_idx]，"
        "其中 min_end_idx 与 ideal_end_idx 为系统预计算的推荐最短/理想落点行号导航列，供控制成片节奏参考。"
        "目标：找出视频里真正发生的核心事件与完整高光，确保每一段话完整、语义闭环、有起因有结果，绝不要切在半句话。"
        "严禁选择带货广告/寒暄废话。严格只输出一个合法 JSON 对象：\n"
        '{"summary":"用2句话说清这个视频到底发生了什么事",'
        '"publish_title":"不超过28字的通顺中文标题",'
        '"publish_desc":"不超过80字简介",'
        '"hashtags":["标签1","标签2","标签3"],'
        '"subtitle_fixes":{"12":"仅修正你选中片段里ASR明显同音错别字的编号与正确简体短句(如ABC瞄了->ADC秒了,Tm->提莫,大冒兴->大帽子)"},'
        '"clips":[{"start":1,"end":6,"role":"setup|climax|ending","label":"4-6字极简章节标签如反野控龙","reason":"这段完整讲了什么/为什么是高光"}]}'
    )
    bursts = detect_danmaku_bursts(danmaku_pts)
    burst_hint = (
        "观众弹幕刷屏爆点时间（优先覆盖这些观众反应最激烈的时刻）："
        + ", ".join(f"{b['t']:.1f}s(z={b['z']})" for b in bursts)
        + "\n"
        if bursts
        else ""
    )
    # 多模态视觉看图高光（抽关键帧拼图给视觉 LLM 真正看画面）
    vision_hint = ""
    if video_path and video_path.is_file():
        cand_ts = [float(p["t"]) for p in list(motion_peaks)[:4] if isinstance(p, dict) and "t" in p]
        if len(cand_ts) < 4 and max_dur > 8.0:
            step_t = max_dur / 5.0
            cand_ts = sorted({round(t, 1) for t in (*cand_ts, step_t, step_t * 2, step_t * 3, step_t * 4)})[:6]
        try:
            from .vision_highlight import analyze_visual_highlights
            v_res = await analyze_visual_highlights(video_path, cand_ts, title=title, owner_id=owner_id)
            if v_res.get("ok"):
                parts = []
                if v_res.get("visual_notes"):
                    parts.append(f"画面理解：{v_res['visual_notes']}")
                if v_res.get("best_times"):
                    parts.append("视觉高能时刻：" + ", ".join(f"{t:.1f}s" for t in v_res["best_times"]))
                if v_res.get("avoid_times"):
                    parts.append("平淡/避开时刻：" + ", ".join(f"{t:.1f}s" for t in v_res["avoid_times"]))
                if parts:
                    vision_hint = " | ".join(parts) + "\n"
        except Exception:
            pass
    parsed: Optional[Dict[str, Any]] = None
    merged_clips: List[Dict[str, Any]] = []
    merged_fixes: Dict[str, Any] = {}
    engine_used = "local_fallback"
    from console.ai_proxy_unified import unified_chat_non_stream
    for win_i, win_rows in enumerate(windows):
        nav_lines = build_llm_subtitle_lines(win_rows)
        line_blob = "\n".join(json.dumps(row, ensure_ascii=False) for row in nav_lines)[:6800]
        win_tag = f"（第 {win_i + 1}/{len(windows)} 批滑窗）" if len(windows) > 1 else ""
        user_p = (
            f"视频标题：{title or '未命名'} | 模式：{mode} | 原始时长：{max_dur:.1f}s | 目标总长严格控制在 24~38s（极速高能无冷场）\n"
            + burst_hint
            + vision_hint
            + "请精选 3~5 个语义完整、最炸的高光事件编号区间（每段 5~11s，总长 24~38s，彻底砍掉走路发呆和废话，不要重叠）。\n\n"
            f"带导航列台词{win_tag}（共 {len(transcript)} 句，已屏蔽 {len(blocked)} 段隐私/广告区间，"
            "格式 [idx, start_ms, end_ms, text, min_end_idx, ideal_end_idx]）：\n"
            f"{line_blob}"
        )
        win_parsed: Optional[Dict[str, Any]] = None
        for try_model in ("auto", "mistral-large-4-0"):
            try:
                u_res = await asyncio.wait_for(
                    unified_chat_non_stream(
                        {
                            "model": try_model,
                            "messages": [{"role": "system", "content": sys_p}, {"role": "user", "content": user_p}],
                            "temperature": 0.25,
                            "max_tokens": 1400,
                            "thinking": False,
                        },
                        uid=owner_id or "admin",
                        is_admin=True,
                        timeout=50.0,
                    ),
                    timeout=55.0,
                )
                if isinstance(u_res, dict) and u_res.get("ok"):
                    payload = u_res.get("data") if isinstance(u_res.get("data"), dict) else u_res
                    raw = str(((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                    cand = strip_thinking_and_parse_json(raw)
                    if isinstance(cand, dict) and isinstance(cand.get("clips"), list) and cand["clips"]:
                        win_parsed = cand
                        prov = str(u_res.get("provider") or payload.get("unified_provider") or "unified")
                        mdl = str(u_res.get("model") or payload.get("unified_model") or try_model)
                        engine_used = f"liveclip:{prov}/{mdl}"
                        break
            except Exception as exc:
                _log.warning("[liveclip_engine] try %s win=%d failed: %s", try_model, win_i, exc)
        if win_parsed:
            if parsed is None:
                parsed = dict(win_parsed)
            merged_clips.extend(c for c in (win_parsed.get("clips") or []) if isinstance(c, dict))
            if isinstance(win_parsed.get("subtitle_fixes"), dict):
                merged_fixes.update(win_parsed["subtitle_fixes"])
    if parsed is not None:
        parsed["clips"] = merged_clips
        parsed["subtitle_fixes"] = merged_fixes

    raw_picks = (parsed or {}).get("clips") or []
    grounded = _ground_index_picks(raw_picks, transcript, blocked, max_dur, max_seg_s=36.0)
    if not grounded:
        return {"ok": False, "engine": engine_used, "clips": [], "blocked_count": len(blocked)}
    # 执行 Jump-Cut 气口刀：自动切除高光段内 >1.8s 的无语音发呆/走路空窗
    grounded = _apply_jump_cut_trimmer(grounded, transcript, max_dur, dead_gap_s=1.8, pad_s=0.22)
    if not grounded:
        return {"ok": False, "engine": engine_used, "clips": [], "blocked_count": len(blocked)}

    # 转换为完整原画 EDL clips（严格 zoom=1.0 保留 100% 界面 + 干净节奏转场 + 卡点音效 + 极简章节标签）
    role_lbl = {"setup": "事件起因", "climax": "高光爆发", "ending": "结果收尾", "highlight": "精彩高光"}
    clips_out: List[Dict[str, Any]] = []
    chap_idx = 0
    for i, g in enumerate(grounded):
        c = dict(base_clip)
        r = g["role"] if g["role"] in role_lbl else "highlight"
        raw_lbl = str(g.get("label") or "").strip()[:8]
        if raw_lbl:
            chap_idx += 1
            callout_s = f"0{chap_idx} {raw_lbl}"
        else:
            callout_s = ""
        c["id"] = f"{base_clip.get('id') or 'clip'}_lc{i + 1}"
        c["title"] = callout_s or f"{role_lbl[r]} · {g['trim_start']:.1f}s-{g['trim_end']:.1f}s"
        c["trim_start"] = g["trim_start"]
        c["trim_end"] = g["trim_end"]
        c["start"] = g["trim_start"]
        c["end"] = g["trim_end"]
        c["role"] = r
        c["role_label"] = role_lbl[r]
        c["reason"] = g["reason"]
        c["zoom"] = 1.0
        c["speed"] = 1.0
        c["transition_in"] = "none" if i == 0 else ("flash" if (r == "climax" and callout_s) else "none")
        c["sfx"] = "impact" if (r == "climax" and callout_s) else ("ding" if (r == "ending" and callout_s) else ("whoosh" if (i > 0 and callout_s) else "none"))
        c["callout"] = callout_s
        c["_src_idx"] = 0
        clips_out.append(c)

    edited_dur = round(sum(c["trim_end"] - c["trim_start"] for c in clips_out), 2)
    pub_title = str((parsed or {}).get("publish_title") or title or "精彩高光事件")[:36]
    pub_meta = {
        "title": pub_title,
        "desc": str((parsed or {}).get("publish_desc") or (parsed or {}).get("summary") or "")[:160],
        "hashtags": [str(x).strip().lstrip("#") for x in ((parsed or {}).get("hashtags") or ["高光时刻"]) if str(x).strip()][:5],
    }
    return {
        "ok": True,
        "engine": engine_used,
        "clips": clips_out,
        "blocked_count": len(blocked),
        "danmaku_bursts": bursts,
        "subtitle_fixes": (parsed or {}).get("subtitle_fixes") if isinstance((parsed or {}).get("subtitle_fixes"), dict) else {},
        "publish_meta": pub_meta,
        "ai_analysis": {
            "genre": "完整高光事件",
            "summary": str((parsed or {}).get("summary") or "")[:360],
            "edit_strategy": f"基于字幕行号严格接地回溯（屏蔽 {len(blocked)} 段广告/隐私区间），精选 {len(clips_out)} 段完整事件共 {edited_dur:.1f}s，全程原画 zoom=1.0 完整保留界面。",
            "publish_meta": pub_meta,
            "highlights": grounded,
            "metrics": {
                "orig_duration_s": round(max_dur, 2),
                "edited_duration_s": edited_dur,
                "cut_saved_s": round(max(0.0, max_dur - edited_dur), 1),
                "cuts_count": len(clips_out),
                "blocked_spans_count": len(blocked),
                "llm_engine": engine_used,
                "hook_added": False,
            },
        },
    }
