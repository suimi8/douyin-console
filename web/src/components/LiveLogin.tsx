import { useEffect, useRef, useState } from 'react'
import { api, useAction } from '../api'
import { Badge, Button, Card, ErrorBox, Field, Input, Mono, Toggle } from './ui'
import { t, useLang } from '../i18n'

/**
 * 交互式登录卡片 —— 撞风控 (error_code=2046 / 4031) 时的兜底通道。
 *
 * 端点 (console/api.py):
 *   POST /api/auth/live/start   {timeout, reset_profile, label, cdp_port}
 *   GET  /api/auth/live/status  ?key=...   —— 前端 2.5s 轮询, 带页面截图
 *   POST /api/auth/live/cancel  {key}
 *
 * 为什么需要它 (2026-10-18 实测):
 *
 *   扫码登录走到「手机确认」那一步时, 服务端可能回 `error_code=2046`:
 *   「为保障账号安全，请前往抖音APP完成验证后再进行登录」。
 *
 *   这**不是**「必须用 APP」。官方 SDK (`out/acrawler/f_00631d_raw.js`) 里:
 *
 *       _ = n.sms_code_key;
 *       y = 2046===h && _ ? {sms_code_key:_, sms_code_key_not_mix:1} : void 0;
 *       sliderView.show({verifyData:d}).then(r =>
 *           this.request({...u, params:{...u.params, isResend:true}, data:n}))
 *
 *   也就是弹 `rc-verifycenter` 的验证 UI (**短信验证码** 或滑块),
 *   通过后把 `sms_code_key` + `isResend=true` 拼回**原请求**重发。
 *
 *   逆向验证中心性价比极低, 且每一步都在对抗真实风控 ——
 *   **让官方页面自己跑这套逻辑**最稳。所以本组件起一个**可见**浏览器,
 *   打开真实登录页, 用户在上面完成扫码 + 任何验证, 后端只负责:
 *   轮询 cookie → 检测到 sessionid → 落库。
 *
 * profile 是**持久**的 (TEMP/dy-live-login): 同一次验证通过后, 里面的
 * ttwid / msToken / __ac_nonce 都算「已验证设备」, 后续登录不再触发 2046。
 *
 * 凭据: cookie 只在后端内存里流转并直接落进账号库, 前端全程不接触明文;
 * 截图可能含头像/昵称, 只在本机内存, 不落 localStorage。
 */

interface LiveSnapshot {
  key: string
  status: string
  ok?: boolean
  message?: string
  error?: string
  browser?: string
  screenshot_b64?: string
  saw_verify?: boolean
  cookie_count?: number
  account_id?: string
  label?: string
}

function getStatusText(status: string): string {
  switch (status) {
    case 'starting': return t('liveStd.k0048')
    case 'waiting': return t('liveStd.k0047')
    case 'verify': return t('liveStd.k0046')
    case 'confirmed': return t('liveStd.k0045')
    case 'expired': return t('liveStd.k0044')
    case 'error': return t('liveStd.k0043')
    case 'unknown': return t('liveStd.k0042')
    default: return status
  }
}

const STATUS_TONE: Record<string, 'ok' | 'warn' | 'bad' | 'neutral'> = {
  starting: 'neutral',
  waiting: 'neutral',
  verify: 'warn',
  confirmed: 'ok',
  expired: 'warn',
  error: 'bad',
  unknown: 'neutral',
}

export default function LiveLogin(props: { onImported?: () => void }) {
  useLang()
  const [key, setKey] = useState('')
  const [snap, setSnap] = useState<LiveSnapshot | null>(null)
  const [timeout, setTimeoutSec] = useState(300)
  const [resetProfile, setResetProfile] = useState(false)
  const [label, setLabel] = useState('')
  const [tick, setTick] = useState(0)
  const [pollErr, setPollErr] = useState<string | null>(null)
  const timer = useRef<number | null>(null)

  const start = useAction(async (body: Record<string, unknown>) => {
    const r = await api.post<{ key: string }>('/api/auth/live/start', body)
    return r
  })
  const cancel = useAction(async (k: string) =>
    api.post<{ cancelled: boolean }>('/api/auth/live/cancel', { key: k })
  )

  // 定时轮询
  useEffect(() => {
    if (timer.current) {
      window.clearInterval(timer.current)
      timer.current = null
    }
    if (!key) return
    timer.current = window.setInterval(() => setTick((n) => n + 1), 2500)
    return () => {
      if (timer.current) window.clearInterval(timer.current)
      timer.current = null
    }
  }, [key])
  useEffect(() => {
    if (!key || tick === 0) return
    let alive = true
    void api
      .get<LiveSnapshot>(`/api/auth/live/status?key=${encodeURIComponent(key)}`)
      .then((s) => {
        if (!alive) return
        setSnap(s)
        setPollErr(null)
        if (s.status === 'confirmed' || s.status === 'error') {
          if (s.status === 'confirmed') props.onImported?.()
        }
      })
      .catch((e: Error) => {
        if (alive) setPollErr(e.message)
      })
    return () => {
      alive = false
    }
  }, [key, tick])

  const finished = snap?.status === 'confirmed' || snap?.status === 'expired'
  const busy = Boolean(key) && !finished && snap?.status !== 'error'
  const shot = snap?.screenshot_b64

  function reset() {
    setKey('')
    setSnap(null)
    setTick(0)
    setPollErr(null)
  }

  return (
    <Card
      title={t('live.login.title')}
      subtitle={t('liveStd.k0041')}
      actions={
        <>
          {busy ? (
            <Button
              size="sm"
              kind="ghost"
              onClick={() => {
                void cancel.run(key)
                reset()
              }}
            >
              {t('liveStd.k0017')}
            </Button>
          ) : null}
          <Button
            size="sm"
            kind="primary"
            busy={start.busy}
            onClick={() => {
              start.clear()
              setPollErr(null)
              void start
                .run({
                  timeout,
                  reset_profile: resetProfile,
                  label: label.trim(),
                })
                .then((r) => {
                  if (!r) return
                  setKey(r.key)
                  setSnap(null)
                  setTick(0)
                })
            }}
          >
            {finished ? t('live.login.again') : t('live.login.start')}
          </Button>
        </>
      }
    >
      <div className="muted hint" style={{ marginBottom: 10 }}>
        {t('llogin.desc')}
      </div>

      <div className="row" style={{ gap: 12, flexWrap: 'wrap' }}>
        <Field label={t('llogin.timeout')}>
          <Input
            type="number"
            value={String(timeout)}
            onChange={(v) => setTimeoutSec(Number(v) || 300)}
          />
        </Field>
        <Field label={t('llogin.note')}>
          <Input
            value={label}
            placeholder={t('llogin.notePh')}
            onChange={setLabel}
          />
        </Field>
        <Toggle
          checked={resetProfile}
          onChange={setResetProfile}
          label={t('llogin.resetProfile')}
          hint={t('llogin.resetProfileHint')}
        />
      </div>

      {start.error ? (
        <div style={{ marginTop: 10 }}>
          <ErrorBox error={start.error} onRetry={start.clear} />
        </div>
      ) : null}

      {pollErr ? (
        <div className="errbox" role="alert" style={{ marginTop: 10 }}>
          <div className="errbox-hd">
            <strong>{t('llogin.pollFailed')}</strong>
          </div>
          <div>{pollErr} {t('llogin.pollFailedTail')}</div>
        </div>
      ) : null}

      {snap ? (
        <div style={{ marginTop: 12 }}>
          <div className="row" style={{ gap: 8, marginBottom: 8 }}>
            <Badge tone={STATUS_TONE[snap.status] ?? 'neutral'}>
              {getStatusText(snap.status)}
            </Badge>
            {snap.browser ? <Badge tone="neutral">{snap.browser}</Badge> : null}
            {snap.saw_verify ? (
              <Badge tone="warn">{t('llogin.sawVerify')}</Badge>
            ) : null}
            {snap.cookie_count ? (
              <Badge tone="ok">{t('llogin.cookieCount', { n: snap.cookie_count })}</Badge>
            ) : null}
          </div>

          {snap.message ? (
            <div className="muted hint" style={{ marginBottom: 8 }}>
              {snap.message}
            </div>
          ) : null}

          {shot ? (
            <details open={snap.status === 'verify'}>
              <summary className="muted hint" style={{ cursor: 'pointer' }}>
                {t('llogin.preview')}
              </summary>
              <img
                src={`data:image/jpeg;base64,${shot}`}
                alt={t('llogin.previewAlt')}
                style={{
                  width: '100%',
                  maxWidth: 860,
                  marginTop: 8,
                  borderRadius: 8,
                  border: '1px solid var(--border)',
                }}
              />
            </details>
          ) : null}

          {snap.account_id ? (
            <div className="muted hint" style={{ marginTop: 8 }}>
              {t('llogin.stored')} <Mono>{snap.account_id}</Mono>
              {snap.label ? ` · ${snap.label}` : ''}
            </div>
          ) : null}

          {finished || snap.status === 'error' ? (
            <div className="row" style={{ gap: 8, marginTop: 10 }}>
              <Button size="sm" kind="ghost" onClick={reset}>
                {t('liveStd.k0040')}
              </Button>
            </div>
          ) : null}
        </div>
      ) : busy ? (
        <div className="muted hint" style={{ marginTop: 10 }}>
          {t('liveStd.k0039')}
        </div>
      ) : null}
    </Card>
  )
}
