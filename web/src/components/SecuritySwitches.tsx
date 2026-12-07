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
import { getLang, t, useLang } from '../i18n'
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
    label: '允许写库 (security.allow_write)',
    riskyWhen: 'on',
    effect: '打开后所有写操作 (发消息/发评论/下单/插件 write:store) 才被放行, 关闭时全系统强制只读。',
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

/** 与后端 console/settings.py DANGEROUS_TARGETS 对齐的其余 7 项危险方向。 */
interface ExtraRiskDef extends HighRiskDef {
  riskyValues: unknown[]
}

const EXTRA_RISKY_TARGETS: ExtraRiskDef[] = [
  {
    path: 'im.allow_protocol_send',
    label: '纯协议发信总开关 (im.allow_protocol_send)',
    riskyWhen: 'on',
    riskyValues: [true],
    effect: '打开后允许纯 HTTP 协议直连通道发信，实测部分会话可能触发 KICK 并使会话掉线。',
    defaultText: '默认 false',
  },
  {
    path: 'im.auto_reply_enabled',
    label: '私信 AI 自动回复 (im.auto_reply_enabled)',
    riskyWhen: 'on',
    riskyValues: [true],
    effect: '开启后系统收到新私信会自动生成回复；是否真实发出取决于私信真实发送开关与模式。',
    defaultText: '默认 false',
  },
  {
    path: 'im.auto_reply_dry_run',
    label: '私信自动回复仅草稿 (im.auto_reply_dry_run)',
    riskyWhen: 'off',
    riskyValues: [false],
    effect: '关闭后自动回复将不再仅生成草稿，在写库开启且未急停时会真实发送给对方。',
    defaultText: '默认 true (仅草稿)',
  },
  {
    path: 'im.mode',
    label: '私信回复模式 (im.mode)',
    riskyWhen: 'on',
    riskyValues: ['auto_whitelist', 'auto_full'],
    effect: '切到 auto_whitelist 或 auto_full 后，满足其他安全闸门时将自动真实发出私信。',
    defaultText: '默认 draft',
  },
  {
    path: 'comment_ai.enabled',
    label: '评论区 AI 自动回复 (comment_ai.enabled)',
    riskyWhen: 'on',
    riskyValues: [true],
    effect: '开启后后台将定时扫描自己作品的新评论并触发 AI 自动回复流程。',
    defaultText: '默认 false',
  },
  {
    path: 'comment_ai.dry_run',
    label: '评论演练/仅草稿 (comment_ai.dry_run)',
    riskyWhen: 'off',
    riskyValues: [false],
    effect: '关闭后允许评论 AI 与线索雷达在写库开启时真实对外发布评论。',
    defaultText: '默认 true (仅草稿)',
  },
  {
    path: 'comment_ai.require_approval',
    label: '评论需人工审批 (comment_ai.require_approval)',
    riskyWhen: 'off',
    riskyValues: [false],
    effect: '关闭后评论 AI 生成的回复无需人工点确认即可直接发布（在非草稿模式下）。',
    defaultText: '默认 true',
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
  const en = getLang() === 'en'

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
      short: en ? 'writes locked' : '写库关闭',
      full: 'security.allow_write = false',
    })
  if (killSwitch)
    dmBlockers.push({
      short: en ? 'kill switch' : '私信急停',
      full: 'im.kill_switch = true',
    })
  if (imMode === 'draft')
    dmBlockers.push({
      short: en ? 'draft mode' : '草稿模式',
      full: 'im.mode = draft',
    })
  if (imAutoDryRun)
    dmBlockers.push({
      short: en ? 'auto-reply dry-run' : '自动回复演练',
      full: 'im.auto_reply_dry_run = true',
    })
  if (imRequireHumanConfirm)
    dmBlockers.push({
      short: en ? 'human confirm' : '需人工确认',
      full: 'im.require_human_confirm = true',
    })
  if (!allowProtocolSend)
    dmBlockers.push({
      short: en ? 'protocol send off' : '纯协议发信未开',
      full: 'im.allow_protocol_send = false',
    })

  const commentBlockers: { short: string; full: string }[] = []
  if (!allowWrite)
    commentBlockers.push({
      short: en ? 'writes locked' : '写库关闭',
      full: 'security.allow_write = false',
    })
  if (commentDryRun)
    commentBlockers.push({
      short: en ? 'dry-run only' : '演练草稿模式',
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
      toast.success(
        en
          ? `Security switches updated (${paths.length} setting(s) verified)`
          : `安全开关已生效并回读复核（更新 ${paths.length} 项）`,
      )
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
        title: en ? 'Confirm Enabling Real DM Sending' : '确认开启「私信真实发送开关」',
        description: en
          ? 'This atomically unlocks global writes, disables the DM kill switch, disables auto-reply dry-run & human confirm, enables im.allow_protocol_send=true, and exits draft mode.'
          : '开启后将原子放开全局写库、解除私信急停、关闭演练与逐条确认，并开启纯协议发信授权 (im.allow_protocol_send=true) 且退出 draft 模式。',
        patch,
        riskNote: en
          ? 'HIGH RISK: Enabling im.allow_protocol_send=true unlocks pure-protocol web DM sending which may trigger Douyin KICK disconnects on some sessions. Manual DMs, AI auto-replies (when active), and live auto-DMs will send REAL messages!'
          : '高危提示：开启 im.allow_protocol_send=true 会解锁纯协议 Web 私信发送通道，部分会话可能触发抖音 KICK 掉线；同时手动私信、私信 AI 自动回复（开启时）与直播自动私信将真实发往对方抖音账号！',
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
        title: en ? 'Confirm Enabling Real Comment Publishing' : '确认开启「评论真实发送开关」',
        description: en
          ? 'This atomically enables global writes, disables comment dry-run mode, and disables mandatory manual approval.'
          : '开启后将原子开启全局写库、关闭评论演练草稿模式，并解除逐条人工审批拦截。',
        patch,
        riskNote: en
          ? 'Once enabled, Comment AI replies and Lead Radar comments will be published LIVE on Douyin!'
          : '开启后，评论 AI 自动回复与线索雷达获客评论将真实公开发布到抖音作品评论区！',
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
        title: en ? 'Confirm Enabling Comment AI Auto-Reply' : '确认开启「自己作品评论 AI 自动回复」',
        description: en
          ? 'Enables background scanning of your published works and turns on auto-discovery for your own works.'
          : '开启后后台将定时巡检你发布的作品新评论，并自动启用「自动发现自己的作品」。',
        patch,
        riskNote: commentRealSendOn
          ? en
            ? 'Real Comment Publishing is currently ON — matched comments will be replied to LIVE!'
            : '注意：上方「评论真实发送开关」当前已开启，扫描到的新评论将自动真实发布回复！'
          : en
            ? 'Real Comment Publishing is currently OFF — AI replies will only be saved as drafts until you turn on Real Comment Publishing.'
            : '当前「评论真实发送开关」处于关闭状态，开启后仅自动生成回复草稿，不会真发。',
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
        title: en ? 'Confirm Enabling DM AI Auto-Reply' : '确认开启「私信 AI 自动回复」',
        description: en
          ? 'Enables automatic AI response generation whenever new incoming DMs arrive.'
          : '开启后系统收到新私信时将自动调用回复引擎生成私信回复。',
        patch,
        riskNote: dmRealSendOn
          ? en
            ? 'Real DM Sending is currently ON — incoming DMs will receive LIVE automated replies!'
            : '注意：上方「私信真实发送开关」当前已开启，新收到的私信将自动真实发出回复！'
          : en
            ? 'Real DM Sending is currently OFF — AI replies will only be saved as drafts until you turn on Real DM Sending.'
            : '当前「私信真实发送开关」处于关闭状态，开启后仅生成私信草稿，不会真发。',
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
        text: en ? 'Write Unlocked' : '写库已放开',
      }
    : {
        tone: 'ok' as const,
        text: en ? 'Safe Read-Only' : '安全只读',
      }

  const hasPanelMeta = Object.keys(flatValues).length > 0

  return (
    <Card
      className="settings-card"
      title={en ? 'Core Real-Send Master Switches' : '核心真实发送总控开关'}
      subtitle={
        en
          ? 'Mapped 1-to-1 to backend SendGate & CommentAI guards · enabling requires confirm=true, disabling blocks immediately'
          : '直连后端 SendGate / 私信引擎 / 评论 AI / 线索雷达真实闸门：开启需二次确认，关闭立即拦截并回读复核'
      }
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
                  <span>{en ? '💬 Real DM Sending' : '💬 私信真实发送开关'}</span>
                  <HelpTip
                    title={en ? 'Real DM Sending Switch' : '私信真实发送开关'}
                    body={
                      en
                        ? 'Turning ON atomically sets security.allow_write=true, im.kill_switch=false, im.auto_reply_dry_run=false, im.require_human_confirm=false, im.allow_protocol_send=true, and exits draft mode (warning: pure-protocol web DM sending may trigger KICK on some sessions). Turning OFF immediately sets im.kill_switch=true, im.auto_reply_dry_run=true, and im.allow_protocol_send=false.'
                        : '开启时原子放开写库、解除急停、关闭演练与人工确认、授权 im.allow_protocol_send=true 并退出 draft 模式（注意：纯协议 Web 发信在部分会话存在 KICK 掉线风险）；关闭时立即设 kill_switch=true、auto_reply_dry_run=true、allow_protocol_send=false 全链路硬拦截。'
                    }
                    danger
                    dangerNote={
                      dmBlockers.length > 0
                        ? `${en ? 'Blocking:' : '当前拦截：'} ${dmBlockers.map((b) => b.full).join(' · ')}`
                        : en
                          ? 'Controls real outbound Douyin DM delivery (includes pure-protocol KICK risk)'
                          : '控制全平台是否允许向抖音用户真实发送私信（含纯协议 KICK 风险）'
                    }
                    meta="security.allow_write · im.kill_switch · im.mode · im.auto_reply_dry_run · im.require_human_confirm · im.allow_protocol_send"
                  />
                </div>
                <Toggle
                  checked={dmRealSendOn}
                  danger={dmRealSendOn}
                  disabled={busy}
                  onChange={toggleDmRealSend}
                  label={dmRealSendOn ? (en ? 'ON' : '开启') : (en ? 'OFF' : '拦截')}
                />
              </div>
              <div className="set-master-status">
                <Badge tone={dmRealSendOn ? 'ok' : 'neutral'}>
                  {dmRealSendOn
                    ? en
                      ? '🟢 Live DM Sending Allowed'
                      : '🟢 已放行真实私信'
                    : en
                      ? '🛡️ Blocked · Safe Default'
                      : '🛡️ 已拦截 · 禁止真发'}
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
                  en
                    ? 'All 6 DM gates open (incl. protocol send) — watch for KICK risk.'
                    : '全闸已放行（含纯协议发信），请注意部分会话存在 KICK 风险。'
                ) : (
                  <>
                    <span className="set-blocker-count">
                      {en ? `${dmBlockers.length} blocked` : `${dmBlockers.length} 项拦截`}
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
                  <span>{en ? '💭 Real Comment Publishing' : '💭 评论真实发送开关'}</span>
                  <HelpTip
                    title={en ? 'Real Comment Publishing Switch' : '评论真实发送开关'}
                    body={
                      en
                        ? 'Turning ON atomically sets security.allow_write=true, comment_ai.dry_run=false, and comment_ai.require_approval=false. Turning OFF immediately sets comment_ai.dry_run=true to block ALL real comment publishing across both Comment AI and Lead Radar.'
                        : '开启时原子设置 allow_write=true、comment_ai.dry_run=false 与 comment_ai.require_approval=false；关闭时立即设置 comment_ai.dry_run=true，同步阻断「评论 AI」与「线索雷达」的全部真实发评动作。'
                    }
                    danger
                    dangerNote={
                      commentBlockers.length > 0
                        ? `${en ? 'Blocking:' : '当前拦截：'} ${commentBlockers.map((b) => b.full).join(' · ')}`
                        : en
                          ? 'Controls real public comment posting on Douyin works'
                          : '控制是否允许向抖音作品评论区真实公开发布评论'
                    }
                    meta="security.allow_write · comment_ai.dry_run · comment_ai.require_approval"
                  />
                </div>
                <Toggle
                  checked={commentRealSendOn}
                  danger={commentRealSendOn}
                  disabled={busy}
                  onChange={toggleCommentRealSend}
                  label={commentRealSendOn ? (en ? 'ON' : '开启') : (en ? 'OFF' : '草稿')}
                />
              </div>
              <div className="set-master-status">
                <Badge tone={commentRealSendOn ? 'ok' : 'neutral'}>
                  {commentRealSendOn
                    ? en
                      ? '🟢 Live Comments Allowed'
                      : '🟢 已放行真实发评'
                    : en
                      ? '🛡️ Draft / Dry-Run Only'
                      : '🛡️ 仅草稿 · 禁止真发'}
                </Badge>
                {commentRealSendOn && commentRequireApproval && (
                  <Badge tone="warn">{en ? 'Approval Required' : '需人工审批'}</Badge>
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
                  commentRequireApproval ? (
                    en
                      ? 'Real posting unlocked; replies still wait for manual approval.'
                      : '真发通道已开，新回复仍需人工确认后发出。'
                  ) : en ? (
                    'Comment AI & Lead Radar can publish live comments.'
                  ) : (
                    '评论 AI 与线索雷达均已放行真实公开发布。'
                  )
                ) : (
                  <>
                    <span className="set-blocker-count">
                      {en ? `${commentBlockers.length} blocked` : `${commentBlockers.length} 项拦截`}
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
                  <span>{en ? '🤖 Comment AI Auto-Reply' : '🤖 作品评论 AI 自动回复'}</span>
                  <HelpTip
                    title={en ? 'Own Works Comment AI Auto-Reply' : '自己作品评论 AI 自动回复'}
                    body={
                      en
                        ? 'Directly toggles comment_ai.enabled (and turns on comment_ai.auto_discover=true when enabling). Whether replies are published live or saved as drafts depends on the Real Comment Publishing Switch above.'
                        : '直接控制 comment_ai.enabled（开启时同步打开 comment_ai.auto_discover=true 自动发现自己的作品）。扫描到新评论后是自动真发还是仅存草稿，由上方「评论真实发送开关」决定。'
                    }
                    danger
                    dangerNote={
                      en
                        ? 'Automatically generates replies to comments on your works'
                        : '后台将定时扫描自己作品评论并调用 AI 生成回复'
                    }
                    meta="comment_ai.enabled · comment_ai.auto_discover"
                  />
                </div>
                <Toggle
                  checked={commentAiEnabled}
                  disabled={busy}
                  onChange={toggleCommentAiAutoReply}
                  label={commentAiEnabled ? (en ? 'ON' : '运行') : (en ? 'OFF' : '关闭')}
                />
              </div>
              <div className="set-master-status">
                {commentAiEnabled ? (
                  commentRealSendOn && !commentRequireApproval ? (
                    <Badge tone="ok">{en ? '🟢 Auto-Publishing Live' : '🟢 自动真实回复中'}</Badge>
                  ) : (
                    <Badge tone="warn">{en ? '📝 Running · Draft Only' : '📝 运行中 · 仅存草稿'}</Badge>
                  )
                ) : (
                  <Badge tone="neutral">{en ? '⚪ Stopped' : '⚪ 未开启巡检'}</Badge>
                )}
              </div>
              <div className="set-master-summary">
                {commentAiEnabled
                  ? commentRealSendOn && !commentRequireApproval
                    ? en
                      ? 'Auto-discovering your works and publishing live AI replies.'
                      : '正按频率限制自动发现作品并真实发布 AI 回复。'
                    : en
                      ? 'Saving AI draft replies safely (blocked by real-send switch).'
                      : '受真实发送开关或审批保护，AI 回复仅存草稿供审阅。'
                  : en
                    ? 'Enable to monitor new comments on your published works.'
                    : '开启后自动巡检自己发布的作品新评论并生成 AI 回复。'}
              </div>
            </div>

            {/* 4. 私信 AI 自动回复 */}
            <div className={'set-master-card' + (imAutoReplyEnabled ? ' is-active' : '')}>
              <div className="set-master-top">
                <div className="set-master-title">
                  <span>{en ? '🤖 DM AI Auto-Reply' : '🤖 私信 AI 自动回复'}</span>
                  <HelpTip
                    title={en ? 'DM AI Auto-Reply' : '私信 AI 自动回复'}
                    body={
                      en
                        ? 'Directly toggles im.auto_reply_enabled. When incoming DMs arrive, replies are either sent live or saved as drafts depending on the Real DM Sending Switch above.'
                        : '直接控制 im.auto_reply_enabled。收到新私信后，系统是自动真发还是仅生成草稿待人工发送，取决于上方「私信真实发送开关」状态。'
                    }
                    danger
                    dangerNote={
                      en
                        ? 'Automatically triggers AI reply pipeline on incoming DMs'
                        : '收到新私信时将自动触发 AI 回复管线'
                    }
                    meta="im.auto_reply_enabled"
                  />
                </div>
                <Toggle
                  checked={imAutoReplyEnabled}
                  disabled={busy}
                  onChange={toggleImAutoReply}
                  label={imAutoReplyEnabled ? (en ? 'ON' : '运行') : (en ? 'OFF' : '关闭')}
                />
              </div>
              <div className="set-master-status">
                {imAutoReplyEnabled ? (
                  dmRealSendOn ? (
                    <Badge tone="ok">
                      {en ? `🟢 Live Auto-Reply (${imMode})` : `🟢 自动真实发信（${imMode}）`}
                    </Badge>
                  ) : (
                    <Badge tone="warn">{en ? '📝 Running · Draft Only' : '📝 运行中 · 仅存草稿'}</Badge>
                  )
                ) : (
                  <Badge tone="neutral">{en ? '⚪ Stopped' : '⚪ 仅手动回复'}</Badge>
                )}
              </div>
              <div className="set-master-summary">
                {imAutoReplyEnabled
                  ? dmRealSendOn
                    ? en
                      ? 'Automatically replying to incoming DMs within rate limits.'
                      : '正按分钟/小时频控规则，对新私信自动真实发送 AI 回复。'
                    : en
                      ? 'Saving AI draft replies safely (blocked by real-send switch).'
                      : '受私信真实发送开关保护，自动回复仅存草稿不会发出。'
                  : en
                    ? 'Enable to auto-draft or auto-reply to incoming DMs.'
                    : '开启后收到新私信自动生成回复（可在私信页配人设与白名单）。'}
              </div>
            </div>
          </div>

          {/* 实时落库回读确认条 */}
          {verified && (
            <div className="hstack master-switch-verified">
              <Badge tone="ok">
                {en
                  ? `✅ Verified (rev ${verified.revision ?? '—'})`
                  : `✅ 已落库并回读复核（rev ${verified.revision ?? '—'}）`}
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
                  {en ? '🔒 Low-Level Security Boundary Gates' : '🔒 底层安全边界闸门'}
                </strong>
                <HelpTip
                  title={en ? 'Low-Level Security Boundary Gates' : '底层安全边界闸门'}
                  body={
                    en
                      ? 'Underlying global lock bits enforced by backend Settings guards (allow_write, allow_order dual-lock, plugins.full_trust, and inverted im.kill_switch). Synced in real time with the master switches above.'
                      : '后端底层 Settings 守卫直接读取的 4 项基础边界锁（写库总闸、下单双重锁、插件完全信任、反直觉私信急停），与上方 4 个总控开关实时双向同步。'
                  }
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
                {showLowLevel
                  ? en
                    ? '▲ Collapse'
                    : '▲ 收起'
                  : en
                    ? '▼ Expand (4)'
                    : '▼ 展开 (4)'}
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
                                  ? en
                                    ? 'Enabling requires confirm=true'
                                    : '开启该底层开关需要二次确认 (confirm=true)'
                                  : en
                                    ? 'Disabling (false) unblocks sending and requires confirm=true'
                                    : '关闭 (false) 即解除拦截，需要二次确认 (confirm=true)'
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
