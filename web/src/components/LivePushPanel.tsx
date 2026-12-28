/**
 * 直播直推面板：读直播伴侣推流地址 → ffmpeg 抓「鲸鱼娘推流画面」→ 直推抖音。
 * 所有参数收纳在本面板内；地址与 sign 只在本机渲染，不落 localStorage。
 */
import { useEffect, useState } from 'react'
import { api } from '../api'
import { t, useLang } from '../i18n'
import { Button, Field, Input, Modal } from './ui'
import LiveCastPanel from './LiveCastPanel'

type Target = {
  ok?: boolean
  source?: string
  living?: boolean
  expired?: boolean
  status?: string
  title?: string
  room_id?: string
  expire_at?: number | null
  masked?: string
  error?: string
  ffmpeg?: string
}

type PushStatus = {
  running?: boolean
  status?: string
  error?: string
  audio?: string
  fps?: string
  bitrate?: string
  uptime_s?: number
  tail?: string[]
}

type OneClickStep = { name: string; ok: boolean; detail?: string }

type OneClickResult = {
  ok?: boolean
  already?: boolean
  steps?: OneClickStep[]
  error?: string
  hint?: string
  status?: PushStatus
  target?: Target
}

/** 一键开播步骤名 → i18n 键（不做动态拼接，保证静态审计可判定）。 */
const STEP_KEY: Record<string, string> = {
  target: 'live.push.oneclick.step_target',
  window: 'live.push.oneclick.step_window',
  geometry: 'live.push.oneclick.step_geometry',
  push: 'live.push.oneclick.step_push',
  verify: 'live.push.oneclick.step_verify',
}

/** 后端错误码 → 可操作提示。 */
function explain(res: OneClickResult): string {
  if (res.hint === 'duplicate') return t('live.push.oneclick.duplicate')
  const code = res.error || ''
  if (code === 'no_push_url' || code === 'room_not_living') return t('live.push.oneclick.need_live')
  if (code === 'push_url_expired') return t('live.push.expired')
  if (code === 'cast_window_failed' || code === 'cast_window_unavailable') {
    return t('live.push.oneclick.window_failed')
  }
  return code || t('live.push.failed')
}

const AUDIO_OFF = '__off__'
const AUDIO_AUTO = '__auto__'

/** 房间状态 → i18n 键（不做动态拼接，保证 i18n 审计可静态判定）。 */
const STATE_KEY: Record<string, string> = {
  living: 'live.push.state_living',
  prepare: 'live.push.state_prepare',
  pause: 'live.push.state_pause',
  finished: 'live.push.state_finished',
}
const PUSH_STATUS_KEY: Record<string, string> = {
  idle: 'pageUi.livePush.status.idle',
  starting: 'pageUi.livePush.status.starting',
  running: 'pageUi.livePush.status.running',
  stopping: 'pageUi.livePush.status.stopping',
  error: 'pageUi.livePush.status.error',
}

function pushStatusLabel(status?: string): string {
  const value = status || 'idle'
  return PUSH_STATUS_KEY[value] ? t(PUSH_STATUS_KEY[value]) : value
}

function clock(ts?: number | null): string {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const p = (n: number): string => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export default function LivePushPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
  useLang()
  const [target, setTarget] = useState<Target | null>(null)
  const [devices, setDevices] = useState<string[]>([])
  const [st, setSt] = useState<PushStatus | null>(null)
  const [windowTitle, setWindowTitle] = useState(t('liveStd.k0015'))
  const [audio, setAudio] = useState(AUDIO_AUTO)
  const [bitrate, setBitrate] = useState('4000')
  const [fps, setFps] = useState('30')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [oneBusy, setOneBusy] = useState(false)
  const [oneResult, setOneResult] = useState<OneClickResult | null>(null)

  const oneClick = (): void => {
    setOneBusy(true)
    setOneResult(null)
    void api
      .post<OneClickResult>('/api/live_push/oneclick', {
        window_title: windowTitle.trim() || t('liveStd.k0015'),
        audio_device: audio === AUDIO_AUTO ? null : audio === AUDIO_OFF ? '' : audio,
        bitrate_kbps: Number(bitrate) || 4000,
        fps: Number(fps) || 30,
        dry_run: false,
      })
      .then((r) => { setOneResult(r); if (r.status) setSt(r.status); load() })
      .catch((e: unknown) => setOneResult({ ok: false, error: String((e as Error)?.message || e) }))
      .finally(() => setOneBusy(false))
  }

  const load = (): void => {
    void api.get<Target>('/api/live_push/url').then(setTarget).catch(() => undefined)
    void api.get<{ devices?: string[] }>('/api/live_push/devices')
      .then((d) => setDevices(Array.isArray(d.devices) ? d.devices : []))
      .catch(() => undefined)
    void api.get<PushStatus>('/api/live_push/status').then(setSt).catch(() => undefined)
  }

  useEffect(() => {
    if (!open) return
    load()
    let alive = true
    let timer: number | null = null
    const tick = (): void => {
      if (!alive) return
      void api.get<PushStatus>('/api/live_push/status')
        .then((s) => { if (alive) setSt(s) })
        .catch(() => undefined)
        .finally(() => { if (alive) timer = window.setTimeout(tick, 2000) })
    }
    timer = window.setTimeout(tick, 2000)
    return () => { alive = false; if (timer !== null) window.clearTimeout(timer) }
  }, [open])

  const start = (): void => {
    if (!target?.ok) { setMsg(target?.error || t('live.push.need_url')); return }
    if (target.expired) { setMsg(t('live.push.expired')); return }
    setBusy(true)
    setMsg('')
    void api
      .post<{ ok?: boolean; error?: string }>('/api/live_push/start', {
        window_title: windowTitle.trim() || t('liveStd.k0015'),
        audio_device: audio === AUDIO_AUTO ? null : audio === AUDIO_OFF ? '' : audio,
        bitrate_kbps: Number(bitrate) || 4000,
        fps: Number(fps) || 30,
        dry_run: false,
      })
      .then((r) => setMsg(r.ok ? t('live.push.started') : r.error || t('live.push.failed')))
      .catch((e: unknown) => setMsg(String((e as Error)?.message || e)))
      .finally(() => setBusy(false))
  }

  const stop = (): void => {
    setBusy(true)
    void api
      .post<{ ok?: boolean }>('/api/live_push/stop', {})
      .then(() => setMsg(t('live.push.stopped')))
      .catch((e: unknown) => setMsg(String((e as Error)?.message || e)))
      .finally(() => setBusy(false))
  }

  const virtualFound = devices.some((d) => /virtual|cable|stereo|\u7acb\u4f53\u58f0|\u6df7\u97f3|what u hear/i.test(d))
  const audioWarn = audio === AUDIO_OFF || (audio === AUDIO_AUTO && !virtualFound)

  return (
    <Modal open={open} title={t('live.push.title')} onClose={onClose} width={620}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="muted" style={{ fontSize: 12, lineHeight: 1.6 }}>
          {target?.ok ? (
            <>
              <div>
                <b>{target.living ? t('live.push.state_living') : t(STATE_KEY[target.status || ''] || 'live.push.state_unknown')}</b>
                {' · '}
                {target.title || '—'}
                {' · '}
                {t('live.push.expire')}: {clock(target.expire_at)}
              </div>
              <div style={{ wordBreak: 'break-all' }}>{target.masked}</div>
            </>
          ) : (
            <div>{t('live.push.need_url')}{target?.error ? `（${target.error}）` : ''}</div>
          )}
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
          <Field label={t('live.push.window')}>
            <Input value={windowTitle} onChange={setWindowTitle} />
          </Field>
          <Field label={t('live.push.audio')}>
            <select className="inp" value={audio} onChange={(e) => setAudio(e.target.value)}>
              <option value={AUDIO_AUTO}>{t('live.push.audio_auto')}</option>
              <option value={AUDIO_OFF}>{t('live.push.audio_off')}</option>
              {devices.map((d) => <option key={d} value={d}>{d}</option>)}
            </select>
          </Field>
          <Field label={t('live.push.bitrate')}>
            <Input value={bitrate} onChange={setBitrate} />
          </Field>
          <Field label={t('live.push.fps')}>
            <Input value={fps} onChange={setFps} />
          </Field>
        </div>

        {audioWarn ? (
          <div className="muted" style={{ fontSize: 12, color: 'var(--warn, #b58900)' }}>
            {t('live.push.audio_warn')}
          </div>
        ) : null}

        <div className="muted" style={{ fontSize: 12 }}>
          {t('live.push.status')}: {st?.running ? `${pushStatusLabel(st.status)} · ${st.fps || '—'} fps · ${st.bitrate || '—'} · ${st.uptime_s || 0}s` : pushStatusLabel(st?.status)}
          {st?.error ? ` · ${st.error}` : ''}
        </div>
        {msg ? <div style={{ fontSize: 12 }}>{msg}</div> : null}

        <section
          style={{
            border: '1px solid var(--line, #2a2f3a)',
            borderRadius: 8,
            padding: 10,
            display: 'flex',
            flexDirection: 'column',
            gap: 8,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <Button
              kind="primary"
              busy={oneBusy}
              disabled={Boolean(st?.running) || oneBusy}
              onClick={oneClick}
            >
              {t('live.push.oneclick')}
            </Button>
            <span className="muted" style={{ fontSize: 11, flex: 1 }}>
              {t('live.push.oneclick_hint')}
            </span>
          </div>
          {oneBusy ? (
            <div className="muted" style={{ fontSize: 12 }}>{t('live.push.oneclick_running')}</div>
          ) : null}
          {oneResult ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
              {(oneResult.steps || []).map((s) => (
                <div key={s.name} style={{ color: s.ok ? 'var(--ok, #3fb950)' : 'var(--err, #f85149)' }}>
                  {s.ok ? '✓' : '✗'} {t(STEP_KEY[s.name] || s.name)}
                  {s.detail ? ` · ${s.detail}` : ''}
                </div>
              ))}
              <div style={{ color: oneResult.ok ? 'var(--ok, #3fb950)' : 'var(--err, #f85149)' }}>
                {oneResult.ok ? t('live.push.oneclick_done') : explain(oneResult)}
              </div>
            </div>
          ) : null}
        </section>

        <div style={{ display: 'flex', gap: 8 }}>
          <Button kind="primary" busy={busy} disabled={Boolean(st?.running)} onClick={start}>
            {t('live.push.start')}
          </Button>
          <Button kind="ghost" busy={busy} disabled={!st?.running} onClick={stop}>
            {t('live.push.stop')}
          </Button>
          <Button kind="ghost" onClick={load}>{t('live.push.refresh')}</Button>
        </div>

        <LiveCastPanel open={open} />
      </div>
    </Modal>
  )
}