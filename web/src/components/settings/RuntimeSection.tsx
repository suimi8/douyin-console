// 运行时状态: 调度器 / 队列 / 限流 / HTTP 连接池 / 库大小。
// 四个端点各自独立, 任何一个挂了都不该让整块变红, 所以错误逐个隔离。

import { ApiError, api, useQuery } from '../../api'
import { t, useLang } from '../../i18n'
import { Badge, Button, Card, ErrorBox, Mono, Row, StatTile, Table, fmtNum } from '../ui'
import { settingOptionLabel } from './shared'
import type { Dict } from './shared'

interface Probe<T> {
  data: T | null
  error: ApiError | null
}

/** 四个运行时端点各自兜住错误: 一个挂了不影响其它三块显示。 */
async function probe<T>(fn: () => Promise<T>): Promise<Probe<T>> {
  try {
    return { data: await fn(), error: null }
  } catch (e) {
    return { data: null, error: e instanceof ApiError ? e : new ApiError(0, String(e)) }
  }
}

interface RuntimeStatusResp {
  supervisor?: {
    tasks_total?: number
    by_state?: Dict
    unhealthy?: string[]
    tasks?: Dict[]
    settings_revision?: number
  }
  settings?: { revision?: number; loaded_at?: number; danger_flags?: Dict }
  http?: Dict
  store?: { path?: string; disk_bytes?: number; counts?: Dict; last_error?: string | null }
}

interface QueueResp {
  size?: number
  maxsize?: number
  overflow?: string
  dropped?: number
  pushed?: number
}

type LimitersResp = Record<string, { qps?: number; tokens?: number; granted?: number; waited_s?: number }>

function num(v: unknown): number {
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? n : 0
}

const TASK_STATE_LABEL: Record<string, string> = {
  running: 'pageUi.runtime.state.running',
  error: 'pageUi.runtime.state.error',
  starting: 'pageUi.runtime.state.starting',
  stopped: 'pageUi.runtime.state.stopped',
  idle: 'pageUi.runtime.state.idle',
}

export function RuntimeSection() {
  useLang()
  const q = useQuery<{
    status: Probe<RuntimeStatusResp>
    queue: Probe<QueueResp>
    limiters: Probe<LimitersResp>
    http: Probe<Dict>
  }>(
    () =>
      Promise.all([
        probe(() => api.get<RuntimeStatusResp>('/api/runtime/status')),
        probe(() => api.get<QueueResp>('/api/runtime/queue')),
        probe(() => api.get<LimitersResp>('/api/runtime/limiters')),
        probe(() => api.get<Dict>('/api/runtime/http')),
      ]).then(([status, queue, limiters, http]) => ({ status, queue, limiters, http })),
    [],
    { intervalMs: 8000 },
  )

  return (
    <Card
      title={t('rtm.title')}
      subtitle={t('liveStd.k0030')}
      actions={
        <Button size="sm" kind="ghost" busy={q.loading} onClick={q.reload}>
          {t('common.refresh')}
        </Button>
      }
    >
      {q.error ? (
        <ErrorBox error={q.error} onRetry={q.reload} />
      ) : !q.data ? (
        <div className="state muted">{t('common.loading')}</div>
      ) : (
        <>
          {/* 队列 */}
          {q.data.queue.error ? (
            <ErrorBox error={q.data.queue.error} onRetry={q.reload} />
          ) : (
            q.data.queue.data && (
              <Row gap={10}>
                <StatTile
                  label={t('rtm.queueDepth')}
                  value={`${q.data.queue.data.size ?? 0} / ${q.data.queue.data.maxsize ?? 0}`}
                  hint={`${t('rtm.overflowPolicy')} ${settingOptionLabel('scheduler.queue_overflow', q.data.queue.data.overflow ?? '—')}`}
                />
                <StatTile label={t('rtm.pushed')} value={fmtNum(q.data.queue.data.pushed ?? 0)} />
                <StatTile
                  label={t('rtm.dropped')}
                  value={fmtNum(q.data.queue.data.dropped ?? 0)}
                  hint={
                    q.data.queue.data.dropped
                      ? t('rtm.droppedHint')
                      : t('rtm.noDropped')
                  }
                />
              </Row>
            )
          )}

          {/* 限流 */}
          <div style={{ marginTop: 12 }}>
            <strong style={{ fontSize: 13 }}>{t('rtm.limiters')}</strong>
            {q.data.limiters.error ? (
              <ErrorBox error={q.data.limiters.error} onRetry={q.reload} />
            ) : (
              <Table<{ name: string; v: LimitersResp[string] }>
                rows={(q.data.limiters.data
                  ? Object.entries(q.data.limiters.data).map(([k, v]) => ({
                      name: k,
                      v,
                    }))
                  : []
                )}
                rowKey={(r) => r.name}
                empty={<div className="muted hint">{t('rtm.noLimiters')}</div>}
                columns={[
                  { key: 'name', label: t('rtm.key'), render: (r) => <Mono>{r.name}</Mono> },
                  { key: 'qps', label: t('pageUi.runtime.qps'), render: (r) => String(r.v?.qps ?? '—') },
                  { key: 'tokens', label: t('pageUi.runtime.tokens'), render: (r) => String(r.v?.tokens ?? '—') },
                  { key: 'granted', label: t('rtm.granted'), render: (r) => fmtNum(r.v?.granted ?? 0) },
                  {
                    key: 'waited',
                    label: t('rtm.waited'),
                    render: (r) => `${String(r.v?.waited_s ?? 0)} s`,
                  },
                ]}
              />
            )}
          </div>

          {/* HTTP 池 */}
          <div style={{ marginTop: 12 }}>
            <strong style={{ fontSize: 13 }}>{t('rtm.httpPool')}</strong>
            {q.data.http.error ? (
              <ErrorBox error={q.data.http.error} onRetry={q.reload} />
            ) : (
              <Row gap={10}>
                <StatTile label={t('rtm.requests')} value={fmtNum(num(q.data.http.data?.requests))} />
                <StatTile
                  label={t('rtm.okRate')}
                  value={`${((num(q.data.http.data?.ok_rate)) * 100).toFixed(1)}%`}
                />
                <StatTile label={t('rtm.avgLatency')} value={`${String(q.data.http.data?.avg_ms ?? '—')} ms`} />
                <StatTile label={t('rtm.maxLatency')} value={`${String(q.data.http.data?.max_ms ?? '—')} ms`} />
                <StatTile label={t('rtm.httpError')} value={fmtNum(num(q.data.http.data?.http_error))} />
                <StatTile label={t('common.retry')} value={fmtNum(num(q.data.http.data?.retries))} />
                <StatTile label={t('rtm.maxConcurrent')} value={String(q.data.http.data?.max_concurrent ?? '—')} />
              </Row>
            )}
          </div>

          {/* 任务 / 存储 */}
          <div style={{ marginTop: 12 }}>
            <strong style={{ fontSize: 13 }}>{t('rtm.bgTasks')}</strong>
            {q.data.status.error ? (
              <ErrorBox error={q.data.status.error} onRetry={q.reload} />
            ) : (
              <>
                <Row gap={10}>
                  <StatTile label={t('rtm.tasksTotal')} value={q.data.status.data?.supervisor?.tasks_total ?? 0} />
                  <StatTile
                    label={t('rtm.unhealthy')}
                    value={(q.data.status.data?.supervisor?.unhealthy ?? []).length}
                    hint={
                      (q.data.status.data?.supervisor?.unhealthy ?? []).join(', ') ||
                      t('rtm.allHealthy')
                    }
                  />
                  <StatTile
                    label={t('rtm.revision')}
                    value={q.data.status.data?.supervisor?.settings_revision ?? '—'}
                  />
                </Row>
                <Table<Dict>
                  rows={q.data.status.data?.supervisor?.tasks ?? []}
                  rowKey={(r, i) => `${String(r.name)}-${i}`}
                  empty={<div className="muted hint">{t('common.empty')}</div>}
                  columns={[
                    { key: 'name', label: t('rtm.task'), render: (r) => <Mono>{String(r.name)}</Mono> },
                    {
                      key: 'state',
                      label: t('liveStd.k0029'),
                      width: 110,
                      render: (r) => {
                        const s = String(r.state)
                        return (
                          <Badge tone={s === 'running' ? 'ok' : s === 'error' ? 'bad' : 'neutral'}>
                            {TASK_STATE_LABEL[s] ? t(TASK_STATE_LABEL[s]) : s}
                          </Badge>
                        )
                      },
                    },
                    { key: 'restarts', label: t('liveStd.k0028'), width: 70, render: (r) => String(r.restarts ?? 0) },
                    {
                      key: 'uptime',
                      label: t('liveStd.k0027'),
                      width: 100,
                      render: (r) => `${String(r.uptime_s ?? '—')} s`,
                    },
                    {
                      key: 'err',
                      label: t('liveStd.k0026'),
                      render: (r) => <span className="muted">{String(r.last_error ?? '')}</span>,
                    },
                  ]}
                />
                <div className="muted hint" style={{ marginTop: 8 }}>
                  {t('liveStd.k0025')} <Mono>{q.data.status.data?.store?.path ?? '—'}</Mono> ·{' '}
                  {fmtNum(q.data.status.data?.store?.disk_bytes ?? 0)} {t('liveStd.k0024')}{' '}
                  {Object.entries(q.data.status.data?.store?.counts ?? {})
                    .map(([k, v]) => `${k}=${String(v)}`)
                    .join(' ')}
                  {q.data.status.data?.store?.last_error
                    ? t('liveStd.k0023', { v0: q.data.status.data.store.last_error })
                    : ''}
                </div>
              </>
            )}
          </div>
        </>
      )}
    </Card>
  )
}
