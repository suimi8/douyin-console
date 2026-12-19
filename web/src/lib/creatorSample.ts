export interface SampleInput {
  target: string
  mode: 'count' | 'range'
  count: string
  from: string
  to: string
}

const month = /^(?!0000)\d{4}-(0[1-9]|1[0-2])$/

export function snapshotBody(input: SampleInput) {
  const target = input.target.trim()
  if (!target || target.length > 2048) return null
  const base = { target, page_size: 24, persist: true }
  if (input.mode === 'count') {
    const n = Number(input.count)
    if (!/^\d+$/.test(input.count) || n < 1 || n > 200) return null
    return { ...base, max_items: n }
  }
  const { from, to } = input
  if ((!from && !to) || (from && !month.test(from)) || (to && !month.test(to)) || (from && to && from > to)) return null
  return { ...base, max_items: 200, ...(from && { time_from: from }), ...(to && { time_to: to }) }
}

export function analysisBody(snapshotId: string, useLlm = false) {
  return { snapshot_id: snapshotId, use_llm: useLlm, window_days: 0 }
}

export function isCurrentAnalysis(result: { snapshot_id?: string; mode?: string; report?: unknown }, snapshotId: string) {
  // 服务端可选回显快照 ID；一旦回显就必须与请求完全一致。
  return (result?.snapshot_id === undefined || result.snapshot_id === snapshotId)
    && !!result?.report && typeof result.report === 'object' && !Array.isArray(result.report)
    && ['llm', 'template', 'fallback'].includes(result.mode ?? '')
}
