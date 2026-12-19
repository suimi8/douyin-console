/**
 * 「直播间监控」右侧鲸鱼娘抽屉（design §2.4 L7/L8，T2-3 状态机 + T2-1 开播准备）。
 *
 * 布局约束：抽屉固定定位（`position:fixed`），与 `.live-board` 同级挂载，
 * 不进 `list.map`、不参与看板 flex 计算，所以列宽与横向滚动零变化。
 *
 * 硬约束：
 * - 不新增端点、不新增依赖；探测只读 `:8017/api/health` 与 `:8017/api/net/resolve`；
 * - 无间隔计时器、无长连事件源：计时与轮询全用 `setTimeout` 链；
 * - 三态（抽屉/全屏/画中画）互斥且 iframe 节点常驻 → `key` 不变、不重建连接；
 * - 推流码只在本组件 `useState` 内存里，**不进** bridge/日志/localStorage，
 *   只提供「复制推流地址」，绝不提供复制推流码；
 * - 不提供任何「代开播」入口：开播动作由用户在官方客户端完成，本面板只做本地校验。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { getConsoleToken } from '../api'
import { t, useLang } from '../i18n'
import type {
  BridgeMsg,
  WhaleActionPhase,
  WhaleAudioPrimary,
  WhaleDropReason,
  WhaleErrorCode,
  WhaleFeedFrame,
  WhaleFeedMode,
  WhaleSpeaking,
  WhaleState,
} from '../lib/whaleBridge'
import {
  WHALE_IFRAME_URL,
  feedWhaleFrame,
  hostOfPushUrl,
  isKnownBridgeType,
  parseWhaleMessage,
  postToWhale,
  probeWhaleHealth,
  resolvePushHost,
  subscribeWhaleFeed,
} from '../lib/whaleBridge'
import { Button } from './ui'

type Mode = 'drawer' | 'fullscreen' | 'pip'
type ContentSource = 'whale_page' | 'local_video' | 'camera'
type DnsPhase = 'idle' | 'checking' | 'ok' | 'fail'
type DnsState = { phase: DnsPhase; count: number; reason: string }

/** 子页四个可判定错误码 → 中文逐档提示（design §2.6.2）。 */
const ERROR_TEXT_KEYS: Record<WhaleErrorCode, string> = {
  gateway_unreachable: 'outb.whale.errGateway',
  unauthorized: 'outb.whale.errUnauth',
  credential_blocked: 'outb.whale.errCredBlocked',
  tts_failed: 'outb.whale.errTtsFailed',
}

const SOURCE_KEYS: Record<ContentSource, string> = {
  whale_page: 'live.whale.source.whale_page',
  local_video: 'live.whale.source.local_video',
  camera: 'live.whale.source.camera',
}

const AUDIO_KEYS: Record<WhaleAudioPrimary, string> = {
  douyin_stream: 'live.whale.audio.douyin_stream',
  whale_tts: 'live.whale.audio.whale_tts',
  mute: 'live.whale.audio.mute',
}

const AUDIO_OPTS: readonly WhaleAudioPrimary[] = ['douyin_stream', 'whale_tts', 'mute']

/** 子页回执相位 → 文案；`dropped` 再叠加 `reason` 逐档。 */
const ACTION_PHASE_KEYS: Record<WhaleActionPhase, string> = {
  queued: 'live.whale.action.queued',
  started: 'live.whale.action.started',
  ended: 'live.whale.action.ended',
  dropped: 'live.whale.action.dropped',
}

const DROP_REASON_KEYS: Record<WhaleDropReason, string> = {
  preempted: 'live.whale.action.reason.preempted',
  queue_full: 'live.whale.action.reason.queue_full',
  rate_limited: 'live.whale.action.reason.rate_limited',
  asset_missing: 'live.whale.action.reason.asset_missing',
  flood_degraded: 'live.whale.action.reason.flood_degraded',
  vrm_not_ready: 'live.whale.action.reason.vrm_not_ready',
}

const FEED_MODE_KEYS: Record<WhaleFeedMode, string> = {
  server_pull: 'live.whale.feed.server_pull',
  drawer_relay: 'live.whale.feed.drawer_relay',
  none: 'live.whale.feed.none',
}

const SPEAKING_KEYS: Record<WhaleSpeaking, string> = {
  silent: 'live.whale.feed.speaking.silent',
  speaking: 'live.whale.feed.speaking.speaking',
  unknown: 'live.whale.feed.speaking.unknown',
}

/** 大肥鱼（iframe 同源）端点基址；跨域/超时一律可见，不吞异常。 */
const WHALE_API_BASE = 'http://127.0.0.1:8017'
const TTS_SETTINGS_PATH = '/api/settings/tts'
const TTS_STATE_PATH = '/api/tts/state'
const SONGS_PATH = '/api/songs'
const SONGS_PROVIDER_PATH = '/api/songs/provider'
const FEED_CONFIG_PATH = '/api/feed/config'
const FEED_STATE_PATH = '/api/feed/state'
const WHALE_IO_TIMEOUT_MS = 10_000
const VOICE_SAVE_DEBOUNCE_MS = 300
const SONGS_REFRESH_MS = 8000
const FEED_STATE_REFRESH_MS = 2000

type VoiceCfg = {
  enabled_danmaku: boolean
  enabled_reply: boolean
  muted: boolean
  volume: number
  rate: number
}

const VOICE_DEFAULT: VoiceCfg = {
  enabled_danmaku: false,
  enabled_reply: false,
  muted: false,
  volume: 80,
  rate: 1,
}

type VoiceFailCode = 'engine_none' | 'gateway_unreachable' | 'settings_denied'

/** 语音/设置失败逐档中文（design §2.5 / §2.6.2）。 */
const VOICE_FAIL_KEYS: Record<VoiceFailCode, string> = {
  engine_none: 'outb.whale.voiceEngineNone',
  gateway_unreachable: 'outb.whale.voiceGateway',
  settings_denied: 'outb.whale.voiceDenied',
}

type TtsState = { engine: string; offline: boolean; queue: number; failures: number }

type SongItem = {
  id: number
  title: string
  requester: string
  status: string
  inserted: boolean
  gift_name: string
  audio_state: string
}

type SongPanel = {
  now: SongItem | null
  queue: SongItem[]
  provider: 'disabled' | 'ready' | 'error'
  providerId: string
  providerReason: string
  loaded: boolean
  error: string
}

const SONG_PANEL_EMPTY: SongPanel = {
  now: null,
  queue: [],
  provider: 'disabled',
  providerId: '',
  providerReason: '',
  loaded: false,
  error: '',
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function boolOr(value: unknown, fallback: boolean): boolean {
  return typeof value === 'boolean' ? value : fallback
}

function clampNum(value: unknown, fallback: number, min: number, max: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback
  return Math.min(Math.max(value, min), max)
}

function strOr(value: unknown, fallback: string): string {
  return typeof value === 'string' ? value : fallback
}

/** 设置回包兼容 `{settings:{...}}` 与扁平两种形状，缺字段保持旧值。 */
function parseVoice(body: unknown, prev: VoiceCfg): VoiceCfg {
  const raw = isRecord(body) && isRecord(body.settings) ? body.settings : body
  if (!isRecord(raw)) return prev
  return {
    enabled_danmaku: boolOr(raw.enabled_danmaku, prev.enabled_danmaku),
    enabled_reply: boolOr(raw.enabled_reply, prev.enabled_reply),
    muted: boolOr(raw.muted, prev.muted),
    volume: clampNum(raw.volume, prev.volume, 0, 100),
    rate: clampNum(raw.rate, prev.rate, 0.5, 2),
  }
}

function parseTtsState(body: unknown): TtsState | null {
  if (!isRecord(body)) return null
  const engine = strOr(body.engine, '')
  if (engine === '') return null
  return {
    engine,
    offline: boolOr(body.offline, false),
    queue: clampNum(body.queue, 0, 0, 10_000),
    failures: clampNum(body.failures, 0, 0, 1_000_000),
  }
}

type FeedFailCode = 'gateway_unreachable' | 'feed_disabled' | 'room_invalid' | 'denied'

/** 服务端订阅失败的逐档中文（禁止空 catch 吞掉）。 */
const FEED_FAIL_KEYS: Record<FeedFailCode, string> = {
  gateway_unreachable: VOICE_FAIL_KEYS.gateway_unreachable,
  feed_disabled: 'outb.whale.feedDisabled',
  room_invalid: 'outb.whale.roomInvalid',
  denied: VOICE_FAIL_KEYS.settings_denied,
}

/** 与后端 `_ROOM_RE` 对齐，前端先拦一次以免打出 400。 */
const FEED_ROOM_OK = /^[0-9A-Za-z_-]{1,64}$/

type FeedState = {
  enabled: boolean
  channel: string
  channelReason: string
  connected: boolean
  dropped: number
}

/** `GET /api/feed/state`：`dropped` 是「原因 → 次数」字典，求和后展示。 */
function parseFeedState(body: unknown): FeedState | null {
  if (!isRecord(body)) return null
  const rawDropped = body.dropped
  let dropped = 0
  if (typeof rawDropped === 'number') {
    dropped = clampNum(rawDropped, 0, 0, 1_000_000_000)
  } else if (isRecord(rawDropped)) {
    for (const v of Object.values(rawDropped)) {
      if (typeof v === 'number' && Number.isFinite(v) && v > 0) dropped += v
    }
  }
  return {
    enabled: boolOr(body.enabled, false),
    channel: strOr(body.channel, ''),
    channelReason: strOr(body.channel_reason, ''),
    connected: boolOr(body.connected, false),
    dropped,
  }
}

const FEED_MODES: readonly WhaleFeedMode[] = ['server_pull', 'drawer_relay', 'none']

function feedChannelName(channel: string): string {
  for (const m of FEED_MODES) {
    if (m === channel) return t(FEED_MODE_KEYS[m])
  }
  return channel === '' ? t('outb.whale.unknown') : channel
}

function parseSongItem(value: unknown): SongItem | null {
  if (!isRecord(value)) return null
  const id = typeof value.id === 'number' && Number.isFinite(value.id) ? value.id : null
  const rawTitle = strOr(value.title, '')
  if (id === null || rawTitle === '') return null
  return {
    id,
    title: rawTitle,
    requester: strOr(value.requester, ''),
    status: strOr(value.status, 'queued'),
    inserted: value.inserted === true,
    gift_name: strOr(value.gift_name, ''),
    audio_state: strOr(value.audio_state, 'no_audio'),
  }
}

/** 10 秒超时的 iframe 同源调用；跨域或超时由调用方转成可见文案。 */
async function whaleFetch(path: string, init?: RequestInit): Promise<Response> {
  const ctl = new AbortController()
  const timer = window.setTimeout(() => ctl.abort(), WHALE_IO_TIMEOUT_MS)
  try {
    return await fetch(`${WHALE_API_BASE}${path}`, { ...init, signal: ctl.signal })
  } finally {
    window.clearTimeout(timer)
  }
}

function whaleSend(path: string, body: unknown): Promise<Response> {
  return whaleFetch(path, {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  })
}

function whalePost(path: string, body: unknown): Promise<Response> {
  return whaleFetch(path, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  })
}

async function readJson(res: Response): Promise<unknown> {
  try {
    return await res.json()
  } catch {
    return null
  }
}

function netFailText(e: unknown): string {
  if (e instanceof DOMException && e.name === 'AbortError') {
    return t('outb.whale.timeout', { s: WHALE_IO_TIMEOUT_MS / 1000 })
  }
  return t(VOICE_FAIL_KEYS.gateway_unreachable)
}

function statusFailText(status: number): string {
  if (status === 401 || status === 403) return t(VOICE_FAIL_KEYS.settings_denied)
  return t('outb.whale.httpStatusSuffix', { msg: t(VOICE_FAIL_KEYS.gateway_unreachable), status })
}

const URL_OK = /^rtmps?:\/\//i
const DNS_OK_HOST = /^[a-zA-Z0-9.-]{1,253}$/

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms)
  })
}

/** SSE 帧解析：非 JSON 帧返回 `null`（不抛、不刷日志）。 */
function parseSseFrame(payload: string): WhaleFeedFrame | null {
  try {
    const raw: unknown = JSON.parse(payload)
    if (!raw || typeof raw !== 'object') return null
    return raw as WhaleFeedFrame
  } catch {
    return null
  }
}

function stateLabelOf(st: WhaleState, n: number, reason: string): string {
  switch (st) {
    case 'starting':
      return t('live.whale.state.starting', { n })
    case 'running':
      return t('live.whale.state.running')
    case 'external':
      return t('live.whale.state.external')
    case 'degraded':
      return t('live.whale.state.degraded')
    case 'error':
      return t('live.whale.state.error', { reason: reason || t('outb.whale.unknownReason') })
    case 'idle':
      return t('live.whale.state.idle')
    default:
      return ''
  }
}

export default function WhaleDrawer({
  roomId,
  value,
  onAudioPrimaryChange,
}: {
  roomId: string
  /** 受控主音源：父页持有，切换即驱动拉流静音（T3-8/W2）。 */
  value: WhaleAudioPrimary
  onAudioPrimaryChange: (next: WhaleAudioPrimary) => void
}) {
  useLang()
  const [open, setOpen] = useState(false)
  const [mode, setMode] = useState<Mode>('drawer')
  const [uiState, setUiState] = useState<WhaleState>('idle')
  const [stateReason, setStateReason] = useState('')
  const [elapsed, setElapsed] = useState(0)
  const [src, setSrc] = useState('')
  const [loaded, setLoaded] = useState(false)
  const [frameTrouble, setFrameTrouble] = useState(false)
  const [notice, setNotice] = useState('')
  const [fallbackNote, setFallbackNote] = useState('')
  const [voice, setVoice] = useState<VoiceCfg>(VOICE_DEFAULT)
  const [voiceErr, setVoiceErr] = useState('')
  const [ttsState, setTtsState] = useState<TtsState | null>(null)
  const [songPanel, setSongPanel] = useState<SongPanel>(SONG_PANEL_EMPTY)
  const [songTitle, setSongTitle] = useState('')
  const [songBusy, setSongBusy] = useState(false)
  const [pushUrl, setPushUrl] = useState('')
  const [streamKey, setStreamKey] = useState('')
  const [contentSource, setContentSource] = useState<ContentSource>('whale_page')
  const [dns, setDns] = useState<DnsState>({ phase: 'idle', count: 0, reason: 'not_checked' })
  const [copied, setCopied] = useState(false)
  const [actName, setActName] = useState('')
  const [actPhase, setActPhase] = useState<WhaleActionPhase | ''>('')
  const [actReason, setActReason] = useState<WhaleDropReason | ''>('')
  const [feedMode, setFeedMode] = useState<WhaleFeedMode>('drawer_relay')
  const [speaking, setSpeaking] = useState<WhaleSpeaking>('unknown')
  const [childEngine, setChildEngine] = useState('')
  const [feedEnabled, setFeedEnabled] = useState(false)
  const [feedRoom, setFeedRoom] = useState(roomId)
  const [feedState, setFeedState] = useState<FeedState | null>(null)
  const [feedErr, setFeedErr] = useState('')
  const [feedPollErr, setFeedPollErr] = useState('')
  const [feedBusy, setFeedBusy] = useState(false)

  const frameRef = useRef<HTMLIFrameElement | null>(null)
  const probeSeqRef = useRef(0)
  const startedAtRef = useRef(0)
  const loadTimerRef = useRef<number | null>(null)
  const bridgeReadyRef = useRef(false)
  const pendingRef = useRef<BridgeMsg[]>([])
  const dnsSeqRef = useRef(0)
  const lastFrameAtRef = useRef(0)
  const voiceSeqRef = useRef(0)
  const voiceSaveTimerRef = useRef<number | null>(null)
  const ackKeyRef = useRef('')
  const feedTouchedRef = useRef(false)
  const feedRoomDirtyRef = useRef(false)

  const flushPending = useCallback(() => {
    const win = frameRef.current?.contentWindow ?? null
    if (!win || !bridgeReadyRef.current) return
    const queue = pendingRef.current
    pendingRef.current = []
    for (const msg of queue) postToWhale(win, msg)
  }, [])

  /** 唯一构造入口：礼物/弹幕字段白名单一致，`count` 取上游真实值（缺失才回落 1）。 */
  const buildFeedMsg = useCallback((f: WhaleFeedFrame): BridgeMsg => {
    const ts = f.ts || Date.now()
    const msgId = f.msg_id || `${f.uid || ''}-${f.content || f.gift_name || ''}-${ts}`
    const rawCount = f.gift_count
    const giftCount =
      typeof rawCount === 'number' && Number.isFinite(rawCount) && rawCount > 0 ? rawCount : 1
    const diamond =
      typeof f.diamond === 'number' && Number.isFinite(f.diamond) && f.diamond > 0 ? f.diamond : 0
    if (f.is_gift || f.gift_name) {
      return {
        v: 1,
        type: 'whale:gift',
        ts: Date.now(),
        data: {
          msg_id: msgId,
          user: f.user || '',
          gift: f.gift_name || '',
          count: giftCount,
          gift_count: giftCount,
          diamond,
          ts,
        },
      }
    }
    return {
      v: 1,
      type: 'whale:danmaku',
      ts: Date.now(),
      data: {
        msg_id: msgId,
        user: f.user || '',
        content: f.content || '',
        ts,
        is_gift: false,
        gift_name: f.gift_name,
        diamond,
        ...(f.gift_name ? { gift_count: giftCount } : {}),
      },
    }
  }, [])

  const forwardFrame = useCallback(
    (f: WhaleFeedFrame) => {
      const msg = buildFeedMsg(f)
      const win = frameRef.current?.contentWindow ?? null
      if (win && bridgeReadyRef.current) postToWhale(win, msg)
      else if (pendingRef.current.length < 20) pendingRef.current.push(msg)
    },
    [buildFeedMsg],
  )

  const healthyRef = useRef<'running' | 'external' | null>(null)

  /** 重开抽屉（iframe 已存在）：只刷新状态，不重设 `src`（连接不重建）。 */
  const refreshProbe = useCallback(async () => {
    probeSeqRef.current += 1
    const seq = probeSeqRef.current
    startedAtRef.current = Date.now()
    setElapsed(0)
    setNotice('')
    setUiState('starting')
    const keep = healthyRef.current
    const h = await probeWhaleHealth()
    if (probeSeqRef.current !== seq) return
    if (h.ok) {
      healthyRef.current = keep ?? 'external'
      setUiState(keep ?? 'external')
      setStateReason('')
      return
    }
    healthyRef.current = null
    if (h.status !== undefined) {
      setUiState('degraded')
      setStateReason(h.reason || '')
      return
    }
    setUiState('error')
    setStateReason(t('outb.whale.probeNoResp'))
  }, [])

  /** 展开 / 重新探测：先 `starting`，探测通过才设 iframe `src`（不新增端点）。 */
  const startProbe = useCallback(async () => {
    probeSeqRef.current += 1
    const seq = probeSeqRef.current
    startedAtRef.current = Date.now()
    setElapsed(0)
    setStateReason('')
    setNotice('')
    setFallbackNote('')
    setFrameTrouble(false)
    setLoaded(false)
    setUiState('starting')
    setSrc('')

    const attach = (next: 'running' | 'external') => {
      healthyRef.current = next
      setUiState(next)
      setSrc(WHALE_IFRAME_URL)
    }

    const first = await probeWhaleHealth()
    if (probeSeqRef.current !== seq) return
    if (first.ok) {
      attach('external')
      return
    }
    if (first.status !== undefined) {
      setUiState('degraded')
      setStateReason(first.reason || '')
      return
    }

    const deadline = Date.now() + 8000
    for (;;) {
      if (probeSeqRef.current !== seq) return
      if (Date.now() >= deadline) {
        setUiState('error')
        setStateReason(t('outb.whale.probeTimeout8s'))
        return
      }
      await delay(600)
      if (probeSeqRef.current !== seq) return
      const h = await probeWhaleHealth()
      if (probeSeqRef.current !== seq) return
      if (h.ok) {
        attach('running')
        return
      }
      if (h.status !== undefined) {
        setUiState('degraded')
        setStateReason(h.reason || '')
        return
      }
    }
  }, [])

  const onOpen = useCallback(() => {
    setOpen(true)
    setMode('drawer')
    if (src) void refreshProbe()
    else void startProbe()
  }, [src, refreshProbe, startProbe])

  const onClose = useCallback(() => {
    probeSeqRef.current += 1
    setOpen(false)
    setMode('drawer')
    if (uiState === 'starting') {
      setUiState(healthyRef.current ?? 'idle')
      setElapsed(0)
    }
  }, [uiState])

  useEffect(() => {
    if (uiState !== 'starting') return
    let alive = true
    let handle = 0
    const tick = () => {
      if (!alive) return
      const n = Math.max(0, Math.floor((Date.now() - startedAtRef.current) / 1000))
      setElapsed(n)
      handle = window.setTimeout(tick, 1000)
    }
    tick()
    return () => {
      alive = false
      window.clearTimeout(handle)
    }
  }, [uiState])

  useEffect(() => {
    if (!src) {
      if (loadTimerRef.current) {
        window.clearTimeout(loadTimerRef.current)
        loadTimerRef.current = null
      }
      return
    }
    setLoaded(false)
    setFrameTrouble(false)
    if (loadTimerRef.current) window.clearTimeout(loadTimerRef.current)
    loadTimerRef.current = window.setTimeout(() => setFrameTrouble(true), 10_000)
    return () => {
      if (loadTimerRef.current) {
        window.clearTimeout(loadTimerRef.current)
        loadTimerRef.current = null
      }
    }
  }, [src])

  useEffect(() => {
    const onMsg = (ev: MessageEvent) => {
      const msg = parseWhaleMessage(ev, frameRef.current?.contentWindow ?? null)
      if (!msg || !isKnownBridgeType(msg.type)) return
      switch (msg.type) {
        case 'ready':
          bridgeReadyRef.current = true
          flushPending()
          break
        case 'state':
        case 'whale:state': {
          const code = msg.data.code
          if (code) {
            setNotice(t(ERROR_TEXT_KEYS[code]))
          } else {
            setNotice('')
          }
          if (msg.data.state) setUiState(msg.data.state)
          setStateReason(msg.data.reason ?? '')
          const feed = msg.data.feed_mode ?? msg.data.channel
          if (feed) setFeedMode(feed)
          if (msg.data.speaking) setSpeaking(msg.data.speaking)
          if (msg.data.engine !== undefined) setChildEngine(msg.data.engine)
          if (msg.data.action !== undefined) setActName(msg.data.action)
          break
        }
        case 'whale:action': {
          const d = msg.data
          const key = `${d.action}|${d.phase ?? ''}|${d.reason ?? ''}`
          if (key === ackKeyRef.current) break
          ackKeyRef.current = key
          setActName(d.action)
          setActPhase(d.phase ?? '')
          setActReason(d.reason ?? '')
          break
        }
        default:
          break
      }
    }
    window.addEventListener('message', onMsg)
    return () => window.removeEventListener('message', onMsg)
  }, [flushPending])

  useEffect(() => {
    if (!open) return
    const off = subscribeWhaleFeed((ev) => {
      if (ev.rid !== roomId) return
      lastFrameAtRef.current = Date.now()
      forwardFrame(ev.frame)
    })
    return off
  }, [open, roomId, forwardFrame])

  /** 仅当抽屉展开且该房间长时间没有转发帧时，临时建 1 路流；收起即 abort。 */
  useEffect(() => {
    if (!open || !src || !roomId) return
    const ctl = new AbortController()
    let cancelled = false
    let handle = 0
    let started = false
    const run = async () => {
      started = true
      const token = getConsoleToken()
      try {
        const res = await fetch(
          `/api/live/chat_stream?room_id=${encodeURIComponent(roomId)}&seconds=300`,
          {
            headers: token ? { 'X-Console-Token': token } : {},
            signal: ctl.signal,
          },
        )
        if (!res.ok || !res.body) {
          setFallbackNote(t('outb.whale.fallbackHttp', { status: res.status }))
          return
        }
        setFallbackNote('')
        const reader = res.body.getReader()
        const dec = new TextDecoder()
        let buf = ''
        for (;;) {
          const { done, value } = await reader.read()
          if (done || cancelled) break
          buf += dec.decode(value, { stream: true })
          const frames = buf.split('\n\n')
          buf = frames.pop() || ''
          for (const fr of frames) {
            const line = fr.split('\n').find((l) => l.startsWith('data:'))
            if (!line) continue
            const payload = line.slice(5).trim()
            if (!payload || payload === '{}') continue
            const parsed = parseSseFrame(payload)
            if (!parsed) continue
            feedWhaleFrame(roomId, parsed)
          }
        }
      } catch (e) {
        if (cancelled || (e instanceof DOMException && e.name === 'AbortError')) return
        setFallbackNote(t('outb.whale.fallbackBroken', { msg: e instanceof Error ? e.message : String(e) }))
      }
    }
    const check = () => {
      if (cancelled) return
      if (started) return
      if (Date.now() - lastFrameAtRef.current < 10_000) {
        handle = window.setTimeout(check, 3000)
        return
      }
      void run()
    }
    handle = window.setTimeout(check, 2500)
    return () => {
      cancelled = true
      window.clearTimeout(handle)
      ctl.abort()
    }
  }, [open, src, roomId])

  const runDns = useCallback(async (host: string) => {
    dnsSeqRef.current += 1
    const seq = dnsSeqRef.current
    if (!DNS_OK_HOST.test(host)) {
      setDns({ phase: 'fail', count: 0, reason: 'host_invalid' })
      return
    }
    setDns({ phase: 'checking', count: 0, reason: '' })
    const r = await resolvePushHost(host)
    if (dnsSeqRef.current !== seq) return
    if (r.ok) setDns({ phase: 'ok', count: r.count, reason: '' })
    else setDns({ phase: 'fail', count: 0, reason: r.reason || 'unresolved' })
  }, [])

  const urlOk = URL_OK.test(pushUrl.trim())
  const keyOk = streamKey.length >= 8 && streamKey.length <= 256
  const hostOk = uiState === 'running' || uiState === 'external'
  const dnsOk = dns.phase === 'ok'
  const readyAll = urlOk && keyOk && hostOk && dnsOk
  const pushHost = hostOfPushUrl(pushUrl)

  useEffect(() => {
    dnsSeqRef.current += 1
    const seq = dnsSeqRef.current
    const trimmed = pushUrl.trim()
    if (!URL_OK.test(trimmed)) {
      setDns({ phase: 'idle', count: 0, reason: 'url_invalid' })
      return
    }
    const host = hostOfPushUrl(trimmed)
    if (!host) {
      setDns({ phase: 'fail', count: 0, reason: 'host_missing' })
      return
    }
    setDns({ phase: 'checking', count: 0, reason: '' })
    const handle = window.setTimeout(() => {
      if (dnsSeqRef.current !== seq) return
      void runDns(host)
    }, 700)
    return () => window.clearTimeout(handle)
  }, [pushUrl, runDns])

  const copyPushUrl = useCallback(async () => {
    const value = pushUrl.trim()
    if (!value) return
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch (e) {
      setNotice(t('outb.whale.copyFailed', { msg: e instanceof Error ? e.message : String(e) }))
    }
  }, [pushUrl])

  const chooseAudio = useCallback(
    (next: WhaleAudioPrimary) => {
      onAudioPrimaryChange(next)
      const win = frameRef.current?.contentWindow ?? null
      if (!win) return
      postToWhale(win, {
        v: 1,
        type: 'whale:audio',
        ts: Date.now(),
        data: { primary: next, muted: next !== 'douyin_stream' },
      })
    },
    [onAudioPrimaryChange],
  )

  /** 读 `GET :8017/api/settings/tts`：失败逐档可见，成功回填本地内存态。 */
  const loadVoice = useCallback(async () => {
    voiceSeqRef.current += 1
    const seq = voiceSeqRef.current
    try {
      const res = await whaleFetch(TTS_SETTINGS_PATH)
      if (voiceSeqRef.current !== seq) return
      if (!res.ok) {
        setVoiceErr(statusFailText(res.status))
        return
      }
      const body = await readJson(res)
      if (voiceSeqRef.current !== seq) return
      if (isRecord(body) && body.reason === 'engine_none') {
        setVoiceErr(t(VOICE_FAIL_KEYS.engine_none))
      } else {
        setVoiceErr('')
      }
      setVoice((prev) => parseVoice(body, prev))
    } catch (e) {
      if (voiceSeqRef.current !== seq) return
      setVoiceErr(netFailText(e))
    }
  }, [])

  /** 写 `PUT :8017/api/settings/tts`：内存态先生效，失败显式提示「重启后可能丢失」。 */
  const saveVoice = useCallback((next: VoiceCfg) => {
    if (voiceSaveTimerRef.current !== null) {
      window.clearTimeout(voiceSaveTimerRef.current)
    }
    voiceSaveTimerRef.current = window.setTimeout(() => {
      voiceSaveTimerRef.current = null
      void (async () => {
        try {
          const res = await whaleSend(TTS_SETTINGS_PATH, next)
          if (res.status === 401 || res.status === 403) {
            setVoiceErr(t(VOICE_FAIL_KEYS.settings_denied))
            return
          }
          if (!res.ok) {
            const body = await readJson(res)
            setVoiceErr(
              isRecord(body) && body.reason === 'engine_none'
                ? t(VOICE_FAIL_KEYS.engine_none)
                : statusFailText(res.status),
            )
            return
          }
          setVoiceErr('')
        } catch (e) {
          setVoiceErr(t('outb.whale.voiceMemOnly', { msg: netFailText(e) }))
        }
      })()
    }, VOICE_SAVE_DEBOUNCE_MS)
  }, [])

  const patchVoice = useCallback(
    (patch: Partial<VoiceCfg>) => {
      const next = { ...voice, ...patch }
      setVoice(next)
      saveVoice(next)
    },
    [voice, saveVoice],
  )

  /** 只读 `GET :8017/api/tts/state`（引擎/离线/积压/失败）；404 视为未接入。 */
  const loadTtsState = useCallback(async () => {
    try {
      const res = await whaleFetch(TTS_STATE_PATH)
      if (!res.ok) {
        setTtsState(null)
        return
      }
      const body = await readJson(res)
      setTtsState(parseTtsState(body))
    } catch {
      setTtsState(null)
    }
  }, [])

  /** 点歌面板：`GET /api/songs` + `GET /api/songs/provider`，形状不符只降级不抛。 */
  const loadSongs = useCallback(async () => {
    let patch: Partial<SongPanel> = { loaded: true }
    try {
      const res = await whaleFetch(SONGS_PATH)
      if (!res.ok) {
        patch = { ...patch, error: t('outb.whale.songLoadErr', { status: res.status }) }
      } else {
        const body = await readJson(res)
        const nowPlaying = isRecord(body) ? parseSongItem(body.now_playing) : null
        const queueRaw = isRecord(body) && Array.isArray(body.queue) ? body.queue : []
        const queue: SongItem[] = []
        for (const item of queueRaw) {
          const parsed = parseSongItem(item)
          if (parsed) queue.push(parsed)
        }
        patch = { ...patch, now: nowPlaying, queue, error: '' }
      }
    } catch (e) {
      patch = { ...patch, error: netFailText(e) }
    }
    try {
      const res = await whaleFetch(SONGS_PROVIDER_PATH)
      if (!res.ok) {
        patch = { ...patch, provider: 'disabled', providerId: '', providerReason: '' }
      } else {
        const body = await readJson(res)
        const enabled = isRecord(body) ? boolOr(body.enabled, false) : false
        const failed = isRecord(body) ? strOr(body.error, '') : ''
        patch = {
          ...patch,
          provider: failed !== '' ? 'error' : enabled ? 'ready' : 'disabled',
          providerId: isRecord(body) ? strOr(body.id, '') : '',
          providerReason: failed,
        }
      }
    } catch {
      patch = { ...patch, provider: 'disabled', providerId: '', providerReason: '' }
    }
    setSongPanel((prev) => ({ ...prev, ...patch }))
  }, [])

  const submitSong = useCallback(async () => {
    const title = songTitle.trim()
    if (title === '' || songBusy) return
    setSongBusy(true)
    try {
      const res = await whalePost(SONGS_PATH, { title, requester: t('outb.whale.localViewer') })
      if (!res.ok) {
        setSongPanel((prev) => ({ ...prev, error: t('outb.whale.songEnqueueErr', { status: res.status }) }))
        return
      }
      setSongTitle('')
      await loadSongs()
    } catch (e) {
      setSongPanel((prev) => ({ ...prev, error: netFailText(e) }))
    } finally {
      setSongBusy(false)
    }
  }, [songTitle, songBusy, loadSongs])

  /** 只读 `GET /api/feed/state`：频道/连接/丢弃；失败逐档可见，但不打断轮询。 */
  const loadFeedState = useCallback(async () => {
    try {
      const res = await whaleFetch(FEED_STATE_PATH)
      if (!res.ok) {
        setFeedState(null)
        setFeedPollErr(statusFailText(res.status))
        return
      }
      const body = await readJson(res)
      const next = parseFeedState(body)
      if (!next) {
        setFeedPollErr(t('outb.whale.feedPollBadFmt'))
        return
      }
      setFeedPollErr('')
      setFeedState(next)
      if (!feedTouchedRef.current) setFeedEnabled(next.enabled)
    } catch (e) {
      setFeedState(null)
      setFeedPollErr(netFailText(e))
    }
  }, [])

  /** 写 `PUT :8017/api/feed/config`：{enabled, room_id}；失败逐档提示，绝不空 catch。 */
  const applyFeed = useCallback(
    async (enabled: boolean, roomRaw: string) => {
      const room = roomRaw.trim()
      if (room !== '' && !FEED_ROOM_OK.test(room)) {
        setFeedErr(t(FEED_FAIL_KEYS.room_invalid))
        return
      }
      feedTouchedRef.current = true
      setFeedBusy(true)
      setFeedErr('')
      try {
        const res = await whaleSend(FEED_CONFIG_PATH, { enabled, room_id: room })
        if (!res.ok) {
          const body = await readJson(res)
          const detail = isRecord(body) ? strOr(body.detail, '') : ''
          if (detail === 'invalid_room_id') setFeedErr(t(FEED_FAIL_KEYS.room_invalid))
          else if (res.status === 401 || res.status === 403) setFeedErr(t(FEED_FAIL_KEYS.denied))
          else setFeedErr(statusFailText(res.status))
          return
        }
        const body = await readJson(res)
        const accepted = isRecord(body) ? boolOr(body.enable, enabled) : enabled
        setFeedEnabled(accepted)
        if (enabled && !accepted) setFeedErr(t(FEED_FAIL_KEYS.feed_disabled))
        feedRoomDirtyRef.current = false
        await loadFeedState()
      } catch (e) {
        setFeedErr(netFailText(e))
      } finally {
        setFeedBusy(false)
      }
    },
    [loadFeedState],
  )

  useEffect(() => {
    if (!open) return
    void loadVoice()
    void loadTtsState()
  }, [open, loadVoice, loadTtsState])

  /** 房间号跟随父页 `roomId`，但用户改过就不再覆盖。 */
  useEffect(() => {
    if (feedRoomDirtyRef.current) return
    setFeedRoom(roomId)
  }, [roomId])

  /** 仅抽屉展开时 2s 轮询 `/api/feed/state`；收起即停（setTimeout 链，非 interval）。 */
  useEffect(() => {
    if (!open) return
    let alive = true
    let handle = 0
    const tick = async () => {
      if (!alive) return
      await loadFeedState()
      if (!alive) return
      handle = window.setTimeout(() => void tick(), FEED_STATE_REFRESH_MS)
    }
    void tick()
    return () => {
      alive = false
      window.clearTimeout(handle)
    }
  }, [open, loadFeedState])

  useEffect(() => {
    return () => {
      if (voiceSaveTimerRef.current !== null) {
        window.clearTimeout(voiceSaveTimerRef.current)
        voiceSaveTimerRef.current = null
      }
    }
  }, [])

  useEffect(() => {
    if (!open) return
    let alive = true
    let handle = 0
    const tick = async () => {
      if (!alive) return
      await loadSongs()
      if (!alive) return
      handle = window.setTimeout(() => void tick(), SONGS_REFRESH_MS)
    }
    void tick()
    return () => {
      alive = false
      window.clearTimeout(handle)
    }
  }, [open, loadSongs])

  const label = stateLabelOf(uiState, elapsed, stateReason)
  const sourceName = t(SOURCE_KEYS[contentSource])
  const audioName = t(AUDIO_KEYS[value])
  const ttsEngineName = ttsState ? ttsState.engine : t('outb.whale.notConnected')
  const ttsOffline = ttsState ? String(ttsState.offline) : t('outb.whale.notConnected')
  const songQueueCount = ttsState ? ttsState.queue : songPanel.queue.length
  const phaseText = actPhase === '' ? '' : t(ACTION_PHASE_KEYS[actPhase])
  const reasonText = actReason === '' ? '' : t(DROP_REASON_KEYS[actReason])
  const actionText =
    actName === '' ? '' : [actName, phaseText, reasonText].filter((s) => s !== '').join('/')
  const speakingName = t(SPEAKING_KEYS[speaking])
  const feedName = t(FEED_MODE_KEYS[feedMode])
  const ackLine =
    actionText === ''
      ? t('live.whale.action.line.empty', { speaking: speakingName, feed: feedName })
      : t('live.whale.action.line', {
          action: actionText,
          speaking: speakingName,
          feed: feedName,
        })
  const feedNote =
    feedMode === 'none'
      ? uiState === 'error'
        ? t('live.whale.feed.offline', {
            reason: stateReason || t('live.whale.feed.main_down'),
          })
        : t('live.whale.feed.main_down')
      : ''
  const engineHint = childEngine === '' ? undefined : t('live.whale.feed.engine', { name: childEngine })
  const feedChannel = feedState ? feedChannelName(feedState.channel) : t('outb.whale.unknown')
  const feedConnName = feedState
    ? t(feedState.connected ? 'live.whale.feed.connected_yes' : 'live.whale.feed.connected_no')
    : t('outb.whale.unknown')
  const feedDropped = feedState ? feedState.dropped : 0
  const feedRoomBad = feedRoom.trim() !== '' && !FEED_ROOM_OK.test(feedRoom.trim())

  return (
    <>
      {open ? null : (
        <button
          type="button"
          onClick={onOpen}
          style={{
            position: 'fixed',
            right: 0,
            top: '50%',
            transform: 'translateY(-50%)',
            zIndex: 40,
            padding: '10px 6px',
            border: '1px solid var(--line)',
            borderRight: 'none',
            borderRadius: '8px 0 0 8px',
            background: 'var(--bg2)',
            color: 'var(--fg)',
            fontSize: 12,
            cursor: 'pointer',
            writingMode: 'vertical-rl',
          }}
        >
          {t('live.whale.open')}
        </button>
      )}
      <aside
        className="whale-drawer"
        data-open={open ? 'true' : 'false'}
        data-mode={mode}
        data-room-id={roomId}
        data-state={uiState}
        aria-hidden={!open}
      >
        <div className="whale-head">
          <strong style={{ flex: '1 1 auto' }}>{t('live.whale.title')}</strong>
          <Button size="sm" kind="ghost" onClick={() => setMode('drawer')}>
            {t('outb.whale.modeDrawer')}
          </Button>
          <Button
            size="sm"
            kind="ghost"
            onClick={() => setMode(mode === 'fullscreen' ? 'drawer' : 'fullscreen')}
          >
            {mode === 'fullscreen' ? t('outb.whale.exitFullscreen') : t('outb.whale.fullscreen')}
          </Button>
          <Button
            size="sm"
            kind="ghost"
            onClick={() => setMode(mode === 'pip' ? 'drawer' : 'pip')}
          >
            {mode === 'pip' ? t('outb.whale.exitPip') : t('outb.whale.pip')}
          </Button>
          <Button size="sm" kind="ghost" onClick={onClose}>
            {t('live.whale.close')} ✕
          </Button>
        </div>

        <div className="whale-body">
          <div className="whale-state" data-state={uiState}>
            <span className="whale-state-dot" aria-hidden="true" />
            <span>{label}</span>
            <Button size="sm" kind="ghost" onClick={() => void startProbe()}>
              {t('outb.whale.reprobe')}
            </Button>
            <span className="whale-badge" data-primary={value}>
              {t('outb.whale.primaryAudio', { name: audioName })}
            </span>
          </div>
          <p
            className="whale-line muted"
            data-action={actName}
            data-phase={actPhase}
            data-feed={feedMode}
            title={engineHint}
          >
            {ackLine}
            {feedNote ? ` · ${feedNote}` : ''}
          </p>
          {uiState === 'external' ? (
            <p className="whale-line muted">{t('live.whale.external.hint')}</p>
          ) : null}
          {uiState === 'degraded' ? (
            <p className="whale-line muted">{t('live.whale.state.degraded')}</p>
          ) : null}
          {notice ? (
            <p className="whale-line whale-alert" role="alert">
              {notice}
            </p>
          ) : null}

          <div className="whale-frame-wrap">
            {src ? (
              <iframe
                key="whale-frame"
                ref={frameRef}
                className="whale-frame"
                title={t('live.whale.title')}
                src={src}
                sandbox="allow-scripts allow-same-origin allow-forms"
                onLoad={() => {
                  if (loadTimerRef.current) {
                    window.clearTimeout(loadTimerRef.current)
                    loadTimerRef.current = null
                  }
                  setLoaded(true)
                  setFrameTrouble(false)
                  const win = frameRef.current?.contentWindow ?? null
                  postToWhale(win, {
                    v: 1,
                    type: 'hello',
                    nonce: `${Date.now()}-${Math.floor(Math.random() * 1e6)}`,
                    ts: Date.now(),
                  })
                }}
              />
            ) : (
              <div className="whale-frame-empty muted">
                {uiState === 'starting'
                  ? t('outb.whale.probingHint')
                  : t('outb.whale.notAttachedHint')}
              </div>
            )}
          </div>
          {src && !loaded && !frameTrouble ? (
            <p className="whale-line muted">{t('outb.whale.loadingFrame')}</p>
          ) : null}
          {frameTrouble ? (
            <p className="whale-line whale-alert" role="alert">
              {t('outb.whale.frameTrouble')}
            </p>
          ) : null}
          {fallbackNote ? <p className="whale-line muted">{fallbackNote}</p> : null}

          <section className="whale-audio">
            <div className="whale-section-title">{t('live.whale.audio.title', { name: audioName })}</div>
            <div className="whale-audio-opts" role="radiogroup" aria-label={t('live.whale.audio.title', { name: audioName })}>
              {AUDIO_OPTS.map((opt) => (
                <label key={opt} className="whale-audio-opt">
                  <input
                    type="radio"
                    name="whale-audio-primary"
                    value={opt}
                    checked={value === opt}
                    onChange={() => chooseAudio(opt)}
                  />
                  <span>{t(AUDIO_KEYS[opt])}</span>
                </label>
              ))}
            </div>
            {value === 'whale_tts' ? (
              <>
                <p className="whale-line muted">{t('live.whale.audio.hint.tts')}</p>
                <p className="whale-line muted">
                  {t('live.whale.voice.engine', { name: ttsEngineName, offline: ttsOffline })}
                </p>
                <p className="whale-line muted">{t('live.whale.voice.queue', { n: songQueueCount })}</p>
              </>
            ) : null}
            {value === 'mute' ? (
              <p className="whale-line muted">{t('live.whale.voice.muted_hint')}</p>
            ) : null}
          </section>

          {/* 语音开关区（W4）：三个开关 + 音量/语速，读写 :8017/api/settings/tts */}
          <section className="whale-voice">
            <div className="whale-section-title">{t('live.whale.voice.title')}</div>
            <div className="whale-voice-grid">
              <label className="whale-voice-row">
                <input
                  type="checkbox"
                  checked={voice.enabled_danmaku}
                  disabled={voice.muted}
                  onChange={(e) => patchVoice({ enabled_danmaku: e.target.checked })}
                />
                <span>{t('live.whale.voice.danmaku')}</span>
              </label>
              <label className="whale-voice-row">
                <input
                  type="checkbox"
                  checked={voice.enabled_reply}
                  disabled={voice.muted}
                  onChange={(e) => patchVoice({ enabled_reply: e.target.checked })}
                />
                <span>{t('live.whale.voice.reply')}</span>
              </label>
              <label className="whale-voice-row">
                <input
                  type="checkbox"
                  checked={voice.muted}
                  onChange={(e) => patchVoice({ muted: e.target.checked })}
                />
                <span>{t('live.whale.voice.mute')}</span>
              </label>
              <span className="whale-voice-row muted">
                {t('live.whale.voice.queue', { n: songQueueCount })}
              </span>
            </div>
            {voice.muted ? (
              <p className="whale-line muted">{t('live.whale.voice.muted_hint')}</p>
            ) : null}
            <label className="whale-range">
              <span>{t('outb.whale.volume', { n: voice.volume })}</span>
              <input
                type="range"
                min={0}
                max={100}
                step={1}
                value={voice.volume}
                onChange={(e) => patchVoice({ volume: Number(e.target.value) })}
              />
            </label>
            <label className="whale-range">
              <span>{t('outb.whale.rate', { n: voice.rate.toFixed(1) })}</span>
              <input
                type="range"
                min={0.5}
                max={2}
                step={0.1}
                value={voice.rate}
                onChange={(e) => patchVoice({ rate: Number(e.target.value) })}
              />
            </label>
            <p className="whale-line muted">{t('live.whale.voice.asr.placeholder')}</p>
            {voiceErr ? (
              <p className="whale-line whale-alert" role="alert">
                {voiceErr}
              </p>
            ) : null}
          </section>

          {/* 弹幕联动（服务端订阅）：PUT/GET :8017/api/feed/*，默认关闭 */}
          <section className="whale-voice">
            <div className="whale-section-title">{t('live.whale.feed.title')}</div>
            <div className="whale-voice-grid">
              <label className="whale-voice-row">
                <input
                  type="checkbox"
                  checked={feedEnabled}
                  disabled={feedBusy}
                  onChange={(e) => void applyFeed(e.target.checked, feedRoom)}
                />
                <span>{t('live.whale.feed.toggle')}</span>
              </label>
              <span
                className="whale-voice-row muted"
                data-feed-channel={feedState ? feedState.channel : 'unknown'}
                data-feed-connected={feedState && feedState.connected ? 'true' : 'false'}
              >
                {t('outb.whale.feedStatus', { channel: feedChannel, conn: feedConnName, dropped: feedDropped })}
              </span>
            </div>
            <div className="whale-song-row" style={{ marginTop: 6 }}>
              <input
                type="text"
                value={feedRoom}
                maxLength={64}
                placeholder={t('live.whale.feed.room')}
                aria-label={t('live.whale.feed.room')}
                aria-invalid={feedRoomBad}
                onChange={(e) => {
                  feedRoomDirtyRef.current = true
                  setFeedRoom(e.target.value)
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void applyFeed(feedEnabled, feedRoom)
                }}
              />
              <Button
                size="sm"
                kind="ghost"
                disabled={feedBusy || feedRoomBad}
                onClick={() => void applyFeed(feedEnabled, feedRoom)}
              >
                {feedBusy ? t('outb.whale.applying') : t('live.whale.feed.apply')}
              </Button>
            </div>
            {feedRoomBad ? (
              <p className="whale-line whale-bad">{t('outb.whale.roomRule')}</p>
            ) : null}
            {feedState && feedState.enabled && feedState.channel === 'none' && feedState.channelReason !== '' ? (
              <p className="whale-line muted">{t('outb.whale.serverNotAttached', { reason: feedState.channelReason })}</p>
            ) : null}
            {feedPollErr ? (
              <p className="whale-line whale-alert" role="alert">
                {t('outb.whale.pollFailed', { err: feedPollErr })}
              </p>
            ) : null}
            {feedErr ? (
              <p className="whale-line whale-alert" role="alert">
                {feedErr}
              </p>
            ) : null}
          </section>

          <section className="whale-ready">
            <div className="whale-section-title">{t('live.whale.ready.title')}</div>

            <label className="whale-field">
              <span>{t('outb.whale.pushUrl')}</span>
              <input
                className={urlOk || pushUrl.trim() === '' ? '' : 'whale-invalid'}
                type="text"
                value={pushUrl}
                placeholder="rtmp://push.example.com/live"
                onChange={(e) => setPushUrl(e.target.value)}
              />
              {urlOk || pushUrl.trim() === '' ? null : (
                <em className="whale-bad">{t('outb.whale.rtmpOnly')}</em>
              )}
            </label>
            <div className="whale-field-row">
              <Button size="sm" kind="ghost" onClick={() => void copyPushUrl()}>
                {copied ? t('outb.whale.copiedPushUrl') : t('outb.whale.copyPushUrl')}
              </Button>
              <Button size="sm" kind="ghost" onClick={() => void runDns(pushHost)}>
                {t('outb.whale.recheckDns')}
              </Button>
              <span className="muted" style={{ fontSize: 12 }}>
                {t('outb.whale.keyNoCopyHint')}
              </span>
            </div>

            <label className="whale-field">
              <span>{t('outb.whale.streamKey')}</span>
              <input
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={streamKey}
                placeholder={t('outb.whale.streamKeyPh')}
                onChange={(e) => setStreamKey(e.target.value)}
              />
              {streamKey !== '' && !keyOk ? (
                <em className="whale-bad">{t('outb.whale.streamKeyLen')}</em>
              ) : null}
            </label>

            <div className="whale-field">
              <span>{t('outb.whale.contentSource')}</span>
              <div className="whale-audio-opts" role="radiogroup" aria-label={t('outb.whale.contentSource')}>
                {(Object.keys(SOURCE_KEYS) as ContentSource[]).map((opt) => (
                  <label key={opt} className="whale-audio-opt">
                    <input
                      type="radio"
                      name="whale-content-source"
                      value={opt}
                      checked={contentSource === opt}
                      onChange={() => setContentSource(opt)}
                    />
                    <span>{t(SOURCE_KEYS[opt])}</span>
                  </label>
                ))}
              </div>
            </div>

            <ul className="whale-check">
              <li className={urlOk ? 'ok' : 'bad'}>
                <span>{urlOk ? '✓' : '✗'}</span>
                {t('live.whale.ready.item.url')}
                {urlOk ? null : <em>{t('outb.whale.rtmpOnly')}</em>}
              </li>
              <li className={keyOk ? 'ok' : 'bad'}>
                <span>{keyOk ? '✓' : '✗'}</span>
                {t('live.whale.ready.item.key')}
                {keyOk ? null : <em>{t('outb.whale.streamKeyLen')}</em>}
              </li>
              <li className="ok">
                <span>✓</span>
                {t('live.whale.ready.item.source', { name: sourceName })}
              </li>
              <li className={hostOk ? 'ok' : 'bad'}>
                <span>{hostOk ? '✓' : '✗'}</span>
                {t('live.whale.ready.item.host')}
                {hostOk ? null : <em>{t('outb.whale.hostStatus', { status: label || t('outb.whale.notStarted') })}</em>}
              </li>
              <li className={dnsOk ? 'ok' : 'bad'}>
                <span>{dnsOk ? '✓' : dns.phase === 'checking' ? '…' : '✗'}</span>
                {t('live.whale.ready.item.dns')}
                {dnsOk ? null : (
                  <em>
                    {dns.phase === 'checking'
                      ? t('outb.whale.dnsChecking')
                      : dns.phase === 'idle'
                        ? t('outb.whale.dnsInvalidUrl')
                        : t('outb.whale.dnsFail', {
                            reason: dns.reason || 'unknown',
                            extra: dns.count ? t('outb.whale.dnsAddrCount', { n: dns.count }) : '',
                          })}
                  </em>
                )}
              </li>
            </ul>

            {readyAll ? (
              <p className="whale-ready-ok">{t('live.whale.ready.ok')}</p>
            ) : null}
          </section>

          {/* 点歌面板（W5）：只读队列 + 入队（POST :8017/api/songs） */}
          <section className="whale-song">
            <div className="whale-section-title">{t('live.whale.song.title')}</div>
            {songPanel.provider === 'ready' ? (
              <p className="whale-line muted">{t('outb.whale.songProvider', { id: songPanel.providerId || t('outb.whale.configured') })}</p>
            ) : (
              <p className="whale-line muted">{t('live.whale.song.provider.disabled')}</p>
            )}
            {songPanel.now ? (
              <div className="whale-song-now">
                <strong className="whale-song-title">{songPanel.now.title}</strong>
                <span className="muted">{songPanel.now.requester}</span>
                <span className="whale-badge">
                  {songPanel.now.audio_state === 'no_audio'
                    ? t('live.whale.song.only_queued')
                    : t('outb.whale.playing')}
                </span>
                {songPanel.now.inserted ? (
                  <span className="whale-badge whale-badge-inserted">{t('live.whale.song.inserted')}</span>
                ) : null}
              </div>
            ) : (
              <p className="whale-line muted">{t('outb.whale.nothingPlaying')}</p>
            )}
            <ul className="whale-song-queue">
              {songPanel.queue.length === 0 ? (
                <li className="muted">{t('outb.whale.queueEmpty')}</li>
              ) : (
                songPanel.queue.slice(0, 5).map((s, i) => (
                  <li key={`${s.id}-${i}`}>
                    <span className="whale-song-index">{i + 1}</span>
                    <span className="whale-song-title">{s.title}</span>
                    <span className="muted">{s.requester}</span>
                    {s.inserted ? (
                      <span className="whale-badge whale-badge-inserted">{t('live.whale.song.inserted')}</span>
                    ) : null}
                    {s.gift_name !== '' ? <span className="muted">· {s.gift_name}</span> : null}
                  </li>
                ))
              )}
            </ul>
            <div className="whale-song-row">
              <input
                type="text"
                value={songTitle}
                maxLength={100}
                placeholder={t('outb.whale.songPh')}
                onChange={(e) => setSongTitle(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void submitSong()
                }}
              />
              <Button
                size="sm"
                kind="primary"
                disabled={songBusy || songTitle.trim() === ''}
                onClick={() => void submitSong()}
              >
                {songBusy ? t('outb.whale.enqueuing') : t('outb.whale.requestSong')}
              </Button>
            </div>
            {songPanel.error ? (
              <p className="whale-line whale-alert" role="alert">
                {songPanel.error}
              </p>
            ) : null}
          </section>

          <p className="whale-line muted">{t('live.whale.hint.manual')}</p>
          <div className="whale-line muted">
            <div>{t('live.whale.hint.push')}{t('outb.whale.manualRunHint')}</div>
            <pre className="whale-code">{t('outb.whale.ffmpegCmd')}</pre>
            <pre className="whale-code">{t('outb.whale.obsGuide')}</pre>
          </div>
        </div>
      </aside>
    </>
  )
}