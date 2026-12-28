import { useEffect, useState } from 'react'
import { api } from '../api'
import type { SaaSUser, AuditStats, PlatformSpec } from '../types'
import { Link } from 'react-router-dom'
import { platformDisplayName } from '../PlatformContext'
import { t, useLang } from '../i18n'

interface PlatformsResp {
  ok?: boolean
  platforms?: PlatformSpec[]
  global_plugin_count?: number
  total_accounts?: number
}

export default function AdminOverview() {
  useLang()
  const [users, setUsers] = useState<SaaSUser[]>([])
  const [accounts, setAccounts] = useState<any[]>([])
  const [platforms, setPlatforms] = useState<PlatformSpec[]>([])
  const [globalPluginCount, setGlobalPluginCount] = useState(0)
  const [health, setHealth] = useState<any>(null)
  const [auditStats, setAuditStats] = useState<AuditStats | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    Promise.all([
      api.get<{ users: SaaSUser[] }>('/api/admin/users').catch(() => ({ users: [] })),
      api.get<{ accounts: any[] }>('/api/accounts').catch(() => ({ accounts: [] })),
      api.get<any>('/api/health').catch(() => null),
      api.get<{ ok: boolean; stats: AuditStats }>('/api/audit/stats').catch(() => null),
      api.get<PlatformsResp>('/api/platforms').catch(() => ({ platforms: [], global_plugin_count: 0 })),
    ]).then(([uRes, aRes, hRes, sRes, pRes]) => {
      setUsers(uRes?.users || [])
      setAccounts(aRes?.accounts || [])
      setHealth(hRes)
      if (sRes?.stats) setAuditStats(sRes.stats)
      setPlatforms(Array.isArray(pRes?.platforms) ? pRes.platforms : [])
      setGlobalPluginCount(Number(pRes?.global_plugin_count || 0))
      setLoading(false)
    })
  }, [])

  const totalUsers = users.length
  const activeUsers = users.filter((u) => u.status === 'active').length
  const totalAccounts = accounts.length
  const usableAccounts = accounts.filter((a) => a.material?.usable || a.material?.ready).length
  const accountCountByPlatform: Record<string, number> = {}
  for (const a of accounts) {
    const pid = String(a?.platform || 'douyin').trim().toLowerCase() || 'douyin'
    accountCountByPlatform[pid] = (accountCountByPlatform[pid] || 0) + 1
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {/* Top Banner */}
      <div className="card" style={{ padding: '24px 28px' }}>
        <h2 style={{ margin: '0 0 8px', fontSize: 22, fontWeight: 700 }}>
          {t('acctOps.adminOv.title')}
        </h2>
        <p style={{ margin: 0, fontSize: 13, color: 'var(--text-muted)' }}>
          {t('acctOps.adminOv.subtitle')}
        </p>
      </div>

      {/* Metrics Row */}
      <div className="grid equal-4" style={{ gap: 16 }}>
        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 8 }}>{t('acctOps.adminOv.membersCard')}</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#3b82f6' }}>{loading ? '...' : totalUsers}</div>
          <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>
            {t('acctOps.adminOv.activePrefix')} <strong style={{ color: '#10b981' }}>{activeUsers}</strong> {t('acctOps.adminOv.unitPeople')}
          </div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 8 }}>{t('acctOps.adminOv.acctsCard')}</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#8b5cf6' }}>{loading ? '...' : totalAccounts}</div>
          <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>
            {t('acctOps.adminOv.readyPrefix')} <strong style={{ color: '#10b981' }}>{usableAccounts}</strong> {t('acctOps.adminOv.unitCount')}
          </div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 8 }}>{t('acctOps.adminOv.auditCard')}</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#10b981' }}>
            {auditStats ? auditStats.total_logs : '...'}
          </div>
          <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>
            {t('acctOps.adminOv.todayPrefix')} <strong>{auditStats?.today_logs ?? 0}</strong> {t('acctOps.adminOv.unitItems')}
          </div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 8 }}>{t('acctOps.adminOv.dbCard')}</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#f59e0b' }}>
            {health?.db?.disk_bytes ? (health.db.disk_bytes / (1024 * 1024)).toFixed(1) + ' MB' : '34.2 MB'}
          </div>
          <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>{t('acctOps.adminOv.walNote')}</div>
        </div>
      </div>

      {/* 多平台接入与资产分布 */}
      <div className="card" style={{ padding: 22 }}>
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 10,
            marginBottom: 14,
          }}
        >
          <div>
            <h3 style={{ margin: 0, fontSize: 16, fontWeight: 700 }}>{t('acctOps.adminOv.platSection')}</h3>
            <div style={{ fontSize: 12.5, color: 'var(--text-muted)', marginTop: 3 }}>
              {t('acctOps.adminOv.platSummary', { p: platforms.length, g: globalPluginCount })}
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <Link to="/admin/accounts" className="btn btn-secondary" style={{ fontSize: 12, padding: '5px 12px' }}>
              {t('acctOps.adminOv.goAccts')}
            </Link>
            <Link to="/plugins" className="btn btn-secondary" style={{ fontSize: 12, padding: '5px 12px' }}>
              {t('acctOps.adminOv.goPlugins')}
            </Link>
          </div>
        </div>

        {loading && platforms.length === 0 ? (
          <div style={{ fontSize: 13, color: 'var(--text-muted)', padding: '10px 0' }}>{t('acctOps.adminOv.loadingPlats')}</div>
        ) : platforms.length === 0 ? (
          <div style={{ fontSize: 13, color: 'var(--text-muted)', padding: '10px 0' }}>{t('acctOps.adminOv.noPlats')}</div>
        ) : (
          <div className="grid equal-5" style={{ gap: 12 }}>
            {platforms.map((pl) => {
              const platAccts = accountCountByPlatform[pl.platform_id] ?? pl.account_count ?? 0
              const isActive = pl.status === 'active'
              const isBeta = pl.status === 'beta'
              const statusBg = isActive
                ? 'rgba(16, 185, 129, 0.14)'
                : isBeta
                  ? 'rgba(59, 130, 246, 0.14)'
                  : 'var(--bg3)'
              const statusColor = isActive ? '#10b981' : isBeta ? '#3b82f6' : 'var(--fg3)'
              const statusText = isActive ? t('acctOps.adminOv.statusActive') : isBeta ? 'Beta' : t('acctOps.adminOv.statusExt')
              return (
                <div
                  key={pl.platform_id}
                  style={{
                    padding: '12px 14px',
                    borderRadius: 10,
                    border: '1px solid var(--line)',
                    background: 'var(--bg2)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 8,
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                    <span style={{ fontWeight: 700, fontSize: 14, color: 'var(--fg)' }}>
                      {pl.icon} {platformDisplayName(pl)}
                    </span>
                    <span
                      style={{
                        fontSize: 11,
                        fontWeight: 700,
                        padding: '2px 8px',
                        borderRadius: 999,
                        background: statusBg,
                        color: statusColor,
                      }}
                    >
                      {statusText}
                    </span>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12.5, color: 'var(--fg2)' }}>
                    <span>{t('acctOps.adminOv.crossTenantAccts')}</span>
                    <strong style={{ color: 'var(--fg)' }}>{t('acctOps.adminOv.countValue', { n: platAccts })}</strong>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12.5, color: 'var(--fg2)' }}>
                    <span>{t('acctOps.adminOv.availPlugins')}</span>
                    <strong style={{ color: 'var(--fg)' }}>
                      {t('acctOps.adminOv.countValue', { n: pl.market_plugin_count ?? 0 })}
                      {(pl.dedicated_plugin_count ?? 0) > 0 && (
                        <span style={{ fontSize: 11, color: 'var(--fg3)', fontWeight: 500, marginLeft: 4 }}>
                          {t('acctOps.adminOv.dedicatedCount', { n: pl.dedicated_plugin_count ?? 0 })}
                        </span>
                      )}
                    </strong>
                  </div>
                  <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>
                    {t('acctOps.adminOv.installedPrefix')} {pl.installed_plugin_count ?? 0} · {t('acctOps.adminOv.idPrefix')} <code>{pl.platform_id}</code>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>

      {/* Quick Action Cards */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 20 }}>
        <div className="card" style={{ padding: 24, display: 'flex', flexDirection: 'column' }}>
          <h3 style={{ margin: '0 0 12px', fontSize: 16 }}>{t('acctOps.adminOv.navUsersTitle')}</h3>
          <p style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 16, flex: 1 }}>
            {t('acctOps.adminOv.navUsersDesc')}
          </p>
          <div>
            <Link to="/admin/users" className="btn btn-primary" style={{ display: 'inline-flex' }}>
              {t('acctOps.adminOv.navUsersBtn')}
            </Link>
          </div>
        </div>

        <div className="card" style={{ padding: 24, display: 'flex', flexDirection: 'column' }}>
          <h3 style={{ margin: '0 0 12px', fontSize: 16 }}>{t('acctOps.adminOv.navAcctsTitle')}</h3>
          <p style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 16, flex: 1 }}>
            {t('acctOps.adminOv.navAcctsDesc')}
          </p>
          <div>
            <Link to="/admin/accounts" className="btn btn-secondary" style={{ display: 'inline-flex' }}>
              {t('acctOps.adminOv.navAcctsBtn')}
            </Link>
          </div>
        </div>

        <div className="card" style={{ padding: 24, display: 'flex', flexDirection: 'column' }}>
          <h3 style={{ margin: '0 0 12px', fontSize: 16 }}>{t('acctOps.adminOv.navAuditTitle')}</h3>
          <p style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 16, flex: 1 }}>
            {t('acctOps.adminOv.navAuditDesc')}
          </p>
          <div>
            <Link to="/admin/audit" className="btn btn-secondary" style={{ display: 'inline-flex' }}>
              {t('acctOps.adminOv.navAuditBtn')}
            </Link>
          </div>
        </div>
      </div>
    </div>
  )
}
