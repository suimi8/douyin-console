# -*- coding: utf-8 -*-
"""AI 反代统一历史任务与详细执行过程追踪器（覆盖 Unified / Claude / Mistral / DeepSeek / Muse）。

核心能力：
- 持久化记录所有反代通道的每一次调用任务（对话、Responses、Messages、生图、生视频、联网搜索/抓取、Muse 一键创作）；
- 完整保存按时间排序的执行过程步骤（`steps`），含阶段名、状态、耗时与结构化明细；
- 支持异步长任务（如 Muse 文生图 / 文生视频）按 `upstream_task_id` 持续追加轮询进度与最终产物/报错；
- 严格多租户隔离：普通用户仅能查询、查看与删除自己的历史任务；系统管理员可查看全站或按通道筛选；
- 自动脱敏敏感凭据字段并截断超长 base64，防止密钥泄露与数据库膨胀。
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any, Dict, List, Optional

from . import store as store_mod

_log = logging.getLogger("console.proxy_tasks")

_SENSITIVE_KEYS = {
    "authorization",
    "api_key",
    "apikey",
    "cookie",
    "cookies",
    "sessionkey",
    "session_key",
    "token",
    "access_token",
    "refresh_token",
    "secret",
    "password",
    "x-api-key",
    "x-console-token",
}

_MAX_STR_LEN = 12000
_MAX_PAYLOAD_CHARS = 48000
_MAX_STEPS = 60


def _sanitize_value(val: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "<nested>"
    if val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, str):
        if len(val) > 600 and (val.startswith("data:image/") or val.startswith("data:video/") or ";base64," in val[:80]):
            return f"{val[:80]}…[base64 omitted, len={len(val)}]"
        if len(val) > _MAX_STR_LEN:
            return val[:_MAX_STR_LEN] + f"…[truncated, total={len(val)}]"
        return val
    if isinstance(val, list):
        out = [_sanitize_value(item, depth + 1) for item in val[:40]]
        if len(val) > 40:
            out.append(f"…[{len(val) - 40} more items]")
        return out
    if isinstance(val, dict):
        out_d: Dict[str, Any] = {}
        for idx, (k, v) in enumerate(val.items()):
            if idx >= 50:
                out_d["_truncated_keys"] = len(val) - 50
                break
            ks = str(k)
            if ks.lower() in _SENSITIVE_KEYS:
                out_d[ks] = "***REDACTED***"
            else:
                out_d[ks] = _sanitize_value(v, depth + 1)
        return out_d
    return str(val)[:500]


def _dump_json_capped(obj: Any) -> str:
    try:
        sanitized = _sanitize_value(obj)
        s = json.dumps(sanitized, ensure_ascii=False)
        if len(s) > _MAX_PAYLOAD_CHARS:
            return json.dumps(
                {
                    "_truncated": True,
                    "preview": s[: _MAX_PAYLOAD_CHARS - 200],
                    "original_len": len(s),
                },
                ensure_ascii=False,
            )
        return s
    except Exception:
        return "{}"


def _loads_safe(raw: Any, default: Any) -> Any:
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def extract_prompt_summary(body: Any, fallback: str = "") -> str:
    """从各类反代请求体中提炼人类可读的任务标题（≤100字）。"""
    if isinstance(body, dict):
        for key in ("prompt", "topic", "query", "q", "url", "input"):
            v = body.get(key)
            if isinstance(v, str) and v.strip():
                return " ".join(v.strip().split())[:100]
            if key == "input" and isinstance(v, list):
                for item in reversed(v):
                    if isinstance(item, dict):
                        c = item.get("content")
                        if isinstance(c, str) and c.strip():
                            return " ".join(c.strip().split())[:100]
        msgs = body.get("messages")
        if isinstance(msgs, list) and msgs:
            for m in reversed(msgs):
                if not isinstance(m, dict):
                    continue
                if m.get("role") == "user" or len(msgs) == 1:
                    c = m.get("content")
                    if isinstance(c, str) and c.strip():
                        return " ".join(c.strip().split())[:100]
                    if isinstance(c, list):
                        parts = []
                        for p in c:
                            if isinstance(p, dict) and isinstance(p.get("text"), str):
                                parts.append(p["text"].strip())
                        joined = " ".join(parts).strip()
                        if joined:
                            return " ".join(joined.split())[:100]
    return (fallback or "AI 反代任务")[:100]


def extract_response_preview(content: bytes, headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """从上游响应字节中提取结构化结果（文本、推理、媒体、usage、错误）。"""
    if not content:
        return {}
    text = content.decode("utf-8", errors="replace").strip()
    if not text:
        return {}
    try:
        obj = json.loads(text)
    except Exception:
        return {"raw_text": text[:6000]}
    if not isinstance(obj, dict):
        return {"data": _sanitize_value(obj)}
    out: Dict[str, Any] = {}
    # OpenAI chat / completion
    choices = obj.get("choices")
    if isinstance(choices, list) and choices:
        c0 = choices[0] if isinstance(choices[0], dict) else {}
        msg = c0.get("message") if isinstance(c0.get("message"), dict) else {}
        if msg.get("content"):
            out["text"] = str(msg["content"])[:12000]
        if msg.get("reasoning_content"):
            out["reasoning"] = str(msg["reasoning_content"])[:8000]
        if c0.get("finish_reason"):
            out["finish_reason"] = c0["finish_reason"]
    # Anthropic messages
    if isinstance(obj.get("content"), list):
        texts = []
        for blk in obj["content"]:
            if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
                texts.append(str(blk["text"]))
        if texts and "text" not in out:
            out["text"] = "\n".join(texts)[:12000]
    # OpenAI Responses API
    if isinstance(obj.get("output_text"), str) and "text" not in out:
        out["text"] = obj["output_text"][:12000]
    # Muse / OpenAI images & videos
    if isinstance(obj.get("data"), list):
        urls = []
        for item in obj["data"][:12]:
            if isinstance(item, dict):
                if item.get("url"):
                    urls.append(str(item["url"]))
                elif item.get("revised_prompt"):
                    out["revised_prompt"] = str(item["revised_prompt"])[:1000]
        if urls:
            out["media_urls"] = urls
    if obj.get("url") and isinstance(obj.get("url"), str):
        out["media_urls"] = [obj["url"]]
    if obj.get("task_id"):
        out["upstream_task_id"] = str(obj["task_id"])
    if obj.get("id") and "upstream_task_id" not in out and obj.get("status") in ("queued", "running", "in_progress", "pending", "completed", "failed"):
        out["upstream_task_id"] = str(obj["id"])
    if obj.get("status") is not None:
        out["upstream_status"] = obj["status"]
    if obj.get("progress") is not None:
        out["progress"] = obj["progress"]
    if isinstance(obj.get("usage"), dict):
        out["usage"] = obj["usage"]
    if isinstance(obj.get("results"), list):
        out["results_count"] = len(obj["results"])
        out["results"] = _sanitize_value(obj["results"][:10])
    if obj.get("error"):
        out["error"] = _sanitize_value(obj["error"])
    if not out:
        out["raw"] = _sanitize_value(obj)
    return out


async def start_task(
    *,
    owner_id: str,
    username: str = "",
    provider: str,
    task_type: str,
    endpoint: str,
    model: str = "",
    title: str = "",
    request_payload: Any = None,
    upstream_task_id: str = "",
    initial_step: str = "收到任务请求，准备路由至上游反代",
    initial_detail: Any = None,
) -> str:
    """创建一条新的反代历史任务记录，返回 task_id。"""
    tid = "pt_" + uuid.uuid4().hex[:14]
    now = time.time()
    step0: Dict[str, Any] = {
        "ts": now,
        "stage": "received",
        "status": "info",
        "message": initial_step,
    }
    if initial_detail is not None:
        step0["detail"] = _sanitize_value(initial_detail)
    try:
        st = store_mod.get_store()
        await st.execute_write(
            "INSERT INTO ai_proxy_tasks("
            "task_id, owner_id, username, provider, task_type, endpoint, model, title, "
            "status, http_status, duration_ms, upstream_task_id, request_payload, "
            "response_payload, error_detail, steps_json, created_at, updated_at"
            ") VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tid,
                str(owner_id or "guest")[:64],
                str(username or "")[:64],
                str(provider or "unified")[:32],
                str(task_type or "chat")[:32],
                str(endpoint or "")[:120],
                str(model or "")[:120],
                str(title or "AI 反代任务")[:160],
                "running",
                0,
                0,
                str(upstream_task_id or "")[:128],
                _dump_json_capped(request_payload if request_payload is not None else {}),
                "{}",
                "",
                json.dumps([step0], ensure_ascii=False),
                now,
                now,
            ),
        )
    except Exception as exc:
        _log.debug("[proxy_tasks] start_task failed: %s", exc)
    return tid


async def append_step(
    task_id: str,
    stage: str,
    message: str,
    *,
    status: str = "info",
    detail: Any = None,
    model: Optional[str] = None,
    upstream_task_id: Optional[str] = None,
) -> None:
    """向指定任务追加一个详细过程步骤。"""
    if not task_id:
        return
    try:
        st = store_mod.get_store()
        row = st.query_one(
            "SELECT steps_json, created_at, model, upstream_task_id FROM ai_proxy_tasks WHERE task_id=?",
            (task_id,),
        )
        if not row:
            return
        steps = _loads_safe(row.get("steps_json"), [])
        if not isinstance(steps, list):
            steps = []
        now = time.time()
        created = float(row.get("created_at") or now)
        ev: Dict[str, Any] = {
            "ts": now,
            "elapsed_ms": max(0, int((now - created) * 1000)),
            "stage": str(stage or "step")[:32],
            "status": str(status or "info")[:16],
            "message": str(message or "")[:500],
        }
        if detail is not None:
            ev["detail"] = _sanitize_value(detail)
        # 避免连续重复的相同进度步骤刷屏
        if steps and steps[-1].get("stage") == ev["stage"] and steps[-1].get("message") == ev["message"]:
            steps[-1] = ev
        else:
            steps.append(ev)
        if len(steps) > _MAX_STEPS:
            steps = steps[-_MAX_STEPS:]
        eff_model = str(model) if model else str(row.get("model") or "")
        eff_up = str(upstream_task_id) if upstream_task_id else str(row.get("upstream_task_id") or "")
        await st.execute_write(
            "UPDATE ai_proxy_tasks SET steps_json=?, model=?, upstream_task_id=?, updated_at=? WHERE task_id=?",
            (json.dumps(steps, ensure_ascii=False), eff_model[:120], eff_up[:128], now, task_id),
        )
    except Exception as exc:
        _log.debug("[proxy_tasks] append_step failed: %s", exc)


async def finish_task(
    task_id: str,
    *,
    status: str = "completed",
    http_status: int = 200,
    response_payload: Any = None,
    error_detail: str = "",
    upstream_task_id: str = "",
    step_stage: str = "",
    step_message: str = "",
    step_detail: Any = None,
) -> None:
    """更新任务终态（或保留 running 用于异步任务）并写入结束步骤。"""
    if not task_id:
        return
    try:
        st = store_mod.get_store()
        row = st.query_one(
            "SELECT steps_json, created_at, upstream_task_id, response_payload FROM ai_proxy_tasks WHERE task_id=?",
            (task_id,),
        )
        if not row:
            return
        now = time.time()
        created = float(row.get("created_at") or now)
        dur_ms = max(0, int((now - created) * 1000))
        steps = _loads_safe(row.get("steps_json"), [])
        if not isinstance(steps, list):
            steps = []
        eff_status = status if status in ("running", "completed", "failed") else ("completed" if http_status < 400 else "failed")
        ev_msg = step_message or (
            f"任务完成（HTTP {http_status}，耗时 {dur_ms}ms）"
            if eff_status == "completed"
            else f"任务已提交异步渲染（HTTP {http_status}）"
            if eff_status == "running"
            else f"任务失败（HTTP {http_status}）：{(error_detail or '未知错误')[:240]}"
        )
        ev: Dict[str, Any] = {
            "ts": now,
            "elapsed_ms": dur_ms,
            "stage": step_stage or ("done" if eff_status == "completed" else "async_queued" if eff_status == "running" else "error"),
            "status": "ok" if eff_status == "completed" else "info" if eff_status == "running" else "error",
            "message": ev_msg[:500],
        }
        if step_detail is not None:
            ev["detail"] = _sanitize_value(step_detail)
        steps.append(ev)
        if len(steps) > _MAX_STEPS:
            steps = steps[-_MAX_STEPS:]

        eff_up = str(upstream_task_id or row.get("upstream_task_id") or "")[:128]
        resp_json = _dump_json_capped(response_payload) if response_payload is not None else str(row.get("response_payload") or "{}")
        await st.execute_write(
            "UPDATE ai_proxy_tasks SET status=?, http_status=?, duration_ms=?, upstream_task_id=?, "
            "response_payload=?, error_detail=?, steps_json=?, updated_at=? WHERE task_id=?",
            (
                eff_status,
                int(http_status or 0),
                dur_ms,
                eff_up,
                resp_json,
                str(error_detail or "")[:4000],
                json.dumps(steps, ensure_ascii=False),
                now,
                task_id,
            ),
        )
    except Exception as exc:
        _log.debug("[proxy_tasks] finish_task failed: %s", exc)


async def update_upstream_task(
    upstream_task_id: str,
    owner_id: str,
    *,
    upstream_status: str,
    progress: Optional[int] = None,
    response_payload: Any = None,
    error_detail: str = "",
    step_message: str = "",
    step_detail: Any = None,
) -> None:
    """当轮询 Muse 异步生图/生视频任务时，按 upstream_task_id 同步更新历史任务进度与终态。"""
    up_id = str(upstream_task_id or "").strip()
    if not up_id:
        return
    try:
        st = store_mod.get_store()
        row = st.query_one(
            "SELECT task_id, status FROM ai_proxy_tasks WHERE upstream_task_id=? AND owner_id=? ORDER BY created_at DESC LIMIT 1",
            (up_id, str(owner_id or "")),
        )
        if not row:
            return
        tid = str(row["task_id"])
        us = str(upstream_status or "").lower()
        if us in ("completed", "succeeded", "done"):
            if row.get("status") == "completed":
                return
            await finish_task(
                tid,
                status="completed",
                http_status=200,
                response_payload=response_payload,
                step_stage="completed",
                step_message=step_message or "异步任务渲染完成，产物已就绪",
                step_detail=step_detail,
            )
        elif us in ("failed", "error", "cancelled", "interrupted"):
            if row.get("status") == "failed":
                return
            await finish_task(
                tid,
                status="failed",
                http_status=502,
                response_payload=response_payload,
                error_detail=error_detail or f"上游异步任务状态：{us}",
                step_stage="failed",
                step_message=step_message or f"异步任务失败：{(error_detail or us)[:240]}",
                step_detail=step_detail,
            )
        else:
            pct = f" ({progress}%)" if isinstance(progress, (int, float)) else ""
            await append_step(
                tid,
                "polling",
                step_message or f"上游异步处理中：{us or 'running'}{pct}",
                status="info",
                detail=step_detail,
            )
    except Exception as exc:
        _log.debug("[proxy_tasks] update_upstream_task failed: %s", exc)


def _row_to_summary(row: Dict[str, Any]) -> Dict[str, Any]:
    steps = _loads_safe(row.get("steps_json"), [])
    if not isinstance(steps, list):
        steps = []
    last_step = steps[-1] if steps else None
    return {
        "task_id": row.get("task_id", ""),
        "owner_id": row.get("owner_id", ""),
        "username": row.get("username", ""),
        "provider": row.get("provider", ""),
        "task_type": row.get("task_type", ""),
        "endpoint": row.get("endpoint", ""),
        "model": row.get("model", ""),
        "title": row.get("title", ""),
        "status": row.get("status", ""),
        "http_status": int(row.get("http_status") or 0),
        "duration_ms": int(row.get("duration_ms") or 0),
        "upstream_task_id": row.get("upstream_task_id", ""),
        "error_detail": str(row.get("error_detail") or "")[:300],
        "step_count": len(steps),
        "last_step": last_step,
        "created_at": float(row.get("created_at") or 0),
        "updated_at": float(row.get("updated_at") or 0),
    }


def list_tasks(
    owner_id: str,
    is_admin: bool,
    *,
    provider: str = "",
    status: str = "",
    task_type: str = "",
    q: str = "",
    scope: str = "",
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """分页列出历史任务（普通用户仅看自己；管理员默认看全站，可按 scope=mine 看自己）。"""
    st = store_mod.get_store()
    where: List[str] = []
    params: List[Any] = []

    if not is_admin or scope == "mine":
        where.append("owner_id = ?")
        params.append(str(owner_id or ""))
    prov = (provider or "").strip().lower()
    if prov and prov != "all":
        where.append("provider = ?")
        params.append(prov)
    stt = (status or "").strip().lower()
    if stt and stt != "all":
        where.append("status = ?")
        params.append(stt)
    tt = (task_type or "").strip().lower()
    if tt and tt != "all":
        where.append("task_type = ?")
        params.append(tt)
    kw = (q or "").strip()
    if kw:
        like = f"%{kw}%"
        where.append("(title LIKE ? OR model LIKE ? OR endpoint LIKE ? OR error_detail LIKE ? OR task_id LIKE ? OR upstream_task_id LIKE ?)")
        params.extend([like, like, like, like, like, like])

    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    lim = max(1, min(int(limit or 50), 200))
    off = max(0, int(offset or 0))

    cnt_row = st.query_one(f"SELECT COUNT(*) AS c FROM ai_proxy_tasks{wsql}", tuple(params))
    total = int((cnt_row or {}).get("c") or 0)
    rows = st.query(
        f"SELECT task_id, owner_id, username, provider, task_type, endpoint, model, title, "
        f"status, http_status, duration_ms, upstream_task_id, error_detail, steps_json, created_at, updated_at "
        f"FROM ai_proxy_tasks{wsql} ORDER BY created_at DESC LIMIT ? OFFSET ?",
        tuple(params) + (lim, off),
    )
    items = [_row_to_summary(r) for r in rows]

    # 统计当前可见范围（按 provider 过滤，不按 status 过滤）的各状态计数
    c_where: List[str] = []
    c_params: List[Any] = []
    if not is_admin or scope == "mine":
        c_where.append("owner_id = ?")
        c_params.append(str(owner_id or ""))
    if prov and prov != "all":
        c_where.append("provider = ?")
        c_params.append(prov)
    cwsql = (" WHERE " + " AND ".join(c_where)) if c_where else ""
    stat_rows = st.query(
        f"SELECT status, COUNT(*) AS c FROM ai_proxy_tasks{cwsql} GROUP BY status",
        tuple(c_params),
    )
    counts = {"total": 0, "running": 0, "completed": 0, "failed": 0}
    for sr in stat_rows:
        sk = str(sr.get("status") or "")
        cv = int(sr.get("c") or 0)
        counts["total"] += cv
        if sk in counts:
            counts[sk] = cv

    return {"ok": True, "items": items, "total": total, "counts": counts}


def get_task(task_id: str, owner_id: str, is_admin: bool) -> Optional[Dict[str, Any]]:
    """获取单条历史任务的完整详情与执行过程步骤。"""
    st = store_mod.get_store()
    if is_admin:
        row = st.query_one("SELECT * FROM ai_proxy_tasks WHERE task_id=?", (task_id,))
    else:
        row = st.query_one(
            "SELECT * FROM ai_proxy_tasks WHERE task_id=? AND owner_id=?",
            (task_id, str(owner_id or "")),
        )
    if not row:
        return None
    steps = _loads_safe(row.get("steps_json"), [])
    if not isinstance(steps, list):
        steps = []
    return {
        "task_id": row.get("task_id", ""),
        "owner_id": row.get("owner_id", ""),
        "username": row.get("username", ""),
        "provider": row.get("provider", ""),
        "task_type": row.get("task_type", ""),
        "endpoint": row.get("endpoint", ""),
        "model": row.get("model", ""),
        "title": row.get("title", ""),
        "status": row.get("status", ""),
        "http_status": int(row.get("http_status") or 0),
        "duration_ms": int(row.get("duration_ms") or 0),
        "upstream_task_id": row.get("upstream_task_id", ""),
        "request_payload": _loads_safe(row.get("request_payload"), {}),
        "response_payload": _loads_safe(row.get("response_payload"), {}),
        "error_detail": str(row.get("error_detail") or ""),
        "steps": steps,
        "created_at": float(row.get("created_at") or 0),
        "updated_at": float(row.get("updated_at") or 0),
    }


async def delete_task(task_id: str, owner_id: str, is_admin: bool) -> bool:
    st = store_mod.get_store()
    existing = get_task(task_id, owner_id, is_admin)
    if not existing:
        return False
    if is_admin:
        await st.execute_write("DELETE FROM ai_proxy_tasks WHERE task_id=?", (task_id,))
    else:
        await st.execute_write(
            "DELETE FROM ai_proxy_tasks WHERE task_id=? AND owner_id=?",
            (task_id, str(owner_id or "")),
        )
    return True


async def clear_tasks(owner_id: str, is_admin: bool, provider: str = "") -> int:
    st = store_mod.get_store()
    where: List[str] = []
    params: List[Any] = []
    if not is_admin:
        where.append("owner_id = ?")
        params.append(str(owner_id or ""))
    prov = (provider or "").strip().lower()
    if prov and prov != "all":
        where.append("provider = ?")
        params.append(prov)
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    row = st.query_one(f"SELECT COUNT(*) AS c FROM ai_proxy_tasks{wsql}", tuple(params))
    n = int((row or {}).get("c") or 0)
    await st.execute_write(f"DELETE FROM ai_proxy_tasks{wsql}", tuple(params))
    return n


async def mark_stale_running_tasks_interrupted(reason: str = "服务已重启，原进行中任务已自动终止") -> int:
    """服务重启时将上次残留的 running 任务统一收敛为 failed，避免历史面板出现永久“进行中”僵尸记录。"""
    st = store_mod.get_store()
    rows = st.query(
        "SELECT task_id, steps_json, created_at FROM ai_proxy_tasks WHERE status = 'running'"
    )
    if not rows:
        return 0
    now = time.time()
    for row in rows:
        tid = str(row.get("task_id") or "")
        created_at = float(row.get("created_at") or now)
        steps = _loads_safe(row.get("steps_json"), [])
        if not isinstance(steps, list):
            steps = []
        steps.append(
            {
                "ts": now,
                "elapsed_ms": max(0, int((now - created_at) * 1000)),
                "stage": "interrupted",
                "status": "error",
                "message": reason,
            }
        )
        steps = steps[-_MAX_STEPS:]
        await st.execute_write(
            "UPDATE ai_proxy_tasks SET status='failed', error_detail=?, steps_json=?, updated_at=? WHERE task_id=?",
            (reason, _dump_json_capped(steps), now, tid),
        )
    return len(rows)
