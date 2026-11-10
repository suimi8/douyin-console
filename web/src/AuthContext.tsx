import React, { createContext, useContext, useEffect, useState, useCallback } from 'react'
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

  const refreshUser = useCallback(async () => {
    const curTok = getConsoleToken()
    if (!curTok) {
      setUser(null)
      setLoading(false)
      return
    }

    // 自动清洗历史旧版本注入的非 SaaS 签名 Token (如 secrets.token_urlsafe 原始字符串)
    // 强制回退至登录界面, 杜绝用户打开网页默认免密进入 admin 状态
    if (!curTok.startsWith('saas.') && !window.location.hash.includes('token=')) {
      clearAllAuthTokens()
      setUser(null)
      setTokenState('')
      setLoading(false)
      return
    }

    try {
      const res = await api.get<{ user: SaaSUser }>('/api/auth/me')
      if (res && res.user) {
        setUser(res.user)
      } else {
        setUser(null)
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
    refreshUser()

    const onTokenChanged = (e: Event) => {
      const custom = e as CustomEvent<string>
      setTokenState(custom.detail || '')
      refreshUser()
    }

    const onUnauthorized = () => {
      setUser(null)
      setTokenState('')
    }

    const onQuotaChanged = () => {
      void refreshUser()
    }

    window.addEventListener(TOKEN_CHANGED_EVENT, onTokenChanged)
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized)
    window.addEventListener(QUOTA_UPDATED_EVENT, onQuotaChanged)

    // 动态自动定时刷新会员配额与账号状态 (每 20 秒静默轮询同步最新配额)
    const intervalTimer = setInterval(() => {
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

  const login = async (username: string, password: string) => {
    const res = await api.post<{ ok: boolean; token: string; user: SaaSUser }>('/api/auth/login', {
      username,
      password,
    })
    if (res && res.token) {
      setConsoleToken(res.token)
      setTokenState(res.token)
      setUser(res.user)
    }
  }

  const register = async (username: string, password: string) => {
    const res = await api.post<{ ok: boolean; token: string; user: SaaSUser }>('/api/auth/register', {
      username,
      password,
    })
    if (res && res.token) {
      setConsoleToken(res.token)
      setTokenState(res.token)
      setUser(res.user)
    }
  }

  const logout = useCallback(() => {
    clearAllAuthTokens()
    setTokenState('')
    setUser(null)
    try {
      if (window.location.hash !== '#/' && window.location.hash !== '') {
        window.location.hash = '#/'
      }
    } catch {}
  }, [])

  const changePassword = async (oldPassword: string, newPassword: string) => {
    await api.post('/api/auth/change_password', {
      old_password: oldPassword,
      new_password: newPassword,
    })
  }

  const value: AuthContextType = {
    user,
    token,
    isAuthenticated: !!user,
    loading,
    login,
    register,
    logout,
    refreshUser,
    changePassword,
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextType {
  const ctx = useContext(AuthContext)
  if (!ctx) {
    throw new Error('useAuth must be used within an AuthProvider')
  }
  return ctx
}
