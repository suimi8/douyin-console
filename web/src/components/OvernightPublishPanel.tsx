import React, { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { useLang } from '../i18n'
import { tNO } from '../i18n/notifyOvernight'
import { HelpTipPopover } from './HelpTip'

export interface OvernightRule {
  account_id: string
  daily_quota: number
  window_start_hhmm: string
  window_end_hhmm: string
  min_interval_min: number
  rollover_enabled: boolean
}

export interface OvernightQueueItem {
  id: string
  account_id: string
  platform: string
  title: string
  content: string
  media_path: string
  goods_id: string
  scheduled_at: string
  status: string
  attempts: number
  last_error: string
}

export interface BatchReportSummary {
  days: number
  total: number
  done: number
  queued: number
  rolled_over: number
  running: number
  need_verify: number
  failed: number
  success_rate: number
  by_account: Array<{
    account_id: string
    total: number
    done: number
    queued: number
    rolled_over: number
    need_verify: number
    failed: number
    success_rate: number
  }>
}

export const OvernightPublishPanel: React.FC<{ defaultAccountId?: string }> = ({ defaultAccountId = '' }) => {
  const [lang] = useLang()
  const tr = (k: string) => tNO(lang, k)

  const [rules, setRules] = useState<OvernightRule[]>([])
  const [queue, setQueue] = useState<OvernightQueueItem[]>([])
  const [report, setReport] = useState<BatchReportSummary | null>(null)
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)

  const [ruleAcc, setRuleAcc] = useState(defaultAccountId)
  const [dailyQuota, setDailyQuota] = useState(5)
  const [winStart, setWinStart] = useState('09:00')
  const [winEnd, setWinEnd] = useState('22:00')
  const [minInterval, setMinInterval] = useState(30)
  const [rolloverEnabled, setRolloverEnabled] = useState(true)

  const [qAcc, setQAcc] = useState(defaultAccountId)
  const [qPlatform, setQPlatform] = useState('douyin')
  const [qTitle, setQTitle] = useState('')
  const [qContent, setQContent] = useState('')
  const [qMedia, setQMedia] = useState('')
  const [qGoods, setQGoods] = useState('')

  const loadAll = useCallback(async () => {
    try {
      const [rRes, qRes, repRes] = await Promise.all([
        api.get<{ ok: boolean; items: OvernightRule[] }>('/api/publish/overnight/rules'),
        api.get<{ ok: boolean; items: OvernightQueueItem[] }>('/api/publish/overnight/queue'),
        api.get<{ ok: boolean; report: BatchReportSummary }>('/api/publish/batch_report', { days: 7 }),
      ])
      setRules(Array.isArray(rRes?.items) ? rRes.items : [])
      setQueue(Array.isArray(qRes?.items) ? qRes.items : [])
      setReport(repRes?.report ?? null)
    } catch (err: any) {
      setMsg(String(err?.message || err))
    }
  }, [])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  const handleSaveRule = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setMsg('')
    try {
      await api.post('/api/publish/overnight/rules', {
        account_id: ruleAcc.trim(),
        daily_quota: Number(dailyQuota),
        window_start_hhmm: winStart.trim(),
        window_end_hhmm: winEnd.trim(),
        min_interval_min: Number(minInterval),
        rollover_enabled: rolloverEnabled,
      })
      setMsg('OK')
      await loadAll()
    } catch (err: any) {
      setMsg(String(err?.message || err))
    } finally {
      setBusy(false)
    }
  }

  const handleEnqueue = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setMsg('')
    try {
      await api.post('/api/publish/overnight/queue', {
        account_id: qAcc.trim(),
        platform: qPlatform.trim() || 'douyin',
        title: qTitle.trim(),
        content: qContent.trim(),
        media_path: qMedia.trim(),
        goods_id: qGoods.trim(),
      })
      setQTitle('')
      setQContent('')
      setQMedia('')
      setQGoods('')
      setMsg('OK')
      await loadAll()
    } catch (err: any) {
      setMsg(String(err?.message || err))
    } finally {
      setBusy(false)
    }
  }

  const handleRollover = async () => {
    setBusy(true)
    setMsg('')
    try {
      const res = await api.post<{ ok: boolean; rolled_over_count: number }>('/api/publish/overnight/rollover', {})
      setMsg(`Rolled over: ${res?.rolled_over_count ?? 0}`)
      await loadAll()
    } catch (err: any) {
      setMsg(String(err?.message || err))
    } finally {
      setBusy(false)
    }
  }

  const handleDeleteItem = async (id: string) => {
    setBusy(true)
    try {
      await api.del(`/api/publish/overnight/queue/${id}`)
      await loadAll()
    } catch (err: any) {
      setMsg(String(err?.message || err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
        <h2 style={{ margin: 0, display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 18 }}>
          <span>{tr('overnight.panelTitle')}</span>
          <HelpTipPopover
            size="md"
            title={tr('overnight.help.panelTitle')}
            items={[
              tr('overnight.help.panelWhat'),
              tr('overnight.help.panelHow'),
              tr('overnight.help.panelPre'),
              tr('overnight.help.panelNote'),
            ]}
          />
        </h2>
        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" disabled={busy} onClick={() => void handleRollover()}>
            {tr('overnight.rolloverBtn')}
          </button>
          <button type="button" disabled={busy} onClick={() => void loadAll()}>
            {tr('overnight.refreshBtn')}
          </button>
        </div>
      </div>

      {msg && <div style={{ fontSize: 12, opacity: 0.9 }}>{msg}</div>}

      <section style={{ border: '1px solid rgba(148,163,184,0.25)', borderRadius: 10, padding: 14 }}>
        <h3 style={{ margin: '0 0 10px', display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 15 }}>
          <span>{tr('overnight.rulesTitle')}</span>
          <HelpTipPopover
            size="sm"
            title={tr('overnight.help.rulesTitle')}
            items={[
              tr('overnight.help.rulesWhat'),
              tr('overnight.help.rulesHow'),
              tr('overnight.help.rulesPre'),
              tr('overnight.help.rulesNote'),
            ]}
          />
        </h3>
        <form onSubmit={(e) => void handleSaveRule(e)} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 8 }}>
          <input required placeholder={tr('overnight.accountId')} value={ruleAcc} onChange={(e) => setRuleAcc(e.target.value)} />
          <input type="number" min={1} max={200} value={dailyQuota} onChange={(e) => setDailyQuota(Number(e.target.value))} title={tr('overnight.dailyQuota')} />
          <input value={winStart} onChange={(e) => setWinStart(e.target.value)} placeholder="09:00" title={tr('overnight.windowStart')} />
          <input value={winEnd} onChange={(e) => setWinEnd(e.target.value)} placeholder="22:00" title={tr('overnight.windowEnd')} />
          <input type="number" min={1} max={1440} value={minInterval} onChange={(e) => setMinInterval(Number(e.target.value))} title={tr('overnight.minInterval')} />
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12 }}>
            <input type="checkbox" checked={rolloverEnabled} onChange={(e) => setRolloverEnabled(e.target.checked)} />
            <span>{tr('overnight.rolloverEnabled')}</span>
          </label>
          <button type="submit" disabled={busy}>{tr('overnight.saveRule')}</button>
        </form>
        {rules.length === 0 ? (
          <div style={{ marginTop: 8, fontSize: 12, opacity: 0.75 }}>{tr('overnight.emptyRules')}</div>
        ) : (
          <ul style={{ margin: '10px 0 0', paddingLeft: 18, fontSize: 12 }}>
            {rules.map((r) => (
              <li key={r.account_id}>
                <strong>{r.account_id}</strong>: {r.daily_quota}/day · {r.window_start_hhmm}-{r.window_end_hhmm} · {r.min_interval_min}m · {r.rollover_enabled ? 'rollover ON' : 'rollover OFF'}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section style={{ border: '1px solid rgba(148,163,184,0.25)', borderRadius: 10, padding: 14 }}>
        <h3 style={{ margin: '0 0 10px', display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 15 }}>
          <span>{tr('overnight.queueTitle')}</span>
          <HelpTipPopover
            size="sm"
            title={tr('overnight.help.queueTitle')}
            items={[
              tr('overnight.help.queueWhat'),
              tr('overnight.help.queueHow'),
              tr('overnight.help.queuePre'),
              tr('overnight.help.queueNote'),
            ]}
          />
        </h3>
        <form onSubmit={(e) => void handleEnqueue(e)} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 8, marginBottom: 10 }}>
          <input required placeholder={tr('overnight.accountId')} value={qAcc} onChange={(e) => setQAcc(e.target.value)} />
          <input placeholder={tr('overnight.platform')} value={qPlatform} onChange={(e) => setQPlatform(e.target.value)} />
          <input placeholder={tr('overnight.title')} value={qTitle} onChange={(e) => setQTitle(e.target.value)} />
          <input placeholder={tr('overnight.content')} value={qContent} onChange={(e) => setQContent(e.target.value)} />
          <input placeholder={tr('overnight.mediaPath')} value={qMedia} onChange={(e) => setQMedia(e.target.value)} />
          <input placeholder={tr('overnight.goodsId')} value={qGoods} onChange={(e) => setQGoods(e.target.value)} />
          <button type="submit" disabled={busy}>{tr('overnight.enqueueBtn')}</button>
        </form>
        {queue.length === 0 ? (
          <div style={{ fontSize: 12, opacity: 0.75 }}>{tr('overnight.emptyQueue')}</div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', fontSize: 12, borderCollapse: 'collapse' }}>
              <thead>
                <tr>
                  <th align="left">{tr('overnight.accountId')}</th>
                  <th align="left">{tr('overnight.title')}</th>
                  <th align="left">{tr('overnight.scheduledAt')}</th>
                  <th align="left">{tr('overnight.status')}</th>
                  <th align="left">{tr('overnight.actions')}</th>
                </tr>
              </thead>
              <tbody>
                {queue.map((item) => (
                  <tr key={item.id}>
                    <td>{item.account_id}</td>
                    <td>{item.title || item.id}</td>
                    <td>{item.scheduled_at}</td>
                    <td>{item.status}</td>
                    <td>
                      <button type="button" disabled={busy} onClick={() => void handleDeleteItem(item.id)}>
                        {tr('overnight.delete')}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section style={{ border: '1px solid rgba(148,163,184,0.25)', borderRadius: 10, padding: 14 }}>
        <h3 style={{ margin: '0 0 10px', display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 15 }}>
          <span>{tr('overnight.reportTitle')}</span>
          <HelpTipPopover
            size="sm"
            title={tr('overnight.help.reportTitle')}
            items={[
              tr('overnight.help.reportWhat'),
              tr('overnight.help.reportHow'),
              tr('overnight.help.reportPre'),
              tr('overnight.help.reportNote'),
            ]}
          />
        </h3>
        {!report || report.total === 0 ? (
          <div style={{ fontSize: 12, opacity: 0.75 }}>{tr('overnight.emptyReport')}</div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, fontSize: 12 }}>
              <span>{tr('overnight.kpi.total')}: <strong>{report.total}</strong></span>
              <span>{tr('overnight.kpi.done')}: <strong>{report.done}</strong></span>
              <span>{tr('overnight.kpi.queued')}: <strong>{report.queued}</strong></span>
              <span>{tr('overnight.kpi.rolledOver')}: <strong>{report.rolled_over}</strong></span>
              <span>{tr('overnight.kpi.needVerify')}: <strong>{report.need_verify}</strong></span>
              <span>{tr('overnight.kpi.failed')}: <strong>{report.failed}</strong></span>
              <span>{tr('overnight.kpi.successRate')}: <strong>{report.success_rate}%</strong></span>
            </div>
          </div>
        )}
      </section>
    </div>
  )
}

export default OvernightPublishPanel
