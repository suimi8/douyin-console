// 极简 i18n：默认中文，可切 English。
// 字典按模块拆分到 ./i18n/*.ts，页面之间不抢同一个文件。
import { useEffect, useState } from 'react'

import { PARSE_DICT } from './i18n/parse'
import { IM_DICT } from './i18n/im'
import { COLLECT_DICT } from './i18n/collect'
import { LIVE_DICT } from './i18n/live'
import { DATA_DICT } from './i18n/data'
import { SYSTEM_DICT } from './i18n/system'
import { COMMON_DICT } from './i18n/common'
import { AI_DICT } from './i18n/ai'
import { LIVE_RANK_DICT } from './i18n/liveRank'

export type Lang = 'zh' | 'en'
export type Dict = Record<Lang, Record<string, string>>

const KEY = 'console.lang'
const listeners = new Set<(l: Lang) => void>()

/** 缺键占位：key 原文只用于诊断，绝不作为可见文案（ADR-2）。 */
const MISSING: Record<Lang, string> = {
  zh: '（文案缺失）',
  en: '(missing translation)',
}

/** 生产环境缺键去重集合：进程内有效，刷新即重置，不落持久化。 */
const warnedKeys = new Set<string>()
const MAX_WARN_KEYS = 50

function read(): Lang {
  const v = localStorage.getItem(KEY)
  return v === 'en' ? 'en' : 'zh'
}

let current: Lang = 'zh'

function report(key: string): void {
  const tag = `[i18n] missing key: ${key} (lang=${current})`
  if (import.meta.env?.DEV === true) {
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

export function setLang(l: Lang): void {
  current = l
  localStorage.setItem(KEY, l)
  document.documentElement.setAttribute('lang', l === 'zh' ? 'zh-CN' : 'en')
  for (const fn of listeners) fn(l)
}

/** 翻译：命中判断走自有属性（避免原型链误命中），缺键返回 fallback 或占位文案而非 key 原文。 */
export function t(
  key: string,
  vars?: Record<string, string | number>,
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
    for (const [k, v] of Object.entries(vars)) {
      s = s.replace(new RegExp(`\\{${k}\\}`, 'g'), String(v))
    }
  }
  return s
}

export function useLang(): [Lang, (l: Lang) => void] {
  const [lang, setL] = useState<Lang>(current)
  useEffect(() => {
    const fn = (l: Lang) => setL(l)
    listeners.add(fn)
    return () => {
      listeners.delete(fn)
    }
  }, [])
  return [lang, setLang]
}

export function initLang(): void {
  current = read()
  document.documentElement.setAttribute('lang', current === 'zh' ? 'zh-CN' : 'en')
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