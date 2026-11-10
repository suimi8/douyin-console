import { useEffect, useState } from 'react'
import {
  effectiveTheme,
  getThemeMode,
  setThemeMode,
  type ThemeMode,
} from '../theme'

const OPTIONS: { key: ThemeMode; label: string; icon: string }[] = [
  { key: 'dark', label: '夜间', icon: '🌙' },
  { key: 'light', label: '白天', icon: '☀️' },
  { key: 'auto', label: '自适应', icon: '💻' },
]

/** 夜间 / 白天 / 自适应 三段切换。 */
export default function ThemeSwitch(props: { compact?: boolean }) {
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
          ? `自适应 · 当前跟随系统为${eff === 'light' ? '白天' : '夜间'}`
          : undefined
      }
    >
      {OPTIONS.map((o) => (
        <button
          key={o.key}
          className={mode === o.key ? 'on' : undefined}
          onClick={() => {
            setMode(o.key)
            setThemeMode(o.key)
          }}
        >
          <span aria-hidden>{o.icon}</span>
          {!props.compact && <span>{o.label}</span>}
        </button>
      ))}
    </div>
  )
}
