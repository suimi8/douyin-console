import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { t, useLang } from '../i18n'
import { safeExternalUrl } from '../lib/safeUrl'
import { Badge, Button, Card, ErrorBox, Input, Mono, Stack } from './ui'

interface Snap {
  key?: string
  status?: string
  message?: string
  qr_png_b64?: string
  user?: { user_id?: string; screen_name?: string; sec_user_id?: string }
  cookie_count?: number
  account_id?: string
  error_code?: number
  description?: string
  fallback_sms?: boolean
  risk_reason?: string
  error?: string
}

interface LoginNotice {
  key: string
  vars?: Record<string, string | number>
  detail?: string
}

function noticeText(notice: LoginNotice | null): string {
  if (!notice) return ''
  const label = t(notice.key, notice.vars)
  return notice.detail && notice.detail !== label ? `${label} · ${notice.detail}` : label
}

function statusLabel(status?: string): string {
  return t(`proto.status.${status || 'unknown'}`, undefined, t('proto.status.unknown'))
}

/** 账号页登录区：两张独立卡片（手机号登录为主、扫码登录为次）。 */
export default function ProtocolLogin(props: { onImported?: () => void }) {
  return (
    <Stack>
      <ProtocolSmsLogin onImported={props.onImported} />
      <ProtocolQrLogin onImported={props.onImported} />
    </Stack>
  )
}

/* ------------------------------------------------------------------ 手机号登录 */
export function ProtocolSmsLogin(props: { onImported?: () => void }) {
  useLang()
  const [mobile, setMobile] = useState('')
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<unknown>(null)
  const [msg, setMsg] = useState<LoginNotice | null>(null)
  const [key, setKey] = useState('')
  const [sent, setSent] = useState(false)
  // 2046 二次验证
  const [needVerify, setNeedVerify] = useState(false)
  const [verifyQr, setVerifyQr] = useState('')
  const [verifyStatus, setVerifyStatus] = useState('')
  const [smsSent, setSmsSent] = useState(false)
  // 官方验证通道（2046 第三条通道）
  const [officialUrl, setOfficialUrl] = useState('')
  const [officialStatus, setOfficialStatus] = useState('')
  const [officialMsg, setOfficialMsg] = useState('')

  const sendCode = async () => {
    if (!mobile.trim()) return
    setBusy(true); setErr(null)
    try {
      let k = key
      if (!k) {
        const r0 = await api.post<{ key: string }>('/api/auth/protocol/sms/start', {})
        k = String(r0.key || ''); setKey(k)
      }
      const r = await api.post<{ mobile?: string }>('/api/auth/protocol/sms/send',
        { key: k, mobile: mobile.trim() }, undefined, 120000)
      setSent(true)
      setMsg({ key: 'proto.sms_sent', vars: { mobile: r.mobile || mobile.trim() } })
    } catch (e) { setErr(e) } finally { setBusy(false) }
  }

  const finish = async (k: string, accountId?: string, warning?: string) => {
    // 桌面短信登录已在后端完成入库，account_id 为空说明保存失败，不能再
    // 提示"登录成功"（之前这里 catch 后静默忽略，导致账号没保存也显示成功）。
    if (accountId) {
      setMsg({ key: 'proto.sms_ok', detail: warning })
      props.onImported?.()
      return
    }
    try {
      await api.post(`/api/auth/protocol/import?key=${encodeURIComponent(k)}`, {})
      setMsg({ key: 'proto.sms_ok' })
      props.onImported?.()
    } catch (e) { setErr(e) }
  }

  const login = async () => {
    if (!key || !code.trim()) return
    setBusy(true); setErr(null)
    try {
      const r = await api.post<{
        ok?: boolean; need_mfa?: boolean; hint?: string; account_id?: string
        warning?: string; web_ready?: boolean
      }>(
        '/api/auth/protocol/sms/login',
        { key, mobile: mobile.trim(), code: code.trim() }, undefined, 120000)
      if (r && r.need_mfa) {
        setNeedVerify(true); setSmsSent(false); setVerifyQr(''); setCode('')
        setMsg({ key: 'proto.sms_need_mfa', detail: r.hint })
        return
      }
      await finish(key, r?.account_id, r?.warning)
    } catch (e) { setErr(e) } finally { setBusy(false) }
  }

  // --- 二次验证：原设备扫码（主）
  const verifyQrStart = async () => {
    if (!key) return
    setBusy(true); setErr(null); setVerifyStatus('')
    try {
      const r = await api.post<{ qr_png_b64?: string }>(
        '/api/auth/protocol/sms/verify/qr/start', { key }, undefined, 120000)
      setVerifyQr(String(r.qr_png_b64 || ''))
    } catch (e) { setErr(e) } finally { setBusy(false) }
  }

  const verifyQrPoll = async () => {
    if (!key || !verifyQr) return
    try {
      const r = await api.post<{ status?: string }>(
        '/api/auth/protocol/sms/verify/qr/poll', { key }, undefined, 60000)
      setVerifyStatus(r.status || 'unknown')
      if (r.status === 'confirmed') {
        const rr = await api.post<{ account_id?: string; warning?: string }>(
          '/api/auth/protocol/sms/retry', { key }, undefined, 120000)
        await finish(key, rr?.account_id, rr?.warning)
      }
    } catch (e) { setErr(e) }
  }

  // --- 二次验证：短信码（备）
  const mfaSend = async () => {
    if (!key) return
    setBusy(true); setErr(null)
    try {
      const r = await api.post<{ mobile?: string }>('/api/auth/protocol/sms/mfa/send', { key }, undefined, 120000)
      setSmsSent(true)
      setMsg({ key: 'proto.sms_sent', vars: { mobile: r.mobile || mobile.trim() } })
    } catch (e) { setErr(e) } finally { setBusy(false) }
  }

  const mfaVerify = async () => {
    if (!key || !code.trim()) return
    setBusy(true); setErr(null)
    try {
      const rr = await api.post<{ account_id?: string; warning?: string }>(
        '/api/auth/protocol/sms/mfa/verify', { key, code: code.trim() }, undefined, 120000)
      await finish(key, rr?.account_id, rr?.warning)
    } catch (e) { setErr(e) } finally { setBusy(false) }
  }

  // --- 二次验证：官方调度器（第三条通道）
  const officialStart = async () => {
    if (!key) return
    setBusy(true); setErr(null); setOfficialMsg('')
    try {
      const r = await api.post<{ url?: string }>(
        '/api/auth/protocol/sms/mfa/official/start', { key }, undefined, 120000)
      const url = safeExternalUrl(r.url) || ''
      setOfficialUrl(url); setOfficialStatus('pending')
      setOfficialMsg('proto.official_ready')
      if (url) window.open(url, '_blank', 'noopener,noreferrer')
    } catch (e) { setErr(e) } finally { setBusy(false) }
  }

  const officialPoll = async () => {
    if (!key) return
    try {
      const r = await api.post<{
        status?: string; account_id?: string; warning?: string
      }>('/api/auth/protocol/sms/mfa/official/poll', { key }, undefined, 60000)
      const status = String(r.status || '?')
      setOfficialStatus(status)
      setOfficialMsg('proto.official_status')
      if (status === 'success') await finish(key, r.account_id, r.warning)
    } catch (e) { setErr(e) }
  }

  const officialCancel = async () => {
    if (!key) return
    try { await api.post('/api/auth/protocol/sms/mfa/official/cancel', { key }) }
    catch { /* ignore */ }
    setOfficialStatus('cancelled')
    setOfficialMsg('')
  }

  // --- 二次验证：官方页面（兜底）
  const openLive = async () => {
    setBusy(true); setErr(null)
    try {
      await api.post('/api/auth/live/start', { timeout: 300, label: t('acctOps.proto.strongVerifyLabel') }, undefined, 60000)
      setMsg({ key: 'proto.open_live_hint' })
    } catch (e) { setErr(e) } finally { setBusy(false) }
  }

  return (
    <Card title={t('proto.sms_card_title')} subtitle={t('proto.sms_card_subtitle')}>
      <Stack>
        {err ? <ErrorBox error={err} /> : null}
        <div className="hstack">
          <Input value={mobile} onChange={setMobile} placeholder={t('proto.sms_mobile')} />
          <Button kind="primary" busy={busy} onClick={sendCode}>{t('proto.sms_send')}</Button>
        </div>
        {sent ? (
          <div className="hstack">
            <Input value={code} onChange={setCode} placeholder={t('proto.sms_code')} />
            <Button kind="primary" busy={busy} onClick={login}>{t('proto.sms_login')}</Button>
          </div>
        ) : null}
        {msg ? <div className="muted hint">{noticeText(msg)}</div> : null}

        {needVerify ? (
          <div className="errbox" role="status">
            <div className="errbox-hd"><strong>{t('proto.verify_title')}</strong></div>
            <div className="muted hint">{t('proto.sms_strong_only')}</div>
            {verifyQr ? (
              <div style={{ textAlign: 'center', margin: '12px auto' }}>
                <img src={verifyQr} alt={t('proto.verify_qr_alt')}
                     style={{ width: 200, height: 200, maxWidth: 200, maxHeight: 200, objectFit: 'contain', background: '#fff', padding: 8, borderRadius: 8, margin: '0 auto', display: 'block' }} />
                <div className="muted hint" style={{ marginTop: 8 }}>
                  {verifyStatus ? t('proto.verify_qr_status', { status: statusLabel(verifyStatus) }) : t('proto.verify_qr_hint')}
                </div>
                <div className="hstack" style={{ justifyContent: 'center', marginTop: 10 }}>
                  <Button kind="primary" size="sm" busy={busy} onClick={verifyQrPoll}>{t('proto.verify_qr_poll')}</Button>
                  <Button kind="ghost" size="sm" busy={busy} onClick={verifyQrStart}>{t('proto.verify_qr_refresh')}</Button>
                </div>
              </div>
            ) : (
              <div className="hstack">
                <Button kind="primary" size="sm" busy={busy} onClick={officialStart}>{t('proto.official_start')}</Button>
                <Button kind="primary" size="sm" busy={busy} onClick={verifyQrStart}>{t('proto.verify_qr_get')}</Button>
                <Button kind="ghost" size="sm" busy={busy} onClick={mfaSend}>{t('proto.sms_mfa_send')}</Button>
                <Button kind="ghost" size="sm" busy={busy} onClick={openLive}>{t('proto.open_live')}</Button>
              </div>
            )}
            {officialStatus ? (
              <div className="hstack" style={{ flexWrap: 'wrap' }}>
                <Badge tone={officialStatus === 'success' ? 'ok'
                  : officialStatus === 'failed' || officialStatus === 'expired' ? 'bad' : 'neutral'}>
                  {statusLabel(officialStatus)}
                </Badge>
                <span className="muted hint">{officialMsg ? t(officialMsg, { status: statusLabel(officialStatus) }) : ''}</span>
                <Button kind="ghost" size="sm" busy={busy} onClick={officialPoll}>{t('proto.official_poll')}</Button>
                {safeExternalUrl(officialUrl) ? (
                  <Button kind="ghost" size="sm"
                          onClick={() => {
                            const safe = safeExternalUrl(officialUrl)
                            if (safe) window.open(safe, '_blank', 'noopener,noreferrer')
                          }}>
                    {t('proto.official_reopen')}
                  </Button>
                ) : null}
                <Button kind="ghost" size="sm" onClick={officialCancel}>{t('proto.official_cancel')}</Button>
              </div>
            ) : null}
            {smsSent ? (
              <div className="hstack">
                <Input value={code} onChange={setCode} placeholder={t('proto.sms_code')} />
                <Button kind="primary" size="sm" busy={busy} onClick={mfaVerify}>{t('proto.sms_mfa_verify')}</Button>
              </div>
            ) : null}
          </div>
        ) : null}
      </Stack>
    </Card>
  )
}

/* -------------------------------------------------------------------- 扫码登录 */
export function ProtocolQrLogin(props: { onImported?: () => void }) {
  useLang()
  const [key, setKey] = useState('')
  const [snap, setSnap] = useState<Snap | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<unknown>(null)
  const [nudgeBusy, setNudgeBusy] = useState(false)
  const importedRef = useRef('')
  const timerRef = useRef<number | null>(null)

  useEffect(() => {
    if (!key) return
    let stop = false
    const stopTimer = () => {
      if (timerRef.current !== null) { window.clearInterval(timerRef.current); timerRef.current = null }
    }
    const tick = async () => {
      try {
        const r = await api.get<Snap>(`/api/auth/protocol/status?key=${encodeURIComponent(key)}`)
        if (stop) return
        setSnap(r)
        if (r.status === 'error' || r.status === 'expired' || r.status === 'lost' || r.status === 'risk') stopTimer()
        if (r.status === 'confirmed' && r.key && importedRef.current !== r.key) {
          importedRef.current = r.key
          try {
            await api.post(`/api/auth/protocol/import?key=${encodeURIComponent(r.key)}`, {})
            props.onImported?.()
            stopTimer()
          } catch (e) { if (!stop) importedRef.current = ''; setErr(e) }
        }
      } catch (e) { if (!stop) setErr(e) }
    }
    void tick()
    timerRef.current = window.setInterval(tick, 2000)
    return () => { stop = true; stopTimer() }
  }, [key, props])

  const start = async () => {
    setBusy(true); setErr(null); setSnap(null); setKey(''); importedRef.current = ''
    try {
      const r = await api.post<Snap>('/api/auth/protocol/start', {})
      setSnap(r); setKey(String(r.key || ''))
    } catch (e) { setErr(e) } finally { setBusy(false) }
  }
  const cancel = async () => {
    if (key) { try { await api.post('/api/auth/protocol/cancel', { key }) } catch { /* ignore */ } }
    setKey(''); setSnap(null); setErr(null)
  }
  const nudge = async () => {
    if (!key) return
    setNudgeBusy(true)
    try { await api.post(`/api/auth/protocol/nudge?key=${encodeURIComponent(key)}`, {}) }
    catch (e) { setErr(e) } finally { setNudgeBusy(false) }
  }

  return (
    <Card title={t('proto.qr_card_title')} subtitle={t('proto.qr_card_subtitle')}
          actions={key ? <Button size="sm" kind="ghost" onClick={cancel}>{t('proto.close')}</Button> : null}>
      <Stack>
        {err ? <ErrorBox error={err} /> : null}
        {!key ? (
          <Button kind="primary" busy={busy} onClick={start}>{t('proto.start')}</Button>
        ) : (
          <Stack>
            <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
              <Badge tone={snap?.status === 'confirmed' ? 'ok' : 'neutral'}>{statusLabel(snap?.status || 'new')}</Badge>
              <span className="muted">{snap?.message || t('proto.waiting')}</span>
              {snap?.error_code ? <Badge tone="bad">ec={snap.error_code}</Badge> : null}
              {snap?.cookie_count ? <Badge tone="ok">{t('proto.cookies', { n: snap.cookie_count })}</Badge> : null}
            </div>
            {snap?.fallback_sms ? (
              <div className="errbox" role="status">
                <div className="errbox-hd"><strong>{t('proto.risk_title')}</strong></div>
                <div className="muted hint">{t('proto.risk_hint_qr')}</div>
              </div>
            ) : null}
            {snap?.qr_png_b64 ? (
              <div style={{ textAlign: 'center', margin: '12px auto' }}>
                <img src={snap.qr_png_b64} alt={t('proto.qr_alt')}
                     style={{ width: 200, height: 200, maxWidth: 200, maxHeight: 200, objectFit: 'contain', background: '#fff', padding: 8, borderRadius: 8, margin: '0 auto', display: 'block' }} />
                <div className="muted hint" style={{ marginTop: 8 }}>{t('proto.scan_hint')}</div>
                <div className="muted hint" style={{ fontSize: 12 }}>{t('proto.qr_ttl')}</div>
                <div style={{ marginTop: 8 }}>
                  <Button kind="primary" size="sm" busy={nudgeBusy} onClick={nudge}>{t('proto.nudge')}</Button>
                </div>
              </div>
            ) : null}
            {snap?.user?.screen_name ? <Mono>{snap.user.screen_name}</Mono> : null}
          </Stack>
        )}
      </Stack>
    </Card>
  )
}
