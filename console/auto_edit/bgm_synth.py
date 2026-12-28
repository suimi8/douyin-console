# -*- coding: utf-8 -*-
"""BGM 智能匹配器：只使用素材库中真实上传的音乐文件，严禁用正弦波合成噪音。"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional, Tuple

_log = logging.getLogger("console.auto_edit.bgm_synth")


def pick_bgm_style(genre: str) -> str:
    g = str(genre or "")
    if any(k in g for k in ("游戏", "高光", "热血", "带货", "爆款")):
        return "hype_beat"
    if any(k in g for k in ("科普", "干货", "科技", "商业", "口播")):
        return "tech_pulse"
    return "cinematic_warm"


async def resolve_or_auto_bgm(owner_id: str, genre: str = "", preferred_asset_id: str = "") -> Tuple[str, Optional[Path]]:
    """仅匹配租户素材库中真实存在的音乐资产；无真实音乐时返回空，保持纯净人声。"""
    from console import media_library as ml_mod
    from console import store as store_mod
    st = store_mod.get_store()
    if preferred_asset_id:
        try:
            _m, fp = ml_mod.resolve_asset_path(owner_id, preferred_asset_id)
            if fp and Path(fp).is_file():
                return preferred_asset_id, Path(fp)
        except Exception:
            pass
    try:
        audios = st.media_assets_list(owner_id, kind="audio", limit=20)
        style = pick_bgm_style(genre)
        # 严格排除任何历史合成音频文件
        real_audios = [
            a for a in audios
            if "auto_synth" not in str(a.get("tags") or "")
            and "builtin_" not in str(a.get("title") or "")
        ]
        for a in real_audios:
            tags = a.get("tags") or []
            if style in str(tags) or style in str(a.get("title") or ""):
                _m, fp = ml_mod.resolve_asset_path(owner_id, str(a["id"]))
                if fp and Path(fp).is_file():
                    return str(a["id"]), Path(fp)
        if real_audios:
            _m, fp = ml_mod.resolve_asset_path(owner_id, str(real_audios[0]["id"]))
            if fp and Path(fp).is_file():
                return str(real_audios[0]["id"]), Path(fp)
    except Exception as exc:
        _log.debug("[bgm_synth] match real audio skipped: %s", exc)
    return "", None
