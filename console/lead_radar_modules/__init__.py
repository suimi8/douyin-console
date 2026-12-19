# -*- coding: utf-8 -*-
"""Modular domain components for ``console.lead_radar``."""
from __future__ import annotations

from .batch_comment_mixin import LeadBatchCommentMixin
from .campaigns_mixin import LeadCampaignsMixin
from .copywriting import (
    _TOPIC_PLACEHOLDER_RE,
    _fallback_lead_reply,
    _fallback_video_topic_comment,
    build_dm_opener,
    render_topic_template,
)
from .discovery_mixin import LeadDiscoveryMixin
from .drafts_mixin import LeadDraftsMixin
from .extractors import (
    _AWEME_PATH_RE,
    _AWEME_PLAIN_RE,
    _AWEME_QUERY_RE,
    _AWEME_STANDALONE_RE,
    _SCHEMELESS_SHORT_RE,
    _URL_TOKEN_RE,
    _call_resolve_short_url,
    _clean_script_templates,
    _clean_str_list,
    _escape_like,
    _extract_aweme_meta,
    _matches_ip_filter,
    _norm_region_token,
    _safe_int,
    _safe_ts,
    extract_aweme_ids,
)
from .leads_mixin import LeadPoolMixin
from .outreach_mixin import LeadOutreachMixin
from .presets import (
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
    _VIDEO_INTENT_PHRASES,
    LEAD_PRESETS,
    VALID_LEAD_STATUSES,
    VALID_MATCH_MODES,
    VALID_REPLY_MODES,
    VALID_SOURCE_MODES,
    _build_video_intent_phrases,
)
from .scanner_mixin import LeadScannerMixin
from .scoring import (
    classify_comment_intent,
    score_comment,
    score_video_comment,
    score_video_relevance,
)
from .storage_mixin import LeadStorageMixin

__all__ = [
    "LEAD_PRESETS",
    "VALID_LEAD_STATUSES",
    "VALID_MATCH_MODES",
    "VALID_REPLY_MODES",
    "VALID_SOURCE_MODES",
    "LeadBatchCommentMixin",
    "LeadCampaignsMixin",
    "LeadDiscoveryMixin",
    "LeadDraftsMixin",
    "LeadOutreachMixin",
    "LeadPoolMixin",
    "LeadScannerMixin",
    "LeadStorageMixin",
    "build_dm_opener",
    "classify_comment_intent",
    "extract_aweme_ids",
    "render_topic_template",
    "score_comment",
    "score_video_comment",
    "score_video_relevance",
]
