import React, { useCallback, useState } from 'react'
import { api } from '../api'
import { useLang } from '../i18n'
import { SELF_TEST_DICT } from '../i18n/selfTest'
import { HelpTipPopover } from './HelpTip'

export interface SelfTestCheckItem {
  id: string
  name: string
  status: 'passed' | 'warn' | 'failed'
  detail: string
  fix_hint?: string
}

export interface AsrPoolStats {
  loaded_models: number
  hits: number
  misses: number
  active_jobs: number
  queued_jobs: number
  concurrency?: number
}

export interface LaneCounts {
  queued: number
  leased: number
  done: number
  failed: number
  expired_reclaimable: number
}

export interface SelfTestReport {
  ok: boolean
  checked_at: number
  summary: { passed: number; warn: number; failed: number }
  checks: SelfTestCheckItem[]
  runtime?: {
    asr_pool?: AsrPoolStats
    lanes?: {
      lanes?: Record<string, LaneCounts>
      totals?: LaneCounts
      lane_names?: string[]
    }
  }
}

const BADGE_COLORS: Record<SelfTestCheckItem['status'], { bg: string; fg: string; border: string }> = {
  passed: { bg: 'rgba(16, 185, 129, 0.14)', fg: '#10b981', border: 'rgba(16, 185, 129, 0.35)' },
  warn: { bg: 'rgba(245, 158, 11, 0.14)', fg: '#f59e0b', border: 'rgba(245, 158, 11, 0.35)' },
  failed: { bg: 'rgba(239, 68, 68, 0.14)', fg: '#ef4444', border: 'rgba(239, 68, 68, 0.35)' },
}

export const SystemSelfTestCard: React.FC = () => {
  const [lang] = useLang()
  const st = useCallback(
    (key: string) => SELF_TEST_DICT[lang]?.[key] ?? SELF_TEST_DICT.zh[key] ?? key,
    [lang],
  )

  const [report, setReport] = useState<SelfTestReport | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const runSelfTest = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await api.get<SelfTestReport>('/api/system/self_test', undefined, 30000)
      setReport(data)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [])

  return (
    <div
      className="card"
      style={{
        padding: 16,
        borderRadius: 12,
        border: '1px solid var(--border, rgba(148,163,184,0.22))',
        background: 'var(--surface, rgba(255,255,255,0.03))',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <h3 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>{st('selfTest.title')}</h3>
            <HelpTipPopover
              size="md"
              title={st('selfTest.help.card.title')}
              items={[
                st('selfTest.help.card.what'),
                st('selfTest.help.card.how'),
                st('selfTest.help.card.prereq'),
                st('selfTest.help.card.caveat'),
              ]}
            />
          </div>
          <div style={{ fontSize: 12, color: 'var(--muted, #94a3b8)', marginTop: 4 }}>{st('selfTest.subtitle')}</div>
        </div>
        <button type="button" className="btn btn-primary" disabled={loading} onClick={runSelfTest}>
          {loading ? st('selfTest.running') : st('selfTest.run')}
        </button>
      </div>

      {error && (
        <div style={{ marginTop: 12, padding: '8px 12px', borderRadius: 8, background: 'rgba(239,68,68,0.12)', color: '#ef4444', fontSize: 13 }}>
          {error}
        </div>
      )}

      {!report && !loading && !error && (
        <div style={{ marginTop: 14, fontSize: 13, color: 'var(--muted, #94a3b8)' }}>{st('selfTest.empty')}</div>
      )}

      {report && (
        <div style={{ marginTop: 14, display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', fontSize: 12 }}>
            {(['passed', 'warn', 'failed'] as const).map((k) => {
              const c = BADGE_COLORS[k]
              return (
                <span key={k} style={{ padding: '3px 10px', borderRadius: 999, background: c.bg, color: c.fg, border: `1px solid ${c.border}`, fontWeight: 600 }}>
                  {st(`selfTest.summary.${k}`)}: {report.summary?.[k] ?? 0}
                </span>
              )
            })}
            <span style={{ color: 'var(--muted, #94a3b8)', marginLeft: 'auto' }}>
              {st('selfTest.checkedAt')}: {new Date((report.checked_at || 0) * 1000).toLocaleTimeString()}
            </span>
          </div>

          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 8 }}>
              <h4 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>{st('selfTest.checks.title')}</h4>
              <HelpTipPopover
                size="sm"
                title={st('selfTest.checks.help.title')}
                items={[
                  st('selfTest.checks.help.what'),
                  st('selfTest.checks.help.how'),
                  st('selfTest.checks.help.prereq'),
                  st('selfTest.checks.help.caveat'),
                ]}
              />
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {(report.checks || []).map((chk) => {
                const c = BADGE_COLORS[chk.status] || BADGE_COLORS.warn
                return (
                  <div key={chk.id} style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--border, rgba(148,163,184,0.18))' }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                      <strong style={{ fontSize: 13 }}>{chk.name}</strong>
                      <span style={{ fontSize: 11, padding: '2px 8px', borderRadius: 999, background: c.bg, color: c.fg, border: `1px solid ${c.border}`, fontWeight: 600 }}>
                        {st(`selfTest.badge.${chk.status}`)}
                      </span>
                    </div>
                    <div style={{ fontSize: 12, color: 'var(--muted, #94a3b8)', marginTop: 4 }}>{chk.detail}</div>
                    {chk.fix_hint && (
                      <div style={{ fontSize: 12, color: '#f59e0b', marginTop: 4 }}>
                        {st('selfTest.fixHint')}: {chk.fix_hint}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </div>

          {report.runtime && (
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 8 }}>
                <h4 style={{ margin: 0, fontSize: 14, fontWeight: 600 }}>{st('selfTest.runtime.title')}</h4>
                <HelpTipPopover
                  size="sm"
                  title={st('selfTest.runtime.help.title')}
                  items={[
                    st('selfTest.runtime.help.what'),
                    st('selfTest.runtime.help.how'),
                    st('selfTest.runtime.help.prereq'),
                    st('selfTest.runtime.help.caveat'),
                  ]}
                />
              </div>

              {report.runtime.asr_pool && (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: 8, marginBottom: 10 }}>
                  <div style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid var(--border, rgba(148,163,184,0.18))' }}>
                    <div style={{ fontSize: 11, color: 'var(--muted, #94a3b8)' }}>{st('selfTest.asr.loaded')}</div>
                    <div style={{ fontSize: 15, fontWeight: 600, marginTop: 2 }}>{report.runtime.asr_pool.loaded_models}</div>
                  </div>
                  <div style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid var(--border, rgba(148,163,184,0.18))' }}>
                    <div style={{ fontSize: 11, color: 'var(--muted, #94a3b8)' }}>{st('selfTest.asr.hitsMisses')}</div>
                    <div style={{ fontSize: 15, fontWeight: 600, marginTop: 2 }}>
                      {report.runtime.asr_pool.hits} / {report.runtime.asr_pool.misses}
                    </div>
                  </div>
                  <div style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid var(--border, rgba(148,163,184,0.18))' }}>
                    <div style={{ fontSize: 11, color: 'var(--muted, #94a3b8)' }}>{st('selfTest.asr.activeQueued')}</div>
                    <div style={{ fontSize: 15, fontWeight: 600, marginTop: 2 }}>
                      {report.runtime.asr_pool.active_jobs} / {report.runtime.asr_pool.queued_jobs}
                    </div>
                  </div>
                  <div style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid var(--border, rgba(148,163,184,0.18))' }}>
                    <div style={{ fontSize: 11, color: 'var(--muted, #94a3b8)' }}>{st('selfTest.asr.concurrency')}</div>
                    <div style={{ fontSize: 15, fontWeight: 600, marginTop: 2 }}>{report.runtime.asr_pool.concurrency ?? 1}</div>
                  </div>
                </div>
              )}

              {report.runtime.lanes?.lanes && (
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                    <thead>
                      <tr style={{ textAlign: 'left', borderBottom: '1px solid var(--border, rgba(148,163,184,0.22))' }}>
                        <th style={{ padding: '6px 8px' }}>{st('selfTest.lane.col.lane')}</th>
                        <th style={{ padding: '6px 8px' }}>{st('selfTest.lane.col.queued')}</th>
                        <th style={{ padding: '6px 8px' }}>{st('selfTest.lane.col.leased')}</th>
                        <th style={{ padding: '6px 8px' }}>{st('selfTest.lane.col.done')}</th>
                        <th style={{ padding: '6px 8px' }}>{st('selfTest.lane.col.failed')}</th>
                        <th style={{ padding: '6px 8px' }}>{st('selfTest.lane.col.expired')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(report.runtime.lanes.lane_names || ['capture', 'transcode', 'asr', 'director', 'export']).map((ln) => {
                        const c = report.runtime?.lanes?.lanes?.[ln] || { queued: 0, leased: 0, done: 0, failed: 0, expired_reclaimable: 0 }
                        return (
                          <tr key={ln} style={{ borderBottom: '1px solid var(--border, rgba(148,163,184,0.12))' }}>
                            <td style={{ padding: '6px 8px', fontWeight: 500 }}>{st(`selfTest.lane.${ln}`)}</td>
                            <td style={{ padding: '6px 8px' }}>{c.queued}</td>
                            <td style={{ padding: '6px 8px' }}>{c.leased}</td>
                            <td style={{ padding: '6px 8px' }}>{c.done}</td>
                            <td style={{ padding: '6px 8px' }}>{c.failed}</td>
                            <td style={{ padding: '6px 8px', color: c.expired_reclaimable > 0 ? '#f59e0b' : undefined }}>
                              {c.expired_reclaimable}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export default SystemSelfTestCard
