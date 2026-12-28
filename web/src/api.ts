// 统一的 API 客户端。
// 约定: 后端错误体可能是 detail 字符串, 也可能是 {detail: {error, errors[]}},
// 这里统一抽成人可读的 message + errors[], 页面不要自己再解析一遍。

import { useCallback, useEffect, useRef, useState } from 'react'
import { usePageActive } from './app/PageActivityContext'
import { clearBackgroundTasks } from './lib/backgroundTaskStore'
import { isStale } from './lib/querySeq'
import {
  DEFAULT_RESUME_DEBOUNCE_MS,
  shouldPollQuery,
  shouldTriggerResumeFetch,
} from './lib/queryPollGuard'
import {
  getServerPublicKey,
  clearServerPublicKeyCache,
  createEncryptedSession,
  encryptPayload,
  decryptResponse,
} from './lib/crypto'
import { getDeviceFingerprint } from './lib/fingerprint'
import { getLang, getLocaleTag, t } from './i18n'

const HAS_CJK_RE = /[\u4e00-\u9fff]/

const ERROR_CODE_I18N_KEY: Record<string, string> = {
  PAT_SCOPE_DENIED: 'apiErr.code.PAT_SCOPE_DENIED',
  PAT_ENDPOINT_FORBIDDEN: 'apiErr.code.PAT_ENDPOINT_FORBIDDEN',
  ADMIN_REQUIRED: 'apiErr.code.ADMIN_REQUIRED',
  AUTH_REQUIRED: 'apiErr.code.AUTH_REQUIRED',
  ACCOUNT_FORBIDDEN: 'apiErr.code.ACCOUNT_FORBIDDEN',
  ACCOUNT_SCOPE_UNAVAILABLE: 'apiErr.code.ACCOUNT_SCOPE_UNAVAILABLE',
  ZERO_TRUST_UNCLASSIFIED: 'apiErr.code.ZERO_TRUST_UNCLASSIFIED',
  FEATURE_LOCKED: 'apiErr.code.FEATURE_LOCKED',
  FEATURE_LOCKED_BATCH_SCRAPE: 'apiErr.code.FEATURE_LOCKED_BATCH_SCRAPE',
  FEATURE_LOCKED_EXPORT_CSV: 'apiErr.code.FEATURE_LOCKED_EXPORT_CSV',
  FEATURE_LOCKED_LIVE_RECORD: 'apiErr.code.FEATURE_LOCKED_LIVE_RECORD',
  FEATURE_LOCKED_LIVE_MONITOR: 'apiErr.code.FEATURE_LOCKED_LIVE_MONITOR',
  FEATURE_LOCKED_IM_BOT: 'apiErr.code.FEATURE_LOCKED_IM_BOT',
  QUOTA_EXCEEDED: 'apiErr.code.QUOTA_EXCEEDED',
  TOKEN_EXPIRED: 'apiErr.code.TOKEN_EXPIRED',
  UNAUTHORIZED: 'apiErr.code.UNAUTHORIZED',
  FORBIDDEN: 'apiErr.code.FORBIDDEN',
  RATE_LIMITED: 'apiErr.code.RATE_LIMITED',
  RATE_LIMIT: 'apiErr.code.RATE_LIMITED',
  ACCOUNT_OFFLINE: 'apiErr.code.ACCOUNT_OFFLINE',
  CRYPTO_KEY_MISMATCH: 'apiErr.code.CRYPTO_KEY_MISMATCH',
  NOT_FOUND: 'apiErr.code.NOT_FOUND',
}

const ERROR_MSG_PATTERNS: ReadonlyArray<[RegExp, string]> = [
  [/不支持使用\s*PAT|PAT.*仅限管理员/i, 'apiErr.code.PAT_ENDPOINT_FORBIDDEN'],
  [/仅对系统管理员开放|仅限管理员|需要管理员权限/, 'apiErr.code.ADMIN_REQUIRED'],
  [/批量采集.*VIP|VIP.*批量采集/, 'apiErr.code.FEATURE_LOCKED_BATCH_SCRAPE'],
  [/导出.*VIP|VIP.*导出/, 'apiErr.code.FEATURE_LOCKED_EXPORT_CSV'],
  [/录像.*VIP|VIP.*录像/, 'apiErr.code.FEATURE_LOCKED_LIVE_RECORD'],
  [/直播监控.*VIP|实时弹幕.*VIP/, 'apiErr.code.FEATURE_LOCKED_LIVE_MONITOR'],
  [/私信机器人.*VIP|自动互动.*VIP/, 'apiErr.code.FEATURE_LOCKED_IM_BOT'],
  [/暂未对您当前的会员等级开放|请升级会员|会员专属特权/, 'apiErr.code.FEATURE_LOCKED'],
  [/额度已用尽|配额已用尽|超出.*上限|额度不足|次数已用完/, 'apiErr.code.QUOTA_EXCEEDED'],
  [/登录会话已失效|登录已过期|会话已过期|令牌已过期|token\s*已过期/i, 'apiErr.code.TOKEN_EXPIRED'],
  [/未登录|请先登录|需要登录/, 'apiErr.code.AUTH_REQUIRED'],
  [/用户名或密码错误|密码错误|账号或密码/, 'apiErr.msg.invalidCredentials'],
  [/账号已被禁用|账号已冻结|用户已被禁用/, 'apiErr.msg.accountDisabled'],
  [/账号已离线|登录态已失效|登录态失效|Cookie\s*已失效|cookie\s*无效/i, 'apiErr.msg.cookieExpired'],
  [/网页登录\s*(态)?\s*已失效|网页登录已失效/i, 'apiErr.msg.cookieExpired'],
  [/无权操作其他租户/, 'apiErr.code.ACCOUNT_FORBIDDEN'],
  [/无权访问|权限不足|没有权限/, 'apiErr.code.FORBIDDEN'],
  [/访问太频繁|请求过于频繁|操作过于频繁|触发限流|超出.*rate_limit/i, 'apiErr.code.RATE_LIMITED'],
  [/非对称加密握手失败|响应解密失败|解密失败/, 'apiErr.code.CRYPTO_KEY_MISMATCH'],
  [/验证码|滑块校验|人机验证/, 'apiErr.msg.captchaRequired'],
  [/风控|反爬|拦截/, 'apiErr.msg.riskControl'],
  [/用户不存在/, 'apiErr.msg.userNotFound'],
  [/用户名已存在|用户已存在/, 'apiErr.msg.userExists'],
  [/托管账号不存在|账号不存在|请先选择账号|未选择账号/, 'apiErr.msg.accountNotFound'],
  [/未绑定.*账号.*反代|0\s*账号.*反代|无可用账号/, 'apiErr.msg.noAiAccount'],
  [/未开播|直播已结束|直播间不存在/, 'apiErr.msg.roomOffline'],
  [/文件过大|超出大小限制|超过最大/, 'apiErr.msg.fileTooLarge'],
  [/不支持的文件|文件格式不支持|不支持该格式/, 'apiErr.msg.unsupportedFile'],
  [/参数错误|参数无效|缺少必填|格式不正确/, 'apiErr.msg.invalidParam'],
  [/已存在|重复提交|请勿重复/, 'apiErr.msg.duplicateResource'],
  [/不存在|未找到|找不到/, 'apiErr.code.NOT_FOUND'],
  [/响应超时|请求超时|连接超时/, 'apiErr.timeout'],
  [/网络异常|连接失败|无法连接/, 'apiErr.network'],
  [/服务暂不可用|服务不可用/, 'apiErr.msg.serviceUnavailable'],
  [/内部错误|服务器错误/, 'apiErr.msg.serverError'],
]

export type ErrorKind =
  | 'network'
  | 'not_found'
  | 'validation'
  | 'confirm_required'
  | 'dependency_missing'
  | 'unauthorized'
  | 'blocked'
  | 'server'

const PAT_SCOPE_EXTRACT_RE = /(?:权限域|scope)\s*[:：]\s*([A-Za-z0-9_.:-]+)/i
const LABELED_ERR_RE = /^(error|detail|message|reason|hint):\s*(.+)$/

function extractErrorCode(detail: unknown): string | undefined {
  if (!detail || typeof detail !== 'object') return undefined
  const o = detail as Record<string, unknown>
  if (typeof o.error_code === 'string' && o.error_code) return o.error_code
  if (typeof o.code === 'string' && o.code) return o.code
  if (o.detail && typeof o.detail === 'object') {
    const inner = o.detail as Record<string, unknown>
    if (typeof inner.error_code === 'string' && inner.error_code) return inner.error_code
    if (typeof inner.code === 'string' && inner.code) return inner.code
  }
  return undefined
}

/**
 * 跨端 API 错误本地化：
 * - 中文模式原样保留 detail；
 * - 英文模式优先按 error_code 映射，其次匹配高频后端中文报错模式；
 * - 未命中时保留原文不丢失排障信息。
 */
export function localizeApiError(detail: string | undefined | null, code?: string, status?: number): string {
  const raw = typeof detail === 'string' ? detail : String(detail ?? '')
  if (getLang() === 'zh') return raw

  const normCode = (code || '').trim().toUpperCase()
  if (normCode) {
    if (normCode === 'PAT_SCOPE_DENIED') {
      const m = PAT_SCOPE_EXTRACT_RE.exec(raw)
      const mapped = m
        ? t('apiErr.code.PAT_SCOPE_DENIED_WITH_SCOPE', { scope: m[1] })
        : t('apiErr.code.PAT_SCOPE_DENIED')
      return raw.includes(mapped) ? raw : mapped
    }
    const mappedKey = ERROR_CODE_I18N_KEY[normCode]
    if (mappedKey) {
      const mapped = t(mappedKey)
      return raw.includes(mapped) ? raw : mapped
    }
    if (normCode.startsWith('FEATURE_LOCKED_')) {
      const mapped = t('apiErr.code.FEATURE_LOCKED')
      return raw.includes(mapped) ? raw : mapped
    }
  }

  if (!raw.trim()) {
    if (status === 401) return t('apiErr.code.UNAUTHORIZED')
    if (status === 403) return t('apiErr.code.FORBIDDEN')
    if (status === 404) return t('apiErr.code.NOT_FOUND')
    if (status === 409) return t('apiErr.msg.dependencyMissing')
    if (status === 428) return t('apiErr.msg.confirmRequired')
    if (status === 429) return t('apiErr.code.RATE_LIMITED')
    if (status === 502) return t('apiErr.msg.badGateway')
    if (status === 503) return t('apiErr.msg.serviceUnavailable')
    if (status !== undefined && status >= 500) return t('apiErr.msg.serverError')
    return raw
  }

  if (!HAS_CJK_RE.test(raw)) return raw

  const labeled = LABELED_ERR_RE.exec(raw)
  if (labeled) {
    const inner = localizeApiError(labeled[2], undefined, status)
    return inner === labeled[2] ? raw : `${labeled[1]}: ${inner}`
  }

  if (/PAT/i.test(raw) && raw.includes('权限域')) {
    const m = PAT_SCOPE_EXTRACT_RE.exec(raw)
    return m
      ? t('apiErr.code.PAT_SCOPE_DENIED_WITH_SCOPE', { scope: m[1] })
      : t('apiErr.code.PAT_SCOPE_DENIED')
  }

  for (const [re, key] of ERROR_MSG_PATTERNS) {
    if (re.test(raw)) return t(key)
  }

  return raw
}

export class ApiError extends Error {
  status: number
  errors: string[]
  kind: ErrorKind
  code?: string
  /** 后端 detail 原文, 页面需要额外字段 (kind/reason/layer/timeout 等) 时从这里取。 */
  detail: unknown
  constructor(
    status: number,
    message: string,
    errors: string[] = [],
    kind: ErrorKind = 'server',
    detail?: unknown,
    code?: string,
  ) {
    const resolvedCode = code ?? extractErrorCode(detail)
    const localizedMessage = localizeApiError(message, resolvedCode, status)
    super(localizedMessage)
    this.name = 'ApiError'
    this.status = status
    this.code = resolvedCode
    this.errors = errors.map((item) =>
      item === message ? localizedMessage : localizeApiError(item, undefined, status),
    )
    this.kind = kind
    this.detail = detail
  }
}

/** 本项目后端有一套刻意的 HTTP 状态语义, 页面不该各处重复 if(status===...)。 */
function kindOf(status: number): ErrorKind {
  if (status === 0) return 'network'
  if (status === 404) return 'not_found'
  if (status === 400) return 'validation'
  if (status === 428) return 'confirm_required'
  if (status === 409) return 'dependency_missing'
  if (status === 401) return 'unauthorized'
  if (status === 403) return 'blocked'
  return 'server'
}

function buildQuery(params?: Record<string, unknown>): string {
  if (!params) return ''
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '') continue
    if (Array.isArray(v)) v.forEach((x) => q.append(k, String(x)))
    else q.append(k, String(v))
  }
  const s = q.toString()
  return s ? '?' + s : ''
}

// ---------------------------------------------------------------- 全局账号
//
// 页面里的请求绝大多数都应按当前账号隔离。AccountContext 在改选账号时
// 调用 setActiveAccountId()，这里在 request() 统一注入 account_id，
// 页面不需要逐个参数手工拼；显式传入的 account_id 永远优先（例如 IM 的
// 「自动」以及账号页任务面板的跨账号操作）。
let currentAccountId = ''
let accountRevision = 0

export function setActiveAccountId(id: string | null | undefined): void {
  const next = id ? String(id) : ''
  if (next !== currentAccountId) accountRevision++
  currentAccountId = next
}

export function getActiveAccountId(): string {
  return currentAccountId
}

/** 这些端点属于全局/自身账号管理，注入 account_id 会改变语义。 */
const ACCOUNT_SCOPE_EXCLUDE = [
  '/api/accounts',
  '/api/auth',
  '/api/settings',
  '/api/health',
  '/api/features',
  '/api/ai_proxies',
  '/api/platforms',
  '/api/media_assets',
  '/api/publish',
  '/api/auto_edit',
]

function withAccountScope(
  path: string,
  params?: Record<string, unknown>,
): Record<string, unknown> | undefined {
  if (ACCOUNT_SCOPE_EXCLUDE.some((p) => path.startsWith(p))) return params
  // 绝对租户隔离: 未登录状态下绝不向任何请求注入 account_id
  if (!getConsoleToken()) return params
  if (!currentAccountId) return params
  if (params && Object.prototype.hasOwnProperty.call(params, 'account_id')) {
    return params
  }
  return { ...(params ?? {}), account_id: currentAccountId }
}

function extractError(status: number, body: unknown): ApiError {
  const errors: string[] = []
  let msg = `HTTP ${status}`
  const raw = (body as { detail?: unknown } | null)?.detail
  const d = raw === undefined ? body : raw
  const errorCode = extractErrorCode(body) ?? extractErrorCode(d)
  if (typeof d === 'string') {
    msg = d
  } else if (d && typeof d === 'object') {
    const o = d as Record<string, unknown>
    if (Array.isArray(o.errors)) errors.push(...o.errors.map((x) => String(x)))
    // 后端很多处把原因拆成 error/detail/reason/layer, 全都收进来,
    // 否则页面只能自己再查一遍后端才能拼出完整原因。
    for (const k of ['error', 'detail', 'message', 'reason', 'hint'] as const) {
      if (typeof o[k] === 'string' && o[k]) {
        errors.push(`${k}: ${o[k] as string}`)
        if (k === 'error') msg = o[k] as string
        else if (k === 'message' && msg.startsWith('HTTP ')) msg = o[k] as string
      }
    }
    for (const k of ['kind', 'layer', 'code', 'error_code'] as const) {
      if (typeof o[k] === 'string' && o[k]) errors.push(`${k}=${o[k] as string}`)
    }
    if (msg.startsWith('HTTP ') && errors.length) msg = errors[0]
  }
  return new ApiError(
    status,
    msg,
    [...new Set(errors.length ? errors : [msg])],
    kindOf(status),
    raw,
    errorCode,
  )
}

// ---------------------------------------------------------------- 鉴权 token

/** localStorage 键: 控制台 API Token (用户从 console/data/console.token 复制粘贴)。 */
const TOKEN_KEY = 'console.token'
const TRUSTED_TOKEN_KEY = 'console.token.trusted'

/** 任意请求收到 401 时向 window 广播; App 顶层监听后提示去设置页配置 token。 */
export const UNAUTHORIZED_EVENT = 'console:unauthorized'
/** token 被更新/清除时广播; App 顶层借此收起 401 横幅。 */
export const TOKEN_CHANGED_EVENT = 'console:token-changed'

/**
 * 控制台 Token 的来源说明。
 *
 * ⚠ **不再有「后端注入」这条路**（2026-11-05 起）。
 * 后端曾在「本机直连」时把 token 写进 `window.__CONSOLE_TOKEN__`，
 * 让 8848 WebUI 开箱即用；SaaS 改造时已移除该注入 —— 向 HTML 注入
 * 全局管理员凭据在多租户形态下会泄漏给所有访客。
 *
 * 现在的两条正规路径:
 *   1. 桌面端 (console.desktop): URL fragment `#token=...&path=/...`，
 *      由 `bootstrapTokenFromUrl()` 取走（见下）。
 *   2. WebUI (console.run): 「设置 → 控制台鉴权」粘贴
 *      `console/data/console.token`，或走 `/api/auth/login` 拿会话 token。
 *
 * 因此本文件**只读 localStorage**，不再回退到 `window.__CONSOLE_TOKEN__`。
 */
export function getConsoleToken(): string {
  try {
    return localStorage.getItem(TOKEN_KEY) || ''
  } catch {
    return ''
  }
}

export function clearStoredActiveAccounts(): void {
  setActiveAccountId('')
  try {
    localStorage.removeItem('console.activeAccountId')
    localStorage.removeItem('console.activePlatform')
    const toRemove: string[] = []
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      if (k && (k.startsWith('console.activeAccountId:') || k.startsWith('console.activePlatform:'))) {
        toRemove.push(k)
      }
    }
    for (const k of toRemove) localStorage.removeItem(k)
  } catch {}
}

const TENANT_CACHE_KEYS = [
  'im.conv.cache.v1',
  'im.inactiveDays.v3',
  'console.ai.user',
  'live.room.history.v1',
  'live_cart.monitored_rooms',
  'ui.adminPreviewSimple',
]
const TENANT_CACHE_PREFIXES = ['im.fullHistory.', 'ui.stepFlow.', 'liveRank.', 'castMode.']

export function clearTenantCaches(): void {
  clearBackgroundTasks()
  try {
    for (const k of TENANT_CACHE_KEYS) {
      localStorage.removeItem(k)
    }
    const toRemove: string[] = []
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      if (k && TENANT_CACHE_PREFIXES.some((p) => k.startsWith(p))) {
        toRemove.push(k)
      }
    }
    for (const k of toRemove) localStorage.removeItem(k)
  } catch {}
}

export function clearAllAuthTokens(): void {
  clearStoredActiveAccounts()
  clearTenantCaches()
  try {
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem('console.token')
    localStorage.removeItem('saas.token')
    localStorage.removeItem('token')
    localStorage.removeItem('auth_token')
    sessionStorage.removeItem(TRUSTED_TOKEN_KEY)
    sessionStorage.clear()
  } catch {}
  window.dispatchEvent(new CustomEvent(TOKEN_CHANGED_EVENT, { detail: '' }))
}

export function setConsoleToken(token: string): void {
  const prev = getConsoleToken()
  if (token !== prev) {
    // 切换用户或登录态变更时立刻清空内存中的 activeAccountId 与租户缓存，防止跨租户串用旧数据
    setActiveAccountId('')
    if (prev) clearTenantCaches()
  }
  try {
    if (token) {
      localStorage.setItem(TOKEN_KEY, token)
      if (!token.startsWith('saas.')) {
        sessionStorage.setItem(TRUSTED_TOKEN_KEY, '1')
      }
    } else {
      clearAllAuthTokens()
      return
    }
  } catch {
    /* 存不进去时至少本次会话后续请求不再注入空 token */
  }
  window.dispatchEvent(new CustomEvent(TOKEN_CHANGED_EVENT, { detail: token }))
}

const LOOPBACK_HOSTNAMES = new Set(['127.0.0.1', 'localhost', '::1', '[::1]'])

function isTrustedFragmentOrigin(): boolean {
  try {
    if ('pywebview' in window) return true
    const host = (window.location.hostname || '').toLowerCase()
    return LOOPBACK_HOSTNAMES.has(host)
  } catch {
    return false
  }
}

/**
 * 桌面启动器 (console/desktop.py) 用 URL fragment 把 token 带进来。
 *
 * pywebview 开的窗口有独立的 localStorage, 首次启动时前端手里没有 token,
 * 所有 API 会 401。启动器因此拼 `http://127.0.0.1:<port>/#token=<token>`
 * 打开窗口, 由本函数在 React 挂载前把它取走。
 *
 * 安全限制 (MED-05):
 * 仅当运行在本机回环源 (`127.0.0.1` / `localhost` / `::1`) 或 `pywebview` 桌面容器中时，
 * 才允许消费 `#token=`；公网 Web 源一律立即剥离 fragment 且**不写入** localStorage，
 * 防止通过构造链接触发 Session Fixation。
 *
 * ⚠ 必须在 HashRouter 初始化**之前**调用, 否则 fragment 会被当成路由路径
 *   (`#token=xxx` 会被解析成名为 `token=xxx` 的路由)。
 *
 * @returns 是否从 fragment 里读到并写入了 token
 */
export function bootstrapTokenFromUrl(): boolean {
  const hash = window.location.hash
  // ⚠ 这里的长度必须是 7 —— `'token='` 是 **6** 个字符。
  //   写成 slice(1, 8) 会取到 `'token=r'` 这种 7 字符串, 跟 `'token='` 永远不等,
  //   于是函数**静默返回 false**: token 没写进 localStorage (全站 401),
  //   fragment 也没清掉 (HashRouter 把 `#token=...&path=/im` 当成路由名,
  //   匹配不到就落到 dashboard)。两个症状同一个根因, 排查时极易误判成
  //   "后端鉴权坏了" 或 "路由配置错了"。
  if (!hash || hash.length < 7 || hash.slice(1, 7) !== 'token=') return false
  const kv = new URLSearchParams(hash.slice(1))
  const token = kv.get('token') || ''
  const rawPath = kv.get('path') || '/'
  const safePath =
    rawPath.startsWith('/') && !rawPath.startsWith('//') && !rawPath.startsWith('/\\')
      ? rawPath
      : '/'
  const trustedOrigin = isTrustedFragmentOrigin()
  if (token && trustedOrigin) {
    try {
      sessionStorage.setItem(TRUSTED_TOKEN_KEY, '1')
    } catch {}
  }
  // 立即清掉引导片段: 无论来源是否可信，token 均不留在地址栏 / 历史记录里
  window.history.replaceState(
    null, '', `${window.location.pathname}${window.location.search}#${safePath}`)
  if (!trustedOrigin) return false
  if (token) setConsoleToken(token)
  return !!token
}

/**
 * 单次请求超时 (毫秒)。
 *
 * ⚠ **必须有**。不加超时时后端假死(进程还在、socket 还在 LISTEN,
 * 但 uvicorn 事件循环已卡死 —— 用户真实踩到过)的表现是
 * `fetch` 永久挂起, 于是:
 *   - 账号列表一直「加载中…」
 *   - 按钮的 `busy` 永不复位 → 变成灰色点不动
 *   - 控制台**一条报错都没有**
 * 而 `netstat` 看起来一切正常, 极难定位。
 *
 * 20 秒足够本地回环; 超时后抛出的错误会明确指向"后端假死/需重启"。
 */
const REQUEST_TIMEOUT_MS = 20000

function isCryptoKeyMismatch(res: Response, parsed: unknown, rawText: string): boolean {
  if (res.headers.get('x-crypto-key-error') === '1') return true
  if (parsed && typeof parsed === 'object') {
    const obj = parsed as Record<string, unknown>
    if (obj.code === 'CRYPTO_KEY_MISMATCH' || obj.error_code === 'CRYPTO_KEY_MISMATCH') return true
    if (obj.detail && typeof obj.detail === 'object') {
      const detailObj = obj.detail as Record<string, unknown>
      if (detailObj.code === 'CRYPTO_KEY_MISMATCH' || detailObj.error_code === 'CRYPTO_KEY_MISMATCH') {
        return true
      }
    }
  }
  const errMsg = extractError(res.status, parsed).message
  const combined = `${errMsg} ${rawText}`
  return combined.includes('非对称加密握手失败') || combined.includes('解密失败')
}

async function request<T>(
  method: string,
  path: string,
  opts: {
    params?: Record<string, unknown>
    body?: unknown
    /** 单请求超时覆盖：弹幕「采 15s」等长轮询接口需要 60s+ */
    timeoutMs?: number
    /** 内部标记：RSA 密钥轮换时仅自动刷新公钥重试一次 */
    _retriedCrypto?: boolean
  } = {},
): Promise<T> {
  // 路径里已有 "?"/"&" 时不能盲拼 "?" —— 拼出 `...&limit=6?account_id=..`
  // 会被后端当成一个参数名, 直接 422 (实测踩过)。统一先按 & 拼再修头。
  const extra = buildQuery(withAccountScope(path, opts.params))
  const url = extra ? (path.includes('?') ? path + '&' + extra.slice(1) : path + extra) : path
  const timeoutMs = opts.timeoutMs ?? REQUEST_TIMEOUT_MS
  const init: RequestInit = {
    method,
    headers: {
      Accept: 'application/json',
      'Accept-Language': getLocaleTag(),
    },
    credentials: 'same-origin',
  }
  const token = getConsoleToken()
  const requestRevision = accountRevision
  if (token) init.headers = { ...init.headers, 'X-Console-Token': token }
  const dfp = getDeviceFingerprint()
  if (dfp) init.headers = { ...init.headers, 'X-Device-Fingerprint': dfp }

  let activeSession: { aesKey: CryptoKey } | null = null

  // 端到端混合加密 (RSA-OAEP-256 + AES-256-GCM)
  if (!path.startsWith('/api/security/public_key')) {
    try {
      const rsaPubKey = await getServerPublicKey()
      if (rsaPubKey) {
        const session = await createEncryptedSession(rsaPubKey)
        activeSession = session

        if (opts.body !== undefined) {
          const encEnvelope = await encryptPayload(session, opts.body, {
            method,
            path: url,
          })
          init.headers = {
            ...init.headers,
            'Content-Type': 'application/json',
            'X-Client-Encrypted': '1',
          }
          init.body = JSON.stringify(encEnvelope)
        } else {
          // 对于 GET / DELETE 等无 body 请求，使用请求头传递加密协商密钥
          init.headers = {
            ...init.headers,
            'X-Enc-Key': session.encKeyBase64,
          }
        }
      } else if (opts.body !== undefined) {
        init.headers = { ...init.headers, 'Content-Type': 'application/json' }
        init.body = JSON.stringify(opts.body)
      }
    } catch (e) {
      activeSession = null
      console.warn('[crypto] 请求加密降级为明文:', e)
      if (opts.body !== undefined) {
        init.headers = { ...init.headers, 'Content-Type': 'application/json' }
        init.body = JSON.stringify(opts.body)
      }
    }
  } else if (opts.body !== undefined) {
    init.headers = { ...init.headers, 'Content-Type': 'application/json' }
    init.body = JSON.stringify(opts.body)
  }
  let res: Response
  try {
    // ⚠ AbortController: fetch 默认**永不超时**, 后端挂了就永远等
    const ctl = new AbortController()
    const to = window.setTimeout(() => ctl.abort(), timeoutMs)
    try {
      res = await fetch(url, { ...init, signal: ctl.signal })
    } finally {
      window.clearTimeout(to)
    }
  } catch (e) {
    const err = e as Error
    if (err?.name === 'AbortError') {
      throw new ApiError(
        0,
        t('apiErr.timeout'),
        [
          t('apiErr.timeoutDetail', { seconds: Math.round(timeoutMs / 1000) }),
          t('apiErr.timeoutHint'),
        ],
        'network',
      )
    }
    throw new ApiError(
      0,
      t('apiErr.network'),
      [t('apiErr.networkHint')],
      'network',
    )
  }
  const text = await res.text()
  let parsed: unknown
  if (text) {
    try {
      parsed = JSON.parse(text)
    } catch {
      const snippet = text.slice(0, 300)
      throw new ApiError(
        res.ok ? 500 : res.status,
        res.ok ? t('apiErr.invalidJson') : snippet,
        [snippet],
      )
    }
  }

  // 服务端加密响应解密
  if (
    activeSession &&
    parsed &&
    typeof parsed === 'object' &&
    (parsed as { _enc?: boolean })._enc === true
  ) {
    try {
      parsed = await decryptResponse(
        activeSession.aesKey,
        parsed as { _enc: true; iv: string; d: string },
      )
    } catch (e) {
      console.warn('[crypto] 响应解密失败:', e)
      clearServerPublicKeyCache()
      const decryptMsg = t('apiErr.decryptFailed')
      throw new ApiError(500, decryptMsg, [decryptMsg], 'server')
    }
  }
  if (res.status === 400 && !opts._retriedCrypto && isCryptoKeyMismatch(res, parsed, text)) {
    clearServerPublicKeyCache()
    return request<T>(method, path, { ...opts, _retriedCrypto: true })
  }
  if (res.status === 401) {
    // 旧请求仍向发起者报错，但不能清空新会话/新账号（含 A → B → A）的查询参数。
    if (requestRevision === accountRevision && token === getConsoleToken()) {
      setActiveAccountId('')
      if (token) window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT))
    }
    throw new ApiError(
      401,
      t('apiErr.sessionExpired'),
      [t('apiErr.sessionExpiredDetail')],
      'unauthorized',
      parsed,
    )
  }
  if (!res.ok) throw extractError(res.status, parsed)
  return parsed as T
}

export const api = {
  get: <T,>(path: string, params?: Record<string, unknown>,
            timeoutMs?: number) =>
    request<T>('GET', path, { params, timeoutMs }),
  post: <T,>(path: string, body?: unknown, params?: Record<string, unknown>,
             timeoutMs?: number) =>
    request<T>('POST', path, { body, params, timeoutMs }),
  patch: <T,>(path: string, body?: unknown, params?: Record<string, unknown>) =>
    request<T>('PATCH', path, { body, params }),
  put: <T,>(path: string, body?: unknown, params?: Record<string, unknown>) =>
    request<T>('PUT', path, { body, params }),
  del: <T,>(path: string, params?: Record<string, unknown>) =>
    request<T>('DELETE', path, { params }),
  delete: <T,>(path: string, params?: Record<string, unknown>) =>
    request<T>('DELETE', path, { params }),
}

/**
 * 归一化本项目后端的两种失败表达:
 *   1) HTTP 4xx/5xx + detail
 *   2) HTTP 200 + {ok:false, error/errors[]}   <- 本项目大量写操作是这种
 * 只看 HTTP 状态码会把第 2 类当成成功, 然后 UI 显示"成功"但其实没生效。
 * 所以每个写操作都应该过这个断言。
 */
export function assertOk<T>(body: T, ctx = ''): T {
  if (body && typeof body === 'object') {
    const o = body as Record<string, unknown>
    if (o.ok === false) {
      const errs = Array.isArray(o.errors)
        ? o.errors.map((x) => String(x))
        : []
      const detail = typeof o.error === 'string' ? o.error : ''
      const extra = typeof o.hint === 'string' ? o.hint : ''
      const all = [...errs, detail, extra].filter(Boolean)
      const fallbackMsg = t('apiErr.operationFailed')
      const errCode = extractErrorCode(o)
      const baseMsg = detail || errs[0] || fallbackMsg
      const resolvedMsg = localizeApiError(baseMsg, errCode, 200)
      throw new ApiError(
        200,
        ctx ? `${ctx}: ${resolvedMsg}` : resolvedMsg,
        all.length ? all : [fallbackMsg],
        'validation',
        o,
        errCode,
      )
    }
  }
  return body
}

// ---------------------------------------------------------------- 请求 hook

export interface QueryResult<T> {
  data: T | null
  error: ApiError | null
  loading: boolean
  reload: () => void
  setData: (v: T | null) => void
}

/**
 * 拉一次 + 可选轮询。
 * `fn` 每次渲染都会重建, 所以内部按 deps 决定何时重取, 不要把 fn 放进依赖数组。
 */
export interface UseQueryOptions {
  intervalMs?: number
  /** intervalMs 别名 */
  pollMs?: number
  enabled?: boolean
  /**
   * 页面或标签页处于隐藏态时是否仍保持轮询（默认 false）。
   * 仅对进行中的关键后台任务显式设为 true；被动看板轮询默认隐藏冻结。
   */
  keepPollingWhenHidden?: boolean
}

export function useQuery<T>(
  fn: () => Promise<T>,
  deps: unknown[],
  opts: UseQueryOptions = {},
): QueryResult<T> {
  const { enabled = true, keepPollingWhenHidden = false } = opts
  const effectiveIntervalMs = opts.intervalMs ?? opts.pollMs ?? 0
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const [loading, setLoading] = useState(enabled)
  const [tick, setTick] = useState(0)
  const fnRef = useRef(fn)
  fnRef.current = fn
  const alive = useRef(true)
  // 竞态序号: 每次取数自增, 只有最新一次请求的响应能落地。
  const seqRef = useRef(0)
  const inFlightRef = useRef(false)
  const lastFetchAtRef = useRef(0)
  // keep-alive + 页面/标签页可见性:
  // 1) KeepAlivePages / KeepAliveTab 切走时 pageActive=false；
  // 2) 浏览器切到后台标签页时 docVisible=false。
  // 任一为 false 且 keepPollingWhenHidden!==true 时暂停轮询，恢复可见时防抖补刷一次。
  const pageActive = usePageActive()
  const [docVisible, setDocVisible] = useState(() =>
    typeof document === 'undefined' ? true : document.visibilityState !== 'hidden',
  )
  useEffect(() => {
    if (typeof document === 'undefined') return
    const onVis = () => setDocVisible(document.visibilityState !== 'hidden')
    document.addEventListener('visibilitychange', onVis)
    return () => document.removeEventListener('visibilitychange', onVis)
  }, [])
  const active = pageActive && docVisible
  const shouldPoll = shouldPollQuery({
    intervalMs: effectiveIntervalMs,
    enabled,
    active,
    keepPollingWhenHidden,
  })
  const wasActiveRef = useRef(active)
  const hasDataRef = useRef(false)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      inFlightRef.current = false
    }
  }, [])

  // 取数: deps/轮询 tick/keep-alive 切回补刷(enabled 与 tick 变化) 都汇入这一个 effect,
  // 因此三者共享同一套序号判定: 只要期间又发起了新请求, 旧响应一律丢弃。
  useEffect(() => {
    if (!enabled) {
      inFlightRef.current = false
      setLoading(false)
      return
    }
    const seq = ++seqRef.current
    inFlightRef.current = true
    lastFetchAtRef.current = Date.now()
    // 已有缓存数据时轮询/切回静默刷新，不触发 loading 闪烁
    if (!hasDataRef.current) setLoading(true)
    fnRef
      .current()
      .then((d) => {
        if (isStale(seq, seqRef.current)) return
        if (alive.current) {
          hasDataRef.current = true
          setData(d)
          setError(null)
        }
      })
      .catch((e: unknown) => {
        if (isStale(seq, seqRef.current)) return
        if (alive.current) {
          const msg = e instanceof Error ? e.message : String(e)
          setError(e instanceof ApiError ? e : new ApiError(0, msg, undefined, 'validation'))
        }
      })
      .finally(() => {
        if (isStale(seq, seqRef.current)) return
        inFlightRef.current = false
        if (alive.current) setLoading(false)
      })
  }, [...deps, tick, enabled])

  useEffect(() => {
    if (!shouldPoll) return
    const t = window.setInterval(() => {
      if (!inFlightRef.current) setTick((n) => n + 1)
    }, effectiveIntervalMs)
    return () => window.clearInterval(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shouldPoll, effectiveIntervalMs, ...deps])

  // 从隐藏/切走恢复为活跃时防抖补刷一次（首次挂载、在途请求或冷却期内不重复触发）。
  useEffect(() => {
    const prev = wasActiveRef.current
    wasActiveRef.current = active
    if (prev || !active || !effectiveIntervalMs || !enabled || keepPollingWhenHidden) return
    const timer = window.setTimeout(() => {
      if (
        shouldTriggerResumeFetch({
          wasActive: false,
          active: true,
          intervalMs: effectiveIntervalMs,
          enabled,
          keepPollingWhenHidden,
          inFlight: inFlightRef.current,
          lastFetchAt: lastFetchAtRef.current,
          now: Date.now(),
        })
      ) {
        setTick((n) => n + 1)
      }
    }, DEFAULT_RESUME_DEBOUNCE_MS)
    return () => window.clearTimeout(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, effectiveIntervalMs, enabled, keepPollingWhenHidden])

  const reload = useCallback(() => setTick((n) => n + 1), [])
  return { data, error, loading, reload, setData }
}

/** 手动触发的一次性动作 (按钮 -> 请求 -> 回调)。 */
export function useAction<TArgs extends unknown[], TResult>(
  fn: (...args: TArgs) => Promise<TResult>,
): {
  run: (...args: TArgs) => Promise<TResult | undefined>
  busy: boolean
  error: ApiError | null
  result: TResult | null
  clear: () => void
} {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ApiError | null>(null)
  const [result, setResult] = useState<TResult | null>(null)
  const fnRef = useRef(fn)
  fnRef.current = fn
  const alive = useRef(true)
  const seqRef = useRef(0)

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  const run = useCallback(async (...args: TArgs) => {
    const seq = ++seqRef.current
    setBusy(true)
    setError(null)
    try {
      const r = await fnRef.current(...args)
      if (alive.current && !isStale(seq, seqRef.current)) {
        setResult(r)
      }
      return r
    } catch (e) {
      if (alive.current && !isStale(seq, seqRef.current)) {
        const msg = e instanceof Error ? e.message : String(e)
        setError(e instanceof ApiError ? e : new ApiError(0, msg, undefined, 'validation'))
      }
      return undefined
    } finally {
      if (alive.current && !isStale(seq, seqRef.current)) {
        setBusy(false)
      }
    }
  }, [])

  const clear = useCallback(() => {
    setError(null)
    setResult(null)
  }, [])
  return { run, busy, error, result, clear }
}
