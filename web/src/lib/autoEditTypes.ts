import { t } from '../i18n'
import { getConsoleToken } from '../api'

export type AutoEditStepId =
  | 'step1_setup'
  | 'step2_analyze'
  | 'step3_edit'
  | 'step4_export'

export type AutoEditMode = 'highlight' | 'oral_cut' | 'mashup' | 'three_stage'
export type ReframeMode = 'auto' | 'crop_fill' | 'blur_bg' | 'three_stage' | 'fit_black'
export type AspectRatio = 'auto' | '9:16' | '16:9' | '3:4' | '1:1'
export type RenderEngineMode = 'auto' | 'concat' | 'ffmpeg'

export interface ConcatEffectItem {
  id: string
  name: string
  kind: 'transition' | 'effect' | 'filter' | 'audio' | 'generator' | string
  category: string
  description: string
}

export interface EdlConcatConfig {
  transition: string
  filter: string
  enhance_voice: boolean
}

export interface AutoEditCapabilities {
  ffmpeg: boolean
  ffprobe: boolean
  preferred_encoder: string
  encoders: Record<string, boolean>
  asr_available: boolean
  tts_available: boolean
  cjk_font: boolean
  cjk_font_name: string
  concat_available?: boolean
  concat_running?: boolean
  concat_version?: string
  concat_packages?: number
}

export interface AutoEditSourceItem {
  source_type: 'media_asset' | 'recording_segment'
  asset_id: string
  segment_id: string
  kind: 'video' | 'audio'
  title: string
  width: number
  height: number
  duration_s: number
  size_bytes: number
  signed_url: string
  poster_url: string
}

export interface EdlClip {
  id: string
  asset_id?: string
  segment_id?: string
  title: string
  duration_s: number
  trim_start: number
  trim_end: number
  volume: number
  reframe_mode?: ReframeMode
  zoom?: number
  speed?: number
  transition_in?: string
  sfx?: string
  effect?: string
  role?: string
  role_label?: string
  callout?: string
  reason?: string
  deleted?: boolean
  signed_url?: string
  width?: number
  height?: number
}

export interface AiDirectorHighlight {
  index: number
  start: number
  end: number
  role: string
  role_label: string
  reason: string
  zoom: number
  speed: number
  transition_in: string
  sfx: string
  callout: string
}

export interface AiDirectorAnalysis {
  genre: string
  summary: string
  edit_strategy: string
  highlights?: AiDirectorHighlight[]
  metrics?: {
    orig_duration_s?: number
    edited_duration_s?: number
    cut_saved_s?: number
    cuts_count?: number
    audio_peaks_count?: number
    scene_cuts_count?: number
    motion_peaks_count?: number
    hook_added?: boolean
    llm_engine?: string
  }
}

export interface EdlWord {
  word: string
  start: number
  end: number
}

export interface EdlSubtitle {
  id: string
  start: number
  end: number
  text: string
  words?: EdlWord[]
  is_hook?: boolean
  deleted?: boolean
}

export interface EdlBannerConfig {
  enabled: boolean
  title: string
  subtitle: string
  style: string
}

export interface EdlBgmConfig {
  enabled: boolean
  asset_id: string
  title: string
  volume: number
  ducking: boolean
  fade_out: number
}

export interface EdlTtsConfig {
  enabled: boolean
  text: string
  voice: string
  rate: string
  tts_file: string
  signed_url: string
  volume: number
  duration_s: number
}

export interface AutoEditJobState {
  id: string
  project_id: string
  kind: string
  status: 'queued' | 'running' | 'done' | 'failed' | 'error' | 'cancelled' | 'canceled' | string
  stage: string
  progress: number
  message: string
  error: string
  output_asset_id: string
  output_url: string
  output_signed_url: string
  detail?: {
    timeline?: Array<{ stage?: string; ts?: number; message?: string; error?: string }>
    asr_used?: boolean
    llm_used?: boolean
    fallback_reason?: string
    encoder?: string
    fallback_used?: boolean
    elapsed_s?: number
  }
}

export const AUTO_EDIT_MODES: Array<{
  id: AutoEditMode
  icon: string
  readonly title: string
  readonly tag: string
}> = [
  { id: 'highlight', icon: '⚡', get title() { return t('liveStd.k0586') }, get tag() { return t('liveStd.k0585') } },
  { id: 'oral_cut', icon: '🎙️', get title() { return t('liveStd.k0584') }, get tag() { return t('liveStd.k0583') } },
  { id: 'mashup', icon: '🎬', get title() { return t('liveStd.k0582') }, get tag() { return t('liveStd.k0581') } },
  { id: 'three_stage', icon: '🖼️', get title() { return t('liveStd.k0576') }, get tag() { return t('liveStd.k0580') } },
]

export const REFRAME_OPTIONS: Array<{ value: ReframeMode; readonly label: string }> = [
  { value: 'auto', get label() { return t('liveStd.k0579') } },
  { value: 'crop_fill', get label() { return t('liveStd.k0578') } },
  { value: 'blur_bg', get label() { return t('liveStd.k0577') } },
  { value: 'three_stage', get label() { return t('liveStd.k0576') } },
  { value: 'fit_black', get label() { return t('liveStd.k0575') } },
]

export const ASPECT_OPTIONS: Array<{ value: AspectRatio; readonly label: string }> = [
  { value: 'auto', get label() { return t('liveStd.k0574') } },
  { value: '9:16', get label() { return t('liveStd.k0573') } },
  { value: '16:9', get label() { return t('liveStd.k0572') } },
  { value: '3:4', get label() { return t('liveStd.k0571') } },
  { value: '1:1', get label() { return t('liveStd.k0570') } },
]

export const ENGINE_OPTIONS: Array<{ value: RenderEngineMode; readonly label: string }> = [
  { value: 'auto', get label() { return t('liveStd.k0569') } },
  { value: 'concat', get label() { return t('liveStd.k0568') } },
  { value: 'ffmpeg', get label() { return t('liveStd.k0567') } },
]

export const DEFAULT_CONCAT: EdlConcatConfig = {
  transition: 'concat.flash-transition',
  filter: '',
  enhance_voice: false,
}

export const SUBTITLE_STYLE_OPTIONS = [
  { value: 'viral_yellow', get label() { return t('liveStd.k0566') } },
  { value: 'clean_white', get label() { return t('liveStd.k0565') } },
  { value: 'neon_cyan', get label() { return t('liveStd.k0564') } },
  { value: 'warm_gold', get label() { return t('liveStd.k0563') } },
  { value: 'minimal_box', get label() { return t('liveStd.k0562') } },
]

export const BANNER_STYLE_OPTIONS = [
  { value: 'viral_gold', get label() { return t('liveStd.k0561') } },
  { value: 'crimson_hot', get label() { return t('liveStd.k0560') } },
  { value: 'cyber_blue', get label() { return t('liveStd.k0559') } },
  { value: 'xiaohongshu_pink', get label() { return t('liveStd.k0558') } },
  { value: 'clean_dark', get label() { return t('liveStd.k0557') } },
]

export const TTS_VOICE_OPTIONS = [
  { value: 'zh-CN-XiaoxiaoNeural', get label() { return t('liveStd.k0556') } },
  { value: 'zh-CN-YunxiNeural', get label() { return t('liveStd.k0555') } },
  { value: 'zh-CN-YunyangNeural', get label() { return t('liveStd.k0554') } },
  { value: 'zh-CN-XiaoyiNeural', get label() { return t('liveStd.k0553') } },
  { value: 'zh-CN-YunjianNeural', get label() { return t('liveStd.k0552') } },
]

export const TTS_RATE_OPTIONS = [
  { value: '-15%', get label() { return t('liveStd.k0551') } },
  { value: '+0%', get label() { return t('liveStd.k0550') } },
  { value: '+10%', get label() { return t('liveStd.k0549') } },
  { value: '+20%', get label() { return t('liveStd.k0548') } },
]

export const DEFAULT_BANNER: EdlBannerConfig = {
  enabled: false,
  title: '',
  subtitle: '',
  style: 'viral_gold',
}

export const DEFAULT_BGM: EdlBgmConfig = {
  enabled: false,
  asset_id: '',
  title: '',
  volume: 0.22,
  ducking: true,
  fade_out: 1.2,
}

export const DEFAULT_TTS: EdlTtsConfig = {
  enabled: false,
  text: '',
  voice: 'zh-CN-XiaoxiaoNeural',
  rate: '+0%',
  tts_file: '',
  signed_url: '',
  volume: 1.0,
  duration_s: 0,
}

export const FILLER_LINE_RE = /^(?:\u55ef+|\u554a+|\u5443+|\u989d+|\u90a3\u4e2a+|\u5c31\u662f\u8bf4|\u7136\u540e\u5462|\u5bf9\u5427|\u5176\u5b9e\u5427|\u54c8+)[，。！？,.!?\s]*$/

export function fmtSec(sec: number): string {
  const s = Math.max(0, Number.isFinite(sec) ? sec : 0)
  const m = Math.floor(s / 60)
  const r = s - m * 60
  return `${String(m).padStart(2, '0')}:${r < 10 ? '0' : ''}${r.toFixed(1)}`
}

export function buildPlayableUrl(rawUrl: string): string {
  const url = String(rawUrl || '').trim()
  if (!url) return ''
  if (/^(?:blob:|data:|https?:\/\/)/i.test(url)) return url
  if (!url.startsWith('/api/')) return url
  if (/[?&](?:token|sig|signature)=/i.test(url)) return url
  const tok = getConsoleToken()
  if (!tok) return url
  return `${url}${url.includes('?') ? '&' : '?'}token=${encodeURIComponent(tok)}`
}

export function platformDisplayName(pid: string): string {
  switch ((pid || '').toLowerCase()) {
    case 'douyin':
      return t('liveStd.k0543')
    case 'xiaohongshu':
    case 'xhs':
      return t('liveStd.k0547')
    case 'bilibili':
      return t('liveStd.k0546')
    case 'kuaishou':
      return t('liveStd.k0545')
    case 'wechat_channels':
      return t('liveStd.k0544')
    default:
      return pid || t('liveStd.k0543')
  }
}

export function attributeAutoEditError(raw: string): { title: string; suggestion: string } {
  const s = String(raw || '').trim()
  const low = s.toLowerCase()
  if (/nvenc|qsv|amf|hardware|cuda|encoder|codec/.test(low)) {
    return {
      title: t('liveStd.k0542'),
      suggestion: t('liveStd.k0541'),
    }
  }
  if (/ffmpeg|ffprobe/.test(low) && /not found|\u672a\u627e\u5230|no such file/.test(low)) {
    return {
      title: t('liveStd.k0540'),
      suggestion: t('liveStd.k0539'),
    }
  }
  if (/\u4e0d\u5b58\u5728|\u65e0\u6743\u8bbf\u95ee|404|file not found|filenotfounderror/.test(low)) {
    return {
      title: t('liveStd.k0538'),
      suggestion: t('liveStd.k0537'),
    }
  }
  if (/edge-tts|edge_tts|tts/.test(low)) {
    return {
      title: t('liveStd.k0536'),
      suggestion: t('liveStd.k0535'),
    }
  }
  if (/\u53d6\u6d88|cancel/.test(low)) {
    return {
      title: t('liveStd.k0534'),
      suggestion: t('liveStd.k0533'),
    }
  }
  return {
    title: t('liveStd.k0532'),
    suggestion: s ? t('liveStd.k0531', { v0: s.slice(0, 180) }) : t('liveStd.k0530'),
  }
}

export function isJobActive(job: AutoEditJobState | null | undefined): boolean {
  if (!job) return false
  return job.status === 'queued' || job.status === 'running'
}

export function isJobDone(job: AutoEditJobState | null | undefined): boolean {
  if (!job) return false
  return job.status === 'done' || job.status === 'completed' || job.status === 'succeeded'
}

export function isJobFailed(job: AutoEditJobState | null | undefined): boolean {
  if (!job) return false
  return job.status === 'failed' || job.status === 'error'
}
