// 直播录像：独立页面（状态 / 正在录制 / 已录文件回看 / 关注主播）。
import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, getConsoleToken } from '../api'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { usePageActive } from '../app/PageActivityContext'
import { useViewMode } from '../hooks/useViewMode'
import { HelpTipPopover } from '../components/HelpTip'
import VIPCompareModal from '../components/VIPCompareModal'
import { t, useLang } from '../i18n'
import {
  Badge,
  Button,
  Card,
  Confirm,
  Empty,
  Input,
  Page,
  Select,
  Toggle,
} from '../components/ui'
import PageSettings from '../components/settings/PageSettings'
import { settingOptionLabel } from '../components/settings/shared'
import {
  StepWizardBar,
  StepWizardFooter,
  type WizardStepDef,
} from '../components/StepWizard'

type RecStep = 'env' | 'anchors' | 'active' | 'files'

type RecSession = {
  key?: string
  room_id?: string
  anchor_name?: string
  source?: string
  status?: string
  pid?: number
  uptime_s?: number
  error?: string
  restarts?: number
}

type RecStatus = {
  auto?: boolean
  running?: number
  max_concurrent?: number
  library_count?: number
  resolution?: string
  segment_s?: number
  dir?: string
  disk_free_gb?: number
  disk_warn_gb?: number
  retention_days?: number
  anchor_quota_gb?: number
  ffmpeg_ok?: boolean
  sessions?: RecSession[]
  last_error?: string
}

type RecFile = {
  path: string
  name: string
  anchor: string
  account?: string
  room_id: string
  size: number
  mtime: number
  merged?: boolean
}

type SessionGroup = {
  account?: string
  anchor?: string
  room_id?: string
  start?: number
  end?: number
  parts?: number
  size?: number
  paths?: string[]
}

type HistoryItem = {
  id: number
  anchor_id: string
  nickname?: string | null
  room_id?: string | null
  started_at: number
  ended_at?: number | null
  duration_s?: number | null
  recorded?: number
}

type LibraryItem = {
  account_id: string
  anchor_id: string
  nickname?: string | null
  room_id?: string | null
  web_rid?: string | null
  enabled?: number
  created_at?: number
  live?: boolean | null
  recording?: boolean
  session_status?: string
  followed?: boolean
}

type FollowItem = {
  account_id: string
  anchor_id: string
  nickname?: string
  avatar?: string
  web_rid?: string
  room_id?: string
  auto_record?: number
  enabled?: number
  live_status?: number | null
  last_check?: number | null
  last_live_at?: number | null
  last_error?: string | null
}

const PER_PAGE = 3

const RECORDING_STATUS_KEY: Record<string, string> = {
  starting: 'pageUi.recording.status.starting',
  recording: 'pageUi.recording.status.recording',
  stopped: 'pageUi.recording.status.stopped',
  exited: 'pageUi.recording.status.exited',
  error: 'pageUi.recording.status.error',
}

function recordingStatusLabel(status?: string): string {
  if (!status) return '—'
  const key = RECORDING_STATUS_KEY[status]
  return key ? t(key) : status
}

function fmtBytes(n: number): string {
  const v = Number(n) || 0
  if (v >= 1 << 30) return (v / (1 << 30)).toFixed(2) + ' GB'
  if (v >= 1 << 20) return (v / (1 << 20)).toFixed(1) + ' MB'
  if (v >= 1 << 10) return (v / (1 << 10)).toFixed(1) + ' KB'
  return v + ' B'
}

function fmtTime(ts?: number | null): string {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const p = (x: number) => String(x).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

function fmtUptime(s?: number): string {
  const n = Math.max(0, Math.floor(Number(s) || 0))
  const h = Math.floor(n / 3600)
  const m = Math.floor((n % 3600) / 60)
  const ss = n % 60
  return h > 0
    ? `${h}:${String(m).padStart(2, '0')}:${String(ss).padStart(2, '0')}`
    : `${String(m).padStart(2, '0')}:${String(ss).padStart(2, '0')}`
}

export default function Recordings() {
  const [lang] = useLang()
  const pageActive = usePageActive()
  const { user } = useAuth()
  const { showDetails } = useViewMode()
  const isAdmin = user?.role === 'admin'
  const isUnderVip2 = !isAdmin && (user?.vip_level ?? 0) < 2
  const [showVipModal, setShowVipModal] = useState(false)

  const { activeAccountId: accountId } = useAccount()
  const navigate = useNavigate()
  const openRoom = (rid?: string | null): void => {
    if (!rid) return
    navigate(`/live?room_id=${encodeURIComponent(rid)}`)
  }
  const [step, setStep] = useState<RecStep>('env')
  const [anchorTab, setAnchorTab] = useState<'library' | 'follow'>('library')
  const [fileTab, setFileTab] = useState<'files' | 'history'>('files')
  const [status, setStatus] = useState<RecStatus | null>(null)
  const [files, setFiles] = useState<RecFile[]>([])
  const [total, setTotal] = useState(0)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [search, setSearch] = useState('')
  const [playing, setPlaying] = useState<RecFile | null>(null)
  const [pages, setPages] = useState<Record<string, number>>({})
  const [delTarget, setDelTarget] = useState<RecFile | null>(null)
  const [sel, setSel] = useState<Set<string>>(new Set())
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [msg, setMsg] = useState('')
  const [sessions, setSessions] = useState<SessionGroup[]>([])
  const [clearAnchor, setClearAnchor] = useState<string | null>(null)
  const [rangeOpen, setRangeOpen] = useState(false)
  // 关注主播
  const [follows, setFollows] = useState<FollowItem[]>([])
  const [followInput, setFollowInput] = useState('')
  const [followType, setFollowType] = useState<'url' | 'uid'>('url')
  const [followBusy, setFollowBusy] = useState(false)
  const [followMsg, setFollowMsg] = useState('')
  const [followErr, setFollowErr] = useState('')
  const [importSource, setImportSource] = useState<'monitored' | 'rank' | 'follow_feed'>('monitored')
  const [importLimit, setImportLimit] = useState('30')
  const [history, setHistory] = useState<HistoryItem[]>([])
  // 录像库（录制白名单）
  const [library, setLibrary] = useState<LibraryItem[]>([])
  const [libInput, setLibInput] = useState('')
  const [libType, setLibType] = useState<'url' | 'uid'>('url')
  const [libErr, setLibErr] = useState('')
  const [libMsg, setLibMsg] = useState('')
  const [libBusy, setLibBusy] = useState(false)
  const [libSel, setLibSel] = useState<Set<string>>(new Set())
  const [libImportSource, setLibImportSource] = useState<'followed' | 'rank' | 'monitored'>('followed')
  const [libImportLimit, setLibImportLimit] = useState('50')

  const scope = accountId ? { account_id: accountId } : undefined

  const loadStatus = async (): Promise<void> => {
    try {
      const r = await api.get<RecStatus>('/api/live/record/status', scope)
      setStatus(r)
    } catch {
      /* 录像器未初始化 */
    }
  }

  const loadFiles = async (): Promise<void> => {
    try {
      const r = await api.get<{ total?: number; files?: RecFile[] }>(
        '/api/live/record/files', { limit: 2000 })
      setFiles(r.files ?? [])
      setTotal(r.total ?? (r.files ?? []).length)
    } catch (e) {
      setErr((e as Error)?.message || String(e))
    }
  }

  const loadFollows = async (): Promise<void> => {
    try {
      const r = await api.get<{ items?: FollowItem[] }>(
        '/api/live/follow/list', scope)
      setFollows(r.items ?? [])
    } catch {
      /* 关注管理器未初始化时忽略 */
    }
  }

  const loadHistory = async (): Promise<void> => {
    try {
      const r = await api.get<{ items?: HistoryItem[] }>(
        '/api/live/follow/history', { limit: 200, ...(scope ?? {}) })
      setHistory(r.items ?? [])
    } catch {
      /* 历史为空或管理器未初始化 */
    }
  }

  const loadSessions = async (): Promise<void> => {
    try {
      const r = await api.get<{ sessions?: SessionGroup[] }>(
        '/api/live/record/sessions', scope)
      setSessions(r.sessions ?? [])
    } catch {
      /* 无候选场次 */
    }
  }

  const loadLibrary = async (): Promise<void> => {
    try {
      const r = await api.get<{ items?: LibraryItem[] }>(
        '/api/live/library', scope)
      setLibrary(r.items ?? [])
    } catch {
      /* 录像库为空 */
    }
  }

  useEffect(() => {
    if (!pageActive) return
    let alive = true
    const tick = (): void => {
      if (!alive || document.hidden) return
      void loadStatus()
      void loadLibrary()
    }
    tick()
    void loadFiles()
    void loadFollows()
    void loadSessions()
    void loadHistory()
    const timer = window.setInterval(tick, 5000)
    const onVis = () => {
      if (alive && !document.hidden) tick()
    }
    document.addEventListener('visibilitychange', onVis)
    return () => {
      alive = false
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVis)
    }
  }, [accountId, pageActive])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return files
    return files.filter((f) =>
      `${f.anchor} ${f.name} ${f.room_id}`.toLowerCase().includes(q))
  }, [files, search])

  // 按主播分组；组内与组间都按最近日期倒序。
  const groups = useMemo(() => {
    const map = new Map<string, RecFile[]>()
    for (const f of filtered) {
      const key = f.anchor || t('liveStd.k1150')
      const arr = map.get(key) ?? []
      arr.push(f)
      map.set(key, arr)
    }
    return Array.from(map.entries())
      .map(([anchor, items]) => ({
        anchor,
        items: [...items].sort((a, b) => b.mtime - a.mtime),
      }))
      .sort((a, b) => (b.items[0]?.mtime ?? 0) - (a.items[0]?.mtime ?? 0))
  }, [filtered, lang])

  const pageOf = (anchor: string, count: number): number => {
    const maxPage = Math.max(1, Math.ceil(count / PER_PAGE))
    return Math.max(0, Math.min(maxPage - 1, pages[anchor] ?? 0))
  }

  const setPage = (anchor: string, n: number): void => {
    setPages((prev) => ({ ...prev, [anchor]: Math.max(0, n) }))
  }

  const actions = async (fn: () => Promise<unknown>): Promise<void> => {
    setBusy(true)
    setErr('')
    try {
      await fn()
      await loadStatus()
      await loadFiles()
      await loadSessions()
    } catch (e) {
      setErr((e as Error)?.message || String(e))
    } finally {
      setBusy(false)
    }
  }

  const stopOne = (rid?: string) => {
    if (!rid) return
    void actions(() => api.post('/api/live/record/stop', {
      room_ids: [rid],
      ...(accountId ? { account_id: accountId } : {}),
    }))
  }

  const startLibrary = (anchorId?: string, anchorIds?: string[]): void => {
    if (isUnderVip2) {
      setShowVipModal(true)
      return
    }
    void actions(async () => {
      setMsg('')
      const r = await api.post<{
        ok?: boolean
        stopped?: number
        message?: string
        results?: { ok?: boolean; error?: string }[]
      }>('/api/live/library/start', {
        ...(anchorIds?.length ? { anchor_ids: anchorIds }
          : anchorId ? { anchor_id: anchorId } : { all: true }),
        ...(accountId ? { account_id: accountId } : {}),
      }, undefined, 180000)
      const failed = (r.results ?? []).filter((x) => !x.ok)
      if (anchorId || anchorIds?.length) {
        setMsg(failed.length
          ? (failed[0].error || t('liveStd.k1149'))
          : t('liveStd.k1147', { v0: anchorIds?.length ? t('liveStd.k1148', { v0: anchorIds.length }) : '' }))
      } else {
        setMsg(r.ok ? t('liveStd.k1146')
          : (r.message || failed[0]?.error || t('liveStd.k1145')))
      }
      await loadLibrary()
    })
  }

  const stopLibrary = (anchorId?: string, anchorIds?: string[]): void => {
    void actions(async () => {
      setMsg('')
      const r = await api.post<{ stopped?: number }>('/api/live/library/start', {
        ...(anchorIds?.length ? { anchor_ids: anchorIds }
          : anchorId ? { anchor_id: anchorId } : { all: true }),
        stop: true,
        ...(accountId ? { account_id: accountId } : {}),
      }, undefined, 120000)
      setMsg(t('liveStd.k1144', { v0: r.stopped ?? 0 }))
      await loadLibrary()
    })
  }

  const startAll = (): void => startLibrary()
  const stopAll = (): void => stopLibrary()

  const confirmDelete = async (): Promise<void> => {
    if (!delTarget) return
    await actions(async () => {
      const r = await api.post<{ deleted?: number; blocked?: { path: string; error: string }[] }>(
        '/api/live/record/delete', { paths: [delTarget.path] })
      if (r.blocked?.length) {
        throw new Error(r.blocked[0].error || t('liveStd.k1143'))
      }
      if (playing?.path === delTarget.path) setPlaying(null)
      setSel((prev) => {
        const next = new Set(prev)
        next.delete(delTarget.path)
        return next
      })
    })
    setDelTarget(null)
  }

  const toggleSel = (path: string): void => {
    setSel((prev) => {
      const next = new Set(prev)
      if (next.has(path)) next.delete(path)
      else next.add(path)
      return next
    })
  }

  const bulkDelete = (): void => {
    if (sel.size === 0) return
    void actions(async () => {
      setMsg('')
      const r = await api.post<{ deleted?: number; freed_bytes?: number; blocked?: { path: string; error: string }[] }>(
        '/api/live/record/cleanup', { paths: Array.from(sel) })
      setSel(new Set())
      setMsg(t('liveStd.k1142', { v0: r.deleted ?? 0, v1: fmtBytes(r.freed_bytes ?? 0) }) +
        (r.blocked?.length ? t('liveStd.k1141', { v0: r.blocked.length }) : ''))
    })
  }

  const clearAnchorNow = (): void => {
    const anchor = clearAnchor
    if (!anchor) return
    void actions(async () => {
      setMsg('')
      const r = await api.post<{ deleted?: number; freed_bytes?: number }>(
        '/api/live/record/cleanup', {
          anchor,
          ...(accountId ? { account_id: accountId } : {}),
        })
      setMsg(t('liveStd.k1140', { v0: anchor, v1: r.deleted ?? 0, v2: fmtBytes(r.freed_bytes ?? 0) }))
    })
    setClearAnchor(null)
  }

  const cleanupRange = (): void => {
    const after = dateFrom ? new Date(`${dateFrom}T00:00:00`).getTime() / 1000 : undefined
    const before = dateTo ? new Date(`${dateTo}T23:59:59`).getTime() / 1000 : undefined
    if (after === undefined && before === undefined) {
      setErr(t('liveStd.k1139'))
      return
    }
    void actions(async () => {
      setMsg('')
      const r = await api.post<{ deleted?: number; freed_bytes?: number }>(
        '/api/live/record/cleanup', {
          ...(after !== undefined ? { after } : {}),
          ...(before !== undefined ? { before } : {}),
          ...(accountId ? { account_id: accountId } : {}),
        })
      setRangeOpen(false)
      setMsg(t('liveStd.k1138', { v0: r.deleted ?? 0, v1: fmtBytes(r.freed_bytes ?? 0) }))
    })
  }

  const mergeAll = (anchor?: string): void => {
    void actions(async () => {
      setMsg(anchor ? t('liveStd.k1137', { v0: anchor }) : t('liveStd.k1136'))
      const r = await api.post<{ merged?: number; results?: { ok?: boolean; anchor?: string; error?: string }[] }>(
        '/api/live/record/merge', {
          ...(anchor ? { anchor } : {}),
          ...(accountId ? { account_id: accountId } : {}),
          all: true,
        })
      const failed = (r.results ?? []).filter((x) => !x.ok)
      setMsg(t('liveStd.k1135', { v0: r.merged ?? 0 }) +
        (failed.length ? t('liveStd.k1134', { v0: failed.length, v1: failed[0].error || '' }) : ''))
    })
  }

  const addLibrary = async (): Promise<void> => {
    const raw = libInput.trim()
    if (!raw) return
    setLibBusy(true)
    setLibErr('')
    setLibMsg('')
    try {
      const r = await api.post<{ item?: LibraryItem }>(
        '/api/live/library/add', {
        ...(libType === 'uid' ? { anchor_id: raw } : { url: raw }),
        enabled: true,
        ...(accountId ? { account_id: accountId } : {}),
      }, undefined, 120000)
      setLibInput('')
      setLibMsg(t('liveStd.k1133', { v0: r.item?.nickname ? `：${r.item.nickname}` : '' }))
      await loadLibrary()
      await loadFiles()
      await loadStatus()
      await loadFollows()
    } catch (e) {
      setLibErr((e as Error)?.message || String(e))
    } finally {
      setLibBusy(false)
    }
  }

  const addFromFollow = async (f: FollowItem): Promise<void> => {
    setLibBusy(true)
    setLibErr('')
    setLibMsg('')
    try {
      const r = await api.post<{ item?: LibraryItem }>('/api/live/library/add', {
        anchor_id: f.anchor_id,
        room_id: f.room_id || '',
        nickname: f.nickname || '',
        web_rid: f.web_rid || '',
        ...(accountId ? { account_id: accountId } : {}),
      }, undefined, 120000)
      setLibMsg(t('liveStd.k1132', { v0: r.item?.nickname || f.nickname || f.anchor_id }))
      await loadLibrary()
      await loadFollows()
    } catch (e) {
      setLibErr((e as Error)?.message || String(e))
    } finally {
      setLibBusy(false)
    }
  }

  const importLibrary = async (): Promise<void> => {
    setLibBusy(true)
    setLibErr('')
    setLibMsg('')
    try {
      const r = await api.post<{ imported?: number; skipped?: number }>(
        '/api/live/library/import', {
          source: libImportSource,
          limit: Math.max(1, Math.min(200, Number(libImportLimit) || 50)),
          ...(accountId ? { account_id: accountId } : {}),
        }, undefined, 120000)
      setLibMsg(t('liveStd.k1131', { v0: r.imported ?? 0, v1: r.skipped ?? 0 }))
      await loadLibrary()
      await loadFollows()
    } catch (e) {
      setLibErr((e as Error)?.message || String(e))
    } finally {
      setLibBusy(false)
    }
  }

  const toggleLibSel = (anchorId: string): void => {
    setLibSel((prev) => {
      const next = new Set(prev)
      if (next.has(anchorId)) next.delete(anchorId)
      else next.add(anchorId)
      return next
    })
  }

  const removeLibrary = async (item: LibraryItem): Promise<void> => {
    setLibBusy(true)
    setLibErr('')
    try {
      await api.post('/api/live/library/start', {
        anchor_id: item.anchor_id,
        stop: true,
        ...(accountId ? { account_id: accountId } : {}),
      })
      await api.post('/api/live/library/remove', {
        anchor_id: item.anchor_id,
        ...(accountId ? { account_id: accountId } : {}),
      })
      setLibSel((prev) => {
        const next = new Set(prev)
        next.delete(item.anchor_id)
        return next
      })
      await loadLibrary()
      await loadStatus()
    } catch (e) {
      setLibErr((e as Error)?.message || String(e))
    } finally {
      setLibBusy(false)
    }
  }

  const importFollows = async (): Promise<void> => {
    setFollowBusy(true)
    setFollowErr('')
    setFollowMsg('')
    try {
      const r = await api.post<{
        imported?: number
        found?: number
        skipped?: number
        errors?: string[]
      }>('/api/live/follow/import', {
        source: importSource,
        limit: Math.max(1, Math.min(200, Number(importLimit) || 30)),
        auto_record: true,
        ...(accountId ? { account_id: accountId } : {}),
      })
      setFollowMsg(t('liveStd.k1130', { v0: r.imported ?? 0, v1: r.skipped ?? 0 }) +
        (r.errors?.length ? `（${r.errors[0]}）` : ''))
      await loadFollows()
    } catch (e) {
      setFollowErr((e as Error)?.message || String(e))
    } finally {
      setFollowBusy(false)
    }
  }

  const addFollow = async (): Promise<void> => {
    const raw = followInput.trim()
    if (!raw) return
    setFollowBusy(true)
    setFollowErr('')
    setFollowMsg('')
    try {
      const body = followType === 'uid'
        ? { anchor_id: raw }
        : { url: raw }
      const r = await api.post<{
        ok?: boolean
        anchor_id?: string
        check?: { live?: boolean; room_id?: string; error?: string }
      }>('/api/live/follow/add', {
        ...body,
        ...(accountId ? { account_id: accountId } : {}),
      })
      setFollowInput('')
      setFollowMsg(
        r.check?.live
          ? t('liveStd.k1129', { v0: r.check.room_id || '—' })
          : t('liveStd.k1128'),
      )
      await loadFollows()
      await loadLibrary()
    } catch (e) {
      setFollowErr((e as Error)?.message || String(e))
    } finally {
      setFollowBusy(false)
    }
  }

  const updateFollow = async (item: FollowItem, patch: Record<string, unknown>): Promise<void> => {
    setFollowBusy(true)
    setFollowErr('')
    try {
      await api.patch('/api/live/follow/update', {
        anchor_id: item.anchor_id,
        ...patch,
        ...(accountId ? { account_id: accountId } : {}),
      })
      await loadFollows()
    } catch (e) {
      setFollowErr((e as Error)?.message || String(e))
    } finally {
      setFollowBusy(false)
    }
  }

  const removeFollow = async (item: FollowItem): Promise<void> => {
    setFollowBusy(true)
    setFollowErr('')
    try {
      await api.post('/api/live/follow/remove', {
        anchor_id: item.anchor_id,
        ...(accountId ? { account_id: accountId } : {}),
      })
      await loadFollows()
    } catch (e) {
      setFollowErr((e as Error)?.message || String(e))
    } finally {
      setFollowBusy(false)
    }
  }

  const checkFollows = async (): Promise<void> => {
    setFollowBusy(true)
    setFollowErr('')
    try {
      await api.post('/api/live/follow/check', scope)
      await loadFollows()
    } catch (e) {
      setFollowErr((e as Error)?.message || String(e))
    } finally {
      setFollowBusy(false)
    }
  }

  const totalSize = useMemo(
    () => files.reduce((n, f) => n + (Number(f.size) || 0), 0),
    [files],
  )
  const token = getConsoleToken()
  const fileUrlOf = (path: string): string =>
    `/api/live/record/file?path=${encodeURIComponent(path)}` +
    (token ? `&token=${encodeURIComponent(token)}` : '')
  const playUrl = playing ? fileUrlOf(playing.path) : ''

  const wizardSteps = useMemo<WizardStepDef<RecStep>[]>(
    () => [
      {
        id: 'env',
        title: t('liveStd.k1127'),
        desc: t('liveStd.k1126'),
        done: Boolean(status?.ffmpeg_ok),
        badge: status?.ffmpeg_ok ? t('liveStd.k1125') : t('liveStd.k1124'),
      },
      {
        id: 'anchors',
        title: t('liveStd.k1123'),
        desc: t('liveStd.k1122'),
        done: library.length > 0 || follows.length > 0,
        lockReason: t('liveStd.k1121'),
        badge:
          library.length + follows.length > 0
            ? t('liveStd.k1120', { v0: library.length, v1: follows.length })
            : t('liveStd.k0231'),
      },
      {
        id: 'active',
        title: t('liveStd.k1119'),
        desc: t('liveStd.k1118'),
        unlocked:
          Boolean(status?.ffmpeg_ok) &&
          (library.length > 0 || follows.length > 0 || (status?.running ?? 0) > 0),
        done: (status?.running ?? 0) > 0 || history.length > 0,
        lockReason: t('liveStd.k1117'),
        badge: (status?.running ?? 0) > 0 ? t('liveStd.k1116', { v0: status?.running }) : t('liveStd.k0225'),
      },
      {
        id: 'files',
        title: t('liveStd.k1115'),
        desc: t('liveStd.k1114'),
        unlocked:
          files.length > 0 || history.length > 0 || (status?.library_count ?? 0) > 0,
        done: files.length > 0,
        lockReason: t('liveStd.k1113'),
        badge:
          files.length > 0
            ? t('liveStd.k1112', { v0: total })
            : history.length > 0
              ? t('liveStd.k1111', { v0: history.length })
              : t('liveStd.k1110'),
      },
    ],
    [
      status?.ffmpeg_ok,
      status?.running,
      status?.library_count,
      library.length,
      follows.length,
      history.length,
      files.length,
      total,
     lang],
  )

  const diskLow =
    status?.disk_free_gb !== undefined &&
    status?.disk_warn_gb !== undefined &&
    status.disk_free_gb <= status.disk_warn_gb

  return (
    <Page
      title={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <span>{t('liveStd.k1109')}</span>
          <HelpTipPopover
            size="sm"
            title={t('liveStd.k1108')}
            items={[
              t('liveStd.k1107'),
              t('liveStd.k1106'),
              t('liveStd.k1105'),
            ]}
          />
        </span>
      }
      actions={
        <div className="hstack">
          {showDetails && <PageSettings prefixes={['record.']} />}
          <Button
            size="sm"
            kind="ghost"
            busy={busy}
            onClick={() =>
              void actions(async () => {
                await loadFiles()
                await loadFollows()
                await loadSessions()
                await loadHistory()
                await loadLibrary()
              })
            }
          >
            {t('common.refresh')}
          </Button>
        </div>
      }
    >
      <div className="wiz-shell">
        {isUnderVip2 && (
          <div style={{
            background: 'linear-gradient(90deg, rgba(234, 88, 12, 0.08), rgba(245, 158, 11, 0.08))',
            border: '1px solid rgba(234, 88, 12, 0.25)',
            borderRadius: 8,
            padding: '10px 16px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ fontSize: 16 }}>📹</span>
              <span style={{ fontSize: 13, color: '#c2410c', fontWeight: 600 }}>
                {t('liveStd.k1104')}
              </span>
            </div>
            <button
              onClick={() => setShowVipModal(true)}
              style={{
                padding: '5px 14px',
                fontSize: 12,
                fontWeight: 600,
                background: '#ea580c',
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

        {err ? (
          <div className="muted hint" style={{ color: 'var(--bad)' }}>{err}</div>
        ) : null}

        <StepWizardBar
          steps={wizardSteps}
          activeId={step}
          onChange={setStep}
          title={t('liveStd.k1103')}
        />

        {step === 'env' && (
          <div className="wiz-panel-stage">
            <Card
              title={showDetails ? t('liveStd.k1102') : t('liveStd.k1101')}
              subtitle={showDetails ? t('liveStd.k1100') : undefined}
              actions={
                showDetails ? (
                  <Button
                    size="sm"
                    kind="ghost"
                    busy={busy}
                    onClick={() => void actions(async () => { await loadStatus() })}
                  >
                    {t('liveStd.k1099')}
                  </Button>
                ) : undefined
              }
            >
              <div className="hstack" style={{ flexWrap: 'wrap', gap: 8, marginBottom: 12 }}>
                <Badge tone={status?.ffmpeg_ok === false ? 'bad' : status?.ffmpeg_ok ? 'ok' : 'warn'}>
                  {showDetails
                    ? `FFmpeg ${status?.ffmpeg_ok === false ? t('liveStd.k1098') : status?.ffmpeg_ok ? t('liveStd.k0289') : t('liveStd.k1095')}`
                    : (status?.ffmpeg_ok === false ? t('liveStd.k1097') : status?.ffmpeg_ok ? t('liveStd.k1096') : t('liveStd.k1095'))}
                </Badge>
                <Badge tone={diskLow ? 'bad' : 'ok'}>
                  {t('liveStd.k1094')} {status?.disk_free_gb ?? '—'} GB
                  {showDetails && status?.disk_warn_gb ? t('liveStd.k1093', { v0: status.disk_warn_gb }) : ''}
                </Badge>
                <Badge tone={status?.running ? 'ok' : 'neutral'}>
                  {t('liveStd.k1031')} {status?.running ?? 0} {t('liveStd.k0628')}
                </Badge>
                <Badge tone={(status?.library_count ?? library.length) > 0 ? 'ok' : 'warn'}>
                  {t('liveStd.k1092')} {status?.library_count ?? library.length} {t('liveStd.k1091')}
                </Badge>
              </div>

              {showDetails && (
                <>
                  <div
                    style={{
                      display: 'grid',
                      gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
                      gap: 10,
                      marginBottom: 12,
                    }}
                  >
                    <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg)' }}>
                      <div className="muted hint">{t('liveStd.k1090')}</div>
                      <div style={{ fontWeight: 600, marginTop: 4 }}>
                        {t('liveStd.k1034')} {settingOptionLabel('record.resolution', status?.resolution ?? 'FULL_HD1')} {t('liveStd.k1089')} {Math.round((status?.segment_s ?? 600) / 60)} {t('liveStd.k1088')}
                      </div>
                    </div>
                    <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg)' }}>
                      <div className="muted hint">{t('liveStd.k1087')}</div>
                      <div style={{ fontWeight: 600, marginTop: 4 }}>
                        {status?.retention_days ? t('liveStd.k1086', { v0: status.retention_days }) : t('liveStd.k1085')}
                        {status?.anchor_quota_gb ? t('liveStd.k1084', { v0: status.anchor_quota_gb }) : ''}
                      </div>
                    </div>
                    <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg)' }}>
                      <div className="muted hint">{t('liveStd.k1083')}</div>
                      <div style={{ marginTop: 6 }}>
                        <Toggle
                          checked={Boolean(status?.auto)}
                          disabled
                          onChange={() => {}}
                          label={status?.auto ? t('liveStd.k1082') : t('liveStd.k1081')}
                          hint={t('liveStd.k1080')}
                        />
                      </div>
                    </div>
                  </div>

                  <div className="muted hint" style={{ wordBreak: 'break-all' }}>
                    {status?.dir ? t('liveStd.k1079', { v0: status.dir }) : t('liveStd.k1078')}
                    {status?.last_error ? t('liveStd.k1077', { v0: status.last_error }) : ''}
                  </div>
                </>
              )}
            </Card>

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint={t('liveStd.k1076')}
              readyHint={t('liveStd.k1075')}
            />
          </div>
        )}

        {step === 'anchors' && (
          <div className="wiz-panel-stage">
            <div className="subnav" role="tablist" style={{ marginBottom: 4 }}>
              {(
                [
                  ['library', t('liveStd.k1074', { v0: library.length ? ` (${library.length})` : '' })],
                  ['follow', t('liveStd.k1073', { v0: follows.length ? ` (${follows.length})` : '' })],
                ] as const
              ).map(([k, label]) => (
                <button
                  key={k}
                  role="tab"
                  aria-selected={anchorTab === k}
                  className={anchorTab === k ? 'on' : ''}
                  onClick={() => setAnchorTab(k)}
                >
                  {label}
                </button>
              ))}
            </div>

            {anchorTab === 'library' ? (
              <Card
                title={t('liveStd.k1072')}
                subtitle={t('liveStd.k1071')}
              >
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                  <div style={{ width: 150 }}>
                    <Select
                      value={libType}
                      onChange={(v) => setLibType(v as 'url' | 'uid')}
                      options={[
                        { value: 'url', label: t('liveStd.k1070') },
                        { value: 'uid', label: t('liveStd.k1052') },
                      ]}
                    />
                  </div>
                  <div style={{ flex: '1 1 320px', minWidth: 240 }}>
                    <Input
                      value={libInput}
                      onChange={setLibInput}
                      placeholder={libType === 'uid'
                        ? t('liveStd.k1069')
                        : t('liveStd.k1068')}
                    />
                  </div>
                  <Button size="sm" kind="primary" busy={libBusy}
                    disabled={!libInput.trim()} onClick={() => void addLibrary()}>
                    {t('liveStd.k1038')}
                  </Button>
                </div>
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                  <span className="muted hint">{t('liveStd.k1067')}</span>
                  <div style={{ width: 170 }}>
                    <Select
                      value={libImportSource}
                      onChange={(v) => setLibImportSource(v as 'followed' | 'rank' | 'monitored')}
                      options={[
                        { value: 'followed', label: t('liveStd.k1066') },
                        { value: 'rank', label: t('liveStd.k1048') },
                        { value: 'monitored', label: t('liveStd.k1049') },
                      ]}
                    />
                  </div>
                  <div style={{ width: 90 }}>
                    <Input value={libImportLimit} onChange={setLibImportLimit} placeholder={t('liveStd.k1065')} />
                  </div>
                  <Button size="sm" kind="default" busy={libBusy}
                    onClick={() => void importLibrary()}>
                    {t('liveStd.k1064')}
                  </Button>
                </div>
                {libErr ? (
                  <div className="muted hint" style={{ color: 'var(--bad)' }}>{libErr}</div>
                ) : null}
                {libMsg ? (
                  <div className="muted hint" style={{ color: 'var(--ok, #390)' }}>{libMsg}</div>
                ) : null}
                {library.length === 0 ? (
                  <Empty
                    label={t('liveStd.k1063')}
                    hint={t('liveStd.k1062')}
                  />
                ) : (
                  <>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                      <Button size="sm" kind="primary" busy={libBusy}
                        disabled={libSel.size === 0}
                        onClick={() => startLibrary(undefined, Array.from(libSel))}>
                        {t('liveStd.k1061')}{libSel.size})
                      </Button>
                      <Button size="sm" kind="danger" busy={libBusy}
                        disabled={libSel.size === 0}
                        onClick={() => stopLibrary(undefined, Array.from(libSel))}>
                        {t('liveStd.k1060')}{libSel.size})
                      </Button>
                      <Button size="sm" kind="ghost"
                        onClick={() => setLibSel(new Set(library.map((x) => x.anchor_id)))}>
                        {t('liveStd.k1059')}
                      </Button>
                      <Button size="sm" kind="ghost"
                        onClick={() => setLibSel(new Set())}>
                        {t('liveStd.k0108')}
                      </Button>
                    </div>
                    <div className="tablewrap scroll" style={{ maxHeight: 460, overflowY: 'auto', overflowX: 'auto' }}>
                      <table className="tbl">
                        <thead>
                          <tr>
                            <th style={{ width: 28 }} />
                            <th>{t('liveStd.k0978')}</th>
                            <th>UID</th>
                            <th>{t('liveStd.k1017')}</th>
                            <th>{t('liveStd.k1016')}</th>
                            <th className="shrink" />
                          </tr>
                        </thead>
                        <tbody>
                          {library.map((it) => (
                            <tr key={it.anchor_id}>
                              <td>
                                <input type="checkbox"
                                  checked={libSel.has(it.anchor_id)}
                                  onChange={() => toggleLibSel(it.anchor_id)} />
                              </td>
                              <td>
                                {it.nickname || '—'}{' '}
                                {it.followed ? <Badge tone="ok">{t('liveStd.k1058')}</Badge> : null}
                              </td>
                              <td><code>{it.anchor_id}</code></td>
                              <td>
                                <Badge tone={it.live ? 'ok' : 'neutral'}>
                                  {it.live === true ? t('liveStd.k0974') : it.live === false ? t('liveStd.k1015') : t('liveStd.k0042')}
                                </Badge>
                              </td>
                              <td>
                                {it.recording ? (
                                  <Badge tone="ok">{t('liveStd.k1014')}</Badge>
                                ) : (
                                  <span className="muted hint">{t('liveStd.k1013')}</span>
                                )}
                              </td>
                              <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                                {it.recording ? (
                                  <Button size="sm" kind="danger" busy={libBusy}
                                    onClick={() => stopLibrary(it.anchor_id)}>
                                    {t('liveStd.k1012')}
                                  </Button>
                                ) : (
                                  <Button size="sm" kind="primary" busy={libBusy}
                                    disabled={it.live === false}
                                    onClick={() => startLibrary(it.anchor_id)}>
                                    {t('liveStd.k1011')}
                                  </Button>
                                )}{' '}
                                <Button size="sm" kind="ghost" disabled={!it.room_id}
                                  onClick={() => openRoom(it.room_id)}>
                                  {t('liveStd.k1010')}
                                </Button>{' '}
                                <Button size="sm" kind="ghost" busy={libBusy}
                                  onClick={() => void removeLibrary(it)}>
                                  {t('liveStd.k1057')}
                                </Button>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </>
                )}
              </Card>
            ) : (
              <Card
                title={t('liveStd.k1056')}
                subtitle={t('liveStd.k1055')}
                actions={
                  <Button size="sm" kind="ghost" busy={followBusy}
                    onClick={() => void checkFollows()}>
                    {t('liveStd.k1054')}
                  </Button>
                }
              >
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                  <div style={{ width: 120 }}>
                    <Select
                      value={followType}
                      onChange={(v) => setFollowType(v as 'url' | 'uid')}
                      options={[
                        { value: 'url', label: t('liveStd.k1053') },
                        { value: 'uid', label: t('liveStd.k1052') },
                      ]}
                    />
                  </div>
                  <div style={{ flex: '1 1 280px', minWidth: 220 }}>
                    <Input
                      value={followInput}
                      onChange={setFollowInput}
                      placeholder={followType === 'uid'
                        ? t('liveStd.k1051')
                        : t('liveStd.k1050')}
                    />
                  </div>
                  <Button size="sm" kind="primary" busy={followBusy}
                    disabled={!followInput.trim()} onClick={() => void addFollow()}>
                    {t('liveStd.k1023')}
                  </Button>
                </div>
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                  <div style={{ width: 190 }}>
                    <Select
                      value={importSource}
                      onChange={(v) => setImportSource(v as 'monitored' | 'rank' | 'follow_feed')}
                      options={[
                        { value: 'monitored', label: t('liveStd.k1049') },
                        { value: 'rank', label: t('liveStd.k1048') },
                        { value: 'follow_feed', label: t('liveStd.k1047') },
                      ]}
                    />
                  </div>
                  <div style={{ width: 100 }}>
                    <Input value={importLimit} onChange={setImportLimit} placeholder={t('liveStd.k1046')} />
                  </div>
                  <Button size="sm" kind="default" busy={followBusy}
                    onClick={() => void importFollows()}>
                    {t('liveStd.k1045')}
                  </Button>
                  <span className="muted hint">{t('liveStd.k1044')}</span>
                </div>
                {followErr ? (
                  <div className="muted hint" style={{ color: 'var(--bad)' }}>{followErr}</div>
                ) : null}
                {followMsg ? (
                  <div className="muted hint" style={{ color: 'var(--ok, #390)' }}>{followMsg}</div>
                ) : null}

                {follows.length === 0 ? (
                  <Empty label={t('liveStd.k1043')} hint={t('liveStd.k1042')} />
                ) : (
                  <div className="tablewrap scroll" style={{ maxHeight: 460, overflowY: 'auto', overflowX: 'auto' }}>
                    <table className="tbl">
                      <thead>
                        <tr>
                          <th>{t('liveStd.k0978')}</th>
                          <th>UID</th>
                          <th>{t('liveStd.k0029')}</th>
                          <th>{t('liveStd.k1041')}</th>
                          <th>{t('liveStd.k1040')}</th>
                          <th>{t('liveStd.k0449')}</th>
                          <th />
                        </tr>
                      </thead>
                      <tbody>
                        {follows.map((f) => (
                          <tr key={f.anchor_id}>
                            <td>{f.nickname || '—'}</td>
                            <td><code>{f.anchor_id}</code></td>
                            <td>
                              <Badge tone={f.live_status === 1 ? 'ok' : 'neutral'}>
                                {f.live_status === 1 ? t('liveStd.k0974') : t('liveStd.k1015')}
                              </Badge>
                              {f.last_error ? (
                                <span className="muted hint" title={f.last_error}> ⚠</span>
                              ) : null}
                            </td>
                            <td className="muted">{fmtTime(f.last_check ?? null)}</td>
                            <td>
                              <Toggle
                                checked={!!f.auto_record}
                                onChange={(v) => void updateFollow(f, { auto_record: v })}
                                label=""
                              />
                            </td>
                            <td>
                              <Toggle
                                checked={!!f.enabled}
                                onChange={(v) => void updateFollow(f, { enabled: v })}
                                label=""
                              />
                            </td>
                            <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                              <Button size="sm" kind="ghost" disabled={!f.room_id}
                                onClick={() => openRoom(f.room_id)}>
                                {t('liveStd.k1010')}
                              </Button>{' '}
                              {library.some((l) => l.anchor_id === f.anchor_id) ? (
                                <Badge tone="ok">{t('liveStd.k1039')}</Badge>
                              ) : (
                                <Button size="sm" kind="default" busy={libBusy}
                                  onClick={() => void addFromFollow(f)}>
                                  {t('liveStd.k1038')}
                                </Button>
                              )}{' '}
                              <Button size="sm" kind="danger" busy={followBusy}
                                onClick={() => void removeFollow(f)}>
                                {t('liveStd.k1037')}
                              </Button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>
            )}

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint={t('liveStd.k1036')}
              readyHint={t('liveStd.k1035', { v0: library.length, v1: follows.length })}
            />
          </div>
        )}

        {step === 'active' && (
          <div className="wiz-panel-stage">
            {showDetails && (
              <div className="hstack" style={{ flexWrap: 'wrap', gap: 8 }}>
                <Badge tone={status?.running ? 'ok' : 'neutral'}>
                  {t('liveStd.k1021')} {status?.running ?? 0}/{status?.max_concurrent ?? '—'}
                </Badge>
                <Badge tone={(status?.library_count ?? library.length) > 0 ? 'ok' : 'warn'}>
                  {t('liveStd.k1025')} {status?.library_count ?? library.length}
                </Badge>
                <span className="muted hint">
                  {t('liveStd.k1034')} {settingOptionLabel('record.resolution', status?.resolution ?? 'FULL_HD1')} {t('liveStd.k1033')} {Math.round((status?.segment_s ?? 600) / 60)} {t('liveStd.k1032')} {status?.disk_free_gb ?? '—'} GB
                </span>
                {msg ? (
                  <span className="muted hint" style={{ color: 'var(--ok, #390)' }}>{msg}</span>
                ) : null}
              </div>
            )}
            {!showDetails && msg ? (
              <div className="muted hint" style={{ color: 'var(--ok, #390)' }}>{msg}</div>
            ) : null}

            <Card
              title={t('liveStd.k1031')}
              subtitle={t('liveStd.k1030', { v0: status?.running ?? 0 })}
              actions={
                <div className="hstack" style={{ gap: 6 }}>
                  <Button size="sm" kind="primary" busy={busy} onClick={() => void startAll()}>
                    {t('liveStd.k1011')}
                  </Button>
                  <Button size="sm" kind="danger" busy={busy} onClick={() => void stopAll()}>
                    {t('liveStd.k1029')}
                  </Button>
                </div>
              }
            >
              {(status?.sessions?.length ?? 0) === 0 ? (
                <Empty
                  label={t('liveStd.k1028')}
                  hint={t('liveStd.k1027')}
                />
              ) : (
                <div className="tablewrap scroll" style={{ maxHeight: 280, overflowY: 'auto', overflowX: 'auto' }}>
                  <table className="tbl">
                    <thead>
                      <tr>
                        {showDetails && <th>{t('liveStd.k0977')}</th>}
                        <th>{t('liveStd.k0978')}</th>
                        {showDetails && <th>{t('liveStd.k1026')}</th>}
                        <th>{t('liveStd.k0029')}</th>
                        <th>{t('liveStd.k0594')}</th>
                        {showDetails && <th>PID</th>}
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {status?.sessions?.map((s) => (
                        <tr key={s.key || `${s.room_id}`}>
                          {showDetails && <td><code>{s.room_id}</code></td>}
                          <td>{s.anchor_name || '—'}</td>
                          {showDetails && <td>{s.source === 'library' ? t('liveStd.k1025') : s.source === 'auto' ? t('liveStd.k1024') : s.source === 'follow' ? t('liveStd.k1023') : t('liveStd.k1022')}</td>}
                          <td>
                            <Badge tone={s.status === 'recording' ? 'ok' : 'warn'}>
                              {recordingStatusLabel(s.status)}
                            </Badge>
                          </td>
                          <td>{fmtUptime(s.uptime_s)}</td>
                          {showDetails && <td className="muted">{s.pid ?? '—'}</td>}
                          <td style={{ textAlign: 'right' }}>
                            <Button size="sm" kind="danger" busy={busy}
                              onClick={() => stopOne(s.room_id)}>
                              {t('liveStd.k0017')}
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>

            {library.length > 0 && (
              <Card
                title={t('liveStd.k1020')}
                subtitle={t('liveStd.k1019', { v0: library.length })}
                actions={
                  <Button size="sm" kind="ghost" onClick={() => setStep('anchors')}>
                    {t('liveStd.k1018')}
                  </Button>
                }
              >
                <div className="tablewrap scroll" style={{ maxHeight: 280, overflowY: 'auto', overflowX: 'auto' }}>
                  <table className="tbl">
                    <thead>
                      <tr>
                        <th>{t('liveStd.k0978')}</th>
                        <th>{t('liveStd.k1017')}</th>
                        <th>{t('liveStd.k1016')}</th>
                        <th className="shrink" />
                      </tr>
                    </thead>
                    <tbody>
                      {library.map((it) => (
                        <tr key={it.anchor_id}>
                          <td>{it.nickname || it.anchor_id}</td>
                          <td>
                            <Badge tone={it.live ? 'ok' : 'neutral'}>
                              {it.live === true ? t('liveStd.k0974') : it.live === false ? t('liveStd.k1015') : t('liveStd.k0042')}
                            </Badge>
                          </td>
                          <td>
                            {it.recording ? (
                              <Badge tone="ok">{t('liveStd.k1014')}</Badge>
                            ) : (
                              <span className="muted hint">{t('liveStd.k1013')}</span>
                            )}
                          </td>
                          <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                            {it.recording ? (
                              <Button size="sm" kind="danger" busy={libBusy}
                                onClick={() => stopLibrary(it.anchor_id)}>
                                {t('liveStd.k1012')}
                              </Button>
                            ) : (
                              <Button size="sm" kind="primary" busy={libBusy}
                                disabled={it.live === false}
                                onClick={() => startLibrary(it.anchor_id)}>
                                {t('liveStd.k1011')}
                              </Button>
                            )}{' '}
                            <Button size="sm" kind="ghost" disabled={!it.room_id}
                              onClick={() => openRoom(it.room_id)}>
                              {t('liveStd.k1010')}
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>
            )}

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint={t('liveStd.k1009')}
              readyHint={t('liveStd.k1008', { v0: status?.running ?? 0 })}
            />
          </div>
        )}

        {step === 'files' && (
          <div className="wiz-panel-stage">
            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
              <div className="subnav" role="tablist" style={{ marginBottom: 0 }}>
                {(
                  [
                    ['files', t('liveStd.k1007', { v0: total ? ` (${total})` : '' })],
                    ['history', t('liveStd.k1006', { v0: history.length ? ` (${history.length})` : '' })],
                  ] as const
                ).map(([k, label]) => (
                  <button
                    key={k}
                    role="tab"
                    aria-selected={fileTab === k}
                    className={fileTab === k ? 'on' : ''}
                    onClick={() => setFileTab(k)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <Button size="sm" kind="primary" busy={busy} onClick={() => mergeAll()}>
                {t('liveStd.k1005')}{sessions.length ? ` (${sessions.length})` : ''}
              </Button>
            </div>

            {fileTab === 'files' ? (
              <>
                {playing ? (
                  <Card
                    title={t('liveStd.k1004', { v0: playing.anchor || playing.name })}
                    subtitle={`${playing.name} · ${fmtBytes(playing.size)}`}
                    actions={
                      <div className="hstack" style={{ gap: 6 }}>
                        <a
                          className="btn btn-ghost btn-sm"
                          href={playUrl}
                          download={playing.name}
                        >
                          {t('liveStd.k1003')}
                        </a>
                        <Button size="sm" kind="ghost" onClick={() => setPlaying(null)}>
                          {t('liveStd.k0040')}
                        </Button>
                      </div>
                    }
                  >
                    <video
                      key={playUrl}
                      src={playUrl}
                      controls
                      autoPlay
                      playsInline
                      style={{
                        width: '100%',
                        maxHeight: 520,
                        objectFit: 'contain',
                        display: 'block',
                        background: '#000',
                        borderRadius: 8,
                      }}
                    />
                    {showDetails && (
                      <div className="muted hint" style={{ marginTop: 6, wordBreak: 'break-all' }}>
                        {playing.path}
                      </div>
                    )}
                  </Card>
                ) : null}

                <Card
                  title={t('liveStd.k1002')}
                  subtitle={t('liveStd.k1001', { v0: total, v1: fmtBytes(totalSize), v2: PER_PAGE })}
                  actions={
                    <div style={{ width: 260 }}>
                      <Input
                        value={search}
                        onChange={setSearch}
                        placeholder={t('liveStd.k1000')}
                      />
                    </div>
                  }
                >
                  {groups.length === 0 ? (
                    <Empty label={t('liveStd.k0999')} hint={t('liveStd.k0998')} />
                  ) : (
                    <>
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                        <Button size="sm" kind="danger" busy={busy} disabled={sel.size === 0}
                          onClick={bulkDelete}>
                          {t('liveStd.k0997')}{sel.size})
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => setRangeOpen((v) => !v)}>
                          {t('liveStd.k0996')}
                        </Button>
                        <Button size="sm" kind="default" busy={busy}
                          disabled={sessions.length === 0} onClick={() => mergeAll()}>
                          {t('liveStd.k0995')}{sessions.length})
                        </Button>
                        {msg ? <span className="muted hint" style={{ color: 'var(--ok, #390)' }}>{msg}</span> : null}
                      </div>
                      {rangeOpen ? (
                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                          <span className="muted hint">{t('liveStd.k0994')}</span>
                          <div style={{ width: 150 }}>
                            <Input type="date" value={dateFrom} onChange={setDateFrom} />
                          </div>
                          <span className="muted hint">{t('liveStd.k0993')}</span>
                          <div style={{ width: 150 }}>
                            <Input type="date" value={dateTo} onChange={setDateTo} />
                          </div>
                          <Button size="sm" kind="danger" busy={busy} onClick={cleanupRange}>
                            {t('liveStd.k0992')}
                          </Button>
                          <span className="muted hint">{t('liveStd.k0991')}</span>
                        </div>
                      ) : null}
                      <div className="scroll" style={{ maxHeight: 560, overflowY: 'auto' }}>
                        {groups.map((g) => {
                          const page = pageOf(g.anchor, g.items.length)
                          const pagesTotal = Math.max(1, Math.ceil(g.items.length / PER_PAGE))
                          const visible = g.items.slice(page * PER_PAGE, page * PER_PAGE + PER_PAGE)
                          return (
                            <div key={g.anchor} style={{ marginBottom: 14 }}>
                              <div className="hstack" style={{ gap: 8, alignItems: 'center', marginBottom: 6 }}>
                                <strong style={{ fontSize: 13 }}>{g.anchor}</strong>
                                <span className="muted hint">
                                  {g.items.length} {t('liveStd.k0990')} {fmtBytes(g.items.reduce((n, f) => n + (Number(f.size) || 0), 0))}
                                </span>
                                <span style={{ flex: '1 1 auto' }} />
                                <Button size="sm" kind="default" busy={busy}
                                  onClick={() => mergeAll(g.anchor)}>
                                  {t('liveStd.k0989')}
                                </Button>{' '}
                                <Button size="sm" kind="danger"
                                  onClick={() => setClearAnchor(g.anchor)}>
                                  {t('liveStd.k0965')}
                                </Button>{' '}
                                <Button size="sm" kind="ghost" disabled={page <= 0}
                                  onClick={() => setPage(g.anchor, page - 1)}>
                                  {t('liveStd.k0988')}
                                </Button>
                                <span className="muted hint">{page + 1}/{pagesTotal}</span>
                                <Button size="sm" kind="ghost" disabled={page >= pagesTotal - 1}
                                  onClick={() => setPage(g.anchor, page + 1)}>
                                  {t('liveStd.k0987')}
                                </Button>
                              </div>
                              <div className="tablewrap" style={{ overflowX: 'auto' }}>
                                <table className="tbl">
                                  <thead>
                                    <tr>
                                      <th style={{ width: 28 }} />
                                      <th>{t('liveStd.k0986')}</th>
                                      <th>{t('liveStd.k0977')}</th>
                                      <th>{t('liveStd.k0985')}</th>
                                      <th>{t('liveStd.k0962')}</th>
                                      <th className="shrink" />
                                    </tr>
                                  </thead>
                                  <tbody>
                                    {visible.map((f) => (
                                      <tr key={f.path}>
                                        <td>
                                          <input type="checkbox" checked={sel.has(f.path)}
                                            onChange={() => toggleSel(f.path)} />
                                        </td>
                                        <td className="muted" title={f.path}>
                                          {f.name}
                                          {f.merged ? <Badge tone="ok">{t('liveStd.k0984')}</Badge> : null}
                                          {f.account ? <div className="muted hint">{f.account}</div> : null}
                                        </td>
                                        <td><code>{f.room_id || '—'}</code></td>
                                        <td className="muted">{fmtTime(f.mtime)}</td>
                                        <td>{fmtBytes(f.size)}</td>
                                        <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                                          <Button size="sm" kind="ghost" onClick={() => setPlaying(f)}>
                                            {t('liveStd.k0983')}
                                          </Button>{' '}
                                          <a
                                            className="btn btn-ghost btn-sm"
                                            href={fileUrlOf(f.path)}
                                            download={f.name}
                                          >
                                            {t('liveStd.k0887')}
                                          </a>{' '}
                                          <Button size="sm" kind="danger" onClick={() => setDelTarget(f)}>
                                            {t('liveStd.k0503')}
                                          </Button>
                                        </td>
                                      </tr>
                                    ))}
                                  </tbody>
                                </table>
                              </div>
                            </div>
                          )
                        })}
                      </div>
                    </>
                  )}
                </Card>
              </>
            ) : (
              <Card
                title={t('liveStd.k0982')}
                subtitle={t('liveStd.k0981')}
                actions={
                  <Button size="sm" kind="ghost" onClick={() => void loadHistory()}>
                    {t('liveStd.k0625')}
                  </Button>
                }
              >
                {history.length === 0 ? (
                  <Empty label={t('liveStd.k0980')} hint={t('liveStd.k0979')} />
                ) : (
                  <div className="tablewrap scroll" style={{ maxHeight: 520, overflowY: 'auto', overflowX: 'auto' }}>
                    <table className="tbl">
                      <thead>
                        <tr>
                          <th>{t('liveStd.k0978')}</th>
                          <th>{t('liveStd.k0977')}</th>
                          <th>{t('liveStd.k0976')}</th>
                          <th>{t('liveStd.k0975')}</th>
                          <th>{t('liveStd.k0594')}</th>
                          <th>{t('liveStd.k0016')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {history.map((h) => (
                          <tr key={h.id}>
                            <td>{h.nickname || h.anchor_id}</td>
                            <td><code>{h.room_id || '—'}</code></td>
                            <td className="muted">{fmtTime(h.started_at)}</td>
                            <td className="muted">{h.ended_at ? fmtTime(h.ended_at) : t('liveStd.k0974')}</td>
                            <td>{fmtUptime(h.duration_s ?? (h.ended_at
                              ? h.ended_at - h.started_at
                              : Date.now() / 1000 - h.started_at))}</td>
                            <td>
                              <Badge tone={h.recorded ? 'ok' : 'neutral'}>
                                {h.recorded ? t('liveStd.k0973') : t('liveStd.k0972')}
                              </Badge>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>
            )}

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint={t('liveStd.k0971')}
              readyHint={t('liveStd.k0970', { v0: total, v1: fmtBytes(totalSize) })}
              finishAction={
                <Button size="sm" kind="primary" onClick={() => setStep('active')}>
                  {t('liveStd.k0969')}
                </Button>
              }
            />
          </div>
        )}
      </div>

      <Confirm
        open={!!clearAnchor}
        title={t('liveStd.k0968', { v0: clearAnchor ?? '' })}
        danger
        busy={busy}
        body={
          <div>
            <p>{t('liveStd.k0967')}</p>
            <p className="muted hint">{t('liveStd.k0966')}</p>
          </div>
        }
        confirmLabel={t('liveStd.k0965')}
        onCancel={() => setClearAnchor(null)}
        onConfirm={clearAnchorNow}
      />

      <Confirm
        open={!!delTarget}
        title={t('liveStd.k0964')}
        danger
        busy={busy}
        body={
          <div>
            <p>{t('liveStd.k0963')}</p>
            <div className="muted" style={{ wordBreak: 'break-all' }}>
              {delTarget?.path}
            </div>
            <p className="muted hint">{t('liveStd.k0962')} {fmtBytes(delTarget?.size ?? 0)}</p>
          </div>
        }
        confirmLabel={t('liveStd.k0961')}
        onCancel={() => setDelTarget(null)}
        onConfirm={() => void confirmDelete()}
      />

      <VIPCompareModal
        isOpen={showVipModal}
        currentTier={user?.vip_level ?? 0}
        onClose={() => setShowVipModal(false)}
      />
    </Page>
  )
}
