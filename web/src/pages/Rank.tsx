import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { t , useLang } from '../i18n'
import {
  Async,
  Badge,
  Button,
  Card,
  Field,
  Input,
  Page,
  Select,
  Stack,
  StatRow,
  StatTile,
  Table,
} from '../components/ui'
import { ExportButton } from '../components/ExportButton'

interface RankRow {
  room_id?: string
  title?: string
  anchor_name?: string
  online_peak?: number
  online_avg?: number
  danmaku?: number
  speech?: number
  gift_diamond?: number
}


interface OfficialRank {
  rank?: number
  nickname?: string
  user_id?: string
  sec_uid?: string
  score?: number
  delta?: number
  avatar?: string
  pay_level?: number
  fans_level?: number
  is_following?: number | boolean
  is_follower?: number | boolean
}

export default function Rank() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const navigate = useNavigate()
  const { activeAccountId: accountId } = useAccount()
  const scope = accountId ? { account_id: accountId } : undefined
  const [minutes, setMinutes] = useState('60')
  const [roomId, setRoomId] = useState('')
  /** 实时开关 (任务 6): 开 = 自动轮询; 关 = 手动 */
  const [live, setLive] = useState(false)
  const [rankType, setRankType] = useState('30')
  const roomsQ = useQuery(
    () =>
      api.get<{ rooms?: { room_id: string; title?: string | null; status?: number | null }[] }>(
        '/api/collector/rooms',
      ),
    [accountId],
    { intervalMs: 30000 },
  )
  const rooms = roomsQ.data?.rooms ?? []
  // 没选房间时自动选一个在播的 (官方榜 anchor_id 需要采集器抓到过房间信息)
  const liveRoom = rooms.find((r) => r.status === 2)?.room_id
  const anyRoom = rooms[0]?.room_id || ''
  useEffect(() => {
    if (!roomId && (liveRoom || anyRoom)) setRoomId(liveRoom || anyRoom)
  }, [roomId, liveRoom, anyRoom])
  const q = useQuery(
    () => api.get<{ rooms?: RankRow[]; count?: number }>('/api/rank/cross_room', {
      minutes: Number(minutes) || 60,
      limit: 100,
      ...scope,
    }),
    [minutes, accountId],
    { intervalMs: live ? 10000 : 60000 },
  )
  const rows = q.data?.rooms || []
  const isAudience = ['30', '18', '22', '34'].includes(rankType)
  const officialQ = useQuery(
    () =>
      api.get<{
        count?: number
        ok?: boolean
        status_code?: number
        ranks?: OfficialRank[]
        owner_rank?: { rank?: number; nickname?: string; score?: number } | null
        masked?: boolean
        masked_count?: number
        score_is_stub?: boolean
      }>('/api/rank/room', { room_id: roomId.trim(), rank_type: rankType, ...scope }),
    [roomId, rankType, accountId],
    { enabled: !!roomId.trim(), intervalMs: live ? 30000 : 0 },
  )
  const totalOnline = rows.reduce((a, r) => a + (r.online_peak || 0), 0)
  const totalDanmaku = rows.reduce((a, r) => a + (r.danmaku || 0), 0)
  const totalGift = rows.reduce((a, r) => a + (r.gift_diamond || 0), 0)


  return (
    <Page title={t('rank.title')} desc={t('rank.desc')}>
      <Stack>
      <Card
        title={t('rank.sum.title')}
        subtitle={t('rank.sum.subtitle', { n: minutes, rooms: rows.length })}
        actions={
          <div className="hstack">
            <div style={{ width: 130 }}>
              <Select
                value={minutes}
                onChange={setMinutes}
                options={[
                  { value: '15', label: t('rank.min.15') },
                  { value: '60', label: t('rank.min.60') },
                  { value: '360', label: t('rank.min.360') },
                  { value: '1440', label: t('rank.min.1440') },
                ]}
              />
            </div>
            <ExportButton kind="analytics" label={t('rank.export')} />
            <Button size="sm" kind="ghost" onClick={() => navigate('/analytics')}>
              {t('nav.analytics')}
            </Button>
          </div>
        }
      >
        <StatRow min={160}>
          <StatTile label={t('rank.k.rooms')} value={rows.length} />
          <StatTile label={t('rank.k.online_sum')} value={totalOnline} />
          <StatTile label={t('rank.k.danmaku_sum')} value={totalDanmaku} />
          <StatTile label={t('rank.k.gift_sum')} value={totalGift} />
        </StatRow>
      </Card>

      <Card
        title={t('rank.table.title')}
        subtitle={t('rank.table.subtitle')}
      >
        <div className="muted hint" style={{ fontSize: 12, marginBottom: 8 }}>
          {t('rank.explain.sum')}
        </div>
        <div className="hstack" style={{ marginBottom: 8 }}>
          <Button size="sm" kind={live ? 'ghost' : 'primary'} onClick={() => setLive((v) => !v)} title={t('rank.live.hint')}>
            {live ? `${t('rank.live.btn')} · ${t('rank.live.on')}` : t('rank.live.btn')}
          </Button>
        </div>
        <Async loading={q.loading} error={q.error} data={q.data} onRetry={q.reload}>
          {(d) => {
            const list = d.rooms || []
            return (
              <Table
                rows={list}
                empty={t('rank.table.empty')}
                rowKey={(r) => String(r.room_id)}
                columns={[
                  {
                    key: 'rank',
                    label: '#',
                    width: 48,
                    shrink: true,
                    render: (_r, i) => <Badge tone={i < 3 ? 'warn' : 'neutral'}>{i + 1}</Badge>,
                  },
                  {
                    key: 'room_id',
                    label: t('rank.table.col.room'),
                    width: 160,
                    shrink: true,
                    render: (r) => <span className="clamp-1"><code className="mono">{r.room_id}</code></span>,
                  },
                  {
                    key: 'title',
                    label: t('rank.table.col.title'),
                    render: (r) => <span className="clamp-1">{r.title || '—'}</span>,
                  },
                  {
                    key: 'anchor',
                    label: t('rank.table.col.anchor'),
                    width: 150,
                    render: (r) => <span className="clamp-1">{r.anchor_name || '—'}</span>,
                  },
                  {
                    key: 'peak',
                    label: t('rank.table.col.peak'),
                    width: 96,
                    shrink: true,
                    num: true,
                    render: (r) => r.online_peak ?? '—',
                  },
                  {
                    key: 'avg',
                    label: t('rank.table.col.avg'),
                    width: 96,
                    shrink: true,
                    num: true,
                    render: (r) => r.online_avg ?? '—',
                  },
                  {
                    key: 'dm',
                    label: t('rank.table.col.danmaku'),
                    width: 80,
                    shrink: true,
                    num: true,
                    render: (r) => r.danmaku ?? 0,
                  },
                  {
                    key: 'gift',
                    label: t('rank.table.col.gift'),
                    width: 96,
                    shrink: true,
                    num: true,
                    render: (r) => r.gift_diamond ?? 0,
                  },
                ]}
              />
            )
          }}
        </Async>
      </Card>

      <Card
        title={t('rank.official.title')}
        subtitle={t('rank.official.subtitle')}
      >
        <div className="muted hint" style={{ fontSize: 12, marginBottom: 8 }}>
          {t('rank.explain.official')}
        </div>
        <div className="hstack">
          <div style={{ flex: '1 1 280px', minWidth: 220 }}>
            <Field label={t('rank.official.room')}>
              <Select
                value={roomId}
                onChange={setRoomId}
                options={
                  rooms.length
                    ? rooms.map((r) => ({ value: r.room_id, label: `${r.title || r.room_id}`.trim() }))
                    : [{ value: roomId, label: roomId || t('rank.official.no_rooms') }]
                }
              />
            </Field>
            <Field label={t('pageUi.roomId')}>
              <Input value={roomId} onChange={setRoomId} placeholder="7697805956037544754" />
            </Field>
          </div>
          <div style={{ flex: '0 1 240px', minWidth: 180 }}>
            <Field label={t('rank.official.type')}>
              <Select
                value={rankType}
                onChange={setRankType}
                options={[
                  { value: '30', label: t('rank.official.t30') },
                  { value: '34', label: t('rank.official.t34') },
                  { value: '22', label: t('rank.official.t22') },
                  { value: '18', label: t('rank.official.t18') },
                  { value: 'hour', label: t('rank.official.thour') },
                  { value: 'popularity', label: t('rank.official.tpop') },
                  { value: 'linkmic', label: t('rank.official.tlinkmic') },
                ]}
              />
            </Field>
          </div>
          <div style={{ marginTop: 22 }}>
            <Button
              size="sm"
              kind={live ? 'ghost' : undefined}
              onClick={() => setLive((v) => !v)}
              title={t('rank.live.hint')}
            >
              {live ? `${t('rank.live.btn')} · 30s` : t('rank.live.btn')}
            </Button>
            <Button size="sm" disabled={!roomId.trim()} onClick={officialQ.reload}>
              {t('rank.official.refresh')}
            </Button>
          </div>
        </div>
        {/* anchor_id 由采集器自动补齐：本机采样过该房间即可直接出榜 */}
        {!rooms.some((r) => r.room_id === roomId) && roomId.trim() ? (
          <div className="muted hint" style={{ fontSize: 11.5, marginTop: 4 }}>
            {t('rank.official.unknown_room')}
          </div>
        ) : null}
        {officialQ.data?.masked && officialQ.data.masked_count ? (
          <div className="muted hint" style={{ fontSize: 11.5, marginTop: 4 }}>
            {t('rank.official.masked_note', { n: officialQ.data.masked_count })}
          </div>
        ) : null}
        {officialQ.data?.score_is_stub && isAudience ? (
          <div className="muted hint" style={{ fontSize: 11.5, marginTop: 4 }}>
            {t('rank.official.stub_note')}
          </div>
        ) : null}
        <Async
          loading={officialQ.loading}
          error={officialQ.error}
          data={officialQ.data}
          onRetry={officialQ.reload}
        >
          {(d) => {
            const list = d.ranks || []
            if (!list.length)
              return (
                <div className="muted hint">
                  {t('rank.official.empty', {
                    ok: String(d.ok),
                    code: String(d.status_code),
                  })}
                </div>
              )
            return (
              <>
                {d.owner_rank ? (
                  <div className="muted hint" style={{ fontSize: 12, marginBottom: 6 }}>
                    {t('rank.official.owner', {
                      rank: d.owner_rank.rank ?? '—',
                      name: d.owner_rank.nickname || '—',
                      score: String(d.owner_rank.score ?? '—'),
                    })}
                  </div>
                ) : null}
                <Table
                  rows={list.slice(0, 80)}
                  rowKey={(r) => String(r.user_id || r.rank)}
                  columns={[
                    { key: 'rank', label: '#', width: 56, shrink: true, num: true, render: (r) => r.rank ?? '—' },
                    ...(isAudience
                      ? []
                      : [
                          {
                            key: 'av',
                            label: '',
                            width: 44,
                            shrink: true,
                            render: (r: OfficialRank) =>
                              r.avatar ? (
                                <img src={r.avatar} alt="" style={{ width: 28, height: 28, borderRadius: 14 }} />
                              ) : null,
                          },
                        ]),
                    {
                      key: 'nick',
                      label: t('rank.official.col.user'),
                      render: (r) => <span className="clamp-1">{r.nickname || r.user_id || '—'}</span>,
                    },
                    ...(isAudience
                      ? [
                          {
                            key: 'pay',
                            label: t('rank.official.col.pay'),
                            width: 92,
                            shrink: true,
                            render: (r: OfficialRank) =>
                              r.pay_level ? <Badge tone="neutral">{t('rank.official.lv', { lv: r.pay_level })}</Badge> : '—',
                          },
                          {
                            key: 'fans',
                            label: t('rank.official.col.fans'),
                            width: 92,
                            shrink: true,
                            render: (r: OfficialRank) =>
                              r.fans_level ? <Badge tone="ok">{t('rank.official.fans', { lv: r.fans_level })}</Badge> : '—',
                          },
                        ]
                      : [
                          {
                            key: 'score',
                            label: t('rank.official.col.score'),
                            width: 100,
                            shrink: true,
                            num: true,
                            render: (r: OfficialRank) => (r.score === null || r.score === undefined ? '—' : String(r.score)),
                          },
                        ]),
                    { key: 'delta', label: t('rank.official.col.delta'), width: 90, shrink: true, num: true, render: (r: OfficialRank) => (r.delta === null || r.delta === undefined ? '—' : String(r.delta)) },
                  ]}
                />
              </>
            )
          }}
        </Async>
      </Card>


      </Stack>
    </Page>
  )
}
