import { useEffect, useState, useCallback, useMemo } from 'react'
import { api, ApiError, localizeApiError } from '../api'
import type { SaaSUser } from '../types'
import { useAuth } from '../AuthContext'
import { platformDisplayName, usePlatform } from '../PlatformContext'
import { toast } from '../components/Toast'
import { getLocaleTag, t, useLang } from '../i18n'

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
  useLang()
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
      else setError(t('acctOps.adminAccts.loadErr'))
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
          hint: res.ok
            ? t('acctOps.adminAccts.loginValid', { name: res.nickname || t('acctOps.adminAccts.verified') })
            : (res.hint ? localizeApiError(res.hint) : t('acctOps.adminAccts.loginInvalid')),
          busy: false,
        },
      }))
    } catch (err) {
      setCheckResult((prev) => ({
        ...prev,
        [accountId]: { ok: false, hint: err instanceof ApiError ? err.message : t('acctOps.adminAccts.probeErr'), busy: false },
      }))
    }
  }

  const handleDeleteAccount = async (accountId: string, ownerName: string) => {
    if (!confirm(t('acctOps.adminAccts.confirmDelete', { owner: ownerName, id: accountId }))) return
    try {
      await api.delete(`/api/accounts/${encodeURIComponent(accountId)}`)
      fetchData()
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : t('acctOps.adminAccts.deleteErr'))
    }
  }

  if (currentUser?.role !== 'admin') {
    return (
      <div className="card" style={{ padding: 32, textAlign: 'center' }}>
        <h3>{t('acctOps.adminAccts.needAdmin')}</h3>
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {/* Top Banner */}
      <div
        className="card"
        style={{
          padding: '20px 24px',
          display: 'flex',
          flexDirection: 'row',
          flexWrap: 'wrap',
          gap: 12,
          justifyContent: 'space-between',
          alignItems: 'center',
        }}
      >
        <div style={{ minWidth: 0, flex: '1 1 260px' }}>
          <h2 style={{ margin: '0 0 6px', fontSize: 20, fontWeight: 700 }}>
            {t('acctOps.adminAccts.title')}
          </h2>
          <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)' }}>
            {t('acctOps.adminAccts.subtitle')}
          </p>
        </div>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={{ fontSize: 13, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.platformLabel')}</span>
          <select
            className="input"
            value={filterPlatform}
            onChange={(e) => setFilterPlatform(e.target.value)}
            style={{ width: 145 }}
          >
            <option value="all">{t('acctOps.adminAccts.allPlatforms', { n: accounts.length })}</option>
            {platforms.map((pl) => (
              <option key={pl.platform_id} value={pl.platform_id}>
                {pl.icon} {platformDisplayName(pl)} ({accounts.filter((a) => String(a.platform || 'douyin').toLowerCase() === pl.platform_id).length})
              </option>
            ))}
          </select>
          <span style={{ fontSize: 13, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.tenantLabel')}</span>
          <select
            className="input"
            value={filterOwner}
            onChange={(e) => setFilterOwner(e.target.value)}
            style={{ width: 160 }}
          >
            <option value="all">{t('acctOps.adminAccts.allTenants', { n: accounts.length })}</option>
            {users.map((u) => (
              <option key={u.id} value={u.id}>
                {u.username} ({accounts.filter((a) => (a.owner_id || 'admin') === u.id).length})
              </option>
            ))}
          </select>
          <button className="btn btn-secondary" style={{ whiteSpace: 'nowrap' }} onClick={fetchData} disabled={loading}>
            {loading ? t('acctOps.adminAccts.refreshing') : t('acctOps.adminAccts.refresh')}
          </button>
        </div>
      </div>

      {error && (
        <div style={{ padding: '12px 16px', background: 'rgba(239, 68, 68, 0.1)', color: '#ef4444', borderRadius: 8 }}>
          {error}
        </div>
      )}

      {/* Table */}
      <div className="card" style={{ padding: 0, overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'left', fontSize: 13 }}>
          <thead>
            <tr style={{ background: 'var(--bg3)', borderBottom: '1px solid var(--line)' }}>
              <th style={{ padding: '14px 18px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.colTenant')}</th>
              <th style={{ padding: '14px 18px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.colAccount')}</th>
              <th style={{ padding: '14px 18px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.colCookies')}</th>
              <th style={{ padding: '14px 18px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.colMaterial')}</th>
              <th style={{ padding: '14px 18px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.colStatus')}</th>
              <th style={{ padding: '14px 18px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.colCreated')}</th>
              <th style={{ padding: '14px 18px', fontWeight: 600, whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.colLoginCheck')}</th>
              <th style={{ padding: '14px 18px', fontWeight: 600, textAlign: 'right', whiteSpace: 'nowrap' }}>{t('acctOps.adminAccts.colActions')}</th>
            </tr>
          </thead>
          <tbody>
            {filteredAccounts.length === 0 ? (
              <tr>
                <td colSpan={8} style={{ padding: 36, textAlign: 'center', color: 'var(--fg2)' }}>
                  {t('acctOps.adminAccts.empty')}
                </td>
              </tr>
            ) : (
              filteredAccounts.map((a) => {
                const ownerName = userMap.get(a.owner_id || 'admin') || a.owner_id || 'admin'
                const check = checkResult[a.account_id]
                const usable = a.material?.usable
                return (
                  <tr key={a.account_id} style={{ borderBottom: '1px solid var(--line)' }}>
                    <td style={{ padding: '14px 18px', whiteSpace: 'nowrap' }}>
                      <span style={{
                        display: 'inline-block',
                        whiteSpace: 'nowrap',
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
                    <td style={{ padding: '14px 18px', minWidth: 180 }}>
                      {(() => {
                        const pm = getPlatformMeta(a.platform || 'douyin')
                        return (
                          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'nowrap' }}>
                            <span style={{ fontWeight: 600, whiteSpace: 'nowrap' }}>{a.label || a.account_id}</span>
                            <span style={{
                              display: 'inline-block',
                              whiteSpace: 'nowrap',
                              padding: '1px 6px',
                              borderRadius: 6,
                              fontSize: 11,
                              background: 'var(--bg3)',
                              color: 'var(--fg2)',
                            }}>
                              {pm ? `${pm.icon} ${platformDisplayName(pm)}` : (a.platform || 'douyin')}
                            </span>
                          </div>
                        )
                      })()}
                      <div style={{ fontSize: 11, color: 'var(--fg2)', fontFamily: 'monospace', whiteSpace: 'nowrap' }}>{a.account_id}</div>
                    </td>
                    <td style={{ padding: '14px 18px', whiteSpace: 'nowrap' }}>
                      <span style={{ display: 'inline-block', whiteSpace: 'nowrap', padding: '2px 8px', borderRadius: 6, background: 'var(--bg3)', fontWeight: 600 }}>
                        {t('acctOps.adminAccts.cookieItems', { n: a.cookie_count ?? 0 })}
                      </span>
                    </td>
                    <td style={{ padding: '14px 18px', whiteSpace: 'nowrap' }}>
                      <span style={{
                        display: 'inline-block',
                        whiteSpace: 'nowrap',
                        padding: '3px 8px',
                        borderRadius: 12,
                        fontSize: 12,
                        fontWeight: 600,
                        background: usable ? 'rgba(16, 185, 129, 0.15)' : 'rgba(239, 68, 68, 0.15)',
                        color: usable ? '#10b981' : '#ef4444'
                      }}>
                        {usable ? t('acctOps.adminAccts.matReady') : t('acctOps.adminAccts.matMissing')}
                      </span>
                    </td>
                    <td style={{ padding: '14px 18px', whiteSpace: 'nowrap' }}>
                      <span style={{
                        display: 'inline-block',
                        whiteSpace: 'nowrap',
                        padding: '3px 8px',
                        borderRadius: 12,
                        fontSize: 12,
                        fontWeight: 600,
                        background: a.enabled ? 'rgba(16, 185, 129, 0.15)' : 'rgba(100, 116, 139, 0.15)',
                        color: a.enabled ? '#10b981' : '#64748b'
                      }}>
                        {a.enabled ? t('acctOps.adminAccts.enabled') : t('acctOps.adminAccts.disabled')}
                      </span>
                    </td>
                    <td style={{ padding: '14px 18px', color: 'var(--fg2)', whiteSpace: 'nowrap' }}>
                      {a.created_at ? new Date(a.created_at * 1000).toLocaleString(getLocaleTag(), { hour12: false }) : '—'}
                    </td>
                    <td style={{ padding: '14px 18px', whiteSpace: 'nowrap' }}>
                      {check ? (
                        <span style={{ fontSize: 12, color: check.ok ? '#10b981' : '#ef4444', fontWeight: 500, whiteSpace: 'nowrap' }}>
                          {check.busy ? t('acctOps.adminAccts.probing') : check.hint}
                        </span>
                      ) : (
                        <button
                          className="btn btn-secondary btn-sm"
                          style={{ whiteSpace: 'nowrap' }}
                          onClick={() => handleCheckLogin(a.account_id)}
                        >
                          {t('acctOps.adminAccts.probeBtn')}
                        </button>
                      )}
                    </td>
                    <td style={{ padding: '14px 18px', textAlign: 'right', whiteSpace: 'nowrap' }}>
                      <button
                        className="btn btn-secondary btn-sm"
                        style={{ color: '#ef4444', whiteSpace: 'nowrap' }}
                        onClick={() => handleDeleteAccount(a.account_id, ownerName)}
                      >
                        {t('acctOps.adminAccts.forceDelete')}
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
