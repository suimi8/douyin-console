// 全局账号切换器：侧栏顶部与移动端顶栏共用。
// 统一使用自定义下拉弹层，完整展示头像、昵称、认证/会员标签、UID/短号、个人简介(signature/desc)与粉丝/关注/获赞数据。

import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { platformDisplayName, usePlatform } from '../PlatformContext'
import { t, useLang, type Lang } from '../i18n'
import type { Account } from '../types'

function fmtStat(v?: number, lang: Lang = 'zh'): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return ''
  if (lang === 'en') {
    if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`
    if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K`
    return String(v)
  }
  if (v >= 10000) return `${(v / 10000).toFixed(1)}w`
  return String(v)
}

function getProfileBio(a: Account): string {
  const p = a.profile as (Account['profile'] & { desc?: string }) | undefined
  return String(p?.signature || p?.desc || '').trim()
}

function getProfileLikes(a: Account): number | undefined {
  const p = a.profile as
    | (Account['profile'] & { total_favorited?: number; likes_count?: number })
    | undefined
  if (typeof p?.favorited_count === 'number') return p.favorited_count
  if (typeof p?.total_favorited === 'number') return p.total_favorited
  if (typeof p?.likes_count === 'number') return p.likes_count
  return undefined
}

function getProfileShortId(a: Account): string {
  const p = a.profile as (Account['profile'] & { short_id?: string }) | undefined
  return String(p?.handle || p?.short_id || p?.uid || a.account_id).trim()
}

function accountDisplayName(a: Account): string {
  return (a.profile?.nickname || a.label || a.account_id).trim()
}

function AccountAvatar(props: {
  src?: string
  name: string
  size: number
  color: string
}) {
  const [failed, setFailed] = useState(false)
  const cleanSrc = (props.src || '').trim()
  useEffect(() => {
    setFailed(false)
  }, [cleanSrc])

  if (cleanSrc && !failed) {
    return (
      <img
        src={cleanSrc}
        alt={props.name}
        referrerPolicy="no-referrer"
        onError={() => setFailed(true)}
        style={{
          width: props.size,
          height: props.size,
          borderRadius: '50%',
          objectFit: 'cover',
          flexShrink: 0,
          border: '1px solid var(--line)',
          background: 'var(--bg3)',
        }}
      />
    )
  }
  const initial = (props.name || '?').slice(0, 1).toUpperCase()
  return (
    <span
      aria-hidden="true"
      style={{
        width: props.size,
        height: props.size,
        borderRadius: '50%',
        flexShrink: 0,
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        fontSize: Math.max(10, Math.round(props.size * 0.48)),
        fontWeight: 700,
        color: props.color,
        background: `color-mix(in srgb, ${props.color} 15%, var(--bg3))`,
        border: `1px solid color-mix(in srgb, ${props.color} 32%, var(--line))`,
      }}
    >
      {initial}
    </span>
  )
}

export default function AccountSwitcher(props: { compact?: boolean }) {
  const [lang] = useLang()
  const { isAuthenticated } = useAuth()
  const { activePlatform, activePlatformMeta, getPlatformMeta } = usePlatform()
  const { accounts, activeAccount, activeAccountId, loading, setActive } = useAccount()
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onPointerDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', onPointerDown)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  // 平台切换时关闭弹层
  useEffect(() => {
    setOpen(false)
  }, [activePlatform])

  // 未登录时不显示托管账号切换器
  if (!isAuthenticated) return null

  const metaFor = (p?: string) => getPlatformMeta(p || 'douyin')
  const targetAccountsPath =
    activePlatform && activePlatform !== 'all'
      ? `/user/accounts/${encodeURIComponent(activePlatform)}`
      : '/user/accounts'

  if (!accounts.length) {
    if (loading) {
      return <div className="muted hint account-switch-hint">{t('acct.switch.loading')}</div>
    }
    const emptyLabel =
      activePlatformMeta && activePlatform !== 'douyin'
        ? t('chrome.acct.platformEmpty', {
            icon: activePlatformMeta.icon,
            name: platformDisplayName(activePlatformMeta, lang),
          })
        : t('acct.switch.none')
    return (
      <Link to={targetAccountsPath} className="account-switch-empty" title={emptyLabel}>
        {emptyLabel}
      </Link>
    )
  }

  const current =
    activeAccount ||
    accounts.find((a) => a.account_id === activeAccountId) ||
    accounts[0]
  const curMeta = metaFor(current.platform)
  const curIcon = curMeta?.icon || '🎵'
  const curPlatName = platformDisplayName(curMeta, lang) || current.platform || 'douyin'
  const curColor = curMeta?.color || '#6366f1'
  const curName = accountDisplayName(current)
  const curShortId = getProfileShortId(current)
  const curBio = getProfileBio(current)
  const curFollowers = fmtStat(current.profile?.follower_count, lang)
  const curLikes = fmtStat(getProfileLikes(current), lang)
  const triggerTooltip = [
    `${curIcon} ${curName} (${curPlatName})`,
    curShortId ? `ID: ${curShortId}` : '',
    curFollowers ? t('chrome.acct.followersStat', { count: curFollowers }) : '',
    curLikes ? t('chrome.acct.likesStat', { count: curLikes }) : '',
    curBio ? t('chrome.acct.bioStat', { bio: curBio }) : '',
  ]
    .filter(Boolean)
    .join(' · ')

  return (
    <div
      ref={rootRef}
      style={{ position: 'relative', display: 'inline-flex', maxWidth: '100%' }}
    >
      <button
        type="button"
        className="account-switch-single"
        aria-label={t('nav.personal_accounts')}
        aria-haspopup="listbox"
        aria-expanded={open}
        title={triggerTooltip}
        onClick={() => setOpen((v) => !v)}
        style={{
          cursor: 'pointer',
          display: 'inline-flex',
          alignItems: 'center',
          gap: 7,
          padding: props.compact ? '4px 9px' : '5px 10px',
          borderRadius: 999,
          border: open ? '1px solid var(--accent, #6366f1)' : '1px solid var(--line)',
          background: 'var(--bg2)',
          color: 'var(--fg)',
          maxWidth: props.compact ? 210 : 260,
          transition: 'border-color 0.15s ease',
        }}
      >
        <AccountAvatar
          src={current.profile?.avatar_url}
          name={curName}
          size={20}
          color={curColor}
        />
        <span
          aria-hidden="true"
          style={{ fontSize: 12, lineHeight: 1, flexShrink: 0 }}
          title={curPlatName}
        >
          {curIcon}
        </span>
        <span
          className="account-switch-name"
          style={{
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap',
            fontWeight: 600,
            fontSize: 12.5,
          }}
        >
          {curName}
          {current.enabled === false ? ` · ${t('acct.disabled')}` : ''}
        </span>
        {!props.compact && curFollowers && (
          <span
            style={{
              fontSize: 10.5,
              color: 'var(--fg3)',
              whiteSpace: 'nowrap',
              flexShrink: 0,
            }}
          >
            {t('chrome.acct.followersCompact', { count: curFollowers })}
          </span>
        )}
        <span
          aria-hidden="true"
          style={{
            fontSize: 10,
            color: 'var(--fg3)',
            marginLeft: 'auto',
            flexShrink: 0,
          }}
        >
          {open ? '▴' : '▾'}
        </span>
      </button>

      {open && (
        <div
          role="listbox"
          aria-label={t('nav.personal_accounts')}
          style={{
            position: 'absolute',
            top: 'calc(100% + 6px)',
            ...(props.compact ? { right: 0 } : { left: 0 }),
            width: 'min(340px, calc(100vw - 24px))',
            maxHeight: 'min(420px, calc(100dvh - 100px))',
            overflowY: 'auto',
            background: 'var(--bg1, var(--bg2))',
            border: '1px solid var(--line-strong, var(--line))',
            borderRadius: 12,
            boxShadow: '0 14px 36px rgba(15, 23, 42, 0.24)',
            zIndex: 1300,
            padding: 8,
            display: 'flex',
            flexDirection: 'column',
            gap: 6,
          }}
        >
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              flexWrap: 'wrap',
              gap: 8,
              overflowWrap: 'anywhere',
              padding: '4px 6px 6px',
              borderBottom: '1px solid var(--line)',
              fontSize: 11.5,
              color: 'var(--fg3)',
            }}
          >
            <span>
              {activePlatform === 'all'
                ? t('chrome.acct.allHeader', { count: accounts.length })
                : t('chrome.acct.platformHeader', {
                    icon: activePlatformMeta?.icon || '',
                    name: platformDisplayName(activePlatformMeta, lang) || activePlatform,
                    count: accounts.length,
                  })}
            </span>
            <Link
              to={targetAccountsPath}
              onClick={() => setOpen(false)}
              style={{
                color: 'var(--accent, #6366f1)',
                fontWeight: 600,
                textDecoration: 'none',
                fontSize: 11.5,
              }}
            >
              {t('chrome.acct.manageLink')}
            </Link>
          </div>

          {accounts.map((a) => {
            const pMeta = metaFor(a.platform)
            const pIcon = pMeta?.icon || '🎵'
            const pName = platformDisplayName(pMeta, lang) || a.platform || 'douyin'
            const pColor = pMeta?.color || '#6366f1'
            const name = accountDisplayName(a)
            const shortId = getProfileShortId(a)
            const bio = getProfileBio(a)
            const followers = fmtStat(a.profile?.follower_count, lang)
            const following = fmtStat(a.profile?.following_count, lang)
            const likes = fmtStat(getProfileLikes(a), lang)
            const isSelected = a.account_id === current.account_id
            const vipLabel = (a.profile?.vip_label || '').trim()

            return (
              <button
                key={a.account_id}
                type="button"
                role="option"
                aria-selected={isSelected}
                onClick={() => {
                  if (a.account_id !== activeAccountId) {
                    setActive(a.account_id)
                  }
                  setOpen(false)
                }}
                style={{
                  width: '100%',
                  textAlign: 'left',
                  padding: '9px 10px',
                  borderRadius: 10,
                  border: isSelected
                    ? `1.5px solid ${pColor}`
                    : '1px solid var(--line)',
                  background: isSelected
                    ? `color-mix(in srgb, ${pColor} 9%, var(--bg2))`
                    : 'var(--bg2)',
                  color: 'var(--fg)',
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'flex-start',
                  gap: 10,
                  opacity: a.enabled === false ? 0.65 : 1,
                }}
              >
                <AccountAvatar
                  src={a.profile?.avatar_url}
                  name={name}
                  size={34}
                  color={pColor}
                />
                <div style={{ minWidth: 0, flex: 1, display: 'flex', flexDirection: 'column', gap: 3 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' }}>
                    <span
                      style={{
                        fontWeight: 700,
                        fontSize: 13,
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                        maxWidth: 150,
                      }}
                      title={name}
                    >
                      {name}
                    </span>
                    <span
                      style={{
                        fontSize: 10.5,
                        padding: '1px 6px',
                        borderRadius: 999,
                        color: pColor,
                        background: `color-mix(in srgb, ${pColor} 12%, transparent)`,
                        border: `1px solid color-mix(in srgb, ${pColor} 28%, var(--line))`,
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {pIcon} {pName}
                    </span>
                    {vipLabel && (
                      <span
                        style={{
                          fontSize: 10,
                          padding: '1px 6px',
                          borderRadius: 999,
                          background: 'rgba(59, 130, 246, 0.14)',
                          color: '#2563eb',
                          fontWeight: 600,
                          whiteSpace: 'nowrap',
                        }}
                      >
                        ✓ {vipLabel}
                      </span>
                    )}
                    {a.is_default && (
                      <span
                        style={{
                          fontSize: 10,
                          padding: '1px 6px',
                          borderRadius: 999,
                          background: 'var(--bg3)',
                          color: 'var(--fg2)',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {t('acct.default')}
                      </span>
                    )}
                    {a.enabled === false && (
                      <span
                        style={{
                          fontSize: 10,
                          padding: '1px 6px',
                          borderRadius: 999,
                          background: 'rgba(239, 68, 68, 0.14)',
                          color: '#ef4444',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {t('acct.disabled')}
                      </span>
                    )}
                    {isSelected && (
                      <span
                        style={{
                          marginLeft: 'auto',
                          fontSize: 12,
                          fontWeight: 700,
                          color: pColor,
                        }}
                      >
                        ✓
                      </span>
                    )}
                  </div>

                  <div
                    style={{
                      fontSize: 11,
                      color: 'var(--fg3)',
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                    }}
                    title={a.profile?.uid || a.account_id}
                  >
                    ID: {shortId}
                    {a.profile?.ip_location ? ` · 📍 ${a.profile.ip_location}` : ''}
                  </div>

                  {bio && (
                    <div
                      title={bio}
                      style={{
                        fontSize: 11.5,
                        color: 'var(--fg2)',
                        lineHeight: 1.4,
                        display: '-webkit-box',
                        WebkitLineClamp: 2,
                        WebkitBoxOrient: 'vertical',
                        overflow: 'hidden',
                        wordBreak: 'break-word',
                      }}
                    >
                      {bio}
                    </div>
                  )}

                  {(followers || following || likes) && (
                    <div
                      style={{
                        display: 'flex',
                        gap: 10,
                        flexWrap: 'wrap',
                        fontSize: 11,
                        color: 'var(--fg2)',
                        marginTop: 2,
                      }}
                    >
                      {followers && (
                        <span>
                          {t('chrome.acct.followersLabel')} <strong style={{ color: 'var(--fg)' }}>{followers}</strong>
                        </span>
                      )}
                      {following && (
                        <span>
                          {t('chrome.acct.followingLabel')} <strong style={{ color: 'var(--fg)' }}>{following}</strong>
                        </span>
                      )}
                      {likes && (
                        <span>
                          {t('chrome.acct.likesLabel')} <strong style={{ color: 'var(--fg)' }}>{likes}</strong>
                        </span>
                      )}
                    </div>
                  )}
                </div>
              </button>
            )
          })}

          <div
            style={{
              paddingTop: 6,
              borderTop: '1px solid var(--line)',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              fontSize: 11.5,
            }}
          >
            <span className="muted">{t('chrome.acct.isolationHint')}</span>
            <Link
              to={targetAccountsPath}
              onClick={() => setOpen(false)}
              style={{
                color: 'var(--accent, #6366f1)',
                fontWeight: 600,
                textDecoration: 'none',
              }}
            >
              {t('chrome.acct.bindOrCheck')}
            </Link>
          </div>
        </div>
      )}
    </div>
  )
}
