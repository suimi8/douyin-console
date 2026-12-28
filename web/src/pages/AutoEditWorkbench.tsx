import { t, useLang } from '../i18n'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../AuthContext'
import { platformDisplayName as localizePlatform, usePlatform } from '../PlatformContext'
import { MEDIA_ASSETS_CHANGED_EVENT, useMediaUpload } from '../MediaUploadContext'
import { readSessionDraft, writeSessionDraft, clearSessionDraft } from '../lib/draftStore'
import { setPublishHandoff } from '../lib/handoffStore'
import { StepStageBanner, StepWizardBar, StepWizardFooter, type WizardStepDef } from '../components/StepWizard'
import AutoEditStepEdit from '../components/AutoEditStepEdit'
import { toast } from '../components/Toast'
import { Badge, Button, Card, Empty, ErrorBox, Input, Loading, Page, Select, Toggle } from '../components/ui'
import {
  ASPECT_OPTIONS,
  AUTO_EDIT_MODES,
  DEFAULT_BANNER,
  DEFAULT_BGM,
  DEFAULT_CONCAT,
  DEFAULT_TTS,
  ENGINE_OPTIONS,
  REFRAME_OPTIONS,
  attributeAutoEditError,
  buildPlayableUrl,
  fmtSec,
  isJobActive,
  isJobDone,
  isJobFailed,
  platformDisplayName,
  type AspectRatio,
  type AiDirectorAnalysis,
  type AutoEditCapabilities,
  type AutoEditJobState,
  type AutoEditMode,
  type AutoEditSourceItem,
  type AutoEditStepId,
  type ConcatEffectItem,
  type EdlBannerConfig,
  type EdlBgmConfig,
  type EdlClip,
  type EdlConcatConfig,
  type EdlSubtitle,
  type EdlTtsConfig,
  type ReframeMode,
  type RenderEngineMode,
} from '../lib/autoEditTypes'
import '../styles/auto-edit.css'

export interface AutoEditWorkbenchProps {
  embedded?: boolean
  projectIdToLoad?: string | null
  loadNonce?: number
}

const DRAFT_KEY = 'auto-edit-workbench.v1'
const JOB_CHANGED_EVENT = 'auto-edit:job-changed'

interface WorkbenchDraft {
  step: AutoEditStepId
  projectId: string
  title: string
  mode: AutoEditMode
  platform: string
  aspectRatio: AspectRatio
  reframeMode: ReframeMode
  engine: RenderEngineMode
  concat: EdlConcatConfig
  subtitleStyle: string
  clips: EdlClip[]
  subtitles: EdlSubtitle[]
  banner: EdlBannerConfig
  bgm: EdlBgmConfig
  tts: EdlTtsConfig
  aiAnalysis: AiDirectorAnalysis | null
  proxyUrl: string
  outputUrl: string
  outputAssetId: string
  analyzedReady: boolean
  activeAnalyzeJobId: string
  activeProxyJobId: string
  activeMasterJobId: string
  forceSoftware: boolean
}

function makeEmptyDraft(defaultPlatform: string): WorkbenchDraft {
  return {
    step: 'step1_setup',
    projectId: '',
    title: t('liveStd.k0872'),
    mode: 'highlight',
    platform: defaultPlatform || 'douyin',
    aspectRatio: 'auto',
    reframeMode: 'auto',
    engine: 'auto',
    concat: { ...DEFAULT_CONCAT },
    subtitleStyle: 'viral_yellow',
    clips: [],
    subtitles: [],
    banner: { ...DEFAULT_BANNER },
    bgm: { ...DEFAULT_BGM },
    tts: { ...DEFAULT_TTS },
    aiAnalysis: null,
    proxyUrl: '',
    outputUrl: '',
    outputAssetId: '',
    analyzedReady: false,
    activeAnalyzeJobId: '',
    activeProxyJobId: '',
    activeMasterJobId: '',
    forceSoftware: false,
  }
}

function parseClipsFromEdl(rawClips: unknown, sources: AutoEditSourceItem[]): EdlClip[] {
  if (!Array.isArray(rawClips)) return []
  const byAsset = new Map(sources.filter((s) => s.asset_id).map((s) => [s.asset_id, s]))
  const bySeg = new Map(sources.filter((s) => s.segment_id).map((s) => [s.segment_id, s]))
  return rawClips
    .filter((x): x is Record<string, unknown> => Boolean(x && typeof x === 'object'))
    .map((c, idx) => {
      const aid = String(c.asset_id || '')
      const sid = String(c.segment_id || '')
      const src = (aid ? byAsset.get(aid) : undefined) || (sid ? bySeg.get(sid) : undefined)
      const dur = Number(c.duration_s || src?.duration_s || c.trim_end || c.end || 10)
      const tStart = Math.max(0, Number(c.trim_start ?? c.start ?? 0))
      const rawEnd = Number(c.trim_end ?? c.end ?? dur)
      const tEnd = rawEnd > tStart ? rawEnd : Math.max(tStart + 0.5, dur)
      return {
        id: String(c.id || `clip_${idx + 1}`),
        asset_id: aid || undefined,
        segment_id: sid || undefined,
        title: String(c.title || src?.title || t('liveStd.k0871', { v0: idx + 1 })),
        duration_s: Math.max(tEnd, dur),
        trim_start: Number(tStart.toFixed(2)),
        trim_end: Number(tEnd.toFixed(2)),
        volume: typeof c.volume === 'number' ? c.volume : 1.0,
        reframe_mode: (c.reframe_mode as ReframeMode) || undefined,
        zoom: typeof c.zoom === 'number' ? c.zoom : undefined,
        speed: typeof c.speed === 'number' ? c.speed : undefined,
        transition_in: typeof c.transition_in === 'string' ? c.transition_in : undefined,
        sfx: typeof c.sfx === 'string' ? c.sfx : undefined,
        effect: typeof c.effect === 'string' ? c.effect : undefined,
        role: typeof c.role === 'string' ? c.role : undefined,
        role_label: typeof c.role_label === 'string' ? c.role_label : undefined,
        callout: typeof c.callout === 'string' ? c.callout : undefined,
        reason: typeof c.reason === 'string' ? c.reason : undefined,
        deleted: Boolean(c.deleted),
        signed_url: String(c.signed_url || src?.signed_url || ''),
        width: Number(c.width || src?.width || 0),
        height: Number(c.height || src?.height || 0),
      }
    })
}

function parseSubtitlesFromEdl(rawSubs: unknown): EdlSubtitle[] {
  if (!Array.isArray(rawSubs)) return []
  return rawSubs
    .filter((x): x is Record<string, unknown> => Boolean(x && typeof x === 'object'))
    .map((s, idx) => ({
      id: String(s.id || `sub_${idx + 1}`),
      start: Number(s.start || 0),
      end: Math.max(Number(s.start || 0) + 0.1, Number(s.end || Number(s.start || 0) + 1.5)),
      text: String(s.text || ''),
      words: Array.isArray(s.words) ? (s.words as EdlSubtitle['words']) : undefined,
      is_hook: Boolean(s.is_hook),
      deleted: Boolean(s.deleted),
    }))
}

function buildEdlPayload(d: WorkbenchDraft): Record<string, unknown> {
  return {
    title: d.title,
    mode: d.mode,
    platform: d.platform,
    aspect_ratio: d.aspectRatio,
    reframe_mode: d.reframeMode,
    engine: d.engine || 'auto',
    concat: { ...DEFAULT_CONCAT, ...(d.concat || {}) },
    subtitle_style: d.subtitleStyle,
    clips: d.clips.map((c) => ({
      id: c.id,
      asset_id: c.asset_id || '',
      segment_id: c.segment_id || '',
      title: c.title,
      duration_s: c.duration_s,
      trim_start: c.trim_start,
      trim_end: c.trim_end,
      start: c.trim_start,
      end: c.trim_end,
      volume: c.volume,
      reframe_mode: c.reframe_mode || d.reframeMode,
      zoom: typeof c.zoom === 'number' ? c.zoom : 1.0,
      speed: typeof c.speed === 'number' ? c.speed : 1.0,
      transition_in: c.transition_in || '',
      sfx: c.sfx || '',
      effect: c.effect || '',
      role: c.role || '',
      role_label: c.role_label || '',
      callout: c.callout || '',
      reason: c.reason || '',
      deleted: Boolean(c.deleted),
    })),
    ai_analysis: d.aiAnalysis || undefined,
    subtitles: d.subtitles.map((s) => ({
      id: s.id,
      start: s.start,
      end: s.end,
      text: s.text,
      words: s.words || [],
      is_hook: Boolean(s.is_hook),
      deleted: Boolean(s.deleted),
    })),
    banner: { ...d.banner },
    bgm: {
      enabled: Boolean(d.bgm.enabled && d.bgm.asset_id),
      asset_id: d.bgm.asset_id || '',
      title: d.bgm.title || '',
      volume: d.bgm.volume,
      ducking: d.bgm.ducking,
      fade_out: d.bgm.fade_out,
    },
    tts: {
      enabled: Boolean(d.tts.enabled && d.tts.tts_file),
      text: d.tts.text,
      voice: d.tts.voice,
      rate: d.tts.rate,
      tts_file: d.tts.tts_file || '',
      volume: d.tts.volume,
      duration_s: d.tts.duration_s,
    },
  }
}

export default function AutoEditWorkbench(props: AutoEditWorkbenchProps) {
  const [lang] = useLang()
  const { embedded = false, projectIdToLoad = null, loadNonce = 0 } = props
  const { user } = useAuth()
  const navigate = useNavigate()
  const { activePlatform, platforms, setActivePlatform } = usePlatform()
  const { enqueueUploads } = useMediaUpload()

  const userId = user?.id ? String(user.id) : ''
  const isSpecificPlatform = Boolean(activePlatform && activePlatform !== 'all')
  const lockedPlatform = isSpecificPlatform ? activePlatform : ''

  const [draft, setDraft] = useState<WorkbenchDraft>(() => {
    const base = makeEmptyDraft(lockedPlatform || 'douyin')
    const saved = readSessionDraft<Partial<WorkbenchDraft>>(userId, DRAFT_KEY, {})
    return {
      ...base,
      ...saved,
      platform: lockedPlatform || saved.platform || base.platform,
      banner: { ...DEFAULT_BANNER, ...(saved.banner || {}) },
      bgm: { ...DEFAULT_BGM, ...(saved.bgm || {}) },
      tts: { ...DEFAULT_TTS, ...(saved.tts || {}) },
      concat: { ...DEFAULT_CONCAT, ...(saved.concat || {}) },
    }
  })

  const [caps, setCaps] = useState<AutoEditCapabilities | null>(null)
  const [concatEffects, setConcatEffects] = useState<ConcatEffectItem[]>([])
  const [sources, setSources] = useState<AutoEditSourceItem[]>([])
  const [sourcesLoading, setSourcesLoading] = useState(false)
  const [sourceKind, setSourceKind] = useState<'all' | 'video' | 'recording' | 'audio'>('video')
  const [sourceQuery, setSourceQuery] = useState('')
  const [error, setError] = useState<unknown>(null)
  const [saving, setSaving] = useState(false)
  const [ttsBusy, setTtsBusy] = useState(false)
  const [analyzeJob, setAnalyzeJob] = useState<AutoEditJobState | null>(null)
  const [proxyJob, setProxyJob] = useState<AutoEditJobState | null>(null)
  const [masterJob, setMasterJob] = useState<AutoEditJobState | null>(null)

  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const sourcesRef = useRef<AutoEditSourceItem[]>([])
  sourcesRef.current = sources
  const draftRef = useRef<WorkbenchDraft>(draft)
  draftRef.current = draft
  const lastTenantRef = useRef<string>(userId)

  const patchDraft = useCallback((patch: Partial<WorkbenchDraft> | ((prev: WorkbenchDraft) => WorkbenchDraft)) => {
    setDraft((prev) => (typeof patch === 'function' ? patch(prev) : { ...prev, ...patch }))
  }, [])

  // 租户切换/登出时严格隔离重置草稿，避免跨租户串数据
  useEffect(() => {
    if (lastTenantRef.current === userId) return
    lastTenantRef.current = userId
    const base = makeEmptyDraft(lockedPlatform || 'douyin')
    const saved = userId ? readSessionDraft<Partial<WorkbenchDraft>>(userId, DRAFT_KEY, {}) : {}
    setDraft({
      ...base,
      ...saved,
      platform: lockedPlatform || saved.platform || base.platform,
      banner: { ...DEFAULT_BANNER, ...(saved.banner || {}) },
      bgm: { ...DEFAULT_BGM, ...(saved.bgm || {}) },
      tts: { ...DEFAULT_TTS, ...(saved.tts || {}) },
      concat: { ...DEFAULT_CONCAT, ...(saved.concat || {}) },
    })
    setAnalyzeJob(null)
    setProxyJob(null)
    setMasterJob(null)
    setError(null)
  }, [userId, lockedPlatform])

  // 子平台切换时锁定目标发布平台（多平台视图严格隔离）
  useEffect(() => {
    if (lockedPlatform && draft.platform !== lockedPlatform) {
      patchDraft({ platform: lockedPlatform })
    }
  }, [lockedPlatform, draft.platform, patchDraft])

  // 自动写入会话级草稿（刷新页面 / 切换 Tab 不丢状态）
  useEffect(() => {
    if (!userId) return
    writeSessionDraft(userId, DRAFT_KEY, draft)
  }, [userId, draft])

  const loadSources = useCallback(async () => {
    if (!userId) return
    setSourcesLoading(true)
    try {
      const res = await api.get<{ items?: AutoEditSourceItem[] }>('/api/auto_edit/sources?limit=150')
      setSources(Array.isArray(res?.items) ? res.items : [])
    } catch {
      /* ignore transient */
    } finally {
      setSourcesLoading(false)
    }
  }, [userId])

  useEffect(() => {
    if (!userId) return
    void api.get<AutoEditCapabilities>('/api/auto_edit/capabilities').then((res) => {
      if (res) {
        setCaps(res)
        if (res.concat_available) {
          void api.get<{ items?: ConcatEffectItem[] }>('/api/auto_edit/concat/effects').then((ef) => {
            if (Array.isArray(ef?.items)) setConcatEffects(ef.items)
          }).catch(() => { /* ignore */ })
        }
      }
    }).catch(() => { /* ignore */ })
    void loadSources()
    const onChanged = () => { void loadSources() }
    window.addEventListener(MEDIA_ASSETS_CHANGED_EVENT, onChanged)
    return () => window.removeEventListener(MEDIA_ASSETS_CHANGED_EVENT, onChanged)
  }, [userId, loadSources])

  const loadProjectById = useCallback(async (pid: string, targetStep?: AutoEditStepId) => {
    if (!pid) return
    try {
      const res = await api.get<Record<string, unknown>>(`/api/auto_edit/projects/${encodeURIComponent(pid)}`)
      const proj = (res?.project as Record<string, unknown>) || res || {}
      const edl = (proj.edl as Record<string, unknown>) || {}
      const parsedClips = parseClipsFromEdl(edl.clips, sourcesRef.current)
      const parsedSubs = parseSubtitlesFromEdl(edl.subtitles)
      const banRaw = (edl.banner as Partial<EdlBannerConfig>) || {}
      const bgmRaw = (edl.bgm as Partial<EdlBgmConfig>) || {}
      const ttsRaw = (edl.tts as Partial<EdlTtsConfig>) || {}
      patchDraft((prev) => ({
        ...prev,
        step: targetStep || prev.step,
        projectId: String(proj.id || pid),
        title: String(proj.title || edl.title || prev.title),
        mode: (String(proj.mode || edl.mode || prev.mode) as AutoEditMode),
        platform: lockedPlatform || String(proj.platform || edl.platform || prev.platform),
        aspectRatio: (String(edl.aspect_ratio || prev.aspectRatio) as AspectRatio),
        reframeMode: (String(proj.reframe_mode || edl.reframe_mode || prev.reframeMode) as ReframeMode),
        engine: (String(edl.engine || prev.engine || 'auto') as RenderEngineMode),
        concat: { ...DEFAULT_CONCAT, ...prev.concat, ...((edl.concat as Partial<EdlConcatConfig>) || {}) },
        subtitleStyle: String(edl.subtitle_style || prev.subtitleStyle || 'viral_yellow'),
        clips: parsedClips.length > 0 ? parsedClips : prev.clips,
        subtitles: parsedSubs,
        banner: { ...DEFAULT_BANNER, ...banRaw },
        bgm: { ...DEFAULT_BGM, ...bgmRaw },
        tts: { ...DEFAULT_TTS, ...prev.tts, ...ttsRaw },
        aiAnalysis: (edl.ai_analysis as AiDirectorAnalysis) || prev.aiAnalysis || null,
        proxyUrl: String(proj.proxy_signed_url || proj.proxy_url || prev.proxyUrl || ''),
        outputUrl: String(proj.output_signed_url || proj.output_url || prev.outputUrl || ''),
        outputAssetId: String(proj.output_asset_id || prev.outputAssetId || ''),
        analyzedReady: prev.analyzedReady || parsedSubs.length > 0 || String(proj.status || '') === 'analyzed',
      }))
    } catch (err) {
      setError(err)
    }
  }, [lockedPlatform, patchDraft])

  useEffect(() => {
    if (!projectIdToLoad || !userId) return
    void loadProjectById(projectIdToLoad, 'step3_edit')
  }, [projectIdToLoad, loadNonce, userId, loadProjectById])

  // 后台任务轮询（刷新后仍可接续追踪 analyze / proxy / master）
  useEffect(() => {
    const ids = [
      { kind: 'analyze' as const, id: draft.activeAnalyzeJobId },
      { kind: 'proxy' as const, id: draft.activeProxyJobId },
      { kind: 'master' as const, id: draft.activeMasterJobId },
    ].filter((x) => Boolean(x.id))
    if (!userId || ids.length === 0) return

    let stopped = false
    let timer: number | null = null
    const poll = async () => {
      if (stopped) return
      let stillRunning = false
      for (const item of ids) {
        try {
          const res = await api.get<{ job?: AutoEditJobState }>(`/api/auto_edit/jobs/${encodeURIComponent(item.id)}`)
          const job = (res?.job || res) as AutoEditJobState
          if (!job || !job.id || stopped) continue
          if (item.kind === 'analyze') setAnalyzeJob(job)
          if (item.kind === 'proxy') setProxyJob(job)
          if (item.kind === 'master') setMasterJob(job)
          if (isJobActive(job)) {
            stillRunning = true
          } else {
            if (item.kind === 'analyze') {
              patchDraft({ activeAnalyzeJobId: '', analyzedReady: isJobDone(job) ? true : draftRef.current.analyzedReady })
              if (isJobDone(job) && draftRef.current.projectId) {
                toast.success(t('liveStd.k0870'))
                void loadProjectById(draftRef.current.projectId)
              }
            } else if (item.kind === 'proxy') {
              patchDraft({ activeProxyJobId: '', proxyUrl: job.output_signed_url || job.output_url || draftRef.current.proxyUrl })
              if (isJobDone(job)) toast.success(t('liveStd.k0869'))
            } else if (item.kind === 'master') {
              patchDraft({
                activeMasterJobId: '',
                outputUrl: job.output_signed_url || job.output_url || draftRef.current.outputUrl,
                outputAssetId: job.output_asset_id || draftRef.current.outputAssetId,
              })
              if (isJobDone(job)) {
                toast.success(t('liveStd.k0868'))
                if (draftRef.current.projectId) void loadProjectById(draftRef.current.projectId)
              }
            }
            window.dispatchEvent(new CustomEvent(JOB_CHANGED_EVENT))
          }
        } catch { /* ignore transient poll failure */ }
      }
      if (!stopped && stillRunning) timer = window.setTimeout(() => void poll(), 1600)
    }
    void poll()
    return () => {
      stopped = true
      if (timer !== null) window.clearTimeout(timer)
    }
  }, [userId, draft.activeAnalyzeJobId, draft.activeProxyJobId, draft.activeMasterJobId, loadProjectById, patchDraft])

  const toggleSourceClip = (src: AutoEditSourceItem) => {
    if (src.kind === 'audio') {
      patchDraft({
        bgm: { ...draft.bgm, enabled: true, asset_id: src.asset_id, title: src.title },
      })
      toast.success(t('liveStd.k0867', { v0: src.title }))
      return
    }
    const keyMatch = (c: EdlClip) =>
      (src.asset_id && c.asset_id === src.asset_id) ||
      (src.segment_id && c.segment_id === src.segment_id)
    const exists = draft.clips.some(keyMatch)
    if (exists) {
      patchDraft({ clips: draft.clips.filter((c) => !keyMatch(c)) })
      return
    }
    const dur = Math.max(0.5, Number(src.duration_s || 10))
    const nextClip: EdlClip = {
      id: `clip_${Date.now()}_${draft.clips.length + 1}`,
      asset_id: src.asset_id || undefined,
      segment_id: src.segment_id || undefined,
      title: src.title,
      duration_s: dur,
      trim_start: 0,
      trim_end: Number(dur.toFixed(2)),
      volume: 1.0,
      reframe_mode: draft.reframeMode,
      signed_url: src.signed_url,
      width: src.width,
      height: src.height,
    }
    patchDraft({ clips: [...draft.clips, nextClip] })
  }

  const handleUploadFiles = (files: File[], restrictKind?: 'video' | 'audio') => {
    enqueueUploads(files, {
      source: 'auto_edit',
      sourcePlatform: draft.platform || 'global',
      restrictKind,
      onAssetReady: (asset) => {
        void loadSources()
        if (asset.kind === 'video') {
          const dur = Math.max(0.5, Number(asset.duration_s || 10))
          patchDraft((prev) => {
            if (prev.clips.some((c) => c.asset_id === asset.id)) return prev
            return {
              ...prev,
              clips: [
                ...prev.clips,
                {
                  id: `clip_${Date.now()}_${prev.clips.length + 1}`,
                  asset_id: asset.id,
                  title: asset.title || asset.file_name || t('liveStd.k0866'),
                  duration_s: dur,
                  trim_start: 0,
                  trim_end: Number(dur.toFixed(2)),
                  volume: 1.0,
                  reframe_mode: prev.reframeMode,
                  signed_url: asset.signed_url || asset.url,
                  width: asset.width,
                  height: asset.height,
                },
              ],
            }
          })
        } else if (asset.kind === 'audio') {
          patchDraft((prev) => ({
            ...prev,
            bgm: { ...prev.bgm, enabled: true, asset_id: asset.id, title: asset.title || asset.file_name || t('liveStd.k0865') },
          }))
        }
      },
    })
  }

  const ensureProjectSaved = useCallback(async (overrideDraft?: WorkbenchDraft): Promise<string> => {
    const d = overrideDraft || draftRef.current
    setSaving(true)
    setError(null)
    try {
      const edl = buildEdlPayload(d)
      const summary = t('liveStd.k0864', { v0: d.clips.filter((c) => !c.deleted).length, v1: platformDisplayName(d.platform) })
      if (d.projectId) {
        await api.patch(`/api/auto_edit/projects/${encodeURIComponent(d.projectId)}`, {
          title: d.title,
          mode: d.mode,
          platform: d.platform,
          reframe_mode: d.reframeMode,
          source_summary: summary,
          edl,
        })
        return d.projectId
      }
      const res = await api.post<{ id?: string; project_id?: string }>('/api/auto_edit/projects', {
        title: d.title,
        mode: d.mode,
        platform: d.platform,
        reframe_mode: d.reframeMode,
        source_summary: summary,
        edl,
      })
      const pid = String(res?.id || res?.project_id || '')
      if (!pid) throw new Error(t('liveStd.k0863'))
      patchDraft({ projectId: pid })
      return pid
    } finally {
      setSaving(false)
    }
  }, [patchDraft])

  const handleStartAnalyze = async () => {
    if (draft.clips.filter((c) => !c.deleted).length === 0) {
      toast.warn(t('liveStd.k0862'))
      return
    }
    try {
      const pid = await ensureProjectSaved()
      patchDraft({ step: 'step2_analyze' })
      const res = await api.post<{ job_id?: string; job?: AutoEditJobState }>(
        `/api/auto_edit/projects/${encodeURIComponent(pid)}/analyze`,
        { mode: draft.mode, edl: buildEdlPayload(draft) },
      )
      const jid = String(res?.job_id || res?.job?.id || '')
      if (res?.job) setAnalyzeJob(res.job)
      if (jid) patchDraft({ activeAnalyzeJobId: jid })
      window.dispatchEvent(new CustomEvent(JOB_CHANGED_EVENT))
    } catch (err) {
      setError(err)
    }
  }

  const handleStartRender = async (quality: 'proxy_540p' | 'master_1080p', forceSw?: boolean) => {
    if (draft.clips.filter((c) => !c.deleted).length === 0) {
      toast.warn(t('liveStd.k0861'))
      return
    }
    try {
      const pid = await ensureProjectSaved()
      const useSw = forceSw !== undefined ? forceSw : draft.forceSoftware
      const res = await api.post<{ job_id?: string; job?: AutoEditJobState }>(
        `/api/auto_edit/projects/${encodeURIComponent(pid)}/render`,
        { quality, force_software: useSw, edl: buildEdlPayload(draft) },
      )
      const jid = String(res?.job_id || res?.job?.id || '')
      if (quality === 'proxy_540p') {
        if (res?.job) setProxyJob(res.job)
        if (jid) patchDraft({ activeProxyJobId: jid })
        toast.info(t('liveStd.k0860'))
      } else {
        if (res?.job) setMasterJob(res.job)
        if (jid) patchDraft({ activeMasterJobId: jid })
        toast.info(useSw ? t('liveStd.k0859') : t('liveStd.k0858'))
      }
      window.dispatchEvent(new CustomEvent(JOB_CHANGED_EVENT))
    } catch (err) {
      setError(err)
    }
  }

  const handleCancelJob = async (jobId: string) => {
    if (!jobId) return
    try {
      await api.post(`/api/auto_edit/jobs/${encodeURIComponent(jobId)}/cancel`)
      toast.info(t('liveStd.k0857'))
      window.dispatchEvent(new CustomEvent(JOB_CHANGED_EVENT))
    } catch (err) {
      setError(err)
    }
  }

  const handleSynthesizeTts = async () => {
    if (!draft.tts.text.trim()) return
    setTtsBusy(true)
    setError(null)
    try {
      const pid = await ensureProjectSaved()
      const res = await api.post<{
        tts_file?: string
        signed_url?: string
        duration_s?: number
        words?: Array<{ word: string; start: number; end: number }>
      }>(`/api/auto_edit/projects/${encodeURIComponent(pid)}/tts`, {
        text: draft.tts.text.trim(),
        voice: draft.tts.voice,
        rate: draft.tts.rate,
      })
      const fname = String(res?.tts_file || '')
      const url = String(res?.signed_url || '')
      const dur = Number(res?.duration_s || 0)
      patchDraft((prev) => {
        const nextSubs = prev.subtitles.length === 0 && prev.tts.text.trim()
          ? [{ id: `tts_sub_${Date.now()}`, start: 0, end: Math.max(1, dur || 3), text: prev.tts.text.trim(), words: res?.words || [] }]
          : prev.subtitles
        return {
          ...prev,
          tts: { ...prev.tts, enabled: true, tts_file: fname, signed_url: url, duration_s: dur },
          subtitles: nextSubs,
        }
      })
      toast.success(t('liveStd.k0856', { v0: dur.toFixed(1) }))
    } catch (err) {
      setError(err)
    } finally {
      setTtsBusy(false)
    }
  }

  const handleDeliverToPublish = (targetPlatform: string) => {
    if (!userId) return
    const plat = lockedPlatform || targetPlatform || 'douyin'
    setPublishHandoff({
      ownerId: userId,
      platform: plat,
      sourceLabel: t('liveStd.k0741'),
      source: 'auto_edit',
      title: draft.title,
      desc: draft.banner.subtitle || undefined,
      mediaAssetIds: draft.outputAssetId ? [draft.outputAssetId] : undefined,
      mediaType: 'video',
    })
    if (activePlatform === 'all') setActivePlatform(plat)
    toast.success(t('liveStd.k0855', { v0: draft.title, v1: platformDisplayName(plat) }))
    if (plat === 'douyin') navigate('/content?tab=publish')
    else if (plat === 'xiaohongshu') navigate('/platform-hub?tab=editor')
    else navigate('/platform-hub')
  }

  const handleNewProject = () => {
    clearSessionDraft(userId, DRAFT_KEY)
    setDraft(makeEmptyDraft(lockedPlatform || 'douyin'))
    setAnalyzeJob(null)
    setProxyJob(null)
    setMasterJob(null)
    setError(null)
    toast.info(t('liveStd.k0854'))
  }

  const activeClips = useMemo(() => draft.clips.filter((c) => !c.deleted), [draft.clips])
  const totalEstDuration = useMemo(
    () => activeClips.reduce((s, c) => s + Math.max(0.1, c.trim_end - c.trim_start), 0),
    [activeClips],
  )
  const audioSources = useMemo(() => sources.filter((s) => s.kind === 'audio'), [sources])

  const filteredSources = useMemo(() => {
    const kw = sourceQuery.trim().toLowerCase()
    return sources.filter((s) => {
      if (sourceKind === 'video' && (s.kind !== 'video' || s.source_type === 'recording_segment')) return false
      if (sourceKind === 'recording' && s.source_type !== 'recording_segment') return false
      if (sourceKind === 'audio' && s.kind !== 'audio') return false
      if (kw && !s.title.toLowerCase().includes(kw)) return false
      return true
    })
  }, [sources, sourceKind, sourceQuery])

  const platformOptions = useMemo(() => {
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
      .map((pf) => ({ value: pf.platform_id, label: localizePlatform(pf) || platformDisplayName(pf.platform_id) }))
    return opts.length > 0 ? opts : fallback
  }, [platforms, lang])

  const wizardSteps = useMemo<WizardStepDef<AutoEditStepId>[]>(() => [
    {
      id: 'step1_setup',
      title: t('liveStd.k0826'),
      desc: t('liveStd.k0853'),
      done: activeClips.length > 0,
      badge: activeClips.length > 0 ? t('liveStd.k0852', { v0: activeClips.length }) : t('liveStd.k0851'),
    },
    {
      id: 'step2_analyze',
      title: t('liveStd.k0850'),
      desc: t('liveStd.k0849'),
      done: draft.analyzedReady || isJobDone(analyzeJob),
      optional: true,
      badge: isJobActive(analyzeJob) ? `${Math.round((analyzeJob?.progress || 0) * 100)}%` : (draft.analyzedReady ? t('liveStd.k0387') : t('liveStd.k0477')),
    },
    {
      id: 'step3_edit',
      title: t('liveStd.k0848'),
      desc: t('liveStd.k0847'),
      done: activeClips.length > 0 && Boolean(draft.projectId),
      badge: draft.subtitles.filter((s) => !s.deleted).length > 0 ? t('liveStd.k0846', { v0: draft.subtitles.filter((s) => !s.deleted).length }) : undefined,
    },
    {
      id: 'step4_export',
      title: t('liveStd.k0845'),
      desc: t('liveStd.k0844'),
      done: Boolean(draft.outputUrl),
      badge: draft.outputUrl ? t('liveStd.k0843') : undefined,
    },
  ], [activeClips.length, draft.analyzedReady, draft.projectId, draft.subtitles, draft.outputUrl, analyzeJob, lang])

  const content = (
    <div className="ae-shell">
      {/* 顶部运行能力探测胶囊栏 */}
      <div className="ae-cap-bar">
        <div className="ae-cap-pills">
          <span className={`ae-cap-pill ${caps?.concat_available ? 'is-ok' : 'is-warn'}`}>
            {caps?.concat_available
              ? t('liveStd.k0841', { v0: concatEffects.length > 0 ? t('liveStd.k0842', { v0: concatEffects.length }) : '' })
              : t('liveStd.k0840')}
          </span>
          <span className={`ae-cap-pill ${caps?.ffmpeg ? 'is-ok' : 'is-bad'}`}>
            {caps?.ffmpeg ? t('liveStd.k0839') : t('liveStd.k0838')}
          </span>
          <span className={`ae-cap-pill ${caps?.preferred_encoder && caps.preferred_encoder !== 'libx264' ? 'is-info' : 'is-ok'}`}>
            {t('liveStd.k0837')}{caps?.preferred_encoder || t('liveStd.k0836')}
          </span>
          <span className={`ae-cap-pill ${caps?.asr_available ? 'is-ok' : 'is-warn'}`}>
            {caps?.asr_available ? t('liveStd.k0835') : t('liveStd.k0834')}
          </span>
          <span className={`ae-cap-pill ${caps?.tts_available ? 'is-ok' : 'is-warn'}`}>
            {caps?.tts_available ? t('liveStd.k0833') : t('liveStd.k0832')}
          </span>
          <span className={`ae-cap-pill ${caps?.cjk_font ? 'is-ok' : 'is-warn'}`}>
            {t('liveStd.k0831')}{caps?.cjk_font_name || (caps?.cjk_font ? t('liveStd.k0289') : t('liveStd.k0830'))}
          </span>
        </div>
        <div className="ae-stat-strip">
          {draft.projectId && <Badge tone="neutral">{t('liveStd.k0829')}{draft.projectId.slice(0, 8)}</Badge>}
          <Button size="sm" kind="ghost" onClick={handleNewProject}>{t('liveStd.k0828')}</Button>
        </div>
      </div>

      <StepWizardBar
        steps={wizardSteps}
        activeId={draft.step}
        onChange={(id) => patchDraft({ step: id })}
        flowKey="auto-edit-workbench"
        title={t('liveStd.k0827')}
      />

      <ErrorBox error={error} onClose={() => setError(null)} />

      {/* ==================== 第 1 步：选材与模式配置 ==================== */}
      {draft.step === 'step1_setup' && (
        <>
          <StepStageBanner
            stepNumber={1}
            title={t('liveStd.k0826')}
            subtitle={t('liveStd.k0825')}
          />

          <div className="ae-mode-grid">
            {AUTO_EDIT_MODES.map((m) => {
              const active = draft.mode === m.id
              return (
                <button
                  key={m.id}
                  type="button"
                  className={`ae-mode-card ${active ? 'is-active' : ''}`}
                  onClick={() => {
                    patchDraft((prev) => ({
                      ...prev,
                      mode: m.id,
                      reframeMode: m.id === 'three_stage' ? 'three_stage' : prev.reframeMode,
                      banner: m.id === 'three_stage'
                        ? { ...prev.banner, enabled: true, title: prev.banner.title || prev.title }
                        : prev.banner,
                    }))
                  }}
                >
                  <div className="ae-mode-card-hd">
                    <span className="ae-mode-card-title">{m.icon} {m.title}</span>
                    {active && <span className="ae-mode-check">✓</span>}
                  </div>
                  <div className="ae-mode-card-tag">{m.tag}</div>
                </button>
              )
            })}
          </div>

          <Card
            title={t('liveStd.k0824')}
            subtitle={t('liveStd.k0823')}
            actions={
              <div className="ae-source-toolbar">
                <div className="ae-seg-group">
                  {([
                    ['video', t('liveStd.k0822')],
                    ['recording', t('liveStd.k0821')],
                    ['audio', t('liveStd.k0820')],
                    ['all', t('liveStd.k0819')],
                  ] as const).map(([k, lb]) => (
                    <button
                      key={k}
                      type="button"
                      className={`ae-seg-btn ${sourceKind === k ? 'is-active' : ''}`}
                      onClick={() => setSourceKind(k)}
                    >
                      {lb}
                    </button>
                  ))}
                </div>
                <Input value={sourceQuery} onChange={setSourceQuery} placeholder={t('liveStd.k0818')} style={{ width: 150 }} />
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  accept="video/*,audio/*,.mp4,.mov,.webm,.mkv,.mp3,.wav,.m4a"
                  style={{ display: 'none' }}
                  onChange={(e) => {
                    const list = Array.from(e.target.files || [])
                    e.target.value = ''
                    if (list.length > 0) handleUploadFiles(list)
                  }}
                />
                <Button size="sm" kind="primary" onClick={() => fileInputRef.current?.click()}>{t('liveStd.k0817')}</Button>
                <Button size="sm" kind="ghost" busy={sourcesLoading} onClick={() => void loadSources()}>{t('liveStd.k0625')}</Button>
              </div>
            }
          >
            {sourcesLoading && sources.length === 0 ? (
              <Loading label={t('liveStd.k0816')} />
            ) : filteredSources.length === 0 ? (
              <Empty label={t('liveStd.k0815')} hint={t('liveStd.k0814')} />
            ) : (
              <div className="ae-source-grid">
                {filteredSources.map((src) => {
                  const key = src.asset_id || src.segment_id
                  const clipIdx = draft.clips.findIndex(
                    (c) => (src.asset_id && c.asset_id === src.asset_id) || (src.segment_id && c.segment_id === src.segment_id),
                  )
                  const isBgmSelected = src.kind === 'audio' && draft.bgm.asset_id === src.asset_id
                  const selected = clipIdx >= 0 || isBgmSelected
                  const orient = src.width && src.height
                    ? (src.height > src.width ? [t('liveStd.k0813'), 'is-portrait'] : src.width > src.height ? [t('liveStd.k0812'), 'is-landscape'] : [t('liveStd.k0811'), 'is-square'])
                    : null
                  return (
                    <div
                      key={`${src.source_type}:${key}`}
                      className={`ae-source-card ${selected ? 'is-selected' : ''}`}
                      onClick={() => toggleSourceClip(src)}
                    >
                      <div className="ae-source-thumb">
                        {src.poster_url ? <img src={buildPlayableUrl(src.poster_url)} alt="" /> : (src.kind === 'audio' ? '🎵' : '🎞️')}
                        {clipIdx >= 0 && <span className="ae-source-order">{clipIdx + 1}</span>}
                        {isBgmSelected && <span className="ae-source-order">♪</span>}
                      </div>
                      <div className="ae-source-meta">
                        <div className="ae-source-name" title={src.title}>{src.title}</div>
                        <div className="ae-source-badges">
                          <span className="ae-mini-chip">{fmtSec(src.duration_s)}</span>
                          {orient && <span className={`ae-mini-chip ${orient[1]}`}>{orient[0]}</span>}
                          {src.source_type === 'recording_segment' && <span className="ae-mini-chip">{t('liveStd.k0810')}</span>}
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </Card>

          <Card title={t('liveStd.k0809')}>
            <div className="ae-config-grid">
              <div className="ae-field">
                <span className="ae-field-label">{t('liveStd.k0808')}</span>
                <Input value={draft.title} onChange={(v) => patchDraft({ title: v })} placeholder={t('liveStd.k0807')} />
              </div>
              <div className="ae-field">
                <span className="ae-field-label">{t('liveStd.k0806')}</span>
                <Select value={draft.aspectRatio} onChange={(v) => patchDraft({ aspectRatio: v as AspectRatio })} options={ASPECT_OPTIONS} />
              </div>
              <div className="ae-field">
                <span className="ae-field-label">{t('liveStd.k0805')}</span>
                <Select value={draft.reframeMode} onChange={(v) => patchDraft({ reframeMode: v as ReframeMode })} options={REFRAME_OPTIONS} />
              </div>
              <div className="ae-field">
                <span className="ae-field-label">{t('liveStd.k0804')}</span>
                <Select value={draft.engine || 'auto'} onChange={(v) => patchDraft({ engine: v as RenderEngineMode })} options={ENGINE_OPTIONS} />
              </div>
              {caps?.concat_available && (
                <>
                  <div className="ae-field">
                    <span className="ae-field-label">{t('liveStd.k0803')}</span>
                    <Select
                      value={draft.concat?.transition || ''}
                      onChange={(v) => patchDraft({ concat: { ...DEFAULT_CONCAT, ...(draft.concat || {}), transition: v } })}
                      options={[
                        { value: '', label: t('liveStd.k0802') },
                        ...(concatEffects.filter((e) => e.kind === 'transition').length > 0
                          ? concatEffects.filter((e) => e.kind === 'transition').slice(0, 30).map((e) => ({ value: e.id, label: `${e.name} (${e.id})` }))
                          : [
                              { value: 'concat.flash-transition', label: t('liveStd.k0801') },
                              { value: 'concat.zoom-transition', label: t('liveStd.k0800') },
                              { value: 'concat.glitch-transition', label: t('liveStd.k0799') },
                              { value: 'concat.fade-transition', label: t('liveStd.k0798') },
                            ]),
                      ]}
                    />
                  </div>
                  <div className="ae-field">
                    <span className="ae-field-label">{t('liveStd.k0797')}</span>
                    <Select
                      value={draft.concat?.filter || ''}
                      onChange={(v) => patchDraft({ concat: { ...DEFAULT_CONCAT, ...(draft.concat || {}), filter: v } })}
                      options={[
                        { value: '', label: t('liveStd.k0796') },
                        ...concatEffects
                          .filter((e) => e.kind === 'filter' || e.kind === 'effect')
                          .slice(0, 40)
                          .map((e) => ({ value: e.id, label: `${e.name} (${e.category || e.kind})` })),
                      ]}
                    />
                  </div>
                  <div className="ae-field">
                    <span className="ae-field-label">{t('liveStd.k0795')}</span>
                    <Toggle
                      checked={Boolean(draft.concat?.enhance_voice)}
                      onChange={(v) => patchDraft({ concat: { ...DEFAULT_CONCAT, ...(draft.concat || {}), enhance_voice: v } })}
                      label={t('liveStd.k0794')}
                    />
                  </div>
                </>
              )}
              <div className="ae-field">
                <span className="ae-field-label">{t('liveStd.k0793')}</span>
                {isSpecificPlatform ? (
                  <div className="ae-field-row" style={{ paddingTop: 4 }}>
                    <Badge tone="ok">{platformDisplayName(lockedPlatform)}{t('liveStd.k0792')}</Badge>
                  </div>
                ) : (
                  <Select value={draft.platform} onChange={(v) => patchDraft({ platform: v })} options={platformOptions} />
                )}
              </div>
              <div className="ae-field" style={{ gridColumn: 'span 2', justifyContent: 'flex-end' }}>
                <div className="ae-handoff-actions">
                  <Button
                    size="md"
                    kind="primary"
                    busy={saving}
                    disabled={activeClips.length === 0}
                    onClick={async () => {
                      setError(null)
                      try {
                        const items = activeClips
                          .map((c) => ({
                            segment_id: c.segment_id || '',
                            asset_id: c.asset_id || '',
                          }))
                          .filter((x) => x.segment_id || x.asset_id)
                        if (items.length === 0) return
                        await api.post('/api/auto_edit/autopilot/batch_trigger', { items })
                        toast.success(t('liveStd.autoFlow.oneClickSent'))
                      } catch (err) { setError(err) }
                    }}
                  >
                    {t('liveStd.autoFlow.oneClickBtn')}
                  </Button>
                  <Button size="md" kind="ghost" busy={saving} disabled={activeClips.length === 0} onClick={() => void handleStartAnalyze()}>
                    {t('liveStd.k0791')}
                  </Button>
                  <Button
                    size="md"
                    kind="ghost"
                    busy={saving}
                    disabled={activeClips.length === 0}
                    onClick={async () => {
                      try {
                        await ensureProjectSaved()
                        patchDraft({ step: 'step3_edit' })
                      } catch (err) { setError(err) }
                    }}
                  >
                    {t('liveStd.k0790')}
                  </Button>
                </div>
              </div>
            </div>
          </Card>
        </>
      )}

      {/* ==================== 第 2 步：AI 智能分析与分镜 ==================== */}
      {draft.step === 'step2_analyze' && (
        <>
          <StepStageBanner
            stepNumber={2}
            title={t('liveStd.k0789')}
            subtitle={t('liveStd.k0788')}
            actions={
              <div className="ae-stat-strip">
                {isJobActive(analyzeJob) ? (
                  <Button size="sm" kind="danger" onClick={() => void handleCancelJob(analyzeJob?.id || draft.activeAnalyzeJobId)}>
                    {t('liveStd.k0787')}
                  </Button>
                ) : (
                  <Button size="sm" kind="primary" busy={saving} disabled={activeClips.length === 0} onClick={() => void handleStartAnalyze()}>
                    {draft.analyzedReady ? t('liveStd.k0786') : t('liveStd.k0785')}
                  </Button>
                )}
                {draft.analyzedReady && !isJobActive(analyzeJob) && (
                  <Button size="sm" kind="primary" onClick={() => void handleStartRender('master_1080p', false)}>
                    {t('liveStd.autoFlow.oneClickBtn')}
                  </Button>
                )}
                <Button size="sm" kind="ghost" onClick={() => patchDraft({ step: 'step3_edit' })}>
                  {t('liveStd.k0784')}
                </Button>
              </div>
            }
          />

          <Card title={t('liveStd.k0783')}>
            <div className="ae-progress-wrap">
              <div className="ae-progress-head">
                <div className="ae-stat-strip">
                  <Badge tone={isJobDone(analyzeJob) || draft.analyzedReady ? 'ok' : isJobFailed(analyzeJob) ? 'bad' : isJobActive(analyzeJob) ? 'info' : 'neutral'}>
                    {isJobActive(analyzeJob) ? t('liveStd.k0782') : isJobDone(analyzeJob) || draft.analyzedReady ? t('liveStd.k0781') : isJobFailed(analyzeJob) ? t('liveStd.k0780') : t('liveStd.k0225')}
                  </Badge>
                  <span style={{ fontSize: 13 }}>{analyzeJob?.message || (draft.analyzedReady ? t('liveStd.k0779') : t('liveStd.k0778'))}</span>
                </div>
                <span className="muted" style={{ fontFamily: 'var(--mono)', fontSize: 12 }}>
                  {Math.round((analyzeJob?.progress ?? (draft.analyzedReady ? 1 : 0)) * 100)}%
                </span>
              </div>

              <div className="ae-progress-track">
                <div
                  className={`ae-progress-fill ${isJobDone(analyzeJob) || draft.analyzedReady ? 'is-done' : isJobFailed(analyzeJob) ? 'is-error' : ''}`}
                  style={{ width: `${Math.max(isJobActive(analyzeJob) ? 5 : 0, Math.round((analyzeJob?.progress ?? (draft.analyzedReady ? 1 : 0)) * 100))}%` }}
                />
              </div>

              {isJobFailed(analyzeJob) && (() => {
                const attr = attributeAutoEditError(analyzeJob?.error || '')
                return (
                  <div className="errbox">
                    <strong>{attr.title}</strong>
                    <div style={{ marginTop: 4, fontSize: 12.5 }}>{attr.suggestion}</div>
                    <div style={{ marginTop: 8 }}>
                      <Button size="sm" kind="primary" onClick={() => void handleStartAnalyze()}>{t('liveStd.k0777')}</Button>
                    </div>
                  </div>
                )
              })()}

              {analyzeJob?.detail?.timeline && analyzeJob.detail.timeline.length > 0 && (
                <div className="ae-stage-logs">
                  {analyzeJob.detail.timeline.map((ev, i) => (
                    <div key={i} className="ae-stage-log-row">
                      <span className="ae-stage-log-time">[{ev.stage || 'stage'}]</span>
                      <span>{ev.message || ev.error || t('liveStd.k0753')}</span>
                    </div>
                  ))}
                </div>
              )}

              {(analyzeJob?.detail?.asr_used !== undefined || analyzeJob?.detail?.llm_used !== undefined) && (
                <div className="ae-stat-strip">
                  <Badge tone={analyzeJob.detail.asr_used ? 'ok' : 'warn'}>
                    {analyzeJob.detail.asr_used ? t('liveStd.k0776') : t('liveStd.k0775')}
                  </Badge>
                  <Badge tone={analyzeJob.detail.llm_used ? 'ok' : 'neutral'}>
                    {analyzeJob.detail.llm_used ? t('liveStd.k0774') : t('liveStd.k0773', { v0: analyzeJob.detail.fallback_reason ? `（${analyzeJob.detail.fallback_reason.slice(0, 60)}）` : '' })}
                  </Badge>
                </div>
              )}
            </div>
          </Card>

          {activeClips.length > 0 && (
            <Card title={t('liveStd.k0772', { v0: activeClips.length, v1: fmtSec(totalEstDuration) })}>
              <div className="ae-clip-preview-grid">
                {activeClips.map((c, idx) => (
                  <div key={c.id || idx} className="ae-clip-preview-item">
                    <div style={{ fontWeight: 700, fontSize: 12.5 }}>#{idx + 1} {c.title}</div>
                    <div className="muted" style={{ fontSize: 11.5, fontFamily: 'var(--mono)' }}>
                      {fmtSec(c.trim_start)} → {fmtSec(c.trim_end)}（{(c.trim_end - c.trim_start).toFixed(1)}s）
                    </div>
                  </div>
                ))}
              </div>
            </Card>
          )}
        </>
      )}

      {/* ==================== 第 3 步：台词 / 分镜微调与预览 ==================== */}
      {draft.step === 'step3_edit' && (
        <>
          <StepStageBanner
            stepNumber={3}
            title={t('liveStd.k0771')}
            subtitle={t('liveStd.k0770')}
          />
          <AutoEditStepEdit
            clips={draft.clips}
            onChangeClips={(clips) => patchDraft({ clips })}
            subtitles={draft.subtitles}
            onChangeSubtitles={(subtitles) => patchDraft({ subtitles })}
            subtitleStyle={draft.subtitleStyle}
            onChangeSubtitleStyle={(subtitleStyle) => patchDraft({ subtitleStyle })}
            banner={draft.banner}
            onChangeBanner={(banner) => patchDraft({ banner })}
            bgm={draft.bgm}
            onChangeBgm={(bgm) => patchDraft({ bgm })}
            tts={draft.tts}
            onChangeTts={(tts) => patchDraft({ tts })}
            aiAnalysis={draft.aiAnalysis}
            audioSources={audioSources}
            platform={draft.platform}
            aspectRatio={draft.aspectRatio}
            proxyUrl={draft.proxyUrl}
            proxyJob={proxyJob}
            saving={saving}
            ttsBusy={ttsBusy}
            ttsAvailable={Boolean(caps?.tts_available)}
            onSaveDraft={() => void ensureProjectSaved().then(() => toast.success(t('liveStd.k0769'))).catch((e) => setError(e))}
            onRenderProxy={() => void handleStartRender('proxy_540p')}
            onCancelProxy={() => void handleCancelJob(proxyJob?.id || draft.activeProxyJobId)}
            onSynthesizeTts={() => void handleSynthesizeTts()}
            onUploadAudio={(files) => handleUploadFiles(files, 'audio')}
          />
        </>
      )}

      {/* ==================== 第 4 步：成片导出与一键分发 ==================== */}
      {draft.step === 'step4_export' && (
        <>
          <StepStageBanner
            stepNumber={4}
            title={t('liveStd.k0768')}
            subtitle={t('liveStd.k0767')}
          />

          <div className="ae-export-grid">
            <Card title={t('liveStd.k0766')}>
              <div className="ae-progress-wrap">
                <div className="ae-stat-strip">
                  <Badge tone="neutral">{t('workbenchUi.autoEdit.aspectRatio', { ratio: ASPECT_OPTIONS.find((option) => option.value === draft.aspectRatio)?.label || draft.aspectRatio })}</Badge>
                  <Badge tone="neutral">{t('workbenchUi.autoEdit.clipSummary', { count: activeClips.length, duration: fmtSec(totalEstDuration) })}</Badge>
                  <Badge tone="info">{t('liveStd.k0763')}{platformDisplayName(draft.platform)}</Badge>
                  {draft.banner.enabled && <Badge tone="ok">{t('liveStd.k0762')}</Badge>}
                  {draft.bgm.enabled && draft.bgm.asset_id && <Badge tone="ok">{t('liveStd.k0761')}</Badge>}
                  {draft.tts.enabled && draft.tts.tts_file && <Badge tone="ok">{t('liveStd.k0760')}</Badge>}
                </div>

                <Toggle
                  checked={draft.forceSoftware}
                  onChange={(v) => patchDraft({ forceSoftware: v })}
                  label={t('liveStd.k0759')}
                  hint={t('liveStd.k0758')}
                />

                <div className="ae-handoff-actions">
                  {isJobActive(masterJob) ? (
                    <Button size="md" kind="danger" onClick={() => void handleCancelJob(masterJob?.id || draft.activeMasterJobId)}>
                      {t('workbenchUi.autoEdit.cancelRender', { value: Math.round((masterJob?.progress || 0) * 100) })}
                    </Button>
                  ) : (
                    <Button size="md" kind="primary" busy={saving} disabled={activeClips.length === 0} onClick={() => void handleStartRender('master_1080p')}>
                      {t('liveStd.k0756')}
                    </Button>
                  )}
                </div>

                {(masterJob || draft.outputUrl) && (
                  <>
                    <div className="ae-progress-head">
                      <span style={{ fontSize: 12.5 }}>
                        {masterJob?.message || (draft.outputUrl ? t('liveStd.k0755') : '')}
                      </span>
                      <span className="muted" style={{ fontFamily: 'var(--mono)', fontSize: 12 }}>
                        {Math.round((masterJob?.progress ?? (draft.outputUrl ? 1 : 0)) * 100)}%
                      </span>
                    </div>
                    <div className="ae-progress-track">
                      <div
                        className={`ae-progress-fill ${isJobDone(masterJob) || (!isJobActive(masterJob) && draft.outputUrl) ? 'is-done' : isJobFailed(masterJob) ? 'is-error' : ''}`}
                        style={{ width: `${Math.max(isJobActive(masterJob) ? 5 : 0, Math.round((masterJob?.progress ?? (draft.outputUrl ? 1 : 0)) * 100))}%` }}
                      />
                    </div>
                  </>
                )}

                {isJobFailed(masterJob) && (() => {
                  const attr = attributeAutoEditError(masterJob?.error || '')
                  return (
                    <div className="errbox">
                      <strong>{attr.title}</strong>
                      <div style={{ marginTop: 4, fontSize: 12.5 }}>{attr.suggestion}</div>
                      <div className="ae-handoff-actions" style={{ marginTop: 8 }}>
                        <Button size="sm" kind="primary" onClick={() => void handleStartRender('master_1080p', true)}>
                          {t('liveStd.k0754')}
                        </Button>
                      </div>
                    </div>
                  )
                })()}

                {masterJob?.detail?.timeline && masterJob.detail.timeline.length > 0 && (
                  <div className="ae-stage-logs">
                    {masterJob.detail.timeline.map((ev, i) => (
                      <div key={i} className="ae-stage-log-row">
                        <span className="ae-stage-log-time">[{ev.stage || 'stage'}]</span>
                        <span>{ev.message || ev.error || t('liveStd.k0753')}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </Card>

            <Card
              title={t('liveStd.k0752')}
              actions={draft.outputAssetId ? <Badge tone="ok">{t('liveStd.k0751')}</Badge> : undefined}
            >
              {draft.outputUrl ? (
                <div className="ae-progress-wrap">
                  <div className="ae-video-stage">
                    <video
                      key={draft.outputUrl}
                      src={buildPlayableUrl(draft.outputUrl)}
                      controls
                      playsInline
                      style={{ width: '100%', maxHeight: 380, objectFit: 'contain', display: 'block' }}
                    />
                  </div>
                  <div className="ae-handoff-actions">
                    <Button
                      size="sm"
                      kind="ghost"
                      onClick={() => {
                        const a = document.createElement('a')
                        a.href = buildPlayableUrl(draft.outputUrl)
                        a.download = `${(draft.title || 'auto_edit_video').replace(/[\\/:*?"<>|]+/g, '_')}.mp4`
                        document.body.appendChild(a)
                        a.click()
                        document.body.removeChild(a)
                      }}
                    >
                      {t('liveStd.k0750')}
                    </Button>
                    {isSpecificPlatform ? (
                      <Button size="sm" kind="primary" onClick={() => handleDeliverToPublish(lockedPlatform)}>
                        {t('workbenchUi.publish.sendOneClick', { platform: platformDisplayName(lockedPlatform) })}
                      </Button>
                    ) : (
                      <>
                        <Select value={draft.platform} onChange={(v) => patchDraft({ platform: v })} options={platformOptions} />
                        <Button size="sm" kind="primary" onClick={() => handleDeliverToPublish(draft.platform)}>
                          {t('workbenchUi.publish.send', { platform: platformDisplayName(draft.platform) })}
                        </Button>
                      </>
                    )}
                  </div>
                </div>
              ) : (
                <Empty label={t('liveStd.k0746')} hint={t('liveStd.k0745')} />
              )}
            </Card>
          </div>
        </>
      )}

      <StepWizardFooter
        steps={wizardSteps}
        activeId={draft.step}
        onChange={(id) => patchDraft({ step: id })}
        flowKey="auto-edit-workbench"
        pendingHint={draft.step === 'step1_setup' ? t('liveStd.k0744') : undefined}
        finishAction={
          draft.outputUrl ? (
            <Button size="sm" kind="primary" onClick={() => handleDeliverToPublish(lockedPlatform || draft.platform)}>
              {t('workbenchUi.publish.go', { platform: platformDisplayName(lockedPlatform || draft.platform) })}
            </Button>
          ) : undefined
        }
      />
    </div>
  )

  if (embedded) return content
  return (
    <Page
      title={t('liveStd.k0741')}
      desc={t('liveStd.k0740')}
      fullWidth
    >
      {content}
    </Page>
  )
}
