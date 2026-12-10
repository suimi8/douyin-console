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


async def _ensure_default_deepseek_proxy(reg) -> None:
    """自动注册并就绪本地 DeepSeek 反向代理模型，同时清理默认个人 DeepSeek 账号。"""
    import logging
    logger = logging.getLogger("console.llm_proxy")
    try:
        pid = "deepseek_proxy"
        p = reg.get_provider(pid)
        if not p:
            await reg.add_provider(
                "DeepSeek 反代模型",
                "http://127.0.0.1:8761/v1",
                kind="openai_compatible",
                provider_id=pid,
                note="宿主机本地 DeepSeek 反向代理服务 (端口 8761)",
                enabled=True,
                probe_mode="chat",
            )
            logger.info("[llm] registered provider deepseek_proxy")

        # 确保模型 deepseek-chat, expert, vision
        have_models = {m["model_name"] for m in reg.list_models(pid, with_stats=False)}
        if "deepseek-chat" not in have_models:
            await reg.add_model(
                pid, "deepseek-chat",
                display_name="DeepSeek Chat (反代)",
                enabled=True, priority=100, max_tokens=4096,
                temperature=0.6, note="反代主模型 (支持流式/推理)"
            )
        if "expert" not in have_models:
            await reg.add_model(
                pid, "expert",
                display_name="DeepSeek 深度思考 (反代)",
                enabled=True, priority=90, max_tokens=4096,
                temperature=0.6, note="反代深度思考 (R1/expert)"
            )

        # 确保反代 API key (minsheng-ds-local) —— 跨全部状态查重，避免 cooldown/revoked 时重复插入报错
        creds = reg.list_credentials(pid)
        has_default = any(
            c.get("secret_tail") == "ocal" or c.get("label") == "DeepSeek-Proxy-Key"
            for c in creds
        )
        if not has_default:
            await reg.add_credential(pid, "minsheng-ds-local", label="DeepSeek-Proxy-Key")
            logger.info("[llm] added active credential for deepseek_proxy")

        # 关键要求：不要默认使用管理员的个人 DeepSeek 账号，仅清理无租户归属前缀 ([u:...) 的遗留个人凭据
        ds_web_creds = reg.list_credentials("deepseek_web")
        for c in ds_web_creds:
            lbl = str(c.get("label") or "")
            if lbl.startswith("[u:"):
                continue
            try:
                await reg.delete_credential(c["id"])
                logger.info("[llm] removed legacy personal deepseek credential: %s", c.get("id"))
            except Exception:
                pass
    except Exception as exc:
        logger.warning("[llm] _ensure_default_deepseek_proxy failed: %s", exc)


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
    al.webhook_url = sg.get("alerts.webhook_url") or None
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
                    lambda: [a.account_id for a in store().list() if a.enabled],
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
            await pm.restore()
            # 首次整合后的 5 大官方套件：若此前未被管理员显式停用 (state != "disabled")，默认自动启用
            for pid in _OFFICIAL_SUITE_IDS:
                rec = pm.get_record(pid)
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

    yield
    try:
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
                await m.stop_all()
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


_PLUGIN_HTTP_SEMAPHORE = asyncio.Semaphore(15)
_MAX_PLUGIN_HTTP_BYTES = 10 * 1024 * 1024  # 10MB 防带宽打满与大文件打爆内存

def _plugin_http_getter(url: str, params: Optional[Dict[str, Any]] = None,
                        headers: Optional[Dict[str, str]] = None,
                        timeout: Optional[float] = None) -> Dict[str, Any]:
    """插件 ``ctx.http_get`` 的宿主实现 (独立无状态 client + 逐跳 SSRF 复检)。

    安全取向 (2026-11-06 审计 P1-6 / P3-5), 两个问题一并收口:

    * P1-6: 原主路径复用共享池 ``h.fetch`` (follow_redirects=True) ——
      httpx 自动跟随 3xx 时跳转目标**完全不经过** ``_host_permissions_ok``
      复检, 公网 302 → 169.254.169.254 即把内网内容带回给插件。改为
      follow_redirects=False + 手动逐跳, 每一跳 (含首个 URL) 都过闸,
      跳数上限 5, 与 _stream_with_ssrf_guard / websearch.fetch_page 同一取向。

    * P3-5 (实测): 共享 httpx client 的 cookie jar 会把响应 Set-Cookie
      **跨请求持久化并自动回带** (tests/test_api_misc_hardening.py::
      test_shared_client_cookie_jar_persists 锁定该行为) —— 共享池被采集
      链路共用, 抖音域登录态 Cookie 一旦进 jar, 第三方插件 http_get 命中
      同域即"免费"携带。故插件请求一律用**独立无状态 client**: 请求结束
      即销毁, 无跨请求泄漏面 (同一次请求重定向链内的临时 cookie 由 httpx
      内部处理, 链断即弃, 不落 jar 持久层)。

    取舍: 插件流量不再复用共享池的连接复用/UA/msToken 注入/重试统计
    (低频插件请求可接受), 隔离优先。
    """
    import httpx
    from .plugin_host import _host_permissions_ok, _peer_addr_ok

    def _origin_of(u: str) -> Tuple[str, str, Optional[int]]:
        p = urlparse(u)
        sch = (p.scheme or "").lower()
        host = (p.hostname or "").lower()
        port = p.port or (443 if sch == "https" else (80 if sch == "http" else None))
        return (sch, host, port)

    _SENSITIVE_REDIRECT_HDRS = frozenset({"authorization", "cookie", "proxy-authorization"})

    async def _run() -> Dict[str, Any]:
        cur = url
        cur_headers: Dict[str, str] = dict(headers or {})
        req_timeout = min(float(timeout or 15.0), 30.0)
        async with _PLUGIN_HTTP_SEMAPHORE:
            # 每次请求全新 client: trust_env=False 防环境代理 SSRF/泄漏，无 cookie jar 持久化 (P3-5)。
            async with httpx.AsyncClient(timeout=req_timeout,
                                         follow_redirects=False,
                                         trust_env=False) as cl:
                for hop in range(5):
                    ok, why = _host_permissions_ok(cur)
                    if not ok:
                        raise PermissionError("HTTP 被拒: %s (%s)" % (why, cur))
                    req = cl.build_request(
                        "GET", cur,
                        params=params if hop == 0 else None,
                        headers=cur_headers or None,
                    )
                    r = await cl.send(req, stream=True)
                    # MED-02: 建立连接后先复检真实 peer IP 再读响应体，堵住 DNS Rebinding TOCTOU
                    peer_ok, peer_why = _peer_addr_ok(r.extensions)
                    if not peer_ok:
                        await r.aclose()
                        raise PermissionError("HTTP 连接后复检被拒: %s (%s)" % (peer_why, cur))
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location") or ""
                        await r.aclose()
                        if not loc:
                            raise PermissionError("重定向缺少 Location: %s" % cur)
                        # Location 可能是相对地址, urljoin 解析成绝对地址再过闸。
                        next_url = urljoin(cur, loc)
                        # 跨源重定向时剥离敏感认证头，防止 Authorization/Cookie 泄露给第三方主机
                        if _origin_of(next_url) != _origin_of(cur):
                            cur_headers = {
                                k: v for k, v in cur_headers.items()
                                if k.lower() not in _SENSITIVE_REDIRECT_HDRS
                            }
                        cur = next_url
                        continue
                    try:
                        cl_hdr = r.headers.get("content-length")
                        if cl_hdr and cl_hdr.strip().isdigit() and int(cl_hdr.strip()) > _MAX_PLUGIN_HTTP_BYTES:
                            raise PermissionError(
                                "HTTP 响应体积过大 (>10MB)，已熔断阻断防带宽滥用"
                            )
                        buf = bytearray()
                        async for chunk in r.aiter_bytes(chunk_size=65536):
                            buf.extend(chunk)
                            if len(buf) > _MAX_PLUGIN_HTTP_BYTES:
                                raise PermissionError(
                                    f"HTTP 响应体积过大 ({len(buf)/(1024*1024):.1f}MB > 10MB)，已熔断阻断防带宽滥用"
                                )
                        raw_bytes = bytes(buf)
                        enc = r.encoding or "utf-8"
                        text = raw_bytes.decode(enc, errors="replace")[:200000]
                        return {
                            "status": r.status_code,
                            "ok": r.is_success,
                            "bytes": len(raw_bytes),
                            "content_type": r.headers.get("content-type"),
                            "text": text,
                        }
                    finally:
                        await r.aclose()
            raise PermissionError("重定向跳数超限 (max 5)")

    return _run()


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
# 的**逆序**)。按执行顺序 SecurityHeaders → CORS → RequestBodyLimit → ApiCrypto → TokenAuth → TenantScope 排布:
app.add_middleware(TenantScopeMiddleware)      # 先注册 → 列表尾 → 最内层

# Token 鉴权 (阶段1-③): 注册在 TenantScope 之后
app.add_middleware(TokenAuthMiddleware)

# 全量端到端混合解密/加密中间件 (在 TokenAuth 外层解出明文，业务响应返回时在最外层加密)
app.add_middleware(ApiCryptoMiddleware)

# HD-04: 请求体大小限制中间件位于 CORS 内层、ApiCrypto 外层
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
        ("TokenAuthMiddleware", TokenAuthMiddleware),
        ("ApiCryptoMiddleware", ApiCryptoMiddleware),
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
    _idx_auth = _mw_order.index(TokenAuthMiddleware)
    _idx_crypto = _mw_order.index(ApiCryptoMiddleware)
    _idx_body = _mw_order.index(RequestBodyLimitMiddleware)
    _idx_cors = _mw_order.index(CORSMiddleware)
    _idx_sec = _mw_order.index(SecurityHeadersMiddleware)
except ValueError as _e:  # pragma: no cover - 注册遗漏时立即暴露
    raise RuntimeError("中间件注册缺失, 顺序自检失败: %s" % _e) from _e
if not (_idx_sec < _idx_cors < _idx_body < _idx_crypto < _idx_auth < _idx_scope):  # pragma: no cover
    raise RuntimeError(
        "中间件执行顺序错误 (Sec@%d CORS@%d Body@%d Crypto@%d TokenAuth@%d TenantScope@%d): 必须"
        "按注册顺序 TenantScope → TokenAuth → ApiCrypto → RequestBodyLimit → CORS → SecurityHeaders"
        % (_idx_sec, _idx_cors, _idx_body, _idx_crypto, _idx_auth, _idx_scope))


# ---------------- P1: 用户侧批量采集 ----------------

async def _aw(account_id: Optional[str] = None):
    try:
        c, a = client_for(account_id)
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


@app.get("/api/user/resolve")
async def user_resolve(target: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """身份解析: 支持 sec_uid / 作品id / 短链 / 用户主页链接。"""
    ac, _c, _a = await _aw(account_id)
    try:
        out = await ac.resolve(target)
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400, detail="%s: %s" % (type(e).__name__, e))
    if isinstance(out, dict):
        out.update(_resolve_diag(target, resp=out))
        return {"ok": True, **out}
    return {"ok": True, "result": out, **_resolve_diag(target, resp=out)}


@app.get("/api/user/profile")
async def user_profile(target: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """用户主页档案 (昵称/粉丝/获赞/作品数/IP 属地)。"""
    ac, _c, _a = await _aw(account_id)
    try:
        out = await ac.profile_batch(target)
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400, detail="%s: %s" % (type(e).__name__, e))
    try:
        ident = out.get("identity") or {}
        prof = out.get("profile") or {}
        if ident.get("sec_uid"):
            payload = dict(out)
            payload.setdefault("upstream_status",
                               out.get("upstream_status") or "ok")
            payload.setdefault("reason_code", out.get("reason_code"))
            payload.setdefault("aweme_count_known",
                               out.get("aweme_count") is not None)
            await _store().library_upsert(
                "user", str(ident["sec_uid"]),
                str(prof.get("nickname") or ""), payload, "user_batch")
    except Exception:
        pass
    if isinstance(out, dict):
        out.update(_resolve_diag(target, resp=out))
    return out


@app.get("/api/user/posts")
async def user_posts(target: str, max_items: int = 100, page_size: int = 24,
                     resume: bool = True, with_items: bool = False,
                     account_id: Optional[str] = None) -> Dict[str, Any]:
    """全部作品 (视频+图文), 游标落库可断点续采。"""
    _flim = _require_feature("batch_scrape", count=max_items)
    if _flim.get("batch_max_items"):
        max_items = min(max_items, int(_flim["batch_max_items"]))
    ac, _c, _a = await _aw(account_id)
    try:
        ident = await ac.resolve(target)
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400, detail="解析用户失败: %s: %s"
                            % (type(e).__name__, e))
    r = await ac.posts_batch(ident["sec_uid"], max_items=max_items,
                             page_size=page_size, resume=resume)
    if with_items:
        slimmed = [awamod.slim_aweme(x) for x in (r.get("items") or [])]
        r["items"] = slimmed
        try:
            await _store().library_upsert_many(
                "post",
                [{"item_id": x.get("aweme_id"), "title": x.get("desc") or "",
                  "payload": x} for x in slimmed],
                "user_batch")
        except Exception:
            pass
    else:
        r.pop("items", None)
        r["items"] = []
    r["identity"] = ident
    r.update(_resolve_diag(target, resp=r))
    return r


@app.get("/api/user/favorites")
async def user_favorites(target: str, max_items: int = 100,
                         page_size: int = 18, resume: bool = True,
                         with_items: bool = False,
                         account_id: Optional[str] = None) -> Dict[str, Any]:
    """喜欢/收藏 (私密号可能为空)。with_items=true 时返回作品列表。"""
    ac, _c, _a = await _aw(account_id)
    try:
        ident = await ac.resolve(target)
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400, detail="解析用户失败: %s: %s"
                            % (type(e).__name__, e))
    r = await ac.favorites_batch(ident["sec_uid"], max_items=max_items,
                                 page_size=page_size, resume=resume)
    if with_items:
        slimmed = [awamod.slim_aweme(x) for x in (r.get("items") or [])]
        r["items"] = slimmed
        try:
            await _store().library_upsert_many(
                "favorite",
                [{"item_id": x.get("aweme_id"), "title": x.get("desc") or "",
                  "payload": x} for x in slimmed],
                "user_batch")
        except Exception:
            pass
    else:
        r["items"] = []
    r["identity"] = ident
    r.update(_resolve_diag(target, resp=r))
    return r


@app.get("/api/user/mixes")
async def user_mixes(target: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    ac, _c, _a = await _aw(account_id)
    try:
        ident = await ac.resolve(target)
        mx = await ac.mixes(ident["sec_uid"])
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400, detail="解析用户失败: %s: %s"
                            % (type(e).__name__, e))
    mixes = [{"mix_id": m.get("mix_id"), "name": m.get("mix_name"),
              "cover": (((m.get("cover") or {}).get("url_list")) or [None])[0],
              "video_count": (m.get("statis") or {}).get("video_cnt_disp")
              or m.get("statis_vv_stc")} for m in mx]
    try:
        await _store().library_upsert_many(
            "mix",
            [{"item_id": x.get("mix_id"), "title": x.get("name") or "",
              "payload": {**x, "sec_uid": ident["sec_uid"]}} for x in mixes],
            "user_batch")
    except Exception:
        pass
    return {"sec_uid": ident["sec_uid"], "count": len(mixes), "mixes": mixes,
            **_resolve_diag(target, resp={"mixes": mixes})}


# ------------------------------------------------- 用户批量采集结果（只读本地）
_UB_MAX_ITEMS = 100
_UB_TERMINAL = ("done", "partial", "failed")


class UbItemIn(BaseModel):
    """单个分类的采集结果（前端 collectOne 上报）。"""
    state: Optional[str] = None
    count: Optional[int] = None
    claimed: Optional[int] = None
    done: Optional[bool] = None
    total_known: Optional[int] = None
    truncated: Optional[bool] = None
    error: Optional[str] = None
    items: List[str] = Field(default_factory=list)


class UbTaskIn(BaseModel):
    task_id: str = ""
    batch_id: str = ""
    target: str = ""
    sec_uid: Optional[str] = None
    nickname: Optional[str] = None
    display_id: Optional[str] = None
    state: str = "running"
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    elapsed_ms: Optional[int] = None
    posts: Optional[UbItemIn] = None
    favorite: Optional[UbItemIn] = None
    mix: Optional[UbItemIn] = None


class UbTasksIn(BaseModel):
    tasks: List[UbTaskIn] = Field(default_factory=list)


def _ub_item_state(resp: Optional[UbItemIn], kind: str = "posts"
                   ) -> Dict[str, Any]:
    """三态判定（design 2.2.3(2)）：0 与「未采集」永不混同。"""
    if resp is None:
        return {"state": "not_collected", "count": None, "error": "",
                "items": [], "truncated": False}
    items = [str(x) for x in (resp.items or []) if str(x).strip()]
    n = len(items)
    err = (resp.error or "").strip()
    declared = str(resp.state or "").strip()
    if declared == "failed":
        return {"state": "failed", "count": None, "error": err or "请求失败",
                "items": items, "truncated": False}
    if err and n == 0:
        return {"state": "not_collected", "count": None, "error": err,
                "items": items, "truncated": False}
    if err:
        return {"state": "collected", "count": n, "error": err,
                "items": items, "truncated": kind == "mix" and n >= 20}
    if n == 0:
        return {"state": "empty", "count": 0, "error": "", "items": [],
                "truncated": False}
    return {"state": "collected", "count": n, "error": "",
            "items": items, "truncated": kind == "mix" and n >= 20}


def _ub_posts_diff(posts: Dict[str, Any], claimed: Optional[int],
                   done: Optional[bool]) -> Dict[str, Any]:
    """差额归因（design 2.2.3(3)）：优先级自上而下命中即停。"""
    state = posts["state"]
    n = posts["count"]
    err = posts["error"]
    if state in ("failed", "not_collected"):
        return {"diff": "not_comparable", "limit_hit": False, "over": False}
    if claimed is None:
        return {"diff": "not_comparable", "limit_hit": False, "over": False}
    if n is not None and n >= _UB_MAX_ITEMS:
        return {"diff": "reached_limit", "limit_hit": True, "over": False}
    if n is not None and n < claimed and err:
        return {"diff": "mid_error", "limit_hit": False, "over": False}
    if n is not None and n < claimed and not err and done:
        return {"diff": "no_more_pages", "limit_hit": False, "over": False}
    if n is not None and n < claimed and not done:
        return {"diff": "unexplained", "limit_hit": False, "over": False}
    if n is not None and n > claimed:
        return {"diff": "unexplained", "limit_hit": False, "over": True}
    return {"diff": None, "limit_hit": False, "over": False}


def _ub_task_state(sec_uid: Optional[str], posts: Dict[str, Any],
                   fav: Dict[str, Any], mix: Dict[str, Any],
                   diff: Optional[str]) -> str:
    """任务状态机（design 2.2.3(1)）：完成 ≠ 完整。"""
    if not str(sec_uid or "").strip():
        return "failed"
    states = [posts["state"], fav["state"], mix["state"]]
    if all(s == "failed" for s in states):
        return "failed"
    if any(s in ("not_collected", "failed") for s in states):
        return "partial"
    if posts["error"] or fav["error"] or mix["error"]:
        return "partial"
    if diff in ("mid_error", "unexplained"):
        return "partial"
    return "done"


def _ub_flatten(t: UbTaskIn, account_id: str, now: float
                ) -> Tuple[Dict[str, Any], Dict[str, List[str]]]:
    """把上报项展开成落库行 + 明细集合。"""
    state = str(t.state or "running")
    if state not in ("running", "done", "partial", "failed"):
        raise ValueError("state")
    row: Dict[str, Any] = {
        "task_id": str(t.task_id).strip(), "batch_id": str(t.batch_id or ""),
        "account_id": account_id, "target": str(t.target or ""),
        "sec_uid": t.sec_uid, "nickname": t.nickname, "display_id": t.display_id,
        "state": "running" if state == "running" else state,
        "started_at": float(t.started_at or now),
        "finished_at": float(t.finished_at) if t.finished_at else None,
        "elapsed_ms": t.elapsed_ms,
    }
    if state not in _UB_TERMINAL:
        return row, {}
    posts = _ub_item_state(t.posts, "posts")
    fav = _ub_item_state(t.favorite, "favorite")
    mix = _ub_item_state(t.mix, "mix")
    claimed = t.posts.claimed if t.posts is not None else None
    done = t.posts.done if t.posts is not None else None
    d = _ub_posts_diff(posts, claimed, done)
    row.update({
        "state": _ub_task_state(t.sec_uid, posts, fav, mix, d["diff"]),
        "posts_state": posts["state"], "posts_count": posts["count"],
        "posts_claimed": claimed, "posts_diff": d["diff"],
        "posts_limit_hit": d["limit_hit"], "over_claimed": d["over"],
        "fav_state": fav["state"], "fav_count": fav["count"],
        "mix_state": mix["state"], "mix_count": mix["count"],
        "mix_truncated": mix["truncated"],
        "err_posts": posts["error"] or None, "err_fav": fav["error"] or None,
        "err_mix": mix["error"] or None,
        "finished_at": float(t.finished_at or now),
        "elapsed_ms": t.elapsed_ms or int(max(0, (now - row["started_at"])) * 1000),
    })
    if row["state"] == "failed" and not str(t.sec_uid or "").strip():
        items: Dict[str, List[str]] = {}
    else:
        items = {"post": posts["items"], "favorite": fav["items"],
                 "mix": mix["items"]}
    return row, items


def _ub_out(row: Dict[str, Any]) -> Dict[str, Any]:
    """对外规范化结构（POST 响应与 GET tasks[] 完全同构）。"""
    keys = ("task_id", "batch_id", "target", "sec_uid", "nickname",
            "display_id", "state", "posts_state", "posts_count",
            "posts_claimed", "posts_diff", "posts_limit_hit", "over_claimed",
            "fav_state", "fav_count", "mix_state", "mix_count",
            "mix_truncated", "err_posts", "err_fav", "err_mix", "err",
            "elapsed_ms", "started_at", "finished_at")
    out = {k: row.get(k) for k in keys}
    for k in ("posts_limit_hit", "over_claimed", "mix_truncated"):
        out[k] = bool(out.get(k))
    if row.get("legacy"):
        out["legacy"] = True
        out["legacy_note"] = row.get("legacy_note")
    return out


@app.post("/api/user/batch/tasks")
async def user_batch_tasks_upsert(b: UbTasksIn,
                                  account_id: Optional[str] = None
                                  ) -> Dict[str, Any]:
    """任务快照上报：只写本地 SQLite，零上游请求。"""
    _require_feature("batch_scrape")
    if not b.tasks:
        raise HTTPException(status_code=400, detail="tasks 不能为空")
    acc = str(account_id or "")
    now = time.time()
    st = _store()
    written = 0
    conflicts: List[str] = []
    skipped: List[Dict[str, Any]] = []
    for t in b.tasks:
        tid = str(t.task_id or "").strip()
        if not tid:
            raise HTTPException(status_code=400, detail="task_id 不能为空")
        try:
            row, items = _ub_flatten(t, acc, now)
        except ValueError:
            raise HTTPException(status_code=400, detail="state 非法")
        for ids in items.values():
            if len(ids) > 3000:
                raise HTTPException(status_code=413,
                                    detail="items 超过 3000 条")
        try:
            res = await asyncio.to_thread(st.user_batch_put, row, items)
        except Exception as exc:                            # noqa: BLE001
            skipped.append({"task_id": tid, "reason": str(exc)[:160]})
            continue
        if res.get("conflict"):
            conflicts.append(tid)
            continue
        if res.get("ok"):
            written += 1
        else:
            skipped.append({"task_id": tid,
                            "reason": str(res.get("reason") or "写入失败")})
    out_rows = []
    seen: List[str] = []
    for t in b.tasks:
        tid = str(t.task_id or "").strip()
        if tid in seen:
            continue
        seen.append(tid)
        got = await asyncio.to_thread(st.user_batch_task_get, tid)
        if got:
            out_rows.append(_ub_out(got))
    return {"ok": True, "written": written, "conflicts": conflicts,
            "skipped": skipped, "tasks": out_rows}


@app.get("/api/user/batch/tasks")
async def user_batch_tasks_query(task_id: str = "", sec_uid: str = "",
                                hours: float = 0, batch_id: str = "",
                                state: str = "", limit: int = 100,
                                offset: int = 0, include_legacy: int = 1,
                                account_id: Optional[str] = None
                                ) -> Dict[str, Any]:
    """结果列表查询：仅终态入列，纯本地只读。"""
    if hours < 0:
        raise HTTPException(status_code=400, detail="hours 不能为负")
    if limit <= 0 or limit > 1000:
        raise HTTPException(status_code=400, detail="limit 需在 1..1000")
    if offset < 0:
        raise HTTPException(status_code=400, detail="offset 不能为负")
    if state and state not in _UB_TERMINAL:
        raise HTTPException(status_code=400, detail="state 非法")
    from .auth import current_user_var as _cuv, in_http_request_var as _ihrv
    st = _store()
    owner_id, is_admin = _tenant_scope()
    enforced = (_cuv.get() is not None) or _ihrv.get()
    acc = str(account_id or "").strip()
    if acc and enforced and not is_admin:
        _account_or_409(acc)
    elif not acc and enforced and not is_admin:
        # 非管理员无 account_id 时仅允许看到自己名下账号的任务；无任何账号直接返回空集，绝不落入全表/legacy 扫描
        owned_ids = [a.account_id for a in store().list(owner_id=owner_id, is_admin=False)]
        if not owned_ids:
            return {"ok": True, "account_scoped": False, "count": 0,
                    "total": 0, "limit": int(limit), "offset": int(offset),
                    "running_excluded": 0, "legacy": False,
                    "legacy_unscoped": False, "tasks": []}
    res = await asyncio.to_thread(
        st.user_batch_tasks_list, acc or None, task_id, sec_uid, batch_id,
        float(hours), [state] if state else None, int(limit), int(offset))
    rows = list(res.get("rows") or [])
    # include_legacy: 仅管理员（或无 HTTP 上下文的内部调用）允许扫描未归属账号的历史存量行，非管理员严格隔离
    legacy_used = False
    legacy_unscoped = False
    can_legacy = (is_admin or not enforced) and bool(include_legacy) and (not acc or include_legacy == 2)
    if not rows and can_legacy and not task_id and not sec_uid:
        legacy = await asyncio.to_thread(st.user_batch_legacy_scan, int(limit))
        rows = list(legacy)
        legacy_used = bool(rows)
        legacy_unscoped = legacy_used and bool(acc)
    out_rows: List[Dict[str, Any]] = []
    for r in rows:
        item = _ub_out(r)
        if legacy_unscoped:
            item["legacy_unscoped"] = True
        out_rows.append(item)
    return {"ok": True, "account_scoped": bool(acc), "count": len(rows),
            "total": int(res.get("total") or len(rows)),
            "limit": int(limit), "offset": int(offset),
            "running_excluded": int(res.get("running_excluded") or 0),
            "legacy": legacy_used,
            "legacy_unscoped": legacy_unscoped,
            "tasks": out_rows}


@app.get("/api/user/batch/tasks/{task_id}/items")
async def user_batch_task_items(task_id: str, kind: str, limit: int = 50,
                                offset: int = 0,
                                account_id: Optional[str] = None,
                                request: Request = None
                                ) -> Dict[str, Any]:
    """结果明细查询：计数先取快照，正文 join library_items。"""
    if kind not in ("post", "favorite", "mix"):
        raise HTTPException(status_code=400, detail="kind 非法")
    if limit <= 0 or limit > 200:
        raise HTTPException(status_code=400, detail="limit 需在 1..200")
    if offset < 0:
        raise HTTPException(status_code=400, detail="offset 不能为负")
    tid = str(task_id or "")
    if tid.startswith("legacy:"):
        return {"ok": True, "task_id": tid, "kind": kind,
                "snapshot_count": None, "total": 0, "count": 0,
                "limit": int(limit), "offset": int(offset), "missing": 0,
                "items": [], "legacy": True}
    st = _store()
    task = await asyncio.to_thread(st.user_batch_task_get, tid)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    acc = str(account_id or "")
    owner = str(task.get("account_id") or "")
    # SEC-34: 严格校验任务归属与当前用户租户权限，防止省略 account_id 时的跨租户越权
    if owner and request is not None:
        _verify_account_owner(owner, request)
    if owner and acc and owner != acc:
        raise HTTPException(status_code=403, detail="无权访问该任务")
    col = {"post": "posts_count", "favorite": "fav_count",
           "mix": "mix_count"}[kind]
    res = await asyncio.to_thread(st.user_batch_items, tid, kind,
                                  int(limit), int(offset))
    items = list(res.get("items") or [])
    return {"ok": True, "task_id": tid, "kind": kind,
            "snapshot_count": task.get(col),
            "total": int(res.get("total") or 0), "count": len(items),
            "limit": int(limit), "offset": int(offset),
            "missing": int(res.get("missing") or 0), "items": items}


_FEED_CACHE: "OrderedDict[str, Any]" = OrderedDict()
_FEED_CACHE_MAX = 256
_FEED_CACHE_TTL = 45.0


@app.get("/api/feed")
async def feed(n: int = 16, rounds: int = 2,
               account_id: Optional[str] = None) -> Dict[str, Any]:
    """推荐流 (含轻量前置缓存与异常自愈，秒级响应)。"""
    import time as _t
    target = max(4, min(int(n) or 16, 200))
    try:
        ac, _c, _a = await _aw(account_id)
    except HTTPException as exc:
        if exc.status_code == 403:
            raise
        import logging
        logging.getLogger("douyin.feed").warning("Feed _aw init failed: %s", exc.detail)
        return {"count": 0, "items": [], "rounds": 0, "requested": n, "hint": str(exc.detail)}
    except Exception as e:
        import logging
        logging.getLogger("douyin.feed").warning("Feed _aw init failed: %s", e)
        return {"count": 0, "items": [], "rounds": 0, "requested": n, "hint": str(e)}

    cache_key = f"{getattr(_a, 'owner_id', 'admin')}:{_a.account_id}:{target}"
    now = _t.time()
    cached = _FEED_CACHE.get(cache_key)
    if cached and (now - cached.get("ts", 0) < _FEED_CACHE_TTL) and cached.get("items"):
        _FEED_CACHE.move_to_end(cache_key)
        return {
            "count": len(cached["items"]),
            "items": cached["items"],
            "rounds": cached.get("rounds", 1),
            "requested": target,
            "cached": True
        }

    # 控制在 1~2 轮，首轮拿到即走，消除无意义的 16s 超长等待
    max_rounds = min(max(int(rounds) or 1, 1), 3)
    got: List[Dict[str, Any]] = []
    used_rounds = 0
    try:
        for _ in range(max_rounds):
            try:
                r = await ac.feed_batch(n=max(6, target - len(got)), rounds=1)
                used_rounds += 1
                batch_items = r.get("items") or []
                got.extend(batch_items)
                if len(got) >= target or len(batch_items) == 0:
                    break
            except Exception as loop_e:
                import logging
                logging.getLogger("douyin.feed").warning("Feed loop error: %s", loop_e)
                break
            await asyncio.sleep(0.3)
    except Exception as exc:
        import logging
        logging.getLogger("douyin.feed").warning("Feed outer error: %s", exc)

    seen = set()
    uniq = []
    for a in got:
        aid = str(a.get("aweme_id") or "")
        if aid and aid in seen:
            continue
        seen.add(aid)
        uniq.append(a)
    items = [awamod.slim_aweme(a) for a in uniq][:200]
    out = {"count": len(items), "items": items,
           "rounds": used_rounds, "requested": target}
    if items:
        now = _t.time()
        expired = [k for k, v in _FEED_CACHE.items() if now - v.get("ts", 0) >= _FEED_CACHE_TTL]
        for k in expired:
            _FEED_CACHE.pop(k, None)
        _FEED_CACHE[cache_key] = {"ts": now, "items": items, "rounds": used_rounds}
        _FEED_CACHE.move_to_end(cache_key)
        while len(_FEED_CACHE) > _FEED_CACHE_MAX:
            _FEED_CACHE.popitem(last=False)
    return out


@app.get("/api/search")
async def search(keyword: str, n: int = 30, rounds: int = 2,
                 account_id: Optional[str] = None) -> Dict[str, Any]:
    """搜索。

    任务 8 (2026-10-20): ``nil_info=verify_check`` = 抖音对本账号/本 IP
    要求二次验证 (风控), 不是参数错。之前直接把空结果丢给 UI。
    现在: 未显式指定账号时, 自动用**其它已启用账号**各重试一次 (最多 2
    个); 全都被 verify_check 拦下时如实说明 —— 这时唯一出路是换 IP/
    走浏览器通道, 不再暗示是关键词问题。
    """
    ac, _c, _a = await _aw(account_id)
    r = await ac.search_batch(keyword, n=n, rounds=rounds)
    tried: List[str] = [str(_a.account_id)]
    nil_info = r.get("nil_info")
    if (not (r.get("items") or [])) and nil_info in ("verify_check",) \
            and account_id in (None, ""):
        others = [a.account_id for a in store().list()
                  if bool(a.enabled) and str(a.account_id) != str(_a.account_id)]
        for other in others[:2]:
            try:
                ac2, _c2, a2 = await _aw(other)
                r2 = await ac2.search_batch(keyword, n=n, rounds=1)
            except Exception:                              # noqa: BLE001
                continue
            tried.append(str(getattr(a2, "account_id", other)))
            if r2.get("items"):
                r = {**r2, "failover": True}
                nil_info = None
                break
            nil_info = r2.get("nil_info") or nil_info
    items = [awamod.slim_aweme(a) for a in r["items"]][:200]
    out: Dict[str, Any] = {"keyword": keyword, "count": len(items), "items": items,
                           "status_code": r.get("status_code"),
                           "nil_info": r.get("nil_info") or nil_info,
                           "accounts_tried": tried}
    if not items:
        if r.get("status_code") not in (0, None):
            out["hint"] = ("搜索失败：抖音返回 status_code=%s，可能触发风控/需要验证"
                           % r.get("status_code"))
        elif nil_info == "verify_check":
            out["verify_check"] = True
            out["need_verify"] = True
            out["hint"] = (
                "抖音对本环境要求安全验证（verify_check），触发平台滑块/验证码风控。"
                "请点击下方「手动过滑块验证」完成拼图，验证通过后系统将自动恢复搜索。"
            )
        elif nil_info:
            out["hint"] = ("搜索返回空：抖音要求二次验证（%s），换账号/换 IP 或稍后再试；"
                           "热榜与推荐流不受影响" % nil_info)
        else:
            out["hint"] = "没有搜到结果，换个关键词试试"
    return out


@app.get("/api/hot_search")
async def hot_search(account_id: Optional[str] = None) -> Dict[str, Any]:
    r = await (await _aw(account_id))[0].hot_search()
    return r


@app.get("/api/aweme/comments")
async def aweme_comments(aweme_id: str, max_items: int = 100, limit: int = 20,
                         sort: str = "digg", since: Optional[int] = None,
                         account_id: Optional[str] = None) -> Dict[str, Any]:
    """评论：默认按点赞降序取前 limit 条，支持继续加载（limit 递增）。

    max_items 控制后端实际抓取量（上限 200）；limit 控制本次返回条数。
    since 为秒级时间游标：给定时只返回 create_time 严格大于它的「新评论」（轮询
    增量补拉用），同时返回 newest_time（本次抓取批次的最新 create_time，
    在按 since 过滤之前计算，游标可以一直推进）。
    """
    ac, _c, _a = await _aw(account_id)
    cap = max(1, min(int(max_items), 200))
    want = max(1, min(int(limit), cap))
    # 只抓「本次要显示的条数」：一次抓 100 条要 6 页 × 1.5s ≈ 60s，UI 会像卡死。
    r = await ac.comments_batch(aweme_id, max_items=want)
    items = list(r.get("items") or [])
    newest_time = max((int(x.get("create_time") or 0) for x in items), default=0)
    since_v = None
    if since is not None:
        since_v = int(since)
        items = [x for x in items
                 if int(x.get("create_time") or 0) > since_v]
    if sort == "digg":
        items.sort(key=lambda x: -(int(x.get("digg_count") or 0)))
    elif sort == "time":
        items.sort(key=lambda x: -(int(x.get("create_time") or 0)))
    total = len(items)
    n = max(1, min(int(limit), 200))
    page = items[:n]
    has_more = bool(r.get("has_more")) or (want < cap and total >= want)
    return {"aweme_id": aweme_id, "total_fetched": total,
            "count": len(page), "has_more": has_more,
            "newest_time": newest_time,
            "sort": sort, "pages": r.get("pages"), "cap": cap,
            "items": [{"cid": x.get("cid"), "text": x.get("text"),
                       "digg": x.get("digg_count"),
                       "user": ((x.get("user") or {}).get("nickname")),
                       "reply_count": x.get("reply_comment_total"),
                       "create_time": x.get("create_time")}
                      for x in page]}


# ---------------- 我的内容：作品/日常/推荐/收藏/喜欢/足迹 ----------------

@app.get("/api/me/identity")
async def me_identity(account_id: Optional[str] = None,
                      refresh: bool = False) -> Dict[str, Any]:
    ac, _c, a = await _aw(account_id)
    ca = _state.get("comment_ai")
    if ca is not None:
        r = await ca.identity(a.account_id, ac, refresh=refresh)
    else:
        r = await ac.self_profile()
    if r.get("ok"):
        uid = str((r.get("profile") or {}).get("uid") or "")
        if uid and str((a.sign_material or {}).get("uid") or "") != uid:
            try:
                store().update(a.account_id, uid=uid)
            except Exception:
                pass
    return {"account_id": a.account_id, **r}


@app.get("/api/me/content")
async def me_content(kind: str = "posts", max_items: int = 60,
                     page_size: int = 18, account_id: Optional[str] = None
                     ) -> Dict[str, Any]:
    """登录账号自己的六类内容。

    kind: posts | daily | recommend | favorites(收藏) | likes(喜欢) | history(足迹)
    """
    ac, _c, a = await _aw(account_id)
    ca = _state.get("comment_ai")
    ident = (await ca.identity(a.account_id, ac)) if ca is not None \
        else await ac.self_profile()
    if not ident.get("ok"):
        # 登录态失效时不要直接把页面变成 409 空白：先回本地缓存，
        # 前端再显示“请重新扫码”的明确提示。缓存 key 是账号级+kind。
        kind_norm = (kind or "posts").strip().lower()
        limit = max(1, min(int(max_items or 60), 200))
        cached = _store().my_content_list(a.account_id, kind_norm, limit=limit)
        return {
            "ok": False,
            "account_id": a.account_id,
            "kind": kind_norm,
            "identity": {},
            "count": len(cached),
            "items": cached,
            "cached": True,
            "hint": ident.get("hint") or "登录态可能已失效，请重新扫码登录",
            "status_code": ident.get("status_code"),
            "status_msg": ident.get("status_msg"),
        }
    prof = ident.get("profile") or {}
    sec = str(prof.get("sec_uid") or "")
    uid = str(prof.get("uid") or "")
    if uid and str((a.sign_material or {}).get("uid") or "") != uid:
        try:
            store().update(a.account_id, uid=uid)
        except Exception:
            pass
    n = max(1, min(int(max_items or 60), 200))
    ps = max(1, min(int(page_size or 18), 50))
    kind = (kind or "posts").strip().lower()
    if kind == "posts":
        r = await ac.posts_batch(sec, max_items=n, page_size=ps, resume=False)
        items = [awamod.slim_aweme(x) for x in (r.get("items") or [])]
        meta = {"pages": r.get("pages"), "done": r.get("done"),
                "error": r.get("error")}
    elif kind == "daily":
        r = await ac.daily_batch(sec, max_items=n, page_size=ps)
        items = [awamod.slim_aweme(x) for x in (r.get("items") or [])]
        meta = {"unsupported": r.get("unsupported"), "hint": r.get("hint"),
                "error": r.get("error")}
    elif kind == "recommend":
        r = await ac.feed_batch(n=n, rounds=2)
        items = [awamod.slim_aweme(x) for x in (r.get("items") or [])]
        meta = {"rounds": r.get("rounds")}
    elif kind in ("favorites", "collection", "collections"):
        r = await ac.collections_batch(max_items=n, page_size=ps)
        items = [awamod.slim_aweme(x) for x in (r.get("items") or [])]
        meta = {"status_code": r.get("status_code"),
                "status_msg": r.get("status_msg"),
                "signed": r.get("signed"),
                "error": r.get("error")}
    elif kind in ("likes", "favorite"):
        r = await ac.favorites_batch(sec, max_items=n, page_size=ps,
                                     resume=False)
        items = [awamod.slim_aweme(x) for x in (r.get("items") or [])]
        meta = {"pages": r.get("pages"), "done": r.get("done"),
                "error": r.get("error")}
    elif kind in ("history", "footprint", "footprints"):
        r = await ac.history_batch(max_items=n, page_size=ps)
        items = []
        for x in (r.get("items") or []):
            s = awamod.slim_aweme(x)
            if x.get("_history_time"):
                s["history_time"] = x["_history_time"]
            items.append(s)
        meta = {"status_code": r.get("status_code"),
                "status_msg": r.get("status_msg")}
    else:
        raise HTTPException(status_code=400, detail="未知 kind: %s" % kind)

    try:
        await _store().my_content_upsert_many(a.account_id, kind, items)
    except Exception:
        pass
    return {"ok": True, "account_id": a.account_id, "kind": kind,
            "identity": {k: prof.get(k) for k in
                         ("uid", "sec_uid", "nickname", "aweme_count",
                          "follower_count", "following_count",
                          "collect_count", "watchlater_count")},
            "count": len(items), "items": items, **meta}


@app.get("/api/capability/live")
async def capability_live(request: Request) -> Dict[str, Any]:
    """运维面板「逆向探针」实时运行态数据汇总（仅管理员）。"""
    _require_admin(request)
    from .capability_probe import collect_live_capability
    return collect_live_capability(_settings(), run_sign_probe=False)


@app.post("/api/capability/probe")
async def capability_probe_run(request: Request) -> Dict[str, Any]:
    """运维面板触发一次真实的 a_bogus + web_sign + X-Bogus 签名自检（仅管理员）。"""
    _require_admin(request)
    from .capability_probe import collect_live_capability
    return await asyncio.to_thread(
        collect_live_capability, _settings(), run_sign_probe=True
    )


@app.get("/api/me/cached")
async def me_cached(kind: str = "posts", limit: int = 200,
                    account_id: Optional[str] = None) -> Dict[str, Any]:
    """读取上次抓取的缓存（离线可看）。"""
    a = _account_or_409(account_id)
    items = _store().my_content_list(a.account_id, kind, limit=limit)
    return {"account_id": a.account_id, "kind": kind,
            "count": len(items), "items": items}


# ---------------- 评论 AI ----------------

class CommentAIConfigIn(BaseModel):
    enabled: Annotated[Optional[bool], BeforeValidator(
        _bool_parser_optional("enabled"))] = None
    auto_send: Annotated[Optional[bool], BeforeValidator(
        _bool_parser_optional("auto_send"))] = None
    dry_run: Annotated[Optional[bool], BeforeValidator(
        _bool_parser_optional("dry_run"))] = None
    persona: Optional[str] = None
    prompt: Optional[str] = None
    auto_discover: Optional[bool] = None
    targets: Optional[List[str]] = None
    scan_interval_s: Optional[int] = None
    max_works: Optional[int] = None
    comments_per_work: Optional[int] = None
    max_replies_per_run: Optional[int] = None
    max_replies_per_hour: Optional[int] = None
    max_chars: Optional[int] = None
    reply_to_replies: Optional[bool] = None
    reply_to_self: Optional[bool] = None
    require_approval: Optional[bool] = None
    public_refusal: Optional[bool] = None
    context_turns: Optional[int] = None
    min_comment_chars: Optional[int] = None
    skip_keywords: Optional[List[str]] = None


class CommentAIResolveIn(BaseModel):
    action: str = "dismiss"          # send | dismiss
    text: str = ""


def _comment_ai():
    ca = _state.get("comment_ai")
    if ca is None:
        raise HTTPException(status_code=409, detail="评论 AI 未初始化")
    return ca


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


@app.get("/api/comment_ai/status")
def comment_ai_status(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _account_or_409(account_id)
    return _comment_ai().status(a.account_id)


@app.patch("/api/comment_ai/config")
async def comment_ai_config(b: CommentAIConfigIn,
                            request: Request,
                            account_id: Optional[str] = None
                            ) -> Dict[str, Any]:
    # SEC-07: 修改评论 AI 全局设置必须管理员权限
    _require_admin(request)
    _require_feature("ai_copywriting", request=request)
    a = _account_or_409(account_id)
    sg = _settings()
    patch = {k: v for k, v in b.model_dump().items() if v is not None}
    if "auto_send" in patch or "dry_run" in patch:
        auto = patch.get("auto_send")
        if auto is None:
            # auto_send 与 dry_run 互为反义; dry_run 缺省按 True(只预览)兜底。
            auto = not _as_bool_or_400(patch.get("dry_run"), "dry_run", True)
        auto_bool = _as_bool_or_400(auto, "auto_send", False)
        # 只保留规范键 dry_run 写入（若历史库中已存有 auto_send，Settings.set
        # 会自动镜像同步），同时避免 auto_send 先落库后 dry_run 被拦截导致状态分裂。
        patch.pop("auto_send", None)
        patch["dry_run"] = not auto_bool
    changed = []
    for key, val in patch.items():
        r = await sg.set("comment_ai.%s" % key, val, by="api")
        if not r.get("ok"):
            raise HTTPException(status_code=400,
                                detail=r.get("error") or "设置失败")
        changed.append(key)
    return {"ok": True, "changed": changed,
            **_comment_ai().status(a.account_id)}


class CommentAIScanIn(BaseModel):
    target: Optional[str] = None


class CommentAITargetToggleIn(BaseModel):
    enabled: bool = True
    account_id: Optional[str] = None
    desc: str = ""


class CommentAIPreviewIn(BaseModel):
    comment_text: str = ""
    aweme_desc: str = ""
    author: str = "网友"
    mode: str = "own_reply"
    topic_prompt: str = ""
    video_url: str = ""
    auto_recognize: bool = True
    persona_override: Optional[str] = None
    prompt_override: Optional[str] = None
    account_id: Optional[str] = None


class CommentAIRecognizeVideoIn(BaseModel):
    target: str
    with_vision: bool = True
    force_refresh: bool = False
    account_id: Optional[str] = None


class OtherVideoSearchIn(BaseModel):
    keyword: str
    count: int = 12
    account_id: Optional[str] = None


class OtherVideoPreviewBatchIn(BaseModel):
    videos: List[Dict[str, Any]]
    reply_mode: str = "ai_topic"
    topic_prompt: str = ""
    templates: List[str] = Field(default_factory=list)
    persona_override: str = ""
    prompt_override: str = ""
    auto_recognize: bool = True
    with_vision: bool = True
    account_id: Optional[str] = None


class OtherVideoPublishBatchIn(BaseModel):
    items: List[Dict[str, Any]]
    confirm: bool = False
    min_interval_s: float = 4.0
    max_interval_s: float = 8.0
    account_id: Optional[str] = None


@app.post("/api/comment_ai/scan")
async def comment_ai_scan(request: Request,
                          b: Optional[CommentAIScanIn] = None,
                          account_id: Optional[str] = None,
                          force: bool = True) -> Dict[str, Any]:
    _require_feature("ai_copywriting", request=request)
    a = _account_or_409(account_id)
    target_aweme_id: Optional[str] = None
    raw_target = (b.target or "").strip() if b and b.target else ""
    if raw_target:
        m = re.search(r"(\d{18,20})", raw_target)
        if m:
            target_aweme_id = m.group(1)
        elif "douyin.com" in raw_target or "iesdouyin.com" in raw_target:
            try:
                ac, _c, _a = await _aw(a.account_id)
                resolved = await ac.resolve_aweme_id(raw_target)
                if resolved:
                    target_aweme_id = str(resolved)
            except Exception:
                pass
    return await _comment_ai().scan(
        a.account_id, manual=True, force=force, target_aweme_id=target_aweme_id
    )


@app.post("/api/comment_ai/discover")
async def comment_ai_discover(request: Request,
                              account_id: Optional[str] = None) -> Dict[str, Any]:
    """主动拉取并刷新当前账号自己的全部最新作品清单。"""
    _require_feature("ai_copywriting", request=request)
    a = _account_or_409(account_id)
    ac, _c, _a = await _aw(a.account_id)
    found = await _comment_ai().discover(a.account_id, ac)
    return {
        "ok": True,
        "account_id": a.account_id,
        "discovered": len(found),
        "targets": _store().comment_ai_targets(a.account_id),
    }


@app.post("/api/comment_ai/targets/{aweme_id}/toggle")
async def comment_ai_target_toggle(aweme_id: str,
                                   b: CommentAITargetToggleIn,
                                   request: Request) -> Dict[str, Any]:
    """为指定自己的作品开启或暂停 AI 自动回复。"""
    _require_feature("ai_copywriting", request=request)
    a = _account_or_409(b.account_id)
    return await _comment_ai().set_target_enabled(
        a.account_id, aweme_id, bool(b.enabled), desc=b.desc
    )


@app.post("/api/comment_ai/recognize_video")
async def comment_ai_recognize_video(b: CommentAIRecognizeVideoIn,
                                     request: Request) -> Dict[str, Any]:
    """粘贴抖音视频链接/分享文案/视频ID，自动识别视频标题、标签、画面内容与热评焦点。"""
    _require_feature("ai_copywriting", request=request)
    u = _current_user(request)
    uid = str(u.get("id") or "")
    is_admin = (u.get("role") == "admin")
    aid = ""
    if b.account_id:
        aid = _account_or_409(b.account_id).account_id
    else:
        try:
            aid = _account_or_409(None).account_id
        except HTTPException as he:
            if he.status_code == 403:
                raise
            aid = ""
        except Exception:
            aid = ""
    return await _comment_ai().recognize_video_target(
        aid,
        b.target,
        with_vision=bool(b.with_vision),
        force_refresh=bool(b.force_refresh),
        uid=uid,
        is_admin=is_admin,
    )


@app.post("/api/comment_ai/other_videos/search")
async def comment_ai_other_videos_search(b: OtherVideoSearchIn,
                                         request: Request) -> Dict[str, Any]:
    """独立流程「评论他人视频」：按关键词搜索他人视频列表。"""
    _require_feature("ai_copywriting", request=request)
    a = _account_or_409(b.account_id)
    return await _comment_ai().search_other_videos(a.account_id, b.keyword, count=b.count)


@app.post("/api/comment_ai/other_videos/preview_batch")
async def comment_ai_other_videos_preview_batch(b: OtherVideoPreviewBatchIn,
                                                request: Request) -> Dict[str, Any]:
    """独立流程「评论他人视频」：批量自动识别视频内容并生成观众视角评论预览（不外发）。"""
    _require_feature("ai_copywriting", request=request)
    u = _current_user(request)
    uid = str(u.get("id") or "admin")
    is_admin = (u.get("role") == "admin")
    a = _account_or_409(b.account_id)
    return await _comment_ai().preview_other_videos_batch(
        a.account_id,
        b.videos,
        reply_mode=b.reply_mode,
        topic_prompt=b.topic_prompt,
        templates=b.templates,
        persona_override=b.persona_override,
        prompt_override=b.prompt_override,
        auto_recognize=bool(b.auto_recognize),
        with_vision=bool(b.with_vision),
        uid=uid,
        is_admin=is_admin,
    )


@app.post("/api/comment_ai/other_videos/publish_batch")
async def comment_ai_other_videos_publish_batch(b: OtherVideoPublishBatchIn,
                                                request: Request) -> Dict[str, Any]:
    """独立流程「评论他人视频」：通过写闸门安全批量发表一级公开评论。"""
    _require_feature("ai_copywriting", request=request)
    a = _account_or_409(b.account_id)
    return await _comment_ai().publish_other_videos_batch(
        a.account_id,
        b.items,
        confirm=bool(b.confirm),
        min_interval_s=b.min_interval_s,
        max_interval_s=b.max_interval_s,
    )


@app.post("/api/comment_ai/preview")
async def comment_ai_preview(b: CommentAIPreviewIn,
                             request: Request) -> Dict[str, Any]:
    """试测 AI 评论生成效果（支持自动识别视频内容及「给别人视频写评论」与「回复自己作品评论」双视角，绝不对外发布）。"""
    _require_feature("ai_copywriting", request=request)
    u = _current_user(request)
    uid = str(u.get("id") or "admin")
    is_admin = (u.get("role") == "admin")
    a = _account_or_409(b.account_id)
    return await _comment_ai().preview_reply(
        a.account_id,
        b.comment_text,
        aweme_desc=b.aweme_desc,
        author=b.author or "网友",
        mode=b.mode or "own_reply",
        topic_prompt=b.topic_prompt or "",
        video_url=b.video_url or "",
        auto_recognize=bool(b.auto_recognize),
        persona_override=b.persona_override,
        prompt_override=b.prompt_override,
        uid=uid,
        is_admin=is_admin,
    )


@app.get("/api/comment_ai/pending")
def comment_ai_pending(account_id: Optional[str] = None,
                       limit: int = 100) -> Dict[str, Any]:
    a = _account_or_409(account_id)
    rows = _store().comment_ai_jobs(a.account_id, status="pending", limit=limit)
    return {"account_id": a.account_id, "count": len(rows), "items": rows}


@app.post("/api/comment_ai/pending/{rid}/resolve")
async def comment_ai_resolve(rid: int, b: CommentAIResolveIn) -> Dict[str, Any]:
    job = _store().comment_ai_job(rid)
    if not job:
        return {"ok": False, "error": "记录不存在"}
    # 严格校验证该待审评论任务归属当前租户，禁止越权操作他人待审队列
    _account_or_409(str(job.get("account_id") or ""))
    return await _comment_ai().resolve(rid, b.action, b.text, by="api")


# ---------------- Web AI 助手（每用户一条会话） ----------------

class AIPersonaIn(BaseModel):
    persona: str = ""


@app.get("/api/ai/persona")
def ai_persona(request: Request = None) -> Dict[str, Any]:
    """获取机器人人设（普通用户读取个人专属人设并回退全局默认，管理员读取全局配置）。"""
    from . import ai_safety as safety
    sg = _state.get("settings")
    st = _state.get("store") or (getattr(sg, "store", None) if sg is not None else None)
    global_custom = str(sg.get("ai.web_chat_persona", "") or "") if sg else ""
    u = _current_user(request) if request is not None else get_current_user()
    uid = str((u or {}).get("id") or "").strip()
    is_admin = ((u or {}).get("role") == "admin")
    scope = "global"
    custom = global_custom
    if not is_admin and uid:
        scope = "user"
        user_val = None
        if st is not None:
            user_val = st.get_setting(f"ai.web_chat_persona.{uid}", None)
        elif sg is not None:
            user_val = sg.get(f"ai.web_chat_persona_users.{uid}", None)
        if user_val is not None and str(user_val).strip():
            custom = str(user_val)
    summary = safety.safety_policy_summary()
    return {
        "ok": True,
        "scope": scope,
        "persona_name": safety.PERSONA_NAME,
        "default_persona": safety.DEFAULT_PERSONA,
        "custom_persona": custom,
        "current_persona": custom.strip() or safety.DEFAULT_PERSONA,
        **summary,
    }


@app.post("/api/ai/persona")
async def ai_set_persona(b: AIPersonaIn, request: Request) -> Dict[str, Any]:
    """管理员保存全局 AI 人设；普通用户仅保存个人租户专属人设，绝不覆盖全局配置。"""
    sg = _state.get("settings")
    if not sg:
        raise HTTPException(status_code=500, detail="Settings 未就绪")
    u = _current_user(request)
    uid = str((u or {}).get("id") or "").strip()
    is_admin = ((u or {}).get("role") == "admin")
    val = (b.persona or "").strip()
    from . import ai_safety as safety
    if is_admin:
        await sg.set("ai.web_chat_persona", val)
        return {
            "ok": True,
            "scope": "global",
            "custom_persona": val,
            "current_persona": val or safety.DEFAULT_PERSONA,
            "message": "全局 AI 人设配置已保存并立即生效！后续对话将默认采用此设定",
        }
    if not uid:
        raise HTTPException(status_code=401, detail="请先登录账号后再自定义 AI 人设")
    st = _state.get("store") or getattr(sg, "store", None)
    if st is not None:
        await st.set_setting(f"ai.web_chat_persona.{uid}", val, by=f"user:{uid}")
    else:
        await sg.set(f"ai.web_chat_persona_users.{uid}", val, by=f"user:{uid}")
    global_custom = str(sg.get("ai.web_chat_persona", "") or "")
    return {
        "ok": True,
        "scope": "user",
        "custom_persona": val,
        "current_persona": val or global_custom.strip() or safety.DEFAULT_PERSONA,
        "message": "个人 AI 人设配置已保存并立即生效！仅对当前账号生效，不影响其他用户",
    }


def _scoped_ai_user_key(request: Request, raw_key: Optional[str]) -> str:
    """计算租户隔离的 AI 会话键，杜绝不同用户之间串号/相互污染会话历史。"""
    u = _current_user(request)
    uid = str(u.get("id") or "admin").strip()
    raw = (raw_key or "default").strip() or "default"
    if raw.startswith(f"{uid}:"):
        return raw
    return f"{uid}:{raw}"


class AIChatIn(BaseModel):
    message: str
    user_key: Optional[str] = None
    search: Optional[bool] = None
    reset: bool = False
    temperature: float = 0.6


@app.post("/api/ai/chat")
async def ai_chat(b: AIChatIn, request: Request) -> Dict[str, Any]:
    ca = _state.get("ai_chat")
    if ca is None:
        raise HTTPException(status_code=409, detail="AI 助手未初始化")
    scoped_key = _scoped_ai_user_key(request, b.user_key)
    r = await ca.chat(scoped_key, b.message,
                      search=b.search, reset=b.reset,
                      temperature=b.temperature)
    if not r.get("ok"):
        raise HTTPException(status_code=400,
                            detail={"error": r.get("error"),
                                    "kind": r.get("kind")})
    r["client_user_key"] = b.user_key or "default"
    return r


@app.get("/api/ai/chat/history")
def ai_chat_history(request: Request,
                    user_key: Optional[str] = None,
                    limit: Optional[int] = None) -> Dict[str, Any]:
    ca = _state.get("ai_chat")
    if ca is None:
        raise HTTPException(status_code=409, detail="AI 助手未初始化")
    scoped_key = _scoped_ai_user_key(request, user_key)
    res = ca.history(scoped_key, limit=limit)
    res["client_user_key"] = user_key or "default"
    return res


@app.post("/api/ai/chat/clear")
async def ai_chat_clear(request: Request, user_key: Optional[str] = None) -> Dict[str, Any]:
    ca = _state.get("ai_chat")
    if ca is None:
        raise HTTPException(status_code=409, detail="AI 助手未初始化")
    scoped_key = _scoped_ai_user_key(request, user_key)
    res = await ca.clear(scoped_key)
    res["client_user_key"] = user_key or "default"
    return res


@app.get("/api/ai/chat/sessions")
def ai_chat_sessions(request: Request) -> Dict[str, Any]:
    ca = _state.get("ai_chat")
    if ca is None:
        raise HTTPException(status_code=409, detail="AI 助手未初始化")
    u = _current_user(request)
    uid = str(u.get("id") or "admin").strip()
    is_admin = (u.get("role") == "admin")
    data = ca.sessions()
    all_sess = data.get("sessions") or []
    if is_admin:
        return data
    prefix = f"{uid}:"
    user_sess = []
    for s in all_sess:
        uk = str(s.get("user_key") or "")
        if uk.startswith(prefix):
            sc = dict(s)
            sc["client_key"] = uk[len(prefix):]
            user_sess.append(sc)
    return {"sessions": user_sess, "stats": {"count": len(user_sess)}}


@app.get("/api/websearch")
async def websearch_api(q: str, n: int = 5) -> Dict[str, Any]:
    """DuckDuckGo 搜索（无需 API Key）。"""
    from . import websearch as ws
    r = await ws.search_context(q, n=max(1, min(int(n or 5), 10)))
    return r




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


class AddRoomIn(BaseModel):
    room_id: str
    lottery_id: Optional[str] = None
    anchor_id: Optional[str] = None
    sec_anchor_id: Optional[str] = None
    account_id: Optional[str] = None


@app.get("/api/collector/status")
def collector_status(account_id: Optional[str] = None) -> Dict[str, Any]:
    try:
        a = _account_or_409(account_id)
    except HTTPException:
        return {"bound": False, "active_rooms": 0, "rooms": []}
    m = get_manager(a.account_id)
    return {"account_id": a.account_id, "bound": bool(m and m.client),
            **(m.status() if m else {})}


@app.get("/api/collector/rooms")
def collector_rooms(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _account_or_409(account_id)
    m = get_manager(a.account_id)
    return (m.status() if m else {"account_id": a.account_id,
                                  "rooms": [], "active_rooms": 0})


@app.post("/api/collector/rooms")
async def collector_add(body: AddRoomIn,
                        account_id: Optional[str] = None) -> Dict[str, Any]:
    m = _mgr(body.account_id or account_id)
    return await m.add_room(body.room_id, body.lottery_id, body.anchor_id,
                            body.sec_anchor_id)


@app.delete("/api/collector/rooms/{room_id}")
async def collector_del(room_id: str,
                        account_id: Optional[str] = None) -> Dict[str, Any]:
    m = _mgr(account_id)
    return await m.remove_room(room_id)


# ---------------- 默认监控房间 + 自检 ----------------

class DefaultRoomsIn(BaseModel):
    # 兼容三种字段名: 前端统一用 room_ids, 旧脚本可能用 rooms/default_rooms。
    room_ids: Optional[List[str]] = None
    rooms: Optional[List[str]] = None
    default_rooms: Optional[List[str]] = None
    account_id: Optional[str] = None


@app.get("/api/collector/default_rooms")
def collector_default_rooms(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _account_or_409(account_id)
    ids = _default_rooms_ids(a.account_id)
    m = get_manager(a.account_id)
    return {"ok": True, "account_id": a.account_id,
            "room_ids": ids, "count": len(ids),
            "active_rooms": (m.status()["active_rooms"] if m else 0)}


@app.put("/api/collector/default_rooms")
async def collector_set_default_rooms(body: DefaultRoomsIn,
                                      account_id: Optional[str] = None
                                      ) -> Dict[str, Any]:
    raw = body.room_ids
    if raw is None:
        raw = body.rooms
    if raw is None:
        raw = body.default_rooms
    a = _account_or_409(body.account_id or account_id)
    ids = normalize_room_ids(raw or [])
    sg = _settings()
    r = await sg.set(_default_rooms_key(a.account_id), ids, by="api")
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r.get("error") or "保存失败")
    m = get_manager(a.account_id)
    if not m or not m.client:
        return {"ok": True, "account_id": a.account_id, "room_ids": ids,
                "applied": False,
                "note": "采集器未绑定账号, 已保存配置, 下次启动生效"}
    res = await m.apply_default_rooms(ids, remove_missing=True)
    return {"ok": True, "account_id": a.account_id, **res}


@app.post("/api/collector/healthcheck")
async def collector_healthcheck(account_id: Optional[str] = None) -> Dict[str, Any]:
    """对每个在采房间做一次轻量 room_info 请求, 返回状态/标题/延迟。"""
    m = _mgr(account_id)
    return await m.healthcheck()


async def _follow_feed_once(limit: int = 0,
                            account_id: Optional[str] = None) -> Dict[str, Any]:
    """拉取「关注」里正在播的房间并挂到采集器（API 与定时任务共用）。"""
    m = _mgr(account_id)
    w, _c, _a = await _wa(m.account_id)
    r = await w.follow_feed()
    rooms = ((r.get("data") or {}).get("data") or [])
    ids = [(it.get("room") or {}).get("id_str") for it in rooms]
    ids = [x for x in ids if x]
    if limit:
        ids = ids[:limit]
    ok, errs = 0, []
    for rid in ids:
        res = await m.add_room(rid)
        if res.get("ok"):
            ok += 1
        else:
            errs.append({"room_id": rid, "error": res.get("error")})
    return {"account_id": m.account_id, "candidates": len(ids),
            "added": ok, "errors": errs,
            "active_rooms": m.status()["active_rooms"]}


@app.post("/api/collector/start_feed")
async def collector_start_feed(limit: int = 0,
                               account_id: Optional[str] = None) -> Dict[str, Any]:
    """一键开始: 拉取开播列表并全部挂载。"""
    return await _follow_feed_once(limit, account_id)


@app.post("/api/collector/stop_all")
async def collector_stop_all(request: Request,
                             account_id: Optional[str] = None,
                             all_accounts: bool = False) -> Dict[str, Any]:
    # SEC-11: 全局停止所有采集器需管理员权限；单账号需租户归属校验
    if all_accounts:
        _require_admin(request)
        out = []
        total = 0
        for m in all_managers():
            n = await m.stop_all()
            total += n
            out.append({"account_id": m.account_id, "stopped": n})
        return {"stopped": total, "accounts": out}
    m = _mgr(account_id)
    _verify_account_owner(m.account_id, request)
    return {"account_id": m.account_id, "stopped": await m.stop_all()}


@app.post("/api/collector/purge_offline")
async def collector_purge_offline(account_id: Optional[str] = None) -> Dict[str, Any]:
    """清理已下播/连续离线的房间（避免 0 值样本污染列表与趋势）。"""
    m = _mgr(account_id)
    n = await m.purge_offline()
    return {"account_id": m.account_id, "removed": n,
            "active_rooms": m.status()["active_rooms"]}


class ScheduleIn(BaseModel):
    follow_enabled: Optional[bool] = None
    follow_interval_min: Optional[int] = None
    follow_limit: Optional[int] = None
    account_id: Optional[str] = None


def _schedule_path(account_id: str, field: str) -> str:
    return "%s.%s" % (_acct_setting_path("schedule", account_id), field)


def _schedule_cfg(account_id: str) -> Dict[str, Any]:
    sg = _settings()

    def _get(field: str, default: Any) -> Any:
        value = sg.get(_schedule_path(account_id, field))
        if value is None:
            value = sg.get("schedule.%s" % field)
        return default if value is None else value

    return {
        "follow_enabled": bool(_get("follow_enabled", False)),
        "follow_interval_min": int(_get("follow_interval_min", 30) or 30),
        "follow_limit": int(_get("follow_limit", 0) or 0),
    }


def _sched_runtime(account_id: str) -> Dict[str, Any]:
    rt = _state.setdefault("schedule_runtime", {})
    return rt.setdefault(account_id, {})


def _schedule_state(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _account_or_409(account_id)
    m = get_manager(a.account_id)
    ai = _state.get("ai_scheduler")
    cfg = _schedule_cfg(a.account_id)
    rt = _sched_runtime(a.account_id)
    return {
        "account_id": a.account_id,
        **cfg,
        "last_run": rt.get("last_run"),
        "last_result": rt.get("last_result"),
        "last_error": rt.get("last_error"),
        "collector": m.status() if m else None,
        "ai": ai.status() if ai is not None else None,
    }


@app.get("/api/schedule")
def schedule_status(account_id: Optional[str] = None) -> Dict[str, Any]:
    return _schedule_state(account_id)


@app.patch("/api/schedule")
async def schedule_set(b: ScheduleIn,
                       account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _account_or_409(b.account_id or account_id)
    sg = _settings()
    mapping = {
        "follow_enabled": b.follow_enabled,
        "follow_interval_min": b.follow_interval_min,
        "follow_limit": b.follow_limit,
    }
    changed = []
    for field, val in mapping.items():
        if val is None:
            continue
        if field.endswith("_min"):
            val = max(5, min(240, int(val)))
        if field.endswith("_limit"):
            val = max(0, min(50, int(val)))
        path = _schedule_path(a.account_id, field)
        r = await sg.set(path, val, by="api")
        if not r.get("ok"):
            raise HTTPException(status_code=400, detail=r.get("error") or "设置失败")
        changed.append(path)
    return {"ok": True, "changed": changed, **_schedule_state(a.account_id)}


@app.post("/api/schedule/run_now")
async def schedule_run_now(account_id: Optional[str] = None) -> Dict[str, Any]:
    a = _account_or_409(account_id)
    cfg = _schedule_cfg(a.account_id)
    res = await _follow_feed_once(cfg["follow_limit"], a.account_id)
    rt = _sched_runtime(a.account_id)
    rt["last_run"] = time.time()
    rt["last_result"] = {"ts": time.time(), **res}
    rt["last_error"] = None
    return {"ok": True, **res}


async def _maintenance_loop() -> None:
    """周期性数据治理: 聚合 + 清理。

    之前 store.rollup_room_1m() 与 store.prune() **都没有调用点** ——
    意味着: (1) room_1m 聚合表永远是空的 (死表); (2) room_samples /
    danmaku / gift_events / event_log 无限增长 (实测库已 63MB 且在涨)。

    ⚠ **顺序不能反**: 必须先 rollup 把 room_samples 聚合进 room_1m,
    再 prune 删原始行。反了的话聚合的数据源已经被删, 历史趋势就断了。

    保留策略 (沿用 store.prune 的既定语义, 见其 docstring):
      * 原始采样数据 (room_samples / danmaku / gift_events / aweme_stats): 30 天
      * 事件日志 (event_log): 90 天 (raw_days * 3)
      * 聚合数据 (room_1m): 365 天
    """
    # 启动后先等一会儿, 让采集器把数据写进来再聚合
    await asyncio.sleep(120)
    last_rollup = 0.0
    last_prune = 0.0
    while True:
        try:
            now = time.time()
            st = _store()
            # rollup: 每 10 分钟一次
            if now - last_rollup >= 600:
                last_rollup = now
                try:
                    n = st.rollup_room_1m()
                    if n:
                        logging.getLogger(__name__).info(
                            "[maint] room_1m 聚合 %d 行", n)
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        "[maint] rollup 失败: %s: %s",
                        type(exc).__name__, exc)
            # prune: 每天一次
            if now - last_prune >= 86400:
                last_prune = now
                try:
                    out = st.prune(raw_days=30)
                    logging.getLogger(__name__).info(
                        "[maint] 清理完成: %s",
                        {k: v for k, v in out.items() if v})
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        "[maint] prune 失败: %s: %s",
                        type(exc).__name__, exc)
        except Exception as exc:                          # noqa: BLE001
            logging.getLogger(__name__).warning(
                "[maint] 维护循环异常: %s: %s", type(exc).__name__, exc)
        await asyncio.sleep(60)


async def _schedule_loop() -> None:
    """定时追更：每个启用账号按各自的间隔追「关注」在播房间。"""
    while True:
        await asyncio.sleep(20)
        for acct in store().list():
            if not acct.enabled:
                continue
            try:
                cfg = _schedule_cfg(acct.account_id)
                if not cfg["follow_enabled"]:
                    continue
                interval = max(5, min(240, cfg["follow_interval_min"])) * 60
                rt = _sched_runtime(acct.account_id)
                last = float(rt.get("last_run", 0) or 0)
                if time.time() - last < interval:
                    continue
                rt["last_run"] = time.time()
                res = await _follow_feed_once(cfg["follow_limit"],
                                              acct.account_id)
                rt["last_result"] = {"ts": time.time(), **res}
                rt["last_error"] = None
                await _store().log_event("schedule.follow", res,
                                         source="schedule")
            except Exception as e:                          # noqa: BLE001
                _sched_runtime(acct.account_id)["last_error"] = \
                    "%s: %s" % (type(e).__name__, e)


def _lreg() -> Any:
    return _state.get("llm_reg")


def _llm_crypto_status() -> Dict[str, Any]:
    try:
        from .cryptobox import default_key_path, get_box
        box = get_box(default_key_path())
        algo = box.algo
        return {"algo": algo() if callable(algo) else algo,
                "key_path": getattr(box, "key_path", None)}
    except Exception as e:
        return {"error": str(e)[:120]}


def _lrt() -> Any:
    return _state.get("llm_router")


async def _llm_probe_loop(reg: Any, rt: Any) -> None:
    """后台周期测活: 到点的 provider/key 自动探测 (含被禁用的)。"""
    while True:
        try:
            await asyncio.sleep(30)
            tick = int((_state.get("settings") or {}).get(
                "ai.probe_tick_s", 30) or 30)
            if tick != 30:
                await asyncio.sleep(max(0, tick - 30))
            await rt.probe_all_due()
        except asyncio.CancelledError:
            return
        except Exception:
            await asyncio.sleep(30)


class LlmProviderIn(BaseModel):
    name: str
    base_url: str
    kind: str = "openai_compatible"
    headers: Optional[Dict[str, str]] = None
    probe_interval_s: int = 300
    probe_timeout_s: int = 15
    probe_mode: str = "auto"


class LlmModelIn(BaseModel):
    model_name: str
    display_name: Optional[str] = None
    enabled: bool = False
    priority: int = 100
    max_tokens: int = 2048
    temperature: float = 0.3


class LlmKeyIn(BaseModel):
    secret: str
    label: Optional[str] = None
    probe_interval_s: Optional[int] = None


class LlmRevealIn(BaseModel):
    confirm_tail: str


class LlmChatIn(BaseModel):
    messages: List[Dict[str, str]]
    only_model_ids: Optional[List[str]] = None
    max_tokens: Optional[int] = None
    temperature: Optional[float] = None
    mode: Optional[str] = None          # serial | parallel, 覆盖全局


def _filter_llm_credentials_for_user(
    creds: List[Dict[str, Any]], request: Request
) -> List[Dict[str, Any]]:
    """HIGH-02: 普通用户仅可见自己命名空间 `[u:<uid>]` 下的 LLM 凭据。"""
    u = _current_user(request)
    if (u or {}).get("role") == "admin":
        return creds
    uid = str((u or {}).get("id") or "").strip()
    if not uid or (u or {}).get("role") == "anonymous":
        return []
    prefix = f"[u:{uid}]"
    return [c for c in creds if str((c or {}).get("label") or "").startswith(prefix)]


def _assert_llm_key_owner(reg: Any, cid: str, request: Request) -> Dict[str, Any]:
    """HIGH-02: 校验当前用户有权操作指定 LLM 凭据（管理员或 `[u:<uid>]` 归属者）。"""
    row = reg.get_credential(cid)
    if not row:
        raise HTTPException(status_code=404, detail="凭据不存在")
    u = _current_user(request)
    if (u or {}).get("role") == "admin":
        return row
    uid = str((u or {}).get("id") or "").strip()
    if not uid or (u or {}).get("role") == "anonymous":
        raise HTTPException(status_code=401, detail="需要登录")
    lbl = str(row.get("label") or "")
    if not lbl.startswith(f"[u:{uid}]"):
        raise HTTPException(status_code=403, detail="无权操作其他租户的凭据")
    return row


@app.get("/api/llm/providers")
def llm_providers(request: Request) -> Dict[str, Any]:
    """provider + 模型 + 账号池总览。凭据只返回掩码, 永不返回密文。"""
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    providers = reg.list_providers()
    models: List[Dict[str, Any]] = []
    for p in providers:
        for m in reg.list_models(p["id"], with_stats=True):
            m = dict(m)
            m["provider_name"] = p["name"]
            models.append(m)
    creds = _filter_llm_credentials_for_user(reg.list_all_credentials(), request)
    return {"providers": providers,
            "models": models,
            "credentials": creds,
            "chain": reg.chain_preview(),
            "stats": reg.stats()}


@app.post("/api/llm/providers")
async def llm_add_provider(b: LlmProviderIn, request: Request) -> Dict[str, Any]:
    # SEC-12: LLM 供应商增删改必须管理员权限
    _require_admin(request)
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        return await reg.add_provider(b.name, b.base_url, b.kind, b.headers,
                                      b.probe_interval_s, b.probe_timeout_s,
                                      b.probe_mode)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.patch("/api/llm/providers/{pid}")
async def llm_update_provider(pid: str, b: Dict[str, Any], request: Request) -> Dict[str, Any]:
    _require_admin(request)
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        return await reg.update_provider(pid, b)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/api/llm/providers/{pid}")
async def llm_delete_provider(pid: str, request: Request) -> Dict[str, Any]:
    _require_admin(request)
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        return await reg.delete_provider(pid)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/llm/providers/{pid}/models")
async def llm_add_model(pid: str, b: LlmModelIn, request: Request) -> Dict[str, Any]:
    _require_admin(request)
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        return await reg.add_model(pid, b.model_name, b.display_name,
                                   b.enabled, b.priority, b.max_tokens,
                                   b.temperature)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.patch("/api/llm/models/{mid}")
async def llm_update_model(mid: str, b: Dict[str, Any], request: Request) -> Dict[str, Any]:
    """选中/取消选中。系统永不自动改写 enabled。"""
    _require_admin(request)
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        return await reg.update_model(mid, b)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/api/llm/models/{mid}")
async def llm_delete_model(mid: str, request: Request) -> Dict[str, Any]:
    _require_admin(request)
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    return await reg.delete_model(mid)


@app.post("/api/llm/providers/{pid}/keys")
async def llm_add_key(pid: str, b: LlmKeyIn) -> Dict[str, Any]:
    """导入 API Key -> 加密存储。响应永不含明文。"""
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    try:
        row = await reg.add_credential(pid, b.secret, label=(b.label or ""),
                                       probe_interval_s=b.probe_interval_s)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    await _store().log_event("llm.key_added",
                             {"id": row.get("id"), "provider": pid,
                              "label": b.label,
                              "masked": row.get("secret_masked")})
    return row


@app.get("/api/llm/keys")
def llm_keys(request: Request, provider_id: Optional[str] = None) -> Dict[str, Any]:
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    creds = (reg.list_credentials(provider_id)
             if provider_id else reg.list_all_credentials())
    return {"credentials": _filter_llm_credentials_for_user(creds, request),
            "crypto": _llm_crypto_status()}


@app.post("/api/llm/keys/{cid}/reveal")
async def llm_reveal_key(cid: str, b: LlmRevealIn,
                         request: Request) -> Dict[str, Any]:
    """点选查看全文: 需提供正确的后4位。返回前写审计日志。

    租户隔离: 与下方 delete 端点同规则 —— 只有管理员可查看任意凭据;
    普通租户只能查看自己命名空间(`[u:<uid>]`)下的凭据。
    """
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    row = _assert_llm_key_owner(reg, cid, request)
    if not b.confirm_tail or b.confirm_tail != row["secret_tail"]:
        raise HTTPException(status_code=400, detail="后4位校验失败")
    try:
        plain = reg.reveal_credential(cid)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    try:
        await _store().log_event("llm.key_revealed",
                                 {"id": cid, "label": row.get("label"),
                                  "masked": row.get("secret_masked")})
    except Exception:
        pass
    return {"id": cid, "label": row.get("label"), "secret": plain,
            "masked": row["secret_masked"]}


@app.delete("/api/llm/keys/{cid}")
async def llm_delete_key(cid: str, request: Request) -> Dict[str, Any]:
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    _assert_llm_key_owner(reg, cid, request)
    return await reg.delete_credential(cid)


@app.post("/api/llm/keys/{cid}/state")
async def llm_set_key_state(cid: str, b: Dict[str, Any], request: Request) -> Dict[str, Any]:
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    _assert_llm_key_owner(reg, cid, request)
    st = b.get("state")
    if st not in ("active", "cooldown", "revoked"):
        raise HTTPException(status_code=400, detail="state 非法")
    return await reg.set_credential_state(cid, st, b.get("reason"))


@app.post("/api/llm/keys/{cid}/probe")
async def llm_probe_key(cid: str, request: Request) -> Dict[str, Any]:
    rt = _lrt()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    row = _assert_llm_key_owner(reg, cid, request)
    return await rt.probe_credential(row["provider_id"], cid)


@app.post("/api/llm/providers/{pid}/probe")
async def llm_probe_provider(pid: str, request: Request, deep: bool = False) -> Dict[str, Any]:
    _require_admin(request)
    rt = _lrt()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    return await rt.probe_provider(pid, deep=deep)


@app.post("/api/llm/probe_all")
async def llm_probe_all(request: Request) -> Dict[str, Any]:
    _require_admin(request)
    rt = _lrt()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    return await rt.probe_all_due()


@app.get("/api/llm/chain")
def llm_chain() -> Dict[str, Any]:
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    return {"chain": reg.resolve_chain(None),
            "preview": reg.chain_preview(),
            "mode": (_lrt().failover_mode if _lrt() else "serial")}


@app.get("/api/llm/health")
def llm_health() -> Dict[str, Any]:
    rt = _lrt()
    reg = _lreg()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    return {"stats": rt.stats, "mode": rt.failover_mode,
            "registry": reg.stats(),
            "crypto": _llm_crypto_status(),
            "probe_log": reg.probe_log(20)}


@app.delete("/api/llm/probe_log")
async def llm_clear_probe_log(request: Request) -> Dict[str, Any]:
    _require_admin(request)
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    out = await reg.delete_probe_log()
    return {"ok": True, **(out or {})}


_CTX_CHAR_LIMIT = 4000


def _scan_messages(messages: List[Dict[str, str]]) -> Tuple[Tuple[str, ...], int]:
    """入参闸门: 只扫 ``user``/``assistant`` 正文, 跳过 ``system`` 人设。

    返回 ``(命中凭据字段名, 总字符数)``。日志只记字段名与各条 ``len``,
    禁记正文 (任何一行 content 都不落日志)。
    """
    import logging

    parts: List[str] = []
    lens: List[int] = []
    total_chars = 0
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        if str(m.get("role") or "") not in ("user", "assistant"):
            continue
        text = str(m.get("content") or "")
        lens.append(len(text))
        total_chars += len(text)
        parts.append(text)
    fields = scan_credentials("\n".join(parts))
    if fields:
        logging.getLogger(__name__).warning(
            "llm_gate_blocked_credentials fields=%s lens=%s",
            list(fields), lens)
    if total_chars > _CTX_CHAR_LIMIT:
        logging.getLogger(__name__).warning(
            "llm_gate_blocked_context total_chars=%d lens=%s",
            total_chars, lens)
    return fields, total_chars


def _guard_messages(messages: List[Dict[str, str]]) -> None:
    """命中凭据或超长上下文即 400, 且发生在任何上游调用之前。"""
    fields, total_chars = _scan_messages(messages)
    if fields:
        raise HTTPException(status_code=400, detail={
            "error": "messages 含凭据字段，已拒绝外发",
            "fields": list(fields)})
    if total_chars > _CTX_CHAR_LIMIT:
        raise HTTPException(status_code=400, detail={
            "error": "context_too_large", "total_chars": total_chars})



@app.post("/api/llm/chat")
async def llm_chat(b: LlmChatIn) -> Dict[str, Any]:
    """多模型兜底调用。全部失败 -> 503 明确报错 (用户选择)。"""
    rt = _lrt()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    _guard_messages(b.messages)
    sg = _settings()
    try:
        return await rt.chat(
            b.messages, only_model_ids=b.only_model_ids,
            max_tokens=b.max_tokens, temperature=b.temperature,
            budget_calls_per_hour=int(sg.get("ai.budget_per_hour_calls", 0)),
            failover_mode=b.mode if b.mode in ("serial", "parallel") else None)
    except LLMCallError as e:
        raise HTTPException(status_code=503, detail=e.to_dict())


@app.post("/api/llm/chat_json")
async def llm_chat_json(b: LlmChatIn) -> Dict[str, Any]:
    """兜底调用并强制校验 JSON 输出 (不合规继续兜底下一个模型)。"""
    rt = _lrt()
    if not rt:
        raise HTTPException(status_code=409, detail="router 未初始化")
    _guard_messages(b.messages)
    try:
        obj, meta = await rt.chat_json(
            b.messages, only_model_ids=b.only_model_ids,
            max_tokens=b.max_tokens, temperature=b.temperature,
            failover_mode=b.mode if b.mode in ("serial", "parallel") else None)
        out = dict(meta or {})
        out["data"] = obj
        return out
    except LLMCallError as e:
        raise HTTPException(status_code=503, detail=e.to_dict())


# ---------------- DeepSeek 网页端（kind=deepseek_web） ----------------

DEEPSEEK_BASE = "https://chat.deepseek.com"
DEEPSEEK_MODELS = [
    ("default", "DeepSeek 快速", 100, "网页端 default 模型（支持联网/思考）"),
    ("expert", "DeepSeek 专家", 110, "网页端 expert 模型（深度思考，不支持联网）"),
    ("vision", "DeepSeek 识图", 120, "网页端 vision 模型（图片理解）"),
]


def _ds_provider(provider_id: str = "deepseek_web") -> Dict[str, Any]:
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    p = reg.get_provider(provider_id)
    if p is None:
        raise HTTPException(status_code=404, detail="provider 不存在: %s" % provider_id)
    if p.get("kind") != "deepseek_web":
        raise HTTPException(status_code=400,
                            detail="provider 不是 deepseek_web: %s" % p.get("kind"))
    return p


async def _ds_ensure_provider(provider_id: str = "deepseek_web") -> Dict[str, Any]:
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    p = reg.get_provider(provider_id)
    if p is not None:
        if p.get("kind") != "deepseek_web":
            raise HTTPException(status_code=409,
                                detail="provider 已存在且不是 deepseek_web")
        return p
    try:
        return await reg.add_provider(
            "DeepSeek 网页端", DEEPSEEK_BASE, kind="deepseek_web",
            probe_mode="chat", provider_id=provider_id,
            note="token 来自 chat.deepseek.com localStorage.userToken")
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(e))


async def _ds_ensure_models(provider_id: str) -> List[Dict[str, Any]]:
    reg = _lreg()
    have = {m["model_name"] for m in reg.list_models(provider_id, with_stats=False)}
    out = []
    for name, disp, prio, note in DEEPSEEK_MODELS:
        if name in have:
            continue
        try:
            out.append(await reg.add_model(
                provider_id, name, display_name=disp, enabled=True,
                priority=prio, max_tokens=2048, temperature=0.6, note=note))
        except Exception:
            pass
    return out


class DeepSeekTokenIn(BaseModel):
    token: str
    provider_id: str = "deepseek_web"
    label: str = ""


class DeepSeekLoginIn(BaseModel):
    mobile: str
    password: str
    area_code: str = "+86"
    provider_id: str = "deepseek_web"
    label: str = ""
    shumei_rid: str = ""


class DeepSeekModelsIn(BaseModel):
    provider_id: str = "deepseek_web"
    credential_id: str


class DeepSeekSmsIn(BaseModel):
    mobile: str
    area_code: str = "+86"
    shumei_rid: str = ""
    provider_id: str = "deepseek_web"
    label: str = ""


class DeepSeekSmsLoginIn(BaseModel):
    mobile: str
    code: str
    area_code: str = "+86"
    provider_id: str = "deepseek_web"
    label: str = ""


@app.post("/api/llm/deepseek/sms/send")
async def deepseek_sms_send(b: DeepSeekSmsIn) -> Dict[str, Any]:
    """发送 DeepSeek 登录短信；需要数美验证码时返回 need_captcha。"""
    from .deepseek_web.login import LoginService, LoginError
    svc = LoginService()
    try:
        r = await asyncio.to_thread(svc.send_sms, b.mobile, b.area_code,
                                    "", b.shumei_rid or None)
    except LoginError as e:
        raise HTTPException(status_code=400, detail={
            "error": str(e), "need_captcha": bool(e.need_captcha),
            "code": e.code})
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    finally:
        try:
            svc.close()
        except Exception:
            pass
    return {"ok": True, **(r or {})}


@app.post("/api/llm/deepseek/sms/login")
async def deepseek_sms_login(b: DeepSeekSmsLoginIn, request: Request) -> Dict[str, Any]:
    from .deepseek_web.login import LoginService, LoginError
    svc = LoginService()
    try:
        r = await asyncio.to_thread(svc.login_by_sms, b.mobile, b.code,
                                    b.area_code)
    except LoginError as e:
        raise HTTPException(status_code=400, detail={
            "error": str(e), "need_captcha": bool(e.need_captcha),
            "code": e.code})
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    finally:
        try:
            svc.close()
        except Exception:
            pass
    token = (r or {}).get("token") or ""
    if not token:
        raise HTTPException(status_code=400, detail="登录成功但未返回 token")
    user = (r or {}).get("user") or {}
    label = (b.label or "").strip() or str(
        user.get("email") or user.get("mobile") or b.mobile)
    return await deepseek_add_token(DeepSeekTokenIn(
        token=token, provider_id=b.provider_id, label=label), request=request)


@app.get("/api/llm/deepseek/status")
def deepseek_status(request: Request, provider_id: str = "deepseek_web") -> Dict[str, Any]:
    reg = _lreg()
    if not reg:
        raise HTTPException(status_code=409, detail="LLM registry 未初始化")
    u = _current_user(request)
    uid = str(u.get("id") or "admin").strip()
    is_admin = (u.get("role") == "admin")

    p = reg.get_provider(provider_id)
    proxy_provider = reg.get_provider("deepseek_proxy")
    proxy_info = {
        "available": proxy_provider is not None,
        "provider_id": "deepseek_proxy",
        "base_url": proxy_provider.get("base_url") if proxy_provider else "http://127.0.0.1:8761/v1",
    }
    if p is None:
        return {
            "configured": False,
            "provider_id": provider_id,
            "base_url": DEEPSEEK_BASE,
            "has_bound_account": False,
            "bound_count": 0,
            "credentials": [],
            "session_rows": [],
            "proxy_info": proxy_info,
        }
    
    # 凭据按租户过滤隔离：非管理员只能看见自己绑定的账号，管理员可查看全部
    user_prefix = f"[u:{uid}]"
    creds = []
    for c in reg.list_credentials(provider_id):
        lbl = str(c.get("label") or "")
        is_mine = lbl.startswith(user_prefix)
        if is_admin or is_mine:
            cd = dict(c)
            cd.pop("secret_encrypted", None)
            cd["is_mine"] = is_mine
            cd["display_label"] = lbl[len(user_prefix):].strip() if is_mine else lbl
            creds.append(cd)

    ds = _state.get("ds_web")
    stats = ds.session_stats(provider_id) if ds is not None else {}
    from .deepseek_web import sessions as dss
    all_sess = dss.list_sessions(_store(), provider_id, limit=100)
    user_sessions = []
    sess_prefix = f"web:{uid}:"
    for s in all_sess:
        uk = str(s.get("user_key") or "")
        is_mine = uk.startswith(sess_prefix) or uk.startswith(f"{uid}:")
        if is_admin or is_mine:
            sc = dict(s)
            sc["is_mine"] = is_mine
            sc["client_key"] = uk[len(sess_prefix):] if uk.startswith(sess_prefix) else uk
            user_sessions.append(sc)

    has_bound = any(c.get("is_mine") for c in creds)
    return {
        "configured": True,
        "provider": p,
        "credentials": creds,
        "models": reg.list_models(provider_id, with_stats=True),
        "sessions": stats,
        "session_rows": user_sessions,
        "current_user_id": uid,
        "has_bound_account": has_bound,
        "bound_count": len([c for c in creds if c.get("is_mine")]),
        "proxy_info": {
            "available": proxy_provider is not None,
            "provider_id": "deepseek_proxy",
            "base_url": proxy_provider.get("base_url") if proxy_provider else "http://127.0.0.1:8761/v1",
        }
    }


@app.post("/api/llm/deepseek/token")
async def deepseek_add_token(b: DeepSeekTokenIn, request: Request) -> Dict[str, Any]:
    token = (b.token or "").strip()
    if len(token) < 8:
        raise HTTPException(status_code=400, detail="token 长度异常")
    u = _current_user(request)
    uid = str(u.get("id") or "admin").strip()
    p = await _ds_ensure_provider(b.provider_id)
    reg = _lreg()
    raw_label = (b.label or "").strip() or ("deepseek-" + token[-4:])
    # 强制打上租户归属前缀，确保多租户隔离与亲和性
    user_prefix = f"[u:{uid}]"
    label = f"{user_prefix} {raw_label}" if not raw_label.startswith(user_prefix) else raw_label
    try:
        cred = await reg.add_credential(p["id"], token, label=label)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(e))
    ds = _state.get("ds_web")
    if ds is None:
        await reg.delete_credential(cred["id"])
        raise HTTPException(status_code=409, detail="DeepSeek 适配器未初始化")
    probe = await ds.probe(cred["id"], token)
    if not probe.get("ok"):
        await reg.delete_credential(cred["id"])
        raise HTTPException(status_code=400, detail={
            "error": "token 校验失败", "kind": probe.get("kind"),
            "detail": probe.get("error")})
    await _ds_ensure_models(p["id"])
    return {"ok": True, "provider": p, "credential": cred,
            "models": probe.get("models") or [],
            "latency_ms": probe.get("latency_ms")}


@app.post("/api/llm/deepseek/login")
async def deepseek_login(b: DeepSeekLoginIn, request: Request) -> Dict[str, Any]:
    from .deepseek_web.login import LoginService, LoginError
    svc = LoginService()
    try:
        r = await asyncio.to_thread(svc.login_by_password, b.mobile,
                                    b.password, b.area_code, "", b.shumei_rid or None)
    except LoginError as e:
        raise HTTPException(status_code=400, detail={
            "error": str(e), "need_captcha": bool(e.need_captcha),
            "code": e.code})
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    finally:
        try:
            svc.close()
        except Exception:
            pass
    token = (r or {}).get("token") or ""
    if not token:
        raise HTTPException(status_code=400, detail="登录成功但未返回 token")
    user = (r or {}).get("user") or {}
    label = (b.label or "").strip() or str(
        user.get("email") or user.get("mobile") or b.mobile)
    return await deepseek_add_token(DeepSeekTokenIn(
        token=token, provider_id=b.provider_id, label=label), request=request)


@app.post("/api/llm/deepseek/models")
async def deepseek_fetch_models(b: DeepSeekModelsIn, request: Request) -> Dict[str, Any]:
    u = _current_user(request)
    uid = str(u.get("id") or "").strip()
    is_admin = (u.get("role") == "admin")
    reg = _lreg()
    p = _ds_provider(b.provider_id)
    ds = _state.get("ds_web")
    if ds is None:
        raise HTTPException(status_code=409, detail="DeepSeek 适配器未初始化")
    target = reg.get_credential(b.credential_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"credential 不存在: {b.credential_id}")
    if not (is_admin or (uid and str(target.get("label") or "").startswith(f"[u:{uid}]"))):
        raise HTTPException(status_code=403, detail="无权探测其他用户的 DeepSeek 凭据")
    try:
        token = reg.reveal_credential(b.credential_id)
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(e))
    r = await ds.probe(b.credential_id, token)
    if not r.get("ok"):
        raise HTTPException(status_code=400, detail=r)
    return {"ok": True, "provider_id": p["id"], "models": r.get("models") or []}


@app.get("/api/llm/deepseek/sessions")
def deepseek_sessions(request: Request,
                      provider_id: str = "deepseek_web",
                      limit: int = 100) -> Dict[str, Any]:
    from .deepseek_web import sessions as dss
    u = _current_user(request)
    uid = str(u.get("id") or "admin").strip()
    is_admin = (u.get("role") == "admin")
    rows = dss.list_sessions(_store(), provider_id, limit=limit)
    if not is_admin:
        sess_prefix = f"web:{uid}:"
        rows = [r for r in rows if str(r.get("user_key") or "").startswith(sess_prefix) or str(r.get("user_key") or "").startswith(f"{uid}:")]
    ds = _state.get("ds_web")
    return {"provider_id": provider_id, "count": len(rows), "items": rows,
            "stats": ds.session_stats(provider_id) if ds else {}}


@app.delete("/api/llm/deepseek/sessions")
async def deepseek_session_delete(request: Request,
                                  provider_id: str = "deepseek_web",
                                  user_key: str = "",
                                  all: bool = False) -> Dict[str, Any]:
    from .deepseek_web import sessions as dss
    u = _current_user(request)
    uid = str((u or {}).get("id") or "").strip()
    is_admin = ((u or {}).get("role") == "admin")
    if not is_admin and (not uid or (u or {}).get("role") == "anonymous"):
        raise HTTPException(status_code=401, detail="需要登录")
    reg = _lreg()
    ds = _state.get("ds_web")
    if ds is None:
        raise HTTPException(status_code=409, detail="DeepSeek 适配器未初始化")
    if all:
        rows = dss.list_sessions(_store(), provider_id, limit=10000)
        n = 0
        for r in rows:
            uk_row = str(r.get("user_key") or "")
            if not is_admin and not (uk_row.startswith("web:" + uid + ":") or uk_row.startswith(uid + ":")):
                continue
            token = ""
            try:
                token = reg.reveal_credential(r.get("credential_id") or "")
            except Exception:
                pass
            try:
                await ds.delete_session(provider_id, r["user_key"], token,
                                        r.get("credential_id"))
                n += 1
            except Exception:
                pass
        return {"ok": True, "deleted": n}
    if not user_key:
        raise HTTPException(status_code=400, detail="缺少 user_key 或 all=true")
    if not is_admin and not (user_key.startswith(f"web:{uid}:") or user_key.startswith(f"{uid}:")):
        raise HTTPException(status_code=403, detail="无权删除其他用户的 DeepSeek 会话")
    row = dss.get(_store(), provider_id, user_key)
    token = ""
    if row:
        try:
            token = reg.reveal_credential(row.get("credential_id") or "")
        except Exception:
            pass
    ok = await ds.delete_session(provider_id, user_key, token,
                                 (row or {}).get("credential_id"))
    return {"ok": ok, "provider_id": provider_id, "user_key": user_key}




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


# ---------------- 任务 15: msToken 来源总览 (只给掩码信息, 不下发明文) ----------------

@app.get("/api/mstoken/status")
def mstoken_status() -> Dict[str, Any]:
    """msToken 供应链诊断: 缓存/来源/剩余有效期/node 可用性。无明文 token。"""
    from . import mstoken
    st = mstoken.status()
    # status() 本身只有长度与时间, 再兜底确认无 token 字段
    st.pop("token", None)
    return st


@app.post("/api/mstoken/refresh")
def mstoken_refresh(request: Request = None) -> Dict[str, Any]:
    """强制刷新 msToken (node -> http 渠道), 返回结果摘要 (len/source/保质期), 不回传明文。"""
    if request is not None:
        _require_admin(request)
    from . import mstoken
    r = mstoken.get_ms_token(force=True)
    out: Dict[str, Any] = {
        "ok": bool(r.get("token")),
        "source": r.get("source"),
        "token_len": len(r["token"]) if r.get("token") else 0,
        "expires_at": r.get("expires_at"),
        "error": r.get("error"),
    }
    st = mstoken.status()
    st.pop("token", None)
    out["diag"] = st
    return out


# ---------------- P3-b: AI 分析 ----------------

class AnalyzeIn(BaseModel):
    task: str = "full"
    room_id: Optional[str] = None
    account_id: Optional[str] = None
    minutes: int = 1440
    output_format: str = "markdown"
    use_cache: bool = True
    persist: bool = True
    title: Optional[str] = None
    aweme_id: Optional[str] = None


def _analyzer():
    a = _state.get("ai_analyzer")
    if a is None:
        raise HTTPException(status_code=409, detail="AI 分析器未初始化")
    return a


@app.get("/api/ai/analyze/tasks")
def ai_tasks() -> Dict[str, Any]:
    from .ai_analyze import TASKS
    return {"tasks": list(TASKS),
            "output_formats": ["markdown", "html", "text"],
            "scheduler": (_state.get("ai_scheduler").status()
                          if _state.get("ai_scheduler") else None)}


@app.post("/api/ai/analyze")
async def ai_analyze(b: AnalyzeIn) -> Dict[str, Any]:
    """全量分析。返回结构化结果 + 按 output_format 渲染的成品。"""
    _require_feature("ai_copywriting")
    eff_aid = _account_or_409(b.account_id).account_id if b.account_id else None
    try:
        res = await _analyzer().run(
            task=b.task, room_id=b.room_id, account_id=eff_aid,
            minutes=b.minutes, output_format=b.output_format,
            use_cache=b.use_cache, persist=b.persist, title=b.title)
    except LLMCallError as e:
        raise HTTPException(status_code=503, detail=e.to_dict())
    except Exception as e:                             # noqa: BLE001
        raise HTTPException(status_code=500,
                            detail=("%s: %s" % (type(e).__name__, e))[:300])
    return res


@app.post("/api/ai/analyze/custom")
async def ai_analyze_custom(body: Dict[str, Any],
                            account_id: Optional[str] = None
                            ) -> Dict[str, Any]:
    _require_feature("ai_copywriting")
    """**自由 prompt 分析** —— 用户自己写分析要求, 输出自由 markdown。

    body:
      ``prompt``    必填, 分析要求 (≤4000 字)
      ``scope``     数据范围, 取 full/live/works/users/im/alerts, 默认 full
      ``room_id``   可选, 限定单个直播间
      ``aweme_id``  可选, 限定单个作品 (15~22 位数字), 进结果与报告 payload
      ``minutes``   数据窗口, 默认 1440
      ``persist``   是否落库成报告, 默认 True

    与 ``POST /api/ai/analyze`` 的区别: 那个走固定 6 种 task + JSON schema;
    这个接受任意 prompt, 结果是不受 schema 约束的文本。

    ⚠ 安全: 数据里的弹幕/评论是他人可控内容, 后端用
    ``CUSTOM_SYSTEM_PROMPT`` 的铁律约束模型, 并在响应里回
    ``injection_flags`` 让前端提示可信度。
    """
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt 不能为空")
    if len(prompt) > 4000:
        raise HTTPException(status_code=400, detail="prompt 超长 (最多 4000 字)")
    cred_fields = scan_credentials(prompt)
    if cred_fields:
        raise HTTPException(status_code=400, detail={
            "error": "prompt 含凭据字段，已拒绝外发",
            "fields": list(cred_fields)})
    scope = str(body.get("scope") or "full")
    room_id = str(body.get("room_id") or "").strip() or None
    aweme_id = str(body.get("aweme_id") or "").strip() or None
    if aweme_id is not None and not re.fullmatch(r"\d{15,22}", aweme_id):
        raise HTTPException(status_code=400,
                            detail="aweme_id 格式非法 (15~22 位数字)")
    try:
        minutes = int(body.get("minutes") or 1440)
    except Exception:
        minutes = 1440
    minutes = max(1, min(minutes, 60 * 24 * 30))
    raw_aid = account_id or body.get("account_id")
    eff_aid = _account_or_409(str(raw_aid)).account_id if raw_aid else None
    try:
        return await _analyzer().run_custom(
            prompt=prompt, scope=scope, room_id=room_id,
            account_id=eff_aid,
            minutes=minutes,
            persist=_as_bool_or_400(body.get("persist"), "persist", True),
            title=body.get("title"),
            aweme_id=aweme_id)
    except LLMCallError as e:
        raise HTTPException(status_code=503, detail=e.to_dict())
    except Exception as e:                             # noqa: BLE001
        raise HTTPException(status_code=500,
                            detail=("%s: %s" % (type(e).__name__, e))[:300])


@app.get("/api/ai/reports")
def ai_reports(task: Optional[str] = None, limit: int = 50,
               account_id: Optional[str] = None) -> Dict[str, Any]:
    owner_id, is_admin = _tenant_scope()
    if account_id:
        _account_or_409(account_id)
    elif not is_admin:
        if not owner_id:
            return {"reports": []}
        owned_ids = {a.account_id for a in store().list(owner_id=owner_id, is_admin=False)}
        if not owned_ids:
            return {"reports": []}
        rows = _analyzer().list_reports(task, limit, None)
        return {"reports": [r for r in rows if str((r or {}).get("account_id") or "") in owned_ids]}
    return {"reports": _analyzer().list_reports(task, limit, account_id)}


@app.get("/api/ai/reports/{report_id}")
def ai_report(report_id: str,
              account_id: Optional[str] = None) -> Dict[str, Any]:
    owner_id, is_admin = _tenant_scope()
    if account_id:
        _account_or_409(account_id)
    r = _analyzer().get_report(report_id, account_id)
    if not r:
        raise HTTPException(status_code=404, detail="报告不存在")
    if not is_admin:
        owned_ids = {a.account_id for a in store().list(owner_id=owner_id, is_admin=False)}
        if str(r.get("account_id") or "") not in owned_ids:
            raise HTTPException(status_code=403, detail="无权查看其他租户的报告")
    return r


@app.delete("/api/ai/reports/{report_id}")
async def ai_report_del(report_id: str,
                        account_id: Optional[str] = None) -> Dict[str, Any]:
    owner_id, is_admin = _tenant_scope()
    if account_id:
        _account_or_409(account_id)
    if not is_admin:
        r = _analyzer().get_report(report_id, account_id)
        if not r:
            raise HTTPException(status_code=404, detail="报告不存在")
        owned_ids = {a.account_id for a in store().list(owner_id=owner_id, is_admin=False)}
        if str(r.get("account_id") or "") not in owned_ids:
            raise HTTPException(status_code=403, detail="无权删除其他租户的报告")
    okk = await _analyzer().delete_report(report_id, account_id)
    if not okk:
        raise HTTPException(status_code=404, detail="报告不存在")
    return {"ok": True}


@app.get("/api/ai/stats")
def ai_stats() -> Dict[str, Any]:
    owner_id, is_admin = _tenant_scope()
    if not is_admin and not owner_id:
        return {"stats": {}, "scheduler": None}
    a = _state.get("ai_analyzer")
    return {"stats": a.stats if a else {},
            "scheduler": (_state.get("ai_scheduler").status()
                          if _state.get("ai_scheduler") else None)}


@app.post("/api/ai/schedule")
async def ai_schedule(body: Dict[str, Any], request: Request = None) -> Dict[str, Any]:
    """开关定时自动分析 (可选功能, 默认关闭)。"""
    if request is not None:
        _require_admin(request)
    s = _state.get("ai_scheduler")
    if s is None:
        raise HTTPException(status_code=409, detail="调度器未初始化")
    if body.get("enabled") is not None:
        r = await _settings().set("ai.schedule_enabled",
                                  _as_bool_or_400(body.get("enabled"),
                                                  "enabled", False), by="api")
        if not r.get("ok"):
            raise HTTPException(status_code=400, detail=r.get("error"))
    await s.start() if s._cfg()["enabled"] else await s.stop()
    return s.status()


# ---------------- P2: 分析 + 告警 ----------------

def _an():
    from .analytics import RoomAnalytics
    return RoomAnalytics(_store())


@app.get("/api/analytics/series")
def analytics_series(room_id: str, minutes: int = 30,
                     bucket_s: int = 60,
                     account_id: Optional[str] = None) -> Dict[str, Any]:
    """房间时序: 在线人数 / 弹幕速率 / 礼物消耗。"""
    return _an().series(room_id, minutes=minutes, bucket_s=bucket_s,
                        account_id=account_id)


@app.get("/api/rank/cross_room")
def rank_cross_room(minutes: int = 60, limit: int = 50,
                    account_id: Optional[str] = None) -> Dict[str, Any]:
    """跨房间横向排行：在线峰值/均值、弹幕、礼物音币。

    只读 room_samples / gift_events，不额外打抖音接口。
    """
    mins = max(1, min(int(minutes), 1440))
    since = time.time() - mins * 60
    where = "s.ts>=?"
    args: List[Any] = [since]
    if account_id is not None:
        where += " AND s.account_id=?"
        args.append(str(account_id))
    rows = _store().query(
        "SELECT s.account_id, s.room_id,"
        "  (SELECT title FROM room_samples x WHERE x.room_id=s.room_id"
        "    AND x.account_id=s.account_id"
        "    ORDER BY x.ts DESC LIMIT 1) AS title,"
        "  (SELECT anchor_name FROM room_samples x WHERE x.room_id=s.room_id"
        "    AND x.account_id=s.account_id"
        "    ORDER BY x.ts DESC LIMIT 1) AS anchor_name,"
        "  MAX(s.online_user_count) AS online_peak,"
        "  AVG(s.online_user_count) AS online_avg,"
        "  COALESCE(SUM(s.danmaku_total),0) AS danmaku,"
        "  COALESCE(SUM(s.danmaku_speech),0) AS speech,"
        "  COALESCE((SELECT SUM(g.diamond_total) FROM gift_events g"
        "    WHERE g.room_id=s.room_id AND g.account_id=s.account_id"
        "    AND g.ts>=?),0) AS gift_diamond"
        " FROM room_samples s WHERE " + where +
        " GROUP BY s.account_id, s.room_id"
        " ORDER BY online_peak DESC, danmaku DESC LIMIT ?",
        tuple([since] + args + [max(1, min(int(limit), 200))]))
    out = []
    for r in rows:
        d = dict(r)
        d["online_avg"] = round(float(d.get("online_avg") or 0), 1)
        out.append(d)
    return {"minutes": mins, "count": len(out), "rooms": out}


@app.get("/api/rank/room")
def rank_room(room_id: str, rank_type: str = "30", anchor_id: str = "",
              account_id: Optional[str] = None) -> Dict[str, Any]:
    """单房间官方榜。

    rank_type: 30=在线观众 / 31=贡献榜 / hour=小时榜 / popularity=人气榜 /
               linkmic=连麦小时榜
    后三种来自 T2 挖掘的 JS 证据端点（_work/agent_notes/T2_rank_probe_results.json），
    实测均返回 100 个真实排名。
    """
    aid = (anchor_id or "").strip()
    if not aid:
        row = _store().query_one(
            "SELECT anchor_id FROM room_samples WHERE room_id=? "
            "AND anchor_id IS NOT NULL AND anchor_id!='' "
            "ORDER BY ts DESC LIMIT 1", (room_id,))
        aid = str((row or {}).get("anchor_id") or "")
    if not aid:
        raise HTTPException(status_code=400, detail="缺少 anchor_id，且本地没有该房间的采样记录")

    owner_rank = None
    extra: Dict[str, Any] = {}
    if rank_type == "hour":
        path = "/webcast/ranklist/hour_detail/"
        extra = {"room_id": room_id, "anchor_id": aid}
    elif rank_type == "popularity":
        path = "/webcast/ranklist/popularity/"
        extra = {"room_id": room_id, "anchor_id": aid}
    elif rank_type == "linkmic":
        path = "/webcast/linkmic_profit/hour_ranklist/"
        extra = {"room_id": room_id, "anchor_id": aid}
    else:
        path = "/webcast/ranklist/audience/"

    if path == "/webcast/ranklist/audience/":
        r = _live_call(
            lambda c, a: livemod.audience_ranklist(
                c, a, room_id, aid, rank_type=str(rank_type)),
            account_id)
        if not r.get("ok"):
            return {"room_id": room_id, "anchor_id": aid,
                    "rank_type": str(rank_type),
                    "ok": False, "status_code": r.get("status_code"),
                    "count": 0, "ranks": [],
                    "verdict": r.get("verdict") or r.get("error")}
        # audience_ranklist 已经摊平 users；回 API 语义 (ranks=行, 附诚实标记)
        out = []
        for x in r.get("users") or []:
            out.append({
                "rank": x.get("rank"),
                "user_id": x.get("user_id"),
                "nickname": x.get("nickname"),
                "sec_uid": x.get("sec_uid"),
                "score": x.get("score"),
                "delta": x.get("delta"),
                "avatar": x.get("avatar"),
                "pay_level": x.get("pay_level"),
                "fans_level": x.get("fans_level"),
                "is_following": x.get("is_following"),
                "is_follower": x.get("is_follower"),
            })
        return {"room_id": room_id, "anchor_id": aid,
                "rank_type": str(rank_type),
                "ok": True, "status_code": r.get("status_code"),
                "count": len(out), "ranks": out,
                "masked_count": r.get("masked_count", 0),
                "masked": r.get("masked", False),
                "score_is_stub": r.get("score_is_stub", False),
                "owner_rank": None}

    # 全站系榜单 (小时榜/人气榜/连麦小时榜)：语义不变，附真实分（score 为
    # ranks[i].score, 真实值；score_is_stub 仅适用于观众榜）。
    r = _live_call(
        lambda c, a: livemod._fetch_pc(c, a, path, dict(extra)),
        account_id)
    if not r.get("ok"):
        return {"room_id": room_id, "anchor_id": aid, "rank_type": str(rank_type),
                "ok": False, "status_code": r.get("status_code"),
                "count": 0, "ranks": [],
                "verdict": r.get("verdict") or r.get("error")}
    data = r.get("data") or {}
    ranks = data.get("ranks") or data.get("rank_list") or []
    out = []
    for x in ranks:
        u = x.get("user") or {}
        av = ((u.get("avatar_thumb") or {}).get("url_list") or [None])[0]
        out.append({
            "rank": x.get("rank"),
            "user_id": u.get("id_str") or u.get("id"),
            "nickname": u.get("nickname"),
            "sec_uid": u.get("sec_uid"),
            "score": x.get("score"),
            "delta": x.get("delta"),
            "avatar": av,
        })
    od = data.get("owner_rank")
    if isinstance(od, dict):
        ou = od.get("user") or {}
        owner_rank = {"rank": od.get("rank"), "nickname": ou.get("nickname"),
                      "score": od.get("score")}
    return {"room_id": room_id, "anchor_id": aid, "rank_type": str(rank_type),
            "ok": True, "status_code": r.get("status_code"),
            "count": len(out), "ranks": out, "owner_rank": owner_rank,
            "masked_count": 0, "masked": False, "score_is_stub": False}


@app.get("/api/rank/probe")
def rank_probe(room_id: str = "", anchor_id: str = "",
               account_id: Optional[str] = None) -> Dict[str, Any]:
    """官方全站榜探测：逐条试候选 ranklist 路径，只读。"""
    return _live_call(
        lambda c, a: livemod.probe_rank_endpoints(c, a, room_id, anchor_id),
        account_id)


@app.get("/api/analytics/summary")
def analytics_summary(room_id: str, minutes: int = 60,
                      account_id: Optional[str] = None) -> Dict[str, Any]:
    return _an().summary(room_id, minutes=minutes, account_id=account_id)


@app.get("/api/analytics/rank_diff")
def analytics_rank_diff(room_id: str, rank_type: str = "30",
                        account_id: Optional[str] = None) -> Dict[str, Any]:
    """最近两次榜单快照差分 (新进/掉榜/名次变化/分数增量)。"""
    return _an().rank_diff(room_id, rank_type, account_id=account_id)


@app.get("/api/analytics/top_speakers")
def analytics_top_speakers(room_id: str, minutes: int = 30,
                           limit: int = 20,
                           account_id: Optional[str] = None) -> Dict[str, Any]:
    """高频发言用户 (已排除福袋口令)。"""
    return {"room_id": room_id, "speakers": _an().top_speakers(
        room_id, minutes=minutes, limit=limit, account_id=account_id)}


@app.get("/api/analytics/top_gifts")
def analytics_top_gifts(room_id: str, minutes: int = 30,
                        limit: int = 20,
                        account_id: Optional[str] = None) -> Dict[str, Any]:
    return {"room_id": room_id, "gifts": _an().top_gifts(
        room_id, minutes=minutes, limit=limit, account_id=account_id)}


@app.get("/api/rank/gifts")
def rank_gifts(room_id: str, minutes: int = 60, limit: int = 30,
               account_id: Optional[str] = None) -> Dict[str, Any]:
    """本地贡献榜：真实送礼用户 (自有 gift_events 聚合, 无官方模拟分)。

    口径与 /api/live/speakers 一致: 只收数字 uid 且非 111111 脱敏行。
    """
    users = _an().top_givers(room_id, minutes=int(minutes), limit=limit,
                             account_id=account_id)
    return {"room_id": room_id, "minutes": int(minutes),
            "count": len(users), "users": users}


@app.get("/api/analytics/growth")
def analytics_growth(room_id: str, minutes: int = 60,
                     limit: int = 20) -> Dict[str, Any]:
    """最近 N 分钟出现且增长最快的作品。"""
    return {"items": _an().growth(room_id, minutes=minutes, limit=limit)}


def _al():
    from .alerting import get_alerter
    return get_alerter()


class RulesIn(BaseModel):
    rules: List[Dict[str, Any]]


@app.get("/api/alerts/rules")
def alerts_rules() -> Dict[str, Any]:
    al = _al()
    if not al:
        return {"rules": [], "active": False}
    return {"rules": al.rules_public(), "active": True,
            "valid_metrics": list(ANALYTICS_METRICS)}


@app.put("/api/alerts/rules")
async def alerts_set_rules(body: RulesIn) -> Dict[str, Any]:
    """热替换告警规则 (阈值改动立即生效, 清空冷却)。"""
    al = _al()
    if not al:
        raise HTTPException(status_code=409, detail="告警器未初始化")
    out = al.set_rules(body.rules)
    try:
        await _settings().set("alerts.rules", body.rules, by="api")
    except Exception:
        pass
    await _store().log_event("alerts.rules_updated",
                             {"count": len(out), "keys": [r.key for r in out]})
    return {"ok": True, "count": len(out), "rules": al.rules_public()}


@app.post("/api/alerts/sync_defaults")
async def alerts_sync_defaults() -> Dict[str, Any]:
    """按设置面板里的阈值重建规则 (弹幕刷屏/礼物爆发/在线突增...)。"""
    al = _al()
    if not al:
        raise HTTPException(status_code=409, detail="告警器未初始化")
    sg = _settings()
    cd = float(sg.get("alerts.default_cooldown_s", 300))
    out = al.set_rules([
        {"key": "danmaku_flood", "label": "弹幕刷屏", "severity": "warn",
         "threshold": sg.get("alerts.danmaku_flood_per_min", 120.0),
         "cooldown_s": cd, "unit": "条/分", "metric": "danmaku_rate_max"},
        {"key": "danmaku_flood_critical", "label": "弹幕刷屏(严重)",
         "severity": "critical",
         "threshold": sg.get("alerts.danmaku_flood_per_min", 120.0) * 3,
         "cooldown_s": cd, "unit": "条/分", "metric": "danmaku_rate_max"},
        {"key": "gift_burst", "label": "礼物爆发", "severity": "warn",
         "threshold": sg.get("alerts.gift_burst_diamond", 5000.0),
         "cooldown_s": cd, "unit": "音币", "metric": "diamond_total"},
        {"key": "gift_event_burst", "label": "礼物频次异常", "severity": "warn",
         "threshold": sg.get("alerts.gift_event_burst_per_min", 20),
         "cooldown_s": cd, "unit": "次/分", "metric": "gift_events"},
        {"key": "online_spike", "label": "在线突增", "severity": "warn",
         "threshold": sg.get("alerts.online_spike_pct", 30.0),
         "cooldown_s": cd, "comparator": "pct_change", "unit": "%",
         "metric": "online_delta_pct"},
        {"key": "online_crash", "label": "在线暴跌", "severity": "critical",
         "threshold": sg.get("alerts.online_crash_pct", -30.0),
         "cooldown_s": cd, "comparator": "pct_change", "unit": "%",
         "metric": "online_delta_pct"},
        {"key": "hot_speaker", "label": "高频发言用户", "severity": "info",
         "threshold": sg.get("alerts.hot_speaker_count", 8),
         "cooldown_s": cd, "unit": "条", "metric": "hot_speaker"},
        {"key": "rank_churn", "label": "榜单剧烈变动", "severity": "info",
         "threshold": sg.get("alerts.rank_churn", 40),
         "cooldown_s": cd, "unit": "人", "metric": "rank_churn"},
    ])
    try:
        await _settings().set("alerts.rules", al.rules_public(), by="api")
    except Exception:
        pass
    return {"ok": True, "count": len(out), "rules": al.rules_public()}


@app.post("/api/alerts/scan")
async def alerts_scan(minutes: int = 5, room_ids: Optional[str] = None,
                      account_id: Optional[str] = None) -> Dict[str, Any]:
    """手动触发告警扫描。"""
    al = _al()
    if not al:
        raise HTTPException(status_code=409, detail="告警器未初始化")
    if room_ids:
        ids = [x.strip() for x in room_ids.split(",") if x.strip()]
    else:
        m = _mgr(account_id)
        ids = list(m.rooms.keys())
    if not ids:
        return {"scanned": 0, "matched": 0, "items": [],
                "hint": "没有在采集的房间, 请先 POST /api/collector/rooms"}
    return await al.scan(ids, minutes=max(1, min(minutes, 240)),
                         account_id=account_id)


@app.get("/api/alerts/status")
def alerts_status(account_id: Optional[str] = None) -> Dict[str, Any]:
    owner_id, is_admin = _tenant_scope()
    if not is_admin and not owner_id:
        return {"active": False, "recent": []}
    al = _al()
    if not al:
        return {"active": False, "recent": []}
    if account_id is not None:
        _account_or_409(account_id)
    st = dict(al.status())
    if account_id is not None:
        st["recent"] = [x for x in al.recent
                        if x.get("account_id") == account_id][:20]
    elif not is_admin:
        owned_ids = {a.account_id for a in store().list(owner_id=owner_id, is_admin=False)}
        st["recent"] = [x for x in al.recent
                        if x.get("account_id") in owned_ids][:20]
    return st


@app.get("/api/alerts/recent")
def alerts_recent(limit: int = 50,
                  account_id: Optional[str] = None) -> Dict[str, Any]:
    owner_id, is_admin = _tenant_scope()
    if not is_admin and not owner_id:
        return {"items": []}
    al = _al()
    items = al.recent if al else []
    if account_id is not None:
        _account_or_409(account_id)
        items = [x for x in items if x.get("account_id") == account_id]
    elif not is_admin:
        owned_ids = {a.account_id for a in store().list(owner_id=owner_id, is_admin=False)}
        items = [x for x in items if x.get("account_id") in owned_ids]
    return {"items": items[:limit]}


# ---------------- P0-e: 异步并发接口 ----------------

async def _wa(account_id: Optional[str] = None):
    """构造绑定账号的异步 webcast 客户端 (共享 HTTP 池 + 账号限流器)。"""
    c, a = client_for(account_id)
    h = _state.get("http") or get_http()
    limiter = await _sup().limiters.get(a.account_id)
    return wamod.make(c, a, http=h, limiter=limiter), c, a


@app.get("/api/async/room_info")
async def async_room_info(room_id: str, account_id: Optional[str] = None) -> Dict[str, Any]:
    """异步版直播间信息 (走共享连接池)。"""
    try:
        w, _c, _a = await _wa(account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    r = await w.room_info(room_id)
    d = r.get("data") or {}
    return {"ok": r.get("ok"), "bytes": r.get("bytes"),
            "status_code": r.get("status_code"), "verdict": r.get("verdict"),
            "error": r.get("error"), "top_level_fields": len(d),
            "room_slim": _slim_room(d) if d else None}


@app.get("/api/async/rooms")
async def async_rooms(room_ids: str, rounds: int = 2,
                      account_id: Optional[str] = None) -> Dict[str, Any]:
    """**多房间并发** 批量拉取直播间信息。

    room_ids 逗号分隔。返回每房间延迟与总墙钟, 用于验证并发放大倍数。
    """
    try:
        w, _c, _a = await _wa(account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    ids = [x.strip() for x in room_ids.split(",") if x.strip()][:50]
    if not ids:
        raise HTTPException(status_code=400, detail="room_ids 不能为空")
    rounds = max(1, min(int(rounds), 10))

    import time as _t
    lat: List[int] = []

    async def one(rid: str):
        t0 = _t.monotonic()
        r = await w.room_info(rid)
        d = r.get("data") or {}
        ms = int((_t.monotonic() - t0) * 1000)
        if r.get("ok"):
            lat.append(ms)
        return {"room_id": rid, "ok": bool(r.get("ok")), "ms": ms,
                "bytes": r.get("bytes"),
                "online_user_count": d.get("user_count"),
                "title": (d.get("title") or "")[:24]}

    t0 = _t.monotonic()
    tasks = [one(rid) for _ in range(rounds) for rid in ids]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    wall = _t.monotonic() - t0
    rows = []
    exc = 0
    for r in results:
        if isinstance(r, Exception):
            exc += 1
        else:
            rows.append(r)
    lat.sort()
    serial = sum(lat) / 1000.0 * len(lat) if lat else 0.0
    return {
        "requests": len(tasks), "ok": sum(1 for r in rows if r["ok"]),
        "exceptions": exc,
        "wall_s": round(wall, 3),
        "serial_estimate_s": round(serial, 3),
        "speedup": round(serial / wall, 2) if wall > 0 else None,
        "latency_p50_ms": lat[len(lat) // 2] if lat else None,
        "latency_p95_ms": lat[int(len(lat) * 0.95)] if lat else None,
        "latency_max_ms": lat[-1] if lat else None,
        "results": rows,
    }


@app.get("/api/async/chat_batch")
async def async_chat_batch(room_ids: str, seconds: float = 10.0,
                           account_id: Optional[str] = None) -> Dict[str, Any]:
    """**多房间并发** 弹幕采集 (各房间独立长轮询, 互不阻塞)。"""
    try:
        _w, c, a = await _wa(account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    ids = [x.strip() for x in room_ids.split(",") if x.strip()][:30]
    if not ids:
        raise HTTPException(status_code=400, detail="room_ids 不能为空")
    h = _state.get("http") or get_http()
    limiter = await _sup().limiters.get(a.account_id)
    secs = max(5.0, min(seconds, 60.0))

    import time as _t
    t0 = _t.monotonic()

    async def one(rid: str):
        return await chatamod.collect_async(c, a, rid, seconds=secs,
                                            interval=2.6, http=h, limiter=limiter)

    rows = await asyncio.gather(*[one(r) for r in ids], return_exceptions=True)
    wall = _t.monotonic() - t0
    good = [r for r in rows if isinstance(r, dict)]
    return {
        "rooms": len(ids), "succeeded": len(good),
        "exceptions": len(rows) - len(good),
        "wall_s": round(wall, 2),
        "serial_estimate_s": round(secs * len(ids), 2),
        "total_danmaku": sum(r["total"] for r in good),
        "rooms_detail": [{
            "room_id": r["room_id"], "chats": r["total"],
            "speech": r["speech_total"], "speakers": r["unique_speakers"],
            "online": r["room_stats"]["online_user_count"],
            "rate_per_min": r["danmaku_rate_per_min"],
            "errors": r["errors"],
        } for r in good],
    }


@app.get("/api/runtime/http")
def runtime_http(request: Request) -> Dict[str, Any]:
    """HTTP 连接池指标 (请求数/成功率/延迟/重试)。"""
    _require_admin(request)
    return (_state.get("http") or get_http()).stats()


# ---------------- P0: 设置面板 / 运行时 / 存储 ----------------

class SettingsPatch(BaseModel):
    patch: Dict[str, Any]
    confirm: Annotated[bool, BeforeValidator(
        bool_parser("confirm", False))] = False


@app.get("/api/settings/panel")
def settings_panel() -> Dict[str, Any]:
    """设置面板结构 (按分类, 含类型与取值范围)。前端直接渲染。"""
    sg = _settings()
    return {"revision": sg.revision, "categories": sg.as_panel(),
            "danger_flags": sg.snapshot()["danger_flags"]}


@app.get("/api/settings")
def settings_get(category: Optional[str] = None) -> Dict[str, Any]:
    sg = _settings()
    return {"revision": sg.revision,
            "values": sg.category(category) if category else sg.all()}


@app.patch("/api/settings")
async def settings_patch(body: SettingsPatch) -> Dict[str, Any]:
    """热更新设置。高危开关 (allow_write / allow_order / full_trust) 需 confirm=true。"""
    sg = _settings()
    by = "confirmed" if body.confirm else "api"
    results = await sg.set_many(body.patch, by=by)
    ok = [r for r in results if r.get("ok")]
    bad = [r for r in results if not r.get("ok")]
    return {"revision": sg.revision, "applied": len(ok),
            "rejected": len(bad), "results": results}


@app.post("/api/settings/reset/{category}")
async def settings_reset(category: str) -> Dict[str, Any]:
    return await _settings().reset_category(category)


@app.get("/api/runtime/status")
def runtime_status(request: Request) -> Dict[str, Any]:
    """运行时健康总览: 任务、限流器、队列、数据库。"""
    _require_admin(request)
    sup = _sup()
    st = _store()
    from . import live_browser
    return {
        "supervisor": sup.status(),
        "settings": _settings().snapshot(),
        "http": (_state.get("http") or get_http()).stats(),
        "memory": live_browser.stats(),
        "store": {"path": st.path, "disk_bytes": st.disk_bytes(),
                  "counts": st.table_counts(), "stats": st.stats,
                  "last_error": st.last_error},
    }


@app.get("/api/runtime/queue")
def runtime_queue(request: Request) -> Dict[str, Any]:
    _require_admin(request)
    return _sup().queue.snapshot()


@app.get("/api/runtime/limiters")
def runtime_limiters(request: Request) -> Dict[str, Any]:
    _require_admin(request)
    return _sup().limiters.snapshot()


@app.get("/api/events")
def events(topic: Optional[str] = None, room_id: Optional[str] = None,
           limit: int = 100,
           account_id: Optional[str] = None) -> Dict[str, Any]:
    """事件总线审计日志 (插件事件等)。"""
    limit = max(1, min(int(limit), 2000))
    where, args = [], []
    if topic:
        # P2-7: topic 是前缀匹配语义 —— 只转义用户输入部分, 保留尾部
        # 通配 ``%``; 配 ESCAPE '\\' 让输入里的 %/_ 按字面匹配。
        where.append("topic LIKE ? ESCAPE '\\'")
        args.append(_escape_like(topic) + "%")
    if room_id:
        where.append("room_id = ?")
        args.append(room_id)
    if account_id is not None:
        where.append("account_id = ?")
        args.append(str(account_id))
    sql = ("SELECT id,ts,topic,room_id,payload,source,account_id "
           "FROM event_log")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    rows = _store().query(sql, args)
    for r in rows:
        try:
            r["payload"] = json.loads(r["payload"])
        except Exception:
            pass
    return {"count": len(rows), "events": rows}


@app.get("/api/events/coverage")
def events_coverage(room_id: Optional[str] = None,
                    minutes: int = 30,
                    account_id: Optional[str] = None) -> Dict[str, Any]:
    """最近 N 分钟事件覆盖：哪些 topic 真的在下发、各多少条。

    用于回答「直播 Like/Member/Social 到底有没有数据」—— 不猜，看库。
    """
    mins = max(1, min(int(minutes), 1440))
    since = time.time() - mins * 60
    where = "ts >= ?"
    args: List[Any] = [since]
    if room_id:
        where += " AND room_id = ?"
        args.append(room_id)
    if account_id is not None:
        where += " AND account_id = ?"
        args.append(str(account_id))
    rows = _store().query(
        "SELECT topic, COUNT(*) n, MAX(ts) last_ts FROM event_log "
        "WHERE " + where + " GROUP BY topic ORDER BY n DESC", tuple(args))
    return {"minutes": mins, "topics": [
        {"topic": r["topic"], "count": r["n"], "last_ts": r["last_ts"]}
        for r in rows], "count": len(rows)}


# ---------------- P4: 插件框架 ----------------

class PluginInstallIn(BaseModel):
    manifest: Optional[Dict[str, Any]] = None
    zip_path: Optional[str] = None
    enable: bool = False
    confirm: Annotated[bool, BeforeValidator(
        bool_parser("confirm", False))] = False  # 阶段1-③: 必须显式 true 才执行安装


class ScaffoldIn(BaseModel):
    plugin_id: str
    name: str = ""
    description: str = ""
    events: List[str] = []
    permissions: List[str] = ["read:store"]
    platform: str = "global"


def _market_dir() -> Path:
    """插件市场目录 (与 plugin_market._p 同规则: 相对路径相对仓库根)。"""
    v = str(_settings().get("plugins.market_dir", "console/plugins/market"))
    p = Path(v)
    if not p.is_absolute():
        p = Path(__file__).resolve().parent.parent / p
    return p.resolve()


def _resolve_market_zip(p: str) -> Path:
    """install 端点 zip_path 白名单 (阶段1-③加固)。

    resolve 后必须位于插件市场目录内且为 .zip 文件; 拒绝路径逃逸
    (../ 回溯、指向目录外的绝对路径/符号链接) 与非 zip 后缀。
    实现风格与 _resolve_cookie_file 一致 (parts 大小写不敏感比较)。
    """
    base = _market_dir()
    rp = Path(p).resolve()
    rp_parts, base_parts = rp.parts, base.parts
    inside = len(rp_parts) > len(base_parts) and all(
        a.lower() == b.lower()
        for a, b in zip(rp_parts[:len(base_parts)], base_parts))
    if not inside:
        raise ValueError("zip_path 必须位于插件市场目录 (%s) 内" % base)
    if rp.suffix.lower() != ".zip":
        raise ValueError("zip_path 必须是 .zip 文件")
    if rp.is_dir():
        raise ValueError("zip_path 不能是目录")
    return rp


class PluginConfigIn(BaseModel):
    values: Dict[str, Any]
    save_key: Optional[str] = None


def _pm() -> Any:
    """取插件宿主 (未初始化时明确报 409, 不静默返回空)。"""
    pm = _state.get("plugin_manager")
    if pm is None:
        raise HTTPException(status_code=409, detail="插件宿主未初始化")
    return pm


def _bus() -> Any:
    return _state.get("plugin_bus")


def _plugin_installer_owner() -> Optional[str]:
    """P1-4: 安装者归属 = 当前请求用户的真实 id。

    身份语义 (与 auth.py 现状对齐):
    * 管理 token → ``{"id": "admin", ...}`` → owner="admin";
    * SaaS 用户 → 真实 uid → owner=uid;
    * 匿名/降级模式 (AUTH=0) → ANONYMOUS_USER, id="" → 返回 None ——
      **不做** ``or "admin"`` 假名兜底 (审计遗留②: 空身份当 admin 是
      提权)。owner=None 写入后插件侧 store_query 对该插件一律拒绝
      (fail-closed), 无归属的插件装得上但读不到任何租户数据。
    """
    u = get_current_user()
    uid = str((u or {}).get("id") or "").strip()
    return uid or None


def _set_pending_owner_safe(pm: Any, plugin_id: str, owner: Optional[str]) -> None:
    """MED-02: 在 pm.install() / pm.load() 之前预登记安装者归属租户。"""
    if not plugin_id:
        return
    if hasattr(pm, "set_pending_owner"):
        try:
            pm.set_pending_owner(str(plugin_id), owner)
        except Exception:                                    # noqa: BLE001
            pass


def _set_installer_owner_safe(pm: Any, plugin_id: str, owner: Optional[str]) -> None:
    """P1-4: 尽力写入归属 (宿主缺新接口时不炸安装主流程)。"""
    _set_pending_owner_safe(pm, plugin_id, owner)
    fn = getattr(pm, "set_installer_owner", None)
    if fn is None:
        return
    try:
        fn(str(plugin_id), owner)
    except Exception:                                    # noqa: BLE001
        pass


def _peek_zip_plugin_id(pm: Any, zip_path: str) -> str:
    """尽量在 install 之前从 zip 中读取 manifest.plugin_id，供 set_pending_owner 预登记。"""
    try:
        desc_fn = getattr(pm, "_describe_zip", None)
        if callable(desc_fn):
            desc = desc_fn(Path(zip_path))
            if isinstance(desc, dict) and desc.get("plugin_id"):
                return str(desc["plugin_id"]).strip()
    except Exception:                                    # noqa: BLE001
        pass
    return ""


def _sanitize_plugin_row_for_user(row: Dict[str, Any]) -> Dict[str, Any]:
    """MED-02: 对普通用户剥离宿主机内部路径与底层异常信息。"""
    for k in ("source", "path", "last_error", "root"):
        row.pop(k, None)
    return row


def _reject_plugin_code(zip_path: Optional[str] = None,
                        dir_path: Optional[str] = None) -> None:
    """P1-8 / MED-02: 安装/导入前扫描插件 .py 源码体, 拒绝级违规 → 400 (fail-closed)。"""
    from . import plugin_market as pmm
    try:
        if zip_path:
            srcs = pmm.read_zip_py_sources(zip_path)
        else:
            srcs = pmm.read_dir_py_sources(dir_path or "")
        blocks = [x for x in pmm.scan_plugin_code(srcs)
                  if x.startswith("block:")]
    except HTTPException:
        raise
    except Exception as exc:                                    # noqa: BLE001
        raise HTTPException(
            status_code=400,
            detail={"error": "插件代码体安全扫描失败，已拒绝安装 (fail-closed)",
                    "errors": [f"{type(exc).__name__}: {exc}"]})
    if blocks:
        raise HTTPException(
            status_code=400,
            detail={"error": "插件代码体含高危原语, 已拒绝安装 (P1-8)",
                    "errors": blocks[:20]})


# ---------------------------------------------------------- 官方整合插件套件、旧 ID 兼容别名与多租户治理
_OFFICIAL_SUITE_IDS = (
    "live.ops.suite",
    "commerce.insights.suite",
    "douyin.engagement.suite",
    "growth.outbound.suite",
    "ai.proxy.hub",
    "xhs.ops.suite",
    "bilibili.ops.suite",
)

_LEGACY_PLUGIN_ALIASES: Dict[str, str] = {
    # 1. 直播全能运维套件 (5 合 1)
    "live.direct.push": "live.ops.suite",
    "live-direct-push": "live.ops.suite",
    "live.recorder": "live.ops.suite",
    "live-recorder": "live.ops.suite",
    "live.rank.cast": "live.ops.suite",
    "live-rank-cast": "live.ops.suite",
    "danmaku.lottery": "live.ops.suite",
    "danmaku-lottery": "live.ops.suite",
    "live.webhook.bot": "live.ops.suite",
    "live-webhook-bot": "live.ops.suite",
    "live-ops-suite": "live.ops.suite",
    # 2. 电商带货与数据洞察 (4 合 1)
    "live.cart.ranker": "commerce.insights.suite",
    "live-cart-analytics": "commerce.insights.suite",
    "live-cart-ranker": "commerce.insights.suite",
    "ai.analytics.report": "commerce.insights.suite",
    "ai-analytics-report": "commerce.insights.suite",
    "trending.discover": "commerce.insights.suite",
    "trending-discover": "commerce.insights.suite",
    "merchant.16688": "commerce.insights.suite",
    "merchant-16688": "commerce.insights.suite",
    "commerce-insights-suite": "commerce.insights.suite",
    # 3. 抖音私域互动获客 (2 合 1)
    "live.audience.messenger": "douyin.engagement.suite",
    "live-audience-messenger": "douyin.engagement.suite",
    "comment.ai.bot": "douyin.engagement.suite",
    "comment-ai-bot": "douyin.engagement.suite",
    "douyin-engagement-suite": "douyin.engagement.suite",
    # 4. 线索雷达与 AI 外呼中心 (2 合 1)
    "lead.growth.radar": "growth.outbound.suite",
    "lead-growth-radar": "growth.outbound.suite",
    "ai.outbound.bot": "growth.outbound.suite",
    "ai-outbound-bot": "growth.outbound.suite",
    "growth-outbound-suite": "growth.outbound.suite",
    # 5. AI 反代网关中心 (3 合 1)
    "claude.free.proxy": "ai.proxy.hub",
    "claude-free-proxy": "ai.proxy.hub",
    "mistral.pool.proxy": "ai.proxy.hub",
    "mistral-pool-proxy": "ai.proxy.hub",
    "deepseek.web.proxy": "ai.proxy.hub",
    "deepseek-web-proxy": "ai.proxy.hub",
    "ai-proxy-hub": "ai.proxy.hub",
    # 6. 小红书官方平台套件
    "xhs-ops-suite": "xhs.ops.suite",
    # 7. B站官方平台套件
    "bilibili-ops-suite": "bilibili.ops.suite",
}

_LEGACY_PLUGIN_IDS = tuple(
    k for k in _LEGACY_PLUGIN_ALIASES.keys()
    if k not in _OFFICIAL_SUITE_IDS and "." in k
)


def _resolve_plugin_id(plugin_id: str) -> str:
    raw = str(plugin_id or "").strip()
    return _LEGACY_PLUGIN_ALIASES.get(raw, raw)


def _plugin_actor(request: Optional[Request]) -> Tuple[str, str, bool]:
    u = _current_user(request) if request is not None else {}
    uid = str((u or {}).get("id") or "").strip()
    uname = str((u or {}).get("username") or "").strip()
    role = str((u or {}).get("role") or "").strip().lower()
    is_admin = (role == "admin")
    if not uid and is_admin:
        uid = "admin"
    return uid, uname, is_admin


def _require_admin_plugin(request: Optional[Request]) -> Tuple[str, str]:
    uid, uname, is_admin = _plugin_actor(request)
    if not is_admin:
        raise HTTPException(
            status_code=403,
            detail="该插件管理操作仅限系统管理员执行 (ADMIN_REQUIRED)",
        )
    return uid, uname


def _ensure_user_plugin_access(request: Optional[Request], plugin_id: str) -> str:
    """校验当前用户是否有权访问指定插件（管理员放行；普通用户需未被全局禁用且已在个人工作区安装并启用）。"""
    pid = _resolve_plugin_id(plugin_id)
    uid, _, is_admin = _plugin_actor(request)
    if is_admin:
        return pid
    if not uid:
        raise HTTPException(status_code=401, detail="请先登录账号")
    st = _store()
    pol = st.get_plugin_policy(pid)
    if not pol.get("allow_users", True):
        raise HTTPException(status_code=403, detail=f"管理员已全局禁用插件 {pid}，普通用户暂不可使用")
    pm = _state.get("plugin_manager")
    rec = pm.get_record(pid) if pm is not None else None
    if rec is not None and not rec.enabled:
        raise HTTPException(status_code=403, detail=f"管理员已在全站停用插件 {pid}")
    up = st.get_user_plugin(uid, pid)
    if not up or not up.get("installed"):
        raise HTTPException(status_code=403, detail=f"您尚未在插件市场安装 {pid}，请先前往「插件市场」安装")
    if not up.get("enabled"):
        raise HTTPException(status_code=403, detail=f"您已停用插件 {pid}，请先启用后再使用")
    return pid


async def _seed_official_market_reviews(st: Any, sg: Any) -> None:
    """为随仓库发布的官方内置套件写入绑定当前 sha256 的预审存证：
    - 官方原版支持 1 键卸载/重装，不被 require_ai_review 卡死；
    - 任何文件被篡改（sha256 变更）或外部第三方插件仍受 require_ai_review 严格拦截。"""
    from .plugin_market import PluginMarket
    mkt = PluginMarket(sg.get, store=st)
    for e in mkt.index():
        if e.get("tier") != "official" or not e.get("valid"):
            continue
        mf_pid = str(e.get("manifest_plugin_id") or (e.get("manifest") or {}).get("plugin_id") or "")
        dir_slug = str(e.get("plugin_id") or "")
        if mf_pid not in _OFFICIAL_SUITE_IDS:
            continue
        chk = mkt.static_check(dir_slug)
        if not chk.get("ok"):
            continue
        sha = e.get("sha256")
        if not sha:
            continue
        cur = mkt._get_review(dir_slug)
        if cur.get("sha256") == sha and str((cur.get("review") or {}).get("recommendation") or "") == "install":
            continue
        await mkt._save_review(
            dir_slug,
            sha,
            {
                "risk": "low",
                "summary": "官方内置合并套件，已通过静态清单与代码体安全校验。",
                "concerns": [],
                "recommendation": "install",
            },
        )


class PluginPolicyIn(BaseModel):
    allow_users: Annotated[bool, BeforeValidator(bool_parser("allow_users", True))] = True
    note: str = ""


@app.get("/api/plugins")
def plugins_list(
    request: Request,
    platform: str = "",
    strict_platform: bool = False,
) -> Dict[str, Any]:
    """插件总览（双层多租户视角，支持按 platform 过滤）：
    - 管理员：返回全局宿主全部已装插件 + 每插件面向普通用户的放行策略。
    - 普通用户：默认空白，仅返回该用户自己在市场中安装的插件及其个人启停状态，并标示是否被管理员全局禁用。
    """
    from .plugin_manifest import normalize_plugin_platforms, plugin_matches_platform
    pm = _pm()
    st = _store()
    uid, _, is_admin = _plugin_actor(request)
    policies = st.get_plugin_policies()
    host_list = pm.list_public()
    plat_filter = str(platform or "").strip().lower()

    if is_admin:
        enriched: List[Dict[str, Any]] = []
        for item in host_list:
            row = dict(item)
            p_primary, p_list = normalize_plugin_platforms(row)
            row["platform"] = p_primary
            row["platforms"] = p_list
            if plat_filter and plat_filter != "all":
                if not plugin_matches_platform(row, plat_filter, strict=bool(strict_platform)):
                    continue
            pid = str(row.get("plugin_id") or "")
            pol = policies.get(pid) or {"plugin_id": pid, "allow_users": True, "note": ""}
            row["admin_policy"] = pol
            row["allow_users"] = bool(pol.get("allow_users", True))
            row["scope"] = "global"
            enriched.append(row)
        return {
            "plugins": enriched,
            "host": pm.status(),
            "catalog": pm.catalog(),
            "role": "admin",
            "scope": "global",
            "platform_filter": plat_filter or "all",
        }

    # 普通用户：仅返回其个人在 user_plugins 中 installed=1 的插件（默认初始为空）
    user_map = st.get_user_plugins(uid) if uid else {}
    host_by_id = {str(p.get("plugin_id") or ""): p for p in host_list}
    mkt_entries = _mkt().index()
    mkt_by_id = {
        str(e.get("manifest_plugin_id") or (e.get("manifest") or {}).get("plugin_id") or e.get("plugin_id") or ""): e
        for e in mkt_entries
    }

    user_list: List[Dict[str, Any]] = []
    for pid, up in user_map.items():
        if not up.get("installed"):
            continue
        pol = policies.get(pid) or {"plugin_id": pid, "allow_users": True, "note": ""}
        allow_users = bool(pol.get("allow_users", True))
        hrec = host_by_id.get(pid)
        mrec = mkt_by_id.get(pid)
        if hrec is None and mrec is None:
            continue
        host_enabled = bool(hrec.get("enabled")) if hrec is not None else False
        blocked_by_admin = (not allow_users) or (hrec is not None and not host_enabled)
        user_enabled = bool(up.get("enabled"))
        eff_enabled = bool(user_enabled and not blocked_by_admin)
        base = dict(hrec) if hrec is not None else {
            "plugin_id": pid,
            "name": (mrec or {}).get("name") or pid,
            "version": (mrec or {}).get("version") or "1.0.0",
            "author": (mrec or {}).get("author") or "官方",
            "description": (mrec or {}).get("description") or "",
            "platform": (mrec or {}).get("platform") or "global",
            "platforms": (mrec or {}).get("platforms") or ["*"],
            "permissions": (mrec or {}).get("permissions") or [],
            "event_subscriptions": (mrec or {}).get("event_subscriptions") or [],
            "ui_panels": [
                str(p.get("key") or "overview")
                for p in ((mrec or {}).get("ui") or [])
                if isinstance(p, dict)
            ],
            "crashes": 0,
            "handler_errors": 0,
        }
        p_primary, p_list = normalize_plugin_platforms(base)
        base["platform"] = p_primary
        base["platforms"] = p_list
        if plat_filter and plat_filter != "all":
            if not plugin_matches_platform(base, plat_filter, strict=bool(strict_platform)):
                continue
        base["enabled"] = eff_enabled
        base["user_enabled"] = user_enabled
        base["host_enabled"] = host_enabled
        base["allow_users"] = allow_users
        base["blocked_by_admin"] = blocked_by_admin
        base["policy_note"] = str(pol.get("note") or "")
        base["state"] = "blocked" if blocked_by_admin else ("enabled" if eff_enabled else "disabled")
        base["scope"] = "user"
        _sanitize_plugin_row_for_user(base)
        user_list.append(base)

    return {
        "plugins": user_list,
        "host": {
            "enabled": pm.status().get("enabled", True),
            "plugins": len(user_list),
            "scope": "user",
        },
        "catalog": pm.catalog(),
        "role": "user",
        "scope": "user",
        "platform_filter": plat_filter or "all",
    }


@app.get("/api/plugins/events")
def plugins_events(request: Request,
                   limit: int = 50,
                   name: Optional[str] = None) -> Dict[str, Any]:
    """事件登记表 + 最近事件 + 订阅关系（仅管理员）。"""
    _require_admin_plugin(request)
    b = _bus()
    if b is None:
        return {"registry": event_registry(), "recent": [], "bus": None,
                "subscriptions": []}
    return {"registry": event_registry(), "recent": b.recent(limit, name),
            "bus": b.status(), "subscriptions": b.subscriptions(name)}


@app.get("/api/plugins/catalog")
def plugins_catalog() -> Dict[str, Any]:
    """权限白名单 / UI 组件能力表 / 事件登记表 (前端表单与提示用)。"""
    return _pm().catalog()


# ---------------------------------------------------------- 插件市场 (P6)
class MarketInstallIn(BaseModel):
    plugin_id: str
    expect_sha256: str = ""
    confirm: Annotated[bool, BeforeValidator(
        bool_parser("confirm", False))] = False


def _mkt() -> Any:
    """取插件市场门面 (宿主未初始化时 409)。"""
    _pm()
    from .plugin_market import PluginMarket
    return PluginMarket(
        _settings().get,
        store=_store(),
        router_get=lambda: _state.get("llm_router"))


@app.get("/api/plugins/market")
def plugins_market(request: Request, q: str = "", category: str = "", limit: int = 100,
                   only_valid: bool = False, platform: str = "",
                   strict_platform: bool = False) -> Dict[str, Any]:
    """市场索引 + 检索（融合当前用户的安装/启停态、管理员全局放行策略与平台过滤）。"""
    m = _mkt()
    pm = _pm()
    st = _store()
    uid, _, is_admin = _plugin_actor(request)
    policies = st.get_plugin_policies()
    user_map = {} if is_admin else (st.get_user_plugins(uid) if uid else {})
    entries_raw = m.search(
        q, category, limit, only_valid,
        platform=platform, strict_platform=bool(strict_platform),
    )

    enriched: List[Dict[str, Any]] = []
    for e in entries_raw:
        if not is_admin and str(e.get("tier") or "") == "imported":
            continue
        row = dict(e)
        mf_pid = str(row.get("manifest_plugin_id") or (row.get("manifest") or {}).get("plugin_id") or row.get("plugin_id") or "")
        row["manifest_plugin_id"] = mf_pid
        rec = pm.get_record(mf_pid) or pm.get_record(str(row.get("plugin_id") or ""))
        host_installed = rec is not None and rec.state != "unloaded"
        host_enabled = bool(rec.enabled) if rec is not None else False
        pol = policies.get(mf_pid) or {"plugin_id": mf_pid, "allow_users": True, "note": ""}
        allow_users = bool(pol.get("allow_users", True))

        row["host_installed"] = host_installed
        row["host_enabled"] = host_enabled
        row["allow_users"] = allow_users
        row["policy_note"] = str(pol.get("note") or "")

        if is_admin:
            row["installed"] = host_installed
            row["enabled"] = host_enabled
            row["blocked_by_admin"] = False
        else:
            up = user_map.get(mf_pid)
            u_inst = bool(up and up.get("installed"))
            u_en = bool(up and up.get("enabled"))
            blocked = (not allow_users) or (host_installed and not host_enabled)
            row["installed"] = u_inst
            row["user_enabled"] = u_en
            row["enabled"] = bool(u_inst and u_en and not blocked)
            row["blocked_by_admin"] = blocked
            _sanitize_plugin_row_for_user(row)
        enriched.append(row)

    remote_meta = dict(m.remote_meta() or {})
    if not is_admin:
        remote_meta.pop("market_index_url", None)

    return {
        "entries": enriched,
        "remote": remote_meta,
        "trust_source": str(_settings().get("plugins.trust_source", "official")),
        "role": "admin" if is_admin else "user",
    }


@app.get("/api/plugins/market/{plugin_id}")
def plugins_market_one(plugin_id: str, request: Request) -> Dict[str, Any]:
    _, _, is_admin = _plugin_actor(request)
    e = _mkt().get(plugin_id)
    if not e:
        raise HTTPException(status_code=404, detail="市场里没有这个插件")
    if not is_admin and str(e.get("tier") or "") == "imported":
        raise HTTPException(status_code=404, detail="市场里没有这个插件")
    entry_out = dict(e)
    chk = _mkt().static_check(plugin_id)
    if not is_admin:
        _sanitize_plugin_row_for_user(entry_out)
        if isinstance(chk, dict):
            chk = dict(chk)
            _sanitize_plugin_row_for_user(chk)
    return {"entry": entry_out, "check": chk}


@app.post("/api/plugins/market/{plugin_id}/check")
def plugins_market_check(plugin_id: str, request: Request) -> Dict[str, Any]:
    """安装前静态检查 (不执行插件代码，仅系统管理员)。

    返回 **200 + ``ok=false``** 而不是 4xx —— 前端要把 ``errors`` 逐条列给人看，
    用 4xx 会被 ErrorBox 折叠成一句「请求失败」，用户不知道该改哪里。

    真正的**拦截**在 ``install_from_market`` 里（它自己会重跑 static_check），
    这里只负责「把哪里不对说清楚」。
    """
    _require_admin_plugin(request)
    return _mkt().static_check(plugin_id)


@app.post("/api/plugins/market/{plugin_id}/ai_review")
async def plugins_market_ai(plugin_id: str, request: Request) -> Dict[str, Any]:
    """AI 审阅插件清单（仅管理员）。**仅供参考, 不作为安装依据** (模型可能被投毒)。"""
    _require_admin_plugin(request)
    r = await _mkt().ai_review(plugin_id)
    if not r.get("ok"):
        raise HTTPException(status_code=409, detail=r.get("error"))
    return r


@app.post("/api/plugins/market/install")
async def plugins_market_install(b: MarketInstallIn, request: Request) -> Dict[str, Any]:
    """从市场安装 / 重装插件（管理员操作全局宿主；普通用户隔离安装到个人工作区）。"""
    if not b.confirm:
        raise HTTPException(status_code=428,
                            detail="安装需显式确认 (confirm=true)")
    uid, _, is_admin = _plugin_actor(request)
    if not uid and not is_admin:
        raise HTTPException(status_code=401, detail="请先登录账号")

    m = _mkt()
    pm = _pm()
    st = _store()
    req_pid = _resolve_plugin_id(b.plugin_id)
    e = m.get(req_pid) or m.get(b.plugin_id)
    if e is None:
        raise HTTPException(status_code=404, detail=f"市场里没有插件: {b.plugin_id}")

    dir_slug = str(e.get("plugin_id") or b.plugin_id)
    loaded_id = str(e.get("manifest_plugin_id") or (e.get("manifest") or {}).get("plugin_id") or dir_slug)

    # ---------------- 普通用户分支：受管理员全局策略约束，不修改宿主机全局停启或破坏其他租户
    if not is_admin:
        pol = st.get_plugin_policy(loaded_id)
        if not pol.get("allow_users", True):
            raise HTTPException(
                status_code=403,
                detail=f"管理员已全局停用或限制插件 {loaded_id}，暂不可安装",
            )
        rec = pm.get_record(loaded_id)
        if rec is not None and not rec.enabled:
            raise HTTPException(
                status_code=403,
                detail=f"管理员已在全站停用插件 {loaded_id}，暂不可安装启用",
            )
        # MED-02: 严禁普通用户触发宿主机 install_from_market / pm.load / pm.enable
        if rec is None:
            raise HTTPException(
                status_code=403,
                detail="该插件未由管理员在宿主机安装启用",
            )
        # 校验 sha256（若前端显式传入）
        actual_sha = str(e.get("sha256") or "")
        if b.expect_sha256 and actual_sha and b.expect_sha256 != actual_sha:
            raise HTTPException(
                status_code=400,
                detail={"errors": [f"sha256 不匹配: 期望 {b.expect_sha256[:12]} 实际 {actual_sha[:12]}"]},
            )
        up = await st.set_user_plugin(uid, loaded_id, installed=True, enabled=True)
        return {
            "ok": True,
            "scope": "user",
            "plugin_id": loaded_id,
            "manifest_plugin_id": loaded_id,
            "dir_slug": dir_slug,
            "sha256": e.get("sha256"),
            "user_plugin": up,
        }

    # ---------------- 管理员分支：物理安装/重装到宿主 install_dir 并自动加载启用
    rec = pm.get_record(loaded_id) or pm.records.get(b.plugin_id)
    if rec is not None:
        try:
            await pm.unload(rec.plugin_id)
        except Exception:
            pass
        pm.records.pop(rec.plugin_id, None)
        pm.records.pop(loaded_id, None)
        pm.records.pop(b.plugin_id, None)

    r = m.install_from_market(dir_slug, b.expect_sha256)
    if not r.get("ok"):
        raise HTTPException(status_code=400,
                            detail={"errors": r.get("errors")})

    try:
        owner = _plugin_installer_owner() or uid or "admin"
        _set_pending_owner_safe(pm, loaded_id, owner)
        await pm.load(loaded_id)
        _set_installer_owner_safe(pm, loaded_id, owner)
        await pm.enable(loaded_id)
    except Exception as exc:
        _log.warning("market install load/enable %s warn: %s", loaded_id, exc)
    r["scope"] = "global"
    r["plugin_id"] = loaded_id
    return r


@app.post("/api/plugins/import/local")
async def plugins_import_local(body: Dict[str, Any],
                               request: Request = None) -> Dict[str, Any]:
    """任务 12: 本地路径导插件 —— 可能是「含 manifest.json 的目录」或 .zip。

    安全: 仅系统管理员可调用；必须 confirm=true (执行第三方代码); zip 命中 64MB 上限防磁盘炸弹;
    目录导入严格落入 market/imported/<pid>（绝不写入 official 市场根目录），并拒绝任何符号链接；
    zip 导入先落临时文件扫描，失败立即删除不留残骸。
    """
    if request is not None:
        _require_admin_plugin(request)
    from pathlib import Path as _P
    import shutil as _sh
    import tempfile as _tf
    from .plugin_manifest import ID_RE, ManifestError, validate_manifest
    if not _as_bool_or_400(body.get("confirm"), "confirm", False):
        raise HTTPException(status_code=428,
                            detail="导入会执行第三方插件代码, 需要 confirm=true")
    raw = str(body.get("path") or "").strip().strip('"')
    if not raw:
        raise HTTPException(status_code=400, detail="path 不能为空")
    p = _P(raw)
    if not p.exists():
        raise HTTPException(status_code=404, detail="路径不存在: %s" % raw)
    if p.is_symlink():
        raise HTTPException(status_code=400, detail="禁止导入符号链接路径")
    if p.is_file():
        if p.suffix.lower() not in (".zip",):
            raise HTTPException(status_code=400,
                                detail="本地导入只接受 .zip 文件或含 manifest.json 的目录")
        if p.stat().st_size > _IMPORT_ZIP_MAX_BYTES:
            raise HTTPException(status_code=400, detail="zip 超过 64MB 上限")
        # MED-02: 先暂存临时文件做代码体扫描，拒绝时立即 unlink，绝不遗留恶意 zip 到市场目录
        tmp_zip_path: Optional[Path] = None
        try:
            with _tf.NamedTemporaryFile(prefix="plg_zip_", suffix=".zip", delete=False) as tf_obj:
                tmp_zip_path = _P(tf_obj.name)
            _sh.copy2(p, tmp_zip_path)
            _reject_plugin_code(zip_path=str(tmp_zip_path))
            imp_dir = (_market_dir() / "imported").resolve()
            imp_dir.mkdir(parents=True, exist_ok=True)
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", p.name)
            if not safe_name.lower().endswith(".zip"):
                safe_name += ".zip"
            dest = (imp_dir / safe_name).resolve()
            if dest.parent != imp_dir:
                raise HTTPException(status_code=400, detail="zip 文件名非法")
            _sh.move(str(tmp_zip_path), str(dest))
            tmp_zip_path = None
        finally:
            if tmp_zip_path is not None:
                try:
                    tmp_zip_path.unlink(missing_ok=True)
                except OSError:
                    pass
        zip_p = str(dest)
        owner = _plugin_installer_owner()
        pm = _pm()
        zip_pid = _peek_zip_plugin_id(pm, zip_p)
        if zip_pid:
            _set_pending_owner_safe(pm, zip_pid, owner)
        try:
            r = await pm.install(
                None, zip_p, enable=_as_bool_or_400(body.get("enable"),
                                                    "enable", False))
        except ManifestError as e:
            raise HTTPException(status_code=400,
                                detail={"error": str(e), "errors": e.errors})
        except HTTPException:
            raise
        except Exception as e:                                # noqa: BLE001
            raise HTTPException(status_code=400,
                                detail="%s: %s" % (type(e).__name__, e))
        _set_installer_owner_safe(
            pm, str(r.get("plugin_id") or zip_pid), owner)
        return r

    # 目录导入分支
    if not (p / "manifest.json").is_file() or (p / "manifest.json").is_symlink():
        raise HTTPException(status_code=400,
                            detail="目录里没有合法 manifest.json: %s" % raw)
    try:
        rm = json.loads((p / "manifest.json").read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail="manifest.json 解析失败: %s" % exc)
    if not isinstance(rm, dict):
        raise HTTPException(status_code=400, detail="manifest.json 必须是 JSON 对象")
    pid = str(rm.get("plugin_id") or "").strip()
    if not pid:
        raise HTTPException(status_code=400,
                            detail="manifest.json 缺少 plugin_id")
    if not ID_RE.match(pid):
        raise HTTPException(status_code=400,
                            detail="manifest.plugin_id 格式非法: %r" % pid)
    if pid != p.name:
        raise HTTPException(status_code=400, detail=(
            "目录名 (%s) 与 manifest.plugin_id (%s) 不一致, 重命名目录后重试"
            % (p.name, pid)))
    # MED-02: 递归拒绝源目录中任何符号链接，防止目录逃逸/任意文件复制
    for dirpath, dirnames, filenames in os.walk(p, followlinks=False):
        dp = _P(dirpath)
        if dp.is_symlink():
            raise HTTPException(status_code=400, detail="插件目录包含符号链接，已拒绝导入")
        for ename in list(dirnames) + list(filenames):
            if (dp / ename).is_symlink():
                raise HTTPException(status_code=400, detail="插件目录包含符号链接 (%s)，已拒绝导入" % ename)
    # 剥除自声明 installer_owner，并在拷贝任何文件之前先跑完整清单校验与代码体扫描
    rm.pop("installer_owner", None)
    v = validate_manifest(rm)
    if not v.ok:
        raise HTTPException(status_code=400,
                            detail={"error": "清单校验失败", "errors": v.errors})
    _reject_plugin_code(dir_path=str(p))

    owner = _plugin_installer_owner()
    pm = _pm()
    _set_pending_owner_safe(pm, pid, owner)
    _set_installer_owner_safe(pm, pid, owner)

    # MED-02: 目录导入一律落入 market/imported/<pid>（绝不落入 official 市场根目录）
    official_dir = (_market_dir() / pid).resolve()
    imp_root = (_market_dir() / "imported").resolve()
    imp_dest = (imp_root / pid).resolve()
    if imp_dest.parent != imp_root:
        raise HTTPException(status_code=400, detail="导入目标路径越界")
    src_resolved = p.resolve()
    if src_resolved != official_dir:
        if src_resolved != imp_dest:
            if imp_dest.exists():
                _sh.rmtree(imp_dest, ignore_errors=True)
            imp_root.mkdir(parents=True, exist_ok=True)
            _sh.copytree(p, imp_dest, symlinks=False)
        # 同步暂存到 install_dir/<pid> 以供 pm.install() 直接加载（不污染 official 市场根目录）
        install_root = pm.install_dir().resolve()
        install_dest = (install_root / pid).resolve()
        if install_dest.parent != install_root:
            raise HTTPException(status_code=400, detail="安装目标路径越界")
        install_root.mkdir(parents=True, exist_ok=True)
        if install_dest.exists():
            _sh.rmtree(install_dest, ignore_errors=True)
        _sh.copytree(imp_dest, install_dest, symlinks=False)
    try:
        r = await pm.install(
            rm, None, enable=_as_bool_or_400(body.get("enable"),
                                             "enable", False))
    except ManifestError as e:
        raise HTTPException(status_code=400,
                            detail={"error": str(e), "errors": e.errors})
    except HTTPException:
        raise
    except Exception as e:                            # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    _set_installer_owner_safe(pm, str(r.get("plugin_id") or pid), owner)
    return r


class GithubImportIn(BaseModel):
    repo: str                # owner/repo 或完整 GitHub 链接, 可带 @branch
    ref: str = ""            # 留空 = 仓库默认分支 (先试 main 再试 master)
    subdir: str = ""         # 仓库根下插件所在子目录 (可选, 默认仓库根)
    enable: bool = False
    confirm: Annotated[bool, BeforeValidator(
        bool_parser("confirm", False))] = False


_IMPORT_ZIP_MAX_BYTES = 64 * 1024 * 1024

# P3-12/P3-13 (2026-11-06): GitHub 导入的 name/ref/subdir 都会拼成本地
# 路径或 URL, 必须白名单收紧 —— ref 可含 ".." 拼出目录穿越文件名,
# subdir 段含 ".." 可把临时解包目录外的任意路径按插件装进来。
_GH_SAFE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _gh_repo_name_safe(name: str) -> bool:
    """GitHub 仓库名白名单: ``[A-Za-z0-9._-]{1,64}`` 且禁 ".."。"""
    return bool(_GH_SAFE_RE.match(name or "")) and ".." not in name


def _gh_ref_safe(ref: str) -> bool:
    """GitHub ref (分支/标签) 白名单, 额外禁路径穿越段 ".."。"""
    return bool(_GH_SAFE_RE.match(ref or "")) and ".." not in ref


def _safe_subdir_parts(subdir: str) -> Optional[List[str]]:
    """P3-13: subdir 逐段校验, 返回归一段列表; 含 ".."/空段/非法段 → None。

    统一按 ``/`` 切分 (反斜杠先归一), 丢掉空段与 "."; 只要出现 ".."
    就整体拒绝 —— 与下游 ``Path.resolve()`` 断言构成双保险。
    """
    parts = [seg for seg in str(subdir or "").replace("\\", "/").split("/")
             if seg not in ("", ".")]
    if not parts or any(seg == ".." for seg in parts):
        return None
    return parts


@app.post("/api/plugins/import/github")
async def plugins_import_github(b: GithubImportIn,
                                request: Request) -> Dict[str, Any]:
    """任务 12: GitHub 仓库导插件 (zipball 下载 → 走统一安装管线)。

    repo 支持 ``owner/repo``、GitHub 页面链接和 ``owner/repo@branch``;
    subdir 用于插件不在仓库根目录的场合 (直接按子目录安装)。

    安全 (P3-12/P3-13/P1-8): 仅系统管理员可调用；name/ref 白名单 (禁路径穿越)、subdir 逐段
    拒绝 ".." + resolve 断言、安装前强制代码体扫描 (拒绝级 → 400)。
    """
    _require_admin_plugin(request)
    import httpx as _hx
    from pathlib import Path as _P
    from .plugin_manifest import ManifestError
    if not b.confirm:
        raise HTTPException(status_code=428,
                            detail="导入会执行第三方插件代码, 需要 confirm=true")
    repo = b.repo.strip().rstrip("/")
    m = re.match(r".*github\.com[/:]([^/\s]+)/([^/#?]+)", repo)
    if not m:
        m2 = re.match(r"^([\w.-]+)/([\w.-]+)$", repo)
        if not m2:
            raise HTTPException(status_code=400,
                                detail="repo 写法: owner/repo 或 GitHub 链接")
        owner, name = m2.group(1), m2.group(2)
    else:
        owner, name = m.group(1), m.group(2)
        if "@" in name:
            name, _, r0 = name.partition("@")
            if not b.ref:
                b.ref = r0
    name = name.replace(".git", "")
    # P3-12: name/ref 白名单。name/ref 直接拼 dest 文件名与 codeload URL,
    # ``../`` 形态的 ref 能在市场目录里写出越界文件名, 先在这里拒掉。
    if not (_gh_repo_name_safe(name) and _gh_repo_name_safe(owner)):
        raise HTTPException(status_code=400,
                            detail="repo 名含非法字符 (只允许字母/数字/._-, 且禁 ..)")
    if b.ref and not _gh_ref_safe(b.ref):
        raise HTTPException(status_code=400,
                            detail="ref 含非法字符 (只允许字母/数字/._-, 且禁 ..)")
    # P3-13: subdir 逐段拒绝 ".." (解析与断言在解包分支内做)。
    subdir_parts = _safe_subdir_parts(b.subdir) if b.subdir else None
    if b.subdir and subdir_parts is None:
        raise HTTPException(status_code=400,
                            detail="subdir 含非法路径段 (禁止 ..)")
    b.subdir = "/".join(subdir_parts or [])
    try:
        api_url = "https://api.github.com/repos/%s/%s" % (owner, name)
        async with _hx.AsyncClient(timeout=30.0, follow_redirects=True) as c:
            ref = b.ref
            if not ref:
                try:
                    rj = (await c.get(api_url)).json()
                    if isinstance(rj, dict):
                        ref = str(rj.get("default_branch") or "")
                except Exception:                    # noqa: BLE001
                    ref = ""
            if ref and not _gh_ref_safe(ref):
                # default_branch 是外部数据 (GitHub API 返回), 同样不许
                # 绕过白名单 —— 非法时丢弃, 落回 main/master 兜底。
                ref = ""
            attempts = ([("heads", ref)] if ref
                        else [("heads", "main"), ("heads", "master")])
            blob = b""
            last = 0
            for kind, rv in attempts:
                zip_url = ("https://codeload.github.com/%s/%s/zip/refs/%s/%s"
                           % (owner, name, kind, rv))
                resp = await c.get(zip_url)
                last = resp.status_code
                if resp.status_code == 200:
                    blob = resp.content
                    break
            if not blob:
                raise HTTPException(
                    status_code=404,
                    detail="GitHub 没找到可下载的分支/标签 (main/master, 最后 HTTP %s)"
                    % last)
            if len(blob) > _IMPORT_ZIP_MAX_BYTES:
                raise HTTPException(status_code=400,
                                    detail="仓库 zip 超过 64MB 上限")
    except HTTPException:
        raise
    except _hx.HTTPError as e:
        raise HTTPException(status_code=400, detail="GitHub 网络失败: %s" % e)
    import shutil as _sh
    import tempfile as _tf
    import zipfile as _zf
    from .plugin_manifest import ID_RE
    from .plugin_host import (
        _ZIP_MAX_FILE_BYTES,
        _ZIP_MAX_FILES,
        _ZIP_MAX_TOTAL_BYTES,
    )
    tmp_gh_zip: Optional[Path] = None
    try:
        with _tf.NamedTemporaryFile(prefix="plg_gh_", suffix=".zip", delete=False) as tf_obj:
            tmp_gh_zip = _P(tf_obj.name)
        tmp_gh_zip.write_bytes(blob)

        if b.subdir:
            # 子目录场景: 在临时目录中流式安全解包（拒绝符号链接/越界/解压炸弹），只按子目录装
            with _tf.TemporaryDirectory(prefix="plg_imp_") as td:
                td_root = _P(td).resolve()
                extracted_files = 0
                extracted_total = 0
                with _zf.ZipFile(tmp_gh_zip) as zf:
                    for i in zf.infolist():
                        if i.is_dir():
                            continue
                        if (i.external_attr >> 16) & 0o170000 == 0o120000:
                            raise HTTPException(status_code=400, detail="仓库 zip 包含符号链接条目，已拒绝")
                        norm = i.filename.replace("\\", "/")
                        rel = norm.split("/", 1)[1] if "/" in norm else ""
                        if (
                            not rel
                            or "\x00" in rel
                            or ":" in rel
                            or rel.startswith("/")
                            or ".." in rel.split("/")
                        ):
                            continue
                        extracted_files += 1
                        if extracted_files > _ZIP_MAX_FILES:
                            raise HTTPException(status_code=400, detail="仓库 zip 文件数超过上限")
                        tgt = (td_root / _P(*rel.split("/"))).resolve()
                        if not tgt.is_relative_to(td_root):
                            continue
                        tgt.parent.mkdir(parents=True, exist_ok=True)
                        file_written = 0
                        with zf.open(i) as src, open(tgt, "wb") as dst:
                            while True:
                                chunk = src.read(65536)
                                if not chunk:
                                    break
                                file_written += len(chunk)
                                extracted_total += len(chunk)
                                if file_written > _ZIP_MAX_FILE_BYTES:
                                    raise HTTPException(status_code=400, detail="仓库 zip 单文件解压超过上限")
                                if extracted_total > _ZIP_MAX_TOTAL_BYTES:
                                    raise HTTPException(status_code=400, detail="仓库 zip 解压总量超过上限")
                                dst.write(chunk)
                sub = (td_root / _P(*b.subdir.split("/"))).resolve()
                if not sub.is_relative_to(td_root):
                    raise HTTPException(status_code=400, detail=(
                        "subdir 解析越界: %s" % b.subdir))
                if not (sub / "manifest.json").is_file():
                    raise HTTPException(status_code=400, detail=(
                        "subdir=%s 下没有 manifest.json" % b.subdir))
                rm = json.loads((sub / "manifest.json").read_text(encoding="utf-8"))
                sub_pid = str((rm or {}).get("plugin_id") or "").strip()
                if not sub_pid or not ID_RE.match(sub_pid):
                    raise HTTPException(status_code=400, detail=(
                        "manifest.json 缺少有效 plugin_id"))
                stage = (td_root / "_stage").resolve()
                stage.mkdir(parents=True, exist_ok=True)
                final = (stage / sub_pid).resolve()
                if not final.is_relative_to(stage) or final.name != sub_pid:
                    raise HTTPException(status_code=400, detail="manifest.json 缺少有效 plugin_id")
                _sh.copytree(sub, final, symlinks=False)
                return await plugins_import_local(
                    {"path": str(final), "confirm": True, "enable": b.enable},
                    request=request)

        # P1-8 / MED-02: 先对临时文件做代码体扫描，拒绝时自动 unlink 不留残骸到市场目录
        _reject_plugin_code(zip_path=str(tmp_gh_zip))
        imp_dir = (_market_dir() / "imported").resolve()
        imp_dir.mkdir(parents=True, exist_ok=True)
        dest = (imp_dir / ("%s-%s.zip" % (name, ref or "zip"))).resolve()
        if dest.parent != imp_dir:
            raise HTTPException(status_code=400, detail="导入目标路径越界")
        _sh.move(str(tmp_gh_zip), str(dest))
        tmp_gh_zip = None
    finally:
        if tmp_gh_zip is not None:
            try:
                tmp_gh_zip.unlink(missing_ok=True)
            except OSError:
                pass
    gh_owner = _plugin_installer_owner()
    gh_pm = _pm()
    gh_pid = _peek_zip_plugin_id(gh_pm, str(dest))
    if gh_pid:
        _set_pending_owner_safe(gh_pm, gh_pid, gh_owner)
    try:
        r = await gh_pm.install(None, str(dest), enable=b.enable)
    except ManifestError as e:
        raise HTTPException(status_code=400,
                            detail={"error": str(e), "errors": e.errors})
    except HTTPException:
        raise
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    # P1-4: 归属租户接线 (zip 内 manifest 可能自带 installer_owner 伪装,
    # install 后按真实落位 pid 显式覆盖; 无身份 → None, 插件侧拒绝)。
    _set_installer_owner_safe(gh_pm, str(r.get("plugin_id") or gh_pid), gh_owner)
    return r


@app.post("/api/plugins/scaffold")
def plugins_scaffold(b: "ScaffoldIn", request: Request) -> Dict[str, Any]:
    """在插件市场目录生成一个最小可运行插件骨架（仅管理员，不自动安装）。"""
    _require_admin_plugin(request)
    import re as _re
    pid = (b.plugin_id or "").strip()
    if not _re.match(r"^[a-z0-9][a-z0-9_.-]{2,48}$", pid):
        raise HTTPException(status_code=400,
                            detail="plugin_id 只允许小写字母/数字/._-，3-49 位")
    root = _market_dir() / pid
    if root.exists():
        raise HTTPException(status_code=409, detail="目录已存在: %s" % root)
    root.mkdir(parents=True, exist_ok=False)
    events = [e for e in (b.events or []) if e]
    perms = [p for p in (b.permissions or ["read:store"]) if p]
    target_plat = str(b.platform or "global").strip().lower() or "global"
    from .plugin_manifest import PLATFORM_SLUG_RE
    if target_plat != "global" and not PLATFORM_SLUG_RE.match(target_plat):
        raise HTTPException(status_code=400, detail="platform 格式非法 (需 'global' 或 2-32 位小写平台标识)")
    manifest = {
        "plugin_id": pid,
        "name": b.name or pid,
        "version": "0.1.0",
        "author": "local",
        "description": b.description or "本地新建插件",
        "platform": target_plat,
        "platforms": ["*"] if target_plat == "global" else [target_plat],
        "entrypoint": "plugin.py",
        "permissions": perms,
        "event_subscriptions": events,
        "config": {},
        "requires": {"platform": "1.0.0"},
        "ui": [],
    }
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    doc_literal = json.dumps(b.description or pid, ensure_ascii=False)
    (root / "plugin.py").write_text(
        '''# -*- coding: utf-8 -*-
%s
from __future__ import annotations


class Plugin:
    def __init__(self, ctx):
        self.ctx = ctx

    def on_load(self):
        self.ctx.log("loaded: %s")

    def on_enable(self):
        pass

    def on_disable(self):
        pass

    def on_unload(self):
        pass

    # 事件回调按 manifest.event_subscriptions 自动映射: room.sample -> on_room_sample
    def on_room_sample(self, ev):
        pass


def setup(ctx):
    return Plugin(ctx)
''' % (doc_literal, pid), encoding="utf-8")
    (root / "README.md").write_text(
        "# %s\n\n%s\n\n- plugin_id: `%s`\n- 目标平台: `%s`\n- 事件: %s\n- 权限: %s\n"
        % (b.name or pid, b.description or "", pid, target_plat,
           ", ".join(events) or "(无)", ", ".join(perms)), encoding="utf-8")
    return {"ok": True, "plugin_id": pid, "platform": target_plat, "dir": str(root),
            "files": ["manifest.json", "plugin.py", "README.md"],
            "next": "到「市场」里对该插件做静态检查，再安装"}


@app.post("/api/plugins/install")
async def plugins_install(b: PluginInstallIn,
                          request: Request = None) -> Dict[str, Any]:
    """安装插件。body: manifest (+ 可选 zip_path)。校验失败返回 400 并列出全部问题。

    阶段1-③加固: (0) 仅系统管理员可调用; (1) 需 confirm=true 显式确认; (2) zip_path 只允许
    插件市场目录内的 .zip (见 _resolve_market_zip), 堵死"任意本地 zip
    -> 解包执行"的远程 RCE 通道。
    """
    if request is not None:
        _require_admin_plugin(request)
    from .plugin_manifest import ManifestError
    if not b.confirm:
        raise HTTPException(status_code=400,
                            detail="安装需显式确认 (confirm=true)")
    zip_path: Optional[str] = b.zip_path
    if zip_path:
        try:
            zip_path = str(_resolve_market_zip(zip_path))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        # P1-8: 直接安装 zip 同样强制代码体扫描 (与市场/导入路径同一词表)。
        _reject_plugin_code(zip_path=zip_path)
    # P1-4: 归属租户接线。请求 manifest 自带的 installer_owner 一律剥除
    # (manifest 显式字段优先级最高, 不剥等于攻击者可自封归属), 归属以
    # 当前请求用户为准; 无身份 → None (插件侧 store_query 拒绝, fail-closed)。
    manifest = dict(b.manifest) if b.manifest is not None else None
    if manifest is not None:
        manifest.pop("installer_owner", None)
    owner = _plugin_installer_owner()
    pm = _pm()
    pid0 = str((manifest or {}).get("plugin_id") or "")
    if not pid0 and zip_path:
        pid0 = _peek_zip_plugin_id(pm, zip_path)
    if pid0:
        _set_pending_owner_safe(pm, pid0, owner)
        _set_installer_owner_safe(pm, pid0, owner)
    try:
        r = await pm.install(manifest, zip_path, enable=b.enable)
    except ManifestError as e:
        raise HTTPException(status_code=400,
                            detail={"error": str(e), "errors": e.errors})
    except HTTPException:
        raise
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))
    # zip 路径 manifest=None, install 前拿不到 pid —— 装完后按返回的
    # plugin_id 再写一次, 同时覆盖 zip 内 manifest 自带的伪装键。
    _set_installer_owner_safe(pm, str(r.get("plugin_id") or pid0), owner)
    return r


@app.get("/api/plugins/{plugin_id}")
def plugins_get(plugin_id: str, request: Request) -> Dict[str, Any]:
    pid = _ensure_user_plugin_access(request, plugin_id)
    pm = _pm()
    rec = pm.get_record(pid)
    if not rec:
        raise HTTPException(status_code=404, detail="插件未加载: %s" % pid)
    uid, _, is_admin = _plugin_actor(request)
    st = _store()
    pol = st.get_plugin_policy(rec.plugin_id)
    out = rec.public()
    out["manifest"] = rec.manifest
    out["review"] = rec.review
    out["allow_users"] = bool(pol.get("allow_users", True))
    if not is_admin:
        up = st.get_user_plugin(uid, rec.plugin_id) if uid else None
        blocked = (not out["allow_users"]) or (not rec.enabled)
        out["installed"] = bool(up and up.get("installed"))
        out["user_enabled"] = bool(up and up.get("enabled"))
        out["blocked_by_admin"] = blocked
        out["enabled"] = bool(out["installed"] and out["user_enabled"] and not blocked)
        _sanitize_plugin_row_for_user(out)
    return out


@app.post("/api/plugins/{plugin_id}/admin/policy")
async def plugins_admin_policy(plugin_id: str, b: PluginPolicyIn, request: Request) -> Dict[str, Any]:
    """仅系统管理员：设置插件对普通用户的全局开放/禁用策略（最高管理权限）。"""
    _, uname = _require_admin_plugin(request)
    pid = _resolve_plugin_id(plugin_id)
    st = _store()
    pol = await st.set_plugin_policy(pid, allow_users=b.allow_users, note=b.note, updated_by=uname or "admin")
    return {"ok": True, "plugin_id": pid, "policy": pol}


@app.post("/api/plugins/{plugin_id}/enable")
async def plugins_enable(plugin_id: str, request: Request) -> Dict[str, Any]:
    from .plugin_host import PluginLoadError
    pid = _resolve_plugin_id(plugin_id)
    uid, _, is_admin = _plugin_actor(request)
    if not is_admin:
        if not uid:
            raise HTTPException(status_code=401, detail="请先登录账号")
        st = _store()
        pol = st.get_plugin_policy(pid)
        if not pol.get("allow_users", True):
            raise HTTPException(status_code=403, detail=f"管理员已全局禁用插件 {pid}，暂不可启用")
        pm = _pm()
        rec = pm.get_record(pid)
        if rec is None or not rec.enabled:
            raise HTTPException(status_code=403, detail=f"管理员已在全站停用插件 {pid}，暂不可启用")
        cur = st.get_user_plugin(uid, pid)
        if not cur or not cur.get("installed"):
            raise HTTPException(status_code=404, detail=f"您尚未安装插件 {pid}，请先在插件市场安装")
        up = await st.set_user_plugin(uid, pid, installed=True, enabled=True)
        return {"ok": True, "scope": "user", "plugin_id": pid, "enabled": True, "state": "enabled", "user_plugin": up}
    try:
        return await _pm().enable(pid)
    except PluginLoadError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/api/plugins/{plugin_id}/disable")
async def plugins_disable(plugin_id: str, request: Request) -> Dict[str, Any]:
    from .plugin_host import PluginLoadError
    pid = _resolve_plugin_id(plugin_id)
    uid, _, is_admin = _plugin_actor(request)
    if not is_admin:
        if not uid:
            raise HTTPException(status_code=401, detail="请先登录账号")
        st = _store()
        cur = st.get_user_plugin(uid, pid)
        if not cur or not cur.get("installed"):
            raise HTTPException(status_code=404, detail=f"您尚未安装插件 {pid}")
        up = await st.set_user_plugin(uid, pid, installed=True, enabled=False)
        return {"ok": True, "scope": "user", "plugin_id": pid, "enabled": False, "state": "disabled", "user_plugin": up}
    try:
        return await _pm().disable(pid)
    except PluginLoadError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/api/plugins/{plugin_id}/reload")
async def plugins_reload(plugin_id: str, request: Request) -> Dict[str, Any]:
    _require_admin_plugin(request)
    pid = _resolve_plugin_id(plugin_id)
    from .plugin_manifest import ManifestError
    try:
        return await _pm().reload(pid)
    except ManifestError as e:
        raise HTTPException(status_code=400,
                            detail={"error": str(e), "errors": e.errors})
    except Exception as e:                                # noqa: BLE001
        raise HTTPException(status_code=400,
                            detail="%s: %s" % (type(e).__name__, e))


@app.post("/api/plugins/{plugin_id}/uninstall")
async def plugins_uninstall(plugin_id: str,
                            request: Request,
                            remove_files: bool = True) -> Dict[str, Any]:
    pid = _resolve_plugin_id(plugin_id)
    uid, _, is_admin = _plugin_actor(request)
    if not is_admin:
        if not uid:
            raise HTTPException(status_code=401, detail="请先登录账号")
        st = _store()
        up = await st.set_user_plugin(uid, pid, installed=False, enabled=False)
        return {"ok": True, "scope": "user", "plugin_id": pid, "removed": [], "user_plugin": up}
    return await _pm().uninstall(pid, remove_files=remove_files)


@app.get("/api/plugins/{plugin_id}/health")
def plugins_health(plugin_id: str, request: Request) -> Dict[str, Any]:
    """健康状态: 崩溃次数 / 最后错误 / 重启次数 / 订阅投递统计（仅管理员）。"""
    _require_admin_plugin(request)
    return _pm().health(_resolve_plugin_id(plugin_id))


@app.get("/api/plugins/{plugin_id}/ui")
async def plugins_ui(plugin_id: str, request: Request) -> Dict[str, Any]:
    """面板 schema + 实际数据 (前端纯渲染)。"""
    pid = _ensure_user_plugin_access(request, plugin_id)
    return await _pm().resolve_panels(pid)


@app.get("/api/plugins/{plugin_id}/ui/{panel_key}")
async def plugins_ui_panel(plugin_id: str, panel_key: str, request: Request) -> Dict[str, Any]:
    pid = _ensure_user_plugin_access(request, plugin_id)
    j = await _pm().resolve_panel(pid, panel_key)
    if not j.get("ok"):
        raise HTTPException(status_code=404,
                            detail={"error": j.get("error"),
                                    "available": j.get("available")})
    return j


@app.post("/api/plugins/{plugin_id}/config")
async def plugins_set_config(plugin_id: str, b: PluginConfigIn, request: Request) -> Dict[str, Any]:
    """仅系统管理员：保存插件全局自定义配置。"""
    _require_admin_plugin(request)
    pid = _resolve_plugin_id(plugin_id)
    pm = _pm()
    rec = pm.get_record(pid)
    if not rec:
        raise HTTPException(status_code=404, detail="插件未加载: %s" % pid)
    path = "plugin_config.%s" % rec.plugin_id
    if not path.startswith("plugin_config."):
        raise HTTPException(status_code=400, detail="非法配置路径")
    r = await _settings().set(path, b.values, by="plugin-config:%s" % rec.plugin_id)
    if rec.ctx is not None:
        rec.ctx.config = dict(b.values)
    return {"ok": bool(r.get("ok")), "path": path, "result": r}


@app.post("/api/plugins/{plugin_id}/upgrade")
async def plugins_upgrade(plugin_id: str, request: Request) -> Dict[str, Any]:
    """仅系统管理员：从市场检查并升级已安装插件，重新加载。"""
    _require_admin_plugin(request)
    pid = _resolve_plugin_id(plugin_id)
    pm = _pm()
    m = _mkt()
    try:
        await pm.disable(pid)
    except Exception:
        pass
    r = m.install_from_market(pid)
    if not r.get("ok"):
        try:
            await pm.enable(pid)
        except Exception:
            pass
        raise HTTPException(status_code=400, detail={"errors": r.get("errors")})
    rel = await pm.reload(pid)
    return {"ok": True, "plugin_id": pid, "reload": rel}


@app.post("/api/plugins/{plugin_id}/action/{action_name}")
async def plugins_action(plugin_id: str, action_name: str, body: Optional[Dict[str, Any]] = None, request: Request = None) -> Dict[str, Any]:
    """调用插件暴露的 action_* 动作 (支持旧插件 ID 自动映射至合并套件与多租户权限校验)。"""
    from .auth import current_user_var
    pid = _ensure_user_plugin_access(request, plugin_id) if request is not None else _resolve_plugin_id(plugin_id)
    act = str(action_name or "").strip()
    if not act or act.startswith("_") or not re.match(r"^[A-Za-z][A-Za-z0-9_]*$", act):
        raise HTTPException(status_code=400, detail=f"非法插件动作名: {action_name}")
    pm = _pm()
    rec = pm.get_record(pid)
    if not rec:
        raise HTTPException(status_code=404, detail=f"插件未安装或未加载: {pid}")
    if not rec.enabled:
        raise HTTPException(status_code=400, detail=f"插件已停用，请先启用插件: {pid}")
    if not rec.instance:
        raise HTTPException(status_code=400, detail=f"插件实例未就绪: {pid}")

    inst = rec.instance
    fn = getattr(inst, f"action_{act}", None)
    if not fn or not callable(fn):
        raise HTTPException(status_code=404, detail=f"插件 {pid} 未定义动作: {action_name}")

    import inspect
    sig = inspect.signature(fn)
    params = sig.parameters
    u = _current_user(request) if request is not None else None
    cv_tok = None
    try:
        if u:
            cv_tok = current_user_var.set(u)
        if len(params) == 0:
            res = fn()
        elif len(params) == 1 and list(params.keys())[0] in ("params", "body", "data", "payload"):
            b = body or {}
            res = fn(b)
        else:
            b = body or {}
            kw = {k: v for k, v in b.items() if k in params}
            res = fn(**kw)

        if inspect.isawaitable(res):
            res = await res
        return {"ok": True, "plugin_id": rec.plugin_id, "action": action_name, "data": res}
    except Exception as e:
        _log.error("Plugin action %s.%s error: %s", pid, action_name, e, exc_info=True)
        return {"ok": False, "plugin_id": rec.plugin_id, "action": action_name, "error": str(e)}
    finally:
        if cv_tok is not None:
            current_user_var.reset(cv_tok)


# ---------------- models ----------------

class AccountIn(BaseModel):
    label: str = Field(..., description="账号备注名")
    cookies: Dict[str, str] = Field(default_factory=dict)
    note: str = ""
    uid: Optional[str] = Field(None, description="账号 UID (扫码/导入时可显式提供)")
    proxy_url: Optional[str] = None
    role_tags: Optional[List[str]] = None
    group_name: Optional[str] = "默认矩阵分组"
    daily_quota: Optional[Dict[str, int]] = None
    platform: str = Field("douyin", description="所属平台 ID (douyin/xiaohongshu/bilibili/kuaishou/...)")


class AccountPatch(BaseModel):
    label: Optional[str] = None
    cookies: Optional[Dict[str, str]] = None
    note: Optional[str] = None
    uid: Optional[str] = None
    enabled: Optional[bool] = None
    proxy_url: Optional[str] = None
    role_tags: Optional[List[str]] = None
    group_name: Optional[str] = None
    daily_quota: Optional[Dict[str, int]] = None

class MatrixDispatchIn(BaseModel):
    room_ids: List[str]
    role: str = "monitor" 


class ImportIn(BaseModel):
    label: str = "默认账号"
    cookie_file: Optional[str] = None
    note: str = ""


class AccountRevealIn(BaseModel):
    reason: str = Field("", max_length=500, description="导出用途说明(仅入审计日志)")


class ProbeIn(BaseModel):
    room_id: str = Field(..., description="真实直播间号 (webcast 探测必需)")
    account_id: Optional[str] = None
    only: Optional[List[str]] = None
    include_alt_host: bool = True


class DownloadIn(BaseModel):
    aweme_id: str = ""
    short_url: str = ""
    account_id: Optional[str] = None
    images_only: bool = False
    quality: str = ""          # 指定 gear_name；留空自动选体积最小且不超限的档
    max_mb: int = 200          # 单文件上限，防止误下几百 MB 长视频
    kind: str = "auto"         # auto|video|cover|audio|images|all
    category: str = ""         # 子目录名（如 user_batch），留空用 aweme_id


# ---------------- health / features ----------------

@app.get("/api/health")
def health() -> Dict[str, Any]:
    st = store()
    accts = st.list()
    s = _store()
    runtime: Dict[str, Any] = {}
    try:
        from . import live_thumb as _thumb
        feeds = _thumb.all_feeds()
        runtime["thumb_total"] = len(feeds)
        runtime["thumb_running"] = len(
            [f for f in feeds if f.status().get("running")])
    except Exception:                                       # noqa: BLE001
        pass
    try:
        from . import im_ws as _imws
        runtime["im_ws_running"] = len(_imws.all_ws_clients() or [])
    except Exception:                                       # noqa: BLE001
        runtime["im_ws_running"] = None
    return {
        "ok": True,
        "version": app.version,
        "accounts": len(accts),
        "features": feat.summary(),
        "db": {"path": s.path, "disk_bytes": s.disk_bytes()},
        "settings_revision": _settings().revision,
        "runtime": runtime,
    }


@app.get("/api/features")
def features() -> Dict[str, Any]:
    return {
        "categories": feat.by_category(),
        "summary": feat.summary(),
        "known_webcast_paths": [
            {"key": k, "path": p, "desc": d} for k, p, d in feat.KNOWN_WEBCAST_PATHS
        ],
        "probe_targets": [
            {"key": k, "path": p, "desc": d} for k, p, d in feat.PROBE_TARGETS
        ],
    }


# ---------------- accounts ----------------

def _resolve_cookie_file(p: str) -> Path:
    """import 端点 cookie_file 路径白名单 (CRIT-04)。

    仅允许:
      1. ``console/data/imports/`` 目录内的 ``.json`` 文件;
      2. 向后兼容: 直接位于 ``console/data/`` 根目录且文件名以 ``cookie`` 开头的 ``.json`` 文件。
    严禁访问 ``plugins/``、``attested_profile/``、``accounts.json*``、
    ``im_desktop_state.json``、``mstoken.json``、``mstok_body.json``、
    ``protocol_profile.json``、``live_*.json`` 及符号链接外链。
    """
    raw_p = str(p or "").strip()
    if not raw_p or "\x00" in raw_p:
        raise ValueError("cookie_file 路径非法")
    base = Path(_state.get("_data_dir") or "console/data").resolve()
    imports_dir = (base / "imports").resolve()
    cand = Path(raw_p)
    if cand.is_symlink():
        raise ValueError("cookie_file 不允许使用符号链接")
    rp = cand.resolve()
    if rp.suffix.lower() != ".json":
        raise ValueError("cookie_file 必须是 .json 文件")
    if rp.is_dir():
        raise ValueError("cookie_file 不能是目录")
    try:
        rel = rp.relative_to(base)
    except ValueError:
        raise ValueError("cookie_file 必须位于 console/data/imports/ 目录内")
    denied_dirs = {"plugins", "attested_profile", "verify_assets"}
    denied_files = {
        "accounts.json",
        "im_desktop_state.json",
        "mstoken.json",
        "mstok_body.json",
        "protocol_profile.json",
    }
    parts_lower = [part.lower() for part in rel.parts]
    fname = rp.name.lower()
    if any(seg in denied_dirs for seg in parts_lower[:-1]):
        raise ValueError("cookie_file 禁止访问受保护的内部目录")
    if (
        fname in denied_files
        or fname.startswith("accounts.json")
        or fname.startswith("live_")
    ):
        raise ValueError("cookie_file 禁止读取系统状态/凭据文件")
    in_imports = rp.is_relative_to(imports_dir)
    direct_cookie = (rp.parent == base and fname.startswith("cookie"))
    if not (in_imports or direct_cookie):
        raise ValueError("cookie_file 必须位于 console/data/imports/ 目录内")
    return rp


def _sync_default_manager() -> None:
    d = store().default()
    m = get_manager(d.account_id) if d is not None else None
    if m is not None:
        set_manager(m)
    ms = all_managers()
    _state["manager"] = m or (ms[0] if ms else None)


def _rebind_account_runtime(account_id: Optional[str] = None) -> None:
    """只刷新指定账号的采集器/Hub；绝不把在采任务热切到别的账号。"""
    sup = _state.get("supervisor")
    for a in store().list():
        if account_id is not None and a.account_id != account_id:
            continue
        if not a.enabled:
            continue
        try:
            client, acct = client_for(a.account_id)
        except Exception:
            continue
        mgr = get_manager(a.account_id)
        if mgr is None:
            mgr = CollectorManager(_store(), _settings(), sup,
                                   _state.get("http"),
                                   account_id=acct.account_id)
            mgr.alerter = _state.get("alerter")
        try:
            mgr.bind(client, acct)
        except Exception:
            continue
        set_manager(mgr)
        limiter = None
        if sup is not None:
            try:
                limiter = sup.limiters.peek(acct.account_id)
            except Exception:
                limiter = None
        try:
            LiveHub.for_account(acct.account_id).bind(
                client, acct, limiter=limiter)
        except Exception:
            pass
        # cookie 更新后，运行中的 IM WS 必须重建才会用新凭据。
        try:
            from . import im_ws as _imws
            _imws.stop_ws_client(acct.account_id)
        except Exception:
            pass
    _sync_default_manager()


async def _stop_account_runtime(account_id: str) -> None:
    m = remove_manager(account_id)
    if m is not None:
        try:
            await m.stop_all()
        except Exception:
            pass
    try:
        h = LiveHub.for_account(account_id)
        await h.stop()
        h.bind(None, None)
    except Exception:
        pass
    try:
        from . import im_ws as _imws
        _imws.stop_ws_client(account_id)
    except Exception:
        pass
    try:
        from . import live_thumb as _thumb
        await _thumb.stop_account(account_id)
    except Exception:
        pass
    _sync_default_manager()


def _mstoken_public() -> Dict[str, Any]:
    """给 UI 的 msToken 供应总览 (只读、脱敏: 只有存在性/长度/时间, 无明文)。

    R10: msToken 由全局 mstoken.json 缓存 + 常驻 auto_refresher 轮换,
    账号自身又有 cookies 里的私有 msToken —— 两层状态一起下发, 账号卡
    才能同时显示「本账号是否带 msToken」与「全局轮换缓存还剩多久」。
    """
    from . import mstoken
    st = mstoken.status()
    ar = st.get("auto_refresher") or {}
    return {
        "cached": st.get("cached"),
        "token_len": st.get("token_len"),
        "obtained_at": st.get("obtained_at"),
        "source": st.get("source"),
        "expires_at": st.get("expires_at"),
        "expires_in": st.get("expires_in"),
        "auto_refresher": {
            "task_alive": ar.get("task_alive"),
            "in_flight": ar.get("in_flight"),
            "next_run_in": ar.get("next_run_in"),
            "last_run_at": ar.get("last_run_at"),
            "last_ok": ar.get("last_ok"),
            "attempts": ar.get("attempts"),
            "consecutive_fail": ar.get("consecutive_fail"),
            "margin_seconds": ar.get("margin_seconds"),
        },
    }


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


# ================================================================
# 会员等级与审计日志专属 API 路由
# ================================================================
@app.get("/api/audit/logs")
def get_audit_logs_api(
    target_user_id: Optional[str] = None,
    action_group: Optional[str] = None,
    status: Optional[str] = None,
    keyword: Optional[str] = None,
    start_time: Optional[float] = None,
    end_time: Optional[float] = None,
    page: int = 1,
    page_size: int = 50,
    request: Request = None,
) -> Dict[str, Any]:
    """查询操作审计日志。
    权限隔离:
    - 系统管理员: 可看全平台所有租户日志，可自由指定 target_user_id;
    - 普通会员: 强制锁定只能看自身 user_id 的操作日志。
    """
    from .audit_log import query_audit_logs
    u = _current_user(request)
    limit = max(1, min(page_size, 200))
    offset = (max(1, page) - 1) * limit
    logs, total = query_audit_logs(
        current_user=u,
        target_user_id=target_user_id,
        action_group=action_group,
        status=status,
        keyword=keyword,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=offset,
    )
    return {
        "ok": True,
        "logs": logs,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@app.get("/api/audit/stats")
def get_audit_stats_api(request: Request) -> Dict[str, Any]:
    """获取操作审计统计指标 (管理员查全平台，普通用户查自身)。"""
    from .audit_log import get_audit_stats
    u = _current_user(request)
    stats = get_audit_stats(current_user=u)
    return {"ok": True, "stats": stats}


@app.get("/api/audit/export")
def export_audit_csv_api(
    target_user_id: Optional[str] = None,
    action_group: Optional[str] = None,
    status: Optional[str] = None,
    request: Request = None,
):
    """导出操作审计日志 CSV 文件。"""
    from fastapi.responses import Response
    from .audit_log import export_audit_logs_csv
    u = _current_user(request)
    csv_text = export_audit_logs_csv(
        current_user=u,
        target_user_id=target_user_id,
        action_group=action_group,
        status=status,
    )
    filename = f"audit_logs_{time.strftime('%Y%m%d_%H%M%S')}.csv"
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        }
    )


@app.get("/api/accounts/matrix/summary")
def get_matrix_summary(request: Request) -> Dict[str, Any]:
    from .accounts import MatrixDispatcher
    st = store()
    u = _current_user(request)
    is_adm = (u.get("role") == "admin")
    owner_id = "" if is_adm else (u.get("id") or "")
    disp = MatrixDispatcher(st, owner_id=owner_id, is_admin=is_adm)
    return {"ok": True, "matrix": disp.get_matrix_summary()}


@app.post("/api/accounts/matrix/dispatch")
def dispatch_matrix_tasks(body: MatrixDispatchIn, request: Request) -> Dict[str, Any]:
    from .accounts import MatrixDispatcher
    st = store()
    u = _current_user(request)
    is_adm = (u.get("role") == "admin")
    owner_id = "" if is_adm else (u.get("id") or "")
    disp = MatrixDispatcher(st, owner_id=owner_id, is_admin=is_adm)
    allocation = disp.dispatch_rooms(body.room_ids, role=body.role)
    return {"ok": True, "allocation": allocation}


@app.get("/api/accounts")
def list_accounts(request: Request, platform: str = "") -> Dict[str, Any]:
    st = store()
    u = _current_user(request)
    is_adm = (u.get("role") == "admin")
    uid = str(u.get("id") or "").strip()
    if not is_adm and not uid:
        return {"accounts": [], "default_id": None,
                "store_path": "", "store_error": None, "mstoken": {}}
    plat = str(platform or "").strip().lower()
    plat_arg = plat if (plat and plat != "all") else None
    accts = st.list(owner_id=uid, is_admin=is_adm, platform=plat_arg)
    d = st.default(owner_id=uid, is_admin=is_adm, platform=plat_arg)
    return {"accounts": [a.public(is_default=(d is not None and a.account_id == d.account_id)) for a in accts],
            "default_id": d.account_id if d is not None else None,
            "platform": plat_arg or "all",
            "store_path": st.path if is_adm else "",
            "store_error": st.load_error if is_adm else None,
            "mstoken": _mstoken_public() if is_adm else {}}


@app.post("/api/accounts")
async def add_account(body: AccountIn, request: Request) -> Dict[str, Any]:
    """新增账号（入库后自动尝试拉取平台个人基本信息：头像、昵称、平台号、粉丝/作品数）。

    ⚠ **空 cookies 一律拒绝**。``AccountIn.cookies`` 默认是 ``{}``,
    UI 的「添加账号」弹窗如果用户没粘贴就提交, 旧代码会
    ``add(label, {})`` → 写一条**空账号**并立即 ``_save()``。
    这条空账号没有任何用处, 却会让「物料齐备」的判断失真,
    也会在后续被当成默认账号去跑采集/登录(全是 401)。

    判定口径与 :func:`auth_qr_import` 保持一致 (全为空白也算空)。
    """
    cookies = {k: v for k, v in (body.cookies or {}).items()
               if str(k).strip() and str(v).strip()}
    if not cookies:
        raise HTTPException(
            status_code=400,
            detail="cookies 不能为空 (全为空白也算空) —— 请粘贴 cookie, "
                   "或改用「从文件导入」(POST /api/accounts/import)")
    u = _current_user(request)
    from .user_auth import check_account_binding_limit
    from .audit_log import record_audit
    from .accounts import _STORE_LOCK
    st = store()
    from .platforms import get_platform_registry, is_valid_platform_id, normalize_platform_id
    plat = normalize_platform_id(body.platform, default="douyin")
    if not is_valid_platform_id(plat):
        raise HTTPException(status_code=400, detail=f"非法 platform: {body.platform!r}")
    if not get_platform_registry().has(plat):
        raise HTTPException(status_code=400, detail=f"未注册的平台: {plat}")
    # SEC-16: 在 _STORE_LOCK 内原子完成配额检查与账号添加，消除并发绑定竞态
    with _STORE_LOCK:
        user_accts = [a for a in st.list() if getattr(a, "owner_id", "admin") == u["id"]]
        ok, limit_msg = check_account_binding_limit(u["id"], len(user_accts))
        if not ok:
            record_audit(
                user_id=u["id"], username=u["username"], role=u.get("role", "user"),
                action_group="ACCOUNT", action_name="ACCOUNT_BIND_BLOCKED",
                target_res=body.label, status="BLOCKED", details={"reason": limit_msg}, request=request
            )
            raise HTTPException(status_code=403, detail=limit_msg)
        a = st.add(body.label, cookies, note=body.note, uid=body.uid, owner_id=u["id"], proxy_url=body.proxy_url, role_tags=body.role_tags, group_name=body.group_name or "默认矩阵分组", daily_quota=body.daily_quota, platform=plat)
    if a.platform == "douyin":
        _rebind_account_runtime(a.account_id)
    # 登录后立即自动拉取一次平台个人基本信息（超时安全兜底，绝不阻塞或导致导入失败）
    try:
        await asyncio.wait_for(fetch_and_save_account_profile(a.account_id), timeout=8.0)
        a = st.get(a.account_id)
    except Exception:                                       # noqa: BLE001
        pass
    record_audit(
        user_id=u["id"], username=u["username"], role=u.get("role", "user"),
        action_group="ACCOUNT", action_name="ACCOUNT_ADD",
        target_res=f"{a.label}({a.account_id})", status="SUCCESS",
        details={"uid": body.uid, "note": body.note, "platform": a.platform}, request=request
    )
    return {"account": a.public()}


@app.post("/api/accounts/import")
def import_account(body: ImportIn, request: Request) -> Dict[str, Any]:
    u = _require_admin(request)
    cookie_file: Optional[str] = None
    if body.cookie_file:
        try:
            cookie_file = str(_resolve_cookie_file(body.cookie_file))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    from .user_auth import check_account_binding_limit
    from .audit_log import record_audit
    st = store()
    user_accts = [a for a in st.list() if getattr(a, "owner_id", "admin") == u["id"]]
    ok, limit_msg = check_account_binding_limit(u["id"], len(user_accts))
    if not ok:
        record_audit(
            user_id=u["id"], username=u["username"], role=u.get("role", "user"),
            action_group="ACCOUNT", action_name="ACCOUNT_BIND_BLOCKED",
            target_res=body.label, status="BLOCKED", details={"reason": limit_msg}, request=request
        )
        raise HTTPException(status_code=403, detail=limit_msg)
    try:
        a = st.import_current(label=body.label, note=body.note, owner_id=u["id"]) \
            if not cookie_file else \
            st.import_cookie_file(body.label, cookie_file, note=body.note, owner_id=u["id"])
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    _rebind_account_runtime(a.account_id)
    record_audit(
        user_id=u["id"], username=u["username"], role=u.get("role", "user"),
        action_group="ACCOUNT", action_name="ACCOUNT_IMPORT",
        target_res=f"{body.label}({a.account_id})", status="SUCCESS",
        details={"note": body.note}, request=request
    )
    return {"account": a.public()}


@app.patch("/api/accounts/{account_id}")
async def patch_account(account_id: str, body: AccountPatch, request: Request) -> Dict[str, Any]:
    _verify_account_owner(account_id, request)
    try:
        a = store().update(account_id, **body.model_dump(exclude_unset=True))
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if a.enabled:
        _rebind_account_runtime(account_id)
    else:
        await _stop_account_runtime(account_id)
    return {"account": a.public()}


@app.delete("/api/accounts/{account_id}")
async def delete_account(account_id: str, request: Request) -> Dict[str, Any]:
    _verify_account_owner(account_id, request)
    u = _current_user(request)
    from .audit_log import record_audit
    try:
        store().delete(account_id)
        record_audit(
            user_id=u["id"], username=u["username"], role=u.get("role", "user"),
            action_group="ACCOUNT", action_name="ACCOUNT_DELETE",
            target_res=account_id, status="SUCCESS", request=request
        )
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    await _stop_account_runtime(account_id)
    return {"deleted": account_id}


@app.post("/api/accounts/{account_id}/default")
def set_default_account(account_id: str, request: Request) -> Dict[str, Any]:
    try:
        a = _verify_account_owner(account_id, request)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if not a.enabled:
        raise HTTPException(status_code=409, detail="禁用账号不能设为默认")
    u = _current_user(request)
    is_admin = ((u or {}).get("role") == "admin")
    uid = str((u or {}).get("id") or "").strip()
    if is_admin:
        store().set_default(account_id, owner_id=uid or "admin", is_admin=True)
        _rebind_account_runtime(account_id)
        _sync_default_manager()
    else:
        if not uid:
            raise HTTPException(status_code=401, detail="需要登录")
        store().set_default(account_id, owner_id=uid, is_admin=False)
        _rebind_account_runtime(account_id)
    return {"ok": True, "default_id": account_id,
            "account": a.public(is_default=True)}


@app.get("/api/accounts/{account_id}/tasks")
def account_tasks(account_id: str, request: Request) -> Dict[str, Any]:
    a = _verify_account_owner(account_id, request)
    m = get_manager(account_id)
    max_rooms = int(_settings().get("scheduler.max_rooms", 20))
    collector = m.status() if m else {
        "account_id": account_id, "active_rooms": 0,
        "max_rooms": max_rooms, "rooms": []}
    u = _current_user(request)
    is_adm = (u.get("role") == "admin")
    return {
        "account_id": account_id,
        "default": bool(store().is_default(account_id, owner_id=u.get("id"), is_admin=is_adm)),
        "enabled": bool(a.enabled),
        "running": bool(m and m.client),
        "collector": collector,
        "schedule": _schedule_cfg(account_id),
    }


class TaskSyncIn(BaseModel):
    target_account_ids: List[str] = Field(default_factory=list)
    mode: str = "merge"


@app.post("/api/accounts/{account_id}/tasks/sync")
async def account_tasks_sync(account_id: str, body: TaskSyncIn
                             ) -> Dict[str, Any]:
    """把一个账号的在采房间和追更配置同步到其它账号。"""
    if body.mode not in ("merge", "replace"):
        raise HTTPException(status_code=400, detail="mode 必须是 merge 或 replace")
    try:
        src = store().get(account_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if not src.enabled:
        raise HTTPException(status_code=409, detail="源账号已禁用")
    sm = _mgr(account_id)
    rooms = [
        {"room_id": rc.room_id, "lottery_id": rc.lottery_id,
         "anchor_id": rc.anchor_id, "sec_anchor_id": rc.sec_anchor_id}
        for rc in list(sm.rooms.values())
        if not rc.stop_event.is_set()
    ]
    schedule = _schedule_cfg(account_id)
    default_rooms = _default_rooms_ids(account_id)
    targets: List[Dict[str, Any]] = []
    for tid in dict.fromkeys(body.target_account_ids or []):
        item: Dict[str, Any] = {"account_id": tid, "ok": False,
                                "added": 0, "removed": 0}
        tm = None
        snap_rooms: List[Dict[str, Any]] = []
        snap_default: List[str] = []
        snap_schedule: Dict[str, Any] = {}
        added_ids: List[str] = []
        try:
            if tid == account_id:
                raise ValueError("源账号不能作为同步目标")
            ta = store().get(tid)
            if not ta.enabled:
                raise ValueError("目标账号已禁用")
            tm = _mgr(tid)
            snap_rooms = [
                {"room_id": rc.room_id, "lottery_id": rc.lottery_id,
                 "anchor_id": rc.anchor_id, "sec_anchor_id": rc.sec_anchor_id}
                for rc in list(tm.rooms.values())
                if not rc.stop_event.is_set()
            ]
            snap_default = _default_rooms_ids(tid)
            snap_schedule = _schedule_cfg(tid)
            if body.mode == "replace":
                item["removed"] = await tm.stop_all()
            for room in rooms:
                if room["room_id"] in tm.rooms and \
                        not tm.rooms[room["room_id"]].stop_event.is_set():
                    continue
                res = await tm.add_room(
                    room["room_id"], room["lottery_id"],
                    room["anchor_id"], room["sec_anchor_id"])
                if res.get("ok"):
                    item["added"] += 1
                    added_ids.append(room["room_id"])
                else:
                    raise ValueError("房间 %s: %s"
                                     % (room["room_id"], res.get("error")))
            sg = _settings()
            r = await sg.set(_default_rooms_key(tid), default_rooms, by="api")
            if not r.get("ok"):
                raise ValueError("默认房间保存失败: %s" % r.get("error"))
            for field, value in schedule.items():
                r = await sg.set(_schedule_path(tid, field), value, by="api")
                if not r.get("ok"):
                    raise ValueError("追更配置保存失败: %s" % r.get("error"))
            item["ok"] = True
        except Exception as e:                          # noqa: BLE001
            item["error"] = "%s: %s" % (type(e).__name__, e)
            if tm is not None:
                rollback_errors: List[str] = []
                try:
                    if body.mode == "replace":
                        await tm.stop_all()
                    else:
                        for rid in added_ids:
                            await tm.remove_room(rid)
                    for room in snap_rooms:
                        rc = tm.rooms.get(room["room_id"])
                        if rc is not None and not rc.stop_event.is_set():
                            continue
                        res = await tm.add_room(
                            room["room_id"], room["lottery_id"],
                            room["anchor_id"], room["sec_anchor_id"])
                        if not res.get("ok"):
                            rollback_errors.append(
                                "恢复房间 %s 失败: %s"
                                % (room["room_id"], res.get("error")))
                    sg = _settings()
                    r = await sg.set(_default_rooms_key(tid),
                                     snap_default, by="api")
                    if not r.get("ok"):
                        rollback_errors.append("恢复默认房间失败")
                    for field, value in snap_schedule.items():
                        r = await sg.set(_schedule_path(tid, field),
                                         value, by="api")
                        if not r.get("ok"):
                            rollback_errors.append(
                                "恢复追更配置 %s 失败" % field)
                except Exception as re:                 # noqa: BLE001
                    rollback_errors.append("%s: %s"
                                           % (type(re).__name__, re))
                item["rolled_back"] = not rollback_errors
                if rollback_errors:
                    item["rollback_errors"] = rollback_errors
        targets.append(item)
    return {"ok": bool(targets) and all(t["ok"] for t in targets),
            "source_account_id": account_id, "targets": targets,
            "rooms": len(rooms), "default_rooms": default_rooms,
            "schedule": schedule}


@app.get("/api/accounts/fingerprints")
def list_account_fingerprints(request: Request, platform: str = "") -> List[Dict[str, Any]]:
    """各账号的设备指纹绑定一览 (F1)。严格按当前租户与平台过滤，禁止泄露其他租户账号。"""
    st = store()
    u = _current_user(request)
    is_adm = (u.get("role") == "admin")
    uid = str(u.get("id") or "").strip()
    if not is_adm and not uid:
        return []
    plat = str(platform or "").strip().lower()
    plat_arg = plat if (plat and plat != "all") else None
    out: List[Dict[str, Any]] = []
    for a in st.list(owner_id=uid, is_admin=is_adm, platform=plat_arg):
        f = a.fingerprint or {}
        bound = bool(f.get("fp"))
        out.append({
            "account_id": a.account_id,
            "platform": getattr(a, "platform", "douyin") or "douyin",
            "label": a.label,
            "fp": str(f.get("fp") or ""),
            "verify_fp": str(f.get("verify_fp") or ""),
            "kind": str(f.get("kind") or ""),
            "updated_at": f.get("updated_at"),
            "bound": bound,
            "bordered": bound,          # 同期任务字段名别名, 等值
        })
    return out


class FingerprintIn(BaseModel):
    mode: str                        # 'random' | 'custom'
    fp: Optional[str] = None         # custom 必填; random 缺省则自动生成
    verify_fp: Optional[str] = None  # custom 必填; random 缺省取 fp


@app.post("/api/accounts/{account_id}/fingerprint")
async def set_account_fingerprint(account_id: str, b: FingerprintIn,
                                  request: Request) -> Dict[str, Any]:
    """绑定/修改账号设备指纹 (random|custom)。严格校验证账号归属。"""
    _verify_account_owner(account_id, request)
    try:
        a = store().set_fingerprint(account_id, b.mode,
                                    fp=b.fp, verify_fp=b.verify_fp)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    mode = ((a.fingerprint or {}).get("kind") or str(b.mode))
    try:
        await _store().log_event(
            "accounts.fingerprint_set",
            {"by": "fingerprint:%s" % mode,
             "account_id": a.account_id, "label": a.label,
             "kind": mode,
             "fp_len": len(a.fingerprint.get("fp") or ""),
             "verify_fp_len": len(a.fingerprint.get("verify_fp") or "")},
            account_id=a.account_id)
    except Exception:                                       # noqa: BLE001
        pass
    try:
        if a.enabled:
            _rebind_account_runtime(a.account_id)
    except Exception:                                       # noqa: BLE001
        pass
    return {"ok": True, "account_id": a.account_id,
            "fingerprint": dict(a.fingerprint)}


@app.get("/api/accounts/{account_id}/material")
def account_material(account_id: str, request: Request) -> Dict[str, Any]:
    a = _verify_account_owner(account_id, request)
    return {"material": a.material_report()}


@app.post("/api/accounts/{account_id}/proxy_check")
async def account_proxy_check(account_id: str, request: Request) -> Dict[str, Any]:
    """通过该账号的专属网络隔离舱探测实际对外出口 IP，校验代理有效性与防泄露状态。"""
    a = _verify_account_owner(account_id, request)

    proxy_url = a.get_proxy_url() if hasattr(a, "get_proxy_url") else (getattr(a, "proxy_url", None) or None)

    # 1. 获取宿主机真实直接出口 IP 作为对照基准
    host_ip = None
    try:
        raw_client = httpx.AsyncClient(timeout=6.0, trust_env=False)
        async with raw_client:
            res_host = await raw_client.get("https://api.ipify.org?format=json")
            if res_host.status_code == 200:
                host_ip = res_host.json().get("ip")
    except Exception:
        pass

    # 2. 通过该账号全局绑定的 DouyinHttp 穿透代理探测
    from .http import get_http_for_account
    h = get_http_for_account(a)
    t0 = time.time()
    probe_ip = None
    err_msg = None
    try:
        await h.open()
        resp = await h.fetch("https://api.ipify.org?format=json", timeout=10.0)
        t_cost = int((time.time() - t0) * 1000)
        if resp.ok:
            probe_ip = resp.json().get("ip")
        else:
            err_msg = f"HTTP {resp.status}"
    except Exception as e:
        t_cost = int((time.time() - t0) * 1000)
        err_msg = f"{type(e).__name__}: {e}"

    # 3. 研判隔离状态
    if proxy_url:
        if probe_ip and probe_ip != host_ip:
            verdict = "ISOLATED_OK"
            desc = "独立代理生效中，出口 IP 与宿主机已彻底隔离 (零泄漏)"
        elif probe_ip and probe_ip == host_ip:
            verdict = "LEAK_DETECTED"
            desc = "严重告警：探测到的出口 IP 与宿主机真实 IP 一致，代理未生效或发生穿透泄漏！"
        else:
            verdict = "PROXY_FAILED"
            desc = f"代理连接失败: {err_msg}"
    else:
        verdict = "DIRECT_LOCAL"
        desc = "当前账号未配置独立代理，已按预期采用本机直连"

    return {
        "ok": True,
        "account_id": account_id,
        "label": a.label,
        "configured_proxy": proxy_url,
        "has_proxy": bool(proxy_url),
        "egress_ip": probe_ip or host_ip,
        "host_ip": host_ip,
        "latency_ms": t_cost if probe_ip else None,
        "verdict": verdict,
        "description": desc,
        "error": err_msg,
    }


async def fetch_and_save_account_profile(account_id: str) -> Dict[str, Any]:
    """统一多平台抓取并持久化托管账号的个人基本信息（头像、昵称、平台号、简介、粉丝/作品数）。"""
    st = store()
    a = st.get(account_id)
    plat = str(getattr(a, "platform", "douyin") or "douyin").strip().lower() or "douyin"
    if plat == "douyin":
        ac, _c, acct = await _aw(account_id)
        r = await ac.self_profile()
        sc = r.get("status_code")
        prof = r.get("profile") or {}
        ok = bool(r.get("ok")) and sc in (0, None) and isinstance(prof, dict) and bool(prof)
        if ok:
            updated = st.update_profile(acct.account_id, prof, auto_rename_placeholder=True)
            return {
                "ok": True,
                "account_id": acct.account_id,
                "platform": "douyin",
                "profile": (updated.profile if updated else prof),
                "account": (updated.public() if updated else acct.public()),
            }
        return {
            "ok": False,
            "account_id": acct.account_id,
            "platform": "douyin",
            "status_code": sc,
            "error": r.get("status_msg") or r.get("hint") or "未能获取抖音个人资料",
            "profile": acct.profile or {},
        }

    # 小红书优先走 XYS_ + mnsv2 签名协议通道，完整拉取 user/me + user/otherinfo（含个人简介 desc / 粉丝 / 关注 / 获赞）
    if plat == "xiaohongshu":
        try:
            from .platforms.xhs_protocol import get_xhs_protocol_manager
            mgr = get_xhs_protocol_manager()
            owner_id = str(getattr(a, "owner_id", "admin") or "admin")
            sess = await mgr.get_session(
                owner_id=owner_id,
                session_key=f"acct:{a.account_id}",
                cookies=dict(a.cookies or {}),
                proxy_url=a.get_proxy_url() if hasattr(a, "get_proxy_url") else None,
            )
            st_res = await sess.get_status(include_profile=True)
            if st_res.get("logged_in"):
                raw_p = dict(st_res.get("profile") or {}) if isinstance(st_res.get("profile"), dict) else {}
                if not raw_p and isinstance(st_res.get("user"), dict):
                    raw_p = dict(st_res["user"])
                if raw_p:
                    updated = st.update_profile(a.account_id, raw_p, auto_rename_placeholder=True)
                    return {
                        "ok": True,
                        "account_id": a.account_id,
                        "platform": "xiaohongshu",
                        "profile": (updated.profile if updated else raw_p),
                        "account": (updated.public() if updated else a.public()),
                    }
        except Exception:                                   # noqa: BLE001
            pass

    # 非抖音平台（及小红书协议通道不可用时的轻量兜底）：通过平台适配器 check_account 拉取昵称/头像/简介/UID/粉丝等基本信息
    from .platforms import get_platform_registry
    reg = get_platform_registry()
    adapter = reg.get(plat) if reg.has(plat) else None
    if adapter is None or adapter.spec.status == "planned":
        return {
            "ok": False,
            "account_id": a.account_id,
            "platform": plat,
            "error": "该平台暂未启用在线资料抓取",
            "profile": a.profile or {},
        }
    client = adapter.build_client(a)
    check_fn = getattr(client, "check_account", None)
    if not callable(check_fn):
        return {
            "ok": False,
            "account_id": a.account_id,
            "platform": plat,
            "error": "该平台客户端未提供资料查询接口",
            "profile": a.profile or {},
        }
    res = await asyncio.to_thread(check_fn)
    if isinstance(res, dict) and (res.get("logged_in") or res.get("ok")):
        raw_p = dict(res.get("profile") or {}) if isinstance(res.get("profile"), dict) else {}
        for k in ("nickname", "uname", "username", "avatar", "avatar_url", "face", "images", "uid", "mid", "user_id", "red_id", "desc", "sign", "signature", "fans", "follower_count", "follows", "following_count", "vip_label"):
            if k not in raw_p and res.get(k) is not None and res.get(k) != "":
                raw_p[k] = res.get(k)
        updated = st.update_profile(a.account_id, raw_p, auto_rename_placeholder=True) if raw_p else a
        return {
            "ok": True,
            "account_id": a.account_id,
            "platform": plat,
            "profile": (updated.profile if updated else {}),
            "account": (updated.public() if updated else a.public()),
        }
    return {
        "ok": False,
        "account_id": a.account_id,
        "platform": plat,
        "error": (res.get("message") or res.get("error") or "登录态无效或已过期") if isinstance(res, dict) else "抓取失败",
        "profile": a.profile or {},
    }


@app.post("/api/accounts/{account_id}/refresh_profile")
async def account_refresh_profile(account_id: str, request: Request) -> Dict[str, Any]:
    """手动/自动刷新指定托管账号的平台个人基本信息并持久化。"""
    _verify_account_owner(account_id, request)
    try:
        return await fetch_and_save_account_profile(account_id)
    except Exception as e:                                   # noqa: BLE001
        return {
            "ok": False,
            "account_id": account_id,
            "error": f"{type(e).__name__}: {str(e)[:160]}",
        }


@app.get("/api/accounts/{account_id}/login_check")
async def account_login_check(account_id: str) -> Dict[str, Any]:
    """实测该账号的**网页登录态**，并在有效时同步落库个人基本信息（头像/昵称/抖音号/粉丝数）。

    返回值: ``{ok, status_code, degraded, hint, uid, nickname, profile, account}``。
    """
    ac, _c, a = await _aw(account_id)
    try:
        r = await ac.self_profile()
    except Exception as e:                                   # noqa: BLE001
        return {"account_id": a.account_id, "ok": False, "status_code": None,
                "degraded": True, "uid": "", "nickname": "",
                "error": "%s: %s" % (type(e).__name__, str(e)[:120]),
                "hint": "登录态探测请求失败，请检查网络/代理后重试"}
    sc = r.get("status_code")
    prof = r.get("profile") or {}
    ok = bool(r.get("ok")) and sc in (0, None)
    updated_acct = None
    if ok and isinstance(prof, dict) and prof:
        try:
            updated_acct = store().update_profile(a.account_id, prof, auto_rename_placeholder=True)
        except Exception:                                   # noqa: BLE001
            updated_acct = None
    hint = ""
    if not ok:
        hint = ("账号网页登录态已失效 (status_code=%s)。请到「账号」页重新扫码登录; "
                "小黄车/关注列表/私信/我的内容等依赖登录的能力都会失败。"
                % sc)
    return {"account_id": a.account_id, "ok": ok, "status_code": sc,
            "degraded": bool(r.get("degraded")) or not ok,
            "uid": str(prof.get("uid") or ""),
            "nickname": str(prof.get("nickname") or ""),
            "profile": (updated_acct.profile if updated_acct else prof),
            "account": (updated_acct.public() if updated_acct else a.public()),
            "status_msg": r.get("status_msg") or "",
            "hint": hint}


@app.post("/api/accounts/{account_id}/im_check")
async def account_im_check(account_id: str, request: Request) -> Dict[str, Any]:
    """用一次只读 get_list 验证该账号是否能被 IM HTTP 接受。

    用于 PC 扫码/导入 Cookie 后自检，不发送任何消息。
    """
    _verify_account_owner(account_id, request)
    try:
        aid, client = _im_clients(account_id)
        async with client:
            r = await client.conversations(limit=1)
        return {"ok": True, "account_id": aid,
                "count": int(r.get("count") or 0),
                "hint": "IM HTTP 会话可用"}
    except Exception as e:                                  # noqa: BLE001
        msg = "%s: %s" % (type(e).__name__, e)
        return {"ok": False, "account_id": account_id, "error": msg,
                "hint": ("IM HTTP 仍拒绝该会话。Web 扫码会话通常不可用；"
                         "请用 PC 会话扫码或导入 PC 客户端 Cookie。")}


def _im_last_sync(account_id: str) -> Dict[str, Any]:
    """该账号最近一次**成功** IM 同步 (im.sync 事件只在成功路径写)。"""
    row = _store().query_one(
        "SELECT ts, payload FROM event_log WHERE topic='im.sync'"
        " AND account_id=? ORDER BY ts DESC LIMIT 1", (account_id,))
    if not row:
        return {"ts": None, "conversations": None, "messages": None}
    try:
        p = json.loads(row.get("payload") or "{}")
    except Exception:                                       # noqa: BLE001
        p = {}
    return {"ts": row.get("ts"),
            "conversations": p.get("conversations"),
            "messages": p.get("messages")}


@app.post("/api/accounts/{account_id}/im_session_diag")
async def account_im_session_diag(account_id: str, request: Request) -> Dict[str, Any]:
    """IM 会话诊断: beat + get_list 各 1 次只读探测, 归一成确定结论。"""
    from .pc_session import classify_session_probes, probe_im, probe_passport
    acct = _verify_account_owner(account_id, request)
    u = _current_user(request)
    is_adm = (u.get("role") == "admin")
    uid_owner = str(u.get("id") or "")
    cookies, uid = _im_account_cookies(acct)
    sm = acct.sign_material or {}
    sm_direct = str(sm.get("im_sessionid") or "")
    web_sid = str((acct.cookies or {}).get("sessionid") or "")
    source = "im_sessionid" if sm_direct else (
        "web_cookies" if web_sid else "none")
    sid_all = str(cookies.get("sessionid") or "")
    if not sid_all:
        return {"account_id": acct.account_id, "uid": uid, "ok": False,
                "source": source, "no_session_cookie": True,
                "verdict": classify_session_probes(None, None)["verdict"],
                "hint": ("该账号既没有 IM 专用会话也没有网页 sessionid;"
                         "先完成登录再诊断")}
    hb = await probe_passport(cookies)
    im = await probe_im(cookies, uid)
    scan = classify_session_probes(im, hb)
    same_uid = sorted({a.account_id for a in store().list(owner_id=uid_owner, is_admin=is_adm)
                       if str(a.sign_material.get("uid") or "") == uid
                       and a.account_id != acct.account_id})
    out: Dict[str, Any] = {
        "ok": bool(scan["verdict"] == "im_ok"),
        "account_id": acct.account_id, "label": acct.label,
        "uid": uid, "source": source,
        "sid_len": len(sid_all),
        "heartbeat": hb, "im_probe": {
            "ok": bool(im.get("ok")), "code": im.get("code"),
            "count": int(im.get("count") or 0),
            "sample_convs": list(im.get("sample_convs") or []),
            "error": str(im.get("error") or "")},
        "verdict": scan["verdict"],
        "reason_code": scan["reason_code"], "hint": scan["hint"],
        "last_sync": _im_last_sync(acct.account_id),
        "same_uid_accounts": same_uid,
    }
    try:
        await _store().log_event(
            "accounts.im_session_diag",
            {"account_id": acct.account_id, "source": source,
             "verdict": scan["verdict"],
             "im_code": scan["im_code"],
             "heartbeat_code": scan["heartbeat_code"],
             "sid_len": len(sid_all), "same_uid_accounts": same_uid},
            account_id=acct.account_id)
    except Exception:                                       # noqa: BLE001
        pass
    return out


@app.post("/api/accounts/{account_id}/im_session_clear")
async def account_im_session_clear(account_id: str, request: Request) -> Dict[str, Any]:
    """清掉 IM 专用 sessionid (网页 cookies 保持不动), 回退默认通道。"""
    acct = _verify_account_owner(account_id, request)
    had = bool(str((acct.sign_material or {}).get("im_sessionid") or ""))
    if had:
        store().clear_im_session(account_id)
        try:
            await _store().log_event(
                "accounts.im_session_clear",
                {"account_id": account_id, "label": acct.label,
                 "by": "api"},
                account_id=account_id)
        except Exception:                                   # noqa: BLE001
            pass
    return {"ok": True, "account_id": account_id, "cleared": had,
            "hint": ("已清除 IM 专用会话, 之后 IM 走账号网页 cookies"
                     "(网页 cookies 未改动)" if had else
                     "该账号本来就没有 IM 专用会话, 无需清除")}


class ImSessionImportIn(BaseModel):
    content: str = ""
    dry_run: Annotated[bool, BeforeValidator(
        bool_parser("dry_run", True))] = False
    create_if_missing: Annotated[bool, BeforeValidator(
        bool_parser("create_if_missing", False))] = False
    label: str = ""


async def _im_session_import_core(content: str, *, account_id: str = "",
                                  create: bool = False, label: str = "",
                                  dry_run: bool = False,
                                  owner_id: str = "admin",
                                  is_admin: Optional[bool] = None) -> Dict[str, Any]:
    """导入一条仍存活的登录态到「现号或新号」的共同实现 (W4b 收束)。

    与账号库为空/省略账号时的语义: ``create=True`` (或账号库全空且未显式
    指定已存在账号) 则**导入即建号**, uid 取自 IM 探测响应本身
    (会话列表会话 ID 的 self uid —— 由服务端数据反推, 无需猜测);
    ``account_id`` 指向已存在账号时则导入到现号, 并做归属核对。
    校验不过不改任何存储; 管理员导入期间 im.mode 压成 draft, 同步后还原。
    """
    eff_owner = str(owner_id or "").strip()
    eff_is_admin = (eff_owner == "admin") if is_admin is None else bool(is_admin)
    if not eff_is_admin and not eff_owner:
        raise HTTPException(status_code=401, detail="需要登录")
    from .pc_session import parse_cookie_text, probe_im, probe_passport, \
        uid_from_cookies
    cookies = parse_cookie_text(content)
    sid = str(cookies.get("sessionid") or "").strip()
    base: Dict[str, Any] = {"cookie_count": len(cookies), "sid_len": len(sid)}
    if not str(content or "").strip():
        return dict(base, ok=False, code="empty_content",
                    hint=("把仍在有效期内的登录态粘贴进来: 整段 Cookie 头、"
                          "k=v; 串、多行 k=v 或 JSON 均可"))
    if not sid:
        return dict(base, ok=False, code="no_sessionid",
                    hint=("解析到 %d 个非空 cookie，但没有 sessionid —— "
                          "这份内容无法直连 imapi；请粘贴包含 sessionid 的"
                          "登录态" % len(cookies)))
    cookie_uid = uid_from_cookies(cookies)
    im = await probe_im({"sessionid": sid}, cookie_uid)
    hb = await probe_passport({"sessionid": sid})
    convs = [str(x) for x in (im.get("sample_convs") or [])]
    probe_uid = cookie_uid or str(im.get("self_uid") or "")
    out = dict(base, heartbeat=hb,
               im_probe={"ok": bool(im.get("ok")), "count": int(im.get("count") or 0),
                         "code": im.get("code")})
    if not im.get("ok"):
        return dict(out, ok=False,
                    code=str(im.get("code") or "im_upstream_error"),
                    detail=str(im.get("error") or ""),
                    hint="IM 接口拒绝该 sessionid（会话可能已失效）；未写入任何数据")
    pairs = [c for c in convs if c.startswith("0:1:")]
    st = store()
    existing: Optional[Any] = None
    if account_id and account_id != "new":
        try:
            existing = st.get(account_id)
        except KeyError:
            existing = None
        if existing is not None and not eff_is_admin:
            if str(getattr(existing, "owner_id", "admin") or "admin").strip() != eff_owner:
                raise HTTPException(status_code=403, detail="无权操作其他租户的账号")
    target_uid = ""
    if existing is not None:
        target_uid = str(existing.sign_material.get("uid") or "")
        # 归属核对: 已知账号 uid 与探测 self uid 不一致 → 是别人的会话
        if target_uid and probe_uid and target_uid != probe_uid:
            return dict(out, ok=False, code="session_owner_mismatch",
                        account_id=existing.account_id,
                        account_uid_len=len(target_uid), probe_uid_len=len(probe_uid),
                        hint=("IM 会话归属是 uid %s..%s, 与当前账号 (%s..%s) "
                              "不符 —— 这可能是其他账号的会话; 未写入") % (
                            probe_uid[:3], probe_uid[-4:] if len(probe_uid) > 7 else "",
                            target_uid[:3], target_uid[-4:] if len(target_uid) > 7 else ""))
        if not probe_uid and pairs and not any(target_uid in p.split(":") for p in pairs):
            return dict(out, ok=False, code="session_owner_mismatch",
                        account_id=existing.account_id,
                        hint="会话列表里找不到本账号 uid —— 粘贴的可能是其他账号的会话；未写入")
    else:
        # 建号路径: probe_uid 就是本服务端认定的会话主人; 空会话 newborn
        # 账号拿不到会话 ID, 降级用 cookie 里的显式 uid 字段。
        if not probe_uid:
            probe_uid = str(uid_from_cookies(cookies) or "")
        if not probe_uid:
            return dict(out, ok=False, code="no_self_uid",
                        hint=("IM 探测成功但没有会话可反推会话主人 uid"
                              "(新号空会话?), cookies 里也没有显式 uid; "
                              "建号需要 uid; 未写入"))
        # HIGH-03: 仅在当前租户自己的账号列表中匹配现号，绝不跨租户匹配或覆写他人账号
        for a0 in st.list(owner_id=eff_owner, is_admin=eff_is_admin):
            if str(a0.sign_material.get("uid") or "") == probe_uid:
                existing = a0
                break
        if existing is None and not create:
            return dict(out, ok=False, code="account_missing",
                        account_id=account_id or "",
                        hint=("账号库中没有 uid 与该会话一致的账号, 且未允许"
                              "建号 (create=false); 未写入数据"))
    out["ok"] = True
    if dry_run:
        out.update({"dry_run": True,
                    "account_action": "create" if existing is None else "import",
                    "probe_uid_len": len(probe_uid),
                    "hint": "校验通过（dry_run 未写盘）。确认无误后再次调用（dry_run=false）导入"})
        return out
    created = existing is None
    try:
        if created:
            existing = st.add(label or ("IM 导入-" + probe_uid), dict(cookies),
                              note="im_session_import 手动导入（IM-only 会话）",
                              uid=probe_uid, owner_id=eff_owner or "admin")
            target_uid = probe_uid
        a = st.set_im_session(existing.account_id, sid, uid=target_uid or probe_uid,
                              source="manual_paste")
        out["account_id"] = a.account_id
        out["account_action"] = "create" if created else "import"
    except Exception as e:                                  # noqa: BLE001
        return dict(out, ok=False, code="store_write_failed",
                    error="%s: %s" % (type(e).__name__, e),
                    hint="写入账号库失败; 导入中止")
    try:
        await _store().log_event(
            "accounts.im_session_import",
            {"by": "manual_paste", "account_id": existing.account_id,
             "label": existing.label, "created": created,
             "sid_len": len(sid), "cookie_count": len(cookies),
             "conv_count": int(im.get("count") or 0),
             "heartbeat_code": hb.get("code")},
            account_id=existing.account_id)
    except Exception:                                       # noqa: BLE001
        pass
    _s = _settings()
    old_mode = _s.get("im.mode")
    # HIGH-03: 仅管理员导入时允许临时切换全局 im.mode，严禁普通租户篡改全站全局设置
    draft_tmp = bool(eff_is_admin and old_mode != "draft")
    if draft_tmp:
        await _s.set("im.mode", "draft", by="im_session_import")
    try:
        out["sync"] = await im_sync(IMSyncIn(  # noqa: F821 (routes.im 回填)
            account_id=existing.account_id, conversations=40, messages=50,
            persist=True))
    except Exception as e:                                  # noqa: BLE001
        out["sync"] = {"error": "%s: %s" % (type(e).__name__, e)}
    finally:
        if draft_tmp:
            # ⚠ 还原原值依赖 settings._INTERNAL_BY 里的 "im_session_import"
            # 豁免 —— auto_full 命中危险方向表, 走普通 by 会被确认闸拦下,
            # 导入后自动回复就被静默压死在 draft (2026-11-06 实测回归)。
            await _s.set("im.mode", old_mode, by="im_session_import")
    out["probe_uid_len"] = len(probe_uid)
    out["hint"] = ("已%s (uid=%s..%s)%s" % (
        "新建账号并导入" if created else "导入到现号",
        probe_uid[:3], probe_uid[-4:] if len(probe_uid) > 7 else "",
        "；IM 专用会话已写入, 网页 cookies 未改动"
        if not created else "；新号网页 cookies = 粘贴内容"))
    return out


@app.post("/api/accounts/{account_id}/im_session_import")
async def account_im_session_import(
        account_id: str, b: ImSessionImportIn, request: Request) -> Dict[str, Any]:
    u = _current_user(request)
    uid = str((u or {}).get("id") or "").strip()
    is_admin = ((u or {}).get("role") == "admin")
    if not is_admin and (not uid or (u or {}).get("role") == "anonymous"):
        raise HTTPException(status_code=401, detail="需要登录")
    if account_id and account_id != "new":
        # 若账号已存在，严格校验归属；不存在且允许 create_if_missing 才建新号
        try:
            store().get(account_id)
        except KeyError:
            pass
        else:
            _verify_account_owner(account_id, request)
    try:
        return await _im_session_import_core(
            b.content, account_id="new" if account_id == "new" else account_id,
            create=_as_bool_or_400(b.create_if_missing, "create_if_missing",
                                   False) or account_id == "new",
            label=b.label or "",
            dry_run=_as_bool_or_400(b.dry_run, "dry_run", True),
            owner_id=(uid or "admin"),
            is_admin=is_admin)
    except HTTPException:
        raise


@app.post("/api/accounts/{account_id}/reveal")
async def reveal_account(account_id: str, b: AccountRevealIn,
                         request: Request) -> Dict[str, Any]:
    """从加密存储解密返回账号凭据 (cookies / 签名物料)。

    accounts.json 已为密文存储, 本端点是获取明文凭据的唯一 API 通道,
    每次调用写审计事件 (不落凭据明文)。

    租户隔离: 只有管理员或账号归属者可以解密该账号的凭据 —— 否则
    任意登录租户都能取走他人抖音会话 cookie。
    """
    a = _verify_account_owner(account_id, request)
    try:
        await _store().log_event("accounts.cookies_revealed",
                                 {"account_id": a.account_id,
                                  "label": a.label,
                                  "reason": (b.reason or "")[:200]})
    except Exception:
        pass
    return {"account_id": a.account_id, "label": a.label,
            "cookies": dict(a.cookies),
            "sign_material": dict(a.sign_material)}


# ---------------- decisive probe ----------------

@app.post("/api/probe/live")
def probe_live(body: ProbeIn) -> Dict[str, Any]:
    """用真实 room_id 探测 webcast 端点族。只读, 不做写操作。"""
    if not body.room_id.strip():
        raise HTTPException(status_code=400, detail="room_id 不能为空")
    eff_aid = _account_or_409(body.account_id).account_id if body.account_id else None
    try:
        results = livemod.probe_targets(
            body.room_id.strip(), account_id=eff_aid,
            only=body.only, include_alt_host=body.include_alt_host)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail="%s: %s" % (type(e).__name__, e))
    return {"room_id": body.room_id, "results": results,
            "summary": livemod.summarize(results)}


# ---------------- 已通功能 ----------------

_SHORT_URL_FAIL_HINT = ("请粘贴含 /video|note|slides/ 的作品分享链接，"
                        "或直接粘贴纯数字 aweme_id")


def _expand_short_url(url: str) -> Tuple[str, str]:
    """统一层注入的短链展开器: 只对短链域外呼一次。

    短链展开器默认 timeout=5 s / hops=5, 即单次跳转上界 5 s;
    展开失败/超时不抛裸异常, 由 ``resolve_one`` 映射成 short_url_unresolved。
    """

    from protocol.douyin_client_v5 import resolve_short_url
    final, html = resolve_short_url(url)
    return final or "", html or ""


def _resolve_share_match(raw: str) -> Any:
    """作品识别 (entry=aweme): 纯数字直通 / ?vid= 与 modal_id 同级 / 短链域才展开。"""
    if not raw or not str(raw).strip():
        return None
    return _match_target(raw, "aweme", expand=_expand_short_url)


def _share_fail_cl(match: Any, detail: str = "") -> Dict[str, Any]:
    """短链/主页链接未解析出作品 id -> 结构化归类 (reason_code + hint)。"""
    rc = str(getattr(match, "reason_code", "") or "") or "short_url_unresolved"
    hint = _SHORT_URL_FAIL_HINT
    if str(getattr(match, "reason", "") or "") == "short_redirect":
        hint = "短链已展开但未含作品 id；" + hint
    return {"reason_code": rc, "status_code": None,
            "status_msg": "分享链接展开后不是作品页",
            "hint": "%s (%s)" % (hint, str(detail)[:60])}


def _match_hints(match: Any) -> List[str]:
    """识别诊断 -> 建议列表 (失败项回显; 与统一层 reason_code 同源)。"""
    hints: List[str] = []
    rc = str(getattr(match, "reason_code", "") or "")
    if rc:
        try:
            h = awamod.reason_hint(rc)
        except Exception:                                 # noqa: BLE001
            h = ""
        if h:
            hints.append(str(h))
    if str(getattr(match, "kind", "") or "") == "short_url" \
            or rc == "short_url_unresolved":
        hints.append(_SHORT_URL_FAIL_HINT)
    else:
        hints.append("请粘贴作品链接、分享文案或纯数字 aweme_id")
    return list(dict.fromkeys(hints))


_EXPIRED_PARAM_RE = re.compile(
    r"(?:^|[?&#])(?:expire|expires|x-expires|x-expire)=(\d+)", re.I)
_PLAY_FORBIDDEN_HINTS = ("403", "forbidden", "风控", "risk", "captcha",
                         "slider", "verify", "blocked", "访问频繁", "访问过于频繁")


def _is_expired_url(url: str, now: float) -> bool:
    """URL 是否带 ``expire=`` 类过期参数且时间戳已过 (毫秒自动折算)。"""
    match = _EXPIRED_PARAM_RE.search(str(url or ""))
    if not match:
        return False
    try:
        ts = float(match.group(1))
    except (TypeError, ValueError):
        return False
    if ts > 1e12:                                 # 毫秒时间戳
        ts /= 1000.0
    return ts < now


def _forbidden_signals(aweme: Any, error: str = "") -> List[str]:
    """收集上游 403 / 风控关键词来源 (只看状态字段, 不扫整棵 aweme)。"""
    out = [str(error or "")]
    if isinstance(aweme, dict):
        for key in ("status_code", "status_msg", "filter_reason",
                    "reason_code", "error", "detail", "hint"):
            value = aweme.get(key)
            if value is not None:
                out.append(str(value))
    return [x.lower() for x in out if x]


def _play_error_reason(candidates: Any, aweme: Any = None, error: str = "",
                       now: Optional[float] = None) -> str:
    """推断播放失败原因: ``expired|forbidden|empty|unknown``。

    上游显式 403 / 风控关键词优先 (即使没拿到候选也能定位根因); 否则
    无候选记 ``empty``; 候选 URL 全带已过期的 ``expire=`` 记 ``expired``;
    其余 ``unknown``。
    """
    signal = " ".join(_forbidden_signals(aweme, error))
    if any(hint in signal for hint in _PLAY_FORBIDDEN_HINTS):
        return "forbidden"
    items = [c for c in (candidates or []) if isinstance(c, dict)]
    urls = [str(c.get("url") or "") for c in items]
    if not urls:
        return "empty"
    ts = time.time() if now is None else now
    if all(_is_expired_url(u, ts) for u in urls):
        return "expired"
    return "unknown"


def _resolve_share_id(raw: str) -> Optional[str]:
    """把分享链接展开成 15-22 位作品 id; 失败返回 None (调用方走旧路径)。

    识别口径统一走 ``target_resolve.resolve_one(entry="aweme")``:
    ``?vid=`` 与 ``modal_id/aweme_id`` 同级, 短链只在短链域展开 (≤5 s),
    绝不用 "整串任意 15-22 位数字" 兜底 —— 用户主页分享链里的 uid 也是
    19 位, 宽匹配会把作者 id 当作品 id 送进 detail 链 (误判短链可解析)。
    """
    m = _resolve_share_match(raw)
    aid = str(getattr(m, "aweme_id", "") or "")
    return aid or None



@app.get("/api/guest/status")
def guest_status(request: Request = None) -> Dict[str, Any]:
    """Return visitor guest status and remaining quota evaluated over IP+UA+Device Fingerprint."""
    u = _current_user(request) if request else None
    if u and u.get("id"):
        return {
            "is_guest": False,
            "username": u.get("username"),
            "role": u.get("role"),
            "unlimited": (u.get("role") == "admin" or u.get("quota_daily_limit") == -1),
            "quota_limit": u.get("quota_daily_limit", 20),
            "quota_used": u.get("quota_daily_used", 0)
        }
    from .guest_quota import get_guest_quota
    info = get_guest_quota(request)
    return info

@app.get("/api/video/detail")
def video_detail(aweme_id: str = "", short_url: str = "",
                 account_id: Optional[str] = None,
                 request: Request = None) -> Dict[str, Any]:
    if not aweme_id and not short_url:
        raise HTTPException(status_code=400, detail="需提供 aweme_id 或 short_url")
    u = _current_user(request)
    is_guest = not (u and u.get("id"))
    from .audit_log import record_audit

    if is_guest:
        from .guest_quota import get_client_ip, consume_guest_quota
        client_ip = get_client_ip(request)
        ok, quota_msg, rem_quota = consume_guest_quota(request, 1)
        if not ok:
            record_audit(
                user_id="guest", username=f"guest_{client_ip}", role="guest",
                action_group="PARSE", action_name="VIDEO_PARSE_BLOCKED",
                target_res=str(aweme_id or short_url)[:60], status="BLOCKED",
                details={"reason": quota_msg, "ip": client_ip}, request=request
            )
            raise HTTPException(status_code=429, detail=quota_msg)
    else:
        from .user_auth import consume_user_quota
        ok, quota_msg, rem_quota = consume_user_quota(u["id"], 1)
        if not ok:
            record_audit(
                user_id=u["id"], username=u["username"], role=u.get("role", "user"),
                action_group="PARSE", action_name="VIDEO_PARSE_BLOCKED",
                target_res=str(aweme_id or short_url)[:60], status="BLOCKED",
                details={"reason": quota_msg}, request=request
            )
            raise HTTPException(status_code=429, detail=quota_msg)

    _t_parse_start = time.time()
    used_system_probe = False
    try:
        if is_guest:
            if account_id:
                raise HTTPException(status_code=403, detail="未登录状态下禁止指定托管账号")
            from .accounts import store as _acc_store, AccountClient
            st = _acc_store()
            a = st.default(owner_id="admin", is_admin=False) or next(
                (acc for acc in st.list() if getattr(acc, "owner_id", "admin") == "admin" and acc.enabled),
                None,
            )
            if a is None:
                raise RuntimeError("系统解析探针初始化中，请稍后再试")
            used_system_probe = True
            c = AccountClient.build(a)
        else:
            try:
                c, a = client_for(account_id)
            except PermissionError as e:
                raise HTTPException(status_code=403, detail=str(e))
            except RuntimeError:
                if account_id:
                    raise
                from .accounts import store as _acc_store, AccountClient
                st = _acc_store()
                a = next(
                    (acc for acc in st.list() if getattr(acc, "owner_id", "admin") == "admin" and acc.enabled),
                    None,
                )
                if a is None:
                    raise RuntimeError("系统解析探针初始化中，请稍后再试")
                used_system_probe = True
                c = AccountClient.build(a)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    # 短链先展开成数字 id 再进 detail: 上游失败时 _require_aweme 的兜底链
    # 才能用正确 aweme_id 取证归类 (登录失效/过滤/滑块), 而不是
    # 把"短链没解析出 id"误判成根因。
    # 识别口径与统一层一致: ?vid= 与 modal_id/aweme_id 同级, 先本地识别
    # (0 外呼), 短链域才交给 _resolve_share_id 展开 (≤5 s)。
    share_match = None
    share_aid = ""
    if short_url and not (aweme_id and aweme_id.strip().isdigit()):
        share_match = _match_target(short_url, "aweme")
        share_aid = str(getattr(share_match, "aweme_id", "") or "")
        if not share_aid:
            share_aid = _resolve_share_id(short_url) or ""
    try:
        if aweme_id and aweme_id.strip().isdigit():
            aw = c.detail(aweme_id)
        elif share_aid:
            aw = c.detail(share_aid)
        elif short_url:
            try:
                aw = c.detail_by_short_url(short_url)
            except ValueError as ve:
                # 分享链接展开后不是作品页 (作者主页 / 干净空白):
                # 统一成 reason_code 结构化 502, 不裸抛 ValueError; 与
                # _classify_detail_fail 的 short_url_unresolved 同样落审计。
                cl = _share_fail_cl(share_match, ve)
                _detail_audit_log({
                    "aweme_id": str(short_url)[:40],
                    "reason_code": cl["reason_code"],
                    "status_code": None, "status_msg": cl["status_msg"],
                    "filter_reason": None, "hops": [],
                    "via": "short_url_route"}, account_id=a.account_id)
                raise HTTPException(status_code=502,
                                    detail=_detail_fail_text(cl))
        else:
            aw = c.detail(aweme_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail="%s: %s" % (type(e).__name__, e))
    aw = _require_aweme(c, aw, str(aweme_id or share_aid or ""),
                        account_id=a.account_id)
    slim = _slim_aweme(aw)
    # P1-05 只增字段: 播放候选已在 slim 内 (order0 == play_url), 这里补失败
    # 原因与识别诊断, 旧字段一个不少。
    slim["play_error_reason"] = _play_error_reason(
        slim.get("play_candidates") or [], aw)
    slim["resolve"] = _resolve_diag(
        str(aweme_id or short_url or share_aid or ""), aw, entry="aweme")
    if not is_guest:
        try:
            _store().library_upsert_sync(
                "image_text" if slim.get("has_images") else "video",
                str(slim.get("aweme_id") or aweme_id or share_aid),
                str(slim.get("desc") or ""), slim, "parse")
        except Exception:
            pass
    record_audit(
        user_id=u["id"] if not is_guest else "guest",
        username=u["username"] if not is_guest else f"guest_{client_ip}",
        role=u.get("role", "user") if not is_guest else "guest",
        action_group="PARSE", action_name="VIDEO_PARSE",
        target_res=str(aweme_id or short_url or share_aid or "")[:60], status="SUCCESS",
        cost_quota=1, duration_ms=int((time.time() - _t_parse_start) * 1000),
        details={"aweme_id": str(slim.get("aweme_id") or "")},
        request=request
    )
    res_dict = {"account": "" if used_system_probe else (a.account_id if a else ""), "aweme": slim}
    if is_guest:
        res_dict["_guest"] = {
            "is_guest": True,
            "ip": client_ip,
            "remaining": rem_quota,
            "limit": 30
        }
    return res_dict


class BatchParseIn(BaseModel):
    items: List[str] = []
    account_id: Optional[str] = None
    limit: int = 20


@app.post("/api/video/batch_parse")
def video_batch_parse(b: BatchParseIn) -> Dict[str, Any]:
    """批量解析：每行一个分享文案 / 链接 / aweme_id，逐条串行（带间隔）。"""
    _require_feature("batch_scrape")
    items = [str(x).strip() for x in (b.items or []) if str(x).strip()]
    if not items:
        raise HTTPException(status_code=400, detail="items 不能为空")
    items = items[:max(1, min(int(b.limit or 20), 30))]
    try:
        c, a = client_for(b.account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    results: List[Dict[str, Any]] = []
    for raw in items:
        aw = None
        err = None
        aid = ""
        match = _resolve_share_match(raw)
        aid = str(getattr(match, "aweme_id", "") or "")
        try:
            if aid:
                # 与 video_detail 同口径: 先本地识别 (?vid=/modal_id/纯数字),
                # 短链域才由统一层展开, 展开结果仍是数字 id 直进 detail。
                aw = c.detail(aid)
            elif str(getattr(match, "kind", "") or "") == "short_url" \
                    or raw.startswith("http"):
                aw = c.detail_by_short_url(raw)
                if isinstance(aw, dict):
                    aid = str(aw.get("aweme_id") or "")
                else:
                    aid = raw[:40]
            else:
                err = "无法识别作品 ID"
        except Exception as e:                              # noqa: BLE001
            if isinstance(e, ValueError) \
                    and str(getattr(match, "kind", "") or "") == "short_url":
                # 与 video_detail 同口径: 短链形态异常 -> 结构化文案, 不裸抛。
                err = _detail_fail_text(_share_fail_cl(match, str(e)), "批量解析")
            else:
                err = "%s: %s" % (type(e).__name__, e)
        if isinstance(aw, dict) and aw:
            slim = _slim_aweme(aw)
            # P1-06 批量响应控体: 候选只保留前 3 条 (play_url 仍取 order0)。
            cands = slim.get("play_candidates") or []
            slim["play_candidates"] = cands[:3]
            try:
                _store().library_upsert_sync(
                    "image_text" if slim.get("has_images") else "video",
                    str(slim.get("aweme_id") or ""),
                    str(slim.get("desc") or ""), slim, "batch_parse")
            except Exception:
                pass
            results.append({"input": raw, "ok": True, "aweme": slim,
                            "reason_code": None, "hints": [],
                            **_match_brief(match)})
        elif err:
            results.append({"input": raw, "ok": False, "error": err,
                            "reason_code": str(getattr(match, "reason_code", "")
                                               or "unrecognized_input"),
                            "hints": _match_hints(match)})
        else:
            cl = _classify_detail_fail(c, str(aid or raw[:40]), aw,
                                       account_id=a.account_id)
            results.append({"input": raw, "ok": False,
                            "error": _detail_fail_text(cl, "批量解析"),
                            "reason_code": cl.get("reason_code"),
                            "status_code": cl.get("status_code"),
                            "hints":
                            [str(cl.get("hint") or "").strip()
                             or "请确认作品是否已删除/私密/地区限制，"
                                "或更换账号重试"]})
        time.sleep(0.8)
    return {"count": len(results),
            "ok": sum(1 for x in results if x["ok"]),
            "failed": sum(1 for x in results if not x["ok"]),
            "results": results}


def _detail_audit_log(payload: Dict[str, Any], account_id: str = "",
                      topic: str = "parse.detail.fail") -> None:
    """同步 def 路由的解析失败审计 (直写 event_log, 与 library_upsert_sync 同锁)。"""
    try:
        st = _store()
        with st._lock:
            cur = st._conn.cursor()
            cur.execute(
                "INSERT INTO event_log(ts,topic,room_id,payload,source,account_id)"
                " VALUES(?,?,?,?,?,?)",
                (time.time(), topic, None,
                 json.dumps(payload, ensure_ascii=False,
                            default=str)[:8000], "parse",
                 str(account_id or "")))
            st._conn.commit()
            cur.close()
    except Exception:                                       # noqa: BLE001
        pass


def _classify_detail_fail(c: Any, aweme_id: str, aw: Any = None,
                          account_id: str = "",
                          audit: bool = True) -> Dict[str, Any]:
    """解析失败的统一归类: 兜底链取证 + parse.detail.fail 审计。

    返回 {"reason_code", "status_code", "status_msg", "hops", "hint", …}。
    上游残留的失败壳 (ok=False / status_code≠0) 优先采信原证据, 不再重复打链。
    """
    cl: Dict[str, Any] = {}
    if isinstance(aw, dict) and (aw.get("ok") is False
                                 or aw.get("status_code") not in (None, 0)):
        sc = aw.get("status_code")
        cl = {
            "reason_code": str(aw.get("reason_code")
                               or ("web_login_invalid" if sc == 8
                                   else "upstream_error")),
            "status_code": sc,
            "status_msg": str(aw.get("status_msg")
                              or aw.get("nil_info") or ""),
            "hops": aw.get("hops") or [],
            "filter_reason": aw.get("filter_reason"),
        }
    elif isinstance(aweme_id, str) and aweme_id.isdigit() \
            and 15 <= len(aweme_id) <= 22:
        cl = awamod._detail_sync_chain(c, aweme_id)
    else:
        cl = {"reason_code": "short_url_unresolved", "status_code": None,
              "status_msg": "", "hops": [], "filter_reason": None,
              "hint": "短链未能展开出有效的 15-22 位 aweme_id；请直接粘贴作品链接或纯数字 ID"}
    cl.setdefault("hint", "")
    try:
        cl["hint"] = awamod.reason_hint(cl.get("reason_code")) or cl.get("hint")
    except Exception:                                    # noqa: BLE001
        pass
    if audit:
        _detail_audit_log({
            "aweme_id": str(aweme_id),
            "reason_code": cl.get("reason_code"),
            "status_code": cl.get("status_code"),
            "status_msg": cl.get("status_msg"),
            "filter_reason": cl.get("filter_reason"),
            "hops": (cl.get("hops") or [])[:6],
        }, account_id=account_id)
    return cl


def _detail_fail_text(cl: Dict[str, Any], stage: str = "") -> str:
    """把归类结果渲染成 502 detail 文案 (含 status_code / reason_code / 指引)。"""
    reason = str(cl.get("reason_code") or "upstream_empty")
    sc = cl.get("status_code")
    sm = str((cl.get("status_msg") or "").strip())
    if reason == awamod._REASON_FILTER and cl.get("filter_reason") is not None:
        return ("作品解析失败：服务端过滤了该作品（reason=%s），"
                "可能已删除、私密、地区限制或账号无权限" % cl.get("filter_reason"))
    parts = ["作品解析失败"] + ([stage] if stage else [])
    parts.append("reason_code=%s" % reason)
    if sc is not None:
        parts.append("status_code=%s" % sc)
    if sm:
        parts.append(sm[:60])
    hint = str((cl.get("hint") or awamod.reason_hint(reason) or "").strip())
    if hint:
        parts.append("建议：%s" % hint)
    return "；".join(parts) + "。"


def _require_aweme(c: Any, aw: Any, aweme_id: str,
                   account_id: str = "") -> Dict[str, Any]:
    """detail() 返回 None 时给出可操作、可分辨根因的 502, 而不是静默回壳。

    抖音 multi_detail 在作品被过滤时返回 ``aweme_details: null`` +
    ``filter_list: [{aweme_id, reason}]``; 常见 reason=8 (不可见/已删除/地区限制)。
    上游空壳 (Janus) / 滑块 / sc=8 登录态失效 都会跑兜底链归类后落审计再回 502。
    """
    if isinstance(aw, dict) and aw:
        # 上游失败痕迹（aweme_async: 非 JSON 空壳 / ok=False / status_code 非 0）不再假装成功，
        # 连同 status_code/status_msg 一起透出，便于分辨签名失效、过滤还是接口下线。
        if aw.get("ok") is False or aw.get("status_code") not in (None, 0):
            cl = _classify_detail_fail(c, aweme_id, aw, account_id=account_id)
            raise HTTPException(status_code=502,
                                detail=_detail_fail_text(cl, "上游接口异常"))
        return aw
    cl = _classify_detail_fail(c, aweme_id, aw, account_id=account_id)
    raise HTTPException(status_code=502, detail=_detail_fail_text(cl))


@app.get("/api/image_text/detail")
def image_text_detail(aweme_id: str, account_id: Optional[str] = None, request: Request = None) -> Dict[str, Any]:
    u = _current_user(request) if request else None
    is_guest = not (u and u.get("id"))
    from .audit_log import record_audit

    if is_guest:
        from .guest_quota import get_client_ip, consume_guest_quota
        client_ip = get_client_ip(request)
        ok, quota_msg, rem_quota = consume_guest_quota(request, 1)
        if not ok:
            record_audit(
                user_id="guest", username=f"guest_{client_ip}", role="guest",
                action_group="PARSE", action_name="IMAGE_TEXT_PARSE_BLOCKED",
                target_res=str(aweme_id)[:60], status="BLOCKED",
                details={"reason": quota_msg, "ip": client_ip}, request=request
            )
            raise HTTPException(status_code=429, detail=quota_msg)
    else:
        from .user_auth import consume_user_quota
        ok, quota_msg, rem_quota = consume_user_quota(u["id"], 1)
        if not ok:
            record_audit(
                user_id=u["id"], username=u["username"], role=u.get("role", "user"),
                action_group="PARSE", action_name="IMAGE_TEXT_PARSE_BLOCKED",
                target_res=str(aweme_id)[:60], status="BLOCKED",
                details={"reason": quota_msg}, request=request
            )
            raise HTTPException(status_code=429, detail=quota_msg)
    used_system_probe = False
    try:
        if is_guest:
            if account_id:
                raise HTTPException(status_code=403, detail="未登录状态下禁止指定托管账号")
            from .accounts import store as _acc_store, AccountClient
            st = _acc_store()
            a = st.default(owner_id="admin", is_admin=False) or next(
                (acc for acc in st.list() if getattr(acc, "owner_id", "admin") == "admin" and acc.enabled),
                None,
            )
            if a is None:
                raise RuntimeError("系统解析探针初始化中，请稍后再试")
            used_system_probe = True
            c = AccountClient.build(a)
        else:
            try:
                c, a = client_for(account_id)
            except PermissionError as e:
                raise HTTPException(status_code=403, detail=str(e))
            except RuntimeError:
                if account_id:
                    raise
                from .accounts import store as _acc_store, AccountClient
                st = _acc_store()
                a = next(
                    (acc for acc in st.list() if getattr(acc, "owner_id", "admin") == "admin" and acc.enabled),
                    None,
                )
                if a is None:
                    raise RuntimeError("系统解析探针初始化中，请稍后再试")
                used_system_probe = True
                c = AccountClient.build(a)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    try:
        aw = c.detail(aweme_id)
    except Exception as e:
        raise HTTPException(status_code=502, detail="%s: %s" % (type(e).__name__, e))
    aw = _require_aweme(c, aw, aweme_id, account_id=a.account_id)
    if not c.is_image_post(aw):
        return {"account": "" if used_system_probe else a.account_id, "is_image_text": False,
                "hint": "该作品不是图文, 走 /api/video/detail"}
    slim = _slim_aweme(aw)
    if not is_guest:
        try:
            _store().library_upsert_sync("image_text", str(aweme_id),
                                         str(slim.get("desc") or ""), slim, "parse")
        except Exception:
            pass
    return {"account": "" if used_system_probe else a.account_id, "is_image_text": True,
            # pick_images 返回 (index, kind, w, h, ext, url) 元组; 前端只认
            # string[], 必须在 API 边界拍平, 不能把元组直接下发。
            "images": parse_media.image_urls_from_pick(c.pick_images(aw)),
            "image_items": parse_media.pick_image_items(aw),
            "aweme": slim}


@app.post("/api/download")
def download_media(body: DownloadIn) -> Dict[str, Any]:
    """把作品媒体（视频 / 图文原图）下载到 out/downloads/<aweme_id>/。

    只允许写这个目录，aweme_id 必须是纯数字，避免路径穿越。
    """
    if not body.aweme_id and not body.short_url:
        raise HTTPException(status_code=400, detail="需要 aweme_id 或 short_url")
    try:
        c, a = client_for(body.account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    try:
        aw = (c.detail_by_short_url(body.short_url) if body.short_url
              else c.detail(body.aweme_id))
    except Exception as e:
        raise HTTPException(status_code=502, detail="%s: %s" % (type(e).__name__, e))
    aw = _require_aweme(c, aw, str(body.aweme_id or ""), account_id=a.account_id)
    aid = str(aw.get("aweme_id") or body.aweme_id or "").strip()
    if not aid.isdigit():
        raise HTTPException(status_code=400, detail="aweme_id 非数字，拒绝写入")
    sub = (body.category or aid).strip()
    if not re.match(r"^[0-9A-Za-z_.-]{1,40}$", sub):
        raise HTTPException(status_code=400, detail="category 只允许字母/数字/._-")
    out_dir = Path(__file__).resolve().parent.parent / "out" / "downloads" / sub
    out_dir.mkdir(parents=True, exist_ok=True)
    max_bytes = max(1, int(body.max_mb)) * 1024 * 1024
    slim = _slim_aweme(aw)
    is_img = c.is_image_post(aw)
    kind = (body.kind or "auto").lower()
    if body.images_only:
        kind = "images"
    if kind == "auto":
        kind = "images" if is_img else "video"
    if kind not in ("video", "cover", "audio", "images", "all"):
        raise HTTPException(status_code=400, detail="kind 非法: %s" % kind)
    if kind == "images" and not is_img:
        raise HTTPException(status_code=400, detail="该作品不是图文，不能只下图片")

    files: List[Dict[str, Any]] = []

    def _dl(url: str, name: str, label: str) -> None:
        if not url:
            return
        dst = out_dir / name
        n = c.download(url, str(dst))
        files.append({"kind": label, "file": dst.name, "bytes": n, "url": url})

    try:
        if kind in ("video", "all") and not is_img:
            # 视频：复用播放候选同一排序器 (design §2.6), 默认不超 max_mb；
            # 不再用 download_post_media（它会挑最高码率，22 分钟视频能到 800MB+）。
            v = aw.get("video") or {}
            cands = play_candidates_mod.build(v)
            if not cands:
                raise HTTPException(status_code=502, detail="作品没有可下载的视频地址")
            pick = None
            if body.quality:
                pick = next((x for x in cands
                             if (x.get("gear") or x.get("source")) == body.quality),
                            None)
                if pick is None:
                    raise HTTPException(status_code=400, detail="没有该清晰度: %s" % body.quality)
            else:
                sized = [x for x in cands if int(x.get("size") or 0) > 0]
                pick = next((x for x in sized
                             if int(x.get("size") or 0) <= max_bytes), None)
                if pick is None and not sized:
                    pick = cands[0]          # 服务端没给 data_size：先下，不误报超限
                if pick is None:
                    smallest = sized[0]
                    raise HTTPException(
                        status_code=413,
                        detail="视频体积 %.1f MB 超过上限 %d MB（最小档 %s）；"
                               "可提高 max_mb 或指定 quality"
                               % (smallest["size"] / 1048576.0, body.max_mb,
                                  smallest.get("gear") or smallest.get("source")))
            pick_size = int(pick.get("size") or 0)
            if pick_size > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail="视频体积 %.1f MB 超过上限 %d MB"
                           % (pick_size / 1048576.0, body.max_mb))
            _dl(str(pick.get("url") or ""), "%s.mp4" % aid,
                str(pick.get("gear") or pick.get("source") or "video"))
        if kind in ("cover", "all"):
            _dl(str(slim.get("cover") or ""), "%s_cover.jpg" % aid, "cover")
        if kind in ("audio", "all"):
            _dl(str((slim.get("music") or {}).get("play_url") or ""),
                "%s_audio.mp3" % aid, "audio")
        if kind in ("images", "all") and is_img:
            files.extend(c.download_post_images(aw, str(out_dir)))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail="下载失败: %s: %s" % (type(e).__name__, e))
    if not files:
        raise HTTPException(status_code=502, detail="下载没有产生任何文件（接口返回空）")
    for f in files:
        f["path"] = str((out_dir / str(f.get("file") or "")).resolve())
    return {
        "account": a.account_id,
        "aweme_id": aid,
        "kind": kind,
        "dir": str(out_dir.resolve()),
        "files": files,
        "total_bytes": sum(int(f.get("bytes") or 0) for f in files),
    }

@app.get("/api/media/download_file")
def media_download_file(
    category: str = "parse",
    filename: str = "",
    request: Request = None
) -> FileResponse:
    """允许使用者将服务端已下载好的解析媒体文件通过浏览器直接下载保存到本地计算机"""
    category = (category or "parse").strip()
    if category != "parse":
        u = _current_user(request) if request is not None else get_current_user()
        if not str((u or {}).get("id") or "").strip() or str((u or {}).get("role") or "").strip().lower() == "anonymous":
            raise HTTPException(status_code=401, detail="需要登录")

    # SEC-14: category 严格禁止 . 与路径分隔符；基于 resolve().is_relative_to 彻底杜绝路径穿越
    category = (category or "parse").strip()
    filename = (filename or "").strip()
    if not re.match(r"^[0-9A-Za-z_-]{1,50}$", category) or not re.match(r"^[0-9A-Za-z_.-]{1,120}$", filename) or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename or category")

    base_downloads = (Path(__file__).resolve().parent.parent / "out" / "downloads").resolve()
    out_dir = (base_downloads / category).resolve()
    target = (out_dir / filename).resolve()
    try:
        target.relative_to(base_downloads)
        target.relative_to(out_dir)
    except ValueError:
        raise HTTPException(status_code=403, detail="Access denied")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    ext = target.suffix.lower()
    media_types = {
        ".mp4": "video/mp4",
        ".mp3": "audio/mpeg",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }
    media_type = media_types.get(ext, "application/octet-stream")

    return FileResponse(
        str(target),
        filename=filename,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


# P3-4 (2026-11-06): proxy_stream 直连 ``client.send`` 绕过了共享池的
# ``_sem`` —— max_concurrent/限流统计对它全部失效。这里给代理流单独设
# 全局并发闸与体量上限 (Content-Length 预检 + 流式累计双闸)。
_PROXY_STREAM_MAX_CONCURRENCY = 8
_PROXY_STREAM_SEM = asyncio.Semaphore(_PROXY_STREAM_MAX_CONCURRENCY)
_PROXY_STREAM_MAX_BYTES = 512 * 1024 * 1024   # 512MB
_PROXY_STREAM_QUEUE_TIMEOUT = 30.0            # 排队等闸超时, 防饿死


async def _stream_with_ssrf_guard(client, url: str, headers: Dict[str, str],
                                  max_hops: int = 5):
    """逐跳复检 SSRF 闸的流式 GET，返回最终一跳的 httpx 流式 Response。

    为什么存在 (2026-11-06 审计 P0-3): 共享连接池 (console/http.py) 固定
    ``follow_redirects=True``，httpx 自动跟随 3xx 时**跳转目标完全不经过
    _host_permissions_ok 复检** —— 攻击者用公网 302 → 169.254.169.254
    即可把云元数据经本端点流回浏览器。这里改为手动逐跳: 每一跳的
    Location (相对地址经 urljoin 解析) 都重新过闸，302/303/307/308
    一视同仁，跳数上限 max_hops (超限/被拒/缺 Location 抛 HTTPException)。

    参考实现: console/websearch.py fetch_page 的手动逐跳循环
    (websearch.py:450-455) 是全项目第一处正确的重定向处理；后续应把
    插件 http_get 等同类路径统一收敛到本 helper (本轮范围控制，未动
    websearch.py 与插件路径)。

    调用方持有返回的流式 Response，负责 ``await resp.aclose()``。
    """
    from .plugin_host import _host_permissions_ok
    cur = url
    for hop in range(max_hops + 1):
        ok, why = _host_permissions_ok(cur)
        if not ok:
            raise HTTPException(status_code=400, detail="Invalid URL: %s" % why)
        req = client.build_request("GET", cur, headers=headers, timeout=20.0)
        resp = await client.send(req, follow_redirects=False, stream=True)
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location") or ""
            await resp.aclose()
            if not loc:
                raise HTTPException(status_code=502,
                                    detail="Upstream redirect without Location")
            if hop >= max_hops:
                raise HTTPException(status_code=400, detail="Too many redirects")
            # Location 可能是相对地址 (相对当前跳的 path/query) —— 必须
            # urljoin 解析成绝对地址再过闸，否则闸拿到残缺 URL 会误判。
            cur = urljoin(cur, loc)
            continue
        return resp
    raise HTTPException(status_code=400, detail="Too many redirects")


@app.get("/api/media/proxy_stream")
async def media_proxy_stream(
    url: str,
    filename: str = "media_download.mp4",
    request: Request = None
) -> StreamingResponse:
    """直接以流式传输将上游 CDN 资源代理下载至使用者浏览器本地计算机，无需等待服务器落盘"""
    # guest allowed for public douyin cdn media stream

    # SSRF 闸门 (2026-11 加固): 只校验协议前缀等于"完全不设防" ——
    # http://169.254.169.254/latest/meta-data/ (云元数据)、
    # http://127.0.0.1:1635/api/health (本机内部服务)、
    # http://10.x.x.x/ (内网) 全都能被这个接口当"媒体 CDN"代理出去。
    # 这里复用插件宿主已实测的 _host_permissions_ok (拒 localhost / 私网 /
    # loopback / link-local / 保留地址), 不另写一套判定逻辑。
    #
    # 已知限制: 它只挡 **字面 IP** —— 域名解析到内网 (DNS rebinding) 仍可能
    # 穿透, 详见 console/plugin_host.py 里该函数的 docstring。
    from .plugin_host import _host_permissions_ok
    import urllib.parse
    # SEC-31: 限制仅允许代理抖音及火山引擎官方媒体 CDN 域名，杜绝开放代理
    parsed_u = urllib.parse.urlparse(url)
    h_domain = (parsed_u.hostname or "").lower()
    _DOUYIN_CDN_DOMAINS = (
        ".douyinvod.com", ".douyinpic.com", ".bytegos.com", ".douyincdn.com",
        ".amemv.com", ".volces.com", ".tiktokcdn.com", ".snssdk.com", ".ixigua.com"
    )
    if not any(h_domain.endswith(d) or h_domain == d.lstrip(".") for d in _DOUYIN_CDN_DOMAINS):
        raise HTTPException(status_code=400, detail="只允许代理抖音及官方媒体 CDN 资源")
    ok, why = _host_permissions_ok(url)
    if not ok:
        raise HTTPException(status_code=400, detail="Invalid URL: %s" % why)

    from .session_guard import CANONICAL_WEB_UA as _CDN_UA
    headers = {
        "User-Agent": _CDN_UA,
        "Referer": "https://www.douyin.com/",
    }
    # 用项目自带的异步 HTTP 池 (共享连接池/超时/并发闸), 不要用同步 requests:
    # 同步库会阻塞事件循环, 代理大文件时能把整个 worker 卡死。
    h = _state.get("http") or get_http()
    try:
        client = h.client
    except RuntimeError:      # 池子还没 open (嵌入式/单测直调场景)
        await h.open()
        client = h.client
    # 逐跳 SSRF 校验的流式 GET (2026-11-06 审计 P0-3): 共享连接池固定
    # follow_redirects=True, httpx 自动跟随 3xx 时跳转目标不经过复检 ——
    # 公网 302 → 169.254.169.254 即可把云元数据流回浏览器。改手动逐跳。
    #
    # P3-4: 本端点直连 ``client.send`` 绕过共享池 _sem —— 在这里用独立
    # 信号量把「取上游连接 + 整个流式回传」全程包住, 并加 512MB 体量
    # 双闸 (Content-Length 预检 + 流式累计超限中断)。排队超时防饿死。
    try:
        await asyncio.wait_for(_PROXY_STREAM_SEM.acquire(),
                               timeout=_PROXY_STREAM_QUEUE_TIMEOUT)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=503,
                            detail="媒体代理并发已满 (max %d), 请稍后重试"
                            % _PROXY_STREAM_MAX_CONCURRENCY)
    try:
        upstream = await _stream_with_ssrf_guard(client, url, headers)
        if upstream.status_code >= 400:
            await upstream.aclose()
            raise HTTPException(status_code=upstream.status_code,
                                detail="Upstream media fetch failed")
        try:
            clen = int(upstream.headers.get("content-length") or 0)
        except (TypeError, ValueError):
            clen = 0
        if clen > _PROXY_STREAM_MAX_BYTES:
            await upstream.aclose()
            raise HTTPException(status_code=413,
                                detail="上游媒体超过 %dMB 上限"
                                % (_PROXY_STREAM_MAX_BYTES // (1024 * 1024)))

        async def stream_gen():
            sent = 0
            try:
                async for chunk in upstream.aiter_bytes(chunk_size=65536):
                    if chunk:
                        sent += len(chunk)
                        if sent > _PROXY_STREAM_MAX_BYTES:
                            # 流式累计超限: 中断转发 (响应被截断),
                            # 不能让无上限的上游流把内存/带宽打满。
                            break
                        yield chunk
            finally:
                await upstream.aclose()
                _PROXY_STREAM_SEM.release()

        clean_fn = re.sub(r'[^\w\.-]', '_', filename)
        return StreamingResponse(
            stream_gen(),
            media_type=upstream.headers.get("content-type",
                                            "application/octet-stream"),
            headers={"Content-Disposition": f'attachment; filename="{clean_fn}"'}
        )
    except BaseException:
        # 取流/预检阶段失败: 闸还没交给 stream_gen 释放, 这里必须归还,
        # 否则 8 个失败请求就把代理并发打空 (信号量泄漏)。
        _PROXY_STREAM_SEM.release()
        raise


class LibrarySaveIn(BaseModel):
    kind: str = ""
    items: List[Dict[str, Any]] = []
    source: str = "manual"


@app.get("/api/library/stats")
def library_stats() -> Dict[str, Any]:
    return _store().library_stats()


@app.get("/api/library")
def library_list(kind: Optional[str] = None, q: Optional[str] = None,
                 user: Optional[str] = None, hours: int = 0,
                 limit: int = 100, offset: int = 0,
                 platform: Optional[str] = None) -> Dict[str, Any]:
    since = time.time() - max(0, int(hours)) * 3600 if int(hours or 0) > 0 else None
    rows = _store().library_list(kind, q, limit, offset, since=since, user=user, platform=platform)
    total = _store().library_count(kind, q, since=since, user=user, platform=platform)
    st = _store().library_stats()
    return {"count": len(rows), "items": rows, "offset": offset,
            "limit": limit, "total": total, "platform": platform or "all",
            "total_all": st.get("total"), "by_kind": st.get("by_kind") or {},
            "db_path": st.get("db_path"), "db_bytes": st.get("db_bytes")}


@app.get("/api/library/export")
def library_export(kind: Optional[str] = None) -> StreamingResponse:
    _require_feature("export_csv")
    rows = _store().library_list(kind, None, 100000, 0)
    payload = {"version": 1, "exported_at": time.time(),
               "kind": kind, "count": len(rows), "items": rows}
    data = json.dumps(payload, ensure_ascii=False, default=str)
    return StreamingResponse(
        iter([data]), media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="douyin_library.json"'})


@app.post("/api/library/import")
async def library_import(body: Dict[str, Any]) -> Dict[str, Any]:
    items = body.get("items") or []
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="items 必须是数组")
    # SEC-56: 限制单次导入数量不超过 1000，防止 DoS
    if len(items) > 1000:
        raise HTTPException(status_code=400, detail="单次导入条目数不能超过 1000")
    n = 0
    for it in items:
        if not isinstance(it, dict):
            continue
        payload = it.get("payload") or {}
        if len(json.dumps(payload, ensure_ascii=False, default=str)) > 65536:
            raise HTTPException(status_code=400, detail="单个条目 payload 体积超出限制 (最大 64KB)")
        if not isinstance(it, dict):
            continue
        kind = str(it.get("kind") or "")
        iid = str(it.get("item_id") or "")
        if not kind or not iid:
            continue
        await _store().library_upsert(
            kind, iid, str(it.get("title") or ""),
            it.get("payload") or {}, it.get("source") or "import")
        n += 1
    await _store().flush()
    return {"ok": True, "imported": n}


@app.post("/api/library/clear")
async def library_clear(body: Dict[str, Any]) -> Dict[str, Any]:
    """本地资料库删除/清空 (任务 9)。

    请求体三选一:
      ids=[..]        点选删除 (多选)
      kind='video'    清空某一类别 (confirm 必须 true)
      confirm=true    清空全部 (危险, 必须 confirm)
    返回删除条数与删除后的分类统计。
    """
    ids = body.get("ids")
    kind = str(body.get("kind") or "").strip()
    confirm = _as_bool_or_400(body.get("confirm"), "confirm", False)
    if ids is not None:
        if not isinstance(ids, list):
            raise HTTPException(status_code=400, detail="ids 必须是数组")
        if not confirm:
            raise HTTPException(status_code=400,
                                detail="点选删除需要 confirm=true")
        n = await _store().library_delete_many(ids)
    elif kind:
        if not confirm:
            raise HTTPException(status_code=400, detail="清空需要 confirm=true")
        n = int((_store().library_stats().get("by_kind") or {}).get(kind) or 0)
        await _store().library_clear(kind)
    elif confirm:
        n = int(_store().library_stats().get("total") or 0)
        await _store().library_clear(None)
    else:
        raise HTTPException(status_code=400, detail="传 ids=点选删除, kind+confirm=清空某类, confirm=清空全部")
    await _store().flush()
    return {"ok": True, "deleted": n, "by_kind": _store().library_stats().get("by_kind") or {}}


@app.post("/api/library/save")
async def library_save(b: LibrarySaveIn) -> Dict[str, Any]:
    if not b.kind:
        raise HTTPException(status_code=400, detail="kind 不能为空")
    n = await _store().library_upsert_many(b.kind, b.items, b.source)
    await _store().flush()
    return {"ok": True, "saved": n, "kind": b.kind}


@app.get("/api/library/{rid}")
def library_get(rid: int) -> Dict[str, Any]:
    row = _store().library_get(rid)
    if not row:
        raise HTTPException(status_code=404, detail="记录不存在")
    return row


@app.delete("/api/library/{rid}")
async def library_delete(rid: int) -> Dict[str, Any]:
    deleted = await _store().library_delete(rid)
    if not deleted:
        raise HTTPException(status_code=404, detail="记录不存在或无权删除")
    await _store().log_event("library.delete_one", {"id": rid})
    return {"ok": True, "id": rid}


_EXPORT_TABLES = {
    "rooms": "room_samples",
    "danmaku": "danmaku",
    "gifts": "gift_events",
    "im": "im_messages",
    "analytics": "room_1m",
}

_XLSX_MAX_ROWS = 50000  # xlsx 全量写内存, 上限 5 万行防内存爆, 超限只取前 5 万


def _xlsx_cell(v: Any) -> Any:
    """单元格值归一: None→空串, 数值原样, 其余转 str (openpyxl 不收未知类型)。"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    return str(v)


@app.get("/api/export/{kind}.{fmt}")
def export_data(kind: str, fmt: str = "csv", room_id: str = "", account_id: str = "",
                limit: int = 5000) -> StreamingResponse:
    """导出 CSV（UTF-8 BOM, Excel 直接打开）或 XLSX（openpyxl 生成）。

    只读；kind ∈ rooms/danmaku/gifts/im/analytics, fmt ∈ csv|xlsx。
    超限只取前 limit 行 (xlsx 硬上限 50000)。
    """
    _require_feature("export_csv")
    table = _EXPORT_TABLES.get(kind)
    if not table:
        raise HTTPException(status_code=404, detail="未知导出类型: %s" % kind)
    fmt = (fmt or "csv").lower()
    if fmt not in ("csv", "xlsx"):
        raise HTTPException(status_code=404, detail="未知导出格式: %s" % fmt)
    where: List[str] = []
    args: List[Any] = []
    if room_id and table != "im_messages":
        where.append("room_id=?")
        args.append(room_id)
    if account_id and table == "im_messages":
        where.append("account_id=?")
        args.append(account_id)
    sql = "SELECT * FROM %s" % table
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " LIMIT ?"
    args.append(max(1, min(int(limit), _XLSX_MAX_ROWS)))
    rows = _store().query(sql, tuple(args))
    fields = list(rows[0].keys()) if rows else ["empty"]
    filename = "%s.%s" % (kind, fmt)
    if fmt == "csv":
        buf = io.StringIO()
        buf.write("\ufeff")
        w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
        data = buf.getvalue()
        return StreamingResponse(
            iter([data]), media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="%s"' % filename})
    # xlsx: write_only 模式逐行写, 不整表驻留
    try:
        from openpyxl import Workbook
    except ImportError:
        raise HTTPException(status_code=503,
                            detail="服务器未安装 openpyxl, 无法导出 xlsx")
    wb = Workbook(write_only=True)
    ws = wb.create_sheet(kind[:31])
    ws.append(fields)
    for r in rows:
        ws.append([_xlsx_cell(r.get(f)) for f in fields])
    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    return StreamingResponse(
        iter([bio.getvalue()]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="%s"' % filename})


def _first_url(obj: Any) -> str:
    """从抖音的 ``{"url_list": [...]}`` 结构里取第一个可用 URL。"""
    if isinstance(obj, dict):
        lst = obj.get("url_list") or []
        for u in lst:
            if isinstance(u, str) and u.startswith("http"):
                return u
    elif isinstance(obj, list):
        for u in obj:
            if isinstance(u, str) and u.startswith("http"):
                return u
    return ""


def _slim_aweme(aw: Any) -> Dict[str, Any]:
    """裁剪响应, 只回 UI 需要的字段, 避免几百 KB 灌进前端。

    真正的字段归一在 :mod:`console.parse_media`:
    * 图文的 ``images`` 一定是 ``string[]``（旧版把 pick_images 的元组直接
      下发, React 会渲染成 ``1original....jpeghttps://...`` 的坏 URL）；
    * 图文作品的 ``video.play_addr`` 实际是**背景音乐**, 不能当视频直链,
      因此图文 ``play_url`` 恒为空, 音乐放到 ``music.play_url``。
    """
    return parse_media.slim_aweme(aw)


# ---------------- 直播间 (2026-10-16 实测可用) ----------------

def _live_call(fn, account_id: Optional[str], *args):
    try:
        c, a = client_for(account_id)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    try:
        return {"account": a.account_id, **fn(c, a, *args)}
    except Exception as e:
        raise HTTPException(status_code=502, detail="%s: %s" % (type(e).__name__, e))


def _room_guard_uids(room_id: str,
                     account_id: Optional[str] = None) -> Dict[str, Any]:
    """取房间主播/房管 uid (批量私信服务端排除用)。

    优先实时 room_info; 失败时退回 room_samples 里的 anchor_id。
    不返回原始响应, 只返回 uid 列表和来源, 避免把 71 KB 数据带进日志。
    """
    out: Dict[str, Any] = {"anchor_id": "", "admin_ids": [],
                           "source": "none", "error": ""}
    room: Dict[str, Any] = {}
    try:
        c, a = client_for(account_id)
        r = livemod.room_info(c, a, room_id)
        room = r.get("data") or {}
        out["source"] = "room_info"
    except Exception as e:                                  # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    if room:
        owner = room.get("owner") or {}
        out["anchor_id"] = str(room.get("owner_user_id")
                               or owner.get("id") or "")
        admins: List[str] = []
        for key in ("admin_user_ids", "fans_group_admin_user_ids"):
            vals = room.get(key) or []
            if isinstance(vals, (str, int)):
                vals = [vals]
            for v in vals:
                s = str(v or "").strip()
                if s and s not in admins:
                    admins.append(s)
        out["admin_ids"] = admins
        return out
    # room_info 拿不到时用库里的采样兜底; 管理员列表只能为空。
    try:
        where = "room_id=?"
        args: List[Any] = [str(room_id)]
        if account_id is not None:
            where += " AND account_id=?"
            args.append(str(account_id))
        row = _store().query_one(
            "SELECT anchor_id FROM room_samples WHERE " + where +
            " ORDER BY ts DESC LIMIT 1", tuple(args))
        if row:
            out["anchor_id"] = str(row.get("anchor_id") or "")
            out["source"] = "room_samples"
    except Exception:                                       # noqa: BLE001
        pass
    return out


def _slim_room(room: Dict[str, Any]) -> Dict[str, Any]:
    """裁剪房间对象, 只回 UI 需要的字段。"""
    owner = room.get("owner") or {}
    su = room.get("stream_url") or {}
    ec = room.get("ecom_data") or {}
    cart = ec.get("room_cart_v2") or {}
    admins: List[str] = []
    for key in ("admin_user_ids", "fans_group_admin_user_ids"):
        vals = room.get(key) or []
        if isinstance(vals, (str, int)):
            vals = [vals]
        for v in vals:
            s = str(v or "").strip()
            if s and s not in admins:
                admins.append(s)
    return {
        "room_id": room.get("id_str") or room.get("id"),
        "status": room.get("status"),
        "title": room.get("title"),
        "user_count": room.get("user_count"),
        "like_count": room.get("like_count"),
        "owner": {"uid": room.get("owner_user_id") or owner.get("id"),
                  "nickname": owner.get("nickname"),
                  "sec_uid": owner.get("sec_uid")},
        "admins": admins,
        "stream": {"id_str": su.get("id_str"),
                   "default_resolution": su.get("default_resolution")},
        "cart": {"show_cart": cart.get("show_cart"),
                 "has_commerce_goods": room.get("has_commerce_goods")},
        "luckymoney_num": room.get("luckymoney_num"),
        "cover": ((room.get("cover") or {}).get("url_list") or [None])[0],
    }


# 累计点赞缓存: room_id -> (ts, like_count)
#
# 为什么要缓存: ``/webcast/room/enter/`` 返回 ~72 KB, 而多列看板每 12 秒
# 轮询一次 room_info。6 列 = 每 12 秒 6 次 72 KB ≈ 130 MB/小时, 带宽和风控
# 都受不了。累计点赞是**单调递增**的慢变量, 60 秒 TTL 完全够用。
_LIKE_CACHE: Dict[str, Any] = {}
_LIKE_TTL = 60.0


def _merge_like_count(room_id: str, slim: Dict[str, Any],
                      account_id: Optional[str] = None) -> None:
    """用 ``/webcast/room/enter/`` 补真实累计点赞数。

    ⚠ 这事必须做, 否则界面上「点赞」永远是 0 —— 而且**不是我们取错字段**:
    ``/webcast/room/info_by_scene/`` 的 ``like_count`` / ``stats.like_count`` /
    ``stats.digg_count`` 对 web 观众**恒为 0**(服务端把 stats.id 都抹了)。
    唯一的下发点是 ``/webcast/room/enter/``(注意不是 ``/webcast/room/web/enter/``,
    那个带 web_rid 会返回空 body)。详见 ``webcast_async.room_enter_by_room_id``
    的 docstring —— 实测 12k 在线房间每 2 秒涨 12~25, 单调递增。
    """
    if slim.get("like_count"):
        return
    now = time.time()
    hit = _LIKE_CACHE.get(room_id)
    if hit and now - hit[0] < _LIKE_TTL:
        slim["like_count"] = hit[1]
        slim["like_source"] = "cache"
        return
    try:
        c, a = client_for(account_id)
        r = livemod.room_enter(c, a, room_id)
        lc = (r.get("data") or {}).get("like_count")
        if isinstance(lc, int) and lc >= 0:
            _LIKE_CACHE[room_id] = (now, lc)
            slim["like_count"] = lc
            slim["like_source"] = "room_enter"
    except Exception:
        # 拿不到就让 like_count 保持 0, 前端显示 "—" (不编造)
        pass


_RANK_DEMO_USERS = [
    {"nickname": "排练观众%d" % i, "uid": "demo-%d" % i,
     "pay_level": (11 - i) if i <= 3 else None,
     "fans_level": (i % 3) + 1,
     "diamond_total": (11 - i) * 120}
    for i in range(1, 11)
]


# ---------------- 任务 17: 缩略窗在线播放 (CDP 像素流, 只读) ----------------

async def _thumb_room(account_id: Optional[str], room_id: str) -> Dict[str, Any]:
    """在采集器房间里查 web_rid; 没有就 409 提示。"""
    a = _account_or_409(account_id)
    m = get_manager(a.account_id)
    try:
        for st in (m.status() if m else {}).get("rooms", []):
            if str(st.get("room_id")) == str(room_id):
                wr = str(st.get("web_rid") or "")
                if wr:
                    return {"account": a.account_id, "web_rid": wr, "rid": st}
                raise HTTPException(
                    status_code=409,
                    detail="该房间 web_rid 尚未解析 (采集器需 1 个采样周期); 共 %d 间" %
                    len((m.status() if m else {}).get("rooms", [])))
    except HTTPException:
        raise
    except Exception as e:                                  # noqa: BLE001
        raise HTTPException(status_code=502, detail="thumb_room: %s: %s"
                            % (type(e).__name__, str(e)[:120]))
    raise HTTPException(status_code=404,
                        detail="房间 %s 不在该账号采集器里" % room_id)


# ---------------------------------------------------------------- 礼物实时识别
#
# 关键事实: 抖音**没有**独立的"送礼"IM 消息走这条通道。
# 送礼在 `fetch/preview` 里表现为**一条带方括号的普通聊天**,
# 例如「[小心心]」/「[玫瑰]」。所以只能拿 gift_catalog 的
# `trigger_word_map` 把方括号口令反查成礼物名 + 音币。
#
# `console/collector.py` 的 `_persist_chat` 早就这么干了(写 gift_events 表),
# 但 API 层没做, 所以前端只能画礼物目录 —— 用户要的恰恰是实时礼物流。
_GIFT_CAT_CACHE: Dict[str, Any] = {}
_GIFT_CAT_TTL = 3600.0          # 目录 ~3.6 MB / 1200 项, 一小时拉一次足够


def _gift_catalog_cached(room_id: str,
                         account_id: Optional[str] = None) -> Dict[str, Any]:
    """带缓存的礼物目录。没有缓存时**不阻塞**主流程(拿不到就返回 {})."""
    now = time.time()
    hit = _GIFT_CAT_CACHE.get(room_id)
    if hit and now - hit[0] < _GIFT_CAT_TTL:
        return hit[1]
    try:
        c, a = client_for(account_id)
        cat = livemod.gift_catalog(c, a, room_id)
        if cat.get("ok"):
            _GIFT_CAT_CACHE[room_id] = (now, cat)
            return cat
    except Exception:
        pass
    return {}


def _enrich_gift(msg: Dict[str, Any], cat: Dict[str, Any]) -> Dict[str, Any]:
    """把一条聊天里的方括号口令翻成礼物名 + 音币。

    ⚠ **只认 ``trigger_word_map`` 里有的口令, 不做 fallback 到礼物名**。
    这条踩过坑: 抖音的**表情**也是方括号(``[捂脸]`` ``[看]`` ``[暗中观察]``),
    旧逻辑 ``by_name.get(wmap.get(tok) or tok)`` 会在礼物目录里撞到同名条目,
    把表情当礼物写进 ``gift_events`` —— 那个表 199 行里 ``gift_name`` 全是
    None、``diamond_total`` 全是 0, 就是这么来的。

    另一个坑: ``NON_GIFT_TOKENS`` 只列了 8 个常见表情, 不可能穷举。
    所以判定必须以**口令表**为准 —— 表里有才叫礼物, 没有就当普通聊天。

    :returns: 原消息(不是礼物)或加上 ``is_gift/gifts/gift_name/diamond`` 的副本
    """
    if not cat:
        return msg
    txt = str(msg.get("content") or "")
    if not txt or "[" not in txt:
        return msg
    wmap = cat.get("trigger_word_map") or {}
    if not wmap:
        return msg
    by_name = {g.get("name"): g for g in (cat.get("gifts") or [])}
    hits: List[Dict[str, Any]] = []
    for tok in chatmod.BRACKET_RE.findall(txt):
        if tok in chatmod.NON_GIFT_TOKENS:
            continue
        gname = wmap.get(tok)
        if not gname:
            continue                     # 不在口令表里 -> 不是礼物(大概率是表情)
        g = by_name.get(gname) or {}
        hits.append({"name": g.get("name") or gname,
                     "diamond": int(g.get("diamond_count") or 0),
                     "count": 1})
    if not hits:
        return msg
    out = dict(msg)
    out["is_gift"] = True
    out["gifts"] = hits
    out["gift_name"] = hits[0]["name"]
    out["diamond"] = sum(h["diamond"] for h in hits)
    return out


def _recorder():
    rec = _state.get("recorder")
    if rec is None:
        raise HTTPException(status_code=503, detail="录像器未初始化")
    return rec


# ---------------------------------------------------------------- 录像库
# 录像白名单: 只有手动加入这里的直播间才允许录制；监控/关注都不再直接起录。
def _link_anchor(account_id: str, anchor_id: str, nickname: str = "",
                 room_id: str = "", web_rid: str = "") -> None:
    """把主播写进关注表，保证开播检测/监控/历史等直播能力全部可用。"""
    try:
        st = _store()
        st.upsert_followed(account_id, anchor_id, nickname, "", web_rid, True)
        if room_id:
            st.update_followed(account_id, anchor_id, room_id=str(room_id))
    except Exception:                                # noqa: BLE001
        pass


async def _anchor_live_room(account_id: str, anchor_id: str) -> tuple:
    """用 uid 查一次开播状态，返回 ``(live, room_id)``。"""
    try:
        from .accounts import client_for
        from .live_follow import _parse_live
        client, acct = client_for(account_id)
        try:
            resp = await asyncio.to_thread(
                livemod.user_live_status, client, acct, str(anchor_id))
        finally:
            try:
                client.close()
            except Exception:                        # noqa: BLE001
                pass
        live, rid, _err = _parse_live(resp, str(anchor_id))
        return bool(live), str(rid or "")
    except Exception:                                # noqa: BLE001
        return False, ""


# ===========================================================================
# 商业推广广告位与自营优选商品库 (2026-11-04)
# ===========================================================================

@app.get("/api/mall/config")
async def get_mall_config() -> Dict[str, Any]:
    """获取自营优选与商业推广全局配置（总开关、TG联系方式、扫码图）。"""
    st = _store()
    u = get_current_user()
    is_admin = (u.get("role") == "admin")
    cfg = st.get_mall_config()
    return {"ok": True, "config": cfg, "is_admin": is_admin}


@app.post("/api/mall/config")
async def set_mall_config(body: Dict[str, Any]) -> Dict[str, Any]:
    """修改自营优选与商业推广全局配置（系统管理员特权）。"""
    u = get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权修改自营商城与联系配置")

    st = _store()
    updated = st.set_mall_config(body)
    return {"ok": True, "config": updated}


@app.get("/api/ads/slots")
async def list_ad_slots(enabled_only: bool = True) -> Dict[str, Any]:
    """获取广告位配置列表（公开接口，未传 Token 或普通用户仅展示启用中展位）。"""
    st = _store()
    u = get_current_user()
    is_admin = (u.get("role") == "admin")
    cfg = st.get_mall_config()
    mall_enabled = bool(cfg.get("mall_enabled", True))

    if not mall_enabled and not is_admin:
        return {"ok": True, "slots": [], "mall_enabled": False, "is_admin": False}

    slots = st.list_ad_slots(enabled_only=(enabled_only and not is_admin))
    return {"ok": True, "slots": slots, "is_admin": is_admin, "mall_enabled": mall_enabled, "config": cfg}


@app.get("/api/ads/slots/{slot_id}")
async def get_ad_slot(slot_id: str) -> Dict[str, Any]:
    """获取指定广告位内容。"""
    st = _store()
    slot = st.get_ad_slot(slot_id)
    if not slot:
        raise HTTPException(status_code=404, detail="广告展位不存在")
    return {"ok": True, "slot": slot}


@app.post("/api/ads/slots")
async def upsert_ad_slot(body: Dict[str, Any]) -> Dict[str, Any]:
    """新增或更新广告位配置（管理员独享特权）。"""
    u = get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权配置商业广告位")

    slot_id = str(body.get("slot_id") or "").strip()
    title = str(body.get("title") or "").strip()
    if not slot_id or not title:
        raise HTTPException(status_code=400, detail="广告位标识 (slot_id) 与广告标题 (title) 为必填项")

    subtitle = str(body.get("subtitle") or "").strip()
    badge = str(body.get("badge") or "商业推广").strip()
    image_url = str(body.get("image_url") or "").strip()
    link_url = str(body.get("link_url") or "").strip()
    button_text = str(body.get("button_text") or "了解详情 ↗").strip()
    enabled = 1 if _as_bool_or_400(body.get("enabled"), "enabled", True) else 0
    sort_order = int(body.get("sort_order") or 0)

    st = _store()
    st.upsert_ad_slot(
        slot_id=slot_id,
        title=title,
        subtitle=subtitle,
        badge=badge,
        image_url=image_url,
        link_url=link_url,
        button_text=button_text,
        enabled=enabled,
        sort_order=sort_order,
    )
    return {"ok": True, "slot": st.get_ad_slot(slot_id)}


@app.delete("/api/ads/slots/{slot_id}")
async def delete_ad_slot(slot_id: str) -> Dict[str, Any]:
    """删除指定广告位（管理员独享特权）。"""
    u = get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权删除商业广告位")

    st = _store()
    n = st.delete_ad_slot(slot_id)
    if n == 0:
        raise HTTPException(status_code=404, detail="未找到要删除的广告位")
    return {"ok": True, "deleted": slot_id}


@app.get("/api/self_products")
async def list_self_products(
    category: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    include_all: bool = False,
) -> Dict[str, Any]:
    """获取自营优选商品列表（支持分类、关键字搜索；普通用户默认只返回上架中商品）。"""
    st = _store()
    u = get_current_user()
    is_admin = (u.get("role") == "admin")
    cfg = st.get_mall_config()
    mall_enabled = bool(cfg.get("mall_enabled", True))

    if not mall_enabled and not is_admin:
        return {
            "ok": True,
            "total": 0,
            "products": [],
            "limit": limit,
            "offset": offset,
            "mall_enabled": False,
            "is_admin": False,
            "config": cfg,
        }

    enabled_only = not (is_admin and include_all)
    limit = max(1, min(limit, 200))
    offset = max(0, offset)

    products = st.list_self_products(
        enabled_only=enabled_only,
        category=category,
        search=search,
        limit=limit,
        offset=offset,
    )
    total = st.count_self_products(
        enabled_only=enabled_only,
        category=category,
        search=search,
    )
    return {
        "ok": True,
        "total": total,
        "products": products,
        "limit": limit,
        "offset": offset,
        "mall_enabled": mall_enabled,
        "is_admin": is_admin,
        "config": cfg,
    }


@app.get("/api/self_products/{product_id}")
async def get_self_product(product_id: int) -> Dict[str, Any]:
    """获取指定自营商品详情。"""
    st = _store()
    prod = st.get_self_product(product_id)
    if not prod:
        raise HTTPException(status_code=404, detail="未找到该自营商品")
    return {"ok": True, "product": prod}


@app.post("/api/self_products")
async def upsert_self_product(body: Dict[str, Any]) -> Dict[str, Any]:
    """新增或更新自营商品信息（管理员独享特权）。"""
    u = get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权上架与维护自营商品")

    title = str(body.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="商品标题为必填项")

    st = _store()
    pid = st.upsert_self_product(body)
    saved = st.get_self_product(pid)
    return {"ok": True, "id": pid, "product": saved}


@app.delete("/api/self_products/{product_id}")
async def delete_self_product(product_id: int) -> Dict[str, Any]:
    """下架/删除自营商品（管理员独享特权）。"""
    u = get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权下架/删除自营商品")

    st = _store()
    n = st.delete_self_product(product_id)
    if n == 0:
        raise HTTPException(status_code=404, detail="商品不存在或已删除")
    return {"ok": True, "deleted_id": product_id}




# ===========================================================================
# 指定第三方商家对接: 16688 开放平台插件与管理接口 (2026-11-04)
# ===========================================================================
from .merchant_16688 import Client16688, DEFAULT_GATEWAY

def _get_16688_client(override_cfg: Optional[Dict[str, Any]] = None) -> Client16688:
    st = _store()
    cfg = st.get_setting("plugin_config.merchant.16688", {}) or {}
    if override_cfg:
        cfg = {**cfg, **override_cfg}
    gw = cfg.get("gateway_url") or DEFAULT_GATEWAY
    app_id = cfg.get("app_id") or ""
    secret = cfg.get("secret") or ""
    return Client16688(gateway_url=gw, app_id=app_id, secret=secret)


@app.get("/api/merchant/16688/config")
async def get_16688_config() -> Dict[str, Any]:
    """获取 16688 商家对接网关地址与凭证配置（管理员特权）。"""
    u = get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权查看商家对接配置")

    st = _store()
    cfg = st.get_setting("plugin_config.merchant.16688", {}) or {}
    gw = cfg.get("gateway_url") or DEFAULT_GATEWAY
    app_id = cfg.get("app_id") or ""
    secret = cfg.get("secret") or ""
    enabled = bool(cfg.get("enabled", 1))

    pm = _state.get("plugin_manager")
    rec = pm.records.get("merchant.16688") if pm else None
    plugin_info = {
        "installed": bool(rec),
        "state": rec.state if rec else "not_installed",
        "name": (rec.manifest.get("name") if rec and rec.manifest else "16688 商家与自动供货对接"),
        "version": (rec.manifest.get("version") if rec and rec.manifest else "1.0.0"),
    }

    return {
        "ok": True,
        "config": {
            "gateway_url": gw,
            "app_id": app_id,
            "secret": secret,
            "enabled": enabled,
            "is_configured": bool(app_id and secret),
        },
        "plugin": plugin_info,
    }


@app.post("/api/merchant/16688/config")
async def save_16688_config(body: Dict[str, Any]) -> Dict[str, Any]:
    """保存 16688 商家对接网关地址、app_id与secret（管理员特权，插件形式同步生效）。"""
    u = get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权修改商家对接配置")

    st = _store()
    cur = st.get_setting("plugin_config.merchant.16688", {}) or {}
    updated = {
        **cur,
        "gateway_url": (body.get("gateway_url") or DEFAULT_GATEWAY).strip(),
        "app_id": (body.get("app_id") or "").strip(),
        "secret": (body.get("secret") or "").strip(),
        "enabled": 1 if _as_bool_or_400(body.get("enabled"), "enabled", True) else 0,
    }

    # 1. 存入 store settings 表
    await st.set_setting("plugin_config.merchant.16688", updated)

    # 2. 如果 settings 包装层存在，同步落库并通知热更新
    try:
        sg = _settings()
        if sg:
            await sg.set("plugin_config.merchant.16688", updated, by="merchant-config:16688")
    except Exception:
        pass

    # 3. 同步至插件实例运行时上下文
    pm = _state.get("plugin_manager")
    if pm:
        rec = pm.records.get("merchant.16688")
        if rec and rec.ctx:
            rec.ctx.config = dict(updated)

    return {"ok": True, "config": updated}


@app.post("/api/merchant/16688/test")
async def test_16688_connection(body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """测试 16688 网关与 HMAC-SHA256 签名鉴权连通性（管理员特权）。"""
    u = get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权执行连通性探测")

    client = _get_16688_client(override_cfg=body)
    res = client.test_connection()
    return res


@app.get("/api/merchant/16688/balance")
async def get_16688_balance() -> Dict[str, Any]:
    """实时查询 16688 商户可用运营钱包余额。"""
    u = get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权查询商户余额")

    client = _get_16688_client()
    return client.get_balance()


@app.get("/api/merchant/16688/goods")
async def get_16688_goods(
    page_no: int = 1,
    page_size: int = 20,
    keywords: str = "",
    source: str = "",
) -> Dict[str, Any]:
    """查询 16688 供货商品列表。"""
    u = get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权检索商家商品")

    client = _get_16688_client()
    return client.get_goods_list(page_no=page_no, page_size=page_size, keywords=keywords, source=source)


@app.post("/api/merchant/16688/sync_to_mall")
async def sync_16688_to_mall(body: Dict[str, Any]) -> Dict[str, Any]:
    """一键将 16688 货源商品上架导入到自营优选商城中（发货类型自动设为自动发卡/提卡，对接平台标记为16688）。"""
    u = get_current_user()
    if u.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅系统管理员有权导入货源商品")

    goods_no = body.get("goods_no")
    if not goods_no:
        raise HTTPException(status_code=400, detail="必须提供 16688 商品编号 goods_no")

    client = _get_16688_client()
    detail_res = client.get_goods_detail(goods_no)
    goods_info = detail_res.get("data") or {}

    title = body.get("title") or goods_info.get("name") or f"16688 优质货源商品 #{goods_no}"
    price = float(body.get("price") or goods_info.get("price") or 99.0)
    market_price = float(body.get("market_price") or (price * 1.5))
    cover = goods_info.get("image") or body.get("cover_url") or "https://images.unsplash.com/photo-1542744094-3a3172722180?w=600&auto=format&fit=crop&q=80"
    stock = int(goods_info.get("available_quantity") or 999)

    product_payload = {
        "product_id": f"16688_{goods_no}",
        "title": title,
        "category": "数字资产",
        "sub_category": "16688货源",
        "price": price,
        "market_price": market_price,
        "cover_url": cover,
        "sales_count": int(goods_info.get("sales_count") or 100),
        "stock": stock,
        "tags": ["16688供货", "自动发卡", "秒级提卡"],
        "badge": "官方货源",
        "detail_desc": goods_info.get("description") or f"16688 官方货源直供商品 (商品编号: {goods_no})，支持自动秒级发卡兑换。",
        "buy_url": "https://t.me/suimigg",
        "delivery_type": "auto_faka",
        "delivery_note": "16688 开放平台直连 · 下单全自动秒级提卡",
        "platform": "16688商家供货",
        "contact_tg": "@suimigg",
        "enabled": 1,
        "sort_order": 90,
    }

    st = _store()
    pid = st.upsert_self_product(product_payload)
    saved = st.get_self_product(pid)
    return {"ok": True, "id": pid, "product": saved}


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


# ---------------------------------------------------------------------------
# 官方验证页与代理路由（挂在主服务端口，无跨域/无独立端口防火墙问题）
# ---------------------------------------------------------------------------
@app.get("/verify-official", include_in_schema=False)
@app.get("/verify-official/", include_in_schema=False)
async def verify_official_page_html(request: Request) -> Any:
    token = request.query_params.get("token") or ""
    from . import verify_official as vo
    ov = vo.get_by_token(token)
    if not ov or not ov.host:
        return HTMLResponse(
            "<!doctype html><html><head><meta charset='utf-8'></head>"
            "<body style='font-family:sans-serif;padding:40px;text-align:center'>"
            "<h2>验证会话不存在或已过期</h2><p>请返回控制台重新点击「官方验证」。</p>"
            "</body></html>", status_code=403)
    from . import second_verify as sv
    html = sv.render_page(ov.host.boot, token)
    return HTMLResponse(
        html,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.post("/__ucall", include_in_schema=False)
@app.post("/verify-official/__ucall", include_in_schema=False)
async def verify_official_ucall_api(request: Request) -> Any:
    token = request.query_params.get("token") or ""
    from . import verify_official as vo
    ov = vo.get_by_token(token)
    if not ov or not ov.host:
        return JSONResponse({"error": "验证会话不存在或已过期"}, status_code=403)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    try:
        res = ov.host.proxy(payload)
        return JSONResponse(res)
    except Exception as exc:
        return JSONResponse({"error": f"{type(exc).__name__}: {str(exc)[:200]}"})


@app.post("/__complete", include_in_schema=False)
@app.post("/verify-official/__complete", include_in_schema=False)
async def verify_official_complete_api(request: Request) -> Any:
    token = request.query_params.get("token") or ""
    from . import verify_official as vo
    ov = vo.get_by_token(token)
    if not ov or not ov.host:
        return JSONResponse({"error": "验证会话不存在或已过期"}, status_code=403)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    ov.host.finish(payload.get("result") or {})
    return JSONResponse({"ok": True})


@app.post("/__cancel", include_in_schema=False)
@app.post("/verify-official/__cancel", include_in_schema=False)
async def verify_official_cancel_api(request: Request) -> Any:
    token = request.query_params.get("token") or ""
    from . import verify_official as vo
    ov = vo.get_by_token(token)
    if not ov or not ov.host:
        return JSONResponse({"error": "验证会话不存在或已过期"}, status_code=403)
    ov.host.cancel("用户关闭了安全验证")
    return JSONResponse({"ok": True})


@app.get("/verify-official/assets/{name:path}", include_in_schema=False)
async def verify_official_asset(name: str) -> Any:
    # SEC-13: 对 URL 编码与相对路径规范化校验，杜绝静态资源目录穿越
    from .second_verify import ASSET_DIR
    import urllib.parse
    decoded_name = urllib.parse.unquote(name)
    base_dir = ASSET_DIR.resolve()
    target = (base_dir / decoded_name).resolve()
    try:
        target.relative_to(base_dir)
    except ValueError:
        raise HTTPException(status_code=403, detail="非法资源路径")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    ctype = "application/javascript" if target.name.endswith(".js") else "application/octet-stream"
    return FileResponse(target, media_type=ctype)


def _require_slider_user(request: Request) -> Dict[str, Any]:
    """CRIT-02: 滑块验证 API 强制登录校验，严禁匿名调用。"""
    u = _current_user(request)
    uid = str((u or {}).get("id") or "").strip()
    role = str((u or {}).get("role") or "").strip().lower()
    if not uid or role == "anonymous":
        raise HTTPException(status_code=401, detail="需要登录")
    return u


def _assert_slider_session_owner(sess: Any, u: Dict[str, Any]) -> None:
    """CRIT-02: 仅允许会话创建者或管理员查询/提交滑块验证会话。"""
    if (u or {}).get("role") == "admin":
        return
    uid = str((u or {}).get("id") or "").strip()
    sess_owner = str(getattr(sess, "owner_id", "") or "").strip()
    if not uid or not sess_owner or sess_owner != uid:
        raise HTTPException(status_code=403, detail="无权访问其他用户的验证会话")


@app.post("/api/verify/slider/start")
async def verify_slider_start(request: Request, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    u = _require_slider_user(request)
    uid = str(u["id"]).strip()
    is_admin = (u.get("role") == "admin")
    body = body or {}
    account_id = str(body.get("account_id") or "").strip()
    scene = str(body.get("scene") or "search")
    if account_id:
        acct = _verify_account_owner(account_id, request)
        account_id = acct.account_id
    else:
        acct = store().default(owner_id=uid, is_admin=is_admin)
        account_id = acct.account_id if acct is not None else ""
    from . import verify_official as vo
    sess = vo.SliderVerifySession(
        account_id=account_id,
        scene=scene,
        owner_id=uid,
        is_admin=is_admin,
    )
    sess.start()
    token = sess.session_token
    public_url = f"/verify-official/?token={token}"
    return {
        "ok": True,
        "token": token,
        "url": public_url,
        "account_id": sess.account_id,
    }


@app.get("/api/verify/slider/poll")
async def verify_slider_poll(request: Request, token: str = "") -> Dict[str, Any]:
    u = _require_slider_user(request)
    if not token:
        raise HTTPException(status_code=400, detail="token 必填")
    from . import verify_official as vo
    sess = vo.get_by_token(token)
    if not sess:
        raise HTTPException(status_code=404, detail="验证会话不存在或已过期")
    _assert_slider_session_owner(sess, u)
    return {"ok": True, **sess.poll()}


@app.post("/api/verify/slider/complete")
async def verify_slider_complete(request: Request, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    u = _require_slider_user(request)
    body = body or {}
    token = str(body.get("token") or "")
    if not token:
        raise HTTPException(status_code=400, detail="token 必填")
    from . import verify_official as vo
    sess = vo.get_by_token(token)
    if not sess:
        raise HTTPException(status_code=404, detail="验证会话不存在或已过期")
    _assert_slider_session_owner(sess, u)
    sess.finish(body.get("result") or {"fp": body.get("fp")})
    return {"ok": True, "fp": sess.fp, "status": sess.status}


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


def _le_cfg(group: str) -> Dict[str, Any]:
    return livemod.live_cfg(_settings().get, group)


def _le_cfg_effective(group: str) -> Dict[str, Any]:
    """出口有效配置：自动私信默认关闭 + dry_run（不改 live.py 默认表）。"""
    cfg = dict(_le_cfg(group))
    if group != "autodm":
        return cfg
    try:
        raw_enabled = _settings().get("live.autodm.enabled", None)
        raw_dry = _settings().get("live.autodm.dry_run", None)
    except Exception:                                       # noqa: BLE001
        raw_enabled, raw_dry = None, None
    cfg["enabled"] = bool(raw_enabled) if raw_enabled is not None else False
    cfg["dry_run"] = bool(raw_dry) if raw_dry is not None else True
    return cfg


def _le_should_log(key: str, min_gap: float) -> bool:
    """同 key 同间隔只允许写一条 (审计节流)。"""
    memo = _LE_STATE["memo"]
    now = time.time()
    try:
        prev = float(memo.get(key) or 0.0)
    except (TypeError, ValueError):
        prev = 0.0
    if now - prev < max(0.0, min_gap):
        return False
    memo[key] = now
    return True


def _le_managers_rooms() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen = set()
    for mgr in all_managers():
        acct_id = str(getattr(mgr, "account_id", "") or "")
        for room_id, rc in list(getattr(mgr, "rooms", {}).items()):
            key = (acct_id, str(room_id))
            if key in seen:
                continue
            seen.add(key)
            out.append({"mgr": mgr, "rc": rc, "account_id": acct_id,
                        "room_id": str(room_id)})
    return out


async def _le_wa(mgr: Any) -> Any:
    """给引擎一个 (按账号缓存的) WebcastAsync 通道, 带账号限流器。"""
    key = "wa:%s" % (getattr(mgr, "account_id", "") or "")
    wa = _LE_STATE["memo"].get(key)
    if wa is None:
        limiter = None
        try:
            limiter = await mgr.sup.limiters.get(
                getattr(mgr, "account_id", "") or "")
        except Exception:                                   # noqa: BLE001
            limiter = None
        wa = wamod.make(mgr.client, mgr.acct, http=mgr.http, limiter=limiter)
        _LE_STATE["memo"][key] = wa
    return wa


def _le_rights_data(r: Any) -> Dict[str, Any]:
    """check_user_right 响应 -> lottery_info/user_condition 数据体。
    兼容两种形态: wa (原始含 data) 与 livemod (lottery + my_rights 槽位)。"""
    if not isinstance(r, dict) or not r.get("ok"):
        return {}
    data = r.get("data")
    if isinstance(data, dict):
        return data
    mr = r.get("my_rights") or {}
    if isinstance(mr, dict):
        return {
            "lottery_info": r.get("lottery") or {},
            "user_condition": mr.get("user_condition") or {},
            "candidate_user_num": mr.get("candidate_user_num"),
            "has_wish_gift": mr.get("has_wish_gift"),
            "hit_black_list": mr.get("hit_black_list")}
    return {}


def _le_meta(r: Any) -> Dict[str, Any]:
    if not isinstance(r, dict):
        return {}
    keys = ("ok", "method", "status_code", "get_status_code",
            "post_status_code", "verdict", "post_verdict", "http", "error")
    return {k: r.get(k) for k in keys if r.get(k) is not None}


# --------------------------------------------------------------------- R7
async def _le_refresh_moderators(room_id: str, account_id: str = "",
                                 wa: Any = None) -> Dict[str, Any]:
    """room_info 实测身份字段 -> live_moderators; 失败时 room_samples 推断层。

    WS 通道不解析房管/进出场消息 (collector 只收 chat + lucky box),
    所以蹲点端点只有 room_info(info_by_scene) 的 admin_user_ids /
    fans_group_admin_user_ids —— api._slim_room 早已消费同字段, 是仓库里
    唯一实测的房管数据源。room_info 拿不到时用 collector 已知的 anchor_id
    兜底 (inferred=1, 只保证主播身份, 绝不推断房管)。
    """
    st = _store()
    data: Dict[str, Any] = {}
    note = ""
    if wa is not None:
        try:
            r = await wa.room_info(str(room_id), timeout=15.0)
            data = (r.get("data") or {}) if (r.get("ok") and
                                             isinstance(r.get("data"), dict)) else {}
        except Exception as exc:                            # noqa: BLE001
            note = "room_info_error:%s:%s" % (
                type(exc).__name__, str(exc)[:120])
    else:
        loop = asyncio.get_running_loop()
        try:
            c, a = client_for(account_id or None)
            r = await loop.run_in_executor(
                None, lambda: livemod.room_info(c, a, str(room_id)))
            data = (r.get("data") or {}) if (r.get("ok") and
                                             isinstance(r.get("data"), dict)) else {}
        except Exception as exc:                            # noqa: BLE001
            note = "room_info_error:%s:%s" % (
                type(exc).__name__, str(exc)[:160])
    rows = livemod.moderator_rows_from_roominfo(data)
    fallback = False
    if not rows:
        try:
            srow = st.query_one(
                "SELECT anchor_id, anchor_name FROM room_samples"
                " WHERE room_id=? AND COALESCE(anchor_id,'')<>''" +
                (" AND account_id=?" if account_id else "") +
                " ORDER BY ts DESC LIMIT 1",
                tuple([str(room_id)] + ([str(account_id)] if account_id else [])))
        except Exception:                                   # noqa: BLE001
            srow = None
        if srow and srow.get("anchor_id"):
            fallback = True
            rows = [{
                "user_id": str(srow["anchor_id"]), "role": "anchor",
                "nickname": srow.get("anchor_name"),
                "source": "room_samples.anchor_id(推断; WS 通道不解析房管消息)",
                "inferred": 1,
                "evidence": {"room_id": str(room_id),
                             "sample_ts": srow.get("ts")}}]
    if rows:
        await st.upsert_moderators(str(room_id), rows,
                                   account_id=str(account_id or ""))
    return {"user_count": len(rows), "fallback": fallback,
            "room_info_ok": bool(data), "note": note,
            "source": ("room_info.owner_user_id/admin_user_ids"
                       if not fallback else "room_samples.anchor_id(推断)")}


# --------------------------------------------------------------------- R9
async def _le_lottery_step(rc: Any, account_id: str) -> Dict[str, Any]:
    """引擎步: check_user_right -> 纯判定 -> (可选) 参与 + 审计。"""
    st = _store()
    room_id = str(rc.room_id)
    lot = str(rc.lottery_id or "")
    lcfg = _le_cfg("lottery")
    if not lot:
        return {"decision": "skip:no_lottery_id"}
    wa = await _le_wa(rc.mgr)
    try:
        r = await wa.lottery_rights(room_id, lot, str(rc.anchor_id or ""))
    except Exception as exc:                                # noqa: BLE001
        r = {"ok": False,
             "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
    data = _le_rights_data(r)
    last = st.lottery_last_log(account_id, room_id, lot) or {}

    def _row(decision: str, reasons: List[str], gathers: Dict[str, Any] = None,
             status_code: Any = None) -> Dict[str, Any]:
        return {"account_id": account_id, "room_id": room_id,
                "lottery_id": lot, "decision": decision,
                "reasons": [str(x) for x in (reasons or [])[:12]],
                "gathers": gathers or {}, "ts": time.time(),
                "status_code": status_code}

    if not data:
        # HTTP 200 + ok 也可能空壳 (43913 服务端业务码坑, live.py L494 实测)
        reasons = [json.dumps(_le_meta(r), ensure_ascii=False, default=str)[:500]]
        if str(last.get("decision") or "") != "blocked:no_data" or \
                _le_should_log("le_lot_blocked:%s" % lot, 600.0):
            await st.write_lottery_log(_row(
                "blocked:no_data", reasons, {"meta": _le_meta(r)},
                (r or {}).get("status_code")))
        return {"decision": "blocked:no_data",
                "status_code": (r or {}).get("status_code")}
    flat = livemod.lottery_decode(data)
    already = str(last.get("decision") or "") in ("joined", "join_attempted")
    dec = livemod.lottery_decide(
        flat, monitor_grace_s=float(lcfg.get("monitor_grace_s") or 420.0),
        already_joined=already)
    decision = dec["decision"]
    reasons = dec["reasons"]
    status_code = (r or {}).get("status_code")
    if decision == "join_allowed":
        if not lcfg.get("enabled"):
            decision = "pending:master_off"
            reasons.append("live.lottery.enabled=False -> 只审计不参与 (开关可在面板打开)")
        elif not bool(_settings().get("security.allow_write", False)):
            decision = "pending:allow_write_off"
            reasons.append("security.allow_write=False -> 不参与")
        else:
            loop = asyncio.get_running_loop()
            try:
                res = await loop.run_in_executor(
                    None, lambda: livemod.lottery_record(
                        rc.mgr.client, rc.mgr.acct, room_id, lot,
                        str(rc.anchor_id or "")))
            except Exception as exc:                        # noqa: BLE001
                res = {"ok": False,
                       "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}
            reasons.append("lottery_record: " + json.dumps(
                _le_meta(res), ensure_ascii=False, default=str)[:400])
            decision = "joined" if res.get("ok") else "join_attempted"
    fresh = str(last.get("decision") or "") != decision
    if fresh or _le_should_log("le_lot:%s:%s" % (lot, decision), 600.0):
        await st.write_lottery_log(_row(
            decision, reasons,
            {"flat": flat, "meta": _le_meta(r)}, status_code))
    return {"decision": decision, "lottery_id": lot,
            "draw_time": flat.get("draw_time"), "status_code": status_code}


# --------------------------------------------------------------------- R1
async def _le_autodm_send(mgr: Any, account_id: str,
                          d: Dict[str, Any]) -> Dict[str, str]:
    """真实发送 (仅引擎; master ON + 闸门全开才会到这里)。

    链路与 api.im_send_to_uid 相同: IMClient.resolve_conversation(peer,
    create=False) -> IMSender.send_text(dry_run=False, confirm=True,
    auto_ticket=False)。会话解析失败的账号消耗 0 次配额 (skipped 不计次)。
    """
    from .im import IMClient
    from .im_send import IMSender, SendBlocked, SendError

    acct = mgr.acct
    peer = str(d.get("user_id") or "")
    text = str(d.get("text") or "")
    try:
        cookies, uid = _im_account_cookies(acct)
        if not uid:
            return {"decision": "failed", "reason": "account_no_uid"}
        async with IMClient(cookies, uid) as ic:
            conv = await ic.resolve_conversation(peer, create=False)
        if not conv.get("ok"):
            return {"decision": "skipped", "reason": "unresolved_conv"}
        sender = IMSender(cookies, uid or str(conv.get("self_uid") or ""),
                          settings_get=lambda p, dv=None:
                              _settings().get(p, dv),
                          audit=None, account_id=str(account_id or ""))
        rr = await sender.send_text(
            peer_uid=peer, text=text,
            conversation_id_=conv["conversation_id"],
            ticket=conv["ticket"],
            conversation_short_id=conv["conversation_short_id"],
            dry_run=False, confirm=True, auto_ticket=False)
        if rr.get("ok"):
            return {"decision": "sent", "reason": "sent:%s" %
                    str(rr.get("message_id") or "")[:48]}
        return {"decision": "failed", "reason": "send_not_ok"}
    except SendBlocked as e:
        return {"decision": "skipped", "reason": "gate:%s" %
                (getattr(e, "layer", "") or "send_gate")}
    except SendError as e:
        return {"decision": "failed", "reason": "send_error:%s" %
                str(e)[:120]}
    except Exception as e:                                  # noqa: BLE001
        return {"decision": "failed", "reason": "%s:%s" %
                (type(e).__name__, str(e)[:120])}


async def _le_autodm_step(rc: Any, account_id: str,
                          acfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """引擎步: 发言榜 -> 决策 -> (would_send 时) 真发送 + 逐条审计。"""
    st = _store()
    room_id = str(rc.room_id)
    acct_id = str(account_id or "")
    rows = livemod.hot_speaker_rows(
        st, room_id, minutes=int(acfg.get("window_minutes") or 30),
        limit=50, account_id=acct_id)
    if not rows:
        return []
    mods: Dict[str, str] = {}
    try:
        for m in st.live_moderators_list(room_id, acct_id):
            mods.setdefault(str(m["user_id"]), str(m["role"]))
    except Exception:                                       # noqa: BLE001
        mods = {}
    threshold = max(1, int(acfg.get("threshold") or 3))
    cand = [r for r in rows
            if int(r.get("speech") or 0) >= threshold]
    if not cand:
        return []
    act = {str(r["user_id"]) for r in cand
           if st.autodm_actioned(acct_id, room_id, str(r["user_id"]))}
    sent_hr = st.autodm_sent_recent(acct_id, 60)
    decisions = livemod.auto_dm_decide(
        cand, cfg=acfg, room_id=room_id,
        anchor_id=str(rc.anchor_id or ""),
        anchor_name=str(rc.anchor_name or ""), moderators=mods,
        actioned=act, sent_last_hour=sent_hr)
    logs: List[Dict[str, Any]] = []
    for d in decisions:
        item = {"account_id": acct_id, "room_id": room_id,
                "user_id": d["user_id"], "nickname": d.get("nickname"),
                "speech_count": d.get("speech_count"),
                "threshold": d.get("threshold"), "ts": time.time()}
        if d["decision"] == "would_send":
            item["text_preview"] = d.get("text")
            res = await _le_autodm_send(rc.mgr, acct_id, d)
            item["decision"] = res["decision"]
            item["reason"] = res["reason"]
        else:
            item["decision"] = "skipped"
            item["reason"] = d.get("reason")
        try:
            await st.write_autodm_log(item)
        except Exception:                                   # noqa: BLE001
            pass
        logs.append(item)
    return logs


# ------------------------------------------------------------------ 引擎心跳
async def _le_room_tick(item: Dict[str, Any]) -> Dict[str, Any]:
    mgr, rc = item["mgr"], item["rc"]
    account_id, room_id = str(item["account_id"] or ""), str(item["room_id"])
    st = _store()
    memo = _LE_STATE["rooms"].setdefault(
        room_id, {"room_id": room_id, "account_id": account_id})
    now = time.time()
    live_now = rc.room_status in (None, 2)
    # ---- R5 礼物流水 (任何状态都收, 断点游标续扫)
    if bool(_le_cfg("gifts").get("enabled", True)):
        try:
            catalog = await rc.gift_catalog()
            if not (catalog or {}).get("trigger_word_map"):
                catalog = None
            res = await livemod.gift_ingest_scan(
                st, room_id, account_id, catalog,
                max_rows=int(_le_cfg("engine").get(
                    "gift_ingest_max_rows") or 400))
            memo.update(gift_ts=now, gift_last=res)
        except Exception as exc:                            # noqa: BLE001
            memo["err_gift"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
    if not live_now:
        return {"room_id": room_id, "live_now": False}
    # ---- R7 房管阵容 (长周期刷新)
    ecfg = _le_cfg("engine")
    if now - float(memo.get("mod_ts") or 0.0) >= \
            float(ecfg.get("moderators_refresh_s") or 300.0):
        try:
            wa = await _le_wa(mgr)
            res = await _le_refresh_moderators(room_id, account_id, wa=wa)
            memo.update(mod_ts=now, mod_last=res)
        except Exception as exc:                            # noqa: BLE001
            memo["err_mod"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
    # ---- R9 福袋资格
    if rc.lottery_id:
        if now - float(memo.get("lot_ts") or 0.0) >= \
                float(_le_cfg("lottery").get("interval_s") or 60.0):
            memo["lot_ts"] = now
            try:
                memo["lot_last"] = await _le_lottery_step(rc, account_id)
            except Exception as exc:                        # noqa: BLE001
                memo["err_lot"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
    # ---- R1 自动私信
    acfg = _le_cfg_effective("autodm")
    if acfg.get("enabled") and not bool(acfg.get("dry_run", True)):
        if now - float(memo.get("adm_ts") or 0.0) >= 15.0:
            memo["adm_ts"] = now
            try:
                logs = await _le_autodm_step(rc, account_id, acfg)
                memo.update(adm_last={"logged": len(logs), "ts": now})
                if logs:
                    memo["adm_logs"] = logs[-5:]
            except Exception as exc:                        # noqa: BLE001
                memo["err_adm"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
    return {"room_id": room_id}


async def _le_engine_loop() -> None:
    while True:
        t0 = time.time()
        try:
            for item in _le_managers_rooms():
                await _le_room_tick(item)
        except asyncio.CancelledError:
            raise
        except Exception as exc:                            # noqa: BLE001
            _LE_STATE["last_error"] = "%s: %s" % (
                type(exc).__name__, str(exc)[:200])
        _LE_STATE["ticks"] = int(_LE_STATE.get("ticks") or 0) + 1
        _LE_STATE["last_tick"] = time.time()
        # 子步骤异常已各自捕获, 心跳间隔按配置, 5-120s 之间兜底
        try:
            await asyncio.sleep(max(3.0, min(
                float(_le_cfg("engine").get("interval_s") or 10.0), 120.0)))
        except asyncio.CancelledError:
            raise


_LE_ORIG_LIFESPAN = app.router.lifespan_context


@asynccontextmanager
async def _le_engine_lifespan(fastapi_app: Any):
    """心跳任务与原 lifespan 并存: 原 lifespan 就绪后启动，并在关闭前干净取消。"""
    async with _LE_ORIG_LIFESPAN(fastapi_app):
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

# ---------------------------------------------------------------- 域路由挂载
# ⚠ 必须在 SPA 兜底注册之后再 include，然后把兜底移到最后：
# Starlette 按注册顺序匹配，/{spa_path:path} 会吞掉之后注册的所有 GET。
from .routes.auth import router as _auth_router
from .routes.im import router as _im_router
from .routes.live import router as _live_router
from .routes.outbound import router as _outbound_router
from .routes.ai_proxies import router as _ai_proxies_router
from .routes.platforms import router as _platforms_router
from .routes.xhs_studio import router as _xhs_studio_router
from .routes.platform_ops import router as _platform_ops_router
from .routes.media_assets import router as _media_assets_router
from .routes.douyin_publish import router as _douyin_publish_router
from .routes.publish_flow import router as _publish_flow_router
from .platforms import get_platform_registry as _get_platform_registry
# 启动时立即引导内置平台适配器与多平台事件命名空间 (douyin/xiaohongshu/bilibili/kuaishou/wechat_channels)
_get_platform_registry()
try:
    from .routes.lead import router as _lead_router
except ModuleNotFoundError as _exc:
    if _exc.name not in ("console.routes.lead", "routes.lead"):
        raise
    _lead_router = None

# FastAPI 0.143 的 include_router 会把 router 收成嵌套 _IncludedRouter，
# app.routes 里只剩一个 path="" 的壳 —— 这里直接把路由对象摊平并入，
# 保持原有的「扁平路由表 + 注册顺序」契约（含 SPA 兜底的位移判断）。
app.router.routes.extend(_auth_router.routes)
app.router.routes.extend(_im_router.routes)
app.router.routes.extend(_live_router.routes)
if _lead_router is not None:
    app.router.routes.extend(_lead_router.routes)
app.router.routes.extend(_outbound_router.routes)
app.router.routes.extend(_ai_proxies_router.routes)
app.router.routes.extend(_platforms_router.routes)
app.router.routes.extend(_xhs_studio_router.routes)
app.router.routes.extend(_platform_ops_router.routes)
app.router.routes.extend(_media_assets_router.routes)
app.router.routes.extend(_douyin_publish_router.routes)
app.router.routes.extend(_publish_flow_router.routes)

_spa_routes = [r for r in app.router.routes
               if getattr(r, "path", "") == "/{spa_path:path}"]
if _spa_routes:
    app.router.routes = ([r for r in app.router.routes if r not in _spa_routes]
                         + _spa_routes)

# 兼容层：tests 与外部直接 apimod.auth_xxx / apimod.PcSessionIn。
from .routes import auth as _auth_routes_mod
from .routes import im as _im_routes_mod
from .routes import live as _live_routes_mod
from .routes import outbound as _outbound_routes_mod
if _lead_router is not None:
    from .routes import lead as _lead_routes_mod
else:
    _lead_routes_mod = None

for _mod in (_auth_routes_mod, _im_routes_mod, _live_routes_mod, _lead_routes_mod, _outbound_routes_mod):
    if _mod is None:
        continue
    for _name in getattr(_mod, "__all__", ()):
        if _name not in globals():
            globals()[_name] = getattr(_mod, _name)





