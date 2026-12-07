import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { usePermissions } from './usePermissions'

const PREVIEW_STORAGE_KEY = 'ui.adminPreviewSimple'

export interface ViewModeContextValue {
  /** 当前账号是否为系统管理员 */
  isAdmin: boolean
  /**
   * 是否展示专业/运维/底层参数等完整细节：
   * - 普通会员：恒为 false（始终极简易用模式，只展示“怎么用”）
   * - 管理员：默认 true（保持显示全部细节），可点击顶栏切换临时预览普通用户极简视图
   */
  showDetails: boolean
  /** 是否处于极简用户操作模式（等价于 !showDetails） */
  isSimpleMode: boolean
  /** 管理员是否正在预览“普通用户极简视图” */
  previewAsUser: boolean
  setPreviewAsUser: (v: boolean) => void
  togglePreviewAsUser: () => void
}

const ViewModeContext = createContext<ViewModeContextValue>({
  isAdmin: false,
  showDetails: false,
  isSimpleMode: true,
  previewAsUser: false,
  setPreviewAsUser: () => undefined,
  togglePreviewAsUser: () => undefined,
})

function readInitialPreview(): boolean {
  try {
    return localStorage.getItem(PREVIEW_STORAGE_KEY) === '1'
  } catch {
    return false
  }
}

export const ViewModeProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { isAdmin } = usePermissions()
  const [previewAsUser, setPreviewState] = useState<boolean>(readInitialPreview)

  useEffect(() => {
    if (!isAdmin && previewAsUser) {
      setPreviewState(false)
    }
  }, [isAdmin, previewAsUser])

  const setPreviewAsUser = useCallback((v: boolean) => {
    setPreviewState(v)
    try {
      if (v) localStorage.setItem(PREVIEW_STORAGE_KEY, '1')
      else localStorage.removeItem(PREVIEW_STORAGE_KEY)
    } catch {
      /* ignore storage errors */
    }
  }, [])

  const togglePreviewAsUser = useCallback(() => {
    setPreviewState((prev) => {
      const next = !prev
      try {
        if (next) localStorage.setItem(PREVIEW_STORAGE_KEY, '1')
        else localStorage.removeItem(PREVIEW_STORAGE_KEY)
      } catch {
        /* ignore */
      }
      return next
    })
  }, [])

  const value = useMemo<ViewModeContextValue>(() => {
    const showDetails = Boolean(isAdmin && !previewAsUser)
    return {
      isAdmin,
      showDetails,
      isSimpleMode: !showDetails,
      previewAsUser: Boolean(isAdmin && previewAsUser),
      setPreviewAsUser,
      togglePreviewAsUser,
    }
  }, [isAdmin, previewAsUser, setPreviewAsUser, togglePreviewAsUser])

  return <ViewModeContext.Provider value={value}>{children}</ViewModeContext.Provider>
}

export function useViewMode(): ViewModeContextValue {
  return useContext(ViewModeContext)
}

/** 仅管理员专业详情视图可见（普通用户自动隐藏底层参数/接口/调试标签） */
export function AdminOnlyDetails(props: { children: React.ReactNode }) {
  const { showDetails } = useViewMode()
  if (!showDetails) return null
  return <>{props.children}</>
}

/** 仅普通用户极简视图（或管理员预览极简视图）可见 */
export function SimpleUserOnly(props: { children: React.ReactNode }) {
  const { isSimpleMode } = useViewMode()
  if (!isSimpleMode) return null
  return <>{props.children}</>
}

/** 极简操作指引卡片：仅在极简用户视图下显示，用一句大白话告诉普通用户这一步做什么 */
export function SimpleGuideBox(props: {
  step?: number
  title?: string
  summary?: string
  tip?: string
  action?: React.ReactNode
}) {
  const { isSimpleMode } = useViewMode()
  if (!isSimpleMode) return null
  const bodyText = props.summary || props.tip || ''
  return (
    <div className="simple-guide-box">
      <div className="simple-guide-text">
        <span className="simple-guide-icon" aria-hidden="true">💡</span>
        <div>
          {props.step != null && (
            <strong className="simple-guide-title">第 {props.step} 步 · </strong>
          )}
          {props.title && (
            <strong className="simple-guide-title">
              {props.title}
              {bodyText ? '：' : ''}
            </strong>
          )}
          {bodyText && <span>{bodyText}</span>}
        </div>
      </div>
      {props.action && <div className="simple-guide-action">{props.action}</div>}
    </div>
  )
}
