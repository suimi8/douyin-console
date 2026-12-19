import { useEffect, useState } from 'react'
import { t, useLang } from '../i18n'
import {
  effectiveTheme,
  getThemeMode,
  setThemeMode,
  type ThemeMode,
} from '../theme'

const OPTIONS: { key: ThemeMode; i18nKey: string; icon: string }[] = [
  { key: 'dark', i18nKey: 'theme.dark', icon: '🌙' },
  { key: 'light', i18nKey: 'theme.light', icon: '☀️' },
  { key: 'auto', i18nKey: 'theme.auto', icon: '💻' },
]

/** 夜间 / 白天 / 自适应 三段切换。 */
export default function ThemeSwitch(props: { compact?: boolean }) {
  useLang()
  const [mode, setMode] = useState<ThemeMode>(getThemeMode())
  const [eff, setEff] = useState<'dark' | 'light'>(effectiveTheme())

  useEffect(() => {
    // auto 模式下跟随系统变化，更新「当前生效」提示
    const mq = window.matchMedia?.('(prefers-color-scheme: light)')
    const fn = () => setEff(effectiveTheme())
    mq?.addEventListener('change', fn)
    return () => mq?.removeEventListener('change', fn)
  }, [])

  return (
    <div
      className="theme-seg"
      title={
        mode === 'auto'
          ? t('chrome.theme.autoFollowing', {
              current: t(eff === 'light' ? 'theme.light' : 'theme.dark'),
            })
          : undefined
      }
    >
      {OPTIONS.map((o) => {
        const label = t(o.i18nKey)
        return (
          <button
            key={o.key}
            type="button"
            aria-label={label}
            aria-pressed={mode === o.key}
            title={label}
            className={mode === o.key ? 'on' : undefined}
            onClick={() => {
              setMode(o.key)
              setThemeMode(o.key)
            }}
          >
            <span aria-hidden>{o.icon}</span>
            {!props.compact && <span>{label}</span>}
          </button>
        )
      })}
    </div>
  )
}
