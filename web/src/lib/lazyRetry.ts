// 动态导入（React.lazy）分块加载容错与自动恢复工具：
// 解决前端重新构建（npm run build）后，已打开的浏览器标签页仍持有旧版 index.html、
// 切页请求已删除的旧哈希 JS chunk 时触发 "Failed to fetch dynamically imported module" 崩溃的问题。
import { lazy, type ComponentType, type LazyExoticComponent } from 'react'

const RELOAD_KEY = 'dy_chunk_reload_ts'
const RELOAD_COOLDOWN_MS = 15_000

export function isChunkLoadError(err: unknown): boolean {
  const msg =
    err instanceof Error
      ? `${err.name}: ${err.message}`
      : typeof err === 'string'
        ? err
        : String(err ?? '')
  return (
    /Failed to fetch dynamically imported module/i.test(msg) ||
    /Importing a module script failed/i.test(msg) ||
    /error loading dynamically imported module/i.test(msg) ||
    /Loading chunk [\w-]+ failed/i.test(msg) ||
    /ChunkLoadError/i.test(msg) ||
    /Unable to preload CSS/i.test(msg)
  )
}

/**
 * 带防死循环保护的一次性整页刷新（15 秒内最多自动刷新一次）。
 * 返回 true 表示已触发 reload；false 表示短时间内已刷过，避免死循环。
 */
export function triggerChunkReloadOnce(): boolean {
  if (typeof window === 'undefined') return false
  try {
    const now = Date.now()
    const last = Number(window.sessionStorage.getItem(RELOAD_KEY) || '0')
    if (Number.isFinite(last) && last > 0 && now - last < RELOAD_COOLDOWN_MS) {
      return false
    }
    window.sessionStorage.setItem(RELOAD_KEY, String(now))
  } catch {
    // sessionStorage 不可用时依然允许执行一次刷新
  }
  window.location.reload()
  return true
}

/**
 * 清除自动刷新节流标记（页面加载成功稳定后调用）。
 */
export function clearChunkReloadGuard(): void {
  if (typeof window === 'undefined') return
  try {
    const last = Number(window.sessionStorage.getItem(RELOAD_KEY) || '0')
    if (last > 0 && Date.now() - last >= RELOAD_COOLDOWN_MS) {
      window.sessionStorage.removeItem(RELOAD_KEY)
    }
  } catch {
    // ignore
  }
}

/**
 * 替代原生 React.lazy：
 * 1) 遇到动态 chunk 加载失败先延迟 350ms 重试一次（兼容短暂网络抖动或刚启动瞬间）；
 * 2) 若仍为分块失效错误，自动触发带防死循环保护的 reload 拉取最新 index.html；
 * 3) 若仍在冷却期内，则抛出交由 ErrorBoundary 展示友好中文恢复界面。
 */
export function lazyWithRetry<T extends ComponentType<any>>(
  importer: () => Promise<{ default: T }>,
): LazyExoticComponent<T> {
  return lazy(async () => {
    try {
      const mod = await importer()
      clearChunkReloadGuard()
      return mod
    } catch (firstErr) {
      if (!isChunkLoadError(firstErr)) throw firstErr
      await new Promise((resolve) => window.setTimeout(resolve, 350))
      try {
        const mod = await importer()
        clearChunkReloadGuard()
        return mod
      } catch (secondErr) {
        if (isChunkLoadError(secondErr) && triggerChunkReloadOnce()) {
          // 正在整页刷新，短暂挂起避免在跳转前闪烁红框 ErrorBoundary
          return new Promise<{ default: T }>(() => {})
        }
        throw secondErr
      }
    }
  })
}
