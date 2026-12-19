/**
 * rAF 节流批处理器：将高频 SSE token chunk 合并为每帧最多一次 React 状态提交，
 * 避免 2,000+ 行反代工作台组件在每个 token 到达时全量重渲染。
 */
export interface RafBatcher<T> {
  /** 暂存最新快照并预约下一渲染帧统一刷出 */
  schedule: (value: T) => void
  /** 立即刷出尚未提交的最新快照（用于流结束、出错或切换阶段时保证最终状态完整） */
  flushNow: () => void
  /** 取消挂起的渲染帧与未刷出快照（用于卸载或中止时清理） */
  cancel: () => void
}

export function createRafBatcher<T>(flush: (latest: T) => void): RafBatcher<T> {
  let frameId: number | null = null
  let timerId: ReturnType<typeof setTimeout> | null = null
  let hasPending = false
  let pendingValue: T | undefined

  const cancelScheduled = () => {
    if (frameId !== null && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(frameId)
    }
    frameId = null
    if (timerId !== null) {
      clearTimeout(timerId)
      timerId = null
    }
  }

  const commit = () => {
    frameId = null
    timerId = null
    if (!hasPending) return
    hasPending = false
    const value = pendingValue as T
    pendingValue = undefined
    flush(value)
  }

  return {
    schedule(value: T) {
      pendingValue = value
      hasPending = true
      if (frameId !== null || timerId !== null) return
      if (typeof requestAnimationFrame === 'function') {
        frameId = requestAnimationFrame(commit)
      } else {
        timerId = setTimeout(commit, 16)
      }
    },
    flushNow() {
      cancelScheduled()
      if (!hasPending) return
      hasPending = false
      const value = pendingValue as T
      pendingValue = undefined
      flush(value)
    },
    cancel() {
      cancelScheduled()
      hasPending = false
      pendingValue = undefined
    },
  }
}
