import { useSyncExternalStore } from 'react'

export type BackgroundTaskKind = 'ai_generate' | 'analysis' | 'scrape' | 'other'
export type BackgroundTaskStatus = 'running' | 'done' | 'error'

export interface BackgroundTaskItem {
  id: string
  ownerId: string
  kind: BackgroundTaskKind
  title: string
  status: BackgroundTaskStatus
  detail?: string
  /** 点击「查看」时跳转的路由路径 */
  route?: string
  updatedAt: number
}

const STORAGE_PREFIX = 'ui.bgtasks.v1:'
const MAX_TASKS_PER_OWNER = 30
const VALID_KINDS = new Set<BackgroundTaskKind>(['ai_generate', 'analysis', 'scrape', 'other'])
const VALID_STATUSES = new Set<BackgroundTaskStatus>(['running', 'done', 'error'])

function sanitizeStoredTasks(raw: unknown, ownerId: string): BackgroundTaskItem[] {
  if (!Array.isArray(raw)) return []
  const items: BackgroundTaskItem[] = []
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object') continue
    const rec = entry as Record<string, unknown>
    if (typeof rec.id !== 'string' || !rec.id) continue
    if (typeof rec.title !== 'string') continue
    const kind = VALID_KINDS.has(rec.kind as BackgroundTaskKind)
      ? (rec.kind as BackgroundTaskKind)
      : 'other'
    const status = VALID_STATUSES.has(rec.status as BackgroundTaskStatus)
      ? (rec.status as BackgroundTaskStatus)
      : 'done'
    items.push({
      id: rec.id,
      ownerId,
      kind,
      title: rec.title,
      status,
      detail: typeof rec.detail === 'string' ? rec.detail : undefined,
      route: typeof rec.route === 'string' ? rec.route : undefined,
      updatedAt: typeof rec.updatedAt === 'number' && Number.isFinite(rec.updatedAt) ? rec.updatedAt : Date.now(),
    })
  }
  return items.slice(0, MAX_TASKS_PER_OWNER)
}

function loadAllFromSession(): BackgroundTaskItem[] {
  if (typeof sessionStorage === 'undefined') return []
  const restored: BackgroundTaskItem[] = []
  try {
    for (let i = 0; i < sessionStorage.length; i++) {
      const k = sessionStorage.key(i)
      if (!k || !k.startsWith(STORAGE_PREFIX)) continue
      const ownerId = k.slice(STORAGE_PREFIX.length)
      if (!ownerId) continue
      const raw = sessionStorage.getItem(k)
      if (!raw) continue
      try {
        restored.push(...sanitizeStoredTasks(JSON.parse(raw), ownerId))
      } catch {}
    }
  } catch {}
  return restored
}

let tasks: BackgroundTaskItem[] = loadAllFromSession()
const listeners = new Set<() => void>()

function persistOwner(ownerId: string): void {
  if (!ownerId || typeof sessionStorage === 'undefined') return
  const key = `${STORAGE_PREFIX}${ownerId}`
  const ownerTasks = tasks.filter((t) => t.ownerId === ownerId).slice(0, MAX_TASKS_PER_OWNER)
  try {
    if (ownerTasks.length === 0) {
      sessionStorage.removeItem(key)
    } else {
      sessionStorage.setItem(key, JSON.stringify(ownerTasks))
    }
  } catch {}
}

function emit(): void {
  listeners.forEach((fn) => fn())
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

function getSnapshot(): BackgroundTaskItem[] {
  return tasks
}

export function upsertBackgroundTask(item: Omit<BackgroundTaskItem, 'updatedAt'>): void {
  const ownerId = String(item.ownerId || '')
  const nextItem: BackgroundTaskItem = { ...item, ownerId, updatedAt: Date.now() }
  const withoutExisting = tasks.filter((t) => !(t.id === nextItem.id && t.ownerId === ownerId))
  const ownerTasks = [nextItem, ...withoutExisting.filter((t) => t.ownerId === ownerId)].slice(
    0,
    MAX_TASKS_PER_OWNER,
  )
  const otherTasks = withoutExisting.filter((t) => t.ownerId !== ownerId)
  tasks = [...ownerTasks, ...otherTasks]
  persistOwner(ownerId)
  emit()
}

export function updateBackgroundTask(
  id: string,
  patch: Partial<Pick<BackgroundTaskItem, 'status' | 'detail' | 'title' | 'route'>>,
  ownerId?: string | number | null,
): void {
  const ownerKey = ownerId !== undefined && ownerId !== null && String(ownerId) !== '' ? String(ownerId) : null
  const idx = tasks.findIndex((t) => t.id === id && (ownerKey === null || t.ownerId === ownerKey))
  if (idx < 0) return
  const updated: BackgroundTaskItem = { ...tasks[idx], ...patch, updatedAt: Date.now() }
  tasks = [...tasks.slice(0, idx), updated, ...tasks.slice(idx + 1)]
  persistOwner(updated.ownerId)
  emit()
}

export function removeBackgroundTask(id: string, ownerId?: string | number | null): void {
  const ownerKey = ownerId !== undefined && ownerId !== null && String(ownerId) !== '' ? String(ownerId) : null
  const affectedOwners = new Set<string>()
  const next = tasks.filter((t) => {
    const matched = t.id === id && (ownerKey === null || t.ownerId === ownerKey)
    if (matched) affectedOwners.add(t.ownerId)
    return !matched
  })
  if (next.length !== tasks.length) {
    tasks = next
    affectedOwners.forEach((oid) => persistOwner(oid))
    emit()
  }
}

export function clearFinishedBackgroundTasks(ownerId: string): void {
  const key = String(ownerId || '')
  const next = tasks.filter((t) => t.ownerId !== key || t.status === 'running')
  if (next.length !== tasks.length) {
    tasks = next
    persistOwner(key)
    emit()
  }
}

export function clearBackgroundTasks(ownerId?: string | number | null): void {
  const ownerKey = ownerId !== undefined && ownerId !== null && String(ownerId) !== '' ? String(ownerId) : null
  if (ownerKey !== null) {
    const next = tasks.filter((t) => t.ownerId !== ownerKey)
    try {
      if (typeof sessionStorage !== 'undefined') {
        sessionStorage.removeItem(`${STORAGE_PREFIX}${ownerKey}`)
      }
    } catch {}
    if (next.length !== tasks.length) {
      tasks = next
      emit()
    }
    return
  }
  const hadTasks = tasks.length > 0
  tasks = []
  try {
    if (typeof sessionStorage !== 'undefined') {
      const keysToRemove: string[] = []
      for (let i = 0; i < sessionStorage.length; i++) {
        const k = sessionStorage.key(i)
        if (k && k.startsWith(STORAGE_PREFIX)) keysToRemove.push(k)
      }
      for (const k of keysToRemove) sessionStorage.removeItem(k)
    }
  } catch {}
  if (hadTasks) emit()
}

export function useBackgroundTasks(ownerId?: string | number | null): BackgroundTaskItem[] {
  const all = useSyncExternalStore(subscribe, getSnapshot, getSnapshot)
  if (!ownerId) return []
  const key = String(ownerId)
  return all.filter((t) => t.ownerId === key)
}
