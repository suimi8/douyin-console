// 高危安全开关集中区块。
//
// 为什么要独立成块: 这 4 个开关的后果远大于普通设置, 混在一堆"轮询间隔"里
// 会被顺手点掉。这里强制: 当前值 + 后果说明 + 开启前 Confirm。
//
// 后端契约 (console/settings.py Settings.set):
//   1. security.allow_write / security.allow_order / plugins.full_trust
//      置 true 时 by="api" 会被拒, 必须 confirm=true (SettingsPatch.confirm)。
//   2. im.kill_switch 不在确认名单里, 但语义上"关掉它 = 允许发送",
//      方向与另外三个相反, 所以 UI 照样要求二次确认。
//   3. PATCH 恒 HTTP 200, 拒绝信息在 results[].error 里, 必须逐条看。

import { useState } from 'react'
import { ApiError, api } from '../api'
import { Badge, Button, Card, Confirm, ErrorBox, Loading, Mono, Toggle } from './ui'
import { t } from '../i18n'

// ---------------------------------------------------------------- 共享类型

export interface SettingsPatchItem {
  ok?: boolean
  path?: string
  old?: unknown
  new?: unknown
  error?: string
  hint?: string
  revision?: number
}

/** GET/PATCH /api/settings 的真实响应形状 (console/api.py settings_patch)。 */
export interface SettingsPatchResp {
  revision?: number
  applied?: number
  rejected?: number
  results?: SettingsPatchItem[]
}

export interface SettingsPanelField {
  path: string
  key: string
  value: unknown
  type?: string
  min?: number | null
  max?: number | null
  danger?: boolean
}

export interface SettingsPanelCategory {
  key: string
  label?: string
  desc?: string
  /** 后端提供的英文标签 (前端 i18n 英文模式用) */
  label_en?: string | null
  desc_en?: string | null
  fields?: SettingsPanelField[]
}

export interface SettingsPanelResp {
  revision?: number
  categories?: SettingsPanelCategory[]
  danger_flags?: Record<string, boolean>
}

/** 把 results[] 里被拒的条目摘出来 —— HTTP 200 不代表全部生效。 */
export function collectRejections(resp: SettingsPatchResp | null | undefined): string[] {
  const out: string[] = []
  for (const r of resp?.results ?? []) {
    if (r.ok === true) continue
    const head = [r.path, r.error].filter(Boolean).join(': ')
    out.push(r.hint ? `${head} —— ${r.hint}` : head || '未知拒绝原因')
  }
  return out
}

/** 一次 PATCH, 返回"哪些没生效"。调用方必须处理 rejections, 不能只看 HTTP 码。 */
export async function patchSettings(
  patch: Record<string, unknown>,
  confirm: boolean,
): Promise<{ rejections: string[]; revision: number | null }> {
  // body 必须是 {patch: {...}} —— 直接发扁平 key-value 后端会收到空 patch。
  const resp = await api.patch<SettingsPatchResp>('/api/settings', { patch, confirm })
  return {
    rejections: collectRejections(resp),
    revision: typeof resp.revision === 'number' ? resp.revision : null,
  }
}

// ---------------------------------------------------------------- 风险定义

export interface HighRiskDef {
  path: string
  label: string
  /** 哪个取值方向属于"危险动作"。 */
  riskyWhen: 'on' | 'off'
  effect: string
  defaultText: string
}

/**
 * 后端 settings.py 只把前 3 个列入 confirm 名单, 但 im.kill_switch 语义相反
 * (true = 禁止发送), 关闭它才是危险动作 —— 4 个都要 Confirm。
 */
export const HIGH_RISK: HighRiskDef[] = [
  {
    path: 'security.allow_write',
    label: '允许写库 (security.allow_write)',
    riskyWhen: 'on',
    effect: '打开后所有写操作 (发消息/下单/插件 write:store) 才被放行, 误操作会真实落库。',
    defaultText: '默认 false',
  },
  {
    path: 'security.allow_order',
    label: '允许下单 (security.allow_order)',
    riskyWhen: 'on',
    effect: '打开后才进入下单判定, 但它本身还不够 —— 必须与 allow_write 同时为 true 才会真下单 (双重锁)。',
    defaultText: '默认 false',
  },
  {
    path: 'plugins.full_trust',
    label: '插件完全信任 (plugins.full_trust)',
    riskyWhen: 'on',
    effect: '打开后插件不再受清单权限限制 (文件/网络/任意 JS 全部放行), 一个恶意插件即可读取本机任意文件。',
    defaultText: '默认 false',
  },
  {
    path: 'im.kill_switch',
    label: '私信急停 (im.kill_switch)',
    riskyWhen: 'off',
    effect: '命名反直觉: true = 禁止发送。关掉它才是危险动作 —— 解除急停后, 满足其它闸门时私信会被真实发出。',
    defaultText: '默认 true (禁止发送)',
  },
]

export function riskOf(path: string): HighRiskDef | undefined {
  return HIGH_RISK.find((d) => d.path === path)
}

/** 这次改动是否落在危险方向上。 */
export function isRiskyChange(path: string, next: boolean): boolean {
  const d = riskOf(path)
  if (!d) return false
  return d.riskyWhen === 'on' ? next === true : next === false
}

export function riskyPathsOf(patch: Record<string, unknown>): HighRiskDef[] {
  return Object.entries(patch)
    .filter(([p, v]) => typeof v === 'boolean' && isRiskyChange(p, v))
    .map(([p]) => riskOf(p))
    .filter((d): d is HighRiskDef => !!d)
}

// ---------------------------------------------------------------- 组件

export default function SecuritySwitches(props: {
  loading: boolean
  error: unknown
  onRetry: () => void
  /** path -> 当前值; 缺 key 表示后端没这个字段。 */
  values: Record<string, boolean | undefined>
  /** danger_flags.allow_order = 双重锁合成后的真实下单能力 (allow_write && allow_order)。 */
  orderReady: boolean | undefined
  /** danger_flags.snapshot 里的原始 allow_order 开关值。 */
  allowOrderSwitch: boolean | undefined
  onApplied: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)
  const [rejects, setRejects] = useState<string[]>([])
  const [pending, setPending] = useState<{ path: string; next: boolean } | null>(null)

  const allowWrite = props.values['security.allow_write'] === true
  const fullTrust = props.values['plugins.full_trust'] === true
  const kill = props.values['im.kill_switch']
  const sendBlocked = kill === true

  const send = async (path: string, next: boolean, confirm: boolean) => {
    setBusy(true)
    setErr(null)
    setRejects([])
    try {
      const r = await patchSettings({ [path]: next }, confirm)
      if (r.rejections.length) {
        // 后端 HTTP 200 但逐条拒绝 —— 原样展示, 不做美化。
        setRejects(r.rejections)
      } else {
        props.onApplied()
      }
    } catch (e) {
      setErr(e instanceof ApiError ? e : new ApiError(0, String(e)))
    } finally {
      setBusy(false)
      setPending(null)
    }
  }

  const request = (path: string, next: boolean) => {
    if (next === (props.values[path] === true)) return
    if (isRiskyChange(path, next)) setPending({ path, next })
    else void send(path, next, false)
  }

  const posture = allowWrite
    ? { tone: 'bad' as const, text: '宽松: 写库已开 (security.allow_write=true)' }
    : { tone: 'ok' as const, text: '安全: 全部写操作被禁止 (仅只读)' }

  return (
    <Card
      title={t('set.danger.title')}
      subtitle="PATCH /api/settings · 高危开关开启需 confirm=true, 关闭不需要"
      actions={
        <>
          <Badge tone={posture.tone}>{posture.text}</Badge>
          <Button size="sm" kind="ghost" busy={props.loading} onClick={props.onRetry}>
            {t('common.refresh')}
          </Button>
        </>
      }
    >
      {props.error ? (
        <ErrorBox error={props.error} onRetry={props.onRetry} />
      ) : props.loading ? (
        <Loading label={t('sec.loading')} />
      ) : (
        <>
            <div className="muted hint" style={{ marginBottom: 10, fontSize: 12.5 }}>
              {t('sec.send.banner')}
            </div>
            {/* 双重锁: 真实下单能力 = allow_write && allow_order */}
            <div
              style={{
                border: '1px solid var(--warn)',
                borderRadius: 'var(--radius)',
                padding: '8px 10px',
                marginBottom: 10,
                fontSize: 12.5,
              }}
            >
              <strong style={{ color: 'var(--warn)' }}>{t('set.order.lock')}</strong>
              <div className="row" style={{ gap: 6, marginTop: 5, flexWrap: 'wrap' }}>
                <Badge tone={allowWrite ? 'bad' : 'neutral'}>
                  allow_write = {String(props.values['security.allow_write'] ?? '未知')}
                </Badge>
                <span className="muted">AND</span>
                <Badge tone={props.allowOrderSwitch ? 'bad' : 'neutral'}>
                  allow_order = {String(props.allowOrderSwitch ?? '未知')}
                </Badge>
                <span className="muted">=</span>
                <Badge tone={props.orderReady ? 'bad' : 'ok'}>
                  {t('set.order.status')} {props.orderReady ? t('set.order.unlocked') : t('set.order.locked')}
                </Badge>
              </div>
              <div className="muted hint" style={{ marginTop: 4 }}>
                {t('sec.orderHint')}
              </div>
            </div>

            {/* 急停语义提醒: 名字反直觉, 必须显式说明 */}
            <div
              style={{
                border: '1px solid var(--line)',
                borderRadius: 'var(--radius)',
                padding: '8px 10px',
                marginBottom: 10,
                fontSize: 12.5,
              }}
            >
              <strong>{t('sec.killTitle')}</strong>
              <div style={{ marginTop: 3 }}>
                {t('sec.killCurrent')}{' '}
                <Badge tone={sendBlocked ? 'ok' : 'bad'}>{String(kill ?? t('common.unknown'))}</Badge> —{' '}
                {sendBlocked ? t('sec.killTrue') : t('sec.killFalse')}
              </div>
              <div className="muted hint" style={{ marginTop: 3 }}>
                {t('sec.killHint')}
              </div>
            </div>

            <div>
              {HIGH_RISK.map((d) => {
                const v = props.values[d.path] === true
                const missing = props.values[d.path] === undefined
                return (
                  <div
                    key={d.path}
                    style={{
                      display: 'flex',
                      gap: 10,
                      alignItems: 'flex-start',
                      padding: '7px 0',
                      borderBottom: '1px solid var(--line)',
                      flexWrap: 'wrap',
                    }}
                  >
                    <div style={{ flex: 1, minWidth: 240 }}>
                      <div>
                        <span style={{ color: 'var(--bad)' }}>⚠ </span>
                        {d.label} <Mono>{d.defaultText}</Mono>
                      </div>
                      <div className="muted hint">{d.effect}</div>
                    </div>
                    <Toggle
                      checked={v}
                      danger
                      disabled={busy || missing}
                      onChange={(n) => request(d.path, n)}
                      label={String(v)}
                      hint={missing ? t('sec.fieldMissing') : undefined}
                    />
                  </div>
                )
              })}
            </div>

            <div className="row" style={{ gap: 6, marginTop: 10, flexWrap: 'wrap' }}>
              <Badge tone={allowWrite ? 'warn' : 'ok'}>
                {t('sec.write')}: {allowWrite ? t('sec.allowed') : t('common.no')}
              </Badge>
              <Badge tone={fullTrust ? 'warn' : 'ok'}>
                {t('sec.fullTrust')}: {fullTrust ? t('sec.allowed') : t('common.no')}
              </Badge>
              <Badge tone={sendBlocked ? 'ok' : 'warn'}>
                {t('sec.imSend')}: {sendBlocked ? t('sec.imBlocked') : t('sec.imUnblocked')}
              </Badge>
              <Badge tone={props.orderReady ? 'warn' : 'ok'}>
                {t('sec.order')}: {props.orderReady ? t('sec.orderBoth') : t('sec.orderLocked')}
              </Badge>
            </div>

            {rejects.length > 0 && (
              <div className="errbox" role="alert" style={{ marginTop: 10 }}>
                <div className="errbox-hd">
                  <strong>{t('sec.rejectTitle')}</strong>
                </div>
                <ul>
                  {rejects.map((r, i) => (
                    <li key={i}>{r}</li>
                  ))}
                </ul>
              </div>
            )}
            {err && (
              <div style={{ marginTop: 10 }}>
                <ErrorBox error={err} onRetry={() => setErr(null)} />
              </div>
            )}
          </>
        )
      }

      <Confirm
        open={!!pending}
        danger
        busy={busy}
        title={t('sec.confirmTitle')}
        confirmLabel={t('sec.confirmLabel')}
        onCancel={() => setPending(null)}
        onConfirm={() => {
          if (pending) void send(pending.path, pending.next, true)
        }}
        body={
          pending ? (
            <>
              <p>
                {t('sec.changeFrom')} <Mono>{pending.path}</Mono> {t('sec.changeVerb')}{' '}
                <strong>{String(props.values[pending.path] === true)}</strong> {t('sec.changeTo')}{' '}
                <strong>{String(pending.next)}</strong>。
              </p>
              <p className="muted">{riskOf(pending.path)?.effect}</p>
              <p className="muted hint">{t('sec.auditHint')}</p>
            </>
          ) : null
        }
      />
    </Card>
  )
}
