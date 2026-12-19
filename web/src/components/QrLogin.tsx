import { useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, api, useAction } from '../api'
import { t, useLang } from '../i18n'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from './StepWizard'
import {
  Async,
  Badge,
  Button,
  Card,
  ErrorBox,
  Field,
  Input,
  Mono,
  Toggle,
} from './ui'

type QrStep = 'channel' | 'qrcode' | 'scan' | 'done'
const FLOW_KEY = 'login.douyin_qr'

/**
 * 扫码登录卡片。
 *
 * 端点 (console/api.py):
 *   POST /api/auth/qr/start   {mode, headless, label, interval, timeout}
 *   GET  /api/auth/qr/status  ?key=...        —— 前端 2s 轮询
 *   POST /api/auth/qr/cancel  {key}
 *   POST /api/auth/qr/import  {cookies, label}  —— 手工兜底
 *
 * 两条通道 (实测 2026-10-18):
 *   browser —— 起临时 Chrome, 由**页面自己发 fetch**。真实 TLS 指纹 +
 *              页面 jssdk 自动加签, 唯一可用通道。默认。
 *   backend —— 纯 httpx 直连。get_qrcode 免签可通, 但 check_qrconnect 会被
 *              风控拦成 4031(「网站存在安全风险」)。留着当快速通道/诊断用。
 *
 * 凭据: 二维码 token 只在响应里流转, 不写 localStorage / URL;
 * 登录成功后 cookie 由后端直接落进账号库, 本组件不接触明文。
 */

/** 停在「等待扫码」超过多少秒就提示诊断 (二维码有效期约 3 分钟) */
const STALE_SEC = 40

interface QRSnapshot {
  key: string
  status: string
  message?: string
  error_code?: number
  description?: string
  risk_hits?: number
  qr_png_b64?: string
  qr_index_url?: string
  expire_at?: number
  expired?: boolean
  scan_device?: string
  scan_avatar?: string
  user?: Record<string, unknown>
  has_cookies?: boolean
  cookie_count?: number
  account_id?: string
  label?: string
  updated?: boolean
  running?: boolean
  /** 后端 QRSession.public() 返回: 会话已存在多少秒 */
  age?: number
}

function fmtCountdown(expireAt?: number): string {
  if (!expireAt) return ''
  const left = Math.max(0, Math.floor(expireAt - Date.now() / 1000))
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`
}

const STATUS_TONE: Record<string, 'ok' | 'warn' | 'bad' | 'info' | 'neutral'> = {
  starting: 'neutral',
  new: 'info',
  scanned: 'warn',
  confirmed: 'ok',
  expired: 'bad',
  error: 'bad',
}

const STATUS_LABEL_KEY: Record<string, string> = {
  starting: 'acctOps.qr.stStarting',
  new: 'acctOps.qr.stNew',
  scanned: 'acctOps.qr.stScanned',
  confirmed: 'acctOps.qr.stConfirmed',
  expired: 'acctOps.qr.stExpired',
  error: 'acctOps.qr.stError',
}

/** 连续多少次轮询失败就判定"后端没有这个接口"并停掉 */
const POLL_FAIL_MAX = 4

export default function QrLogin(props: {
  onImported?: () => void
  /** 撞 2046 (风控二次验证) 时, 引导用户切到交互式登录通道 */
  onNeedVerify?: () => void
}) {
  const lang = useLang()
  const [key, setKey] = useState('')
  const [snap, setSnap] = useState<QRSnapshot | null>(null)
  const [mode, setMode] = useState<'browser' | 'backend'>('browser')
  const [headless, setHeadless] = useState(true)
  const [label, setLabel] = useState('')
  const [tick, setTick] = useState(0)
  const [pollErr, setPollErr] = useState<ApiError | null>(null)
  const [step, setStep] = useState<QrStep>('channel')
  const [flowMode] = useStepFlowMode(FLOW_KEY)
  const timer = useRef<number | null>(null)
  const pollFails = useRef(0)
  /** confirmed -> onImported 只触发一次 (每个 key) */
  const importedRef = useRef('')
  /** 每个 key 只自动推进一次，不阻止用户主动回点前序步骤 */
  const autoAdvancedScanKeyRef = useRef('')
  const autoAdvancedDoneKeyRef = useRef('')

  const stopPoll = () => {
    if (timer.current) {
      window.clearInterval(timer.current)
      timer.current = null
    }
  }

  const start = useAction(async (body: Record<string, unknown>) => {
    const r = await api.post<{ key: string } & QRSnapshot>('/api/auth/qr/start', body)
    return r
  })
  const cancel = useAction(async (k: string) => api.post('/api/auth/qr/cancel', { key: k }))

  // 轮询: 有 key 且会话未结束就每 2s 查一次
  useEffect(() => {
    if (timer.current) {
      window.clearInterval(timer.current)
      timer.current = null
    }
    if (!key) return
    timer.current = window.setInterval(() => setTick((n) => n + 1), 2000)
    return () => {
      if (timer.current) window.clearInterval(timer.current)
      timer.current = null
    }
  }, [key])

  // status 查询用普通 fetch, 避免 useQuery 的依赖管理在 key 变化时抖动
  //
  // ⚠ 这里**不能静默吞掉错误**。踩过的坑: 轮询请求一律 `.catch(() => undefined)`,
  // 于是后端是旧进程(没有 /api/auth/qr/* 路由)时, start 仍能拿到 key →
  // 轮询永久启动但每次都失败 → snap 永远停在 `starting` → `loading` 恒为 true
  // → 界面表现是**一直转圈**, 控制台只刷 4xx, 没有任何一句话说"为什么不动"。
  // 现在: 失败计数到阈值就中止轮询并把错误显示出来。
  //
  // ⚠ 「后端 12 秒没返回」的保护同样按失败计数口径处理: 一次网络/进程抖动
  //   (如后端 GC、扫盘) 不再直接杀死整场轮询, 连续 POLL_FAIL_MAX 次才判死。
  useEffect(() => {
    if (!key || tick === 0) return
    let alive = true
    /** 本次轮询自己的超时保护 —— api.request 的 20s 上限对 status 够用,
     *  这里再加一层是为了「后端半死」时能立刻给出可操作的提示, 而不是干等。 */
    const bail = window.setTimeout(() => {
      if (!alive) return
      const n = pollFails.current + 1
      pollFails.current = n
      setPollErr(
        new ApiError(0, t('acctOps.qr.timeoutTitle'), [
          t('acctOps.qr.timeoutHint1'),
          t('acctOps.qr.timeoutHint2'),
        ]),
      )
      if (n >= POLL_FAIL_MAX) stopPoll()
    }, 12000)
    void api
      .get<QRSnapshot>(`/api/auth/qr/status?key=${encodeURIComponent(key)}`)
      .then((s) => {
        if (!alive) return
        window.clearTimeout(bail)
        pollFails.current = 0
        setPollErr(null)
        setSnap(s)
        if (s.status === 'confirmed' && importedRef.current !== key) {
          importedRef.current = key
          props.onImported?.()
        }
        if (s.status === 'confirmed' || s.status === 'error' ||
            s.status === 'expired') {
          // 终态: 停表 (不终停的话每 2s 空转一次 status, 且 confirmed 之后
          // next tick 若遇错误还会把成功画面顶掉)。
          stopPoll()
        }
      })
      .catch((e) => {
        if (!alive) return
        window.clearTimeout(bail)
        const n = pollFails.current + 1
        pollFails.current = n
        setPollErr(e instanceof ApiError ? e : new ApiError(0, String(e)))
        if (n >= POLL_FAIL_MAX) {
          // 连续失败基本等于"后端没有这个接口"(旧进程/没重启) —— 停掉轮询,
          // 否则会一直空转。按提示让用户重启后端。
          stopPoll()
        }
      })
    return () => {
      alive = false
      window.clearTimeout(bail)
    }
  }, [key, tick])

  const finished =
    snap?.status === 'confirmed' ||
    snap?.status === 'error' ||
    snap?.status === 'expired' ||
    !!pollErr
  const qr = snap?.qr_png_b64

  const qrReady = Boolean(key && qr && !snap?.expired && !pollErr)
  const scanUnlocked = Boolean(key && (qr || snap))
  const isConfirmed = snap?.status === 'confirmed'
  const doneCompleted = isConfirmed && Boolean(snap?.account_id || snap?.has_cookies)

  // 二维码图像就绪后自动切到第 3 步「抖音 APP 扫码确认」
  useEffect(() => {
    if (key && qr && snap?.status !== 'confirmed' && autoAdvancedScanKeyRef.current !== key) {
      autoAdvancedScanKeyRef.current = key
      setStep('scan')
    }
  }, [key, qr, snap?.status])

  // 扫码确认后自动切到第 4 步「入库核验完成」
  useEffect(() => {
    if (key && snap?.status === 'confirmed' && autoAdvancedDoneKeyRef.current !== key) {
      autoAdvancedDoneKeyRef.current = key
      setStep('done')
    }
  }, [key, snap?.status])

  const handleCloseSession = (nextStep: QrStep = 'channel', callImportedIfConfirmed = false) => {
    const prevKey = key
    const wasConfirmed = snap?.status === 'confirmed'
    if (prevKey) {
      void cancel.run(prevKey)
      stopPoll()
    }
    setKey('')
    setSnap(null)
    setTick(0)
    setPollErr(null)
    pollFails.current = 0
    autoAdvancedScanKeyRef.current = ''
    autoAdvancedDoneKeyRef.current = ''
    setStep(nextStep)
    if (callImportedIfConfirmed && wasConfirmed && importedRef.current !== prevKey) {
      importedRef.current = prevKey
      props.onImported?.()
    }
  }

  const handleStartQr = (overrideMode?: 'browser' | 'backend') => {
    const targetMode = overrideMode ?? mode
    if (overrideMode) setMode(overrideMode)
    if (key) {
      void cancel.run(key)
      stopPoll()
    }
    start.clear()
    setPollErr(null)
    setSnap(null)
    setKey('')
    setTick(0)
    pollFails.current = 0
    importedRef.current = ''
    autoAdvancedScanKeyRef.current = ''
    autoAdvancedDoneKeyRef.current = ''
    setStep('qrcode')
    void start
      .run({
        mode: targetMode,
        headless: targetMode === 'browser' ? headless : false,
        label,
        interval: 5,
        timeout: 240,
      })
      .then((r) => {
        if (!r) return
        setKey(r.key)
        setSnap(r)
        setTick(0)
      })
  }

  const handleSwitchToBrowser = () => {
    if (key) {
      void cancel.run(key)
      stopPoll()
    }
    setMode('browser')
    setKey('')
    setSnap(null)
    setTick(0)
    setPollErr(null)
    pollFails.current = 0
    autoAdvancedScanKeyRef.current = ''
    autoAdvancedDoneKeyRef.current = ''
    setStep('qrcode')
  }

  const wizardSteps = useMemo<WizardStepDef<QrStep>[]>(
    () => [
      {
        id: 'channel',
        title: t('acctOps.qr.step1Title'),
        desc: mode === 'browser' ? t('acctOps.qr.step1DescBrowser') : t('acctOps.qr.step1DescBackend'),
        done: Boolean(mode),
        badge: mode === 'browser' ? t('acctOps.qr.badgeBrowser') : t('acctOps.qr.badgeDirect'),
      },
      {
        id: 'qrcode',
        title: t('acctOps.qr.step2Title'),
        desc: qrReady ? t('acctOps.qr.step2DescReady') : t('acctOps.qr.step2DescIdle'),
        done: qrReady,
        badge: qrReady
          ? (snap?.expire_at && !finished ? fmtCountdown(snap.expire_at) : t('acctOps.qr.badgeGenerated'))
          : start.busy
            ? t('acctOps.qr.badgeGenerating')
            : t('acctOps.qr.badgePendingGen'),
      },
      {
        id: 'scan',
        title: t('acctOps.qr.step3Title'),
        desc: isConfirmed ? t('acctOps.qr.step3DescDone') : t('acctOps.qr.step3DescIdle'),
        done: isConfirmed,
        unlocked: scanUnlocked,
        lockReason: t('acctOps.qr.step3Lock'),
        badge: isConfirmed
          ? t('acctOps.qr.badgeConfirmed')
          : snap?.status === 'scanned'
            ? t('acctOps.qr.badgeConfirming')
            : snap?.error_code
              ? t('acctOps.qr.badgeErrCode', { code: snap.error_code })
              : key
                ? t('acctOps.qr.stNew')
                : t('acctOps.qr.badgeNotStarted'),
      },
      {
        id: 'done',
        title: t('acctOps.qr.step4Title'),
        desc: doneCompleted ? t('acctOps.qr.step4DescDone') : t('acctOps.qr.step4DescIdle'),
        done: doneCompleted,
        unlocked: isConfirmed,
        lockReason: t('acctOps.qr.step4Lock'),
        badge: doneCompleted ? `${snap?.cookie_count ?? 0} Cookie` : t('acctOps.qr.badgePendingDone'),
      },
    ],
    [mode, qrReady, snap, finished, start.busy, isConfirmed, scanUnlocked, key, doneCompleted, lang],
  )

  const renderStatusStrip = () => (
    <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
      <Badge tone={STATUS_TONE[snap?.status ?? 'starting'] ?? 'neutral'}>
        {STATUS_LABEL_KEY[snap?.status ?? 'starting'] ? t(STATUS_LABEL_KEY[snap?.status ?? 'starting']) : snap?.status}
      </Badge>
      {snap?.message && <span className="muted hint">{snap.message}</span>}
      {snap?.expire_at && !finished && (
        <Badge tone="neutral">{t('acctOps.qr.remaining', { time: fmtCountdown(snap.expire_at) })}</Badge>
      )}
      {(snap?.risk_hits ?? 0) > 0 && !finished && (
        <Badge tone="warn">{t('acctOps.qr.riskRetries', { n: snap?.risk_hits ?? 0 })}</Badge>
      )}
      {snap?.scan_device && <Badge tone="warn">{t('acctOps.qr.scanDevice', { device: snap.scan_device })}</Badge>}
      {snap?.status === 'confirmed' && snap.cookie_count ? (
        <Badge tone="ok">
          {t('acctOps.qr.importedSummary', { n: snap.cookie_count ?? 0 })}
          {snap.updated ? t('acctOps.qr.updatedExisting') : ''}
        </Badge>
      ) : null}
      {/* 「等你确认但一直不来」—— 这是最容易被误判成"没反应"的症状 */}
      {snap?.status === 'new' && (snap?.age ?? 0) > STALE_SEC && !finished ? (
        <Badge tone="warn">{t('qr.staleWait', { n: Math.floor((snap?.age ?? 0) / 60) })}</Badge>
      ) : null}
    </div>
  )

  const renderPollError = () =>
    pollErr ? (
      <div className="errbox" role="alert">
        <div className="errbox-hd">
          <strong>
            {t('acctOps.qr.pollFailedTitle')}
          </strong>
        </div>
        <div>{pollErr.message}</div>
        <div style={{ marginTop: 6 }}>
          {t('acctOps.qr.pollFailedDesc')}
        </div>
      </div>
    ) : null

  const pendingHint =
    step === 'channel'
      ? t('acctOps.qr.guideStep1')
      : step === 'qrcode'
        ? (key ? t('acctOps.qr.guideStep2Loading') : t('acctOps.qr.guideStep2Idle'))
        : step === 'scan'
          ? (scanUnlocked ? t('acctOps.qr.guideStep3Ready') : t('acctOps.qr.guideStep3NeedQr'))
          : t('acctOps.qr.guideStep4Wait')

  const readyHint =
    step === 'channel'
      ? t('acctOps.qr.readyStep1', { channel: mode === 'browser' ? t('qr.browser') : t('qr.backend') })
      : step === 'qrcode'
        ? t('acctOps.qr.readyStep2')
        : step === 'scan'
          ? t('acctOps.qr.readyStep3')
          : t('acctOps.qr.readyStep4')

  return (
    <Card
      title={t('qr.title')}
      subtitle={t('acctOps.qr.cardSubtitle')}
      actions={
        key ? (
          <Button
            size="sm"
            kind="ghost"
            onClick={() => handleCloseSession('channel', false)}
          >
            {t('acctOps.qr.closeBtn')}
          </Button>
        ) : null
      }
    >
      <div className="wiz-shell">
        <div className="muted hint">
          {t('qr.writeHint')}
        </div>

        <StepWizardBar
          flowKey={FLOW_KEY}
          title={t('acctOps.qr.wizardTitle')}
          compact
          steps={wizardSteps}
          activeId={step}
          onChange={setStep}
        />

        {/* ==================== Step 1: 选择扫码通道与备注 ==================== */}
        {step === 'channel' && (
          <div className="wiz-panel-stage">
            <StepStageBanner
              stepNumber={1}
              title={t('acctOps.qr.step1Title')}
              subtitle={t('acctOps.qr.step1Sub')}
              actions={
                key ? (
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => setStep(isConfirmed ? 'done' : qr ? 'scan' : 'qrcode')}
                  >
                    {t('acctOps.qr.returnSession')}
                  </Button>
                ) : undefined
              }
            />

            <div
              style={{
                display: 'flex',
                gap: 16,
                flexWrap: 'wrap',
                alignItems: 'flex-end',
              }}
            >
              <div style={{ minWidth: 220 }}>
                <Field label={t('qr.channel')}>
                  <div className="row" style={{ gap: 6 }}>
                    <Button
                      size="sm"
                      kind={mode === 'browser' ? 'primary' : 'default'}
                      onClick={() => setMode('browser')}
                    >
                      {t('qr.browser')}
                    </Button>
                    <Button
                      size="sm"
                      kind={mode === 'backend' ? 'primary' : 'default'}
                      onClick={() => setMode('backend')}
                    >
                      {t('qr.backend')}
                    </Button>
                  </div>
                </Field>
              </div>
              <div style={{ minWidth: 220, flex: 1 }}>
                <Field label={t('qr.note')}>
                  <Input
                    value={label}
                    onChange={setLabel}
                    placeholder={t('qr.notePh')}
                    disabled={start.busy}
                  />
                </Field>
              </div>
            </div>

            <div>
              <Toggle
                checked={headless}
                onChange={setHeadless}
                disabled={mode !== 'browser'}
                label={headless ? t('qr.headless') : t('qr.headful')}
                hint={mode === 'backend' ? t('qr.noHeadless') : t('qr.headlessHint')}
              />
            </div>

            {mode === 'backend' && (
              <div className="errbox" role="alert">
                <div className="errbox-hd">
                  <strong>{t('qr.backendWarnTitle')}</strong>
                </div>
                <div style={{ marginBottom: 8 }}>
                  {t('acctOps.qr.backendWarn1')}
                </div>
                <div className="muted hint" style={{ marginBottom: 8 }}>
                  {t('acctOps.qr.backendWarn2')}
                </div>
                <div className="row" style={{ gap: 8 }}>
                  <Button size="sm" kind="primary" onClick={() => setMode('browser')}>
                    {t('qr.toBrowser')}
                  </Button>
                  {props.onNeedVerify ? (
                    <Button size="sm" kind="ghost" onClick={props.onNeedVerify}>
                      {t('qr.useInteractive')} →
                    </Button>
                  ) : null}
                </div>
              </div>
            )}

            {start.error && <ErrorBox error={start.error} onRetry={start.clear} />}

            <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
              <Button
                kind="primary"
                busy={start.busy}
                onClick={() => handleStartQr()}
              >
                {t('qr.gen')}
              </Button>
              {key && (
                <span className="muted hint">
                  {t('acctOps.qr.activeSessionHint', { btn: t('qr.gen') })}
                </span>
              )}
            </div>
          </div>
        )}

        {/* ==================== Step 2: 生成登录二维码 ==================== */}
        {step === 'qrcode' && (
          <div className="wiz-panel-stage">
            <StepStageBanner
              stepNumber={2}
              title={t('acctOps.qr.step2Title')}
              subtitle={t('acctOps.qr.step2Sub', { channel: mode === 'browser' ? t('qr.browser') : t('qr.backend'), headless: mode === 'browser' ? (headless ? t('acctOps.qr.modeHeadless') : t('acctOps.qr.modeVisible')) : '', label: label.trim() ? t('acctOps.qr.labelSuffix', { label: label.trim() }) : '' })}
              actions={
                <Button size="sm" kind="ghost" onClick={() => setStep('channel')}>
                  {t('acctOps.qr.adjustChannel')}
                </Button>
              }
            />

            {start.error && <ErrorBox error={start.error} onRetry={start.clear} />}

            <div className="row" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <Button
                kind="primary"
                busy={start.busy}
                onClick={() => handleStartQr()}
              >
                {key ? t('acctOps.qr.regenBtn', { btn: t('qr.gen') }) : t('qr.gen')}
              </Button>
              {qrReady && (
                <Button size="sm" kind="default" onClick={() => setStep('scan')}>
                  {t('acctOps.qr.goStep3')}
                </Button>
              )}
              {snap?.expire_at && !finished && (
                <Badge tone="neutral">{t('acctOps.qr.remaining', { time: fmtCountdown(snap.expire_at) })}</Badge>
              )}
            </div>

            {key && renderStatusStrip()}
            {renderPollError()}

            {!key ? (
              <div className="simple-guide-box">
                <div className="simple-guide-text">
                  <span className="simple-guide-icon">📷</span>
                  <div>
                    <strong className="simple-guide-title">{t('acctOps.qr.readyToGenTitle')}</strong>
                    <div>{t('acctOps.qr.readyToGenDesc', { btn: t('qr.gen') })}</div>
                  </div>
                </div>
              </div>
            ) : qr ? (
              <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'center' }}>
                <img
                  src={qr}
                  alt={t('qr.qrAlt')}
                  width={180}
                  height={180}
                  style={{
                    width: 180,
                    height: 180,
                    objectFit: 'contain',
                    border: '1px solid var(--line)',
                    borderRadius: 'var(--radius)',
                    background: '#fff',
                    opacity: snap?.status === 'new' ? 1 : 0.55,
                  }}
                />
                <div style={{ flex: 1, minWidth: 220, display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div style={{ fontWeight: 600, fontSize: 13.5 }}>
                    {snap?.expired ? t('acctOps.qr.qrExpiredHint') : t('qr.scanWithApp')}
                  </div>
                  <div className="muted hint">
                    {t('acctOps.qr.pollingHint')}
                  </div>
                  <div className="row" style={{ gap: 8 }}>
                    <Button size="sm" kind="primary" onClick={() => setStep('scan')}>
                      {t('acctOps.qr.enterStep3')}
                    </Button>
                  </div>
                </div>
              </div>
            ) : (
              <Async
                loading={!finished}
                error={null}
                data={snap}
                onRetry={() => setTick((n) => n + 1)}
              >
                {() => (
                  <div className="muted hint">
                    {finished ? t('qr.sessionEnded') : t('qr.fetchingQr')}
                  </div>
                )}
              </Async>
            )}
          </div>
        )}

        {/* ==================== Step 3: 抖音 APP 扫码确认 ==================== */}
        {step === 'scan' && (
          <div className="wiz-panel-stage">
            <StepStageBanner
              stepNumber={3}
              title={t('acctOps.qr.step3Title')}
              subtitle={t('acctOps.qr.step3Sub')}
              actions={
                <Button size="sm" kind="ghost" busy={start.busy} onClick={() => handleStartQr()}>
                  {t('qr.rescan')}
                </Button>
              }
            />

            {!scanUnlocked ? (
              <div className="simple-guide-box" role="status">
                <div className="simple-guide-text">
                  <span className="simple-guide-icon">⚠️</span>
                  <div>
                    <strong className="simple-guide-title">
                      {flowMode === 'custom' ? t('acctOps.qr.customNoQr') : t('acctOps.qr.noQrYet')}
                    </strong>
                    <div>{t('acctOps.qr.noQrDesc')}</div>
                  </div>
                </div>
                <div className="simple-guide-action">
                  <Button size="sm" kind="ghost" onClick={() => setStep('qrcode')}>
                    {t('acctOps.qr.backToStep2')}
                  </Button>
                  <Button size="sm" kind="primary" busy={start.busy} onClick={() => handleStartQr()}>
                    {t('qr.gen')}
                  </Button>
                </div>
              </div>
            ) : (
              <>
                {renderStatusStrip()}

                {/* 长时间停在 new 的诊断提示 */}
                {snap?.status === 'new' && (snap?.age ?? 0) > STALE_SEC && !finished ? (
                  <div className="errbox" role="status">
                    <div className="errbox-hd">
                      <strong>{t('qr.noConfirmTitle')}</strong>
                    </div>
                    <div className="muted hint">
                      {mode === 'backend' ? (
                        <>
                          {t('acctOps.qr.stallDirectHint')}
                        </>
                      ) : (
                        <>
                          {t('acctOps.qr.stallBrowserHint', { btn: t('qr.gen') })}
                        </>
                      )}
                    </div>
                    <div className="row" style={{ gap: 8, marginTop: 8 }}>
                      {mode === 'backend' ? (
                        <Button size="sm" kind="primary" onClick={handleSwitchToBrowser}>
                          {t('qr.toBrowser')}
                        </Button>
                      ) : null}
                      {props.onNeedVerify ? (
                        <Button size="sm" kind="ghost" onClick={props.onNeedVerify}>
                          {t('qr.useInteractive')} →
                        </Button>
                      ) : null}
                    </div>
                  </div>
                ) : null}

                {renderPollError()}

                {qr ? (
                  <div
                    style={{
                      display: 'flex',
                      gap: 18,
                      flexWrap: 'wrap',
                      alignItems: 'flex-start',
                    }}
                  >
                    <div style={{ textAlign: 'center' }}>
                      <img
                        src={qr}
                        alt={t('qr.qrAlt')}
                        width={200}
                        height={200}
                        style={{
                          width: 200,
                          height: 200,
                          maxWidth: 200,
                          maxHeight: 200,
                          objectFit: 'contain',
                          border: '1px solid var(--line)',
                          borderRadius: 'var(--radius)',
                          background: '#fff',
                          opacity: snap?.status === 'new' ? 1 : 0.55,
                          display: 'block',
                          margin: '0 auto',
                        }}
                      />
                      <div className="muted hint" style={{ marginTop: 6 }}>
                        {t('qr.scanWithApp')}
                      </div>
                    </div>

                    <div style={{ flex: 1, minWidth: 260 }}>
                      {snap?.scan_avatar && (
                        <div className="row" style={{ gap: 8, marginBottom: 8 }}>
                          <img
                            src={snap.scan_avatar}
                            alt=""
                            width={32}
                            height={32}
                            style={{ borderRadius: '50%' }}
                          />
                          <span>{t('qr.scannedWait')}</span>
                        </div>
                      )}

                      {snap?.error_code === 2046 ? (
                        <div className="errbox" role="alert">
                          <div className="errbox-hd">
                            <strong>{t('qr.verify2046Title')}</strong>
                          </div>
                          <div style={{ marginBottom: 8 }}>
                            {snap.description || t('qr.verify2046Default')}
                          </div>
                          <div className="muted hint" style={{ marginBottom: 8 }}>
                            {t('qr.verify2046Hint1')}
                          </div>
                          {props.onNeedVerify ? (
                            <Button size="sm" kind="primary" onClick={props.onNeedVerify}>
                              {t('qr.openInteractive')} →
                            </Button>
                          ) : null}
                        </div>
                      ) : snap?.error_code ? (
                        <div className="errbox" role="alert">
                          <div className="errbox-hd">
                            <strong>{t('qr.failTitle', { code: String(snap.error_code) })}</strong>
                          </div>
                          <div>{snap.description || snap.message}</div>
                          {snap.error_code === 4031 ? (
                            <>
                              <div className="muted hint" style={{ marginTop: 8 }}>
                                {t('qr.e4031Hint')}
                              </div>
                              <div className="row" style={{ gap: 8, marginTop: 10 }}>
                                {mode === 'backend' ? (
                                  <Button
                                    size="sm"
                                    kind="primary"
                                    onClick={handleSwitchToBrowser}
                                  >
                                    {t('qr.toBrowserRec')}
                                  </Button>
                                ) : null}
                                {props.onNeedVerify ? (
                                  <Button size="sm" kind="ghost" onClick={props.onNeedVerify}>
                                    {t('qr.useInteractive2046')} →
                                  </Button>
                                ) : null}
                                <Button
                                  size="sm"
                                  kind="ghost"
                                  onClick={() => handleCloseSession('qrcode', false)}
                                >
                                  {t('qr.rescan')}
                                </Button>
                              </div>
                            </>
                          ) : null}
                        </div>
                      ) : null}

                      {snap?.qr_index_url && (
                        <details style={{ marginTop: 8 }}>
                          <summary className="muted hint" style={{ cursor: 'pointer' }}>
                            {t('qr.landingPage')}
                          </summary>
                          <div className="muted hint" style={{ wordBreak: 'break-all' }}>
                            {snap.qr_index_url}
                          </div>
                        </details>
                      )}

                      <div className="row" style={{ gap: 8, marginTop: 10 }}>
                        {isConfirmed ? (
                          <Button size="sm" kind="primary" onClick={() => setStep('done')}>
                            {t('acctOps.qr.viewDoneBtn')}
                          </Button>
                        ) : (
                          <Button
                            size="sm"
                            kind="ghost"
                            onClick={() => handleCloseSession('qrcode', false)}
                          >
                            {t('qr.rescan')}
                          </Button>
                        )}
                      </div>
                    </div>
                  </div>
                ) : (
                  <Async
                    loading={!finished}
                    error={null}
                    data={snap}
                    onRetry={() => setTick((n) => n + 1)}
                  >
                    {() => (
                      <div className="muted hint">
                        {finished ? t('qr.sessionEnded') : t('qr.fetchingQr')}
                      </div>
                    )}
                  </Async>
                )}
              </>
            )}
          </div>
        )}

        {/* ==================== Step 4: 入库核验完成 ==================== */}
        {step === 'done' && (
          <div className="wiz-panel-stage">
            <StepStageBanner
              stepNumber={4}
              title={t('acctOps.qr.step4Title')}
              subtitle={t('acctOps.qr.step4Sub')}
            />

            {!isConfirmed ? (
              <div className="simple-guide-box" role="status">
                <div className="simple-guide-text">
                  <span className="simple-guide-icon">⏳</span>
                  <div>
                    <strong className="simple-guide-title">
                      {flowMode === 'custom' ? t('acctOps.qr.customNoConfirm') : t('acctOps.qr.waitConfirmTitle')}
                    </strong>
                    <div>{t('acctOps.qr.waitConfirmDesc')}</div>
                  </div>
                </div>
                <div className="simple-guide-action">
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => setStep(scanUnlocked ? 'scan' : 'qrcode')}
                  >
                    {scanUnlocked ? t('acctOps.qr.backStep3') : t('acctOps.qr.backStep2Gen')}
                  </Button>
                </div>
              </div>
            ) : (
              <div
                style={{
                  padding: 16,
                  borderRadius: 12,
                  border: '1px solid color-mix(in srgb, var(--ok, #16a34a) 35%, var(--line))',
                  background: 'color-mix(in srgb, var(--ok, #16a34a) 6%, var(--bg2))',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 12,
                }}
              >
                {renderStatusStrip()}

                {snap?.user && (
                  <div className="row" style={{ gap: 10 }}>
                    {String(snap.user.avatar_url ?? '') && (
                      <img
                        src={String(snap.user.avatar_url)}
                        alt=""
                        width={40}
                        height={40}
                        style={{ borderRadius: '50%' }}
                      />
                    )}
                    <div>
                      <div style={{ fontWeight: 600 }}>{String(snap.user.screen_name ?? '—')}</div>
                      <div className="muted hint">
                        uid <Mono>{String(snap.user.user_id ?? '—')}</Mono>
                      </div>
                    </div>
                  </div>
                )}

                {snap?.account_id && (
                  <div className="muted hint">
                    {t('llogin.stored')} <Mono>{snap.account_id}</Mono> ·{' '}
                    {snap.label}
                    {props.onImported ? ' · ' + t('qr.listRefreshing') : null}
                  </div>
                )}

                <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => handleCloseSession('channel', true)}
                  >
                    {t('common.done')}
                  </Button>
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => handleCloseSession('qrcode', false)}
                  >
                    {t('qr.rescan')}
                  </Button>
                </div>
              </div>
            )}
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
            <div className="row" style={{ gap: 8 }}>
              <Button
                size="sm"
                kind="ghost"
                onClick={() => handleCloseSession('qrcode', false)}
              >
                {t('qr.rescan')}
              </Button>
              <Button
                size="sm"
                kind="primary"
                disabled={!isConfirmed}
                title={!isConfirmed ? t('acctOps.qr.needConfirmTitle') : undefined}
                onClick={() => handleCloseSession('channel', true)}
              >
                {t('common.done')}
              </Button>
            </div>
          }
        />
      </div>
    </Card>
  )
}