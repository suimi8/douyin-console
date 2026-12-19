import { useEffect, useState, useMemo } from 'react'
import { Link, NavLink, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { TOKEN_CHANGED_EVENT, UNAUTHORIZED_EVENT, api, assertOk, useQuery } from './api'
import { useAccount } from './AccountContext'
import { t, useLang } from './i18n'
import TopbarTools from './components/TopbarTools'
import CommandPalette from './components/CommandPalette'
import AccountSwitcher from './components/AccountSwitcher'
import PlatformSwitcher from './components/PlatformSwitcher'
import UserNavPill from './components/UserNavPill'
import { useAuth } from './AuthContext'
import { platformDisplayName, usePlatform } from './PlatformContext'
import { pluginRoutes } from './lib/pluginRegistry'
import type { InstalledPluginRecord } from './pages/PluginPageView'
import { ErrorBox, Loading } from './components/ui'
import { usePermissions } from './hooks/usePermissions'
import Login from './pages/Login'
import { ChevronRightIcon, MenuIcon, CloseIcon } from './components/Icons'
import KeepAlivePages from './app/KeepAlivePages'
import {
  ADMIN_PANEL_NAV,
  LEGACY_ROUTES,
  SYSTEM_NAV,
  buildCreatorNavigation,
  buildPersonalNavigation,
  buildPluginPages,
  getNavLabel,
  getPortalMode,
  type NavItem,
} from './app/navigation'
// Preserve the existing public type imports while their definitions live with navigation.
export type { NavItem, NavGrp } from './app/navigation'
export default function App() {
  const [lang] = useLang()
  const { isAuthenticated, loading, user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const { can } = usePermissions()
  const { activePlatform, activePlatformMeta, platforms } = usePlatform()
  const { activeAccount, activeAccountId, allAccounts } = useAccount()
  const loc = useLocation()
  const navigate = useNavigate()
  const [navOpen, setNavOpen] = useState(false)
  // /api/plugins 是租户级目录。由侧栏与直达路由共享，避免两份安装态互相覆盖。
  const owner = JSON.stringify([user?.id, user?.role])
  const plugins = useQuery(async () => {
    const res = assertOk(await api.get<{ plugins?: InstalledPluginRecord[] }>('/api/plugins'))
    return { owner, items: Array.isArray(res?.plugins) ? res.plugins : [] }
  }, [owner], { enabled: isAuthenticated })
  useEffect(() => {
    if (!isAuthenticated) return
    window.addEventListener('plugin:changed', plugins.reload)
    return () => window.removeEventListener('plugin:changed', plugins.reload)
  }, [isAuthenticated, plugins.reload])
  const catalog = isAuthenticated && plugins.data?.owner === owner ? plugins.data.items : null
  const routes = useMemo(() => catalog ? pluginRoutes(catalog, activePlatform) : [], [catalog, activePlatform])
  const allPlatformRoutes = useMemo(() => catalog ? pluginRoutes(catalog, 'all') : [], [catalog])

  // 规范化当前路由路径（去除非根路径尾斜杠），确保 portalMode 与导航激活态完全同步于 location.pathname
  const currentPath = loc.pathname.length > 1 ? loc.pathname.replace(/\/+$/, '') : loc.pathname

  // 四大独立管理工作台：'creator' (创作者工作台) | 'personal' (个人管理面板) | 'admin' (管理员面板) | 'system' (系统管理面板)
  const portalMode = getPortalMode(currentPath)

  // 零信任路由拦截：无权限严禁进入未授权路由与面板
  useEffect(() => {
    if (loading || !isAuthenticated) return
    const p = currentPath
    if (p === '/live' && !can('live_monitor')) {
      navigate('/dashboard', { replace: true })
    } else if (p === '/interaction' && !can('im_bot') && !can('ai_copywriting')) {
      navigate('/dashboard', { replace: true })
    } else if ((p === '/leads' || p === '/outbound') && !can('ai_copywriting')) {
      navigate('/dashboard', { replace: true })
    } else if (p === '/admin/plugins') {
      navigate('/plugins', { replace: true })
      return
    }
    if (!isAdmin && (portalMode === 'admin' || portalMode === 'system')) {
      navigate('/dashboard', { replace: true })
    }
  }, [can, isAdmin, portalMode, currentPath, navigate, loading, isAuthenticated])

  // 切换平台时自动对齐路由：切到非抖音子平台离开抖音专属页（含历史别名），切回抖音/全平台离开非抖音专属工作台
  useEffect(() => {
    if (loading || !isAuthenticated) return
    const p = currentPath
    const isDouyinOnlyRoute =
      p === '/content' ||
      p === '/live' ||
      p === '/interaction' ||
      p === '/parse' ||
      p === '/user' ||
      p === '/library' ||
      p === '/me' ||
      p === '/rooms' ||
      p === '/im' ||
      p === '/assistant'
    if (activePlatform !== 'all' && activePlatform !== 'douyin' && isDouyinOnlyRoute) {
      navigate('/platform-hub', { replace: true })
    } else if ((activePlatform === 'all' || activePlatform === 'douyin') && p === '/platform-hub') {
      navigate('/dashboard', { replace: true })
    }
  }, [activePlatform, currentPath, navigate, loading, isAuthenticated])

  useEffect(() => { setNavOpen(false) }, [loc.pathname, loc.search])
  useEffect(() => {
    if (!navOpen) return
    const desktop = window.matchMedia('(min-width: 821px)')
    const close = () => setNavOpen(false)
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') close()
    }
    const main = document.querySelector<HTMLElement>('.app-main-wrap')
    main?.setAttribute('inert', '')
    document.querySelector<HTMLButtonElement>('.nav-close')?.focus()
    desktop.addEventListener('change', close)
    window.addEventListener('keydown', onKey)
    return () => {
      main?.removeAttribute('inert')
      main?.querySelector<HTMLButtonElement>('.topbar-menu-toggle')?.focus()
      desktop.removeEventListener('change', close)
      window.removeEventListener('keydown', onKey)
    }
  }, [navOpen])

  const [authFailed, setAuthFailed] = useState(false)
  useEffect(() => {
    const onUnauthorized = () => setAuthFailed(true)
    const onTokenChanged = () => setAuthFailed(false)
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
    window.addEventListener(TOKEN_CHANGED_EVENT, onTokenChanged)
    return () => {
      window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
      window.removeEventListener(TOKEN_CHANGED_EVENT, onTokenChanged)
    }
  }, [])

  const activeId = activeAccountId
  const activeAccountPlatform = String(activeAccount?.platform || 'douyin').toLowerCase()
  const scope = JSON.stringify([owner, activePlatform, activeAccountPlatform, activeId])
  const [warning, setLoginWarn] = useState<{
    scope: string
    ok?: boolean
    status_code?: number | null
    hint?: string
  } | null>(null)

  useEffect(() => {
    // 网页登录态巡检仅针对抖音平台托管账号，非抖音平台不误报抖音登录态告警
    setLoginWarn(null)
    if (!isAuthenticated || !user?.id || !activeId || activeAccountPlatform !== 'douyin') {
      return
    }
    let cancelled = false
    const check = () => {
      api
        .get<{ ok?: boolean; status_code?: number | null; hint?: string }>(
          `/api/accounts/${encodeURIComponent(activeId)}/login_check`,
        )
        .then((r) => {
          if (!cancelled) setLoginWarn(r && r.ok === false ? { ...r, scope } : null)
        })
        .catch(() => {})
    }
    check()
    const iv = window.setInterval(check, 10 * 60 * 1000)
    return () => {
      cancelled = true
      window.clearInterval(iv)
    }
  }, [isAuthenticated, user?.id, activeId, activeAccountPlatform, scope])
  const loginWarn = warning?.scope === scope ? warning : null

  // 动态零信任 + 多平台导航过滤：未登录、无权项与非当前平台模块/插件彻底裁剪
  const filteredUserNav = useMemo(() => buildCreatorNavigation({
    can, routes, isAuthenticated, activePlatform, activePlatformMeta,
  }), [can, routes, isAuthenticated, activePlatform, activePlatformMeta, lang])

  // 没有动态兜底工作台：仅已校验平台的插件可挂载；停用项只展示管理操作。
  const pluginNavItems = useMemo(() => buildPluginPages(routes), [routes])
  // Rule 6: 全平台插件页用于保活已访问插件，切平台时仅隐藏不卸载，未访问页仍懒挂载。
  const keepAlivePluginNavItems = useMemo(() => buildPluginPages(allPlatformRoutes), [allPlatformRoutes])

  // 个人管理面板导航：在「托管账号」下挂载与「插件功能」完全一致的各平台左侧二级子 Tab
  const personalNavGroups = useMemo(() => buildPersonalNavigation(platforms, allAccounts), [platforms, allAccounts, lang])

  // 当前视图对应的导航组
  const currentNavGroups = useMemo(() => {
    if (portalMode === 'personal') return personalNavGroups
    if (portalMode === 'admin') return isAdmin ? ADMIN_PANEL_NAV : filteredUserNav
    if (portalMode === 'system') return isAdmin ? SYSTEM_NAV : filteredUserNav
    return filteredUserNav
  }, [portalMode, isAdmin, filteredUserNav, personalNavGroups])

  // 当前模态标题与元数据
  const portalMeta = useMemo(() => {
    if (portalMode === 'personal') {
      return {
        badge: t('chrome.portal.personalBadge'),
        title: t('chrome.portal.personalTitle'),
        crumb: t('chrome.portal.personalCrumb'),
        color: '#0ea5e9',
      }
    }
    if (portalMode === 'admin') {
      return {
        badge: t('chrome.portal.adminBadge'),
        title: t('chrome.portal.adminTitle'),
        crumb: t('chrome.portal.adminCrumb'),
        color: '#8b5cf6',
      }
    }
    if (portalMode === 'system') {
      return {
        badge: t('chrome.portal.systemBadge'),
        title: t('chrome.portal.systemTitle'),
        crumb: t('chrome.portal.systemCrumb'),
        color: '#3b82f6',
      }
    }
    const platName = platformDisplayName(activePlatformMeta, lang) || t('chrome.portal.creatorFallback')
    return {
      badge: activePlatform === 'all' ? t('chrome.portal.allBadge') : platName,
      title: activePlatform === 'all' ? t('chrome.portal.allTitle') : t('chrome.portal.platformTitle', { name: platName }),
      crumb: activePlatform === 'all' ? t('chrome.portal.allCrumb') : t('chrome.portal.platformCrumb', { name: platName }),
      color: activePlatformMeta?.color || '#10b981',
    }
  }, [portalMode, activePlatform, activePlatformMeta, lang])

  // 实时派生侧栏路由匹配态，杜绝任何跨工作台跳转滞后或旧激活态残留
  const isPathMatch = (target: string, exact = true): boolean => {
    const norm = target.length > 1 ? target.replace(/\/+$/, '') : target
    if (currentPath === norm) return true
    if (!exact && norm !== '/' && currentPath.startsWith(`${norm}/`)) return true
    return false
  }

  const isNavActive = (item: NavItem): boolean => {
    if (isPathMatch(item.to, true)) return true
    if (item.to === '/recordings' && isPathMatch('/plugins/live.ops.suite', true) && location.search.includes('tab=recorder')) return true
    if (item.subItems?.some((s) => isPathMatch(s.to, false))) return true
    if (item.to === '/plugins' && isPathMatch('/plugins', false) && !isPathMatch('/plugins/video.auto.editor', true) && !(isPathMatch('/plugins/live.ops.suite', true) && location.search.includes('tab=recorder'))) return true
    if (item.to === '/user/accounts' && isPathMatch('/user/accounts', false)) return true
    if (item.to === '/content' && ['/parse', '/user', '/library', '/me'].includes(currentPath)) return true
    if (item.to === '/live' && currentPath === '/rooms') return true
    if (item.to === '/interaction' && ['/im', '/assistant'].includes(currentPath)) return true
    if (item.to === '/user/profile' && currentPath === '/user/center') return true
    if (item.to === '/admin/settings' && currentPath === '/settings') return true
    if (item.to === '/admin/capability' && currentPath === '/capability') return true
    if (item.to === '/admin/alerts' && currentPath === '/alerts') return true
    return false
  }

  // 动态提取当前面包屑
  const { activeItem } = useMemo(() => {
    for (const g of currentNavGroups) {
      for (const item of g.items) {
        if (item.to === currentPath) return { activeItem: item }
        if (item.subItems) {
          const sub = item.subItems.find((s) => s.to === currentPath || currentPath.startsWith(`${s.to}/`))
          if (sub) return { activeItem: sub }
        }
      }
    }
    const legacy = LEGACY_ROUTES.find((item) => item.to === currentPath)
    if (legacy) {
      return { activeItem: legacy }
    }
    return { activeItem: currentNavGroups[0]?.items[0] }
  }, [currentNavGroups, currentPath])

  const ActiveIcon = activeItem?.icon

  if (loading) {
    return (
      <div style={{
        minHeight: '100vh',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        background: 'var(--bg)',
        color: 'var(--fg2)',
        fontSize: 14
      }}>
        {t('chrome.app.loadingConfig')}
      </div>
    )
  }

  if (loc.pathname === '/login') {
    if (isAuthenticated) {
      const rawRedirect = new URLSearchParams(loc.search).get('redirect') || ''
      const safeRedirect =
        /^\/(?!\/)/.test(rawRedirect) && !rawRedirect.startsWith('/\\') && !rawRedirect.startsWith('/login')
          ? rawRedirect
          : '/dashboard'
      return <Navigate to={safeRedirect} replace />
    }
    return <Login />
  }

  const isGuestAllowed = ['/dashboard', '/content', '/parse', '/', '/login'].includes(loc.pathname)
  if (!isAuthenticated && !isGuestAllowed) {
    return <Navigate to={`/login?redirect=${encodeURIComponent(loc.pathname + loc.search)}`} replace />
  }

  return (
    <>
      {authFailed && (
        <div role="alert" className="topalert">
          {t('chrome.app.auth401')}
        </div>
      )}
      {isAuthenticated && loginWarn && (
        <div role="alert" className="topalert">
          {t('chrome.app.douyinExpired')}
          <Link to="/user/accounts/douyin">{t('chrome.app.douyinReauthLink')}</Link>
          {(loginWarn.hint || loginWarn.status_code) ? (
            <span className="muted">
              {' '}· {loginWarn.hint || t('chrome.app.diagCode', { code: loginWarn.status_code ?? '' })}
            </span>
          ) : null}
        </div>
      )}

      <div className={'app' + (navOpen ? ' nav-open' : '')}>
        {navOpen && (
          <div
            className="nav-backdrop"
            aria-hidden="true"
            onClick={() => setNavOpen(false)}
          />
        )}
        <aside className="side" id="workspace-nav" onClick={event => {
          if ((event.target as Element).closest('a')) setNavOpen(false)
        }}>
          <div className="side-brand">
            <div className="side-brand-badge">
              <span className="side-logo-glow" aria-hidden />
              <span className="side-logo">{activePlatform === 'all' ? t('chrome.brand.logoMark') : (activePlatformMeta?.icon || t('chrome.brand.logoMark'))}</span>
            </div>
            <div className="side-brand-meta">
              <span className="side-title">{portalMeta.title}</span>
              <span className="side-version" style={{ color: portalMeta.color, borderColor: portalMeta.color }}>
                {portalMeta.badge}
              </span>
            </div>
            <button
              type="button"
              className="nav-close"
              aria-label={t('chrome.nav.closeMenu')}
              onClick={() => setNavOpen(false)}
            >
              <CloseIcon size={16} />
            </button>
          </div>

          {/* 纯净导航菜单 (可自适应滚动) */}
          <div className="side-nav-scroll">
            {currentNavGroups.map((g) => (
              <div key={g.i18n || g.title} className="side-grp">
                <div className="grp">{g.i18n ? t(g.i18n, undefined, g.title) : g.title}</div>
                {g.items.map((it) => {
                  const Icon = it.icon
                  const hasSubItems = Boolean(it.subItems && it.subItems.length > 0)
                  const navActive = isNavActive(it)
                  const exactActive = isPathMatch(it.to, true)
                  // 「托管账号」父项徽章显示实际已绑定账号总数（与子平台绑定数之和一致），而非支持平台数
                  const parentBadge = hasSubItems
                    ? it.badge !== undefined && it.badge !== ''
                      ? it.badge
                      : it.to === '/user/accounts'
                        ? it.subItems!.reduce(
                            (sum, sub) => sum + (typeof sub.badge === 'number' ? sub.badge : 0),
                            0,
                          )
                        : it.subItems!.length
                    : undefined
                  return (
                    <div key={it.to} className="nav-item-container">
                      <NavLink
                        to={it.to}
                        end={hasSubItems}
                        title={getNavLabel(it)}
                        aria-current={exactActive ? 'page' : undefined}
                        className={() => 'nav' + (navActive ? ' on' : '')}
                      >
                        <span className="nav-icon-wrap" aria-hidden>
                          {Icon ? <Icon size={16} /> : <span className="dot" />}
                        </span>
                        <span className="nav-label">{getNavLabel(it)}</span>
                        {hasSubItems && parentBadge !== undefined && (
                          <span
                            className="nav-count-badge"
                            title={it.to === '/user/accounts' ? t('chrome.nav.accountsBoundTitle', { count: parentBadge }) : undefined}
                          >
                            {parentBadge}
                          </span>
                        )}
                        <span className="nav-active-pill" aria-hidden />
                      </NavLink>

                      {/* 左侧二级子 Tab（插件列表 / 托管账号平台树） */}
                      {hasSubItems && (
                        <div className="nav-sub-list">
                          {it.subItems!.map((sub) => {
                            const SubIcon = sub.icon
                            const subActive = isPathMatch(sub.to, false)
                            return (
                              <NavLink
                                key={sub.to}
                                to={sub.to}
                                title={getNavLabel(sub)}
                                aria-current={subActive ? 'page' : undefined}
                                className={() => 'nav nav-sub' + (subActive ? ' on' : '')}
                              >
                                <span
                                  className={'nav-icon-wrap' + (SubIcon ? '' : ' is-dot')}
                                  aria-hidden
                                >
                                  {SubIcon ? <SubIcon size={12} /> : <span className="dot" />}
                                </span>
                                <span className="nav-label">{getNavLabel(sub)}</span>
                                {sub.badge !== undefined && sub.badge !== '' && (
                                  <span className="nav-sub-badge">{sub.badge}</span>
                                )}
                              </NavLink>
                            )
                          })}
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            ))}
          </div>

          {/* 工作台与管理中心 (横向精炼排布，高度精简至 ~42px) */}
          {isAuthenticated ? (
            <div className="side-workspace-bar">
              <div className="side-workspace-header">
                <span>{t('chrome.workspace.matrix')}</span>
                <span className="side-workspace-current-badge" style={{
                  color: portalMeta.color,
                  background: `color-mix(in srgb, ${portalMeta.color} 15%, transparent)`
                }}>
                  {portalMeta.badge}
                </span>
              </div>

              <div className="side-workspace-grid" style={{
                gridTemplateColumns: isAdmin ? 'repeat(4, 1fr)' : 'repeat(2, 1fr)'
              }}>
                <button
                  type="button"
                  onClick={() => { setNavOpen(false); navigate('/dashboard') }}
                  title={t('chrome.workspace.creatorTitle')}
                  className={'side-workspace-tab creator' + (portalMode === 'creator' ? ' active' : '')}
                >
                  <span className="tab-icon">🎨</span>
                  <span className="tab-text">{isAdmin ? t('chrome.workspace.creatorShort') : t('chrome.workspace.creatorTitle')}</span>
                </button>

                <button
                  type="button"
                  onClick={() => { setNavOpen(false); navigate('/user/profile') }}
                  title={t('chrome.workspace.personalTitle')}
                  className={'side-workspace-tab personal' + (portalMode === 'personal' ? ' active' : '')}
                >
                  <span className="tab-icon">👤</span>
                  <span className="tab-text">{isAdmin ? t('chrome.workspace.personalShort') : t('chrome.workspace.personalTitle')}</span>
                </button>

                {isAdmin && (
                  <>
                    <button
                      type="button"
                      onClick={() => { setNavOpen(false); navigate('/admin/overview') }}
                      title={t('chrome.workspace.adminTitle')}
                      className={'side-workspace-tab admin' + (portalMode === 'admin' ? ' active' : '')}
                    >
                      <span className="tab-icon">👥</span>
                      <span className="tab-text">{t('chrome.workspace.adminShort')}</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => { setNavOpen(false); navigate('/admin/settings') }}
                      title={t('chrome.workspace.systemTitle')}
                      className={'side-workspace-tab system' + (portalMode === 'system' ? ' active' : '')}
                    >
                      <span className="tab-icon">⚙️</span>
                      <span className="tab-text">{t('chrome.workspace.systemShort')}</span>
                    </button>
                  </>
                )}
              </div>
            </div>
          ) : (
            <div style={{ padding: '12px 14px', borderTop: '1px solid var(--line)' }}>
              <button
                type="button"
                onClick={() => { setNavOpen(false); navigate('/login') }}
                style={{
                  width: '100%',
                  padding: '9px 12px',
                  borderRadius: 8,
                  background: 'var(--accent, #6366f1)',
                  color: '#fff',
                  fontWeight: 600,
                  fontSize: 13,
                  border: 'none',
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 6
                }}
              >
                <span>🔑 {t('chrome.guest.loginBtn')}</span>
              </button>
              <div style={{ fontSize: 11, color: 'var(--fg3)', textAlign: 'center', marginTop: 6 }}>
                {t('chrome.guest.hint')}
              </div>
            </div>
          )}

          {/* 简约侧边栏底部版本标识 */}
          <div style={{
            padding: '10px 10px 4px',
            borderTop: '1px solid var(--line)',
            fontSize: 11,
            color: 'var(--fg3)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexShrink: 0,
          }}>
            <span className="side-footer-label">{t('chrome.footer.systemName')}</span>
            <span style={{
              fontSize: 10,
              padding: '1px 5px',
              borderRadius: 4,
              background: 'var(--bg3)',
              color: 'var(--fg2)',
            }}>v0.2.0</span>
          </div>
        </aside>

        <div className="app-main-wrap">
          <header className="app-topbar">
            <div className="topbar-left">
              <button
                type="button"
                className="topbar-menu-toggle"
                aria-label={t('chrome.nav.openMenu')}
                aria-controls="workspace-nav"
                aria-expanded={navOpen}
                onClick={() => setNavOpen(true)}
              >
                <MenuIcon size={18} />
              </button>
              <div className="topbar-breadcrumb">
                <span className="topbar-crumb-grp" style={{ color: portalMeta.color, fontWeight: 600 }}>
                  {portalMeta.crumb}
                </span>
                <ChevronRightIcon size={14} className="topbar-crumb-arrow" />
                <span className="topbar-crumb-active" style={{ color: 'var(--fg)' }}>
                  {ActiveIcon && <ActiveIcon size={15} className="topbar-crumb-icon" />}
                  <span>{getNavLabel(activeItem)}</span>
                </span>
              </div>
            </div>

            {/* 顶栏右侧：功能工具与统一用户中心 (极简清爽，工作台切换收敛于用户中心) */}
            <div className="topbar-right">
              {isAuthenticated && portalMode === 'creator' && (
                <div className="topbar-scope">
                  <PlatformSwitcher compact />
                  <div className="topbar-account">
                    <AccountSwitcher compact />
                  </div>
                </div>
              )}
              <TopbarTools isAdmin={isAdmin} />
              {isAuthenticated ? (
                <UserNavPill />
              ) : (
                <button
                  type="button"
                  className="topbar-btn"
                  onClick={() => navigate('/login')}
                  style={{
                    width: 'auto',
                    whiteSpace: 'nowrap',
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                    padding: '5px 14px',
                    borderRadius: 16,
                    background: 'var(--accent, #6366f1)',
                    color: '#fff',
                    fontWeight: 600,
                    fontSize: 12,
                    cursor: 'pointer',
                    border: 'none',
                    marginLeft: 6
                  }}
                >
                  {t('chrome.guest.topbarLogin')}
                </button>
              )}
            </div>
          </header>

          <main className="main">
            {/* Rule 6: 仅在切换登录租户时重置页面树；切换平台或托管账号绝不卸载正在编辑或生成中的页面。 */}
            <KeepAlivePages
              key={user?.id || 'guest'}
              scope={owner}
              pluginItems={pluginNavItems}
              keepAlivePluginItems={keepAlivePluginNavItems}
              pluginStatus={plugins.error ? <ErrorBox error={plugins.error} onRetry={plugins.reload} /> : !catalog ? <Loading /> : null}
            />
          </main>
        </div>
      </div>
      <CommandPalette routes={routes} />
    </>
  )
}
