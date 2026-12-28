import { useEffect, useState, useCallback, useMemo, type CSSProperties } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate, useLocation } from 'react-router-dom'
import { useAuth } from '../AuthContext'
import { useAccount } from '../AccountContext'
import { usePageActive } from '../app/PageActivityContext'
import { platformDisplayName, usePlatform } from '../PlatformContext'
import { api, ApiError } from '../api'
import { exportAuditCsv } from '../utils/download'
import type { UserVIPProfile, AuditLogItem } from '../types'
import { toast } from '../components/Toast'
import Accounts from './Accounts'
import ScopedPatCard from '../components/ScopedPatCard'
import { getLocaleTag, t, useLang } from '../i18n'
import { localizeVipBadge, localizeVipName } from '../lib/vipI18n'

type PersonalTab = 'profile' | 'vip' | 'accounts' | 'audit' | 'security'

function resolveTabFromPath(pathname: string): PersonalTab | null {
  if (pathname === '/user/vip') return 'vip'
  if (pathname === '/user/accounts' || pathname.startsWith('/user/accounts/')) return 'accounts'
  if (pathname === '/user/audit') return 'audit'
  if (pathname === '/user/security') return 'security'
  if (pathname === '/user/profile' || pathname === '/user/center') return 'profile'
  return null
}

interface PersonalCenterProps {
  defaultTab?: PersonalTab
}

export default function PersonalCenter({ defaultTab }: PersonalCenterProps) {
  const [lang] = useLang()
  const { user, refreshUser, changePassword } = useAuth()
  const { allAccounts } = useAccount()
  const { platforms } = usePlatform()
  const navigate = useNavigate()
  const loc = useLocation()
  const pageActive = usePageActive()

  const platformAccountBreakdown = useMemo(() => {
    const counts = new Map<string, number>()
    for (const acc of allAccounts) {
      const pid = String(acc.platform || 'douyin').trim().toLowerCase() || 'douyin'
      counts.set(pid, (counts.get(pid) || 0) + 1)
    }
    const items = platforms.map((pl) => ({
      platform_id: pl.platform_id,
      name: platformDisplayName(pl),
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
  }, [platforms, allAccounts, lang])

  // 按当前路由响应同步激活 Tab（仅在当前页槽可见时更新，兼顾单实例共享 /user/* 与多槽 KeepAlive）。
  const [tab, setTab] = useState<PersonalTab>(
    () => resolveTabFromPath(loc.pathname) ?? defaultTab ?? 'profile',
  )

  useEffect(() => {
    if (!pageActive) return
    const next = resolveTabFromPath(loc.pathname)
    if (next) {
      setTab(next)
    } else if (defaultTab) {
      setTab(defaultTab)
    }
  }, [pageActive, loc.pathname, defaultTab])

  const isSlotActive = useMemo(() => {
    if (!pageActive) return false
    const p = loc.pathname
    if (tab === 'profile') return p === '/user/profile' || p === '/user/center'
    if (tab === 'accounts') return p === '/user/accounts' || p.startsWith('/user/accounts/')
    return p === `/user/${tab}`
  }, [pageActive, loc.pathname, tab])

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

  useEffect(() => {
    if (!pageActive || !selectedAuditLog) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        setSelectedAuditLog(null)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [pageActive, selectedAuditLog])

  if (!user) return null

  const effectiveVipLevel = vipProfile?.vip_level ?? user.vip_level ?? 0
  const isAdmin = user.role === 'admin' || Number(effectiveVipLevel) >= 99
  const currentTier = isAdmin ? 99 : effectiveVipLevel
  const isUnlimited = user.quota_daily_limit === -1 || isAdmin
  const limit = user.quota_daily_limit ?? 20
  const used = user.quota_daily_used ?? 0
  const quotaPercent = isUnlimited ? 100 : Math.min(100, Math.round((used / Math.max(1, limit)) * 100))
  const showFullHeader = tab === 'profile' || tab === 'vip'

  const handlePasswordSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setPwdError(null)
    setPwdSuccess(null)
    if (!oldPassword.trim() || !newPassword.trim()) {
      setPwdError(t('acctOps.pc.pwdFillAll'))
      return
    }
    if (newPassword.trim().length < 6) {
      setPwdError(t('acctOps.pc.pwdMinLen'))
      return
    }
    if (newPassword.trim() !== confirmPassword.trim()) {
      setPwdError(t('acctOps.pc.pwdMismatch'))
      return
    }
    setPwdBusy(true)
    try {
      await changePassword(oldPassword.trim(), newPassword.trim())
      setPwdSuccess(t('acctOps.pc.pwdOk'))
      setOldPassword('')
      setNewPassword('')
      setConfirmPassword('')
      refreshUser()
    } catch (err) {
      if (err instanceof ApiError) setPwdError(err.message)
      else setPwdError(t('acctOps.pc.pwdFail'))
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

  const formatSafeTime = (raw: unknown): string | null => {
    if (raw === null || raw === undefined || raw === '' || raw === 0 || raw === '0') return null
    let d: Date
    if (typeof raw === 'number') {
      if (!Number.isFinite(raw) || raw <= 0) return null
      d = new Date(raw < 1e12 ? raw * 1000 : raw)
    } else if (typeof raw === 'string') {
      const trimmed = raw.trim()
      if (!trimmed) return null
      const asNum = Number(trimmed)
      if (Number.isFinite(asNum) && asNum > 0) {
        d = new Date(asNum < 1e12 ? asNum * 1000 : asNum)
      } else {
        d = new Date(trimmed)
      }
    } else {
      return null
    }
    if (Number.isNaN(d.getTime())) return null
    return d.toLocaleString(getLocaleTag(), { hour12: false })
  }

  const createdTimeText = formatSafeTime(user.created_at)
  const createdHeaderText = createdTimeText || (isAdmin ? t('acctOps.pc.sysBuiltin') : null)
  const vipDisplayLabel = isAdmin ? t('acctOps.pc.adminBadge') : localizeVipName(user.vip_level, user.vip_name || user.vip_badge || t('acctOps.pc.vip0Trial'))
  const vipBadgeLabel = isAdmin ? t('acctOps.pc.fullUnlimited') : localizeVipBadge(user.vip_level, user.vip_badge || t('acctOps.pc.vip0Edition'), isAdmin)

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: showFullHeader ? 20 : 14 }}>
      {/* 顶部个人身份名片：仅在个人资料 / 会员权益页展示完整大卡片，托管账号/审计/安全页收敛为 48px 紧凑身份条 */}
      {showFullHeader ? (
      <div className="card" style={{ padding: '24px 28px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 16 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 16, minWidth: 0, overflowWrap: 'anywhere' }}>
            <div style={{
              flexShrink: 0,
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
            <div style={{ minWidth: 0 }}>
              <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 4 }}>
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
                  {isAdmin ? t('acctOps.pc.adminBadge') : t('acctOps.pc.saasTenant')}
                </span>
                <span style={{
                  padding: '2px 10px',
                  borderRadius: 12,
                  fontSize: 12,
                  fontWeight: 700,
                  background: isAdmin
                    ? 'rgba(16, 185, 129, 0.14)'
                    : (user.vip_level ?? 0) >= 3
                    ? 'rgba(245, 158, 11, 0.15)'
                    : (user.vip_level ?? 0) >= 2
                    ? 'rgba(139, 92, 246, 0.15)'
                    : 'rgba(59, 130, 246, 0.15)',
                  color: isAdmin
                    ? '#059669'
                    : (user.vip_level ?? 0) >= 3
                    ? '#d97706'
                    : (user.vip_level ?? 0) >= 2
                    ? '#8b5cf6'
                    : '#2563eb',
                }}>
                  {vipBadgeLabel}
                </span>
              </div>
              <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)' }}>
                {t('acctOps.pc.tenantIdLabel')} <code style={{ color: 'var(--fg)' }}>{user.id}</code>
                {createdHeaderText ? t('acctOps.pc.regTimePrefix', { time: createdHeaderText }) : ''}
              </p>
            </div>
          </div>

          <div style={{ display: 'flex', gap: 10 }}>
            <button
              type="button"
              onClick={() => {
                refreshUser()
                fetchVip()
              }}
              className="btn btn-secondary"
              style={{ fontSize: 13, padding: '6px 14px' }}
            >
              {t('acctOps.pc.refreshProfile')}
            </button>
          </div>
        </div>

        {/* 核心指标统计带 */}
        <div
          className="grid equal-4"
          style={{
            gap: 14,
            marginTop: 20,
            paddingTop: 16,
            borderTop: '1px solid var(--line)',
          }}
        >
          <div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>{t('acctOps.pc.currVipTier')}</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: isAdmin ? '#8b5cf6' : 'var(--fg)' }}>
              {vipDisplayLabel}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
              {isAdmin ? t('acctOps.pc.fullUnlimited') : (user.vip_expire_at ? t('acctOps.pc.daysLeft', { n: user.days_left ?? 0 }) : t('acctOps.pc.permanent'))}
            </div>
          </div>

          <div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>{t('acctOps.pc.dailyParseQuota')}</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: isUnlimited ? '#10b981' : quotaPercent >= 90 ? '#ef4444' : '#3b82f6' }}>
              {isUnlimited ? t('acctOps.pc.unlimited') : t('acctOps.pc.quotaRatio', { used, limit })}
            </div>
            {isUnlimited ? (
              <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                {t('acctOps.pc.noDailyCap')}
              </div>
            ) : (
              <div style={{ width: '100%', height: 4, borderRadius: 2, background: 'var(--line)', marginTop: 6, overflow: 'hidden' }}>
                <div style={{ width: `${quotaPercent}%`, height: '100%', background: quotaPercent >= 90 ? '#ef4444' : '#3b82f6' }} />
              </div>
            )}
          </div>

          <div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>{t('acctOps.pc.acctQuotaLabel')}</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--fg)' }}>
              {isAdmin ? t('acctOps.pc.unlimited') : t('acctOps.pc.acctQuotaRatio', { used: allAccounts.length || (user.account_count ?? 0), max: user.max_accounts ?? 1 })}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
              {t('acctOps.pc.multiPlatIsol')}
            </div>
          </div>

          <div>
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>{t('acctOps.pc.concurrencyLabel')}</div>
            <div style={{ fontSize: 16, fontWeight: 700, color: '#8b5cf6' }}>
              {isAdmin ? t('acctOps.pc.unlimitedConc') : t('acctOps.pc.threadsVal', { n: user.max_concurrency ?? 1 })}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
              {t('acctOps.pc.multiTaskHint')}
            </div>
          </div>
        </div>
      </div>
      ) : (
      <div
        className="card"
        style={{
          padding: '10px 16px',
          minHeight: 48,
          display: 'flex',
          flexDirection: 'row',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 10,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0, flexWrap: 'wrap' }}>
          <div
            style={{
              flexShrink: 0,
              width: 30,
              height: 30,
              borderRadius: '50%',
              background: isAdmin
                ? 'linear-gradient(135deg, #8b5cf6, #ec4899)'
                : 'linear-gradient(135deg, #3b82f6, #06b6d4)',
              color: '#fff',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              fontSize: 13,
              fontWeight: 800,
            }}
          >
            {user.username.slice(0, 1).toUpperCase()}
          </div>
          <strong style={{ fontSize: 14, color: 'var(--fg)' }}>{user.username}</strong>
          <span
            style={{
              padding: '2px 9px',
              borderRadius: 999,
              fontSize: 11.5,
              fontWeight: 700,
              background: isAdmin ? 'rgba(139, 92, 246, 0.14)' : 'rgba(59, 130, 246, 0.14)',
              color: isAdmin ? '#8b5cf6' : '#2563eb',
            }}
          >
            {isAdmin ? t('acctOps.pc.adminBadge') : t('acctOps.pc.saasTenant')}
          </span>
          <span
            style={{
              padding: '2px 9px',
              borderRadius: 999,
              fontSize: 11.5,
              fontWeight: 700,
              background: isAdmin ? 'rgba(16, 185, 129, 0.13)' : 'rgba(59, 130, 246, 0.12)',
              color: isAdmin ? '#059669' : '#2563eb',
            }}
          >
            {vipBadgeLabel}
          </span>
        </div>
        <button
          type="button"
          onClick={() => {
            refreshUser()
            fetchVip()
          }}
          className="btn btn-secondary btn-sm"
          style={{ fontSize: 12, padding: '4px 12px' }}
        >
          {t('acctOps.pc.refreshProfile')}
        </button>
      </div>
      )}

      {/* Tab 1: Profile */}
      {tab === 'profile' && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 350px), 1fr))', gap: 20, overflowWrap: 'anywhere' }}>
          <div className="card" style={{ padding: 24 }}>
            <h3 style={{ margin: '0 0 16px', fontSize: 16, fontWeight: 700 }}>{t('acctOps.pc.basicInfoTitle')}</h3>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 12, fontSize: 13 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.fieldUsername')}</span>
                <strong>{user.username}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.fieldRole')}</span>
                <span>{isAdmin ? t('acctOps.pc.roleAdminFull') : t('acctOps.pc.roleUserFull')}</span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.fieldStatus')}</span>
                <span style={{ color: user.status === 'active' ? '#10b981' : '#ef4444', fontWeight: 600 }}>
                  {user.status === 'active' ? t('acctOps.pc.statusActive') : t('acctOps.pc.statusDisabled')}
                </span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.fieldRegTime')}</span>
                <span>{createdTimeText || (isAdmin ? t('acctOps.pc.sysBuiltin') : '—')}</span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.fieldLastLogin')}</span>
                <span>{formatSafeTime(user.last_login_at) || t('acctOps.pc.firstLogin')}</span>
              </div>
            </div>
          </div>

          <div className="card" style={{ padding: 24 }}>
            <h3 style={{ margin: '0 0 16px', fontSize: 16, fontWeight: 700 }}>{t('acctOps.pc.tierSummaryTitle')}</h3>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 12, fontSize: 13 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.fieldTierName')}</span>
                <strong style={{ color: isAdmin ? '#8b5cf6' : '#3b82f6' }}>
                  {isAdmin ? t('acctOps.pc.adminFullLabel') : localizeVipName(user.vip_level, user.vip_name || user.vip_badge || t('acctOps.pc.vip0Edition'))}
                </strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.fieldDailyLimit')}</span>
                <strong>{isUnlimited ? t('acctOps.pc.unlimited') : t('acctOps.pc.perDayVal', { n: user.quota_daily_limit ?? 20 })}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingBottom: 8, borderBottom: '1px solid var(--line)' }}>
                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.fieldMaxAccts')}</span>
                <strong>{isAdmin ? t('acctOps.pc.unlimited') : t('acctOps.pc.countUnit', { n: user.max_accounts ?? 1 })}</strong>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.fieldQuickUpgrade')}</span>
                <button
                  onClick={() => navigate('/user/vip')}
                  className="btn btn-primary"
                  style={{ fontSize: 12, padding: '2px 10px' }}
                >
                  {t('acctOps.pc.viewPlanCompare')}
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
                <h3 style={{ margin: 0, fontSize: 15, fontWeight: 700 }}>{t('acctOps.pc.platDistTitle')}</h3>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 2 }}>
                  {t('acctOps.pc.platDistSub', { n: allAccounts.length })}
                </div>
              </div>
              <button
                type="button"
                onClick={() => navigate('/user/accounts')}
                className="btn btn-secondary"
                style={{ fontSize: 12, padding: '4px 12px' }}
              >
                {t('acctOps.pc.manageAcctsBtn')}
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
                    title={t('acctOps.pc.platCardTitle', { name: pl.name, id: pl.platform_id, n: pl.count })}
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
                      {t('acctOps.pc.countUnit', { n: pl.count })}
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
            <h3 style={{ margin: '0 0 8px', fontSize: 18, fontWeight: 700 }}>{t('acctOps.pc.vipCompareTitle')}</h3>
            <p style={{ margin: '0 0 20px', fontSize: 13, color: 'var(--fg2)' }}>
              {t('acctOps.pc.vipCompareSub')}
            </p>

            {/* Grid of 4 Tiers */}
            <div className="grid equal-4" style={{ gap: 16 }}>
              {[
                {
                  tier: 0,
                  name: t('acctOps.pc.tier0Name'),
                  badge: t('acctOps.pc.vip0Trial'),
                  daily: t('acctOps.pc.tier0Daily'),
                  accounts: t('acctOps.pc.countUnit', { n: 1 }),
                  threads: t('acctOps.pc.threadsVal', { n: 1 }),
                  features: [t('acctOps.pc.tier0F1'), t('acctOps.pc.tier0F2'), t('acctOps.pc.tier0F3'), t('acctOps.pc.tier0F4')],
                },
                {
                  tier: 1,
                  name: t('acctOps.pc.tier1Name'),
                  badge: t('acctOps.pc.tier1Badge'),
                  daily: t('acctOps.pc.tier1Daily'),
                  accounts: t('acctOps.pc.countUnit', { n: 5 }),
                  threads: t('acctOps.pc.threadsVal', { n: 3 }),
                  features: [t('acctOps.pc.tier0F1'), t('acctOps.pc.tier1F2'), t('acctOps.pc.tier1F3'), t('acctOps.pc.tier1F4')],
                },
                {
                  tier: 2,
                  name: t('acctOps.pc.tier2Name'),
                  badge: t('acctOps.pc.tier2Badge'),
                  daily: t('acctOps.pc.tier2Daily'),
                  accounts: t('acctOps.pc.countUnit', { n: 20 }),
                  threads: t('acctOps.pc.threadsVal', { n: 8 }),
                  features: [t('acctOps.pc.tier2F1'), t('acctOps.pc.tier2F2'), t('acctOps.pc.tier2F3'), t('acctOps.pc.tier2F4'), t('acctOps.pc.tier2F5')],
                },
                {
                  tier: 3,
                  name: t('acctOps.pc.tier3Name'),
                  badge: t('acctOps.pc.tier3Badge'),
                  daily: t('acctOps.pc.tier3Daily'),
                  accounts: t('acctOps.pc.countUnit', { n: 100 }),
                  threads: t('acctOps.pc.threadsVal', { n: 20 }),
                  features: [t('acctOps.pc.tier3F1'), t('acctOps.pc.tier3F2'), t('acctOps.pc.tier3F3'), t('acctOps.pc.tier3F4')],
                },
              ].map((tier) => {
                const isCurrent = !isAdmin && tier.tier === currentTier
                const isLower = !isAdmin && tier.tier < currentTier

                return (
                  <div
                    key={tier.tier}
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
                        {t('acctOps.pc.inUseTag')}
                      </div>
                    )}

                    <div style={{ fontSize: 16, fontWeight: 800, marginBottom: 8 }}>{tier.name}</div>
                    <div style={{ fontSize: 13, marginBottom: 12, color: 'var(--fg2)' }}>
                      {t('acctOps.pc.dailyParseLabel')} <strong style={{ color: '#3b82f6' }}>{tier.daily}</strong>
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
                      <div>{t('acctOps.pc.acctCapLabel')} <strong>{tier.accounts}</strong></div>
                      <div>{t('acctOps.pc.threadsLabel')} <strong>{tier.threads}</strong></div>
                    </div>

                    <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 8 }}>{t('acctOps.pc.featureListLabel')}</div>
                    <ul style={{ margin: 0, paddingLeft: 16, fontSize: 12, color: 'var(--fg2)', display: 'flex', flexDirection: 'column', gap: 6, flex: 1 }}>
                      {tier.features.map((f, i) => (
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
                          {t('acctOps.pc.adminAllPerks')}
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
                          {t('acctOps.pc.currentActiveTier')}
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
                          {t('acctOps.pc.higherTierOwned')}
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() =>
                            toast.info(t('acctOps.pc.upgradeToastMsg', { name: tier.name }), {
                              title: t('acctOps.pc.upgradeToastTitle'),
                            })
                          }
                          className="btn btn-primary"
                          style={{ width: '100%', fontSize: 12, padding: '7px 0', fontWeight: 600 }}
                        >
                          {t('acctOps.pc.applyUpgradeBtn')}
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
            <h3 style={{ margin: '0 0 4px', fontSize: 16, fontWeight: 700 }}>{t('acctOps.pc.auditTitle')}</h3>
            <p style={{ margin: 0, fontSize: 12, color: 'var(--fg2)' }}>
              {t('acctOps.pc.auditSub')}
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
              <span style={{ fontSize: 12, color: 'var(--fg2)', whiteSpace: 'nowrap' }}>{t('acctOps.pc.filterLabel')}</span>
              <select
                value={auditGroup}
                onChange={(e) => {
                  setAuditGroup(e.target.value)
                  setAuditPage(1)
                }}
                className="input"
                style={{ width: 160, padding: '5px 10px', fontSize: 12, borderRadius: 6 }}
              >
                <option value="">{t('acctOps.pc.allModules')}</option>
                <option value="AUTH">{t('acctOps.myAudit.modAuth')}</option>
                <option value="PARSE">{t('acctOps.myAudit.modParse')}</option>
                <option value="COLLECT">{t('acctOps.myAudit.modCollect')}</option>
                <option value="ACCOUNT">{t('acctOps.myAudit.modAccount')}</option>
                <option value="LIVE">{t('acctOps.myAudit.modLive')}</option>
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
                <option value="">{t('acctOps.pc.allStatuses')}</option>
                <option value="SUCCESS">{t('acctOps.myAudit.stSuccessOpt')}</option>
                <option value="FAILED">{t('acctOps.myAudit.stFailedOpt')}</option>
                <option value="BLOCKED">{t('acctOps.myAudit.stBlockedOpt')}</option>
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
                🔄 {auditLoading ? t('acctOps.pc.loading') : t('acctOps.pc.refreshLogs')}
              </button>
              <button
                onClick={handleExportAudit}
                className="btn btn-primary"
                style={{ fontSize: 12, padding: '6px 14px', display: 'inline-flex', alignItems: 'center', gap: 4, whiteSpace: 'nowrap' }}
              >
                {t('acctOps.pc.exportMyCsv')}
              </button>
            </div>
          </div>

          {/* Log Table */}
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, textAlign: 'left' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--line)', background: 'var(--bg3)', height: 36, color: 'var(--fg2)' }}>
                  <th style={{ padding: '8px 12px' }}>{t('acctOps.myAudit.colTime')}</th>
                  <th style={{ padding: '8px 10px' }}>{t('acctOps.myAudit.colModule')}</th>
                  <th style={{ padding: '8px 10px' }}>{t('acctOps.myAudit.colAction')}</th>
                  <th style={{ padding: '8px 10px' }}>{t('acctOps.myAudit.colTarget')}</th>
                  <th style={{ padding: '8px 10px' }}>{t('acctOps.myAudit.colQuota')}</th>
                  <th style={{ padding: '8px 10px' }}>{t('acctOps.myAudit.colDuration')}</th>
                  <th style={{ padding: '8px 10px' }}>{t('acctOps.myAudit.colStatus')}</th>
                  <th style={{ padding: '8px 12px', textAlign: 'right' }}>{t('acctOps.myAudit.detailBtn')}</th>
                </tr>
              </thead>
              <tbody>
                {auditLoading ? (
                  <tr>
                    <td colSpan={8} style={{ padding: 30, textAlign: 'center', color: 'var(--fg2)' }}>{t('acctOps.pc.loading')}</td>
                  </tr>
                ) : auditLogs.length === 0 ? (
                  <tr>
                    <td colSpan={8} style={{ padding: 40, textAlign: 'center', color: 'var(--fg2)' }}>{t('acctOps.pc.emptyAudit')}</td>
                  </tr>
                ) : (
                  auditLogs.map((l) => {
                    const isSuccess = l.status === 'SUCCESS'
                    const isBlocked = l.status === 'BLOCKED'

                    return (
                      <tr key={l.id} style={{ borderBottom: '1px solid var(--line)', height: 42 }}>
                        <td style={{ padding: '8px 12px', whiteSpace: 'nowrap' }}>{formatSafeTime(l.created_at) || '—'}</td>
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
                            {isSuccess ? t('acctOps.myAudit.stSuccess') : isBlocked ? t('acctOps.myAudit.stBlocked') : t('acctOps.myAudit.stFailed')}
                          </span>
                        </td>
                        <td style={{ padding: '8px 12px', textAlign: 'right' }}>
                          <button
                            onClick={() => setSelectedAuditLog(l)}
                            className="btn btn-secondary"
                            style={{ fontSize: 11, padding: '2px 8px' }}
                          >
                            {t('acctOps.myAudit.detailBtn')}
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
            <div>{t('acctOps.myAudit.totalRecords', { n: auditTotal })}</div>
            <div style={{ display: 'flex', gap: 6 }}>
              <button
                onClick={() => setAuditPage((p) => Math.max(1, p - 1))}
                disabled={auditPage <= 1 || auditLoading}
                className="btn btn-secondary"
                style={{ fontSize: 11, padding: '3px 8px' }}
              >
                {t('acctOps.myAudit.prevPage')}
              </button>
              <button
                onClick={() => setAuditPage((p) => p + 1)}
                disabled={auditPage * 20 >= auditTotal || auditLoading}
                className="btn btn-secondary"
                style={{ fontSize: 11, padding: '3px 8px' }}
              >
                {t('acctOps.myAudit.nextPage')}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Tab 5: Security */}
      {tab === 'security' && (() => {
        const trimmedNew = newPassword.trim()
        const hasLen = trimmedNew.length >= 6
        const hasStrongLen = trimmedNew.length >= 10
        const hasLetterAndNum = /[A-Za-z]/.test(trimmedNew) && /\d/.test(trimmedNew)
        const hasDiffFromOld = Boolean(trimmedNew) && trimmedNew !== oldPassword.trim()
        const hasConfirmMatch = Boolean(trimmedNew) && trimmedNew === confirmPassword.trim()
        const pwdChecklist = [
          {
            label: t('acctOps.pc.pwdRuleLen'),
            passed: hasLen,
            bonus: hasStrongLen,
          },
          {
            label: t('acctOps.pc.pwdRuleMix'),
            passed: hasLetterAndNum,
          },
          {
            label: t('acctOps.pc.pwdRuleDiff'),
            passed: hasDiffFromOld,
          },
          {
            label: t('acctOps.pc.pwdRuleMatch'),
            passed: hasConfirmMatch,
          },
        ]

        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))',
              gap: 16,
              alignItems: 'start',
            }}
          >
            {/* 左卡：修改登录密码 */}
            <div className="card" style={{ padding: 24 }}>
              <h3 style={{ margin: '0 0 8px', fontSize: 16, fontWeight: 700 }}>{t('acctOps.pc.changePwdTitle')}</h3>
              <p style={{ margin: '0 0 18px', fontSize: 13, color: 'var(--fg2)' }}>
                {t('acctOps.pc.changePwdSub')}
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
                <div style={{ marginBottom: 14 }}>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>{t('acctOps.pc.oldPwdLabel')}</label>
                  <input
                    type="password"
                    className="input"
                    value={oldPassword}
                    onChange={(e) => setOldPassword(e.target.value)}
                    placeholder={t('acctOps.pc.oldPwdPh')}
                    style={{ width: '100%', boxSizing: 'border-box' }}
                    disabled={pwdBusy}
                  />
                </div>

                <div style={{ marginBottom: 14 }}>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>{t('acctOps.pc.newPwdLabel')}</label>
                  <input
                    type="password"
                    className="input"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    placeholder={t('acctOps.pc.newPwdPh')}
                    style={{ width: '100%', boxSizing: 'border-box' }}
                    disabled={pwdBusy}
                  />
                </div>

                <div style={{ marginBottom: 20 }}>
                  <label style={{ display: 'block', fontSize: 13, fontWeight: 600, marginBottom: 6 }}>{t('acctOps.pc.confirmPwdLabel')}</label>
                  <input
                    type="password"
                    className="input"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    placeholder={t('acctOps.pc.confirmPwdPh')}
                    style={{ width: '100%', boxSizing: 'border-box' }}
                    disabled={pwdBusy}
                  />
                </div>

                <button type="submit" className="btn btn-primary" disabled={pwdBusy} style={{ width: '100%', padding: '10px 0' }}>
                  {pwdBusy ? t('acctOps.pc.savingPwd') : t('acctOps.pc.confirmPwdBtn')}
                </button>
              </form>
            </div>

            {/* 右卡：账号安全概览与建议 */}
            <div className="card" style={{ padding: 24, display: 'flex', flexDirection: 'column', gap: 16 }}>
              <div>
                <h3 style={{ margin: '0 0 6px', fontSize: 16, fontWeight: 700 }}>{t('acctOps.pc.secOverviewTitle')}</h3>
                <p style={{ margin: 0, fontSize: 12.5, color: 'var(--fg2)' }}>
                  {t('acctOps.pc.secOverviewSub')}
                </p>
              </div>

              {/* 当前账号与权限状态 */}
              <div
                style={{
                  padding: '12px 14px',
                  borderRadius: 8,
                  background: 'var(--bg3)',
                  border: '1px solid var(--line)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 9,
                  fontSize: 12.5,
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                  <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.currAccount')}</span>
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 700 }}>
                    <span>{user.username}</span>
                    <code style={{ fontSize: 11, color: 'var(--fg3)', fontWeight: 500 }}>{user.id}</code>
                  </span>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                  <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.roleAndPerms')}</span>
                  <span
                    style={{
                      padding: '2px 8px',
                      borderRadius: 999,
                      fontSize: 11.5,
                      fontWeight: 700,
                      background: isAdmin ? 'rgba(139, 92, 246, 0.14)' : 'rgba(59, 130, 246, 0.14)',
                      color: isAdmin ? '#8b5cf6' : '#2563eb',
                    }}
                  >
                    {isAdmin ? t('acctOps.pc.adminSiteWide') : t('acctOps.pc.tenantIsolated')}
                  </span>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                  <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.fieldStatus')}</span>
                  <span
                    style={{
                      fontWeight: 700,
                      color: user.status === 'active' ? '#10b981' : '#ef4444',
                    }}
                  >
                    {user.status === 'active' ? t('acctOps.pc.statusDotOn') : t('acctOps.pc.statusDotOff')}
                  </span>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                  <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.recentLogin')}</span>
                  <span style={{ color: 'var(--fg)' }}>{formatSafeTime(user.last_login_at) || t('acctOps.pc.currSessionActive')}</span>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                  <span style={{ color: 'var(--fg2)' }}>{t('acctOps.pc.ownedAccts')}</span>
                  <strong>{t('acctOps.pc.ownedAcctsVal', { n: allAccounts.length })}</strong>
                </div>
              </div>

              {/* 密码强度合规清单 */}
              <div>
                <div style={{ fontSize: 13, fontWeight: 700, marginBottom: 8 }}>{t('acctOps.pc.pwdChecklist')}</div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 7, fontSize: 12.5 }}>
                  {pwdChecklist.map((item) => {
                    const active = trimmedNew.length > 0
                    const color = !active ? 'var(--fg2)' : item.passed ? '#10b981' : '#f59e0b'
                    const icon = !active ? '○' : item.passed ? '✓' : '!'
                    return (
                      <div key={item.label} style={{ display: 'flex', alignItems: 'center', gap: 8, color }}>
                        <span
                          style={{
                            width: 18,
                            height: 18,
                            borderRadius: '50%',
                            flexShrink: 0,
                            display: 'inline-flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            fontSize: 11,
                            fontWeight: 700,
                            background: !active
                              ? 'var(--bg3)'
                              : item.passed
                              ? 'rgba(16, 185, 129, 0.14)'
                              : 'rgba(245, 158, 11, 0.14)',
                            border: `1px solid ${!active ? 'var(--line)' : color}`,
                          }}
                        >
                          {icon}
                        </span>
                        <span>{item.label}</span>
                      </div>
                    )
                  })}
                </div>
              </div>

              {/* 会话安全提示 */}
              <div
                style={{
                  padding: '12px 14px',
                  borderRadius: 8,
                  background: 'rgba(59, 130, 246, 0.07)',
                  border: '1px solid rgba(59, 130, 246, 0.22)',
                  fontSize: 12,
                  color: 'var(--fg2)',
                  lineHeight: 1.65,
                }}
              >
                <div style={{ fontWeight: 700, color: 'var(--fg)', marginBottom: 4 }}>{t('acctOps.pc.sessionTipsTitle')}</div>
                <ul style={{ margin: 0, paddingLeft: 16, display: 'flex', flexDirection: 'column', gap: 3 }}>
                  <li>{t('acctOps.pc.sessionTip1')}</li>
                  <li>{t('acctOps.pc.sessionTip2')}</li>
                  <li>{t('acctOps.pc.sessionTip3')}</li>
                </ul>
                <div style={{ marginTop: 10 }}>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => navigate('/user/audit')}
                    style={{ fontSize: 12 }}
                  >
                    {t('acctOps.pc.viewMyAuditBtn')}
                  </button>
                </div>
              </div>
            </div>
          </div>

          {/* 外部 AI Agent / MCP Server 专用 Scoped PAT 令牌管理 */}
          <ScopedPatCard />
          </div>
        )
      })()}

      {/* Selected Audit Log Modal */}
      {pageActive && selectedAuditLog && createPortal(
        <div
          role="dialog"
          aria-modal="true"
          aria-label={t('acctOps.myAudit.detailTitle', { id: selectedAuditLog.id })}
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            background: 'rgba(15, 23, 42, 0.65)',
            backdropFilter: 'blur(6px)',
            zIndex: 'var(--z-modal, 1300)' as CSSProperties['zIndex'],
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 16,
          }}
          onClick={() => setSelectedAuditLog(null)}
        >
          <div
            className="card"
            style={{
              width: 480,
              maxWidth: 'calc(100vw - 32px)',
              maxHeight: '90vh',
              overflowY: 'auto',
              padding: 20,
              background: 'var(--bg2)',
              border: '1px solid var(--line)',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <h4 style={{ margin: '0 0 12px', fontSize: 15 }}>{t('acctOps.myAudit.detailTitle', { id: selectedAuditLog.id })}</h4>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, fontSize: 12 }}>
              <div><strong>{t('acctOps.myAudit.fieldTime')}</strong> {formatSafeTime(selectedAuditLog.created_at) || '—'}</div>
              <div><strong>{t('acctOps.myAudit.fieldModAct')}</strong> {selectedAuditLog.action_group} · {selectedAuditLog.action_name}</div>
              <div style={{ wordBreak: 'break-all' }}><strong>{t('acctOps.myAudit.fieldTarget')}</strong> {selectedAuditLog.target_res || '—'}</div>
              <div><strong>{t('acctOps.myAudit.fieldQuota')}</strong> {t('acctOps.myAudit.quotaTimes', { n: selectedAuditLog.cost_quota })}</div>
              <div><strong>{t('acctOps.pc.fieldDuration')}</strong> {selectedAuditLog.duration_ms} ms</div>
              <div>
                <strong>{t('acctOps.pc.fieldDetails')}</strong>
                <pre style={{ margin: '6px 0 0', padding: 10, background: 'var(--bg3)', borderRadius: 4, maxHeight: 160, overflowY: 'auto', overflowX: 'auto', fontSize: 11 }}>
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
              <button onClick={() => setSelectedAuditLog(null)} className="btn btn-secondary">{t('acctOps.myAudit.close')}</button>
            </div>
          </div>
        </div>,
        document.body
      )}
    </div>
  )
}


