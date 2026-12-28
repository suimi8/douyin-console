import React, { useState, useRef, useEffect } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '../AuthContext'
import { ApiError } from '../api'
import { t, useLang } from '../i18n'
import { localizeVipBadge } from '../lib/vipI18n'

export default function UserNavPill() {
  useLang()
  const { user, logout, changePassword } = useAuth()
  const navigate = useNavigate()

  const [open, setOpen] = useState(false)
  const [showChangePwd, setShowChangePwd] = useState(false)

  const [oldPassword, setOldPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [pwdError, setPwdError] = useState<string | null>(null)
  const [pwdSuccess, setPwdSuccess] = useState<string | null>(null)
  const [pwdBusy, setPwdBusy] = useState(false)

  const menuRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [])

  if (!user) return null

  const isAdmin = user.role === 'admin'
  const vipBadge = localizeVipBadge(user.vip_level, user.vip_badge, isAdmin)
  const isUnlimited = user.quota_daily_limit === -1 || isAdmin
  const limit = user.quota_daily_limit ?? 20
  const used = user.quota_daily_used ?? 0
  const quotaPercent = isUnlimited ? 100 : Math.min(100, Math.round((used / limit) * 100))

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault()
    setPwdError(null)
    setPwdSuccess(null)
    if (!oldPassword.trim() || !newPassword.trim()) {
      setPwdError(t('chrome.user.pwdFillAll'))
      return
    }
    if (newPassword.trim().length < 6) {
      setPwdError(t('chrome.user.pwdTooShort'))
      return
    }
    if (newPassword.trim() !== confirmPassword.trim()) {
      setPwdError(t('chrome.user.pwdMismatch'))
      return
    }
    setPwdBusy(true)
    try {
      await changePassword(oldPassword.trim(), newPassword.trim())
      setPwdSuccess(t('chrome.user.pwdSuccess'))
      setOldPassword('')
      setNewPassword('')
      setConfirmPassword('')
      setTimeout(() => {
        setShowChangePwd(false)
        setPwdSuccess(null)
      }, 1500)
    } catch (err) {
      if (err instanceof ApiError) setPwdError(err.message)
      else setPwdError(t('chrome.user.pwdFailed'))
    } finally {
      setPwdBusy(false)
    }
  }

  return (
    <div ref={menuRef} style={{ position: 'relative' }} onKeyDown={event => {
      if (open && event.key === 'Escape') {
        setOpen(false)
        menuRef.current?.querySelector('button')?.focus()
      }
    }}>
      {/* User Badge Button */}
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="user-nav-pill-trigger"
        aria-label={t('chrome.user.centerAria', { username: user.username })}
        aria-expanded={open}
        title={t('chrome.user.centerTitle', { username: user.username, badge: vipBadge })}
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 7,
          padding: '4px 10px 4px 6px',
          borderRadius: 20,
          background: open ? 'var(--bg3)' : 'var(--bg2)',
          border: '1px solid var(--line)',
          color: 'var(--fg)',
          cursor: 'pointer',
          transition: 'all 0.15s ease',
        }}
      >
        <div style={{
          width: 22,
          height: 22,
          borderRadius: '50%',
          background: isAdmin ? 'linear-gradient(135deg, #8b5cf6, #ec4899)' : 'linear-gradient(135deg, #3b82f6, #06b6d4)',
          color: '#fff',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          fontSize: 11,
          fontWeight: 700,
          boxShadow: '0 1px 3px rgba(0,0,0,0.15)'
        }}>
          {user.username.slice(0, 1).toUpperCase()}
        </div>
        <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--fg)' }}>{user.username}</span>
        <span style={{
          fontSize: 10,
          padding: '1px 6px',
          borderRadius: 10,
          background: isAdmin
            ? 'rgba(139, 92, 246, 0.15)'
            : (user.vip_level ?? 0) >= 2
            ? 'rgba(245, 158, 11, 0.15)'
            : 'rgba(59, 130, 246, 0.15)',
          color: isAdmin
            ? '#8b5cf6'
            : (user.vip_level ?? 0) >= 2
            ? '#d97706'
            : '#2563eb',
          fontWeight: 700,
        }}>
          {vipBadge}
        </span>
        <span style={{
          fontSize: 9,
          color: 'var(--fg3)',
          marginLeft: 1,
          transform: open ? 'rotate(180deg)' : 'none',
          transition: 'transform 0.15s ease',
        }}>
          ▼
        </span>
      </button>

      {/* Dropdown Menu (Strictly follows theme tokens: pure white in light, deep slate in dark) */}
      {open && (
        <div style={{
          position: 'absolute',
          top: 'calc(100% + 6px)',
          right: 0,
          width: 'min(280px, calc(100vw - 28px))',
          maxHeight: 'calc(100dvh - 64px)',
          overflowY: 'auto',
          overflowWrap: 'anywhere',
          background: 'var(--bg2)',
          border: '1px solid var(--line-strong, var(--line))',
          borderRadius: 14,
          boxShadow: 'var(--shadow)',
          padding: 10,
          zIndex: 1000,
          color: 'var(--fg)',
        }}>
          {/* User profile card */}
          <div style={{
            padding: '12px 14px',
            borderRadius: 10,
            background: 'var(--bg3)',
            border: '1px solid var(--line-soft, var(--line))',
            marginBottom: 10,
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
              <div style={{
                width: 34,
                height: 34,
                borderRadius: '50%',
                background: isAdmin ? 'linear-gradient(135deg, #8b5cf6, #ec4899)' : 'linear-gradient(135deg, #3b82f6, #06b6d4)',
                color: '#fff',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                fontSize: 14,
                fontWeight: 700,
              }}>
                {user.username.slice(0, 1).toUpperCase()}
              </div>
              <div style={{ overflow: 'hidden', flex: 1 }}>
                <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {user.username}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg2)', display: 'flex', alignItems: 'center', gap: 4 }}>
                  <span>{vipBadge}</span>
                  {user.days_left !== null && user.days_left !== undefined && (
                    <span style={{ color: '#10b981', fontWeight: 600 }}>{t('chrome.user.daysLeft', { days: user.days_left })}</span>
                  )}
                </div>
              </div>
            </div>

            {/* Quota Progress Bar */}
            <div style={{ marginTop: 6, paddingTop: 6, borderTop: '1px solid var(--line)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, marginBottom: 4 }}>
                <span style={{ color: 'var(--fg2)' }}>{t('chrome.user.dailyQuota')}</span>
                <span style={{ fontWeight: 700, color: isUnlimited ? '#10b981' : quotaPercent >= 90 ? '#ef4444' : '#3b82f6' }}>
                  {isUnlimited ? t('chrome.user.unlimited') : t('chrome.user.quotaUsage', { used, limit })}
                </span>
              </div>
              {!isUnlimited && (
                <div style={{ width: '100%', height: 5, borderRadius: 3, background: 'var(--line)', overflow: 'hidden' }}>
                  <div
                    style={{
                      width: `${quotaPercent}%`,
                      height: '100%',
                      background: quotaPercent >= 90 ? '#ef4444' : '#3b82f6',
                      transition: 'width 0.3s ease',
                    }}
                  />
                </div>
              )}
            </div>

            <div style={{ fontSize: 11, color: 'var(--fg3)', display: 'flex', justifyContent: 'space-between', marginTop: 8, paddingTop: 4, borderTop: '1px solid var(--line)' }}>
              <span>{t('chrome.user.accountLimit')}</span>
              <span style={{ fontWeight: 600, color: 'var(--fg2)' }}>
                {isAdmin ? t('chrome.user.unlimited') : t('chrome.user.accountCount', { count: user.max_accounts ?? 1 })}
              </span>
            </div>
          </div>

          {/* Action: User Profile */}
          <button
            type="button"
            onClick={() => {
              setOpen(false)
              navigate('/user/profile')
            }}
            style={{
              width: '100%',
              textAlign: 'left',
              padding: '8px 10px',
              fontSize: 13,
              borderRadius: 6,
              background: 'transparent',
              border: 'none',
              color: 'var(--fg)',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              transition: 'background 0.15s ease',
            }}
            onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--bg3)')}
            onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
          >
            <span>👤</span>
            <span>{t('chrome.user.menuProfile')}</span>
          </button>

          {/* Action: Managed Accounts */}
          <button
            type="button"
            onClick={() => {
              setOpen(false)
              navigate('/user/accounts')
            }}
            style={{
              width: '100%',
              textAlign: 'left',
              padding: '8px 10px',
              fontSize: 13,
              borderRadius: 6,
              background: 'transparent',
              border: 'none',
              color: 'var(--fg)',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              transition: 'background 0.15s ease',
            }}
            onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--bg3)')}
            onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
          >
            <span>🔐</span>
            <span>{t('chrome.user.menuAccounts')}</span>
          </button>

          {/* Action: My VIP & Quota */}
          <button
            type="button"
            onClick={() => {
              setOpen(false)
              navigate('/user/vip')
            }}
            style={{
              width: '100%',
              textAlign: 'left',
              padding: '8px 10px',
              fontSize: 13,
              borderRadius: 6,
              background: 'transparent',
              border: 'none',
              color: 'var(--fg)',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              transition: 'background 0.15s ease',
            }}
            onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--bg3)')}
            onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
          >
            <span>💎</span>
            <span>{t('chrome.user.menuVip')}</span>
          </button>

          {/* Action: My Audit Logs */}
          <button
            type="button"
            onClick={() => {
              setOpen(false)
              navigate('/user/audit')
            }}
            style={{
              width: '100%',
              textAlign: 'left',
              padding: '8px 10px',
              fontSize: 13,
              borderRadius: 6,
              background: 'transparent',
              border: 'none',
              color: 'var(--fg)',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              transition: 'background 0.15s ease',
            }}
            onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--bg3)')}
            onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
          >
            <span>📜</span>
            <span>{t('chrome.user.menuAudit')}</span>
          </button>

          {/* Action: Change Password */}
          <button
            type="button"
            onClick={() => {
              setOpen(false)
              setShowChangePwd(true)
            }}
            style={{
              width: '100%',
              textAlign: 'left',
              padding: '8px 10px',
              fontSize: 13,
              borderRadius: 6,
              background: 'transparent',
              border: 'none',
              color: 'var(--fg)',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              transition: 'background 0.15s ease',
            }}
            onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--bg3)')}
            onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
          >
            <span>🔑</span>
            <span>{t('chrome.user.menuChangePwd')}</span>
          </button>

          <div style={{ borderTop: '1px solid var(--line)', margin: '6px 0' }} />

          {/* Action: Logout */}
          <button
            type="button"
            onClick={() => {
              setOpen(false)
              logout()
            }}
            style={{
              width: '100%',
              textAlign: 'left',
              padding: '8px 10px',
              fontSize: 13,
              borderRadius: 6,
              background: 'transparent',
              border: 'none',
              color: 'var(--bad, #ef4444)',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              transition: 'background 0.15s ease',
            }}
            onMouseEnter={(e) => (e.currentTarget.style.background = 'var(--err-bg, rgba(239, 68, 68, 0.1))')}
            onMouseLeave={(e) => (e.currentTarget.style.background = 'transparent')}
          >
            <span>🚪</span>
            <span>{t('chrome.user.menuLogout')}</span>
          </button>
        </div>
      )}

      {/* Change Password Modal (Rendered via createPortal to body to completely avoid topbar clipping) */}
      {showChangePwd && createPortal(
        <div
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            width: '100%',
            height: '100dvh',
            background: 'rgba(15, 23, 42, 0.65)',
            backdropFilter: 'blur(6px)',
            WebkitBackdropFilter: 'blur(6px)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 'var(--z-popover)',
            padding: 20,
            boxSizing: 'border-box',
          }}
          onClick={() => setShowChangePwd(false)}
        >
          <div
            className="card"
            style={{
              width: 420,
              maxWidth: '92vw',
              maxHeight: 'calc(100dvh - 40px)',
              overflowY: 'auto',
              padding: '24px 28px',
              borderRadius: 14,
              background: 'var(--bg2)',
              border: '1px solid var(--line-strong, var(--line))',
              boxShadow: '0 25px 50px -12px rgba(0, 0, 0, 0.35)',
              color: 'var(--fg)',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 16 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span style={{ fontSize: 20 }}>🔑</span>
                <h3 style={{ margin: 0, fontSize: 17, fontWeight: 700, color: 'var(--fg)' }}>{t('chrome.user.menuChangePwd')}</h3>
              </div>
              <button
                type="button"
                onClick={() => setShowChangePwd(false)}
                className="btn btn-secondary"
                style={{ padding: '2px 8px', fontSize: 12 }}
              >
                ✕
              </button>
            </div>

            {pwdError && (
              <div style={{ padding: '8px 12px', background: 'var(--err-bg)', border: '1px solid var(--err-line)', color: 'var(--bad)', borderRadius: 6, fontSize: 12, marginBottom: 14 }}>
                {pwdError}
              </div>
            )}
            {pwdSuccess && (
              <div style={{ padding: '8px 12px', background: 'var(--ok-bg)', border: '1px solid var(--ok-line)', color: 'var(--ok)', borderRadius: 6, fontSize: 12, marginBottom: 14 }}>
                {pwdSuccess}
              </div>
            )}
            <form onSubmit={handleChangePassword}>
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, marginBottom: 6, color: 'var(--fg2)' }}>{t('chrome.user.oldPwdLabel')}</label>
                <input
                  type="password"
                  className="input"
                  value={oldPassword}
                  onChange={(e) => setOldPassword(e.target.value)}
                  placeholder={t('chrome.user.oldPwdPlaceholder')}
                  style={{ width: '100%', boxSizing: 'border-box' }}
                  disabled={pwdBusy}
                  autoFocus
                />
              </div>
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, marginBottom: 6, color: 'var(--fg2)' }}>{t('chrome.user.newPwdLabel')}</label>
                <input
                  type="password"
                  className="input"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  placeholder={t('chrome.user.newPwdPlaceholder')}
                  style={{ width: '100%', boxSizing: 'border-box' }}
                  disabled={pwdBusy}
                />
              </div>
              <div style={{ marginBottom: 20 }}>
                <label style={{ display: 'block', fontSize: 13, marginBottom: 6, color: 'var(--fg2)' }}>{t('chrome.user.confirmPwdLabel')}</label>
                <input
                  type="password"
                  className="input"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  placeholder={t('chrome.user.confirmPwdPlaceholder')}
                  style={{ width: '100%', boxSizing: 'border-box' }}
                  disabled={pwdBusy}
                />
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setShowChangePwd(false)}
                  disabled={pwdBusy}
                >
                  {t('common.cancel')}
                </button>
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={pwdBusy}
                >
                  {pwdBusy ? t('chrome.user.savingPwd') : t('chrome.user.confirmChangePwd')}
                </button>
              </div>
            </form>
          </div>
        </div>,
        document.body
      )}
    </div>
  )
}
