// 全局多平台聚合上下文（严格按登录租户 user.id 隔离持久化）。
//
// 负责：
//   * 拉取 GET /api/platforms 平台目录（未登录只含公开元数据，已登录附带本人账号数与插件数）
//   * 维护当前激活平台 activePlatform（'all' | 'douyin' | 'xiaohongshu' | 'bilibili' | ...）
//   * 为 AccountContext / App 侧栏 / Plugins 市场提供统一的平台过滤辅助函数

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react'
import type { ReactNode } from 'react'
import { api } from './api'
import { useAuth } from './AuthContext'
import type { PlatformSpec } from './types'

const STORAGE_PREFIX = 'console.activePlatform'

const FALLBACK_PLATFORMS: PlatformSpec[] = [
  {
    platform_id: 'douyin',
    name: '抖音',
    name_en: 'Douyin',
    icon: '🎵',
    color: '#fe2c55',
    status: 'active',
    description: '抖音短视频/图文解析、直播间监控录制、私信与评论区 AI 互动',
    auth_methods: ['qr', 'cookie', 'protocol', 'sms', 'pc'],
    capabilities: [
      'parse',
      'batch_scrape',
      'library',
      'my_content',
      'live_monitor',
      'live_record',
      'im_bot',
      'comment_ai',
      'lead_radar',
      'analytics',
    ],
    required_cookies: ['sessionid', 'UIFID'],
    optional_cookies: ['ttwid', 'msToken'],
    api_prefix: '/api',
    plugin_namespace: 'douyin',
    sort_order: 10,
  },
]

function storageKeyFor(userId: string): string {
  return userId ? `${STORAGE_PREFIX}:${userId}` : ''
}

function readStoredPlatform(userId: string): string {
  const k = storageKeyFor(userId)
  if (!k) return 'douyin'
  try {
    return localStorage.getItem(k) || 'douyin'
  } catch {
    return 'douyin'
  }
}

function writeStoredPlatform(userId: string, pid: string): void {
  const k = storageKeyFor(userId)
  if (!k) return
  try {
    if (pid) localStorage.setItem(k, pid)
    else localStorage.removeItem(k)
  } catch {
    /* ignore */
  }
}

export function normalizePluginPlatforms(item: {
  platform?: string
  platforms?: string[]
  manifest?: Record<string, unknown>
}): { platform: string; platforms: string[] } {
  const mf = (item?.manifest || {}) as Record<string, unknown>
  const rawPlat = String(item?.platform ?? mf.platform ?? '').trim().toLowerCase()
  const rawList = Array.isArray(item?.platforms)
    ? item.platforms
    : Array.isArray(mf.platforms)
      ? (mf.platforms as unknown[])
      : []
  const plats = Array.from(
    new Set(rawList.map((x) => String(x || '').trim().toLowerCase()).filter(Boolean)),
  )
  const plat =
    rawPlat || (!plats.length || plats.includes('*') || plats.includes('global') ? 'global' : plats[0])
  const finalList = plats.length ? plats : plat === 'global' ? ['*'] : [plat]
  return { platform: plat, platforms: finalList }
}

export function pluginMatchesPlatform(
  item: { platform?: string; platforms?: string[]; manifest?: Record<string, unknown> },
  targetPlatform: string,
  strict = false,
): boolean {
  const target = String(targetPlatform || '').trim().toLowerCase()
  if (!target || target === 'all') return true
  const { platform, platforms } = normalizePluginPlatforms(item)
  const isGlobal = platform === 'global' || platforms.includes('*') || platforms.includes('global')
  if (target === 'global') return isGlobal
  const explicit = platform === target || platforms.includes(target)
  return strict ? explicit : isGlobal || explicit
}

export function formatPlatformBadge(
  platform: string | undefined,
  platformsList: PlatformSpec[],
  supported?: string[],
): { label: string; icon: string; tone: 'info' | 'ok' | 'neutral' | 'warn' } {
  const p = String(platform || 'global').trim().toLowerCase() || 'global'
  if (p === 'global' || (supported && supported.includes('*'))) {
    const hasDouyin = supported && supported.includes('douyin') && !supported.includes('*')
    return {
      label: hasDouyin ? '跨平台 · 含抖音' : '全平台通用',
      icon: '🌐',
      tone: 'info',
    }
  }
  const found = platformsList.find((x) => x.platform_id === p)
  if (found) {
    return {
      label: `${found.name}专属`,
      icon: found.icon || '🔌',
      tone: found.status === 'active' ? 'ok' : 'warn',
    }
  }
  return { label: p, icon: '🔌', tone: 'neutral' }
}

interface PlatformsApiResp {
  ok?: boolean
  default_platform?: string
  global_plugin_count?: number
  total_accounts?: number
  platforms?: PlatformSpec[]
}

interface PlatformContextValue {
  platforms: PlatformSpec[]
  activePlatform: string
  activePlatformMeta: PlatformSpec | null
  globalPluginCount: number
  loading: boolean
  setActivePlatform: (pid: string) => void
  reloadPlatforms: () => void
  getPlatformMeta: (pid?: string) => PlatformSpec | null
}

const PlatformContext = createContext<PlatformContextValue | null>(null)

export function PlatformProvider(props: { children: ReactNode }) {
  const { isAuthenticated, user } = useAuth()
  const userId = isAuthenticated && user?.id ? String(user.id) : ''

  const [platforms, setPlatforms] = useState<PlatformSpec[]>(FALLBACK_PLATFORMS)
  const [globalPluginCount, setGlobalPluginCount] = useState(0)
  const [activePlatform, setActivePlatformState] = useState<string>('douyin')
  const [loading, setLoading] = useState<boolean>(true)
  const [tick, setTick] = useState(0)

  // 切换控制台租户或退出登录时，重置为该租户自己的平台偏好（未登录固定 douyin）
  useEffect(() => {
    if (!isAuthenticated || !userId) {
      setActivePlatformState('douyin')
      return
    }
    setActivePlatformState(readStoredPlatform(userId))
  }, [isAuthenticated, userId])

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    api
      .get<PlatformsApiResp>('/api/platforms')
      .then((res) => {
        if (cancelled) return
        const list =
          Array.isArray(res?.platforms) && res.platforms.length > 0
            ? res.platforms
            : FALLBACK_PLATFORMS
        setPlatforms(list)
        setGlobalPluginCount(Number(res?.global_plugin_count || 0))
        setActivePlatformState((cur) => {
          if (cur === 'all') return 'all'
          if (list.some((p) => p.platform_id === cur)) return cur
          return res?.default_platform || list[0]?.platform_id || 'douyin'
        })
      })
      .catch(() => {
        if (!cancelled) setPlatforms(FALLBACK_PLATFORMS)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [isAuthenticated, userId, tick])

  useEffect(() => {
    const onChanged = () => setTick((n) => n + 1)
    window.addEventListener('plugin:changed', onChanged)
    window.addEventListener('platform:changed', onChanged)
    return () => {
      window.removeEventListener('plugin:changed', onChanged)
      window.removeEventListener('platform:changed', onChanged)
    }
  }, [])

  const setActivePlatform = useCallback(
    (pid: string) => {
      const next = String(pid || 'douyin').trim().toLowerCase() || 'douyin'
      if (next !== 'all' && !platforms.some((p) => p.platform_id === next)) {
        return
      }
      setActivePlatformState(next)
      if (userId) writeStoredPlatform(userId, next)
    },
    [platforms, userId],
  )

  const reloadPlatforms = useCallback(() => setTick((n) => n + 1), [])

  const getPlatformMeta = useCallback(
    (pid?: string): PlatformSpec | null => {
      const key = String(pid || 'douyin').trim().toLowerCase()
      return platforms.find((p) => p.platform_id === key) ?? null
    },
    [platforms],
  )

  const activePlatformMeta = useMemo(
    () => (activePlatform === 'all' ? null : getPlatformMeta(activePlatform)),
    [activePlatform, getPlatformMeta],
  )

  const value = useMemo<PlatformContextValue>(
    () => ({
      platforms,
      activePlatform,
      activePlatformMeta,
      globalPluginCount,
      loading,
      setActivePlatform,
      reloadPlatforms,
      getPlatformMeta,
    }),
    [
      platforms,
      activePlatform,
      activePlatformMeta,
      globalPluginCount,
      loading,
      setActivePlatform,
      reloadPlatforms,
      getPlatformMeta,
    ],
  )

  return <PlatformContext.Provider value={value}>{props.children}</PlatformContext.Provider>
}

export function usePlatform(): PlatformContextValue {
  const ctx = useContext(PlatformContext)
  if (!ctx) throw new Error('usePlatform must be used inside <PlatformProvider>')
  return ctx
}
