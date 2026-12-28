# -*- coding: utf-8 -*-
"""自动剪辑 ASR 自愈与 AI 导演增强单元测试（零外网离线回归）。"""
from __future__ import annotations

import array
import math
from types import SimpleNamespace
from unittest.mock import patch

from console.auto_edit import ai_pipeline, clip_guard, liveclip_engine


def _make_pcm_s16(samples: list[int]) -> bytes:
    arr = array.array("h", [max(-32767, min(32767, int(x))) for x in samples])
    return arr.tobytes()


def test_detect_hallucination_spans_repeat_loop_and_watermark():
    segs = [
        {"start": 0.0, "end": 2.0, "text": "大家好欢迎来到今天的高光集锦"},
        # 周期 1 复读（3 次）
        {"start": 2.0, "end": 3.0, "text": "就是这样"},
        {"start": 3.0, "end": 4.0, "text": "就是这样。"},
        {"start": 4.0, "end": 5.0, "text": "就是这样！"},
        {"start": 10.0, "end": 12.0, "text": "正常过渡一句台词"},
        # 周期 2 交替复读（3 轮）
        {"start": 14.0, "end": 15.0, "text": "打他打他"},
        {"start": 15.0, "end": 16.0, "text": "快撤快撤"},
        {"start": 16.0, "end": 17.0, "text": "打他打他"},
        {"start": 17.0, "end": 18.0, "text": "快撤快撤"},
        {"start": 18.0, "end": 19.0, "text": "打他打他"},
        {"start": 19.0, "end": 20.0, "text": "快撤快撤"},
        # 单句内部字符循环（短语重复 >=4 次）
        {"start": 25.0, "end": 28.0, "text": "没问题没问题没问题没问题没问题"},
        # Whisper 水印幻觉
        {"start": 35.0, "end": 37.0, "text": "中文字幕 Subtitles by Amara.org"},
    ]
    spans = ai_pipeline.detect_hallucination_spans(segs)
    reasons = [r for _, _, r in spans]
    assert len(spans) == 4
    assert spans[0][:2] == (2.0, 5.0) and "repeat_p1" in reasons[0]
    assert spans[1][:2] == (14.0, 20.0) and "repeat_p2" in reasons[1]
    assert spans[2][:2] == (25.0, 28.0) and "char_loop" in reasons[2]
    assert spans[3][:2] == (35.0, 37.0) and "watermark" in reasons[3]


def test_detect_hallucination_spans_clean_speech_no_false_positive():
    segs = [
        {"start": 0.0, "end": 2.5, "text": "这波打野绕后非常关键"},
        {"start": 2.6, "end": 5.0, "text": "直接闪现开团拿下双杀"},
        {"start": 5.2, "end": 8.0, "text": "队友跟上输出一波推平高地"},
    ]
    assert ai_pipeline.detect_hallucination_spans(segs) == []


def test_pcm_has_speech_energy_filters_silence_and_steady_noise():
    sr = 16000
    # 1) 纯静音（1s）
    silent = _make_pcm_s16([0] * sr)
    assert ai_pipeline.pcm_has_speech_energy(silent, sample_rate=sr) is False

    # 2) 平稳恒幅底噪（各 50ms 块方差几乎相等，P90/P10 接近 1）
    steady = _make_pcm_s16([int(1500 * math.sin(2 * math.pi * 440 * i / sr)) for i in range(sr)])
    assert ai_pipeline.pcm_has_speech_energy(steady, sample_rate=sr) is False

    # 3) 模拟人声（静音间隔 + 能量起伏爆发）
    speech_samples: list[int] = []
    chunk = sr // 20  # 50ms
    for bi in range(20):
        amp = 60 if bi % 3 == 0 else (7500 if bi % 3 == 1 else 3200)
        for j in range(chunk):
            speech_samples.append(int(amp * math.sin(2 * math.pi * 280 * j / sr)))
    speech_pcm = _make_pcm_s16(speech_samples)
    assert ai_pipeline.pcm_has_speech_energy(speech_pcm, sample_rate=sr) is True


def test_detect_coverage_gaps_and_bigram_overlap():
    segs = [
        {"start": 5.0, "end": 8.0, "text": "第一段"},
        {"start": 10.0, "end": 12.0, "text": "第二段"},  # 间隔 2s < 4s，不报
        {"start": 18.5, "end": 21.0, "text": "第三段"},  # 间隔 6.5s >= 4s
    ]
    gaps = ai_pipeline.detect_coverage_gaps(segs, total_duration_s=28.0, min_gap_s=4.0)
    assert gaps == [(0.0, 5.0), (12.0, 18.5), (21.0, 28.0)]
    assert ai_pipeline.detect_coverage_gaps([], total_duration_s=6.0, min_gap_s=4.0) == [(0.0, 6.0)]

    assert ai_pipeline.bigram_overlap_ratio("打野反野成功！", "打野反野成功") == 1.0
    assert ai_pipeline.bigram_overlap_ratio("完全不同的句子", "毫无关联内容") == 0.0
    mid = ai_pipeline.bigram_overlap_ratio("这波团战打得非常漂亮", "这波团战打得太帅了")
    assert 0.2 < mid < 0.9


def test_recheck_transcript_segments_heals_hallucination_and_speech_gap():
    sr = 16000
    chunk = sr // 20
    speech_pcm = _make_pcm_s16([
        int((50 if bi % 3 == 0 else 7200) * math.sin(2 * math.pi * 300 * j / sr))
        for bi in range(20) for j in range(chunk)
    ])
    silent_pcm = _make_pcm_s16([0] * sr)

    segs = [
        {"start": 0.0, "end": 2.0, "text": "开局先刷红"},
        {"start": 2.0, "end": 3.0, "text": "中文字幕"},  # 水印幻觉
        {"start": 3.5, "end": 5.0, "text": "准备抓下路"},
        # 5.0 ~ 12.0 空白 7s（有人声）
        {"start": 12.0, "end": 14.0, "text": "拿下双杀"},
        # 14.0 ~ 20.0 空白 6s（纯静音，应跳过）
    ]
    calls: list[dict] = []

    class _FakeModel:
        def transcribe(self, audio, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                # 幻觉区重听（offset = max(0, 2.0 - 1.5) = 0.5）
                return [SimpleNamespace(start=1.6, end=2.4, text="直接控住河蟹", words=[])], None
            # 空白区重听（offset = 5.0）
            return [
                SimpleNamespace(start=1.0, end=3.0, text="下路闪现开团成功", words=[]),
                SimpleNamespace(start=6.8, end=8.5, text="拿下双杀", words=[]),  # 与已有重名，bigram 去重
            ], None

    def _fake_extract(_vp, st, _dur):
        if st >= 13.5:
            return silent_pcm
        return speech_pcm

    with patch.object(ai_pipeline, "_extract_pcm_s16le_sync", side_effect=_fake_extract):
        healed = ai_pipeline.recheck_transcript_segments("dummy.mp4", segs, _FakeModel(), total_duration_s=20.0)

    assert len(calls) == 2  # 纯静音空白被过滤，只重听了幻觉窗 + 有人声空白窗
    assert all(c["condition_on_previous_text"] is False for c in calls)
    texts = [s["text"] for s in healed]
    assert "中文字幕" not in texts
    assert "直接控住河蟹" in texts
    assert "下路闪现开团成功" in texts
    assert texts.count("拿下双杀") == 1


def test_recheck_transcript_segments_graceful_fallback_on_error():
    segs = [{"start": 0.0, "end": 2.0, "text": "中文字幕"}]

    class _BrokenModel:
        def transcribe(self, *args, **kwargs):
            raise RuntimeError("boom")

    with patch.object(ai_pipeline, "_extract_pcm_s16le_sync", return_value=b"\x01\x02" * 4000):
        out = ai_pipeline.recheck_transcript_segments("dummy.mp4", segs, _BrokenModel(), total_duration_s=10.0)
    assert out == segs


def test_cross_sentence_hard_exclusions_phone_email_and_ad_words():
    transcript = [
        {"start": 0.0, "end": 2.0, "text": "正常游戏操作开局"},
        # 11 位手机号被断在两句之间（含空格与短横线）
        {"start": 2.1, "end": 4.0, "text": "联系我138 1234"},
        {"start": 4.1, "end": 6.0, "text": "-5678私聊"},
        {"start": 7.0, "end": 9.0, "text": "正常团战解说"},
        # 邮箱被断在两句之间（含全角 ＠）
        {"start": 10.0, "end": 12.0, "text": "商务合作发demo＠"},
        {"start": 12.1, "end": 14.0, "text": "studio.com谢谢"},
        {"start": 15.0, "end": 17.0, "text": "继续看精彩操作"},
        # 广告词“小黄车”被断在两句之间
        {"start": 18.0, "end": 20.0, "text": "点击下方小黄"},
        {"start": 20.1, "end": 22.0, "text": "车马上下单吧"},
    ]
    idx_ranges = liveclip_engine.build_hard_exclusion_index_ranges(transcript)
    assert idx_ranges == [(2, 3), (5, 6), (8, 9)]

    spans = liveclip_engine.build_hard_exclusions(transcript)
    assert spans == [(2.1, 6.0), (10.0, 14.0), (18.0, 22.0)]

    cg_ranges = clip_guard.find_cross_sentence_exclusion_ranges(transcript, hard_exclude_keywords=("小黄车",))
    assert cg_ranges == [(2, 3), (5, 6), (8, 9)]
    cg_spans = clip_guard.build_blocked_spans(transcript, hard_exclude_keywords=("小黄车",))
    assert cg_spans == [(2.1, 6.0), (10.0, 14.0), (18.0, 22.0)]

    safe_rows = clip_guard.filter_transcript_for_llm(transcript, cg_spans)
    assert [r["idx"] for r in safe_rows] == [1, 4, 7]


def test_build_llm_subtitle_lines_navigation_columns():
    # 每句 10s，共 8 句（0..80s）
    segs = [
        {"idx": i + 1, "start": i * 10.0, "end": (i + 1) * 10.0, "text": f"第{i + 1}句台词"}
        for i in range(8)
    ]
    lines = liveclip_engine.build_llm_subtitle_lines(segs, min_dur_s=25.0, ideal_dur_s=40.0, max_dur_s=65.0)
    assert len(lines) == 8
    # 第 1 句（start=0s）：>=25s 落点为 idx=3 (end=30s)，最接近 40s 为 idx=4 (end=40s)
    assert lines[0] == [1, 0, 10000, "第1句台词", 3, 4]
    # 第 2 句（start=10s）：>=25s 为 idx=4 (30s)，最接近 40s 为 idx=5 (40s)
    assert lines[1] == [2, 10000, 20000, "第2句台词", 4, 5]
    # 末尾句（start=70s）：不足 min_dur_s，安全回落到末尾 idx=8
    assert lines[7] == [8, 70000, 80000, "第8句台词", 8, 8]
    # 所有行 ideal_end_idx >= min_end_idx 且不超过 max_dur_s
    for idx, st_ms, _en_ms, _txt, min_e, ideal_e in lines:
        assert idx <= min_e <= ideal_e <= 8
        ideal_end_ms = lines[ideal_e - 1][2]
        assert (ideal_end_ms - st_ms) / 1000.0 <= 65.0


def test_split_subtitle_windows_overlap_and_cap():
    segs = [{"idx": i + 1, "start": i * 1.0, "end": (i + 1) * 1.0, "text": f"台词内容{i + 1}"} for i in range(240)]
    wins = liveclip_engine.split_subtitle_windows(segs, max_segs=100, max_chars=99999, overlap_ratio=0.25, max_overlap=32)
    assert len(wins) >= 3
    # 第一批 100 句，25% 重叠 = 25 句（<= 32）
    assert len(wins[0]) == 100
    assert wins[1][0]["idx"] == wins[0][-25]["idx"]
    # 超过 max_overlap=32 时封顶 32 句
    wins_cap = liveclip_engine.split_subtitle_windows(segs, max_segs=160, max_chars=99999, overlap_ratio=0.25, max_overlap=32)
    assert len(wins_cap) == 2
    assert wins_cap[1][0]["idx"] == wins_cap[0][-32]["idx"]
    assert wins_cap[-1][-1]["idx"] == 240
    # 字符数限制分批
    long_segs = [{"idx": i + 1, "start": i * 1.0, "end": (i + 1) * 1.0, "text": "测" * 80} for i in range(30)]
    wins_char = liveclip_engine.split_subtitle_windows(long_segs, max_segs=160, max_chars=600, overlap_ratio=0.25, max_overlap=32)
    assert len(wins_char) >= 4
    assert wins_char[-1][-1]["idx"] == 30
