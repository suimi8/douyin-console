import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { usePermissions } from './usePermissions'
import { HelpTipPopover } from '../components/HelpTip'
import { t, useLang } from '../i18n'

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

/** 极简操作指引入口：面向所有等级用户与管理员统一展示紧凑的醒目感叹号说明按钮，点击悬浮窗查看完整教程与快捷操作 */
export function SimpleGuideBox(props: {
  step?: number
  title?: string
  summary?: string
  tip?: string
  action?: React.ReactNode
}) {
  useLang()
  const bodyText = props.summary || props.tip || ''
  if (!bodyText && !props.action) return null

  const rawTitle = props.title?.trim() || ''
  const hasStepPrefix = /^(?:\u7b2c|step\s*\d)/i.test(rawTitle)
  const popoverTitle =
    props.step != null && !hasStepPrefix
      ? (rawTitle
        ? t('shell.guide.stepWithTitle', { step: props.step, title: rawTitle })
        : t('shell.guide.stepDefault', { step: props.step }))
      : rawTitle || (props.step != null ? t('shell.guide.stepGuide', { step: props.step }) : t('shell.help.defaultTitle'))
  const triggerLabel =
    rawTitle || (props.step != null ? t('shell.guide.stepGuide', { step: props.step }) : t('shell.help.defaultTitle'))

  return (
    <div className="simple-guide-inline">
      <HelpTipPopover
        size="sm"
        label={triggerLabel}
        title={popoverTitle}
        content={bodyText || undefined}
        action={props.action}
      />
    </div>
  )
}
