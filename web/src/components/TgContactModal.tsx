import { useState } from 'react'
import { safeExternalUrl } from '../lib/safeUrl'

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
  contactTg = '@suimigg',
  qrUrl = '/tg_suimigg_qr.jpg',
}: TgContactModalProps) {
  const [copied, setCopied] = useState<boolean>(false)

  if (!isOpen) return null

  const cleanHandle = contactTg.replace(/^@/, '').trim()
  const directLink = safeExternalUrl(`https://t.me/${encodeURIComponent(cleanHandle)}`)

  const handleCopy = () => {
    navigator.clipboard.writeText(contactTg)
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
        zIndex: 10001,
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
                联系站长 / 商务咨询
              </h3>
              <p style={{ margin: '2px 0 0', fontSize: 11, opacity: 0.85 }}>
                Telegram 专属客服 · 扫码直达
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
              <span style={{ color: 'var(--primary)', fontWeight: 700 }}>咨询商品：</span>
              <span style={{ fontWeight: 600 }}>{productTitle}</span>
            </div>
          )}

          {/* TG QR Code Card (Matches uploaded picture) */}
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
              src={qrUrl}
              alt="Telegram QR Code"
              style={{ width: '100%', height: 'auto', display: 'block' }}
            />
          </div>

          {/* Handle Name */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
            <span style={{ fontSize: 18, fontWeight: 900, color: 'var(--fg)', letterSpacing: 0.5 }}>
              Telegram: <strong style={{ color: '#0ea5e9' }}>{contactTg}</strong>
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
              {copied ? '✅ 已复制' : '📋 复制'}
            </button>
          </div>

          <p style={{ margin: '0 0 18px', fontSize: 12, color: 'var(--fg2)', lineHeight: 1.5 }}>
            支持打开手机 Telegram 扫码，或点击下方按钮直接唤起 Telegram 发送消息。
            <br />
            涵盖<strong>各种发货方式对接</strong>、<strong>自动发卡</strong>、<strong>人工专属交付</strong>与<strong>商务推广合作</strong>。
          </p>

          {/* Buttons */}
          <div style={{ display: 'flex', gap: 10, width: '100%' }}>
            <button
              type="button"
              className="btn"
              onClick={handleCopy}
              style={{ flex: 1, fontSize: 13, fontWeight: 600 }}
            >
              {copied ? '✅ 复制成功' : '📋 复制 TG 号'}
            </button>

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
              ✈️ 唤起 TG 沟通 ↗
            </a>
          </div>
        </div>
      </div>
    </div>
  )
}
