// 采集并保存一次快照。指标、作品列表和可选模型诊断都引用该样本。
import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, assertOk, useAction } from '../api'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { usePlatform } from '../PlatformContext'
import { t, useLang } from '../i18n'
import { snapshotBody } from '../lib/creatorSample'
import { updateBackgroundTask, upsertBackgroundTask } from '../lib/backgroundTaskStore'
import { sendPublishHandoff } from '../lib/handoffStore'
import TrendChart from '../components/TrendChart'
import type { TrendPoint } from '../components/TrendChart'
import {
  StepWizardBar,
  StepWizardFooter,
  type WizardStepDef,
} from '../components/StepWizard'
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorBox,
  Field,
  Input,
  Loading,
  Select,
  Stack,
  StatRow,
  StatTile,
  Table,
  fmtNum,
  fmtTime,
} from '../components/ui'
import type { TableColumn } from '../components/ui'
import CreatorAiDiagnostics from '../components/CreatorAiDiagnostics'
import CreatorReportHistory from '../components/CreatorReportHistory'
import EpisodeReviewPanel from '../components/EpisodeReviewPanel'
import AttributionFunnelCard from '../components/AttributionFunnelCard'
import { HelpTipPopover } from '../components/HelpTip'

// ---------------------------------------------------------------- 类型

interface AwemeStats {
  digg_count?: number
  comment_count?: number
  collect_count?: number
  share_count?: number
  forward_count?: number
  play_count?: number
}

interface AwemeItem {
  aweme_id?: string
  kind?: string
  media_type?: number
  desc?: string
  create_time?: number
  duration_ms?: number
  /** 原始 aweme 用 statistics, slim_aweme 用 stats, 两种都兼容。 */
  statistics?: AwemeStats
  stats?: AwemeStats
  images?: unknown[]
}

interface ProfileData {
  nickname?: string
  display_id?: string
  avatar?: string
  signature?: string
  follower_count?: number
  following_count?: number
  total_favorited?: number
  aweme_count?: number
  ip_location?: string
}

interface Identity {
  sec_uid?: string
  uid?: string
  nickname?: string
  via?: string
}

/** POST /api/creator/insights/snapshot 响应。 */
interface SnapshotResp {
  snapshot_id?: string
  ok?: boolean
  identity?: Identity
  profile?: ProfileData
  posts?: AwemeItem[]
  total?: number
  error?: string | null
}

type MetricKey = 'digg' | 'comment' | 'share' | 'collect' | 'interact'
/** 采集维度: 按作品数量 / 按发布时间区间（年月）。 */
type SampleMode = 'count' | 'range'
/** 统一流程向导步骤: 采集样本 → 资料与指标 → AI 分析与诊断。 */
type InsightStep = 'input' | 'metrics' | 'ai'

interface PostRow {
  id: string
  time: number | null
  desc: string
  kind: 'video' | 'image_text'
  digg: number
  comment: number
  share: number
  collect: number
  play: number | null
  interact: number
}

interface CollectResult {
  snapshotId: string
  target: string
  identity?: Identity
  profile?: ProfileData
  posts: PostRow[]
  warning: string | null
}

// ---------------------------------------------------------------- 常量

const SNAPSHOT_TIMEOUT_MS = 120000
const METRICS: MetricKey[] = ['digg', 'comment', 'share', 'collect', 'interact']

// ---------------------------------------------------------------- 工具

function num(v: unknown): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : 0
}

function optNum(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

function toRow(a: AwemeItem, i: number): PostRow {
  const s: AwemeStats = a.statistics ?? a.stats ?? {}
  const digg = num(s.digg_count)
  const comment = num(s.comment_count)
  const share = num(s.share_count ?? s.forward_count)
  const collect = num(s.collect_count)
  const isImage = a.kind === 'image_text' || (Array.isArray(a.images) && a.images.length > 0)
  const ts = optNum(a.create_time)
  return {
    id: String(a.aweme_id || `idx-${i}`),
    time: ts && ts > 0 ? ts : null,
    desc: String(a.desc ?? '').trim(),
    kind: isImage ? 'image_text' : 'video',
    digg,
    comment,
    share,
    collect,
    play: optNum(s.play_count),
    interact: digg + comment + share + collect,
  }
}

function avg(values: number[]): number {
  return values.length ? values.reduce((a, b) => a + b, 0) / values.length : 0
}

function median(values: number[]): number {
  if (!values.length) return 0
  const s = [...values].sort((a, b) => a - b)
  const m = Math.floor(s.length / 2)
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2
}

function fmtPct(v: number | null): string {
  if (v === null || !Number.isFinite(v)) return '—'
  return `${(v * 100).toFixed(v < 0.01 ? 2 : 1)}%`
}

function fmtDate(ts: number | null): string {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

interface Kpis {
  sample: number
  avgDigg: number
  medianDigg: number
  avgComment: number
  avgShare: number
  avgCollect: number
  avgInteract: number
  engagement: number | null
  perWeek: number | null
  imageRatio: number
  hitRate: number
}

function computeKpis(posts: PostRow[], follower: number | null): Kpis {
  const interacts = posts.map((p) => p.interact)
  const avgInteract = avg(interacts)
  const times = posts.map((p) => p.time).filter((t): t is number => t !== null)
  let perWeek: number | null = null
  if (times.length >= 2) {
    const spanDays = (Math.max(...times) - Math.min(...times)) / 86400
    if (spanDays > 0) perWeek = (times.length / spanDays) * 7
  }
  const med = median(interacts)
  return {
    sample: posts.length,
    avgDigg: avg(posts.map((p) => p.digg)),
    medianDigg: median(posts.map((p) => p.digg)),
    avgComment: avg(posts.map((p) => p.comment)),
    avgShare: avg(posts.map((p) => p.share)),
    avgCollect: avg(posts.map((p) => p.collect)),
    avgInteract,
    engagement: follower && follower > 0 ? avgInteract / follower : null,
    perWeek,
    imageRatio: posts.length ? posts.filter((p) => p.kind === 'image_text').length / posts.length : 0,
    // 爆款率: 总互动 ≥ 中位数 3 倍的作品占比
    hitRate: posts.length && med > 0 ? posts.filter((p) => p.interact >= med * 3).length / posts.length : 0,
  }
}

export default function CreatorInsights() {
  const [lang] = useLang()
  const navigate = useNavigate()
  const { user } = useAuth()
  const { activePlatform } = usePlatform()
  const { activeAccount, loading } = useAccount()
  const wrongAccount = (activeAccount?.platform || 'douyin').toLowerCase() !== 'douyin'
  const modes: { value: SampleMode; label: string }[] = [
    { value: 'count', label: t('cri.sample.mode.count') },
    { value: 'range', label: t('cri.sample.mode.range') },
  ]
  const [target, setTarget] = useState('')
  const [sampleMode, setSampleMode] = useState<SampleMode>('count')
  const [sampleCount, setSampleCount] = useState('30')
  const [rangeFrom, setRangeFrom] = useState('')
  const [rangeTo, setRangeTo] = useState('')
  const [analyzedId, setAnalyzedId] = useState('')
  /** 统一流程向导当前步。 */
  const [step, setStep] = useState<InsightStep>('input')
  /** 作品列表默认收起（折叠态）, 点击展开。 */
  const [worksOpen, setWorksOpen] = useState(false)
  const body = snapshotBody({ target, mode: sampleMode, count: sampleCount, from: rangeFrom, to: rangeTo })
  const collect = useAction(async (request: NonNullable<typeof body>): Promise<CollectResult> => {
    const bgId = `creator-snapshot:${Date.now()}`
    if (user?.id) {
      upsertBackgroundTask({
        id: bgId,
        ownerId: String(user.id),
        kind: 'analysis',
        title: t('opsEx.cri.taskTitle', { target: request.target.slice(0, 18) }),
        status: 'running',
        detail: t('opsEx.cri.taskRunning'),
        route: '/plugins/commerce.insights.suite?tab=creator',
      })
    }
    try {
      const r = assertOk(await api.post<SnapshotResp>('/api/creator/insights/snapshot', request, undefined, SNAPSHOT_TIMEOUT_MS))
      if (!Array.isArray(r?.posts)) throw new Error(t('cri.invalid_sample'))
      updateBackgroundTask(bgId, {
        status: 'done',
        detail: t('opsEx.cri.taskDone', { n: r.posts.length }),
      })
      return {
        target: request.target,
        snapshotId: typeof r.snapshot_id === 'string' ? r.snapshot_id.trim() : '',
        identity: r.identity,
        profile: r.profile,
        // 不在客户端二次截断或筛选，否则与后端读取的快照不是同一个样本。
        posts: r.posts.map(toRow),
        warning: r.error || null,
      }
    } catch (e) {
      updateBackgroundTask(bgId, {
        status: 'error',
        detail: e instanceof Error ? e.message : t('opsEx.cri.taskFail'),
      })
      throw e
    }
  })

  const data = collect.result
  const analyzed = Boolean(data?.snapshotId && data.snapshotId === analyzedId)
  const pf = data?.profile
  const follower = optNum(pf?.follower_count)
  const hasData = Boolean(data)

  const kpis = useMemo(() => (data ? computeKpis(data.posts, follower) : null), [data, follower])

  // 每个指标一条序列: 所有指标图表一次性全部展示, 不再下拉切换。
  const trendSeries = useMemo(() => {
    const map = {} as Record<MetricKey, TrendPoint[]>
    if (!data) return map
    const sorted = [...data.posts]
      .filter((p) => p.time !== null)
      .sort((a, b) => (a.time ?? 0) - (b.time ?? 0))
    for (const m of METRICS) {
      map[m] = sorted.map((p) => ({ t: fmtTime(p.time), value: p[m] }))
    }
    return map
  }, [data])

  const rows = useMemo(
    () => (data ? [...data.posts].sort((a, b) => (b.time ?? 0) - (a.time ?? 0)) : []),
    [data],
  )

  const canStart = Boolean(body) && !wrongAccount && !loading
  const clearSample = () => {
    collect.clear()
    setAnalyzedId('')
    setWorksOpen(false)
  }
  const change = <T,>(set: (value: T) => void) => (value: T) => {
    clearSample()
    set(value)
  }
  const start = () => {
    if (!body || collect.busy || !canStart) return
    clearSample()
    void collect.run(body).then((r) => { if (r) setStep('metrics') })
  }

  // 统一流程向导步骤（对齐其他工具页的 StepWizard 结构）。
  const wizardSteps = useMemo<WizardStepDef<InsightStep>[]>(
    () => [
      {
        id: 'input',
        title: t('cri.step.input.title'),
        desc: t('cri.step.input.desc'),
        done: hasData,
        badge: hasData ? t('cri.badge.sampled', { n: data?.posts.length ?? 0 }) : t('cri.badge.pending'),
      },
      {
        id: 'metrics',
        title: t('cri.step.metrics.title'),
        desc: t('cri.step.metrics.desc'),
        done: hasData,
        badge: hasData ? t('cri.badge.ready') : t('cri.badge.pending'),
        lockReason: t('cri.step.input.lock'),
      },
      {
        id: 'ai',
        title: t('cri.step.ai.title'),
        desc: t('cri.step.ai.desc'),
        done: analyzed,
        badge: analyzed ? t('cri.badge.ready') : t('cri.badge.pending'),
        lockReason: t('cri.step.input.lock'),
      },
    ],
    [hasData, data?.posts.length, analyzed, lang],
  )

  const columns: TableColumn<PostRow>[] = [
    { key: 'time', label: t('cri.time'), shrink: true, render: (p) => fmtDate(p.time) },
    {
      key: 'desc',
      label: t('cri.desc'),
      render: (p) => (
        <span title={p.desc} style={{ display: 'inline-block', maxWidth: '42ch', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', verticalAlign: 'bottom' }}>
          {p.desc || <span className="muted">{t('cri.no_desc')}</span>}
        </span>
      ),
    },
    {
      key: 'kind',
      label: t('cri.kind'),
      shrink: true,
      render: (p) => <Badge tone={p.kind === 'image_text' ? 'info' : 'neutral'}>{p.kind === 'image_text' ? t('cri.images') : t('cri.video')}</Badge>,
    },
    { key: 'digg', label: t('cri.metric.digg'), num: true, shrink: true, render: (p) => fmtNum(p.digg) },
    { key: 'comment', label: t('cri.metric.comment'), num: true, shrink: true, render: (p) => fmtNum(p.comment) },
    { key: 'share', label: t('cri.metric.share'), num: true, shrink: true, render: (p) => fmtNum(p.share) },
    { key: 'collect', label: t('cri.metric.collect'), num: true, shrink: true, render: (p) => fmtNum(p.collect) },
    { key: 'play', label: t('cri.play'), num: true, shrink: true, render: (p) => (p.play === null ? '—' : fmtNum(p.play)) },
    {
      key: 'ratio',
      label: t('cri.ratio'),
      num: true,
      shrink: true,
      render: (p) => {
        if (!kpis || kpis.avgInteract <= 0) return '—'
        const x = p.interact / kpis.avgInteract
        return <span style={{ color: x >= 3 ? 'var(--ok)' : x < 0.5 ? 'var(--fg3)' : undefined }}>{x.toFixed(2)}x</span>
      },
    },
  ]

  const nickname = pf?.nickname || data?.identity?.nickname || data?.target || ''

  return (
    <div className="wiz-shell">
      {/* 紧凑顶部标题条，减少首屏头部占比 */}
      <div
        className="card"
        style={{
          padding: '10px 14px',
          display: 'flex',
          flexDirection: 'row',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '4px 12px',
        }}
      >
        <h2 style={{ margin: 0, fontSize: 16, fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <span>🔍 {t('cri.page.title')}</span>
          <HelpTipPopover size="sm" title={t('opsEx.cri.helpTitle')} content={t('cri.page.subtitle')} />
        </h2>
      </div>

      {/* 3 步顺序向导导航条（紧凑模式，对齐其他工具页） */}
      <StepWizardBar
        compact
        title={t('cri.wizard.title')}
        flowKey="creator-insights-v1"
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
      />

      {/* ==================== 第 1 步: 输入目标并采集作品样本 ==================== */}
      {step === 'input' && (
        <div className="wiz-panel-stage">
          <Card
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('cri.step.input.title')}</span>
                <HelpTipPopover
                  size="sm"
                  title={t('opsEx.cri.sampleHelpTitle')}
                  items={[
                    t('cri.step.input.desc'),
                    t('cri.persist_hint'),
                    sampleMode === 'count' ? t('cri.sample.count_hint') : t('cri.sample.range_hint'),
                  ]}
                />
              </span>
            }
          >
            <div className="row" style={{ gap: 10, alignItems: 'flex-start' }}>
              <div style={{ flex: '1 1 300px', minWidth: 220 }}>
                <Field label={t('cri.target')}>
                  <Input
                    value={target}
                    onChange={change(setTarget)}
                    placeholder={t('cri.target_hint')}
                    disabled={collect.busy}
                  />
                </Field>
              </div>
              <div style={{ width: 150 }}>
                <Field label={t('cri.sample.mode')}>
                  <Select<SampleMode> value={sampleMode} onChange={change(setSampleMode)} options={modes} disabled={collect.busy} />
                </Field>
              </div>
              {sampleMode === 'count' ? (
                <div style={{ width: 170 }}>
                  <Field label={t('cri.sample.count')}>
                    <Input type="number" value={sampleCount} onChange={change(setSampleCount)} disabled={collect.busy} />
                  </Field>
                </div>
              ) : (
                <>
                  <div style={{ width: 160 }}>
                    <Field label={t('cri.sample.range_from')}>
                      <Input type="month" value={rangeFrom} onChange={change(setRangeFrom)} disabled={collect.busy} />
                    </Field>
                  </div>
                  <div style={{ width: 170 }}>
                    <Field label={t('cri.sample.range_to')}>
                      <Input type="month" value={rangeTo} onChange={change(setRangeTo)} disabled={collect.busy} />
                    </Field>
                  </div>
                </>
              )}
              <div className="field" style={{ flex: '0 0 auto' }}>
                <span className="field-lb" aria-hidden="true">&nbsp;</span>
                <Button kind="primary" busy={collect.busy} disabled={!canStart} onClick={start}>
                  {t('cri.collect')}
                </Button>
              </div>
            </div>
            {wrongAccount && <p role="alert">{t('cri.wrong_account')}</p>}
            {target.trim() && !body && <p role="alert">{t('cri.invalid_input')}</p>}
            {collect.busy && <div role="status" className="muted hint">{t('cri.stage.collecting')}</div>}
            {collect.error ? (
              <div style={{ marginTop: 10 }}>
                <ErrorBox error={collect.error} onRetry={start} onClose={collect.clear} />
              </div>
            ) : null}
            {collect.busy ? <div style={{ marginTop: 10 }}><Loading /></div> : null}
            {data && <div className="muted hint">{t('cri.sample.current', { name: nickname, n: data.posts.length })}</div>}
          </Card>

          {!loading && activeAccount && <CreatorReportHistory />}
        </div>
      )}

      {/* ==================== 第 2 步: 查看博主资料与核心指标 ==================== */}
      {step === 'metrics' && data && kpis ? (
        <Stack>
          <Card title={t('cri.profile')} subtitle={data.snapshotId ? t('cri.snapshot', { id: data.snapshotId }) : t('cri.no_snapshot')}>
            <div style={{ display: 'flex', gap: 16, alignItems: 'center', flexWrap: 'wrap' }}>
              {pf?.avatar ? (
                <img
                  src={pf.avatar}
                  alt=""
                  referrerPolicy="no-referrer"
                  style={{ width: 64, height: 64, borderRadius: '50%', objectFit: 'cover', border: '1px solid var(--line)' }}
                />
              ) : null}
              <div style={{ minWidth: 0, flex: '1 1 240px' }}>
                <div style={{ fontSize: 18, fontWeight: 700 }}>{nickname || t('cri.unknown')}</div>
                <div className="muted hint" style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                  {pf?.display_id ? <span>{t('cri.handle')}: {pf.display_id}</span> : null}
                  {pf?.ip_location ? <span>{pf.ip_location}</span> : null}
                  {data.identity?.sec_uid ? (
                    <span className="mono" title={data.identity.sec_uid}>
                      sec_uid: {data.identity.sec_uid.slice(0, 16)}…
                    </span>
                  ) : null}
                </div>
                {pf?.signature ? <div className="hint" style={{ marginTop: 4, whiteSpace: 'pre-wrap' }}>{pf.signature}</div> : null}
              </div>
              {user?.id && data.posts.length > 0 && (
                <Button
                  size="sm"
                  kind="primary"
                  onClick={() => {
                    const topPost = [...data.posts].sort((a, b) => b.interact - a.interact)[0]
                    const topDesc = String(topPost?.desc || '').trim()
                    const extractedTags = Array.from(topDesc.matchAll(/#([^\s#]{1,24})/g)).map((m) => m[1])
                    sendPublishHandoff({
                      ownerId: String(user.id),
                      platform: 'douyin',
                      sourceLabel: t('opsEx.cri.sourceLabel', { name: nickname || data.target }),
                      title: t('opsEx.cri.viralTitle', { name: nickname || t('opsEx.cri.highEngCreator'), topic: topDesc.replace(/#[^\s#]+/g, '').trim().slice(0, 36) }),
                      desc: topDesc
                        ? t('opsEx.cri.viralBody', { desc: topDesc })
                        : t('opsEx.cri.viralBodyFallback', { name: nickname || data.target }),
                      tags: extractedTags.slice(0, 8),
                    })
                    navigate('/content?tab=publish')
                  }}
                >
                  {t('opsEx.cri.bringToPublish')}
                </Button>
              )}
            </div>
            <div style={{ marginTop: 12 }}>
              <StatRow>
                <StatTile label={t('cri.followers')} value={fmtNum(pf?.follower_count)} />
                <StatTile label={t('cri.likes')} value={fmtNum(pf?.total_favorited)} />
                <StatTile label={t('cri.posts')} value={fmtNum(pf?.aweme_count)} />
                <StatTile label={t('cri.following')} value={fmtNum(pf?.following_count)} />
              </StatRow>
            </div>
          </Card>

          {data.warning ? (
            <div className="hint" style={{ color: 'var(--warn)' }}>
              {t('cri.partial', { n: data.posts.length, msg: data.warning })}
            </div>
          ) : null}

          <Card title={t('cri.metrics')} subtitle={t('cri.badge.sampled', { n: kpis.sample })}>
            <StatRow>
              <StatTile label={t('cri.avg_likes')} value={fmtNum(Math.round(kpis.avgDigg))} hint={t('cri.median', { n: fmtNum(Math.round(kpis.medianDigg)) })} />
              <StatTile label={t('cri.avg_comments')} value={fmtNum(Math.round(kpis.avgComment))} />
              <StatTile label={t('cri.avg_shares')} value={fmtNum(Math.round(kpis.avgShare))} />
              <StatTile label={t('cri.avg_saves')} value={fmtNum(Math.round(kpis.avgCollect))} />
              <StatTile label={t('cri.engagement')} value={fmtPct(kpis.engagement)} hint={t('cri.engagement_hint')} />
              <StatTile label={t('cri.weekly')} value={kpis.perWeek === null ? '—' : kpis.perWeek.toFixed(1)} />
              <StatTile label={t('cri.image_ratio')} value={fmtPct(kpis.imageRatio)} />
              <StatTile label={t('cri.hit_rate')} value={fmtPct(kpis.hitRate)} hint={t('cri.hit_hint')} />
            </StatRow>
          </Card>

          {METRICS.map((m) => (
            <Card
              key={m}
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span>{t('cri.trend', { metric: t(`cri.metric.${m}`) })}</span>
                  <HelpTipPopover size="sm" title={t('opsEx.cri.trendHelpTitle')} content={t('cri.trend_hint')} />
                </span>
              }
            >
              <TrendChart points={trendSeries[m] ?? []} height={220} emptyLabel={t('cri.trend_empty')} />
            </Card>
          ))}

          <Card
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('cri.works.title')}</span>
                <Badge tone="neutral">{rows.length}</Badge>
                <HelpTipPopover size="sm" title={t('opsEx.cri.worksHelpTitle')} content={t('cri.works.subtitle', { n: rows.length })} />
              </span>
            }
            actions={
              <Button size="sm" kind="ghost" onClick={() => setWorksOpen((v) => !v)}>
                {worksOpen ? t('cri.works.collapse') : t('cri.works.expand')}
              </Button>
            }
          >
            {worksOpen ? (
              <Table columns={columns} rows={rows} rowKey={(p) => p.id} empty={<Empty label={t('cri.empty_posts')} />} />
            ) : (
              <div className="muted hint">{t('cri.works.collapsed_hint', { n: rows.length })}</div>
            )}
          </Card>
        </Stack>
      ) : null}

      {/* 切步骤不丢报告；更换条件或采集新样本时卸载旧实例，迟到的响应只属于旧实例。 */}
      {data && (
        <div hidden={step !== 'ai'}>
          <p className="muted hint">{t('cri.sample.current', { name: nickname, n: data.posts.length })}</p>
          {data.snapshotId ? (
            <CreatorAiDiagnostics
              key={data.snapshotId}
              snapshotId={data.snapshotId}
              hasPosts={data.posts.length > 0}
              onAnalyzed={setAnalyzedId}
            />
          ) : <Empty label={t('cri.no_snapshot')} />}
        </div>
      )}

      {step !== 'input' && !data ? <Empty label={t('cri.empty.metrics')} /> : null}

      {/* 底部上一步 / 下一步（对齐其他工具页） */}
      <StepWizardFooter
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
        flowKey="creator-insights-v1"
        pendingHint={step === 'input' ? t('cri.footer.pending_input') : t('cri.step.input.lock')}
        readyHint={t('cri.footer.ready')}
      />

      {/* 全链路商业 ROI 归因漏斗与反幻觉基线（常驻保活，严格按 activePlatform 隔离） */}
      <AttributionFunnelCard platform={activePlatform} />

      {/* 近期发布作品 D+1 / D+3 / D+7 复盘里程碑与非破坏性本地档案笔记（常驻保活） */}
      <EpisodeReviewPanel platform={activePlatform} />
    </div>
  )
}
