import React, { createContext, useContext, useEffect, useState, useCallback, useMemo, useRef } from 'react'
import { getConsoleToken, setConsoleToken, clearAllAuthTokens, api, ApiError, UNAUTHORIZED_EVENT, TOKEN_CHANGED_EVENT } from './api'
import type { SaaSUser } from './types'

export const QUOTA_UPDATED_EVENT = 'console:quota_updated'
export function triggerQuotaRefresh() {
  window.dispatchEvent(new CustomEvent(QUOTA_UPDATED_EVENT))
}

interface AuthContextType {
  user: SaaSUser | null
  token: string
  isAuthenticated: boolean
  loading: boolean
  login: (username: string, password: string) => Promise<void>
  register: (username: string, password: string) => Promise<void>
  logout: () => void
  refreshUser: () => Promise<void>
  changePassword: (oldPassword: string, newPassword: string) => Promise<void>
}

const AuthContext = createContext<AuthContextType | undefined>(undefined)

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [token, setTokenState] = useState<string>(() => getConsoleToken())
  const [user, setUser] = useState<SaaSUser | null>(null)
  const [loading, setLoading] = useState<boolean>(true)
  const skipNextTokenRefreshRef = useRef(false)

  const refreshUser = useCallback(async () => {
    const curTok = getConsoleToken()
    if (!curTok) {
      setUser((prev) => (prev === null ? prev : null))
      setLoading(false)
      return
    }

    // 仅清洗未受信任的历史旧版非 SaaS Token，避免误伤桌面端启动器或手动保存的合法 Token
    let trustedToken = false
    try {
      trustedToken = sessionStorage.getItem('console.token.trusted') === '1'
    } catch {}
    const isDesktopRuntime = typeof window !== 'undefined' && 'pywebview' in window
    if (
      !curTok.startsWith('saas.') &&
      !trustedToken &&
      !window.location.hash.includes('token=') &&
      !isDesktopRuntime
    ) {
      clearAllAuthTokens()
      setUser(null)
      setTokenState('')
      setLoading(false)
      return
    }

    try {
      const res = await api.get<{ user: SaaSUser }>('/api/auth/me')
      if (res && res.user) {
        setUser((prev) =>
          prev && JSON.stringify(prev) === JSON.stringify(res.user) ? prev : res.user,
        )
      } else {
        setUser((prev) => (prev === null ? prev : null))
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setUser(null)
        clearAllAuthTokens()
        setTokenState('')
      }
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refreshUser()

    const onTokenChanged = (e: Event) => {
      const custom = e as CustomEvent<string>
      setTokenState(custom.detail || '')
      if (skipNextTokenRefreshRef.current) {
        skipNextTokenRefreshRef.current = false
        return
      }
      void refreshUser()
    }

    const onUnauthorized = () => {
      skipNextTokenRefreshRef.current = true
      try {
        clearAllAuthTokens()
      } finally {
        skipNextTokenRefreshRef.current = false
      }
      setUser(null)
      setTokenState('')
      setLoading(false)
    }

    const onQuotaChanged = () => {
      void refreshUser()
    }

    window.addEventListener(TOKEN_CHANGED_EVENT, onTokenChanged)
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
    window.addEventListener(QUOTA_UPDATED_EVENT, onQuotaChanged)

    // 动态自动定时刷新会员配额与账号状态 (每 20 秒静默轮询，后台标签页自动暂停)
    const intervalTimer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      if (getConsoleToken()) {
        void refreshUser()
      }
    }, 20000)

    return () => {
      window.removeEventListener(TOKEN_CHANGED_EVENT, onTokenChanged)
      window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
      window.removeEventListener(QUOTA_UPDATED_EVENT, onQuotaChanged)
      clearInterval(intervalTimer)
    }
  }, [refreshUser])

  const login = useCallback(async (username: string, password: string) => {
    const res = await api.post<{ ok: boolean; token: string; user: SaaSUser }>('/api/auth/login', {
      username,
      password,
    })
    if (res && res.token) {
      skipNextTokenRefreshRef.current = true
      try {
        setConsoleToken(res.token)
      } finally {
        skipNextTokenRefreshRef.current = false
      }
      setTokenState(res.token)
      setUser(res.user)
      setLoading(false)
    }
  }, [])

  const register = useCallback(async (username: string, password: string) => {
    const res = await api.post<{ ok: boolean; token: string; user: SaaSUser }>('/api/auth/register', {
      username,
      password,
    })
    if (res && res.token) {
      skipNextTokenRefreshRef.current = true
      try {
        setConsoleToken(res.token)
      } finally {
        skipNextTokenRefreshRef.current = false
      }
      setTokenState(res.token)
      setUser(res.user)
      setLoading(false)
    }
  }, [])

  const logout = useCallback(() => {
    if (getConsoleToken()) {
      void api.post('/api/auth/logout').catch(() => {})
    }
    skipNextTokenRefreshRef.current = true
    try {
      clearAllAuthTokens()
    } finally {
      skipNextTokenRefreshRef.current = false
    }
    setTokenState('')
    setUser(null)
    try {
      if (window.location.hash !== '#/' && window.location.hash !== '') {
        window.location.hash = '#/'
      }
    } catch {}
  }, [])

  const changePassword = useCallback(async (oldPassword: string, newPassword: string) => {
    await api.post('/api/auth/change_password', {
      old_password: oldPassword,
      new_password: newPassword,
    })
  }, [])

  const value = useMemo<AuthContextType>(
    () => ({
      user,
      token,
      isAuthenticated: !!user,
      loading,
      login,
      register,
      logout,
      refreshUser,
      changePassword,
    }),
    [user, token, loading, login, register, logout, refreshUser, changePassword],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextType {
  const ctx = useContext(AuthContext)
  if (!ctx) {
    throw new Error('useAuth must be used within an AuthProvider')
  }
  return ctx
}
