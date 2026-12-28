import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { api, getConsoleToken } from '../api'
import { usePageActive } from '../app/PageActivityContext'
import { isRankTrigger } from '../lib/rankCast'
import LivePushPanel from '../components/LivePushPanel'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { useViewMode } from '../hooks/useViewMode'
import { HelpTipPopover } from '../components/HelpTip'
import VIPCompareModal from '../components/VIPCompareModal'
import { getLang, getLocaleTag, hasKey, t, useLang } from '../i18n'
import { Badge, Button, Confirm, Empty, Field, Input, Mono, Modal, Textarea } from '../components/ui'
import LiveInsights from '../components/LiveInsights'
import LivePlayer from '../components/LivePlayer'
import ThumbCard from '../components/ThumbCard'
import WhaleDrawer from '../components/WhaleDrawer'
import { StepWizardBar, type WizardStepDef } from '../components/StepWizard'
import { feedWhaleFrame } from '../lib/whaleBridge'
import type { WhaleAudioPrimary } from '../lib/whaleBridge'
import { safeExternalUrl } from '../lib/safeUrl'

type RecSession = {
  room_id?: string
  status?: string
  source?: string
  anchor_name?: string
  out_dir?: string
  error?: string
}

type RecStatus = {
  auto?: boolean
  running?: number
  max_concurrent?: number
  disk_free_gb?: number
  sessions?: RecSession[]
  ffmpeg_ok?: boolean
  dir?: string
}

/**
 * 直播间监控 —— **多列看板**（单页，页面本身不滚动）。
 *
 * 交互模型（用户 2026-10-18 明确要求）:
 *   · 每个直播间 = 一列，横向排列；宽度不够就横向滚动
 *   · 列内纵向滚动，各列互不影响
 *   · 每列**独立控制**：自己的标签页、刷新、实时流、暂停、关闭
 *   · 整页只有一屏：顶部一条工具栏 + 下面列区，不产生页面级滚动条
 *
 * 轮询设计（关键，别改成「每列一个 setInterval」）:
 *   单一定时器每秒 tick，挑出 nextAt 到期的列，最多同时刷 2 个。
 *   刷完 nextAt = now + interval × (0.85~1.15) 抖动，请求天然错开。
 *   连续失败按 2^n 退避（最长 60s），避免把风控越撞越死。
 *   列内容（弹幕/榜单/礼物）**不进自动轮询** —— 只在切标签或手动刷新时拉，
 *   否则 10 列 × 15 秒窗口 = 持续把账号往风控里送。
 */

type Room = {
  room_id?: string
  status?: number
  title?: string
  user_count?: number
  like_count?: number
  owner?: { uid?: string; nickname?: string; sec_uid?: string }
  admins?: string[]
  stream?: { id_str?: string; default_resolution?: string }
  luckymoney_num?: number
  cover?: string
}

type ChatMsg = {
  user?: { nickname?: string; uid?: string } | string
  /** 实测两路口径: SSE/总线 chat 帧带平铺 user_id (web uid, chat.py User f38/f2);
   *  /api/live/chat 的 messages 只有 nickname/content/ts, 拿不到就不填, 绝不臆造。 */
  user_id?: string
  nickname?: string
  content?: string
  text?: string
  gift_name?: string
  /** 后端 `_enrich_gift` 产出：`count` 为真实数量，`diamond` 为单价（非总价）。 */
  gifts?: { name?: string; diamond?: number; count?: number }[]
  diamond?: number
  kind?: string
  /** 总线帧若带 msg_id 则用它做跨路去重（鲸鱼娘桥接）。 */
  msg_id?: string
  /** 前端接收时刻 (ms)。后端不下发消息时间, 只能记到达时间。 */
  t?: number
}

type ChatResp = {
  ok?: boolean
  messages?: ChatMsg[]
  total?: number
  unique_speakers?: number
  top_speakers?: { nickname?: string; count?: number; uid?: string }[]
  room_stats?: { online_user_count?: number; online_delta?: number; samples?: number }
  lottery_excluded?: number
  errors?: string[]
  error?: string
}

type RankUser = {
  rank?: number
  nickname?: string
  uid?: string
  user_id?: string
  score?: number
  pay_level?: number
  fans_level?: number
  is_following?: boolean
  is_follower?: boolean
  gifts?: number
  diamond_total?: number
  last_ts?: number
  avatar?: string
}
type RankResp = {
  ok?: boolean
  users?: RankUser[]
  count?: number
  error?: string
  verdict?: string
  masked?: boolean
  masked_count?: number
  score_is_stub?: boolean
}
type RankKind = 'aud' | 'gift'
type Gift = { id?: string | number; name?: string; diamond_count?: number }

type TabKey = 'chat' | 'rank' | 'stat' | 'auto'
type LiveGuideStep = 'account' | 'rooms' | 'stream' | 'interact'

type AutoDmCfg = {
  enabled?: boolean
  threshold?: number
  window_minutes?: number
  template?: string
  max_chars?: number
  max_per_hour?: number
  room_scope?: string
}
type AutoDmLog = {
  room_id?: string
  user_id?: string
  nickname?: string
  decision?: string
  reason?: string
  job?: string
  text?: string
  ts?: number
  conv_id?: string
  msg_id?: string
}
type AutoDmStats = Record<string, number>
type AutoDmResp = { config?: AutoDmCfg; logs?: AutoDmLog[]; stats?: AutoDmStats; note?: string }
type AutoDmDryResp = {
  ok?: boolean
  decisions?: { user_id?: string; nickname?: string; decision?: string; reason?: string }[]
  logged?: number
  error?: string
}
type LiveGiftUser = {
  user_id?: string
  nickname?: string
  cnt?: number
  qty_total?: number
  diamond_total?: number
  first_ts?: number
  last_ts?: number
  gifts?: {
    gift_name?: string
    gift_id?: number | string
    qty?: number
    diamond_total?: number
    events?: number
    last_ts?: number
  }[]
}
type LiveGiftsResp = {
  room_id?: string
  minutes?: number
  totals?: {
    event_rows?: number
    qty_total?: number
    diamond_total?: number
    real_users?: number
    gift_kinds?: number
  }
  users?: LiveGiftUser[]
  recent?: unknown[]
  source_note?: string
  error?: string
}
type EngineStatus = {
  running?: boolean
  started?: number
  ticks?: number
  last_tick?: number
  last_error?: string | null
  rooms?: Record<string, Record<string, unknown>>
  config?: {
    engine?: { interval_s?: number }
    autodm?: AutoDmCfg
    lottery?: Record<string, unknown>
  }
  notes?: Record<string, string>
}
type ModRow = { user_id?: string; role?: string; nickname?: string; inferred?: boolean; account_id?: string }
type ModsResp = { ok?: boolean; room_id?: string; list?: ModRow[]; source_note?: string; error?: string }
type LotRow = { lottery_id?: string; draw_time?: number; count_down?: number; status?: string; conditions?: Record<string, unknown> }
type LotteryLogRow = {
  room_id?: string
  lottery_id?: string
  nickname?: string
  decision?: string
  reasons?: string | string[]
  gathers?: string
  ts?: number
  status_code?: number
  flat?: unknown
}
type LotAutoResp = { last?: LotRow; statuses?: { status?: string; mode?: string; reason?: string; last_code?: number; at?: string }; monitors?: Record<string, unknown>; source_notes?: Record<string, string>; note?: string }
type LotEvalResp = {
  decision?: string
  reasons?: string[]
  flat?: LotRow | null
  meta?: Record<string, unknown>
  perform_result?: Record<string, unknown> | null
}

// 这些响应类型由接口文档保留；导出以免 noUnusedLocals 误报。
export type _LiveApiTypes = [
  AutoDmResp, AutoDmDryResp, LiveGiftsResp, EngineStatus,
  ModsResp, LotteryLogRow, LotAutoResp, LotEvalResp,
]

type Slot = {
  rid: string
  room?: Room
  tab: TabKey
  chat?: ChatResp
  msgs: ChatMsg[]
  rank?: RankResp
  /** 榜单数据源: aud=官方在线观众榜 / gift=本地贡献榜(gift_events) */
  rankKind: RankKind
  gifts?: Gift[]
  cState: 'idle' | 'loading' | 'ok' | 'error'
  cErr?: string
  /** 上一次「采 15s」拿到的弹幕条数, 用来画每列指标 */
  danmakuN?: number
  /** 任务 4: 监控开始时间(ms)与累计收到的弹幕条数 (SSE 逐条累加) */
  liveSince?: number
  liveCount?: number
  /** 实时来源: ws=采集器推送总线(实时) / poll=LiveHub 轮询(≤9s) */
  liveSrc?: 'ws' | 'poll'
  live: boolean
  paused: boolean
  state: 'idle' | 'loading' | 'ok' | 'error'
  /** 进入 loading 的时刻 (ms)。用于把卡死的请求判超时, 否则调度器会永久停摆。 */
  loadingSince?: number
  err?: string
  nextAt: number
  updatedAt?: number
  intervalMs: number
  fails: number
}

// ---------------------------------------------------------------- 历史监控
//
// 只记 **房间号 + 房间名 + 主播名 + 最后监控时间**（用户明确要求"只需要记录
// 直播间号和名字"）。存 localStorage 而不是后端：这是"我这台机器看过哪些房间"，
// 属于本机偏好，没必要进数据库、也不该跟着账号走。
const HISTORY_KEY = 'live.room.history.v1'
const HISTORY_MAX = 300

type HistItem = { rid: string; title: string; anchor?: string; ts: number }

function readHist(): HistItem[] {
  try {
    const raw = localStorage.getItem(HISTORY_KEY)
    if (!raw) return []
    const arr: unknown = JSON.parse(raw)
    if (!Array.isArray(arr)) return []
    return arr.filter(
      (x): x is HistItem =>
        !!x && typeof x === 'object' && typeof (x as HistItem).rid === 'string',
    )
  } catch {
    return []
  }
}

function writeHist(list: HistItem[]): void {
  try {
    localStorage.setItem(HISTORY_KEY, JSON.stringify(list.slice(0, HISTORY_MAX)))
  } catch {
    /* 隐私模式/配额满: 忽略, 不影响主功能 */
  }
}

function parseRoomInput(raw: string): string {
  const s = (raw || '').trim()
  if (!s) return ''
  const pathMatch =
    s.match(/douyin\.com\/(?:root|follow|discover|webcast)?\/?live\/(\d{6,15})/i) ||
    s.match(/live\.douyin\.com\/(\d{6,15})/i)
  if (pathMatch) return pathMatch[1]

  const qRoom = s.match(/[?&]room_id=(\d{15,25})/)
  if (qRoom) return qRoom[1]

  if (/^\d{6,}$/.test(s)) return s

  const m = s.match(/(\d{6,})/)
  return m ? m[1] : s
}

interface LiveResolveResp {
  ok?: boolean
  web_rid?: string
  room_id?: string
  title?: string
  error?: string
  cached?: boolean
}

/** 10~12 位是直播间分享链接里的 web_rid，不是接口要的 19 位 room_id。 */
function needsWebRidResolve(raw: string, rid: string): boolean {
  if (!rid) return false
  if (/douyin\.com|^https?:\/\//i.test(raw)) return true
  return /^\d{6,14}$/.test(rid)
}

async function resolveRoomInput(raw: string, accountId: string): Promise<string> {
  const rid = parseRoomInput(raw)
  if (!rid || !needsWebRidResolve(raw, rid)) return rid
  try {
    const r = await api.post<LiveResolveResp>(
      '/api/live/resolve_room',
      { url: raw, account_id: accountId || undefined },
      undefined,
      60000,
    )
    if (r?.ok && r.room_id) return String(r.room_id)
  } catch {
    // 解析失败时保留原值，让旧逻辑显示“未开播”而不是无声丢弃。
  }
  return rid
}

function fmt(v: unknown): string {
  if (v === null || v === undefined) return '—'
  const n = Number(v)
  if (!Number.isFinite(n)) return String(v)
  if (n >= 100000000) return (n / 100000000).toFixed(1) + t('live.num.yi')
  if (n >= 10000) return (n / 10000).toFixed(1) + t('live.num.wan')
  return String(n)
}

function msgUser(m: ChatMsg): string {
  if (m.user && typeof m.user === 'object') return m.user.nickname || t('live.anon')
  if (typeof m.user === 'string') return m.user
  return m.nickname || t('live.anon')
}

/** 消息里可定位的 peer uid (R7 深链/快捷面板用); 拿不到就空串。 */
function chatUid(m: ChatMsg): string {
  if (m.user && typeof m.user === 'object' && m.user.uid) return String(m.user.uid)
  if (m.user_id) return String(m.user_id)
  return ''
}

/** 本地时间 (HH:MM), 审计行展示用。 */
function fmtWhen(ts?: number): string {
  if (!ts || !Number.isFinite(Number(ts))) return '—'
  const ms = Number(ts) < 1e12 ? Number(ts) * 1000 : Number(ts)
  return new Date(ms).toLocaleTimeString(getLocaleTag(), { hour12: false })
}

/** 决策徽标: sent/joined 绿, failed 红, skipped 黄, dry_run/其它灰蓝。 */
function decTone(d?: string): 'ok' | 'bad' | 'warn' | 'info' | 'neutral' {
  if (d === 'sent' || d === 'joined' || d === 'join_allowed') return 'ok'
  if (d === 'failed') return 'bad'
  if (d === 'skipped') return 'warn'
  if (d === 'dry_run') return 'info'
  return 'neutral'
}

/** 决策码竞争文案: live.auto.dec.* (自动私信) → live.lot.dec.* (福袋) → 原码。 */
function decLabel(d?: string): string {
  if (!d) return '—'
  for (const k of ['live.auto.dec.' + d, 'live.lot.dec.' + d]) {
    if (hasKey(k)) return t(k)
  }
  return d
}

// ---------------- R1: 自动私信配置共享缓存 (快捷面板预填模板用) ----------------
let autoDmCfgMemo: { at: number; cfg: AutoDmCfg } | null = null

async function fetchAutoDmConfig(): Promise<AutoDmCfg> {
  if (autoDmCfgMemo && Date.now() - autoDmCfgMemo.at < 30000) return autoDmCfgMemo.cfg
  const r = await api.get<AutoDmResp>('/api/live/auto_dm', { limit: 1 })
  const cfg = r.config || {}
  autoDmCfgMemo = { at: Date.now(), cfg }
  return cfg
}

function noteAutoDmCfg(cfg?: AutoDmCfg): void {
  if (cfg) autoDmCfgMemo = { at: Date.now(), cfg }
}

// ---------------- R7: 房间身份 (主播/房管) 60s 模块级缓存 ----------------
const MODS_TTL_MS = 60_000
type ModsMemo = { at: number; map: Record<string, 'anchor' | 'moderator'>; err?: string }
const modsMemo = new Map<string, ModsMemo>()

/**
 * 每列自己这里只拉 1 次/60s（多列同房间共享缓存），失败 15s 后可重试。
 * 数据源诚实口径: room_info 的 admin_user_ids / owner_user_id, WS 通道不解析
 * 房管消息 —— 只信后端 /api/live/moderators 的 rows, 绝不前端臆造。
 */
function useModerators(rid: string, accountId: string): { roleOf: Record<string, 'anchor' | 'moderator'>; err?: string } {
  const pageActive = usePageActive()
  const key = accountId + '|' + rid
  const memo = modsMemo.get(key)
  const [, bump] = useState(0)
  useEffect(() => {
    if (!pageActive) return
    let dead = false
    let busy = false
    const maybe = async () => {
      if (document.hidden) return
      const cur = modsMemo.get(key)
      if (busy || (cur && Date.now() - cur.at < MODS_TTL_MS)) return
      busy = true
      try {
        const r = await api.get<ModsResp>('/api/live/moderators', {
          room_id: rid,
          ...(accountId ? { account_id: accountId } : {}),
        })
        const map: Record<string, 'anchor' | 'moderator'> = {}
        for (const row of r.list || []) {
          const uid = String(row.user_id || '')
          if (!uid) continue
          if (row.role === 'anchor') map[uid] = 'anchor'
          else if (row.role === 'moderator') map[uid] = 'moderator'
        }
        modsMemo.set(key, { at: Date.now(), map })
      } catch (e) {
        modsMemo.set(key, {
          at: Date.now() - MODS_TTL_MS + 15000,
          map: {},
          err: String((e as Error).message || e),
        })
      }
      busy = false
      if (!dead) bump((x) => x + 1)
    }
    void maybe()
    const h = window.setInterval(() => {
      if (!document.hidden) void maybe()
    }, 20000)
    return () => { dead = true; window.clearInterval(h) }
  }, [key, pageActive])
  return { roleOf: memo?.map ?? {}, err: memo?.err }
}

// ---------------- R5: 礼物落库累计 (25s 自动刷新, 页面隐藏时暂停) ----------------
/**
 * GET /api/live/gifts?minutes=0 —— 后端 live_gifts 流水聚合。
 * 数据源边界(后端如实下发 source_note): 弹幕口令 x gift_catalog;
 * WS 通道不解析 WebcastGiftMessage, 空数据不是 bug 而是口径如上。
 */
function useGifts(rid: string, enabled: boolean): {
  data: LiveGiftsResp | null
  err: string
  loading: boolean
  reload: () => void
} {
  const pageActive = usePageActive()
  const [data, setData] = useState<LiveGiftsResp | null>(null)
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(false)
  const [n, setN] = useState(0)
  useEffect(() => {
    setData(null)
    setErr('')
  }, [rid])
  useEffect(() => {
    if (!enabled || !pageActive) return
    let dead = false
    let busy = false
    const load = async () => {
      if (busy || document.hidden) return
      busy = true
      setLoading(true)
      try {
        const r = await api.get<LiveGiftsResp>('/api/live/gifts', {
          room_id: rid,
          minutes: 0,
          users_limit: 60,
          recent_limit: 0,
        })
        if (!dead) {
          setData(r)
          setErr('')
        }
      } catch (e) {
        if (!dead) setErr(String((e as Error).message || e))
      } finally {
        busy = false
        if (!dead) setLoading(false)
      }
    }
    void load()
    const h = window.setInterval(() => {
      // 页面切走时暂停 —— 别让后台标签页持续打接口
      if (!document.hidden && enabled) void load()
    }, 25000)
    return () => { dead = true; window.clearInterval(h) }
  }, [rid, enabled, n, pageActive])
  return {
    data,
    err,
    loading,
    reload: () => setN((x) => x + 1),
  }
}

// ---------------- ⑦ 引擎健康状态点 ----------------
/**
 * /api/live/engine/status 每 30s 一次 (页面隐藏时停)。
 * 红: 任务没了/接口失败; 黄: 任务在但最近一跳记录过异常; 绿: 正常。
 * 说明: last_error 引擎成功后不主动清除, 只表示"曾经跳过一次", 详情如实展示。
 */
function EnginePill() {
  useLang()
  const pageActive = usePageActive()
  const [open, setOpen] = useState(false)
  const [d, setD] = useState<EngineStatus | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const loadRef = useRef<() => void>(() => {})

  useEffect(() => {
    if (!pageActive) return
    let dead = false
    let inFlight = false
    const load = async () => {
      if (inFlight || document.hidden) return
      inFlight = true
      setBusy(true)
      try {
        const r = await api.get<EngineStatus>('/api/live/engine/status')
        if (!dead) { setD(r); setErr('') }
      } catch (e) {
        if (!dead) setErr(String((e as Error).message || e))
      } finally {
        inFlight = false
        if (!dead) setBusy(false)
      }
    }
    loadRef.current = () => void load()
    void load()
    const h = window.setInterval(() => {
      if (!document.hidden) void load()
    }, 30000)
    return () => { dead = true; window.clearInterval(h) }
  }, [pageActive])

  const tone: 'ok' | 'bad' | 'warn' | 'neutral' = err || d?.running === false
    ? 'bad'
    : d?.running && d.last_error ? 'warn' : d?.running ? 'ok' : 'neutral'
  const now = Date.now()
  const age = d?.last_tick ? Math.max(0, Math.round((now - d.last_tick * (d.last_tick < 1e12 ? 1000 : 1)) / 1000)) : null
  const rooms = Object.keys(d?.rooms || {}).length
  const itv = Math.round(Number(d?.config?.engine?.interval_s || 10))
  const ad = d?.config?.autodm || {}
  const lt = d?.config?.lottery || {}

  return (
    <div style={{ position: 'relative' }}>
      <button
        onClick={() => setOpen((v) => !v)}
        title={t('live.eng.title')}
        style={{
          display: 'inline-flex',
          gap: 6,
          alignItems: 'center',
          border: '1px solid var(--line)',
          background: 'transparent',
          borderRadius: 999,
          padding: '3px 10px',
          fontSize: 12,
          cursor: 'pointer',
          color: 'var(--fg2)',
        }}
      >
        <span
          style={{
            width: 8,
            height: 8,
            borderRadius: 999,
            background: tone === 'ok' ? 'var(--ok, #3a3)' : tone === 'bad' ? 'var(--bad, #c33)' : tone === 'warn' ? 'var(--warn, #d90)' : 'var(--fg3, #888)',
            flex: '0 0 auto',
          }}
          aria-hidden
        />
        {tone === 'bad' ? t('live.eng.pill_bad') : t('live.eng.pill_ok')}
      </button>
      {open ? (
        <div
          style={{
            position: 'absolute',
            top: 'calc(100% + 6px)',
            right: 0,
            zIndex: 30,
            width: 360,
            maxWidth: '90vw',
            border: '1px solid var(--line)',
            borderRadius: 8,
            background: 'var(--bg2, #14161a)',
            padding: 10,
            display: 'grid',
            rowGap: 5,
            boxShadow: '0 6px 24px rgba(0,0,0,.25)',
          }}
        >
          <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <strong>{t('live.eng.title')}</strong>
            <span style={{ flex: '1 1 auto' }} />
            <Button size="sm" kind="ghost" busy={busy} onClick={() => loadRef.current()}>
              {t('live.eng.refresh')}
            </Button>
            <button onClick={() => setOpen(false)} style={{ fontSize: 12 }}>✕</button>
          </div>
          <span className="muted" style={{ fontSize: 11.5 }}>
            {t('live.eng.running_line', {
              v: d?.running === false ? 'no' : 'yes',
              t: String(d?.ticks ?? '—'),
              age: age === null ? '—' : String(age),
              n: String(rooms),
            })}
          </span>
          <span className="muted" style={{ fontSize: 11.5 }}>
            {t('live.eng.gifts_note', { itv: String(itv) })}
          </span>
          <span className="muted" style={{ fontSize: 11.5 }}>
            {t('live.eng.autodm')}: {ad.enabled ? t('live.eng.on') : t('live.eng.off')} ·{' '}
            {t('live.auto.threshold')} {String(ad.threshold ?? '—')} ·{' '}
            {t('live.auto.max_per_hour')} {String(ad.max_per_hour ?? '—')}
          </span>
          <span className="muted" style={{ fontSize: 11.5 }}>
            {t('live.eng.lottery')}: {lt.enabled ? t('live.eng.on') : t('live.eng.off')}
          </span>
          <span className="muted" style={{ fontSize: 11, wordBreak: 'break-all' }}>
            {t('live.eng.last_error')}: <Mono>{d?.last_error || t('live.eng.no_error')}</Mono>
          </span>
          {err ? <span style={{ fontSize: 11, color: 'var(--bad, #c33)' }}>{err}</span> : null}
        </div>
      ) : null}
    </div>
  )
}

export default function Live() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const { user } = useAuth()
  const { showDetails } = useViewMode()
  const isAdmin = user?.role === 'admin'
  const isVip0 = !isAdmin && (user?.vip_level ?? 0) < 1
  const isUnderVip2 = !isAdmin && (user?.vip_level ?? 0) < 2
  const [showVipModal, setShowVipModal] = useState(false)
  const navigate = useNavigate()
  const { activeAccountId: accountId } = useAccount()
  const [slots, setSlots] = useState<Record<string, Slot>>({})
  const slotsRef = useRef<Record<string, Slot>>({})
  slotsRef.current = slots
  const liveDraftKey = 'live.form'
  const initLiveDraft = useMemo(
    () => readSessionDraft<{ batchInput?: string; sec?: 'board' | 'hist'; colWidth?: string }>(user?.id, liveDraftKey, {}),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )
  const [batchInput, setBatchInput] = useState(initLiveDraft.batchInput ?? '')
  // 页面内子分类导航（纯布局分区，调度逻辑与之无关）。
  const [sec, setSec] = useState<'board' | 'hist'>(initLiveDraft.sec === 'hist' ? 'hist' : 'board')
  const [guideStep, setGuideStep] = useState<LiveGuideStep | null>(null)
  const accountBarRef = useRef<HTMLDivElement | null>(null)
  const addBoxRef = useRef<HTMLDivElement | null>(null)
  const boardRef = useRef<HTMLDivElement | null>(null)
  const [colWidth, setColWidth] = useState(initLiveDraft.colWidth || '340')
  const draftOwnerRef = useRef<string | undefined>(user?.id)
  const skipDraftWriteRef = useRef(false)
  useEffect(() => {
    if (draftOwnerRef.current === user?.id) return
    draftOwnerRef.current = user?.id
    skipDraftWriteRef.current = true
    const next = readSessionDraft<{ batchInput?: string; sec?: 'board' | 'hist'; colWidth?: string }>(user?.id, liveDraftKey, {})
    setBatchInput(next.batchInput ?? '')
    setSec(next.sec === 'hist' ? 'hist' : 'board')
    setColWidth(next.colWidth || '340')
  }, [user?.id])
  useEffect(() => {
    if (skipDraftWriteRef.current) {
      skipDraftWriteRef.current = false
      return
    }
    writeSessionDraft(user?.id, liveDraftKey, { batchInput, sec, colWidth })
  }, [user?.id, batchInput, sec, colWidth])
  /** 当前打开「直播数据」面板的房间（每列独立管理） */
  const [insightsRid, setInsightsRid] = useState('')
  const [tip, setTip] = useState('')
  const [busy, setBusy] = useState(false)
  const streamsRef = useRef<Record<string, AbortController>>({})
  const [hist, setHist] = useState<HistItem[]>(() => readHist())
  const [showHist, setShowHist] = useState(false)
  // 人气榜口令去抖：同一口令 60 s 内只触发一次（后端也会去重）。
  const rankCastAtRef = useRef(0)
  // 直推大肥鱼面板（参数全部收在面板内，不占页面）。
  const [showPush, setShowPush] = useState(false)
  // 播放器/录像: 每列的播放开关 + 全局录像状态 (5s 轮询)。
  const [players, setPlayers] = useState<Record<string, boolean>>({})
  // 主音源：父页持有，`whale_tts`/`mute` 时强制静音抖音拉流（T3-8/W7）。
  const [whaleAudio, setWhaleAudio] = useState<WhaleAudioPrimary>('mute')
  const [rec, setRec] = useState<RecStatus | null>(null)
  const [recBusy, setRecBusy] = useState(false)
  const pageActive = usePageActive()

  useEffect(() => {
    if (!pageActive) return
    let alive = true
    const tick = async (): Promise<void> => {
      if (document.hidden) return
      try {
        const r = await api.get<RecStatus>('/api/live/record/status',
          accountId ? { account_id: accountId } : undefined)
        if (alive) setRec(r)
      } catch {
        /* 录像器未初始化时保持 null，不打扰页面 */
      }
    }
    void tick()
    const timer = window.setInterval(() => {
      if (!document.hidden) void tick()
    }, 5000)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [accountId, pageActive])

  // 切换账号必须断开旧账号的所有 SSE，并清空看板，避免旧账号数据继续流入。
  useEffect(() => {
    for (const k of Object.keys(streamsRef.current)) streamsRef.current[k].abort()
    streamsRef.current = {}
    setSlots({})
    setGuideStep(null)
  }, [accountId])

  // 私信卡片深链: /#/live?room_id=xxx (兼容 rid=)。keep-alive 页面常驻 + hash
  // 刷新会重触发 —— 用 spDoneRef 记「处理过的 rid」: 同一 rid 只加一次,
  // 参数变化后允许再处理; 已在池里只提示不重复加。
  const [sp] = useSearchParams()
  const spRidRaw = (sp.get('room_id') || sp.get('rid') || '').trim()
  const spRid = spRidRaw ? parseRoomInput(spRidRaw) : ''
  const spDoneRef = useRef('')
  useEffect(() => {
    if (!pageActive) return
    if (!spRid || spDoneRef.current === spRid) return
    spDoneRef.current = spRid
    void addToPoolLive([spRid]).then((addedN) => {
      setTip(addedN ? t('live.board.added', { n: addedN }) : t('live.board.already'))
    })
  }, [spRid, pageActive])

  /** 把房间记进历史（按 rid 去重, 更新名字与时间）。 */
  function rememberRoom(rid: string, room?: Room): void {
    if (!room) return
    const title = String(room.title || '').trim()
    const anchor = String(room.owner?.nickname || '').trim()
    if (!title && !anchor) return
    setHist((prev) => {
      const next = [
        { rid, title, anchor, ts: Date.now() },
        ...prev.filter((x) => x.rid !== rid),
      ].slice(0, HISTORY_MAX)
      writeHist(next)
      return next
    })
  }

  function patch(rid: string, p: Partial<Slot>): void {
    setSlots((prev) => {
      const s = prev[rid]
      if (!s) return prev
      return { ...prev, [rid]: { ...s, ...p } }
    })
  }

  /** 弹幕口令命中的「人气榜」播报：拉 Top10 → 大肥鱼播报 → 推流页全屏展示。 */
  function maybeCastRank(rid: string): void {
    const now = Date.now()
    if (now - rankCastAtRef.current < 60_000) return
    rankCastAtRef.current = now
    const slot = slotsRef.current[rid]
    const anchor = String(slot?.room?.owner?.uid || '')
    void api
      .post('/api/live_rank/cast/start', {
        room_id: rid,
        anchor_id: anchor,
        limit: 10,
        speak: true,
        trigger: 'danmaku',
      })
      .catch(() => undefined)
  }

  async function refreshRoom(rid: string): Promise<void> {
    patch(rid, { state: 'loading', loadingSince: Date.now() })
    try {
      const r = await api.get<{ ok?: boolean; room_slim?: Room; error?: string }>(
        '/api/live/room_info',
        { room_id: rid, ...(accountId ? { account_id: accountId } : {}) },
      )
      if (r.error) throw new Error(r.error)
      const s = slotsRef.current[rid]
      const slim = r.room_slim || {}
      rememberRoom(rid, slim)
      patch(rid, {
        room: slim,
        state: 'ok',
        err: undefined,
        fails: 0,
        updatedAt: Date.now(),
        nextAt: Date.now() + (s ? s.intervalMs : 12000) * (0.85 + Math.random() * 0.3),
      })
    } catch (e) {
      const s = slotsRef.current[rid]
      const fails = (s?.fails || 0) + 1
      const base = Math.max(12000, Object.keys(slotsRef.current).length * 5000)
      patch(rid, {
        state: 'error',
        err: (e as Error)?.message || String(e),
        fails,
        nextAt: Date.now() + Math.min(60000, base * 2 ** Math.min(fails, 5)),
      })
    }
  }

  /**
   * 切标签 —— **绝不自动重拉**。
   * 之前把切标签直接接到 loadContent 上, 结果每切一次「弹幕」就重新采 15 秒,
   * 看起来就是「切一下信息全没了」。现在: 有数据直接显示, 没数据才拉,
   * 刷新一律走各标签里的手动按钮。
   */
  function switchTab(rid: string, k: TabKey): void {
    const s = slotsRef.current[rid]
    patch(rid, { tab: k })
    if (!s) return
    // 只在「从没拉过」时自动补一次; 之后一律手动刷新
    if (k === 'rank' && !s.rank && s.room?.owner?.uid) void loadContent(rid, 'rank')
  }

  async function loadContent(rid: string, which?: TabKey): Promise<void> {
    const s = slotsRef.current[rid]
    if (!s) return
    const tab = which || s.tab
    patch(rid, { cState: 'loading', cErr: undefined, tab })
    try {
      if (tab === 'chat') {
        // 后端要真实采 15 秒（多列并发时后端 limiter 还会排队），20s 默认超时必炸。
        // 给 90s：即使 4 列同时点也能等到结果。
        const r = await api.get<ChatResp>('/api/live/chat', {
          room_id: rid,
          seconds: 15,
          with_gifts: true,
          ...(accountId ? { account_id: accountId } : {}),
        }, 90000)
        if (r.error) throw new Error(r.error)
        patch(rid, { chat: r, cState: 'ok' })
      } else if (tab === 'rank') {
        if ((s.rankKind || 'aud') === 'gift') {
          // 本地贡献榜：自有 gift_events 聚合（真实送礼金额/次数）
          const r = await api.get<RankResp>('/api/rank/gifts', {
            room_id: rid,
            minutes: 60,
            limit: 60,
            ...(accountId ? { account_id: accountId } : {}),
          })
          if (r.error) throw new Error(r.error)
          patch(rid, { rank: r, cState: 'ok' })
        } else {
          // 官方在线观众榜：用户真实名次/消费等级；score 恒为哑值(0/1)
          // 由后端 score_is_stub 标记, UI 不再展示假分。
          const anchor = String(s.room?.owner?.uid || '')
          const r = await api.get<RankResp>('/api/live/audience_rank', {
            room_id: rid,
            anchor_id: anchor,
            rank_type: '30',
            ...(accountId ? { account_id: accountId } : {}),
          })
          if (r.error) throw new Error(r.error)
          patch(rid, { rank: r, cState: 'ok' })
        }
      } else {
        // 「统计」不额外打接口 —— 直接用已经采集到的 chat 窗口做派生分析。
        // 这样不会为了看统计再去拉一次 15 秒弹幕。
        patch(rid, { cState: 'ok' })
      }
    } catch (e) {
      patch(rid, { cState: 'error', cErr: (e as Error)?.message || String(e) })
    }
  }

  function stopLive(rid: string): void {
    const ctl = streamsRef.current[rid]
    if (ctl) {
      ctl.abort()
      delete streamsRef.current[rid]
    }
    patch(rid, { live: false })
  }

  async function startLive(rid: string): Promise<void> {
    stopLive(rid)
    const ctl = new AbortController()
    streamsRef.current[rid] = ctl
    // 任务 4: 累计计数 —— liveSince 只在首次开启时记录, 之后 SSE 300s
    // 到期自动重连, 累计值持续累加 (直到列被移除才清零)。
    const s0 = slotsRef.current[rid]
    patch(rid, {
      live: true,
      cErr: undefined,
      tab: 'chat',
      liveSince: s0?.liveSince || Date.now(),
      liveCount: s0?.liveSince ? (s0.liveCount || 0) : 0,
    })
    const token = getConsoleToken()
    const streamOnce = async (): Promise<void> => {
      const res = await fetch(
        `/api/live/chat_stream?room_id=${encodeURIComponent(rid)}&seconds=300` +
          (accountId ? `&account_id=${encodeURIComponent(accountId)}` : ''),
        { headers: token ? { 'X-Console-Token': token } : {}, signal: ctl.signal },
      )
      if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`)
      // 连接成功即清掉上一次的瞬时错误，避免旧 "network error" 一直挂着。
      patch(rid, { cErr: undefined })
      const reader = res.body.getReader()
      const dec = new TextDecoder()
      let buf = ''
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        buf += dec.decode(value, { stream: true })
        const frames = buf.split('\n\n')
        buf = frames.pop() || ''
        const got: ChatMsg[] = []
        let src: 'ws' | 'poll' | undefined
        for (const fr of frames) {
          const line = fr.split('\n').find((l) => l.startsWith('data:'))
          if (!line) continue
          const payload = line.slice(5).trim()
          if (!payload || payload === '{}') continue
          try {
            const j = JSON.parse(payload) as ChatMsg & { source?: string }
            if (!j || j.kind === 'poll' || j.kind === 'type_seen') continue
            if (j.content || j.text || j.gift_name) {
              if (j.source === 'poll') src = 'poll'
              else if (j.source === 'ws') src = src || 'ws'
              got.push(j)
            }
          } catch {
            /* 非 JSON 帧忽略 */
          }
        }
        if (got.length) {
          const now = Date.now()
          for (const m of got) {
            m.t = now
            // 口令触发（人气榜/榜单/人气排行）：命中即拉榜 + 播报，60 s 去抖。
            if (isRankTrigger(m.content || m.text)) maybeCastRank(rid)
            // T2-3.5：既有 SSE 回调转发给鲸鱼娘抽屉（去重在 whaleBridge 内完成）
            const uid =
              m.user_id || (typeof m.user === 'object' && m.user ? m.user.uid : '') || ''
            const nick =
              m.nickname ||
              (typeof m.user === 'object' && m.user ? m.user.nickname : '') ||
              (typeof m.user === 'string' ? m.user : '')
            let giftCount = 0
            let giftDiamond = 0
            for (const g of m.gifts ?? []) {
              const c =
                typeof g.count === 'number' && Number.isFinite(g.count) && g.count > 0 ? g.count : 0
              const d = typeof g.diamond === 'number' && Number.isFinite(g.diamond) ? g.diamond : 0
              giftCount += c
              giftDiamond += d * c
            }
            feedWhaleFrame(rid, {
              msg_id: m.msg_id,
              uid,
              user: nick,
              content: m.content || m.text,
              // ts 只记本地接收时刻（后端帧不含服务端时间），非服务端时间
              ts: now,
              is_gift: Boolean(m.gift_name),
              gift_name: m.gift_name,
              // 上游礼物数量 = `gifts[].count` 求和；缺失/为 0 时不填，由消费端回落 1 并标降级
              ...(giftCount > 0 ? { gift_count: giftCount } : {}),
              diamond: typeof m.diamond === 'number' && Number.isFinite(m.diamond) ? m.diamond : giftDiamond,
            })
          }
          setSlots((prev) => {
            const s = prev[rid]
            if (!s) return prev
            return {
              ...prev, [rid]: {
                ...s,
                msgs: [...s.msgs, ...got].slice(-400),
                liveCount: (s.liveCount || 0) + got.length,
                liveSrc: src || s.liveSrc,
              },
            }
          })
        }
      }
    }
    let fails = 0
    try {
      for (;;) {
        try {
          await streamOnce()
          fails = 0
        } catch (e) {
          if ((e as Error)?.name === 'AbortError') return
          fails += 1
          const msg = (e as Error)?.message || String(e)
          // 单次 reset/refused 多为服务重启或 SSE 到期重连，不立刻吓用户；
          // 连续失败两次才显示“重连中”，成功连接后自动清除。
          if (fails >= 2) {
            patch(rid, { cErr: t('liveStd.k0242', { v0: fails }) })
          }
          // HTTP 4xx (鉴权/参数) 重连也没用; 网络抖动/超时才退避重连
          if (/^HTTP 4/.test(msg)) {
            patch(rid, { cErr: msg })
            return
          }
          if (ctl.signal.aborted) return
          await new Promise((r) => window.setTimeout(r, Math.min(30000, 3000 * fails)))
          if (ctl.signal.aborted || fails >= 10) {
            if (fails >= 10) patch(rid, { cErr: t('liveStd.k0241') })
            return
          }
          continue
        }
        if (ctl.signal.aborted) return
        // SSE 300 秒到期正常结束: 2s 后自动重连, 保持"完全同步"
        await new Promise((r) => window.setTimeout(r, 2000))
        if (ctl.signal.aborted) return
      }
    } finally {
      if (streamsRef.current[rid] === ctl) {
        delete streamsRef.current[rid]
        patch(rid, { live: false })
      }
    }
  }

  useEffect(() => {
    return () => {
      for (const k of Object.keys(streamsRef.current)) streamsRef.current[k].abort()
    }
  }, [])

  function addToPool(rids: string[]): string[] {
    const now = Date.now()
    const addedRids: string[] = []
    setSlots((prev) => {
      const next = { ...prev }
      for (const raw of rids) {
        const rid = parseRoomInput(raw)
        if (!rid || next[rid]) continue
        addedRids.push(rid)
        next[rid] = {
          rid,
          tab: 'chat',
          msgs: [],
          cState: 'idle',
          live: false,
          paused: false,
          state: 'idle',
          liveCount: 0,
          // 首轮 4 秒 + F5 后重新加入时 9 个房间别在同一秒齐发
          nextAt: now + addedRids.length * 4000,
          intervalMs: 12000,
          rankKind: 'aud',
          fails: 0,
        }
      }
      return next
    })
    return addedRids
  }

  /**
   * 加进看板并**默认开实时弹幕**（用户要求「默认追到最新消息」）。
   *
   * ⚠ 实时流必须**逐个错开 3 秒**: 每个 SSE 在后端就是一个 2.6 秒一次的
   * 持续轮询。9 个流同时建立 = 一瞬间 9 个并发请求, 直接触发风控 ——
   * 这就是 F5 刷新后「第一轮 room_info 集体重试中」的原因。
   */
  async function addToPoolLive(rids: string[]): Promise<number> {
    // 分享链接里是 web_rid（10~12 位），先换成真实 room_id 再加槽；
    // 否则 room_info/chat 都会拿 web_rid 当 room_id，显示“未开播”。
    const resolved: string[] = []
    for (const raw of rids) {
      resolved.push(await resolveRoomInput(raw, accountId))
    }
    const added = addToPool(resolved)
    // 稍等一拍再开流: 让 slot 先落进 state, startLive 里 patch 才找得到
    window.setTimeout(() => {
      added.forEach((rid, i) => {
        window.setTimeout(() => void startLive(rid), i * 3000)
      })
    }, 50)
    return added.length
  }

  // 兼容修复前已经加进看板的旧卡片：它们把 web_rid 当成了 room_id。
  // 这里在后台逐个解析并替换成真实 room_id，用户不必手动删掉重加。
  const migratedRids = useRef<Set<string>>(new Set())
  useEffect(() => {
    const olds = Object.keys(slots).filter(
      (rid) => /^\d{6,14}$/.test(rid) && !migratedRids.current.has(rid),
    )
    if (!olds.length) return
    let cancelled = false
    void (async () => {
      for (const old of olds) {
        if (cancelled) return
        migratedRids.current.add(old)
        const next = await resolveRoomInput(old, accountId)
        if (cancelled || !next || next === old) continue
        setSlots((prev) => {
          if (!prev[old] || prev[next]) return prev
          const { [old]: slot, ...rest } = prev
          return { ...rest, [next]: { ...slot, rid: next } }
        })
        stopLive(old)
        window.setTimeout(() => void startLive(next), 200)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [slots, accountId])

  function removeSlot(rid: string): void {
    stopLive(rid)
    setSlots((prev) => {
      const next = { ...prev }
      delete next[rid]
      return next
    })
  }

  /** 切换榜单数据源（官方观众榜 / 本地贡献榜）；切源清掉旧数据防串显 */
  function setRankKind(rid: string, k: RankKind): void {
    patch(rid, { rankKind: k, rank: undefined, cState: 'idle', cErr: undefined })
  }

  async function importFollowing(): Promise<void> {
    setBusy(true)
    try {
      const r = await api.get<{ rooms_slim?: Room[] }>(
        '/api/live/follow_feed',
        accountId ? { account_id: accountId } : undefined,
      )
      const rids = (r.rooms_slim || []).map((x) => String(x.room_id || '')).filter(Boolean)
      const n = rids.length ? await addToPoolLive(rids) : 0
      setTip(rids.length
        ? t('live.board.import_ok', { n })
        : t('live.board.import_none'))
    } catch (e) {
      setTip(t('live.board.import_fail', { err: (e as Error)?.message || String(e) }))
    } finally {
      setBusy(false)
    }
  }

  const n = Object.keys(slots).length
  useEffect(() => {
    if (n === 0 || !pageActive) return
    const timer = window.setInterval(() => {
      if (document.hidden) return
      const now = Date.now()
      const cur = slotsRef.current
      // ① 先清理卡死的 loading: 请求 25 秒不返回就判死。
      //    ⚠ 这步必须做 —— inflight 计数会把卡死的请求永久算作"在飞",
      //    调度器从此不再派发任何请求, 整个看板就停摆了
      //    (表现: 某列永远「加载中」, 其他列也不再刷新)。
      for (const s of Object.values(cur)) {
        if (s.state === 'loading' && s.loadingSince &&
            now - s.loadingSince > 25000) {
          patch(s.rid, {
            state: 'error',
            err: t('liveStd.k0240'),
            fails: (s.fails || 0) + 1,
            loadingSince: undefined,
            nextAt: now + 8000,
          })
        }
      }
      const inflight = Object.values(cur).filter((s) => s.state === 'loading').length
      // ⚠ 一次只放行 1 个。之前是 2 —— 9 个房间时每分钟 45 次 room_info,
      // 再叠加点赞补采和弹幕流, 单账号 QPS(2.0) 直接被打爆,
      // 表现就是「这列异常 -> 恢复 -> 那列又异常」的风控轮播。
      if (inflight >= 1) return
      const due = Object.values(cur)
        .filter((s) => !s.paused && s.state !== 'loading' && s.nextAt <= now)
        .slice(0, 1)
      for (const s of due) void refreshRoom(s.rid)
    }, 1000)
    return () => window.clearInterval(timer)
  }, [n, pageActive])

  const list = useMemo(() => Object.values(slots), [slots])
  const w = Math.max(260, Math.min(560, Number(colWidth) || 340))

  const recMap = useMemo(() => {
    const m: Record<string, RecSession> = {}
    for (const s of rec?.sessions ?? []) {
      if (s.room_id) m[s.room_id] = s
    }
    return m
  }, [rec])

  const refreshRec = async (): Promise<void> => {
    try {
      const r = await api.get<RecStatus>('/api/live/record/status',
        accountId ? { account_id: accountId } : undefined)
      setRec(r)
    } catch {
      /* 忽略 */
    }
  }

  const toggleRecord = async (rid: string, on: boolean): Promise<void> => {
    if (on && isUnderVip2) {
      setShowVipModal(true)
      return
    }
    setRecBusy(true)
    try {
      await api.post(on ? '/api/live/record/start' : '/api/live/record/stop', {
        room_ids: [rid],
        ...(accountId ? { account_id: accountId } : {}),
      })
      await refreshRec()
    } finally {
      setRecBusy(false)
    }
  }

  const recordAll = async (on: boolean): Promise<void> => {
    if (on && isUnderVip2) {
      setShowVipModal(true)
      return
    }
    const ids = list.map((s) => s.rid)
    if (!ids.length) return
    setRecBusy(true)
    try {
      await api.post(on ? '/api/live/record/start' : '/api/live/record/stop', {
        room_ids: ids,
        ...(accountId ? { account_id: accountId } : {}),
      })
      await refreshRec()
    } finally {
      setRecBusy(false)
    }
  }


  const liveRoomCount = useMemo(
    () => list.filter((s) => s.live || s.room?.status === 2).length,
    [list],
  )
  const anyRecording = useMemo(
    () => Boolean((rec?.running ?? 0) > 0 || list.some((s) => Boolean(recMap[s.rid]))),
    [rec?.running, list, recMap],
  )
  const autoGuideStep: LiveGuideStep = !accountId
    ? 'account'
    : list.length === 0
      ? 'rooms'
      : liveRoomCount === 0 && !showPush
        ? 'stream'
        : 'interact'
  const activeGuideStep = guideStep ?? autoGuideStep

  const liveGuideSteps = useMemo<WizardStepDef<LiveGuideStep>[]>(
    () => [
      {
        id: 'account',
        title: t('liveStd.k0239'),
        desc: t('liveStd.k0238'),
        done: Boolean(accountId),
        badge: accountId ? t('liveStd.k0237') : t('liveStd.k0236'),
      },
      {
        id: 'rooms',
        title: t('liveStd.k0235'),
        desc: t('liveStd.k0234'),
        done: list.length > 0,
        unlocked: Boolean(accountId) || list.length > 0,
        lockReason: t('liveStd.k0233'),
        badge: list.length > 0 ? t('liveStd.k0232', { v0: list.length }) : t('liveStd.k0231'),
      },
      {
        id: 'stream',
        title: t('liveStd.k0230'),
        desc: t('liveStd.k0229'),
        done: liveRoomCount > 0 || showPush,
        unlocked: list.length > 0 || showPush,
        lockReason: t('liveStd.k0228'),
        badge: showPush
          ? t('liveStd.k0227')
          : liveRoomCount > 0
            ? t('liveStd.k0226', { v0: liveRoomCount })
            : t('liveStd.k0225'),
      },
      {
        id: 'interact',
        title: t('liveStd.k0224'),
        desc: t('liveStd.k0223'),
        done: anyRecording || Boolean(insightsRid),
        unlocked: list.length > 0 || liveRoomCount > 0 || showPush,
        lockReason: t('liveStd.k0222'),
        badge: anyRecording
          ? t('liveStd.k0221', { v0: rec?.running ?? 1 })
          : insightsRid
            ? t('liveStd.k0220')
            : list.length > 0
              ? t('liveStd.k0219')
              : t('liveStd.k0218'),
      },
    ],
    [accountId, list.length, liveRoomCount, showPush, anyRecording, insightsRid, rec?.running, getLang()],
  )

  const handleGuideStep = (id: LiveGuideStep): void => {
    setGuideStep(id)
    if (id === 'account') {
      accountBarRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
      const ctrl = accountBarRef.current?.querySelector('button, select, input') as HTMLElement | null
      ctrl?.focus()
    } else if (id === 'rooms') {
      setSec('board')
      window.requestAnimationFrame(() => {
        addBoxRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
        addBoxRef.current?.querySelector('textarea')?.focus()
      })
    } else if (id === 'stream') {
      setSec('board')
      const idleRooms = list.filter((s) => !s.live)
      if (idleRooms.length > 0 && !showPush) {
        for (const s of idleRooms) {
          void startLive(s.rid)
          void refreshRoom(s.rid)
        }
        setTip(t('liveStd.k0217', { v0: idleRooms.length }))
      } else {
        setShowPush((v) => !v)
      }
    } else if (id === 'interact') {
      setSec('board')
      window.requestAnimationFrame(() => {
        boardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      })
    }
  }

  return (
    <div
      className="shell live-shell"
      style={{
        // 看板区自适应视口高度；下方「直播数据」面板固定在底部
        height: 'auto',
        minHeight: 0,
      }}
    >
      <div ref={accountBarRef} className="hstack" style={{ gap: 8 }}>
        <span className="muted" style={{ fontSize: 12.5 }}>
          {t('live.account')}：{accountId ? t('liveStd.k0216') : t('liveStd.k0215')}
        </span>
        {!accountId && (
          <Button size="sm" kind="ghost" onClick={() => navigate('/user/accounts')}>
            {t('liveStd.k0214')}
          </Button>
        )}
        <span style={{ flex: '1 1 auto' }} />
        <HelpTipPopover
          size="sm"
          label={t('liveStd.k0213')}
          title={t('liveStd.k0212')}
          items={[
            t('liveStd.k0211'),
            t('liveStd.k0210'),
          ]}
        />
        {showDetails && <EnginePill />}
      </div>
      {isVip0 && (
        <div style={{
          background: 'linear-gradient(90deg, rgba(239, 68, 68, 0.08), rgba(245, 158, 11, 0.08))',
          border: '1px solid rgba(239, 68, 68, 0.25)',
          borderRadius: 8,
          padding: '10px 16px',
          marginBottom: 10,
          marginTop: 6,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 16 }}>🔒</span>
            <span style={{ fontSize: 13, color: '#dc2626', fontWeight: 600 }}>
              {t('liveStd.k0209')}
            </span>
          </div>
          <button
            onClick={() => setShowVipModal(true)}
            style={{
              padding: '4px 14px',
              fontSize: 12,
              fontWeight: 600,
              background: '#dc2626',
              color: '#fff',
              border: 'none',
              borderRadius: 4,
              cursor: 'pointer',
            }}
          >
            {t('liveStd.k0208')}
          </button>
        </div>
      )}
      {/* 页面内子分类导航（纯布局分区，不影响轮询/调度逻辑） */}
      <div className="subnav" role="tablist" style={{ marginBottom: 6 }}>
        {(
          [
            ['board', t('live.tab.board')],
            ['hist', t('live.tab.hist')],
          ] as const
        ).map(([k, label]) => (
          <button
            key={k}
            role="tab"
            aria-selected={sec === k}
            className={sec === k ? 'on' : ''}
            onClick={() => setSec(k)}
          >
            {label}
            {k === 'hist' && hist.length ? <span className="subnav-n">{hist.length}</span> : null}
          </button>
        ))}
      </div>

      {/* 紧凑 4 步实时运维引导条 */}
      <StepWizardBar
        compact
        title={showDetails ? t('liveStd.k0207') : t('liveStd.k0206')}
        steps={liveGuideSteps}
        activeId={activeGuideStep}
        onChange={handleGuideStep}
      />

      {/* 顶部一条工具栏 */}
      <div className="live-toolbar" style={{ alignItems: 'center' }}>
        {sec === 'board' && (
        <>
        <div ref={addBoxRef} style={{ flex: '1 1 300px', minWidth: 220 }}>
          <Field label={t('live.board.label', { n: list.length })}>
            <Textarea
              value={batchInput}
              onChange={setBatchInput}
              rows={2}
              placeholder={t('live.board.placeholder')}
              style={{ minHeight: 52 }}
            />
          </Field>
        </div>
        <Button
          size="sm"
          kind="primary"
          onClick={() => {
            const rs = batchInput
              .split(/[\s,，;；]+/)
              .map((s) => s.trim())
              .filter(Boolean)
            if (!rs.length) return
            setBatchInput('')
            setTip(t('live.board.resolving'))
            void addToPoolLive(rs).then((addedN) => {
              setTip(addedN ? t('live.board.added', { n: addedN }) : t('live.board.already'))
            })
          }}
        >
          {t('live.board.add')}
        </Button>
        <Button size="sm" kind="ghost" busy={busy} onClick={() => void importFollowing()}>
          {t('live.board.import')}
        </Button>
        {showDetails && (
          <label
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
              fontSize: 12,
              color: 'var(--fg2)',
              whiteSpace: 'nowrap',
            }}
          >
            <span>{t('live.board.colwidth')}</span>
            <Input
              value={colWidth}
              onChange={setColWidth}
              placeholder="340"
              style={{ width: 72, height: 30, padding: '2px 8px' }}
            />
          </label>
        )}
        <Button size="sm" kind="ghost" onClick={() => setShowHist(true)}>
          {t('live.board.history')}{hist.length ? ` (${hist.length})` : ''}
        </Button>
        <Button size="sm" kind="ghost" onClick={() => setShowPush(true)}>
          {t('live.push.open')}
        </Button>
        {list.length ? (
          <Button
            size="sm"
            kind="ghost"
            onClick={() => {
              for (const s of list) stopLive(s.rid)
              setSlots({})
            }}
          >
            {t('live.board.clear')}
          </Button>
        ) : null}
        <Button
          size="sm"
          kind="ghost"
          onClick={() => setPlayers(Object.fromEntries(list.map((s) => [s.rid, true])))} 
          disabled={!list.length}
        >
          {t('liveStd.k0205')}
        </Button>
        <Button size="sm" kind="ghost" onClick={() => setPlayers({})} disabled={!list.length}>
          {t('liveStd.k0204')}
        </Button>
        {!isUnderVip2 && (
          <>
            <Button size="sm" kind="ghost" busy={recBusy} onClick={() => void recordAll(true)} disabled={!list.length}>
              {t('liveStd.k0203')}
            </Button>
            <Button size="sm" kind="ghost" busy={recBusy} onClick={() => void recordAll(false)} disabled={!list.length}>
              {t('liveStd.k0202')}
            </Button>

            {showDetails && (
              <span className="muted" style={{ fontSize: 11.5 }}>
                {t('liveStd.k0016')} {rec?.running ?? 0}/{rec?.max_concurrent ?? '—'} {t('liveStd.k0201')} {rec?.disk_free_gb ?? '—'}GB
                {rec && rec.ffmpeg_ok === false ? t('liveStd.k0200') : ''}
              </span>
            )}
            <Button size="sm" kind="ghost" onClick={() => navigate('/recordings')}>
              {t('nav.recordings')}
            </Button>
          </>
        )}
        </>
        )}
      </div>

      {tip ? (
        <div className="muted hint" style={{ flex: '0 0 auto', padding: '4px 0' }}>
          {tip}
        </div>
      ) : null}

      {sec === 'hist' ? (
        <div className="live-history">
          <div className="live-toolbar">
            <Button kind="ghost" onClick={() => setShowHist(true)}>
              {t('live.hist.open')}{hist.length ? ` (${hist.length})` : ''}
            </Button>
          </div>
          <Empty
            label={t('live.hist.empty_label')}
            hint={t('live.hist.empty_hint')}
          />
        </div>
      ) : null}

      {/* 列区：横向滚动，高度按列数自适应，不再强制占满整屏 */}
      {sec === 'board' && (
      <div ref={boardRef} className="live-board">
        {list.length === 0 ? (
          <div style={{ margin: 'auto', textAlign: 'center' }}>
            <Empty
              label={t('live.board.empty_label')}
              hint={t('live.board.empty_hint')}
            />
          </div>
        ) : (
          list.map((s) => (
            <Column
              key={s.rid}
              slot={s}
              width={w}
              accountId={accountId}
              onRefresh={() => void refreshRoom(s.rid)}
              onLoad={(t) => void loadContent(s.rid, t)}
              onStart={() => void startLive(s.rid)}
              onStop={() => stopLive(s.rid)}
              onPause={() => patch(s.rid, { paused: !s.paused })}
              onRemove={() => removeSlot(s.rid)}
              onTab={(t) => switchTab(s.rid, t)}
              onRankKind={(k) => setRankKind(s.rid, k)}
              onInsights={() => setInsightsRid(s.rid)}
              playerOpen={!!players[s.rid]}
              onTogglePlayer={() => setPlayers((prev) => ({ ...prev, [s.rid]: !prev[s.rid] }))}
              rec={recMap[s.rid]}
              recBusy={recBusy}
              onToggleRecord={() => void toggleRecord(s.rid, !recMap[s.rid])}
              forceMuted={whaleAudio !== 'douyin_stream'}
            />
          ))
        )}
      </div>
      )}

      {/* 鲸鱼娘抽屉：fixed 右挂，不进 list.map、不参与 .live-board flex，列宽零变化；折叠耳贴下移至右下角防遮挡顶部工具栏 */}
      <style>{`
        .live-whale-anchor > button[type="button"] {
          top: auto !important;
          bottom: 24px !important;
          transform: none !important;
        }
      `}</style>
      <div className="live-whale-anchor" style={{ display: 'contents' }}>
        <WhaleDrawer
          roomId={list[0]?.rid ?? ''}
          value={whaleAudio}
          onAudioPrimaryChange={setWhaleAudio}
        />
      </div>

      {/* 每列独立的「直播数据」面板（小黄车 / 私信用户 / 事件覆盖） */}
      {showPush ? <LivePushPanel open onClose={() => setShowPush(false)} /> : null}

      {insightsRid ? (
        <Modal
          open
          title={`${t('live.modal.data')} · ${insightsRid}`}
          onClose={() => setInsightsRid('')}
          width={860}
        >
          <LiveInsights
            roomId={insightsRid}
            anchorId={list.find((x) => x.rid === insightsRid)?.room?.owner?.uid}
            adminIds={list.find((x) => x.rid === insightsRid)?.room?.admins}
          />
        </Modal>
      ) : null}

      {/* ---------------- 历史监控记录 ---------------- */}
      <Modal
        open={showHist}
        title={t('live.hist.title', { n: hist.length })}
        onClose={() => setShowHist(false)}
        width={620}
        footer={
          <>
            <Button
              kind="ghost"
              onClick={() => {
                setHist([])
                writeHist([])
              }}
            >
              {t('live.hist.clear')}
            </Button>
            <Button
              kind="primary"
              onClick={() => {
                void addToPoolLive(hist.map((h) => h.rid)).then((n) => {
                  setTip(n ? t('live.hist.restore_tip', { n }) : t('live.hist.restore_all_done'))
                })
                setShowHist(false)
              }}
            >
              {t('live.hist.restore_all')}
            </Button>
          </>
        }
      >
        {hist.length === 0 ? (
          <Empty label={t('live.hist.empty')} hint={t('live.hist.empty_hint2')} />
        ) : (
          <div style={{ maxHeight: 460, overflowY: 'auto' }}>
            {hist.map((h) => (
              <div
                key={h.rid}
                style={{
                  display: 'flex',
                  gap: 8,
                  alignItems: 'center',
                  padding: '6px 0',
                  borderBottom: '1px solid var(--line)',
                }}
              >
                <div style={{ flex: '1 1 auto', minWidth: 0 }}>
                  <div
                    style={{
                      fontSize: 12.5,
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                    }}
                    title={h.title || h.rid}
                  >
                    {h.title || t('live.hist.untitled')}
                  </div>
                  <div className="muted" style={{ fontSize: 11 }}>
                    {h.anchor ? `${h.anchor} · ` : ''}
                    {h.rid}
                  </div>
                </div>
                <span className="muted" style={{ fontSize: 10.5, whiteSpace: 'nowrap' }}>
                  {new Date(h.ts).toLocaleString(getLocaleTag(), {
                    month: '2-digit',
                    day: '2-digit',
                    hour: '2-digit',
                    minute: '2-digit',
                  })}
                </span>
                <Button
                  size="sm"
                  kind="ghost"
                  onClick={() => {
                    void addToPoolLive([h.rid]).then((n) => {
                      if (n) setTip(t('live.hist.added_one', { name: h.title || h.rid }))
                    })
                  }}
                >
                  {t('live.hist.add_back')}
                </Button>
              </div>
            ))}
          </div>
        )}
      </Modal>

      <VIPCompareModal
        isOpen={showVipModal}
        currentTier={user?.vip_level ?? 0}
        onClose={() => setShowVipModal(false)}
      />
    </div>
  )
}

// ======================================================================== 列
function Column(props: {
  slot: Slot
  width: number
  accountId: string
  onRefresh: () => void
  onLoad: (t: TabKey) => void
  onTab: (t: TabKey) => void
  onRankKind: (k: RankKind) => void
  onStart: () => void
  onStop: () => void
  onPause: () => void
  onRemove: () => void
  /** 打开这一列自己的「直播数据」面板（小黄车/私信/事件） */
  onInsights: () => void
  /** 播放器开关 / 录像状态（页面级统一管理） */
  playerOpen: boolean
  onTogglePlayer: () => void
  rec?: RecSession
  recBusy: boolean
  onToggleRecord: () => void
  /** 主音源非抖音拉流时强制静音（只读，不可被点击解除） */
  forceMuted: boolean
}) {
  useLang()
  const { slot: s, width } = props
  const pageActive = usePageActive()
  const rm = s.room || {}
  const live = rm.status === 2
  const navigate = useNavigate()
  // 人气榜联动：用当前房间查一次排名/在线人数，30 秒刷新（隐藏或非当前页面时暂停）。
  const [rankInfo, setRankInfo] = useState<{ rank?: number; user_count?: number } | null>(null)
  useEffect(() => {
    if (!live) {
      setRankInfo(null)
      return
    }
    if (!pageActive) return
    let alive = true
    const load = async (): Promise<void> => {
      if (document.hidden) return
      try {
        const r = await api.get<{ ok?: boolean; rank?: number; user_count?: number }>(
          '/api/live_rank/room', { room_id: s.rid })
        if (alive) setRankInfo(r?.ok ? r : null)
      } catch {
        if (alive) setRankInfo(null)
      }
    }
    void load()
    const timer = window.setInterval(() => {
      if (!document.hidden) void load()
    }, 30000)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [s.rid, live, pageActive])
  // 失败时 room 仍保留上一次的数据 —— 「异常」不该把已有信息抹掉。
  // 但如果最后一次 room_info 明确说 status≠2（4=已下播/未开播），
  // 就不该吓唬用户「重试中」—— 如实显示「未开播」。
  const offlineKnown =
    s.state === 'error' && rm.status !== undefined && rm.status !== 2
  const tone =
    offlineKnown ? 'neutral'
      : s.state === 'error' ? 'warn'
        : s.state === 'loading' && !s.room ? 'neutral' : live ? 'ok' : 'warn'

  const btnSm: React.CSSProperties = {
    border: '1px solid var(--line)',
    background: 'transparent',
    color: 'var(--fg2)',
    borderRadius: 5,
    padding: '2px 6px',
    fontSize: 11.5,
    cursor: 'pointer',
  }

  return (
    <div
      className="live-col"
      style={{
        width,
        flex: `0 0 ${width}px`,
        display: 'flex',
        flexDirection: 'column',
        minHeight: 0,
        border: '1px solid var(--line)',
        borderRadius: 8,
        background: 'var(--bg2)',
        overflow: 'hidden',
      }}
    >
      {/* 列头 */}
      <div style={{ flex: '0 0 auto', padding: '8px 10px', borderBottom: '1px solid var(--line)' }}>
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 4 }}>
          <Badge tone={tone}>
            {offlineKnown
              ? t('live.col.offline')
              : s.state === 'error'
                ? s.fails
                  ? t('live.col.retrying', { n: s.fails })
                  : t('live.col.retrying0')
                : s.state === 'loading' && !s.room
                  ? t('live.col.loading')
                  : live
                    ? t('live.col.live')
                    : t('live.col.not_live')}
          </Badge>
          <span style={{ flex: '1 1 auto', minWidth: 0, fontSize: 11, opacity: 0.65 }}>
            <Mono>{s.rid}</Mono>
          </span>
          {live ? (
            <button
              title={rankInfo?.rank
                ? t('liveStd.k0199', { v0: rankInfo.rank, v1: rankInfo.user_count ?? '—' })
                : t('liveStd.k0198')}
              onClick={() => navigate(`/live-rank?room_id=${encodeURIComponent(s.rid)}`)}
              style={btnSm}
            >
              {t('liveStd.k0197')}{rankInfo?.rank ? `#${rankInfo.rank}` : t('liveStd.k0196')}
            </button>
          ) : null}
          <button title={t('live.col.data_title')} onClick={props.onInsights} style={btnSm}>
            {t('live.col.data')}
          </button>
          <button
            title={props.playerOpen ? t('liveStd.k0195') : t('liveStd.k0194')}
            onClick={props.onTogglePlayer}
            style={{
              ...btnSm,
              background: props.playerOpen ? 'var(--accent)' : 'transparent',
              color: props.playerOpen ? '#fff' : 'var(--fg2)',
            }}
          >
            ▶
          </button>
          <button
            title={props.rec ? t('liveStd.k0019') : t('liveStd.k0018')}
            onClick={props.onToggleRecord}
            disabled={props.recBusy}
            style={{
              ...btnSm,
              background: props.rec ? 'var(--bad, #c33)' : 'transparent',
              color: props.rec ? '#fff' : 'var(--fg2)',
            }}
          >
            {props.rec ? t('liveStd.k0193') : t('liveStd.k0192')}
          </button>
          <button title={t('live.col.close')} onClick={props.onRemove} style={{ ...btnSm, border: 'none', padding: '0 2px', fontSize: 14 }}>
            ✕
          </button>
        </div>
        <div
          style={{
            fontSize: 13,
            fontWeight: 600,
            lineHeight: 1.35,
            display: '-webkit-box',
            WebkitLineClamp: 2,
            WebkitBoxOrient: 'vertical',
            overflow: 'hidden',
          }}
          title={rm.title || ''}
        >
          {rm.title || (s.state === 'error' ? '…' : '…')}
        </div>
        <div className="muted" style={{ fontSize: 11.5, marginTop: 2 }}>
          {rm.owner?.nickname || '—'}
          {rm.owner?.uid ? <span style={{ opacity: 0.6 }}> · {String(rm.owner.uid)}</span> : null}
        </div>
      </div>

      {/* 真视频播放器 (FLV/HLS, 可多列同时播放; 默认静音, 点右下角开声音) */}
      {props.playerOpen ? (
        <div style={{ flex: '0 0 auto', padding: '6px 8px', borderBottom: '1px solid var(--line)' }}>
          <LivePlayer
            roomId={s.rid}
            accountId={props.accountId}
            maxHeight={220}
            forceMuted={props.forceMuted}
          />
        </div>
      ) : null}

      {/* 紧凑指标 */}
      <div
        style={{
          flex: '0 0 auto',
          display: 'grid',
          gridTemplateColumns: 'repeat(3, minmax(0, 1fr))',
          gap: 1,
          background: 'var(--line)',
          borderBottom: '1px solid var(--line)',
        }}
      >
        {[
          { k: t('live.m.online'), v: fmt(rm.user_count) },
          // ⚠ room_info 的 like_count 服务端恒为 0（实测 1.2 万在线的房间也是 0）,
          // 显示 "0" 会让人以为没人点赞。没有真实值就显示 "—" 更诚实。
          { k: t('live.m.likes'), v: rm.like_count ? fmt(rm.like_count) : '—' },
          // 福袋(luckymoney_num) 语义是"当前进行中的福袋数", 只会是 0 或 1,
          // 放在这里没有信息量 —— 换成监控以来累计弹幕(任务4);
          // 没开实时时退回 15s 采样条数。
          {
            k: s.liveSince ? t('live.m.danmaku_cum') : t('live.m.danmaku'),
            v: s.liveSince
              ? fmt(s.liveCount || 0)
              : (s.danmakuN !== undefined ? fmt(s.danmakuN) : '—'),
          },
        ].map((x) => (
          <div key={x.k} style={{ background: 'var(--bg2)', padding: '5px 6px', textAlign: 'center' }}>
            <div style={{ fontSize: 10.5, opacity: 0.6 }}>{x.k}</div>
            <div style={{ fontSize: 13, fontWeight: 600 }}>{x.v}</div>
          </div>
        ))}
      </div>

      {/* 列操作 */}
      <div
        style={{
          flex: '0 0 auto',
          display: 'flex',
          gap: 4,
          alignItems: 'center',
          padding: '6px 8px',
          borderBottom: '1px solid var(--line)',
          flexWrap: 'wrap',
        }}
      >
        {(
          [
            ['chat', t('live.tabb.chat')],
            ['rank', t('live.tabb.rank')],
            ['stat', t('live.tabb.stat')],
            ['auto', t('live.tabb.auto')],
          ] as [TabKey, string][]
        ).map(([k, label]) => (
          <button
            key={k}
            onClick={() => props.onTab(k)}
            style={{
              ...btnSm,
              background: s.tab === k ? 'var(--accent)' : 'transparent',
              color: s.tab === k ? '#fff' : 'var(--fg2)',
            }}
          >
            {label}
          </button>
        ))}
        <span style={{ flex: '1 1 auto' }} />
        <button title={t('live.col.refresh')} onClick={props.onRefresh} style={btnSm}>
          ⟳
        </button>
        <button
          title={s.paused ? t('live.col.resume') : t('live.col.pause')}
          onClick={props.onPause}
          style={{
            ...btnSm,
            background: s.paused ? 'var(--warn, #a60)' : 'transparent',
            color: s.paused ? '#fff' : 'var(--fg2)',
          }}
        >
          {s.paused ? '▶' : '⏸'}
        </button>
      </div>

      {/* 内容区：纵向滚动。高度钉死在视口内（外层 .live-board 已限高），
          弹幕多了只在这里滚，页面本身不再无限变高。 */}
      <ColumnChat
        slot={s}
        tab={s.tab}
        accountId={props.accountId}
        onLoad={props.onLoad}
        onRankKind={props.onRankKind}
        onStart={props.onStart}
        onStop={props.onStop}
      />
    </div>
  )
}

/** 列内容区（弹幕/榜单/统计）+ 弹幕自动滚到最新。 */
function ColumnChat(props: {
  slot: Slot
  tab: TabKey
  accountId: string
  onLoad: (t: TabKey) => void
  onRankKind: (k: RankKind) => void
  onStart: () => void
  onStop: () => void
}) {
  useLang()
  const s = props.slot
  const listRef = useRef<HTMLDivElement | null>(null)
  const stickRef = useRef(true)
  // 任务 16/17: 福袋卡与缩略窗开关 (每列独立)
  const [lotOpen, setLotOpen] = useState(false)
  const [thumbOpen, setThumbOpen] = useState(false)
  const [toolsOpen, setToolsOpen] = useState(false)
  // R7: 被点中昵称的用户 -> 快捷私信面板；R7 房间身份徽标
  const [peer, setPeer] = useState<{ uid: string; name: string } | null>(null)
  const { roleOf } = useModerators(s.rid, props.accountId)
  // R5: 统计 tab 打开时自动刷新落库贡献榜 (hook 内 25s 轮询)
  const gifts = useGifts(s.rid, s.tab === 'stat')

  const msgCount =
    s.msgs.length + (s.chat?.messages || []).length

  // 新弹幕到达时自动滚到底；用户往上翻就停止跟随，滚回底部恢复跟随。
  useEffect(() => {
    const el = listRef.current
    if (!el || !stickRef.current) return
    el.scrollTop = el.scrollHeight
  }, [msgCount, s.tab])

  const onScroll = () => {
    const el = listRef.current
    if (!el) return
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40
  }

  return (
    <div
      style={{ flex: '1 1 auto', minHeight: 0, overflow: 'hidden', display: 'flex', flexDirection: 'column', padding: '6px 8px', position: 'relative' }}
    >
      {s.tab === 'chat' ? (
        <>
            <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 6, flexWrap: 'wrap' }}>
              <Button size="sm" kind={s.live ? 'ghost' : 'primary'} onClick={s.live ? props.onStop : props.onStart}>
                {s.live ? t('live.col.stop_live') : t('live.col.live_btn')}
              </Button>
              <LotteryButton open={lotOpen} onToggle={() => setLotOpen(!lotOpen)} />
              <ThumbButton open={thumbOpen} onToggle={() => setThumbOpen(!thumbOpen)} />
              <ToolsButton open={toolsOpen} onToggle={() => setToolsOpen(!toolsOpen)} />
              {toolsOpen ? <RoomTools rid={s.rid} onClose={() => setToolsOpen(false)} /> : null}
              {lotOpen ? <LotteryCard rid={s.rid} onClose={() => setLotOpen(false)} /> : null}
              {s.chat?.total !== undefined ? (
                <span className="muted" style={{ fontSize: 11 }}>
                  {t('live.col.total', {
                    items: fmt(s.chat.total),
                    people: fmt(s.chat.unique_speakers),
                  })}
                </span>
              ) : null}
              {s.liveSince ? (
                <span className="muted" style={{ fontSize: 11 }}>
                  {t('live.col.cum', { n: fmt(s.liveCount || 0) })}
                </span>
              ) : null}
              {s.live ? (
                s.liveSrc === 'poll' ? (
                  <Badge tone="warn">{t('live.src.poll')}</Badge>
                ) : (
                  <Badge tone="ok">{t('live.src.ws')}</Badge>
                )
              ) : null}
            </div>

            {s.cErr ? (
              <div style={{ fontSize: 11.5, color: 'var(--bad, #c33)', marginBottom: 4 }}>
                {s.cErr.slice(0, 140)}
              </div>
            ) : null}

            {/* 弹幕列表：唯一滚动容器；新消息自动滚到底，上翻停止跟随 */}
            <div
              ref={listRef}
              onScroll={onScroll}
              style={{
                flex: '1 1 auto',
                minHeight: 0,
                overflowY: 'auto',
                fontSize: 12.5,
                lineHeight: 1.65,
                scrollbarWidth: 'thin',
              }}
            >
              {s.msgs.length === 0 && !(s.chat?.messages || []).length ? (
                <div className="muted hint" style={{ fontSize: 11.5 }}>
                  {t('live.col.no_msg')}
                </div>
              ) : null}
              {s.msgs.map((m, i) => (
                <div key={'l' + i} style={{ marginBottom: 2 }}>
                  {m.t ? (
                    <span style={{ opacity: 0.4, fontSize: 10, marginRight: 4 }}>
                      {new Date(m.t).toLocaleTimeString(getLocaleTag(), { hour12: false })}
                    </span>
                  ) : null}
                  {(() => {
                    const uid = chatUid(m)
                    return uid ? (
                      <button
                        style={{ background: 'none', border: 'none', padding: 0, font: 'inherit', cursor: 'pointer' }}
                        title={t('live.peer.open_hint')}
                        onClick={() => setPeer({ uid, name: msgUser(m) })}
                      >
                        <span style={{ color: 'var(--accent, #6af)' }}>{msgUser(m)}</span>
                      </button>
                    ) : (
                      <span style={{ color: 'var(--accent, #6af)' }}>{msgUser(m)}</span>
                    )
                  })()}
                  {(() => {
                    const role = roleOf[String(chatUid(m))]
                    return role ? (
                      <Badge tone={role === 'anchor' ? 'warn' : 'info'}>
                        {role === 'anchor' ? t('live.badge.anchor') : t('live.badge.mod')}
                      </Badge>
                    ) : null
                  })()}
                  <span style={{ opacity: 0.5 }}>: </span>
                  {m.gift_name ? (
                    <span style={{ color: 'var(--warn, #d90)' }}>
                      🎁 {m.gift_name}
                      {m.diamond ? ` (${m.diamond})` : ''}
                    </span>
                  ) : (
                    <span>{m.content || m.text || ''}</span>
                  )}
                </div>
              ))}
              {(s.chat?.messages || []).map((m, i) => (
                <div key={'b' + i} style={{ marginBottom: 2 }}>
                  {(() => {
                    const uid = chatUid(m)
                    return uid ? (
                      <button
                        style={{ background: 'none', border: 'none', padding: 0, font: 'inherit', cursor: 'pointer' }}
                        title={t('live.peer.open_hint')}
                        onClick={() => setPeer({ uid, name: msgUser(m) })}
                      >
                        <span style={{ color: 'var(--accent, #6af)' }}>{msgUser(m)}</span>
                      </button>
                    ) : (
                      <span style={{ color: 'var(--accent, #6af)' }}>{msgUser(m)}</span>
                    )
                  })()}
                  {(() => {
                    const role = roleOf[String(chatUid(m))]
                    return role ? (
                      <Badge tone={role === 'anchor' ? 'warn' : 'info'}>
                        {role === 'anchor' ? t('live.badge.anchor') : t('live.badge.mod')}
                      </Badge>
                    ) : null
                  })()}
                  <span style={{ opacity: 0.5 }}>: </span>
                  {m.gift_name ? (
                    <span style={{ color: 'var(--warn, #d90)' }}>🎁 {m.gift_name}</span>
                  ) : (
                    <span>{m.content || m.text || ''}</span>
                  )}
                </div>
              ))}
            </div>
          </>
        ) : null}

        {s.tab === 'rank' ? (
          <>
            <div style={{ flex: '1 1 auto', minHeight: 0, overflowY: 'auto' }}>
            {/* 榜单数据源切换：官方在线观众榜 / 本地贡献榜 */}
            <div style={{ display: 'flex', gap: 4, marginBottom: 4 }}>
              {([['aud', t('live.rank.kind_aud')], ['gift', t('live.rank.kind_gift')]] as [RankKind, string][]).map(([k, label]) => (
                <button
                  key={k}
                  onClick={() => props.onRankKind(k)}
                  style={{
                    border: '1px solid var(--line)',
                    borderRadius: 5,
                    background: (s.rankKind || 'aud') === k ? 'var(--accent)' : 'transparent',
                    color: (s.rankKind || 'aud') === k ? '#fff' : 'var(--fg2)',
                    padding: '2px 6px',
                    fontSize: 11,
                    cursor: 'pointer',
                  }}
                >
                  {label}
                </button>
              ))}
            </div>
            <Button
              size="sm"
              kind="ghost"
              busy={s.cState === 'loading'}
              onClick={() => props.onLoad('rank')}
            >
              {t('live.rank.fetch')}
            </Button>
            {(s.rankKind || 'aud') === 'gift' ? null : !s.room?.owner?.uid ? (
              <div className="muted hint" style={{ fontSize: 11.5, marginTop: 6 }}>
                {t('live.rank.need_uid')}
              </div>
            ) : null}
            {(s.rankKind || 'aud') === 'aud' ? (
              <>
                {s.rank?.masked ? (
                  <div className="muted hint" style={{ fontSize: 11, marginTop: 4 }}>
                    {t('live.rank.masked_note', { n: s.rank.masked_count || 0 })}
                  </div>
                ) : null}
                {s.rank?.score_is_stub ? (
                  <div className="muted hint" style={{ fontSize: 11, marginTop: 2 }}>
                    {t('live.rank.stub_note')}
                  </div>
                ) : null}
              </>
            ) : null}
            {(s.rank?.users?.length) ? (
              <div style={{ marginTop: 6, fontSize: 12 }}>
                {s.rank.users.slice(0, 60).map((u, i) => (
                  <div key={i} style={{ display: 'flex', gap: 6, padding: '2px 0', alignItems: 'center' }}>
                    <span style={{ width: 20, opacity: 0.6, fontSize: 11 }}>{u.rank ?? i + 1}</span>
                    <span
                      style={{
                        flex: '1 1 auto',
                        minWidth: 0,
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {u.nickname || u.user_id || u.uid || '—'}
                    </span>
                    {(s.rankKind || 'aud') === 'gift' ? (
                      <>
                        <span style={{ opacity: 0.7, fontSize: 11 }}>
                          {t('live.rank.gifts_n', { n: u.gifts ?? 0 })}
                        </span>
                        <span style={{ fontSize: 11, color: 'var(--warn, #d90)' }}>
                          {t('live.rank.diamond', { n: fmt(u.diamond_total ?? 0) })}
                        </span>
                      </>
                    ) : (
                      <>
                        {u.pay_level ? (
                          <Badge tone="neutral">{t('live.rank.level', { lv: u.pay_level })}</Badge>
                        ) : null}
                        {u.fans_level ? (
                          <Badge tone="ok">{t('live.rank.fans', { lv: u.fans_level })}</Badge>
                        ) : null}
                        {u.is_following ? (
                          <span className="muted" style={{ fontSize: 10.5 }}>{t('live.rank.following')}</span>
                        ) : null}
                      </>
                    )}
                  </div>
                ))}
              </div>
            ) : s.cState === 'loading' ? (
              <div className="muted hint" style={{ fontSize: 11.5, marginTop: 6 }}>
                {t('live.rank.loading')}
              </div>
            ) : s.rank ? (
              <div className="muted hint" style={{ fontSize: 11.5, marginTop: 6 }}>
                {(s.rankKind || 'aud') === 'gift'
                  ? t('live.rank.empty_gift')
                  : t('live.rank.empty')}
              </div>
            ) : null}
            </div>
          </>
        ) : null}

        {s.tab === 'stat' ? (
          <>
            <div style={{ flex: '1 1 auto', minHeight: 0, overflowY: 'auto' }}>
            <div className="muted hint" style={{ fontSize: 11.5, marginBottom: 6 }}>
              {t('live.stat.from')}
            </div>
            {s.liveSince ? (
              <>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 6, marginBottom: 8 }}>
                  {(() => {
                    const mins = Math.max(1, Math.round((Date.now() - s.liveSince!) / 60000))
                    const cnt = s.liveCount || 0
                    return [
                      { k: t('live.stat.cum'), v: fmt(cnt) },
                      { k: t('live.stat.cum_min'), v: fmt(mins) },
                      { k: t('live.stat.rate'), v: `${fmt(Math.round(cnt / mins))}/min` },
                    ]
                  })().map((x) => (
                    <div
                      key={x.k}
                      style={{ border: '1px solid var(--line)', borderRadius: 6, padding: '5px 7px' }}
                    >
                      <div style={{ fontSize: 10.5, opacity: 0.6 }}>{x.k}</div>
                      <div style={{ fontSize: 14, fontWeight: 600 }}>{x.v}</div>
                    </div>
                  ))}
                </div>
                <div className="muted" style={{ fontSize: 11, marginBottom: 6 }}>
                  {s.liveSrc === 'poll' ? t('live.src.poll') : t('live.src.ws')}
                </div>
                <div className="muted" style={{ fontSize: 11, marginBottom: 6 }}>
                  {t('liveStd.k0191')}{' '}
                  {fmt(
                    new Set(
                      s.msgs
                        .map((m) =>
                          String(
                            m.user_id ||
                              (m.user && typeof m.user === 'object' ? m.user.uid : '') ||
                              m.nickname ||
                              '',
                          ),
                        )
                        .filter(Boolean),
                    ).size,
                  )}
                </div>
              </>
            ) : null}
            {s.chat ? (
              <>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 6, marginBottom: 8 }}>
                  {[
                    { k: t('live.stat.danmaku'), v: fmt(s.chat.total) },
                    { k: t('live.stat.speakers'), v: fmt(s.chat.unique_speakers) },
                  ].map((x) => (
                    <div
                      key={x.k}
                      style={{
                        border: '1px solid var(--line)',
                        borderRadius: 6,
                        padding: '5px 7px',
                      }}
                    >
                      <div style={{ fontSize: 10.5, opacity: 0.6 }}>{x.k}</div>
                      <div style={{ fontSize: 14, fontWeight: 600 }}>{x.v}</div>
                    </div>
                  ))}
                </div>

                {s.chat.room_stats?.online_user_count !== undefined ? (
                  <div className="muted" style={{ fontSize: 11.5, marginBottom: 6 }}>
                    {t('live.stat.online', { n: fmt(s.chat.room_stats.online_user_count) })}
                    {s.chat.room_stats.online_delta !== undefined
                      ? ` (${s.chat.room_stats.online_delta > 0 ? '+' : ''}${s.chat.room_stats.online_delta})`
                      : ''}
                  </div>
                ) : null}

                {s.chat.top_speakers?.length ? (
                  <>
                    <div className="muted" style={{ fontSize: 11, margin: '6px 0 3px' }}>
                      {t('live.stat.top_speakers')}
                    </div>
                    {s.chat.top_speakers.slice(0, 10).map((sp, i) => (
                      <div
                        key={i}
                        style={{
                          display: 'flex',
                          gap: 6,
                          fontSize: 12,
                          padding: '1px 0',
                          alignItems: 'center',
                        }}
                      >
                        <span style={{ flex: '1 1 auto', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {sp.nickname || '—'}
                        </span>
                        <span style={{ opacity: 0.7, fontSize: 11 }}>{sp.count}</span>
                      </div>
                    ))}
                  </>
                ) : null}

                {s.chat.lottery_excluded ? (
                  <div className="muted hint" style={{ fontSize: 11, marginTop: 6 }}>
                    {t('live.stat.lottery', { n: s.chat.lottery_excluded })}
                  </div>
                ) : null}
              </>
            ) : s.liveSince ? null : (
              <div className="muted hint" style={{ fontSize: 11.5 }}>
                {t('live.stat.no_data')}
              </div>
            )}

            {/* 这条通道的能力边界, 直接写在界面上, 别让人以为是漏做 */}
            <div
              className="muted"
              style={{
                fontSize: 10.5,
                marginTop: 10,
                paddingTop: 6,
                borderTop: '1px dashed var(--line)',
                lineHeight: 1.6,
                opacity: 0.75,
              }}
            >
              {t('live.stat.limit')}
              <strong>{t('live.stat.limit_b')}</strong>
              {t('live.stat.limit_c')}
            </div>
            {/* R5: 本地贡献榜 (落库累计, 25s 自动刷新; 口径见 source_note,
                空数据不是 bug —— WS 通道不含 WebcastGiftMessage) */}
            {(gifts.data?.users?.length) ? (
              <div style={{ marginTop: 8 }}>
                <div className="muted" style={{ fontSize: 11, margin: '0 0 3px' }}>
                  {t('live.gifts.title')} ·{' '}
                  {t('live.gifts.totals_line', {
                    events: fmt(gifts.data.totals?.event_rows ?? 0),
                    users: fmt(gifts.data.totals?.real_users ?? 0),
                    diamond: fmt(gifts.data.totals?.diamond_total ?? 0),
                  })}
                </div>
                <div
                  style={{
                    border: '1px solid var(--line)',
                    borderRadius: 6,
                    maxHeight: 240,
                    overflowY: 'auto',
                  }}
                >
                  {gifts.data.users.map((u, i) => (
                    <button
                      key={u.user_id || i}
                      title={`${t('live.gifts.open_hint')} (${u.user_id})`}
                      style={{
                        display: 'flex', gap: 6, width: '100%', alignItems: 'center',
                        padding: '2px 6px', cursor: 'pointer',
                        background: i % 2 ? 'rgba(127,127,127,.06)' : 'transparent',
                        border: 'none', font: 'inherit', color: 'inherit', fontSize: 11.5,
                      }}
                      onClick={() => setPeer({ uid: String(u.user_id || ''), name: u.nickname || String(u.user_id || '') })}
                    >
                      <span style={{ width: 18, opacity: 0.6 }}>{i + 1}</span>
                      <span style={{ flex: '1 1 auto', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', textAlign: 'left' }}>
                        {u.nickname || u.user_id || '—'}
                      </span>
                      <span style={{ opacity: 0.7 }}>{u.cnt ?? 0}× · </span>
                      <span style={{ color: 'var(--warn, #d90)' }}>{fmt(u.diamond_total ?? 0)}</span>
                    </button>
                  ))}
                </div>
              </div>
            ) : gifts.err ? (
              <div className="muted hint" style={{ fontSize: 11, marginTop: 6 }}>
                {t('live.gifts.title')}: {gifts.err}
              </div>
            ) : (
              <div className="muted hint" style={{ fontSize: 11, marginTop: 6 }}>
                {t('live.gifts.empty')}
              </div>
            )}
            {gifts.data?.source_note ? (
              <div className="muted hint" style={{ fontSize: 10.5, marginTop: 6 }}>
                {t('live.gifts.source')}
              </div>
            ) : null}
            </div>
          </>
        ) : null}

        {s.tab === 'auto' ? (
          <div style={{ flex: '1 1 auto', minHeight: 0, overflowY: 'auto' }}>
            <AutoDmBody rid={s.rid} accountId={props.accountId} />
          </div>
        ) : null}

        {/* R8: 悬浮小窗 —— absolute 定位不占流式空间, 不挤压弹幕区 */}
        {thumbOpen ? (
          <div
            style={{
              position: 'absolute', right: 8, bottom: 8, zIndex: 40, width: 300, maxWidth: 'calc(100% - 16px)',
              background: 'var(--bg, #17191d)', border: '1px solid var(--line)',
              borderRadius: 8, boxShadow: '0 8px 28px rgba(0,0,0,.35)', overflow: 'hidden',
            }}
          >
            <ThumbCard rid={s.rid} onClose={() => setThumbOpen(false)} />
          </div>
        ) : null}
        {peer ? (
          <PeerPanel rid={s.rid} peer={peer} accountId={props.accountId} onClose={() => setPeer(null)} />
        ) : null}
      </div>
  )
}

// --------------------------------------------------------------- 任务 16: 福袋

type LotAuto = {
  lottery_id?: string | null
  anchor_id?: string
  note?: string
  ok?: boolean
  lottery?: {
    status?: number
    count_down?: number
    current_time?: number
    candidate_num?: number
    conditions?: string
  }
  my_rights?: { user_condition?: Record<string, unknown> }
  error?: string
  hint?: string
}

function LotteryButton(props: { open: boolean; onToggle: () => void }) {
  useLang()
  return (
    <Button size="sm" kind={props.open ? 'primary' : 'ghost'} onClick={props.onToggle}>
      🎁 {t('live.lot.btn')}
    </Button>
  )
}

/* 任务 17 缩略窗画面已抽到 ../components/ThumbCard (R8: SSE 自动重连+
 * 解码门控+16:9 contain)。这里只保留入口按钮与悬浮窗包装。 */
/** 画面入口按钮: 标题行的小按钮切换 ThumbCard 显示。 */
function ThumbButton(props: { open: boolean; onToggle: () => void }) {
  useLang()
  return (
    <Button size="sm" kind={props.open ? 'primary' : 'ghost'} onClick={props.onToggle}>
      📺 {t('live.thumb.btn')}
    </Button>
  )
}

/** 任务 18: 房间工具面板 —— 分享链接 / 小黄车列表 / 私信闸门自检。 */
type GateResp = {
  gates?: Record<string, unknown>
  blocked_reasons?: string[]
}
type ToolResp = Record<string, unknown> | { items?: unknown[] }

/** 任务 19: 商品行内详情 —— /api/live/product 图文详情 + 属性表。 */
type ProductDetailResp = {
  ok?: boolean
  product_id?: string
  images?: string[]
  image_count?: number
  attributes?: { name?: string; value?: string }[]
  attribute_count?: number
  missing_note?: string
  verdict?: string
}

function ProductInline(props: {
  rid: string
  head: { product_id: string; title?: string; price_str?: string; stock_state?: string }
  onBack: () => void
}) {
  useLang()
  const { rid, head } = props
  const [det, setDet] = useState<ProductDetailResp | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let dead = false
    void (async () => {
      setBusy(true)
      setDet(null)
      try {
        const r = await api.get<ProductDetailResp>('/api/live/product', {
          room_id: rid,
          product_id: head.product_id,
        })
        if (!dead) setDet(r)
      } catch {
        if (!dead) setDet(null)
      } finally {
        if (!dead) setBusy(false)
      }
    })()
    return () => { dead = true }
  }, [rid, head.product_id])

  return (
    <div style={{ display: 'grid', rowGap: 4 }}>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
        <Button size="sm" kind="ghost" onClick={props.onBack}>
          ← {t('live.pd.back')}
        </Button>
        <strong style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {head.title || head.product_id}
        </strong>
      </div>
      {head.title ? (
        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontWeight: 600 }}>
          {head.title}
        </span>
      ) : null}
      <span className="muted hint">
        {head.price_str ? `${head.price_str} · ` : ''}
        {head.stock_state ? `${t('live.pd.stock')}: ${head.stock_state}` : ''}
      </span>
      {busy ? <span className="muted hint">…</span> : null}
      {det && det.ok === false ? (
        <span className="muted hint">{det.verdict || det.missing_note || '—'}</span>
      ) : null}
      {det && det.ok !== false ? (
        <>
          {det.attributes?.length ? (
            <div style={{ display: 'grid', rowGap: 1 }}>
              <span style={{ fontWeight: 600 }}>{t('live.pd.attrs')}</span>
              {det.attributes.map((a, i) => (
                <span
                  key={i}
                  style={{ display: 'grid', gridTemplateColumns: 'auto 1fr', gap: 8, fontSize: 11 }}
                >
                  <span className="muted">{a.name}</span>
                  <span>{a.value}</span>
                </span>
              ))}
            </div>
          ) : null}
          {det.images?.length ? (
            <div style={{ display: 'grid', rowGap: 2 }}>
              <span style={{ fontWeight: 600 }}>
                {t('live.pd.imgs', { n: det.images.length })}
              </span>
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(64px, 1fr))',
                  gap: 4,
                  maxHeight: 220,
                  overflow: 'auto',
                }}
              >
                {det.images.map((u, i) => {
                  const safeImgHref = safeExternalUrl(u)
                  if (!safeImgHref) return null
                  return (
                    <a key={i} href={safeImgHref} target="_blank" rel="noopener noreferrer" title={t('live.pd.open')}>
                      <img
                        src={safeImgHref}
                        loading="lazy"
                        style={{ width: '100%', height: 64, objectFit: 'cover', borderRadius: 4, display: 'block' }}
                      />
                    </a>
                  )
                })}
              </div>
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  )
}

function RoomTools(props: { rid: string; onClose: () => void }) {
  useLang()
  const rid = props.rid
  const [sel, setSel] = useState<'share' | 'cart' | 'gates'>('share')
  // 小黄车逐条动态加载: limit 由「加载更多」递增; 换房间/切 tab 才重置并清掉旧结果。
  const [cartLimit, setCartLimit] = useState(6)
  const prevKeyRef = useRef('')
  const [busy, setBusy] = useState(false)
  const [out, setOut] = useState<ToolResp | null>(null)
  const [copied, setCopied] = useState(false)
  const [detail, setDetail] = useState<{
    product_id: string
    title?: string
    price_str?: string
    stock_state?: string
  } | null>(null)

  useEffect(() => {
    const key = `${rid}|${sel}`
    const keyChanged = prevKeyRef.current !== key
    prevKeyRef.current = key
    if (keyChanged) {
      setOut(null)
      setCopied(false)
      setDetail(null)
    }
    // limit 被重置的这轮 effect 由 setCartLimit(6) 触发的下一次重跑来完成请求
    if (keyChanged && cartLimit !== 6) {
      setCartLimit(6)
      return
    }
    let dead = false
    void (async () => {
      setBusy(true)
      try {
        const r = await api.get<ToolResp>(
          sel === 'share'
            ? '/api/live/share_info'
            : sel === 'cart'
              ? '/api/live/cart'
              : '/api/im/send/gates',
          sel === 'share'
            ? { room_id: rid }
            : sel === 'cart'
              ? { room_id: rid, limit: cartLimit }
              : {},
        )
        if (!dead) setOut(r)
      } catch {
        if (!dead) setOut(null)
      } finally {
        if (!dead) setBusy(false)
      }
    })()
    return () => { dead = true }
  }, [rid, sel, cartLimit])

  const share = out as { share_url?: string; share_text?: string; verdict?: string } | null
  const cart = out as {
    total?: number
    count?: number
    products?: {
      product_id?: string
      title?: string
      price_str?: string
      stock_state?: string
    }[]
  } | null
  const gates = out as GateResp | null
  const blocked = gates?.blocked_reasons ?? []
  const gateList = Object.entries(gates?.gates ?? {})

  const dryCheck = async () => {
    setBusy(true)
    try {
      const info = await api.get<{ rooms?: { room_id?: string; anchor_id?: string }[] }>(
        '/api/collector/rooms',
      )
      const rows = info.rooms ?? []
      const room = rows.find((x) => x.room_id === rid)
      const anchor = String((room as { anchor_id?: string } | undefined)?.anchor_id || '')
      // 目标: 先用本房间主播 uid; 拿不到就用自己 uid (最保守)。
      // dry_run=true: 只解析会话, 不产生真实发送。
      const target = anchor || '78385063547'
      const r = await api.post<{ ok?: boolean; resolved?: boolean }>(
        '/api/im/send_to_uid',
        { peer_uid: target, text: t('liveStd.k0190'), dry_run: true, confirm: false },
      )
      setCopied(false)
      setOut({ ...(out ?? {}), dry_ok: Boolean(r?.ok && r?.resolved) } as ToolResp)
    } catch {
      setOut({ ...(out ?? {}), dry_ok: false } as ToolResp)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div
      style={{
        flex: '0 0 auto',
        display: 'grid',
        rowGap: 4,
        padding: '6px 8px',
        borderBottom: '1px solid var(--line)',
        fontSize: 12,
      }}
    >
      <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
        {(
          [
            ['share', t('live.tools.share')],
            ['cart', t('live.tools.cart')],
            ['gates', t('live.tools.gates')],
          ] as ['share' | 'cart' | 'gates', string][]
        ).map(([k, label]) => (
          <Button key={k} size="sm" kind={sel === k ? 'primary' : 'ghost'} onClick={() => setSel(k)}>
            {label}
          </Button>
        ))}
        <span style={{ flex: '1 1 auto' }} />
        <button
          style={{ fontSize: 11, color: 'var(--fg2)', background: 'none', border: 'none', cursor: 'pointer' }}
          onClick={props.onClose}
        >
          ✕
        </button>
      </div>
      {busy ? <span className="muted hint">…</span> : null}
      {sel === 'share' && share ? (
        <div style={{ display: 'grid', rowGap: 2 }}>
          <code className="mono" style={{ fontSize: 11, wordBreak: 'break-all' }}>
            {share.share_url || '—'}
          </code>
          {share.share_url ? (
            <div>
              <Button
                size="sm"
                kind="ghost"
                disabled={copied}
                onClick={() => {
                  void navigator.clipboard.writeText(share.share_url || '').then(() => setCopied(true))
                }}
              >
                {copied ? t('live.tools.copied') : t('live.tools.copy')}
              </Button>
            </div>
          ) : null}
          {share.verdict ? <span className="muted hint">{share.verdict}</span> : null}
        </div>
      ) : null}
      {sel === 'cart' && cart ? (
        <div style={{ display: 'grid', rowGap: 2, maxHeight: 240, overflow: 'auto' }}>
          {detail ? (
            <ProductInline
              rid={rid}
              head={detail}
              onBack={() => setDetail(null)}
            />
          ) : (
            <>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6, flexWrap: 'wrap', gap: 6 }}>
                <strong>
                  {cart.total ? t('live.tools.cart_total', { n: cart.total }) : t('live.tools.cart_empty')}
                </strong>
                <a
                  href={`/#/plugins/commerce.insights.suite?tab=cart&room_id=${encodeURIComponent(rid)}`}
                  className="btn btn-primary"
                  style={{
                    fontSize: 11,
                    padding: '2px 8px',
                    textDecoration: 'none',
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 4,
                    background: '#10b981',
                    borderColor: '#10b981',
                  }}
                  title={t('liveStd.k0189')}
                >
                  {t('liveStd.k0188')}
                </a>
              </div>
              {(cart.products ?? []).map((p, i) => (
                <button
                  key={i}
                  data-pid={p.product_id || i}
                  style={{
                    display: 'grid', gridTemplateColumns: '1fr auto auto', gap: 6,
                    background: 'none', border: 'none', color: 'inherit',
                    font: 'inherit', textAlign: 'left', padding: 0, cursor: 'pointer',
                  }}
                  title={p.title}
                  onClick={() => setDetail({ product_id: p.product_id || '', title: p.title, price_str: p.price_str, stock_state: p.stock_state })}
                >
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{p.title}</span>
                  <span>{p.price_str}</span>
                  <span className="muted">{p.stock_state}</span>
                </button>
              ))}
              {(cart.total ?? 0) > (cart.products?.length ?? 0) ? (
                <Button
                  size="sm"
                  kind="ghost"
                  disabled={busy}
                  onClick={() => setCartLimit((n) => n + 8)}
                >
                  {t('live.tools.cart_more', { shown: cart.products?.length ?? 0, n: cart.total ?? 0 })}
                </Button>
              ) : null}
            </>
          )}
        </div>
      ) : null}
      {sel === 'gates' && gates ? (
        <div style={{ display: 'grid', rowGap: 2 }}>
          <Badge tone={blocked.length ? 'bad' : 'ok'}>
            {blocked.length ? t('live.tools.gates_blocked') : t('live.tools.gates_ok')}
          </Badge>
          {gateList.map(([k, v]) => (
            <span key={k} className="mono" style={{ fontSize: 11 }}>
              {k} = {String(v)}
            </span>
          ))}
          {blocked.length ? (
            <span className="muted hint">{blocked.join('; ')}</span>
          ) : null}
          <div>
            <Button size="sm" kind="ghost" busy={busy} onClick={() => void dryCheck()}>
              {t('live.tools.dry_run')}
            </Button>
            {out && (out as { dry_ok?: boolean }).dry_ok !== undefined ? (
              <Badge tone={(out as { dry_ok?: boolean }).dry_ok ? 'ok' : 'warn'}>
                {(out as { dry_ok?: boolean }).dry_ok ? t('live.tools.dry_ok') : t('live.tools.dry_fail')}
              </Badge>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  )
}

/** 工具入口按钮 (分享/小黄车/私信闸门)。 */
function ToolsButton(props: { open: boolean; onToggle: () => void }) {
  useLang()
  return (
    <Button size="sm" kind={props.open ? 'primary' : 'ghost'} onClick={props.onToggle}>
      🧰 {t('live.tools.btn')}
    </Button>
  )
}

/** 福袋实时卡: 自动发现 (采集器 push) → 资格 → 一键参与 (POST join confirm). */
function LotteryCard(props: { rid: string; onClose: () => void }) {
  useLang()
  const pageActive = usePageActive()
  const [d, setD] = useState<LotAuto | null>(null)
  const [busy, setBusy] = useState(false)
  const [res, setRes] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const rid = props.rid
  // R9: 自动化配置 + 评估 + 决策日志
  const [lotOn, setLotOn] = useState(false)
  const [askLot, setAskLot] = useState(false)
  const [evalMsg, setEvalMsg] = useState<string | null>(null)
  const [evalErr, setEvalErr] = useState<string | null>(null)
  const [evalBusy, setEvalBusy] = useState(false)
  const [lotLogs, setLotLogs] = useState<LotteryLogRow[]>([])

  // 打开时每 10s 轮一次 auto (发现 + 资格), 关闭或切后台即停。
  useEffect(() => {
    if (!pageActive) return
    let dead = false
    const tick = async () => {
      if (document.hidden) return
      try {
        const r = await api.get<LotAuto>('/api/live/lottery/auto', { room_id: rid })
        if (!dead) {
          setD(r)
          setErr(null)
        }
      } catch (e) {
        if (!dead) setErr(String((e as Error).message || e))
      }
    }
    void tick()
    const h = setInterval(() => {
      if (!document.hidden) void tick()
    }, 10000)
    return () => {
      dead = true
      clearInterval(h)
    }
  }, [rid, pageActive])

  // R9: 引擎配置(只读展示) + 决策日志轮询
  useEffect(() => {
    if (!pageActive) return
    let dead = false
    const tick = async () => {
      if (document.hidden) return
      try {
        const es = await api.get<EngineStatus>('/api/live/engine/status')
        if (!dead) setLotOn(!!es.config?.lottery?.enabled)
      } catch { /* 状态失败不打断主卡 */ }
      try {
        const lg = await api.get<{ list?: LotteryLogRow[] }>('/api/live/lottery_log', { room_id: rid, limit: 20 })
        if (!dead) setLotLogs(lg.list || [])
      } catch { /* 日志失败忽略 */ }
    }
    void tick()
    const h = setInterval(() => {
      if (!document.hidden) void tick()
    }, 12000)
    return () => {
      dead = true
      clearInterval(h)
    }
  }, [rid, pageActive])

  const toggleLot = async (v: boolean): Promise<void> => {
    if (v) { setAskLot(true); return }
    try {
      await api.put('/api/live/lottery/auto', { enabled: false })
      setLotOn(false)
      setEvalMsg(null)
    } catch (e) {
      setEvalErr(String((e as Error).message || e))
    }
  }

  const evaluate = async (): Promise<void> => {
    if (!hasLot || !box) return
    setEvalBusy(true)
    setEvalErr(null)
    setEvalMsg(null)
    try {
      const r = await api.post<LotEvalResp>('/api/live/lottery/auto/evaluate', {
        room_id: rid,
        lottery_id: box.lottery_id,
        anchor_id: box.anchor_id || undefined,
        perform: false,
      })
      const dec = String(r.decision || '?')
      setEvalMsg(t('live.lot.auto.state_line', { d: decLabel(dec), n: String((r.reasons || []).length) }))
    } catch (e) {
      setEvalErr(t('live.lot.auto.failure', { err: String((e as Error).message || e) }))
    } finally {
      setEvalBusy(false)
    }
  }

  const hasLot = Boolean(d?.lottery_id)
  const box = d
  const uc = (box?.my_rights?.user_condition || {}) as Record<string, unknown>

  const join = async () => {
    if (!hasLot) return
    setBusy(true)
    setErr(null)
    setRes(null)
    try {
      const r = await api.post<{
        ok?: boolean
        status_code?: number
        post_status_code?: number
      }>(
        '/api/live/lottery/join',
        {
          room_id: rid,
          lottery_id: box?.lottery_id,
          anchor_id: box?.anchor_id,
          confirm: true,
        },
      )
      if (r?.ok) setRes(t('live.lot.joined'))
      else
        setErr(
          t('live.lot.srv_bad', {
            code: String(r?.status_code ?? r?.post_status_code ?? '?'),
          }),
        )
    } catch (e) {
      setErr(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div
      style={{
        flex: '0 0 auto',
        display: 'grid',
        rowGap: 4,
        padding: '6px 8px',
        borderBottom: '1px solid var(--line)',
        fontSize: 12,
        lineHeight: 1.5,
      }}
    >
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <strong>{t('live.lot.title')}</strong>
        {hasLot ? <Badge tone="ok">{String(box?.lottery_id)}</Badge> : <Badge tone="neutral">—</Badge>}
        <span style={{ flex: '1 1 auto' }} />
        <button
          style={{ fontSize: 11, color: 'var(--fg2)', background: 'none', border: 'none', cursor: 'pointer' }}
          onClick={props.onClose}
        >
          {t('live.lot.close')} ✕
        </button>
      </div>
      {!hasLot ? (
        <span className="muted hint">{box?.note || d?.error || t('live.lot.none')}</span>
      ) : (
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          <span>
            {t('live.lot.status')}: <Badge tone="info">{String(box?.lottery?.status ?? '?')}</Badge>
          </span>
          <span>
            {t('live.lot.countdown')}: <strong>{fmt(box?.lottery?.count_down ?? 0)}</strong>
          </span>
          <span>
            {t('live.lot.candidates')}: <strong>{fmt(box?.lottery?.candidate_num ?? 0)}</strong>
          </span>
          {box?.lottery?.conditions ? (
            <span className="hint">
              {t('live.lot.cond')}: {String(box.lottery.conditions)}
            </span>
          ) : null}
          <span>
            {uc.has_command ? t('live.lot.has_command') : t('live.lot.no_command')} ·{' '}
            {uc.is_watching ? t('live.lot.watch') : '—'}
          </span>
        </div>
      )}
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <Button
          size="sm"
          kind={hasLot && !uc.has_command ? 'primary' : 'ghost'}
          busy={busy}
          disabled={!hasLot}
          onClick={() => void join()}
        >
          {t('live.lot.join')}
        </Button>
        {res ? <Badge tone="ok">{res}</Badge> : null}
        {err ? <span className="muted hint">{err}</span> : null}
      </div>

      {/* ------- R9: 福袋自动化 (引擎配置只读展示 + 评估 + 决策审计) ------- */}
      <div
        style={{
          borderTop: '1px dashed var(--line)',
          paddingTop: 6,
          display: 'grid',
          rowGap: 4,
          maxHeight: 260,
          overflowY: 'auto',
        }}
      >
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <strong>{t('live.lot.auto.title')}</strong>
          <label style={{ display: 'inline-flex', gap: 4, alignItems: 'center', fontSize: 11.5 }}>
            <input
              type="checkbox"
              checked={lotOn}
              onChange={(e) => void toggleLot(e.target.checked)}
            />
            {t('live.lot.auto.enabled')}
          </label>
          {!lotOn ? <span className="muted hint">{t('live.lot.auto.cfg_disabled')}</span> : null}
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <Button
            size="sm"
            kind={hasLot ? 'ghost' : 'ghost'}
            busy={evalBusy}
            disabled={!hasLot}
            onClick={() => void evaluate()}
          >
            {t('live.lot.auto.evaluate')}
          </Button>
          {evalMsg ? <Badge tone="ok">{evalMsg}</Badge> : null}
          {evalErr ? <span className="muted hint">{evalErr}</span> : null}
          {!hasLot ? <span className="muted hint">{t('live.lot.auto.evaluate_no_lot')}</span> : null}
        </div>
        <span className="muted hint" style={{ fontSize: 10.5 }}>
          {t('live.lot.auto.cfg_note')}
        </span>
        <strong style={{ fontSize: 11.5 }}>
          {t('live.lot.auto.log', { n: String(lotLogs.length) })}
        </strong>
        {lotLogs.length ? (
          lotLogs.map((l, i) => (
            <div key={i} style={{ display: 'grid', gridTemplateColumns: 'auto auto 1fr', gap: 6, fontSize: 11, alignItems: 'baseline' }}>
              <span style={{ opacity: 0.5 }}>{fmtWhen(l.ts)}</span>
              <Badge tone={decTone(l.decision)}>{decLabel(l.decision)}</Badge>
              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {String(l.lottery_id || '')}
                {Array.isArray(l.reasons)
                  ? ` — ${l.reasons[0] ?? ''}`
                  : l.reasons
                    ? ` — ${String(l.reasons).slice(0, 70)}`
                    : ''}
              </span>
            </div>
          ))
        ) : (
          <span className="muted hint" style={{ fontSize: 10.5 }}>{t('live.lot.auto.log_empty')}</span>
        )}
      </div>
      <Confirm
        open={askLot}
        title={t('live.lot.auto.enabled_confirm_title')}
        body={<div>{t('live.lot.auto.enabled_confirm_body')}</div>}
        onConfirm={() => {
          setAskLot(false)
          void (async () => {
            try {
              await api.put('/api/live/lottery/auto', { enabled: true })
              setLotOn(true)
              setEvalMsg(null)
            } catch (e) {
              setEvalErr(String((e as Error).message || e))
            }
          })()
        }}
        onCancel={() => setAskLot(false)}
      />
    </div>
  )
}

/* ================================================================ R1: 自动私信 */

/** 'auto' 标签页: 配置(读写 /api/live/auto_dm) + 决策演练 + 审计列表。 */
function AutoDmBody(props: { rid: string; accountId: string }) {
  useLang()
  const [cfg, setCfg] = useState<AutoDmCfg>({})
  const [logs, setLogs] = useState<AutoDmLog[]>([])
  const [stats, setStats] = useState<AutoDmStats>({})
  const [err, setErr] = useState('')
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  const [askOn, setAskOn] = useState(false)
  const [tick, setTick] = useState(0)

  useEffect(() => {
    let dead = false
    void (async () => {
      try {
        const r = await api.get<AutoDmResp>('/api/live/auto_dm', {
          room_id: props.rid,
          limit: 50,
        })
        if (dead) return
        setCfg(r.config || {})
        setLogs(r.logs || [])
        setStats(r.stats || {})
        noteAutoDmCfg(r.config)
      } catch (e) {
        if (!dead) setErr(String((e as Error).message || e))
      }
    })()
    return () => { dead = true }
  }, [props.rid, props.accountId, tick])

  const save = async (next: AutoDmCfg): Promise<void> => {
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      await api.put('/api/live/auto_dm', {
        enabled: !!next.enabled,
        threshold: Number(next.threshold ?? 3),
        window_minutes: Number(next.window_minutes ?? 30),
        max_per_hour: Number(next.max_per_hour ?? 6),
        template: String(next.template ?? ''),
      })
      autoDmCfgMemo = null
      setMsg(t('live.auto.saved'))
      setTick((n) => n + 1)
    } catch (e) {
      setErr(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const dryRun = async (): Promise<void> => {
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      const r = await api.post<AutoDmDryResp>('/api/live/auto_dm/dry_run', {
        room_id: props.rid,
        ...(props.accountId ? { account_id: props.accountId } : {}),
      })
      setMsg(t('live.auto.dry_ok', {
        n: String(r.logged ?? (r.decisions?.length || 0)),
      }))
      setTick((n) => n + 1)
    } catch (e) {
      setErr(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const nNum = (v: unknown): string => String(v ?? '')
  const stat = (k: string): number => Number(stats[k] ?? stats[k === 'dry' ? 'dry_run' : k] ?? 0)

  return (
    <div style={{ display: 'grid', rowGap: 8, padding: '4px 2px 10px', fontSize: 12 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <strong>{t('live.auto.title')}</strong>
        <span className="muted hint">
          {t('live.auto.stats_line', {
            sent: fmt(stat('sent')),
            failed: fmt(stat('failed')),
            dry: fmt(stat('dry_run')),
            skipped: fmt(stat('skipped')),
          })}
        </span>
        {err ? <span className="muted hint">{err}</span> : null}
        {msg ? <Badge tone="ok">{msg}</Badge> : null}
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 6 }}>
        <Field label={t('live.auto.threshold')}>
          <Input
            value={nNum(cfg.threshold ?? 3)}
            onChange={(v) => setCfg((c) => ({ ...c, threshold: Number(v) || 3 }))}
            style={{ width: '100%' }}
          />
        </Field>
        <Field label={t('live.auto.window')}>
          <Input
            value={nNum(cfg.window_minutes ?? 30)}
            onChange={(v) => setCfg((c) => ({ ...c, window_minutes: Number(v) || 30 }))}
            style={{ width: '100%' }}
          />
        </Field>
        <Field label={t('live.auto.max_per_hour')}>
          <Input
            value={nNum(cfg.max_per_hour ?? 6)}
            onChange={(v) => setCfg((c) => ({ ...c, max_per_hour: Number(v) || 6 }))}
            style={{ width: '100%' }}
          />
        </Field>
      </div>

      <Field label={t('live.auto.template')}>
        <Textarea
          value={cfg.template ?? ''}
          onChange={(v) => setCfg((c) => ({ ...c, template: v }))}
          placeholder={t('live.auto.template_hint')}
          style={{ minHeight: 60 }}
        />
      </Field>

      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <label style={{ display: 'inline-flex', gap: 4, alignItems: 'center', fontSize: 11.5 }}>
          <input
            type="checkbox"
            checked={!!cfg.enabled}
            onChange={(e) => {
              const v = e.target.checked
              if (v && !cfg.enabled) setAskOn(true)
              else void save({ ...cfg, enabled: v })
            }}
          />
          {t('live.auto.master')}
        </label>
        <Button size="sm" kind="primary" busy={busy} onClick={() => void save(cfg)}>
          {t('live.auto.save')}
        </Button>
        <Button size="sm" kind="ghost" busy={busy} onClick={() => void dryRun()}>
          {t('live.auto.dry')}
        </Button>
      </div>
      {!cfg.enabled ? (
        <span className="muted hint" style={{ fontSize: 10.5 }}>
          {t('live.auto.master_on_note')}
        </span>
      ) : null}

      <strong style={{ fontSize: 11.5 }}>
        {t('live.auto.audit', { n: String(logs.length) })}
      </strong>
      {logs.length ? (
        logs.map((l, i) => (
          <div
            key={i}
            style={{ display: 'grid', gridTemplateColumns: 'auto auto 1fr', gap: 6, fontSize: 11, alignItems: 'baseline' }}
          >
            <span style={{ opacity: 0.5 }}>{fmtWhen(l.ts)}</span>
            <Badge tone={decTone(l.decision)}>{decLabel(l.decision)}</Badge>
            <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {l.nickname || l.user_id || '—'}
              {l.reason ? ` — ${String(l.reason).slice(0, 70)}` : ''}
            </span>
          </div>
        ))
      ) : (
        <span className="muted hint" style={{ fontSize: 10.5 }}>{t('live.auto.audit_empty')}</span>
      )}
      <Confirm
        open={askOn}
        title={t('live.auto.master_confirm_title')}
        body={<div>{t('live.auto.master_confirm_body')}</div>}
        onConfirm={() => {
          setAskOn(false)
          void save({ ...cfg, enabled: true })
        }}
        onCancel={() => setAskOn(false)}
      />
    </div>
  )
}

/* ================================================================ R7: 快捷私信 */

/** 弹幕行点击昵称 → 悬浮快捷面板: 模板预览 + 决策演练 + 一键真发(过闸门)。 */
function PeerPanel(props: {
  rid: string
  peer: { uid: string; name: string }
  accountId: string
  onClose: () => void
}) {
  useLang()
  const role = useModerators(props.rid, props.accountId).roleOf[props.peer.uid]
  const [tpl, setTpl] = useState('')
  const [busy, setBusy] = useState<'' | 'dry' | 'send'>('')
  const [decisions, setDecisions] = useState<AutoDmDryResp['decisions'] | null>(null)
  const [sentOk, setSentOk] = useState<string | null>(null)
  const [err, setErr] = useState('')

  useEffect(() => {
    setDecisions(null)
    setSentOk(null)
    setErr('')
    void fetchAutoDmConfig()
      .then((c) => setTpl(c.template || ''))
      .catch(() => { /* 模板拉取失败不阻塞面板 */ })
  }, [props.peer.uid])

  // 本地渲染占位符 (与后端 live.render_auto_dm_text 同口径: 非 nickname/
  // room/text/uid 的大括号原样保留)。演示 {text} 用 '…' (会话最后发言后端才有)。
  const rendered = tpl.replace(
    /\{(nickname|room|text|uid|name)\}/g,
    (_: string, k: string) =>
      k === 'nickname' || k === 'name' ? props.peer.name
        : k === 'room' ? props.rid
          : k === 'uid' ? props.peer.uid : '…',
  )

  const dry = async (): Promise<void> => {
    setBusy('dry')
    setErr('')
    setDecisions(null)
    try {
      const r = await api.post<AutoDmDryResp>('/api/live/auto_dm/dry_run', {
        room_id: props.rid,
        peer_uid: props.peer.uid,
        ...(props.accountId ? { account_id: props.accountId } : {}),
      })
      setDecisions(r.decisions || [])
    } catch (e) {
      setErr(String((e as Error).message || e))
    } finally {
      setBusy('')
    }
  }

  const send = async (): Promise<void> => {
    if (!window.confirm(String(t('live.peer.send_confirm', { name: props.peer.name })))) return
    setBusy('send')
    setErr('')
    setSentOk(null)
    try {
      const r = await api.post<{
        ok?: boolean
        resolved?: boolean
        status?: string
        detail?: string
        error?: string
      }>(
        '/api/im/send_to_uid',
        {
          peer_uid: props.peer.uid,
          text: rendered,
          dry_run: false,
          confirm: true,
          ...(props.accountId ? { account_id: props.accountId } : {}),
        },
      )
      if (r?.ok) setSentOk(t('live.peer.sent_ok'))
      else setErr(r?.detail || r?.error || t('live.eng.httpGated', { v: String(r?.status ?? '?') }))
    } catch (e) {
      setErr(String((e as Error).message || e))
    } finally {
      setBusy('')
    }
  }

  return (
    <div
      style={{
        position: 'absolute', left: 8, bottom: 8, zIndex: 41, width: 300, maxWidth: 'calc(100% - 16px)',
        background: 'var(--bg, #17191d)', border: '1px solid var(--line)',
        borderRadius: 8, boxShadow: '0 8px 28px rgba(0,0,0,.35)',
        padding: '8px 10px', display: 'grid', rowGap: 5, fontSize: 12,
      }}
    >
      <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
        <strong>{t('live.peer.title')}</strong>
        <Badge tone={role === 'anchor' ? 'warn' : role === 'moderator' ? 'info' : 'neutral'}>
          {role === 'anchor' ? t('live.badge.anchor')
            : role === 'moderator' ? t('live.badge.mod') : t('live.peer.role_none')}
        </Badge>
        <span style={{ flex: '1 1 auto' }} />
        <button
          style={{ fontSize: 11, color: 'var(--fg2)', background: 'none', border: 'none', cursor: 'pointer' }}
          onClick={props.onClose}
        >
          ✕
        </button>
      </div>
      <div className="muted hint" style={{ fontSize: 10.5 }}>
        <Mono>{props.peer.uid}</Mono>
      </div>
      <Field label={t('live.peer.template')}>
        <Input value={tpl} onChange={setTpl} style={{ width: '100%' }} />
      </Field>
      <div className="muted hint" style={{ fontSize: 10.5, wordBreak: 'break-all' }}>
        {t('live.peer.rendered')}: {rendered || '—'}
      </div>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        <Button size="sm" kind="ghost" busy={busy === 'dry'} onClick={() => void dry()}>
          {t('live.auto.dry')}
        </Button>
        <Button size="sm" kind="primary" busy={busy === 'send'} onClick={() => void send()}>
          {t('live.peer.send')}
        </Button>
        {sentOk ? <Badge tone="ok">{sentOk}</Badge> : null}
      </div>
      {decisions?.length ? (
        decisions.map((d0, i) => (
          <div key={i} style={{ display: 'flex', gap: 6, fontSize: 11, alignItems: 'baseline' }}>
            <Badge tone={decTone(d0.decision)}>{decLabel(d0.decision)}</Badge>
            <span className="muted hint" style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {d0.reason || d0.nickname || ''}
            </span>
          </div>
        ))
      ) : null}
      {err ? <span className="muted hint" style={{ wordBreak: 'break-all' }}>{err}</span> : null}
      <span className="muted hint" style={{ fontSize: 10, lineHeight: 1.5 }}>
        {t('live.auto.manual_note')}
      </span>
    </div>
  )
}
