import { useState } from 'react'
import { safeExternalUrl } from '../lib/safeUrl'
import { t, useLang } from '../i18n'

interface TgContactModalProps {
  isOpen: boolean
  onClose: () => void
  productTitle?: string
  contactTg?: string
  qrUrl?: string
}

export default function TgContactModal({
  isOpen,
  onClose,
  productTitle,
  contactTg = '',
  qrUrl = '',
}: TgContactModalProps) {
  useLang()
  const [copied, setCopied] = useState<boolean>(false)
  const [qrBroken, setQrBroken] = useState<boolean>(false)

  if (!isOpen) return null

  const normalizedContact = contactTg.trim()
  const cleanHandle = normalizedContact.replace(/^@/, '').trim()
  const directLink = cleanHandle
    ? safeExternalUrl(`https://t.me/${encodeURIComponent(cleanHandle)}`)
    : undefined
  const safeQrUrl = safeExternalUrl(qrUrl)

  const handleCopy = () => {
    if (!normalizedContact) return
    void navigator.clipboard?.writeText(normalizedContact)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  return (
    <div
      style={{
        position: 'fixed',
        top: 0,
        left: 0,
        right: 0,
        bottom: 0,
        background: 'rgba(0, 0, 0, 0.72)',
        backdropFilter: 'blur(6px)',
        zIndex: 'var(--z-modal)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 16,
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div
        className="card"
        style={{
          width: '100%',
          maxWidth: 420,
          borderRadius: 24,
          overflow: 'hidden',
          background: 'var(--bg)',
          boxShadow: '0 25px 60px -12px rgba(0, 0, 0, 0.45)',
          border: '1px solid var(--line)',
          display: 'flex',
          flexDirection: 'column',
          textAlign: 'center',
        }}
      >
        {/* Header with Telegram Branding Gradient */}
        <div
          style={{
            padding: '18px 24px',
            background: 'linear-gradient(135deg, #0284c7 0%, #0369a1 100%)',
            color: '#fff',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span style={{ fontSize: 24 }}>✈️</span>
            <div style={{ textAlign: 'left' }}>
              <h3 style={{ margin: 0, fontSize: 16, fontWeight: 800, color: '#fff' }}>
                {t('acctOps.tg.title')}
              </h3>
              <p style={{ margin: '2px 0 0', fontSize: 11, opacity: 0.85 }}>
                {t('acctOps.tg.subtitle')}
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            style={{
              background: 'rgba(255, 255, 255, 0.2)',
              border: 'none',
              borderRadius: 8,
              color: '#fff',
              fontSize: 16,
              width: 28,
              height: 28,
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            ✕
          </button>
        </div>

        {/* Content Body */}
        <div style={{ padding: '20px 24px', display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
          {productTitle && (
            <div
              style={{
                width: '100%',
                background: 'var(--bg2)',
                padding: '8px 12px',
                borderRadius: 10,
                fontSize: 12,
                color: 'var(--fg)',
                marginBottom: 16,
                border: '1px solid var(--line)',
                textAlign: 'left',
              }}
            >
              <span style={{ color: 'var(--primary)', fontWeight: 700 }}>{t('acctOps.tg.productLabel')}</span>
              <span style={{ fontWeight: 600 }}>{productTitle}</span>
            </div>
          )}

          {/* 客服二维码（未配置或加载失败时优雅降级为文字提示） */}
          {safeQrUrl && !qrBroken ? (
            <div
              style={{
                width: 220,
                borderRadius: 18,
                overflow: 'hidden',
                boxShadow: '0 8px 24px rgba(0, 0, 0, 0.15)',
                border: '2px solid rgba(14, 165, 233, 0.3)',
                marginBottom: 16,
                background: '#fff',
              }}
            >
              <img
                src={safeQrUrl}
                alt={t('acctOps.tg.qrAlt')}
                onError={() => setQrBroken(true)}
                style={{ width: '100%', height: 'auto', display: 'block' }}
              />
            </div>
          ) : (
            <div
              style={{
                width: '100%',
                borderRadius: 14,
                padding: '18px 16px',
                border: '1px dashed var(--line)',
                background: 'var(--bg2)',
                marginBottom: 16,
                fontSize: 13,
                color: 'var(--fg2)',
              }}
            >
              {t('acctOps.tg.channelTitle')}
              <div style={{ fontSize: 12, marginTop: 6, color: 'var(--fg3)' }}>
                {normalizedContact
                  ? t('acctOps.tg.copyOrClickHint')
                  : t('acctOps.tg.askAdminHint')}
              </div>
            </div>
          )}

          {/* 客服账号 */}
          {normalizedContact && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
              <span style={{ fontSize: 18, fontWeight: 900, color: 'var(--fg)', letterSpacing: 0.5 }}>
                {t('acctOps.tg.supportLabel')} <strong style={{ color: '#0ea5e9' }}>{normalizedContact}</strong>
              </span>
              <button
                type="button"
                className="btn btn-sm"
                onClick={handleCopy}
                style={{
                  fontSize: 11,
                  padding: '3px 8px',
                  borderRadius: 6,
                  fontWeight: 600,
                }}
              >
                {copied ? t('acctOps.tg.copiedShort') : t('acctOps.tg.copyShort')}
              </button>
            </div>
          )}

          <p style={{ margin: '0 0 18px', fontSize: 12, color: 'var(--fg2)', lineHeight: 1.5 }}>
            {t('acctOps.tg.enterpriseHint')}
          </p>

          {/* Buttons */}
          <div style={{ display: 'flex', gap: 10, width: '100%' }}>
            {normalizedContact && (
              <button
                type="button"
                className="btn"
                onClick={handleCopy}
                style={{ flex: 1, fontSize: 13, fontWeight: 600 }}
              >
                {copied ? t('acctOps.tg.copiedBtn') : t('acctOps.tg.copyHandleBtn')}
              </button>
            )}

            {directLink ? (
              <a
                href={directLink}
                target="_blank"
                rel="noopener noreferrer"
                className="btn btn-primary"
                style={{
                  flex: 1.2,
                  fontSize: 13,
                  fontWeight: 700,
                  textDecoration: 'none',
                  background: 'linear-gradient(135deg, #0ea5e9 0%, #0284c7 100%)',
                  borderColor: '#0284c7',
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 6,
                }}
              >
                {t('acctOps.tg.contactBtn')}
              </a>
            ) : (
              <button
                type="button"
                className="btn btn-primary"
                onClick={onClose}
                style={{ flex: 1, fontSize: 13, fontWeight: 700 }}
              >
                {t('acctOps.tg.gotIt')}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
