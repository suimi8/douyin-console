# -*- coding: utf-8 -*-
"""媒体素材预检与无损修复工具（MP4 faststart 检查/修复 + 纯 Python 图片尺寸与平台封面比例建议）。"""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import ffmpeg_utils

_FASTSTART_SCAN_LIMIT = 512 * 1024  # 512 KB
_MAX_BOX_COUNT = 256
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def check_mp4_faststart(path: str) -> Dict[str, Any]:
    """纯 Python 解析 MP4 顶层 box（兼容 32-bit size 与 64-bit largesize），判断 moov 是否在 mdat 之前。"""
    fp = Path(path)
    if not fp.is_file():
        return {"is_mp4": False, "checked": False, "faststart": None, "moov_offset": None, "mdat_offset": None, "reason": "文件不存在"}
    try:
        file_size = fp.stat().st_size
    except OSError as exc:
        return {"is_mp4": False, "checked": False, "faststart": None, "moov_offset": None, "mdat_offset": None, "reason": f"无法读取文件信息: {exc}"}
    if file_size < 12:
        return {"is_mp4": False, "checked": True, "faststart": None, "moov_offset": None, "mdat_offset": None, "reason": "文件过小，非有效 MP4"}

    moov_offset: Optional[int] = None
    mdat_offset: Optional[int] = None
    try:
        with fp.open("rb") as f:
            head = f.read(12)
            if len(head) < 8 or head[4:8] != b"ftyp":
                return {"is_mp4": False, "checked": True, "faststart": None, "moov_offset": None, "mdat_offset": None, "reason": "非 ISO-BMFF/MP4 容器（缺少 ftyp 头）"}
            offset = 0
            boxes = 0
            while offset + 8 <= file_size and boxes < _MAX_BOX_COUNT:
                if moov_offset is None and mdat_offset is None and offset >= _FASTSTART_SCAN_LIMIT:
                    break
                f.seek(offset)
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                size32, btype = struct.unpack(">I4s", hdr)
                if size32 == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        break
                    box_size = struct.unpack(">Q", ext)[0]
                    if box_size < 16:
                        break
                elif size32 == 0:
                    box_size = file_size - offset
                elif size32 < 8:
                    break
                else:
                    box_size = size32
                if btype == b"moov" and moov_offset is None:
                    moov_offset = offset
                elif btype == b"mdat" and mdat_offset is None:
                    mdat_offset = offset
                if moov_offset is not None and mdat_offset is not None:
                    break
                boxes += 1
                next_off = offset + box_size
                if size32 == 0 or next_off <= offset or next_off > file_size:
                    break
                offset = next_off
    except OSError as exc:
        return {"is_mp4": True, "checked": False, "faststart": None, "moov_offset": moov_offset, "mdat_offset": mdat_offset, "reason": f"读取 MP4 失败: {exc}"}

    if moov_offset is not None and (mdat_offset is None or moov_offset < mdat_offset):
        return {"is_mp4": True, "checked": True, "faststart": True, "moov_offset": moov_offset, "mdat_offset": mdat_offset, "reason": "moov 位于 mdat 之前（已启用 faststart）"}
    if mdat_offset is not None:
        return {"is_mp4": True, "checked": True, "faststart": False, "moov_offset": moov_offset, "mdat_offset": mdat_offset, "reason": "mdat 位于 moov 之前（未启用 faststart，建议无损前置 moov）"}
    return {"is_mp4": True, "checked": True, "faststart": None, "moov_offset": moov_offset, "mdat_offset": mdat_offset, "reason": "前 512KB 内未定位到 moov 或 mdat 顶层盒"}


def _resolve_ffmpeg_bin() -> Optional[str]:
    try:
        found = ffmpeg_utils.find_ffmpeg()
        if found:
            return found
    except Exception:
        pass
    return shutil.which("ffmpeg")


def fix_mp4_faststart(path: str, *, timeout_s: float = 120.0) -> Dict[str, Any]:
    """无损将 MP4 的 moov 盒前置（`-c copy -movflags +faststart`）并原子替换原文件。"""
    src = Path(path)
    chk = check_mp4_faststart(str(src))
    if not chk.get("checked") and not src.is_file():
        return {"ok": False, "changed": False, "already_faststart": False, "detail": chk.get("reason") or "文件不存在", "check": chk}
    if not chk.get("is_mp4"):
        return {"ok": False, "changed": False, "already_faststart": False, "detail": "目标文件不是 MP4 容器，无需或不支持 faststart 优化", "check": chk}
    if chk.get("faststart") is True:
        return {"ok": True, "changed": False, "already_faststart": True, "detail": "视频已启用 faststart（moov 在前），无需重复处理", "check": chk}

    ffmpeg_bin = _resolve_ffmpeg_bin()
    if not ffmpeg_bin:
        return {"ok": False, "changed": False, "already_faststart": False, "detail": "未找到 ffmpeg 可执行文件，无法执行 faststart 无损优化", "check": chk}

    tmp_fp = src.with_name(f".{src.stem}.faststart.{uuid.uuid4().hex[:8]}.tmp.mp4")
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(src),
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(tmp_fp),
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout_s,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
        if proc.returncode != 0 or not tmp_fp.is_file() or tmp_fp.stat().st_size <= 0:
            err_msg = (proc.stderr or b"").decode("utf-8", errors="replace").strip()[:300]
            return {
                "ok": False,
                "changed": False,
                "already_faststart": False,
                "detail": f"ffmpeg faststart 转换失败（code={proc.returncode}）：{err_msg or '未知错误'}",
                "check": chk,
            }
        os.replace(str(tmp_fp), str(src))
        after_chk = check_mp4_faststart(str(src))
        return {
            "ok": True,
            "changed": True,
            "already_faststart": False,
            "detail": "已无损完成 MP4 faststart 优化（moov 已前置）",
            "check": after_chk,
            "size_bytes": src.stat().st_size,
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "changed": False, "already_faststart": False, "detail": f"ffmpeg faststart 处理超时（>{int(timeout_s)}s）", "check": chk}
    except OSError as exc:
        return {"ok": False, "changed": False, "already_faststart": False, "detail": f"faststart 替换文件失败：{exc}", "check": chk}
    finally:
        try:
            if tmp_fp.is_file():
                tmp_fp.unlink()
        except OSError:
            pass


def _parse_png_dims(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        if w > 0 and h > 0:
            return int(w), int(h)
    return None


def _parse_gif_dims(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) >= 10 and data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
        if w > 0 and h > 0:
            return int(w), int(h)
    return None


def _parse_webp_dims(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) < 25 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        w = 1 + int.from_bytes(data[24:27], "little")
        h = 1 + int.from_bytes(data[27:30], "little")
        return (w, h) if w > 0 and h > 0 else None
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = struct.unpack("<I", data[21:25])[0]
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        return (w, h) if w > 0 and h > 0 else None
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        w, h = struct.unpack("<HH", data[26:30])
        w &= 0x3FFF
        h &= 0x3FFF
        return (w, h) if w > 0 and h > 0 else None
    return None


def _parse_jpeg_dims(fp: Path) -> Optional[Tuple[int, int]]:
    _sof_markers = {
        0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
        0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
    }
    with fp.open("rb") as f:
        if f.read(2) != b"\xff\xd8":
            return None
        for _ in range(1024):
            b = f.read(1)
            while b == b"\xff":
                b = f.read(1)
            if not b:
                return None
            marker = b[0]
            if marker in (0xD9, 0xDA):
                return None
            if marker == 0x01 or (0xD0 <= marker <= 0xD8):
                continue
            seg_len_b = f.read(2)
            if len(seg_len_b) < 2:
                return None
            seg_len = struct.unpack(">H", seg_len_b)[0]
            if seg_len < 2:
                return None
            if marker in _sof_markers:
                body = f.read(5)
                if len(body) < 5:
                    return None
                h, w = struct.unpack(">HH", body[1:5])
                return (int(w), int(h)) if w > 0 and h > 0 else None
            f.seek(seg_len - 2, os.SEEK_CUR)
    return None


def _build_platform_cover_advice(width: int, height: int) -> Dict[str, Dict[str, Any]]:
    ratio = width / height if height else 0.0
    specs = {
        "bilibili": ("16:9", 1.50 <= ratio <= 2.05, f"B站封面推荐 16:9 横版（当前 {width}x{height}，比例 {ratio:.2f}）"),
        "xiaohongshu": ("3:4", 0.65 <= ratio <= 1.05, f"小红书封面推荐 3:4 竖版或 1:1 方形（当前 {width}x{height}，比例 {ratio:.2f}）"),
        "kuaishou": ("3:4", 0.55 <= ratio <= 0.90, f"快手封面推荐 3:4 竖版（当前 {width}x{height}，比例 {ratio:.2f}）"),
        "douyin": ("9:16 或 16:9", (0.50 <= ratio <= 0.85) or (1.50 <= ratio <= 2.05), f"抖音封面推荐 9:16 竖版或 16:9 横版（当前 {width}x{height}，比例 {ratio:.2f}）"),
        "wechat_channels": ("3:4 或 16:9", (0.55 <= ratio <= 0.85) or (1.50 <= ratio <= 2.05), f"视频号封面推荐 3:4 竖版或 16:9 横版（当前 {width}x{height}，比例 {ratio:.2f}）"),
    }
    return {
        plat: {
            "recommended": rec,
            "suitable": bool(ok),
            "hint": (f"比例符合{plat}推荐（{rec}）" if ok else hint),
        }
        for plat, (rec, ok, hint) in specs.items()
    }


def inspect_image_dimensions(path: str, platform: str = "") -> Dict[str, Any]:
    """纯 Python 解析 PNG/JPEG/WEBP/GIF 图片宽高（无 PIL 强依赖，支持降级），并返回各平台封面比例建议。"""
    fp = Path(path)
    if not fp.is_file():
        return {"ok": False, "format": "", "width": 0, "height": 0, "ratio": 0.0, "orientation": "", "platform_advice": {}, "advice": None, "reason": "图片文件不存在"}

    fmt, dims = "", None
    try:
        with fp.open("rb") as f:
            head = f.read(64)
        if head.startswith(b"\x89PNG\r\n\x1a\n"):
            fmt, dims = "png", _parse_png_dims(head)
        elif head.startswith(b"\xff\xd8"):
            fmt, dims = "jpeg", _parse_jpeg_dims(fp)
        elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            fmt, dims = "webp", _parse_webp_dims(head)
        elif head[:6] in (b"GIF87a", b"GIF89a"):
            fmt, dims = "gif", _parse_gif_dims(head)
    except OSError as exc:
        return {"ok": False, "format": "", "width": 0, "height": 0, "ratio": 0.0, "orientation": "", "platform_advice": {}, "advice": None, "reason": f"读取图片失败: {exc}"}

    if dims is None:
        try:
            from PIL import Image  # type: ignore

            with Image.open(fp) as im:
                dims = (int(im.width), int(im.height))
                fmt = (im.format or fmt or "").lower()
        except Exception:
            dims = None

    if not dims or dims[0] <= 0 or dims[1] <= 0:
        return {"ok": False, "format": fmt, "width": 0, "height": 0, "ratio": 0.0, "orientation": "", "platform_advice": {}, "advice": None, "reason": "无法解析图片宽高（不支持或损坏的图片格式）"}

    w, h = dims
    ratio = round(w / h, 4)
    orient = "square" if abs(w - h) <= max(w, h) * 0.05 else ("landscape" if w > h else "portrait")
    plat_advice = _build_platform_cover_advice(w, h)
    plat_key = (platform or "").strip().lower()
    return {
        "ok": True,
        "format": fmt,
        "width": w,
        "height": h,
        "ratio": ratio,
        "orientation": orient,
        "platform_advice": plat_advice,
        "advice": plat_advice.get(plat_key) if plat_key else None,
        "reason": "ok",
    }



def estimate_compression_size(
    path: str,
    *,
    target_height: Optional[int] = None,
    crf: int = 23,
    audio_kbps: int = 128,
    image_quality: int = 82,
) -> Dict[str, Any]:
    """在真正转码前轻量预估视频或图片的压缩目标体积与空间节省比例。"""
    fp = Path(path)
    if not fp.is_file():
        return {"ok": False, "reason": "文件不存在"}
    orig_bytes = fp.stat().st_size
    ext = fp.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        q = max(30, min(95, int(image_quality)))
        factor = 0.35 if ext in (".png", ".bmp") else (0.55 + (q - 50) * 0.008)
        est = max(4096, int(orig_bytes * max(0.15, min(0.98, factor))))
        return {
            "ok": True,
            "media_type": "image",
            "original_bytes": orig_bytes,
            "estimated_bytes": est,
            "saving_ratio": round(max(0.0, 1.0 - est / max(1, orig_bytes)), 3),
            "strategy": f"webp/jpeg q={q}",
        }

    info = ffmpeg_utils.probe_media(fp)
    if not info.get("ok"):
        return {"ok": False, "original_bytes": orig_bytes, "reason": "媒体探测失败"}
    dur = max(0.1, float(info.get("duration_s") or 0.0))
    src_w = int(info.get("width") or 0)
    src_h = int(info.get("height") or 0)
    fps = float(info.get("fps") or 30.0) or 30.0
    out_h = min(src_h, int(target_height)) if (target_height and src_h > 0) else (src_h or 1080)
    out_w = int(round(src_w * (out_h / src_h))) if (src_w > 0 and src_h > 0) else int(round(out_h * 16 / 9))
    crf_clamped = max(16, min(32, int(crf)))
    # 经验 BPP 模型：CRF=23 约 0.085 bpp，每增加 6 约减半码率
    bpp = 0.085 * (0.5 ** ((crf_clamped - 23.0) / 6.0))
    video_kbps = max(250.0, (out_w * out_h * min(60.0, fps) * bpp) / 1000.0)
    total_kbps = video_kbps + (max(32, int(audio_kbps)) if info.get("has_audio", True) else 0)
    est_bytes = max(16384, int((total_kbps * 1000.0 / 8.0) * dur))
    # 若原片本就高度压缩，预估不高于原体积 1.05 倍
    est_bytes = min(est_bytes, int(orig_bytes * 1.05))
    return {
        "ok": True,
        "media_type": "video",
        "original_bytes": orig_bytes,
        "estimated_bytes": est_bytes,
        "saving_ratio": round(max(0.0, 1.0 - est_bytes / max(1, orig_bytes)), 3),
        "target_resolution": f"{out_w}x{out_h}",
        "estimated_video_kbps": round(video_kbps, 1),
        "strategy": f"h264 crf={crf_clamped} audio={audio_kbps}k",
    }
