import { useEffect, useState } from 'react'
import { ApiError, api } from '../api'
import { useAuth } from '../AuthContext'
import { usePageActive } from '../app/PageActivityContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { toast } from './Toast'
import { Badge, Button } from './ui'
import { getLocaleTag, t, useLang } from '../i18n'

interface DemoCounts {
  accounts?: number
  episodes?: number
  publish_jobs?: number
  funnel_records?: number
  daily_metrics?: number
}

interface DemoStatusResp {
  ok?: boolean
  active?: boolean
  enabled?: boolean
  seeded?: boolean
  demo_mode?: boolean
  db_path?: string
  seeded_at?: string
  counts?: DemoCounts
}

interface DemoSeedResp {
  ok?: boolean
  db_path?: string
  reset?: boolean
  owner_id?: string
  platforms?: string[]
  counts?: DemoCounts
  seeded_at?: string
}

interface SandboxDraft {
  active: boolean
  seededAt: string
  counts: DemoCounts | null
}

const DRAFT_KEY = 'demo.sandbox.banner.v1'
const EMPTY_DRAFT: SandboxDraft = { active: false, seededAt: '', counts: null }

export default function DemoSandboxBanner(props: {
  activePlatform: string
  platformName?: string
  scopedAccountCount: number
  onSandboxChanged?: () => void
}) {
  useLang()
  const { activePlatform, platformName, scopedAccountCount, onSandboxChanged } = props
  const { user } = useAuth()
  const pageActive = usePageActive()
  const isLoggedIn = Boolean(user)
  const userId = user?.id ? String(user.id) : ''
  const isAll = activePlatform === 'all'
  const scopedLabel = platformName || activePlatform

  const [draft, setDraft] = useState<SandboxDraft>(() =>
    readSessionDraft<SandboxDraft>(userId, DRAFT_KEY, EMPTY_DRAFT),
  )
  const [busy, setBusy] = useState<'seed' | 'reset' | 'exit' | ''>('')
  const [hintErr, setHintErr] = useState('')

  useEffect(() => {
    setDraft(readSessionDraft<SandboxDraft>(userId, DRAFT_KEY, EMPTY_DRAFT))
    setHintErr('')
  }, [userId])

  useEffect(() => {
    if (!isLoggedIn || !pageActive) return
    let cancelled = false
    api
      .get<DemoStatusResp>('/api/demo/status')
      .then((res) => {
        if (cancelled || !res) return
        const remoteActive = Boolean(res.active || res.enabled || res.demo_mode)
        if (remoteActive) {
          const next: SandboxDraft = {
            active: true,
            seededAt: String(res.seeded_at || ''),
            counts: res.counts ?? null,
          }
          setDraft(next)
          writeSessionDraft(userId, DRAFT_KEY, next)
        }
      })
      .catch(() => {
        // 静默降级：后端未挂载 /api/demo/status 或网络异常时不阻断主界面
      })
    return () => {
      cancelled = true
    }
  }, [isLoggedIn, pageActive, userId])

  const updateDraft = (next: SandboxDraft) => {
    setDraft(next)
    writeSessionDraft(userId, DRAFT_KEY, next)
  }

  const handleSeed = async (reset: boolean) => {
    setBusy(reset ? 'reset' : 'seed')
    setHintErr('')
    try {
      const res = await api.post<DemoSeedResp>('/api/demo/seed-sandbox', { reset })
      const next: SandboxDraft = {
        active: true,
        seededAt: String(res?.seeded_at || new Date().toLocaleTimeString(getLocaleTag())),
        counts: res?.counts ?? null,
      }
      updateDraft(next)
      toast.success(
        reset ? t('maitian.sandbox.toast.reset') : t('maitian.sandbox.toast.seeded'),
      )
      onSandboxChanged?.()
    } catch (err: unknown) {
      const msg = err instanceof ApiError ? err.message : err instanceof Error ? err.message : String(err)
      setHintErr(msg)
      toast.warn(msg, { title: t('maitian.sandbox.toast.err_title') })
    } finally {
      setBusy('')
    }
  }

  const handleExit = async () => {
    setBusy('exit')
    setHintErr('')
    try {
      await api.post('/api/demo/exit', {}).catch(() => null)
    } finally {
      updateDraft(EMPTY_DRAFT)
      setBusy('')
      toast.info(t('maitian.sandbox.toast.exited'))
      onSandboxChanged?.()
    }
  }

  if (!isLoggedIn) return null
  if (!draft.active && scopedAccountCount > 0) return null

  const bannerStyle = draft.active
    ? {
        padding: '12px 16px',
        borderRadius: 12,
        border: '1px solid color-mix(in srgb, var(--warn, #f59e0b) 48%, var(--line))',
        background: 'linear-gradient(135deg, color-mix(in srgb, var(--warn, #f59e0b) 11%, var(--bg2)), var(--bg2))',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        flexWrap: 'wrap' as const,
        gap: 12,
      }
    : {
        padding: '12px 16px',
        borderRadius: 12,
        border: '1px solid color-mix(in srgb, var(--accent, #6366f1) 36%, var(--line))',
        background: 'linear-gradient(135deg, color-mix(in srgb, var(--accent, #6366f1) 8%, var(--bg2)), var(--bg2))',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        flexWrap: 'wrap' as const,
        gap: 12,
      }

  const activeSummary = isAll
    ? draft.counts
      ? t('maitian.sandbox.summary_all_counts', {
          accounts: draft.counts.accounts ?? 5,
          episodes: draft.counts.episodes ?? 6,
          metrics: draft.counts.daily_metrics ?? 150,
        })
      : t('maitian.sandbox.summary_all_ready')
    : t('maitian.sandbox.summary_plat', { name: scopedLabel })

  const idleDesc = isAll
    ? t('maitian.sandbox.idle_all')
    : t('maitian.sandbox.idle_plat', { name: scopedLabel })

  return (
    <div style={bannerStyle} role="region" aria-label={t('maitian.sandbox.aria')}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 4, minWidth: 0, flex: '1 1 320px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <Badge tone={draft.active ? 'warn' : 'info'}>
            {draft.active ? t('maitian.sandbox.badge_active') : t('maitian.sandbox.badge_idle')}
          </Badge>
          <span style={{ fontSize: 13.5, fontWeight: 700, color: 'var(--fg)' }}>
            {draft.active
              ? isAll
                ? t('maitian.sandbox.title_active_all')
                : t('maitian.sandbox.title_active_plat', { name: scopedLabel })
              : isAll
                ? t('maitian.sandbox.title_idle_all')
                : t('maitian.sandbox.title_idle_plat', { name: scopedLabel })}
          </span>
        </div>
        <div style={{ fontSize: 12, color: 'var(--fg2)', lineHeight: 1.5 }}>
          {draft.active ? activeSummary : idleDesc}
        </div>
        {hintErr && (
          <div style={{ fontSize: 11.5, color: 'var(--warn, #d97706)' }}>
            {t('maitian.sandbox.err_prefix', { msg: hintErr })}
          </div>
        )}
      </div>

      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', flexShrink: 0 }}>
        {!draft.active ? (
          <Button size="sm" kind="primary" busy={busy === 'seed'} onClick={() => void handleSeed(false)}>
            {t('maitian.sandbox.btn_start')}
          </Button>
        ) : (
          <>
            <Button size="sm" kind="default" busy={busy === 'reset'} onClick={() => void handleSeed(true)}>
              {t('maitian.sandbox.btn_reset')}
            </Button>
            <Button size="sm" kind="ghost" busy={busy === 'exit'} onClick={() => void handleExit()}>
              {t('maitian.sandbox.btn_exit')}
            </Button>
          </>
        )}
      </div>
    </div>
  )
}
