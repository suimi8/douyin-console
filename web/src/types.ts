import { t } from './i18n'

// 后端类型定义。
//
// 字段全部对照后端源码核实过 (console/api.py, settings.py, accounts.py,
// im.py, im_send.py, plugin_host.py, plugin_market.py, store.py 的表结构)。
// 拿不准的一律用 unknown 索引签名兜底, 不要凭想象补字段。

export type Json =
  | string | number | boolean | null
  | Json[] | { [k: string]: Json }

// ---------------------------------------------------------------- 通用
export interface Health {
  ok?: boolean
  status?: string
  [k: string]: unknown
}

/** GET /api/features -> {categories[], summary, known_webcast_paths} */
export interface FeatureRow {
  id: string
  desc?: string
  backend?: string
  /** ready | probe | blocked | derived */
  status?: string
  status_label?: string
  /** 被阻塞/待探测时的具体原因 */
  needs?: string[]
}
export interface FeatureCategory {
  key: string
  name?: string
  features?: FeatureRow[]
  counts?: Record<string, number>
}
export interface Features {
  categories?: FeatureCategory[]
  summary?: Record<string, number | string | boolean>
  known_webcast_paths?: Json[]
  [k: string]: unknown
}

// ---------------------------------------------------------------- 采集
/** im/collector rooms 实际把统计放在 stats 里, 计数键不是 danmaku_count。 */
export interface RoomStats {
  danmaku?: number
  gifts?: number
  samples?: number
  ranks?: number
  lottery?: number
  errors?: number
}
export interface Room {
  room_id: string
  lottery_id?: string
  anchor_id?: string
  anchor_name?: string
  collecting?: boolean
  stopping?: boolean
  uptime_s?: number
  last_ts?: string | number | null
  last_error?: string | null
  stats?: RoomStats
  [k: string]: unknown
}
export interface CollectorStatus {
  running?: boolean
  rooms?: number
  active?: number
  [k: string]: unknown
}
export interface DanmakuItem {
  nickname?: string
  content?: string
  [k: string]: unknown
}

// ---------------------------------------------------------------- 分析
export interface SeriesPoint {
  t?: string
  bucket?: string
  value?: number
  [k: string]: unknown
}

// ---------------------------------------------------------------- 告警
/** 规则没有 enabled 字段; PUT 是整体替换且只接受生效规则。 */
export interface AlertRule {
  key: string
  label?: string
  severity?: string
  threshold?: number
  window_s?: number
  cooldown_s?: number
  comparator?: string
  unit?: string
  metric?: string
  custom?: boolean
  [k: string]: unknown
}
/** severity 实测: info | warn | critical */
export interface AlertEvent {
  [k: string]: unknown
}

// ---------------------------------------------------------------- 多平台元数据
export interface PlatformSpec {
  platform_id: string
  name: string
  name_en: string
  icon: string
  color: string
  status: 'active' | 'beta' | 'planned' | string
  description?: string
  description_en?: string
  auth_methods?: string[]
  capabilities?: string[]
  required_cookies?: string[]
  optional_cookies?: string[]
  api_prefix?: string
  plugin_namespace?: string
  sort_order?: number
  account_count?: number
  installed_plugin_count?: number
  dedicated_plugin_count?: number
  market_plugin_count?: number
}

// ---------------------------------------------------------------- 账号
/** public 字段: label/note/platform/created_at/last_used/cookie_count/material/enabled/is_default。 */
export interface AccountProfile {
  nickname?: string
  avatar_url?: string
  uid?: string
  sec_uid?: string
  handle?: string
  signature?: string
  follower_count?: number
  following_count?: number
  aweme_count?: number
  favorited_count?: number
  vip_label?: string
  ip_location?: string
  fetched_at?: number
}

export interface Account {
  account_id: string
  platform?: string
  label?: string
  note?: string
  created_at?: string | number
  last_used?: string | number | null
  cookie_count?: number
  material?: unknown
  enabled?: boolean
  is_default?: boolean
  profile?: AccountProfile
  [k: string]: unknown
}

/** POST /accounts/import 读后端本机文件; 粘贴 Cookie 走 POST /accounts {cookies:{}}。 */
export interface AccountImportIn {
  label: string
  cookie_file?: string
  note?: string
}
/** PATCH 接受 label/cookies/note/enabled。 */
export interface AccountPatch {
  label?: string
  cookies?: Record<string, string>
  note?: string
  enabled?: boolean
}

/** GET /api/accounts/{id}/tasks */
export interface AccountTaskCollector {
  active_rooms?: number
  max_rooms?: number
  rooms?: {
    room_id?: string
    title?: string
    collecting?: boolean
    stopping?: boolean
    [k: string]: unknown
  }[]
}

export interface AccountTaskSchedule {
  follow_enabled?: boolean
  follow_interval_min?: number
  follow_limit?: number
}

export interface AccountTasksResp {
  account_id?: string
  default?: boolean
  enabled?: boolean
  running?: boolean
  collector?: AccountTaskCollector
  schedule?: AccountTaskSchedule
}

export interface AccountTaskSyncTarget {
  account_id: string
  ok: boolean
  added?: number
  removed?: number
  error?: string
}

/** POST /api/accounts/{id}/tasks/sync */
export interface AccountTaskSyncResp {
  ok?: boolean
  source_account_id?: string
  targets?: AccountTaskSyncTarget[]
  error?: string
  errors?: string[]
}

// ---------------------------------------------------------------- 设置
/** GET /api/settings/panel -> {revision, categories[{key,label,desc,fields[]}], danger_flags} */
export interface SettingField {
  /** 写入时用的完整路径, 例如 security.allow_write */
  path: string
  key?: string
  value?: Json
  /** bool | int | float | list | str —— 没有 enum 类型 */
  type?: string
  min?: number
  max?: number
  /** 危险标记叫 danger, 不是 dangerous */
  danger?: boolean
  [k: string]: unknown
}
export interface SettingCategory {
  key: string
  label?: string
  desc?: string
  fields?: SettingField[]
}
export interface SettingPanel {
  revision?: number
  categories?: SettingCategory[]
  danger_flags?: Record<string, boolean>
  [k: string]: unknown
}
/** PATCH /api/settings body 必须是这个形状, 不是直接 key-value。 */
export interface SettingsPatchIn {
  patch: Record<string, Json>
  confirm?: boolean
}
/** 枚举选项只存在于 settings.py 的 ENUMS, 后端不下发。 */
export const ENUM_OPTIONS: Record<string, { value: string; label: string }[]> = {
  'llm.mode': [
    { value: 'serial', get label() { return t('opsEx.types.enum.serial') } },
    { value: 'parallel', get label() { return t('opsEx.types.enum.parallel') } },
  ],
  'llm.provider_order': [],
  'im.mode': [
    { value: 'draft', get label() { return t('opsEx.types.enum.draft') } },
    { value: 'assist', get label() { return t('opsEx.types.enum.assist') } },
    { value: 'auto', get label() { return t('opsEx.types.enum.auto') } },
  ],
  'plugins.full_trust': [
    { value: 'false', get label() { return t('opsEx.types.enum.off') } },
    { value: 'true', get label() { return t('opsEx.types.enum.on') } },
  ],
}

// ---------------------------------------------------------------- LLM
/** 主键是 id; 计数是 model_count/cred_count/cred_active; 状态是 state。 */
export interface LlmProvider {
  id: string
  name?: string
  kind?: string
  base_url?: string
  enabled?: boolean
  /** unknown | ok | cooldown | open */
  state?: string
  last_error?: string | null
  model_count?: number
  cred_count?: number
  cred_active?: number
  [k: string]: unknown
}
export interface LlmModel {
  /** 模型名在 model_name, id 是独立主键 */
  id: string
  model_name?: string
  provider_id?: string
  enabled?: boolean
  state?: string
  [k: string]: unknown
}
/** 凭据用 id + secret_masked/secret_tail/state; 默认绝不回显明文。 */
export interface LlmCredential {
  id: string
  provider_id?: string
  label?: string
  state?: string
  secret_masked?: string
  secret_tail?: string
  last_used_at?: string | number | null
  [k: string]: unknown
}

/** GET /api/llm/providers 里用于判断能不能跑 AI 的字段 */
export interface ChainPreviewRow {
  id?: string
  available?: boolean
  unavailable_reason?: string
  [k: string]: unknown
}

// ---------------------------------------------------------------- AI 报告
export type ReportFormat = 'markdown' | 'html' | 'text'
export type AnalyzeTask = 'full' | 'live' | 'works' | 'users' | 'im' | 'alerts'

/** 表 ai_reports 的真实列。content/html 统一是 rendered。 */
export interface AiReport {
  /** 形如 ai_<ms>_<task>_<fmt> */
  id: string
  task?: AnalyzeTask
  output_format?: ReportFormat
  /** 没有 title 列, 列表标题只能用 summary 兜底 */
  summary?: string
  /** 结构化 JSON 字符串 */
  payload?: string
  /** 按 output_format 决定内容形态 */
  rendered?: string
  provider?: string
  model?: string
  room_id?: string
  account_id?: string
  elapsed_ms?: number
  /** float 秒 (epoch), 不是 ISO 字符串 */
  created_at?: number
  [k: string]: unknown
}
/** GET /api/ai/analyze/tasks 目前只返回 tasks[]/output_formats[]/scheduler, 不含可用性。 */
export interface AnalyzeTasksResp {
  tasks?: string[]
  output_formats?: string[]
  scheduler?: Json
}
export interface AiStatsResp {
  runs?: number
  ok?: number
  failed?: number
  cache_hit?: number
  injection_flagged?: number
  scheduler?: Json
  [k: string]: unknown
}

// ---------------------------------------------------------------- IM
/** 真实只有 account_id/label/conversations/messages, 没有 nickname/uid/last_sync_at。 */
export interface ImAccount {
  account_id: string
  label?: string
  conversations?: number
  messages?: number
}
/** im_conversations 表 SELECT *。没有 nickname/avatar/unread/last_message。 */
export interface ImConversation {
  account_id?: string
  conversation_id: string
  peer_uid?: string
  peer_sec_uid?: string
  conversation_short_id?: string
  conv_type?: number
  create_time?: number | string
  update_time?: number | string
  synced_at?: string | number
}
/** im_messages 表行。没有 message_id/sender_name/is_self; create_time 是毫秒。 */
export interface ImMessage {
  server_message_id?: string
  conversation_id: string
  conversation_short_id?: string
  message_type?: number
  sender_uid?: string
  sec_sender?: string
  content?: string
  ext?: string
  /** 毫秒 */
  create_time?: number
  status?: number
}
/** 真实形状是 {gates:{...}, blocked_reasons:[]} */
export interface SendGates {
  gates: {
    dry_run?: boolean
    confirm?: boolean
    'security.allow_write'?: boolean
    'security.allow_order'?: boolean
    'im.kill_switch'?: boolean
    'im.mode'?: string
    'im.rate_limit_per_min'?: number
    'im.daily_limit'?: number
    'im.require_human_confirm'?: boolean
  }
  blocked_reasons?: string[]
}

// ---------------------------------------------------------------- 插件
/** GET /api/plugins 返回 {plugins, host, catalog}, 不是裸数组。 */
export interface PluginListResp {
  plugins?: PluginRecord[]
  host?: HostStatus
  catalog?: PluginCatalog
}
export interface PluginCatalog {
  permissions?: PermissionInfo[]
  ui?: Json[]
  platform_version?: string
}
export interface PermissionInfo {
  name: string
  desc?: string
  group?: string
  dangerous?: boolean
}
/** 状态字段叫 state 不叫 status; 列表里的崩溃次数是 crashes (restarts 只在 /health)。 */
export interface PluginRecord {
  plugin_id: string
  name?: string
  version?: string
  author?: string
  description?: string
  enabled?: boolean
  /** loaded | enabled | disabled | broken | crashed | ... */
  state?: string
  permissions?: string[]
  event_subscriptions?: string[]
  ui_panels?: Json[]
  handler_errors?: Json[]
  unhandled_events?: number
  subscriptions?: number
  kind?: string
  source?: string
  crashes?: number
  last_error?: string | null
  last_error_at?: string | number | null
  [k: string]: unknown
}
export interface HostStatus {
  full_trust?: boolean
  [k: string]: unknown
}
export interface PluginHealth {
  restarts?: number
  healthy?: boolean
  task_state?: string
  context?: Json
  validation?: Json
  full_trust?: boolean
  [k: string]: unknown
}
export interface PluginEventsResp {
  registry?: Json[]
  recent?: Json[]
  bus?: Json
  subscriptions?: Json[]
}
/** 市场条目。manifest 解析失败时 name/version/permissions 字段缺失而非空值。 */
export interface MarketEntry {
  plugin_id: string
  name?: string
  version?: string
  author?: string
  description?: string
  valid?: boolean
  error?: string
  /** dir | zip */
  kind?: string
  sha256?: string
  path?: string
  size?: number
  zip_files?: number
  permissions?: string[]
  event_subscriptions?: string[]
  source?: string
  remote_only?: boolean
  categories?: string[]
  license?: string
  homepage?: string
  download_url?: string
  manifest?: Json
  [k: string]: unknown
}
export interface MarketCheck {
  /** 后端保证有这个字段, 但仍容错 */
  ok?: boolean
  plugin_id?: string
  sha256?: string
  kind?: string
  permissions?: string[]
  dangerous_permissions?: string[]
  events?: string[]
  errors?: string[]
  warnings?: string[]
}
/** POST /api/plugins/market/install 不带 confirm:true 会返回 428 */
export interface MarketInstallIn {
  plugin_id: string
  expect_sha256?: string
  confirm: boolean
}

// ---------------------------------------------------------------- SaaS 用户体系与会员分级
export interface SaaSUser {
  id: string
  username: string
  role: 'admin' | 'user'
  status: 'active' | 'disabled'
  note?: string
  created_at: number
  last_login_at?: number | null
  account_count?: number
  // 会员等级与配额管控
  vip_level?: number
  vip_name?: string
  vip_badge?: string
  vip_expire_at?: number | null
  days_left?: number | null
  quota_daily_limit?: number
  quota_daily_used?: number
  quota_remaining?: number
  max_accounts?: number
  max_concurrency?: number
  features?: string[]
}

// ---------------------------------------------------------------- 操作审计日志
export interface AuditLogItem {
  id: number
  created_at: number
  user_id: string
  username: string
  role: string
  client_ip: string
  user_agent: string
  action_group: string
  action_name: string
  target_res: string
  status: 'SUCCESS' | 'FAILED' | 'BLOCKED' | 'ERROR'
  cost_quota: number
  duration_ms: number
  details_json: string
}

export interface AuditStats {
  total_logs: number
  today_logs: number
  today_quota_cost: number
  failed_count: number
}

export interface VIPTierConfig {
  tier: number
  name: string
  badge: string
  daily_quota: number
  max_accounts: number
  max_concurrency: number
  features: string[]
  desc: string
}

export interface UserVIPProfile {
  user_id: string
  username: string
  role: string
  vip_level: number
  vip_name: string
  vip_badge: string
  vip_expire_at: number | null
  days_left: number | null
  quota_daily_limit: number
  quota_daily_used: number
  quota_remaining: number
  max_accounts: number
  max_concurrency: number
  features: string[]
  all_tiers: Record<string | number, VIPTierConfig>
}

