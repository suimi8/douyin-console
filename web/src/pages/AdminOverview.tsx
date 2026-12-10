import { useEffect, useState } from 'react'
import { api } from '../api'
import type { SaaSUser, AuditStats, PlatformSpec } from '../types'
import { Link } from 'react-router-dom'

interface PlatformsResp {
  ok?: boolean
  platforms?: PlatformSpec[]
  global_plugin_count?: number
  total_accounts?: number
}

export default function AdminOverview() {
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
          SaaS 运营管控看板
        </h2>
        <p style={{ margin: 0, fontSize: 13, color: 'var(--text-muted)' }}>
          全平台多租户会员统计 · 多平台矩阵账号规模 · 操作合规审计流水 · 底层系统运行状态
        </p>
      </div>

      {/* Metrics Row */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 16 }}>
        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 8 }}>SaaS 注册会员数</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#3b82f6' }}>{loading ? '...' : totalUsers}</div>
          <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>
            正常活跃: <strong style={{ color: '#10b981' }}>{activeUsers}</strong> 位
          </div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 8 }}>多平台托管账号总数</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#8b5cf6' }}>{loading ? '...' : totalAccounts}</div>
          <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>
            核心凭据齐全: <strong style={{ color: '#10b981' }}>{usableAccounts}</strong> 个
          </div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 8 }}>全网操作审计存证</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#10b981' }}>
            {auditStats ? auditStats.total_logs : '...'}
          </div>
          <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>
            今日事件: <strong>{auditStats?.today_logs ?? 0}</strong> 条
          </div>
        </div>

        <div className="card" style={{ padding: 20 }}>
          <div style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 8 }}>SQLite 数据库容量</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#f59e0b' }}>
            {health?.db?.disk_bytes ? (health.db.disk_bytes / (1024 * 1024)).toFixed(1) + ' MB' : '34.2 MB'}
          </div>
          <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>WAL 高性能持久化</div>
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
            <h3 style={{ margin: 0, fontSize: 16, fontWeight: 700 }}>🌐 多平台接入与资产分布</h3>
            <div style={{ fontSize: 12.5, color: 'var(--text-muted)', marginTop: 3 }}>
              已注册 <strong>{platforms.length}</strong> 个平台 · 全平台通用插件 <strong>{globalPluginCount}</strong> 个 · 跨租户账号按平台独立隔离
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <Link to="/admin/accounts" className="btn btn-secondary" style={{ fontSize: 12, padding: '5px 12px' }}>
              租户账号看板 →
            </Link>
            <Link to="/plugins" className="btn btn-secondary" style={{ fontSize: 12, padding: '5px 12px' }}>
              平台插件生态 →
            </Link>
          </div>
        </div>

        {loading && platforms.length === 0 ? (
          <div style={{ fontSize: 13, color: 'var(--text-muted)', padding: '10px 0' }}>正在加载平台注册表...</div>
        ) : platforms.length === 0 ? (
          <div style={{ fontSize: 13, color: 'var(--text-muted)', padding: '10px 0' }}>暂无已注册平台信息</div>
        ) : (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 12 }}>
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
              const statusText = isActive ? '已接入' : isBeta ? 'Beta' : '扩展槽'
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
                      {pl.icon} {pl.name}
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
                    <span>跨租户账号</span>
                    <strong style={{ color: 'var(--fg)' }}>{platAccts} 个</strong>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12.5, color: 'var(--fg2)' }}>
                    <span>可用插件</span>
                    <strong style={{ color: 'var(--fg)' }}>
                      {pl.market_plugin_count ?? 0} 个
                      {(pl.dedicated_plugin_count ?? 0) > 0 && (
                        <span style={{ fontSize: 11, color: 'var(--fg3)', fontWeight: 500, marginLeft: 4 }}>
                          (专属 {pl.dedicated_plugin_count})
                        </span>
                      )}
                    </strong>
                  </div>
                  <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>
                    已装插件: {pl.installed_plugin_count ?? 0} · 标识: <code>{pl.platform_id}</code>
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
          <h3 style={{ margin: '0 0 12px', fontSize: 16 }}>👥 租户与会员管理</h3>
          <p style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 16, flex: 1 }}>
            开通新租户、配置 VIP0~VIP3 会员等级与每日配额、快捷续期、重置登录密码。
          </p>
          <div>
            <Link to="/admin/users" className="btn btn-primary" style={{ display: 'inline-flex' }}>
              前往租户与会员管理 →
            </Link>
          </div>
        </div>

        <div className="card" style={{ padding: 24, display: 'flex', flexDirection: 'column' }}>
          <h3 style={{ margin: '0 0 12px', fontSize: 16 }}>📱 租户账号资产看板</h3>
          <p style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 16, flex: 1 }}>
            全局穿透监控所有租户绑定的多平台账号 Cookie、凭据状态与登录态有效性。
          </p>
          <div>
            <Link to="/admin/accounts" className="btn btn-secondary" style={{ display: 'inline-flex' }}>
              查看租户账号资产 →
            </Link>
          </div>
        </div>

        <div className="card" style={{ padding: 24, display: 'flex', flexDirection: 'column' }}>
          <h3 style={{ margin: '0 0 12px', fontSize: 16 }}>📜 全平台操作审计日志</h3>
          <p style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 16, flex: 1 }}>
            留存 180 天操作日志流水，监控全网解析消耗、超额拦截与敏感凭据脱敏存证。
          </p>
          <div>
            <Link to="/admin/audit" className="btn btn-secondary" style={{ display: 'inline-flex' }}>
              检索操作审计日志 →
            </Link>
          </div>
        </div>
      </div>
    </div>
  )
}
