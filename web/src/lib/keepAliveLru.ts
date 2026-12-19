export const MAX_INACTIVE_PAGES = 10

/**
 * 核心工作台与常驻交互页：永久豁免 LRU 淘汰（严格遵守规则 §6 状态保活红线）。
 */
export const KEEP_ALIVE_PROTECTED_PATHS = new Set<string>([
  '/',
  '/dashboard',
  '/content',
  '/studio',
  '/platform-hub',
  '/interaction',
  '/ai-proxies',
  '/plugins/ai.proxy.hub',
  '/plugins/video.auto.editor',
  '/plugins/growth.outbound.suite',
  '/plugins/douyin.engagement.suite',
  '/plugins/xhs.ops.suite',
  '/plugins/live.ops.suite',
])

export interface ReconcileKeepAliveOptions {
  activeSlotKey: string
  activeSlotScope: string
  mountActive: boolean
  currentScope: string
  maxInactivePages?: number
  protectedPaths?: ReadonlySet<string>
  isPinned?: (path: string) => boolean
}

/**
 * 维护 KeepAlive 页面缓存与 LRU 访问顺序（键序即 LRU -> MRU）。
 * - 淘汰与当前作用域不匹配的账号隔离页；
 * - 将当前访问页提升到 MRU 末尾；
 * - 超过 maxInactivePages 时，仅淘汰最久未访问且未受保护、未钉选的只读页面。
 */
export function reconcileKeepAliveCache(
  prev: Record<string, string>,
  opts: ReconcileKeepAliveOptions,
): Record<string, string> {
  const maxInactive = opts.maxInactivePages ?? MAX_INACTIVE_PAGES
  const protectedPaths = opts.protectedPaths ?? KEEP_ALIVE_PROTECTED_PATHS
  const isPinned = opts.isPinned ?? (() => false)

  const prevEntries = Object.entries(prev)
  const scopedEntries = prevEntries.filter(
    ([, scope]) => scope === 'shared' || scope === opts.currentScope,
  )

  const ordered: Array<[string, string]> = []
  for (const [k, s] of scopedEntries) {
    if (opts.mountActive && k === opts.activeSlotKey) continue
    ordered.push([k, s])
  }
  if (opts.mountActive) {
    ordered.push([opts.activeSlotKey, opts.activeSlotScope])
  }

  let inactiveCount = ordered.reduce(
    (n, [k]) => (k === opts.activeSlotKey ? n : n + 1),
    0,
  )
  if (opts.mountActive && inactiveCount > maxInactive) {
    const kept: Array<[string, string]> = []
    for (const entry of ordered) {
      const [k] = entry
      const canEvict =
        inactiveCount > maxInactive &&
        k !== opts.activeSlotKey &&
        !protectedPaths.has(k) &&
        !isPinned(k)
      if (canEvict) {
        inactiveCount -= 1
        continue
      }
      kept.push(entry)
    }
    ordered.length = 0
    ordered.push(...kept)
  }

  if (
    ordered.length === prevEntries.length &&
    ordered.every(([k, s], i) => prevEntries[i][0] === k && prevEntries[i][1] === s)
  ) {
    return prev
  }
  return Object.fromEntries(ordered)
}
