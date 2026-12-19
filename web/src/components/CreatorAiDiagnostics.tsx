// 博主 AI 诊断展示组件（POST /api/creator/ai/analyze 的结构化结果）。
// 后端返回模板报告即可渲染；所有字段均做容错映射，缺字段显示对应 empty 文案。
import { useEffect, useState } from 'react'
import { api, assertOk, useAction } from '../api'
import { t } from '../i18n'
import { analysisBody, isCurrentAnalysis } from '../lib/creatorSample'
import { useWaitSeconds } from '../lib/useWaitSeconds'
import { Badge, Button, Card, Empty, ErrorBox, Stack } from './ui'

// ---------------------------------------------------------------- 类型（容错：全部可选）

interface RadarDim {
  key?: string
  name?: string
  dimension?: string
  label?: string
  score?: number
  evidence?: string
  reason?: string
}

interface CesItem {
  name?: string
  label?: string
  key?: string
  score?: number
  weight?: number
}

interface Ces {
  total?: number
  items?: CesItem[]
  breakdown?: Record<string, number>
}

interface DiagItem {
  dimension?: string
  name?: string
  label?: string
  key?: string
  score?: number
  evidence?: string
  reason?: string
}

interface RepWork {
  aweme_id?: string
  title?: string
  desc?: string
  stats?: string
}

interface TopicItem {
  topic?: string
  name?: string
  keywords?: string[]
  count?: number
  share?: number
  performance?: string
}

interface ScheduleItem {
  window?: string
  slot?: string
  weekday?: string
  reason?: string
}

interface Forecast {
  summary?: string
  engagement?: { low?: number; high?: number; expected?: number }
  views?: { low?: number; high?: number; expected?: number }
  disclaimer?: string
}

interface Audience {
  active_hours?: string[]
  top_interact_share?: number
}

interface Diag {
  strengths?: DiagItem[]
  weaknesses?: DiagItem[]
  works?: RepWork[]
  dimension_evidence?: Record<string, { posts?: RepWork[] }>
  audience?: Audience
}

interface ReportOverview {
  nickname?: string
  followers?: number
  post_count?: number
  overall_score?: number
  ces_score?: number
  summary?: string
  summary_source?: string
}

interface ReportCesPart {
  weight?: number
  count?: number
  share_pct?: number
  weighted?: number
}

interface ReportForecastRange {
  predicted?: number
  lower?: number
  upper?: number
  trend?: string
  slope?: number
  moving_avg_3?: number
}

interface ReportForecast {
  ok?: boolean
  reason?: string
  sample_count?: number
  metric?: string
  engagement?: ReportForecastRange
  views?: ReportForecastRange
  method?: string
  confidence?: string
  disclaimer?: string
}

interface AiReport {
  generated_at?: number
  window_days?: number
  overview?: ReportOverview
  radar?: { dimensions?: RadarDim[]; overall?: number; has_data?: boolean } | RadarDim[]
  ces?: { score?: number; total_interactions?: number; weighted_total?: number; parts?: Record<string, ReportCesPart>; post_count?: number } & Ces
  diagnosis?: Diag
  topics?: { clusters?: Array<{ topic?: string; post_count?: number }>; has_data?: boolean } | TopicItem[]
  schedule?: { note?: string; recommended_windows?: string[]; best_window?: Record<string, unknown> | null; has_data?: boolean } | ScheduleItem[]
  forecast?: ReportForecast & Forecast
  disclaimer?: string
}

interface AiDiagResp {
  ok?: boolean
  mode: 'llm' | 'template' | 'fallback'
  analysis_id?: string
  snapshot_id?: string
  report: AiReport
  fallback_reason?: string
  message?: string
  model?: string | null
  elapsed_ms?: number | null
}

function mapRange(r?: { low?: number; high?: number; expected?: number; lower?: number; upper?: number; predicted?: number }) {
  return r ? { low: num(r.low ?? r.lower), high: num(r.high ?? r.upper), expected: num(r.expected ?? r.predicted) } : undefined
}

// ---------------------------------------------------------------- 常量与工具

const DIAG_TIMEOUT_MS = 120000
const RADAR_SIZE = 240
const RADAR_R = 96

const DIM_FALLBACK = ['content', 'engagement', 'growth', 'consistency', 'originality', 'monetization'] as const

function num(v: unknown): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : 0
}

function clampScore(v: unknown): number {
  const n = num(v)
  return Math.max(0, Math.min(100, n))
}

function radarPoints(dims: RadarDim[]): { name: string; score: number; evidence: string }[] {
  return dims.map((d, i) => ({
    name: String(d.name ?? d.dimension ?? d.label ?? d.key ?? t(`crai.dim.${DIM_FALLBACK[i % DIM_FALLBACK.length]}`)),
    score: clampScore(d.score),
    evidence: String(d.evidence ?? d.reason ?? '').trim(),
  }))
}

// ---------------------------------------------------------------- SVG 雷达

function RadarSvg({ dims }: { dims: ReturnType<typeof radarPoints> }) {
  const n = dims.length || 1
  const angle = (i: number) => (Math.PI * 2 * i) / n - Math.PI / 2
  const pt = (i: number, r: number) => [
    RADAR_SIZE / 2 + Math.cos(angle(i)) * r,
    RADAR_SIZE / 2 + Math.sin(angle(i)) * r,
  ]
  const rings = [0.25, 0.5, 0.75, 1]
  const poly = dims
    .map((d, i) => pt(i, (d.score / 100) * RADAR_R).join(','))
    .join(' ')
  return (
    <svg width={RADAR_SIZE} height={RADAR_SIZE} viewBox={`0 0 ${RADAR_SIZE} ${RADAR_SIZE}`} role="img">
      {rings.map((r) => (
        <polygon
          key={r}
          points={dims.map((_, i) => pt(i, r * RADAR_R).join(',')).join(' ')}
          fill="none"
          stroke="var(--border)"
          strokeWidth={1}
        />
      ))}
      {dims.map((d, i) => {
        const [x, y] = pt(i, RADAR_R)
        return <line key={d.name + i} x1={RADAR_SIZE / 2} y1={RADAR_SIZE / 2} x2={x} y2={y} stroke="var(--border)" strokeWidth={1} />
      })}
      <polygon points={poly} fill="var(--accent-soft, rgba(80,140,255,0.25))" stroke="var(--accent, #4a7dff)" strokeWidth={1.5} />
      {dims.map((d, i) => {
        const [x, y] = pt(i, RADAR_R + 14)
        return (
          <text key={d.name + i} x={x} y={y} fontSize={10} textAnchor="middle" dominantBaseline="middle" fill="var(--fg2)">
            {d.name} {d.score}
          </text>
        )
      })}
    </svg>
  )
}

// ---------------------------------------------------------------- 主组件

export default function CreatorAiDiagnostics({ snapshotId, hasPosts, onAnalyzed }: {
  snapshotId: string
  hasPosts: boolean
  onAnalyzed: (snapshotId: string) => void
}) {
  const [useLlm, setUseLlm] = useState(false)
  const run = useAction(async (requestModel: boolean) => {
    const result = assertOk(await api.post<AiDiagResp>(
      '/api/creator/ai/analyze', analysisBody(snapshotId, requestModel), undefined, DIAG_TIMEOUT_MS,
    ))
    if (!isCurrentAnalysis(result, snapshotId)) {
      throw new Error(t('crai.invalid_report'))
    }
    return result
  })
  const waited = useWaitSeconds(run.busy)
  const res = run.result
  const rep = res?.report
  // 仅当前仍挂载的样本可以更新向导；不在异步请求回调中写父组件状态。
  useEffect(() => {
    onAnalyzed(res ? snapshotId : '')
  }, [onAnalyzed, res, snapshotId])

  // AI 可用性预检：发起分析前明确告知用户，而不是点击后静默降级为模板报告。
  const [aiReady, setAiReady] = useState<boolean | null>(null)
  useEffect(() => {
    if (!hasPosts) return
    let alive = true
    api.get<{ llm_available?: boolean }>('/api/creator/ai/status')
      .then((d) => { if (alive) setAiReady(d.llm_available ?? null) })
      .catch(() => { if (alive) setAiReady(null) })
    return () => { alive = false }
  }, [hasPosts])

  const radar = rep?.radar
  const dims = radarPoints(Array.isArray(radar) ? radar : radar?.dimensions ?? [])
  const ces = rep?.ces
  const cesTotal = num(ces?.score ?? ces?.total)
  const cesItems: CesItem[] = ces?.items ??
    Object.entries(ces?.parts ?? {}).map(([k, v]) => ({ name: k, score: num(v?.count) }))

  const diag = rep?.diagnosis
  const works = diag?.works ?? [...new Map(
    Object.values(diag?.dimension_evidence ?? {}).flatMap((d) => d.posts ?? [])
      .map((work) => [work.aweme_id || work.title, work]),
  ).values()]
  const overviewText = rep?.overview?.summary
  const topics = rep?.topics
  const topicsList: TopicItem[] = Array.isArray(topics) ? topics
    : (topics?.clusters ?? []).map((c) => ({ topic: c.topic, count: num(c.post_count) }))
  const schedule = rep?.schedule
  const scheduleList: ScheduleItem[] = Array.isArray(schedule) ? schedule
    : (schedule?.recommended_windows ?? []).map((window) => ({ window }))

  const fcRaw = rep?.forecast
  const forecastView: Forecast | undefined = fcRaw
    ? {
        summary: fcRaw.ok
          ? t('crai.forecast.range', {
              e: num(fcRaw.engagement?.predicted).toFixed(0), lo: num(fcRaw.engagement?.lower).toFixed(0),
              hi: num(fcRaw.engagement?.upper).toFixed(0), trend: fcRaw.engagement?.trend ?? '—',
              v: num(fcRaw.views?.predicted).toFixed(0), min: num(fcRaw.views?.lower).toFixed(0), max: num(fcRaw.views?.upper).toFixed(0),
            })
          : fcRaw.reason ?? fcRaw.summary,
        engagement: mapRange(fcRaw.engagement),
        views: mapRange(fcRaw.views),
        disclaimer: fcRaw.disclaimer,
      }
    : undefined

  const start = () => {
    if (run.busy || !snapshotId || !hasPosts) return
    run.clear()
    void run.run(useLlm)
  }

  return (
    <Card title={t('crai.title')} subtitle={t('crai.subtitle')}>
      <p className="muted hint">{t('cri.snapshot', { id: snapshotId })}</p>
      <label>
        <input type="checkbox" checked={useLlm} disabled={run.busy || !hasPosts}
          onChange={(event) => setUseLlm(event.target.checked)} /> {t('crai.opt_in')}
      </label>
      <p className="muted hint">{t('crai.privacy')}</p>
      {aiReady === false && <p className="hint" style={{ color: 'var(--warn)' }}>{t('crai.no_model_warn')}</p>}
      <Button kind="primary" size="sm" busy={run.busy} disabled={!snapshotId || !hasPosts} onClick={start}
        title={hasPosts ? undefined : t('crai.disabled_hint')}>
        {run.busy ? t('crai.running', { n: waited }) : useLlm ? t('crai.btn.llm') : t('crai.btn.run')}
      </Button>
      {run.error && <ErrorBox error={run.error} onClose={run.clear} />}
      {res?.mode === 'fallback' && (
        <p role="status" className="hint" style={{ color: 'var(--warn)' }}>
          {t('crai.degraded')} {res.fallback_reason || res.message}
        </p>
      )}

      {res ? (
        <Stack>
          <div className="muted hint" style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <Badge tone={res.mode === 'fallback' ? 'warn' : 'info'}>{t(`crai.mode.${res.mode}`)}</Badge>
            {res.analysis_id && <span>{t('crai.analysis', { id: res.analysis_id })}</span>}
            {res.model ? <span>· {res.model}</span> : null}
            {typeof res.elapsed_ms === 'number' ? <span>· {t('crai.meta.elapsed', { n: res.elapsed_ms })}</span> : null}
          </div>

          {overviewText ? (
            <Card title={t('crai.overview.title')}>
              <div style={{ whiteSpace: 'pre-wrap' }}>{overviewText}</div>
            </Card>
          ) : null}

          <Card title={t('crai.radar.title')} subtitle={t('crai.radar.hint')}>
            {dims.length >= 3 ? (
              <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'center' }}>
                <RadarSvg dims={dims} />
                <div style={{ flex: '1 1 220px', minWidth: 200 }}>
                  {dims.map((d) => (
                    <div key={d.name} style={{ marginBottom: 6 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                        <span>{d.name}</span>
                        <span className="mono">{t('crai.radar.score', { n: d.score })}</span>
                      </div>
                      {d.evidence ? <div className="muted hint">{t('crai.evidence')}: {d.evidence}</div> : null}
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <Empty label={t('crai.radar.empty')} />
            )}
          </Card>

          <Card title={t('crai.ces.title')}>
            {ces || cesItems?.length ? (
              <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'center' }}>
                <div style={{ fontSize: 24, fontWeight: 700 }}>
                  {t('crai.ces.total')}: <span className="mono">{cesTotal.toFixed(1)}</span>
                </div>
                <div style={{ flex: '1 1 240px' }}>
                  {(cesItems ?? []).map((it, i) => (
                    <div key={String(it.name ?? it.key ?? i)} style={{ display: 'flex', justifyContent: 'space-between' }}>
                      <span>{String(it.name ?? it.label ?? it.key ?? '')}</span>
                      <span className="mono">{num(it.score).toLocaleString()}</span>
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <Empty label={t('crai.ces.empty')} />
            )}
          </Card>

          <Card title={t('crai.diag.title')}>
            {diag?.strengths?.length || diag?.weaknesses?.length || works.length ? (
              <div style={{ display: 'grid', gap: 12, gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))' }}>
                <div>
                  <div style={{ fontWeight: 700, marginBottom: 6, color: 'var(--ok)' }}>✅ {t('crai.diag.strengths')}</div>
                  {(diag?.strengths ?? []).map((s, i) => (
                    <div key={i} className="hint">
                      · {String(s.label ?? s.dimension ?? s.name ?? s.key ?? '')} {typeof s.score === 'number' ? `(${s.score})` : ''}
                      {s.evidence ?? s.reason ? <div className="muted">{String(s.evidence ?? s.reason)}</div> : null}
                    </div>
                  ))}
                </div>
                <div>
                  <div style={{ fontWeight: 700, marginBottom: 6, color: 'var(--warn)' }}>⚠️ {t('crai.diag.weaknesses')}</div>
                  {(diag?.weaknesses ?? []).map((s, i) => (
                    <div key={i} className="hint">
                      · {String(s.label ?? s.dimension ?? s.name ?? s.key ?? '')} {typeof s.score === 'number' ? `(${s.score})` : ''}
                      {s.evidence ?? s.reason ? <div className="muted">{String(s.evidence ?? s.reason)}</div> : null}
                    </div>
                  ))}
                </div>
                <div>
                  <div style={{ fontWeight: 700, marginBottom: 6 }}>{t('crai.diag.works')}</div>
                  {works.length ? (
                    works.map((w, i) => (
                      <div key={w.aweme_id || i} className="hint">
                        · {String(w.title ?? w.desc ?? w.aweme_id ?? '')}
                        {w.stats ? <div className="muted">{w.stats}</div> : null}
                      </div>
                    ))
                  ) : (
                    <span className="muted hint">{t('crai.diag.works_empty')}</span>
                  )}
                </div>
              </div>
            ) : (
              <Empty label={t('crai.diag.empty')} />
            )}
          </Card>

          <Card title={t('crai.topics.title')}>
            {topicsList.length ? (
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {topicsList.map((tp, i) => (
                  <Badge key={i} tone="info">
                    {String(tp.topic ?? tp.name ?? (tp.keywords ?? []).join('/'))}
                    {typeof tp.count === 'number' ? ` · ${t('crai.topics.count', { n: tp.count })}` : ''}
                    {typeof tp.share === 'number' ? ` · ${t('crai.topics.share', { n: `${(tp.share * 100).toFixed(1)}%` })}` : ''}
                  </Badge>
                ))}
              </div>
            ) : (
              <Empty label={t('crai.topics.empty')} />
            )}
          </Card>

          <Card title={t('crai.schedule.title')}>
            {!Array.isArray(schedule) && schedule?.note && <p className="muted hint">{schedule.note}</p>}
            {scheduleList.length ? (
              <div>
                {scheduleList.map((s, i) => (
                  <div key={i} className="hint">
                    · {String(s.window ?? s.slot ?? s.weekday ?? '')}
                    {s.reason ? <span className="muted"> — {s.reason}</span> : null}
                  </div>
                ))}
              </div>
            ) : (
              <Empty label={t('crai.schedule.empty')} />
            )}
          </Card>

          <Card title={t('crai.forecast.title')}>
            {forecastView?.summary || forecastView?.engagement || forecastView?.views ? (
              <div>
                {forecastView?.summary ? <div style={{ whiteSpace: 'pre-wrap' }}>{forecastView.summary}</div> : null}
                <div className="hint" style={{ marginTop: 8, color: 'var(--fg3)' }}>
                  {forecastView?.disclaimer ?? rep?.disclaimer ?? t('crai.disclaimer')}
                </div>
              </div>
            ) : (
              <Empty label={t('crai.forecast.empty')} />
            )}
          </Card>
        </Stack>
      ) : !run.busy && !run.error ? (
        hasPosts ? <div className="muted hint">{t('crai.empty')}</div> : <div className="muted hint">{t('crai.no_posts')}</div>
      ) : null}
    </Card>
  )
}
