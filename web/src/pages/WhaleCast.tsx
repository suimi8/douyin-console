/**
 * 推流专用页（裸根渲染）：设计稿 1080×1920 固定画布 + 单一标量缩放。
 *
 * 页面不渲染任何控件：背景、纯净锁定、鼠标隐藏时长与画面重载全部由控制台
 * `/api/live_cast/*` 下发，本页只轮询读取，保证推出去的画面绝对干净。
 * 除 `probeWhaleHealth` 外只读轮询人气榜层状态（2 s，页面隐藏时停），
 * 榜单播报期间以同尺寸全屏层覆盖，结束后自动回切鲸鱼娘画面。
 */
import { useEffect, useRef, useState } from 'react'
import type { CSSProperties } from 'react'
import RankCastOverlay from '../components/RankCastOverlay'
import { t, useLang } from '../i18n'
import { CAST_POLL_MS, fetchRankCastStatus } from '../lib/rankCast'
import type { RankCastStatus } from '../lib/rankCast'
import { probeWhaleHealth, WHALE_IFRAME_URL } from '../lib/whaleBridge'
import type { WhaleHealth } from '../lib/whaleBridge'
import {
  BACKOFF_MS, BG_COLORS, DESIGN_H, DESIGN_W, FRAME_WAIT_MS, MANUAL_PROBE_MS,
  MAX_ATTEMPTS, PROBE_TIMEOUT_MS, RELOAD_MAX, RELOAD_MIN_MS, TIP_DELAY_MS, computeFit,
} from '../lib/castMode'
import type { CastFault, CastPhase, FitRect } from '../lib/castMode'
import { CAST_CONTROL_POLL_MS, DEFAULT_CONTROL, fetchCastControl } from '../lib/castControl'
import type { CastControl } from '../lib/castControl'

const BLOCKED_KEYS = [' ', 'arrowup', 'arrowdown', 'arrowleft', 'arrowright', 'pageup', 'pagedown']

/** 零滚动断言（design §2.5.4）：无垂直溢出、无横向溢出。 */
function noScroll(): boolean {
  const de = document.documentElement
  return de.scrollHeight === de.clientHeight && document.body.scrollWidth <= document.body.clientWidth
}

export default function WhaleCast() {
  const [lang] = useLang()
  const [control, setControl] = useState<CastControl>(DEFAULT_CONTROL)
  const [fit, setFit] = useState<FitRect>(() => computeFit(window.innerWidth, window.innerHeight))
  const [phase, setPhase] = useState<CastPhase>('probing')
  const [attempt, setAttempt] = useState(0)
  const [fault, setFault] = useState<CastFault | null>(null)
  const [tipVisible, setTipVisible] = useState(false)
  const [reloadSeq, setReloadSeq] = useState(0)
  const [cursorOn, setCursorOn] = useState(false)
  const [castData, setCastData] = useState<RankCastStatus | null>(null)

  const rootRef = useRef<HTMLDivElement | null>(null)
  const inflightRef = useRef<Promise<WhaleHealth> | null>(null)
  const seqRef = useRef(0)
  const attemptsRef = useRef(0)
  const lastOkAtRef = useRef(0)
  const blockedRef = useRef(false)
  const reloadAtRef = useRef(0)
  const reloadCountRef = useRef(0)
  const frameTimerRef = useRef<number | null>(null)
  const probeNowRef = useRef<() => void>(() => undefined)
  const frameLoadRef = useRef<() => void>(() => undefined)
  const lastControlReloadRef = useRef<number | null>(null)

  const controlRef = useRef(control)
  const fitRef = useRef(fit)
  controlRef.current = control
  fitRef.current = fit

  /** 文档标题：固定串（不含房间号/时间戳），卸载还原进入前的值。 */
  useEffect(() => {
    const prev = document.title
    document.title = t('cast.title')
    return () => { document.title = prev }
  }, [lang])

  /** 挂载期锁滚动，卸载恢复进入前的行内值。 */
  useEffect(() => {
    const de = document.documentElement
    const body = document.body
    const prevDe = de.style.overflow
    const prevBody = body.style.overflow
    de.style.overflow = 'hidden'
    body.style.overflow = 'hidden'
    return () => {
      de.style.overflow = prevDe
      body.style.overflow = prevBody
    }
  }, [])

  /** 视口重算：rAF 合并连续 resize，不取整、不读像素比。 */
  useEffect(() => {
    let raf = 0
    const apply = (): void => {
      if (raf) return
      raf = window.requestAnimationFrame(() => {
        raf = 0
        setFit(computeFit(window.innerWidth, window.innerHeight))
        if (!noScroll()) document.documentElement.style.overflow = 'hidden'
      })
    }
    apply()
    window.addEventListener('resize', apply)
    const ro = new ResizeObserver(apply)
    ro.observe(document.documentElement)
    return () => {
      window.removeEventListener('resize', apply)
      ro.disconnect()
      if (raf) window.cancelAnimationFrame(raf)
    }
  }, [])

  /** 画面控制：只读轮询后端状态，`reload_seq` 变化时重建 iframe。 */
  useEffect(() => {
    let alive = true
    let timer: number | null = null
    let ctl: AbortController | null = null

    const tick = (): void => {
      if (!alive) return
      if (document.hidden) {
        timer = window.setTimeout(tick, CAST_CONTROL_POLL_MS)
        return
      }
      ctl?.abort()
      ctl = new AbortController()
      void fetchCastControl(ctl.signal).then((next) => {
        if (!alive || !next) return
        setControl(next)
        if (lastControlReloadRef.current === null) {
          lastControlReloadRef.current = next.reload_seq
        } else if (next.reload_seq !== lastControlReloadRef.current) {
          lastControlReloadRef.current = next.reload_seq
          setReloadSeq((v) => v + 1)
        }
      }).finally(() => {
        if (alive) timer = window.setTimeout(tick, CAST_CONTROL_POLL_MS)
      })
    }
    void tick()
    return () => {
      alive = false
      ctl?.abort()
      if (timer !== null) window.clearTimeout(timer)
    }
  }, [])

  /** 探测控制器：四态、单飞、退避、唤醒、画面节流。 */
  useEffect(() => {
    let alive = true
    let frameLoaded = false
    let chain: number | null = null

    function clearChain(): void {
      if (chain === null) return
      window.clearTimeout(chain)
      chain = null
    }
    function schedule(ms: number, fn: () => void): void {
      clearChain()
      if (document.hidden) return
      chain = window.setTimeout(() => { chain = null; fn() }, ms)
    }
    function clearFrameTimer(): void {
      if (frameTimerRef.current === null) return
      window.clearTimeout(frameTimerRef.current)
      frameTimerRef.current = null
    }
    function probe(): Promise<WhaleHealth> {
      const cur = inflightRef.current
      if (cur) return cur
      const p = probeWhaleHealth(PROBE_TIMEOUT_MS)
      inflightRef.current = p
      void p.then(() => { if (inflightRef.current === p) inflightRef.current = null })
      return p
    }
    function armFrameTimer(): void {
      clearFrameTimer()
      if (frameLoaded) return
      frameTimerRef.current = window.setTimeout(() => {
        frameTimerRef.current = null
        if (!alive || frameLoaded) return
        const recent = Date.now() - lastOkAtRef.current <= MANUAL_PROBE_MS
        blockedRef.current = recent
        setFault(recent ? 'frame_blocked' : 'timeout')
        requestReload()
      }, FRAME_WAIT_MS)
    }
    function requestReload(): void {
      const now = Date.now()
      if (now - reloadAtRef.current < RELOAD_MIN_MS) return
      reloadAtRef.current = now
      reloadCountRef.current += 1
      if (reloadCountRef.current > RELOAD_MAX) { setPhase('manual'); return }
      frameLoaded = false
      setReloadSeq((v) => v + 1)
      armFrameTimer()
    }
    async function runTick(force: boolean): Promise<void> {
      if (!alive || (!force && document.hidden)) return
      const my = ++seqRef.current
      clearChain()
      const h = await probe()
      if (!alive || my !== seqRef.current) return
      if (h.ok) {
        attemptsRef.current = 0
        lastOkAtRef.current = Date.now()
        setAttempt(0); setPhase('ready')
        return
      }
      attemptsRef.current += 1
      const n = attemptsRef.current
      setAttempt(n)
      if (n >= MAX_ATTEMPTS) {
        setPhase('manual')
        schedule(MANUAL_PROBE_MS, () => { void runTick(false) })
        return
      }
      setPhase('retrying')
      schedule(BACKOFF_MS[Math.min(n - 1, BACKOFF_MS.length - 1)], () => { void runTick(false) })
    }
    function wake(): void {
      const stale = Date.now() - lastOkAtRef.current >= RELOAD_MIN_MS
      void runTick(true)
      if (stale || blockedRef.current) requestReload()
    }
    function onVisibility(): void {
      if (document.hidden) clearChain()
      else wake()
    }

    probeNowRef.current = () => { void runTick(true) }
    frameLoadRef.current = () => {
      frameLoaded = true
      clearFrameTimer()
      if (blockedRef.current) { blockedRef.current = false; setFault(null) }
    }
    armFrameTimer()
    void runTick(true)
    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('focus', wake)
    return () => {
      alive = false
      seqRef.current += 1
      clearChain()
      clearFrameTimer()
      document.removeEventListener('visibilitychange', onVisibility)
      window.removeEventListener('focus', wake)
    }
  }, [])

  /** 人气榜层：setTimeout 链轮询，页面隐藏时跳过请求但保留节拍。 */
  useEffect(() => {
    let alive = true
    let timer: number | null = null
    let ctl: AbortController | null = null

    const tick = (): void => {
      if (!alive) return
      if (document.hidden) {
        timer = window.setTimeout(tick, CAST_POLL_MS)
        return
      }
      ctl?.abort()
      ctl = new AbortController()
      void fetchRankCastStatus(ctl.signal).then((data) => {
        if (!alive || !data) return
        setCastData(data.active && data.rows.length > 0 ? data : null)
      }).finally(() => {
        if (alive) timer = window.setTimeout(tick, CAST_POLL_MS)
      })
    }
    void tick()
    return () => {
      alive = false
      ctl?.abort()
      if (timer !== null) window.clearTimeout(timer)
    }
  }, [])

  /** probing 延迟 300 ms 才显示文本；ready 且无故障时保持空。 */
  useEffect(() => {
    if (phase === 'ready' && fault === null) { setTipVisible(false); return }
    const timer = window.setTimeout(() => setTipVisible(true), TIP_DELAY_MS)
    return () => { window.clearTimeout(timer) }
  }, [phase, attempt, fault])

  /** 捕获友好：光标 / 选中 / 右键 / 滚轮 / 快捷键。 */
  useEffect(() => {
    const root = rootRef.current
    if (!root) return
    let idle: number | null = null

    const showCursor = (): void => {
      if (controlRef.current.lock_clean) { setCursorOn(false); return }
      setCursorOn(true)
      if (idle !== null) window.clearTimeout(idle)
      idle = window.setTimeout(() => {
        idle = null
        setCursorOn(false)
      }, Math.max(1, controlRef.current.idle_hide_sec) * 1000)
    }
    const onMove = (): void => showCursor()
    const onDown = (): void => showCursor()
    const onLeave = (): void => setCursorOn(false)
    const onCtx = (e: Event): void => e.preventDefault()
    const onSelect = (e: Event): void => e.preventDefault()
    const onDrag = (e: Event): void => e.preventDefault()
    const onWheel = (e: WheelEvent): void => {
      if (e.ctrlKey) e.preventDefault()
    }
    const onKey = (e: KeyboardEvent): void => {
      if (e.ctrlKey || e.metaKey || e.altKey) return
      const target = e.target
      if (target instanceof HTMLElement) {
        const tag = target.tagName
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable) return
      }
      const key = e.key.toLowerCase()
      if (BLOCKED_KEYS.includes(key)) e.preventDefault()
    }

    root.addEventListener('mousemove', onMove)
    root.addEventListener('mousedown', onDown)
    root.addEventListener('mouseleave', onLeave)
    root.addEventListener('contextmenu', onCtx)
    root.addEventListener('selectstart', onSelect)
    root.addEventListener('dragstart', onDrag)
    root.addEventListener('wheel', onWheel, { passive: false })
    document.addEventListener('keydown', onKey)
    return () => {
      root.removeEventListener('mousemove', onMove)
      root.removeEventListener('mousedown', onDown)
      root.removeEventListener('mouseleave', onLeave)
      root.removeEventListener('contextmenu', onCtx)
      root.removeEventListener('selectstart', onSelect)
      root.removeEventListener('dragstart', onDrag)
      root.removeEventListener('wheel', onWheel)
      document.removeEventListener('keydown', onKey)
      if (idle !== null) window.clearTimeout(idle)
    }
  }, [])

  /** 纯净锁定后立即隐藏光标，无需等空闲计时。 */
  useEffect(() => {
    if (control.lock_clean) setCursorOn(false)
  }, [control.lock_clean])

  const tipText =
    fault === 'frame_blocked' ? t('cast.fault.frame_blocked')
    : fault === 'timeout' ? t('cast.fault.timeout')
    : phase === 'ready' ? ''
    : phase === 'retrying' ? t('cast.phase.retrying', { n: attempt })
    : phase === 'manual' ? t('cast.phase.manual')
    : t('cast.phase.probing')
  const rootStyle = { '--cast-bg': BG_COLORS[control.bg] } as CSSProperties
  const stageStyle: CSSProperties = {
    width: DESIGN_W,
    height: DESIGN_H,
    transform: `translate(${fit.left}px, ${fit.top}px) scale(${fit.scale})`,
  }
  const cursorVisible = !control.lock_clean && cursorOn

  return (
    <div ref={rootRef} className="cast-root" data-bg={control.bg} data-cursor={cursorVisible ? 'visible' : 'hidden'} style={rootStyle}>
      <div className="cast-stage" style={stageStyle}>
        <iframe
          key={reloadSeq}
          className="cast-frame"
          src={WHALE_IFRAME_URL}
          title={t('cast.aria.stage')}
          sandbox="allow-scripts allow-same-origin allow-forms"
          draggable={false}
          data-covered={castData ? 'true' : 'false'}
          onLoad={() => frameLoadRef.current()}
        />
        {castData ? <RankCastOverlay data={castData} /> : null}
        <div className="cast-tip" role="status" aria-live="polite" data-shown={tipVisible && tipText !== '' ? 'true' : 'false'}>
          {tipText}
        </div>
      </div>
    </div>
  )
}