import { useMemo, useState } from 'react'
import { api } from '../api'
import { toast } from './Toast'
import { Badge, Button, ErrorBox, Stack } from './ui'
import { t, useLang } from '../i18n'

export interface PublishPreflightCardProps {
  platform: string
  publishType: string
  accountId: string
  mediaRefs: string[]
  coverRef?: string
  title: string
  content: string
  tags: string[]
  visibility: string
  scheduleAt: string
  onFixed?: () => void
}

interface PreflightStep {
  id: string
  index: number
  title: string
  done: boolean
  unlocked: boolean
  issues: string[]
}

interface NonFaststartObj {
  asset_id?: string
  id?: string
  title?: string
  file_name?: string
  detail?: string
  reason?: string
}

interface MediaPreflightInfo {
  ok?: boolean
  non_faststart_assets?: Array<string | NonFaststartObj>
  cover_warnings?: string[]
  cover_ratio_tip?: string
  cover_aspect_hint?: string
  cover_ratio?: string
  warnings?: string[]
  items?: Array<{
    asset_id?: string
    id?: string
    kind?: string
    faststart?: boolean
    width?: number
    height?: number
    aspect_ratio?: string
    ratio_tip?: string
    warnings?: string[]
    detail?: string
  }>
}

interface HardPreflightResp {
  ok?: boolean
  can_publish?: boolean
  first_blocking_step?: string | null
  steps?: PreflightStep[]
  compliance?: { score?: number; level?: string; hit_count?: number }
  media_preflight?: MediaPreflightInfo
}

interface NormalizedFaststartItem {
  assetId: string
  label: string
  detail: string
}

function normalizeFaststartAssets(raw?: Array<string | NonFaststartObj>): NormalizedFaststartItem[] {
  if (!Array.isArray(raw)) return []
  const out: NormalizedFaststartItem[] = []
  for (const it of raw) {
    if (typeof it === 'string' && it.trim()) {
      out.push({ assetId: it.trim(), label: it.trim(), detail: t('maitian.preflight.moov_tail') })
    } else if (it && typeof it === 'object') {
      const aid = String(it.asset_id || it.id || '').trim()
      if (!aid) continue
      out.push({
        assetId: aid,
        label: String(it.title || it.file_name || aid),
        detail: String(it.detail || it.reason || t('maitian.preflight.faststart_suggest')),
      })
    }
  }
  return out
}

export default function PublishPreflightCard(props: PublishPreflightCardProps) {
  const [lang] = useLang()
  const [busy, setBusy] = useState(false)
  const [res, setRes] = useState<HardPreflightResp | null>(null)
  const [err, setErr] = useState<unknown>(null)
  const [fixingIds, setFixingIds] = useState<Record<string, boolean>>({})
  const [fixNotes, setFixNotes] = useState<Record<string, { ok: boolean; detail: string }>>({})

  const runPreflight = async () => {
    setBusy(true)
    setErr(null)
    try {
      const r = await api.post<HardPreflightResp>('/api/publish/preflight', {
        platform: props.platform,
        publish_type: props.publishType,
        account_id: props.accountId,
        media_refs: props.mediaRefs,
        cover_ref: props.coverRef || '',
        title: props.title.trim(),
        content: props.content.trim(),
        tags: props.tags,
        visibility: props.visibility,
        schedule_at: props.scheduleAt,
      })
      setRes(r)
      if (r.can_publish) {
        toast.success(t('maitian.preflight.all_green_toast'))
      } else {
        const blk = (r.steps || []).find((s) => !s.done)
        toast.warn(blk?.issues?.[0] || t('maitian.preflight.blocked_toast'))
      }
    } catch (e) {
      setErr(e)
    } finally {
      setBusy(false)
    }
  }

  const handleFixFaststart = async (assetIds: string[]) => {
    if (!assetIds.length) return
    const nextBusy: Record<string, boolean> = {}
    for (const id of assetIds) nextBusy[id] = true
    setFixingIds((p) => ({ ...p, ...nextBusy }))
    let anyFixed = false
    for (const aid of assetIds) {
      try {
        const r = await api.post<{ ok?: boolean; detail?: string; faststart?: boolean }>(
          '/api/publish/faststart',
          { asset_id: aid },
          undefined,
          120000,
        )
        const ok = Boolean(r?.ok !== false && (r?.faststart !== false))
        setFixNotes((p) => ({
          ...p,
          [aid]: { ok, detail: r?.detail || (ok ? t('maitian.preflight.fix_ok_detail') : t('maitian.preflight.fix_noop_detail')) },
        }))
        if (ok) anyFixed = true
      } catch (e) {
        const msg = e instanceof Error ? e.message : t('maitian.preflight.fix_fail_detail')
        setFixNotes((p) => ({ ...p, [aid]: { ok: false, detail: msg } }))
      } finally {
        setFixingIds((p) => {
          const copy = { ...p }
          delete copy[aid]
          return copy
        })
      }
    }
    if (anyFixed) {
      toast.success(t('maitian.preflight.fix_ok_toast'))
      props.onFixed?.()
      await runPreflight()
    } else {
      toast.warn(t('maitian.preflight.fix_warn_toast'))
    }
  }

  const faststartItems = useMemo(
    () => normalizeFaststartAssets(res?.media_preflight?.non_faststart_assets),
    [res, lang],
  )
  const coverTips = useMemo(() => {
    const mp = res?.media_preflight
    if (!mp) return []
    const list: string[] = []
    if (mp.cover_ratio_tip) list.push(mp.cover_ratio_tip)
    if (mp.cover_aspect_hint) list.push(mp.cover_aspect_hint)
    if (Array.isArray(mp.cover_warnings)) list.push(...mp.cover_warnings.filter(Boolean))
    if (Array.isArray(mp.warnings)) list.push(...mp.warnings.filter(Boolean))
    if (Array.isArray(mp.items)) {
      for (const it of mp.items) {
        if (it.ratio_tip) list.push(it.ratio_tip)
        if (Array.isArray(it.warnings)) list.push(...it.warnings.filter(Boolean))
      }
    }
    return Array.from(new Set(list))
  }, [res])

  const steps = Array.isArray(res?.steps) ? res!.steps : []
  const blockingIssues = steps.flatMap((s) => (!s.done ? (s.issues || []).map((msg) => ({ step: s.index, title: s.title, msg })) : []))
  const anyFixing = Object.keys(fixingIds).length > 0

  return (
    <div
      style={{
        padding: '12px 14px',
        borderRadius: 12,
        border: `1px solid ${
          !res
            ? 'var(--line)'
            : res.can_publish
              ? 'color-mix(in srgb, var(--ok, #10b981) 40%, var(--line))'
              : 'color-mix(in srgb, var(--bad, #ef4444) 40%, var(--line))'
        }`,
        background: 'var(--bg2)',
        display: 'flex',
        flexDirection: 'column',
        gap: 10,
      }}
    >
      <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
          <strong style={{ fontSize: 13 }}>{t('maitian.preflight.title')}</strong>
          {res && (
            <Badge tone={res.can_publish ? 'ok' : 'bad'}>
              {res.can_publish ? t('maitian.preflight.badge_pass') : t('maitian.preflight.badge_blocked', { n: blockingIssues.length || 1 })}
            </Badge>
          )}
          {res?.compliance && typeof res.compliance.score === 'number' && (
            <Badge tone={res.compliance.level === 'safe' ? 'ok' : res.compliance.level === 'danger' ? 'bad' : 'warn'}>
              {t('maitian.preflight.compliance_score', { score: res.compliance.score })}
            </Badge>
          )}
        </div>
        <Button size="sm" kind="primary" busy={busy} disabled={anyFixing} onClick={() => void runPreflight()}>
          {t('maitian.preflight.run_btn')}
        </Button>
      </div>

      {err ? <ErrorBox error={err} onClose={() => setErr(null)} /> : null}
      {!res && !err && (
        <div className="muted" style={{ fontSize: 12 }}>
          {t('maitian.preflight.idle_hint')}
        </div>
      )}

      {steps.length > 0 && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))', gap: 8 }}>
          {steps.map((s) => (
            <div
              key={s.id}
              style={{
                padding: '7px 10px',
                borderRadius: 8,
                background: 'var(--bg)',
                border: `1px solid ${s.done ? 'color-mix(in srgb, var(--ok, #10b981) 35%, var(--line))' : 'color-mix(in srgb, var(--bad, #ef4444) 35%, var(--line))'}`,
                fontSize: 12,
              }}
            >
              <div className="hstack" style={{ justifyContent: 'space-between', gap: 6 }}>
                <span style={{ fontWeight: 700 }}>{t('maitian.preflight.step_title', { n: s.index, title: s.title })}</span>
                <Badge tone={s.done ? 'ok' : 'bad'}>{s.done ? t('maitian.preflight.step_ok') : t('maitian.preflight.step_blocked')}</Badge>
              </div>
              {s.issues?.length > 0 && (
                <div style={{ fontSize: 11, color: 'var(--bad, #ef4444)', marginTop: 4, lineHeight: 1.4 }}>
                  {s.issues.join(t('maitian.preflight.sep'))}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {/* MP4 Faststart 预警与一键无损修复 */}
      {faststartItems.length > 0 && (
        <div
          style={{
            padding: '9px 11px',
            borderRadius: 9,
            border: '1px solid color-mix(in srgb, var(--warn, #f59e0b) 45%, var(--line))',
            background: 'color-mix(in srgb, var(--warn, #f59e0b) 8%, var(--bg))',
            fontSize: 12,
          }}
        >
          <Stack gap={6}>
            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
              <span style={{ fontWeight: 700, color: 'var(--fg)' }}>
                {t('maitian.preflight.faststart_warn', { n: faststartItems.length })}
              </span>
              <Button
                size="sm"
                kind="primary"
                busy={anyFixing}
                onClick={() => void handleFixFaststart(faststartItems.map((x) => x.assetId))}
              >
                {t('maitian.preflight.fix_all_btn')}
              </Button>
            </div>
            {faststartItems.map((it) => {
              const note = fixNotes[it.assetId]
              return (
                <div
                  key={it.assetId}
                  className="hstack"
                  style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6, fontSize: 11.5 }}
                >
                  <span style={{ color: 'var(--fg2)' }}>
                    <strong>{it.label}</strong> — {it.detail}
                  </span>
                  <div className="hstack" style={{ gap: 6 }}>
                    {note && (
                      <Badge tone={note.ok ? 'ok' : 'bad'}>{note.detail}</Badge>
                    )}
                    <Button
                      size="sm"
                      kind="ghost"
                      busy={Boolean(fixingIds[it.assetId])}
                      disabled={anyFixing && !fixingIds[it.assetId]}
                      onClick={() => void handleFixFaststart([it.assetId])}
                    >
                      {t('maitian.preflight.fix_one_btn')}
                    </Button>
                  </div>
                </div>
              )
            })}
          </Stack>
        </div>
      )}

      {/* 封面比例与媒体建议提示 */}
      {coverTips.length > 0 && (
        <div
          style={{
            padding: '8px 11px',
            borderRadius: 9,
            border: '1px solid color-mix(in srgb, var(--accent, #6366f1) 35%, var(--line))',
            background: 'color-mix(in srgb, var(--accent, #6366f1) 6%, var(--bg))',
            fontSize: 12,
            color: 'var(--fg2)',
            display: 'flex',
            flexDirection: 'column',
            gap: 4,
          }}
        >
          <strong style={{ color: 'var(--fg)' }}>{t('maitian.preflight.cover_tips_title')}</strong>
          {coverTips.map((tip, idx) => (
            <div key={idx} style={{ lineHeight: 1.45 }}>• {tip}</div>
          ))}
        </div>
      )}
    </div>
  )
}
