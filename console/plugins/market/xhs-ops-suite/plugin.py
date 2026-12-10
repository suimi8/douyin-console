# -*- coding: utf-8 -*-
"""小红书笔记与私域运营套件 (xhs.ops.suite)。

官方小红书平台专属插件：
- 监听 ``xhs.note.captured`` 与 ``xhs.comment.received`` 事件并维护有界内存环形缓冲；
- 提供声明式 UI 面板数据源（账号规模 KPI、笔记捕获 KPI、AI 产出 KPI、配置表单、笔记表格与使用说明）；
- 暴露 ``generate_note_copy``、``reply_comment``、``record_note``、``status`` 四个标准 RPC 动作，
  在宿主未配置 LLM 时自动优雅降级为高质量小红书运营模板，保障零崩溃与可预测体验。
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import json
import re
import time
from typing import Any, Deque, Dict, List, Optional, Tuple

_MAX_NOTES = 200
_MAX_COMMENTS = 200
_MAX_DRAFTS = 100
_MAX_SEEN_IDS = 512

_DEFAULT_CONFIG: Dict[str, Any] = {
    "default_tone": "种草真诚风",
    "max_hashtags": 6,
    "auto_capture_log": True,
}


def _fmt_ts(ts: Optional[float] = None) -> str:
    val = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(val).strftime("%Y-%m-%d %H:%M:%S")


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _unwrap_event(ev: Any) -> Dict[str, Any]:
    """兼容 dict 与宿主 Event 对象，统一提取事件 payload。"""
    if isinstance(ev, dict):
        data = dict(ev)
        if isinstance(data.get("payload"), dict):
            merged = dict(data["payload"])
            for k in ("account_id", "room_id", "ts", "source"):
                if k not in merged and data.get(k) is not None:
                    merged[k] = data[k]
            return merged
        return data
    payload = getattr(ev, "payload", None)
    if isinstance(payload, dict):
        merged = dict(payload)
        for k in ("account_id", "room_id", "ts", "source"):
            v = getattr(ev, k, None)
            if k not in merged and v is not None:
                merged[k] = v
        return merged
    return {}


def _normalize_keywords(keywords: Any) -> List[str]:
    if not keywords:
        return []
    raw_items: List[str] = []
    if isinstance(keywords, str):
        raw_items = re.split(r"[,，、;\s]+", keywords)
    elif isinstance(keywords, (list, tuple, set)):
        for item in keywords:
            if item is not None:
                raw_items.append(str(item))
    out: List[str] = []
    seen: set = set()
    for item in raw_items:
        clean = item.strip().lstrip("#")
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _extract_llm_text(resp: Any) -> Tuple[str, str]:
    """从 ctx.call_llm 返回值中提取文本与模型名。"""
    if isinstance(resp, str):
        return resp.strip(), ""
    if isinstance(resp, dict):
        text = str(
            resp.get("content")
            or resp.get("text")
            or resp.get("message")
            or ""
        ).strip()
        model = str(
            resp.get("model_name")
            or resp.get("model")
            or resp.get("provider_name")
            or ""
        ).strip()
        return text, model
    return "", ""


def _parse_json_object(text: str) -> Optional[Dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, flags=re.S)
    candidate = fenced.group(1) if fenced else raw
    if not candidate.startswith("{"):
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start >= 0 and end > start:
            candidate = candidate[start : end + 1]
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _build_hashtags(topic: str, keywords: List[str], limit: int) -> List[str]:
    cap = max(1, min(15, int(limit or 6)))
    seeds: List[str] = []
    clean_topic = re.sub(r"[\s#，,。！!？?]+", "", topic)[:16]
    if clean_topic:
        seeds.append(clean_topic)
    seeds.extend(keywords)
    seeds.extend(["小红书种草", "实用攻略", "好物分享", "日常干货", "真实测评", "收藏不亏"])
    out: List[str] = []
    seen: set = set()
    for tag in seeds:
        t = re.sub(r"[\s#]+", "", str(tag or ""))
        if not t or t in seen:
            continue
        seen.add(t)
        out.append("#" + t)
        if len(out) >= cap:
            break
    return out


def _fallback_note_copy(
    topic: str,
    tone: str,
    keywords: List[str],
    max_hashtags: int,
) -> Dict[str, Any]:
    kw_text = "、".join(keywords[:3]) if keywords else "真实体验、避坑要点、实用清单"
    titles = [
        f"姐妹们！关于「{topic}」这篇真实功课请直接抄作业✨",
        f"踩坑总结｜{topic}到底怎么选？看完少走90%弯路💡",
        f"亲测有效！{topic}保姆级攻略（含{kw_text.split('、')[0]}）📌",
    ]
    body = (
        f"哈喽宝子们～今天用【{tone}】把大家问爆的「{topic}」整理成一篇可直接照抄的实用笔记👇\n\n"
        f"1️⃣ 核心亮点与关注点：围绕 {kw_text} 做了实测对比，先看需求再入手不花冤枉钱；\n"
        f"2️⃣ 实操小技巧：建议先从高频使用场景切入，做好前后记录，效果一眼看得见；\n"
        f"3️⃣ 避坑提醒：别盲目跟风高溢价款，按预算和自身情况匹配才最香！\n\n"
        f"💬 你们在「{topic}」上最关心哪一点？评论区告诉我，看到都会认真回复～觉得有用记得先点赞+收藏，下次找不迷路！"
    )
    hashtags = _build_hashtags(topic, keywords, max_hashtags)
    return {
        "titles": titles,
        "title": titles[0],
        "body": body,
        "hashtags": hashtags,
    }


def _fallback_comment_reply(
    note_title: str,
    comment_text: str,
    persona: str,
) -> str:
    clean_comment = comment_text.strip()
    if any(k in clean_comment for k in ("链接", "怎么买", "求", "多少钱", "价格", "哪里", "清单")):
        return (
            f"宝子收到啦✨ 感谢关注《{note_title}》！相关清单和细节我都整理好放在笔记思路里了，"
            f"你也可以说说你的具体需求，我按你的情况帮你一对一参考呀～"
        )
    if any(k in clean_comment for k in ("有用", "好看", "收藏", "感谢", "赞", "学到了")):
        return (
            f"谢谢宝子的认可🥰 能帮到你太开心啦！后续还会继续更新《{note_title}》同系列干货，"
            f"有任何想看的方向随时在评论区点单～"
        )
    return (
        f"哈喽宝子～看到你提到「{clean_comment[:24]}」啦💡 "
        f"这边以【{persona}】给你补充一句：结合《{note_title}》里的步骤先小范围试一下最稳妥，"
        f"有细节疑问欢迎继续追问，看到都会回复哒✨"
    )


class XhsOpsSuitePlugin:
    """小红书笔记与私域运营套件核心实现。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self.started_at: float = time.time()
        self._enabled: bool = False
        self._notes: Deque[Dict[str, Any]] = deque(maxlen=_MAX_NOTES)
        self._comments: Deque[Dict[str, Any]] = deque(maxlen=_MAX_COMMENTS)
        self._drafts: Deque[Dict[str, Any]] = deque(maxlen=_MAX_DRAFTS)
        self._seen_capture_ids: Deque[str] = deque(maxlen=_MAX_SEEN_IDS)
        self._captured_notes_total: int = 0
        self._received_comments_total: int = 0
        self._generated_drafts_total: int = 0
        self._log("xhs.ops.suite 小红书笔记与私域运营套件初始化完成")

    # ---------------------------------------------------------------- 内部工具
    def _log(self, message: str, level: str = "info") -> None:
        log_fn = getattr(self.ctx, "log", None)
        if callable(log_fn):
            try:
                log_fn(message, level=level)
            except TypeError:
                log_fn(message)
            except Exception:
                pass

    def _cfg(self) -> Dict[str, Any]:
        merged = dict(_DEFAULT_CONFIG)
        mf_cfg = (getattr(self.ctx, "manifest", None) or {}).get("config")
        if isinstance(mf_cfg, dict):
            merged.update(mf_cfg)
        ctx_cfg = getattr(self.ctx, "config", None)
        if isinstance(ctx_cfg, dict):
            merged.update(ctx_cfg)
        merged["default_tone"] = str(merged.get("default_tone") or "种草真诚风").strip()
        merged["max_hashtags"] = max(1, min(15, _safe_int(merged.get("max_hashtags"), 6)))
        merged["auto_capture_log"] = bool(merged.get("auto_capture_log", True))
        return merged

    def _get_xhs_accounts(self) -> List[Dict[str, Any]]:
        fn = getattr(self.ctx, "read_platform_accounts", None)
        if callable(fn):
            try:
                rows = fn("xiaohongshu")
                return [r for r in (rows or []) if isinstance(r, dict)]
            except Exception:
                return []
        fallback = getattr(self.ctx, "read_accounts", None)
        if callable(fallback):
            try:
                rows = fallback() or []
                return [
                    r for r in rows
                    if isinstance(r, dict)
                    and str(r.get("platform") or "douyin").strip().lower() == "xiaohongshu"
                ]
            except Exception:
                return []
        return []

    def _store_note(self, data: Dict[str, Any], capture_id: str = "") -> Dict[str, Any]:
        if capture_id and capture_id in self._seen_capture_ids:
            for item in self._notes:
                if item.get("capture_id") == capture_id:
                    return item
        if capture_id:
            self._seen_capture_ids.append(capture_id)
        ts = data.get("ts")
        captured_at = str(data.get("captured_at") or _fmt_ts(float(ts) if isinstance(ts, (int, float)) else None))
        entry: Dict[str, Any] = {
            "note_id": str(data.get("note_id") or "").strip() or f"xhs_{int(time.time() * 1000)}",
            "title": str(data.get("title") or "未命名小红书笔记").strip(),
            "author": str(
                data.get("author")
                or data.get("author_name")
                or data.get("author_id")
                or "未知博主"
            ).strip(),
            "likes": max(0, _safe_int(data.get("likes"), 0)),
            "account_id": str(data.get("account_id") or "").strip(),
            "captured_at": captured_at,
        }
        if capture_id:
            entry["capture_id"] = capture_id
        self._notes.appendleft(entry)
        self._captured_notes_total += 1
        return entry

    # ---------------------------------------------------------------- 生命周期
    def on_load(self) -> None:
        self._log("on_load: xhs.ops.suite 已加载")

    def on_enable(self) -> None:
        self._enabled = True
        self.started_at = time.time()
        self._log("on_enable: 小红书笔记与私域运营套件已启用，开始监听小红书事件")

    def on_disable(self) -> None:
        self._enabled = False
        self._log("on_disable: 小红书笔记与私域运营套件已停用")

    def on_unload(self) -> None:
        self._enabled = False
        self._log("on_unload: 小红书笔记与私域运营套件已卸载")

    # ---------------------------------------------------------------- 事件处理
    def on_xhs_note_captured(self, ev: Any) -> None:
        data = _unwrap_event(ev)
        if not data:
            return
        capture_id = str(data.get("capture_id") or "").strip()
        if capture_id and capture_id in self._seen_capture_ids:
            return
        entry = self._store_note(data, capture_id=capture_id)
        if self._cfg().get("auto_capture_log", True):
            self._log(
                f"捕获小红书笔记: [{entry['note_id']}] {entry['title']} (博主: {entry['author']}, 赞: {entry['likes']})"
            )

    def on_xhs_comment_received(self, ev: Any) -> None:
        data = _unwrap_event(ev)
        if not data:
            return
        ts = data.get("ts")
        entry: Dict[str, Any] = {
            "note_id": str(data.get("note_id") or "").strip(),
            "comment_id": str(data.get("comment_id") or "").strip() or f"cmt_{int(time.time() * 1000)}",
            "content": str(data.get("content") or data.get("comment_text") or "").strip(),
            "author": str(data.get("author") or data.get("nickname") or data.get("user_id") or "小红书用户").strip(),
            "account_id": str(data.get("account_id") or "").strip(),
            "received_at": _fmt_ts(float(ts) if isinstance(ts, (int, float)) else None),
        }
        self._comments.appendleft(entry)
        self._received_comments_total += 1
        if self._cfg().get("auto_capture_log", True):
            self._log(
                f"收到小红书评论: 笔记 {entry['note_id'] or '-'} | {entry['author']}: {entry['content'][:60]}"
            )

    # ---------------------------------------------------------------- 声明式 UI 数据源
    def kpi_accounts(self) -> Dict[str, Any]:
        accts = self._get_xhs_accounts()
        count = len(accts)
        enabled_count = sum(1 for a in accts if a.get("enabled", True))
        hint = (
            f"当前租户已绑定 {count} 个小红书账号（可用 {enabled_count} 个）"
            if count > 0
            else "当前租户尚未绑定小红书账号，可在「账号矩阵」中添加小红书 Cookie"
        )
        return {
            "value": count,
            "label": "已绑定账号",
            "unit": "个",
            "hint": hint,
        }

    def kpi_captured_notes(self) -> Dict[str, Any]:
        return {
            "value": self._captured_notes_total,
            "label": "累计捕获笔记",
            "unit": "篇",
            "hint": f"环形缓冲 {len(self._notes)} 篇 | 已监听评论 {self._received_comments_total} 条",
        }

    def kpi_generated_drafts(self) -> Dict[str, Any]:
        cfg = self._cfg()
        return {
            "value": self._generated_drafts_total,
            "label": "文案 / 回复产出",
            "unit": "条",
            "hint": f"默认风格: {cfg['default_tone']} | 标签上限: {cfg['max_hashtags']} 个",
        }

    def xhs_settings_form(self) -> Dict[str, Any]:
        cfg = self._cfg()
        return {
            "default_tone": cfg["default_tone"],
            "max_hashtags": cfg["max_hashtags"],
            "auto_capture_log": cfg["auto_capture_log"],
        }

    def recent_notes_table(self) -> Dict[str, Any]:
        rows = [
            {
                "note_id": n["note_id"],
                "title": n["title"],
                "author": n["author"],
                "likes": n["likes"],
                "captured_at": n["captured_at"],
            }
            for n in list(self._notes)[:50]
        ]
        return {"rows": rows}

    def guide_markdown(self) -> Dict[str, Any]:
        return {
            "markdown": (
                "### 📕 小红书笔记与私域运营套件 (`xhs.ops.suite`)\n\n"
                "本套件仅在 **小红书 (xiaohongshu)** 平台作用域内运行，数据与账号读取严格按当前租户隔离：\n\n"
                "- **事件监听**：自动订阅 `xhs.note.captured`（笔记捕获）与 `xhs.comment.received`（评论区新评论），"
                "在有界内存缓冲中实时聚合并刷新看板。\n"
                "- **AI 爆文改写 (`generate_note_copy`)**：按指定主题、口吻与关键词生成小红书高点击标题、分段正文与 `#话题标签`，"
                "未配置大模型时自动启用内置运营模板兜底。\n"
                "- **评论区真诚回复 (`reply_comment`)**：结合笔记标题与人设口吻生成符合小红书社区氛围的私域互动回复。\n"
                "- **笔记录入与广播 (`record_note`)**：快速录入热点笔记并向事件总线广播 `xhs.note.captured`，驱动上下游联动。\n"
                "- **小红书创作与协议发布工作台**：前往左侧「小红书工作台」可直接使用内置的 **AI 选题库、图文版式与手机实时预览、XYS_ 协议扫码登录、发布通道探测与定时协议发布**。\n"
                "- **运行态诊断 (`status`)**：查询租户名下小红书托管账号数量、捕获统计与当前配置。"
            )
        }

    # ---------------------------------------------------------------- RPC 动作
    async def action_generate_note_copy(
        self,
        topic: str,
        style: str = "",
        keywords: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """生成小红书爆款标题 + 正文 + #话题标签（优先调用宿主 LLM，无 LLM 时优雅兜底）。"""
        topic_clean = str(topic or "").strip()
        if not topic_clean:
            return {"ok": False, "error": "笔记主题 topic 不能为空"}

        cfg = self._cfg()
        tone = str(style or "").strip() or cfg["default_tone"]
        max_tags = cfg["max_hashtags"]
        kw_list = _normalize_keywords(keywords)

        used_llm = False
        model_name = ""
        fallback_reason = ""
        titles: List[str] = []
        body = ""
        hashtags: List[str] = []

        call_llm = getattr(self.ctx, "call_llm", None)
        if callable(call_llm):
            kw_hint = "、".join(kw_list) if kw_list else "无额外指定关键词"
            messages = [
                {
                    "role": "system",
                    "content": (
                        "你是资深小红书内容运营专家，擅长撰写高点击率、真诚分享、易引发收藏评论的小红书笔记。"
                        "请严格只输出一个 JSON 对象，不要包含额外解释，字段为："
                        '{"titles":["标题1","标题2","标题3"],"body":"正文文本","hashtags":["#标签1","#标签2"]}'
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"笔记主题：{topic_clean}\n"
                        f"写作风格：{tone}\n"
                        f"核心关键词：{kw_hint}\n"
                        f"话题标签数量上限：{max_tags} 个（必须以 # 开头）。\n"
                        "请输出可直接发布的小红书爆款笔记 JSON。"
                    ),
                },
            ]
            try:
                resp = await call_llm(messages, temperature=0.7, max_tokens=900)
                raw_text, model_name = _extract_llm_text(resp)
                parsed = _parse_json_object(raw_text)
                if parsed:
                    raw_titles = parsed.get("titles")
                    if isinstance(raw_titles, list):
                        titles = [str(t).strip() for t in raw_titles if str(t or "").strip()][:3]
                    elif parsed.get("title"):
                        titles = [str(parsed["title"]).strip()]
                    body = str(parsed.get("body") or "").strip()
                    raw_tags = parsed.get("hashtags")
                    if isinstance(raw_tags, list):
                        hashtags = [
                            ("#" + str(t).strip().lstrip("#"))
                            for t in raw_tags
                            if str(t or "").strip().lstrip("#")
                        ][:max_tags]
                    if titles and body:
                        used_llm = True
                        if not hashtags:
                            hashtags = _build_hashtags(topic_clean, kw_list, max_tags)
                elif raw_text:
                    used_llm = True
                    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
                    titles = [lines[0][:60]] if lines else [f"✨ {topic_clean} 实用攻略"]
                    body = "\n".join(lines[1:]).strip() or raw_text
                    found_tags = re.findall(r"#[^\s#]{1,20}", raw_text)
                    hashtags = found_tags[:max_tags] if found_tags else _build_hashtags(topic_clean, kw_list, max_tags)
            except Exception as exc:
                fallback_reason = str(exc)

        if not used_llm:
            fb = _fallback_note_copy(topic_clean, tone, kw_list, max_tags)
            titles = fb["titles"]
            body = fb["body"]
            hashtags = fb["hashtags"]

        primary_title = titles[0]
        full_text = f"{primary_title}\n\n{body}\n\n{' '.join(hashtags)}"
        now = time.time()
        draft: Dict[str, Any] = {
            "kind": "note_copy",
            "topic": topic_clean,
            "style": tone,
            "title": primary_title,
            "titles": titles,
            "body": body,
            "hashtags": hashtags,
            "full_text": full_text,
            "used_llm": used_llm,
            "model": model_name,
            "created_at": _fmt_ts(now),
        }
        self._drafts.appendleft(draft)
        self._generated_drafts_total += 1

        out: Dict[str, Any] = {
            "ok": True,
            "platform": "xiaohongshu",
            "topic": topic_clean,
            "style": tone,
            "keywords": kw_list,
            "title": primary_title,
            "titles": titles,
            "body": body,
            "hashtags": hashtags,
            "full_text": full_text,
            "used_llm": used_llm,
            "fallback": not used_llm,
            "model": model_name,
            "created_at": draft["created_at"],
        }
        if fallback_reason and not used_llm:
            out["fallback_reason"] = fallback_reason
        return out

    async def action_reply_comment(
        self,
        note_title: str,
        comment_text: str,
        persona: str = "",
    ) -> Dict[str, Any]:
        """生成小红书社区真诚风评论回复（优先调用宿主 LLM，无 LLM 时自动兜底）。"""
        title_clean = str(note_title or "").strip()
        comment_clean = str(comment_text or "").strip()
        if not comment_clean:
            return {"ok": False, "error": "评论内容 comment_text 不能为空"}
        if not title_clean:
            title_clean = "小红书精选笔记"

        cfg = self._cfg()
        persona_clean = str(persona or "").strip() or cfg["default_tone"]
        used_llm = False
        model_name = ""
        fallback_reason = ""
        reply_text = ""

        call_llm = getattr(self.ctx, "call_llm", None)
        if callable(call_llm):
            messages = [
                {
                    "role": "system",
                    "content": (
                        f"你是小红书博主，回复口吻为「{persona_clean}」。"
                        "请写出一条自然、真诚、简短（40~100字）、有亲和力且合规的评论区回复，适当使用1~2个表情，不要生硬推销。"
                    ),
                },
                {
                    "role": "user",
                    "content": f"笔记标题：《{title_clean}》\n粉丝评论：{comment_clean}\n请直接输出回复正文。",
                },
            ]
            try:
                resp = await call_llm(messages, temperature=0.7, max_tokens=260)
                raw_text, model_name = _extract_llm_text(resp)
                if raw_text:
                    reply_text = raw_text
                    used_llm = True
            except Exception as exc:
                fallback_reason = str(exc)

        if not used_llm:
            reply_text = _fallback_comment_reply(title_clean, comment_clean, persona_clean)

        now = time.time()
        draft: Dict[str, Any] = {
            "kind": "comment_reply",
            "note_title": title_clean,
            "comment_text": comment_clean,
            "persona": persona_clean,
            "reply": reply_text,
            "used_llm": used_llm,
            "model": model_name,
            "created_at": _fmt_ts(now),
        }
        self._drafts.appendleft(draft)
        self._generated_drafts_total += 1

        out: Dict[str, Any] = {
            "ok": True,
            "platform": "xiaohongshu",
            "note_title": title_clean,
            "comment_text": comment_clean,
            "persona": persona_clean,
            "reply": reply_text,
            "used_llm": used_llm,
            "fallback": not used_llm,
            "model": model_name,
            "created_at": draft["created_at"],
        }
        if fallback_reason and not used_llm:
            out["fallback_reason"] = fallback_reason
        return out

    def action_record_note(
        self,
        note_id: str,
        title: str,
        author: str = "",
        likes: int = 0,
    ) -> Dict[str, Any]:
        """录入一条捕获的小红书笔记并向事件总线发布 xhs.note.captured。"""
        clean_id = str(note_id or "").strip()
        clean_title = str(title or "").strip()
        if not clean_id:
            return {"ok": False, "error": "笔记 ID (note_id) 不能为空"}
        if not clean_title:
            return {"ok": False, "error": "笔记标题 (title) 不能为空"}

        now = time.time()
        clean_author = str(author or "").strip() or "未知博主"
        clean_likes = max(0, _safe_int(likes, 0))
        capture_id = f"{clean_id}:{int(now * 1000000)}"
        payload: Dict[str, Any] = {
            "note_id": clean_id,
            "title": clean_title,
            "author": clean_author,
            "author_id": clean_author,
            "likes": clean_likes,
            "ts": now,
            "captured_at": _fmt_ts(now),
            "capture_id": capture_id,
        }
        entry = self._store_note(payload, capture_id=capture_id)

        emitted = False
        delivered = 0
        emit_fn = getattr(self.ctx, "emit_event", None)
        if callable(emit_fn):
            delivered = int(emit_fn("xhs.note.captured", payload) or 0)
            emitted = True

        if self._cfg().get("auto_capture_log", True):
            self._log(f"录入并广播小红书笔记: [{entry['note_id']}] {entry['title']}")

        return {
            "ok": True,
            "platform": "xiaohongshu",
            "emitted": emitted,
            "delivered": delivered,
            "note": {
                "note_id": entry["note_id"],
                "title": entry["title"],
                "author": entry["author"],
                "likes": entry["likes"],
                "captured_at": entry["captured_at"],
            },
            "captured_notes": self._captured_notes_total,
        }

    def action_status(self) -> Dict[str, Any]:
        """返回插件运行态摘要与当前租户小红书账号统计。"""
        accts = self._get_xhs_accounts()
        return {
            "ok": True,
            "plugin_id": "xhs.ops.suite",
            "platform": "xiaohongshu",
            "enabled": self._enabled,
            "started_at": self.started_at,
            "account_count": len(accts),
            "accounts": [
                {
                    "account_id": a.get("account_id"),
                    "label": a.get("label"),
                    "platform": a.get("platform") or "xiaohongshu",
                    "enabled": bool(a.get("enabled", True)),
                }
                for a in accts
            ],
            "captured_notes": self._captured_notes_total,
            "cached_notes": len(self._notes),
            "received_comments": self._received_comments_total,
            "generated_drafts": self._generated_drafts_total,
            "config": self._cfg(),
        }


Plugin = XhsOpsSuitePlugin


def create_plugin(ctx: Any) -> XhsOpsSuitePlugin:
    return XhsOpsSuitePlugin(ctx)
