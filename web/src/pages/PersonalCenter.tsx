import { useEffect, useState, useCallback, useMemo } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate, useLocation } from 'react-router-dom'
import { useAuth } from '../AuthContext'
import { api, ApiError } from '../api'
import { exportAuditCsv } from '../utils/download'
import type { UserVIPProfile, AuditLogItem } from '../types'
import Accounts from './Accounts'

interface PersonalCenterProps {
  defaultTab?: 'profile' | 'vip' | 'accounts' | 'deepseek' | 'audit' | 'security'
}

export default function PersonalCenter({ defaultTab = 'profile' }: PersonalCenterProps) {
  const { user, refreshUser, changePassword } = useAuth()
  const navigate = useNavigate()
  const loc = useLocation()

  // 始终严格根据当前路由或传入的 defaultTab 动态计算当前 Tab，杜绝多实例或内部状态滞后导致的点击无反应与反向点击
  const tab = useMemo(() => {
    const p = loc.pathname
    if (p === '/user/vip') return 'vip'
    if (p === '/user/accounts') return 'accounts'
    if (p === '/user/deepseek') return 'deepseek'
    if (p === '/user/audit') return 'audit'
    if (p === '/user/security') return 'security'
    return defaultTab || 'profile'
  }, [loc.pathname, defaultTab])

  // VIP profile
  const [vipProfile, setVipProfile] = useState<UserVIPProfile | null>(null)
  void vipProfile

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
    fetchVip()
  }, [fetchVip])

  useEffect(() => {
    if (tab === 'audit') {
      fetchAuditLogs()
    }
  }, [tab, fetchAuditLogs])

  if (!user) return null

  const isAdmin = user.role === 'admin'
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
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>抖音账号托管配额</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--fg)' }}>
              {isAdmin ? '无限制' : `${user.account_count ?? 0} / ${user.max_accounts ?? 1} 个`}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
              已绑定账号独立归属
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
                <span style={{ color: 'var(--fg2)' }}>账号绑定上限</span>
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
                  isCurrent: (user.vip_level ?? 0) === 0 && !isAdmin,
                },
                {
                  tier: 1,
                  name: '创作者会员 (VIP1)',
                  badge: 'VIP1 创作者',
                  daily: '200 次/天',
                  accounts: '5 个',
                  threads: '3 线程',
                  features: ['基础视频/图文去水印解析', '主页作品批量采集 (50条/次)', '支持数据导出 CSV/Excel', '直播间实时弹幕抓取'],
                  isCurrent: (user.vip_level ?? 0) === 1,
                },
                {
                  tier: 2,
                  name: '专业机构工作室 (VIP2)',
                  badge: 'VIP2 专业',
                  daily: '1,000 次/天',
                  accounts: '20 个',
                  threads: '8 线程',
                  features: ['无限历史解析', '主页作品大批量采集', '直播流长时间录像 (120分钟)', '智能私信机器人与自动互动', 'AI 爆款文案生成'],
                  isCurrent: (user.vip_level ?? 0) === 2,
                },
                {
                  tier: 3,
                  name: '企业旗舰独享版 (VIP3)',
                  badge: 'VIP3 旗舰',
                  daily: '10,000 次/天',
                  accounts: '100 个',
                  threads: '20 线程',
                  features: ['企业级全特权解锁', '百号矩阵同时托管', '独享超高并发优先队列', '专属客服与接口定制'],
                  isCurrent: (user.vip_level ?? 0) === 3,
                },
              ].map((t) => (
                <div
                  key={t.tier}
                  style={{
                    borderRadius: 8,
                    border: t.isCurrent ? '2px solid #3b82f6' : '1px solid var(--line)',
                    background: t.isCurrent ? 'var(--bg3)' : 'var(--bg2)',
                    padding: 20,
                    display: 'flex',
                    flexDirection: 'column',
                    position: 'relative',
                  }}
                >
                  {t.isCurrent && (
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
                    {t.isCurrent ? (
                      <div style={{ textAlign: 'center', fontSize: 12, color: '#3b82f6', fontWeight: 700 }}>
                        ✓ 正在生效中
                      </div>
                    ) : (
                      <button
                        onClick={() => alert(`如需开通或升级至 ${t.name}，请联系系统管理员或运营主管。`)}
                        className="btn btn-secondary"
                        style={{ width: '100%', fontSize: 12, padding: '6px 0' }}
                      >
                        申请升级此等级
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Tab 3: Douyin Accounts */}
      {tab === 'accounts' && (
        <div>
          <Accounts />
        </div>
      )}

      {/* Tab 4: DeepSeek 账号绑定与多会话控制 */}
      {tab === 'deepseek' && (
        <DeepSeekPanel />
      )}

      {/* Tab 5: Audit Logs */}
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


interface DsCredential {
  id?: string
  label?: string
  display_label?: string
  state?: string
  secret_masked?: string
  secret_tail?: string
  is_mine?: boolean
}

interface DsSessionRow {
  provider_id?: string
  user_key?: string
  client_key?: string
  chat_session_id?: string
  title?: string
  model?: string
  sent_user_count?: number
  created_at?: number
  updated_at?: number
  is_mine?: boolean
}

interface DsStatusResp {
  configured?: boolean
  has_bound_account?: boolean
  bound_count?: number
  current_user_id?: string
  credentials?: DsCredential[]
  session_rows?: DsSessionRow[]
  proxy_info?: {
    available?: boolean
    provider_id?: string
    base_url?: string
  }
}

function DeepSeekPanel() {
  const navigate = useNavigate()
      const [status, setStatus] = useState<DsStatusResp | null>(null)
  const [loading, setLoading] = useState(false)
  const [msg, setMsg] = useState<{ text: string; type: 'success' | 'error' | 'info' } | null>(null)
  const [probeResult, setProbeResult] = useState<string | null>(null)
  const [probing, setProbing] = useState(false)

  // Token form state
  const [token, setToken] = useState('')
  const [tokenLabel, setTokenLabel] = useState('')
  const [showToken, setShowToken] = useState(false)
  const [submitting, setSubmitting] = useState(false)

  const fetchStatus = useCallback(async () => {
    setLoading(true)
    try {
      const res = await api.get<DsStatusResp>('/api/llm/deepseek/status')
      setStatus(res)
    } catch (e: any) {
      // silently catch
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchStatus()
  }, [fetchStatus])

  // 1. Token Import Submit
  const handleTokenSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setMsg(null)
    const raw = token.trim()
    if (!raw) {
      setMsg({ text: '请填写 DeepSeek User Token', type: 'error' })
      return
    }
    // Clean token if user pasted full Bearer prefix
    const cleanToken = raw.replace(/^Bearer\s+/i, '').trim()
    setSubmitting(true)
    try {
      await api.post('/api/llm/deepseek/token', {
        token: cleanToken,
        label: tokenLabel.trim() || '我的 DeepSeek 专属账号',
        provider_id: 'deepseek_web',
      })
      setMsg({ text: '🎉 DeepSeek User Token 验证绑定成功！专属会话已激活', type: 'success' })
      setToken('')
      setTokenLabel('')
      fetchStatus()
    } catch (err: any) {
      setMsg({ text: '绑定失败: ' + (err?.message || 'Token 校验异常，请检查是否完整'), type: 'error' })
    } finally {
      setSubmitting(false)
    }
  }

  // Probe Key
  const handleProbe = async (cid: string) => {
    setProbing(true)
    setProbeResult(null)
    try {
      const res = await api.post<{ ok?: boolean; latency_ms?: number; models?: string[]; error?: string }>(
        `/api/llm/keys/${cid}/probe`
      )
      if (res?.ok) {
        setProbeResult(`✅ 连通性测试通过！响应延迟: ${res.latency_ms ?? 0}ms，可用模型: ${(res.models || ['deepseek-chat']).join(', ')}`)
      } else {
        setProbeResult(`❌ 探活失败: ${res?.error || '上游接口无响应'}`)
      }
    } catch (err: any) {
      setProbeResult(`❌ 探活异常: ${err?.message || '网络连接超时'}`)
    } finally {
      setProbing(false)
    }
  }

  // Unbind Key
  const handleUnbind = async (cid: string) => {
    if (!window.confirm('确定要解除此 DeepSeek 账号的绑定吗？解除后系统将自动切回本地反代集群。')) return
    try {
      await api.delete(`/api/llm/keys/${cid}`)
      setMsg({ text: '已解除该 DeepSeek 账号绑定', type: 'success' })
      fetchStatus()
    } catch (err: any) {
      setMsg({ text: '解绑失败: ' + (err?.message || '操作异常'), type: 'error' })
    }
  }

  // Clear Session
  const handleClearSession = async (userKey: string) => {
    if (!window.confirm(`确定要清空会话 [${userKey}] 吗？上游 DeepSeek 历史对话记录将一并安全重置。`)) return
    try {
      await api.post('/api/ai/chat/clear', { user_key: userKey })
      setMsg({ text: `会话 [${userKey}] 已重置`, type: 'success' })
      fetchStatus()
    } catch (err: any) {
      setMsg({ text: '清空会话失败: ' + (err?.message || '操作异常'), type: 'error' })
    }
  }

  // Reset all upstream sessions
  const handleResetAllSessions = async () => {
    if (!window.confirm('确定要一键清理当前租户的所有上游 DeepSeek 会话树吗？这不会影响其他租户或用户。')) return
    try {
      const res = await api.delete<{ ok?: boolean; deleted?: number }>('/api/llm/deepseek/sessions', { all: true })
      setMsg({ text: `已安全清空 ${res?.deleted ?? 0} 个上游 DeepSeek 会话上下文`, type: 'success' })
      fetchStatus()
    } catch (err: any) {
      setMsg({ text: '清空失败: ' + (err?.message || '操作异常'), type: 'error' })
    }
  }

  const credentials = status?.credentials || []
  const hasCustomKey = credentials.length > 0
  const sessionRows = status?.session_rows || []

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {/* 顶部概览与状态条 */}
      <div className="card" style={{ padding: 20 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 6 }}>
              <h3 style={{ margin: 0, fontSize: 18, fontWeight: 700, color: 'var(--fg)' }}>
                🤖 DeepSeek 模型接入与账号中心
              </h3>
              {hasCustomKey ? (
                <span style={{
                  padding: '2px 8px',
                  borderRadius: 6,
                  fontSize: 12,
                  fontWeight: 600,
                  background: 'rgba(16, 185, 129, 0.15)',
                  color: '#10b981',
                  border: '1px solid rgba(16, 185, 129, 0.3)',
                }}>
                  ● 已绑定个人专属 DeepSeek 账号 ({credentials.length}个)
                </span>
              ) : (
                <span style={{
                  padding: '2px 8px',
                  borderRadius: 6,
                  fontSize: 12,
                  fontWeight: 600,
                  background: 'rgba(59, 130, 246, 0.15)',
                  color: '#3b82f6',
                  border: '1px solid rgba(59, 130, 246, 0.3)',
                }}>
                  ● 系统反代共享模式 (免登录)
                </span>
              )}
            </div>
            <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)', lineHeight: 1.5 }}>
              支持在下方绑定您的个人 DeepSeek User Token (Authorization 凭据)。绑定后，您在创作工作台与 AI 助手的问答将独占使用您的专属账号会话，无滑块困扰，且与系统其他租户物理隔离。
            </p>
          </div>

          <div style={{ display: 'flex', gap: 10 }}>
            <button
              onClick={fetchStatus}
              disabled={loading}
              className="btn btn-secondary"
              style={{ fontSize: 13, padding: '6px 14px' }}
            >
              🔄 刷新状态
            </button>
            <button
              onClick={() => navigate('/ai')}
              className="btn btn-primary"
              style={{ fontSize: 13, padding: '6px 16px' }}
            >
              💬 进入创作工作台体验
            </button>
          </div>
        </div>

        {/* 提示消息 */}
        {msg && (
          <div style={{
            marginTop: 14,
            padding: '10px 14px',
            borderRadius: 8,
            fontSize: 13,
            background: msg.type === 'success' ? 'rgba(16, 185, 129, 0.12)' : msg.type === 'error' ? 'rgba(239, 68, 68, 0.12)' : 'rgba(59, 130, 246, 0.12)',
            color: msg.type === 'success' ? '#10b981' : msg.type === 'error' ? '#ef4444' : '#3b82f6',
            border: `1px solid ${msg.type === 'success' ? 'rgba(16, 185, 129, 0.25)' : msg.type === 'error' ? 'rgba(239, 68, 68, 0.25)' : 'rgba(59, 130, 246, 0.25)'}`,
          }}>
            {msg.text}
          </div>
        )}

        {probeResult && (
          <div style={{
            marginTop: 10,
            padding: '8px 12px',
            borderRadius: 6,
            fontSize: 12,
            background: 'var(--bg3)',
            color: 'var(--fg)',
            border: '1px solid var(--line)',
          }}>
            {probeResult}
          </div>
        )}
      </div>

      {/* 核心绑定卡片：仅保留 DeepSeek User Token (Authorization 凭据) */}
      <div className="card" style={{ padding: 24 }}>
        <div style={{ marginBottom: 16 }}>
          <h4 style={{ margin: '0 0 6px', fontSize: 15, fontWeight: 700, color: 'var(--fg)', display: 'flex', alignItems: 'center', gap: 6 }}>
            <span>🔑</span> 绑定我的 DeepSeek 专属账号 (User Token Authorization 凭据)
          </h4>
          <p style={{ margin: 0, fontSize: 12, color: 'var(--fg2)' }}>
            通过填入 DeepSeek User Token，系统直接以上游官方鉴权请求，<strong>100% 避开任何滑块拼图与短信人机风控</strong>，秒级完成绑定与推理。
          </p>
        </div>

        <form onSubmit={handleTokenSubmit} style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <div>
            <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6, color: 'var(--fg)' }}>
              DeepSeek User Token (Authorization 凭据) *
            </label>
            <div style={{ position: 'relative' }}>
              <input
                type={showToken ? 'text' : 'password'}
                className="input"
                placeholder="例如: eyJhbGciOi... 或 Bearer eyJhbGci..."
                value={token}
                onChange={(e) => setToken(e.target.value)}
                style={{ width: '100%', paddingRight: 40, fontFamily: 'monospace', fontSize: 12 }}
                disabled={submitting}
              />
              <button
                type="button"
                onClick={() => setShowToken(!showToken)}
                style={{
                  position: 'absolute',
                  right: 8,
                  top: '50%',
                  transform: 'translateY(-50%)',
                  background: 'none',
                  border: 'none',
                  cursor: 'pointer',
                  color: 'var(--fg2)',
                  fontSize: 14,
                }}
                title={showToken ? '隐藏' : '显示'}
              >
                {showToken ? '👁️' : '🔒'}
              </button>
            </div>
            <div style={{ fontSize: 12, color: 'var(--fg3)', marginTop: 4 }}>
              系统已针对 SaaS 租户做物理级隔离安全加密，不会明文泄露或被其他租户共享。
            </div>
          </div>

          <div>
            <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6, color: 'var(--fg)' }}>
              自定义备注 (可选)
            </label>
            <input
              type="text"
              className="input"
              placeholder="例如: 我的主力 DeepSeek 账号"
              value={tokenLabel}
              onChange={(e) => setTokenLabel(e.target.value)}
              style={{ width: '100%', maxWidth: 400 }}
              disabled={submitting}
            />
          </div>

          <div style={{ display: 'flex', gap: 12, alignItems: 'center' }}>
            <button
              type="submit"
              disabled={submitting}
              className="btn btn-primary"
              style={{ fontSize: 13, padding: '8px 24px' }}
            >
              {submitting ? '⏳ 正在校验并绑定...' : '💾 验证并绑定该 Token'}
            </button>
          </div>
        </form>

        {/* Token 获取指引折叠盒 */}
        <div style={{
          marginTop: 20,
          padding: 16,
          background: 'var(--bg3)',
          borderRadius: 8,
          border: '1px solid var(--line)',
          fontSize: 12,
          color: 'var(--fg2)',
          lineHeight: 1.6,
        }}>
          <div style={{ fontWeight: 700, color: 'var(--fg)', marginBottom: 8 }}>
            📖 如何 10 秒获取您的 DeepSeek User Token (零滑块、免验证码):
          </div>
          <ol style={{ margin: 0, paddingLeft: 20, display: 'flex', flexDirection: 'column', gap: 6 }}>
            <li>
              电脑浏览器访问 <a href="https://chat.deepseek.com" target="_blank" rel="noreferrer" style={{ color: '#3b82f6' }}>https://chat.deepseek.com</a> 并正常登录您的账号；
            </li>
            <li>
              按键盘 <strong>F12</strong> 打开开发者工具，点击顶部 <strong>「Application (应用)」</strong> 标签页；
            </li>
            <li>
              在左侧展开 <strong>Storage -&gt; Local Storage -&gt; https://chat.deepseek.com</strong>；
            </li>
            <li>
              在右侧键值列表中找到 <strong><code>userToken</code></strong>，双击复制其完整值（形如 <code>eyJhbGciOi...</code>）；
            </li>
            <li>
              或者在 <strong>「Network (网络)」</strong> 标签中发送任意一条消息，复制该请求 Headers 中的 <strong><code>Authorization: Bearer &lt;token&gt;</code></strong>；
            </li>
            <li>
              将复制的 Token 粘贴到上方输入框点击绑定，立即生效！
            </li>
          </ol>
        </div>
      </div>

      {/* 已绑定的账号列表 */}
      {credentials.length > 0 && (
        <div className="card" style={{ padding: 20 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
            <h4 style={{ margin: 0, fontSize: 15, fontWeight: 700, color: 'var(--fg)' }}>
              📋 我已绑定的 DeepSeek 凭据 ({credentials.length})
            </h4>
            <span style={{ fontSize: 12, color: 'var(--fg2)' }}>
              优先使用您的私有账号与模型进行对话
            </span>
          </div>

          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13, textAlign: 'left' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--line)', background: 'var(--bg3)', height: 36, color: 'var(--fg2)' }}>
                  <th style={{ padding: '6px 12px' }}>账号备注 / 标签</th>
                  <th style={{ padding: '6px 12px' }}>Token 脱敏摘要</th>
                  <th style={{ padding: '6px 12px' }}>状态</th>
                  <th style={{ padding: '6px 12px' }}>最近使用</th>
                  <th style={{ padding: '6px 12px', textAlign: 'right' }}>操作</th>
                </tr>
              </thead>
              <tbody>
                {credentials.map((c) => (
                  <tr key={c.id} style={{ borderBottom: '1px solid var(--line)', height: 44 }}>
                    <td style={{ padding: '6px 12px', fontWeight: 600, color: 'var(--fg)' }}>
                      {c.label || 'DeepSeek 账号'}
                    </td>
                    <td style={{ padding: '6px 12px', fontFamily: 'monospace', color: 'var(--fg2)' }}>
                      {c.secret_masked || `***${c.secret_tail || ''}`}
                    </td>
                    <td style={{ padding: '6px 12px' }}>
                      <span style={{
                        padding: '1px 6px',
                        borderRadius: 4,
                        fontSize: 11,
                        background: 'rgba(16, 185, 129, 0.15)',
                        color: '#10b981',
                        fontWeight: 600,
                      }}>
                        ● 活跃可用
                      </span>
                    </td>
                    <td style={{ padding: '6px 12px', color: 'var(--fg2)', fontSize: 12 }}>
                      {(c as any).last_used_at ? String((c as any).last_used_at) : '暂未使用'}
                    </td>
                    <td style={{ padding: '6px 12px', textAlign: 'right' }}>
                      <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
                        <button
                          onClick={() => handleProbe(c.id || '')}
                          disabled={probing}
                          className="btn btn-secondary"
                          style={{ fontSize: 11, padding: '3px 8px' }}
                        >
                          {probing ? '探活中...' : '测试连通性'}
                        </button>
                        <button
                          onClick={() => handleUnbind(c.id || '')}
                          className="btn btn-secondary"
                          style={{ fontSize: 11, padding: '3px 8px', color: '#ef4444' }}
                        >
                          解绑
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* 多账号与会话安全控制体系 (4层物理隔离架构说明卡片) */}
      <div className="card" style={{ padding: 20 }}>
        <h4 style={{ margin: '0 0 8px', fontSize: 15, fontWeight: 700, color: 'var(--fg)', display: 'flex', alignItems: 'center', gap: 6 }}>
          <span>🛡️</span> 多账号与多会话安全控制体系 (4 层物理隔离架构)
        </h4>
        <p style={{ margin: '0 0 16px', fontSize: 12, color: 'var(--fg2)' }}>
          针对企业级 SaaS 多租户场景深层设计，无论有多少租户、多少抖音账号或 DeepSeek 账号，会话树绝对互不串号、互不干扰。
        </p>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 14 }}>
          <div style={{ background: 'var(--bg3)', padding: 14, borderRadius: 8, border: '1px solid var(--line)' }}>
            <div style={{ fontWeight: 700, fontSize: 13, color: '#3b82f6', marginBottom: 6 }}>
              1. 租户命名空间隔离
            </div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', lineHeight: 1.5 }}>
              所有请求由后端自动强制加上 <code>u_{'{user_id}'}:*</code> 前缀，本地消息历史 <code>ai_chat_messages</code> 物理分库隔离，即使不同租户都使用默认会话也绝不出号。
            </div>
          </div>

          <div style={{ background: 'var(--bg3)', padding: 14, borderRadius: 8, border: '1px solid var(--line)' }}>
            <div style={{ fontWeight: 700, fontSize: 13, color: '#10b981', marginBottom: 6 }}>
              2. 上游独立会话树
            </div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', lineHeight: 1.5 }}>
              DeepSeek 网页端按 <code>(provider_id, scoped_user_key)</code> 唯一分配 <code>chat_session_id</code>，单击重置或点「新对话」只重置当前租户上下文，其他租户不受任何影响。
            </div>
          </div>

          <div style={{ background: 'var(--bg3)', padding: 14, borderRadius: 8, border: '1px solid var(--line)' }}>
            <div style={{ fontWeight: 700, fontSize: 13, color: '#8b5cf6', marginBottom: 6 }}>
              3. 抖音多矩阵场景隔离
            </div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', lineHeight: 1.5 }}>
              多抖音号自动按 <code>comment:{'{account_id}'}:{'{aweme_id}'}</code> 细分上下文，不同矩阵账号各自独立的人设、评论树与私信会话池。
            </div>
          </div>

          <div style={{ background: 'var(--bg3)', padding: 14, borderRadius: 8, border: '1px solid var(--line)' }}>
            <div style={{ fontWeight: 700, fontSize: 13, color: '#f59e0b', marginBottom: 6 }}>
              4. 凭据归属与优先亲和
            </div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', lineHeight: 1.5 }}>
              租户绑定的凭据打上租户签名，您绑定的账号只为您自己输出；未绑定时自动走系统本地反代集群，绝不使用管理员个人私有账号。
            </div>
          </div>
        </div>
      </div>

      {/* 我的活动会话管理 */}
      <div className="card" style={{ padding: 20 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
          <div>
            <h4 style={{ margin: 0, fontSize: 15, fontWeight: 700, color: 'var(--fg)' }}>
              💬 我的活动会话管理 ({sessionRows.length})
            </h4>
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 2 }}>
              当前租户正在上游 DeepSeek 侧的对话上下文会话树
            </div>
          </div>
          {sessionRows.length > 0 && (
            <button
              onClick={handleResetAllSessions}
              className="btn btn-secondary"
              style={{ fontSize: 12, color: '#ef4444' }}
            >
              🧹 一键清空我的所有会话树
            </button>
          )}
        </div>

        {sessionRows.length === 0 ? (
          <div style={{ textAlign: 'center', padding: '30px 0', color: 'var(--fg3)', fontSize: 13 }}>
            暂无活动会话记录。您可以在创作工作台中发起 AI 创作或对话，系统将自动建立专属隔离会话。
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13, textAlign: 'left' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--line)', background: 'var(--bg3)', height: 36, color: 'var(--fg2)' }}>
                  <th style={{ padding: '6px 12px' }}>会话名称 / ID</th>
                  <th style={{ padding: '6px 12px' }}>会话 Key</th>
                  <th style={{ padding: '6px 12px' }}>关联模型</th>
                  <th style={{ padding: '6px 12px' }}>交互轮数</th>
                  <th style={{ padding: '6px 12px', textAlign: 'right' }}>操作</th>
                </tr>
              </thead>
              <tbody>
                {sessionRows.map((s, idx) => (
                  <tr key={idx} style={{ borderBottom: '1px solid var(--line)', height: 44 }}>
                    <td style={{ padding: '6px 12px', fontWeight: 600, color: 'var(--fg)' }}>
                      {s.title || `会话 #${idx + 1}`}
                    </td>
                    <td style={{ padding: '6px 12px', fontFamily: 'monospace', color: 'var(--fg2)', fontSize: 12 }}>
                      {s.user_key}
                    </td>
                    <td style={{ padding: '6px 12px' }}>
                      <span style={{ padding: '1px 6px', borderRadius: 4, fontSize: 11, background: 'var(--bg3)' }}>
                        {s.model || 'deepseek-chat'}
                      </span>
                    </td>
                    <td style={{ padding: '6px 12px', color: 'var(--fg2)' }}>
                      {s.sent_user_count ?? 1} 轮
                    </td>
                    <td style={{ padding: '6px 12px', textAlign: 'right' }}>
                      <button
                        onClick={() => handleClearSession(s.client_key || s.user_key || 'default')}
                        className="btn btn-secondary"
                        style={{ fontSize: 11, padding: '3px 8px' }}
                      >
                        重置
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}

