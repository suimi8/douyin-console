# -*- coding: utf-8 -*-
"""AI reply draft generation and profile conversion hook synthesis."""
from __future__ import annotations

import inspect
import json
from typing import Any, Dict, List, Optional, Sequence

from ._runtime import _AsyncioTimeoutError, _wait_for, safety, time
from .copywriting import _fallback_lead_reply, render_topic_template
from .extractors import _clean_script_templates
from .presets import LEAD_PRESETS, VALID_REPLY_MODES


class LeadDraftsMixin:
    """Generate reply drafts and profile-to-DM conversion copy."""

    async def generate_drafts(
        self,
        owner_id: str,
        is_admin: bool,
        campaign_id: Optional[str] = None,
        lead_ids: Optional[Sequence[int]] = None,
        limit: int = 20,
        persona_override: Optional[str] = None,
        time_budget_s: Optional[float] = None,
        topic: Optional[str] = None,
        reply_mode: Optional[str] = None,
        script_templates: Optional[Sequence[str]] = None,
        rewrite: bool = False,
    ) -> Dict[str, Any]:
        t_start = time.monotonic()
        budget_limit = (
            max(2.0, float(time_budget_s))
            if time_budget_s is not None
            else None
        )
        override_topic: Optional[str] = (
            str(topic).strip()[:200] if topic is not None else None
        )
        override_mode: Optional[str] = None
        if reply_mode is not None and str(reply_mode).strip():
            rm_norm = str(reply_mode).strip().lower()
            if rm_norm not in VALID_REPLY_MODES:
                raise ValueError("reply_mode 仅支持 ai_topic / template_batch")
            override_mode = rm_norm
        override_templates: Optional[List[str]] = (
            _clean_script_templates(script_templates)
            if script_templates is not None
            else None
        )

        camp_chk: Optional[Dict[str, Any]] = None
        if campaign_id:
            camp_chk = self.get_campaign(campaign_id, owner_id, is_admin)
            if camp_chk is None:
                raise LookupError("获客任务不存在")

        eff_top_mode = override_mode or str((camp_chk or {}).get("reply_mode") or "ai_topic").strip().lower()
        if eff_top_mode not in VALID_REPLY_MODES:
            eff_top_mode = "ai_topic"
        eff_top_topic = (
            override_topic
            if override_topic is not None
            else str((camp_chk or {}).get("topic") or "").strip()
        )
        if eff_top_mode == "template_batch":
            pre_tpls = (
                override_templates
                if override_templates is not None
                else list((camp_chk or {}).get("script_templates") or [])
            )
            if not pre_tpls:
                return {
                    "ok": False,
                    "error": "请先为该主题配置至少 1 条话术模板",
                    "generated": 0,
                    "skipped": 0,
                    "reply_mode": "template_batch",
                    "topic": eff_top_topic,
                    "items": [],
                    "drafts": {},
                }

        lim = max(1, min(int(limit or 20), 100))
        leads: List[Dict[str, Any]] = []
        if lead_ids:
            for lid in lead_ids:
                row = self._get_lead_checked(int(lid), owner_id, is_admin)
                if row is None:
                    continue
                if campaign_id and str(row.get("campaign_id")) != str(campaign_id):
                    continue
                leads.append(row)
                if len(leads) >= lim:
                    break
        else:
            where = [
                "reply_status NOT IN ('replied','dm_inbound','converted','skipped','ignored')",
            ]
            if not rewrite:
                where.append(
                    "(COALESCE(NULLIF(reply_draft,''),draft_reply,'')='' OR reply_status IN ('new','captured','failed'))"
                )
            args: List[Any] = []
            if not is_admin:
                oid = str(owner_id or "").strip()
                if not oid:
                    return {
                        "ok": True,
                        "generated": 0,
                        "skipped": 0,
                        "reply_mode": eff_top_mode,
                        "topic": eff_top_topic,
                        "items": [],
                        "drafts": {},
                    }
                where.append("owner_id=?")
                args.append(oid)
            if campaign_id:
                where.append("campaign_id=?")
                args.append(str(campaign_id))
            sql = (
                "SELECT * FROM lead_captures WHERE "
                + " AND ".join(where)
                + " ORDER BY intent_score DESC, id ASC LIMIT ?"
            )
            args.append(lim)
            leads = [
                x for x in (self._norm_lead(r) for r in self._raw_query(sql, args))
                if x is not None
            ]

        rt = self._get_router()
        llm_ready = self._router_ready(rt)
        camp_cache: Dict[str, Dict[str, Any]] = {}
        if camp_chk is not None and campaign_id:
            camp_cache[str(campaign_id)] = camp_chk
        used_replies: List[str] = []
        angles = (
            "以算一笔实在账的切入点自然回复",
            "以避坑提醒+实用经验口吻切入",
            "以先共情对方疑问再给小建议口吻切入",
            "以同行实测对比+温和引导看主页或私信切入",
            "以简洁接地气的问答口吻切入",
        )

        generated = 0
        skipped = 0
        out_items: List[Dict[str, Any]] = []
        drafts_map: Dict[str, str] = {}
        consec_llm_timeouts = 0

        for idx, lead in enumerate(leads):
            lid = int(lead["id"])
            if lead.get("reply_status") in ("replied", "dm_inbound", "converted"):
                skipped += 1
                continue
            c_text = str(lead.get("comment_text") or "").strip()

            in_verdict = safety.classify_input(c_text)
            if not in_verdict.ok:
                now = time.time()
                reason_msg = "安全边界跳过: %s" % in_verdict.category_name
                with self.store._lock:
                    self.store._conn.execute(
                        "UPDATE lead_captures SET reply_status='skipped', reply_error=?, updated_at=? WHERE id=?",
                        (reason_msg, now, lid),
                    )
                    self.store._conn.commit()
                skipped += 1
                out_items.append({"id": lid, "status": "skipped", "reason": reason_msg})
                continue

            cid_camp = str(lead.get("campaign_id") or "")
            if cid_camp not in camp_cache:
                c_obj = self._raw_query_one(
                    "SELECT * FROM lead_campaigns WHERE id=?", (cid_camp,)
                )
                camp_cache[cid_camp] = self._norm_campaign(c_obj) or {
                    "id": cid_camp,
                    "industry": "ride_hailing",
                    "reply_style": "peer_helper",
                    "reply_prompt": "",
                    "profile_hook": LEAD_PRESETS["ride_hailing"]["default_profile_hook"],
                    "city": "",
                    "topic": "",
                    "reply_mode": "ai_topic",
                    "script_templates": [],
                }
            camp = camp_cache[cid_camp]
            industry = str(camp.get("industry") or "ride_hailing")
            preset = LEAD_PRESETS.get(industry) or LEAD_PRESETS["general"]

            eff_topic = (
                override_topic
                if override_topic is not None
                else str(camp.get("topic") or "").strip()
            )
            eff_mode = (
                override_mode
                if override_mode is not None
                else str(camp.get("reply_mode") or "ai_topic").strip().lower()
            )
            if eff_mode not in VALID_REPLY_MODES:
                eff_mode = "ai_topic"
            eff_templates = (
                override_templates
                if override_templates is not None
                else list(camp.get("script_templates") or [])
            )

            draft = ""
            model_used = "template:fallback"

            if eff_mode == "template_batch":
                if not eff_templates:
                    if generated == 0 and not out_items:
                        return {
                            "ok": False,
                            "error": "请先为该主题配置至少 1 条话术模板",
                            "generated": 0,
                            "skipped": skipped,
                            "reply_mode": "template_batch",
                            "topic": eff_topic,
                            "items": [],
                            "drafts": {},
                        }
                    skipped += 1
                    out_items.append({
                        "id": lid,
                        "status": "skipped",
                        "reason": "请先为该主题配置至少 1 条话术模板",
                    })
                    continue

                lead_nick = str(lead.get("peer_name") or lead.get("peer_nickname") or "").strip()
                lead_city = str(camp.get("city") or lead.get("peer_ip_label") or "").strip()
                lead_kws = list(lead.get("matched_keywords") or [])
                lead_kw = str(lead_kws[0] if lead_kws else "").strip()
                lead_title = str(lead.get("aweme_desc") or "").strip()

                n_tpl = len(eff_templates)
                last_reply = used_replies[-1] if used_replies else ""
                first_valid = ""
                for step in range(n_tpl):
                    tpl = eff_templates[(idx + step) % n_tpl]
                    rendered = render_topic_template(
                        tpl,
                        topic=eff_topic,
                        nickname=lead_nick,
                        city=lead_city,
                        keyword=lead_kw,
                        video_title=lead_title,
                        max_chars=120,
                    )
                    if not rendered:
                        continue
                    if not first_valid:
                        first_valid = rendered
                    if n_tpl == 1 or rendered != last_reply:
                        draft = rendered
                        break
                if not draft:
                    draft = first_valid
                if not draft:
                    skipped += 1
                    out_items.append({
                        "id": lid,
                        "status": "skipped",
                        "reason": "话术模板未通过安全合规检查（请勿包含微信号/手机号/外链或收益承诺）",
                    })
                    continue
                model_used = "template:topic_batch"
            else:
                llm_allowed = llm_ready and consec_llm_timeouts < 2
                if llm_allowed and budget_limit is not None:
                    rem_s = budget_limit - (time.monotonic() - t_start)
                    if rem_s <= 1.0:
                        llm_allowed = False
                if llm_allowed:
                    style_key = str(camp.get("reply_style") or preset["default_reply_style"])
                    style_desc = next(
                        (s["prompt"] for s in preset.get("reply_styles", []) if s["key"] == style_key),
                        "",
                    )
                    city_note = f"目标城市：{camp['city']}。" if camp.get("city") else ""
                    hook_note = str(camp.get("profile_hook") or preset.get("default_profile_hook") or "")[:300]
                    avoid_note = (
                        ("；不要与以下刚生成句式雷同：" + " / ".join(used_replies[-3:]))
                        if used_replies
                        else ""
                    )
                    topic_note = (
                        f"【指定主题】：{eff_topic}\n"
                        "【主题融合要求】：(1) 紧扣【指定主题】展开并给出有价值的同行建议或经验；"
                        "(2) 必须直接针对评论者的具体留言原文自然回应，结合所在视频内容与城市背景，口吻真诚像真人交流，严禁生硬广告或刷屏感。"
                        if eff_topic
                        else ""
                    )
                    persona = (
                        str(persona_override or "").strip()
                        or (
                            f"你是{preset['name']}领域的资深同行/调度顾问，正在抖音评论区用真诚接地气、"
                            "像熟人交流的口吻帮网友答疑。绝对不要留微信号、手机号、QQ、网址或做收益承诺，"
                            "只允许温和引导查看主页简介或私信交流。"
                        )
                    )
                    extra = "\n".join(
                        x
                        for x in (
                            topic_note,
                            style_desc,
                            city_note,
                            f"主页承接钩子背景：{hook_note}" if hook_note else "",
                            f"补充要求：{camp['reply_prompt']}" if camp.get("reply_prompt") else "",
                            f"本条防重复切入角度：{angles[idx % len(angles)]}{avoid_note}",
                            "字数严格控制在 25-95 字，1-2 句话，只输出回复正文。",
                        )
                        if x
                    )
                    msgs = safety.build_comment_messages(
                        persona=persona,
                        aweme_desc=str(lead.get("aweme_desc") or ""),
                        comment_text=c_text,
                        author=str(lead.get("peer_name") or ""),
                        extra=extra,
                    )
                    try:
                        call_timeout = 15.0
                        if budget_limit is not None:
                            call_timeout = max(
                                1.5,
                                min(12.0, budget_limit - (time.monotonic() - t_start)),
                            )
                        chat_kw: Dict[str, Any] = {
                            "max_tokens": 220,
                            "temperature": 0.8,
                            "user_key": "lead:%s:%s" % (cid_camp, lid),
                            "options": {"thinking": False, "search": False},
                        }
                        try:
                            sig = inspect.signature(rt.chat)
                            if "total_timeout_s" in sig.parameters or any(
                                p.kind == inspect.Parameter.VAR_KEYWORD
                                for p in sig.parameters.values()
                            ):
                                chat_kw["total_timeout_s"] = call_timeout
                        except (TypeError, ValueError):
                            pass
                        resp = await _wait_for(
                            rt.chat(msgs, **chat_kw),
                            timeout=call_timeout,
                        )
                        consec_llm_timeouts = 0
                        raw_out = str((resp or {}).get("content") or "")
                        clean_out, out_verdict = safety.sanitize_reply(raw_out, max_chars=80, strip_wave=True)
                        if out_verdict.ok and clean_out and clean_out not in used_replies:
                            draft = clean_out
                            model_used = str((resp or {}).get("model_name") or "llm")
                    except (_AsyncioTimeoutError, TimeoutError):
                        consec_llm_timeouts += 1
                        draft = ""
                    except Exception as exc:
                        if getattr(exc, "kind", None) == "timeout":
                            consec_llm_timeouts += 1
                        draft = ""

                if not draft:
                    draft = _fallback_lead_reply(
                        lead, camp, variant_index=idx, recent_replies=used_replies, topic=eff_topic
                    )
                    model_used = "template:fallback"

                draft, out_verdict = safety.sanitize_reply(draft, max_chars=120)
                if not out_verdict.ok or not draft:
                    draft = _fallback_lead_reply(
                        lead, camp, variant_index=idx + 1, recent_replies=used_replies, topic=eff_topic
                    )
                    model_used = "template:fallback"

            used_replies.append(draft)
            now = time.time()
            with self.store._lock:
                self.store._conn.execute(
                    "UPDATE lead_captures SET reply_draft=?, draft_reply=?, draft_model=?, "
                    "reply_status='draft', reply_error='', updated_at=? WHERE id=?",
                    (draft, draft, model_used[:80], now, lid),
                )
                self.store._conn.commit()
            generated += 1
            drafts_map[str(lid)] = draft
            out_items.append(
                {
                    "id": lid,
                    "status": "draft",
                    "reply_draft": draft,
                    "draft_reply": draft,
                    "ai_reply_draft": draft,
                    "reply_text": draft,
                    "draft_model": model_used,
                    "reply_mode": eff_mode,
                    "topic": eff_topic,
                }
            )

        return {
            "ok": True,
            "generated": generated,
            "skipped": skipped,
            "reply_mode": eff_top_mode,
            "topic": eff_top_topic,
            "items": out_items,
            "drafts": drafts_map,
        }

    async def generate_profile_hook(
        self,
        industry: str = "ride_hailing",
        city: str = "",
        company: str = "",
        advantages: str = "",
        wechat_hint: str = "",
        account_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        ind = industry if industry in LEAD_PRESETS else "general"
        preset = LEAD_PRESETS[ind]
        city_s = str(city or "").strip()
        comp_s = str(company or "").strip()
        adv_s = str(advantages or "").strip()
        hint_s = str(wechat_hint or "").strip()

        tpl = preset["profile_hook_templates"][0]
        city_prefix = f"{city_s}" if city_s else "本地"
        comp_line = f"{comp_s}｜" if comp_s else ""
        adv_line = adv_s if adv_s else ("纯电合规/合同透明/不玩套路" if ind == "ride_hailing" else "透明报价/真实案例/一对一对接")
        dm_guide = hint_s if hint_s else ("直接私信发【城市】领对比明细" if ind == "ride_hailing" else "直接私信留言需求即可")

        if ind == "ride_hailing":
            fallback_bio = (
                f"🚗 {comp_line}{city_prefix}合规网约车运力｜老司机实诚避坑\n"
                f"✅ {adv_line}\n"
                f"📩 {dm_guide}"
            )[:110]
            fallback_pinned = (
                f"很多问{city_prefix}跑网约车月租、双证和流水明细的朋友，"
                f"我已经把{adv_line}的实测对照整理在主页简介里，想按自己情况算笔账直接私信发我城市就行。"
            )
            fallback_dm = (
                f"你好呀！欢迎来了解{city_prefix}跑车和车源情况～"
                "方便说下你现在主要想跑哪个平台、打算全职还是兼职、目前拿到人证了吗？"
                "我给你按真实出车成本算一笔对照账，绝对不绕弯子。"
            )
        else:
            fallback_bio = (
                f"✨ {comp_line}{city_prefix}行业实战分享\n"
                f"✅ {adv_line}\n"
                f"📩 {dm_guide}"
            )[:110]
            fallback_pinned = (
                f"评论区咨询{adv_line}的朋友较多，完整清单已放主页置顶，"
                "需要一对一参考方案可直接私信我留言关键词。"
            )
            fallback_dm = tpl["dm_greeting"]

        profile_bio = fallback_bio
        pinned_comment = fallback_pinned
        dm_greeting = fallback_dm
        source = "template"
        model_name = "template"

        rt = self._get_router()
        if self._router_ready(rt):
            sys_prompt = safety.build_system_prompt(
                persona=(
                    "你是抖音增长运营与私域承接文案专家，擅长设计高信任感、低风控、高私信转化率的"
                    "账号主页简介、置顶视频评论钩子与私信自动迎宾话术。"
                ),
                extra=(
                    "严格遵守平台规则：置顶评论与对外文案绝不能直接留手机号、微信号、QQ、外链或做保本保赚承诺；"
                    "请返回合法 JSON，键名固定为 profile_bio, pinned_comment, dm_greeting。"
                ),
                scene="chat",
            )
            user_prompt = (
                f"行业：{preset['name']}\n"
                f"城市：{city_s or '全国/本地'}\n"
                f"机构/车队名：{comp_s or '个人车队/老司机经验号'}\n"
                f"核心优势：{adv_s or adv_line}\n"
                f"引导方式：{hint_s or dm_guide}\n\n"
                "请生成 3 段文案并返回 JSON：\n"
                "1. profile_bio：抖音主页简介（80字内，带清晰定位+差异化优势+主动私信引导）\n"
                "2. pinned_comment：置顶视频评论区第一条引导语（90字内，温和引导看主页或私信）\n"
                "3. dm_greeting：粉丝主动私信后的高情商迎宾语（110字内，自然追问城市/需求）"
            )
            try:
                if hasattr(rt, "chat_json"):
                    obj, meta = await _wait_for(
                        rt.chat_json(
                            [
                                {"role": "system", "content": sys_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            max_tokens=500,
                            temperature=0.7,
                            user_key="lead:hook:%s:%s" % (ind, account_id or "default"),
                            options={"thinking": False, "search": False},
                        ),
                        timeout=15.0,
                    )
                else:
                    res = await _wait_for(
                        rt.chat(
                            [
                                {"role": "system", "content": sys_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            max_tokens=500,
                            temperature=0.7,
                            user_key="lead:hook:%s:%s" % (ind, account_id or "default"),
                            options={"thinking": False, "search": False},
                        ),
                        timeout=15.0,
                    )
                    meta = res or {}
                    txt = str((res or {}).get("content") or "").strip()
                    i, j = txt.find("{"), txt.rfind("}")
                    obj = json.loads(txt[i:j + 1]) if (i >= 0 and j > i) else {}
                if isinstance(obj, dict):
                    b_raw = str(obj.get("profile_bio") or "").strip()
                    p_raw = str(obj.get("pinned_comment") or "").strip()
                    d_raw = str(obj.get("dm_greeting") or "").strip()
                    if b_raw and safety.classify_output(b_raw, max_chars=200).ok:
                        profile_bio = b_raw[:120]
                        source = "llm"
                    if p_raw:
                        p_clean, pv = safety.sanitize_reply(p_raw, max_chars=120)
                        if pv.ok and p_clean:
                            pinned_comment = p_clean
                            source = "llm"
                    if d_raw:
                        d_clean, dv = safety.sanitize_reply(d_raw, max_chars=140)
                        if dv.ok and d_clean:
                            dm_greeting = d_clean
                            source = "llm"
                    if source == "llm":
                        model_name = str((meta or {}).get("model_name") or "llm")
            except Exception:
                pass

        return {
            "ok": True,
            "industry": ind,
            "industry_name": preset["name"],
            "city": city_s,
            "company": comp_s,
            "account_id": str(account_id or ""),
            "profile_bio": profile_bio,
            "bio": profile_bio,
            "pinned_comment": pinned_comment,
            "dm_greeting": dm_greeting,
            "im_welcome": dm_greeting,
            "im_persona": preset["im_persona"],
            "im_prompt": preset["im_prompt"],
            "source": source,
            "model": model_name,
        }
