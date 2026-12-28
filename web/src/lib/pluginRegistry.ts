// 可扩展前端插件工作台注册表。
//
// 架构目标：
//   * 将历史旧插件 ID 兼容别名与内置自定义 React 工作台的平台归属集中管理；
//   * 未来新增任何平台的插件（如 xhs.note.matrix / bilibili.danmaku.ops）无需修改 App.tsx，
//     只声明 manifest.json 的 ui 面板即可自动通过 PanelViewer 零代码上线；
//     如需定制复杂交互页面，只需在此注册表登记 canonicalId 与元数据即可。

import { t } from '../i18n'
import { pluginDisplayName } from './pluginI18n'

export interface LegacyRouteResolution {
  canonicalId: string
  defaultTab: string
}

export interface PluginNavMeta {
  canonicalId: string
  icon: string
  fallbackLabelKey: string
  defaultPlatform: string
}

export const PLUGIN_NAV_META: Record<string, PluginNavMeta> = {
  'live.ops.suite': {
    canonicalId: 'live.ops.suite',
    icon: '🎬',
    fallbackLabelKey: 'chrome.plugin.meta.liveOps',
    defaultPlatform: 'douyin',
  },
  'commerce.insights.suite': {
    canonicalId: 'commerce.insights.suite',
    icon: '📊',
    fallbackLabelKey: 'chrome.plugin.meta.commerceInsights',
    defaultPlatform: 'douyin',
  },
  'douyin.engagement.suite': {
    canonicalId: 'douyin.engagement.suite',
    icon: '🎯',
    fallbackLabelKey: 'chrome.plugin.meta.douyinEngagement',
    defaultPlatform: 'douyin',
  },
  'growth.outbound.suite': {
    canonicalId: 'growth.outbound.suite',
    icon: '📡',
    fallbackLabelKey: 'chrome.plugin.meta.growthOutbound',
    defaultPlatform: 'douyin',
  },
  'ai.proxy.hub': {
    canonicalId: 'ai.proxy.hub',
    icon: '🤖',
    fallbackLabelKey: 'chrome.plugin.meta.aiProxyHub',
    defaultPlatform: 'global',
  },
  'xhs.ops.suite': {
    canonicalId: 'xhs.ops.suite',
    icon: '📕',
    fallbackLabelKey: 'chrome.plugin.meta.xhsOps',
    defaultPlatform: 'xiaohongshu',
  },
  'bilibili.ops.suite': {
    canonicalId: 'bilibili.ops.suite',
    icon: '📺',
    fallbackLabelKey: 'chrome.plugin.meta.bilibiliOps',
    defaultPlatform: 'bilibili',
  },
  'video.auto.editor': {
    canonicalId: 'video.auto.editor',
    icon: '🎬',
    fallbackLabelKey: 'chrome.plugin.meta.videoAutoEditor',
    defaultPlatform: 'global',
  },
  'media.image.toolkit': {
    canonicalId: 'media.image.toolkit',
    icon: '🖼️',
    fallbackLabelKey: 'chrome.plugin.meta.imageToolkit',
    defaultPlatform: 'global',
  },
  'douyin.ecommerce.suite': {
    canonicalId: 'douyin.ecommerce.suite',
    icon: '🛍️',
    fallbackLabelKey: 'chrome.plugin.meta.douyinEcommerce',
    defaultPlatform: 'douyin',
  },
}

export const LEGACY_ALIAS_MAP: Record<string, LegacyRouteResolution> = {
  // 1. 抖音直播全能运维套件 (6 合 1 · 直播监控/推流/录制/榜单/抽奖/告警全聚合)
  'live.ops.suite': { canonicalId: 'live.ops.suite', defaultTab: 'monitor' },
  'live-ops-suite': { canonicalId: 'live.ops.suite', defaultTab: 'monitor' },
  'live.direct.push': { canonicalId: 'live.ops.suite', defaultTab: 'push' },
  'live-direct-push': { canonicalId: 'live.ops.suite', defaultTab: 'push' },
  'live.recorder': { canonicalId: 'live.ops.suite', defaultTab: 'recorder' },
  'live-recorder': { canonicalId: 'live.ops.suite', defaultTab: 'recorder' },
  'live.rank.cast': { canonicalId: 'live.ops.suite', defaultTab: 'rank' },
  'live-rank-cast': { canonicalId: 'live.ops.suite', defaultTab: 'rank' },
  'danmaku.lottery': { canonicalId: 'live.ops.suite', defaultTab: 'lottery' },
  'danmaku-lottery': { canonicalId: 'live.ops.suite', defaultTab: 'lottery' },
  'live.webhook.bot': { canonicalId: 'live.ops.suite', defaultTab: 'webhook' },
  'live-webhook-bot': { canonicalId: 'live.ops.suite', defaultTab: 'webhook' },

  // 2. 抖音电商带货与数据洞察 (含博主洞察)
  'commerce.insights.suite': { canonicalId: 'commerce.insights.suite', defaultTab: 'cart' },
  'commerce-insights-suite': { canonicalId: 'commerce.insights.suite', defaultTab: 'cart' },
  'live.cart.ranker': { canonicalId: 'commerce.insights.suite', defaultTab: 'cart' },
  'live-cart-analytics': { canonicalId: 'commerce.insights.suite', defaultTab: 'cart' },
  'live-cart-ranker': { canonicalId: 'commerce.insights.suite', defaultTab: 'cart' },
  'ai.analytics.report': { canonicalId: 'commerce.insights.suite', defaultTab: 'reports' },
  'ai-analytics-report': { canonicalId: 'commerce.insights.suite', defaultTab: 'reports' },
  'trending.discover': { canonicalId: 'commerce.insights.suite', defaultTab: 'discover' },
  'trending-discover': { canonicalId: 'commerce.insights.suite', defaultTab: 'discover' },
  'merchant.16688': { canonicalId: 'commerce.insights.suite', defaultTab: 'merchant' },
  'merchant-16688': { canonicalId: 'commerce.insights.suite', defaultTab: 'merchant' },
  'creator.insights': { canonicalId: 'commerce.insights.suite', defaultTab: 'creator' },
  'creator-insights': { canonicalId: 'commerce.insights.suite', defaultTab: 'creator' },

  // 3. 抖音私域互动获客 (2 合 1)
  'douyin.engagement.suite': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'douyin-engagement-suite': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'live.audience.messenger': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'live-audience-messenger': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'comment.ai.bot': { canonicalId: 'douyin.engagement.suite', defaultTab: 'comment' },
  'comment-ai-bot': { canonicalId: 'douyin.engagement.suite', defaultTab: 'comment' },

  // 4. 线索雷达与 AI 外呼中心 (抖音)
  'growth.outbound.suite': { canonicalId: 'growth.outbound.suite', defaultTab: 'radar' },
  'growth-outbound-suite': { canonicalId: 'growth.outbound.suite', defaultTab: 'radar' },
  'lead.growth.radar': { canonicalId: 'growth.outbound.suite', defaultTab: 'radar' },
  'lead-growth-radar': { canonicalId: 'growth.outbound.suite', defaultTab: 'radar' },
  'ai.outbound.bot': { canonicalId: 'growth.outbound.suite', defaultTab: 'outbound' },
  'ai-outbound-bot': { canonicalId: 'growth.outbound.suite', defaultTab: 'outbound' },

  // 5. 全平台 AI 反代网关中心 (Global)
  'ai.proxy.hub': { canonicalId: 'ai.proxy.hub', defaultTab: 'unified' },
  'ai-proxy-hub': { canonicalId: 'ai.proxy.hub', defaultTab: 'unified' },
  'claude.free.proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'claude' },
  'claude-free-proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'claude' },
  'mistral.pool.proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'mistral' },
  'mistral-pool-proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'mistral' },
  'deepseek.web.proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'deepseek' },
  'deepseek-web-proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'deepseek' },
  'muse.pool.proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'muse' },
  'muse-pool-proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'muse' },
  'muse2api': { canonicalId: 'ai.proxy.hub', defaultTab: 'muse' },

  // 6. 小红书笔记与私域运营套件
  'xhs.ops.suite': { canonicalId: 'xhs.ops.suite', defaultTab: 'default' },
  'xhs-ops-suite': { canonicalId: 'xhs.ops.suite', defaultTab: 'default' },

  // 7. B站视频与直播运维套件
  'bilibili.ops.suite': { canonicalId: 'bilibili.ops.suite', defaultTab: 'default' },
  'bilibili-ops-suite': { canonicalId: 'bilibili.ops.suite', defaultTab: 'default' },

  // 8. 全平台 AI 自动剪辑工坊 (Global)
  'video.auto.editor': { canonicalId: 'video.auto.editor', defaultTab: 'studio' },
  'video-auto-editor': { canonicalId: 'video.auto.editor', defaultTab: 'studio' },
  'auto.edit.studio': { canonicalId: 'video.auto.editor', defaultTab: 'studio' },

  // 9. 全平台商品图片批处理工坊 (Global)
  'media.image.toolkit': { canonicalId: 'media.image.toolkit', defaultTab: 'studio' },
  'media-image-toolkit': { canonicalId: 'media.image.toolkit', defaultTab: 'studio' },

  // 10. 抖音抖店与千川投流套件 (Douyin)
  'douyin.ecommerce.suite': { canonicalId: 'douyin.ecommerce.suite', defaultTab: 'doudian' },
  'douyin-ecommerce-suite': { canonicalId: 'douyin.ecommerce.suite', defaultTab: 'doudian' },
}

export function resolvePluginRoute(id: string): LegacyRouteResolution {
  const key = id.trim().toLowerCase()
  return Object.hasOwn(LEGACY_ALIAS_MAP, key) ? LEGACY_ALIAS_MAP[key] : { canonicalId: id, defaultTab: '' }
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

// 侧栏和直达路由共用一份校验结果。清单和内置工作台都必须支持当前平台。
export function pluginRoutes<T extends { plugin_id: string; platform?: string; platforms?: string[] }>(
  installed: T[], platform: string,
): Array<{ canonicalId: string; plugin?: T }> {
  const seen = new Set<string>()
  const routes: Array<{ canonicalId: string; plugin?: T }> = []
  for (const plugin of installed) {
    if (!plugin?.plugin_id) continue
    const { canonicalId } = resolvePluginRoute(plugin.plugin_id)
    seen.add(canonicalId)
    const meta = PLUGIN_NAV_META[canonicalId]
    if (meta && !pluginMatchesPlatform({ platform: meta.defaultPlatform }, platform)) continue
    if (pluginMatchesPlatform(plugin, platform)) routes.push({ canonicalId, plugin })
  }
  // 仅给确实未安装且兼容的内置插件提供安装入口，不能通过安装入口绕过平台过滤。
  for (const { canonicalId, defaultPlatform } of Object.values(PLUGIN_NAV_META)) {
    if (!seen.has(canonicalId) && pluginMatchesPlatform({ platform: defaultPlatform }, platform)) {
      routes.push({ canonicalId })
    }
  }
  return routes
}

export function panelKeys(panels?: string[]): string[] {
  if (!Array.isArray(panels)) return []
  return [...new Set(panels.filter((key) => typeof key === 'string' && key.trim()))]
}

// 仅纯只读看板及未声明常驻的扩展插件按作用域淘汰；
// 所有表单、发布、直播、互动、AI 反代与内置运营套件页面保持常驻，
// 防止切换托管账号或作用域时清空用户输入或中断生成任务 (Rule 6)。
const scopedPages = new Set(['/dashboard'])
const persistentPluginPages = new Set([
  '/plugins/ai.proxy.hub',
  '/plugins/video.auto.editor',
  '/plugins/growth.outbound.suite',
  '/plugins/douyin.engagement.suite',
  '/plugins/xhs.ops.suite',
  '/plugins/live.ops.suite',
])
export function isAccountScopedPage(path: string): boolean {
  if (scopedPages.has(path)) return true
  return path.startsWith('/plugins/') && !persistentPluginPages.has(path)
}

export function formatPluginSidebarLabel(p: {
  plugin_id: string
  name?: string
  enabled?: boolean
  blocked_by_admin?: boolean
}): string {
  const pid = String(p.plugin_id || '').toLowerCase()
  const canonicalId = LEGACY_ALIAS_MAP[pid]?.canonicalId || pid
  const meta = PLUGIN_NAV_META[pid] || PLUGIN_NAV_META[canonicalId]
  const resolvedName = p.name
    ? pluginDisplayName({ ...p, plugin_id: canonicalId })
    : meta ? t(meta.fallbackLabelKey) : pluginDisplayName(p)
  let label = meta ? `${meta.icon} ${resolvedName}` : `🔌 ${resolvedName}`
  if (p.blocked_by_admin) {
    label += t('chrome.plugin.blockedSuffix')
  } else if (!p.enabled) {
    label += t('chrome.plugin.disabledSuffix')
  }
  return label
}
