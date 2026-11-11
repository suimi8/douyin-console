/**
 * 推流画面控制契约：推流页只读、控制台只写。
 *
 * 状态源为 `/api/live_cast/*`，全部经 `X-Console-Token` 鉴权；
 * 轮询由调用方 `setTimeout` 链驱动（无 `setInterval`）。
 */
import { getConsoleToken } from '../api'
import type { CastBg } from './castMode'

export type CastControl = {
  bg: CastBg
  lock_clean: boolean
  idle_hide_sec: number
  reload_seq: number
}

export const CAST_CONTROL_POLL_MS = 2000

export const DEFAULT_CONTROL: CastControl = {
  bg: 'whale_page',
  lock_clean: false,
  idle_hide_sec: 2,
  reload_seq: 0,
}

const BGS: readonly string[] = ['whale_page', 'green', 'blue', 'black', 'white']

function narrow(raw: unknown): CastControl | null {
  if (!raw || typeof raw !== 'object') return null
  const src = raw as Record<string, unknown>
  const bg = typeof src.bg === 'string' && BGS.includes(src.bg) ? (src.bg as CastBg) : DEFAULT_CONTROL.bg
  const idle = typeof src.idle_hide_sec === 'number' && Number.isFinite(src.idle_hide_sec)
    ? Math.min(10, Math.max(1, Math.trunc(src.idle_hide_sec)))
    : DEFAULT_CONTROL.idle_hide_sec
  const seq = typeof src.reload_seq === 'number' && Number.isFinite(src.reload_seq)
    ? Math.trunc(src.reload_seq)
    : DEFAULT_CONTROL.reload_seq
  return {
    bg,
    lock_clean: src.lock_clean === true,
    idle_hide_sec: idle,
    reload_seq: seq,
  }
}

function headers(): Record<string, string> {
  const token = getConsoleToken()
  const base: Record<string, string> = { 'Content-Type': 'application/json' }
  return token ? { ...base, 'X-Console-Token': token } : base
}

/** 读取画面控制状态；失败返回 `null`（调用方保留上一帧）。 */
export async function fetchCastControl(signal?: AbortSignal): Promise<CastControl | null> {
  try {
    const res = await fetch('/api/live_cast/state', { headers: headers(), signal })
    if (!res.ok) return null
    return narrow(await res.json())
  } catch {
    return null
  }
}

/** 写入部分字段；返回后端归一化后的完整状态。 */
export async function putCastControl(patch: Partial<CastControl>): Promise<CastControl | null> {
  try {
    const res = await fetch('/api/live_cast/state', {
      method: 'PUT',
      headers: headers(),
      body: JSON.stringify(patch),
    })
    if (!res.ok) return null
    return narrow(await res.json())
  } catch {
    return null
  }
}

/** 请求推流页重建 iframe（画面卡死/白屏）。 */
export async function postCastReload(): Promise<CastControl | null> {
  try {
    const res = await fetch('/api/live_cast/reload', {
      method: 'POST',
      headers: headers(),
      body: '{}',
    })
    if (!res.ok) return null
    return narrow(await res.json())
  } catch {
    return null
  }
}