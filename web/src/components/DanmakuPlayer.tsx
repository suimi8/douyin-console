import { t, useLang } from '../i18n'
import React, { useCallback, useEffect, useRef, useState } from 'react'
import type mpegts from 'mpegts.js'
import type Hls from 'hls.js'
import { usePageActive } from '../app/PageActivityContext'
import '../styles/parse.css'

export type DanmakuItem = {
  id: string | number
  text: string
  time?: number // 视频相对播放秒数 (录播/解析视频时使用)
  color?: string
  sender?: string
}

export type DanmakuPlayerProps = {
  src: string
  isLive?: boolean
  poster?: string
  title?: string
  comments?: DanmakuItem[]
  chatStreamUrl?: string
  onClose?: () => void
  onError?: () => void
  initialMode?: 'inline' | 'fullscreen' | 'floating'
  onToggleComments?: () => void
  commentsCount?: number
  isCommentsOpen?: boolean
  /** 外部预估原始视频宽（px），在 loadedmetadata 前预先确定横/竖比例 */
  aspectWidth?: number
  /** 外部预估原始视频高（px），在 loadedmetadata 前预先确定横/竖比例 */
  aspectHeight?: number
}

type ActiveDanmaku = {
  id: string
  text: string
  topPx: number
  startX: number
  endX: number
  duration: number
  color: string
}

type QueuedDanmaku = {
  text: string
  color: string
}

const MAX_PENDING_QUEUE = 60
const MAX_ACTIVE_ITEMS = 120
const LANE_TOP_MARGIN = 12
const LANE_ROW_GAP = 14
const DANMAKU_FONT_FAMILY =
  '-apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif'

// 离屏 Canvas 单例 + 文本宽度缓存
let measureCanvas: HTMLCanvasElement | null = null
const widthCache = new Map<string, number>()

function measureDanmakuWidth(text: string, fontSize: number): number {
  const key = `${fontSize}:${text}`
  const cached = widthCache.get(key)
  if (cached !== undefined) return cached

  let rawWidth = 0
  try {
    if (typeof document !== 'undefined') {
      if (!measureCanvas) measureCanvas = document.createElement('canvas')
      const ctx = measureCanvas.getContext('2d')
      if (ctx) {
        ctx.font = `600 ${fontSize}px ${DANMAKU_FONT_FAMILY}`
        rawWidth = ctx.measureText(text).width
      }
    }
  } catch {
    rawWidth = 0
  }

  if (!rawWidth || !Number.isFinite(rawWidth)) {
    // 降级按中文=1em / ASCII=0.58em 估算
    let est = 0
    for (const ch of text) {
      const code = ch.codePointAt(0) ?? 0
      est += code <= 0x7f ? fontSize * 0.58 : fontSize * 1.0
    }
    rawWidth = est
  }

  // 包含左右 padding(12px) 与字体描边/替换安全余量
  const total = Math.ceil(rawWidth + 16)
  if (widthCache.size > 1500) widthCache.clear()
  widthCache.set(key, total)
  return total
}

/** 将速度档映射为恒定像素速度 (px/s)，并按舞台宽度做合理范围微调。 */
function getConstantPixelSpeed(speedSetting: number, stageW: number): number {
  const base = speedSetting >= 8 ? 78 : speedSetting <= 4 ? 160 : 115
  const clampedW = Math.max(240, Math.min(1400, stageW || 480))
  const scale = 0.85 + ((clampedW - 240) / 1160) * 0.5
  return base * scale
}

/** 计算当前可用轨道数：单行=1、双行=2、多行=4~5，总高度严格不超过视频高度 52%。 */
function computeLaneCount(rowsSetting: 1 | 2 | 4, stageH: number, fontSize: number): number {
  const rowPitch = fontSize + LANE_ROW_GAP
  const maxZoneH = Math.max(rowPitch, stageH * 0.52 - LANE_TOP_MARGIN)
  const maxFit = Math.max(1, Math.floor(maxZoneH / rowPitch))
  if (rowsSetting === 1) return 1
  if (rowsSetting === 2) return Math.min(2, maxFit)
  // 多行模式：动态取 4~5 条且严格不超过 maxFit（52% 高度红线）
  return Math.max(1, Math.min(5, maxFit))
}

export const DanmakuPlayer: React.FC<DanmakuPlayerProps> = ({
  src,
  isLive = false,
  poster = '',
  title = '',
  comments = [],
  chatStreamUrl = '',
  onClose,
  onError,
  initialMode = 'inline',
  onToggleComments,
  commentsCount,
  isCommentsOpen,
  aspectWidth,
  aspectHeight,
}) => {
  useLang()
  const pageActive = usePageActive()
  const containerRef = useRef<HTMLDivElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const videoRef = useRef<HTMLVideoElement>(null)

  // 播放模式: inline(嵌入), fullscreen(网页全屏), floating(悬浮浮窗)
  const [mode, setMode] = useState<'inline' | 'fullscreen' | 'floating'>(initialMode)

  // 真实视频原始尺寸（支持外部预估 + onLoadedMetadata 精准校正）
  const [naturalSize, setNaturalSize] = useState<{ w: number; h: number }>(() => ({
    w: aspectWidth && aspectWidth > 0 ? aspectWidth : 0,
    h: aspectHeight && aspectHeight > 0 ? aspectHeight : 0,
  }))

  useEffect(() => {
    setNaturalSize({
      w: aspectWidth && aspectWidth > 0 ? aspectWidth : 0,
      h: aspectHeight && aspectHeight > 0 ? aspectHeight : 0,
    })
  }, [src, aspectWidth, aspectHeight])

  const hasRatio = naturalSize.w > 0 && naturalSize.h > 0
  const isPortrait = hasRatio && naturalSize.h > naturalSize.w

  // 弹幕设置
  const [danmakuEnabled, setDanmakuEnabled] = useState(true)
  const [danmakuRows, setDanmakuRows] = useState<1 | 2 | 4>(2) // 单行、双行、多行
  const [fontSize, setFontSize] = useState<13 | 16 | 20>(16)
  const [opacity, setOpacity] = useState<number>(0.85)
  const [speed, setSpeed] = useState<number>(6) // 速度档: 8(慢), 6(中), 4(快)

  // 播放暂停同步态
  const [isPaused, setIsPaused] = useState<boolean>(false)
  const isPausedRef = useRef<boolean>(false)

  // 活跃弹幕渲染列表
  const [activeList, setActiveList] = useState<ActiveDanmaku[]>([])
  const triggeredIdsRef = useRef<Set<string | number>>(new Set())

  // 弹幕恒速防碰撞调度器内部状态（全 ref 避免高频重渲染）
  const stageSizeRef = useRef<{ width: number; height: number }>({ width: 420, height: 320 })
  const laneFreeAtRef = useRef<number[]>([])
  const lastLaneRef = useRef<number>(-1)
  const pendingQueueRef = useRef<QueuedDanmaku[]>([])
  const dispatchTimerRef = useRef<number | null>(null)
  const idSeqRef = useRef<number>(0)

  // 暂停感知单调虚拟时钟：暂停期间冻结轨道释放计时，避免恢复后追尾重叠
  const pausedAtRef = useRef<number | null>(null)
  const totalPausedMsRef = useRef<number>(0)

  const getTimelineNow = useCallback((): number => {
    const rawNow = typeof performance !== 'undefined' ? performance.now() : Date.now()
    if (pausedAtRef.current !== null) {
      return pausedAtRef.current - totalPausedMsRef.current
    }
    return rawNow - totalPausedMsRef.current
  }, [])

  // 配置镜像供调度器异步回调读取最新值
  const configRef = useRef({ danmakuEnabled, danmakuRows, fontSize, speed })
  configRef.current = { danmakuEnabled, danmakuRows, fontSize, speed }

  // 悬浮窗口拖拽状态
  const [pos, setPos] = useState({ x: 40, y: 80 })
  const draggingRef = useRef(false)
  const dragStartRef = useRef({ startX: 0, startY: 0, initialX: 0, initialY: 0 })

  // 拉流实例 (FLV / HLS)
  const playerRef = useRef<ReturnType<typeof mpegts.createPlayer> | Hls | null>(null)

  const clearDispatchTimer = useCallback(() => {
    if (dispatchTimerRef.current !== null) {
      window.clearTimeout(dispatchTimerRef.current)
      dispatchTimerRef.current = null
    }
  }, [])

  /** 调度队列：仅在空闲轨道发射，恒定像素速度保证同轨永不追尾重叠。 */
  const drainQueue = useCallback(() => {
    clearDispatchTimer()
    const cfg = configRef.current
    if (!cfg.danmakuEnabled || isPausedRef.current) return
    if (pendingQueueRef.current.length === 0) return

    const { width: stageW, height: stageH } = stageSizeRef.current
    if (stageW < 80 || stageH < 60) {
      dispatchTimerRef.current = window.setTimeout(() => {
        dispatchTimerRef.current = null
        drainQueue()
      }, 120)
      return
    }

    const now = getTimelineNow()
    const laneCount = computeLaneCount(cfg.danmakuRows, stageH, cfg.fontSize)
    const v = getConstantPixelSpeed(cfg.speed, stageW)
    const gapPx = Math.max(48, Math.round(cfg.fontSize * 2.8))

    if (laneFreeAtRef.current.length !== laneCount) {
      const nextLanes = new Array<number>(laneCount).fill(0)
      for (let i = 0; i < Math.min(laneCount, laneFreeAtRef.current.length); i++) {
        nextLanes[i] = laneFreeAtRef.current[i]
      }
      laneFreeAtRef.current = nextLanes
    }

    const lanes = laneFreeAtRef.current
    const launched: ActiveDanmaku[] = []

    while (pendingQueueRef.current.length > 0) {
      // 在所有已空闲轨道中优先选择最久未占用且轮转均衡的轨道
      let chosenLane = -1
      let bestFreeAt = Infinity
      for (let step = 0; step < laneCount; step++) {
        const idx = (lastLaneRef.current + 1 + step) % laneCount
        const freeAt = lanes[idx] ?? 0
        if (freeAt <= now && freeAt < bestFreeAt) {
          bestFreeAt = freeAt
          chosenLane = idx
        }
      }
      if (chosenLane === -1) break

      const next = pendingQueueRef.current.shift()!
      const textWidth = measureDanmakuWidth(next.text, cfg.fontSize)
      const startX = Math.ceil(stageW)
      const endX = -Math.ceil(textWidth + 12)
      const travelPx = startX - endX
      const duration = travelPx / v

      // 尾部完全入屏 + 安全水平间距 gapPx 后才释放该轨道
      const reserveMs = ((textWidth + gapPx) / v) * 1000
      lanes[chosenLane] = now + reserveMs
      lastLaneRef.current = chosenLane

      launched.push({
        id: `${Math.round(now)}_${++idSeqRef.current}`,
        text: next.text,
        topPx: LANE_TOP_MARGIN + chosenLane * (cfg.fontSize + LANE_ROW_GAP),
        startX,
        endX,
        duration,
        color: next.color,
      })
    }

    if (launched.length > 0) {
      setActiveList((prev) => {
        const merged = prev.concat(launched)
        return merged.length > MAX_ACTIVE_ITEMS ? merged.slice(-MAX_ACTIVE_ITEMS) : merged
      })
    }

    // 若队列仍有待发射弹幕，按最早空闲轨道精确预约下次发射
    if (pendingQueueRef.current.length > 0) {
      let earliest = Infinity
      for (let i = 0; i < laneCount; i++) {
        if (lanes[i] < earliest) earliest = lanes[i]
      }
      const delayMs = Math.max(30, Math.ceil(earliest - now) + 16)
      dispatchTimerRef.current = window.setTimeout(() => {
        dispatchTimerRef.current = null
        drainQueue()
      }, delayMs)
    }
  }, [clearDispatchTimer, getTimelineNow])

  /** 清空活跃弹幕并重置轨道预约（可选保留待发射队列用于切换字号/行数/速度重排）。 */
  const resetDanmakuStage = useCallback(
    (clearPending: boolean) => {
      clearDispatchTimer()
      laneFreeAtRef.current = []
      lastLaneRef.current = -1
      if (clearPending) {
        pendingQueueRef.current = []
      }
      setActiveList([])
      if (!clearPending && pendingQueueRef.current.length > 0 && !isPausedRef.current) {
        dispatchTimerRef.current = window.setTimeout(() => {
          dispatchTimerRef.current = null
          drainQueue()
        }, 30)
      }
    },
    [clearDispatchTimer, drainQueue],
  )

  // 卸载时清理定时器
  useEffect(() => {
    return () => clearDispatchTimer()
  }, [clearDispatchTimer])

  // 监听弹幕舞台容器实时尺寸 (ResizeObserver)
  useEffect(() => {
    const el = stageRef.current
    if (!el) return

    const syncStageSize = (w: number, h: number) => {
      const nextW = Math.round(w)
      const nextH = Math.round(h)
      if (nextW <= 0 || nextH <= 0) return
      const prev = stageSizeRef.current
      if (Math.abs(nextW - prev.width) < 2 && Math.abs(nextH - prev.height) < 2) return
      const widthJump = Math.abs(nextW - prev.width)
      stageSizeRef.current = { width: nextW, height: nextH }
      // 舞台宽度大幅变化（切模式/拖拽浮窗/视频加载出原始比例）时重置轨道防残影
      if (widthJump > 48) {
        resetDanmakuStage(false)
      } else if (pendingQueueRef.current.length > 0) {
        drainQueue()
      }
    }

    const rect = el.getBoundingClientRect()
    syncStageSize(rect.width, rect.height)

    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const cr = entry.contentRect
        syncStageSize(cr.width, cr.height)
      }
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [mode, isPortrait, resetDanmakuStage, drainQueue])

  // 切换行数/字号/速度/模式时清空旧轨道重排，杜绝不同速度或旧轨高导致的重叠残影
  useEffect(() => {
    resetDanmakuStage(false)
  }, [danmakuRows, fontSize, speed, mode, resetDanmakuStage])

  // 关闭弹幕时彻底清空舞台与缓冲队列
  useEffect(() => {
    if (!danmakuEnabled) {
      resetDanmakuStage(true)
    }
  }, [danmakuEnabled, resetDanmakuStage])

  // 切换模式时清理 floating 手动 resize 遗留的 inline 宽高，并确保浮窗不越出视口
  useEffect(() => {
    const box = containerRef.current
    if (mode !== 'floating') {
      if (box) {
        box.style.width = ''
        box.style.height = ''
      }
      return
    }
    if (typeof window !== 'undefined') {
      const floatW = isPortrait ? 320 : 480
      const floatH = isPortrait ? 520 : 320
      setPos((prev) => ({
        x: Math.max(12, Math.min(prev.x, Math.max(12, window.innerWidth - floatW - 16))),
        y: Math.max(12, Math.min(prev.y, Math.max(12, window.innerHeight - floatH - 16))),
      }))
    }
  }, [mode, isPortrait])

  // 1. 初始化视频播放
  useEffect(() => {
    const video = videoRef.current
    if (!video || !src) return

    let cancelled = false
    const destroyCurrent = () => {
      const cur = playerRef.current
      playerRef.current = null
      if (cur) {
        try {
          cur.destroy()
        } catch {
          /* ignore */
        }
      }
    }

    destroyCurrent()
    triggeredIdsRef.current.clear()
    lastTimeRef.current = 0
    pausedAtRef.current = null
    totalPausedMsRef.current = 0
    resetDanmakuStage(true)

    const initPlayer = async () => {
      if (isLive || src.includes('.flv')) {
        try {
          const { default: mpegtsMod } = await import('mpegts.js')
          if (cancelled) return
          if (mpegtsMod.isSupported()) {
            const flvPlayer = mpegtsMod.createPlayer(
              {
                type: 'flv',
                isLive: true,
                url: src,
              },
              {
                enableWorker: true,
                lazyLoad: false,
                liveBufferLatencyChasing: true,
              },
            )
            if (cancelled) {
              try {
                flvPlayer.destroy()
              } catch {
                /* ignore */
              }
              return
            }
            flvPlayer.attachMediaElement(video)
            flvPlayer.load()
            void flvPlayer.play()
            playerRef.current = flvPlayer
            return
          }
        } catch (e) {
          if (cancelled) return
          console.warn('mpegts failed, trying native/hls', e)
        }
      }

      if (src.includes('.m3u8')) {
        try {
          const { default: HlsMod } = await import('hls.js')
          if (cancelled) return
          if (HlsMod.isSupported()) {
            const hls = new HlsMod({ enableWorker: true })
            if (cancelled) {
              try {
                hls.destroy()
              } catch {
                /* ignore */
              }
              return
            }
            hls.loadSource(src)
            hls.attachMedia(video)
            hls.on(HlsMod.Events.MANIFEST_PARSED, () => {
              if (!cancelled) void video.play()
            })
            playerRef.current = hls
            return
          }
        } catch (e) {
          if (cancelled) return
          console.warn('hls failed, trying native', e)
        }
      }

      if (cancelled) return
      // 标准 MP4 / WebM
      video.src = src
      video.load()
      void video.play().catch(() => {
        /* 浏览器拦截自动播放时保持暂停状态 */
      })
    }

    void initPlayer()

    return () => {
      cancelled = true
      destroyCurrent()
    }
  }, [src, isLive, resetDanmakuStage])

  // 2. 弹幕入队入口：进入有界缓冲队列后交由恒速防碰撞引擎调度
  const pushDanmaku = useCallback(
    (text: string, color = '#ffffff') => {
      if (!configRef.current.danmakuEnabled) return
      const cleanText = String(text || '').replace(/\s+/g, ' ').trim()
      if (!cleanText) return

      const q = pendingQueueRef.current
      if (q.length >= MAX_PENDING_QUEUE) {
        q.shift()
      }
      q.push({ text: cleanText, color: color || '#ffffff' })
      drainQueue()
    },
    [drainQueue],
  )

  // 同步视频元数据（精确获取原始宽高比）与播放/暂停状态
  const syncPausedState = useCallback(
    (paused: boolean) => {
      if (isPausedRef.current === paused) return
      isPausedRef.current = paused
      setIsPaused(paused)
      const rawNow = typeof performance !== 'undefined' ? performance.now() : Date.now()
      if (paused) {
        if (pausedAtRef.current === null) pausedAtRef.current = rawNow
        clearDispatchTimer()
      } else {
        if (pausedAtRef.current !== null) {
          totalPausedMsRef.current += Math.max(0, rawNow - pausedAtRef.current)
          pausedAtRef.current = null
        }
        drainQueue()
      }
    },
    [clearDispatchTimer, drainQueue],
  )

  const handleLoadedMetadata = useCallback(() => {
    const v = videoRef.current
    if (!v) return
    if (v.videoWidth > 0 && v.videoHeight > 0) {
      setNaturalSize({ w: v.videoWidth, h: v.videoHeight })
    }
    syncPausedState(v.paused)
  }, [syncPausedState])

  // 3. 视频时间与解析评论精准时序同步 (按时间轴高精度弹出)
  const lastTimeRef = useRef(0)
  const handleTimeUpdate = useCallback(() => {
    if (isLive || !comments || comments.length === 0) return
    const video = videoRef.current
    if (!video || video.paused) return
    const curTime = video.currentTime
    const lastTime = lastTimeRef.current
    lastTimeRef.current = curTime

    // 倒退或循环回播：清空重排并释放当前时间点之后的弹幕触发状态
    if (curTime < lastTime - 1.0 || (lastTime > 1.0 && curTime < 0.5)) {
      resetDanmakuStage(true)
      triggeredIdsRef.current = new Set(
        comments.filter((c) => c.time !== undefined && c.time < curTime).map((c) => c.id),
      )
    }

    // 筛选当前帧窗口待弹出的评论
    comments.forEach((c) => {
      if (c.time !== undefined && !triggeredIdsRef.current.has(c.id)) {
        if (c.time >= Math.max(0, lastTime - 0.2) && c.time <= curTime + 0.3) {
          triggeredIdsRef.current.add(c.id)
          pushDanmaku(c.text, c.color || '#ffffff')
        }
      }
    })
  }, [isLive, comments, pushDanmaku, resetDanmakuStage])

  // 监听快进/快退/循环重播/播放/暂停事件
  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    const onSeeked = () => {
      const cur = video.currentTime
      lastTimeRef.current = cur
      resetDanmakuStage(true)
      triggeredIdsRef.current = new Set(
        comments.filter((c) => c.time !== undefined && c.time < cur).map((c) => c.id),
      )
    }
    const onEnded = () => {
      triggeredIdsRef.current.clear()
      lastTimeRef.current = 0
      resetDanmakuStage(true)
    }
    const onPlay = () => syncPausedState(false)
    const onPause = () => syncPausedState(true)
    const onVideoResize = () => {
      if (video.videoWidth > 0 && video.videoHeight > 0) {
        setNaturalSize({ w: video.videoWidth, h: video.videoHeight })
      }
    }

    video.addEventListener('seeked', onSeeked)
    video.addEventListener('ended', onEnded)
    video.addEventListener('play', onPlay)
    video.addEventListener('playing', onPlay)
    video.addEventListener('pause', onPause)
    video.addEventListener('resize', onVideoResize)
    return () => {
      video.removeEventListener('seeked', onSeeked)
      video.removeEventListener('ended', onEnded)
      video.removeEventListener('play', onPlay)
      video.removeEventListener('playing', onPlay)
      video.removeEventListener('pause', onPause)
      video.removeEventListener('resize', onVideoResize)
    }
  }, [comments, resetDanmakuStage, syncPausedState])

  // 如果是没有指定时间的评论列表，定时顺序发射（隐藏/非当前页/暂停时静默跳过）
  useEffect(() => {
    if (!pageActive || isLive || !comments || comments.length === 0) return
    const hasTimestamps = comments.some((c) => c.time !== undefined && c.time > 0)
    if (hasTimestamps) return

    let idx = 0
    const timer = window.setInterval(() => {
      if (document.hidden || isPausedRef.current) return
      if (idx < comments.length) {
        pushDanmaku(comments[idx].text, comments[idx].color)
        idx++
      } else {
        idx = 0
      }
    }, 2200)

    return () => window.clearInterval(timer)
  }, [pageActive, isLive, comments, pushDanmaku])

  // 4. 直播实时弹幕流 SSE 监听（页面非激活时自动断开连接释放资源）
  useEffect(() => {
    if (!pageActive || !isLive || !chatStreamUrl) return

    let es: EventSource | null = null
    try {
      es = new EventSource(chatStreamUrl)
      es.onmessage = (event) => {
        try {
          const payload = JSON.parse(event.data)
          const text = payload.text || payload.content || payload.msg || ''
          if (text) {
            pushDanmaku(text, payload.color || '#4ade80')
          }
        } catch {
          if (event.data) pushDanmaku(event.data)
        }
      }
    } catch (e) {
      console.warn('Danmaku SSE error', e)
    }

    return () => {
      if (es) es.close()
    }
  }, [pageActive, isLive, chatStreamUrl, pushDanmaku])

  // 移除已完全飞出的弹幕
  const handleDanmakuAnimationEnd = useCallback((id: string) => {
    setActiveList((prev) => prev.filter((item) => item.id !== id))
  }, [])

  // 拖拽处理 (悬浮浮窗模式)
  const onMouseDownHeader = (e: React.MouseEvent) => {
    if (mode !== 'floating') return
    draggingRef.current = true
    dragStartRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      initialX: pos.x,
      initialY: pos.y,
    }
  }

  useEffect(() => {
    const onMouseMove = (e: MouseEvent) => {
      if (!draggingRef.current) return
      const dx = e.clientX - dragStartRef.current.startX
      const dy = e.clientY - dragStartRef.current.startY
      setPos({
        x: Math.max(10, dragStartRef.current.initialX + dx),
        y: Math.max(10, dragStartRef.current.initialY + dy),
      })
    }
    const onMouseUp = () => {
      draggingRef.current = false
    }

    window.addEventListener('mousemove', onMouseMove)
    window.addEventListener('mouseup', onMouseUp)
    return () => {
      window.removeEventListener('mousemove', onMouseMove)
      window.removeEventListener('mouseup', onMouseUp)
    }
  }, [])

  const orientationClass = isPortrait ? 'is-portrait' : 'is-landscape'
  const containerClassName = `danmaku-player-box is-${mode} ${orientationClass}`
  const containerInlineStyle: React.CSSProperties | undefined =
    mode === 'floating' ? { left: pos.x, top: pos.y } : undefined

  return (
    <div ref={containerRef} style={containerInlineStyle} className={containerClassName}>
      {/* 浮窗顶部操作栏 */}
      {mode === 'floating' && (
        <div
          onMouseDown={onMouseDownHeader}
          style={{
            height: '32px',
            flexShrink: 0,
            background: 'var(--bg3)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            padding: '0 10px',
            cursor: 'move',
            userSelect: 'none',
            fontSize: '12px',
            color: 'var(--fg)',
            borderBottom: '1px solid var(--line)',
          }}
        >
          <span
            style={{
              fontWeight: 600,
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
              maxWidth: isPortrait ? '210px' : '320px',
            }}
          >
            {title || (isLive ? t('liveStd.k0135') : t('liveStd.k0134'))}
          </span>
          <div style={{ display: 'flex', gap: '6px' }}>
            <button
              type="button"
              onClick={() => setMode('inline')}
              style={{
                background: 'none',
                border: 'none',
                color: 'var(--fg2)',
                cursor: 'pointer',
                fontSize: '13px',
              }}
              title={t('liveStd.k0133')}
            >
              ↙
            </button>
            {onClose && (
              <button
                type="button"
                onClick={onClose}
                style={{
                  background: 'none',
                  border: 'none',
                  color: '#f87171',
                  cursor: 'pointer',
                  fontSize: '13px',
                }}
                title={t('liveStd.k0040')}
              >
                ✕
              </button>
            )}
          </div>
        </div>
      )}

      {/* 播放器核心视频区域（原比例完整呈现） + 贴合画幅的弹幕叠加层 */}
      <div className="dm-stage-wrap">
        <div ref={stageRef} className="dm-stage-frame">
          <video
            ref={videoRef}
            className="dm-video-el"
            controls
            playsInline
            poster={poster}
            onLoadedMetadata={handleLoadedMetadata}
            onTimeUpdate={handleTimeUpdate}
            onError={onError}
          />

          {/* 弹幕浮动层 (禁用指针事件防遮挡点击) */}
          {danmakuEnabled && (
            <div className="dm-stage-overlay">
              {activeList.map((item) => (
                <div
                  key={item.id}
                  className="dm-stage-item"
                  onAnimationEnd={() => handleDanmakuAnimationEnd(item.id)}
                  style={
                    {
                      top: `${item.topPx}px`,
                      fontSize: `${fontSize}px`,
                      color: item.color,
                      opacity,
                      animationDuration: `${item.duration.toFixed(3)}s`,
                      animationPlayState: isPaused ? 'paused' : 'running',
                      '--dm-start-x': `${item.startX}px`,
                      '--dm-end-x': `${item.endX}px`,
                    } as React.CSSProperties
                  }
                >
                  {item.text}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* 底部内嵌自定义控制栏 (弹幕控制 + 视窗切换) */}
      <div className="dm-control-bar">
        {/* 左侧：弹幕开关键与轨道选择 */}
        <div className="dm-control-group">
          <button
            type="button"
            onClick={() => setDanmakuEnabled((v) => !v)}
            style={{
              background: danmakuEnabled ? '#3b82f6' : 'rgba(255,255,255,0.1)',
              color: '#fff',
              border: 'none',
              borderRadius: '4px',
              padding: '2px 8px',
              cursor: 'pointer',
              fontWeight: 500,
              whiteSpace: 'nowrap',
            }}
          >
            {danmakuEnabled ? t('liveStd.k0132') : t('liveStd.k0131')}
          </button>

          {danmakuEnabled && (
            <>
              {/* 弹幕密度 */}
              <div style={{ display: 'flex', gap: '3px', alignItems: 'center' }}>
                <span style={{ opacity: 0.7 }}>{t('liveStd.k0130')}</span>
                {(
                  [
                    { r: 1, label: t('liveStd.k0129') },
                    { r: 2, label: t('liveStd.k0128') },
                    { r: 4, label: t('liveStd.k0127') },
                  ] as const
                ).map((opt) => (
                  <button
                    key={opt.r}
                    type="button"
                    onClick={() => setDanmakuRows(opt.r)}
                    style={{
                      background: danmakuRows === opt.r ? 'rgba(59, 130, 246, 0.3)' : 'transparent',
                      border: '1px solid ' + (danmakuRows === opt.r ? '#3b82f6' : 'rgba(255,255,255,0.15)'),
                      color: danmakuRows === opt.r ? '#60a5fa' : '#94a3b8',
                      borderRadius: '3px',
                      padding: '1px 5px',
                      cursor: 'pointer',
                      fontSize: '11px',
                    }}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              {/* 字号 */}
              <div style={{ display: 'flex', gap: '3px', alignItems: 'center' }}>
                <span style={{ opacity: 0.7 }}>{t('liveStd.k0126')}</span>
                {(
                  [
                    { s: 13, label: t('liveStd.k0125') },
                    { s: 16, label: t('liveStd.k0121') },
                    { s: 20, label: t('liveStd.k0124') },
                  ] as const
                ).map((opt) => (
                  <button
                    key={opt.s}
                    type="button"
                    onClick={() => setFontSize(opt.s)}
                    style={{
                      background: fontSize === opt.s ? 'rgba(59, 130, 246, 0.3)' : 'transparent',
                      border: '1px solid ' + (fontSize === opt.s ? '#3b82f6' : 'rgba(255,255,255,0.15)'),
                      color: fontSize === opt.s ? '#60a5fa' : '#94a3b8',
                      borderRadius: '3px',
                      padding: '1px 5px',
                      cursor: 'pointer',
                      fontSize: '11px',
                    }}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              {/* 弹幕速度 */}
              <div style={{ display: 'flex', gap: '3px', alignItems: 'center' }}>
                <span style={{ opacity: 0.7 }}>{t('liveStd.k0123')}</span>
                {[
                  { sp: 8, label: t('liveStd.k0122') },
                  { sp: 6, label: t('liveStd.k0121') },
                  { sp: 4, label: t('liveStd.k0120') },
                ].map((opt) => (
                  <button
                    key={opt.sp}
                    type="button"
                    onClick={() => setSpeed(opt.sp)}
                    style={{
                      background: speed === opt.sp ? 'rgba(59, 130, 246, 0.3)' : 'transparent',
                      border: '1px solid ' + (speed === opt.sp ? '#3b82f6' : 'rgba(255,255,255,0.15)'),
                      color: speed === opt.sp ? '#60a5fa' : '#94a3b8',
                      borderRadius: '3px',
                      padding: '1px 5px',
                      cursor: 'pointer',
                      fontSize: '11px',
                    }}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              {/* 透明度 */}
              <div style={{ display: 'flex', gap: '3px', alignItems: 'center' }}>
                <span style={{ opacity: 0.7 }}>{t('liveStd.k0119')}</span>
                {[
                  { o: 0.5, label: '50%' },
                  { o: 0.85, label: '85%' },
                  { o: 1.0, label: '100%' },
                ].map((opt) => (
                  <button
                    key={opt.o}
                    type="button"
                    onClick={() => setOpacity(opt.o)}
                    style={{
                      background: opacity === opt.o ? 'rgba(59, 130, 246, 0.3)' : 'transparent',
                      border: '1px solid ' + (opacity === opt.o ? '#3b82f6' : 'rgba(255,255,255,0.15)'),
                      color: opacity === opt.o ? '#60a5fa' : '#94a3b8',
                      borderRadius: '3px',
                      padding: '1px 5px',
                      cursor: 'pointer',
                      fontSize: '11px',
                    }}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </>
          )}
        </div>

        {/* 右侧：评论抽屉开关 + 播放模式切换 (嵌入 / 悬浮浮窗 / 网页全屏) */}
        <div className="dm-control-group">
          {onToggleComments && (
            <button
              type="button"
              onClick={onToggleComments}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
                background: isCommentsOpen ? '#3b82f6' : 'rgba(255, 255, 255, 0.14)',
                color: '#fff',
                border: isCommentsOpen ? '1px solid #60a5fa' : '1px solid rgba(255, 255, 255, 0.2)',
                borderRadius: '5px',
                padding: '3px 9px',
                fontSize: '12px',
                fontWeight: 600,
                cursor: 'pointer',
                transition: 'all 0.2s',
                whiteSpace: 'nowrap',
              }}
              title={t('liveStd.k0118')}
            >
              💬 {isCommentsOpen ? t('liveStd.k0117') : t('liveStd.k0116')}
              {commentsCount !== undefined ? ` (${commentsCount})` : ''}
            </button>
          )}
          {mode !== 'inline' && (
            <button
              type="button"
              onClick={() => setMode('inline')}
              style={{
                background: 'rgba(255,255,255,0.08)',
                color: '#fff',
                border: 'none',
                borderRadius: '4px',
                padding: '3px 8px',
                cursor: 'pointer',
                whiteSpace: 'nowrap',
              }}
            >
              {t('liveStd.k0115')}
            </button>
          )}
          {mode !== 'floating' && (
            <button
              type="button"
              onClick={() => setMode('floating')}
              style={{
                background: 'rgba(255,255,255,0.08)',
                color: '#fff',
                border: 'none',
                borderRadius: '4px',
                padding: '3px 8px',
                cursor: 'pointer',
                whiteSpace: 'nowrap',
              }}
              title={t('liveStd.k0114')}
            >
              {t('liveStd.k0113')}
            </button>
          )}
          {mode !== 'fullscreen' ? (
            <button
              type="button"
              onClick={() => setMode('fullscreen')}
              style={{
                background: 'rgba(255,255,255,0.08)',
                color: '#fff',
                border: 'none',
                borderRadius: '4px',
                padding: '3px 8px',
                cursor: 'pointer',
                whiteSpace: 'nowrap',
              }}
            >
              {t('liveStd.k0112')}
            </button>
          ) : (
            <button
              type="button"
              onClick={() => setMode('inline')}
              style={{
                background: '#ef4444',
                color: '#fff',
                border: 'none',
                borderRadius: '4px',
                padding: '3px 8px',
                cursor: 'pointer',
                whiteSpace: 'nowrap',
              }}
            >
              {t('liveStd.k0111')}
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

export default DanmakuPlayer
