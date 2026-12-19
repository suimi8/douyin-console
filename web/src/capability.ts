// 运维探针实时响应契约 (GET /api/capability/live & POST /api/capability/probe)
// 与历史协议参考元信息（保留所有导出符号兼容，事实已与当前代码与 bdms v1.0.1.20 对齐）。

import { t } from './i18n'

export type LiveCapStatus = 'ready' | 'gated' | 'limited' | 'standby' | 'degraded'

export interface LiveSigningDiag {
  node_available: boolean
  node_path?: string
  bdms_version: string
  bdms_size_bytes: number
  bridge_ok: boolean
  latency_ms: number | null
  sample_len: number
  web_sign_ok: boolean
  xbogus_ok: boolean
  desktop_abogus_ok: boolean
  error?: string
}

export interface LiveGatesState {
  allow_write: boolean
  im_kill_switch: boolean
  im_mode: string
  im_allow_protocol_send: boolean
  im_require_human_confirm: boolean
  im_auto_reply_enabled: boolean
  im_auto_reply_dry_run: boolean
  im_real_send_ready: boolean
  im_blockers: string[]
  comment_ai_enabled: boolean
  comment_dry_run: boolean
  comment_real_send_ready: boolean
}

export interface LiveChannelItem {
  host: string
  protocol: string
  role: string
  auth: string
  status: LiveCapStatus | string
  note: string
}

export interface LiveCapabilityItem {
  id: string
  group: string
  name: string
  status: LiveCapStatus | string
  summary: string
  caveat?: string
}

export interface LiveWsClient {
  account_id?: string
  running?: boolean
  channel?: string
  frames?: number
  parsed?: number
  stored?: number
  messages?: number
  reconnects?: number
  last_error?: string | null
  last_frame_at?: string | number | null
  db_total?: number | null
}

export interface LiveCapabilityResp {
  ok: boolean
  checked_at: number
  accounts_count: number
  signing: LiveSigningDiag
  mstoken?: Record<string, unknown>
  ws: {
    clients: LiveWsClient[]
    running_count: number
  }
  gates: LiveGatesState
  channels: LiveChannelItem[]
  capabilities: LiveCapabilityItem[]
}

// ---------------------------------------------------------------- 向后兼容导出（已同步当前事实）

export type Status = 'done' | 'partial' | 'todo' | 'blocked'

export interface CapItem {
  name: string
  status: Status
  detail: string
}

export interface Channel {
  host: string
  kind: string
  dir: 'send' | 'recv' | 'both'
  note: string
}

export const CHANNELS: Channel[] = [
  {
    host: 'www.douyin.com / www-hj.douyin.com',
    kind: 'HTTPS JSON',
    dir: 'both',
    get note() { return t('opsEx.cap.ch1Note') },
  },
  {
    host: 'live.douyin.com',
    kind: 'HTTPS + WSS',
    dir: 'recv',
    get note() { return t('opsEx.cap.ch2Note') },
  },
  {
    host: 'imapi.douyin.com',
    get kind() { return t('opsEx.cap.ch3Kind') },
    dir: 'both',
    get note() { return t('opsEx.cap.ch3Note') },
  },
  {
    host: 'frontier-im.douyin.com',
    kind: 'WSS /ws/v2 (fpid=9)',
    dir: 'recv',
    get note() { return t('opsEx.cap.ch4Note') },
  },
]

export const CAPS: CapItem[] = [
  {
    get name() { return t('opsEx.cap.c1Name') },
    status: 'done',
    get detail() { return t('opsEx.cap.c1Detail') },
  },
  {
    get name() { return t('opsEx.cap.c2Name') },
    status: 'done',
    get detail() { return t('opsEx.cap.c2Detail') },
  },
  {
    get name() { return t('opsEx.cap.c3Name') },
    status: 'done',
    get detail() { return t('opsEx.cap.c3Detail') },
  },
  {
    get name() { return t('opsEx.cap.c4Name') },
    status: 'done',
    get detail() { return t('opsEx.cap.c4Detail') },
  },
  {
    get name() { return t('opsEx.cap.c5Name') },
    status: 'partial',
    get detail() { return t('opsEx.cap.c5Detail') },
  },
]

export const SEND_QUERY: { key: string; sample: string; note: string }[] = [
  { key: 'msToken', get sample() { return t('opsEx.cap.q1Sample') }, get note() { return t('opsEx.cap.q1Note') } },
  { key: 'a_bogus', get sample() { return t('opsEx.cap.q2Sample') }, get note() { return t('opsEx.cap.q2Note') } },
  { key: 'verifyFp', sample: 'verify_…', get note() { return t('opsEx.cap.q3Note') } },
  { key: 'fp', sample: 'verify_…', get note() { return t('opsEx.cap.q4Note') } },
]

export const SEND_HEADERS = [
  'x-secsdk-web-signature',
  'x-ms-stub',
  'x-tt-session-dtrait',
  'bd-ticket-guard-client-data',
  'bd-ticket-guard-ree-public-key',
  'bd-ticket-guard-web-sign-type: 1',
  'bd-ticket-guard-web-version: 2',
  'bd-ticket-guard-version: 2',
  'Content-Type: application/x-protobuf',
]

export interface Task {
  id: string
  title: string
  status: Status
  priority: number
  approach: string
  files: string
}

/** 历史开发任务已归档，运维探针页改由 GET /api/capability/live 实时驱动。 */
export const TASKS: Task[] = []

/** 历史逆向勘误已归档，不再在生产运维面板展示过时结论。 */
export const PITFALLS: { wrong: string; right: string }[] = []
