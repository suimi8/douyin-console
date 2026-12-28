// 极简 i18n：默认中文，可切 English。
// 字典按模块拆分到 ./i18n/*.ts，页面之间不抢同一个文件。
import { useSyncExternalStore } from 'react'

import { PARSE_DICT } from './i18n/parse'
import { IM_DICT } from './i18n/im'
import { COLLECT_DICT } from './i18n/collect'
import { LIVE_DICT } from './i18n/live'
import { DATA_DICT } from './i18n/data'
import { SYSTEM_DICT } from './i18n/system'
import { COMMON_DICT } from './i18n/common'
import { AI_DICT } from './i18n/ai'
import { LIVE_RANK_DICT } from './i18n/liveRank'
import { CREATOR_AI_DICT } from './i18n/creatorAi'
import { SHELL_DICT } from './i18n/shell'
import { CHROME_DICT } from './i18n/chrome'
import { MAITIAN_DICT } from './i18n/maitian'
import { API_ERRORS_DICT } from './i18n/apiErrors'
import { ACCOUNT_OPS_DICT } from './i18n/accountOps'
import { PUBLISH_HUB_DICT } from './i18n/publishHub'
import { LIVE_STUDIO_DICT } from './i18n/liveStudio'
import { OPS_EXTRA_DICT } from './i18n/opsExtra'
import { AI_PROXY_DICT } from './i18n/aiProxy'
import { LEAD_GROWTH_DICT } from './i18n/leadGrowth'
import { OUTBOUND_DICT } from './i18n/outbound'
import { PLUGIN_UI_DICT } from './i18n/pluginUi'
import { PAGE_UI_DICT } from './i18n/pageUi'
import { WORKBENCH_UI_DICT } from './i18n/workbenchUi'
import { GROWTH_UI_DICT } from './i18n/growthUi'
import { IMAGE_TOOLKIT_DICT } from './i18n/imageToolkit'
import { SELF_TEST_DICT } from './i18n/selfTest'
import { ECOMMERCE_SUITE_ZH, ECOMMERCE_SUITE_EN } from './i18n/ecommerceSuite'
import { NOTIFY_OVERNIGHT_ZH, NOTIFY_OVERNIGHT_EN } from './i18n/notifyOvernight'

export type Lang = 'zh' | 'en'
export type Dict = Record<Lang, Record<string, string>>

const KEY = 'console.lang'
const listeners = new Set<() => void>()
const subscribeLang = (listener: () => void): (() => void) => {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** 缺键占位：key 原文只用于诊断，绝不作为可见文案（ADR-2）。 */
const MISSING: Record<Lang, string> = {
  zh: '（文案缺失）',
  en: '(missing translation)',
}

/** 生产环境缺键去重集合：进程内有效，刷新即重置，不落持久化。 */
const warnedKeys = new Set<string>()
const MAX_WARN_KEYS = 50

function read(): Lang {
  try {
    const v = localStorage.getItem(KEY)
    return v === 'en' ? 'en' : 'zh'
  } catch {
    return 'zh'
  }
}

function syncDocumentLang(l: Lang): void {
  if (typeof document === 'undefined') return
  document.documentElement.setAttribute('lang', l === 'zh' ? 'zh-CN' : 'en')
  const title = MERGED[l]?.['app.docTitle']
  if (title) document.title = title
}

let current: Lang = 'zh'

function isDevRuntime(): boolean {
  try {
    if (typeof process !== 'undefined' && process.env?.NODE_ENV === 'development') return true
    if (typeof location !== 'undefined' && (location.hostname === 'localhost' || location.hostname === '127.0.0.1')) {
      return true
    }
  } catch {
    // 忽略非浏览器环境异常
  }
  return false
}

function report(key: string): void {
  const tag = `[i18n] missing key: ${key} (lang=${current})`
  if (isDevRuntime()) {
    console.error(tag)
    return
  }
  if (warnedKeys.size >= MAX_WARN_KEYS) return
  const id = `${current}:${key}`
  if (warnedKeys.has(id)) return
  warnedKeys.add(id)
  console.warn(tag)
}

export function getLang(): Lang {
  return current
}

export function getLocaleTag(): string {
  return current === 'zh' ? 'zh-CN' : 'en-US'
}

export function hasKey(key: string): boolean {
  const dict = MERGED[current]
  return Object.prototype.hasOwnProperty.call(dict, key) && typeof dict[key] === 'string'
}

export function setLang(l: Lang): void {
  current = l
  try {
    localStorage.setItem(KEY, l)
  } catch {
    // 忽略无痕/受限存储环境异常
  }
  syncDocumentLang(l)
  for (const fn of listeners) fn()
}

/** 翻译：命中判断走自有属性（避免原型链误命中），缺键返回 fallback 或占位文案而非 key 原文。 */
export function t(
  key: string,
  vars?: Record<string, string | number | null | undefined>,
  fallback?: string,
): string {
  const dict = MERGED[current]
  let s: string
  if (
    Object.prototype.hasOwnProperty.call(dict, key) &&
    typeof dict[key] === 'string'
  ) {
    s = dict[key]
  } else if (fallback !== undefined) {
    s = fallback
  } else {
    s = MISSING[current]
    report(key)
  }
  if (vars) {
    // Replace once and literally: user values may contain "$&" or another
    // placeholder and must never be treated as replacement syntax/templates.
    s = s.replace(/\{(\w+)\}/g, (placeholder, key: string) =>
      Object.prototype.hasOwnProperty.call(vars, key) ? String(vars[key] ?? '') : placeholder,
    )
  }
  return s
}

export function useLang(): [Lang, (l: Lang) => void] {
  // React rechecks the snapshot when subscribing, including a language change
  // between render and commit. An effect-backed state mirror can miss that
  // change and leave a newly mounted/kept-alive panel in the previous language.
  const lang = useSyncExternalStore(subscribeLang, getLang, getLang)
  return [lang, setLang]
}

export function initLang(): void {
  current = read()
  syncDocumentLang(current)
}

/** 合并所有模块字典（后写的覆盖先写的）。 */
export const MERGED: Record<Lang, Record<string, string>> = (() => {
  const zh: Record<string, string> = {}
  const en: Record<string, string> = {}
  for (const d of [
    COMMON_DICT,
    PARSE_DICT,
    IM_DICT,
    COLLECT_DICT,
    LIVE_DICT,
    DATA_DICT,
    SYSTEM_DICT,
    AI_DICT,
    LIVE_RANK_DICT,
    CREATOR_AI_DICT,
    SHELL_DICT,
    CHROME_DICT,
    MAITIAN_DICT,
    API_ERRORS_DICT,
    ACCOUNT_OPS_DICT,
    PUBLISH_HUB_DICT,
    LIVE_STUDIO_DICT,
    OPS_EXTRA_DICT,
    AI_PROXY_DICT,
    LEAD_GROWTH_DICT,
    OUTBOUND_DICT,
    PLUGIN_UI_DICT,
    PAGE_UI_DICT,
    WORKBENCH_UI_DICT,
    GROWTH_UI_DICT,
    IMAGE_TOOLKIT_DICT,
    SELF_TEST_DICT,
    { zh: ECOMMERCE_SUITE_ZH, en: ECOMMERCE_SUITE_EN },
    { zh: NOTIFY_OVERNIGHT_ZH, en: NOTIFY_OVERNIGHT_EN },
  ] as Dict[]) {
    Object.assign(zh, d.zh)
    Object.assign(en, d.en)
  }
  return { zh, en }
})()

/** 供子模块构建自己的字典片段。 */
export function dict(
  zh: Record<string, string>,
  en: Record<string, string>,
): Dict {
  return { zh, en }
}