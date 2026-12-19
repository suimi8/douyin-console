import { useMemo, useState } from 'react'
import { api, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import { safeExternalUrl } from '../lib/safeUrl'
import { toast } from './Toast'
import { Badge, Button, Card, Empty, ErrorBox, Field, Input, Stack, Textarea, fmtTime } from './ui'
import type { Tone } from './ui'
import { HelpTipPopover } from './HelpTip'
import { t, useLang } from '../i18n'

export interface ArchiveNoteData {
  series?: string
  episode_no?: string
  review_note?: string
  edited_title?: string
  edited_content?: string
  revision?: number
}

export interface EpisodeReviewItem {
  item_key: string
  platform?: string
  account_id?: string
  title?: string
  content?: string
  publish_type?: string
  status?: string
  published_at?: string | number
  age_days?: number
  milestone_label?: string
  share_link?: string
  note?: ArchiveNoteData | null
}

interface EpisodeReviewResp {
  ok?: boolean
  platform?: string
  items?: EpisodeReviewItem[]
}

interface NoteDraft {
  series: string
  episode_no: string
  review_note: string
  edited_title: string
  edited_content: string
}

function milestoneTone(label?: string): Tone {
  const s = String(label || '').toUpperCase()
  if (s.includes('D+7')) return 'ok'
  if (s.includes('D+3')) return 'warn'
  if (s.includes('D+1')) return 'info'
  return 'neutral'
}

function buildInitialDraft(it: EpisodeReviewItem): NoteDraft {
  const n = it.note
  return {
    series: String(n?.series ?? ''),
    episode_no: String(n?.episode_no ?? ''),
    review_note: String(n?.review_note ?? ''),
    edited_title: String(n?.edited_title ?? it.title ?? ''),
    edited_content: String(n?.edited_content ?? it.content ?? ''),
  }
}

type FilterKey = 'all' | 'D+1' | 'D+3' | 'D+7' | 'noted'

export default function EpisodeReviewPanel(props: { platform: string }) {
  useLang()
  const { user } = useAuth()
  const isLoggedIn = Boolean(user)
  const platKey = String(props.platform || 'all').trim().toLowerCase() || 'all'
  const isAll = platKey === 'all'

  const [filter, setFilter] = useState<FilterKey>('all')
  const [openKey, setOpenKey] = useState<string>('')
  const [drafts, setDrafts] = useState<Record<string, NoteDraft>>({})
  const [savingKey, setSavingKey] = useState<string>('')
  const [saveErr, setSaveErr] = useState<Record<string, unknown>>({})

  const reviewQ = useQuery(
    () => api.get<EpisodeReviewResp>('/api/insights/episode-review', { platform: platKey, limit: 12 }),
    [user?.id, platKey],
    { intervalMs: 60000, enabled: isLoggedIn },
  )

  const items = useMemo<EpisodeReviewItem[]>(() => {
    const raw = Array.isArray(reviewQ.data?.items) ? reviewQ.data!.items : []
    return raw.filter((it) => {
      if (isAll) return true
      const p = String(it.platform || '').trim().toLowerCase()
      return !p || p === platKey
    })
  }, [reviewQ.data, isAll, platKey])

  const filtered = useMemo(() => {
    if (filter === 'all') return items
    if (filter === 'noted') {
      return items.filter((it) => Boolean(it.note && (it.note.series || it.note.episode_no || it.note.review_note || it.note.edited_title || it.note.edited_content)))
    }
    return items.filter((it) => String(it.milestone_label || '').toUpperCase().includes(filter))
  }, [items, filter])

  const getDraft = (it: EpisodeReviewItem): NoteDraft => drafts[it.item_key] ?? buildInitialDraft(it)
  const updateDraft = (it: EpisodeReviewItem, patch: Partial<NoteDraft>) => {
    setDrafts((prev) => ({ ...prev, [it.item_key]: { ...(prev[it.item_key] ?? buildInitialDraft(it)), ...patch } }))
  }

  const handleRestoreOriginal = (it: EpisodeReviewItem) => {
    updateDraft(it, {
      edited_title: String(it.title ?? ''),
      edited_content: String(it.content ?? ''),
    })
    toast.info(t('maitian.review.toast.restored'))
  }

  const handleSaveNote = async (it: EpisodeReviewItem) => {
    const d = getDraft(it)
    setSavingKey(it.item_key)
    setSaveErr((prev) => ({ ...prev, [it.item_key]: null }))
    try {
      const r = await api.put<{ ok?: boolean; note?: ArchiveNoteData }>(
        `/api/insights/archive-notes/${encodeURIComponent(it.item_key)}`,
        {
          platform: it.platform || (isAll ? 'douyin' : platKey),
          series: d.series.trim(),
          episode_no: d.episode_no.trim(),
          review_note: d.review_note.trim(),
          edited_title: d.edited_title,
          edited_content: d.edited_content,
          expected_revision: it.note?.revision ?? 0,
        },
      )
      const savedNote = r?.note ?? {
        ...d,
        revision: (it.note?.revision ?? 0) + 1,
      }
      if (reviewQ.data) {
        reviewQ.setData({
          ...reviewQ.data,
          items: (reviewQ.data.items || []).map((row) =>
            row.item_key === it.item_key ? { ...row, note: savedNote } : row,
          ),
        })
      }
      toast.success(t('maitian.review.toast.saved'))
    } catch (e) {
      setSaveErr((prev) => ({ ...prev, [it.item_key]: e }))
    } finally {
      setSavingKey('')
    }
  }

  if (!isLoggedIn) return null
  const FILTER_OPTS: Array<{ key: FilterKey; label: string }> = [
    { key: 'all', label: t('maitian.review.filter.all', { n: items.length }) },
    { key: 'D+1', label: 'D+1' },
    { key: 'D+3', label: 'D+3' },
    { key: 'D+7', label: 'D+7' },
    { key: 'noted', label: t('maitian.review.filter.noted') },
  ]

  return (
    <Card
      title={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          <span>{t('maitian.review.title')}</span>
          <Badge tone="info">{isAll ? t('maitian.funnel.scope_all') : t('maitian.funnel.scope_plat')}</Badge>
          <HelpTipPopover
            size="sm"
            title={t('maitian.review.help_title')}
            content={t('maitian.review.help_content')}
          />
        </span>
      }
      actions={
        <Button size="sm" kind="ghost" onClick={reviewQ.reload}>
          {t('maitian.review.btn_refresh')}
        </Button>
      }
    >
      <Stack gap={10}>
        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
          {FILTER_OPTS.map((opt) => (
            <Button
              key={opt.key}
              size="sm"
              kind={filter === opt.key ? 'primary' : 'ghost'}
              onClick={() => setFilter(opt.key)}
            >
              {opt.label}
            </Button>
          ))}
        </div>

        {reviewQ.loading && !reviewQ.data ? (
          <div className="muted hint">{t('maitian.review.loading')}</div>
        ) : reviewQ.error && !reviewQ.data ? (
          <div className="muted hint">{t('maitian.review.err')}</div>
        ) : filtered.length === 0 ? (
          <Empty label={t('maitian.review.empty_label')} hint={t('maitian.review.empty_hint')} />
        ) : (
          <Stack gap={8}>
            {filtered.map((it) => {
              const expanded = openKey === it.item_key
              const draft = getDraft(it)
              const hasLocalEdit =
                Boolean(it.note?.edited_title && it.note.edited_title !== (it.title || '')) ||
                Boolean(it.note?.edited_content && it.note.edited_content !== (it.content || ''))
              const safeLink = safeExternalUrl(it.share_link)
              return (
                <div
                  key={it.item_key}
                  style={{
                    padding: '10px 12px',
                    borderRadius: 10,
                    border: '1px solid var(--line)',
                    background: 'var(--bg2)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 8,
                  }}
                >
                  <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', minWidth: 0, flex: '1 1 260px' }}>
                      {it.milestone_label && (
                        <Badge tone={milestoneTone(it.milestone_label)}>{it.milestone_label}</Badge>
                      )}
                      {typeof it.age_days === 'number' && (
                        <Badge tone="neutral">{t('maitian.review.age_days', { n: it.age_days })}</Badge>
                      )}
                      {isAll && it.platform && <Badge tone="neutral">{it.platform}</Badge>}
                      {(it.note?.series || it.note?.episode_no) && (
                        <Badge tone="info">
                          {[it.note?.series, it.note?.episode_no ? t('maitian.review.episode_no', { no: it.note.episode_no }) : ''].filter(Boolean).join(' · ')}
                        </Badge>
                      )}
                      {hasLocalEdit && <Badge tone="warn">{t('maitian.review.local_edited')}</Badge>}
                      <strong style={{ fontSize: 13, color: 'var(--fg)' }}>
                        {it.note?.edited_title || it.title || t('maitian.cal.untitled_post')}
                      </strong>
                    </div>
                    <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                      {it.published_at ? (
                        <span className="muted" style={{ fontSize: 11.5 }}>{fmtTime(it.published_at)}</span>
                      ) : null}
                      {safeLink && (
                        <a href={safeLink} target="_blank" rel="noreferrer" style={{ fontSize: 11.5, color: 'var(--accent, #6366f1)' }}>
                          {t('maitian.review.original_link')}
                        </a>
                      )}
                      <Button
                        size="sm"
                        kind={expanded ? 'primary' : 'ghost'}
                        onClick={() => setOpenKey((prev) => (prev === it.item_key ? '' : it.item_key))}
                      >
                        {expanded ? t('maitian.review.btn_hide_note') : t('maitian.review.btn_show_note')}
                      </Button>
                    </div>
                  </div>
                  {expanded && (
                    <div
                      style={{
                        paddingTop: 8,
                        borderTop: '1px dashed var(--line)',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 8,
                      }}
                    >
                      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 8 }}>
                        <Field label={t('maitian.review.field.series')}>
                          <Input
                            value={draft.series}
                            onChange={(v) => updateDraft(it, { series: v })}
                            placeholder={t('maitian.review.field.series_ph')}
                          />
                        </Field>
                        <Field label={t('maitian.review.field.episode')}>
                          <Input
                            value={draft.episode_no}
                            onChange={(v) => updateDraft(it, { episode_no: v })}
                            placeholder={t('maitian.review.field.episode_ph')}
                          />
                        </Field>
                      </div>
                      <Field label={t('maitian.review.field.note')}>
                        <Textarea
                          rows={2}
                          value={draft.review_note}
                          onChange={(v) => updateDraft(it, { review_note: v })}
                          placeholder={t('maitian.review.field.note_ph')}
                        />
                      </Field>
                      <Field label={t('maitian.review.field.edited_title')}>
                        <Input
                          value={draft.edited_title}
                          onChange={(v) => updateDraft(it, { edited_title: v })}
                          placeholder={t('maitian.review.field.edited_title_ph')}
                        />
                      </Field>
                      <Field label={t('maitian.review.field.edited_content')}>
                        <Textarea
                          rows={3}
                          value={draft.edited_content}
                          onChange={(v) => updateDraft(it, { edited_content: v })}
                          placeholder={t('maitian.review.field.edited_content_ph')}
                        />
                      </Field>
                      {saveErr[it.item_key] ? (
                        <ErrorBox error={saveErr[it.item_key]} onClose={() => setSaveErr((p) => ({ ...p, [it.item_key]: null }))} />
                      ) : null}
                      <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                        <span className="muted" style={{ fontSize: 11.5 }}>
                          {t('maitian.review.orig_meta', { title: it.title || t('maitian.review.none'), rev: it.note?.revision ?? 0 })}
                        </span>
                        <div className="hstack" style={{ gap: 6 }}>
                          <Button size="sm" kind="ghost" onClick={() => handleRestoreOriginal(it)}>
                            {t('maitian.review.btn_restore')}
                          </Button>
                          <Button
                            size="sm"
                            kind="primary"
                            busy={savingKey === it.item_key}
                            onClick={() => void handleSaveNote(it)}
                          >
                            {t('maitian.review.btn_save')}
                          </Button>
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              )
            })}
          </Stack>
        )}
      </Stack>
    </Card>
  )
}
