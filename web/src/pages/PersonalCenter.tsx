import { useEffect, useState, useCallback, useMemo } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate, useLocation } from 'react-router-dom'
import { useAuth } from '../AuthContext'
import { useAccount } from '../AccountContext'
import { usePlatform } from '../PlatformContext'
import { api, ApiError } from '../api'
import { exportAuditCsv } from '../utils/download'
import type { UserVIPProfile, AuditLogItem } from '../types'
import { toast } from '../components/Toast'
import Accounts from './Accounts'

interface PersonalCenterProps {
  defaultTab?: 'profile' | 'vip' | 'accounts' | 'audit' | 'security'
}

export default function PersonalCenter({ defaultTab }: PersonalCenterProps) {
  const { user, refreshUser, changePassword } = useAuth()
  const { allAccounts } = useAccount()
  const { platforms } = usePlatform()
  const navigate = useNavigate()
  const loc = useLocation()

  const platformAccountBreakdown = useMemo(() => {
    const counts = new Map<string, number>()
    for (const acc of allAccounts) {
      const pid = String(acc.platform || 'douyin').trim().toLowerCase() || 'douyin'
      counts.set(pid, (counts.get(pid) || 0) + 1)
    }
    const items = platforms.map((pl) => ({
      platform_id: pl.platform_id,
      name: pl.name,
      icon: pl.icon || '🔌',
      color: pl.color || '#6366f1',
      status: pl.status,
      count: counts.get(pl.platform_id) || 0,
    }))
    for (const [pid, count] of counts.entries()) {
      if (!items.some((x) => x.platform_id === pid)) {
        items.push({
          platform_id: pid,
          name: pid,
          icon: '🔌',
          color: '#6366f1',
          status: 'active',
          count,
        })
      }
    }
    return items
  }, [platforms, allAccounts])

  // 当通过 KeepAlive 路由传入 defaultTab 时，始终锚定在该槽位自己的 tab，
  // 杜绝 /user/profile 与 /user/accounts 切换时隐藏实例也挂载重复的 <Accounts /> 或重复请求。
  const tab = useMemo(() => {
    if (defaultTab) return defaultTab
    const p = loc.pathname
    if (p === '/user/vip') return 'vip'
    if (p === '/user/accounts' || p.startsWith('/user/accounts/')) return 'accounts'
    if (p === '/user/audit') return 'audit'
    if (p === '/user/security') return 'security'
    return 'profile'
  }, [loc.pathname, defaultTab])

  const isSlotActive = useMemo(() => {
    const p = loc.pathname
    if (tab === 'profile') return p === '/user/profile' || p === '/user/center'
    if (tab === 'accounts') return p === '/user/accounts' || p.startsWith('/user/accounts/')
    return p === `/user/${tab}`
  }, [loc.pathname, tab])

  // VIP profile
  const [vipProfile, setVipProfile] = useState<UserVIPProfile | null>(null)

  // Audit logs
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([])
  const [auditLoading, setAuditLoading] = useState(false)
  const [auditTotal, setAuditTotal] = useState(0)
  const [auditPage, setAuditPage] = useState(1)
  const [auditGroup, setAuditGroup] = useState('')
  const [auditStatus, setAuditStatus] = useState('')
  const [selectedAuditLog, setSelectedAuditLog] = useState<AuditLogItem | null>(null)

  // Password change
  const [oldPassword, setOldPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [pwdError, setPwdError] = useState<string | null>(null)
  const [pwdSuccess, setPwdSuccess] = useState<string | null>(null)
  const [pwdBusy, setPwdBusy] = useState(false)

  // Fetch VIP
  const fetchVip = useCallback(async () => {
    try {
      const res = await api.get<{ ok: boolean; vip: UserVIPProfile }>('/api/user/vip')
      if (res && res.vip) {
        setVipProfile(res.vip)
      }
    } catch {}
  }, [])

  // Fetch Audit Logs
  const fetchAuditLogs = useCallback(async () => {
    setAuditLoading(true)
    try {
      const params = new URLSearchParams()
      params.set('page', String(auditPage))
      params.set('page_size', '20')
      if (auditGroup) params.set('action_group', auditGroup)
      if (auditStatus) params.set('status', auditStatus)

      const res = await api.get<{ ok: boolean; logs: AuditLogItem[]; total: number }>(
        `/api/audit/logs?${params.toString()}`
      )
      if (res && Array.isArray(res.logs)) {
        setAuditLogs(res.logs)
        setAuditTotal(res.total)
      }
    } catch {}
    finally {
      setAuditLoading(false)
    }
  }, [auditPage, auditGroup, auditStatus])

  useEffect(() => {
    if (isSlotActive) {
      void fetchVip()
    }
  }, [isSlotActive, fetchVip])

  useEffect(() => {
    if (tab === 'audit' && isSlotActive) {
      void fetchAuditLogs()
    }
  }, [tab, isSlotActive, fetchAuditLogs])

  if (!user) return null

  const effectiveVipLevel = vipProfile?.vip_level ?? user.vip_level ?? 0
  const isAdmin = user.role === 'admin' || effectiveVipLevel >= 99
  const currentTier = isAdmin ? 99 : effectiveVipLevel
  const isUnlimited = user.quota_daily_limit === -1 || isAdmin
  const limit = user.quota_daily_limit ?? 20
  const used = user.quota_daily_used ?? 0
  const quotaPercent = isUnlimited ? 100 : Math.min(100, Math.round((used / limit) * 100))

  const handlePasswordSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setPwdError(null)
    setPwdSuccess(null)
    if (!oldPassword.trim() || !newPassword.trim()) {
      setPwdError('请填写完整密码')
      return
    }
    if (newPassword.trim().length < 6) {
      setPwdError('新密码至少为 6 个字符')
      return
    }
    if (newPassword.trim() !== confirmPassword.trim()) {
      setPwdError('两次输入的新密码不一致')
      return
    }
    setPwdBusy(true)
    try {
      await changePassword(oldPassword.trim(), newPassword.trim())
      setPwdSuccess('密码修改成功，请妥善保管新密码！')
      setOldPassword('')
      setNewPassword('')
      setConfirmPassword('')
      refreshUser()
    } catch (err) {
      if (err instanceof ApiError) setPwdError(err.message)
      else setPwdError('修改密码失败')
    } finally {
      setPwdBusy(false)
    }
  }

  const handleExportAudit = () => {
    const params = new URLSearchParams()
    if (auditGroup) params.set('action_group', auditGroup)
    if (auditStatus) params.set('status', auditStatus)
    // P2-4: window.open 顶级导航带不上 X-Console-Token 头 (曾必 401), 改 fetch+blob 下载
    void exportAuditCsv(params)
  }

  const formatTime = (epoch: number) => {
    const d = new Date(epoch * 1000)
    return d.toLocaleString('zh-CN', { hour12: false })
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {/* 顶部个人身份名片 */}
      <div className="card" style={{ padding: '24px 28px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 16 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 16 }}>
            <div style={{
              width: 54,
              height: 54,
              borderRadius: '50%',
              background: isAdmin
                ? 'linear-gradient(135deg, #8b5cf6, #ec4899)'
                : 'linear-gradient(135deg, #3b82f6, #06b6d4)',
              color: '#fff',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              fontSize: 22,
              fontWeight: 800,
              boxShadow: '0 4px 12px rgba(0,0,0,0.15)',
            }}>
              {user.username.slice(0, 1).toUpperCase()}
            </div>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 4 }}>
                <h2 style={{ margin: 0, fontSize: 22, fontWeight: 800, color: 'var(--fg)' }}>
                  {user.username}
                </h2>
                <span style={{
                  padding: '2px 10px',
                  borderRadius: 12,
                  fontSize: 12,
                  fontWeight: 700,
                  background: isAdmin ? 'rgba(139, 92, 246, 0.15)' : 'rgba(59, 130, 246, 0.15)',
                  color: isAdmin ? '#8b5cf6' : '#2563eb',
                }}>
                  {isAdmin ? '系统管理员' : 'SaaS 独立租户'}
                </span>
                <span style={{
                  padding: '2px 10px',
                  borderRadius: 12,
                  fontSize: 12,
                  fontWeight: 700,
                  background: (user.vip_level ?? 0) >= 3
                    ? 'rgba(245, 158, 11, 0.15)'
                    : (user.vip_level ?? 0) >= 2
                    ? 'rgba(139, 92, 246, 0.15)'
                    : 'rgba(59, 130, 246, 0.15)',
                  color: (user.vip_level ?? 0) >= 3
                    ? '#d97706'
                    : (user.vip_level ?? 0) >= 2
                    ? '#8b5cf6'
                    : '#2563eb',
                }}>
                  {user.vip_badge || 'VIP0 体验版'}
                </span>
              </div>
              <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)' }}>
                租户编号: <code style={{ color: 'var(--fg)' }}>{user.id}</code> · 注册时间: {formatTime(user.created_at)}
              </p>
            </div>
          </div>

          <div style={{ display: 'flex', gap: 10 }}>
            <button
              onClick={() => {
                refreshUser()
                fetchVip()
              }}
              className="btn btn-secondary"
              style={{ fontSize: 13, padding: '6px 14px' }}
            >
              🔄 刷新资料
            </button>
          </div>
        </div>

        {/* 核心指标统计带 */}
        <div style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
          gap: 14,
          marginTop: 20,
          paddingTop: 16,
          borderTop: '1px solid var(--line)',
        }}>
          <div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>当前会员等级</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--fg)' }}>
              {user.vip_name || user.vip_badge || 'VIP0 体验'}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
              {user.vip_expire_at ? `剩余 ${user.days_left ?? 0} 天到期` : '永久有效'}
            </div>
          </div>

          <div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>今日解析配额</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: isUnlimited ? '#10b981' : quotaPercent >= 90 ? '#ef4444' : '#3b82f6' }}>
              {isUnlimited ? '无限制' : `${used} / ${limit} 次`}
            </div>
            {!isUnlimited && (
              <div style={{ width: '100%', height: 4, borderRadius: 2, background: 'var(--line)', marginTop: 6, overflow: 'hidden' }}>
                <div style={{ width: `${quotaPercent}%`, height: '100%', background: quotaPercent >= 90 ? '#ef4444' : '#3b82f6' }} />
              </div>
            )}
          </div>

          <div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>多平台账号托管配额</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--fg)' }}>
              {isAdmin ? '无限制' : `${allAccounts.length || (user.account_count ?? 0)} / ${user.max_accounts ?? 1} 个`}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
              多平台已绑定账号独立归属
            </div>
          </div>

          <div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>采集并发性能</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: '#8b5cf6' }}>
              {user.max_concurrency ?? 1} 线程
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
              多任务并行提速
            </div>
          </div>
        </div>
      </div>

      {/* Tab 1: Profile */}
      {tab === 'profile' && (
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 20 }}>
          <div className="card" style={{ padding: 24 }}>
            <h3 style={{ margin: '0 0 16px', fontSize: 16, fontWeight: 700 }}>租户基础信息</h3>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 12, fontSize: 13 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>登录账号</span>
                <strong>{user.username}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>系统角色</span>
                <span>{isAdmin ? '系统管理员 (admin)' : 'SaaS 普通租户 (user)'}</span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>账号状态</span>
                <span style={{ color: user.status === 'active' ? '#10b981' : '#ef4444', fontWeight: 600 }}>
                  {user.status === 'active' ? '正常活跃' : '已禁用'}
                </span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>注册时间</span>
                <span>{formatTime(user.created_at)}</span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--fg2)' }}>最近登录时间</span>
                <span>{user.last_login_at ? formatTime(user.last_login_at) : '首次登录'}</span>
              </div>
            </div>
          </div>

          <div className="card" style={{ padding: 24 }}>
            <h3 style={{ margin: '0 0 16px', fontSize: 16, fontWeight: 700 }}>当前等级权益摘要</h3>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 12, fontSize: 13 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>会员等级名称</span>
                <strong style={{ color: '#3b82f6' }}>{user.vip_name || user.vip_badge}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>每日解析限额</span>
                <strong>{isUnlimited ? '无限制' : `${user.quota_daily_limit ?? 20} 次 / 天`}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>多平台账号绑定上限</span>
                <strong>{isAdmin ? '无限制' : `${user.max_accounts ?? 1} 个`}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--fg2)' }}>快捷升级或续期</span>
                <button
                  onClick={() => navigate('/user/vip')}
                  className="btn btn-primary"
                  style={{ fontSize: 12, padding: '2px 10px' }}
                >
                  查看权益对比表 →
                </button>
              </div>
            </div>
          </div>

          <div className="card" style={{ padding: 20, gridColumn: '1 / -1' }}>
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 10,
                marginBottom: 12,
              }}
            >
              <div>
                <h3 style={{ margin: 0, fontSize: 15, fontWeight: 700 }}>🌐 多平台已绑定账号分布</h3>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 2 }}>
                  当前租户共托管 <strong>{allAccounts.length}</strong> 个跨平台账号（按平台完全隔离，绝不串号）
                </div>
              </div>
              <button
                type="button"
                onClick={() => navigate('/user/accounts')}
                className="btn btn-secondary"
                style={{ fontSize: 12, padding: '4px 12px' }}
              >
                管理多平台账号 →
              </button>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {platformAccountBreakdown.map((pl) => {
                const hasBound = pl.count > 0
                return (
                  <button
                    key={pl.platform_id}
                    type="button"
                    onClick={() => navigate(`/user/accounts/${encodeURIComponent(pl.platform_id)}`)}
                    title={`${pl.name} (${pl.platform_id})：已绑定 ${pl.count} 个托管账号`}
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: 6,
                      padding: '5px 12px',
                      borderRadius: 999,
                      fontSize: 12.5,
                      fontWeight: hasBound ? 600 : 500,
                      cursor: 'pointer',
                      color: hasBound ? pl.color : 'var(--fg2)',
                      background: hasBound
                        ? `color-mix(in srgb, ${pl.color} 11%, var(--bg2))`
                        : 'var(--bg3)',
                      border: hasBound
                        ? `1px solid color-mix(in srgb, ${pl.color} 34%, var(--line))`
                        : '1px solid var(--line)',
                    }}
                  >
                    <span aria-hidden>{pl.icon}</span>
                    <span>{pl.name}</span>
                    <span
                      style={{
                        padding: '1px 7px',
                        borderRadius: 999,
                        fontSize: 11,
                        fontWeight: 700,
                        background: hasBound
                          ? `color-mix(in srgb, ${pl.color} 18%, transparent)`
                          : 'var(--bg2)',
                        color: hasBound ? pl.color : 'var(--fg3)',
                      }}
                    >
                      {pl.count} 个
                    </span>
                  </button>
                )
              })}
            </div>
          </div>
        </div>
      )}

      {/* Tab 2: VIP & Quotas */}
      {tab === 'vip' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
          <div className="card" style={{ padding: 24 }}>
            <h3 style={{ margin: '0 0 8px', fontSize: 18, fontWeight: 700 }}>💎 SaaS 四级会员体系对比表</h3>
            <p style={{ margin: '0 0 20px', fontSize: 13, color: 'var(--fg2)' }}>
              清晰分级 · 每日零点自动重置配额 · 独立多租户账号托管 · 灵活满足不同矩阵运营规模
            </p>

            {/* Grid of 4 Tiers */}
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 16 }}>
              {[
                {
                  tier: 0,
                  name: '免费体验版 (VIP0)',
                  badge: 'VIP0 体验',
                  daily: '20 次/天',
                  accounts: '1 个',
                  threads: '1 线程',
                  features: ['基础视频/图文去水印解析', '不可批量采集', '不可导出 CSV', '无直播监控与录像'],
                },
                {
                  tier: 1,
                  name: '创作者会员 (VIP1)',
                  badge: 'VIP1 创作者',
                  daily: '200 次/天',
                  accounts: '5 个',
                  threads: '3 线程',
                  features: ['基础视频/图文去水印解析', '主页作品批量采集 (50条/次)', '支持数据导出 CSV/Excel', '直播间实时弹幕抓取'],
                },
                {
                  tier: 2,
                  name: '专业机构工作室 (VIP2)',
                  badge: 'VIP2 专业',
                  daily: '1,000 次/天',
                  accounts: '20 个',
                  threads: '8 线程',
                  features: ['无限历史解析', '主页作品大批量采集', '直播流长时间录像 (120分钟)', '智能私信机器人与自动互动', 'AI 爆款文案生成'],
                },
                {
                  tier: 3,
                  name: '企业旗舰独享版 (VIP3)',
                  badge: 'VIP3 旗舰',
                  daily: '10,000 次/天',
                  accounts: '100 个',
                  threads: '20 线程',
                  features: ['企业级全特权解锁', '百号矩阵同时托管', '独享超高并发优先队列', '专属客服与接口定制'],
                },
              ].map((t) => {
                const isCurrent = !isAdmin && t.tier === currentTier
                const isLower = !isAdmin && t.tier < currentTier

                return (
                  <div
                    key={t.tier}
                    style={{
                      borderRadius: 8,
                      border: isCurrent ? '2px solid #3b82f6' : '1px solid var(--line)',
                      background: isCurrent ? 'var(--bg3)' : 'var(--bg2)',
                      padding: 20,
                      display: 'flex',
                      flexDirection: 'column',
                      position: 'relative',
                    }}
                  >
                    {isCurrent && (
                      <div style={{
                        position: 'absolute',
                        top: -10,
                        right: 12,
                        background: '#3b82f6',
                        color: '#fff',
                        fontSize: 10,
                        fontWeight: 700,
                        padding: '2px 8px',
                        borderRadius: 10,
                      }}>
                        当前正在使用
                      </div>
                    )}

                    <div style={{ fontSize: 16, fontWeight: 800, marginBottom: 8 }}>{t.name}</div>
                    <div style={{ fontSize: 13, marginBottom: 12, color: 'var(--fg2)' }}>
                      每日解析: <strong style={{ color: '#3b82f6' }}>{t.daily}</strong>
                    </div>

                    <div style={{
                      padding: '10px 12px',
                      background: 'var(--bg3)',
                      borderRadius: 6,
                      fontSize: 12,
                      marginBottom: 16,
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 4,
                    }}>
                      <div>托管上限: <strong>{t.accounts}</strong></div>
                      <div>并发线程: <strong>{t.threads}</strong></div>
                    </div>

                    <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 8 }}>功能清单:</div>
                    <ul style={{ margin: 0, paddingLeft: 16, fontSize: 12, color: 'var(--fg2)', display: 'flex', flexDirection: 'column', gap: 6, flex: 1 }}>
                      {t.features.map((f, i) => (
                        <li key={i}>{f}</li>
                      ))}
                    </ul>

                    <div style={{ marginTop: 20 }}>
                      {isAdmin ? (
                        <button
                          type="button"
                          disabled
                          className="btn btn-ghost"
                          style={{
                            width: '100%',
                            fontSize: 12,
                            padding: '7px 0',
                            fontWeight: 700,
                            color: '#8b5cf6',
                            background: 'rgba(139, 92, 246, 0.1)',
                            border: '1px solid rgba(139, 92, 246, 0.25)',
                            cursor: 'default',
                            opacity: 1,
                          }}
                        >
                          👑 管理员已含全部特权
                        </button>
                      ) : isCurrent ? (
                        <button
                          type="button"
                          disabled
                          className="btn btn-ghost"
                          style={{
                            width: '100%',
                            fontSize: 12,
                            padding: '7px 0',
                            fontWeight: 700,
                            color: '#3b82f6',
                            background: 'rgba(59, 130, 246, 0.12)',
                            border: '1px solid rgba(59, 130, 246, 0.3)',
                            cursor: 'default',
                            opacity: 1,
                          }}
                        >
                          ✓ 当前生效等级
                        </button>
                      ) : isLower ? (
                        <button
                          type="button"
                          disabled
                          className="btn btn-ghost"
                          style={{
                            width: '100%',
                            fontSize: 12,
                            padding: '7px 0',
                            fontWeight: 600,
                            color: 'var(--fg3)',
                            background: 'var(--bg3)',
                            border: '1px solid var(--line)',
                            cursor: 'not-allowed',
                            opacity: 0.78,
                          }}
                        >
                          ✓ 已拥有更高等级（无需降级）
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() =>
                            toast.info(`如需升级至 ${t.name}，请联系系统管理员或运营主管开通。`, {
                              title: '会员升级申请',
                            })
                          }
                          className="btn btn-primary"
                          style={{ width: '100%', fontSize: 12, padding: '7px 0', fontWeight: 600 }}
                        >
                          申请升级至此等级
                        </button>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          </div>
        </div>
      )}

      {/* Tab 3: Multi-Platform Accounts */}
      {tab === 'accounts' && <Accounts embedded />}

      {/* Tab 4: Audit Logs */}
      {tab === 'audit' && (
        <div className="card" style={{ padding: 24 }}>
          <div style={{ marginBottom: 14 }}>
            <h3 style={{ margin: '0 0 4px', fontSize: 16, fontWeight: 700 }}>📜 我的操作审计日志流水</h3>
            <p style={{ margin: 0, fontSize: 12, color: 'var(--fg2)' }}>
              仅记录并展示当前租户的消费行为、解析记录与安全事件
            </p>
          </div>

          {/* 筛选与操作并排工具栏 */}
          <div style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 12,
            marginBottom: 16,
            padding: '10px 14px',
            background: 'var(--bg3)',
            borderRadius: 8,
            border: '1px solid var(--line)'
          }}>
            {/* 筛选下拉框两个并排 */}
            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
              <span style={{ fontSize: 12, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>筛选:</span>
              <select
                value={auditGroup}
                onChange={(e) => {
                  setAuditGroup(e.target.value)
                  setAuditPage(1)
                }}
                className="input"
                style={{ width: 160, padding: '5px 10px', fontSize: 12, borderRadius: 6 }}
              >
                <option value="">全部业务模块</option>
                <option value="AUTH">认证安全 (AUTH)</option>
                <option value="PARSE">解析服务 (PARSE)</option>
                <option value="COLLECT">批量采集 (COLLECT)</option>
                <option value="ACCOUNT">账号管理 (ACCOUNT)</option>
                <option value="LIVE">直播监控 (LIVE)</option>
              </select>

              <select
                value={auditStatus}
                onChange={(e) => {
                  setAuditStatus(e.target.value)
                  setAuditPage(1)
                }}
                className="input"
                style={{ width: 150, padding: '5px 10px', fontSize: 12, borderRadius: 6 }}
              >
                <option value="">全部执行状态</option>
                <option value="SUCCESS">成功 (SUCCESS)</option>
                <option value="FAILED">失败 (FAILED)</option>
                <option value="BLOCKED">拦截/超限 (BLOCKED)</option>
              </select>
            </div>

            {/* 刷新日志与导出CSV并排 */}
            <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
              <button
                onClick={fetchAuditLogs}
                className="btn btn-secondary"
                disabled={auditLoading}
                style={{ fontSize: 12, padding: '6px 14px', display: 'inline-flex', alignItems: 'center', gap: 4, whiteSpace: 'nowrap' }}
              >
                🔄 {auditLoading ? '加载中...' : '刷新日志'}
              </button>
              <button
                onClick={handleExportAudit}
                className="btn btn-primary"
                style={{ fontSize: 12, padding: '6px 14px', display: 'inline-flex', alignItems: 'center', gap: 4, whiteSpace: 'nowrap' }}
              >
                📥 导出我的日志 CSV
              </button>
            </div>
          </div>

          {/* Log Table */}
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, textAlign: 'left' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--line)', background: 'var(--bg3)', height: 36, color: 'var(--fg2)' }}>
                  <th style={{ padding: '8px 12px' }}>时间</th>
                  <th style={{ padding: '8px 10px' }}>模块</th>
                  <th style={{ padding: '8px 10px' }}>操作</th>
                  <th style={{ padding: '8px 10px' }}>目标资源</th>
                  <th style={{ padding: '8px 10px' }}>消耗配额</th>
                  <th style={{ padding: '8px 10px' }}>耗时</th>
                  <th style={{ padding: '8px 10px' }}>状态</th>
                  <th style={{ padding: '8px 12px', textAlign: 'right' }}>详情</th>
                </tr>
              </thead>
              <tbody>
                {auditLoading ? (
                  <tr>
                    <td colSpan={8} style={{ padding: 30, textAlign: 'center', color: 'var(--fg2)' }}>加载中...</td>
                  </tr>
                ) : auditLogs.length === 0 ? (
                  <tr>
                    <td colSpan={8} style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)' }}>暂无相关操作日志</td>
                  </tr>
                ) : (
                  auditLogs.map((l) => {
                    const isSuccess = l.status === 'SUCCESS'
                    const isBlocked = l.status === 'BLOCKED'

                    return (
                      <tr key={l.id} style={{ borderBottom: '1px solid var(--line)', height: 42 }}>
                        <td style={{ padding: '8px 12px', whiteSpace: 'nowrap' }}>{formatTime(l.created_at)}</td>
                        <td style={{ padding: '8px 10px' }}>
                          <span style={{ padding: '2px 6px', borderRadius: 4, background: 'var(--bg3)', fontWeight: 600, fontSize: 11 }}>
                            {l.action_group}
                          </span>
                        </td>
                        <td style={{ padding: '8px 10px', fontWeight: 600 }}>{l.action_name}</td>
                        <td style={{ padding: '8px 10px', maxWidth: 180, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: 'var(--fg2)' }}>
                          {l.target_res || '—'}
                        </td>
                        <td style={{ padding: '8px 10px' }}>
                          {l.cost_quota > 0 ? <strong style={{ color: '#f59e0b' }}>-{l.cost_quota}</strong> : '0'}
                        </td>
                        <td style={{ padding: '8px 10px', color: 'var(--fg2)' }}>{l.duration_ms}ms</td>
                        <td style={{ padding: '8px 10px' }}>
                          <span style={{
                            padding: '2px 8px',
                            borderRadius: 4,
                            fontSize: 11,
                            fontWeight: 700,
                            background: isSuccess ? 'rgba(16, 185, 129, 0.15)' : isBlocked ? 'rgba(245, 158, 11, 0.15)' : 'rgba(239, 68, 68, 0.15)',
                            color: isSuccess ? '#10b981' : isBlocked ? '#f59e0b' : '#ef4444',
                          }}>
                            {isSuccess ? '成功' : isBlocked ? '拦截/超限' : '失败'}
                          </span>
                        </td>
                        <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                          <button
                            onClick={() => setSelectedAuditLog(l)}
                            className="btn btn-secondary"
                            style={{ fontSize: 11, padding: '2px 8px' }}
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

          {/* Pagination */}
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 14, fontSize: 12, color: 'var(--fg2)' }}>
            <div>共 {auditTotal} 条记录</div>
            <div style={{ display: 'flex', gap: 6 }}>
              <button
                onClick={() => setAuditPage((p) => Math.max(1, p - 1))}
                disabled={auditPage <= 1 || auditLoading}
                className="btn btn-secondary"
                style={{ fontSize: 11, padding: '3px 8px' }}
              >
                上一页
              </button>
              <button
                onClick={() => setAuditPage((p) => p + 1)}
                disabled={auditPage * 20 >= auditTotal || auditLoading}
                className="btn btn-secondary"
                style={{ fontSize: 11, padding: '3px 8px' }}
              >
                下一页
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Tab 5: Security */}
      {tab === 'security' && (
        <div className="card" style={{ padding: 28, maxWidth: 500 }}>
          <h3 style={{ margin: '0 0 16px', fontSize: 16, fontWeight: 700 }}>🔑 修改登录密码</h3>
          <p style={{ margin: '0 0 20px', fontSize: 13, color: 'var(--fg2)' }}>
            为确保您的 SaaS 租户数据安全，请定期更新密码，新密码长度不少于 6 位。
          </p>

          {pwdError && (
            <div style={{ padding: '10px 14px', background: 'rgba(239, 68, 68, 0.1)', color: '#ef4444', borderRadius: 6, fontSize: 13, marginBottom: 16 }}>
              {pwdError}
            </div>
          )}

          {pwdSuccess && (
            <div style={{ padding: '10px 14px', background: 'rgba(16, 185, 129, 0.1)', color: '#10b981', borderRadius: 6, fontSize: 13, marginBottom: 16 }}>
              {pwdSuccess}
            </div>
          )}

          <form onSubmit={handlePasswordSubmit}>
            <div style={{ marginBottom: 16 }}>
              <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>原密码 *</label>
              <input
                type="password"
                className="input"
                value={oldPassword}
                onChange={(e) => setOldPassword(e.target.value)}
                placeholder="请输入当前正在使用的密码"
                style={{ width: '100%', boxSizing: 'border-box' }}
                disabled={pwdBusy}
              />
            </div>

            <div style={{ marginBottom: 16 }}>
              <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>新密码 *</label>
              <input
                type="password"
                className="input"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                placeholder="新登录密码 (至少 6 位)"
                style={{ width: '100%', boxSizing: 'border-box' }}
                disabled={pwdBusy}
              />
            </div>

            <div style={{ marginBottom: 24 }}>
              <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>再次确认新密码 *</label>
              <input
                type="password"
                className="input"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                placeholder="请再次输入新密码"
                style={{ width: '100%', boxSizing: 'border-box' }}
                disabled={pwdBusy}
              />
            </div>

            <button type="submit" className="btn btn-primary" disabled={pwdBusy} style={{ width: '100%', padding: '10px 0' }}>
              {pwdBusy ? '正在保存修改...' : '确认修改密码'}
            </button>
          </form>
        </div>
      )}

      {/* Selected Audit Log Modal */}
      {selectedAuditLog && createPortal(
        <div
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            background: 'rgba(15, 23, 42, 0.65)',
            backdropFilter: 'blur(6px)',
            zIndex: 999999,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 20,
          }}
          onClick={() => setSelectedAuditLog(null)}
        >
          <div
            className="card"
            style={{ width: 480, maxWidth: '90vw', padding: 20, background: 'var(--bg2)', border: '1px solid var(--line)' }}
            onClick={(e) => e.stopPropagation()}
          >
            <h4 style={{ margin: '0 0 12px', fontSize: 15 }}>操作详情 #{selectedAuditLog.id}</h4>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, fontSize: 12 }}>
              <div><strong>时间:</strong> {formatTime(selectedAuditLog.created_at)}</div>
              <div><strong>模块 / 动作:</strong> {selectedAuditLog.action_group} · {selectedAuditLog.action_name}</div>
              <div><strong>目标资源:</strong> {selectedAuditLog.target_res || '—'}</div>
              <div><strong>消耗配额:</strong> {selectedAuditLog.cost_quota} 次</div>
              <div><strong>耗时:</strong> {selectedAuditLog.duration_ms} ms</div>
              <div>
                <strong>详情参数:</strong>
                <pre style={{ margin: '6px 0 0', padding: 10, background: 'var(--bg3)', borderRadius: 4, maxHeight: 160, overflowY: 'auto', fontSize: 11 }}>
                  {(() => {
                    try {
                      return JSON.stringify(JSON.parse(selectedAuditLog.details_json), null, 2)
                    } catch {
                      return selectedAuditLog.details_json
                    }
                  })()}
                </pre>
              </div>
            </div>
            <div style={{ marginTop: 16, textAlign: 'right' }}>
              <button onClick={() => setSelectedAuditLog(null)} className="btn btn-secondary">关闭</button>
            </div>
          </div>
        </div>,
        document.body
      )}
    </div>
  )
}


