# -*- coding: utf-8 -*-
"""抖音直播多源汇聚、防 SSRF 校验与基于 ffprobe 实测的高画质选流引擎。

核心原则：
1. 只放行可信直播协议与 CDN 域名，拦截内网/回环地址、凭据注入、CRLF 与非标准端口；
2. 汇聚 flv/hls/live_core_sdk_data（含主备流），自动脱敏 repr 中的签名参数；
3. 调用 ffprobe 时隔离环境变量、禁用 file 协议、绝不透传 Cookie/Referer；
4. 同分辨率下优先真实高帧率（过滤异常时间基噪点并等价处理 29.97/30fps）。
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
import sys
import urllib.parse
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import ffmpeg_utils

_ALLOWED_SCHEMES = frozenset({"http", "https", "rtmp", "rtmps"})
_DEFAULT_ALLOWED_SUFFIXES: Tuple[str, ...] = (
    "douyincdn.com",
    "douyinliving.com",
    "bytefcdnrd.com",
    "bytedance.com",
    "amemv.com",
    "snssdk.com",
    "ixigua.com",
)
_QUALITY_RANK: Dict[str, int] = {
    "UHD_4K": 100, "4K": 100, "ORIGIN": 90, "OD": 90, "FULL_HD1": 85,
    "HD1": 70, "HD": 70, "SD1": 50, "SD": 50, "SD2": 40, "LD": 30, "AO": 10,
}
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f\\]")


def _host_matches_suffix(host: str, suffixes: Sequence[str]) -> bool:
    h = host.lower().rstrip(".")
    for sfx in suffixes:
        s = sfx.lower().lstrip(".")
        if h == s or h.endswith("." + s):
            return True
    return False


def validate_live_stream_url(
    url: str,
    *,
    allowed_suffixes: Optional[Sequence[str]] = None,
    enforce_cdn_whitelist: bool = False,
) -> str:
    """严格校验直播拉流 URL，防 SSRF、凭据注入、CRLF 与本地文件协议。"""
    raw = str(url or "").strip()
    if not raw or _CTRL_RE.search(raw):
        raise RuntimeError("拉流地址包含非法空白或控制字符")
    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise RuntimeError(f"拉流地址协议不允许 (仅 http/https/rtmp/rtmps): {raw[:80]}")
    if parsed.username or parsed.password or "@" in (parsed.netloc or ""):
        raise RuntimeError("拉流地址禁止携带用户凭据")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise RuntimeError("拉流地址缺少有效主机名")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            raise RuntimeError(f"拉流地址禁止指向内网或保留 IP: {host}")
    except ValueError:
        if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
            raise RuntimeError(f"拉流地址禁止指向本机域名: {host}")
    if parsed.port is not None and parsed.port not in (80, 443, 1935):
        raise RuntimeError(f"拉流地址端口受限: {parsed.port}")
    if enforce_cdn_whitelist:
        suffixes = allowed_suffixes if allowed_suffixes is not None else _DEFAULT_ALLOWED_SUFFIXES
        if not _host_matches_suffix(host, suffixes):
            raise RuntimeError(f"拉流域名不在可信直播 CDN 白名单内: {host}")
    return raw


def _normalize_quality(label: str) -> str:
    key = str(label or "").strip().upper()
    if key in ("UHD_4K", "4K", "UHD"):
        return "4K"
    if key in ("ORIGIN", "OD", "RAW"):
        return "ORIGIN"
    return key or "UNKNOWN"


@dataclass(frozen=True)
class StreamCandidate:
    url: str
    kind: str  # "flv" | "hls"
    quality: str
    backup: bool = False

    @property
    def quality_rank(self) -> int:
        return _QUALITY_RANK.get(self.quality.upper(), 20)

    def __repr__(self) -> str:
        p = urllib.parse.urlsplit(self.url)
        safe = f"{p.scheme}://{p.hostname}{p.path}"
        return f"StreamCandidate(kind={self.kind!r}, quality={self.quality!r}, backup={self.backup}, url={safe!r})"


def collect_stream_candidates(
    stream_url_obj: Dict[str, Any],
    *,
    enforce_cdn_whitelist: bool = True,
) -> List[StreamCandidate]:
    """从 room_info.stream_url 中汇总全部合法 FLV/HLS/SDK 主备候选流。"""
    if not isinstance(stream_url_obj, dict):
        return []
    seen: Dict[str, StreamCandidate] = {}

    def _add(raw_url: Any, kind: str, quality: str, backup: bool = False) -> None:
        if not isinstance(raw_url, str) or not raw_url.strip():
            return
        try:
            u = validate_live_stream_url(raw_url, enforce_cdn_whitelist=enforce_cdn_whitelist)
        except RuntimeError:
            return
        cand = StreamCandidate(url=u, kind=kind, quality=_normalize_quality(quality), backup=backup)
        prev = seen.get(u)
        if prev is None or (cand.quality_rank, not cand.backup) > (prev.quality_rank, not prev.backup):
            seen[u] = cand

    for map_key, kind in (("flv_pull_url", "flv"), ("flvPullUrl", "flv"),
                          ("hls_pull_url_map", "hls"), ("hlsPullUrlMap", "hls")):
        mp = stream_url_obj.get(map_key)
        if isinstance(mp, dict):
            for qk, uv in mp.items():
                _add(uv, kind, str(qk), backup=False)

    for single_key in ("hls_pull_url", "hlsPullUrl"):
        _add(stream_url_obj.get(single_key), "hls", "ORIGIN", backup=False)

    sdk = stream_url_obj.get("live_core_sdk_data") or stream_url_obj.get("liveCoreSdkData") or {}
    pull = (sdk.get("pull_data") or sdk.get("pullData") or {}) if isinstance(sdk, dict) else {}
    raw_sd = pull.get("stream_data") or pull.get("streamData")
    if isinstance(raw_sd, str) and raw_sd.strip():
        try:
            sd = json.loads(raw_sd)
        except Exception:
            sd = {}
    elif isinstance(raw_sd, dict):
        sd = raw_sd
    else:
        sd = {}
    data_map = sd.get("data") if isinstance(sd, dict) else None
    if isinstance(data_map, dict):
        for qk, entry in data_map.items():
            if not isinstance(entry, dict):
                continue
            main_obj = entry.get("main")
            if isinstance(main_obj, dict):
                _add(main_obj.get("flv"), "flv", str(qk), backup=False)
                _add(main_obj.get("hls"), "hls", str(qk), backup=False)
            backups = entry.get("backup")
            if isinstance(backups, list):
                for b in backups:
                    if isinstance(b, dict):
                        _add(b.get("flv"), "flv", str(qk), backup=True)
                        _add(b.get("hls"), "hls", str(qk), backup=True)

    return sorted(
        seen.values(),
        key=lambda c: (c.quality_rank, not c.backup, c.kind == "flv"),
        reverse=True,
    )


def _parse_fps(rate_str: Any) -> float:
    text = str(rate_str or "").strip()
    if not text or text in ("0/0", "N/A"):
        return 0.0
    try:
        if "/" in text:
            num, den = text.split("/", 1)
            d = float(den)
            fps = float(num) / d if d > 0 else 0.0
        else:
            fps = float(text)
    except ValueError:
        return 0.0
    # 过滤非视频时间基噪点（如 1000fps）
    if fps <= 0.0 or fps > 240.0:
        return 0.0
    return round(fps, 3)


def _fps_bucket(fps: float) -> int:
    # 将 29.97 与 30.0、59.94 与 60.0 视为同档帧率，避免 NTSC 浮点抖动误判
    if fps <= 0.0:
        return 0
    return int(round(fps + 0.08))


@dataclass(frozen=True)
class StreamMeasurement:
    width: int
    height: int
    fps: float
    kbps: float
    has_audio: bool
    video_index: Optional[int] = None
    audio_index: Optional[int] = None

    @property
    def pixels(self) -> int:
        return max(0, int(self.width)) * max(0, int(self.height))

    def score(self) -> Tuple[int, int, int, float]:
        """核心打分序：有音频 > 像素面积 > 帧率档位（同分辨率优先高帧率） > 码率。"""
        return (1 if self.has_audio else 0, self.pixels, _fps_bucket(self.fps), round(self.kbps, 1))


def parse_ffprobe_measurement(payload: Dict[str, Any], *, is_hls: bool = False) -> Optional[StreamMeasurement]:
    """解析 ffprobe JSON，HLS 多 program 时仅挑选同时带音频轨的最优节目。"""
    streams = payload.get("streams") if isinstance(payload, dict) else None
    if not isinstance(streams, list) or not streams:
        return None
    by_idx: Dict[int, Dict[str, Any]] = {}
    for pos, st in enumerate(streams):
        if isinstance(st, dict):
            idx = int(st.get("index", pos))
            by_idx[idx] = st

    def _eval_group(group: Sequence[Dict[str, Any]]) -> Optional[StreamMeasurement]:
        audios = [s for s in group if s.get("codec_type") == "audio"]
        videos = [s for s in group if s.get("codec_type") == "video"]
        if not videos:
            return None
        audio_idx = int(audios[0].get("index", 1)) if audios else None
        best: Optional[StreamMeasurement] = None
        for v in videos:
            w = int(v.get("width") or 0)
            h = int(v.get("height") or 0)
            if w <= 0 or h <= 0:
                continue
            fps = _parse_fps(v.get("avg_frame_rate")) or _parse_fps(v.get("r_frame_rate"))
            raw_bps = v.get("bit_rate")
            try:
                kbps = float(raw_bps) / 1000.0 if raw_bps else 0.0
            except (TypeError, ValueError):
                kbps = 0.0
            m = StreamMeasurement(w, h, fps, kbps, has_audio=bool(audios),
                                  video_index=int(v.get("index", 0)), audio_index=audio_idx)
            if best is None or m.score() > best.score():
                best = m
        return best

    programs = payload.get("programs") if isinstance(payload, dict) else None
    if is_hls and isinstance(programs, list) and programs:
        best_prog: Optional[StreamMeasurement] = None
        for prog in programs:
            if not isinstance(prog, dict):
                continue
            p_streams = [by_idx[int(s["index"])] for s in (prog.get("streams") or [])
                         if isinstance(s, dict) and "index" in s and int(s["index"]) in by_idx]
            m = _eval_group(p_streams)
            if m and (best_prog is None or m.score() > best_prog.score()):
                best_prog = m
        if best_prog is not None:
            return best_prog
    return _eval_group(list(by_idx.values()))


def _sanitized_probe_env() -> Dict[str, str]:
    env: Dict[str, str] = {}
    if sys.platform == "win32":
        sr = os.environ.get("SystemRoot") or r"C:\Windows"
        env["SystemRoot"] = sr
    else:
        for k in ("PATH", "LD_LIBRARY_PATH", "LANG"):
            if k in os.environ:
                env[k] = os.environ[k]
    return env


def probe_stream_url(
    candidate: StreamCandidate,
    *,
    ffprobe_bin: Optional[str] = None,
    timeout_s: float = 4.0,
) -> Optional[StreamMeasurement]:
    """在脱敏隔离环境中使用 ffprobe 实测单路候选流的分辨率/帧率/码率。"""
    bin_path = ffprobe_bin or ffmpeg_utils.find_ffprobe()
    if not bin_path:
        return None
    safe_url = validate_live_stream_url(candidate.url, enforce_cdn_whitelist=False)
    cmd = [
        bin_path,
        "-hide_banner",
        "-loglevel", "error",
        "-protocol_whitelist", "http,https,tcp,tls,crypto,rtmp,rtmps",
        "-print_format", "json",
        "-show_streams",
        "-show_programs",
        "-probesize", "1048576",
        "-analyzeduration", "2000000",
        safe_url,
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_sanitized_probe_env(),
            timeout=max(1.0, float(timeout_s)),
            creationflags=creationflags,
            check=False,
        )
    except Exception:
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    try:
        payload = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except Exception:
        return None
    return parse_ffprobe_measurement(payload, is_hls=(candidate.kind == "hls"))


def select_best_stream(
    candidates: Sequence[StreamCandidate],
    *,
    ffprobe_bin: Optional[str] = None,
    max_probes: int = 3,
    timeout_s: float = 4.0,
) -> Tuple[Optional[StreamCandidate], Optional[StreamMeasurement]]:
    """对头部候选流进行实测打分并选出最优流；若均不可测则回退静态排序第一路。"""
    if not candidates:
        return None, None
    best_cand: Optional[StreamCandidate] = None
    best_meas: Optional[StreamMeasurement] = None
    for cand in list(candidates)[: max(1, int(max_probes))]:
        meas = probe_stream_url(cand, ffprobe_bin=ffprobe_bin, timeout_s=timeout_s)
        if meas is None:
            continue
        key = (meas.score(), not cand.backup, cand.kind == "flv")
        prev_key = (best_meas.score(), not best_cand.backup, best_cand.kind == "flv") if (best_cand and best_meas) else None
        if prev_key is None or key > prev_key:
            best_cand, best_meas = cand, meas
    if best_cand is not None:
        return best_cand, best_meas
    return candidates[0], None
