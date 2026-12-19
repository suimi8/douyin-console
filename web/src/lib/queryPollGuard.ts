export const DEFAULT_RESUME_DEBOUNCE_MS = 80
export const DEFAULT_RESUME_COOLDOWN_MS = 400

export interface QueryPollPolicyInput {
  intervalMs: number
  enabled: boolean
  active: boolean
  keepPollingWhenHidden?: boolean
}

/**
 * 判断 useQuery 是否应维持定时轮询。
 * 隐藏态（KeepAlive 切走或浏览器后台标签页）默认冻结被动轮询，
 * 仅当调用方显式传 keepPollingWhenHidden=true 时允许后台继续轮询。
 */
export function shouldPollQuery(input: QueryPollPolicyInput): boolean {
  if (!Number.isFinite(input.intervalMs) || input.intervalMs <= 0) return false
  if (!input.enabled) return false
  return Boolean(input.keepPollingWhenHidden || input.active)
}

export interface QueryResumeFetchInput {
  wasActive: boolean
  active: boolean
  intervalMs: number
  enabled: boolean
  keepPollingWhenHidden?: boolean
  inFlight: boolean
  lastFetchAt: number
  now: number
  minCooldownMs?: number
}

/**
 * 判断页面从隐藏恢复为可见（false -> true）时是否应立即补刷一次。
 * 正在请求中或刚拉取过（冷却期内）时跳过，防止切换瞬间产生重复请求。
 */
export function shouldTriggerResumeFetch(input: QueryResumeFetchInput): boolean {
  if (input.wasActive || !input.active) return false
  if (!Number.isFinite(input.intervalMs) || input.intervalMs <= 0) return false
  if (!input.enabled || input.keepPollingWhenHidden) return false
  if (input.inFlight) return false
  const cooldown = input.minCooldownMs ?? DEFAULT_RESUME_COOLDOWN_MS
  if (input.lastFetchAt > 0 && input.now - input.lastFetchAt < cooldown) return false
  return true
}
