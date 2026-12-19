import { analysisBody, isCurrentAnalysis, snapshotBody, type SampleInput } from '../lib/creatorSample'
import { isAccountScopedPage, panelKeys, pluginRoutes, resolvePluginRoute } from '../lib/pluginRegistry'

export function checkCreatorSampleCases(): number {
  let passed = 0
  const check = (ok: boolean, label: string) => {
    if (!ok) throw new Error(label)
    passed++
  }
  const input: SampleInput = { target: ' example ', mode: 'count', count: '12', from: '2025-07', to: '2025-08' }
  const byCount = snapshotBody(input)
  check(!!byCount && byCount.target === 'example' && byCount.persist && byCount.max_items === 12
    && !('time_from' in byCount) && !('time_to' in byCount) && !('account_id' in byCount), 'count snapshot')
  for (const count of ['', '0', '201', '1.5', '5abc']) {
    check(snapshotBody({ ...input, count }) === null, `invalid count: ${count}`)
  }
  const range = { ...input, mode: 'range' as const }
  const byMonth = snapshotBody({ ...range, from: '' })
  check(!!byMonth && byMonth.max_items === 200 && byMonth.persist && !('time_from' in byMonth)
    && 'time_to' in byMonth && byMonth.time_to === range.to, 'open-ended month range')
  check(!snapshotBody({ ...range, from: '2025-09' }), 'reversed range')
  check(!snapshotBody({ ...range, to: '2025-13' }), 'invalid end month')
  check(!snapshotBody({ ...range, from: '', to: '' }), 'empty range')
  check(!snapshotBody({ ...input, target: '  ' }), 'empty target')
  check(JSON.stringify(analysisBody('s1')) === JSON.stringify({ snapshot_id: 's1', use_llm: false, window_days: 0 }), 'template by default, no recollection')
  check(analysisBody('s1', true).use_llm, 'explicit model request')
  for (const mode of ['template', 'fallback', 'llm']) {
    check(isCurrentAnalysis({ mode, report: {} }, 's1'), `valid mode: ${mode}`)
  }
  check(!isCurrentAnalysis({ snapshot_id: 'old', mode: 'llm', report: {} }, 'new'), 'stale report')
  check(!isCurrentAnalysis({ mode: 'template' }, 's1'), 'missing report')

  const alias = resolvePluginRoute('creator-insights')
  check(alias.defaultTab === 'creator' && alias.canonicalId === 'commerce.insights.suite', 'legacy creator link')
  const installed = [
    { plugin_id: 'creator-insights' },
    { plugin_id: 'example', platforms: ['bilibili'] },
    { plugin_id: 'xhs.ops.suite', platform: 'douyin' },
    { plugin_id: 'shared', platform: 'global' },
  ]
  const xhs = pluginRoutes(installed, 'xiaohongshu')
  check(!xhs.some((r) => r.canonicalId === alias.canonicalId), 'hidden alias cannot open on another platform')
  check(!xhs.some((r) => r.canonicalId === 'example'), 'third-party platform mismatch')
  check(!xhs.some((r) => r.canonicalId === 'xhs.ops.suite'), 'no reinstall bypass for incompatible installed plugin')
  check(xhs.some((r) => r.canonicalId === 'shared'), 'global plugin')
  check(pluginRoutes(installed, 'all').filter((r) => r.plugin).length === installed.length, 'all platforms')
  check(panelKeys(['overview', '', 'details', 'details']).join(',') === 'overview,details', 'all declared panels, once each')
  check(isAccountScopedPage('/plugins/commerce.insights.suite') && isAccountScopedPage('/plugins/example'), 'account-bound plugins')
  check(!isAccountScopedPage('/content') && !isAccountScopedPage('/platform-hub') && !isAccountScopedPage('/plugins/ai.proxy.hub'), 'retain uploads and global tasks')
  return passed
}
