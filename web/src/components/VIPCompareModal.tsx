import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../api'
import { useAuth } from '../AuthContext'
import { t, useLang } from '../i18n'
import { localizeVipDesc, localizeVipName } from '../lib/vipI18n'
import type { UserVIPProfile, VIPTierConfig } from '../types'
import { toast } from './Toast'

interface VIPCompareModalProps {
  isOpen: boolean
  onClose: () => void
  currentTier?: number
}

export default function VIPCompareModal({ isOpen, onClose, currentTier = 0 }: VIPCompareModalProps) {
  useLang()
  const { user } = useAuth()
  const [profile, setProfile] = useState<UserVIPProfile | null>(null)

  useEffect(() => {
    if (isOpen) {
      api
        .get<{ ok: boolean; vip: UserVIPProfile }>('/api/user/vip')
        .then((res) => {
          if (res && res.vip) setProfile(res.vip)
        })
        .catch(() => {})
    }
  }, [isOpen])

  if (!isOpen) return null

  const resolvedLevel = profile?.vip_level ?? user?.vip_level ?? currentTier
  const isAdmin = user?.role === 'admin' || profile?.role === 'admin' || resolvedLevel >= 99
  const effectiveTier = isAdmin ? 99 : resolvedLevel

  const tiers: VIPTierConfig[] = profile?.all_tiers
    ? [profile.all_tiers[0], profile.all_tiers[1], profile.all_tiers[2], profile.all_tiers[3]].filter(Boolean)
    : [
        {
          tier: 0,
          name: t('outb.vip.t0.name'),
          badge: t('outb.vip.t0.badge'),
          daily_quota: 20,
          max_accounts: 1,
          max_concurrency: 1,
          features: ['base_parse'],
          desc: t('outb.vip.t0.desc'),
        },
        {
          tier: 1,
          name: t('outb.vip.t1.name'),
          badge: t('outb.vip.t1.badge'),
          daily_quota: 200,
          max_accounts: 5,
          max_concurrency: 3,
          features: ['base_parse', 'batch_scrape', 'export_csv', 'live_danmaku'],
          desc: t('outb.vip.t1.desc'),
        },
        {
          tier: 2,
          name: t('outb.vip.t2.name'),
          badge: t('outb.vip.t2.badge'),
          daily_quota: 1000,
          max_accounts: 20,
          max_concurrency: 8,
          features: ['base_parse', 'batch_scrape', 'export_csv', 'live_danmaku', 'live_record', 'im_bot', 'ai_copywriting'],
          desc: t('outb.vip.t2.desc'),
        },
        {
          tier: 3,
          name: t('outb.vip.t3.name'),
          badge: t('outb.vip.t3.badge'),
          daily_quota: 10000,
          max_accounts: 100,
          max_concurrency: 20,
          features: ['*'],
          desc: t('outb.vip.t3.desc'),
        },
      ]

  return createPortal(
    <div
      style={{
        position: 'fixed',
        top: 0,
        left: 0,
        right: 0,
        bottom: 0,
        background: 'rgba(15, 23, 42, 0.65)',
        backdropFilter: 'blur(6px)',
        zIndex: 'var(--z-modal)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 20,
      }}
      onClick={onClose}
    >
      <div
        className="card"
        style={{
          width: '950px',
          maxWidth: '96vw',
          maxHeight: '92vh',
          display: 'flex',
          flexDirection: 'column',
          padding: 0,
          overflow: 'hidden',
          boxShadow: '0 20px 40px rgba(0,0,0,0.3)',
          border: '1px solid var(--line)',
          background: 'var(--bg2)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div
          style={{
            padding: '20px 24px',
            borderBottom: '1px solid var(--line)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            background: 'var(--bg3)',
          }}
        >
          <div>
            <h3 style={{ margin: 0, fontSize: 18, fontWeight: 700, display: 'flex', alignItems: 'center', gap: 8 }}>
              <span>💎</span> {t('outb.vip.title')}
            </h3>
            <p style={{ margin: '4px 0 0', fontSize: 13, color: 'var(--fg2)' }}>
              {t('outb.vip.subtitle')}
            </p>
          </div>
          <button
            onClick={onClose}
            style={{
              background: 'none',
              border: 'none',
              fontSize: 22,
              cursor: 'pointer',
              color: 'var(--fg2)',
            }}
          >
            ✕
          </button>
        </div>

        {/* Tiers Grid */}
        <div
          style={{
            flex: 1,
            overflowY: 'auto',
            padding: 24,
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
            gap: 16,
          }}
        >
          {tiers.map((tierItem) => {
            const isCurrent = !isAdmin && tierItem.tier === effectiveTier
            const isLower = !isAdmin && tierItem.tier < effectiveTier
            const isVip3 = tierItem.tier === 3

            return (
              <div
                key={tierItem.tier}
                style={{
                  borderRadius: 8,
                  border: isCurrent
                    ? '2px solid #3b82f6'
                    : isVip3
                    ? '1px solid #f59e0b'
                    : '1px solid var(--line)',
                  background: isCurrent
                    ? 'var(--bg3)'
                    : 'var(--bg2)',
                  padding: 20,
                  display: 'flex',
                  flexDirection: 'column',
                  position: 'relative',
                }}
              >
                {isCurrent && (
                  <div
                    style={{
                      position: 'absolute',
                      top: -10,
                      right: 12,
                      background: '#3b82f6',
                      color: '#fff',
                      fontSize: 10,
                      fontWeight: 700,
                      padding: '2px 8px',
                      borderRadius: 10,
                    }}
                  >
                    {t('outb.vip.currentBadge')}
                  </div>
                )}

                <div style={{ fontSize: 16, fontWeight: 800, marginBottom: 4 }}>
                  {localizeVipName(tierItem.tier, tierItem.name)}
                </div>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 16, minHeight: 36 }}>
                  {localizeVipDesc(tierItem.tier, tierItem.desc)}
                </div>

                <div
                  style={{
                    padding: '12px 10px',
                    borderRadius: 6,
                    background: 'var(--bg3)',
                    marginBottom: 16,
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 6,
                    fontSize: 12,
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span style={{ color: 'var(--fg2)' }}>{t('outb.vip.dailyQuota')}</span>
                    <strong style={{ color: tierItem.daily_quota === -1 ? '#10b981' : '#3b82f6' }}>
                      {tierItem.daily_quota === -1 ? t('outb.vip.unlimited') : t('outb.vip.perDay', { n: tierItem.daily_quota })}
                    </strong>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span style={{ color: 'var(--fg2)' }}>{t('outb.vip.maxAccounts')}</span>
                    <strong>{t('outb.vip.accountsUnit', { n: tierItem.max_accounts })}</strong>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span style={{ color: 'var(--fg2)' }}>{t('outb.vip.maxConcurrency')}</span>
                    <strong>{t('outb.vip.threadsUnit', { n: tierItem.max_concurrency })}</strong>
                  </div>
                </div>

                <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 8, color: 'var(--fg)' }}>
                  {t('outb.vip.featuresTitle')}
                </div>
                <ul
                  style={{
                    margin: 0,
                    paddingLeft: 16,
                    fontSize: 12,
                    color: 'var(--fg2)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 6,
                    flex: 1,
                  }}
                >
                  <li style={{ color: 'var(--fg)' }}>{t('outb.vip.featBase')}</li>
                  {tierItem.tier >= 1 ? (
                    <li style={{ color: '#10b981' }}>{t('outb.vip.featBatch')}</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>{t('outb.vip.featBatch')}</li>
                  )}
                  {tierItem.tier >= 1 ? (
                    <li style={{ color: '#10b981' }}>{t('outb.vip.featExport')}</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>{t('outb.vip.featExport')}</li>
                  )}
                  {tierItem.tier >= 1 ? (
                    <li style={{ color: '#10b981' }}>{t('outb.vip.featDanmaku')}</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>{t('outb.vip.featDanmaku')}</li>
                  )}
                  {tierItem.tier >= 2 ? (
                    <li style={{ color: '#8b5cf6' }}>{t('outb.vip.featRecordFull')}</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>{t('outb.vip.featRecord')}</li>
                  )}
                  {tierItem.tier >= 2 ? (
                    <li style={{ color: '#8b5cf6' }}>{t('outb.vip.featImFull')}</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>{t('outb.vip.featIm')}</li>
                  )}
                  {tierItem.tier >= 3 ? (
                    <li style={{ color: '#f59e0b', fontWeight: 700 }}>{t('outb.vip.featPriorityFull')}</li>
                  ) : (
                    <li style={{ color: '#94a3b8', textDecoration: 'line-through' }}>{t('outb.vip.featPriority')}</li>
                  )}
                </ul>

                <div style={{ marginTop: 20 }}>
                  {isAdmin ? (
                    <button
                      type="button"
                      disabled
                      className="btn btn-ghost"
                      style={{
                        width: '100%',
                        fontSize: 12,
                        padding: '7px 0',
                        fontWeight: 700,
                        color: '#8b5cf6',
                        background: 'rgba(139, 92, 246, 0.1)',
                        border: '1px solid rgba(139, 92, 246, 0.25)',
                        cursor: 'default',
                        opacity: 1,
                      }}
                    >
                      {t('outb.vip.adminAll')}
                    </button>
                  ) : isCurrent ? (
                    <button
                      type="button"
                      disabled
                      className="btn btn-ghost"
                      style={{
                        width: '100%',
                        fontSize: 12,
                        padding: '7px 0',
                        fontWeight: 700,
                        color: '#3b82f6',
                        background: 'rgba(59, 130, 246, 0.12)',
                        border: '1px solid rgba(59, 130, 246, 0.3)',
                        cursor: 'default',
                        opacity: 1,
                      }}
                    >
                      {t('outb.vip.activeTier')}
                    </button>
                  ) : isLower ? (
                    <button
                      type="button"
                      disabled
                      className="btn btn-ghost"
                      style={{
                        width: '100%',
                        fontSize: 12,
                        padding: '7px 0',
                        fontWeight: 600,
                        color: 'var(--fg3)',
                        background: 'var(--bg3)',
                        border: '1px solid var(--line)',
                        cursor: 'not-allowed',
                        opacity: 0.78,
                      }}
                    >
                      {t('outb.vip.higherTier')}
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() =>
                        toast.info(t('outb.vip.upgradeToast', { name: localizeVipName(tierItem.tier, tierItem.name) }), {
                          title: t('outb.vip.upgradeTitle'),
                        })
                      }
                      className="btn btn-primary"
                      style={{
                        width: '100%',
                        fontSize: 12,
                        padding: '7px 0',
                        fontWeight: 600,
                        background: isVip3 ? '#f59e0b' : undefined,
                        borderColor: isVip3 ? '#d97706' : undefined,
                      }}
                    >
                      {t('outb.vip.upgradeBtn')}
                    </button>
                  )}
                </div>
              </div>
            )
          })}
        </div>

        {/* Footer Note */}
        <div
          style={{
            padding: '14px 24px',
            borderTop: '1px solid var(--line)',
            background: 'var(--bg3)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            fontSize: 12,
            color: 'var(--fg2)',
          }}
        >
          <div>
            {t('outb.vip.footerNote')}
          </div>
          <button onClick={onClose} className="btn btn-secondary" style={{ padding: '4px 12px', fontSize: 12 }}>
            {t('outb.vip.gotIt')}
          </button>
        </div>
      </div>
    </div>,
    document.body
  )
}
