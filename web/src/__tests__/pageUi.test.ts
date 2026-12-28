import { ENUM_OPTIONS, llmStateLabel, settingOptionLabel } from '../components/settings/shared'
import { getLang, hasKey, setLang, t } from '../i18n'
import { PAGE_UI_DICT } from '../i18n/pageUi'

/** Settings labels and dictionary registration must survive locale changes. */
export function checkPageUiCases(): number {
  const previousLang = getLang()
  const originalOptions = JSON.stringify(ENUM_OPTIONS)
  let count = 0
  const check = (actual: unknown, expected: unknown, label: string) => {
    if (actual !== expected) {
      throw new Error(`pageUi test failed [${label}]: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`)
    }
    count++
  }
  const placeholders = (value: string) => [...value.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort().join(',')

  try {
    check(Object.keys(PAGE_UI_DICT.zh).sort().join(','), Object.keys(PAGE_UI_DICT.en).sort().join(','), 'key parity')
    for (const [key, zh] of Object.entries(PAGE_UI_DICT.zh)) {
      const en = PAGE_UI_DICT.en[key]
      check(zh.trim().length > 0, true, `${key}: zh nonempty`)
      check(en.trim().length > 0, true, `${key}: en nonempty`)
      check(/[一-鿿]/.test(en), false, `${key}: no Chinese in English`)
      check(placeholders(zh), placeholders(en), `${key}: placeholders`)
    }

    for (const lang of ['zh', 'en', 'zh'] as const) {
      setLang(lang)
      for (const [key, value] of Object.entries(PAGE_UI_DICT[lang])) {
        check(hasKey(key), true, `${lang}: ${key} registered`)
        check(t(key), value, `${lang}: ${key} current language`)
      }
      check(settingOptionLabel('im.mode', 'auto_whitelist'), lang === 'zh' ? '白名单自动发送' : 'Auto-send to whitelist', `${lang}: mode label`)
      check(settingOptionLabel('scheduler.queue_overflow', 'drop_oldest'), lang === 'zh' ? '丢弃最旧事件' : 'Drop oldest events', `${lang}: queue label`)
      check(settingOptionLabel('record.resolution', 'FULL_HD1'), lang === 'zh' ? '原画' : 'Original quality', `${lang}: resolution label`)
      check(settingOptionLabel('ai.schedule_task', 'live'), t('ai.task.live'), `${lang}: task label`)
      check(settingOptionLabel('ai.schedule_output_format', 'text'), t('ai.fmt.text'), `${lang}: format label`)
      check(settingOptionLabel('ai.schedule_output_format', 'html'), 'HTML', `${lang}: technical format preserved`)
      check(settingOptionLabel('websearch.provider', 'duckduckgo'), 'DuckDuckGo', `${lang}: brand preserved`)
      check(settingOptionLabel('im.mode', 'future_mode'), 'future_mode', `${lang}: unknown value preserved`)
      check(settingOptionLabel('custom.path', 'User supplied name'), 'User supplied name', `${lang}: custom value preserved`)
      check(llmStateLabel('ok'), lang === 'zh' ? '正常' : 'Healthy', `${lang}: model healthy state`)
      check(llmStateLabel(undefined, 'disabled'), lang === 'zh' ? '已停用' : 'Disabled', `${lang}: disabled fallback`)
      check(llmStateLabel('custom_state'), 'custom_state', `${lang}: custom model state preserved`)
      for (const value of ['constructor', 'toString', '__proto__']) {
        check(settingOptionLabel('im.mode', value), value, `${lang}: inherited enum ${value}`)
        check(settingOptionLabel(value, 'unknown'), 'unknown', `${lang}: inherited option path ${value}`)
        check(llmStateLabel(value), value, `${lang}: inherited model state ${value}`)
      }
    }
    check(JSON.stringify(ENUM_OPTIONS), originalOptions, 'backend option values unchanged')
    return count
  } finally {
    setLang(previousLang)
  }
}
