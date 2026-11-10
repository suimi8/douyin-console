import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, useAction, useQuery } from '../api'
import type { ImConvRow } from './ConversationList'
import {
  Async,
  Badge,
  Button,
  Card,
  Confirm,
  CopyButton,
  ErrorBox,
  Field,
  Mono,
  Table,
  Textarea,
  Toggle,
} from './ui'
import { t } from '../i18n'

/**
 * ==================================================================
 *  发送面板 —— 默认 dry-run, 真发需四道闸门全开 + 显式勾选。
 *
 *  协议现状 (2026-10-18 端到端实测, 见 发信链路打通报告.md):
 *    - 走 HTTP POST /v1/message/send, **query 可以完全为空**
 *      (不需要 a_bogus / msToken / fp, 仅凭 cookie)
 *    - 正文是**明文 JSON**, 没有加密层
 *    - ticket 由服务端下发 (GET /v2/conversation/get_info_list),
 *      后端 auto_ticket=True 时自动取
 *    - ⚠ 缺 ticket 时服务端**仍返回 status=0 但消息不落库** —— 静默失败。
 *      后端已在取不到票时直接拦下, 前端不再重复判断。
 *
 *  安全设计 (相对旧版的关键变化):
 *    旧版把 dry_run 做成模块级常量、**完全没有**真发入口, 理由是
 *    "native 签名拿不到"。该前提已被实测推翻。
 *    现在保留真发能力, 但要求:
 *      1) dry_run 默认 true —— 点"预览"绝不发出任何数据
 *      2) 真发按钮需要先勾选"我确认发送" (armed), 否则按钮禁用
 *      3) 后端四道闸门 (allow_write / kill_switch / im.mode / confirm) 独立把关,
 *         前端不做替代判断, 只如实展示闸门状态
 *      4) 真发按钮在任何闸门不满足时禁用, 但**不替代**后端校验
 * ==================================================================
 */

interface ImGatesResp {
  gates?: Record<string, unknown>
  blocked_reasons?: string[]
}

interface ImSendResult {
  ok?: boolean
  sent?: boolean
  dry_run?: boolean
  conversation_id?: string
  conversation_short_id?: number
  message_preview?: {
    peer_uid?: string
    text?: string
    content_json?: Record<string, unknown>
    message_type?: number
    ticket_present?: boolean
    ticket_len?: number
    ticket_source?: string
    bytes?: number
  }
  request?: {
    method?: string
    url?: string
    query?: Record<string, string>
    note?: string
  }
  body?: { frame_bytes?: number; frame_hex?: string; frame_fields?: Record<string, unknown>; note?: string }
  response?: Record<string, unknown>
  gates?: Record<string, unknown>
  next_step?: string
}

function gate(gates: Record<string, unknown> | undefined, key: string): unknown {
  return gates ? gates[key] : undefined
}
function asBool(v: unknown): boolean | null {
  return typeof v === 'boolean' ? v : null
}
function asNum(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}
function asStr(v: unknown): string {
  if (typeof v === 'string') return v
  if (typeof v === 'number' || typeof v === 'boolean') return String(v)
  return ''
}

/** 一条闸门的展示定义。src 说明"这个值从哪来", 避免把回显当成真值。 */
interface GateDef {
  key: string
  /** i18n key，展示时翻译。 */
  labelKey: string
  /** i18n key，展示时翻译。 */
  srcKey: string
  /** true=该值为 true 时拦截; false=该值为 false 时拦截; null=非闸门, 仅展示。 */
  blockOnTrue: boolean | null
}
const GATE_DEFS: GateDef[] = [
  {
    key: 'security.allow_write',
    labelKey: 'im.gate.allowWrite.label',
    srcKey: 'im.gate.allowWrite.src',
    blockOnTrue: false,
  },
  {
    key: 'im.kill_switch',
    labelKey: 'im.gate.killSwitch.label',
    srcKey: 'im.gate.killSwitch.src',
    blockOnTrue: true,
  },
  {
    key: 'im.mode',
    labelKey: 'im.gate.mode.label',
    srcKey: 'im.gate.mode.src',
    blockOnTrue: null,
  },
  {
    key: 'im.rate_limit_per_min',
    labelKey: 'im.gate.rateLimit.label',
    srcKey: 'im.gate.rateLimit.src',
    blockOnTrue: null,
  },
  {
    key: 'im.daily_limit',
    labelKey: 'im.gate.dailyLimit.label',
    srcKey: 'im.gate.dailyLimit.src',
    blockOnTrue: null,
  },
  {
    key: 'im.require_human_confirm',
    labelKey: 'im.gate.humanConfirm.label',
    srcKey: 'im.gate.humanConfirm.src',
    blockOnTrue: true,
  },
]

export default function SendGatePanel(props: {
  accountId: string
  conversation: ImConvRow | null
}) {
  const [text, setText] = useState('')
  const [armed, setArmed] = useState(false)
  const [gateConfirm, setGateConfirm] = useState<null | 'open' | 'close'>(null)

  const gatesQ = useQuery(() => api.get<ImGatesResp>('/api/im/send/gates'), [], {
    intervalMs: 15000,
  })

  // 一键切换闸门：open = 允许真实发送（仍需在下方勾选确认），close = 恢复安全默认。
  // 走 PATCH /api/settings 且带 confirm=true（后端对高危开关要求显式确认）。
  const gatePatch = useAction((open: boolean) =>
    api.patch('/api/settings', {
      confirm: true,
      patch: open
        ? {
            'security.allow_write': true,
            'im.kill_switch': false,
            'im.mode': 'auto_whitelist',
            'im.require_human_confirm': false,
          }
        : {
            'im.kill_switch': true,
            'im.mode': 'draft',
            'im.require_human_confirm': true,
          },
    }),
  )

  const run = useAction(
    (args: { cid: string; peer: string; text: string; dryRun: boolean }) =>
      api.post<ImSendResult>('/api/im/send', {
        account_id: props.accountId || undefined,
        peer_uid: args.peer || undefined,
        conversation_id: args.cid,
        text: args.text,
        dry_run: args.dryRun,
        // confirm 只在真发时出现; 演练绝不带, 保证后端第一道闸门就能拦。
        ...(args.dryRun ? {} : { confirm: true }),
        auto_ticket: true,
      }),
  )

  const blocked = gatesQ.data?.blocked_reasons ?? []
  const cid = props.conversation?.conversation_id ?? ''
  const peer = props.conversation?.peer_uid ?? ''
  const trimmed = text.trim()
  const ready = !!cid && !!trimmed && !run.busy

  // 后端闸门是否满足 —— 仅用于禁用按钮, 不替代后端校验
  const g = gatesQ.data?.gates
  const gatesOpen =
    asBool(gate(g, 'security.allow_write')) === true &&
    asBool(gate(g, 'im.kill_switch')) === false &&
    asStr(gate(g, 'im.mode')) !== 'draft' &&
    asBool(gate(g, 'im.require_human_confirm')) === false

  const canSendReal = ready && armed && gatesOpen && !run.busy
  const denied = run.error?.status === 403 || run.error?.status === 409
  const res = run.result

  function resetArm() {
    setArmed(false)
    run.clear()
  }

  return (
    <Card title={t('im.send.title')} subtitle={t('im.send.subtitle')}>
      {/* ---------------- 闸门状态: 永远显示 ---------------- */}
      <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>
        {t('im.send.gatesTitle')}
      </div>
      <Async loading={gatesQ.loading} error={gatesQ.error} data={gatesQ.data} onRetry={gatesQ.reload}>
        {(d) => (
          <>
            <div>
              {GATE_DEFS.map((def) => {
                const v = gate(d.gates, def.key)
                const b = asBool(v)
                const n = asNum(v)
                const s = asStr(v)
                const blocking =
                  def.blockOnTrue === null
                    ? def.key === 'im.mode'
                      ? s === 'draft'
                      : false
                    : b !== null && b === def.blockOnTrue
                const tone = blocking
                  ? 'bad'
                  : b === null && def.blockOnTrue === null
                    ? 'neutral'
                    : 'ok'
                return (
                  <div
                    key={def.key}
                    style={{
                      display: 'flex',
                      gap: 8,
                      alignItems: 'center',
                      flexWrap: 'wrap',
                      padding: '4px 0',
                      borderBottom: '1px solid var(--line)',
                    }}
                  >
                    <div style={{ minWidth: 210, flex: 1 }}>
                      <div>{t(def.labelKey)}</div>
                      <div className="muted hint">{t(def.srcKey)}</div>
                    </div>
                    {b !== null ? (
                      <Toggle
                        checked={b}
                        disabled
                        onChange={() => undefined}
                        label={String(b)}
                        hint={def.blockOnTrue === null ? t('im.gate.displayOnly') : undefined}
                      />
                    ) : (
                      <Badge tone="neutral">{n !== null ? String(n) : s || '—'}</Badge>
                    )}
                    <Badge tone={tone}>
                      {blocking
                        ? t('im.gate.block')
                        : def.blockOnTrue === null
                          ? t('im.gate.displayOnly')
                          : t('im.gate.pass')}
                    </Badge>
                  </div>
                )
              })}
            </div>

            {(d.blocked_reasons ?? []).length > 0 ? (
              <div className="errbox" role="alert" style={{ marginTop: 10 }}>
                <div className="errbox-hd">
                  <strong>{t('im.send.blockedTitle')}</strong>
                </div>
                <ul>
                  {(d.blocked_reasons ?? []).map((r, i) => (
                    <li key={i}>{r}</li>
                  ))}
                </ul>
                <div className="hstack" style={{ marginTop: 8 }}>
                  <Button size="sm" kind="primary" busy={gatePatch.busy}
                          onClick={() => setGateConfirm('open')}>
                    {t('im.send.allowReal')}
                  </Button>
                  <Link className="btn btn-sm" to="/settings">
                    {t('im.send.gotoSettings')}
                  </Link>
                  <span className="muted hint">
                    {t('im.send.needText')}
                  </span>
                </div>
                {gatePatch.error && <ErrorBox error={gatePatch.error} />}
              </div>
            ) : (
              <div className="hstack" style={{ marginTop: 10 }}>
                <Badge tone="ok">{t('im.send.allOpen')}</Badge>
                <Button
                  size="sm"
                  kind="ghost"
                  busy={gatePatch.busy}
                  onClick={() => setGateConfirm('close')}
                >
                  {t('im.send.restore')}
                </Button>
              </div>
            )}
          </>
        )}
      </Async>

      {/* ---------------- 输入 ---------------- */}
      <div style={{ marginTop: 12 }}>
        <Field label={t('im.send.fieldLabel')} hint={t('im.send.fieldHint')}>
          <Textarea
            value={text}
            onChange={(v) => {
              setText(v)
              if (armed) setArmed(false)
            }}
            rows={4}
            placeholder={t('im.send.placeholder')}
            disabled={run.busy}
          />
        </Field>
        <div className="muted hint" style={{ marginTop: 4 }}>
          {t('im.send.target', { cid: cid || t('im.send.targetNone') })}
          {peer ? (
            <>
              {' '}
              · peer <Mono>{peer}</Mono>
            </>
          ) : null}
        </div>
        <div className="row" style={{ gap: 8, marginTop: 8 }}>
          <Button
            kind="primary"
            busy={run.busy}
            disabled={!ready}
            onClick={() => {
              run.clear()
              void run.run({ cid, peer, text: trimmed, dryRun: true })
            }}
          >
            {t('im.send.preview')}
          </Button>
          <Button kind="ghost" onClick={gatesQ.reload} disabled={gatesQ.loading}>
            {t('im.send.refreshGates')}
          </Button>
        </div>
      </div>

      {/* ---------------- 真发区 ---------------- */}
      <div
        style={{
          border: '1px solid var(--line)',
          borderRadius: 'var(--radius)',
          padding: '10px 12px',
          marginTop: 12,
          background: 'var(--bg2)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
          <strong style={{ fontSize: 13 }}>{t('im.send.realTitle')}</strong>
          <Badge tone={gatesOpen ? 'ok' : 'warn'}>
            {gatesOpen ? t('im.send.gatesOpen') : t('im.send.gatesNotMet')}
          </Badge>
        </div>
        <div className="muted hint" style={{ marginBottom: 8 }}>
          {t('im.send.realNote')}
        </div>
        <div style={{ marginBottom: 8 }}>
          <Toggle
            checked={armed}
            onChange={setArmed}
            disabled={run.busy || !gatesOpen}
            label={armed ? t('im.send.armed') : t('im.send.armedLabel')}
            hint={gatesOpen ? undefined : t('im.send.armedHint')}
          />
        </div>
        <Button
          kind="danger"
          busy={run.busy}
          disabled={!canSendReal}
          onClick={() => {
            run.clear()
            void run.run({ cid, peer, text: trimmed, dryRun: false })
          }}
        >
          {t('im.send.realTitle')}
        </Button>
        {!armed && (
          <div className="muted hint" style={{ marginTop: 6 }}>
            {t('im.send.needArm')}
          </div>
        )}
      </div>

      {/* ---------------- 错误 ---------------- */}
      {denied && (
        <div className="errbox" role="alert" style={{ marginTop: 8 }}>
          <div className="errbox-hd">
            <strong>{t('im.send.deniedTitle', { status: run.error?.status ?? '—' })}</strong>
            <CopyButton
              label={t('im.send.copyReason')}
              text={[run.error?.message ?? '', ...blocked].join('\n')}
            />
          </div>
          <ul>
            <li>{run.error?.message ?? t('im.send.unknownError')}</li>
            {blocked.map((r, i) => (
              <li key={i}>blocked_reasons: {r}</li>
            ))}
          </ul>
        </div>
      )}
      {run.error && !denied && (
        <div style={{ marginTop: 8 }}>
          <ErrorBox error={run.error} onRetry={resetArm} />
        </div>
      )}

      {/* ---------------- 结果 ---------------- */}
      {res && (
        <div style={{ marginTop: 12, borderTop: '1px solid var(--line)', paddingTop: 10 }}>
          <div className="row" style={{ gap: 6 }}>
            {res.sent === true ? (
              <Badge tone="bad">{t('im.send.sentTrue')}</Badge>
            ) : (
              <Badge tone="ok">{t('im.send.dryDone')}</Badge>
            )}
            <Badge tone="info">dry_run={String(res.dry_run ?? true)}</Badge>
            {res.message_preview?.ticket_present ? (
              <Badge tone="ok">
                {t('im.send.ticket', {
                  n: res.message_preview.ticket_len ?? '—',
                  src: res.message_preview.ticket_source ?? 'caller',
                })}
              </Badge>
            ) : (
              <Badge tone="warn">{t('im.send.noTicket')}</Badge>
            )}
          </div>
          <div style={{ marginTop: 6, fontSize: 12.5 }}>
            <div>
              conversation_id: <Mono>{res.conversation_id ?? cid}</Mono>
            </div>
            {res.conversation_short_id != null && (
              <div>
                conversation_short_id: <Mono>{res.conversation_short_id}</Mono>
              </div>
            )}
            <div>message_type: {res.message_preview?.message_type ?? '—'}</div>
            <div>{t('im.send.bytes', { n: res.message_preview?.bytes ?? '—' })}</div>
          </div>

          {res.message_preview?.content_json && (
            <div style={{ marginTop: 6 }}>
              <div className="muted hint">{t('im.send.contentLabel')}</div>
              <div className="row" style={{ gap: 6, marginTop: 2 }}>
                <Mono>{JSON.stringify(res.message_preview.content_json)}</Mono>
                <CopyButton
                  label={t('im.send.copy')}
                  text={JSON.stringify(res.message_preview.content_json)}
                />
              </div>
            </div>
          )}

          {res.request && (
            <div style={{ marginTop: 6 }}>
              <div className="muted hint">
                {t('im.send.requestLabel', {
                method: res.request.method ?? '—',
                url: res.request.url ?? '—',
                query: JSON.stringify(res.request.query ?? {}),
              })}
            </div>
              {res.request.note && (
                <div className="muted hint">{res.request.note}</div>
              )}
            </div>
          )}

          {res.sent === true && res.response && (
            <div style={{ marginTop: 6 }}>
              <div className="muted hint">{t('im.send.responseLabel')}</div>
              <div className="row" style={{ gap: 6, marginTop: 2 }}>
                <Mono>{JSON.stringify(res.response)}</Mono>
                <CopyButton label={t('im.send.copy')} text={JSON.stringify(res.response)} />
              </div>
            </div>
          )}

          <div style={{ marginTop: 6 }}>
            <div className="muted hint">
              {t('im.send.bodyPreview', { n: res.body?.frame_bytes ?? '?' })}
            </div>
            <div className="row" style={{ gap: 6, marginTop: 2 }}>
              <Mono>{res.body?.frame_hex || '—'}</Mono>
              <CopyButton label={t('im.send.copyHex')} text={res.body?.frame_hex ?? ''} />
            </div>
          </div>
          <div style={{ marginTop: 6 }}>
            <FrameFields data={res.body?.frame_fields ?? {}} />
          </div>
          {res.next_step && (
            <div className="muted hint" style={{ marginTop: 6 }}>
              {t('im.send.nextStep', { s: res.next_step })}
            </div>
          )}
        </div>
      )}
      {!res && (
        <div className="muted hint" style={{ marginTop: 8 }}>
          {t('im.send.blockedNow', {
            s: blocked.length ? blocked.join(' / ') : t('im.send.blockedNone'),
          })}
        </div>
      )}
      <div className="muted hint" style={{ marginTop: 6 }}>
        {t('im.send.gatesSource')}
        {props.accountId
          ? t('im.send.account', { id: props.accountId })
          : t('im.send.noAccountHint')}
      </div>

      <Confirm
        open={gateConfirm === 'open'}
        title={t('im.send.confirmTitle')}
        danger
        confirmLabel={t('im.send.confirmOpen')}
        busy={gatePatch.busy}
        body={
          <div className="stack-sm">
            <div>{t('im.send.confirmBody')}</div>
            <div className="muted">{t('im.send.confirmNote')}</div>
          </div>
        }
        onConfirm={() => {
          void gatePatch.run(true).then(() => {
            setGateConfirm(null)
            gatesQ.reload()
          })
        }}
        onCancel={() => setGateConfirm(null)}
      />
      <Confirm
        open={gateConfirm === 'close'}
        title={t('im.send.restoreTitle')}
        confirmLabel={t('im.send.restoreBtn')}
        busy={gatePatch.busy}
        body={<div>{t('im.send.restoreBody')}</div>}
        onConfirm={() => {
          void gatePatch.run(false).then(() => {
            setGateConfirm(null)
            gatesQ.reload()
          })
        }}
        onCancel={() => setGateConfirm(null)}
      />
    </Card>
  )
}

/** body 字段: key 是 protobuf field 号, 直接当表格行渲染。 */
function FrameFields(props: { data: Record<string, unknown> }) {
  const rows = Object.entries(props.data).map(([k, v]) => ({ field: k, value: v }))
  return (
    <Table<{ field: string; value: unknown }>
      rows={rows}
      rowKey={(r) => r.field}
      empty={<div className="muted hint">{t('im.send.frameEmpty')}</div>}
      columns={[
        { key: 'field', label: t('im.send.frameField'), width: 90, render: (r) => <Mono>{r.field}</Mono> },
        {
          key: 'value',
          label: t('im.send.frameValue'),
          render: (r) => <span className="muted">{asStr(r.value)}</span>,
        },
      ]}
    />
  )
}
