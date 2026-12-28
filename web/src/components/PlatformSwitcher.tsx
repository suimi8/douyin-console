// 顶栏多平台切换器：在「全部聚合」与各已注册平台（抖音 / 小红书 / B站 / 快手 / 视频号...）间切换。

import { useAuth } from '../AuthContext'
import { t, useLang } from '../i18n'
import { platformDisplayName, usePlatform } from '../PlatformContext'
import { platformStatusText } from '../lib/pluginI18n'

export default function PlatformSwitcher(props: { compact?: boolean }) {
  const [lang] = useLang()
  const { isAuthenticated } = useAuth()
  const { platforms, activePlatform, activePlatformMeta, setActivePlatform } = usePlatform()

  if (!isAuthenticated || !platforms.length) return null

  return (
    <div
      className="topbar-platform"
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 6,
      }}
      title={t('chrome.platformSwitcher.tooltip')}
    >
      <span style={{ fontSize: 13 }} aria-hidden>
        {activePlatform === 'all' ? '🌐' : activePlatformMeta?.icon || '🎵'}
      </span>
      <select
        aria-label={t('chrome.platformSwitcher.aria')}
        className="input"
        value={activePlatform}
        onChange={(e) => setActivePlatform(e.target.value)}
        style={{
          height: props.compact ? 30 : 34,
          padding: '0 24px 0 8px',
          fontSize: 12.5,
          fontWeight: 600,
          borderRadius: 8,
          minWidth: props.compact ? 0 : 140,
          cursor: 'pointer',
        }}
      >
        <option value="all">🌐 {t('chrome.platformSwitcher.all')}</option>
        {platforms.map((p) => {
          const statusSuffix =
            p.status === 'planned'
              ? t('chrome.platformSwitcher.plannedSuffix')
              : p.status === 'beta'
                ? ` · ${platformStatusText(p.status)}`
                : ''
          const countSuffix =
            typeof p.account_count === 'number' && p.account_count > 0
              ? ` (${p.account_count})`
              : ''
          return (
            <option key={p.platform_id} value={p.platform_id}>
              {p.icon} {platformDisplayName(p, lang)}
              {countSuffix}
              {statusSuffix}
            </option>
          )
        })}
      </select>
    </div>
  )
}
