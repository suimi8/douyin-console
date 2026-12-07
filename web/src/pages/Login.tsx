import React, { useState } from 'react'
import { useAuth } from '../AuthContext'
import ThemeSwitch from '../components/ThemeSwitch'
import LangSwitch from '../components/LangSwitch'
import { ApiError, clearAllAuthTokens } from '../api'
import { toast } from '../components/Toast'

export default function Login() {
  const { login, register } = useAuth()
  const [tab, setTab] = useState<'login' | 'register'>('login')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)

    const u = username.trim()
    const p = password.trim()
    if (!u) {
      setError('请输入用户名')
      return
    }
    if (!p) {
      setError('请输入密码')
      return
    }
    if (tab === 'register') {
      if (u.length < 3) {
        setError('用户名长度至少为 3 个字符')
        return
      }
      if (p.length < 6) {
        setError('密码长度至少为 6 个字符')
        return
      }
      if (p !== confirmPassword.trim()) {
        setError('两次输入的密码不一致')
        return
      }
    }

    setBusy(true)
    try {
      if (tab === 'login') {
        await login(u, p)
      } else {
        await register(u, p)
      }
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.message || '操作失败，请核对信息')
      } else if (err instanceof Error) {
        setError(err.message)
      } else {
        setError('网络或服务异常，请稍后重试')
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="login-container" style={{
      minHeight: '100vh',
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      position: 'relative',
      padding: '24px',
      background: 'radial-gradient(circle at top right, rgba(99, 102, 241, 0.12), transparent 45%), radial-gradient(circle at bottom left, rgba(236, 72, 153, 0.08), transparent 40%)'
    }}>
      {/* Top right widgets */}
      <div style={{ position: 'absolute', top: 20, right: 24, display: 'flex', gap: 12, alignItems: 'center' }}>
        <ThemeSwitch />
        <LangSwitch />
      </div>

      <div className="card" style={{
        width: '100%',
        maxWidth: 440,
        padding: '36px 32px',
        boxShadow: '0 20px 40px -15px rgba(0,0,0,0.3)',
        borderRadius: 16,
        border: '1px solid var(--border-color, rgba(255,255,255,0.12))',
        backdropFilter: 'blur(16px)'
      }}>
        {/* Logo and Brand Title */}
        <div style={{ textAlign: 'center', marginBottom: 28 }}>
          <div style={{
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            width: 56,
            height: 56,
            borderRadius: 14,
            background: 'linear-gradient(135deg, #3b82f6 0%, #8b5cf6 100%)',
            color: '#fff',
            fontSize: 26,
            fontWeight: 800,
            marginBottom: 16,
            boxShadow: '0 8px 16px -4px rgba(59, 130, 246, 0.4)'
          }}>
            抖
          </div>
          <h1 style={{ fontSize: 22, fontWeight: 700, margin: '0 0 8px', letterSpacing: '-0.02em' }}>
            创作者工作台 · SaaS 云平台
          </h1>
          <p style={{ margin: 0, fontSize: 13, color: 'var(--text-muted, #888)' }}>
            严格多租户隔离 · 矩阵账号管控 · 智能自动化分析
          </p>
        </div>

        {/* Tab switcher */}
        <div style={{
          display: 'flex',
          background: 'var(--bg-secondary, rgba(0,0,0,0.06))',
          padding: 4,
          borderRadius: 10,
          marginBottom: 24
        }}>
          <button
            type="button"
            onClick={() => { setTab('login'); setError(null); }}
            style={{
              flex: 1,
              padding: '8px 0',
              fontSize: 14,
              fontWeight: tab === 'login' ? 600 : 400,
              borderRadius: 8,
              border: 'none',
              background: tab === 'login' ? 'var(--bg-primary, #fff)' : 'transparent',
              color: tab === 'login' ? 'var(--text-primary, #111)' : 'var(--text-muted, #888)',
              boxShadow: tab === 'login' ? '0 2px 6px rgba(0,0,0,0.08)' : 'none',
              cursor: 'pointer',
              transition: 'all 0.2s'
            }}
          >
            账号登录
          </button>
          <button
            type="button"
            onClick={() => { setTab('register'); setError(null); }}
            style={{
              flex: 1,
              padding: '8px 0',
              fontSize: 14,
              fontWeight: tab === 'register' ? 600 : 400,
              borderRadius: 8,
              border: 'none',
              background: tab === 'register' ? 'var(--bg-primary, #fff)' : 'transparent',
              color: tab === 'register' ? 'var(--text-primary, #111)' : 'var(--text-muted, #888)',
              boxShadow: tab === 'register' ? '0 2px 6px rgba(0,0,0,0.08)' : 'none',
              cursor: 'pointer',
              transition: 'all 0.2s'
            }}
          >
            注册新租户
          </button>
        </div>

        {/* Error notification */}
        {error && (
          <div style={{
            padding: '10px 14px',
            marginBottom: 20,
            borderRadius: 8,
            background: 'rgba(239, 68, 68, 0.1)',
            border: '1px solid rgba(239, 68, 68, 0.3)',
            color: '#ef4444',
            fontSize: 13,
            display: 'flex',
            alignItems: 'center',
            gap: 8
          }}>
            <span>⚠</span>
            <span>{error}</span>
          </div>
        )}

        {/* Login / Register Form */}
        <form onSubmit={handleSubmit}>
          <div style={{ marginBottom: 16 }}>
            <label style={{ display: 'block', fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
              用户名
            </label>
            <input
              type="text"
              autoFocus
              className="input"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="请输入您的登录用户名"
              style={{ width: '100%', boxSizing: 'border-box' }}
              disabled={busy}
            />
          </div>

          <div style={{ marginBottom: tab === 'register' ? 16 : 24 }}>
            <label style={{ display: 'block', fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
              密码
            </label>
            <input
              type="password"
              className="input"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="请输入密码 (至少 6 位)"
              style={{ width: '100%', boxSizing: 'border-box' }}
              disabled={busy}
            />
          </div>

          {tab === 'register' && (
            <div style={{ marginBottom: 24 }}>
              <label style={{ display: 'block', fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
                确认密码
              </label>
              <input
                type="password"
                className="input"
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                placeholder="请再次输入密码进行确认"
                style={{ width: '100%', boxSizing: 'border-box' }}
                disabled={busy}
              />
            </div>
          )}

          <button
            type="submit"
            className="btn btn-primary"
            disabled={busy}
            style={{
              width: '100%',
              padding: '12px 0',
              fontSize: 15,
              fontWeight: 600,
              borderRadius: 8,
              justifyContent: 'center',
              background: 'linear-gradient(135deg, #3b82f6 0%, #6366f1 100%)',
              border: 'none',
              cursor: busy ? 'not-allowed' : 'pointer'
            }}
          >
            {busy ? '正在提交...' : tab === 'login' ? '立即登录' : '立即注册'}
          </button>
        </form>

        {/* Hints */}
        <div style={{
          marginTop: 24,
          paddingTop: 16,
          borderTop: '1px dashed var(--border-color, rgba(255,255,255,0.1))',
          fontSize: 12,
          color: 'var(--text-muted, #888)',
          textAlign: 'center',
          lineHeight: 1.6
        }}>
          注册即可享受独立的抖音矩阵账号管理与数据空间
        </div>

        
        {/* Guest mode entry */}
        <div style={{ marginTop: 14, textAlign: 'center' }}>
          <a
            href="/dashboard"
            style={{
              color: 'var(--accent, #6366f1)',
              fontSize: 13,
              fontWeight: 500,
              textDecoration: 'none',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 4
            }}
          >
            免登录以游客身份体验（支持免登视频解析） →
          </a>
        </div>

        {/* Reset helper */}
        <div style={{ marginTop: 14, textAlign: 'center' }}>
          <button
            type="button"
            onClick={() => {
              clearAllAuthTokens()
              setError(null)
              toast.success('已清空本地全部残留会话与登录凭据，您可以输入账号密码登录。', { title: '清理完成' })
            }}
            style={{
              background: 'transparent',
              border: 'none',
              color: 'var(--text-muted, #888)',
              fontSize: 12,
              cursor: 'pointer',
              textDecoration: 'underline'
            }}
          >
            🧹 清理本地残留会话与缓存
          </button>
        </div>
      </div>
    </div>
  )
}
