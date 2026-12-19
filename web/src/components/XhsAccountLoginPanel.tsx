// 小红书协议扫码登录 & 协议引擎体检面板（统一归口至「个人中心 → 托管账号 → 小红书」子 Tab）。
//
// 能力：
//   - 纯本机 XYS_ + mnsv2 + X25519 协议扫码登录，确认后自动加密入库当前租户的小红书账号池；
//   - 协议引擎健康体检（sign_ver / web_build / mnsv2 / x-s-common 与 Cookie a1 同源校验）；
//   - 针对选定小红书账号实时核验 user/me 登录态与 permit 上传通道。

import { useEffect, useMemo, useRef, useState } from 'react'
import QRCode from 'qrcode'
import { ApiError, api } from '../api'
import { t, useLang } from '../i18n'
import { toast } from './Toast'
import type { AccountRow } from './AccountCard'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from './StepWizard'
import {
  Badge,
  Button,
  Card,
  ErrorBox,
  Field,
  Input,
  Mono,
  Select,
  Stack,
} from './ui'

type XhsStep = 'diagnose' | 'qrcode' | 'save' | 'verify'
const FLOW_KEY = 'login.xhs_protocol'

interface QrState {
  qrId: string
  code: string
  pubKey: string
  dataUrl: string
  codeStatus: number | null
  confirmed: boolean
  expired: boolean
  userId: string
  detail: string
}

interface ProtoDiagnosticsResult {
  ok: boolean
  mnsv2_ready?: boolean
  has_xs_common?: boolean
  xs_common_age_s?: number | null
  xs_common_check?: { ok?: boolean; reason?: string }
  sign_params?: {
    sign_ver?: string
    platform?: string
    app_id?: string
    web_build?: string
    source?: string
  }
  cookie_count?: number
  has_web_session?: boolean
  fallback_engine_present?: boolean
  account_label?: string
  error?: string
}

interface ProtoStatusResult {
  ok: boolean
  logged_in: boolean
  guest?: boolean
  user_id?: string
  nickname?: string
  red_id?: string
  desc?: string
  avatar_url?: string
  reason?: string
  error?: string
}

interface CapabilityResult {
  ok: boolean
  can_publish: boolean
  detail: string
}

function toApiErr(err: unknown, fallback: string): ApiError {
  if (err instanceof ApiError) return err
  const msg = err instanceof Error ? err.message : fallback
  return new ApiError(0, msg, [msg], 'server')
}

export default function XhsAccountLoginPanel(props: {
  xhsAccounts: AccountRow[]
  onImported: () => void
  onOpenCookieImport?: () => void
  defaultShowQr?: boolean
}) {
  const lang = useLang()
  const { xhsAccounts, onImported, onOpenCookieImport, defaultShowQr = true } = props

  const [selectedAid, setSelectedAid] = useState<string>(xhsAccounts[0]?.account_id || '')
  const [step, setStep] = useState<XhsStep>(defaultShowQr ? 'diagnose' : 'verify')
  const [flowMode] = useStepFlowMode(FLOW_KEY)
  const [savedSuccess, setSavedSuccess] = useState(false)
  const [qrLabel, setQrLabel] = useState('')
  const [qrState, setQrState] = useState<QrState | null>(null)
  const [qrCreateBusy, setQrCreateBusy] = useState(false)
  const [qrSaveBusy, setQrSaveBusy] = useState(false)
  const [qrResetBusy, setQrResetBusy] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)

  const [diagBusy, setDiagBusy] = useState(false)
  const [diagRes, setDiagRes] = useState<ProtoDiagnosticsResult | null>(null)
  const [protoStatusBusy, setProtoStatusBusy] = useState(false)
  const [protoStatusRes, setProtoStatusRes] = useState<ProtoStatusResult | null>(null)
  const [capBusy, setCapBusy] = useState(false)
  const [capRes, setCapRes] = useState<CapabilityResult | null>(null)
  const autoAdvSaveQrIdRef = useRef('')

  useEffect(() => {
    if (!selectedAid && xhsAccounts[0]?.account_id) {
      setSelectedAid(xhsAccounts[0].account_id)
    } else if (selectedAid && xhsAccounts.length > 0 && !xhsAccounts.some((a) => a.account_id === selectedAid)) {
      setSelectedAid(xhsAccounts[0].account_id)
    }
  }, [xhsAccounts, selectedAid])

  // 自动每 2 秒轮询协议二维码状态
  useEffect(() => {
    if (!qrState || qrState.confirmed || qrState.expired) return
    let cancelled = false
    const timer = window.setInterval(() => {
      api
        .post<{
          ok?: boolean
          confirmed?: boolean
          code_status?: number | null
          user_id?: string
          expired?: boolean
          detail?: string
          error?: string
        }>(
          '/api/platforms/xiaohongshu/protocol/poll',
          { qr_id: qrState.qrId, code: qrState.code, pub_key: qrState.pubKey },
          undefined,
          25000,
        )
        .then((r) => {
          if (cancelled) return
          setQrState((prev) =>
            prev
              ? {
                  ...prev,
                  codeStatus: r.code_status ?? prev.codeStatus,
                  confirmed: Boolean(r.confirmed),
                  expired: Boolean(r.expired),
                  userId: r.user_id || prev.userId,
                  detail: r.detail || r.error || prev.detail,
                }
              : null,
          )
        })
        .catch(() => {})
    }, 2000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [qrState?.qrId, qrState?.confirmed, qrState?.expired])

  // 手机端确认扫码后自动推进至第 3 步「加密入库到账号池」（每个 qrId 只推进一次，不干扰手动回切）
  useEffect(() => {
    if (qrState?.confirmed && qrState.qrId && autoAdvSaveQrIdRef.current !== qrState.qrId) {
      autoAdvSaveQrIdRef.current = qrState.qrId
      setStep('save')
    }
  }, [qrState?.confirmed, qrState?.qrId])

  const handleCreateQr = async () => {
    setQrCreateBusy(true)
    setErr(null)
    try {
      const r = await api.post<{
        ok?: boolean
        qr_id?: string
        code?: string
        url?: string
        pub_key?: string
        error?: string
      }>('/api/platforms/xiaohongshu/protocol/qrcode', {}, undefined, 60000)
      if (!r.ok || !r.qr_id || !r.url) {
        throw new Error(r.error || t('acctOps.xhs.qrGenFail'))
      }
      const dataUrl = await QRCode.toDataURL(r.url, { width: 220, margin: 1 })
      autoAdvSaveQrIdRef.current = ''
      setQrState({
        qrId: r.qr_id,
        code: r.code || '',
        pubKey: r.pub_key || '',
        dataUrl,
        codeStatus: 0,
        confirmed: false,
        expired: false,
        userId: '',
        detail: t('acctOps.xhs.qrScanDetail'),
      })
      toast.success(t('acctOps.xhs.qrGenOk'))
    } catch (e) {
      setErr(toApiErr(e, t('acctOps.xhs.qrReqFail')))
    } finally {
      setQrCreateBusy(false)
    }
  }

  const handleSaveQrAccount = async () => {
    setQrSaveBusy(true)
    setErr(null)
    try {
      const r = await api.post<{
        ok?: boolean
        msg?: string
        error?: string
      }>(
        '/api/platforms/xiaohongshu/protocol/save',
        { label: qrLabel.trim() },
        undefined,
        45000,
      )
      if (!r.ok) throw new Error(r.error || t('acctOps.xhs.saveFail'))
      setSavedSuccess(true)
      toast.success(r.msg || t('acctOps.xhs.saveOk'), { title: t('acctOps.xhs.bindOkTitle') })
      setQrState(null)
      setQrLabel('')
      setStep('verify')
      onImported()
    } catch (e) {
      setErr(toApiErr(e, t('acctOps.xhs.saveAccountErr')))
    } finally {
      setQrSaveBusy(false)
    }
  }

  const handleResetQr = async () => {
    setQrResetBusy(true)
    setErr(null)
    try {
      const r = await api.post<{ ok?: boolean; msg?: string }>(
        '/api/platforms/xiaohongshu/protocol/reset',
        {},
        undefined,
        30000,
      )
      autoAdvSaveQrIdRef.current = ''
      setQrState(null)
      toast.success(r.msg || t('acctOps.xhs.resetOk'))
    } catch (e) {
      setErr(toApiErr(e, t('acctOps.xhs.resetFail')))
    } finally {
      setQrResetBusy(false)
    }
  }

  const handleCheckDiagnostics = async () => {
    setDiagBusy(true)
    setErr(null)
    try {
      const r = await api.get<ProtoDiagnosticsResult>(
        '/api/platforms/xiaohongshu/protocol/diagnostics',
        { account_id: selectedAid || '', probe: 'true' },
        60000,
      )
      setDiagRes(r)
      if (r.ok) toast.success(t('acctOps.xhs.diagOk'))
      else toast.warn(r.error || t('acctOps.xhs.diagWarn'))
    } catch (e) {
      setErr(toApiErr(e, t('acctOps.xhs.diagFail')))
    } finally {
      setDiagBusy(false)
    }
  }

  const handleCheckProtoStatus = async () => {
    if (!selectedAid) {
      toast.warn(t('acctOps.xhs.selectAcctWarn'))
      return
    }
    setProtoStatusBusy(true)
    setErr(null)
    try {
      const r = await api.post<ProtoStatusResult>(
        '/api/platforms/xiaohongshu/protocol/status',
        { account_id: selectedAid },
        undefined,
        45000,
      )
      setProtoStatusRes(r)
      if (r.ok && r.logged_in) {
        toast.success(t('acctOps.xhs.protoLoginValid', { name: r.nickname || r.user_id || t('acctOps.xhs.confirmedFallback') }))
        onImported()
      } else {
        toast.warn(r.error || r.reason || t('acctOps.xhs.guestState'))
      }
    } catch (e) {
      setErr(toApiErr(e, t('acctOps.xhs.statusCheckFail')))
    } finally {
      setProtoStatusBusy(false)
    }
  }

  const handleProbeCapability = async () => {
    if (!selectedAid) {
      toast.warn(t('acctOps.xhs.selectAcctWarn'))
      return
    }
    setCapBusy(true)
    setErr(null)
    try {
      const r = await api.get<CapabilityResult>(
        '/api/platforms/xiaohongshu/publish/capability',
        { account_id: selectedAid },
        45000,
      )
      setCapRes(r)
      if (r.ok && r.can_publish) toast.success(r.detail, { title: t('acctOps.xhs.pubOkTitle') })
      else toast.warn(r.detail, { title: t('acctOps.xhs.pubWarnTitle') })
    } catch (e) {
      setErr(toApiErr(e, t('acctOps.xhs.pubProbeFail')))
    } finally {
      setCapBusy(false)
    }
  }

  const diagDone = Boolean(diagRes?.ok && diagRes?.mnsv2_ready)
  const qrConfirmed = Boolean(qrState?.confirmed)
  const saveDone = savedSuccess || xhsAccounts.length > 0
  const verifyUnlocked = xhsAccounts.length > 0 || savedSuccess
  const verifyDone = Boolean(protoStatusRes?.logged_in && capRes?.can_publish)

  const wizardSteps = useMemo<WizardStepDef<XhsStep>[]>(
    () => [
      {
        id: 'diagnose',
        title: t('acctOps.xhs.step1Title'),
        desc: t('acctOps.xhs.step1Desc'),
        optional: true,
        done: diagDone,
        badge: diagDone ? t('acctOps.xhs.badgeHealthy') : diagRes ? t('acctOps.xhs.badgeCheck') : t('acctOps.xhs.badgeOptional'),
      },
      {
        id: 'qrcode',
        title: t('acctOps.xhs.step2Title'),
        desc: t('acctOps.xhs.step2Desc'),
        done: qrConfirmed,
        badge: qrConfirmed
          ? t('acctOps.xhs.badgeConfirmed')
          : qrState?.expired
            ? t('acctOps.xhs.badgeExpired')
            : qrState?.codeStatus === 1
              ? t('acctOps.xhs.badgeConfirming')
              : qrState
                ? t('acctOps.xhs.badgeWaiting')
                : t('acctOps.xhs.badgeNoQr'),
      },
      {
        id: 'save',
        title: t('acctOps.xhs.step3Title'),
        desc: t('acctOps.xhs.step3Desc'),
        done: saveDone,
        unlocked: qrConfirmed,
        lockReason: t('acctOps.xhs.step3Lock'),
        badge: savedSuccess ? t('acctOps.xhs.badgeSaved') : qrConfirmed ? t('acctOps.xhs.badgeReadySave') : xhsAccounts.length > 0 ? t('acctOps.xhs.badgeHasAccts', { n: xhsAccounts.length }) : t('acctOps.xhs.badgeWaitScan'),
      },
      {
        id: 'verify',
        title: t('acctOps.xhs.step4Title'),
        desc: t('acctOps.xhs.step4Desc'),
        done: verifyDone,
        unlocked: verifyUnlocked,
        lockReason: t('acctOps.xhs.step4Lock'),
        badge: verifyDone
          ? t('acctOps.xhs.badgeAllClear')
          : protoStatusRes?.logged_in
            ? t('acctOps.xhs.badgeLoggedIn')
            : xhsAccounts.length > 0
              ? t('acctOps.xhs.badgeAcctCount', { n: xhsAccounts.length })
              : t('acctOps.xhs.badgeUnbound'),
      },
    ],
    [diagDone, diagRes, qrConfirmed, qrState, saveDone, savedSuccess, xhsAccounts.length, verifyDone, verifyUnlocked, protoStatusRes?.logged_in, lang],
  )

  const renderDiagnosticsBadges = () =>
    diagRes ? (
      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', fontSize: 12 }}>
        <Badge tone={diagRes.ok ? 'ok' : 'warn'}>
          {diagRes.ok ? t('acctOps.xhs.svcHealthy') : t('acctOps.xhs.svcInitNeeded')}
        </Badge>
        <Badge tone={diagRes.mnsv2_ready ? 'ok' : 'warn'}>
          {t('acctOps.xhs.signComp', { status: diagRes.mnsv2_ready ? t('acctOps.xhs.ready') : t('acctOps.xhs.notReady') })}
        </Badge>
        <Badge tone={diagRes.xs_common_check?.ok ? 'ok' : 'warn'}>
          {t('acctOps.xhs.sessionConsist', { status: diagRes.xs_common_check?.ok ? t('acctOps.xhs.normal') : diagRes.xs_common_check?.reason || t('acctOps.xhs.pendingSync') })}
        </Badge>
        <span className="muted">
          {t('acctOps.xhs.credSummary', { n: diagRes.cookie_count ?? 0, status: diagRes.has_web_session ? t('acctOps.xhs.badgeLoggedIn') : t('acctOps.xhs.statusGuest') })}
        </span>
      </div>
    ) : null

  const pendingHint =
    step === 'diagnose'
      ? t('acctOps.xhs.guideStep1')
      : step === 'qrcode'
        ? (qrState ? t('acctOps.xhs.qrScanDetail') : t('acctOps.xhs.guideStep2Idle'))
        : step === 'save'
          ? (qrConfirmed ? t('acctOps.xhs.guideStep3Ready') : t('acctOps.xhs.guideStep3Wait'))
          : t('acctOps.xhs.guideStep4')

  const readyHint =
    step === 'diagnose'
      ? t('acctOps.xhs.readyStep1')
      : step === 'qrcode'
        ? t('acctOps.xhs.readyStep2')
        : step === 'save'
          ? t('acctOps.xhs.readyStep3')
          : t('acctOps.xhs.readyStep4')

  return (
    <Stack gap={12}>
      {err && <ErrorBox error={err} onClose={() => setErr(null)} />}

      <div className="wiz-shell">
        <StepWizardBar
          flowKey={FLOW_KEY}
          title={t('acctOps.xhs.wizardTitle')}
          compact
          steps={wizardSteps}
          activeId={step}
          onChange={setStep}
          extra={
            onOpenCookieImport ? (
              <Button size="sm" kind="ghost" onClick={onOpenCookieImport}>
                {t('acctOps.xhs.useCookieBtn')}
              </Button>
            ) : undefined
          }
        />

        {/* ==================== Step 1: 登录环境体检与备注（可选） ==================== */}
        {step === 'diagnose' && (
          <div className="wiz-panel-stage">
            <StepStageBanner
              stepNumber={1}
              title={t('acctOps.xhs.step1BannerTitle')}
              subtitle={t('acctOps.xhs.step1BannerSub')}
              actions={
                <Button size="sm" kind="primary" busy={diagBusy} onClick={() => void handleCheckDiagnostics()}>
                  {t('acctOps.xhs.runDiagBtn')}
                </Button>
              }
            />

            <Card
              title={t('acctOps.xhs.diagCardTitle')}
              subtitle={t('acctOps.xhs.diagCardSub')}
            >
              <Stack gap={12}>
                {diagRes ? (
                  renderDiagnosticsBadges()
                ) : (
                  <div className="muted" style={{ fontSize: 12.5 }}>
                    {t('acctOps.xhs.diagIdleHint')}
                  </div>
                )}

                <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                  <div style={{ flex: '1 1 240px', maxWidth: 360 }}>
                    <Field label={t('acctOps.xhs.labelField')}>
                      <Input
                        value={qrLabel}
                        onChange={setQrLabel}
                        placeholder={t('acctOps.xhs.labelPh')}
                        disabled={qrSaveBusy}
                      />
                    </Field>
                  </div>
                  {onOpenCookieImport && (
                    <Button size="sm" kind="ghost" onClick={onOpenCookieImport}>
                      {t('acctOps.xhs.manualCookieBtn')}
                    </Button>
                  )}
                  {xhsAccounts.length > 0 && (
                    <Button size="sm" kind="ghost" onClick={() => setStep('verify')}>
                      {t('acctOps.xhs.verifyExistingBtn', { n: xhsAccounts.length })}
                    </Button>
                  )}
                </div>
              </Stack>
            </Card>
          </div>
        )}

        {/* ==================== Step 2: 生成并扫描登录二维码 ==================== */}
        {step === 'qrcode' && (
          <div className="wiz-panel-stage">
            <StepStageBanner
              stepNumber={2}
              title={t('acctOps.xhs.step2Title')}
              subtitle={t('acctOps.xhs.step2BannerSub')}
              actions={
                <div className="hstack" style={{ gap: 6 }}>
                  <Button size="sm" kind="primary" busy={qrCreateBusy} onClick={() => void handleCreateQr()}>
                    {qrState ? t('acctOps.xhs.refreshQrBtn') : t('acctOps.xhs.getQrBtn')}
                  </Button>
                  <Button size="sm" kind="ghost" busy={qrResetBusy} onClick={() => void handleResetQr()}>
                    {t('acctOps.xhs.resetQrBtn')}
                  </Button>
                </div>
              }
            />

            <Card
              title={t('acctOps.xhs.qrCardTitle')}
              subtitle={t('acctOps.xhs.qrCardSub')}
            >
              <Stack gap={12}>
                <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                  <Badge tone="neutral">
                    {t('acctOps.xhs.labelPrefix', { label: qrLabel.trim() ? qrLabel.trim() : t('acctOps.xhs.autoNickname') })}
                  </Badge>
                  <Button size="sm" kind="ghost" onClick={() => setStep('diagnose')}>
                    {t('acctOps.xhs.editLabelBtn')}
                  </Button>
                  {onOpenCookieImport && (
                    <Button size="sm" kind="ghost" onClick={onOpenCookieImport}>
                      {t('acctOps.xhs.manualCookieBtn')}
                    </Button>
                  )}
                </div>

                {qrState ? (
                  <div
                    style={{
                      padding: 16,
                      borderRadius: 12,
                      border: '1px solid var(--line)',
                      background: 'var(--bg2)',
                      display: 'flex',
                      flexDirection: 'column',
                      alignItems: 'center',
                      gap: 10,
                    }}
                  >
                    <img
                      src={qrState.dataUrl}
                      alt={t('acctOps.xhs.qrImgAlt')}
                      style={{
                        width: 210,
                        height: 210,
                        borderRadius: 10,
                        background: '#fff',
                        padding: 6,
                        opacity: qrState.expired ? 0.35 : 1,
                      }}
                    />
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <Badge
                        tone={
                          qrState.confirmed
                            ? 'ok'
                            : qrState.expired
                              ? 'bad'
                              : qrState.codeStatus === 1
                                ? 'info'
                                : 'warn'
                        }
                      >
                        {qrState.confirmed
                          ? t('acctOps.xhs.phoneConfirmed')
                          : qrState.expired
                            ? t('acctOps.xhs.qrExpired')
                            : qrState.codeStatus === 1
                              ? t('acctOps.xhs.scannedConfirm')
                              : t('acctOps.xhs.waitXhsScan')}
                      </Badge>
                      {qrState.userId && <Mono>{qrState.userId}</Mono>}
                    </div>
                    <div className="muted" style={{ fontSize: 12.5 }}>{qrState.detail}</div>
                    {qrState.confirmed && (
                      <Button size="sm" kind="primary" onClick={() => setStep('save')}>
                        {t('acctOps.xhs.goStep3Btn')}
                      </Button>
                    )}
                  </div>
                ) : (
                  <div className="simple-guide-box">
                    <div className="simple-guide-text">
                      <span className="simple-guide-icon">📱</span>
                      <div>
                        <strong className="simple-guide-title">{t('acctOps.xhs.readyGenTitle')}</strong>
                        <div>{t('acctOps.xhs.readyGenDesc')}</div>
                      </div>
                    </div>
                    <div className="simple-guide-action">
                      <Button size="sm" kind="primary" busy={qrCreateBusy} onClick={() => void handleCreateQr()}>
                        {t('acctOps.xhs.genNowBtn')}
                      </Button>
                    </div>
                  </div>
                )}
              </Stack>
            </Card>
          </div>
        )}

        {/* ==================== Step 3: 加密入库到账号池 ==================== */}
        {step === 'save' && (
          <div className="wiz-panel-stage">
            <StepStageBanner
              stepNumber={3}
              title={t('acctOps.xhs.step3Title')}
              subtitle={t('acctOps.xhs.step3BannerSub')}
            />

            <Card
              title={t('acctOps.xhs.saveCardTitle')}
              subtitle={t('acctOps.xhs.saveCardSub')}
            >
              <Stack gap={12}>
                {!qrConfirmed && (
                  <div className="simple-guide-box" role="status">
                    <div className="simple-guide-text">
                      <span className="simple-guide-icon">{savedSuccess ? '✅' : '⚠️'}</span>
                      <div>
                        <strong className="simple-guide-title">
                          {savedSuccess
                            ? t('acctOps.xhs.alreadySavedTitle')
                            : flowMode === 'custom'
                              ? t('acctOps.xhs.customNoConfirm')
                              : t('acctOps.xhs.noConfirmTitle')}
                        </strong>
                        <div>
                          {savedSuccess
                            ? t('acctOps.xhs.alreadySavedDesc')
                            : t('acctOps.xhs.noConfirmDesc')}
                        </div>
                      </div>
                    </div>
                    <div className="simple-guide-action">
                      <Button size="sm" kind="default" onClick={() => setStep('qrcode')}>
                        {t('acctOps.xhs.backStep2Btn')}
                      </Button>
                      {verifyUnlocked && (
                        <Button size="sm" kind="primary" onClick={() => setStep('verify')}>
                          {t('acctOps.xhs.goStep4Btn')}
                        </Button>
                      )}
                    </div>
                  </div>
                )}

                {qrConfirmed && (
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone="ok">{t('acctOps.xhs.phoneConfirmedOk')}</Badge>
                    {qrState?.userId && <Mono>{qrState.userId}</Mono>}
                    <span className="muted" style={{ fontSize: 12.5 }}>
                      {t('acctOps.xhs.tweakLabelHint')}
                    </span>
                  </div>
                )}

                <div style={{ maxWidth: 380 }}>
                  <Field label={t('acctOps.xhs.labelField')}>
                    <Input
                      value={qrLabel}
                      onChange={setQrLabel}
                      placeholder={t('acctOps.xhs.labelPh')}
                      disabled={qrSaveBusy}
                    />
                  </Field>
                </div>

                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind="primary"
                    busy={qrSaveBusy}
                    disabled={!qrConfirmed || qrSaveBusy}
                    title={!qrConfirmed ? t('acctOps.xhs.needStep2Title') : undefined}
                    onClick={() => void handleSaveQrAccount()}
                  >
                    {t('acctOps.xhs.saveToPoolBtn')}
                  </Button>
                  <Button size="sm" kind="ghost" busy={qrResetBusy} onClick={() => void handleResetQr()}>
                    {t('acctOps.xhs.resetQrBtn')}
                  </Button>
                </div>
              </Stack>
            </Card>
          </div>
        )}

        {/* ==================== Step 4: 核验登录态与发布通道 ==================== */}
        {step === 'verify' && (
          <div className="wiz-panel-stage">
            <StepStageBanner
              stepNumber={4}
              title={t('acctOps.xhs.step4Title')}
              subtitle={t('acctOps.xhs.step4BannerSub')}
            />

            <Card
              title={t('acctOps.xhs.verifyCardTitle')}
              subtitle={t('acctOps.xhs.verifyCardSub')}
              actions={
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  {xhsAccounts.length > 0 && (
                    <div style={{ minWidth: 165 }}>
                      <Select
                        value={selectedAid}
                        onChange={setSelectedAid}
                        options={xhsAccounts.map((a) => ({
                          value: a.account_id,
                          label: a.label || a.account_id,
                        }))}
                      />
                    </div>
                  )}
                  <Button size="sm" kind="ghost" busy={diagBusy} onClick={() => void handleCheckDiagnostics()}>
                    {t('acctOps.xhs.diagBtnShort')}
                  </Button>
                  <Button
                    size="sm"
                    kind="primary"
                    busy={protoStatusBusy}
                    disabled={!selectedAid}
                    onClick={() => void handleCheckProtoStatus()}
                  >
                    {t('acctOps.xhs.verifyLoginBtn')}
                  </Button>
                  <Button
                    size="sm"
                    kind="default"
                    busy={capBusy}
                    disabled={!selectedAid}
                    onClick={() => void handleProbeCapability()}
                  >
                    {t('acctOps.xhs.probePubBtn')}
                  </Button>
                </div>
              }
            >
              <Stack gap={10}>
                {xhsAccounts.length === 0 && (
                  <div className="simple-guide-box" role="status">
                    <div className="simple-guide-text">
                      <span className="simple-guide-icon">⚠️</span>
                      <div>
                        <strong className="simple-guide-title">
                          {flowMode === 'custom' ? t('acctOps.xhs.customNoAccts') : t('acctOps.xhs.noAcctsTitle')}
                        </strong>
                        <div>{t('acctOps.xhs.noAcctsDesc')}</div>
                      </div>
                    </div>
                    <div className="simple-guide-action">
                      <Button size="sm" kind="primary" onClick={() => setStep('qrcode')}>
                        {t('acctOps.xhs.backStep2Login')}
                      </Button>
                      {onOpenCookieImport && (
                        <Button size="sm" kind="ghost" onClick={onOpenCookieImport}>
                          {t('acctOps.xhs.importCookieShort')}
                        </Button>
                      )}
                    </div>
                  </div>
                )}

                {xhsAccounts.length > 0 && !diagRes && !protoStatusRes && !capRes && (
                  <div className="muted" style={{ fontSize: 12.5 }}>
                    {t('acctOps.xhs.verifyIdleHint')}
                  </div>
                )}

                {renderDiagnosticsBadges()}

                {protoStatusRes && (
                  <Stack gap={4}>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 12.5 }}>
                      <Badge tone={protoStatusRes.logged_in ? 'ok' : 'warn'}>
                        {protoStatusRes.logged_in ? t('acctOps.xhs.acctLoggedIn') : t('acctOps.xhs.acctGuest')}
                      </Badge>
                      {protoStatusRes.nickname && <strong>{protoStatusRes.nickname}</strong>}
                      {protoStatusRes.red_id && (
                        <span className="muted">{t('acctOps.xhs.redIdLabel')} <Mono>{protoStatusRes.red_id}</Mono></span>
                      )}
                      {protoStatusRes.user_id && <Mono>{protoStatusRes.user_id}</Mono>}
                      {(protoStatusRes.error || protoStatusRes.reason) && (
                        <span className="muted">{protoStatusRes.error || protoStatusRes.reason}</span>
                      )}
                    </div>
                    {protoStatusRes.desc && (
                      <div className="muted" style={{ fontSize: 12 }}>
                        {t('acctOps.xhs.bioPrefix', { desc: protoStatusRes.desc })}
                      </div>
                    )}
                  </Stack>
                )}

                {capRes && (
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 12.5 }}>
                    <Badge tone={capRes.ok && capRes.can_publish ? 'ok' : capRes.ok ? 'warn' : 'bad'}>
                      {capRes.ok && capRes.can_publish ? t('acctOps.xhs.pubOkBadge') : t('acctOps.xhs.pubBadBadge')}
                    </Badge>
                    <span className="muted">{capRes.detail}</span>
                  </div>
                )}
              </Stack>
            </Card>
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
            <div className="hstack" style={{ gap: 6 }}>
              <Button
                size="sm"
                kind="default"
                busy={protoStatusBusy}
                disabled={!selectedAid}
                onClick={() => void handleCheckProtoStatus()}
              >
                {t('acctOps.xhs.verifyLoginBtn')}
              </Button>
              <Button
                size="sm"
                kind="primary"
                busy={capBusy}
                disabled={!selectedAid}
                onClick={() => void handleProbeCapability()}
              >
                {t('acctOps.xhs.probePubBtn')}
              </Button>
            </div>
          }
        />
      </div>
    </Stack>
  )
}
