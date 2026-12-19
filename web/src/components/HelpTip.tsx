import React, { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useLocation } from 'react-router-dom'
import { t, useLang } from '../i18n'

export interface HelpTipPopoverProps {
  /** 弹窗标题（默认：使用说明） */
  title?: string
  /** 说明正文（支持字符串或富文本节点） */
  content?: React.ReactNode
  /** 多条要点说明列表 */
  items?: React.ReactNode[]
  /** 可选底部动作按钮 */
  action?: React.ReactNode
  /** 按钮旁的可选简短标签（留空则仅显示醒目的圆形感叹号图标） */
  label?: string
  /** 尺寸：sm（18px，适合卡片内联）/ md（22px，适合页头与向导栏） */
  size?: 'sm' | 'md'
  /** 按钮 aria-label 与悬停提示 */
  ariaLabel?: string
  /** 自定义附加类名 */
  className?: string
  /** 自定义按钮样式 */
  style?: React.CSSProperties
}

/**
 * 全局醒目感叹号悬浮窗提示组件（适用于所有等级用户与管理员）。
 * 点击圆形醒目感叹号弹出悬浮说明卡，自动适配视口边界防裁切，支持 Esc / 外点 / 切页自动收起。
 */
export const HelpTipPopover: React.FC<HelpTipPopoverProps> = ({
  title,
  content,
  items,
  action,
  label,
  size = 'md',
  ariaLabel,
  className = '',
  style,
}) => {
  useLang()
  const resolvedTitle = title ?? t('shell.help.defaultTitle')
  const [open, setOpen] = useState(false)
  const [coords, setCoords] = useState<{ top: number; left: number; placement: 'bottom' | 'top' }>({
    top: 0,
    left: 0,
    placement: 'bottom',
  })
  const triggerRef = useRef<HTMLButtonElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const panelId = useId()
  const loc = useLocation()

  const hasItems = Array.isArray(items) && items.length > 0
  const hasBody = Boolean(content) || hasItems || Boolean(action)

  // 路由切换时自动关闭悬浮窗
  useEffect(() => {
    setOpen(false)
  }, [loc.pathname, loc.search])

  const updatePosition = useCallback(() => {
    const btn = triggerRef.current
    if (!btn) return
    const rect = btn.getBoundingClientRect()
    const vw = window.innerWidth
    const vh = window.innerHeight
    const panelW = Math.min(360, vw - 24)
    const panelH = panelRef.current?.offsetHeight || 160

    let left = rect.left + rect.width / 2 - panelW / 2
    if (left < 12) left = 12
    if (left + panelW > vw - 12) left = Math.max(12, vw - panelW - 12)

    const spaceBelow = vh - rect.bottom - 12
    const spaceAbove = rect.top - 12
    const openUp = spaceBelow < Math.min(panelH + 12, 220) && spaceAbove > spaceBelow
    const top = openUp
      ? Math.max(12, rect.top - panelH - 8)
      : Math.min(vh - 48, rect.bottom + 8)

    setCoords({ top, left, placement: openUp ? 'top' : 'bottom' })
  }, [])

  useLayoutEffect(() => {
    if (!open) return
    updatePosition()
    const raf = window.requestAnimationFrame(updatePosition)
    return () => window.cancelAnimationFrame(raf)
  }, [open, updatePosition])

  useEffect(() => {
    if (!open) return
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null
      if (triggerRef.current?.contains(target) || panelRef.current?.contains(target)) return
      setOpen(false)
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false)
        triggerRef.current?.focus()
      }
    }
    const onScrollOrResize = () => updatePosition()

    document.addEventListener('pointerdown', onPointerDown, true)
    document.addEventListener('keydown', onKeyDown)
    window.addEventListener('resize', onScrollOrResize)
    window.addEventListener('scroll', onScrollOrResize, true)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true)
      document.removeEventListener('keydown', onKeyDown)
      window.removeEventListener('resize', onScrollOrResize)
      window.removeEventListener('scroll', onScrollOrResize, true)
    }
  }, [open, updatePosition])

  if (!hasBody) return null

  const triggerText = ariaLabel || (title ? t('shell.help.viewWithTitle', { title }) : t('shell.help.viewDefault'))

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`help-tip-trigger is-${size}${label ? ' has-label' : ''}${open ? ' is-open' : ''}${className ? ` ${className}` : ''}`}
        aria-label={triggerText}
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        aria-haspopup="dialog"
        title={triggerText}
        style={style}
        onClick={(e) => {
          e.stopPropagation()
          setOpen((v) => !v)
        }}
      >
        <span className="help-tip-bang" aria-hidden="true">!</span>
        {label && <span className="help-tip-label">{label}</span>}
      </button>

      {open &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            ref={panelRef}
            id={panelId}
            role="dialog"
            aria-label={resolvedTitle}
            className={`help-tip-popover is-${coords.placement}`}
            style={{
              position: 'fixed',
              top: coords.top,
              left: coords.left,
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="help-tip-popover-hd">
              <span className="help-tip-popover-title">
                <span className="help-tip-bang is-mini" aria-hidden="true">!</span>
                <span>{resolvedTitle}</span>
              </span>
              <button
                type="button"
                className="help-tip-close"
                aria-label={t('shell.help.closeAria')}
                onClick={() => setOpen(false)}
              >
                ✕
              </button>
            </div>

            <div className="help-tip-popover-bd">
              {content && <div className="help-tip-popover-text">{content}</div>}
              {hasItems && (
                <ul className="help-tip-popover-list">
                  {items!.map((item, idx) => (
                    <li key={idx}>{item}</li>
                  ))}
                </ul>
              )}
              {action && <div className="help-tip-popover-act">{action}</div>}
            </div>
          </div>,
          document.body,
        )}
    </>
  )
}

export default HelpTipPopover
