// DeepSeek Web 设置卡片（自包含，可直接被设置页引用）。
//
// 后端:
//   GET    /api/llm/deepseek/status?provider_id=
//   POST   /api/llm/deepseek/token        {token, provider_id?, label?}
//   POST   /api/llm/deepseek/login        {mobile, password, area_code?, provider_id?, label?}
//   POST   /api/llm/deepseek/sms/send     {mobile, area_code?}
//   POST   /api/llm/deepseek/sms/login    {mobile, code, area_code?}
//   GET    /api/llm/deepseek/sessions?provider_id=
//   DELETE /api/llm/deepseek/sessions?provider_id=&user_key=|&all=true
import { useState } from 'react'
import { api, useAction, useQuery } from '../../api'
import { t, useLang } from '../../i18n'
import {
  Badge,
  Button,
  Card,
  Confirm,
  ErrorBox,
  Field,
  Input,
  Mono,
  Row,
  StatRow,
  StatTile,
  Table,
  ago,
} from '../ui'
import type { TableColumn } from '../ui'
import { llmStateLabel } from './shared'

interface DsCredential {
  id?: string
  label?: string
  state?: string
  secret_masked?: string
  secret_tail?: string
  last_used_at?: number | string | null
}

interface DsModel {
  id?: string
  model_name?: string
  display_name?: string
  enabled?: boolean
  state?: string
  calls?: number
  ok?: number
  failed?: number
  tokens?: number
}

interface DsSession {
  provider_id?: string
  user_key?: string
  credential_id?: string
  chat_session_id?: string
  title?: string
  model?: string
  sent_user_count?: number
  created_at?: number
  updated_at?: number
}

interface DsSessionStats {
  sessions?: number
  turns?: number
  calls?: number
  ok?: number
  failed?: number
  resets?: number
  oneshot?: number
  tokens?: number
}

interface DsProvider {
  id?: string
  name?: string
  base_url?: string
  enabled?: boolean
  state?: string
  last_error?: string | null
}

interface DsStatus {
  configured?: boolean
  provider_id?: string
  base_url?: string
  provider?: DsProvider
  credentials?: DsCredential[]
  models?: DsModel[]
  sessions?: DsSessionStats
  session_rows?: DsSession[]
}

interface DsTokenResp {
  ok?: boolean
  provider?: DsProvider
  credential?: DsCredential
  models?: unknown[]
  latency_ms?: number
}

export function DeepSeekSection(props: { providerId?: string }) {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const providerId = props.providerId ?? 'deepseek_web'

  const q = useQuery(
    () => api.get<DsStatus>('/api/llm/deepseek/status', { provider_id: providerId }),
    [providerId],
  )

  const [token, setToken] = useState('')
  const [tokenLabel, setTokenLabel] = useState('')
  const [mobile, setMobile] = useState('')
  const [password, setPassword] = useState('')
  const [smsCode, setSmsCode] = useState('')
  const [smsSent, setSmsSent] = useState(false)
  const [area, setArea] = useState('+86')
  const [confirmAll, setConfirmAll] = useState(false)

  const importA = useAction(async () => {
    const r = await api.post<DsTokenResp>('/api/llm/deepseek/token', {
      token: token.trim(),
      provider_id: providerId,
      label: tokenLabel.trim(),
    })
    setToken('')
    q.reload()
    return r
  })

  const loginA = useAction(async () => {
    const r = await api.post<DsTokenResp>('/api/llm/deepseek/login', {
      mobile: mobile.trim(),
      password,
      area_code: area.trim() || '+86',
      provider_id: providerId,
    })
    setPassword('')
    q.reload()
    return r
  })

  const smsSendA = useAction(async () => {
    const r = await api.post<{ ok?: boolean; need_captcha?: boolean }>(
      '/api/llm/deepseek/sms/send',
      {
        mobile: mobile.trim(),
        area_code: area.trim() || '+86',
        provider_id: providerId,
      },
    )
    setSmsSent(true)
    return r
  })

  const smsLoginA = useAction(async () => {
    const r = await api.post<DsTokenResp>('/api/llm/deepseek/sms/login', {
      mobile: mobile.trim(),
      code: smsCode.trim(),
      area_code: area.trim() || '+86',
      provider_id: providerId,
    })
    setSmsCode('')
    q.reload()
    return r
  })

  const delA = useAction(async (userKey: string) => {
    const r = await api.del<{ ok?: boolean }>('/api/llm/deepseek/sessions', {
      provider_id: providerId,
      user_key: userKey,
    })
    q.reload()
    return r
  })

  const delAllA = useAction(async () => {
    const r = await api.del<{ ok?: boolean; deleted?: number }>('/api/llm/deepseek/sessions', {
      provider_id: providerId,
      all: true,
    })
    setConfirmAll(false)
    q.reload()
    return r
  })

  // 400 detail 里带 need_captcha 时给一条明确出口（改用 token 导入）。
  const needCaptcha = (() => {
    const detail = loginA.error?.detail
    if (!detail || typeof detail !== 'object') return false
    return (detail as { need_captcha?: boolean }).need_captcha === true
  })()

  const sessionColumns: TableColumn<DsSession>[] = [
    {
      key: 'title',
      label: t('dsw.col.title'),
      render: (r) => <span className="clamp-1">{r.title || '—'}</span>,
    },
    {
      key: 'user_key',
      label: t('dsw.col.user'),
      width: 180,
      shrink: true,
      render: (r) => <Mono>{r.user_key || '—'}</Mono>,
    },
    {
      key: 'model',
      label: t('dsw.col.model'),
      width: 140,
      shrink: true,
      render: (r) => <span className="hint">{r.model || '—'}</span>,
    },
    {
      key: 'updated_at',
      label: t('dsw.col.updated'),
      width: 100,
      shrink: true,
      render: (r) => <span className="hint">{r.updated_at ? ago(r.updated_at) : '—'}</span>,
    },
    {
      key: 'actions',
      label: t('dsw.col.actions'),
      shrink: true,
      render: (r) => (
        <Button
          size="sm"
          kind="ghost"
          busy={delA.busy}
          disabled={!r.user_key}
          onClick={() => r.user_key && void delA.run(r.user_key)}
        >
          {t('dsw.btn.delete')}
        </Button>
      ),
    },
  ]

  const modelColumns: TableColumn<DsModel>[] = [
    {
      key: 'model_name',
      label: t('dsw.col.model_name'),
      render: (r) => <Mono>{r.model_name || r.display_name || '—'}</Mono>,
    },
    {
      key: 'state',
      label: t('dsw.col.state'),
      width: 100,
      shrink: true,
      render: (r) => (
        <Badge tone={r.enabled === false ? 'neutral' : r.state === 'ok' ? 'ok' : 'info'}>
          {llmStateLabel(r.state || undefined, r.enabled === false ? 'disabled' : '—')}
        </Badge>
      ),
    },
    {
      key: 'calls',
      label: t('dsw.stats.calls'),
      width: 84,
      shrink: true,
      num: true,
      render: (r) => String(r.calls ?? 0),
    },
  ]

  return (
    <Card
      title={t('dsw.title')}
      subtitle={t('dsw.subtitle')}
      actions={
        <Button size="sm" kind="ghost" busy={q.loading} onClick={q.reload}>
          {t('dsw.btn.refresh')}
        </Button>
      }
    >
      {q.error ? (
        <ErrorBox error={q.error} onRetry={q.reload} />
      ) : q.data ? (
        (() => {
          const d = q.data
          const sessions = d.session_rows ?? []
          const stats = d.sessions ?? {}
          const creds = d.credentials ?? []
          const models = d.models ?? []
          return (
            <>
              <Row gap={8}>
                <Badge tone={d.configured ? 'ok' : 'warn'}>
                  {d.configured ? t('dsw.configured') : t('dsw.not_configured')}
                </Badge>
                <span className="hint">
                  {t('dsw.base_url')}:{' '}
                  <Mono>{d.provider?.base_url || d.base_url || '—'}</Mono>
                </span>
                <span className="hint">
                  {t('dsw.credentials')}: {t('dsw.credential_count', { n: creds.length })}
                </span>
                <span className="hint">
                  {t('dsw.models')}: {t('dsw.model_count', { n: models.length })}
                </span>
              </Row>

              {!d.configured ? <div className="hint">{t('dsw.not_configured_hint')}</div> : null}

              {creds.length > 0 ? (
                <Row gap={6}>
                  {creds.map((c, i) => (
                    <Badge key={c.id || i} tone={c.state === 'ok' ? 'ok' : 'neutral'}>
                      {c.label || c.id || '—'}
                      {c.secret_tail ? ` · …${c.secret_tail}` : ''}
                    </Badge>
                  ))}
                </Row>
              ) : null}

              <StatRow>
                <StatTile label={t('dsw.stats.sessions')} value={stats.sessions ?? sessions.length} />
                <StatTile label={t('dsw.stats.turns')} value={stats.turns ?? 0} />
                <StatTile label={t('dsw.stats.calls')} value={stats.calls ?? 0} />
                <StatTile label={t('dsw.stats.ok')} value={stats.ok ?? 0} />
                <StatTile label={t('dsw.stats.failed')} value={stats.failed ?? 0} />
                <StatTile label={t('dsw.stats.tokens')} value={stats.tokens ?? 0} />
              </StatRow>

              <div>
                <h3 className="sub" style={{ marginBottom: 6 }}>
                  {t('dsw.models')}
                </h3>
                <Table
                  columns={modelColumns}
                  rows={models}
                  rowKey={(r, i) => String(r.id ?? r.model_name ?? i)}
                  empty={<div className="hint">{t('dsw.models.empty')}</div>}
                />
              </div>

              <div>
                <div className="row" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
                  <h3 className="sub" style={{ margin: 0 }}>
                    {t('dsw.sessions')}{' '}
                    <span className="hint">
                      {t('dsw.session_count', { n: sessions.length })}
                    </span>
                  </h3>
                  <Button
                    size="sm"
                    kind="danger"
                    disabled={!sessions.length}
                    onClick={() => {
                      delAllA.clear()
                      setConfirmAll(true)
                    }}
                  >
                    {t('dsw.btn.delete_all')}
                  </Button>
                </div>
                <Table
                  columns={sessionColumns}
                  rows={sessions}
                  rowKey={(r, i) => String(r.user_key ?? i)}
                  empty={<div className="hint">{t('dsw.sessions.empty')}</div>}
                />
                {delA.error ? <ErrorBox error={delA.error} /> : null}
                {delAllA.error ? <ErrorBox error={delAllA.error} /> : null}
              </div>
            </>
          )
        })()
      ) : null}

      <div>
        <h3 className="sub" style={{ marginBottom: 4 }}>
          {t('dsw.token.title')}
        </h3>
        <div className="hint" style={{ marginBottom: 6 }}>
          {t('dsw.token.hint')}
        </div>
        <div className="form-grid">
          <Field label={t('pageUi.deepseekToken')}>
            <Input
              type="password"
              value={token}
              onChange={setToken}
              placeholder={t('dsw.token.ph')}
              disabled={importA.busy}
            />
          </Field>
          <Field label={t('dsw.token.label')}>
            <Input
              value={tokenLabel}
              onChange={setTokenLabel}
              placeholder={t('dsw.token.label_ph')}
              disabled={importA.busy}
            />
          </Field>
        </div>
        <Row gap={8}>
          <Button
            size="sm"
            kind="primary"
            busy={importA.busy}
            disabled={token.trim().length < 8}
            onClick={() => void importA.run()}
          >
            {t('dsw.btn.import')}
          </Button>
          {token.trim().length > 0 && token.trim().length < 8 ? (
            <span className="hint">{t('dsw.need_token')}</span>
          ) : null}
          {importA.result ? (
            <Badge tone="ok">
              {t('dsw.token_ok', { n: importA.result.models?.length ?? 0 })}
            </Badge>
          ) : null}
        </Row>
        {importA.error ? <ErrorBox error={importA.error} /> : null}
      </div>

      <div>
        <h3 className="sub" style={{ marginBottom: 4 }}>
          {t('dsw.login.title')}
        </h3>
        <div className="hint" style={{ marginBottom: 6 }}>
          {t('dsw.login.hint')}
        </div>
        <div className="form-grid">
          <Field label={t('dsw.login.mobile')}>
            <Input value={mobile} onChange={setMobile} disabled={loginA.busy} />
          </Field>
          <Field label={t('dsw.login.password')}>
            <Input
              type="password"
              value={password}
              onChange={setPassword}
              disabled={loginA.busy}
            />
          </Field>
          <Field label={t('dsw.login.area')}>
            <Input value={area} onChange={setArea} disabled={loginA.busy} />
          </Field>
        </div>
        <Row gap={8}>
          <Button
            size="sm"
            kind="primary"
            busy={loginA.busy}
            disabled={!mobile.trim() || !password}
            onClick={() => void loginA.run()}
          >
            {t('dsw.btn.login')}
          </Button>
          {needCaptcha ? <Badge tone="warn">{t('dsw.login.captcha')}</Badge> : null}
        </Row>
        {loginA.error ? <ErrorBox error={loginA.error} /> : null}
      </div>

      <div>
        <h3 className="sub" style={{ marginBottom: 4 }}>
          {t('dsw.sms.title')}
        </h3>
        <div className="hint" style={{ marginBottom: 6 }}>
          {t('dsw.sms.hint')}
        </div>
        <div className="form-grid">
          <Field label={t('dsw.sms.code')}>
            <Input
              value={smsCode}
              onChange={setSmsCode}
              disabled={smsLoginA.busy}
              placeholder="123456"
            />
          </Field>
        </div>
        <Row gap={8}>
          <Button
            size="sm"
            kind="ghost"
            busy={smsSendA.busy}
            disabled={!mobile.trim()}
            onClick={() => void smsSendA.run()}
          >
            {t('dsw.sms.send')}
          </Button>
          <Button
            size="sm"
            kind="primary"
            busy={smsLoginA.busy}
            disabled={!mobile.trim() || smsCode.trim().length < 4}
            onClick={() => void smsLoginA.run()}
          >
            {t('dsw.sms.login')}
          </Button>
          {smsSent ? <Badge tone="ok">{t('dsw.sms.sent')}</Badge> : null}
        </Row>
        {smsSendA.error || smsLoginA.error ? (
          <ErrorBox error={smsSendA.error || smsLoginA.error!} />
        ) : null}
      </div>

      <Confirm
        open={confirmAll}
        title={t('dsw.delete_title')}
        body={
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div>{t('dsw.delete_body')}</div>
            {delAllA.error ? <ErrorBox error={delAllA.error} /> : null}
          </div>
        }
        confirmLabel={t('dsw.btn.delete_all')}
        danger
        busy={delAllA.busy}
        onConfirm={() => void delAllA.run()}
        onCancel={() => {
          setConfirmAll(false)
          delAllA.clear()
        }}
      />
    </Card>
  )
}

// 默认导出便于 import DeepSeekSection from ...; 具名导出与其它 settings section 一致。
export default DeepSeekSection

