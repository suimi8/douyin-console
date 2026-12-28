// 评论 AI：4 步顺序分步向导（配置人设与试测 → 发现监控作品 → 扫描与审校 → 真发总闸与合规审计）
//
// 后端: GET/PATCH /api/comment_ai/config, POST /api/comment_ai/scan,
//       POST /api/comment_ai/pending/{id}/resolve
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, assertOk, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { usePermissions } from '../hooks/usePermissions'
import { useViewMode } from '../hooks/useViewMode'
import { HelpTipPopover } from '../components/HelpTip'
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

const COMMENT_STATUS_LABEL: Record<string, string> = {
  sent: 'pageUi.comment.status.sent',
  draft: 'pageUi.comment.status.draft',
  pending: 'pageUi.comment.status.pending',
  failed: 'pageUi.comment.status.failed',
  skipped: 'pageUi.comment.status.skipped',
}

function statusLabel(s?: string): string {
  if (!s) return '—'
  const key = COMMENT_STATUS_LABEL[s]
  return key ? t(key) : s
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
      render: (r) => <Badge tone={statusTone(r.status)}>{statusLabel(r.status)}</Badge>,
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
      render: (r) => <Badge tone={statusTone(r.status)}>{statusLabel(r.status)}</Badge>,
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
            {r.enabled ? t('opsEx.cai.statusOn') : t('opsEx.cai.statusPaused')}
          </Badge>
          {props.onToggle && r.aweme_id ? (
            <Button
              size="sm"
              kind="ghost"
              disabled={props.busy}
              onClick={() => props.onToggle?.(r, !r.enabled)}
            >
              {r.enabled ? t('opsEx.cai.btnPause') : t('opsEx.cai.btnEnable')}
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
  const { user } = useAuth()
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()

  const q = useQuery(
    () => api.get<CaiStatus>('/api/comment_ai/status'),
    [accountId],
    { enabled: !!accountId },
  )

  const draftKey = 'comment_ai.form'
  const initDraft = useMemo(
    () =>
      readSessionDraft<{
        commentFlow?: 'own' | 'other'
        targetInput?: string
        previewComment?: string
        previewDesc?: string
        editText?: string
      }>(user?.id, draftKey, {}),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )
  const [commentFlow, setCommentFlow] = useState<'own' | 'other'>(initDraft.commentFlow === 'other' ? 'other' : 'own')
  const [step, setStep] = useState<CommentStep>('setup')
  const initStepAppliedRef = useRef(false)
  const [targetInput, setTargetInput] = useState(initDraft.targetInput ?? '')
  const [confirmRealSend, setConfirmRealSend] = useState(false)
  const [previewComment, setPreviewComment] = useState(initDraft.previewComment ?? '')
  const [previewDesc, setPreviewDesc] = useState(initDraft.previewDesc ?? '')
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
  const [editText, setEditText] = useState(initDraft.editText ?? '')
  const draftOwnerRef = useRef<string | undefined>(user?.id)
  const skipDraftWriteRef = useRef(false)
  useEffect(() => {
    if (draftOwnerRef.current === user?.id) return
    draftOwnerRef.current = user?.id
    skipDraftWriteRef.current = true
    const next = readSessionDraft<{
      commentFlow?: 'own' | 'other'
      targetInput?: string
      previewComment?: string
      previewDesc?: string
      editText?: string
    }>(user?.id, draftKey, {})
    setCommentFlow(next.commentFlow === 'other' ? 'other' : 'own')
    setTargetInput(next.targetInput ?? '')
    setPreviewComment(next.previewComment ?? '')
    setPreviewDesc(next.previewDesc ?? '')
    setEditText(next.editText ?? '')
  }, [user?.id])
  useEffect(() => {
    if (skipDraftWriteRef.current) {
      skipDraftWriteRef.current = false
      return
    }
    writeSessionDraft(user?.id, draftKey, {
      commentFlow,
      targetInput,
      previewComment,
      previewDesc,
      editText,
    })
  }, [user?.id, commentFlow, targetInput, previewComment, previewDesc, editText])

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
        throw new Error(bad.map((b) => `${b.path}: ${b.error || t('opsEx.cai.updateFail')}`).join('; '))
      }
      setSwitchMsg(label)
      toast.success(label)
      q.reload()
      return r
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err || t('opsEx.cai.toggleFail'))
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
    assertOk(r, t('opsEx.cai.toggleWorkFail'))
    q.reload()
    return r
  })

  const recognizeVideoAction = useAction(async (force = false) => {
    const target = previewDesc.trim()
    if (!target) throw new Error(t('opsEx.cai.needVideoUrl'))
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
    if (r.ok === false) throw new Error(r.error || t('opsEx.cai.recognizeFail'))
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
        author: t('opsEx.cai.defaultAuthor'),
        persona_override: persona.trim() ? persona.trim() : undefined,
        prompt_override: prompt.trim() ? prompt.trim() : undefined,
      },
      undefined,
      45000,
    )
    if (r.ok === false) throw new Error(r.error || t('opsEx.cai.previewFail'))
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
        title: t('opsEx.cai.s1Title'),
        desc: t('opsEx.cai.s1Desc'),
        done: step1Done,
        badge: previewAi.result?.ok ? t('opsEx.cai.badgePreviewOk') : (cfg.llm_ready ? t('opsEx.cai.badgeLlmOk') : t('opsEx.cai.badgeSetup')),
      },
      {
        id: 'targets',
        title: t('opsEx.cai.s2Title'),
        desc: t('opsEx.cai.s2Desc'),
        done: step2Done,
        badge: enabledTargetCount > 0 ? t('opsEx.cai.badgeMonitorN', { n: enabledTargetCount }) : t('opsEx.cai.badgePickWork'),
        lockReason: t('opsEx.cai.s2Lock'),
      },
      {
        id: 'review',
        title: t('opsEx.cai.s3Title'),
        desc: t('opsEx.cai.s3Desc'),
        done: step3Done,
        badge:
          pendingCount > 0
            ? t('opsEx.cai.badgePending', { n: pendingCount })
            : recentCount > 0
              ? t('opsEx.cai.badgeHandled', { n: recentCount })
              : t('opsEx.cai.badgeToScan'),
        lockReason: t('opsEx.cai.s3Lock'),
      },
      {
        id: 'publish',
        title: t('opsEx.cai.s4Title'),
        desc: t('opsEx.cai.s4Desc'),
        unlocked: step1Done && enabledTargetCount > 0,
        done: step4Done,
        badge: d.can_publish ? t('opsEx.cai.badgeLiveOn') : t('opsEx.cai.badgeDryRun'),
        lockReason: t('opsEx.cai.s4Lock'),
      },
    ]

    const blockedLogs = (d.recent ?? []).filter(
      (r) => r.status === 'skipped' || r.status === 'failed',
    )

    return (
      <div className="wiz-shell" style={{ width: '100%' }}>
        {showDetails ? (
          <>
            {/* 极简单行状态条（状态徽章 + 刷新按钮，避免与外层套件头重复堆叠） */}
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: 8,
                padding: '8px 14px',
                borderRadius: 10,
                background: 'var(--bg2)',
                border: '1px solid var(--line)',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <Badge tone={cfg.llm_ready ? 'ok' : 'bad'}>
                  {cfg.llm_ready ? t('opsEx.cai.llmReady') : t('opsEx.cai.llmUnready')}
                </Badge>
                <Badge tone={d.can_publish ? 'info' : 'warn'}>
                  {d.can_publish ? t('opsEx.cai.pubOn') : t('opsEx.cai.pubDry')}
                </Badge>
                <Badge tone="neutral">
                  {t('opsEx.cai.accPrefix', { name: String(activeAccount?.nickname || activeAccount?.label || t('opsEx.cai.boundAcc')) })}
                </Badge>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <HelpTipPopover
                  size="sm"
                  title={t('opsEx.cai.helpTitle')}
                  items={[t('opsEx.cai.help1'), t('opsEx.cai.help2'), t('opsEx.cai.help3')]}
                />
                <Button size="sm" kind="ghost" busy={q.loading} onClick={q.reload}>
                  🔄 {t('cai.btn.refresh')}
                </Button>
              </div>
            </div>

            {/* 紧凑 5 列核心运行指标条（equal-5 消除 4+1 孤儿卡） */}
            <div className="grid equal-5" style={{ gap: 10 }}>
              <div className="plugin-stat-card" style={{ padding: '10px 12px' }}>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 2 }}>{t('opsEx.cai.kpiPending')}</div>
                <div style={{ fontSize: 20, fontWeight: 800, color: '#f59e0b' }}>
                  {stats.pending ?? 0}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                  {t('opsEx.cai.kpiPendingSub')}
                </div>
              </div>

              <div className="plugin-stat-card" style={{ padding: '10px 12px' }}>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 2 }}>{t('opsEx.cai.kpiDrafts')}</div>
                <div style={{ fontSize: 20, fontWeight: 800, color: '#3b82f6' }}>
                  {stats.draft ?? 0}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                  {t('opsEx.cai.kpiDraftsSub')}
                </div>
              </div>

              <div className="plugin-stat-card" style={{ padding: '10px 12px' }}>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 2 }}>{t('opsEx.cai.kpiSent')}</div>
                <div style={{ fontSize: 20, fontWeight: 800, color: '#10b981' }}>
                  {stats.sent ?? 0}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                  {t('opsEx.cai.kpiSentSub')}
                </div>
              </div>

              <div className="plugin-stat-card" style={{ padding: '10px 12px' }}>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 2 }}>{t('opsEx.cai.kpiFailed')}</div>
                <div style={{ fontSize: 20, fontWeight: 800, color: '#ef4444' }}>
                  {stats.failed ?? 0}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                  {t('opsEx.cai.kpiFailedSub')}
                </div>
              </div>

              <div className="plugin-stat-card" style={{ padding: '10px 12px' }}>
                <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 2 }}>{t('opsEx.cai.kpiSkipped')}</div>
                <div style={{ fontSize: 20, fontWeight: 800, color: '#8b5cf6' }}>
                  {stats.skipped ?? 0}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 2 }}>
                  {t('opsEx.cai.kpiSkippedSub')}
                </div>
              </div>
            </div>
          </>
        ) : (
          <div className="simple-kpi-strip">
            <div className="simple-kpi-item">
              <span>{t('opsEx.cai.simpleAcc')}</span>
              <strong>{String(activeAccount?.label || activeAccount?.nickname || t('opsEx.cai.boundAcc'))}</strong>
            </div>
            <div className="simple-kpi-item">
              <span>{t('opsEx.cai.simpleMon')}</span>
              <strong>{t('opsEx.cai.countUnitGe', { n: enabledTargetCount })}</strong>
            </div>
            <div className="simple-kpi-item">
              <span>{t('opsEx.cai.simplePending')}</span>
              <strong>{t('opsEx.cai.countUnitTiao', { n: stats.pending ?? 0 })}</strong>
            </div>
            <div className="simple-kpi-item">
              <span>{t('opsEx.cai.simpleSent')}</span>
              <strong>{t('opsEx.cai.countUnitTiao', { n: stats.sent ?? 0 })}</strong>
            </div>
            <div style={{ marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 8 }}>
              <HelpTipPopover
                size="sm"
                title={t('opsEx.cai.simpleGuideTitle')}
                items={[t('opsEx.cai.sg1'), t('opsEx.cai.sg2'), t('opsEx.cai.sg3'), t('opsEx.cai.sg4')]}
              />
              <Badge tone={d.can_publish ? 'ok' : 'warn'}>
                {d.can_publish ? t('opsEx.cai.simpleLiveOn') : t('opsEx.cai.simpleDry')}
              </Badge>
              <Button size="sm" kind="ghost" busy={q.loading} onClick={q.reload}>
                {t('opsEx.cai.refreshBtn')}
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
              <span style={{ fontSize: 15, fontWeight: 800 }}>{t('opsEx.cai.flowOwnTitle')}</span>
              <Badge tone={commentFlow === 'own' ? 'info' : 'neutral'}>{t('opsEx.cai.flowOwnBadge')}</Badge>
            </div>
            <span style={{ fontSize: 12.5, color: 'var(--fg2)' }}>
              {t('opsEx.cai.flowOwnDesc')}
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
              <span style={{ fontSize: 15, fontWeight: 800 }}>{t('opsEx.cai.flowOtherTitle')}</span>
              <Badge tone={commentFlow === 'other' ? 'info' : 'neutral'}>{t('opsEx.cai.flowOtherBadge')}</Badge>
            </div>
            <span style={{ fontSize: 12.5, color: 'var(--fg2)' }}>
              {t('opsEx.cai.flowOtherDesc')}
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
          title={t('opsEx.cai.wizTitle')}
          steps={wizardSteps}
          activeId={step}
          onChange={setStep}
        />

        {/* ======================================================== 第 1 步：配置人设规则与 AI 试测 ======================================================== */}
        {step === 'setup' && (
          <div className="wiz-panel-stage">
            {/* 账号与模型就绪检查条 */}
            <div
              style={{
                display: 'flex',
                gap: 10,
                flexWrap: 'wrap',
                alignItems: 'center',
                padding: '8px 14px',
                borderRadius: 10,
                background: 'var(--bg2)',
                border: '1px solid var(--line)',
                fontSize: 12.5,
              }}
            >
              <Badge tone={accountId ? 'ok' : 'bad'}>
                {accountId
                  ? t('opsEx.cai.accReady', { name: String(activeAccount?.nickname || activeAccount?.label || t('opsEx.cai.simpleAcc')) })
                  : t('opsEx.cai.accNone')}
              </Badge>
              <Badge tone={cfg.llm_ready ? 'ok' : 'bad'}>
                {cfg.llm_ready ? t('opsEx.cai.aiReady') : t('opsEx.cai.aiUnready')}
              </Badge>
              <Badge tone={Boolean((persona || '').trim() || (prompt || '').trim()) ? 'ok' : 'warn'}>
                {Boolean((persona || '').trim() || (prompt || '').trim())
                  ? t('opsEx.cai.styleReady')
                  : t('opsEx.cai.styleNeed')}
              </Badge>
            </div>

            {/* 人设、提示词与频控参数配置 */}
            <Card
              title={showDetails ? t('cai.config.title') : t('opsEx.cai.cfgSimpleTitle')}
              subtitle={showDetails ? t('opsEx.cai.cfgProSub') : t('opsEx.cai.cfgSimpleSub')}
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
            >
              {save.error ? <ErrorBox error={save.error} /> : null}

              <Field label={showDetails ? t('cai.field.persona') : t('opsEx.cai.personaSimpleLbl')} hint={showDetails ? t('cai.field.persona_hint') : t('opsEx.cai.personaSimpleHint')}>
                <Textarea
                  value={persona}
                  onChange={setPersona}
                  rows={3}
                  placeholder={t('cai.field.persona_ph')}
                  disabled={save.busy}
                />
              </Field>

              <Field label={showDetails ? t('cai.field.prompt') : t('opsEx.cai.promptSimpleLbl')} hint={showDetails ? t('cai.field.prompt_hint') : t('opsEx.cai.promptSimpleHint')}>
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
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  <span>{t('opsEx.cai.testTitle')}</span>
                  <HelpTipPopover
                    size="sm"
                    title={t('opsEx.cai.testTipTitle')}
                    content={t('opsEx.cai.testTipContent')}
                  />
                </span>
              }
              actions={
                <Button size="sm" kind="ghost" onClick={() => setCommentFlow('other')}>
                  {t('opsEx.cai.switchToOther')}
                </Button>
              }
            >
              <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 10, alignItems: 'end' }}>
                  <Field label={t('opsEx.cai.testField1')}>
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
                        placeholder={t('opsEx.cai.testField1Ph')}
                      />
                      <Button
                        size="sm"
                        kind="default"
                        busy={recognizeVideoAction.busy}
                        disabled={!previewDesc.trim() || previewAi.busy}
                        onClick={() => void recognizeVideoAction.run(false)}
                      >
                        {recognizeVideoAction.busy ? t('opsEx.cai.recognizing') : t('opsEx.cai.autoRecognize')}
                      </Button>
                    </div>
                  </Field>
                  <Field label={t('opsEx.cai.testField2')}>
                    <input
                      type="text"
                      className="plugin-search-input"
                      style={{ width: '100%' }}
                      value={previewComment}
                      onChange={(e) => setPreviewComment(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && previewComment.trim()) void previewAi.run()
                      }}
                      placeholder={t('opsEx.cai.testField2Ph')}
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
                        alt={t('pageUi.coverAlt')}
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
                        <strong>{t('opsEx.cai.recognizedHeader')}</strong>
                        {(recognizedVideo.signals ?? []).map((sig) => (
                          <Badge key={sig} tone="ok">{sig}</Badge>
                        ))}
                      </div>
                      {recognizedVideo.visual_summary && (
                        <div>
                          <strong>{t('opsEx.cai.visualLabel')}</strong>
                          <span>{recognizedVideo.visual_summary}</span>
                        </div>
                      )}
                      {recognizedVideo.title && (
                        <div className="hint">
                          <strong>{t('opsEx.cai.captionLabel')}</strong>
                          {recognizedVideo.title}
                        </div>
                      )}
                    </div>
                  </div>
                )}

                <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind="primary"
                    busy={previewAi.busy}
                    disabled={!previewComment.trim()}
                    onClick={() => void previewAi.run()}
                  >
                    {t('opsEx.cai.genPreviewBtn')}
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
                        <strong>{t('opsEx.cai.replyPreviewHdr')}</strong>
                        {previewAi.result.reply || t('opsEx.cai.replySkipped')}
                      </div>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={previewAi.busy}
                        onClick={() => void previewAi.run()}
                      >
                        {t('opsEx.cai.tryAnother')}
                      </Button>
                    </div>
                    <div className="hint" style={{ fontSize: 11.5, marginTop: 4 }}>
                      {t('opsEx.cai.groundedMeta', { model: previewAi.result.model || '—', text: previewAi.result.grounded_in })}
                    </div>
                  </div>
                )}
              </div>
            </Card>

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint={t('opsEx.cai.pend1')}
              readyHint={t('opsEx.cai.ready1')}
            />
          </div>
        )}

        {/* ======================================================== 第 2 步：发现并勾选监控作品 ======================================================== */}
        {step === 'targets' && (
          <div className="wiz-panel-stage">
            {showDetails && (
              <StepStageBanner
                stepNumber={2}
                title={t('opsEx.cai.s2Title')}
                subtitle={t('opsEx.cai.s2Sub')}
                actions={
                  <Row gap={8}>
                    <Button size="sm" kind="default" busy={discoverOwn.busy} onClick={() => void discoverOwn.run()}>
                      {discoverOwn.busy ? t('opsEx.cai.discoverBusy') : t('opsEx.cai.discoverBtn')}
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
                {t('opsEx.cai.discoveredOk', { n: discoverOwn.result.discovered ?? 0 })}
              </div>
            )}
            {discoverOwn.error && <ErrorBox error={discoverOwn.error} />}
            {save.error && <ErrorBox error={save.error} />}

            {/* 我的作品监控清单 */}
            <Card
              title={t('opsEx.cai.listTitle', { total: d.targets?.length ?? 0, enabled: enabledTargetCount })}
              subtitle={t('opsEx.cai.listSub')}
              actions={
                <Row gap={8}>
                  {!showDetails && (
                    <Button size="sm" kind="primary" busy={discoverOwn.busy} onClick={() => void discoverOwn.run()}>
                      {discoverOwn.busy ? t('opsEx.cai.fetchingShort') : t('opsEx.cai.discoverBtn')}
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
              title={showDetails ? t('opsEx.cai.manualProTitle') : t('opsEx.cai.manualSimpleTitle')}
              subtitle={showDetails ? t('opsEx.cai.manualProSub') : t('opsEx.cai.manualSimpleSub')}
              actions={
                showDetails ? (
                  <Button size="sm" kind="primary" busy={save.busy} onClick={() => void save.run()}>
                    {t('opsEx.cai.saveListBtn')}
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
                    placeholder={showDetails ? t('opsEx.cai.manualProPh') : t('opsEx.cai.manualSimplePh')}
                    disabled={scan.busy}
                  />
                  <button
                    type="button"
                    className="plugin-action-btn"
                    disabled={scan.busy || !targetInput.trim()}
                    onClick={handleStartTargetScan}
                  >
                    {scan.busy ? t('opsEx.cai.scanBusy') : t('opsEx.cai.scanAndReview')}
                  </button>
                </div>

                {/* 快捷指定测试作品芯片 */}
                {showDetails && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
                    <span style={{ fontWeight: 700, color: 'var(--fg2)' }}>{t('opsEx.cai.quickPick')}</span>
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
                      title={t('opsEx.cai.sampleTitle')}
                    >
                      {t('opsEx.cai.sampleLabel')}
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
              pendingHint={t('opsEx.cai.pend2')}
              readyHint={t('opsEx.cai.ready2', { n: enabledTargetCount })}
            />
          </div>
        )}

        {/* ======================================================== 第 3 步：扫描评论与人工审校 ======================================================== */}
        {step === 'review' && (
          <div className="wiz-panel-stage">
            {showDetails && (
              <StepStageBanner
                stepNumber={3}
                title={t('opsEx.cai.s3Title')}
                subtitle={t('opsEx.cai.s3Sub')}
                actions={
                  <Button size="sm" kind="primary" busy={scan.busy} onClick={() => void scan.run()}>
                    {scan.busy ? t('opsEx.cai.fullScanBusy') : t('opsEx.cai.fullScanBtn')}
                  </Button>
                }
              />
            )}

            {/* 手动扫描触发栏 */}
            <Card
              title={showDetails ? t('opsEx.cai.scanCardPro') : t('opsEx.cai.scanCardSimple')}
              subtitle={showDetails ? t('opsEx.cai.scanCardProSub') : t('opsEx.cai.scanCardSimpleSub')}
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
                        placeholder={t('opsEx.cai.singleScanPh')}
                        disabled={scan.busy}
                      />
                      <Button
                        size="sm"
                        kind="default"
                        busy={scan.busy}
                        disabled={!targetInput.trim()}
                        onClick={() => void handleStartTargetScan()}
                      >
                        {t('opsEx.cai.singleScanBtn')}
                      </Button>
                    </>
                  )}
                  <Button
                    size="sm"
                    kind="primary"
                    busy={scan.busy}
                    onClick={() => void scan.run()}
                  >
                    {scan.busy ? t('opsEx.cai.scanning') : (showDetails ? t('opsEx.cai.fullScanBtn') : t('opsEx.cai.scanNewSimple'))}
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
                title={t('opsEx.cai.pendingQueueTitle', { n: d.pending.length })}
                subtitle={t('opsEx.cai.pendingQueueSub')}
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
                title={t('opsEx.cai.draftBoxTitle', { n: d.drafts.length })}
                subtitle={t('opsEx.cai.draftBoxSub')}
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
              title={t('opsEx.cai.recentTitle', { n: d.recent?.length ?? 0 })}
              subtitle={showDetails ? t('opsEx.cai.recentProSub') : t('opsEx.cai.recentSimpleSub')}
            >
              <RecentTable rows={d.recent ?? []} simple={!showDetails} />
            </Card>

            {pendingCount === 0 && draftsCount === 0 && recentCount === 0 && (
              <div className="plugin-empty-box">
                <span style={{ fontSize: 40 }}>🔍</span>
                <strong style={{ fontSize: 16, color: 'var(--fg)' }}>{t('opsEx.cai.recentEmptyTitle')}</strong>
                <span style={{ fontSize: 13, color: 'var(--fg2)', maxWidth: 500 }}>
                  {t('opsEx.cai.recentEmptyHint')}
                </span>
              </div>
            )}

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint={t('opsEx.cai.pend3')}
              readyHint={t('opsEx.cai.ready3')}
            />
          </div>
        )}

        {/* ======================================================== 第 4 步：真发总闸与安全合规审计 ======================================================== */}
        {step === 'publish' && (
          <div className="wiz-panel-stage">
            {showDetails && (
              <StepStageBanner
                stepNumber={4}
                title={t('opsEx.cai.s4Title')}
                subtitle={t('opsEx.cai.s4Sub')}
                actions={
                  <PageSettings
                    prefixes={['comment_ai.']}
                    buttonLabel={t('opsEx.cai.paramsBtn')}
                    title={t('opsEx.cai.paramsTitle')}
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
                  <strong>{t('opsEx.cai.ecWarnTitle')}</strong>
                  <div style={{ marginTop: 3, color: 'var(--fg2)', fontSize: 12.5 }}>
                    {d.protocol_comment_reason || t('opsEx.cai.ecWarnFallback')}
                  </div>
                </div>
                <Link className="btn btn-primary btn-sm" to="/user/accounts">
                  {t('opsEx.cai.goQrLogin')}
                </Link>
              </div>
            )}
            <Card
              title={showDetails ? t('opsEx.cai.gateCardPro') : t('opsEx.cai.gateCardSimple')}
              subtitle={showDetails ? t('opsEx.cai.gateCardProSub') : t('opsEx.cai.gateCardSimpleSub')}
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
                        ? t('opsEx.cai.gateLiveOn')
                        : (showDetails
                            ? t('opsEx.cai.gateBlocked', { reason: d.gate_reason || t('opsEx.cai.gateNoLive') })
                            : t('opsEx.cai.gateSimpleDry'))}
                    </div>
                    {showDetails && (
                      <div style={{ fontSize: 12, color: 'var(--fg2)' }}>
                        {t('opsEx.cai.gateDetailRow', { w: cfg.allow_write ? t('opsEx.cai.on') : t('opsEx.cai.off'), en: cfg.enabled ? t('opsEx.cai.on') : t('opsEx.cai.off'), live: !cfg.dry_run ? t('opsEx.cai.on') : t('opsEx.cai.offDraft'), app: cfg.require_approval ? t('opsEx.cai.on') : t('opsEx.cai.off'), disc: cfg.auto_discover !== false ? t('opsEx.cai.on') : t('opsEx.cai.off'), self: cfg.reply_to_self !== false ? t('opsEx.cai.on') : t('opsEx.cai.off') })}
                      </div>
                    )}
                  </div>
                  {isAdmin && showDetails ? (
                    <div style={{ display: 'flex', gap: 14, alignItems: 'center', flexWrap: 'wrap' }}>
                      <Toggle
                        checked={!!cfg.enabled}
                        disabled={quickSwitch.busy}
                        label={t('opsEx.cai.tglOwn')}
                        onChange={(next) =>
                          void quickSwitch.run(
                            next
                              ? { 'comment_ai.enabled': true, 'comment_ai.auto_discover': true }
                              : { 'comment_ai.enabled': false },
                            false,
                            next
                              ? t('opsEx.cai.tglOwnOn')
                              : t('opsEx.cai.tglOwnOff'),
                          )
                        }
                      />
                      <Toggle
                        checked={Boolean(cfg.allow_write && !cfg.dry_run)}
                        disabled={quickSwitch.busy}
                        label={t('opsEx.cai.tglLive')}
                        onChange={(next) => {
                          if (next) {
                            setConfirmRealSend(true)
                          } else {
                            void quickSwitch.run(
                              { 'comment_ai.dry_run': true },
                              false,
                              t('opsEx.cai.tglLiveOff'),
                            )
                          }
                        }}
                      />
                      <Toggle
                        checked={!!cfg.require_approval}
                        disabled={quickSwitch.busy}
                        label={t('opsEx.cai.tglApprove')}
                        onChange={(next) =>
                          void quickSwitch.run(
                            { 'comment_ai.require_approval': next },
                            false,
                            next
                              ? t('opsEx.cai.tglApproveOn')
                              : t('opsEx.cai.tglApproveOff'),
                          )
                        }
                      />
                      <Toggle
                        checked={cfg.reply_to_self !== false}
                        disabled={quickSwitch.busy}
                        label={t('opsEx.cai.tglSelf')}
                        onChange={(next) =>
                          void quickSwitch.run(
                            { 'comment_ai.reply_to_self': next },
                            false,
                            next
                              ? t('opsEx.cai.tglSelfOn')
                              : t('opsEx.cai.tglSelfOff'),
                          )
                        }
                      />
                    </div>
                  ) : (
                    <Badge tone={d.can_publish ? 'ok' : 'warn'}>
                      {d.can_publish ? t('opsEx.cai.badgeLive') : t('opsEx.cai.badgeDraftOnly')}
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
                      {showDetails ? t('opsEx.cai.acctPolicyPro') : t('opsEx.cai.acctPolicySimple')}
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
                title={t('opsEx.cai.blockedTitle', { n: blockedLogs.length })}
                subtitle={t('opsEx.cai.blockedSub')}
              >
                {blockedLogs.length > 0 ? (
                  <RecentTable rows={blockedLogs} />
                ) : (
                  <Empty label={t('opsEx.cai.blockedEmpty')} hint={t('opsEx.cai.blockedEmptyHint')} />
                )}
              </Card>
            )}

            <StepWizardFooter
              steps={wizardSteps}
              activeId={step}
              onChange={setStep}
              pendingHint={t('opsEx.cai.pend4')}
              readyHint={t('opsEx.cai.ready4')}
              finishAction={
                <Button size="sm" kind="primary" busy={scan.busy} onClick={() => void scan.run()}>
                  {scan.busy ? t('opsEx.cai.scanning') : t('opsEx.cai.runRoundBtn')}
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
          title={t('opsEx.cai.confirmLiveTitle')}
          confirmLabel={t('opsEx.cai.confirmLiveBtn')}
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
              t('opsEx.cai.confirmLiveOk'),
            )
            setConfirmRealSend(false)
          }}
          body={
            <p>
              {t('opsEx.cai.confirmBody1')}<code>security.allow_write=true</code>{t('opsEx.cai.confirmBody2')}
              <code>comment_ai.dry_run=false</code>{t('opsEx.cai.confirmBody3')}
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
