import React, { useCallback, useEffect, useRef, useState } from 'react'
import type mpegts from 'mpegts.js'
import type Hls from 'hls.js'

export type DanmakuItem = {
  id: string | number
  text: string
  time?: number       // 视频相对播放秒数 (录播/解析视频时使用)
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
  initialMode?: 'inline' | 'fullscreen' | 'floating'
  onToggleComments?: () => void
  commentsCount?: number
  isCommentsOpen?: boolean
}

type ActiveDanmaku = {
  id: string
  text: string
  topPercent: number
  duration: number
  color: string
}

export const DanmakuPlayer: React.FC<DanmakuPlayerProps> = ({
  src,
  isLive = false,
  poster = '',
  title = '',
  comments = [],
  chatStreamUrl = '',
  onClose,
  initialMode = 'inline',
  onToggleComments,
  commentsCount,
  isCommentsOpen,
}) => {
  const containerRef = useRef<HTMLDivElement>(null)
  const videoRef = useRef<HTMLVideoElement>(null)

  // 播放模式: inline(嵌入), fullscreen(网页全屏), floating(悬浮浮窗)
  const [mode, setMode] = useState<'inline' | 'fullscreen' | 'floating'>(initialMode)

  // 弹幕设置
  const [danmakuEnabled, setDanmakuEnabled] = useState(true)
  const [danmakuRows, setDanmakuRows] = useState<1 | 2 | 4>(2) // 单行、双行、多行
  const [fontSize, setFontSize] = useState<13 | 16 | 20>(16)
  const [opacity, setOpacity] = useState<number>(0.85)
  const [speed, setSpeed] = useState<number>(6) // 动画秒数: 8(慢), 6(适中), 4(快)

  // 活跃弹幕队列
  const [activeList, setActiveList] = useState<ActiveDanmaku[]>([])
  const triggeredIdsRef = useRef<Set<string | number>>(new Set())

  // 悬浮窗口拖拽状态
  const [pos, setPos] = useState({ x: 40, y: 80 })
  const draggingRef = useRef(false)
  const dragStartRef = useRef({ startX: 0, startY: 0, initialX: 0, initialY: 0 })

  // 拉流实例 (FLV / HLS)
  const playerRef = useRef<ReturnType<typeof mpegts.createPlayer> | Hls | null>(null)

  // 1. 初始化视频播放
  useEffect(() => {
    const video = videoRef.current
    if (!video || !src) return

    let cancelled = false
    const destroyCurrent = () => {
      const cur = playerRef.current
      playerRef.current = null
      if (cur) {
        try { cur.destroy() } catch { /* ignore */ }
      }
    }

    destroyCurrent()

    const initPlayer = async () => {
      if (isLive || src.includes('.flv')) {
        try {
          const { default: mpegtsMod } = await import('mpegts.js')
          if (cancelled) return
          if (mpegtsMod.isSupported()) {
            const flvPlayer = mpegtsMod.createPlayer({
              type: 'flv',
              isLive: true,
              url: src,
            }, {
              enableWorker: true,
              lazyLoad: false,
              liveBufferLatencyChasing: true,
            })
            if (cancelled) {
              try { flvPlayer.destroy() } catch { /* ignore */ }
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
              try { hls.destroy() } catch { /* ignore */ }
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
      void video.play()
    }

    void initPlayer()

    return () => {
      cancelled = true
      destroyCurrent()
    }
  }, [src, isLive])

  // 2. 弹幕发射机制 (按轨道分配，避开视频中央与下方字幕)
  const pushDanmaku = useCallback((text: string, color = '#ffffff') => {
    if (!danmakuEnabled || !text) return

    // 轨道分配: 1行 (12%), 2行 (8%, 18%), 多行 (6%, 14%, 22%, 30%)
    const trackOptions = danmakuRows === 1 ? [12] : danmakuRows === 2 ? [8, 20] : [6, 14, 22, 30]
    const chosenTrack = trackOptions[Math.floor(Math.random() * trackOptions.length)]

    const newDanmaku: ActiveDanmaku = {
      id: `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      text,
      topPercent: chosenTrack,
      duration: speed + (Math.random() * 1.5 - 0.75), // 随机轻微错开速度防重叠
      color,
    }

    setActiveList((prev) => [...prev.slice(-30), newDanmaku]) // 最多同屏 30 条
  }, [danmakuEnabled, danmakuRows, speed])

  // 3. 视频时间与解析评论精准时序同步 (按时间轴高精度弹出)
  const lastTimeRef = useRef(0)
  const handleTimeUpdate = useCallback(() => {
    if (isLive || !comments || comments.length === 0) return
    const video = videoRef.current
    if (!video) return
    const curTime = video.currentTime
    const lastTime = lastTimeRef.current
    lastTimeRef.current = curTime

    // 倒退或循环回播：释放当前时间点之后的弹幕触发状态
    if (curTime < lastTime - 1.0 || curTime < 0.5) {
      triggeredIdsRef.current = new Set(
        comments.filter(c => c.time !== undefined && c.time < curTime).map(c => c.id)
      )
    }

    // 筛选当前帧窗口待弹出的评论
    comments.forEach((c) => {
      if (c.time !== undefined && !triggeredIdsRef.current.has(c.id)) {
        if (c.time >= Math.max(0, lastTime - 0.2) && c.time <= curTime + 0.3) {
          triggeredIdsRef.current.add(c.id)
          pushDanmaku(c.text, c.color || '#fff')
        }
      }
    })
  }, [isLive, comments, pushDanmaku])

  // 监听快进/快退/循环重播事件
  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    const onSeeked = () => {
      const cur = video.currentTime
      lastTimeRef.current = cur
      triggeredIdsRef.current = new Set(
        comments.filter(c => c.time !== undefined && c.time < cur).map(c => c.id)
      )
    }
    const onEnded = () => {
      triggeredIdsRef.current.clear()
      lastTimeRef.current = 0
    }
    video.addEventListener('seeked', onSeeked)
    video.addEventListener('ended', onEnded)
    return () => {
      video.removeEventListener('seeked', onSeeked)
      video.removeEventListener('ended', onEnded)
    }
  }, [comments])

  // 如果是没有指定时间的评论列表，随机定时发射
  useEffect(() => {
    if (isLive || !comments || comments.length === 0) return
    const hasTimestamps = comments.some((c) => c.time !== undefined && c.time > 0)
    if (hasTimestamps) return

    let idx = 0
    const timer = setInterval(() => {
      if (idx < comments.length) {
        pushDanmaku(comments[idx].text, comments[idx].color)
        idx++
      } else {
        idx = 0 // 循环
      }
    }, 2500)

    return () => clearInterval(timer)
  }, [isLive, comments, pushDanmaku])

  // 4. 直播实时弹幕流 SSE 监听
  useEffect(() => {
    if (!isLive || !chatStreamUrl) return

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
  }, [isLive, chatStreamUrl, pushDanmaku])

  // 移除超时的已飞过弹幕
  const handleDanmakuAnimationEnd = (id: string) => {
    setActiveList((prev) => prev.filter((item) => item.id !== id))
  }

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

  // 模式样式
  const getContainerStyle = (): React.CSSProperties => {
    if (mode === 'fullscreen') {
      return {
        position: 'fixed',
        top: 0,
        left: 0,
        width: '100vw',
        height: '100vh',
        zIndex: 9999,
        background: '#000',
        display: 'flex',
        flexDirection: 'column',
      }
    }
    if (mode === 'floating') {
      return {
        position: 'fixed',
        left: pos.x,
        top: pos.y,
        width: '460px',
        height: '320px',
        zIndex: 9000,
        background: '#111827',
        borderRadius: '12px',
        boxShadow: '0 20px 40px rgba(0,0,0,0.6), 0 0 0 1px rgba(255,255,255,0.15)',
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
        resize: 'both',
      }
    }
    // inline
    return {
      position: 'relative',
      width: '100%',
      maxHeight: '520px',
      background: '#000',
      borderRadius: '10px',
      overflow: 'hidden',
      display: 'flex',
      flexDirection: 'column',
    }
  }

  return (
    <div ref={containerRef} style={getContainerStyle()} className="danmaku-player-box">
      {/* 浮窗顶部操作栏 */}
      {mode === 'floating' && (
        <div
          onMouseDown={onMouseDownHeader}
          style={{
            height: '32px',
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
          <span style={{ fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: '280px' }}>
            {title || (isLive ? '直播实时播放' : '视频播放器')}
          </span>
          <div style={{ display: 'flex', gap: '6px' }}>
            <button
              type="button"
              onClick={() => setMode('inline')}
              style={{ background: 'none', border: 'none', color: 'var(--fg2)', cursor: 'pointer', fontSize: '13px' }}
              title="还原为嵌入"
            >
              ↙
            </button>
            {onClose && (
              <button
                type="button"
                onClick={onClose}
                style={{ background: 'none', border: 'none', color: '#f87171', cursor: 'pointer', fontSize: '13px' }}
                title="关闭"
              >
                ✕
              </button>
            )}
          </div>
        </div>
      )}

      {/* 播放器核心视频区域 + 弹幕叠加层 */}
      <div style={{ position: 'relative', flex: 1, minHeight: 0, background: '#000', overflow: 'hidden' }}>
        <video
          ref={videoRef}
          controls
          playsInline
          poster={poster}
          onTimeUpdate={handleTimeUpdate}
          style={{ width: '100%', height: '100%', objectFit: 'contain', background: '#000' }}
        />

        {/* 弹幕浮动层 (禁用指针事件防遮挡点击) */}
        {danmakuEnabled && (
          <div
            style={{
              position: 'absolute',
              top: 0,
              left: 0,
              right: 0,
              bottom: 0,
              pointerEvents: 'none',
              overflow: 'hidden',
              zIndex: 10,
            }}
          >
            {activeList.map((item) => (
              <div
                key={item.id}
                onAnimationEnd={() => handleDanmakuAnimationEnd(item.id)}
                style={{
                  position: 'absolute',
                  top: `${item.topPercent}%`,
                  whiteSpace: 'nowrap',
                  fontSize: `${fontSize}px`,
                  color: item.color,
                  opacity: opacity,
                  fontWeight: 600,
                  textShadow: '0 1px 3px rgba(0,0,0,0.9), 0 0 2px #000',
                  animation: `danmaku-fly ${item.duration}s linear 1`,
                  pointerEvents: 'none',
                }}
              >
                {item.text}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 底部内嵌自定义控制栏 (弹幕控制 + 视窗切换) */}
      <div
        style={{
          background: 'rgba(15, 23, 42, 0.92)',
          backdropFilter: 'blur(8px)',
          borderTop: '1px solid rgba(255, 255, 255, 0.1)',
          padding: '6px 14px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '8px',
          fontSize: '12px',
          color: '#cbd5e1',
          zIndex: 20,
        }}
      >
        {/* 左侧：弹幕开关键与轨道选择 */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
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
            }}
          >
            {danmakuEnabled ? '弹幕: 开' : '弹幕: 关'}
          </button>

          {danmakuEnabled && (
            <>
              {/* 弹幕密度 */}
              <div style={{ display: 'flex', gap: '4px', alignItems: 'center' }}>
                <span style={{ opacity: 0.7 }}>行数:</span>
                {[
                  { r: 1, label: '单行' },
                  { r: 2, label: '双行' },
                  { r: 4, label: '多行' },
                ].map((opt) => (
                  <button
                    key={opt.r}
                    type="button"
                    onClick={() => setDanmakuRows(opt.r as any)}
                    style={{
                      background: danmakuRows === opt.r ? 'rgba(59, 130, 246, 0.3)' : 'transparent',
                      border: '1px solid ' + (danmakuRows === opt.r ? '#3b82f6' : 'rgba(255,255,255,0.15)'),
                      color: danmakuRows === opt.r ? '#60a5fa' : '#94a3b8',
                      borderRadius: '3px',
                      padding: '1px 6px',
                      cursor: 'pointer',
                      fontSize: '11px',
                    }}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              {/* 字号 */}
              <div style={{ display: 'flex', gap: '4px', alignItems: 'center' }}>
                <span style={{ opacity: 0.7 }}>字号:</span>
                {[
                  { s: 13, label: '小' },
                  { s: 16, label: '中' },
                  { s: 20, label: '大' },
                ].map((opt) => (
                  <button
                    key={opt.s}
                    type="button"
                    onClick={() => setFontSize(opt.s as any)}
                    style={{
                      background: fontSize === opt.s ? 'rgba(59, 130, 246, 0.3)' : 'transparent',
                      border: '1px solid ' + (fontSize === opt.s ? '#3b82f6' : 'rgba(255,255,255,0.15)'),
                      color: fontSize === opt.s ? '#60a5fa' : '#94a3b8',
                      borderRadius: '3px',
                      padding: '1px 6px',
                      cursor: 'pointer',
                      fontSize: '11px',
                    }}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

                            {/* 弹幕速度 */}
              <div style={{ display: 'flex', gap: '4px', alignItems: 'center' }}>
                <span style={{ opacity: 0.7 }}>速度:</span>
                {[
                  { sp: 8, label: '慢' },
                  { sp: 6, label: '中' },
                  { sp: 4, label: '快' },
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
                      padding: '1px 6px',
                      cursor: 'pointer',
                      fontSize: '11px',
                    }}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              {/* 透明度 */}
              <div style={{ display: 'flex', gap: '4px', alignItems: 'center' }}>
                <span style={{ opacity: 0.7 }}>透明度:</span>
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
                      padding: '1px 6px',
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
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          {onToggleComments && (
            <button
              type="button"
              onClick={onToggleComments}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
                background: isCommentsOpen ? '#3b82f6' : 'rgba(255, 255, 255, 0.14)',
                color: '#fff',
                border: isCommentsOpen ? '1px solid #60a5fa' : '1px solid rgba(255, 255, 255, 0.2)',
                borderRadius: '5px',
                padding: '3px 10px',
                fontSize: '12px',
                fontWeight: 600,
                cursor: 'pointer',
                transition: 'all 0.2s',
              }}
              title="查看所有评论（右侧抽屉，支持触底无限滚动加载）"
            >
              💬 {isCommentsOpen ? '收起评论' : '查看评论'}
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
              }}
            >
              嵌入模式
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
              }}
              title="支持在任意页面上拖放播放"
            >
              悬浮浮窗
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
              }}
            >
              网页全屏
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
              }}
            >
              退出全屏
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

export default DanmakuPlayer
