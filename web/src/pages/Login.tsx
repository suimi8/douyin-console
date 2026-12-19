import React, { useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useAuth } from '../AuthContext'
import ThemeSwitch from '../components/ThemeSwitch'
import LangSwitch from '../components/LangSwitch'
import { ApiError, clearAllAuthTokens, getConsoleToken } from '../api'
import { toast } from '../components/Toast'
import { Badge, Button } from '../components/ui'
import { t, useLang } from '../i18n'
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
  const [lang] = useLang()
  const { login, register } = useAuth()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const redirectTarget = useMemo(() => {
    const raw = (searchParams.get('redirect') || '').trim()
    return /^\/(?![/\\])/.test(raw) ? raw : '/dashboard'
  }, [searchParams])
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
        title: t('login.step.mode.title'),
        desc: tab === 'login' ? t('login.step.mode.desc_login') : t('login.step.mode.desc_register'),
        done: true,
        badge: tab === 'login' ? t('login.step.mode.badge_login') : t('login.step.mode.badge_register'),
      },
      {
        id: 'credentials',
        title: t('login.step.cred.title'),
        desc: tab === 'register' ? t('login.step.cred.desc_register') : t('login.step.cred.desc_login'),
        done: credentialsReady,
        badge: credentialsReady ? t('login.step.cred.badge_ok') : t('login.step.cred.badge_pending'),
      },
      {
        id: 'confirm',
        title: t('login.step.confirm.title'),
        desc: tab === 'login' ? t('login.step.confirm.desc_login') : t('login.step.confirm.desc_register'),
        done: false,
        unlocked: credentialsReady,
        lockReason: t('login.step.confirm.lock_reason'),
        badge: busy ? t('login.step.confirm.badge_busy') : credentialsReady ? t('login.step.confirm.badge_ready') : t('login.step.confirm.badge_waiting'),
      },
    ],
    [tab, credentialsReady, busy, lang],
  )

  const handleClearCache = () => {
    clearAllAuthTokens()
    setHasLocalToken(false)
    setError(null)
    toast.success(t('login.toast.cache_cleared'), { title: t('login.toast.cache_cleared_title') })
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)

    const u = username.trim()
    const p = password.trim()
    if (!u) {
      setError(t('login.err.empty_user'))
      return
    }
    if (!p) {
      setError(t('login.err.empty_pass'))
      return
    }
    if (tab === 'register') {
      if (u.length < 3) {
        setError(t('login.err.short_user'))
        return
      }
      if (p.length < 6) {
        setError(t('login.err.short_pass'))
        return
      }
      if (p !== confirmPassword.trim()) {
        setError(t('login.err.pass_mismatch'))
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
      navigate(redirectTarget, { replace: true })
    } catch (err) {
      if (err instanceof ApiError) {
        setError(err.message || t('login.err.op_failed'))
      } else if (err instanceof Error) {
        setError(err.message)
      } else {
        setError(t('login.err.net_error'))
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
        {t('login.tab.login')}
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
        {t('login.tab.register')}
      </button>
    </div>
  )

  const renderValidationPills = () => (
    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
      <Badge tone={userOk ? 'ok' : 'warn'}>
        {tab === 'register'
          ? (userOk ? t('login.pill.user_reg_ok') : t('login.pill.user_reg_todo'))
          : (userOk ? t('login.pill.user_login_ok') : t('login.pill.user_login_todo'))}
      </Badge>
      <Badge tone={passOk ? 'ok' : 'warn'}>
        {tab === 'register'
          ? (passOk ? t('login.pill.pass_reg_ok') : t('login.pill.pass_reg_todo'))
          : (passOk ? t('login.pill.pass_login_ok') : t('login.pill.pass_login_todo'))}
      </Badge>
      {tab === 'register' && (
        <Badge tone={confirmOk ? 'ok' : 'warn'}>
          {confirmOk ? t('login.pill.confirm_ok') : t('login.pill.confirm_todo')}
        </Badge>
      )}
    </div>
  )

  const renderCredentialInputs = (autoFocusUser: boolean) => (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div>
        <label style={{ display: 'block', fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
          {t('login.field.username')}
        </label>
        <input
          type="text"
          autoFocus={autoFocusUser}
          className="input"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          placeholder={tab === 'register' ? t('login.field.username_ph_reg') : t('login.field.username_ph_login')}
          style={{ width: '100%', boxSizing: 'border-box' }}
          disabled={busy}
        />
      </div>

      <div>
        <label style={{ display: 'block', fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
          {t('login.field.password')}
        </label>
        <input
          type="password"
          className="input"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder={t('login.field.password_ph')}
          style={{ width: '100%', boxSizing: 'border-box' }}
          disabled={busy}
        />
      </div>

      {tab === 'register' && (
        <div>
          <label style={{ display: 'block', fontSize: 13, fontWeight: 500, marginBottom: 6 }}>
            {t('login.field.confirm_password')}
          </label>
          <input
            type="password"
            className="input"
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            placeholder={t('login.field.confirm_password_ph')}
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
      ? (tab === 'register' ? t('login.hint.pending_cred_reg') : t('login.hint.pending_cred_login'))
      : step === 'confirm'
        ? (credentialsReady ? t('login.hint.pending_confirm_ok') : t('login.hint.pending_confirm_todo'))
        : t('login.hint.pending_mode')

  const readyHint =
    step === 'mode'
      ? t('login.hint.ready_mode', { mode: tab === 'login' ? t('login.tab.login') : t('login.tab.register') })
      : step === 'credentials'
        ? t('login.hint.ready_cred')
        : t('login.hint.ready_confirm')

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
            {t('login.brand.mark')}
          </div>
          <h1 style={{ fontSize: 21, fontWeight: 700, margin: '0 0 6px', letterSpacing: '-0.02em' }}>
            {t('login.brand.title')}
          </h1>
          <p style={{ margin: 0, fontSize: 13, color: 'var(--text-muted, #888)' }}>
            {t('login.brand.subtitle')}
          </p>
        </div>

        <div className="wiz-shell">
          <StepWizardBar
            flowKey={FLOW_KEY}
            title={t('login.wizard.title')}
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
                  title={t('login.stage1.title')}
                  subtitle={t('login.stage1.subtitle')}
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
                        {hasLocalToken ? t('login.cache.has_token') : t('login.cache.clean')}
                      </Badge>
                      <span className="muted" style={{ fontSize: 12 }}>
                        {hasLocalToken ? t('login.cache.has_token_hint') : t('login.cache.clean_hint')}
                      </span>
                    </div>
                    <Button size="sm" kind="ghost" onClick={handleClearCache}>
                      {t('login.cache.clear_btn')}
                    </Button>
                  </div>

                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', paddingTop: 8, borderTop: '1px dashed var(--line)' }}>
                    <span className="muted" style={{ fontSize: 12 }}>
                      {t('login.guest.hint')}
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
                      {t('login.guest.link')}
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
                      <strong style={{ fontSize: 12.5 }}>{t('login.custom.inline_title')}</strong>
                      <span className="muted" style={{ fontSize: 11.5 }}>{t('login.custom.inline_hint')}</span>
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
                      {busy ? t('login.btn.submitting') : tab === 'login' ? t('login.btn.login_now') : t('login.btn.register_now')}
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
                  title={t('login.stage2.title')}
                  subtitle={tab === 'login' ? t('login.stage2.sub_login') : t('login.stage2.sub_reg')}
                  actions={
                    <Badge tone="info">{tab === 'login' ? t('login.tab.login') : t('login.tab.register')}</Badge>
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
                    {busy ? t('login.btn.submitting') : tab === 'login' ? t('login.btn.login_now') : t('login.btn.register_now')}
                  </button>
                )}
              </div>
            )}

            {/* Step 3: 确认进入工作台 */}
            {step === 'confirm' && (
              <div className="wiz-panel-stage">
                <StepStageBanner
                  stepNumber={3}
                  title={t('login.stage3.title')}
                  subtitle={t('login.stage3.subtitle')}
                />

                {/* 自定义模式前置未就绪提醒 + 一键跳回 / 同屏补填 */}
                {!credentialsReady && (
                  <div className="simple-guide-box" role="status">
                    <div className="simple-guide-text">
                      <span className="simple-guide-icon">⚠️</span>
                      <div>
                        <strong className="simple-guide-title">{t('login.stage3.warn_title')}</strong>
                        <div>{t('login.stage3.warn_desc')}</div>
                      </div>
                    </div>
                    <div className="simple-guide-action">
                      <Button size="sm" kind="default" onClick={() => setStep('credentials')}>
                        {t('login.stage3.back_to_cred')}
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
                    <span className="muted">{t('login.summary.mode')}</span>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                      <strong>{tab === 'login' ? t('login.tab.login') : t('login.tab.register')}</strong>
                      <Button size="sm" kind="ghost" onClick={() => setStep('mode')}>
                        {t('login.summary.change')}
                      </Button>
                    </div>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                    <span className="muted">{t('login.summary.target_user')}</span>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                      <strong>{trimmedUser || t('login.summary.unset')}</strong>
                      <Button size="sm" kind="ghost" onClick={() => setStep('credentials')}>
                        {t('login.summary.edit_cred')}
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
                      {t('login.custom.fill_here')}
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
                  {busy ? t('login.btn.submitting') : tab === 'login' ? t('login.btn.login_now') : t('login.btn.register_now')}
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
                  title={!credentialsReady ? t('login.footer.finish_tip') : undefined}
                >
                  {busy ? t('login.btn.submitting') : tab === 'login' ? t('login.btn.login_arrow') : t('login.btn.register_arrow')}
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
          {t('login.footer.register_perk')}
        </div>

        {/* Always-accessible compact links when not on step 1 */}
        {step !== 'mode' && (
          <div style={{ marginTop: 10, display: 'flex', justifyContent: 'center', gap: 16, flexWrap: 'wrap', fontSize: 12 }}>
            <a
              href="/dashboard"
              style={{ color: 'var(--accent, #6366f1)', textDecoration: 'none', fontWeight: 500 }}
            >
              {t('login.guest.link')}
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
              {t('login.footer.clear_full')}
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
