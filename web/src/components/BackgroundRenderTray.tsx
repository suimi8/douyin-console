// 右下角全局悬浮「AI 自动剪辑后台渲染进度托盘」：
//   - 挂载于应用根节点，置于 BackgroundUploadTray 上方且绝不重叠；
//   - 仅在当前登录用户存在 queued/running 渲染任务，或刚在 15 秒内完成时显示；
//   - 空闲时完全隐藏、零 DOM 占位、零后台轮询；
//   - 监听 `auto-edit:job-changed` 自定义事件触发拉取，仅在存在活跃任务时以 2.5s 轮询，全部结束后自动停轮询。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, api, getConsoleToken } from '../api'
import { useAuth } from '../AuthContext'
import { t, useLang } from '../i18n'
import { workbenchStageLabel } from '../i18n/workbenchUi'
import { useMediaUpload } from '../MediaUploadContext'
import { useBackgroundTasks } from '../lib/backgroundTaskStore'
import { Badge, Button } from './ui'

export const AUTO_EDIT_JOB_CHANGED_EVENT = 'auto-edit:job-changed'

const POLL_INTERVAL_MS = 2500
const BACKOFF_BASE_MS = 3000
const MAX_BACKOFF_MS = 24_000
const MAX_CONSECUTIVE_ERRORS = 5
const RECENT_DONE_WINDOW_MS = 15_000

type RenderJobKind = 'analyze' | 'render' | 'proxy' | 'other'

interface RawAutoEditJob {
  id?: string
  job_id?: string
  project_id?: string
  title?: string
  project_title?: string
  name?: string
  kind?: string
  job_kind?: string
  type?: string
  task_type?: string
  status?: string
  progress?: number
  pct?: number
  stage?: string
  stage_label?: string
  current_stage?: string
  message?: string
  error?: string
  error_message?: string
  quality?: string
  mode?: string
  updated_at?: number | string
  finished_at?: number | string
  completed_at?: number | string
  created_at?: number | string
}

interface RenderJobItem {
  id: string
  projectId: string
  title: string
  kind: RenderJobKind
  status: 'queued' | 'running' | 'done' | 'error' | 'canceled'
  progress: number
  stage: string
  error: string
  finishedAtMs: number | null
}

function parseTimestampMs(raw: unknown): number | null {
  if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) {
    return raw < 1e12 ? raw * 1000 : raw
  }
  if (typeof raw === 'string' && raw.trim()) {
    const num = Number(raw)
    if (Number.isFinite(num) && num > 0) {
      return num < 1e12 ? num * 1000 : num
    }
    const parsed = Date.parse(raw)
    if (Number.isFinite(parsed)) return parsed
  }
  return null
}

function normalizeKind(raw: unknown): RenderJobKind {
  const s = String(raw || '').trim().toLowerCase()
  if (s === 'analyze' || s === 'analysis' || s === 'asr' || s === 'edl') return 'analyze'
  if (s === 'render' || s === 'export' || s === 'compose' || s === 'final') return 'render'
  if (s === 'proxy' || s === 'transcode' || s === 'preview') return 'proxy'
  return 'render'
}

function normalizeStatus(raw: unknown): RenderJobItem['status'] {
  const s = String(raw || '').trim().toLowerCase()
  if (s === 'queued' || s === 'pending' || s === 'waiting') return 'queued'
  if (s === 'running' || s === 'processing' || s === 'rendering' || s === 'analyzing' || s === 'in_progress') return 'running'
  if (s === 'done' || s === 'completed' || s === 'succeeded' || s === 'success') return 'done'
  if (s === 'canceled' || s === 'cancelled') return 'canceled'
  if (s === 'failed' || s === 'error') return 'error'
  return 'queued'
}

function loadDismissedMap(uid?: string): Record<string, boolean> {
  if (!uid) return {}
  try {
    const raw = window.localStorage.getItem(`ae_render_tray_dismissed_${uid}`)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, boolean>) : {}
  } catch {
    return {}
  }
}

function saveDismissedMap(uid: string | undefined, map: Record<string, boolean>): void {
  if (!uid) return
  try {
    const keys = Object.keys(map).filter((k) => map[k])
    const trimmed: Record<string, boolean> = {}
    for (const k of keys.slice(-200)) trimmed[k] = true
    window.localStorage.setItem(`ae_render_tray_dismissed_${uid}`, JSON.stringify(trimmed))
  } catch {
    // 忽略隐私模式存储异常
  }
}

function defaultStageText(kind: RenderJobKind, status: RenderJobItem['status']): string {
  if (kind === 'analyze') {
    if (status === 'queued') return t('chrome.renderTray.stageAnalyzeQueued')
    if (status === 'running') return t('chrome.renderTray.stageAnalyzeRunning')
    if (status === 'done') return t('chrome.renderTray.stageAnalyzeDone')
    if (status === 'canceled') return t('chrome.renderTray.stageAnalyzeCanceled')
    return t('chrome.renderTray.stageAnalyzeError')
  }
  if (kind === 'proxy') {
    if (status === 'queued') return t('chrome.renderTray.stageProxyQueued')
    if (status === 'running') return t('chrome.renderTray.stageProxyRunning')
    if (status === 'done') return t('chrome.renderTray.stageProxyDone')
    if (status === 'canceled') return t('chrome.renderTray.stageProxyCanceled')
    return t('chrome.renderTray.stageProxyError')
  }
  if (status === 'queued') return t('chrome.renderTray.stageRenderQueued')
  if (status === 'running') return t('chrome.renderTray.stageRenderRunning')
  if (status === 'done') return t('chrome.renderTray.stageRenderDone')
  if (status === 'canceled') return t('chrome.renderTray.stageRenderCanceled')
  return t('chrome.renderTray.stageRenderError')
}

function displayJobTitle(job: RenderJobItem): string {
  if (job.title) return job.title
  const shortId = job.id.slice(0, 8)
  if (job.kind === 'analyze') return t('chrome.renderTray.titleAnalyze', { id: shortId })
  if (job.kind === 'proxy') return t('chrome.renderTray.titleProxy', { id: shortId })
  return t('chrome.renderTray.titleRender', { id: shortId })
}

function displayJobStage(job: RenderJobItem): string {
  return job.stage ? workbenchStageLabel(job.stage) : defaultStageText(job.kind, job.status)
}

function normalizeJob(raw: RawAutoEditJob): RenderJobItem | null {
  const id = String(raw?.id || raw?.job_id || '').trim()
  if (!id) return null
  const kind = normalizeKind(raw.kind || raw.job_kind || raw.type || raw.task_type)
  const status = normalizeStatus(raw.status)
  const rawPct = typeof raw.progress === 'number' ? raw.progress : typeof raw.pct === 'number' ? raw.pct : 0
  const normalizedPct =
    status === 'done'
      ? 100
      : Math.max(0, Math.min(100, Math.round(rawPct > 0 && rawPct <= 1 ? rawPct * 100 : rawPct)))
  const stage = String(
    raw.stage_label || raw.stage || raw.current_stage || raw.message || '',
  ).trim()
  const finishedAtMs =
    status === 'done' || status === 'error' || status === 'canceled'
      ? parseTimestampMs(raw.finished_at ?? raw.completed_at ?? raw.updated_at)
      : null
  return {
    id,
    projectId: String(raw.project_id || '').trim(),
    title: String(raw.project_title || raw.title || raw.name || '').trim(),
    kind,
    status,
    progress: normalizedPct,
    stage,
    error: String(raw.error || raw.error_message || '').trim(),
    finishedAtMs,
  }
}

function isActiveStatus(status: RenderJobItem['status']): boolean {
  return status === 'queued' || status === 'running'
}

function statusBadge(job: RenderJobItem): { label: string; tone: 'info' | 'ok' | 'warn' | 'bad' | 'neutral' } {
  const isAnalyze = job.kind === 'analyze'
  const isProxy = job.kind === 'proxy'
  switch (job.status) {
    case 'queued':
      return {
        label: isAnalyze
          ? t('chrome.renderTray.badgeAnalyzeQueued')
          : isProxy
            ? t('chrome.renderTray.badgeProxyQueued')
            : t('chrome.renderTray.badgeRenderQueued'),
        tone: 'neutral',
      }
    case 'running':
      return {
        label: isAnalyze
          ? t('chrome.renderTray.badgeAnalyzeRunning', { pct: job.progress })
          : isProxy
            ? t('chrome.renderTray.badgeProxyRunning', { pct: job.progress })
            : t('chrome.renderTray.badgeRenderRunning', { pct: job.progress }),
        tone: 'info',
      }
    case 'done':
      return {
        label: isAnalyze
          ? t('chrome.renderTray.badgeAnalyzeDone')
          : isProxy
            ? t('chrome.renderTray.badgeProxyDone')
            : t('chrome.renderTray.badgeRenderDone'),
        tone: 'ok',
      }
    case 'canceled':
      return { label: t('chrome.renderTray.badgeCanceled'), tone: 'warn' }
    case 'error':
      return {
        label: isAnalyze
          ? t('chrome.renderTray.badgeAnalyzeError')
          : isProxy
            ? t('chrome.renderTray.badgeProxyError')
            : t('chrome.renderTray.badgeRenderError'),
        tone: 'bad',
      }
  }
}

export default function BackgroundRenderTray() {
  useLang()
  const { user } = useAuth()
  const navigate = useNavigate()
  const { tasks: uploadTasks, trayOpen: uploadTrayOpen, trayMinimized: uploadTrayMinimized } = useMediaUpload()
  const bgTasks = useBackgroundTasks(user?.id)

  const [jobs, setJobs] = useState<RenderJobItem[]>([])
  const [minimized, setMinimized] = useState(false)
  const [dismissedIds, setDismissedIds] = useState<Record<string, boolean>>({})
  const [cancelingIds, setCancelingIds] = useState<Record<string, boolean>>({})
  const [retryingIds, setRetryingIds] = useState<Record<string, boolean>>({})
  const [networkDegraded, setNetworkDegraded] = useState(false)
  const [bottomOffset, setBottomOffset] = useState<number>(20)
  const [nowTick, setNowTick] = useState<number>(() => Date.now())

  const pollTimerRef = useRef<number | null>(null)
  const expireTimerRef = useRef<number | null>(null)
  const inFlightRef = useRef(false)
  const mountedRef = useRef(true)
  const prevActiveIdsRef = useRef<Set<string>>(new Set())
  const recentFinishAtRef = useRef<Map<string, number>>(new Map())
  const consecutiveErrorsRef = useRef<number>(0)

  const userId = user?.id ? String(user.id) : ''

  const clearTimers = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current)
      pollTimerRef.current = null
    }
    if (expireTimerRef.current !== null) {
      window.clearTimeout(expireTimerRef.current)
      expireTimerRef.current = null
    }
  }, [])

  const fetchJobs = useCallback(async () => {
    if (!userId || !getConsoleToken()) return
    if (inFlightRef.current) return
    inFlightRef.current = true
    try {
      const res = await api.get<{
        ok?: boolean
        jobs?: RawAutoEditJob[]
        items?: RawAutoEditJob[]
      } | RawAutoEditJob[]>('/api/auto_edit/jobs', { limit: 10 })

      if (!mountedRef.current) return

      const rawList = Array.isArray(res)
        ? res
        : Array.isArray(res?.jobs)
          ? res.jobs
          : Array.isArray(res?.items)
            ? res.items
            : []

      const parsed = rawList.map(normalizeJob).filter((x): x is RenderJobItem => x !== null)
      const now = Date.now()
      const nextActive = new Set<string>()

      for (const job of parsed) {
        if (isActiveStatus(job.status)) {
          nextActive.add(job.id)
          recentFinishAtRef.current.delete(job.id)
        } else {
          const wasActive = prevActiveIdsRef.current.has(job.id)
          if (wasActive && !recentFinishAtRef.current.has(job.id)) {
            recentFinishAtRef.current.set(job.id, now)
          } else if (
            !recentFinishAtRef.current.has(job.id) &&
            job.finishedAtMs !== null &&
            now - job.finishedAtMs <= RECENT_DONE_WINDOW_MS &&
            now - job.finishedAtMs >= -5000
          ) {
            recentFinishAtRef.current.set(job.id, Math.min(now, job.finishedAtMs))
          }
        }
      }

      prevActiveIdsRef.current = nextActive
      consecutiveErrorsRef.current = 0
      setNetworkDegraded(false)
      setJobs(parsed)
      setNowTick(now)

      // 仅在存在 queued / running 活跃任务时维持 2.5s 轮询，全部完成即自动停止
      if (pollTimerRef.current !== null) {
        window.clearTimeout(pollTimerRef.current)
        pollTimerRef.current = null
      }
      if (nextActive.size > 0 && mountedRef.current) {
        pollTimerRef.current = window.setTimeout(() => {
          pollTimerRef.current = null
          void fetchJobs()
        }, POLL_INTERVAL_MS)
      }
    } catch (err) {
      if (pollTimerRef.current !== null) {
        window.clearTimeout(pollTimerRef.current)
        pollTimerRef.current = null
      }
      if (!mountedRef.current) return
      // 插件未安装/未启用(404/403)或未鉴权(401)且无活跃任务时静默停止，不打扰用户
      const isExpectedUnavailable =
        err instanceof ApiError &&
        (err.status === 401 || err.status === 403 || err.status === 404)
      if (isExpectedUnavailable && prevActiveIdsRef.current.size === 0) {
        consecutiveErrorsRef.current = 0
        setNetworkDegraded(false)
        return
      }
      // 指数退避重试：3s → 6s → 12s → 24s → 24s，最多连续失败 5 次后提示「网络波动，点击重试」
      const nextErrCount = consecutiveErrorsRef.current + 1
      consecutiveErrorsRef.current = nextErrCount
      if (nextErrCount <= MAX_CONSECUTIVE_ERRORS) {
        const delay = Math.min(BACKOFF_BASE_MS * Math.pow(2, nextErrCount - 1), MAX_BACKOFF_MS)
        pollTimerRef.current = window.setTimeout(() => {
          pollTimerRef.current = null
          void fetchJobs()
        }, delay)
      } else {
        setNetworkDegraded(true)
      }
    } finally {
      inFlightRef.current = false
    }
  }, [userId])

  // 租户登录/切换/登出时严格隔离并重置状态
  useEffect(() => {
    mountedRef.current = true
    clearTimers()
    prevActiveIdsRef.current.clear()
    recentFinishAtRef.current.clear()
    consecutiveErrorsRef.current = 0
    setNetworkDegraded(false)
    setJobs([])
    setDismissedIds(loadDismissedMap(userId))
    setCancelingIds({})
    setRetryingIds({})
    setMinimized(false)

    if (!userId || !getConsoleToken()) {
      return () => {
        mountedRef.current = false
        clearTimers()
      }
    }

    // 登录后仅做一次轻量探测（用于刷新恢复进行中的后台渲染），若无活跃任务则不开启任何轮询
    void fetchJobs()

    const onJobChanged = () => {
      if (!mountedRef.current) return
      consecutiveErrorsRef.current = 0
      setNetworkDegraded(false)
      void fetchJobs()
    }
    window.addEventListener(AUTO_EDIT_JOB_CHANGED_EVENT, onJobChanged)

    return () => {
      mountedRef.current = false
      window.removeEventListener(AUTO_EDIT_JOB_CHANGED_EVENT, onJobChanged)
      clearTimers()
    }
  }, [userId, fetchJobs, clearTimers])

  // 计算当前可见任务：queued / running、常驻 error 错误态，或 15 秒内刚完成的任务
  const visibleJobs = useMemo(() => {
    const out: RenderJobItem[] = []
    for (const job of jobs) {
      if (dismissedIds[job.id]) continue
      if (isActiveStatus(job.status) || job.status === 'error') {
        out.push(job)
        continue
      }
      const finAt = recentFinishAtRef.current.get(job.id)
      if (finAt !== undefined && nowTick - finAt < RECENT_DONE_WINDOW_MS) {
        out.push(job)
      }
    }
    return out
  }, [jobs, dismissedIds, nowTick])

  // 当存在「15 秒内刚完成」的 done/canceled 任务时，安排一次性到期定时器自动隐藏（错误态不自动隐藏）
  useEffect(() => {
    if (expireTimerRef.current !== null) {
      window.clearTimeout(expireTimerRef.current)
      expireTimerRef.current = null
    }
    if (visibleJobs.length === 0) return

    let minRemain = Infinity
    const now = Date.now()
    for (const job of visibleJobs) {
      if (isActiveStatus(job.status) || job.status === 'error') continue
      const finAt = recentFinishAtRef.current.get(job.id)
      if (finAt !== undefined) {
        const remain = RECENT_DONE_WINDOW_MS - (now - finAt)
        if (remain < minRemain) minRemain = remain
      }
    }
    if (Number.isFinite(minRemain)) {
      expireTimerRef.current = window.setTimeout(() => {
        expireTimerRef.current = null
        setNowTick(Date.now())
      }, Math.max(250, minRemain + 60))
    }

    return () => {
      if (expireTimerRef.current !== null) {
        window.clearTimeout(expireTimerRef.current)
        expireTimerRef.current = null
      }
    }
  }, [visibleJobs])

  // 自动避让右下角 BackgroundUploadTray：使用 ResizeObserver 精准追踪高度变化，彻底消除双托盘重叠
  const uploadTrayVisible = (uploadTrayOpen && uploadTasks.length > 0) || bgTasks.length > 0
  useEffect(() => {
    if (visibleJobs.length === 0 && !networkDegraded) return

    let resizeObserver: ResizeObserver | null = null
    let mutationObserver: MutationObserver | null = null
    let observedEl: HTMLElement | null = null

    const updateOffset = () => {
      const uploadEl = document.querySelector('[data-bg-upload-tray="expanded"]') as HTMLElement | null
      if (uploadEl) {
        const rect = uploadEl.getBoundingClientRect()
        if (rect.height > 0) {
          setBottomOffset(Math.round(rect.height + 32))
          return
        }
      }
      if (!uploadTrayVisible) {
        setBottomOffset(20)
        return
      }
      setBottomOffset(uploadTrayMinimized ? 76 : 240)
    }

    const bindResizeObserver = () => {
      const uploadEl = document.querySelector('[data-bg-upload-tray="expanded"]') as HTMLElement | null
      if (uploadEl === observedEl) {
        updateOffset()
        return
      }
      if (resizeObserver && observedEl) {
        resizeObserver.unobserve(observedEl)
      }
      observedEl = uploadEl
      if (uploadEl && typeof ResizeObserver !== 'undefined') {
        if (!resizeObserver) {
          resizeObserver = new ResizeObserver(() => updateOffset())
        }
        resizeObserver.observe(uploadEl)
      }
      updateOffset()
    }

    bindResizeObserver()
    const raf = window.requestAnimationFrame(bindResizeObserver)
    window.addEventListener('resize', updateOffset)

    if (typeof MutationObserver !== 'undefined' && document.body) {
      mutationObserver = new MutationObserver(() => bindResizeObserver())
      mutationObserver.observe(document.body, { childList: true, subtree: true })
    }

    return () => {
      window.cancelAnimationFrame(raf)
      window.removeEventListener('resize', updateOffset)
      if (resizeObserver) resizeObserver.disconnect()
      if (mutationObserver) mutationObserver.disconnect()
    }
  }, [visibleJobs.length, networkDegraded, uploadTrayVisible, uploadTrayMinimized, uploadTasks.length, bgTasks.length])

  if (!userId || (visibleJobs.length === 0 && !networkDegraded)) return null

  const activeJobs = visibleJobs.filter((j) => isActiveStatus(j.status))
  const doneCount = visibleJobs.filter((j) => j.status === 'done').length
  const errCount = visibleJobs.filter((j) => j.status === 'error').length
  const primaryActive = activeJobs[0]
  const allActiveAnalyze = activeJobs.length > 0 && activeJobs.every((j) => j.kind === 'analyze')
  const allActiveRender = activeJobs.length > 0 && activeJobs.every((j) => j.kind === 'render')

  const headerTitle =
    activeJobs.length > 0
      ? allActiveAnalyze
        ? t('chrome.renderTray.headerAnalyzing')
        : allActiveRender
          ? t('chrome.renderTray.headerRendering')
          : t('chrome.renderTray.headerProcessing')
      : errCount > 0
        ? t('chrome.renderTray.headerFailed')
        : networkDegraded
          ? t('chrome.renderTray.headerNetErr')
          : t('chrome.renderTray.headerDone')

  const pillText = primaryActive
    ? primaryActive.status === 'queued'
      ? primaryActive.kind === 'analyze'
        ? t('chrome.renderTray.pillAnalyzeQueued', { count: activeJobs.length })
        : t('chrome.renderTray.pillRenderQueued', { count: activeJobs.length })
      : primaryActive.kind === 'analyze'
        ? t('chrome.renderTray.pillAnalyzing', { count: activeJobs.length, pct: primaryActive.progress })
        : t('chrome.renderTray.pillRendering', { count: activeJobs.length, pct: primaryActive.progress })
    : errCount > 0
      ? t('chrome.renderTray.pillFailed', { count: errCount })
      : networkDegraded
        ? t('chrome.renderTray.pillNetRetry')
        : t('chrome.renderTray.pillDone', { done: doneCount, total: visibleJobs.length })

  const handleManualPollRetry = () => {
    consecutiveErrorsRef.current = 0
    setNetworkDegraded(false)
    void fetchJobs()
  }

  const handleRetryJob = async (job: RenderJobItem) => {
    if (!job.projectId) {
      jumpToEditor(job.projectId)
      return
    }
    setRetryingIds((prev) => ({ ...prev, [job.id]: true }))
    try {
      await api.post(`/api/auto_edit/projects/${encodeURIComponent(job.projectId)}/render`, {})
      setDismissedIds((prev) => {
        const next = { ...prev, [job.id]: true }
        saveDismissedMap(userId, next)
        return next
      })
      window.dispatchEvent(new CustomEvent(AUTO_EDIT_JOB_CHANGED_EVENT))
      void fetchJobs()
    } catch {
      void fetchJobs()
    } finally {
      if (mountedRef.current) {
        setRetryingIds((prev) => {
          const next = { ...prev }
          delete next[job.id]
          return next
        })
      }
    }
  }

  const jumpToEditor = (projectId?: string) => {
    if (projectId) {
      navigate(`/plugins/video.auto.editor?tab=studio&project_id=${encodeURIComponent(projectId)}`)
    } else {
      navigate('/plugins/video.auto.editor')
    }
  }

  const handleCancel = async (jobId: string) => {
    setCancelingIds((prev) => ({ ...prev, [jobId]: true }))
    try {
      await api.post(`/api/auto_edit/jobs/${encodeURIComponent(jobId)}/cancel`)
      window.dispatchEvent(new CustomEvent(AUTO_EDIT_JOB_CHANGED_EVENT))
      void fetchJobs()
    } catch {
      // 忽略已结束或取消失败的竞态
      void fetchJobs()
    } finally {
      if (mountedRef.current) {
        setCancelingIds((prev) => {
          const next = { ...prev }
          delete next[jobId]
          return next
        })
      }
    }
  }

  const handleDismissAllFinished = () => {
    const next: Record<string, boolean> = { ...dismissedIds }
    for (const job of visibleJobs) {
      if (!isActiveStatus(job.status)) next[job.id] = true
    }
    setDismissedIds(next)
    saveDismissedMap(userId, next)
    setNetworkDegraded(false)
  }

  if (minimized) {
    return (
      <div
        style={{
          position: 'fixed',
          right: 20,
          bottom: bottomOffset,
          zIndex: 'var(--z-popover, 1200)' as unknown as number,
          display: 'flex',
          alignItems: 'center',
          gap: 10,
          padding: '8px 14px',
          borderRadius: 999,
          background: 'var(--bg)',
          border: '1px solid var(--accent, #60a5fa)',
          boxShadow: '0 10px 28px rgba(0,0,0,0.22)',
          cursor: 'pointer',
          fontSize: 12.5,
          fontWeight: 600,
          color: 'var(--fg)',
        }}
        onClick={() => setMinimized(false)}
        title={t('chrome.renderTray.expandTitle')}
      >
        <span>{activeJobs.length > 0 ? (allActiveAnalyze ? '🧠' : '🎬') : errCount > 0 || networkDegraded ? '⚠️' : '✅'}</span>
        <span>{pillText}</span>
        <span style={{ fontSize: 11, color: 'var(--accent, #60a5fa)' }}>{t('chrome.uploadTray.expandBtn')}</span>
      </div>
    )
  }

  return (
    <div
      style={{
        position: 'fixed',
        right: 20,
        bottom: bottomOffset,
        zIndex: 'var(--z-popover, 1200)' as unknown as number,
        width: 376,
        maxWidth: 'calc(100vw - 28px)',
        maxHeight: '42vh',
        display: 'flex',
        flexDirection: 'column',
        borderRadius: 14,
        background: 'var(--bg)',
        border: '1px solid var(--line)',
        boxShadow: '0 16px 40px rgba(0,0,0,0.26)',
        overflow: 'hidden',
      }}
      role="region"
      aria-label={t('chrome.renderTray.regionAria')}
    >
      <style>{`
        @keyframes aeTrayIndeterminate {
          0% { transform: translateX(-100%); }
          100% { transform: translateX(350%); }
        }
      `}</style>
      {/* 顶栏 */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 8,
          padding: '9px 13px',
          background: 'var(--bg2)',
          borderBottom: '1px solid var(--line)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
          <strong style={{ fontSize: 13 }}>{headerTitle}</strong>
          {visibleJobs.length > 0 && (
            <Badge tone={activeJobs.length > 0 ? 'info' : errCount > 0 ? 'bad' : 'ok'}>
              {activeJobs.length > 0
                ? t('chrome.renderTray.runningBadge', { count: activeJobs.length })
                : errCount > 0
                  ? t('chrome.renderTray.failedBadge', { count: errCount })
                  : `${doneCount}/${visibleJobs.length}`}
            </Badge>
          )}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
          <button
            type="button"
            onClick={() => jumpToEditor(primaryActive?.projectId || visibleJobs[0]?.projectId)}
            style={{
              border: 'none',
              background: 'transparent',
              color: 'var(--accent, #60a5fa)',
              fontSize: 11.5,
              fontWeight: 600,
              cursor: 'pointer',
              padding: '2px 6px',
            }}
            title={t('chrome.renderTray.openStudioTitle')}
          >
            {t('chrome.renderTray.openStudio')}
          </button>
          <button
            type="button"
            onClick={() => setMinimized(true)}
            style={{
              border: 'none',
              background: 'transparent',
              color: 'var(--fg2)',
              fontSize: 13,
              cursor: 'pointer',
              padding: '2px 6px',
            }}
            title={t('chrome.renderTray.minimizeTitle')}
          >
            ─
          </button>
          {activeJobs.length === 0 && (
            <button
              type="button"
              onClick={handleDismissAllFinished}
              style={{
                border: 'none',
                background: 'transparent',
                color: 'var(--fg2)',
                fontSize: 13,
                cursor: 'pointer',
                padding: '2px 6px',
              }}
              title={t('chrome.renderTray.closeTitle')}
            >
              ✕
            </button>
          )}
        </div>
      </div>

      {/* 网络波动降级重试条 */}
      {networkDegraded && (
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 8,
            padding: '6px 12px',
            background: 'var(--warn-bg, rgba(245, 158, 11, 0.12))',
            borderBottom: '1px solid var(--line)',
            fontSize: 12,
            color: 'var(--warn, #d97706)',
          }}
        >
          <span>{t('chrome.renderTray.netPaused')}</span>
          <Button size="sm" kind="ghost" onClick={handleManualPollRetry}>
            {t('chrome.renderTray.pillNetRetry')}
          </Button>
        </div>
      )}

      {/* 任务列表 */}
      <div style={{ overflowY: 'auto', padding: '8px 12px', display: 'flex', flexDirection: 'column', gap: 8 }}>
        {visibleJobs.map((job) => {
          const st = statusBadge(job)
          const titleText = displayJobTitle(job)
          const stageText = displayJobStage(job)
          const active = isActiveStatus(job.status)
          const isQueued = job.status === 'queued'
          const barColor =
            job.status === 'error'
              ? 'var(--bad, #f43f5e)'
              : job.status === 'done'
                ? 'var(--ok, #10b981)'
                : job.status === 'canceled'
                  ? 'var(--warn, #f59e0b)'
                  : 'var(--accent, #60a5fa)'

          return (
            <div
              key={job.id}
              style={{
                padding: '8px 10px',
                borderRadius: 10,
                background: 'var(--bg2)',
                border: '1px solid var(--line)',
                display: 'flex',
                flexDirection: 'column',
                gap: 6,
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                <div
                  style={{
                    fontSize: 12.5,
                    fontWeight: 600,
                    color: 'var(--fg)',
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                    flex: 1,
                    minWidth: 0,
                    cursor: 'pointer',
                  }}
                  title={titleText}
                  onClick={() => jumpToEditor(job.projectId)}
                >
                  {job.kind === 'analyze' ? '🧠' : '🎬'} {titleText}
                </div>
                <Badge tone={st.tone}>{st.label}</Badge>
              </div>

              {/* 进度条：queued 状态采用不确定态滑块动画，消除假进度 */}
              <div
                style={{
                  position: 'relative',
                  height: 5,
                  borderRadius: 999,
                  background: 'var(--bg3)',
                  overflow: 'hidden',
                }}
              >
                {isQueued ? (
                  <div
                    style={{
                      height: '100%',
                      width: '32%',
                      borderRadius: 999,
                      background: barColor,
                      animation: 'aeTrayIndeterminate 1.4s ease-in-out infinite',
                    }}
                  />
                ) : (
                  <div
                    style={{
                      height: '100%',
                      width: `${job.progress}%`,
                      background: barColor,
                      transition: 'width 0.25s ease',
                    }}
                  />
                )}
              </div>

              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 6,
                  fontSize: 11,
                  color: 'var(--fg3)',
                }}
              >
                <span
                  style={{
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                    flex: 1,
                    minWidth: 0,
                  }}
                  title={stageText}
                >
                  {stageText}
                </span>
                <div style={{ display: 'flex', alignItems: 'center', gap: 4, flexShrink: 0 }}>
                  {job.status === 'error' && job.projectId && job.kind === 'render' && (
                    <Button
                      size="sm"
                      kind="primary"
                      busy={!!retryingIds[job.id]}
                      onClick={() => void handleRetryJob(job)}
                    >
                      {t('common.retry')}
                    </Button>
                  )}
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => jumpToEditor(job.projectId)}
                  >
                    {t('chrome.renderTray.viewBtn')}
                  </Button>
                  {active && (
                    <Button
                      size="sm"
                      kind="ghost"
                      busy={!!cancelingIds[job.id]}
                      onClick={() => void handleCancel(job.id)}
                    >
                      {t('common.cancel')}
                    </Button>
                  )}
                  {!active && (
                    <button
                      type="button"
                      onClick={() =>
                        setDismissedIds((prev) => {
                          const next = { ...prev, [job.id]: true }
                          saveDismissedMap(userId, next)
                          return next
                        })
                      }
                      style={{
                        border: 'none',
                        background: 'transparent',
                        color: 'var(--fg3)',
                        cursor: 'pointer',
                        fontSize: 11.5,
                        padding: '1px 4px',
                      }}
                      title={t('chrome.renderTray.dismissItemTitle')}
                      aria-label={t('chrome.renderTray.dismissItemTitle')}
                    >
                      ✕
                    </button>
                  )}
                </div>
              </div>

              {job.error && (
                <div style={{ fontSize: 11.5, color: 'var(--bad, #f43f5e)', lineHeight: 1.4 }}>
                  {job.error}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
