"""Pure normalization and metrics shared by snapshots, diagnostics and replay."""
from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite
from statistics import mean, median
from typing import Any, Mapping, Sequence


_COUNTERS = {
    "likes": ("digg_count", "likes", "like_count"),
    "comments": ("comment_count", "comments"),
    "shares": ("share_count", "shares"),
    "collects": ("collect_count", "collects", "收藏"),
    "views": ("play_count", "views", "view_count"),
}


def _first(obj: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        value = obj.get(name)
        if isinstance(value, (str, int, float, datetime)) and not isinstance(value, bool) and value != "":
            return value
    return None


def _count(value: Any) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return int(number) if 0 <= number < 2**63 else None


def _date(value: Any) -> datetime | None:
    """Accept Unix seconds/milliseconds and ISO strings; naive dates are UTC."""
    try:
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, str) and not value.strip().replace('.', '', 1).isdigit():
            dt = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
        elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
            ts = float(value)
            if not isfinite(ts):
                return None
            dt = datetime.fromtimestamp(ts / 1000 if ts >= 1e11 else ts, tz=timezone.utc)
        else:
            return None
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def post_date(post: Mapping[str, Any]) -> datetime | None:
    return _date(_first(post, 'create_time', 'created_at', 'publish_time', 'published_at'))


def normalize_profile(profile: Mapping[str, Any] | None) -> dict[str, Any]:
    p = profile if isinstance(profile, Mapping) else {}
    return {
        'sec_uid': str(_first(p, 'sec_uid') or '')[:256],
        'nickname': str(_first(p, 'nickname', 'name') or '')[:120],
        'followers': _count(_first(p, 'follower_count', 'followers', 'fans')),
        'likes': _count(_first(p, 'total_favorited', 'likes', 'liked_count', 'total_likes', 'heart_count')),
        'post_count': _count(_first(p, 'aweme_count', 'post_count')),
        'following': _count(_first(p, 'following_count', 'following', 'follow_count')),
    }


def normalize_post(post: Mapping[str, Any]) -> dict[str, Any]:
    """Only carry analysis fields forward; never echo an arbitrary input as a top post."""
    kind = str(_first(post, 'kind', 'type', 'content_type', 'media_type', 'aweme_type')).lower()
    if kind in ('68', 'note') or any(s in kind for s in ('image', '图')) or post.get('images'):
        kind = 'image'
    elif kind in ('0', '4') or 'video' in kind or '视频' in kind:
        kind = 'video'
    else:
        kind = 'unknown'
    created = post_date(post)
    pid = str(_first(post, 'aweme_id', 'id') or '')[:128]
    out = {'id': pid, 'aweme_id': pid, 'type': kind,
           'desc': str(_first(post, 'desc', 'caption', 'title') or '')[:500],
           'created_at': created.isoformat() if created else None}
    # A slim or raw statistic takes precedence over a conflicting flat alias.
    stats = post.get('stats') or post.get('statistics')
    for key, names in _COUNTERS.items():
        value = _first(stats, *names) if isinstance(stats, Mapping) else None
        out[key] = _count(value if value is not None else _first(post, *names))
    return out


def _ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def normalize_posts(posts: Sequence[Mapping[str, Any]] | None, days: int = 0,
                    as_of: float | None = None) -> tuple[list, int]:
    """Deduplicate by ID or by full caption and timestamp, never by missing keys."""
    now = as_of if as_of is not None else datetime.now(timezone.utc).timestamp()
    recent = []
    seen = set()
    duplicates = 0
    for raw in posts or ():
        if not isinstance(raw, Mapping):
            continue
        p = normalize_post(raw)
        date = post_date(p)
        if days and date and not now - days * 86400 <= date.timestamp() <= now:
            continue
        key = p['id'] or ((p['desc'], p['created_at']) if p['desc'] and date else None)
        if key:
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
        recent.append(p)
    return recent, duplicates


def prepare_creator_input(profile: Mapping[str, Any] | None,
                          posts: Sequence[Mapping[str, Any]] | None,
                          window_days: int = 30, *, as_of: float | None = None) -> tuple[dict, list, dict]:
    """Select the sample once for every report section. Zero means all supplied posts.

    Keep undated legacy posts for aggregate counts, but flag them and exclude
    them from time series. Store the reference time separately for replay.
    """
    prof = normalize_profile(profile)
    days = _count(window_days) or 0
    recent, duplicates = normalize_posts(posts, days, as_of)
    n = len(recent)
    counts = {k: [p[k] or 0 for p in recent] for k in _COUNTERS}
    engagement = [sum(values) for values in zip(counts['likes'], counts['comments'],
                                                counts['shares'], counts['collects'])]
    counts['engagement'] = engagement
    followers = prof['followers'] or 0
    videos = sum(p['type'] == 'video' for p in recent)
    images = sum(p['type'] == 'image' for p in recent)
    medians = {k: median(v) if v else 0.0 for k, v in counts.items()}
    views = sum(counts['views'])
    # Never divide interactions on posts without views by other posts' views.
    viewed = sum(e for e, v in zip(engagement, counts['views']) if v > 0)
    dated = [post_date(p).date() for p in recent if p['created_at']]
    # With no requested window, estimate frequency over the observed calendar span.
    span = days or ((max(dated) - min(dated)).days + 1 if dated else 0)
    metrics = {
        'followers': followers, 'likes': prof['likes'] or 0,
        'post_count': n, 'window_days': days,
        'averages': {k: mean(v) if v else 0.0 for k, v in counts.items()},
        'medians': medians,
        'engagement_rate': _ratio(viewed, views) if views else _ratio(sum(engagement), followers),
        'viral_rate': _ratio(sum(e > medians['engagement'] for e in engagement), n),
        'posts_per_day': _ratio(len(dated), span),
        'content_mix': {'video_ratio': _ratio(videos, n), 'image_ratio': _ratio(images, n),
                        'video_count': videos, 'image_count': images},
        'top_posts': sorted(recent, key=lambda p: p['likes'] or 0, reverse=True)[:5],
        'duplicates_removed': duplicates,
        'missing_publish_time': sum(not p['created_at'] for p in recent),
    }
    return prof, recent, metrics


def compute_creator_metrics(profile: Mapping[str, Any] | None,
                            posts: Sequence[Mapping[str, Any]] | None,
                            window_days: int = 30) -> dict[str, Any]:
    return prepare_creator_input(profile, posts, window_days)[2]
