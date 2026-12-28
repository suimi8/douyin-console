# -*- coding: utf-8 -*-
"""服务端无头多模态视觉高光分析器（抽关键帧拼图 -> 视觉 LLM 看画面打分 -> 失败自动降级纯视觉运动分）。"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Sequence

from console.auto_edit.clip_guard import strip_thinking_and_parse_json
from console.ffmpeg_utils import find_ffmpeg

_log = logging.getLogger("console.auto_edit.vision_highlight")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _build_contact_sheet_b64(video_path: Path, timestamps: Sequence[float]) -> str:
    """将 4~6 个候选时刻的画面抽帧并拼成一张带时间戳标注的紧凑网格图（JPEG base64），供多模态 LLM 看图选高光。"""
    ff = find_ffmpeg()
    if not ff or not video_path.is_file() or not timestamps:
        return ""
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except Exception:
        return ""
    thumbs: List[tuple[float, Any]] = []
    for t in list(timestamps)[:6]:
        cmd = [
            ff, "-hide_banner", "-loglevel", "error",
            "-ss", f"{max(0.1, float(t)):.2f}", "-i", str(video_path),
            "-frames:v", "1", "-vf", "scale=480:-2", "-f", "image2pipe", "-vcodec", "mjpeg", "-",
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, creationflags=_CREATE_NO_WINDOW, check=False)
        if res.returncode == 0 and res.stdout:
            try:
                im = Image.open(io.BytesIO(res.stdout)).convert("RGB")
                thumbs.append((float(t), im))
            except Exception:
                continue
    if not thumbs:
        return ""
    cols = 2 if len(thumbs) <= 4 else 3
    rows = (len(thumbs) + cols - 1) // cols
    tw, th = thumbs[0][1].size
    sheet = Image.new("RGB", (cols * tw, rows * th), (12, 14, 20))
    draw = ImageDraw.Draw(sheet)
    for idx, (t, im) in enumerate(thumbs):
        r, c = divmod(idx, cols)
        x0, y0 = c * tw, r * th
        sheet.paste(im.resize((tw, th)), (x0, y0))
        draw.rectangle([(x0 + 6, y0 + 6), (x0 + 112, y0 + 30)], fill=(0, 0, 0))
        draw.text((x0 + 12, y0 + 11), f"#{idx + 1} {t:.1f}s", fill=(255, 224, 68))
    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=76)
    return base64.b64encode(buf.getvalue()).decode("ascii")


async def analyze_visual_highlights(
    video_path: Path,
    candidate_times: Sequence[float],
    *,
    title: str = "",
    owner_id: str = "admin",
) -> Dict[str, Any]:
    """调用多模态视觉 LLM 真正“看画面”识别击杀/团战/爆笑名场面，返回高光时刻与画面描述。"""
    times = [round(float(t), 1) for t in list(candidate_times)[:6] if float(t) >= 0.0]
    if not times:
        return {"ok": False, "visual_notes": "", "best_times": []}
    b64 = await asyncio.to_thread(_build_contact_sheet_b64, video_path, times)
    if not b64:
        return {"ok": False, "visual_notes": "", "best_times": []}
    try:
        from console.ai_proxy_unified import unified_chat_non_stream
        u_res = await asyncio.wait_for(
            unified_chat_non_stream(
                {
                    "model": "auto",
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": (
                                        f"这是视频《{title or '直播录播'}》不同时间点的关键帧拼图（左上角标了序号与秒数）。"
                                        "请真正看画面内容，判断哪些画面是高能操作/团战击杀/表情名场面，哪些是平淡走路/发呆/广告。"
                                        '只返回合法 JSON：{"scene_summary":"一句话概括画面内容","best_times":[秒数1,秒数2],"avoid_times":[秒数]}'
                                    ),
                                },
                                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                            ],
                        }
                    ],
                    "temperature": 0.2,
                    "max_tokens": 350,
                    "thinking": False,
                },
                uid=owner_id or "admin",
                is_admin=True,
                timeout=30.0,
            ),
            timeout=35.0,
        )
        if isinstance(u_res, dict) and u_res.get("ok"):
            payload = u_res.get("data") if isinstance(u_res.get("data"), dict) else u_res
            raw = str(((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
            parsed = strip_thinking_and_parse_json(raw)
            if isinstance(parsed, dict):
                return {
                    "ok": True,
                    "visual_notes": str(parsed.get("scene_summary") or "")[:200],
                    "best_times": [float(x) for x in (parsed.get("best_times") or []) if isinstance(x, (int, float))],
                    "avoid_times": [float(x) for x in (parsed.get("avoid_times") or []) if isinstance(x, (int, float))],
                }
    except Exception as exc:
        _log.debug("[vision_highlight] multimodal look skipped: %s", exc)
    return {"ok": False, "visual_notes": "", "best_times": []}
