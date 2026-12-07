// 运维探针实时响应契约 (GET /api/capability/live & POST /api/capability/probe)
// 与历史协议参考元信息（保留所有导出符号兼容，事实已与当前代码与 bdms v1.0.1.20 对齐）。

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
    note: '作品/评论/收藏/喜欢/资料/足迹。已接入 bdms v1.0.1.20 a_bogus + x-secsdk-web-signature 双签与 X-Bogus 自动容灾。',
  },
  {
    host: 'live.douyin.com',
    kind: 'HTTPS + WSS',
    dir: 'recv',
    note: '直播间信息/人气榜/弹幕/礼物/在线榜单，支持冷启动 6 分区并发预热。',
  },
  {
    host: 'imapi.douyin.com',
    kind: 'HTTPS Protobuf (/v1/message/send 等)',
    dir: 'both',
    note: '私信会话同步与历史拉取完全可用；Web 纯协议发信需显式开启 im.allow_protocol_send，实测部分会话存在 KICK 掉线风险，陌生人首信受上游拦截。',
  },
  {
    host: 'frontier-im.douyin.com',
    kind: 'WSS /ws/v2 (fpid=9)',
    dir: 'recv',
    note: '收 IM 实时推送（事件驱动，无需 subscribe 帧），仅发文本 "hi" 心跳；默认按需启动避免与浏览器会话互踢。',
  },
]

export const CAPS: CapItem[] = [
  {
    name: 'Web a_bogus + x-secsdk-web-signature 双签',
    status: 'done',
    detail:
      '已接入真实 bdms v1.0.1.20（Node 常驻桥）+ 纯 Python web_sign + X-Bogus 自动容灾回退。',
  },
  {
    name: 'msToken 自动刷新守护',
    status: 'done',
    detail:
      'console/mstoken.py 常驻守护剩余 <8h 自动轮换，失败指数退避，支撑账号签名底座。',
  },
  {
    name: '作品 / 评论 / 收藏 / 喜欢 / 足迹采集',
    status: 'done',
    detail:
      'POST 收藏双签顺序与 X-MS-STUB 已对齐，喜欢列表自动 X-Bogus 容灾；PC Web 未开放独立私密日常端点。',
  },
  {
    name: 'IM Protobuf 编解码与 WS 实时收信',
    status: 'done',
    detail:
      'console/im_proto.py 无损编解码、会话/消息落库、peer 过滤、原子限额与 console/im_ws.py 推送收信闭环。',
  },
  {
    name: 'IM 协议发信（SendGate 五道闸门）',
    status: 'partial',
    detail:
      '五道闸门（allow_write / kill_switch / im.mode / allow_protocol_send / 频控）全闭环；部分会话纯协议发信仍有平台 KICK 风险。',
  },
]

export const SEND_QUERY: { key: string; sample: string; note: string }[] = [
  { key: 'msToken', sample: '(184 字符)', note: '会话 token，由 console/mstoken.py 守护自动轮换' },
  { key: 'a_bogus', sample: '(188/192 字符)', note: 'Web 请求签名 —— 由真实 bdms v1.0.1.20 Node 桥实时生成，异常时容灾回退 X-Bogus' },
  { key: 'verifyFp', sample: 'verify_…', note: '对应 cookie 中的 s_v_web_id' },
  { key: 'fp', sample: 'verify_…', note: '与 verifyFp 同值' },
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
