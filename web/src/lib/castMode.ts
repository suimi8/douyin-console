/**
 * 推流专用页（whale_cast）的无副作用常量与纯函数。
 *
 * 约束（T-P1-1 / T-P2-1）：
 * - 零 React、零网络、零 `localStorage` 之外的宿主依赖（读写异常一律吞掉）；
 * - 缩放不取整、不读像素比、不做 DPR 修正（design §2.5.3）；
 * - 路径白名单只有一处：`CAST_PATH`（R-A7），其余源码不得出现该字面量。
 */

/** 唯一白名单路径（归一化后比较，大小写敏感）。 */
export const CAST_PATH = '/live/whale-cast'

/** 设计稿固定画布（ADR-C：`transform: scale` 舞台）。 */
export const DESIGN_W = 1080
export const DESIGN_H = 1920

/** 探测退避序列（D-1 裁决：末项 17000 使 10 分钟请求量 ≤40）。 */
export const BACKOFF_MS = [1000, 2000, 4000, 8000, 17000] as const
/** 连续失败达到该次数转入 `manual`（60 s/次低频探测）。 */
export const MAX_ATTEMPTS = 12
/** `manual` 期探测间隔。 */
export const MANUAL_PROBE_MS = 60000
/** 画面重载最小间隔与连续上限（超限转 `manual`，画面不卸载）。 */
export const RELOAD_MIN_MS = 30000
export const RELOAD_MAX = 5
/** 状态事件环形缓冲容量。 */
export const RING_CAPACITY = 200
/** 单次 health 探测超时。 */
export const PROBE_TIMEOUT_MS = 400
/** 顶部热区高度（设计稿 px，随 `scale` 换算；视口下限见 cast 页）。 */
export const HOTZONE_PX = 120
/** iframe `onLoad` 缺失判定阈值。 */
export const FRAME_WAIT_MS = 10000
/** `probing` 期间提示延迟出现，避免一闪而过。 */
export const TIP_DELAY_MS = 300

/** 背景模式：`whale_page` 显示 iframe，其余为纯色（ADR-E）。 */
export type CastBg = 'whale_page' | 'green' | 'blue' | 'black' | 'white'
export type CastPhase = 'probing' | 'ready' | 'retrying' | 'manual'
export type CastFault = 'frame_blocked' | 'timeout'

/** 控制条上可选背景顺序（与 i18n `cast.bg.*` 一一对应）。 */
export const BG_OPTIONS: readonly CastBg[] = ['whale_page', 'green', 'blue', 'black', 'white']

/** 5 个背景色（绿幕/蓝幕取色度键标准值）。 */
export const BG_COLORS: Record<CastBg, string> = {
  whale_page: '#000000',
  green: '#00FF00',
  blue: '#0000FF',
  black: '#000000',
  white: '#FFFFFF',
}

export type FitRect = {
  scale: number
  left: number
  top: number
  width: number
  height: number
}

const FALLBACK_FIT: FitRect = {
  scale: 1,
  left: 0,
  top: 0,
  width: DESIGN_W,
  height: DESIGN_H,
}

/**
 * 等比铺满（design §2.5.1）：`scale = min(vw/W0, vh/H0)`，居中留白。
 * 脏输入（非有限、≤0）退化为 1:1，不抛错。
 */
export function computeFit(vw: number, vh: number): FitRect {
  if (!Number.isFinite(vw) || !Number.isFinite(vh) || vw <= 0 || vh <= 0) return FALLBACK_FIT
  const scale = Math.min(vw / DESIGN_W, vh / DESIGN_H)
  const width = DESIGN_W * scale
  const height = DESIGN_H * scale
  return { scale, left: (vw - width) / 2, top: (vh - height) / 2, width, height }
}

/** 归一化：剥 `#`、去查询串、去首尾斜杠；非字符串一律为空串。 */
function normalizePath(raw: string): string {
  if (typeof raw !== 'string' || !raw) return ''
  let s = raw
  if (s.startsWith('#')) s = s.replace(/^#+/, '')
  const cut = s.search(/[?#]/)
  if (cut >= 0) s = s.slice(0, cut)
  return s.replace(/^\/+/, '').replace(/\/+$/, '')
}

const CAST_KEY = normalizePath(CAST_PATH)

/**
 * 入口判定：`#/live/whale-cast`、`/live/whale-cast` 为真；
 * 大小写不同或空输入为假（等价"未知路径兜底"）。
 */
export function isCastEntry(pathname: string, hash = ''): boolean {
  const fromPath = normalizePath(pathname)
  const fromHash = normalizePath(hash)
  return fromPath === CAST_KEY || fromHash === CAST_KEY
}

/** 页面偏好（只含展示项，永不写入 token / URL / 房间号）。 */
export type CastPrefs = {
  bg: CastBg
  idleHideSec: number
  lockClean: boolean
}

const PREFS_KEY = 'console.whale_cast.prefs'
const DEFAULT_PREFS: CastPrefs = { bg: 'whale_page', idleHideSec: 2, lockClean: false }

function isBg(v: unknown): v is CastBg {
  return typeof v === 'string' && (BG_OPTIONS as readonly string[]).includes(v)
}

/** 任意输入窄化为合法偏好；`localStorage` 异常静默回退默认值。 */
export function loadPrefs(): CastPrefs {
  let raw: string | null = null
  try {
    raw = window.localStorage.getItem(PREFS_KEY)
  } catch {
    return { ...DEFAULT_PREFS }
  }
  if (!raw) return { ...DEFAULT_PREFS }
  let obj: unknown = null
  try {
    obj = JSON.parse(raw)
  } catch {
    return { ...DEFAULT_PREFS }
  }
  const src = obj && typeof obj === 'object' ? (obj as Record<string, unknown>) : {}
  const idle = src.idleHideSec
  const idleHideSec =
    typeof idle === 'number' && Number.isFinite(idle)
      ? Math.min(10, Math.max(1, Math.trunc(idle)))
      : DEFAULT_PREFS.idleHideSec
  return {
    bg: isBg(src.bg) ? src.bg : DEFAULT_PREFS.bg,
    idleHideSec,
    lockClean: src.lockClean === true,
  }
}

/** 只按白名单字段落盘；写失败（隐私模式/配额满）静默。 */
export function savePrefs(p: CastPrefs): void {
  const payload: CastPrefs = {
    bg: isBg(p.bg) ? p.bg : DEFAULT_PREFS.bg,
    idleHideSec: Math.min(10, Math.max(1, Math.trunc(p.idleHideSec || DEFAULT_PREFS.idleHideSec))),
    lockClean: p.lockClean === true,
  }
  try {
    window.localStorage.setItem(PREFS_KEY, JSON.stringify(payload))
  } catch {
    /* 存储不可用时保持内存态，不打断推流画面 */
  }
}