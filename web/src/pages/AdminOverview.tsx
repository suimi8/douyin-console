import { useEffect, useState } from 'react'
import { api } from '../api'
import type { SaaSUser, AuditStats } from '../types'
import { Link } from 'react-router-dom'

export default function AdminOverview() {
  const [users, setUsers] = useState<SaaSUser[]>([])
  const [accounts, setAccounts] = useState<any[]>([])
  const [health, setHealth] = useState<any>(null)
  const [auditStats, setAuditStats] = useState<AuditStats | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    Promise.all([
      api.get<{ users: SaaSUser[] }>('/api/admin/users').catch(() => ({ users: [] })),
      api.get<{ accounts: any[] }>('/api/accounts').catch(() => ({ accounts: [] })),
      api.get<any>('/api/health').catch(() => null),
      api.get<{ ok: boolean; stats: AuditStats }>('/api/audit/stats').catch(() => null),
    ]).then(([uRes, aRes, hRes, sRes]) => {
      setUsers(uRes?.users || [])
      setAccounts(aRes?.accounts || [])
      setHealth(hRes)
      if (sRes?.stats) setAuditStats(sRes.stats)
      setLoading(false)
    })
  }, [])

  const totalUsers = users.length
  const activeUsers = users.filter((u) => u.status === 'active').length
  const totalAccounts = accounts.length
  const usableAccounts = accounts.filter((a) => a.material?.usable).length

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {/* Top Banner */}
      <div className="card" style={{ padding: '24px 28px' }}>
        <h2 style={{ margin: '0 0 8px', fontSize: 22, fontWeight: 700 }}>
          SaaS 运营管控看板
        </h2>
        <p style={{ margin: 0, fontSize: 13, color: 'var(--text-muted)' }}>
          全平台多租户会员统计 · 抖音矩阵账号规模 · 操作合规审计流水 · 底层系统运行状态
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
          <div style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 8 }}>托管抖音账号总数</div>
          <div style={{ fontSize: 28, fontWeight: 800, color: '#8b5cf6' }}>{loading ? '...' : totalAccounts}</div>
          <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>
            签名物料齐全: <strong style={{ color: '#10b981' }}>{usableAccounts}</strong> 个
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
            全局穿透监控所有租户绑定的抖音账号 Cookie、签名状态与登录态有效性。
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
