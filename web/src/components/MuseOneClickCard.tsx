// 通用「Muse 一键生成图文 / 一键生成视频」创作加速卡片（同时嵌入小红书与抖音发布工作台）。
//
// 能力：
//   1. 实时展示 Muse 反代号池就绪态（严格遵守 0 账号不启动反代守卫，未绑号时提供一键跳转引导）；
//   2. 「🎨 Muse 一键生成图文」：输入主题即由 Muse 一气呵成产出标题 + 正文 + #话题 + 1~6 张配图，
//      全部图片永久存入全平台统一素材库，并自动回填到当前发布编辑器；
//   3. 「🎬 Muse 一键生成视频」：由 Muse 产出标题 + 正文 + #话题 + 可选视频封面 + 异步文生视频任务，
//      前端自动每 3.5s 轮询渲染进度，完成后自动归档 MP4 到统一素材库并挂载至视频发布槽！

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, api } from '../api'
import { t, useLang } from '../i18n'
import { workbenchDriverLabel, workbenchStageLabel } from '../i18n/workbenchUi'
import { useKeepAlivePin } from '../app/keepAlivePin'
import { useAuth } from '../AuthContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { updateBackgroundTask, upsertBackgroundTask } from '../lib/backgroundTaskStore'
import { toast } from './Toast'
import { HelpTipPopover } from './HelpTip'
import type { MediaAssetItem } from './MediaAssetLibrary'
import {
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from './StepWizard'
import {
  Badge,
  Button,
  Card,
  ErrorBox,
  Field,
  Input,
  Mono,
  Select,
  Stack,
  Toggle,
} from './ui'

type MuseOneClickStep = 'ready' | 'params' | 'generate'

export interface MuseImageTextBundle {
  platform: string
  title: string
  content: string
  tags: string[]
  image_prompts: string[]
  hook_tip?: string
  assets: MediaAssetItem[]
  compliance?: {
    ok: boolean
    score: number
    level: string
    findings: Array<{ category: string; severity: string; words: string[]; suggestion: string }>
    hit_count: number
  }
  warnings?: string[]
}

export interface MuseVideoBundle {
  platform: string
  task_id: string
  status: string
  progress: number
  stage_message?: string
  title: string
  content: string
  tags: string[]
  video_prompt: string
  cover_prompt?: string
  hook_tip?: string
  cover_asset?: MediaAssetItem | null
  video_asset?: MediaAssetItem | null
  compliance?: {
    ok: boolean
    score: number
    level: string
    findings: Array<{ category: string; severity: string; words: string[]; suggestion: string }>
    hit_count: number
  }
  warnings?: string[]
}

interface LocalizedMessage {
  key: string
  vars?: Record<string, string | number>
}

interface ActiveMuseJobState {
  taskId: string
  status: string
  progress: number
  stageMessage?: string
  stageFallback?: LocalizedMessage
  error?: string
  errorFallback?: LocalizedMessage
  upstreamReply?: string
  errorCode?: string
}

function normalizeProgress01(raw: number | undefined, status: string): number {
  if (status === 'completed') return 1
  const n = Number(raw || 0)
  if (!Number.isFinite(n) || n <= 0) return 0
  return Math.max(0, Math.min(1, n > 1 ? n / 100 : n))
}

interface MuseReadiness {
  ready: boolean
  running: boolean
  accounts_count: number
  driver: string
  detail: string
}

function getPlatformNameMap(): Record<string, string> {
  return {
    douyin: t('pubHub.plat.douyin'),
    xiaohongshu: t('pubHub.plat.xhs'),
    bilibili: t('pubHub.plat.bilibili'),
    kuaishou: t('pubHub.plat.kuaishou'),
    wechat_channels: t('pubHub.plat.wechat'),
  }
}

const PLATFORM_ACCENT_MAP: Record<string, string> = {
  douyin: '#fe2c55',
  xiaohongshu: '#ff2442',
  bilibili: '#fb7299',
  kuaishou: '#ff5000',
  wechat_channels: '#07c160',
}

function getImgRatioOptions() {
  return [
    { value: '3:4', label: t('pubHub.muse.imgRatio.3_4') },
    { value: '9:16', label: t('pubHub.muse.imgRatio.9_16') },
    { value: '1:1', label: t('pubHub.muse.imgRatio.1_1') },
    { value: '4:3', label: t('pubHub.muse.imgRatio.4_3') },
    { value: '16:9', label: t('pubHub.muse.imgRatio.16_9') },
  ]
}

function getVidRatioOptions() {
  return [
    { value: '9:16', label: t('pubHub.muse.vidRatio.9_16') },
    { value: '16:9', label: t('pubHub.muse.vidRatio.16_9') },
    { value: '1:1', label: t('pubHub.muse.vidRatio.1_1') },
  ]
}

function parseOptionalDuration(raw: string): number | undefined {
  const s = (raw || '').trim()
  if (!s) return undefined
  const n = Math.floor(Number(s))
  if (!Number.isFinite(n) || n < 1) return undefined
  return n
}

function toErr(err: unknown, fallback: string): ApiError {
  if (err instanceof ApiError) return err
  const msg = err instanceof Error ? err.message : fallback
  return new ApiError(0, msg, [msg], 'server')
}

export default function MuseOneClickCard(props: {
  platform: string
  platformName?: string
  defaultMode?: 'image_text' | 'video'
  defaultTopic?: string
  defaultStyle?: string
  styleOptions: Array<{ value: string; label: string }>
  onImageTextReady: (bundle: MuseImageTextBundle) => void
  onVideoStarted: (bundle: MuseVideoBundle) => void
  onVideoReady: (asset: MediaAssetItem) => void
  onVideoRenderingChange?: (rendering: boolean) => void
}) {
  const [lang] = useLang()
  const imgRatioOptions = getImgRatioOptions()
  const vidRatioOptions = getVidRatioOptions()
  const {
    platform,
    platformName,
    defaultMode = 'image_text',
    defaultTopic = '',
    defaultStyle = '',
    styleOptions,
    onImageTextReady,
    onVideoStarted,
    onVideoReady,
    onVideoRenderingChange,
  } = props

  const navigate = useNavigate()
  const { user } = useAuth()
  const draftKey = `muse.oneclick.${platform}`
  const initialDraft = useMemo(
    () =>
      readSessionDraft<{
        step?: MuseOneClickStep
        mode?: 'image_text' | 'video'
        topic?: string
        style?: string
        extra?: string
        imgCount?: string
        imgSize?: string
        vidSize?: string
        vidDuration?: string
        genCover?: boolean
        activeJob?: ActiveMuseJobState | null
      }>(user?.id, draftKey, {}),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )

  const flowKey = `muse.oneclick.${platform}`
  const [flowMode, setFlowMode] = useStepFlowMode(flowKey, 'sequential')
  const [step, setStep] = useState<MuseOneClickStep>(initialDraft.step || 'ready')

  const [expanded, setExpanded] = useState(true)
  const [mode, setMode] = useState<'image_text' | 'video'>(initialDraft.mode || defaultMode)
  const [readiness, setReadiness] = useState<MuseReadiness | null>(null)
  const [readinessLoading, setReadinessLoading] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)
  const [lastDoneMessage, setLastDoneMessage] = useState<LocalizedMessage | null>(null)
  const lastDoneMsg = lastDoneMessage ? t(lastDoneMessage.key, lastDoneMessage.vars) : ''
  const [lastWarnings, setLastWarnings] = useState<string[]>([])
  const [busyElapsedSec, setBusyElapsedSec] = useState(0)
  const [pollBusy, setPollBusy] = useState(false)
  const [cancelBusy, setCancelBusy] = useState(false)

  const [topic, setTopic] = useState(initialDraft.topic ?? defaultTopic)
  const [style, setStyle] = useState(initialDraft.style || defaultStyle || styleOptions[0]?.value || '')
  const [extra, setExtra] = useState(initialDraft.extra ?? '')

  // 图文参数
  const [imgCount, setImgCount] = useState(initialDraft.imgCount || '3')
  const [imgSize, setImgSize] = useState(initialDraft.imgSize || '3:4')
  const [imgBusy, setImgBusy] = useState(false)

  // 视频参数与异步轮询任务（时长为可选项，留空默认由 Muse 按内容自动决定长度）
  const [vidSize, setVidSize] = useState(initialDraft.vidSize || '9:16')
  const [vidDuration, setVidDuration] = useState(initialDraft.vidDuration ?? '')
  const [genCover, setGenCover] = useState(initialDraft.genCover ?? true)
  const [vidBusy, setVidBusy] = useState(false)
  const [activeJob, setActiveJob] = useState<ActiveMuseJobState | null>(initialDraft.activeJob ?? null)
  const pollFailCountRef = useRef(0)

  useEffect(() => {
    if (!imgBusy && !vidBusy) {
      setBusyElapsedSec(0)
      return
    }
    const startTs = Date.now()
    setBusyElapsedSec(1)
    const t = window.setInterval(() => {
      setBusyElapsedSec(Math.max(1, Math.floor((Date.now() - startTs) / 1000)))
    }, 1000)
    return () => window.clearInterval(t)
  }, [imgBusy, vidBusy])

  const onVideoReadyRef = useRef(onVideoReady)
  const onVideoRenderingChangeRef = useRef(onVideoRenderingChange)
  useEffect(() => {
    onVideoReadyRef.current = onVideoReady
    onVideoRenderingChangeRef.current = onVideoRenderingChange
  }, [onVideoReady, onVideoRenderingChange])

  // 自动持久化输入参数与进行中的渲染任务（按当前租户 userId 隔离，刷新页面也可恢复轮询）
  useEffect(() => {
    writeSessionDraft(user?.id, draftKey, {
      step,
      mode,
      topic,
      style,
      extra,
      imgCount,
      imgSize,
      vidSize,
      vidDuration,
      genCover,
      activeJob,
    })
  }, [user?.id, draftKey, step, mode, topic, style, extra, imgCount, imgSize, vidSize, vidDuration, genCover, activeJob])

  useEffect(() => {
    if (defaultTopic && !topic) setTopic(defaultTopic)
  }, [defaultTopic, topic])

  const loadReadiness = useCallback(async () => {
    setReadinessLoading(true)
    try {
      const r = await api.get<MuseReadiness>('/api/media_assets/muse/readiness')
      setReadiness(r)
    } catch {
      setReadiness(null)
    } finally {
      setReadinessLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadReadiness()
  }, [loadReadiness])

  // 自动轮询 Muse 视频渲染任务，完成后自动归档入素材库并通知父组件挂载
  const activeTaskId = activeJob?.taskId || ''
  const activeTaskStatus = activeJob?.status || ''
  const isVideoJobRendering = Boolean(
    activeTaskId && !['completed', 'failed', 'cancelled', 'interrupted'].includes(activeTaskStatus),
  )
  // 一键生成图文/视频进行中钉选当前宿主页面，绝不被 LRU 淘汰（规则 §6）
  useKeepAlivePin(Boolean(imgBusy || vidBusy || isVideoJobRendering), {
    key: `muse-one-click:${platform}`,
  })

  const pollVideoJobOnce = useCallback(async (tid: string, manual = false) => {
    if (!tid) return
    if (manual) setPollBusy(true)
    try {
      const res = await api.get<{
        ok: boolean
        task_id: string
        status: string
        progress: number
        stage_message?: string
        asset?: MediaAssetItem | null
        error?: string
        upstream_reply?: string
        error_code?: string
      }>(`/api/media_assets/muse/video_job/${encodeURIComponent(tid)}`)
      pollFailCountRef.current = 0
      const normProg = normalizeProgress01(res.progress, res.status)
      setActiveJob({
        taskId: res.task_id,
        status: res.status,
        progress: normProg,
        stageMessage: res.stage_message,
        error: res.error,
        upstreamReply: res.upstream_reply,
        errorCode: res.error_code,
      })
      if (res.status === 'completed' && res.asset) {
        onVideoReadyRef.current(res.asset)
        setLastDoneMessage({ key: 'pubHub.muse.vidDoneMsg' })
        updateBackgroundTask(`muse-vid:${tid}`, {
          status: 'done',
          detail: t('pubHub.muse.vidDoneTaskDetail'),
        })
        toast.success(t('pubHub.muse.vidDoneToast'))
      } else if (['failed', 'cancelled', 'interrupted'].includes(res.status)) {
        const detail = res.error || res.stage_message || t('pubHub.muse.vidFailFallback')
        updateBackgroundTask(`muse-vid:${tid}`, { status: 'error', detail })
        toast.warn(detail)
      } else {
        const pct = Math.round(normProg * 100)
        updateBackgroundTask(`muse-vid:${tid}`, {
          status: 'running',
          detail: res.stage_message || t('pubHub.muse.vidProgress', { pct }),
        })
      }
    } catch (e) {
      pollFailCountRef.current += 1
      const errObj = toErr(e, t('pubHub.muse.pollFailed'))
      if (errObj.status === 404) {
        const goneMsg = t('pubHub.muse.jobExpired')
        setActiveJob((prev) =>
          prev && prev.taskId === tid
            ? {
                ...prev,
                status: 'failed',
                error: undefined,
                stageMessage: undefined,
                errorFallback: { key: 'pubHub.muse.jobExpired' },
                stageFallback: { key: 'pubHub.muse.jobExpired' },
              }
            : prev,
        )
        updateBackgroundTask(`muse-vid:${tid}`, { status: 'error', detail: goneMsg })
        toast.warn(goneMsg)
      } else if (manual || pollFailCountRef.current >= 3) {
        setActiveJob((prev) =>
          prev && prev.taskId === tid
            ? {
                ...prev,
                stageMessage: undefined,
                stageFallback: { key: 'pubHub.muse.pollRetry', vars: { msg: errObj.message } },
              }
            : prev,
        )
      }
    } finally {
      if (manual) setPollBusy(false)
    }
  }, [])

  const handleCancelVideoJob = useCallback(async (tid: string) => {
    if (!tid) return
    setCancelBusy(true)
    try {
      const res = await api.post<{
        ok: boolean
        task_id: string
        status: string
        stage_message?: string
        error?: string
      }>(`/api/media_assets/muse/video_job/${encodeURIComponent(tid)}/cancel`, {})
      setActiveJob((prev) =>
        prev && prev.taskId === tid
          ? {
              ...prev,
              status: res.status || 'cancelled',
              stageMessage: res.stage_message,
              stageFallback: { key: 'pubHub.muse.cancelStage' },
              error: res.error,
              errorFallback: { key: 'pubHub.muse.cancelDetail' },
            }
          : prev,
      )
      updateBackgroundTask(`muse-vid:${tid}`, {
        status: 'error',
        detail: t('pubHub.muse.cancelDetail'),
      })
      toast.info(t('pubHub.muse.cancelToast'))
    } catch (e) {
      toast.warn(toErr(e, t('pubHub.muse.cancelFailed')).message)
    } finally {
      setCancelBusy(false)
    }
  }, [])

  useEffect(() => {
    const isRendering = Boolean(
      activeTaskId &&
        !['completed', 'failed', 'cancelled', 'interrupted'].includes(activeTaskStatus),
    )
    onVideoRenderingChangeRef.current?.(isRendering)
    if (!isRendering) {
      return
    }
    const timer = window.setInterval(() => {
      void pollVideoJobOnce(activeTaskId, false)
    }, 3500)
    return () => window.clearInterval(timer)
  }, [activeTaskId, activeTaskStatus, pollVideoJobOnce])

  const handleGenerateImageText = async () => {
    if (!readiness?.ready) {
      toast.warn(t('pubHub.muse.needReady'))
      return
    }
    const clean = topic.trim()
    if (!clean) {
      toast.warn(t('pubHub.muse.needTopic'))
      return
    }
    setImgBusy(true)
    setErr(null)
    setLastDoneMessage(null)
    setLastWarnings([])
    const bgId = `muse-img:${Date.now()}`
    const targetRoute = platform === 'douyin' ? '/content?tab=publish' : '/platform-hub?tab=editor'
    if (user?.id) {
      upsertBackgroundTask({
        id: bgId,
        ownerId: String(user.id),
        kind: 'ai_generate',
        title: t('pubHub.muse.bgImgTitle', { topic: clean.slice(0, 18) }),
        status: 'running',
        detail: t('pubHub.muse.bgImgDetail'),
        route: targetRoute,
      })
    }
    try {
      const res = await api.post<MuseImageTextBundle & { generated_count?: number }>(
        '/api/media_assets/muse/generate_image_text',
        {
          platform,
          topic: clean,
          style,
          extra: extra.trim(),
          image_count: Math.max(1, Math.min(6, Number(imgCount) || 3)),
          image_size: imgSize,
          word_count: platform === 'xiaohongshu' ? 350 : 220,
        },
        undefined,
        300000,
      )
      onImageTextReady(res)
      const doneText = t('pubHub.muse.imgDoneMsg', { n: res.assets?.length || 0 })
      setLastDoneMessage({ key: 'pubHub.muse.imgDoneMsg', vars: { n: res.assets?.length || 0 } })
      updateBackgroundTask(bgId, { status: 'done', detail: doneText })
      toast.success(
        t('pubHub.muse.imgDoneToast', { n: res.assets?.length || 0 }),
      )
      if (res.warnings && res.warnings.length > 0) {
        setLastWarnings(res.warnings)
        toast.info(res.warnings[0])
      }
      void loadReadiness()
    } catch (e) {
      const errObj = toErr(e, t('pubHub.muse.imgFailed'))
      setErr(errObj)
      updateBackgroundTask(bgId, { status: 'error', detail: errObj.message })
    } finally {
      setImgBusy(false)
    }
  }

  const handleGenerateVideo = async () => {
    if (!readiness?.ready) {
      toast.warn(t('pubHub.muse.needReady'))
      return
    }
    const clean = topic.trim()
    if (!clean) {
      toast.warn(t('pubHub.muse.needVidTopic'))
      return
    }
    setVidBusy(true)
    setErr(null)
    setLastDoneMessage(null)
    setLastWarnings([])
    const targetRoute = platform === 'douyin' ? '/content?tab=publish' : '/platform-hub?tab=editor'
    const submitBgId = `muse-vid-submit:${Date.now()}`
    if (user?.id) {
      upsertBackgroundTask({
        id: submitBgId,
        ownerId: String(user.id),
        kind: 'ai_generate',
        title: t('pubHub.muse.bgVidTitle', { topic: clean.slice(0, 18) }),
        status: 'running',
        detail: t('pubHub.muse.bgVidDetail'),
        route: targetRoute,
      })
    }
    try {
      const parsedDur = parseOptionalDuration(vidDuration)
      const payload: Record<string, unknown> = {
        platform,
        topic: clean,
        style,
        extra: extra.trim(),
        video_size: vidSize,
        generate_cover: genCover,
        cover_size: platform === 'xiaohongshu' ? '3:4' : '9:16',
      }
      if (parsedDur !== undefined) {
        payload.duration = parsedDur
      }
      const res = await api.post<MuseVideoBundle>(
        '/api/media_assets/muse/generate_video',
        payload,
        undefined,
        240000,
      )
      onVideoStarted(res)
      if (res.warnings && res.warnings.length > 0) {
        setLastWarnings(res.warnings)
      }
      if (res.video_asset) {
        setActiveJob({
          taskId: res.task_id,
          status: 'completed',
          progress: 1,
          stageMessage: res.stage_message,
          stageFallback: { key: 'pubHub.muse.vidSyncStage' },
        })
        onVideoReady(res.video_asset)
        setLastDoneMessage({ key: 'pubHub.muse.vidSyncDoneMsg' })
        updateBackgroundTask(submitBgId, {
          status: 'done',
          detail: t('pubHub.muse.vidSyncTaskDetail'),
        })
        toast.success(t('pubHub.muse.vidSyncToast'))
      } else {
        const normProg = normalizeProgress01(res.progress, res.status || 'queued')
        setActiveJob({
          taskId: res.task_id,
          status: res.status || 'queued',
          progress: normProg,
          stageMessage: res.stage_message,
          stageFallback: { key: 'pubHub.muse.vidSubmittedStage', vars: { id: res.task_id } },
        })
        updateBackgroundTask(submitBgId, {
          status: 'done',
          detail: t('pubHub.muse.vidSubmittedDetail', { id: res.task_id }),
        })
        if (user?.id) {
          upsertBackgroundTask({
            id: `muse-vid:${res.task_id}`,
            ownerId: String(user.id),
            kind: 'ai_generate',
            title: t('pubHub.muse.bgRenderTitle', { topic: clean.slice(0, 18) }),
            status: 'running',
            detail: res.stage_message || t('pubHub.muse.bgRenderDetail'),
            route: targetRoute,
          })
        }
        toast.success(t('pubHub.muse.vidSubmittedToast', { id: res.task_id }))
      }
      void loadReadiness()
    } catch (e) {
      const errObj = toErr(e, t('pubHub.muse.vidFailed'))
      setErr(errObj)
      updateBackgroundTask(submitBgId, { status: 'error', detail: errObj.message })
      toast.warn(errObj.message)
    } finally {
      setVidBusy(false)
    }
  }

  const accent = PLATFORM_ACCENT_MAP[platform] || '#6366f1'
  const platName = getPlatformNameMap()[platform] || platformName || platform
  const isReady = Boolean(readiness?.ready)
  const hasTopic = topic.trim().length > 0
  const canGenerate = isReady && hasTopic
  const isVideoRendering = Boolean(
    activeJob &&
      activeJob.taskId &&
      !['completed', 'failed', 'cancelled', 'interrupted'].includes(activeJob.status),
  )
  const isGenerated = Boolean(lastDoneMsg || activeJob?.status === 'completed')
  const styleLabel = styleOptions.find((o) => o.value === style)?.label || style || t('pubHub.muse.defaultStyle')
  const imgRatioLabel = imgRatioOptions.find((o) => o.value === imgSize)?.label || imgSize
  const vidRatioLabel = vidRatioOptions.find((o) => o.value === vidSize)?.label || vidSize
  const renderPct = Math.max(0, Math.min(100, Math.round((activeJob?.progress || 0) * 100)))
  // Store local fallback keys, not translated sentences, so an active/saved job
  // follows language changes without altering upstream messages or task state.
  const activeStageMessage = activeJob?.stageMessage
    ? workbenchStageLabel(activeJob.stageMessage)
    : activeJob?.stageFallback ? t(activeJob.stageFallback.key, activeJob.stageFallback.vars) : ''
  const activeError = activeJob?.error || (activeJob?.errorFallback
    ? t(activeJob.errorFallback.key, activeJob.errorFallback.vars) : '')

  const handleSelectMode = (nextMode: 'image_text' | 'video') => {
    setMode(nextMode)
    if (readiness?.ready && step === 'ready') {
      setStep('params')
    }
  }

  const steps = useMemo<WizardStepDef<MuseOneClickStep>[]>(
    () => [
      {
        id: 'ready',
        title: t('pubHub.muse.step1Title'),
        desc: isReady
          ? t('pubHub.muse.step1DescReady', { n: readiness?.accounts_count ?? 0, mode: mode === 'video' ? t('pubHub.muse.modeVideo') : t('pubHub.muse.modeImage') })
          : t('pubHub.muse.step1DescIdle'),
        done: isReady,
        unlocked: true,
        badge: isReady ? t('pubHub.muse.acctsBadge', { n: readiness?.accounts_count ?? 0 }) : t('pubHub.muse.notReady'),
        fixAction: isReady
          ? undefined
          : {
              label: t('pubHub.muse.bindMuseFix'),
              onClick: () => navigate('/plugins/ai.proxy.hub?tab=muse'),
            },
      },
      {
        id: 'params',
        title: t('pubHub.muse.step2Title'),
        desc: hasTopic
          ? (mode === 'video' ? `${vidSize} · ${parseOptionalDuration(vidDuration) ? `${parseOptionalDuration(vidDuration)}s` : t('pubHub.muse.autoDuration')}` : t('pubHub.muse.imgSummary', { n: imgCount, size: imgSize }))
          : t('pubHub.muse.step2DescIdle'),
        done: hasTopic,
        unlocked: isReady,
        lockReason: t('pubHub.muse.lockStep1'),
        badge: hasTopic ? t('pubHub.muse.filled') : t('pubHub.cover.pendingInput'),
      },
      {
        id: 'generate',
        title: t('pubHub.muse.step3Title'),
        desc: isGenerated
          ? t('pubHub.muse.step3DescDone')
          : isVideoRendering
            ? t('pubHub.muse.renderingPct', { pct: renderPct })
            : t('pubHub.muse.step3DescIdle'),
        done: isGenerated,
        unlocked: canGenerate,
        lockReason: !isReady
          ? t('pubHub.muse.lockStep1')
          : t('pubHub.muse.lockStep2'),
        badge: isGenerated
          ? t('pubHub.muse.doneBadge')
          : isVideoRendering
            ? `${renderPct}%`
            : canGenerate
              ? t('pubHub.muse.canGenBadge')
              : t('pubHub.wiz.pendingPrereq'),
      },
    ],
    [
      isReady,
      readiness?.accounts_count,
      mode,
      hasTopic,
      vidSize,
      vidDuration,
      imgCount,
      imgSize,
      isGenerated,
      isVideoRendering,
      renderPct,
      canGenerate,
      lang,
    ],
  )

  const pendingHint =
    step === 'ready'
      ? t('pubHub.muse.pendReady')
      : step === 'params'
        ? t('pubHub.muse.pendTopic')
        : isVideoRendering
          ? t('pubHub.muse.renderingPct', { pct: renderPct })
          : !canGenerate
            ? t('pubHub.muse.pendPrereq')
            : t('pubHub.muse.pendStart')

  const readyHint =
    step === 'ready'
      ? t('pubHub.muse.readyStep1')
      : step === 'params'
        ? t('pubHub.muse.readyStep2')
        : t('pubHub.muse.readyStep3')

  return (
    <Card
      title={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          <span>{t('pubHub.muse.cardTitle', { plat: platName })}</span>
          <HelpTipPopover
            size="sm"
            title={t('pubHub.muse.helpTitle')}
            items={[
              t('pubHub.muse.help1'),
              t('pubHub.muse.help2'),
              t('pubHub.muse.help3'),
            ]}
          />
        </span>
      }
      actions={
        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
          {readiness ? (
            <Badge tone={readiness.ready ? 'ok' : 'warn'}>
              {readiness.ready
                ? t('pubHub.muse.statusReady', { n: readiness.accounts_count, state: readiness.running ? t('pubHub.muse.running') : t('pubHub.muse.onDemand') })
                : t('pubHub.muse.statusUnbound')}
            </Badge>
          ) : null}
          {readiness && !readiness.ready && (
            <Button size="sm" kind="primary" onClick={() => navigate('/plugins/ai.proxy.hub')}>
              {t('pubHub.muse.goBindMuse')}
            </Button>
          )}
          <Button size="sm" kind="ghost" busy={readinessLoading} onClick={() => void loadReadiness()}>
            {t('pubHub.media.refresh')}
          </Button>
          <Button size="sm" kind="ghost" onClick={() => setExpanded((v) => !v)}>
            {expanded ? t('pubHub.muse.collapse') : t('pubHub.muse.expand')}
          </Button>
        </div>
      }
    >
      {expanded && (
        <Stack gap={10}>
          <StepWizardBar
            compact
            title={t('pubHub.muse.wizTitle', { plat: platName })}
            steps={steps}
            activeId={step}
            onChange={setStep}
            flowKey={flowKey}
            mode={flowMode}
            onModeChange={setFlowMode}
          />

          {err && <ErrorBox error={err} onClose={() => setErr(null)} />}

          {/* 后台视频渲染进行中时，在其他步骤也保留轻量进度跳转条 */}
          {isVideoRendering && step !== 'generate' && activeJob && (
            <div
              className="hstack"
              style={{
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 8,
                padding: '8px 12px',
                borderRadius: 9,
                background: 'rgba(59,130,246,0.08)',
                border: '1px solid rgba(59,130,246,0.28)',
                fontSize: 12.5,
              }}
            >
              <div className="hstack" style={{ gap: 8 }}>
                <Badge tone="info">{t('pubHub.muse.bgRenderingBadge', { pct: renderPct })}</Badge>
                <Mono>{activeJob.taskId}</Mono>
              </div>
              <Button size="sm" kind="ghost" onClick={() => setStep('generate')}>
                {t('pubHub.muse.viewProgress')}
              </Button>
            </div>
          )}

          {/* 第 1 步：核验 Muse 就绪与选择形态 */}
          {step === 'ready' && (
            <Stack gap={10}>
              <div
                style={{
                  padding: '10px 12px',
                  borderRadius: 10,
                  background: isReady ? 'rgba(16,185,129,0.08)' : 'rgba(245,158,11,0.09)',
                  border: isReady
                    ? '1px solid rgba(16,185,129,0.32)'
                    : '1px solid rgba(245,158,11,0.35)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: 10,
                  fontSize: 12.5,
                }}
              >
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <Badge tone={isReady ? 'ok' : 'warn'}>
                    {readiness === null
                      ? readinessLoading
                        ? t('pubHub.muse.checkingStatus')
                        : t('pubHub.muse.noStatus')
                      : isReady
                        ? t('pubHub.muse.engineReady')
                        : t('pubHub.muse.engineUnbound')}
                  </Badge>
                  {readiness && (
                    <>
                      <span>
                        {t('pubHub.muse.boundAcctsPrefix')}<strong>{readiness.accounts_count}</strong>{t('pubHub.muse.boundAcctsSuffix')}
                      </span>
                      <span>
                        {t('pubHub.muse.serviceState')}<strong>{readiness.running ? t('pubHub.muse.running') : t('pubHub.muse.onDemand')}</strong>
                      </span>
                      {readiness.driver && (
                        <span className="muted">
                          {t('pubHub.muse.driverLabel')}<Mono>{workbenchDriverLabel(readiness.driver)}</Mono>
                        </span>
                      )}
                    </>
                  )}
                </div>
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  {!isReady && (
                    <Button size="sm" kind="primary" onClick={() => navigate('/plugins/ai.proxy.hub')}>
                      {t('pubHub.muse.goBindMuse')}
                    </Button>
                  )}
                  <Button size="sm" kind="ghost" busy={readinessLoading} onClick={() => void loadReadiness()}>
                    {t('pubHub.muse.recheck')}
                  </Button>
                </div>
              </div>

              {readiness && !readiness.ready && readiness.detail && (
                <div style={{ fontSize: 12, color: 'var(--fg2)', paddingLeft: 2 }}>
                  ⚠️ {readiness.detail}
                </div>
              )}

              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
                  gap: 10,
                }}
              >
                <button
                  type="button"
                  onClick={() => handleSelectMode('image_text')}
                  style={{
                    padding: '12px 14px',
                    borderRadius: 11,
                    textAlign: 'left',
                    cursor: 'pointer',
                    border: mode === 'image_text' ? `1.5px solid ${accent}` : '1px solid var(--line)',
                    background: mode === 'image_text' ? 'rgba(254,44,85,0.08)' : 'var(--bg2)',
                    color: 'var(--fg)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 6,
                  }}
                >
                  <div className="hstack" style={{ justifyContent: 'space-between', gap: 6 }}>
                    <strong style={{ fontSize: 13.5, color: mode === 'image_text' ? accent : 'var(--fg)' }}>
                      {t('pubHub.muse.modeImgTitle')}
                    </strong>
                    {mode === 'image_text' && <Badge tone="info">{t('pubHub.muse.selectedBadge')}</Badge>}
                  </div>
                  <div className="muted" style={{ fontSize: 12, lineHeight: 1.5 }}>
                    {t('pubHub.muse.modeImgDesc')}
                  </div>
                </button>

                <button
                  type="button"
                  onClick={() => handleSelectMode('video')}
                  style={{
                    padding: '12px 14px',
                    borderRadius: 11,
                    textAlign: 'left',
                    cursor: 'pointer',
                    border: mode === 'video' ? `1.5px solid ${accent}` : '1px solid var(--line)',
                    background: mode === 'video' ? 'rgba(254,44,85,0.08)' : 'var(--bg2)',
                    color: 'var(--fg)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 6,
                  }}
                >
                  <div className="hstack" style={{ justifyContent: 'space-between', gap: 6 }}>
                    <strong style={{ fontSize: 13.5, color: mode === 'video' ? accent : 'var(--fg)' }}>
                      {t('pubHub.muse.modeVidTitle')}
                    </strong>
                    {mode === 'video' && <Badge tone="info">{t('pubHub.muse.selectedBadge')}</Badge>}
                  </div>
                  <div className="muted" style={{ fontSize: 12, lineHeight: 1.5 }}>
                    {t('pubHub.muse.modeVidDesc')}
                  </div>
                </button>
              </div>
            </Stack>
          )}

          {/* 第 2 步：填写主题与生成参数 */}
          {step === 'params' && (
            <Stack gap={10}>
              {!isReady && (
                <div
                  className="hstack"
                  style={{
                    justifyContent: 'space-between',
                    flexWrap: 'wrap',
                    gap: 8,
                    padding: '8px 12px',
                    borderRadius: 9,
                    background: 'rgba(245,158,11,0.09)',
                    border: '1px solid rgba(245,158,11,0.35)',
                    fontSize: 12.5,
                  }}
                >
                  <span>{t('pubHub.muse.warnNotReady')}</span>
                  <div className="hstack" style={{ gap: 6 }}>
                    <Button size="sm" kind="ghost" onClick={() => setStep('ready')}>
                      {t('pubHub.muse.backStep1Verify')}
                    </Button>
                    <Button size="sm" kind="primary" onClick={() => navigate('/plugins/ai.proxy.hub')}>
                      {t('pubHub.muse.goBindMuse')}
                    </Button>
                  </div>
                </div>
              )}

              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                <div className="hstack" style={{ gap: 6 }}>
                  <Badge tone="info">
                    {mode === 'video' ? t('pubHub.muse.modeBadgeVid') : t('pubHub.muse.modeBadgeImg')}
                  </Badge>
                </div>
                <Button size="sm" kind="ghost" onClick={() => setStep('ready')}>
                  {t('pubHub.muse.switchMode')}
                </Button>
              </div>

              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 160px), 1fr))',
                  gap: 10,
                }}
              >
                <Field label={t('pubHub.muse.topicLabel')}>
                  <Input
                    value={topic}
                    onChange={setTopic}
                    placeholder={
                      mode === 'video'
                        ? t('pubHub.muse.topicPhVid')
                        : t('pubHub.muse.topicPhImg')
                    }
                    disabled={imgBusy || vidBusy}
                  />
                </Field>
                <Field label={t('pubHub.muse.styleLabel')}>
                  <Select
                    value={style}
                    onChange={setStyle}
                    options={styleOptions}
                    disabled={imgBusy || vidBusy}
                  />
                </Field>
                <Field label={t('pubHub.muse.extraLabel')}>
                  <Input
                    value={extra}
                    onChange={setExtra}
                    placeholder={t('pubHub.muse.extraPh')}
                    disabled={imgBusy || vidBusy}
                  />
                </Field>
              </div>

              {mode === 'image_text' ? (
                <div className="hstack" style={{ gap: 10, flexWrap: 'wrap' }}>
                  <div style={{ width: 130 }}>
                    <Field label={t('pubHub.muse.imgCountLabel')}>
                      <Select
                        value={imgCount}
                        onChange={setImgCount}
                        options={[
                          { value: '1', label: t('pubHub.muse.imgOpt1') },
                          { value: '2', label: t('pubHub.muse.imgOpt2') },
                          { value: '3', label: t('pubHub.muse.imgOpt3') },
                          { value: '4', label: t('pubHub.muse.imgOpt4') },
                          { value: '6', label: t('pubHub.muse.imgOpt6') },
                        ]}
                        disabled={imgBusy}
                      />
                    </Field>
                  </div>
                  <div style={{ minWidth: 210 }}>
                    <Field label={t('pubHub.muse.imgRatioLabel')}>
                      <Select
                        value={imgSize}
                        onChange={setImgSize}
                        options={imgRatioOptions}
                        disabled={imgBusy}
                      />
                    </Field>
                  </div>
                </div>
              ) : (
                <div className="hstack" style={{ gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                  <div style={{ minWidth: 190 }}>
                    <Field label={t('pubHub.muse.vidRatioLabel')}>
                      <Select value={vidSize} onChange={setVidSize} options={vidRatioOptions} disabled={vidBusy} />
                    </Field>
                  </div>
                  <div style={{ minWidth: 210 }}>
                    <Field label={t('pubHub.muse.vidDurLabel')}>
                      <Input
                        type="number"
                        value={vidDuration}
                        onChange={setVidDuration}
                        placeholder={t('pubHub.muse.vidDurPh')}
                        disabled={vidBusy}
                      />
                    </Field>
                  </div>
                  <div style={{ paddingBottom: 6 }}>
                    <Toggle checked={genCover} onChange={setGenCover} label={t('pubHub.muse.genCoverToggle')} />
                  </div>
                </div>
              )}
            </Stack>
          )}

          {/* 第 3 步：一键生成并回填发布器 */}
          {step === 'generate' && (
            <Stack gap={10}>
              {(!isReady || !hasTopic) && (
                <div
                  className="hstack"
                  style={{
                    justifyContent: 'space-between',
                    flexWrap: 'wrap',
                    gap: 8,
                    padding: '9px 12px',
                    borderRadius: 9,
                    background: 'rgba(245,158,11,0.09)',
                    border: '1px solid rgba(245,158,11,0.35)',
                    fontSize: 12.5,
                  }}
                >
                  <span>
                    {t('pubHub.muse.missingPrereqs', { items: [!isReady ? t('pubHub.muse.missingMuse') : '', !hasTopic ? t('pubHub.muse.missingTopic') : ''].filter(Boolean).join(', ') })}
                  </span>
                  <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                    {!isReady && (
                      <Button size="sm" kind="ghost" onClick={() => setStep('ready')}>
                        {t('pubHub.muse.goStep1Muse')}
                      </Button>
                    )}
                    {!hasTopic && (
                      <Button size="sm" kind="primary" onClick={() => setStep('params')}>
                        {t('pubHub.muse.goStep2Topic')}
                      </Button>
                    )}
                  </div>
                </div>
              )}

              <div
                style={{
                  padding: '12px 14px',
                  borderRadius: 10,
                  background: 'var(--bg2)',
                  border: '1px solid var(--line)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 10,
                }}
              >
                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone="info">
                      {mode === 'video' ? t('pubHub.muse.genVidBadge', { plat: platName }) : t('pubHub.muse.genImgBadge', { plat: platName })}
                    </Badge>
                    <Badge tone={isReady ? 'ok' : 'warn'}>
                      {isReady ? t('pubHub.muse.readyShort', { n: readiness?.accounts_count ?? 0 }) : t('pubHub.muse.notReadyShort')}
                    </Badge>
                  </div>
                  {mode === 'image_text' ? (
                    <Button
                      kind="primary"
                      busy={imgBusy}
                      disabled={!canGenerate}
                      onClick={() => void handleGenerateImageText()}
                    >
                      {t('pubHub.muse.genImgBtn', { plat: platName })}
                    </Button>
                  ) : (
                    <Button
                      kind="primary"
                      busy={vidBusy}
                      disabled={!canGenerate}
                      onClick={() => void handleGenerateVideo()}
                    >
                      {t('pubHub.muse.genVidBtn', { plat: platName })}
                    </Button>
                  )}
                </div>

                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))',
                    gap: 8,
                    fontSize: 12.5,
                  }}
                >
                  <div>
                    <span className="muted">{t('pubHub.muse.rowTopic')}</span>
                    <strong>{topic.trim() || t('pubHub.cover.notFilled')}</strong>
                  </div>
                  <div>
                    <span className="muted">{t('pubHub.muse.rowStyle')}</span>
                    <strong>{styleLabel}</strong>
                  </div>
                  <div>
                    <span className="muted">{t('pubHub.muse.rowSpec')}</span>
                    <strong>
                      {mode === 'video'
                        ? `${vidRatioLabel} · ${parseOptionalDuration(vidDuration) ? t('pubHub.muse.secUnit', { n: parseOptionalDuration(vidDuration) as number }) : t('pubHub.muse.autoDuration')} · ${genCover ? t('pubHub.muse.withCover') : t('pubHub.muse.noCover')}`
                        : t('pubHub.muse.imgSummary', { n: imgCount, size: imgRatioLabel })}
                    </strong>
                  </div>
                  {extra.trim() && (
                    <div>
                      <span className="muted">{t('pubHub.muse.rowExtra')}</span>
                      <span>{extra.trim()}</span>
                    </div>
                  )}
                </div>
              </div>

              {(imgBusy || vidBusy) && (
                <div
                  style={{
                    padding: '10px 12px',
                    borderRadius: 9,
                    background: 'rgba(59,130,246,0.08)',
                    border: '1px solid rgba(59,130,246,0.3)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 4,
                    fontSize: 12.5,
                  }}
                >
                  <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                    <Badge tone="info">
                      {vidBusy
                        ? t('pubHub.muse.submittingVid', { sec: busyElapsedSec })
                        : t('pubHub.muse.submittingImg', { n: imgCount, sec: busyElapsedSec })}
                    </Badge>
                    <Button size="sm" kind="ghost" onClick={() => navigate('/plugins/ai.proxy.hub?tab=history')}>
                      {t('pubHub.muse.viewProxyLog')}
                    </Button>
                  </div>
                  <div className="muted" style={{ fontSize: 12 }}>
                    {vidBusy
                      ? t('pubHub.muse.vidFlowHint')
                      : t('pubHub.muse.imgFlowHint')}
                  </div>
                </div>
              )}

              {lastWarnings.length > 0 && (
                <div
                  style={{
                    padding: '9px 12px',
                    borderRadius: 9,
                    background: 'rgba(245,158,11,0.1)',
                    border: '1px solid rgba(245,158,11,0.35)',
                    fontSize: 12,
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 4,
                  }}
                >
                  <strong>{t('pubHub.muse.warnTitle')}</strong>
                  {lastWarnings.map((w, i) => (
                    <div key={i}>• {w}</div>
                  ))}
                </div>
              )}

              {lastDoneMsg && (
                <div
                  style={{
                    padding: '9px 12px',
                    borderRadius: 9,
                    background: 'rgba(16,185,129,0.1)',
                    border: '1px solid rgba(16,185,129,0.35)',
                    color: '#059669',
                    fontSize: 12.5,
                    fontWeight: 600,
                  }}
                >
                  ✓ {lastDoneMsg}
                </div>
              )}

              {activeJob && (
                <div
                  style={{
                    padding: '10px 12px',
                    borderRadius: 9,
                    background:
                      activeJob.status === 'failed' || activeJob.status === 'cancelled'
                        ? 'rgba(239,68,68,0.06)'
                        : 'var(--bg2)',
                    border:
                      activeJob.status === 'failed' || activeJob.status === 'cancelled'
                        ? '1px solid rgba(239,68,68,0.35)'
                        : '1px solid var(--line)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 8,
                    fontSize: 12.5,
                  }}
                >
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      flexWrap: 'wrap',
                      gap: 8,
                    }}
                  >
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <Badge
                        tone={
                          activeJob.status === 'completed'
                            ? 'ok'
                            : activeJob.status === 'failed' || activeJob.status === 'cancelled'
                              ? 'bad'
                              : 'info'
                        }
                      >
                        {activeJob.status === 'completed'
                          ? t('pubHub.muse.jobDoneBadge')
                          : activeJob.status === 'failed' || activeJob.status === 'cancelled'
                            ? t('pubHub.muse.jobFailBadge')
                            : t('pubHub.muse.jobRenderBadge', { pct: renderPct })}
                      </Badge>
                      <Mono>{activeJob.taskId}</Mono>
                    </div>
                    <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                      {isVideoRendering && (
                        <>
                          <Button
                            size="sm"
                            kind="ghost"
                            busy={pollBusy}
                            onClick={() => void pollVideoJobOnce(activeJob.taskId, true)}
                          >
                            {t('pubHub.muse.refreshNow')}
                          </Button>
                          <Button
                            size="sm"
                            kind="danger"
                            busy={cancelBusy}
                            onClick={() => void handleCancelVideoJob(activeJob.taskId)}
                          >
                            {t('pubHub.muse.cancelJob')}
                          </Button>
                        </>
                      )}
                      {(activeJob.status === 'failed' || activeJob.status === 'cancelled') && (
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => {
                            setMode('image_text')
                            setStep('params')
                          }}
                        >
                          {t('pubHub.muse.switchToImg')}
                        </Button>
                      )}
                      <Button size="sm" kind="ghost" onClick={() => navigate('/plugins/ai.proxy.hub?tab=history')}>
                        {t('pubHub.muse.viewHistory')}
                      </Button>
                    </div>
                  </div>
                  {activeStageMessage && !activeError && (
                    <div className="muted" style={{ fontSize: 12 }}>
                      {activeStageMessage}
                    </div>
                  )}
                  {activeError && (
                    <div style={{ color: '#dc2626', fontSize: 12.5, lineHeight: 1.55 }}>
                      <strong>{t('pubHub.muse.reasonLabel')}</strong>
                      {activeError}
                    </div>
                  )}
                  {activeJob.upstreamReply && (
                    <div
                      style={{
                        padding: '8px 10px',
                        borderRadius: 7,
                        background: 'var(--bg3)',
                        border: '1px solid var(--line)',
                        fontSize: 12,
                        lineHeight: 1.5,
                        whiteSpace: 'pre-wrap',
                        wordBreak: 'break-word',
                      }}
                    >
                      <div className="muted" style={{ marginBottom: 4, fontWeight: 600 }}>
                        {t('pubHub.muse.upstreamRejectLabel')}
                      </div>
                      {activeJob.upstreamReply}
                    </div>
                  )}
                  <div
                    style={{
                      width: '100%',
                      height: 6,
                      borderRadius: 999,
                      background: 'var(--bg3)',
                      overflow: 'hidden',
                    }}
                  >
                    <div
                      style={{
                        width: `${activeJob.status === 'completed' ? 100 : Math.max(6, renderPct)}%`,
                        height: '100%',
                        borderRadius: 999,
                        background:
                          activeJob.status === 'failed' || activeJob.status === 'cancelled'
                            ? '#ef4444'
                            : activeJob.status === 'completed'
                              ? '#10b981'
                              : accent,
                        transition: 'width 0.35s ease',
                      }}
                    />
                  </div>
                </div>
              )}
            </Stack>
          )}

          <StepWizardFooter
            steps={steps}
            activeId={step}
            onChange={setStep}
            flowKey={flowKey}
            mode={flowMode}
            pendingHint={pendingHint}
            readyHint={readyHint}
            finishAction={
              isGenerated ? (
                <Button size="sm" kind="ghost" onClick={() => setStep('params')}>
                  {t('pubHub.muse.regenerateBtn')}
                </Button>
              ) : undefined
            }
          />
        </Stack>
      )}
    </Card>
  )
}
