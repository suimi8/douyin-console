import { t, useLang } from '../i18n'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../AuthContext'
import { usePlatform } from '../PlatformContext'
import { usePageActive } from '../app/PageActivityContext'
import { setPublishHandoff } from '../lib/handoffStore'
import { toast } from './Toast'
import { Badge, Button, Card, Empty, ErrorBox, Input, Loading, Modal, Select, Toggle, ago } from './ui'
import type { Tone } from './ui'
import {
  ASPECT_OPTIONS,
  AUTO_EDIT_MODES,
  BANNER_STYLE_OPTIONS,
  ENGINE_OPTIONS,
  REFRAME_OPTIONS,
  SUBTITLE_STYLE_OPTIONS,
  buildPlayableUrl,
  fmtSec,
  platformDisplayName,
  type AutoEditSourceItem,
} from '../lib/autoEditTypes'
import '../styles/auto-edit.css'

export interface AutoEditAutopilotTabProps {
  onOpenProject: (projectId: string) => void
}

interface AutopilotConfig {
  enabled: boolean
  auto_record_on_live: boolean
  auto_edit_on_segment: boolean
  mode: string
  platform: string
  aspect_ratio: string
  reframe_mode: string
  engine: string
  subtitle_style: string
  banner_enabled: boolean
  banner_style: string
  bgm_asset_id: string
  bgm_volume: number
  min_segment_s: number
  min_speech_ratio: number
  min_speech_chars: number
  force_software: boolean
}

interface AutopilotRun {
  id: string
  segment_id: string
  room_id: string
  anchor: string
  status: string
  score: number
  decision_reason: string
  project_id: string
  output_asset_id: string
  output_signed_url: string
  duration_s: number
  subtitles_count: number
  created_at: number
  updated_at: number
}

const DEFAULT_CFG: AutopilotConfig = {
  enabled: false,
  auto_record_on_live: true,
  auto_edit_on_segment: true,
  mode: 'highlight',
  platform: 'douyin',
  aspect_ratio: 'auto',
  reframe_mode: 'auto',
  engine: 'auto',
  subtitle_style: 'viral_yellow',
  banner_enabled: true,
  banner_style: 'viral_gold',
  bgm_asset_id: '',
  bgm_volume: 0.18,
  min_segment_s: 12,
  min_speech_ratio: 0.15,
  min_speech_chars: 10,
  force_software: false,
}

function runStatusMeta(status: string): { label: string; tone: Tone } {
  switch ((status || '').toLowerCase()) {
    case 'queued': return { label: t('liveStd.k0647'), tone: 'neutral' }
    case 'judging': return { label: t('liveStd.k0646'), tone: 'info' }
    case 'analyzing': return { label: t('liveStd.k0645'), tone: 'info' }
    case 'rendering': return { label: t('liveStd.k0644'), tone: 'info' }
    case 'done': return { label: t('liveStd.k0643'), tone: 'ok' }
    case 'skipped': return { label: t('liveStd.k0642'), tone: 'warn' }
    case 'failed': return { label: t('liveStd.k0641'), tone: 'bad' }
    default: return { label: status || t('liveStd.k0042'), tone: 'neutral' }
  }
}

export default function AutoEditAutopilotTab({ onOpenProject }: AutoEditAutopilotTabProps) {
  const [lang] = useLang()
  const { user } = useAuth()
  const navigate = useNavigate()
  const { activePlatform, platforms, setActivePlatform } = usePlatform()
  const pageActive = usePageActive()
  const userId = user?.id ? String(user.id) : ''
  const isSpecificPlatform = Boolean(activePlatform && activePlatform !== 'all')
  const lockedPlatform = isSpecificPlatform ? activePlatform : ''

  const [cfg, setCfg] = useState<AutopilotConfig>(DEFAULT_CFG)
  const [runs, setRuns] = useState<AutopilotRun[]>([])
  const [sources, setSources] = useState<AutoEditSourceItem[]>([])
  const [recRunning, setRecRunning] = useState(0)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [triggerBusy, setTriggerBusy] = useState(false)
  const [testSourceKey, setTestSourceKey] = useState('')
  const [previewRun, setPreviewRun] = useState<AutopilotRun | null>(null)
  const [error, setError] = useState<unknown>(null)

  const loadAll = useCallback(async (silent = false) => {
    if (!userId) return
    if (!silent) setLoading(true)
    try {
      const [cRes, rRes, sRes] = await Promise.all([
        api.get<{ config?: AutopilotConfig; recorder_running?: number }>('/api/auto_edit/autopilot/config'),
        api.get<{ runs?: AutopilotRun[] }>('/api/auto_edit/autopilot/runs?limit=40'),
        api.get<{ items?: AutoEditSourceItem[] }>('/api/auto_edit/sources?limit=100'),
      ])
      if (cRes?.config) {
        setCfg({ ...DEFAULT_CFG, ...cRes.config, platform: lockedPlatform || cRes.config.platform || 'douyin' })
      }
      setRecRunning(Number(cRes?.recorder_running || 0))
      setRuns(Array.isArray(rRes?.runs) ? rRes.runs : [])
      setSources(Array.isArray(sRes?.items) ? sRes.items : [])
      setError(null)
    } catch (err) {
      if (!silent) setError(err)
    } finally {
      if (!silent) setLoading(false)
    }
  }, [userId, lockedPlatform])

  useEffect(() => {
    void loadAll(false)
  }, [loadAll])

  const hasActiveRuns = useMemo(
    () => runs.some((r) => ['queued', 'judging', 'analyzing', 'rendering'].includes(r.status)),
    [runs],
  )

  useEffect(() => {
    if (!pageActive || !userId) return
    const ms = hasActiveRuns ? 2500 : 10000
    const id = window.setInterval(() => void loadAll(true), ms)
    return () => window.clearInterval(id)
  }, [pageActive, userId, hasActiveRuns, loadAll])

  const saveConfig = async (next: AutopilotConfig, showToast = true) => {
    setCfg(next)
    setSaving(true)
    setError(null)
    try {
      const res = await api.put<{ config?: AutopilotConfig }>('/api/auto_edit/autopilot/config', next)
      if (res?.config) setCfg({ ...DEFAULT_CFG, ...res.config })
      if (showToast) toast.success(next.enabled ? t('liveStd.k0640') : t('liveStd.k0639'))
    } catch (err) {
      setError(err)
    } finally {
      setSaving(false)
    }
  }

  const handleTriggerOnce = async () => {
    if (!testSourceKey) {
      toast.warn(t('liveStd.k0638'))
      return
    }
    const [stype, id] = testSourceKey.split(':')
    setTriggerBusy(true)
    setError(null)
    try {
      await api.post('/api/auto_edit/autopilot/trigger', {
        segment_id: stype === 'recording_segment' ? id : '',
        asset_id: stype === 'media_asset' ? id : '',
      })
      toast.success(t('liveStd.k0637'))
      void loadAll(true)
    } catch (err) {
      setError(err)
    } finally {
      setTriggerBusy(false)
    }
  }

  const handleDeliver = (run: AutopilotRun) => {
    if (!userId || !run.output_asset_id) return
    const plat = lockedPlatform || cfg.platform || 'douyin'
    setPublishHandoff({
      ownerId: userId,
      platform: plat,
      sourceLabel: t('liveStd.k0636'),
      source: 'live_auto_edit',
      title: t('liveStd.k0634', { v0: run.anchor || run.room_id || t('liveStd.k0635') }),
      mediaAssetIds: [run.output_asset_id],
      mediaType: 'video',
    })
    if (activePlatform === 'all') setActivePlatform(plat)
    toast.success(t('liveStd.k0633', { v0: platformDisplayName(plat) }))
    if (plat === 'douyin') navigate('/content?tab=publish')
    else if (plat === 'xiaohongshu') navigate('/platform-hub?tab=editor')
    else navigate('/platform-hub')
  }

  const audioSources = useMemo(() => sources.filter((s) => s.kind === 'audio'), [sources])
  const videoSources = useMemo(() => sources.filter((s) => s.kind === 'video'), [sources])
  const platformOptions = useMemo(() => {
    const fb = [
      { value: 'douyin', label: t('liveStd.k0543') },
      { value: 'xiaohongshu', label: t('liveStd.k0547') },
      { value: 'bilibili', label: t('liveStd.k0546') },
      { value: 'kuaishou', label: t('liveStd.k0545') },
      { value: 'wechat_channels', label: t('liveStd.k0544') },
    ]
    const opts = (platforms || []).filter((p) => p.platform_id && p.platform_id !== 'all')
      .map((p) => ({ value: p.platform_id, label: p.name || platformDisplayName(p.platform_id) }))
    return opts.length > 0 ? opts : fb
  }, [platforms, lang])

  if (loading && runs.length === 0) return <Loading label={t('liveStd.k0632')} />

  return (
    <div className="ae-shell">
      <div className="ae-cap-bar">
        <div className="ae-cap-pills">
          <span className={`ae-cap-pill ${cfg.enabled ? 'is-ok' : 'is-warn'}`}>
            {cfg.enabled ? t('liveStd.k0631') : t('liveStd.k0630')}
          </span>
          <span className={`ae-cap-pill ${recRunning > 0 ? 'is-info' : ''}`}>
            {t('liveStd.k0629')}{recRunning} {t('liveStd.k0628')}
          </span>
          <span className="ae-cap-pill">
            {t('liveStd.k0627')}
          </span>
        </div>
        <div className="ae-stat-strip">
          <Button size="sm" kind="ghost" onClick={() => navigate('/recordings')}>{t('liveStd.k0626')}</Button>
          <Button size="sm" kind="ghost" onClick={() => void loadAll(false)}>{t('liveStd.k0625')}</Button>
        </div>
      </div>

      <ErrorBox error={error} onClose={() => setError(null)} />

      <Card
        title={t('liveStd.k0624')}
        subtitle={t('liveStd.k0623')}
        actions={
          <Button size="sm" kind="primary" busy={saving} onClick={() => void saveConfig(cfg, true)}>
            {t('liveStd.k0622')}
          </Button>
        }
      >
        <div className="ae-config-grid">
          <div className="ae-field" style={{ gridColumn: '1 / -1' }}>
            <div className="ae-handoff-actions">
              <Toggle
                checked={cfg.enabled}
                onChange={(v) => void saveConfig({ ...cfg, enabled: v }, true)}
                label={t('liveStd.k0621')}
              />
              <Toggle
                checked={cfg.auto_record_on_live}
                onChange={(v) => setCfg({ ...cfg, auto_record_on_live: v })}
                label={t('liveStd.k0620')}
              />
              <Toggle
                checked={cfg.auto_edit_on_segment}
                onChange={(v) => setCfg({ ...cfg, auto_edit_on_segment: v })}
                label={t('liveStd.k0619')}
              />
            </div>
          </div>

          <div className="ae-field">
            <span className="ae-field-label">{t('liveStd.k0618')}</span>
            <Select value={cfg.mode} onChange={(v) => setCfg({ ...cfg, mode: v })} options={AUTO_EDIT_MODES.map((m) => ({ value: m.id, label: m.title }))} />
          </div>
          <div className="ae-field">
            <span className="ae-field-label">{t('liveStd.k0617')}</span>
            <Select value={cfg.aspect_ratio || 'auto'} onChange={(v) => setCfg({ ...cfg, aspect_ratio: v })} options={ASPECT_OPTIONS} />
          </div>
          <div className="ae-field">
            <span className="ae-field-label">{t('liveStd.k0616')}</span>
            <Select value={cfg.reframe_mode || 'auto'} onChange={(v) => setCfg({ ...cfg, reframe_mode: v })} options={REFRAME_OPTIONS} />
          </div>
          <div className="ae-field">
            <span className="ae-field-label">{t('liveStd.k0615')}</span>
            <Select value={cfg.engine || 'auto'} onChange={(v) => setCfg({ ...cfg, engine: v })} options={ENGINE_OPTIONS} />
          </div>
          <div className="ae-field">
            <span className="ae-field-label">{t('liveStd.k0614')}</span>
            <Select value={cfg.subtitle_style} onChange={(v) => setCfg({ ...cfg, subtitle_style: v })} options={SUBTITLE_STYLE_OPTIONS} />
          </div>
          <div className="ae-field">
            <span className="ae-field-label">{t('liveStd.k0613')}</span>
            {isSpecificPlatform ? (
              <Badge tone="ok">{platformDisplayName(lockedPlatform)}{t('liveStd.k0612')}</Badge>
            ) : (
              <Select value={cfg.platform} onChange={(v) => setCfg({ ...cfg, platform: v })} options={platformOptions} />
            )}
          </div>
          <div className="ae-field">
            <span className="ae-field-label">{t('liveStd.k0611')}</span>
            <Select
              value={cfg.bgm_asset_id}
              onChange={(v) => setCfg({ ...cfg, bgm_asset_id: v })}
              options={[
                { value: '', label: t('liveStd.k0610') },
                ...audioSources.map((a) => ({ value: a.asset_id, label: `${a.title} (${fmtSec(a.duration_s)})` })),
              ]}
            />
          </div>
          <div className="ae-field">
            <span className="ae-field-label">{t('liveStd.k0609')}</span>
            <Select value={cfg.banner_style} onChange={(v) => setCfg({ ...cfg, banner_style: v })} options={BANNER_STYLE_OPTIONS} />
          </div>
          <div className="ae-field">
            <span className="ae-field-label">{t('liveStd.k0608')}</span>
            <Input type="number" value={String(cfg.min_segment_s)} onChange={(v) => setCfg({ ...cfg, min_segment_s: Math.max(5, Number(v) || 12) })} />
          </div>
          <div className="ae-field">
            <span className="ae-field-label">{t('liveStd.k0607')}</span>
            <Input type="number" value={String(cfg.min_speech_ratio)} onChange={(v) => setCfg({ ...cfg, min_speech_ratio: Math.max(0.05, Math.min(0.9, Number(v) || 0.15)) })} />
          </div>
          <div className="ae-field">
            <span className="ae-field-label">{t('liveStd.k0606')}</span>
            <Input type="number" value={String(cfg.min_speech_chars)} onChange={(v) => setCfg({ ...cfg, min_speech_chars: Math.max(0, Number(v) || 10) })} />
          </div>
          <div className="ae-field" style={{ gridColumn: '1 / -1' }}>
            <div className="ae-handoff-actions">
              <Toggle checked={cfg.banner_enabled} onChange={(v) => setCfg({ ...cfg, banner_enabled: v })} label={t('liveStd.k0605')} />
              <Toggle checked={cfg.force_software} onChange={(v) => setCfg({ ...cfg, force_software: v })} label={t('liveStd.k0604')} />
            </div>
          </div>
        </div>
      </Card>

      <Card
        title={t('liveStd.k0603')}
        actions={
          <div className="ae-handoff-actions">
            <Select
              value={testSourceKey}
              onChange={setTestSourceKey}
              options={[
                { value: '', label: videoSources.length ? t('liveStd.k0602') : t('liveStd.k0601') },
                ...videoSources.map((s) => ({
                  value: `${s.source_type}:${s.segment_id || s.asset_id}`,
                  label: `${s.source_type === 'recording_segment' ? t('liveStd.k0600') : t('liveStd.k0599')} ${s.title} (${fmtSec(s.duration_s)})`,
                })),
              ]}
            />
            <Button size="sm" kind="primary" busy={triggerBusy} disabled={!testSourceKey} onClick={() => void handleTriggerOnce()}>
              {t('liveStd.k0598')}
            </Button>
          </div>
        }
      >
        {runs.length === 0 ? (
          <Empty label={t('liveStd.k0597')} hint={t('liveStd.k0596')} />
        ) : (
          <div className="ae-project-grid">
            {runs.map((run) => {
              const meta = runStatusMeta(run.status)
              return (
                <div key={run.id} className="ae-project-card">
                  <div className="ae-project-card-hd">
                    <div className="ae-project-title">{run.anchor || run.room_id || run.segment_id}</div>
                    <Badge tone={meta.tone}>{meta.label}</Badge>
                  </div>
                  <div className="ae-project-meta">
                    {run.score > 0 && <Badge tone={run.score >= 70 ? 'ok' : 'info'}>{t('liveStd.k0595')} {run.score.toFixed(0)}</Badge>}
                    {run.duration_s > 0 && <span>{t('liveStd.k0594')} {fmtSec(run.duration_s)}</span>}
                    {run.subtitles_count > 0 && <span>{t('liveStd.k0593')} {run.subtitles_count} {t('liveStd.k0592')}</span>}
                    <span>{ago(run.updated_at || run.created_at)}</span>
                  </div>
                  <div className="muted" style={{ fontSize: 12, lineHeight: 1.45 }}>{run.decision_reason}</div>
                  <div className="ae-project-actions">
                    {run.output_signed_url && (
                      <Button size="sm" kind="primary" onClick={() => setPreviewRun(run)}>{t('liveStd.k0591')}</Button>
                    )}
                    {run.project_id && (
                      <Button size="sm" kind="ghost" onClick={() => onOpenProject(run.project_id)}>{t('liveStd.k0590')}</Button>
                    )}
                    {run.output_asset_id && (
                      <Button size="sm" kind="ghost" onClick={() => handleDeliver(run)}>
                        {t('liveStd.k0589')}{platformDisplayName(lockedPlatform || cfg.platform)}{t('liveStd.k0588')}
                      </Button>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </Card>

      <Modal open={Boolean(previewRun)} onClose={() => setPreviewRun(null)} title={t('liveStd.k0587', { v0: previewRun?.anchor || '' })}>
        {previewRun?.output_signed_url && (
          <video
            src={buildPlayableUrl(previewRun.output_signed_url)}
            controls
            autoPlay
            style={{ width: '100%', maxHeight: '68vh', borderRadius: 8, background: '#000' }}
          />
        )}
      </Modal>
    </div>
  )
}
