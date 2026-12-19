// 核心真实发送总控开关 + 底层高危安全边界闸门。
//
// 后端契约 (console/settings.py Settings.set / DANGEROUS_TARGETS):
//   1. 所有走向"扩大写操作 / 允许真实发送 / 关闭保护"方向的配置改动均要求 confirm=true。
//   2. 关闭真实发送 / 恢复保守保护方向不需要 confirm，立即生效。
//   3. PATCH /api/settings 恒 HTTP 200，拒绝信息在 results[].error 里，必须逐条检查，
//      并在成功后回读 GET /api/settings 证明配置已真实落库生效。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { CSSProperties, ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { ApiError, api } from '../api'
import { t, useLang } from '../i18n'
import { toast } from './Toast'
import { Badge, Button, Card, Confirm, ErrorBox, Loading, Mono, Toggle } from './ui'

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
    out.push(r.hint ? `${head} —— ${r.hint}` : head || t('acctOps.sec.unknownReject'))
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

// ---------------------------------------------------------------- 通用悬浮帮助气泡 (? 图标)

export function HelpTip(props: {
  title: ReactNode
  body: string
  meta?: ReactNode
  danger?: boolean
  dangerNote?: string
}) {
  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState<{
    top: number
    left: number
    place: 'top' | 'bottom'
    arrowLeft: number
  } | null>(null)
  const triggerRef = useRef<HTMLButtonElement | null>(null)

  const updatePos = useCallback(() => {
    const el = triggerRef.current
    if (!el || typeof window === 'undefined') return
    const rect = el.getBoundingClientRect()
    const bubbleW = Math.min(330, Math.max(220, window.innerWidth - 24))
    const centerX = rect.left + rect.width / 2
    const left = Math.max(12, Math.min(window.innerWidth - bubbleW - 12, centerX - bubbleW / 2))
    const arrowLeft = Math.max(14, Math.min(bubbleW - 14, centerX - left))
    const place: 'top' | 'bottom' = rect.top > 200 ? 'top' : 'bottom'
    const top = place === 'top' ? rect.top - 10 : rect.bottom + 10
    setPos({ top, left, place, arrowLeft })
  }, [])

  const show = () => {
    updatePos()
    setOpen(true)
  }
  const hide = () => setOpen(false)

  useEffect(() => {
    if (!open) return
    const onScrollOrResize = () => updatePos()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    window.addEventListener('scroll', onScrollOrResize, true)
    window.addEventListener('resize', onScrollOrResize)
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('scroll', onScrollOrResize, true)
      window.removeEventListener('resize', onScrollOrResize)
      window.removeEventListener('keydown', onKey)
    }
  }, [open, updatePos])

  const labelText = typeof props.title === 'string' ? `${props.title}：${props.body}` : props.body

  return (
    <span className="setting-tip-wrap" onMouseEnter={show} onMouseLeave={hide}>
      <button
        ref={triggerRef}
        type="button"
        className={'setting-tip-trigger' + (props.danger ? ' is-danger' : '')}
        aria-label={labelText}
        title={props.body}
        tabIndex={0}
        onFocus={show}
        onBlur={hide}
        onClick={(e) => {
          e.preventDefault()
          e.stopPropagation()
          if (open) hide()
          else show()
        }}
      >
        ?
      </button>
      {open && pos && typeof document !== 'undefined'
        ? createPortal(
            <div
              role="tooltip"
              className={
                `setting-tip-bubble setting-tip-bubble-portal place-${pos.place}` +
                (props.danger ? ' is-danger' : '')
              }
              style={
                {
                  top: pos.top,
                  left: pos.left,
                  '--tip-arrow-x': `${pos.arrowLeft}px`,
                } as CSSProperties
              }
            >
              <div className="setting-tip-title">{props.title}</div>
              <div className="setting-tip-body">{props.body}</div>
              {props.danger && props.dangerNote && (
                <div className="setting-tip-danger">⚠ {props.dangerNote}</div>
              )}
              {props.meta && <div className="setting-tip-meta">{props.meta}</div>}
            </div>,
            document.body,
          )
        : null}
    </span>
  )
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
 * 底层 4 道核心安全边界闸门（100% 保持向后兼容导出）。
 * im.kill_switch 语义相反 (true = 禁止发送), 关闭它才是危险动作 —— 4 个都要 Confirm。
 */
export const HIGH_RISK: HighRiskDef[] = [
  {
    path: 'security.allow_write',
    get label() { return t('acctOps.sec.allowWriteLabel') },
    riskyWhen: 'on',
    get effect() { return t('acctOps.sec.allowWriteEffect') },
    get defaultText() { return t('acctOps.sec.defFalse') },
  },
  {
    path: 'security.allow_order',
    get label() { return t('acctOps.sec.allowOrderLabel') },
    riskyWhen: 'on',
    get effect() { return t('acctOps.sec.allowOrderEffect') },
    get defaultText() { return t('acctOps.sec.defFalse') },
  },
  {
    path: 'plugins.full_trust',
    get label() { return t('acctOps.sec.fullTrustLabel') },
    riskyWhen: 'on',
    get effect() { return t('acctOps.sec.fullTrustEffect') },
    get defaultText() { return t('acctOps.sec.defFalse') },
  },
  {
    path: 'im.kill_switch',
    get label() { return t('acctOps.sec.killSwitchLabel') },
    riskyWhen: 'off',
    get effect() { return t('acctOps.sec.killSwitchEffect') },
    get defaultText() { return t('acctOps.sec.defTrueNoSend') },
  },
]

/** 与后端 console/settings.py DANGEROUS_TARGETS 对齐的其余 7 项危险方向。 */
interface ExtraRiskDef extends HighRiskDef {
  riskyValues: unknown[]
}

const EXTRA_RISKY_TARGETS: ExtraRiskDef[] = [
  {
    path: 'im.allow_protocol_send',
    get label() { return t('acctOps.sec.protoSendLabel') },
    riskyWhen: 'on',
    riskyValues: [true],
    get effect() { return t('acctOps.sec.protoSendEffect') },
    get defaultText() { return t('acctOps.sec.defFalse') },
  },
  {
    path: 'im.auto_reply_enabled',
    get label() { return t('acctOps.sec.imAutoLabel') },
    riskyWhen: 'on',
    riskyValues: [true],
    get effect() { return t('acctOps.sec.imAutoEffect') },
    get defaultText() { return t('acctOps.sec.defFalse') },
  },
  {
    path: 'im.auto_reply_dry_run',
    get label() { return t('acctOps.sec.imDryRunLabel') },
    riskyWhen: 'off',
    riskyValues: [false],
    get effect() { return t('acctOps.sec.imDryRunEffect') },
    get defaultText() { return t('acctOps.sec.defTrueDraft') },
  },
  {
    path: 'im.mode',
    get label() { return t('acctOps.sec.imModeLabel') },
    riskyWhen: 'on',
    riskyValues: ['auto_whitelist', 'auto_full'],
    get effect() { return t('acctOps.sec.imModeEffect') },
    get defaultText() { return t('acctOps.sec.defDraft') },
  },
  {
    path: 'comment_ai.enabled',
    get label() { return t('acctOps.sec.cmtAiLabel') },
    riskyWhen: 'on',
    riskyValues: [true],
    get effect() { return t('acctOps.sec.cmtAiEffect') },
    get defaultText() { return t('acctOps.sec.defFalse') },
  },
  {
    path: 'comment_ai.dry_run',
    get label() { return t('acctOps.sec.cmtDryRunLabel') },
    riskyWhen: 'off',
    riskyValues: [false],
    get effect() { return t('acctOps.sec.cmtDryRunEffect') },
    get defaultText() { return t('acctOps.sec.defTrueDraft') },
  },
  {
    path: 'comment_ai.require_approval',
    get label() { return t('acctOps.sec.cmtApprovalLabel') },
    riskyWhen: 'off',
    riskyValues: [false],
    get effect() { return t('acctOps.sec.cmtApprovalEffect') },
    get defaultText() { return t('acctOps.sec.defTrue') },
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
  const out: HighRiskDef[] = []
  for (const [p, v] of Object.entries(patch)) {
    if (typeof v === 'boolean' && isRiskyChange(p, v)) {
      const d = riskOf(p)
      if (d) out.push(d)
      continue
    }
    const extra = EXTRA_RISKY_TARGETS.find((x) => x.path === p)
    if (extra && extra.riskyValues.includes(v)) {
      out.push(extra)
    }
  }
  return out
}

// ---------------------------------------------------------------- 回读辅助

function readPathFromValues(
  values: Record<string, Record<string, unknown>> | undefined,
  path: string,
): string {
  const i = path.indexOf('.')
  if (i <= 0) return '—'
  const cat = path.slice(0, i)
  const key = path.slice(i + 1)
  const val = values?.[cat]?.[key]
  if (val === null || val === undefined) return '—'
  return typeof val === 'string' ? val : JSON.stringify(val)
}

interface PendingConfirm {
  title: string
  description: string
  patch: Record<string, unknown>
  riskNote: string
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
  /** 可选：完整的 /api/settings/panel 响应，供读取 im.* / comment_ai.* 实时值。 */
  panel?: SettingsPanelResp | null
  /** 可选：调用方已扁平化的 path -> value 映射。 */
  allValues?: Record<string, unknown>
}) {
  useLang()

  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)
  const [rejects, setRejects] = useState<string[]>([])
  const [pending, setPending] = useState<PendingConfirm | null>(null)
  const [verified, setVerified] = useState<{
    revision: number | null
    entries: [string, string][]
  } | null>(null)
  const [showLowLevel, setShowLowLevel] = useState(false)

  // 汇总所有配置实时值：panel -> allValues -> props.values
  const flatValues = useMemo(() => {
    const map: Record<string, unknown> = {}
    for (const c of props.panel?.categories ?? []) {
      for (const f of c.fields ?? []) {
        map[f.path] = f.value
      }
    }
    if (props.allValues) {
      for (const [k, v] of Object.entries(props.allValues)) {
        map[k] = v
      }
    }
    for (const [k, v] of Object.entries(props.values)) {
      if (v !== undefined) map[k] = v
    }
    return map
  }, [props.panel, props.allValues, props.values])

  // 底层边界值
  const allowWrite = flatValues['security.allow_write'] === true
  const allowOrder =
    (props.allowOrderSwitch ?? (flatValues['security.allow_order'] as boolean | undefined)) === true
  const fullTrust = flatValues['plugins.full_trust'] === true
  const killRaw = flatValues['im.kill_switch']
  const killSwitch = killRaw !== false // 缺省按安全(true=拦截)处理
  const sendBlocked = killSwitch

  // 私信 & 评论真实发送关联值（含 im.allow_protocol_send 纯协议发信授权）
  const imMode = typeof flatValues['im.mode'] === 'string' ? flatValues['im.mode'] : 'draft'
  const imAutoReplyEnabled = flatValues['im.auto_reply_enabled'] === true
  const imAutoDryRun = flatValues['im.auto_reply_dry_run'] !== false
  const imRequireHumanConfirm = flatValues['im.require_human_confirm'] === true
  const allowProtocolSend = flatValues['im.allow_protocol_send'] === true

  const commentAiEnabled = flatValues['comment_ai.enabled'] === true
  const commentDryRun = flatValues['comment_ai.dry_run'] !== false
  const commentRequireApproval = flatValues['comment_ai.require_approval'] === true

  // 两个核心真实发送开关的综合生效态
  const dmRealSendOn =
    allowWrite &&
    !killSwitch &&
    imMode !== 'draft' &&
    !imAutoDryRun &&
    !imRequireHumanConfirm &&
    allowProtocolSend
  const commentRealSendOn = allowWrite && !commentDryRun

  // 简洁可读的拦截原因（短标签 + 完整 hover 明细，不再堆 5 个 Mono 块）
  const dmBlockers: { short: string; full: string }[] = []
  if (!allowWrite)
    dmBlockers.push({
      short: t('acctOps.sec.blkWritesLocked'),
      full: 'security.allow_write = false',
    })
  if (killSwitch)
    dmBlockers.push({
      short: t('acctOps.sec.blkKillSwitch'),
      full: 'im.kill_switch = true',
    })
  if (imMode === 'draft')
    dmBlockers.push({
      short: t('acctOps.sec.blkDraftMode'),
      full: 'im.mode = draft',
    })
  if (imAutoDryRun)
    dmBlockers.push({
      short: t('acctOps.sec.blkAutoDryRun'),
      full: 'im.auto_reply_dry_run = true',
    })
  if (imRequireHumanConfirm)
    dmBlockers.push({
      short: t('acctOps.sec.blkHumanConfirm'),
      full: 'im.require_human_confirm = true',
    })
  if (!allowProtocolSend)
    dmBlockers.push({
      short: t('acctOps.sec.blkProtoOff'),
      full: 'im.allow_protocol_send = false',
    })

  const commentBlockers: { short: string; full: string }[] = []
  if (!allowWrite)
    commentBlockers.push({
      short: t('acctOps.sec.blkWritesLocked'),
      full: 'security.allow_write = false',
    })
  if (commentDryRun)
    commentBlockers.push({
      short: t('acctOps.sec.blkDryRunOnly'),
      full: 'comment_ai.dry_run = true',
    })

  const applyPatch = async (patch: Record<string, unknown>, confirm: boolean) => {
    setBusy(true)
    setErr(null)
    setRejects([])
    try {
      const r = await patchSettings(patch, confirm)
      if (r.rejections.length) {
        setRejects(r.rejections)
        toast.error(r.rejections[0])
        props.onApplied()
        return
      }
      // 回读 GET /api/settings 证明真实持久化生效（非假开关）
      const paths = Object.keys(patch)
      try {
        const back = await api.get<{
          revision?: number
          values?: Record<string, Record<string, unknown>>
        }>('/api/settings')
        setVerified({
          revision: back.revision ?? r.revision,
          entries: paths.map((p) => [p, readPathFromValues(back.values, p)]),
        })
      } catch {
        setVerified({
          revision: r.revision,
          entries: paths.map((p) => [p, String(patch[p])]),
        })
      }
      toast.success(t('acctOps.sec.updatedToast', { n: paths.length }))
      props.onApplied()
    } catch (e) {
      const apiErr = e instanceof ApiError ? e : new ApiError(0, String(e))
      setErr(apiErr)
      toast.error(apiErr.message)
    } finally {
      setBusy(false)
      setPending(null)
    }
  }

  // ---- 4 个核心真实发送总控开关动作 ----

  const toggleDmRealSend = (next: boolean) => {
    if (next) {
      const patch: Record<string, unknown> = {
        'security.allow_write': true,
        'im.kill_switch': false,
        'im.auto_reply_dry_run': false,
        'im.require_human_confirm': false,
        'im.allow_protocol_send': true,
        ...(imMode === 'draft' ? { 'im.mode': 'auto_full' } : {}),
      }
      setPending({
        title: t('acctOps.sec.confirmDmTitle'),
        description: t('acctOps.sec.confirmDmDesc'),
        patch,
        riskNote: t('acctOps.sec.confirmDmRisk'),
      })
    } else {
      // 关闭立即生效，真正在 SendGate / im_send / im_reply / routes/im / live auto_dm 硬拦截
      void applyPatch(
        {
          'im.kill_switch': true,
          'im.auto_reply_dry_run': true,
          'im.allow_protocol_send': false,
        },
        false,
      )
    }
  }

  const toggleCommentRealSend = (next: boolean) => {
    if (next) {
      const patch: Record<string, unknown> = {
        'security.allow_write': true,
        'comment_ai.dry_run': false,
        'comment_ai.require_approval': false,
      }
      setPending({
        title: t('acctOps.sec.confirmCmtTitle'),
        description: t('acctOps.sec.confirmCmtDesc'),
        patch,
        riskNote: t('acctOps.sec.confirmCmtRisk'),
      })
    } else {
      // 关闭立即生效，同时拦截 comment_ai 与 lead_radar 真发评论
      void applyPatch({ 'comment_ai.dry_run': true }, false)
    }
  }

  const toggleCommentAiAutoReply = (next: boolean) => {
    if (next) {
      const patch: Record<string, unknown> = {
        'comment_ai.enabled': true,
        'comment_ai.auto_discover': true,
      }
      setPending({
        title: t('acctOps.sec.confirmCmtAiTitle'),
        description: t('acctOps.sec.confirmCmtAiDesc'),
        patch,
        riskNote: commentRealSendOn
          ? t('acctOps.sec.confirmCmtAiRiskLive')
          : t('acctOps.sec.confirmCmtAiRiskDraft'),
      })
    } else {
      void applyPatch({ 'comment_ai.enabled': false }, false)
    }
  }

  const toggleImAutoReply = (next: boolean) => {
    if (next) {
      const patch: Record<string, unknown> = {
        'im.auto_reply_enabled': true,
      }
      setPending({
        title: t('acctOps.sec.confirmImAiTitle'),
        description: t('acctOps.sec.confirmImAiDesc'),
        patch,
        riskNote: dmRealSendOn
          ? t('acctOps.sec.confirmImAiRiskLive')
          : t('acctOps.sec.confirmImAiRiskDraft'),
      })
    } else {
      void applyPatch({ 'im.auto_reply_enabled': false }, false)
    }
  }

  // ---- 底层 4 道边界开关动作 ----

  const requestLowLevel = (path: string, next: boolean) => {
    if (next === (flatValues[path] === true)) return
    const def = riskOf(path)
    if (isRiskyChange(path, next)) {
      setPending({
        title: t('sec.confirmTitle'),
        description: `${t('sec.changeFrom')} ${path} ${t('sec.changeVerb')} ${String(flatValues[path] === true)} ${t('sec.changeTo')} ${String(next)}`,
        patch: { [path]: next },
        riskNote: def?.effect ?? '',
      })
    } else {
      void applyPatch({ [path]: next }, false)
    }
  }

  const posture = allowWrite
    ? {
        tone: 'bad' as const,
        text: t('acctOps.sec.writeUnlocked'),
      }
    : {
        tone: 'ok' as const,
        text: t('acctOps.sec.safeReadOnly'),
      }

  const hasPanelMeta = Object.keys(flatValues).length > 0

  return (
    <Card
      className="settings-card"
      title={t('acctOps.sec.masterTitle')}
      subtitle={t('acctOps.sec.masterSubtitle')}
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
      ) : props.loading && !hasPanelMeta ? (
        <Loading label={t('sec.loading')} />
      ) : (
        <>
          {/* ==================== 一、精简 2x2 核心总控开关 ==================== */}
          <div className="set-master-grid">
            {/* 1. 私信真实发送开关 */}
            <div className={'set-master-card' + (dmRealSendOn ? ' is-live' : '')}>
              <div className="set-master-top">
                <div className="set-master-title">
                  <span>{t('acctOps.sec.dmCardTitle')}</span>
                  <HelpTip
                    title={t('acctOps.sec.dmTipTitle')}
                    body={t('acctOps.sec.dmTipBody')}
                    danger
                    dangerNote={
                      dmBlockers.length > 0
                        ? `${t('acctOps.sec.blockingPrefix')} ${dmBlockers.map((b) => b.full).join(' · ')}`
                        : t('acctOps.sec.dmDangerNote')
                    }
                    meta="security.allow_write · im.kill_switch · im.mode · im.auto_reply_dry_run · im.require_human_confirm · im.allow_protocol_send"
                  />
                </div>
                <Toggle
                  checked={dmRealSendOn}
                  danger={dmRealSendOn}
                  disabled={busy}
                  onChange={toggleDmRealSend}
                  label={dmRealSendOn ? t('acctOps.sec.onLabel') : t('acctOps.sec.blockLabel')}
                />
              </div>
              <div className="set-master-status">
                <Badge tone={dmRealSendOn ? 'ok' : 'neutral'}>
                  {dmRealSendOn ? t('acctOps.sec.dmLiveBadge') : t('acctOps.sec.dmBlockedBadge')}
                </Badge>
                {dmRealSendOn && <Badge tone="info">{imMode}</Badge>}
              </div>
              <div
                className="set-master-summary"
                title={
                  dmRealSendOn
                    ? undefined
                    : dmBlockers.map((b) => `${b.short} (${b.full})`).join(' · ')
                }
              >
                {dmRealSendOn ? (
                  t('acctOps.sec.dmLiveSummary')
                ) : (
                  <>
                    <span className="set-blocker-count">
                      {t('acctOps.sec.blockedCount', { n: dmBlockers.length })}
                    </span>
                    {dmBlockers.map((b) => b.short).join(' · ')}
                  </>
                )}
              </div>
            </div>

            {/* 2. 评论真实发送开关 */}
            <div className={'set-master-card' + (commentRealSendOn ? ' is-live' : '')}>
              <div className="set-master-top">
                <div className="set-master-title">
                  <span>{t('acctOps.sec.cmtCardTitle')}</span>
                  <HelpTip
                    title={t('acctOps.sec.cmtTipTitle')}
                    body={t('acctOps.sec.cmtTipBody')}
                    danger
                    dangerNote={
                      commentBlockers.length > 0
                        ? `${t('acctOps.sec.blockingPrefix')} ${commentBlockers.map((b) => b.full).join(' · ')}`
                        : t('acctOps.sec.cmtDangerNote')
                    }
                    meta="security.allow_write · comment_ai.dry_run · comment_ai.require_approval"
                  />
                </div>
                <Toggle
                  checked={commentRealSendOn}
                  danger={commentRealSendOn}
                  disabled={busy}
                  onChange={toggleCommentRealSend}
                  label={commentRealSendOn ? t('acctOps.sec.onLabel') : t('acctOps.sec.draftLabel')}
                />
              </div>
              <div className="set-master-status">
                <Badge tone={commentRealSendOn ? 'ok' : 'neutral'}>
                  {commentRealSendOn ? t('acctOps.sec.cmtLiveBadge') : t('acctOps.sec.cmtDraftBadge')}
                </Badge>
                {commentRealSendOn && commentRequireApproval && (
                  <Badge tone="warn">{t('acctOps.sec.approvalRequired')}</Badge>
                )}
              </div>
              <div
                className="set-master-summary"
                title={
                  commentRealSendOn
                    ? undefined
                    : commentBlockers.map((b) => `${b.short} (${b.full})`).join(' · ')
                }
              >
                {commentRealSendOn ? (
                  commentRequireApproval
                    ? t('acctOps.sec.cmtLiveApprovalSummary')
                    : t('acctOps.sec.cmtLiveOpenSummary')
                ) : (
                  <>
                    <span className="set-blocker-count">
                      {t('acctOps.sec.blockedCount', { n: commentBlockers.length })}
                    </span>
                    {commentBlockers.map((b) => b.short).join(' · ')}
                  </>
                )}
              </div>
            </div>

            {/* 3. 自己作品评论 AI 自动回复 */}
            <div className={'set-master-card' + (commentAiEnabled ? ' is-active' : '')}>
              <div className="set-master-top">
                <div className="set-master-title">
                  <span>{t('acctOps.sec.cmtAiCardTitle')}</span>
                  <HelpTip
                    title={t('acctOps.sec.cmtAiTipTitle')}
                    body={t('acctOps.sec.cmtAiTipBody')}
                    danger
                    dangerNote={t('acctOps.sec.cmtAiDangerNote')}
                    meta="comment_ai.enabled · comment_ai.auto_discover"
                  />
                </div>
                <Toggle
                  checked={commentAiEnabled}
                  disabled={busy}
                  onChange={toggleCommentAiAutoReply}
                  label={commentAiEnabled ? t('acctOps.sec.runLabel') : t('acctOps.sec.offLabel')}
                />
              </div>
              <div className="set-master-status">
                {commentAiEnabled ? (
                  commentRealSendOn && !commentRequireApproval ? (
                    <Badge tone="ok">{t('acctOps.sec.cmtAiLiveBadge')}</Badge>
                  ) : (
                    <Badge tone="warn">{t('acctOps.sec.runningDraftBadge')}</Badge>
                  )
                ) : (
                  <Badge tone="neutral">{t('acctOps.sec.cmtAiStoppedBadge')}</Badge>
                )}
              </div>
              <div className="set-master-summary">
                {commentAiEnabled
                  ? commentRealSendOn && !commentRequireApproval
                    ? t('acctOps.sec.cmtAiLiveSummary')
                    : t('acctOps.sec.cmtAiDraftSummary')
                  : t('acctOps.sec.cmtAiIdleSummary')}
              </div>
            </div>

            {/* 4. 私信 AI 自动回复 */}
            <div className={'set-master-card' + (imAutoReplyEnabled ? ' is-active' : '')}>
              <div className="set-master-top">
                <div className="set-master-title">
                  <span>{t('acctOps.sec.imAiCardTitle')}</span>
                  <HelpTip
                    title={t('acctOps.sec.imAiTipTitle')}
                    body={t('acctOps.sec.imAiTipBody')}
                    danger
                    dangerNote={t('acctOps.sec.imAiDangerNote')}
                    meta="im.auto_reply_enabled"
                  />
                </div>
                <Toggle
                  checked={imAutoReplyEnabled}
                  disabled={busy}
                  onChange={toggleImAutoReply}
                  label={imAutoReplyEnabled ? t('acctOps.sec.runLabel') : t('acctOps.sec.offLabel')}
                />
              </div>
              <div className="set-master-status">
                {imAutoReplyEnabled ? (
                  dmRealSendOn ? (
                    <Badge tone="ok">
                      {t('acctOps.sec.imAiLiveBadge', { mode: imMode })}
                    </Badge>
                  ) : (
                    <Badge tone="warn">{t('acctOps.sec.runningDraftBadge')}</Badge>
                  )
                ) : (
                  <Badge tone="neutral">{t('acctOps.sec.imAiStoppedBadge')}</Badge>
                )}
              </div>
              <div className="set-master-summary">
                {imAutoReplyEnabled
                  ? dmRealSendOn
                    ? t('acctOps.sec.imAiLiveSummary')
                    : t('acctOps.sec.imAiDraftSummary')
                  : t('acctOps.sec.imAiIdleSummary')}
              </div>
            </div>
          </div>

          {/* 实时落库回读确认条 */}
          {verified && (
            <div className="hstack master-switch-verified">
              <Badge tone="ok">
                {t('acctOps.sec.verifiedBadge', { rev: verified.revision ?? '—' })}
              </Badge>
              {verified.entries.map(([p, v]) => (
                <Badge key={p} tone="neutral">
                  {p} = {v}
                </Badge>
              ))}
            </div>
          )}

          {rejects.length > 0 && (
            <div className="errbox" role="alert" style={{ marginTop: 8 }}>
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
            <div style={{ marginTop: 8 }}>
              <ErrorBox error={err} onRetry={() => setErr(null)} />
            </div>
          )}

          {/* ==================== 二、底层安全边界闸门（默认折叠） ==================== */}
          <div className="lowlevel-gates-box">
            <div className="lowlevel-gates-hd">
              <div className="hstack" style={{ gap: 8 }}>
                <strong style={{ fontSize: 13 }}>
                  {t('acctOps.sec.lowLevelTitle')}
                </strong>
                <HelpTip
                  title={t('acctOps.sec.lowLevelTipTitle')}
                  body={t('acctOps.sec.lowLevelTipBody')}
                />
                <Badge tone={allowWrite ? 'warn' : 'ok'}>
                  {t('sec.write')}: {allowWrite ? t('sec.allowed') : t('common.no')}
                </Badge>
                <Badge tone={props.orderReady ? 'warn' : 'ok'}>
                  {t('sec.order')}: {props.orderReady ? t('sec.orderBoth') : t('sec.orderLocked')}
                </Badge>
                <Badge tone={fullTrust ? 'warn' : 'ok'}>
                  {t('sec.fullTrust')}: {fullTrust ? t('sec.allowed') : t('common.no')}
                </Badge>
                <Badge tone={sendBlocked ? 'ok' : 'warn'}>
                  {t('sec.imSend')}: {sendBlocked ? t('sec.imBlocked') : t('sec.imUnblocked')}
                </Badge>
              </div>
              <Button size="sm" kind="ghost" onClick={() => setShowLowLevel((s) => !s)}>
                {showLowLevel ? t('acctOps.sec.collapse') : t('acctOps.sec.expand4')}
              </Button>
            </div>

            {showLowLevel && (
              <div className="lowlevel-gates-body">
                {/* 双重锁说明 */}
                <div
                  style={{
                    border: '1px solid var(--warn-line, var(--warn))',
                    background: 'var(--warn-bg)',
                    borderRadius: 'var(--radius-sm)',
                    padding: '8px 10px',
                    marginBottom: 8,
                    fontSize: 12,
                  }}
                >
                  <strong style={{ color: 'var(--warn)' }}>{t('set.order.lock')}</strong>
                  <div className="row" style={{ gap: 6, marginTop: 4, flexWrap: 'wrap' }}>
                    <Badge tone={allowWrite ? 'bad' : 'neutral'}>
                      allow_write = {String(flatValues['security.allow_write'] ?? t('common.unknown'))}
                    </Badge>
                    <span className="muted">AND</span>
                    <Badge tone={allowOrder ? 'bad' : 'neutral'}>
                      allow_order ={' '}
                      {String(
                        props.allowOrderSwitch ?? flatValues['security.allow_order'] ?? t('common.unknown'),
                      )}
                    </Badge>
                    <span className="muted">=</span>
                    <Badge tone={props.orderReady ? 'bad' : 'ok'}>
                      {t('set.order.status')}{' '}
                      {props.orderReady ? t('set.order.unlocked') : t('set.order.locked')}
                    </Badge>
                  </div>
                  <div className="muted hint" style={{ marginTop: 4 }}>
                    {t('sec.orderHint')}
                  </div>
                </div>

                {/* 急停反直觉提示 */}
                <div
                  style={{
                    border: '1px solid var(--line)',
                    borderRadius: 'var(--radius-sm)',
                    padding: '8px 10px',
                    marginBottom: 8,
                    fontSize: 12,
                  }}
                >
                  <strong>{t('sec.killTitle')}</strong>
                  <div style={{ marginTop: 3 }}>
                    {t('sec.killCurrent')}{' '}
                    <Badge tone={sendBlocked ? 'ok' : 'bad'}>
                      {String(killRaw ?? t('common.unknown'))}
                    </Badge>{' '}
                    — {sendBlocked ? t('sec.killTrue') : t('sec.killFalse')}
                  </div>
                  <div className="muted hint" style={{ marginTop: 3 }}>
                    {t('sec.killHint')}
                  </div>
                </div>

                {/* 4 个底层原始开关 */}
                <div>
                  {HIGH_RISK.map((d) => {
                    const v = flatValues[d.path] === true
                    const missing = flatValues[d.path] === undefined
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
                          <div className="setting-label-row">
                            <span style={{ color: 'var(--bad)' }}>⚠</span>
                            <span>{d.label}</span>
                            <HelpTip
                              title={d.label}
                              body={d.effect}
                              danger
                              dangerNote={
                                d.riskyWhen === 'on'
                                  ? t('acctOps.sec.riskConfirmOn')
                                  : t('acctOps.sec.riskConfirmOff')
                              }
                              meta={`${d.path} · ${d.defaultText}`}
                            />
                            <Mono>{d.defaultText}</Mono>
                          </div>
                          <div className="muted hint">{d.effect}</div>
                        </div>
                        <Toggle
                          checked={v}
                          danger
                          disabled={busy || missing}
                          onChange={(n) => requestLowLevel(d.path, n)}
                          label={String(v)}
                          hint={missing ? t('sec.fieldMissing') : undefined}
                        />
                      </div>
                    )
                  })}
                </div>
              </div>
            )}
          </div>
        </>
      )}

      <Confirm
        open={!!pending}
        danger
        busy={busy}
        title={pending?.title ?? t('sec.confirmTitle')}
        confirmLabel={t('sec.confirmLabel')}
        onCancel={() => setPending(null)}
        onConfirm={() => {
          if (pending) void applyPatch(pending.patch, true)
        }}
        body={
          pending ? (
            <>
              <p>{pending.description}</p>
              <ul className="mono-list" style={{ marginBottom: 8 }}>
                {Object.entries(pending.patch).map(([k, v]) => (
                  <li key={k}>
                    <Mono>{k}</Mono> → <strong>{String(v)}</strong>
                  </li>
                ))}
              </ul>
              {pending.riskNote && (
                <p style={{ color: 'var(--warn)', margin: '6px 0' }}>{pending.riskNote}</p>
              )}
              <p className="muted hint">{t('sec.auditHint')}</p>
            </>
          ) : null
        }
      />
    </Card>
  )
}
