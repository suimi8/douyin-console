import { useState } from 'react'
import { api, assertOk, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import { toast } from './Toast'
import { Badge, Button, Card, Empty, ErrorBox, Input, Stack, fmtTime } from './ui'
import { HelpTipPopover } from './HelpTip'
import { t, useLang } from '../i18n'

export interface PatItem {
  token_id: string
  name: string
  scopes?: string[]
  expires_at?: number | string | null
  last_used_at?: number | string | null
  revoked_at?: number | string | null
  created_at?: number | string | null
  active?: boolean
}

interface PatListResp {
  ok?: boolean
  items?: PatItem[]
  valid_scopes?: string[]
}

interface CreatedPatPayload {
  token?: string
  token_id?: string
  name?: string
  scopes?: string[]
  expires_at?: number | string | null
}

interface CreatePatResp extends CreatedPatPayload {
  ok?: boolean
  pat?: CreatedPatPayload
}

const SCOPE_OPTIONS: { id: string; label: string; descKey: string }[] = [
  { id: 'read:insights', label: 'read:insights', descKey: 'maitian.pat.scope.read_insights' },
  { id: 'media:write', label: 'media:write', descKey: 'maitian.pat.scope.media_write' },
  { id: 'publish:plan', label: 'publish:plan', descKey: 'maitian.pat.scope.publish_plan' },
  { id: 'publish:submit', label: 'publish:submit', descKey: 'maitian.pat.scope.publish_submit' },
  { id: 'ai:gen', label: 'ai:gen', descKey: 'maitian.pat.scope.ai_gen' },
  { id: 'doctor:run', label: 'doctor:run', descKey: 'maitian.pat.scope.doctor_run' },
]

function isExpired(expiresAt?: number | string | null): boolean {
  if (!expiresAt) return false
  const n = typeof expiresAt === 'number' ? expiresAt : Number(expiresAt)
  if (Number.isFinite(n) && n > 0) {
    const ms = n < 1e12 ? n * 1000 : n
    return Date.now() > ms
  }
  const d = new Date(String(expiresAt))
  return !Number.isNaN(d.getTime()) && Date.now() > d.getTime()
}

export default function ScopedPatCard() {
  useLang()
  const { user } = useAuth()
  const isLoggedIn = Boolean(user)

  const [name, setName] = useState('')
  const [expiresDays, setExpiresDays] = useState('30')
  const [selectedScopes, setSelectedScopes] = useState<string[]>(['read:insights'])
  const [creating, setCreating] = useState(false)
  const [revokingId, setRevokingId] = useState('')
  const [actionErr, setActionErr] = useState<unknown>(null)
  const [onceToken, setOnceToken] = useState<{
    token: string
    token_id: string
    name: string
    scopes: string[]
    expires_at?: number | string | null
  } | null>(null)

  const patsQ = useQuery(
    () => api.get<PatListResp>('/api/auth/pats'),
    [user?.id],
    { enabled: isLoggedIn },
  )

  const items = Array.isArray(patsQ.data?.items) ? patsQ.data!.items : []

  const toggleScope = (scopeId: string) => {
    setSelectedScopes((prev) =>
      prev.includes(scopeId) ? prev.filter((x) => x !== scopeId) : [...prev, scopeId],
    )
  }

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    const cleanName = name.trim()
    if (!cleanName) {
      toast.warn(t('maitian.pat.warn.name_required'))
      return
    }
    if (selectedScopes.length === 0) {
      toast.warn(t('maitian.pat.warn.scope_required'))
      return
    }
    const parsedDays = Math.max(1, Math.min(365, Math.floor(Number(expiresDays) || 30)))
    setCreating(true)
    setActionErr(null)
    try {
      const r = assertOk(
        await api.post<CreatePatResp>('/api/auth/pats', {
          name: cleanName,
          scopes: selectedScopes,
          expires_days: parsedDays,
        }),
        t('maitian.pat.op.create'),
      )
      const payload = r.pat ?? r
      const rawToken = String(payload.token || '')
      if (rawToken) {
        setOnceToken({
          token: rawToken,
          token_id: String(payload.token_id || ''),
          name: String(payload.name || cleanName),
          scopes: Array.isArray(payload.scopes) ? payload.scopes : selectedScopes,
          expires_at: payload.expires_at ?? null,
        })
      }
      setName('')
      toast.success(t('maitian.pat.toast.created'))
      patsQ.reload()
    } catch (err) {
      setActionErr(err)
    } finally {
      setCreating(false)
    }
  }

  const handleCopyToken = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      toast.success(t('maitian.pat.toast.copied'))
    } catch {
      toast.warn(t('maitian.pat.toast.copy_fail'))
    }
  }

  const handleRevoke = async (tokenId: string) => {
    setRevokingId(tokenId)
    setActionErr(null)
    try {
      assertOk(await api.del(`/api/auth/pats/${encodeURIComponent(tokenId)}`), t('maitian.pat.op.revoke'))
      if (onceToken?.token_id === tokenId) setOnceToken(null)
      toast.success(t('maitian.pat.toast.revoked', { id: tokenId }))
      patsQ.reload()
    } catch (err) {
      setActionErr(err)
    } finally {
      setRevokingId('')
    }
  }

  return (
    <Card
      title={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          <span>{t('maitian.pat.title')}</span>
          <Badge tone="info">{t('maitian.pat.active_count', { n: items.filter((it) => !it.revoked_at && !isExpired(it.expires_at)).length })}</Badge>
          <HelpTipPopover
            size="sm"
            title={t('maitian.pat.help_title')}
            content={t('maitian.pat.help_content')}
          />
        </span>
      }
      actions={
        <Button size="sm" kind="ghost" onClick={() => patsQ.reload()}>
          {t('maitian.pat.btn_refresh')}
        </Button>
      }
    >
      <Stack gap={14}>
        {patsQ.error && <ErrorBox error={patsQ.error} />}
        {actionErr ? <ErrorBox error={actionErr} /> : null}

        {onceToken && (
          <div
            style={{
              padding: '12px 14px',
              borderRadius: 10,
              border: '1px solid color-mix(in srgb, var(--warn, #f59e0b) 50%, var(--line))',
              background: 'color-mix(in srgb, var(--warn, #f59e0b) 10%, var(--bg2))',
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
            }}
          >
            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
              <strong style={{ fontSize: 13 }}>
                {t('maitian.pat.once_warn', { name: onceToken.name })}
              </strong>
              <Button size="sm" kind="ghost" onClick={() => setOnceToken(null)}>
                {t('maitian.pat.btn_dismiss')}
              </Button>
            </div>
            <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
              <code
                className="mono"
                style={{
                  flex: '1 1 280px',
                  padding: '8px 10px',
                  borderRadius: 6,
                  background: 'var(--bg)',
                  border: '1px solid var(--line)',
                  fontSize: 12,
                  wordBreak: 'break-all',
                  userSelect: 'all',
                }}
              >
                {onceToken.token}
              </code>
              <Button size="sm" kind="primary" onClick={() => void handleCopyToken(onceToken.token)}>
                {t('maitian.pat.btn_copy')}
              </Button>
            </div>
          </div>
        )}

        <form
          onSubmit={(e) => void handleCreate(e)}
          style={{
            padding: 12,
            borderRadius: 10,
            border: '1px solid var(--line)',
            background: 'var(--bg)',
            display: 'flex',
            flexDirection: 'column',
            gap: 10,
          }}
        >
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10 }}>
            <div>
              <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 4 }}>{t('maitian.pat.field.name')}</div>
              <Input
                value={name}
                onChange={(v) => setName(v.slice(0, 64))}
                placeholder={t('maitian.pat.field.name_ph')}
              />
            </div>
            <div>
              <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 4 }}>{t('maitian.pat.field.expires')}</div>
              <Input
                type="number"
                value={expiresDays}
                onChange={(v) => setExpiresDays(v)}
              />
            </div>
          </div>

          <div>
            <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 6 }}>{t('maitian.pat.field.scopes')}</div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(205px, 1fr))', gap: 6 }}>
              {SCOPE_OPTIONS.map((opt) => {
                const checked = selectedScopes.includes(opt.id)
                return (
                  <label
                    key={opt.id}
                    style={{
                      display: 'flex',
                      alignItems: 'flex-start',
                      gap: 7,
                      padding: '7px 9px',
                      borderRadius: 8,
                      border: `1px solid ${checked ? 'var(--accent, #6366f1)' : 'var(--line)'}`,
                      background: checked ? 'color-mix(in srgb, var(--accent, #6366f1) 8%, var(--bg2))' : 'var(--bg2)',
                      cursor: 'pointer',
                      fontSize: 12,
                    }}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleScope(opt.id)}
                      style={{ marginTop: 2 }}
                    />
                    <span style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                      <code className="mono" style={{ fontSize: 11.5, fontWeight: 700 }}>{opt.label}</code>
                      <span className="muted" style={{ fontSize: 11 }}>{t(opt.descKey)}</span>
                    </span>
                  </label>
                )
              })}
            </div>
          </div>

          <div className="hstack" style={{ justifyContent: 'flex-end' }}>
            <Button type="submit" size="sm" kind="primary" busy={creating}>
              {t('maitian.pat.btn_create')}
            </Button>
          </div>
        </form>

        {items.length > 0 ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {items.map((it) => {
              const revoked = Boolean(it.revoked_at)
              const expired = !revoked && isExpired(it.expires_at)
              const active = !revoked && !expired
              return (
                <div
                  key={it.token_id}
                  style={{
                    padding: '10px 12px',
                    borderRadius: 9,
                    border: '1px solid var(--line)',
                    background: 'var(--bg2)',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 10,
                    flexWrap: 'wrap',
                    opacity: active ? 1 : 0.72,
                  }}
                >
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 5, minWidth: 0, flex: '1 1 280px' }}>
                    <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                      <strong style={{ fontSize: 13 }}>{it.name}</strong>
                      <Badge tone={revoked ? 'neutral' : expired ? 'warn' : 'ok'}>
                        {revoked ? t('maitian.pat.status.revoked') : expired ? t('maitian.pat.status.expired') : t('maitian.pat.status.active')}
                      </Badge>
                      <code className="mono muted" style={{ fontSize: 11 }}>{it.token_id}</code>
                    </div>
                    <div className="hstack" style={{ gap: 5, flexWrap: 'wrap' }}>
                      {(it.scopes || []).map((sc) => (
                        <Badge key={sc} tone="info">{sc}</Badge>
                      ))}
                    </div>
                    <div className="muted" style={{ fontSize: 11.5, display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                      <span>{t('maitian.pat.meta.created', { val: it.created_at ? fmtTime(it.created_at) : '—' })}</span>
                      <span>{t('maitian.pat.meta.expires', { val: it.expires_at ? fmtTime(it.expires_at) : t('maitian.pat.meta.never_expires') })}</span>
                      <span>{t('maitian.pat.meta.last_used', { val: it.last_used_at ? fmtTime(it.last_used_at) : t('maitian.pat.meta.unused') })}</span>
                    </div>
                  </div>
                  {active && (
                    <Button
                      size="sm"
                      kind="danger"
                      busy={revokingId === it.token_id}
                      onClick={() => void handleRevoke(it.token_id)}
                    >
                      {t('maitian.pat.btn_revoke')}
                    </Button>
                  )}
                </div>
              )
            })}
          </div>
        ) : (
          <Empty label={patsQ.loading ? t('maitian.pat.loading') : t('maitian.pat.empty')} />
        )}
      </Stack>
    </Card>
  )
}
