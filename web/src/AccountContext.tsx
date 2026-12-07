// 全局账号上下文（严格按登录租户 user.id 隔离）。
//
// 所有按账号隔离的页面请求都通过 api.ts 自动带 account_id；这里负责：
//   * 仅在已登录状态下按当前 user.id 拉取 /api/accounts
//   * 按租户隔离维护当前账号（localStorage: console.activeAccountId:<userId>）
//   * 退出登录或切换控制台账号时立即清空内存态与 api.ts 模块级 account_id，杜绝跨租户残留
//   * 当前账号失效时回退到本租户 is_default，再回退到首个 enabled；无账号时置空

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import type { ReactNode } from 'react'
import { ApiError, api, setActiveAccountId } from './api'
import { useAuth } from './AuthContext'
import type { Account } from './types'

const LEGACY_ACTIVE_KEY = 'console.activeAccountId'

function activeKeyFor(userId: string): string {
  return `${LEGACY_ACTIVE_KEY}:${userId}`
}

function clearLegacySharedKey(): void {
  try {
    localStorage.removeItem(LEGACY_ACTIVE_KEY)
  } catch {
    /* ignore */
  }
}

function readStoredForUser(userId: string): string {
  if (!userId) return ''
  try {
    return localStorage.getItem(activeKeyFor(userId)) || ''
  } catch {
    return ''
  }
}

function writeStoredForUser(userId: string, accountId: string): void {
  if (!userId) return
  try {
    if (accountId) {
      localStorage.setItem(activeKeyFor(userId), accountId)
    } else {
      localStorage.removeItem(activeKeyFor(userId))
    }
  } catch {
    /* localStorage 不可用不影响本次会话 */
  }
}

// 启动时清掉旧版全局共享键，防止上一次 admin 登录遗留的 account_id 串给其他租户。
clearLegacySharedKey()
setActiveAccountId('')

interface AccountContextValue {
  accounts: Account[]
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
  const userId = isAuthenticated && user?.id ? String(user.id) : ''

  const [accounts, setAccounts] = useState<Account[]>([])
  const [accountsOwnerId, setAccountsOwnerId] = useState<string>('')
  const [activeId, setActiveId] = useState<string>('')
  const [loading, setLoading] = useState<boolean>(true)
  const [error, setError] = useState<ApiError | null>(null)
  const [tick, setTick] = useState(0)
  const ownerRef = useRef<string>('')

  // 同步隔离：在 userId 刚变化但 effect 尚未执行的渲染帧内，也绝不透出上一位租户的 accounts/activeId。
  const scopeMatches = Boolean(isAuthenticated && userId && accountsOwnerId === userId)
  const scopedAccounts = useMemo(
    () => (scopeMatches ? accounts : []),
    [scopeMatches, accounts],
  )
  const scopedActiveId = scopeMatches ? activeId : ''
  const effectiveLoading = authLoading || (Boolean(userId) && (loading || !scopeMatches))

  // 如果渲染时检测到租户切换或退出，立刻同步清掉 api.ts 的全局 currentAccountId，杜绝子组件抢跑发旧 ID。
  if (ownerRef.current !== userId) {
    setActiveAccountId('')
  }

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
      setAccounts([])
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
      setAccounts([])
      setActiveId('')
      setAccountsOwnerId('')
      setError(null)
    }
    setLoading(true)

    const preferredId = readStoredForUser(userId)
    api
      .get<{ accounts?: Account[] }>('/api/accounts')
      .then((r) => {
        if (cancelled) return
        const list = (r.accounts ?? []).filter(
          (a): a is Account => !!a && typeof a.account_id === 'string',
        )
        const next = resolveActive(list, preferredId)
        setActiveAccountId(next)
        setAccounts(list)
        setAccountsOwnerId(userId)
        setActiveId(next)
        writeStoredForUser(userId, next)
        setError(null)
      })
      .catch((e: unknown) => {
        if (cancelled) return
        setActiveAccountId('')
        setAccounts([])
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

  useEffect(() => {
    if (!scopeMatches || !userId) return
    setActiveAccountId(activeId)
    writeStoredForUser(userId, activeId)
  }, [scopeMatches, userId, activeId])

  const setActive = useCallback(
    (id: string) => {
      if (!scopeMatches || !userId) return
      // 只允许切换到属于当前租户的账号，禁止注入任意未知 account_id
      if (id && !scopedAccounts.some((a) => a.account_id === id)) return
      setActiveAccountId(id)
      setActiveId(id)
      writeStoredForUser(userId, id)
    },
    [scopeMatches, userId, scopedAccounts],
  )

  const reload = useCallback(() => setTick((n) => n + 1), [])

  const activeAccount = useMemo(
    () => scopedAccounts.find((a) => a.account_id === scopedActiveId) ?? null,
    [scopedAccounts, scopedActiveId],
  )

  const value = useMemo<AccountContextValue>(
    () => ({
      accounts: scopedAccounts,
      activeAccount,
      activeAccountId: scopedActiveId,
      loading: effectiveLoading,
      error: scopeMatches ? error : null,
      setActive,
      reload,
    }),
    [scopedAccounts, activeAccount, scopedActiveId, effectiveLoading, scopeMatches, error, setActive, reload],
  )

  return <AccountContext.Provider value={value}>{props.children}</AccountContext.Provider>
}

export function useAccount(): AccountContextValue {
  const v = useContext(AccountContext)
  if (!v) throw new Error('useAccount must be used inside <AccountProvider>')
  return v
}
