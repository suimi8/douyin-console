// 评论 AI：4 步顺序分步向导（配置人设与试测 → 发现监控作品 → 扫描与审校 → 真发总闸与合规审计）
//
// 后端: GET/PATCH /api/comment_ai/config, POST /api/comment_ai/scan,
//       POST /api/comment_ai/pending/{id}/resolve
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, assertOk, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { usePermissions } from '../hooks/usePermissions'
import { useViewMode, SimpleGuideBox } from '../hooks/useViewMode'
import { t, useLang } from '../i18n'
import {
  Async,
  Badge,
  Button,
  Card,
  Confirm,
  Empty,
  ErrorBox,
  Field,
  Input,
  Modal,
  Mono,
  Page,
  Row,
  Stack,
  Table,
  Textarea,
  Toggle,
  ago,
} from '../components/ui'
import type { TableColumn, Tone } from '../components/ui'
import PageSettings from '../components/settings/PageSettings'
import OtherVideoCommentFlow from '../components/OtherVideoCommentFlow'
import { toast } from '../components/Toast'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  type WizardStepDef,
} from '../components/StepWizard'

type CommentStep = 'setup' | 'targets' | 'review' | 'publish'

interface CaiConfig {
  enabled?: boolean
  auto_send?: boolean
  dry_run?: boolean
  persona?: string
  prompt?: string
  auto_discover?: boolean
  targets?: string[]
  scan_interval_s?: number
  max_works?: number
  comments_per_work?: number
  max_replies_per_run?: number
  max_replies_per_hour?: number
  max_chars?: number
  reply_to_replies?: boolean
  reply_to_self?: boolean
  require_approval?: boolean
  public_refusal?: boolean
  context_turns?: number
  min_comment_chars?: number
  skip_keywords?: string[]
  allow_write?: boolean
  llm_ready?: boolean
}

interface CaiJob {
  id?: number
  account_id?: string
  aweme_id?: string
  aweme_desc?: string
  cid?: string
  parent_cid?: string
  peer_uid?: string
  peer_name?: string
  in_text?: string
  out_text?: string
  status?: string
  reason?: string
  model?: string
  error?: string
  created_at?: number
  sent_at?: number
}

interface CaiTarget {
  aweme_id?: string
  desc?: string
  enabled?: boolean | number
  last_scan_at?: number
  last_error?: string
}

interface CaiSafety {
  persona_name?: string
  categories?: { key?: string; name?: string }[]
  values?: string
  refusal?: string
}

interface CaiStatus {
  account_id?: string
  config?: CaiConfig
  can_publish?: boolean
  real_send_ready?: boolean
  session_degraded?: boolean
  protocol_comment_ready?: boolean
  protocol_comment_code?: string
  protocol_comment_reason?: string
  gate_reason?: string
  stats?: Record<string, number>
  recent?: CaiJob[]
  pending?: CaiJob[]
  drafts?: CaiJob[]
  targets?: CaiTarget[]
  runtime?: Record<string, number>
  safety?: CaiSafety
  changed?: string[]
}

interface RecognizedVideoInfo {
  ok?: boolean
  cached?: boolean
  aweme_id?: string
  kind?: string
  title?: string
  author?: string
  tags?: string[]
  music?: string
  poi?: string
  duration_s?: number
  cover?: string
  visual_summary?: string
  hot_comments?: string[]
  signals?: string[]
  recognized_summary?: string
  error?: string
}

interface CaiPreviewResp {
  ok?: boolean
  mode?: 'other_video' | 'own_reply' | string
  reply?: string
  model?: string
  grounded_in?: string
  aweme_desc?: string
  recognized_video?: RecognizedVideoInfo | null
  skipped?: boolean
  reason?: string
  error?: string
}

interface CaiScanResp {
  ok?: boolean
  skipped?: string
  error?: string
  errors?: string[]
  targets?: number
  generated?: number
  sent?: number
  drafts?: number
  failed?: number
}

function splitList(raw: string): string[] {
  return raw
    .split(/[\n,;，；]/)
    .map((s) => s.trim())
    .filter(Boolean)
}

function joinList(arr?: string[]): string {
  return (arr ?? []).join('\n')
}

function intOf(val: string, fallback: number): number {
  const n = parseInt(val, 10)
  return Number.isNaN(n) ? fallback : n
}

function statusTone(s?: string): Tone {
  switch (s) {
    case 'sent':
      return 'ok'
    case 'draft':
      return 'info'
    case 'pending':
      return 'warn'
    case 'failed':
      return 'bad'
    case 'skipped':
    default:
      return 'neutral'
  }
}

function scanSummary(res?: CaiScanResp | null): string | null {
  if (!res) return null
  if (res.skipped) return t('cai.scan.skipped', { why: res.skipped })
  if (res.error) return t('cai.scan.error', { err: res.error })
  return t('cai.scan.done', {
    targets: res.targets ?? 0,
    generated: res.generated ?? 0,
    sent: res.sent ?? 0,
    drafts: res.drafts ?? 0,
    failed: res.failed ?? 0,
  })
}

function JobTable(props: {
  rows: CaiJob[]
  emptyLabel: string
  busy?: boolean
  simple?: boolean
  onSend?: (row: CaiJob) => void
  onEdit?: (row: CaiJob) => void
  onDismiss?: (row: CaiJob) => void
}) {
  const allColumns: TableColumn<CaiJob>[] = [
    {
      key: 'id',
      label: '#',
      width: 50,
      shrink: true,
      render: (r) => <Mono>{r.id ?? '—'}</Mono>,
    },
    {
      key: 'aweme',
      label: t('cai.col.aweme'),
      width: 140,
      shrink: true,
      render: (r) => (
        <span className="hint clamp-2" title={r.aweme_id}>
          {r.aweme_desc || r.aweme_id || '—'}
        </span>
      ),
    },
    {
      key: 'peer',
      label: t('cai.col.peer'),
      width: 100,
      shrink: true,
      render: (r) => (
        <span className="hint clamp-2" title={r.peer_uid}>
          {r.peer_name || r.peer_uid || '—'}
        </span>
      ),
    },
    {
      key: 'in_text',
      label: t('cai.col.in_text'),
      render: (r) => <span className="clamp-2">{r.in_text || '—'}</span>,
    },
    {
      key: 'out_text',
      label: t('cai.col.out_text'),
      render: (r) => (
        <span className="clamp-2" style={{ color: 'var(--fg)', fontWeight: 500 }}>
          {r.out_text || '—'}
        </span>
      ),
    },
    {
      key: 'status',
      label: t('cai.col.status'),
      width: 80,
      shrink: true,
      render: (r) => <Badge tone={statusTone(r.status)}>{r.status || '—'}</Badge>,
    },
    {
      key: 'model',
      label: t('cai.col.model'),
      width: 90,
      shrink: true,
      render: (r) => <span className="hint">{r.model || '—'}</span>,
    },
    {
      key: 'created_at',
      label: t('cai.col.created'),
      width: 90,
      shrink: true,
      render: (r) => <span className="hint">{r.created_at ? ago(r.created_at) : '—'}</span>,
    },
    {
      key: 'actions',
      label: t('cai.col.actions'),
      width: 160,
      shrink: true,
      render: (r) => (
        <Row gap={6}>
          {props.onSend ? (
            <Button size="sm" kind="primary" disabled={props.busy} onClick={() => props.onSend?.(r)}>
              {t('cai.btn.send')}
            </Button>
          ) : null}
          {props.onEdit ? (
            <Button size="sm" kind="default" disabled={props.busy} onClick={() => props.onEdit?.(r)}>
              {t('cai.btn.edit')}
            </Button>
          ) : null}
          {props.onDismiss ? (
            <Button size="sm" kind="ghost" disabled={props.busy} onClick={() => props.onDismiss?.(r)}>
              {t('cai.btn.dismiss')}
            </Button>
          ) : null}
        </Row>
      ),
    },
  ]
  const columns = props.simple
    ? allColumns.filter((c) => !['id', 'model', 'status'].includes(c.key))
    : allColumns

  return (
    <Table
      columns={columns}
      rows={props.rows}
      rowKey={(r, i) => String(r.id ?? i)}
      empty={<Empty label={props.emptyLabel} />}
    />
  )
}

function RecentTable(props: { rows: CaiJob[]; simple?: boolean }) {
  const allColumns: TableColumn<CaiJob>[] = [
    {
      key: 'id',
      label: '#',
      width: 50,
      shrink: true,
      render: (r) => <Mono>{r.id ?? '—'}</Mono>,
    },
    {
      key: 'aweme',
      label: t('cai.col.aweme'),
      width: 140,
      shrink: true,
      render: (r) => (
        <span className="hint clamp-2" title={r.aweme_id}>
          {r.aweme_desc || r.aweme_id || '—'}
        </span>
      ),
    },
    {
      key: 'peer',
      label: t('cai.col.peer'),
      width: 100,
      shrink: true,
      render: (r) => (
        <span className="hint clamp-2" title={r.peer_uid}>
          {r.peer_name || r.peer_uid || '—'}
        </span>
      ),
    },
    {
      key: 'in_text',
      label: t('cai.col.in_text'),
      render: (r) => <span className="clamp-2">{r.in_text || '—'}</span>,
    },
    {
      key: 'out_text',
      label: t('cai.col.out_text'),
      render: (r) => <span className="clamp-2">{r.out_text || '—'}</span>,
    },
    {
      key: 'status',
      label: t('cai.col.status'),
      width: 80,
      shrink: true,
      render: (r) => <Badge tone={statusTone(r.status)}>{r.status || '—'}</Badge>,
    },
    {
      key: 'reason',
      label: t('cai.col.reason'),
      width: 120,
      shrink: true,
      render: (r) => <span className="hint clamp-2">{r.reason || r.error || '—'}</span>,
    },
    {
      key: 'model',
      label: t('cai.col.model'),
      width: 90,
      shrink: true,
      render: (r) => <span className="hint">{r.model || '—'}</span>,
    },
    {
      key: 'created_at',
      label: t('cai.col.created'),
      width: 90,
      shrink: true,
      render: (r) => <span className="hint">{r.created_at ? ago(r.created_at) : '—'}</span>,
    },
  ]
  const columns = props.simple
    ? allColumns.filter((c) => !['id', 'model', 'reason'].includes(c.key))
    : allColumns

  return (
    <Table
      columns={columns}
      rows={props.rows}
      rowKey={(r, i) => String(r.id ?? i)}
      empty={<Empty label={t('cai.empty.recent')} />}
    />
  )
}

function TargetTable(props: {
  rows: CaiTarget[]
  busy?: boolean
  simple?: boolean
  onToggle?: (row: CaiTarget, nextEnabled: boolean) => void
}) {
  const shown = props.rows.slice(0, 50)
  const allColumns: TableColumn<CaiTarget>[] = [
    {
      key: 'aweme_id',
      label: t('cai.targets.aweme'),
      width: 190,
      shrink: true,
      render: (r) => <Mono>{r.aweme_id || '—'}</Mono>,
    },
    {
      key: 'desc',
      label: t('cai.targets.desc'),
      render: (r) => <span className="clamp-2">{r.desc || '—'}</span>,
    },
    {
      key: 'enabled',
      label: t('cai.targets.enabled'),
      width: 140,
      shrink: true,
      render: (r) => (
        <Row gap={6}>
          <Badge tone={r.enabled ? 'ok' : 'neutral'}>
            {r.enabled ? '自动回复中' : '已暂停'}
          </Badge>
          {props.onToggle && r.aweme_id ? (
            <Button
              size="sm"
              kind="ghost"
              disabled={props.busy}
              onClick={() => props.onToggle?.(r, !r.enabled)}
            >
              {r.enabled ? '暂停' : '开启'}
            </Button>
          ) : null}
        </Row>
      ),
    },
    {
      key: 'last_scan_at',
      label: t('cai.targets.last_scan'),
      width: 100,
      shrink: true,
      render: (r) => <span className="hint">{r.last_scan_at ? ago(r.last_scan_at) : '—'}</span>,
    },
    {
      key: 'last_error',
      label: t('cai.targets.error'),
      render: (r) => <span className="hint clamp-2">{r.last_error || '—'}</span>,
    },
  ]
  const columns = props.simple
    ? allColumns.filter((c) => !['aweme_id', 'last_error'].includes(c.key))
    : allColumns

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8, width: '100%' }}>
      <Table
        columns={columns}
        rows={shown}
        rowKey={(r, i) => (r.aweme_id || '') + i}
        empty={<Empty label={t('cai.empty.targets')} />}
      />
      {props.rows.length > shown.length ? (
        <div className="hint">{t('cai.targets.more', { n: props.rows.length - shown.length })}</div>
      ) : null}
    </div>
  )
}

export default function CommentAI(props?: { embedded?: boolean }) {
  useLang()
  const { activeAccountId: accountId, activeAccount } = useAccount()
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()

  const q = useQuery(
    () => api.get<CaiStatus>('/api/comment_ai/status'),
    [accountId],
    { enabled: !!accountId },
  )

  const [commentFlow, setCommentFlow] = useState<'own' | 'other'>('own')
  const [step, setStep] = useState<CommentStep>('setup')
  const initStepAppliedRef = useRef(false)
  const [targetInput, setTargetInput] = useState('')
  const [confirmRealSend, setConfirmRealSend] = useState(false)
  const [previewComment, setPreviewComment] = useState('')
  const [previewDesc, setPreviewDesc] = useState('')
  const [recognizedVideo, setRecognizedVideo] = useState<RecognizedVideoInfo | null>(null)
  const [switchMsg, setSwitchMsg] = useState('')

  useEffect(() => {
    initStepAppliedRef.current = false
    setStep('setup')
  }, [accountId])

  useEffect(() => {
    const d = q.data
    if (!d || initStepAppliedRef.current) return
    initStepAppliedRef.current = true
    const cfg = d.config ?? {}
    const enabledIds = new Set<string>()
    for (const tg of d.targets ?? []) {
      if (tg.enabled) enabledIds.add(tg.aweme_id || '__enabled')
    }
    for (const tid of cfg.targets ?? []) {
      if (tid.trim()) enabledIds.add(tid.trim())
    }
    const setupReady =
      Boolean(accountId) &&
      Boolean(cfg.llm_ready) &&
      Boolean((cfg.persona || '').trim() || (cfg.prompt || '').trim())
    const hasTasks = (d.pending?.length ?? 0) + (d.recent?.length ?? 0) > 0
    if (setupReady && enabledIds.size > 0 && hasTasks) {
      setStep('review')
    }
  }, [q.data, accountId])

  const [enabled, setEnabled] = useState(false)
  const [autoSend, setAutoSend] = useState(true)
  const [autoDiscover, setAutoDiscover] = useState(true)
  const [replyToReplies, setReplyToReplies] = useState(true)
  const [replyToSelf, setReplyToSelf] = useState(true)
  const [requireApproval, setRequireApproval] = useState(false)
  const [publicRefusal, setPublicRefusal] = useState(false)
  const [persona, setPersona] = useState('')
  const [prompt, setPrompt] = useState('')
  const [targetsText, setTargetsText] = useState('')
  const [skipText, setSkipText] = useState('')
  const [scanInterval, setScanInterval] = useState('300')
  const [maxWorks, setMaxWorks] = useState('20')
  const [commentsPerWork, setCommentsPerWork] = useState('50')
  const [maxRepliesPerRun, setMaxRepliesPerRun] = useState('5')
  const [maxRepliesPerHour, setMaxRepliesPerHour] = useState('20')
  const [maxChars, setMaxChars] = useState('120')
  const [contextTurns, setContextTurns] = useState('6')
  const [minCommentChars, setMinCommentChars] = useState('2')
  const [showSafety, setShowSafety] = useState(false)
  const [editRow, setEditRow] = useState<CaiJob | null>(null)
  const [editText, setEditText] = useState('')

  useEffect(() => {
    const c = q.data?.config
    if (!c) return
    setEnabled(!!c.enabled)
    setAutoSend(c.auto_send !== undefined ? c.auto_send !== false : c.dry_run === false)
    setAutoDiscover(c.auto_discover !== false)
    setReplyToReplies(c.reply_to_replies !== false)
    setReplyToSelf(c.reply_to_self !== false)
    setRequireApproval(!!c.require_approval)
    setPublicRefusal(!!c.public_refusal)
    setPersona(c.persona || '')
    setPrompt(c.prompt || '')
    setTargetsText(joinList(c.targets))
    setSkipText(joinList(c.skip_keywords))
    setScanInterval(String(c.scan_interval_s ?? 300))
    setMaxWorks(String(c.max_works ?? 20))
    setCommentsPerWork(String(c.comments_per_work ?? 50))
    setMaxRepliesPerRun(String(c.max_replies_per_run ?? 5))
    setMaxRepliesPerHour(String(c.max_replies_per_hour ?? 20))
    setMaxChars(String(c.max_chars ?? 120))
    setContextTurns(String(c.context_turns ?? 6))
    setMinCommentChars(String(c.min_comment_chars ?? 2))
  }, [q.data?.config])

  const save = useAction(async () => {
    const c = q.data?.config ?? {}
    const body = {
      enabled,
      auto_send: autoSend,
      dry_run: !autoSend,
      persona,
      prompt,
      auto_discover: autoDiscover,
      targets: splitList(targetsText),
      scan_interval_s: intOf(scanInterval, c.scan_interval_s ?? 300),
      max_works: intOf(maxWorks, c.max_works ?? 20),
      comments_per_work: intOf(commentsPerWork, c.comments_per_work ?? 50),
      max_replies_per_run: intOf(maxRepliesPerRun, c.max_replies_per_run ?? 5),
      max_replies_per_hour: intOf(maxRepliesPerHour, c.max_replies_per_hour ?? 20),
      max_chars: intOf(maxChars, c.max_chars ?? 120),
      reply_to_replies: replyToReplies,
      reply_to_self: replyToSelf,
      require_approval: requireApproval,
      public_refusal: publicRefusal,
      context_turns: intOf(contextTurns, c.context_turns ?? 6),
      min_comment_chars: intOf(minCommentChars, c.min_comment_chars ?? 2),
      skip_keywords: splitList(skipText),
    }
    const r = await api.patch<CaiStatus>('/api/comment_ai/config', body)
    q.reload()
    return r
  })

  const scan = useAction(async (specificTarget?: string) => {
    let payload: Record<string, unknown> | undefined = undefined
    if (specificTarget && specificTarget.trim()) {
      payload = { target: specificTarget.trim() }
    }
    const r = await api.post<CaiScanResp>(
      '/api/comment_ai/scan',
      payload,
      { force: true },
      180000,
    )
    q.reload()
    return r
  })

  const quickSwitch = useAction(async (patch: Record<string, unknown>, confirm: boolean, label: string) => {
    setSwitchMsg('')
    try {
      const r = await api.patch<{ ok?: boolean; results?: { path?: string; ok?: boolean; error?: string }[] }>(
        '/api/settings',
        { patch, confirm },
      )
      const bad = (r.results ?? []).filter((it) => it.ok === false)
      if (bad.length > 0) {
        throw new Error(bad.map((b) => `${b.path}: ${b.error || '更新失败'}`).join('; '))
      }
      setSwitchMsg(label)
      toast.success(label)
      q.reload()
      return r
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err || '切换开关失败')
      toast.error(msg)
      throw err
    }
  })

  const discoverOwn = useAction(async () => {
    const r = await api.post<{ ok?: boolean; discovered?: number }>('/api/comment_ai/discover')
    q.reload()
    return r
  })

  const toggleWorkTarget = useAction(async (row: CaiTarget, nextEnabled: boolean) => {
    const r = await api.post<{ ok?: boolean; error?: string }>(
      `/api/comment_ai/targets/${encodeURIComponent(row.aweme_id || '')}/toggle`,
      { enabled: nextEnabled, desc: row.desc || '' },
    )
    assertOk(r, '切换作品自动回复失败')
    q.reload()
    return r
  })

  const recognizeVideoAction = useAction(async (force = false) => {
    const target = previewDesc.trim()
    if (!target) throw new Error('请先粘贴抖音视频链接、分享文案或 19 位视频 ID')
    const r = await api.post<RecognizedVideoInfo>(
      '/api/comment_ai/recognize_video',
      {
        target,
        with_vision: true,
        force_refresh: force,
      },
      undefined,
      45000,
    )
    if (r.ok === false) throw new Error(r.error || '视频自动识别失败')
    setRecognizedVideo(r)
    return r
  })

  const previewAi = useAction(async () => {
    const rawVideo = previewDesc.trim()
    const useCachedSummary =
      recognizedVideo?.ok && recognizedVideo.recognized_summary
        ? recognizedVideo.recognized_summary
        : ''
    const r = await api.post<CaiPreviewResp>(
      '/api/comment_ai/preview',
      {
        mode: 'own_reply',
        comment_text: previewComment.trim(),
        topic_prompt: '',
        aweme_desc: useCachedSummary || rawVideo,
        video_url: useCachedSummary ? '' : rawVideo,
        auto_recognize: !useCachedSummary && Boolean(rawVideo),
        author: '网友',
        persona_override: persona.trim() ? persona.trim() : undefined,
        prompt_override: prompt.trim() ? prompt.trim() : undefined,
      },
      undefined,
      45000,
    )
    if (r.ok === false) throw new Error(r.error || '预览生成失败')
    if (r.recognized_video && r.recognized_video.ok) {
      setRecognizedVideo(r.recognized_video)
    }
    return r
  })

  const resolve = useAction(async (row: CaiJob, action: 'send' | 'dismiss', text: string) => {
    const r = await api.post<{ ok?: boolean; error?: string; result?: unknown }>(
      `/api/comment_ai/pending/${row.id}/resolve`,
      { action, text },
    )
    assertOk(r, t('cai.resolve.failed'))
    q.reload()
    return r
  })

  const openEdit = (row: CaiJob) => {
    resolve.clear()
    setEditRow(row)
    setEditText(row.out_text || '')
  }

  const submitEdit = async () => {
    if (!editRow) return
    const r = await resolve.run(editRow, 'send', editText)
    if (r) setEditRow(null)
  }

  const handleStartTargetScan = async () => {
    if (!targetInput.trim()) return
    const res = await scan.run(targetInput.trim())
    if (res && !res.error) {
      setStep('review')
    }
  }

  if (!accountId) {
    const emptyContent = <Empty label={t('cai.no_account')} hint={t('cai.no_account_hint')} />
    if (props?.embedded) return <div className="plugin-workbench-card">{emptyContent}</div>
    return <Page fullWidth title={t('cai.title')} desc={t('cai.desc')}>{emptyContent}</Page>
  }

  const renderWorkbenchContent = (d: CaiStatus) => {
    const cfg = d.config ?? {}
    const stats = d.stats ?? {}
    const safety = d.safety

    const pendingCount = d.pending?.length ?? 0
    const draftsCount = d.drafts?.length ?? 0
    const recentCount = d.recent?.length ?? 0

    const enabledTargetIds = new Set<string>()
    for (const tg of d.targets ?? []) {
      if (tg.enabled) enabledTargetIds.add(tg.aweme_id || '__enabled')
    }
    for (const tid of cfg.targets ?? []) {
      if (tid.trim()) enabledTargetIds.add(tid.trim())
    }
    const enabledTargetCount = enabledTargetIds.size

    const step1Done =
      Boolean(accountId) &&
      Boolean(cfg.llm_ready) &&
      Boolean((persona || '').trim() || (prompt || '').trim())
    const step2Done = enabledTargetCount > 0
    const step3Done = pendingCount + draftsCount + recentCount > 0 || Boolean(scan.result?.ok)
    const step4Done = Boolean(d.can_publish) || (stats.sent ?? 0) > 0

    const wizardSteps: WizardStepDef<CommentStep>[] = [
      {
        id: 'setup',
        title: '配置人设规则与 AI 试测',
        desc: '核验账号与模型就绪状态，配置人设规则并试测 AI 回复贴合度',
        done: step1Done,
        badge: previewAi.result?.ok ? '试测通过' : (cfg.llm_ready ? '模型就绪' : '待配置'),
      },
      {
        id: 'targets',
        title: '发现并勾选监控作品',
        desc: '拉取名下作品逐条启停监控，或手动指定待监控作品链接',
        done: step2Done,
        badge: enabledTargetCount > 0 ? `监控 ${enabledTargetCount} 作品` : '待选作品',
        lockReason: '请先在第 1 步确认账号、模型就绪并配置回复人设',
      },
      {
        id: 'review',
        title: '扫描评论与人工审校',
        desc: '立即扫描作品评论，审批、修改、发送或忽略 AI 生成回复',
        done: step3Done,
        badge:
          pendingCount > 0
            ? `待审 ${pendingCount}`
            : recentCount > 0
              ? `已处理 ${recentCount}`
              : '待扫描',
        lockReason: '请先在第 2 步发现并启用至少 1 个监控作品',
      },
      {
        id: 'publish',
        title: '真发总闸与安全合规审计',
        desc: '管控评论真实发送开关、审批策略、安全边界与拦截日志',
        unlocked: step1Done && enabledTargetCount > 0,
        done: step4Done,
        badge: d.can_publish ? '真发已开' : '安全演练',
        lockReason: '请先在第 1 步完成人设配置并在第 2 步启用至少 1 个监控作品',
      },
    ]

    const blockedLogs = (d.recent ?? []).filter(
      (r) => r.status === 'skipped' || r.status === 'failed',
    )

    return (
      <div className="wiz-shell" style={{ width: '100%' }}>
        {showDetails ? (
          <>
            {/* 紧凑顶部状态头 */}
            <div className="plugin-workbench-card" style={{ padding: '14px 18px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
                <div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 22 }}>💬</span>
                    <h2 style={{ margin: 0, fontSize: 17, fontWeight: 800, color: 'var(--fg)' }}>
                      评论区 AI 智能互动机器人 (AI 获客与自动回复)
                    </h2>
                    <span className="plugin-tag-pill">
                      官方插件 · comment.ai.bot
                    </span>
                    {cfg.llm_ready ? (
                      <span style={{
                        padding: '2px 10px',
                        borderRadius: 6,
                        fontSize: 12,
                        fontWeight: 600,
                        background: 'rgba(16, 185, 129, 0.15)',
                        color: '#059669',
                        border: '1px solid rgba(16, 185, 129, 0.3)',
                      }}>
                        🟢 DeepSeek/LLM 驱动就绪
                      </span>
                    ) : (
                      <span style={{
                        padding: '2px 10px',
                        borderRadius: 6,
                        fontSize: 12,
                        fontWeight: 600,
                        background: 'rgba(239, 68, 68, 0.12)',
                        color: '#ef4444',
                        border: '1px solid rgba(239, 68, 68, 0.25)',
                      }}>
                        🔴 LLM 模型未就绪
                      </span>
                    )}
                    <span style={{
                      padding: '2px 10px',
                      borderRadius: 6,
                      fontSize: 12,
                      fontWeight: 600,
                      background: d.can_publish ? 'rgba(59, 130, 246, 0.12)' : 'rgba(245, 158, 11, 0.12)',
                      color: d.can_publish ? '#2563eb' : '#d97706',
                    }}>
                      {d.can_publish ? '🚀 真发已开启' : '🛡️ 安全演练模式'}
                    </span>
                  </div>
                  <p style={{ margin: '6px 0 0', fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.45 }}>
                    按顺序完成「人设试测 → 勾选监控作品 → 扫描审校 → 真发总闸」，实现紧扣网友评论的拟人化自动回复
                  </p>
                </div>

                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  <Button size="sm" kind="ghost" busy={q.loading} onClick={q.reload}>
                    🔄 {t('cai.btn.refresh')}
                  </Button>
                </div>
              </div>
            </div>

            {/* 紧凑 5 栏核心运行指标条 */}
            <div className="plugin-stat-grid">
              <div className="plugin-stat-card" style={{ padding: '12px 14px' }}>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 2 }}>⏳ 待审待确认回复</div>
                <div style={{ fontSize: 22, fontWeight: 800, color: '#f59e0b' }}>
                  {stats.pending ?? 0}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                  需人工确认后发表
                </div>
              </div>

              <div className="plugin-stat-card" style={{ padding: '12px 14px' }}>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 2 }}>📝 已生成草稿</div>
                <div style={{ fontSize: 22, fontWeight: 800, color: '#3b82f6' }}>
                  {stats.draft ?? 0}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                  AI 拟定评论草稿
                </div>
              </div>

              <div className="plugin-stat-card" style={{ padding: '12px 14px' }}>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 2 }}>✅ 已成功发送</div>
                <div style={{ fontSize: 22, fontWeight: 800, color: '#10b981' }}>
                  {stats.sent ?? 0}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                  已发表至抖音评论区
                </div>
              </div>

              <div className="plugin-stat-card" style={{ padding: '12px 14px' }}>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 2 }}>❌ 异常与失败</div>
                <div style={{ fontSize: 22, fontWeight: 800, color: '#ef4444' }}>
                  {stats.failed ?? 0}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                  网络或频率安全拦截
                </div>
              </div>

              <div className="plugin-stat-card" style={{ padding: '12px 14px' }}>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 2 }}>🛡️ 敏感词跳过</div>
                <div style={{ fontSize: 22, fontWeight: 800, color: '#8b5cf6' }}>
                  {stats.skipped ?? 0}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                  命中黑名单安全跳过
                </div>
              </div>
            </div>
          </>
        ) : (
          <div className="simple-kpi-strip">
            <div className="simple-kpi-item">
              <span>当前抖音号</span>
              <strong>{String(activeAccount?.label || activeAccount?.nickname || '已绑定账号')}</strong>
            </div>
            <div className="simple-kpi-item">
              <span>监控作品</span>
              <strong>{enabledTargetCount} 个</strong>
            </div>
            <div className="simple-kpi-item">
              <span>待审核回复</span>
              <strong>{stats.pending ?? 0} 条</strong>
            </div>
            <div className="simple-kpi-item">
              <span>已成功回复</span>
              <strong>{stats.sent ?? 0} 条</strong>
            </div>
            <div style={{ marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 8 }}>
              <Badge tone={d.can_publish ? 'ok' : 'warn'}>
                {d.can_publish ? '🟢 自动回复已开启' : '🧪 演练预览模式'}
              </Badge>
              <Button size="sm" kind="ghost" busy={q.loading} onClick={q.reload}>
                🔄 刷新
              </Button>
            </div>
          </div>
        )}

        {/* 双流程彻底分离切换栏：自己作品自动回复 vs 评论他人视频 */}
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))',
            gap: 10,
          }}
        >
          <button
            type="button"
            onClick={() => setCommentFlow('own')}
            style={{
              textAlign: 'left',
              padding: '12px 16px',
              borderRadius: 12,
              cursor: 'pointer',
              border: commentFlow === 'own' ? '2px solid #2563eb' : '1px solid var(--line)',
              background: commentFlow === 'own' ? 'rgba(37, 99, 235, 0.08)' : 'var(--panel)',
              color: 'var(--fg)',
              display: 'flex',
              flexDirection: 'column',
              gap: 4,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
              <span style={{ fontSize: 15, fontWeight: 800 }}>🏠 回复自己作品评论（博主视角）</span>
              <Badge tone={commentFlow === 'own' ? 'info' : 'neutral'}>4 步自动监控回复</Badge>
            </div>
            <span style={{ fontSize: 12.5, color: 'var(--fg2)' }}>
              监控自己发布的抖音作品，按博主口吻紧扣网友留言自动生成草稿或直接回复
            </span>
          </button>

          <button
            type="button"
            onClick={() => setCommentFlow('other')}
            style={{
              textAlign: 'left',
              padding: '12px 16px',
              borderRadius: 12,
              cursor: 'pointer',
              border: commentFlow === 'other' ? '2px solid #2563eb' : '1px solid var(--line)',
              background: commentFlow === 'other' ? 'rgba(37, 99, 235, 0.08)' : 'var(--panel)',
              color: 'var(--fg)',
              display: 'flex',
              flexDirection: 'column',
              gap: 4,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
              <span style={{ fontSize: 15, fontWeight: 800 }}>🎬 评论他人视频（观众视角）</span>
              <Badge tone={commentFlow === 'other' ? 'info' : 'neutral'}>3 步识图自动发评</Badge>
            </div>
            <span style={{ fontSize: 12.5, color: 'var(--fg2)' }}>
              粘贴他人视频链接或搜全网视频 → 自动识别画面/标题/热评 → 围绕提示词或话术批量发评
            </span>
          </button>
        </div>

        {commentFlow === 'other' ? (
          <OtherVideoCommentFlow
            accountId={accountId}
            llmReady={Boolean(cfg.llm_ready)}
            realSendReady={Boolean(d.real_send_ready)}
            sessionDegraded={Boolean(d.session_degraded)}
            protocolCommentReady={d.protocol_comment_ready !== false}
            protocolCommentReason={d.protocol_comment_reason || ''}
            canEnableRealSend={isAdmin}
            enablingRealSend={quickSwitch.busy}
            enableRealSendError={quickSwitch.error}
            onEnableRealSend={isAdmin ? () => setConfirmRealSend(true) : undefined}
            onSwitchToOwn={() => setCommentFlow('own')}
          />
        ) : (
          <>
        {/* 4 步顺序向导导航条（仅用于自己作品评论自动回复） */}
        <StepWizardBar
          title="回复自己作品评论 · 4 步向导（博主视角）"
          steps={wizardSteps}
          activeId={step}
          onChange={setStep}
        />

        {/* ======================================================== 第 1 步：配置人设规则与 AI 试测 ======================================================== */}
        {step === 'setup' && (
          <div className="wiz-panel-stage">
            <SimpleGuideBox
              step={1}
              title="告诉 AI 用什么语气回复网友评论"
              summary="简单写下你的身份和回复风格，在下方输入一句模拟评论试试效果，满意后点保存进入下一步。"
            />
            {showDetails && (
              <StepStageBanner
                stepNumber={1}
                title="配置人设规则与 AI 试测"
                subtitle="确认托管账号与 LLM 模型就绪，设定回复人设、关键词过滤与频控上限，并实时预览回复贴合度"
                actions={
                  <Row gap={8}>
                    {save.result ? (
                      <Badge tone="ok">
                        {t('cai.saved', { n: save.result.changed?.length ?? 0 })}
                      </Badge>
                    ) : null}
                    <Button kind="primary" size="sm" busy={save.busy} onClick={() => void save.run()}>
                      {t('cai.btn.save')}
                    </Button>
                  </Row>
                }
              />
            )}

            {/* 账号与模型就绪检查条 */}
            <div
              style={{
                display: 'flex',
                gap: 10,
                flexWrap: 'wrap',
                alignItems: 'center',
                padding: '10px 14px',
                borderRadius: 10,
                background: 'var(--bg2)',
                border: '1px solid var(--line)',
                fontSize: 12.5,
              }}
            >
              <Badge tone={accountId ? 'ok' : 'bad'}>
                {accountId
                  ? (showDetails ? `✅ 账号就绪 (${accountId})` : `✅ 抖音号已就绪`)
                  : '❌ 未绑定账号'}
              </Badge>
              <Badge tone={cfg.llm_ready ? 'ok' : 'bad'}>
                {cfg.llm_ready ? '🟢 AI 助手已就绪' : '🔴 AI 模型暂未就绪'}
              </Badge>
              <Badge tone={Boolean((persona || '').trim() || (prompt || '').trim()) ? 'ok' : 'warn'}>
                {Boolean((persona || '').trim() || (prompt || '').trim())
                  ? '✅ 回复风格已设置'
                  : '⚠️ 请填写回复风格说明'}
              </Badge>
            </div>

            {/* 人设、提示词与频控参数配置 */}
            <Card
              title={showDetails ? t('cai.config.title') : '设置 AI 回复风格'}
              subtitle={showDetails ? t('cai.config.subtitle') : '说明你是做什么的、希望用什么语气和网友聊天'}
              actions={
                <Button kind="primary" size="sm" busy={save.busy} onClick={() => void save.run()}>
                  {t('cai.btn.save')}
                </Button>
              }
            >
              {save.error ? <ErrorBox error={save.error} /> : null}

              <Field label={showDetails ? t('cai.field.persona') : '回复人设与语气'} hint={showDetails ? t('cai.field.persona_hint') : '例如：热情专业、说话自然亲切，像朋友一样解答网友问题'}>
                <Textarea
                  value={persona}
                  onChange={setPersona}
                  rows={3}
                  placeholder={t('cai.field.persona_ph')}
                  disabled={save.busy}
                />
              </Field>

              <Field label={showDetails ? t('cai.field.prompt') : '回复要求与引流提醒（可选）'} hint={showDetails ? t('cai.field.prompt_hint') : '例如：遇到询问价格或合作的评论，礼貌引导对方私信详聊'}>
                <Textarea
                  value={prompt}
                  onChange={setPrompt}
                  rows={3}
                  placeholder={t('cai.field.prompt_ph')}
                  disabled={save.busy}
                />
              </Field>

              {showDetails && (
                <>
                  <Field
                    label={t('cai.field.skip_keywords')}
                    hint={t('cai.field.skip_keywords_hint')}
                  >
                    <Textarea
                      value={skipText}
                      onChange={setSkipText}
                      rows={2}
                      placeholder={t('cai.field.skip_keywords_ph')}
                      disabled={save.busy}
                    />
                  </Field>

                  <div className="form-grid">
                    <Toggle
                      checked={replyToReplies}
                      onChange={setReplyToReplies}
                      disabled={save.busy}
                      label={t('cai.toggle.reply_to_replies')}
                      hint={t('cai.toggle.reply_to_replies_hint')}
                    />
                    <Toggle
                      checked={replyToSelf}
                      onChange={setReplyToSelf}
                      disabled={save.busy}
                      label={t('cai.toggle.reply_to_self')}
                      hint={t('cai.toggle.reply_to_self_hint')}
                    />
                    <Toggle
                      checked={publicRefusal}
                      onChange={setPublicRefusal}
                      disabled={save.busy}
                      label={t('cai.toggle.public_refusal')}
                      hint={t('cai.toggle.public_refusal_hint')}
                    />
                  </div>

                  <div className="form-grid">
                    <Field label={t('cai.field.scan_interval_s')}>
                      <Input
                        type="number"
                        value={scanInterval}
                        onChange={setScanInterval}
                        disabled={save.busy}
                      />
                    </Field>
                    <Field label={t('cai.field.max_works')}>
                      <Input
                        type="number"
                        value={maxWorks}
                        onChange={setMaxWorks}
                        disabled={save.busy}
                      />
                    </Field>
                    <Field label={t('cai.field.comments_per_work')}>
                      <Input
                        type="number"
                        value={commentsPerWork}
                        onChange={setCommentsPerWork}
                        disabled={save.busy}
                      />
                    </Field>
                    <Field label={t('cai.field.max_replies_per_run')}>
                      <Input
                        type="number"
                        value={maxRepliesPerRun}
                        onChange={setMaxRepliesPerRun}
                        disabled={save.busy}
                      />
                    </Field>
                    <Field label={t('cai.field.max_replies_per_hour')}>
                      <Input
                        type="number"
                        value={maxRepliesPerHour}
                        onChange={setMaxRepliesPerHour}
                        disabled={save.busy}
                      />
                    </Field>
                    <Field label={t('cai.field.max_chars')}>
                      <Input
                        type="number"
                        value={maxChars}
                        onChange={setMaxChars}
                        disabled={save.busy}
                      />
                    </Field>
                    <Field label={t('cai.field.context_turns')}>
                      <Input
                        type="number"
                        value={contextTurns}
                        onChange={setContextTurns}
                        disabled={save.busy}
                      />
                    </Field>
                    <Field label={t('cai.field.min_comment_chars')}>
                      <Input
                        type="number"
                        value={minCommentChars}
                        onChange={setMinCommentChars}
                        disabled={save.busy}
                      />
                    </Field>
                  </div>
                </>
              )}
            </Card>

            {/* 自己作品评论回复试测（纯博主视角；评论他人视频请走独立「评论他人视频」流程） */}
            <Card
              title="🧪 自己作品评论回复试测（博主视角）"
              subtitle="验证 AI 以真人博主口吻紧扣网友原评论自然回复 · 仅预览绝不外发"
              actions={
                <Button size="sm" kind="ghost" onClick={() => setCommentFlow('other')}>
                  🎬 想去评论别人的视频？切到独立流程 →
                </Button>
              }
            >
              <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 10, alignItems: 'end' }}>
                  <Field label="① 我的作品链接 / ID 或标题文案（可选，贴链接自动识别）">
                    <div style={{ display: 'flex', gap: 6 }}>
                      <input
                        type="text"
                        className="plugin-search-input"
                        style={{ flex: 1, minWidth: 0 }}
                        value={previewDesc}
                        onChange={(e) => {
                          setPreviewDesc(e.target.value)
                          setRecognizedVideo(null)
                          recognizeVideoAction.clear()
                        }}
                        placeholder="粘贴自己作品链接/ID，或直接输入作品文案（如：周末自驾露营装备分享）"
                      />
                      <Button
                        size="sm"
                        kind="default"
                        busy={recognizeVideoAction.busy}
                        disabled={!previewDesc.trim() || previewAi.busy}
                        onClick={() => void recognizeVideoAction.run(false)}
                      >
                        {recognizeVideoAction.busy ? '识别中...' : '🔍 自动识别'}
                      </Button>
                    </div>
                  </Field>
                  <Field label="② 网友在我作品下留的评论原文（必填）">
                    <input
                      type="text"
                      className="plugin-search-input"
                      style={{ width: '100%' }}
                      value={previewComment}
                      onChange={(e) => setPreviewComment(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && previewComment.trim()) void previewAi.run()
                      }}
                      placeholder="例如：请问你视频里那个折叠椅承重多少、收纳后多重呀？"
                    />
                  </Field>
                </div>

                {recognizeVideoAction.error && <ErrorBox error={recognizeVideoAction.error} />}

                {recognizedVideo?.ok && (
                  <div
                    style={{
                      display: 'flex',
                      gap: 12,
                      padding: '10px 12px',
                      borderRadius: 8,
                      background: 'rgba(16, 185, 129, 0.08)',
                      border: '1px solid rgba(16, 185, 129, 0.28)',
                      fontSize: 12.5,
                      lineHeight: 1.55,
                      alignItems: 'flex-start',
                    }}
                  >
                    {recognizedVideo.cover && (
                      <img
                        src={recognizedVideo.cover}
                        alt="cover"
                        referrerPolicy="no-referrer"
                        style={{
                          width: 56,
                          height: 74,
                          objectFit: 'cover',
                          borderRadius: 6,
                          flexShrink: 0,
                          background: 'var(--bg2)',
                        }}
                      />
                    )}
                    <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 4 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        <strong>📹 已识别我的作品内容</strong>
                        {(recognizedVideo.signals ?? []).map((sig) => (
                          <Badge key={sig} tone="ok">{sig}</Badge>
                        ))}
                      </div>
                      {recognizedVideo.visual_summary && (
                        <div>
                          <strong>👁️ 画面识别：</strong>
                          <span>{recognizedVideo.visual_summary}</span>
                        </div>
                      )}
                      {recognizedVideo.title && (
                        <div className="hint">
                          <strong>📝 作品标题：</strong>
                          {recognizedVideo.title}
                        </div>
                      )}
                    </div>
                  </div>
                )}

                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <span className="hint" style={{ fontSize: 12 }}>
                    提示：模拟网友在你自己作品下留言，验证 AI 是否像真人博主一样紧扣原评论直接回复。
                  </span>
                  <Button
                    size="sm"
                    kind="primary"
                    busy={previewAi.busy}
                    disabled={!previewComment.trim()}
                    onClick={() => void previewAi.run()}
                  >
                    生成自己作品回复预览
                  </Button>
                </div>

                {previewAi.error && <ErrorBox error={previewAi.error} />}
                {previewAi.result && (
                  <div
                    style={{
                      padding: '10px 14px',
                      borderRadius: 8,
                      background: 'rgba(37, 99, 235, 0.08)',
                      border: '1px solid rgba(37, 99, 235, 0.22)',
                      fontSize: 13.5,
                      lineHeight: 1.6,
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 10 }}>
                      <div>
                        <strong>↩️ 博主视角回复（回自己作品网友）：</strong>
                        {previewAi.result.reply || '（命中安全边界，按策略跳过回复）'}
                      </div>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={previewAi.busy}
                        onClick={() => void previewAi.run()}
                      >
                        🔄 换一条说法
                      </Button>
                    </div>
                    <div className="hint" style={{ fontSize: 11.5, marginTop: 4 }}>
                      模型：{previewAi.result.model || '—'} · 紧扣原评论：「{previewAi.result.grounded_in}」
                    </div>
                  </div>
                )}
              </div>
            </Card>

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint="请先确认账号及 LLM 模型就绪，并填写回复人设或系统提示词"
              readyHint="人设与规则配置已就绪，可前往第 2 步勾选监控作品"
            />
          </div>
        )}

        {/* ======================================================== 第 2 步：发现并勾选监控作品 ======================================================== */}
        {step === 'targets' && (
          <div className="wiz-panel-stage">
            <SimpleGuideBox
              step={2}
              title="勾选需要开启 AI 自动回复的作品"
              summary="点「发现我的作品」拉出自己的视频列表，把想自动回复的作品点「开启」即可；也可以粘贴任意抖音作品链接。"
            />
            {showDetails && (
              <StepStageBanner
                stepNumber={2}
                title="发现并勾选监控作品"
                subtitle="一键拉取名下最新作品并逐条开关 AI 自动回复，或手动输入目标作品链接 / aweme_id"
                actions={
                  <Row gap={8}>
                    <Button size="sm" kind="default" busy={discoverOwn.busy} onClick={() => void discoverOwn.run()}>
                      {discoverOwn.busy ? '拉取作品中...' : '🔍 发现我的作品'}
                    </Button>
                    <Button size="sm" kind="primary" busy={save.busy} onClick={() => void save.run()}>
                      {t('cai.btn.save')}
                    </Button>
                  </Row>
                }
              />
            )}

            {discoverOwn.result && (
              <div style={{ fontSize: 12.5, color: '#059669', fontWeight: 600, padding: '8px 12px', borderRadius: 8, background: 'rgba(16, 185, 129, 0.08)', border: '1px solid rgba(16, 185, 129, 0.25)' }}>
                ✅ 已拉取并同步自己名下 {discoverOwn.result.discovered ?? 0} 个最新作品到自动回复清单
              </div>
            )}
            {discoverOwn.error && <ErrorBox error={discoverOwn.error} />}
            {save.error && <ErrorBox error={save.error} />}

            {/* 我的作品监控清单 */}
            <Card
              title={`🎯 我的作品自动回复清单 (${d.targets?.length ?? 0} 个 · 已启用 ${enabledTargetCount} 个)`}
              subtitle="支持单独开启或暂停某条作品的 AI 自动回复"
              actions={
                <Row gap={8}>
                  {!showDetails && (
                    <Button size="sm" kind="primary" busy={discoverOwn.busy} onClick={() => void discoverOwn.run()}>
                      {discoverOwn.busy ? '拉取中...' : '🔍 发现我的作品'}
                    </Button>
                  )}
                  <Toggle
                    checked={autoDiscover}
                    onChange={setAutoDiscover}
                    disabled={save.busy}
                    label={t('cai.toggle.auto_discover')}
                  />
                </Row>
              }
            >
              {toggleWorkTarget.error && <ErrorBox error={toggleWorkTarget.error} />}
              <TargetTable
                rows={d.targets ?? []}
                busy={toggleWorkTarget.busy}
                simple={!showDetails}
                onToggle={(row, nextEnabled) => void toggleWorkTarget.run(row, nextEnabled)}
              />
            </Card>

            {/* 手动指定目标作品与快速直达 */}
            <Card
              title={showDetails ? '📌 手动指定目标作品与快捷抓取' : '📌 粘贴单个视频链接直接抓取'}
              subtitle={showDetails ? '粘贴任意作品分享链接或 19 位 aweme_id 立即定向扫描，或在下方保存长期监控作品列表' : '粘贴你想自动回复评论的抖音作品链接，点击抓取即可查看评论'}
              actions={
                showDetails ? (
                  <Button size="sm" kind="primary" busy={save.busy} onClick={() => void save.run()}>
                    保存监控列表
                  </Button>
                ) : undefined
              }
            >
              <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                <div style={{ display: 'flex', gap: 10, alignItems: 'center', width: '100%' }}>
                  <input
                    type="text"
                    className="plugin-search-input"
                    value={targetInput}
                    onChange={(e) => setTargetInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') void handleStartTargetScan()
                    }}
                    placeholder={showDetails ? '输入目标作品链接 (如 https://v.douyin.com/AEH6WRNl4F8/) 或 19 位 aweme_id 进行精准评论抓取与 AI 互动...' : '粘贴抖音视频分享链接...'}
                    disabled={scan.busy}
                  />
                  <button
                    type="button"
                    className="plugin-action-btn"
                    disabled={scan.busy || !targetInput.trim()}
                    onClick={handleStartTargetScan}
                  >
                    {scan.busy ? '⏳ 正在抓取分析...' : '⚡ 抓取并前往审校'}
                  </button>
                </div>

                {/* 快捷指定测试作品芯片 */}
                {showDetails && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
                    <span style={{ fontWeight: 700, color: 'var(--fg2)' }}>📌 快速指定作品:</span>
                    <div
                      onClick={() => setTargetInput('https://v.douyin.com/AEH6WRNl4F8/')}
                      style={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: 6,
                        padding: '4px 10px',
                        borderRadius: 6,
                        background: 'var(--bg3)',
                        border: '1px solid var(--line)',
                        cursor: 'pointer',
                        color: 'var(--accent)',
                        fontWeight: 600,
                      }}
                      title="点击快速填入测试视频链接"
                    >
                      🎬 一口气看完网游假土豪 (AEH6WRNl4F8)
                    </div>
                    {d.targets && d.targets.slice(0, 3).map((tg) => (
                      <div
                        key={tg.aweme_id}
                        onClick={() => setTargetInput(tg.aweme_id || '')}
                        style={{
                          display: 'inline-flex',
                          alignItems: 'center',
                          padding: '4px 10px',
                          borderRadius: 6,
                          background: 'var(--bg3)',
                          border: '1px solid var(--line)',
                          cursor: 'pointer',
                          fontSize: 12,
                        }}
                      >
                        📹 {tg.desc ? tg.desc.slice(0, 16) + '...' : tg.aweme_id}
                      </div>
                    ))}
                  </div>
                )}

                {scan.error && <ErrorBox error={scan.error} />}

                {showDetails && (
                  <Field label={t('cai.field.targets')} hint={t('cai.field.targets_hint')}>
                    <Textarea
                      value={targetsText}
                      onChange={setTargetsText}
                      rows={3}
                      placeholder={t('cai.field.targets_ph')}
                      disabled={save.busy}
                    />
                  </Field>
                )}
              </div>
            </Card>

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint="请先点击「发现我的作品」并开启至少 1 个监控作品，或在上方保存长期监控目标"
              readyHint={`已启用 ${enabledTargetCount} 个监控作品，可前往第 3 步扫描评论与人工审校`}
            />
          </div>
        )}

        {/* ======================================================== 第 3 步：扫描评论与人工审校 ======================================================== */}
        {step === 'review' && (
          <div className="wiz-panel-stage">
            <SimpleGuideBox
              step={3}
              title="扫描新评论并检查 AI 生成的回复"
              summary="点击「立即扫描新评论」，觉得 AI 写得合适就点「发送」，想调整可以点「编辑」，不需要回就点「忽略」。"
            />
            {showDetails && (
              <StepStageBanner
                stepNumber={3}
                title="扫描评论与人工审校"
                subtitle="立即触发监控作品评论扫描，逐条审批、编辑、发送或忽略 AI 生成的评论回复"
                actions={
                  <Button size="sm" kind="primary" busy={scan.busy} onClick={() => void scan.run()}>
                    {scan.busy ? '正在全量扫描...' : '⚡ 立即全量扫描作品'}
                  </Button>
                }
              />
            )}

            {/* 手动扫描触发栏 */}
            <Card
              title={showDetails ? '⚡ 手动触发评论扫描' : '⚡ 拉取作品最新评论'}
              subtitle={showDetails ? '可全量扫描已启用的监控作品，或输入单条作品链接/aweme_id 进行定向抓取' : '点右侧按钮扫描已开启的作品评论'}
            >
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                  {showDetails && (
                    <>
                      <input
                        type="text"
                        className="plugin-search-input"
                        style={{ flex: '1 1 280px' }}
                        value={targetInput}
                        onChange={(e) => setTargetInput(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') void handleStartTargetScan()
                        }}
                        placeholder="可选：输入单个作品链接或 19 位 aweme_id 精准扫描..."
                        disabled={scan.busy}
                      />
                      <Button
                        size="sm"
                        kind="default"
                        busy={scan.busy}
                        disabled={!targetInput.trim()}
                        onClick={() => void handleStartTargetScan()}
                      >
                        精准扫描单作品
                      </Button>
                    </>
                  )}
                  <Button
                    size="sm"
                    kind="primary"
                    busy={scan.busy}
                    onClick={() => void scan.run()}
                  >
                    {scan.busy ? '扫描中...' : (showDetails ? '⚡ 立即全量扫描作品' : '⚡ 立即扫描新评论')}
                  </Button>
                </div>

                {scan.result && (
                  <div style={{
                    padding: '10px 14px',
                    borderRadius: 8,
                    background: 'rgba(16, 185, 129, 0.1)',
                    border: '1px solid rgba(16, 185, 129, 0.25)',
                    color: '#059669',
                    fontSize: 13,
                  }}>
                    ✅ {scanSummary(scan.result)}
                  </div>
                )}
                {scan.error && <ErrorBox error={scan.error} />}
              </div>
            </Card>

            {/* 待审队列 */}
            {d.pending && d.pending.length > 0 && (
              <Card
                title={`⏳ 待审互动队列 (${d.pending.length})`}
                subtitle="点击发送即可把回复发表到抖音评论区"
              >
                {resolve.error ? <ErrorBox error={resolve.error} /> : null}
                <JobTable
                  rows={d.pending}
                  emptyLabel={t('cai.empty.pending')}
                  busy={resolve.busy}
                  simple={!showDetails}
                  onSend={(row) => void resolve.run(row, 'send', row.out_text || '')}
                  onEdit={openEdit}
                  onDismiss={(row) => void resolve.run(row, 'dismiss', '')}
                />
              </Card>
            )}

            {/* 草稿箱 */}
            {d.drafts && d.drafts.length > 0 && (
              <Card
                title={`📝 待发草稿箱 (${d.drafts.length})`}
                subtitle="AI 生成的回复草稿，确认后可直接发送"
              >
                {resolve.error ? <ErrorBox error={resolve.error} /> : null}
                <JobTable
                  rows={d.drafts}
                  emptyLabel={t('cai.empty.drafts')}
                  busy={resolve.busy}
                  simple={!showDetails}
                  onSend={(row) => void resolve.run(row, 'send', row.out_text || '')}
                  onEdit={openEdit}
                  onDismiss={(row) => void resolve.run(row, 'dismiss', '')}
                />
              </Card>
            )}

            {/* 最近记录 */}
            <Card
              title={`🕒 最近评论互动与处理记录 (${d.recent?.length ?? 0})`}
              subtitle={showDetails ? '展示最近捕获的评论、AI 回复内容、发送状态与模型消耗' : '展示最近已处理的评论与 AI 回复记录'}
            >
              <RecentTable rows={d.recent ?? []} simple={!showDetails} />
            </Card>

            {pendingCount === 0 && draftsCount === 0 && recentCount === 0 && (
              <div className="plugin-empty-box">
                <span style={{ fontSize: 40 }}>🔍</span>
                <strong style={{ fontSize: 16, color: 'var(--fg)' }}>暂无评论互动处理记录</strong>
                <span style={{ fontSize: 13, color: 'var(--fg2)', maxWidth: 500 }}>
                  点击上方【⚡ 立即全量扫描作品】或输入单条作品链接，立即拉取最新评论并生成 AI 回复草稿。
                </span>
              </div>
            )}

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint="点击上方「立即全量扫描作品」拉取评论并生成 AI 拟人回复"
              readyHint="评论扫描与审校已就绪，可前往第 4 步管理真发总闸与安全合规"
            />
          </div>
        )}

        {/* ======================================================== 第 4 步：真发总闸与安全合规审计 ======================================================== */}
        {step === 'publish' && (
          <div className="wiz-panel-stage">
            <SimpleGuideBox
              step={4}
              title="开启自动回复开关"
              summary="打开下方开关并点击保存，系统就会自动帮你的作品回复新评论；随时可以关闭或切回人工审核。"
            />
            {showDetails && (
              <StepStageBanner
                stepNumber={4}
                title="真发总闸与安全合规审计"
                subtitle="实时管控评论真实发布开关、自动回复总闸与人工审核模式，审计风控边界及拦截记录"
                actions={
                  <PageSettings
                    prefixes={['comment_ai.']}
                    buttonLabel="⚙️ 评论 AI 参数"
                    title="评论区 AI 自动回复参数"
                  />
                }
              />
            )}

            {/* 真发总闸与实时运行开关 */}
            {d.protocol_comment_ready === false && !d.session_degraded && (
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: 10,
                  padding: '10px 14px',
                  borderRadius: 10,
                  background: 'rgba(245, 158, 11, 0.1)',
                  border: '1px solid rgba(245, 158, 11, 0.4)',
                  fontSize: 13,
                }}
              >
                <div style={{ flex: 1, minWidth: 240 }}>
                  <strong>🛡️ 防掉线保护提示：当前账号缺少纯协议发评 EC 私钥</strong>
                  <div style={{ marginTop: 3, color: 'var(--fg2)', fontSize: 12.5 }}>
                    {d.protocol_comment_reason || 'Cookie 导入不包含浏览器本地 TicketGuard EC 私钥，请改用「扫码登录」自动提取完整协议签名密钥，防止发评触发踢线。'}
                  </div>
                </div>
                <Link className="btn btn-primary btn-sm" to="/user/accounts">
                  🔑 去「托管抖音账号」扫码登录
                </Link>
              </div>
            )}
            <Card
              title={showDetails ? '🚀 真实发评总闸与自动回复开关' : '🚀 开启评论区 AI 自动回复'}
              subtitle={showDetails ? '直连后端真实发送闸门，任何时候均可一键切回安全演练（仅草稿）模式' : '开启后系统会按你的回复风格自动回复作品评论，随时可以暂停'}
            >
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    flexWrap: 'wrap',
                    gap: 12,
                    padding: '12px 14px',
                    borderRadius: 10,
                    background: d.can_publish ? 'rgba(16, 185, 129, 0.08)' : 'rgba(245, 158, 11, 0.08)',
                    border: `1px solid ${d.can_publish ? 'rgba(16, 185, 129, 0.28)' : 'rgba(245, 158, 11, 0.3)'}`,
                  }}
                >
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)' }}>
                      {d.can_publish
                        ? '✅ 评论区 AI 自动回复已开启，将自动回复新评论'
                        : (showDetails
                            ? `🛡️ 当前拦截/演练状态：${d.gate_reason || '未开启真实发评'}`
                            : '🧪 当前为演练模式（仅生成回复草稿，不会自动发出）')}
                    </div>
                    {showDetails && (
                      <div style={{ fontSize: 12, color: 'var(--fg2)' }}>
                        写总闸: {cfg.allow_write ? '开' : '关'} · 评论AI: {cfg.enabled ? '开' : '关'} · 真实发评: {!cfg.dry_run ? '开' : '关（仅草稿）'} · 人工审批: {cfg.require_approval ? '开' : '关'} · 自动发现自己作品: {cfg.auto_discover !== false ? '开' : '关'} · 回复自己评论(自测): {cfg.reply_to_self !== false ? '开' : '关'}
                      </div>
                    )}
                  </div>
                  {isAdmin && showDetails ? (
                    <div style={{ display: 'flex', gap: 14, alignItems: 'center', flexWrap: 'wrap' }}>
                      <Toggle
                        checked={!!cfg.enabled}
                        disabled={quickSwitch.busy}
                        label="开启自己作品 AI 自动回复"
                        onChange={(next) =>
                          void quickSwitch.run(
                            next
                              ? { 'comment_ai.enabled': true, 'comment_ai.auto_discover': true }
                              : { 'comment_ai.enabled': false },
                            false,
                            next
                              ? '已开启自己作品 AI 自动回复（自动发现并监控自己最新作品）'
                              : '已关闭自己作品 AI 自动回复',
                          )
                        }
                      />
                      <Toggle
                        checked={Boolean(cfg.allow_write && !cfg.dry_run)}
                        disabled={quickSwitch.busy}
                        label="评论真实发送"
                        onChange={(next) => {
                          if (next) {
                            setConfirmRealSend(true)
                          } else {
                            void quickSwitch.run(
                              { 'comment_ai.dry_run': true },
                              false,
                              '已关闭评论真实发送（已立即切回仅草稿/演练模式，后端硬拦截一切真发评）',
                            )
                          }
                        }}
                      />
                      <Toggle
                        checked={!!cfg.require_approval}
                        disabled={quickSwitch.busy}
                        label="人工审批拦截"
                        onChange={(next) =>
                          void quickSwitch.run(
                            { 'comment_ai.require_approval': next },
                            false,
                            next
                              ? '已开启人工审批（AI 生成回复后先进入待审队列确认再发）'
                              : '已关闭人工审批（满足真发条件时自动直发）',
                          )
                        }
                      />
                      <Toggle
                        checked={cfg.reply_to_self !== false}
                        disabled={quickSwitch.busy}
                        label="含自己发的评论"
                        onChange={(next) =>
                          void quickSwitch.run(
                            { 'comment_ai.reply_to_self': next },
                            false,
                            next
                              ? '已开启回复自己发的评论（内置防自循环保护）'
                              : '已关闭回复自己发的评论',
                          )
                        }
                      />
                    </div>
                  ) : (
                    <Badge tone={d.can_publish ? 'ok' : 'warn'}>
                      {d.can_publish ? '🟢 已开启真实发评' : '🧪 仅生成草稿'}
                    </Badge>
                  )}
                </div>

                {switchMsg && (
                  <div style={{ fontSize: 12, color: '#059669', fontWeight: 600 }}>✅ {switchMsg}</div>
                )}
                {quickSwitch.error && <ErrorBox error={quickSwitch.error} />}

                {/* 账号级持久化发评策略配置 */}
                <div style={{ borderTop: '1px solid var(--line)', paddingTop: 12 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
                    <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)' }}>
                      {showDetails ? '账号级自动回复与审批配置' : '我的自动回复开关'}
                    </span>
                    <Row gap={8}>
                      {save.result ? (
                        <Badge tone="ok">
                          {t('cai.saved', { n: save.result.changed?.length ?? 0 })}
                        </Badge>
                      ) : null}
                      <Button size="sm" kind="primary" busy={save.busy} onClick={() => void save.run()}>
                        {t('cai.btn.save')}
                      </Button>
                    </Row>
                  </div>
                  {save.error ? <ErrorBox error={save.error} /> : null}
                  <div className="form-grid">
                    <Toggle
                      checked={enabled}
                      onChange={setEnabled}
                      disabled={save.busy}
                      label={t('cai.toggle.enabled')}
                      hint={t('cai.toggle.enabled_hint')}
                    />
                    <Toggle
                      checked={autoSend}
                      onChange={setAutoSend}
                      disabled={save.busy}
                      label={t('cai.toggle.auto_send')}
                      hint={t('cai.toggle.auto_send_hint')}
                    />
                    <Toggle
                      checked={requireApproval}
                      onChange={setRequireApproval}
                      disabled={save.busy}
                      label={t('cai.toggle.require_approval')}
                      hint={t('cai.toggle.require_approval_hint')}
                    />
                  </div>
                </div>
              </div>
            </Card>

            {/* 安全边界规则（管理员完整详情） */}
            {showDetails && (
              <Card
                title={t('cai.safety.title')}
                actions={
                  <Button size="sm" kind="ghost" onClick={() => setShowSafety((v) => !v)}>
                    {showSafety ? t('cai.safety.hide') : t('cai.safety.show')}
                  </Button>
                }
              >
                {!showSafety ? (
                  <div className="hint">{t('cai.safety.hidden')}</div>
                ) : !safety ? (
                  <Empty label={t('cai.safety.hidden')} />
                ) : (
                  <>
                    <div className="kvlist">
                      <div className="kvitem">
                        <span>{t('cai.safety.persona')}</span>
                        <span>{safety.persona_name || '—'}</span>
                      </div>
                      <div className="kvitem">
                        <span>{t('cai.safety.refusal')}</span>
                        <span>{safety.refusal || '—'}</span>
                      </div>
                      <div className="kvitem">
                        <span>{t('cai.safety.values')}</span>
                        <span className="hint">{safety.values || '—'}</span>
                      </div>
                    </div>
                    {safety.categories && safety.categories.length > 0 ? (
                      <div style={{ marginTop: 12 }}>
                        <div className="hint" style={{ marginBottom: 6 }}>
                          {t('cai.safety.categories')}
                        </div>
                        <Row gap={6}>
                          {safety.categories.map((c) => (
                            <Badge key={c.key ?? ''} tone="neutral">
                              {c.name || c.key}
                            </Badge>
                          ))}
                        </Row>
                      </div>
                    ) : null}
                  </>
                )}
              </Card>
            )}

            {/* 合规拦截与异常日志（管理员完整详情） */}
            {showDetails && (
              <Card
                title={`🛡️ 合规拦截与异常日志 (${blockedLogs.length})`}
                subtitle="自动汇总命中敏感词跳过（skipped）或频率/网络失败（failed）的评论记录，便于审计排查"
              >
                {blockedLogs.length > 0 ? (
                  <RecentTable rows={blockedLogs} />
                ) : (
                  <Empty label="暂无敏感词拦截或失败记录" hint="所有已扫描评论均未触发异常或风控拦截" />
                )}
              </Card>
            )}

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint="当前处于安全演练（仅草稿）状态，确认审校效果后可按需开启评论真实发送"
              readyHint="评论 AI 自动回复全链路已就绪并运行"
              finishAction={
                <Button size="sm" kind="primary" busy={scan.busy} onClick={() => void scan.run()}>
                  {scan.busy ? '扫描中...' : '⚡ 立即执行一轮扫描'}
                </Button>
              }
            />
          </div>
        )}
          </>
        )}

        {/* 真实发送二次确认弹窗（始终挂载） */}
        <Confirm
          open={confirmRealSend}
          danger
          title="确认开启「评论真实发送」？"
          confirmLabel="确认开启真实发评"
          busy={quickSwitch.busy}
          onCancel={() => {
            if (!quickSwitch.busy) setConfirmRealSend(false)
          }}
          onConfirm={async () => {
            await quickSwitch.run(
              {
                'security.allow_write': true,
                'comment_ai.enabled': true,
                'comment_ai.dry_run': false,
                'comment_ai.require_approval': false,
              },
              true,
              '已开启评论真实发送（allow_write=true + dry_run=false + 自动回复已生效）',
            )
            setConfirmRealSend(false)
          }}
          body={
            <p>
              开启后将同时放行后端写总闸（<code>security.allow_write=true</code>）与评论真实发布开关（
              <code>comment_ai.dry_run=false</code>），AI 自动回复与线索雷达评论将向抖音真实提交公开回复。随时可点击开关立即切回草稿拦截模式。
            </p>
          }
        />

        {/* 编辑弹窗（始终挂载） */}
        <Modal
          open={!!editRow}
          onClose={() => setEditRow(null)}
          title={t('cai.modal.edit_title')}
          footer={
            <Row gap={8}>
              <Button kind="ghost" onClick={() => setEditRow(null)}>
                {t('common.cancel')}
              </Button>
              <Button kind="primary" busy={resolve.busy} onClick={() => void submitEdit()}>
                {t('cai.modal.btn_send')}
              </Button>
            </Row>
          }
        >
          <Stack>
            {editRow ? (
              <div className="kvlist">
                <div className="kvitem">
                  <span>{t('cai.col.aweme')}</span>
                  <span>{editRow.aweme_desc || editRow.aweme_id || '—'}</span>
                </div>
                <div className="kvitem">
                  <span>{t('cai.col.peer')}</span>
                  <span>{editRow.peer_name || editRow.peer_uid || '—'}</span>
                </div>
                <div className="kvitem">
                  <span>{t('cai.col.in_text')}</span>
                  <span>{editRow.in_text || '—'}</span>
                </div>
              </div>
            ) : null}

            {resolve.error ? <ErrorBox error={resolve.error} /> : null}

            <Field label={t('cai.modal.field_out')}>
              <Textarea
                value={editText}
                onChange={setEditText}
                rows={4}
                placeholder={t('cai.modal.out_ph')}
                disabled={resolve.busy}
              />
            </Field>
          </Stack>
        </Modal>
      </div>
    )
  }

  const innerAsync = (
    <Async
      loading={q.loading}
      error={q.error}
      data={q.data}
      onRetry={q.reload}
      emptyLabel={t('cai.load_error')}
    >
      {(d) => renderWorkbenchContent(d)}
    </Async>
  )

  if (props?.embedded) {
    return innerAsync
  }

  return (
    <Page fullWidth title={t('cai.title')} desc={t('cai.desc')}>
      {innerAsync}
    </Page>
  )
}
