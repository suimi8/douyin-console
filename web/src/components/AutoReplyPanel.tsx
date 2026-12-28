import { useEffect, useState } from 'react'
import { api, useAction, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import VIPCompareModal from './VIPCompareModal'
import {
  Async,
  Badge,
  Button,
  Card,
  ErrorBox,
  Field,
  Input,
  Row,
  Select,
  StatTile,
  Textarea,
  Toggle,
  ago,
} from './ui'
import { t, useLang } from '../i18n'

interface AutoCfg {
  enabled?: boolean
  kill_switch?: boolean
  engine?: string
  persona?: string
  prompt?: string
  max_per_hour?: number
  peer_cooldown_s?: number
  max_chars?: number
  context_turns?: number
  allow_refusal?: boolean
  whitelist?: string
  /** F3: im.mode (draft / auto_whitelist / auto_full) —— 陌生人仅在 auto_full 自动回 */
  mode?: string
  allow_write?: boolean
}
interface AutoRow {
  id?: number
  conversation_id?: string
  peer_uid?: string
  in_text?: string
  out_text?: string
  status?: string
  reason?: string
  model?: string
  error?: string
  created_at?: number
}
interface AutoResp {
  account_id?: string
  config?: AutoCfg
  stats?: Record<string, number>
  recent?: AutoRow[]
  pending?: AutoRow[]
  llm_ready?: boolean
}
/** F3: 演练决策 (POST /api/im/auto_reply/dry_run), 不发送不落账 */
interface AutoDecision {
  conversation_id?: string
  peer_uid?: string
  /** im_conversations 已回填的对方昵称 (console/im_reply.py 反查产物, 可能空) */
  peer_nickname?: string
  server_message_id?: string
  in_text?: string
  can_reply?: boolean
  reason_code?: string
  reason?: string
  dedup_note?: string
  engine?: string
  draft?: string | null
  draft_note?: string
}
interface DryResp {
  account_id?: string
  dry_run?: boolean
  sent?: boolean
  decisions?: AutoDecision[]
  mode?: string
  engine?: string
  llm_ready?: boolean
}

export default function AutoReplyPanel(props: { accountId: string }) {
  useLang()
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const isUnderVip2 = !isAdmin && (user?.vip_level ?? 0) < 2
  const [showVipModal, setShowVipModal] = useState(false)
  const q = useQuery(
    () => api.get<AutoResp>('/api/im/auto_reply', { account_id: props.accountId }),
    [props.accountId],
    { enabled: !!props.accountId, intervalMs: 20000 },
  )
  const [enabled, setEnabled] = useState(false)
  const [engine, setEngine] = useState('ai')
  const [persona, setPersona] = useState('')
  const [prompt, setPrompt] = useState('')
  const [maxPerHour, setMaxPerHour] = useState('20')
  const [cooldown, setCooldown] = useState('60')
  const [contextTurns, setContextTurns] = useState('6')
  const [allowRefusal, setAllowRefusal] = useState(true)
  const [whitelist, setWhitelist] = useState('')
  const [flash, setFlash] = useState('')
  const [decisions, setDecisions] = useState<AutoDecision[] | null>(null)

  /** F3: 陌生人仅在 im.mode=auto_full 自动回 (见后端 should_reply 决策矩阵) */
  const mode = q.data?.config?.mode || 'draft'

  useEffect(() => {
    const c = q.data?.config
    if (!c) return
    setEnabled(!!c.enabled)
    setEngine(c.engine || 'ai')
    setPersona(c.persona || '')
    setPrompt(c.prompt || '')
    setMaxPerHour(String(c.max_per_hour ?? 20))
    setCooldown(String(c.peer_cooldown_s ?? 60))
    setContextTurns(String(c.context_turns ?? 6))
    setAllowRefusal(c.allow_refusal !== false)
    setWhitelist(c.whitelist || '')
  }, [q.data?.config])

  const save = useAction(async () => {
    if (isUnderVip2) {
      setShowVipModal(true)
      return
    }
    const r = await api.patch<AutoResp>('/api/im/auto_reply', {
      account_id: props.accountId,
      enabled,
      engine,
      persona,
      prompt,
      max_per_hour: Number(maxPerHour) || 20,
      peer_cooldown_s: Number(cooldown) || 60,
      max_chars: q.data?.config?.max_chars ?? 120,
      context_turns: Number(contextTurns) || 6,
      allow_refusal: allowRefusal,
      whitelist,
    })
    setFlash(t('im.auto.saved'))
    q.reload()
    return r
  })

  const resolve = useAction(async (row: AutoRow, action: 'send' | 'dismiss') => {
    const r = await api.post(`/api/im/auto_reply/pending/${row.id}/resolve`, {
      action,
      text: row.out_text || '',
    })
    q.reload()
    return r
  })

  /** F3: 手动演练 —— 后端 dry_run 只给决策, 不发送也不落账 */
  const dryRun = useAction(async () => {
    if (isUnderVip2) {
      setShowVipModal(true)
      return null
    }
    const r = await api.post<DryResp>('/api/im/auto_reply/dry_run', {
      account_id: props.accountId,
      limit: 10,
    })
    setDecisions(r.decisions || [])
    return r
  })

  const stats = q.data?.stats || {}
  return (
    <>
      {isUnderVip2 && (
        <div style={{
          background: 'linear-gradient(90deg, rgba(147, 51, 234, 0.08), rgba(79, 70, 229, 0.08))',
          border: '1px solid rgba(147, 51, 234, 0.25)',
          borderRadius: 8,
          padding: '12px 16px',
          marginBottom: 16,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 16 }}>🤖</span>
            <span style={{ fontSize: 13, color: '#7c3aed', fontWeight: 600 }}>
              {t('opsEx.autoReply.vipOnly')}
            </span>
          </div>
          <button
            onClick={() => setShowVipModal(true)}
            style={{
              padding: '5px 14px',
              fontSize: 12,
              fontWeight: 600,
              background: '#7c3aed',
              color: '#fff',
              border: 'none',
              borderRadius: 4,
              cursor: 'pointer',
            }}
          >
            {t('opsEx.autoReply.upgrade')}
          </button>
        </div>
      )}
    <Card
      title={t('im.auto.title')}
      subtitle={t('im.auto.subtitle')}
      actions={
        <Row gap={8}>
          <Toggle checked={enabled} onChange={setEnabled} label={t('im.auto.enable')} />
          <Button size="sm" kind="primary" busy={save.busy} onClick={() => void save.run()}>
            {t('im.auto.save')}
          </Button>
        </Row>
      }
    >
      {flash ? <div className="muted hint">{flash}</div> : null}
      {save.error ? <ErrorBox error={save.error} /> : null}
      <Row gap={10}>
        <StatTile label={t('im.auto.sent')} value={stats.sent || 0} />
        <StatTile label={t('im.auto.pending')} value={stats.pending || 0} />
        <StatTile label={t('im.auto.skipped')} value={stats.skipped || 0} />
        <StatTile label={t('im.auto.failed')} value={stats.failed || 0} />
        <Badge tone={q.data?.llm_ready ? 'ok' : 'warn'}>
          {q.data?.llm_ready ? t('im.auto.llmReady') : t('im.auto.llmMissing')}
        </Badge>
        {q.data?.config?.kill_switch ? <Badge tone="bad">{t('im.auto.killSwitch')}</Badge> : null}
      </Row>

      {/* F3: 陌生人首信说明 —— 决策矩阵见 AutoReplier.should_reply */}
      <Row gap={8}>
        <Badge tone={mode === 'draft' ? 'warn' : 'ok'}>
          {t('im.auto.modeLabel')}: {t(`im.auto.mode.${mode}`, undefined, mode)}
        </Badge>
        <Badge tone={mode === 'auto_full' ? 'ok' : 'neutral'}>
          {mode === 'auto_full' ? t('im.auto.strangerOn') : t('im.auto.strangerOff')}
        </Badge>
      </Row>
      <div className="muted hint">{t('im.auto.strangerNote')}</div>

      <div className="row" style={{ gap: 12, flexWrap: 'wrap' }}>
        <div style={{ flex: '0 0 200px' }}>
          <Field label={t('im.auto.engine')} hint={t('im.auto.engineHint')}>
            <Select
              value={engine}
              onChange={setEngine}
              options={[
                { value: 'ai', label: t('im.auto.engineAi') },
                { value: 'template', label: t('im.auto.engineTemplate') },
              ]}
            />
          </Field>
        </div>
        <div style={{ flex: '0 0 150px' }}>
          <Field label={t('im.auto.contextTurns')}>
            <Input value={contextTurns} onChange={setContextTurns} type="number" />
          </Field>
        </div>
        <div style={{ flex: '0 0 180px', alignSelf: 'end' }}>
          <Toggle
            checked={allowRefusal}
            onChange={setAllowRefusal}
            label={t('im.auto.allowRefusal')}
          />
        </div>
      </div>
      <Field label={t('im.auto.personaLabel')} hint={t('im.auto.personaHint')}>
        <Textarea
          value={persona}
          onChange={setPersona}
          rows={4}
          placeholder={t('im.auto.personaPlaceholder')}
        />
      </Field>
      <div className="row" style={{ gap: 12, flexWrap: 'wrap' }}>
        <div style={{ flex: '1 1 420px' }}>
          <Field label={t('im.auto.promptLabel')} hint={t('im.auto.promptHint')}>
            <Textarea value={prompt} onChange={setPrompt} rows={3} placeholder={t('im.auto.promptPlaceholder')} />
          </Field>
        </div>
        <div style={{ flex: '0 0 150px' }}>
          <Field label={t('im.auto.maxPerHour')}>
            <Input value={maxPerHour} onChange={setMaxPerHour} type="number" />
          </Field>
        </div>
        <div style={{ flex: '0 0 150px' }}>
          <Field label={t('im.auto.cooldown')}>
            <Input value={cooldown} onChange={setCooldown} type="number" />
          </Field>
        </div>
        <div style={{ flex: '1 1 260px' }}>
          <Field label={t('im.auto.whitelist')}>
            <Input value={whitelist} onChange={setWhitelist} placeholder={t('im.auto.whitelistPlaceholder')} />
          </Field>
        </div>
      </div>

      {/* F3: 演练 —— dry_run 决策列表, 绝不发送 */}
      <h3 className="sub">{t('im.auto.dryRunTitle')}</h3>
      <Row gap={8}>
        <Button size="sm" kind="ghost" busy={dryRun.busy} onClick={() => void dryRun.run()}>
          {t('im.auto.dryRun')}
        </Button>
        <span className="muted hint">{t('im.auto.dryNote')}</span>
      </Row>
      {dryRun.error ? <ErrorBox error={dryRun.error} /> : null}
      {decisions !== null ? (
        decisions.length === 0 ? (
          <div className="muted hint">{t('im.auto.dryRunEmpty')}</div>
        ) : (
          <div style={{ display: 'grid', gap: 6 }}>
            {decisions.map((d, i) => (
              <div key={i} className="row" style={{ gap: 8, fontSize: 12 }}>
                <Badge tone={d.can_reply ? 'ok' : 'warn'}>
                  {t(`im.auto.reason.${String(d.reason_code || (d.can_reply ? 'ok' : 'skip'))}`, undefined, t('im.auto.reason.unknown'))}
                </Badge>
                <span className="muted">
                  {d.peer_nickname || d.peer_uid || d.conversation_id || '—'}
                  {d.peer_nickname ? (
                    <span className="mono" style={{ marginLeft: 4, fontSize: 10 }}>
                      {d.peer_uid}
                    </span>
                  ) : null}
                </span>
                <span
                  style={{
                    flex: 1,
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                  }}
                >
                  {d.draft_note || d.draft || d.in_text || ''}
                </span>
                <span className="muted hint">
                  {d.engine === 'ai'
                    ? t('im.auto.engineAi')
                    : d.engine === 'template'
                      ? t('im.auto.engineTemplate')
                      : ''}
                </span>
              </div>
            ))}
          </div>
        )
      ) : null}

      <h3 className="sub">{t('im.auto.pendingTitle')}</h3>
      <Async
        loading={q.loading}
        error={q.error}
        data={q.data}
        onRetry={q.reload}
      >
        {(d) => {
          const rows = d.pending || []
          if (!rows.length) return <div className="muted hint">{t('im.auto.noPending')}</div>
          return (
            <div style={{ display: 'grid', gap: 8 }}>
              {rows.map((r) => (
                <div key={r.id} className="card" style={{ padding: 10 }}>
                  <div className="muted hint">
                    #{r.id} · {r.peer_uid || r.conversation_id || '—'} ·{' '}
                    {r.created_at ? ago(r.created_at) : ''} · {r.reason || ''}
                  </div>
                  <div style={{ margin: '6px 0' }}>
                    {t('im.auto.peerIn', { text: r.in_text || '—' })}
                  </div>
                  <div style={{ margin: '6px 0' }}>
                    {t('im.auto.peerOut', {
                      text: r.out_text || t('im.auto.none'),
                    })}
                  </div>
                  <Row gap={8}>
                    <Button
                      size="sm"
                      kind="primary"
                      busy={resolve.busy}
                      onClick={() => void resolve.run(r, 'send')}
                    >
                      {t('im.auto.send')}
                    </Button>
                    <Button
                      size="sm"
                      kind="ghost"
                      busy={resolve.busy}
                      onClick={() => void resolve.run(r, 'dismiss')}
                    >
                      {t('im.auto.dismiss')}
                    </Button>
                  </Row>
                </div>
              ))}
            </div>
          )
        }}
      </Async>

      <h3 className="sub">{t('im.auto.recent')}</h3>
      <div style={{ display: 'grid', gap: 4 }}>
        {(q.data?.recent || []).slice(0, 10).map((r) => (
          <div key={r.id} className="row" style={{ gap: 8, fontSize: 12 }}>
            <Badge
              tone={
                r.status === 'sent' ? 'ok' : r.status === 'failed' ? 'bad' : 'warn'
              }
            >
              {t(`im.auto.status.${r.status || 'unknown'}`, undefined, t('im.auto.status.unknown'))}
            </Badge>
            <span className="muted">{r.peer_uid || r.conversation_id || '—'}</span>
            <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {r.out_text || r.in_text || r.error || r.reason || ''}
            </span>
            <span className="muted hint">{r.created_at ? ago(r.created_at) : ''}</span>
          </div>
        ))}
        {!(q.data?.recent || []).length ? (
          <div className="muted hint">{t('im.auto.noRecords')}</div>
        ) : null}
      </div>
    </Card>

      <VIPCompareModal
        isOpen={showVipModal}
        currentTier={user?.vip_level ?? 0}
        onClose={() => setShowVipModal(false)}
      />
    </>
  )
}
