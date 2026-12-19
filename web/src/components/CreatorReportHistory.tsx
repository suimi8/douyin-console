import { useState } from 'react'
import { api, assertOk, useAction, useQuery } from '../api'
import { t, useLang } from '../i18n'
import { Button, Empty, ErrorBox, Loading, Stack } from './ui'

type Entry = { report_id: string; created_at_ms: number; sec_uid?: string }
type Report = { overview?: { summary?: string }; sections?: { verdict?: string } }
type Replay = {
  analysis_id: string
  original_report_id: string
  report: Report
  diff: { metric_changes: unknown[]; conclusion_changes: unknown[] }
}

function summary(report: Report | null) {
  const text = report?.overview?.summary ?? report?.sections?.verdict
  return typeof text === 'string' && text ? text : t('crai.overview.none')
}

function RecentReports() {
  const [selected, setSelected] = useState('')
  const list = useQuery(async () => assertOk(await api.get<{ history: { items: Entry[] } }>(
    '/api/creator/ai/history', { scope: 'creator', page_size: 10 },
  )).history.items, [])
  const view = useAction(async (id: string) => assertOk(await api.get<{ record: { report: Report } }>(
    `/api/creator/ai/history/${encodeURIComponent(id)}`,
  )).record.report)
  const replay = useAction(async (id: string) => assertOk(await api.post<Replay>(
    '/api/creator/ai/replay', { report_id: id, use_llm: false },
  )))
  const result = replay.result
  const error = list.error ?? view.error ?? replay.error
  return (
    <Stack>
      <p className="muted hint">{t('crai.history.note')}</p>
      {error && <ErrorBox error={error} />}
      {(list.loading || view.busy) && <Loading />}
      {list.data?.length === 0 && <Empty label={t('crai.history.empty')} />}
      {list.data?.map(item => (
        <div key={item.report_id} style={{ overflowWrap: 'anywhere' }}>
          <button type="button" className="btn btn-secondary btn-sm" style={{ maxWidth: '100%', whiteSpace: 'normal' }}
            disabled={view.busy || replay.busy} aria-expanded={selected === item.report_id}
            onClick={() => {
              view.clear()
              replay.clear()
              const id = selected === item.report_id ? '' : item.report_id
              setSelected(id)
              if (id) void view.run(id)
            }}>
            {new Date(item.created_at_ms).toLocaleString()} · {item.sec_uid || item.report_id}
          </button>
          {selected === item.report_id && view.result && (
            <div>
              <p>{summary(view.result)}</p>
              <Button size="sm" busy={replay.busy} disabled={!!result} onClick={() => void replay.run(selected)}>
                {t('crai.history.replay')}
              </Button>
              {result && result.original_report_id === selected && (
                <div role="status">
                  <p>{t('crai.analysis', { id: result.analysis_id })}</p>
                  <p>{summary(result.report)}</p>
                  <p>{t('crai.history.changes', { n: result.diff.metric_changes.length, m: result.diff.conclusion_changes.length })}</p>
                </div>
              )}
            </div>
          )}
        </div>
      ))}
    </Stack>
  )
}

export default function CreatorReportHistory() {
  useLang()
  const [open, setOpen] = useState(false)
  return (
    <details className="card" style={{ padding: '12px 16px' }} onToggle={event => setOpen(event.currentTarget.open)}>
      <summary style={{ cursor: 'pointer' }}>{t('crai.history')}</summary>
      {open && <RecentReports />}
    </details>
  )
}
