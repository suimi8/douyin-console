import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import type { ReactNode } from 'react'
import { api, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { t , useLang } from '../i18n'
import PageSettings from '../components/settings/PageSettings'
import {
  Async,
  Badge,
  Button,
  Card,
  Empty,
  Grid,
  Input,
  Mono,
  Page,
  Select,
  Stack,
  StatRow,
  Table,
  Tabs,

  fmtNum,
} from '../components/ui'
import TrendChart from '../components/TrendChart'
import type { TrendPoint } from '../components/TrendChart'

// ?? analytics.py ????????
interface SeriesResp {
  room_id?: string
  minutes?: number
  bucket_s?: number
  points?: number
  series?: {
    ts?: number
    online?: number | null
    online_max?: number | null
    danmaku?: number
    speech?: number
    speakers?: number | null
    rate_per_min?: number
    diamond?: number
  }[]
}

interface SummaryResp {
  room_id?: string
  minutes?: number
  samples?: number
  online_now?: number | null
  online_max?: number | null
  online_min?: number | null
  online_avg?: number | null
  online_delta?: number | null
  online_delta_pct?: number | null
  danmaku_total?: number
  danmaku_rate_now?: number | null
  danmaku_rate_max?: number | null
  diamond_total?: number
  gift_events?: number
}

interface RankUser {
  user_id?: string
  nickname?: string | null
  rank?: number | null
  score?: number | null
  from?: number
  to?: number
  delta?: number
}

interface RankDiffResp {
  new?: RankUser[]
  dropped?: RankUser[]
  moved?: RankUser[]
  score_up?: RankUser[]
  counts?: { prev?: number; cur?: number; new?: number; dropped?: number; moved?: number; score_up?: number }
}


interface Gift {
  token?: string
  gift_name?: string | null
  count?: number
  diamond_total?: number
  diamond_unit?: number | null
}

interface GrowthItem {
  aweme_id?: string
  digg?: number
  collect?: number
  share?: number
  comment?: number
}

type MetricKey = 'online' | 'rate_per_min' | 'danmaku' | 'diamond' | 'speakers'

const METRICS: { key: MetricKey; label: string; unit: string }[] = [
  { key: 'online', label: 'ana.metric.online', unit: 'ana.unit.people' },
  { key: 'rate_per_min', label: 'ana.metric.rate_per_min', unit: 'ana.unit.rate' },
  { key: 'danmaku', label: 'ana.metric.danmaku', unit: 'ana.unit.items' },
  { key: 'diamond', label: 'ana.metric.diamond', unit: 'ana.unit.diamond' },
  { key: 'speakers', label: 'ana.metric.speakers', unit: 'ana.unit.people' },
]

const MINUTE_OPTS = [
  { value: '15', label: 'ana.min.15' },
  { value: '30', label: 'ana.min.30' },
  { value: '60', label: 'ana.min.60' },
  { value: '180', label: 'ana.min.180' },
  { value: '720', label: 'ana.min.720' },
  { value: '1440', label: 'ana.min.1440' },
]

function clock(ts: number | undefined): string {
  if (!ts) return '?'
  const d = new Date(ts * 1000)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function onlineDelta(delta: number | null | undefined, pct: number | null | undefined): string {
  if (delta === null || delta === undefined) return '?'
  const sign = delta > 0 ? '+' : ''
  return `${sign}${fmtNum(delta)}${pct === null || pct === undefined ? '' : ` (${pct > 0 ? '+' : ''}${pct}%)`}`
}

function bucketOf(minutes: number): string {
  if (minutes <= 60) return '60'
  if (minutes <= 360) return '300'
  return '900'
}

/**
 * ??????????? null (????? / ?????????)?
 * fmtNum(null) ?? null ? 0 ??, ?????, ??????????
 */
function numOrDash(v: number | null | undefined): string {
  return v === null || v === undefined ? '?' : fmtNum(v)
}

export default function Analytics() {
  // 每个页面挂 t() 让语言切换/EN 名单生效
  useLang()
  const navigate = useNavigate()
  const { activeAccountId: accountId } = useAccount()
  const [tab, setTab] = useState('overview')
  const [roomId, setRoomId] = useState('')
  // 手动查询的历史 room_id: 采集器未绑房间 (账号未导入/已重登) 时,
  // 本机库里仍可能已有该房间的录制数据, 页面不该把它们整个挡死。
  const [manualId, setManualId] = useState('')
  /** 实时刷新开关 (任务 5): 开 = 8 秒轮一体; 关 = 手动刷新 */
  const [live, setLive] = useState(true)
  const roomsQ = useQuery(
    () =>
      api.get<{ rooms?: { room_id: string; title?: string | null; status?: number | null }[] }>(
        '/api/collector/rooms',
      ),
    [accountId],
    { intervalMs: live ? 15000 : 60000 },
  )
  const rooms = roomsQ.data?.rooms ?? []
  const roomsKey = rooms.map((r) => r.room_id).join(',')
  // ??????????????, ???????????? null, ??????????
  // status ?????? (2=???), ?????????????????
  const liveRoom = rooms.find((r) => r.status === 2)?.room_id
  const effectiveRoom = roomId || liveRoom || rooms[0]?.room_id || ''

  // ?? tab ???????, ?????
  const [mins, setMins] = useState<Record<string, string>>({
    series: '60',
    rank: '30',
    gifts: '30',

    growth: '1440',
  })
  const [metric, setMetric] = useState<MetricKey>('rate_per_min')
  const [rankType, setRankType] = useState('30')
  const m = (k: string) => Number(mins[k] ?? 30)
  const setMin = (k: string, v: string) => setMins((p) => ({ ...p, [k]: v }))
  const enabled = !!effectiveRoom

  const series = useQuery(
    () =>
      api.get<SeriesResp>('/api/analytics/series', {
        room_id: effectiveRoom,
        minutes: m('series'),
        bucket_s: Number(bucketOf(m('series'))),
      }),
    [effectiveRoom, mins.series, accountId],
    { enabled: enabled && (tab === 'overview' ? true : tab === 'series'), intervalMs: live ? 8000 : 0 },
  )
  const summary = useQuery(
    () => api.get<SummaryResp>('/api/analytics/summary', { room_id: effectiveRoom, minutes: m('series') }),
    [effectiveRoom, mins.series, accountId],
    { enabled, intervalMs: live ? 8000 : 0 },
  )
  const rank = useQuery(
    () => api.get<RankDiffResp>('/api/analytics/rank_diff', { room_id: effectiveRoom, rank_type: rankType }),
    [effectiveRoom, rankType, accountId],
    { enabled: enabled && tab === 'rank' },
  )
  const gifts = useQuery(
    () =>
      api.get<{ gifts?: Gift[] }>('/api/analytics/top_gifts', {
        room_id: effectiveRoom,
        minutes: m('gifts'),
        limit: 50,
      }),
    [effectiveRoom, mins.gifts, accountId],
    { enabled: enabled && tab === 'gifts', intervalMs: live ? 10000 : 0 },
  )

  const growth = useQuery(
    () =>
      api.get<{ items?: GrowthItem[] }>('/api/analytics/growth', {
        room_id: effectiveRoom,
        minutes: m('growth'),
        limit: 50,
      }),
    [effectiveRoom, mins.growth, accountId],
    { enabled: enabled && tab === 'growth' },
  )

  const unit = (() => {
    const key = METRICS.find((x) => x.key === metric)?.unit
    return key ? t(key) : ''
  })()
  const points: TrendPoint[] = (series.data?.series ?? []).map((p) => {
    const v = p[metric]
    return { t: clock(p.ts), value: typeof v === 'number' && Number.isFinite(v) ? v : null }
  })

  // ------------------------------------------------ 多房间总览 (任务 5)
  const [ovr, setOvr] = useState<Record<string, SummaryResp>>({})
  useEffect(() => {
    if (tab !== 'overview' || !roomsKey) return
    const ids = roomsKey.split(',').filter(Boolean)
    let dead = false
    const load = async () => {
      const outs = await Promise.all(
        ids.map((rid) =>
          api
            .get<SummaryResp>('/api/analytics/summary', { room_id: rid, minutes: 60 })
            .catch(() => ({} as SummaryResp)),
        ),
      )
      if (!dead) setOvr(Object.fromEntries(ids.map((rid, i) => [rid, outs[i]])))
    }
    void load()
    const iv = window.setInterval(() => void load(), live ? 8000 : 60000)
    return () => {
      dead = true
      window.clearInterval(iv)
    }
  }, [tab, roomsKey, live, accountId])

  return (
    <Page
      title={t('ana.title')}
      desc={t('ana.desc')}
      actions={
        // R2: 聚合数据的留存期 (retention.*) 影响趋势耗时范围
        <PageSettings prefixes={['retention.']} />
      }
    >
      <Stack>
      <Card
        title={t('ana.query.title')}
        actions={
          <div className="hstack">
            <div style={{ width: 260, maxWidth: '100%' }}>
              <Select
                value={effectiveRoom}
                onChange={setRoomId}
                options={
                  rooms.length
                    ? rooms.map((r) => ({ value: r.room_id, label: `${r.room_id} ${r.title ?? ''}`.trim() }))
                    : effectiveRoom && effectiveRoom === roomId
                      ? [{ value: roomId, label: roomId }]
                      : [{ value: '', label: t('ana.query.no_rooms') }]
                }
              />
            </div>
            <Button size="sm" kind="ghost" onClick={series.reload} disabled={!enabled}>
              {t('ana.query.refresh_trend')}
            </Button>
            <Button size="sm" kind="ghost" onClick={() => navigate('/rank')}>
              {t('nav.rank')}
            </Button>
          </div>
        }
      >
        <Tabs
          active={tab}
          onChange={setTab}
          tabs={[
            { key: 'overview', label: t('ana.tab.overview') },
            { key: 'series', label: t('ana.tab.series') },
            { key: 'rank', label: t('ana.tab.rank') },
            { key: 'gifts', label: t('ana.tab.gifts') },

            { key: 'growth', label: t('ana.tab.growth') },
          ]}
        />
        {!enabled && <Empty label={t('ana.empty.add_room')} />}
        {!enabled && (
          <Card title={t('ana.query.manual')}>
            <div className="row" style={{ gap: 8, alignItems: 'flex-end', flexWrap: 'wrap' }}>
              <div style={{ flex: '1 1 320px' }}>
                <Input
                  value={manualId}
                  onChange={setManualId}
                  placeholder={t('ana.query.manual_ph')}
                />
              </div>
              <Button
                size="sm"
                kind="primary"
                disabled={!manualId.trim()}
                onClick={() => {
                  setRoomId(manualId.trim())
                  setTab('series')
                }}
              >
                {t('ana.query.manual_btn')}
              </Button>
            </div>
            <div className="muted hint" style={{ fontSize: 12 }}>
              {t('ana.query.manual_hint')}
            </div>
          </Card>
        )}
        <div className="hstack" style={{ marginTop: 6 }}>
          <Button
            size="sm"
            kind={live ? 'ghost' : 'primary'}
            onClick={() => setLive((v) => !v)}
            title={t('ana.live.hint')}
          >
            {live ? `${t('ana.live.btn')} · ${t('ana.live.on')}` : t('ana.live.btn')}
          </Button>
        </div>
      </Card>

      {/* ---------------- 多房间总览 ---------------- */}
      {enabled && tab === 'overview' && (
        <Card title={t('ana.overview.title')} subtitle={t('ana.overview.subtitle', { n: rooms.length })}>
          <div className="muted hint" style={{ fontSize: 12, marginBottom: 8 }}>
            {t('ana.overview.intro')}
          </div>
          <Grid min={300}>
            {rooms.map((r) => {
              const s = ovr[r.room_id]
              const stale = s ? (s.online_now ?? null) === null : false
              return (
                <button
                  key={r.room_id}
                  onClick={() => {
                    setRoomId(r.room_id)
                    setTab('series')
                  }}
                  className="tile"
                  style={{
                    textAlign: 'left',
                    cursor: 'pointer',
                    background: 'var(--bg2)',
                    border: '1px solid var(--line)',
                    borderRadius: 8,
                    padding: '10px 12px',
                  }}
                >
                  <div style={{ display: 'flex', gap: 8, alignItems: 'baseline' }}>
                    <span className="num" style={{ fontSize: 22, fontWeight: 700 }}>
                      {(s?.online_now ?? null) === null || s?.online_now === undefined
                        ? '—'
                        : fmtNum(s.online_now)}
                    </span>
                    {typeof s?.online_delta === 'number' && (
                      <Badge tone={s.online_delta > 0 ? 'ok' : s.online_delta < 0 ? 'warn' : 'neutral'}>
                        {s.online_delta > 0 ? '+' : ''}
                        {fmtNum(s.online_delta)}
                      </Badge>
                    )}
                    {stale && <Badge tone="warn">{t('ana.overview.stale')}</Badge>}
                  </div>
                  <div
                    style={{
                      fontSize: 12.5,
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                      marginTop: 2,
                    }}
                    title={r.title ?? ''}
                  >
                    {r.title || r.room_id}
                  </div>
                  <div className="muted num" style={{ fontSize: 11.5 }}>
                    {r.room_id}
                    {stale && r.status === 2 ? ` · ${t('ana.overview.anchoring')}` : ''}
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', fontSize: 12, gap: 2, marginTop: 6 }}>
                    <span>{t('ana.k.rate_now')}: {(s?.danmaku_rate_now ?? null) == null ? '—' : fmtNum(Number(s?.danmaku_rate_now))}</span>
                    <span>{t('ana.k.danmaku_total')}: {s?.danmaku_total == null ? '—' : fmtNum(s.danmaku_total)}</span>
                    <span>{t('ana.k.diamond_total')}: {s?.diamond_total == null ? '—' : fmtNum(s.diamond_total)}</span>
                    <span>{t('ana.k.gift_events')}: {s?.gift_events == null ? '—' : fmtNum(s.gift_events)}</span>
                  </div>
                </button>
              )
            })}
          </Grid>
        </Card>
      )}

      {enabled && tab === 'series' && (
        <Stack>
          <Card
            title={t('ana.series.title')}
            subtitle={t('ana.series.subtitle', {
              bucket: bucketOf(m('series')),
              points: series.data?.points ?? points.length,
            })}
            actions={
              <div className="hstack">
                <div style={{ width: 130 }}>
                  <Select
                    value={mins.series ?? '60'}
                    onChange={(v) => setMin('series', v)}
                    options={MINUTE_OPTS.map((o) => ({ value: o.value, label: t(o.label) }))}
                  />
                </div>
                <div style={{ width: 130 }}>
                  <Select
                    value={metric}
                    onChange={setMetric}
                    options={METRICS.map((x) => ({ value: x.key, label: t(x.label) }))}
                  />
                </div>
                <button className="btn btn-ghost btn-sm" onClick={series.reload}>
                  {t('common.refresh')}
                </button>
              </div>
            }
            >
              <div className="muted hint" style={{ fontSize: 12, marginBottom: 8 }}>
                {t('ana.explain.series')}
              </div>
              <Async
                loading={series.loading}
                error={series.error}
                data={series.data}
                onRetry={series.reload}
                empty={points.length === 0}
                emptyLabel={t('ana.series.empty')}
              >
              {() => (
                // ????, ???????????????
                <div style={{ maxHeight: 300, overflowY: 'auto' }}>
                  <TrendChart points={points} height={220} unit={unit} />
                </div>
              )}
            </Async>
          </Card>

          {summary.data && (summary.data.samples ?? 0) > 0 && (summary.data.online_now ?? null) === null && (
            <div
              style={{
                border: '1px solid #6b4c12',
                background: '#2a1f08',
                color: 'var(--warn)',
                borderRadius: 8,
                padding: '8px 12px',
                fontSize: 13,
              }}
            >
              {t('ana.series.stale')}
            </div>
          )}

          <Card title={t('ana.sum.title')} actions={<span className="muted">{t('ana.sum.minutes', { n: m('series') })}</span>}>
            <Async loading={summary.loading} error={summary.error} data={summary.data} onRetry={summary.reload}>
              {(d) => (
                <StatRow min={140}>
                  <Kv k={t('ana.k.online_now')} v={numOrDash(d.online_now)} />
                  <Kv k={t('ana.k.online_max')} v={numOrDash(d.online_max)} />
                  <Kv k={t('ana.k.online_avg')} v={numOrDash(d.online_avg)} />
                  <Kv k={t('ana.k.online_delta')} v={onlineDelta(d.online_delta, d.online_delta_pct)} />
                  <Kv k={t('ana.k.danmaku_total')} v={fmtNum(d.danmaku_total)} />
                  <Kv k={t('ana.k.rate_now')} v={numOrDash(d.danmaku_rate_now)} />
                  <Kv k={t('ana.k.rate_max')} v={numOrDash(d.danmaku_rate_max)} />
                  <Kv k={t('ana.k.diamond_total')} v={fmtNum(d.diamond_total)} />
                  <Kv k={t('ana.k.gift_events')} v={fmtNum(d.gift_events)} />
                </StatRow>
              )}
            </Async>
          </Card>
        </Stack>
      )}

      {enabled && tab === 'rank' && (
        <Card
          title={t('ana.rank.title')}
          subtitle={t('ana.rank.subtitle')}
          actions={
            <div className="hstack">
              <div style={{ width: 200 }}>
                <Select
                  value={rankType}
                  onChange={setRankType}
                  options={[
                    { value: '30', label: t('ana.rank.t30') },
                    { value: '105', label: t('ana.rank.t105') },
                  ]}
                />
              </div>
              <button className="btn btn-ghost btn-sm" onClick={rank.reload}>
                {t('common.refresh')}
              </button>
            </div>
          }
        >
          <div className="muted hint" style={{ fontSize: 12, marginBottom: 8 }}>
            {t('ana.explain.rank')}
          </div>
          <Async
            loading={rank.loading}
            error={rank.error}
            data={rank.data}
            onRetry={rank.reload}
            empty={(rank.data?.counts?.cur ?? 0) === 0}
            emptyLabel={t('ana.rank.empty')}
          >
            {(d) => (
              <Stack>
                <StatRow min={130}>
                  <Kv k={t('ana.rank.k.prev')} v={fmtNum(d.counts?.prev ?? 0)} />
                  <Kv k={t('ana.rank.k.cur')} v={fmtNum(d.counts?.cur ?? 0)} />
                  <Kv k={t('ana.rank.k.new')} v={fmtNum(d.counts?.new ?? 0)} />
                  <Kv k={t('ana.rank.k.dropped')} v={fmtNum(d.counts?.dropped ?? 0)} />
                  <Kv k={t('ana.rank.k.moved')} v={fmtNum(d.counts?.moved ?? 0)} />
                </StatRow>
                <div className="muted" style={{ fontSize: 11.5 }}>
                  {t('ana.rank.stub_note')}
                </div>
                <Grid2>
                  <RankList title={t('ana.rank.list.new')} rows={d.new ?? []} showFrom={false} />
                  <RankList title={t('ana.rank.list.dropped')} rows={d.dropped ?? []} showFrom={false} />
                  <RankList title={t('ana.rank.list.moved')} rows={d.moved ?? []} showFrom />
                </Grid2>
              </Stack>
            )}
          </Async>
        </Card>
      )}

      {enabled && tab === 'gifts' && (
        <Card
          title={t('ana.gifts.title')}
          subtitle={t('ana.gifts.subtitle', { n: mins.gifts })}
          actions={
            <div className="hstack">
              <div style={{ width: 130 }}>
                <Select
                  value={mins.gifts ?? '30'}
                  onChange={(v) => setMin('gifts', v)}
                  options={MINUTE_OPTS.map((o) => ({ value: o.value, label: t(o.label) }))}
                />
              </div>
              <button className="btn btn-ghost btn-sm" onClick={gifts.reload}>
                {t('common.refresh')}
              </button>
            </div>
          }
        >
        <div className="muted hint" style={{ fontSize: 12, marginBottom: 8 }}>
          {t('ana.explain.gifts')}
        </div>
        <Async
          loading={gifts.loading}
          error={gifts.error}
          data={gifts.data}
          onRetry={gifts.reload}
          empty={(gifts.data?.gifts?.length ?? 0) === 0}
          emptyLabel={t('ana.gifts.empty')}
        >
            {(d) => (
              <Table<Gift>
                rows={d.gifts ?? []}
                rowKey={(g, i) => g.token ?? String(i)}
                columns={[
                  { key: 'gift_name', label: t('ana.gifts.col.gift'), render: (g) => g.gift_name || <Mono>{g.token ?? '?'}</Mono> },
                  { key: 'token', label: 'token', width: 150, render: (g) => <Mono>{g.token ?? '?'}</Mono> },
                  { key: 'count', label: t('ana.gifts.col.count'), width: 80, render: (g) => <span className="num">{fmtNum(g.count ?? 0)}</span> },
                  {
                    key: 'diamond_unit',
                    label: t('ana.gifts.col.unit_price'),
                    width: 96,
                    render: (g) => <span className="num">{fmtNum(g.diamond_unit ?? 0)}</span>,
                  },
                  {
                    key: 'diamond_total',
                    label: t('ana.gifts.col.total'),
                    width: 110,
                    render: (g) => <span className="num">{fmtNum(g.diamond_total ?? 0)}</span>,
                  },
                ]}
              />
            )}
          </Async>
        </Card>
      )}


      {enabled && tab === 'growth' && (
        <Card
          title={t('ana.growth.title')}
          subtitle={t('ana.growth.subtitle', { n: mins.growth })}
          actions={
            <div className="hstack">
              <div style={{ width: 130 }}>
                <Select
                  value={mins.growth ?? '1440'}
                  onChange={(v) => setMin('growth', v)}
                  options={MINUTE_OPTS.map((o) => ({ value: o.value, label: t(o.label) }))}
                />
              </div>
              <button className="btn btn-ghost btn-sm" onClick={growth.reload}>
                {t('common.refresh')}
              </button>
            </div>
          }
        >
        <div className="muted hint" style={{ fontSize: 12, marginBottom: 8 }}>
          {t('ana.explain.growth')}
        </div>
        <Async
          loading={growth.loading}
          error={growth.error}
          data={growth.data}
          onRetry={growth.reload}
          empty={(growth.data?.items?.length ?? 0) === 0}
          emptyLabel={t('ana.growth.empty')}
        >
            {(d) => (
              <Table<GrowthItem>
                rows={d.items ?? []}
                rowKey={(g, i) => g.aweme_id ?? String(i)}
                columns={[
                  { key: 'aweme_id', label: 'aweme_id', render: (g) => <Mono>{g.aweme_id ?? '?'}</Mono> },
                  { key: 'digg', label: t('ana.growth.col.digg'), width: 90, render: (g) => <span className="num">{fmtNum(g.digg ?? 0)}</span> },
                  { key: 'collect', label: t('ana.growth.col.collect'), width: 90, render: (g) => <span className="num">{fmtNum(g.collect ?? 0)}</span> },
                  { key: 'comment', label: t('ana.growth.col.comment'), width: 90, render: (g) => <span className="num">{fmtNum(g.comment ?? 0)}</span> },
                  { key: 'share', label: t('ana.growth.col.share'), width: 90, render: (g) => <span className="num">{fmtNum(g.share ?? 0)}</span> },
                ]}
              />
            )}
          </Async>
        </Card>
      )}
      </Stack>
    </Page>
  )
}

function Kv(props: { k: string; v: string }) {
  return (
    <div className="tile" style={{ minWidth: 120 }}>
      <div className="tile-lb">{props.k}</div>
      <div className="tile-v" style={{ fontSize: 17 }}>
        {props.v}
      </div>
    </div>
  )
}

function RankList(props: { title: string; rows: RankUser[]; showFrom: boolean }) {
  return (
    <div>
      <div className="muted" style={{ marginBottom: 4 }}>
        {props.title} ({props.rows.length})
      </div>
      <Table<RankUser>
        rows={props.rows}
        rowKey={(r, i) => `${props.title}-${r.user_id ?? i}`}
        empty={<span className="muted">{t('ana.ranklist.none')}</span>}
        columns={[
          { key: 'nickname', label: t('ana.speakers.col.nickname'), render: (r) => r.nickname || <span className="muted">{t('ana.speakers.anon')}</span> },
          { key: 'user_id', label: 'user_id', render: (r) => <Mono>{r.user_id ?? '?'}</Mono> },
          ...(props.showFrom
            ? [
                {
                  key: 'rank',
                  label: t('ana.ranklist.col.change'),
                  width: 96,
                  render: (r: RankUser) => (
                    <span className="num">
                      {r.from} → {r.to}{' '}
                      {typeof r.delta === 'number' && (
                        <Badge tone={r.delta < 0 ? 'ok' : 'neutral'}>
                          {r.delta > 0 ? `+${r.delta}` : r.delta}
                        </Badge>
                      )}
                    </span>
                  ),
                },
              ]
            : [
                {
                  key: 'rank',
                  label: t('ana.ranklist.col.rank'),
                  width: 64,
                  render: (r: RankUser) => <span className="num">{r.rank ?? '?'}</span>,
                },
              ]),
          // 官方观众榜 score 是哑值 (任务 3 结论), 差分只看名次, 不再展示分数列
        ]}
      />
    </div>
  )
}

function Grid2(props: { children: ReactNode }) {
  return <Grid min={300}>{props.children}</Grid>
}