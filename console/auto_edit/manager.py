# -*- coding: utf-8 -*-
"""AI 自动剪辑后台任务调度器（并发限流 + 秒级取消 + 阶段时间线追踪 + 成品自动入素材库）。"""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from console import media_library as ml_mod
from console import store as store_mod
from .ai_pipeline import analyze_project_media
from .renderer import render_edl_project

_log = logging.getLogger("console.auto_edit.manager")
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
AUTO_EDIT_DATA_ROOT = REPO_ROOT / "console" / "data" / "auto_edit"
_SAFE_SEG_RE = re.compile(r"[^a-zA-Z0-9._-]")


def _safe_seg(raw: str, fallback: str = "anon") -> str:
    s = _SAFE_SEG_RE.sub("_", str(raw or "").strip())[:64]
    return s or fallback


class AutoEditJobManager:
    """管理自动剪辑分析与渲染后台任务，支持 Semaphore(2) 并发限流与秒级中止。"""

    def __init__(self, max_concurrency: int = 2) -> None:
        self._max_concurrency = max(1, int(max_concurrency))
        self._sem: Optional[asyncio.Semaphore] = None
        self._sem_loop: Optional[asyncio.AbstractEventLoop] = None
        self._cancel_events: Dict[str, threading.Event] = {}
        self._tasks: Dict[str, asyncio.Task] = {}

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._sem is None or self._sem_loop is not loop:
            self._sem = asyncio.Semaphore(self._max_concurrency)
            self._sem_loop = loop
        return self._sem

    def _default_output_path(self, owner_id: str, project_id: str, quality: str, job_id: str) -> Path:
        owner_dir = AUTO_EDIT_DATA_ROOT / _safe_seg(owner_id, "anon") / _safe_seg(project_id, "proj")
        owner_dir.mkdir(parents=True, exist_ok=True)
        q = _safe_seg(quality, "proxy")
        return (owner_dir / f"{q}_{_safe_seg(job_id, 'job')}.mp4").resolve()

    def cancel_job(self, job_id: str, owner_id: Optional[str] = None) -> bool:
        """秒级取消指定任务：立刻置位 cancel_event 终止 FFmpeg 子进程并落库状态。"""
        jid = str(job_id or "").strip()
        if not jid:
            return False
        st = store_mod.get_store()
        job = st.get_auto_edit_job(jid, owner_id=owner_id)
        if not job:
            return False

        ev = self._cancel_events.get(jid)
        if ev is not None:
            ev.set()

        if str(job.get("status") or "") not in ("done", "succeeded", "completed", "failed", "cancelled"):
            st.update_auto_edit_job(
                jid,
                status="cancelled",
                stage="cancelled",
                message="用户已取消任务",
                error="任务已取消",
                owner_id=owner_id,
            )
        return True

    def is_running(self, job_id: str) -> bool:
        t = self._tasks.get(str(job_id or "").strip())
        return t is not None and not t.done()

    async def submit_analyze_job(
        self,
        owner_id: str,
        project_id: str,
        edl: Dict[str, Any],
        *,
        mode: str = "highlight",
    ) -> Dict[str, Any]:
        """提交异步 AI 分析与高光编排任务，立即返回 job 记录。"""
        st = store_mod.get_store()
        job = st.create_auto_edit_job(
            owner_id=owner_id,
            project_id=project_id,
            kind="analyze",
            status="queued",
            stage="queued",
            progress=0.0,
            message="已加入队列，等待 AI 分析",
            detail_json={"mode": mode, "timeline": [{"stage": "queued", "ts": round(time.time(), 3)}]},
        )
        job_id = str(job["id"])
        cancel_ev = threading.Event()
        self._cancel_events[job_id] = cancel_ev

        async def _runner() -> None:
            timeline: List[Dict[str, Any]] = [{"stage": "queued", "ts": round(time.time(), 3)}]
            last_stage = "queued"
            last_push = 0.0

            def _progress(pct: float, stage: str, msg: str = "") -> None:
                nonlocal last_stage, last_push
                now = time.time()
                if stage != last_stage:
                    timeline.append({"stage": stage, "ts": round(now, 3), "message": msg})
                    last_stage = stage
                elif now - last_push < 0.35 and pct < 0.999:
                    return
                last_push = now
                st.update_auto_edit_job(
                    job_id,
                    status="running",
                    stage=stage,
                    progress=pct,
                    message=msg or stage,
                    detail_json={"mode": mode, "timeline": timeline},
                )

            sem = self._get_semaphore()
            try:
                async with sem:
                    if cancel_ev.is_set():
                        st.update_auto_edit_job(
                            job_id, status="cancelled", stage="cancelled", message="任务已取消"
                        )
                        return

                    st.update_auto_edit_job(
                        job_id, status="running", stage="probe", progress=0.02, message="开始分析素材"
                    )
                    res = await analyze_project_media(
                        edl,
                        owner_id=owner_id,
                        project_id=project_id,
                        mode=mode,
                        progress_cb=_progress,
                        cancel_event=cancel_ev,
                    )
                    if cancel_ev.is_set():
                        st.update_auto_edit_job(
                            job_id, status="cancelled", stage="cancelled", message="任务已取消"
                        )
                        return

                    if project_id:
                        try:
                            st.upsert_auto_edit_project(
                                owner_id,
                                project_id=project_id,
                                mode=mode,
                                status="analyzed",
                                edl_json=res.get("edl"),
                                error="",
                            )
                        except Exception as exc:
                            _log.warning("[auto_edit.manager] update project after analyze failed: %s", exc)

                    timeline.append({"stage": "done", "ts": round(time.time(), 3)})
                    st.update_auto_edit_job(
                        job_id,
                        status="done",
                        stage="done",
                        progress=1.0,
                        message="AI 分析与编排完成",
                        detail_json={
                            "mode": mode,
                            "asr_used": res.get("asr_used"),
                            "llm_used": res.get("llm_used"),
                            "fallback_reason": res.get("fallback_reason"),
                            "elapsed_s": res.get("elapsed_s"),
                            "stages": res.get("stages"),
                            "timeline": timeline,
                        },
                    )
            except Exception as exc:
                if cancel_ev.is_set():
                    st.update_auto_edit_job(
                        job_id, status="cancelled", stage="cancelled", message="任务已取消", error="任务已取消"
                    )
                else:
                    _log.exception("[auto_edit.manager] analyze job %s failed", job_id)
                    timeline.append({"stage": "failed", "ts": round(time.time(), 3), "error": str(exc)[:300]})
                    st.update_auto_edit_job(
                        job_id,
                        status="failed",
                        stage="failed",
                        message=f"分析失败: {str(exc)[:200]}",
                        error=str(exc)[:1500],
                        detail_json={"mode": mode, "timeline": timeline, "error": str(exc)[:1500]},
                    )
            finally:
                self._cancel_events.pop(job_id, None)
                self._tasks.pop(job_id, None)

        task = asyncio.create_task(_runner(), name=f"auto-edit-analyze-{job_id}")
        self._tasks[job_id] = task
        return job

    async def submit_render_job(
        self,
        owner_id: str,
        project_id: str,
        edl: Dict[str, Any],
        *,
        quality: str = "proxy",
        output_path: Optional[Union[str, Path]] = None,
        force_software: bool = False,
    ) -> Dict[str, Any]:
        """提交异步 FFmpeg 渲染任务；master_1080p 渲染完成后自动入库全站素材库并回写 output_asset_id。"""
        st = store_mod.get_store()
        q = str(quality or "proxy").strip().lower()
        is_master = q in ("master_1080p", "master", "high", "1080p")
        kind = "render_master" if is_master else "render_proxy"

        job = st.create_auto_edit_job(
            owner_id=owner_id,
            project_id=project_id,
            kind=kind,
            status="queued",
            stage="queued",
            progress=0.0,
            message="已加入渲染队列",
            detail_json={"quality": q, "timeline": [{"stage": "queued", "ts": round(time.time(), 3)}]},
        )
        job_id = str(job["id"])
        cancel_ev = threading.Event()
        self._cancel_events[job_id] = cancel_ev

        target_out = (
            Path(output_path).resolve()
            if output_path
            else self._default_output_path(owner_id, project_id, q, job_id)
        )

        async def _runner() -> None:
            timeline: List[Dict[str, Any]] = [{"stage": "queued", "ts": round(time.time(), 3)}]
            last_stage = "queued"
            last_push = 0.0

            def _progress(pct: float, stage: str, msg: str = "") -> None:
                nonlocal last_stage, last_push
                now = time.time()
                if stage != last_stage:
                    timeline.append({"stage": stage, "ts": round(now, 3), "message": msg})
                    last_stage = stage
                elif now - last_push < 0.35 and pct < 0.999:
                    return
                last_push = now
                # 渲染占总进度 0..0.95（master 入库占最后 0.05）
                scaled_pct = pct * (0.95 if is_master else 1.0)
                st.update_auto_edit_job(
                    job_id,
                    status="running",
                    stage=stage,
                    progress=scaled_pct,
                    message=msg or stage,
                    detail_json={"quality": q, "timeline": timeline},
                )

            sem = self._get_semaphore()
            try:
                async with sem:
                    if cancel_ev.is_set():
                        st.update_auto_edit_job(
                            job_id, status="cancelled", stage="cancelled", message="任务已取消"
                        )
                        return

                    st.update_auto_edit_job(
                        job_id, status="running", stage="normalize", progress=0.01, message="启动渲染引擎"
                    )
                    res = await asyncio.to_thread(
                        render_edl_project,
                        edl,
                        target_out,
                        work_dir=target_out.parent,
                        quality="high" if is_master else "proxy",
                        progress_cb=_progress,
                        cancel_event=cancel_ev,
                        force_software=force_software,
                    )
                    if cancel_ev.is_set():
                        st.update_auto_edit_job(
                            job_id, status="cancelled", stage="cancelled", message="任务已取消"
                        )
                        return

                    rendered_path = Path(str(res.get("output_path") or target_out))
                    output_asset_id = ""

                    if is_master and rendered_path.is_file():
                        timeline.append({"stage": "save_asset", "ts": round(time.time(), 3)})
                        st.update_auto_edit_job(
                            job_id,
                            status="running",
                            stage="save_asset",
                            progress=0.96,
                            message="正在将成品入库至全站素材库",
                            detail_json={"quality": q, "timeline": timeline},
                        )
                        tmp_copy = rendered_path.with_name(
                            f"{rendered_path.stem}.ingest_{uuid.uuid4().hex[:6]}.mp4"
                        )
                        try:
                            await asyncio.to_thread(shutil.copy2, str(rendered_path), str(tmp_copy))
                            title = str(edl.get("title") or f"自动剪辑成品 {project_id[-6:]}").strip()
                            saved_asset = await ml_mod.save_media_asset_from_file(
                                owner_id,
                                tmp_copy,
                                filename=f"{title[:40]}.mp4",
                                title=title,
                                tags=["auto_edit", str(edl.get("platform") or "douyin")],
                                source="auto_edit",
                                source_platform="global",
                                meta={
                                    "project_id": project_id,
                                    "job_id": job_id,
                                    "quality": q,
                                    "encoder": res.get("encoder"),
                                    "reframe_mode": res.get("reframe_mode"),
                                },
                                max_bytes=ml_mod.MAX_LOCAL_ARCHIVE_VIDEO_BYTES,
                            )
                            output_asset_id = str(saved_asset.get("id") or "")
                        finally:
                            try:
                                if tmp_copy.is_file():
                                    tmp_copy.unlink()
                            except OSError:
                                pass

                    if project_id:
                        try:
                            proj_kwargs: Dict[str, Any] = {
                                "project_id": project_id,
                                "duration_s": float(res.get("duration_s") or 0.0),
                                "error": "",
                            }
                            if is_master:
                                proj_kwargs["status"] = "rendered"
                                proj_kwargs["output_path"] = str(rendered_path)
                                if output_asset_id:
                                    proj_kwargs["output_asset_id"] = output_asset_id
                            else:
                                proj_kwargs["status"] = "preview_ready"
                                proj_kwargs["proxy_path"] = str(rendered_path)
                            st.upsert_auto_edit_project(owner_id, **proj_kwargs)
                        except Exception as exc:
                            _log.warning("[auto_edit.manager] update project after render failed: %s", exc)

                    timeline.append({"stage": "done", "ts": round(time.time(), 3)})
                    st.update_auto_edit_job(
                        job_id,
                        status="done",
                        stage="done",
                        progress=1.0,
                        message="渲染完成" + ("并已入库素材库" if output_asset_id else ""),
                        output_path=str(rendered_path),
                        output_asset_id=output_asset_id,
                        detail_json={
                            "quality": q,
                            "encoder": res.get("encoder"),
                            "fallback_used": res.get("fallback_used"),
                            "width": res.get("width"),
                            "height": res.get("height"),
                            "duration_s": res.get("duration_s"),
                            "size_bytes": res.get("size_bytes"),
                            "elapsed_s": res.get("elapsed_s"),
                            "stages": res.get("stages"),
                            "timeline": timeline,
                        },
                    )
            except Exception as exc:
                if cancel_ev.is_set():
                    st.update_auto_edit_job(
                        job_id, status="cancelled", stage="cancelled", message="任务已取消", error="任务已取消"
                    )
                else:
                    _log.exception("[auto_edit.manager] render job %s failed", job_id)
                    timeline.append({"stage": "failed", "ts": round(time.time(), 3), "error": str(exc)[:300]})
                    st.update_auto_edit_job(
                        job_id,
                        status="failed",
                        stage="failed",
                        message=f"渲染失败: {str(exc)[:200]}",
                        error=str(exc)[:1500],
                        detail_json={"quality": q, "timeline": timeline, "error": str(exc)[:1500]},
                    )
                    if project_id:
                        try:
                            st.upsert_auto_edit_project(
                                owner_id, project_id=project_id, status="failed", error=str(exc)[:1500]
                            )
                        except Exception:
                            pass
            finally:
                self._cancel_events.pop(job_id, None)
                self._tasks.pop(job_id, None)

        task = asyncio.create_task(_runner(), name=f"auto-edit-render-{job_id}")
        self._tasks[job_id] = task
        return job


_MANAGER_LOCK = threading.Lock()
_MANAGER_SINGLETON: Optional[AutoEditJobManager] = None


def get_auto_edit_manager() -> AutoEditJobManager:
    global _MANAGER_SINGLETON
    if _MANAGER_SINGLETON is None:
        with _MANAGER_LOCK:
            if _MANAGER_SINGLETON is None:
                _MANAGER_SINGLETON = AutoEditJobManager(max_concurrency=2)
    return _MANAGER_SINGLETON


__all__ = ["AutoEditJobManager", "get_auto_edit_manager"]
