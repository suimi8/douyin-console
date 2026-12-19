# -*- coding: utf-8 -*-
"""高意向线索雷达与评论区-主页-私信转化引擎（Lead Radar & Comment-to-DM Growth Engine）。

合规与风控设计
--------------
1. 真实可用能力：使用 ``AwemeClient.search_batch`` / ``comments_batch`` 发现潜在高意向评论，
   使用真实 ``/aweme/v1/web/comment/publish``（``AwemeClient.comment_publish``）发送低频拟人化回复。
2. 诚实能力边界：
   * PC Web ``comment/digg``（评论点赞）未经验证且极易触发 ``status_code=8`` 风控，
     因此 ``comment_digg_supported = False``，系统不以批量点赞刷屏为手段；
   * 陌生人主动首信创建会话受限于 ``/v2/conversation/create`` 上游校验，因此采用
     「公域高质量同行答疑回复 + 主页简介/置顶钩子 + 引导主动私信转化（AutoReplier 衔接）」链路。
3. 多重安全闸门：
   * 默认 ``dry_run=True``，真实发布需显式 ``confirm=True`` 与 ``security.allow_write=True``；
   * 支持每小时上限、每日上限、单视频回复上限及随机拟人化节流间隔；
   * 所有用户输入先过 ``ai_safety.classify_input``，输出过 ``ai_safety.sanitize_reply``，
     公域评论严禁输出手机号/微信号/外链等硬广导流。
"""
from __future__ import annotations

import asyncio
import hashlib  # noqa: F401
import inspect  # noqa: F401
import json  # noqa: F401
import os
import random  # noqa: F401
import re  # noqa: F401
import sqlite3  # noqa: F401
import sys
import time  # noqa: F401
import uuid  # noqa: F401
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import ai_safety as safety  # noqa: F401

try:
    from .llm_router import LLMCallError  # noqa: F401
except Exception:  # pragma: no cover
    class LLMCallError(Exception):
        pass


_asyncio_to_thread = asyncio.to_thread
_asyncio_wait_for = asyncio.wait_for
_AsyncioTimeoutError = asyncio.TimeoutError


async def _to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
    fn = getattr(asyncio, "to_thread", None) or _asyncio_to_thread
    return await fn(func, *args, **kwargs)


async def _wait_for(coro: Any, timeout: Optional[float]) -> Any:
    fn = getattr(asyncio, "wait_for", None) or _asyncio_wait_for
    return await fn(coro, timeout=timeout)


# 确保 protocol/ 可导入（与 console/accounts.py 同口径）
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PROTO_DIR = os.path.join(_ROOT_DIR, "protocol")
for _p in (_ROOT_DIR, _PROTO_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import protocol.douyin_client_v5 as _v5_client
    resolve_short_url = _v5_client.resolve_short_url
    _ORIG_RESOLVE_SHORT_URL = resolve_short_url
except Exception:  # pragma: no cover
    _v5_client = None  # type: ignore
    resolve_short_url = None  # type: ignore
    _ORIG_RESOLVE_SHORT_URL = None


# ====================================================================== 领域模块重导出
from .lead_radar_modules import (  # noqa: E402, F401
    _AWEME_PATH_RE,
    _AWEME_PLAIN_RE,
    _AWEME_QUERY_RE,
    _AWEME_STANDALONE_RE,
    _CITY_TO_PROVINCE,
    _COMMENT_INTENT_TAG_RULES,
    _EXTRA_INTENT_PHRASES,
    _GENERAL_HIGH_VALUE,
    _GENERAL_NOISE,
    _HIGH_INTENT_DM_TAGS,
    _INTENT_PHRASES,
    _QUESTION_CUES,
    _RIDE_HAILING_ANCHORS,
    _RIDE_HAILING_HIGH_VALUE,
    _RIDE_HAILING_NOISE,
    _RIDE_HAILING_STRONG_INTENT,
    _SCHEMELESS_SHORT_RE,
    _TOPIC_PLACEHOLDER_RE,
    _URL_TOKEN_RE,
    _VIDEO_INTENT_PHRASES,
    LEAD_PRESETS,
    VALID_LEAD_STATUSES,
    VALID_MATCH_MODES,
    VALID_REPLY_MODES,
    VALID_SOURCE_MODES,
    LeadBatchCommentMixin,
    LeadCampaignsMixin,
    LeadDiscoveryMixin,
    LeadDraftsMixin,
    LeadOutreachMixin,
    LeadPoolMixin,
    LeadScannerMixin,
    LeadStorageMixin,
    _build_video_intent_phrases,
    _call_resolve_short_url,
    _clean_script_templates,
    _clean_str_list,
    _escape_like,
    _extract_aweme_meta,
    _fallback_lead_reply,
    _fallback_video_topic_comment,
    _matches_ip_filter,
    _norm_region_token,
    _safe_int,
    _safe_ts,
    build_dm_opener,
    classify_comment_intent,
    extract_aweme_ids,
    render_topic_template,
    score_comment,
    score_video_comment,
    score_video_relevance,
)


# ====================================================================== 服务主类
class LeadRadarService(
    LeadStorageMixin,
    LeadCampaignsMixin,
    LeadDiscoveryMixin,
    LeadScannerMixin,
    LeadPoolMixin,
    LeadDraftsMixin,
    LeadOutreachMixin,
    LeadBatchCommentMixin,
):
    """高意向线索雷达与评论-私信获客服务。"""

    def __init__(
        self,
        store: Any,
        settings: Any = None,
        router_getter: Any = None,
        aw_getter: Any = None,
    ):
        self.store = store
        self.settings = settings
        self._router_getter = router_getter
        self._aw_getter = aw_getter
        self._ensure_tables()

    @staticmethod
    def extract_aweme_ids(raw_inputs: Any) -> List[str]:
        return extract_aweme_ids(raw_inputs)

    @staticmethod
    def score_comment(
        text: str,
        keywords: Sequence[str],
        exclude_keywords: Sequence[str] = (),
    ) -> Tuple[List[str], int, str]:
        return score_comment(text, keywords, exclude_keywords)

    @staticmethod
    def score_video_comment(
        text: str,
        keywords: Sequence[str],
        exclude_keywords: Sequence[str] = (),
        match_mode: str = "keyword",
    ) -> Tuple[List[str], int, str]:
        return score_video_comment(text, keywords, exclude_keywords, match_mode=match_mode)

    @staticmethod
    def score_video_relevance(
        video: Dict[str, Any],
        keywords: Sequence[str],
        exclude_keywords: Sequence[str] = (),
        industry: str = "ride_hailing",
    ) -> Dict[str, Any]:
        return score_video_relevance(video, keywords, exclude_keywords, industry=industry)

    @staticmethod
    def classify_comment_intent(
        text: str,
        matched_keywords: Sequence[str] = (),
        ip_label: str = "",
        city: str = "",
        score: Optional[int] = None,
    ) -> Dict[str, Any]:
        return classify_comment_intent(
            text, matched_keywords, ip_label=ip_label, city=city, score=score
        )

    @staticmethod
    def render_topic_template(
        template: str,
        *,
        topic: str = "",
        nickname: str = "",
        city: str = "",
        keyword: str = "",
        video_title: str = "",
        max_chars: int = 120,
    ) -> str:
        return render_topic_template(
            template,
            topic=topic,
            nickname=nickname,
            city=city,
            keyword=keyword,
            video_title=video_title,
            max_chars=max_chars,
        )

    def get_presets(self) -> Dict[str, Dict[str, Any]]:
        return LEAD_PRESETS
