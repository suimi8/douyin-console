// 全局账号上下文。
//
// 所有按账号隔离的页面请求都通过 api.ts 自动带 account_id；这里负责：
//   * 拉 /api/accounts
//   * 维护当前账号（localStorage: console.activeAccountId）
//   * 当前账号失效时回退到 is_default，再回退到首个 enabled
//   * 把当前 id 同步给 api.ts 的模块级变量（供自动注入使用）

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
import type { Account } from './types'

const ACTIVE_KEY = 'console.activeAccountId'

function readStored(): string {
  try {
    return localStorage.getItem(ACTIVE_KEY) || ''
  } catch {
    return ''
  }
}

// 首屏不再把 localStorage 里的旧 id 直接塞给 api.ts：账号可能已经重新扫码，
// 旧 id 会让页面在 /api/accounts 返回前发出 404/500 请求。等账号列表校验后再注入。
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
  const [accounts, setAccounts] = useState<Account[]>([])
  // 先留空，等 /api/accounts 校验完旧 id 再启用；避免旧账号 id 抢先发请求。
  const storedRef = useRef(readStored())
  const [activeId, setActiveId] = useState<string>('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<ApiError | null>(null)
  const [tick, setTick] = useState(0)
  const activeRef = useRef(activeId)
  activeRef.current = activeId

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    api
      .get<{ accounts?: Account[] }>('/api/accounts')
      .then((r) => {
        if (cancelled) return
        const list = (r.accounts ?? []).filter(
          (a): a is Account => !!a && typeof a.account_id === 'string',
        )
        const next = resolveActive(list, storedRef.current)
        setActiveAccountId(next)
        if (next !== activeRef.current) {
          activeRef.current = next
          setActiveId(next)
        }
        setAccounts(list)
        setError(null)
      })
      .catch((e: unknown) => {
        if (!cancelled) {
          setError(e instanceof ApiError ? e : new ApiError(0, String(e)))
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
    if (!activeId) return
    setActiveAccountId(activeId)
    try {
      localStorage.setItem(ACTIVE_KEY, activeId)
    } catch {
      /* localStorage 不可用不影响本次会话 */
    }
  }, [activeId])

  const setActive = useCallback((id: string) => {
    setActiveAccountId(id)
    setActiveId(id)
  }, [])

  const reload = useCallback(() => setTick((n) => n + 1), [])

  const activeAccount = useMemo(
    () => accounts.find((a) => a.account_id === activeId) ?? null,
    [accounts, activeId],
  )

  const value = useMemo<AccountContextValue>(
    () => ({
      accounts,
      activeAccount,
      activeAccountId: activeId,
      loading,
      error,
      setActive,
      reload,
    }),
    [accounts, activeAccount, activeId, loading, error, setActive, reload],
  )

  return <AccountContext.Provider value={value}>{props.children}</AccountContext.Provider>
}

export function useAccount(): AccountContextValue {
  const v = useContext(AccountContext)
  if (!v) throw new Error('useAccount must be used inside <AccountProvider>')
  return v
}
