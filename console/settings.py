# -*- coding: utf-8 -*-
"""P0 地基 2/3: 运行时可热更新的设置中心。

用户要求"动态可控 + 设置面板分类控制", 因此:
* 全部配置落在 SQLite ``settings`` 表, 进程重启后保留;
* ``Settings.get()`` 每次读取都走内存快照, 热更新只需 ``reload()``;
* 按分类组织 (scheduler / room / collection / retention / ai / im /
  plugins / security), 前端设置面板直接按分类渲染;
* 每次变更写入 ``event_log``, 便于审计"谁在什么时候改了什么"。
"""
from __future__ import annotations

import copy
import json
import time
from typing import Any, Dict, List, Optional, Tuple

from .plugin_manifest import PROTECTED_SETTINGS
from .store import Store

CATEGORIES: List[Dict[str, Any]] = [
    {"key": "scheduler", "label": "并发与调度", "desc": "房间并发数、账号限流、重启策略"},
    {"key": "room", "label": "直播间采集", "desc": "轮询间隔、采集内容开关"},
    {"key": "record", "label": "直播录像", "desc": "自动录像、清晰度、10 分钟分段与磁盘保护"},
    {"key": "collection", "label": "批量采集", "desc": "作品抓取深度、分页、续采"},
    {"key": "retention", "label": "数据保留", "desc": "原始数据与聚合数据留存天数"},
    {"key": "ai", "label": "AI 分析", "desc": "模型接入、token 预算、缓存"},
    {"key": "im", "label": "私信自动回复", "desc": "草稿/自动、频率上限、熔断"},
    {"key": "comment_ai", "label": "评论区 AI", "desc": "作品评论自动回复、人设、频率与审核"},
    {"key": "websearch", "label": "联网搜索", "desc": "DuckDuckGo 搜索、缓存与抓取上限"},
    {"key": "plugins", "label": "插件", "desc": "信任模式、市场目录、仓库"},
    {"key": "security", "label": "安全边界", "desc": "写操作总开关、完全信任模式"},
    {"key": "alerts", "label": "告警", "desc": "告警规则、阈值、通知渠道"},
    {"key": "guest", "label": "游客与试用模式", "desc": "免登体验限额、IP+UA+设备指纹综合防刷、游客功能开关"},
]

# 英文标签 (前端 i18n 用; 后端仍以中文为准, 这里只是展示层翻译表)。
CATEGORY_EN: Dict[str, Dict[str, str]] = {
    "scheduler": {"label": "Concurrency & Scheduling",
                  "desc": "Room concurrency, account rate limits, restart policy"},
    "room": {"label": "Live Room Collection",
             "desc": "Polling interval and capture switches"},
    "record": {"label": "Live Recording",
               "desc": "Auto record, quality, 10-min segments, disk guard"},
    "collection": {"label": "Bulk Collection",
                   "desc": "Work fetch depth, paging, resume"},
    "retention": {"label": "Data Retention",
                  "desc": "How long raw and aggregated rows are kept"},
    "ai": {"label": "AI Analysis",
           "desc": "Model access, token budget, caching"},
    "im": {"label": "Auto Reply (DM)",
           "desc": "Draft/auto modes, rate caps, circuit breaker"},
    "comment_ai": {"label": "Comment AI",
                   "desc": "Auto reply on own works, persona, rate caps, review"},
    "websearch": {"label": "Web Search",
                  "desc": "DuckDuckGo search, cache and fetch limits"},
    "plugins": {"label": "Plugins",
                "desc": "Trust mode, marketplace, repository"},
    "security": {"label": "Security Boundaries",
                 "desc": "Write switch and full-trust mode"},
    "alerts": {"label": "Alerts",
               "desc": "Alert rules, thresholds, notification channels"},
    "guest": {"label": "Guest & Trial Mode",
              "desc": "Trial quotas, IP+UA+device fingerprint anti-abuse, guest switches"},
}

DEFAULTS: Dict[str, Any] = {
    "scheduler": {
        "max_rooms": 20,
        "max_concurrent": 8,
        "per_account_qps": 2.0,
        "restart_backoff_base": 5.0,
        "restart_backoff_max": 300.0,
        "max_restarts_per_hour": 20,
        "queue_maxsize": 5000,
        "queue_overflow": "drop_oldest",   # drop_oldest | block
    },
    "room": {
        "poll_interval_s": 10.0,
        "chat_window_s": 15.0,
        "capture_danmaku": True,
        # HTTP preview 的 uid/昵称被脱敏; 开启后额外用无头浏览器监听
        # webcast WebSocket, 获取真实 uid/sec_uid 供高频发言榜与批量私信。
        "capture_ws_chat": True,
        # 2026-10-20 实测: WS offer 房间较少 user.f2 数字 uid 而只给
        # f1/f2 低置信度字段 (如 长安浥 直播间), 这类房间默认丢弃 row;
        # 加进列表可把低置信度 uid 也落库 (真实用户提供手工排查).
        "ws_real_uid_rooms": ["7698038577816800041",
                              "7698634242217397046"],
        "capture_gift": True,
        "capture_rank": True,
        "capture_lottery": True,
        "capture_roominfo": True,
        # 累计点赞: room_info 恒为 0, 需额外打 /webcast/room/enter/ (72 KB/次)。
        # 房间多(>10)时建议关掉, 改用 interface 的 like_count 缓存。
        "capture_like": True,
        "rank_types": ["30"],
        "persist_samples": True,
        # 服务启动时自动恢复的默认监控房间 (room_id 字符串数组)。
        # 由 /api/collector/default_rooms 读写; 保存后立即生效。
        "default_rooms": [],
        # 稳定性: 连续失败达到该次数就重建客户端并重启采集任务。
        "error_threshold": 5,
        # 稳定性: 直播中房间超过该秒数没有有效数据, 触发一次自愈
        # (重新拉 room_info + 重置 chat 游标)。
        "stale_timeout_s": 300.0,
    },
    "record": {
        # 默认不自动录像：只认用户手动启动 (页面「全部录制」或手动指定房间)。
        # 打开后，加入「采集房间」监控即自动录制。
        "auto": False,
        # 同时录制上限：实测原画约 7.7 Mbps / 3.4 GB 每小时，默认 8 路。
        "max_concurrent": 8,
        # FULL_HD1=原画, HD1=高清, SD1/SD2=标清。
        "resolution": "FULL_HD1",
        # 单段时长 (秒)，默认 10 分钟。
        "segment_s": 600,
        # 存放目录 (相对项目运行目录; 支持绝对路径)。
        "dir": "视频",
        # 保留音轨。
        "audio": True,
        # 剩余磁盘低于该值 (GB) 时自动停止全部录制并记事件；0 = 不限制。
        "min_free_gb": 10.0,
        # 房间下播后自动停止 (ffmpeg 自然退出时也停)。
        "stop_on_offline": True,
        # ffmpeg 异常退出后，仍在直播则等待该秒数再重启。
        "retry_s": 30,
        # 关注主播开播检测间隔 (秒)。默认 10s：关注数量多时按 0.4s/个串行检查。
        "follow_interval_s": 10.0,
        # 自动清理：录像保留天数 (0 = 永久保留)。
        "retention_days": 0,
        # 自动清理：单个主播的录像配额 (GB, 0 = 不限制)。
        "anchor_quota_gb": 0.0,
        # 磁盘告警阈值 (GB, 低于该值发告警但仍继续录；0 = 不告警)。
        "disk_warn_gb": 20.0,
        # 自动清理/磁盘检查的执行间隔 (秒)。
        "cleanup_interval_s": 3600,
    },
    "auth": {
        # 桌面身份链登录会话存活时间 (秒)：超时后必须重新开始登录。
        "desktop_session_ttl_s": 1800,
        # 同时在途的桌面登录会话上限，超出时按最久未活动淘汰。
        "desktop_session_max": 100,
        # 2046 官方验证通道总开关（关闭后短信/扫码不受影响）。
        "verify_official_enabled": True,
    },
    "collection": {
        "max_aweme_per_user": 1000,
        "page_size": 20,
        "resume_from_cursor": True,
        "dedupe": True,
        "capture_profile": True,
        # 全局请求 User-Agent（抖音/采集链路用，留空 = 内置 Chrome UA）
        "user_agent": "",
    },
    "retention": {
        "raw_days": 30,
        "agg_days": 365,
        "prune_interval_s": 3600,
        "rollup_interval_s": 60,
    },
    "ai": {
        "enabled": False,
        # AI 反代网关中心服务总开关 (2026-12-12): false = 管理员手动停用
        # 反代统一聚合出口与各 Sidecar 通道 (ai_proxies 路由全量 403, 含 admin)。
        "ai_proxy_hub_enabled": True,
        "max_output_tokens": 2048,
        "temperature": 0.3,
        "budget_per_hour_calls": 0,    # 0 = 不限制 (用户选择)
        "result_cache_ttl_s": 600,
        "stream_to_disk": True,
        "api_key_env": "OPENAI_API_KEY",
        # LLM 请求默认 User-Agent（留空 = llm_router 内置 UA）
        "user_agent": "",
        # ---- 兜底 / 限流 (llm_router)
        "failover_mode": "serial",     # serial(默认) | parallel
        "max_models": 3,
        "max_keys_per_model": 2,
        "provider_fail_threshold": 5,
        "provider_cooldown_s": 300,
        "key_cooldown_base_s": 60,
        "key_cooldown_max_s": 1800,
        "request_timeout_s": 120,
        # ---- 测活 (llm_router.probe_all_due)
        "probe_interval_s": 300,
        "probe_tick_s": 30,
        # ---- 安全
        "allow_private_base_url": False,   # true 才允许 127.0.0.1/内网 (SSRF 防护)
        "desensitize_pii": False,          # 用户选择: 默认不脱敏
        "log_prompts": False,
        "max_ctx_chars": 12000,
        "system_prompt": "",
        "daily_token_budget": 0,
        # ---- 定时自动分析 (可选, 默认关闭)
        "schedule_enabled": False,
        "schedule_interval_min": 360,
        "schedule_task": "full",
        "schedule_window_min": 1440,
        "schedule_output_format": "markdown",
        # ---- DeepSeek 网页端 (kind=deepseek_web)
        "deepseek_pool_size": 2,
        "deepseek_timeout_s": 180,
        "deepseek_max_sessions": 300,
        "deepseek_session_ttl_days": 30,
        # ---- Web AI 助手 (每个浏览器用户一条会话)
        "web_chat_enabled": True,
        "web_chat_persona": "",
        "web_chat_max_chars": 4000,
        "web_chat_history_turns": 20,
        "web_chat_search": True,
        "web_chat_thinking": True,
        "web_chat_max_users": 50,
    },
    "im": {
        # 2026-11-05 (多租户 SaaS 定位): 真发类默认全部收紧为保守值。
        # 旧值 (mode=auto_full / kill_switch=False / auto_reply_enabled=True)
        # 来自 cabbb3e 的「本机部署定位」，与当前多租户形态冲突 ——
        # 任何登录租户都能触达他人账号的发信/自动回复路径。
        # 存量库由 migrate_defaults_on_v3 一次性拉回安全值（只改恰好等于旧默认的键）。
        "mode": "draft",             # draft | auto_whitelist | auto_full
        "rate_limit_per_min": 3,
        "daily_limit": 50,
        "kill_switch": True,         # True = 禁止发送; False = 允许发送
        "allowed_intents": ["greet", "thanks", "guide_follow"],
        "require_human_confirm": True,
        "inject_guard": True,
        # ---- 自动回复: 默认关闭 ----
        # 实测纯协议发信会触发 KICK 并作废会话（见 c971856），故
        # allow_protocol_send 必须显式开启；它是发信总开关，默认关。
        "allow_protocol_send": False,
        "auto_reply_enabled": False,
        "auto_reply_engine": "ai",   # ai | template
        "auto_reply_persona": "",    # 空 = 内置「碎米」人设
        "auto_reply_prompt": "",
        "auto_reply_max_per_hour": 20,
        "auto_reply_peer_cooldown_s": 60,
        "auto_reply_max_chars": 120,
        "auto_reply_context_turns": 6,
        "auto_reply_whitelist": "",
        "auto_reply_allow_refusal": True,
        # 自动回复默认只出草稿：真发必须显式把该键改为 false（仍受四道闸门约束）。
        "auto_reply_dry_run": True,
    },
    "comment_ai": {
        # 2026-11-05: 同上收紧 —— 评论 AI 会真实发布内容到账号作品下，
        # 多租户场景必须默认关闭 + 需人工审批 + 只出草稿。
        "enabled": False,
        "dry_run": True,             # 默认只生成草稿
        "persona": "",               # 空 = 内置「碎米」人设
        "prompt": "",
        "auto_discover": True,       # 自动发现自己的作品
        "targets": [],               # 指定 aweme_id; 空 = 自动发现
        "scan_interval_s": 300,
        "max_works": 20,
        "comments_per_work": 50,
        "max_replies_per_run": 5,
        "max_replies_per_hour": 20,
        "max_chars": 120,
        "reply_to_replies": True,
        "reply_to_self": True,       # 连自己的评论也回复（测试用；有防自循环）
        "require_approval": True,    # true = 只生成草稿, 人工确认后发布
        "public_refusal": False,     # 高危评论是否公开发拒绝话术 (默认不公开)
        "context_turns": 6,
        "min_comment_chars": 2,
        "skip_keywords": [],
    },
    "websearch": {
        "enabled": True,
        "provider": "duckduckgo",
        "region": "cn-zh",
        "max_results": 5,
        "cache_ttl_s": 600,
        "min_interval_s": 1.2,
        "timeout_s": 15,
        "fetch_page": False,         # 是否抓取首个结果正文 (更慢)
        "max_context_chars": 6000,
        "safe_search": True,
    },
    "plugins": {
        "full_trust": False,         # 高危权限总开关 (文件/网络/任意 JS)
        "market_dir": "console/plugins/market",
        "install_dir": "console/plugins/installed",
        "market_index_url": "",       # 远端市场索引 (JSON), 空 = 不拉取
        "allow_remote_index": False,  # 是否允许联网拉远端索引
        "ai_review": True,
        # 安装前是否**强制**要求 AI 研判通过 (用户 2026-10-18 明确要求「装前审」)。
        # True 时: 没研判过 / 研判结论 reject / 研判后文件又改过(sha256 变)
        # 一律拒绝安装。关掉它的唯一正当理由: LLM 还没配好, 否则市场完全不可用。
        "require_ai_review": True,
        "auto_install": False,
        # ---- 子进程隔离 (P4, 2026-11-06): 默认开启。manifest 显式声明
        # isolation="subprocess" 时拉起子进程, 配备内存看门狗与硬超时熔断。
        "sandbox_enabled": True,
        # 子进程单次调用/钩子的超时 (真执行: 父进程 wait_for + 杀进程)。
        "sandbox_timeout_s": 30,
        # Advisory only: Windows 无 setrlimit, 该值只写进 health/审计文案,
        # **不声称已强制执行**。
        "sandbox_mem_mb": 256,
        # 只审计不拦截: 非官方插件未声明 isolation 时写 warning 事件。
        "audit_unclassified_isolation": True,
        # 强制隔离策略: audit = 只审计不阻断 (默认, 兼容现状);
        # enforce = 非官方插件必须声明可验证的隔离边界 (subprocess/container)
        # 并给出合法数据目录白名单, 否则拒绝加载 (fail-closed)。
        "enforce_isolation": "audit",
        # ---- 第三方插件强制文件系统/进程沙箱 (2026-12-11): import 期
        # in-process hook, 文件操作被限制在插件专属目录, 凭据/越界拒绝,
        # 子进程禁止; 白名单与官方市场插件豁免。属纵深防御一层, 非恶意
        # 代码防御 (真隔离仍是子进程 isolation=subprocess)。
        "fs_sandbox_enabled": True,
        "fs_sandbox_whitelist": [],
        # ---- P4 插件框架 (加载/订阅/权限/UI)
        "enabled": True,            # 插件系统总开关 (false = 完全不加载)
        "auto_start": True,         # 启动时按 plugins 表恢复上次启用的插件
        "event_buffer": 500,        # 事件总线环形缓冲条数 (recent())
        "record_unwatched_events": False,  # 零订阅者时是否仍留痕 (调试用)
        "audit_denied": True,       # 权限拒绝是否写 event_log
        "hook_timeout_s": 10,       # on_load/on_enable/run/事件回调的单次超时
        "restart_backoff_base": 3.0,
        "restart_backoff_max": 120.0,
        "max_restarts_per_hour": 20,
    },
    "security": {
        # 2026-11-05 (多租户 SaaS 定位): 写操作总开关默认关闭。
        # 旧值 True 来自 cabbb3e 的「本机部署定位」, 与多租户冲突 ——
        # 配合 im/comment_ai 的放开默认, 任意登录租户都能触达写路径。
        # 单机自用可手动改回 true (设置页会走危险开关二次确认)。
        "allow_write": False,        # 任何写操作总开关
        "allow_order": False,        # 下单/支付 (默认永关, 需显式开启)
        "audit_all_events": True,
        "redact_secrets_in_logs": True,
        "zero_trust_mode": "audit",    # audit 保持兼容; enforce 拒绝未分类 API
    },
    "alerts": {
        "enabled": True,
        "scan_on_cycle": True,       # 每轮采集后自动扫描
        "scan_window_min": 5,
        "webhook_url": "",           # 空 = 不外发
        "rules": [],                 # 空 = 用内置 8 条默认规则
        "danmaku_flood_per_min": 120.0,
        "gift_burst_diamond": 5000.0,
        "gift_event_burst_per_min": 20.0,
        "online_spike_pct": 30.0,
        "online_crash_pct": -30.0,
        "hot_speaker_count": 8,
        "rank_churn": 40,
        "default_cooldown_s": 300,
    },
    "guest": {
        "enabled": True,                 # 游客试用模式总开关 (False = 必须登录)
        "daily_limit": 30,               # 每日综合试用解析次数 (单设备/IP)
        "ip_daily_limit": 30,            # 单 IP 每日最大试用次数 (防指纹轮换)
        "fp_daily_limit": 30,            # 单设备指纹每日最大试用次数 (防 IP 轮换)
        "allow_admin_account_fallback": True,  # 游客解析可使用管理员探针账号 (兼容默认)
        "anti_abuse_level": "strict",    # 综合防刷级别: strict(全维度联合阻断) | standard(设备指纹主导) | loose(仅会话)
    },
}

# 数值型 + 范围校验
BOUNDS: Dict[str, Dict[str, Any]] = {
    "scheduler.max_rooms": (1, 200),
    "scheduler.max_concurrent": (1, 64),
    "scheduler.per_account_qps": (0.2, 10.0),
    "scheduler.queue_maxsize": (100, 200000),
    "scheduler.restart_backoff_max": (10.0, 3600.0),
    "room.poll_interval_s": (3.0, 600.0),
    "room.chat_window_s": (5.0, 120.0),
    "room.error_threshold": (1, 100),
    "room.stale_timeout_s": (30.0, 86400.0),
    "record.max_concurrent": (1, 50),
    "record.segment_s": (60, 7200),
    "record.min_free_gb": (0.0, 10000.0),
    "record.retry_s": (5, 600),
    "record.follow_interval_s": (5.0, 300.0),
    "record.retention_days": (0, 3650),
    "record.anchor_quota_gb": (0.0, 100000.0),
    "record.disk_warn_gb": (0.0, 100000.0),
    "record.cleanup_interval_s": (60, 86400),
    "auth.desktop_session_ttl_s": (60, 86400),
    "auth.desktop_session_max": (1, 1000),
    "collection.max_aweme_per_user": (1, 100000),
    "collection.page_size": (1, 100),
    "retention.raw_days": (1, 3650),
    "retention.agg_days": (30, 3650),
    "im.rate_limit_per_min": (1, 60),
    "im.daily_limit": (1, 5000),
    "im.auto_reply_max_per_hour": (1, 500),
    "im.auto_reply_peer_cooldown_s": (0, 86400),
    "im.auto_reply_max_chars": (20, 1000),
    "im.auto_reply_context_turns": (0, 30),
    "comment_ai.scan_interval_s": (30, 86400),
    "comment_ai.max_works": (1, 200),
    "comment_ai.comments_per_work": (1, 500),
    "comment_ai.max_replies_per_run": (1, 100),
    "comment_ai.max_replies_per_hour": (1, 500),
    "comment_ai.max_chars": (20, 500),
    "comment_ai.context_turns": (0, 30),
    "comment_ai.min_comment_chars": (0, 200),
    "websearch.max_results": (1, 10),
    "websearch.cache_ttl_s": (0, 86400),
    "websearch.min_interval_s": (0.0, 60.0),
    "websearch.timeout_s": (3, 120),
    "websearch.max_context_chars": (500, 20000),
    "ai.deepseek_pool_size": (1, 8),
    "ai.deepseek_timeout_s": (30, 600),
    "ai.deepseek_max_sessions": (0, 100000),
    "ai.deepseek_session_ttl_days": (0, 3650),
    "ai.web_chat_max_chars": (200, 50000),
    "ai.web_chat_history_turns": (0, 100),
    "ai.web_chat_max_users": (1, 10000),
    "plugins.sandbox_timeout_s": (5, 600),
    "plugins.sandbox_mem_mb": (64, 4096),
    "plugins.event_buffer": (50, 20000),
    "plugins.hook_timeout_s": (1, 300),
    "plugins.restart_backoff_base": (0.1, 60.0),
    "plugins.restart_backoff_max": (5.0, 3600.0),
    "plugins.max_restarts_per_hour": (1, 200),
    "alerts.scan_window_min": (1, 240),
    "alerts.danmaku_flood_per_min": (1.0, 100000.0),
    "alerts.gift_burst_diamond": (0.0, 10000000.0),
    "alerts.gift_event_burst_per_min": (1, 100000),
    "alerts.online_spike_pct": (0.1, 100000.0),
    "alerts.hot_speaker_count": (1, 100000),
    "alerts.rank_churn": (1, 100000),
    "alerts.default_cooldown_s": (5, 86400),
    "ai.max_models": (1, 20),
    "ai.max_keys_per_model": (1, 10),
    "ai.provider_fail_threshold": (1, 100),
    "ai.provider_cooldown_s": (5, 86400),
    "ai.key_cooldown_base_s": (5, 3600),
    "ai.key_cooldown_max_s": (10, 86400),
    "ai.budget_per_hour_calls": (0, 1000000),
    "ai.result_cache_ttl_s": (0, 86400),
    "ai.max_output_tokens": (64, 200000),
    "ai.temperature": (0.0, 2.0),
    "ai.request_timeout_s": (5, 600),
    "ai.probe_interval_s": (30, 86400),
    "ai.probe_tick_s": (5, 600),
    "ai.max_ctx_chars": (2000, 400000),
    "ai.daily_token_budget": (0, 1000000000),
    "ai.schedule_interval_min": (1, 10080),
    "ai.schedule_window_min": (5, 100000),
    "guest.daily_limit": (0, 10000),
    "guest.ip_daily_limit": (0, 10000),
    "guest.fp_daily_limit": (0, 10000),
}

# 字符串枚举 (BOUNDS 只管数值, 这里管取值集合)
ENUMS: Dict[str, Tuple[Any, ...]] = {
    "ai.failover_mode": ("serial", "parallel"),
    "ai.schedule_task": ("full", "live", "works", "users", "im", "alerts"),
    "ai.schedule_output_format": ("markdown", "html", "text"),
    "im.mode": ("draft", "auto_whitelist", "auto_full"),
    "im.auto_reply_engine": ("ai", "template"),
    "websearch.provider": ("duckduckgo",),
    "plugins.trust_source": ("official", "community", "any"),
    "record.resolution": ("FULL_HD1", "HD1", "SD1", "SD2"),
    "guest.anti_abuse_level": ("strict", "standard", "loose"),
    "security.zero_trust_mode": ("audit", "enforce"),
    "plugins.enforce_isolation": ("audit", "enforce"),
}


# ---------------------------------------------------------------------------
# F2 (2026-10-21): 「真发/参与类功能默认 ON」一次性迁移。
#
# 语义: 默认值翻转后, 设置表里仍存着「旧默认值」(False/True/draft) 的存量
# 一并矫正成新默认。注意: 这不是"只有从未碰过才迁移"的宽口径 —— 用户
# 明确要求现实存值也给置 ON (即 allow_write 旧 False 也覆盖); 但
# security.allow_order 绝不动 (下单/支付永远需显式开启)。
# ---------------------------------------------------------------------------
MIGRATE_FLAG_KEY = "console.defaults_on_v2"
MIGRATE_BY = "defaults_on_v2 migration"
# (path, 旧默认值, 新默认值); live.* 不在 DEFAULTS 里, 走 cfg. 前缀落库。
_MIGRATE_ON_V2: Tuple[Tuple[str, Any, Any], ...] = (
    ("security.allow_write", False, True),
    ("im.kill_switch", True, False),
    ("im.auto_reply_enabled", False, True),
    ("im.mode", "draft", "auto_full"),
    ("live.autodm.enabled", False, True),
    ("live.lottery.enabled", False, True),
)

# ---------------------------------------------------------------------------
# V3 (2026-11-05): 「真发/参与类功能默认 ON」的**反向**一次性迁移。
#
# 背景: _MIGRATE_ON_V2 (cabbb3e) 是为「本机单人部署」设计的 —— 它把存量
# 保守值也主动翻成 ON。后来 3a32b87 上了多租户 SaaS (auth.py 零信任分级、
# user_auth 会员配额), 但没有回头收紧底层默认值, 于是:
#   * 任意登录租户都能触达发信/自动回复/评论发布的写路径;
#   * 管理员即使手动关掉, 下次启动又被 _MIGRATE_ON_V2 强制翻回 ON。
#
# 本迁移把方向反过来: 旧默认(危险) -> 新默认(安全), 与 V2 完全同构,
# 同样「只改当前存值恰好等于旧默认的键」, 用户自定义值(如 im.mode=auto_whitelist)
# 不动。security.allow_order 仍然永不在此列。
#
# 迁移是幂等的 (标记键 console.defaults_on_v3), 且只落库+审计, 不发任何请求。
# ---------------------------------------------------------------------------
MIGRATE_FLAG_KEY_V3 = "console.defaults_on_v3"
MIGRATE_BY_V3 = "defaults_on_v3 migration"
# P3-9 (2026-11-06): 补齐 v2 翻成 ON 但 v3 漏收的 3 个键 ——
# im.auto_reply_enabled / live.autodm.enabled / live.lottery.enabled。
# ⚠ 行为变更告知: 存量库中这三键若恰好等于旧危险值 (True), 重启后会被
#   拉回安全默认 (False) —— 管理员此前手动开启过的值也会被收回, 属于
#   本项修复的目标 (多租户下自动回复/直播私信/抽奖默认必须关);
#   用户经面板确认的语义与迁移不可区分, 与 v2/v3 既有键同构处理。
_MIGRATE_ON_V3: Tuple[Tuple[str, Any, Any], ...] = (
    ("security.allow_write", True, False),
    ("im.kill_switch", False, True),
    ("im.mode", "auto_full", "draft"),
    ("im.auto_reply_enabled", True, False),
    ("live.autodm.enabled", True, False),
    ("live.lottery.enabled", True, False),
    ("comment_ai.enabled", True, False),
    ("comment_ai.dry_run", False, True),
    ("comment_ai.auto_send", True, False),
    ("comment_ai.require_approval", False, True),
)


# ---------------------------------------------------------------------------
# P1-10 (2026-11-06): 危险方向表 —— 二次确认按 (path, 新值) 判定, 不按调用方。
#
# 旧实现 `if path in (...) and value and by == "api"` 有两个洞:
#   1. 只覆盖三个"开启即危险"的键, im.kill_switch=False (关闭熔断) 这类
#      "关闭即危险"的方向根本不在确认列表;
#   2. 确认按调用方字符串 by == "api" 判定, 插件传 by="plugin:<id>" 完全绕过。
# 现在只要新值落在危险方向 (无论开启/关闭), 除显式确认/内部迁移外一律拦下。
# 取值核对: im.mode 合法值见 ENUMS (draft | auto_whitelist | auto_full),
# 自动类 (后两个) 会真实触达他人账号, draft 才是安全方向。
# ---------------------------------------------------------------------------
DANGEROUS_TARGETS: Dict[str, Tuple[Any, ...]] = {
    # ---- 危险开启: 打开后扩大写操作/真实发送面 ----
    "security.allow_write": (True,),
    "security.allow_order": (True,),
    "plugins.full_trust": (True,),
    "im.allow_protocol_send": (True,),
    "im.auto_reply_enabled": (True,),
    "comment_ai.enabled": (True,),
    # ---- 危险关闭: 关掉后失去熔断/草稿/审批保护 ----
    "im.kill_switch": (False,),
    "im.auto_reply_dry_run": (False,),
    "comment_ai.dry_run": (False,),
    "comment_ai.require_approval": (False,),
    "im.mode": ("auto_whitelist", "auto_full"),
}


class DangerousSettingDenied(PermissionError):
    """危险设置的变更被拒绝 (插件直达路径)。

    插件正常路径应更早在 plugin_host.guard_setting 被拦 (抛
    PluginPermissionError, 带插件上下文与审计); 本异常只兜住绕过 ctx 的
    直达路径, 并避免底层 settings 反向依赖上层 plugin_host。
    """


# 系统内部调用方白名单: 一次性默认值迁移 (v2 会把保守值翻成 ON, 本身就是
# 审计过的产品行为), 该 by 串只可能来自本模块, 不可能来自插件或外部请求。
# v3 迁移全是"危险->安全"方向不触发拦截, 一并豁免以防未来迁移方向调整。
# im_session_import: 导入流程的「压 draft → 同步 → 还原原值」是成对原子
# 操作 —— 还原的是用户此前确立的 im.mode (可能是经面板确认设置的),
# 不是新的危险决策; 不豁免会让每次导入后自动回复模式被静默压死在 draft。
_INTERNAL_BY: frozenset = frozenset({MIGRATE_BY, MIGRATE_BY_V3, "im_session_import"})


def _deep_merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    # 必须深拷贝: 浅拷贝会让每个 Settings 实例的 _cache["plugins"] 与全局 DEFAULTS
    # 指向同一个 dict, 于是任意一次 set() / 直接改 _cache 都会把 DEFAULTS 改坏
    # (同一进程里后续新建的 Settings 会读到被污染的默认值)。
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _get_path(d: Dict[str, Any], path: str, default: Any = None) -> Any:
    cur: Any = d
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def _set_path(d: Dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cur = d
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
    cur[parts[-1]] = value


class Settings:
    """热更新设置中心。"""

    def __init__(self, store: Store):
        self.store = store
        self._cache: Dict[str, Any] = copy.deepcopy(DEFAULTS)
        self._listeners: List[Any] = []
        self.revision = 0

    # ---------------------------------------------------------------- 加载
    def load(self) -> "Settings":
        stored = self.store.all_settings()
        merged: Dict[str, Any] = {}
        for k, v in stored.items():
            if not k.startswith("cfg."):
                continue
            path = k[4:]
            # 必须按点分路径重新嵌套成 {"plugins": {"install_dir": ...}}。
            # 直接放成扁平的 "plugins.install_dir" 键, _deep_merge 只会把它当成
            # 一个无关的新键, 分类字典原封不动 -> 重启后热更新全部失效。
            if "." in path:
                _set_path(merged, path, v)
            else:
                merged[path] = v
        self._cache = _deep_merge(DEFAULTS, merged)
        self.revision += 1
        return self

    # ---------------------------------------------------------------- 迁移
    async def migrate_defaults_on_v2(
            self, force: bool = False) -> List[Dict[str, Any]]:
        """一次性迁移: 现实「旧默认」存值 -> v2 新默认。只落库+审计, 不发任何请求。

        【本机部署定位】默认放开写/真发开关: allow_write=True /
        kill_switch=False / auto_reply=True / mode=auto_full /
        autodm.enabled=True / lottery.enabled=True。
        **多用户部署需重新收紧** —— 改回 DEFAULTS 保守值或人工 set。

        细节:
        * 幂等: 标记键 ``console.defaults_on_v2`` (settings 表, 无 cfg. 前缀,
          不会被 load() 合并) 为 True 时直接跳过;
        * 只改「当前存值恰好等于旧默认值」的键; 请存值本身就是新默认或
          用户自定义值 (如 im.mode=auto_whitelist) 则不动;
          security.allow_order 永远不在此列;
        * 迁移前先把旧值取回, 逐键写 store (updated_by=MIGRATE_BY),
          再写一条汇总 event_log (settings.defaults_migrated, old->new)。
        """
        if not force and self.store.get_setting(MIGRATE_FLAG_KEY, False):
            return []
        stored = self.store.all_settings()
        changes: List[Dict[str, Any]] = []
        for path, old, new in _MIGRATE_ON_V2:
            key = "cfg." + path
            if key not in stored:
                continue          # 从未落库: 生效值就是新默认, 无需迁移
            if stored.get(key) != old:
                continue          # 已是新默认 / 用户自定义值: 不动
            old_value = stored.get(key)
            await self.set(path, new, by=MIGRATE_BY)
            changes.append({"path": path, "old": old_value, "new": new})
        if not changes:
            await self.store.flush()
            await self.store.set_setting(MIGRATE_FLAG_KEY, True, by=MIGRATE_BY)
            await self.store.flush()
            return []
        await self.store.log_event(
            "settings.defaults_migrated",
            {"by": MIGRATE_BY, "flag": MIGRATE_FLAG_KEY, "changes": changes},
            source="settings")
        # 先把改值+审计强行落库, 再落标记键; 两次 flush 保证同一进程内立即
        # 重跑/下一进程重启都能看到 flag=True, 迁移绝不重复执行。
        await self.store.flush()
        await self.store.set_setting(MIGRATE_FLAG_KEY, True, by=MIGRATE_BY)
        await self.store.flush()
        return changes

    async def migrate_defaults_on_v3(
            self, force: bool = False) -> List[Dict[str, Any]]:
        """一次性迁移: 现实「危险默认」存值 -> 安全默认。只落库+审计, 不发请求。

        【多租户 SaaS 定位】与 :meth:`migrate_defaults_on_v2` 同构, 但方向相反:
        v2 把保守值翻成 ON (本机单人部署), v3 把 ON 拉回保守 (多租户)。

        触发时机: lifespan 启动时, 紧跟 v2 之后。幂等 —— 标记键
        ``console.defaults_on_v3`` 为 True 时直接跳过。

        语义与 v2 完全一致:
        * 只改「当前存值恰好等于旧(危险)默认值」的键 —— 用户自定义值不动;
        * security.allow_order 永远不在此列 (下单/支付需显式开启);
        * 落库前取回旧值, 逐键写 store (updated_by=MIGRATE_BY_V3),
          再写一条汇总 event_log (settings.defaults_migrated, old->new)。
        """
        if not force and self.store.get_setting(MIGRATE_FLAG_KEY_V3, False):
            return []
        stored = self.store.all_settings()
        changes: List[Dict[str, Any]] = []
        for path, old, new in _MIGRATE_ON_V3:
            key = "cfg." + path
            if key not in stored:
                continue          # 从未落库: 生效值就是新默认, 无需迁移
            if stored.get(key) != old:
                continue          # 已是新默认 / 用户自定义值: 不动
            old_value = stored.get(key)
            await self.set(path, new, by=MIGRATE_BY_V3)
            changes.append({"path": path, "old": old_value, "new": new})
        if not changes:
            await self.store.flush()
            await self.store.set_setting(MIGRATE_FLAG_KEY_V3, True,
                                         by=MIGRATE_BY_V3)
            await self.store.flush()
            return []
        await self.store.log_event(
            "settings.defaults_migrated",
            {"by": MIGRATE_BY_V3, "flag": MIGRATE_FLAG_KEY_V3,
             "changes": changes},
            source="settings")
        # 先把改值+审计强行落库, 再落标记键; 两次 flush 保证同一进程内立即
        # 重跑/下一进程重启都能看到 flag=True, 迁移绝不重复执行。
        await self.store.flush()
        await self.store.set_setting(MIGRATE_FLAG_KEY_V3, True, by=MIGRATE_BY_V3)
        await self.store.flush()
        return changes

    def reload(self) -> int:
        before = self.revision
        self.load()
        for cb in list(self._listeners):
            try:
                cb(self._cache)
            except Exception:
                pass
        return self.revision

    def on_change(self, cb) -> None:
        self._listeners.append(cb)

    # ---------------------------------------------------------------- 读
    def get(self, path: str, default: Any = None) -> Any:
        v = _get_path(self._cache, path)
        return default if v is None else v

    def all(self) -> Dict[str, Any]:
        return copy.deepcopy(self._cache)

    def category(self, cat: str) -> Dict[str, Any]:
        return self._cache.get(cat, {})

    def as_panel(self) -> List[Dict[str, Any]]:
        """给前端设置面板用的结构 (含元数据与边界)。"""
        out = []
        for c in CATEGORIES:
            vals = self._cache.get(c["key"], {})
            fields = []
            for k, v in vals.items():
                # 跳过 per-account 覆盖等嵌套字典：它们不是面板字段，
                # 直接渲染会把整个 JSON 塞进一个输入框并污染设置页。
                if isinstance(v, dict):
                    continue
                path = "%s.%s" % (c["key"], k)
                b = BOUNDS.get(path)
                fields.append({
                    "path": path, "key": k, "value": v,
                    "type": ("bool" if isinstance(v, bool)
                             else "int" if isinstance(v, int)
                             else "float" if isinstance(v, float)
                             else "list" if isinstance(v, list) else "str"),
                    "min": b[0] if b else None,
                    "max": b[1] if b else None,
                    # danger 与危险方向表 (DANGEROUS_TARGETS) 同源, 避免两份
                    # 清单漂移 —— 新增高危键时面板自动跟着弹二次确认。
                    "danger": path in DANGEROUS_TARGETS,
                })
            en = CATEGORY_EN.get(c["key"], {})
            out.append({"key": c["key"], "label": c["label"],
                        "desc": c["desc"],
                        "label_en": en.get("label"), "desc_en": en.get("desc"),
                        "fields": fields})
        return out

    # ---------------------------------------------------------------- 写
    async def set(self, path: str, value: Any, by: str = "api") -> Dict[str, Any]:
        """热更新单个设置。返回 {"ok", "path", "old", "new"} 或 {"ok":False,"path":...}。"""
        if "." not in path:
            return {"ok": False, "path": path, "error": "path 必须形如 category.key"}
        b = BOUNDS.get(path)
        if b is not None:
            try:
                num = float(value)
            except Exception:
                return {"ok": False, "path": path, "error": "%s 需要数值" % path}
            lo, hi = b
            if not (lo <= num <= hi):
                return {"ok": False, "path": path,
                        "error": "%s 超出范围 [%s, %s]" % (path, lo, hi)}
            value = int(num) if isinstance(b[0], int) and isinstance(b[1], int) else num
        else:
            en = ENUMS.get(path)
            if en is not None and value not in en:
                return {"ok": False, "path": path,
                        "error": "%s 取值非法, 允许: %s" % (path, list(en))}
            else:
                # 按默认值类型做基本校验, 防止类型错配 (如把 dict 塞进数值位)
                cur = _get_path(self._cache, path, None)
                if cur is not None:
                    if isinstance(cur, bool) and not isinstance(value, bool):
                        return {"ok": False, "path": path,
                                "error": "%s 需要布尔值" % path}
                    if isinstance(cur, (int, float)) and \
                            not isinstance(cur, bool) and \
                            not isinstance(value, (int, float)):
                        return {"ok": False, "path": path,
                                "error": "%s 需要数值" % path}
                    if isinstance(cur, str) and not isinstance(value, str):
                        return {"ok": False, "path": path,
                                "error": "%s 需要字符串" % path}

        old = _get_path(self._cache, path)

        # 危险方向二次确认 (P1-10): 按 (path, 新值) 判定, 而非调用方字符串。
        # 插件 (by="plugin:<id>") 直达时直接抛异常 (纵深, 正常路径已在
        # guard_setting 被拦); 其它调用方命中危险方向且非幂等重设时,
        # 一律要求显式确认 (API 设置面板 confirm=true 时 by 会变 "confirmed")。
        if by.startswith("plugin:"):
            for p in PROTECTED_SETTINGS:
                if path == p or path.startswith(p):
                    raise DangerousSettingDenied(
                        "插件不能修改受保护设置 %s (危险开关只能由用户"
                        "在设置面板修改)" % path)
        elif (value in DANGEROUS_TARGETS.get(path, ()) and old != value
                and by != "confirmed" and by not in _INTERNAL_BY):
            return {"ok": False, "path": path,
                    "error": "%s 的新值属于危险方向, 需显式确认" % path,
                    "hint": "确认后重试并附带 confirm=true"}
        _set_path(self._cache, path, value)
        await self.store.set_setting("cfg." + path, value, by=by)
        # 保持规范键 comment_ai.dry_run 与历史别名 comment_ai.auto_send 同步，
        # 仅当库/缓存中已存在 auto_send 时才镜像更新，避免在全新库污染面板字段数。
        if path == "comment_ai.dry_run":
            cai_bucket = self._cache.get("comment_ai")
            if isinstance(cai_bucket, dict) and "auto_send" in cai_bucket:
                mirror_val = not bool(value)
                cai_bucket["auto_send"] = mirror_val
                await self.store.set_setting("cfg.comment_ai.auto_send",
                                             mirror_val, by=by)
        await self.store.log_event("settings.changed",
                                   {"path": path, "old": old, "new": value}, source="settings")
        self.revision += 1
        for cb in list(self._listeners):
            try:
                cb(self._cache)
            except Exception:
                pass
        return {"ok": True, "path": path, "old": old, "new": value,
                "revision": self.revision}

    async def set_many(self, patch: Dict[str, Any], by: str = "api") -> List[Dict[str, Any]]:
        res = []
        for path, value in (patch or {}).items():
            res.append(await self.set(path, value, by=by))
        return res

    async def reset_category(self, cat: str, by: str = "api") -> Dict[str, Any]:
        if cat not in DEFAULTS:
            return {"ok": False, "error": "未知分类 %s" % cat}
        for k, v in DEFAULTS[cat].items():
            await self.set("%s.%s" % (cat, k), v, by=by)
        return {"ok": True, "category": cat, "reset_to": "default"}

    # ---------------------------------------------------------------- 守卫
    def write_allowed(self) -> bool:
        return bool(self.get("security.allow_write", False))

    def order_allowed(self) -> bool:
        return bool(self.get("security.allow_write", False)) and \
            bool(self.get("security.allow_order", False))

    def trust_plugins(self) -> bool:
        return bool(self.get("plugins.full_trust", False))

    def can_send_im(self) -> bool:
        if self.get("im.kill_switch", True):
            return False
        return self.write_allowed()

    def snapshot(self) -> Dict[str, Any]:
        return {"revision": self.revision, "loaded_at": time.time(),
                "categories": [c["key"] for c in CATEGORIES],
                "danger_flags": {
                    "allow_write": self.write_allowed(),
                    "allow_order": self.order_allowed(),
                    "full_trust": self.trust_plugins(),
                    "im_kill_switch": self.get("im.kill_switch", True),
                }}
