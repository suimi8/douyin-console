import type { ComponentType, ReactNode } from 'react'
import { Navigate } from 'react-router-dom'
import { lazyWithRetry } from '../lib/lazyRetry'
import { getLang, hasKey, t } from '../i18n'
import { platformDisplayName } from '../PlatformContext'
import { formatPluginSidebarLabel } from '../lib/pluginRegistry'
import Login from '../pages/Login'
import type { InstalledPluginRecord } from '../pages/PluginPageView'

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
  RadarIcon,
  PhoneBotIcon,
  PluginsIcon,
  AccountsIcon,
  SettingsIcon,
  CapabilityIcon,
  ShoppingBagIcon,
  type IconProps,
} from '../components/Icons'
// 路由代码拆分 (Code Splitting / Lazy Loading) 极致压缩首屏体积；使用 lazyWithRetry 防止发版后旧哈希 chunk 报错
const Dashboard = lazyWithRetry(() => import('../pages/Dashboard'))
const Settings = lazyWithRetry(() => import('../pages/Settings'))
const Plugins = lazyWithRetry(() => import('../pages/Plugins'))
const PluginPageView = lazyWithRetry(() => import('../pages/PluginPageView'))
const Capability = lazyWithRetry(() => import('../pages/Capability'))
const Alerts = lazyWithRetry(() => import('../pages/Alerts'))
const ContentStudio = lazyWithRetry(() => import('../pages/ContentStudio'))
// const DiscoverHot = lazyWithRetry(() => import('../pages/DiscoverHot'))
const InteractionCenter = lazyWithRetry(() => import('../pages/InteractionCenter'))
const UserManagement = lazyWithRetry(() => import('../pages/UserManagement'))
const AdminAccounts = lazyWithRetry(() => import('../pages/AdminAccounts'))
const AdminOverview = lazyWithRetry(() => import('../pages/AdminOverview'))
const AdminAuditLogs = lazyWithRetry(() => import('../pages/AdminAuditLogs'))
const PersonalCenter = lazyWithRetry(() => import('../pages/PersonalCenter'))
const PromoteCenter = lazyWithRetry(() => import('../pages/PromoteCenter'))
const PlatformWorkbench = lazyWithRetry(() => import('../pages/PlatformWorkbench'))

export interface NavItem {
  to: string
  label: string
  i18n?: string
  icon?: ComponentType<IconProps>
  el: ReactNode
  subItems?: NavItem[]
  badge?: string | number
}

export interface NavGrp {
  title: string
  i18n?: string
  items: NavItem[]
}

// 1. 创作者工作台核心业务模块 (所有用户可见)
export const USER_NAV: NavGrp[] = [
  {
    title: 'workbench',
    i18n: 'nav.user_workbench',
    items: [
      { to: '/dashboard', label: '', i18n: 'nav.dashboard', icon: DashboardIcon, el: <Dashboard /> },
      { to: '/content', label: '', i18n: 'nav.content_center', icon: ParseIcon, el: <ContentStudio /> },
      { to: '/interaction', label: '', i18n: 'nav.interaction', icon: IMIcon, el: <InteractionCenter /> },
      { to: '/plugins', label: '', i18n: 'nav.plugins_features', icon: PluginsIcon, el: <Plugins /> },
    ],
  },
]

// 2. 个人管理面板 (所有登录用户可见 · 个人资料、会员特权、托管账号、操作审计与密码安全)
export const PERSONAL_NAV: NavGrp[] = [
  {
    title: 'personal',
    i18n: 'portal.personal_center',
    items: [
      { to: '/user/profile', label: '', i18n: 'nav.personal_profile', icon: DashboardIcon, el: <PersonalCenter defaultTab="profile" /> },
      { to: '/user/vip', label: '', i18n: 'nav.personal_vip', icon: AnalyticsIcon, el: <PersonalCenter defaultTab="vip" /> },
      { to: '/user/accounts', label: '', i18n: 'nav.personal_accounts', icon: AccountsIcon, el: <PersonalCenter /> },
      { to: '/user/audit', label: '', i18n: 'nav.personal_audit', icon: AlertsIcon, el: <PersonalCenter defaultTab="audit" /> },
      { to: '/user/security', label: '', i18n: 'nav.personal_security', icon: SettingsIcon, el: <PersonalCenter defaultTab="security" /> },
    ],
  },
]

// 3. 管理员面板 (SaaS 运营管控 · 仅管理员可见)
export const ADMIN_PANEL_NAV: NavGrp[] = [
  {
    title: 'admin',
    i18n: 'portal.admin_panel',
    items: [
      { to: '/admin/overview', label: '', i18n: 'nav.admin_overview', icon: AnalyticsIcon, el: <AdminOverview /> },
      { to: '/admin/users', label: '', i18n: 'nav.admin_users', icon: AccountsIcon, el: <UserManagement /> },
      { to: '/admin/accounts', label: '', i18n: 'nav.admin_accounts', icon: AccountsIcon, el: <AdminAccounts /> },
      { to: '/admin/audit', label: '', i18n: 'nav.admin_audit', icon: AlertsIcon, el: <AdminAuditLogs /> },
    ],
  },
]

// 4. 整个系统管理面板 (系统技术运维 · 仅管理员可见)
export const SYSTEM_NAV: NavGrp[] = [
  {
    title: 'system',
    i18n: 'portal.system_console',
    items: [
      { to: '/admin/settings', label: '', i18n: 'nav.settings', icon: SettingsIcon, el: <Settings /> },
      { to: '/admin/capability', label: '', i18n: 'nav.capability', icon: CapabilityIcon, el: <Capability /> },
      { to: '/admin/alerts', label: '', i18n: 'nav.alerts', icon: AlertsIcon, el: <Alerts /> },
    ],
  },
]

// 兼容所有历史旧路由映射，确保零断链
export const LEGACY_ROUTES: NavItem[] = [
  { to: '/login', label: '', i18n: 'chrome.nav.login', el: <Login /> },
  { to: '/platform-hub', label: '', i18n: 'chrome.nav.platformHub', icon: ParseIcon, el: <PlatformWorkbench /> },
  { to: '/accounts', label: '', i18n: 'nav.accounts', icon: AccountsIcon, el: <Navigate to="/user/accounts" replace /> },
  { to: '/admin/plugins', label: '', i18n: 'nav.plugins_features', el: <Navigate to="/plugins" replace /> },
  { to: '/mall', label: '', i18n: 'nav.promote_mall', icon: ShoppingBagIcon, el: <PromoteCenter /> },
  { to: '/commerce', label: '', i18n: 'nav.promote_mall', icon: ShoppingBagIcon, el: <PromoteCenter /> },
  { to: '/user/center', label: '', i18n: 'portal.personal_panel', icon: DashboardIcon, el: <PersonalCenter defaultTab="profile" /> },
  { to: '/user/deepseek', label: '', i18n: 'chrome.nav.deepseekProxy', icon: AIAssistantIcon, el: <Navigate to="/plugins/ai.proxy.hub?tab=deepseek" replace /> },
  { to: '/parse', label: '', i18n: 'nav.parse', icon: ParseIcon, el: <ContentStudio defaultTab="parse" /> },
  { to: '/user', label: '', i18n: 'nav.user', icon: UserBatchIcon, el: <ContentStudio defaultTab="user" /> },
  { to: '/library', label: '', i18n: 'nav.library', icon: LibraryIcon, el: <ContentStudio defaultTab="library" /> },
  { to: '/me', label: '', i18n: 'nav.me', icon: MyContentIcon, el: <ContentStudio defaultTab="me" /> },
  { to: '/discover', label: '', i18n: 'chrome.nav.discoverRadar', icon: DiscoverIcon, el: <Navigate to="/plugins/commerce.insights.suite?tab=discover" replace /> },
  { to: '/live', label: '', i18n: 'nav.live_center', icon: LiveIcon, el: <Navigate to="/plugins/live.ops.suite?tab=monitor" replace /> },
  { to: '/rooms', label: '', i18n: 'nav.rooms', icon: RoomsIcon, el: <Navigate to="/plugins/live.ops.suite?tab=monitor" replace /> },
  { to: '/recordings', label: '', i18n: 'chrome.nav.liveRecorder', icon: RecordingsIcon, el: <Navigate to="/plugins/live.ops.suite?tab=recorder" replace /> },
  { to: '/analytics', label: '', i18n: 'chrome.nav.cartAnalytics', icon: AnalyticsIcon, el: <Navigate to="/plugins/commerce.insights.suite?tab=analytics" replace /> },
  { to: '/live-rank', label: '', i18n: 'chrome.nav.liveRank', icon: LiveRankIcon, el: <Navigate to="/plugins/live.ops.suite?tab=rank" replace /> },
  { to: '/rank', label: '', i18n: 'chrome.nav.globalRank', icon: RankIcon, el: <Navigate to="/plugins/live.ops.suite?tab=rank" replace /> },
  { to: '/im', label: '', i18n: 'nav.im', icon: IMIcon, el: <InteractionCenter defaultTab="im" /> },
  { to: '/comment-ai', label: '', i18n: 'nav.comment_ai', icon: CommentAIIcon, el: <Navigate to="/plugins/douyin.engagement.suite?tab=comment" replace /> },
  { to: '/leads', label: '', i18n: 'nav.leads', icon: RadarIcon, el: <Navigate to="/plugins/growth.outbound.suite?tab=radar" replace /> },
  { to: '/outbound', label: '', i18n: 'nav.outbound', icon: PhoneBotIcon, el: <Navigate to="/plugins/growth.outbound.suite?tab=outbound" replace /> },
  { to: '/assistant', label: '', i18n: 'nav.assistant', icon: AIAssistantIcon, el: <InteractionCenter defaultTab="assistant" /> },
  { to: '/ai', label: '', i18n: 'chrome.nav.commerceReports', icon: AIReportsIcon, el: <Navigate to="/plugins/commerce.insights.suite?tab=reports" replace /> },
  { to: '/settings', label: '', i18n: 'nav.settings', icon: SettingsIcon, el: <Settings /> },
  { to: '/capability', label: '', i18n: 'nav.capability', icon: CapabilityIcon, el: <Capability /> },
  { to: '/alerts', label: '', i18n: 'nav.alerts', icon: AlertsIcon, el: <Alerts /> },
]


export function getNavLabel(it?: NavItem): string {
  if (!it) return ''
  if (it.i18n && hasKey(it.i18n)) {
    return t(it.i18n)
  }
  return it.label || (it.i18n ? t(it.i18n, undefined, '') : '')
}

type PluginRoute = { canonicalId: string; plugin?: InstalledPluginRecord }

export type PortalMode = 'creator' | 'personal' | 'admin' | 'system'

export function getPortalMode(p: string): PortalMode {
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
}

export function buildCreatorNavigation({ can, routes, isAuthenticated, activePlatform, activePlatformMeta }: {
  can: (feature: string) => boolean
  routes: PluginRoute[]
  isAuthenticated: boolean
  activePlatform: string
  activePlatformMeta?: { name: string; name_en?: string; platform_id?: string } | null
}): NavGrp[] {
  const lang = getLang()
  const isDouyinScope = activePlatform === 'all' || activePlatform === 'douyin'
  const items: NavItem[] = [
    { to: '/dashboard', label: '', i18n: 'nav.dashboard', icon: DashboardIcon, el: <Dashboard /> },
  ]
  if (isDouyinScope) {
    items.push({ to: '/content', label: '', i18n: 'nav.content_center', icon: ParseIcon, el: <ContentStudio /> })
  }
  if (!isAuthenticated) {
    return [{ title: 'workbench', i18n: 'nav.user_workbench', items }]
  }
  if (!isDouyinScope) {
    const platName = platformDisplayName(activePlatformMeta, lang) || activePlatform
    items.push({
      to: '/platform-hub',
      label: t('chrome.portal.platformTitle', { name: platName }),
      icon: ParseIcon,
      el: <PlatformWorkbench />,
    })
  }
  if (isDouyinScope && (can('im_bot') || can('ai_copywriting'))) {
    items.push({ to: '/interaction', label: '', i18n: 'nav.interaction', icon: IMIcon, el: <InteractionCenter /> })
  }
  const hasLiveSuite = routes.some((r) => r.canonicalId === 'live.ops.suite' || r.plugin?.plugin_id === 'live.ops.suite')
  const hasAutoEdit = routes.some((r) => r.canonicalId === 'video.auto.editor' || r.plugin?.plugin_id === 'video.auto.editor')
  if (isDouyinScope && hasLiveSuite) {
    items.push({
      to: '/recordings',
      label: '',
      i18n: 'nav.recordings',
      icon: RecordingsIcon,
      el: <Navigate to="/plugins/live.ops.suite?tab=recorder" replace />,
    })
  }
  if (hasAutoEdit) {
    items.push({
      to: '/plugins/video.auto.editor',
      label: '',
      i18n: 'chrome.nav.autoEdit',
      icon: LiveIcon,
      el: null,
    })
  }
  const pluginSubItems: NavItem[] = routes.flatMap(({ plugin }) =>
    plugin && plugin.plugin_id !== 'video.auto.editor'
      ? [{
          to: `/plugins/${plugin.plugin_id}`,
          label: formatPluginSidebarLabel(plugin),
          el: null,
        }]
      : [],
  )

  items.push({
    to: '/plugins',
    label: '',
    i18n: 'nav.plugins_features',
    icon: PluginsIcon,
    el: <Plugins />,
    subItems: pluginSubItems,
  })
  return [{ title: 'workbench', i18n: 'nav.user_workbench', items }]
}

export function buildPluginPages(routes: PluginRoute[]): NavItem[] {
  return routes.map(({ canonicalId, plugin }) => ({
    to: `/plugins/${canonicalId}`,
    label: plugin?.name || canonicalId,
    el: <PluginPageView pluginId={canonicalId} plugin={plugin} />,
  }))
}

export function buildPersonalNavigation(
  platforms: Array<{ platform_id: string; name: string; name_en?: string; icon?: string }>,
  allAccounts: Array<{ platform?: string }>,
): NavGrp[] {
  const lang = getLang()
  const accountSubItems: NavItem[] = platforms.map((pl) => {
    const cnt = allAccounts.filter(
      (a) => (String(a.platform || 'douyin').toLowerCase()) === pl.platform_id,
    ).length
    return {
      to: `/user/accounts/${pl.platform_id}`,
      label: `${pl.icon || '🔌'} ${platformDisplayName(pl, lang)}`,
      el: <PersonalCenter defaultTab="accounts" />,
      badge: cnt > 0 ? cnt : undefined,
    }
  })
  return PERSONAL_NAV.map((g) => ({
    ...g,
    items: g.items.map((it) =>
      it.to === '/user/accounts'
        ? { ...it, subItems: accountSubItems }
        : it,
    ),
  }))
}
