import { useEffect, useState, useCallback } from 'react'
import { createPortal } from 'react-dom'
import { api, ApiError } from '../api'
import { exportAuditCsv } from '../utils/download'
import type { AuditLogItem } from '../types'
import { getLocaleTag, t, useLang } from '../i18n'

interface MyAuditModalProps {
  isOpen: boolean
  onClose: () => void
}

export default function MyAuditModal({ isOpen, onClose }: MyAuditModalProps) {
  useLang()
  const [logs, setLogs] = useState<AuditLogItem[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [page, setPage] = useState(1)
  const [total, setTotal] = useState(0)
  const [actionGroup, setActionGroup] = useState('')
  const [status, setStatus] = useState('')
  const [selectedLog, setSelectedLog] = useState<AuditLogItem | null>(null)

  const fetchMyLogs = useCallback(async () => {
    if (!isOpen) return
    setLoading(true)
    setError(null)
    try {
      const params = new URLSearchParams()
      params.set('page', String(page))
      params.set('page_size', '20')
      if (actionGroup) params.set('action_group', actionGroup)
      if (status) params.set('status', status)

      const res = await api.get<{ logs: AuditLogItem[]; total: number }>(`/api/audit/logs?${params.toString()}`)
      if (res && Array.isArray(res.logs)) {
        setLogs(res.logs)
        setTotal(res.total)
      }
    } catch (err) {
      if (err instanceof ApiError) setError(err.message)
      else setError(t('acctOps.myAudit.loadErr'))
    } finally {
      setLoading(false)
    }
  }, [isOpen, page, actionGroup, status])

  useEffect(() => {
    if (isOpen) {
      fetchMyLogs()
    }
  }, [isOpen, fetchMyLogs])

  if (!isOpen) return null

  const handleExport = () => {
    const params = new URLSearchParams()
    if (actionGroup) params.set('action_group', actionGroup)
    if (status) params.set('status', status)
    // P2-4: window.open 顶级导航带不上 X-Console-Token 头 (曾必 401), 改 fetch+blob 下载
    void exportAuditCsv(params)
  }

  const formatTime = (epoch: number) => {
    const d = new Date(epoch * 1000)
    return d.toLocaleString(getLocaleTag(), { hour12: false })
  }

  return createPortal(
    <div
      style={{
        position: 'fixed',
        top: 0,
        left: 0,
        right: 0,
        bottom: 0,
        background: 'rgba(15, 23, 42, 0.65)',
        backdropFilter: 'blur(6px)',
        zIndex: 'var(--z-modal)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 20,
      }}
      onClick={onClose}
    >
      <div
        className="card"
        style={{
          width: '900px',
          maxWidth: '96vw',
          maxHeight: '90vh',
          display: 'flex',
          flexDirection: 'column',
          padding: 0,
          overflow: 'hidden',
          boxShadow: '0 20px 40px rgba(0,0,0,0.3)',
          border: '1px solid var(--line)',
          background: 'var(--bg2)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div
          style={{
            padding: '16px 20px',
            borderBottom: '1px solid var(--line)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            background: 'var(--bg3)',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span style={{ fontSize: 20 }}>📜</span>
            <div>
              <h3 style={{ margin: 0, fontSize: 16, fontWeight: 700 }}>{t('acctOps.myAudit.title')}</h3>
              <p style={{ margin: '2px 0 0', fontSize: 12, color: 'var(--fg2)' }}>
                {t('acctOps.myAudit.subtitle')}
              </p>
            </div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <button
              onClick={handleExport}
              className="btn btn-secondary"
              style={{ fontSize: 12, padding: '4px 10px', height: 30 }}
            >
              {t('acctOps.myAudit.exportCsv')}
            </button>
            <button
              onClick={onClose}
              style={{
                background: 'none',
                border: 'none',
                fontSize: 20,
                cursor: 'pointer',
                color: 'var(--fg2)',
              }}
            >
              ✕
            </button>
          </div>
        </div>

        {/* Filters */}
        <div
          style={{
            padding: '12px 20px',
            display: 'flex',
            alignItems: 'center',
            gap: 12,
            borderBottom: '1px solid var(--line)',
            background: 'var(--bg2)',
            flexWrap: 'wrap',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13 }}>
            <label style={{ color: 'var(--fg2)' }}>{t('acctOps.myAudit.moduleLabel')}</label>
            <select
              value={actionGroup}
              onChange={(e) => {
                setActionGroup(e.target.value)
                setPage(1)
              }}
              style={{
                padding: '4px 8px',
                borderRadius: 4,
                border: '1px solid var(--line)',
                background: 'var(--bg3)',
                color: 'var(--fg)',
                fontSize: 12,
              }}
            >
              <option value="">{t('acctOps.myAudit.allModules')}</option>
              <option value="AUTH">{t('acctOps.myAudit.modAuth')}</option>
              <option value="PARSE">{t('acctOps.myAudit.modParse')}</option>
              <option value="COLLECT">{t('acctOps.myAudit.modCollect')}</option>
              <option value="ACCOUNT">{t('acctOps.myAudit.modAccount')}</option>
              <option value="LIVE">{t('acctOps.myAudit.modLive')}</option>
            </select>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13 }}>
            <label style={{ color: 'var(--fg2)' }}>{t('acctOps.myAudit.statusLabel')}</label>
            <select
              value={status}
              onChange={(e) => {
                setStatus(e.target.value)
                setPage(1)
              }}
              style={{
                padding: '4px 8px',
                borderRadius: 4,
                border: '1px solid var(--line)',
                background: 'var(--bg3)',
                color: 'var(--fg)',
                fontSize: 12,
              }}
            >
              <option value="">{t('acctOps.myAudit.allStatuses')}</option>
              <option value="SUCCESS">{t('acctOps.myAudit.stSuccessOpt')}</option>
              <option value="FAILED">{t('acctOps.myAudit.stFailedOpt')}</option>
              <option value="BLOCKED">{t('acctOps.myAudit.stBlockedOpt')}</option>
            </select>
          </div>

          <div style={{ marginLeft: 'auto', fontSize: 12, color: 'var(--fg2)' }}>
            {t('acctOps.myAudit.totalRecords', { n: total })}
          </div>
        </div>

        {/* Content Table */}
        <div style={{ flex: 1, overflowY: 'auto', padding: '0 20px' }}>
          {error && (
            <div style={{ margin: '16px 0', padding: 12, background: 'rgba(239, 68, 68, 0.1)', color: '#ef4444', borderRadius: 6, fontSize: 13 }}>
              {error}
            </div>
          )}

          {loading ? (
            <div style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)' }}>{t('acctOps.myAudit.loading')}</div>
          ) : logs.length === 0 ? (
            <div style={{ padding: 60, textAlign: 'center', color: 'var(--fg2)' }}>{t('acctOps.myAudit.empty')}</div>
          ) : (
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, textAlign: 'left' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--line)', color: 'var(--fg2)', height: 36 }}>
                  <th style={{ padding: '8px 4px' }}>{t('acctOps.myAudit.colTime')}</th>
                  <th style={{ padding: '8px 4px' }}>{t('acctOps.myAudit.colModule')}</th>
                  <th style={{ padding: '8px 4px' }}>{t('acctOps.myAudit.colAction')}</th>
                  <th style={{ padding: '8px 4px' }}>{t('acctOps.myAudit.colTarget')}</th>
                  <th style={{ padding: '8px 4px' }}>{t('acctOps.myAudit.colQuota')}</th>
                  <th style={{ padding: '8px 4px' }}>{t('acctOps.myAudit.colDuration')}</th>
                  <th style={{ padding: '8px 4px' }}>{t('acctOps.myAudit.colStatus')}</th>
                  <th style={{ padding: '8px 4px', textAlign: 'right' }}>{t('acctOps.myAudit.colOp')}</th>
                </tr>
              </thead>
              <tbody>
                {logs.map((log) => {
                  const isBlocked = log.status === 'BLOCKED'
                  const isSuccess = log.status === 'SUCCESS'

                  return (
                    <tr
                      key={log.id}
                      style={{
                        borderBottom: '1px solid var(--line)',
                        height: 42,
                      }}
                    >
                      <td style={{ padding: '8px 4px', whiteSpace: 'nowrap' }}>
                        {formatTime(log.created_at)}
                      </td>
                      <td style={{ padding: '8px 4px' }}>
                        <span
                          style={{
                            padding: '2px 6px',
                            borderRadius: 3,
                            background: 'var(--bg3)',
                            fontSize: 11,
                            fontWeight: 600,
                          }}
                        >
                          {log.action_group}
                        </span>
                      </td>
                      <td style={{ padding: '8px 4px', fontWeight: 600 }}>{log.action_name}</td>
                      <td
                        style={{
                          padding: '8px 4px',
                          maxWidth: 160,
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                          color: 'var(--fg2)',
                        }}
                        title={log.target_res}
                      >
                        {log.target_res || '—'}
                      </td>
                      <td style={{ padding: '8px 4px' }}>
                        {log.cost_quota > 0 ? (
                          <span style={{ color: '#f59e0b', fontWeight: 700 }}>-{log.cost_quota}</span>
                        ) : (
                          '0'
                        )}
                      </td>
                      <td style={{ padding: '8px 4px', color: 'var(--fg2)' }}>{log.duration_ms}ms</td>
                      <td style={{ padding: '8px 4px' }}>
                        <span
                          style={{
                            padding: '2px 8px',
                            borderRadius: 4,
                            fontSize: 11,
                            fontWeight: 600,
                            background: isSuccess
                              ? 'rgba(16, 185, 129, 0.15)'
                              : isBlocked
                              ? 'rgba(245, 158, 11, 0.15)'
                              : 'rgba(239, 68, 68, 0.15)',
                            color: isSuccess ? '#10b981' : isBlocked ? '#f59e0b' : '#ef4444',
                          }}
                        >
                          {isSuccess ? t('acctOps.myAudit.stSuccess') : isBlocked ? t('acctOps.myAudit.stBlocked') : t('acctOps.myAudit.stFailed')}
                        </span>
                      </td>
                      <td style={{ padding: '8px 4px', textAlign: 'right' }}>
                        <button
                          onClick={() => setSelectedLog(log)}
                          className="btn btn-secondary"
                          style={{ fontSize: 11, padding: '2px 8px', height: 24 }}
                        >
                          {t('acctOps.myAudit.detailBtn')}
                        </button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
        </div>

        {/* Footer Pagination */}
        <div
          style={{
            padding: '12px 20px',
            borderTop: '1px solid var(--line)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            background: 'var(--bg3)',
            fontSize: 12,
          }}
        >
          <div style={{ color: 'var(--fg2)' }}>
            {t('acctOps.myAudit.pageInfo', { page, pages: Math.max(1, Math.ceil(total / 20)) })}
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <button
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              disabled={page <= 1 || loading}
              className="btn btn-secondary"
              style={{ fontSize: 12, padding: '4px 10px', height: 28 }}
            >
              {t('acctOps.myAudit.prevPage')}
            </button>
            <button
              onClick={() => setPage((p) => p + 1)}
              disabled={page * 20 >= total || loading}
              className="btn btn-secondary"
              style={{ fontSize: 12, padding: '4px 10px', height: 28 }}
            >
              {t('acctOps.myAudit.nextPage')}
            </button>
          </div>
        </div>

        {/* Detail Modal */}
        {selectedLog && (
          <div
            style={{
              position: 'fixed',
              top: 0,
              left: 0,
              right: 0,
              bottom: 0,
              background: 'rgba(0,0,0,0.5)',
              zIndex: 'var(--z-modal)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              padding: 20,
            }}
            onClick={() => setSelectedLog(null)}
          >
            <div
              className="card"
              style={{
                width: 500,
                maxWidth: '90vw',
                padding: 20,
                background: 'var(--bg2)',
                border: '1px solid var(--line)',
              }}
              onClick={(e) => e.stopPropagation()}
            >
              <h4 style={{ margin: '0 0 12px', fontSize: 15 }}>{t('acctOps.myAudit.detailTitle', { id: selectedLog.id })}</h4>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8, fontSize: 12 }}>
                <div>
                  <strong>{t('acctOps.myAudit.fieldTime')}</strong> {formatTime(selectedLog.created_at)}
                </div>
                <div>
                  <strong>{t('acctOps.myAudit.fieldModAct')}</strong> {selectedLog.action_group} / {selectedLog.action_name}
                </div>
                <div>
                  <strong>{t('acctOps.myAudit.fieldIp')}</strong> {selectedLog.client_ip}
                </div>
                <div>
                  <strong>{t('acctOps.myAudit.fieldTarget')}</strong> {selectedLog.target_res || '—'}
                </div>
                <div>
                  <strong>{t('acctOps.myAudit.fieldQuota')}</strong> {t('acctOps.myAudit.quotaTimes', { n: selectedLog.cost_quota })}
                </div>
                <div>
                  <strong>{t('acctOps.myAudit.fieldPayload')}</strong>
                  <pre
                    style={{
                      marginTop: 4,
                      padding: 10,
                      borderRadius: 4,
                      background: 'var(--bg3)',
                      color: 'var(--fg)',
                      fontSize: 11,
                      maxHeight: 180,
                      overflowY: 'auto',
                    }}
                  >
                    {(() => {
                      try {
                        return JSON.stringify(JSON.parse(selectedLog.details_json), null, 2)
                      } catch {
                        return selectedLog.details_json
                      }
                    })()}
                  </pre>
                </div>
              </div>
              <div style={{ marginTop: 16, textAlign: 'right' }}>
                <button onClick={() => setSelectedLog(null)} className="btn btn-secondary">
                  {t('acctOps.myAudit.close')}
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>,
    document.body
  )
}
