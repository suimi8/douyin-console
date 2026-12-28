# -*- coding: utf-8 -*-
"""自动剪辑成片到发布队列的一键桥接器（Clip-to-Publish Bridge）。"""
from __future__ import annotations

import importlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_HASHTAG_RE = re.compile(r"#([^\s#]{1,30})")


def _notify(owner_id: str, level: str, category: str, title: str, message: str, payload: Optional[Dict[str, Any]] = None, dedup_key: str = "") -> None:
    try:
        from console import notify_hub
        fn = getattr(notify_hub, "safe_emit", None)
        if fn:
            fn(owner_id or "", level, category, title, message, payload=payload, dedup_key=dedup_key)
        else:
            notify_hub.emit_notification(owner_id or "", level, category, title, message, payload=payload, dispatch_webhooks=False)
    except Exception:
        pass


def _parse_edl(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _normalize_topics(raw_topics: Optional[Sequence[Any]], text_fallback: str = "") -> List[str]:
    seen: set[str] = set()
    out: List[str] = []
    candidates: List[str] = []
    for item in (raw_topics or []):
        s = str(item or "").strip().lstrip("#").strip()
        if s:
            candidates.append(s)
    if text_fallback:
        for m in _HASHTAG_RE.findall(text_fallback):
            s = m.strip()
            if s:
                candidates.append(s)
    for tag in candidates:
        low = tag.lower()
        if low not in seen:
            seen.add(low)
            out.append(tag)
        if len(out) >= 8:
            break
    return out


def build_publish_payload_from_project(
    project_dict: Dict[str, Any],
    *,
    account_id: str = "",
    platform: str = "douyin",
    sku_code: str = "",
    title_override: str = "",
    topics: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """校验成片文件存在，并从自动剪辑工程/EDL 中提取标准发布交付载荷。"""
    if not isinstance(project_dict, dict):
        raise ValueError("project_dict 必须为字典")

    edl = _parse_edl(project_dict.get("edl") or project_dict.get("edl_json"))
    output_path_raw = str(
        project_dict.get("output_path")
        or edl.get("output_path")
        or ""
    ).strip()
    if not output_path_raw:
        raise ValueError("该剪辑工程尚未生成成片文件（缺少 output_path）")

    media_file = Path(output_path_raw)
    if not media_file.is_file():
        raise FileNotFoundError(f"成片文件不存在或已被移除: {output_path_raw}")

    meta = edl.get("metadata") if isinstance(edl.get("metadata"), dict) else {}
    title = (
        str(title_override or "").strip()
        or str(project_dict.get("title") or "").strip()
        or str(edl.get("title") or meta.get("title") or "").strip()
        or media_file.stem
    )[:80]

    summary = (
        str(edl.get("summary") or meta.get("summary") or edl.get("description") or project_dict.get("source_summary") or "").strip()
        or title
    )[:500]

    edl_topics = edl.get("hashtags") or edl.get("topics") or meta.get("hashtags") or meta.get("topics") or []
    merged_topics = _normalize_topics(
        list(topics or []) + (list(edl_topics) if isinstance(edl_topics, list) else []),
        text_fallback=f"{title} {summary}",
    )

    plat = str(platform or edl.get("platform") or "douyin").strip().lower() or "douyin"
    duration_s = float(project_dict.get("duration_s") or edl.get("duration_s") or 0.0)
    sku = str(sku_code or meta.get("sku_code") or edl.get("sku_code") or "").strip()

    return {
        "project_id": str(project_dict.get("id") or project_dict.get("project_id") or ""),
        "platform": plat,
        "account_id": str(account_id or "").strip(),
        "content_type": "video",
        "title": title,
        "description": summary,
        "summary": summary,
        "topics": merged_topics,
        "hashtags": [f"#{t}" for t in merged_topics],
        "media_path": str(media_file.resolve()),
        "media_files": [str(media_file.resolve())],
        "sku_code": sku,
        "duration_s": round(duration_s, 3),
        "source": "auto_edit_bridge",
    }


def _resolve_project_output_path(st: Any, owner_id: str, proj: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(proj)
    if str(out.get("output_path") or "").strip():
        return out
    asset_id = str(out.get("output_asset_id") or "").strip()
    if asset_id and hasattr(st, "media_asset_get"):
        try:
            asset = st.media_asset_get(owner_id, asset_id)
            if isinstance(asset, dict):
                local_path = str(asset.get("local_path") or asset.get("file_path") or asset.get("path") or "").strip()
                if local_path:
                    out["output_path"] = local_path
        except Exception:
            pass
    return out


def _try_enqueue_overnight(owner_id: str, payload: Dict[str, Any], db_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    for mod_name in ("console.publish_overnight", "console.publish_overnight_queue"):
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        enqueue_fn = getattr(mod, "enqueue_overnight_item", None)
        if callable(enqueue_fn):
            hashtags_str = " ".join(payload.get("hashtags") or [])
            content_txt = f"{payload.get('summary') or ''} {hashtags_str}".strip()
            res = enqueue_fn(
                owner_id=owner_id,
                account_id=str(payload.get("account_id") or "").strip() or "default",
                platform=str(payload.get("platform") or "douyin"),
                title=str(payload.get("title") or ""),
                content=content_txt,
                media_path=str(payload.get("media_path") or ""),
                goods_id=str(payload.get("sku_code") or ""),
                db_path=Path(db_path) if db_path else None,
            )
            return {
                "queue_target": "publish_overnight_queue",
                "job_id": str((res or {}).get("id") or "") if isinstance(res, dict) else "",
                "queued": res,
            }
    return None


def push_project_to_publish_queue(
    owner_id: str,
    project_id: str,
    *,
    account_id: str = "",
    platform: str = "douyin",
    sku_code: str = "",
    title_override: str = "",
    topics: Optional[Sequence[str]] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """加载租户自动剪辑工程，校验归属与成片 MP4，并一键推入发布队列。"""
    oid = str(owner_id or "").strip()
    pid = str(project_id or "").strip()
    if not oid or not pid:
        raise ValueError("owner_id 与 project_id 均不能为空")

    from .. import store as store_mod

    st = store_mod.get_store()
    proj = st.get_auto_edit_project(pid, owner_id=oid)
    if not proj:
        raise LookupError(f"未找到剪辑工程 {pid} 或无权访问")
    if str(proj.get("owner_id") or oid) != oid:
        raise PermissionError("无权跨租户推送其他用户的剪辑工程")

    enriched = _resolve_project_output_path(st, oid, proj)
    payload = build_publish_payload_from_project(
        enriched,
        account_id=account_id,
        platform=platform,
        sku_code=sku_code,
        title_override=title_override,
        topics=topics,
    )

    overnight = _try_enqueue_overnight(oid, payload, db_path=db_path)
    if overnight is not None:
        queued_obj = overnight.get("queued") if isinstance(overnight.get("queued"), dict) else {}
        sched_at = str(queued_obj.get("scheduled_at") or payload.get("scheduled_at") or "")
        sku = str(payload.get("sku_code") or "")
        _notify(
            oid,
            "success",
            "auto_edit",
            f"成片已推入发布队列：{payload['title'][:30]}",
            f"工程 {pid} 已推入 {overnight['queue_target']}（平台: {payload['platform']}"
            + (f"，排期: {sched_at}" if sched_at else "")
            + (f"，商品SKU: {sku}" if sku else "")
            + "）",
            payload={"project_id": pid, "job_id": overnight["job_id"], "platform": payload["platform"], "account_id": payload["account_id"], "queue_target": overnight["queue_target"], "scheduled_at": sched_at, "sku_code": sku},
            dedup_key=f"auto_edit:bridge:{pid}:{overnight['job_id']}",
        )
        return {
            "ok": True,
            "project_id": pid,
            "queue_target": overnight["queue_target"],
            "job_id": overnight["job_id"],
            "queued": overnight["queued"],
            "payload": payload,
        }

    from .. import publish_jobs as pj_mod

    spec = {
        "platform": payload["platform"],
        "account_id": payload["account_id"] or "default",
        "content_type": "video",
        "payload": payload,
    }
    batch = pj_mod.create_publish_batch(
        owner_id=oid,
        title=payload["title"],
        jobs_spec=[spec],
        db_path=db_path,
    )
    jobs = batch.get("jobs") or []
    job_id = str(jobs[0].get("job_id") or "") if jobs else ""
    sched_at = str((jobs[0].get("scheduled_at") if jobs else "") or payload.get("scheduled_at") or "")
    sku = str(payload.get("sku_code") or "")
    _notify(
        oid,
        "success",
        "auto_edit",
        f"成片已推入发布队列：{payload['title'][:30]}",
        f"工程 {pid} 已推入 publish_jobs（平台: {payload['platform']}"
        + (f"，排期: {sched_at}" if sched_at else "")
        + (f"，商品SKU: {sku}" if sku else "")
        + "）",
        payload={"project_id": pid, "job_id": job_id, "batch_id": str(batch.get("batch_id") or ""), "platform": payload["platform"], "account_id": payload["account_id"], "queue_target": "publish_jobs", "scheduled_at": sched_at, "sku_code": sku},
        dedup_key=f"auto_edit:bridge:{pid}:{job_id}",
    )
    return {
        "ok": True,
        "project_id": pid,
        "queue_target": "publish_jobs",
        "batch_id": str(batch.get("batch_id") or ""),
        "job_id": job_id,
        "payload": payload,
    }
