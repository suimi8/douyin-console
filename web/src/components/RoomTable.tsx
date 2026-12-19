import type { ReactNode } from 'react'
import { t, useLang } from '../i18n'
import { usePermissions } from '../hooks/usePermissions'
import { Badge, Button, Empty, Mono, Table, ago, fmtNum } from './ui'
import type { Tone } from './ui'

// 后端 collector.RoomCollector.public() 的真实形状 (console/collector.py:384)。
// types.ts 里的 Room 是旧假设 (danmaku_count/gift_total 平铺), 实际全在 stats 里。
export interface CollectorRoom {
  room_id: string
  title?: string | null
  anchor_id?: string | null
  anchor_name?: string | null
  lottery_id?: string | null
  cycles?: number
  errors?: number
  last_error?: string | null
  last_ts?: number | null
  uptime_s?: number | null
  stopping?: boolean
  /** 房间开播状态: 2=直播中, 4=已下播, null=还没抓到。 */
  status?: number | null
  /** 连续 3 轮未开播, 采集器会自动停采。 */
  offline?: boolean
  /** 后端 health(): ok / degraded / down。旧后端没有该字段时按状态兜底。 */
  health?: 'ok' | 'degraded' | 'down'
  /** 连续「整轮没有有效数据」的次数。 */
  consecutive_errors?: number
  /** 本房间被自愈/异常重启的次数。 */
  restarts?: number
  /** 最近一次拿到有效数据的时刻 (epoch 秒)。 */
  last_ok_ts?: number | null
  stats?: { danmaku?: number; gifts?: number; samples?: number; ranks?: number; lottery?: number; errors?: number }
}

export function roomStat(r: CollectorRoom, key: 'danmaku' | 'gifts' | 'samples'): number {
  const v = r.stats?.[key]
  return typeof v === 'number' && Number.isFinite(v) ? v : 0
}

/** 直播状态。以 status 为准; offline=true 说明后端已判定下播, 优先展示。 */
export function roomState(r: CollectorRoom): { text: string; tone: Tone } {
  if (r.offline) return { text: t('rooms.status.offline'), tone: 'neutral' }
  if (r.status === 2) return { text: t('rooms.status.live'), tone: 'ok' }
  if (r.status === 4) return { text: t('rooms.status.offline'), tone: 'neutral' }
  return { text: t('rooms.status.unknown'), tone: 'neutral' }
}

/**
 * 采集健康度。后端 collector.RoomCollector.health() 直接给 ok/degraded/down;
 * 旧后端没有该字段时按 offline/status 兜底, 避免整列空白。
 */
export function roomHealth(r: CollectorRoom): { text: string; tone: Tone } {
  if (r.health === 'down') return { text: t('rooms.health.down_short'), tone: 'bad' }
  if (r.health === 'degraded') return { text: t('rooms.health.degraded_short'), tone: 'warn' }
  if (r.health === 'ok') return { text: t('rooms.health.ok_short'), tone: 'ok' }
  return r.offline
    ? { text: t('rooms.health.down_short'), tone: 'bad' }
    : { text: t('rooms.health.ok_short'), tone: 'ok' }
}

/** 健康列的悬浮说明: 连续失败 / 重启次数, 没有就返回 undefined。 */
function healthHint(r: CollectorRoom): string | undefined {
  const parts: string[] = []
  if (r.consecutive_errors)
    parts.push(`${t('rooms.health.err')} ${r.consecutive_errors}`)
  if (r.restarts) parts.push(`${t('rooms.health.restart')} ${r.restarts}`)
  if (r.last_ok_ts) parts.push(`${t('rooms.health.last_ok')} ${ago(r.last_ok_ts)}`)
  return parts.length ? parts.join(' · ') : undefined
}

/** 已下播的行整体调淡 (Table 不支持行级样式, 只能逐单元格包一层)。 */
function dim(r: CollectorRoom, node: ReactNode): ReactNode {
  if (!r.offline) return node
  return <span style={{ opacity: 0.5 }}>{node}</span>
}

export default function RoomTable(props: {
  rooms: CollectorRoom[]
  onDelete?: (room: CollectorRoom) => void
  onSelect?: (room: CollectorRoom) => void
  emptyLabel?: string
  /** 录像状态: room_id -> 是否正在录 */
  recMap?: Record<string, boolean>
  recBusy?: boolean
  onToggleRecord?: (room: CollectorRoom) => void
}) {
  useLang()
  const { can } = usePermissions()
  const canRecord = can('live_record')

  return (
    <Table<CollectorRoom>
      rows={props.rooms}
      rowKey={(r) => r.room_id}
      onRowClick={props.onSelect}
      empty={
        <Empty
          label={props.emptyLabel ?? t('rooms.empty')}
          hint={t('rooms.empty.hint')}
        />
      }
      columns={[
        {
          key: 'room_id',
          label: t('rooms.col.room'),
          width: 150,
          shrink: true,
          clip: 19,
          render: (r) =>
            dim(
              r,
              // Mono 自带 word-break, 19 位 room_id 会被折成两行; 外面套一层单行省略。
              <span className="clamp-1">
                <Mono title={r.room_id}>{r.room_id}</Mono>
              </span>,
            ),
        },
        {
          key: 'title',
          label: t('rooms.col.title'),
          // 标题是最长的一列, 允许两行, 不参与挤压。
          render: (r) => (
            <span className="clamp-2">{dim(r, r.title || <span className="muted">{t('rooms.na')}</span>)}</span>
          ),
        },
        {
          key: 'anchor',
          label: t('rooms.col.anchor'),
          width: 150,
          shrink: true,
          clip: 16,
          render: (r) => (
            <span className="clamp-1">{dim(r, r.anchor_name || <span className="muted">{t('rooms.na')}</span>)}</span>
          ),
        },
        {
          key: 'status',
          label: t('rooms.col.status'),
          width: 92,
          shrink: true,
          render: (r) => {
            const s = roomState(r)
            return <Badge tone={s.tone}>{s.text}</Badge>
          },
        },
        {
          key: 'health',
          label: t('rooms.col.health'),
          width: 84,
          shrink: true,
          render: (r) => {
            const h = roomHealth(r)
            const hint = healthHint(r)
            return (
              <span title={hint}>
                <Badge tone={h.tone}>{h.text}</Badge>
              </span>
            )
          },
        },
        {
          key: 'danmaku',
          label: t('rooms.col.danmaku'),
          width: 80,
          shrink: true,
          num: true,
          render: (r) => dim(r, <span className="num">{fmtNum(roomStat(r, 'danmaku'))}</span>),
        },
        {
          key: 'gifts',
          label: t('rooms.col.gift'),
          width: 80,
          shrink: true,
          num: true,
          render: (r) => dim(r, <span className="num">{fmtNum(roomStat(r, 'gifts'))}</span>),
        },
        {
          key: 'last_error',
          label: t('rooms.col.last_error'),
          shrink: true,
          clip: 24,
          render: (r) =>
            dim(
              r,
              r.last_error ? (
                <span className="clamp-1" style={{ color: 'var(--bad)' }} title={r.last_error}>
                  {r.last_error}
                </span>
              ) : r.errors ? (
                <span className="muted clamp-1">{t('liveStd.k0022')} {r.errors} {t('liveStd.k0021')}</span>
              ) : (
                <span className="muted">—</span>
              ),
            ),
        },
        {
          key: 'last_ts',
          label: t('rooms.col.updated'),
          width: 96,
          shrink: true,
          render: (r) => dim(r, <span className="muted">{ago(r.last_ts)}</span>),
        },
        ...(props.onToggleRecord && canRecord
          ? [
              {
                key: 'record',
                label: t('liveStd.k0020'),
                width: 84,
                shrink: true,
                render: (r: CollectorRoom) => {
                  const on = !!props.recMap?.[r.room_id]
                  return (
                    <span onClick={(e) => e.stopPropagation()}>
                      <Button
                        size="sm"
                        kind={on ? 'danger' : 'ghost'}
                        busy={props.recBusy}
                        title={`${on ? t('liveStd.k0019') : t('liveStd.k0018')} ${r.room_id}`}
                        onClick={() => props.onToggleRecord?.(r)}
                      >
                        {on ? t('liveStd.k0017') : t('liveStd.k0016')}
                      </Button>
                    </span>
                  )
                },
              },
            ]
          : []),
        ...(props.onDelete
          ? [
              {
                key: 'ops',
                label: '',
                width: 64,
                shrink: true,
                render: (r: CollectorRoom) => (
                  // 行本身可点击, 这里要拦一下冒泡, 否则删房间会顺手选中它。
                  <span onClick={(e) => e.stopPropagation()}>
                    <Button
                      size="sm"
                      kind="danger"
                      title={`${t('rooms.stop')} ${r.room_id}`}
                      onClick={() => props.onDelete!(r)}
                    >
                      {t('rooms.stop')}
                    </Button>
                  </span>
                ),
              },
            ]
          : []),
      ]}
    />
  )
}
