// 顶栏多平台切换器：在「全部聚合」与各已注册平台（抖音 / 小红书 / B站 / 快手 / 视频号...）间切换。

import { useAuth } from '../AuthContext'
import { usePlatform } from '../PlatformContext'

export default function PlatformSwitcher(props: { compact?: boolean }) {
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
      title="切换当前聚合平台作用域（账号池、业务模块与平台专属插件同步切换）"
    >
      <span style={{ fontSize: 13 }} aria-hidden>
        {activePlatform === 'all' ? '🌐' : activePlatformMeta?.icon || '🎵'}
      </span>
      <select
        aria-label="选择聚合平台"
        className="input"
        value={activePlatform}
        onChange={(e) => setActivePlatform(e.target.value)}
        style={{
          height: props.compact ? 30 : 34,
          padding: '0 24px 0 8px',
          fontSize: 12.5,
          fontWeight: 600,
          borderRadius: 8,
          minWidth: props.compact ? 112 : 140,
          cursor: 'pointer',
        }}
      >
        <option value="all">🌐 全部平台聚合</option>
        {platforms.map((p) => {
          const statusSuffix = p.status === 'planned' ? ' · 扩展槽' : p.status === 'beta' ? ' · Beta' : ''
          const countSuffix =
            typeof p.account_count === 'number' && p.account_count > 0
              ? ` (${p.account_count})`
              : ''
          return (
            <option key={p.platform_id} value={p.platform_id}>
              {p.icon} {p.name}
              {countSuffix}
              {statusSuffix}
            </option>
          )
        })}
      </select>
    </div>
  )
}
