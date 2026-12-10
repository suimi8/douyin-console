# -*- coding: utf-8 -*-
"""B站视频与直播运维套件 (bilibili.ops.suite)。

官方 B站平台专属插件：
- 监听 ``bilibili.video.captured``、``bilibili.live.danmaku`` 与 ``bilibili.comment.received`` 事件，
  使用有界环形缓冲聚合视频追踪流、直播弹幕命中与评论互动；
- 提供声明式 UI 面板数据源（账号规模 KPI、追踪视频 KPI、弹幕命中 KPI、配置表单、视频/亮点表格与使用说明）；
- 暴露 ``summarize_video``、``draft_pinned_comment``、``record_video``、``status`` 四个标准 RPC 动作，
  在宿主未配置 LLM 时自动优雅降级为高质量 B站 UP主运营模板。
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import json
import re
import time
from typing import Any, Deque, Dict, List, Optional, Tuple

_MAX_VIDEOS = 200
_MAX_DANMAKU = 500
_MAX_COMMENTS = 200
_MAX_HIGHLIGHTS = 100
_MAX_SEEN_IDS = 512

_DEFAULT_CONFIG: Dict[str, Any] = {
    "danmaku_keyword_filter": "",
    "summary_style": "结构化要点",
    "track_live_alerts": True,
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


def _parse_keywords(raw: str) -> List[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    parts = re.split(r"[,，|;\n]+", text)
    return [p.strip().lower() for p in parts if p.strip()]


def _extract_llm_text(resp: Any) -> Tuple[str, str]:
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


def _fallback_video_summary(
    title: str,
    desc: str,
    bvid: str,
    style: str,
) -> Dict[str, Any]:
    desc_clean = desc.strip()
    bv_label = bvid.strip() or "未指定BV号"
    desc_snippet = desc_clean[:120] if desc_clean else f"围绕《{title}》展开的核心拆解与实操演示"
    highlights = [
        f"核心主题：《{title}》（{bv_label}），以【{style}】视角快速提炼重点。",
        f"内容概览：{desc_snippet}。",
        "高能与留存建议：开场 15 秒给出结论预览，中段插入章节进度条与弹幕提问提高完播率。",
        "互动转化：结尾引导一键三连并在置顶评论补充资料索引或往期合集。",
    ]
    danmaku_prompts = [
        f"看到这里的同学弹幕扣个「{title[:8]}打卡」让我看见你！",
        "你最关心哪一个细节？直接打在弹幕上，下期优先展开讲～",
        "觉得这份整理省时间的话，长按点赞给个一键三连支持一下UP主吧！",
    ]
    summary_md = (
        f"### 📺 B站视频要点总结（{style}）\n\n"
        f"- **视频标题**：{title}\n"
        f"- **BV号**：`{bv_label}`\n\n"
        f"#### 核心要点\n"
        + "\n".join(f"- {item}" for item in highlights)
        + "\n\n#### 弹幕互动引导\n"
        + "\n".join(f"- {item}" for item in danmaku_prompts)
    )
    return {
        "summary": summary_md,
        "highlights": highlights,
        "danmaku_prompts": danmaku_prompts,
    }


def _fallback_pinned_comment(title: str, goal: str) -> Tuple[str, List[str]]:
    g = goal.strip() or "三连引导"
    if "资料" in g or "私域" in g or "领取" in g:
        primary = (
            f"📌 【UP主置顶】感谢大家收看《{title}》！视频中提到的工具清单与参考资料已整理完毕，"
            f"欢迎先一键三连支持一下，在评论区回复你的使用场景，我会持续补充更新～"
        )
    elif "合集" in g or "导流" in g or "系列" in g:
        primary = (
            f"📌 【UP主置顶】这期《{title}》属于系列专题，主页合集里还有完整前后篇可连看！"
            f"觉得有帮助别忘了点赞+投币+收藏三连走一波，催更直接评论区留言👇"
        )
    elif "互动" in g or "讨论" in g or "提问" in g:
        primary = (
            f"📌 【UP主置顶】关于《{title}》，大家在实际体验中还遇到过哪些坑？"
            f"欢迎在评论区聊聊你的看法，点赞最高的问题下期专门出视频拆解！顺手求个三连～"
        )
    else:
        primary = (
            f"📌 【UP主置顶】制作这期《{title}》爆肝整理了好久，如果对你有帮助，恳请长按点赞送个一键三连（点赞+投币+收藏）✨"
            f"大家在评论区留下的每一条建议我都会认真看，想看什么下期选题直接点单！"
        )
    alternatives = [
        primary,
        f"🔥 课代表集合！看完《{title}》记得三连收藏防走丢，目标【{g}】，评论区说说你最喜欢哪一段吧～",
        f"💡 《{title}》补充说明区：有任何疑问欢迎直接在本条置顶评论下盖楼追问，UP主在线答疑，感谢三连支持！",
    ]
    return primary, alternatives


class BilibiliOpsSuitePlugin:
    """B站视频与直播运维套件核心实现。"""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self.started_at: float = time.time()
        self._enabled: bool = False
        self._videos: Deque[Dict[str, Any]] = deque(maxlen=_MAX_VIDEOS)
        self._danmaku: Deque[Dict[str, Any]] = deque(maxlen=_MAX_DANMAKU)
        self._comments: Deque[Dict[str, Any]] = deque(maxlen=_MAX_COMMENTS)
        self._live_highlights: Deque[Dict[str, Any]] = deque(maxlen=_MAX_HIGHLIGHTS)
        self._seen_capture_ids: Deque[str] = deque(maxlen=_MAX_SEEN_IDS)
        self._tracked_videos_total: int = 0
        self._danmaku_hits_total: int = 0
        self._danmaku_received_total: int = 0
        self._received_comments_total: int = 0
        self._summaries_generated_total: int = 0
        self._log("bilibili.ops.suite B站视频与直播运维套件初始化完成")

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
        merged["danmaku_keyword_filter"] = str(merged.get("danmaku_keyword_filter") or "").strip()
        merged["summary_style"] = str(merged.get("summary_style") or "结构化要点").strip()
        merged["track_live_alerts"] = bool(merged.get("track_live_alerts", True))
        return merged

    def _get_bilibili_accounts(self) -> List[Dict[str, Any]]:
        fn = getattr(self.ctx, "read_platform_accounts", None)
        if callable(fn):
            try:
                rows = fn("bilibili")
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
                    and str(r.get("platform") or "douyin").strip().lower() == "bilibili"
                ]
            except Exception:
                return []
        return []

    def _store_video(self, data: Dict[str, Any], capture_id: str = "") -> Dict[str, Any]:
        if capture_id and capture_id in self._seen_capture_ids:
            for item in self._videos:
                if item.get("capture_id") == capture_id:
                    return item
        if capture_id:
            self._seen_capture_ids.append(capture_id)
        ts = data.get("ts")
        captured_at = str(data.get("captured_at") or _fmt_ts(float(ts) if isinstance(ts, (int, float)) else None))
        bvid = str(data.get("bvid") or data.get("aid") or "").strip() or f"BV{int(time.time())}"
        entry: Dict[str, Any] = {
            "bvid": bvid,
            "title": str(data.get("title") or "未命名B站视频").strip(),
            "up_name": str(
                data.get("up_name")
                or data.get("author")
                or data.get("uname")
                or "未知UP主"
            ).strip(),
            "views": max(0, _safe_int(data.get("views"), 0)),
            "account_id": str(data.get("account_id") or "").strip(),
            "captured_at": captured_at,
        }
        if capture_id:
            entry["capture_id"] = capture_id
        self._videos.appendleft(entry)
        self._tracked_videos_total += 1
        return entry

    # ---------------------------------------------------------------- 生命周期
    def on_load(self) -> None:
        self._log("on_load: bilibili.ops.suite 已加载")

    def on_enable(self) -> None:
        self._enabled = True
        self.started_at = time.time()
        self._log("on_enable: B站视频与直播运维套件已启用，开始监听 B站事件")

    def on_disable(self) -> None:
        self._enabled = False
        self._log("on_disable: B站视频与直播运维套件已停用")

    def on_unload(self) -> None:
        self._enabled = False
        self._log("on_unload: B站视频与直播运维套件已卸载")

    # ---------------------------------------------------------------- 事件处理
    def on_bilibili_video_captured(self, ev: Any) -> None:
        data = _unwrap_event(ev)
        if not data:
            return
        capture_id = str(data.get("capture_id") or "").strip()
        if capture_id and capture_id in self._seen_capture_ids:
            return
        entry = self._store_video(data, capture_id=capture_id)
        self._log(
            f"捕获B站视频: [{entry['bvid']}] {entry['title']} (UP主: {entry['up_name']}, 播放: {entry['views']})"
        )

    def on_bilibili_live_danmaku(self, ev: Any) -> None:
        data = _unwrap_event(ev)
        if not data:
            return
        cfg = self._cfg()
        content = str(data.get("content") or data.get("msg") or "").strip()
        room_id = str(data.get("room_id") or "").strip() or "未知房间"
        uid = str(data.get("uid") or "").strip()
        sender = str(data.get("uname") or data.get("nickname") or uid or "B站观众").strip()
        ts = data.get("ts")
        captured_at = _fmt_ts(float(ts) if isinstance(ts, (int, float)) else None)

        self._danmaku_received_total += 1
        keywords = _parse_keywords(cfg.get("danmaku_keyword_filter", ""))
        matched = True if not keywords else any(k in content.lower() for k in keywords)
        if not matched:
            return

        item: Dict[str, Any] = {
            "room_id": room_id,
            "uid": uid,
            "sender": sender,
            "content": content,
            "account_id": str(data.get("account_id") or "").strip(),
            "captured_at": captured_at,
        }
        self._danmaku.appendleft(item)
        self._danmaku_hits_total += 1

        if cfg.get("track_live_alerts", True):
            self._live_highlights.appendleft(
                {
                    "bvid": f"LIVE:{room_id}",
                    "title": f"[弹幕] {content[:80]}" if content else "[直播弹幕]",
                    "up_name": sender,
                    "views": self._danmaku_hits_total,
                    "captured_at": captured_at,
                }
            )
            self._log(f"命中B站直播弹幕 (房间 {room_id}) {sender}: {content[:60]}")

    def on_bilibili_comment_received(self, ev: Any) -> None:
        data = _unwrap_event(ev)
        if not data:
            return
        ts = data.get("ts")
        entry: Dict[str, Any] = {
            "oid": str(data.get("oid") or "").strip(),
            "rpid": str(data.get("rpid") or "").strip() or f"rp_{int(time.time() * 1000)}",
            "content": str(data.get("content") or "").strip(),
            "author": str(data.get("uname") or data.get("author") or "B站用户").strip(),
            "account_id": str(data.get("account_id") or "").strip(),
            "received_at": _fmt_ts(float(ts) if isinstance(ts, (int, float)) else None),
        }
        self._comments.appendleft(entry)
        self._received_comments_total += 1
        self._log(f"收到B站评论: oid={entry['oid'] or '-'} | {entry['author']}: {entry['content'][:60]}")

    # ---------------------------------------------------------------- 声明式 UI 数据源
    def kpi_accounts(self) -> Dict[str, Any]:
        accts = self._get_bilibili_accounts()
        count = len(accts)
        enabled_count = sum(1 for a in accts if a.get("enabled", True))
        hint = (
            f"当前租户已绑定 {count} 个 B站账号（可用 {enabled_count} 个）"
            if count > 0
            else "当前租户尚未绑定 B站账号，可在「账号矩阵」中添加 SESSDATA / bili_jct"
        )
        return {
            "value": count,
            "label": "已绑定账号",
            "unit": "个",
            "hint": hint,
        }

    def kpi_tracked_videos(self) -> Dict[str, Any]:
        return {
            "value": self._tracked_videos_total,
            "label": "累计追踪视频",
            "unit": "条",
            "hint": f"视频缓存 {len(self._videos)} 条 | 已生成 AI 总结 {self._summaries_generated_total} 份",
        }

    def kpi_danmaku_hits(self) -> Dict[str, Any]:
        kw = self._cfg().get("danmaku_keyword_filter") or "全部弹幕"
        return {
            "value": self._danmaku_hits_total,
            "label": "捕获直播弹幕",
            "unit": "条",
            "hint": f"过滤规则: {kw} | 评论监听 {self._received_comments_total} 条",
        }

    def bili_settings_form(self) -> Dict[str, Any]:
        cfg = self._cfg()
        return {
            "danmaku_keyword_filter": cfg["danmaku_keyword_filter"],
            "summary_style": cfg["summary_style"],
            "track_live_alerts": cfg["track_live_alerts"],
        }

    def recent_videos_table(self) -> Dict[str, Any]:
        rows: List[Dict[str, Any]] = [
            {
                "bvid": v["bvid"],
                "title": v["title"],
                "up_name": v["up_name"],
                "views": v["views"],
                "captured_at": v["captured_at"],
            }
            for v in list(self._videos)[:35]
        ]
        remaining = max(0, 50 - len(rows))
        if remaining > 0 and self._live_highlights:
            rows.extend(list(self._live_highlights)[:remaining])
        return {"rows": rows}

    def guide_markdown(self) -> Dict[str, Any]:
        return {
            "markdown": (
                "### 📺 B站视频与直播运维套件 (`bilibili.ops.suite`)\n\n"
                "本套件仅在 **B站 (bilibili)** 平台作用域内运行，数据与账号读取严格按当前租户隔离：\n\n"
                "- **实时事件监控**：订阅 `bilibili.video.captured`（BV 视频采集）、`bilibili.live.danmaku`（直播弹幕流）"
                "与 `bilibili.comment.received`（评论区新回复），支持关键词过滤与亮点回放。\n"
                "- **AI 视频总结 (`summarize_video`)**：基于标题、简介与 BV 号生成结构化视频要点与弹幕互动引导，"
                "未配置大模型时自动启用内置模板兜底。\n"
                "- **置顶评论/三连文案 (`draft_pinned_comment`)**：面向「三连引导 / 评论互动 / 合集导流 / 资料领取」等目标一键起草 UP主置顶文案。\n"
                "- **视频录入与广播 (`record_video`)**：录入追踪 BV 视频并发布 `bilibili.video.captured` 事件。\n"
                "- **运维状态 (`status`)**：查看当前租户 B站账号数量、追踪视频数、弹幕命中数与配置项。"
            )
        }

    # ---------------------------------------------------------------- RPC 动作
    async def action_summarize_video(
        self,
        title: str,
        desc: str = "",
        bvid: str = "",
    ) -> Dict[str, Any]:
        """生成结构化 B站视频要点总结 + 弹幕互动引导（优先调用宿主 LLM，无 LLM 时优雅兜底）。"""
        title_clean = str(title or "").strip()
        if not title_clean:
            return {"ok": False, "error": "视频标题 title 不能为空"}
        desc_clean = str(desc or "").strip()
        bvid_clean = str(bvid or "").strip()
        style = self._cfg()["summary_style"]

        used_llm = False
        model_name = ""
        fallback_reason = ""
        summary_md = ""
        highlights: List[str] = []
        danmaku_prompts: List[str] = []

        call_llm = getattr(self.ctx, "call_llm", None)
        if callable(call_llm):
            messages = [
                {
                    "role": "system",
                    "content": (
                        "你是资深 B站 UP主运营策划与内容分析师，擅长输出结构化视频要点总结和自然有趣、能拉升互动率的弹幕引导语。"
                        "请严格只输出一个 JSON 对象，字段为："
                        '{"summary":"Markdown 总结","highlights":["要点1","要点2","要点3"],"danmaku_prompts":["弹幕引导1","弹幕引导2"]}'
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"视频标题：{title_clean}\n"
                        f"BV号：{bvid_clean or '未提供'}\n"
                        f"视频简介：{desc_clean or '无补充简介'}\n"
                        f"总结风格：{style}\n"
                        "请输出结构化视频总结与弹幕互动引导 JSON。"
                    ),
                },
            ]
            try:
                resp = await call_llm(messages, temperature=0.6, max_tokens=900)
                raw_text, model_name = _extract_llm_text(resp)
                parsed = _parse_json_object(raw_text)
                if parsed:
                    summary_md = str(parsed.get("summary") or "").strip()
                    raw_hl = parsed.get("highlights")
                    if isinstance(raw_hl, list):
                        highlights = [str(x).strip() for x in raw_hl if str(x or "").strip()][:6]
                    raw_dm = parsed.get("danmaku_prompts")
                    if isinstance(raw_dm, list):
                        danmaku_prompts = [str(x).strip() for x in raw_dm if str(x or "").strip()][:5]
                    if summary_md or highlights:
                        used_llm = True
                        if not summary_md:
                            summary_md = "\n".join(f"- {h}" for h in highlights)
                        if not highlights:
                            highlights = [ln.strip("-• ") for ln in summary_md.splitlines() if ln.strip()][:4]
                        if not danmaku_prompts:
                            danmaku_prompts = [f"看完《{title_clean}》欢迎弹幕打出你的想法并一键三连支持！"]
                elif raw_text:
                    used_llm = True
                    summary_md = raw_text
                    highlights = [ln.strip("-• ") for ln in raw_text.splitlines() if ln.strip()][:4]
                    danmaku_prompts = [f"看完《{title_clean}》欢迎弹幕互动并给UP主一个一键三连！"]
            except Exception as exc:
                fallback_reason = str(exc)

        if not used_llm:
            fb = _fallback_video_summary(title_clean, desc_clean, bvid_clean, style)
            summary_md = fb["summary"]
            highlights = fb["highlights"]
            danmaku_prompts = fb["danmaku_prompts"]

        self._summaries_generated_total += 1
        out: Dict[str, Any] = {
            "ok": True,
            "platform": "bilibili",
            "bvid": bvid_clean,
            "title": title_clean,
            "style": style,
            "summary": summary_md,
            "highlights": highlights,
            "danmaku_prompts": danmaku_prompts,
            "used_llm": used_llm,
            "fallback": not used_llm,
            "model": model_name,
            "created_at": _fmt_ts(),
        }
        if fallback_reason and not used_llm:
            out["fallback_reason"] = fallback_reason
        return out

    async def action_draft_pinned_comment(
        self,
        title: str,
        goal: str = "三连引导",
    ) -> Dict[str, Any]:
        """起草 B站 UP主置顶评论 / 一键三连互动文案。"""
        title_clean = str(title or "").strip()
        if not title_clean:
            return {"ok": False, "error": "视频标题 title 不能为空"}
        goal_clean = str(goal or "").strip() or "三连引导"

        used_llm = False
        model_name = ""
        fallback_reason = ""
        pinned_comment = ""
        alternatives: List[str] = []

        call_llm = getattr(self.ctx, "call_llm", None)
        if callable(call_llm):
            messages = [
                {
                    "role": "system",
                    "content": (
                        "你是资深 B站 UP主运营助手，擅长撰写符合 B站社区语境、亲切真诚、转化率高的置顶评论与一键三连引导文案。"
                        "请输出简明自然的中文置顶评论（60~140字），可直接复制置顶。"
                    ),
                },
                {
                    "role": "user",
                    "content": f"视频标题：《{title_clean}》\n运营目标：{goal_clean}\n请直接输出一条最佳置顶评论。",
                },
            ]
            try:
                resp = await call_llm(messages, temperature=0.7, max_tokens=300)
                raw_text, model_name = _extract_llm_text(resp)
                if raw_text:
                    pinned_comment = raw_text
                    alternatives = [raw_text]
                    used_llm = True
            except Exception as exc:
                fallback_reason = str(exc)

        if not used_llm:
            pinned_comment, alternatives = _fallback_pinned_comment(title_clean, goal_clean)

        out: Dict[str, Any] = {
            "ok": True,
            "platform": "bilibili",
            "title": title_clean,
            "goal": goal_clean,
            "pinned_comment": pinned_comment,
            "alternatives": alternatives,
            "used_llm": used_llm,
            "fallback": not used_llm,
            "model": model_name,
            "created_at": _fmt_ts(),
        }
        if fallback_reason and not used_llm:
            out["fallback_reason"] = fallback_reason
        return out

    def action_record_video(
        self,
        bvid: str,
        title: str,
        up_name: str = "",
        views: int = 0,
    ) -> Dict[str, Any]:
        """录入一条追踪的 B站视频并向事件总线发布 bilibili.video.captured。"""
        clean_bvid = str(bvid or "").strip()
        clean_title = str(title or "").strip()
        if not clean_bvid:
            return {"ok": False, "error": "视频 BV号 (bvid) 不能为空"}
        if not clean_title:
            return {"ok": False, "error": "视频标题 (title) 不能为空"}

        now = time.time()
        clean_up = str(up_name or "").strip() or "未知UP主"
        clean_views = max(0, _safe_int(views, 0))
        capture_id = f"{clean_bvid}:{int(now * 1000000)}"
        payload: Dict[str, Any] = {
            "bvid": clean_bvid,
            "aid": clean_bvid,
            "title": clean_title,
            "up_name": clean_up,
            "author": clean_up,
            "views": clean_views,
            "ts": now,
            "captured_at": _fmt_ts(now),
            "capture_id": capture_id,
        }
        entry = self._store_video(payload, capture_id=capture_id)

        emitted = False
        delivered = 0
        emit_fn = getattr(self.ctx, "emit_event", None)
        if callable(emit_fn):
            delivered = int(emit_fn("bilibili.video.captured", payload) or 0)
            emitted = True

        self._log(f"录入并广播B站视频: [{entry['bvid']}] {entry['title']}")

        return {
            "ok": True,
            "platform": "bilibili",
            "emitted": emitted,
            "delivered": delivered,
            "video": {
                "bvid": entry["bvid"],
                "title": entry["title"],
                "up_name": entry["up_name"],
                "views": entry["views"],
                "captured_at": entry["captured_at"],
            },
            "tracked_videos": self._tracked_videos_total,
        }

    def action_status(self) -> Dict[str, Any]:
        """返回插件运行态摘要与当前租户 B站账号统计。"""
        accts = self._get_bilibili_accounts()
        return {
            "ok": True,
            "plugin_id": "bilibili.ops.suite",
            "platform": "bilibili",
            "enabled": self._enabled,
            "started_at": self.started_at,
            "account_count": len(accts),
            "accounts": [
                {
                    "account_id": a.get("account_id"),
                    "label": a.get("label"),
                    "platform": a.get("platform") or "bilibili",
                    "enabled": bool(a.get("enabled", True)),
                }
                for a in accts
            ],
            "tracked_videos": self._tracked_videos_total,
            "cached_videos": len(self._videos),
            "danmaku_hits": self._danmaku_hits_total,
            "danmaku_received": self._danmaku_received_total,
            "received_comments": self._received_comments_total,
            "summaries_generated": self._summaries_generated_total,
            "config": self._cfg(),
        }


Plugin = BilibiliOpsSuitePlugin


def create_plugin(ctx: Any) -> BilibiliOpsSuitePlugin:
    return BilibiliOpsSuitePlugin(ctx)
