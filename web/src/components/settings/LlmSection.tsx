// LLM provider / model / 密钥 全套管理。
//
// 密钥安全: 列表只显示后端掩码 + 尾 4 位; reveal 需校验尾 4 位 (后端会审计),
// 明文只在本弹窗显示, 30 秒倒计时自动清空, 且不提供复制到剪贴板。

import { useEffect, useState } from 'react'
import { ApiError, api, useQuery } from '../../api'
import { t, useLang } from '../../i18n'
import {
  Async,
  Badge,
  Button,
  Card,
  Confirm,
  ErrorBox,
  Field,
  Input,
  Modal,
  Mono,
  Row,
  Select,
  StatTile,
  Table,
  Textarea,
  Toggle,
  ago,
  fmtNum,
  fmtTime,
} from '../ui'
import { llmStateLabel, type Dict } from './shared'
import LlmChatTester from './LlmChatTester'

interface LlmProviderRow {
  id: string
  name?: string
  kind?: string
  base_url?: string
  enabled?: boolean
  state?: string
  cooldown_active?: boolean
  fail_streak?: number
  total_calls?: number
  probe_interval_s?: number
  probe_timeout_s?: number
  probe_mode?: string
  note?: string | null
  headers?: Dict
  model_count?: number
  cred_count?: number
  cred_active?: number
  last_ok_at?: number | null
  last_fail_at?: number | null
  created_at?: number
}

interface LlmModelRow {
  id: string
  provider_id?: string
  model_name?: string
  display_name?: string | null
  enabled?: boolean
  priority?: number
  max_tokens?: number
  temperature?: number
  total_calls?: number
  total_tokens?: number
  fail_count?: number
  last_http_status?: number | null
}

interface LlmCredRow {
  id: string
  provider_id?: string
  provider_name?: string
  label?: string | null
  secret_masked?: string
  secret_tail?: string
  state?: string
  fail_count?: number
  cooldown_active?: boolean
  cooldown_until?: number | null
  total_calls?: number
  last_http_status?: number | null
  last_error_kind?: string | null
  last_ok_at?: number | null
  last_fail_at?: number | null
  created_at?: number
}

interface ChainPreviewRow {
  model_id?: string
  model_name?: string
  display_name?: string
  provider_name?: string
  provider_enabled?: boolean
  model_enabled?: boolean
  priority?: number
  usable_keys?: number
  total_keys?: number
  available?: boolean
  unavailable_reason?: string | null
  total_calls?: number
  total_tokens?: number
  fail_count?: number
}

interface LlmProvidersResp {
  providers?: LlmProviderRow[]
  models?: LlmModelRow[]
  credentials?: LlmCredRow[]
  stats?: Dict
}

interface LlmKeysResp {
  credentials?: LlmCredRow[]
  crypto?: Dict
}

interface LlmHealthResp {
  stats?: Dict
  mode?: string
  registry?: Dict
  crypto?: Dict
  probe_log?: Dict[]
}

interface LlmChainResp {
  chain?: Dict[]
  preview?: ChainPreviewRow[]
  mode?: string
}

const PROVIDER_KINDS = [
  { value: 'openai_compatible', labelKey: 'outb.llm.kindOpenai' },
  { value: 'openai_responses', label: 'OpenAI Responses API' },
  { value: 'anthropic', label: 'Anthropic Messages API' },
  { value: 'ollama', labelKey: 'outb.llm.kindOllama' },
  { value: 'deepseek_web', labelKey: 'outb.llm.kindDeepseekWeb' },
]

/** 官方 API 一键预设：预填 name/kind/base_url；API Key 仍由用户手填并加密入库。
 *  2026-12-12 需求③：设置面板支持自定义反代网关（手填 base_url）或一键接入官方 API。 */
const OFFICIAL_PRESETS = [
  { nameKey: 'outb.llm.presetOpenai', kind: 'openai_compatible', baseUrl: 'https://api.openai.com/v1' },
  { nameKey: 'outb.llm.presetAnthropic', kind: 'anthropic', baseUrl: 'https://api.anthropic.com' },
  { nameKey: 'outb.llm.presetMistral', kind: 'openai_compatible', baseUrl: 'https://api.mistral.ai/v1' },
  { nameKey: 'outb.llm.presetDeepseek', kind: 'openai_compatible', baseUrl: 'https://api.deepseek.com/v1' },
]

const PROVIDER_STATE_TONE: Record<string, 'ok' | 'warn' | 'bad' | 'neutral' | 'info'> = {
  ok: 'ok',
  unknown: 'neutral',
  cooldown: 'warn',
  open: 'bad',
}

const CRED_STATE_TONE: Record<string, 'ok' | 'warn' | 'bad' | 'neutral'> = {
  active: 'ok',
  cooldown: 'warn',
  revoked: 'bad',
}

/** 内网 base_url 会被后端 SSRF 防护拒绝 (llm_registry.validate_base_url)。 */
function isSsrfRejection(err: ApiError | null): boolean {
  if (!err) return false
  return /\u5185\u7f51|SSRF|allow_private_base_url|127\.0\.0\.1|localhost|\u79c1\u6709/.test(
    [err.message, ...err.errors].join(' '),
  )
}

function num(v: unknown): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : 0
}

const LLM_MODE_LABEL: Record<string, string> = {
  serial: 'pageUi.llm.mode.serial',
  parallel: 'pageUi.llm.mode.parallel',
}

function llmModeLabel(mode: string | undefined): string {
  const key = mode && Object.prototype.hasOwnProperty.call(LLM_MODE_LABEL, mode) ? LLM_MODE_LABEL[mode] : undefined
  return key ? t(key) : mode ?? '—'
}

export function LlmSection() {
  useLang()
  const providersQ = useQuery<LlmProvidersResp>(
    () => api.get<LlmProvidersResp>('/api/llm/providers'),
    [],
  )
  const keysQ = useQuery<LlmKeysResp>(() => api.get<LlmKeysResp>('/api/llm/keys'), [])
  const healthQ = useQuery<LlmHealthResp>(() => api.get<LlmHealthResp>('/api/llm/health'), [], {
    intervalMs: 15000,
  })
  const chainQ = useQuery<LlmChainResp>(() => api.get<LlmChainResp>('/api/llm/chain'), [])

  const [busyKey, setBusyKey] = useState<string | null>(null)
  const [opErr, setOpErr] = useState<ApiError | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [addProv, setAddProv] = useState(false)
  const [editProv, setEditProv] = useState<LlmProviderRow | null>(null)
  const [delProv, setDelProv] = useState<LlmProviderRow | null>(null)
  const [addModelFor, setAddModelFor] = useState<LlmProviderRow | null>(null)
  const [addKeyFor, setAddKeyFor] = useState<LlmProviderRow | null>(null)
  const [revealTarget, setRevealTarget] = useState<LlmCredRow | null>(null)

  const refreshAll = () => {
    providersQ.reload()
    keysQ.reload()
    healthQ.reload()
    chainQ.reload()
  }

  /** 统一写操作入口: 有 busy、有错误, 永不吞异常。 */
  const op = async (key: string, fn: () => Promise<string | void>) => {
    setBusyKey(key)
    setOpErr(null)
    setNote(null)
    try {
      const msg = await fn()
      if (typeof msg === 'string') setNote(msg)
      refreshAll()
    } catch (e) {
      setOpErr(e instanceof ApiError ? e : new ApiError(0, String(e)))
    } finally {
      setBusyKey(null)
    }
  }

  const providers = providersQ.data?.providers ?? []
  const models = providersQ.data?.models ?? []
  const creds = keysQ.data?.credentials ?? providersQ.data?.credentials ?? []

  return (
    <Card
      title={t('llm.title')}
      subtitle="GET /api/llm/providers · /api/llm/keys · /api/llm/health · /api/llm/chain"
      actions={
        <>
          <Button
            size="sm"
            kind="ghost"
            busy={busyKey === 'probe_all'}
            onClick={() =>
              void op('probe_all', async () => {
                const r = await api.post<Dict>('/api/llm/probe_all')
                return t('outb.llm.probeAllDone', {
                  p: Array.isArray(r.providers) ? r.providers.length : 0,
                  k: Array.isArray(r.credentials) ? r.credentials.length : 0,
                })
              })
            }
          >
            {t('outb.llm.probeAll')}
          </Button>
          <Button size="sm" kind="ghost" busy={providersQ.loading} onClick={refreshAll}>
            {t('common.refresh')}
          </Button>
          <Button size="sm" kind="primary" onClick={() => setAddProv(true)}>
            {t('outb.llm.addProvider')}
          </Button>
        </>
      }
    >
      {opErr && (
        <div style={{ marginBottom: 10 }}>
          <ErrorBox error={opErr} onRetry={() => setOpErr(null)} />
          {isSsrfRejection(opErr) && (
            <div className="errbox" role="alert" style={{ marginTop: 8 }}>
              <div className="errbox-hd">
                <strong>{t('llm.ssrfTitle')}</strong>
              </div>
              <ul>
                <li>{t('llm.ssrf1')}</li>
                <li>
                  {t('llm.ssrf2')} <Mono>ai.allow_private_base_url</Mono>{' '}
                  {t('llm.setTo')} <Mono>true</Mono>, {t('llm.ssrf2b')}
                </li>
                <li>{t('llm.ssrf3')}</li>
              </ul>
            </div>
          )}
        </div>
      )}
      {note && (
        <div style={{ marginBottom: 10 }}>
          <Badge tone="ok">{note}</Badge>
        </div>
      )}

      {/* ---------- 对话测试（验证 key 链路） ---------- */}
      <div style={{ marginBottom: 12 }}>
        <LlmChatTester />
      </div>

      {/* ---------- 健康总览 ---------- */}
      <Async loading={healthQ.loading} error={healthQ.error} data={healthQ.data} onRetry={healthQ.reload}>
        {(h) => (
          <>
            <Row gap={10}>
              <StatTile label={t('llm.calls')} value={fmtNum(num(h.stats?.calls))} />
              <StatTile label={t('llm.ok')} value={fmtNum(num(h.stats?.ok))} />
              <StatTile label={t('llm.failed')} value={fmtNum(num(h.stats?.failed))} />
              <StatTile label={t('common.retry')} value={fmtNum(num(h.stats?.retries))} />
              <StatTile label={t('llm.modelFallback')} value={fmtNum(num(h.stats?.model_fallback))} />
              <StatTile label={t('llm.keySwitch')} value={fmtNum(num(h.stats?.key_switch))} />
              <StatTile label={t('llm.breaker')} value={fmtNum(num(h.stats?.breaker_tripped))} />
              <StatTile label={t('llm.budgetBlocked')} value={fmtNum(num(h.stats?.budget_blocked))} />
              <StatTile label={t('llm.fallbackMode')} value={llmModeLabel(h.mode)} />
            </Row>
            <div className="row" style={{ gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
              <Badge tone="neutral">
                {t('pageUi.llm.provider')} {num(h.registry?.providers_enabled)}/{num(h.registry?.providers)}{' '}
                {t('llm.enabled')}
              </Badge>
              <Badge tone="neutral">
                {t('llm.model')} {num(h.registry?.models_enabled)}/{num(h.registry?.models)}{' '}
                {t('llm.selected')}
              </Badge>
              <Badge tone="neutral">
                {t('pageUi.llm.key')} {num(h.registry?.credentials_active)}/{num(h.registry?.credentials)}{' '}
                {t('llm.available')}
              </Badge>
              <Badge tone="neutral">
                {t('outb.llm.credCoolRevoked', {
                  cool: num(h.registry?.credentials_cooldown),
                  revoked: num(h.registry?.credentials_revoked),
                })}
              </Badge>
              <Badge tone="neutral">{t('outb.llm.chainLen', { n: num(h.registry?.chain_length) })}</Badge>
              {typeof h.crypto?.algo === 'string' && (
                <Badge tone="info">{t('outb.llm.cryptoAlgo', { algo: h.crypto.algo })}</Badge>
              )}
              {typeof h.crypto?.error === 'string' && (
                <Badge tone="bad">{t('outb.llm.cryptoErr', { err: h.crypto.error })}</Badge>
              )}
            </div>
            <div style={{ marginTop: 10 }}>
              <ProbeLog log={h.probe_log ?? []} onCleared={healthQ.reload} />
            </div>
          </>
        )}
      </Async>

      {/* ---------- provider 列表 ---------- */}
      <div style={{ marginTop: 14 }}>
        <Async
          loading={providersQ.loading}
          error={providersQ.error}
          data={providersQ.data ? providers : null}
          onRetry={providersQ.reload}
          empty={providersQ.data !== null && providers.length === 0}
          emptyLabel={t('llm.noProviders')}
        >
          {(list) => (
            <Table<LlmProviderRow>
              rows={list}
              rowKey={(r) => r.id}
              columns={[
                {
                  key: 'name',
                  label: t('outb.llm.colNameKind'),
                  render: (r) => (
                    <>
                      <div>
                        {r.name} <Mono>{r.id}</Mono>
                      </div>
                      <div className="muted hint">
                        {t('outb.llm.probeMeta', {
                          kind: r.kind ?? '',
                          mode: r.probe_mode ?? '',
                          interval: r.probe_interval_s ?? '',
                        })}
                      </div>
                    </>
                  ),
                },
                {
                  key: 'base_url',
                  label: t('pageUi.llm.baseUrl'),
                  render: (r) => (
                    <div>
                      <Mono>{r.base_url}</Mono>
                      {r.note ? <div className="muted hint">{r.note}</div> : null}
                    </div>
                  ),
                },
                {
                  key: 'state',
                  label: t('llm.state'),
                  render: (r) => (
                    <div className="row" style={{ gap: 4, flexWrap: 'wrap' }}>
                      <Badge tone={PROVIDER_STATE_TONE[r.state ?? 'unknown'] ?? 'neutral'}>
                        {llmStateLabel(r.state, 'unknown')}
                      </Badge>
                      {r.cooldown_active ? <Badge tone="warn">{t('llm.breakerOpen')}</Badge> : null}
                      {r.fail_streak ? (
                        <Badge tone="bad">{t('llm.failStreak', { n: r.fail_streak })}</Badge>
                      ) : null}
                    </div>
                  ),
                },
                {
                  key: 'count',
                  label: t('outb.llm.colModelKey'),
                  render: (r) => (
                    <span className="muted">
                      {r.model_count ?? 0} / {r.cred_active ?? 0}·{r.cred_count ?? 0}
                    </span>
                  ),
                },
                {
                  key: 'enabled',
                  label: t('llm.enabled'),
                  render: (r) => (
                    <Toggle
                      checked={r.enabled === true}
                      disabled={busyKey !== null}
                      onChange={(v) =>
                        void op(`pv:${r.id}`, async () => {
                          await api.patch(`/api/llm/providers/${encodeURIComponent(r.id)}`, { enabled: v })
                          return `${r.name} ${t(v ? 'llm.enabled' : 'llm.disabled')}`
                        })
                      }
                      label={t(r.enabled === true ? 'llm.enabled' : 'llm.disabled')}
                    />
                  ),
                },
                {
                  key: 'ops',
                  label: t('outb.llm.colOps'),
                  render: (r) => (
                    <Row gap={4}>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={busyKey === `probe:${r.id}`}
                        onClick={() =>
                          void op(`probe:${r.id}`, async () => {
                            const res = await api.post<Dict>(
                              `/api/llm/providers/${encodeURIComponent(r.id)}/probe`,
                            )
                            return t('outb.llm.probeProvDone', {
                              name: r.name ?? '',
                              ok: String(res.ok),
                              checked: String(res.checked ?? 0),
                              reason: res.reason ? ` reason=${String(res.reason)}` : '',
                            })
                          })
                        }
                      >
                        {t('llm.probe')}
                      </Button>
                      <Button size="sm" kind="ghost" onClick={() => setAddModelFor(r)}>
                        {t('llm.addModel')}
                      </Button>
                      <Button size="sm" kind="ghost" onClick={() => setAddKeyFor(r)}>
                        {t('llm.addKey')}
                      </Button>
                      <Button size="sm" kind="ghost" onClick={() => setEditProv(r)}>
                        {t('common.edit')}
                      </Button>
                      <Button size="sm" kind="danger" onClick={() => setDelProv(r)}>
                        {t('common.delete')}
                      </Button>
                    </Row>
                  ),
                },
              ]}
            />
          )}
        </Async>
      </div>

      {/* ---------- 模型 ---------- */}
      <div style={{ marginTop: 14 }}>
        <Async
          loading={providersQ.loading}
          error={providersQ.error}
          data={providersQ.data ? models : null}
          onRetry={providersQ.reload}
          empty={providersQ.data !== null && models.length === 0}
          emptyLabel={t('llm.noModels')}
        >
          {(list) => (
            <Table<LlmModelRow>
              rows={list}
              rowKey={(r) => r.id}
              columns={[
                {
                  key: 'model',
                  label: t('outb.llm.colModel'),
                  render: (r) => (
                    <>
                      <div>{r.display_name || r.model_name}</div>
                      <div className="muted hint">
                        <Mono>{r.id}</Mono> · {r.model_name}
                      </div>
                    </>
                  ),
                },
                {
                  key: 'params',
                  label: t('outb.llm.colParams'),
                  render: (r) => (
                    <span className="muted">
                      {t('pageUi.llm.priority')} {r.priority} · {t('pageUi.llm.maxTokens')} {r.max_tokens} · {t('pageUi.llm.temperature')} {r.temperature}
                    </span>
                  ),
                },
                {
                  key: 'stat',
                  label: t('llm.usage'),
                  render: (r) => (
                    <span className="muted">
                      {t('llm.calls')} {r.total_calls ?? 0} · {t('pageUi.llm.tokens')} {fmtNum(r.total_tokens ?? 0)} ·{' '}
                      {t('llm.failed')} {r.fail_count ?? 0}
                    </span>
                  ),
                },
                {
                  key: 'enabled',
                  label: t('llm.selected'),
                  render: (r) => (
                    <Toggle
                      checked={r.enabled === true}
                      disabled={busyKey !== null}
                      onChange={(v) =>
                        void op(`md:${r.id}`, async () => {
                          await api.patch(`/api/llm/models/${encodeURIComponent(r.id)}`, { enabled: v })
                          return `${r.model_name} ${t(v ? 'llm.chainIn' : 'llm.chainOut')}`
                        })
                      }
                      label={t(r.enabled === true ? 'llm.enabled' : 'llm.disabled')}
                      hint={t('llm.chainHint')}
                    />
                  ),
                },
              ]}
            />
          )}
        </Async>
      </div>

      {/* ---------- 密钥 ---------- */}
      <div style={{ marginTop: 14 }}>
        <Async
          loading={keysQ.loading}
          error={keysQ.error}
          data={keysQ.data ? creds : null}
          onRetry={keysQ.reload}
          empty={keysQ.data !== null && creds.length === 0}
          emptyLabel={t('llm.noKeys')}
        >
          {(list) => (
            <Table<LlmCredRow>
              rows={list}
              rowKey={(r) => r.id}
              columns={[
                {
                  key: 'label',
                  label: t('outb.llm.colKey'),
                  render: (r) => (
                    <>
                      <div>{r.label || r.provider_name || r.provider_id}</div>
                      <div className="muted hint">
                        <Mono>{r.secret_masked ?? '—'}</Mono> · {t('llm.tail')}
                        <Mono>{r.secret_tail ?? '????'}</Mono> ·{' '}
                        <Mono>{r.id}</Mono>
                      </div>
                    </>
                  ),
                },
                {
                  key: 'state',
                  label: t('llm.state'),
                  render: (r) => (
                    <div className="row" style={{ gap: 4, flexWrap: 'wrap' }}>
                      <Badge tone={CRED_STATE_TONE[r.state ?? 'active'] ?? 'neutral'}>
                        {llmStateLabel(r.state, 'active')}
                      </Badge>
                      {r.cooldown_active ? <Badge tone="warn">{t('llm.cooling')}</Badge> : null}
                      {r.fail_count ? (
                        <Badge tone="bad">{t('llm.failed')} {r.fail_count}</Badge>
                      ) : null}
                      {r.last_error_kind ? (
                        <span className="muted hint">{r.last_error_kind}</span>
                      ) : null}
                    </div>
                  ),
                },
                {
                  key: 'stat',
                  label: t('llm.usage'),
                  render: (r) => (
                    <span className="muted">
                      {t('llm.calls')} {r.total_calls ?? 0} · {t('llm.ok')} {ago(r.last_ok_at)}
                    </span>
                  ),
                },
                {
                  key: 'ops',
                  label: t('llm.ops'),
                  render: (r) => (
                    <Row gap={4}>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={busyKey === `kp:${r.id}`}
                        onClick={() =>
                          void op(`kp:${r.id}`, async () => {
                            const res = await api.post<Dict>(
                              `/api/llm/keys/${encodeURIComponent(r.id)}/probe`,
                            )
                            return t('outb.llm.probeKeyDone', {
                              ok: String(res.ok),
                              kind: String(res.kind ?? res.via ?? '—'),
                              http: String(res.http_status ?? '—'),
                            })
                          })
                        }
                      >
                        {t('llm.probe')}
                      </Button>
                      <Button size="sm" kind="ghost" onClick={() => setRevealTarget(r)}>
                        {t('common.detail')}
                      </Button>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={busyKey === `ks:${r.id}`}
                        onClick={() => {
                          const next = r.state === 'revoked' ? 'active' : 'revoked'
                          void op(`ks:${r.id}`, async () => {
                            await api.post(`/api/llm/keys/${encodeURIComponent(r.id)}/state`, {
                              state: next,
                            })
                            return t(next === 'active' ? 'llm.enabled' : 'llm.revoked')
                          })
                        }}
                      >
                        {r.state === 'revoked' ? t('llm.enabled') : t('llm.disabled')}
                      </Button>
                      <Button
                        size="sm"
                        kind="danger"
                        busy={busyKey === `kd:${r.id}`}
                        onClick={() =>
                          void op(`kd:${r.id}`, async () => {
                            await api.del(`/api/llm/keys/${encodeURIComponent(r.id)}`)
                            return t('llm.keyDeleted')
                          })
                        }
                      >
                        {t('common.delete')}
                      </Button>
                    </Row>
                  ),
                },
              ]}
            />
          )}
        </Async>
        <div className="muted hint" style={{ marginTop: 6 }}>
          {t('llm.keyNote')}
        </div>
      </div>

      {/* ---------- 兜底链 ---------- */}
      <div style={{ marginTop: 14 }}>
        <Async loading={chainQ.loading} error={chainQ.error} data={chainQ.data} onRetry={chainQ.reload}>
          {(c) => (
            <>
              <div className="row" style={{ gap: 6, marginBottom: 6 }}>
                <Badge tone="info">{t('llm.mode')} {llmModeLabel(c.mode)}</Badge>
                <Badge tone="neutral">{t('llm.chainLen')} {Array.isArray(c.chain) ? c.chain.length : 0}</Badge>
              </div>
              <Table<ChainPreviewRow>
                rows={c.preview ?? []}
                rowKey={(r, i) => r.model_id ?? String(i)}
                empty={<div className="muted hint">{t('common.empty')}</div>}
                columns={[
                  {
                    key: 'm',
                    label: t('llm.model'),
                    render: (r) => (
                      <>
                        <div>{r.display_name || r.model_name}</div>
                        <div className="muted hint">
                          {r.provider_name} · {t('pageUi.llm.priority')} {r.priority}
                        </div>
                      </>
                    ),
                  },
                  {
                    key: 'k',
                    label: t('llm.usableKeys'),
                    render: (r) => `${r.usable_keys ?? 0} / ${r.total_keys ?? 0}`,
                  },
                  {
                    key: 's',
                    label: t('llm.chainVerdict'),
                    render: (r) =>
                      r.available ? (
                        <Badge tone="ok">{t('llm.available')}</Badge>
                      ) : (
                        <Badge tone="bad">{r.unavailable_reason ?? t('common.unavailable')}</Badge>
                      ),
                  },
                ]}
              />
            </>
          )}
        </Async>
      </div>

      <ProviderModal
        open={addProv}
        mode="add"
        onClose={() => setAddProv(false)}
        busy={busyKey === 'prov:save'}
        onSave={(body) =>
          op('prov:save', async () => {
            const created = await api.post<{ id?: string }>('/api/llm/providers', body)
            // 一步加密钥：建完 provider 立即把 apiKey 加密入库
            const key = String(body.__api_key ?? '').trim()
            if (key && created?.id) {
              await api.post(
                `/api/llm/providers/${encodeURIComponent(created.id)}/keys`,
                { secret: key, label: t('outb.llm.defaultKeyLabel') },
              )
            }
            setAddProv(false)
            return key
              ? t('outb.llm.addedProvWithKey', { name: String(body.name) })
              : t('outb.llm.addedProv', { name: String(body.name) })
          })
        }
      />
      <ProviderModal
        open={!!editProv}
        mode="edit"
        prov={editProv}
        onClose={() => setEditProv(null)}
        busy={busyKey === 'prov:save'}
        onSave={(body) =>
          editProv
            ? op('prov:save', async () => {
                await api.patch(`/api/llm/providers/${encodeURIComponent(editProv.id)}`, body)
                setEditProv(null)
                return t('outb.llm.savedProv', { name: editProv.name ?? '' })
              })
            : undefined
        }
      />

      <Confirm
        open={!!delProv}
        danger
        busy={busyKey === `pvd:${delProv?.id ?? ''}`}
        title={t('llm.delProvTitle')}
        confirmLabel={t('llm.cascadeDelete')}
        onCancel={() => setDelProv(null)}
        onConfirm={() =>
          delProv &&
          void op(`pvd:${delProv.id}`, async () => {
            const r = await api.del<Dict>(`/api/llm/providers/${encodeURIComponent(delProv.id)}`)
            setDelProv(null)
            return t('llm.delResult', {
              keys: String(r.deleted_credentials ?? 0),
              models: String(r.deleted_models ?? 0),
            })
          })
        }
        body={
          delProv ? (
            <>
              <p>{t('llm.cascadeBody', {
                id: delProv.id,
                models: String(delProv.model_count ?? 0),
                keys: String(delProv.cred_count ?? 0),
              })}</p>
              <p className="muted hint">{t('llm.keysDestroyed')}</p>
            </>
          ) : null
        }
      />

      <ModelModal
        prov={addModelFor}
        busy={busyKey === 'model:add'}
        onClose={() => setAddModelFor(null)}
        onSave={(body) =>
          addModelFor &&
          op('model:add', async () => {
            await api.post(`/api/llm/providers/${encodeURIComponent(addModelFor.id)}/models`, body)
            setAddModelFor(null)
            return t('outb.llm.addedModel', { name: String(body.model_name) })
          })
        }
      />

      <KeyModal
        prov={addKeyFor}
        busy={busyKey === 'key:add'}
        onClose={() => setAddKeyFor(null)}
        onSave={(body) =>
          addKeyFor &&
          op('key:add', async () => {
            await api.post(`/api/llm/providers/${encodeURIComponent(addKeyFor.id)}/keys`, body)
            setAddKeyFor(null)
            return t('outb.llm.keyEncryptedSaved')
          })
        }
      />

      <RevealModal cred={revealTarget} onClose={() => setRevealTarget(null)} />
    </Card>
  )
}

function ProbeLog(props: { log: Dict[]; onCleared: () => void }) {
  const [clear, setClear] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)
  return (
    <>
      <div className="row" style={{ gap: 8, marginBottom: 4 }}>
        <strong style={{ fontSize: 13 }}>{t('llm.probeLog')}</strong>
        <Button
          size="sm"
          kind="ghost"
          busy={clear}
          onClick={() => {
            setClear(true)
            setErr(null)
            api
              .del('/api/llm/probe_log')
              .then(() => props.onCleared())
              .catch((e: unknown) => setErr(e instanceof ApiError ? e : new ApiError(0, String(e))))
              .finally(() => setClear(false))
          }}
        >
          {t('common.clear')}
        </Button>
      </div>
      {err && <ErrorBox error={err} onRetry={() => setErr(null)} />}
      <Table<Dict>
        rows={props.log}
        rowKey={(r, i) => `${String(r.ts)}-${i}`}
        empty={<div className="muted hint">{t('llm.noProbeLog')}</div>}
        columns={[
          { key: 'ts', label: t('common.time'), width: 150, render: (r) => fmtTime(r.ts) },
          {
            key: 'target',
            label: t('llm.target'),
            render: (r) => (
              <Mono>
                {String(r.target_type ?? '?')}:{String(r.target_id ?? '?')}
              </Mono>
            ),
          },
          {
            key: 'ok',
            label: t('llm.result'),
            width: 120,
            render: (r) => (
              <Row gap={4}>
                <Badge tone={r.ok ? 'ok' : 'bad'}>{t(r.ok ? 'pageUi.llm.result.ok' : 'pageUi.llm.result.fail')}</Badge>
                {r.http_status ? <Badge tone="neutral">{String(r.http_status)}</Badge> : null}
                {r.latency_ms ? <span className="muted hint">{String(r.latency_ms)}ms</span> : null}
              </Row>
            ),
          },
          {
            key: 'message',
            label: t('llm.message'),
            render: (r) => <span className="muted">{String(r.message ?? r.error_kind ?? '')}</span>,
          },
        ]}
      />
    </>
  )
}

function ProviderModal(props: {
  open: boolean
  mode: 'add' | 'edit'
  prov?: LlmProviderRow | null
  onClose: () => void
  onSave: (body: Dict) => void
  busy: boolean
}) {
  const p = props.prov
  const [name, setName] = useState('')
  const [kind, setKind] = useState('openai_compatible')
  const [baseUrl, setBaseUrl] = useState('')
  const [probeMode, setProbeMode] = useState('auto')
  const [interval, setIntervalV] = useState('300')
  const [timeout, setTimeoutV] = useState('15')
  const [note, setNote] = useState('')
  const [headers, setHeaders] = useState('')
  const [apiKey, setApiKey] = useState('')   // 新建时可一步填密钥
  const [ua, setUa] = useState('')           // 该 provider 自定义 User-Agent
  const [err, setErr] = useState<string | null>(null)

  // 编辑态按 provider 预填 (Modal 关闭时组件不卸载, 用 open+id 变化触发)。
  useEffect(() => {
    if (!props.open) return
    setErr(null)
    if (props.mode === 'edit' && p) {
      setName(p.name ?? '')
      setKind(p.kind ?? 'openai_compatible')
      setBaseUrl(p.base_url ?? '')
      setProbeMode(p.probe_mode ?? 'auto')
      setIntervalV(String(p.probe_interval_s ?? 300))
      setTimeoutV(String(p.probe_timeout_s ?? 15))
      setNote(p.note ?? '')
      const h = p.headers ?? {}
      setHeaders(Object.keys(h).length ? JSON.stringify(h, null, 2) : '')
      setApiKey('')
      setUa(typeof h['User-Agent'] === 'string' ? String(h['User-Agent']) : '')
    } else {
      setName('')
      setKind('openai_compatible')
      setBaseUrl('')
      setProbeMode('auto')
      setIntervalV('300')
      setTimeoutV('15')
      setNote('')
      setHeaders('')
      setApiKey('')
      setUa('')
    }
  }, [props.open, props.mode, p])

  let headersObj: Dict | undefined
  if (headers.trim()) {
    try {
      const o: unknown = JSON.parse(headers)
      if (!o || typeof o !== 'object' || Array.isArray(o)) throw new Error(t('outb.llm.errJsonObj'))
      headersObj = o as Dict
    } catch (e) {
      headersObj = undefined
      void e
    }
  }

  const submit = () => {
    if (props.mode === 'add' && (!name.trim() || !baseUrl.trim())) {
      setErr(t('outb.llm.errNameBaseReq'))
      return
    }
    if (headers.trim() && !headersObj) {
      setErr(t('outb.llm.errHeadersJson'))
      return
    }
    // UA 并入 headers（provider 级，优先于 headers 里的同名键）
    if (ua.trim()) {
      headersObj = { ...(headersObj ?? {}), 'User-Agent': ua.trim() }
    }
    const body: Dict = {}
    if (props.mode === 'add') {
      body.name = name.trim()
      body.kind = kind
      body.base_url = baseUrl.trim()
      body.probe_mode = probeMode
      body.probe_interval_s = Number(interval) || 300
      body.probe_timeout_s = Number(timeout) || 15
      if (note.trim()) body.note = note.trim()
      if (headersObj) body.headers = headersObj
      // 新建时可一步带密钥：用内部键传给上层 onSave，不透到后端 providers 接口
      if (apiKey.trim()) body.__api_key = apiKey.trim()
    } else {
      body.name = name.trim()
      body.kind = kind
      body.base_url = baseUrl.trim()
      body.probe_mode = probeMode
      body.probe_interval_s = Number(interval) || 300
      body.probe_timeout_s = Number(timeout) || 15
      body.note = note.trim()
      if (headersObj) body.headers = headersObj
    }
    props.onSave(body)
  }

  return (
    <Modal
      open={props.open}
      title={
        props.mode === 'add'
          ? t('llm.addProv')
          : `${t('llm.editProv')} · ${p?.id ?? ''}`
      }
      onClose={props.onClose}
      footer={
        <>
          <Button onClick={props.onClose} disabled={props.busy}>
            {t('common.cancel')}
          </Button>
          <Button kind="primary" busy={props.busy} onClick={submit}>
            {t('common.save')}
          </Button>
        </>
      }
    >
      {props.mode === 'add' && (
        <Field label={t('llm.presetField')} hint={t('llm.presetHint')}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
            {OFFICIAL_PRESETS.map((ps) => {
              const presetName = t(ps.nameKey)
              return (
                <Button
                  key={ps.nameKey}
                  onClick={() => {
                    setName(presetName)
                    setKind(ps.kind)
                    setBaseUrl(ps.baseUrl)
                  }}
                  disabled={props.busy}
                >
                  {presetName}
                </Button>
              )
            })}
          </div>
        </Field>
      )}
      <Field label={t('llm.nameField')}>
        <Input value={name} onChange={setName} disabled={props.busy} />
      </Field>
      <Field label={t('pageUi.llm.kind')}>
        <Select
          value={kind}
          onChange={setKind}
          options={PROVIDER_KINDS.map((k) => ({
            value: k.value,
            label: k.labelKey ? t(k.labelKey) : (k.label ?? k.value),
          }))}
          disabled={props.busy}
        />
      </Field>
      <Field
        label={t('pageUi.llm.baseUrl')}
        hint={t('llm.baseUrlHint')}
      >
        <Input
          value={baseUrl}
          onChange={setBaseUrl}
          placeholder="https://api.deepseek.com/v1"
          disabled={props.busy}
        />
      </Field>
      <Field label={t('llm.uaField')} hint={t('llm.uaHint')}>
        <Input
          value={ua}
          onChange={setUa}
          placeholder="Mozilla/5.0 ..."
          disabled={props.busy}
        />
      </Field>
      {props.mode === 'add' && (
        <Field
          label={t('llm.apiKeyField')}
          hint={t('llm.apiKeyHint')}
        >
          <Input
            type="password"
            value={apiKey}
            onChange={setApiKey}
            placeholder="sk-..."
            disabled={props.busy}
          />
        </Field>
      )}
      <Field label={t('llm.headersField')} hint={t('llm.headersHint')}>
        <Textarea value={headers} onChange={setHeaders} rows={3} disabled={props.busy} />
      </Field>
      <div className="grid" style={{ ['--grid-min' as string]: '160px' }}>
        <Field label={t('pageUi.llm.probeMode')}>
          <Select
            value={probeMode}
            onChange={setProbeMode}
            options={[
              { value: 'auto', label: t('pageUi.llm.probeAuto') },
              { value: 'models', label: t('pageUi.llm.probeModels') },
              { value: 'chat', label: t('pageUi.llm.probeChat') },
            ]}
            disabled={props.busy}
          />
        </Field>
        <Field label={t('pageUi.llm.probeInterval')} hint={t('growthUi.common.secondsRange', { min: 10, max: 86400 })}>
          <Input type="number" value={interval} onChange={setIntervalV} disabled={props.busy} />
        </Field>
        <Field label={t('pageUi.llm.probeTimeout')} hint={t('growthUi.common.secondsRange', { min: 3, max: 300 })}>
          <Input type="number" value={timeout} onChange={setTimeoutV} disabled={props.busy} />
        </Field>
      </div>
      <Field label={t('llm.noteField')}>
        <Input value={note} onChange={setNote} disabled={props.busy} />
      </Field>
      {err && <div className="errbox">{err}</div>}
    </Modal>
  )
}

function ModelModal(props: {
  prov: LlmProviderRow | null
  busy: boolean
  onClose: () => void
  onSave: (body: Dict) => void
}) {
  const [name, setName] = useState('')
  const [display, setDisplay] = useState('')
  const [enabled, setEnabled] = useState(false)
  const [priority, setPriority] = useState('100')
  const [maxTokens, setMaxTokens] = useState('2048')
  const [temp, setTemp] = useState('0.3')
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (!props.prov) return
    setName('')
    setDisplay('')
    setEnabled(false)
    setPriority('100')
    setMaxTokens('2048')
    setTemp('0.3')
    setErr(null)
  }, [props.prov])

  return (
    <Modal
      open={!!props.prov}
      title={`${t('llm.addModel')} · ${props.prov?.name ?? ''}`}
      onClose={props.onClose}
      footer={
        <>
          <Button onClick={props.onClose} disabled={props.busy}>
            {t('common.cancel')}
          </Button>
          <Button
            kind="primary"
            busy={props.busy}
            onClick={() => {
              if (!name.trim()) {
                setErr(t('llm.modelNameRequired'))
                return
              }
              props.onSave({
                model_name: name.trim(),
                display_name: display.trim() || null,
                enabled,
                priority: Number(priority) || 100,
                max_tokens: Number(maxTokens) || 2048,
                temperature: Number(temp) || 0.3,
              })
            }}
          >
            {t('llm.add')}
          </Button>
        </>
      }
    >
      <Field label={t('pageUi.llm.modelName')} hint={t('llm.modelNameHint')}>
        <Input value={name} onChange={setName} disabled={props.busy} placeholder="deepseek-chat" />
      </Field>
      <Field label={t('llm.displayNameField')}>
        <Input value={display} onChange={setDisplay} disabled={props.busy} />
      </Field>
      <Toggle
        checked={enabled}
        onChange={setEnabled}
        disabled={props.busy}
        label={t('llm.chainLabel')}
        hint={t('llm.chainToggleHint')}
      />
      <div className="grid" style={{ ['--grid-min' as string]: '140px' }}>
        <Field label={t('llm.priorityField')}>
          <Input type="number" value={priority} onChange={setPriority} disabled={props.busy} />
        </Field>
        <Field label={t('pageUi.llm.maxTokens')}>
          <Input type="number" value={maxTokens} onChange={setMaxTokens} disabled={props.busy} />
        </Field>
        <Field label={t('pageUi.llm.temperature')}>
          <Input type="number" value={temp} onChange={setTemp} disabled={props.busy} />
        </Field>
      </div>
      {err && <div className="errbox">{err}</div>}
    </Modal>
  )
}

function KeyModal(props: {
  prov: LlmProviderRow | null
  busy: boolean
  onClose: () => void
  onSave: (body: Dict) => void
}) {
  const [secret, setSecret] = useState('')
  const [label, setLabel] = useState('')
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (!props.prov) return
    setSecret('')
    setLabel('')
    setErr(null)
  }, [props.prov])

  return (
    <Modal
      open={!!props.prov}
      title={`${t('llm.importKey')} · ${props.prov?.name ?? ''}`}
      onClose={props.onClose}
      footer={
        <>
          <Button
            onClick={() => {
              setSecret('')
              props.onClose()
            }}
            disabled={props.busy}
          >
            {t('common.cancel')}
          </Button>
          <Button
            kind="primary"
            busy={props.busy}
            onClick={() => {
              const s = secret.trim()
              if (s.length < 8) {
                setErr(t('llm.keyTooShort'))
                return
              }
              props.onSave({ secret: s, label: label.trim() || null })
              setSecret('')
            }}
          >
            {t('llm.storeEncrypted')}
          </Button>
        </>
      }
    >
      <Field label={t('llm.secretField')}>
        <Input type="password" value={secret} onChange={setSecret} disabled={props.busy} />
      </Field>
      <Field label={t('llm.labelField')}>
        <Input value={label} onChange={setLabel} disabled={props.busy} placeholder={t('llm.labelPh')} />
      </Field>
      <div
        style={{
          border: '1px solid var(--warn)',
          borderRadius: 'var(--radius)',
          padding: '8px 10px',
          fontSize: 12.5,
        }}
      >
        <strong style={{ color: 'var(--warn)' }}>{t('llm.plainOnceTitle')}</strong>
        <ul style={{ margin: '5px 0 0', paddingLeft: 18 }}>
          <li>{t('llm.plainOnce1')}</li>
          <li>{t('llm.plainOnce2')}</li>
          <li>{t('llm.plainOnce3')}</li>
        </ul>
      </div>
      {err && <div className="errbox">{err}</div>}
    </Modal>
  )
}

/**
 * 密钥明文查看: 必须输入尾 4 位, 明文限时显示 (30s) 后自动清空并恢复掩码。
 * 期间不写任何前端存储; 关闭弹窗立即丢弃。
 */
function RevealModal(props: { cred: LlmCredRow | null; onClose: () => void }) {
  const [tail, setTail] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)
  const [plain, setPlain] = useState<{ secret: string; until: number } | null>(null)
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (!props.cred) return
    setTail('')
    setErr(null)
    setPlain(null)
  }, [props.cred])

  useEffect(() => {
    if (!plain) return
    const iv = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(iv)
  }, [plain])

  useEffect(() => {
    if (plain && Date.now() >= plain.until) setPlain(null)
  }, [now, plain])

  const left = plain ? Math.max(0, Math.round((plain.until - now) / 1000)) : 0
  const close = () => {
    setTail('')
    setPlain(null)
    setErr(null)
    props.onClose()
  }

  return (
    <Modal
      open={!!props.cred}
      title={
        <span>
          {t('llm.revealTitle')} · <Mono>{props.cred?.id ?? ''}</Mono>
        </span>
      }
      onClose={close}
      footer={
        <Button onClick={close} disabled={busy}>
          {t('common.close')}
        </Button>
      }
    >
      <div
        style={{
          border: '1px solid var(--bad)',
          borderRadius: 'var(--radius)',
          padding: '8px 10px',
          marginBottom: 10,
          fontSize: 12.5,
        }}
      >
        <strong style={{ color: 'var(--bad)' }}>{t('llm.auditTitle')}</strong>
        <div className="muted">{t('llm.auditHint')}</div>
      </div>

      {props.cred && (
        <div className="row" style={{ gap: 8, marginBottom: 8 }}>
          <span className="muted">{t('llm.masked')}</span>
          <Mono>{props.cred.secret_masked ?? '—'}</Mono>
        </div>
      )}

      {plain ? (
        <>
          <Row gap={8}>
            <Mono>{plain.secret}</Mono>
            <Badge tone="warn">{t('outb.llm.autoHideIn', { s: left })}</Badge>
          </Row>
          <div className="muted hint" style={{ marginTop: 4 }}>
            {t('llm.noShareHint')}
          </div>
        </>
      ) : (
        <Field label={t('llm.confirmTail', { n: props.cred?.secret_tail?.length ?? 0 })}>
          <Input
            value={tail}
            onChange={(v) => setTail(v.replace(/\D/g, '').slice(0, 4))}
            placeholder={t('llm.tail4')}
            disabled={busy}
          />
        </Field>
      )}

      {!plain && (
        <Button
          kind="primary"
          busy={busy}
          disabled={tail.length !== 4}
          onClick={() => {
            if (!props.cred) return
            setBusy(true)
            setErr(null)
            api
              .post<{ secret?: string }>(`/api/llm/keys/${encodeURIComponent(props.cred.id)}/reveal`, {
                confirm_tail: tail,
              })
              .then((r) => {
                setPlain({ secret: r.secret ?? '', until: Date.now() + 30000 })
                setTail('')
              })
              .catch((e: unknown) =>
                setErr(e instanceof ApiError ? e : new ApiError(0, String(e))),
              )
              .finally(() => setBusy(false))
          }}
        >
          {t('llm.showPlain')}
        </Button>
      )}

      {err && (
        <div style={{ marginTop: 8 }}>
          <ErrorBox error={err} onRetry={() => setErr(null)} />
        </div>
      )}
    </Modal>
  )
}

// ================================================================ 运行时
