// 全局账号上下文（严格按登录租户 user.id + 当前平台 activePlatform 双重隔离）。
//
// 所有按账号隔离的页面请求都通过 api.ts 自动带 account_id；这里负责：
//   * 仅在已登录状态下按当前 user.id 拉取 /api/accounts
//   * 按 (userId, activePlatform) 隔离过滤当前平台可用账号池，绝不把抖音账号串给其他平台
//   * 退出登录或切换控制台账号时立即清空内存态与 api.ts 模块级 account_id，杜绝跨租户残留
//   * 当前账号失效时回退到本平台 is_default，再回退到首个 enabled；无账号时置空

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import type { ReactNode } from 'react'
import { ApiError, api, setActiveAccountId } from './api'
import { useAuth } from './AuthContext'
import { usePlatform } from './PlatformContext'
import type { Account } from './types'

const LEGACY_ACTIVE_KEY = 'console.activeAccountId'

function activeKeyFor(userId: string, platformId: string): string {
  const plat = String(platformId || 'douyin').trim().toLowerCase() || 'douyin'
  return `${LEGACY_ACTIVE_KEY}:${userId}:${plat}`
}

function clearLegacySharedKey(): void {
  try {
    localStorage.removeItem(LEGACY_ACTIVE_KEY)
  } catch {
    /* ignore */
  }
}

function readStoredForUser(userId: string, platformId: string): string {
  if (!userId) return ''
  try {
    return (
      localStorage.getItem(activeKeyFor(userId, platformId)) ||
      (platformId === 'douyin' || platformId === 'all'
        ? localStorage.getItem(`${LEGACY_ACTIVE_KEY}:${userId}`) || ''
        : '')
    )
  } catch {
    return ''
  }
}

function writeStoredForUser(userId: string, platformId: string, accountId: string): void {
  if (!userId) return
  try {
    const key = activeKeyFor(userId, platformId)
    if (accountId) {
      localStorage.setItem(key, accountId)
    } else {
      localStorage.removeItem(key)
    }
  } catch {
    /* localStorage 不可用不影响本次会话 */
  }
}

// 启动时清掉旧版全局共享键，防止上一次 admin 登录遗留的 account_id 串给其他租户。
clearLegacySharedKey()
setActiveAccountId('')

interface AccountContextValue {
  /** 当前激活平台下的可用账号（'all' 模式下返回当前租户全部平台账号）。 */
  accounts: Account[]
  /** 当前租户全平台账号合集（供跨平台账号页与配额统计使用）。 */
  allAccounts: Account[]
  activeAccount: Account | null
  activeAccountId: string
  loading: boolean
  error: ApiError | null
  setActive: (id: string) => void
  reload: () => void
}

const AccountContext = createContext<AccountContextValue | null>(null)

function resolveActive(list: Account[], prev: string): string {
  if (prev && list.some((a) => a.account_id === prev)) return prev
  const pick =
    list.find((a) => a.is_default && a.enabled !== false) ||
    list.find((a) => a.is_default) ||
    list.find((a) => a.enabled !== false) ||
    list[0]
  return pick?.account_id ?? ''
}

export function AccountProvider(props: { children: ReactNode }) {
  const { isAuthenticated, user, loading: authLoading } = useAuth()
  const { activePlatform } = usePlatform()
  const userId = isAuthenticated && user?.id ? String(user.id) : ''

  const [rawAccounts, setRawAccounts] = useState<Account[]>([])
  const [accountsOwnerId, setAccountsOwnerId] = useState<string>('')
  const [activeId, setActiveId] = useState<string>('')
  const [loading, setLoading] = useState<boolean>(true)
  const [error, setError] = useState<ApiError | null>(null)
  const [tick, setTick] = useState(0)
  const ownerRef = useRef<string>('')

  // 同步隔离：在 userId 刚变化但 effect 尚未执行的渲染帧内，也绝不透出上一位租户的 accounts/activeId。
  const scopeMatches = Boolean(isAuthenticated && userId && accountsOwnerId === userId)
  const allScopedAccounts = useMemo(
    () => (scopeMatches ? rawAccounts : []),
    [scopeMatches, rawAccounts],
  )

  const platformScopedAccounts = useMemo(() => {
    if (!scopeMatches) return []
    const plat = String(activePlatform || 'douyin').trim().toLowerCase()
    if (!plat || plat === 'all') return allScopedAccounts
    return allScopedAccounts.filter(
      (a) => (String(a.platform || 'douyin').trim().toLowerCase() || 'douyin') === plat,
    )
  }, [scopeMatches, allScopedAccounts, activePlatform])

  const scopedActiveId = useMemo(() => {
    if (!scopeMatches) return ''
    if (activeId && platformScopedAccounts.some((a) => a.account_id === activeId)) {
      return activeId
    }
    return ''
  }, [scopeMatches, activeId, platformScopedAccounts])

  const effectiveLoading = authLoading || (Boolean(userId) && (loading || !scopeMatches))

  // 在 commit 后的 layout 阶段同步清掉 api.ts 的全局 currentAccountId，
  // 既避免 render 期间产生模块副作用，又确保任何子组件 useEffect 发起请求前旧租户账号已归零。
  useLayoutEffect(() => {
    if (ownerRef.current !== userId) {
      setActiveAccountId('')
    }
  }, [userId])

  useEffect(() => {
    clearLegacySharedKey()

    if (authLoading) {
      setActiveAccountId('')
      setLoading(true)
      return
    }

    if (!isAuthenticated || !userId) {
      ownerRef.current = ''
      setActiveAccountId('')
      setRawAccounts([])
      setAccountsOwnerId('')
      setActiveId('')
      setError(null)
      setLoading(false)
      return
    }

    let cancelled = false
    const switchingUser = ownerRef.current !== userId
    ownerRef.current = userId
    if (switchingUser) {
      setActiveAccountId('')
      setRawAccounts([])
      setActiveId('')
      setAccountsOwnerId('')
      setError(null)
    }
    setLoading(true)

    api
      .get<{ accounts?: Account[] }>('/api/accounts')
      .then((r) => {
        if (cancelled) return
        const list = (r.accounts ?? []).filter(
          (a): a is Account => !!a && typeof a.account_id === 'string',
        )
        setRawAccounts(list)
        setAccountsOwnerId(userId)
        setError(null)
      })
      .catch((e: unknown) => {
        if (cancelled) return
        setActiveAccountId('')
        setRawAccounts([])
        setAccountsOwnerId(userId)
        setActiveId('')
        setError(e instanceof ApiError ? e : new ApiError(0, String(e)))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [authLoading, isAuthenticated, userId, tick])

  // 当租户账号列表或当前激活平台变化时，严格在当前平台账号池内解析 activeId，零跨平台串号。
  useEffect(() => {
    if (!scopeMatches || !userId) {
      setActiveAccountId('')
      return
    }
    const preferred = readStoredForUser(userId, activePlatform)
    const next = resolveActive(platformScopedAccounts, preferred)
    setActiveAccountId(next)
    setActiveId(next)
    writeStoredForUser(userId, activePlatform, next)
  }, [scopeMatches, userId, activePlatform, platformScopedAccounts])

  const setActive = useCallback(
    (id: string) => {
      if (!scopeMatches || !userId) return
      // 只允许切换到属于当前租户且当前平台可见的账号，禁止注入任意未知 account_id
      if (id && !platformScopedAccounts.some((a) => a.account_id === id)) return
      setActiveAccountId(id)
      setActiveId(id)
      writeStoredForUser(userId, activePlatform, id)
    },
    [scopeMatches, userId, activePlatform, platformScopedAccounts],
  )

  const reload = useCallback(() => setTick((n) => n + 1), [])

  const activeAccount = useMemo(
    () => platformScopedAccounts.find((a) => a.account_id === scopedActiveId) ?? null,
    [platformScopedAccounts, scopedActiveId],
  )

  const value = useMemo<AccountContextValue>(
    () => ({
      accounts: platformScopedAccounts,
      allAccounts: allScopedAccounts,
      activeAccount,
      activeAccountId: scopedActiveId,
      loading: effectiveLoading,
      error: scopeMatches ? error : null,
      setActive,
      reload,
    }),
    [
      platformScopedAccounts,
      allScopedAccounts,
      activeAccount,
      scopedActiveId,
      effectiveLoading,
      scopeMatches,
      error,
      setActive,
      reload,
    ],
  )

  return <AccountContext.Provider value={value}>{props.children}</AccountContext.Provider>
}

export function useAccount(): AccountContextValue {
  const v = useContext(AccountContext)
  if (!v) throw new Error('useAccount must be used inside <AccountProvider>')
  return v
}
