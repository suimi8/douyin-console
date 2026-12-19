# -*- coding: utf-8 -*-
"""Batch topic commenting on target videos with AI/template fallback and throttling."""
from __future__ import annotations

import inspect
from typing import Any, Dict, List, Optional, Sequence

from ._runtime import _AsyncioTimeoutError, _wait_for, asyncio, random, safety
from .copywriting import _fallback_video_topic_comment, render_topic_template
from .extractors import (
    _AWEME_STANDALONE_RE,
    _clean_script_templates,
    _clean_str_list,
    extract_aweme_ids,
)
from .presets import LEAD_PRESETS, VALID_REPLY_MODES


class LeadBatchCommentMixin:
    """Batch topic comment execution on candidate videos."""

    async def batch_comment_videos(
        self,
        owner_id: str,
        is_admin: bool,
        account_id: Optional[str] = None,
        videos: Sequence[Dict[str, Any]] = (),
        topic: str = "",
        reply_mode: str = "ai_topic",
        script_templates: Optional[Sequence[str]] = None,
        campaign_id: Optional[str] = None,
        dry_run: bool = True,
        confirm: bool = False,
        pace_sleep: bool = True,
        custom_texts: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """针对选中的他人视频作品，按指定主题（AI 生成或话术库轮播）演练或批量发表一级公开评论。"""
        norm_videos: List[Dict[str, Any]] = []
        seen_aids: set = set()
        for raw_v in (videos or ()):
            if not isinstance(raw_v, dict):
                continue
            raw_aid = str(raw_v.get("aweme_id") or "").strip()
            if not raw_aid:
                continue
            if not _AWEME_STANDALONE_RE.match(raw_aid):
                extracted = extract_aweme_ids([raw_aid])
                raw_aid = extracted[0] if extracted else raw_aid
            if not raw_aid or raw_aid in seen_aids:
                continue
            seen_aids.add(raw_aid)
            raw_author = raw_v.get("author")
            if isinstance(raw_author, dict):
                author_name = str(raw_v.get("author_name") or raw_author.get("nickname") or "").strip()
            else:
                author_name = str(raw_v.get("author_name") or raw_author or "").strip()
            norm_videos.append(
                {
                    "aweme_id": raw_aid,
                    "title": str(raw_v.get("desc") or raw_v.get("title") or "").strip()[:300],
                    "author_name": author_name[:80],
                    "matched_keywords": _clean_str_list(raw_v.get("matched_keywords")),
                }
            )
            if len(norm_videos) >= 50:
                break

        if not norm_videos:
            raise ValueError("请至少选择一个目标视频")

        camp: Optional[Dict[str, Any]] = None
        camp_id_s = str(campaign_id or "").strip()
        if camp_id_s:
            camp = self.get_campaign(camp_id_s, owner_id, is_admin)
            if camp is None:
                raise LookupError("获客任务不存在")

        eff_acct = str(account_id or (camp or {}).get("account_id") or "").strip()
        eff_topic = str(topic or "").strip()[:200] or str((camp or {}).get("topic") or "").strip()[:200]
        raw_mode = str(reply_mode or (camp or {}).get("reply_mode") or "ai_topic").strip().lower()
        if raw_mode not in VALID_REPLY_MODES:
            raise ValueError("reply_mode 仅支持 ai_topic / template_batch")
        eff_mode = raw_mode
        eff_templates = (
            _clean_script_templates(script_templates)
            if script_templates is not None
            else list((camp or {}).get("script_templates") or [])
        )
        eff_custom: Dict[str, str] = {}
        if isinstance(custom_texts, dict):
            for k, v in custom_texts.items():
                ks = str(k or "").strip()
                vs = str(v or "").strip()
                if ks and vs:
                    eff_custom[ks] = vs

        all_have_custom = all(v["aweme_id"] in eff_custom for v in norm_videos)
        if not eff_topic and not eff_templates and not eff_custom:
            raise ValueError("评论其他人的视频作品时，请先填写评论主题或配置对应的话术模板")
        if eff_mode == "template_batch" and not eff_templates and not all_have_custom:
            raise ValueError("请先为该主题配置至少 1 条话术模板")
        if eff_mode == "ai_topic" and not eff_topic and not all_have_custom:
            raise ValueError("使用主题 AI 自动评论他人视频时，请先填写评论主题")

        if eff_topic:
            topic_verdict = safety.classify_input(eff_topic)
            if not topic_verdict.ok:
                raise ValueError("评论主题未通过安全边界检查: %s" % topic_verdict.category_name)

        eff_dry = bool(dry_run)
        if not eff_dry:
            if not bool(confirm):
                return {
                    "ok": False,
                    "blocked": True,
                    "blocked_reason": "confirm_required",
                    "error": "批量真实发表视频评论需要显式确认 confirm=true（默认仅允许演练预览）",
                    "dry_run": False,
                    "topic": eff_topic,
                    "reply_mode": eff_mode,
                    "sent": 0,
                    "published": 0,
                    "dry_run_count": 0,
                    "skipped": 0,
                    "failed": 0,
                    "items": [],
                    "results": [],
                }
            allow_write = bool(self._setting("security.allow_write", False))
            if not allow_write:
                return {
                    "ok": False,
                    "blocked": True,
                    "blocked_reason": "allow_write_disabled",
                    "error": "批量发表评论已被安全总闸 (security.allow_write=false) 拦截",
                    "dry_run": False,
                    "topic": eff_topic,
                    "reply_mode": eff_mode,
                    "sent": 0,
                    "published": 0,
                    "dry_run_count": 0,
                    "skipped": 0,
                    "failed": 0,
                    "items": [],
                    "results": [],
                }
            comment_ai_dry_run = bool(self._setting("comment_ai.dry_run", False))
            if comment_ai_dry_run:
                return {
                    "ok": False,
                    "blocked": True,
                    "blocked_reason": "comment_real_send_disabled",
                    "error": "评论真实发送总开关当前为关闭状态（comment_ai.dry_run=true），已拦截真实发评",
                    "dry_run": False,
                    "topic": eff_topic,
                    "reply_mode": eff_mode,
                    "sent": 0,
                    "published": 0,
                    "dry_run_count": 0,
                    "skipped": 0,
                    "failed": 0,
                    "items": [],
                    "results": [],
                }

        eff_city = str((camp or {}).get("city") or "").strip()
        eff_industry = str((camp or {}).get("industry") or "ride_hailing").strip()
        preset = LEAD_PRESETS.get(eff_industry) or LEAD_PRESETS["general"]
        camp_prompt = str((camp or {}).get("reply_prompt") or "").strip()
        hook_note = str((camp or {}).get("profile_hook") or "").strip()[:240]

        rt = self._get_router()
        llm_ready = self._router_ready(rt)
        consec_llm_timeouts = 0
        used_comments: List[str] = []

        prepared: List[Dict[str, Any]] = []
        angles = (
            "以同路人共鸣+实用小经验口吻评论",
            "以肯定视频亮点+自然延伸指定主题口吻评论",
            "以避坑提醒+温和互动口吻评论",
            "以真实体验分享+交流讨论口吻评论",
            "以简洁接地气提问互动口吻评论",
        )

        for idx, v in enumerate(norm_videos):
            aid = v["aweme_id"]
            title = v["title"]
            author_name = v["author_name"]
            first_kw = str((v["matched_keywords"] or [""])[0] or "").strip()

            comment_text = ""
            item_mode = eff_mode
            model_used = "template:fallback"
            prep_error = ""

            if aid in eff_custom:
                item_mode = "custom"
                model_used = "custom:edit"
                clean_c, verdict_c = safety.sanitize_reply(eff_custom[aid], max_chars=120)
                if verdict_c.ok and clean_c:
                    comment_text = clean_c
                else:
                    prep_error = "自定义评论未通过安全合规检查: %s" % (verdict_c.reason or "内容不合规")
            elif eff_mode == "template_batch":
                item_mode = "template_batch"
                model_used = "template:topic_batch"
                n_tpl = len(eff_templates)
                last_c = used_comments[-1] if used_comments else ""
                first_valid = ""
                for step in range(n_tpl):
                    tpl = eff_templates[(idx + step) % n_tpl]
                    rendered = render_topic_template(
                        tpl,
                        topic=eff_topic,
                        nickname=author_name,
                        city=eff_city,
                        keyword=first_kw,
                        video_title=title,
                        max_chars=120,
                    )
                    if not rendered:
                        continue
                    if not first_valid:
                        first_valid = rendered
                    if n_tpl == 1 or rendered != last_c:
                        comment_text = rendered
                        break
                if not comment_text:
                    comment_text = first_valid
                if not comment_text:
                    prep_error = "话术模板未通过安全合规检查（请勿包含微信号/手机号/外链或收益承诺）"
            else:
                item_mode = "ai_topic"
                if llm_ready and consec_llm_timeouts < 2:
                    # 自动识别目标视频真实内容（标题+标签+视觉画面+热评语境，带 30 分钟缓存与超时降级）
                    rich_video_desc = title or f"关于{eff_topic}的短视频"
                    if self._aw_getter is not None and aid:
                        try:
                            from .video_recognizer import recognize_video
                            _rec_ac = await self._aw_getter(eff_acct) if eff_acct else None
                            _rec = await recognize_video(
                                aid,
                                ac=_rec_ac,
                                store=self.store,
                                reg=getattr(rt, "reg", None),
                                uid=owner_id or "admin",
                                is_admin=(owner_id == "admin"),
                                with_vision=True,
                                with_comments=True,
                                vision_timeout_s=15.0,
                            )
                            if _rec.get("ok") and _rec.get("recognized_summary"):
                                rich_video_desc = str(_rec["recognized_summary"])
                                if not author_name and _rec.get("author"):
                                    author_name = str(_rec["author"])
                        except Exception:
                            pass
                    persona_txt = (
                        f"你是平时关注「{eff_topic}」的真实抖音普通观众（{preset['name']}相关经验），"
                        "刷到别人发的这条视频后随手写一条简短接地气的评论。"
                    )
                    avoid_note = (
                        ("；不要与以下刚生成评论句式雷同：" + " / ".join(used_comments[-3:]))
                        if used_comments
                        else ""
                    )
                    extra_parts = [
                        f"目标城市参考：{eff_city}" if eff_city else "",
                        f"自然人设背景：{hook_note}" if hook_note else "",
                        f"补充口吻要求：{camp_prompt}" if camp_prompt else "",
                        f"本条防重复角度：{angles[idx % len(angles)]}{avoid_note}",
                    ]
                    msgs = safety.build_other_video_comment_messages(
                        video_desc=rich_video_desc,
                        topic_prompt=eff_topic,
                        video_author=author_name,
                        persona=persona_txt,
                        extra="\n".join(x for x in extra_parts if x),
                    )
                    try:
                        chat_kw: Dict[str, Any] = {
                            "max_tokens": 120,
                            "temperature": 0.88,
                            "user_key": "lead:vidcomment:%s:%s" % (eff_acct or owner_id, aid),
                            "options": {"thinking": False, "search": False},
                        }
                        try:
                            sig = inspect.signature(rt.chat)
                            if "total_timeout_s" in sig.parameters or any(
                                p.kind == inspect.Parameter.VAR_KEYWORD
                                for p in sig.parameters.values()
                            ):
                                chat_kw["total_timeout_s"] = 20.0
                        except (TypeError, ValueError):
                            pass
                        resp = await _wait_for(rt.chat(msgs, **chat_kw), timeout=20.0)
                        consec_llm_timeouts = 0
                        raw_out = str((resp or {}).get("content") or "")
                        clean_out, out_verdict = safety.sanitize_reply(raw_out, max_chars=80, strip_wave=True)
                        if out_verdict.ok and clean_out and clean_out not in used_comments:
                            comment_text = clean_out
                            model_used = str((resp or {}).get("model_name") or "llm")
                    except (_AsyncioTimeoutError, TimeoutError):
                        consec_llm_timeouts += 1
                        comment_text = ""
                    except Exception as exc:
                        if getattr(exc, "kind", None) == "timeout":
                            consec_llm_timeouts += 1
                        comment_text = ""

                if not comment_text:
                    comment_text = _fallback_video_topic_comment(
                        title=title,
                        author_name=author_name,
                        topic=eff_topic,
                        city=eff_city,
                        variant_index=idx,
                        recent_comments=used_comments,
                    )
                    model_used = "template:fallback"

                comment_text, final_v = safety.sanitize_reply(comment_text, max_chars=120, strip_wave=True)
                if not final_v.ok or not comment_text:
                    comment_text = _fallback_video_topic_comment(
                        title=title,
                        author_name=author_name,
                        topic=eff_topic,
                        city=eff_city,
                        variant_index=idx + 1,
                        recent_comments=used_comments,
                    )
                    model_used = "template:fallback"

            if comment_text:
                used_comments.append(comment_text)
            prepared.append(
                {
                    "aweme_id": aid,
                    "title": title or f"抖音视频 {aid}",
                    "author_name": author_name,
                    "comment_text": comment_text,
                    "mode": item_mode,
                    "model": model_used,
                    "prep_error": prep_error,
                }
            )

        if eff_dry:
            dry_items: List[Dict[str, Any]] = []
            dry_ok = 0
            dry_failed = 0
            for p in prepared:
                if p["prep_error"] or not p["comment_text"]:
                    dry_failed += 1
                    dry_items.append(
                        {
                            "aweme_id": p["aweme_id"],
                            "title": p["title"],
                            "author_name": p["author_name"],
                            "comment_text": p["comment_text"],
                            "mode": p["mode"],
                            "model": p["model"],
                            "ok": False,
                            "dry_run": True,
                            "status": "failed",
                            "error": p["prep_error"] or "评论内容为空",
                        }
                    )
                else:
                    dry_ok += 1
                    dry_items.append(
                        {
                            "aweme_id": p["aweme_id"],
                            "title": p["title"],
                            "author_name": p["author_name"],
                            "comment_text": p["comment_text"],
                            "mode": p["mode"],
                            "model": p["model"],
                            "ok": True,
                            "dry_run": True,
                            "status": "dry_run",
                        }
                    )
            return {
                "ok": True,
                "blocked": False,
                "blocked_reason": None,
                "dry_run": True,
                "topic": eff_topic,
                "reply_mode": eff_mode,
                "sent": 0,
                "published": 0,
                "dry_run_count": dry_ok,
                "skipped": 0,
                "failed": dry_failed,
                "items": dry_items,
                "results": dry_items,
            }

        # Real send path
        if self._aw_getter is None:
            raise RuntimeError("账号客户端获取器未配置")
        ac = await self._aw_getter(eff_acct or None)
        if not eff_acct and ac is not None:
            eff_acct = str(getattr(getattr(ac, "acct", None), "account_id", "") or "").strip()

        max_hr = max(1, int((camp or {}).get("max_per_hour") or 8))
        max_day = max(1, int((camp or {}).get("max_per_day") or 30))
        max_vid = max(1, int((camp or {}).get("max_per_video") or 2))
        min_s = max(
            0.0,
            float((camp or {}).get("min_interval_s") if (camp or {}).get("min_interval_s") is not None else 25.0),
        )
        max_s = max(
            min_s,
            float((camp or {}).get("max_interval_s") if (camp or {}).get("max_interval_s") is not None else 55.0),
        )

        hr_used, day_used = self._usage_counts(
            account_id=eff_acct or None,
            campaign_id=None if eff_acct else (camp_id_s or None),
            owner_id=owner_id,
            is_admin=is_admin,
        )
        video_usage_cache: Dict[str, int] = {}

        sent = 0
        failed = 0
        skipped = 0
        real_attempts = 0
        out_items: List[Dict[str, Any]] = []

        for p in prepared:
            aid = p["aweme_id"]
            text = p["comment_text"]
            if p["prep_error"] or not text:
                failed += 1
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "failed",
                        "error": p["prep_error"] or "评论内容为空",
                    }
                )
                continue

            verdict = safety.classify_output(text, max_chars=120)
            if not verdict.ok:
                skipped += 1
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "skipped",
                        "reason": "unsafe_comment: %s" % verdict.reason,
                    }
                )
                continue

            if hr_used >= max_hr:
                skipped += 1
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "skipped",
                        "reason": "hourly_cap_reached",
                    }
                )
                continue
            if day_used >= max_day:
                skipped += 1
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "skipped",
                        "reason": "daily_cap_reached",
                    }
                )
                continue

            if aid not in video_usage_cache:
                video_usage_cache[aid] = self._video_reply_count(eff_acct, aid)
            if video_usage_cache[aid] >= max_vid:
                skipped += 1
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "skipped",
                        "reason": "video_cap_reached",
                    }
                )
                continue

            if real_attempts > 0 and pace_sleep:
                delay = min(120.0, random.uniform(min_s, max_s))
                if delay > 0:
                    await asyncio.sleep(delay)

            real_attempts += 1
            try:
                pub_res = await _wait_for(
                    ac.comment_publish(aid, text, reply_id="0", reply_to_reply_id="0"),
                    timeout=40.0,
                )
            except _AsyncioTimeoutError:
                pub_res = {"ok": False, "status_msg": "发表评论超时 (40s)"}
            except Exception as exc:
                pub_res = {"ok": False, "status_msg": "%s: %s" % (type(exc).__name__, exc)}

            if pub_res and pub_res.get("ok"):
                reply_cid = str(pub_res.get("cid") or "")
                sent += 1
                hr_used += 1
                day_used += 1
                video_usage_cache[aid] = video_usage_cache[aid] + 1
                self._record_video_batch_audit(
                    account_id=eff_acct,
                    owner_id=owner_id,
                    campaign_id=camp_id_s,
                    aweme_id=aid,
                    reply_cid=reply_cid,
                    topic=eff_topic,
                    mode=p["mode"],
                    ok=True,
                )
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": True,
                        "dry_run": False,
                        "status": "sent",
                        "reply_cid": reply_cid,
                    }
                )
            else:
                err_msg = str(
                    (pub_res or {}).get("status_msg")
                    or ("status_code=%s" % (pub_res or {}).get("status_code"))
                    or "发表评论失败"
                )[:300]
                failed += 1
                self._record_video_batch_audit(
                    account_id=eff_acct,
                    owner_id=owner_id,
                    campaign_id=camp_id_s,
                    aweme_id=aid,
                    reply_cid="",
                    topic=eff_topic,
                    mode=p["mode"],
                    ok=False,
                    error=err_msg,
                )
                out_items.append(
                    {
                        "aweme_id": aid,
                        "title": p["title"],
                        "author_name": p["author_name"],
                        "comment_text": text,
                        "mode": p["mode"],
                        "model": p["model"],
                        "ok": False,
                        "dry_run": False,
                        "status": "failed",
                        "error": err_msg,
                        "status_code": (pub_res or {}).get("status_code"),
                    }
                )
                # 账号登录态失效或触发验证码时立即熔断中止剩余视频，防止连续撞风控
                if any(k in err_msg for k in ("登录态已失效", "用户未登录", "安全验证", "滑块", "验证码")):
                    break

        return {
            "ok": True,
            "blocked": False,
            "blocked_reason": None,
            "dry_run": False,
            "topic": eff_topic,
            "reply_mode": eff_mode,
            "sent": sent,
            "published": sent,
            "dry_run_count": 0,
            "skipped": skipped,
            "failed": failed,
            "items": out_items,
            "results": out_items,
        }
