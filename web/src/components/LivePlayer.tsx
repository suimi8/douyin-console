import { t, useLang } from '../i18n'
// 多直播间播放器：FLV (mpegts.js) 优先，HLS (hls.js) 兜底。
//
// 为什么不用 <video src=flv>：Chrome 不原生播 FLV/HLS，必须走 MSE。
// 拉流地址由 /api/live/play_url 现取（带 sign），报错时 force=1 重新取。
import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react'
import { api } from '../api'

type PlayInfo = {
  ok?: boolean
  live?: boolean
  status?: number | null
  anchor?: string
  quality?: string
  flv?: string
  hls?: string
  error?: string
}

type Attached = { destroy: () => void }

export type LivePlayerHandle = {
  /** 立即静音/解除（同帧写入 video 元素，供父页主音源联动）。 */
  setMuted: (next: boolean) => void
}

type LivePlayerProps = {
  roomId: string
  accountId?: string
  quality?: string
  muted?: boolean
  maxHeight?: number
  /** 主音源强制静音（只读）：为真时按钮禁用，点击不得解除。 */
  forceMuted?: boolean
}

const LivePlayer = forwardRef<LivePlayerHandle, LivePlayerProps>(function LivePlayer(props, ref) {
  useLang()
  const { roomId, accountId, quality, muted = false, maxHeight, forceMuted = false } = props
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const attachedRef = useRef<Attached | null>(null)
  const retryRef = useRef<number | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [state, setState] = useState<'loading' | 'playing' | 'error'>('loading')
  const [err, setErr] = useState('')
  const [unmuted, setUnmuted] = useState(false)
  const [info, setInfo] = useState<PlayInfo | null>(null)

  useEffect(() => {
    setAttempt(0)
  }, [roomId])

  useEffect(() => {
    let cancelled = false
    const teardown = () => {
      const cur = attachedRef.current
      attachedRef.current = null
      try {
        cur?.destroy()
      } catch {
        /* 忽略 */
      }
      const v = videoRef.current
      if (v) {
        try {
          v.pause()
        } catch {
          /* 忽略 */
        }
        v.removeAttribute('src')
        try {
          v.load()
        } catch {
          /* 忽略 */
        }
      }
    }
    const scheduleRetry = (msg: string) => {
      if (cancelled) return
      setErr(msg)
      setState('error')
      if (attempt >= 6) return
      retryRef.current = window.setTimeout(() => setAttempt((n) => n + 1), 3000)
    }
    const attach = async (r: PlayInfo) => {
      const video = videoRef.current
      if (!video) return
      teardown()
      if (r.flv) {
        const mod = await import('mpegts.js')
        const mpegts = mod.default
        const features = mpegts.getFeatureList()
        if (!features.mseLivePlayback) throw new Error(t('liveStd.k0078'))
        const player = mpegts.createPlayer(
          { type: 'flv', isLive: true, url: r.flv },
          {
            enableStashBuffer: false,
            liveBufferLatencyChasing: true,
            lazyLoad: false,
            autoCleanupSourceBuffer: true,
          } as never,
        )
        player.on(mpegts.Events.ERROR, (_t: string, detail: string) => {
          scheduleRetry(t('liveStd.k0077') + String(detail || 'unknown'))
        })
        player.attachMediaElement(video)
        player.load()
        attachedRef.current = {
          destroy: () => {
            try {
              player.pause()
              player.unload()
              player.detachMediaElement()
              player.destroy()
            } catch {
              /* 忽略 */
            }
          },
        }
        await video.play().catch(() => undefined)
        return
      }
      if (r.hls) {
        const mod = await import('hls.js')
        const Hls = mod.default
        if (Hls.isSupported()) {
          const hls = new Hls({ lowLatencyMode: true, liveSyncDurationCount: 2 })
          hls.on(Hls.Events.ERROR, (_evt: string, data: { fatal?: boolean; details?: string }) => {
            if (data?.fatal) scheduleRetry(t('liveStd.k0076') + String(data.details || 'unknown'))
          })
          hls.loadSource(r.hls)
          hls.attachMedia(video)
          attachedRef.current = {
            destroy: () => {
              try {
                hls.destroy()
              } catch {
                /* 忽略 */
              }
            },
          }
          await video.play().catch(() => undefined)
          return
        }
        if (video.canPlayType('application/vnd.apple.mpegurl')) {
          video.src = r.hls
          await video.play().catch(() => undefined)
          attachedRef.current = { destroy: () => undefined }
          return
        }
        throw new Error(t('liveStd.k0075'))
      }
      throw new Error(t('liveStd.k0074'))
    }
    const load = async () => {
      setState('loading')
      setErr('')
      try {
        const r = await api.get<PlayInfo>('/api/live/play_url', {
          room_id: roomId,
          ...(accountId ? { account_id: accountId } : {}),
          ...(quality ? { quality } : {}),
          ...(attempt > 0 ? { force: 1 } : {}),
        })
        if (cancelled) return
        setInfo(r)
        if (!r.ok || (!r.flv && !r.hls)) {
          throw new Error(r.error || (r.live ? t('liveStd.k0073') : t('liveStd.k0072')))
        }
        await attach(r)
      } catch (e) {
        if (cancelled) return
        scheduleRetry((e as Error)?.message || String(e))
      }
    }
    void load()
    return () => {
      cancelled = true
      if (retryRef.current) {
        window.clearTimeout(retryRef.current)
        retryRef.current = null
      }
      teardown()
    }
  }, [roomId, accountId, quality, attempt])

  const quiet = forceMuted || muted || !unmuted

  /** 直接写 video 元素：主音源切换时同帧生效，无需等 React 重渲染。 */
  const setMuted = useCallback((next: boolean) => {
    const el = videoRef.current
    if (el) el.muted = next
  }, [])

  useImperativeHandle(ref, () => ({ setMuted }), [setMuted])

  useEffect(() => {
    const el = videoRef.current
    if (el) el.muted = quiet
  }, [quiet])

  const toggleSound = useCallback(() => {
    if (forceMuted) return
    setUnmuted((v) => !v)
  }, [forceMuted])

  return (
    <div
      style={{
        position: 'relative',
        width: '100%',
        background: '#000',
        borderRadius: 8,
        overflow: 'hidden',
        aspectRatio: '16 / 9',
        maxHeight: maxHeight ?? undefined,
      }}
    >
      <video
        ref={videoRef}
        playsInline
        autoPlay
        muted={quiet}
        style={{ width: '100%', height: '100%', objectFit: 'contain', display: 'block' }}
        onPlaying={() => setState('playing')}
        onEnded={() => setAttempt((n) => n + 1)}
        onClick={toggleSound}
      />
      <div
        style={{
          position: 'absolute',
          left: 6,
          top: 6,
          display: 'flex',
          gap: 6,
          alignItems: 'center',
          pointerEvents: 'none',
        }}
      >
        <span
          style={{
            fontSize: 10.5,
            padding: '1px 6px',
            borderRadius: 9,
            background: 'rgba(0,0,0,.55)',
            color: '#fff',
          }}
        >
          {state === 'playing'
            ? t('liveStd.k0071', { v0: info?.quality ? ' · ' + info.quality : '' })
            : state === 'loading'
              ? t('liveStd.k0070')
              : t('liveStd.k0063')}
        </span>
      </div>
      <button
        type="button"
        title={forceMuted ? t('liveStd.k0069') : quiet ? t('liveStd.k0068') : t('liveStd.k0067')}
        disabled={forceMuted}
        onClick={toggleSound}
        style={{
          position: 'absolute',
          right: 6,
          bottom: 6,
          border: 'none',
          borderRadius: 7,
          padding: '3px 8px',
          fontSize: 11,
          cursor: forceMuted ? 'not-allowed' : 'pointer',
          opacity: forceMuted ? 0.78 : 1,
          background: 'rgba(0,0,0,.6)',
          color: '#fff',
        }}
      >
        {forceMuted
          ? t('liveStd.k0066')
          : quiet
            ? t('liveStd.k0065')
            : t('liveStd.k0064')}
      </button>
      {state === 'error' ? (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            gap: 8,
            background: 'rgba(0,0,0,.72)',
            color: '#fff',
            fontSize: 11.5,
            padding: 10,
            textAlign: 'center',
          }}
        >
          <div>{err || t('liveStd.k0063')}</div>
          <button
            type="button"
            onClick={() => setAttempt((n) => n + 1)}
            style={{ padding: '3px 10px', borderRadius: 6, cursor: 'pointer' }}
          >
            {t('liveStd.k0062')}
          </button>
        </div>
      ) : null}
    </div>
  )
})

export default LivePlayer
