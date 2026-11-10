import { useEffect, useState, useMemo, useCallback, lazy, Suspense } from 'react'
import { Link, NavLink, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { TOKEN_CHANGED_EVENT, UNAUTHORIZED_EVENT, api } from './api'
import { useAccount } from './AccountContext'
import { t, useLang, getLang } from './i18n'
import ThemeSwitch from './components/ThemeSwitch'
import LangSwitch from './components/LangSwitch'
import AccountSwitcher from './components/AccountSwitcher'
import UserNavPill from './components/UserNavPill'
import { useAuth } from './AuthContext'
import { usePermissions } from './hooks/usePermissions'
import Login from './pages/Login'
import {
  DashboardIcon,
  RoomsIcon,
  LiveIcon,
  RecordingsIcon,
  LiveRankIcon,
  AnalyticsIcon,
  RankIcon,
  AlertsIcon,
  DiscoverIcon,
  ParseIcon,
  UserBatchIcon,
  LibraryIcon,
  AIReportsIcon,
  MyContentIcon,
  AIAssistantIcon,
  CommentAIIcon,
  IMIcon,
  PluginsIcon,
  AccountsIcon,
  SettingsIcon,
  CapabilityIcon,
  RefreshIcon,
  ChevronRightIcon,
  MenuIcon,
  CloseIcon,
  ShoppingBagIcon,
  type IconProps,
} from './components/Icons'
// 路由代码拆分 (Code Splitting / Lazy Loading) 极致压缩首屏体积
const Dashboard = lazy(() => import('./pages/Dashboard'))
const Accounts = lazy(() => import('./pages/Accounts'))
const Settings = lazy(() => import('./pages/Settings'))
const Plugins = lazy(() => import('./pages/Plugins'))
const PluginPageView = lazy(() => import('./pages/PluginPageView'))
const Capability = lazy(() => import('./pages/Capability'))
const Alerts = lazy(() => import('./pages/Alerts'))
const ContentStudio = lazy(() => import('./pages/ContentStudio'))
// const DiscoverHot = lazy(() => import('./pages/DiscoverHot'))
const LiveCenter = lazy(() => import('./pages/LiveCenter'))
const InteractionCenter = lazy(() => import('./pages/InteractionCenter'))
const UserManagement = lazy(() => import('./pages/UserManagement'))
const AdminAccounts = lazy(() => import('./pages/AdminAccounts'))
const AdminOverview = lazy(() => import('./pages/AdminOverview'))
const AdminAuditLogs = lazy(() => import('./pages/AdminAuditLogs'))
const PersonalCenter = lazy(() => import('./pages/PersonalCenter'))
const PromoteCenter = lazy(() => import('./pages/PromoteCenter'))

export interface NavItem {
  to: string
  label: string
  i18n?: string
  icon?: React.ComponentType<IconProps>
  el: React.ReactNode
  subItems?: NavItem[]
  badge?: string | number
}

export interface NavGrp {
  title: string
  i18n?: string
  items: NavItem[]
}

// 1. 创作者工作台核心业务模块 (所有用户可见)
const USER_NAV: NavGrp[] = [
  {
    title: '工作台',
    i18n: 'nav.user_workbench',
    items: [
      { to: '/dashboard', label: '总览', i18n: 'nav.dashboard', icon: DashboardIcon, el: <Dashboard /> },
      { to: '/content', label: '内容创作', i18n: 'nav.content_center', icon: ParseIcon, el: <ContentStudio /> },
      { to: '/live', label: '直播监控', i18n: 'nav.live_center', icon: LiveIcon, el: <LiveCenter /> },
      { to: '/interaction', label: '智能互动', i18n: 'nav.interaction', icon: IMIcon, el: <InteractionCenter /> },
      { to: '/accounts', label: '账号中心', i18n: 'nav.accounts', icon: AccountsIcon, el: <Accounts /> },
      { to: '/plugins', label: '插件功能', i18n: 'nav.plugins_features', icon: PluginsIcon, el: <Plugins /> },
    ],
  },
]

// 2. 个人管理面板 (所有登录用户可见 · 个人资料、会员特权、托管账号、操作审计与密码安全)
const PERSONAL_NAV: NavGrp[] = [
  {
    title: '个人管理中心',
    i18n: 'portal.personal_center',
    items: [
      { to: '/user/profile', label: '个人概况与资料', icon: DashboardIcon, el: <PersonalCenter defaultTab="profile" /> },
      { to: '/user/vip', label: '我的会员与特权', icon: AnalyticsIcon, el: <PersonalCenter defaultTab="vip" /> },
      { to: '/user/accounts', label: '托管抖音账号', icon: AccountsIcon, el: <PersonalCenter defaultTab="accounts" /> },
      { to: '/user/deepseek', label: 'DeepSeek 账号与模型', icon: AIAssistantIcon, el: <PersonalCenter defaultTab="deepseek" /> },
      { to: '/user/audit', label: '我的操作审计', icon: AlertsIcon, el: <PersonalCenter defaultTab="audit" /> },
      { to: '/user/security', label: '账号安全与密码', icon: SettingsIcon, el: <PersonalCenter defaultTab="security" /> },
    ],
  },
]

// 3. 管理员面板 (SaaS 运营管控 · 仅管理员可见)
const ADMIN_PANEL_NAV: NavGrp[] = [
  {
    title: 'SaaS 运营管控',
    i18n: 'portal.admin_panel',
    items: [
      { to: '/admin/overview', label: '运营数据概览', i18n: 'nav.admin_overview', icon: AnalyticsIcon, el: <AdminOverview /> },
      { to: '/admin/users', label: '租户与会员管理', i18n: 'nav.admin_users', icon: AccountsIcon, el: <UserManagement /> },
      { to: '/admin/accounts', label: '租户账号看板', i18n: 'nav.admin_accounts', icon: AccountsIcon, el: <AdminAccounts /> },
      { to: '/admin/audit', label: '操作审计日志', i18n: 'nav.admin_audit', icon: AlertsIcon, el: <AdminAuditLogs /> },
    ],
  },
]

// 4. 整个系统管理面板 (系统技术运维 · 仅管理员可见)
const SYSTEM_NAV: NavGrp[] = [
  {
    title: '系统技术运维',
    i18n: 'portal.system_console',
    items: [
      { to: '/admin/settings', label: '系统设置', i18n: 'nav.settings', icon: SettingsIcon, el: <Settings /> },
      { to: '/admin/capability', label: '逆向探针', i18n: 'nav.capability', icon: CapabilityIcon, el: <Capability /> },
      { to: '/admin/alerts', label: '监控告警', i18n: 'nav.alerts', icon: AlertsIcon, el: <Alerts /> },
    ],
  },
]

// 兼容所有历史旧路由映射，确保零断链
const LEGACY_ROUTES: NavItem[] = [
  { to: '/login', label: '登录', el: <Login /> },
  { to: '/mall', label: '自营优选', icon: ShoppingBagIcon, el: <PromoteCenter /> },
  { to: '/commerce', label: '自营优选', icon: ShoppingBagIcon, el: <PromoteCenter /> },
  { to: '/user/center', label: '个人管理中心', icon: DashboardIcon, el: <PersonalCenter defaultTab="profile" /> },
  { to: '/parse', label: '视频/图文解析', icon: ParseIcon, el: <ContentStudio defaultTab="parse" /> },
  { to: '/user', label: '用户批量采集', icon: UserBatchIcon, el: <ContentStudio defaultTab="user" /> },
  { to: '/library', label: '本地资料库', icon: LibraryIcon, el: <ContentStudio defaultTab="library" /> },
  { to: '/me', label: '我的内容', icon: MyContentIcon, el: <ContentStudio defaultTab="me" /> },
  { to: '/discover', label: '全网热点创作雷达', icon: DiscoverIcon, el: <PluginPageView pluginId="trending-discover" /> },
  { to: '/rooms', label: '采集房间', icon: RoomsIcon, el: <LiveCenter /> },
  { to: '/recordings', label: '直播自动录制', icon: RecordingsIcon, el: <PluginPageView pluginId="live-recorder" /> },
  { to: '/analytics', label: '小黄车数据分析', icon: AnalyticsIcon, el: <PluginPageView pluginId="live-cart-analytics" /> },
  { to: '/live-rank', label: '直播人气榜', icon: LiveRankIcon, el: <PluginPageView pluginId="live-rank-cast" /> },
  { to: '/rank', label: '横向大盘排行', icon: RankIcon, el: <PluginPageView pluginId="live-rank-cast" /> },
  { to: '/im', label: '私信', icon: IMIcon, el: <InteractionCenter defaultTab="im" /> },
  { to: '/comment-ai', label: '评论 AI', icon: CommentAIIcon, el: <PluginPageView pluginId="comment-ai-bot" /> },
  { to: '/assistant', label: 'AI 助手', icon: AIAssistantIcon, el: <InteractionCenter defaultTab="assistant" /> },
  { to: '/ai', label: 'AI 带货复盘报告', icon: AIReportsIcon, el: <PluginPageView pluginId="ai-analytics-report" /> },
  { to: '/settings', label: '设置', icon: SettingsIcon, el: <Settings /> },
  { to: '/capability', label: '能力总览', icon: CapabilityIcon, el: <Capability /> },
  { to: '/alerts', label: '告警', icon: AlertsIcon, el: <Alerts /> },
]


function getNavLabel(it?: NavItem): string {
  if (!it) return ''
  const lang = getLang()
  if (lang === 'en' && it.i18n) {
    const text = t(it.i18n, undefined, it.label)
    if (text && !text.includes('missing') && !text.includes('缺失')) {
      return text
    }
  }
  return it.label || (it.i18n ? t(it.i18n, undefined, '') : '')
}

function KeepAlivePages(props: { pluginItems?: NavItem[] }) {
  const loc = useLocation()
  const path = loc.pathname
  const { can, isAdmin } = usePermissions()
  const { isAuthenticated } = useAuth()
  const [mounted, setMounted] = useState<string[]>([])
  useLang()

  const allPages = useMemo(() => {
    const list: NavItem[] = [
      ...USER_NAV.flatMap((g) => g.items),
      ...PERSONAL_NAV.flatMap((g) => g.items),
      ...ADMIN_PANEL_NAV.flatMap((g) => g.items),
      ...SYSTEM_NAV.flatMap((g) => g.items),
      ...LEGACY_ROUTES,
      ...(props.pluginItems ?? []),
    ]
    // 严格按 to 路径去重，杜绝任何重复挂载渲染
    return Array.from(new Map(list.map((it) => [it.to, it])).values())
  }, [props.pluginItems])

  const isPermitted = (to: string): boolean => {
    if (!isAuthenticated) {
      return ['/dashboard', '/content', '/parse', '/', '/login'].includes(to)
    }
    if (isAdmin) return true
    if (to.startsWith('/plugins')) return true
    if (to === '/live' || to === '/rooms' || to === '/recordings' || to === '/analytics') {
      return can('live_monitor')
    }
    if (to === '/interaction' || to === '/im' || to === '/comment-ai' || to === '/assistant' || to === '/ai') {
      return can('im_bot') || can('ai_copywriting')
    }
    if (to.startsWith('/admin') || to.startsWith('/system') || ['/settings', '/capability', '/alerts'].includes(to)) {
      return isAdmin
    }
    return true
  }

  const isPluginSub = path.startsWith('/plugins/') && path.length > '/plugins/'.length
  const valid = (allPages.some((it) => it.to === path) || isPluginSub) && isPermitted(path)

  useEffect(() => {
    if (!valid) return
    setMounted((prev) => (prev.includes(path) ? prev : [...prev, path]))
  }, [path, valid])

  if (!valid) return <Navigate to="/dashboard" replace />

  const matchedPage = allPages.find((it) => it.to === path)

  return (
    <Suspense
      fallback={
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', minHeight: '300px', color: 'var(--fg3)', fontSize: '13px' }}>
          <span style={{ display: 'inline-block', marginRight: '8px' }}>⏳</span>
          <span>加载中...</span>
        </div>
      }
    >
      {allPages.map((it) => {
        if (!isPermitted(it.to)) return null
        return (
          <div
            key={it.to}
            style={{ display: path === it.to ? 'block' : 'none' }}
          >
            {mounted.includes(it.to) ? it.el : null}
          </div>
        )
      })}
      {isPluginSub && !matchedPage && (
        <div style={{ display: 'block' }}>
          <PluginPageView pluginId={path.slice('/plugins/'.length)} />
        </div>
      )}
    </Suspense>
  )
}

export default function App() {
  useLang()
  const { isAuthenticated, loading, user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const { can } = usePermissions()
  const { activeAccount } = useAccount()
  const loc = useLocation()
  const navigate = useNavigate()
  const [navOpen, setNavOpen] = useState(false)
  const [installedPlugins, setInstalledPlugins] = useState<any[]>([])
  const fetchInstalledPlugins = useCallback(() => {
    api
      .get<{ ok?: boolean; plugins?: any[] }>('/api/plugins')
      .then((res) => {
        if (res && Array.isArray(res.plugins)) {
          setInstalledPlugins(res.plugins)
        }
      })
      .catch(() => {})
  }, [])

  useEffect(() => {
    if (!isAuthenticated) return
    fetchInstalledPlugins()
    const onPluginChanged = () => fetchInstalledPlugins()
    window.addEventListener('plugin:changed', onPluginChanged)
    return () => window.removeEventListener('plugin:changed', onPluginChanged)
  }, [isAuthenticated, fetchInstalledPlugins])


  // 四大独立管理工作台：'creator' (创作者工作台) | 'personal' (个人管理面板) | 'admin' (管理员面板) | 'system' (系统管理面板)
  const portalMode: 'creator' | 'personal' | 'admin' | 'system' = useMemo(() => {
    const p = loc.pathname
    if (p.startsWith('/user/')) {
      return 'personal'
    }
    if (p.startsWith('/plugins')) {
      return 'creator'
    }
    if (
      p.startsWith('/system') ||
      ['/admin/settings', '/admin/plugins', '/admin/capability', '/admin/alerts', '/settings', '/capability', '/alerts'].includes(p)
    ) {
      return 'system'
    }
    if (
      ['/admin/users', '/admin/accounts', '/admin/overview', '/admin/audit'].includes(p)
    ) {
      return 'admin'
    }
    return 'creator'
  }, [loc.pathname])

  // 零信任路由拦截：无权限严禁进入未授权路由与面板
  useEffect(() => {
    if (loading || !isAuthenticated) return
    const p = loc.pathname
    if (p === '/live' && !can('live_monitor')) {
      navigate('/dashboard', { replace: true })
    } else if (p === '/interaction' && !can('im_bot') && !can('ai_copywriting')) {
      navigate('/dashboard', { replace: true })
    } else if (p === '/admin/plugins') {
      navigate('/plugins', { replace: true })
      return
    }
    if (!isAdmin && (portalMode === 'admin' || portalMode === 'system')) {
      navigate('/dashboard', { replace: true })
    }
  }, [can, isAdmin, portalMode, loc.pathname, navigate, loading, isAuthenticated])

  useEffect(() => { setNavOpen(false) }, [loc.pathname])
  useEffect(() => {
    if (!navOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setNavOpen(false)
    }
    document.body.classList.add('nav-lock')
    window.addEventListener('keydown', onKey)
    return () => {
      document.body.classList.remove('nav-lock')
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

  // 商城与广告板块全局状态同步
  const [mallEnabled, setMallEnabled] = useState<boolean>(true)
  useEffect(() => {
    const fetchConfig = () => {
      api
        .get<{ ok: boolean; config: { mall_enabled?: boolean } }>('/api/mall/config')
        .then((res) => {
          if (res && res.config && typeof res.config.mall_enabled === 'boolean') {
            setMallEnabled(res.config.mall_enabled)
          }
        })
        .catch(() => {})
    }
    fetchConfig()

    const handleUpdate = (e: any) => {
      if (e?.detail && typeof e.detail.mall_enabled === 'boolean') {
        setMallEnabled(e.detail.mall_enabled)
      } else {
        fetchConfig()
      }
    }

    window.addEventListener('mall:config-updated', handleUpdate)
    return () => {
      window.removeEventListener('mall:config-updated', handleUpdate)
    }
  }, [])

  const activeId = activeAccount?.account_id ?? ''
  const [loginWarn, setLoginWarn] = useState<{
    ok?: boolean
    status_code?: number | null
    hint?: string
  } | null>(null)

  useEffect(() => {
    if (!activeId) {
      setLoginWarn(null)
      return
    }
    let cancelled = false
    const check = () => {
      api
        .get<{ ok?: boolean; status_code?: number | null; hint?: string }>(
          `/api/accounts/${encodeURIComponent(activeId)}/login_check`,
        )
        .then((r) => {
          if (!cancelled) setLoginWarn(r && r.ok === false ? r : null)
        })
        .catch(() => {})
    }
    check()
    const iv = window.setInterval(check, 10 * 60 * 1000)
    return () => {
      cancelled = true
      window.clearInterval(iv)
    }
  }, [activeId])

  // 动态零信任导航过滤：无权项彻底不在菜单数组中
  const filteredUserNav = useMemo(() => {
    const items: NavItem[] = [
      { to: '/dashboard', label: '总览', i18n: 'nav.dashboard', icon: DashboardIcon, el: <Dashboard /> },
      { to: '/content', label: '内容创作', i18n: 'nav.content_center', icon: ParseIcon, el: <ContentStudio /> },
    ]
    if (can('live_monitor')) {
      items.push({ to: '/live', label: '直播监控', i18n: 'nav.live_center', icon: LiveIcon, el: <LiveCenter /> })
    }
    if (can('im_bot') || can('ai_copywriting')) {
      items.push({ to: '/interaction', label: '智能互动', i18n: 'nav.interaction', icon: IMIcon, el: <InteractionCenter /> })
    }
    items.push({ to: '/accounts', label: '账号中心', i18n: 'nav.accounts', icon: AccountsIcon, el: <Accounts /> })
    const pluginSubItems: NavItem[] = installedPlugins
      .filter((p) => p && p.plugin_id)
      .map((p) => {
        let label = p.name || p.plugin_id
        const pid = p.plugin_id.toLowerCase()
        if (pid.includes('audience') || pid.includes('messenger')) {
          label = '🎯 ' + (p.name || '直播间获客群发')
        } else if (pid.includes('cart') || pid.includes('ranker')) {
          label = '🛒 ' + (p.name || '小黄车销量榜单')
        } else if (pid.includes('1688') || pid.includes('merchant')) {
          label = '🏪 ' + (p.name || '1688商家对接')
        } else if (pid.includes('rank') && pid.includes('cast')) {
          label = '🏆 ' + (p.name || '直播人气榜投屏')
        } else if (pid.includes('recorder')) {
          label = '📹 ' + (p.name || '直播自动录制')
        } else if (pid.includes('push') || pid.includes('direct')) {
          label = '🚀 ' + (p.name || '直播伴侣推流')
        } else if (pid.includes('discover') || pid.includes('trending')) {
          label = '🔥 ' + (p.name || '全网热点创作')
        } else if (pid.includes('comment')) {
          label = '💬 ' + (p.name || '评论区AI获客')
        } else if (pid.includes('report') || (pid.includes('analytics') && pid.includes('ai'))) {
          label = '📊 ' + (p.name || '带货复盘周报')
        } else if (pid.includes('lottery') || pid.includes('danmaku')) {
          label = '🎁 ' + (p.name || '弹幕抽奖互动')
        } else if (pid.includes('webhook') || pid.includes('bot')) {
          label = '🤖 ' + (p.name || '风控告警机器人')
        } else {
          label = '🔌 ' + label
        }
        if (!p.enabled) {
          label += ' (停用)'
        }
        return {
          to: `/plugins/${p.plugin_id}`,
          label,
          el: <PluginPageView pluginId={p.plugin_id} />,
        }
      })

    items.push({
      to: '/plugins',
      label: '插件功能',
      i18n: 'nav.plugins_features',
      icon: PluginsIcon,
      el: <Plugins />,
      subItems: pluginSubItems,
    })
    return [{ title: '工作台', i18n: 'nav.user_workbench', items }]
  }, [can, mallEnabled, isAdmin])

  // 当前视图对应的导航组
  const currentNavGroups = useMemo(() => {
    if (portalMode === 'personal') return PERSONAL_NAV
    if (portalMode === 'admin') return isAdmin ? ADMIN_PANEL_NAV : filteredUserNav
    if (portalMode === 'system') return isAdmin ? SYSTEM_NAV : filteredUserNav
    return filteredUserNav
  }, [portalMode, isAdmin, filteredUserNav])

  // 当前模态标题与元数据
  const portalMeta = useMemo(() => {
    if (portalMode === 'personal') {
      return {
        badge: '个人管理',
        title: '个人管理面板',
        crumb: '个人中心 · 个人管理面板',
        color: '#0ea5e9'
      }
    }
    if (portalMode === 'admin') {
      return {
        badge: 'SaaS 运营',
        title: '管理员面板',
        crumb: 'SaaS 运营中心 · 管理员面板',
        color: '#8b5cf6'
      }
    }
    if (portalMode === 'system') {
      return {
        badge: '技术运维',
        title: '系统管理面板',
        crumb: '系统技术运维 · 管理后台',
        color: '#3b82f6'
      }
    }
    return {
      badge: '创作者',
      title: '创作者工作台',
      crumb: '创作者工作台',
      color: '#10b981'
    }
  }, [portalMode])

  // 动态提取当前面包屑
  const { activeItem } = useMemo(() => {
    for (const g of currentNavGroups) {
      for (const item of g.items) {
        if (item.to === loc.pathname) return { activeItem: item }
        if (item.subItems) {
          const sub = item.subItems.find((s) => s.to === loc.pathname)
          if (sub) return { activeItem: sub }
        }
      }
    }
    const legacy = LEGACY_ROUTES.find((item) => item.to === loc.pathname)
    if (legacy) {
      return { activeItem: legacy }
    }
    return { activeItem: currentNavGroups[0]?.items[0] }
  }, [currentNavGroups, loc.pathname])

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
        正在加载控制台配置...
      </div>
    )
  }

  if (loc.pathname === '/login') {
    if (isAuthenticated) {
      return <Navigate to="/dashboard" replace />
    }
    return <Login />
  }

  const isGuestAllowed = ['/dashboard', '/content', '/parse', '/', '/login'].includes(loc.pathname)
  if (!isAuthenticated && !isGuestAllowed) {
    return <Navigate to={`/login?redirect=${encodeURIComponent(loc.pathname)}`} replace />
  }

  return (
    <>
      {authFailed && (
        <div role="alert" className="topalert">
          API 鉴权失败 (401): 登录已失效或无权访问，请重新登录。
        </div>
      )}
      {loginWarn && (
        <div role="alert" className="topalert">
          账号网页登录态已失效
          {loginWarn.status_code ? ` (status_code=${loginWarn.status_code})` : ''}
          ：小黄车、关注开播列表、私信、我的内容等依赖登录的能力都会失败。
          <Link to="/accounts">去「账号」页重新扫码登录</Link>
          {loginWarn.hint ? <span className="muted"> · {loginWarn.hint}</span> : null}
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
        <aside className="side">
          <div className="side-brand">
            <div className="side-brand-badge">
              <span className="side-logo-glow" aria-hidden />
              <span className="side-logo">抖</span>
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
              aria-label="关闭导航"
              onClick={() => setNavOpen(false)}
            >
              <CloseIcon size={16} />
            </button>
          </div>

          {/* 纯净导航菜单 (可自适应滚动) */}
          <div className="side-nav-scroll">
            {currentNavGroups.map((g) => (
              <div key={g.title} className="side-grp">
                <div className="grp">{g.i18n ? t(g.i18n, undefined, g.title) : g.title}</div>
                {g.items.map((it) => {
                  const Icon = it.icon
                  return (
                    <div key={it.to} className="nav-item-container">
                      <NavLink
                        to={it.to}
                        title={getNavLabel(it)}
                        className={({ isActive }) => {
                          const isChildActive = (it.subItems?.some((s) => s.to === loc.pathname)) ?? false
                          return 'nav' + (isActive || isChildActive ? ' on' : '')
                        }}
                      >
                        <span className="nav-icon-wrap" aria-hidden>
                          {Icon ? <Icon size={16} /> : <span className="dot" />}
                        </span>
                        <span className="nav-label">{getNavLabel(it)}</span>
                        {it.subItems && it.subItems.length > 0 && (
                          <span
                            style={{
                              fontSize: 10,
                              padding: '1px 6px',
                              borderRadius: 10,
                              background: 'rgba(59, 130, 246, 0.15)',
                              color: 'var(--primary, #3b82f6)',
                              fontWeight: 600,
                              marginLeft: 'auto',
                              marginRight: 6,
                            }}
                          >
                            {it.subItems.length}
                          </span>
                        )}
                        <span className="nav-active-pill" aria-hidden />
                      </NavLink>

                      {/* 插件已安装列表：左侧二级子 Tab */}
                      {it.subItems && it.subItems.length > 0 && (
                        <div
                          className="nav-sub-list"
                          style={{
                            paddingLeft: 18,
                            margin: '2px 0 6px',
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 2,
                          }}
                        >
                          {it.subItems.map((sub) => {
                            const SubIcon = sub.icon
                            return (
                              <NavLink
                                key={sub.to}
                                to={sub.to}
                                title={getNavLabel(sub)}
                                className={({ isActive }) => 'nav nav-sub' + (isActive ? ' on' : '')}
                                style={({ isActive }) => ({
                                  fontSize: 12,
                                  padding: '5px 8px',
                                  borderRadius: 6,
                                  display: 'flex',
                                  alignItems: 'center',
                                  gap: 6,
                                  background: isActive ? 'rgba(59, 130, 246, 0.15)' : 'transparent',
                                  color: isActive ? 'var(--primary, #3b82f6)' : 'var(--text-secondary, #666)',
                                  fontWeight: isActive ? 600 : 400,
                                })}
                              >
                                <span
                                  className="nav-icon-wrap"
                                  style={{
                                    width: 14,
                                    height: 14,
                                    display: 'flex',
                                    alignItems: 'center',
                                    justifyContent: 'center',
                                  }}
                                >
                                  {SubIcon ? <SubIcon size={12} /> : <span className="dot" style={{ width: 4, height: 4, borderRadius: '50%', background: 'currentColor' }} />}
                                </span>
                                <span
                                  className="nav-label"
                                  style={{
                                    overflow: 'hidden',
                                    textOverflow: 'ellipsis',
                                    whiteSpace: 'nowrap',
                                  }}
                                >
                                  {getNavLabel(sub)}
                                </span>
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
                <span>工作台矩阵</span>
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
                  title="创作者工作台"
                  className={'side-workspace-tab creator' + (portalMode === 'creator' ? ' active' : '')}
                >
                  <span className="tab-icon">🎨</span>
                  <span className="tab-text">{isAdmin ? '创作' : '创作者工作台'}</span>
                </button>

                <button
                  type="button"
                  onClick={() => { setNavOpen(false); navigate('/user/profile') }}
                  title="个人管理面板"
                  className={'side-workspace-tab personal' + (portalMode === 'personal' ? ' active' : '')}
                >
                  <span className="tab-icon">👤</span>
                  <span className="tab-text">{isAdmin ? '个人' : '个人管理面板'}</span>
                </button>

                {isAdmin && (
                  <>
                    <button
                      type="button"
                      onClick={() => { setNavOpen(false); navigate('/admin/overview') }}
                      title="管理员面板 (SaaS 运营)"
                      className={'side-workspace-tab admin' + (portalMode === 'admin' ? ' active' : '')}
                    >
                      <span className="tab-icon">👥</span>
                      <span className="tab-text">运营</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => { setNavOpen(false); navigate('/admin/settings') }}
                      title="系统管理面板 (技术运维)"
                      className={'side-workspace-tab system' + (portalMode === 'system' ? ' active' : '')}
                    >
                      <span className="tab-icon">⚙️</span>
                      <span className="tab-text">运维</span>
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
                <span>🔑 登录 / 注册账号</span>
              </button>
              <div style={{ fontSize: 11, color: 'var(--fg3)', textAlign: 'center', marginTop: 6 }}>
                游客体验中 · 每日免登视频解析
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
            <span className="side-footer-label">控制台矩阵系统</span>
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
                aria-label="打开导航"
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
              {portalMode === 'creator' && (
                <div className="topbar-account">
                  <AccountSwitcher compact />
                </div>
              )}
              <div className="topbar-divider" />
              <button
                type="button"
                className="topbar-btn"
                title={t('common.refresh')}
                aria-label={t('common.refresh')}
                onClick={() => window.location.reload()}
              >
                <RefreshIcon size={15} />
              </button>
              <ThemeSwitch compact />
              <LangSwitch />
              {isAuthenticated ? (
                <UserNavPill />
              ) : (
                <button
                  type="button"
                  className="topbar-btn"
                  onClick={() => navigate('/login')}
                  style={{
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
                  登录 / 注册
                </button>
              )}
            </div>
          </header>

          <main className="main">
            <KeepAlivePages key={activeAccount?.account_id ?? 'no-account'} />
          </main>
        </div>
      </div>
    </>
  )
}
