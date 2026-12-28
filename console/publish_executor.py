# -*- coding: utf-8 -*-
"""发布作业真实派发执行器与发后只读对账闭环引擎。

核心不变量：
1. 严格多租户隔离（``owner_id``）与平台路由隔离（``platform`` 绝不串平台）。
2. 抢占租约 + 后台异步心跳续租，任一阶段检测到失租立刻中止提交，防止失租双写。
3. 支持保守模式 / 风控命中自动保留 ``handoff_id`` 并转入 ``awaiting_user``，推送事件通知。
4. 发后对账严格遵循 Fail-Closed：读空或异常绝不误标 ``published``，定时偏差 >60s 触发告警。
"""
from __future__ import annotations

import asyncio
import inspect
import secrets
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import publish_jobs as pj_mod

DEFAULT_LEASE_TTL_S = 120.0
DISPATCHABLE_STATES = ("queued", "preflight_ok", "retry_wait")
MANUAL_DISPATCH_STATES = ("planned", "preflight_ok", "queued", "retry_wait", "waiting_auth")
VERIFYABLE_STATES = ("verifying", "scheduled")


class LeaseLostError(RuntimeError):
    """作业心跳续租失败或租约已被其他 worker 接管，必须立刻中止提交。"""


def _safe_emit(event_name: str, payload: Dict[str, Any]) -> int:
    try:
        from . import events as events_mod

        return int(events_mod.emit(event_name, payload))
    except Exception:
        return 0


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


class _LeaseHeartbeat:
    """后台异步心跳续租守卫：周期性调用 renew_job_lease，失租时立即触发 lost_event。"""

    def __init__(
        self,
        *,
        job_id: str,
        worker_id: str,
        lease_ttl_s: float,
        db_path: Optional[str] = None,
        interval_s: Optional[float] = None,
    ) -> None:
        self.job_id = job_id
        self.worker_id = worker_id
        self.lease_ttl_s = max(0.05, float(lease_ttl_s))
        self.db_path = db_path
        self.interval_s = (
            max(0.02, float(interval_s))
            if interval_s is not None
            else max(0.05, min(self.lease_ttl_s / 3.0, 20.0))
        )
        self.lost = False
        self.lost_reason = ""
        self.renew_count = 0
        self.lost_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[Any]] = None

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_s)
                break
            except asyncio.TimeoutError:
                pass
            try:
                res = pj_mod.renew_job_lease(
                    self.job_id,
                    self.worker_id,
                    ttl_s=self.lease_ttl_s,
                    db_path=self.db_path,
                )
            except Exception as exc:
                self.lost = True
                self.lost_reason = f"renew_error:{type(exc).__name__}"
                self.lost_event.set()
                break
            if not res.get("renewed"):
                self.lost = True
                self.lost_reason = str(res.get("reason") or "lease_lost")
                self.lost_event.set()
                break
            self.renew_count += 1

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    def ensure_alive(self) -> None:
        if self.lost:
            raise LeaseLostError(f"作业租约已丢失({self.lost_reason or 'heartbeat'})")
        if not pj_mod.check_job_lease(self.job_id, self.worker_id, db_path=self.db_path):
            self.lost = True
            self.lost_reason = "lease_check_failed"
            self.lost_event.set()
            raise LeaseLostError("作业租约校验失效，已中止提交以防双写")


def _resolve_account(owner_id: str, platform: str, account_id: str) -> Any:
    from . import accounts as acc_mod

    st = acc_mod.store()
    accts = st.list(owner_id=owner_id, is_admin=False, platform=platform)
    for a in accts:
        if str(getattr(a, "account_id", "")) == str(account_id):
            return a
    return None


def _resolve_media_files(owner_id: str, payload: Dict[str, Any]) -> Tuple[List[str], str]:
    from . import media_library as ml_mod

    file_paths = [str(p).strip() for p in (payload.get("file_paths") or []) if str(p).strip()]
    if not file_paths:
        refs = payload.get("media_refs") or payload.get("media_ids") or payload.get("images") or []
        for ref in refs:
            r = str(ref or "").strip()
            if not r:
                continue
            _meta, fp = ml_mod.resolve_asset_path(owner_id, r)
            file_paths.append(str(fp))
    cover_path = str(payload.get("cover_path") or "").strip()
    if not cover_path and payload.get("cover_ref"):
        _cm, cfp = ml_mod.resolve_asset_path(owner_id, str(payload["cover_ref"]).strip())
        cover_path = str(cfp)
    return file_paths, cover_path


async def _default_publish_adapter(job: Dict[str, Any]) -> Dict[str, Any]:
    """按 platform 严格路由到对应平台发布引擎，绝不串平台调用。"""
    platform = pj_mod.normalize_platform(job.get("platform"))
    owner_id = str(job.get("owner_id") or "")
    account_id = str(job.get("account_id") or "")
    payload = dict(job.get("payload") or {})
    scheduled_at = str(job.get("scheduled_at") or payload.get("scheduled_at") or "").strip()
    conservative = bool(payload.get("conservative_mode") or payload.get("safe_mode"))
    tags = [str(t).strip().lstrip("#") for t in (payload.get("tags") or []) if str(t).strip()]

    acct = _resolve_account(owner_id, platform, account_id)
    if acct is None:
        return {
            "ok": False,
            "need_verify": True,
            "auth_required": True,
            "error_kind": "auth",
            "detail": f"未找到平台 {platform} 的托管账号 {account_id}，请先重新登录绑定",
        }
    cookies = dict(getattr(acct, "cookies", None) or {})
    proxy_url = acct.get_proxy_url() if hasattr(acct, "get_proxy_url") else None

    if platform == "douyin":
        from .platforms import douyin_publish as dy_pub

        file_paths, cover_path = _resolve_media_files(owner_id, payload)
        return await dy_pub.publish_to_douyin_creator(
            cookies=cookies,
            publish_type=str(payload.get("publish_type") or "video"),
            title=str(payload.get("title") or ""),
            content=str(payload.get("content") or payload.get("desc") or ""),
            tags=tags,
            file_paths=file_paths,
            cover_path=cover_path or None,
            visibility=str(payload.get("visibility") or "公开可见"),
            is_daily=bool(payload.get("is_daily")),
            schedule_at=scheduled_at,
            location=str(payload.get("location") or ""),
            is_original=bool(payload.get("is_original")),
            allow_comment=bool(payload.get("allow_comment", True)),
            allow_save=bool(payload.get("allow_save", True)),
            proxy_url=proxy_url,
            conservative_mode=conservative,
            keep_session_on_verify=True,
            owner_id=owner_id,
            account_id=account_id,
        )

    if platform == "xiaohongshu":
        from .platforms.xhs_protocol import get_xhs_protocol_manager

        file_paths, cover_path = _resolve_media_files(owner_id, payload)
        sess = await get_xhs_protocol_manager().get_session(
            owner_id=owner_id,
            session_key=f"acct:{account_id}",
            cookies=cookies,
            proxy_url=proxy_url,
        )
        ptype = str(payload.get("publish_type") or payload.get("note_type") or "image_text").strip().lower()
        if ptype == "video":
            video_path = str(payload.get("video_path") or (file_paths[0] if file_paths else ""))
            return await sess.publish_video_note(
                title=str(payload.get("title") or ""),
                desc=str(payload.get("content") or payload.get("desc") or ""),
                video_path=video_path,
                cover_path=cover_path,
                tags=tags,
                visibility=str(payload.get("visibility") or "仅自己可见"),
                is_original=bool(payload.get("is_original")),
                schedule_at=scheduled_at,
                location=str(payload.get("location") or ""),
                conservative_mode=conservative,
                keep_session_on_verify=True,
                owner_id=owner_id,
                account_id=account_id,
            )
        return await sess.publish_note(
            title=str(payload.get("title") or ""),
            desc=str(payload.get("content") or payload.get("desc") or ""),
            image_paths=file_paths,
            tags=tags,
            visibility=str(payload.get("visibility") or "仅自己可见"),
            is_original=bool(payload.get("is_original")),
            schedule_at=scheduled_at,
            conservative_mode=conservative,
            owner_id=owner_id,
            account_id=account_id,
        )

    return {
        "ok": False,
        "retryable": False,
        "error_kind": "unsupported_platform",
        "detail": f"平台 {platform} 暂未接入自动发布执行器",
    }


def _load_job_checked(
    job_id: str,
    owner_id: str,
    *,
    is_admin: bool = False,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    jid = str(job_id or "").strip()
    oid = str(owner_id or "").strip()
    if not jid:
        raise ValueError("job_id 不能为空")
    if not is_admin and not oid:
        raise ValueError("owner_id 不能为空")
    conn = pj_mod._connect(db_path)
    try:
        row = conn.execute("SELECT * FROM publish_jobs WHERE job_id=?", (jid,)).fetchone()
        if row is None:
            raise pj_mod.JobNotFoundError(f"发布作业不存在: {jid}")
        if not is_admin and str(row["owner_id"]) != oid:
            raise pj_mod.JobPermissionError("无权操作其他租户的发布作业")
        return pj_mod._row_to_job(row)
    finally:
        conn.close()


def _record_audit_event_only(
    *,
    job_id: str,
    owner_id: str,
    state: str,
    stage: str,
    detail: Optional[Dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> None:
    conn = pj_mod._connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        pj_mod._insert_event(
            conn,
            job_id=job_id,
            owner_id=owner_id,
            from_state=state,
            to_state=state,
            stage=stage,
            detail=detail or {},
            ts=time.time(),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


async def _invoke_callback(
    fn: Callable[..., Any],
    job: Dict[str, Any],
    lease_check: Optional[Callable[[], None]] = None,
) -> Any:
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        if lease_check is not None and "lease_check" in params:
            res = fn(job, lease_check=lease_check)
        else:
            res = fn(job)
    except (ValueError, TypeError):
        res = fn(job)
    if inspect.isawaitable(res):
        return await res
    return res


def _classify_exception(exc: Exception) -> Tuple[str, str]:
    msg = f"{type(exc).__name__}: {exc}"
    low = msg.lower()
    if any(k in low for k in ("auth", "cookie", "login", "unauthorized", "401", "未登录", "过期")):
        return "waiting_auth", msg
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError)) or any(
        k in low for k in ("timeout", "timed out", "temporar", "502", "503", "504", "429", "connection", "rate limit")
    ):
        return "retry_wait", msg
    return "failed", msg


def _extract_remote_fields(result: Dict[str, Any]) -> Dict[str, str]:
    rid = str(
        result.get("remote_id")
        or result.get("aweme_id")
        or result.get("note_id")
        or result.get("item_id")
        or ""
    ).strip()
    rurl = str(result.get("remote_url") or result.get("share_link") or result.get("url") or "").strip()
    rsched = str(result.get("remote_scheduled_at") or result.get("scheduled_at") or "").strip()
    shot = str(result.get("evidence_screenshot") or result.get("screenshot_path") or "").strip()
    hid = str(result.get("handoff_id") or "").strip()
    return {
        "remote_id": rid,
        "remote_url": rurl,
        "remote_scheduled_at": rsched,
        "evidence_screenshot": shot,
        "handoff_id": hid,
    }


def _apply_dispatch_outcome(
    *,
    job_id: str,
    job_owner: str,
    platform: str,
    account_id: str,
    result: Dict[str, Any],
    db_path: Optional[str],
) -> Dict[str, Any]:
    fields = _extract_remote_fields(result)
    detail_text = str(result.get("detail") or result.get("error") or "").strip()
    verified_topics = result.get("verified_topics")
    base_updates: Dict[str, Any] = {"lease_owner": None, "lease_until": None}
    if fields["evidence_screenshot"]:
        base_updates["evidence_screenshot"] = fields["evidence_screenshot"]
    if fields["handoff_id"]:
        base_updates["handoff_id"] = fields["handoff_id"]

    is_awaiting = bool(
        result.get("awaiting_user")
        or str(result.get("status") or "").strip() == "awaiting_user"
        or (result.get("need_verify") and fields["handoff_id"])
    )
    if is_awaiting:
        if detail_text and not result.get("ok"):
            base_updates["last_error"] = detail_text[:500]
        job = pj_mod.transition_job_state(
            job_id,
            job_owner,
            "awaiting_user",
            expected_from=("running", "submitting"),
            stage="awaiting_user_handoff",
            detail={
                "need_verify": bool(result.get("need_verify")),
                "handoff_id": fields["handoff_id"],
                "evidence_screenshot": fields["evidence_screenshot"],
                "verified_topics": verified_topics,
                "detail": detail_text,
            },
            updates=base_updates,
            db_path=db_path,
        )
        _safe_emit(
            "publish.awaiting_user",
            {
                "job_id": job_id,
                "owner_id": job_owner,
                "platform": platform,
                "account_id": account_id,
                "handoff_id": fields["handoff_id"],
                "need_verify": bool(result.get("need_verify")),
                "evidence_screenshot": fields["evidence_screenshot"],
                "detail": detail_text,
            },
        )
        _notify(
            job_owner,
            "warn",
            "risk_control",
            f"发布需人工接管验证（{platform}）",
            detail_text[:200] or f"作业 {job_id}（账号 {account_id}）已暂停等待人工验证",
            payload={"job_id": job_id, "platform": platform, "account_id": account_id, "handoff_id": fields["handoff_id"], "need_verify": bool(result.get("need_verify"))},
            dedup_key=f"publish:risk:{job_id}:{fields['handoff_id']}",
        )
        return {"ok": True, "dispatched": True, "state": "awaiting_user", "job": job, "result": result}

    if result.get("ok") is True:
        target = "verifying"
        if result.get("verified") is True:
            target = "scheduled" if (result.get("scheduled") or fields["remote_scheduled_at"]) else "published"
        if fields["remote_id"]:
            base_updates["remote_id"] = fields["remote_id"]
        if fields["remote_url"]:
            base_updates["remote_url"] = fields["remote_url"]
        if fields["remote_scheduled_at"]:
            base_updates["remote_scheduled_at"] = fields["remote_scheduled_at"]
        base_updates["last_error"] = ""
        job = pj_mod.transition_job_state(
            job_id,
            job_owner,
            target,
            expected_from=("running", "submitting"),
            stage="submitted_for_verify" if target == "verifying" else f"submitted_{target}",
            detail={
                "remote_id": fields["remote_id"],
                "remote_url": fields["remote_url"],
                "remote_scheduled_at": fields["remote_scheduled_at"],
                "evidence_screenshot": fields["evidence_screenshot"],
                "verified_topics": verified_topics,
                "detail": detail_text,
            },
            updates=base_updates,
            db_path=db_path,
        )
        _safe_emit(
            "publish.submitted",
            {
                "job_id": job_id,
                "owner_id": job_owner,
                "platform": platform,
                "account_id": account_id,
                "state": target,
                "remote_id": fields["remote_id"],
                "remote_url": fields["remote_url"],
            },
        )
        _notify(
            job_owner,
            "success",
            "publish",
            f"发布提交成功（{platform}）",
            f"作业 {job_id} 已进入 {target}" + (f"，作品 ID: {fields['remote_id']}" if fields["remote_id"] else ""),
            payload={"job_id": job_id, "platform": platform, "account_id": account_id, "state": target, "aweme_id": fields["remote_id"], "item_id": fields["remote_id"], "remote_url": fields["remote_url"]},
            dedup_key=f"publish:ok:{job_id}",
        )
        return {"ok": True, "dispatched": True, "state": target, "job": job, "result": result}

    if result.get("need_verify") or result.get("auth_required") or result.get("error_kind") == "auth":
        target = "waiting_auth"
        stage = "auth_required"
    elif result.get("retryable") is True:
        target = "retry_wait"
        stage = "dispatch_retry_wait"
    else:
        target = "failed"
        stage = "dispatch_failed"
    base_updates["last_error"] = (detail_text or "发布执行失败")[:500]
    job = pj_mod.transition_job_state(
        job_id,
        job_owner,
        target,
        expected_from=("running", "submitting"),
        stage=stage,
        detail={"error": base_updates["last_error"], "error_kind": result.get("error_kind", "")},
        updates=base_updates,
        db_path=db_path,
    )
    _safe_emit(
        f"publish.{target}",
        {"job_id": job_id, "owner_id": job_owner, "platform": platform, "error": base_updates["last_error"]},
    )
    if target == "waiting_auth":
        _notify(
            job_owner,
            "warn",
            "risk_control",
            f"发布需要重新认证或验证（{platform}）",
            base_updates["last_error"][:200],
            payload={"job_id": job_id, "platform": platform, "account_id": account_id, "state": target, "error": base_updates["last_error"][:300]},
            dedup_key=f"publish:risk:{job_id}",
        )
    else:
        _notify(
            job_owner,
            "error",
            "publish",
            f"发布执行失败（{platform}）",
            base_updates["last_error"][:200],
            payload={"job_id": job_id, "platform": platform, "account_id": account_id, "state": target, "error": base_updates["last_error"][:300]},
            dedup_key=f"publish:err:{job_id}:{target}",
        )
    return {"ok": False, "dispatched": True, "state": target, "job": job, "result": result}


async def dispatch_publish_job(
    job_id: str,
    *,
    owner_id: str,
    db_path: Optional[str] = None,
    worker_id: Optional[str] = None,
    publisher: Optional[Callable[..., Any]] = None,
    lease_ttl_s: float = DEFAULT_LEASE_TTL_S,
    is_admin: bool = False,
    conservative_mode: Optional[bool] = None,
    heartbeat_interval_s: Optional[float] = None,
) -> Dict[str, Any]:
    """抢占租约并启动心跳续租，安全派发单条发布作业（任一阶段失租立即中止提交）。"""
    job = _load_job_checked(job_id, owner_id, is_admin=is_admin, db_path=db_path)
    job_owner = str(job["owner_id"])
    cur_state = str(job["state"])
    if cur_state not in MANUAL_DISPATCH_STATES:
        raise pj_mod.JobStateConflictError(f"当前状态 {cur_state} 不允许派发执行")

    wid = str(worker_id or "").strip() or f"worker_{secrets.token_hex(6)}"
    lease = pj_mod.acquire_job_lease(job_id, wid, ttl_s=lease_ttl_s, db_path=db_path)
    if not lease.get("acquired"):
        return {
            "ok": False,
            "dispatched": False,
            "aborted": False,
            "reason": str(lease.get("reason") or "lease_held"),
            "job_id": job_id,
            "job": job,
        }

    hb = _LeaseHeartbeat(
        job_id=job_id,
        worker_id=wid,
        lease_ttl_s=lease_ttl_s,
        db_path=db_path,
        interval_s=heartbeat_interval_s,
    )
    hb.start()
    try:
        hb.ensure_alive()
        if cur_state == "planned":
            job = pj_mod.transition_job_state(
                job_id, job_owner, "queued", expected_from="planned",
                stage="auto_queued", detail={"worker_id": wid}, db_path=db_path,
            )
            cur_state = "queued"
        hb.ensure_alive()
        job = pj_mod.transition_job_state(
            job_id, job_owner, "running", expected_from=cur_state,
            stage="dispatch_started",
            detail={"worker_id": wid, "attempt": int(lease.get("attempt") or 1)},
            db_path=db_path,
        )
        hb.ensure_alive()
        job = pj_mod.transition_job_state(
            job_id, job_owner, "submitting", expected_from="running",
            stage="submitting", detail={"worker_id": wid}, db_path=db_path,
        )
        exec_job = dict(job)
        if conservative_mode is not None:
            merged_payload = dict(exec_job.get("payload") or {})
            merged_payload["conservative_mode"] = bool(conservative_mode)
            exec_job["payload"] = merged_payload

        pub_fn = publisher or _default_publish_adapter
        hb.ensure_alive()
        pub_task = asyncio.create_task(_invoke_callback(pub_fn, exec_job, lease_check=hb.ensure_alive))
        lost_task = asyncio.create_task(hb.lost_event.wait())
        try:
            done, pending = await asyncio.wait(
                {pub_task, lost_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            for p in pending:
                try:
                    await p
                except (asyncio.CancelledError, Exception):
                    pass
            if lost_task in done or hb.lost:
                raise LeaseLostError(f"执行期间心跳失租({hb.lost_reason or 'lease_lost'})，已中止提交")
            raw_res = pub_task.result()
        finally:
            if not pub_task.done():
                pub_task.cancel()
            if not lost_task.done():
                lost_task.cancel()

        hb.ensure_alive()
        res_dict = raw_res if isinstance(raw_res, dict) else {"ok": False, "detail": f"发布执行器返回异常类型: {type(raw_res).__name__}"}
        out = _apply_dispatch_outcome(
            job_id=job_id,
            job_owner=job_owner,
            platform=str(job["platform"]),
            account_id=str(job["account_id"]),
            result=res_dict,
            db_path=db_path,
        )
        out["worker_id"] = wid
        out["renew_count"] = hb.renew_count
        return out
    except LeaseLostError as exc:
        latest = pj_mod.get_publish_job_detail(job_id, job_owner, is_admin=True, db_path=db_path) or job
        _record_audit_event_only(
            job_id=job_id,
            owner_id=job_owner,
            state=str(latest.get("state") or "submitting"),
            stage="lease_lost_aborted",
            detail={"worker_id": wid, "reason": hb.lost_reason or "lease_lost", "error": str(exc)},
            db_path=db_path,
        )
        _safe_emit(
            "publish.lease_lost",
            {"job_id": job_id, "owner_id": job_owner, "worker_id": wid, "reason": hb.lost_reason or "lease_lost"},
        )
        return {
            "ok": False,
            "dispatched": False,
            "aborted": True,
            "reason": "lease_lost",
            "worker_id": wid,
            "renew_count": hb.renew_count,
            "detail": str(exc),
            "job": latest,
        }
    except Exception as exc:
        target, err_msg = _classify_exception(exc)
        if not pj_mod.check_job_lease(job_id, wid, db_path=db_path):
            return {
                "ok": False,
                "dispatched": False,
                "aborted": True,
                "reason": "lease_lost",
                "detail": err_msg,
                "job_id": job_id,
            }
        updated = pj_mod.transition_job_state(
            job_id,
            job_owner,
            target,
            expected_from=("running", "submitting", "queued"),
            stage=f"exception_{target}",
            detail={"error": err_msg, "exception_type": type(exc).__name__},
            updates={"last_error": err_msg[:500], "lease_owner": None, "lease_until": None},
            db_path=db_path,
        )
        _safe_emit(
            f"publish.{target}",
            {"job_id": job_id, "owner_id": job_owner, "platform": str(job["platform"]), "error": err_msg[:500]},
        )
        _notify(
            job_owner,
            "warn" if target == "waiting_auth" else "error",
            "risk_control" if target == "waiting_auth" else "publish",
            f"发布执行异常（{job['platform']}）",
            err_msg[:200],
            payload={"job_id": job_id, "platform": str(job["platform"]), "account_id": str(job["account_id"]), "state": target, "error": err_msg[:300]},
            dedup_key=f"publish:exc:{job_id}:{target}",
        )
        return {
            "ok": False,
            "dispatched": True,
            "state": target,
            "worker_id": wid,
            "renew_count": hb.renew_count,
            "detail": err_msg,
            "job": updated,
        }
    finally:
        await hb.stop()


def _is_job_due(job: Dict[str, Any], ts: float) -> bool:
    payload = job.get("payload") or {}
    if isinstance(payload, dict):
        for key in ("dispatch_after", "next_retry_at", "run_at"):
            val = payload.get(key)
            if val is None or val == "":
                continue
            if isinstance(val, (int, float)):
                if float(val) > ts:
                    return False
            else:
                parsed = pj_mod._parse_iso_ts(str(val))
                if parsed is not None and parsed > ts:
                    return False
    return True


async def dispatch_due_publish_jobs(
    *,
    db_path: Optional[str] = None,
    max_jobs: int = 3,
    worker_id: Optional[str] = None,
    publisher: Optional[Callable[..., Any]] = None,
    lease_ttl_s: float = DEFAULT_LEASE_TTL_S,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """扫描到期 queued / preflight_ok / retry_wait 作业并批量安全派发。"""
    ts = time.time() if now is None else float(now)
    lim = max(1, min(50, int(max_jobs or 3)))
    conn = pj_mod._connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT * FROM publish_jobs
             WHERE state IN ('queued', 'preflight_ok', 'retry_wait')
               AND (lease_until IS NULL OR lease_until <= ?)
             ORDER BY created_at ASC
             LIMIT ?
            """,
            (ts, lim * 3),
        ).fetchall()
        candidates = [pj_mod._row_to_job(r) for r in rows]
    finally:
        conn.close()

    due_jobs = [j for j in candidates if _is_job_due(j, ts)][:lim]
    wid_base = str(worker_id or "").strip() or f"batch_{secrets.token_hex(4)}"
    results: List[Dict[str, Any]] = []
    dispatched_count = 0
    for idx, job in enumerate(due_jobs):
        try:
            res = await dispatch_publish_job(
                job["job_id"],
                owner_id=job["owner_id"],
                db_path=db_path,
                worker_id=f"{wid_base}_{idx}",
                publisher=publisher,
                lease_ttl_s=lease_ttl_s,
                is_admin=True,
            )
            if res.get("dispatched"):
                dispatched_count += 1
            results.append(res)
        except Exception as exc:
            results.append({"ok": False, "dispatched": False, "job_id": job["job_id"], "detail": str(exc)})
    return {
        "ok": True,
        "checked_at": ts,
        "scanned_count": len(due_jobs),
        "dispatched_count": dispatched_count,
        "results": results,
    }


async def _default_verify_adapter(job: Dict[str, Any]) -> Dict[str, Any]:
    """只读远端对账默认适配器（严格 Fail-Closed，未查实绝不返回 ok=True）。"""
    platform = pj_mod.normalize_platform(job.get("platform"))
    owner_id = str(job.get("owner_id") or "")
    account_id = str(job.get("account_id") or "")
    remote_id = str(job.get("remote_id") or "").strip()
    if not remote_id:
        return {"ok": False, "found": False, "detail": "缺少 remote_id，无法执行只读远端核验"}

    acct = _resolve_account(owner_id, platform, account_id)
    if acct is None:
        return {"ok": False, "found": False, "detail": f"未找到平台 {platform} 账号 {account_id}"}
    cookies = dict(getattr(acct, "cookies", None) or {})
    proxy_url = acct.get_proxy_url() if hasattr(acct, "get_proxy_url") else None

    if platform == "xiaohongshu":
        from .platforms.xhs_protocol import get_xhs_protocol_manager

        sess = await get_xhs_protocol_manager().get_session(
            owner_id=owner_id,
            session_key=f"acct:{account_id}",
            cookies=cookies,
            proxy_url=proxy_url,
        )
        st = await sess.note_status(remote_id)
        if not isinstance(st, dict) or not st.get("ok"):
            return {"ok": False, "found": False, "detail": str((st or {}).get("detail") or "小红书只读对账未命中")}
        return {
            "ok": True,
            "found": True,
            "remote_id": remote_id,
            "remote_url": str(job.get("remote_url") or f"https://www.xiaohongshu.com/explore/{remote_id}"),
            "remote_scheduled_at": str(st.get("scheduled_at") or ""),
            "detail": str(st.get("detail") or ""),
        }

    return {"ok": False, "found": False, "detail": f"平台 {platform} 暂无自动只读对账接口，遵循 Fail-Closed 保持原状态"}


async def verify_publish_job(
    job_id: str,
    *,
    owner_id: str,
    db_path: Optional[str] = None,
    verifier: Optional[Callable[..., Any]] = None,
    is_admin: bool = False,
) -> Dict[str, Any]:
    """对 verifying / scheduled 作业执行只读远端对账（Fail-Closed，偏差 >60s 触发告警）。"""
    job = _load_job_checked(job_id, owner_id, is_admin=is_admin, db_path=db_path)
    job_owner = str(job["owner_id"])
    cur_state = str(job["state"])
    if cur_state not in VERIFYABLE_STATES:
        raise pj_mod.JobStateConflictError(f"当前状态 {cur_state} 不支持远端对账（仅支持 verifying / scheduled）")

    ver_fn = verifier or _default_verify_adapter
    try:
        raw = await _invoke_callback(ver_fn, dict(job))
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        _record_audit_event_only(
            job_id=job_id,
            owner_id=job_owner,
            state=cur_state,
            stage="verify_failed_fail_closed",
            detail={"error": err},
            db_path=db_path,
        )
        return {
            "ok": False,
            "verified": False,
            "fail_closed": True,
            "drift_seconds": int(job.get("drift_seconds") or 0),
            "drift_alert": False,
            "alert_needed": False,
            "detail": f"远端对账异常（Fail-Closed 保持 {cur_state}）：{err}",
            "job": job,
        }

    if not isinstance(raw, dict) or raw.get("ok") is False or raw.get("found") is False:
        reason = str((raw or {}).get("detail") or "远端对账读空或未命中") if isinstance(raw, dict) else "远端对账返回空"
        _record_audit_event_only(
            job_id=job_id,
            owner_id=job_owner,
            state=cur_state,
            stage="verify_empty_fail_closed",
            detail={"reason": reason},
            db_path=db_path,
        )
        return {
            "ok": False,
            "verified": False,
            "fail_closed": True,
            "drift_seconds": int(job.get("drift_seconds") or 0),
            "drift_alert": False,
            "alert_needed": False,
            "detail": f"远端对账未证实（Fail-Closed 保持 {cur_state}）：{reason}",
            "job": job,
        }

    fields = _extract_remote_fields(raw)
    has_evidence = bool(
        fields["remote_id"]
        or fields["remote_url"]
        or fields["remote_scheduled_at"]
        or raw.get("found") is True
        or raw.get("published") is True
        or raw.get("scheduled") is True
    )
    if not has_evidence:
        _record_audit_event_only(
            job_id=job_id,
            owner_id=job_owner,
            state=cur_state,
            stage="verify_empty_fail_closed",
            detail={"reason": "empty_remote_payload"},
            db_path=db_path,
        )
        return {
            "ok": False,
            "verified": False,
            "fail_closed": True,
            "drift_seconds": int(job.get("drift_seconds") or 0),
            "drift_alert": False,
            "alert_needed": False,
            "detail": f"远端对账返回空载荷（Fail-Closed 保持 {cur_state}）",
            "job": job,
        }

    ver = pj_mod.record_remote_verification(
        job_id,
        job_owner,
        remote_id=fields["remote_id"] or str(job.get("remote_id") or ""),
        remote_url=fields["remote_url"] or str(job.get("remote_url") or ""),
        remote_scheduled_at=fields["remote_scheduled_at"],
        is_admin=True,
        db_path=db_path,
    )
    drift_alert = bool(ver.get("drift_alert"))
    drift_seconds = int(ver.get("drift_seconds") or 0)
    if drift_alert:
        _safe_emit(
            "alert.fired",
            {
                "key": f"publish.schedule_drift:{job_id}",
                "label": "发布定时偏差告警",
                "severity": "warning",
                "value": drift_seconds,
                "threshold": 60,
                "job_id": job_id,
                "owner_id": job_owner,
                "platform": str(job["platform"]),
                "account_id": str(job["account_id"]),
                "metric": "drift_seconds",
                "unit": "s",
            },
        )
    return {
        "ok": True,
        "verified": True,
        "fail_closed": False,
        "job": ver["job"],
        "drift_seconds": drift_seconds,
        "drift_alert": drift_alert,
        "alert_needed": drift_alert,
        "remote": raw,
    }


async def verify_submitted_publish_jobs(
    *,
    db_path: Optional[str] = None,
    max_jobs: int = 5,
    verifier: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """批量扫描 verifying / scheduled 作业执行只读远端对账。"""
    lim = max(1, min(50, int(max_jobs or 5)))
    conn = pj_mod._connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT * FROM publish_jobs
             WHERE state IN ('verifying', 'scheduled')
             ORDER BY updated_at ASC
             LIMIT ?
            """,
            (lim,),
        ).fetchall()
        candidates = [pj_mod._row_to_job(r) for r in rows]
    finally:
        conn.close()

    results: List[Dict[str, Any]] = []
    verified_count = 0
    alert_count = 0
    for job in candidates:
        try:
            res = await verify_publish_job(
                job["job_id"],
                owner_id=job["owner_id"],
                db_path=db_path,
                verifier=verifier,
                is_admin=True,
            )
            if res.get("verified"):
                verified_count += 1
            if res.get("alert_needed"):
                alert_count += 1
            results.append(res)
        except Exception as exc:
            results.append({"ok": False, "verified": False, "fail_closed": True, "job_id": job["job_id"], "detail": str(exc)})
    return {
        "ok": True,
        "checked_count": len(candidates),
        "verified_count": verified_count,
        "alert_count": alert_count,
        "results": results,
    }
