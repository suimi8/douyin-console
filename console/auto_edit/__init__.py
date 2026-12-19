# -*- coding: utf-8 -*-
"""AI 自动剪辑核心引擎与任务管理子包。"""
from __future__ import annotations

from console.ffmpeg_utils import (
    detect_video_encoders,
    find_cjk_font,
    probe_media,
)
from .ai_pipeline import analyze_project_media, synthesize_tts_audio
from .ass_builder import generate_ass_file
from .banner import render_top_banner_png
from .autopilot import LiveAutoEditAutopilot, evaluate_highlight_value, get_autopilot
from .concat_bridge import (
    find_concat_cli,
    get_concat_sidecar,
    render_edl_with_concat,
    resolve_output_dimensions,
)
from .manager import AutoEditJobManager, get_auto_edit_manager
from .renderer import render_edl_project

__all__ = [
    "probe_media",
    "detect_video_encoders",
    "find_cjk_font",
    "generate_ass_file",
    "render_top_banner_png",
    "render_edl_project",
    "render_edl_with_concat",
    "resolve_output_dimensions",
    "find_concat_cli",
    "get_concat_sidecar",
    "analyze_project_media",
    "synthesize_tts_audio",
    "AutoEditJobManager",
    "get_auto_edit_manager",
    "LiveAutoEditAutopilot",
    "evaluate_highlight_value",
    "get_autopilot",
]
