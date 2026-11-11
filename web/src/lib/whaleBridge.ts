/**
 * 大肥鱼（whale）桥接：origin 白名单、postMessage 信封、健康探测、
 * 既有 `chat_stream` SSE 帧的转发与去重（design §2.4 L9 / §2.6）。
 *
 * 约束（T2-3）：
 * - 发送一律 `postMessage(msg, WHALE_ORIGIN)`，绝不使用 `"*"`；
 * - 收包校验 `origin` 与 `source === iframe.contentWindow`；
 * - 不新增端点、不做轮询式定时器（无间隔计时器、无长连事件源），
 *   定时行为全部由调用方的 `setTimeout` 链驱动；
 * - 消息体永不含 console token 与推流码。
 */

/** iframe / postMessage 的唯一合法目标源；任何发送都不得用 `"*"`。 */
export const WHALE_ORIGIN = 'http://127.0.0.1:8017'

/** 大肥鱼前端入口（iframe `src`）；与 `WHALE_ORIGIN` 同源，零反代。 */
export const WHALE_IFRAME_URL = `${WHALE_ORIGIN}/`

/** 健康口径（T2-2.3）：`status==="ok"` 且 `mode ∈ {mock,gateway}`。 */
export const WHALE_MODES = ['mock', 'gateway'] as const

export type WhaleState = 'idle' | 'starting' | 'running' | 'external' | 'error' | 'degraded'

/** 子页 `whale:state.error.code` 的四个可判定档（design §2.6.2）。 */
export type WhaleErrorCode =
  | 'gateway_unreachable'
  | 'unauthorized'
  | 'credential_blocked'
  | 'tts_failed'

/** 5 项开播就绪自检（url/key/source/host/dns）。 */
export type WhaleReadyItem = {
  key: 'url' | 'key' | 'source' | 'host' | 'dns'
  ok: boolean
  reason?: string
}

/** 主音源（T2-3.4）：抖音拉流 / 鲸鱼娘 TTS / 静音。 */
export type WhaleAudioPrimary = 'douyin_stream' | 'whale_tts' | 'mute'

/** 本项目 → 大肥鱼：观众弹幕（`msg_id` 供对侧幂等入队）。 */
export type WhaleDanmaku = {
  msg_id: string
  user: string
  content: string
  ts: number
  is_gift: boolean
  gift_name?: string
  /** 弹幕口令命中的礼物数量（礼物目录缺失时为 1，供对侧动作分档）。 */
  gift_count?: number
  diamond?: number
}

/** 本项目 → 大肥鱼：礼物事件。 */
export type WhaleGift = {
  msg_id: string
  user: string
  gift: string
  count: number
  /** 与 `count` 同源的数量快照；`count` 是既有必填字段，这里只做冗余可读。 */
  gift_count?: number
  diamond?: number
  ts: number
}

/** 子页动作回执的四档相位（design §2.6.3）。 */
export type WhaleActionPhase = 'queued' | 'started' | 'ended' | 'dropped'

/** `dropped` 回执的六个可判定原因；不在表内的整条丢弃。 */
export type WhaleDropReason =
  | 'preempted'
  | 'queue_full'
  | 'rate_limited'
  | 'asset_missing'
  | 'flood_degraded'
  | 'vrm_not_ready'

/** 子页 → 本项目：动作回执；`msg_id`/`phase`/`ts` 兼容旧子页可缺省。 */
export type WhaleActionAck = {
  msg_id?: string
  action: string
  phase?: WhaleActionPhase
  source?: string
  reason?: WhaleDropReason
  ts?: number
}

/** 弹幕订阅通道：服务端拉流 / 抽屉中转 / 无（主通道不可用）。 */
export type WhaleFeedMode = 'server_pull' | 'drawer_relay' | 'none'

/** 是否正在说话的三档；`unknown` 不臆造。 */
export type WhaleSpeaking = 'silent' | 'speaking' | 'unknown'

/** 子页状态帧的 data：既有 `state/reason/code` + 回执增量字段（`state` 可缺省）。 */
export type WhaleStateData = {
  state?: WhaleState
  reason?: string
  code?: WhaleErrorCode
  action?: string
  speaking?: WhaleSpeaking
  speaking_source?: string
  engine?: string
  feed_mode?: WhaleFeedMode
  channel?: WhaleFeedMode
  queue?: number
  dropped?: number
}

const ACTION_PHASES: readonly string[] = ['queued', 'started', 'ended', 'dropped']

const DROP_REASONS: readonly string[] = [
  'preempted',
  'queue_full',
  'rate_limited',
  'asset_missing',
  'flood_degraded',
  'vrm_not_ready',
]

/** 合法但字段残缺的桥接帧计数（只在本进程内可读，不做持久化）。 */
let rejectedCount = 0

/** 供抽屉/调试自证：字段非法的已知帧条数。 */
export function whaleRejectedCount(): number {
  return rejectedCount
}

/** 判别联合：`switch (msg.type)` 即可收窄 `data`，无需类型断言。 */
export type BridgeMsg =
  | { v: 1; type: 'hello'; nonce: string; ts: number }
  | { v: 1; type: 'ready'; nonce?: string; ts: number; data: { items: readonly WhaleReadyItem[] } }
  | { v: 1; type: 'state'; ts: number; data: WhaleStateData }
  | { v: 1; type: 'whale:state'; ts: number; data: WhaleStateData }
  | { v: 1; type: 'whale:action'; ts: number; data: WhaleActionAck }
  | { v: 1; type: 'whale:danmaku'; ts: number; data: WhaleDanmaku }
  | { v: 1; type: 'whale:gift'; ts: number; data: WhaleGift }
  | { v: 1; type: 'whale:model'; ts: number; data: { provider: string; model: string } }
  | { v: 1; type: 'whale:audio'; ts: number; data: { primary: WhaleAudioPrimary; muted: boolean } }

/** 发送：白名单 origin，`win` 为空时静默跳过（不抛错、不落日志）。 */
export function postToWhale(win: Window | null, msg: BridgeMsg): void {
  if (!win) return
  win.postMessage(msg, WHALE_ORIGIN)
}

/**
 * 收包校验：origin 白名单 + `source` 必须是本抽屉的 iframe 窗口。
 * 不合规一律返回 `null`，由调用方决定是否计数（不在这里 console.warn）。
 */
export function parseWhaleMessage(ev: MessageEvent, expected: Window | null): BridgeMsg | null {
  if (!expected || ev.source !== expected) return null
  if (ev.origin !== WHALE_ORIGIN) return null
  const raw: unknown = ev.data
  if (!raw || typeof raw !== 'object') return null
  const cand = raw as { v?: unknown; type?: unknown; ts?: unknown; data?: unknown }
  if (cand.v !== 1 || typeof cand.type !== 'string' || typeof cand.ts !== 'number') return null
  if (cand.type === 'whale:action') {
    const data = cand.data
    if (!data || typeof data !== 'object') {
      rejectedCount += 1
      return null
    }
    const ack = data as { action?: unknown; phase?: unknown; reason?: unknown }
    if (typeof ack.action !== 'string' || ack.action === '') {
      rejectedCount += 1
      return null
    }
    if (
      ack.phase !== undefined &&
      (typeof ack.phase !== 'string' || !ACTION_PHASES.includes(ack.phase))
    ) {
      rejectedCount += 1
      return null
    }
    if (
      ack.reason !== undefined &&
      (typeof ack.reason !== 'string' || !DROP_REASONS.includes(ack.reason))
    ) {
      rejectedCount += 1
      return null
    }
  }
  return raw as BridgeMsg
}

/** 只接受白名单内的消息类型，其余（含未来新增类型）丢弃。 */
export function isKnownBridgeType(t: string): boolean {
  switch (t) {
    case 'hello':
    case 'ready':
    case 'state':
    case 'whale:state':
    case 'whale:action':
    case 'whale:danmaku':
    case 'whale:gift':
    case 'whale:model':
    case 'whale:audio':
      return true
    default:
      return false
  }
}

export type WhaleHealth = {
  ok: boolean
  status?: string
  mode?: string
  reason?: string
}

/** `GET :8017/api/health`，带超时；不新增端点、不抛异常。 */
export async function probeWhaleHealth(timeoutMs = 2800): Promise<WhaleHealth> {
  const ctl = new AbortController()
  const timer = window.setTimeout(() => ctl.abort(), timeoutMs)
  try {
    const res = await fetch(`${WHALE_ORIGIN}/api/health`, {
      signal: ctl.signal,
      cache: 'no-store',
    })
    if (!res.ok) return { ok: false, reason: `HTTP ${res.status}` }
    const body: unknown = await res.json()
    const obj = body && typeof body === 'object' ? (body as Record<string, unknown>) : {}
    const status = typeof obj.status === 'string' ? obj.status : ''
    const mode = typeof obj.mode === 'string' ? obj.mode : ''
    if (status !== 'ok') return { ok: false, status, mode, reason: `status=${status || '?'}` }
    const modeOk = (WHALE_MODES as readonly string[]).includes(mode)
    if (!modeOk) return { ok: false, status, mode, reason: `mode=${mode || '?'}` }
    return { ok: true, status, mode }
  } catch (e) {
    return { ok: false, reason: e instanceof Error ? e.name : String(e) }
  } finally {
    window.clearTimeout(timer)
  }
}

export type HostResolve = { ok: boolean; count: number; reason?: string }

/** `POST :8017/api/net/resolve`，3 s 超时；非法 host 本地拒绝（零网络）。 */
export async function resolvePushHost(host: string, timeoutMs = 3000): Promise<HostResolve> {
  if (!/^[a-zA-Z0-9.-]{1,253}$/.test(host)) return { ok: false, count: 0, reason: 'host_invalid' }
  const ctl = new AbortController()
  const timer = window.setTimeout(() => ctl.abort(), timeoutMs)
  try {
    const res = await fetch(`${WHALE_ORIGIN}/api/net/resolve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ host }),
      signal: ctl.signal,
      cache: 'no-store',
    })
    if (!res.ok) return { ok: false, count: 0, reason: `HTTP ${res.status}` }
    const body: unknown = await res.json()
    const obj = body && typeof body === 'object' ? (body as Record<string, unknown>) : {}
    const ok = obj.ok === true
    const count = typeof obj.count === 'number' ? obj.count : 0
    return { ok, count, reason: ok ? undefined : 'unresolved' }
  } catch (e) {
    return { ok: false, count: 0, reason: e instanceof Error ? e.name : String(e) }
  } finally {
    window.clearTimeout(timer)
  }
}

/** 从推流地址取域名（仅本地解析，不发起请求）。 */
export function hostOfPushUrl(url: string): string {
  const m = /^rtmps?:\/\/([^/:?#]+)/i.exec(url.trim())
  return m ? m[1] : ''
}

/** 既有 SSE 帧（`/api/live/chat_stream`）里对本桥接有用的字段。 */
export type WhaleFeedFrame = {
  msg_id?: string
  uid?: string
  user?: string
  content?: string
  ts?: number
  is_gift?: boolean
  gift_name?: string
  /** 上游礼物数量（`gifts[].count` 求和）；缺失或为 0 时为 `undefined`。 */
  gift_count?: number
  diamond?: number
}

export type WhaleFeedEvent = { rid: string; frame: WhaleFeedFrame }

const seen = new Set<string>()
const SEEN_CAP = 800
const feedSubs = new Set<(ev: WhaleFeedEvent) => void>()

function dedupeKey(rid: string, f: WhaleFeedFrame): string {
  if (f.msg_id) return `${rid}|m|${f.msg_id}`
  return `${rid}|c|${f.uid || ''}|${f.content || ''}|${f.gift_name || ''}|${f.ts || ''}|${f.diamond ?? ''}|${f.gift_count ?? ''}`
}

/**
 * `Live.tsx` 既有 SSE 回调注入点：按 `msg_id` 或 `uid+content+ts` 去重后广播，
 * 返回 `true` 表示该帧是首次出现（供调用方计数）。
 */
export function feedWhaleFrame(rid: string, frame: WhaleFeedFrame): boolean {
  if (!rid) return false
  if (Object.keys(frame).length === 0) return false
  const key = dedupeKey(rid, frame)
  if (seen.has(key)) return false
  seen.add(key)
  if (seen.size > SEEN_CAP) {
    const first = seen.values().next()
    if (!first.done) seen.delete(first.value)
  }
  for (const fn of feedSubs) fn({ rid, frame })
  return true
}

/** 抽屉订阅；收起时退订（SSE 本体仍在 `Live.tsx`，不额外建连）。 */
export function subscribeWhaleFeed(fn: (ev: WhaleFeedEvent) => void): () => void {
  feedSubs.add(fn)
  return () => {
    feedSubs.delete(fn)
  }
}

/** 供抽屉自证：清空去重窗口（不暴露集合本体）。 */
export function resetWhaleFeed(): void {
  seen.clear()
}