"""FastAPI 后端 —— 控制台 API。

现阶段暴露:
  /api/health                     健康检查
  /api/features                   功能分类 + 状态 (控制台左侧导航的数据源)
  /api/accounts                   多账号 CRUD + 物料健康
  /api/probe/live                 用真实 room_id 探测 webcast 端点族 (决定性实验)
  /api/video/detail               视频解析 (已通)
  /api/image_text/detail          图文解析 (已通)

写操作一律默认拒绝, 需显式 allow_write。
"""
from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import json
import logging
import os
import re
import threading
import time
import uuid
import httpx
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Callable, Dict, List, Optional, Tuple, Union

from .llm_router import LLMCallError

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, BeforeValidator, Field

from .boolq import as_bool, bool_parser

from . import aweme_async as awamod
from . import analytics as anamod
from .analytics import METRICS as ANALYTICS_METRICS
from . import chat as chatmod
from .live_hub import LiveHub
from . import chat_async as chatamod
from . import features as feat
from . import live as livemod
from . import parse_media
from .ai_payload import scan_credentials
from . import play_candidates as play_candidates_mod
from . import webcast_async as wamod
from .live_rank_api import router as live_rank_router
from .live_push_api import router as live_push_router
from .live_cast_api import router as live_cast_router
from . import live_rank_cast
from urllib.parse import urljoin, urlparse

from . import logcfg as _logcfg
_logcfg.install_redact_filter()

_log = logging.getLogger("console.api")

from .accounts import store, client_for
from .passport_qr import (get_session, list_sessions, put_session,
                          drop_session)
from .alerting import Alerter, get_alerter, set_alerter
from .auth import TokenAuthMiddleware, get_current_user
from .collector import (CollectorManager, all_managers, get_manager,
                        normalize_room_ids, remove_manager, set_manager)
from .im_reply import AutoReplier
from .events import EventBus, emit as emit_event, event_registry, set_bus
from .http import close_http, get_http, open_http
from .scheduler import get_supervisor
from .settings import BOUNDS as SETTINGS_BOUNDS, ENUMS as SETTINGS_ENUMS, Settings
from .store import get_store

# ---------------------------------------------------------------- P0 生命周期
_state: Dict[str, Any] = {}


def _bool_parser_optional(field: str) -> Callable[[Any], Optional[bool]]:
    """三态布尔字段的严格解析器 (ADR-B)。

    PATCH 类模型 (``Optional[bool] = None``) 用 ``None`` 表示「本次不修改」,
    不能套用 :func:`boolq.bool_parser` —— 那会把 ``None`` 变成默认布尔值,
    把「不改」误当成「改成默认」。这里保留 ``None``, 其余走严格解析:
    只认 ``true/false/1/0`` 及其字符串形式, ``"yes"`` / ``"no"`` 等含混
    写法一律判非法 (Pydantic lax 模式默认会把它们当成布尔, 那是绕过)。

    非法值抛 ``ValueError`` → Pydantic 转 422, 信息含字段名。
    """
    def _parse(value: Any) -> Optional[bool]:
        if value is None:
            return None
        return as_bool(value, field, False)
    return _parse


def _publish_jobs_tick_interval() -> float:
    """读取发布作业守护巡检间隔（秒），支持 PUBLISH_JOBS_TICK_SEC 环境变量覆盖。"""
    raw = os.environ.get("PUBLISH_JOBS_TICK_SEC", "").strip()
    if raw:
        try:
            return max(0.05, min(3600.0, float(raw)))
        except ValueError:
            pass
    return 60.0


async def _run_publish_jobs_tick() -> Dict[str, Any]:
    """执行一次发布作业巡检：孤儿租约对账 + 超时接管会话回收 + 24h 定时预检扫描。"""
    from . import publish_handoff as _hoff
    from . import publish_jobs as _pj

    now_ts = time.time()
    errors: List[str] = []
    reconciled_count = 0
    expired_handoffs = 0
    upcoming_preflight = 0

    try:
        rec = await asyncio.to_thread(_pj.reconcile_orphaned_jobs)
        reconciled_count = int((rec or {}).get("reconciled_count") or 0)
        if reconciled_count:
            _log.info("[publish_jobs] 孤儿作业巡检已安全对账 %d 条", reconciled_count)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        errors.append(f"reconcile:{type(exc).__name__}:{exc}")
        _log.warning("[publish_jobs] 孤儿作业对账异常（不阻断主服务）: %s: %s", type(exc).__name__, exc)

    try:
        cleaned = await _hoff.acleanup_expired_handoffs()
        expired_handoffs = len(cleaned or [])
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        errors.append(f"handoff_cleanup:{type(exc).__name__}:{exc}")
        _log.warning("[publish_jobs] 接管会话超时回收异常: %s: %s", type(exc).__name__, exc)

    try:
        cands = await asyncio.to_thread(_pj.list_evening_preflight_candidates, None, 24.0)
        upcoming_preflight = len(cands or [])
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        errors.append(f"preflight_scan:{type(exc).__name__}:{exc}")
        _log.warning("[publish_jobs] 定时预检扫描异常: %s: %s", type(exc).__name__, exc)

    dispatched_count = 0
    verified_count = 0
    drift_alerts = 0
    if os.environ.get("PUBLISH_JOBS_AUTO_DISPATCH", "1").strip().lower() not in ("0", "false", "off", "no"):
        try:
            from . import publish_executor as _pexec
            dres = await _pexec.dispatch_due_publish_jobs(max_jobs=2)
            dispatched_count = int((dres or {}).get("dispatched_count") or 0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            errors.append(f"dispatch:{type(exc).__name__}:{exc}")
            _log.warning("[publish_jobs] 到期作业自动派发异常: %s: %s", type(exc).__name__, exc)

    if os.environ.get("PUBLISH_JOBS_AUTO_VERIFY", "1").strip().lower() not in ("0", "false", "off", "no"):
        try:
            from . import publish_executor as _pexec
            vres = await _pexec.verify_submitted_publish_jobs(max_jobs=5)
            verified_count = int((vres or {}).get("verified_count") or 0)
            drift_alerts = int((vres or {}).get("drift_alerts") or 0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            errors.append(f"verify:{type(exc).__name__}:{exc}")
            _log.warning("[publish_jobs] 发后远端对账异常: %s: %s", type(exc).__name__, exc)

    prev = _state.get("publish_jobs_guardian") if isinstance(_state.get("publish_jobs_guardian"), dict) else {}
    summary = {
        "ok": not errors,
        "ticks": int(prev.get("ticks") or 0) + 1,
        "checked_at": now_ts,
        "reconciled_count": reconciled_count,
        "expired_handoffs": expired_handoffs,
        "upcoming_preflight_count": upcoming_preflight,
        "dispatched_count": dispatched_count,
        "verified_count": verified_count,
        "drift_alerts": drift_alerts,
        "errors": errors,
    }
    _state["publish_jobs_guardian"] = summary
    return summary


async def _publish_jobs_guardian_loop(interval_s: Optional[float] = None) -> None:
    """后台非阻塞周期巡检循环：启动立即执行一次，随后按间隔持续巡检并优雅响应取消。"""
    while True:
        try:
            await _run_publish_jobs_tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            _log.warning("[publish_jobs] 守护巡检循环异常（继续运行）: %s: %s", type(exc).__name__, exc)
        wait_s = _publish_jobs_tick_interval() if interval_s is None else max(0.01, float(interval_s))
        await asyncio.sleep(wait_s)


def _metrics_sampler_tick_interval() -> float:
    raw = os.environ.get("METRICS_SAMPLER_TICK_SEC", "").strip()
    if raw:
        try:
            return max(1.0, min(86400.0, float(raw)))
        except ValueError:
            pass
    return 900.0


async def _run_metrics_sampler_tick() -> Dict[str, Any]:
    """执行一轮 72h(6h)/30d(日更) 多租户作品与粉丝定时采样（异常隔离，失败绝不归零）。"""
    from . import metrics_sampler as _ms
    res = await asyncio.to_thread(_ms.run_metrics_sampling_tick)
    _state["metrics_sampler_last"] = res
    return res


async def _metrics_sampler_loop(interval_s: Optional[float] = None, initial_delay_s: float = 15.0) -> None:
    """后台非阻塞作品/粉丝定时采样循环：冷启动错峰首轮，随后按间隔持续采样。"""
    if initial_delay_s > 0:
        await asyncio.sleep(initial_delay_s)
    while True:
        try:
            await _run_metrics_sampler_tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            _log.warning("[metrics_sampler] 定时采样循环异常（继续运行）: %s: %s", type(exc).__name__, exc)
        wait_s = _metrics_sampler_tick_interval() if interval_s is None else max(0.05, float(interval_s))
        await asyncio.sleep(wait_s)


# Extracted to console/routes/llm_hub.py (re-exported via register_routes)

@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动: 打开数据库 -> 加载设置 -> 启动任务监管器 -> 打开 HTTP 连接池。"""
    _logcfg.install_redact_filter()
    _lock_handle = None
    # SEC-15: 生产环境启动时获取单实例文件互斥锁，防止多实例并发破坏 SQLite
    if not os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("DY_DISABLE_SINGLETON_LOCK"):
        from . import singleton
        _lock_handle = singleton.acquire()
        if not _lock_handle.ok:
            holder = _lock_handle.holder or {}
            if holder.get("pid") == os.getpid():
                # 本进程已在入口 (console.run / desktop) 持有单实例锁，重入安全
                pass
            else:
                raise RuntimeError(
                    f"已有控制台实例在运行 (PID={holder.get('pid')}, 启动时间={holder.get('started_at')})，禁止多实例并发启动！"
                )
    st = get_store()
    await st.start()
    try:
        _recovered_ae = await st.recover_stale_auto_edit_jobs()
        if _recovered_ae:
            logging.getLogger(__name__).warning(
                "[auto_edit] 启动自愈：已将 %d 个上次中断的剪辑任务标记为失败", _recovered_ae
            )
        from .auto_edit import get_autopilot
        _ap = get_autopilot()
        _ap.bind_loop(asyncio.get_running_loop())
        _ap.start_daemon()
    except Exception as exc:
        logging.getLogger(__name__).warning("[auto_edit] 启动自愈失败(不阻断启动): %s", exc)
    sg = Settings(st).load()
    # F2 一次性迁移: 旧默认存值 -> 默认 ON (幂等, 只落库+审计)。
    await sg.migrate_defaults_on_v2()
    # V3 反向迁移: 多租户 SaaS 定位, 把「危险默认」存值拉回安全
    # (allow_write=False / kill_switch=True / mode=draft / comment_ai 关闭)。
    # 与 v2 同构、幂等; 用户自定义值不受影响。
    try:
        _v3 = await sg.migrate_defaults_on_v3()
        if _v3:
            logging.getLogger(__name__).warning(
                "[settings] v3 安全默认值迁移已应用 %d 项: %s",
                len(_v3), ", ".join("%s %s->%s" % (c["path"], c["old"], c["new"])
                                    for c in _v3))
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "[settings] v3 迁移失败(不阻断启动): %s: %s",
            type(exc).__name__, exc)
    sup = get_supervisor()
    sup.cfg = sg
    sup.apply_settings()
    sg.on_change(lambda cfg: sup.apply_settings())
    http = await open_http(max_concurrent=sg.get("scheduler.max_concurrent", 8),
                           max_connections=max(sg.get("scheduler.max_concurrent", 8) * 4, 32))
    _state["store"] = st
    _state["settings"] = sg
    _state["supervisor"] = sup
    _state["http"] = http
    try:
        _DATA_DIR = Path(getattr(st, "path", None) or "console/data").parent.resolve()
    except Exception:
        _DATA_DIR = Path("console/data").resolve()
    _state["_data_dir"] = _DATA_DIR
    # 每个启用账号各自绑定采集器并恢复该账号未停止的任务。
    set_manager(None)
    al = Alerter(st, sg)
    al.webhook_url = (
        str(sg.get("alerts.webhook_url") or "").strip()
        or os.environ.get("DY_ALERTS_WEBHOOK_URL", "").strip()
        or None
    )
    # 规则落库: 重启后仍生效 (此前只在内存, 重启回默认)
    try:
        saved_rules = sg.get("alerts.rules")
        if isinstance(saved_rules, list) and saved_rules:
            al.set_rules(saved_rules)
    except Exception:
        pass
    set_alerter(al)
    _state["alerter"] = al
    default_acct = store().default()
    default_mgr = None
    startup_defaults: Dict[str, Any] = {}
    for acct in store().list():
        if not acct.enabled:
            continue
        if str(getattr(acct, "platform", "douyin") or "douyin").lower() != "douyin":
            continue
        try:
            _c, _a = client_for(acct.account_id)
            mgr = CollectorManager(st, sg, sup, http,
                                   account_id=_a.account_id)
            mgr.alerter = al
            mgr.bind(_c, _a)
            set_manager(mgr)
            if default_acct is not None \
                    and _a.account_id == default_acct.account_id:
                default_mgr = mgr
            try:
                await mgr.restore()
            except Exception:
                pass
            # 每账号优先使用自己的默认房间；未配置的账号只有默认账号
            # 继承全局列表，避免把同一批房间重复挂到所有账号。
            try:
                raw_defaults = sg.get(_default_rooms_key(_a.account_id))
                if raw_defaults is None and default_acct is not None \
                        and _a.account_id == default_acct.account_id:
                    raw_defaults = sg.get("room.default_rooms") or []
                _defaults = normalize_room_ids(raw_defaults or [])
                if _defaults:
                    startup_defaults[_a.account_id] = \
                        await mgr.apply_default_rooms(
                            _defaults, startup=True, remove_missing=False)
            except Exception:
                pass
        except Exception:
            continue
    if default_mgr is not None:
        set_manager(default_mgr)
    ms = all_managers()
    _state["manager"] = default_mgr or (ms[0] if ms else None)
    if startup_defaults:
        _state["default_rooms_startup"] = startup_defaults
    # ---------------- LLM: registry + router (cryptobox/llm_registry/llm_router)
    try:
        from .llm_registry import LLMRegistry
        from .llm_router import LLMRouter, set_router
        from .cryptobox import default_key_path
        keyp = default_key_path()
        lreg = LLMRegistry(st, key_path=keyp,
                           allow_private_base_url=lambda: bool(
                               sg.get("ai.allow_private_base_url", False)))

        async def _on_alert(payload_or_sev, key=None, msg=None, extra=None):
            if isinstance(payload_or_sev, dict):
                sev = str(payload_or_sev.get("severity") or "warn")
                akey = str(payload_or_sev.get("key") or "llm")
                label = str(payload_or_sev.get("label") or akey)
                value = payload_or_sev.get("value")
                detail = payload_or_sev.get("detail")
                detail_dict = (
                    detail if isinstance(detail, dict)
                    else ({"detail": detail} if detail is not None else {})
                )
                item = {
                    "severity": sev,
                    "key": akey,
                    "label": label,
                    "value": value,
                    "detail": detail_dict,
                    "room_id": payload_or_sev.get("room_id") or "llm",
                    "ts": payload_or_sev.get("ts") or time.time(),
                }
            else:
                sev = str(payload_or_sev or "warn")
                akey = str(key or "llm")
                label = akey
                value = msg
                detail_dict = extra if isinstance(extra, dict) else {}
                item = {
                    "severity": sev,
                    "key": akey,
                    "label": label,
                    "value": value,
                    "detail": detail_dict,
                    "room_id": "llm",
                    "ts": time.time(),
                }
            try:
                await st.log_event("llm.alert", {
                    "severity": sev,
                    "key": akey,
                    "label": label,
                    "message": value,
                    "extra": detail_dict,
                })
            except Exception:
                pass
            a = get_alerter()
            if a is not None:
                try:
                    await a.emit(item)
                except Exception:
                    pass

        lrt = LLMRouter(
            lreg,
            max_models=int(sg.get("ai.max_models", 3)),
            max_keys_per_model=int(sg.get("ai.max_keys_per_model", 2)),
            provider_fail_threshold=int(sg.get("ai.provider_fail_threshold", 5)),
            provider_cooldown_s=int(sg.get("ai.provider_cooldown_s", 300)),
            key_cooldown_base_s=int(sg.get("ai.key_cooldown_base_s", 60)),
            key_cooldown_max_s=int(sg.get("ai.key_cooldown_max_s", 1800)),
            request_timeout_s=int(sg.get("ai.request_timeout_s", 120)),
            failover_mode=str(sg.get("ai.failover_mode", "serial")),
            on_alert=_on_alert,
            settings_get=sg.get)
        set_router(lrt)
        _state["llm_reg"] = lreg
        _state["llm_router"] = lrt
        # DeepSeek 网页端适配器（kind=deepseek_web）：与会话表一起初始化。
        try:
            from .deepseek_web.adapter import create_adapter
            _state["ds_web"] = create_adapter(lreg, st, sg.get)
            try:
                await _state["ds_web"].prune(
                    max_rows=int(sg.get("ai.deepseek_max_sessions", 300) or 300),
                    ttl_days=float(sg.get("ai.deepseek_session_ttl_days", 30) or 30))
            except Exception:
                pass
        except Exception:
            _state["ds_web"] = None
        from .routes.llm_hub import _ensure_default_deepseek_proxy, _llm_probe_loop
        _state["_probe_task"] = asyncio.create_task(_llm_probe_loop(lreg, lrt))
        await _ensure_default_deepseek_proxy(lreg)
        # 默认初始化 AI 反代统一聚合出口（免 API Key / 免 Base URL，聚合 Claude + Mistral + DeepSeek）
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                from .ai_proxy_unified import activate_unified_outlet
                await activate_unified_outlet(
                    lreg,
                    uid="admin",
                    is_admin=True,
                    ds_web=_state.get("ds_web"),
                    sync_all_models=True,
                    live_probe=False,
                )
            except Exception as _ue:
                logging.getLogger(__name__).warning("[llm] auto activate unified_ai_proxy failed: %s", _ue)
        # P3-b: AI 分析器 + 可选定时任务
        from .ai_analyze import AIAnalyzer, Scheduler as AIScheduler
        from .llm_router import get_router
        az = AIAnalyzer(st, sg, get_router)
        asched = AIScheduler(lambda: _state.get("ai_analyzer"), sg)
        _state["ai_analyzer"] = az
        _state["ai_scheduler"] = asched
        await asched.start()
        # 评论 AI + Web 助手（都只通过 router 调模型）
        try:
            from .comment_ai import CommentAI
            from .ai_chat import AIChat

            async def _ca_aw(account_id: str):
                ac, _c, _a = await _aw(account_id)
                return ac

            ca = CommentAI(st, sg, lambda: _state.get("llm_router"), _ca_aw)
            chat_ai = AIChat(st, sg, lambda: _state.get("llm_router"))
            _state["comment_ai"] = ca
            _state["ai_chat"] = chat_ai
            stop_ev = asyncio.Event()
            _state["comment_ai_stop"] = stop_ev
            _state["comment_ai_task"] = asyncio.create_task(
                ca.run_forever(
                    lambda: [
                        a.account_id
                        for a in store().list()
                        if a.enabled and _account_platform(a) == "douyin"
                    ],
                    stop_ev))
        except Exception:
            _state["comment_ai"] = None
            _state["ai_chat"] = None
        # 获客雷达 + AI 外呼机器人
        try:
            _state["lead_radar"] = _build_lead_radar(st, sg)
        except Exception:
            _state["lead_radar"] = None
        try:
            from .outbound_bot import OutboundBotService
            _state["outbound_bot"] = OutboundBotService(
                st, sg, lambda: _state.get("llm_router")
            )
        except Exception:
            _state["outbound_bot"] = None
    except Exception:
        set_router(None)
    # ---------------- P4: 插件框架 (事件总线 + 插件宿主)
    try:
        from .plugin_host import PluginManager, PluginError
        from .routes.plugins_hub import (
            _LEGACY_PLUGIN_IDS,
            _OFFICIAL_SUITE_IDS,
            _plugin_http_getter,
            _seed_official_market_reviews,
        )
        bus = EventBus(
            maxlen=int(sg.get("plugins.event_buffer", 500) or 500),
            record_unwatched=bool(sg.get("plugins.record_unwatched_events",
                                         False)))
        set_bus(bus)
        _state["plugin_bus"] = bus
        pm = PluginManager(st, sg, bus, sup,
                           http_getter=_plugin_http_getter,
                           llm_getter=lambda: _state.get("llm_router"))
        _state["plugin_manager"] = pm
        # 受监管任务 (采集房间 / 插件 / 定时分析) 的状态变化也发事件
        sup.on_state = _on_task_state
        try:
            await st.purge_legacy_plugins(tuple(_LEGACY_PLUGIN_IDS))
        except Exception:
            pass
        try:
            prev_db_states = pm._db_states()
            for pid in _OFFICIAL_SUITE_IDS:
                if not pm.installer_owner_of(pid):
                    pm.set_pending_owner(pid, "admin")
            await pm.restore()
            # 首次整合后的官方套件：若此前未被管理员显式停用 (state != "disabled")，默认自动启用
            for pid in _OFFICIAL_SUITE_IDS:
                rec = pm.get_record(pid)
                if rec is not None and not rec.installer_owner:
                    pm.set_installer_owner(pid, "admin")
                    try:
                        await pm._persist(rec, rec.state)
                    except Exception:
                        pass
                if rec is not None and not rec.enabled and prev_db_states.get(pid) != "disabled":
                    try:
                        await pm.enable(pid)
                    except Exception:
                        pass
            await _seed_official_market_reviews(st, sg)
        except Exception:
            pass
    except Exception:
        _state["plugin_manager"] = None
    from .routes.collector_schedule import _maintenance_loop, _schedule_loop
    _state["schedule_task"] = asyncio.create_task(_schedule_loop())
    # 数据治理: 聚合 (room_1m) + 清理 (prune)。之前两者都没有调用点,
    # 导致聚合表永远是死的、原始数据无限增长。详见 _maintenance_loop。
    _state["maintenance_task"] = asyncio.create_task(_maintenance_loop())
    # 直播录像器: 自动跟随「采集房间」监控列表，自行管理 ffmpeg 子进程。
    try:
        from .live_recorder import LiveRecorder, set_recorder
        _rec = LiveRecorder(st, sg)
        set_recorder(_rec)
        _rec.start()
        _state["recorder"] = _rec
    except Exception:
        _state["recorder"] = None
    # 关注主播：开播检测 → 自动录制 + 加入监控。
    try:
        from .live_follow import FollowManager, set_follow
        _fol = FollowManager(st, sg)
        set_follow(_fol)
        _fol.start()
        _state["follow"] = _fol
    except Exception:
        _state["follow"] = None
    # 直播人气榜：启动即预热轮询，不需要等用户切到页面才加载。
    try:
        from .live_rank import get_hub
        _rank = get_hub()
        await _rank.ensure_started()
        _state["live_rank"] = _rank
    except Exception:
        _state["live_rank"] = None
    # 大肥鱼宿主（8017）：随本项目起停；失败只告警，绝不阻断 8848 启动。
    _state["live_host"] = None
    if os.environ.get("DY_CONSOLE_NO_BRIDGE") != "1":
        try:
            from .live_bridge import get_host
            _lhost = get_host()
            _lhs = await asyncio.wait_for(
                asyncio.to_thread(_lhost.ensure), timeout=10.0)
            _state["live_host"] = _lhost
            logging.getLogger(__name__).info(
                "live_bridge: 宿主已就绪 state=%s port=%s external=%s",
                _lhs.state, _lhs.port, _lhs.external)
        except Exception as exc:                            # noqa: BLE001
            _state["live_host"] = None
            logging.getLogger(__name__).warning(
                "live_bridge: 启动失败（不阻断本项目）: %s: %s",
                type(exc).__name__, exc)

    # AI 反代网关随项目自动启动（后台非阻塞，且严格遵守「0 账号不启动」红线）
    try:
        from . import proxy_tasks as _ptasks
        _cleaned_pt = await _ptasks.mark_stale_running_tasks_interrupted()
        if _cleaned_pt:
            logging.getLogger(__name__).info(
                "ai_proxy_tasks: 已自动收敛 %d 条重启前残留的进行中任务", _cleaned_pt
            )
    except Exception:
        pass
    _state["ai_proxy_autostart_task"] = None
    if os.environ.get("DY_CONSOLE_NO_AI_PROXY_AUTOSTART") != "1":
        async def _auto_start_ai_proxies() -> None:
            try:
                pm_ref = _state.get("plugin_manager")
                if pm_ref is not None:
                    rec = pm_ref.get_record("ai.proxy.hub")
                    if rec is not None and not rec.enabled:
                        logging.getLogger(__name__).info(
                            "ai_proxy_autostart: ai.proxy.hub 插件已停用，跳过自启"
                        )
                        return
                from .ai_proxy_manager import auto_start_bound_proxies as _auto_start_proxies
                res = await _auto_start_proxies()
                logging.getLogger(__name__).info("ai_proxy_autostart 完成: %s", res)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logging.getLogger(__name__).warning(
                    "ai_proxy_autostart 异常（不阻断主服务）: %s: %s",
                    type(exc).__name__, exc,
                )

        _state["ai_proxy_autostart_task"] = asyncio.create_task(_auto_start_ai_proxies())

    # 发布作业周期守护巡检接入 TaskSupervisor（启动异步首轮对账 + 定时巡检，失败绝不阻断启动）
    if os.environ.get("DY_CONSOLE_NO_PUBLISH_GUARDIAN") != "1":
        try:
            sup.spawn("publish_jobs.guardian", _publish_jobs_guardian_loop, timeout=0)
        except Exception as exc:  # noqa: BLE001
            _log.warning("publish_jobs.guardian 注册失败（不阻断主服务）: %s: %s", type(exc).__name__, exc)

    # 72h(6h)/30d(日更) 多租户作品与粉丝定时采样接入 TaskSupervisor（错峰非阻塞，失败绝不阻断启动）
    if os.environ.get("DY_CONSOLE_NO_METRICS_SAMPLER") != "1":
        try:
            sup.spawn("metrics.sampler", _metrics_sampler_loop, timeout=0)
        except Exception as exc:  # noqa: BLE001
            _log.warning("metrics.sampler 注册失败（不阻断主服务）: %s: %s", type(exc).__name__, exc)

    yield
    try:
        try:
            from .auto_edit.concat_bridge import get_concat_sidecar
            get_concat_sidecar().stop()
        except Exception:
            pass
        for _tkey in ("ai_proxy_autostart_task", "schedule_task", "maintenance_task", "_probe_task"):
            try:
                _t = _state.pop(_tkey, None)
                if _t is not None:
                    _t.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await _t
            except Exception:
                pass
        _fol = _state.get("follow")
        if _fol is not None:
            try:
                await _fol.stop()
            except Exception:
                pass
        _rec = _state.get("recorder")
        if _rec is not None:
            try:
                await _rec.stop()
            except Exception:
                pass
        _rank = _state.get("live_rank")
        if _rank is not None:
            try:
                await _rank.stop()
            except (Exception, asyncio.CancelledError):
                pass
        try:
            from . import live_push as _lp
            await asyncio.to_thread(_lp.get_service().stop)
        except Exception:
            pass
        for m in all_managers():
            try:
                await m.stop_all(preserve_tasks=True)
            except (Exception, asyncio.CancelledError):
                pass
        pm = _state.get("plugin_manager")
        if pm is not None:
            try:
                await pm.stop_all()
            except (Exception, asyncio.CancelledError):
                pass
        try:
            from .ai_proxy_manager import shutdown_all as _shutdown_ai_proxies
            await _shutdown_ai_proxies()
        except (Exception, asyncio.CancelledError):
            pass
        try:
            await sup.stop_all()
        except (Exception, asyncio.CancelledError):
            pass
        try:
            await LiveHub.stop_all_hubs()
        except Exception:
            pass
        try:
            from . import live_thumb as _thumb
            if hasattr(_thumb, "all_feeds"):
                for _feed in _thumb.all_feeds():
                    try:
                        await _feed.stop()
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            from . import live_browser
            await live_browser.shutdown()
        except Exception:
            pass
        try:
            from . import douyin_browser_channel as _dbc
            await _dbc.get_manager().close_all()
        except Exception:
            pass
        # 大肥鱼宿主（8017）：external 实例不接管，managed 实例在此停掉。
        _lhost = _state.get("live_host")
        if _lhost is not None:
            try:
                await asyncio.wait_for(asyncio.to_thread(_lhost.stop), timeout=10.0)
            except Exception as exc:                        # noqa: BLE001
                logging.getLogger(__name__).warning(
                    "live_bridge: 关闭失败: %s: %s", type(exc).__name__, exc)
        try:
            from . import im_ws as _imws
            await asyncio.to_thread(_imws.stop_all_clients)
        except Exception:
            pass
        try:
            from . import verify_official as _vo
            _vo.stop_all_official_hosts()
        except Exception:
            pass
        try:
            set_manager(None)
            _state.pop("manager", None)
        except Exception:
            pass
        try:
            az = _state.get("ai_scheduler")
            if az is not None:
                await az.stop()
        except Exception:
            pass
        try:
            ev = _state.get("comment_ai_stop")
            if ev is not None:
                ev.set()
            t = _state.get("comment_ai_task")
            if t is not None:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await t
        except Exception:
            pass
        try:
            ds = _state.get("ds_web")
            if ds is not None:
                ds.close()
        except Exception:
            pass
    finally:
        try:
            _lrt = _state.get("llm_router")
            if _lrt is not None and hasattr(_lrt, "close"):
                await _lrt.close()
        except Exception:
            pass
        try:
            from . import websearch as _ws
            if hasattr(_ws, "get_searcher"):
                _srch = _ws.get_searcher()
                if _srch is not None and hasattr(_srch, "close"):
                    await _srch.close()
        except Exception:
            pass
        for _cleanup in (st.flush, close_http, st.close):
            try:
                await _cleanup()
            except Exception:
                pass
        if _lock_handle is not None and _lock_handle.ok:
            try:
                _lock_handle.release()
            except Exception:
                pass


app = FastAPI(title="Douyin Console API", version="0.2.0", lifespan=lifespan)


# IM 上游错误统一转 502，避免 sync/conversations 直接 500 刷屏。
try:
    from .im import IMError as _IMError

    @app.exception_handler(_IMError)
    async def _im_error_handler(request: Request, exc: Exception) -> JSONResponse:
        msg = str(exc)
        hint = ("当前网页登录态不被 IM HTTP 接口接受（unexepcted session length）。"
                "本地已同步的会话/消息仍可查看；可点「启动实时收信」接收新私信。"
                "如需拉取历史，请在「账号」页点「从 PC 客户端导入」，"
                "或换一个 IM 会话有效的账号。")
        known = ("unexepcted session length" in msg
                 or "{14: 99}" in msg or "{14:99}" in msg)
        # sync / sync_conversation 用 200 + ok:false 软提示，避免前端红框刷屏；
        # 其它 IM 接口仍用 502，便于调用方区分。
        soft = known and (request.url.path.endswith("/sync")
                          or "/sync_conversation" in request.url.path)
        body = {
            "code": "im_session_invalid" if known else "im_upstream_error",
            "detail": "IM 接口失败: %s" % msg,
            "error": msg,
            "hint": hint,
        }
        if soft:
            body["ok"] = False
        return JSONResponse(status_code=200 if soft else 502, content=body)
except Exception:
    pass
# 直播人气榜：独立的 APIRouter；Hub 懒启动，不碰主 lifespan。

@app.exception_handler(HTTPException)
async def _cf_aware_http_exception_handler(request: Request, exc: HTTPException):
    status_code = exc.status_code
    # Behind Cloudflare, 502 Bad Gateway is intercepted and replaced with plain text 'error code: 502'.
    # Translate 502 to 422 for Cloudflare requests so clients get full structured JSON details.
    if status_code == 502 and ("cf-ray" in request.headers or "cf-connecting-ip" in request.headers):
        status_code = 422
    headers = getattr(exc, "headers", None)
    if headers:
        return JSONResponse({"detail": exc.detail}, status_code=status_code, headers=headers)
    return JSONResponse({"detail": exc.detail}, status_code=status_code)


@app.exception_handler(PermissionError)
async def _permission_error_handler(request: Request, exc: PermissionError):
    """兜底拦截所有未显式捕获的 PermissionError（如 client_for 跨租户拦截），统一回 403。"""
    return JSONResponse(
        {"detail": str(exc) or "无权执行此操作"},
        status_code=403,
    )

app.include_router(live_rank_router)
# 直播直推：推流地址解析 + ffmpeg 起停（无账号上下文）。
app.include_router(live_push_router)
# 推流画面控制：背景/锁定/鼠标隐藏/画面重载（状态仅进程内存）。
app.include_router(live_cast_router)


# Extracted to console/routes/plugins_hub.py (re-exported via register_routes)


def _on_task_state(rec, state: str) -> None:
    """把受监管任务的状态变化接到事件总线 (插件可挂钩采集房间/插件自身)。"""
    emit_event("task.state",
               {"task": rec.name, "state": state, "restarts": rec.restarts,
                "last_error": rec.last_error},
               source="scheduler")


def _store() -> Any:
    s = _state.get("store")
    if s is None:
        s = get_store()
        _state["store"] = s
    return s


def _settings() -> Settings:
    s = _state.get("settings")
    if s is None:
        s = Settings(_store()).load()
        _state["settings"] = s
        # 让 HTTP 层能读到「设置里的全局 User-Agent」（collection.user_agent）
        try:
            from .http import set_global_ua_provider
            set_global_ua_provider(
                lambda: str(s.get("collection.user_agent", "") or ""))
        except Exception:
            pass
    return s


def _sup() -> Any:
    s = _state.get("supervisor")
    if s is None:
        s = get_supervisor()
        _state["supervisor"] = s
    return s


# ---------------- 租户数据隔离 (数据层收口) ----------------
#
# Store 是**进程级单例**, 而租户身份是**请求级**的。所以每个请求必须
# 显式设置一次租户上下文, 并在响应后清掉 —— 否则上一个请求的租户会
# 泄漏给下一个请求 (典型症状: A 租户看到 B 租户的数据)。
#
# 过滤在 Store.query()/query_one() 里统一施加:
#   * 带 owner_id 列的表 → owner_id = ?
#   * 带 account_id 列的表 → account_id IN (本租户的账号)
#   * 该租户名下没有账号 → 返回空集 (不是全量)
# 详见 console/store.py 的 TenantScope / _rewrite_tenant_sql。
#
# ⚠ 注册顺序 (2026-11-06 审计 P0-1 修正): Starlette 的 add_middleware 是
# insert(0) —— **后注册者位于最外层、最先执行**, 注册顺序与执行顺序相反。
# 本中间件必须**先于** TokenAuthMiddleware 注册, 执行期才会位于鉴权内层,
# 拿到已认证的租户身份。历史上注释声称"在 TokenAuth 之后注册 → 跑在鉴权
# 之后", 实际却成了最外层最先执行: 此时 current_user_var 还没写入, 兜底
# 逻辑把每个请求都当 admin, 租户改写器对 admin 全量放行 → 隔离整体失效。
# 注册顺序下方另有模块级自检, 调整顺序时直接启动失败, 不静默回退。
class TenantScopeMiddleware:
    """按当前请求的租户身份, 设置/清除 Store 的租户上下文。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            # websocket 等非 http scope 不做租户改写 (无请求级 owner 可言)。
            # 安全性由外层 TokenAuthMiddleware 兜住: auth.py P3-20 (2026-11-06)
            # 对 websocket 握手**显式拒绝** (close code 1008), 全库当前零 WS
            # 端点 —— 这里不存在 "WS 绕过租户隔离直通业务层" 的路径。
            await self.app(scope, receive, send)
            return
        st = _state.get("store")
        try:
            owner_id, is_admin = _tenant_scope()
            if st is not None:
                from .store import TenantScope
                try:
                    accs = store().list(owner_id=owner_id, is_admin=is_admin)
                except Exception:
                    accs = []
                st.set_tenant_scope(TenantScope(
                    account_ids=tuple(a.account_id for a in accs),
                    owner_id=owner_id,
                    is_admin=is_admin,
                ))
        except Exception:
            # 拿不到租户身份时按"无租户"处理: 不过滤会泄露, 宁可报错。
            # 这里 set **空租户**而不是清空 —— 清空后该请求若继续查询会
            # 退回"无上下文=全量放行"的旧语义; 空租户则带租户列的表一律
            # 返回空集 (fail-closed)。ContextVar 本身按请求隔离, 异常请求
            # 的悬挂值会随 context 销毁, 危害有限, 这是显式的纵深防御姿态。
            if st is not None:
                try:
                    from .store import TenantScope as _EmptyTS
                    st.set_tenant_scope(_EmptyTS(
                        account_ids=(), owner_id="", is_admin=False))
                except Exception:
                    pass
            raise
        try:
            await self.app(scope, receive, send)
        finally:
            # 必须清掉 —— 下个请求的租户不能沿用本次的
            if st is not None:
                try:
                    st.clear_tenant_scope()
                except Exception:
                    pass


# HD-04: 全局请求体大小限制中间件 (默认限制 10MB)
class RequestBodyLimitMiddleware:
    def __init__(self, app: Any, max_bytes: int = 10 * 1024 * 1024):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # 媒体素材库大视频直传通道单独放宽至 210MB（预留 200MB 视频 + multipart 表单头开销）；其余接口保持 10MB 上限
        path = scope.get("path", "")
        effective_max = (
            210 * 1024 * 1024 if path == "/api/media_assets/upload_raw" else self.max_bytes
        )

        headers = dict(scope.get("headers", []))
        cl = headers.get(b"content-length")
        if cl:
            try:
                if int(cl) > effective_max:
                    await self._send_413(send)
                    return
            except ValueError:
                pass

        bytes_received = 0
        async def limited_receive():
            nonlocal bytes_received
            message = await receive()
            if message["type"] == "http.request":
                bytes_received += len(message.get("body", b""))
                if bytes_received > effective_max:
                    from starlette.exceptions import HTTPException as StarletteHTTPException
                    raise StarletteHTTPException(status_code=413, detail="请求体超出大小限制")
            return message

        try:
            await self.app(scope, limited_receive, send)
        except Exception as exc:
            if getattr(exc, "status_code", None) == 413:
                await self._send_413(send)
            else:
                raise

    async def _send_413(self, send: Any) -> None:
        from starlette.responses import JSONResponse
        res = JSONResponse({"detail": "请求体超出大小限制 (最大 10MB)"}, status_code=413)
        await res(scope={"type": "http"}, receive=None, send=send)


class SecurityHeadersMiddleware:
    """MED-05: 统一注入安全 HTTP 响应头（纯 ASGI，对 SSE/流式响应零包装）。"""

    _HEADERS = (
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"SAMEORIGIN"),
        (b"referrer-policy", b"strict-origin-when-cross-origin"),
        (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
        (
            b"content-security-policy",
            b"default-src 'self'; script-src 'self' 'unsafe-inline'; "
            b"style-src 'self' 'unsafe-inline'; img-src 'self' https: data: blob:; "
            b"media-src 'self' https: blob:; connect-src 'self' ws: wss:; "
            b"frame-src 'self' https://*.douyin.com https://*.bytedance.com https://*.snssdk.com https://*.zijieapi.com http://127.0.0.1:8017; "
            b"frame-ancestors 'self'; base-uri 'self'; object-src 'none'",
        ),
    )

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        async def _send_with_headers(message: dict) -> None:
            if message.get("type") == "http.response.start":
                hdrs = list(message.get("headers") or [])
                existing = {k.lower() for k, _ in hdrs}
                for k, v in self._HEADERS:
                    if k not in existing:
                        hdrs.append((k, v))
                message = {**message, "headers": hdrs}
            await send(message)

        await self.app(scope, receive, _send_with_headers)


from .api_crypto import ApiCryptoMiddleware, get_crypto_manager

# 执行顺序 = user_middleware 列表顺序 (add_middleware 是 insert(0): 后注册
# 者插到列表头部 → 列表头是外层、最先执行; 列表顺序 = 执行顺序 = 注册顺序
# 的**逆序**)。按执行顺序 SecurityHeaders → CORS → RequestBodyLimit → TokenAuth → ApiCrypto → TenantScope 排布:
# TokenAuth 在 ApiCrypto 外层：受保护路由未鉴权直接 401 短路，杜绝认证前 RSA-2048 CPU DoS；
# 公开路由（如 /api/auth/login）放行进入 ApiCrypto 完成端到端加解密。
app.add_middleware(TenantScopeMiddleware)      # 先注册 → 列表尾 → 最内层

# 全量端到端混合解密/加密中间件 (位于 TokenAuth 内层、TenantScope 外层)
app.add_middleware(ApiCryptoMiddleware)

# Token 鉴权 (阶段1-③): 仅检查 HTTP 头/路径/查询串，位于 ApiCrypto 外层拦截未认证流量
app.add_middleware(TokenAuthMiddleware)

# HD-04: 请求体大小限制中间件位于 CORS 内层、TokenAuth 外层
app.add_middleware(RequestBodyLimitMiddleware)

app.add_middleware(
    CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
)

# MED-05: 安全响应头中间件位于最外层，覆盖全部 HTTP 响应（含 401/403/413/429/静态页）
app.add_middleware(SecurityHeadersMiddleware)

# 模块级自检: user_middleware 列表顺序 = 执行顺序
_mw_order = [mw.cls for mw in app.user_middleware]
for _mw_name, _mw_cls in (
        ("TenantScopeMiddleware", TenantScopeMiddleware),
        ("ApiCryptoMiddleware", ApiCryptoMiddleware),
        ("TokenAuthMiddleware", TokenAuthMiddleware),
        ("RequestBodyLimitMiddleware", RequestBodyLimitMiddleware),
        ("CORSMiddleware", CORSMiddleware),
        ("SecurityHeadersMiddleware", SecurityHeadersMiddleware)):
    _mw_count = _mw_order.count(_mw_cls)
    if _mw_count != 1:  # pragma: no cover - 重复注册时立即暴露
        raise RuntimeError(
            "中间件重复注册: %s 在 app.user_middleware 中出现 %d 次, 必须"
            "恰好 1 次 —— add_middleware 是 insert(0), 重复注册会让中间件"
            "在请求链上执行多遍" % (_mw_name, _mw_count))
try:
    _idx_scope = _mw_order.index(TenantScopeMiddleware)
    _idx_crypto = _mw_order.index(ApiCryptoMiddleware)
    _idx_auth = _mw_order.index(TokenAuthMiddleware)
    _idx_body = _mw_order.index(RequestBodyLimitMiddleware)
    _idx_cors = _mw_order.index(CORSMiddleware)
    _idx_sec = _mw_order.index(SecurityHeadersMiddleware)
except ValueError as _e:  # pragma: no cover - 注册遗漏时立即暴露
    raise RuntimeError("中间件注册缺失, 顺序自检失败: %s" % _e) from _e
if not (_idx_sec < _idx_cors < _idx_body < _idx_auth < _idx_crypto < _idx_scope):  # pragma: no cover
    raise RuntimeError(
        "中间件执行顺序错误 (Sec@%d CORS@%d Body@%d TokenAuth@%d Crypto@%d TenantScope@%d): 必须"
        "按注册顺序 TenantScope → ApiCrypto → TokenAuth → RequestBodyLimit → CORS → SecurityHeaders"
        % (_idx_sec, _idx_cors, _idx_body, _idx_auth, _idx_crypto, _idx_scope))


# ---------------- P1: 用户侧批量采集 ----------------

_PLATFORM_LABELS: Dict[str, str] = {
    "douyin": "抖音",
    "xiaohongshu": "小红书",
    "bilibili": "B站",
    "kuaishou": "快手",
    "channels": "视频号",
}


def _account_platform(a: Any) -> str:
    return str(getattr(a, "platform", "douyin") or "douyin").strip().lower() or "douyin"


def _platform_label(plat: str) -> str:
    p = str(plat or "douyin").strip().lower() or "douyin"
    return _PLATFORM_LABELS.get(p, p)


def _safe_stat_int(v: Any) -> int:
    try:
        if isinstance(v, bool) or v is None or v == "":
            return 0
        return int(v)
    except (TypeError, ValueError):
        return 0


def _account_basic_identity(a: Any) -> Dict[str, Any]:
    """从托管账号本地持久化的 profile 中提取基础身份信息（不触发抖音签名请求）。"""
    raw_prof = getattr(a, "profile", None)
    prof = dict(raw_prof) if isinstance(raw_prof, dict) else {}
    return {
        "uid": str(prof.get("uid") or prof.get("user_id") or prof.get("red_id") or ""),
        "sec_uid": str(prof.get("sec_uid") or ""),
        "nickname": str(prof.get("nickname") or getattr(a, "label", "") or ""),
        "avatar": str(prof.get("avatar") or prof.get("avatar_url") or ""),
        "desc": str(prof.get("desc") or prof.get("signature") or prof.get("sign") or ""),
        "platform": _account_platform(a),
        "aweme_count": _safe_stat_int(prof.get("aweme_count") or prof.get("notes_count")),
        "follower_count": _safe_stat_int(prof.get("follower_count") or prof.get("fans")),
        "following_count": _safe_stat_int(prof.get("following_count") or prof.get("follows")),
        "collect_count": _safe_stat_int(prof.get("collect_count")),
        "watchlater_count": 0,
    }


def _peek_account(account_id: Optional[str] = None):
    """按与 client_for 一致的租户隔离规则解析目标账号对象，但不构造协议客户端。"""
    from .auth import current_user_var, get_current_user, in_http_request_var
    raw_ctx = current_user_var.get()
    in_http = in_http_request_var.get()
    u = get_current_user()
    is_admin = (u.get("role") == "admin")
    user_id = (u.get("id") or "").strip()
    st = store()
    if not user_id:
        if raw_ctx is not None or in_http:
            raise HTTPException(status_code=403, detail="未登录，无权使用任何托管账号")
        try:
            a = st.get(account_id) if account_id else st.default(is_admin=True)
        except KeyError:
            raise HTTPException(status_code=409,
                                detail="账号不存在或已重新登录，请刷新账号列表后重试")
    else:
        if account_id:
            try:
                a = st.get(account_id)
            except KeyError:
                raise HTTPException(status_code=409,
                                    detail="账号不存在或已重新登录，请刷新账号列表后重试")
            if not is_admin and (getattr(a, "owner_id", "admin") or "admin") != user_id:
                raise HTTPException(status_code=403, detail="无权使用此账号: %s" % account_id)
        else:
            a = st.default(owner_id=user_id, is_admin=is_admin)
    if a is None:
        raise HTTPException(status_code=409, detail="尚未导入任何可用账号, 请先在「账号」页导入 Cookie")
    return a


async def _aw(account_id: Optional[str] = None):
    try:
        try:
            c, a = client_for(account_id, platform="douyin")
        except TypeError:
            # 兼容测试桩中未声明 platform 关键字参数的简化 client_for
            c, a = client_for(account_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        # 空账号库(尚未导入/已重登清空)是"诚实降级"场景, 必须回到 409
        # dependency_missing, 各页面按提示引导扫码, 而不是裸 500。
        raise HTTPException(status_code=409, detail=str(e))
    except PermissionError as e:
        # 租户隔离: client_for 对非本租户账号抛 PermissionError。
        # 必须显式接住并转 403 —— 否则它会一路冒泡成 500, 前端只看到
        # "服务异常", 而真实原因是越权。跨租户操作应当明确拒绝。
        raise HTTPException(status_code=403, detail=str(e))
    except KeyError:
        # 重新扫码后 account_id 会变；前端 localStorage 可能还拿着旧 id。
        # 返回 409 让人/前端知道要刷新账号列表，而不是 500 KeyError。
        raise HTTPException(status_code=409,
                            detail="账号不存在或已重新登录，请刷新账号列表后重试")
    plat = _account_platform(a)
    if plat != "douyin":
        raise HTTPException(
            status_code=400,
            detail=f"账号 {getattr(a, 'account_id', '')} 属于{_platform_label(plat)}平台，该接口仅支持抖音账号",
        )
    h = _state.get("http") or get_http()
    limiter = await _sup().limiters.get(a.account_id)
    return awamod.make(c, a, http=h, limiter=limiter, store=_store()), c, a


def _upstream_status(resp: Any) -> str:
    """上游状态摘要: ok / error / error:<code> / empty / unknown。"""
    if not isinstance(resp, dict):
        return "unknown"
    if resp.get("ok") is False:
        return "error"
    sc = resp.get("status_code")
    if sc not in (None, 0):
        return "error:%s" % sc
    return "ok" if resp else "empty"


def _match_brief(match: Any) -> Dict[str, Any]:
    """LinkMatch -> 可序列化识别摘要 (matched/chosen/reason)。"""
    matched = getattr(match, "matched", ()) or ()
    chosen = getattr(match, "chosen", None)
    return {
        "matched": [{"kind": c.kind, "value": c.value,
                     "source": c.source, "field": c.field} for c in matched],
        "chosen": (None if chosen is None else
                   {"kind": chosen.kind, "value": chosen.value,
                    "source": chosen.source, "field": chosen.field}),
        "reason": str(getattr(match, "reason", "") or "unknown_input"),
    }


def _match_target(raw: str, entry: str = "aweme",
                  expand: Any = None) -> Any:
    """统一层识别入口 (纯本地, 仅在注入 ``expand`` 且命中短链域时外呼一次)。

    任何异常都降级为 ``None``, 由调用方按"未识别"处理, 不裸抛。
    """
    try:
        from console.target_resolve import resolve_one
        return resolve_one(str(raw or "").strip(), entry, expand=expand)
    except Exception:                                     # noqa: BLE001
        return None


def _resolve_diag(target: str, resp: Any = None,
                  entry: str = "user") -> Dict[str, Any]:
    """用户侧识别诊断 (只增字段): matched/chosen/reason/upstream_status。

    用户入口**不注入** expand —— 主页链接识别零外呼 (P0-10 验收口径)。
    """
    brief = _match_brief(_match_target(target, entry))
    up = ""
    rc = ""
    if isinstance(resp, dict):
        up = str(resp.get("upstream_status") or "")
        rc = str(resp.get("reason_code") or "")
    brief["upstream_status"] = up or _upstream_status(resp)
    if rc:
        brief["reason_code"] = rc
    return brief


# Extracted to console/routes/user_batch.py (re-exported via register_routes)

# Extracted to console/routes/discover_me.py (re-exported via register_routes)

# Extracted to console/routes/comment_ai_routes.py (re-exported via register_routes)

def _build_lead_radar(st: Any, sg: Any) -> Any:
    import inspect
    from .lead_radar import LeadRadarService

    async def _lr_aw(account_id: str):
        ac, _c, _a = await _aw(account_id)
        return ac

    sig = inspect.signature(LeadRadarService)
    params = [
        p for p in sig.parameters.values()
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind == p.VAR_POSITIONAL for p in sig.parameters.values())
    if has_varargs or len(params) >= 4:
        return LeadRadarService(st, sg, lambda: _state.get("llm_router"), _lr_aw)
    if len(params) == 3:
        return LeadRadarService(st, sg, lambda: _state.get("llm_router"))
    if len(params) == 2:
        return LeadRadarService(st, sg)
    return LeadRadarService(st)


def _lead_radar():
    svc = _state.get("lead_radar")
    if svc is None:
        try:
            svc = _build_lead_radar(_store(), _settings())
            _state["lead_radar"] = svc
        except Exception as exc:
            raise HTTPException(status_code=409, detail=f"获客雷达未就绪: {exc}") from None
    return svc


def _outbound_bot():
    svc = _state.get("outbound_bot")
    if svc is None:
        from .outbound_bot import OutboundBotService
        svc = OutboundBotService(_store(), _settings(), lambda: _state.get("llm_router"))
        _state["outbound_bot"] = svc
    return svc


# Extracted to console/routes/comment_ai_routes.py (re-exported via register_routes)



def _tenant_scope() -> Tuple[str, bool]:
    """当前请求的 (owner_id, is_admin)。无身份时 fail-closed 返回空租户。

    直接读 ``auth.current_user_var`` ContextVar, 不经
    ``auth.get_current_user()``。2026-11-06 审计 P1-2 修复后,
    ``get_current_user()`` 无上下文时已改为返回**匿名身份**
    (``auth.ANONYMOUS_USER``, id="" / role="anonymous", fail-closed) ——
    旧实现回退 admin (fail-open) 的语义已不存在, 但租户链路仍坚持直读
    ContextVar: 本函数必须对「未写入身份」与「身份是匿名」同样按空租户
    处理, 不依赖上游的具体兜底实现。

    无身份时返回 ``("", False)`` 空租户: 改写器对带 owner_id 的表注入
    ``owner_id = ''`` (匹配不到任何行)、对带 account_id 的表注入空集条件
    → 整个请求 fail-closed, 不泄露任何租户数据。同理, 有身份但 id 为空
    的异常用户也按空租户处理 (原实现 ``id or "admin"`` 会把空 id 提权成
    admin, 一并修正)。
    """
    from .auth import current_user_var
    u = current_user_var.get()
    if u and isinstance(u, dict):
        is_admin = (u.get("role") == "admin")
        return (str(u.get("id") or ""), is_admin)
    return ("", False)


def _account_or_409(account_id: Optional[str] = None):
    """按当前租户解析账号。跨租户访问一律 403,不做静默降级。

    这是全站账号解析的统一收口: 36 处调用点共享此处的租户边界,
    新增端点只要走这个函数就自动受保护。
    """
    owner_id, is_admin = _tenant_scope()
    try:
        if account_id:
            a = store().get(account_id)
            if not is_admin and (getattr(a, "owner_id", "admin") or "admin") != owner_id:
                raise HTTPException(status_code=403,
                                    detail="无权操作其他租户的账号")
        else:
            a = store().default(owner_id=owner_id, is_admin=is_admin)
    except KeyError:
        raise HTTPException(status_code=404, detail="账号不存在: %s" % account_id)
    if a is None:
        raise HTTPException(status_code=409, detail="没有可用账号")
    if not a.enabled:
        raise HTTPException(status_code=409, detail="账号已禁用: %s" % a.account_id)
    return a


def _mgr(account_id: Optional[str] = None):
    a = _account_or_409(account_id)
    m = get_manager(a.account_id)
    if m is None or m.client is None:
        raise HTTPException(status_code=409, detail="采集器未绑定账号: %s"
                            % a.account_id)
    return m


def _acct_setting_path(prefix: str, account_id: str) -> str:
    return "%s.accounts.%s" % (prefix, account_id)


def _default_rooms_key(account_id: str) -> str:
    return "%s.default_rooms" % _acct_setting_path("room", account_id)


def _default_rooms_ids(account_id: str) -> List[str]:
    sg = _settings()
    raw = sg.get(_default_rooms_key(account_id))
    if raw is None:
        raw = sg.get("room.default_rooms") or []
    return normalize_room_ids(raw or [])

# Extracted to console/routes/collector_schedule.py (re-exported via register_routes)

# Extracted to console/routes/llm_hub.py (re-exported via register_routes)



def _im_account_cookies(acct) -> tuple:
    """返回 (cookies, uid)。优先使用 PC 客户端 IM 专用 sessionid。

    ``im_session_uid`` 可能是上一次扫码留下的旧 uid（若与当前真实账号 uid
    不一致），会让会话归一化把“自己”当成对方，生成大量「用户不存在」垃圾会话。
    因此始终以账号 sign_material.uid 为准，只有它为空时才回退。
    """
    uid = str(acct.sign_material.get("uid") or "")
    from .pc_session import uid_from_cookies
    c_uid = uid_from_cookies(acct.cookies)
    if c_uid and (not uid or not uid.isdigit() or len(uid) < 6):
        uid = c_uid
    im_sid = str(acct.sign_material.get("im_sessionid") or "")
    if not uid:
        uid = str(acct.sign_material.get("im_session_uid") or "")
    if im_sid:
        return ({"sessionid": im_sid}, uid)
    try:
        return (store().im_cookies(acct), uid)
    except Exception:
        return dict(acct.cookies), uid


def _im_clients(account_id: Optional[str] = None):
    """按账号构造 IM 只读客户端 (SESSION_AUTH, 纯 cookie)。执行租户隔离校验。"""
    from .im import IMClient
    from .auth import get_current_user
    u = get_current_user()
    is_admin = (u.get("role") == "admin")
    # 遗留② (2026-11-06): 原 ``or "admin"`` 兜底会把匿名用户 (id="") 的
    # 请求提权成 admin 全量视角。改 fail-closed: 非 admin 且无 id 时
    # owner 过滤为 "" —— store.list 匹配不到任何行, 返回空集。真 admin
    # (管理 token 注入 id="admin") 与 SaaS 用户 (真实 uid) 不受影响。
    user_id = str(u.get("id") or "")

    accounts = [a for a in store().list(owner_id=user_id, is_admin=is_admin) if a.enabled]
    if not accounts:
        raise HTTPException(status_code=409, detail="没有可用账号，请先在「账号」页导入 Cookie")
    if account_id:
        found = [a for a in accounts if a.account_id == account_id]
        if not found:
            raise HTTPException(status_code=403 if any(a.account_id == account_id for a in store().list()) else 404,
                                detail="无权操作此账号或账号已禁用: %s" % account_id)
        acct = found[0]
    else:
        acct = store().default(owner_id=user_id, is_admin=is_admin)
        if acct is None:
            raise HTTPException(status_code=409, detail="没有可用账号，请先在「账号」页导入 Cookie")
    uid = str(acct.sign_material.get("uid") or "")
    cookies, uid = _im_account_cookies(acct)
    return acct.account_id, IMClient(cookies, uid)


# ---------------------------------------------------------------- 真发闸门
# ADR-A: 出厂默认(allow_write=True / kill_switch=False / mode=auto_full)不动,
# 在 API 出口统一按固定层序判定, 任一层不通过即 403/428 + 审计, 绝不返回
# 200 + sent=false 让调用方误判成功。
_GATE_STATUS = {"confirm": 428}


def _as_bool_or_400(value: Any, field: str, default: bool) -> bool:
    """严格解析布尔; 非法值转 400 且文案含字段名 (ADR-B)。"""
    try:
        return as_bool(value, field, default)
    except ValueError:
        raise HTTPException(status_code=400,
                            detail="%s 需为布尔值" % field)


def _escape_like(s: str) -> str:
    """P2-7: LIKE 通配符转义, 必须配合 ``ESCAPE '\\'`` 子句使用。

    用户输入里的 ``%`` / ``_`` / ``\\`` 一律按字面匹配 —— 否则
    ``?peer_uid=%`` 这类输入会被当成全匹配通配符, 在 63MB 的 event_log
    上触发全表扫描 (DoS 面), 语义上也是错的 (精确值匹配变成了模糊匹配)。
    """
    return (str(s).replace("\\", "\\\\")
            .replace("%", "\\%").replace("_", "\\_"))


def _im_send_gate(*, dry_run: bool, confirm: bool) -> Dict[str, Any]:
    """三处发送路径共用的真发闸门 (层序固定, ADR-A)。

    层序: ``dry_run`` → ``confirm`` → ``allow_write`` → ``kill_switch``
    → 授权记录。返回 ``{allowed, layer, code, reason}``, 不写库、不抛错,
    由 :func:`_enforce_im_send_gate` 统一落审计并转 HTTP 状态码。
    """
    if dry_run:
        return {"allowed": True, "layer": "dry_run", "code": "dry_run",
                "reason": "仅预览, 不发送任何数据"}
    if not confirm:
        return {"allowed": False, "layer": "confirm",
                "code": "missing_confirm",
                "reason": "真实发送必须显式传 confirm=true"}
    g = _settings().get
    # P3-11 纵深防御: 这里的 .get 缺省值取「拒绝」方向, 与 im_send.SendGate.check
    # 同口径。正常路径 Settings 缓存恒有这两个键, 缺省只在配置层异常时兜底 ——
    # 兜底宁严勿松, 误拒可恢复, 误放不可逆。
    if not bool(g("security.allow_write", False)):
        return {"allowed": False, "layer": "allow_write",
                "code": "allow_write_off",
                "reason": "security.allow_write 未开启 (写操作总开关)"}
    if bool(g("im.kill_switch", True)):
        return {"allowed": False, "layer": "kill_switch",
                "code": "kill_switch_on",
                "reason": "im.kill_switch 已开启, 禁止发送"}
    if not bool(g("im.allow_protocol_send", False)):
        return {"allowed": False, "layer": "authorization",
                "code": "no_authorization",
                "reason": ("缺少授权记录: im.allow_protocol_send 未开启, "
                           "未授权真实外发")}
    return {"allowed": True, "layer": "all", "code": "ok", "reason": ""}


async def _log_im_send_blocked(layer: str, account_id: str,
                               action: str, reason: str = "") -> None:
    """写 ``event_log("im.send_blocked", {layer, account_id})`` (尽力而为)。"""
    try:
        await _store().submit(
            "INSERT INTO event_log(ts,topic,payload,source,account_id)"
            " VALUES(__PH__)",
            (time.time(), "im.send_blocked",
             json.dumps({"layer": layer, "account_id": account_id or "",
                         "action": action, "reason": reason},
                        ensure_ascii=False)[:2000],
             "im", account_id or ""))
        await _store().flush()
    except Exception:                                   # noqa: BLE001
        pass


async def _enforce_im_send_gate(result: Dict[str, Any], *,
                                account_id: str, action: str) -> None:
    """闸门判定不通过时: 落审计 + 抛 403/428。"""
    if result.get("allowed"):
        return
    layer = str(result.get("layer") or "")
    await _log_im_send_blocked(layer, account_id, action,
                               str(result.get("reason") or ""))
    raise HTTPException(
        status_code=_GATE_STATUS.get(layer, 403),
        detail={"error": "发送被拦截", "layer": layer,
                "code": result.get("code") or "",
                "reason": result.get("reason") or ""})


# Extracted to console/routes/ai_analyze_routes.py (re-exported via register_routes)

# Extracted to console/routes/analytics_alerts.py (re-exported via register_routes)

# ---------------- P0-e: 异步并发接口 ----------------

async def _wa(account_id: Optional[str] = None):
    """构造绑定账号的异步 webcast 客户端 (共享 HTTP 池 + 账号限流器)。"""
    try:
        try:
            c, a = client_for(account_id, platform="douyin")
        except TypeError:
            c, a = client_for(account_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except KeyError:
        raise HTTPException(status_code=409,
                            detail="账号不存在或已重新登录，请刷新账号列表后重试")
    plat = _account_platform(a)
    if plat != "douyin":
        raise HTTPException(
            status_code=400,
            detail=f"账号 {getattr(a, 'account_id', '')} 属于{_platform_label(plat)}平台，该接口仅支持抖音账号",
        )
    h = _state.get("http") or get_http()
    limiter = await _sup().limiters.get(a.account_id)
    return wamod.make(c, a, http=h, limiter=limiter), c, a


# Extracted to console/routes/runtime_ops.py (re-exported via register_routes)

# Extracted to console/routes/plugins_hub.py (re-exported via register_routes)

# Extracted to console/routes/accounts_hub.py (re-exported via register_routes)

# Extracted to console/routes/media_parse.py (re-exported via register_routes)

# Extracted to console/routes/audit_export.py (re-exported via register_routes)

# Extracted to console/routes/accounts_hub.py (re-exported via register_routes)

# ==============================================================================
# SaaS 多租户会员与用户管理模块
# ==============================================================================


def _current_user(request: Request) -> Dict[str, Any]:
    """从请求上下文提取当前登录用户并实时挂载账号占用数量。

    匿名 (P1-2 起 id=""/role="anonymous") 不再被 ``or "admin"`` 提权:
    账号数按空 owner 统计 (恒 0), 不泄露 admin 租户的账号规模。
    """
    u = getattr(request.state, "user", None)
    if not (u and isinstance(u, dict)):
        from .auth import get_current_user
        u = get_current_user()
    try:
        from .accounts import store as _acc_store
        all_accounts = _acc_store().list()
        uid = str(u.get("id") or "")
        if u.get("role") == "admin":
            u["account_count"] = len(all_accounts)
        else:
            u["account_count"] = sum(1 for a in all_accounts if (getattr(a, "owner_id", "admin") or "admin") == uid)
    except Exception:
        u.setdefault("account_count", 0)
    return u


def _require_admin(request: Request) -> Dict[str, Any]:
    """严格校验管理员权限。"""
    u = _current_user(request)
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要系统管理员权限")
    return u

def _require_feature(feature: str, request: Optional[Request] = None, **kwargs) -> Dict[str, Any]:
    """严格核验当前租户的会员等级是否具备该功能特权。"""
    u = _current_user(request) if request is not None else None
    if not u:
        from .auth import get_current_user
        u = get_current_user()
    # SEC-06: 缺少有效租户身份上下文时拒绝并返回 401，禁止回退 admin 身份
    uid = (u.get("id") or "").strip() if isinstance(u, dict) else ""
    if not uid:
        from .auth import current_user_var
        # 仅在无 HTTP request 且无 ContextVar 绑定时（进程内直接调用或单元测试）允许回退 admin
        if request is None and current_user_var.get() is None:
            uid = "admin"
        else:
            raise HTTPException(status_code=401, detail="缺少有效用户上下文")
    from .user_auth import check_user_feature
    allowed, msg, limits = check_user_feature(uid, feature, **kwargs)
    if not allowed:
        raise HTTPException(status_code=403, detail=msg)
    return limits


def _verify_account_owner(account_id: str, request: Request) -> Any:
    """严格核验当前租户是否有权操作指定账号。"""
    u = _current_user(request)
    try:
        acct = store().get(account_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="账号不存在: %s" % account_id)
    if u.get("role") != "admin":
        if getattr(acct, "owner_id", "admin") != u.get("id"):
            raise HTTPException(status_code=403, detail="无权操作其他租户的账号")
    return acct


# Extracted to console/routes/audit_export.py (re-exported via register_routes)

# Extracted to console/routes/accounts_hub.py (re-exported via register_routes)

# Extracted to console/routes/media_parse.py (re-exported via register_routes)

# Extracted to console/routes/audit_export.py (re-exported via register_routes)

# Extracted to console/routes/live_engine.py (re-exported via register_routes)

# Extracted to console/routes/commerce.py (re-exported via register_routes)

# ====================================================================== 前端
# 挂在所有 /api 路由**之后**, 否则会吞掉 API 路由。
# 构建产物: cd web && npm run build  ->  console/static/
_STATIC = Path(__file__).resolve().parent / "static"


def render_index(request: Optional[Request] = None) -> HTMLResponse:
    """返回 index.html。

    ⚠ **不再注入控制台 Token**（2026-11-05 起）。

    历史行为: 曾在「本机直连」时把 token 塞进 ``window.__CONSOLE_TOKEN__``，
    让 WebUI 开箱即用。3a32b87 的 SaaS 改造**移除了这段注入**，原因是
    向 HTML 注入全局管理员凭据在多租户形态下会泄漏给所有访客 ——
    这个判断是对的。

    现在的取 token 方式:
      * 桌面端 (console.desktop): URL fragment `#token=...&path=/...`，
        前端 ``bootstrapTokenFromUrl()`` 取走后立即清掉 fragment；
      * WebUI (console.run): 走 ``/api/auth/login`` 登录拿 ``saas.*``
        会话 token，或在「设置 → 控制台鉴权」手工粘贴
        ``console/data/console.token``。

    前端的 ``getConsoleToken()`` 只读 localStorage，不再回退到
    ``window.__CONSOLE_TOKEN__``（该全局变量已废弃）。
    """
    index = _STATIC / "index.html"
    try:
        html = index.read_text(encoding="utf-8")
    except Exception:
        raise HTTPException(status_code=500, detail="index.html 读取失败")

    return HTMLResponse(
        html,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


# Extracted to console/routes/verify_official_routes.py (re-exported via register_routes)

if _STATIC.is_dir():
    from fastapi.staticfiles import StaticFiles

    @app.api_route("/{spa_path:path}", methods=["GET", "HEAD"],
                   include_in_schema=False)
    async def _spa_fallback(spa_path: str, request: Request) -> Any:
        """前端是 HashRouter, 但仍要兜住直接访问的**路径**形式。

        ``StaticFiles(html=True)`` 只在路径对应真实文件/目录时才回 index.html;
        访问 ``/accounts``(无实体文件) 会直接 404 —— 桌面启动器用
        ``--path=/accounts`` 打开时就会撞到。

        实现上不能简单 ``mount("/", StaticFiles)``: Starlette 按注册顺序匹配,
        本路由若先于 mount 注册, mount 就再也匹配不到子路径。更重要的是
        **mount 本身就不该用** —— 实测(Starlette 1.8)::

            POST /api/x  ->  405 Method Not Allowed
            GET  /api/x  ->  404 Not Found

        即 mount 到 "/" 之后, **任意非 GET 方法的未知路径一律变成 405**,
        语义完全错。前端 ``useAction`` 拿到 405 会当成"服务临时不可用"从而
        **持续重试**, 界面表现就是"按钮一直转圈", 控制台只刷 405, 一句话都
        看不出原因 —— 「扫码登录一直转圈」就是这么查了半天的。
        所以改成只用下面这一条 GET/HEAD 路由自己分发文件, 不挂 mount。

        ⚠ 走过三个坑, 别重蹈:
          1) 一开始只 mount, ``/accounts`` 直接 404;
          2) 加了兜底但没放过 ``/assets``, vite 产物被当 JS 返回 index.html ——
             浏览器报 MIME 错误, **React 静默不挂载, 页面全白**且控制台无
             明显线索。诊断征兆是 ``performance.getEntriesByType('resource')``
             里所有资源的 ``transferSize`` 都等于 index.html 的大小;
          3) 兜底写对了但**留着 mount**, 未知 ``/api/*`` 的 POST 变 405(见上),
             前端无限重试 —— 症状 2 的"页面全白"变成症状 1 的"一直转圈",
             都指向同一个根因: 静态资源与 API 的边界没划清。
        """
        if spa_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        # CRIT-01: 严格拒绝 Windows 盘符 (:), 反斜杠 (\), 空字节, 控制字符与 .. 穿越段
        if spa_path:
            if (
                any(ch in spa_path for ch in (":", "\\", "\x00"))
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in spa_path)
            ):
                raise HTTPException(status_code=404, detail="Not Found")
            _safe = spa_path.lstrip("/").split("/")
            if any(_seg == ".." for _seg in _safe):
                raise HTTPException(status_code=404, detail="Not Found")
            if _safe and _safe[0] == "static":
                _safe = _safe[1:]
            static_root = _STATIC.resolve()
            _cand = static_root
            _ok = True
            for _seg in _safe:
                if _seg in ("", "."):
                    continue
                if any(ch in _seg for ch in (":", "\\", "\x00")) or _seg == "..":
                    raise HTTPException(status_code=404, detail="Not Found")
                _cand = _cand / _seg
                try:
                    _step = _cand.resolve()
                except OSError:
                    _ok = False
                    break
                if not _step.is_relative_to(static_root):
                    raise HTTPException(status_code=404, detail="Not Found")
                if not _step.is_dir() and not _step.is_file():
                    _ok = False
                    break
            if _ok:
                try:
                    resolved = _cand.resolve()
                    if resolved.is_dir():
                        resolved = (resolved / "index.html").resolve()
                except OSError:
                    resolved = None
                if resolved is not None and not resolved.is_relative_to(static_root):
                    raise HTTPException(status_code=404, detail="Not Found")
                if resolved is not None and resolved.is_relative_to(static_root) and resolved.is_file():
                    # index.html 走 render_index (注入 token);
                    # 其他静态文件 (js/css/图片) 原样返回, 绝不能注入。
                    if resolved == (static_root / "index.html").resolve():
                        return render_index(request)
                    _hdrs = {}
                    if "assets" in resolved.relative_to(static_root).parts:
                        _hdrs["Cache-Control"] = "public, max-age=31536000, immutable"
                    return FileResponse(str(resolved), headers=_hdrs)
        # ⚠ assets 下找不到就必须 404 —— 回 index.html 会让浏览器把 HTML
        #   当 JS/CSS 拿到, MIME 错误, React 静默不挂载, 页面全白。
        if spa_path.startswith(("assets/", "assets")):
            from . import second_verify as sv
            v_root = sv.ASSET_DIR.resolve()
            v_name = Path(spa_path).name
            if not v_name or v_name in (".", "..") or any(ch in v_name for ch in (":", "\\", "/", "\x00")):
                raise HTTPException(status_code=404, detail="Not Found")
            v_asset = (v_root / v_name).resolve()
            if v_asset.is_relative_to(v_root) and v_asset.is_file():
                ctype = "application/javascript" if v_asset.name.endswith(".js") else "application/octet-stream"
                return FileResponse(str(v_asset), media_type=ctype)
            raise HTTPException(status_code=404, detail="Not Found")
        return render_index(request)

    # ⚠ 故意**不** mount("/", StaticFiles(...)) —— 原因见上面 _spa_fallback
    #   的 docstring。mount 到 "/" 会把未知的非 GET 请求全变成 405,
    #   前端拿到 405 会持续重试, 界面表现为"一直转圈"。
else:
    @app.get("/", include_in_schema=False)
    def _no_web() -> Dict[str, Any]:
        return {
            "message": "前端未构建。执行 cd web && npm install && npm run build",
            "api_docs": "/docs",
        }


# ===========================================================================
# live-engine extensions (auto-dm/gifts/moderators/lottery)
#
# R1 自动私信触发链路 / R5 礼物长程落库+本地贡献榜 / R7 房管阵容证据 /
# R9 福袋自动化决策。判定纯函数在 console/live.py 尾部, 落库在
# console/store.py 尾部; 本节只做【编排 + HTTP】。
#
# 纪律 (与任务书一致):
#   * 真实动作默认 ON (2026-10-21 F2 本机部署定位): live.autodm.enabled /
#     live.lottery.enabled 默认 True, 可由 /api/live/auto_dm、
#     /api/live/lottery/auto 在面板随时关闭;
#     即使 master 开了, 真私信还要过 security.allow_write + im.kill_switch +
#     im.mode + im.rate_limit_per_min (IMSender.SendGate 内部强制);
#   * engine 心跳任务由本区尾部包装 app.router.lifespan_context 启动 ——
#     不能用 @app.on_event("startup") (与自定义 lifespan 并存报错);
#   * 本区新增 GET 路由在文件最底部: 上面已有 SPA 兜底 /{spa_path:path},
#     Starlette 先注册先匹配, 所以把新路由对象挪到 routes 最前 (见区尾);
#   * 绝不臆造协议字段: lottery_info.conditions / admin_user_ids 语义只做
#     关键词级证据, 原样进 gathers/evidence。
# ===========================================================================
_LE_STATE: Dict[str, Any] = {
    "task": None, "started": 0.0, "ticks": 0, "last_tick": 0.0,
    "last_error": "", "memo": {}, "rooms": {}}
_LE_ROUTE_PATHS = {
    "/api/live/moderators", "/api/live/gifts", "/api/live/auto_dm",
    "/api/live/auto_dm/dry_run", "/api/live/lottery_log",
    "/api/live/lottery/auto", "/api/live/lottery/auto/evaluate",
    "/api/live/engine/status"}


# Extracted to console/routes/live_engine.py (re-exported via register_routes)

_LE_ORIG_LIFESPAN = app.router.lifespan_context


@asynccontextmanager
async def _le_engine_lifespan(fastapi_app: Any):
    """心跳任务与原 lifespan 并存: 原 lifespan 就绪后启动，并在关闭前干净取消。"""
    async with _LE_ORIG_LIFESPAN(fastapi_app):
        from .routes.live_engine import _le_engine_loop
        task = asyncio.create_task(_le_engine_loop())
        _LE_STATE["task"] = task
        _LE_STATE["started"] = time.time()
        try:
            yield
        finally:
            t = _LE_STATE.get("task")
            _LE_STATE["task"] = None
            if t is not None:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            with contextlib.suppress(Exception):
                from .platforms.xhs_protocol import get_xhs_protocol_manager
                await get_xhs_protocol_manager().close_all()


app.router.lifespan_context = _le_engine_lifespan


# ------------------------------------------------------------------- HTTP
# 新增 GET 路由在这里(); 上面 SPA 兜底 /{spa_path:path} 先注册先匹配,
# 会把文件尾部的 GET 全吞掉 —— 把本区路由对象挪到最前面才能命中。
_le_new_routes = [r for r in list(app.router.routes)
                  if getattr(r, "path", "") in _LE_ROUTE_PATHS]
_le_keep = [r for r in list(app.router.routes) if r not in _le_new_routes]
if _le_new_routes:
    app.router.routes = _le_new_routes + _le_keep

@app.get("/api/security/public_key")
def security_public_key() -> Dict[str, Any]:
    """返回服务端用于前端混合加密的 RSA-OAEP 2048 公钥。"""
    mgr = get_crypto_manager()
    return {
        "ok": True,
        "spki": mgr.public_key_spki_b64,
        "pem": mgr.public_key_pem,
        "algo": "RSA-OAEP-256+AES-256-GCM"
    }

# Keep legacy API attributes for callers while domain registration lives with the routers.
from .routes import register_routes as _register_routes

for _name, _export in _register_routes(app).items():
    globals().setdefault(_name, _export)
