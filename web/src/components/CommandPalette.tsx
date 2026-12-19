import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '../AuthContext'
import { t, useLang } from '../i18n'
import { platformDisplayDesc, platformDisplayName, usePlatform } from '../PlatformContext'
import { usePermissions } from '../hooks/usePermissions'
import { useViewMode } from '../hooks/useViewMode'
import { formatPluginSidebarLabel } from '../lib/pluginRegistry'
import type { InstalledPluginRecord } from '../pages/PluginPageView'
import '../styles/command-palette.css'

const splitKw = (s: string): string[] => s.split(',').filter(Boolean)

export const OPEN_COMMAND_PALETTE_EVENT = 'ui:open-command-palette'

export function openCommandPalette(): void {
  window.dispatchEvent(new CustomEvent(OPEN_COMMAND_PALETTE_EVENT))
}

interface CommandItem {
  id: string
  group: string
  title: string
  desc: string
  icon: string
  keywords: string[]
  to: string
  /** 若指定平台且与当前平台不同，仅在用户主动搜索命中时显示，点击后先切换平台再跳转 */
  targetPlatform?: string
  targetPlatformName?: string
}

interface PluginRouteLite {
  canonicalId: string
  plugin?: InstalledPluginRecord
}

export default function CommandPalette(props: { routes: PluginRouteLite[] }) {
  const [lang] = useLang()
  const { isAuthenticated } = useAuth()
  const { activePlatform, activePlatformMeta, platforms, setActivePlatform } = usePlatform()
  const { can, isAdmin } = usePermissions()
  const { previewAsUser } = useViewMode()
  const navigate = useNavigate()

  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [activeIdx, setActiveIdx] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const lastFocusedRef = useRef<HTMLElement | null>(null)

  const close = useCallback(() => {
    setOpen(false)
    setQuery('')
    setActiveIdx(0)
    requestAnimationFrame(() => {
      lastFocusedRef.current?.focus()
    })
  }, [])

  const openPalette = useCallback(() => {
    if (!isAuthenticated) return
    lastFocusedRef.current = document.activeElement as HTMLElement | null
    setOpen(true)
    setQuery('')
    setActiveIdx(0)
  }, [isAuthenticated])

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        if (!isAuthenticated) return
        e.preventDefault()
        setOpen((prev) => {
          if (prev) {
            setQuery('')
            return false
          }
          lastFocusedRef.current = document.activeElement as HTMLElement | null
          setActiveIdx(0)
          return true
        })
      }
    }
    const onOpenEvent = () => openPalette()
    window.addEventListener('keydown', onKeyDown)
    window.addEventListener(OPEN_COMMAND_PALETTE_EVENT, onOpenEvent)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      window.removeEventListener(OPEN_COMMAND_PALETTE_EVENT, onOpenEvent)
    }
  }, [isAuthenticated, openPalette])

  useEffect(() => {
    if (open) {
      requestAnimationFrame(() => inputRef.current?.focus())
    }
  }, [open])

  const allItems = useMemo<CommandItem[]>(() => {
    if (!isAuthenticated) return []
    const items: CommandItem[] = []
    const isAllScope = activePlatform === 'all'
    const isDouyinScope = isAllScope || activePlatform === 'douyin'
    const isXhsScope = isAllScope || activePlatform === 'xiaohongshu'
    const activePlatLabel = platformDisplayName(activePlatformMeta, lang) || activePlatform
    const douyinMeta = platforms.find((p) => p.platform_id === 'douyin')
    const douyinLabel = platformDisplayName(douyinMeta, lang) || t('chrome.platform.douyinName')

    // 1. 当前工作台高频动作
    items.push({
      id: 'dash',
      group: t('chrome.cmdk.grpWorkspace'),
      title: isAllScope ? t('chrome.cmdk.dashAllTitle') : t('chrome.cmdk.dashPlatTitle', { name: activePlatLabel }),
      desc: t('chrome.cmdk.dashDesc'),
      icon: '🏠',
      keywords: splitKw(t('chrome.cmdk.kw.dash')),
      to: '/dashboard',
    })

    // 抖音工作流：仅在「全部平台聚合」或「抖音」子视图展示（具体其他子平台严禁出现任何无关平台入口）
    if (isDouyinScope) {
      items.push(
        {
          id: 'dy-parse',
          group: t('chrome.cmdk.grpContent'),
          title: t('chrome.cmdk.dyParseTitle'),
          desc: t('chrome.cmdk.dyParseDesc'),
          icon: '🔍',
          keywords: splitKw(t('chrome.cmdk.kw.dyParse')),
          to: '/content?tab=parse',
          targetPlatform: isAllScope ? 'douyin' : undefined,
          targetPlatformName: isAllScope ? douyinLabel : undefined,
        },
        {
          id: 'dy-publish',
          group: t('chrome.cmdk.grpContent'),
          title: t('chrome.cmdk.dyPublishTitle'),
          desc: t('chrome.cmdk.dyPublishDesc'),
          icon: '🚀',
          keywords: splitKw(t('chrome.cmdk.kw.dyPublish')),
          to: '/content?tab=publish',
          targetPlatform: isAllScope ? 'douyin' : undefined,
          targetPlatformName: isAllScope ? douyinLabel : undefined,
        },
        {
          id: 'dy-assets',
          group: t('chrome.cmdk.grpContent'),
          title: t('chrome.cmdk.assetsTitle'),
          desc: t('chrome.cmdk.assetsDesc'),
          icon: '📦',
          keywords: splitKw(t('chrome.cmdk.kw.assets')),
          to: '/content?tab=assets',
        },
      )

      if (can('batch_scrape')) {
        items.push({
          id: 'dy-user-batch',
          group: t('chrome.cmdk.grpContent'),
          title: t('chrome.cmdk.dyBatchTitle'),
          desc: t('chrome.cmdk.dyBatchDesc'),
          icon: '📥',
          keywords: splitKw(t('chrome.cmdk.kw.dyBatch')),
          to: '/content?tab=user',
          targetPlatform: isAllScope ? 'douyin' : undefined,
          targetPlatformName: isAllScope ? douyinLabel : undefined,
        })
      }

      if (can('live_monitor')) {
        items.push({
          id: 'dy-live',
          group: t('chrome.cmdk.grpLive'),
          title: t('chrome.cmdk.dyLiveTitle'),
          desc: t('chrome.cmdk.dyLiveDesc'),
          icon: '📡',
          keywords: splitKw(t('chrome.cmdk.kw.dyLive')),
          to: '/live',
          targetPlatform: isAllScope ? 'douyin' : undefined,
          targetPlatformName: isAllScope ? douyinLabel : undefined,
        })
      }

      if (can('im_bot') || can('ai_copywriting')) {
        items.push(
          {
            id: 'dy-im',
            group: t('chrome.cmdk.grpLive'),
            title: t('chrome.cmdk.dyImTitle'),
            desc: t('chrome.cmdk.dyImDesc'),
            icon: '💬',
            keywords: splitKw(t('chrome.cmdk.kw.dyIm')),
            to: '/interaction?tab=im',
            targetPlatform: isAllScope ? 'douyin' : undefined,
            targetPlatformName: isAllScope ? douyinLabel : undefined,
          },
          {
            id: 'dy-ai',
            group: t('chrome.cmdk.grpLive'),
            title: t('chrome.cmdk.dyAiTitle'),
            desc: t('chrome.cmdk.dyAiDesc'),
            icon: '✨',
            keywords: splitKw(t('chrome.cmdk.kw.dyAi')),
            to: '/interaction?tab=assistant',
          },
        )
      }
    }

    // 小红书工作流：仅在「全部平台聚合」或「小红书」子视图展示
    const xhsMeta = platforms.find((p) => p.platform_id === 'xiaohongshu')
    const xhsLabel = platformDisplayName(xhsMeta, lang) || t('chrome.platform.xhsName')
    if (xhsMeta && isXhsScope) {
      items.push(
        {
          id: 'xhs-editor',
          group: t('chrome.cmdk.grpXhs'),
          title: t('chrome.cmdk.xhsEditorTitle'),
          desc: t('chrome.cmdk.xhsEditorDesc'),
          icon: '📕',
          keywords: splitKw(t('chrome.cmdk.kw.xhsEditor')),
          to: '/platform-hub?tab=editor',
          targetPlatform: isAllScope ? 'xiaohongshu' : undefined,
          targetPlatformName: isAllScope ? xhsLabel : undefined,
        },
        {
          id: 'xhs-ideas',
          group: t('chrome.cmdk.grpXhs'),
          title: t('chrome.cmdk.xhsIdeasTitle'),
          desc: t('chrome.cmdk.xhsIdeasDesc'),
          icon: '💡',
          keywords: splitKw(t('chrome.cmdk.kw.xhsIdeas')),
          to: '/platform-hub?tab=ideas',
          targetPlatform: isAllScope ? 'xiaohongshu' : undefined,
          targetPlatformName: isAllScope ? xhsLabel : undefined,
        },
        {
          id: 'xhs-discover',
          group: t('chrome.cmdk.grpXhs'),
          title: t('chrome.cmdk.xhsDiscoverTitle'),
          desc: t('chrome.cmdk.xhsDiscoverDesc'),
          icon: '🔥',
          keywords: splitKw(t('chrome.cmdk.kw.xhsDiscover')),
          to: '/platform-hub?tab=discover',
          targetPlatform: isAllScope ? 'xiaohongshu' : undefined,
          targetPlatformName: isAllScope ? xhsLabel : undefined,
        },
      )
      if (!isAllScope) {
        items.push({
          id: 'xhs-assets',
          group: t('chrome.cmdk.grpXhs'),
          title: t('chrome.cmdk.assetsTitle'),
          desc: t('chrome.cmdk.assetsDesc'),
          icon: '📦',
          keywords: splitKw(t('chrome.cmdk.kw.assets')),
          to: '/platform-hub?tab=assets',
        })
      }
    }

    // 非抖音/小红书的当前子平台工作台（如 B站 / 快手 / 视频号）：提供发布、素材库与内容解析快捷命令
    if (!isAllScope && activePlatform !== 'douyin' && activePlatform !== 'xiaohongshu' && activePlatformMeta) {
      const hubGroup = t('chrome.portal.platformTitle', { name: activePlatLabel })
      const hubDesc =
        platformDisplayDesc(activePlatformMeta, lang) ||
        t('chrome.cmdk.hubParseDesc', { name: activePlatLabel })
      items.push(
        {
          id: `hub-${activePlatform}-editor`,
          group: hubGroup,
          title: t('chrome.cmdk.hubPublishTitle', { name: activePlatLabel }),
          desc: t('chrome.cmdk.hubPublishDesc', { name: activePlatLabel }),
          icon: activePlatformMeta.icon || '🚀',
          keywords: [activePlatLabel, activePlatformMeta.name, activePlatform, ...splitKw(t('chrome.cmdk.kw.hubPublish'))],
          to: '/platform-hub?tab=editor',
        },
        {
          id: `hub-${activePlatform}-assets`,
          group: hubGroup,
          title: t('chrome.cmdk.assetsTitle'),
          desc: t('chrome.cmdk.assetsDesc'),
          icon: '📦',
          keywords: splitKw(t('chrome.cmdk.kw.assets')),
          to: '/platform-hub?tab=assets',
        },
        {
          id: `hub-${activePlatform}-parse`,
          group: hubGroup,
          title: t('chrome.cmdk.hubParseTitle', { name: activePlatLabel }),
          desc: hubDesc,
          icon: '🔍',
          keywords: [activePlatLabel, activePlatformMeta.name, activePlatform, ...splitKw(t('chrome.cmdk.kw.hubParse'))],
          to: '/platform-hub?tab=parse',
        },
      )
    }

    // 2. 当前平台可用的已安装插件
    for (const r of props.routes) {
      if (!r.plugin) continue
      const label = formatPluginSidebarLabel(r.plugin)
      const pluginDesc =
        lang === 'en' && r.plugin.description && /[\u4e00-\u9fff]/.test(r.plugin.description)
          ? t('chrome.cmdk.pluginOpenDesc', { id: r.canonicalId })
          : r.plugin.description || t('chrome.cmdk.pluginOpenDesc', { id: r.canonicalId })
      items.push({
        id: `plugin-${r.canonicalId}`,
        group: t('chrome.cmdk.grpPlugins'),
        title: label,
        desc: pluginDesc,
        icon: '🧩',
        keywords: [
          label,
          r.plugin.name || '',
          r.canonicalId,
          r.plugin.description || '',
          ...splitKw(t('chrome.cmdk.kw.plugin')),
        ],
        to: `/plugins/${r.canonicalId}`,
      })
    }

    items.push({
      id: 'plugins-market',
      group: t('chrome.cmdk.grpPlugins'),
      title: t('chrome.cmdk.pluginsMarketTitle'),
      desc: t('chrome.cmdk.pluginsMarketDesc'),
      icon: '🛒',
      keywords: splitKw(t('chrome.cmdk.kw.pluginsMarket')),
      to: '/plugins',
    })

    // 3. 个人中心与托管账号（统一收敛入口）
    const currentAccountPath =
      activePlatform !== 'all' ? `/user/accounts/${activePlatform}` : '/user/accounts'
    items.push(
      {
        id: 'user-accounts',
        group: t('chrome.cmdk.grpAccount'),
        title:
          activePlatform !== 'all'
            ? t('chrome.cmdk.accountsPlatTitle', { name: activePlatLabel })
            : t('chrome.cmdk.accountsAllTitle'),
        desc: t('chrome.cmdk.accountsDesc'),
        icon: '🔑',
        keywords: splitKw(t('chrome.cmdk.kw.accounts')),
        to: currentAccountPath,
      },
      {
        id: 'user-profile',
        group: t('chrome.cmdk.grpAccount'),
        title: t('chrome.cmdk.profileTitle'),
        desc: t('chrome.cmdk.profileDesc'),
        icon: '👤',
        keywords: splitKw(t('chrome.cmdk.kw.profile')),
        to: '/user/profile',
      },
      {
        id: 'user-security',
        group: t('chrome.cmdk.grpAccount'),
        title: t('chrome.cmdk.securityTitle'),
        desc: t('chrome.cmdk.securityDesc'),
        icon: '🛡️',
        keywords: splitKw(t('chrome.cmdk.kw.security')),
        to: '/user/security',
      },
    )

    // 4. 管理员 / 运维入口（仅管理员且未处于普通用户预览模式）
    if (isAdmin && !previewAsUser) {
      items.push(
        {
          id: 'admin-overview',
          group: t('chrome.cmdk.grpAdmin'),
          title: t('chrome.cmdk.adminOverviewTitle'),
          desc: t('chrome.cmdk.adminOverviewDesc'),
          icon: '📊',
          keywords: splitKw(t('chrome.cmdk.kw.adminOverview')),
          to: '/admin/overview',
        },
        {
          id: 'admin-settings',
          group: t('chrome.cmdk.grpAdmin'),
          title: t('chrome.cmdk.adminSettingsTitle'),
          desc: t('chrome.cmdk.adminSettingsDesc'),
          icon: '⚙️',
          keywords: splitKw(t('chrome.cmdk.kw.adminSettings')),
          to: '/admin/settings',
        },
        {
          id: 'admin-alerts',
          group: t('chrome.cmdk.grpAdmin'),
          title: t('chrome.cmdk.adminAlertsTitle'),
          desc: t('chrome.cmdk.adminAlertsDesc'),
          icon: '🚨',
          keywords: splitKw(t('chrome.cmdk.kw.adminAlerts')),
          to: '/admin/alerts',
        },
      )
    }

    return items
  }, [isAuthenticated, activePlatform, activePlatformMeta, platforms, props.routes, can, isAdmin, previewAsUser, lang])

  const filteredItems = useMemo(() => {
    // 严格遵守多平台视图隔离：在具体子平台视图中，即便搜索也绝不泄露其他无关平台条目
    const scopedBase =
      activePlatform === 'all'
        ? allItems
        : allItems.filter((it) => !it.targetPlatform || it.targetPlatform === activePlatform)
    const q = query.trim().toLowerCase()
    if (!q) return scopedBase
    const tokens = q.split(/\s+/).filter(Boolean)
    return scopedBase.filter((it) => {
      const haystack = `${it.title} ${it.desc} ${it.group} ${it.keywords.join(' ')}`.toLowerCase()
      return tokens.every((tk) => haystack.includes(tk))
    })
  }, [allItems, activePlatform, query])

  const grouped = useMemo(() => {
    const map = new Map<string, Array<{ item: CommandItem; flatIdx: number }>>()
    filteredItems.forEach((item, idx) => {
      const list = map.get(item.group) ?? []
      list.push({ item, flatIdx: idx })
      map.set(item.group, list)
    })
    return Array.from(map.entries())
  }, [filteredItems])

  useEffect(() => {
    setActiveIdx(0)
  }, [query, open])

  const activeItem = filteredItems[activeIdx]
  const activeOptionId = activeItem ? `cmdk-opt-${activeItem.id}` : undefined

  useEffect(() => {
    if (!open || !activeOptionId) return
    const el = listRef.current?.querySelector<HTMLElement>(`#${CSS.escape(activeOptionId)}`)
    el?.scrollIntoView({ block: 'nearest' })
  }, [open, activeOptionId])

  const hasLiveCapability = activePlatform === 'all' || activePlatform === 'douyin'
  const searchPlaceholder = hasLiveCapability
    ? t('chrome.cmdk.placeholderLive')
    : t('chrome.cmdk.placeholderBasic')

  const execute = useCallback(
    (item: CommandItem) => {
      if (item.targetPlatform && item.targetPlatform !== activePlatform) {
        setActivePlatform(item.targetPlatform)
      }
      navigate(item.to)
      close()
    },
    [activePlatform, setActivePlatform, navigate, close],
  )

  if (!open || !isAuthenticated) return null

  const onDialogKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault()
      close()
    } else if (e.key === 'ArrowDown') {
      e.preventDefault()
      if (filteredItems.length > 0) {
        setActiveIdx((prev) => (prev + 1) % filteredItems.length)
      }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      if (filteredItems.length > 0) {
        setActiveIdx((prev) => (prev - 1 + filteredItems.length) % filteredItems.length)
      }
    } else if (e.key === 'Enter') {
      e.preventDefault()
      const target = filteredItems[activeIdx]
      if (target) execute(target)
    }
  }

  return (
    <div
      className="cmdk-backdrop"
      role="presentation"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) close()
      }}
    >
      <div
        className="cmdk-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t('chrome.cmdk.dialogAria')}
        onKeyDown={onDialogKeyDown}
      >
        <div className="cmdk-head">
          <span className="cmdk-search-icon" aria-hidden="true">⌘</span>
          <input
            ref={inputRef}
            type="text"
            className="cmdk-input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={searchPlaceholder}
            aria-label={t('chrome.cmdk.searchAria')}
            aria-activedescendant={activeOptionId}
          />
          <button
            type="button"
            className="cmdk-kbd"
            onClick={close}
            aria-label={t('chrome.cmdk.closeAria')}
            style={{ cursor: 'pointer' }}
          >
            ESC
          </button>
        </div>

        <div ref={listRef} className="cmdk-list" role="listbox" aria-label={t('chrome.cmdk.listAria')}>
          {filteredItems.length === 0 ? (
            <div className="cmdk-empty">
              {t('chrome.cmdk.empty', { query })}
            </div>
          ) : (
            grouped.map(([groupName, entries]) => (
              <div key={groupName}>
                <div className="cmdk-group-title">{groupName}</div>
                {entries.map(({ item, flatIdx }) => {
                  const isActive = flatIdx === activeIdx
                  return (
                    <button
                      key={item.id}
                      id={`cmdk-opt-${item.id}`}
                      type="button"
                      role="option"
                      aria-selected={isActive}
                      className={`cmdk-item${isActive ? ' is-active' : ''}`}
                      onMouseEnter={() => setActiveIdx(flatIdx)}
                      onClick={() => execute(item)}
                    >
                      <span className="cmdk-item-main">
                        <span className="cmdk-item-icon" aria-hidden="true">{item.icon}</span>
                        <span className="cmdk-item-text">
                          <span className="cmdk-item-title">{item.title}</span>
                          <span className="cmdk-item-desc">{item.desc}</span>
                        </span>
                      </span>
                      {item.targetPlatformName ? (
                        <span className="cmdk-item-tag is-switch">
                          {t('chrome.cmdk.switchTo', { name: item.targetPlatformName })}
                        </span>
                      ) : (
                        <span className="cmdk-item-tag">{t('chrome.cmdk.jumpTag')}</span>
                      )}
                    </button>
                  )
                })}
              </div>
            ))
          )}
        </div>

        <div className="cmdk-foot">
          <span>
            {t('chrome.cmdk.contextLabel', {
              scope:
                activePlatform === 'all'
                  ? t('chrome.platformSwitcher.all')
                  : platformDisplayName(activePlatformMeta, lang) || activePlatform,
            })}
          </span>
          <div className="cmdk-foot-hints">
            <span><kbd className="cmdk-kbd">↑↓</kbd> {t('chrome.cmdk.hintSelect')}</span>
            <span><kbd className="cmdk-kbd">Enter</kbd> {t('chrome.cmdk.hintEnter')}</span>
            <span><kbd className="cmdk-kbd">Ctrl+K</kbd> {t('chrome.cmdk.hintShortcut')}</span>
          </div>
        </div>
      </div>
    </div>
  )
}
