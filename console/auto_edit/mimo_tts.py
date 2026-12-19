# -*- coding: utf-8 -*-
"""小米 MiMo-V2.5-TTS 语音合成接入（免费 TTS 系列：mimo-v2.5-tts / voicedesign / voiceclone）。"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from console import store as store_mod
from console.ffmpeg_utils import find_ffmpeg, probe_media

_MIMO_STOCK_VOICES = {
    "苏打", "白桦", "冰糖", "茉莉",
    "mimo_default", "default_zh", "default_en",
    "Chloe", "Mia", "Milo", "Dean",
}
_DEFAULT_VOICE = "茉莉"


def get_mimo_tts_config() -> Dict[str, str]:
    """从本地数据库 settings（优先）与环境变量读取小米 MiMo TTS 配置。"""
    st = store_mod.get_store()
    provider = str(st.get_setting("tts.provider") or os.environ.get("TTS_PROVIDER") or "").strip().lower()
    api_key = str(
        st.get_setting("tts.xiaomi_mimo.api_key")
        or os.environ.get("XIAOMI_MIMO_API_KEY")
        or os.environ.get("MIMO_API_KEY")
        or ""
    ).strip()
    base_url = str(
        st.get_setting("tts.xiaomi_mimo.base_url")
        or os.environ.get("XIAOMI_MIMO_BASE_URL")
        or "https://api.xiaomimimo.com/v1"
    ).strip().rstrip("/")
    model = str(st.get_setting("tts.xiaomi_mimo.model") or "mimo-v2.5-tts").strip()
    voice = str(st.get_setting("tts.xiaomi_mimo.voice") or _DEFAULT_VOICE).strip()
    return {"provider": provider, "api_key": api_key, "base_url": base_url, "model": model, "voice": voice}


def resolve_mimo_voice(requested_voice: str, default_voice: str = _DEFAULT_VOICE) -> str:
    rv = str(requested_voice or "").strip()
    if rv in _MIMO_STOCK_VOICES:
        return rv
    low = rv.lower()
    if any(k in low for k in ("yunyang", "yunjian", "male_deep")):
        return "白桦"
    if any(k in low for k in ("xiaoxiao", "xiaoyi", "female")):
        return "茉莉"
    return default_voice if default_voice in _MIMO_STOCK_VOICES else _DEFAULT_VOICE


def _synthesize_mimo_sync(
    text: str, out_p: Path, *, cfg: Dict[str, str], voice: str, style_prompt: str = "", timeout_s: float = 45.0,
) -> Dict[str, Any]:
    resolved_voice = resolve_mimo_voice(voice, cfg.get("voice") or _DEFAULT_VOICE)
    speech_text = text.replace("QQ", "Q Q ").replace("B车", "B 车")
    msgs = []
    if style_prompt and style_prompt.strip():
        msgs.append({"role": "user", "content": style_prompt.strip()})
    msgs.append({"role": "assistant", "content": speech_text})
    payload = {
        "model": cfg.get("model") or "mimo-v2.5-tts",
        "messages": msgs,
        "audio": {"format": "wav", "voice": resolved_voice},
    }
    req = urllib.request.Request(
        f"{cfg['base_url']}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {cfg['api_key']}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        js = json.loads(resp.read().decode("utf-8", errors="replace"))
    b64 = str((((js.get("choices") or [{}])[0].get("message") or {}).get("audio") or {}).get("data") or "")
    if not b64:
        raise RuntimeError(f"小米 MiMo TTS 未返回音频数据: {str(js)[:200]}")
    raw_wav = base64.b64decode(b64)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    wav_tmp = out_p.with_suffix(".mimo_tmp.wav")
    try:
        wav_tmp.write_bytes(raw_wav)
        if out_p.suffix.lower() == ".wav":
            os.replace(str(wav_tmp), str(out_p))
        else:
            ff = find_ffmpeg()
            if not ff:
                os.replace(str(wav_tmp), str(out_p))
            else:
                subprocess.run(
                    [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", str(wav_tmp), "-c:a", "libmp3lame", "-b:a", "192k", str(out_p)],
                    check=True, timeout=60,
                )
    finally:
        if wav_tmp.is_file():
            try:
                wav_tmp.unlink()
            except OSError:
                pass
    probed = probe_media(out_p)
    dur_s = float(probed.get("duration_s") or 0.0)
    return {
        "ok": True,
        "provider": "xiaomi_mimo",
        "model": cfg.get("model") or "mimo-v2.5-tts",
        "output_path": str(out_p),
        "voice": resolved_voice,
        "rate": "+0%",
        "duration_s": dur_s,
        "duration": dur_s,
        "size_bytes": int(probed.get("size_bytes") or out_p.stat().st_size),
        "words": [],
    }


async def synthesize_mimo_tts_audio(
    text: str, output_path: Path, *, voice: str = _DEFAULT_VOICE, style_prompt: str = "", timeout_s: float = 45.0,
) -> Optional[Dict[str, Any]]:
    cfg = get_mimo_tts_config()
    if not cfg.get("api_key"):
        return None
    if cfg.get("provider") not in ("", "xiaomi_mimo", "mimo", "auto"):
        return None
    return await asyncio.to_thread(
        _synthesize_mimo_sync, text, output_path, cfg=cfg, voice=voice, style_prompt=style_prompt, timeout_s=timeout_s,
    )
