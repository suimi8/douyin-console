/**
 * 统计四态渲染入口（design §2.7）。
 *
 * known          → 数字（沿用调用方 fmt 的万/亿缩写）
 * zero           → 数字 0 + 悬浮「上游返回 0（可能未公开）」
 * unknown        → 「—」+ 悬浮「上游未返回该字段」
 * not_applicable → 「不适用」
 *
 * 纯函数、无请求；后端的 statistics_meta 缺失时调用方按 known 处理，
 * 因此这里绝不能把「缺失」猜成 0。
 */
import { t } from '../i18n'

export type StatState = 'known' | 'zero' | 'unknown' | 'not_applicable'

export interface StatMeta {
  state: StatState
  source?: string
}

const STATES: readonly string[] = ['known', 'zero', 'unknown', 'not_applicable']

function isStatState(v: unknown): v is StatState {
  return typeof v === 'string' && STATES.includes(v)
}

/**
 * 把后端的 statistics_meta 单项归一成 StatMeta。
 * 兼容裸 state 字符串与 { state, source } 两种形态；
 * 认不出来（含字段缺失）返回 null，调用方按 known 渲染，保持旧显示不变。
 */
export function statMetaOf(raw: unknown): StatMeta | null {
  if (isStatState(raw)) return { state: raw }
  if (raw === null || typeof raw !== 'object') return null
  const o: Record<string, unknown> = raw as Record<string, unknown>
  const state = o.state
  if (!isStatState(state)) return null
  const source = o.source
  return typeof source === 'string' ? { state, source } : { state }
}

/**
 * statistics_meta 里五项计数的字段名（P1-09：逐项取 meta，不共用 state）。
 */
export const STAT_FIELDS = {
  play: 'play_count',
  digg: 'digg_count',
  comment: 'comment_count',
  collect: 'collect_count',
  share: 'share_count',
} as const

export type StatKey = keyof typeof STAT_FIELDS

/** 缺项 = 不写键 = 调用方按 known 渲染（旧显示不变）。 */
export type StatMetaBundle = Partial<Record<StatKey, StatMeta>>

/**
 * 把整个 statistics_meta 拆成五项各自的 meta（P1-09）。
 *
 * 新契约：`{play_count: {...}, digg_count: {...}, ...}` —— 逐项归一。
 * 旧契约：整块就是 play_count 的单对象 `{state, source}`（console/stat_meta.py
 * 的既有权宜实现）—— 只归给 play_count，其余四项视为缺失按 known 渲染。
 * 无论哪种形态，五项都不会共用同一个 state。
 */
export function statMetaDictOf(raw: unknown): StatMetaBundle {
  const out: StatMetaBundle = {}
  if (raw === null || typeof raw !== 'object' || Array.isArray(raw)) return out
  const o: Record<string, unknown> = raw as Record<string, unknown>
  const whole = statMetaOf(o)
  if (whole) {
    out.play = whole
    return out
  }
  for (const key of Object.keys(STAT_FIELDS) as StatKey[]) {
    const meta = statMetaOf(o[STAT_FIELDS[key]])
    if (meta) out[key] = meta
  }
  return out
}

/** 唯一渲染入口：四项非适用语义全部收敛到这里。 */
export function fmtStat(
  value: number | null | undefined,
  meta?: StatMeta | null,
  fmt?: (n: number) => string,
): string {
  const state: StatState = meta ? meta.state : 'known'
  if (state === 'not_applicable') return t('parse.stat.not_applicable')
  if (state === 'unknown') return t('parse.stat.unknown')
  if (value === null || value === undefined) return t('parse.stat.unknown')
  const n = Number(value)
  if (!Number.isFinite(n)) return t('parse.stat.unknown')
  return fmt ? fmt(n) : String(n)
}

/** 悬浮提示：zero / unknown 需要解释「0 不等于没数据」。 */
export function statTitle(meta?: StatMeta | null): string {
  if (!meta) return ''
  if (meta.state === 'zero') return t('parse.stat.zero_hint')
  if (meta.state === 'unknown') return t('parse.stat.unknown_hint')
  return ''
}