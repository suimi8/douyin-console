// 主题管理：夜间(默认) / 白天 / 自适应(跟随系统)。
// 持久化到 localStorage；auto 模式监听系统 prefers-color-scheme 实时切换。

export type ThemeMode = 'dark' | 'light' | 'auto'

export interface ThemeTokens {
  mode: 'dark' | 'light'
  bg: string
  bg2: string
  bg3: string
  bg4: string
  line: string
  lineSoft: string
  lineStrong: string
  fg: string
  fg2: string
  fg3: string
  ok: string
  warn: string
  bad: string
  info: string
  accent: string
  accentSolid: string
}

export const THEME_TOKENS: Record<'dark' | 'light', ThemeTokens> = {
  dark: {
    mode: 'dark',
    bg: '#0b0f17',
    bg2: '#111827',
    bg3: '#1e293b',
    bg4: '#283548',
    line: 'rgba(255, 255, 255, 0.08)',
    lineSoft: 'rgba(255, 255, 255, 0.04)',
    lineStrong: 'rgba(255, 255, 255, 0.16)',
    fg: '#f8fafc',
    fg2: '#94a3b8',
    fg3: '#64748b',
    ok: '#10b981',
    warn: '#f59e0b',
    bad: '#f43f5e',
    info: '#0ea5e9',
    accent: '#60a5fa',
    accentSolid: '#3b82f6',
  },
  light: {
    mode: 'light',
    bg: '#f8fafc',
    bg2: '#ffffff',
    bg3: '#f1f5f9',
    bg4: '#e2e8f0',
    line: 'rgba(15, 23, 42, 0.08)',
    lineSoft: 'rgba(15, 23, 42, 0.04)',
    lineStrong: 'rgba(15, 23, 42, 0.16)',
    fg: '#0f172a',
    fg2: '#475569',
    fg3: '#94a3b8',
    ok: '#059669',
    warn: '#d97706',
    bad: '#e11d48',
    info: '#0284c7',
    accent: '#2563eb',
    accentSolid: '#2563eb',
  },
}

const KEY = 'console.theme'
let media: MediaQueryList | null = null
const listeners = new Set<(effective: 'dark' | 'light') => void>()
let themeSwitchRaf1 = 0
let themeSwitchRaf2 = 0

export function getThemeMode(): ThemeMode {
  const v = localStorage.getItem(KEY)
  return v === 'light' || v === 'dark' || v === 'auto' ? v : 'dark'
}

export function effectiveTheme(): 'dark' | 'light' {
  const mode = getThemeMode()
  if (mode !== 'auto') return mode
  return window.matchMedia?.('(prefers-color-scheme: light)').matches
    ? 'light'
    : 'dark'
}

export function getEffectiveTokens(): ThemeTokens {
  return THEME_TOKENS[effectiveTheme()]
}

function updateThemeColorMeta(theme: 'dark' | 'light'): void {
  if (typeof document === 'undefined') return
  const color = THEME_TOKENS[theme].bg
  let meta = document.querySelector('meta[name="theme-color"]')
  if (!meta) {
    meta = document.createElement('meta')
    meta.setAttribute('name', 'theme-color')
    document.head.appendChild(meta)
  }
  meta.setAttribute('content', color)
}

function apply(): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  const t = effectiveTheme()
  const isSwitching = root.hasAttribute('data-theme')
  if (isSwitching) {
    if (themeSwitchRaf1 && typeof window !== 'undefined' && typeof window.cancelAnimationFrame === 'function') {
      window.cancelAnimationFrame(themeSwitchRaf1)
      themeSwitchRaf1 = 0
    }
    if (themeSwitchRaf2 && typeof window !== 'undefined' && typeof window.cancelAnimationFrame === 'function') {
      window.cancelAnimationFrame(themeSwitchRaf2)
      themeSwitchRaf2 = 0
    }
    root.classList.add('theme-switching')
  }
  root.setAttribute('data-theme', t)
  root.style.colorScheme = t
  updateThemeColorMeta(t)
  for (const fn of listeners) fn(t)
  if (isSwitching) {
    // 强制同步重排，确保新主题样式在禁用 transition 状态下原子落盘
    void root.offsetHeight
    if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
      themeSwitchRaf1 = window.requestAnimationFrame(() => {
        themeSwitchRaf1 = 0
        themeSwitchRaf2 = window.requestAnimationFrame(() => {
          themeSwitchRaf2 = 0
          root.classList.remove('theme-switching')
        })
      })
    } else {
      root.classList.remove('theme-switching')
    }
  }
}

export function setThemeMode(mode: ThemeMode): void {
  localStorage.setItem(KEY, mode)
  // auto 模式挂系统监听；其它模式清掉
  if (mode === 'auto' && !media && typeof window !== 'undefined' && window.matchMedia) {
    media = window.matchMedia('(prefers-color-scheme: light)')
    media.addEventListener('change', apply)
  }
  apply()
}

/** 供 React 组件订阅当前生效主题（auto 下会随系统变化）。 */
export function onEffectiveTheme(fn: (t: 'dark' | 'light') => void): () => void {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

/** 应用启动时调用一次。 */
export function initTheme(): void {
  apply()
  if (getThemeMode() === 'auto' && typeof window !== 'undefined' && window.matchMedia) {
    media = window.matchMedia('(prefers-color-scheme: light)')
    media.addEventListener('change', apply)
  }
}
