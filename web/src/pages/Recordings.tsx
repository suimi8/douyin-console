// 直播录像：独立页面（状态 / 正在录制 / 已录文件回看 / 关注主播）。
import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, getConsoleToken } from '../api'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { useViewMode, SimpleGuideBox } from '../hooks/useViewMode'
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
import {
  StepStageBanner,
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
  useLang()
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
    let alive = true
    const tick = (): void => {
      if (alive) {
        void loadStatus()
        void loadLibrary()
      }
    }
    tick()
    void loadFiles()
    void loadFollows()
    void loadSessions()
    void loadHistory()
    void loadLibrary()
    const timer = window.setInterval(tick, 5000)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [accountId])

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
      const key = f.anchor || '未命名主播'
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
  }, [filtered])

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
          ? (failed[0].error || '未开始录制')
          : `已开始录制${anchorIds?.length ? ` ${anchorIds.length} 个` : ''}`)
      } else {
        setMsg(r.ok ? '已开始录制（录像库在播主播）'
          : (r.message || failed[0]?.error || '录像库中没有正在直播的房间'))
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
      setMsg(`已停止 ${r.stopped ?? 0} 路录制`)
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
        throw new Error(r.blocked[0].error || '删除失败')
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
      setMsg(`已删除 ${r.deleted ?? 0} 个文件，释放 ${fmtBytes(r.freed_bytes ?? 0)}` +
        (r.blocked?.length ? `（${r.blocked.length} 个被跳过）` : ''))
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
      setMsg(`已清空「${anchor}」：${r.deleted ?? 0} 个文件，释放 ${fmtBytes(r.freed_bytes ?? 0)}`)
    })
    setClearAnchor(null)
  }

  const cleanupRange = (): void => {
    const after = dateFrom ? new Date(`${dateFrom}T00:00:00`).getTime() / 1000 : undefined
    const before = dateTo ? new Date(`${dateTo}T23:59:59`).getTime() / 1000 : undefined
    if (after === undefined && before === undefined) {
      setErr('请至少选择一个日期')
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
      setMsg(`区间清理完成：${r.deleted ?? 0} 个文件，释放 ${fmtBytes(r.freed_bytes ?? 0)}`)
    })
  }

  const mergeAll = (anchor?: string): void => {
    void actions(async () => {
      setMsg(anchor ? `正在合成「${anchor}」…` : '正在合成全部场次…')
      const r = await api.post<{ merged?: number; results?: { ok?: boolean; anchor?: string; error?: string }[] }>(
        '/api/live/record/merge', {
          ...(anchor ? { anchor } : {}),
          ...(accountId ? { account_id: accountId } : {}),
          all: true,
        })
      const failed = (r.results ?? []).filter((x) => !x.ok)
      setMsg(`成片完成：${r.merged ?? 0} 个场次` +
        (failed.length ? `，失败 ${failed.length} 个：${failed[0].error || ''}` : ''))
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
      setLibMsg(`已加入录像库${r.item?.nickname ? `：${r.item.nickname}` : ''}；点「开始录制」才会录`)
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
      setLibMsg(`已加入录像库：${r.item?.nickname || f.nickname || f.anchor_id}；点「开始录制」才会录`)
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
      setLibMsg(`已导入录像库：新增 ${r.imported ?? 0} 个，跳过 ${r.skipped ?? 0} 个`)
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
      setFollowMsg(`导入完成：新增 ${r.imported ?? 0} 个，跳过 ${r.skipped ?? 0} 个` +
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
          ? `已关注，正在直播（房间 ${r.check.room_id || '—'}）；要录像请加入录像库`
          : '已关注；开播后会检测到，要录像请在「录像库」添加',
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
        title: '检查环境与录制配置',
        desc: '核验 FFmpeg 可用性、磁盘剩余空间、画质分段与自动录制参数',
        done: Boolean(status?.ffmpeg_ok),
        badge: status?.ffmpeg_ok ? 'FFmpeg 就绪' : '需检查',
      },
      {
        id: 'anchors',
        title: '添加待录主播 / 关注列表',
        desc: '将待录主播加入录像库白名单，或关注主播实现开播检测',
        done: library.length > 0 || follows.length > 0,
        lockReason: '请先在第 1 步确认本机录制环境（FFmpeg / 磁盘）就绪',
        badge:
          library.length + follows.length > 0
            ? `库 ${library.length} / 关注 ${follows.length}`
            : '待添加',
      },
      {
        id: 'active',
        title: '正在录制与任务调度',
        desc: '启动或停止在播主播的录制任务，实时监控进程与录制时长',
        unlocked:
          Boolean(status?.ffmpeg_ok) &&
          (library.length > 0 || follows.length > 0 || (status?.running ?? 0) > 0),
        done: (status?.running ?? 0) > 0 || history.length > 0,
        lockReason: '请先在第 2 步添加至少 1 位需要录制的主播',
        badge: (status?.running ?? 0) > 0 ? `录制中 ${status?.running}` : '待启动',
      },
      {
        id: 'files',
        title: '已录视频回看与合片下载',
        desc: '按主播分组回看录像、一键成片、下载/清理及查看开播历史',
        unlocked:
          files.length > 0 || history.length > 0 || (status?.library_count ?? 0) > 0,
        done: files.length > 0,
        lockReason: '暂无已录视频，请先在前序步骤完成主播添加并开始录制',
        badge:
          files.length > 0
            ? `${total} 文件`
            : history.length > 0
              ? `${history.length} 历史`
              : '暂无文件',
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
    ],
  )

  const diskLow =
    status?.disk_free_gb !== undefined &&
    status?.disk_warn_gb !== undefined &&
    status.disk_free_gb <= status.disk_warn_gb

  return (
    <Page
      title="直播录像"
      desc={showDetails ? '原画 + 声音，10 分钟分段；按步骤完成环境检查、主播配置、任务调度与回看合片' : '按步骤添加想录制的主播，一键开始录屏并随时回看或下载'}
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
                【VIP2 机构专属特权】直播流长时间录像与回放保存为 VIP2 专业机构工作室（及企业旗舰版）专属特权。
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
              升级会员解锁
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
          title="直播自动录制操作向导"
        />

        {step === 'env' && (
          <div className="wiz-panel-stage">
            <SimpleGuideBox
              step={1}
              title="确认录屏功能可用"
              summary="看到下方显示「录屏就绪」后，点「下一步」去添加你要录制的主播即可。"
            />
            {showDetails && (
              <StepStageBanner
                stepNumber={1}
                title="检查环境与录制配置"
                subtitle="确认本机 FFmpeg 就绪、磁盘剩余空间充足，并核对画质、分段时长与自动录制策略"
                actions={
                  <>
                    <PageSettings prefixes={['record.']} />
                    <Button
                      size="sm"
                      kind="ghost"
                      busy={busy}
                      onClick={() => void actions(async () => { await loadStatus() })}
                    >
                      重新检测环境
                    </Button>
                  </>
                }
              />
            )}

            <Card
              title={showDetails ? '本机录制环境与策略总览' : '录屏状态概览'}
              subtitle={showDetails ? '画质、分段时长、保留天数与自动录制开关可在右上角「参数设置」中调整' : undefined}
            >
              <div className="hstack" style={{ flexWrap: 'wrap', gap: 8, marginBottom: 12 }}>
                <Badge tone={status?.ffmpeg_ok === false ? 'bad' : status?.ffmpeg_ok ? 'ok' : 'warn'}>
                  {showDetails
                    ? `FFmpeg ${status?.ffmpeg_ok === false ? '缺失（无法录制）' : status?.ffmpeg_ok ? '已就绪' : '检测中'}`
                    : (status?.ffmpeg_ok === false ? '录屏组件未就绪' : status?.ffmpeg_ok ? '🟢 录屏服务已就绪' : '检测中')}
                </Badge>
                <Badge tone={diskLow ? 'bad' : 'ok'}>
                  剩余空间 {status?.disk_free_gb ?? '—'} GB
                  {showDetails && status?.disk_warn_gb ? `（告警阈值 ${status.disk_warn_gb} GB）` : ''}
                </Badge>
                <Badge tone={status?.running ? 'ok' : 'neutral'}>
                  正在录制 {status?.running ?? 0} 路
                </Badge>
                <Badge tone={(status?.library_count ?? library.length) > 0 ? 'ok' : 'warn'}>
                  已加主播 {status?.library_count ?? library.length} 位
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
                      <div className="muted hint">目标画质与分段</div>
                      <div style={{ fontWeight: 600, marginTop: 4 }}>
                        原画 {status?.resolution ?? 'FULL_HD1'} · 每 {Math.round((status?.segment_s ?? 600) / 60)} 分钟分段
                      </div>
                    </div>
                    <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg)' }}>
                      <div className="muted hint">保留周期与单主播配额</div>
                      <div style={{ fontWeight: 600, marginTop: 4 }}>
                        {status?.retention_days ? `保留 ${status.retention_days} 天` : '永久保留'}
                        {status?.anchor_quota_gb ? ` · 上限 ${status.anchor_quota_gb} GB/主播` : ''}
                      </div>
                    </div>
                    <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg)' }}>
                      <div className="muted hint">自动录制策略</div>
                      <div style={{ marginTop: 6 }}>
                        <Toggle
                          checked={Boolean(status?.auto)}
                          disabled
                          onChange={() => {}}
                          label={status?.auto ? '已开启自动录制' : '手动 / 录像库白名单触发'}
                          hint="通过上方「设置 (record.*)」调整"
                        />
                      </div>
                    </div>
                  </div>

                  <div className="muted hint" style={{ wordBreak: 'break-all' }}>
                    {status?.dir ? `保存目录：${status.dir}` : '保存目录：默认本地录像目录'}
                    {status?.last_error ? ` · 最近错误：${status.last_error}` : ''}
                  </div>
                </>
              )}
            </Card>

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint="请先确保本机 FFmpeg 可用后再进入下一步"
              readyHint="FFmpeg 与磁盘环境已就绪，可进入第 2 步添加待录主播"
            />
          </div>
        )}

        {step === 'anchors' && (
          <div className="wiz-panel-stage">
            <SimpleGuideBox
              step={2}
              title="添加你要录制的主播"
              summary="粘贴主播的直播间链接加入录像库，或从关注/人气榜一键导入；加完后点下一步即可开始录制。"
            />
            <StepStageBanner
              stepNumber={2}
              title="添加待录主播 / 关注列表"
              subtitle="把需要录制的主播加入「录像库白名单」，或维护「关注主播」实现开播检测与自动加监控"
              actions={
                <div className="subnav" role="tablist" style={{ marginBottom: 0 }}>
                  {(
                    [
                      ['library', `录像库白名单${library.length ? ` (${library.length})` : ''}`],
                      ['follow', `关注主播${follows.length ? ` (${follows.length})` : ''}`],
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
              }
            />

            {anchorTab === 'library' ? (
              <Card
                title="录像库（录制白名单）"
                subtitle="只有手动加入这里的直播间才会录像；关注/监控只负责开播检测与采集"
              >
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                  <div style={{ width: 150 }}>
                    <Select
                      value={libType}
                      onChange={(v) => setLibType(v as 'url' | 'uid')}
                      options={[
                        { value: 'url', label: '链接 / room_id' },
                        { value: 'uid', label: '主播 UID' },
                      ]}
                    />
                  </div>
                  <div style={{ flex: '1 1 320px', minWidth: 240 }}>
                    <Input
                      value={libInput}
                      onChange={setLibInput}
                      placeholder={libType === 'uid'
                        ? '主播 UID，例如 3892686238517535'
                        : '直播间链接或 room_id'}
                    />
                  </div>
                  <Button size="sm" kind="primary" busy={libBusy}
                    disabled={!libInput.trim()} onClick={() => void addLibrary()}>
                    加入录像库
                  </Button>
                </div>
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                  <span className="muted hint">批量导入：</span>
                  <div style={{ width: 170 }}>
                    <Select
                      value={libImportSource}
                      onChange={(v) => setLibImportSource(v as 'followed' | 'rank' | 'monitored')}
                      options={[
                        { value: 'followed', label: '从关注主播导入' },
                        { value: 'rank', label: '从人气榜导入' },
                        { value: 'monitored', label: '从监控房间导入' },
                      ]}
                    />
                  </div>
                  <div style={{ width: 90 }}>
                    <Input value={libImportLimit} onChange={setLibImportLimit} placeholder="数量" />
                  </div>
                  <Button size="sm" kind="default" busy={libBusy}
                    onClick={() => void importLibrary()}>
                    导入到录像库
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
                    label="录像库为空"
                    hint="先加入要录的主播；加入后点「开始录制」才会录像"
                  />
                ) : (
                  <>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                      <Button size="sm" kind="primary" busy={libBusy}
                        disabled={libSel.size === 0}
                        onClick={() => startLibrary(undefined, Array.from(libSel))}>
                        ▶ 开始录制已选 ({libSel.size})
                      </Button>
                      <Button size="sm" kind="danger" busy={libBusy}
                        disabled={libSel.size === 0}
                        onClick={() => stopLibrary(undefined, Array.from(libSel))}>
                        ■ 停止已选 ({libSel.size})
                      </Button>
                      <Button size="sm" kind="ghost"
                        onClick={() => setLibSel(new Set(library.map((x) => x.anchor_id)))}>
                        全选
                      </Button>
                      <Button size="sm" kind="ghost"
                        onClick={() => setLibSel(new Set())}>
                        清空选择
                      </Button>
                    </div>
                    <div className="scroll" style={{ maxHeight: 460, overflowY: 'auto' }}>
                      <table className="table" style={{ width: '100%' }}>
                        <thead>
                          <tr>
                            <th style={{ width: 28 }} />
                            <th>主播</th>
                            <th>UID</th>
                            <th>直播状态</th>
                            <th>录像状态</th>
                            <th style={{ width: 260 }} />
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
                                {it.followed ? <Badge tone="ok">已关注</Badge> : null}
                              </td>
                              <td><code>{it.anchor_id}</code></td>
                              <td>
                                <Badge tone={it.live ? 'ok' : 'neutral'}>
                                  {it.live === true ? '直播中' : it.live === false ? '未开播' : '未知'}
                                </Badge>
                              </td>
                              <td>
                                {it.recording ? (
                                  <Badge tone="ok">录像中</Badge>
                                ) : (
                                  <span className="muted hint">未录制</span>
                                )}
                              </td>
                              <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                                {it.recording ? (
                                  <Button size="sm" kind="danger" busy={libBusy}
                                    onClick={() => stopLibrary(it.anchor_id)}>
                                    ■ 停止
                                  </Button>
                                ) : (
                                  <Button size="sm" kind="primary" busy={libBusy}
                                    disabled={it.live === false}
                                    onClick={() => startLibrary(it.anchor_id)}>
                                    ▶ 开始录制
                                  </Button>
                                )}{' '}
                                <Button size="sm" kind="ghost" disabled={!it.room_id}
                                  onClick={() => openRoom(it.room_id)}>
                                  直播间
                                </Button>{' '}
                                <Button size="sm" kind="ghost" busy={libBusy}
                                  onClick={() => void removeLibrary(it)}>
                                  移出录像库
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
                title="关注主播（开播检测 + 加入监控）"
                subtitle="关注只负责开播检测，不会录像；要录像请先把主播加入「录像库」"
                actions={
                  <Button size="sm" kind="ghost" busy={followBusy}
                    onClick={() => void checkFollows()}>
                    立即检查
                  </Button>
                }
              >
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                  <div style={{ width: 120 }}>
                    <Select
                      value={followType}
                      onChange={(v) => setFollowType(v as 'url' | 'uid')}
                      options={[
                        { value: 'url', label: '直播间链接/room_id' },
                        { value: 'uid', label: '主播 UID' },
                      ]}
                    />
                  </div>
                  <div style={{ flex: '1 1 280px', minWidth: 220 }}>
                    <Input
                      value={followInput}
                      onChange={setFollowInput}
                      placeholder={followType === 'uid'
                        ? '主播 UID，例如 4182955792017351'
                        : 'https://live.douyin.com/xxxx 或 19 位 room_id'}
                    />
                  </div>
                  <Button size="sm" kind="primary" busy={followBusy}
                    disabled={!followInput.trim()} onClick={() => void addFollow()}>
                    关注
                  </Button>
                </div>
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                  <div style={{ width: 190 }}>
                    <Select
                      value={importSource}
                      onChange={(v) => setImportSource(v as 'monitored' | 'rank' | 'follow_feed')}
                      options={[
                        { value: 'monitored', label: '从监控房间导入' },
                        { value: 'rank', label: '从人气榜导入' },
                        { value: 'follow_feed', label: '从抖音关注导入' },
                      ]}
                    />
                  </div>
                  <div style={{ width: 100 }}>
                    <Input value={importLimit} onChange={setImportLimit} placeholder="最多导入数" />
                  </div>
                  <Button size="sm" kind="default" busy={followBusy}
                    onClick={() => void importFollows()}>
                    批量导入关注
                  </Button>
                  <span className="muted hint">（自动跳过已关注；导入后开播即自动录制）</span>
                </div>
                {followErr ? (
                  <div className="muted hint" style={{ color: 'var(--bad)' }}>{followErr}</div>
                ) : null}
                {followMsg ? (
                  <div className="muted hint" style={{ color: 'var(--ok, #390)' }}>{followMsg}</div>
                ) : null}

                {follows.length === 0 ? (
                  <Empty label="还没有关注主播" hint="填入直播间链接或主播 UID，开播后会自动录制" />
                ) : (
                  <div className="scroll" style={{ maxHeight: 460, overflowY: 'auto' }}>
                    <table className="table" style={{ width: '100%' }}>
                      <thead>
                        <tr>
                          <th>主播</th>
                          <th>UID</th>
                          <th>状态</th>
                          <th>最近检查</th>
                          <th>开播加监控</th>
                          <th>启用</th>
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
                                {f.live_status === 1 ? '直播中' : '未开播'}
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
                                直播间
                              </Button>{' '}
                              {library.some((l) => l.anchor_id === f.anchor_id) ? (
                                <Badge tone="ok">已入录像库</Badge>
                              ) : (
                                <Button size="sm" kind="default" busy={libBusy}
                                  onClick={() => void addFromFollow(f)}>
                                  加入录像库
                                </Button>
                              )}{' '}
                              <Button size="sm" kind="danger" busy={followBusy}
                                onClick={() => void removeFollow(f)}>
                                取消关注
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
              pendingHint="请先添加至少 1 位待录主播到录像库或关注列表"
              readyHint={`已添加 ${library.length} 位录像库主播、${follows.length} 位关注主播，可进入第 3 步开始录制`}
            />
          </div>
        )}

        {step === 'active' && (
          <div className="wiz-panel-stage">
            <SimpleGuideBox
              step={3}
              title="一键开始或停止录制"
              summary="点击「▶ 开始录制」即可录下在播主播的原画视频，录制满 10 分钟会自动保存一段，随时可停止。"
            />
            <StepStageBanner
              stepNumber={3}
              title="正在录制与任务调度"
              subtitle={showDetails ? '一键启停录像库在播主播，实时监控 FFmpeg 进程状态、来源与录制时长' : '一键启停主播录制，实时查看录制状态'}
              actions={
                <>
                  <Button size="sm" kind="primary" busy={busy} onClick={() => void startAll()}>
                    ▶ 开始录制
                  </Button>
                  <Button size="sm" kind="danger" busy={busy} onClick={() => void stopAll()}>
                    ■ 停止全部
                  </Button>
                </>
              }
            />

            {showDetails && (
              <div className="hstack" style={{ flexWrap: 'wrap', gap: 8 }}>
                <Badge tone={status?.running ? 'ok' : 'neutral'}>
                  录制中 {status?.running ?? 0}/{status?.max_concurrent ?? '—'}
                </Badge>
                <Badge tone={(status?.library_count ?? library.length) > 0 ? 'ok' : 'warn'}>
                  录像库 {status?.library_count ?? library.length}
                </Badge>
                <span className="muted hint">
                  原画 {status?.resolution ?? 'FULL_HD1'} · 分段 {Math.round((status?.segment_s ?? 600) / 60)} 分钟 · 磁盘剩余 {status?.disk_free_gb ?? '—'} GB
                </span>
                {msg ? (
                  <span className="muted hint" style={{ color: 'var(--ok, #390)' }}>{msg}</span>
                ) : null}
              </div>
            )}
            {!showDetails && msg ? (
              <div className="muted hint" style={{ color: 'var(--ok, #390)' }}>{msg}</div>
            ) : null}

            <Card title="正在录制" subtitle={`${status?.running ?? 0} 路`}>
              {(status?.sessions?.length ?? 0) === 0 ? (
                <Empty
                  label="当前没有录像任务"
                  hint="点击上方「▶ 开始录制」启动录像库中正在直播的主播"
                />
              ) : (
                <div className="scroll" style={{ maxHeight: 280, overflowY: 'auto' }}>
                  <table className="table" style={{ width: '100%' }}>
                    <thead>
                      <tr>
                        {showDetails && <th>房间</th>}
                        <th>主播</th>
                        {showDetails && <th>来源</th>}
                        <th>状态</th>
                        <th>时长</th>
                        {showDetails && <th>PID</th>}
                        <th />
                      </tr>
                    </thead>
                    <tbody>
                      {status?.sessions?.map((s) => (
                        <tr key={s.key || `${s.room_id}`}>
                          {showDetails && <td><code>{s.room_id}</code></td>}
                          <td>{s.anchor_name || '—'}</td>
                          {showDetails && <td>{s.source === 'library' ? '录像库' : s.source === 'auto' ? '自动' : s.source === 'follow' ? '关注' : '手动'}</td>}
                          <td>
                            <Badge tone={s.status === 'recording' ? 'ok' : 'warn'}>
                              {s.status === 'recording' ? '录制中' : s.status}
                            </Badge>
                          </td>
                          <td>{fmtUptime(s.uptime_s)}</td>
                          {showDetails && <td className="muted">{s.pid ?? '—'}</td>}
                          <td style={{ textAlign: 'right' }}>
                            <Button size="sm" kind="danger" busy={busy}
                              onClick={() => stopOne(s.room_id)}>
                              停止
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
                title="录像库主播快捷调度"
                subtitle={`共 ${library.length} 位白名单主播，可按单主播单独启停录制`}
                actions={
                  <Button size="sm" kind="ghost" onClick={() => setStep('anchors')}>
                    管理主播名单
                  </Button>
                }
              >
                <div className="scroll" style={{ maxHeight: 280, overflowY: 'auto' }}>
                  <table className="table" style={{ width: '100%' }}>
                    <thead>
                      <tr>
                        <th>主播</th>
                        <th>直播状态</th>
                        <th>录像状态</th>
                        <th style={{ width: 200 }} />
                      </tr>
                    </thead>
                    <tbody>
                      {library.map((it) => (
                        <tr key={it.anchor_id}>
                          <td>{it.nickname || it.anchor_id}</td>
                          <td>
                            <Badge tone={it.live ? 'ok' : 'neutral'}>
                              {it.live === true ? '直播中' : it.live === false ? '未开播' : '未知'}
                            </Badge>
                          </td>
                          <td>
                            {it.recording ? (
                              <Badge tone="ok">录像中</Badge>
                            ) : (
                              <span className="muted hint">未录制</span>
                            )}
                          </td>
                          <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                            {it.recording ? (
                              <Button size="sm" kind="danger" busy={libBusy}
                                onClick={() => stopLibrary(it.anchor_id)}>
                                ■ 停止
                              </Button>
                            ) : (
                              <Button size="sm" kind="primary" busy={libBusy}
                                disabled={it.live === false}
                                onClick={() => startLibrary(it.anchor_id)}>
                                ▶ 开始录制
                              </Button>
                            )}{' '}
                            <Button size="sm" kind="ghost" disabled={!it.room_id}
                              onClick={() => openRoom(it.room_id)}>
                              直播间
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
              pendingHint="点击上方「▶ 开始录制」启动录像任务，录制产生分段文件后可在第 4 步回看"
              readyHint={`录制调度已激活（当前 ${status?.running ?? 0} 路运行中），可前往第 4 步回看与合片下载`}
            />
          </div>
        )}

        {step === 'files' && (
          <div className="wiz-panel-stage">
            <SimpleGuideBox
              step={4}
              title="在线回看、合成成片与下载"
              summary="点「▶ 回看」可以直接在线播放，点「下载」保存到本机，点「成片」可把多段录像合并为整场视频。"
            />
            <StepStageBanner
              stepNumber={4}
              title="已录视频回看与合片下载"
              subtitle="按主播分组回看分段视频、一键合成整场成片、批量下载/清理录像，以及查看开播时间线"
              actions={
                <>
                  <div className="subnav" role="tablist" style={{ marginBottom: 0 }}>
                    {(
                      [
                        ['files', `录像文件${total ? ` (${total})` : ''}`],
                        ['history', `开播历史${history.length ? ` (${history.length})` : ''}`],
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
                    ✂ 一键成片{sessions.length ? ` (${sessions.length})` : ''}
                  </Button>
                </>
              }
            />

            {fileTab === 'files' ? (
              <>
                {playing ? (
                  <Card
                    title={`回看 · ${playing.anchor || playing.name}`}
                    subtitle={`${playing.name} · ${fmtBytes(playing.size)}`}
                    actions={
                      <div className="hstack" style={{ gap: 6 }}>
                        <a
                          className="btn btn-ghost btn-sm"
                          href={playUrl}
                          download={playing.name}
                        >
                          ⬇ 下载
                        </a>
                        <Button size="sm" kind="ghost" onClick={() => setPlaying(null)}>
                          关闭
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
                      style={{ width: '100%', maxHeight: 520, background: '#000', borderRadius: 8 }}
                    />
                    {showDetails && (
                      <div className="muted hint" style={{ marginTop: 6, wordBreak: 'break-all' }}>
                        {playing.path}
                      </div>
                    )}
                  </Card>
                ) : null}

                <Card
                  title="录像文件"
                  subtitle={`共 ${total} 个 · 当前列表 ${fmtBytes(totalSize)} · 每个主播每页 ${PER_PAGE} 条`}
                  actions={
                    <div style={{ width: 260 }}>
                      <Input
                        value={search}
                        onChange={setSearch}
                        placeholder="搜索主播名 / 房间号 / 文件名"
                      />
                    </div>
                  }
                >
                  {groups.length === 0 ? (
                    <Empty label="还没有录像文件" hint="录制开始 10 分钟后会出现第一个分段文件" />
                  ) : (
                    <>
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                        <Button size="sm" kind="danger" busy={busy} disabled={sel.size === 0}
                          onClick={bulkDelete}>
                          删除已选 ({sel.size})
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => setRangeOpen((v) => !v)}>
                          按日期区间清理
                        </Button>
                        <Button size="sm" kind="default" busy={busy}
                          disabled={sessions.length === 0} onClick={() => mergeAll()}>
                          ✂ 合并全部场次 ({sessions.length})
                        </Button>
                        {msg ? <span className="muted hint" style={{ color: 'var(--ok, #390)' }}>{msg}</span> : null}
                      </div>
                      {rangeOpen ? (
                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                          <span className="muted hint">从</span>
                          <div style={{ width: 150 }}>
                            <Input type="date" value={dateFrom} onChange={setDateFrom} />
                          </div>
                          <span className="muted hint">到</span>
                          <div style={{ width: 150 }}>
                            <Input type="date" value={dateTo} onChange={setDateTo} />
                          </div>
                          <Button size="sm" kind="danger" busy={busy} onClick={cleanupRange}>
                            清理该区间
                          </Button>
                          <span className="muted hint">（含未结束的当前分段会跳过）</span>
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
                                  {g.items.length} 个文件 · {fmtBytes(g.items.reduce((n, f) => n + (Number(f.size) || 0), 0))}
                                </span>
                                <span style={{ flex: '1 1 auto' }} />
                                <Button size="sm" kind="default" busy={busy}
                                  onClick={() => mergeAll(g.anchor)}>
                                  成片
                                </Button>{' '}
                                <Button size="sm" kind="danger"
                                  onClick={() => setClearAnchor(g.anchor)}>
                                  清空
                                </Button>{' '}
                                <Button size="sm" kind="ghost" disabled={page <= 0}
                                  onClick={() => setPage(g.anchor, page - 1)}>
                                  上一页
                                </Button>
                                <span className="muted hint">{page + 1}/{pagesTotal}</span>
                                <Button size="sm" kind="ghost" disabled={page >= pagesTotal - 1}
                                  onClick={() => setPage(g.anchor, page + 1)}>
                                  下一页
                                </Button>
                              </div>
                              <table className="table" style={{ width: '100%' }}>
                                <thead>
                                  <tr>
                                    <th style={{ width: 28 }} />
                                    <th>文件</th>
                                    <th>房间</th>
                                    <th>时间</th>
                                    <th>大小</th>
                                    <th style={{ width: 200 }} />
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
                                        {f.merged ? <Badge tone="ok">完整</Badge> : null}
                                        {f.account ? <div className="muted hint">{f.account}</div> : null}
                                      </td>
                                      <td><code>{f.room_id || '—'}</code></td>
                                      <td className="muted">{fmtTime(f.mtime)}</td>
                                      <td>{fmtBytes(f.size)}</td>
                                      <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                                        <Button size="sm" kind="ghost" onClick={() => setPlaying(f)}>
                                          ▶ 回看
                                        </Button>{' '}
                                        <a
                                          className="btn btn-ghost btn-sm"
                                          href={fileUrlOf(f.path)}
                                          download={f.name}
                                        >
                                          下载
                                        </a>{' '}
                                        <Button size="sm" kind="danger" onClick={() => setDelTarget(f)}>
                                          删除
                                        </Button>
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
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
                title="开播历史"
                subtitle="关注主播每次开播/下播的时间线（最近 200 条）"
                actions={
                  <Button size="sm" kind="ghost" onClick={() => void loadHistory()}>
                    刷新
                  </Button>
                }
              >
                {history.length === 0 ? (
                  <Empty label="还没有开播记录" hint="关注主播开播时自动记录；下播后补齐时长" />
                ) : (
                  <div className="scroll" style={{ maxHeight: 520, overflowY: 'auto' }}>
                    <table className="table" style={{ width: '100%' }}>
                      <thead>
                        <tr>
                          <th>主播</th>
                          <th>房间</th>
                          <th>开播</th>
                          <th>下播</th>
                          <th>时长</th>
                          <th>录制</th>
                        </tr>
                      </thead>
                      <tbody>
                        {history.map((h) => (
                          <tr key={h.id}>
                            <td>{h.nickname || h.anchor_id}</td>
                            <td><code>{h.room_id || '—'}</code></td>
                            <td className="muted">{fmtTime(h.started_at)}</td>
                            <td className="muted">{h.ended_at ? fmtTime(h.ended_at) : '直播中'}</td>
                            <td>{fmtUptime(h.duration_s ?? (h.ended_at
                              ? h.ended_at - h.started_at
                              : Date.now() / 1000 - h.started_at))}</td>
                            <td>
                              <Badge tone={h.recorded ? 'ok' : 'neutral'}>
                                {h.recorded ? '已录' : '未录'}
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
              pendingHint="暂无分段成片文件，请确认第 3 步已有录像运行满一个分段周期"
              readyHint={`共 ${total} 个已录文件（${fmtBytes(totalSize)}），可随时回看、合片或下载`}
              finishAction={
                <Button size="sm" kind="primary" onClick={() => setStep('active')}>
                  返回录制任务调度
                </Button>
              }
            />
          </div>
        )}
      </div>

      <Confirm
        open={!!clearAnchor}
        title={`清空「${clearAnchor ?? ''}」的录像`}
        danger
        busy={busy}
        body={
          <div>
            <p>将永久删除该主播的全部录像文件（不可恢复）。</p>
            <p className="muted hint">正在写入的当前分段会自动跳过。</p>
          </div>
        }
        confirmLabel="清空"
        onCancel={() => setClearAnchor(null)}
        onConfirm={clearAnchorNow}
      />

      <Confirm
        open={!!delTarget}
        title="删除录像文件"
        danger
        busy={busy}
        body={
          <div>
            <p>将永久删除（不可恢复）：</p>
            <div className="muted" style={{ wordBreak: 'break-all' }}>
              {delTarget?.path}
            </div>
            <p className="muted hint">大小 {fmtBytes(delTarget?.size ?? 0)}</p>
          </div>
        }
        confirmLabel="永久删除"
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
