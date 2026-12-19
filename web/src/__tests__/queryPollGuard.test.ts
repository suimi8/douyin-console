import { shouldPollQuery, shouldTriggerResumeFetch } from '../lib/queryPollGuard'

function assert(cond: unknown, msg: string): void {
  if (!cond) throw new Error(`queryPollGuard: ${msg}`)
}

export function checkQueryPollGuardCases(): number {
  let passed = 0

  assert(
    shouldPollQuery({ intervalMs: 8000, enabled: true, active: true }) === true,
    '可见态且 enabled 时允许定时轮询',
  )
  passed += 1

  assert(
    shouldPollQuery({ intervalMs: 8000, enabled: true, active: false }) === false,
    '隐藏态默认冻结被动轮询',
  )
  passed += 1

  assert(
    shouldPollQuery({
      intervalMs: 8000,
      enabled: true,
      active: false,
      keepPollingWhenHidden: true,
    }) === true,
    '显式 keepPollingWhenHidden=true 时允许隐藏态继续轮询',
  )
  passed += 1

  assert(
    shouldPollQuery({ intervalMs: 0, enabled: true, active: true }) === false &&
      shouldPollQuery({ intervalMs: 8000, enabled: false, active: true }) === false,
    'intervalMs<=0 或 enabled=false 时不轮询',
  )
  passed += 1

  assert(
    shouldTriggerResumeFetch({
      wasActive: false,
      active: true,
      intervalMs: 8000,
      enabled: true,
      inFlight: false,
      lastFetchAt: 1000,
      now: 2000,
    }) === true,
    '隐藏切回可见且非在途/超出冷却期时应触发补刷',
  )
  passed += 1

  assert(
    shouldTriggerResumeFetch({
      wasActive: false,
      active: true,
      intervalMs: 8000,
      enabled: true,
      inFlight: true,
      lastFetchAt: 1000,
      now: 2000,
    }) === false,
    '已有在途请求时切回可见不重复触发',
  )
  passed += 1

  assert(
    shouldTriggerResumeFetch({
      wasActive: false,
      active: true,
      intervalMs: 8000,
      enabled: true,
      inFlight: false,
      lastFetchAt: 1850,
      now: 2000,
    }) === false,
    '冷却期内切回可见不重复触发',
  )
  passed += 1

  assert(
    shouldTriggerResumeFetch({
      wasActive: false,
      active: true,
      intervalMs: 8000,
      enabled: true,
      keepPollingWhenHidden: true,
      inFlight: false,
      lastFetchAt: 0,
      now: 5000,
    }) === false,
    'keepPollingWhenHidden=true 时无需额外切回补刷',
  )
  passed += 1

  return passed
}
