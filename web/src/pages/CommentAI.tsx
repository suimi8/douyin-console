// 评论 AI：配置 + 发布闸门 + 待审/草稿/最近记录 (严格按照 Figure 2 样式规范实现动态 100% 全宽)
//
// 后端: GET/PATCH /api/comment_ai/config, POST /api/comment_ai/scan,
//       POST /api/comment_ai/pending/{id}/resolve
import { useEffect, useState } from 'react'
import { api, assertOk, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { t, useLang } from '../i18n'
import {
  Async,
  Badge,
  Button,
  Card,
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
  onSend?: (row: CaiJob) => void
  onEdit?: (row: CaiJob) => void
  onDismiss?: (row: CaiJob) => void
}) {
  const columns: TableColumn<CaiJob>[] = [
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

  return (
    <Table
      columns={columns}
      rows={props.rows}
      rowKey={(r, i) => String(r.id ?? i)}
      empty={<Empty label={props.emptyLabel} />}
    />
  )
}

function RecentTable(props: { rows: CaiJob[] }) {
  const columns: TableColumn<CaiJob>[] = [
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

  return (
    <Table
      columns={columns}
      rows={props.rows}
      rowKey={(r, i) => String(r.id ?? i)}
      empty={<Empty label={t('cai.empty.recent')} />}
    />
  )
}

function TargetTable(props: { rows: CaiTarget[] }) {
  const shown = props.rows.slice(0, 50)
  const columns: TableColumn<CaiTarget>[] = [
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
      width: 74,
      shrink: true,
      render: (r) => (
        <Badge tone={r.enabled ? 'ok' : 'neutral'}>
          {r.enabled ? t('common.yes') : t('common.no')}
        </Badge>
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
  const { activeAccountId: accountId } = useAccount()

  const q = useQuery(
    () => api.get<CaiStatus>('/api/comment_ai/status'),
    [accountId],
    { enabled: !!accountId },
  )

  const [activeTab, setActiveTab] = useState<'tasks' | 'targets' | 'config' | 'safety'>('tasks')
  const [targetInput, setTargetInput] = useState('')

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
    await scan.run(targetInput.trim())
  }

  if (!accountId) {
    const emptyContent = <Empty label={t('cai.no_account')} hint={t('cai.no_account_hint')} />
    if (props?.embedded) return <div className="plugin-workbench-card">{emptyContent}</div>
    return <Page fullWidth title={t('cai.title')} desc={t('cai.desc')}>{emptyContent}</Page>
  }

  const renderWorkbenchContent = (d: CaiStatus) => {
    const cfg = d.config ?? {}
    const stats = d.stats ?? {}
    // const runtime = d.runtime
    const safety = d.safety

    const pendingCount = d.pending?.length ?? 0
    const draftsCount = d.drafts?.length ?? 0
    const recentCount = d.recent?.length ?? 0
    const targetsCount = d.targets?.length ?? 0

    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 18, width: '100%' }}>
        {/* ======================================================== 顶部总控卡片 (Figure 2 规范) ======================================================== */}
        <div className="plugin-workbench-card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: 14 }}>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
                <span style={{ fontSize: 24 }}>💬</span>
                <h2 style={{ margin: 0, fontSize: 18, fontWeight: 800, color: 'var(--fg)' }}>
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
                  {d.can_publish ? '🚀 自动互动已开启' : '🛡️ 发送闸门待开启'}
                </span>
              </div>
              <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)', lineHeight: 1.5 }}>
                智能全自动扫描作品最新评论 · 意向关键词线索捕获 · 拟人化自然语言自动回复与精准私信获客
              </p>
            </div>

            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <PageSettings prefixes={['comment_ai.']} />
              <button
                type="button"
                className="btn btn-secondary"
                disabled={q.loading}
                onClick={q.reload}
                style={{ fontSize: 12, padding: '7px 14px' }}
              >
                🔄 {t('cai.btn.refresh')}
              </button>
              <button
                type="button"
                className="btn btn-primary"
                disabled={scan.busy}
                onClick={() => void scan.run()}
                style={{ fontSize: 12, padding: '7px 16px', fontWeight: 600 }}
              >
                {scan.busy ? '⏳ 正在全量扫描...' : '⚡ 立即全量扫描作品'}
              </button>
            </div>
          </div>

          {/* 全宽交互搜索与抓取条 (参考 Figure 2 样式) */}
          <div style={{
            marginTop: 4,
            paddingTop: 16,
            borderTop: '1px solid var(--line)',
            display: 'flex',
            gap: 10,
            alignItems: 'center',
            width: '100%',
          }}>
            <input
              type="text"
              className="plugin-search-input"
              value={targetInput}
              onChange={(e) => setTargetInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void handleStartTargetScan()
              }}
              placeholder="输入目标作品链接 (如 https://v.douyin.com/AEH6WRNl4F8/) 或 19 位 aweme_id 进行精准评论抓取与 AI 互动..."
              disabled={scan.busy}
            />
            <button
              type="button"
              className="plugin-action-btn"
              disabled={scan.busy || !targetInput.trim()}
              onClick={handleStartTargetScan}
            >
              {scan.busy ? '⏳ 正在抓取分析...' : '⚡ 开始抓取并生成互动'}
            </button>
          </div>

          {/* 快捷指定测试作品链接 (Figure 2 快捷芯片) */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
            <span style={{ fontWeight: 700, color: 'var(--fg2)' }}>📌 快速指定作品:</span>
            <div
              onClick={() => {
                setTargetInput('https://v.douyin.com/AEH6WRNl4F8/')
              }}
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

          {/* 扫描反馈 */}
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

        {/* ======================================================== 5 栏运行态核心指标统计网格 (Figure 2 规范) ======================================================== */}
        <div className="plugin-stat-grid">
          <div className="plugin-stat-card">
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>⏳ 待审待确认回复</div>
            <div style={{ fontSize: 24, fontWeight: 800, color: '#f59e0b' }}>
              {stats.pending ?? 0}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
              需人工确认后发表
            </div>
          </div>

          <div className="plugin-stat-card">
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>📝 已生成草稿</div>
            <div style={{ fontSize: 24, fontWeight: 800, color: '#3b82f6' }}>
              {stats.draft ?? 0}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
              AI 拟定评论草稿
            </div>
          </div>

          <div className="plugin-stat-card">
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>✅ 已成功发送</div>
            <div style={{ fontSize: 24, fontWeight: 800, color: '#10b981' }}>
              {stats.sent ?? 0}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
              已发表至抖音评论区
            </div>
          </div>

          <div className="plugin-stat-card">
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>❌ 异常与失败</div>
            <div style={{ fontSize: 24, fontWeight: 800, color: '#ef4444' }}>
              {stats.failed ?? 0}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
              网络或频率安全拦截
            </div>
          </div>

          <div className="plugin-stat-card">
            <div style={{ fontSize: 12, color: 'var(--fg2)', marginBottom: 4 }}>🛡️ 敏感词跳过</div>
            <div style={{ fontSize: 24, fontWeight: 800, color: '#8b5cf6' }}>
              {stats.skipped ?? 0}
            </div>
            <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
              命中黑名单安全跳过
            </div>
          </div>
        </div>

        {/* ======================================================== 选项卡导航 (Figure 2 胶囊按钮) ======================================================== */}
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setActiveTab('tasks')}
            style={{
              padding: '6px 16px',
              borderRadius: 6,
              fontSize: 13,
              fontWeight: 600,
              background: activeTab === 'tasks' ? 'var(--accent, #2563eb)' : 'var(--bg2)',
              color: activeTab === 'tasks' ? '#fff' : 'var(--fg)',
              border: '1px solid var(--line)',
            }}
          >
            📋 评论互动任务与历史 ({pendingCount + draftsCount + recentCount})
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setActiveTab('targets')}
            style={{
              padding: '6px 16px',
              borderRadius: 6,
              fontSize: 13,
              fontWeight: 600,
              background: activeTab === 'targets' ? 'var(--accent, #2563eb)' : 'var(--bg2)',
              color: activeTab === 'targets' ? '#fff' : 'var(--fg)',
              border: '1px solid var(--line)',
            }}
          >
            🎯 监控目标作品 ({targetsCount})
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setActiveTab('config')}
            style={{
              padding: '6px 16px',
              borderRadius: 6,
              fontSize: 13,
              fontWeight: 600,
              background: activeTab === 'config' ? 'var(--accent, #2563eb)' : 'var(--bg2)',
              color: activeTab === 'config' ? '#fff' : 'var(--fg)',
              border: '1px solid var(--line)',
            }}
          >
            ⚙️ 自动化规则与参数配置
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setActiveTab('safety')}
            style={{
              padding: '6px 16px',
              borderRadius: 6,
              fontSize: 13,
              fontWeight: 600,
              background: activeTab === 'safety' ? 'var(--accent, #2563eb)' : 'var(--bg2)',
              color: activeTab === 'safety' ? '#fff' : 'var(--fg)',
              border: '1px solid var(--line)',
            }}
          >
            🛡️ 风控与安全闸门
          </button>
        </div>

        {/* ======================================================== TAB 1: 任务与记录 ======================================================== */}
        {activeTab === 'tasks' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16, width: '100%' }}>
            {/* 待审队列 */}
            {d.pending && d.pending.length > 0 && (
              <Card
                title={`⏳ 待审互动队列 (${d.pending.length})`}
                subtitle="以下是 AI 生成的高拟真回复，开启人工审核时需点击发送直发"
              >
                {resolve.error ? <ErrorBox error={resolve.error} /> : null}
                <JobTable
                  rows={d.pending}
                  emptyLabel={t('cai.empty.pending')}
                  busy={resolve.busy}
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
                subtitle="未开启自动发送或命中审核规则时生成的备选草稿"
              >
                <JobTable
                  rows={d.drafts}
                  emptyLabel={t('cai.empty.drafts')}
                  busy={resolve.busy}
                  onSend={(row) => void resolve.run(row, 'send', row.out_text || '')}
                  onEdit={openEdit}
                  onDismiss={(row) => void resolve.run(row, 'dismiss', '')}
                />
              </Card>
            )}

            {/* 最近记录 */}
            <Card
              title={`🕒 最近评论互动与处理记录 (${d.recent?.length ?? 0})`}
              subtitle="展示最近捕获的评论、AI 回复内容、发送状态与模型消耗"
            >
              <RecentTable rows={d.recent ?? []} />
            </Card>

            {(!d.pending || d.pending.length === 0) && (!d.drafts || d.drafts.length === 0) && (!d.recent || d.recent.length === 0) && (
              <div className="plugin-empty-box">
                <span style={{ fontSize: 40 }}>🔍</span>
                <strong style={{ fontSize: 16, color: 'var(--fg)' }}>暂无评论互动处理记录</strong>
                <span style={{ fontSize: 13, color: 'var(--fg2)', maxWidth: 500 }}>
                  请在上方输入作品链接或点击【⚡ 立即全量扫描作品】开始扫描作品评论并生成自然语言 AI 回复。
                </span>
              </div>
            )}
          </div>
        )}

        {/* ======================================================== TAB 2: 监控目标作品 ======================================================== */}
        {activeTab === 'targets' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16, width: '100%' }}>
            <Card
              title={`🎯 监控目标作品清单 (${d.targets?.length ?? 0})`}
              subtitle="定期扫描这些作品评论区的最新评论，发现潜在意向用户并自动互动"
              actions={
                <Button size="sm" kind="primary" busy={save.busy} onClick={() => void save.run()}>
                  {t('cai.btn.save')}
                </Button>
              }
            >
              <TargetTable rows={d.targets ?? []} />
            </Card>
          </div>
        )}

        {/* ======================================================== TAB 3: 自动化规则与参数配置 ======================================================== */}
        {activeTab === 'config' && (
          <Card
            title={t('cai.config.title')}
            subtitle={t('cai.config.subtitle')}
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
                checked={autoDiscover}
                onChange={setAutoDiscover}
                disabled={save.busy}
                label={t('cai.toggle.auto_discover')}
                hint={t('cai.toggle.auto_discover_hint')}
              />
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
                checked={requireApproval}
                onChange={setRequireApproval}
                disabled={save.busy}
                label={t('cai.toggle.require_approval')}
                hint={t('cai.toggle.require_approval_hint')}
              />
              <Toggle
                checked={publicRefusal}
                onChange={setPublicRefusal}
                disabled={save.busy}
                label={t('cai.toggle.public_refusal')}
                hint={t('cai.toggle.public_refusal_hint')}
              />
            </div>

            <Field label={t('cai.field.persona')} hint={t('cai.field.persona_hint')}>
              <Textarea
                value={persona}
                onChange={setPersona}
                rows={3}
                placeholder={t('cai.field.persona_ph')}
                disabled={save.busy}
              />
            </Field>

            <Field label={t('cai.field.prompt')} hint={t('cai.field.prompt_hint')}>
              <Textarea
                value={prompt}
                onChange={setPrompt}
                rows={3}
                placeholder={t('cai.field.prompt_ph')}
                disabled={save.busy}
              />
            </Field>

            <div className="form-grid">
              <Field label={t('cai.field.targets')} hint={t('cai.field.targets_hint')}>
                <Textarea
                  value={targetsText}
                  onChange={setTargetsText}
                  rows={3}
                  placeholder={t('cai.field.targets_ph')}
                  disabled={save.busy}
                />
              </Field>
              <Field
                label={t('cai.field.skip_keywords')}
                hint={t('cai.field.skip_keywords_hint')}
              >
                <Textarea
                  value={skipText}
                  onChange={setSkipText}
                  rows={3}
                  placeholder={t('cai.field.skip_keywords_ph')}
                  disabled={save.busy}
                />
              </Field>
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
          </Card>
        )}

        {/* ======================================================== TAB 4: 风控与安全闸门 ======================================================== */}
        {activeTab === 'safety' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16, width: '100%' }}>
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
          </div>
        )}

        {/* 编辑弹窗 */}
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
