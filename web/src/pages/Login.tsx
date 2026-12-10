import React, { useMemo, useState } from 'react'
import { useAuth } from '../AuthContext'
import ThemeSwitch from '../components/ThemeSwitch'
import LangSwitch from '../components/LangSwitch'
import { ApiError, clearAllAuthTokens, getConsoleToken } from '../api'
import { toast } from '../components/Toast'
import { Badge, Button } from '../components/ui'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from '../components/StepWizard'

type LoginStep = 'mode' | 'credentials' | 'confirm'
const FLOW_KEY = 'auth.saas_login'

export default function Login() {
  const { login, register } = useAuth()
  const [tab, setTab] = useState<'login' | 'register'>('login')
  const [step, setStep] = useState<LoginStep>('mode')
  const [flowMode] = useStepFlowMode(FLOW_KEY)
  const [hasLocalToken, setHasLocalToken] = useState<boolean>(() => Boolean(getConsoleToken()))
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const trimmedUser = username.trim()
  const trimmedPass = password.trim()
  const trimmedConfirm = confirmPassword.trim()

  const userOk = tab === 'register' ? trimmedUser.length >= 3 : trimmedUser.length > 0
  const passOk = tab === 'register' ? trimmedPass.length >= 6 : trimmedPass.length > 0
  const confirmOk = tab === 'login' || (trimmedConfirm.length > 0 && trimmedPass === trimmedConfirm)
  const credentialsReady = userOk && passOk && confirmOk

  const wizardSteps = useMemo<WizardStepDef<LoginStep>[]>(
    () => [
      {
        id: 'mode',
        title: '选择认证方式',
        desc: tab === 'login' ? '账号登录 · 进入已有租户空间' : '注册新租户 · 开通独立隔离空间',
        done: true,
        badge: tab === 'login' ? '登录' : '注册',
      },
      {
        id: 'credentials',
        title: '填写并校验凭据',
        desc: tab === 'register' ? '用户名≥3位、密码≥6位并确认一致' : '输入登录用户名与密码',
        done: credentialsReady,
        badge: credentialsReady ? '已通过' : '待填写',
      },
      {
        id: 'confirm',
        title: '确认进入工作台',
        desc: tab === 'login' ? '核对信息并提交登录' : '核对信息并创建租户',
        done: false,
        unlocked: credentialsReady,
        lockReason: '请先在第 2 步完成凭据填写并通过规则校验',
        badge: busy ? '提交中' : credentialsReady ? '可提交' : '待就绪',
      },
    ],
    [tab, credentialsReady, busy],
  )

  const handleClearCache = () => {
    clearAllAuthTokens()
    setHasLocalToken(false)
    setError(null)
    toast.success('已清空本地全部残留会话与登录凭据，您可以输入账号密码登录。', { title: '清理完成' })
  }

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

  const renderModeSwitcher = () => (
    <div style={{
      display: 'flex',
      background: 'var(--bg-secondary, rgba(0,0,0,0.06))',
      padding: 4,
      borderRadius: 10,
    }}>
      <button
        type="button"
        onClick={() => { setTab('login'); setError(null) }}
        style={{
          flex: 1,
          padding: '9px 0',
          fontSize: 14,
          fontWeight: tab === 'login' ? 600 : 400,
          borderRadius: 8,
          border: 'none',
          background: tab === 'login' ? 'var(--bg-primary, #fff)' : 'transparent',
          color: tab === 'login' ? 'var(--text-primary, #111)' : 'var(--text-muted, #888)',
          boxShadow: tab === 'login' ? '0 2px 6px rgba(0,0,0,0.08)' : 'none',
          cursor: 'pointer',
          transition: 'all 0.2s',
        }}
      >
        账号登录
      </button>
      <button
        type="button"
        onClick={() => { setTab('register'); setError(null) }}
        style={{
          flex: 1,
          padding: '9px 0',
          fontSize: 14,
          fontWeight: tab === 'register' ? 600 : 400,
          borderRadius: 8,
          border: 'none',
          background: tab === 'register' ? 'var(--bg-primary, #fff)' : 'transparent',
          color: tab === 'register' ? 'var(--text-primary, #111)' : 'var(--text-muted, #888)',
          boxShadow: tab === 'register' ? '0 2px 6px rgba(0,0,0,0.08)' : 'none',
          cursor: 'pointer',
          transition: 'all 0.2s',
        }}
      >
        注册新租户
      </button>
    </div>
  )

  const renderValidationPills = () => (
    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
      <Badge tone={userOk ? 'ok' : 'warn'}>
        {tab === 'register'
          ? (userOk ? '✓ 用户名 ≥ 3 位' : '○ 用户名需 ≥ 3 位')
          : (userOk ? '✓ 用户名已填写' : '○ 请输入用户名')}
      </Badge>
      <Badge tone={passOk ? 'ok' : 'warn'}>
        {tab === 'register'
          ? (passOk ? '✓ 密码 ≥ 6 位' : '○ 密码需 ≥ 6 位')
          : (passOk ? '✓ 密码已填写' : '○ 请输入密码')}
      </Badge>
      {tab === 'register' && (
        <Badge tone={confirmOk ? 'ok' : 'warn'}>
          {confirmOk ? '✓ 两次密码一致' : '○ 请确认密码一致'}
        </Badge>
      )}
    </div>
  )

  const renderCredentialInputs = (autoFocusUser: boolean) => (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div>
        <label style={{ display: 'block', fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
          用户名
        </label>
        <input
          type="text"
          autoFocus={autoFocusUser}
          className="input"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          placeholder={tab === 'register' ? '请输入新租户用户名 (至少 3 位)' : '请输入您的登录用户名'}
          style={{ width: '100%', boxSizing: 'border-box' }}
          disabled={busy}
        />
      </div>

      <div>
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
        <div>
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

      {renderValidationPills()}
    </div>
  )

  const pendingHint =
    step === 'credentials'
      ? (tab === 'register' ? '请满足用户名≥3位、密码≥6位且两次密码一致' : '请填写用户名与登录密码')
      : step === 'confirm'
        ? (credentialsReady ? '核对信息无误后点击右侧提交或按 Enter 进入工作台' : '请先补齐必填凭据并通过校验')
        : '已选定认证方式，点击下一步填写凭据'

  const readyHint =
    step === 'mode'
      ? `已选择「${tab === 'login' ? '账号登录' : '注册新租户'}」，可进入第 2 步填写凭据`
      : step === 'credentials'
        ? '凭据规则校验已全部通过，可进入确认提交（或直接按 Enter 提交）'
        : '所有条件已就绪，点击提交进入工作台'

  return (
    <div className="login-container" style={{
      minHeight: '100vh',
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      position: 'relative',
      padding: '24px',
      background: 'radial-gradient(circle at top right, rgba(99, 102, 241, 0.12), transparent 45%), radial-gradient(circle at bottom left, rgba(236, 72, 153, 0.08), transparent 40%)',
    }}>
      {/* Top right widgets */}
      <div style={{ position: 'absolute', top: 20, right: 24, display: 'flex', gap: 12, alignItems: 'center' }}>
        <ThemeSwitch />
        <LangSwitch />
      </div>

      <div className="card" style={{
        width: '100%',
        maxWidth: 560,
        padding: '28px 28px',
        boxShadow: '0 20px 40px -15px rgba(0,0,0,0.3)',
        borderRadius: 16,
        border: '1px solid var(--border-color, rgba(255,255,255,0.12))',
        backdropFilter: 'blur(16px)',
      }}>
        {/* Logo and Brand Title */}
        <div style={{ textAlign: 'center', marginBottom: 18 }}>
          <div style={{
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            width: 50,
            height: 50,
            borderRadius: 13,
            background: 'linear-gradient(135deg, #3b82f6 0%, #8b5cf6 100%)',
            color: '#fff',
            fontSize: 24,
            fontWeight: 800,
            marginBottom: 12,
            boxShadow: '0 8px 16px -4px rgba(59, 130, 246, 0.4)',
          }}>
            抖
          </div>
          <h1 style={{ fontSize: 21, fontWeight: 700, margin: '0 0 6px', letterSpacing: '-0.02em' }}>
            创作者工作台 · SaaS 云平台
          </h1>
          <p style={{ margin: 0, fontSize: 13, color: 'var(--text-muted, #888)' }}>
            严格多租户隔离 · 矩阵账号管控 · 智能自动化分析
          </p>
        </div>

        <div className="wiz-shell">
          <StepWizardBar
            flowKey={FLOW_KEY}
            title="SaaS 登录认证向导"
            compact
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
          />

          {/* Error notification */}
          {error && (
            <div style={{
              padding: '10px 14px',
              borderRadius: 8,
              background: 'rgba(239, 68, 68, 0.1)',
              border: '1px solid rgba(239, 68, 68, 0.3)',
              color: '#ef4444',
              fontSize: 13,
              display: 'flex',
              alignItems: 'center',
              gap: 8,
            }}>
              <span>⚠</span>
              <span>{error}</span>
            </div>
          )}

          {/* Login / Register Form */}
          <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            {/* Step 1: 选择认证方式 */}
            {step === 'mode' && (
              <div className="wiz-panel-stage">
                <StepStageBanner
                  stepNumber={1}
                  title="选择认证方式"
                  subtitle="切换「账号登录」或「注册新租户」，可同步检查本地会话缓存或以游客身份体验"
                />

                {renderModeSwitcher()}

                {/* Local session status + clear cache + guest preview */}
                <div
                  style={{
                    padding: '12px 14px',
                    borderRadius: 10,
                    border: '1px solid var(--line)',
                    background: 'var(--bg2)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 10,
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <Badge tone={hasLocalToken ? 'warn' : 'ok'}>
                        {hasLocalToken ? '检测到本地残留会话 Token' : '本地会话状态洁净'}
                      </Badge>
                      <span className="muted" style={{ fontSize: 12 }}>
                        {hasLocalToken ? '切换租户账号前建议先一键清理残留凭据' : '无残留会话冲突，可放心登录'}
                      </span>
                    </div>
                    <Button size="sm" kind="ghost" onClick={handleClearCache}>
                      🧹 清理本地缓存
                    </Button>
                  </div>

                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', paddingTop: 8, borderTop: '1px dashed var(--line)' }}>
                    <span className="muted" style={{ fontSize: 12 }}>
                      想先试用功能？支持免登录体验视频解析等基础能力
                    </span>
                    <a
                      href="/dashboard"
                      style={{
                        color: 'var(--accent, #6366f1)',
                        fontSize: 12.5,
                        fontWeight: 600,
                        textDecoration: 'none',
                      }}
                    >
                      免登录以游客身份体验 →
                    </a>
                  </div>
                </div>

                {/* 自定义模式：允许在第 1 步同屏直接填写全部字段并提交 */}
                {flowMode === 'custom' && (
                  <div
                    style={{
                      padding: '14px',
                      borderRadius: 10,
                      border: '1px dashed color-mix(in srgb, var(--accent) 40%, var(--line))',
                      background: 'var(--bg)',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 12,
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                      <strong style={{ fontSize: 12.5 }}>🎛️ 自定义操作 · 同屏直填凭据</strong>
                      <span className="muted" style={{ fontSize: 11.5 }}>满足规则后可直接提交或切至任意步</span>
                    </div>
                    {renderCredentialInputs(false)}
                    <button
                      type="submit"
                      className="btn btn-primary"
                      disabled={busy || !credentialsReady}
                      style={{
                        width: '100%',
                        padding: '11px 0',
                        fontSize: 14,
                        fontWeight: 600,
                        borderRadius: 8,
                        justifyContent: 'center',
                        background: 'linear-gradient(135deg, #3b82f6 0%, #6366f1 100%)',
                        border: 'none',
                        opacity: busy || !credentialsReady ? 0.55 : 1,
                        cursor: busy || !credentialsReady ? 'not-allowed' : 'pointer',
                      }}
                    >
                      {busy ? '正在提交...' : tab === 'login' ? '立即登录' : '立即注册'}
                    </button>
                  </div>
                )}
              </div>
            )}

            {/* Step 2: 填写并校验凭据 */}
            {step === 'credentials' && (
              <div className="wiz-panel-stage">
                <StepStageBanner
                  stepNumber={2}
                  title="填写并校验凭据"
                  subtitle={tab === 'login' ? '填写您的 SaaS 账号用户名与密码，实时核验输入规则' : '填写新租户账号信息，满足长度与一致性校验后解锁下一步'}
                  actions={
                    <Badge tone="info">{tab === 'login' ? '账号登录' : '注册新租户'}</Badge>
                  }
                />

                {flowMode === 'custom' && renderModeSwitcher()}

                {renderCredentialInputs(true)}

                {flowMode === 'custom' && (
                  <button
                    type="submit"
                    className="btn btn-primary"
                    disabled={busy || !credentialsReady}
                    style={{
                      width: '100%',
                      padding: '11px 0',
                      fontSize: 14,
                      fontWeight: 600,
                      borderRadius: 8,
                      justifyContent: 'center',
                      background: 'linear-gradient(135deg, #3b82f6 0%, #6366f1 100%)',
                      border: 'none',
                      opacity: busy || !credentialsReady ? 0.55 : 1,
                      cursor: busy || !credentialsReady ? 'not-allowed' : 'pointer',
                    }}
                  >
                    {busy ? '正在提交...' : tab === 'login' ? '立即登录' : '立即注册'}
                  </button>
                )}
              </div>
            )}

            {/* Step 3: 确认进入工作台 */}
            {step === 'confirm' && (
              <div className="wiz-panel-stage">
                <StepStageBanner
                  stepNumber={3}
                  title="确认进入工作台"
                  subtitle="确认认证方式与账号信息无误后提交，或直接按 Enter 键快速进入"
                />

                {/* 自定义模式前置未就绪提醒 + 一键跳回 / 同屏补填 */}
                {!credentialsReady && (
                  <div className="simple-guide-box" role="status">
                    <div className="simple-guide-text">
                      <span className="simple-guide-icon">⚠️</span>
                      <div>
                        <strong className="simple-guide-title">凭据尚未通过校验</strong>
                        <div>请补齐必填用户名与密码规则后，提交按钮将自动解锁。</div>
                      </div>
                    </div>
                    <div className="simple-guide-action">
                      <Button size="sm" kind="default" onClick={() => setStep('credentials')}>
                        ← 前往第 2 步填写凭据
                      </Button>
                    </div>
                  </div>
                )}

                {/* 认证摘要卡 */}
                <div
                  style={{
                    padding: '14px',
                    borderRadius: 10,
                    border: '1px solid var(--line)',
                    background: 'var(--bg2)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 10,
                    fontSize: 13,
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                    <span className="muted">认证方式</span>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                      <strong>{tab === 'login' ? '账号登录' : '注册新租户'}</strong>
                      <Button size="sm" kind="ghost" onClick={() => setStep('mode')}>
                        更改
                      </Button>
                    </div>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                    <span className="muted">目标用户名</span>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                      <strong>{trimmedUser || '（未填写）'}</strong>
                      <Button size="sm" kind="ghost" onClick={() => setStep('credentials')}>
                        修改凭据
                      </Button>
                    </div>
                  </div>
                  <div style={{ paddingTop: 8, borderTop: '1px dashed var(--line)' }}>
                    {renderValidationPills()}
                  </div>
                </div>

                {/* 自定义模式下，若在确认步仍有字段待完善，允许直接同屏填写无需来回跳 */}
                {flowMode === 'custom' && !credentialsReady && (
                  <div
                    style={{
                      padding: '12px 14px',
                      borderRadius: 10,
                      border: '1px dashed var(--line)',
                      background: 'var(--bg)',
                    }}
                  >
                    <div className="muted" style={{ fontSize: 12, marginBottom: 10 }}>
                      🎛️ 自定义模式 · 可在此直接补填凭据：
                    </div>
                    {renderCredentialInputs(false)}
                  </div>
                )}

                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={busy || !credentialsReady}
                  style={{
                    width: '100%',
                    padding: '12px 0',
                    fontSize: 15,
                    fontWeight: 600,
                    borderRadius: 8,
                    justifyContent: 'center',
                    background: 'linear-gradient(135deg, #3b82f6 0%, #6366f1 100%)',
                    border: 'none',
                    opacity: busy || !credentialsReady ? 0.55 : 1,
                    cursor: busy || !credentialsReady ? 'not-allowed' : 'pointer',
                  }}
                >
                  {busy ? '正在提交...' : tab === 'login' ? '立即登录' : '立即注册'}
                </button>
              </div>
            )}

            <StepWizardFooter
              flowKey={FLOW_KEY}
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint={pendingHint}
              readyHint={readyHint}
              finishAction={
                <Button
                  type="submit"
                  size="sm"
                  kind="primary"
                  busy={busy}
                  disabled={busy || !credentialsReady}
                  title={!credentialsReady ? '请先完成用户名与密码校验' : undefined}
                >
                  {busy ? '正在提交...' : tab === 'login' ? '立即登录 →' : '立即注册 →'}
                </Button>
              }
            />
          </form>
        </div>

        {/* Hints */}
        <div style={{
          marginTop: 18,
          paddingTop: 14,
          borderTop: '1px dashed var(--border-color, rgba(255,255,255,0.1))',
          fontSize: 12,
          color: 'var(--text-muted, #888)',
          textAlign: 'center',
          lineHeight: 1.6,
        }}>
          注册即可享受独立的抖音矩阵账号管理与数据空间
        </div>

        {/* Always-accessible compact links when not on step 1 */}
        {step !== 'mode' && (
          <div style={{ marginTop: 10, display: 'flex', justifyContent: 'center', gap: 16, flexWrap: 'wrap', fontSize: 12 }}>
            <a
              href="/dashboard"
              style={{ color: 'var(--accent, #6366f1)', textDecoration: 'none', fontWeight: 500 }}
            >
              免登录以游客身份体验 →
            </a>
            <button
              type="button"
              onClick={handleClearCache}
              style={{
                background: 'transparent',
                border: 'none',
                color: 'var(--text-muted, #888)',
                fontSize: 12,
                cursor: 'pointer',
                textDecoration: 'underline',
                padding: 0,
              }}
            >
              🧹 清理本地残留会话与缓存
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
