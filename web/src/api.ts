// 统一的 API 客户端。
// 约定: 后端错误体可能是 detail 字符串, 也可能是 {detail: {error, errors[]}},
// 这里统一抽成人可读的 message + errors[], 页面不要自己再解析一遍。

import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { isStale } from './lib/querySeq'
import {
  getServerPublicKey,
  clearServerPublicKeyCache,
  createEncryptedSession,
  encryptPayload,
  decryptResponse,
} from './lib/crypto'
import { getDeviceFingerprint } from './lib/fingerprint'

export type ErrorKind =
  | 'network'
  | 'not_found'
  | 'validation'
  | 'confirm_required'
  | 'dependency_missing'
  | 'unauthorized'
  | 'blocked'
  | 'server'

export class ApiError extends Error {
  status: number
  errors: string[]
  kind: ErrorKind
  /** 后端 detail 原文, 页面需要额外字段 (kind/reason/layer/timeout 等) 时从这里取。 */
  detail: unknown
  constructor(
    status: number,
    message: string,
    errors: string[] = [],
    kind: ErrorKind = 'server',
    detail?: unknown,
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.errors = errors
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

export function setActiveAccountId(id: string | null | undefined): void {
  currentAccountId = id ? String(id) : ''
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
    for (const k of ['kind', 'layer', 'code'] as const) {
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
  )
}

// ---------------------------------------------------------------- 鉴权 token

/** localStorage 键: 控制台 API Token (用户从 console/data/console.token 复制粘贴)。 */
const TOKEN_KEY = 'console.token'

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
  'console.ai.user',
  'live.room.history.v1',
  'live_cart.monitored_rooms',
  'ui.adminPreviewSimple',
]
const TENANT_CACHE_PREFIXES = ['im.fullHistory.']

export function clearTenantCaches(): void {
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
  // 立即清掉引导片段: 无论来源是否可信，token 均不留在地址栏 / 历史记录里
  window.history.replaceState(
    null, '', `${window.location.pathname}${window.location.search}#${safePath}`)
  if (!isTrustedFragmentOrigin()) return false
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

async function request<T>(
  method: string,
  path: string,
  opts: {
    params?: Record<string, unknown>
    body?: unknown
    /** 单请求超时覆盖：弹幕「采 15s」等长轮询接口需要 60s+ */
    timeoutMs?: number
  } = {},
): Promise<T> {
  // 路径里已有 "?"/"&" 时不能盲拼 "?" —— 拼出 `...&limit=6?account_id=..`
  // 会被后端当成一个参数名, 直接 422 (实测踩过)。统一先按 & 拼再修头。
  const extra = buildQuery(withAccountScope(path, opts.params))
  const url = extra ? (path.includes('?') ? path + '&' + extra.slice(1) : path + extra) : path
  const timeoutMs = opts.timeoutMs ?? REQUEST_TIMEOUT_MS
  const init: RequestInit = {
    method,
    headers: { Accept: 'application/json' },
    credentials: 'same-origin',
  }
  const token = getConsoleToken()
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
        `后端 ${timeoutMs / 1000} 秒无响应`,
        [
          '后端进程可能已卡死（端口还在监听，但不处理请求）',
          '关掉所有控制台窗口，只留一个再重启',
          '仍不行就用 --debug 重开，终端里会直接打印后端日志',
          '后端日志也在 %TEMP%\\douyin-console-backend-<端口>.log',
        ],
        'network',
      )
    }
    throw new ApiError(
      0,
      `连不上后端：${err.message}`,
      [
        '后端进程可能已经退出（不是卡死）',
        '确认控制台窗口还开着；关了就得重新启动',
        '不要同时开两个控制台窗口 —— 会互相抢端口和账号文件',
      ],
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
        res.ok ? '响应不是合法 JSON' : snippet,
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
      throw new ApiError(
        500,
        '响应解密失败（密钥可能已轮换，请重试）',
        ['响应解密失败（密钥可能已轮换，请重试）'],
        'server',
      )
    }
  }
  if (res.status === 401) {
    // 统一 401 处理: 立刻清空当前账号作用域并广播给 App 顶层
    setActiveAccountId('')
    if (getConsoleToken()) {
      window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT))
    }
    throw new ApiError(
      401,
      '控制台鉴权失败: 未配置 Token 或 Token 无效',
      [
        '在服务端执行: cat console/data/console.token',
        '复制输出内容, 粘贴到「设置 → 控制台鉴权」后重试',
      ],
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
      throw new ApiError(
        200,
        ctx ? `${ctx}: ${detail || errs[0] || '操作失败'}` : detail || errs[0] || '操作失败',
        all.length ? all : ['操作失败'],
        'validation',
        o,
      )
    }
  }
  return body
}

// ---------------------------------------------------------------- 多端点

export interface MultiResult<T> {
  data: T | null
  error: ApiError | null
  loading: boolean
  reload: () => void
}

/**
 * 一次拉多个互不相关的端点, **逐个隔离错误**。
 * 用于运行时状态这类"一块坏的不该让整块变红"的场景。
 */
export function useMany<T extends Record<string, unknown>>(
  loaders: () => Promise<T>,
  intervalMs = 0,
): MultiResult<T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const [loading, setLoading] = useState(true)
  const [tick, setTick] = useState(0)
  const ref = useRef(loaders)
  ref.current = loaders

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    ref
      .current()
      .then((d) => {
        if (!cancelled) {
          setData(d)
          setError(null)
        }
      })
      .catch((e: unknown) => {
        if (!cancelled) {
          const msg = e instanceof Error ? e.message : String(e)
          setError(e instanceof ApiError ? e : new ApiError(0, msg, undefined, 'validation'))
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [tick])

  useEffect(() => {
    if (!intervalMs) return
    const t = setInterval(() => setTick((n) => n + 1), intervalMs)
    return () => clearInterval(t)
  }, [intervalMs])

  return { data, error, loading, reload: useCallback(() => setTick((n) => n + 1), []) }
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
export function useQuery<T>(
  fn: () => Promise<T>,
  deps: unknown[],
  opts: { intervalMs?: number; enabled?: boolean } = {},
): QueryResult<T> {
  const { intervalMs = 0, enabled = true } = opts
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const [loading, setLoading] = useState(enabled)
  const [tick, setTick] = useState(0)
  const fnRef = useRef(fn)
  fnRef.current = fn
  const alive = useRef(true)
  // 竞态序号: 每次取数自增, 只有最新一次请求的响应能落地。
  // alive 管「组件是否已卸载」, seq 管「响应是否已过期」, 两者互不替代。
  const seqRef = useRef(0)
  // keep-alive: 页面被切走后仍挂载, 但暂停轮询; 切回来立刻刷新一次。
  const loc = useLocation()
  const homePath = useRef(loc.pathname)
  const active = loc.pathname === homePath.current
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  // 取数: deps/轮询 tick/keep-alive 切回补刷(enabled 与 tick 变化) 都汇入这一个 effect,
  // 因此三者共享同一套序号判定: 只要期间又发起了新请求, 旧响应一律丢弃。
  useEffect(() => {
    if (!enabled) {
      setLoading(false)
      return
    }
    const seq = ++seqRef.current
    setLoading(true)
    fnRef
      .current()
      .then((d) => {
        if (isStale(seq, seqRef.current)) return
        if (alive.current) {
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
        if (alive.current) setLoading(false)
      })
  }, [...deps, tick, enabled])

  useEffect(() => {
    if (!intervalMs || !enabled || !active) return
    const t = setInterval(() => setTick((n) => n + 1), intervalMs)
    return () => clearInterval(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [intervalMs, enabled, active, ...deps])

  // 切回本页时立即补一次刷新（避免等一个完整轮询周期）。
  useEffect(() => {
    if (active && intervalMs && enabled) setTick((n) => n + 1)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active])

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

  const run = useCallback(async (...args: TArgs) => {
    setBusy(true)
    setError(null)
    try {
      const r = await fnRef.current(...args)
      setResult(r)
      return r
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      setError(e instanceof ApiError ? e : new ApiError(0, msg, undefined, 'validation'))
      return undefined
    } finally {
      setBusy(false)
    }
  }, [])

  const clear = useCallback(() => {
    setError(null)
    setResult(null)
  }, [])
  return { run, busy, error, result, clear }
}
