import { DanmakuPlayer } from '../components/DanmakuPlayer'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import { api, useAction } from '../api'
import { usePageActive } from '../app/PageActivityContext'
import { getLang, getLocaleTag, t, useLang } from '../i18n'
import { safeExternalUrl } from '../lib/safeUrl'
import {
  Badge,
  Button,
  Card,
  Empty,
  Input,
  Page,
  Select,
  StatRow,
  StatTile,
} from '../components/ui'
import '../styles/liveRank.css'

type RoomRow = {
  room_id: string
  web_rid: string
  url: string
  title: string
  anchor_id: string
  anchor_name: string
  avatar: string
  cover: string
  user_count: number
  total_user: number
  like_count: number
  follow_count: number
  started_at: number
  category: number | string | null
  tags: string[]
  live: boolean
  peak_session: number
  peak_all: number
  likes_per_min: number
  follows_per_min: number
  viewers_per_min: number
  likes_rate_ready?: boolean
  follows_rate_ready?: boolean
  viewers_rate_ready?: boolean
  likes_avg_per_min?: number
  duration_s: number
  preview?: boolean
  quality?: 'full' | 'preview'
  stale?: boolean
  age_s?: number
  rank: number
}

type TopResp = {
  threshold: number
  updated_at: number | null
  pool_size: number
  qualified_count: number
  full_count?: number
  preview_count?: number
  max_user_count: number
  rooms: RoomRow[]
  candidates: RoomRow[]
  status?: {
    running?: boolean
    fetching?: boolean
    warming_up?: boolean
    initial_ready?: boolean
    account_missing?: boolean
    cycles?: number
    requests?: number
    pool_size?: number
    last_error?: string | null
    next_poll_in?: number
  }
}

const THRESHOLD_KEY = 'liveRank.threshold'
const INTERVAL_KEY = 'liveRank.intervalMs'
const AUTO_KEY = 'liveRank.auto'
const DEFAULT_THRESHOLD = 0
const MIN_THRESHOLD = 0
const MAX_THRESHOLD = 10_000_000
const PRESETS = [0, 5_000, 10_000, 50_000, 100_000]
const INTERVAL_OPTIONS = [
  { value: '3000', label: 'liveRank.interval.3' },
  { value: '5000', label: 'liveRank.interval.5' },
  { value: '10000', label: 'liveRank.interval.10' },
]
function formatLocaleNumber(n: number): string {
  return new Intl.NumberFormat(getLocaleTag()).format(n)
}

function clampThreshold(value: number): number {
  if (!Number.isFinite(value)) return MIN_THRESHOLD
  return Math.max(MIN_THRESHOLD, Math.min(MAX_THRESHOLD, Math.floor(value)))
}

function readStoredNumber(key: string, fallback: number): number {
  try {
    const raw = window.localStorage.getItem(key)
    if (raw === null || raw.trim() === '') return fallback
    const value = Number(raw)
    return Number.isFinite(value) ? value : fallback
  } catch {
    return fallback
  }
}

function readStoredBool(key: string, fallback: boolean): boolean {
  try {
    const raw = window.localStorage.getItem(key)
    if (raw === null) return fallback
    return raw !== 'false' && raw !== '0'
  } catch {
    return fallback
  }
}

function writeStored(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    /* 隐私模式或存储被禁用时，仅保留当前页面状态。 */
  }
}

function trimFixed(text: string): string {
  return text.replace(/\.?0+$/, '')
}

/** 大数字用万/亿做视觉压缩；精确值由调用方放进 title。 */
function compactNumber(value: number): string {
  const n = Number.isFinite(value) ? value : 0
  const abs = Math.abs(n)
  if (getLang() === 'en') {
    if (abs >= 1e9) return `${trimFixed((n / 1e9).toFixed(2))}B`
    if (abs >= 1e6) return `${trimFixed((n / 1e6).toFixed(2))}M`
    if (abs >= 1e3) return `${trimFixed((n / 1e3).toFixed(1))}K`
    return formatLocaleNumber(n)
  }
  if (abs >= 1e8) return `${trimFixed((n / 1e8).toFixed(2))}${t('liveStd.k0092')}`
  if (abs >= 1e4) return `${trimFixed((n / 1e4).toFixed(2))}${t('liveStd.k0091')}`
  return formatLocaleNumber(n)
}

function exactNumber(value: number): string {
  return formatLocaleNumber(Number.isFinite(value) ? value : 0)
}

function signedCompact(value: number): string {
  if (!value) return '0'
  return (value > 0 ? '+' : '-') + compactNumber(Math.abs(value))
}

function formatDuration(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds || 0))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`
}

function formatClock(seconds: number): string {
  if (!seconds || seconds <= 0) return '—'
  const date = new Date(seconds * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function relativeTime(ts: number | null | undefined, nowMs: number): string {
  if (!ts) return t('liveRank.updated.never')
  const ms = ts < 1e11 ? ts * 1000 : ts
  const seconds = Math.max(0, Math.floor((nowMs - ms) / 1000))
  if (seconds < 10) return t('liveRank.updated.justNow')
  if (seconds < 60) return t('liveRank.updated.secondsAgo', { n: seconds })
  if (seconds < 3600) return t('liveRank.updated.minutesAgo', { n: Math.floor(seconds / 60) })
  if (seconds < 86400) return t('liveRank.updated.hoursAgo', { n: Math.floor(seconds / 3600) })
  return t('liveRank.updated.daysAgo', { n: Math.floor(seconds / 86400) })
}

function openRoom(url: string): void {
  const safe = safeExternalUrl(url)
  if (!safe) return
  window.open(safe, '_blank', 'noopener,noreferrer')
}

function AnimatedNumber({ value }: { value: number }) {
  const [shown, setShown] = useState(value)
  const previous = useRef(value)

  useEffect(() => {
    const from = previous.current
    const to = value
    previous.current = value
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    if (reduced || from === to) {
      setShown(to)
      return
    }
    let frame = 0
    const began = performance.now()
    const duration = 520
    const tick = (now: number) => {
      const progress = Math.min(1, (now - began) / duration)
      const eased = 1 - Math.pow(1 - progress, 3)
      setShown(Math.round(from + (to - from) * eased))
      if (progress < 1) frame = window.requestAnimationFrame(tick)
    }
    frame = window.requestAnimationFrame(tick)
    return () => window.cancelAnimationFrame(frame)
  }, [value])

  return (
    <span className="lr-count" title={exactNumber(value)}>
      {exactNumber(shown)}
    </span>
  )
}

function Avatar({ url, name }: { url: string; name: string }) {
  useLang()
  const [failed, setFailed] = useState(false)
  useEffect(() => setFailed(false), [url])
  const initial = (name || '?').trim().slice(0, 1) || '?'
  return (
    <span className="lr-avatar-wrap">
      {url && !failed ? (
        <img
          className="lr-avatar"
          src={url}
          alt={name || t('liveRank.anonymous')}
          loading="lazy"
          onError={() => setFailed(true)}
        />
      ) : (
        <span className="lr-avatar-fallback" aria-hidden>
          {initial}
        </span>
      )}
      <i className="lr-live-dot" aria-hidden />
    </span>
  )
}

function RankChange({ change }: { change: number | undefined }) {
  if (change === undefined) return <span className="lr-rank-change flat">—</span>
  if (change > 0) return <span className="lr-rank-change up">↑{change}</span>
  if (change < 0) return <span className="lr-rank-change down">↓{Math.abs(change)}</span>
  return <span className="lr-rank-change flat">—</span>
}

function LeaderRow({
  room,
  max,
  rankChange,
  viewerDelta,
  flashKey,
  onJoin,
  onPlay,
  focus = false,
}: {
  room: RoomRow
  max: number
  rankChange: number | undefined
  viewerDelta: number | undefined
  flashKey: number
  onJoin: (room: RoomRow) => void
  onPlay?: (room: RoomRow) => void
  focus?: boolean
}) {
  useLang()
  const medal = room.rank === 1 ? 'gold' : room.rank === 2 ? 'silver' : room.rank === 3 ? 'bronze' : ''
  const rowTone = room.rank <= 3 ? ` is-top${room.rank}` : ''
  const staleTone = room.stale ? ' is-stale' : ''
  const pct = max > 0 ? Math.max(0, Math.min(100, (room.user_count / max) * 100)) : 0
  const deltaClass = viewerDelta === undefined ? 'flat' : viewerDelta > 0 ? 'up' : viewerDelta < 0 ? 'down' : 'flat'
  const age = Math.max(0, Math.round(room.age_s ?? 0))
  const preview = room.preview === true || room.quality === 'preview'
  // 预览卡片只有在线人数：赞/观/粉没有可信值，即使后端带了数字也显示 —。
  const showLikes = !preview && room.like_count > 0
  const showViewers = !preview && room.total_user > 0
  const showLikeRate = !preview && (room.likes_rate_ready === true || room.likes_per_min > 0)
  const showLikeAvg =
    !preview && !showLikeRate && (room.likes_avg_per_min ?? 0) > 0
  const showFollows = !preview && room.follow_count > 0
  const showGrowth = room.viewers_rate_ready === true || room.viewers_per_min > 0
  // 分类 id 是内部数字（如 416），对用户没有可读意义；只在有 tags 时展示标签。
  const tags = Array.isArray(room.tags) ? room.tags.slice(0, 2) : []
  const safeRoomUrl = safeExternalUrl(room.url)
  return (
    <div
      id={`lr-row-${room.room_id}`}
      className={`lr-row${rowTone}${staleTone}${focus ? ' is-focus' : ''}`}
      role="link"
      tabIndex={0}
      aria-label={room.title || room.anchor_name || room.room_id}
      onClick={() => onPlay ? onPlay(room) : openRoom(room.url)}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          openRoom(room.url)
        }
      }}
    >
      <div className={`lr-rank ${medal}`.trim()} aria-label={`#${room.rank}`}>
        {room.rank}
      </div>

      <div className="lr-identity">
        <Avatar url={room.avatar} name={room.anchor_name} />
        <div className="lr-meta">
          <div className="lr-name-line">
            <span className="lr-name">{room.anchor_name || t('liveRank.anonymous')}</span>
            <span className="lr-live-tag"><i className="lr-live-dot" aria-hidden />{t('liveRank.live')}</span>
            {onPlay ? <span className="btn btn-primary" style={{ padding: "0 6px", fontSize: 10, lineHeight: "18px", height: 18, marginLeft: 6, display: "inline-flex", alignItems: "center", gap: 3 }} onClick={(e) => { e.stopPropagation(); onPlay(room); }}>{t('liveStd.k0090')}</span> : null}
            {safeRoomUrl ? (
              <a href={safeRoomUrl} target="_blank" rel="noopener noreferrer" onClick={(e) => e.stopPropagation()} style={{ fontSize: 11, color: "var(--fg2)", textDecoration: "none", marginLeft: 4 }} title={t('liveStd.k0089')}>{t('liveStd.k0088')}</a>
            ) : null}
            {preview ? <span className="lr-preview-tag">{t('liveRank.previewBadge')}</span> : null}
            {room.stale ? (
              <span className="lr-stale" title={t('liveRank.staleTitle', { n: age })}>
                {t('liveRank.stale', { n: age })}
              </span>
            ) : null}
          </div>
          {safeRoomUrl ? (
            <a
              className="lr-title"
              href={safeRoomUrl}
              target="_blank"
              rel="noopener noreferrer"
              title={room.title || room.room_id}
              onClick={(event) => event.stopPropagation()}
            >
              {room.title || t('liveRank.untitled')}
            </a>
          ) : (
            <span className="lr-title" title={room.title || room.room_id}>
              {room.title || t('liveRank.untitled')}
            </span>
          )}
          <div className="lr-tags">
            {tags.map((tag, index) => <Badge key={`${tag}-${index}`}>{tag}</Badge>)}
          </div>
        </div>
      </div>

      <div className="lr-value">
        <AnimatedNumber value={room.user_count} />
        {/* 首轮没有上一轮快照时，不显示 0 / — 这两个占位符，避免大数字下面挂噪音。 */}
        {((viewerDelta !== undefined && viewerDelta !== 0) ||
          (rankChange !== undefined && rankChange !== 0)) ? (
          <div className="lr-delta-row">
            {(viewerDelta !== undefined && viewerDelta !== 0) ? (
              <span
                key={`${room.room_id}-${flashKey}`}
                className={`lr-delta lr-fav ${deltaClass}`}
                title={`${viewerDelta > 0 ? '+' : ''}${exactNumber(viewerDelta)}`}
              >
                {signedCompact(viewerDelta)}
              </span>
            ) : null}
            {(rankChange !== undefined && rankChange !== 0) ? (
              <span className="lr-rank-change-wrap" title={t('liveRank.rankChange')}>
                <RankChange change={rankChange} />
              </span>
            ) : null}
          </div>
        ) : null}
      </div>

      <div className="lr-metrics">
        <span className="lr-metric" title={exactNumber(room.like_count)}>
          {t('liveRank.metrics.like')}{' '}
          <b>{showLikes ? compactNumber(room.like_count) : '—'}</b>
        </span>
        <span className="lr-metric" title={exactNumber(room.total_user)}>
          {t('liveRank.metrics.viewers')}{' '}
          <b>{showViewers ? compactNumber(room.total_user) : '—'}</b>
        </span>
        <span className="lr-metric lr-metric-optional" title={exactNumber(room.peak_session)}>
          {t('liveRank.metrics.peakSession')} <b>{compactNumber(room.peak_session)}</b>
        </span>
        <span className="lr-metric lr-metric-optional" title={exactNumber(room.peak_all)}>
          {t('liveRank.metrics.peakAll')} <b>{compactNumber(room.peak_all)}</b>
        </span>
        <span
          className="lr-metric"
          title={showLikeRate
            ? exactNumber(room.likes_per_min)
            : showLikeAvg
              ? t('liveRank.metrics.avgRateHint')
              : t('liveRank.metrics.rateHint')}
        >
          {t('liveRank.metrics.likeRate')}{' '}
          <b>{showLikeRate
            ? t('liveRank.metrics.perMin', { n: compactNumber(room.likes_per_min) })
            : showLikeAvg
              ? t('liveRank.metrics.estimatedRate', { n: compactNumber(room.likes_avg_per_min ?? 0) })
              : '—'}</b>
        </span>
        <span className="lr-metric" title={exactNumber(room.follow_count)}>
          {t('liveRank.metrics.follows')}{' '}
          <b>{showFollows ? `+${compactNumber(room.follow_count)}` : '—'}</b>
        </span>
        <span
          className="lr-metric"
          title={showGrowth
            ? exactNumber(room.viewers_per_min)
            : t('liveRank.metrics.rateHint')}
        >
          {t('liveRank.metrics.growth')}{' '}
          <b>{showGrowth
            ? t('liveRank.metrics.perMin', { n: compactNumber(room.viewers_per_min) })
            : '—'}</b>
        </span>
        <span className="lr-metric lr-metric-optional">
          {t('liveRank.metrics.started')} <b>{formatClock(room.started_at)}</b>
        </span>
        <span className="lr-metric">
          {t('liveRank.metrics.duration')}{' '}
          <b>{room.duration_s > 0 ? formatDuration(room.duration_s) : '—'}</b>
        </span>
        <button
          type="button"
          className="lr-join"
          onClick={(event) => {
            event.stopPropagation()
            onJoin(room)
          }}
          onKeyDown={(event) => event.stopPropagation()}
        >
          {t('liveRank.joinBoard')}
        </button>
      </div>

      <div className="lr-bar" aria-hidden>
        <i style={{ width: `${pct}%` }} />
      </div>
    </div>
  )
}

function CandidateRow({ room, onJoin, onPlay }: { room: RoomRow; onJoin: (room: RoomRow) => void; onPlay?: (room: RoomRow) => void }) {
  useLang()
  const age = Math.max(0, Math.round(room.age_s ?? 0))
  const preview = room.preview === true || room.quality === 'preview'
  return (
    <div
      className="lr-candidate"
      role="link"
      tabIndex={0}
      onClick={() => onPlay ? onPlay(room) : openRoom(room.url)}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          openRoom(room.url)
        }
      }}
    >
      <span className="lr-candidate-rank">#{room.rank}</span>
      <Avatar url={room.avatar} name={room.anchor_name} />
      <div className="lr-candidate-info">
        <div className="lr-candidate-name">
          {room.anchor_name || t('liveRank.anonymous')}
          {preview ? <span className="lr-preview-tag">{t('liveRank.previewBadge')}</span> : null}
          {room.stale ? (
            <span className="lr-stale" title={t('liveRank.staleTitle', { n: age })}>
              {t('liveRank.stale', { n: age })}
            </span>
          ) : null}
          {' '}<Badge tone="neutral">{t('liveRank.candidateBadge')}</Badge>
        </div>
        <div className="lr-candidate-title">{room.title || t('liveRank.untitled')}</div>
      </div>
      <span className="lr-candidate-count" title={exactNumber(room.user_count)}>
        {compactNumber(room.user_count)}
      </span>
      <button
        type="button"
        className="lr-join"
        onClick={(event) => {
          event.stopPropagation()
          onJoin(room)
        }}
        onKeyDown={(event) => event.stopPropagation()}
      >
        {t('liveRank.joinBoard')}
      </button>
    </div>
  )
}

function AutoSwitch({
  checked,
  onChange,
  compact,
}: {
  checked: boolean
  onChange: (value: boolean) => void
  compact?: boolean
}) {
  useLang()
  return (
    <label className={'lr-switch' + (compact ? ' compact' : '')}>
      <input
        type="checkbox"
        checked={checked}
        aria-label={t('liveRank.auto')}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span className="lr-switch-track" aria-hidden><span /></span>
      <span>{t('liveRank.auto')}</span>
    </label>
  )
}

function SkeletonRows() {
  useLang()
  return (
    <div className="lr-skeleton-list" aria-label={t('liveRank.board.loading')}>
      {Array.from({ length: 6 }).map((_, index) => (
        <div className="lr-skeleton" key={index}>
          <span className="lr-skel-rank" />
          <span className="lr-skel-avatar" />
          <span className="lr-skel-lines">
            <i /><i />
          </span>
          <span className="lr-skel-number" />
        </div>
      ))}
    </div>
  )
}

export default function LiveRank(props?: { embedded?: boolean }) {
  useLang()
  const pageActive = usePageActive()
  const navigate = useNavigate()
  const location = useLocation()
  // 修复：合并进「直播全能运维套件」(/plugins/live.ops.suite?tab=rank) 后 pathname 不再是 /live-rank，
  // 过去硬编码 === '/live-rank' 导致 active 恒为 false、永远不发起首轮请求并误显「自动刷新关闭」。
  const active = pageActive && (
    Boolean(props?.embedded)
    || location.pathname === '/live-rank'
    || location.pathname.startsWith('/plugins/live.ops.suite')
  )
  // 直播间 → 人气榜联动：?room_id=xxx 自动切到全量榜并高亮该房间。
  const focusRid = (new URLSearchParams(location.search).get('room_id') || '').trim()
  const focusScrolledRef = useRef('')
  const [activePlayer, setActivePlayer] = useState<{
    roomId: string
    webRid: string
    title: string
    anchorName: string
    cover: string
    streamUrl: string
    chatStreamUrl: string
  } | null>(null)

  const handlePlayRoom = async (room: RoomRow) => {
    setActivePlayer({
      roomId: room.room_id,
      webRid: room.web_rid,
      title: room.title || room.anchor_name,
      anchorName: room.anchor_name,
      cover: room.cover,
      streamUrl: '',
      chatStreamUrl: `/api/live/chat_stream?room_id=${room.room_id}&seconds=60`,
    })
    try {
      const res = await api.get<{ ok?: boolean; flv?: string; hls?: string }>(
        '/api/live/play_url',
        { room_id: room.room_id },
      )
      const stream = res.flv || res.hls || ''
      setActivePlayer((prev) =>
        prev && prev.roomId === room.room_id ? { ...prev, streamUrl: stream } : prev,
      )
    } catch (e) {
      console.error('Failed to get play url', e)
    }
  }
  const [threshold, setThreshold] = useState(() => clampThreshold(readStoredNumber(THRESHOLD_KEY, DEFAULT_THRESHOLD)))
  const [draftThreshold, setDraftThreshold] = useState(() => String(clampThreshold(readStoredNumber(THRESHOLD_KEY, DEFAULT_THRESHOLD))))
  const [intervalMs, setIntervalMs] = useState(() => {
    const value = readStoredNumber(INTERVAL_KEY, 5000)
    return [3000, 5000, 10000].includes(value) ? value : 5000
  })
  const [auto, setAuto] = useState(() => readStoredBool(AUTO_KEY, true))
  const [visible, setVisible] = useState(() => (typeof document === 'undefined' ? true : document.visibilityState === 'visible'))
  const [data, setData] = useState<TopResp | null>(null)
  const [polling, setPolling] = useState(false)
  const [pollError, setPollError] = useState<unknown>(null)
  const [manualError, setManualError] = useState<unknown>(null)
  const [nextAt, setNextAt] = useState(0)
  const [clock, setClock] = useState(() => Date.now())
  const [rankChanges, setRankChanges] = useState<Record<string, number>>({})
  const [viewerDeltas, setViewerDeltas] = useState<Record<string, number>>({})
  const [snapshotSeq, setSnapshotSeq] = useState(0)

  const seqRef = useRef(0)
  const lockTokenRef = useRef(0)
  const inFlightRef = useRef(false)
  const previousRanksRef = useRef<Record<string, number>>({})
  const previousViewersRef = useRef<Record<string, number>>({})

  useEffect(() => {
    writeStored(THRESHOLD_KEY, String(threshold))
  }, [threshold])

  useEffect(() => {
    if (!focusRid) return
    setThreshold(0)
    setDraftThreshold('0')
  }, [focusRid])

  useEffect(() => {
    if (!focusRid || !data || focusScrolledRef.current === focusRid) return
    const el = document.getElementById(`lr-row-${focusRid}`)
    if (el) {
      el.scrollIntoView({ block: 'center', behavior: 'smooth' })
      focusScrolledRef.current = focusRid
    }
  }, [data, focusRid])

  useEffect(() => {
    writeStored(INTERVAL_KEY, String(intervalMs))
  }, [intervalMs])

  useEffect(() => {
    writeStored(AUTO_KEY, auto ? 'true' : 'false')
  }, [auto])

  useEffect(() => {
    const onVisibility = () => setVisible(document.visibilityState === 'visible')
    document.addEventListener('visibilitychange', onVisibility)
    return () => document.removeEventListener('visibilitychange', onVisibility)
  }, [])

  useEffect(() => {
    if (!pageActive || !visible) return
    setClock(Date.now())
    const timer = window.setInterval(() => {
      if (document.hidden) return
      setClock(Date.now())
    }, 1000)
    return () => window.clearInterval(timer)
  }, [pageActive, visible])

  const applySnapshot = useCallback((snapshot: TopResp) => {
    const rooms = Array.isArray(snapshot.rooms) ? snapshot.rooms : []
    const candidates = Array.isArray(snapshot.candidates) ? snapshot.candidates : []
    const seen = new Set<string>()
    const nextRanks: Record<string, number> = {}
    const nextViewers: Record<string, number> = {}
    const changes: Record<string, number> = {}
    const deltas: Record<string, number> = {}

    for (const room of [...rooms, ...candidates]) {
      const id = String(room.room_id)
      if (seen.has(id)) continue
      seen.add(id)
      const rank = Number(room.rank) || 0
      const viewers = Number(room.user_count) || 0
      nextRanks[id] = rank
      nextViewers[id] = viewers
      const oldRank = previousRanksRef.current[id]
      if (oldRank !== undefined && rank > 0) changes[id] = oldRank - rank
      const oldViewers = previousViewersRef.current[id]
      if (oldViewers !== undefined) deltas[id] = viewers - oldViewers
    }

    previousRanksRef.current = nextRanks
    previousViewersRef.current = nextViewers
    setRankChanges(changes)
    setViewerDeltas(deltas)
    setSnapshotSeq((value) => value + 1)
    setData(snapshot)
  }, [])

  useEffect(() => {
    if (!visible || !active) return
    let alive = true
    let timer: number | undefined

    const run = async () => {
      if (!alive) return
      if (inFlightRef.current) {
        if (auto) timer = window.setTimeout(() => void run(), Math.min(1000, intervalMs))
        return
      }
      const token = ++lockTokenRef.current
      const seq = ++seqRef.current
      let warming = false
      inFlightRef.current = true
      setPolling(true)
      try {
        const snapshot = await api.get<TopResp>('/api/live_rank/top', {
          threshold,
          limit: 20,
        })
        if (!alive || seq !== seqRef.current) return
        warming = !snapshot.updated_at && snapshot.pool_size === 0
        applySnapshot(snapshot)
        setPollError(null)
        setManualError(null)
      } catch (error) {
        if (alive && seq === seqRef.current) setPollError(error)
      } finally {
        if (lockTokenRef.current === token) {
          inFlightRef.current = false
          setPolling(false)
          if (alive) {
            if (auto) {
              setNextAt(Date.now() + intervalMs)
              timer = window.setTimeout(() => void run(), intervalMs)
            } else if (warming) {
              // 后端第一次 feed 轮询可能还没完成，即便关闭自动刷新也要补拉一次。
              timer = window.setTimeout(() => void run(), 3000)
            } else {
              setNextAt(0)
            }
          }
        }
      }
    }

    void run()
    return () => {
      alive = false
      if (timer) window.clearTimeout(timer)
      seqRef.current += 1
      lockTokenRef.current += 1
      inFlightRef.current = false
      setPolling(false)
    }
  }, [auto, intervalMs, threshold, visible, active, applySnapshot])

  const refreshAction = useAction(async () => {
    if (inFlightRef.current) return null
    const token = ++lockTokenRef.current
    inFlightRef.current = true
    setPolling(true)
    setManualError(null)
    try {
      const snapshot = await api.post<TopResp>(
        '/api/live_rank/refresh',
        undefined,
        { threshold, limit: 20 },
        60_000,
      )
      applySnapshot(snapshot)
      setPollError(null)
      setNextAt(auto ? Date.now() + intervalMs : 0)
      return snapshot
    } catch (error) {
      setManualError(error)
      throw error
    } finally {
      if (lockTokenRef.current === token) {
        inFlightRef.current = false
        setPolling(false)
      }
    }
  })

  // 首次打开时如果只有历史快照（重启后常见），主动补一轮 feed + top 采样，
  // 让「赞速/涨速」尽快有值；只做一次，后续仍由 5s 轮询和后台 Hub 更新。
  const warmedRef = useRef(false)
  useEffect(() => {
    if (!visible || !active || !data || warmedRef.current) return
    const rows = [...(data.rooms ?? []), ...(data.candidates ?? [])]
    const needsWarm = rows.some(
      (room) =>
        room.quality !== 'preview' &&
        (room.likes_rate_ready !== true || room.viewers_rate_ready !== true),
    )
    if (!needsWarm) return
    warmedRef.current = true
    const timer = window.setTimeout(() => {
      void refreshAction.run()
    }, 800)
    return () => window.clearTimeout(timer)
  }, [visible, active, data, refreshAction])

  const applyThreshold = () => {
    const next = clampThreshold(Number(draftThreshold.trim()))
    setDraftThreshold(String(next))
    setThreshold(next)
  }

  const chooseThreshold = (value: number) => {
    const next = clampThreshold(value)
    setDraftThreshold(String(next))
    setThreshold(next)
  }

  const error = manualError ?? pollError ?? data?.status?.last_error ?? null
  const accountMissing = Boolean(
    data?.status?.account_missing ||
    (typeof error === 'string' && error.includes('\u6ca1\u6709\u53ef\u7528\u8d26\u53f7')) ||
    (error instanceof Error && error.message.includes('\u6ca1\u6709\u53ef\u7528\u8d26\u53f7')),
  )
  const lastUpdated = data ? relativeTime(data.updated_at, clock) : (polling ? t('liveStd.k0087') : t('liveRank.updated.never'))
  const candidateCount = data ? Math.max(0, data.pool_size - data.qualified_count) : 0
  const nextIn = nextAt > 0 ? Math.max(0, Math.ceil((nextAt - clock) / 1000)) : 0
  const progress = auto && nextAt > 0
    ? Math.max(0, Math.min(100, (1 - (nextAt - clock) / intervalMs) * 100))
    : 0
  const candidateMax = data?.candidates?.length
    ? Math.max(...data.candidates.map((room) => Number(room.user_count) || 0))
    : 0
  const boardSubtitle = threshold > 0
    ? t('liveRank.board.subtitle', { threshold: exactNumber(threshold) })
    : t('liveRank.board.all')
  const warmingUp = !data || (
    !data.updated_at &&
    data.pool_size === 0 &&
    !data.status?.last_error &&
    (polling || data.status?.warming_up || data.status?.fetching || !data.status?.initial_ready)
  )
  const showingCandidates = data !== null && data.qualified_count === 0
  const fullCount = data
    ? (typeof data.full_count === 'number'
        ? data.full_count
        : [...data.rooms, ...data.candidates].filter((room) => !room.preview).length)
    : 0
  const previewCount = data
    ? (typeof data.preview_count === 'number'
        ? data.preview_count
        : Math.max(0, data.pool_size - fullCount))
    : 0
  const mainRows = data ? (showingCandidates ? data.candidates : data.rooms) : []
  const mainTitle = showingCandidates
    ? t('liveRank.board.candidateTitle')
    : t('liveRank.board.title')
  const mainSubtitle = showingCandidates
    ? t('liveRank.board.candidateSubtitle', {
        threshold: exactNumber(threshold),
        n: mainRows.length,
      })
    : boardSubtitle

  return (
    <Page
      title={t('liveRank.title')}
      desc={t('liveRank.desc')}
      actions={
        <div className="lr-actions">
          <span className="lr-live-badge">
            <i className="lr-live-dot" aria-hidden />
            {t('liveRank.live')}
          </span>
          <Button
            size="sm"
            kind="primary"
            onClick={() => { void refreshAction.run() }}
            busy={refreshAction.busy}
            disabled={polling && !refreshAction.busy}
            title={t('liveRank.refresh')}
          >
            {t('liveRank.refresh')}
          </Button>
          <AutoSwitch checked={auto} onChange={setAuto} compact />
        </div>
      }
    >
      <div className="lr-page">
        <section className="lr-hero">
          <StatRow min={170}>
            <StatTile
              label={t('liveRank.summary.candidates')}
              value={data?.pool_size ?? 0}
              hint={data ? t('liveRank.summary.below', { n: candidateCount }) : undefined}
            />
            <StatTile label={t('liveRank.summary.qualified')} value={data?.qualified_count ?? 0} />
            <StatTile
              label={t('liveRank.summary.max')}
              value={data ? compactNumber(data.max_user_count) : '—'}
              hint={data ? exactNumber(data.max_user_count) : undefined}
            />
            <StatTile label={t('liveRank.summary.updated')} value={lastUpdated} />
          </StatRow>
          {data && data.pool_size > 0 ? (
            <div className="lr-quality-note" role="status">
              <span className="lr-quality-label">{t('liveRank.quality.title')}</span>
              <span className="lr-quality-pill is-full">
                {t('liveRank.quality.full', { n: exactNumber(fullCount) })}
              </span>
              <span className="lr-quality-sep" aria-hidden>·</span>
              <span className="lr-quality-pill is-preview">
                {t('liveRank.quality.preview', { n: exactNumber(previewCount) })}
              </span>
              <span className="lr-quality-hint">{t('liveRank.quality.hint')}</span>
            </div>
          ) : null}
        </section>

        <Card title={t('liveRank.controls')} subtitle={t('liveRank.thresholdHint')}>
          <div className="lr-controls">
            <div className="lr-control-block">
              <span className="lr-control-label">{t('liveRank.threshold')}</span>
              <div
                className="lr-threshold"
                onBlur={applyThreshold}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') {
                    event.preventDefault()
                    applyThreshold()
                  }
                }}
              >
                <Input
                  value={draftThreshold}
                  onChange={setDraftThreshold}
                  placeholder={String(DEFAULT_THRESHOLD)}
                  type="number"
                  style={{ width: 156, textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}
                />
                <span className="lr-unit">{t('liveRank.thresholdUnit')}</span>
              </div>
            </div>

            <div className="lr-control-block lr-presets-block">
              <span className="lr-control-label">{t('liveRank.presets')}</span>
              <div className="lr-presets">
                {PRESETS.map((value) => (
                  <button
                    type="button"
                    key={value}
                    className={'lr-chip' + (threshold === value ? ' on' : '')}
                    title={`${exactNumber(value)} ${t('liveRank.thresholdUnit')}`}
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => chooseThreshold(value)}
                  >
                    {compactNumber(value)}
                  </button>
                ))}
              </div>
            </div>

            <div className="lr-control-block">
              <span className="lr-control-label">{t('liveRank.interval')}</span>
              <Select
                value={String(intervalMs)}
                onChange={(value) => setIntervalMs(Number(value) || 5000)}
                options={INTERVAL_OPTIONS.map((option) => ({
                  value: option.value,
                  label: t(option.label),
                }))}
              />
            </div>

            <div className="lr-control-block lr-auto-block">
              <span className="lr-control-label">&nbsp;</span>
              <AutoSwitch checked={auto} onChange={setAuto} />
            </div>

            <div className="lr-poll">
              <span className={'lr-poll-dot' + (polling && auto && visible ? ' on' : '')} aria-hidden />
              <span className="lr-poll-text">
                {auto && visible && active
                  ? (polling ? t('liveRank.poll.live') : (nextAt ? t('liveRank.poll.next', { n: nextIn }) : t('liveRank.poll.live')))
                  : t('liveRank.poll.off')}
              </span>
              <span className="lr-poll-track" aria-hidden>
                <i style={{ width: `${progress}%` }} />
              </span>
            </div>
          </div>
        </Card>

        {!!error && (
          <div className="errbox lr-errorbar" role="alert">
            <div className="errbox-hd">
              <strong>{accountMissing ? t('liveStd.k0086') : t('liveRank.error')}</strong>
              <div style={{ display: 'flex', gap: 8 }}>
                {accountMissing && (
                  <Button size="sm" kind="primary" onClick={() => navigate('/user/accounts')}>
                    {t('liveStd.k0085')}
                  </Button>
                )}
                <Button
                  size="sm"
                  kind="ghost"
                  onClick={() => { void refreshAction.run() }}
                  busy={refreshAction.busy}
                >
                  {t('liveRank.retry')}
                </Button>
              </div>
            </div>
            <div className="lr-error-msg">{error instanceof Error ? error.message : String(error)}</div>
          </div>
        )}

        <Card
          className="lr-board-card lr-board-card-candidates"
          title={mainTitle}
          subtitle={mainSubtitle}
          actions={
            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              {showingCandidates && threshold > 0 && (
                <Button size="sm" kind="ghost" onClick={() => chooseThreshold(0)}>
                  {t('liveStd.k0084')}
                </Button>
              )}
              {showingCandidates && candidateMax > 0 && (
                <Button size="sm" kind="ghost" onClick={() => chooseThreshold(candidateMax)}>
                  {t('liveRank.candidates.lower', { n: exactNumber(candidateMax) })}
                </Button>
              )}
            </div>
          }
        >
          {showingCandidates && mainRows.length > 0 && (
            <div className="lr-candidate-banner" role="status">
              <span className="lr-banner-mark" aria-hidden>!</span>
              <span>
                {t('liveRank.board.candidateNotice', {
                  threshold: exactNumber(threshold),
                  n: mainRows.length,
                })}
              </span>
            </div>
          )}
          {warmingUp && !error ? (
            <div>
              <div
                role="status"
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 12,
                  padding: '10px 14px',
                  marginBottom: 12,
                  borderRadius: 8,
                  background: 'rgba(59, 130, 246, 0.08)',
                  border: '1px solid rgba(59, 130, 246, 0.25)',
                  fontSize: 13,
                  color: 'var(--fg)',
                }}
              >
                <span>
                  {t('liveStd.k0083')}
                  {data?.status?.requests ? t('liveStd.k0082', { v0: data.status.requests }) : ''}
                  {data?.pool_size ? t('liveStd.k0081', { v0: data.pool_size }) : ''}）…
                </span>
                <Button
                  size="sm"
                  kind="primary"
                  busy={refreshAction.busy}
                  onClick={() => { void refreshAction.run() }}
                >
                  {t('liveStd.k0080')}
                </Button>
              </div>
              <SkeletonRows />
            </div>
          ) : !data ? (
            <Empty label={t('liveRank.board.empty')} hint={t('liveRank.board.emptyHint')} />
          ) : mainRows.length === 0 ? (
            <Empty
              label={t('liveRank.board.empty')}
              hint={
                threshold > 0
                  ? t('liveStd.k0079', { v0: exactNumber(threshold) })
                  : t('liveRank.board.emptyHint')
              }
            />
          ) : (
            <div className="lr-list">
              {mainRows.map((room) => (
                <LeaderRow
                  key={room.room_id}
                  room={room}
                  max={data.max_user_count || 1}
                  rankChange={rankChanges[String(room.room_id)]}
                  viewerDelta={viewerDeltas[String(room.room_id)]}
                  flashKey={snapshotSeq}
                  focus={focusRid === room.room_id}
                  onJoin={(picked) => navigate(`/live?room_id=${encodeURIComponent(picked.room_id)}`)}
                />
              ))}
            </div>
          )}
        </Card>

        {data && data.qualified_count > 0 && data.candidates.length > 0 && (
          <Card
            className="lr-candidate-card"
            title={t('liveRank.candidates.title')}
            subtitle={t('liveRank.candidates.subtitle', { n: data.candidates.length })}
            actions={
              candidateMax > 0 ? (
                <Button size="sm" kind="ghost" onClick={() => chooseThreshold(candidateMax)}>
                  {t('liveRank.candidates.lower', { n: exactNumber(candidateMax) })}
                </Button>
              ) : undefined
            }
          >
            <div className="lr-candidate-list">
              {data.candidates.map((room) => (
                <CandidateRow
                  key={room.room_id}
                  room={room}
                  onJoin={(picked) => navigate(`/live?room_id=${encodeURIComponent(picked.room_id)}`)}
                  onPlay={handlePlayRoom}
                />
              ))}
            </div>
          </Card>
        )}

        <div className="lr-source-note">
          {t('liveRank.sourceNote', { n: intervalMs / 1000 })}
        </div>
      </div>

      {activePlayer && (
        <DanmakuPlayer
          src={activePlayer.streamUrl}
          isLive={true}
          poster={activePlayer.cover}
          title={`${activePlayer.anchorName} · ${activePlayer.title}`}
          chatStreamUrl={activePlayer.chatStreamUrl}
          initialMode="floating"
          onClose={() => setActivePlayer(null)}
        />
      )}
    </Page>
  )
}
