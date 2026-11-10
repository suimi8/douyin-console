import React, { useState, useRef, useEffect } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '../AuthContext'
import { ApiError } from '../api'
import MyAuditModal from './MyAuditModal'
import VIPCompareModal from './VIPCompareModal'

export default function UserNavPill() {
  const { user, logout, changePassword } = useAuth()
  const navigate = useNavigate()

  const [open, setOpen] = useState(false)
  const [showChangePwd, setShowChangePwd] = useState(false)
  const [showMyAudit, setShowMyAudit] = useState(false)
  const [showVIPCompare, setShowVIPCompare] = useState(false)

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
  const vipBadge = user.vip_badge || (isAdmin ? '👑 管理员' : 'VIP0 体验')
  const isUnlimited = user.quota_daily_limit === -1 || isAdmin
  const limit = user.quota_daily_limit ?? 20
  const used = user.quota_daily_used ?? 0
  const quotaPercent = isUnlimited ? 100 : Math.min(100, Math.round((used / limit) * 100))

  const handleChangePassword = async (e: React.FormEvent) => {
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
      setPwdSuccess('密码修改成功，请牢记新密码')
      setOldPassword('')
      setNewPassword('')
      setConfirmPassword('')
      setTimeout(() => {
        setShowChangePwd(false)
        setPwdSuccess(null)
      }, 1500)
    } catch (err) {
      if (err instanceof ApiError) setPwdError(err.message)
      else setPwdError('修改密码失败')
    } finally {
      setPwdBusy(false)
    }
  }

  return (
    <div ref={menuRef} style={{ position: 'relative' }}>
      {/* User Badge Button */}
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="user-nav-pill-trigger"
        aria-expanded={open}
        title={`当前用户: ${user.username} (${vipBadge}) - 点击展开用户中心`}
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
          width: 280,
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
                    <span style={{ color: '#10b981', fontWeight: 600 }}>· 剩 {user.days_left} 天</span>
                  )}
                </div>
              </div>
            </div>

            {/* Quota Progress Bar */}
            <div style={{ marginTop: 6, paddingTop: 6, borderTop: '1px solid var(--line)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, marginBottom: 4 }}>
                <span style={{ color: 'var(--fg2)' }}>今日解析额度</span>
                <span style={{ fontWeight: 700, color: isUnlimited ? '#10b981' : quotaPercent >= 90 ? '#ef4444' : '#3b82f6' }}>
                  {isUnlimited ? '无限制' : `${used} / ${limit} 次`}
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
              <span>托管账号上限</span>
              <span style={{ fontWeight: 600, color: 'var(--fg2)' }}>
                {isAdmin ? '无限制' : `${user.max_accounts ?? 1} 个`}
              </span>
            </div>
          </div>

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
            <span>会员特权与额度</span>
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
            <span>我的操作日志</span>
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
            <span>修改登录密码</span>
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
            <span>退出当前账号</span>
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
            width: '100vw',
            height: '100vh',
            background: 'rgba(15, 23, 42, 0.65)',
            backdropFilter: 'blur(6px)',
            WebkitBackdropFilter: 'blur(6px)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 999999,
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
                <h3 style={{ margin: 0, fontSize: 17, fontWeight: 700, color: 'var(--fg)' }}>修改登录密码</h3>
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
                <label style={{ display: 'block', fontSize: 13, marginBottom: 6, color: 'var(--fg2)' }}>原密码</label>
                <input
                  type="password"
                  className="input"
                  value={oldPassword}
                  onChange={(e) => setOldPassword(e.target.value)}
                  placeholder="请输入当前使用的旧密码"
                  style={{ width: '100%', boxSizing: 'border-box' }}
                  disabled={pwdBusy}
                  autoFocus
                />
              </div>
              <div style={{ marginBottom: 14 }}>
                <label style={{ display: 'block', fontSize: 13, marginBottom: 6, color: 'var(--fg2)' }}>新密码</label>
                <input
                  type="password"
                  className="input"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  placeholder="新密码 (至少 6 位)"
                  style={{ width: '100%', boxSizing: 'border-box' }}
                  disabled={pwdBusy}
                />
              </div>
              <div style={{ marginBottom: 20 }}>
                <label style={{ display: 'block', fontSize: 13, marginBottom: 6, color: 'var(--fg2)' }}>确认新密码</label>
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
              <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => setShowChangePwd(false)}
                  disabled={pwdBusy}
                >
                  取消
                </button>
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={pwdBusy}
                >
                  {pwdBusy ? '正在保存...' : '确认修改'}
                </button>
              </div>
            </form>
          </div>
        </div>,
        document.body
      )}

      {/* User's Own Audit Modal */}
      <MyAuditModal isOpen={showMyAudit} onClose={() => setShowMyAudit(false)} />

      {/* VIP Tiers Compare Modal */}
      <VIPCompareModal
        isOpen={showVIPCompare}
        onClose={() => setShowVIPCompare(false)}
        currentTier={user.vip_level ?? 0}
      />
    </div>
  )
}
