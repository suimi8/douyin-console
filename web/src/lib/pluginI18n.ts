import { getLang, t, type Lang } from '../i18n'
import { PLUGIN_UI_DICT } from '../i18n/pluginUi'

const BUILTINS: Record<string, string> = {
  'agent.reach.radar': 'agentReachRadar',
  'ai.proxy.hub': 'aiProxyHub',
  'bilibili.ops.suite': 'bilibiliOps',
  'commerce.insights.suite': 'commerceInsights',
  'douyin.engagement.suite': 'douyinEngagement',
  'growth.outbound.suite': 'growthOutbound',
  'live.ops.suite': 'liveOps',
  'multi.platform.publisher': 'multiPlatformPublisher',
  'video.auto.editor': 'videoAutoEditor',
  'xhs.ops.suite': 'xhsOps',
}

/** These are market directory aliases, not a blanket conversion of arbitrary IDs. */
const DIRECTORY_IDS: Record<string, string> = Object.fromEntries(
  Object.keys(BUILTINS).map((id) => [id.replaceAll('.', '-'), id]),
)

export function canonicalPluginUiId(id?: string | null): string {
  const key = String(id || '').trim().toLowerCase()
  return Object.hasOwn(DIRECTORY_IDS, key) ? DIRECTORY_IDS[key] : key
}

function prefixFor(id?: string): string {
  const key = canonicalPluginUiId(id)
  return Object.hasOwn(BUILTINS, key) ? `pluginUi.${BUILTINS[key]}.` : ''
}

function tr(key: string, vars?: Record<string, string | number>, lang: Lang = getLang()): string {
  // Keep the scoped metadata helpers usable with an explicit locale. All copy is
  // also exported for the application's normal MERGED dictionary registration.
  const fallback = PLUGIN_UI_DICT[lang][key] ?? ''
  if (lang === getLang()) return t(key, vars, fallback)
  return fallback.replace(/\{(\w+)\}/g, (match, name: string) => String(vars?.[name] ?? match))
}

/** Only insignificant whitespace varies between shipped manifest revisions. */
function textKey(raw: string): string { return raw.replace(/\s+/g, '') }
const indexes = new Map<string, Map<string, string>>()
function metadataIndex(prefix: string): Map<string, string> {
  let index = indexes.get(prefix)
  if (!index) {
    index = new Map()
    for (const lang of ['zh', 'en'] as const) {
      for (const [key, value] of Object.entries(PLUGIN_UI_DICT[lang])) {
        if (key.startsWith(prefix) || key.startsWith('pluginUi.common.unit.')) {
          index.set(textKey(value), key)
        }
      }
    }
    indexes.set(prefix, index)
  }
  return index
}

/**
 * Known built-in presentation metadata only, never a DOM/text replacement pass.
 * Unknown plugins, changed/custom copy, user content and third-party strings use
 * the raw fallback. Do NOT call this on log bodies, config values or identifiers.
 */
export function pluginUiText(pluginId: string | undefined, raw: unknown, lang: Lang = getLang()): string {
  const value = typeof raw === 'string' ? raw : String(raw ?? '')
  const prefix = prefixFor(pluginId)
  if (!prefix || !value) return value
  const key = metadataIndex(prefix).get(textKey(value))
  return key ? tr(key, undefined, lang) : value
}

interface PluginMetadata {
  plugin_id?: string
  manifest_plugin_id?: string
  name?: string
  description?: string
  manifest?: Record<string, unknown>
}

export function pluginMetadataId(meta: PluginMetadata): string {
  return canonicalPluginUiId(meta.manifest_plugin_id || String(meta.manifest?.plugin_id || meta.plugin_id || ''))
}

export function pluginDisplayName(meta: PluginMetadata, lang: Lang = getLang()): string {
  const id = pluginMetadataId(meta)
  const prefix = prefixFor(id)
  const raw = meta.name || String(meta.manifest?.name || '')
  return raw ? pluginUiText(id, raw, lang) : prefix ? tr(`${prefix}name`, undefined, lang) : meta.plugin_id || ''
}

export function pluginDisplayDescription(meta: PluginMetadata, lang: Lang = getLang()): string {
  const id = pluginMetadataId(meta)
  const prefix = prefixFor(id)
  const raw = meta.description || String(meta.manifest?.description || '')
  return raw ? pluginUiText(id, raw, lang) : prefix ? tr(`${prefix}description`, undefined, lang) : ''
}

const PANEL_KEYS: Record<string, string> = {
  'agent.reach.radar': 'reach_overview',
  'ai.proxy.hub': 'overview',
  'bilibili.ops.suite': 'bilibili_overview',
  'commerce.insights.suite': 'merchant_16688',
  'douyin.engagement.suite': 'overview',
  'growth.outbound.suite': 'overview',
  'live.ops.suite': 'webhook_bot_overview',
  'multi.platform.publisher': 'publisher_overview',
  'video.auto.editor': 'overview',
  'xhs.ops.suite': 'xhs_overview',
}
export function pluginPanelTitle(pluginId: string, panelKey: string, raw?: string): string {
  const id = canonicalPluginUiId(pluginId)
  if ((!raw || raw === panelKey) && Object.hasOwn(PANEL_KEYS, id) && PANEL_KEYS[id] === panelKey) {
    return tr(`${prefixFor(id)}panel.title`)
  }
  return pluginUiText(id, raw || panelKey)
}

const STATUS_KEYS: Record<string, string> = {
  enabled: 'enabled', loaded: 'loaded', done: 'done', completed: 'done',
  unloaded: 'unloaded', disabled: 'disabled', discovered: 'discovered',
  broken: 'broken', crashed: 'crashed', unknown: 'unknown',
  healthy: 'healthy', 'not healthy': 'notHealthy',
  debug: 'debug', info: 'info', warn: 'warn', warning: 'warn', error: 'error',
  running: 'running', pending: 'pending', stopped: 'stopped', cancelled: 'cancelled',
  idle: 'idle', none: 'none', low: 'low', medium: 'medium', high: 'high',
  python: 'python', subprocess: 'subprocess', container: 'container', inprocess: 'inprocess',
  local: 'local', remote: 'remote', official: 'official', imported: 'imported',
}
/** Host status enums are display copy; the corresponding protocol codes stay raw. */
export function pluginStatusText(raw: unknown): string {
  const value = String(raw ?? '')
  const key = STATUS_KEYS[value.toLowerCase()]
  return key ? tr(`pluginUi.common.status.${key}`) : value
}
export function platformStatusText(raw?: string): string {
  const value = String(raw || '')
  return ['active', 'beta', 'planned'].includes(value) ? tr(`pluginUi.common.platformStatus.${value}`) : value
}

const PLATFORM_NAMES: Record<string, string> = {
  douyin: 'douyin', xiaohongshu: 'xiaohongshu', bilibili: 'bilibili', kuaishou: 'kuaishou',
  wechat_channels: 'wechatChannels', baijiahao: 'baijiahao', weibo: 'weibo', zhihu: 'zhihu',
  xueqiu: 'xueqiu', youtube: 'youtube',
}
export function knownPlatformName(id?: string, lang: Lang = getLang()): string {
  const key = id && Object.hasOwn(PLATFORM_NAMES, id) ? PLATFORM_NAMES[id] : ''
  return key ? tr(`pluginUi.platform.${key}.name`, undefined, lang) : ''
}
export function knownPlatformDescription(id?: string, lang: Lang = getLang()): string {
  const key = id && Object.hasOwn(PLATFORM_NAMES, id) ? PLATFORM_NAMES[id] : ''
  return key ? tr(`pluginUi.platform.${key}.description`, undefined, lang) : ''
}

interface PresentationNode {
  key?: string
  panel_key?: string
  title?: string
  description?: string
  type?: string
  props?: Record<string, unknown>
  data?: unknown
  components?: PresentationNode[]
  items?: PresentationNode[]
}
function record(raw: unknown): Record<string, unknown> {
  return raw && typeof raw === 'object' && !Array.isArray(raw) ? raw as Record<string, unknown> : {}
}
function translateProps(id: string, raw: Record<string, unknown>): Record<string, unknown> {
  const out = { ...raw }
  for (const key of ['label', 'unit', 'hint', 'help', 'description', 'placeholder', 'submit_label']) {
    if (typeof out[key] === 'string') out[key] = pluginUiText(id, out[key])
  }
  for (const key of ['fields', 'columns']) {
    if (Array.isArray(out[key])) out[key] = out[key].map((item: unknown) => {
      if (typeof item === 'string') return item // a column key, not a label
      const field = translateProps(id, record(item))
      if (Array.isArray(field.options)) {
        field.options = field.options.map((option: unknown) => {
          if (option && typeof option === 'object') {
            const o = record(option)
            return { ...o, label: pluginUiText(id, o.label ?? o.value) }
          }
          // Primitive options use their raw value for persistence and a translated
          // display label. Do not translate default/values/save_key/field.key.
          return { value: option, label: pluginUiText(id, option) }
        })
      }
      return field
    })
  }
  return out
}

/** Anchored wrappers emitted by known KPI sources; captured user/error text is untouched. */
function cardRuntimeText(id: string, key: string, kind: 'value' | 'hint', raw: unknown): unknown {
  if (typeof raw !== 'string') return raw
  const exact = pluginUiText(id, raw)
  if (exact !== raw) return exact
  if (kind === 'value') {
    const commonKey = metadataIndex('pluginUi.common.value.').get(textKey(raw))
    if (commonKey) return tr(commonKey)
  }
  const templates = RUNTIME_TEMPLATES[`${id}:${key}:${kind}`] || []
  for (const templateKey of templates) {
    const match = matchKnownTemplate(templateKey, raw)
    if (match) {
      for (const name of ['tone', 'filter', 'room', 'mode', 'callMode', 'channel', 'suffix']) {
        if (match[name] === undefined) continue
        const value = match[name]
        if (name === 'callMode') match[name] = ['simulator', 'manual', 'gateway'].includes(value) ? tr(`pluginUi.runtime.mode.${value}`) : value
        else if (name === 'channel') match[name] = ['WECHAT', 'FEISHU', 'TELEGRAM'].includes(value) ? tr(`pluginUi.liveOps.form.${value.toLowerCase()}`) : value
        else {
          const shared = metadataIndex('pluginUi.runtime.').get(textKey(value)) || metadataIndex('pluginUi.common.value.').get(textKey(value))
          match[name] = shared ? tr(shared) : pluginUiText(id, value)
        }
      }
      return tr(templateKey, match)
    }
  }
  return raw
}

// Templates are dictionary-owned, exact host/plugin-authored wrappers. Only
// numeric counts or explicitly named raw slots are interpolated; never log text.
const RUNTIME_TEMPLATES: Record<string, string[]> = {
  'ai.proxy.hub:kpi_claude:value': ['pluginUi.runtime.runningPort'],
  'ai.proxy.hub:kpi_mistral:value': ['pluginUi.runtime.runningPort'],
  'ai.proxy.hub:kpi_muse:value': ['pluginUi.runtime.runningPortDriver', 'pluginUi.runtime.notStartedDriver'],
  'video.auto.editor:kpi_jobs:value': ['pluginUi.runtime.runningJobs'],
  'live.ops.suite:kpi_bot_status:value': ['pluginUi.runtime.botReady'],
  'growth.outbound.suite:kpi_mode:value': ['pluginUi.runtime.outboundMode'],
  'xhs.ops.suite:kpi_accounts:hint': ['pluginUi.xhsOps.hint.boundAccounts'],
  'bilibili.ops.suite:kpi_accounts:hint': ['pluginUi.bilibiliOps.hint.boundAccounts'],
  'xhs.ops.suite:kpi_captured_notes:hint': ['pluginUi.runtime.hint.noteCache'],
  'bilibili.ops.suite:kpi_tracked_videos:hint': ['pluginUi.runtime.hint.videoCache'],
  'agent.reach.radar:kpi_cached_items:hint': ['pluginUi.runtime.hint.cacheLimit'],
  'multi.platform.publisher:kpi_plans:hint': ['pluginUi.runtime.hint.planLimit'],
  'multi.platform.publisher:kpi_platforms:hint': ['pluginUi.runtime.hint.platforms'],
  'growth.outbound.suite:kpi_captured:hint': ['pluginUi.runtime.hint.conversion'],
  'video.auto.editor:kpi_projects:hint': ['pluginUi.runtime.hint.rendered'],
  'video.auto.editor:kpi_jobs:hint': ['pluginUi.runtime.hint.jobs'],
  'xhs.ops.suite:kpi_generated_drafts:hint': ['pluginUi.runtime.hint.tone'],
  'bilibili.ops.suite:kpi_danmaku_hits:hint': ['pluginUi.runtime.hint.filter'],
  'live.ops.suite:kpi_bot_status:hint': ['pluginUi.runtime.hint.channelMissing', 'pluginUi.runtime.hint.channel'],
  'douyin.engagement.suite:kpi_audience_cached:hint': ['pluginUi.runtime.hint.lastRoom'],
  'agent.reach.radar:kpi_queries:hint': ['pluginUi.runtime.hint.lastError'],
  'video.auto.editor:kpi_encoder:hint': ['pluginUi.runtime.hint.encoders'],
  'growth.outbound.suite:kpi_mode:hint': ['pluginUi.runtime.hint.outbound'],
  'commerce.insights.suite:kpi_status:hint': ['pluginUi.runtime.hint.gatewayCurrent', 'pluginUi.runtime.hint.gatewayHealthy', 'pluginUi.runtime.hint.gateway'],
}
function matchKnownTemplate(key: string, raw: string): Record<string, string> | null {
  const source = PLUGIN_UI_DICT.zh[key]
  if (!source) return null
  const names: string[] = []
  const escape = (part: string) => part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const pattern = source.split(/(\{\w+\})/g).map((part) => {
    const name = part.match(/^\{(\w+)\}$/)?.[1]
    if (!name) return escape(part)
    names.push(name)
    return ['n', 'enabled', 'comments', 'summaries', 'native', 'external', 'inbound', 'converted', 'days', 'port'].includes(name) ? '(\\d+)' : '([^\\n]*)'
  }).join('')
  const matched = raw.match(new RegExp(`^${pattern}$`))
  return matched ? Object.fromEntries(names.map((name, i) => [name, matched[i + 1]])) : null
}

/** Copy only presentation fields; original response/config data is never mutated. */
export function localizePluginPanel<T extends PresentationNode>(pluginId: string, panel: T): T {
  const id = canonicalPluginUiId(pluginId)
  if (!prefixFor(id)) return panel
  const visit = (node: PresentationNode): PresentationNode => {
    const out = { ...node }
    if (node.title) out.title = pluginUiText(id, node.title)
    if (node.description) out.description = pluginUiText(id, node.description)
    if (node.props) out.props = translateProps(id, node.props)
    if (node.components) out.components = node.components.map(visit)
    if (node.items) out.items = node.items.map(visit)
    const data = record(node.data)
    if (node.type === 'form') out.data = translateProps(id, data)
    if (node.type === 'card') {
      const shaped = translateProps(id, data)
      shaped.value = cardRuntimeText(id, node.key || '', 'value', data.value)
      if (data.hint) shaped.hint = cardRuntimeText(id, node.key || '', 'hint', data.hint)
      out.data = shaped
    }
    if (node.type === 'markdown' && typeof data.markdown === 'string') {
      // Only exact shipped guide bodies are metadata. Arbitrary Markdown is raw.
      out.data = { ...data, markdown: pluginUiText(id, data.markdown) }
    }
    if (node.type === 'table') {
      out.data = translateProps(id, data)
      if (id === 'multi.platform.publisher' && node.key === 'platforms_table' && Array.isArray(data.rows)) {
        out.data = { ...record(out.data), rows: data.rows.map((row: unknown) => {
          const r = record(row)
          const name = knownPlatformName(String(r.platform || ''))
          const media: Record<string, string> = { video: 'video', image: 'image', article: 'article' }
          return { ...r, name: name || r.name, executor_mode: pluginUiText(id, r.executor_mode), media_types: typeof r.media_types === 'string' ? r.media_types.split(' / ').map((v) => Object.hasOwn(media, v) ? tr(`pluginUi.runtime.media.${v}`) : v).join(' / ') : r.media_types }
        }) }
      }
      if (id === 'multi.platform.publisher' && node.key === 'plans_table' && Array.isArray(data.rows)) {
        out.data = { ...record(out.data), rows: data.rows.map((row: unknown) => {
          const r = record(row)
          return { ...r, mode: r.mode === 'dry_run' || r.mode === 'ready' ? tr(`pluginUi.runtime.planMode.${r.mode}`) : r.mode }
        }) }
      }
    }
    return out
  }
  return visit(panel) as T
}
