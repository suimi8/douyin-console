import { Fragment, isValidElement, Suspense, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import { useAuth } from '../AuthContext'
import { usePermissions } from '../hooks/usePermissions'
import { t, useLang } from '../i18n'
import { isAccountScopedPage, resolvePluginRoute } from '../lib/pluginRegistry'
import { MAX_INACTIVE_PAGES, reconcileKeepAliveCache } from '../lib/keepAliveLru'
import { isPagePinned, KeepAliveSlotProvider } from './keepAlivePin'
import { ADMIN_PANEL_NAV, LEGACY_ROUTES, PERSONAL_NAV, SYSTEM_NAV, USER_NAV } from './navigation'
import type { NavItem } from './navigation'
import { PageActivityProvider } from './PageActivityContext'

const PERSONAL_CENTER_PATHS = new Set([
  '/user/profile',
  '/user/vip',
  '/user/accounts',
  '/user/audit',
  '/user/security',
  '/user/center',
])
const CONTENT_STUDIO_PATHS = new Set(['/content', '/parse', '/user', '/library', '/me'])
const INTERACTION_CENTER_PATHS = new Set(['/interaction', '/im', '/assistant'])

function resolveSlotKey(path: string): string {
  if (
    PERSONAL_CENTER_PATHS.has(path) ||
    (path.startsWith('/user/accounts/') && path.length > '/user/accounts/'.length)
  ) {
    return '/user/accounts'
  }
  if (CONTENT_STUDIO_PATHS.has(path)) return '/content'
  if (INTERACTION_CENTER_PATHS.has(path)) return '/interaction'
  return path
}

export default function KeepAlivePages(props: {
  pluginItems: NavItem[]
  keepAlivePluginItems?: NavItem[]
  pluginStatus: ReactNode
  scope: string
}) {
  const loc = useLocation()
  const path = loc.pathname
  const { can, isAdmin } = usePermissions()
  const { isAuthenticated } = useAuth()
  // 记住每个路由最后访问的作用域。切换账号时只淘汰相关页面，不在后台重新挂载它们。
  const [mounted, setMounted] = useState<Record<string, string>>({})
  useLang()

  const staticPages = useMemo(() => [
    ...USER_NAV.flatMap((g) => g.items),
    ...PERSONAL_NAV.flatMap((g) => g.items),
    ...ADMIN_PANEL_NAV.flatMap((g) => g.items),
    ...SYSTEM_NAV.flatMap((g) => g.items),
    ...LEGACY_ROUTES,
  ], [])

  // 当前平台允许直达与新挂载的页面集合（严格遵守规则 §1 多平台视图隔离）
  const activePages = useMemo(() => {
    const list: NavItem[] = [...staticPages, ...props.pluginItems]
    return Array.from(new Map(list.map((it) => [it.to, it])).values())
  }, [staticPages, props.pluginItems])

  // 保活渲染池合并全平台插件页，确保切平台时已挂载插件仅隐藏不卸载（规则 §6），未访问页仍懒挂载
  const allPages = useMemo(() => {
    const list: NavItem[] = [
      ...staticPages,
      ...(props.keepAlivePluginItems ?? []),
      ...props.pluginItems,
    ]
    // 严格按 to 路径去重，杜绝任何重复挂载渲染
    return Array.from(new Map(list.map((it) => [it.to, it])).values())
  }, [staticPages, props.keepAlivePluginItems, props.pluginItems])

  const isPermitted = (to: string): boolean => {
    if (!isAuthenticated) {
      return ['/dashboard', '/content', '/parse', '/', '/login'].includes(to)
    }
    if (isAdmin) return true
    if (to.startsWith('/plugins/')) {
      const pid = to.slice('/plugins/'.length)
      const { canonicalId } = resolvePluginRoute(pid)
      if (canonicalId === 'growth.outbound.suite') return can('ai_copywriting')
      if (canonicalId === 'live.ops.suite') return can('live_monitor')
      if (canonicalId === 'douyin.engagement.suite') return can('im_bot') || can('ai_copywriting')
      return true
    }
    if (to === '/plugins') return true
    if (to === '/live' || to === '/rooms' || to === '/recordings' || to === '/analytics') {
      return can('live_monitor')
    }
    if (to === '/interaction' || to === '/im' || to === '/comment-ai' || to === '/assistant' || to === '/ai') {
      return can('im_bot') || can('ai_copywriting')
    }
    if (to === '/leads' || to === '/outbound') {
      return can('ai_copywriting')
    }
    if (to.startsWith('/admin') || to.startsWith('/system') || ['/settings', '/capability', '/alerts'].includes(to)) {
      return isAdmin
    }
    return true
  }

  const isPluginSub = path.startsWith('/plugins/')
  const slotKey = resolveSlotKey(path)
  const matchedPage = activePages.find((it) => it.to === slotKey)
  const isRedirectPage = Boolean(matchedPage && isValidElement(matchedPage.el) && matchedPage.el.type === Navigate)
  const permitted = isPermitted(path)
  const slotScope = isAccountScopedPage(slotKey) ? props.scope : 'shared'

  useEffect(() => {
    setMounted((prev) =>
      reconcileKeepAliveCache(prev, {
        activeSlotKey: slotKey,
        activeSlotScope: slotScope,
        mountActive: Boolean(permitted && matchedPage && !isRedirectPage),
        currentScope: props.scope,
        maxInactivePages: MAX_INACTIVE_PAGES,
        isPinned: isPagePinned,
      }),
    )
  }, [permitted, matchedPage, isRedirectPage, slotKey, slotScope, props.scope])

  // 重定向也保留已挂载的其他工作台。别名只在当前路由解析，不能让隐藏的 Navigate 抢走导航。
  let redirect: ReactNode = null
  if (!permitted || (!matchedPage && !isPluginSub)) {
    redirect = <Navigate to="/dashboard" replace />
  } else if (isPluginSub && !matchedPage) {
    const pid = path.slice('/plugins/'.length)
    const { canonicalId, defaultTab } = resolvePluginRoute(pid)
    const search = new URLSearchParams(loc.search)
    if (!search.get('tab') && defaultTab) search.set('tab', defaultTab)
    redirect = props.pluginStatus ?? (canonicalId !== pid && activePages.some((page) => page.to === `/plugins/${canonicalId}`)
      ? <Navigate to={{ pathname: `/plugins/${canonicalId}`, search: search.toString() }} replace />
      : <Navigate to="/plugins" replace />)
  } else if (isRedirectPage && matchedPage) {
    redirect = <Fragment key={path}>{matchedPage.el}</Fragment>
  }

  return (
    <Suspense
      fallback={
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', minHeight: '300px', color: 'var(--fg3)', fontSize: '13px' }}>
          <span style={{ display: 'inline-block', marginRight: '8px' }}>⏳</span>
          <span>{t('common.loading')}</span>
        </div>
      }
    >
      {allPages.map((it) => {
        if (!isPermitted(it.to)) return null
        if (isValidElement(it.el) && it.el.type === Navigate) return null
        const scope = isAccountScopedPage(it.to) ? props.scope : 'shared'
        if (mounted[it.to] !== scope) return null
        const visible = Boolean(matchedPage) && !isRedirectPage && permitted && slotKey === it.to
        return (
          <div
            key={`${scope}:${it.to}`}
            style={{ display: visible ? 'block' : 'none' }}
          >
            <PageActivityProvider active={visible}>
              <KeepAliveSlotProvider path={it.to}>{it.el}</KeepAliveSlotProvider>
            </PageActivityProvider>
          </div>
        )
      })}
      {redirect}
    </Suspense>
  )
}

