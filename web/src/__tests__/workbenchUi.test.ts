import { getLang, setLang, t } from '../i18n'
import {
  WORKBENCH_UI_DICT,
  workbenchDriverLabel,
  workbenchStageLabel,
  workbenchStatusLabel,
  workbenchStrategyLabel,
} from '../i18n/workbenchUi'

/** Regression cases for bilingual proxy and auto-edit presentation helpers. */
export function checkWorkbenchUiCases(): number {
  let passed = 0
  const check = (condition: boolean, message: string) => {
    if (!condition) throw new Error(message)
    passed += 1
  }
  const placeholders = (value: string) => [...value.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort().join(',')
  const originalLang = getLang()
  try {
    const zhKeys = Object.keys(WORKBENCH_UI_DICT.zh).sort()
    const enKeys = Object.keys(WORKBENCH_UI_DICT.en).sort()
    check(JSON.stringify(zhKeys) === JSON.stringify(enKeys), 'Dictionary keys must match in both languages')
    for (const key of zhKeys) {
      const zh = WORKBENCH_UI_DICT.zh[key]
      const en = WORKBENCH_UI_DICT.en[key]
      check(Boolean(zh.trim()) && Boolean(en.trim()), `${key}: empty translation`)
      check(!/[㐀-鿿]/.test(en), `${key}: Chinese leaked into English UI`)
      check(placeholders(zh) === placeholders(en), `${key}: placeholder mismatch`)
    }

    setLang('zh')
    check(workbenchStatusLabel('completed') === '已完成', 'Chinese completion label')
    check(workbenchStatusLabel('cancelled') === '已取消', 'British canceled spelling')
    check(workbenchStatusLabel('ACTIVE') === '有效', 'Case-insensitive status lookup')
    check(workbenchStageLabel('upstream_request') === '上游请求', 'Chinese stage label')
    check(workbenchDriverLabel('browser') === '浏览器驱动', 'Chinese driver label')
    check(workbenchStrategyLabel('round_robin') === '轮询', 'Chinese strategy label')
    check(t('workbenchUi.autoEdit.sourceVolume', { value: 85 }) === '原声音量（85%）', 'Chinese interpolation')

    setLang('en')
    check(workbenchStatusLabel('completed') === 'Completed', 'Status must follow a language change')
    check(workbenchStatusLabel('已取消') === 'Canceled', 'Known backend status label follows language')
    check(workbenchStageLabel('upstream_request') === 'Upstream request', 'Stage must follow a language change')
    check(workbenchDriverLabel('browser') === 'Browser driver', 'Driver must follow a language change')
    check(workbenchStrategyLabel('round_robin') === 'Round robin', 'Strategy must follow a language change')
    check(t('workbenchUi.autoEdit.sourceVolume', { value: 85 }) === 'Original audio volume (85%)', 'English interpolation')
    check(t('workbenchUi.publish.send', { platform: 'Douyin' }).includes('to Douyin publishing'), 'Publishing labels need word separators')
    check(t('workbenchUi.protocol.openaiResponses').includes('/v1/responses'), 'Protocol path must remain unchanged')

    for (const value of ['constructor', '__proto__', 'toString', 'custom_status', 'mistral-large-4-0', '上游自定义消息']) {
      check(workbenchStatusLabel(value) === value, `Preserve unknown status: ${value}`)
      check(workbenchStageLabel(value) === value, `Preserve unknown stage/message: ${value}`)
    }
    check(workbenchStatusLabel(200) === '200', 'HTTP status codes remain intact')
    check(workbenchStatusLabel(null, 'Fallback') === 'Fallback', 'Explicit fallback for an absent status')
    check(workbenchStageLabel('') === '—', 'Empty stage fallback')
  } finally {
    setLang(originalLang)
  }
  return passed
}
