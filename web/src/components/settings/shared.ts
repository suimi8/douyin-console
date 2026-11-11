// 设置页共用: 取值辅助、字段类型判定、契约差异说明。
//
// 后端 panel 不下发 label/desc/options/default, 也没有 "enum" 类型;
// 枚举取值只存在于 console/settings.py 的 ENUMS(仅写入时校验), 所以下拉在前端补。
// 那些选项不是权威来源, 以后端为准。

import { getLang } from '../../i18n'
import type { SettingsPanelField } from '../SecuritySwitches'

export type Dict = Record<string, unknown>
export type SettingValue = unknown

/** settings.py ENUMS 里与前端下拉对应的取值 (仅渲染用, 写入以后端校验为准)。 */
export const ENUM_OPTIONS: Record<string, string[]> = {
  'ai.failover_mode': ['serial', 'parallel'],
  'ai.schedule_task': ['full', 'live', 'works', 'users', 'im', 'alerts'],
  'ai.schedule_output_format': ['markdown', 'html', 'text'],
  'im.mode': ['draft', 'auto_whitelist', 'auto_full'],
  'im.auto_reply_engine': ['ai', 'template'],
  'websearch.provider': ['duckduckgo'],
  'plugins.trust_source': ['official', 'community', 'any'],
  'record.resolution': ['FULL_HD1', 'HD1', 'SD1', 'SD2'],
  'scheduler.queue_overflow': ['drop_oldest', 'block'],
  'guest.anti_abuse_level': ['strict', 'standard', 'loose'],
}

/** panel 不给 desc, 这些关键项由前端补一句说明 (仅说明, 不是权威来源)。 */
export const FIELD_HINTS: Record<string, string> = {
  'security.allow_write': '写操作总开关（默认开启）；关闭=全部只读',
  'security.allow_order': '下单开关 (需与 allow_write 同时开, 默认关闭)',
  'im.kill_switch': '熔断开关: 默认关闭=允许发送; 开启=禁止发送',
  'im.allow_protocol_send': 'true 才允许纯协议通道发信 (实测必触发 KICK, 默认关)',
  'plugins.full_trust': '插件高危权限总开关',
  'ai.allow_private_base_url': 'true 才允许 provider 指向 127.0.0.1/内网 (SSRF 防护)',
  'ai.desensitize_pii': '是否对发给模型的内容脱敏',
  'ai.log_prompts': '是否把 prompt 落盘',
  'guest.enabled': '关闭后未登录访客无法进行免登解析，访问时提示登录',
  'guest.daily_limit': '基于 IP + UA + 设备指纹联合评定的单访客每日免费试用次数（管理员可自定义，0 为不开放试用）',
  'guest.ip_daily_limit': '单 IP 每日解析上限，防止在同一 IP 下通过清除浏览器缓存/轮换指纹绕过限额',
  'guest.fp_daily_limit': '单设备指纹每日解析上限，防止同一台设备通过切换代理 IP / VPN 刷接口',
  'guest.anti_abuse_level': 'strict: 全维度联合阻断; standard: 设备指纹主导; loose: 仅单会话',
}

/** 字段说明的英文版 (英文模式用; key 与 FIELD_HINTS 一致)。 */
export const FIELD_HINTS_EN: Record<string, string> = {
  'security.allow_write': 'Master switch for writes (default ON); off = everything read-only',
  'security.allow_order': 'Ordering switch (needs allow_write too; off by default)',
  'im.kill_switch': 'Kill switch: default off = sending allowed; on = disabled',
  'im.allow_protocol_send':
    'Only true lets the pure-protocol channel send (triggers KICK in practice; off by default)',
  'plugins.full_trust': 'Master switch for risky plugin permissions',
  'ai.allow_private_base_url':
    'Only true lets a provider point at 127.0.0.1 / private network (SSRF guard)',
  'ai.desensitize_pii': 'Redact PII before sending to the model',
  'ai.log_prompts': 'Persist prompts to disk',
  'guest.enabled': 'Disable to require login for all video/image parsing',
  'guest.daily_limit': 'Daily free trial parse quota per visitor combining IP + UA + Device Fingerprint (0 to disable trials)',
  'guest.ip_daily_limit': 'Max daily parses per IP address to prevent fingerprint spoofing from the same network',
  'guest.fp_daily_limit': 'Max daily parses per device fingerprint to prevent proxy/IP rotation abuse',
  'guest.anti_abuse_level': 'strict: block if any dimension exceeds limit; standard: device-fingerprint centric; loose: session only',
}

/** 任务 14: 每个设置项的中文标签 (panel 只发 key, 这里补全给人看)。 */
export const FIELD_LABELS: Record<string, string> = {
  // scheduler 并发与调度
  'scheduler.max_rooms': '同时监控房间上限',
  'scheduler.max_concurrent': '并发 worker 数',
  'scheduler.per_account_qps': '单账号请求 QPS',
  'scheduler.restart_backoff_base': '重启退避基数 (秒)',
  'scheduler.restart_backoff_max': '重启退避上限 (秒)',
  'scheduler.max_restarts_per_hour': '每小时重启上限',
  'scheduler.queue_maxsize': '房间队列长度',
  'scheduler.queue_overflow': '队列满时策略',
  // room 直播间采集
  'room.poll_interval_s': 'HTTP 轮询间隔 (秒)',
  'room.chat_window_s': '弹幕窗口 (秒)',
  'room.capture_danmaku': '采集弹幕',
  'room.capture_ws_chat': '采集 WebSocket 弹幕',
  'room.ws_real_uid_rooms': 'WS 拿真实 uid 的房间',
  'room.capture_gift': '采集礼物',
  'room.capture_rank': '采集排行',
  'room.capture_lottery': '采集抽奖 (福袋)',
  'room.capture_roominfo': '采集房间信息',
  'room.capture_like': '采集点赞',
  'room.rank_types': '允许的榜单类型',
  'room.persist_samples': '落数据库采样',
  'room.default_rooms': '默认房间列表',
  'room.error_threshold': '连续错误熔断阈值',
  'room.stale_timeout_s': '失活超时 (秒)',
  // record 直播录像
  'record.auto': '加入监控自动录制',
  'record.max_concurrent': '同时录制上限',
  'record.resolution': '录像清晰度',
  'record.segment_s': '分段时长 (秒)',
  'record.dir': '存放目录 (相对运行目录)',
  'record.audio': '保留声音',
  'record.min_free_gb': '低磁盘停止阈值 (GB)',
  'record.stop_on_offline': '下播自动停止',
  'record.retry_s': '异常重试间隔 (秒)',
  'record.follow_interval_s': '关注主播开播检测间隔 (秒)',
  'record.retention_days': '录像保留天数（0 = 不自动清理）',
  'record.anchor_quota_gb': '单主播录像配额 (GB，0 = 不限)',
  'record.disk_warn_gb': '磁盘告警阈值 (GB)',
  'record.cleanup_interval_s': '自动清理检查间隔 (秒)',
  // collection 批量采集
  'collection.max_aweme_per_user': '单用户最大作品数',
  'collection.page_size': '分页大小',
  'collection.resume_from_cursor': '按游标续采',
  'collection.dedupe': '本地去重',
  'collection.capture_profile': '顺带采资料',
  'collection.user_agent': '自定义 User-Agent',
  // retention 数据保留
  'retention.raw_days': '原始数据留存 (天)',
  'retention.agg_days': '聚合数据留存 (天)',
  'retention.prune_interval_s': '清理扫描间隔 (秒)',
  'retention.rollup_interval_s': '聚合落库间隔 (秒)',
  // ai
  'ai.enabled': '启用 AI 分析',
  'ai.max_output_tokens': '单次最大输出 tokens',
  'ai.temperature': '温度 (随机性)',
  'ai.budget_per_hour_calls': '每小时调用预算',
  'ai.result_cache_ttl_s': '结果缓存 (秒)',
  'ai.stream_to_disk': '流式写盘',
  'ai.api_key_env': '密钥环境变量名',
  'ai.user_agent': 'AI 请求 User-Agent',
  'ai.failover_mode': '多模型失败切换策略',
  'ai.max_models': '模型链长度上限',
  'ai.max_keys_per_model': '每模型密钥上限',
  'ai.provider_fail_threshold': 'provider 熔断阈值',
  'ai.provider_cooldown_s': 'provider 冷却 (秒)',
  'ai.key_cooldown_base_s': '密钥冷却基数 (秒)',
  'ai.key_cooldown_max_s': '密钥冷却上限 (秒)',
  'ai.request_timeout_s': '请求超时 (秒)',
  'ai.probe_interval_s': '可用性探测间隔 (秒)',
  'ai.probe_tick_s': '探测调度 tick (秒)',
  'ai.allow_private_base_url': '允许内网 base URL (默认禁, SSRF 防护)',
  'ai.desensitize_pii': '发送前脱敏 PII',
  'ai.log_prompts': 'prompt 落盘',
  'ai.max_ctx_chars': '上下文最大字符',
  'ai.system_prompt': '系统提示词',
  'ai.daily_token_budget': '单日 token 预算',
  'ai.schedule_enabled': '启用定时分析',
  'ai.schedule_interval_min': '定时分析间隔 (分钟)',
  'ai.schedule_task': '定时分析任务',
  'ai.schedule_window_min': '分析时间窗口 (分钟)',
  'ai.schedule_output_format': '定时分析输出格式',
  // ai: deepseek 池 / web_chat (settings.py DEFAULTS, 2026-10-21 R2 补全)
  'ai.deepseek_pool_size': 'DeepSeek 会话池大小',
  'ai.deepseek_timeout_s': 'DeepSeek 会话超时 (秒)',
  'ai.deepseek_max_sessions': 'DeepSeek 最大并发会话',
  'ai.deepseek_session_ttl_days': 'DeepSeek 会话过期 (天)',
  'ai.web_chat_enabled': '启用 Web 对话',
  'ai.web_chat_persona': 'Web 对话人设',
  'ai.web_chat_max_chars': 'Web 对话最大字符',
  'ai.web_chat_history_turns': 'Web 对话历史轮数',
  'ai.web_chat_search': 'Web 对话联网搜索',
  'ai.web_chat_thinking': 'Web 对话思考模式',
  'ai.web_chat_max_users': 'Web 对话用户上限',
  // im
  'im.mode': '回复模式 (草稿/白名单全自动/全自动)',
  'im.rate_limit_per_min': '每分钟上限',
  'im.daily_limit': '每日上限',
  'im.kill_switch': '总停业开关 (true=禁发)',
  'im.allowed_intents': '允许的发送意图',
  'im.require_human_confirm': '需人工确认',
  'im.inject_guard': '注入防护',
  'im.allow_protocol_send': '纯协议发信总开关 (默认关)',
  'im.auto_reply_prompt': '自动回复提示词',
  // im: 自动回复 (settings.py DEFAULTS, 2026-10-21 R2 补全)
  'im.auto_reply_enabled': '启用自动回复',
  'im.auto_reply_engine': '回复引擎 (AI / 模板)',
  'im.auto_reply_persona': '回复人设',
  'im.auto_reply_max_per_hour': '每小时自动回复上限',
  'im.auto_reply_peer_cooldown_s': '同一会话冷却 (秒)',
  'im.auto_reply_max_chars': '自动回复最大字符',
  'im.auto_reply_context_turns': '自动回复上下文轮数',
  'im.auto_reply_whitelist': '自动回复白名单',
  'im.auto_reply_allow_refusal': '允许自动拒绝异物消息',
  'im.auto_reply_dry_run': '自动回复仅生成草稿（不真实发送）',
  // plugins
  'plugins.full_trust': '完全信任 (高危)',
  'plugins.market_dir': '市场目录',
  'plugins.install_dir': '安装目录',
  'plugins.market_index_url': '市场索引 URL',
  'plugins.allow_remote_index': '允许远程索引',
  'plugins.ai_review': '启用 AI 研判',
  'plugins.require_ai_review': '强制 AI 研判',
  'plugins.auto_install': '自动安装',
  'plugins.sandbox_enabled': '启用子进程沙箱',
  'plugins.sandbox_timeout_s': '沙箱超时 (秒)',
  'plugins.sandbox_mem_mb': '沙箱内存上限 (MB)',
  'plugins.enabled': '启用插件系统',
  'plugins.auto_start': '随宿主自启',
  'plugins.event_buffer': '事件缓冲条数',
  'plugins.record_unwatched_events': '记录未被订阅的事件',
  'plugins.audit_denied': '审计被拒绝的调用',
  'plugins.hook_timeout_s': 'hook 超时 (秒)',
  'plugins.restart_backoff_base': '插件重启退避基数 (秒)',
  'plugins.restart_backoff_max': '插件重启退避上限 (秒)',
  'plugins.max_restarts_per_hour': '每小时重启上限',
  // security
  'security.allow_write': '写操作总开关',
  'security.allow_order': '下单开关 (需与 allow_write 同开)',
  'security.audit_all_events': '全量审计',
  'security.redact_secrets_in_logs': '日志脱敏密钥',
  // alerts
  'alerts.enabled': '启用告警',
  'alerts.scan_on_cycle': '每轮顺手扫描',
  'alerts.scan_window_min': '扫描窗口 (分钟)',
  'alerts.webhook_url': 'Webhook 地址',
  'alerts.rules': '告警规则 JSON',
  'alerts.danmaku_flood_per_min': '弹幕洪水阈值 (条/分)',
  'alerts.gift_burst_diamond': '礼物爆发阈值 (钻石)',
  'alerts.gift_event_burst_per_min': '礼物事件爆发 (个/分)',
  'alerts.online_spike_pct': '在线暴涨阈值 (%)',
  'alerts.online_crash_pct': '在线崩盘阈值 (%)',
  'alerts.hot_speaker_count': '弹幕爆发用户阈值',
  'alerts.rank_churn': '榜单抖动阈值',
  'alerts.default_cooldown_s': '默认冷却 (秒)',
  // comment_ai (评论 AI: console/settings.py CATEGORIES, 2026-10-21 R2 补标签)
  'comment_ai.enabled': '启用评论 AI',
  'comment_ai.dry_run': '只发草稿 (不真发评论)',
  'comment_ai.persona': '人设提示词 (空=内置)',
  'comment_ai.prompt': '自定义回复提示词',
  'comment_ai.auto_discover': '自动发现自己的作品',
  'comment_ai.targets': '指定作品列表 (aweme_id)',
  'comment_ai.scan_interval_s': '扫描间隔 (秒)',
  'comment_ai.max_works': '每次扫描作品上限',
  'comment_ai.comments_per_work': '每作品拉取评论数',
  'comment_ai.max_replies_per_run': '单次回复上限',
  'comment_ai.max_replies_per_hour': '每小时回复上限',
  'comment_ai.max_chars': '回复最大字符数',
  'comment_ai.reply_to_replies': '回复楼中楼',
  'comment_ai.reply_to_self': '回复自己的评论',
  'comment_ai.require_approval': '发前需人工确认',
  'comment_ai.public_refusal': '公开发拒绝话术',
  'comment_ai.context_turns': '上下文轮数',
  'comment_ai.min_comment_chars': '最短可回复评论字符',
  'comment_ai.skip_keywords': '跳过关键词列表',
  // websearch (联网搜索: console/settings.py CATEGORIES, 2026-10-21 R2 补标签)
  'websearch.enabled': '启用联网搜索',
  'websearch.provider': '搜索源',
  'websearch.region': '地区',
  'websearch.max_results': '结果条数上限',
  'websearch.cache_ttl_s': '搜索缓存 (秒)',
  'websearch.min_interval_s': '最小请求间隔 (秒)',
  'websearch.timeout_s': '搜索超时 (秒)',
  'websearch.fetch_page': '抓取首个结果正文',
  'websearch.max_context_chars': '注入上下文最大字符',
  'websearch.safe_search': '安全搜索',
  'guest.enabled': '开启游客体验模式',
  'guest.daily_limit': '游客每日综合试用次数',
  'guest.ip_daily_limit': '单 IP 每日最大试用次数',
  'guest.fp_daily_limit': '单设备指纹每日最大试用次数',
  'guest.anti_abuse_level': '综合防刷级别',
}

/** 任务 14: 中文标签的英文版 (同一批 key, 英文模式 UI 用)。 */
export const FIELD_LABELS_EN: Record<string, string> = {
  // scheduler
  'scheduler.max_rooms': 'Max rooms watched concurrently',
  'scheduler.max_concurrent': 'Worker concurrency',
  'scheduler.per_account_qps': 'Per-account request QPS',
  'scheduler.restart_backoff_base': 'Restart backoff base (s)',
  'scheduler.restart_backoff_max': 'Restart backoff cap (s)',
  'scheduler.max_restarts_per_hour': 'Restart cap per hour',
  'scheduler.queue_maxsize': 'Room queue length',
  'scheduler.queue_overflow': 'Policy when queue is full',
  // room
  'room.poll_interval_s': 'HTTP poll interval (s)',
  'room.chat_window_s': 'Chat window (s)',
  'room.capture_danmaku': 'Capture danmaku',
  'room.capture_ws_chat': 'Capture WebSocket chat',
  'room.ws_real_uid_rooms': 'Rooms using real uid over WS',
  'room.capture_gift': 'Capture gifts',
  'room.capture_rank': 'Capture rank list',
  'room.capture_lottery': 'Capture lottery (lucky bag)',
  'room.capture_roominfo': 'Capture room info',
  'room.capture_like': 'Capture likes',
  'room.rank_types': 'Allowed rank types',
  'room.persist_samples': 'Persist samples to DB',
  'room.default_rooms': 'Default room list',
  'room.error_threshold': 'Consecutive-error circuit breaker',
  'room.stale_timeout_s': 'Stale timeout (s)',
  // record
  'record.auto': 'Auto-record monitored rooms',
  'record.max_concurrent': 'Max concurrent recordings',
  'record.resolution': 'Recording quality',
  'record.segment_s': 'Segment length (s)',
  'record.dir': 'Output dir (relative to run dir)',
  'record.audio': 'Keep audio',
  'record.min_free_gb': 'Low-disk stop threshold (GB)',
  'record.stop_on_offline': 'Stop when room goes offline',
  'record.retry_s': 'Retry interval on error (s)',
  'record.follow_interval_s': 'Follow live-check interval (s)',
  'record.retention_days': 'Retention days (0 = keep forever)',
  'record.anchor_quota_gb': 'Per-anchor recording quota (GB, 0 = unlimited)',
  'record.disk_warn_gb': 'Disk warning threshold (GB)',
  'record.cleanup_interval_s': 'Cleanup check interval (s)',
  // collection
  'collection.max_aweme_per_user': 'Max works per user',
  'collection.page_size': 'Page size',
  'collection.resume_from_cursor': 'Resume from cursor',
  'collection.dedupe': 'Local dedupe',
  'collection.capture_profile': 'Also capture profile',
  'collection.user_agent': 'Custom User-Agent',
  // retention
  'retention.raw_days': 'Raw data retention (days)',
  'retention.agg_days': 'Aggregate retention (days)',
  'retention.prune_interval_s': 'Prune scan interval (s)',
  'retention.rollup_interval_s': 'Rollup interval (s)',
  // ai
  'ai.enabled': 'Enable AI analysis',
  'ai.max_output_tokens': 'Max output tokens per call',
  'ai.temperature': 'Temperature',
  'ai.budget_per_hour_calls': 'Hourly call budget',
  'ai.result_cache_ttl_s': 'Result cache TTL (s)',
  'ai.stream_to_disk': 'Stream to disk',
  'ai.api_key_env': 'API key env var name',
  'ai.user_agent': 'AI request User-Agent',
  'ai.failover_mode': 'Model failover strategy',
  'ai.max_models': 'Max model chain length',
  'ai.max_keys_per_model': 'Max keys per model',
  'ai.provider_fail_threshold': 'Provider circuit-break threshold',
  'ai.provider_cooldown_s': 'Provider cooldown (s)',
  'ai.key_cooldown_base_s': 'Key cooldown base (s)',
  'ai.key_cooldown_max_s': 'Key cooldown cap (s)',
  'ai.request_timeout_s': 'Request timeout (s)',
  'ai.probe_interval_s': 'Probe interval (s)',
  'ai.probe_tick_s': 'Probe scheduler tick (s)',
  'ai.allow_private_base_url': 'Allow private base URL (SSRF guard)',
  'ai.desensitize_pii': 'Redact PII before sending',
  'ai.log_prompts': 'Persist prompts to disk',
  'ai.max_ctx_chars': 'Max context chars',
  'ai.system_prompt': 'System prompt',
  'ai.daily_token_budget': 'Daily token budget',
  'ai.schedule_enabled': 'Enable scheduled analysis',
  'ai.schedule_interval_min': 'Schedule interval (min)',
  'ai.schedule_task': 'Scheduled task',
  'ai.schedule_window_min': 'Analysis window (min)',
  'ai.schedule_output_format': 'Scheduled output format',
  // ai: deepseek pool / web_chat
  'ai.deepseek_pool_size': 'DeepSeek session pool size',
  'ai.deepseek_timeout_s': 'DeepSeek session timeout (s)',
  'ai.deepseek_max_sessions': 'DeepSeek max concurrent sessions',
  'ai.deepseek_session_ttl_days': 'DeepSeek session TTL (days)',
  'ai.web_chat_enabled': 'Enable web chat',
  'ai.web_chat_persona': 'Web chat persona',
  'ai.web_chat_max_chars': 'Web chat max chars',
  'ai.web_chat_history_turns': 'Web chat history turns',
  'ai.web_chat_search': 'Web chat uses web search',
  'ai.web_chat_thinking': 'Web chat thinking mode',
  'ai.web_chat_max_users': 'Web chat max users',
  // im
  'im.mode': 'Reply mode (draft / whitelist-auto / auto)',
  'im.rate_limit_per_min': 'Rate limit per minute',
  'im.daily_limit': 'Daily limit',
  'im.kill_switch': 'Kill switch (true = sending disabled)',
  'im.allowed_intents': 'Allowed send intents',
  'im.require_human_confirm': 'Require human confirm',
  'im.inject_guard': 'Injection guard',
  'im.allow_protocol_send': 'Protocol-mode send master switch (off by default)',
  'im.auto_reply_prompt': 'Auto-reply prompt',
  // im: auto reply
  'im.auto_reply_enabled': 'Enable auto reply',
  'im.auto_reply_engine': 'Reply engine (AI / template)',
  'im.auto_reply_persona': 'Reply persona',
  'im.auto_reply_max_per_hour': 'Auto replies per hour cap',
  'im.auto_reply_peer_cooldown_s': 'Per-peer cooldown (s)',
  'im.auto_reply_max_chars': 'Auto-reply max chars',
  'im.auto_reply_context_turns': 'Auto-reply context turns',
  'im.auto_reply_whitelist': 'Auto-reply whitelist',
  'im.auto_reply_allow_refusal': 'Allow auto refusal replies',
  'im.auto_reply_dry_run': 'Auto-reply drafts only (no real send)',
  // plugins
  'plugins.full_trust': 'Full trust (risky)',
  'plugins.market_dir': 'Market directory',
  'plugins.install_dir': 'Install directory',
  'plugins.market_index_url': 'Market index URL',
  'plugins.allow_remote_index': 'Allow remote index',
  'plugins.ai_review': 'Enable AI review',
  'plugins.require_ai_review': 'Require AI review',
  'plugins.auto_install': 'Auto install',
  'plugins.sandbox_enabled': 'Enable subprocess sandbox',
  'plugins.sandbox_timeout_s': 'Sandbox timeout (s)',
  'plugins.sandbox_mem_mb': 'Sandbox memory cap (MB)',
  'plugins.enabled': 'Enable plugin system',
  'plugins.auto_start': 'Auto start with host',
  'plugins.event_buffer': 'Event buffer size',
  'plugins.record_unwatched_events': 'Record unsubscribed events',
  'plugins.audit_denied': 'Audit denied calls',
  'plugins.hook_timeout_s': 'Hook timeout (s)',
  'plugins.restart_backoff_base': 'Plugin restart backoff base (s)',
  'plugins.restart_backoff_max': 'Plugin restart backoff cap (s)',
  'plugins.max_restarts_per_hour': 'Restart cap per hour',
  // security
  'security.allow_write': 'Master switch for write operations',
  'security.allow_order': 'Ordering switch (needs allow_write too)',
  'security.audit_all_events': 'Audit all events',
  'security.redact_secrets_in_logs': 'Redact secrets in logs',
  // alerts
  'alerts.enabled': 'Enable alerts',
  'alerts.scan_on_cycle': 'Scan on every cycle',
  'alerts.scan_window_min': 'Scan window (min)',
  'alerts.webhook_url': 'Webhook URL',
  'alerts.rules': 'Alert rules JSON',
  'alerts.danmaku_flood_per_min': 'Danmaku flood threshold (/min)',
  'alerts.gift_burst_diamond': 'Gift burst threshold (diamonds)',
  'alerts.gift_event_burst_per_min': 'Gift event burst (/min)',
  'alerts.online_spike_pct': 'Online spike threshold (%)',
  'alerts.online_crash_pct': 'Online crash threshold (%)',
  'alerts.hot_speaker_count': 'Hot speaker count threshold',
  'alerts.rank_churn': 'Rank churn threshold',
  'alerts.default_cooldown_s': 'Default cooldown (s)',
  // comment_ai
  'comment_ai.enabled': 'Enable comment AI',
  'comment_ai.dry_run': 'Draft only (no real posting)',
  'comment_ai.persona': 'Persona prompt (empty = built-in)',
  'comment_ai.prompt': 'Custom reply prompt',
  'comment_ai.auto_discover': 'Auto discover own works',
  'comment_ai.targets': 'Target aweme_id list',
  'comment_ai.scan_interval_s': 'Scan interval (s)',
  'comment_ai.max_works': 'Max works per scan',
  'comment_ai.comments_per_work': 'Comments fetched per work',
  'comment_ai.max_replies_per_run': 'Max replies per run',
  'comment_ai.max_replies_per_hour': 'Max replies per hour',
  'comment_ai.max_chars': 'Max reply chars',
  'comment_ai.reply_to_replies': 'Reply to nested replies',
  'comment_ai.reply_to_self': 'Reply to own comments',
  'comment_ai.require_approval': 'Require approval before posting',
  'comment_ai.public_refusal': 'Publicly post refusal text',
  'comment_ai.context_turns': 'Context turns',
  'comment_ai.min_comment_chars': 'Min comment chars to reply',
  'comment_ai.skip_keywords': 'Skip keywords',
  // websearch
  'websearch.enabled': 'Enable web search',
  'websearch.provider': 'Search provider',
  'websearch.region': 'Region',
  'websearch.max_results': 'Max results',
  'websearch.cache_ttl_s': 'Search cache TTL (s)',
  'websearch.min_interval_s': 'Min request interval (s)',
  'websearch.timeout_s': 'Search timeout (s)',
  'websearch.fetch_page': 'Fetch first result page',
  'websearch.max_context_chars': 'Max context chars injected',
  'websearch.safe_search': 'Safe search',
  'guest.enabled': 'Enable Guest Trial Mode',
  'guest.daily_limit': 'Daily Trial Parses per Guest',
  'guest.ip_daily_limit': 'Daily Max Parses per IP',
  'guest.fp_daily_limit': 'Daily Max Parses per Device Fingerprint',
  'guest.anti_abuse_level': 'Anti-Abuse Strictness Level',
}

/** 任务 14: 按语言取字段标签; panel 只下发 key, 前端负责显示名。 */
export function fieldLabel(path: string, key: string): string {
  return getLang() === 'en' ? (FIELD_LABELS_EN[path] ?? key) : (FIELD_LABELS[path] ?? key)
}

export type Kind = 'bool' | 'int' | 'float' | 'enum' | 'str' | 'list'

/** 类型判定容错: type 缺失或换名时按 value 的运行时类型兜底。 */
export function kindOf(f: SettingsPanelField): Kind {
  if (ENUM_OPTIONS[f.path]) return 'enum'
  const t = (f.type ?? '').toLowerCase()
  if (t === 'bool' || t === 'boolean') return 'bool'
  if (t === 'int' || t === 'integer') return 'int'
  if (t === 'float' || t === 'number' || t === 'double') return 'float'
  if (t === 'list' || t === 'array' || t === 'json') return 'list'
  if (t === 'str' || t === 'string' || t === 'text') return 'str'
  if (Array.isArray(f.value)) return 'list'
  if (typeof f.value === 'boolean') return 'bool'
  if (typeof f.value === 'number') return Number.isInteger(f.value) ? 'int' : 'float'
  return 'str'
}

export function isStringList(v: unknown): v is string[] {
  return Array.isArray(v) && v.every((x) => typeof x === 'string')
}

export function toText(v: unknown): string {
  if (v === null || v === undefined) return ''
  if (typeof v === 'string') return v
  if (typeof v === 'number' || typeof v === 'boolean') return String(v)
  if (Array.isArray(v)) return v.filter((x) => typeof x === 'string').join(', ')
  return JSON.stringify(v)
}

/** 把 settings.<cat>.<key> 的完整路径转成 (路径, 当前值文本), 供确认弹窗展示。 */
export function pickPaths(
  values: Record<string, Dict> | undefined,
  paths: string[],
): [string, string][] {
  const out: [string, string][] = []
  for (const p of paths) {
    const i = p.indexOf('.')
    const cat = p.slice(0, i)
    const key = p.slice(i + 1)
    out.push([p, toText(cat ? values?.[cat]?.[key] : undefined)])
  }
  return out
}

/* 契约差异 (相对 src/types.ts 的 SettingPanel / SettingField):
 * - panel 顶层是 {revision, categories, danger_flags}; categories[].fields[].path 才是写入用的 key,
 *   types.ts 里的 key/label/desc/default/options/dangerous 后端都不下发。
 * - 危险标记字段名是 danger, 不是 dangerous。
 * - type 只有 bool|int|float|list|str, 没有 enum; 枚举选项来自 settings.py 的 ENUMS, 需前端补。
 * - danger_flags.allow_order 是 order_allowed() 的结果 (allow_write && allow_order), 不是开关本身。
 * - LlmProvider 用 id 而非 provider_id; 模型用 model_name + 独立 id; 密钥用 id + secret_masked/secret_tail。
 * - Account 用 label/note/cookie_count/material, 没有 nickname/sec_uid/enabled/has_cookies;
 *   AccountPatch 只接受 label/cookies/note。
 */
