// 全局账号切换器：侧栏顶部与移动端顶栏共用。
// 单账号只显示名称；多账号用下拉；没有账号时引导去账号页。

import { Link } from 'react-router-dom'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { usePlatform } from '../PlatformContext'
import { t, useLang } from '../i18n'
import { Select } from './ui'
import type { Account } from '../types'

function accountName(a: Account, showPlatformIcon: boolean, iconFor: (p?: string) => string): string {
  const nick = (a.profile?.nickname || '').trim()
  const base = nick || a.label || a.account_id
  const prefix = showPlatformIcon ? `${iconFor(a.platform)} ` : ''
  return a.enabled === false ? `${prefix}${base} · ${t('acct.disabled')}` : `${prefix}${base}`
}

export default function AccountSwitcher(props: { compact?: boolean }) {
  useLang()
  const { isAuthenticated } = useAuth()
  const { activePlatform, activePlatformMeta, getPlatformMeta } = usePlatform()
  const { accounts, activeAccountId, loading, setActive } = useAccount()

  // 未登录时不显示托管账号切换器
  if (!isAuthenticated) return null

  const iconFor = (p?: string) => getPlatformMeta(p || 'douyin')?.icon || '🎵'
  const showPlatIcon = activePlatform === 'all'

  if (!accounts.length) {
    if (loading) {
      return <div className="muted hint account-switch-hint">{t('acct.switch.loading')}</div>
    }
    const emptyLabel =
      activePlatformMeta && activePlatform !== 'douyin'
        ? `${activePlatformMeta.icon} ${activePlatformMeta.name}暂无账号`
        : t('acct.switch.none')
    const targetAccountsPath =
      activePlatform && activePlatform !== 'all'
        ? `/user/accounts/${encodeURIComponent(activePlatform)}`
        : '/user/accounts'
    return (
      <Link to={targetAccountsPath} className="account-switch-empty" title={emptyLabel}>
        {emptyLabel}
      </Link>
    )
  }

  if (accounts.length === 1) {
    const a = accounts[0]
    const avatar = (a.profile?.avatar_url || '').trim()
    const displayName = (a.profile?.nickname || a.label || a.account_id).trim()
    const handleText = a.profile?.handle ? ` · ${a.profile.handle}` : ''
    return (
      <div
        className="account-switch-single"
        title={`${displayName}${handleText} · ${a.account_id} (${a.platform || 'douyin'})`}
      >
        {avatar ? (
          <img
            src={avatar}
            alt={displayName}
            referrerPolicy="no-referrer"
            style={{
              width: 18,
              height: 18,
              borderRadius: '50%',
              objectFit: 'cover',
              flexShrink: 0,
              border: '1px solid var(--line)',
            }}
          />
        ) : (
          <span className="account-switch-dot" aria-hidden />
        )}
        <span className="account-switch-name">{accountName(a, showPlatIcon, iconFor)}</span>
        {props.compact && a.is_default ? (
          <span className="account-switch-tag">{t('acct.default')}</span>
        ) : null}
      </div>
    )
  }

  const options = accounts.map((a) => ({
    value: a.account_id,
    label: accountName(a, showPlatIcon, iconFor),
  }))
  if (!accounts.some((a) => a.account_id === activeAccountId)) {
    options.unshift({ value: '', label: t('acct.switch.pick') })
  }

  return (
    <Select
      value={accounts.some((a) => a.account_id === activeAccountId) ? activeAccountId : ''}
      onChange={(v) => setActive(v)}
      options={options}
      disabled={loading && !accounts.length}
    />
  )
}
