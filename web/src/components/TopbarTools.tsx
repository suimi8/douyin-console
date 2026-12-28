import { useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { useViewMode } from '../hooks/useViewMode'
import { t, useLang } from '../i18n'
import { openCommandPalette } from './CommandPalette'
import { RefreshIcon } from './Icons'
import LangSwitch from './LangSwitch'
import NotificationCenterDrawer from './NotificationCenterDrawer'
import ThemeSwitch from './ThemeSwitch'

/** Keep the same controls mounted when the desktop toolbar becomes a disclosure. */
export default function TopbarTools({ isAdmin }: { isAdmin: boolean }) {
  useLang()
  const { pathname, search } = useLocation()
  const { previewAsUser, togglePreviewAsUser } = useViewMode()
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)

  // 路由切换时自动收起快捷工具弹层，避免悬浮遮挡新页面内容
  useEffect(() => {
    setOpen(false)
  }, [pathname, search])

  useEffect(() => {
    if (!open) return
    const dismiss = (e: PointerEvent) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', dismiss)
    return () => document.removeEventListener('pointerdown', dismiss)
  }, [open])

  return (
    <div className="topbar-tools" ref={root}
      onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false) }}
      onKeyDown={e => {
        if (open && e.key === 'Escape') {
          setOpen(false)
          trigger.current?.focus()
        }
      }}
    >
      <button type="button" className="topbar-btn tools-toggle" ref={trigger}
        aria-label={t('common.tools')} title={t('common.tools')}
        aria-controls="topbar-tools-panel" aria-expanded={open} onClick={() => setOpen(!open)}>
        •••
      </button>
      <div id="topbar-tools-panel" className={`topbar-tools-panel${isAdmin ? ' has-viewmode' : ''}`}>
        <div className="topbar-tools-row topbar-tools-row-main">
          <button
            type="button"
            className="topbar-btn"
            title={t('chrome.topbar.cmdkTitle')}
            aria-label={t('chrome.topbar.cmdkAria')}
            onClick={() => {
              setOpen(false)
              openCommandPalette()
            }}
          >
            <span aria-hidden="true" style={{ fontSize: 13, fontWeight: 700, lineHeight: 1 }}>⌘</span>
          </button>
          {isAdmin && (
            <button type="button" className={`topbar-viewmode-btn ${previewAsUser ? 'is-simple' : 'is-admin'}`}
              aria-pressed={previewAsUser} onClick={togglePreviewAsUser}
              title={t(previewAsUser ? 'common.restoreAdmin' : 'common.previewUser')}>
              {previewAsUser ? '✨ ' : '👑 '}{t(previewAsUser ? 'common.userMode' : 'common.adminMode')}
            </button>
          )}
        </div>
        <div className="topbar-tools-row topbar-tools-row-utils">
          <NotificationCenterDrawer />
          <button type="button" className="topbar-btn" title={t('common.refresh')}
            aria-label={t('common.refresh')} onClick={() => window.location.reload()}>
            <RefreshIcon size={15} />
          </button>
          <ThemeSwitch compact />
          <LangSwitch />
        </div>
      </div>
    </div>
  )
}
