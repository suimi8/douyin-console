import { useEffect, useState, useCallback, type CSSProperties } from 'react'
import { api, ApiError } from '../api'
import { exportAuditCsv } from '../utils/download'
import type { AuditLogItem, AuditStats, SaaSUser } from '../types'
import { getLocaleTag, t, useLang } from '../i18n'
import { localizeVipBadge } from '../lib/vipI18n'

export default function AdminAuditLogs() {
  useLang()
  const [logs, setLogs] = useState<AuditLogItem[]>([])
  const [stats, setStats] = useState<AuditStats | null>(null)
  const [users, setUsers] = useState<SaaSUser[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  // Filters
  const [selectedUser, setSelectedUser] = useState('')
  const [actionGroup, setActionGroup] = useState('')
  const [status, setStatus] = useState('')
  const [keyword, setKeyword] = useState('')
  const [page, setPage] = useState(1)
  const [total, setTotal] = useState(0)
  const [pageSize] = useState(30)

  // Detail Modal
  const [activeLog, setActiveLog] = useState<AuditLogItem | null>(null)

  const fetchUsers = useCallback(async () => {
    try {
      const res = await api.get<{ users: SaaSUser[] }>('/api/admin/users')
      if (res && Array.isArray(res.users)) {
        setUsers(res.users)
      }
    } catch {}
  }, [])

  const fetchStats = useCallback(async () => {
    try {
      const res = await api.get<{ ok: boolean; stats: AuditStats }>('/api/audit/stats')
      if (res && res.stats) {
        setStats(res.stats)
      }
    } catch {}
  }, [])

  const fetchLogs = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const params = new URLSearchParams()
      params.set('page', String(page))
      params.set('page_size', String(pageSize))
      if (selectedUser) params.set('target_user_id', selectedUser)
      if (actionGroup) params.set('action_group', actionGroup)
      if (status) params.set('status', status)
      if (keyword.trim()) params.set('keyword', keyword.trim())

      const res = await api.get<{ ok: boolean; logs: AuditLogItem[]; total: number }>(
        `/api/audit/logs?${params.toString()}`
      )
      if (res && Array.isArray(res.logs)) {
        setLogs(res.logs)
        setTotal(res.total)
      }
    } catch (err) {
      if (err instanceof ApiError) setError(err.message)
      else setError(t('acctOps.auditLog.loadErr'))
    } finally {
      setLoading(false)
    }
  }, [page, pageSize, selectedUser, actionGroup, status, keyword])

  useEffect(() => {
    fetchUsers()
    fetchStats()
  }, [fetchUsers, fetchStats])

  useEffect(() => {
    fetchLogs()
  }, [fetchLogs])

  const handleExport = () => {
    const params = new URLSearchParams()
    if (selectedUser) params.set('target_user_id', selectedUser)
    if (actionGroup) params.set('action_group', actionGroup)
    if (status) params.set('status', status)
    // P2-4: window.open 顶级导航带不上 X-Console-Token 头 (曾必 401), 改 fetch+blob 下载
    void exportAuditCsv(params)
  }

  const formatTime = (epoch: number) => {
    const d = new Date(epoch * 1000)
    return d.toLocaleString(getLocaleTag(), { hour12: false })
  }

  const formatCompactTime = (epoch: number) => {
    const d = new Date(epoch * 1000)
    if (Number.isNaN(d.getTime())) return '—'
    const pad = (n: number) => String(n).padStart(2, '0')
    const yy = String(d.getFullYear()).slice(-2)
    return `${yy}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {/* Top Banner */}
      <div className="card" style={{ padding: '24px 28px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
          <div>
            <h2 style={{ margin: '0 0 8px', fontSize: 22, fontWeight: 700, display: 'flex', alignItems: 'center', gap: 10 }}>
              <span>📜</span> {t('acctOps.auditLog.title')}
            </h2>
            <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)' }}>
              {t('acctOps.auditLog.subtitle')}
            </p>
          </div>
          <div style={{ display: 'flex', gap: 10 }}>
            <button
              onClick={() => {
                fetchStats()
                fetchLogs()
              }}
              className="btn btn-secondary"
              style={{ fontSize: 13, padding: '6px 14px' }}
            >
              {t('acctOps.auditLog.refresh')}
            </button>
            <button
              onClick={handleExport}
              className="btn btn-primary"
              style={{ fontSize: 13, padding: '6px 14px' }}
            >
              {t('acctOps.auditLog.exportCsv')}
            </button>
          </div>
        </div>
      </div>

      {/* Metrics Row */}
      <div className="grid equal-4" style={{ gap: 16 }}>
        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--fg2)', marginBottom: 8 }}>{t('acctOps.auditLog.statTotal')}</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#3b82f6' }}>
            {stats ? stats.total_logs : '...'}
          </div>
          <div style={{ fontSize: 12, color: 'var(--fg3)', marginTop: 4 }}>{t('acctOps.auditLog.statTotalNote')}</div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--fg2)', marginBottom: 8 }}>{t('acctOps.auditLog.statToday')}</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#10b981' }}>
            {stats ? stats.today_logs : '...'}
          </div>
          <div style={{ fontSize: 12, color: 'var(--fg3)', marginTop: 4 }}>{t('acctOps.auditLog.statTodayNote')}</div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--fg2)', marginBottom: 8 }}>{t('acctOps.auditLog.statQuota')}</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#f59e0b' }}>
            {stats ? stats.today_quota_cost : '...'} {t('acctOps.auditLog.timesUnit')}
          </div>
          <div style={{ fontSize: 12, color: 'var(--fg3)', marginTop: 4 }}>{t('acctOps.auditLog.statQuotaNote')}</div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--fg2)', marginBottom: 8 }}>{t('acctOps.auditLog.statBlocked')}</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#ef4444' }}>
            {stats ? stats.failed_count : '...'}
          </div>
          <div style={{ fontSize: 12, color: 'var(--fg3)', marginTop: 4 }}>{t('acctOps.auditLog.statBlockedNote')}</div>
        </div>
      </div>

      {/* Filter Toolbar (专业 SaaS 横向单行排布) */}
      <div
        style={{
          background: 'var(--bg2)',
          border: '1px solid var(--line)',
          borderRadius: 'var(--radius)',
          boxShadow: 'var(--shadow-card)',
          padding: '12px 18px',
          display: 'flex',
          flexDirection: 'row',
          alignItems: 'center',
          gap: 12,
          flexWrap: 'wrap',
        }}
      >
        {/* User filter */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, flexShrink: 0 }}>
          <label style={{ color: 'var(--fg2)', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.auditLog.userLabel')}</label>
          <select
            value={selectedUser}
            onChange={(e) => {
              setSelectedUser(e.target.value)
              setPage(1)
            }}
            style={{
              padding: '6px 10px',
              borderRadius: 6,
              border: '1px solid var(--line)',
              background: 'var(--bg3)',
              color: 'var(--fg)',
              fontSize: 13,
              minWidth: 120,
            }}
          >
            <option value="">{t('acctOps.auditLog.allUsers')}</option>
            {users.map((u) => (
              <option key={u.id} value={u.id}>
                {u.username} ({u.role === 'admin' ? t('acctOps.auditLog.roleAdmin') : localizeVipBadge(u.vip_level, u.vip_badge, false)})
              </option>
            ))}
          </select>
        </div>

        {/* Module filter */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, flexShrink: 0 }}>
          <label style={{ color: 'var(--fg2)', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.auditLog.modLabel')}</label>
          <select
            value={actionGroup}
            onChange={(e) => {
              setActionGroup(e.target.value)
              setPage(1)
            }}
            style={{
              padding: '6px 10px',
              borderRadius: 6,
              border: '1px solid var(--line)',
              background: 'var(--bg3)',
              color: 'var(--fg)',
              fontSize: 13,
              minWidth: 160,
            }}
          >
            <option value="">{t('acctOps.auditLog.allMods')}</option>
            <option value="PARSE">{t('acctOps.auditLog.modParse')}</option>
            <option value="COLLECT">{t('acctOps.auditLog.modCollect')}</option>
            <option value="EXPORT">{t('acctOps.auditLog.modExport')}</option>
            <option value="LIVE">{t('acctOps.auditLog.modLive')}</option>
            <option value="RECORD">{t('acctOps.auditLog.modRecord')}</option>
            <option value="IM">{t('acctOps.auditLog.modIm')}</option>
            <option value="AI">{t('acctOps.auditLog.modAi')}</option>
            <option value="ACCOUNT">{t('acctOps.auditLog.modAccount')}</option>
            <option value="AUTH">{t('acctOps.auditLog.modAuth')}</option>
            <option value="USER_CENTER">{t('acctOps.auditLog.modUserCenter')}</option>
            <option value="VIP">{t('acctOps.auditLog.modVip')}</option>
            <option value="ADMIN">{t('acctOps.auditLog.modAdmin')}</option>
            <option value="SETTINGS">{t('acctOps.auditLog.modSettings')}</option>
            <option value="PLUGIN">{t('acctOps.auditLog.modPlugin')}</option>
            <option value="ALERT">{t('acctOps.auditLog.modAlert')}</option>
            <option value="AUDIT">{t('acctOps.auditLog.modAudit')}</option>
          </select>
        </div>

        {/* Status filter */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, flexShrink: 0 }}>
          <label style={{ color: 'var(--fg2)', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.auditLog.statusLabel')}</label>
          <select
            value={status}
            onChange={(e) => {
              setStatus(e.target.value)
              setPage(1)
            }}
            style={{
              padding: '6px 10px',
              borderRadius: 6,
              border: '1px solid var(--line)',
              background: 'var(--bg3)',
              color: 'var(--fg)',
              fontSize: 13,
              minWidth: 110,
            }}
          >
            <option value="">{t('acctOps.auditLog.allStatuses')}</option>
            <option value="SUCCESS">{t('acctOps.auditLog.stSuccessOpt')}</option>
            <option value="FAILED">{t('acctOps.auditLog.stFailedOpt')}</option>
            <option value="BLOCKED">{t('acctOps.auditLog.stBlockedOpt')}</option>
          </select>
        </div>

        {/* Keyword Search & Actions */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, flex: 1, minWidth: 240 }}>
          <input
            type="text"
            className="input"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') setPage(1)
            }}
            placeholder={t('acctOps.auditLog.searchPh')}
            style={{ flex: 1, padding: '6px 12px', fontSize: 13, borderRadius: 6, minWidth: 160 }}
          />
          <button
            onClick={() => setPage(1)}
            className="btn btn-primary"
            style={{ padding: '6px 14px', fontSize: 13, whiteSpace: 'nowrap', borderRadius: 6 }}
          >
            {t('acctOps.auditLog.searchBtn')}
          </button>
          {Boolean(selectedUser || actionGroup || status || keyword) && (
            <button
              onClick={() => {
                setSelectedUser('')
                setActionGroup('')
                setStatus('')
                setKeyword('')
                setPage(1)
              }}
              className="btn btn-secondary"
              style={{ padding: '6px 10px', fontSize: 13, whiteSpace: 'nowrap', borderRadius: 6 }}
              title={t('acctOps.auditLog.resetTitle')}
            >
              {t('acctOps.auditLog.resetBtn')}
            </button>
          )}
        </div>
      </div>

      {/* Audit Log Table */}
      <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
        {error && (
          <div style={{ margin: 16, padding: 12, background: 'rgba(239, 68, 68, 0.1)', color: '#ef4444', borderRadius: 6, fontSize: 13 }}>
            {error}
          </div>
        )}

        <div style={{ overflowX: 'auto', width: '100%' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12.5, textAlign: 'left' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--line)', background: 'var(--bg3)', height: 40, color: 'var(--fg2)' }}>
                <th style={{ padding: '10px 8px 10px 14px', whiteSpace: 'nowrap', fontWeight: 600 }}>{t('acctOps.auditLog.colTime')}</th>
                <th style={{ padding: '10px 8px', whiteSpace: 'nowrap', fontWeight: 600 }}>{t('acctOps.auditLog.colUser')}</th>
                <th style={{ padding: '10px 8px', whiteSpace: 'nowrap', fontWeight: 600 }}>{t('acctOps.auditLog.colIp')}</th>
                <th style={{ padding: '10px 8px', whiteSpace: 'nowrap', fontWeight: 600 }}>{t('acctOps.auditLog.colMod')}</th>
                <th style={{ padding: '10px 8px', whiteSpace: 'nowrap', fontWeight: 600 }}>{t('acctOps.auditLog.colAction')}</th>
                <th style={{ padding: '10px 8px', whiteSpace: 'nowrap', fontWeight: 600 }}>{t('acctOps.auditLog.colTarget')}</th>
                <th style={{ padding: '10px 8px', whiteSpace: 'nowrap', fontWeight: 600, textAlign: 'right' }} title={t('acctOps.auditLog.colQuotaTitle')}>{t('acctOps.auditLog.colQuota')}</th>
                <th style={{ padding: '10px 8px', whiteSpace: 'nowrap', fontWeight: 600, textAlign: 'right' }}>{t('acctOps.auditLog.colDuration')}</th>
                <th style={{ padding: '10px 8px', whiteSpace: 'nowrap', fontWeight: 600 }}>{t('acctOps.auditLog.colStatus')}</th>
                <th style={{ padding: '10px 14px 10px 8px', whiteSpace: 'nowrap', fontWeight: 600, textAlign: 'right' }}>{t('acctOps.auditLog.colOp')}</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={10} style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)' }}>
                    {t('acctOps.auditLog.loading')}
                  </td>
                </tr>
              ) : logs.length === 0 ? (
                <tr>
                  <td colSpan={10} style={{ padding: 60, textAlign: 'center', color: 'var(--fg2)' }}>
                    {t('acctOps.auditLog.empty')}
                  </td>
                </tr>
              ) : (
                logs.map((log) => {
                  const isBlocked = log.status === 'BLOCKED'
                  const isSuccess = log.status === 'SUCCESS'

                  return (
                    <tr
                      key={log.id}
                      style={{
                        borderBottom: '1px solid var(--line)',
                        height: 44,
                        transition: 'background 0.15s ease',
                      }}
                      onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--bg3)')}
                      onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
                    >
                      <td
                        style={{
                          padding: '9px 8px 9px 14px',
                          whiteSpace: 'nowrap',
                          color: 'var(--fg2)',
                          fontSize: 12,
                          fontVariantNumeric: 'tabular-nums',
                        }}
                        title={formatTime(log.created_at)}
                      >
                        {formatCompactTime(log.created_at)}
                      </td>
                      <td
                        style={{ padding: '9px 8px', whiteSpace: 'nowrap', maxWidth: 108 }}
                        title={`${log.username} (${log.user_id})`}
                      >
                        <div style={{ fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {log.username}
                        </div>
                        <div style={{ fontSize: 10, color: 'var(--fg3)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {log.user_id}
                        </div>
                      </td>
                      <td style={{ padding: '9px 8px', whiteSpace: 'nowrap', fontFamily: 'monospace', fontSize: 12 }}>
                        {log.client_ip || '—'}
                      </td>
                      <td style={{ padding: '9px 8px', whiteSpace: 'nowrap' }}>
                        <span
                          style={{
                            display: 'inline-block',
                            whiteSpace: 'nowrap',
                            padding: '2px 7px',
                            borderRadius: 4,
                            background: 'var(--bg3)',
                            border: '1px solid var(--line)',
                            fontSize: 11,
                            fontWeight: 700,
                          }}
                        >
                          {log.action_group}
                        </span>
                      </td>
                      <td
                        style={{
                          padding: '9px 8px',
                          fontWeight: 600,
                          maxWidth: 155,
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                        }}
                        title={log.action_name}
                      >
                        {log.action_name}
                      </td>
                      <td
                        style={{
                          padding: '9px 8px',
                          maxWidth: 175,
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                          color: 'var(--fg2)',
                        }}
                        title={log.target_res || ''}
                      >
                        {log.target_res || '—'}
                      </td>
                      <td style={{ padding: '9px 8px', whiteSpace: 'nowrap', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>
                        {log.cost_quota > 0 ? (
                          <span style={{ color: '#f59e0b', fontWeight: 700 }}>-{log.cost_quota}</span>
                        ) : (
                          '0'
                        )}
                      </td>
                      <td style={{ padding: '9px 8px', whiteSpace: 'nowrap', textAlign: 'right', color: 'var(--fg2)', fontSize: 12, fontVariantNumeric: 'tabular-nums' }}>
                        {log.duration_ms}ms
                      </td>
                      <td style={{ padding: '9px 8px', whiteSpace: 'nowrap' }}>
                        <span
                          style={{
                            display: 'inline-block',
                            whiteSpace: 'nowrap',
                            padding: '2px 8px',
                            borderRadius: 4,
                            fontSize: 11,
                            fontWeight: 700,
                            background: isSuccess
                              ? 'rgba(16, 185, 129, 0.15)'
                              : isBlocked
                              ? 'rgba(245, 158, 11, 0.15)'
                              : 'rgba(239, 68, 68, 0.15)',
                            color: isSuccess ? '#10b981' : isBlocked ? '#f59e0b' : '#ef4444',
                          }}
                        >
                          {isSuccess ? t('acctOps.auditLog.stSuccess') : isBlocked ? t('acctOps.auditLog.stBlocked') : t('acctOps.auditLog.stFailed')}
                        </span>
                      </td>
                      <td style={{ padding: '9px 14px 9px 8px', textAlign: 'right', whiteSpace: 'nowrap' }}>
                        <button
                          onClick={() => setActiveLog(log)}
                          className="btn btn-secondary btn-sm"
                          style={{ padding: '3px 10px', fontSize: 12, whiteSpace: 'nowrap' }}
                        >
                          {t('acctOps.auditLog.detailBtn')}
                        </button>
                      </td>
                    </tr>
                  )
                })
              )}
            </tbody>
          </table>
        </div>

        {/* Pagination Footer */}
        <div
          style={{
            padding: '14px 20px',
            borderTop: '1px solid var(--line)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 10,
            background: 'var(--bg3)',
            fontSize: 13,
          }}
        >
          <div style={{ color: 'var(--fg2)' }}>
            {t('acctOps.auditLog.pageSummary', { start: (page - 1) * pageSize + 1, end: Math.min(page * pageSize, total), total })}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <button
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              disabled={page <= 1 || loading}
              className="btn btn-secondary"
              style={{ padding: '4px 12px', fontSize: 13 }}
            >
              {t('acctOps.auditLog.prevPage')}
            </button>
            <span style={{ color: 'var(--fg2)' }}>
              {page} / {Math.max(1, Math.ceil(total / pageSize))}
            </span>
            <button
              onClick={() => setPage((p) => p + 1)}
              disabled={page * pageSize >= total || loading}
              className="btn btn-secondary"
              style={{ padding: '4px 12px', fontSize: 13 }}
            >
              {t('acctOps.auditLog.nextPage')}
            </button>
          </div>
        </div>
      </div>

      {/* Log Details Modal */}
      {activeLog && (
        <div
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            background: 'rgba(0,0,0,0.6)',
            zIndex: 'var(--z-modal, 1300)' as CSSProperties['zIndex'],
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 16,
          }}
          onClick={() => setActiveLog(null)}
        >
          <div
            className="card"
            style={{
              width: 580,
              maxWidth: 'calc(100vw - 32px)',
              maxHeight: '90vh',
              overflowY: 'auto',
              padding: 24,
              background: 'var(--bg2)',
              border: '1px solid var(--line)',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
              <h3 style={{ margin: 0, fontSize: 17, fontWeight: 700 }}>{t('acctOps.auditLog.detailTitle', { id: activeLog.id })}</h3>
              <button
                onClick={() => setActiveLog(null)}
                style={{ background: 'none', border: 'none', fontSize: 20, cursor: 'pointer', color: 'var(--fg2)' }}
              >
                ✕
              </button>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, fontSize: 13 }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'minmax(100px, 120px) minmax(0, 1fr)', gap: 8 }}>
                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.auditLog.fieldTime')}</span>
                <strong>{formatTime(activeLog.created_at)}</strong>

                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.auditLog.fieldUser')}</span>
                <strong>{t('acctOps.auditLog.userMeta', { user: activeLog.username, id: activeLog.user_id, role: activeLog.role })}</strong>

                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.auditLog.fieldIp')}</span>
                <span style={{ fontFamily: 'monospace' }}>{activeLog.client_ip || '—'}</span>

                <span style={{ color: 'var(--fg2)' }}>User-Agent:</span>
                <span style={{ fontSize: 11, color: 'var(--fg2)', wordBreak: 'break-all' }}>{activeLog.user_agent || '—'}</span>

                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.auditLog.fieldModAct')}</span>
                <strong>{activeLog.action_group} · {activeLog.action_name}</strong>

                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.auditLog.fieldTarget')}</span>
                <span style={{ wordBreak: 'break-all' }}>{activeLog.target_res || '—'}</span>

                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.auditLog.fieldQuotaDur')}</span>
                <span>{t('acctOps.auditLog.quotaDurVal', { quota: activeLog.cost_quota, ms: activeLog.duration_ms })}</span>

                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.auditLog.fieldResult')}</span>
                <span style={{ fontWeight: 700, color: activeLog.status === 'SUCCESS' ? '#10b981' : '#ef4444' }}>
                  {activeLog.status}
                </span>
              </div>

              <div style={{ marginTop: 8 }}>
                <div style={{ color: 'var(--fg2)', marginBottom: 4 }}>{t('acctOps.auditLog.fieldPayload')}</div>
                <pre
                  style={{
                    margin: 0,
                    padding: 12,
                    borderRadius: 6,
                    background: 'var(--bg3)',
                    color: 'var(--fg)',
                    fontSize: 12,
                    maxHeight: 220,
                    overflowY: 'auto',
                    overflowX: 'auto',
                    border: '1px solid var(--line)',
                  }}
                >
                  {(() => {
                    try {
                      return JSON.stringify(JSON.parse(activeLog.details_json), null, 2)
                    } catch {
                      return activeLog.details_json
                    }
                  })()}
                </pre>
              </div>
            </div>

            <div style={{ marginTop: 20, textAlign: 'right' }}>
              <button onClick={() => setActiveLog(null)} className="btn btn-secondary">
                {t('acctOps.auditLog.close')}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
