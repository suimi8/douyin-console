// AI 报告模块的前端共享层: 真实后端契约 + 归一化助手。
//
// 为什么不直接用 types.ts 的 AiReport / AiReportDetail:
//   真实列名 (console/store.py 的 ai_reports 表) 是 id / output_format / rendered / provider,
//   一次分析会为三种格式各存一行 (id 形如 ai_<毫秒>_<task>_<fmt>)。
//   types.ts 里的 report_id / format / content / html / provider_id 在后端并不存在。
// 与 RoomTable.tsx 同样的处理: 在组件侧按后端真实形状自定义类型。

import { ApiError } from '../api'
import { t } from '../i18n'
import type { AnalyzeTask, ReportFormat } from '../types'

// 这两个联合类型与后端一致 (TASKS / OUTPUT_FORMATS), 直接转出去给页面组件用。
export type { AnalyzeTask, ReportFormat }

export const ANALYZE_TASKS: AnalyzeTask[] = ['full', 'live', 'works', 'users', 'im', 'alerts']
export const REPORT_FORMATS: ReportFormat[] = ['markdown', 'html', 'text']

// ---------------------------------------------------------------- 契约

/** GET /api/ai/reports 的一行 = ai_reports 表的一行 (不含 rendered/payload)。 */
export interface ReportRow {
  id: string
  task?: string | null
  room_id?: string | null
  account_id?: string | null
  output_format?: string | null
  model?: string | null
  provider?: string | null
  summary?: string | null
  elapsed_ms?: number | null
  created_at?: number | null
}

/** GET /api/ai/reports/{id} = SELECT *, 多了成品与结构化 payload。 */
export interface ReportDetail extends ReportRow {
  rendered?: string | null
  payload?: string | null
}

export interface SchedulerConfig {
  enabled?: boolean
  interval_min?: number
  task?: string
  output_format?: string
  minutes?: number
}

export interface SchedulerStatus {
  running?: boolean
  runs?: number
  last_run?: number | null
  last_error?: string | null
  config?: SchedulerConfig
}

/** 归一化后的任务项: 可用性只信后端, 前端不写死。 */
export interface TaskItem {
  key: string
  label: string
  desc: string
  available: boolean
  reason?: string
}

export interface LlmSummary {
  ready: boolean
  usable: number
  reason?: string
}

/** POST /api/ai/analyze 的返回体 (console/ai_analyze.py:AIAnalyzer.run)。 */
export interface AnalyzeResult {
  report_id?: string
  task?: string
  output_format?: string
  room_id?: string | null
  account_id?: string | null
  minutes?: number
  model?: string | null
  provider?: string | null
  summary?: string | null
  elapsed_ms?: number | null
  from_cache?: boolean
  [k: string]: unknown
}

// ---------------------------------------------------------------- 展示文案

/** 只做名称映射, 不参与可用性判断 —— 可用性以 /api/ai/analyze/tasks 为准。 */
export const TASK_LABEL: Record<string, string> = {
  full: 'ai.task.full',
  live: 'ai.task.live',
  works: 'ai.task.works',
  users: 'ai.task.users',
  im: 'ai.task.im',
  alerts: 'ai.task.alerts',
}

/** 描述取自 console/ai_analyze.py 的 _filter_task 保留字段。 */
export const TASK_DESC: Record<string, string> = {
  full: 'ai.task.full.desc',
  live: 'ai.task.live.desc',
  works: 'ai.task.works.desc',
  users: 'ai.task.users.desc',
  im: 'ai.task.im.desc',
  alerts: 'ai.task.alerts.desc',
}

/** 任务名（i18n）。 */
export function taskLabel(key: string): string {
  const v = TASK_LABEL[key]
  return v ? t(v) : key
}

/** 任务说明（i18n）。 */
export function taskDesc(key: string): string {
  const v = TASK_DESC[key]
  return v ? t(v) : ''
}

export const FORMAT_LABEL: Record<string, string> = {
  markdown: 'Markdown',
  html: 'HTML',
  text: 'ai.fmt.text',
}

export const FORMAT_DESC: Record<string, string> = {
  markdown: 'ai.fmt.markdown.desc',
  html: 'ai.fmt.html.desc',
  text: 'ai.fmt.text.desc',
}

/** 格式标签（i18n）。非 key 的（Markdown/HTML）原样返回。 */
export function fmtLabel(key: string): string {
  const v = FORMAT_LABEL[key]
  return v && v.includes('.') ? t(v) : (v ?? key)
}

/** 格式说明（i18n）。 */
export function fmtDesc(key: string): string {
  const v = FORMAT_DESC[key]
  return v && v.includes('.') ? t(v) : (v ?? '')
}

/** /api/ai/stats 的 stats 字典标签, 未知 key 直接显示原名。 */
export const STAT_LABEL: Record<string, string> = {
  runs: 'ai.stat.runs',
  ok: 'ai.stat.ok',
  failed: 'ai.stat.failed',
  cache_hit: 'ai.stat.cache_hit',
  injection_flagged: 'ai.stat.injection_flagged',
}

/** 统计标签（i18n 版）：调用方用 statLabel(key) 拿当前语言的文案。 */
export function statLabel(key: string): string {
  const k = STAT_LABEL[key]
  return k ? t(k) : key
}

// ---------------------------------------------------------------- 收窄助手

function asRecord(v: unknown): Record<string, unknown> | null {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : null
}

function asArray(v: unknown): unknown[] {
  return Array.isArray(v) ? v : []
}

function asStr(v: unknown): string {
  return typeof v === 'string' ? v : ''
}

function asNum(v: unknown): number | null {
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? n : null
}

export function errorText(e: unknown): string {
  return e instanceof ApiError ? e.message : e instanceof Error ? e.message : String(e)
}

// ---------------------------------------------------------------- 写操作守卫

/**
 * 后端大量接口是 "HTTP 200 + {ok:false, errors:[...]}" 业务失败, 不看 body 会把失败当成功。
 * 检测到就抛 ApiError, 由 useAction 统一接住并展示完整 errors[]。
 */
export function assertOk(body: unknown, what: string): void {
  const o = asRecord(body)
  if (!o) return
  const errs = asArray(o.errors)
    .map((e) => (typeof e === 'string' ? e : (asRecord(e)?.error as string) || JSON.stringify(e)))
    .filter((e): e is string => !!e)
  if (o.ok !== false && !errs.length) return
  const msg = asStr(o.error) || errs[0] || t('opsEx.repApi.failed', { what })
  throw new ApiError(200, msg, errs.length ? errs : [msg])
}

// ---------------------------------------------------------------- LLM 就绪

/**
 * /api/llm/providers 的 chain_preview 逐条给出 available / unavailable_reason,
 * 这是唯一可信的"能不能调 LLM"信号 (GET /api/ai/analyze/tasks 只返回字符串数组)。
 */
export function llmSummary(body: unknown, error: unknown): LlmSummary {
  if (error) return { ready: false, usable: 0, reason: errorText(error) }
  const chain = asArray(asRecord(body)?.chain)
  const usable = chain.filter((m) => asRecord(m)?.available === true).length
  if (usable > 0) return { ready: true, usable }
  if (!chain.length) {
    return { ready: false, usable: 0, reason: t('opsEx.repApi.noLlm') }
  }
  const reasons = chain
    .map((m) => asStr(asRecord(m)?.unavailable_reason))
    .filter((s) => !!s)
  return {
    ready: false,
    usable: 0,
    reason: t('opsEx.repApi.allUnavail', { n: chain.length, reasons: reasons.slice(0, 3).join('; ') || t('opsEx.repApi.noReason') }),
  }
}

/**
 * 后端当前返回 tasks: string[]; 这里同时兼容对象形态
 * ({key,label,desc,available,reason}), 一旦后端补上可用性就直接用后端的。
 */
export function normalizeTasks(tasks: unknown, llm: LlmSummary): TaskItem[] {
  return asArray(tasks)
    .map((item): TaskItem | null => {
      if (typeof item === 'string') {
        const reason = llm.ready ? undefined : llm.reason
        return {
          key: item,
          label: taskLabel(item),
          desc: taskDesc(item) || t('opsEx.repApi.noTaskDesc'),
          available: llm.ready,
          reason,
        }
      }
      const o = asRecord(item)
      if (!o) return null
      const key = asStr(o.key) || asStr(o.task) || asStr(o.id) || asStr(o.name)
      if (!key) return null
      const flag = o.available ?? o.enabled ?? o.ready
      const available = typeof flag === 'boolean' ? flag : llm.ready
      return {
        key,
        label: asStr(o.label) || asStr(o.title) || asStr(o.name) || taskLabel(key),
        desc: asStr(o.desc) || asStr(o.description) || taskDesc(key) || '',
        available,
        reason: available ? undefined : asStr(o.reason) || asStr(o.note) || llm.reason || t('opsEx.repApi.unavailBackend'),
      }
    })
    .filter((x): x is TaskItem => x !== null)
}

/** output_formats 同理: 优先用后端给的, 缺失才退回三种固定格式。 */
export function normalizeFormats(formats: unknown): ReportFormat[] {
  const list = asArray(formats).filter((f): f is string => typeof f === 'string')
  const picked = list.filter((f): f is ReportFormat =>
    f === 'markdown' || f === 'html' || f === 'text',
  )
  return picked.length ? picked : REPORT_FORMATS
}

// ---------------------------------------------------------------- 报告小工具

export function fmtMs(ms: number | null | undefined): string {
  const n = asNum(ms)
  if (n === null) return '—'
  if (n < 1000) return `${Math.round(n)} ms`
  if (n < 60000) return `${(n / 1000).toFixed(1)} s`
  return t('opsEx.repApi.fmtMinSec', { m: Math.floor(n / 60000), s: Math.round((n % 60000) / 1000) })
}

/** 报告标题: ai_reports 表没有 title 列, 用任务名兜底 + 摘要首句。 */
export function reportTitle(r: ReportRow): string {
  const sum = (r.summary ?? '').replace(/\s+/g, ' ').trim()
  if (sum) return sum.length > 60 ? sum.slice(0, 60) + '…' : sum
  return t('opsEx.repApi.reportTitle', { task: r.task ? taskLabel(r.task) : t('opsEx.repApi.defaultTask') })
}

export function reportExt(fmt: string | null | undefined): string {
  if (fmt === 'html') return 'html'
  if (fmt === 'text') return 'txt'
  return 'md'
}

export function reportMime(fmt: string | null | undefined): string {
  if (fmt === 'html') return 'text/html'
  if (fmt === 'text') return 'text/plain'
  return 'text/markdown'
}

export function downloadFile(name: string, mime: string, text: string): void {
  const blob = new Blob([text], { type: `${mime};charset=utf-8` })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

/**
 * POST /api/ai/analyze 返回的 report_id 不带格式后缀 (ai_<ms>_<task>),
 * 而落库的行 id 带后缀, 直接拿它查详情会 404 —— 所以按 task+format 去列表里找最新那行。
 */
export function pickCreated(rows: ReportRow[], task: string, format: string): ReportRow | null {
  return (
    rows.find((r) => r.task === task && r.output_format === format) ??
    rows.find((r) => r.task === task) ??
    null
  )
}

/** payload 是 JSON 字符串, 格式化后用纯文本展示 (结构化内容同样不可信)。 */
export function prettyPayload(payload: string | null | undefined): string {
  if (!payload) return ''
  try {
    return JSON.stringify(JSON.parse(payload) as unknown, null, 2)
  } catch {
    return payload
  }
}