// 全局账号切换器：侧栏顶部与移动端顶栏共用。
// 单账号只显示名称；多账号用下拉；没有账号时引导去账号页。

import { Link } from 'react-router-dom'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { t, useLang } from '../i18n'
import { Select } from './ui'
import type { Account } from '../types'

function accountName(a: Account): string {
  const name = a.label || a.account_id
  return a.enabled === false ? `${name} · ${t('acct.disabled')}` : name
}

export default function AccountSwitcher(props: { compact?: boolean }) {
  useLang()
  const { isAuthenticated } = useAuth()
  const { accounts, activeAccountId, loading, setActive } = useAccount()

  // 未登录时不显示托管账号切换器
  if (!isAuthenticated) return null

  if (!accounts.length) {
    if (loading) {
      return <div className="muted hint account-switch-hint">{t('acct.switch.loading')}</div>
    }
    return (
      <Link to="/user/accounts" className="account-switch-empty" title={t('acct.switch.none')}>
        {t('acct.switch.none')}
      </Link>
    )
  }

  if (accounts.length === 1) {
    const a = accounts[0]
    return (
      <div
        className="account-switch-single"
        title={`${a.label || a.account_id} · ${a.account_id}`}
      >
        <span className="account-switch-dot" aria-hidden />
        <span className="account-switch-name">{accountName(a)}</span>
        {props.compact && a.is_default ? (
          <span className="account-switch-tag">{t('acct.default')}</span>
        ) : null}
      </div>
    )
  }

  const options = accounts.map((a) => ({ value: a.account_id, label: accountName(a) }))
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
