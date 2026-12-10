// 可扩展前端插件工作台注册表。
//
// 架构目标：
//   * 将历史旧插件 ID 兼容别名与内置自定义 React 工作台的平台归属集中管理；
//   * 未来新增任何平台的插件（如 xhs.note.matrix / bilibili.danmaku.ops）无需修改 App.tsx，
//     只声明 manifest.json 的 ui 面板即可自动通过 PanelViewer 零代码上线；
//     如需定制复杂交互页面，只需在此注册表登记 canonicalId 与元数据即可。

export interface LegacyRouteResolution {
  canonicalId: string
  defaultTab: string
}

export interface PluginNavMeta {
  canonicalId: string
  icon: string
  fallbackLabel: string
  defaultPlatform: string
}

export const PLUGIN_NAV_META: Record<string, PluginNavMeta> = {
  'live.ops.suite': {
    canonicalId: 'live.ops.suite',
    icon: '🎬',
    fallbackLabel: '直播全能运维套件',
    defaultPlatform: 'douyin',
  },
  'commerce.insights.suite': {
    canonicalId: 'commerce.insights.suite',
    icon: '📊',
    fallbackLabel: '电商带货与数据洞察',
    defaultPlatform: 'douyin',
  },
  'douyin.engagement.suite': {
    canonicalId: 'douyin.engagement.suite',
    icon: '🎯',
    fallbackLabel: '抖音私域互动获客',
    defaultPlatform: 'douyin',
  },
  'growth.outbound.suite': {
    canonicalId: 'growth.outbound.suite',
    icon: '📡',
    fallbackLabel: '线索雷达与 AI 外呼中心',
    defaultPlatform: 'global',
  },
  'ai.proxy.hub': {
    canonicalId: 'ai.proxy.hub',
    icon: '🤖',
    fallbackLabel: 'AI 反代网关中心',
    defaultPlatform: 'global',
  },
  'xhs.ops.suite': {
    canonicalId: 'xhs.ops.suite',
    icon: '📕',
    fallbackLabel: '小红书笔记与私域运营套件',
    defaultPlatform: 'xiaohongshu',
  },
  'bilibili.ops.suite': {
    canonicalId: 'bilibili.ops.suite',
    icon: '📺',
    fallbackLabel: 'B站视频与直播运维套件',
    defaultPlatform: 'bilibili',
  },
}

export const LEGACY_ALIAS_MAP: Record<string, LegacyRouteResolution> = {
  // 1. 抖音直播全能运维套件 (5 合 1)
  'live.ops.suite': { canonicalId: 'live.ops.suite', defaultTab: 'push' },
  'live-ops-suite': { canonicalId: 'live.ops.suite', defaultTab: 'push' },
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

  // 2. 抖音电商带货与数据洞察 (4 合 1)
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

  // 3. 抖音私域互动获客 (2 合 1)
  'douyin.engagement.suite': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'douyin-engagement-suite': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'live.audience.messenger': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'live-audience-messenger': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'comment.ai.bot': { canonicalId: 'douyin.engagement.suite', defaultTab: 'comment' },
  'comment-ai-bot': { canonicalId: 'douyin.engagement.suite', defaultTab: 'comment' },

  // 4. 线索雷达与 AI 外呼中心 (跨平台混合)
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
  let label = meta
    ? `${meta.icon} ${p.name || meta.fallbackLabel}`
    : `🔌 ${p.name || p.plugin_id}`
  if (p.blocked_by_admin) {
    label += ' (已禁用)'
  } else if (!p.enabled) {
    label += ' (停用)'
  }
  return label
}
