import { t, useLang } from '../i18n'
import { workbenchStageLabel, workbenchStatusLabel } from '../i18n/workbenchUi'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, getConsoleToken } from '../api'
import { useAuth } from '../AuthContext'
import { platformDisplayName, usePlatform } from '../PlatformContext'
import { usePageActive } from '../app/PageActivityContext'
import { setPublishHandoff } from '../lib/handoffStore'
import { HelpTipPopover } from '../components/HelpTip'
import { toast } from '../components/Toast'
import {
  Badge,
  Button,
  Card,
  Confirm,
  Empty,
  ErrorBox,
  Input,
  Loading,
  Modal,
  Select,
  ago,
  fmtTime,
} from '../components/ui'
import type { Tone } from '../components/ui'
import '../styles/auto-edit.css'

export interface AutoEditProjectsTabProps {
  onOpenProject: (projectId: string) => void
}

const POLL_INTERVAL_MS = 3000
const JOB_CHANGED_EVENT = 'auto-edit:job-changed'

interface RawEdlClip {
  start?: number
  end?: number
  start_sec?: number
  end_sec?: number
  duration?: number
  duration_s?: number
  duration_sec?: number
  deleted?: boolean
  enabled?: boolean
}

interface RawAutoEditProject {
  id?: string
  project_id?: string
  title?: string
  name?: string
  mode?: string
  edit_mode?: string
  scene?: string
  workflow?: string
  platform?: string
  status?: string
  duration?: number
  duration_s?: number
  duration_sec?: number
  total_duration?: number
  total_duration_s?: number
  total_duration_sec?: number
  output_url?: string
  output_signed_url?: string
  render_url?: string
  video_url?: string
  result_url?: string
  output_media_url?: string
  output_asset_url?: string
  output_asset_id?: string
  media_asset_id?: string
  proxy_url?: string
  proxy_signed_url?: string
  preview_url?: string
  preview_signed_url?: string
  error?: string
  output?: {
    url?: string
    signed_url?: string
    asset_id?: string
    duration?: number
    duration_s?: number
    duration_sec?: number
  } | null
  edl?: {
    duration?: number
    duration_s?: number
    duration_sec?: number
    total_duration?: number
    clips?: RawEdlClip[]
  } | null
  updated_at?: number | string
  created_at?: number | string
}

interface RawAutoEditJob {
  id?: string
  job_id?: string
  project_id?: string
  project_title?: string
  title?: string
  name?: string
  kind?: string
  job_kind?: string
  type?: string
  task_type?: string
  status?: string
  stage?: string
  stage_label?: string
  current_stage?: string
  message?: string
  progress?: number
  pct?: number
  error?: string
  error_message?: string
  detail_json?: unknown
  detail?: unknown
  output_url?: string
  output_signed_url?: string
  video_url?: string
  output_asset_id?: string
  result?: {
    output_url?: string
    output_signed_url?: string
    video_url?: string
    output_asset_id?: string
    proxy_url?: string
    proxy_signed_url?: string
  } | null
  updated_at?: number | string
  finished_at?: number | string
  completed_at?: number | string
  created_at?: number | string
}

type NormalizedJobStatus = 'queued' | 'running' | 'done' | 'error' | 'canceled'
type NormalizedJobKind = 'analyze' | 'render' | 'proxy' | 'other'

interface DetailTimelineEntry {
  stage: string
  status?: string
  message?: string
  durationMs?: number
  ts?: number | string
}

interface NormalizedProject {
  id: string
  title: string
  modeKey: string
  modeLabel: string
  modeTone: Tone
  platform: string
  status: string
  statusLabel: string
  statusTone: Tone
  durationSec: number
  updatedAt: number | string | null
  outputAssetId: string
  outputUrl: string
  proxyUrl: string
  error: string
}

interface NormalizedJob {
  id: string
  projectId: string
  projectTitle: string
  kind: NormalizedJobKind
  kindLabel: string
  kindTone: Tone
  status: NormalizedJobStatus
  statusLabel: string
  statusTone: Tone
  stage: string
  progress: number
  error: string
  outputAssetId: string
  outputUrl: string
  proxyUrl: string
  detailTimeline: DetailTimelineEntry[]
  detailRaw: string
  updatedAt: number | string | null
}

interface PreviewTarget {
  title: string
  url: string
  isFinal: boolean
}

function resolveModeMeta(rawMode: unknown): { key: string; label: string; tone: Tone } {
  const s = String(rawMode || '').trim().toLowerCase()
  if (s === 'live_highlight' || s === 'live' || s === 'highlight' || s === '\u76f4\u64ad\u9ad8\u5149') {
    return { key: 'live_highlight', label: t('workbenchUi.autoEdit.mode.liveHighlight'), tone: 'warn' }
  }
  if (s === 'talking_head' || s === 'oral_cut' || s === 'oral' || s === 'speech' || s === '\u53e3\u64ad\u7cbe\u526a') {
    return { key: 'talking_head', label: t('workbenchUi.autoEdit.mode.talkingHead'), tone: 'info' }
  }
  if (s === 'viral_mashup' || s === 'mashup' || s === 'remix' || s === 'mix' || s === '\u7206\u6b3e\u6df7\u526a') {
    return { key: 'viral_mashup', label: t('workbenchUi.autoEdit.mode.viralMashup'), tone: 'ok' }
  }
  if (s === 'post_package' || s === 'three_stage' || s === 'packaging' || s === 'package' || s === 'post' || s === '\u540e\u671f\u5305\u88c5') {
    return { key: 'post_package', label: t('workbenchUi.autoEdit.mode.postPackage'), tone: 'neutral' }
  }
  if (s) {
    return { key: s, label: String(rawMode).trim(), tone: 'neutral' }
  }
  return { key: 'default', label: t('workbenchUi.autoEdit.mode.talkingHead'), tone: 'neutral' }
}

function resolveProjectStatus(rawStatus: unknown): { status: string; label: string; tone: Tone } {
  const s = String(rawStatus || '').trim().toLowerCase()
  if (s === 'done' || s === 'completed' || s === 'rendered' || s === 'succeeded' || s === 'success') {
    return { status: 'done', label: t('liveStd.k0843'), tone: 'ok' }
  }
  if (s === 'rendering' || s === 'exporting' || s === 'running' || s === 'processing') {
    return { status: 'rendering', label: t('liveStd.k0915'), tone: 'info' }
  }
  if (s === 'analyzing' || s === 'queued' || s === 'pending') {
    return { status: 'analyzing', label: t('liveStd.k0782'), tone: 'info' }
  }
  if (s === 'ready' || s === 'edited' || s === 'analyzed') {
    return { status: 'ready', label: t('liveStd.k0914'), tone: 'ok' }
  }
  if (s === 'canceled' || s === 'cancelled') {
    return { status: 'canceled', label: t('liveStd.k0960'), tone: 'warn' }
  }
  if (s === 'error' || s === 'failed') {
    return { status: 'error', label: t('liveStd.k0912'), tone: 'bad' }
  }
  return { status: 'draft', label: t('liveStd.k0913'), tone: 'neutral' }
}

function normalizeJobStatus(raw: unknown): NormalizedJobStatus {
  const s = String(raw || '').trim().toLowerCase()
  if (s === 'queued' || s === 'pending' || s === 'waiting') return 'queued'
  if (s === 'running' || s === 'processing' || s === 'rendering' || s === 'analyzing' || s === 'in_progress') {
    return 'running'
  }
  if (s === 'done' || s === 'completed' || s === 'succeeded' || s === 'success') return 'done'
  if (s === 'canceled' || s === 'cancelled') return 'canceled'
  if (s === 'failed' || s === 'error') return 'error'
  return 'queued'
}

function resolveJobStatusMeta(status: NormalizedJobStatus): { label: string; tone: Tone } {
  switch (status) {
    case 'queued':
      return { label: t('liveStd.k0647'), tone: 'neutral' }
    case 'running':
      return { label: t('liveStd.k0469'), tone: 'info' }
    case 'done':
      return { label: t('liveStd.k0387'), tone: 'ok' }
    case 'canceled':
      return { label: t('liveStd.k0960'), tone: 'warn' }
    case 'error':
      return { label: t('liveStd.k0641'), tone: 'bad' }
  }
}

function resolveJobKind(raw: unknown): { kind: NormalizedJobKind; label: string; tone: Tone } {
  const s = String(raw || '').trim().toLowerCase()
  if (s === 'analyze' || s === 'analysis' || s === 'asr' || s === 'edl') {
    return { kind: 'analyze', label: t('liveStd.k0959'), tone: 'info' }
  }
  if (s === 'render' || s === 'export' || s === 'compose' || s === 'final') {
    return { kind: 'render', label: t('liveStd.k0958'), tone: 'ok' }
  }
  if (s === 'proxy' || s === 'transcode' || s === 'preview') {
    return { kind: 'proxy', label: t('liveStd.k0957'), tone: 'neutral' }
  }
  return { kind: 'other', label: t('workbenchUi.autoEdit.kind.other'), tone: 'neutral' }
}

function isActiveJobStatus(status: NormalizedJobStatus): boolean {
  return status === 'queued' || status === 'running'
}

function jobStageLabel(job: NormalizedJob): string {
  if (job.stage) return workbenchStageLabel(job.stage)
  if (job.status === 'queued') return t('workbenchUi.autoEdit.stage.queued')
  if (job.status === 'running') {
    return job.kind === 'analyze'
      ? t('workbenchUi.autoEdit.stage.analyzing')
      : t('workbenchUi.autoEdit.stage.rendering')
  }
  if (job.status === 'done') {
    return job.kind === 'analyze'
      ? t('workbenchUi.autoEdit.stage.analyzeDone')
      : t('workbenchUi.autoEdit.stage.renderDone')
  }
  return job.status === 'canceled'
    ? t('workbenchUi.autoEdit.stage.canceled')
    : t('workbenchUi.autoEdit.stage.error')
}

function assetIdToRawUrl(assetId: unknown): string {
  const id = String(assetId || '').trim()
  return id ? `/api/media_assets/${encodeURIComponent(id)}/file` : ''
}

function extractAssetIdFromUrl(rawUrl: string): string {
  const m = rawUrl.match(/\/api\/media_assets\/(ma_[a-zA-Z0-9_-]+)\//)
  return m ? m[1] : ''
}

function parseDetailJson(rawDetail: unknown): {
  timeline: DetailTimelineEntry[]
  rawText: string
} {
  if (rawDetail === undefined || rawDetail === null || rawDetail === '') {
    return { timeline: [], rawText: '' }
  }
  let parsed: unknown = rawDetail
  let rawText = ''
  if (typeof rawDetail === 'string') {
    const trimmed = rawDetail.trim()
    if (!trimmed || trimmed === '{}' || trimmed === '[]') {
      return { timeline: [], rawText: '' }
    }
    rawText = trimmed
    try {
      parsed = JSON.parse(trimmed)
    } catch {
      return { timeline: [{ stage: t('liveStd.k0955'), message: trimmed }], rawText: trimmed }
    }
  } else {
    try {
      rawText = JSON.stringify(rawDetail, null, 2)
      if (rawText === '{}' || rawText === '[]') return { timeline: [], rawText: '' }
    } catch {
      rawText = String(rawDetail)
    }
  }

  const timeline: DetailTimelineEntry[] = []
  const pushItem = (item: unknown, fallbackStage: string) => {
    if (!item || typeof item !== 'object') {
      if (item !== undefined && item !== null && String(item).trim()) {
        timeline.push({ stage: fallbackStage, message: String(item) })
      }
      return
    }
    const o = item as Record<string, unknown>
    const stage = String(o.stage || o.name || o.step || o.phase || fallbackStage).trim()
    const status = o.status ? String(o.status) : undefined
    const message = String(o.message || o.msg || o.detail || o.note || '').trim() || undefined
    const durationMs =
      typeof o.duration_ms === 'number'
        ? o.duration_ms
        : typeof o.elapsed_ms === 'number'
          ? o.elapsed_ms
          : typeof o.duration_s === 'number'
            ? Math.round(o.duration_s * 1000)
            : undefined
    const ts =
      typeof o.ts === 'number' || typeof o.ts === 'string'
        ? o.ts
        : typeof o.at === 'number' || typeof o.at === 'string'
          ? o.at
          : typeof o.time === 'number' || typeof o.time === 'string'
            ? o.time
            : undefined
    timeline.push({ stage, status, message, durationMs, ts })
  }

  if (Array.isArray(parsed)) {
    parsed.forEach((it, idx) => pushItem(it, t('liveStd.k0954', { v0: idx + 1 })))
  } else if (parsed && typeof parsed === 'object') {
    const obj = parsed as Record<string, unknown>
    const listCandidate = obj.stages || obj.timeline || obj.steps || obj.logs || obj.events
    if (Array.isArray(listCandidate)) {
      listCandidate.forEach((it, idx) => pushItem(it, t('liveStd.k0954', { v0: idx + 1 })))
    } else {
      for (const [k, v] of Object.entries(obj)) {
        if (v === null || v === undefined || v === '') continue
        if (typeof v === 'object') {
          pushItem(v, k)
        } else {
          timeline.push({ stage: k, message: String(v) })
        }
      }
    }
  }

  return { timeline, rawText }
}

function formatAutoEditError(rawErr: string): { summary: string; hint: string } {
  const s = rawErr.trim()
  const low = s.toLowerCase()
  if (!s) return { summary: t('liveStd.k0953'), hint: '' }
  if (low.includes('nvenc') || low.includes('qsv') || low.includes('amf') || low.includes('hwaccel') || low.includes('cuda')) {
    return {
      summary: t('liveStd.k0952'),
      hint: t('liveStd.k0951'),
    }
  }
  if (low.includes('ffmpeg') && (low.includes('not found') || low.includes('no such file') || low.includes('enoent'))) {
    return {
      summary: t('liveStd.k0950'),
      hint: t('liveStd.k0949'),
    }
  }
  if (low.includes('whisper') || low.includes('asr') || low.includes('transcrib')) {
    return {
      summary: t('liveStd.k0948'),
      hint: t('liveStd.k0947'),
    }
  }
  if (low.includes('timeout') || low.includes('timed out') || low.includes('\u8d85\u65f6')) {
    return {
      summary: t('liveStd.k0946'),
      hint: t('liveStd.k0945'),
    }
  }
  if (low.includes('memory') || low.includes('oom') || low.includes('cannot allocate')) {
    return {
      summary: t('liveStd.k0944'),
      hint: t('liveStd.k0943'),
    }
  }
  if (low.includes('file not found') || low.includes('no such file') || low.includes('\u7d20\u6750\u4e0d\u5b58\u5728')) {
    return {
      summary: t('liveStd.k0942'),
      hint: t('liveStd.k0941'),
    }
  }
  if (low.includes('cancel')) {
    return {
      summary: t('liveStd.k0940'),
      hint: t('liveStd.k0939'),
    }
  }
  return {
    summary: t('liveStd.k0938'),
    hint: t('liveStd.k0937'),
  }
}

function computeDurationSec(raw: RawAutoEditProject): number {
  const direct =
    raw.duration_s ??
    raw.duration_sec ??
    raw.duration ??
    raw.total_duration_s ??
    raw.total_duration_sec ??
    raw.total_duration ??
    raw.output?.duration_s ??
    raw.output?.duration_sec ??
    raw.output?.duration ??
    raw.edl?.duration_s ??
    raw.edl?.duration_sec ??
    raw.edl?.duration ??
    raw.edl?.total_duration
  if (typeof direct === 'number' && Number.isFinite(direct) && direct > 0) {
    return direct
  }
  const clips = raw.edl?.clips
  if (Array.isArray(clips) && clips.length > 0) {
    let total = 0
    for (const c of clips) {
      if (c.deleted === true || c.enabled === false) continue
      const d =
        typeof c.duration_s === 'number'
          ? c.duration_s
          : typeof c.duration_sec === 'number'
            ? c.duration_sec
            : typeof c.duration === 'number'
              ? c.duration
              : Number(c.end_sec ?? c.end ?? 0) - Number(c.start_sec ?? c.start ?? 0)
      if (Number.isFinite(d) && d > 0) total += d
    }
    if (total > 0) return total
  }
  return 0
}

function formatDuration(sec: number): string {
  if (!Number.isFinite(sec) || sec <= 0) return '—'
  if (sec < 60) return `${sec.toFixed(sec < 10 ? 1 : 0)}s`
  const whole = Math.round(sec)
  const h = Math.floor(whole / 3600)
  const m = Math.floor((whole % 3600) / 60)
  const s = whole % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`
}

function normalizeProject(raw: RawAutoEditProject): NormalizedProject | null {
  const id = String(raw?.id || raw?.project_id || '').trim()
  if (!id) return null
  const mode = resolveModeMeta(raw.mode || raw.edit_mode || raw.scene || raw.workflow)
  const st = resolveProjectStatus(raw.status)
  const explicitAssetId = String(
    raw.output_asset_id || raw.output?.asset_id || raw.media_asset_id || '',
  ).trim()
  const outputUrl = String(
    raw.output_signed_url ||
      raw.output?.signed_url ||
      raw.output_url ||
      raw.output?.url ||
      raw.render_url ||
      raw.video_url ||
      raw.result_url ||
      raw.output_media_url ||
      raw.output_asset_url ||
      assetIdToRawUrl(explicitAssetId) ||
      '',
  ).trim()
  const proxyUrl = String(
    raw.proxy_signed_url ||
      raw.preview_signed_url ||
      raw.proxy_url ||
      raw.preview_url ||
      '',
  ).trim()
  const outputAssetId = explicitAssetId || extractAssetIdFromUrl(outputUrl)

  return {
    id,
    title: String(raw.title || raw.name || t('liveStd.k0936', { v0: id.slice(0, 8) })).trim(),
    modeKey: mode.key,
    modeLabel: mode.label,
    modeTone: mode.tone,
    platform: String(raw.platform || '').trim(),
    status: st.status,
    statusLabel: st.label,
    statusTone: st.tone,
    durationSec: computeDurationSec(raw),
    updatedAt: raw.updated_at ?? raw.created_at ?? null,
    outputAssetId,
    outputUrl,
    proxyUrl,
    error: String(raw.error || '').trim(),
  }
}

function normalizeJob(raw: RawAutoEditJob): NormalizedJob | null {
  const id = String(raw?.id || raw?.job_id || '').trim()
  if (!id) return null
  const status = normalizeJobStatus(raw.status)
  const stMeta = resolveJobStatusMeta(status)
  const kindMeta = resolveJobKind(raw.kind || raw.job_kind || raw.type || raw.task_type)
  const rawPct =
    typeof raw.progress === 'number'
      ? raw.progress
      : typeof raw.pct === 'number'
        ? raw.pct
        : 0
  const progress =
    status === 'done'
      ? 100
      : Math.max(0, Math.min(100, Math.round(rawPct > 0 && rawPct <= 1 ? rawPct * 100 : rawPct)))
  const stage = String(
    raw.stage_label || raw.stage || raw.current_stage || raw.message || '',
  ).trim()
  const explicitAssetId = String(raw.output_asset_id || raw.result?.output_asset_id || '').trim()
  const outputUrl = String(
    raw.output_signed_url ||
      raw.result?.output_signed_url ||
      raw.output_url ||
      raw.result?.output_url ||
      raw.video_url ||
      raw.result?.video_url ||
      assetIdToRawUrl(explicitAssetId) ||
      '',
  ).trim()
  const proxyUrl = String(raw.result?.proxy_signed_url || raw.result?.proxy_url || '').trim()
  const outputAssetId = explicitAssetId || extractAssetIdFromUrl(outputUrl)
  const { timeline: detailTimeline, rawText: detailRaw } = parseDetailJson(
    raw.detail_json ?? raw.detail,
  )

  return {
    id,
    projectId: String(raw.project_id || '').trim(),
    projectTitle: String(raw.project_title || raw.title || raw.name || '').trim(),
    kind: kindMeta.kind,
    kindLabel: kindMeta.label,
    kindTone: kindMeta.tone,
    status,
    statusLabel: stMeta.label,
    statusTone: stMeta.tone,
    stage,
    progress,
    error: String(raw.error || raw.error_message || '').trim(),
    outputAssetId,
    outputUrl,
    proxyUrl,
    detailTimeline,
    detailRaw,
    updatedAt: raw.updated_at ?? raw.finished_at ?? raw.completed_at ?? raw.created_at ?? null,
  }
}

function extractList<T>(res: unknown, keys: readonly string[]): T[] {
  if (Array.isArray(res)) return res as T[]
  if (res && typeof res === 'object') {
    const obj = res as Record<string, unknown>
    for (const k of keys) {
      if (Array.isArray(obj[k])) return obj[k] as T[]
    }
  }
  return []
}

function buildPlayableMediaUrl(rawUrl: string): string {
  const url = rawUrl.trim()
  if (!url) return ''
  if (
    url.startsWith('blob:') ||
    url.startsWith('data:') ||
    url.startsWith('http://') ||
    url.startsWith('https://')
  ) {
    return url
  }
  if (!url.startsWith('/api/')) return url
  if (/[?&](?:token|sig|signature)=/i.test(url)) return url
  const tok = getConsoleToken()
  if (!tok) return url
  const sep = url.includes('?') ? '&' : '?'
  return `${url}${sep}token=${encodeURIComponent(tok)}`
}

function sanitizeFilename(title: string): string {
  const cleaned = title.replace(/[\\/:*?"<>|]+/g, '_').trim()
  return `${cleaned || 'auto_edit_video'}.mp4`
}

function triggerVideoDownload(rawUrl: string, title: string): void {
  const href = buildPlayableMediaUrl(rawUrl)
  if (!href) return
  const a = document.createElement('a')
  a.href = href
  a.download = sanitizeFilename(title)
  a.rel = 'noopener noreferrer'
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
}

function platformLabel(platform: string): string {
  switch (platform.toLowerCase()) {
    case 'douyin':
      return t('liveStd.k0543')
    case 'xiaohongshu':
    case 'xhs':
      return t('liveStd.k0547')
    case 'bilibili':
      return t('liveStd.k0546')
    case 'kuaishou':
      return t('liveStd.k0545')
    case 'wechat_channels':
      return t('liveStd.k0544')
    default:
      return platform
  }
}

export default function AutoEditProjectsTab({ onOpenProject }: AutoEditProjectsTabProps) {
  const [lang] = useLang()
  const { user } = useAuth()
  const navigate = useNavigate()
  const { activePlatform, platforms, setActivePlatform } = usePlatform()
  const pageActive = usePageActive()
  const userId = user?.id ? String(user.id) : ''

  // Keep API records intact; derive translated presentation without refetching or
  // resetting filters, expanded rows, or active work when the language changes.
  const [rawProjects, setProjects] = useState<RawAutoEditProject[]>([])
  const [rawJobs, setJobs] = useState<RawAutoEditJob[]>([])
  const projects = useMemo(
    () => rawProjects.map(normalizeProject).filter((item): item is NormalizedProject => item !== null),
    [rawProjects, lang],
  )
  const jobs = useMemo(
    () => rawJobs.map(normalizeJob).filter((item): item is NormalizedJob => item !== null),
    [rawJobs, lang],
  )
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [actionError, setActionError] = useState<unknown>(null)

  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [modeFilter, setModeFilter] = useState<string>('all')
  const [searchKeyword, setSearchKeyword] = useState<string>('')
  const [handoffPlatformMap, setHandoffPlatformMap] = useState<Record<string, string>>({})

  const [previewTarget, setPreviewTarget] = useState<PreviewTarget | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<NormalizedProject | null>(null)
  const [deletingId, setDeletingId] = useState<string>('')
  const [cancelingId, setCancelingId] = useState<string>('')
  const [retryingKey, setRetryingKey] = useState<string>('')
  const [expandedJobs, setExpandedJobs] = useState<Record<string, boolean>>({})

  const pollTimerRef = useRef<number | null>(null)
  const inFlightRef = useRef(false)
  const mountedRef = useRef(true)
  const prevPageActiveRef = useRef(pageActive)

  const clearPollTimer = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current)
      pollTimerRef.current = null
    }
  }, [])

  const loadAll = useCallback(
    async (silent = false) => {
      if (!userId || !getConsoleToken()) {
        setProjects([])
        setJobs([])
        setLoading(false)
        setRefreshing(false)
        return
      }
      if (inFlightRef.current) return
      inFlightRef.current = true
      if (!silent) {
        setRefreshing(true)
        setError(null)
      }

      try {
        const [projRes, jobRes] = await Promise.all([
          api.get<unknown>('/api/auto_edit/projects'),
          api.get<unknown>('/api/auto_edit/jobs'),
        ])
        if (!mountedRef.current) return

        const parsedProjects = extractList<RawAutoEditProject>(projRes, ['projects', 'items', 'data'])
        const parsedJobs = extractList<RawAutoEditJob>(jobRes, ['jobs', 'items', 'data'])

        setProjects(parsedProjects)
        setJobs(parsedJobs)
        setError(null)
      } catch (err) {
        if (!mountedRef.current) return
        if (!silent) {
          setError(err)
        }
      } finally {
        inFlightRef.current = false
        if (mountedRef.current) {
          setLoading(false)
          setRefreshing(false)
        }
      }
    },
    [userId],
  )

  // 租户登录 / 切换 / 登出时严格隔离重置状态并加载
  useEffect(() => {
    mountedRef.current = true
    clearPollTimer()
    setProjects([])
    setJobs([])
    setError(null)
    setActionError(null)
    setPreviewTarget(null)
    setDeleteTarget(null)
    setDeletingId('')
    setCancelingId('')
    setRetryingKey('')
    setExpandedJobs({})
    setHandoffPlatformMap({})
    setStatusFilter('all')
    setModeFilter('all')
    setSearchKeyword('')
    setLoading(Boolean(userId))

    if (userId && getConsoleToken()) {
      void loadAll(false)
    }

    const onJobChanged = () => {
      if (!mountedRef.current) return
      void loadAll(true)
    }
    window.addEventListener(JOB_CHANGED_EVENT, onJobChanged)

    return () => {
      mountedRef.current = false
      window.removeEventListener(JOB_CHANGED_EVENT, onJobChanged)
      clearPollTimer()
    }
  }, [userId, loadAll, clearPollTimer])

  // 页面从隐藏切换回可见时静默补刷一次
  useEffect(() => {
    const wasActive = prevPageActiveRef.current
    prevPageActiveRef.current = pageActive
    if (!wasActive && pageActive && userId && getConsoleToken()) {
      void loadAll(true)
    }
  }, [pageActive, userId, loadAll])

  // 当存在 queued / running 任务时每 3 秒静默轮询，无活跃任务时自动停止
  const activeJobCount = useMemo(
    () => jobs.filter((j) => isActiveJobStatus(j.status)).length,
    [jobs],
  )

  useEffect(() => {
    clearPollTimer()
    if (!userId || !pageActive || activeJobCount === 0) return

    let canceled = false
    const scheduleNext = () => {
      pollTimerRef.current = window.setTimeout(async () => {
        pollTimerRef.current = null
        if (canceled || !mountedRef.current) return
        if (typeof document === 'undefined' || !document.hidden) {
          await loadAll(true)
        }
        if (!canceled && mountedRef.current) {
          scheduleNext()
        }
      }, POLL_INTERVAL_MS)
    }
    scheduleNext()

    return () => {
      canceled = true
      clearPollTimer()
    }
  }, [activeJobCount, pageActive, userId, loadAll, clearPollTimer])

  // 交叉补全：将已完成渲染任务的成片地址反哺到对应工程，并将工程标题反哺到任务行
  const projectTitleMap = useMemo(() => {
    const m = new Map<string, string>()
    for (const p of projects) m.set(p.id, p.title)
    return m
  }, [projects])

  const projectMediaFromJobs = useMemo(() => {
    const m = new Map<string, { outputUrl: string; proxyUrl: string; outputAssetId: string }>()
    for (const j of jobs) {
      if (!j.projectId) continue
      const existing = m.get(j.projectId) ?? { outputUrl: '', proxyUrl: '', outputAssetId: '' }
      if (!existing.outputUrl && j.status === 'done' && j.outputUrl) {
        existing.outputUrl = j.outputUrl
      }
      if (!existing.outputAssetId && j.status === 'done' && j.outputAssetId) {
        existing.outputAssetId = j.outputAssetId
      }
      if (!existing.proxyUrl && j.proxyUrl) {
        existing.proxyUrl = j.proxyUrl
      }
      if (existing.outputUrl || existing.proxyUrl || existing.outputAssetId) {
        m.set(j.projectId, existing)
      }
    }
    return m
  }, [jobs])

  const enrichedProjects = useMemo(() => {
    return projects.map((p) => {
      const fromJob = projectMediaFromJobs.get(p.id)
      const outputUrl = p.outputUrl || fromJob?.outputUrl || ''
      const outputAssetId =
        p.outputAssetId || fromJob?.outputAssetId || extractAssetIdFromUrl(outputUrl)
      return {
        ...p,
        outputAssetId,
        outputUrl,
        proxyUrl: p.proxyUrl || fromJob?.proxyUrl || '',
      }
    })
  }, [projects, projectMediaFromJobs])

  const filteredProjects = useMemo(() => {
    const kw = searchKeyword.trim().toLowerCase()
    const platLock = activePlatform && activePlatform !== 'all' ? activePlatform : ''
    return enrichedProjects.filter((p) => {
      if (platLock && p.platform && p.platform !== platLock) return false
      if (statusFilter !== 'all' && p.status !== statusFilter) return false
      if (modeFilter !== 'all' && p.modeKey !== modeFilter) return false
      if (kw) {
        const hay = `${p.title} ${p.id} ${p.modeLabel} ${platformLabel(p.platform)}`.toLowerCase()
        if (!hay.includes(kw)) return false
      }
      return true
    })
  }, [enrichedProjects, activePlatform, statusFilter, modeFilter, searchKeyword])

  const publishPlatformOptions = useMemo(() => {
    const fallback = [
      { value: 'douyin', label: t('liveStd.k0543') },
      { value: 'xiaohongshu', label: t('liveStd.k0547') },
      { value: 'bilibili', label: t('liveStd.k0546') },
      { value: 'kuaishou', label: t('liveStd.k0545') },
      { value: 'wechat_channels', label: t('liveStd.k0544') },
    ]
    if (!Array.isArray(platforms) || platforms.length === 0) return fallback
    const opts = platforms
      .filter((pf) => pf.platform_id && pf.platform_id !== 'all')
      .map((pf) => ({ value: pf.platform_id, label: platformDisplayName(pf, lang) || platformLabel(pf.platform_id) }))
    return opts.length > 0 ? opts : fallback
  }, [platforms, lang])

  const handleDeliverToPublish = (project: NormalizedProject, targetPlatform: string) => {
    if (!userId) return
    const plat = targetPlatform || 'douyin'
    setPublishHandoff({
      ownerId: userId,
      platform: plat,
      sourceLabel: t('liveStd.k0741'),
      source: 'auto_edit',
      title: project.title,
      mediaAssetIds: project.outputAssetId ? [project.outputAssetId] : undefined,
      mediaType: 'video',
    })
    if (activePlatform === 'all') {
      setActivePlatform(plat)
    }
    toast.success(t('liveStd.k0855', { v0: project.title, v1: platformLabel(plat) }))
    if (plat === 'douyin') {
      navigate('/content?tab=publish')
    } else if (plat === 'xiaohongshu') {
      navigate('/platform-hub?tab=editor')
    } else {
      navigate('/platform-hub')
    }
  }

  const handleRetryRender = async (job: NormalizedJob, forceSoftware: boolean) => {
    if (!job.projectId) return
    const key = `${job.id}:${forceSoftware ? 'sw' : 'auto'}`
    setRetryingKey(key)
    setActionError(null)
    try {
      const k = String(job.kind || '').toLowerCase()
      if (k === 'analyze') {
        await api.post(`/api/auto_edit/projects/${encodeURIComponent(job.projectId)}/analyze`, {})
      } else {
        const quality = k === 'render_proxy' || k === 'proxy' ? 'proxy_540p' : 'master_1080p'
        await api.post(`/api/auto_edit/projects/${encodeURIComponent(job.projectId)}/render`, {
          quality,
          force_software: forceSoftware,
        })
      }
      toast.success(
        forceSoftware ? t('liveStd.k0928') : t('liveStd.k0927'),
      )
      window.dispatchEvent(new CustomEvent(JOB_CHANGED_EVENT))
      await loadAll(true)
    } catch (err) {
      if (mountedRef.current) setActionError(err)
    } finally {
      if (mountedRef.current) setRetryingKey('')
    }
  }

  const handleDeleteConfirm = async () => {
    if (!deleteTarget) return
    const target = deleteTarget
    setDeletingId(target.id)
    setActionError(null)
    try {
      await api.del(`/api/auto_edit/projects/${encodeURIComponent(target.id)}`)
      if (!mountedRef.current) return
      setDeleteTarget(null)
      setProjects((prev) => prev.filter((item) => String(item?.id || item?.project_id || '').trim() !== target.id))
      window.dispatchEvent(new CustomEvent(JOB_CHANGED_EVENT))
      void loadAll(true)
    } catch (err) {
      if (mountedRef.current) setActionError(err)
    } finally {
      if (mountedRef.current) setDeletingId('')
    }
  }

  const handleCancelJob = async (jobId: string) => {
    setCancelingId(jobId)
    setActionError(null)
    try {
      await api.post(`/api/auto_edit/jobs/${encodeURIComponent(jobId)}/cancel`)
      window.dispatchEvent(new CustomEvent(JOB_CHANGED_EVENT))
      await loadAll(true)
    } catch (err) {
      if (mountedRef.current) setActionError(err)
    } finally {
      if (mountedRef.current) setCancelingId('')
    }
  }

  return (
    <div className="ae-shell">
      {/* 顶部紧凑工具栏 */}
      <div className="ae-projects-toolbar">
        <div className="ae-title-group">
          <h3>{t('liveStd.k0926')}</h3>
          <HelpTipPopover
            size="sm"
            title={t('liveStd.k0925')}
            content={t('liveStd.k0924')}
          />
          {activeJobCount > 0 && (
            <Badge tone="info">{t('liveStd.k0923')} {activeJobCount} {t('liveStd.k0922')}</Badge>
          )}
        </div>
        <div className="ae-stat-strip">
          <Button size="sm" onClick={() => void loadAll(false)} busy={refreshing}>
            {t('liveStd.k0625')}
          </Button>
        </div>
      </div>

      <ErrorBox
        error={error || actionError}
        onRetry={() => void loadAll(false)}
        onClose={() => {
          setError(null)
          setActionError(null)
        }}
      />

      {loading && projects.length === 0 && jobs.length === 0 ? (
        <Loading label={t('liveStd.k0921')} />
      ) : (
        <>
          {/* 工程卡片列表 */}
          <Card
            title={t('liveStd.k0920')}
            actions={
              <div className="ae-stat-strip">
                <Badge tone="neutral">
                  {filteredProjects.length === enrichedProjects.length
                    ? t('liveStd.k0919', { v0: enrichedProjects.length })
                    : t('liveStd.k0918', { v0: filteredProjects.length, v1: enrichedProjects.length })}
                </Badge>
              </div>
            }
          >
            {enrichedProjects.length > 0 && (
              <div
                style={{
                  display: 'flex',
                  flexWrap: 'wrap',
                  gap: 8,
                  alignItems: 'center',
                  marginBottom: 12,
                }}
              >
                <div style={{ flex: '1 1 200px', minWidth: 160 }}>
                  <Input
                    value={searchKeyword}
                    onChange={setSearchKeyword}
                    placeholder={t('liveStd.k0917')}
                  />
                </div>
                <div style={{ width: 130 }}>
                  <Select
                    value={statusFilter}
                    onChange={setStatusFilter}
                    options={[
                      { value: 'all', label: t('liveStd.k0916') },
                      { value: 'done', label: t('liveStd.k0843') },
                      { value: 'rendering', label: t('liveStd.k0915') },
                      { value: 'analyzing', label: t('liveStd.k0782') },
                      { value: 'ready', label: t('liveStd.k0914') },
                      { value: 'draft', label: t('liveStd.k0913') },
                      { value: 'error', label: t('liveStd.k0912') },
                    ]}
                  />
                </div>
                <div style={{ width: 136 }}>
                  <Select
                    value={modeFilter}
                    onChange={setModeFilter}
                    options={[
                      { value: 'all', label: t('liveStd.k0911') },
                      { value: 'live_highlight', label: t('liveStd.k0910') },
                      { value: 'talking_head', label: t('liveStd.k0909') },
                      { value: 'viral_mashup', label: t('liveStd.k0908') },
                      { value: 'post_package', label: t('liveStd.k0907') },
                    ]}
                  />
                </div>
                {(statusFilter !== 'all' || modeFilter !== 'all' || searchKeyword.trim()) && (
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => {
                      setStatusFilter('all')
                      setModeFilter('all')
                      setSearchKeyword('')
                    }}
                  >
                    {t('liveStd.k0906')}
                  </Button>
                )}
              </div>
            )}

            {enrichedProjects.length === 0 ? (
              <Empty
                label={t('liveStd.k0905')}
                hint={t('liveStd.k0904')}
              />
            ) : filteredProjects.length === 0 ? (
              <Empty
                label={t('liveStd.k0903')}
                hint={t('liveStd.k0902')}
              />
            ) : (
              <div className="ae-project-grid">
                {filteredProjects.map((p) => {
                  const previewUrl = p.outputUrl || p.proxyUrl
                  const isFinal = Boolean(p.outputUrl)
                  const canDeliver = isFinal && Boolean(p.outputAssetId || p.outputUrl)
                  const selectedAggPlatform =
                    handoffPlatformMap[p.id] ||
                    (p.platform && publishPlatformOptions.some((o) => o.value === p.platform)
                      ? p.platform
                      : publishPlatformOptions[0]?.value || 'douyin')
                  return (
                    <article key={p.id} className="ae-project-card">
                      <div className="ae-project-card-hd">
                        <div className="ae-project-title" title={p.title}>
                          {p.title}
                        </div>
                        <Badge tone={p.statusTone}>{p.statusLabel}</Badge>
                      </div>

                      <div className="ae-project-meta">
                        <Badge tone={p.modeTone}>{p.modeLabel}</Badge>
                        {p.platform && (activePlatform === 'all' || p.platform === activePlatform) && (
                          <Badge tone="neutral">{platformLabel(p.platform)}</Badge>
                        )}
                        {p.durationSec > 0 && (
                          <span className="ae-mini-chip">⏱ {formatDuration(p.durationSec)}</span>
                        )}
                        <span title={fmtTime(p.updatedAt)}>
                          {t('liveStd.k0901')} {ago(p.updatedAt)}
                        </span>
                      </div>

                      <div className="ae-project-actions">
                        <Button
                          size="sm"
                          kind="primary"
                          onClick={() => onOpenProject(p.id)}
                        >
                          {t('liveStd.k0900')}
                        </Button>
                        {previewUrl && (
                          <>
                            <Button
                              size="sm"
                              onClick={() =>
                                setPreviewTarget({
                                  title: p.title,
                                  url: previewUrl,
                                  isFinal,
                                })
                              }
                            >
                              {isFinal ? t('liveStd.k0899') : t('liveStd.k0898')}
                            </Button>
                            <Button
                              size="sm"
                              kind="ghost"
                              onClick={() => triggerVideoDownload(previewUrl, p.title)}
                            >
                              {t('liveStd.k0887')}
                            </Button>
                          </>
                        )}
                        {canDeliver && activePlatform !== 'all' && (
                          <Button
                            size="sm"
                            kind="primary"
                            onClick={() => handleDeliverToPublish(p, activePlatform)}
                          >
                            {t('workbenchUi.publish.send', { platform: platformLabel(activePlatform) })}
                          </Button>
                        )}
                        {canDeliver && activePlatform === 'all' && (
                          <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                            <select
                              className="input"
                              aria-label={t('liveStd.k0897')}
                              value={selectedAggPlatform}
                              onChange={(e) =>
                                setHandoffPlatformMap((prev) => ({
                                  ...prev,
                                  [p.id]: e.target.value,
                                }))
                              }
                              style={{ height: 28, fontSize: 12, padding: '0 6px' }}
                            >
                              {publishPlatformOptions.map((opt) => (
                                <option key={opt.value} value={opt.value}>
                                  {opt.label}
                                </option>
                              ))}
                            </select>
                            <Button
                              size="sm"
                              kind="primary"
                              onClick={() => handleDeliverToPublish(p, selectedAggPlatform)}
                            >
                              {t('liveStd.k0896')}
                            </Button>
                          </div>
                        )}
                        <Button
                          size="sm"
                          kind="danger"
                          busy={deletingId === p.id}
                          onClick={() => setDeleteTarget(p)}
                        >
                          {t('liveStd.k0503')}
                        </Button>
                      </div>
                    </article>
                  )
                })}
              </div>
            )}
          </Card>

          {/* 分析 / 渲染任务列表 */}
          <Card
            title={t('liveStd.k0895')}
            actions={
              <div className="ae-stat-strip">
                {activeJobCount > 0 && <Badge tone="info">{t('liveStd.k0894')} {activeJobCount}</Badge>}
                <Badge tone="neutral">{t('liveStd.k0011')} {jobs.length} {t('liveStd.k0893')}</Badge>
              </div>
            }
          >
            {jobs.length === 0 ? (
              <Empty
                label={t('liveStd.k0892')}
                hint={t('liveStd.k0891')}
              />
            ) : (
              <div className="ae-progress-wrap">
                {jobs.map((job) => {
                  const active = isActiveJobStatus(job.status)
                  const resolvedTitle =
                    job.projectTitle ||
                    (job.projectId ? projectTitleMap.get(job.projectId) : '') ||
                    t('liveStd.k0890', { v0: job.id.slice(0, 8) })
                  const fillClass =
                    job.status === 'done'
                      ? 'ae-progress-fill is-done'
                      : job.status === 'error'
                        ? 'ae-progress-fill is-error'
                        : job.status === 'canceled'
                          ? 'ae-progress-fill is-canceled'
                          : 'ae-progress-fill'

                  return (
                    <div
                      key={job.id}
                      style={{
                        padding: '10px 12px',
                        borderRadius: 'var(--radius)',
                        background: 'var(--bg3)',
                        border: '1px solid var(--line)',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 8,
                      }}
                    >
                      <div className="ae-progress-head">
                        <div className="ae-project-meta" style={{ gap: 8 }}>
                          <Badge tone={job.kindTone}>{job.kindLabel}</Badge>
                          <strong style={{ fontSize: 13, color: 'var(--fg)' }}>
                            {resolvedTitle}
                          </strong>
                          <Badge tone={job.statusTone}>{job.statusLabel}</Badge>
                          <span className="ae-mini-chip">{job.progress}%</span>
                        </div>

                        <div className="ae-stat-strip">
                          {active && (
                            <Button
                              size="sm"
                              kind="danger"
                              busy={cancelingId === job.id}
                              onClick={() => void handleCancelJob(job.id)}
                            >
                              {t('liveStd.k0889')}
                            </Button>
                          )}
                          {job.status === 'done' && job.outputUrl && (
                            <>
                              <Button
                                size="sm"
                                kind="ghost"
                                onClick={() =>
                                  setPreviewTarget({
                                    title: resolvedTitle,
                                    url: job.outputUrl,
                                    isFinal: true,
                                  })
                                }
                              >
                                {t('liveStd.k0888')}
                              </Button>
                              <Button
                                size="sm"
                                kind="ghost"
                                onClick={() => triggerVideoDownload(job.outputUrl, resolvedTitle)}
                              >
                                {t('liveStd.k0887')}
                              </Button>
                            </>
                          )}
                          {job.projectId && (
                            <Button
                              size="sm"
                              kind="ghost"
                              onClick={() => onOpenProject(job.projectId)}
                            >
                              {t('liveStd.k0886')}
                            </Button>
                          )}
                        </div>
                      </div>

                      <div
                        className="ae-progress-track"
                        role="progressbar"
                        aria-valuenow={job.progress}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-label={t('liveStd.k0885', { v0: resolvedTitle, v1: job.progress })}
                      >
                        <div
                          className={fillClass}
                          style={{ width: `${job.progress}%` }}
                        />
                      </div>

                      <div className="ae-progress-head" style={{ fontSize: 12, color: 'var(--fg2)' }}>
                        <span>{t('liveStd.k0884')}{jobStageLabel(job)}</span>
                        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
                          {(job.detailTimeline.length > 0 || job.detailRaw) && (
                            <button
                              type="button"
                              onClick={() =>
                                setExpandedJobs((prev) => ({ ...prev, [job.id]: !prev[job.id] }))
                              }
                              style={{
                                border: 'none',
                                background: 'transparent',
                                color: 'var(--accent, #60a5fa)',
                                fontSize: 11.5,
                                cursor: 'pointer',
                                padding: 0,
                              }}
                            >
                              {expandedJobs[job.id] ? t('liveStd.k0883') : t('liveStd.k0882')}
                            </button>
                          )}
                          <span title={fmtTime(job.updatedAt)}>
                            {ago(job.updatedAt)}
                          </span>
                        </div>
                      </div>

                      {job.status === 'error' && (() => {
                        const errInfo = formatAutoEditError(job.error)
                        return (
                          <div
                            style={{
                              padding: '8px 10px',
                              borderRadius: 'var(--radius-sm)',
                              background: 'var(--err-bg)',
                              border: '1px solid var(--err-line)',
                              color: 'var(--bad)',
                              fontSize: 12,
                              lineHeight: 1.45,
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 6,
                              wordBreak: 'break-word',
                            }}
                          >
                            <div style={{ fontWeight: 600 }}>⚠️ {errInfo.summary}</div>
                            {errInfo.hint && (
                              <div style={{ color: 'var(--fg2)', fontSize: 11.5 }}>{errInfo.hint}</div>
                            )}
                            {job.error && (
                              <div style={{ fontSize: 11.5, opacity: 0.9 }}>{job.error}</div>
                            )}
                            {job.projectId && (
                              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 2 }}>
                                <Button
                                  size="sm"
                                  kind="primary"
                                  busy={retryingKey === `${job.id}:auto`}
                                  onClick={() => void handleRetryRender(job, false)}
                                >
                                  {t('liveStd.k0881')}
                                </Button>
                                <Button
                                  size="sm"
                                  kind="ghost"
                                  busy={retryingKey === `${job.id}:sw`}
                                  onClick={() => void handleRetryRender(job, true)}
                                >
                                  {t('liveStd.k0880')}
                                </Button>
                              </div>
                            )}
                          </div>
                        )
                      })()}

                      {job.status !== 'error' && job.error && (
                        <div
                          style={{
                            padding: '6px 9px',
                            borderRadius: 'var(--radius-sm)',
                            background: 'var(--err-bg)',
                            border: '1px solid var(--err-line)',
                            color: 'var(--bad)',
                            fontSize: 12,
                            lineHeight: 1.45,
                            wordBreak: 'break-word',
                          }}
                        >
                          {job.error}
                        </div>
                      )}

                      {expandedJobs[job.id] && (job.detailTimeline.length > 0 || job.detailRaw) && (
                        <div
                          style={{
                            padding: '8px 10px',
                            borderRadius: 'var(--radius-sm)',
                            background: 'var(--bg2)',
                            border: '1px solid var(--line)',
                            fontSize: 11.5,
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 6,
                          }}
                        >
                          <div style={{ fontWeight: 600, color: 'var(--fg)' }}>
                            {t('liveStd.k0879')}
                          </div>
                          {job.detailTimeline.length > 0 ? (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                              {job.detailTimeline.map((entry, idx) => (
                                <div
                                  key={`${job.id}-tl-${idx}`}
                                  style={{
                                    display: 'flex',
                                    alignItems: 'flex-start',
                                    justifyContent: 'space-between',
                                    gap: 8,
                                    paddingLeft: 8,
                                    borderLeft: '2px solid var(--line)',
                                  }}
                                >
                                  <div style={{ minWidth: 0, flex: 1 }}>
                                    <span style={{ fontWeight: 600, color: 'var(--fg)' }}>
                                      {workbenchStageLabel(entry.stage)}
                                    </span>
                                    {entry.status && (
                                      <span style={{ marginLeft: 6, color: 'var(--fg3)' }}>
                                        [{workbenchStatusLabel(entry.status)}]
                                      </span>
                                    )}
                                    {entry.message && (
                                      <div style={{ color: 'var(--fg2)', marginTop: 2, wordBreak: 'break-word' }}>
                                        {entry.message}
                                      </div>
                                    )}
                                  </div>
                                  <div style={{ color: 'var(--fg3)', whiteSpace: 'nowrap', flexShrink: 0 }}>
                                    {typeof entry.durationMs === 'number'
                                      ? entry.durationMs >= 1000
                                        ? `${(entry.durationMs / 1000).toFixed(1)}s`
                                        : `${entry.durationMs}ms`
                                      : entry.ts
                                        ? fmtTime(entry.ts)
                                        : ''}
                                  </div>
                                </div>
                              ))}
                            </div>
                          ) : (
                            <pre
                              style={{
                                margin: 0,
                                whiteSpace: 'pre-wrap',
                                wordBreak: 'break-word',
                                color: 'var(--fg2)',
                                maxHeight: 220,
                                overflowY: 'auto',
                              }}
                            >
                              {job.detailRaw}
                            </pre>
                          )}
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
          </Card>
        </>
      )}

      {/* 成片 / 代理视频原比例预览弹窗 */}
      <Modal
        open={Boolean(previewTarget)}
        title={
          previewTarget
            ? `${previewTarget.isFinal ? t('liveStd.k0878') : t('liveStd.k0877')} · ${previewTarget.title}`
            : t('liveStd.k0876')
        }
        onClose={() => setPreviewTarget(null)}
        width={780}
        footer={
          previewTarget ? (
            <>
              <Button
                onClick={() => triggerVideoDownload(previewTarget.url, previewTarget.title)}
              >
                {t('liveStd.k0875')}
              </Button>
              <Button kind="primary" onClick={() => setPreviewTarget(null)}>
                {t('liveStd.k0040')}
              </Button>
            </>
          ) : undefined
        }
      >
        {previewTarget && (
          <div className="ae-video-stage">
            <video
              key={previewTarget.url}
              src={buildPlayableMediaUrl(previewTarget.url)}
              controls
              playsInline
              preload="metadata"
              style={{
                width: '100%',
                maxHeight: '70vh',
                objectFit: 'contain',
                background: '#000',
              }}
            />
          </div>
        )}
      </Modal>

      {/* 删除工程二次确认 */}
      <Confirm
        open={Boolean(deleteTarget)}
        title={t('liveStd.k0874')}
        body={
          deleteTarget
            ? t('liveStd.k0873', { v0: deleteTarget.title })
            : ''
        }
        confirmLabel={t('liveStd.k0342')}
        danger
        busy={Boolean(deleteTarget && deletingId === deleteTarget.id)}
        onConfirm={() => void handleDeleteConfirm()}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  )
}
