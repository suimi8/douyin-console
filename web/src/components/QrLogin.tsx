import { useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, api, useAction } from '../api'
import { t } from '../i18n'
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

const STATUS_LABEL: Record<string, string> = {
  starting: '启动中',
  new: '等待扫码',
  scanned: '已扫码, 请在手机上确认',
  confirmed: '登录成功',
  expired: '二维码已过期',
  error: '失败',
}

/** 连续多少次轮询失败就判定"后端没有这个接口"并停掉 */
const POLL_FAIL_MAX = 4

export default function QrLogin(props: {
  onImported?: () => void
  /** 撞 2046 (风控二次验证) 时, 引导用户切到交互式登录通道 */
  onNeedVerify?: () => void
}) {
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
        new ApiError(0, '后端 12 秒没返回扫码进度', [
          '若连续多次出现: 关掉所有 console.desktop 窗口, 只留一个再重启',
          '偶发一次通常是后端抽风 —— 轮询会继续, 一般下个周期就正常',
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
        title: '选择扫码通道与备注',
        desc: mode === 'browser' ? '浏览器通道（推荐）' : '纯后端通道（易遇 4031）',
        done: Boolean(mode),
        badge: mode === 'browser' ? '浏览器' : '后端',
      },
      {
        id: 'qrcode',
        title: '生成登录二维码',
        desc: qrReady ? '二维码已生成，等待 APP 扫码' : '调用 /api/auth/qr/start 生成二维码',
        done: qrReady,
        badge: qrReady
          ? (snap?.expire_at && !finished ? fmtCountdown(snap.expire_at) : '已生成')
          : start.busy
            ? '生成中'
            : '待生成',
      },
      {
        id: 'scan',
        title: '抖音 APP 扫码确认',
        desc: isConfirmed ? '手机端已确认登录' : '打开抖音 APP 扫一扫并点击确认',
        done: isConfirmed,
        unlocked: scanUnlocked,
        lockReason: '请先在第 2 步生成登录二维码后再进行扫码确认',
        badge: isConfirmed
          ? '已确认'
          : snap?.status === 'scanned'
            ? '待确认'
            : snap?.error_code
              ? `码 ${snap.error_code}`
              : key
                ? '等待扫码'
                : '未开始',
      },
      {
        id: 'done',
        title: '入库核验完成',
        desc: doneCompleted ? 'Cookie 已加密写入托管账号池' : '核验账号 UID 与入库结果',
        done: doneCompleted,
        unlocked: isConfirmed,
        lockReason: '请先在抖音 APP 完成扫码并确认登录',
        badge: doneCompleted ? `${snap?.cookie_count ?? 0} Cookie` : '待完成',
      },
    ],
    [mode, qrReady, snap, finished, start.busy, isConfirmed, scanUnlocked, key, doneCompleted],
  )

  const renderStatusStrip = () => (
    <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
      <Badge tone={STATUS_TONE[snap?.status ?? 'starting'] ?? 'neutral'}>
        {STATUS_LABEL[snap?.status ?? 'starting'] ?? snap?.status}
      </Badge>
      {snap?.message && <span className="muted hint">{snap.message}</span>}
      {snap?.expire_at && !finished && (
        <Badge tone="neutral">剩余 {fmtCountdown(snap.expire_at)}</Badge>
      )}
      {(snap?.risk_hits ?? 0) > 0 && !finished && (
        <Badge tone="warn">风控重试 {snap?.risk_hits} 次</Badge>
      )}
      {snap?.scan_device && <Badge tone="warn">扫码设备: {snap.scan_device}</Badge>}
      {snap?.status === 'confirmed' && snap.cookie_count ? (
        <Badge tone="ok">
          已导入账号 · {snap.cookie_count} 条 cookie
          {snap.updated ? '（更新已有）' : ''}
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
            轮询失败 (HTTP {pollErr.status}) —— 已停止等待
          </strong>
        </div>
        <div>{pollErr.message}</div>
        <div style={{ marginTop: 6 }}>
          这个接口是本次新增的。**后端进程必须重启**才会加载它:
          关闭正在跑的窗口/终端, 重新执行{' '}
          <Mono>venv\Scripts\python -m console.desktop</Mono>。
        </div>
        <div className="muted hint" style={{ marginTop: 4 }}>
          如果你是直接跑旧的服务没停 —— 旧进程里没有{' '}
          <Mono>/api/auth/qr/*</Mono> 路由, 现象就是「点生成后一直转圈」。
        </div>
      </div>
    ) : null

  const pendingHint =
    step === 'channel'
      ? '选择扫码通道与可选账号备注后进入下一步'
      : step === 'qrcode'
        ? (key ? '正在获取登录二维码，请稍候…' : '点击「生成登录二维码」获取扫码图像')
        : step === 'scan'
          ? (scanUnlocked ? '请使用抖音 APP 扫描二维码并在手机端点击确认登录' : '请先返回第 2 步生成登录二维码')
          : '等待手机端扫码确认并自动入库'

  const readyHint =
    step === 'channel'
      ? `已选「${mode === 'browser' ? t('qr.browser') : t('qr.backend')}」，可进入第 2 步生成二维码`
      : step === 'qrcode'
        ? '二维码已就绪，可前往第 3 步使用抖音 APP 扫码确认'
        : step === 'scan'
          ? '抖音 APP 已确认登录，可查看第 4 步入库核验结果'
          : '账号凭据已安全入库，可点击完成或继续扫码新增'

  return (
    <Card
      title={t('qr.title')}
      subtitle="POST /api/auth/qr/start · 抖音 APP 扫二维码"
      actions={
        key ? (
          <Button
            size="sm"
            kind="ghost"
            onClick={() => handleCloseSession('channel', false)}
          >
            关闭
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
          title="抖音扫码登录 · 4 步向导"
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
              title="选择扫码通道与备注"
              subtitle="推荐默认「浏览器通道」（真实 TLS + 页面 jssdk 加签），并可预先填写托管账号备注名"
              actions={
                key ? (
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => setStep(isConfirmed ? 'done' : qr ? 'scan' : 'qrcode')}
                  >
                    返回当前扫码会话 →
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
                  实测（2026-10-18）：<Mono>get_qrcode</Mono> 免签可通，二维码正常出；
                  但 <Mono>check_qrconnect</Mono> 会返回{' '}
                  <Mono>error_code=4031</Mono>「网站存在安全风险」。10 组对照
                  （无签名 / 4 种 sign 算法 / p_no+p_ts / qs / 假 token）**全部被拦**
                  —— 是 IP/环境风控，不是缺参数。
                </div>
                <div className="muted hint" style={{ marginBottom: 8 }}>
                  本通道现在<strong>会</strong>持续轮询（间歇性放行时也能过），
                  但如果你在手机上确认后界面一直停在「等待扫码」，
                  基本可以确定被风控了 —— 请切回「浏览器通道」，
                  或用下面的「交互式登录」。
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
                  当前已有进行中的扫码会话，修改通道或备注后需重新点击「{t('qr.gen')}」生效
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
              title="生成登录二维码"
              subtitle={`当前通道：${mode === 'browser' ? t('qr.browser') : t('qr.backend')}${mode === 'browser' ? (headless ? ' · 无头模式' : ' · 可见窗口') : ''}${label.trim() ? ` · 备注「${label.trim()}」` : ''}`}
              actions={
                <Button size="sm" kind="ghost" onClick={() => setStep('channel')}>
                  调整通道/备注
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
                {key ? `重新${t('qr.gen')}` : t('qr.gen')}
              </Button>
              {qrReady && (
                <Button size="sm" kind="default" onClick={() => setStep('scan')}>
                  前往第 3 步：扫码确认 →
                </Button>
              )}
              {snap?.expire_at && !finished && (
                <Badge tone="neutral">剩余 {fmtCountdown(snap.expire_at)}</Badge>
              )}
            </div>

            {key && renderStatusStrip()}
            {renderPollError()}

            {!key ? (
              <div className="simple-guide-box">
                <div className="simple-guide-text">
                  <span className="simple-guide-icon">📷</span>
                  <div>
                    <strong className="simple-guide-title">准备生成抖音登录二维码</strong>
                    <div>点击上方「{t('qr.gen')}」后，系统将向抖音申请临时二维码并自动跳转至扫码确认页。</div>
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
                    {snap?.expired ? '二维码已过期，请重新生成' : t('qr.scanWithApp')}
                  </div>
                  <div className="muted hint">
                    系统正在每 2 秒自动轮询扫码状态；点击右侧按钮可进入第 3 步查看实时扫码头像与风控诊断。
                  </div>
                  <div className="row" style={{ gap: 8 }}>
                    <Button size="sm" kind="primary" onClick={() => setStep('scan')}>
                      进入第 3 步：抖音 APP 扫码确认 →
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
              title="抖音 APP 扫码确认"
              subtitle="打开手机抖音 APP 扫一扫下方二维码，并在手机端点击「确认登录」"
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
                      {flowMode === 'custom' ? '自定义模式前置提醒：尚未生成登录二维码' : '尚未生成登录二维码'}
                    </strong>
                    <div>请先在第 2 步生成有效二维码，或直接点击右侧按钮立即生成。</div>
                  </div>
                </div>
                <div className="simple-guide-action">
                  <Button size="sm" kind="ghost" onClick={() => setStep('qrcode')}>
                    ← 前往第 2 步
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
                          纯后端通道的 <Mono>check_qrconnect</Mono> 会被风控拦成{' '}
                          <Mono>4031</Mono>，所以手机确认了界面也收不到 —— 这是预期行为，
                          请切「浏览器通道」。
                        </>
                      ) : (
                        <>
                          若手机端显示「请在 APP 内完成验证」，那是{' '}
                          <Mono>2046</Mono> 风控二次验证，需要走「交互式登录」。
                          若手机端正常但这里一直没变，试着重新{t('qr.gen')}。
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
                            查看入库核验结果 →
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
              title="入库核验完成"
              subtitle="确认扫码登录用户的 UID、Cookie 数量与账号库写入结果"
            />

            {!isConfirmed ? (
              <div className="simple-guide-box" role="status">
                <div className="simple-guide-text">
                  <span className="simple-guide-icon">⏳</span>
                  <div>
                    <strong className="simple-guide-title">
                      {flowMode === 'custom' ? '自定义模式前置提醒：尚未完成手机端扫码确认' : '等待扫码确认'}
                    </strong>
                    <div>请先完成二维码生成并在抖音 APP 中点击确认登录，入库核验结果将自动展示于此。</div>
                  </div>
                </div>
                <div className="simple-guide-action">
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => setStep(scanUnlocked ? 'scan' : 'qrcode')}
                  >
                    {scanUnlocked ? '← 返回第 3 步扫码确认' : '← 前往第 2 步生成二维码'}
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
                title={!isConfirmed ? '请先在抖音 APP 扫码并确认登录' : undefined}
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