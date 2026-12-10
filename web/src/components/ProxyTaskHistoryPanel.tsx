// 全反代统一「历史任务与详细过程」面板（嵌入 Unified / Claude / Mistral / DeepSeek / Muse 工作台）。
//
// 功能：
//   - 按通道、状态（全部/进行中/成功/失败）、任务类型、关键词分页检索历史任务；
//   - 点击任意历史任务弹出「详细执行过程」检查器：展示逐阶段时间线（含阶段耗时、明细）、
//     完整请求参数、输出文本/推理链/媒体预览、Token 用量与上游原始报错。

import { useCallback, useEffect, useState } from 'react'
import { ApiError, api } from '../api'
import { toast } from './Toast'
import {
  Badge,
  Button,
  Card,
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

const PROVIDER_LABELS: Record<string, { label: string; icon: string }> = {
  unified: { label: '统一出口', icon: '⚡' },
  claude: { label: 'Claude', icon: '🧠' },
  mistral: { label: 'Mistral', icon: '🌬️' },
  deepseek: { label: 'DeepSeek', icon: '🐋' },
  muse: { label: 'Muse', icon: '🎨' },
}

const TYPE_LABELS: Record<string, string> = {
  chat: '对话',
  responses: 'Responses',
  messages: 'Messages',
  image: '文生图',
  video: '文生视频',
  search: '联网搜索',
  fetch: '网页抓取',
  muse_oneclick_image: 'Muse 一键图文',
  muse_oneclick_video: 'Muse 一键视频',
}

function statusBadge(st: string) {
  if (st === 'completed') return <Badge tone="ok">已完成</Badge>
  if (st === 'failed') return <Badge tone="bad">失败</Badge>
  return <Badge tone="info">进行中</Badge>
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
      setErr(e instanceof ApiError ? e : new ApiError(0, e instanceof Error ? e.message : '加载历史任务失败', [], 'server'))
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
      toast.error(e instanceof Error ? e.message : '加载任务详细过程失败')
      setDetailTask(null)
    } finally {
      setDetailLoading(false)
    }
  }

  const handleDelete = async (taskId: string) => {
    try {
      await api.del(`/api/ai_proxies/tasks/${encodeURIComponent(taskId)}`)
      toast.success('已删除该条历史任务')
      if (detailTask?.task_id === taskId) {
        setDetailOpen(false)
        setDetailTask(null)
      }
      void loadList()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '删除失败')
    }
  }

  const handleClear = async () => {
    try {
      const targetProv = allowProviderSwitch ? (filterProvider === 'all' ? '' : filterProvider) : provider
      const res = await api.post<{ ok: boolean; deleted: number }>('/api/ai_proxies/tasks/clear', {
        provider: targetProv,
      })
      toast.success(`已清理 ${res.deleted || 0} 条历史任务`)
      void loadList()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : '清理失败')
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
        title={title || '📜 历史任务与详细过程追踪'}
        subtitle={
          subtitle ||
          '持久记录本反代通道的所有调用任务（对话 / 生图 / 生视频 / 联网搜索 / 异步轮询），点击任意条目可回溯完整执行步骤、参数与输出'
        }
        actions={
          <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
            <Badge tone="neutral">总计 {counts.total}</Badge>
            <Badge tone="info">进行中 {counts.running}</Badge>
            <Badge tone="ok">成功 {counts.completed}</Badge>
            <Badge tone="bad">失败 {counts.failed}</Badge>
            <Button size="sm" kind="ghost" busy={loading} onClick={() => void loadList()}>
              刷新
            </Button>
            {counts.total > 0 && (
              <Button size="sm" kind="ghost" onClick={() => void handleClear()}>
                清空记录
              </Button>
            )}
          </div>
        }
      >
        <Stack gap={10}>
          {/* 筛选工具条 */}
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: allowProviderSwitch
                ? '140px 120px 140px minmax(180px, 1fr)'
                : '120px 140px minmax(180px, 1fr)',
              gap: 8,
            }}
          >
            {allowProviderSwitch && (
              <Select
                value={filterProvider}
                onChange={setFilterProvider}
                options={[
                  { value: 'all', label: '全部反代通道' },
                  { value: 'unified', label: '⚡ 统一出口' },
                  { value: 'claude', label: '🧠 Claude' },
                  { value: 'mistral', label: '🌬️ Mistral' },
                  { value: 'deepseek', label: '🐋 DeepSeek' },
                  { value: 'muse', label: '🎨 Muse' },
                ]}
              />
            )}
            <Select
              value={filterStatus}
              onChange={setFilterStatus}
              options={[
                { value: 'all', label: '全部状态' },
                { value: 'running', label: '进行中' },
                { value: 'completed', label: '已完成' },
                { value: 'failed', label: '失败' },
              ]}
            />
            <Select
              value={filterType}
              onChange={setFilterType}
              options={[
                { value: 'all', label: '全部类型' },
                { value: 'chat', label: '对话' },
                { value: 'image', label: '文生图' },
                { value: 'video', label: '文生视频' },
                { value: 'muse_oneclick_image', label: 'Muse 一键图文' },
                { value: 'muse_oneclick_video', label: 'Muse 一键视频' },
                { value: 'responses', label: 'Responses' },
                { value: 'messages', label: 'Messages' },
                { value: 'search', label: '联网搜索' },
                { value: 'fetch', label: '网页抓取' },
              ]}
            />
            <Input
              value={searchQ}
              onChange={setSearchQ}
              placeholder="搜索任务标题、模型名、任务 ID 或错误信息…"
            />
          </div>

          {items.length === 0 ? (
            <Empty
              label={loading ? '正在加载历史任务…' : '暂无历史任务记录'}
              hint="在当前反代工作台发起对话、生图、生视频或联网搜索后，所有任务的完整执行过程都会自动记录在这里"
            />
          ) : (
            <Stack gap={8}>
              <div className="muted" style={{ fontSize: 12 }}>
                当前显示 {items.length} / 共 {total} 条（按创建时间倒序，点击「查看详细过程」可回溯每个执行阶段）
              </div>
              {items.map((it) => {
                const pMeta = PROVIDER_LABELS[it.provider] || { label: it.provider, icon: '🔌' }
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
                        <Badge tone="info">{TYPE_LABELS[it.task_type] || it.task_type}</Badge>
                        {it.model && <span style={{ fontSize: 11.5 }}><Mono>{it.model}</Mono></span>}
                        {it.http_status > 0 && (
                          <Badge tone={it.http_status < 400 ? 'ok' : 'bad'}>HTTP {it.http_status}</Badge>
                        )}
                      </div>
                      <div className="hstack" style={{ gap: 6 }}>
                        <span className="muted" style={{ fontSize: 11.5 }}>
                          耗时 {fmtMs(it.duration_ms)} · {it.step_count} 步 · {fmtTime(it.created_at)}
                        </span>
                        <Button size="sm" kind="primary" onClick={() => void openDetail(it.task_id)}>
                          🔍 查看详细过程
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => void handleDelete(it.task_id)}>
                          删除
                        </Button>
                      </div>
                    </div>

                    <div style={{ fontSize: 13, fontWeight: 500, wordBreak: 'break-word' }}>
                      {it.title || '（无标题任务）'}
                    </div>

                    {it.last_step?.message && (
                      <div className="muted" style={{ fontSize: 12, wordBreak: 'break-word' }}>
                        最新阶段 [{it.last_step.stage}]：{it.last_step.message}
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
                        报错摘要：{it.error_detail}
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
            ? `🔍 任务详细过程 · ${PROVIDER_LABELS[detailTask.provider]?.label || detailTask.provider} (${TYPE_LABELS[detailTask.task_type] || detailTask.task_type})`
            : '🔍 任务详细过程'
        }
        onClose={() => setDetailOpen(false)}
      >
        {detailLoading ? (
          <div className="loading">正在加载任务详细过程…</div>
        ) : !detailTask ? (
          <Empty label="未找到任务详情" hint="该任务可能已被删除或无权查看" />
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
              {detailTask.model && <Badge tone="info">模型: {detailTask.model}</Badge>}
              {detailTask.http_status > 0 && (
                <Badge tone={detailTask.http_status < 400 ? 'ok' : 'bad'}>HTTP {detailTask.http_status}</Badge>
              )}
              <Badge tone="neutral">总耗时: {fmtMs(detailTask.duration_ms)}</Badge>
              {detailTask.upstream_task_id && (
                <Badge tone="neutral">上游任务: {detailTask.upstream_task_id}</Badge>
              )}
              <span className="muted" style={{ marginLeft: 'auto' }}>
                {fmtTime(detailTask.created_at)}
              </span>
            </div>

            <div style={{ fontSize: 13 }}>
              <strong>任务概要：</strong>
              {detailTask.title}
              <div className="muted" style={{ fontSize: 11.5, marginTop: 2 }}>
                接口：<Mono>{detailTask.endpoint}</Mono>
                {detailTask.username ? ` · 发起人：${detailTask.username}` : ''}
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
                  <strong style={{ color: 'var(--bad)' }}>❌ 失败 / 上游报错明细</strong>
                  <CopyButton text={detailTask.error_detail} label="复制报错" />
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
                <strong style={{ fontSize: 13 }}>⏱ 执行过程时间线（共 {detailTask.steps.length} 步）</strong>
                <Button size="sm" kind="ghost" onClick={() => void openDetail(detailTask.task_id)}>
                  刷新进度
                </Button>
              </div>
              {detailTask.steps.length === 0 ? (
                <div className="muted" style={{ fontSize: 12 }}>暂无阶段明细</div>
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
                          #{idx + 1} {st.stage}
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
                <strong style={{ fontSize: 13 }}>📦 响应结果与产物</strong>
                <div className="hstack" style={{ gap: 6 }}>
                  <Button size="sm" kind="ghost" onClick={() => setShowRawResp((v) => !v)}>
                    {showRawResp ? '收起原始 JSON' : '查看原始 JSON'}
                  </Button>
                  <CopyButton text={respText || prettyJson(detailTask.response_payload)} label="复制输出" />
                </div>
              </div>

              {respReasoning && (
                <details style={{ marginBottom: 8 }}>
                  <summary className="muted" style={{ cursor: 'pointer', fontSize: 12 }}>
                    💭 展开推理思考过程（{respReasoning.length} 字）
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
                <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 4 }}>
                  <div className="muted" style={{ fontSize: 12 }}>生成媒体地址（{respMediaUrls.length}）：</div>
                  {respMediaUrls.map((u, i) => (
                    <span key={i} style={{ fontSize: 11.5, wordBreak: 'break-all' }}>
                      <Mono>{u}</Mono>
                    </span>
                  ))}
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
                <strong style={{ fontSize: 13 }}>📥 请求参数（已自动脱敏）</strong>
                <div className="hstack" style={{ gap: 6 }}>
                  <Button size="sm" kind="ghost" onClick={() => setShowRawReq((v) => !v)}>
                    {showRawReq ? '收起参数' : '展开请求参数'}
                  </Button>
                  <CopyButton text={prettyJson(detailTask.request_payload)} label="复制参数" />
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
    </Stack>
  )
}
