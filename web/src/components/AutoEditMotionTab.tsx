import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../AuthContext'
import { usePlatform } from '../PlatformContext'
import { t, useLang } from '../i18n'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { setPublishHandoff } from '../lib/handoffStore'
import { buildPlayableUrl } from '../lib/autoEditTypes'
import { StepWizardBar, StepWizardFooter, type WizardStepDef } from './StepWizard'
import { toast } from './Toast'
import { Badge, Button, Card, ErrorBox, Input, Select } from './ui'

interface MotionScene {
  type: string
  heading: string
  badge?: string
  big_value?: string
  points?: string[]
  narration: string
  emphasis?: string[]
  red_words?: string[]
}

interface MotionScript {
  title: string
  subtitle?: string
  theme: string
  platform: string
  engine?: string
  publish_title?: string
  publish_desc?: string
  hashtags?: string[]
  scenes: MotionScene[]
}

interface MotionJob {
  id: string
  status: string
  stage: string
  progress: number
  message: string
  error?: string
  output_asset_id?: string
  cover_asset_id?: string
  output_signed_url?: string
  cover_signed_url?: string
  duration_s?: number
  audio_mode?: string
  can_swap_bgm?: boolean
  publish_title?: string
  publish_desc?: string
  hashtags?: string[]
}

interface MotionDraft {
  step: string
  topic: string
  contextText: string
  theme: string
  voice: string
  rate: string
  bgmAssetId: string
  bgmVolume: number
  script: MotionScript | null
  activeJobId: string
  lastJob: MotionJob | null
}

const DRAFT_KEY = 'auto-edit-motion-studio.v1'

function emptyDraft(): MotionDraft {
  return {
    step: 'm1_topic',
    topic: '',
    contextText: '',
    theme: 'dark_yellow',
    voice: 'zh-CN-YunxiNeural',
    rate: '+18%',
    bgmAssetId: '',
    bgmVolume: 0.22,
    script: null,
    activeJobId: '',
    lastJob: null,
  }
}

export default function AutoEditMotionTab() {
  useLang()
  const { user } = useAuth()
  const { activePlatform, setActivePlatform } = usePlatform()
  const nav = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const ownerId = user?.id ? String(user.id) : ''
  const targetPlatform = activePlatform && activePlatform !== 'all' ? activePlatform : 'douyin'

  const [draft, setDraft] = useState<MotionDraft>(() => readSessionDraft(ownerId, DRAFT_KEY, emptyDraft()))
  const [themes, setThemes] = useState<{ id: string; name: string }[]>([])
  const [voices, setVoices] = useState<{ id: string; name: string; rate: string }[]>([])
  const [bgms, setBgms] = useState<{ asset_id: string; title: string }[]>([])
  const [historyJobs, setHistoryJobs] = useState<MotionJob[]>([])
  const [busyScript, setBusyScript] = useState(false)
  const [busyRender, setBusyRender] = useState(false)
  const [busySwap, setBusySwap] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    setDraft(readSessionDraft(ownerId, DRAFT_KEY, emptyDraft()))
  }, [ownerId])

  useEffect(() => {
    writeSessionDraft(ownerId, DRAFT_KEY, draft)
  }, [ownerId, draft])

  useEffect(() => {
    const incomingTopic = (searchParams.get('topic') || '').trim()
    if (!incomingTopic) return
    setDraft((prev) => ({ ...prev, topic: incomingTopic, step: 'm1_topic' }))
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev)
      next.delete('topic')
      return next
    }, { replace: true })
  }, [searchParams, setSearchParams])

  useEffect(() => {
    api.get<{ themes?: { id: string; name: string }[]; voices?: { id: string; name: string; rate: string }[]; bgms?: { asset_id: string; title: string }[] }>('/api/auto_edit/motion/templates')
      .then((res) => {
        if (res.themes) setThemes(res.themes)
        if (res.voices) setVoices(res.voices)
        if (res.bgms) setBgms(res.bgms)
      })
      .catch(() => {})
    api.get<{ jobs?: MotionJob[] }>('/api/auto_edit/motion/jobs?limit=10')
      .then((res) => {
        if (Array.isArray(res.jobs)) setHistoryJobs(res.jobs)
      })
      .catch(() => {})
  }, [ownerId])

  useEffect(() => {
    if (!draft.activeJobId) return
    let alive = true
    const timer = window.setInterval(() => {
      if (document.hidden) return
      api.get<{ job?: MotionJob }>(`/api/auto_edit/motion/jobs/${encodeURIComponent(draft.activeJobId)}`)
        .then((res) => {
          if (!alive || !res.job) return
          const j = res.job
          setDraft((prev) => ({
            ...prev,
            lastJob: j,
            activeJobId: j.status === 'done' || j.status === 'error' ? '' : prev.activeJobId,
            step: j.status === 'done' ? 'm4_output' : prev.step,
          }))
          if (j.status === 'done') {
            toast.success(t('liveStd.motion.renderDone'))
            setHistoryJobs((prev) => [j, ...prev.filter((x) => x.id !== j.id)].slice(0, 10))
          }
          if (j.status === 'error') setErr(j.error || j.message || t('liveStd.motion.renderFailed'))
        })
        .catch(() => {})
    }, 1800)
    return () => { alive = false; window.clearInterval(timer) }
  }, [draft.activeJobId])

  const steps: WizardStepDef[] = useMemo(() => [
    { id: 'm1_topic', title: t('liveStd.motion.step1'), done: Boolean(draft.topic.trim() && draft.script) },
    { id: 'm2_script', title: t('liveStd.motion.step2'), done: Boolean(draft.script?.scenes?.length), locked: !draft.script },
    { id: 'm3_render', title: t('liveStd.motion.step3'), done: draft.lastJob?.status === 'done', locked: !draft.script },
    { id: 'm4_output', title: t('liveStd.motion.step4'), done: Boolean(draft.lastJob?.output_asset_id), locked: draft.lastJob?.status !== 'done' },
  ], [draft.topic, draft.script, draft.lastJob])

  const handleGenScript = async () => {
    if (!draft.topic.trim()) return
    setErr(''); setBusyScript(true)
    try {
      const res = await api.post<{ script: MotionScript }>('/api/auto_edit/motion/script', {
        topic: draft.topic.trim(),
        context_text: draft.contextText.trim(),
        platform: targetPlatform,
        theme: draft.theme,
      })
      setDraft((prev) => ({ ...prev, script: res.script, step: 'm2_script' }))
      toast.success(t('liveStd.motion.genDone', { v0: res.script.engine || 'AI', v1: res.script.scenes.length }))
    } catch (e: unknown) {
      setErr(String((e as Error)?.message || e))
    } finally { setBusyScript(false) }
  }

  const handleRender = async () => {
    if (!draft.script) { setErr(t('liveStd.motion.noScript')); return }
    setErr(''); setBusyRender(true)
    try {
      const res = await api.post<{ job_id: string; job: MotionJob }>('/api/auto_edit/motion/render', {
        script: { ...draft.script, theme: draft.theme, platform: targetPlatform },
        voice: draft.voice, rate: draft.rate,
        bgm_asset_id: draft.bgmAssetId, bgm_volume: draft.bgmVolume,
      })
      setDraft((prev) => ({ ...prev, activeJobId: res.job_id, lastJob: res.job, step: 'm3_render' }))
    } catch (e: unknown) {
      setErr(String((e as Error)?.message || e))
    } finally { setBusyRender(false) }
  }

  const handleSwapBgm = async () => {
    if (!draft.lastJob?.id) return
    setErr(''); setBusySwap(true)
    try {
      const res = await api.post<{ job: MotionJob }>('/api/auto_edit/motion/swap_bgm', {
        job_id: draft.lastJob.id, bgm_asset_id: draft.bgmAssetId, bgm_volume: draft.bgmVolume,
      })
      setDraft((prev) => ({ ...prev, lastJob: res.job }))
      toast.success(t('liveStd.motion.swapDone'))
    } catch (e: unknown) {
      setErr(String((e as Error)?.message || e))
    } finally { setBusySwap(false) }
  }

  const handleSendPublish = () => {
    const j = draft.lastJob
    if (!j?.output_asset_id) return
    setPublishHandoff({
      ownerId, platform: targetPlatform, sourceLabel: t('liveStd.motion.tab'),
      title: j.publish_title || draft.script?.publish_title || draft.script?.title || draft.topic,
      desc: j.publish_desc || draft.script?.publish_desc || '',
      tags: j.hashtags || draft.script?.hashtags || [],
      mediaAssetIds: [j.output_asset_id],
      coverAssetId: j.cover_asset_id || undefined,
      mediaType: 'video', source: 'ai_motion',
    })
    if (activePlatform === 'all') setActivePlatform(targetPlatform)
    toast.success(t('liveStd.motion.handoffOk'))
    if (targetPlatform === 'douyin') nav('/content?tab=publish')
    else if (targetPlatform === 'xiaohongshu') nav('/platform-hub?tab=editor')
    else nav('/platform-hub')
  }

  const updateScene = (idx: number, patch: Partial<MotionScene>) => {
    if (!draft.script) return
    const next = draft.script.scenes.map((s, i) => (i === idx ? { ...s, ...patch } : s))
    setDraft((prev) => ({ ...prev, script: prev.script ? { ...prev.script, scenes: next } : null }))
  }

  const curJob = draft.lastJob
  const themeOpts = (themes.length ? themes : [{ id: 'dark_yellow', name: 'dark_yellow' }]).map((x) => ({ value: x.id, label: x.name }))
  const voiceOpts = (voices.length ? voices : [{ id: 'zh-CN-YunxiNeural', name: 'zh-CN-YunxiNeural' }]).map((x) => ({ value: x.id, label: x.name }))
  const bgmOpts = [{ value: '', label: t('liveStd.motion.noBgm') }, ...bgms.map((b) => ({ value: b.asset_id, label: b.title }))]

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <StepWizardBar
        flowKey="auto-edit-motion-studio"
        steps={steps}
        activeId={draft.step}
        onChange={(id) => setDraft((prev) => ({ ...prev, step: id }))}
        allowFreeMode
      />
      {err ? <ErrorBox error={err} /> : null}
      {draft.step === 'm1_topic' ? (
        <Card title={t('liveStd.motion.step1')}>
          <div style={{ display: 'grid', gap: 12 }}>
            <div>
              <label className="hint">{t('liveStd.motion.topicLabel')}</label>
              <Input value={draft.topic} onChange={(v) => setDraft((p) => ({ ...p, topic: v }))} placeholder={t('liveStd.motion.topicPlaceholder')} />
            </div>
            <div>
              <label className="hint">{t('liveStd.motion.ctxLabel')}</label>
              <textarea className="input" rows={3} value={draft.contextText} onChange={(e) => setDraft((p) => ({ ...p, contextText: e.target.value }))} placeholder={t('liveStd.motion.ctxPlaceholder')} />
            </div>
            <div className="row" style={{ gap: 12, flexWrap: 'wrap', alignItems: 'flex-end' }}>
              <div style={{ minWidth: 220 }}>
                <label className="hint">{t('liveStd.motion.themeLabel')}</label>
                <Select value={draft.theme} onChange={(v) => setDraft((p) => ({ ...p, theme: v }))} options={themeOpts} />
              </div>
              <Button kind="primary" busy={busyScript} disabled={!draft.topic.trim()} onClick={handleGenScript}>
                {busyScript ? t('liveStd.motion.genBusy') : t('liveStd.motion.genScript')}
              </Button>
            </div>
          </div>
        </Card>
      ) : null}
      {draft.step === 'm2_script' ? (
        <Card title={t('liveStd.motion.scenesTitle')} actions={draft.script?.engine ? <Badge tone="ok">{draft.script.engine}</Badge> : null}>
          {draft.script ? (
            <div style={{ display: 'grid', gap: 10 }}>
              <Input value={draft.script.title} onChange={(v) => setDraft((p) => ({ ...p, script: p.script ? { ...p.script, title: v } : null }))} />
              {draft.script.scenes.map((sc, i) => (
                <div key={i} style={{ padding: 10, border: '1px solid var(--line-soft)', borderRadius: 8, display: 'grid', gap: 6 }}>
                  <div className="row" style={{ gap: 8 }}>
                    <Badge tone="neutral">#{i + 1} {sc.type}</Badge>
                    <Input value={sc.heading} onChange={(v) => updateScene(i, { heading: v })} />
                  </div>
                  <textarea className="input" rows={2} value={sc.narration} onChange={(e) => updateScene(i, { narration: e.target.value })} />
                </div>
              ))}
            </div>
          ) : <div className="hint">{t('liveStd.motion.noScript')}</div>}
        </Card>
      ) : null}
      {draft.step === 'm3_render' ? (
        <Card title={t('liveStd.motion.step3')}>
          <div style={{ display: 'grid', gap: 12 }}>
            <div className="row" style={{ gap: 12, flexWrap: 'wrap' }}>
              <div style={{ minWidth: 220 }}>
                <label className="hint">{t('liveStd.motion.voiceLabel')}</label>
                <Select value={draft.voice} onChange={(v) => setDraft((p) => ({ ...p, voice: v }))} options={voiceOpts} />
              </div>
              <div style={{ minWidth: 240 }}>
                <label className="hint">{t('liveStd.motion.bgmLabel')}</label>
                <Select value={draft.bgmAssetId} onChange={(v) => setDraft((p) => ({ ...p, bgmAssetId: v }))} options={bgmOpts} />
              </div>
            </div>
            <Button kind="primary" busy={busyRender || Boolean(draft.activeJobId)} disabled={!draft.script} onClick={handleRender}>
              {draft.activeJobId ? t('liveStd.motion.rendering', { v0: Math.round((curJob?.progress || 0) * 100) }) : t('liveStd.motion.startRender')}
            </Button>
            {curJob ? <div className="hint">{curJob.stage}: {curJob.message} ({Math.round((curJob.progress || 0) * 100)}%)</div> : null}
            {curJob?.status === 'error' ? (
              <Button kind="ghost" size="sm" onClick={handleRender}>{t('liveStd.motion.retryRender')}</Button>
            ) : null}
          </div>
        </Card>
      ) : null}
      {draft.step === 'm4_output' ? (
        <Card title={t('liveStd.motion.step4')} actions={curJob?.audio_mode ? <Badge tone="ok">{curJob.audio_mode}</Badge> : null}>
          <div style={{ display: 'grid', gap: 12 }}>
            <div className="row" style={{ gap: 16, flexWrap: 'wrap', alignItems: 'flex-start' }}>
              {curJob?.output_signed_url ? (
                <div>
                  <div className="hint" style={{ marginBottom: 4 }}>{t('liveStd.motion.videoPreview')}</div>
                  <video src={buildPlayableUrl(curJob.output_signed_url)} controls style={{ width: 240, borderRadius: 10 }} />
                </div>
              ) : null}
              {curJob?.cover_signed_url ? (
                <div>
                  <div className="hint" style={{ marginBottom: 4 }}>{t('liveStd.motion.coverPreview')}</div>
                  <img src={buildPlayableUrl(curJob.cover_signed_url)} alt="cover" style={{ width: 180, borderRadius: 10 }} />
                </div>
              ) : null}
              <div style={{ flex: '1 1 260px', display: 'grid', gap: 8 }}>
                <div className="hint">{t('liveStd.motion.pubTitle')}: <strong>{curJob?.publish_title || draft.script?.publish_title}</strong></div>
                <div className="hint">{t('liveStd.motion.pubDesc')}: {curJob?.publish_desc || draft.script?.publish_desc}</div>
                <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
                  {curJob?.can_swap_bgm ? (
                    <>
                      <Select value={draft.bgmAssetId} onChange={(v) => setDraft((p) => ({ ...p, bgmAssetId: v }))} options={bgmOpts} />
                      <Button kind="ghost" busy={busySwap} onClick={handleSwapBgm}>{t('liveStd.motion.swapBgm')}</Button>
                    </>
                  ) : null}
                  <Button kind="primary" disabled={!curJob?.output_asset_id} onClick={handleSendPublish}>{t('liveStd.motion.sendPublish')}</Button>
                </div>
              </div>
            </div>
          </div>
        </Card>
      ) : null}
      {historyJobs.length > 0 ? (
        <Card title={t('liveStd.motion.historyTitle')}>
          <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
            {historyJobs.map((hj) => (
              <Button
                key={hj.id}
                size="sm"
                kind={curJob?.id === hj.id ? 'primary' : 'ghost'}
                onClick={() => setDraft((p) => ({ ...p, lastJob: hj, step: hj.status === 'done' ? 'm4_output' : p.step }))}
              >
                {(hj.publish_title || hj.id).slice(0, 18)} · {hj.status}
              </Button>
            ))}
          </div>
        </Card>
      ) : null}
      <StepWizardFooter
        flowKey="auto-edit-motion-studio"
        steps={steps}
        activeId={draft.step}
        onChange={(id) => setDraft((p) => ({ ...p, step: id }))}
      />
    </div>
  )
}
