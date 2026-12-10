// 小红书协议扫码登录 & 协议引擎体检面板（统一归口至「个人中心 → 托管账号 → 小红书」子 Tab）。
//
// 能力：
//   - 纯本机 XYS_ + mnsv2 + X25519 协议扫码登录，确认后自动加密入库当前租户的小红书账号池；
//   - 协议引擎健康体检（sign_ver / web_build / mnsv2 / x-s-common 与 Cookie a1 同源校验）；
//   - 针对选定小红书账号实时核验 user/me 登录态与 permit 上传通道。

import { useEffect, useMemo, useRef, useState } from 'react'
import QRCode from 'qrcode'
import { ApiError, api } from '../api'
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
        throw new Error(r.error || '生成协议二维码失败')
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
        detail: '请使用手机小红书 APP 扫码并在手机端点击确认登录',
      })
      toast.success('已生成小红书协议登录二维码')
    } catch (e) {
      setErr(toApiErr(e, '申请小红书协议二维码失败'))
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
      if (!r.ok) throw new Error(r.error || '入库失败')
      setSavedSuccess(true)
      toast.success(r.msg || '已加密写入小红书托管账号列表', { title: '绑定成功' })
      setQrState(null)
      setQrLabel('')
      setStep('verify')
      onImported()
    } catch (e) {
      setErr(toApiErr(e, '写入小红书托管账号失败'))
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
      toast.success(r.msg || '已重置小红书扫码会话')
    } catch (e) {
      setErr(toApiErr(e, '重置扫码会话失败'))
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
      if (r.ok) toast.success(`协议引擎健康：sign_ver=${r.sign_params?.sign_ver || '?'} · mnsv2 就绪`)
      else toast.warn(r.error || '协议引擎未完全就绪')
    } catch (e) {
      setErr(toApiErr(e, '协议引擎体检失败'))
    } finally {
      setDiagBusy(false)
    }
  }

  const handleCheckProtoStatus = async () => {
    if (!selectedAid) {
      toast.warn('请先绑定或选择一个小红书账号')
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
        toast.success(`协议登录有效：${r.nickname || r.user_id || '已确认'}`)
        onImported()
      } else {
        toast.warn(r.error || r.reason || '当前为未登录/游客态')
      }
    } catch (e) {
      setErr(toApiErr(e, '协议登录态检测失败'))
    } finally {
      setProtoStatusBusy(false)
    }
  }

  const handleProbeCapability = async () => {
    if (!selectedAid) {
      toast.warn('请先绑定或选择一个小红书账号')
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
      if (r.ok && r.can_publish) toast.success(r.detail, { title: '发布通道畅通' })
      else toast.warn(r.detail, { title: '发布通道未就绪' })
    } catch (e) {
      setErr(toApiErr(e, '发布通道探测失败'))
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
        title: '协议引擎体检与备注',
        desc: '检测 XYS_ / mnsv2 / x-s-common 与预设备注（可选）',
        optional: true,
        done: diagDone,
        badge: diagDone ? '健康' : diagRes ? '待检查' : '可选',
      },
      {
        id: 'qrcode',
        title: '生成并扫描协议二维码',
        desc: '本机 XYS_ + X25519 协议出码并每 2s 轮询',
        done: qrConfirmed,
        badge: qrConfirmed
          ? '已确认'
          : qrState?.expired
            ? '已过期'
            : qrState?.codeStatus === 1
              ? '待确认'
              : qrState
                ? '等待扫码'
                : '待出码',
      },
      {
        id: 'save',
        title: '加密入库到账号池',
        desc: '将扫码会话经 user/me 核验并加密写入账号库',
        done: saveDone,
        unlocked: qrConfirmed,
        lockReason: '请先在第 2 步使用小红书 APP 扫码并在手机端确认登录',
        badge: savedSuccess ? '已入库' : qrConfirmed ? '可入库' : xhsAccounts.length > 0 ? `已有 ${xhsAccounts.length} 号` : '待扫码',
      },
      {
        id: 'verify',
        title: '核验登录态与发布通道',
        desc: '核验 user/me 真登录态及 permit 图片上传通道',
        done: verifyDone,
        unlocked: verifyUnlocked,
        lockReason: '请先完成小红书账号扫码入库或导入至少 1 个小红书账号',
        badge: verifyDone
          ? '全部畅通'
          : protoStatusRes?.logged_in
            ? '已登录'
            : xhsAccounts.length > 0
              ? `${xhsAccounts.length} 账号`
              : '待绑定',
      },
    ],
    [diagDone, diagRes, qrConfirmed, qrState, saveDone, savedSuccess, xhsAccounts.length, verifyDone, verifyUnlocked, protoStatusRes?.logged_in],
  )

  const renderDiagnosticsBadges = () =>
    diagRes ? (
      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', fontSize: 12 }}>
        <Badge tone={diagRes.ok ? 'ok' : 'warn'}>
          {diagRes.ok ? '✓ 协议引擎健康' : '⚠ 引擎待初始化'}
        </Badge>
        <Badge tone={diagRes.mnsv2_ready ? 'ok' : 'warn'}>
          mnsv2: {diagRes.mnsv2_ready ? '就绪' : '未就绪'}
        </Badge>
        <Badge tone={diagRes.xs_common_check?.ok ? 'ok' : 'warn'}>
          x-s-common: {diagRes.xs_common_check?.ok ? '同源' : diagRes.xs_common_check?.reason || '未捕获'}
        </Badge>
        {diagRes.sign_params?.sign_ver && (
          <Badge tone="info">sign_ver {diagRes.sign_params.sign_ver}</Badge>
        )}
        {diagRes.sign_params?.web_build && (
          <Badge tone="neutral">web_build {diagRes.sign_params.web_build}</Badge>
        )}
        <span className="muted">
          Cookie {diagRes.cookie_count ?? 0} 项 · web_session {diagRes.has_web_session ? '已包含' : '游客态'}
        </span>
      </div>
    ) : null

  const pendingHint =
    step === 'diagnose'
      ? '本步为可选体检项：可先点击运行协议体检，或直接进入第 2 步生成协议二维码'
      : step === 'qrcode'
        ? (qrState ? '请使用手机小红书 APP 扫描二维码并在手机端点击确认登录' : '点击「获取小红书协议二维码」开始协议登录')
        : step === 'save'
          ? (qrConfirmed ? '点击「加密入库到我的小红书托管账号」完成保存' : '需先在第 2 步完成手机端扫码确认后才可入库')
          : '选择小红书托管账号并依次点击「验 user/me」与「探发布通道」'

  const readyHint =
    step === 'diagnose'
      ? '本机协议引擎健康就绪，可进入第 2 步扫码登录'
      : step === 'qrcode'
        ? '手机端已确认登录，请进入第 3 步加密入库'
        : step === 'save'
          ? '小红书账号已就绪，可前往第 4 步核验登录态与发布通道'
          : 'user/me 登录态与 permit 发布通道均已验证通过'

  return (
    <Stack gap={12}>
      {err && <ErrorBox error={err} onClose={() => setErr(null)} />}

      <div className="wiz-shell">
        <StepWizardBar
          flowKey={FLOW_KEY}
          title="小红书协议登录与通道核验 · 4 步向导"
          compact
          steps={wizardSteps}
          activeId={step}
          onChange={setStep}
          extra={
            onOpenCookieImport ? (
              <Button size="sm" kind="ghost" onClick={onOpenCookieImport}>
                📋 改用 Cookie 导入
              </Button>
            ) : undefined
          }
        />

        {/* ==================== Step 1: 协议引擎体检与备注（可选） ==================== */}
        {step === 'diagnose' && (
          <div className="wiz-panel-stage">
            <StepStageBanner
              stepNumber={1}
              title="协议引擎体检与备注（可选）"
              subtitle="检测本机 XYS_ + mnsv2 签名引擎与 x-s-common 同源状态，并可预先设置新绑定账号的备注名"
              actions={
                <Button size="sm" kind="primary" busy={diagBusy} onClick={() => void handleCheckDiagnostics()}>
                  🩺 运行协议引擎体检
                </Button>
              }
            />

            <Card
              title="🔬 协议引擎体检与预设备注"
              subtitle="GET /api/platforms/xiaohongshu/protocol/diagnostics · 无需等待体检也可直接跳过进入扫码"
            >
              <Stack gap={12}>
                {diagRes ? (
                  renderDiagnosticsBadges()
                ) : (
                  <div className="muted" style={{ fontSize: 12.5 }}>
                    点击上方「🩺 运行协议引擎体检」即可检查 <Mono>sign_ver</Mono>、<Mono>web_build</Mono>、<Mono>mnsv2</Mono> 与 <Mono>x-s-common</Mono> 状态。
                  </div>
                )}

                <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                  <div style={{ flex: '1 1 240px', maxWidth: 360 }}>
                    <Field label="账号备注名（可选，留空自动使用小红书昵称）">
                      <Input
                        value={qrLabel}
                        onChange={setQrLabel}
                        placeholder="如：小红书主号-家居测评"
                        disabled={qrSaveBusy}
                      />
                    </Field>
                  </div>
                  {onOpenCookieImport && (
                    <Button size="sm" kind="ghost" onClick={onOpenCookieImport}>
                      📋 手工导入小红书 Cookie
                    </Button>
                  )}
                  {xhsAccounts.length > 0 && (
                    <Button size="sm" kind="ghost" onClick={() => setStep('verify')}>
                      ⚡ 直接核验已有账号 ({xhsAccounts.length}) →
                    </Button>
                  )}
                </div>
              </Stack>
            </Card>
          </div>
        )}

        {/* ==================== Step 2: 生成并扫描协议二维码 ==================== */}
        {step === 'qrcode' && (
          <div className="wiz-panel-stage">
            <StepStageBanner
              stepNumber={2}
              title="生成并扫描协议二维码"
              subtitle="纯本机 XYS_ 签名 + X25519 密钥交换出码，系统每 2 秒自动轮询确认状态，确认后自动进入入库步"
              actions={
                <div className="hstack" style={{ gap: 6 }}>
                  <Button size="sm" kind="primary" busy={qrCreateBusy} onClick={() => void handleCreateQr()}>
                    {qrState ? '🔄 刷新协议二维码' : '🔐 获取小红书协议二维码'}
                  </Button>
                  <Button size="sm" kind="ghost" busy={qrResetBusy} onClick={() => void handleResetQr()}>
                    🗑 重置扫码会话
                  </Button>
                </div>
              }
            />

            <Card
              title="🔐 小红书协议扫码登录（纯本机 API + XYS_ 签名 + X25519 密钥交换）"
              subtitle="二维码完全在本地浏览器渲染，扫码确认后经 user/me 核验并加密写入您的「托管账号 → 小红书」"
            >
              <Stack gap={12}>
                <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                  <Badge tone="neutral">
                    备注名：{qrLabel.trim() ? qrLabel.trim() : '自动使用小红书昵称'}
                  </Badge>
                  <Button size="sm" kind="ghost" onClick={() => setStep('diagnose')}>
                    修改备注
                  </Button>
                  {onOpenCookieImport && (
                    <Button size="sm" kind="ghost" onClick={onOpenCookieImport}>
                      📋 手工导入小红书 Cookie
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
                      alt="小红书协议登录二维码"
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
                          ? '✓ 手机端已确认'
                          : qrState.expired
                            ? '二维码已过期'
                            : qrState.codeStatus === 1
                              ? '已扫码，请在手机确认'
                              : '等待小红书 APP 扫码…'}
                      </Badge>
                      {qrState.userId && <Mono>{qrState.userId}</Mono>}
                    </div>
                    <div className="muted" style={{ fontSize: 12.5 }}>{qrState.detail}</div>
                    {qrState.confirmed && (
                      <Button size="sm" kind="primary" onClick={() => setStep('save')}>
                        前往第 3 步：加密入库到账号池 →
                      </Button>
                    )}
                  </div>
                ) : (
                  <div className="simple-guide-box">
                    <div className="simple-guide-text">
                      <span className="simple-guide-icon">📱</span>
                      <div>
                        <strong className="simple-guide-title">准备生成小红书协议登录二维码</strong>
                        <div>点击上方「🔐 获取小红书协议二维码」后，打开手机小红书 APP 扫一扫并点击确认。</div>
                      </div>
                    </div>
                    <div className="simple-guide-action">
                      <Button size="sm" kind="primary" busy={qrCreateBusy} onClick={() => void handleCreateQr()}>
                        🔐 立即生成二维码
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
              title="加密入库到账号池"
              subtitle="调用 POST /api/platforms/xiaohongshu/protocol/save 将已确认的扫码会话安全写入当前租户小红书账号池"
            />

            <Card
              title="💾 确认备注并加密入库"
              subtitle="入库成功后将自动跳转至第 4 步核验 user/me 登录态与 permit 发布通道"
            >
              <Stack gap={12}>
                {!qrConfirmed && (
                  <div className="simple-guide-box" role="status">
                    <div className="simple-guide-text">
                      <span className="simple-guide-icon">{savedSuccess ? '✅' : '⚠️'}</span>
                      <div>
                        <strong className="simple-guide-title">
                          {savedSuccess
                            ? '本次会话已完成协议账号入库'
                            : flowMode === 'custom'
                              ? '自定义模式前置提醒：协议二维码尚未在手机端确认'
                              : '协议二维码尚未在手机端确认'}
                        </strong>
                        <div>
                          {savedSuccess
                            ? '您可以直接前往第 4 步核验登录态与发布通道，或返回第 2 步继续绑定更多账号。'
                            : '请先在第 2 步生成协议二维码并用小红书 APP 扫码确认，确认后即可点击下方入库按钮。'}
                        </div>
                      </div>
                    </div>
                    <div className="simple-guide-action">
                      <Button size="sm" kind="default" onClick={() => setStep('qrcode')}>
                        ← 前往第 2 步扫码
                      </Button>
                      {verifyUnlocked && (
                        <Button size="sm" kind="primary" onClick={() => setStep('verify')}>
                          前往第 4 步核验 →
                        </Button>
                      )}
                    </div>
                  </div>
                )}

                {qrConfirmed && (
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <Badge tone="ok">✓ 手机端已确认登录</Badge>
                    {qrState?.userId && <Mono>{qrState.userId}</Mono>}
                    <span className="muted" style={{ fontSize: 12.5 }}>
                      可微调下方备注名后点击加密入库
                    </span>
                  </div>
                )}

                <div style={{ maxWidth: 380 }}>
                  <Field label="账号备注名（可选，留空自动使用小红书昵称）">
                    <Input
                      value={qrLabel}
                      onChange={setQrLabel}
                      placeholder="如：小红书主号-家居测评"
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
                    title={!qrConfirmed ? '请先完成第 2 步手机端扫码确认' : undefined}
                    onClick={() => void handleSaveQrAccount()}
                  >
                    🔐 加密入库到我的小红书托管账号
                  </Button>
                  <Button size="sm" kind="ghost" busy={qrResetBusy} onClick={() => void handleResetQr()}>
                    🗑 重置扫码会话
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
              title="核验登录态与发布通道"
              subtitle="选择已入库的小红书托管账号，实时验证 user/me 真登录态与 permit 图片上传发布通道"
            />

            <Card
              title="🔬 小红书协议引擎与发布通道体检"
              subtitle="核验本机 XYS_ + mnsv2 签名引擎、账号 user/me 真登录态及 permit 图片上传通道"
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
                    🩺 协议体检
                  </Button>
                  <Button
                    size="sm"
                    kind="primary"
                    busy={protoStatusBusy}
                    disabled={!selectedAid}
                    onClick={() => void handleCheckProtoStatus()}
                  >
                    🔑 验 user/me
                  </Button>
                  <Button
                    size="sm"
                    kind="default"
                    busy={capBusy}
                    disabled={!selectedAid}
                    onClick={() => void handleProbeCapability()}
                  >
                    ⚡ 探发布通道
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
                          {flowMode === 'custom' ? '自定义模式前置提醒：暂无已托管的小红书账号' : '账号池中暂无小红书托管账号'}
                        </strong>
                        <div>请先通过第 2~3 步完成协议扫码入库，或手工导入小红书 Cookie 后即可核验登录态与发布通道。</div>
                      </div>
                    </div>
                    <div className="simple-guide-action">
                      <Button size="sm" kind="primary" onClick={() => setStep('qrcode')}>
                        ← 前往第 2 步扫码登录
                      </Button>
                      {onOpenCookieImport && (
                        <Button size="sm" kind="ghost" onClick={onOpenCookieImport}>
                          📋 导入 Cookie
                        </Button>
                      )}
                    </div>
                  </div>
                )}

                {xhsAccounts.length > 0 && !diagRes && !protoStatusRes && !capRes && (
                  <div className="muted" style={{ fontSize: 12.5 }}>
                    点击右上角「🔑 验 user/me」与「⚡ 探发布通道」按钮即可验证当前小红书账号的真登录态与图文发布能力。
                  </div>
                )}

                {renderDiagnosticsBadges()}

                {protoStatusRes && (
                  <Stack gap={4}>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 12.5 }}>
                      <Badge tone={protoStatusRes.logged_in ? 'ok' : 'warn'}>
                        {protoStatusRes.logged_in ? '✓ user/me 已登录' : '⚠ user/me 未登录 / 游客态'}
                      </Badge>
                      {protoStatusRes.nickname && <strong>{protoStatusRes.nickname}</strong>}
                      {protoStatusRes.red_id && (
                        <span className="muted">小红书号 <Mono>{protoStatusRes.red_id}</Mono></span>
                      )}
                      {protoStatusRes.user_id && <Mono>{protoStatusRes.user_id}</Mono>}
                      {(protoStatusRes.error || protoStatusRes.reason) && (
                        <span className="muted">{protoStatusRes.error || protoStatusRes.reason}</span>
                      )}
                    </div>
                    {protoStatusRes.desc && (
                      <div className="muted" style={{ fontSize: 12 }}>
                        简介：{protoStatusRes.desc}
                      </div>
                    )}
                  </Stack>
                )}

                {capRes && (
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 12.5 }}>
                    <Badge tone={capRes.ok && capRes.can_publish ? 'ok' : capRes.ok ? 'warn' : 'bad'}>
                      {capRes.ok && capRes.can_publish ? '✓ permit 发布通道畅通' : '⚠ 发布通道不可用'}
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
                🔑 验 user/me
              </Button>
              <Button
                size="sm"
                kind="primary"
                busy={capBusy}
                disabled={!selectedAid}
                onClick={() => void handleProbeCapability()}
              >
                ⚡ 探发布通道
              </Button>
            </div>
          }
        />
      </div>
    </Stack>
  )
}
