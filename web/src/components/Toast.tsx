// 全局右下角消息提示（Toast）通知中心：
// - 固定右下角展示，默认保持 5 秒自动消失（鼠标悬停暂停倒计时），支持点击关闭；
// - 最多同时展开展示 4 条消息，超过 4 条自动折叠到可展开/清空的折叠胶囊中；
// - 模块级外部 store，组件内外均可直接调用 toast.info / success / warn / error。
import { useEffect, useState, useSyncExternalStore } from 'react'
import { createPortal } from 'react-dom'
import { t, useLang } from '../i18n'

export type ToastTone = 'info' | 'success' | 'warn' | 'error'

export interface ToastItem {
  id: string
  tone: ToastTone
  title?: string
  message: string
  durationMs: number
  createdAt: number
  paused?: boolean
}

export interface ToastOptions {
  tone?: ToastTone
  title?: string
  durationMs?: number
}

const DEFAULT_DURATION_MS = 5000
const MAX_VISIBLE = 4

let items: ToastItem[] = []
let seq = 0
const listeners = new Set<() => void>()
const timers = new Map<string, { handle: number; remaining: number; startedAt: number }>()

function emit() {
  for (const fn of listeners) fn()
}

function subscribe(fn: () => void) {
  listeners.add(fn)
  return () => {
    listeners.delete(fn)
  }
}

function getSnapshot(): ToastItem[] {
  return items
}

function clearTimer(id: string) {
  const rec = timers.get(id)
  if (rec) {
    window.clearTimeout(rec.handle)
    timers.delete(id)
  }
}

function scheduleDismiss(id: string, ms: number) {
  if (typeof window === 'undefined' || ms <= 0) return
  clearTimer(id)
  const startedAt = Date.now()
  const handle = window.setTimeout(() => {
    dismiss(id)
  }, ms)
  timers.set(id, { handle, remaining: ms, startedAt })
}

function pause(id: string) {
  const rec = timers.get(id)
  if (!rec) return
  window.clearTimeout(rec.handle)
  const elapsed = Date.now() - rec.startedAt
  rec.remaining = Math.max(800, rec.remaining - elapsed)
  timers.set(id, { ...rec, handle: 0 })
  items = items.map((it) => (it.id === id ? { ...it, paused: true } : it))
  emit()
}

function resume(id: string) {
  const rec = timers.get(id)
  if (!rec || rec.handle !== 0) return
  items = items.map((it) => (it.id === id ? { ...it, paused: false } : it))
  emit()
  scheduleDismiss(id, rec.remaining)
}

function dismiss(id: string) {
  clearTimer(id)
  const next = items.filter((it) => it.id !== id)
  if (next.length !== items.length) {
    items = next
    emit()
  }
}

function clear() {
  for (const id of Array.from(timers.keys())) clearTimer(id)
  if (items.length) {
    items = []
    emit()
  }
}

function show(message: string, opts?: ToastOptions): string {
  const text = String(message ?? '').trim()
  if (!text) return ''
  const tone: ToastTone = opts?.tone ?? 'info'
  const durationMs = opts?.durationMs ?? DEFAULT_DURATION_MS
  const id = `toast-${Date.now()}-${++seq}`
  const next: ToastItem = {
    id,
    tone,
    title: opts?.title,
    message: text,
    durationMs,
    createdAt: Date.now(),
  }
  // 新消息排在最前（紧贴右下角最醒目位置），最多保留 30 条以防内存堆积
  items = [next, ...items].slice(0, 30)
  emit()
  scheduleDismiss(id, durationMs)
  return id
}

export const toast = {
  show,
  info: (message: string, opts?: Omit<ToastOptions, 'tone'>) => show(message, { ...opts, tone: 'info' }),
  success: (message: string, opts?: Omit<ToastOptions, 'tone'>) => show(message, { ...opts, tone: 'success' }),
  warn: (message: string, opts?: Omit<ToastOptions, 'tone'>) => show(message, { ...opts, tone: 'warn' }),
  error: (message: string, opts?: Omit<ToastOptions, 'tone'>) => show(message, { ...opts, tone: 'error' }),
  dismiss,
  clear,
}

const TONE_ICON: Record<ToastTone, string> = {
  info: 'ℹ️',
  success: '✅',
  warn: '⚠️',
  error: '❌',
}

const TONE_TITLE_KEY: Record<ToastTone, string> = {
  info: 'shell.toast.info',
  success: 'shell.toast.success',
  warn: 'shell.toast.warn',
  error: 'shell.toast.error',
}

export function ToastViewport() {
  useLang()
  const list = useSyncExternalStore(subscribe, getSnapshot, getSnapshot)
  const [expanded, setExpanded] = useState(false)

  useEffect(() => {
    if (list.length <= MAX_VISIBLE && expanded) {
      setExpanded(false)
    }
  }, [list.length, expanded])

  if (typeof document === 'undefined' || list.length === 0) return null

  const hiddenCount = Math.max(0, list.length - MAX_VISIBLE)
  const visibleItems = expanded ? list : list.slice(0, MAX_VISIBLE)

  return createPortal(
    <div className="toast-viewport" role="region" aria-label={t('shell.toast.regionAria')} aria-live="polite">
      {hiddenCount > 0 && (
        <div className="toast-overflow-bar">
          <button
            type="button"
            className="toast-overflow-btn"
            onClick={() => setExpanded((v) => !v)}
          >
            {expanded
              ? t('shell.toast.collapse', { count: list.length })
              : t('shell.toast.expand', { count: hiddenCount })}
          </button>
          <button
            type="button"
            className="toast-overflow-clear"
            onClick={() => {
              setExpanded(false)
              toast.clear()
            }}
          >
            {t('shell.toast.clearAll')}
          </button>
        </div>
      )}
      <div className={expanded ? 'toast-stack toast-stack-expanded' : 'toast-stack'}>
        {visibleItems.map((it) => (
          <div
            key={it.id}
            className={`toast-card toast-tone-${it.tone}`}
            role={it.tone === 'error' ? 'alert' : 'status'}
            onMouseEnter={() => pause(it.id)}
            onMouseLeave={() => resume(it.id)}
          >
            <span className="toast-icon" aria-hidden>{TONE_ICON[it.tone]}</span>
            <div className="toast-body">
              <div className="toast-title">{it.title || t(TONE_TITLE_KEY[it.tone])}</div>
              <div className="toast-msg">{it.message}</div>
            </div>
            <button
              type="button"
              className="toast-close"
              aria-label={t('shell.toast.closeAria')}
              onClick={() => toast.dismiss(it.id)}
            >
              ×
            </button>
            <span
              className="toast-progress"
              style={{
                animationDuration: `${it.durationMs}ms`,
                animationPlayState: it.paused ? 'paused' : 'running',
              }}
            />
          </div>
        ))}
      </div>
    </div>,
    document.body,
  )
}
