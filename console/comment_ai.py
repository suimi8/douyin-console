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
        self._identity_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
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
        dry_run = bool(_get("dry_run", True))
        auto_send = _get("auto_send", None)
        if auto_send is not None:
            dry_run = not bool(auto_send)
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
        if not cfg["auto_send"]:
            return False, "auto_send=false（只生成草稿）"
        if not cfg["allow_write"]:
            return False, "security.allow_write=false（只生成草稿）"
        if cfg["require_approval"]:
            return False, "require_approval=true（等待人工确认）"
        return True, ""

    # ------------------------------------------------------------ 状态
    def status(self, account_id: str) -> Dict[str, Any]:
        cfg = self.cfg(account_id)
        can_send, why = self._gate(cfg)
        hit = self._identity_cache.get(account_id)
        if hit and time.time() - float(hit[0] or 0) > 600:
            hit = None
        session_degraded = bool(
            hit and (hit[1].get("degraded") or not hit[1].get("ok")))
        if session_degraded and can_send:
            can_send = False
            why = hit[1].get("hint") or "网页登录态失效（profile/self），无法真实发布；请重新扫码"
        try:
            targets = self.store.comment_ai_targets(account_id)
        except Exception:
            targets = []
        return {
            "account_id": account_id,
            "config": cfg,
            "can_publish": can_send,
            "gate_reason": why,
            "session_degraded": session_degraded,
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
        now = time.time()
        hit = self._identity_cache.get(account_id)
        if hit and not refresh and now - hit[0] < 600:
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
                self._identity_cache[account_id] = (now, r)
        return r

    # ------------------------------------------------------------ 目标发现
    async def discover(self, account_id: str, ac: Any,
                       cfg: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        cfg = cfg or self.cfg(account_id)
        ident = await self.identity(account_id, ac)
        sec = (ident.get("profile") or {}).get("sec_uid")
        if not sec:
            return []
        posts = await ac.posts_batch(sec, max_items=max(1, cfg["max_works"]),
                                     page_size=18, resume=False)
        out = []
        for a in (posts.get("items") or []):
            aid = str(a.get("aweme_id") or "")
            if not aid:
                continue
            desc = str(a.get("desc") or "")
            await self.store.upsert_comment_ai_target(account_id, aid, desc)
            out.append({"aweme_id": aid, "desc": desc})
        await self.store.flush()
        return out

    async def _targets(self, account_id: str, ac: Any,
                       cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        targets = [{"aweme_id": str(x), "desc": ""} for x in cfg["targets"]
                   if str(x).strip()]
        # 显式 targets 不能被自动发现覆盖，但可以合并最新作品：用户新发的
        # 作品/新评论也应该进入扫描范围，而不是永远只盯着旧 target。
        if cfg["auto_discover"]:
            try:
                discovered = await self.discover(account_id, ac, cfg)
                seen = {str(x.get("aweme_id")) for x in targets}
                for t in discovered:
                    if str(t.get("aweme_id")) not in seen:
                        targets.append(t)
                        seen.add(str(t.get("aweme_id")))
            except Exception:
                pass
        if not targets:
            for t in self.store.comment_ai_targets(account_id):
                if t.get("enabled"):
                    targets.append({"aweme_id": str(t["aweme_id"]),
                                    "desc": t.get("desc") or ""})
        return targets

    # ------------------------------------------------------------ 扫描
    async def scan(self, account_id: str, *, manual: bool = False,
                   force: bool = False) -> Dict[str, Any]:
        lock = self._scan_locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._scan_locks[account_id] = lock
        if lock.locked():
            return {"ok": False, "skipped": "该账号正在扫描"}
        async with lock:
            return await self._scan(account_id, manual=manual, force=force)

    async def _scan(self, account_id: str, *, manual: bool,
                    force: bool) -> Dict[str, Any]:
        cfg = self.cfg(account_id)
        if not cfg["enabled"] and not manual and not force:
            return {"ok": False, "skipped": "评论 AI 未启用"}
        rt = self._router_getter()
        if rt is None:
            return {"ok": False, "error": "LLM router 未初始化"}
        ac = await self._aw_getter(account_id)
        ident = await self.identity(account_id, ac)
        if not ident.get("ok"):
            self._identity_cache[account_id] = (time.time(), ident)
            return {"ok": False, "error": ident.get("hint") or "无法获取自己的身份"}
        me = ident.get("profile") or {}
        my_uid = str(me.get("uid") or "")
        my_sec = str(me.get("sec_uid") or "")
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
        hourly = self.store.comment_ai_sent_since(account_id, time.time() - 3600)

        for t in targets:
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
                if generated >= cfg["max_replies_per_run"]:
                    break
                if hourly >= cfg["max_replies_per_hour"] > 0:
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
                if res.get("status") in ("sent", "draft", "pending"):
                    pass
                # 回复列表
                if cfg["reply_to_replies"] and int(c.get("reply_comment_total") or 0) > 0:
                    try:
                        rr = await ac.comment_replies_batch(
                            aweme_id, str(c.get("cid")), max_items=30)
                    except Exception:
                        rr = {"items": []}
                    prior: List[Dict[str, str]] = [
                        {"role": "user", "content": str(c.get("text") or "")}]
                    for r in (rr.get("items") or []):
                        if generated >= cfg["max_replies_per_run"]:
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
                        # 更新线程上下文
                        prior.append({"role": "user",
                                      "content": str(r.get("text") or "")})
                        if res2.get("out_text"):
                            prior.append({"role": "assistant",
                                          "content": res2["out_text"]})
                    await asyncio.sleep(1.2)
            try:
                await self.store.touch_comment_ai_target(account_id, aweme_id)
            except Exception:
                pass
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
        try:
            r = await rt.chat(
                msgs, max_tokens=max(64, cfg["max_chars"] * 2),
                temperature=0.7, user_key=thread_key,
                options={"thinking": False, "search": False})
            raw = str((r or {}).get("content") or "")
            model = str((r or {}).get("model_name") or "")
        except LLMCallError as exc:
            await self._log(account_id, aweme_id, aweme_desc, c, root,
                            peer_uid, u.get("nickname") or "", text,
                            status="pending", reason="LLM 调用失败: %s" % exc)
            return {"status": "pending", "generated": False}
        except Exception as exc:                           # noqa: BLE001
            await self._log(account_id, aweme_id, aweme_desc, c, root,
                            peer_uid, u.get("nickname") or "", text,
                            status="failed", reason="LLM 异常",
                            error="%s: %s" % (type(exc).__name__, exc))
            return {"status": "failed", "generated": False}

        out, overdict = safety.sanitize_reply(raw, max_chars=cfg["max_chars"])
        if not overdict.ok:
            await self._log(account_id, aweme_id, aweme_desc, c, root,
                            peer_uid, u.get("nickname") or "", text,
                            out_text=out, status="pending",
                            reason="输出复检未通过: %s" % overdict.reason,
                            model=model)
            return {"status": "pending", "generated": True, "out_text": out}

        # 3) 发布/草稿
        if not can_publish:
            status = "pending" if cfg["require_approval"] else "draft"
            await self._log(account_id, aweme_id, aweme_desc, c, root,
                            peer_uid, u.get("nickname") or "", text,
                            out_text=out, status=status,
                            reason=gate_reason, model=model)
            return {"status": status, "generated": True, "out_text": out}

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
                "out_text": out}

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

        if root is None:
            reply_id, reply_to = "0", "0"
        else:
            root_cid = str(root.get("cid") or "0")
            reply_id = root_cid
            reply_to = cid if cid != root_cid else "0"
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
