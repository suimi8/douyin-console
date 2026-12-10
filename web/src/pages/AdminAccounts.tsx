import { useEffect, useState, useCallback, useMemo } from 'react'
import { api, ApiError } from '../api'
import type { SaaSUser } from '../types'
import { useAuth } from '../AuthContext'
import { usePlatform } from '../PlatformContext'
import { toast } from '../components/Toast'

interface GlobalAccount {
  account_id: string
  platform?: string
  label?: string
  owner_id?: string
  note?: string
  created_at?: number
  last_used?: number | null
  cookie_count?: number
  enabled?: boolean
  is_default?: boolean
  material?: {
    usable?: boolean
    missing_required?: string[]
    sessionid?: { present: boolean; len: number }
    UIFID?: { present: boolean; len: number }
    webid?: { present: boolean; len: number }
    [k: string]: unknown
  }
}

export default function AdminAccounts() {
  const { user: currentUser } = useAuth()
  const { platforms, getPlatformMeta } = usePlatform()
  const [accounts, setAccounts] = useState<GlobalAccount[]>([])
  const [users, setUsers] = useState<SaaSUser[]>([])
  const [loading, setLoading] = useState(true)
  const [filterOwner, setFilterOwner] = useState<string>('all')
  const [filterPlatform, setFilterPlatform] = useState<string>('all')
  const [checkResult, setCheckResult] = useState<Record<string, { ok?: boolean; hint?: string; busy?: boolean }>>({})
  const [error, setError] = useState<string | null>(null)

  const fetchData = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [acctRes, userRes] = await Promise.all([
        api.get<{ accounts: GlobalAccount[] }>('/api/accounts'),
        api.get<{ users: SaaSUser[] }>('/api/admin/users'),
      ])
      if (acctRes && Array.isArray(acctRes.accounts)) {
        setAccounts(acctRes.accounts)
      }
      if (userRes && Array.isArray(userRes.users)) {
        setUsers(userRes.users)
      }
    } catch (err) {
      if (err instanceof ApiError) setError(err.message)
      else setError('加载全局账号列表失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchData()
  }, [fetchData])

  const userMap = useMemo(() => {
    const map = new Map<string, string>()
    users.forEach((u) => map.set(u.id, u.username))
    return map
  }, [users])

  const filteredAccounts = useMemo(() => {
    return accounts.filter((a) => {
      if (filterOwner !== 'all' && (a.owner_id || 'admin') !== filterOwner) return false
      const plat = String(a.platform || 'douyin').toLowerCase()
      if (filterPlatform !== 'all' && plat !== filterPlatform) return false
      return true
    })
  }, [accounts, filterOwner, filterPlatform])

  const handleCheckLogin = async (accountId: string) => {
    setCheckResult((prev) => ({ ...prev, [accountId]: { busy: true } }))
    try {
      const res = await api.get<{ ok?: boolean; hint?: string; nickname?: string }>(
        `/api/accounts/${encodeURIComponent(accountId)}/login_check`
      )
      setCheckResult((prev) => ({
        ...prev,
        [accountId]: {
          ok: res.ok,
          hint: res.ok ? `登录态有效 (${res.nickname || '已验证'})` : (res.hint || '登录态已失效'),
          busy: false,
        },
      }))
    } catch (err) {
      setCheckResult((prev) => ({
        ...prev,
        [accountId]: { ok: false, hint: err instanceof ApiError ? err.message : '探测异常', busy: false },
      }))
    }
  }

  const handleDeleteAccount = async (accountId: string, ownerName: string) => {
    if (!confirm(`确认要强制删除租户 [${ownerName}] 的账号 (${accountId}) 吗？`)) return
    try {
      await api.delete(`/api/accounts/${encodeURIComponent(accountId)}`)
      fetchData()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : '删除失败')
    }
  }

  if (currentUser?.role !== 'admin') {
    return (
      <div className="card" style={{ padding: 32, textAlign: 'center' }}>
        <h3>需要管理员权限</h3>
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {/* Top Banner */}
      <div className="card" style={{ padding: '20px 24px', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <div>
          <h2 style={{ margin: '0 0 6px', fontSize: 20, fontWeight: 700 }}>
            租户账号资产看板
          </h2>
          <p style={{ margin: 0, fontSize: 13, color: 'var(--text-muted)' }}>
            跨租户与多平台统一监控全部托管账号 · 实时检测登录态与凭据物料健康度
          </p>
        </div>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={{ fontSize: 13, color: 'var(--text-muted)' }}>平台:</span>
          <select
            className="input"
            value={filterPlatform}
            onChange={(e) => setFilterPlatform(e.target.value)}
            style={{ width: 145 }}
          >
            <option value="all">全部平台 ({accounts.length})</option>
            {platforms.map((pl) => (
              <option key={pl.platform_id} value={pl.platform_id}>
                {pl.icon} {pl.name} ({accounts.filter((a) => String(a.platform || 'douyin').toLowerCase() === pl.platform_id).length})
              </option>
            ))}
          </select>
          <span style={{ fontSize: 13, color: 'var(--text-muted)' }}>租户:</span>
          <select
            className="input"
            value={filterOwner}
            onChange={(e) => setFilterOwner(e.target.value)}
            style={{ width: 160 }}
          >
            <option value="all">全部租户 ({accounts.length})</option>
            {users.map((u) => (
              <option key={u.id} value={u.id}>
                {u.username} ({accounts.filter((a) => (a.owner_id || 'admin') === u.id).length})
              </option>
            ))}
          </select>
          <button className="btn btn-secondary" onClick={fetchData} disabled={loading}>
            {loading ? '刷新中...' : '刷新资产'}
          </button>
        </div>
      </div>

      {error && (
        <div style={{ padding: '12px 16px', background: 'rgba(239, 68, 68, 0.1)', color: '#ef4444', borderRadius: 8 }}>
          {error}
        </div>
      )}

      {/* Table */}
      <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'left', fontSize: 13 }}>
          <thead>
            <tr style={{ background: 'var(--bg-secondary, rgba(0,0,0,0.03))', borderBottom: '1px solid var(--border-color)' }}>
              <th style={{ padding: '14px 18px', fontWeight: 600 }}>归属租户</th>
              <th style={{ padding: '14px 18px', fontWeight: 600 }}>账号名称 / ID</th>
              <th style={{ padding: '14px 18px', fontWeight: 600 }}>Cookie 项数</th>
              <th style={{ padding: '14px 18px', fontWeight: 600 }}>签名物料</th>
              <th style={{ padding: '14px 18px', fontWeight: 600 }}>状态</th>
              <th style={{ padding: '14px 18px', fontWeight: 600 }}>添加时间</th>
              <th style={{ padding: '14px 18px', fontWeight: 600 }}>登录态实测</th>
              <th style={{ padding: '14px 18px', fontWeight: 600, textAlign: 'right' }}>操作</th>
            </tr>
          </thead>
          <tbody>
            {filteredAccounts.length === 0 ? (
              <tr>
                <td colSpan={8} style={{ padding: 36, textAlign: 'center', color: 'var(--text-muted)' }}>
                  当前筛选无托管账号
                </td>
              </tr>
            ) : (
              filteredAccounts.map((a) => {
                const ownerName = userMap.get(a.owner_id || 'admin') || a.owner_id || 'admin'
                const check = checkResult[a.account_id]
                const usable = a.material?.usable
                return (
                  <tr key={a.account_id} style={{ borderBottom: '1px solid var(--border-color)' }}>
                    <td style={{ padding: '14px 18px' }}>
                      <span style={{
                        padding: '3px 8px',
                        borderRadius: 12,
                        fontSize: 12,
                        fontWeight: 600,
                        background: a.owner_id === 'admin' ? 'rgba(139, 92, 246, 0.15)' : 'rgba(59, 130, 246, 0.15)',
                        color: a.owner_id === 'admin' ? '#8b5cf6' : '#3b82f6'
                      }}>
                        {ownerName}
                      </span>
                    </td>
                    <td style={{ padding: '14px 18px' }}>
                      {(() => {
                        const pm = getPlatformMeta(a.platform || 'douyin')
                        return (
                          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                            <span style={{ fontWeight: 600 }}>{a.label || a.account_id}</span>
                            <span style={{
                              padding: '1px 6px',
                              borderRadius: 6,
                              fontSize: 11,
                              background: 'var(--bg-secondary, rgba(0,0,0,0.06))',
                              color: 'var(--text-muted)',
                            }}>
                              {pm ? `${pm.icon} ${pm.name}` : (a.platform || 'douyin')}
                            </span>
                          </div>
                        )
                      })()}
                      <div style={{ fontSize: 11, color: 'var(--text-muted)', fontFamily: 'monospace' }}>{a.account_id}</div>
                    </td>
                    <td style={{ padding: '14px 18px' }}>
                      <span style={{ padding: '2px 8px', borderRadius: 6, background: 'var(--bg-secondary)', fontWeight: 600 }}>
                        {a.cookie_count ?? 0} 项
                      </span>
                    </td>
                    <td style={{ padding: '14px 18px' }}>
                      <span style={{
                        padding: '3px 8px',
                        borderRadius: 12,
                        fontSize: 12,
                        fontWeight: 600,
                        background: usable ? 'rgba(16, 185, 129, 0.15)' : 'rgba(239, 68, 68, 0.15)',
                        color: usable ? '#10b981' : '#ef4444'
                      }}>
                        {usable ? '齐全' : '物料缺失'}
                      </span>
                    </td>
                    <td style={{ padding: '14px 18px' }}>
                      <span style={{
                        padding: '3px 8px',
                        borderRadius: 12,
                        fontSize: 12,
                        fontWeight: 600,
                        background: a.enabled ? 'rgba(16, 185, 129, 0.15)' : 'rgba(100, 116, 139, 0.15)',
                        color: a.enabled ? '#10b981' : '#64748b'
                      }}>
                        {a.enabled ? '启用中' : '已停用'}
                      </span>
                    </td>
                    <td style={{ padding: '14px 18px', color: 'var(--text-muted)' }}>
                      {a.created_at ? new Date(a.created_at * 1000).toLocaleString('zh-CN', { hour12: false }) : '—'}
                    </td>
                    <td style={{ padding: '14px 18px' }}>
                      {check ? (
                        <span style={{ fontSize: 12, color: check.ok ? '#10b981' : '#ef4444', fontWeight: 500 }}>
                          {check.busy ? '探测中...' : check.hint}
                        </span>
                      ) : (
                        <button
                          className="btn btn-secondary btn-sm"
                          onClick={() => handleCheckLogin(a.account_id)}
                        >
                          探测有效性
                        </button>
                      )}
                    </td>
                    <td style={{ padding: '14px 18px', textAlign: 'right' }}>
                      <button
                        className="btn btn-secondary btn-sm"
                        style={{ color: '#ef4444' }}
                        onClick={() => handleDeleteAccount(a.account_id, ownerName)}
                      >
                        强制删除
                      </button>
                    </td>
                  </tr>
                )
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}
