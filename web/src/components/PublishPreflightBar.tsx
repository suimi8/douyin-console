import { useState, type ReactNode } from 'react'
import { Badge, Button } from './ui'
import { t, useLang } from '../i18n'

export interface PreflightCheck {
  id: string
  label: string
  status: 'ok' | 'warn' | 'fail'
  detail: string
  fixLabel?: string
  onFix?: () => void
}

export function PublishPreflightBar(props: {
  title?: string
  checks: PreflightCheck[]
}) {
  useLang()
  const { title = t('pubHub.preflight.defaultTitle'), checks } = props
  const failCount = checks.filter((c) => c.status === 'fail').length
  const warnCount = checks.filter((c) => c.status === 'warn').length
  const allGreen = failCount === 0 && warnCount === 0

  return (
    <div
      style={{
        padding: '12px 14px',
        borderRadius: 12,
        border: `1px solid ${
          failCount > 0
            ? 'color-mix(in srgb, var(--bad, #ef4444) 38%, var(--line))'
            : warnCount > 0
              ? 'color-mix(in srgb, var(--warn, #f59e0b) 38%, var(--line))'
              : 'color-mix(in srgb, var(--ok, #10b981) 38%, var(--line))'
        }`,
        background:
          failCount > 0
            ? 'color-mix(in srgb, var(--bad, #ef4444) 5%, var(--bg2))'
            : warnCount > 0
              ? 'color-mix(in srgb, var(--warn, #f59e0b) 5%, var(--bg2))'
              : 'color-mix(in srgb, var(--ok, #10b981) 5%, var(--bg2))',
        display: 'flex',
        flexDirection: 'column',
        gap: 10,
      }}
      role="status"
      aria-label={title}
    >
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, fontWeight: 700, color: 'var(--fg)' }}>
          <span aria-hidden="true">{failCount > 0 ? '🛑' : warnCount > 0 ? '⚡' : '✅'}</span>
          <span>{title}</span>
          <Badge tone={failCount > 0 ? 'bad' : warnCount > 0 ? 'warn' : 'ok'}>
            {allGreen
              ? t('pubHub.preflight.allGreen')
              : failCount > 0
                ? t('pubHub.preflight.failCount', { n: failCount })
                : t('pubHub.preflight.warnCount', { n: warnCount })}
          </Badge>
        </div>
      </div>

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))',
          gap: 8,
        }}
      >
        {checks.map((c) => {
          const icon = c.status === 'ok' ? '✓' : c.status === 'warn' ? '!' : '✕'
          const color =
            c.status === 'ok'
              ? 'var(--ok, #10b981)'
              : c.status === 'warn'
                ? 'var(--warn, #f59e0b)'
                : 'var(--bad, #ef4444)'
          return (
            <div
              key={c.id}
              style={{
                padding: '7px 10px',
                borderRadius: 8,
                background: 'var(--bg)',
                border: '1px solid var(--line)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 8,
              }}
            >
              <div style={{ minWidth: 0 }}>
                <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg)', display: 'flex', alignItems: 'center', gap: 5 }}>
                  <span style={{ color, fontWeight: 800 }}>{icon}</span>
                  <span>{c.label}</span>
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={c.detail}>
                  {c.detail}
                </div>
              </div>
              {c.status !== 'ok' && c.onFix && (
                <Button size="sm" kind="ghost" onClick={c.onFix}>
                  {c.fixLabel || t('pubHub.preflight.fix')}
                </Button>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

export function AccountPersonaChip(props: {
  nickname?: string | null
  desc?: string | null
  onApply: (personaText: string) => void
}) {
  useLang()
  const nick = (props.nickname || '').trim()
  const bio = (props.desc || '').trim()
  if (!nick && !bio) return null

  const personaText = bio
    ? t('pubHub.preflight.personaWithBio', { nick: nick || t('pubHub.preflight.currentAccount'), bio: bio.slice(0, 140) })
    : t('pubHub.preflight.personaNickOnly', { nick })

  return (
    <button
      type="button"
      onClick={() => props.onApply(personaText)}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: 5,
        padding: '3px 9px',
        borderRadius: 999,
        border: '1px solid color-mix(in srgb, var(--accent, #6366f1) 36%, var(--line))',
        background: 'color-mix(in srgb, var(--accent, #6366f1) 9%, var(--bg))',
        color: 'var(--accent, #6366f1)',
        fontSize: 11.5,
        fontWeight: 600,
        cursor: 'pointer',
      }}
      title={bio ? t('pubHub.preflight.applyBioTitle', { bio }) : t('pubHub.preflight.applyNickTitle', { nick })}
    >
      <span>{t('pubHub.preflight.applyPersonaBtn')}</span>
      {bio ? <span style={{ opacity: 0.75, fontWeight: 400 }}>({nick || t('pubHub.preflight.hasBio')})</span> : null}
    </button>
  )
}

export function AdvancedFold(props: {
  title: string
  summary?: string
  defaultOpen?: boolean
  children: ReactNode
}) {
  useLang()
  const [open, setOpen] = useState(Boolean(props.defaultOpen))
  return (
    <div
      style={{
        borderRadius: 10,
        border: '1px solid var(--line)',
        background: 'var(--bg2)',
        overflow: 'hidden',
      }}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        style={{
          width: '100%',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 10,
          padding: '9px 12px',
          border: 'none',
          background: 'transparent',
          color: 'var(--fg)',
          cursor: 'pointer',
          fontSize: 12.5,
          fontWeight: 600,
          textAlign: 'left',
        }}
      >
        <span style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0, flexWrap: 'wrap' }}>
          <span>⚙️ {props.title}</span>
          {!open && props.summary ? (
            <span style={{ fontSize: 11.5, fontWeight: 400, color: 'var(--fg3)' }}>
              · {props.summary}
            </span>
          ) : null}
        </span>
        <span style={{ fontSize: 11.5, color: 'var(--fg3)', whiteSpace: 'nowrap' }}>
          {open ? t('pubHub.preflight.collapse') : t('pubHub.preflight.expand')}
        </span>
      </button>
      {open && (
        <div style={{ padding: '10px 12px 12px', borderTop: '1px solid var(--line)' }}>
          {props.children}
        </div>
      )}
    </div>
  )
}
