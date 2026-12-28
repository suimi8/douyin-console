import { t, useLang } from '../i18n'
import { useMemo, useRef, useState } from 'react'
import { Badge, Button, Card, Input, Select, Textarea, Toggle } from './ui'
import { toast } from './Toast'
import {
  BANNER_STYLE_OPTIONS,
  FILLER_LINE_RE,
  REFRAME_OPTIONS,
  SUBTITLE_STYLE_OPTIONS,
  TTS_RATE_OPTIONS,
  TTS_VOICE_OPTIONS,
  buildPlayableUrl,
  fmtSec,
  isJobActive,
  platformDisplayName,
  type AspectRatio,
  type AiDirectorAnalysis,
  type AutoEditJobState,
  type AutoEditSourceItem,
  type EdlBannerConfig,
  type EdlBgmConfig,
  type EdlClip,
  type EdlSubtitle,
  type EdlTtsConfig,
  type ReframeMode,
} from '../lib/autoEditTypes'

export interface AutoEditStepEditProps {
  clips: EdlClip[]
  onChangeClips: (next: EdlClip[]) => void
  subtitles: EdlSubtitle[]
  onChangeSubtitles: (next: EdlSubtitle[]) => void
  subtitleStyle: string
  onChangeSubtitleStyle: (style: string) => void
  banner: EdlBannerConfig
  onChangeBanner: (next: EdlBannerConfig) => void
  bgm: EdlBgmConfig
  onChangeBgm: (next: EdlBgmConfig) => void
  tts: EdlTtsConfig
  onChangeTts: (next: EdlTtsConfig) => void
  aiAnalysis?: AiDirectorAnalysis | null
  audioSources: AutoEditSourceItem[]
  platform: string
  aspectRatio: AspectRatio
  proxyUrl: string
  proxyJob: AutoEditJobState | null
  saving: boolean
  ttsBusy: boolean
  ttsAvailable: boolean
  onSaveDraft: () => void
  onRenderProxy: () => void
  onCancelProxy: () => void
  onSynthesizeTts: () => void
  onUploadAudio: (files: File[]) => void
}

const SUB_PREVIEW_CSS: Record<string, { color: string; bg: string; stroke: string }> = {
  viral_yellow: { color: '#FFE500', bg: 'transparent', stroke: '0 2px 6px #000, 0 0 2px #000' },
  clean_white: { color: '#FFFFFF', bg: 'transparent', stroke: '0 2px 5px #000' },
  neon_cyan: { color: '#00F2FF', bg: 'transparent', stroke: '0 2px 6px #001020' },
  warm_gold: { color: '#FFD733', bg: 'transparent', stroke: '0 2px 6px #101020' },
  minimal_box: { color: '#FFE500', bg: 'rgba(0,0,0,0.68)', stroke: 'none' },
}

const BANNER_PREVIEW_CSS: Record<string, { bg: string; border: string; title: string; sub: string }> = {
  viral_gold: { bg: 'linear-gradient(180deg, rgba(34,24,14,.92), rgba(16,12,8,.95))', border: '#FFCC33', title: '#FFE05C', sub: '#F5F5F5' },
  crimson_hot: { bg: 'linear-gradient(180deg, rgba(168,20,38,.94), rgba(96,10,22,.96))', border: '#FFD76E', title: '#FFFFFF', sub: '#FFE6AA' },
  cyber_blue: { bg: 'linear-gradient(180deg, rgba(14,34,68,.92), rgba(8,16,38,.95))', border: '#38E0FF', title: '#E6FCFF', sub: '#96E4FF' },
  xiaohongshu_pink: { bg: 'linear-gradient(180deg, rgba(255,246,248,.95), rgba(255,232,238,.96))', border: '#FF2D55', title: '#26141C', sub: '#D72648' },
  clean_dark: { bg: 'linear-gradient(180deg, rgba(28,30,36,.92), rgba(16,18,22,.95))', border: '#D2D7E1', title: '#FFFFFF', sub: '#C8D0DC' },
}

export default function AutoEditStepEdit(props: AutoEditStepEditProps) {
  useLang()
  const {
    clips, onChangeClips, subtitles, onChangeSubtitles,
    subtitleStyle, onChangeSubtitleStyle, banner, onChangeBanner,
    bgm, onChangeBgm, tts, onChangeTts, aiAnalysis, audioSources, platform,
    aspectRatio, proxyUrl, proxyJob, saving, ttsBusy, ttsAvailable,
    onSaveDraft, onRenderProxy, onCancelProxy, onSynthesizeTts, onUploadAudio,
  } = props

  const videoRef = useRef<HTMLVideoElement | null>(null)
  const audioInputRef = useRef<HTMLInputElement | null>(null)
  const [selectedClipIdx, setSelectedClipIdx] = useState(0)
  const [currentTime, setCurrentTime] = useState(0)
  const [showSafeZone, setShowSafeZone] = useState(true)

  const safeIdx = Math.min(selectedClipIdx, Math.max(0, clips.length - 1))
  const selectedClip = clips[safeIdx] || null

  const activeClips = useMemo(() => clips.filter((c) => !c.deleted), [clips])
  const totalDuration = useMemo(
    () => activeClips.reduce((acc, c) => acc + Math.max(0.1, c.trim_end - c.trim_start), 0),
    [activeClips],
  )
  const activeSubs = useMemo(() => subtitles.filter((s) => !s.deleted), [subtitles])

  const liveSubtitle = useMemo(() => {
    return activeSubs.find((s) => currentTime >= s.start && currentTime <= s.end) || activeSubs[0] || null
  }, [activeSubs, currentTime])

  const previewVideoSrc = useMemo(() => {
    if (proxyUrl) return buildPlayableUrl(proxyUrl)
    const fallbackUrl = selectedClip?.signed_url || activeClips[0]?.signed_url || ''
    return buildPlayableUrl(fallbackUrl)
  }, [proxyUrl, selectedClip, activeClips])

  const seekVideo = (sec: number) => {
    const v = videoRef.current
    if (!v) return
    try {
      v.currentTime = Math.max(0, sec)
      setCurrentTime(Math.max(0, sec))
    } catch { /* ignore seek before metadata */ }
  }

  const updateSub = (idx: number, patch: Partial<EdlSubtitle>) => {
    onChangeSubtitles(subtitles.map((s, i) => (i === idx ? { ...s, ...patch } : s)))
  }

  const addSubtitleRow = () => {
    const lastEnd = subtitles.length > 0 ? subtitles[subtitles.length - 1].end : 0
    const start = Number(lastEnd.toFixed(2))
    const end = Number((start + 2.5).toFixed(2))
    onChangeSubtitles([
      ...subtitles,
      { id: `sub_${Date.now()}`, start, end, text: t('liveStd.k0739') },
    ])
  }

  const cleanFillerSubtitles = () => {
    let hit = 0
    const next = subtitles.map((s) => {
      if (!s.deleted && FILLER_LINE_RE.test(s.text.trim())) {
        hit += 1
        return { ...s, deleted: true }
      }
      return s
    })
    if (hit === 0) {
      toast.info(t('liveStd.k0738'))
      return
    }
    onChangeSubtitles(next)
    toast.success(t('liveStd.k0737', { v0: hit }))
  }

  const restoreAllSubtitles = () => {
    onChangeSubtitles(subtitles.map((s) => ({ ...s, deleted: false })))
  }

  const updateClip = (idx: number, patch: Partial<EdlClip>) => {
    onChangeClips(clips.map((c, i) => (i === idx ? { ...c, ...patch } : c)))
  }

  const moveClip = (idx: number, delta: -1 | 1) => {
    const target = idx + delta
    if (target < 0 || target >= clips.length) return
    const next = [...clips]
    const [item] = next.splice(idx, 1)
    next.splice(target, 0, item)
    onChangeClips(next)
    setSelectedClipIdx(target)
  }

  const nudgeClipEdge = (idx: number, edge: 'trim_start' | 'trim_end', delta: number) => {
    const c = clips[idx]
    if (!c) return
    const maxDur = Math.max(0.5, c.duration_s || c.trim_end || 10)
    if (edge === 'trim_start') {
      const val = Math.max(0, Math.min(c.trim_end - 0.2, Number((c.trim_start + delta).toFixed(2))))
      updateClip(idx, { trim_start: val })
    } else {
      const val = Math.max(c.trim_start + 0.2, Math.min(maxDur, Number((c.trim_end + delta).toFixed(2))))
      updateClip(idx, { trim_end: val })
    }
  }

  const subStyleCss = SUB_PREVIEW_CSS[subtitleStyle] || SUB_PREVIEW_CSS.viral_yellow
  const banStyleCss = BANNER_PREVIEW_CSS[banner.style] || BANNER_PREVIEW_CSS.viral_gold
  const proxyBusy = isJobActive(proxyJob)

  return (
    <div className="ae-edit-layout">
      <div className="ae-edit-left">
        {/* 0. AI 导演内容理解与剪辑方案报告 */}
        {aiAnalysis && (
          <Card
            title={t('liveStd.k0736')}
            actions={
              <div className="ae-stat-strip">
                <Badge tone="info">{aiAnalysis.genre || t('liveStd.k0735')}</Badge>
                {aiAnalysis.metrics?.cuts_count ? (
                  <Badge tone="ok">{aiAnalysis.metrics.cuts_count} {t('liveStd.k0734')}</Badge>
                ) : null}
                {aiAnalysis.metrics?.hook_added ? <Badge tone="warn">{t('liveStd.k0733')}</Badge> : null}
              </div>
            }
          >
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, fontSize: 12.5, lineHeight: 1.55 }}>
              <div><strong>{t('liveStd.k0732')}</strong>{aiAnalysis.summary}</div>
              <div><strong>{t('liveStd.k0731')}</strong>{aiAnalysis.edit_strategy}</div>
              {aiAnalysis.metrics && (
                <div className="muted" style={{ fontSize: 11.5 }}>
                  {t('liveStd.k0730')} {aiAnalysis.metrics.orig_duration_s ?? 0}{t('liveStd.k0729')} {aiAnalysis.metrics.edited_duration_s ?? 0}s
                  {aiAnalysis.metrics.cut_saved_s ? t('liveStd.k0728', { v0: aiAnalysis.metrics.cut_saved_s }) : ''}
                  {' · '}{t('liveStd.k0727')} {aiAnalysis.metrics.audio_peaks_count ?? 0} {t('liveStd.k0724')}
                  {' · '}{t('liveStd.k0726')} {aiAnalysis.metrics.scene_cuts_count ?? 0} {t('liveStd.k0724')}
                  {' · '}{t('liveStd.k0725')} {aiAnalysis.metrics.motion_peaks_count ?? 0} {t('liveStd.k0724')}
                </div>
              )}
            </div>
          </Card>
        )}

        {/* 1. 文本驱动字幕精剪 */}
        <Card
          title={t('liveStd.k0723')}
          subtitle={t('liveStd.k0722')}
          actions={
            <div className="ae-doc-toolbar">
              <Badge tone="info">{t('workbenchUi.autoEdit.retainedLines', { kept: activeSubs.length, total: subtitles.length })}</Badge>
              <Button size="sm" kind="ghost" onClick={cleanFillerSubtitles}>{t('liveStd.k0721')}</Button>
              <Button size="sm" kind="ghost" onClick={restoreAllSubtitles} disabled={activeSubs.length === subtitles.length}>{t('liveStd.k0720')}</Button>
              <Button size="sm" onClick={addSubtitleRow}>{t('liveStd.k0719')}</Button>
            </div>
          }
        >
          {subtitles.length === 0 ? (
            <div className="muted" style={{ padding: '14px 4px', fontSize: 12.5 }}>
              {t('liveStd.k0718')}
            </div>
          ) : (
            <div className="ae-doc-list">
              {subtitles.map((sub, idx) => (
                <div
                  key={sub.id || idx}
                  className={`ae-doc-row ${sub.deleted ? 'is-deleted' : ''} ${sub.is_hook ? 'is-hook' : ''}`}
                >
                  <button
                    type="button"
                    className="ae-doc-time"
                    title={t('liveStd.k0717')}
                    onClick={() => seekVideo(sub.start)}
                  >
                    {fmtSec(sub.start)}
                  </button>
                  <input
                    className="ae-doc-input"
                    value={sub.text}
                    onChange={(e) => updateSub(idx, { text: e.target.value })}
                    placeholder={t('liveStd.k0716')}
                  />
                  <button
                    type="button"
                    className={`ae-tag-btn ${sub.is_hook ? 'is-hook-on' : ''}`}
                    onClick={() => updateSub(idx, { is_hook: !sub.is_hook })}
                    title={t('liveStd.k0715')}
                  >
                    {sub.is_hook ? t('liveStd.k0714') : t('liveStd.k0713')}
                  </button>
                  <button
                    type="button"
                    className={`ae-tag-btn ${sub.deleted ? 'is-filler-on' : ''}`}
                    onClick={() => updateSub(idx, { deleted: !sub.deleted })}
                  >
                    {sub.deleted ? t('liveStd.k0712') : t('liveStd.k0711')}
                  </button>
                </div>
              ))}
            </div>
          )}
        </Card>

        {/* 2. 可视片段时间轨 + 片段精调器 */}
        <Card
          title={t('liveStd.k0710')}
          subtitle={t('liveStd.k0709')}
          actions={
            <div className="ae-stat-strip">
              <Badge tone="ok">{t('workbenchUi.autoEdit.retainedClips', { kept: activeClips.length, total: clips.length })}</Badge>
              <Badge tone="neutral">{t('liveStd.k0706')} {fmtSec(totalDuration)}</Badge>
            </div>
          }
        >
          <div className="ae-timeline-strip">
            {clips.map((c, idx) => {
              const dur = Math.max(0.1, c.trim_end - c.trim_start)
              return (
                <div
                  key={c.id || idx}
                  className={`ae-clip-block ${idx === safeIdx ? 'is-selected' : ''} ${c.deleted ? 'is-deleted' : ''}`}
                  onClick={() => setSelectedClipIdx(idx)}
                >
                  <div className="ae-clip-block-bar" />
                  <div className="ae-clip-block-hd">
                    <span>#{idx + 1}</span>
                    <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{c.title}</span>
                  </div>
                  <div className="ae-clip-block-sub">
                    <span>{fmtSec(c.trim_start)}→{fmtSec(c.trim_end)}</span>
                    <span>{dur.toFixed(1)}s</span>
                  </div>
                </div>
              )
            })}
          </div>

          {selectedClip && (
            <div className="ae-clip-inspector" style={{ marginTop: 8 }}>
              <div className="ae-field">
                <span className="ae-field-label">{t('liveStd.k0705')}</span>
                <div className="ae-nudge-group">
                  <button type="button" className="ae-nudge-btn" aria-label={t('workbenchUi.autoEdit.earlierStart')} onClick={() => nudgeClipEdge(safeIdx, 'trim_start', -0.5)}>-0.5s</button>
                  <input
                    className="ae-num-input"
                    type="number"
                    step="0.1"
                    min={0}
                    value={selectedClip.trim_start}
                    onChange={(e) => updateClip(safeIdx, { trim_start: Math.max(0, Number(e.target.value) || 0) })}
                  />
                  <button type="button" className="ae-nudge-btn" aria-label={t('workbenchUi.autoEdit.laterStart')} onClick={() => nudgeClipEdge(safeIdx, 'trim_start', 0.5)}>+0.5s</button>
                </div>
              </div>
              <div className="ae-field">
                <span className="ae-field-label">{t('liveStd.k0704')}</span>
                <div className="ae-nudge-group">
                  <button type="button" className="ae-nudge-btn" aria-label={t('workbenchUi.autoEdit.earlierEnd')} onClick={() => nudgeClipEdge(safeIdx, 'trim_end', -0.5)}>-0.5s</button>
                  <input
                    className="ae-num-input"
                    type="number"
                    step="0.1"
                    min={0.2}
                    value={selectedClip.trim_end}
                    onChange={(e) => updateClip(safeIdx, { trim_end: Math.max(selectedClip.trim_start + 0.2, Number(e.target.value) || 0.5) })}
                  />
                  <button type="button" className="ae-nudge-btn" aria-label={t('workbenchUi.autoEdit.laterEnd')} onClick={() => nudgeClipEdge(safeIdx, 'trim_end', 0.5)}>+0.5s</button>
                </div>
              </div>
              <div className="ae-field">
                <span className="ae-field-label">{t('workbenchUi.autoEdit.sourceVolume', { value: Math.round(selectedClip.volume * 100) })}</span>
                <div className="ae-slider-row">
                  <input
                    type="range"
                    min={0}
                    max={2}
                    step={0.05}
                    value={selectedClip.volume}
                    onChange={(e) => updateClip(safeIdx, { volume: Number(e.target.value) })}
                  />
                </div>
              </div>
              <div className="ae-field">
                <span className="ae-field-label">{t('liveStd.k0702')}</span>
                <Select
                  value={(selectedClip.reframe_mode || 'auto') as ReframeMode}
                  onChange={(v) => updateClip(safeIdx, { reframe_mode: v })}
                  options={REFRAME_OPTIONS}
                />
              </div>
              <div className="ae-field">
                <span className="ae-field-label">{t('workbenchUi.autoEdit.zoom', { value: Number(selectedClip.zoom || 1).toFixed(2) })}</span>
                <div className="ae-slider-row">
                  <input
                    type="range"
                    min={1}
                    max={1.35}
                    step={0.02}
                    value={Number(selectedClip.zoom || 1)}
                    onChange={(e) => updateClip(safeIdx, { zoom: Number(e.target.value) })}
                  />
                </div>
              </div>
              <div className="ae-field">
                <span className="ae-field-label">{t('workbenchUi.autoEdit.speed', { value: Number(selectedClip.speed || 1).toFixed(2) })}</span>
                <div className="ae-slider-row">
                  <input
                    type="range"
                    min={0.75}
                    max={1.35}
                    step={0.05}
                    value={Number(selectedClip.speed || 1)}
                    onChange={(e) => updateClip(safeIdx, { speed: Number(e.target.value) })}
                  />
                </div>
              </div>
              <div className="ae-field">
                <span className="ae-field-label">{t('liveStd.k0699')}</span>
                <Select
                  value={selectedClip.transition_in || 'none'}
                  onChange={(v) => updateClip(safeIdx, { transition_in: v })}
                  options={[
                    { value: 'none', label: t('liveStd.k0698') },
                    { value: 'flash', label: t('liveStd.k0697') },
                    { value: 'glitch', label: t('liveStd.k0696') },
                    { value: 'dissolve', label: t('liveStd.k0695') },
                    { value: 'light-leak-flash', label: t('liveStd.k0694') },
                    { value: 'blur', label: t('liveStd.k0693') },
                  ]}
                />
              </div>
              <div className="ae-field">
                <span className="ae-field-label">{t('liveStd.k0692')}</span>
                <Select
                  value={selectedClip.sfx || 'none'}
                  onChange={(v) => updateClip(safeIdx, { sfx: v })}
                  options={[
                    { value: 'none', label: t('liveStd.k0691') },
                    { value: 'impact', label: t('liveStd.k0690') },
                    { value: 'whoosh', label: t('liveStd.k0689') },
                    { value: 'ding', label: t('liveStd.k0688') },
                  ]}
                />
              </div>
              <div className="ae-field" style={{ gridColumn: '1 / -1' }}>
                <span className="ae-field-label">{t('liveStd.k0687')}</span>
                <Input
                  value={selectedClip.callout || ''}
                  onChange={(v) => updateClip(safeIdx, { callout: v })}
                  placeholder={t('liveStd.k0686')}
                />
                {selectedClip.reason && (
                  <div className="muted" style={{ fontSize: 11.5, marginTop: 4 }}>
                    {t('liveStd.k0685')}{selectedClip.role_label ? `【${selectedClip.role_label}】` : ''}{selectedClip.reason}
                  </div>
                )}
              </div>
              <div className="ae-field" style={{ gridColumn: '1 / -1' }}>
                <div className="ae-handoff-actions">
                  <Button size="sm" kind="ghost" disabled={safeIdx <= 0} onClick={() => moveClip(safeIdx, -1)}>{t('liveStd.k0684')}</Button>
                  <Button size="sm" kind="ghost" disabled={safeIdx >= clips.length - 1} onClick={() => moveClip(safeIdx, 1)}>{t('liveStd.k0683')}</Button>
                  <Button
                    size="sm"
                    kind={selectedClip.deleted ? 'primary' : 'danger'}
                    onClick={() => updateClip(safeIdx, { deleted: !selectedClip.deleted })}
                  >
                    {selectedClip.deleted ? t('liveStd.k0682') : t('liveStd.k0681')}
                  </Button>
                </div>
              </div>
            </div>
          )}
        </Card>
      </div>

      <div className="ae-edit-right">
        {/* 3. 实时预览舞台 + 安全区 / 横幅 / 字幕 DOM 叠层 */}
        <Card
          title={t('liveStd.k0680')}
          actions={
            <div className="ae-stat-strip">
              <Badge tone={proxyUrl ? 'ok' : 'neutral'}>{proxyUrl ? t('liveStd.k0679') : t('liveStd.k0678')}</Badge>
              <Toggle checked={showSafeZone} onChange={setShowSafeZone} label={t('liveStd.k0677')} />
            </div>
          }
        >
          <div className="ae-video-stage" style={{ position: 'relative' }}>
            {previewVideoSrc ? (
              <video
                ref={videoRef}
                key={previewVideoSrc}
                src={previewVideoSrc}
                controls
                playsInline
                onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
                style={{
                  width: '100%',
                  maxHeight:
                    aspectRatio === '16:9' ||
                    (aspectRatio === 'auto' &&
                      (activeClips[0]?.width || 0) > (activeClips[0]?.height || 0))
                      ? 280
                      : 380,
                  objectFit: 'contain',
                  display: 'block',
                }}
              />
            ) : (
              <div className="ae-video-empty">
                <span>{t('liveStd.k0676')}</span>
                <span>{t('liveStd.k0675')}</span>
              </div>
            )}

            {/* 实时三段式顶部横幅预览 */}
            {banner.enabled && banner.title.trim() && !proxyUrl && (
              <div
                style={{
                  position: 'absolute', top: '6%', left: '7%', right: '7%',
                  padding: '8px 12px', borderRadius: 10, pointerEvents: 'none', textAlign: 'center',
                  background: banStyleCss.bg, border: `1.5px solid ${banStyleCss.border}`,
                }}
              >
                <div style={{ color: banStyleCss.title, fontWeight: 800, fontSize: 13.5, lineHeight: 1.25 }}>
                  {banner.title}
                </div>
                {banner.subtitle.trim() && (
                  <div style={{ color: banStyleCss.sub, fontSize: 11, marginTop: 2 }}>{banner.subtitle}</div>
                )}
              </div>
            )}

            {/* 实时字幕预览 */}
            {liveSubtitle && !proxyUrl && (
              <div
                style={{
                  position: 'absolute', bottom: '18%', left: '8%', right: '8%',
                  textAlign: 'center', pointerEvents: 'none',
                }}
              >
                <span
                  style={{
                    display: 'inline-block', padding: subStyleCss.bg === 'transparent' ? '2px 4px' : '4px 10px',
                    borderRadius: 6, background: subStyleCss.bg, color: subStyleCss.color,
                    fontWeight: 800, fontSize: 13.5, textShadow: subStyleCss.stroke,
                  }}
                >
                  {liveSubtitle.text}
                </span>
              </div>
            )}

            {/* 平台 UI 遮挡安全区辅助线 */}
            {showSafeZone && (
              <div style={{ position: 'absolute', inset: 0, pointerEvents: 'none' }}>
                <div style={{
                  position: 'absolute', right: 8, bottom: '22%', width: 32, height: 110,
                  border: '1px dashed rgba(255,204,51,0.75)', borderRadius: 8,
                  background: 'rgba(255,204,51,0.08)', fontSize: 9, color: '#FFD966',
                  display: 'flex', alignItems: 'center', justifyContent: 'center', writingMode: 'vertical-rl',
                }}>
                  {t('workbenchUi.autoEdit.uiZone', { platform: platformDisplayName(platform) })}
                </div>
                <div style={{
                  position: 'absolute', left: 8, right: 48, bottom: 38, height: 42,
                  border: '1px dashed rgba(255,100,100,0.7)', borderRadius: 6,
                  background: 'rgba(255,80,80,0.08)', fontSize: 10, color: '#FF9A9A',
                  display: 'flex', alignItems: 'center', paddingLeft: 8,
                }}>
                  {t('liveStd.k0673')}
                </div>
              </div>
            )}
          </div>

          <div className="ae-handoff-actions" style={{ marginTop: 10 }}>
            <Button size="sm" kind="ghost" busy={saving} onClick={onSaveDraft}>{t('liveStd.k0672')}</Button>
            {proxyBusy ? (
              <Button size="sm" kind="danger" onClick={onCancelProxy}>
                {t('workbenchUi.autoEdit.cancelProxy', { value: Math.round((proxyJob?.progress || 0) * 100) })}
              </Button>
            ) : (
              <Button size="sm" kind="primary" disabled={activeClips.length === 0} onClick={onRenderProxy}>
                {t('liveStd.k0670')}
              </Button>
            )}
          </div>
          {proxyBusy && (
            <div className="ae-progress-wrap" style={{ marginTop: 8 }}>
              <div className="ae-progress-track">
                <div className="ae-progress-fill" style={{ width: `${Math.max(4, Math.round((proxyJob?.progress || 0) * 100))}%` }} />
              </div>
              <span className="muted" style={{ fontSize: 11.5 }}>{proxyJob?.message || t('liveStd.k0669')}</span>
            </div>
          )}
        </Card>

        {/* 4. 后期包装：字幕样式 + 三段式横幅 + BGM + Edge-TTS 旁白 */}
        <Card title={t('liveStd.k0668')}>
          <div className="ae-packaging-grid">
            <div className="ae-field" style={{ gridColumn: '1 / -1' }}>
              <span className="ae-field-label">{t('liveStd.k0667')}</span>
              <Select value={subtitleStyle} onChange={onChangeSubtitleStyle} options={SUBTITLE_STYLE_OPTIONS} />
            </div>

            <div className="ae-field" style={{ gridColumn: '1 / -1', paddingTop: 4, borderTop: '1px solid var(--line-soft)' }}>
              <Toggle
                checked={banner.enabled}
                onChange={(v) => onChangeBanner({ ...banner, enabled: v })}
                label={t('liveStd.k0666')}
              />
            </div>
            {banner.enabled && (
              <>
                <div className="ae-field">
                  <span className="ae-field-label">{t('liveStd.k0665')}</span>
                  <Input value={banner.title} onChange={(v) => onChangeBanner({ ...banner, title: v })} placeholder={t('liveStd.k0664')} />
                </div>
                <div className="ae-field">
                  <span className="ae-field-label">{t('liveStd.k0663')}</span>
                  <Select value={banner.style} onChange={(v) => onChangeBanner({ ...banner, style: v })} options={BANNER_STYLE_OPTIONS} />
                </div>
                <div className="ae-field" style={{ gridColumn: '1 / -1' }}>
                  <span className="ae-field-label">{t('liveStd.k0662')}</span>
                  <Input value={banner.subtitle} onChange={(v) => onChangeBanner({ ...banner, subtitle: v })} placeholder={t('liveStd.k0661')} />
                </div>
              </>
            )}

            <div className="ae-field" style={{ gridColumn: '1 / -1', paddingTop: 6, borderTop: '1px solid var(--line-soft)' }}>
              <div className="ae-header-row">
                <Toggle
                  checked={bgm.enabled}
                  onChange={(v) => onChangeBgm({ ...bgm, enabled: v })}
                  label={t('liveStd.k0660')}
                />
                <input
                  ref={audioInputRef}
                  type="file"
                  accept="audio/*,.mp3,.wav,.m4a,.aac,.ogg,.flac"
                  style={{ display: 'none' }}
                  onChange={(e) => {
                    const list = Array.from(e.target.files || [])
                    e.target.value = ''
                    if (list.length > 0) onUploadAudio(list)
                  }}
                />
                <Button size="sm" kind="ghost" onClick={() => audioInputRef.current?.click()}>{t('liveStd.k0659')}</Button>
              </div>
            </div>
            {bgm.enabled && (
              <>
                <div className="ae-field" style={{ gridColumn: '1 / -1' }}>
                  <span className="ae-field-label">{t('liveStd.k0658')}</span>
                  <Select
                    value={bgm.asset_id}
                    onChange={(aid) => {
                      const found = audioSources.find((a) => a.asset_id === aid)
                      onChangeBgm({ ...bgm, asset_id: aid, title: found?.title || '' })
                    }}
                    options={[
                      { value: '', label: audioSources.length ? t('liveStd.k0657') : t('liveStd.k0656') },
                      ...audioSources.map((a) => ({ value: a.asset_id, label: `${a.title} (${fmtSec(a.duration_s)})` })),
                    ]}
                  />
                </div>
                <div className="ae-field">
                  <span className="ae-field-label">{t('workbenchUi.autoEdit.bgmVolume', { value: Math.round(bgm.volume * 100) })}</span>
                  <div className="ae-slider-row">
                    <input type="range" min={0} max={1} step={0.02} value={bgm.volume} onChange={(e) => onChangeBgm({ ...bgm, volume: Number(e.target.value) })} />
                  </div>
                </div>
                <div className="ae-field" style={{ justifyContent: 'flex-end' }}>
                  <Toggle checked={bgm.ducking} onChange={(v) => onChangeBgm({ ...bgm, ducking: v })} label={t('liveStd.k0654')} />
                </div>
              </>
            )}

            <div className="ae-field" style={{ gridColumn: '1 / -1', paddingTop: 6, borderTop: '1px solid var(--line-soft)' }}>
              <Toggle
                checked={tts.enabled}
                onChange={(v) => onChangeTts({ ...tts, enabled: v })}
                disabled={!ttsAvailable && !tts.tts_file}
                label={ttsAvailable ? t('liveStd.k0653') : t('liveStd.k0652')}
              />
            </div>
            {tts.enabled && (
              <>
                <div className="ae-field" style={{ gridColumn: '1 / -1' }}>
                  <Textarea value={tts.text} onChange={(v) => onChangeTts({ ...tts, text: v })} rows={3} placeholder={t('liveStd.k0651')} />
                </div>
                <div className="ae-field">
                  <span className="ae-field-label">{t('liveStd.k0650')}</span>
                  <Select value={tts.voice} onChange={(v) => onChangeTts({ ...tts, voice: v })} options={TTS_VOICE_OPTIONS} />
                </div>
                <div className="ae-field">
                  <span className="ae-field-label">{t('liveStd.k0649')}</span>
                  <Select value={tts.rate} onChange={(v) => onChangeTts({ ...tts, rate: v })} options={TTS_RATE_OPTIONS} />
                </div>
                <div className="ae-field" style={{ gridColumn: '1 / -1' }}>
                  <div className="ae-handoff-actions">
                    <Button size="sm" kind="primary" busy={ttsBusy} disabled={!tts.text.trim()} onClick={onSynthesizeTts}>
                      {t('liveStd.k0648')}
                    </Button>
                    {tts.signed_url && (
                      <audio controls src={buildPlayableUrl(tts.signed_url)} style={{ height: 32, flex: 1, minWidth: 160 }} />
                    )}
                  </div>
                </div>
              </>
            )}
          </div>
        </Card>
      </div>
    </div>
  )
}
