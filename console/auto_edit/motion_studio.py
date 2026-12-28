# -*- coding: utf-8 -*-
"""Leo-Style 零实拍爆款动效科普短视频引擎（AI 分镜 + WordBoundary 配音 + 11 套动效模板 + 母带混音）。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from console.atomic_io import atomic_write_json
from console.ffmpeg_utils import find_cjk_font, find_ffmpeg, probe_media
from .ai_pipeline import synthesize_tts_audio
from .ass_builder import generate_ass_file
from .audio_master import mix_bgm_with_sidechain_ducking, swap_bgm_fast
from .clip_guard import strip_thinking_and_parse_json

_log = logging.getLogger("console.auto_edit.motion_studio")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

MOTION_THEMES: Dict[str, Dict[str, Any]] = {
    "dark_yellow": {
        "id": "dark_yellow", "name": "黑金爆款科普",
        "bg": (12, 14, 22), "card": (24, 28, 42), "accent": (255, 214, 51),
        "danger": (255, 77, 79), "text": (248, 250, 252), "muted": (156, 163, 175),
    },
    "apple": {
        "id": "apple", "name": "极简冷白科技",
        "bg": (245, 247, 250), "card": (255, 255, 255), "accent": (0, 113, 227),
        "danger": (225, 29, 72), "text": (17, 24, 39), "muted": (100, 116, 139),
    },
    "claude": {
        "id": "claude", "name": "暖米人文洞察",
        "bg": (247, 243, 236), "card": (255, 252, 246), "accent": (217, 119, 6),
        "danger": (220, 38, 38), "text": (36, 31, 27), "muted": (120, 113, 108),
    },
    "financial": {
        "id": "financial", "name": "深蓝商业金融",
        "bg": (10, 22, 40), "card": (18, 38, 66), "accent": (56, 189, 248),
        "danger": (244, 63, 94), "text": (241, 245, 249), "muted": (148, 163, 184),
    },
    "terminal": {
        "id": "terminal", "name": "极客黑客终端",
        "bg": (9, 13, 10), "card": (18, 28, 21), "accent": (34, 197, 94),
        "danger": (248, 113, 113), "text": (220, 252, 231), "muted": (134, 239, 172),
    },
}

SCENE_TEMPLATES: List[Dict[str, str]] = [
    {"type": "hook", "name": "黄金3秒开场", "desc": "大字砸屏 + 反差数字冲击"},
    {"type": "versus", "name": "双雄对比 PK", "desc": "新旧方案/误区真相上下对撞"},
    {"type": "flow", "name": "架构流程拆解", "desc": "步骤节点连线 + 逐级推进"},
    {"type": "bignumber", "name": "巨型数字冲击", "desc": "大字指标 + 核心结论横幅"},
    {"type": "bars", "name": "数据柱状对比", "desc": "多维实测条形对比"},
    {"type": "analogy", "name": "人话类比翻译", "desc": "晦涩概念 -> 生活化比喻"},
    {"type": "code", "name": "极客终端演示", "desc": "仿真终端代码块 + 人话解读"},
    {"type": "timeline", "name": "演进时间轴", "desc": "年份徽章 + 关键里程碑"},
    {"type": "quote", "name": "大字金句洞察", "desc": "高对比引述卡 + 作者铭牌"},
    {"type": "media", "name": "图文重点卡片", "desc": "核心要点角标与图文说明"},
    {"type": "outro", "name": "结尾总结互动", "desc": "一图带走清单 + 评论提问引导"},
]

VOICE_PRESETS: List[Dict[str, str]] = [
    {"id": "zh-CN-YunxiNeural", "name": "云希（爆款科技男声）", "rate": "+18%"},
    {"id": "zh-CN-XiaoxiaoNeural", "name": "晓晓（清脆知性女声）", "rate": "+16%"},
    {"id": "zh-CN-YunjianNeural", "name": "云健（沉稳商业解说）", "rate": "+15%"},
    {"id": "zh-CN-XiaoyiNeural", "name": "晓伊（活力种草女声）", "rate": "+18%"},
]


def _fallback_motion_script(topic: str, platform: str, theme: str) -> Dict[str, Any]:
    clean = str(topic or "AI 效率革命").strip()[:40]
    return {
        "title": f"30秒看懂：{clean}"[:18],
        "subtitle": "核心逻辑与实战拆解",
        "theme": theme if theme in MOTION_THEMES else "dark_yellow",
        "platform": platform or "douyin",
        "publish_title": f"为什么大家都在聊「{clean}」？30秒讲透底层逻辑！",
        "publish_desc": f"一条视频彻底搞懂 {clean} 的核心原理与普通人落地方法，建议先收藏再看。",
        "hashtags": ["科普", "干货分享", "认知提升", clean[:10].replace(" ", "")],
        "scenes": [
            {
                "type": "hook", "heading": clean[:14], "badge": "黄金3秒",
                "big_value": "3x", "points": ["90%的人其实理解反了"],
                "narration": f"你以为{clean}只是概念炒作？其实背后藏着三倍效率差。",
                "emphasis": [clean[:8], "三倍效率"], "red_words": ["理解反了"],
            },
            {
                "type": "versus", "heading": "传统做法 vs 新范式", "badge": "核心对比",
                "points": ["旧思路：堆时间靠人工硬扛", "新范式：标准化流水线自动放大"],
                "narration": "传统做法靠人工堆时间，而新范式把流程拆成模块，自动放大十倍产出。",
                "emphasis": ["标准化", "十倍产出"], "red_words": ["人工堆时间"],
            },
            {
                "type": "flow", "heading": "三步落地拆解", "badge": "实操路径",
                "points": ["1. 锁定高频痛点场景", "2. 搭建最小可用闭环", "3. 数据反馈持续迭代"],
                "narration": "具体落地只需三步：先锁痛点，再搭闭环，最后用数据反馈持续迭代。",
                "emphasis": ["三步", "闭环", "数据反馈"], "red_words": [],
            },
            {
                "type": "outro", "heading": "一图带走总结", "badge": "收藏备用",
                "points": ["抓住本质反差", "用工具替代重复劳动", "评论区聊聊你的实战体验"],
                "narration": "记住这三条，点赞收藏防走丢，你在实际工作中遇到过类似痛点吗？评论区聊聊。",
                "emphasis": ["点赞收藏", "评论区"], "red_words": [],
            },
        ],
    }


async def generate_motion_script(
    topic: str,
    *,
    platform: str = "douyin",
    theme: str = "dark_yellow",
    context_text: str = "",
    owner_id: str = "admin",
) -> Dict[str, Any]:
    """调用内置统一 AI 反代（免费 Mistral/Claude 号池）将选题/热点转化为 4~6 镜爆款科普分镜 JSON。"""
    clean_topic = str(topic or "").strip()
    if not clean_topic:
        raise ValueError("选题或热点标题不能为空")
    theme_id = theme if theme in MOTION_THEMES else "dark_yellow"
    sys_p = (
        "你是顶级抖音/视频号硬核科普与商业洞察短视频总编导。严格遵循前3秒反常识/数字冲击钩子、每5秒推进一个新信息点、"
        "总字数180~300字、口播自然口语化的爆款规律。只输出一个合法 JSON 对象，字段如下：\n"
        '{"title":"不超过14字封面主标题","subtitle":"不超过16字封面副标题",'
        '"publish_title":"不超过30字爆款发布标题","publish_desc":"不超过80字简介",'
        '"hashtags":["标签1","标签2","标签3"],'
        '"scenes":[{"type":"hook|versus|flow|bignumber|bars|analogy|code|timeline|quote|media|outro",'
        '"heading":"不超过12字屏幕大标题","badge":"不超过6字角标","big_value":"可选冲击数字如98%或10x",'
        '"points":["要点1","要点2","要点3"],"narration":"30~60字自然口播台词",'
        '"emphasis":["需要亮黄放大的核心词"],"red_words":["需要警示红放大的反转/痛点词"]}]}'
    )
    user_p = (
        f"选题/热点：{clean_topic}\n目标平台：{platform}\n视觉主题：{theme_id}\n"
        + (f"补充背景/热点摘要：{context_text[:800]}\n" if context_text else "")
        + "请编排 4~6 个高节奏分镜（首镜必须是 hook，尾镜必须是 outro），确保 JSON 合法。"
    )
    engine_used = "local_fallback"
    parsed: Optional[Dict[str, Any]] = None
    last_err = ""
    from console.ai_proxy_unified import unified_chat_non_stream
    # 优先尝试 auto，若首轮命中异常池（如失效会话），自动切到健康 Mistral 池二次重试，确保真实 AI 出稿
    for try_model in ("auto", "mistral-large-4-0"):
        try:
            res = await asyncio.wait_for(
                unified_chat_non_stream(
                    {
                        "model": try_model,
                        "messages": [{"role": "system", "content": sys_p}, {"role": "user", "content": user_p}],
                        "temperature": 0.45,
                        "max_tokens": 1600,
                        "thinking": False,
                    },
                    uid=owner_id or "admin",
                    is_admin=True,
                    timeout=45.0,
                ),
                timeout=50.0,
            )
            if isinstance(res, dict) and res.get("ok"):
                payload = (
                    res.get("data")
                    if isinstance(res.get("data"), dict)
                    else (res.get("payload") if isinstance(res.get("payload"), dict) else res)
                )
                raw = str(((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                cand = strip_thinking_and_parse_json(raw)
                if isinstance(cand, dict) and isinstance(cand.get("scenes"), list) and cand["scenes"]:
                    parsed = cand
                    prov = str(res.get("provider") or payload.get("unified_provider") or "unified")
                    mdl = str(res.get("model") or payload.get("unified_model") or try_model)
                    engine_used = f"unified:{prov}/{mdl}"
                    break
                last_err = f"{try_model}: 返回非有效分镜 JSON"
            else:
                last_err = f"{try_model}: {(res or {}).get('error') or 'unavailable'}"
        except Exception as exc:
            last_err = f"{try_model}: {type(exc).__name__}: {exc}"
    if parsed is None:
        _log.warning("[motion_studio] AI 分镜生成降级 local_fallback: %s", last_err)
        parsed = _fallback_motion_script(clean_topic, platform, theme_id)
    parsed["theme"] = theme_id
    parsed["platform"] = platform or "douyin"
    parsed["engine"] = engine_used
    if last_err and engine_used == "local_fallback":
        parsed["fallback_reason"] = last_err[:240]
    return parsed


def _load_pil_font(size: int) -> Any:
    from PIL import ImageFont  # type: ignore
    fp = find_cjk_font()
    if fp and Path(fp).is_file():
        try:
            return ImageFont.truetype(str(fp), size=size)
        except Exception:
            pass
    for fallback in (r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
        if Path(fallback).is_file():
            try:
                return ImageFont.truetype(fallback, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _wrap_text(text: str, max_chars: int) -> List[str]:
    s = str(text or "").strip()
    if not s:
        return []
    out: List[str] = []
    cur = ""
    for ch in s:
        if ch == "\n":
            if cur:
                out.append(cur)
                cur = ""
            continue
        cur += ch
        if len(cur) >= max_chars:
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


def _render_scene_frame(
    scene: Dict[str, Any],
    *,
    theme: Dict[str, Any],
    scene_idx: int,
    total_scenes: int,
    out_png: Path,
    is_cover: bool = False,
) -> Path:
    """绘制 1080x1920 竖屏安全区分镜底图或 9:16 爆款封面（纯 Pillow，零外部依赖）。"""
    from PIL import Image, ImageDraw  # type: ignore

    W, H = 1080, 1920
    img = Image.new("RGB", (W, H), theme["bg"])
    draw = ImageDraw.Draw(img)
    bg, card, accent, danger, fg, muted = (
        theme["bg"], theme["card"], theme["accent"], theme["danger"], theme["text"], theme["muted"]
    )
    # 细腻网格纹理与顶部发光装饰条
    grid_col = tuple(min(255, c + 10) if c < 128 else max(0, c - 12) for c in bg)
    for gx in range(0, W, 90):
        draw.line([(gx, 0), (gx, H)], fill=grid_col, width=1)
    for gy in range(0, H, 90):
        draw.line([(0, gy), (W, gy)], fill=grid_col, width=1)

    # 顶部步骤进度条（安全区 Y=155，防抖音顶部状态栏遮挡）
    if not is_cover and total_scenes > 1:
        seg_w = (W - 180 - (total_scenes - 1) * 14) // total_scenes
        for i in range(total_scenes):
            x0 = 90 + i * (seg_w + 14)
            col = accent if i <= scene_idx else card
            draw.rounded_rectangle([x0, 150, x0 + seg_w, 162], radius=6, fill=col)

    stype = str(scene.get("type") or "media").lower()
    badge = str(scene.get("badge") or stype.upper())[:10]
    heading = str(scene.get("heading") or scene.get("title") or "")[:24]
    big_val = str(scene.get("big_value") or "").strip()[:14]
    points = [str(p).strip() for p in (scene.get("points") or []) if str(p).strip()][:4]

    f_badge = _load_pil_font(34)
    f_title = _load_pil_font(78 if is_cover or stype == "hook" else 64)
    f_big = _load_pil_font(132)
    f_body = _load_pil_font(44)

    # 顶部角标胶囊（避开右侧互动栏，限定在 X=88..910）
    draw.rounded_rectangle([88, 215, 88 + max(180, len(badge) * 44 + 64), 282], radius=32, fill=accent)
    draw.text((120, 227), badge, font=f_badge, fill=bg)

    # 主标题（自动折行，最多 2 行）
    y = 325
    for line in _wrap_text(heading, 11 if (is_cover or stype == "hook") else 13)[:3]:
        draw.text((88, y), line, font=f_title, fill=fg)
        y += 96 if (is_cover or stype == "hook") else 82

    # 巨型冲击数字卡
    if big_val:
        y += 18
        draw.rounded_rectangle([88, y, 920, y + 210], radius=28, fill=card, outline=accent, width=4)
        draw.text((132, y + 34), big_val, font=f_big, fill=accent)
        y += 245

    # 场景内容要点卡片区（严格留在 Y <= 1340，底部给 Karaoke 字幕留出安全区）
    y = max(y + 24, 620)
    for idx_p, pt in enumerate(points):
        if y > 1220:
            break
        box_h = 128 if len(pt) <= 18 else 172
        border_c = danger if (stype == "versus" and idx_p == 0) else accent
        draw.rounded_rectangle([88, y, 920, y + box_h], radius=24, fill=card, outline=border_c, width=3)
        if stype == "bars":
            bar_w = int((920 - 150) * max(0.32, 0.95 - idx_p * 0.22))
            draw.rounded_rectangle([120, y + box_h - 24, 120 + bar_w, y + box_h - 10], radius=7, fill=border_c)
        ty = y + 30
        for pline in _wrap_text(pt, 17)[:2]:
            draw.text((124, ty), pline, font=f_body, fill=fg)
            ty += 56
        y += box_h + 26

    out_png.parent.mkdir(parents=True, exist_ok=True)
    if out_png.suffix.lower() in (".jpg", ".jpeg"):
        img.save(str(out_png), format="JPEG", quality=92)
    else:
        img.save(str(out_png), format="PNG")
    return out_png


def _run_ff_cmd(cmd: List[str], timeout_s: float = 180.0) -> Tuple[int, str]:
    res = subprocess.run(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        timeout=max(15.0, float(timeout_s)), creationflags=_CREATE_NO_WINDOW, check=False,
    )
    return res.returncode, (res.stderr or "")[-400:]


async def render_motion_episode(
    script: Dict[str, Any],
    work_dir: Path,
    *,
    voice: str = "zh-CN-YunxiNeural",
    rate: str = "+18%",
    bgm_path: Optional[Path] = None,
    bgm_volume: float = 0.22,
    progress_cb: Optional[Any] = None,
) -> Dict[str, Any]:
    """完整执行动效科普视频渲染：WordBoundary配音 -> 分镜帧与运镜 -> 干声母版 -> 关键词字幕 -> 侧链母带混音。"""
    t0 = time.monotonic()
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("未找到可用的 FFmpeg，无法渲染动效视频")
    scenes = [s for s in (script.get("scenes") or []) if isinstance(s, dict)]
    if not scenes:
        raise ValueError("分镜列表 scenes 不能为空")

    work_dir.mkdir(parents=True, exist_ok=True)
    theme_id = str(script.get("theme") or "dark_yellow")
    theme = MOTION_THEMES.get(theme_id) or MOTION_THEMES["dark_yellow"]
    platform = str(script.get("platform") or "douyin")
    slug = re.sub(r"[^a-zA-Z0-9_-]", "", str(script.get("slug") or uuid.uuid4().hex[:8])) or "episode"

    def _step(pct: float, stage: str, msg: str) -> None:
        if callable(progress_cb):
            try:
                progress_cb(pct, stage, msg)
            except Exception:
                pass

    _step(0.08, "cover", "正在生成 9:16 高清封面与分镜画布")
    cover_path = work_dir / f"{slug}_cover.jpg"
    cover_scene = {
        "type": "hook",
        "badge": str(scenes[0].get("badge") or "深度拆解"),
        "heading": str(script.get("title") or scenes[0].get("heading") or "热点深度拆解"),
        "big_value": str(scenes[0].get("big_value") or ""),
        "points": [str(script.get("subtitle") or "")] + list(scenes[0].get("points") or [])[:1],
    }
    await asyncio.to_thread(
        _render_scene_frame, cover_scene, theme=theme, scene_idx=0,
        total_scenes=len(scenes), out_png=cover_path, is_cover=True,
    )

    clip_files: List[Path] = []
    ass_subs: List[Dict[str, Any]] = []
    timeline_scenes: List[Dict[str, Any]] = []
    cursor_s = 0.0

    for idx, sc in enumerate(scenes):
        _step(0.15 + 0.45 * (idx / len(scenes)), "scene_build", f"正在合成第 {idx + 1}/{len(scenes)} 镜配音与画面")
        narration = str(sc.get("narration") or sc.get("heading") or "").strip()
        audio_p = work_dir / f"s_{idx:02d}.mp3"
        tts_res = await synthesize_tts_audio(narration, audio_p, voice=voice, rate=rate)
        dur_s = max(2.2, float(tts_res.get("duration_s") or 3.0) + 0.25)
        img_p = work_dir / f"s_{idx:02d}.png"
        await asyncio.to_thread(
            _render_scene_frame, sc, theme=theme, scene_idx=idx,
            total_scenes=len(scenes), out_png=img_p, is_cover=False,
        )
        seg_mp4 = work_dir / f"s_{idx:02d}.mp4"
        frames = max(30, int(round(dur_s * 30)))
        vf = f"scale=1134:2016,zoompan=z='min(zoom+0.0005,1.06)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps=30,format=yuv420p"
        cmd = [
            ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-loop", "1", "-i", str(img_p), "-i", str(audio_p),
            "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-t", f"{dur_s:.3f}", str(seg_mp4),
        ]
        rc, err = await asyncio.to_thread(_run_ff_cmd, cmd, 120.0)
        if rc != 0 or not seg_mp4.is_file():
            raise RuntimeError(f"第 {idx + 1} 镜渲染失败: {err}")
        clip_files.append(seg_mp4)
        words = [
            {"word": w["word"], "text": w["text"],
             "start": round(cursor_s + float(w["start"]), 3),
             "end": round(cursor_s + float(w["end"]), 3)}
            for w in (tts_res.get("words") or [])
        ]
        ass_subs.append({
            "start": round(cursor_s, 3),
            "end": round(cursor_s + dur_s - 0.12, 3),
            "text": re.sub(r"[\s,，、。.;；]+$", "", narration),
            "words": words,
            "is_hook": idx == 0,
            "emphasis": list(sc.get("emphasis") or []),
            "red_words": list(sc.get("red_words") or []),
        })
        timeline_scenes.append({"index": idx + 1, "type": sc.get("type"), "start": round(cursor_s, 3), "duration": round(dur_s, 3)})
        cursor_s += dur_s

    _step(0.68, "concat_and_sub", "正在拼接干声母版并烧录关键词放大字幕")
    concat_txt = work_dir / "concat.txt"
    concat_txt.write_text("\n".join(f"file '{p.name}'" for p in clip_files) + "\n", encoding="utf-8")
    ass_path = work_dir / "captions.ass"
    generate_ass_file(ass_subs, ass_path, platform=platform, width=1080, height=1920, style="viral_yellow")
    dry_mp4 = work_dir / f"{slug}_dry.mp4"
    raw_concat = work_dir / f"{slug}_raw.mp4"
    rc1, err1 = await asyncio.to_thread(
        _run_ff_cmd,
        [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(raw_concat)],
        120.0,
    )
    if rc1 != 0 or not raw_concat.is_file():
        raise RuntimeError(f"分镜拼接失败: {err1}")
    # 在 work_dir 下以相对文件名烧录 ASS 字幕，彻底规避 Windows 盘符冒号转义问题
    sub_res = await asyncio.to_thread(
        subprocess.run,
        [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-i", raw_concat.name, "-vf", f"ass={ass_path.name}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "copy", "-movflags", "+faststart", dry_mp4.name],
        cwd=str(work_dir), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", timeout=180, creationflags=_CREATE_NO_WINDOW, check=False,
    )
    if sub_res.returncode != 0 or not dry_mp4.is_file():
        raise RuntimeError(f"字幕烧录失败: {(sub_res.stderr or '')[-300:]}")

    _step(0.86, "audio_master", "正在执行人声侧链闪避与 EBU R128 (-16 LUFS) 母带混音")
    final_mp4 = work_dir / f"{slug}_final.mp4"
    mix_res = await asyncio.to_thread(
        mix_bgm_with_sidechain_ducking, dry_mp4, bgm_path, final_mp4, bgm_volume=bgm_volume
    )
    if not mix_res.get("ok") or not final_mp4.is_file():
        raise RuntimeError(f"母带混音失败: {mix_res.get('error')}")

    timeline_json = work_dir / "timeline.json"
    atomic_write_json(timeline_json, {"slug": slug, "total_duration_s": round(cursor_s, 3), "scenes": timeline_scenes})
    pub_txt = work_dir / "publish_info.txt"
    tags_str = " ".join(f"#{str(t).lstrip('#')}" for t in (script.get("hashtags") or []))
    pub_txt.write_text(
        f"标题：{script.get('publish_title') or script.get('title')}\n"
        f"简介：{script.get('publish_desc') or ''}\n话题：{tags_str}\n",
        encoding="utf-8",
    )
    _step(1.0, "done", "动效成片与 9:16 封面已生成")
    info = probe_media(final_mp4)
    return {
        "ok": True,
        "slug": slug,
        "final_path": str(final_mp4),
        "dry_path": str(dry_mp4),
        "cover_path": str(cover_path),
        "duration_s": round(float(info.get("duration_s") or cursor_s), 2),
        "audio_mode": mix_res.get("mode", ""),
        "elapsed_s": round(time.monotonic() - t0, 2),
        "publish_title": str(script.get("publish_title") or script.get("title") or ""),
        "publish_desc": str(script.get("publish_desc") or ""),
        "hashtags": list(script.get("hashtags") or []),
    }
