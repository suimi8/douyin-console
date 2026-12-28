import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, api, useAction, useQuery } from '../api'
import type { ImConvRow } from './ConversationList'
import { toast } from './Toast'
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
import { t, useLang } from '../i18n'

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
  real_dm_send_enabled?: boolean
  transport_status?: {
    active_transport?: string
    active_label?: string
    browser_channel?: { available?: boolean; executable_path?: string; reason?: string }
    desktop_im?: { has_state?: boolean; matched_uid?: boolean }
  }
}

interface ImSendResult {
  ok?: boolean
  sent?: boolean
  dry_run?: boolean
  transport?: string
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

function localizedGateValue(key: string, value: unknown): string {
  const raw = asStr(value)
  if (key !== 'im.mode') return raw || '—'
  const modes: Record<string, string> = {
    draft: t('growthUi.gate.modeDraftValue'),
    auto_whitelist: t('growthUi.gate.modeWhitelistValue'),
    auto_full: t('growthUi.gate.modeFullValue'),
  }
  return Object.prototype.hasOwnProperty.call(modes, raw) ? `${modes[raw]} (${raw})` : raw || '—'
}

function activeTransportLabel(transport?: string, fallback?: string): string {
  const labels: Record<string, string> = {
    browser_web_ui: t('growthUi.gate.browserTransport'),
    desktop: t('growthUi.gate.desktopTransport'),
    protocol_only: t('growthUi.gate.protocolTransport'),
  }
  return transport && Object.prototype.hasOwnProperty.call(labels, transport) ? labels[transport] : fallback || ''
}

/** 一条闸门的展示定义。src 说明"这个值从哪来", 避免把回显当成真值。 */
interface GateDef {
  key: string
  /** i18n key 或直接文本。 */
  labelKey?: string
  label?: string
  srcKey?: string
  src?: string
  /** true=该值为 true 时拦截; false=该值为 false 时拦截; null=非布尔闸门/仅展示。 */
  blockOnTrue: boolean | null
  /** 仅展示类指标（限频/日限额），不参与放行/拦截判定。 */
  displayOnly?: boolean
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
    key: 'im.allow_protocol_send',
    labelKey: 'outb.send.protoLabel',
    srcKey: 'outb.send.protoSrc',
    blockOnTrue: false,
  },
  {
    key: 'im.require_human_confirm',
    labelKey: 'im.gate.humanConfirm.label',
    srcKey: 'im.gate.humanConfirm.src',
    blockOnTrue: true,
  },
  {
    key: 'im.rate_limit_per_min',
    labelKey: 'im.gate.rateLimit.label',
    srcKey: 'im.gate.rateLimit.src',
    blockOnTrue: null,
    displayOnly: true,
  },
  {
    key: 'im.daily_limit',
    labelKey: 'im.gate.dailyLimit.label',
    srcKey: 'im.gate.dailyLimit.src',
    blockOnTrue: null,
    displayOnly: true,
  },
]

export default function SendGatePanel(props: {
  accountId: string
  conversation: ImConvRow | null
  onGatesChanged?: () => void
}) {
  useLang()
  const [text, setText] = useState('')
  const [armed, setArmed] = useState(false)
  const [gateConfirm, setGateConfirm] = useState<null | 'open' | 'close'>(null)

  const gatesQ = useQuery(() => api.get<ImGatesResp>('/api/im/send/gates'), [], {
    intervalMs: 15000,
  })

  // 一键切换闸门：open = 同步放行全部 5 道真发闸门（仍需在下方勾选确认），close = 恢复安全默认。
  // 走 PATCH /api/settings 且开启时带 confirm=true（后端对高危开关要求显式确认）。
  const gatePatch = useAction(async (open: boolean) => {
    try {
      const r = await api.patch<{
        ok?: boolean
        results?: { path?: string; key?: string; ok?: boolean; error?: string }[]
      }>('/api/settings', {
        confirm: open,
        patch: open
          ? {
              'security.allow_write': true,
              'im.kill_switch': false,
              'im.mode': 'auto_whitelist',
              'im.allow_protocol_send': true,
              'im.require_human_confirm': false,
            }
          : {
              'im.allow_protocol_send': false,
              'im.kill_switch': true,
              'im.mode': 'draft',
              'im.require_human_confirm': true,
            },
      })
      const bad = (r.results ?? []).filter((it) => it.ok === false)
      if (bad.length > 0) {
        const detail = bad
          .map((b) => [b.path || b.key, b.error || t('outb.send.updateFailed')].filter(Boolean).join(': '))
          .join('; ')
        throw new Error(detail || t('outb.send.gateUpdateFailed'))
      }
      toast.success(
        open
          ? t('outb.send.gateOpenedToast')
          : t('outb.send.gateClosedToast'),
        { title: t('outb.send.gateUpdatedTitle') },
      )
      return r
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e || t('outb.send.gateUpdateFailed'))
      toast.error(msg, { title: t('outb.send.gateFailedTitle') })
      throw e
    }
  })

  const run = useAction(
    async (args: { cid: string; peer: string; text: string; dryRun: boolean }) => {
      try {
        const r = await api.post<ImSendResult>('/api/im/send', {
          account_id: props.accountId || undefined,
          peer_uid: args.peer || undefined,
          peer_sec_uid: props.conversation?.peer_sec_uid || undefined,
          peer_nickname: props.conversation?.nickname || undefined,
          conversation_id: args.cid,
          text: args.text,
          dry_run: args.dryRun,
          // confirm 只在真发时出现; 演练绝不带, 保证后端第一道闸门就能拦。
          ...(args.dryRun ? {} : { confirm: true }),
          auto_ticket: true,
        })
        if (!args.dryRun && r?.sent) {
          const viaMap: Record<string, string> = {
            browser_web_ui: t('outb.send.viaBrowser'),
            desktop: t('outb.send.viaDesktop'),
            cdp: t('outb.send.viaCdp'),
            http: t('outb.send.viaHttp'),
          }
          const via = r.transport ? viaMap[r.transport] || r.transport : ''
          toast.success(via ? t('outb.send.sentViaToast', { via }) : t('outb.send.sentToast'))
        }
        return r
      } catch (e: unknown) {
        if (!args.dryRun) {
          const clean = (s: string) => s.replace(/^error:\s*/i, '').trim()
          const d = e instanceof ApiError && e.detail && typeof e.detail === 'object'
            ? (e.detail as Record<string, unknown>)
            : null
          const reason = (typeof d?.reason === 'string' && d.reason.trim() ? clean(d.reason) : '')
            || (typeof d?.error === 'string' && d.error.trim() ? clean(d.error) : '')
            || (e instanceof ApiError && e.errors.length ? e.errors.map((s) => clean(String(s ?? ''))).filter(Boolean).join(' · ') : '')
            || (e instanceof Error ? clean(e.message) : t('outb.send.sendFailed'))
          toast.error(reason, { title: t('outb.send.sendFailedTitle') })
        }
        throw e
      }
    },
  )

  const blocked = gatesQ.data?.blocked_reasons ?? []
  const cid = props.conversation?.conversation_id ?? ''
  const peer = props.conversation?.peer_uid ?? ''
  const trimmed = text.trim()
  const ready = !!cid && !!trimmed && !run.busy

  // 后端 5 道真实闸门是否全部满足 —— 仅用于禁用按钮与状态展示, 不替代后端校验
  const g = gatesQ.data?.gates
  const allFiveOpen =
    asBool(gate(g, 'security.allow_write')) === true &&
    asBool(gate(g, 'im.kill_switch')) === false &&
    asStr(gate(g, 'im.mode')) !== 'draft' &&
    asStr(gate(g, 'im.mode')) !== '' &&
    asBool(gate(g, 'im.allow_protocol_send')) === true &&
    asBool(gate(g, 'im.require_human_confirm')) === false
  const gatesOpen =
    typeof gatesQ.data?.real_dm_send_enabled === 'boolean'
      ? gatesQ.data.real_dm_send_enabled && allFiveOpen
      : allFiveOpen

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
            {d.transport_status?.active_label && (
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: 8,
                  padding: '8px 12px',
                  marginBottom: 10,
                  borderRadius: 8,
                  border: '1px solid var(--line)',
                  background: 'var(--bg2)',
                  fontSize: 12.5,
                }}
              >
                <div>
                  <strong>{t('outb.send.activeChannel')}</strong>
                  <span>{activeTransportLabel(d.transport_status.active_transport, d.transport_status.active_label)}</span>
                </div>
                <Badge tone={d.transport_status.active_transport === 'protocol_only' ? 'warn' : 'ok'}>
                  {d.transport_status.active_transport === 'browser_web_ui'
                    ? t('outb.send.browserReady')
                    : d.transport_status.active_transport === 'desktop'
                      ? t('outb.send.desktopReady')
                      : t('outb.send.protocolFallback')}
                </Badge>
              </div>
            )}
            <div>
              {GATE_DEFS.map((def) => {
                const v = gate(d.gates, def.key)
                const b = asBool(v)
                const n = asNum(v)
                const s = asStr(v)
                const isModeGate = def.key === 'im.mode'
                const blocking = def.displayOnly
                  ? false
                  : isModeGate
                    ? (!s || s === 'draft')
                    : def.blockOnTrue === false
                      ? b !== true
                      : b === true
                const tone = def.displayOnly
                  ? 'neutral'
                  : blocking
                    ? 'bad'
                    : 'ok'
                const labelText = def.labelKey ? t(def.labelKey) : (def.label ?? def.key)
                const srcText = def.srcKey ? t(def.srcKey) : (def.src ?? '')
                return (
                  <div
                    key={def.key}
                    style={{
                      display: 'flex',
                      gap: 8,
                      alignItems: 'center',
                      flexWrap: 'wrap',
                      padding: '5px 0',
                      borderBottom: '1px solid var(--line)',
                    }}
                  >
                    <div style={{ minWidth: 210, flex: 1 }}>
                      <div>{labelText}</div>
                      {srcText && <div className="muted hint">{srcText}</div>}
                    </div>
                    {b !== null ? (
                      <Toggle
                        checked={b}
                        disabled
                        onChange={() => undefined}
                        label={b ? t('growthUi.common.enabled') : t('growthUi.common.disabled')}
                        hint={def.displayOnly ? t('im.gate.displayOnly') : undefined}
                      />
                    ) : (
                      <Badge tone="neutral">{n !== null ? String(n) : localizedGateValue(def.key, s)}</Badge>
                    )}
                    <Badge tone={tone}>
                      {def.displayOnly
                        ? t('im.gate.displayOnly')
                        : blocking
                          ? t('im.gate.block')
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
                    {t('outb.send.fiveGatesHint')}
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
              {t('growthUi.gate.peerLabel')}<Mono>{peer}</Mono>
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
            <div>
              {t('outb.send.confirmOpenBody')}
            </div>
            <div className="muted">{t('im.send.confirmNote')}</div>
            <div className="im-confirm-risk">
              {t('outb.send.confirmOpenRisk')}
            </div>
          </div>
        }
        onConfirm={() => {
          void gatePatch.run(true).then((r) => {
            if (!r) return
            setGateConfirm(null)
            gatesQ.reload()
            props.onGatesChanged?.()
          })
        }}
        onCancel={() => setGateConfirm(null)}
      />
      <Confirm
        open={gateConfirm === 'close'}
        title={t('im.send.restoreTitle')}
        confirmLabel={t('im.send.restoreBtn')}
        busy={gatePatch.busy}
        body={
          <div>
            {t('outb.send.confirmCloseBody')}
          </div>
        }
        onConfirm={() => {
          void gatePatch.run(false).then((r) => {
            if (!r) return
            setGateConfirm(null)
            gatesQ.reload()
            props.onGatesChanged?.()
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
