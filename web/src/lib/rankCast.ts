/**
 * 人气榜播报（rank cast）前端契约：类型、口令判定、状态轮询。
 *
 * 约束：
 * - 状态帧只来自本项目 `/api/live_rank/cast/status`，不臆造名次与音浪；
 * - 轮询由调用方 `setTimeout` 链驱动（无 setInterval）；
 * - 口令判定只做归一化包含，不改写弹幕原文。
 */
import { getConsoleToken } from '../api'

export type RankCastRow = {
  rank: number
  nickname: string
  uid?: string
  masked?: boolean
  pay_level?: number | null
  fans_level?: number | null
  gifts?: number | null
  diamond?: number | null
  avatar?: string
}

export type RankCastStatus = {
  active: boolean
  phase: 'idle' | 'showing'
  headline: string
  rows: RankCastRow[]
  started_at: number
  ends_at: number
  remain_s: number
  progress: number
  speech: string
  speech_reason: string
  trigger: string
  error: string
}

/** 弹幕口令（命中任一即触发；后端 60 s 内去重）。 */
export const DANMAKU_TRIGGERS: readonly string[] = ['人气榜', '人气排行', '榜单']

/** 推流页轮询间隔（页面隐藏时停）。 */
export const CAST_POLL_MS = 2000

/** 归一化：去首尾与中间空白、全角转半角括号（仅用于比较，不回写）。 */
function normalize(text: string): string {
  return text
    .replace(/[\s\u3000]+/g, '')
    .replace(/[（(]/g, '(')
    .replace(/[）)]/g, ')')
    .trim()
    .toLowerCase()
}

/** 弹幕是否命中榜单口令。 */
export function isRankTrigger(text: string | undefined | null): boolean {
  if (!text) return false
  const t = normalize(text)
  if (!t) return false
  return DANMAKU_TRIGGERS.some((key) => t.includes(normalize(key)))
}

/** 读取榜单层状态；失败返回 `null`（调用方静默保留上一帧）。 */
export async function fetchRankCastStatus(signal?: AbortSignal): Promise<RankCastStatus | null> {
  const token = getConsoleToken()
  try {
    const res = await fetch('/api/live_rank/cast/status', {
      headers: token ? { 'X-Console-Token': token } : {},
      signal,
    })
    if (!res.ok) return null
    const data = (await res.json()) as RankCastStatus
    if (!data || typeof data !== 'object' || !Array.isArray(data.rows)) return null
    return data
  } catch {
    return null
  }
}