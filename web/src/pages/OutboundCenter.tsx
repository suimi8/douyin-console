import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, DragEvent, FormEvent } from 'react'
import {
  api,
  ApiError,
  assertOk,
  getConsoleToken,
  UNAUTHORIZED_EVENT,
  useAction,
  useQuery,
} from '../api'
import { useKeepAlivePin } from '../app/keepAlivePin'
import { getDeviceFingerprint } from '../lib/fingerprint'
import { useAuth } from '../AuthContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { getLocaleTag, t, useLang } from '../i18n'
import {
  ago,
  Badge,
  Button,
  Card,
  CopyButton,
  Empty,
  ErrorBox,
  Field,
  fmtNum,
  Input,
  Modal,
  Mono,
  Page,
  Row,
  Select,
  Stack,
  StatTile,
  Table,
  Textarea,
  Toggle,
} from '../components/ui'
import type { TableColumn, Tone } from '../components/ui'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  type WizardStepDef,
} from '../components/StepWizard'
import { toast } from '../components/Toast'
import { useViewMode } from '../hooks/useViewMode'
import { HelpTipPopover } from '../components/HelpTip'
import '../styles/growth.css'

// ---------------------------------------------------------------- Web Speech 类型定义（无 @ts-ignore）
interface SpeechRecognitionAlternativeLike {
  transcript: string
  confidence: number
}

interface SpeechRecognitionResultItemLike {
  isFinal: boolean
  length: number
  item(index: number): SpeechRecognitionAlternativeLike
  [index: number]: SpeechRecognitionAlternativeLike
}

interface SpeechRecognitionResultListLike {
  length: number
  item(index: number): SpeechRecognitionResultItemLike
  [index: number]: SpeechRecognitionResultItemLike
}

interface SpeechRecognitionEventLike extends Event {
  resultIndex: number
  results: SpeechRecognitionResultListLike
}

interface SpeechRecognitionErrorEventLike extends Event {
  error: string
  message?: string
}

interface SpeechRecognitionLike extends EventTarget {
  lang: string
  continuous: boolean
  interimResults: boolean
  maxAlternatives: number
  start(): void
  stop(): void
  abort(): void
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null
  onerror: ((ev: SpeechRecognitionErrorEventLike) => void) | null
  onend: (() => void) | null
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike

interface WindowWithSpeech extends Window {
  SpeechRecognition?: SpeechRecognitionCtor
  webkitSpeechRecognition?: SpeechRecognitionCtor
}

// ---------------------------------------------------------------- 数据模型与常量
type OutboundStep = 'drivers' | 'script' | 'sim' | 'dispatch' | 'calls'
type CampaignMode = 'simulator' | 'manual_assist' | 'webhook'
type CallSimStatus = 'idle' | 'ringing' | 'live' | 'ended'

interface OutboundStatsResp {
  ok?: boolean
  drivers?: {
    total?: number
    wechat_added?: number
    by_status?: Record<string, number>
  }
  campaigns?: {
    total?: number
  }
  calls?: {
    total?: number
    by_status?: Record<string, number>
    by_outcome?: Record<string, number>
  }
}

interface OutboundDriver {
  id: number
  name: string
  phone_masked?: string
  city?: string
  vehicle_status?: string
  platform?: string
  tags?: string
  notes?: string
  status?: string
  call_count?: number
  last_call_at?: number | null
  last_summary?: string
  wechat_added?: boolean
  created_at?: number
  updated_at?: number
}

interface OutboundCampaign {
  id: string
  name: string
  industry?: string
  mode?: CampaignMode | string
  opening_template?: string
  reward_policy?: string
  wechat_hook?: string
  persona_prompt?: string
  voice_style?: string
  gateway_url?: string
  has_gateway_token?: boolean
  call_window_start?: string
  call_window_end?: string
  max_concurrency?: number
  cooldown_days?: number
  max_turns?: number
  status?: string
  description?: string
  created_at?: number
  updated_at?: number
}

interface OutboundTurn {
  role: 'assistant' | 'user' | 'ai' | 'driver' | string
  text: string
  stage?: string
  intent?: string
  engine?: string
  latency_ms?: number
  ts?: number
}

interface OutboundCall {
  id: string
  campaign_id?: string
  driver_id?: number | null
  driver_name?: string
  driver_phone_masked?: string
  mode?: CampaignMode | string
  call_status?: string
  outcome?: string
  stage?: string
  transcript?: OutboundTurn[]
  summary?: string
  turns_count?: number
  external_call_id?: string
  started_at?: number
  ended_at?: number | null
}

interface PresetsResp {
  ok?: boolean
  presets?: Array<Partial<OutboundCampaign> & { name: string }>
  sample_csv?: string
  webhook_spec?: Record<string, unknown>
}

interface SimStartResp {
  ok?: boolean
  error?: string
  call_id?: string
  opening_text?: string
  stage?: string
  call?: OutboundCall
}

interface SimTurnResp {
  ok?: boolean
  error?: string
  call_id?: string
  reply_text?: string
  stage?: string
  intent?: string
  outcome?: string
  hangup?: boolean
  summary?: string
  engine?: string
  latency_ms?: number
  call?: OutboundCall
}

interface SimEndResp {
  ok?: boolean
  error?: string
  call?: OutboundCall
  driver?: OutboundDriver | null
}

interface ImportResp {
  ok?: boolean
  error?: string
  total?: number
  inserted?: number
  updated?: number
  skipped?: number
  errors?: Array<{ row?: number; phone?: string; reason?: string } | string>
}

interface DispatchPreviewItem {
  driver_id?: number
  driver_name?: string
  phone_masked?: string
  mode?: string
  opening_text?: string
}

interface DispatchResp {
  ok?: boolean
  error?: string
  reason?: string
  dry_run?: boolean
  eligible?: number
  campaign_id?: string
  mode?: string
  dispatched?: number
  failed?: number
  skipped?: { dnc?: number; wechat_added?: number; cooldown?: number }
  items?: DispatchPreviewItem[]
}

function getCallStages() {
  return [
    { key: 'opening', label: t('outb.c.001') },
    { key: 'pitch', label: t('outb.c.002') },
    { key: 'objection', label: t('outb.c.003') },
    { key: 'wechat_close', label: t('outb.c.004') },
    { key: 'farewell', label: t('outb.c.005') },
  ] as const
}

function getQuickDriverReactions() {
  return [
    t('outb.c.006'),
    t('outb.c.007'),
    t('outb.c.008'),
    t('outb.c.009'),
    t('outb.c.010'),
    t('outb.c.011'),
  ] as const
}

const TEMPLATE_VARS = [
  '{name}',
  '{city}',
  '{platform}',
  '{reward_policy}',
  '{wechat_hook}',
] as const

function getFallbackPresets(): Array<Omit<OutboundCampaign, 'id'>> {
  return [
  {
    name: t('outb.c.012'),
    industry: 'ride_hailing',
    mode: 'simulator',
    voice_style: 'warm_colleague',
    opening_template:
      t('outb.c.013'),
    reward_policy: t('outb.c.014'),
    wechat_hook: t('outb.c.015'),
    persona_prompt:
      t('outb.c.016'),
    call_window_start: '09:00',
    call_window_end: '20:00',
    cooldown_days: 3,
    max_turns: 8,
  },
  {
    name: t('outb.c.017'),
    industry: 'ride_hailing',
    mode: 'simulator',
    voice_style: 'warm_colleague',
    opening_template:
      t('outb.c.018'),
    reward_policy: t('outb.c.019'),
    wechat_hook: t('outb.c.020'),
    persona_prompt:
      t('outb.c.021'),
    call_window_start: '09:00',
    call_window_end: '20:00',
    cooldown_days: 3,
    max_turns: 8,
  },
  {
    name: t('outb.c.022'),
    industry: 'ride_hailing',
    mode: 'manual_assist',
    voice_style: 'warm_colleague',
    opening_template:
      t('outb.c.023'),
    reward_policy: t('outb.c.024'),
    wechat_hook: t('outb.c.025'),
    persona_prompt:
      t('outb.c.026'),
    call_window_start: '09:00',
    call_window_end: '20:00',
    cooldown_days: 5,
    max_turns: 8,
  },
  ]
}

function getSampleWebhookReq(): string {
  return t('outb.c.027')
}

function getSampleWebhookResp(): string {
  return t('outb.c.028')
}

// ---------------------------------------------------------------- 纯函数工具
function formatTimer(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  const mm = String(Math.floor(s / 60)).padStart(2, '0')
  const ss = String(s % 60).padStart(2, '0')
  return `${mm}:${ss}`
}

function normalizeStageIndex(stage?: string): number {
  if (!stage) return 0
  const s = stage.trim().toLowerCase()
  const stages = getCallStages()
  const byKey = stages.findIndex((st) => st.key === s || st.label === stage.trim())
  if (byKey >= 0) return byKey
  if (s.includes('open') || s.includes('\u7834\u51b0')) return 0
  if (s.includes('pitch') || s.includes('\u4ecb\u7ecd')) return 1
  if (s.includes('object') || s.includes('\u5f02\u8bae')) return 2
  if (s.includes('wechat') || s.includes('close') || s.includes('\u52a0\u5fae')) return 3
  if (s.includes('farewell') || s.includes('end') || s.includes('\u7ed3\u675f')) return 4
  return 0
}

function stageLabel(stage?: string): string {
  const idx = normalizeStageIndex(stage)
  return getCallStages()[idx]?.label ?? stage ?? t('outb.c.001')
}

function intentLabel(intent?: string): string {
  const map: Record<string, string> = {
    dnc_reject: t('outb.c.029'),
    add_wechat: t('outb.c.030'),
    busy: t('outb.c.031'),
    objection_deposit: t('outb.c.032'),
    objection_has_car: t('outb.c.033'),
    question_policy: t('outb.c.034'),
    greeting_confirm: t('outb.c.035'),
    safety_block: t('outb.c.036'),
    other: t('outb.c.037'),
  }
  if (!intent) return ''
  return map[intent] || intent
}

function driverStatusMeta(status?: string): { label: string; tone: Tone } {
  const s = (status || 'pending').toLowerCase()
  if (s === 'wechat_added') return { label: t('outb.c.038'), tone: 'ok' }
  if (s === 'wechat_intent') return { label: t('outb.c.039'), tone: 'ok' }
  if (s === 'interested') return { label: t('outb.c.040'), tone: 'warn' }
  if (s === 'callback') return { label: t('outb.c.041'), tone: 'info' }
  if (s === 'contacted') return { label: t('outb.c.042'), tone: 'neutral' }
  if (s === 'dnc') return { label: t('outb.c.043'), tone: 'bad' }
  if (s === 'no_answer' || s === 'failed') return { label: t('outb.c.044'), tone: 'neutral' }
  return { label: t('outb.c.045'), tone: 'info' }
}

function callModeMeta(mode?: string): { label: string; tone: Tone } {
  if (mode === 'simulator') return { label: t('outb.c.046'), tone: 'info' }
  if (mode === 'manual_assist') return { label: t('outb.c.047'), tone: 'warn' }
  if (mode === 'webhook') return { label: t('outb.c.048'), tone: 'ok' }
  return { label: mode || t('outb.c.049'), tone: 'neutral' }
}

function callStatusMeta(status?: string): { label: string; tone: Tone } {
  const s = (status || '').toLowerCase()
  if (s === 'completed' || s === 'ended') return { label: t('outb.c.050'), tone: 'ok' }
  if (s === 'in_progress' || s === 'live') return { label: t('outb.c.051'), tone: 'info' }
  if (s === 'queued') return { label: t('outb.c.052'), tone: 'warn' }
  if (s === 'ringing') return { label: t('outb.c.053'), tone: 'warn' }
  if (s === 'failed') return { label: t('outb.c.054'), tone: 'bad' }
  return { label: status || '—', tone: 'neutral' }
}

function outcomeTone(outcome?: string): Tone {
  const s = (outcome || '').toLowerCase()
  if (!s) return 'neutral'
  if (s === 'wechat_added' || s === 'wechat_intent') return 'ok'
  if (s === 'interested') return 'warn'
  if (s === 'dnc' || s === 'failed' || s === 'gateway_error') return 'bad'
  if (s === 'callback') return 'info'
  return 'neutral'
}

function outcomeLabel(outcome?: string): string {
  const map: Record<string, string> = {
    wechat_added: t('outb.c.038'),
    wechat_intent: t('outb.c.039'),
    interested: t('outb.c.055'),
    callback: t('outb.c.056'),
    dnc: t('outb.c.057'),
    no_answer: t('outb.c.058'),
    no_intent: t('outb.c.059'),
    completed: t('outb.c.060'),
    failed: t('outb.c.061'),
    gateway_error: t('outb.c.062'),
  }
  if (!outcome) return '—'
  return map[outcome] || outcome
}

function simpleDriverStatusMeta(status?: string): { label: string; tone: Tone } {
  const s = (status || 'pending').toLowerCase()
  if (s === 'wechat_added') return { label: t('outb.c.063'), tone: 'ok' }
  if (s === 'wechat_intent') return { label: t('outb.c.064'), tone: 'ok' }
  if (s === 'interested') return { label: t('outb.c.065'), tone: 'warn' }
  if (s === 'callback') return { label: t('outb.c.041'), tone: 'info' }
  if (s === 'contacted') return { label: t('outb.c.042'), tone: 'neutral' }
  if (s === 'dnc') return { label: t('outb.c.066'), tone: 'bad' }
  if (s === 'no_answer' || s === 'failed') return { label: t('outb.c.044'), tone: 'neutral' }
  return { label: t('outb.c.067'), tone: 'info' }
}

function simpleOutcomeLabel(outcome?: string): string {
  const map: Record<string, string> = {
    wechat_added: t('outb.c.063'),
    wechat_intent: t('outb.c.068'),
    interested: t('outb.c.069'),
    callback: t('outb.c.070'),
    dnc: t('outb.c.071'),
    no_answer: t('outb.c.058'),
    no_intent: t('outb.c.059'),
    completed: t('outb.c.072'),
    failed: t('outb.c.073'),
    gateway_error: t('outb.c.073'),
  }
  if (!outcome) return t('outb.c.074')
  return map[outcome] || outcome
}

function renderOpeningScript(
  tpl: string | undefined,
  driver: { name?: string; city?: string; platform?: string },
  campaign?: OutboundCampaign | null,
): string {
  const name = (driver.name || t('outb.c.075')).trim() || t('outb.c.075')
  const city = (driver.city || t('outb.c.076')).trim() || t('outb.c.076')
  const platform = (driver.platform || t('outb.c.077')).trim() || t('outb.c.077')
  const reward = campaign?.reward_policy || t('outb.c.078')
  const hook = campaign?.wechat_hook || t('outb.c.079')
  const raw =
    tpl ||
    campaign?.opening_template ||
    getFallbackPresets()[0].opening_template ||
    ''
  let out = raw
    .replace(/\{name\}/g, name)
    .replace(/\{city\}/g, city)
    .replace(/\{platform\}/g, platform)
    .replace(/\{reward_policy\}/g, reward)
    .replace(/\{wechat_hook\}/g, hook)
  const masterSuffix = '\u5e08\u5085'
  if (name.endsWith(masterSuffix)) {
    out = out.replace(new RegExp(`${name}${masterSuffix}`, 'g'), name)
  }
  return out.replace(/\s+/g, ' ').trim()
}

function buildAuthHeaders(extra?: Record<string, string>): Record<string, string> {
  const headers: Record<string, string> = { ...(extra ?? {}) }
  const token = getConsoleToken()
  if (token) headers['X-Console-Token'] = token
  const dfp = getDeviceFingerprint()
  if (dfp) headers['X-Device-Fingerprint'] = dfp
  return headers
}

function unwrapList<T>(raw: unknown, keys: string[]): T[] {
  if (Array.isArray(raw)) return raw as T[]
  if (raw && typeof raw === 'object') {
    const obj = raw as Record<string, unknown>
    for (const k of keys) {
      if (Array.isArray(obj[k])) return obj[k] as T[]
    }
  }
  return []
}

function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === 'undefined') return null
  const w = window as WindowWithSpeech
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null
}

function parseBatchTextPayload(
  rawText: string,
  defaultCity: string,
  defaultPlatform: string,
): { csv_text?: string; rows?: Array<Record<string, string>> } {
  const lines = rawText
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean)
  if (lines.length === 0) return { rows: [] }
  const first = lines[0].toLowerCase()
  if (
    first.includes('phone') ||
    first.includes('mobile') ||
    first.includes('\u624b\u673a') ||
    first.includes('\u7535\u8bdd')
  ) {
    return { csv_text: rawText }
  }
  const rows: Array<Record<string, string>> = lines.map((line): Record<string, string> => {
    const parts = line.split(/[,，\t]+/).map((p) => p.trim())
    if (parts.length === 1) {
      return {
        name: t('outb.c.075'),
        phone: parts[0],
        city: defaultCity,
        platform: defaultPlatform,
        vehicle_status: '',
        tags: '',
      }
    }
    const firstIsPhone = /^1[3-9]\d{9}$/.test(parts[0].replace(/\D/g, ''))
    return {
      name: firstIsPhone ? parts[1] || t('outb.c.075') : parts[0] || t('outb.c.075'),
      phone: firstIsPhone ? parts[0] : parts[1] || '',
      city: parts[2] || defaultCity,
      platform: parts[3] || defaultPlatform,
      vehicle_status: parts[4] || '',
      tags: parts[5] || '',
    }
  })
  return { rows }
}

// ---------------------------------------------------------------- 主页面组件
export default function OutboundCenter(props?: { embedded?: boolean }) {
  const [lang] = useLang()
  const embedded = Boolean(props?.embedded)
  const { user } = useAuth()
  const { showDetails } = useViewMode()
  const outboundDraftKey = 'outbound.form'
  const initOutboundDraft = useMemo(
    () => readSessionDraft<Record<string, unknown>>(user?.id, outboundDraftKey, {}),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )
  const draftStr = (key: string, fallback: string) =>
    typeof initOutboundDraft[key] === 'string' ? (initOutboundDraft[key] as string) : fallback
  const [activeStep, setActiveStep] = useState<OutboundStep>('drivers')

  useEffect(() => {
    if (!showDetails && activeStep === 'calls') {
      setActiveStep('dispatch')
    }
  }, [showDetails, activeStep])

  // 全局查询
  const statsQ = useQuery(
    () => api.get<OutboundStatsResp>('/api/outbound/stats'),
    [],
    { intervalMs: 30000 },
  )
  const campaignsQ = useQuery(
    () => api.get<unknown>('/api/outbound/campaigns'),
    [],
  )
  const presetsQ = useQuery(
    () => api.get<PresetsResp>('/api/outbound/presets'),
    [],
  )

  // 司机筛选与查询
  const [driverStatusFilter, setDriverStatusFilter] = useState<string>('')
  const [driverSearchInput, setDriverSearchInput] = useState<string>(draftStr('driverSearchInput', ''))
  const [driverSearchQuery, setDriverSearchQuery] = useState<string>('')

  const driversQ = useQuery(
    () =>
      api.get<unknown>('/api/outbound/drivers', {
        status: driverStatusFilter || undefined,
        q: driverSearchQuery || undefined,
        limit: 200,
      }),
    [driverStatusFilter, driverSearchQuery],
  )

  // 通话记录筛选与查询
  const [callModeFilter, setCallModeFilter] = useState<string>('')
  const [callStatusFilter, setCallStatusFilter] = useState<string>('')

  const callsQ = useQuery(
    () =>
      api.get<unknown>('/api/outbound/calls', {
        call_status: callStatusFilter || undefined,
        limit: 150,
      }),
    [callStatusFilter],
  )

  const campaigns = useMemo(
    () => unwrapList<OutboundCampaign>(campaignsQ.data, ['items', 'campaigns']),
    [campaignsQ.data],
  )
  const drivers = useMemo(
    () => unwrapList<OutboundDriver>(driversQ.data, ['items', 'drivers']),
    [driversQ.data],
  )
  const allCalls = useMemo(
    () => unwrapList<OutboundCall>(callsQ.data, ['items', 'calls']),
    [callsQ.data],
  )
  const filteredCalls = useMemo(() => {
    if (!callModeFilter) return allCalls
    return allCalls.filter((c) => c.mode === callModeFilter)
  }, [allCalls, callModeFilter])

  const campaignMap = useMemo(() => {
    const m = new Map<string, OutboundCampaign>()
    for (const c of campaigns) m.set(c.id, c)
    return m
  }, [campaigns])

  const refreshAll = useCallback(() => {
    statsQ.reload()
    campaignsQ.reload()
    driversQ.reload()
    callsQ.reload()
  }, [statsQ, campaignsQ, driversQ, callsQ])

  const [presetNotice, setPresetNotice] = useState<string>('')

  // 一键加载 3 套网约车预设模板
  const loadPresets = useAction(async () => {
    setPresetNotice('')
    let list = presetsQ.data?.presets
    if (!list || list.length === 0) {
      try {
        const fetched = await api.get<PresetsResp>('/api/outbound/presets')
        list = fetched?.presets
      } catch {
        list = undefined
      }
    }
    const source = list && list.length > 0 ? list : getFallbackPresets()
    const existingNames = new Set(campaigns.map((c) => c.name.trim()))
    let created = 0
    for (const item of source) {
      if (existingNames.has((item.name || '').trim())) continue
      const res = await api.post<{ ok?: boolean; error?: string }>('/api/outbound/campaigns', {
        name: item.name,
        industry: item.industry || 'ride_hailing',
        mode: item.mode || 'simulator',
        opening_template: item.opening_template || '',
        reward_policy: item.reward_policy || '',
        wechat_hook: item.wechat_hook || '',
        persona_prompt: item.persona_prompt || '',
        voice_style: item.voice_style || 'warm_colleague',
        call_window_start: item.call_window_start || '09:00',
        call_window_end: item.call_window_end || '20:00',
        cooldown_days: item.cooldown_days ?? 3,
        max_turns: item.max_turns ?? 8,
      })
      assertOk(res, t('outb.t.loadTplFail', { name: item.name }))
      created += 1
    }
    setPresetNotice(
      created > 0
        ? t('outb.t.loadedTpls', { n: created })
        : t('outb.c.080'),
    )
    campaignsQ.reload()
    statsQ.reload()
    return true
  })

  // ---------------------------------------------------------------- Tab 1: AI 语音试拨舱
  const [simCampaignId, setSimCampaignId] = useState<string>('')
  const [simDriverId, setSimDriverId] = useState<string>('__custom__')
  const [tempName, setTempName] = useState<string>(draftStr('tempName', t('outb.c.081')))
  const [tempPhone, setTempPhone] = useState<string>(draftStr('tempPhone', '13800135678'))
  const [tempCity, setTempCity] = useState<string>(draftStr('tempCity', t('outb.c.082')))
  const [tempPlatform, setTempPlatform] = useState<string>(draftStr('tempPlatform', t('outb.c.083')))
  const [tempVehicle, setTempVehicle] = useState<string>(draftStr('tempVehicle', t('outb.c.084')))

  const [simCallId, setSimCallId] = useState<string>('')
  const [simStatus, setSimStatus] = useState<CallSimStatus>('idle')
  const [simStage, setSimStage] = useState<string>('opening')
  const [simMessages, setSimMessages] = useState<OutboundTurn[]>([])
  const [simSummary, setSimSummary] = useState<string>('')
  const [simOutcome, setSimOutcome] = useState<string>('')
  const [simPhoneMasked, setSimPhoneMasked] = useState<string>('138****5678')
  const [simElapsed, setSimElapsed] = useState<number>(0)
  const [driverInput, setDriverInput] = useState<string>(draftStr('driverInput', ''))

  // Web Speech TTS & STT
  const ttsSupported = typeof window !== 'undefined' && 'speechSynthesis' in window
  const sttSupported = useMemo(() => getSpeechRecognitionCtor() !== null, [])
  const [ttsEnabled, setTtsEnabled] = useState<boolean>(true)
  const [ttsRate, setTtsRate] = useState<number>(1.05)
  const [isSpeaking, setIsSpeaking] = useState<boolean>(false)
  const [isListening, setIsListening] = useState<boolean>(false)
  const [speechNotice, setSpeechNotice] = useState<string>('')

  const recognitionRef = useRef<SpeechRecognitionLike | null>(null)
  const chatLogRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!simCampaignId && campaigns.length > 0) {
      setSimCampaignId(campaigns[0].id)
    }
  }, [campaigns, simCampaignId])

  const selectedSimCampaign = useMemo(
    () => campaigns.find((c) => c.id === simCampaignId) ?? campaigns[0] ?? null,
    [campaigns, simCampaignId],
  )

  const selectedSimDriver = useMemo(
    () =>
      simDriverId !== '__custom__'
        ? drivers.find((d) => String(d.id) === simDriverId) ?? null
        : null,
    [drivers, simDriverId],
  )

  const activeSimDriverInfo = useMemo(
    () =>
      selectedSimDriver
        ? {
            name: selectedSimDriver.name || t('outb.c.075'),
            phone: selectedSimDriver.phone_masked || '138****0000',
            city: selectedSimDriver.city || t('outb.c.076'),
            platform: selectedSimDriver.platform || t('outb.c.085'),
            vehicle_status: selectedSimDriver.vehicle_status || '',
          }
        : {
            name: tempName || t('outb.c.081'),
            phone: tempPhone || '13800135678',
            city: tempCity || t('outb.c.082'),
            platform: tempPlatform || t('outb.c.083'),
            vehicle_status: tempVehicle || t('outb.c.084'),
          },
    [selectedSimDriver, tempName, tempPhone, tempCity, tempPlatform, tempVehicle, lang],
  )

  // 通话进行中钉选保活槽位且计时器不暂停（规则 §6）
  useKeepAlivePin(simStatus === 'ringing' || simStatus === 'live', { key: 'outbound-sim-call' })

  // 通话时长计时器
  useEffect(() => {
    if (simStatus !== 'ringing' && simStatus !== 'live') return
    const timer = window.setInterval(() => {
      setSimElapsed((prev) => prev + 1)
    }, 1000)
    return () => window.clearInterval(timer)
  }, [simStatus])

  // 自动滚动消息区
  useEffect(() => {
    const el = chatLogRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [simMessages.length, simStatus])

  const stopSpeech = useCallback(() => {
    try {
      if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
        window.speechSynthesis.cancel()
      }
    } catch {
      /* ignore */
    }
    setIsSpeaking(false)
  }, [])

  const speakText = useCallback(
    (text: string) => {
      if (!ttsEnabled || !ttsSupported || !text.trim()) return
      try {
        window.speechSynthesis.cancel()
        const utt = new SpeechSynthesisUtterance(text)
        const localeTag = getLocaleTag()
        utt.lang = localeTag
        utt.rate = ttsRate
        const voices = window.speechSynthesis.getVoices()
        const prefix = localeTag.slice(0, 2).toLowerCase()
        const matchedVoice = voices.find((v) => v.lang.toLowerCase().startsWith(prefix))
        if (matchedVoice) utt.voice = matchedVoice
        utt.onstart = () => setIsSpeaking(true)
        utt.onend = () => setIsSpeaking(false)
        utt.onerror = () => setIsSpeaking(false)
        window.speechSynthesis.speak(utt)
      } catch {
        setIsSpeaking(false)
      }
    },
    [ttsEnabled, ttsSupported, ttsRate, lang],
  )

  useEffect(() => {
    if (!ttsEnabled) stopSpeech()
  }, [ttsEnabled, stopSpeech])

  const stopListening = useCallback(() => {
    try {
      recognitionRef.current?.stop()
    } catch {
      /* ignore */
    }
    recognitionRef.current = null
    setIsListening(false)
  }, [])

  useEffect(() => {
    return () => {
      stopSpeech()
      stopListening()
    }
  }, [stopSpeech, stopListening])

  const toggleListening = () => {
    if (isListening) {
      stopListening()
      return
    }
    const Ctor = getSpeechRecognitionCtor()
    if (!Ctor) {
      setSpeechNotice(t('outb.c.086'))
      return
    }
    setSpeechNotice('')
    try {
      const rec = new Ctor()
      rec.lang = getLocaleTag()
      rec.continuous = false
      rec.interimResults = true
      rec.maxAlternatives = 1
      rec.onresult = (ev) => {
        let combined = ''
        for (let i = 0; i < ev.results.length; i++) {
          combined += ev.results[i][0]?.transcript ?? ''
        }
        if (combined.trim()) setDriverInput(combined.trim())
      }
      rec.onerror = (ev) => {
        setSpeechNotice(t('outb.t.asrErr', { err: ev.error || t('outb.t.micUnavail') }))
        setIsListening(false)
      }
      rec.onend = () => {
        setIsListening(false)
        recognitionRef.current = null
      }
      recognitionRef.current = rec
      rec.start()
      setIsListening(true)
    } catch {
      setSpeechNotice(t('outb.c.087'))
      setIsListening(false)
    }
  }

  const startSim = useAction(async () => {
    stopSpeech()
    stopListening()
    setSimSummary('')
    setSimOutcome('')
    setSimElapsed(0)
    setSimStatus('ringing')
    setSimStage('opening')
    setSimMessages([])
    setSimPhoneMasked(activeSimDriverInfo.phone)

    try {
      let targetCampaignId = selectedSimCampaign?.id || ''
      if (!targetCampaignId) {
        const preset = presetsQ.data?.presets?.[0] ?? getFallbackPresets()[0]
        const created = await api.post<{ ok?: boolean; error?: string; item?: OutboundCampaign }>(
          '/api/outbound/campaigns',
          {
            name: preset.name,
            industry: preset.industry || 'ride_hailing',
            mode: 'simulator',
            opening_template: preset.opening_template || '',
            reward_policy: preset.reward_policy || '',
            wechat_hook: preset.wechat_hook || '',
            persona_prompt: preset.persona_prompt || '',
          },
        )
        assertOk(created, t('outb.c.088'))
        targetCampaignId = created.item?.id || ''
        if (targetCampaignId) {
          setSimCampaignId(targetCampaignId)
          campaignsQ.reload()
        }
      }

      const res = await api.post<SimStartResp>('/api/outbound/sim/start', {
        campaign_id: targetCampaignId,
        driver_id: selectedSimDriver ? selectedSimDriver.id : null,
        mock_driver: selectedSimDriver ? null : activeSimDriverInfo,
      })
      assertOk(res, t('outb.c.089'))

      const cid = res.call_id || res.call?.id || ''
      setSimCallId(cid)
      setSimStatus('live')
      setSimStage(res.stage || 'opening')
      if (res.call?.driver_phone_masked) {
        setSimPhoneMasked(res.call.driver_phone_masked)
      }

      const openText =
        res.opening_text ||
        res.call?.transcript?.[0]?.text ||
        renderOpeningScript(
          selectedSimCampaign?.opening_template,
          activeSimDriverInfo,
          selectedSimCampaign,
        )
      const initialTurns: OutboundTurn[] =
        Array.isArray(res.call?.transcript) && res.call.transcript.length > 0
          ? res.call.transcript
          : [{ role: 'assistant', text: openText, stage: res.stage || 'opening' }]
      setSimMessages(initialTurns)
      if (openText) speakText(openText)
      return res
    } catch (e) {
      setSimStatus('idle')
      throw e
    }
  })

  const sendSimTurn = useAction(async (rawText: string) => {
    const text = rawText.trim()
    if (!text || simStatus !== 'live' || !simCallId) return null
    setDriverInput('')
    setSimMessages((prev) => [...prev, { role: 'user', text }])

    const res = await api.post<SimTurnResp>(
      '/api/outbound/sim/turn',
      {
        call_id: simCallId,
        driver_text: text,
      },
      undefined,
      90000,
    )
    assertOk(res, t('outb.c.090'))

    if (res.stage) setSimStage(res.stage)
    if (res.reply_text) {
      setSimMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          text: res.reply_text || '',
          stage: res.stage || simStage,
          intent: res.intent,
          engine: res.engine,
          latency_ms: res.latency_ms,
        },
      ])
      speakText(res.reply_text)
    }

    if (res.hangup || res.call?.call_status === 'completed') {
      setSimStatus('ended')
      if (res.summary) setSimSummary(res.summary)
      if (res.outcome) setSimOutcome(res.outcome)
      statsQ.reload()
      callsQ.reload()
      driversQ.reload()
    }
    return res
  })

  const endSim = useAction(async () => {
    stopSpeech()
    stopListening()
    if (!simCallId) {
      setSimStatus('ended')
      return null
    }
    const res = await api.post<SimEndResp>('/api/outbound/sim/end', {
      call_id: simCallId,
    })
    assertOk(res, t('outb.c.091'))
    setSimStatus('ended')
    if (res.call?.summary) setSimSummary(res.call.summary)
    if (res.call?.outcome) setSimOutcome(res.call.outcome)
    statsQ.reload()
    callsQ.reload()
    driversQ.reload()
    return res
  })

  const handleComposerSubmit = (e: FormEvent) => {
    e.preventDefault()
    if (!driverInput.trim() || simStatus !== 'live' || sendSimTurn.busy) return
    void sendSimTurn.run(driverInput)
  }

  // ---------------------------------------------------------------- Tab 2: 司机资料库 (CRM)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const [isDraggingFile, setIsDraggingFile] = useState<boolean>(false)
  const [importFeedback, setImportFeedback] = useState<string>('')

  const [importModalOpen, setImportModalOpen] = useState<boolean>(false)
  const [importModalMode, setImportModalMode] = useState<'batch' | 'single'>('batch')
  const [batchText, setBatchText] = useState<string>(draftStr('batchText', ''))
  const [batchDefaultCity, setBatchDefaultCity] = useState<string>(t('outb.c.082'))
  const [batchDefaultPlatform, setBatchDefaultPlatform] = useState<string>(t('outb.c.092'))

  const [newDriverName, setNewDriverName] = useState<string>('')
  const [newDriverPhone, setNewDriverPhone] = useState<string>('')
  const [newDriverCity, setNewDriverCity] = useState<string>(t('outb.c.082'))
  const [newDriverPlatform, setNewDriverPlatform] = useState<string>(t('outb.c.092'))
  const [newDriverVehicle, setNewDriverVehicle] = useState<string>(t('outb.c.093'))
  const [newDriverTags, setNewDriverTags] = useState<string>('')
  const [newDriverNotes, setNewDriverNotes] = useState<string>('')

  const uploadDriverFile = useAction(async (file: File) => {
    setImportFeedback('')
    const fd = new FormData()
    fd.append('file', file)
    const resp = await fetch('/api/outbound/drivers/import_file', {
      method: 'POST',
      headers: buildAuthHeaders({ Accept: 'application/json' }),
      body: fd,
      credentials: 'same-origin',
    })
    if (resp.status === 401) {
      if (getConsoleToken()) window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT))
      throw new ApiError(401, t('outb.c.094'), [t('outb.c.095')], 'unauthorized')
    }
    const text = await resp.text()
    let parsed: ImportResp = {}
    if (text) {
      try {
        parsed = JSON.parse(text) as ImportResp
      } catch {
        throw new ApiError(resp.ok ? 500 : resp.status, text.slice(0, 240))
      }
    }
    if (!resp.ok) {
      const errMsgs = (parsed.errors ?? []).map((item) =>
        typeof item === 'string'
          ? item
          : t('outb.t.importRowErr', { row: item.row ?? '?', phone: item.phone ?? '', reason: item.reason ?? t('outb.t.fmtErr') }),
      )
      throw new ApiError(
        resp.status,
        parsed.error || t('outb.t.fileImportHttp', { status: resp.status }),
        errMsgs.length ? errMsgs : [parsed.error || text.slice(0, 200)],
      )
    }
    assertOk(parsed, t('outb.c.096'))
    const inserted = parsed.inserted ?? 0
    const updated = parsed.updated ?? 0
    const skipped = parsed.skipped ?? 0
    setImportFeedback(
      t('outb.t.importDone', { inserted, updated, skippedPart: skipped ? t('outb.t.importSkippedPart', { n: skipped }) : '' }),
    )
    driversQ.reload()
    statsQ.reload()
    return parsed
  })

  const downloadTemplate = useAction(async () => {
    const resp = await fetch('/api/outbound/drivers/template.csv', {
      headers: buildAuthHeaders({ Accept: 'text/csv' }),
      credentials: 'same-origin',
    })
    if (!resp.ok) {
      throw new ApiError(resp.status, t('outb.t.dlTplHttp', { status: resp.status }))
    }
    const blob = await resp.blob()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'driver_leads_template.csv'
    a.style.display = 'none'
    document.body.appendChild(a)
    a.click()
    window.setTimeout(() => {
      try {
        document.body.removeChild(a)
      } catch {
        /* ignore */
      }
      URL.revokeObjectURL(url)
    }, 1500)
    return true
  })

  const importDriversText = useAction(async () => {
    if (importModalMode === 'batch') {
      const payload = parseBatchTextPayload(batchText, batchDefaultCity, batchDefaultPlatform)
      const res = await api.post<ImportResp>('/api/outbound/drivers/import', payload)
      assertOk(res, t('outb.c.097'))
      setImportFeedback(
        t('outb.t.batchImportDone', { inserted: res.inserted ?? 0, updated: res.updated ?? 0, skipped: res.skipped ?? 0 }),
      )
      setBatchText('')
      setImportModalOpen(false)
      driversQ.reload()
      statsQ.reload()
      return res
    }
    const res = await api.post<{ ok?: boolean; error?: string }>('/api/outbound/drivers', {
      name: newDriverName.trim(),
      phone: newDriverPhone.trim(),
      city: newDriverCity.trim(),
      platform: newDriverPlatform.trim(),
      vehicle_status: newDriverVehicle.trim(),
      tags: newDriverTags.trim(),
      notes: newDriverNotes.trim(),
    })
    assertOk(res, t('outb.c.098'))
    setImportFeedback(t('outb.t.driverAdded', { name: newDriverName.trim() || newDriverPhone.trim() }))
    setNewDriverName('')
    setNewDriverPhone('')
    setNewDriverTags('')
    setNewDriverNotes('')
    setImportModalOpen(false)
    driversQ.reload()
    statsQ.reload()
    return res
  })

  const updateDriverStatus = useAction(async (driverId: number, status: string) => {
    const patch: Record<string, unknown> = { status }
    if (status === 'wechat_added') patch.wechat_added = true
    const res = await api.patch<{ ok?: boolean; error?: string }>(
      `/api/outbound/drivers/${driverId}`,
      patch,
    )
    assertOk(res, t('outb.c.099'))
    driversQ.reload()
    statsQ.reload()
    return res
  })

  const deleteDriver = useAction(async (driverId: number) => {
    const res = await api.delete<{ ok?: boolean; error?: string }>(
      `/api/outbound/drivers/${driverId}`,
    )
    assertOk(res, t('outb.c.100'))
    driversQ.reload()
    statsQ.reload()
    return res
  })

  // 普通用户极简视图：快速添加客户 / 从线索雷达一键导入 / 快捷修改手机号
  const [quickName, setQuickName] = useState<string>(draftStr('quickName', ''))
  const [quickPhone, setQuickPhone] = useState<string>(draftStr('quickPhone', ''))
  const [quickCity, setQuickCity] = useState<string>(draftStr('quickCity', ''))
  const [editingPhoneId, setEditingPhoneId] = useState<number | null>(null)
  const [editingPhoneVal, setEditingPhoneVal] = useState<string>('')

  const quickAddDriver = useAction(async () => {
    setImportFeedback('')
    const phone = quickPhone.trim()
    const name = quickName.trim() || t('outb.c.101')
    if (!phone) {
      throw new ApiError(400, t('outb.c.102'))
    }
    const res = await api.post<{ ok?: boolean; error?: string }>('/api/outbound/drivers', {
      name,
      phone,
      city: quickCity.trim(),
    })
    assertOk(res, t('outb.c.103'))
    setQuickName('')
    setQuickPhone('')
    setQuickCity('')
    setImportFeedback(t('outb.t.leadAddedDot', { name }))
    toast.success(t('outb.t.leadAdded', { name }))
    driversQ.reload()
    statsQ.reload()
    return res
  })

  const importFromRadar = useAction(async () => {
    setImportFeedback('')
    const raw = await api.get<unknown>('/api/leads/items', { limit: 100 })
    const leads = unwrapList<Record<string, unknown>>(raw, ['items', 'leads'])
    const rows: Array<Record<string, string>> = []
    const seenPhones = new Set<string>()
    for (const item of leads) {
      const content = String(item.comment_text ?? item.content ?? '')
      const match = content.match(/1[3-9]\d{9}/)
      if (!match) continue
      const phone = match[0]
      if (seenPhones.has(phone)) continue
      seenPhones.add(phone)
      rows.push({
        name: String(item.author_name ?? item.nickname ?? t('outb.c.104')).trim() || t('outb.c.104'),
        phone,
        city: String(item.peer_ip_label ?? '').trim(),
        platform: t('outb.c.105'),
        notes: content.slice(0, 100),
      })
    }
    if (rows.length === 0) {
      toast.info(t('outb.c.106'), {
        title: t('outb.c.107'),
      })
      return null
    }
    const res = await api.post<ImportResp>('/api/outbound/drivers/import', { rows })
    assertOk(res, t('outb.c.108'))
    const msg = t('outb.t.radarImportDone', { inserted: res.inserted ?? 0, updatedPart: res.updated ? t('outb.t.radarUpdatedPart', { n: res.updated }) : '' })
    setImportFeedback(msg)
    toast.success(msg)
    driversQ.reload()
    statsQ.reload()
    return res
  })

  const saveDriverPhone = useAction(async (driverId: number, phone: string) => {
    const cleaned = phone.trim()
    if (!cleaned) {
      throw new ApiError(400, t('outb.c.109'))
    }
    const res = await api.patch<{ ok?: boolean; error?: string }>(
      `/api/outbound/drivers/${driverId}`,
      { phone: cleaned },
    )
    assertOk(res, t('outb.c.110'))
    setEditingPhoneId(null)
    setEditingPhoneVal('')
    toast.success(t('outb.c.111'))
    driversQ.reload()
    statsQ.reload()
    return res
  })

  const handleFileChange = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (file) void uploadDriverFile.run(file)
  }

  const handleFileDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    setIsDraggingFile(false)
    const file = e.dataTransfer.files?.[0]
    if (file) void uploadDriverFile.run(file)
  }

  const handleSimDriver = (driver: OutboundDriver) => {
    setSimDriverId(String(driver.id))
    if (campaigns.length > 0 && campOpening.trim().length > 0) {
      setActiveStep('sim')
    } else {
      toast.info(
        t('outb.t.pickedForSim', { name: driver.name || t('outb.t.thisDriver') }),
        { title: t('outb.c.112') },
      )
      setActiveStep('script')
    }
  }

  // ---------------------------------------------------------------- Step 2 & 4: 活动话术配置与通道下发
  const [editingCampaignId, setEditingCampaignId] = useState<string>('')
  const [campName, setCampName] = useState<string>(() => draftStr('campName', getFallbackPresets()[0].name))
  const [campMode, setCampMode] = useState<CampaignMode>('simulator')
  const [campOpening, setCampOpening] = useState<string>(() => draftStr('campOpening', getFallbackPresets()[0].opening_template || ''))
  const [campReward, setCampReward] = useState<string>(() => draftStr('campReward', getFallbackPresets()[0].reward_policy || ''))
  const [campWechatHook, setCampWechatHook] = useState<string>(() => draftStr('campWechatHook', getFallbackPresets()[0].wechat_hook || ''))
  const [campPersona, setCampPersona] = useState<string>(() => draftStr('campPersona', getFallbackPresets()[0].persona_prompt || ''))
  const draftOwnerRef = useRef<string | undefined>(user?.id)
  const skipDraftWriteRef = useRef(false)
  useEffect(() => {
    if (draftOwnerRef.current === user?.id) return
    draftOwnerRef.current = user?.id
    skipDraftWriteRef.current = true
    const d = readSessionDraft<Record<string, unknown>>(user?.id, outboundDraftKey, {})
    const pick = (k: string, fb: string) => (typeof d[k] === 'string' ? (d[k] as string) : fb)
    setDriverSearchInput(pick('driverSearchInput', ''))
    setTempName(pick('tempName', t('outb.c.081')))
    setTempPhone(pick('tempPhone', '13800135678'))
    setTempCity(pick('tempCity', t('outb.c.082')))
    setTempPlatform(pick('tempPlatform', t('outb.c.083')))
    setTempVehicle(pick('tempVehicle', t('outb.c.084')))
    setDriverInput(pick('driverInput', ''))
    setBatchText(pick('batchText', ''))
    setQuickName(pick('quickName', ''))
    setQuickPhone(pick('quickPhone', ''))
    setQuickCity(pick('quickCity', ''))
    const fallbackPreset0 = getFallbackPresets()[0]
    setCampName(pick('campName', fallbackPreset0.name))
    setCampOpening(pick('campOpening', fallbackPreset0.opening_template || ''))
    setCampReward(pick('campReward', fallbackPreset0.reward_policy || ''))
    setCampWechatHook(pick('campWechatHook', fallbackPreset0.wechat_hook || ''))
    setCampPersona(pick('campPersona', fallbackPreset0.persona_prompt || ''))
  }, [user?.id])
  useEffect(() => {
    if (skipDraftWriteRef.current) {
      skipDraftWriteRef.current = false
      return
    }
    writeSessionDraft(user?.id, outboundDraftKey, {
      driverSearchInput, tempName, tempPhone, tempCity, tempPlatform, tempVehicle,
      driverInput, batchText, quickName, quickPhone, quickCity,
      campName, campOpening, campReward, campWechatHook, campPersona,
    })
  }, [
    user?.id, driverSearchInput, tempName, tempPhone, tempCity, tempPlatform, tempVehicle,
    driverInput, batchText, quickName, quickPhone, quickCity,
    campName, campOpening, campReward, campWechatHook, campPersona,
  ])
  const [campWinStart, setCampWinStart] = useState<string>('09:00')
  const [campWinEnd, setCampWinEnd] = useState<string>('20:00')
  const [campCooldown, setCampCooldown] = useState<string>('3')
  const [campSaveFeedback, setCampSaveFeedback] = useState<string>('')
  const [ignoreWindow, setIgnoreWindow] = useState<boolean>(false)
  const [dryRunDispatch, setDryRunDispatch] = useState<boolean>(true)
  const [launchFeedback, setLaunchFeedback] = useState<string>('')
  const [dispatchPreview, setDispatchPreview] = useState<{
    open: boolean
    mode: string
    eligible: number
    skipped: { dnc?: number; wechat_added?: number; cooldown?: number }
    items: DispatchPreviewItem[]
  }>({ open: false, mode: 'simulator', eligible: 0, skipped: {}, items: [] })

  const [gwUrl, setGwUrl] = useState<string>('')
  const [gwToken, setGwToken] = useState<string>('')
  const [gwHasToken, setGwHasToken] = useState<boolean>(false)
  const [gwSaveFeedback, setGwSaveFeedback] = useState<string>('')
  const [webhookTestAsr, setWebhookTestAsr] = useState<string>(t('outb.c.113'))
  const [webhookTestResp, setWebhookTestResp] = useState<string>('')
  const [protocolOpen, setProtocolOpen] = useState<boolean>(false)

  const fillCampaignForm = useCallback((c: OutboundCampaign) => {
    setEditingCampaignId(c.id)
    setSimCampaignId(c.id)
    setCampName(c.name || '')
    const m = c.mode === 'manual_assist' || c.mode === 'webhook' ? c.mode : 'simulator'
    setCampMode(m)
    setCampOpening(c.opening_template || '')
    setCampReward(c.reward_policy || '')
    setCampWechatHook(c.wechat_hook || '')
    setCampPersona(c.persona_prompt || '')
    setCampWinStart(c.call_window_start || '09:00')
    setCampWinEnd(c.call_window_end || '20:00')
    setCampCooldown(String(c.cooldown_days ?? 3))
    setCampSaveFeedback('')
    setGwUrl(c.gateway_url || '')
    setGwHasToken(!!c.has_gateway_token)
    setGwToken('')
    setGwSaveFeedback('')
  }, [])

  const resetCampaignForm = () => {
    setEditingCampaignId('')
    setCampName('')
    setCampMode('simulator')
    setCampOpening(getFallbackPresets()[0].opening_template || '')
    setCampReward('')
    setCampWechatHook('')
    setCampPersona('')
    setCampWinStart('09:00')
    setCampWinEnd('20:00')
    setCampCooldown('3')
    setCampSaveFeedback('')
    setGwUrl('')
    setGwToken('')
    setGwHasToken(false)
    setGwSaveFeedback('')
  }

  useEffect(() => {
    if (!editingCampaignId && campaigns.length > 0) {
      fillCampaignForm(campaigns[0])
    }
  }, [campaigns, editingCampaignId, fillCampaignForm])

  const saveCampaign = useAction(async () => {
    setCampSaveFeedback('')
    const payload: Record<string, unknown> = {
      name: campName.trim(),
      industry: 'ride_hailing',
      mode: campMode,
      opening_template: campOpening.trim(),
      reward_policy: campReward.trim(),
      wechat_hook: campWechatHook.trim(),
      persona_prompt: campPersona.trim(),
      call_window_start: campWinStart.trim() || '09:00',
      call_window_end: campWinEnd.trim() || '20:00',
      cooldown_days: Math.max(0, Number.parseInt(campCooldown, 10) || 0),
    }
    if (gwUrl.trim()) payload.gateway_url = gwUrl.trim()
    if (gwToken.trim()) payload.gateway_token = gwToken.trim()

    const isUpdate = Boolean(editingCampaignId)
    const res = editingCampaignId
      ? await api.patch<{ ok?: boolean; error?: string; item?: OutboundCampaign }>(
          `/api/outbound/campaigns/${encodeURIComponent(editingCampaignId)}`,
          payload,
        )
      : await api.post<{ ok?: boolean; error?: string; item?: OutboundCampaign }>(
          '/api/outbound/campaigns',
          payload,
        )
    assertOk(res, t('outb.c.114'))
    setGwToken('')
    if (res.item) fillCampaignForm(res.item)
    const msg = isUpdate
      ? t('outb.t.campUpdated', { name: res.item?.name || campName.trim() })
      : t('outb.t.campCreated', { name: res.item?.name || campName.trim() })
    setCampSaveFeedback(msg)
    toast.success(msg)
    campaignsQ.reload()
    statsQ.reload()
    return res
  })

  const switchOutboundMode = useAction(async (nextMode: CampaignMode) => {
    if (nextMode === 'webhook' && campMode !== 'webhook') {
      const ok = window.confirm(
        showDetails
          ? t('outb.c.115')
          : t('outb.c.116'),
      )
      if (!ok) return null
    }
    setCampMode(nextMode)
    const targetId = editingCampaignId || campaigns[0]?.id
    if (targetId) {
      const res = await api.patch<{ ok?: boolean; error?: string; item?: OutboundCampaign }>(
        `/api/outbound/campaigns/${encodeURIComponent(targetId)}`,
        { mode: nextMode },
      )
      assertOk(res, t('outb.c.117'))
      if (res.item) fillCampaignForm(res.item)
      campaignsQ.reload()
    }
    if (nextMode === 'simulator') {
      setDryRunDispatch(true)
    }
    setLaunchFeedback(
      showDetails
        ? nextMode === 'simulator'
          ? t('outb.c.118')
          : nextMode === 'manual_assist'
            ? t('outb.c.119')
            : t('outb.c.120')
        : nextMode === 'simulator'
          ? t('outb.c.121')
          : nextMode === 'manual_assist'
            ? t('outb.c.122')
            : t('outb.c.123'),
    )
    return nextMode
  })

  const launchCampaign = useAction(async (forceDryRun?: boolean) => {
    setLaunchFeedback('')
    const useDryRun = forceDryRun !== undefined ? forceDryRun : dryRunDispatch
    const targetId = editingCampaignId || campaigns[0]?.id
    if (!targetId) {
      throw new ApiError(400, showDetails ? t('outb.c.124') : t('outb.c.125'))
    }
    if (!useDryRun && campMode === 'webhook') {
      const ok = window.confirm(
        showDetails
          ? t('outb.c.126')
          : t('outb.c.127'),
      )
      if (!ok) return null
    }
    const res = await api.post<DispatchResp>(
      `/api/outbound/campaigns/${encodeURIComponent(targetId)}/dispatch`,
      { limit: 20, ignore_window: ignoreWindow, dry_run: useDryRun },
      undefined,
      120000,
    )
    assertOk(res, useDryRun ? (showDetails ? t('outb.c.128') : t('outb.c.129')) : (showDetails ? t('outb.c.130') : t('outb.c.131')))
    const sk = res.skipped ?? {}
    if (useDryRun || res.dry_run) {
      setDispatchPreview({
        open: true,
        mode: String(res.mode || campMode),
        eligible: res.eligible ?? res.dispatched ?? 0,
        skipped: sk,
        items: Array.isArray(res.items) ? res.items : [],
      })
      setLaunchFeedback(
        showDetails
          ? t('outb.t.dryRunDoneAdv', { n: res.dispatched ?? 0, dnc: sk.dnc ?? 0, wx: sk.wechat_added ?? 0, cool: sk.cooldown ?? 0 })
          : t('outb.t.dryRunDoneSimple', { n: res.dispatched ?? 0, wx: sk.wechat_added ?? 0, dnc: sk.dnc ?? 0 }),
      )
    } else {
      setLaunchFeedback(
        showDetails
          ? t('outb.t.dispatchDoneAdv', { ok: res.dispatched ?? 0, fail: res.failed ?? 0, dnc: sk.dnc ?? 0, wx: sk.wechat_added ?? 0, cool: sk.cooldown ?? 0 })
          : t('outb.t.dispatchDoneSimple', { ok: res.dispatched ?? 0, failPart: res.failed ? t('outb.t.dispatchFailPart', { n: res.failed }) : '' }),
      )
      callsQ.reload()
      statsQ.reload()
      driversQ.reload()
    }
    return res
  })

  const saveGateway = useAction(async () => {
    setGwSaveFeedback('')
    const targetId = editingCampaignId || campaigns[0]?.id
    if (!targetId) {
      throw new ApiError(400, t('outb.c.132'))
    }
    const payload: Record<string, unknown> = {
      gateway_url: gwUrl.trim(),
    }
    if (gwToken.trim()) {
      payload.gateway_token = gwToken.trim()
    }
    const res = await api.patch<{ ok?: boolean; error?: string; item?: OutboundCampaign }>(
      `/api/outbound/campaigns/${encodeURIComponent(targetId)}`,
      payload,
    )
    assertOk(res, t('outb.c.133'))
    setGwToken('')
    if (res.item) {
      setGwHasToken(!!res.item.has_gateway_token)
    }
    setGwSaveFeedback(t('outb.c.134'))
    campaignsQ.reload()
    return res
  })

  const clearGatewayToken = useAction(async () => {
    const targetId = editingCampaignId || campaigns[0]?.id
    if (!targetId) return null
    const res = await api.patch<{ ok?: boolean; error?: string; item?: OutboundCampaign }>(
      `/api/outbound/campaigns/${encodeURIComponent(targetId)}`,
      { clear_gateway_token: true },
    )
    assertOk(res, t('outb.c.135'))
    setGwHasToken(false)
    setGwSaveFeedback(t('outb.c.136'))
    campaignsQ.reload()
    return res
  })

  const testWebhookTurn = useAction(async () => {
    const cid = editingCampaignId || campaigns[0]?.id
    const res = await api.post<Record<string, unknown>>(
      '/api/outbound/webhook/turn',
      {
        call_id: `webhook_test_${Date.now().toString(36)}`,
        driver_text: webhookTestAsr.trim() || t('outb.c.113'),
        campaign_id: cid || undefined,
      },
      undefined,
      90000,
    )
    assertOk(res, t('outb.c.137'))
    setWebhookTestResp(JSON.stringify(res, null, 2))
    callsQ.reload()
    return res
  })

  // ---------------------------------------------------------------- Tab 4: 通话记录与坐席队列
  const [detailCall, setDetailCall] = useState<OutboundCall | null>(null)
  const [copiedCallId, setCopiedCallId] = useState<string>('')

  const [resolveCall, setResolveCall] = useState<OutboundCall | null>(null)
  const [resolveOutcome, setResolveOutcome] = useState<string>('wechat_added')
  const [resolveSummary, setResolveSummary] = useState<string>('')

  const submitResolveCall = useAction(async () => {
    if (!resolveCall) return null
    const res = await api.post<SimEndResp>('/api/outbound/sim/end', {
      call_id: resolveCall.id,
      outcome: resolveOutcome,
      summary: resolveSummary.trim() || undefined,
    })
    assertOk(res, t('outb.c.138'))
    setResolveCall(null)
    setResolveSummary('')
    callsQ.reload()
    driversQ.reload()
    statsQ.reload()
    return res
  })

  const handleCopyOpening = (row: OutboundCall) => {
    const camp = row.campaign_id ? campaignMap.get(row.campaign_id) : undefined
    const text =
      row.transcript?.[0]?.text ||
      renderOpeningScript(
        camp?.opening_template,
        { name: row.driver_name },
        camp,
      )
    void navigator.clipboard?.writeText(text).then(() => {
      setCopiedCallId(row.id)
      window.setTimeout(() => setCopiedCallId((cur) => (cur === row.id ? '' : cur)), 1500)
    })
  }

  // ---------------------------------------------------------------- 核心 KPI 统计
  const statsSummary = useMemo(() => {
    const dStats = statsQ.data?.drivers
    const cStats = statsQ.data?.calls
    const byStatus = dStats?.by_status ?? {}

    const totalDrivers = dStats?.total ?? drivers.length
    const pendingDrivers =
      byStatus.pending ?? drivers.filter((d) => !d.status || d.status === 'pending').length

    const totalCalls = cStats?.total ?? allCalls.length
    const callByStatus = cStats?.by_status ?? {}
    const failedCalls = callByStatus.failed ?? 0
    const queuedCalls = callByStatus.queued ?? 0
    const connectedCalls = cStats
      ? Math.max(0, totalCalls - failedCalls - queuedCalls)
      : allCalls.filter((c) => c.call_status === 'completed' || c.call_status === 'in_progress')
          .length

    const wechatAdded =
      dStats?.wechat_added ??
      drivers.filter((d) => d.status === 'wechat_added' || d.wechat_added).length
    const interestedDrivers =
      (byStatus.interested ?? 0) + (byStatus.wechat_intent ?? 0)
    const convertedCount = wechatAdded + interestedDrivers
    const conversionRatePct =
      totalDrivers > 0 ? ((wechatAdded / totalDrivers) * 100).toFixed(1) : '0.0'

    return {
      totalDrivers,
      pendingDrivers,
      connectedCalls,
      wechatAdded,
      interestedDrivers,
      convertedCount,
      totalCalls,
      conversionRatePct,
    }
  }, [statsQ.data, drivers, allCalls])

  // ---------------------------------------------------------------- 表格列定义
  const driverColumns: TableColumn<OutboundDriver>[] = [
    {
      key: 'name',
      label: t('outb.c.139'),
      shrink: true,
      render: (r) => <strong>{r.name || t('outb.c.140')}</strong>,
    },
    {
      key: 'phone_masked',
      label: t('outb.c.141'),
      shrink: true,
      render: (r) => <Mono>{r.phone_masked || '—'}</Mono>,
    },
    {
      key: 'city',
      label: t('outb.c.142'),
      shrink: true,
      render: (r) => <span>{r.city || '—'}</span>,
    },
    {
      key: 'vehicle_status',
      label: t('outb.c.143'),
      render: (r) => (
        <span className="hint">
          {r.vehicle_status || t('outb.c.144')}
          {r.tags ? ` · ${r.tags}` : ''}
        </span>
      ),
    },
    {
      key: 'platform',
      label: t('outb.c.145'),
      shrink: true,
      render: (r) => <Badge tone="neutral">{r.platform || t('outb.c.085')}</Badge>,
    },
    {
      key: 'call_count',
      label: t('outb.c.146'),
      num: true,
      shrink: true,
      render: (r) => <span>{r.call_count ?? 0}</span>,
    },
    {
      key: 'status',
      label: t('outb.c.147'),
      shrink: true,
      render: (r) => {
        const meta = driverStatusMeta(r.status)
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'last_summary',
      label: t('outb.c.148'),
      clip: 28,
      render: (r) => (
        <span className="hint clamp-2" title={r.last_summary || r.notes || ''}>
          {r.last_summary || r.notes || '—'}
        </span>
      ),
    },
    {
      key: 'actions',
      label: t('outb.c.149'),
      shrink: true,
      render: (r) => (
        <Row gap={6}>
          <Button size="sm" kind="primary" onClick={() => handleSimDriver(r)}>
            {t('outb.c.150')}
          </Button>
          <Button
            size="sm"
            disabled={updateDriverStatus.busy || r.status === 'wechat_added'}
            onClick={() => void updateDriverStatus.run(r.id, 'wechat_added')}
          >
            {t('outb.c.151')}
          </Button>
          <Button
            size="sm"
            kind="ghost"
            disabled={updateDriverStatus.busy || r.status === 'dnc'}
            onClick={() => void updateDriverStatus.run(r.id, 'dnc')}
          >
            {t('outb.c.057')}
          </Button>
          <Button
            size="sm"
            kind="danger"
            disabled={deleteDriver.busy}
            onClick={() => void deleteDriver.run(r.id)}
          >
            {t('common.delete')}
          </Button>
        </Row>
      ),
    },
  ]

  const callColumns: TableColumn<OutboundCall>[] = [
    {
      key: 'driver_name',
      label: t('outb.c.152'),
      shrink: true,
      render: (r) => (
        <div className="stack-sm" style={{ gap: 2 }}>
          <strong>{r.driver_name || t('outb.c.153')}</strong>
          <span className="hint">{r.driver_phone_masked || '—'}</span>
        </div>
      ),
    },
    {
      key: 'campaign_id',
      label: t('outb.c.154'),
      render: (r) => {
        const camp = r.campaign_id ? campaignMap.get(r.campaign_id) : undefined
        return <span className="clamp-1">{camp?.name || r.campaign_id || '—'}</span>
      },
    },
    {
      key: 'mode',
      label: t('outb.c.155'),
      shrink: true,
      render: (r) => {
        const meta = callModeMeta(r.mode)
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'call_status',
      label: t('outb.c.147'),
      shrink: true,
      render: (r) => {
        const meta = callStatusMeta(r.call_status)
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'outcome',
      label: t('outb.c.156'),
      shrink: true,
      render: (r) => <Badge tone={outcomeTone(r.outcome)}>{outcomeLabel(r.outcome)}</Badge>,
    },
    {
      key: 'turns_count',
      label: t('outb.c.157'),
      num: true,
      shrink: true,
      render: (r) => <span>{r.turns_count ?? r.transcript?.length ?? 0}</span>,
    },
    {
      key: 'summary',
      label: t('outb.c.158'),
      clip: 32,
      render: (r) => (
        <span className="hint clamp-2" title={r.summary || ''}>
          {r.summary || '—'}
        </span>
      ),
    },
    {
      key: 'started_at',
      label: t('outb.c.159'),
      shrink: true,
      render: (r) => <span className="hint">{ago(r.ended_at || r.started_at)}</span>,
    },
    {
      key: 'actions',
      label: t('outb.c.149'),
      shrink: true,
      render: (r) => (
        <Row gap={6}>
          <Button size="sm" kind="ghost" onClick={() => setDetailCall(r)}>
            {t('common.detail')}
          </Button>
          {r.mode === 'manual_assist' && (
            <>
              <Button size="sm" onClick={() => handleCopyOpening(r)}>
                {copiedCallId === r.id ? t('outb.c.160') : t('outb.c.161')}
              </Button>
              <Button
                size="sm"
                kind="primary"
                onClick={() => {
                  submitResolveCall.clear()
                  setResolveCall(r)
                  setResolveOutcome(r.outcome || 'wechat_added')
                  setResolveSummary(r.summary || '')
                }}
              >
                {t('outb.c.162')}
              </Button>
            </>
          )}
        </Row>
      ),
    },
  ]

  const withPhoneCount = useMemo(
    () => drivers.filter((d) => Boolean((d.phone_masked || '').trim())).length,
    [drivers],
  )

  const simpleDriverColumns: TableColumn<OutboundDriver>[] = [
    {
      key: 'name',
      label: t('outb.c.163'),
      shrink: true,
      render: (r) => <strong>{r.name || t('outb.c.101')}</strong>,
    },
    {
      key: 'phone_masked',
      label: t('outb.c.164'),
      shrink: true,
      render: (r) => <Mono>{r.phone_masked || t('outb.c.165')}</Mono>,
    },
    {
      key: 'city',
      label: t('outb.c.142'),
      shrink: true,
      render: (r) => <span>{r.city || '—'}</span>,
    },
    {
      key: 'status',
      label: t('outb.c.166'),
      shrink: true,
      render: (r) => {
        const meta = simpleDriverStatusMeta(r.status)
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'actions',
      label: t('outb.c.149'),
      shrink: true,
      render: (r) => (
        <Row gap={6}>
          <Button
            size="sm"
            kind="primary"
            disabled={updateDriverStatus.busy || r.status === 'wechat_added'}
            onClick={() => void updateDriverStatus.run(r.id, 'wechat_added')}
          >
            {r.status === 'wechat_added' ? t('outb.c.063') : t('outb.c.151')}
          </Button>
          <Button
            size="sm"
            kind="ghost"
            disabled={deleteDriver.busy}
            onClick={() => void deleteDriver.run(r.id)}
          >
            {t('outb.c.167')}
          </Button>
        </Row>
      ),
    },
  ]

  const simpleConfirmColumns: TableColumn<OutboundDriver>[] = [
    {
      key: 'name',
      label: t('outb.c.163'),
      shrink: true,
      render: (r) => <strong>{r.name || t('outb.c.101')}</strong>,
    },
    {
      key: 'phone_masked',
      label: t('outb.c.164'),
      render: (r) =>
        editingPhoneId === r.id ? (
          <Row gap={6}>
            <Input
              value={editingPhoneVal}
              onChange={setEditingPhoneVal}
              placeholder={t('outb.c.168')}
              style={{ width: 150 }}
              autoFocus
            />
            <Button
              size="sm"
              kind="primary"
              busy={saveDriverPhone.busy}
              disabled={!editingPhoneVal.trim()}
              onClick={() => void saveDriverPhone.run(r.id, editingPhoneVal)}
            >
              {t('outb.c.169')}
            </Button>
            <Button
              size="sm"
              kind="ghost"
              disabled={saveDriverPhone.busy}
              onClick={() => {
                setEditingPhoneId(null)
                setEditingPhoneVal('')
              }}
            >
              {t('outb.c.170')}
            </Button>
          </Row>
        ) : (
          <Row gap={8}>
            <Mono>{r.phone_masked || t('outb.c.165')}</Mono>
            <Badge tone={r.phone_masked ? 'ok' : 'warn'}>
              {r.phone_masked ? t('outb.c.171') : t('outb.c.172')}
            </Badge>
          </Row>
        ),
    },
    {
      key: 'status',
      label: t('outb.c.173'),
      shrink: true,
      render: (r) => {
        const meta = simpleDriverStatusMeta(r.status)
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'actions',
      label: t('outb.c.174'),
      shrink: true,
      render: (r) => (
        <Row gap={6}>
          {editingPhoneId !== r.id && (
            <Button
              size="sm"
              kind="ghost"
              onClick={() => {
                saveDriverPhone.clear()
                setEditingPhoneId(r.id)
                setEditingPhoneVal('')
              }}
            >
              {t('outb.c.175')}
            </Button>
          )}
          <Button
            size="sm"
            kind={r.status === 'dnc' ? 'default' : 'ghost'}
            disabled={updateDriverStatus.busy}
            onClick={() => void updateDriverStatus.run(r.id, r.status === 'dnc' ? 'pending' : 'dnc')}
          >
            {r.status === 'dnc' ? t('outb.c.176') : t('outb.c.066')}
          </Button>
        </Row>
      ),
    },
  ]

  const simpleCallColumns: TableColumn<OutboundCall>[] = [
    {
      key: 'driver_name',
      label: t('outb.c.177'),
      shrink: true,
      render: (r) => (
        <div className="stack-sm" style={{ gap: 2 }}>
          <strong>{r.driver_name || t('outb.c.101')}</strong>
          <span className="hint">{r.driver_phone_masked || '—'}</span>
        </div>
      ),
    },
    {
      key: 'outcome',
      label: t('outb.c.178'),
      shrink: true,
      render: (r) => (
        <Badge tone={outcomeTone(r.outcome)}>{simpleOutcomeLabel(r.outcome)}</Badge>
      ),
    },
    {
      key: 'summary',
      label: t('outb.c.179'),
      clip: 36,
      render: (r) => (
        <span className="hint clamp-2" title={r.summary || ''}>
          {r.summary || t('outb.c.180')}
        </span>
      ),
    },
    {
      key: 'started_at',
      label: t('outb.c.159'),
      shrink: true,
      render: (r) => <span className="hint">{ago(r.ended_at || r.started_at)}</span>,
    },
    {
      key: 'actions',
      label: t('outb.c.149'),
      shrink: true,
      render: (r) => (
        <Row gap={6}>
          <Button size="sm" kind="ghost" onClick={() => setDetailCall(r)}>
            {t('outb.c.181')}
          </Button>
          {r.mode === 'manual_assist' && (
            <Button
              size="sm"
              kind="primary"
              onClick={() => {
                submitResolveCall.clear()
                setResolveCall(r)
                setResolveOutcome(r.outcome || 'wechat_added')
                setResolveSummary(r.summary || '')
              }}
            >
              {t('outb.c.182')}
            </Button>
          )}
        </Row>
      ),
    },
  ]

  const currentStageIdx = normalizeStageIndex(simStage)
  const isWebhookLive = campMode === 'webhook' && !dryRunDispatch
  const isSimOrDry = campMode === 'simulator' || dryRunDispatch
  const heroToneClass = isWebhookLive
    ? 'is-live'
    : campMode === 'manual_assist' && !dryRunDispatch
      ? 'is-assist'
      : 'is-test'

  // 分步向导完成态与门禁（筛选条件下回退至总库统计，避免筛选临时归零误锁步骤）
  const driverCount =
    driverStatusFilter || driverSearchQuery
      ? Math.max(statsSummary.totalDrivers, drivers.length)
      : drivers.length
  const totalCallCount = callStatusFilter
    ? Math.max(statsSummary.totalCalls, allCalls.length)
    : allCalls.length
  const driversDone = driverCount > 0
  const scriptDone = campaigns.length > 0 && campOpening.trim().length > 0
  const simDone = simStatus === 'ended' || allCalls.some((c) => c.mode === 'simulator')
  const dispatchDone = totalCallCount > 0 || Boolean(launchFeedback)
  const callsUnlocked = (driverCount > 0 && campaigns.length > 0) || totalCallCount > 0

  const wizardSteps = useMemo<WizardStepDef<OutboundStep>[]>(() => {
    if (!showDetails) {
      return [
        {
          id: 'drivers',
          title: t('outb.c.183'),
          desc: t('outb.c.184'),
          done: driversDone,
          badge: driverCount > 0 ? t('outb.t.countPeople', { n: driverCount }) : t('outb.c.185'),
          lockReason: t('outb.c.186'),
        },
        {
          id: 'script',
          title: t('outb.c.187'),
          desc: t('outb.c.188'),
          unlocked: driversDone,
          done: scriptDone,
          badge: campaigns.length > 0 ? t('outb.t.countTasks', { n: campaigns.length }) : t('outb.c.189'),
          lockReason: t('outb.c.186'),
        },
        {
          id: 'sim',
          title: t('outb.c.190'),
          desc: t('outb.c.191'),
          optional: true,
          unlocked: driversDone && scriptDone,
          done: withPhoneCount > 0 || driversDone,
          badge: withPhoneCount > 0 ? t('outb.t.countWithPhone', { n: withPhoneCount }) : t('outb.c.192'),
          lockReason: !driversDone
            ? t('outb.c.186')
            : t('outb.c.193'),
        },
        {
          id: 'dispatch',
          title: t('outb.c.194'),
          desc: t('outb.c.195'),
          unlocked: driversDone && scriptDone,
          done: dispatchDone,
          badge: totalCallCount > 0 ? t('outb.t.calledCount', { n: totalCallCount }) : t('outb.c.196'),
          lockReason: t('outb.c.197'),
        },
      ]
    }
    return [
      {
        id: 'drivers',
        title: t('outb.c.198'),
        desc: t('outb.c.199'),
        done: driversDone,
        badge: driverCount > 0 ? t('outb.t.countPeople', { n: driverCount }) : t('outb.c.200'),
        lockReason: t('outb.c.201'),
      },
      {
        id: 'script',
        title: t('outb.c.202'),
        desc: t('outb.c.203'),
        unlocked: driversDone,
        done: scriptDone,
        badge: campaigns.length > 0 ? t('outb.t.countCampaigns', { n: campaigns.length }) : t('outb.c.204'),
        lockReason: t('outb.c.201'),
      },
      {
        id: 'sim',
        title: t('outb.c.205'),
        desc: t('outb.c.206'),
        optional: true,
        unlocked: driversDone && scriptDone,
        done: simDone,
        badge: simDone ? t('outb.c.207') : t('outb.c.208'),
        lockReason: !driversDone
          ? t('outb.c.201')
          : t('outb.c.209'),
      },
      {
        id: 'dispatch',
        title: t('outb.c.210'),
        desc: t('outb.c.211'),
        unlocked: driversDone && scriptDone,
        done: dispatchDone,
        badge: campMode === 'webhook' ? (gwUrl.trim() ? t('outb.c.212') : t('outb.c.213')) : t('outb.c.214'),
        lockReason: t('outb.c.215'),
      },
      {
        id: 'calls',
        title: t('outb.c.216'),
        desc: t('outb.c.217'),
        unlocked: callsUnlocked,
        done: totalCallCount > 0,
        badge: totalCallCount > 0 ? t('outb.t.countCalls', { n: totalCallCount }) : t('outb.c.045'),
        lockReason: t('outb.c.215'),
      },
    ]
  }, [
    showDetails,
    driversDone,
    driverCount,
    withPhoneCount,
    scriptDone,
    campaigns.length,
    simDone,
    dispatchDone,
    campMode,
    gwUrl,
    callsUnlocked,
    totalCallCount,
    lang,
  ])

  const previewDriverForScript = useMemo(() => {
    const first = drivers[0]
    if (first) {
      return {
        name: first.name || t('outb.c.081'),
        city: first.city || t('outb.c.082'),
        platform: first.platform || t('outb.c.083'),
      }
    }
    return { name: t('outb.c.081'), city: t('outb.c.082'), platform: t('outb.c.083') }
  }, [drivers, lang])

  const liveOpeningPreview = useMemo(
    () =>
      renderOpeningScript(campOpening, previewDriverForScript, {
        id: editingCampaignId || 'preview',
        name: campName,
        opening_template: campOpening,
        reward_policy: campReward,
        wechat_hook: campWechatHook,
      }),
    [
      campOpening,
      previewDriverForScript,
      editingCampaignId,
      campName,
      campReward,
      campWechatHook,
      lang,
    ],
  )

  const activeDispatchCampaign = useMemo(
    () => campaigns.find((c) => c.id === editingCampaignId) ?? campaigns[0] ?? null,
    [campaigns, editingCampaignId],
  )

  const handleGoGatewayConfig = () => {
    if (!driversDone || !scriptDone) {
      toast.info(
        !driversDone
          ? t('outb.c.218')
          : t('outb.c.219'),
        { title: t('outb.c.220') },
      )
    }
    setActiveStep('dispatch')
  }

  const headerActions = (
    <Row gap={8}>
      <Button
        onClick={refreshAll}
        busy={statsQ.loading || campaignsQ.loading || driversQ.loading || callsQ.loading}
      >
        🔄 {t('common.refresh')}
      </Button>
      <Button
        kind="primary"
        onClick={() => void loadPresets.run()}
        busy={loadPresets.busy}
      >
        {t('outb.c.221')}
      </Button>
    </Row>
  )

  const innerContent = (
      <Stack gap={10}>
        {showDetails ? (
          /* 单行紧凑模式条（合并插件头 + 模拟测试大框，释放 ≥160px 首屏空间） */
          <div
            className={`mode-switch-hero ${heroToneClass}`}
            role="region"
            aria-label={t('outb.c.222')}
            style={{
              padding: '7px 12px',
              minHeight: 44,
              display: 'flex',
              flexDirection: 'row',
              alignItems: 'center',
              justifyContent: 'space-between',
              flexWrap: 'wrap',
              gap: '6px 10px',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', minWidth: 0 }}>
              <div className="mode-pill-switch" role="group" aria-label={t('outb.c.223')}>
                <button
                  type="button"
                  className={'mode-pill-btn' + (campMode === 'simulator' ? ' active-test' : '')}
                  disabled={switchOutboundMode.busy}
                  onClick={() => void switchOutboundMode.run('simulator')}
                >
                  {t('outb.c.224')}
                </button>
                <button
                  type="button"
                  className={'mode-pill-btn' + (campMode === 'manual_assist' ? ' active-assist' : '')}
                  disabled={switchOutboundMode.busy}
                  onClick={() => void switchOutboundMode.run('manual_assist')}
                >
                  {t('outb.c.225')}
                </button>
                <button
                  type="button"
                  className={'mode-pill-btn' + (campMode === 'webhook' ? ' active-live' : '')}
                  disabled={switchOutboundMode.busy}
                  onClick={() => void switchOutboundMode.run('webhook')}
                >
                  {t('outb.c.226')}
                </button>
              </div>

              <Badge tone={isSimOrDry ? 'warn' : campMode === 'manual_assist' ? 'info' : 'bad'}>
                {campMode === 'simulator'
                  ? t('outb.c.227')
                  : dryRunDispatch
                    ? t('outb.c.228')
                    : campMode === 'manual_assist'
                      ? t('outb.c.229')
                      : gwUrl
                        ? 'WEBHOOK_LIVE'
                        : t('outb.c.230')}
              </Badge>

              <Button
                size="sm"
                kind={dryRunDispatch ? 'primary' : 'ghost'}
                onClick={() => setDryRunDispatch((v) => !v)}
              >
                {dryRunDispatch ? t('outb.c.231') : t('outb.c.232')}
              </Button>
              {campMode === 'webhook' && !gwUrl && (
                <Button size="sm" kind="ghost" onClick={handleGoGatewayConfig}>
                  {t('outb.c.233')}
                </Button>
              )}
            </div>

            {embedded && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <Button
                  size="sm"
                  kind="ghost"
                  onClick={refreshAll}
                  busy={statsQ.loading || campaignsQ.loading || driversQ.loading || callsQ.loading}
                >
                  🔄 {t('common.refresh')}
                </Button>
                <Button
                  size="sm"
                  kind="primary"
                  onClick={() => void loadPresets.run()}
                  busy={loadPresets.busy}
                >
                  {t('outb.c.221')}
                </Button>
              </div>
            )}
          </div>
        ) : (
          <div className="simple-kpi-strip">
            <div className="simple-kpi-item">
              <span>{t('outb.c.234')}</span>
              <strong>{fmtNum(statsSummary.totalDrivers)} {t('outb.c.235')}</strong>
            </div>
            <div className="simple-kpi-item">
              <span>{t('outb.c.236')}</span>
              <strong>{fmtNum(withPhoneCount)} {t('outb.c.235')}</strong>
            </div>
            <div className="simple-kpi-item">
              <span>{t('outb.c.237')}</span>
              <strong>{fmtNum(campaigns.length)} {t('outb.c.238')}</strong>
            </div>
            <div className="simple-kpi-item">
              <span>{t('outb.c.063')}</span>
              <strong>{fmtNum(statsSummary.wechatAdded)} {t('outb.c.235')}</strong>
            </div>
            <div style={{ marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <button
                type="button"
                className={'mode-pill-btn' + (campMode === 'simulator' ? ' active-test' : '')}
                disabled={switchOutboundMode.busy}
                onClick={() => void switchOutboundMode.run('simulator')}
              >
                {t('outb.c.239')}
              </button>
              <button
                type="button"
                className={'mode-pill-btn' + (campMode === 'manual_assist' ? ' active-assist' : '')}
                disabled={switchOutboundMode.busy}
                onClick={() => void switchOutboundMode.run('manual_assist')}
              >
                {t('outb.c.240')}
              </button>
              <button
                type="button"
                className={'mode-pill-btn' + (campMode === 'webhook' ? ' active-live' : '')}
                disabled={switchOutboundMode.busy}
                onClick={() => void switchOutboundMode.run('webhook')}
              >
                {t('outb.c.241')}
              </button>
            </div>
          </div>
        )}

        {switchOutboundMode.error && (
          <ErrorBox error={switchOutboundMode.error} onClose={switchOutboundMode.clear} />
        )}
        {loadPresets.error && <ErrorBox error={loadPresets.error} onClose={loadPresets.clear} />}
        {statsQ.error && <ErrorBox error={statsQ.error} onRetry={statsQ.reload} />}
        {presetNotice && (
          <div className="growth-risk-box ok">
            <div className="growth-risk-title">✅ {presetNotice}</div>
          </div>
        )}

        {/* 顶部 5 栏精简核心 KPI（紧凑 5 列行，仅管理员完整视图显示） */}
        {showDetails && (
          <div className="grid equal-5" style={{ gap: 8 }}>
            <StatTile
              label={t('outb.c.242')}
              value={fmtNum(statsSummary.totalDrivers)}
              hint={t('outb.c.243')}
            />
            <StatTile
              label={t('outb.c.244')}
              value={fmtNum(statsSummary.pendingDrivers)}
              hint={t('outb.c.245')}
            />
            <StatTile
              label={t('outb.c.246')}
              value={fmtNum(statsSummary.connectedCalls)}
              hint={t('outb.t.totalCallRecords', { n: fmtNum(statsSummary.totalCalls) })}
            />
            <StatTile
              label={t('outb.c.247')}
              value={fmtNum(statsSummary.convertedCount)}
              hint={t('outb.t.wxAndHighIntent', { wx: fmtNum(statsSummary.wechatAdded), hi: fmtNum(statsSummary.interestedDrivers) })}
            />
            <StatTile
              label={t('outb.c.248')}
              value={`${statsSummary.conversionRatePct}%`}
              hint={t('outb.c.249')}
            />
          </div>
        )}

        {/* 顺序外呼向导 */}
        <div className="wiz-shell">
          <StepWizardBar
            title={showDetails ? t('outb.c.250') : t('outb.c.251')}
            steps={wizardSteps}
            activeId={activeStep}
            onChange={setActiveStep}
            extra={
              <HelpTipPopover
                size="sm"
                title={t('outb.c.252')}
                items={[
                  t('outb.c.253'),
                  t('outb.c.254'),
                  t('outb.c.255'),
                  t('outb.c.256'),
                ]}
              />
            }
          />

          <div className="wiz-panel-stage" key={activeStep}>
            {/* ========================================================
                STEP 1: 导入司机 CRM 名单
                ======================================================== */}
            {activeStep === 'drivers' && (
              <>
                {showDetails && (
                  <StepStageBanner
                    stepNumber={1}
                    title={t('outb.c.198')}
                    subtitle={t('outb.c.257')}
                    actions={
                      <Row gap={8}>
                        <Badge tone={driversDone ? 'ok' : 'warn'}>
                          {driversDone ? t('outb.t.storedDrivers', { n: driverCount }) : t('outb.c.258')}
                        </Badge>
                        <Button size="sm" kind="ghost" onClick={driversQ.reload} busy={driversQ.loading}>
                          🔄 {t('common.refresh')}
                        </Button>
                      </Row>
                    }
                  />
                )}

                {!showDetails && (
                  <Card
                    title={t('outb.c.259')}
                    subtitle={t('outb.c.260')}
                    actions={
                      <Row gap={8}>
                        <Button
                          size="sm"
                          kind="default"
                          busy={importFromRadar.busy}
                          onClick={() => void importFromRadar.run()}
                        >
                          {t('outb.c.261')}
                        </Button>
                        <Button
                          size="sm"
                          kind="ghost"
                          busy={uploadDriverFile.busy}
                          onClick={() => fileInputRef.current?.click()}
                        >
                          {t('outb.c.262')}
                        </Button>
                      </Row>
                    }
                  >
                    <input
                      ref={fileInputRef}
                      type="file"
                      accept=".csv,.xlsx,.xls"
                      style={{ display: 'none' }}
                      onChange={handleFileChange}
                    />
                    <Stack gap={10}>
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                        <div style={{ flex: '1 1 150px' }}>
                          <Field label={t('outb.c.263')}>
                            <Input value={quickName} onChange={setQuickName} placeholder={t('outb.c.264')} />
                          </Field>
                        </div>
                        <div style={{ flex: '1 1 180px' }}>
                          <Field label={t('outb.c.265')}>
                            <Input value={quickPhone} onChange={setQuickPhone} placeholder="13800138000" />
                          </Field>
                        </div>
                        <div style={{ flex: '1 1 120px' }}>
                          <Field label={t('outb.c.266')}>
                            <Input value={quickCity} onChange={setQuickCity} placeholder={t('outb.c.082')} />
                          </Field>
                        </div>
                        <Button
                          kind="primary"
                          size="sm"
                          busy={quickAddDriver.busy}
                          disabled={!quickPhone.trim()}
                          onClick={() => void quickAddDriver.run()}
                        >
                          {t('outb.c.267')}
                        </Button>
                      </div>
                      {quickAddDriver.error && <ErrorBox error={quickAddDriver.error} onClose={quickAddDriver.clear} />}
                      {importFromRadar.error && <ErrorBox error={importFromRadar.error} onClose={importFromRadar.clear} />}
                      {importFeedback && (
                        <div className="growth-risk-box ok">
                          <div className="growth-risk-title">✅ {importFeedback}</div>
                        </div>
                      )}
                    </Stack>
                  </Card>
                )}

                <Card
                  title={showDetails ? t('outb.c.268') : t('outb.t.leadListCount', { n: drivers.length })}
                  subtitle={showDetails ? t('outb.c.269') : t('outb.c.270')}
                  actions={
                    showDetails ? (
                      <Row gap={8}>
                        <Button
                          size="sm"
                          onClick={() => void downloadTemplate.run()}
                          busy={downloadTemplate.busy}
                        >
                          {t('outb.c.271')}
                        </Button>
                        <Button
                          size="sm"
                          kind="primary"
                          onClick={() => {
                            importDriversText.clear()
                            setImportModalOpen(true)
                          }}
                        >
                          {t('outb.c.272')}
                        </Button>
                      </Row>
                    ) : (
                      <Button size="sm" kind="ghost" onClick={driversQ.reload} busy={driversQ.loading}>
                        {t('outb.c.273')}
                      </Button>
                    )
                  }
                >
                  <Stack gap={12}>
                    {showDetails && (
                      <div
                        className={'outbound-dropzone' + (isDraggingFile ? ' dragging' : '')}
                        onDragOver={(e) => {
                          e.preventDefault()
                          setIsDraggingFile(true)
                        }}
                        onDragLeave={() => setIsDraggingFile(false)}
                        onDrop={handleFileDrop}
                        onClick={() => fileInputRef.current?.click()}
                        role="button"
                        tabIndex={0}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' || e.key === ' ') fileInputRef.current?.click()
                        }}
                      >
                        <input
                          ref={fileInputRef}
                          type="file"
                          accept=".csv,.xlsx,.xls"
                          style={{ display: 'none' }}
                          onChange={handleFileChange}
                        />
                        <div className="stack-sm" style={{ gap: 2 }}>
                          <strong>{t('outb.c.274')}</strong>
                          <span className="hint">
                            {t('outb.c.275')}
                          </span>
                        </div>
                        <Button
                          size="sm"
                          busy={uploadDriverFile.busy}
                          onClick={() => fileInputRef.current?.click()}
                        >
                          {t('outb.c.276')}
                        </Button>
                      </div>
                    )}

                    {showDetails && importFeedback && (
                      <div className="growth-risk-box ok">
                        <div className="growth-risk-title">✅ {importFeedback}</div>
                      </div>
                    )}

                    {(uploadDriverFile.error ||
                      downloadTemplate.error ||
                      updateDriverStatus.error ||
                      deleteDriver.error ||
                      driversQ.error) && (
                      <ErrorBox
                        error={
                          uploadDriverFile.error ||
                          downloadTemplate.error ||
                          updateDriverStatus.error ||
                          deleteDriver.error ||
                          driversQ.error
                        }
                        onRetry={() => {
                          uploadDriverFile.clear()
                          downloadTemplate.clear()
                          updateDriverStatus.clear()
                          deleteDriver.clear()
                          driversQ.reload()
                        }}
                        onClose={() => {
                          uploadDriverFile.clear()
                          downloadTemplate.clear()
                          updateDriverStatus.clear()
                          deleteDriver.clear()
                        }}
                      />
                    )}

                    {showDetails && (
                      <form
                        className="growth-filter-bar"
                        onSubmit={(e) => {
                          e.preventDefault()
                          setDriverSearchQuery(driverSearchInput.trim())
                        }}
                      >
                        <Select
                          value={driverStatusFilter}
                          onChange={setDriverStatusFilter}
                          options={[
                            { value: '', label: t('outb.c.277') },
                            { value: 'pending', label: t('outb.c.045') },
                            { value: 'interested', label: t('outb.c.040') },
                            { value: 'wechat_intent', label: t('outb.c.039') },
                            { value: 'wechat_added', label: t('outb.c.038') },
                            { value: 'callback', label: t('outb.c.041') },
                            { value: 'contacted', label: t('outb.c.042') },
                            { value: 'dnc', label: t('outb.c.043') },
                            { value: 'no_answer', label: t('outb.c.044') },
                          ]}
                        />
                        <Input
                          value={driverSearchInput}
                          onChange={setDriverSearchInput}
                          placeholder={t('outb.c.278')}
                        />
                        <Button type="submit" size="sm" kind="primary">
                          {t('common.search')}
                        </Button>
                        {(driverStatusFilter || driverSearchQuery) && (
                          <Button
                            size="sm"
                            kind="ghost"
                            onClick={() => {
                              setDriverStatusFilter('')
                              setDriverSearchInput('')
                              setDriverSearchQuery('')
                            }}
                          >
                            {t('common.reset')}
                          </Button>
                        )}
                      </form>
                    )}

                    <Table
                      columns={showDetails ? driverColumns : simpleDriverColumns}
                      rows={drivers}
                      rowKey={(r) => String(r.id)}
                      empty={
                        <Empty
                          label={t('outb.c.279')}
                          hint={t('outb.c.280')}
                        />
                      }
                    />
                  </Stack>
                </Card>

                <StepWizardFooter
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={setActiveStep}
                  pendingHint={t('outb.c.281')}
                  readyHint={t('outb.t.step1DoneSimple', { n: driverCount })}
                />
              </>
            )}

            {/* ========================================================
                STEP 2: 创建外呼活动与 AI 话术
                ======================================================== */}
            {activeStep === 'script' && (
              <>
                {showDetails ? (
                  <>
                    <StepStageBanner
                      stepNumber={2}
                      title={t('outb.c.282')}
                      subtitle={t('outb.c.283')}
                      actions={
                        <Row gap={8}>
                          <Button size="sm" onClick={resetCampaignForm}>
                            {t('outb.c.284')}
                          </Button>
                          <Button
                            size="sm"
                            kind="primary"
                            onClick={() => void loadPresets.run()}
                            busy={loadPresets.busy}
                          >
                            {t('outb.c.285')}
                          </Button>
                        </Row>
                      }
                    />

                    <div className="growth-split">
                      {/* 左侧栏：实时开场白渲染预览与 5 阶段话术结构 */}
                      <div className="growth-rail">
                        <Card
                          title={t('outb.c.286')}
                          subtitle={t('outb.t.liveRenderFor', { name: previewDriverForScript.name, city: previewDriverForScript.city, platform: previewDriverForScript.platform })}
                        >
                          <Stack gap={12}>
                            <blockquote className="growth-lead-quote">
                              {liveOpeningPreview || t('outb.c.287')}
                            </blockquote>

                            <div className="growth-risk-box">
                              <div className="growth-risk-title">{t('outb.c.288')}</div>
                              <div className="growth-risk-body">
                                {getCallStages().map((st, idx) => (
                                  <div key={st.key} style={{ marginTop: idx === 0 ? 0 : 4 }}>
                                    <strong>
                                      {idx + 1}. {st.label}：
                                    </strong>
                                    {st.key === 'opening' && t('outb.c.289')}
                                    {st.key === 'pitch' && (campReward.trim() || t('outb.c.290'))}
                                    {st.key === 'objection' &&
                                      (campPersona.trim()
                                        ? t('outb.c.291')
                                        : t('outb.c.292'))}
                                    {st.key === 'wechat_close' &&
                                      (campWechatHook.trim() || t('outb.c.293'))}
                                    {st.key === 'farewell' && t('outb.c.294')}
                                  </div>
                                ))}
                              </div>
                            </div>

                            {campaigns.length === 0 && (
                              <div className="growth-risk-box warn">
                                <div className="growth-risk-title">{t('outb.c.295')}</div>
                                <div className="growth-risk-body">
                                  {t('outb.c.296')}
                                </div>
                              </div>
                            )}
                          </Stack>
                        </Card>
                      </div>

                      {/* 右侧主区：外呼活动与 AI 话术编辑器 */}
                      <div className="growth-main">
                        <Card
                          title={t('outb.c.297')}
                          subtitle={t('outb.c.298')}
                          actions={
                            <Badge tone={callModeMeta(campMode).tone}>
                              {t('outb.c.299')}{callModeMeta(campMode).label}
                            </Badge>
                          }
                        >
                          <Stack gap={12}>
                            {campaigns.length > 0 && (
                              <div className="growth-kw-chips">
                                <span className="hint">{t('outb.c.300')}</span>
                                {campaigns.map((c) => (
                                  <button
                                    key={c.id}
                                    type="button"
                                    className={
                                      'growth-kw-chip' + (editingCampaignId === c.id ? ' active' : '')
                                    }
                                    onClick={() => fillCampaignForm(c)}
                                  >
                                    {c.name}
                                  </button>
                                ))}
                              </div>
                            )}

                            <Field label={t('outb.c.301')}>
                              <Input
                                value={campName}
                                onChange={setCampName}
                                placeholder={t('outb.c.302')}
                              />
                            </Field>

                            <Field
                              label={t('outb.c.303')}
                              hint={t('outb.c.304')}
                            >
                              <Stack gap={6}>
                                <div className="growth-kw-chips">
                                  {TEMPLATE_VARS.map((v) => (
                                    <button
                                      key={v}
                                      type="button"
                                      className="growth-kw-chip"
                                      onClick={() => setCampOpening((prev) => prev + v)}
                                    >
                                      + {v}
                                    </button>
                                  ))}
                                </div>
                                <Textarea
                                  rows={3}
                                  value={campOpening}
                                  onChange={setCampOpening}
                                  placeholder={t('outb.c.305')}
                                />
                              </Stack>
                            </Field>

                            <Field label={t('outb.c.306')}>
                              <Input
                                value={campReward}
                                onChange={setCampReward}
                                placeholder={t('outb.c.014')}
                              />
                            </Field>

                            <Field label={t('outb.c.307')}>
                              <Textarea
                                rows={3}
                                value={campPersona}
                                onChange={setCampPersona}
                                placeholder={t('outb.c.308')}
                              />
                            </Field>

                            <Field label={t('outb.c.309')}>
                              <Textarea
                                rows={2}
                                value={campWechatHook}
                                onChange={setCampWechatHook}
                                placeholder={t('outb.c.310')}
                              />
                            </Field>

                            <div className="form-grid">
                              <Field label={t('outb.c.311')}>
                                <Input value={campWinStart} onChange={setCampWinStart} placeholder="09:00" />
                              </Field>
                              <Field label={t('outb.c.312')}>
                                <Input value={campWinEnd} onChange={setCampWinEnd} placeholder="20:00" />
                              </Field>
                              <Field label={t('outb.c.313')} hint={t('outb.c.314')}>
                                <Input
                                  type="number"
                                  value={campCooldown}
                                  onChange={setCampCooldown}
                                  placeholder="3"
                                />
                              </Field>
                            </div>

                            <Row gap={8}>
                              <Button
                                kind="primary"
                                disabled={!campName.trim()}
                                busy={saveCampaign.busy}
                                onClick={() => void saveCampaign.run()}
                              >
                                💾 {editingCampaignId ? t('outb.c.315') : t('outb.c.316')}
                              </Button>
                              {editingCampaignId && (
                                <Button size="sm" kind="ghost" onClick={resetCampaignForm}>
                                  {t('outb.c.317')}
                                </Button>
                              )}
                            </Row>

                            {campSaveFeedback && (
                              <div className="growth-risk-box ok">
                                <div className="growth-risk-title">✅ {campSaveFeedback}</div>
                              </div>
                            )}

                            {saveCampaign.error && (
                              <ErrorBox error={saveCampaign.error} onClose={saveCampaign.clear} />
                            )}
                          </Stack>
                        </Card>
                      </div>
                    </div>
                  </>
                ) : (
                  <Card
                    title={t('outb.c.318')}
                    subtitle={t('outb.c.319')}
                    actions={
                      <Row gap={8}>
                        <Button size="sm" kind="ghost" onClick={resetCampaignForm}>
                          {t('outb.c.320')}
                        </Button>
                        <Button
                          size="sm"
                          kind="primary"
                          onClick={() => void loadPresets.run()}
                          busy={loadPresets.busy}
                        >
                          {t('outb.c.321')}
                        </Button>
                      </Row>
                    }
                  >
                    <Stack gap={12}>
                      {campaigns.length > 0 && (
                        <div className="growth-kw-chips">
                          <span className="hint">{t('outb.c.322')}</span>
                          {campaigns.map((c) => (
                            <button
                              key={c.id}
                              type="button"
                              className={'growth-kw-chip' + (editingCampaignId === c.id ? ' active' : '')}
                              onClick={() => fillCampaignForm(c)}
                            >
                              {c.name}
                            </button>
                          ))}
                        </div>
                      )}

                      <Field label={t('outb.c.323')}>
                        <Input
                          value={campName}
                          onChange={setCampName}
                          placeholder={t('outb.c.302')}
                        />
                      </Field>

                      <Field label={t('outb.c.324')}>
                        <Textarea
                          rows={3}
                          value={campOpening}
                          onChange={setCampOpening}
                          placeholder={t('outb.c.325')}
                        />
                      </Field>

                      <Field label={t('outb.c.326')}>
                        <Textarea
                          rows={2}
                          value={campWechatHook}
                          onChange={setCampWechatHook}
                          placeholder={t('outb.c.327')}
                        />
                      </Field>

                      <Row gap={8}>
                        <Button
                          kind="primary"
                          disabled={!campName.trim()}
                          busy={saveCampaign.busy}
                          onClick={() => void saveCampaign.run()}
                        >
                          💾 {editingCampaignId ? t('outb.c.328') : t('outb.c.329')}
                        </Button>
                      </Row>

                      {campSaveFeedback && (
                        <div className="growth-risk-box ok">
                          <div className="growth-risk-title">✅ {campSaveFeedback}</div>
                        </div>
                      )}
                      {saveCampaign.error && (
                        <ErrorBox error={saveCampaign.error} onClose={saveCampaign.clear} />
                      )}
                    </Stack>
                  </Card>
                )}

                <StepWizardFooter
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={setActiveStep}
                  pendingHint={t('outb.c.330')}
                  readyHint={showDetails ? t('outb.t.step2DoneAdv', { n: campaigns.length }) : t('outb.c.331')}
                />
              </>
            )}

            {/* ========================================================
                STEP 3: AI 语音试拨调教（管理员） / 筛选外呼名单（普通用户）
                ======================================================== */}
            {activeStep === 'sim' && (
              <>
                {!showDetails ? (
                  <Card
                    title={t('outb.t.step3ConfirmSimple', { total: drivers.length, valid: withPhoneCount })}
                    subtitle={t('outb.c.332')}
                    actions={
                      <Button size="sm" kind="primary" onClick={() => setActiveStep('dispatch')}>
                        {t('outb.c.333')}
                      </Button>
                    }
                  >
                    <Table
                      columns={simpleConfirmColumns}
                      rows={drivers}
                      rowKey={(r) => String(r.id)}
                      empty={
                        <Empty
                          label={t('outb.c.334')}
                          hint={t('outb.c.335')}
                        />
                      }
                    />
                  </Card>
                ) : (
                  <>
                <StepStageBanner
                  stepNumber={3}
                  title={t('outb.c.205')}
                  subtitle={t('outb.c.336')}
                  actions={
                    <Row gap={8}>
                      <Badge tone={simDone ? 'ok' : 'info'}>
                        {simDone ? t('outb.c.337') : t('outb.c.338')}
                      </Badge>
                      <Button size="sm" kind="ghost" onClick={() => setActiveStep('dispatch')}>
                        {t('outb.c.339')}
                      </Button>
                    </Row>
                  }
                />

                <div className="growth-split">
                  <div className="growth-rail">
                    <Card
                      title={t('outb.c.340')}
                      subtitle={t('outb.c.341')}
                    >
                      <Stack gap={12}>
                        <Field
                          label={t('outb.c.342')}
                          hint={
                            campaigns.length === 0
                              ? t('outb.c.343')
                              : selectedSimCampaign
                                ? t('outb.t.simCampSummary', { mode: callModeMeta(selectedSimCampaign.mode).label, reward: selectedSimCampaign.reward_policy || t('outb.t.defaultPolicy') })
                                : undefined
                          }
                        >
                          <Select
                            value={simCampaignId}
                            onChange={setSimCampaignId}
                            disabled={simStatus === 'live' || simStatus === 'ringing'}
                            options={
                              campaigns.length > 0
                                ? campaigns.map((c) => ({
                                    value: c.id,
                                    label: `${c.name} (${callModeMeta(c.mode).label})`,
                                  }))
                                : [{ value: '', label: t('outb.c.344') }]
                            }
                          />
                        </Field>

                        {campaigns.length === 0 && (
                          <Button
                            size="sm"
                            onClick={() => void loadPresets.run()}
                            busy={loadPresets.busy}
                          >
                            {t('outb.c.345')}
                          </Button>
                        )}

                        <Field label={t('outb.c.346')}>
                          <Select
                            value={simDriverId}
                            onChange={setSimDriverId}
                            disabled={simStatus === 'live' || simStatus === 'ringing'}
                            options={[
                              { value: '__custom__', label: t('outb.c.347') },
                              ...drivers.map((d) => ({
                                value: String(d.id),
                                label: t('outb.t.driverOption', { name: d.name || t('outb.t.driverShort'), city: d.city || t('outb.t.unknownCity'), phone: d.phone_masked || '' }),
                              })),
                            ]}
                          />
                        </Field>

                        {simDriverId === '__custom__' ? (
                          <div className="form-grid">
                            <Field label={t('outb.c.348')}>
                              <Input
                                value={tempName}
                                onChange={setTempName}
                                placeholder={t('outb.c.349')}
                                disabled={simStatus === 'live' || simStatus === 'ringing'}
                              />
                            </Field>
                            <Field label={t('outb.c.350')}>
                              <Input
                                value={tempCity}
                                onChange={setTempCity}
                                placeholder={t('outb.c.082')}
                                disabled={simStatus === 'live' || simStatus === 'ringing'}
                              />
                            </Field>
                            <Field label={t('outb.c.351')}>
                              <Input
                                value={tempPlatform}
                                onChange={setTempPlatform}
                                placeholder={t('outb.c.352')}
                                disabled={simStatus === 'live' || simStatus === 'ringing'}
                              />
                            </Field>
                            <Field label={t('outb.c.353')}>
                              <Input
                                value={tempPhone}
                                onChange={setTempPhone}
                                placeholder="13800135678"
                                disabled={simStatus === 'live' || simStatus === 'ringing'}
                              />
                            </Field>
                            <div className="full">
                              <Field label={t('outb.c.354')}>
                                <Input
                                  value={tempVehicle}
                                  onChange={setTempVehicle}
                                  placeholder={t('outb.c.355')}
                                  disabled={simStatus === 'live' || simStatus === 'ringing'}
                                />
                              </Field>
                            </div>
                          </div>
                        ) : (
                          selectedSimDriver && (
                            <div className="growth-risk-box">
                              <div className="growth-risk-title">
                                {t('growthUi.outbound.selectedDriver', { name: selectedSimDriver.name, city: selectedSimDriver.city || t('outb.c.076') })}
                              </div>
                              <div className="growth-risk-body">
                                {t('growthUi.outbound.driverDetails', {
                                  platform: selectedSimDriver.platform || t('outb.c.085'),
                                  vehicle: selectedSimDriver.vehicle_status || t('outb.c.144'),
                                  phone: selectedSimDriver.phone_masked || '—',
                                })}
                              </div>
                            </div>
                          )
                        )}

                        <div className="growth-risk-box warn">
                          <div className="growth-risk-title">{t('outb.c.360')}</div>
                          <div className="growth-risk-body">
                            {t('outb.c.361')}
                          </div>
                        </div>

                        <Stack gap={8}>
                          <Toggle
                            checked={ttsEnabled}
                            onChange={setTtsEnabled}
                            disabled={!ttsSupported}
                            label={t('outb.c.362')}
                            hint={
                              ttsSupported
                                ? isSpeaking
                                  ? t('outb.c.363')
                                  : t('outb.c.364')
                                : t('outb.c.365')
                            }
                          />
                          {ttsSupported && (
                            <div className="outbound-range-row">
                              <span>{t('outb.c.366')}</span>
                              <input
                                type="range"
                                min={0.8}
                                max={1.5}
                                step={0.05}
                                value={ttsRate}
                                onChange={(e) => setTtsRate(Number(e.target.value))}
                                aria-label={t('outb.c.366')}
                              />
                              <Mono>{ttsRate.toFixed(2)}x</Mono>
                            </div>
                          )}
                          <div className="hint">
                            {sttSupported
                              ? t('outb.c.367')
                              : t('outb.c.368')}
                          </div>
                        </Stack>

                        <Row gap={8}>
                          <Button
                            kind="primary"
                            disabled={simStatus === 'live' || simStatus === 'ringing'}
                            busy={startSim.busy}
                            onClick={() => void startSim.run()}
                          >
                            {t('outb.c.369')}
                          </Button>
                          <Button
                            kind="danger"
                            disabled={simStatus !== 'live'}
                            busy={endSim.busy}
                            onClick={() => void endSim.run()}
                          >
                            {t('outb.c.370')}
                          </Button>
                        </Row>

                        {(startSim.error || sendSimTurn.error || endSim.error) && (
                          <ErrorBox
                            error={startSim.error || sendSimTurn.error || endSim.error}
                            onClose={() => {
                              startSim.clear()
                              sendSimTurn.clear()
                              endSim.clear()
                            }}
                          />
                        )}
                      </Stack>
                    </Card>
                  </div>

                  {/* 右侧电话驾驶舱 */}
                  <div className="growth-main">
                    <div className="outbound-phone-card">
                      <div className="outbound-call-hd">
                        <div className="outbound-call-peer">
                          <span
                            className={
                              'outbound-call-status ' +
                              (simStatus === 'ringing'
                                ? 'ringing'
                                : simStatus === 'live'
                                  ? 'live'
                                  : 'ended')
                            }
                          >
                            <span className="outbound-status-dot" aria-hidden />
                            {simStatus === 'idle' && t('outb.c.371')}
                            {simStatus === 'ringing' && t('outb.c.372')}
                            {simStatus === 'live' && t('outb.c.373')}
                            {simStatus === 'ended' && t('outb.c.374')}
                          </span>
                          <strong>{activeSimDriverInfo.name}</strong>
                          <Mono>{simPhoneMasked}</Mono>
                          <Badge tone="neutral">{activeSimDriverInfo.city}</Badge>
                          <Badge tone="info">{activeSimDriverInfo.platform}</Badge>
                        </div>
                        <Row gap={8}>
                          {isSpeaking && <Badge tone="ok">{t('outb.c.375')}</Badge>}
                          <span className="outbound-call-timer" title={t('outb.c.376')}>
                            ⏱ {formatTimer(simElapsed)}
                          </span>
                        </Row>
                      </div>

                      {/* 5 阶段流转条 */}
                      <div className="outbound-stage-bar" aria-label={t('outb.c.377')}>
                        {getCallStages().map((st, idx) => {
                          const isDone =
                            simStatus === 'ended'
                              ? idx <= currentStageIdx
                              : idx < currentStageIdx
                          const isActive =
                            simStatus !== 'idle' && simStatus !== 'ended' && idx === currentStageIdx
                          return (
                            <div
                              key={st.key}
                              className={
                                'outbound-stage-step' +
                                (isDone ? ' done' : '') +
                                (isActive ? ' active' : '')
                              }
                            >
                              <span>{idx + 1}.</span>
                              <span>{st.label}</span>
                            </div>
                          )
                        })}
                      </div>

                      {/* 实时对话记录区 */}
                      <div className="outbound-chat-log" ref={chatLogRef}>
                        {simMessages.length === 0 ? (
                          <Empty
                            label={
                              simStatus === 'ringing'
                                ? t('outb.c.378')
                                : t('outb.c.379')
                            }
                            hint={t('outb.t.openingPreviewQuote', { text: renderOpeningScript(
                              selectedSimCampaign?.opening_template,
                              activeSimDriverInfo,
                              selectedSimCampaign,
                            ) })}
                          />
                        ) : (
                          simMessages.map((msg, i) => {
                            const isAi = msg.role === 'assistant' || msg.role === 'ai'
                            return (
                              <div
                                key={`${i}-${msg.role}`}
                                className={'outbound-bubble ' + (isAi ? 'ai' : 'driver')}
                              >
                                <div className="outbound-bubble-meta">
                                  <span className="outbound-avatar">{isAi ? 'AI' : t('outb.c.380')}</span>
                                  <strong>{isAi ? t('outb.c.381') : activeSimDriverInfo.name}</strong>
                                  {msg.stage && isAi && <Badge tone="info">{stageLabel(msg.stage)}</Badge>}
                                  {msg.intent && (
                                    <Badge tone="warn">{t('outb.c.382')}{intentLabel(msg.intent)}</Badge>
                                  )}
                                  {msg.engine && <Badge tone="neutral">{msg.engine}</Badge>}
                                  {msg.latency_ms !== undefined && (
                                    <span className="outbound-latency-tag">
                                      {Math.round(msg.latency_ms)} ms
                                    </span>
                                  )}
                                </div>
                                <div>{msg.text}</div>
                              </div>
                            )
                          })
                        )}
                      </div>

                      {simStatus === 'ended' && (simSummary || simOutcome) && (
                        <div style={{ padding: '0 16px 12px' }}>
                          <div className="growth-risk-box ok">
                            <div className="growth-risk-title">
                              {t('outb.c.383')}
                              {simOutcome && (
                                <Badge tone={outcomeTone(simOutcome)}>{outcomeLabel(simOutcome)}</Badge>
                              )}
                            </div>
                            {simSummary && <div className="growth-risk-body">{simSummary}</div>}
                          </div>
                        </div>
                      )}

                      {/* 快捷反应按钮 */}
                      <div className="outbound-quick-chips">
                        <span className="hint" style={{ fontWeight: 600 }}>
                          {t('outb.c.384')}
                        </span>
                        {getQuickDriverReactions().map((phrase) => (
                          <button
                            key={phrase}
                            type="button"
                            className="outbound-quick-chip"
                            disabled={simStatus !== 'live' || sendSimTurn.busy}
                            title={simStatus !== 'live' ? t('outb.c.385') : t('outb.t.sendPhrase', { phrase })}
                            onClick={() => void sendSimTurn.run(phrase)}
                          >
                            {phrase}
                          </button>
                        ))}
                      </div>

                      {/* 底部输入框 */}
                      <form className="outbound-composer" onSubmit={handleComposerSubmit}>
                        <Button
                          size="sm"
                          kind={isListening ? 'danger' : 'default'}
                          disabled={!sttSupported || simStatus !== 'live' || sendSimTurn.busy}
                          title={
                            sttSupported
                              ? isListening
                                ? t('outb.c.386')
                                : t('outb.c.387')
                              : t('outb.c.388')
                          }
                          onClick={toggleListening}
                        >
                          {isListening ? t('outb.c.389') : t('outb.c.390')}
                        </Button>
                        <Input
                          value={driverInput}
                          onChange={setDriverInput}
                          disabled={simStatus !== 'live' || sendSimTurn.busy}
                          placeholder={
                            simStatus === 'live'
                              ? t('outb.c.391')
                              : t('outb.c.392')
                          }
                        />
                        <Button
                          type="submit"
                          kind="primary"
                          disabled={simStatus !== 'live' || !driverInput.trim()}
                          busy={sendSimTurn.busy}
                        >
                          {t('outb.c.393')}
                        </Button>
                        {simStatus === 'live' && (
                          <Button
                            kind="ghost"
                            size="sm"
                            busy={endSim.busy}
                            onClick={() => void endSim.run()}
                          >
                            {t('outb.c.394')}
                          </Button>
                        )}
                      </form>
                      {speechNotice && (
                        <div className="hint" style={{ padding: '0 16px 10px' }}>
                          {speechNotice}
                        </div>
                      )}
                    </div>
                  </div>
                </div>
                </>
                )}

                <StepWizardFooter
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={setActiveStep}
                  pendingHint={showDetails ? t('outb.c.395') : t('outb.c.396')}
                  readyHint={showDetails ? t('outb.c.397') : t('outb.c.398')}
                />
              </>
            )}

            {/* ========================================================
                STEP 4: 通道预检与批量下发队列（管理员） / 开始外呼与跟进（普通用户）
                ======================================================== */}
            {activeStep === 'dispatch' && (
              <>
                {!showDetails ? (
                  <>
                    <Card
                      title={t('outb.c.399')}
                      subtitle={t('outb.c.400')}
                    >
                      <Stack gap={12}>
                        {campaigns.length > 0 && (
                          <div className="growth-kw-chips">
                            <span className="hint">{t('outb.c.401')}</span>
                            {campaigns.map((c) => (
                              <button
                                key={c.id}
                                type="button"
                                className={'growth-kw-chip' + (editingCampaignId === c.id ? ' active' : '')}
                                onClick={() => fillCampaignForm(c)}
                              >
                                {c.name}
                              </button>
                            ))}
                          </div>
                        )}
                        <Row gap={10}>
                          <Button
                            disabled={!editingCampaignId && campaigns.length === 0}
                            busy={launchCampaign.busy}
                            onClick={() => void launchCampaign.run(true)}
                          >
                            {t('outb.c.402')}
                          </Button>
                          <Button
                            kind="primary"
                            disabled={!editingCampaignId && campaigns.length === 0}
                            busy={launchCampaign.busy}
                            onClick={() => void launchCampaign.run(false)}
                          >
                            {t('outb.c.403')}
                          </Button>
                        </Row>
                        {launchFeedback && (
                          <div className="growth-risk-box ok">
                            <div className="growth-risk-title">✅ {launchFeedback}</div>
                          </div>
                        )}
                        {launchCampaign.error && (
                          <ErrorBox error={launchCampaign.error} onClose={launchCampaign.clear} />
                        )}
                      </Stack>
                    </Card>

                    <Card
                      title={t('outb.t.recentCallsSimple', { n: filteredCalls.length })}
                      actions={
                        <Button size="sm" kind="ghost" onClick={callsQ.reload} busy={callsQ.loading}>
                          {t('outb.c.273')}
                        </Button>
                      }
                    >
                      {callsQ.error && <ErrorBox error={callsQ.error} onRetry={callsQ.reload} />}
                      <Table
                        columns={simpleCallColumns}
                        rows={filteredCalls}
                        rowKey={(r, i) => r.id || `call-${i}`}
                        onRowClick={(r) => setDetailCall(r)}
                        empty={
                          <Empty
                            label={t('outb.c.404')}
                            hint={t('outb.c.405')}
                          />
                        }
                      />
                    </Card>
                  </>
                ) : (
                  <>
                <StepStageBanner
                  stepNumber={4}
                  title={t('outb.c.210')}
                  subtitle={t('outb.c.406')}
                  actions={
                    <Badge tone={campMode === 'webhook' ? (gwUrl.trim() ? 'ok' : 'warn') : 'info'}>
                      {activeDispatchCampaign
                        ? t('outb.t.activeCamp', { name: activeDispatchCampaign.name })
                        : t('outb.c.407')}
                    </Badge>
                  }
                />

                <div className="grid equal-2">
                  {/* 左侧：通道模式选择、演练预检与真实队列下发 */}
                  <Card
                    title={t('outb.c.408')}
                    subtitle={t('outb.c.409')}
                    actions={
                      <Button size="sm" kind="ghost" onClick={() => setActiveStep('script')}>
                        {t('outb.c.410')}
                      </Button>
                    }
                  >
                    <Stack gap={12}>
                      {campaigns.length > 0 && (
                        <div className="growth-kw-chips">
                          <span className="hint">{t('outb.c.411')}</span>
                          {campaigns.map((c) => (
                            <button
                              key={c.id}
                              type="button"
                              className={
                                'growth-kw-chip' + (editingCampaignId === c.id ? ' active' : '')
                              }
                              onClick={() => fillCampaignForm(c)}
                            >
                              {c.name}
                            </button>
                          ))}
                        </div>
                      )}

                      <Field
                        label={t('outb.c.412')}
                        hint={t('outb.c.413')}
                      >
                        <Select
                          value={campMode}
                          disabled={switchOutboundMode.busy}
                          onChange={(v) => void switchOutboundMode.run(v)}
                          options={[
                            { value: 'simulator', label: t('outb.c.414') },
                            { value: 'manual_assist', label: t('outb.c.415') },
                            { value: 'webhook', label: t('outb.c.416') },
                          ]}
                        />
                      </Field>

                      <div className="growth-risk-box">
                        <div className="growth-risk-title">
                          {t('outb.c.417')}
                          <Badge tone={callModeMeta(campMode).tone}>
                            {callModeMeta(campMode).label}
                          </Badge>
                        </div>
                        <div className="growth-risk-body">
                          {t('growthUi.outbound.dispatchOverview', {
                            total: fmtNum(statsSummary.totalDrivers),
                            pending: fmtNum(statsSummary.pendingDrivers),
                            start: campWinStart || '09:00',
                            end: campWinEnd || '20:00',
                            days: campCooldown || '3',
                          })}
                        </div>
                      </div>

                      {campMode === 'webhook' && !gwUrl.trim() && (
                        <div className="growth-risk-box warn">
                          <div className="growth-risk-title">{t('outb.c.423')}</div>
                          <div className="growth-risk-body">
                            {t('outb.c.424')}
                          </div>
                        </div>
                      )}

                      <Toggle
                        checked={dryRunDispatch}
                        onChange={setDryRunDispatch}
                        label={t('outb.c.425')}
                        hint={t('outb.c.426')}
                      />
                      <Toggle
                        checked={ignoreWindow}
                        onChange={setIgnoreWindow}
                        label={t('outb.c.427')}
                        hint={t('outb.c.428')}
                      />

                      <Row gap={8}>
                        <Button
                          disabled={!editingCampaignId && campaigns.length === 0}
                          busy={launchCampaign.busy}
                          onClick={() => void launchCampaign.run(true)}
                        >
                          {t('outb.c.429')}
                        </Button>
                        <Button
                          kind="primary"
                          disabled={!editingCampaignId && campaigns.length === 0}
                          busy={launchCampaign.busy}
                          onClick={() => void launchCampaign.run(false)}
                        >
                          {campMode === 'webhook'
                            ? t('outb.c.430')
                            : campMode === 'manual_assist'
                              ? t('outb.c.431')
                              : t('outb.c.432')}
                        </Button>
                      </Row>

                      {launchFeedback && (
                        <div className="growth-risk-box ok">
                          <div className="growth-risk-title">✅ {launchFeedback}</div>
                          <div className="growth-risk-body" style={{ marginTop: 4 }}>
                            <Button
                              size="sm"
                              kind="ghost"
                              onClick={() => setActiveStep('calls')}
                            >
                              {t('outb.c.433')}
                            </Button>
                          </div>
                        </div>
                      )}

                      {launchCampaign.error && (
                        <ErrorBox error={launchCampaign.error} onClose={launchCampaign.clear} />
                      )}
                    </Stack>
                  </Card>

                  {/* 右侧：SIP / Webhook 网关配置 + 在线联调 + 可折叠协议文档 */}
                  <Card
                    title={t('outb.c.434')}
                    subtitle={t('outb.c.435')}
                    actions={
                      <Badge tone={gwUrl || gwHasToken ? 'ok' : 'neutral'}>
                        {gwUrl || gwHasToken ? t('outb.c.436') : t('outb.c.437')}
                      </Badge>
                    }
                  >
                    <Stack gap={12}>
                      <Field
                        label={t('outb.c.438')}
                        hint={t('outb.c.439')}
                      >
                        <Input
                          value={gwUrl}
                          onChange={setGwUrl}
                          placeholder="https://sip-gateway.example.com/v1/outbound/dial"
                        />
                      </Field>

                      <Field
                        label={t('outb.c.440')}
                        hint={
                          gwHasToken
                            ? t('outb.c.441')
                            : t('outb.c.442')
                        }
                      >
                        <Input
                          type="password"
                          value={gwToken}
                          onChange={setGwToken}
                          placeholder={
                            gwHasToken
                              ? t('outb.c.443')
                              : t('outb.c.444')
                          }
                        />
                      </Field>

                      <div className="growth-risk-box">
                        <div className="growth-risk-title">{t('outb.c.445')}</div>
                        <div className="growth-risk-body">
                          {t('outb.c.446')}
                        </div>
                      </div>

                      <Row gap={8}>
                        <Button
                          kind="primary"
                          busy={saveGateway.busy}
                          onClick={() => void saveGateway.run()}
                        >
                          {t('outb.c.447')}
                        </Button>
                        {gwHasToken && (
                          <Button
                            size="sm"
                            kind="ghost"
                            busy={clearGatewayToken.busy}
                            onClick={() => void clearGatewayToken.run()}
                          >
                            {t('outb.c.448')}
                          </Button>
                        )}
                      </Row>

                      {gwSaveFeedback && (
                        <div className="growth-risk-box ok">
                          <div className="growth-risk-title">✅ {gwSaveFeedback}</div>
                        </div>
                      )}

                      {(saveGateway.error || clearGatewayToken.error) && (
                        <ErrorBox
                          error={saveGateway.error || clearGatewayToken.error}
                          onClose={() => {
                            saveGateway.clear()
                            clearGatewayToken.clear()
                          }}
                        />
                      )}

                      {/* 在线 Webhook 联调测试 */}
                      <div
                        style={{
                          borderTop: '1px solid var(--line)',
                          paddingTop: 12,
                          display: 'flex',
                          flexDirection: 'column',
                          gap: 10,
                        }}
                      >
                        <Field label={t('outb.c.449')}>
                          <Row gap={8}>
                            <div style={{ flex: '1 1 200px', minWidth: 0 }}>
                              <Input
                                value={webhookTestAsr}
                                onChange={setWebhookTestAsr}
                                placeholder={t('outb.c.450')}
                              />
                            </div>
                            <Button
                              size="sm"
                              kind="primary"
                              busy={testWebhookTurn.busy}
                              onClick={() => void testWebhookTurn.run()}
                            >
                              {t('outb.c.451')}
                            </Button>
                          </Row>
                        </Field>

                        {testWebhookTurn.error && (
                          <ErrorBox error={testWebhookTurn.error} onClose={testWebhookTurn.clear} />
                        )}
                        {webhookTestResp && (
                          <details
                            style={{
                              border: '1px solid var(--line)',
                              borderRadius: 8,
                              padding: '6px 10px',
                              background: 'var(--bg3)',
                            }}
                          >
                            <summary style={{ cursor: 'pointer', fontSize: 12.5, fontWeight: 600 }}>
                              {t('outb.c.452')}
                            </summary>
                            <pre
                              className="plain"
                              style={{
                                marginTop: 8,
                                maxHeight: 240,
                                overflow: 'auto',
                              }}
                            >
                              {webhookTestResp}
                            </pre>
                          </details>
                        )}

                        {/* 可折叠 JSON 回调协议参考 */}
                        <div
                          style={{
                            border: '1px solid var(--line)',
                            borderRadius: 10,
                            padding: '8px 12px',
                            background: 'var(--bg3)',
                          }}
                        >
                          <div className="growth-lead-hd">
                            <span style={{ fontSize: 12.5, fontWeight: 600 }}>
                              {t('outb.c.453')}{' '}
                              <Mono>POST /api/outbound/webhook/turn</Mono>
                            </span>
                            <Button
                              size="sm"
                              kind="ghost"
                              onClick={() => setProtocolOpen((v) => !v)}
                            >
                              {protocolOpen ? t('outb.c.454') : t('outb.c.455')}
                            </Button>
                          </div>

                          {protocolOpen && (
                            <div style={{ marginTop: 10 }}>
                              <Stack gap={10}>
                                <Stack gap={6}>
                                  <div className="growth-lead-hd">
                                    <span className="hint">{t('outb.c.456')}</span>
                                    <CopyButton text={getSampleWebhookReq()} label={t('common.copy')} />
                                  </div>
                                  <pre className="plain">{getSampleWebhookReq()}</pre>
                                </Stack>

                                <Stack gap={6}>
                                  <div className="growth-lead-hd">
                                    <span className="hint">{t('outb.c.457')}</span>
                                    <CopyButton text={getSampleWebhookResp()} label={t('common.copy')} />
                                  </div>
                                  <pre className="plain">{getSampleWebhookResp()}</pre>
                                </Stack>
                              </Stack>
                            </div>
                          )}
                        </div>
                      </div>
                    </Stack>
                  </Card>
                </div>
                </>
                )}

                <StepWizardFooter
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={setActiveStep}
                  pendingHint={showDetails ? t('outb.c.458') : t('outb.c.459')}
                  readyHint={
                    showDetails
                      ? (launchFeedback
                          ? t('outb.c.460')
                          : t('outb.t.step4DoneAdv', { n: totalCallCount }))
                      : t('outb.t.step4DoneSimple', { n: totalCallCount })
                  }
                />
              </>
            )}

            {/* ========================================================
                STEP 5: 通话记录与加微复盘
                ======================================================== */}
            {activeStep === 'calls' && (
              <>
                <StepStageBanner
                  stepNumber={5}
                  title={t('outb.c.216')}
                  subtitle={t('outb.c.461')}
                  actions={
                    <Row gap={8}>
                      <Badge tone={totalCallCount > 0 ? 'ok' : 'neutral'}>
                        {totalCallCount > 0
                          ? t('outb.t.step5Summary', { total: totalCallCount, wx: statsSummary.wechatAdded })
                          : t('outb.c.462')}
                      </Badge>
                      <Button size="sm" onClick={callsQ.reload} busy={callsQ.loading}>
                        🔄 {t('common.refresh')}
                      </Button>
                    </Row>
                  }
                />

                <Card
                  title={t('outb.c.463')}
                  subtitle={t('outb.c.464')}
                >
                  <Stack gap={12}>
                    <div className="growth-filter-bar">
                      <Select
                        value={callModeFilter}
                        onChange={setCallModeFilter}
                        options={[
                          { value: '', label: t('outb.c.465') },
                          { value: 'simulator', label: t('outb.c.466') },
                          { value: 'manual_assist', label: t('outb.c.467') },
                          { value: 'webhook', label: t('outb.c.468') },
                        ]}
                      />
                      <Select
                        value={callStatusFilter}
                        onChange={setCallStatusFilter}
                        options={[
                          { value: '', label: t('outb.c.277') },
                          { value: 'queued', label: t('outb.c.469') },
                          { value: 'in_progress', label: t('outb.c.470') },
                          { value: 'completed', label: t('outb.c.471') },
                          { value: 'failed', label: t('outb.c.472') },
                        ]}
                      />
                      {(callModeFilter || callStatusFilter) && (
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => {
                            setCallModeFilter('')
                            setCallStatusFilter('')
                          }}
                        >
                          {t('common.reset')}
                        </Button>
                      )}
                    </div>

                    {callsQ.error && <ErrorBox error={callsQ.error} onRetry={callsQ.reload} />}

                    <Table
                      columns={callColumns}
                      rows={filteredCalls}
                      rowKey={(r, i) => r.id || `call-${i}`}
                      onRowClick={(r) => setDetailCall(r)}
                      empty={
                        <Empty
                          label={t('outb.c.473')}
                          hint={t('outb.c.474')}
                        />
                      }
                    />
                  </Stack>
                </Card>

                <StepWizardFooter
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={setActiveStep}
                  pendingHint={t('outb.c.475')}
                  readyHint={t('outb.t.step5Footer', { total: totalCallCount, wx: statsSummary.wechatAdded, rate: statsSummary.conversionRatePct })}
                  finishAction={
                    <Row gap={8}>
                      <Button size="sm" kind="ghost" onClick={() => setActiveStep('drivers')}>
                        {t('outb.c.476')}
                      </Button>
                      <Button size="sm" kind="primary" onClick={() => setActiveStep('dispatch')}>
                        {t('outb.c.477')}
                      </Button>
                    </Row>
                  }
                />
              </>
            )}
          </div>
        </div>

      {/* ========================================================
          MODAL 1: 粘贴文本批量导入 / 新增单个司机
          ======================================================== */}
      <Modal
        open={importModalOpen}
        title={t('outb.c.478')}
        onClose={() => setImportModalOpen(false)}
        width={600}
        footer={
          <>
            <Button onClick={() => setImportModalOpen(false)} disabled={importDriversText.busy}>
              {t('common.cancel')}
            </Button>
            <Button
              kind="primary"
              busy={importDriversText.busy}
              disabled={
                importModalMode === 'batch'
                  ? !batchText.trim()
                  : !newDriverPhone.trim()
              }
              onClick={() => void importDriversText.run()}
            >
              {importModalMode === 'batch' ? t('outb.c.479') : t('outb.c.480')}
            </Button>
          </>
        }
      >
        <Stack gap={12}>
          <div className="growth-kw-chips">
            <button
              type="button"
              className={'growth-kw-chip' + (importModalMode === 'batch' ? ' active' : '')}
              onClick={() => setImportModalMode('batch')}
            >
              {t('outb.c.481')}
            </button>
            <button
              type="button"
              className={'growth-kw-chip' + (importModalMode === 'single' ? ' active' : '')}
              onClick={() => setImportModalMode('single')}
            >
              {t('outb.c.482')}
            </button>
          </div>

          {importDriversText.error && (
            <ErrorBox error={importDriversText.error} onClose={importDriversText.clear} />
          )}

          {importModalMode === 'batch' ? (
            <Stack gap={10}>
              <div className="form-grid">
                <Field label={t('outb.c.483')}>
                  <Input value={batchDefaultCity} onChange={setBatchDefaultCity} placeholder={t('outb.c.082')} />
                </Field>
                <Field label={t('outb.c.484')}>
                  <Input
                    value={batchDefaultPlatform}
                    onChange={setBatchDefaultPlatform}
                    placeholder={t('outb.c.092')}
                  />
                </Field>
              </div>
              <Field
                label={t('outb.c.485')}
                hint={t('outb.c.486')}
              >
                <Textarea
                  rows={7}
                  value={batchText}
                  onChange={setBatchText}
                  placeholder={
                    t('outb.c.487')
                  }
                />
              </Field>
            </Stack>
          ) : (
            <div className="form-grid">
              <Field label={t('outb.c.488')}>
                <Input
                  value={newDriverName}
                  onChange={setNewDriverName}
                  placeholder={t('outb.c.489')}
                  autoFocus
                />
              </Field>
              <Field label={t('outb.c.265')}>
                <Input
                  value={newDriverPhone}
                  onChange={setNewDriverPhone}
                  placeholder={t('outb.c.490')}
                />
              </Field>
              <Field label={t('outb.c.350')}>
                <Input value={newDriverCity} onChange={setNewDriverCity} placeholder={t('outb.c.082')} />
              </Field>
              <Field label={t('outb.c.491')}>
                <Input value={newDriverPlatform} onChange={setNewDriverPlatform} placeholder={t('outb.c.092')} />
              </Field>
              <Field label={t('outb.c.354')}>
                <Input
                  value={newDriverVehicle}
                  onChange={setNewDriverVehicle}
                  placeholder={t('outb.c.093')}
                />
              </Field>
              <Field label={t('outb.c.492')}>
                <Input value={newDriverTags} onChange={setNewDriverTags} placeholder={t('outb.c.493')} />
              </Field>
              <div className="full">
                <Field label={t('outb.c.494')}>
                  <Textarea
                    rows={2}
                    value={newDriverNotes}
                    onChange={setNewDriverNotes}
                    placeholder={t('outb.c.495')}
                  />
                </Field>
              </div>
            </div>
          )}
        </Stack>
      </Modal>

      {/* ========================================================
          MODAL 2: 通话记录完整对话详情
          ======================================================== */}
      <Modal
        open={detailCall !== null}
        title={
          detailCall
            ? t('outb.t.callDetailTitle', { name: detailCall.driver_name || t('outb.t.driverWord'), phone: detailCall.driver_phone_masked || '—' })
            : t('outb.c.496')
        }
        onClose={() => setDetailCall(null)}
        width={720}
        footer={
          detailCall ? (
            <>
              {detailCall.mode === 'manual_assist' && (
                <>
                  <Button onClick={() => handleCopyOpening(detailCall)}>
                    {copiedCallId === detailCall.id ? t('outb.c.160') : t('outb.c.161')}
                  </Button>
                  <Button
                    kind="primary"
                    onClick={() => {
                      const target = detailCall
                      submitResolveCall.clear()
                      setDetailCall(null)
                      setResolveCall(target)
                      setResolveOutcome(target.outcome || 'wechat_added')
                      setResolveSummary(target.summary || '')
                    }}
                  >
                    {t('outb.c.497')}
                  </Button>
                </>
              )}
              <Button onClick={() => setDetailCall(null)}>{t('common.close')}</Button>
            </>
          ) : undefined
        }
      >
        {detailCall && (
          <Stack gap={12}>
            <Row gap={8}>
              <Badge tone={callModeMeta(detailCall.mode).tone}>
                {callModeMeta(detailCall.mode).label}
              </Badge>
              <Badge tone={callStatusMeta(detailCall.call_status).tone}>
                {callStatusMeta(detailCall.call_status).label}
              </Badge>
              {detailCall.outcome && (
                <Badge tone={outcomeTone(detailCall.outcome)}>
                  {outcomeLabel(detailCall.outcome)}
                </Badge>
              )}
              {detailCall.stage && (
                <Badge tone="info">{t('outb.c.498')}{stageLabel(detailCall.stage)}</Badge>
              )}
            </Row>

            {detailCall.summary && (
              <div className="growth-risk-box ok">
                <div className="growth-risk-title">{t('outb.c.499')}</div>
                <div className="growth-risk-body">{detailCall.summary}</div>
              </div>
            )}

            {detailCall.mode === 'manual_assist' && (
              <div className="growth-lead-card">
                <div className="growth-lead-hd">
                  <strong>{t('outb.c.500')}</strong>
                  <Button size="sm" onClick={() => handleCopyOpening(detailCall)}>
                    {copiedCallId === detailCall.id ? t('outb.c.501') : t('common.copy')}
                  </Button>
                </div>
                <blockquote className="growth-lead-quote">
                  {detailCall.transcript?.[0]?.text ||
                    renderOpeningScript(
                      detailCall.campaign_id
                        ? campaignMap.get(detailCall.campaign_id)?.opening_template
                        : undefined,
                      { name: detailCall.driver_name },
                      detailCall.campaign_id ? campaignMap.get(detailCall.campaign_id) : undefined,
                    )}
                </blockquote>
              </div>
            )}

            <div className="outbound-chat-log" style={{ maxHeight: 360 }}>
              {!detailCall.transcript || detailCall.transcript.length === 0 ? (
                <Empty label={t('outb.c.502')} hint={t('outb.c.503')} />
              ) : (
                detailCall.transcript.map((turn, idx) => {
                  const isAi = turn.role === 'assistant' || turn.role === 'ai'
                  return (
                    <div
                      key={`${idx}-${turn.role}`}
                      className={'outbound-bubble ' + (isAi ? 'ai' : 'driver')}
                    >
                      <div className="outbound-bubble-meta">
                        <span className="outbound-avatar">{isAi ? 'AI' : t('outb.c.380')}</span>
                        <strong>{isAi ? t('outb.c.504') : detailCall.driver_name || t('outb.c.152')}</strong>
                        {turn.stage && <Badge tone="info">{stageLabel(turn.stage)}</Badge>}
                        {turn.intent && <Badge tone="warn">{intentLabel(turn.intent)}</Badge>}
                        {turn.engine && <Badge tone="neutral">{turn.engine}</Badge>}
                        {turn.latency_ms !== undefined && (
                          <span className="outbound-latency-tag">
                            {Math.round(turn.latency_ms)} ms
                          </span>
                        )}
                      </div>
                      <div>{turn.text}</div>
                    </div>
                  )
                })
              )}
            </div>
          </Stack>
        )}
      </Modal>

      {/* ========================================================
          MODAL 3: manual_assist 坐席一键回填通话结果
          ======================================================== */}
      <Modal
        open={resolveCall !== null}
        title={
          resolveCall
            ? t('outb.t.resolveCallTitle', { name: resolveCall.driver_name || t('outb.t.driverWord') })
            : t('outb.c.505')
        }
        onClose={() => setResolveCall(null)}
        width={480}
        footer={
          <>
            <Button onClick={() => setResolveCall(null)} disabled={submitResolveCall.busy}>
              {t('common.cancel')}
            </Button>
            <Button
              kind="primary"
              busy={submitResolveCall.busy}
              onClick={() => void submitResolveCall.run()}
            >
              {t('common.save')}
            </Button>
          </>
        }
      >
        <Stack gap={12}>
          {submitResolveCall.error && (
            <ErrorBox error={submitResolveCall.error} onClose={submitResolveCall.clear} />
          )}
          <Field label={t('outb.c.506')}>
            <Select
              value={resolveOutcome}
              onChange={setResolveOutcome}
              options={[
                { value: 'wechat_added', label: t('outb.c.507') },
                { value: 'wechat_intent', label: t('outb.c.508') },
                { value: 'interested', label: t('outb.c.509') },
                { value: 'callback', label: t('outb.c.510') },
                { value: 'no_answer', label: t('outb.c.511') },
                { value: 'no_intent', label: t('outb.c.512') },
                { value: 'dnc', label: t('outb.c.513') },
              ]}
            />
          </Field>
          <Field label={t('outb.c.514')}>
            <Textarea
              rows={3}
              value={resolveSummary}
              onChange={setResolveSummary}
              placeholder={t('outb.c.515')}
            />
          </Field>
        </Stack>
      </Modal>

      {/* ========================================================
          MODAL 4: Dry-Run 演练预检结果弹窗
          ======================================================== */}
      <Modal
        open={dispatchPreview.open}
        title={t('outb.c.516')}
        onClose={() => setDispatchPreview((prev) => ({ ...prev, open: false }))}
        width={640}
        footer={
          <Button
            kind="primary"
            onClick={() => setDispatchPreview((prev) => ({ ...prev, open: false }))}
          >
            {t('outb.c.517')}
          </Button>
        }
      >
        <Stack gap={10}>
          <div className="growth-risk-box">
            <div className="growth-risk-title">
              {t('growthUi.outbound.previewSummary', { mode: callModeMeta(dispatchPreview.mode).label, n: dispatchPreview.items.length })}
            </div>
            <div className="growth-risk-body">
              {t('growthUi.outbound.previewSkipped', {
                dnc: dispatchPreview.skipped.dnc ?? 0,
                wechat: dispatchPreview.skipped.wechat_added ?? 0,
                cooldown: dispatchPreview.skipped.cooldown ?? 0,
              })}
            </div>
          </div>
          {dispatchPreview.items.length === 0 ? (
            <Empty label={t('outb.c.524')} hint={t('outb.c.525')} />
          ) : (
            dispatchPreview.items.map((item, idx) => (
              <div
                key={`${item.driver_id ?? idx}`}
                className="card"
                style={{ padding: '10px 12px', background: 'var(--bg3)' }}
              >
                <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 4 }}>
                  <strong>
                    {item.driver_name || t('outb.c.152')} · {item.phone_masked || ''}
                  </strong>
                  <Badge tone="warn">{t('outb.c.526')}</Badge>
                </div>
                <div style={{ fontSize: 13, lineHeight: 1.5 }}>{item.opening_text}</div>
              </div>
            ))
          )}
        </Stack>
      </Modal>
    </Stack>
  )

  if (embedded) {
    return innerContent
  }

  return (
    <Page
      fullWidth
      title={t('outb.c.527')}
      actions={headerActions}
    >
      {innerContent}
    </Page>
  )
}
