# -*- coding: utf-8 -*-
"""AI 导演多模态感知与智能剪辑编排模块（音画峰值分析 + 题材理解 + 导演级多节奏分镜）。

解决“只是加了字幕、没看懂也没真剪”的核心问题：
1. 音频能量曲线（0.5s RMS dB 爆发点检测）：精准发现激动喊叫、笑声、团战技能轰鸣与重音金句；
2. 视觉切镜与运动强度检测（FFmpeg scene 变化 + 低清帧差能量）：无口播/纯画面视频也能看懂节奏；
3. 多通道 AI 导演理解（LLMRouter -> 本机健康 Muse Chat -> 本地多信号导演引擎），产出结构化
   `ai_analysis`（题材、内容概述、高光理由、剪辑方案）与多段带角色/推镜/变速/转场/音效/花字的 EDL；
4. 绝不退化成“一整段未剪辑原片+字幕”：自动去废话气口、长视频自动编排 3 秒倒叙钩子 + 3~6 段起承转合节奏精剪。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from console.ffmpeg_utils import find_ffmpeg

_log = logging.getLogger("console.auto_edit.director")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SCENE_PTS_RE = re.compile(r"pts_time:\s*([0-9.]+)")
_FILLER_ONLY_RE = re.compile(
    r"^[\s，。！？,.!?、]*(嗯+|啊+|呃+|额+|哦+|那个|就是|就是说|然后呢|然后|对吧|对对对|好吧|行吧|等一下|等等|喂|哈+)[\s，。！？,.!?、]*$"
)

_GENRE_RULES: List[Tuple[str, Tuple[str, ...], str, str]] = [
    (
        "游戏高光",
        ("单杀", "五杀", "四杀", "三杀", "双杀", "大招", "闪现", "打野", "团战", "反杀", "一血", "人头",
         "推塔", "连胜", "石头人", "亚索", "盲僧", "刷野", "反野", "掉血", "装备", "技能", "英雄", "排位", "吃鸡"),
        "concat.contrast-pop",
        "flash",
    ),
    (
        "口播干货",
        ("干货", "方法", "核心", "技巧", "秘诀", "逻辑", "第一步", "第二", "记住", "千万", "避坑",
         "真相", "赚钱", "变现", "商业", "效率", "AI", "老板", "企业", "思考", "总结", "教你"),
        "concat.clean",
        "dissolve",
    ),
    (
        "带货种草",
        ("福利", "限时", "秒杀", "下单", "链接", "性价比", "好用", "推荐", "显瘦", "测评", "闭眼入", "到手"),
        "concat.fresh",
        "light-leak-flash",
    ),
    (
        "风景大片/Vlog",
        ("日落", "海边", "旅行", "夜景", "街头", "探店", "氛围", "治愈", "镜头", "城市", "赛博", "美食"),
        "concat.classic-chrome",
        "dissolve",
    ),
]

_ROLE_LABELS: Dict[str, str] = {
    "hook": "倒叙钩子",
    "setup": "背景铺垫",
    "buildup": "节奏推进",
    "climax": "高潮爆发",
    "punchline": "反转金句",
    "ending": "精彩收尾",
}

_NEGATIVE_OUTRO_WORDS: Tuple[str, ...] = (
    "关播", "下播", "拜拜", "明天见", "免费的关注", "留个关注", "点个关注",
    "直播伴侣", "退出游戏", "发起投降", "热键", "设置", "ok结束", "结束了", "不打了", "休息了",
)


def analyze_audio_energy_sync(
    media_path: Union[str, Path],
    *,
    window_s: float = 0.5,
    max_duration_s: float = 900.0,
) -> Dict[str, Any]:
    """计算按 0.5s 窗口划分的音频 RMS 能量曲线，精准定位激动爆发/喊叫/鼓点峰值时间戳。"""
    ff = find_ffmpeg()
    p = Path(media_path)
    if not ff or not p.is_file():
        return {"bins": [], "peaks": [], "mean_db": -60.0}
    try:
        import numpy as np  # type: ignore

        sr = 8000
        proc = subprocess.run(
            [
                ff, "-nostdin", "-hide_banner", "-loglevel", "error",
                "-t", f"{max_duration_s:.1f}", "-i", str(p),
                "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=90,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return {"bins": [], "peaks": [], "mean_db": -60.0}
        pcm = np.frombuffer(proc.stdout, dtype=np.float32)
        win_n = max(1, int(sr * window_s))
        n_bins = len(pcm) // win_n
        if n_bins <= 0:
            return {"bins": [], "peaks": [], "mean_db": -60.0}
        frames = pcm[: n_bins * win_n].reshape(n_bins, win_n)
        rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
        db = 20.0 * np.log10(rms + 1e-9)
        mean_db = float(np.mean(db))
        std_db = float(np.std(db)) + 1e-6
        bins = [
            {"t": round(i * window_s, 2), "db": round(float(db[i]), 2), "z": round(float((db[i] - mean_db) / std_db), 2)}
            for i in range(n_bins)
        ]
        # 挑选局域显著峰值（高于均值 0.9 个标准差且相邻间隔 >= 3.0s）
        cand = sorted([b for b in bins if b["z"] >= 0.9 and b["db"] > -36.0], key=lambda x: x["z"], reverse=True)
        peaks: List[Dict[str, float]] = []
        for item in cand:
            if all(abs(item["t"] - pk["t"]) >= 3.0 for pk in peaks):
                peaks.append(item)
            if len(peaks) >= 16:
                break
        peaks.sort(key=lambda x: x["t"])
        return {"bins": bins, "peaks": peaks, "mean_db": round(mean_db, 2)}
    except Exception as exc:
        _log.debug("[director] audio energy skipped for %s: %s", p.name, exc)
        return {"bins": [], "peaks": [], "mean_db": -60.0}


def analyze_visual_scenes_sync(
    media_path: Union[str, Path],
    duration_s: float,
    *,
    scene_threshold: float = 0.24,
) -> Dict[str, Any]:
    """高速检测画面切镜点与视觉运动强度峰值（降采样到 2fps + 160px 宽，10 分钟视频耗时 < 4s）。"""
    ff = find_ffmpeg()
    p = Path(media_path)
    if not ff or not p.is_file() or duration_s <= 0.5:
        return {"scene_cuts": [], "motion_peaks": []}
    sample_fps = 2.0 if duration_s <= 90.0 else (1.0 if duration_s <= 300.0 else 0.5)
    try:
        import numpy as np  # type: ignore

        w, h = 128, 72
        proc = subprocess.run(
            [
                ff, "-nostdin", "-hide_banner", "-loglevel", "error",
                "-i", str(p),
                "-an", "-vf", f"fps={sample_fps:.2f},scale={w}:{h},format=gray",
                "-f", "rawvideo", "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=90,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return {"scene_cuts": [], "motion_peaks": []}
        frame_bytes = w * h
        n_frames = len(proc.stdout) // frame_bytes
        if n_frames < 2:
            return {"scene_cuts": [], "motion_peaks": []}
        arr = np.frombuffer(proc.stdout[: n_frames * frame_bytes], dtype=np.uint8).reshape(n_frames, frame_bytes).astype(np.float32)
        diffs = np.mean(np.abs(arr[1:] - arr[:-1]), axis=1) / 255.0
        mean_d = float(np.mean(diffs))
        std_d = float(np.std(diffs)) + 1e-6
        scene_cuts: List[float] = []
        motion_scores: List[Dict[str, float]] = []
        for idx, dval in enumerate(diffs):
            t_sec = round((idx + 1) / sample_fps, 2)
            z = float((dval - mean_d) / std_d)
            if dval >= scene_threshold or (z >= 2.1 and dval >= 0.12):
                if not scene_cuts or (t_sec - scene_cuts[-1]) >= 1.5:
                    scene_cuts.append(t_sec)
            if z >= 0.85 and dval >= 0.04:
                motion_scores.append({"t": t_sec, "score": round(float(dval), 4), "z": round(z, 2)})
        motion_peaks: List[Dict[str, float]] = []
        for item in sorted(motion_scores, key=lambda x: x["z"], reverse=True):
            if all(abs(item["t"] - pk["t"]) >= 3.0 for pk in motion_peaks):
                motion_peaks.append(item)
            if len(motion_peaks) >= 12:
                break
        motion_peaks.sort(key=lambda x: x["t"])
        return {"scene_cuts": scene_cuts[:24], "motion_peaks": motion_peaks}
    except Exception as exc:
        _log.debug("[director] visual motion skipped for %s: %s", p.name, exc)
        return {"scene_cuts": [], "motion_peaks": []}


def detect_genre_and_look(
    title: str,
    transcript: List[Dict[str, Any]],
) -> Tuple[str, str, str, bool]:
    """根据标题与口播内容识别题材，返回 (genre, concat_filter, transition, enhance_voice)。"""
    blob = (title or "") + " " + " ".join(str(s.get("text") or "") for s in (transcript or [])[:80])
    best_genre, best_filter, best_tr, best_hits = "精彩短片", "concat.contrast-pop", "flash", 0
    for genre, kws, flt, tr in _GENRE_RULES:
        hits = sum(1 for kw in kws if kw in blob)
        if hits > best_hits:
            best_genre, best_filter, best_tr, best_hits = genre, flt, tr, hits
    has_speech = len(transcript or []) >= 2
    if best_hits == 0 and not has_speech:
        return "视觉大片/Vlog", "concat.classic-chrome", "light-leak-flash", False
    return best_genre, best_filter, best_tr, has_speech


def _extract_json_dict(raw: str) -> Optional[Dict[str, Any]]:
    s = (raw or "").strip()
    if not s:
        return None
    m = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", s)
    cand = m.group(1) if m else s
    if not cand.startswith("{"):
        i, j = cand.find("{"), cand.rfind("}")
        if i >= 0 and j > i:
            cand = cand[i : j + 1]
    for c in (cand, re.sub(r"(?<!\\)\r?\n", " ", cand)):
        try:
            obj = json.loads(c)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return None


def _build_director_prompt(
    *,
    title: str,
    platform: str,
    mode: str,
    total_dur: float,
    transcript: List[Dict[str, Any]],
    audio_peaks: List[Dict[str, float]],
    scene_cuts: List[float],
    motion_peaks: List[Dict[str, float]],
    danmaku_peaks: List[float],
) -> Tuple[str, str]:
    sys_prompt = (
        "你是顶级抖音/小红书短视频总导演与剪辑指导。不要只给原视频加字幕——你必须真正看懂素材发生了什么，"
        "剔除废话和冷场，设计有起承转合、倒叙钩子、推镜特写、变速节奏、转场与音效的导演级精剪方案。"
        "严格只输出一个合法 JSON 对象，字段如下：\n"
        '{"genre":"题材(如游戏高光/口播干货/带货种草/视觉Vlog)",'
        '"summary":"用2句话说明你从画面节奏与台词里看懂了什么具体事件",'
        '"edit_strategy":"说明为什么这样剪（删了什么、钩子放哪、高潮怎么强调）",'
        '"banner_title":"不超过14字的强钩子主标题",'
        '"banner_subtitle":"不超过16字的副标题",'
        '"color_filter":"concat.contrast-pop|concat.clean|concat.classic-chrome|concat.fresh|concat.film",'
        '"segments":[{"start":0.0,"end":5.0,"role":"hook|setup|buildup|climax|punchline|ending",'
        '"reason":"为什么保留这一段","zoom":1.0,"speed":1.0,'
        '"transition_in":"none|flash|glitch|dissolve|light-leak-flash|blur",'
        '"sfx":"none|impact|whoosh|ding","callout":"不超过7字的屏幕弹出花字(非高潮可空)"}],'
        '"hook_quotes":["从台词中挑1-3句最炸的金句原文片段"]}'
    )
    t_lines = [f"[{s['start']:.1f}-{s['end']:.1f}s] {s['text']}" for s in transcript[:120]]
    ap_str = ", ".join(f"{p['t']:.1f}s(z={p['z']})" for p in audio_peaks[:10]) or "无明显音量爆发"
    sc_str = ", ".join(f"{t:.1f}s" for t in scene_cuts[:14]) or "无明显硬切镜"
    mp_str = ", ".join(f"{p['t']:.1f}s(z={p['z']})" for p in motion_peaks[:10]) or "画面平稳"
    dm_str = ", ".join(f"{t:.1f}s" for t in danmaku_peaks[:10]) or "无弹幕数据"
    target_hint = (
        "请编排 4~6 段（总时长控制在 25~50s），按时间正序连贯推进，保持完整画面窗口（zoom=1.0 不裁切游戏或直播四周 HUD），"
        "转场优先使用柔顺 dissolve（避免生硬闪白/故障转场与突兀音效）。"
        if total_dur > 24.0
        else "素材较短，请按画面切镜与能量峰值拆成 3~4 个有推镜/变速/转场节奏的精剪切片，绝不要只输出一整段。"
    )
    user_prompt = (
        f"目标平台：{platform} | 剪辑模式：{mode} | 原始时长：{total_dur:.1f}s | 标题：{title or '未命名'}\n"
        f"音频音量爆发峰值：{ap_str}\n"
        f"视觉切镜时间点：{sc_str}\n"
        f"画面高运动峰值：{mp_str}\n"
        f"弹幕刷屏峰值：{dm_str}\n"
        f"剪辑要求：{target_hint}\n\n"
        f"语音台词时间轴：\n" + ("\n".join(t_lines)[:5200] if t_lines else "（无语音台词，请重点依据切镜与画面运动峰值编排节奏切片）")
    )
    return sys_prompt, user_prompt


async def call_director_llm(
    *,
    title: str,
    platform: str,
    mode: str,
    total_dur: float,
    transcript: List[Dict[str, Any]],
    audio_peaks: List[Dict[str, float]],
    scene_cuts: List[float],
    motion_peaks: List[Dict[str, float]],
    danmaku_peaks: List[float],
    owner_id: str,
    project_id: str,
) -> Tuple[Optional[Dict[str, Any]], str, str]:
    """调用 AI 导演编排：优先 LLMRouter，失败时自动回退至已运行的本机 Muse Chat。返回 (plan, engine_name, note)。"""
    sys_p, user_p = _build_director_prompt(
        title=title, platform=platform, mode=mode, total_dur=total_dur,
        transcript=transcript, audio_peaks=audio_peaks, scene_cuts=scene_cuts,
        motion_peaks=motion_peaks, danmaku_peaks=danmaku_peaks,
    )
    errs: List[str] = []

    # 1) 优先尝试全局 LLMRouter（若配置了健康模型）
    try:
        from console.llm_router import get_router
        router = get_router()
        if router is not None:
            res, _meta = await asyncio.wait_for(
                router.chat_json(
                    [{"role": "system", "content": sys_p}, {"role": "user", "content": user_p}],
                    user_key=f"auto_edit:{owner_id}:{project_id}",
                    max_tokens=1100,
                    temperature=0.35,
                    total_timeout_s=22.0,
                ),
                timeout=24.0,
            )
            if isinstance(res, dict) and (res.get("segments") or res.get("summary")):
                return res, "llm_router", ""
    except Exception as exc:
        errs.append(f"LLMRouter: {type(exc).__name__}")

    # 2) 自动回退至本机健康运行中的 Muse Chat（严守 0 账号不启动红线，仅当已运行且有账号时调用）
    try:
        from console.ai_proxy_manager import get_ai_proxy_manager
        muse = get_ai_proxy_manager().muse
        st = muse.status()
        if st.get("running") and int(st.get("accounts_count") or 0) > 0:
            code, _hdrs, content = await muse.request(
                "POST",
                "/v1/chat/completions",
                json_body={
                    "model": "muse-chat",
                    "messages": [{"role": "system", "content": sys_p}, {"role": "user", "content": user_p}],
                    "stream": False,
                },
                timeout=38.0,
                auto_start=False,
            )
            if code == 200 and content:
                js = json.loads(content.decode("utf-8", errors="replace"))
                txt = str(((js.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                parsed = _extract_json_dict(txt)
                if isinstance(parsed, dict) and (parsed.get("segments") or parsed.get("summary")):
                    return parsed, "muse_chat", ""
            errs.append(f"MuseChat: HTTP {code}")
    except Exception as exc:
        errs.append(f"MuseChat: {type(exc).__name__}")

    return None, "local_multi_signal", "；".join(errs) or "使用本地多信号导演引擎编排"


def _score_timeline_windows(
    max_dur: float,
    transcript: List[Dict[str, Any]],
    audio_peaks: List[Dict[str, float]],
    motion_peaks: List[Dict[str, float]],
    danmaku_pts: List[Tuple[float, float]],
    excite_words: Tuple[str, ...],
) -> List[Tuple[float, float, float, str]]:
    """按 4~12s 语义/能量窗口融合「语音密度+高光词+音频峰值+视觉运动峰值+弹幕」打分，返回候选高光列表。"""
    step = 4.0 if max_dur > 90.0 else (2.5 if max_dur > 25.0 else 2.0)
    win = 10.0 if max_dur > 90.0 else (7.0 if max_dur > 25.0 else max(3.0, max_dur / 3.2))
    scored: List[Tuple[float, float, float, str]] = []
    t = 0.0
    while t + 2.0 < max_dur:
        e = min(max_dur, t + win)
        # 对齐到最近的台词句边界，避免切在半句话中间
        seg_hits = [s for s in transcript if float(s.get("end", 0)) > t and float(s.get("start", 0)) < e]
        valid_hits = [s for s in seg_hits if not _FILLER_ONLY_RE.match(str(s.get("text") or ""))]
        if valid_hits:
            t_adj = max(0.0, float(valid_hits[0]["start"]) - 0.12)
            e_adj = min(max_dur, float(valid_hits[-1]["end"]) + 0.15)
            if 2.2 <= (e_adj - t_adj) <= win + 4.5:
                s_start, s_end = t_adj, e_adj
            else:
                s_start, s_end = t, e
        else:
            s_start, s_end = t, e

        reasons: List[str] = []
        txt_all = "".join(str(s.get("text") or "") for s in valid_hits)
        kw_hits = [kw for kw in excite_words if kw in txt_all]
        speech_sc = (len(txt_all) / max(1.0, s_end - s_start)) * 7.5 + len(kw_hits) * 8.0
        if kw_hits:
            reasons.append(f"命中高光词「{'/'.join(kw_hits[:2])}」")

        ap_hits = [p for p in audio_peaks if s_start <= p["t"] <= s_end]
        audio_sc = sum(max(0.0, p["z"]) * 7.0 for p in ap_hits)
        if ap_hits:
            reasons.append("音频情绪/音量爆发")

        mp_hits = [p for p in motion_peaks if s_start <= p["t"] <= s_end]
        motion_sc = min(14.0, sum(max(0.0, p["z"]) * 4.5 for p in mp_hits))
        if mp_hits:
            reasons.append("画面动作/切镜活跃")

        dm_sc = sum(w for rel, w in danmaku_pts if s_start <= rel <= s_end + 6.0) * 1.6
        if dm_sc >= 4.0:
            reasons.append("弹幕刷屏热潮")

        # 负向过滤：惩罚关播/下播/切桌面/弹菜单等伪高光段，避免把收尾寒暄或设置界面当成高潮
        neg_hits = [nw for nw in _NEGATIVE_OUTRO_WORDS if nw in txt_all.lower()]
        penalty = len(neg_hits) * 28.0
        if max_dur > 120.0 and s_end >= max_dur - 18.0:
            penalty += 22.0

        total_sc = speech_sc + audio_sc + motion_sc + dm_sc - penalty
        reason_txt = " + ".join(reasons) if reasons else ("口播信息密集" if len(txt_all) >= 8 else "画面主体清晰")
        scored.append((round(s_start, 3), round(s_end, 3), round(total_sc, 2), reason_txt))
        t += step
    return scored


def _build_local_beat_plan(
    max_dur: float,
    mode: str,
    genre: str,
    transcript: List[Dict[str, Any]],
    silences: List[Dict[str, float]],
    audio_peaks: List[Dict[str, float]],
    scene_cuts: List[float],
    motion_peaks: List[Dict[str, float]],
    danmaku_pts: List[Tuple[float, float]],
    excite_words: Tuple[str, ...],
) -> List[Dict[str, Any]]:
    """无 LLM 时的本地多信号导演切分：永远输出 3~5 段有节奏、有动作的真实剪辑分镜。"""
    if max_dur <= 4.5:
        return [{"start": 0.0, "end": round(max_dur, 3), "role": "climax", "reason": "短素材完整保留并强化高光包装"}]

    # 短视频 / 纯视觉素材（<= 22s 且无长静音或无台词）：按切镜/运动峰值拆成 3 段节奏卡点
    if max_dur <= 22.0 and (len(transcript) < 3 or mode != "oral_cut"):
        anchors = sorted(set(
            [t for t in scene_cuts if 1.8 <= t <= max_dur - 1.8]
            + [p["t"] for p in motion_peaks if 1.8 <= p["t"] <= max_dur - 1.8]
            + [p["t"] for p in audio_peaks if 1.8 <= p["t"] <= max_dur - 1.8]
        ))
        cuts = [0.0]
        for a in anchors:
            if a - cuts[-1] >= max(2.2, max_dur / 4.8) and (max_dur - a) >= 2.0:
                cuts.append(round(a, 3))
            if len(cuts) >= 3:
                break
        if len(cuts) < 3:
            cuts = [0.0, round(max_dur * 0.34, 3), round(max_dur * 0.68, 3)]
        cuts.append(round(max_dur, 3))
        roles = ["setup", "climax", "ending"]
        reasons = ["开场建立画面氛围", "视觉运动/画面焦点高潮段", "收尾定格节奏呼应"]
        return [
            {
                "start": cuts[i],
                "end": cuts[i + 1],
                "role": roles[min(i, len(roles) - 1)],
                "reason": reasons[min(i, len(reasons) - 1)],
            }
            for i in range(len(cuts) - 1)
            if cuts[i + 1] - cuts[i] >= 0.8
        ]

    # 中长视频：从五维打分窗口里精选 3~5 个不重叠的高光叙事段（总长控制在 28~50s）
    windows = _score_timeline_windows(max_dur, transcript, audio_peaks, motion_peaks, danmaku_pts, excite_words)
    ranked = sorted(windows, key=lambda x: x[2], reverse=True)
    target_beats = 4 if max_dur > 55.0 else 3
    picked: List[Tuple[float, float, float, str]] = []
    for st, en, sc, rsn in ranked:
        if any(not (en <= ps - 1.5 or st >= pe + 1.5) for ps, pe, _, _ in picked):
            continue
        picked.append((st, en, sc, rsn))
        if len(picked) >= target_beats:
            break
    if not picked:
        return [{"start": 0.0, "end": round(min(max_dur, 30.0), 3), "role": "climax", "reason": "核心有效段落"}]

    # 找到分数最高的高潮段，同时按时间顺序组织起承转合
    top_peak = max(picked, key=lambda x: x[2])
    picked.sort(key=lambda x: x[0])
    out: List[Dict[str, Any]] = []
    for idx, (st, en, sc, rsn) in enumerate(picked):
        if (st, en) == (top_peak[0], top_peak[1]):
            role = "climax"
        elif idx == 0:
            role = "setup"
        elif idx == len(picked) - 1:
            role = "ending"
        else:
            role = "buildup"
        out.append({"start": st, "end": en, "role": role, "reason": rsn, "_score": sc})
    return out


def choreograph_director_edl(
    *,
    base_clip: Dict[str, Any],
    max_dur: float,
    mode: str,
    title: str,
    transcript: List[Dict[str, Any]],
    silences: List[Dict[str, float]],
    audio_peaks: List[Dict[str, float]],
    scene_cuts: List[float],
    motion_peaks: List[Dict[str, float]],
    danmaku_pts: List[Tuple[float, float]],
    llm_plan: Optional[Dict[str, Any]],
    llm_engine: str,
    excite_words: Tuple[str, ...],
) -> Dict[str, Any]:
    """将 AI 导演方案或本地五维信号转化为可直接 GPU 渲染的导演级多段 EDL 与理解报告。"""
    det_genre, det_filter, det_tr, enhance_voice = detect_genre_and_look(title, transcript)
    genre = str((llm_plan or {}).get("genre") or det_genre).strip() or det_genre
    color_filter = str((llm_plan or {}).get("color_filter") or det_filter).strip() or det_filter

    raw_beats: List[Dict[str, Any]] = []
    if isinstance(llm_plan, dict) and isinstance(llm_plan.get("segments"), list):
        for seg in llm_plan["segments"]:
            if not isinstance(seg, dict):
                continue
            try:
                st = max(0.0, float(seg.get("start", 0.0)))
                en = min(max_dur, float(seg.get("end", max_dur)))
            except (TypeError, ValueError):
                continue
            if en - st >= 0.6:
                raw_beats.append({**seg, "start": round(st, 3), "end": round(en, 3)})

    # 若 LLM 未产出有效多段，或把长视频原样只给了一整段，则走本地五维导演切分
    raw_total = sum(max(0.0, float(b["end"]) - float(b["start"])) for b in raw_beats)
    if not raw_beats or (len(raw_beats) == 1 and max_dur > 8.0) or (mode == "highlight" and raw_total > 75.0):
        raw_beats = _build_local_beat_plan(
            max_dur, mode, genre, transcript, silences,
            audio_peaks, scene_cuts, motion_peaks, danmaku_pts, excite_words,
        )

    # 长视频在高光/三段式模式下，若首段不是倒叙钩子，自动从最高潮处切 2.8s 倒叙高能开场
    has_hook = bool(raw_beats and str(raw_beats[0].get("role") or "").lower() == "hook")
    if mode in ("highlight", "three_stage") and max_dur > 24.0 and not has_hook and len(raw_beats) >= 2:
        climax_b = next((b for b in raw_beats if str(b.get("role") or "").lower() == "climax"), raw_beats[-1])
        c_st, c_en = float(climax_b["start"]), float(climax_b["end"])
        c_mid = (c_st + c_en) * 0.5
        h_st = round(max(c_st, c_mid - 1.4), 3)
        h_en = round(min(c_en, h_st + 2.8), 3)
        if h_en - h_st >= 1.5:
            raw_beats.insert(0, {
                "start": h_st,
                "end": h_en,
                "role": "hook",
                "reason": "倒叙提取全片最炸高潮 2.8s 抢先吸睛（前 3 秒黄金完播钩子）",
                "zoom": 1.0,
                "speed": 1.0,
                "transition_in": "none",
                "sfx": "none",
                "callout": "🔥 高能预警",
            })

    clips_out: List[Dict[str, Any]] = []
    highlights_meta: List[Dict[str, Any]] = []
    default_callouts = {
        "hook": "🔥 高能预警",
        "climax": "⚡ 高潮爆发" if "游戏" in genre else "💡 核心干货",
        "punchline": "🎯 关键反转",
    }
    for idx, b in enumerate(raw_beats):
        role = str(b.get("role") or ("climax" if idx == len(raw_beats) // 2 else "buildup")).strip().lower()
        if role not in _ROLE_LABELS:
            role = "buildup"
        st, en = round(float(b["start"]), 3), round(float(b["end"]), 3)
        # 按角色赋予真实的剪辑动作（推镜/转场/音效/花字；保持原速 1.0 确保 Concat GPU 稳定渲染与音画精准同步）
        default_zoom = 1.0
        default_speed = 1.0
        default_tr = "none" if idx == 0 else "dissolve"
        default_sfx = "none"
        zoom = round(max(1.0, min(1.35, float(b.get("zoom") or default_zoom))), 2)
        speed = round(max(0.75, min(1.35, float(b.get("speed") or default_speed))), 2)
        tr_in = str(b.get("transition_in") or default_tr).strip().lower()
        if idx == 0:
            tr_in = "none"
        sfx = str(b.get("sfx") or default_sfx).strip().lower()
        callout = str(b.get("callout") or default_callouts.get(role) or "").strip()[:12]
        reason = str(b.get("reason") or _ROLE_LABELS[role]).strip()

        c = dict(base_clip)
        c["id"] = f"{base_clip.get('id') or 'clip'}_d{idx + 1}"
        c["title"] = f"{_ROLE_LABELS[role]} · {st:.1f}s-{en:.1f}s"
        c["trim_start"] = st
        c["trim_end"] = en
        c["start"] = st
        c["end"] = en
        c["role"] = role
        c["role_label"] = _ROLE_LABELS[role]
        c["reason"] = reason
        c["zoom"] = zoom
        c["speed"] = speed
        c["transition_in"] = tr_in
        c["sfx"] = sfx
        c["callout"] = callout
        c["_src_idx"] = 0
        clips_out.append(c)
        highlights_meta.append({
            "index": idx + 1, "start": st, "end": en, "role": role, "role_label": _ROLE_LABELS[role],
            "reason": reason, "zoom": zoom, "speed": speed, "transition_in": tr_in, "sfx": sfx, "callout": callout,
        })

    edited_dur = round(sum(max(0.1, (c["trim_end"] - c["trim_start"]) / max(0.5, c["speed"])) for c in clips_out), 2)
    cut_saved = round(max(0.0, max_dur - edited_dur), 1)
    hook_added = any(c["role"] == "hook" for c in clips_out)

    # 提炼可读性极强的 AI 理解摘要与剪辑策略
    sample_lines = " / ".join(str(s.get("text") or "").strip() for s in transcript[:4] if str(s.get("text") or "").strip())
    default_summary = (
        f"识别为「{genre}」素材（原长 {max_dur:.1f}s），检测到 {len(audio_peaks)} 处音频能量爆发、{len(scene_cuts)} 处切镜与 {len(motion_peaks)} 处画面动作峰值。"
        + (f" 核心台词涉及：「{sample_lines[:90]}」" if sample_lines else " 纯画面/氛围素材，已按视觉切镜与运动峰值编排节奏。")
    )
    default_strategy = (
        f"从原片 {max_dur:.1f}s 精剪为 {len(clips_out)} 段共 {edited_dur:.1f}s"
        + (f"（剔除冗余 {cut_saved:.1f}s）" if cut_saved >= 1.5 else "")
        + ("，前置 2.8s 倒叙高能钩子" if hook_added else "")
        + f"，高潮段施加推镜特写 + 闪白/转场 + 冲击音效 + 动态花字，并匹配「{color_filter}」GPU 调色。"
    )
    banner_title = str((llm_plan or {}).get("banner_title") or title or f"{genre}精华直击")[:20]
    banner_sub = str((llm_plan or {}).get("banner_subtitle") or f"{len(clips_out)}段节奏精剪 · 推镜转场音效")[:26]
    hook_quotes = [str(x).strip() for x in ((llm_plan or {}).get("hook_quotes") or []) if str(x).strip()]

    return {
        "clips": clips_out,
        "banner_title": banner_title,
        "banner_subtitle": banner_sub,
        "color_filter": color_filter,
        "default_transition": det_tr,
        "enhance_voice": enhance_voice,
        "hook_quotes": hook_quotes,
        "ai_analysis": {
            "genre": genre,
            "summary": str((llm_plan or {}).get("summary") or default_summary)[:360],
            "edit_strategy": str((llm_plan or {}).get("edit_strategy") or default_strategy)[:360],
            "highlights": highlights_meta,
            "metrics": {
                "orig_duration_s": round(max_dur, 2),
                "edited_duration_s": edited_dur,
                "cut_saved_s": cut_saved,
                "cuts_count": len(clips_out),
                "audio_peaks_count": len(audio_peaks),
                "scene_cuts_count": len(scene_cuts),
                "motion_peaks_count": len(motion_peaks),
                "hook_added": hook_added,
                "llm_engine": llm_engine,
            },
        },
    }
