import { useEffect, useMemo, useState } from 'react'
import { api, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import { safeExternalUrl } from '../lib/safeUrl'
import { Badge, Button, Card, Stack } from './ui'
import type { Tone } from './ui'
import { HelpTipPopover } from './HelpTip'
import PublishJobsPanel from './PublishJobsPanel'
import { t, useLang } from '../i18n'

export interface InsightSummaryItem {
  id: string
  tone?: string
  title: string
  detail?: string
  metric_badge?: string
  action_route?: string
}

interface InsightsSummaryResp {
  ok?: boolean
  platform?: string
  insights?: InsightSummaryItem[]
}

export interface CalendarScheduleItem {
  item_key: string
  platform?: string
  account_id?: string
  title?: string
  status?: string
  time_str?: string
  publish_type?: string
  share_link?: string
  error?: string
}

export interface CalendarDayCell {
  date: string
  weekday?: string
  is_today?: boolean
  conflict?: boolean
  items?: CalendarScheduleItem[]
}

interface InsightsCalendarResp {
  ok?: boolean
  platform?: string
  range?: { start_date?: string; end_date?: string; today?: string }
  summary?: {
    total?: number
    published?: number
    scheduled?: number
    failed?: number
    draft?: number
    conflict_days?: number
  }
  days?: CalendarDayCell[]
}

function mapTone(raw?: string): Tone {
  const v = String(raw || '').toLowerCase()
  if (v === 'ok' || v === 'success') return 'ok'
  if (v === 'warn' || v === 'warning') return 'warn'
  if (v === 'bad' || v === 'error' || v === 'danger') return 'bad'
  if (v === 'info') return 'info'
  return 'neutral'
}

function toneAccent(tone: Tone): { border: string; bg: string; icon: string } {
  if (tone === 'ok') {
    return {
      border: 'color-mix(in srgb, var(--ok, #10b981) 36%, var(--line))',
      bg: 'color-mix(in srgb, var(--ok, #10b981) 7%, var(--bg2))',
      icon: '✅',
    }
  }
  if (tone === 'warn') {
    return {
      border: 'color-mix(in srgb, var(--warn, #f59e0b) 40%, var(--line))',
      bg: 'color-mix(in srgb, var(--warn, #f59e0b) 8%, var(--bg2))',
      icon: '⚡',
    }
  }
  if (tone === 'bad') {
    return {
      border: 'color-mix(in srgb, var(--bad, #ef4444) 40%, var(--line))',
      bg: 'color-mix(in srgb, var(--bad, #ef4444) 7%, var(--bg2))',
      icon: '🚨',
    }
  }
  return {
    border: 'color-mix(in srgb, var(--accent, #6366f1) 34%, var(--line))',
    bg: 'color-mix(in srgb, var(--accent, #6366f1) 6%, var(--bg2))',
    icon: '💡',
  }
}

function statusMeta(raw?: string): { label: string; tone: Tone; dot: string } {
  const s = String(raw || '').toLowerCase()
  if (s === 'published' || s === 'ok' || s === 'success' || s === 'done') {
    return { label: t('maitian.cal.status.published'), tone: 'ok', dot: '#10b981' }
  }
  if (s === 'scheduled' || s === 'pending' || s === 'queued') {
    return { label: t('maitian.cal.status.scheduled'), tone: 'info', dot: '#3b82f6' }
  }
  if (s === 'failed' || s === 'error') {
    return { label: t('maitian.cal.status.failed'), tone: 'bad', dot: '#ef4444' }
  }
  return { label: t('maitian.cal.status.draft'), tone: 'neutral', dot: '#94a3b8' }
}

export default function InsightsCalendarPanel(props: {
  activePlatform: string
  onNavigate?: (route: string) => void
}) {
  useLang()
  const { activePlatform, onNavigate } = props
  const { user } = useAuth()
  const isLoggedIn = Boolean(user)
  const platKey = String(activePlatform || 'all').trim().toLowerCase() || 'all'
  const isAll = platKey === 'all'

  const [calendarOpen, setCalendarOpen] = useState(true)
  const [selectedDate, setSelectedDate] = useState<string>('')

  const summaryQ = useQuery(
    () => api.get<InsightsSummaryResp>('/api/insights/summary', { platform: platKey }),
    [user?.id, platKey],
    { intervalMs: 60000, enabled: isLoggedIn },
  )
  const calendarQ = useQuery(
    () =>
      api.get<InsightsCalendarResp>('/api/insights/calendar', {
        platform: platKey,
        days_back: 7,
        days_forward: 14,
      }),
    [user?.id, platKey],
    { intervalMs: 60000, enabled: isLoggedIn },
  )

  const insights = useMemo(
    () => (Array.isArray(summaryQ.data?.insights) ? summaryQ.data!.insights.slice(0, 4) : []),
    [summaryQ.data],
  )

  const days = useMemo<CalendarDayCell[]>(() => {
    const raw = Array.isArray(calendarQ.data?.days) ? calendarQ.data!.days : []
    return raw.map((d) => {
      const items = (Array.isArray(d.items) ? d.items : []).filter((it) => {
        if (isAll) return true
        const p = String(it.platform || '').trim().toLowerCase()
        return !p || p === platKey
      })
      return { ...d, items }
    })
  }, [calendarQ.data, isAll, platKey])

  useEffect(() => {
    setSelectedDate('')
  }, [platKey])

  // 默认高亮今天（若有排期），否则不强占详情条空间
  const activeDay = useMemo(() => {
    if (selectedDate) return days.find((d) => d.date === selectedDate) ?? null
    const todayWithItems = days.find((d) => d.is_today && (d.items?.length ?? 0) > 0)
    return todayWithItems ?? null
  }, [days, selectedDate])

  const calSum = calendarQ.data?.summary
  const anyLoading = (summaryQ.loading && !summaryQ.data) || (calendarQ.loading && !calendarQ.data)

  const handleActionClick = (route?: string) => {
    const safe = safeExternalUrl(route)
    if (!safe || !onNavigate) return
    if (safe.startsWith('/')) onNavigate(safe)
  }

  return (
    <Card
      title={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          <span>{t('maitian.cal.title')}</span>
          <Badge tone="info">{isAll ? t('maitian.funnel.scope_all') : t('maitian.funnel.scope_plat')}</Badge>
          <HelpTipPopover
            size="sm"
            title={t('maitian.cal.help_title')}
            content={t('maitian.cal.help_content')}
          />
        </span>
      }
      actions={
        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
          <Button
            size="sm"
            kind="ghost"
            onClick={() => {
              summaryQ.reload()
              calendarQ.reload()
            }}
          >
            {t('maitian.funnel.btn_refresh')}
          </Button>
          <Button size="sm" kind="ghost" onClick={() => setCalendarOpen((v) => !v)}>
            {calendarOpen ? t('maitian.cal.btn_collapse') : t('maitian.cal.btn_expand')}
          </Button>
        </div>
      }
    >
      <Stack gap={12}>
        {/* 上半部：2-4 条彩色自动结论卡片 */}
        {insights.length > 0 ? (
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
              gap: 10,
            }}
          >
            {insights.map((it) => {
              const tone = mapTone(it.tone)
              const acc = toneAccent(tone)
              const clickable = Boolean(it.action_route && onNavigate && safeExternalUrl(it.action_route)?.startsWith('/'))
              return (
                <div
                  key={it.id || it.title}
                  role={clickable ? 'button' : undefined}
                  tabIndex={clickable ? 0 : undefined}
                  onClick={() => clickable && handleActionClick(it.action_route)}
                  onKeyDown={(e) => {
                    if (clickable && (e.key === 'Enter' || e.key === ' ')) {
                      e.preventDefault()
                      handleActionClick(it.action_route)
                    }
                  }}
                  style={{
                    padding: '10px 12px',
                    borderRadius: 10,
                    border: `1px solid ${acc.border}`,
                    background: acc.bg,
                    cursor: clickable ? 'pointer' : 'default',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 5,
                  }}
                >
                  <div className="hstack" style={{ justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--fg)', display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                      <span aria-hidden="true">{acc.icon}</span>
                      <span>{it.title}</span>
                    </span>
                    {it.metric_badge ? <Badge tone={tone}>{it.metric_badge}</Badge> : null}
                  </div>
                  {it.detail ? (
                    <div className="muted" style={{ fontSize: 11.5, lineHeight: 1.45 }}>
                      {it.detail}
                    </div>
                  ) : null}
                  {clickable ? (
                    <div style={{ fontSize: 11, color: 'var(--accent, #6366f1)', fontWeight: 600, marginTop: 'auto' }}>
                      {t('maitian.cal.action_go')}
                    </div>
                  ) : null}
                </div>
              )
            })}
          </div>
        ) : anyLoading ? (
          <div className="muted hint">{t('maitian.cal.loading_insights')}</div>
        ) : (
          <div className="muted hint">
            {summaryQ.error ? t('maitian.cal.err_insights') : t('maitian.cal.empty_insights')}
          </div>
        )}

        {/* 下半部：可折叠 21 天 7 列排期日历 */}
        {calendarOpen && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, fontSize: 12 }}>
              <span style={{ fontWeight: 700, color: 'var(--fg)' }}>
                {t('maitian.cal.grid_title')}
                {calendarQ.data?.range?.start_date && calendarQ.data?.range?.end_date
                  ? ` (${calendarQ.data.range.start_date} ~ ${calendarQ.data.range.end_date})`
                  : ''}
              </span>
              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 11.5 }}>
                <span className="hstack" style={{ gap: 4 }}>
                  <span style={{ width: 7, height: 7, borderRadius: '50%', background: '#10b981', display: 'inline-block' }} />
                  <span>{t('maitian.cal.legend_pub', { n: calSum?.published ?? 0 })}</span>
                </span>
                <span className="hstack" style={{ gap: 4 }}>
                  <span style={{ width: 7, height: 7, borderRadius: '50%', background: '#3b82f6', display: 'inline-block' }} />
                  <span>{t('maitian.cal.legend_sched', { n: calSum?.scheduled ?? 0 })}</span>
                </span>
                <span className="hstack" style={{ gap: 4 }}>
                  <span style={{ width: 7, height: 7, borderRadius: '50%', background: '#ef4444', display: 'inline-block' }} />
                  <span>{t('maitian.cal.legend_fail', { n: calSum?.failed ?? 0 })}</span>
                </span>
                {(calSum?.conflict_days ?? 0) > 0 && (
                  <Badge tone="warn">{t('maitian.cal.conflict_days', { n: calSum?.conflict_days ?? 0 })}</Badge>
                )}
              </div>
            </div>

            {days.length > 0 ? (
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(7, minmax(0, 1fr))',
                  gap: 6,
                }}
              >
                {days.map((day) => {
                  const items = day.items ?? []
                  const hasItems = items.length > 0
                  const isSel = activeDay?.date === day.date
                  const shortDate = day.date.length >= 10 ? day.date.slice(5) : day.date
                  return (
                    <button
                      key={day.date}
                      type="button"
                      onClick={() => setSelectedDate((prev) => (prev === day.date ? '' : day.date))}
                      style={{
                        textAlign: 'left',
                        padding: '6px 7px',
                        borderRadius: 8,
                        border: isSel
                          ? '1.5px solid var(--accent, #6366f1)'
                          : day.is_today
                            ? '1.5px solid color-mix(in srgb, var(--accent, #6366f1) 55%, var(--line))'
                            : day.conflict
                              ? '1px solid color-mix(in srgb, var(--warn, #f59e0b) 55%, var(--line))'
                              : '1px solid var(--line)',
                        background: isSel
                          ? 'color-mix(in srgb, var(--accent, #6366f1) 10%, var(--bg))'
                          : day.conflict
                            ? 'color-mix(in srgb, var(--warn, #f59e0b) 6%, var(--bg2))'
                            : 'var(--bg2)',
                        color: 'var(--fg)',
                        cursor: hasItems ? 'pointer' : 'default',
                        opacity: hasItems || day.is_today ? 1 : 0.78,
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 4,
                        minHeight: 54,
                      }}
                    >
                      <div className="hstack" style={{ justifyContent: 'space-between', gap: 3, width: '100%' }}>
                        <span style={{ fontSize: 11, fontWeight: day.is_today ? 800 : 600 }}>
                          {shortDate}
                        </span>
                        <span className="muted" style={{ fontSize: 10 }}>
                          {day.is_today ? t('maitian.cal.today_short') : day.weekday || ''}
                        </span>
                      </div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 3, flexWrap: 'wrap', marginTop: 'auto' }}>
                        {items.slice(0, 6).map((it) => (
                          <span
                            key={it.item_key}
                            title={`${it.time_str || ''} ${it.title || t('maitian.cal.untitled')}`}
                            style={{
                              width: 7,
                              height: 7,
                              borderRadius: '50%',
                              background: statusMeta(it.status).dot,
                              display: 'inline-block',
                            }}
                          />
                        ))}
                        {items.length > 6 && (
                          <span className="muted" style={{ fontSize: 10 }}>+{items.length - 6}</span>
                        )}
                        {day.conflict && (
                          <span title={t('maitian.cal.conflict_tip')} style={{ fontSize: 10, color: 'var(--warn, #f59e0b)', marginLeft: 'auto' }}>
                            ⚠
                          </span>
                        )}
                      </div>
                    </button>
                  )
                })}
              </div>
            ) : (
              <div className="muted hint">
                {calendarQ.loading
                  ? t('maitian.cal.loading_cal')
                  : calendarQ.error
                    ? t('maitian.cal.err_cal')
                    : t('maitian.cal.empty_cal')}
              </div>
            )}

            {activeDay && (activeDay.items?.length ?? 0) > 0 && (
              <div
                style={{
                  padding: '9px 11px',
                  borderRadius: 9,
                  border: '1px solid var(--line)',
                  background: 'var(--bg)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 6,
                }}
              >
                <div className="hstack" style={{ justifyContent: 'space-between', fontSize: 12 }}>
                  <strong>
                    {t('maitian.cal.day_detail_title', { date: activeDay.date, weekday: activeDay.weekday || '', n: activeDay.items!.length })}
                  </strong>
                  <div className="hstack" style={{ gap: 6 }}>
                    {activeDay.conflict && <Badge tone="warn">{t('maitian.cal.time_conflict')}</Badge>}
                    <Button size="sm" kind="ghost" onClick={() => setSelectedDate('')}>
                      {t('maitian.cal.btn_close')}
                    </Button>
                  </div>
                </div>
                {activeDay.items!.map((it) => {
                  const sm = statusMeta(it.status)
                  const safeLink = safeExternalUrl(it.share_link)
                  return (
                    <div
                      key={it.item_key}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                        flexWrap: 'wrap',
                        padding: '6px 8px',
                        borderRadius: 7,
                        background: 'var(--bg2)',
                        fontSize: 12,
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0, flex: '1 1 220px', flexWrap: 'wrap' }}>
                        <Badge tone={sm.tone}>{sm.label}</Badge>
                        {isAll && it.platform && <Badge tone="neutral">{it.platform}</Badge>}
                        {it.time_str && <span className="mono muted">{it.time_str}</span>}
                        {it.publish_type && <span className="muted">[{it.publish_type}]</span>}
                        <span style={{ fontWeight: 600, color: 'var(--fg)' }}>{it.title || t('maitian.cal.untitled_post')}</span>
                        {it.error && <span style={{ color: 'var(--bad, #ef4444)', fontSize: 11.5 }}>· {it.error}</span>}
                      </div>
                      {safeLink && (
                        <a href={safeLink} target="_blank" rel="noreferrer" style={{ fontSize: 11.5, color: 'var(--accent, #6366f1)' }}>
                          {t('maitian.cal.view_post')}
                        </a>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        )}

        {/* 底部可折叠区：当前平台异步发布作业状态机与风控接管会话 */}
        <PublishJobsPanel activePlatform={platKey} />
      </Stack>
    </Card>
  )
}
