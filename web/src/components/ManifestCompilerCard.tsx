import { useEffect, useMemo, useState } from 'react'
import type { CSSProperties } from 'react'
import { ApiError, api } from '../api'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { toast } from './Toast'
import { Badge, Button, Card, ErrorBox, Field, Input, Select, Stack, Textarea } from './ui'
import { t, useLang } from '../i18n'

interface PlatformChoice {
  id: string
  manifestId: string
  labelKey: string
  icon: string
}

const COMPILER_PLATFORMS: PlatformChoice[] = [
  { id: 'douyin', manifestId: 'douyin', labelKey: 'maitian.compiler.plat.douyin', icon: '🎵' },
  { id: 'xiaohongshu', manifestId: 'xiaohongshu', labelKey: 'maitian.compiler.plat.xiaohongshu', icon: '📕' },
  { id: 'bilibili', manifestId: 'bilibili', labelKey: 'maitian.compiler.plat.bilibili', icon: '📺' },
  { id: 'kuaishou', manifestId: 'kuaishou', labelKey: 'maitian.compiler.plat.kuaishou', icon: '⚡' },
  { id: 'wechat_channels', manifestId: 'channels', labelKey: 'maitian.compiler.plat.wechat_channels', icon: '💬' },
]

function toManifestId(pid: string): string {
  const k = String(pid || '').trim().toLowerCase()
  return k === 'wechat_channels' ? 'channels' : k
}

function toCanonicalId(pid: string): string {
  const k = String(pid || '').trim().toLowerCase()
  return k === 'channels' ? 'wechat_channels' : k
}

interface GateIssue {
  platform?: string
  code?: string
  field?: string
  message?: string
}

interface CoverAdvice {
  width?: number
  height?: number
  ratio?: number
  orientation?: string
  advice?: { suitable?: boolean; recommended?: string; hint?: string } | null
}

interface CompiledBundle {
  platform: string
  platform_name: string
  publish_type: string
  title: string
  body: string
  tags: string[]
  schedule_at: string
  schedule_display: string
  media_refs: string[]
  cover_ref: string
  truncated_fields: string[]
  forbidden_words_removed: string[]
  compliance: { score?: number; level?: string; hit_count?: number }
  limits: { title_max_len: number; content_max_len: number; max_tags: number }
  media_preflight?: { cover_advice?: CoverAdvice | null }
  ready: boolean
}

interface CompileResp {
  ok: boolean
  manifest_id: string
  compiled_at?: string
  platforms: string[]
  skipped_platforms?: string[]
  bundles: Record<string, CompiledBundle>
  errors: GateIssue[]
  warnings: GateIssue[]
  fix_hints: string[]
}

interface QueueResp {
  ok?: boolean
  batch_id?: string
  created_count?: number
  deduped_count?: number
  state?: string
  jobs?: Array<{ job_id: string; platform: string; state: string; deduped?: boolean }>
}

interface CompilerDraft {
  markdownBrief: string
  publishType: 'video' | 'image'
  scheduleAt: string
  coverRef: string
  mediaRefsText: string
  selectedPlatforms: string[]
}

const DEFAULT_SELECTED = COMPILER_PLATFORMS.map((p) => p.id)

function buildSampleBrief(isAll: boolean, platformLabel: string): string {
  if (isAll) {
    return t('maitian.compiler.sample_all')
  }
  return t('maitian.compiler.sample_single', { name: platformLabel })
}

function defaultDraft(): CompilerDraft {
  return {
    markdownBrief: '',
    publishType: 'video',
    scheduleAt: '',
    coverRef: '',
    mediaRefsText: '',
    selectedPlatforms: DEFAULT_SELECTED,
  }
}

export default function ManifestCompilerCard(props: {
  activePlatform: string
  platformName?: string
  onQueued?: (batchId: string) => void
}) {
  useLang()
  const { activePlatform, platformName, onQueued } = props
  const { user } = useAuth()
  const { accounts, allAccounts, activeAccountId } = useAccount()
  const userId = user?.id ? String(user.id) : ''
  const normActive = String(activePlatform || 'all').trim().toLowerCase() || 'all'
  const isAll = normActive === 'all'
  const currentChoice = COMPILER_PLATFORMS.find((p) => p.id === normActive || p.manifestId === normActive)
  const scopedName = platformName || (currentChoice ? t(currentChoice.labelKey) : normActive)
  const draftScopeKey = `manifest.compiler.v1:${isAll ? 'all' : normActive}`

  const [draft, setDraft] = useState<CompilerDraft>(() =>
    readSessionDraft<CompilerDraft>(userId, draftScopeKey, defaultDraft()),
  )
  const [compiling, setCompiling] = useState(false)
  const [queueing, setQueueing] = useState(false)
  const [compileErr, setCompileErr] = useState<unknown>(null)
  const [result, setResult] = useState<CompileResp | null>(null)
  const [queueResult, setQueueResult] = useState<QueueResp | null>(null)

  useEffect(() => {
    setDraft(readSessionDraft<CompilerDraft>(userId, draftScopeKey, defaultDraft()))
    setCompileErr(null)
    setResult(null)
    setQueueResult(null)
  }, [userId, draftScopeKey])

  const patchDraft = (patch: Partial<CompilerDraft>) => {
    setDraft((prev) => {
      const next = { ...prev, ...patch }
      writeSessionDraft(userId, draftScopeKey, next)
      return next
    })
  }

  const effectiveTargetIds = useMemo(() => {
    if (!isAll) return currentChoice ? [currentChoice.id] : [normActive]
    const valid = draft.selectedPlatforms.filter((id) => COMPILER_PLATFORMS.some((p) => p.id === id))
    return valid.length > 0 ? valid : DEFAULT_SELECTED
  }, [isAll, currentChoice, normActive, draft.selectedPlatforms])

  const togglePlatform = (pid: string) => {
    if (!isAll) return
    const cur = draft.selectedPlatforms
    const exists = cur.includes(pid)
    const next = exists ? cur.filter((x) => x !== pid) : [...cur, pid]
    if (next.length === 0) {
      toast.warn(t('maitian.compiler.warn.min_platform'))
      return
    }
    patchDraft({ selectedPlatforms: next })
  }

  const runCompile = async (overrideBrief?: string) => {
    const brief = (overrideBrief ?? draft.markdownBrief).trim()
    if (!brief) {
      toast.warn(t('maitian.compiler.warn.empty_brief'))
      return
    }
    setCompiling(true)
    setCompileErr(null)
    setQueueResult(null)
    try {
      const mediaRefs = draft.mediaRefsText
        .split(/[\n,，]+/)
        .map((s) => s.trim())
        .filter(Boolean)
      const res = await api.post<CompileResp>('/api/manifest/compile', {
        markdown_brief: brief,
        platforms: effectiveTargetIds.map(toManifestId),
        publish_type: draft.publishType,
        schedule_at: draft.scheduleAt.trim(),
        cover_ref: draft.coverRef.trim(),
        media_refs: mediaRefs,
      })
      setResult(res)
      if (res.ok) toast.success(t('maitian.compiler.toast.compile_ok', { n: res.platforms.length }))
      else toast.warn(t('maitian.compiler.toast.compile_warn', { n: res.errors.length }))
    } catch (err: unknown) {
      setCompileErr(err)
      const msg = err instanceof ApiError ? err.message : err instanceof Error ? err.message : String(err)
      toast.error(msg, { title: t('maitian.compiler.toast.compile_fail') })
    } finally {
      setCompiling(false)
    }
  }

  const scopedManifestKey = toManifestId(normActive)

  const visibleBundles = useMemo<CompiledBundle[]>(() => {
    if (!result?.bundles) return []
    return Object.values(result.bundles).filter(
      (b) => isAll || toManifestId(b.platform) === scopedManifestKey,
    )
  }, [result, isAll, scopedManifestKey])

  const visibleErrors = useMemo<GateIssue[]>(() => {
    if (!result?.errors) return []
    return result.errors.filter((e) => isAll || !e.platform || toManifestId(e.platform) === scopedManifestKey)
  }, [result, isAll, scopedManifestKey])

  const visibleWarnings = useMemo<GateIssue[]>(() => {
    if (!result?.warnings) return []
    return result.warnings.filter((w) => isAll || !w.platform || toManifestId(w.platform) === scopedManifestKey)
  }, [result, isAll, scopedManifestKey])

  const detectedForbiddenWords = useMemo(() => {
    const words = new Set<string>()
    for (const b of visibleBundles) {
      for (const w of b.forbidden_words_removed || []) if (w) words.add(w)
    }
    return Array.from(words).sort((a, b) => b.length - a.length)
  }, [visibleBundles])

  const handleStripForbiddenAndRecompile = () => {
    if (detectedForbiddenWords.length === 0) return
    let cleaned = draft.markdownBrief
    for (const w of detectedForbiddenWords) cleaned = cleaned.split(w).join('')
    patchDraft({ markdownBrief: cleaned })
    void runCompile(cleaned)
  }

  const resolveAccountIdFor = (canonicalPid: string): { accountId: string; label: string; bound: boolean } => {
    const pool = isAll
      ? allAccounts.filter((a) => toCanonicalId(a.platform || 'douyin') === canonicalPid)
      : accounts
    const activeMatch = pool.find((a) => a.account_id === activeAccountId)
    const picked = activeMatch || pool.find((a) => a.is_default && a.enabled !== false) || pool.find((a) => a.enabled !== false) || pool[0]
    if (picked) {
      return { accountId: picked.account_id, label: picked.label || picked.account_id, bound: true }
    }
    return { accountId: `pending_${canonicalPid}`, label: t('maitian.compiler.pending_acct'), bound: false }
  }

  const readyBundles = useMemo(() => visibleBundles.filter((b) => b.ready), [visibleBundles])

  const handleEnqueue = async () => {
    if (!result || readyBundles.length === 0) return
    setQueueing(true)
    try {
      const jobs = readyBundles.map((b) => {
        const canonicalPid = toCanonicalId(b.platform)
        const acct = resolveAccountIdFor(canonicalPid)
        return {
          platform: canonicalPid,
          account_id: acct.accountId,
          scheduled_at: b.schedule_at || '',
          state: acct.bound ? 'preflight_ok' : 'planned',
          payload: {
            title: b.title,
            body: b.body,
            tags: b.tags,
            publish_type: b.publish_type,
            media_refs: b.media_refs,
            cover_ref: b.cover_ref,
            manifest_id: result.manifest_id,
          },
        }
      })
      const firstTitle = readyBundles[0]?.title || t('maitian.compiler.default_batch_title')
      const res = await api.post<QueueResp>('/api/publish/jobs', {
        title: firstTitle,
        schedule_at: readyBundles[0]?.schedule_at || draft.scheduleAt.trim(),
        jobs,
      })
      setQueueResult(res)
      toast.success(
        t('maitian.compiler.toast.queued', {
          created: res.created_count ?? jobs.length,
          deduped: res.deduped_count ? t('maitian.compiler.toast.deduped_suffix', { n: res.deduped_count }) : '',
        }),
        { title: t('maitian.compiler.toast.batch_title', { id: res.batch_id || '' }) },
      )
      if (res.batch_id) onQueued?.(res.batch_id)
    } catch (err: unknown) {
      const msg = err instanceof ApiError ? err.message : err instanceof Error ? err.message : String(err)
      toast.error(msg, { title: t('maitian.compiler.toast.queue_fail') })
    } finally {
      setQueueing(false)
    }
  }

  const cardTitle = isAll
    ? t('maitian.compiler.title_all')
    : t('maitian.compiler.title_single', { name: scopedName })

  const cardSubtitle = isAll
    ? t('maitian.compiler.sub_all')
    : t('maitian.compiler.sub_single', { name: scopedName })

  return (
    <Card
      title={cardTitle}
      subtitle={cardSubtitle}
      actions={
        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
          <Button
            size="sm"
            kind="ghost"
            onClick={() => patchDraft({ markdownBrief: buildSampleBrief(isAll, scopedName) })}
          >
            {t('maitian.compiler.btn_sample')}
          </Button>
          <Button
            size="sm"
            kind="primary"
            busy={compiling}
            onClick={() => void runCompile()}
          >
            {t('maitian.compiler.btn_compile')}
          </Button>
        </div>
      }
    >
      <Stack gap={12}>
        {isAll ? (
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--fg2)' }}>{t('maitian.compiler.target_platforms')}</span>
            {COMPILER_PLATFORMS.map((p) => {
              const checked = effectiveTargetIds.includes(p.id)
              return (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => togglePlatform(p.id)}
                  className={`btn btn-sm ${checked ? 'btn-primary' : 'btn-default'}`}
                  style={{ borderRadius: 999, paddingInline: 10 }}
                >
                  {p.icon} {t(p.labelKey)} {checked ? '✓' : ''}
                </button>
              )
            })}
            <Button size="sm" kind="ghost" onClick={() => patchDraft({ selectedPlatforms: DEFAULT_SELECTED })}>
              {t('maitian.compiler.btn_select_all')}
            </Button>
          </div>
        ) : (
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <Badge tone="info">{t('maitian.compiler.locked_platform', { icon: currentChoice?.icon || '📌', name: scopedName })}</Badge>
            <span className="muted hint">{t('maitian.compiler.isolated_hint')}</span>
          </div>
        )}

        <Field
          label={t('maitian.compiler.field.brief')}
          hint={t('maitian.compiler.field.brief_hint')}
        >
          <Textarea
            rows={7}
            value={draft.markdownBrief}
            onChange={(v) => patchDraft({ markdownBrief: v })}
            placeholder={buildSampleBrief(isAll, scopedName)}
          />
        </Field>

        <div className="grid equal-4 dense" style={{ gap: 10 }}>
          <Field label={t('maitian.compiler.field.type')}>
            <Select<'video' | 'image'>
              value={draft.publishType}
              onChange={(v) => patchDraft({ publishType: v })}
              options={[
                { value: 'video', label: t('maitian.compiler.type.video') },
                { value: 'image', label: t('maitian.compiler.type.image') },
              ]}
            />
          </Field>
          <Field label={t('maitian.compiler.field.schedule')}>
            <Input
              value={draft.scheduleAt}
              onChange={(v) => patchDraft({ scheduleAt: v })}
              placeholder={t('maitian.compiler.field.schedule_ph')}
            />
          </Field>
          <Field label={t('maitian.compiler.field.cover')}>
            <Input
              value={draft.coverRef}
              onChange={(v) => patchDraft({ coverRef: v })}
              placeholder={t('maitian.compiler.field.cover_ph')}
            />
          </Field>
          <Field label={t('maitian.compiler.field.media')}>
            <Input
              value={draft.mediaRefsText}
              onChange={(v) => patchDraft({ mediaRefsText: v })}
              placeholder="asset_id_1, asset_id_2"
            />
          </Field>
        </div>

        <ErrorBox error={compileErr} />
        {result && (
          <Stack gap={12}>
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: 10,
                padding: '10px 14px',
                borderRadius: 10,
                background: visibleErrors.length === 0
                  ? 'color-mix(in srgb, var(--ok, #10b981) 10%, var(--bg2))'
                  : 'color-mix(in srgb, var(--bad, #ef4444) 10%, var(--bg2))',
                border: visibleErrors.length === 0
                  ? '1px solid color-mix(in srgb, var(--ok, #10b981) 38%, var(--line))'
                  : '1px solid color-mix(in srgb, var(--bad, #ef4444) 38%, var(--line))',
              }}
            >
              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                <Badge tone={visibleErrors.length === 0 ? 'ok' : 'bad'}>
                  {visibleErrors.length === 0 ? t('maitian.compiler.gate_pass') : t('maitian.compiler.gate_fail', { n: visibleErrors.length })}
                </Badge>
                <span style={{ fontSize: 12.5, color: 'var(--fg2)' }}>
                  {t('maitian.compiler.ready_count', { ready: readyBundles.length, total: visibleBundles.length })}
                  {visibleWarnings.length > 0 ? t('maitian.compiler.warn_suffix', { n: visibleWarnings.length }) : ''}
                </span>
              </div>
              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                {detectedForbiddenWords.length > 0 && (
                  <Button size="sm" kind="default" onClick={handleStripForbiddenAndRecompile}>
                    {t('maitian.compiler.btn_strip')}
                  </Button>
                )}
                <Button
                  size="sm"
                  kind="primary"
                  disabled={readyBundles.length === 0}
                  busy={queueing}
                  onClick={() => void handleEnqueue()}
                >
                  {t('maitian.compiler.btn_enqueue', { n: readyBundles.length })}
                </Button>
              </div>
            </div>

            {visibleErrors.length > 0 && (
              <div
                style={{
                  padding: '10px 14px',
                  borderRadius: 10,
                  background: 'color-mix(in srgb, var(--bad, #ef4444) 7%, var(--bg2))',
                  border: '1px solid color-mix(in srgb, var(--bad, #ef4444) 30%, var(--line))',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 6,
                  fontSize: 12.5,
                }}
              >
                <div style={{ fontWeight: 700, color: 'var(--bad, #dc2626)' }}>{t('maitian.compiler.err_list_title')}</div>
                {visibleErrors.map((err, idx) => (
                  <div key={`${err.code || 'err'}-${idx}`}>
                    ❌ <strong>[{err.platform || scopedName} · {err.field || err.code}]</strong> {err.message}
                  </div>
                ))}
              </div>
            )}

            {visibleWarnings.length > 0 && (
              <div style={{ fontSize: 12, color: 'var(--warn, #d97706)', display: 'flex', flexDirection: 'column', gap: 4 }}>
                {visibleWarnings.map((w, idx) => (
                  <div key={`${w.code || 'warn'}-${idx}`}>⚠️ [{w.platform || scopedName}] {w.message}</div>
                ))}
              </div>
            )}

            {queueResult && (
              <div
                style={{
                  padding: '10px 14px',
                  borderRadius: 10,
                  background: 'color-mix(in srgb, var(--ok, #10b981) 9%, var(--bg2))',
                  border: '1px solid color-mix(in srgb, var(--ok, #10b981) 36%, var(--line))',
                  fontSize: 12.5,
                }}
              >
                {t('maitian.compiler.queued_banner', {
                  batch: queueResult.batch_id || '—',
                  created: queueResult.created_count ?? 0,
                  deduped: queueResult.deduped_count ? t('maitian.compiler.queued_dedup', { n: queueResult.deduped_count }) : '',
                  state: queueResult.state ? t('maitian.compiler.queued_state', { state: queueResult.state }) : '',
                })}
              </div>
            )}

            <div className="grid" style={{ '--grid-min': '280px', gap: 12 } as CSSProperties}>
              {visibleBundles.map((b) => {
                const canonicalPid = toCanonicalId(b.platform)
                const choice = COMPILER_PLATFORMS.find((p) => p.id === canonicalPid)
                const acct = resolveAccountIdFor(canonicalPid)
                const coverAdv = b.media_preflight?.cover_advice
                return (
                  <div
                    key={b.platform}
                    className="tile"
                    style={{ display: 'flex', flexDirection: 'column', gap: 8, padding: '12px 14px' }}
                  >
                    <div className="hstack" style={{ justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' }}>
                      <strong style={{ fontSize: 13.5 }}>
                        {choice?.icon || '📌'} {b.platform_name || (choice ? t(choice.labelKey) : b.platform)}
                      </strong>
                      <div className="hstack" style={{ gap: 4 }}>
                        <Badge tone="neutral">{b.publish_type}</Badge>
                        <Badge tone={b.ready ? 'ok' : 'bad'}>{b.ready ? t('maitian.compiler.bundle_ready') : t('maitian.compiler.bundle_blocked')}</Badge>
                      </div>
                    </div>
                    <div style={{ fontSize: 12.5 }}>
                      <span className="muted">{t('maitian.compiler.bundle_title', { len: b.title.length, max: b.limits.title_max_len })}</span>
                      <strong>{b.title || t('maitian.compiler.empty_val')}</strong>
                    </div>
                    <div style={{ fontSize: 12, color: 'var(--fg2)', whiteSpace: 'pre-wrap', maxHeight: 72, overflow: 'auto' }}>
                      {b.body || t('maitian.compiler.empty_body')}
                    </div>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>
                      {t('maitian.compiler.bundle_tags', { len: b.tags.length, max: b.limits.max_tags })}
                      {b.tags.length > 0 ? b.tags.map((tg) => `#${tg}`).join(' ') : t('maitian.compiler.none_tag')}
                    </div>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)', display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                      <span>{t('maitian.compiler.bundle_score', { score: b.compliance?.score ?? 100 })}</span>
                      {b.schedule_display && <span>{t('maitian.compiler.bundle_sched', { val: b.schedule_display })}</span>}
                      {coverAdv && (
                        <span>
                          {t('maitian.compiler.bundle_cover', { w: coverAdv.width ?? 0, h: coverAdv.height ?? 0 })}
                          {coverAdv.advice?.recommended ? t('maitian.compiler.bundle_cover_rec', { rec: coverAdv.advice.recommended }) : ''}
                        </span>
                      )}
                    </div>
                    <div style={{ fontSize: 11.5, color: acct.bound ? 'var(--ok, #10b981)' : 'var(--warn, #d97706)' }}>
                      {t('maitian.compiler.bundle_acct', { label: acct.label })}
                    </div>
                  </div>
                )
              })}
            </div>
          </Stack>
        )}
      </Stack>
    </Card>
  )
}
