import { useEffect, useState, useCallback } from 'react'
import { api, ApiError } from '../api'
import { exportAuditCsv } from '../utils/download'
import type { AuditLogItem, AuditStats, SaaSUser } from '../types'

export default function AdminAuditLogs() {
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
      else setError('获取审计日志失败')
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
    return d.toLocaleString('zh-CN', { hour12: false })
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {/* Top Banner */}
      <div className="card" style={{ padding: '24px 28px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
          <div>
            <h2 style={{ margin: '0 0 8px', fontSize: 22, fontWeight: 700, display: 'flex', alignItems: 'center', gap: 10 }}>
              <span>📜</span> 全平台操作审计日志
            </h2>
            <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)' }}>
              合规存证 · 遵照《网络安全法》留存 180 天以上系统操作流水 · 敏感凭据全自动脱敏 · 责任精确归因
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
              🔄 刷新
            </button>
            <button
              onClick={handleExport}
              className="btn btn-primary"
              style={{ fontSize: 13, padding: '6px 14px' }}
            >
              📥 导出审计 CSV
            </button>
          </div>
        </div>
      </div>

      {/* Metrics Row */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 16 }}>
        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--fg2)', marginBottom: 8 }}>全平台历史操作总量</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#3b82f6' }}>
            {stats ? stats.total_logs : '...'}
          </div>
          <div style={{ fontSize: 12, color: 'var(--fg3)', marginTop: 4 }}>持续合规写入中</div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--fg2)', marginBottom: 8 }}>今日操作活跃流水</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#10b981' }}>
            {stats ? stats.today_logs : '...'}
          </div>
          <div style={{ fontSize: 12, color: 'var(--fg3)', marginTop: 4 }}>今日产生事件</div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--fg2)', marginBottom: 8 }}>今日全网配额消耗</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#f59e0b' }}>
            {stats ? stats.today_quota_cost : '...'} 次
          </div>
          <div style={{ fontSize: 12, color: 'var(--fg3)', marginTop: 4 }}>解析与采集点数</div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--fg2)', marginBottom: 8 }}>拦截与失败事件</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#ef4444' }}>
            {stats ? stats.failed_count : '...'}
          </div>
          <div style={{ fontSize: 12, color: 'var(--fg3)', marginTop: 4 }}>超额阻断与风控拦截</div>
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
          <label style={{ color: 'var(--fg2)', fontWeight: 600, whiteSpace: 'nowrap' }}>操作用户:</label>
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
            <option value="">全部用户</option>
            {users.map((u) => (
              <option key={u.id} value={u.id}>
                {u.username} ({u.role === 'admin' ? '管理员' : u.vip_badge || '会员'})
              </option>
            ))}
          </select>
        </div>

        {/* Module filter */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, flexShrink: 0 }}>
          <label style={{ color: 'var(--fg2)', fontWeight: 600, whiteSpace: 'nowrap' }}>业务模块:</label>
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
            <option value="">全部模块</option>
            <option value="PARSE">🎨 创作者 · 解析服务 (PARSE)</option>
            <option value="COLLECT">🎨 创作者 · 批量采集 (COLLECT)</option>
            <option value="EXPORT">🎨 创作者 · 数据导出 (EXPORT)</option>
            <option value="LIVE">🎨 创作者 · 直播监控 (LIVE)</option>
            <option value="RECORD">🎨 创作者 · 直播录像 (RECORD)</option>
            <option value="IM">🎨 创作者 · 智能私信 (IM)</option>
            <option value="AI">🎨 创作者 · AI 创作 (AI)</option>
            <option value="ACCOUNT">👤 个人中心 · 账号管理 (ACCOUNT)</option>
            <option value="AUTH">👤 个人中心 · 密码安全 (AUTH)</option>
            <option value="USER_CENTER">👤 个人中心 · 个人配置 (USER)</option>
            <option value="VIP">👥 SaaS运营 · 会员特权 (VIP)</option>
            <option value="ADMIN">👥 SaaS运营 · 租户管理 (ADMIN)</option>
            <option value="SETTINGS">⚙️ 技术运维 · 系统配置 (SETTINGS)</option>
            <option value="PLUGIN">⚙️ 技术运维 · 插件管理 (PLUGIN)</option>
            <option value="ALERT">⚙️ 技术运维 · 告警运维 (ALERT)</option>
            <option value="AUDIT">📜 合规审计 · 存证日志 (AUDIT)</option>
          </select>
        </div>

        {/* Status filter */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, flexShrink: 0 }}>
          <label style={{ color: 'var(--fg2)', fontWeight: 600, whiteSpace: 'nowrap' }}>状态:</label>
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
            <option value="">全部状态</option>
            <option value="SUCCESS">成功 (SUCCESS)</option>
            <option value="FAILED">失败 (FAILED)</option>
            <option value="BLOCKED">超额拦截 (BLOCKED)</option>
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
            placeholder="搜索用户名、动作、目标资源或详情..."
            style={{ flex: 1, padding: '6px 12px', fontSize: 13, borderRadius: 6, minWidth: 160 }}
          />
          <button
            onClick={() => setPage(1)}
            className="btn btn-primary"
            style={{ padding: '6px 14px', fontSize: 13, whiteSpace: 'nowrap', borderRadius: 6 }}
          >
            🔍 搜索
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
              title="重置全部筛选条件"
            >
              重置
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

        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13, textAlign: 'left' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--line)', background: 'var(--bg3)', height: 40, color: 'var(--fg2)' }}>
                <th style={{ padding: '10px 16px' }}>时间戳</th>
                <th style={{ padding: '10px 12px' }}>操作用户</th>
                <th style={{ padding: '10px 12px' }}>客户端 IP</th>
                <th style={{ padding: '10px 12px' }}>模块</th>
                <th style={{ padding: '10px 12px' }}>行为动作</th>
                <th style={{ padding: '10px 12px' }}>目标资源</th>
                <th style={{ padding: '10px 12px' }}>配额消耗</th>
                <th style={{ padding: '10px 12px' }}>耗时</th>
                <th style={{ padding: '10px 12px' }}>状态</th>
                <th style={{ padding: '10px 16px', textAlign: 'right' }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={10} style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)' }}>
                    正在检索全平台审计记录...
                  </td>
                </tr>
              ) : logs.length === 0 ? (
                <tr>
                  <td colSpan={10} style={{ padding: 60, textAlign: 'center', color: 'var(--fg2)' }}>
                    未匹配到任何操作日志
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
                        height: 46,
                        transition: 'background 0.15s ease',
                      }}
                      onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--bg3)')}
                      onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
                    >
                      <td style={{ padding: '10px 16px', whiteSpace: 'nowrap', color: 'var(--fg2)', fontSize: 12 }}>
                        {formatTime(log.created_at)}
                      </td>
                      <td style={{ padding: '10px 12px', whiteSpace: 'nowrap' }}>
                        <div style={{ fontWeight: 600 }}>{log.username}</div>
                        <div style={{ fontSize: 10, color: 'var(--fg3)' }}>{log.user_id}</div>
                      </td>
                      <td style={{ padding: '10px 12px', whiteSpace: 'nowrap', fontFamily: 'monospace', fontSize: 12 }}>
                        {log.client_ip || '—'}
                      </td>
                      <td style={{ padding: '10px 12px' }}>
                        <span
                          style={{
                            padding: '2px 8px',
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
                      <td style={{ padding: '10px 12px', fontWeight: 600 }}>
                        {log.action_name}
                      </td>
                      <td
                        style={{
                          padding: '10px 12px',
                          maxWidth: 220,
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                          color: 'var(--fg2)',
                        }}
                        title={log.target_res}
                      >
                        {log.target_res || '—'}
                      </td>
                      <td style={{ padding: '10px 12px' }}>
                        {log.cost_quota > 0 ? (
                          <span style={{ color: '#f59e0b', fontWeight: 700 }}>-{log.cost_quota}</span>
                        ) : (
                          '0'
                        )}
                      </td>
                      <td style={{ padding: '10px 12px', color: 'var(--fg2)', fontSize: 12 }}>
                        {log.duration_ms}ms
                      </td>
                      <td style={{ padding: '10px 12px' }}>
                        <span
                          style={{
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
                          {isSuccess ? '成功' : isBlocked ? '拦截/超限' : '失败'}
                        </span>
                      </td>
                      <td style={{ padding: '10px 16px', textAlign: 'right' }}>
                        <button
                          onClick={() => setActiveLog(log)}
                          className="btn btn-secondary"
                          style={{ padding: '3px 10px', fontSize: 12 }}
                        >
                          详情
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
            background: 'var(--bg3)',
            fontSize: 13,
          }}
        >
          <div style={{ color: 'var(--fg2)' }}>
            显示第 <strong>{(page - 1) * pageSize + 1}</strong> - <strong>{Math.min(page * pageSize, total)}</strong> 条 · 全网共 <strong>{total}</strong> 条记录
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <button
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              disabled={page <= 1 || loading}
              className="btn btn-secondary"
              style={{ padding: '4px 12px', fontSize: 13 }}
            >
              上一页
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
              下一页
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
            zIndex: 9999,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 20,
          }}
          onClick={() => setActiveLog(null)}
        >
          <div
            className="card"
            style={{
              width: 580,
              maxWidth: '92vw',
              padding: 24,
              background: 'var(--bg2)',
              border: '1px solid var(--line)',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
              <h3 style={{ margin: 0, fontSize: 17, fontWeight: 700 }}>审计日志详情 #{activeLog.id}</h3>
              <button
                onClick={() => setActiveLog(null)}
                style={{ background: 'none', border: 'none', fontSize: 20, cursor: 'pointer', color: 'var(--fg2)' }}
              >
                ✕
              </button>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, fontSize: 13 }}>
              <div style={{ display: 'grid', gridTemplateColumns: '120px 1fr', gap: 8 }}>
                <span style={{ color: 'var(--fg2)' }}>记录时间:</span>
                <strong>{formatTime(activeLog.created_at)}</strong>

                <span style={{ color: 'var(--fg2)' }}>操作用户:</span>
                <strong>{activeLog.username} (ID: {activeLog.user_id}, 角色: {activeLog.role})</strong>

                <span style={{ color: 'var(--fg2)' }}>客户端 IP:</span>
                <span style={{ fontFamily: 'monospace' }}>{activeLog.client_ip || '—'}</span>

                <span style={{ color: 'var(--fg2)' }}>User-Agent:</span>
                <span style={{ fontSize: 11, color: 'var(--fg2)', wordBreak: 'break-all' }}>{activeLog.user_agent || '—'}</span>

                <span style={{ color: 'var(--fg2)' }}>业务模块/动作:</span>
                <strong>{activeLog.action_group} · {activeLog.action_name}</strong>

                <span style={{ color: 'var(--fg2)' }}>目标资源:</span>
                <span style={{ wordBreak: 'break-all' }}>{activeLog.target_res || '—'}</span>

                <span style={{ color: 'var(--fg2)' }}>配额与耗时:</span>
                <span>消耗配额 {activeLog.cost_quota} 次 · 耗时 {activeLog.duration_ms} ms</span>

                <span style={{ color: 'var(--fg2)' }}>执行结果:</span>
                <span style={{ fontWeight: 700, color: activeLog.status === 'SUCCESS' ? '#10b981' : '#ef4444' }}>
                  {activeLog.status}
                </span>
              </div>

              <div style={{ marginTop: 8 }}>
                <div style={{ color: 'var(--fg2)', marginBottom: 4 }}>结构化上下文 (已脱敏保护):</div>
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
                关闭
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
