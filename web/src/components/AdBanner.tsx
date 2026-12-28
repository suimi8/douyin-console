import { useState, useEffect, useCallback } from 'react'
import { api } from '../api'
import { usePermissions } from '../hooks/usePermissions'
import { safeExternalUrl, safeHashRoute } from '../lib/safeUrl'
import { t, useLang } from '../i18n'
import { PROMOTE_TEXT_KEY, normalizePromoteKey } from '../i18n/accountOps'

/** Display-level mapping for known backend ad copy; unknown text passes through unchanged. */
function mapPromoteText(raw?: string | null): string | undefined {
  if (!raw) return undefined
  const key = PROMOTE_TEXT_KEY[normalizePromoteKey(raw)]
  return key ? t(key) : raw
}

export interface AdSlot {
  slot_id: string
  title: string
  subtitle?: string
  badge?: string
  image_url?: string
  link_url?: string
  button_text?: string
  enabled: number | boolean
  sort_order?: number
  updated_at?: number
}

interface AdBannerProps {
  slotId: string
  className?: string
  style?: React.CSSProperties
  compact?: boolean
  onOpenManage?: (slotId: string) => void
}

export default function AdBanner({
  slotId,
  className = '',
  style,
  compact = false,
  onOpenManage,
}: AdBannerProps) {
  useLang()
  const { isAdmin } = usePermissions()
  const [slot, setSlot] = useState<AdSlot | null>(null)
  const [loading, setLoading] = useState<boolean>(true)

  const fetchSlot = useCallback(async () => {
    try {
      setLoading(true)
      const res = await api.get<{ ok: boolean; slots?: AdSlot[]; slot?: AdSlot }>(`/api/ads/slots`)
      if (res && res.slots) {
        const found = res.slots.find((s) => s.slot_id === slotId)
        setSlot(found || null)
      }
    } catch {
      // Ignore network errors on public ads
    } finally {
      setLoading(false)
    }
  }, [slotId])

  useEffect(() => {
    fetchSlot()
    const handleRefresh = () => fetchSlot()
    window.addEventListener('ads:refresh', handleRefresh)
    return () => window.removeEventListener('ads:refresh', handleRefresh)
  }, [fetchSlot])

  const handleClick = () => {
    if (!slot?.link_url) return
    const hashTarget = safeHashRoute(slot.link_url)
    if (hashTarget) {
      // 站内 Hash 路由跳转
      window.location.hash = hashTarget
      return
    }
    const safeUrl = safeExternalUrl(slot.link_url)
    if (!safeUrl) return
    if (safeUrl.startsWith('/')) {
      // 站内相对路径跳转
      window.location.hash = `#${safeUrl}`
    } else {
      // 站外新窗口打开（已校验仅限 http/https）
      window.open(safeUrl, '_blank', 'noopener,noreferrer')
    }
  }

  const isEnabled = Boolean(slot && slot.enabled)

  // 普通用户且未启用时，完全不占位
  if (!isEnabled && !isAdmin && !loading) {
    return null
  }

  // 管理员查看未启用的空广告位占位符：仅当提供了 onOpenManage 回调时才渲染可操作的配置框，
  // 否则返回 null，避免在子功能页（如 LiveCartRanker）留下不可操作的虚线占位块。
  if ((!isEnabled || !slot) && isAdmin && !loading) {
    if (!onOpenManage) return null
    return (
      <div
        className={`ad-banner-placeholder ${className}`}
        style={{
          border: '1px dashed var(--line)',
          borderRadius: 12,
          padding: compact ? '10px 16px' : '20px 24px',
          background: 'rgba(59, 130, 246, 0.04)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 12,
          ...style,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <span style={{ fontSize: 18 }}>📢</span>
          <div>
            <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)' }}>
              {t('acctOps.adBanner.reservedSlot')} <code style={{ color: 'var(--primary)' }}>{slotId}</code>
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg2)' }}>
              {t('acctOps.adBanner.unconfiguredHint')}
            </div>
          </div>
        </div>
        {onOpenManage && (
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={() => onOpenManage(slotId)}
            style={{ flexShrink: 0, fontSize: 12, padding: '4px 12px' }}
          >
            {t('acctOps.adBanner.configSlotBtn')}
          </button>
        )}
      </div>
    )
  }

  if (!slot) return null

  const safeBgUrl = safeExternalUrl(slot.image_url)
  const hasSafeLink = Boolean(safeHashRoute(slot.link_url) || safeExternalUrl(slot.link_url))

  return (
    <div
      className={`ad-banner-card ${className}`}
      style={{
        position: 'relative',
        borderRadius: 14,
        overflow: 'hidden',
        boxShadow: '0 4px 20px -2px rgba(0, 0, 0, 0.08)',
        border: '1px solid var(--line)',
        background: safeBgUrl
          ? `linear-gradient(135deg, rgba(15, 23, 42, 0.88) 0%, rgba(30, 41, 59, 0.72) 100%), url(${JSON.stringify(safeBgUrl)}) center/cover no-repeat`
          : 'linear-gradient(135deg, #1e293b 0%, #0f172a 100%)',
        color: '#fff',
        padding: compact ? '14px 20px' : '24px 32px',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        flexWrap: 'wrap',
        gap: 16,
        transition: 'transform 0.2s ease, box-shadow 0.2s ease',
        ...style,
      }}
    >
      <div style={{ flex: '1 1 320px', minWidth: 260 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
          <span
            style={{
              padding: '2px 8px',
              borderRadius: 6,
              fontSize: 11,
              fontWeight: 800,
              background: 'linear-gradient(90deg, #f59e0b 0%, #ef4444 100%)',
              color: '#fff',
              letterSpacing: 0.5,
              textTransform: 'uppercase',
            }}
          >
            {mapPromoteText(slot.badge) || t('acctOps.adBanner.defaultBadge')}
          </span>
          <span style={{ fontSize: 11, opacity: 0.7 }}>{t('acctOps.adBanner.officialPick')}</span>
        </div>

        <h3
          style={{
            margin: 0,
            fontSize: compact ? 16 : 20,
            fontWeight: 800,
            color: '#ffffff',
            lineHeight: 1.3,
            textShadow: '0 1px 2px rgba(0,0,0,0.4)',
          }}
        >
          {mapPromoteText(slot.title)}
        </h3>

        {slot.subtitle && (
          <p
            style={{
              margin: '6px 0 0',
              fontSize: compact ? 12 : 13,
              color: 'rgba(255, 255, 255, 0.85)',
              lineHeight: 1.5,
              maxWidth: 720,
            }}
          >
            {mapPromoteText(slot.subtitle)}
          </p>
        )}
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexShrink: 0 }}>
        {hasSafeLink && (
          <button
            type="button"
            onClick={handleClick}
            style={{
              background: 'linear-gradient(135deg, #3b82f6 0%, #2563eb 100%)',
              color: '#ffffff',
              border: 'none',
              padding: compact ? '7px 16px' : '10px 22px',
              borderRadius: 8,
              fontSize: compact ? 12 : 14,
              fontWeight: 700,
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
              boxShadow: '0 4px 12px rgba(37, 99, 235, 0.35)',
              transition: 'all 0.15s ease',
            }}
            onMouseEnter={(e) => (e.currentTarget.style.transform = 'translateY(-1px)')}
            onMouseLeave={(e) => (e.currentTarget.style.transform = 'translateY(0)')}
          >
            {mapPromoteText(slot.button_text) || t('acctOps.adBanner.defaultCta')}
          </button>
        )}

        {isAdmin && onOpenManage && (
          <button
            type="button"
            onClick={() => onOpenManage(slotId)}
            style={{
              background: 'rgba(255, 255, 255, 0.15)',
              backdropFilter: 'blur(6px)',
              color: '#fff',
              border: '1px solid rgba(255, 255, 255, 0.3)',
              padding: compact ? '6px 12px' : '9px 16px',
              borderRadius: 8,
              fontSize: compact ? 11 : 12,
              fontWeight: 600,
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 4,
            }}
            title={t('acctOps.adBanner.adminConfigTitle')}
          >
            {t('acctOps.adBanner.configBtn')}
          </button>
        )}
      </div>
    </div>
  )
}
