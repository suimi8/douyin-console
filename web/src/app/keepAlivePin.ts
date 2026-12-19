import { createContext, createElement, useContext, useEffect, useId } from 'react'
import type { ReactNode } from 'react'

// 全局 KeepAlive 免回收钉选注册表：path -> Set<pinKey>
// 同一页面内允许多个独立任务同时钉选，只有全部释放后才解除豁免。
const pinnedRegistry = new Map<string, Set<string>>()

export function pinKeepAlivePage(path: string, key: string): void {
  const p = String(path || '').trim()
  const k = String(key || '').trim()
  if (!p || !k) return
  let keys = pinnedRegistry.get(p)
  if (!keys) {
    keys = new Set<string>()
    pinnedRegistry.set(p, keys)
  }
  keys.add(k)
}

export function unpinKeepAlivePage(path: string, key: string): void {
  const p = String(path || '').trim()
  const k = String(key || '').trim()
  if (!p || !k) return
  const keys = pinnedRegistry.get(p)
  if (!keys) return
  keys.delete(k)
  if (keys.size === 0) pinnedRegistry.delete(p)
}

export function isPagePinned(path: string): boolean {
  const p = String(path || '').trim()
  if (!p) return false
  const keys = pinnedRegistry.get(p)
  return Boolean(keys && keys.size > 0)
}

export function getPinnedPages(): string[] {
  return Array.from(pinnedRegistry.keys())
}

export function clearAllKeepAlivePins(): void {
  pinnedRegistry.clear()
}

const KeepAliveSlotContext = createContext<string>('')

export function KeepAliveSlotProvider(props: { path: string; children: ReactNode }) {
  return createElement(KeepAliveSlotContext.Provider, { value: props.path }, props.children)
}

export function useKeepAliveSlotPath(): string {
  return useContext(KeepAliveSlotContext)
}

/**
 * 声明当前所在 KeepAlive 页面存在进行中任务或未保存编辑态，
 * 当 busy=true 时永久豁免 LRU 回收，直至 busy 变为 false 或组件卸载。
 */
export function useKeepAlivePin(
  busy: boolean,
  options?: { path?: string; key?: string },
): void {
  const slotPath = useKeepAliveSlotPath()
  const autoKey = useId()
  const targetPath = options?.path || slotPath
  const pinKey = options?.key || autoKey

  useEffect(() => {
    if (!busy || !targetPath) return
    pinKeepAlivePage(targetPath, pinKey)
    return () => {
      unpinKeepAlivePage(targetPath, pinKey)
    }
  }, [busy, targetPath, pinKey])
}
