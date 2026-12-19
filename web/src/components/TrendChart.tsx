// 手写 SVG 折线图。不引图表库: 这里只需要一条线 + 少量刻度, 依赖越少越不容易炸。
import { t, useLang } from '../i18n'
import { Empty, fmtNum } from './ui'

export interface TrendPoint {
  /** 时间轴标签, 内部会裁短后渲染 */
  t: string
  /** null = 该桶没有采样, 折线断开而不是补 0 */
  value: number | null
}

const W = 760
const PAD = { l: 54, r: 16, t: 14, b: 26 }

function shortLabel(t: string): string {
  const s = String(t ?? '').replace('T', ' ')
  return s.length > 11 ? s.slice(5, 16) : s
}

function finite(v: number | null | undefined): v is number {
  return typeof v === 'number' && Number.isFinite(v)
}

export default function TrendChart(props: {
  points: TrendPoint[]
  height?: number
  unit?: string
  emptyLabel?: string
}) {
  useLang()
  const height = props.height ?? 190
  const pts = props.points
  const nums = pts.map((p) => p.value).filter(finite)
  if (!pts.length || !nums.length) {
    return (
      <Empty
        label={props.emptyLabel ?? t('opsEx.trend.empty')}
        hint={pts.length ? t('opsEx.trend.noSample') : undefined}
      />
    )
  }

  // min-max 归一化: 数值跨度可以极大 (10 ~ 1e7), 直接画会压成一条直线。
  let lo = Math.min(...nums)
  let hi = Math.max(...nums)
  if (lo === hi) {
    // 全 0 / 单点 / 全等值: 给一个人造跨度, 否则除零。
    const pad = Math.abs(lo) > 0 ? Math.abs(lo) * 0.1 : 1
    lo -= pad
    hi += pad
  }
  const span = hi - lo
  const plotW = W - PAD.l - PAD.r
  const plotH = height - PAD.t - PAD.b
  const x = (i: number) => PAD.l + (pts.length > 1 ? (i * plotW) / (pts.length - 1) : plotW / 2)
  const y = (v: number) => PAD.t + plotH - ((v - lo) / span) * plotH

  // 断点分段: null 处不连线, 也不把两边连成一条误导性的直线。
  const runs: { i: number; v: number }[][] = []
  let cur: { i: number; v: number }[] = []
  pts.forEach((p, i) => {
    if (finite(p.value)) {
      cur.push({ i, v: p.value })
    } else if (cur.length) {
      runs.push(cur)
      cur = []
    }
  })
  if (cur.length) runs.push(cur)

  const linePath = runs
    .map((r) => r.map((p, k) => `${k ? 'L' : 'M'}${x(p.i).toFixed(1)},${y(p.v).toFixed(1)}`).join(' '))
    .join(' ')
  const areaPath = runs
    .filter((r) => r.length > 1)
    .map(
      (r) =>
        `M${x(r[0].i).toFixed(1)},${(PAD.t + plotH).toFixed(1)} ` +
        r.map((p) => `L${x(p.i).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ') +
        ` L${x(r[r.length - 1].i).toFixed(1)},${(PAD.t + plotH).toFixed(1)} Z`,
    )
    .join(' ')

  // 时间轴标签: 沿轴均匀稀疏取点 (最多 6 个), 点少时全画, 避免互相压字。
  const labelStep = Math.max(1, Math.ceil(pts.length / 6))
  const idxs: number[] = []
  for (let i = 0; i < pts.length; i += labelStep) idxs.push(i)
  const lastIdx = pts.length - 1
  if (idxs[idxs.length - 1] !== lastIdx) {
    // 末尾太近就顶掉最后一个网格标签, 保证最末日期可见且不重叠。
    if (lastIdx - idxs[idxs.length - 1] >= labelStep) idxs.push(lastIdx)
    else idxs[idxs.length - 1] = lastIdx
  }
  const last = runs.length ? runs[runs.length - 1][runs[runs.length - 1].length - 1] : null
  const unit = props.unit ?? ''

  return (
    <svg
      viewBox={`0 0 ${W} ${height}`}
      width="100%"
      height={height}
      role="img"
      aria-label={t('trend.aria')}
      style={{ display: 'block' }}
    >
      {[0, 0.25, 0.5, 0.75, 1].map((f) => {
        const gy = PAD.t + plotH - f * plotH
        const gv = lo + f * span
        return (
          <g key={f}>
            <line x1={PAD.l} y1={gy} x2={W - PAD.r} y2={gy} stroke="var(--line)" strokeWidth={1} />
            <text x={PAD.l - 7} y={gy + 3.5} textAnchor="end" fontSize={10} fill="var(--fg3)">
              {fmtNum(Math.round(gv * 100) / 100)}
            </text>
          </g>
        )
      })}
      {lo < 0 && hi > 0 && (
        <line
          x1={PAD.l}
          y1={y(0)}
          x2={W - PAD.r}
          y2={y(0)}
          stroke="var(--fg3)"
          strokeDasharray="3 3"
        />
      )}
      {areaPath && <path d={areaPath} fill="var(--accent)" opacity={0.12} />}
      {linePath && <path d={linePath} fill="none" stroke="var(--accent)" strokeWidth={1.6} />}
      {runs.map((r, ri) =>
        r.length === 1 ? (
          <circle key={`s${ri}`} cx={x(r[0].i)} cy={y(r[0].v)} r={2.4} fill="var(--accent)">
            <title>{`${shortLabel(pts[r[0].i].t)}: ${fmtNum(r[0].v)}${unit}`}</title>
          </circle>
        ) : null,
      )}
      {last && (
        <circle cx={x(last.i)} cy={y(last.v)} r={3} fill="var(--accent)">
          <title>{`${shortLabel(pts[last.i].t)}: ${fmtNum(last.v)}${unit}`}</title>
        </circle>
      )}
      {idxs.map((i) => (
        <text
          key={i}
          x={x(i)}
          y={height - 7}
          textAnchor={i === 0 ? 'start' : i === pts.length - 1 ? 'end' : 'middle'}
          fontSize={10}
          fill="var(--fg3)"
        >
          {shortLabel(pts[i].t)}
        </text>
      ))}
    </svg>
  )
}