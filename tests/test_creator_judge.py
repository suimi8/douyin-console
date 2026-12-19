# -*- coding: utf-8 -*-
"""综合评判离线测试：payload 组装、模板降级、报告ID、模型选择、证据引用、免责声明。"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone

import pytest

from console.ai_analysis.judge_input import build_judge_payload
from console.ai_analysis.llm import (BUILTIN_MODELS, DEFAULT_MODEL, DISCLAIMER,
                                     make_report_id, resolve_model,
                                     _parse_sections, generate_judge)
from console.creator_metrics import compute_creator_metrics


def _sample_posts(n=12):
    posts = []
    for i in range(n):
        posts.append({
            "aweme_id": "p%d" % i,
            "type": "video" if i % 2 else "image",
            "likes": 100 + i, "comments": 10 + i, "shares": 5 + i,
            "collects": 20 + i, "views": 10000 + 100 * i,
            "created_at": datetime(2026, 11, 1 + i % 28, tzinfo=timezone.utc).isoformat(),
            "desc": "文案 %d" % i,
        })
    return posts


PROFILE = {"nickname": "测试博主", "followers": 50000, "likes": 1200000,
           "post_count": 300, "following": 120}


def _payload():
    posts = _sample_posts()
    return build_judge_payload(PROFILE, posts,
                               compute_creator_metrics(PROFILE, posts, 30), 30)


# ------------------------------------------------------------- payload
def test_payload_structure_and_dedup():
    posts = _sample_posts() + [_sample_posts()[0]]  # 一条重复
    payload = build_judge_payload(PROFILE, posts,
                                  compute_creator_metrics(PROFILE, posts, 30), 30)
    dq = payload["data_quality"]
    assert dq["duplicates_removed"] == 1
    assert dq["total_input_posts"] == len(posts)
    assert dq["deduplicated_posts"] == len(posts) - 1
    cm = payload["core_metrics"]
    for key in ("avg_likes", "median_likes", "avg_comments", "avg_shares",
                "avg_views", "engagement_rate", "viral_rate", "posts_per_day",
                "content_mix"):
        assert key in cm, key
    assert payload["profile"]["followers"] == 50000
    item = payload["posts"][0]
    for key in ("type", "likes", "comments", "shares", "collects", "views",
                "publish_time", "caption", "engagement_vs_avg"):
        assert key in item, key


def test_payload_empty_input():
    payload = build_judge_payload(None, None, None, 30)
    assert payload["posts"] == []
    assert payload["profile"]["followers"] == 0.0
    assert payload["data_quality"]["deduplicated_posts"] == 0


# ------------------------------------------------------------- 模型选择
def test_resolve_model_default_and_explicit():
    assert resolve_model() == DEFAULT_MODEL
    assert resolve_model("mistral-large-4-0") == "mistral-large-4-0"
    assert resolve_model("not-a-model") == DEFAULT_MODEL
    ids = {m["id"] for m in BUILTIN_MODELS}
    assert len(ids) >= 3  # 至少 2-3 个可选


def test_resolve_model_env_override(monkeypatch):
    monkeypatch.setenv("CREATOR_JUDGE_MODEL", "mistral-small-latest")
    assert resolve_model() == "mistral-small-latest"
    monkeypatch.setenv("CREATOR_JUDGE_MODEL", "bogus")
    assert resolve_model() == DEFAULT_MODEL


def test_report_id_format():
    rid = make_report_id("mistral-large-4-0", ts=1760000000)
    assert re.fullmatch(r"ai_\d+_[a-z0-9\-]+", rid), rid
    assert rid == "ai_1760000000_mistral-large-4-0"


# ------------------------------------------------------------- 模板降级
def test_generate_judge_template_fallback():
    asyncio.run(_test_generate_judge_template_fallback())


async def _test_generate_judge_template_fallback():
    result = await generate_judge(_payload(), model=None, router=None)
    assert result["generated_by"] == "template"
    assert result["model"] == DEFAULT_MODEL
    assert re.fullmatch(r"ai_\d+_[a-z0-9\-]+", result["report_id"])
    assert isinstance(result["latency_ms"], int)
    sec = result["sections"]
    assert sec["verdict"].strip()
    assert result["disclaimer"] == DISCLAIMER


def test_generate_judge_llm_success():
    asyncio.run(_test_generate_judge_llm_success())


async def _test_generate_judge_llm_success():
    class FakeRouter:
        async def chat(self, messages, **kw):
            import json
            return {"content": json.dumps({
                "verdict": "综合看优势与风险并存",
                "strengths": [{"point": "互动率较好",
                               "evidence": "engagement_rate=0.05"}],
                "risks": [{"point": "爆款率低",
                           "evidence": "viral_rate=0.10"}],
                "uncertainties": ["样本量有限"],
                "recommendations": ["复核播放数据"]}, ensure_ascii=False),
                    "model_name": "mistral-large-4-0"}

    result = await generate_judge(_payload(), model="mistral-large-4-0",
                                  router=FakeRouter())
    assert result["generated_by"] == "llm"
    assert result["model"] == "mistral-large-4-0"
    assert result["sections"]["verdict"] == "综合看优势与风险并存"


def test_generate_judge_llm_failure_falls_back():
    asyncio.run(_test_generate_judge_llm_failure_falls_back())


async def _test_generate_judge_llm_failure_falls_back():
    class BadRouter:
        async def chat(self, messages, **kw):
            raise RuntimeError("network down")

    result = await generate_judge(_payload(), router=BadRouter())
    assert result["generated_by"] == "template"  # 不伪造模型结论
    assert result["sections"]["verdict"].strip()


def test_generate_judge_llm_garbage_falls_back():
    asyncio.run(_test_generate_judge_llm_garbage_falls_back())


async def _test_generate_judge_llm_garbage_falls_back():
    class JunkRouter:
        async def chat(self, messages, **kw):
            return {"content": "抱歉我无法输出 JSON"}

    result = await generate_judge(_payload(), router=JunkRouter())
    assert result["generated_by"] == "template"


# ------------------------------------------------------------- 证据/免责
def _all_sections_have_evidence(sections):
    verdict_ok = bool(re.search(r"[a-z_]+", sections["verdict"]))
    ok = verdict_ok
    for kind in ("strengths", "risks"):
        for entry in sections[kind]:
            if not str(entry.get("evidence") or "").strip():
                ok = False
    return ok


def test_template_sections_carry_evidence_and_uncertainty():
    asyncio.run(_test_template_sections_carry_evidence_and_uncertainty())


async def _test_template_sections_carry_evidence_and_uncertainty():
    result = await generate_judge(_payload(), router=None)
    sec = result["sections"]
    assert _all_sections_have_evidence(sec)
    assert isinstance(sec["uncertainties"], list)
    # 空数据时不确定项必须提示数据不足
    empty = await generate_judge(build_judge_payload(None, [], None, 30), router=None)
    assert empty["sections"]["uncertainties"]


def test_disclaimer_present():
    assert "参考" in DISCLAIMER
    assert "不构成" in DISCLAIMER


def test_parse_sections_code_fence():
    import json
    obj = {"verdict": "v", "strengths": [], "risks": [],
           "uncertainties": [], "recommendations": []}
    text = "```json\n%s\n```" % json.dumps(obj, ensure_ascii=False)
    assert _parse_sections(text)["verdict"] == "v"
    assert _parse_sections("没有 JSON") is None
