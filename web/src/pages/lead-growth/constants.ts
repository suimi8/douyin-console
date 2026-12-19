import type { Tone } from '../../components/ui'
import { getLang, t, type Lang } from '../../i18n'
import type { LeadPreset, RiskConfig, StatusFilter } from './types'

export const DEFAULT_RISK_CONFIG: RiskConfig = {
  min_interval_s: 25,
  max_interval_s: 75,
  hourly_limit: 12,
  daily_limit: 50,
  max_per_video: 3,
  dry_run: true,
}

// 抖音中文搜索业务词库（Unicode 转义保持发往抖音检索的原始中文语义）
export const RIDE_HAILING_KEYWORDS: string[] = [
  '\u8dd1\u6ef4\u6ef4', '\u7f51\u7ea6\u8f66\u53f8\u673a', '\u79df\u8f66\u8dd1\u7f51\u7ea6\u8f66', '\u5e26\u8f66\u52a0\u76df', '\u5408\u89c4\u8f66',
  '\u7f51\u7ea6\u8f66\u8d44\u683c\u8bc1', '\u6d41\u6c34\u591a\u5c11', '\u4e00\u5929\u8dd1\u591a\u5c11\u94b1', '\u6708\u5165\u8fc7\u4e07', '\u6362\u7535\u8f66\u578b',
  '\u7eaf\u7535\u7f51\u7ea6\u8f66', '\u6bd4\u4e9a\u8fea\u79e6', 'AION S', '\u57c3\u5b89', '\u8363\u5a01Ei5', '\u51e0\u4f55A',
  '\u7f51\u7ea6\u8f66\u62bc\u91d1', '\u9000\u62bc\u91d1', '\u4fdd\u5e95\u6d41\u6c34', '\u62bd\u6210\u592a\u9ad8', '\u60f3\u8f6c\u884c\u8dd1\u8f66',
  '\u53cc\u8bc1\u7f51\u7ea6\u8f66', '\u65e0\u8f66\u79df\u8f66', '\u4ee5\u79df\u4ee3\u8d2d', '\u65b0\u80fd\u6e90\u79df\u8f66', '\u7f51\u7ea6\u8f66\u600e\u4e48\u6ce8\u518c',
  '\u517c\u804c\u8dd1\u7f51\u7ea6\u8f66', '\u5168\u804c\u8dd1\u7f51\u7ea6\u8f66', '\u7279\u60e0\u5355', '\u4e00\u53e3\u4ef7', '\u6ef4\u6ef4\u9752\u83dc\u62fc\u8f66',
  '\u9ad8\u5fb7\u6253\u8f66', 'T3\u51fa\u884c', '\u66f9\u64cd\u51fa\u884c', '\u4eab\u9053\u51fa\u884c', '\u82b1\u5c0f\u732a',
  '\u53f8\u673a\u62db\u52df', '\u54ea\u6b3e\u8f66\u7701\u7535', '\u5145\u6362\u7535\u65b9\u4fbf\u5417', '\u7f51\u7ea6\u8f66\u5957\u8def',
]

export const RIDE_HAILING_EXCLUDE_KEYWORDS: string[] = [
  '\u9a97\u5b50', '\u9ed1\u4e2d\u4ecb', '\u4e3e\u62a5', '\u6295\u8bc9\u7535\u8bdd', '\u4e58\u5ba2\u7aef',
]

export const RIDE_HAILING_EXCLUDE_DEFAULT_TEXT = RIDE_HAILING_EXCLUDE_KEYWORDS.slice(0, 4).join(', ')

export function getRideHailingFallbackPreset(): LeadPreset {
  return {
    id: 'ride_hailing_driver_recruit',
    key: 'ride_hailing',
    name: t('leadG.preset.rideName'),
    description: t('leadG.preset.rideDesc'),
    keywords: RIDE_HAILING_KEYWORDS,
    exclude_keywords: RIDE_HAILING_EXCLUDE_KEYWORDS,
    persona: t('leadG.preset.ridePersona'),
    im_persona: t('leadG.preset.rideImPersona'),
    profile_hook: {
      city: t('leadG.preset.rideCity'),
      highlights: t('leadG.preset.rideHighlights'),
      contact_guide: t('leadG.preset.rideContactGuide'),
      bio: t('leadG.preset.rideBio'),
      pinned_comment: t('leadG.preset.ridePinned'),
      im_welcome: t('leadG.preset.rideImWelcome'),
    },
    risk_config: { ...DEFAULT_RISK_CONFIG },
  }
}

export function getStatusMeta(status: string): { label: string; tone: Tone } {
  const map: Record<string, { label: string; tone: Tone }> = {
    new: { label: t('leadG.status.new'), tone: 'info' },
    captured: { label: t('leadG.status.new'), tone: 'info' },
    drafted: { label: t('leadG.status.drafted'), tone: 'warn' },
    draft: { label: t('leadG.status.drafted'), tone: 'warn' },
    replied: { label: t('leadG.status.replied'), tone: 'ok' },
    dm_inbound: { label: t('leadG.status.dmInbound'), tone: 'ok' },
    converted: { label: t('leadG.status.converted'), tone: 'ok' },
    failed: { label: t('leadG.status.failed'), tone: 'bad' },
    skipped: { label: t('leadG.status.skipped'), tone: 'neutral' },
    ignored: { label: t('leadG.status.ignored'), tone: 'neutral' },
  }
  return map[status] ?? { label: status || t('leadG.common.unknown'), tone: 'neutral' }
}

export function getFilterTabs(): { key: StatusFilter; label: string }[] {
  return [
    { key: 'all', label: t('leadG.status.tabAll') },
    { key: 'new', label: t('leadG.status.tabNew') },
    { key: 'drafted', label: t('leadG.status.tabDrafted') },
    { key: 'replied', label: t('leadG.status.tabReplied') },
    { key: 'dm_inbound', label: t('leadG.status.tabDmInbound') },
    { key: 'converted', label: t('leadG.status.tabConverted') },
  ]
}

export function getSimpleFilterTabs(): { key: StatusFilter; label: string }[] {
  return [
    { key: 'all', label: t('leadG.status.tabAll') },
    { key: 'new', label: t('leadG.status.new') },
    { key: 'drafted', label: t('leadG.status.simplePending') },
    { key: 'replied', label: t('leadG.status.simpleReplied') },
    { key: 'converted', label: t('leadG.status.simpleConverted') },
  ]
}

export function getMatchModeLabel(mode: string): string {
  if (mode === 'intent') return t('leadG.mode.intent')
  if (mode === 'keyword') return t('leadG.mode.keyword')
  if (mode === 'all') return t('leadG.mode.all')
  return mode
}

export function getTopicTokens(lang: Lang = getLang()) {
  if (lang === 'en') {
    return {
      topic: '{topic}',
      nickname: '{nickname}',
      city: '{city}',
      keyword: '{keyword}',
      title: '{title}',
    }
  }
  return {
    topic: '{\u4e3b\u9898}',
    nickname: '{\u6635\u79f0}',
    city: '{\u57ce\u5e02}',
    keyword: '{\u5173\u952e\u8bcd}',
    title: '{\u89c6\u9891\u6807\u9898}',
  }
}

export function getTopicTemplateVars(lang: Lang = getLang()): { token: string; desc: string }[] {
  const tok = getTopicTokens(lang)
  return [
    { token: tok.topic, desc: t('leadG.var.topic') },
    { token: tok.nickname, desc: t('leadG.var.nickname') },
    { token: tok.city, desc: t('leadG.var.city') },
    { token: tok.keyword, desc: t('leadG.var.keyword') },
    { token: tok.title, desc: t('leadG.var.title') },
  ]
}

