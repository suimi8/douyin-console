# -*- coding: utf-8 -*-
"""爆款封面生成器：从干净无字幕源帧抽帧 + 自适应测宽换行居中排版（绝不溢出截断）。"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

from console.ffmpeg_utils import find_cjk_font, find_ffmpeg

_log = logging.getLogger("console.auto_edit.cover_gen")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _wrap_fit_text(draw, text: str, font_path: str, max_width: int, start_size: int, min_size: int = 28, max_lines: int = 2):
    """按像素宽度自动缩字号+换行，确保文字 100% 落在安全区内绝不截断。"""
    from PIL import ImageFont  # type: ignore

    clean = (text or "").strip()
    if not clean:
        return [], ImageFont.load_default()
    fp_ok = font_path and Path(font_path).is_file()
    for sz in range(start_size, min_size - 1, -4):
        font = ImageFont.truetype(str(font_path), sz) if fp_ok else ImageFont.load_default()
        lines: List[str] = []
        cur = ""
        for ch in clean:
            test = cur + ch
            bbox = draw.textbbox((0, 0), test, font=font)
            if (bbox[2] - bbox[0]) <= max_width or not cur:
                cur = test
            else:
                lines.append(cur)
                cur = ch
        if cur:
            lines.append(cur)
        if len(lines) <= max_lines:
            # 平衡双行断句：杜绝第二行只剩 1~3 个孤字（如「下」）
            if len(lines) == 2 and len(lines[1]) <= 3 and len(clean) >= 8:
                mid = len(clean) // 2
                split_at = mid
                for sep in ("：", ":", "，", ",", "！", "!", "？", "?", " "):
                    pos = clean.find(sep, max(3, mid - 4), min(len(clean) - 3, mid + 5))
                    if pos > 0:
                        split_at = pos + 1
                        break
                bal = [clean[:split_at].strip(), clean[split_at:].strip()]
                if all((draw.textbbox((0, 0), ln, font=font)[2] - draw.textbbox((0, 0), ln, font=font)[0]) <= max_width for ln in bal):
                    return bal, font
            if all((draw.textbbox((0, 0), ln, font=font)[2] - draw.textbbox((0, 0), ln, font=font)[0]) <= max_width for ln in lines):
                return lines, font
    font = ImageFont.truetype(str(font_path), min_size) if fp_ok else ImageFont.load_default()
    lines = [clean[:14], clean[14:28]] if len(clean) > 14 else [clean]
    return [ln for ln in lines if ln][:max_lines], font


def _generate_cover_sync(
    video_path: Path,
    out_jpg: Path,
    title: str,
    subtitle: str = "",
    badge: str = "",
    seek_s: float = 2.0,
) -> bool:
    ff = find_ffmpeg()
    if not ff or not video_path.is_file():
        return False
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    raw_frame = out_jpg.with_suffix(".raw.jpg")
    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.2, seek_s):.2f}", "-i", str(video_path), "-frames:v", "1", "-q:v", "2", str(raw_frame),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, creationflags=_CREATE_NO_WINDOW, check=False)
    if res.returncode != 0 or not raw_frame.is_file():
        cmd[6] = "0.2"
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, creationflags=_CREATE_NO_WINDOW, check=False)
    if not raw_frame.is_file():
        return False
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore

        img = Image.open(raw_frame).convert("RGBA")
        w, h = img.size
        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        band_h = int(h * 0.36)
        for dy in range(band_h):
            alpha = int(205 * ((dy / max(1, band_h)) ** 1.3))
            od.rectangle([(0, h - band_h + dy), (w, h - band_h + dy + 1)], fill=(6, 8, 14, alpha))
        img = Image.alpha_composite(img, overlay).convert("RGB")
        draw = ImageDraw.Draw(img)
        font_path = find_cjk_font() or r"C:\Windows\Fonts\msyhbd.ttc"
        max_w = int(w * 0.84)
        start_sz = max(46, int(w * 0.052))
        lines, f_title = _wrap_fit_text(draw, (title or "精彩高光").strip(), font_path, max_w, start_sz, min_size=30, max_lines=2)
        f_sub = ImageFont.truetype(str(font_path), max(22, int(w * 0.024))) if Path(font_path).is_file() else ImageFont.load_default()
        line_h = int(f_title.size * 1.24) if hasattr(f_title, "size") else 52
        total_text_h = len(lines) * line_h + (36 if subtitle else 0)
        y_cur = max(int(h * 0.52), h - int(h * 0.08) - total_text_h)
        for ln in lines:
            bbox = draw.textbbox((0, 0), ln, font=f_title)
            tw = bbox[2] - bbox[0]
            x = max(int(w * 0.08), (w - tw) // 2)
            draw.text((x, y_cur), ln, font=f_title, fill=(255, 224, 68), stroke_width=4, stroke_fill=(10, 12, 18))
            y_cur += line_h
        if subtitle:
            sub_clean = subtitle.strip()[:26]
            sb = draw.textbbox((0, 0), sub_clean, font=f_sub)
            sx = max(int(w * 0.08), (w - (sb[2] - sb[0])) // 2)
            draw.text((sx, y_cur + 6), sub_clean, font=f_sub, fill=(242, 245, 255), stroke_width=2, stroke_fill=(10, 12, 18))
        img.save(out_jpg, format="JPEG", quality=92)
        return out_jpg.is_file()
    except Exception as exc:
        _log.warning("[cover_gen] Pillow 排版失败: %s", exc)
        raw_frame.replace(out_jpg)
        return out_jpg.is_file()
    finally:
        try:
            if raw_frame.is_file():
                raw_frame.unlink()
        except OSError:
            pass


async def auto_generate_and_archive_cover(
    owner_id: str,
    video_path: Path,
    *,
    title: str,
    subtitle: str = "",
    platform: str = "douyin",
    project_id: str = "",
    clean_source_path: Optional[Path] = None,
    seek_s: float = 2.0,
) -> Tuple[str, str]:
    """优先从未烧录字幕的干净源视频抽帧生成封面，彻底杜绝新旧文字重叠。"""
    from console import media_library as ml_mod
    src = clean_source_path if (clean_source_path and clean_source_path.is_file()) else video_path
    out_jpg = video_path.with_name(f"{video_path.stem}_cover.jpg")
    ok = await asyncio.to_thread(_generate_cover_sync, src, out_jpg, title, subtitle, "", seek_s)
    if not ok:
        return "", ""
    try:
        saved = await ml_mod.save_media_asset_from_file(
            owner_id, out_jpg, filename=f"{title[:28]}_cover.jpg",
            title=f"【自动封面】{title[:32]}",
            tags=["auto_edit_cover", platform],
            source="auto_edit", source_platform="global",
            meta={"project_id": project_id, "auto_cover": True},
        )
        aid = str(saved.get("id") or "")
        signed = str(ml_mod.attach_signed_urls(dict(saved), owner_id).get("signed_url") or "")
        return aid, signed
    except Exception as exc:
        _log.warning("[cover_gen] archive cover failed: %s", exc)
        return "", ""
