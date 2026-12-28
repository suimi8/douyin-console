import { useMemo, useState } from 'react'
import { api, assertOk, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import { toast } from './Toast'
import { Badge, Button, Card, ErrorBox, Stack, fmtNum } from './ui'
import type { Tone } from './ui'
import { HelpTipPopover } from './HelpTip'
import { getLocaleTag, t, useLang } from '../i18n'

export interface AttributionFunnelData {
  views?: number
  likes?: number
  comments?: number
  collects?: number
  shares?: number
  engagements?: number
  comment_leads?: number
  dm_inbound?: number
  driver_leads?: number
  outbound_calls?: number
  paid_orders?: number
  refund_orders?: number
  net_revenue_cents?: number
  engagement_rate?: number | null
  lead_rate?: number | null
  close_rate?: number | null
}

export interface AttributionRates {
  engagement_rate?: number | null
  comment_lead_rate?: number | null
  dm_rate?: number | null
  outbound_rate?: number | null
  paid_order_rate?: number | null
  refund_rate?: number | null
}

export interface CohortComparisonData {
  available?: boolean
  platform?: string
  reason?: string
  age_hours?: number
  age_label?: string
  current_views?: number
  previous_views?: number
  views_delta?: number
  views_delta_pct?: number | null
  current_engagements?: number
  previous_engagements?: number
  engagements_delta?: number
  engagements_delta_pct?: number | null
}

interface AttributionFunnelResp {
  ok?: boolean
  platform?: string
  publication_count?: number
  sample_count?: number
  funnel?: AttributionFunnelData
  conversion_rates?: AttributionRates
  baseline_status?: string
  curve_ready?: boolean
  views_growth_delta?: number | null
  views_growth_pct?: number | null
  cohort_comparison?: CohortComparisonData | null
}

interface SyncLegacyResp {
  ok?: boolean
  episodes_created?: number
  publications_synced?: number
  events_synced?: number
}

function safeNum(v: unknown): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : 0
}

function fmtPct(v: number | null | undefined): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  return `${(v * 100).toFixed(Math.abs(v) < 0.01 ? 2 : 1)}%`
}

function fmtSignedDelta(v: number | null | undefined, pct?: number | null): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  const sign = v > 0 ? '+' : ''
  const pctStr = typeof pct === 'number' && Number.isFinite(pct) ? ` (${pct > 0 ? '+' : ''}${(pct * 100).toFixed(1)}%)` : ''
  return `${sign}${fmtNum(v)}${pctStr}`
}

function fmtYuan(cents: number): string {
  const yuan = cents / 100
  return `¥${yuan.toLocaleString(getLocaleTag(), { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

function baselineMeta(status?: string, curveReady?: boolean): {
  label: string
  tone: Tone
  hint: string
} {
  const s = String(status || '').trim().toLowerCase()
  if (s === 'ready' || curveReady) {
    return {
      label: t('maitian.funnel.base.ready_label'),
      tone: 'ok',
      hint: t('maitian.funnel.base.ready_hint'),
    }
  }
  if (s === 'first_snapshot_only') {
    return {
      label: t('maitian.funnel.base.first_label'),
      tone: 'warn',
      hint: t('maitian.funnel.base.first_hint'),
    }
  }
  if (s === 'insufficient_curve_points') {
    return {
      label: t('maitian.funnel.base.insuff_label'),
      tone: 'warn',
      hint: t('maitian.funnel.base.insuff_hint'),
    }
  }
  return {
    label: t('maitian.funnel.base.none_label'),
    tone: 'neutral',
    hint: t('maitian.funnel.base.none_hint'),
  }
}

export default function AttributionFunnelCard(props: { platform: string }) {
  const [lang] = useLang()
  const { user } = useAuth()
  const isLoggedIn = Boolean(user)
  const platKey = String(props.platform || 'all').trim().toLowerCase() || 'all'
  const isAll = platKey === 'all'

  const [syncing, setSyncing] = useState(false)
  const [syncErr, setSyncErr] = useState<unknown>(null)

  const funnelQ = useQuery(
    () => api.get<AttributionFunnelResp>('/api/attribution/funnel', { platform: platKey }),
    [user?.id, platKey],
    { intervalMs: 60000, enabled: isLoggedIn },
  )

  const data = funnelQ.data
  const f = data?.funnel ?? {}
  const rates = data?.conversion_rates ?? {}

  const stages = useMemo(() => {
    const views = safeNum(f.views)
    const engagements = safeNum(f.engagements)
    const commentLeads = safeNum(f.comment_leads)
    const dmInbound = safeNum(f.dm_inbound)
    const driverLeads = safeNum(f.driver_leads)
    const totalLeads = commentLeads + dmInbound + driverLeads
    const outboundCalls = safeNum(f.outbound_calls)
    const paidOrders = safeNum(f.paid_orders)
    const refundOrders = safeNum(f.refund_orders)
    const netRevenueCents = safeNum(f.net_revenue_cents)

    const engRate = f.engagement_rate ?? rates.engagement_rate ?? (views > 0 ? engagements / views : null)
    const leadRate = f.lead_rate ?? (views > 0 ? totalLeads / views : rates.comment_lead_rate ?? null)
    const outRate = rates.outbound_rate ?? (totalLeads > 0 ? outboundCalls / totalLeads : null)
    const closeRate = f.close_rate ?? rates.paid_order_rate ?? (totalLeads > 0 ? paidOrders / totalLeads : null)

    return [
      { key: 'views', icon: '👁️', label: t('maitian.funnel.stage.views'), value: fmtNum(views), sub: t('maitian.funnel.stage.views_sub', { n: safeNum(data?.publication_count) }), rate: '' },
      { key: 'engagements', icon: '❤️', label: t('maitian.funnel.stage.engagements'), value: fmtNum(engagements), sub: t('maitian.funnel.stage.engagements_sub', { rate: fmtPct(engRate) }), rate: fmtPct(engRate) },
      { key: 'leads', icon: '💬', label: t('maitian.funnel.stage.leads'), value: fmtNum(totalLeads), sub: t('maitian.funnel.stage.leads_sub', { comments: commentLeads, dm: dmInbound, drivers: driverLeads }), rate: t('maitian.funnel.stage.leads_rate', { rate: fmtPct(leadRate) }) },
      { key: 'outbound', icon: '📞', label: t('maitian.funnel.stage.outbound'), value: fmtNum(outboundCalls), sub: t('maitian.funnel.stage.outbound_sub', { rate: fmtPct(outRate) }), rate: fmtPct(outRate) },
      { key: 'revenue', icon: '💰', label: t('maitian.funnel.stage.revenue'), value: fmtYuan(netRevenueCents), sub: t('maitian.funnel.stage.revenue_sub', { paid: paidOrders, refund: refundOrders }), rate: t('maitian.funnel.stage.revenue_rate', { rate: fmtPct(closeRate) }) },
    ]
  }, [f, rates, data?.publication_count, lang])

  const cohort = useMemo(() => {
    const c = data?.cohort_comparison
    if (!c || !c.available) return null
    if (!isAll && c.platform && c.platform.toLowerCase() !== platKey) return null
    return c
  }, [data?.cohort_comparison, isAll, platKey])

  const baseInfo = baselineMeta(data?.baseline_status, data?.curve_ready)

  const handleSyncLegacy = async () => {
    setSyncing(true)
    setSyncErr(null)
    try {
      const r = assertOk(await api.post<SyncLegacyResp>('/api/attribution/sync-legacy'), t('maitian.funnel.op.sync_legacy'))
      toast.success(
        t('maitian.funnel.toast.synced', {
          episodes: safeNum(r.episodes_created),
          pubs: safeNum(r.publications_synced),
          events: safeNum(r.events_synced),
        }),
      )
      funnelQ.reload()
    } catch (e) {
      setSyncErr(e)
    } finally {
      setSyncing(false)
    }
  }

  return (
    <Card
      title={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          <span>{t('maitian.funnel.title')}</span>
          <Badge tone="info">{isAll ? t('maitian.funnel.scope_all') : t('maitian.funnel.scope_plat')}</Badge>
          <Badge tone={baseInfo.tone}>{baseInfo.label}</Badge>
          <HelpTipPopover
            size="sm"
            title={t('maitian.funnel.help_title')}
            content={t('maitian.funnel.help_content')}
          />
        </span>
      }
      actions={
        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
          <Button size="sm" kind="default" busy={syncing} onClick={() => void handleSyncLegacy()}>
            {t('maitian.funnel.btn_sync')}
          </Button>
          <Button size="sm" kind="ghost" onClick={() => funnelQ.reload()}>
            {t('maitian.funnel.btn_refresh')}
          </Button>
        </div>
      }
    >
      <Stack gap={12}>
        {funnelQ.error && <ErrorBox error={funnelQ.error} />}
        {syncErr ? <ErrorBox error={syncErr} /> : null}

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(168px, 1fr))',
            gap: 10,
          }}
        >
          {stages.map((st, idx) => (
            <div
              key={st.key}
              style={{
                padding: '11px 12px',
                borderRadius: 10,
                border: '1px solid var(--line)',
                background: idx === stages.length - 1
                  ? 'color-mix(in srgb, var(--ok, #10b981) 8%, var(--bg2))'
                  : 'var(--bg2)',
                display: 'flex',
                flexDirection: 'column',
                gap: 4,
              }}
            >
              <div className="hstack" style={{ justifyContent: 'space-between', fontSize: 12 }}>
                <span className="muted" style={{ fontWeight: 600 }}>{st.icon} {st.label}</span>
                <span className="muted" style={{ fontSize: 11 }}>{t('growthUi.funnel.step', { n: idx + 1 })}</span>
              </div>
              <div style={{ fontSize: 20, fontWeight: 800, color: 'var(--fg)', lineHeight: 1.2 }}>{st.value}</div>
              <div className="muted" style={{ fontSize: 11.5 }}>{st.sub}</div>
            </div>
          ))}
        </div>

        <div
          style={{
            padding: '9px 12px',
            borderRadius: 9,
            border: `1px solid ${baseInfo.tone === 'warn' ? 'color-mix(in srgb, var(--warn, #f59e0b) 42%, var(--line))' : 'var(--line)'}`,
            background: baseInfo.tone === 'warn' ? 'color-mix(in srgb, var(--warn, #f59e0b) 8%, var(--bg2))' : 'var(--bg)',
            fontSize: 12,
            color: 'var(--fg2)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 8,
            flexWrap: 'wrap',
          }}
        >
          <span>🛡️ <strong>{t('maitian.funnel.baseline_prefix')}</strong>{baseInfo.hint}</span>
          {typeof data?.sample_count === 'number' && data.sample_count > 0 ? (
            <span className="muted">
              {t('maitian.funnel.sample_info', {
                n: data.sample_count,
                state: data.curve_ready ? t('maitian.funnel.curve_ready') : t('maitian.funnel.curve_pending'),
              })}
            </span>
          ) : null}
        </div>

        {cohort && (
          <div
            style={{
              padding: '10px 12px',
              borderRadius: 9,
              border: '1px solid color-mix(in srgb, var(--accent, #6366f1) 34%, var(--line))',
              background: 'color-mix(in srgb, var(--accent, #6366f1) 6%, var(--bg2))',
              display: 'flex',
              flexDirection: 'column',
              gap: 6,
              fontSize: 12,
            }}
          >
            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
              <strong>{t('maitian.funnel.cohort_title', { age: cohort.age_label || `T+${cohort.age_hours ?? 0}h` })}</strong>
              <Badge tone="info">{t('maitian.funnel.cohort_badge')}</Badge>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 8 }}>
              <div>
                <span className="muted">{t('maitian.funnel.cohort_views')}</span>
                <strong>{fmtNum(safeNum(cohort.current_views))}</strong>
                <span className="muted">{t('maitian.funnel.cohort_prev', { val: fmtNum(safeNum(cohort.previous_views)) })}</span>
                {' '}
                <Badge tone={safeNum(cohort.views_delta) >= 0 ? 'ok' : 'warn'}>
                  {fmtSignedDelta(cohort.views_delta, cohort.views_delta_pct)}
                </Badge>
              </div>
              <div>
                <span className="muted">{t('maitian.funnel.cohort_eng')}</span>
                <strong>{fmtNum(safeNum(cohort.current_engagements))}</strong>
                <span className="muted">{t('maitian.funnel.cohort_prev', { val: fmtNum(safeNum(cohort.previous_engagements)) })}</span>
                {' '}
                <Badge tone={safeNum(cohort.engagements_delta) >= 0 ? 'ok' : 'warn'}>
                  {fmtSignedDelta(cohort.engagements_delta, cohort.engagements_delta_pct)}
                </Badge>
              </div>
            </div>
          </div>
        )}
      </Stack>
    </Card>
  )
}
