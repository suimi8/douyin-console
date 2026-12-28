import { getLang, setLang } from '../i18n'
import { PLUGIN_UI_DICT } from '../i18n/pluginUi'
import {
  canonicalPluginUiId,
  knownPlatformName,
  localizePluginPanel,
  pluginDisplayDescription,
  pluginDisplayName,
  pluginPanelTitle,
  pluginStatusText,
  pluginUiText,
} from '../lib/pluginI18n'

/** Plugin UI metadata is translated without rewriting identifiers or values. */
export function checkPluginI18nCases(): number {
  let passed = 0
  const check = (condition: boolean, message: string) => {
    if (!condition) throw new Error(message)
    passed += 1
  }
  const placeholders = (value: string) => [...value.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort().join(',')
  const originalLang = getLang()
  try {
    const zhKeys = Object.keys(PLUGIN_UI_DICT.zh).sort()
    const enKeys = Object.keys(PLUGIN_UI_DICT.en).sort()
    check(JSON.stringify(zhKeys) === JSON.stringify(enKeys), 'Plugin dictionary keys must match')
    for (const key of zhKeys) {
      const zh = PLUGIN_UI_DICT.zh[key]
      const en = PLUGIN_UI_DICT.en[key]
      check(zh.length > 0 || en.length === 0, `${key}: unexpected empty Chinese translation`)
      check(!/[㐀-鿿]/.test(en), `${key}: Chinese leaked into English`)
      check(placeholders(zh) === placeholders(en), `${key}: placeholder mismatch`)
    }

    check(canonicalPluginUiId('commerce-insights-suite') === 'commerce.insights.suite', 'Market ID alias')
    check(canonicalPluginUiId('Third.Party.Plugin') === 'third.party.plugin', 'Unknown ID normalization')

    setLang('zh')
    check(pluginDisplayName({ plugin_id: 'commerce.insights.suite' }) === PLUGIN_UI_DICT.zh['pluginUi.commerceInsights.name'], 'Known plugin fallback name')
    check(pluginDisplayName({ plugin_id: 'commerce.insights.suite', name: '商业洞察' }) === PLUGIN_UI_DICT.zh['pluginUi.commerceInsights.nameAlias.runtime'], 'Known runtime commerce alias')
    check(pluginDisplayName({ plugin_id: 'live.ops.suite', name: '直播全能运维' }) === PLUGIN_UI_DICT.zh['pluginUi.liveOps.nameAlias.runtime'], 'Known runtime live-ops alias')
    check(pluginDisplayDescription({ plugin_id: 'commerce.insights.suite' }) === PLUGIN_UI_DICT.zh['pluginUi.commerceInsights.description'], 'Known plugin fallback description')
    check(pluginUiText('commerce.insights.suite', PLUGIN_UI_DICT.zh['pluginUi.commerceInsights.tag.cartRank']) === PLUGIN_UI_DICT.zh['pluginUi.commerceInsights.tag.cartRank'], 'Known plugin label')
    check(pluginUiText('third.party.plugin', '自定义第三方文案') === '自定义第三方文案', 'Unknown plugin copy must remain unchanged')
    check(pluginPanelTitle('commerce.insights.suite', 'merchant_16688') === PLUGIN_UI_DICT.zh['pluginUi.commerceInsights.panel.title'], 'Known panel title')
    check(pluginPanelTitle('commerce.insights.suite', 'custom-panel', 'Custom panel title') === 'Custom panel title', 'Unknown panel title')
    check(pluginStatusText('enabled') === '已启用', 'Chinese status')
    check(pluginStatusText('custom_status') === 'custom_status', 'Unknown status preserved')
    check(knownPlatformName('douyin') === '抖音', 'Chinese platform label')

    const panel = {
      type: 'form',
      title: PLUGIN_UI_DICT.zh['pluginUi.commerceInsights.form.title'],
      data: {
        fields: [{
          key: 'gateway_url',
          label: PLUGIN_UI_DICT.zh['pluginUi.commerceInsights.form.gateway'],
          default: 'https://example.invalid/api',
          options: [{ value: 'manual', label: PLUGIN_UI_DICT.zh['pluginUi.commerceInsights.tag.cartRank'] }],
        }],
        custom_text: '自定义值保持原样',
      },
    }
    const original = JSON.stringify(panel)
    const localized = localizePluginPanel('commerce.insights.suite', panel)
    check(localized !== panel, 'Known panel gets a presentation copy')
    check(JSON.stringify(panel) === original, 'Source panel must not be mutated')
    setLang('en')
    check(pluginDisplayName({ plugin_id: 'commerce.insights.suite' }) === PLUGIN_UI_DICT.en['pluginUi.commerceInsights.name'], 'Plugin name follows language change')
    check(pluginDisplayName({ plugin_id: 'commerce.insights.suite', name: '商业洞察' }) === PLUGIN_UI_DICT.en['pluginUi.commerceInsights.name'], 'Runtime commerce alias follows language change')
    check(pluginDisplayName({ plugin_id: 'live.ops.suite', name: '直播全能运维' }) === PLUGIN_UI_DICT.en['pluginUi.liveOps.name'], 'Runtime live-ops alias follows language change')
    check(pluginPanelTitle('commerce.insights.suite', 'merchant_16688') === PLUGIN_UI_DICT.en['pluginUi.commerceInsights.panel.title'], 'Panel title follows language change')
    check(pluginStatusText('enabled') === 'Enabled', 'Status follows language change')
    check(knownPlatformName('douyin') === 'Douyin', 'Platform label follows language change')
    const englishPanel = localizePluginPanel('commerce.insights.suite', panel)
    const field = (englishPanel.data as typeof panel.data).fields[0]
    check(englishPanel.title === PLUGIN_UI_DICT.en['pluginUi.commerceInsights.form.title'], 'Form title localized')
    check(field.label === PLUGIN_UI_DICT.en['pluginUi.commerceInsights.form.gateway'], 'Form label localized')
    check(field.key === 'gateway_url' && field.default === 'https://example.invalid/api', 'Form value and field key preserved')
    check((field.options[0] as { value: string }).value === 'manual', 'Option value preserved for persistence')
    check(field.options[0].label === 'Live product rankings', 'Option display label localized')
    check((englishPanel.data as typeof panel.data).custom_text === '自定义值保持原样', 'Unknown form data preserved')

    const custom = { type: 'form', data: { label: 'Third-party label' } }
    check(localizePluginPanel('third.party.plugin', custom) === custom, 'Unknown plugin panel remains untouched')
  } finally {
    setLang(originalLang)
  }
  return passed
}
