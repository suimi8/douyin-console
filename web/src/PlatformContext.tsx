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
import { getLang, t, useLang, type Lang } from './i18n'
import type { PlatformSpec } from './types'
import { knownPlatformDescription, knownPlatformName } from './lib/pluginI18n'

const STORAGE_PREFIX = 'console.activePlatform'

function buildFallbackPlatforms(): PlatformSpec[] {
  return [
    {
      platform_id: 'douyin',
      name: t('chrome.platform.douyinName'),
      name_en: 'Douyin',
      icon: '🎵',
      color: '#fe2c55',
      status: 'active',
      description: t('chrome.platform.douyinDesc'),
      description_en: 'Douyin video/image parsing, live room monitoring & recording, and AI DM/comment engagement',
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
}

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

export { normalizePluginPlatforms, pluginMatchesPlatform } from './lib/pluginRegistry'

export function platformDisplayName(
  meta: { name?: string; name_en?: string; platform_id?: string } | null | undefined,
  lang: Lang = getLang(),
): string {
  if (!meta) return ''
  const known = knownPlatformName(meta.platform_id, lang)
  if (known) return known
  if (lang === 'en') {
    return (meta.name_en || meta.name || meta.platform_id || '').trim()
  }
  return (meta.name || meta.name_en || meta.platform_id || '').trim()
}

export function platformDisplayDesc(
  meta: { description?: string; description_en?: string; platform_id?: string } | null | undefined,
  lang: Lang = getLang(),
): string {
  if (!meta) return ''
  const known = knownPlatformDescription(meta.platform_id, lang)
  if (known) return known
  if (lang === 'en') {
    return (meta.description_en || meta.description || '').trim()
  }
  return (meta.description || meta.description_en || '').trim()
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
      label: hasDouyin ? t('chrome.platform.badgeCrossDouyin') : t('chrome.platform.badgeGlobal'),
      icon: '🌐',
      tone: 'info',
    }
  }
  const found = platformsList.find((x) => x.platform_id === p)
  if (found) {
    return {
      label: t('chrome.platform.badgeExclusive', { name: platformDisplayName(found) }),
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
  const [lang] = useLang()
  const { isAuthenticated, user } = useAuth()
  const userId = isAuthenticated && user?.id ? String(user.id) : ''

  const [fetchedPlatforms, setFetchedPlatforms] = useState<PlatformSpec[] | null>(null)
  const platforms = useMemo(
    () => (fetchedPlatforms && fetchedPlatforms.length > 0 ? fetchedPlatforms : buildFallbackPlatforms()),
    [fetchedPlatforms, lang],
  )
  const [globalPluginCount, setGlobalPluginCount] = useState(0)
  const [platformState, setPlatformState] = useState<{ ownerId: string; platform: string }>(() => ({
    ownerId: userId,
    platform: userId ? readStoredPlatform(userId) : 'douyin',
  }))
  const [loading, setLoading] = useState<boolean>(true)
  const [tick, setTick] = useState(0)

  // 同步按租户隔离：在 userId 刚变化、useEffect 尚未执行的首帧，也绝不暴露上一位租户的平台选择
  const activePlatform =
    platformState.ownerId === userId
      ? platformState.platform
      : userId
        ? readStoredPlatform(userId)
        : 'douyin'

  // 切换控制台租户或退出登录时，同步内部状态到该租户自己的平台偏好（未登录固定 douyin）
  useEffect(() => {
    const nextPlatform = isAuthenticated && userId ? readStoredPlatform(userId) : 'douyin'
    setPlatformState((prev) =>
      prev.ownerId === userId && prev.platform === nextPlatform
        ? prev
        : { ownerId: userId, platform: nextPlatform },
    )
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
            : null
        setFetchedPlatforms(list)
        const effectiveList = list ?? buildFallbackPlatforms()
        setGlobalPluginCount(Number(res?.global_plugin_count || 0))
        setPlatformState((cur) => {
          const base = cur.ownerId === userId ? cur.platform : userId ? readStoredPlatform(userId) : 'douyin'
          let resolved = base
          if (base !== 'all' && !effectiveList.some((p) => p.platform_id === base)) {
            resolved = res?.default_platform || effectiveList[0]?.platform_id || 'douyin'
          }
          if (cur.ownerId === userId && cur.platform === resolved) return cur
          return { ownerId: userId, platform: resolved }
        })
      })
      .catch(() => {
        if (!cancelled) setFetchedPlatforms(null)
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
      setPlatformState({ ownerId: userId, platform: next })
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
