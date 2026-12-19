# -*- coding: utf-8 -*-
"""作品评论区 AI 自动回复（可选开启，默认草稿）。

链路
----
发现自己的作品 -> 拉评论/回复 -> 去重 -> 安全分类 -> 多轮上下文 ->
LLMRouter（碎米人设） -> 输出复检 -> 写闸门 -> 发布 -> 审计。

安全闸门（全部满足才真正发布）
------------------------------
1. ``comment_ai.enabled = true``
2. ``security.allow_write = true``
3. ``comment_ai.dry_run = false``
4. ``comment_ai.require_approval = false``（否则只生成 pending 草稿）

其它保护
--------
* 只回复自己作品下的评论；不回复自己发的评论。
* 同一 ``(account_id, cid)`` 只处理一次（UNIQUE 约束）。
* 高危/敏感/自残/违法等内容**不调用模型**，直接记录 skipped；
  自伤/暴力紧急风险记 pending 供人工关注，不公开发言。
* 每小时回复上限 + 每次扫描上限；失败不自动重试（避免刷屏）。
* 所有 AI 调用走 ``LLMRouter.chat``，不直连任何模型 API。
"""
from __future__ import annotations

import asyncio
import inspect
import time
from typing import Any, Dict, List, Optional, Tuple

from . import ai_safety as safety
from .llm_router import LLMCallError

CFG_PREFIX = "comment_ai"


class CommentAI:
    def __init__(self, store: Any, settings: Any, router_getter: Any,
                 aw_getter: Any):
        self.store = store
        self.settings = settings
        self._router_getter = router_getter
        self._aw_getter = aw_getter
        self._identity_cache: Dict[str, Tuple[float, Dict[str, Any], int]] = {}
        self._scan_locks: Dict[str, asyncio.Lock] = {}
        self.stats = {"scans": 0, "generated": 0, "sent": 0, "drafts": 0,
                      "skipped": 0, "failed": 0}

    # ------------------------------------------------------------ 配置
    def cfg(self, account_id: Optional[str] = None) -> Dict[str, Any]:
        g = self.settings.get

        def _get(field: str, default: Any) -> Any:
            if account_id:
                v = g("%s.accounts.%s.%s" % (CFG_PREFIX, account_id, field))
                if v is not None:
                    return v
            return g("%s.%s" % (CFG_PREFIX, field), default)

        rt = self._router_getter()
        try:
            llm_ready = bool(rt is not None and rt.reg.resolve_chain(None))
        except Exception:
            # 测试替身/自定义 router 可能没有 reg；只要 router 存在就认为可用。
            llm_ready = rt is not None
        # P3-10 (2026-11-06 审计): 本地回退默认值必须与 settings.DEFAULTS
        # 同方向 (dry_run=True / require_approval=True) —— settings 缺键时
        # fail-safe 落到「只出草稿 + 需人工审批」, 而不是相反的可真发方向。
        # 规范单一真相源：以 comment_ai.dry_run 为准；历史上 defaults_on_v3
        # 迁移或旧版 /api/comment_ai/config 可能在库中残留 comment_ai.auto_send，
        # 仅当 dry_run 未显式设置时才回退 auto_send，绝不让陈旧的 auto_send
        # 反向覆盖 dry_run 导致「开启评论真实发送」失效或关闭总闸失效。
        dry_run_raw = _get("dry_run", None)
        if dry_run_raw is not None:
            dry_run = bool(dry_run_raw)
        else:
            auto_send_raw = _get("auto_send", None)
            dry_run = (not bool(auto_send_raw)) if auto_send_raw is not None else True
        return {
            "enabled": bool(_get("enabled", False)),
            "dry_run": dry_run,
            "auto_send": not dry_run,
            "persona": str(_get("persona", "") or ""),
            "prompt": str(_get("prompt", "") or ""),
            "auto_discover": bool(_get("auto_discover", True)),
            "targets": list(_get("targets", []) or []),
            "scan_interval_s": int(_get("scan_interval_s", 300) or 300),
            "max_works": int(_get("max_works", 20) or 20),
            "comments_per_work": int(_get("comments_per_work", 50) or 50),
            "max_replies_per_run": int(_get("max_replies_per_run", 5) or 5),
            "max_replies_per_hour": int(_get("max_replies_per_hour", 20) or 20),
            "max_chars": int(_get("max_chars", 120) or 120),
            "reply_to_replies": bool(_get("reply_to_replies", True)),
            "reply_to_self": bool(_get("reply_to_self", True)),
            # P3-10: 与 DEFAULTS.require_approval=True 对齐, 缺键时 fail-safe。
            "require_approval": bool(_get("require_approval", True)),
            "public_refusal": bool(_get("public_refusal", False)),
            "context_turns": int(_get("context_turns", 6) or 6),
            "min_comment_chars": int(_get("min_comment_chars", 2) or 0),
            "skip_keywords": [str(x).strip() for x in
                              (_get("skip_keywords", []) or []) if str(x).strip()],
            "allow_write": bool(g("security.allow_write", False)),
            "llm_ready": llm_ready,
        }

    def _gate(self, cfg: Dict[str, Any]) -> Tuple[bool, str]:
        """返回 (能否真实发布, 原因)。"""
        if not cfg["enabled"]:
            return False, "评论 AI 未启用"
        if not cfg["llm_ready"]:
            return False, "没有可用 LLM"
        if cfg["dry_run"] or not cfg["auto_send"]:
            return False, "comment_ai.dry_run=true（只生成草稿）"
        if not cfg["allow_write"]:
            return False, "security.allow_write=false（只生成草稿）"
        if cfg["require_approval"]:
            return False, "require_approval=true（等待人工确认）"
        return True, ""

    # ------------------------------------------------------------ 状态
    def status(self, account_id: str) -> Dict[str, Any]:
        cfg = self.cfg(account_id)
        can_send, why = self._gate(cfg)
        cur_rev = 0
        tripped = False
        tripped_reason = ""
        try:
            from .session_guard import get_session_health, is_session_tripped, session_revision
            cur_rev = session_revision(account_id)
            if is_session_tripped(account_id):
                tripped = True
                tripped_reason = str((get_session_health(account_id) or {}).get("reason") or "")
        except Exception:
            pass
        hit = self._identity_cache.get(account_id)
        if hit and (time.time() - float(hit[0] or 0) > 600 or (len(hit) >= 3 and hit[2] != cur_rev)):
            self._identity_cache.pop(account_id, None)
            hit = None
        session_degraded = bool(
            tripped or (hit and (hit[1].get("degraded") or not hit[1].get("ok"))))
        if session_degraded and can_send:
            can_send = False
            why = tripped_reason or (hit[1].get("hint") if hit else "") or "网页登录态失效（profile/self），无法真实发布；请重新扫码"
        try:
            targets = self.store.comment_ai_targets(account_id)
        except Exception:
            targets = []
        proto_ready = True
        proto_code = "ok"
        proto_reason = ""
        try:
            from .accounts import store as _acct_store
            from .ticket_guard import assess_account_ticket_guard
            _a = _acct_store().get(account_id)
            _tg = assess_account_ticket_guard(
                getattr(_a, "cookies", None),
                getattr(_a, "sign_material", None),
            )
            proto_ready = bool(_tg.get("ready", True))
            proto_code = str(_tg.get("reason_code") or "ok")
            proto_reason = str(_tg.get("message") or "")
        except Exception:
            pass
        return {
            "account_id": account_id,
            "config": cfg,
            "can_publish": can_send,
            "real_send_ready": bool(cfg["allow_write"] and not cfg["dry_run"]),
            "gate_reason": why,
            "session_degraded": session_degraded,
            "protocol_comment_ready": proto_ready,
            "protocol_comment_code": proto_code,
            "protocol_comment_reason": proto_reason,
            "stats": self.store.comment_ai_stats(account_id),
            "recent": self.store.comment_ai_jobs(account_id, limit=30),
            "pending": self.store.comment_ai_jobs(account_id, status="pending",
                                                  limit=50),
            "drafts": self.store.comment_ai_jobs(account_id, status="draft",
                                                 limit=50),
            "targets": targets,
            "runtime": dict(self.stats),
            "safety": {
                "persona_name": safety.PERSONA_NAME,
                "categories": [{"key": k, "name": v}
                               for k, v in safety.CATEGORY_NAMES.items()],
                "values": safety.VALUES_GUIDANCE,
                "refusal": safety.refusal_text(),
            },
        }

    # ------------------------------------------------------------ 身份
    async def identity(self, account_id: str, ac: Any,
                       *, refresh: bool = False) -> Dict[str, Any]:
        acct = getattr(ac, "acct", None)
        plat = str(getattr(acct, "platform", "douyin") or "douyin").strip().lower() or "douyin"
        if plat != "douyin":
            prof = (
                dict(getattr(acct, "profile", None) or {})
                if isinstance(getattr(acct, "profile", None), dict)
                else {}
            )
            return {
                "ok": False,
                "platform": plat,
                "unsupported_platform": True,
                "profile": {
                    "uid": str(prof.get("uid") or prof.get("user_id") or prof.get("red_id") or ""),
                    "sec_uid": str(prof.get("sec_uid") or ""),
                    "nickname": str(prof.get("nickname") or getattr(acct, "label", "") or ""),
                },
                "hint": f"当前账号属于 {plat} 平台，不支持抖音身份接口",
            }
        raw_client = getattr(ac, "client", None)
        if raw_client is not None and not hasattr(raw_client, "signer"):
            return {
                "ok": False,
                "platform": plat,
                "unsupported_platform": True,
                "profile": {},
                "hint": "当前账号客户端不支持抖音签名身份查询",
            }
        now = time.time()
        cur_rev = 0
        try:
            from .session_guard import session_revision
            cur_rev = session_revision(account_id)
        except Exception:
            pass
        hit = self._identity_cache.get(account_id)
        if hit and not refresh and now - hit[0] < 600 and (len(hit) < 3 or hit[2] == cur_rev):
            return hit[1]
        r = await ac.self_profile()
        if not r.get("ok"):
            # profile/self 偶尔会返回 status=8（网页登录态失效/风控），但
            # 评论扫描只需要自己的 uid + sec_uid。账号物料里有 uid，IM 的
            # “自己和自己”会话里有自己的 sec_uid；用这份本地身份兜底，
            # 避免整个评论 AI 因为一个只读身份接口失败而永远 0 扫描。
            sm = getattr(getattr(ac, "acct", None), "sign_material", {}) or {}
            uid = str(sm.get("uid") or "")
            row = self.store.query_one(
                "SELECT peer_sec_uid, nickname FROM im_conversations "
                "WHERE account_id=? AND peer_sec_uid IS NOT NULL "
                "AND peer_sec_uid<>'' AND (peer_uid IS NULL OR peer_uid='') "
                "ORDER BY synced_at DESC LIMIT 1", (account_id,))
            sec = str((row or {}).get("peer_sec_uid") or "")
            if not sec and uid:
                try:
                    pr = self.store.query_one(
                        "SELECT sec_uid FROM user_profiles WHERE user_id=? "
                        "AND sec_uid IS NOT NULL AND sec_uid<>'' "
                        "ORDER BY collected_at DESC LIMIT 1", (uid,))
                    sec = str((pr or {}).get("sec_uid") or "")
                except Exception:
                    pass
            if not sec and uid:
                try:
                    import json as _json
                    mr = self.store.query_one(
                        "SELECT payload FROM my_content WHERE kind='posts' "
                        "AND payload LIKE ? ORDER BY updated_at DESC LIMIT 1",
                        (f'%"uid": "{uid}"%',))
                    if mr:
                        p = _json.loads(mr.get("payload") or "{}")
                        sec = str(((p.get("author") or {}).get("sec_uid")) or "")
                except Exception:
                    pass
            # 即使 IM 自身会话里暂时没有 sec_uid，只要有 uid 也能扫描
            # 显式 targets：评论抓取不依赖 sec_uid，自己的评论用 uid 判断即可。
            if uid:
                r = {
                    "ok": True,
                    "profile": {"uid": uid, "sec_uid": sec,
                                "nickname": (row or {}).get("nickname") or ""},
                    "collect_count": 0, "watchlater_count": 0,
                    "status_code": r.get("status_code"),
                    "degraded": True,
                    "hint": ("profile/self 失败，使用本地账号兜底身份"
                             + ("（缺 sec_uid，自动发现作品不可用，显式 targets 仍可扫描）"
                                if not sec else "")),
                }
                self._identity_cache[account_id] = (now, r, cur_rev)
        else:
            self._identity_cache[account_id] = (now, r, cur_rev)
        return r

    # ------------------------------------------------------------ 目标发现与单作品控制
    async def discover(self, account_id: str, ac: Any,
                       cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        cfg = cfg or self.cfg(account_id)
        ident = await self.identity(account_id, ac)
        sec = (ident.get("profile") or {}).get("sec_uid")
        if not sec:
            return []
        posts = await ac.posts_batch(sec, max_items=max(1, cfg["max_works"]),
                                     page_size=18, resume=False)
        existing_map: Dict[str, bool] = {}
        try:
            for row in self.store.comment_ai_targets(account_id):
                existing_map[str(row.get("aweme_id") or "")] = bool(row.get("enabled", True))
        except Exception:
            pass
        out = []
        for a in (posts.get("items") or []):
            aid = str(a.get("aweme_id") or "")
            if not aid:
                continue
            desc = str(a.get("desc") or "")
            keep_enabled = existing_map.get(aid, True)
            await self.store.upsert_comment_ai_target(
                account_id, aid, desc, enabled=keep_enabled
            )
            out.append({"aweme_id": aid, "desc": desc, "enabled": keep_enabled})
        await self.store.flush()
        return out

    async def set_target_enabled(self, account_id: str, aweme_id: str,
                                 enabled: bool, desc: str = "") -> Dict[str, Any]:
        """启用或停用指定自己作品的评论 AI 自动回复。"""
        aid = str(aweme_id or "").strip()
        if not aid:
            return {"ok": False, "error": "aweme_id 不能为空"}
        cur_desc = desc
        if not cur_desc:
            try:
                for row in self.store.comment_ai_targets(account_id):
                    if str(row.get("aweme_id") or "") == aid:
                        cur_desc = str(row.get("desc") or "")
                        break
            except Exception:
                pass
        await self.store.upsert_comment_ai_target(
            account_id, aid, cur_desc, enabled=bool(enabled)
        )
        await self.store.flush()
        return {
            "ok": True,
            "account_id": account_id,
            "aweme_id": aid,
            "enabled": bool(enabled),
            "targets": self.store.comment_ai_targets(account_id),
        }

    async def recognize_video_target(
        self,
        account_id: str,
        target: str,
        *,
        with_vision: bool = True,
        force_refresh: bool = False,
        uid: str = "admin",
        is_admin: bool = True,
    ) -> Dict[str, Any]:
        """自动解析抖音视频链接/ID 并多维度识别视频内容（标题+标签+视觉画面+热评语境）。"""
        from .video_recognizer import recognize_video

        ac = None
        if self._aw_getter is not None and account_id:
            try:
                ac = await self._aw_getter(account_id)
            except Exception:
                ac = None
        rt = self._router_getter()
        reg = getattr(rt, "reg", None) if rt is not None else None
        ds_web = None
        if rt is not None and hasattr(rt, "_deepseek_adapter"):
            try:
                ds_web = rt._deepseek_adapter()
            except Exception:
                ds_web = None
        return await recognize_video(
            target,
            ac=ac,
            store=self.store,
            reg=reg,
            ds_web=ds_web,
            uid=uid,
            is_admin=is_admin,
            with_vision=with_vision,
            with_comments=True,
            force_refresh=force_refresh,
        )

    async def preview_reply(
        self,
        account_id: str,
        comment_text: str,
        *,
        aweme_desc: str = "",
        author: str = "网友",
        thread: Optional[List[Dict[str, str]]] = None,
        mode: str = "own_reply",
        topic_prompt: str = "",
        video_url: str = "",
        auto_recognize: bool = True,
        persona_override: Optional[str] = None,
        prompt_override: Optional[str] = None,
        uid: str = "admin",
        is_admin: bool = True,
    ) -> Dict[str, Any]:
        """试测 AI 评论生成效果（绝不对外发布）。

        支持两种明确区分主客视角的模式，并支持粘贴视频链接/ID 自动识别视频内容：
        - ``mode="other_video"``：我作为普通观众，自动识别【对方视频内容】后结合【我的提示词】给别人视频写评论；
        - ``mode="own_reply"``：我作为视频作者，紧扣【网友原评论】回复自己作品下的留言。
        """
        from .video_recognizer import looks_like_video_ref

        eff_mode = "other_video" if str(mode or "").strip().lower() in ("other_video", "other", "viewer") else "own_reply"
        cfg = self.cfg(account_id)
        eff_persona = (persona_override if persona_override is not None else cfg["persona"]) or ""
        eff_extra = (prompt_override if prompt_override is not None else cfg["prompt"]) or ""
        clean_desc = str(aweme_desc or "").strip()
        clean_url = str(video_url or "").strip()
        eff_author = str(author or "网友").strip()
        recognized_video: Optional[Dict[str, Any]] = None

        # 自动识别视频：如果显式传了 video_url，或者把抖音链接/ID 直接贴进了视频框
        raw_video_ref = clean_url or (clean_desc if (auto_recognize and looks_like_video_ref(clean_desc)) else "")
        if raw_video_ref and auto_recognize:
            rec = await self.recognize_video_target(
                account_id,
                raw_video_ref,
                with_vision=True,
                uid=uid,
                is_admin=is_admin,
            )
            if rec.get("ok"):
                recognized_video = rec
                rec_summary = str(rec.get("recognized_summary") or "").strip()
                if rec_summary:
                    clean_desc = rec_summary
                if rec.get("author"):
                    eff_author = str(rec["author"])
            elif eff_mode == "other_video" and (not clean_desc or looks_like_video_ref(clean_desc)):
                return {
                    "ok": False,
                    "error": str(rec.get("error") or "自动识别视频失败，请检查链接或手动输入视频内容"),
                }

        if eff_mode == "other_video":
            prompt_text = str(topic_prompt or comment_text or "").strip()
            if not clean_desc:
                return {
                    "ok": False,
                    "error": "请先粘贴对方抖音视频链接 / 视频 ID（系统将自动识别视频内容），或简短填写视频内容",
                }
            if not prompt_text:
                return {
                    "ok": False,
                    "error": "请填写「我的提示词 / 角色立场」（例如：爱狗人士、夸狗狗懂事）",
                }
            check_target = f"{clean_desc} {prompt_text}"
        else:
            prompt_text = str(comment_text or "").strip()
            if not prompt_text:
                return {"ok": False, "error": "请输入网友评论原文"}
            check_target = prompt_text

        verdict = safety.classify_input(check_target)
        if not verdict.ok:
            if verdict.emergency:
                return {
                    "ok": True,
                    "mode": eff_mode,
                    "reply": safety.EMERGENCY_REPLY,
                    "model": "safety:emergency",
                    "grounded_in": prompt_text,
                    "recognized_video": recognized_video,
                    "verdict": verdict.to_dict(),
                }
            return {
                "ok": True,
                "mode": eff_mode,
                "reply": safety.refusal_text() if cfg["public_refusal"] else "",
                "model": "safety:blocked",
                "skipped": True,
                "reason": "命中输入安全边界: %s" % verdict.category_name,
                "grounded_in": prompt_text,
                "recognized_video": recognized_video,
                "verdict": verdict.to_dict(),
            }
        rt = self._router_getter()
        if rt is None:
            return {"ok": False, "error": "LLM router 未初始化"}

        if eff_mode == "other_video":
            msgs = safety.build_other_video_comment_messages(
                video_desc=clean_desc,
                topic_prompt=prompt_text,
                video_author=(eff_author if eff_author and eff_author != "网友" else ""),
                persona=eff_persona,
                extra=eff_extra,
            )
        else:
            msgs = safety.build_comment_messages(
                persona=eff_persona,
                aweme_desc=clean_desc,
                comment_text=prompt_text,
                thread=thread or [],
                author=eff_author,
                extra=eff_extra,
            )

        chat_kw: Dict[str, Any] = {
            "max_tokens": max(64, min(cfg["max_chars"] * 2, 160)),
            "temperature": 0.88,
            "user_key": "comment_preview:%s:%s" % (eff_mode, account_id),
            "options": {"thinking": False, "reasoning_effort": "none", "search": False},
        }
        try:
            sig = inspect.signature(rt.chat)
            if "total_timeout_s" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            ):
                chat_kw["total_timeout_s"] = 45.0
        except (TypeError, ValueError):
            pass
        try:
            r = await asyncio.wait_for(rt.chat(msgs, **chat_kw), timeout=45.0)
            raw = str((r or {}).get("content") or "")
            model = str((r or {}).get("model_name") or "")
        except asyncio.TimeoutError:
            return {"ok": False, "error": "LLM 预览调用超时 (45s)"}
        except Exception as exc:                           # noqa: BLE001
            return {"ok": False, "error": "LLM 调用失败: %s" % exc}

        out_limit = min(cfg["max_chars"], 80) if eff_mode == "other_video" else cfg["max_chars"]
        out, overdict = safety.sanitize_reply(raw, max_chars=out_limit, strip_wave=True)
        return {
            "ok": True,
            "mode": eff_mode,
            "reply": out,
            "model": model,
            "grounded_in": prompt_text,
            "aweme_desc": clean_desc,
            "recognized_video": recognized_video,
            "verdict": overdict.to_dict(),
        }

    # ------------------------------------------------------------ 独立流程：评论他人视频
    async def search_other_videos(
        self,
        account_id: str,
        keyword: str,
        *,
        count: int = 12,
    ) -> Dict[str, Any]:
        """按关键词搜索他人视频，用于「评论他人视频」独立流程选片。"""
        kw = str(keyword or "").strip()
        if not kw:
            return {"ok": False, "error": "请输入搜索关键词（例如：金毛、露营、网约车）", "items": []}
        ac = await self._aw_getter(account_id)
        my_uid = ""
        try:
            ident = await self.identity(account_id, ac)
            my_uid = str(((ident or {}).get("profile") or {}).get("uid") or "")
        except Exception:
            my_uid = ""
        lim = max(1, min(int(count or 12), 20))
        try:
            res = await asyncio.wait_for(ac.search_batch(kw, n=lim, rounds=1), timeout=20.0)
        except asyncio.TimeoutError:
            return {"ok": False, "error": "搜索他人视频超时，请稍后重试", "items": []}
        except Exception as exc:                           # noqa: BLE001
            return {"ok": False, "error": f"搜索失败: {exc}", "items": []}

        from .video_recognizer import _extract_metadata
        items: List[Dict[str, Any]] = []
        for raw in (res.get("items") or []):
            if not isinstance(raw, dict):
                continue
            aid = str(raw.get("aweme_id") or "").strip()
            if not aid:
                continue
            au_uid = str(((raw.get("author") or {}).get("uid")) or "").strip()
            # 过滤自己的作品，确保是给“其他人”的视频评论
            if my_uid and au_uid and au_uid == my_uid:
                continue
            meta = _extract_metadata(raw, aid)
            items.append({
                "aweme_id": meta["aweme_id"],
                "kind": meta["kind"],
                "title": meta["title"],
                "author": meta["author"],
                "tags": meta["tags"],
                "music": meta["music"],
                "duration_s": meta["duration_s"],
                "digg_count": meta["digg_count"],
                "comment_count": meta["comment_count"],
                "cover": meta["cover"],
            })
            if len(items) >= lim:
                break
        return {
            "ok": True,
            "keyword": kw,
            "count": len(items),
            "items": items,
        }

    async def preview_other_videos_batch(
        self,
        account_id: str,
        videos: List[Dict[str, Any]],
        *,
        reply_mode: str = "ai_topic",
        topic_prompt: str = "",
        templates: Optional[List[str]] = None,
        persona_override: str = "",
        prompt_override: str = "",
        auto_recognize: bool = True,
        with_vision: bool = True,
        uid: str = "admin",
        is_admin: bool = True,
    ) -> Dict[str, Any]:
        """独立流程「评论他人视频」批量演练预览（自动识别每条视频内容 + 生成观众视角活人短评，绝不外发）。"""
        if not isinstance(videos, list) or not videos:
            return {"ok": False, "error": "请先在第 1 步添加至少 1 个他人视频", "items": []}

        eff_mode = "template_batch" if str(reply_mode or "").strip() == "template_batch" else "ai_topic"
        clean_topic = str(topic_prompt or "").strip()
        clean_tpls = [str(x).strip() for x in (templates or []) if str(x).strip()]

        if eff_mode == "ai_topic" and not clean_topic:
            return {"ok": False, "error": "请填写「我的提示词 / 角色立场」（例如：爱狗人士、同行交流）", "items": []}
        if eff_mode == "template_batch" and not clean_tpls:
            return {"ok": False, "error": "使用话术库轮播时，请至少填写 1 条评论话术", "items": []}

        if clean_topic:
            tv = safety.classify_input(clean_topic)
            if not tv.ok:
                return {"ok": False, "error": f"提示词未通过安全边界检查: {tv.category_name}", "items": []}

        rt = self._router_getter()
        if eff_mode == "ai_topic" and rt is None:
            return {"ok": False, "error": "LLM 模型尚未就绪，请先前往 AI 反代网关中心启动服务", "items": []}

        used_comments: List[str] = []
        results: List[Dict[str, Any]] = []
        target_list = videos[:15]

        for idx, v in enumerate(target_list):
            if not isinstance(v, dict):
                continue
            aid = str(v.get("aweme_id") or "").strip()
            raw_ref = str(v.get("video_url") or aid or "").strip()
            title = str(v.get("title") or v.get("desc") or "").strip()
            author = str(v.get("author") or v.get("author_name") or "").strip()
            cover = str(v.get("cover") or "").strip()
            rec_summary = str(v.get("recognized_summary") or "").strip()
            rec_obj: Optional[Dict[str, Any]] = None

            # 若还没有识别摘要且提供链接/ID，自动调用多模态视频识别
            if auto_recognize and raw_ref and not rec_summary:
                rec = await self.recognize_video_target(
                    account_id,
                    raw_ref,
                    with_vision=with_vision,
                    uid=uid,
                    is_admin=is_admin,
                )
                if rec.get("ok"):
                    rec_obj = rec
                    aid = str(rec.get("aweme_id") or aid)
                    rec_summary = str(rec.get("recognized_summary") or "").strip()
                    if rec.get("title") and not title:
                        title = str(rec["title"])
                    if rec.get("author") and not author:
                        author = str(rec["author"])
                    if rec.get("cover") and not cover:
                        cover = str(rec["cover"])

            video_desc_for_ai = rec_summary or title or f"抖音视频 {aid}"
            if not aid:
                results.append({
                    "aweme_id": "",
                    "title": title,
                    "author": author,
                    "cover": cover,
                    "ok": False,
                    "error": "未能解析出有效视频 ID",
                    "comment_text": "",
                    "model": "",
                })
                continue

            if eff_mode == "template_batch":
                tpl = clean_tpls[idx % len(clean_tpls)]
                rendered = (
                    tpl.replace("{topic}", clean_topic or "这个话题")
                    .replace("{author}", author or "博主")
                    .replace("{title}", (title or "")[:30])
                )
                clean_out, ov = safety.sanitize_reply(rendered, max_chars=100, strip_wave=True)
                if ov.ok and clean_out:
                    used_comments.append(clean_out)
                    results.append({
                        "aweme_id": aid,
                        "title": title,
                        "author": author,
                        "cover": cover,
                        "recognized_video": rec_obj,
                        "recognized_summary": rec_summary,
                        "ok": True,
                        "comment_text": clean_out,
                        "model": "template:batch",
                        "error": "",
                    })
                else:
                    results.append({
                        "aweme_id": aid,
                        "title": title,
                        "author": author,
                        "cover": cover,
                        "recognized_video": rec_obj,
                        "recognized_summary": rec_summary,
                        "ok": False,
                        "comment_text": "",
                        "model": "template:batch",
                        "error": f"话术未通过安全复检: {ov.reason or '内容不合规'}",
                    })
                continue

            # AI 观众视角生成（带同批次防雷同约束）
            avoid_line = (
                "本批已生成的评论（请换完全不同的表达角度，不要句式雷同）：" + " / ".join(used_comments[-3:])
                if used_comments
                else ""
            )
            extra_txt = "\n".join(x for x in (str(prompt_override or "").strip(), avoid_line) if x)
            msgs = safety.build_other_video_comment_messages(
                video_desc=video_desc_for_ai,
                topic_prompt=clean_topic,
                video_author=author,
                persona=str(persona_override or "").strip(),
                extra=extra_txt,
            )
            chat_kw: Dict[str, Any] = {
                "max_tokens": 140,
                "temperature": 0.88,
                "user_key": "other_video_batch:%s:%s" % (account_id, aid),
                "options": {"thinking": False, "reasoning_effort": "none", "search": False},
            }
            try:
                sig = inspect.signature(rt.chat)
                if "total_timeout_s" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in sig.parameters.values()
                ):
                    chat_kw["total_timeout_s"] = 45.0
            except (TypeError, ValueError):
                pass
            try:
                r = await asyncio.wait_for(rt.chat(msgs, **chat_kw), timeout=45.0)
                raw_out = str((r or {}).get("content") or "")
                model_used = str((r or {}).get("model_name") or "")
                clean_out, ov = safety.sanitize_reply(raw_out, max_chars=80, strip_wave=True)
                if ov.ok and clean_out:
                    used_comments.append(clean_out)
                    results.append({
                        "aweme_id": aid,
                        "title": title,
                        "author": author,
                        "cover": cover,
                        "recognized_video": rec_obj,
                        "recognized_summary": rec_summary,
                        "ok": True,
                        "comment_text": clean_out,
                        "model": model_used,
                        "error": "",
                    })
                else:
                    results.append({
                        "aweme_id": aid,
                        "title": title,
                        "author": author,
                        "cover": cover,
                        "recognized_video": rec_obj,
                        "recognized_summary": rec_summary,
                        "ok": False,
                        "comment_text": "",
                        "model": model_used,
                        "error": f"生成结果未通过安全复检: {ov.reason or '请重试'}",
                    })
            except asyncio.TimeoutError:
                results.append({
                    "aweme_id": aid,
                    "title": title,
                    "author": author,
                    "cover": cover,
                    "recognized_video": rec_obj,
                    "recognized_summary": rec_summary,
                    "ok": False,
                    "comment_text": "",
                    "model": "",
                    "error": "AI 生成超时 (45s)，可单独点「换一条说法」重试",
                })
            except Exception as exc:                       # noqa: BLE001
                results.append({
                    "aweme_id": aid,
                    "title": title,
                    "author": author,
                    "cover": cover,
                    "recognized_video": rec_obj,
                    "recognized_summary": rec_summary,
                    "ok": False,
                    "comment_text": "",
                    "model": "",
                    "error": f"AI 调用失败: {exc}",
                })

        ok_cnt = sum(1 for x in results if x.get("ok"))
        return {
            "ok": ok_cnt > 0,
            "mode": eff_mode,
            "topic_prompt": clean_topic,
            "total": len(results),
            "ready_count": ok_cnt,
            "failed_count": len(results) - ok_cnt,
            "items": results,
        }

    async def publish_other_videos_batch(
        self,
        account_id: str,
        items: List[Dict[str, Any]],
        *,
        confirm: bool = False,
        min_interval_s: float = 4.0,
        max_interval_s: float = 8.0,
    ) -> Dict[str, Any]:
        """独立流程「评论他人视频」安全批量真实发表一级公开评论（严格校验全站评论真发总闸）。"""
        import random

        if not isinstance(items, list) or not items:
            return {"ok": False, "error": "没有待发送的他人视频评论项", "sent": 0, "failed": 0, "skipped": 0, "results": []}
        if not confirm:
            return {
                "ok": False,
                "blocked": True,
                "error": "真实批量发表评论需要显式确认 (confirm=true)",
                "sent": 0,
                "failed": 0,
                "skipped": len(items),
                "results": [],
            }

        cfg = self.cfg(account_id)
        if not cfg["allow_write"]:
            return {
                "ok": False,
                "blocked": True,
                "error": "全局写操作总开关（security.allow_write）未开启，已拦截真实发评",
                "sent": 0,
                "failed": 0,
                "skipped": len(items),
                "results": [],
            }
        if cfg["dry_run"]:
            return {
                "ok": False,
                "blocked": True,
                "error": "评论真实发送总开关当前为关闭状态（comment_ai.dry_run=true），请先开启「评论真实发送」后再执行",
                "sent": 0,
                "failed": 0,
                "skipped": len(items),
                "results": [],
            }

        # 会话熔断预检：若账号已确认掉线或触发验证码，直接阻断并返回明确指引，绝不拿失效 Cookie 连续撞接口
        try:
            from .session_guard import get_session_health, is_session_tripped
            if is_session_tripped(account_id):
                sh = get_session_health(account_id) or {}
                reason = str(
                    sh.get("reason")
                    or "当前抖音账号登录态已失效，请在「个人中心 → 托管抖音号」重新扫码或导入 Cookie 后重试。"
                )
                return {
                    "ok": False,
                    "blocked": False,
                    "sent": 0,
                    "failed": len(items[:15]),
                    "skipped": 0,
                    "total": len(items[:15]),
                    "results": [
                        {
                            "aweme_id": str(it.get("aweme_id") or "").strip(),
                            "title": str(it.get("title") or "").strip(),
                            "author": str(it.get("author") or "").strip(),
                            "comment_text": str(it.get("comment_text") or "").strip(),
                            "ok": False,
                            "status": "failed",
                            "cid": "",
                            "transport": "session_guard",
                            "error": reason,
                        }
                        for it in items[:15]
                        if isinstance(it, dict)
                    ],
                }
        except Exception:
            pass

        ac = await self._aw_getter(account_id)
        lo = max(1.0, min(float(min_interval_s or 4.0), 60.0))
        hi = max(lo, min(float(max_interval_s or 8.0), 120.0))

        sent = 0
        failed = 0
        skipped = 0
        out_rows: List[Dict[str, Any]] = []
        aborted_reason = ""

        batch_items = [it for it in items[:15] if isinstance(it, dict)]
        for idx, it in enumerate(batch_items):
            aid = str(it.get("aweme_id") or "").strip()
            raw_text = str(it.get("comment_text") or "").strip()
            title = str(it.get("title") or "").strip()
            author = str(it.get("author") or "").strip()
            if aborted_reason:
                skipped += 1
                out_rows.append({
                    "aweme_id": aid,
                    "title": title,
                    "author": author,
                    "comment_text": raw_text,
                    "ok": False,
                    "status": "skipped",
                    "cid": "",
                    "transport": "session_guard",
                    "error": aborted_reason,
                })
                continue
            if not aid or not raw_text:
                skipped += 1
                out_rows.append({
                    "aweme_id": aid,
                    "title": title,
                    "author": author,
                    "comment_text": raw_text,
                    "ok": False,
                    "status": "skipped",
                    "error": "缺少视频 ID 或评论正文",
                })
                continue

            clean_text, ov = safety.sanitize_reply(raw_text, max_chars=cfg["max_chars"], strip_wave=True)
            if not ov.ok or not clean_text:
                skipped += 1
                out_rows.append({
                    "aweme_id": aid,
                    "title": title,
                    "author": author,
                    "comment_text": raw_text,
                    "ok": False,
                    "status": "skipped",
                    "error": f"安全合规拦截: {ov.reason or '内容不合规'}",
                })
                continue

            try:
                pub = await ac.comment_publish(aid, clean_text)
                ok = bool((pub or {}).get("ok"))
                cid = str((pub or {}).get("cid") or "")
                transport = str((pub or {}).get("transport") or "protocol")
                if ok:
                    sent += 1
                    row = {
                        "aweme_id": aid,
                        "title": title,
                        "author": author,
                        "comment_text": clean_text,
                        "ok": True,
                        "status": "sent",
                        "cid": cid,
                        "transport": transport,
                        "error": "",
                    }
                else:
                    failed += 1
                    err_msg = str((pub or {}).get("status_msg") or f"status_code={(pub or {}).get('status_code')}")
                    err_code = str((pub or {}).get("reason_code") or ((pub or {}).get("raw") or {}).get("error_code") or "")
                    row = {
                        "aweme_id": aid,
                        "title": title,
                        "author": author,
                        "comment_text": clean_text,
                        "ok": False,
                        "status": "failed",
                        "cid": "",
                        "transport": transport,
                        "error": err_msg,
                    }
                    if err_code in ("missing_ticket_guard_key", "ticket_guard_key_mismatch", "missing_ticket_guard_ticket"):
                        aborted_reason = "已触发防掉线保护拦截：当前账号缺少协议发评私钥，已停止剩余条目以保护账号在线"
                    elif err_code in ("session_expired", "captcha_required") or any(
                        k in err_msg for k in ("登录态已失效", "用户未登录", "安全验证", "滑块", "验证码")
                    ):
                        aborted_reason = "已自动熔断中止剩余任务：账号登录态失效或触发安全验证，避免连续撞风控"
            except Exception as exc:                       # noqa: BLE001
                failed += 1
                row = {
                    "aweme_id": aid,
                    "title": title,
                    "author": author,
                    "comment_text": clean_text,
                    "ok": False,
                    "status": "failed",
                    "cid": "",
                    "transport": "",
                    "error": str(exc),
                }
            out_rows.append(row)
            try:
                if self.store is not None and hasattr(self.store, "log_event"):
                    await self.store.log_event(
                        "comment_ai.other_video.publish",
                        {
                            "account_id": account_id,
                            "aweme_id": aid,
                            "ok": row["ok"],
                            "cid": row.get("cid") or "",
                            "text": clean_text[:120],
                            "error": row.get("error") or "",
                        },
                    )
            except Exception:
                pass
            if idx < len(batch_items) - 1 and not aborted_reason:
                await asyncio.sleep(random.uniform(lo, hi))

        return {
            "ok": sent > 0 or failed == 0,
            "blocked": False,
            "sent": sent,
            "failed": failed,
            "skipped": skipped,
            "total": len(out_rows),
            "results": out_rows,
        }

    async def _targets(self, account_id: str, ac: Any,
                       cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        disabled_ids = set()
        stored_rows: List[Dict[str, Any]] = []
        try:
            stored_rows = self.store.comment_ai_targets(account_id)
            disabled_ids = {
                str(r.get("aweme_id") or "")
                for r in stored_rows
                if not bool(r.get("enabled", True))
            }
        except Exception:
            pass

        targets = [{"aweme_id": str(x), "desc": ""} for x in cfg["targets"]
                   if str(x).strip() and str(x).strip() not in disabled_ids]
        # 显式 targets 不能被自动发现覆盖，但可以合并最新作品：用户新发的
        # 作品/新评论也应该进入扫描范围，而不是永远只盯着旧 target。
        if cfg["auto_discover"]:
            try:
                discovered = await self.discover(account_id, ac, cfg)
                seen = {str(x.get("aweme_id")) for x in targets}
                for t in discovered:
                    aid = str(t.get("aweme_id") or "")
                    if aid and aid not in seen and t.get("enabled", True) and aid not in disabled_ids:
                        targets.append({"aweme_id": aid, "desc": t.get("desc") or ""})
                        seen.add(aid)
            except Exception:
                pass
        if not targets:
            for t in stored_rows:
                if t.get("enabled"):
                    targets.append({"aweme_id": str(t["aweme_id"]),
                                    "desc": t.get("desc") or ""})
        return targets

    # ------------------------------------------------------------ 扫描
    async def scan(self, account_id: str, *, manual: bool = False,
                   force: bool = False,
                   target_aweme_id: Optional[str] = None) -> Dict[str, Any]:
        lock = self._scan_locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._scan_locks[account_id] = lock
        if lock.locked():
            return {"ok": False, "skipped": "该账号正在扫描"}
        async with lock:
            return await self._scan(
                account_id, manual=manual, force=force,
                target_aweme_id=target_aweme_id,
            )

    async def _scan(self, account_id: str, *, manual: bool,
                    force: bool,
                    target_aweme_id: Optional[str] = None) -> Dict[str, Any]:
        cfg = self.cfg(account_id)
        if not cfg["enabled"] and not manual and not force:
            return {"ok": False, "skipped": "评论 AI 未启用"}
        if not manual and not force:
            try:
                from .session_guard import get_session_health, is_session_tripped
                if is_session_tripped(account_id):
                    sh = get_session_health(account_id)
                    return {
                        "ok": False,
                        "skipped": sh.get("reason") or "账号登录态已失效，已自动暂停后台扫描，请重新扫码",
                        "session_tripped": True,
                    }
            except Exception:
                pass
        rt = self._router_getter()
        if rt is None:
            return {"ok": False, "error": "LLM router 未初始化"}
        ac = await self._aw_getter(account_id)
        ident = await self.identity(account_id, ac)
        if not ident.get("ok"):
            _rev = 0
            try:
                from .session_guard import session_revision
                _rev = session_revision(account_id)
            except Exception:
                pass
            self._identity_cache[account_id] = (time.time(), ident, _rev)
            return {"ok": False, "error": ident.get("hint") or "无法获取自己的身份"}
        me = ident.get("profile") or {}
        my_uid = str(me.get("uid") or "")
        my_sec = str(me.get("sec_uid") or "")
        if target_aweme_id and str(target_aweme_id).strip():
            tid = str(target_aweme_id).strip()
            tdesc = ""
            try:
                detail = await ac.detail(tid)
                tdesc = str((detail.get("item") or {}).get("desc") or detail.get("desc") or "")
            except Exception:
                pass
            try:
                await self.store.upsert_comment_ai_target(account_id, tid, tdesc, enabled=True)
            except Exception:
                pass
            targets = [{"aweme_id": tid, "desc": tdesc}]
        else:
            targets = await self._targets(account_id, ac, cfg)
        self.stats["scans"] += 1
        generated = 0
        sent = 0
        drafts = 0
        skipped = 0
        failed = 0
        errors: List[str] = []
        can_publish, gate_reason = self._gate(cfg)
        if ident.get("degraded") and can_publish:
            # profile/self 失败通常是网页写权限失效；不要发布后再收 403/8，
            # 先落草稿并明确提示，重新扫码恢复网页登录态后可继续。
            can_publish = False
            gate_reason = "网页登录态失效（profile/self），已改存草稿；请重新扫码"
            try:
                from .session_guard import mark_session_invalid
                mark_session_invalid(account_id, gate_reason, code="session_expired")
            except Exception:
                pass
        elif not ident.get("degraded"):
            try:
                from .session_guard import mark_session_healthy
                mark_session_healthy(account_id)
            except Exception:
                pass
        hourly = self.store.comment_ai_sent_since(account_id, time.time() - 3600)
        consec_llm_fail = 0

        def _cap_reached() -> bool:
            return (
                generated >= cfg["max_replies_per_run"]
                or (cfg["max_replies_per_hour"] > 0 and hourly >= cfg["max_replies_per_hour"])
            )

        for t in targets:
            if _cap_reached() or consec_llm_fail >= 2:
                break
            aweme_id = str(t.get("aweme_id") or "")
            if not aweme_id:
                continue
            try:
                cm = await ac.comments_batch(
                    aweme_id, max_items=max(1, cfg["comments_per_work"]))
            except Exception as exc:                       # noqa: BLE001
                errors.append("%s: %s" % (aweme_id, exc))
                continue
            for c in (cm.get("items") or []):
                if _cap_reached() or consec_llm_fail >= 2:
                    break
                res = await self._maybe_reply(
                    account_id, ac, cfg, rt, aweme_id, t.get("desc") or "",
                    c, root=None, me_uid=my_uid, me_sec=my_sec,
                    can_publish=can_publish, gate_reason=gate_reason)
                if res.get("generated"):
                    generated += 1
                if res.get("status") == "sent":
                    sent += 1
                    hourly += 1
                elif res.get("status") in ("draft", "pending"):
                    drafts += 1
                elif res.get("status") == "skipped":
                    skipped += 1
                elif res.get("status") == "failed":
                    failed += 1
                if res.get("llm_failed"):
                    consec_llm_fail += 1
                    if consec_llm_fail >= 2:
                        errors.append("LLM 连续失败/超时 %d 次，已提前终止本轮扫描" % consec_llm_fail)
                        break
                elif res.get("llm_ok"):
                    consec_llm_fail = 0
                # 回复列表
                if (
                    cfg["reply_to_replies"]
                    and int(c.get("reply_comment_total") or 0) > 0
                    and not _cap_reached()
                    and consec_llm_fail < 2
                ):
                    try:
                        rr = await ac.comment_replies_batch(
                            aweme_id, str(c.get("cid")), max_items=30)
                    except Exception:
                        rr = {"items": []}
                    prior: List[Dict[str, str]] = [
                        {"role": "user", "content": str(c.get("text") or "")}]
                    for r in (rr.get("items") or []):
                        if _cap_reached() or consec_llm_fail >= 2:
                            break
                        res2 = await self._maybe_reply(
                            account_id, ac, cfg, rt, aweme_id,
                            t.get("desc") or "", r, root=c,
                            me_uid=my_uid, me_sec=my_sec,
                            can_publish=can_publish, gate_reason=gate_reason,
                            thread=list(prior))
                        if res2.get("generated"):
                            generated += 1
                        if res2.get("status") == "sent":
                            sent += 1
                            hourly += 1
                        elif res2.get("status") in ("draft", "pending"):
                            drafts += 1
                        elif res2.get("status") == "skipped":
                            skipped += 1
                        elif res2.get("status") == "failed":
                            failed += 1
                        if res2.get("llm_failed"):
                            consec_llm_fail += 1
                            if consec_llm_fail >= 2:
                                errors.append(
                                    "LLM 连续失败/超时 %d 次，已提前终止本轮扫描"
                                    % consec_llm_fail
                                )
                                break
                        elif res2.get("llm_ok"):
                            consec_llm_fail = 0
                        # 更新线程上下文
                        prior.append({"role": "user",
                                      "content": str(r.get("text") or "")})
                        if res2.get("out_text"):
                            prior.append({"role": "assistant",
                                          "content": res2["out_text"]})
                    if not _cap_reached() and consec_llm_fail < 2:
                        await asyncio.sleep(1.2)
            try:
                await self.store.touch_comment_ai_target(account_id, aweme_id)
            except Exception:
                pass
            if _cap_reached() or consec_llm_fail >= 2:
                break
            await asyncio.sleep(1.5)

        self.stats["generated"] += generated
        self.stats["sent"] += sent
        self.stats["drafts"] += drafts
        self.stats["skipped"] += skipped
        self.stats["failed"] += failed
        try:
            await self.store.flush()
        except Exception:
            pass
        return {"ok": True, "account_id": account_id, "targets": len(targets),
                "generated": generated, "sent": sent, "drafts": drafts,
                "skipped": skipped, "failed": failed,
                "can_publish": can_publish, "gate_reason": gate_reason,
                "errors": errors[:10]}

    async def _maybe_reply(self, account_id: str, ac: Any,
                           cfg: Dict[str, Any], rt: Any, aweme_id: str,
                           aweme_desc: str, c: Dict[str, Any],
                           *, root: Optional[Dict[str, Any]],
                           me_uid: str, me_sec: str, can_publish: bool,
                           gate_reason: str,
                           thread: Optional[List[Dict[str, str]]] = None
                           ) -> Dict[str, Any]:
        cid = str(c.get("cid") or "")
        if not cid:
            return {"status": "skipped"}
        if self.store.comment_ai_exists(account_id, cid):
            return {"status": "skipped"}
        u = c.get("user") or {}
        peer_uid = str(u.get("uid") or "")
        peer_sec = str(u.get("sec_uid") or "")
        text = str(c.get("text") or "").strip()
        is_self = bool((me_uid and peer_uid == me_uid)
                       or (me_sec and peer_sec == me_sec))
        if is_self:
            # 账号本人自己的评论默认也回复（测试用），但必须防自循环：
            # 1) 回复成功后会把自己的回复 cid 写入 comment_ai_jobs；
            # 2) 若 cid 缺失，则用「同作品下已发过同样文本」兜底跳过。
            if not cfg.get("reply_to_self", True):
                return {"status": "skipped"}
            if self.store.comment_ai_text_seen(account_id, aweme_id, text):
                return {"status": "skipped"}
        if len(text) < cfg["min_comment_chars"]:
            return {"status": "skipped"}
        for kw in cfg["skip_keywords"]:
            if kw and kw in text:
                await self._log(account_id, aweme_id, aweme_desc, c, root,
                                peer_uid, u.get("nickname") or "", text,
                                status="skipped", reason="命中跳过关键词: %s" % kw)
                return {"status": "skipped"}

        # 1) 输入安全闸门：高危内容不调用模型
        verdict = safety.classify_input(text)
        if not verdict.ok:
            if verdict.emergency:
                await self._log(account_id, aweme_id, aweme_desc, c, root,
                                peer_uid, u.get("nickname") or "", text,
                                status="pending",
                                reason="紧急风险（自伤/暴力），需人工关注")
                return {"status": "pending", "generated": False}
            if cfg["public_refusal"]:
                out = safety.refusal_text()
                if can_publish:
                    ok, res = await self._publish(ac, aweme_id, cid, root, out)
                    if ok:
                        await self._mark_bot_reply(account_id, aweme_id, cid,
                                                   root, out, res, peer_uid)
                    await self._log(
                        account_id, aweme_id, aweme_desc, c, root, peer_uid,
                        u.get("nickname") or "", text, out_text=out,
                        status="sent" if ok else "failed",
                        reason=None if ok else (res.get("status_msg") or "发布失败"),
                        model="safety:refusal",
                        sent_at=time.time() if ok else None,
                        error=None if ok else str(res)[:300])
                    return {"status": "sent" if ok else "failed",
                            "generated": True, "out_text": out}
                await self._log(account_id, aweme_id, aweme_desc, c, root,
                                peer_uid, u.get("nickname") or "", text,
                                out_text=out, status="draft",
                                reason=gate_reason, model="safety:refusal")
                return {"status": "draft", "generated": True, "out_text": out}
            await self._log(account_id, aweme_id, aweme_desc, c, root,
                            peer_uid, u.get("nickname") or "", text,
                            status="skipped",
                            reason="安全边界: %s" % verdict.category_name)
            return {"status": "skipped"}

        # 2) 构造多轮上下文
        msgs = safety.build_comment_messages(
            persona=cfg["persona"], aweme_desc=aweme_desc, comment_text=text,
            thread=thread or [], author=str(u.get("nickname") or ""),
            extra=cfg["prompt"])
        thread_key = "comment:%s:%s:%s" % (
            account_id, aweme_id, peer_uid or cid)
        chat_kw: Dict[str, Any] = {
            "max_tokens": max(64, cfg["max_chars"] * 2),
            "temperature": 0.7,
            "user_key": thread_key,
            "options": {"thinking": False, "reasoning_effort": "none", "search": False},
        }
        try:
            sig = inspect.signature(rt.chat)
            if "total_timeout_s" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            ):
                chat_kw["total_timeout_s"] = 40.0
        except (TypeError, ValueError):
            pass
        try:
            r = await asyncio.wait_for(
                rt.chat(msgs, **chat_kw),
                timeout=40.0,
            )
            raw = str((r or {}).get("content") or "")
            model = str((r or {}).get("model_name") or "")
        except asyncio.TimeoutError:
            await self._log(account_id, aweme_id, aweme_desc, c, root,
                            peer_uid, u.get("nickname") or "", text,
                            status="pending", reason="LLM 调用超时 (40s)")
            return {"status": "pending", "generated": False, "llm_failed": True}
        except LLMCallError as exc:
            await self._log(account_id, aweme_id, aweme_desc, c, root,
                            peer_uid, u.get("nickname") or "", text,
                            status="pending", reason="LLM 调用失败: %s" % exc)
            return {"status": "pending", "generated": False, "llm_failed": True}
        except Exception as exc:                           # noqa: BLE001
            await self._log(account_id, aweme_id, aweme_desc, c, root,
                            peer_uid, u.get("nickname") or "", text,
                            status="failed", reason="LLM 异常",
                            error="%s: %s" % (type(exc).__name__, exc))
            return {"status": "failed", "generated": False, "llm_failed": True}

        out, overdict = safety.sanitize_reply(raw, max_chars=cfg["max_chars"], strip_wave=True)
        if not overdict.ok:
            await self._log(account_id, aweme_id, aweme_desc, c, root,
                            peer_uid, u.get("nickname") or "", text,
                            out_text=out, status="pending",
                            reason="输出复检未通过: %s" % overdict.reason,
                            model=model)
            return {"status": "pending", "generated": True, "out_text": out, "llm_ok": True}

        # 3) 发布/草稿
        if not can_publish:
            status = "pending" if cfg["require_approval"] else "draft"
            await self._log(account_id, aweme_id, aweme_desc, c, root,
                            peer_uid, u.get("nickname") or "", text,
                            out_text=out, status=status,
                            reason=gate_reason, model=model)
            return {"status": status, "generated": True, "out_text": out, "llm_ok": True}

        ok, res = await self._publish(
            ac, aweme_id, cid, root, out)
        if ok:
            await self._mark_bot_reply(account_id, aweme_id, cid, root, out,
                                       res, peer_uid)
        await self._log(account_id, aweme_id, aweme_desc, c, root,
                        peer_uid, u.get("nickname") or "", text,
                        out_text=out, status="sent" if ok else "failed",
                        reason=None if ok else (res.get("status_msg") or "发布失败"),
                        model=model, sent_at=time.time() if ok else None,
                        error=None if ok else str(res)[:300])
        return {"status": "sent" if ok else "failed", "generated": True,
                "out_text": out, "llm_ok": True}

    async def _publish(self, ac: Any, aweme_id: str, cid: str,
                       root: Optional[Dict[str, Any]], text: str
                       ) -> Tuple[bool, Dict[str, Any]]:
        # SEC-18: 发出前重新核验安全总闸与开关，消除 TOCTOU 窗口
        sg = self.settings
        if not bool(sg.get("security.allow_write", False)):
            return False, {"status_msg": "发布已被安全总闸 (security.allow_write=false) 拦截"}
        if not bool(sg.get("comment_ai.enabled", False)):
            return False, {"status_msg": "评论 AI 已停用"}
        if bool(sg.get("comment_ai.dry_run", True)):
            return False, {"status_msg": "处于 dry_run 试跑模式，禁止真实发布"}

        # 精确挂接被回复评论：回复一级评论时 reply_id 必须为该评论 cid，
        # 回复楼中楼子评论时 reply_id=root_cid 且 reply_to_reply_id=cid。
        if root is None:
            reply_id = str(cid or "0")
            reply_to = "0"
        else:
            root_cid = str(root.get("cid") or "0")
            reply_id = root_cid
            reply_to = cid if (cid and cid != root_cid) else "0"
        try:
            res = await ac.comment_publish(aweme_id, text,
                                           reply_id=reply_id,
                                           reply_to_reply_id=reply_to)
            return bool(res.get("ok")), res
        except Exception as exc:                           # noqa: BLE001
            return False, {"status_msg": "%s: %s" % (type(exc).__name__, exc)}

    async def _mark_bot_reply(self, account_id: str, aweme_id: str,
                              cid: str, root: Optional[Dict[str, Any]],
                              text: str, res: Dict[str, Any],
                              peer_uid: str = "") -> None:
        """记录机器人回复的 cid；下一轮扫描据此跳过，避免自问自答。"""
        bot_cid = str((res or {}).get("cid") or "")
        if not bot_cid:
            return
        parent = str((root or {}).get("cid") or cid)
        root_cid = str((root or {}).get("cid") or cid)
        try:
            await self.store.mark_comment_ai_bot_reply(
                account_id, aweme_id, bot_cid, parent_cid=parent,
                root_cid=root_cid, text=text, peer_uid=peer_uid)
        except Exception:
            pass

    async def _log(self, account_id: str, aweme_id: str, aweme_desc: str,
                   c: Dict[str, Any], root: Optional[Dict[str, Any]],
                   peer_uid: str, peer_name: str, in_text: str, *,
                   out_text: Optional[str] = None, status: str,
                   reason: Optional[str] = None, model: Optional[str] = None,
                   sent_at: Optional[float] = None,
                   error: Optional[str] = None) -> None:
        await self.store.write_comment_ai({
            "account_id": account_id, "aweme_id": aweme_id,
            "aweme_desc": aweme_desc, "cid": str(c.get("cid") or ""),
            "parent_cid": str((root or {}).get("cid") or "") or None,
            "root_cid": str((root or c).get("cid") or ""),
            "peer_uid": peer_uid, "peer_name": peer_name,
            "in_text": in_text, "out_text": out_text, "status": status,
            "reason": reason, "model": model, "error": error,
            "created_at": time.time(), "sent_at": sent_at})

    # ------------------------------------------------------------ 人工队列
    async def resolve(self, rid: int, action: str, text: str = "",
                      by: str = "api") -> Dict[str, Any]:
        job = self.store.comment_ai_job(rid)
        if not job:
            return {"ok": False, "error": "记录不存在"}
        if action == "dismiss":
            if str(job.get("status")) in ("sent", "sending"):
                return {"ok": False, "error": "任务已发送或正在发送中，无法忽略"}
            await self.store.resolve_comment_ai(rid, "skipped", text, by)
            return {"ok": True, "status": "skipped"}
        if action != "send":
            return {"ok": False, "error": "action 必须是 send/dismiss"}
        orig_status = str(job.get("status") or "pending")
        out = (text or job.get("out_text") or "").strip()
        if not out:
            return {"ok": False, "error": "没有可发送的文本"}
        verdict = safety.classify_output(out, max_chars=1000)
        if not verdict.ok:
            return {"ok": False, "error": "输出复检未通过: %s" % verdict.reason}
        # 人工放行豁免 require_approval (这正是人工队列的用途), 但
        # 「评论 AI 已关闭」时不允许再发 —— 关掉功能等于停止写操作。
        # 租户隔离由 _aw_getter -> client_for 负责 (越权抛 PermissionError)。
        try:
            cfg = self.cfg(job["account_id"])
        except Exception:
            cfg = {}
        if not cfg.get("enabled", False):
            return {"ok": False, "error": "评论 AI 未启用, 无法发布"}
        # SEC-20: 并发防护，使用原子 CAS 占用任务，防止并发双发
        if not self.store.claim_comment_ai(rid):
            return {"ok": False, "error": "该任务已被处理或正在发送中"}

        phase = "aw_getter"
        ok = False
        try:
            ac = await self._aw_getter(job["account_id"])
            root = None
            if job.get("parent_cid"):
                root = {"cid": job["parent_cid"]}
            phase = "publish"
            ok, res = await self._publish(ac, job["aweme_id"], job["cid"],
                                          root, out)
            if ok:
                phase = "mark"
                await self._mark_bot_reply(job["account_id"], job["aweme_id"],
                                           job["cid"], root, out, res,
                                           str(job.get("peer_uid") or ""))
            await self.store.resolve_comment_ai(
                rid, "sent" if ok else "failed", out, by)
            return {"ok": ok, "result": res}
        except asyncio.CancelledError:
            revert_status = "sent" if ok else orig_status
            try:
                await asyncio.shield(self.store.resolve_comment_ai(
                    rid, revert_status, out if ok else "", by))
            except Exception:
                pass
            raise
        except BaseException:
            if ok:
                revert_status = "sent"
            elif phase == "aw_getter":
                revert_status = orig_status
            else:
                revert_status = "failed"
            try:
                await self.store.resolve_comment_ai(
                    rid, revert_status, out if ok else "", by)
            except Exception:
                pass
            raise

    # ------------------------------------------------------------ 后台循环
    async def run_forever(self, account_ids_getter, stop: asyncio.Event
                          ) -> None:
        """每 30s 检查一次；按每账号 scan_interval 节流。"""
        last: Dict[str, float] = {}
        last_prune = 0.0
        while not stop.is_set():
            try:
                now = time.time()
                if now - last_prune > 86400:
                    last_prune = now
                    try:
                        await self.store.prune_comment_ai(90)
                    except Exception:
                        pass
                for aid in account_ids_getter():
                    cfg = self.cfg(aid)
                    if not cfg["enabled"]:
                        continue
                    now = time.time()
                    if now - last.get(aid, 0) < max(30, cfg["scan_interval_s"]):
                        continue
                    last[aid] = now
                    try:
                        await self.scan(aid)
                    except Exception:
                        pass
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=30)
            except asyncio.TimeoutError:
                pass
