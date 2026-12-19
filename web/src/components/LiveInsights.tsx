// 直播数据面板：只保留有稳定真实数据的三块
//   1) 事件覆盖（默认全局）
//   2) 小黄车商品（/api/live/cart + /api/live/product，实测 101 个商品 / 48 图）
//   3) 高频发言监控 + AI 分析 + 批量私信
//      （/api/live/speakers、/api/live/speakers/analyze、/api/im/send_bulk）
// 礼物目录 / 互动配置 / 直播配置 / 装扮 / 端点探测 已删除：接口不稳定或耗时数十秒。
import { useEffect, useMemo, useState } from 'react'
import { api, useAction, useQuery } from '../api'
import { getLocaleTag, t, useLang } from '../i18n'
import AiAnalyzeButton from './AiAnalyzeButton'
import { Markdown } from './Markdown'
import { safeExternalUrl } from '../lib/safeUrl'
import {
  Async,
  Badge,
  Button,
  Card,
  Confirm,
  CopyButton,
  ErrorBox,
  Field,
  Input,
  Modal,
  Row,
  Select,
  StatRow,
  StatTile,
  Table,
  Tabs,
  Textarea,
  Toggle,
  ago,
} from './ui'

interface CoverageTopic {
  topic?: string
  count?: number
  last_ts?: number
}

interface CoverageResp {
  minutes?: number
  topics?: CoverageTopic[]
  count?: number
}

interface CartProduct {
  index?: number
  product_id?: string
  promotion_id?: string
  title?: string
  cover?: string
  min_price?: number | null
  max_price?: number | null
  price?: number | null
  price_str?: string | null
  price_source?: string | null
  stock_num?: number | null
  stock_state?: 'in_stock' | 'out_of_stock' | 'stopped' | 'unknown' | string | null
  detail_url?: string
}

interface CartResp {
  ok?: boolean
  total?: number
  count?: number
  products?: CartProduct[]
  verdict?: string
  error?: string
  hint?: string
}

interface ProductResp {
  ok?: boolean
  images?: string[]
  attributes?: { name?: string; value?: string }[]
  jump_url?: string
  image_count?: number
  attribute_count?: number
  verdict?: string
  error?: string
  hint?: string
}

type TabKey = 'events' | 'cart' | 'dm'

interface Speaker {
  user_id?: string
  nickname?: string
  speech?: number
  count?: number
  lottery_count?: number
  last_ts?: number
}

interface SpeakersResp {
  ok?: boolean
  room_id?: string
  minutes?: number
  total_messages?: number
  speech_messages?: number
  lottery_excluded?: number
  unique_speakers?: number
  online_user_count?: number | null
  anchor_id?: string
  anchor_name?: string
  last_sample_ts?: number
  speakers?: Speaker[]
  note?: string
}

interface SpeakerAiResp {
  ok?: boolean
  text?: string
  model?: string
  provider?: string
  elapsed_ms?: number
  injection_flags?: string[]
  note?: string
}

interface BulkRow {
  user_id?: string
  status?: string
  reason?: string
  layer?: string
  conversation_id?: string
  server_message_id?: number | null
}

interface BulkResult {
  ok?: boolean
  batch_id?: string
  room_id?: string
  dry_run?: boolean
  requested?: number
  targets?: number
  truncated?: number
  excluded?: { user_id?: string; reason?: string }[]
  guards?: { anchor_id?: string; admin_ids?: string[]; source?: string; error?: string }
  counts?: Record<string, number>
  results?: BulkRow[]
  gates?: Record<string, unknown>
  next_step?: string
}

const DM_WINDOWS = [15, 30, 60, 180] as const
const SPEAKER_MAX = 5000

export default function LiveInsights(props: {
  roomId: string
  anchorId?: string
  adminIds?: string[]
}) {
  useLang()
  const [tab, setTab] = useState<TabKey>('events')
  // 默认全局：单个房间的 topic 覆盖往往很少，全局才看得出采集器到底在收什么。
  const [onlyRoom, setOnlyRoom] = useState(false)

  const coverageQ = useQuery(
    () =>
      api.get<CoverageResp>('/api/events/coverage', {
        minutes: 30,
        // 关掉时**不能**带 room_id，否则后端会按房间过滤，看到的就不是全局覆盖。
        room_id: onlyRoom && props.roomId ? props.roomId : undefined,
      }),
    [props.roomId, onlyRoom],
    { intervalMs: 30000 },
  )

  const cartQ = useQuery(
    () =>
      api.get<CartResp>('/api/live/cart', {
        room_id: props.roomId,
        limit: 20,
      }),
    [props.roomId],
    { enabled: tab === 'cart' && !!props.roomId },
  )

  const [detail, setDetail] = useState<CartProduct | null>(null)
  const [detailData, setDetailData] = useState<ProductResp | null>(null)
  const detailLoad = useAction(async (p: CartProduct) => {
    setDetail(p)
    setDetailData(null)
    const r = await api.get<ProductResp>('/api/live/product', {
      room_id: props.roomId,
      product_id: p.product_id,
      promotion_id: p.promotion_id,
    })
    setDetailData(r)
    return r
  })

  const share = useAction(() =>
    api.get<{ share_url?: string; source?: string }>('/api/live/share_info', {
      room_id: props.roomId,
    }),
  )

  // ---- 高频发言监控 + 批量私信
  const [minutes, setMinutes] = useState(30)
  const [selected, setSelected] = useState<Record<string, boolean>>({})
  const [targetUrl, setTargetUrl] = useState('')
  const [bulkText, setBulkText] = useState('')
  const [dryRun, setDryRun] = useState(true)
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [speakerLimit, setSpeakerLimit] = useState(200)
  const [selectAllBusy, setSelectAllBusy] = useState(false)
  const [sendUser, setSendUser] = useState<Speaker | null>(null)
  const [sendText, setSendText] = useState('')
  const [sendDry, setSendDry] = useState(true)

  useEffect(() => {
    setSpeakerLimit(200)
  }, [props.roomId, minutes])

  const speakersQ = useQuery(
    () => api.get<SpeakersResp>('/api/live/speakers', {
      room_id: props.roomId, minutes, limit: speakerLimit,
    }),
    [props.roomId, minutes, speakerLimit],
    { enabled: tab === 'dm' && !!props.roomId, intervalMs: 15000 },
  )
  const shareInfoQ = useQuery(
    () => api.get<{ share_url?: string; source?: string }>('/api/live/share_info', {
      room_id: props.roomId,
    }),
    [props.roomId],
    { enabled: tab === 'dm' && !!props.roomId },
  )
  const gatesQ = useQuery(
    () => api.get<{ gates?: Record<string, unknown>; blocked_reasons?: string[] }>(
      '/api/im/send/gates'),
    [],
    { enabled: tab === 'dm', intervalMs: 60000 },
  )

  const guardIds = useMemo(() => {
    const s = new Set<string>()
    const anchor = props.anchorId || speakersQ.data?.anchor_id
    if (anchor) s.add(String(anchor))
    for (const id of props.adminIds ?? []) s.add(String(id))
    return s
  }, [props.anchorId, props.adminIds, speakersQ.data?.anchor_id])

  const speakerRows = speakersQ.data?.speakers ?? []
  const selectable = speakerRows.filter(
    (s) => s.user_id && !guardIds.has(String(s.user_id)),
  )
  const selectedUids = selectable
    .filter((s) => s.user_id && selected[String(s.user_id)])
    .map((s) => String(s.user_id))
  const allSelected = selectable.length > 0 && selectedUids.length === selectable.length

  useEffect(() => {
    setSelected({})
  }, [props.roomId, minutes])

  useEffect(() => {
    const url = shareInfoQ.data?.share_url
    if (url && !targetUrl) setTargetUrl(url)
  }, [shareInfoQ.data?.share_url, targetUrl])

  const ai = useAction(() =>
    api.post<SpeakerAiResp>('/api/live/speakers/analyze', {
      room_id: props.roomId, minutes, limit: 30,
    }),
  )

  const bulk = useAction(async (isDry: boolean) =>
    api.post<BulkResult>('/api/im/send_bulk', {
      peer_uids: selectedUids,
      text: bulkText,
      room_id: props.roomId,
      dry_run: isDry,
      ...(isDry ? {} : { confirm: true }),
      exclude_anchor: true,
      exclude_admins: true,
      max_targets: 30,
    }),
  )

  const sendOne = useAction(async (isDry: boolean) =>
    api.post<Record<string, unknown>>('/api/im/send_to_uid', {
      peer_uid: String(sendUser?.user_id || ''),
      text: sendText,
      dry_run: isDry,
      ...(isDry ? {} : { confirm: true }),
      room_id: props.roomId,
    }),
  )

  const useTemplate = () => {
    const url = targetUrl.trim() || shareInfoQ.data?.share_url || ''
    if (url) setBulkText(t('li.dm.template', { url }))
  }

  const toggleOne = (uid?: string) => {
    if (!uid) return
    setSelected((prev) => ({ ...prev, [uid]: !prev[uid] }))
  }

  const toggleAll = () => {
    if (allSelected) {
      setSelected({})
      return
    }
    const next: Record<string, boolean> = {}
    for (const s of selectable) if (s.user_id) next[String(s.user_id)] = true
    setSelected(next)
  }

  /** 一键全选全部用户：不足时先拉全量，再按主播/房管规则过滤。 */
  const selectAllUsers = async () => {
    setSelectAllBusy(true)
    try {
      const total = Number(speakersQ.data?.unique_speakers ?? 0)
      let rows = speakersQ.data?.speakers ?? []
      if (total > rows.length) {
        const r = await api.get<SpeakersResp>('/api/live/speakers', {
          room_id: props.roomId,
          minutes,
          limit: Math.min(Math.max(total, 200), SPEAKER_MAX),
          offset: 0,
        })
        rows = r.speakers ?? []
        setSpeakerLimit(Math.min(Math.max(rows.length, 200), SPEAKER_MAX))
      }
      const next: Record<string, boolean> = {}
      for (const s of rows) {
        const uid = String(s.user_id || '')
        if (uid && !guardIds.has(uid)) next[uid] = true
      }
      setSelected(next)
    } finally {
      setSelectAllBusy(false)
    }
  }

  const bulkRowTone = (status?: string) =>
    status === 'sent' ? 'ok'
      : status === 'failed' ? 'bad'
        : status === 'blocked' ? 'warn'
          : status === 'dry_run' ? 'info' : 'neutral'
  const bulkRowLabel = (status?: string) =>
    status === 'sent' ? t('li.dm.status.sent')
      : status === 'dry_run' ? t('li.dm.status.dry')
        : status === 'unresolved' ? t('li.dm.status.unresolved')
          : status === 'blocked' ? t('li.dm.status.blocked')
            : status === 'skipped' ? t('li.dm.status.skipped')
              : status === 'failed' ? t('li.dm.status.failed') : (status || '—')

  return (
    <Card
      title={t('li.title')}
      subtitle={props.roomId ? t('li.subtitle', { rid: props.roomId }) : t('li.subtitle_none')}
      actions={
        <Row gap={8}>
          <Tabs
            tabs={[
              { key: 'events', label: t('li.tab.events') },
              { key: 'cart', label: t('li.tab.cart') },
              { key: 'dm', label: t('li.tab.dm') },
            ]}
            active={tab}
            onChange={(k) => setTab(k as TabKey)}
          />
          {/* 直播间 AI 入口（P2-08）：只加头部按钮，不动轮询与派生查询 */}
          <AiAnalyzeButton scene="live" roomId={props.roomId} />
        </Row>
      }
    >
      {tab === 'events' && (
        <>
          <Row gap={8}>
            <Toggle
              checked={onlyRoom}
              onChange={setOnlyRoom}
              label={t('li.events.only_room')}
              disabled={!props.roomId}
              hint={props.roomId ? props.roomId : t('li.subtitle_none')}
            />
            <Button size="sm" kind="ghost" busy={share.busy} disabled={!props.roomId}
                    onClick={() => void share.run()}>
              {t('li.events.share')}
            </Button>
            {share.result?.share_url && (
              <>
                <CopyButton text={share.result.share_url} label={t('li.events.copy_share')} />
                {safeExternalUrl(share.result.share_url) && (
                  <a className="btn btn-sm" href={safeExternalUrl(share.result.share_url)} target="_blank"
                     rel="noopener noreferrer">{t('li.events.open')}</a>
                )}
              </>
            )}
          </Row>
          {share.error && <ErrorBox error={share.error} />}
          <Async
            loading={coverageQ.loading}
            error={coverageQ.error}
            data={coverageQ.data}
            onRetry={coverageQ.reload}
          >
            {(d) => {
              const rows = d.topics ?? []
              if (!rows.length)
                return (
                  <div className="muted hint">
                    {t('li.events.empty')}
                  </div>
                )
              return (
                <>
                  <div className="muted hint">
                    {t('li.events.summary', {
                      scope: onlyRoom && props.roomId
                        ? t('li.subtitle', { rid: props.roomId })
                        : t('li.events.scope_all'),
                      n: rows.length,
                    })}
                  </div>
                  <Table<CoverageTopic>
                    rows={rows}
                    rowKey={(r) => String(r.topic ?? '')}
                    columns={[
                      {
                        key: 'topic',
                        label: 'topic',
                        render: (r) => <code className="mono">{r.topic ?? '—'}</code>,
                      },
                      {
                        key: 'count',
                        label: t('li.events.col.count'),
                        width: 90,
                        num: true,
                        render: (r) => <span>{r.count ?? 0}</span>,
                      },
                      {
                        key: 'last_ts',
                        label: t('li.events.col.last'),
                        width: 170,
                        shrink: true,
                        render: (r) =>
                          r.last_ts ? new Date(r.last_ts * 1000).toLocaleString(getLocaleTag()) : '—',
                      },
                    ]}
                  />
                </>
              )
            }}
          </Async>
        </>
      )}

      {tab === 'cart' && (
        <>
          {!props.roomId ? (
            <div className="muted hint">{t('li.cart.pick')}</div>
          ) : (
            <Async
              loading={cartQ.loading}
              error={cartQ.error}
              data={cartQ.data}
              onRetry={cartQ.reload}
            >
              {(d) => {
                const rows = d.products ?? []
                if (!d.ok && (d.error || d.hint))
                  return (
                    <ErrorBox
                      error={new Error([d.error, d.hint].filter(Boolean).join(' · '))}
                      onRetry={cartQ.reload}
                    />
                  )
                if (!rows.length)
                  return (
                    <div className="muted hint">
                      {t('li.cart.empty', { n: d.total ?? 0 })}
                    </div>
                  )
                return (
                  <>
                    <div className="muted hint">
                      {t('li.cart.summary', { total: d.total ?? 0, n: rows.length })}
                    </div>
                    <Table<CartProduct>
                      rows={rows}
                      rowKey={(r) => String(r.product_id || r.index)}
                      columns={[
                        { key: 'index', label: '#', width: 46, shrink: true, num: true,
                          render: (r) => <span>{r.index ?? '—'}</span> },
                        { key: 'title', label: t('li.cart.col.title'), clip: 40,
                          render: (r) => <span className="clamp-2">{r.title || '—'}</span> },
                        { key: 'min_price', label: t('li.cart.col.price'), width: 96, shrink: true, num: true,
                          render: (r) => {
                            const cents = typeof r.price === 'number' ? r.price : r.min_price
                            if (!(typeof cents === 'number' && cents >= 0))
                              return <span>—</span>
                            const ref = r.price_source === 'seo_related_video'
                            return (
                              <span title={ref ? t('li.cart.price_hint') : undefined}>
                                {ref ? '≈' : ''}¥{(cents / 100).toFixed(2)}
                              </span>
                            )
                          } },
                        { key: 'stock_num', label: t('li.cart.col.stock'), width: 80, shrink: true, num: true,
                          render: (r) => {
                            if (typeof r.stock_num === 'number' && r.stock_num > 0)
                              return <span>{r.stock_num}</span>
                            const label = r.stock_state === 'in_stock'
                              ? t('li.cart.stock_in')
                              : r.stock_state === 'out_of_stock'
                                ? t('li.cart.stock_out')
                                : r.stock_state === 'stopped'
                                  ? t('li.cart.stock_stopped')
                                  : '—'
                            return <span title={t('li.cart.stock_hint')}>{label}</span>
                          } },
                        { key: 'act', label: '', width: 150, shrink: true,
                          render: (r) => (
                            <Row gap={6}>
                              <Button size="sm" kind="ghost" busy={detailLoad.busy}
                                      onClick={() => void detailLoad.run(r)}>
                                {t('li.cart.detail')}
                              </Button>
                              {safeExternalUrl(r.detail_url) && (
                                <a className="btn btn-sm btn-ghost" href={safeExternalUrl(r.detail_url)}
                                   target="_blank" rel="noopener noreferrer">{t('li.cart.open')}</a>
                              )}
                            </Row>
                          ) },
                      ]}
                    />
                  </>
                )
              }}
            </Async>
          )}
        </>
      )}

      {tab === 'dm' && (
        <>
          <StatRow>
            <StatTile
              label={t('li.dm.k.messages')}
              value={speakersQ.data?.total_messages ?? 0}
              hint={t('li.dm.k.messages_hint', {
                speech: speakersQ.data?.speech_messages ?? 0,
              })}
            />
            <StatTile
              label={t('li.dm.k.speakers')}
              value={speakersQ.data?.unique_speakers ?? 0}
              hint={t('li.dm.k.speakers_hint')}
            />
            <StatTile
              label={t('li.dm.k.selected')}
              value={selectedUids.length}
              hint={t('li.dm.k.selected_hint')}
            />
            <StatTile
              label={t('li.dm.k.lottery')}
              value={speakersQ.data?.lottery_excluded ?? 0}
              hint={t('li.dm.k.lottery_hint')}
            />
          </StatRow>
          <div className="muted hint">{t('li.dm.monitor_desc')}</div>
          <Row gap={8}>
            <Field label={t('li.dm.window')}>
              <Select
                value={String(minutes)}
                onChange={(v) => setMinutes(Number(v))}
                options={DM_WINDOWS.map((n) => ({
                  value: String(n),
                  label: t('li.dm.window_n', { n }),
                }))}
              />
            </Field>
            <Field label={t('li.dm.who')}>
              <Input
                value={speakersQ.data?.anchor_name || t('li.dm.who_ph')}
                onChange={() => {}}
                disabled
              />
            </Field>
            <Button size="sm" kind="ghost" busy={speakersQ.loading}
                    onClick={speakersQ.reload}>
              {t('li.dm.refresh')}
            </Button>
          </Row>
          <div style={{
            display: 'flex', gap: 8, alignItems: 'center',
            justifyContent: 'space-between', flexWrap: 'wrap',
          }}>
            <span className="muted hint">
              {t('liveStd.k0105')} {speakersQ.data?.speakers?.length ?? 0} /{' '}
              {speakersQ.data?.unique_speakers ?? speakersQ.data?.speakers?.length ?? 0}
            </span>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <Button size="sm" kind="ghost" onClick={toggleAll}>
                {t('liveStd.k0110')}
              </Button>
              <Button
                size="sm"
                kind="ghost"
                busy={selectAllBusy}
                onClick={() => void selectAllUsers()}
              >
                {t('liveStd.k0109')}
              </Button>
              <Button size="sm" kind="ghost" onClick={() => setSelected({})}>
                {t('liveStd.k0108')}
              </Button>
              {(speakersQ.data?.speakers?.length ?? 0) <
                (speakersQ.data?.unique_speakers ?? 0) && (
                <>
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => setSpeakerLimit((n) => Math.min(n + 200, SPEAKER_MAX))}
                  >
                    {t('liveStd.k0104')}
                  </Button>
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => setSpeakerLimit(SPEAKER_MAX)}
                  >
                    {t('liveStd.k0107')}
                  </Button>
                </>
              )}
            </div>
          </div>
          <Async
            loading={speakersQ.loading}
            error={speakersQ.error}
            data={speakersQ.data}
            onRetry={speakersQ.reload}
          >
            {(d) => {
              const rows = d.speakers ?? []
              if (!rows.length) {
                return (
                  <div className="muted hint">
                    {t('li.dm.empty', { n: d.total_messages ?? 0 })}
                  </div>
                )
              }
              return (
                <>
                  <div
                    style={{ maxHeight: '46vh', overflow: 'auto' }}
                    onScroll={(e) => {
                      const el = e.currentTarget
                      const loaded = speakersQ.data?.speakers?.length ?? 0
                      const total = speakersQ.data?.unique_speakers ?? loaded
                      if (loaded >= total || speakersQ.loading) return
                      if (el.scrollTop + el.clientHeight >= el.scrollHeight - 80) {
                        setSpeakerLimit((n) => Math.min(n + 200, SPEAKER_MAX))
                      }
                    }}
                  >
                  <Table<Speaker>
                    rows={rows}
                    rowKey={(r, i) => String(r.user_id || i)}
                    columns={[
                      {
                        key: 'sel', width: 42, shrink: true,
                        label: (
                          <input
                            type="checkbox"
                            checked={allSelected}
                            disabled={!selectable.length}
                            onChange={toggleAll}
                            aria-label={t('li.dm.select_all')}
                          />
                        ),
                        render: (r) => {
                          const uid = String(r.user_id || '')
                          const blocked = !uid || guardIds.has(uid)
                          return (
                            <input
                              type="checkbox"
                              checked={!!selected[uid]}
                              disabled={blocked}
                              onChange={() => toggleOne(uid)}
                              aria-label={uid || t('li.dm.no_uid')}
                            />
                          )
                        },
                      },
                      {
                        key: 'nickname', label: t('li.dm.col.user'),
                        render: (r) => {
                          const uid = String(r.user_id || '')
                          const isAnchor = !!uid &&
                            uid === String(props.anchorId || d.anchor_id || '')
                          const isAdmin = guardIds.has(uid) && !isAnchor
                          return (
                            <div>
                              <div>
                                {r.nickname || t('live.anon')}
                                {isAnchor && <Badge tone="warn">{t('li.dm.role.anchor')}</Badge>}
                                {isAdmin && <Badge tone="info">{t('li.dm.role.admin')}</Badge>}
                              </div>
                              <code className="mono hint">{uid || t('li.dm.no_uid')}</code>
                            </div>
                          )
                        },
                      },
                      {
                        key: 'speech', label: t('li.dm.col.speech'),
                        width: 74, shrink: true, num: true,
                        render: (r) => <span>{r.speech ?? r.count ?? 0}</span>,
                      },
                      {
                        key: 'lottery', label: t('li.dm.col.lottery'),
                        width: 74, shrink: true, num: true,
                        render: (r) => <span>{r.lottery_count ?? 0}</span>,
                      },
                      {
                        key: 'last', label: t('li.dm.col.last'),
                        width: 110, shrink: true,
                        render: (r) => <span>{ago(r.last_ts)}</span>,
                      },
                      {
                        key: 'act', label: t('liveStd.k0106'), width: 64, shrink: true,
                        render: (r) => (
                          <Button
                            size="sm"
                            kind="ghost"
                            onClick={() => {
                              setSendUser(r)
                              setSendText('')
                              sendOne.clear()
                            }}
                          >
                            {t('liveStd.k0106')}
                          </Button>
                        ),
                      },
                    ]}
                  />
                  </div>
                  <div style={{
                    display: 'flex', gap: 8, justifyContent: 'space-between',
                    alignItems: 'center',
                  }}>
                    <span className="muted hint">
                      {t('liveStd.k0105')} {rows.length} / {d.unique_speakers ?? rows.length}
                    </span>
                    {rows.length < (d.unique_speakers ?? 0) && (
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() => setSpeakerLimit((n) => Math.min(n + 200, SPEAKER_MAX))}
                      >
                        {t('liveStd.k0104')}
                      </Button>
                    )}
                  </div>
                  <div className="muted hint">{d.note}</div>
                </>
              )
            }}
          </Async>

          <div className="muted hint">{t('li.dm.ai_desc')}</div>
          <Row gap={8}>
            <Button kind="ghost" busy={ai.busy}
                    disabled={!speakerRows.length}
                    onClick={() => { ai.clear(); void ai.run() }}>
              {t('li.dm.ai_run')}
            </Button>
            {ai.result?.model && <Badge tone="info">{ai.result.model}</Badge>}
            {ai.result?.provider && <Badge tone="neutral">{ai.result.provider}</Badge>}
            {(ai.result?.injection_flags ?? []).length > 0 && (
              <Badge tone="warn">
                {t('li.dm.ai_injection', { n: ai.result?.injection_flags?.length ?? 0 })}
              </Badge>
            )}
          </Row>
          {ai.error && (
            <>
              <ErrorBox error={ai.error} onRetry={() => void ai.run()} />
              <div className="muted hint">{t('li.dm.ai_need')}</div>
            </>
          )}
          {ai.result?.text && (
            <div className="md-wrap">
              <Markdown text={ai.result.text} />
            </div>
          )}

          <Field label={t('li.dm.target')} hint={t('li.dm.target_hint')}>
            <Row gap={8}>
              <Input value={targetUrl} onChange={setTargetUrl}
                     placeholder="https://live.douyin.com/..." />
              <Button size="sm" kind="ghost" onClick={useTemplate}>
                {t('li.dm.use_template')}
              </Button>
              {targetUrl && <CopyButton text={targetUrl} label={t('li.dm.copy_target')} />}
            </Row>
          </Field>
          <Field label={t('li.dm.text')} hint={t('li.dm.text_hint')}>
            <Textarea value={bulkText} onChange={setBulkText} rows={4}
                      placeholder={t('li.dm.text_ph')} />
          </Field>
          <Row gap={8}>
            <Toggle
              checked={dryRun}
              onChange={setDryRun}
              label={dryRun ? t('li.dm.dry') : t('li.dm.real')}
              hint={t('li.dm.mode_hint')}
            />
            <Button kind={dryRun ? 'primary' : 'danger'} busy={bulk.busy}
                    disabled={!selectedUids.length || !bulkText.trim()}
                    onClick={() => {
                      bulk.clear()
                      if (dryRun) void bulk.run(true)
                      else setConfirmOpen(true)
                    }}>
              {dryRun ? t('li.dm.run_dry', { n: selectedUids.length })
                : t('li.dm.run_real', { n: selectedUids.length })}
            </Button>
          </Row>
          <div className="muted hint">{t('li.dm.safety')}</div>
          {(gatesQ.data?.blocked_reasons ?? []).length > 0 && (
            <div className="muted hint">
              {t('li.dm.gates_blocked')}: {(gatesQ.data?.blocked_reasons ?? []).join('; ')}
              <Button
                size="sm"
                kind="ghost"
                onClick={() => { window.location.hash = '#/settings' }}
              >
                {t('liveStd.k0103')}
              </Button>
            </div>
          )}
          {bulk.error && <ErrorBox error={bulk.error} onRetry={() => void bulk.run(dryRun)} />}
          {bulk.result && (
            <>
              <div className="muted hint">
                {t('li.dm.bulk_summary', {
                  requested: bulk.result.requested ?? 0,
                  targets: bulk.result.targets ?? 0,
                  sent: bulk.result.counts?.sent ?? 0,
                  dry: bulk.result.counts?.dry_run ?? 0,
                  unresolved: bulk.result.counts?.unresolved ?? 0,
                  blocked: bulk.result.counts?.blocked ?? 0,
                  failed: bulk.result.counts?.failed ?? 0,
                })}
              </div>
              {(bulk.result.excluded ?? []).length > 0 && (
                <div className="muted hint">
                  {t('li.dm.excluded', {
                    list: (bulk.result.excluded ?? [])
                      .map((x) => `${x.user_id}:${x.reason}`).join(', '),
                  })}
                </div>
              )}
              <Table<BulkRow>
                rows={bulk.result.results ?? []}
                rowKey={(r, i) => `${r.user_id || i}-${r.status || ''}`}
                columns={[
                  {
                    key: 'user_id', label: t('li.dm.col.user'),
                    width: 180, shrink: true,
                    render: (r) => <code className="mono">{r.user_id || '—'}</code>,
                  },
                  {
                    key: 'status', label: t('li.dm.col.status'),
                    width: 118, shrink: true,
                    render: (r) => <Badge tone={bulkRowTone(r.status)}>{bulkRowLabel(r.status)}</Badge>,
                  },
                  {
                    key: 'reason', label: t('li.dm.col.reason'),
                    render: (r) => <span title={r.reason}>{r.reason || '—'}</span>,
                  },
                ]}
              />
              <div className="muted hint">{bulk.result.next_step}</div>
            </>
          )}
          <Confirm
            open={confirmOpen}
            title={t('li.dm.confirm_title')}
            body={t('li.dm.confirm_body', {
              n: selectedUids.length,
              room: props.roomId,
            })}
            confirmLabel={t('li.dm.confirm_send')}
            danger
            busy={bulk.busy}
            onCancel={() => setConfirmOpen(false)}
            onConfirm={() => {
              setConfirmOpen(false)
              bulk.clear()
              void bulk.run(false)
            }}
          />
        </>
      )}

      <Modal
        open={!!detail}
        title={detail?.title || t('li.product.title')}
        onClose={() => setDetail(null)}
        width={720}
      >
        {detailLoad.busy && <div className="muted">{t('common.loading')}</div>}
        {detailLoad.error && <ErrorBox error={detailLoad.error} />}
        {detailData?.ok === false && (detailData.error || detailData.hint) && (
          <ErrorBox
            error={new Error([detailData.error, detailData.hint].filter(Boolean).join(' · '))}
          />
        )}
        {detailData && (
          <>
            <Row gap={8}>
              <Badge tone="neutral">{t('li.product.images', { n: detailData.image_count ?? 0 })}</Badge>
              <Badge tone="neutral">{t('li.product.attrs', { n: detailData.attribute_count ?? 0 })}</Badge>
              {safeExternalUrl(detailData.jump_url) && (
                <a className="btn btn-sm" href={safeExternalUrl(detailData.jump_url)} target="_blank"
                   rel="noopener noreferrer">{t('li.product.open')}</a>
              )}
            </Row>
            {(detailData.attributes ?? []).length > 0 && (
              <Table<{ name?: string; value?: string }>
                rows={detailData.attributes ?? []}
                rowKey={(r, i) => String(r.name ?? i)}
                columns={[
                  { key: 'name', label: t('li.product.col.name'), width: 140, shrink: true },
                  { key: 'value', label: t('li.product.col.value'), clip: 60 },
                ]}
              />
            )}
            <div className="grid tight" style={{ marginTop: 8 }}>
              {(detailData.images ?? []).slice(0, 12).map((u, i) => (
                <img key={i} src={u} alt="" referrerPolicy="no-referrer" loading="lazy"
                     style={{ width: '100%', borderRadius: 6, border: '1px solid var(--line)' }} />
              ))}
            </div>
          </>
        )}
      </Modal>

      <Modal
        open={!!sendUser}
        title={t('liveStd.k0102', { v0: sendUser?.nickname || sendUser?.user_id || '' })}
        onClose={() => setSendUser(null)}
        width={560}
      >
        <Field label={t('liveStd.k0101')} hint={t('liveStd.k0100')}>
          <Textarea
            value={sendText}
            onChange={setSendText}
            rows={4}
            placeholder={t('liveStd.k0099')}
          />
        </Field>
        <Toggle
          checked={sendDry}
          onChange={setSendDry}
          label={sendDry ? t('liveStd.k0098') : t('liveStd.k0097')}
          hint={sendDry ? t('liveStd.k0096') : t('liveStd.k0095')}
        />
        {sendOne.error && <ErrorBox error={sendOne.error} />}
        {sendOne.result && (
          <pre style={{
            maxHeight: 220, overflow: 'auto', fontSize: 11,
            whiteSpace: 'pre-wrap', wordBreak: 'break-all',
          }}>
            {JSON.stringify(sendOne.result, null, 2).slice(0, 2000)}
          </pre>
        )}
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <Button onClick={() => setSendUser(null)}>{t('liveStd.k0040')}</Button>
          <Button
            kind={sendDry ? 'primary' : 'danger'}
            busy={sendOne.busy}
            disabled={!sendText.trim()}
            onClick={() => void sendOne.run(sendDry)}
          >
            {sendDry ? t('liveStd.k0094') : t('liveStd.k0093')}
          </Button>
        </div>
      </Modal>
    </Card>
  )
}