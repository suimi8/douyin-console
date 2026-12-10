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
import { useAuth } from '../AuthContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { toast } from './Toast'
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

interface MuseReadiness {
  ready: boolean
  running: boolean
  accounts_count: number
  driver: string
  detail: string
}

const IMG_RATIO_OPTIONS = [
  { value: '3:4', label: '3:4 竖图（小红书/抖音图文推荐）' },
  { value: '9:16', label: '9:16 竖屏全屏' },
  { value: '1:1', label: '1:1 方形' },
  { value: '4:3', label: '4:3 横图' },
  { value: '16:9', label: '16:9 宽屏' },
]

const VID_RATIO_OPTIONS = [
  { value: '9:16', label: '9:16 竖屏短视频（推荐）' },
  { value: '16:9', label: '16:9 横屏视频' },
  { value: '1:1', label: '1:1 方形视频' },
]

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
  platform: 'xiaohongshu' | 'douyin'
  defaultMode?: 'image_text' | 'video'
  defaultTopic?: string
  defaultStyle?: string
  styleOptions: Array<{ value: string; label: string }>
  onImageTextReady: (bundle: MuseImageTextBundle) => void
  onVideoStarted: (bundle: MuseVideoBundle) => void
  onVideoReady: (asset: MediaAssetItem) => void
  onVideoRenderingChange?: (rendering: boolean) => void
}) {
  const {
    platform,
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
        activeJob?: {
          taskId: string
          status: string
          progress: number
          error?: string
        } | null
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
  const [lastDoneMsg, setLastDoneMsg] = useState('')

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
  const [activeJob, setActiveJob] = useState<{
    taskId: string
    status: string
    progress: number
    error?: string
  } | null>(initialDraft.activeJob ?? null)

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
      api
        .get<{
          ok: boolean
          task_id: string
          status: string
          progress: number
          asset?: MediaAssetItem | null
          error?: string
        }>(`/api/media_assets/muse/video_job/${encodeURIComponent(activeTaskId)}`)
        .then((res) => {
          setActiveJob({
            taskId: res.task_id,
            status: res.status,
            progress: res.progress || 0,
            error: res.error,
          })
          if (res.status === 'completed' && res.asset) {
            onVideoReadyRef.current(res.asset)
            setLastDoneMsg('Muse AI 视频渲染完成，已自动归档至统一素材库并挂载至发布器')
            toast.success('Muse AI 视频渲染完成，已自动归档至素材库并载入发布器！')
          } else if (res.status === 'failed') {
            toast.warn(res.error || 'Muse 视频渲染失败')
          }
        })
        .catch(() => {})
    }, 3500)
    return () => window.clearInterval(timer)
  }, [activeTaskId, activeTaskStatus])

  const handleGenerateImageText = async () => {
    if (!readiness?.ready) {
      toast.warn('请先完成 Muse 账号绑定并确认就绪')
      return
    }
    const clean = topic.trim()
    if (!clean) {
      toast.warn('请先输入创作主题或关键词')
      return
    }
    setImgBusy(true)
    setErr(null)
    setLastDoneMsg('')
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
      const doneText = `已生成 ${res.assets?.length || 0} 张配图与文案并存入全平台素材库，已自动回填发布器`
      setLastDoneMsg(doneText)
      toast.success(
        `Muse 一键图文完成：已生成 ${res.assets?.length || 0} 张配图并存入全平台素材库，已自动填入发布器！`,
      )
      if (res.warnings && res.warnings.length > 0) {
        toast.info(res.warnings[0])
      }
      void loadReadiness()
    } catch (e) {
      setErr(toErr(e, 'Muse 一键生成图文失败'))
    } finally {
      setImgBusy(false)
    }
  }

  const handleGenerateVideo = async () => {
    if (!readiness?.ready) {
      toast.warn('请先完成 Muse 账号绑定并确认就绪')
      return
    }
    const clean = topic.trim()
    if (!clean) {
      toast.warn('请先输入视频创作主题或关键词')
      return
    }
    setVidBusy(true)
    setErr(null)
    setLastDoneMsg('')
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
        180000,
      )
      onVideoStarted(res)
      if (res.video_asset) {
        setActiveJob({ taskId: res.task_id, status: 'completed', progress: 1 })
        onVideoReady(res.video_asset)
        setLastDoneMsg('Muse AI 视频与文案已生成，已自动归档至素材库并回填发布器')
        toast.success('Muse 一键视频已生成并自动填入发布器！')
      } else {
        setActiveJob({
          taskId: res.task_id,
          status: res.status || 'queued',
          progress: res.progress || 0,
        })
        toast.success(`已提交 Muse 视频渲染任务 ${res.task_id}，文案与封面已填入，视频完成后将自动挂载！`)
      }
      void loadReadiness()
    } catch (e) {
      setErr(toErr(e, 'Muse 一键生成视频失败'))
    } finally {
      setVidBusy(false)
    }
  }

  const accent = platform === 'xiaohongshu' ? '#ff2442' : '#fe2c55'
  const platName = platform === 'xiaohongshu' ? '小红书' : '抖音'
  const isReady = Boolean(readiness?.ready)
  const hasTopic = topic.trim().length > 0
  const canGenerate = isReady && hasTopic
  const isVideoRendering = Boolean(
    activeJob &&
      activeJob.taskId &&
      !['completed', 'failed', 'cancelled', 'interrupted'].includes(activeJob.status),
  )
  const isGenerated = Boolean(lastDoneMsg || activeJob?.status === 'completed')
  const styleLabel = styleOptions.find((o) => o.value === style)?.label || style || '默认风格'
  const imgRatioLabel = IMG_RATIO_OPTIONS.find((o) => o.value === imgSize)?.label || imgSize
  const vidRatioLabel = VID_RATIO_OPTIONS.find((o) => o.value === vidSize)?.label || vidSize
  const renderPct = Math.max(0, Math.min(100, Math.round((activeJob?.progress || 0) * 100)))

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
        title: '核验 Muse 就绪与选择形态',
        desc: isReady
          ? `${readiness?.accounts_count ?? 0} 个账号 · ${mode === 'video' ? '视频模式' : '图文模式'}`
          : '先确认 Muse 号池就绪并选择图文或视频形态',
        done: isReady,
        unlocked: true,
        badge: isReady ? `${readiness?.accounts_count ?? 0} 账号` : '未就绪',
      },
      {
        id: 'params',
        title: '填写主题与生成参数',
        desc: hasTopic
          ? `${mode === 'video' ? `${vidSize} · ${parseOptionalDuration(vidDuration) ? `${parseOptionalDuration(vidDuration)}s` : '按内容自动时长'}` : `${imgCount} 张 · ${imgSize}`}`
          : '填写创作主题、风格与画幅参数',
        done: hasTopic,
        unlocked: isReady,
        lockReason: '请先在第 1 步完成 Muse 账号绑定与就绪核验',
        badge: hasTopic ? '已填写' : '待填写',
      },
      {
        id: 'generate',
        title: '一键生成并回填发布器',
        desc: isGenerated
          ? '已完成生成并自动回填发布器'
          : isVideoRendering
            ? `视频渲染中 (${renderPct}%)`
            : '核对配置并启动 Muse 一键生成',
        done: isGenerated,
        unlocked: canGenerate,
        lockReason: !isReady
          ? '请先在第 1 步完成 Muse 账号绑定与就绪核验'
          : '请先在第 2 步填写创作主题或关键词',
        badge: isGenerated
          ? '已完成'
          : isVideoRendering
            ? `${renderPct}%`
            : canGenerate
              ? '可生成'
              : '待前置',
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
    ],
  )

  const pendingHint =
    step === 'ready'
      ? '请先前往绑定 Muse 账号并点击「刷新」确认就绪'
      : step === 'params'
        ? '请先填写创作主题或关键词后再进入下一步'
        : isVideoRendering
          ? `视频任务 ${activeJob?.taskId || ''} 正在云端渲染 (${renderPct}%)，完成后将自动挂载`
          : !canGenerate
            ? '请先补齐 Muse 账号就绪态与创作主题'
            : `点击上方「Muse 一键生成${platName}${mode === 'video' ? '视频' : '图文'}」即可开始生成并自动回填`

  const readyHint =
    step === 'ready'
      ? `Muse 号池已就绪，已选「${mode === 'video' ? '视频' : '图文'}」形态，点击进入第 2 步填写参数`
      : step === 'params'
        ? '主题与生成参数已配置完成，点击进入第 3 步一键生成并回填'
        : '内容已生成并回填至发布器，可直接继续发布或换主题再生成'

  return (
    <Card
      title={`🎨 Muse 一键生成${platName}图文 / 视频（全自动入素材库）`}
      subtitle="直连 Muse 反代多模态引擎：一键产出文案、话题、高清 AI 配图或短视频，并永久沉淀至全平台统一素材库"
      actions={
        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
          {readiness ? (
            <Badge tone={readiness.ready ? 'ok' : 'warn'}>
              {readiness.ready
                ? `🟢 Muse 就绪 (${readiness.accounts_count} 账号 · ${readiness.running ? '运行中' : '按需启动'})`
                : '🟡 Muse 未绑号'}
            </Badge>
          ) : null}
          {readiness && !readiness.ready && (
            <Button size="sm" kind="primary" onClick={() => navigate('/plugins/ai.proxy.hub')}>
              前往绑定 Muse →
            </Button>
          )}
          <Button size="sm" kind="ghost" busy={readinessLoading} onClick={() => void loadReadiness()}>
            刷新
          </Button>
          <Button size="sm" kind="ghost" onClick={() => setExpanded((v) => !v)}>
            {expanded ? '收起' : '展开'}
          </Button>
        </div>
      }
    >
      {expanded && (
        <Stack gap={10}>
          <StepWizardBar
            compact
            title={`Muse 一键${platName}创作向导`}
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
                <Badge tone="info">🎬 视频后台渲染中 ({renderPct}%)</Badge>
                <Mono>{activeJob.taskId}</Mono>
              </div>
              <Button size="sm" kind="ghost" onClick={() => setStep('generate')}>
                查看进度 →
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
                        ? '检测 Muse 状态中...'
                        : '未获取到 Muse 状态'
                      : isReady
                        ? '🟢 Muse 引擎就绪'
                        : '🟡 Muse 尚未绑定账号'}
                  </Badge>
                  {readiness && (
                    <>
                      <span>
                        已绑账号：<strong>{readiness.accounts_count}</strong> 个
                      </span>
                      <span>
                        服务状态：<strong>{readiness.running ? '运行中' : '按需启动'}</strong>
                      </span>
                      {readiness.driver && (
                        <span className="muted">
                          驱动：<Mono>{readiness.driver}</Mono>
                        </span>
                      )}
                    </>
                  )}
                </div>
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  {!isReady && (
                    <Button size="sm" kind="primary" onClick={() => navigate('/plugins/ai.proxy.hub')}>
                      前往绑定 Muse →
                    </Button>
                  )}
                  <Button size="sm" kind="ghost" busy={readinessLoading} onClick={() => void loadReadiness()}>
                    重新核验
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
                      🖼 Muse 一键生成图文
                    </strong>
                    {mode === 'image_text' && <Badge tone="info">当前已选</Badge>}
                  </div>
                  <div className="muted" style={{ fontSize: 12, lineHeight: 1.5 }}>
                    一键生成标题 + 正文 + #话题 + 1~6 张 AI 配图，永久存入统一素材库并自动回填发布器。
                  </div>
                  {isReady && (
                    <div style={{ fontSize: 11.5, color: accent, fontWeight: 600 }}>
                      点击直接进入第 2 步填写主题 →
                    </div>
                  )}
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
                      🎬 Muse 一键生成视频
                    </strong>
                    {mode === 'video' && <Badge tone="info">当前已选</Badge>}
                  </div>
                  <div className="muted" style={{ fontSize: 12, lineHeight: 1.5 }}>
                    一键产出文案 + 话题 + 可选封面 + 异步 AI 短视频，云端渲染完成后自动归档并挂载。
                  </div>
                  {isReady && (
                    <div style={{ fontSize: 11.5, color: accent, fontWeight: 600 }}>
                      点击直接进入第 2 步填写主题 →
                    </div>
                  )}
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
                  <span>⚠️ 前置提醒：Muse 账号尚未就绪，您可先完善主题参数，启动生成前需完成第 1 步核验。</span>
                  <div className="hstack" style={{ gap: 6 }}>
                    <Button size="sm" kind="ghost" onClick={() => setStep('ready')}>
                      返回第 1 步核验
                    </Button>
                    <Button size="sm" kind="primary" onClick={() => navigate('/plugins/ai.proxy.hub')}>
                      前往绑定 Muse →
                    </Button>
                  </div>
                </div>
              )}

              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                <div className="hstack" style={{ gap: 6 }}>
                  <Badge tone="info">
                    {mode === 'video' ? '🎬 视频形态（文案 + 短视频 + 封面）' : '🖼 图文形态（文案 + 多图）'}
                  </Badge>
                </div>
                <Button size="sm" kind="ghost" onClick={() => setStep('ready')}>
                  切换生成形态
                </Button>
              </div>

              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'minmax(200px, 1.5fr) minmax(150px, 1fr) minmax(160px, 1fr)',
                  gap: 10,
                }}
              >
                <Field label="创作主题 / 关键词 *">
                  <Input
                    value={topic}
                    onChange={setTopic}
                    placeholder={
                      mode === 'video'
                        ? '如：雨夜东京街头氛围感穿搭、极简桌面改造延时...'
                        : '如：秋季通勤显瘦穿搭、10平出租屋温柔灯饰改造...'
                    }
                    disabled={imgBusy || vidBusy}
                  />
                </Field>
                <Field label="内容风格">
                  <Select
                    value={style}
                    onChange={setStyle}
                    options={styleOptions}
                    disabled={imgBusy || vidBusy}
                  />
                </Field>
                <Field label="画面 / 文案补充要求（可选）">
                  <Input
                    value={extra}
                    onChange={setExtra}
                    placeholder="如：胶片暖色调、突出实用细节..."
                    disabled={imgBusy || vidBusy}
                  />
                </Field>
              </div>

              {mode === 'image_text' ? (
                <div className="hstack" style={{ gap: 10, flexWrap: 'wrap' }}>
                  <div style={{ width: 130 }}>
                    <Field label="生成图数 (1~6)">
                      <Select
                        value={imgCount}
                        onChange={setImgCount}
                        options={[
                          { value: '1', label: '1 张（封面）' },
                          { value: '2', label: '2 张' },
                          { value: '3', label: '3 张（推荐）' },
                          { value: '4', label: '4 张' },
                          { value: '6', label: '6 张（完整图集）' },
                        ]}
                        disabled={imgBusy}
                      />
                    </Field>
                  </div>
                  <div style={{ minWidth: 210 }}>
                    <Field label="配图比例">
                      <Select
                        value={imgSize}
                        onChange={setImgSize}
                        options={IMG_RATIO_OPTIONS}
                        disabled={imgBusy}
                      />
                    </Field>
                  </div>
                </div>
              ) : (
                <div className="hstack" style={{ gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                  <div style={{ minWidth: 190 }}>
                    <Field label="视频比例">
                      <Select value={vidSize} onChange={setVidSize} options={VID_RATIO_OPTIONS} disabled={vidBusy} />
                    </Field>
                  </div>
                  <div style={{ minWidth: 210 }}>
                    <Field label="视频时长（可选，秒）">
                      <Input
                        type="number"
                        value={vidDuration}
                        onChange={setVidDuration}
                        placeholder="留空：按内容自动决定长度"
                        disabled={vidBusy}
                      />
                    </Field>
                  </div>
                  <div style={{ paddingBottom: 6 }}>
                    <Toggle checked={genCover} onChange={setGenCover} label="同步生成 Muse 视频封面" />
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
                    ⚠️ 启动生成前还缺少前置项：
                    {[
                      !isReady ? 'Muse 账号未就绪' : '',
                      !hasTopic ? '未填写创作主题' : '',
                    ]
                      .filter(Boolean)
                      .join('、')}
                    。
                  </span>
                  <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                    {!isReady && (
                      <Button size="sm" kind="ghost" onClick={() => setStep('ready')}>
                        去第 1 步核验 Muse
                      </Button>
                    )}
                    {!hasTopic && (
                      <Button size="sm" kind="primary" onClick={() => setStep('params')}>
                        去第 2 步填写主题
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
                      {mode === 'video' ? `🎬 ${platName}视频生成` : `🖼 ${platName}图文生成`}
                    </Badge>
                    <Badge tone={isReady ? 'ok' : 'warn'}>
                      {isReady ? `Muse 就绪 (${readiness?.accounts_count} 账号)` : 'Muse 未就绪'}
                    </Badge>
                  </div>
                  {mode === 'image_text' ? (
                    <Button
                      kind="primary"
                      busy={imgBusy}
                      disabled={!canGenerate}
                      onClick={() => void handleGenerateImageText()}
                    >
                      🎨 Muse 一键生成{platName}图文
                    </Button>
                  ) : (
                    <Button
                      kind="primary"
                      busy={vidBusy}
                      disabled={!canGenerate}
                      onClick={() => void handleGenerateVideo()}
                    >
                      🎬 Muse 一键生成{platName}视频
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
                    <span className="muted">创作主题：</span>
                    <strong>{topic.trim() || '（未填写）'}</strong>
                  </div>
                  <div>
                    <span className="muted">内容风格：</span>
                    <strong>{styleLabel}</strong>
                  </div>
                  <div>
                    <span className="muted">生成规格：</span>
                    <strong>
                      {mode === 'video'
                        ? `${vidRatioLabel} · ${parseOptionalDuration(vidDuration) ? `${parseOptionalDuration(vidDuration)} 秒` : '按内容自动时长'} · ${genCover ? '含封面' : '无封面'}`
                        : `${imgCount} 张 · ${imgRatioLabel}`}
                    </strong>
                  </div>
                  {extra.trim() && (
                    <div>
                      <span className="muted">补充要求：</span>
                      <span>{extra.trim()}</span>
                    </div>
                  )}
                </div>
              </div>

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
                    background: 'var(--bg2)',
                    border: '1px solid var(--line)',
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
                            : activeJob.status === 'failed'
                              ? 'bad'
                              : 'info'
                        }
                      >
                        {activeJob.status === 'completed'
                          ? '✓ 视频渲染完成并已自动挂载'
                          : activeJob.status === 'failed'
                            ? '✕ 渲染失败'
                            : `🎬 视频渲染中 (${renderPct}%)`}
                      </Badge>
                      <Mono>{activeJob.taskId}</Mono>
                    </div>
                    {activeJob.error && <span style={{ color: '#ef4444' }}>{activeJob.error}</span>}
                  </div>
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
                          activeJob.status === 'failed'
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
                  ↻ 调整主题再生成
                </Button>
              ) : undefined
            }
          />
        </Stack>
      )}
    </Card>
  )
}
