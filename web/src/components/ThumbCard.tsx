/**
 * 缩略窗在线播放 (R8 重构, 从 pages/Live.tsx 抽出): 
 * SSE /api/live/thumb/{rid}/frames 收 JPEG base64 帧换 <img>。
 *
 * R8 修复「像截图 / 不流畅 / 残帧」:
 *   · SSE 流到期限 (1800s) 或断线后**自动重连** (指数退避 1/2/4/8s,
 *     401 不重试) —— 以前流一断画面就永远停在最后一帧, 用户看到的就是
 *     一张静态截图;
 *   · 帧解码门控 (Image.decode): 只把**已成功解码**的帧提交给 <img>。
 *     Chrome screencast 偶发的截断/坏帧直接丢弃, 不会把半张残帧刷上屏;
 *     解码期间再来的帧只保留最新一条 (丢旧保新), 提交节奏 ≈ 后端 5fps;
 *   · 只替换 src 不会闪黑: <img> 在新 src 解码完成前继续画旧位图,
 *     所以永远保留上一帧, 无空窗;
 *   · 画框固定 16:9 + object-fit: contain —— 画面按比例完整放进框内,
 *     任何分辨率的帧都不拉伸变形, 首帧到达前后布局也不跳动
 *     (不挤压弹幕属于外层布局, 见 Live.tsx 责任代理)。
 */
import { useEffect, useRef, useState } from 'react'
import { api, getConsoleToken } from '../api'
import { t } from '../i18n'
import { Badge, Button } from './ui'

export type ThumbState = {
  running?: boolean
  frames?: number
  last_error?: string | null
  web_rid?: string | null
  quality?: number
  min_interval?: number
}

/** 把一帧 base64 解码成可安全上屏的 data URL; 坏帧抛错由调用方丢弃。 */
function decodeFrame(url: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const im = new Image()
    im.onload = () => resolve()
    im.onerror = () => reject(new Error('bad-frame'))
    im.src = url
  })
}

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

export default function ThumbCard(props: { rid: string; onClose: () => void }) {
  const { rid } = props
  const [st, setSt] = useState<ThumbState | null>(null)
  const [img, setImg] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [zoom, setZoom] = useState(false)
  const boxRef = useRef<HTMLDivElement | null>(null)
  const deadRef = useRef(false)
  const imgRef = useRef<string | null>(null)
  const pendingRef = useRef<string | null>(null)   // 待解码的 最新帧
  const decodingRef = useRef(false)

  const commit = (url: string) => {
    imgRef.current = url
    if (!deadRef.current) setImg(url)
  }

  /** 帧入口: 记最新帧; 上一帧还在解码时先挂起, 解码完再取 → 丢旧保新。 */
  const offerFrame = (b64: string) => {
    pendingRef.current = b64
    if (decodingRef.current) return
    void stepDecode()
  }

  const stepDecode = async () => {
    decodingRef.current = true
    try {
      while (!deadRef.current) {
        const b64 = pendingRef.current
        pendingRef.current = null
        if (!b64) break
        const url = 'data:image/jpeg;base64,' + b64
        try {
          await decodeFrame(url)
          if (deadRef.current) break
          commit(url)
          setErr(null)
        } catch {
          /* 坏/截断帧: 直接丢, 屏上保留上一帧 */
        }
      }
    } finally {
      decodingRef.current = false
    }
  }

  // 建立 SSE 帧流 (带 token 头的 fetch 长读实现; EventSource 无法带自定义头)。
  // R8: 到期/断流自动重连, 不再一次断流就冻结成截图。
  useEffect(() => {
    deadRef.current = false
    const run = async () => {
      let attempt = 0
      while (!deadRef.current) {
        const ctl = new AbortController()
        const token = getConsoleToken()
        try {
          const res = await fetch(
            `/api/live/thumb/${encodeURIComponent(rid)}/frames?seconds=1800`,
            { headers: token ? { 'X-Console-Token': token } : {}, signal: ctl.signal },
          )
          if (res.status === 401) {
            if (!deadRef.current) setErr('401 unauthorized')
            break
          }
          if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`)
          attempt = 0
          setErr(null)
          const reader = res.body.getReader()
          const dec = new TextDecoder()
          let buf = ''
          while (true) {
            const { value, done } = await reader.read()
            if (done) break
            buf += dec.decode(value, { stream: true })
            let idx = buf.indexOf('\n\n')
            while (idx >= 0) {
              const raw = buf.slice(0, idx)
              buf = buf.slice(idx + 2)
              const m = /data: (.*)/.exec(raw)
              if (m) {
                try {
                  const d = JSON.parse(m[1])
                  if (!deadRef.current && d.b64) offerFrame(String(d.b64))
                } catch { /* 忽略坏帧 */ }
              }
              idx = buf.indexOf('\n\n')
            }
          }
        } catch (e) {
          const en = (e as Error).name
          if (!deadRef.current && en !== 'AbortError') {
            setErr(String((e as Error).message || e))
          }
        }
        if (deadRef.current) break
        // 正常到期 (seconds=1800) / 网络闪断 → 退避重连
        attempt += 1
        if (!deadRef.current) await sleep(Math.min(8000, 1000 * 2 ** (attempt - 1)))
      }
    }
    void run()
    return () => {
      deadRef.current = true
      pendingRef.current = null
    }
  }, [rid])

  // 起流 + 轮询状态
  useEffect(() => {
    let dead = false
    void (async () => {
      try {
        const r = await api.post<ThumbState>(`/api/live/thumb/${encodeURIComponent(rid)}/start`)
        if (!dead) setSt(r)
      } catch (e) {
        if (!dead) setErr(String((e as Error).message || e))
      }
    })()
    const h = setInterval(() => {
      void (async () => {
        try {
          const r = await api.get<{ status?: ThumbState }>(`/api/live/thumb/${encodeURIComponent(rid)}/status`)
          if (!dead) setSt(r?.status ?? null)
        } catch { /* 状态失败不打断画面 */ }
      })()
    }, 10000)
    return () => {
      dead = true
      clearInterval(h)
      void api.post(`/api/live/thumb/${encodeURIComponent(rid)}/stop`).catch(() => {})
    }
  }, [rid])

  const fullscreen = async () => {
    const el = boxRef.current
    if (!el) return
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await el.requestFullscreen()
    } catch { /* 浏览器拒绝时静默 */ }
  }

  const zoomed = zoom ? (
    <div
      style={{
        position: 'fixed', inset: 0, zIndex: 999,
        background: 'rgba(0,0,0,.86)', display: 'grid', placeItems: 'center',
      }}
      onClick={() => setZoom(false)}
    >
      {img ? (
        <img
          src={img}
          alt=""
          style={{ maxWidth: '96vw', maxHeight: '92vh', objectFit: 'contain', borderRadius: 8 }}
        />
      ) : (
        <span style={{ color: '#fff' }}>{t('live.thumb.wait')}</span>
      )}
      <div style={{ position: 'fixed', top: 12, right: 16, display: 'flex', gap: 8 }}>
        <Button size="sm" kind="ghost" onClick={() => { void fullscreen() }}>
          {t('live.thumb.full')}
        </Button>
        <Button size="sm" kind="ghost" onClick={() => setZoom(false)}>
          ✕
        </Button>
      </div>
    </div>
  ) : null

  return (
    <div
      ref={boxRef}
      style={{
        flex: '0 0 auto',
        display: 'grid',
        rowGap: 4,
        padding: '6px 8px',
        borderBottom: '1px solid var(--line)',
      }}
    >
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12 }}>
        <strong>{t('live.thumb.btn')}</strong>
        <Badge tone={st?.running ? (img ? 'ok' : 'warn') : 'neutral'}>
          {st?.running ? (img ? `${st.frames ?? 0}F` : t('live.thumb.wait')) : 'OFF'}
        </Badge>
        <span style={{ flex: '1 1 auto' }} />
        <button
          style={{ fontSize: 11, color: 'var(--fg2)', background: 'none', border: 'none', cursor: 'pointer' }}
          onClick={props.onClose}
        >
          {t('live.lot.close')} ✕
        </button>
      </div>
      {zoomed /* 放大层仅展开时渲染 */}
      <div
        style={{
          position: 'relative',
          aspectRatio: '16 / 9',
          width: '100%',
          cursor: zoom ? 'default' : 'zoom-in',
          border: '1px solid var(--line)',
          borderRadius: 6,
          overflow: 'hidden',
          background: '#000',
        }}
        onClick={() => { if (img) setZoom(true) }}
      >
        {img ? (
          <img
            src={img}
            alt=""
            draggable={false}
            style={{
              position: 'absolute', inset: 0,
              width: '100%', height: '100%', objectFit: 'contain', display: 'block',
            }}
          />
        ) : (
          <span
            className="muted hint"
            style={{ position: 'absolute', inset: 0, display: 'grid', placeItems: 'center', fontSize: 11 }}
          >
            {err ? `${t('live.thumb.err')}: ${err}` : t('live.thumb.wait')}
          </span>
        )}
      </div>
      {err ? <span className="muted hint">{err}</span> : null}
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <Button size="sm" kind="ghost" onClick={() => void fullscreen()}>
          {t('live.thumb.zoom')} / {t('live.thumb.full')}
        </Button>
      </div>
    </div>
  )
}
