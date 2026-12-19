import { useMemo, useState } from 'react'
import { api, assertOk, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import { safeExternalUrl } from '../lib/safeUrl'
import { toast } from './Toast'
import { Badge, Button, ErrorBox, fmtTime } from './ui'
import type { Tone } from './ui'
import { t, useLang } from '../i18n'

export interface PublishJobItem {
  job_id: string
  batch_id?: string
  platform?: string
  account_id?: string
  state?: string
  scheduled_at?: string
  drift_seconds?: number
  remote_url?: string
  last_error?: string
  updated_at?: number | string
  handoff_id?: string
}

export interface PublishHandoffItem {
  handoff_id: string
  platform?: string
  account_id?: string
  status?: string
  reason?: string
  screenshot_path?: string
  expires_at?: number | string
  remaining_s?: number
}

interface PublishJobsResp {
  ok?: boolean
  jobs?: PublishJobItem[]
  items?: PublishJobItem[]
}

interface PublishHandoffsResp {
  ok?: boolean
  handoffs?: PublishHandoffItem[]
  items?: PublishHandoffItem[]
}

interface ReconcileResp {
  ok?: boolean
  reconciled?: number
  count?: number
  items?: unknown[]
}

const TERMINAL_STATES = new Set(['published', 'failed', 'cancelled'])
const ACTIVE_STATES = new Set(['planned', 'running', 'submitting', 'awaiting_user', 'verifying', 'scheduled'])

function jobStateMeta(raw?: string): { label: string; tone: Tone } {
  const s = String(raw || '').trim().toLowerCase()
  if (s === 'published') return { label: t('maitian.jobs.state.published'), tone: 'ok' }
  if (s === 'scheduled') return { label: t('maitian.jobs.state.scheduled'), tone: 'info' }
  if (s === 'running' || s === 'submitting') return { label: t('maitian.jobs.state.running'), tone: 'info' }
  if (s === 'verifying') return { label: t('maitian.jobs.state.verifying'), tone: 'info' }
  if (s === 'awaiting_user') return { label: t('maitian.jobs.state.awaiting_user'), tone: 'warn' }
  if (s === 'failed') return { label: t('maitian.jobs.state.failed'), tone: 'bad' }
  if (s === 'cancelled') return { label: t('maitian.jobs.state.cancelled'), tone: 'neutral' }
  return { label: t('maitian.jobs.state.planned'), tone: 'neutral' }
}

export default function PublishJobsPanel(props: { activePlatform: string }) {
  useLang()
  const { user } = useAuth()
  const isLoggedIn = Boolean(user)
  const platKey = String(props.activePlatform || 'all').trim().toLowerCase() || 'all'
  const isAll = platKey === 'all'

  const [open, setOpen] = useState(false)
  const [busyKey, setBusyKey] = useState('')
  const [actionErr, setActionErr] = useState<unknown>(null)

  const jobsQ = useQuery(
    () => api.get<PublishJobsResp>('/api/publish/jobs', { platform: platKey, limit: 12 }),
    [user?.id, platKey],
    { intervalMs: 30000, enabled: isLoggedIn },
  )
  const handoffsQ = useQuery(
    () => api.get<PublishHandoffsResp>('/api/publish/handoffs', { platform: platKey }),
    [user?.id, platKey],
    { intervalMs: 30000, enabled: isLoggedIn },
  )

  const jobs = useMemo<PublishJobItem[]>(() => {
    const raw = Array.isArray(jobsQ.data?.jobs)
      ? jobsQ.data!.jobs
      : Array.isArray(jobsQ.data?.items)
        ? jobsQ.data!.items
        : []
    return raw.filter((it) => isAll || !it.platform || String(it.platform).trim().toLowerCase() === platKey)
  }, [jobsQ.data, isAll, platKey])

  const handoffs = useMemo<PublishHandoffItem[]>(() => {
    const raw = Array.isArray(handoffsQ.data?.handoffs)
      ? handoffsQ.data!.handoffs
      : Array.isArray(handoffsQ.data?.items)
        ? handoffsQ.data!.items
        : []
    return raw.filter((it) => isAll || !it.platform || String(it.platform).trim().toLowerCase() === platKey)
  }, [handoffsQ.data, isAll, platKey])

  const activeCount = useMemo(
    () => jobs.filter((j) => ACTIVE_STATES.has(String(j.state || '').toLowerCase())).length,
    [jobs],
  )
  const awaitingCount = useMemo(
    () => jobs.filter((j) => String(j.state || '').toLowerCase() === 'awaiting_user').length,
    [jobs],
  )
  const driftCount = useMemo(
    () => jobs.filter((j) => Math.abs(Number(j.drift_seconds || 0)) > 60).length,
    [jobs],
  )

  const reloadAll = () => {
    jobsQ.reload()
    handoffsQ.reload()
  }

  const runAction = async (key: string, fn: () => Promise<void>) => {
    setBusyKey(key)
    setActionErr(null)
    try {
      await fn()
      reloadAll()
    } catch (e) {
      setActionErr(e)
    } finally {
      setBusyKey('')
    }
  }

  const handleConfirm = (jobId: string) =>
    runAction(`confirm:${jobId}`, async () => {
      assertOk(await api.post(`/api/publish/jobs/${encodeURIComponent(jobId)}/confirm`, {}), t('maitian.jobs.op.confirm'))
      toast.success(t('maitian.jobs.toast.confirmed', { id: jobId }))
    })

  const handleCancel = (jobId: string) =>
    runAction(`cancel:${jobId}`, async () => {
      assertOk(await api.post(`/api/publish/jobs/${encodeURIComponent(jobId)}/cancel`, {}), t('maitian.jobs.op.cancel'))
      toast.info(t('maitian.jobs.toast.cancelled', { id: jobId }))
    })

  const handleReconcile = () =>
    runAction('reconcile', async () => {
      const r = assertOk(await api.post<ReconcileResp>('/api/publish/jobs/reconcile'), t('maitian.jobs.op.reconcile'))
      const n = r.reconciled ?? r.count ?? (Array.isArray(r.items) ? r.items.length : 0)
      toast.success(t('maitian.jobs.toast.reconciled', { n }))
    })

  const handleCloseHandoff = (handoffId: string) =>
    runAction(`handoff:${handoffId}`, async () => {
      assertOk(
        await api.post(`/api/publish/handoffs/${encodeURIComponent(handoffId)}/close`, undefined, { platform: platKey }),
        t('maitian.jobs.op.close_handoff'),
      )
      toast.success(t('maitian.jobs.toast.handoff_closed', { id: handoffId }))
    })

  const hasAlert = awaitingCount > 0 || handoffs.length > 0 || driftCount > 0

  return (
    <div
      style={{
        borderTop: '1px solid var(--line)',
        paddingTop: 10,
        display: 'flex',
        flexDirection: 'column',
        gap: 8,
      }}
    >
      <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
          <strong style={{ fontSize: 12.5 }}>{t('maitian.jobs.title')}</strong>
          {activeCount > 0 ? (
            <Badge tone="info">{t('maitian.jobs.badge_active', { n: activeCount })}</Badge>
          ) : (
            <Badge tone="neutral">{t('maitian.jobs.badge_recent', { n: jobs.length })}</Badge>
          )}
          {awaitingCount > 0 && <Badge tone="warn">{t('maitian.jobs.badge_awaiting', { n: awaitingCount })}</Badge>}
          {handoffs.length > 0 && <Badge tone="bad">{t('maitian.jobs.badge_handoffs', { n: handoffs.length })}</Badge>}
          {driftCount > 0 && <Badge tone="warn">{t('maitian.jobs.badge_drift', { n: driftCount })}</Badge>}
        </div>
        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
          {open && (
            <>
              <Button size="sm" kind="default" busy={busyKey === 'reconcile'} onClick={() => void handleReconcile()}>
                {t('maitian.jobs.btn_reconcile')}
              </Button>
              <Button size="sm" kind="ghost" onClick={reloadAll}>{t('maitian.jobs.btn_refresh')}</Button>
            </>
          )}
          <Button size="sm" kind={hasAlert && !open ? 'default' : 'ghost'} onClick={() => setOpen((v) => !v)}>
            {open ? t('maitian.jobs.btn_collapse') : t('maitian.jobs.btn_expand')}
          </Button>
        </div>
      </div>

      {open && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {jobsQ.error && <ErrorBox error={jobsQ.error} />}
          {handoffsQ.error && <ErrorBox error={handoffsQ.error} />}
          {actionErr ? <ErrorBox error={actionErr} /> : null}
          {handoffs.length > 0 && (
            <div
              style={{
                padding: '8px 10px',
                borderRadius: 8,
                border: '1px solid color-mix(in srgb, var(--warn, #f59e0b) 42%, var(--line))',
                background: 'color-mix(in srgb, var(--warn, #f59e0b) 8%, var(--bg2))',
                display: 'flex',
                flexDirection: 'column',
                gap: 6,
                fontSize: 12,
              }}
            >
              <strong>{t('maitian.jobs.handoffs_title', { n: handoffs.length })}</strong>
              {handoffs.map((h) => (
                <div key={h.handoff_id} className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                  <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                    <Badge tone="warn">{h.status || 'awaiting_user'}</Badge>
                    {isAll && h.platform && <Badge tone="neutral">{h.platform}</Badge>}
                    <span className="mono">{h.handoff_id}</span>
                    {h.account_id && <span className="muted">{t('maitian.jobs.account', { id: h.account_id })}</span>}
                    {h.reason && <span>· {h.reason}</span>}
                    {h.screenshot_path && <Badge tone="neutral">{t('maitian.jobs.has_screenshot')}</Badge>}
                    {h.expires_at ? <span className="muted">{t('maitian.jobs.expires', { time: fmtTime(h.expires_at) })}</span> : null}
                  </div>
                  <Button size="sm" kind="ghost" busy={busyKey === `handoff:${h.handoff_id}`} onClick={() => void handleCloseHandoff(h.handoff_id)}>
                    {t('maitian.jobs.btn_close_handoff')}
                  </Button>
                </div>
              ))}
            </div>
          )}

          {jobs.length > 0 ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {jobs.map((job) => {
                const st = String(job.state || 'planned').toLowerCase()
                const meta = jobStateMeta(st)
                const drift = Number(job.drift_seconds || 0)
                const hasDrift = Math.abs(drift) > 60
                const safeLink = safeExternalUrl(job.remote_url)
                const canConfirm = st === 'awaiting_user'
                const canCancel = !TERMINAL_STATES.has(st)
                return (
                  <div
                    key={job.job_id}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 8,
                      flexWrap: 'wrap',
                      padding: '7px 9px',
                      borderRadius: 8,
                      border: '1px solid var(--line)',
                      background: 'var(--bg2)',
                      fontSize: 12,
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', minWidth: 0, flex: '1 1 240px' }}>
                      <Badge tone={meta.tone}>{meta.label}</Badge>
                      {isAll && job.platform && <Badge tone="neutral">{job.platform}</Badge>}
                      <span className="mono" style={{ fontWeight: 600 }}>{job.job_id}</span>
                      {job.account_id && <span className="muted">{t('maitian.jobs.account', { id: job.account_id })}</span>}
                      {job.scheduled_at && <span className="muted">{t('maitian.jobs.scheduled', { time: job.scheduled_at })}</span>}
                      {hasDrift && <Badge tone="bad">{t('maitian.jobs.drift_badge', { val: drift > 0 ? `+${drift}` : String(drift) })}</Badge>}
                      {job.updated_at ? <span className="muted">{t('maitian.jobs.updated', { time: fmtTime(job.updated_at) })}</span> : null}
                      {job.last_error && <span style={{ color: 'var(--bad, #ef4444)' }}>· {job.last_error}</span>}
                    </div>
                    <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                      {safeLink && (
                        <a href={safeLink} target="_blank" rel="noreferrer" style={{ fontSize: 11.5, color: 'var(--accent, #6366f1)' }}>
                          {t('maitian.jobs.remote_link')}
                        </a>
                      )}
                      {canConfirm && (
                        <Button size="sm" kind="primary" busy={busyKey === `confirm:${job.job_id}`} onClick={() => void handleConfirm(job.job_id)}>
                          {t('maitian.jobs.btn_confirm')}
                        </Button>
                      )}
                      {canCancel && (
                        <Button size="sm" kind="ghost" busy={busyKey === `cancel:${job.job_id}`} onClick={() => void handleCancel(job.job_id)}>
                          {t('maitian.jobs.btn_cancel')}
                        </Button>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          ) : (
            <div className="muted hint">
              {jobsQ.loading ? t('maitian.jobs.loading') : t('maitian.jobs.empty')}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
