// 全反代统一「历史任务与详细过程」面板（嵌入 Unified / Claude / Mistral / DeepSeek / Muse 工作台）。
//
// 功能：
//   - 按通道、状态（全部/进行中/成功/失败）、任务类型、关键词分页检索历史任务；
//   - 点击任意历史任务弹出「详细执行过程」检查器：展示逐阶段时间线（含阶段耗时、明细）、
//     完整请求参数、输出文本/推理链/媒体预览、Token 用量与上游原始报错。

import { useCallback, useEffect, useState } from 'react'
import { ApiError, api } from '../api'
import { safeExternalUrl } from '../lib/safeUrl'
import { toast } from './Toast'
import {
  Badge,
  Button,
  Card,
  Confirm,
  CopyButton,
  Empty,
  ErrorBox,
  Input,
  Modal,
  Mono,
  Select,
  Stack,
  fmtTime,
} from './ui'
import { t, useLang } from '../i18n'
import { workbenchStageLabel, workbenchStatusLabel } from '../i18n/workbenchUi'

export type ProxyProviderKey = 'all' | 'unified' | 'claude' | 'mistral' | 'deepseek' | 'muse'

interface TaskStep {
  ts: number
  elapsed_ms?: number
  stage: string
  status: string
  message: string
  detail?: unknown
}

interface ProxyTaskSummary {
  task_id: string
  owner_id: string
  username: string
  provider: string
  task_type: string
  endpoint: string
  model: string
  title: string
  status: string
  http_status: number
  duration_ms: number
  upstream_task_id: string
  error_detail: string
  step_count: number
  last_step?: TaskStep | null
  created_at: number
  updated_at: number
}

interface ProxyTaskDetail extends ProxyTaskSummary {
  request_payload: Record<string, unknown>
  response_payload: Record<string, unknown>
  steps: TaskStep[]
}

function providerMeta(prov: string): { label: string; icon: string } {
  if (prov === 'unified') return { label: t('maitian.proxy.prov.unified'), icon: '⚡' }
  if (prov === 'claude') return { label: 'Claude', icon: '🧠' }
  if (prov === 'mistral') return { label: 'Mistral', icon: '🌬️' }
  if (prov === 'deepseek') return { label: 'DeepSeek', icon: '🐋' }
  if (prov === 'muse') return { label: 'Muse', icon: '🎨' }
  return { label: prov, icon: '🔌' }
}

function typeLabel(taskType: string): string {
  if (taskType === 'chat') return t('maitian.proxy.type.chat')
  if (taskType === 'responses') return t('workbenchUi.task.responses')
  if (taskType === 'messages') return t('workbenchUi.task.messages')
  if (taskType === 'image') return t('maitian.proxy.type.image')
  if (taskType === 'video') return t('maitian.proxy.type.video')
  if (taskType === 'search') return t('maitian.proxy.type.search')
  if (taskType === 'fetch') return t('maitian.proxy.type.fetch')
  if (taskType === 'muse_oneclick_image') return t('maitian.proxy.type.muse_oneclick_image')
  if (taskType === 'muse_oneclick_video') return t('maitian.proxy.type.muse_oneclick_video')
  return taskType
}

function statusBadge(st: string) {
  if (st === 'completed') return <Badge tone="ok">{t('maitian.proxy.status.completed')}</Badge>
  if (st === 'failed') return <Badge tone="bad">{t('maitian.proxy.status.failed')}</Badge>
  const status = st.trim().toLowerCase()
  const tone = ['cancelled', 'canceled', 'interrupted', 'expired', 'stopped'].includes(status) ? 'warn' : 'info'
  return <Badge tone={tone}>{workbenchStatusLabel(st)}</Badge>
}

function stepTone(st: string): 'ok' | 'bad' | 'info' | 'neutral' {
  if (st === 'ok') return 'ok'
  if (st === 'error') return 'bad'
  if (st === 'info') return 'info'
  return 'neutral'
}

function fmtMs(ms: number): string {
  if (!ms || ms < 0) return '—'
  if (ms < 1000) return `${ms} ms`
  return `${(ms / 1000).toFixed(2)} s`
}

function prettyJson(obj: unknown): string {
  try {
    return JSON.stringify(obj ?? {}, null, 2)
  } catch {
    return String(obj ?? '')
  }
}

export default function ProxyTaskHistoryPanel(props: {
  provider: ProxyProviderKey
  title?: string
  subtitle?: string
}) {
  useLang()
  const { provider, title, subtitle } = props
  const allowProviderSwitch = provider === 'all'

  const [filterProvider, setFilterProvider] = useState<string>(provider === 'all' ? 'all' : provider)
  const [filterStatus, setFilterStatus] = useState<string>('all')
  const [filterType, setFilterType] = useState<string>('all')
  const [searchQ, setSearchQ] = useState('')
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)
  const [items, setItems] = useState<ProxyTaskSummary[]>([])
  const [total, setTotal] = useState(0)
  const [counts, setCounts] = useState({ total: 0, running: 0, completed: 0, failed: 0 })

  // 详细过程弹窗
  const [detailOpen, setDetailOpen] = useState(false)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailTask, setDetailTask] = useState<ProxyTaskDetail | null>(null)
  const [showRawReq, setShowRawReq] = useState(false)
  const [showRawResp, setShowRawResp] = useState(false)

  // 危险操作二次确认
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)
  const [confirmClearOpen, setConfirmClearOpen] = useState(false)
  const [confirmBusy, setConfirmBusy] = useState(false)

  useEffect(() => {
    if (!allowProviderSwitch) setFilterProvider(provider)
  }, [allowProviderSwitch, provider])

  const loadList = useCallback(async () => {
    setLoading(true)
    setErr(null)
    try {
      const res = await api.get<{
        ok: boolean
        items: ProxyTaskSummary[]
        total: number
        counts: { total: number; running: number; completed: number; failed: number }
      }>('/api/ai_proxies/tasks', {
        provider: allowProviderSwitch ? filterProvider : provider,
        status: filterStatus,
        task_type: filterType,
        q: searchQ.trim(),
        limit: 80,
      })
      setItems(Array.isArray(res.items) ? res.items : [])
      setTotal(Number(res.total || 0))
      if (res.counts) setCounts(res.counts)
    } catch (e) {
      setErr(e instanceof ApiError ? e : new ApiError(0, e instanceof Error ? e.message : t('maitian.proxy.err.load_list'), [], 'server'))
    } finally {
      setLoading(false)
    }
  }, [allowProviderSwitch, filterProvider, provider, filterStatus, filterType, searchQ])

  useEffect(() => {
    void loadList()
  }, [loadList])

  const openDetail = async (taskId: string) => {
    setDetailOpen(true)
    setDetailLoading(true)
    setShowRawReq(false)
    setShowRawResp(false)
    try {
      const res = await api.get<{ ok: boolean; task: ProxyTaskDetail }>(
        `/api/ai_proxies/tasks/${encodeURIComponent(taskId)}`,
      )
      setDetailTask(res.task || null)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : t('maitian.proxy.err.load_detail'))
      setDetailTask(null)
    } finally {
      setDetailLoading(false)
    }
  }

  const handleDelete = async (taskId: string) => {
    setConfirmBusy(true)
    try {
      await api.del(`/api/ai_proxies/tasks/${encodeURIComponent(taskId)}`)
      toast.success(t('maitian.proxy.toast.deleted'))
      if (detailTask?.task_id === taskId) {
        setDetailOpen(false)
        setDetailTask(null)
      }
      setConfirmDeleteId(null)
      void loadList()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : t('maitian.proxy.err.delete'))
    } finally {
      setConfirmBusy(false)
    }
  }

  const handleClear = async () => {
    setConfirmBusy(true)
    try {
      const targetProv = allowProviderSwitch ? (filterProvider === 'all' ? '' : filterProvider) : provider
      const res = await api.post<{ ok: boolean; deleted: number }>('/api/ai_proxies/tasks/clear', {
        provider: targetProv,
      })
      toast.success(t('maitian.proxy.toast.cleared', { n: res.deleted || 0 }))
      setConfirmClearOpen(false)
      void loadList()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : t('maitian.proxy.err.clear'))
    } finally {
      setConfirmBusy(false)
    }
  }

  const respText = typeof detailTask?.response_payload?.text === 'string' ? detailTask.response_payload.text : ''
  const respReasoning =
    typeof detailTask?.response_payload?.reasoning === 'string' ? detailTask.response_payload.reasoning : ''
  const respMediaUrls = Array.isArray(detailTask?.response_payload?.media_urls)
    ? (detailTask?.response_payload?.media_urls as string[]).filter((u) => typeof u === 'string' && u.trim())
    : []

  return (
    <Stack gap={12}>
      {err && <ErrorBox error={err} onRetry={() => void loadList()} onClose={() => setErr(null)} />}

      <Card
        title={title || t('maitian.proxy.title')}
        actions={
          <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
            <Badge tone="neutral">{t('maitian.proxy.badge_total', { n: counts.total })}</Badge>
            <Badge tone="info">{t('maitian.proxy.badge_running', { n: counts.running })}</Badge>
            <Badge tone="ok">{t('maitian.proxy.badge_ok', { n: counts.completed })}</Badge>
            <Badge tone="bad">{t('maitian.proxy.badge_fail', { n: counts.failed })}</Badge>
            <Button size="sm" kind="ghost" busy={loading} onClick={() => void loadList()}>
              {t('maitian.proxy.btn_refresh')}
            </Button>
            {counts.total > 0 && (
              <Button size="sm" kind="ghost" onClick={() => setConfirmClearOpen(true)}>
                {t('maitian.proxy.btn_clear')}
              </Button>
            )}
          </div>
        }
      >
        <Stack gap={10}>
          <div className="muted" style={{ fontSize: 12, lineHeight: 1.5 }}>
            {subtitle || t('maitian.proxy.subtitle')}
          </div>

          {/* 筛选工具条 */}
          <div
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              gap: 8,
              alignItems: 'center',
            }}
          >
            {allowProviderSwitch && (
              <div style={{ flex: '0 1 150px', minWidth: 130 }}>
                <Select
                  value={filterProvider}
                  onChange={setFilterProvider}
                  options={[
                    { value: 'all', label: t('maitian.proxy.filter.all_prov') },
                    { value: 'unified', label: t('maitian.proxy.filter.unified_opt') },
                    { value: 'claude', label: '🧠 Claude' },
                    { value: 'mistral', label: '🌬️ Mistral' },
                    { value: 'deepseek', label: '🐋 DeepSeek' },
                    { value: 'muse', label: '🎨 Muse' },
                  ]}
                />
              </div>
            )}
            <div style={{ flex: '0 1 130px', minWidth: 112 }}>
              <Select
                value={filterStatus}
                onChange={setFilterStatus}
                options={[
                  { value: 'all', label: t('maitian.proxy.filter.all_status') },
                  { value: 'running', label: t('maitian.proxy.status.running') },
                  { value: 'completed', label: t('maitian.proxy.status.completed') },
                  { value: 'failed', label: t('maitian.proxy.status.failed') },
                ]}
              />
            </div>
            <div style={{ flex: '0 1 148px', minWidth: 124 }}>
              <Select
                value={filterType}
                onChange={setFilterType}
                options={[
                  { value: 'all', label: t('maitian.proxy.filter.all_types') },
                  { value: 'chat', label: t('maitian.proxy.type.chat') },
                  { value: 'image', label: t('maitian.proxy.type.image') },
                  { value: 'video', label: t('maitian.proxy.type.video') },
                  { value: 'muse_oneclick_image', label: t('maitian.proxy.type.muse_oneclick_image') },
                  { value: 'muse_oneclick_video', label: t('maitian.proxy.type.muse_oneclick_video') },
                  { value: 'responses', label: t('workbenchUi.task.responses') },
                  { value: 'messages', label: t('workbenchUi.task.messages') },
                  { value: 'search', label: t('maitian.proxy.type.search') },
                  { value: 'fetch', label: t('maitian.proxy.type.fetch') },
                ]}
              />
            </div>
            <div style={{ flex: '1 1 240px', minWidth: 200 }}>
              <Input
                value={searchQ}
                onChange={setSearchQ}
                placeholder={t('maitian.proxy.search_ph')}
              />
            </div>
          </div>

          {items.length === 0 ? (
            <Empty
              label={loading ? t('maitian.proxy.loading_list') : t('maitian.proxy.empty_label')}
              hint={t('maitian.proxy.empty_hint')}
            />
          ) : (
            <Stack gap={8}>
              <div className="muted" style={{ fontSize: 12 }}>
                {t('maitian.proxy.showing_summary', { shown: items.length, total })}
              </div>
              {items.map((it) => {
                const pMeta = providerMeta(it.provider)
                return (
                  <div
                    key={it.task_id}
                    style={{
                      border: '1px solid var(--line)',
                      borderRadius: 10,
                      padding: '10px 12px',
                      background: 'var(--bg2)',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 6,
                    }}
                  >
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                        flexWrap: 'wrap',
                      }}
                    >
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', minWidth: 0 }}>
                        {statusBadge(it.status)}
                        <Badge tone="neutral">
                          {pMeta.icon} {pMeta.label}
                        </Badge>
                        <Badge tone="info">{typeLabel(it.task_type)}</Badge>
                        {it.model && <span style={{ fontSize: 11.5 }}><Mono>{it.model}</Mono></span>}
                        {it.http_status > 0 && (
                          <Badge tone={it.http_status < 400 ? 'ok' : 'bad'}>HTTP {it.http_status}</Badge>
                        )}
                      </div>
                      <div className="hstack" style={{ gap: 6 }}>
                        <span className="muted" style={{ fontSize: 11.5 }}>
                          {t('maitian.proxy.row_meta', { dur: fmtMs(it.duration_ms), steps: it.step_count, time: fmtTime(it.created_at) })}
                        </span>
                        <Button size="sm" kind="primary" onClick={() => void openDetail(it.task_id)}>
                          {t('maitian.proxy.btn_inspect')}
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => setConfirmDeleteId(it.task_id)}>
                          {t('maitian.proxy.btn_delete')}
                        </Button>
                      </div>
                    </div>

                    <div style={{ fontSize: 13, fontWeight: 500, wordBreak: 'break-word' }}>
                      {it.title || t('maitian.proxy.untitled')}
                    </div>

                    {it.last_step?.message && (
                      <div className="muted" style={{ fontSize: 12, wordBreak: 'break-word' }}>
                        {t('maitian.proxy.latest_stage', { stage: workbenchStageLabel(it.last_step.stage), msg: it.last_step.message })}
                      </div>
                    )}

                    {it.error_detail && (
                      <div
                        style={{
                          fontSize: 12,
                          color: 'var(--bad)',
                          background: 'color-mix(in srgb, var(--bad) 8%, transparent)',
                          padding: '4px 8px',
                          borderRadius: 6,
                          wordBreak: 'break-word',
                        }}
                      >
                        {t('maitian.proxy.error_summary', { msg: it.error_detail })}
                      </div>
                    )}
                  </div>
                )
              })}
            </Stack>
          )}
        </Stack>
      </Card>

      {/* 任务详细过程检查器弹窗 */}
      <Modal
        open={detailOpen}
        title={
          detailTask
            ? t('maitian.proxy.modal_title_with_task', { prov: providerMeta(detailTask.provider).label, type: typeLabel(detailTask.task_type) })
            : t('maitian.proxy.modal_title')
        }
        onClose={() => setDetailOpen(false)}
      >
        {detailLoading ? (
          <div className="loading">{t('maitian.proxy.detail_loading')}</div>
        ) : !detailTask ? (
          <Empty label={t('maitian.proxy.detail_not_found')} hint={t('maitian.proxy.detail_not_found_hint')} />
        ) : (
          <Stack gap={12}>
            {/* 1. 基本元信息 */}
            <div
              style={{
                display: 'flex',
                flexWrap: 'wrap',
                gap: 6,
                alignItems: 'center',
                padding: '8px 10px',
                borderRadius: 8,
                background: 'var(--bg2)',
                border: '1px solid var(--line)',
                fontSize: 12,
              }}
            >
              {statusBadge(detailTask.status)}
              <Badge tone="neutral">ID: {detailTask.task_id}</Badge>
              {detailTask.model && <Badge tone="info">{t('maitian.proxy.meta.model', { model: detailTask.model })}</Badge>}
              {detailTask.http_status > 0 && (
                <Badge tone={detailTask.http_status < 400 ? 'ok' : 'bad'}>HTTP {detailTask.http_status}</Badge>
              )}
              <Badge tone="neutral">{t('maitian.proxy.meta.duration', { dur: fmtMs(detailTask.duration_ms) })}</Badge>
              {detailTask.upstream_task_id && (
                <Badge tone="neutral">{t('maitian.proxy.meta.upstream', { id: detailTask.upstream_task_id })}</Badge>
              )}
              <span className="muted" style={{ marginLeft: 'auto' }}>
                {fmtTime(detailTask.created_at)}
              </span>
            </div>

            <div style={{ fontSize: 13 }}>
              <strong>{t('maitian.proxy.summary_label')}</strong>
              {detailTask.title}
              <div className="muted" style={{ fontSize: 11.5, marginTop: 2 }}>
                {t('maitian.proxy.endpoint_label')}<Mono>{detailTask.endpoint}</Mono>
                {detailTask.username ? t('maitian.proxy.initiator', { user: detailTask.username }) : ''}
              </div>
            </div>

            {/* 2. 错误明细（如有） */}
            {detailTask.error_detail && (
              <div
                style={{
                  border: '1px solid color-mix(in srgb, var(--bad) 45%, var(--line))',
                  background: 'color-mix(in srgb, var(--bad) 8%, var(--bg2))',
                  borderRadius: 8,
                  padding: '10px 12px',
                  fontSize: 12.5,
                }}
              >
                <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 4 }}>
                  <strong style={{ color: 'var(--bad)' }}>{t('maitian.proxy.error_detail_title')}</strong>
                  <CopyButton text={detailTask.error_detail} label={t('maitian.proxy.btn_copy_err')} />
                </div>
                <pre
                  style={{
                    margin: 0,
                    whiteSpace: 'pre-wrap',
                    wordBreak: 'break-word',
                    fontSize: 12,
                    color: 'var(--bad)',
                  }}
                >
                  {detailTask.error_detail}
                </pre>
              </div>
            )}

            {/* 3. 逐阶段执行过程时间线 */}
            <div
              style={{
                border: '1px solid var(--line)',
                borderRadius: 8,
                padding: '10px 12px',
                background: 'var(--bg2)',
              }}
            >
              <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
                <strong style={{ fontSize: 13 }}>{t('maitian.proxy.timeline_title', { n: detailTask.steps.length })}</strong>
                <Button size="sm" kind="ghost" onClick={() => void openDetail(detailTask.task_id)}>
                  {t('maitian.proxy.btn_refresh_progress')}
                </Button>
              </div>
              {detailTask.steps.length === 0 ? (
                <div className="muted" style={{ fontSize: 12 }}>{t('maitian.proxy.timeline_empty')}</div>
              ) : (
                <Stack gap={8}>
                  {detailTask.steps.map((st, idx) => (
                    <div
                      key={`${st.ts}-${idx}`}
                      style={{
                        borderLeft: '2px solid var(--accent)',
                        paddingLeft: 10,
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 3,
                      }}
                    >
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', fontSize: 12 }}>
                        <Badge tone={stepTone(st.status)}>
                          #{idx + 1} {workbenchStageLabel(st.stage)}
                        </Badge>
                        {typeof st.elapsed_ms === 'number' && (
                          <span className="muted">+{fmtMs(st.elapsed_ms)}</span>
                        )}
                        <span className="muted">{fmtTime(st.ts)}</span>
                      </div>
                      <div style={{ fontSize: 12.5, wordBreak: 'break-word' }}>{st.message}</div>
                      {st.detail !== undefined && st.detail !== null && (
                        <pre
                          style={{
                            margin: 0,
                            padding: '6px 8px',
                            borderRadius: 6,
                            background: 'var(--bg3)',
                            fontSize: 11.5,
                            whiteSpace: 'pre-wrap',
                            wordBreak: 'break-word',
                            maxHeight: 160,
                            overflow: 'auto',
                          }}
                        >
                          {prettyJson(st.detail)}
                        </pre>
                      )}
                    </div>
                  ))}
                </Stack>
              )}
            </div>

            {/* 4. 输出结果预览（文本 / 思考链 / 媒体 URL / 原始 JSON） */}
            <div
              style={{
                border: '1px solid var(--line)',
                borderRadius: 8,
                padding: '10px 12px',
                background: 'var(--bg2)',
              }}
            >
              <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
                <strong style={{ fontSize: 13 }}>{t('maitian.proxy.output_title')}</strong>
                <div className="hstack" style={{ gap: 6 }}>
                  <Button size="sm" kind="ghost" onClick={() => setShowRawResp((v) => !v)}>
                    {showRawResp ? t('maitian.proxy.btn_hide_json') : t('maitian.proxy.btn_show_json')}
                  </Button>
                  <CopyButton text={respText || prettyJson(detailTask.response_payload)} label={t('maitian.proxy.btn_copy_out')} />
                </div>
              </div>

              {respReasoning && (
                <details style={{ marginBottom: 8 }}>
                  <summary className="muted" style={{ cursor: 'pointer', fontSize: 12 }}>
                    {t('maitian.proxy.reasoning_toggle', { n: respReasoning.length })}
                  </summary>
                  <pre
                    style={{
                      margin: '6px 0 0',
                      padding: 8,
                      borderRadius: 6,
                      background: 'var(--bg3)',
                      fontSize: 12,
                      whiteSpace: 'pre-wrap',
                      wordBreak: 'break-word',
                      maxHeight: 220,
                      overflow: 'auto',
                    }}
                  >
                    {respReasoning}
                  </pre>
                </details>
              )}

              {respText && (
                <pre
                  style={{
                    margin: 0,
                    padding: 8,
                    borderRadius: 6,
                    background: 'var(--bg3)',
                    fontSize: 12.5,
                    whiteSpace: 'pre-wrap',
                    wordBreak: 'break-word',
                    maxHeight: 260,
                    overflow: 'auto',
                  }}
                >
                  {respText}
                </pre>
              )}

              {respMediaUrls.length > 0 && (
                <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <div className="muted" style={{ fontSize: 12 }}>{t('maitian.proxy.media_artifacts', { n: respMediaUrls.length })}</div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                    {respMediaUrls.map((u, i) => {
                      const safeUrl = safeExternalUrl(u)
                      const isImage = Boolean(
                        safeUrl &&
                          /\.(png|jpe?g|webp|gif|bmp|avif)(\?|#|$)/i.test(safeUrl),
                      )
                      return (
                        <div
                          key={i}
                          style={{
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 4,
                            maxWidth: '100%',
                          }}
                        >
                          {safeUrl && isImage && (
                            <a href={safeUrl} target="_blank" rel="noopener noreferrer">
                              <img
                                src={safeUrl}
                                alt={t('maitian.proxy.media_alt', { n: i + 1 })}
                                loading="lazy"
                                style={{
                                  maxWidth: 180,
                                  maxHeight: 180,
                                  borderRadius: 6,
                                  border: '1px solid var(--line)',
                                  objectFit: 'cover',
                                  display: 'block',
                                }}
                              />
                            </a>
                          )}
                          {safeUrl ? (
                            <a
                              href={safeUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                              style={{
                                fontSize: 11.5,
                                wordBreak: 'break-all',
                                color: 'var(--accent)',
                                textDecoration: 'underline',
                              }}
                            >
                              🔗 {safeUrl}
                            </a>
                          ) : (
                            <span style={{ fontSize: 11.5, wordBreak: 'break-all' }}>
                              <Mono>{u}</Mono>
                            </span>
                          )}
                        </div>
                      )
                    })}
                  </div>
                </div>
              )}

              {(showRawResp || (!respText && respMediaUrls.length === 0)) && (
                <pre
                  style={{
                    margin: respText || respMediaUrls.length > 0 ? '8px 0 0' : 0,
                    padding: 8,
                    borderRadius: 6,
                    background: 'var(--bg3)',
                    fontSize: 11.5,
                    whiteSpace: 'pre-wrap',
                    wordBreak: 'break-word',
                    maxHeight: 220,
                    overflow: 'auto',
                  }}
                >
                  {prettyJson(detailTask.response_payload)}
                </pre>
              )}
            </div>

            {/* 5. 请求参数（脱敏后） */}
            <div
              style={{
                border: '1px solid var(--line)',
                borderRadius: 8,
                padding: '10px 12px',
                background: 'var(--bg2)',
              }}
            >
              <div className="hstack" style={{ justifyContent: 'space-between' }}>
                <strong style={{ fontSize: 13 }}>{t('maitian.proxy.req_title')}</strong>
                <div className="hstack" style={{ gap: 6 }}>
                  <Button size="sm" kind="ghost" onClick={() => setShowRawReq((v) => !v)}>
                    {showRawReq ? t('maitian.proxy.btn_hide_req') : t('maitian.proxy.btn_show_req')}
                  </Button>
                  <CopyButton text={prettyJson(detailTask.request_payload)} label={t('maitian.proxy.btn_copy_req')} />
                </div>
              </div>
              {showRawReq && (
                <pre
                  style={{
                    margin: '8px 0 0',
                    padding: 8,
                    borderRadius: 6,
                    background: 'var(--bg3)',
                    fontSize: 11.5,
                    whiteSpace: 'pre-wrap',
                    wordBreak: 'break-word',
                    maxHeight: 240,
                    overflow: 'auto',
                  }}
                >
                  {prettyJson(detailTask.request_payload)}
                </pre>
              )}
            </div>
          </Stack>
        )}
      </Modal>

      <Confirm
        open={Boolean(confirmDeleteId)}
        title={t('maitian.proxy.confirm_del_title')}
        body={t('maitian.proxy.confirm_del_body')}
        confirmLabel={t('maitian.proxy.confirm_del_btn')}
        danger
        busy={confirmBusy}
        onCancel={() => {
          if (!confirmBusy) setConfirmDeleteId(null)
        }}
        onConfirm={() => {
          if (confirmDeleteId) void handleDelete(confirmDeleteId)
        }}
      />

      <Confirm
        open={confirmClearOpen}
        title={t('maitian.proxy.confirm_clear_title')}
        body={
          allowProviderSwitch && filterProvider === 'all'
            ? t('maitian.proxy.confirm_clear_body_all', { n: counts.total })
            : t('maitian.proxy.confirm_clear_body_prov', {
                prov: providerMeta(allowProviderSwitch ? filterProvider : provider).label,
                n: counts.total,
              })
        }
        confirmLabel={t('maitian.proxy.confirm_clear_btn')}
        danger
        busy={confirmBusy}
        onCancel={() => {
          if (!confirmBusy) setConfirmClearOpen(false)
        }}
        onConfirm={() => void handleClear()}
      />
    </Stack>
  )
}
