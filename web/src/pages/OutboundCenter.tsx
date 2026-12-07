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
import { getDeviceFingerprint } from '../lib/fingerprint'
import { t } from '../i18n'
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
  StatRow,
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
import { useViewMode, SimpleGuideBox } from '../hooks/useViewMode'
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

const CALL_STAGES = [
  { key: 'opening', label: '破冰确认' },
  { key: 'pitch', label: '活动介绍' },
  { key: 'objection', label: '异议处理' },
  { key: 'wechat_close', label: '加微收口' },
  { key: 'farewell', label: '礼貌结束' },
] as const

const QUICK_DRIVER_REACTIONS = [
  '在跑单没空',
  '押金太高怕套路',
  '我有车了',
  '哪家公司什么奖励',
  '好，发我微信看看',
  '不需要别打了',
] as const

const TEMPLATE_VARS = [
  '{name}',
  '{city}',
  '{platform}',
  '{reward_policy}',
  '{wechat_hook}',
] as const

const FALLBACK_PRESETS: Array<Omit<OutboundCampaign, 'id'>> = [
  {
    name: '高流水冲单奖励通知',
    industry: 'ride_hailing',
    mode: 'simulator',
    voice_style: 'warm_colleague',
    opening_template:
      '喂你好，请问是{name}吗？我是{city}车队调度小陈，看您之前在{platform}跑单口碑特别好。这周刚出了个高峰冲单补贴，{reward_policy}，占用您几十秒同步下方便吗？',
    reward_policy: '早晚高峰跑满18单额外奖260元，流水直结不扣点',
    wechat_hook: '我用这号加您微信把冲单明细发您，您空了看一眼就行，不用现在决定',
    persona_prompt:
      '你是经验丰富的网约车车队运营调度，说话像熟人同事一样实在接地气，语气温和有分寸，理解司机跑单辛苦，绝不念稿子也不强行推销。',
    call_window_start: '09:00',
    call_window_end: '20:00',
    cooldown_days: 3,
    max_turns: 8,
  },
  {
    name: '纯电合规车低押金换车',
    industry: 'ride_hailing',
    mode: 'simulator',
    voice_style: 'warm_colleague',
    opening_template:
      '您好，请问是{name}吗？打扰您半分钟，这边是{city}合规运力服务中心的。看您平时跑{platform}，我们刚到一批纯电合规新车，{reward_policy}，想问下您最近有了解换车方案的打算吗？',
    reward_policy: '纯电合规车押金3000起、首月月租立减400，含全险保养不捆绑流水',
    wechat_hook: '我加您微信把实车配置和租金明细表发您对照下，合适再约看车',
    persona_prompt:
      '你是实在靠谱的车队经理助理，专注帮网约车司机算清电费、租金与押金退还账，遇到质疑押金或套路时坦诚说明写进正规合同，绝不夸大保底。',
    call_window_start: '09:00',
    call_window_end: '20:00',
    cooldown_days: 3,
    max_turns: 8,
  },
  {
    name: '老司机回归激活福利',
    industry: 'ride_hailing',
    mode: 'manual_assist',
    voice_style: 'warm_colleague',
    opening_template:
      '喂{name}您好！我是{city}运力客服小周呀，好久没看到您在{platform}接单啦。最近老司机回归有专属福利，{reward_policy}，刚好想起来给您打个招呼同步一下。',
    reward_policy: '回归首周免平台信息费，跑满30单再送388元电费补贴',
    wechat_hook: '您通过下我微信，我把回归激活券直接发您，啥时候想出车随时领',
    persona_prompt:
      '你是热心亲切的老司机专属对接专员，像老朋友关心近况一样开场，不催促不强求，如果师傅在忙就客气约定微信发资料并挂断。',
    call_window_start: '09:00',
    call_window_end: '20:00',
    cooldown_days: 5,
    max_turns: 8,
  },
]

const SAMPLE_WEBHOOK_REQ = `{
  "call_id": "call_20261205_001",
  "driver_text": "押金太高了我怕有套路，你们这到底靠谱吗？",
  "campaign_id": "obc_xxxxxxxx"
}`

const SAMPLE_WEBHOOK_RESP = `{
  "ok": true,
  "call_id": "call_20261205_001",
  "reply_text": "您放心，咱们押金退还全写进正规合同，退车按约结算绝不乱扣钱。",
  "stage": "objection",
  "intent": "objection_deposit",
  "outcome": "interested",
  "hangup": false,
  "summary": "司机对政策感兴趣；共交互2轮；末轮意图:objection_deposit",
  "engine": "llm",
  "latency_ms": 420.5
}`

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
  const byKey = CALL_STAGES.findIndex((st) => st.key === s || st.label === stage.trim())
  if (byKey >= 0) return byKey
  if (s.includes('open') || s.includes('破冰')) return 0
  if (s.includes('pitch') || s.includes('介绍')) return 1
  if (s.includes('object') || s.includes('异议')) return 2
  if (s.includes('wechat') || s.includes('close') || s.includes('加微')) return 3
  if (s.includes('farewell') || s.includes('end') || s.includes('结束')) return 4
  return 0
}

function stageLabel(stage?: string): string {
  const idx = normalizeStageIndex(stage)
  return CALL_STAGES[idx]?.label ?? stage ?? '破冰确认'
}

function intentLabel(intent?: string): string {
  const map: Record<string, string> = {
    dnc_reject: '拒绝勿扰',
    add_wechat: '同意加微',
    busy: '在跑单/忙碌',
    objection_deposit: '顾虑押金风险',
    objection_has_car: '自有车辆',
    question_policy: '询问奖励政策',
    greeting_confirm: '确认接听',
    safety_block: '安全拦截',
    other: '常规对话',
  }
  if (!intent) return ''
  return map[intent] || intent
}

function driverStatusMeta(status?: string): { label: string; tone: Tone } {
  const s = (status || 'pending').toLowerCase()
  if (s === 'wechat_added') return { label: '已加微', tone: 'ok' }
  if (s === 'wechat_intent') return { label: '意向加微', tone: 'ok' }
  if (s === 'interested') return { label: '高意向', tone: 'warn' }
  if (s === 'callback') return { label: '待回拨', tone: 'info' }
  if (s === 'contacted') return { label: '已联系', tone: 'neutral' }
  if (s === 'dnc') return { label: '勿扰 DNC', tone: 'bad' }
  if (s === 'no_answer' || s === 'failed') return { label: '未接通', tone: 'neutral' }
  return { label: '待外呼', tone: 'info' }
}

function callModeMeta(mode?: string): { label: string; tone: Tone } {
  if (mode === 'simulator') return { label: '模拟调教', tone: 'info' }
  if (mode === 'manual_assist') return { label: '人工+AI坐席', tone: 'warn' }
  if (mode === 'webhook') return { label: '外部网关', tone: 'ok' }
  return { label: mode || '未知', tone: 'neutral' }
}

function callStatusMeta(status?: string): { label: string; tone: Tone } {
  const s = (status || '').toLowerCase()
  if (s === 'completed' || s === 'ended') return { label: '已结束', tone: 'ok' }
  if (s === 'in_progress' || s === 'live') return { label: '通话中', tone: 'info' }
  if (s === 'queued') return { label: '待坐席外呼', tone: 'warn' }
  if (s === 'ringing') return { label: '振铃中', tone: 'warn' }
  if (s === 'failed') return { label: '失败', tone: 'bad' }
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
    wechat_added: '已加微',
    wechat_intent: '意向加微',
    interested: '高意向待跟进',
    callback: '在跑单改约',
    dnc: '加入勿扰 DNC',
    no_answer: '无人接听',
    no_intent: '暂无意向',
    completed: '已完成沟通',
    failed: '外呼失败',
    gateway_error: '网关异常',
  }
  if (!outcome) return '—'
  return map[outcome] || outcome
}

function simpleDriverStatusMeta(status?: string): { label: string; tone: Tone } {
  const s = (status || 'pending').toLowerCase()
  if (s === 'wechat_added') return { label: '已加微信', tone: 'ok' }
  if (s === 'wechat_intent') return { label: '愿意加微', tone: 'ok' }
  if (s === 'interested') return { label: '有意向', tone: 'warn' }
  if (s === 'callback') return { label: '待回拨', tone: 'info' }
  if (s === 'contacted') return { label: '已联系', tone: 'neutral' }
  if (s === 'dnc') return { label: '暂不拨打', tone: 'bad' }
  if (s === 'no_answer' || s === 'failed') return { label: '未接通', tone: 'neutral' }
  return { label: '待拨打', tone: 'info' }
}

function simpleOutcomeLabel(outcome?: string): string {
  const map: Record<string, string> = {
    wechat_added: '已加微信',
    wechat_intent: '愿意加微信',
    interested: '有意向跟进',
    callback: '约好稍后再打',
    dnc: '暂不需要',
    no_answer: '无人接听',
    no_intent: '暂无意向',
    completed: '已沟通完成',
    failed: '拨打未成功',
    gateway_error: '拨打未成功',
  }
  if (!outcome) return '待跟进'
  return map[outcome] || outcome
}

function renderOpeningScript(
  tpl: string | undefined,
  driver: { name?: string; city?: string; platform?: string },
  campaign?: OutboundCampaign | null,
): string {
  const name = (driver.name || '师傅').trim() || '师傅'
  const city = (driver.city || '本地').trim() || '本地'
  const platform = (driver.platform || '网约车平台').trim() || '网约车平台'
  const reward = campaign?.reward_policy || '本周高峰冲单额外现金补贴'
  const hook = campaign?.wechat_hook || '加个微信把详细规则发您看下'
  const raw =
    tpl ||
    campaign?.opening_template ||
    FALLBACK_PRESETS[0].opening_template ||
    ''
  let out = raw
    .replace(/\{name\}/g, name)
    .replace(/\{city\}/g, city)
    .replace(/\{platform\}/g, platform)
    .replace(/\{reward_policy\}/g, reward)
    .replace(/\{wechat_hook\}/g, hook)
  if (name.endsWith('师傅')) {
    out = out.replace(new RegExp(`${name}师傅`, 'g'), name)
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
    first.includes('手机') ||
    first.includes('电话')
  ) {
    return { csv_text: rawText }
  }
  const rows: Array<Record<string, string>> = lines.map((line): Record<string, string> => {
    const parts = line.split(/[,，\t]+/).map((p) => p.trim())
    if (parts.length === 1) {
      return {
        name: '师傅',
        phone: parts[0],
        city: defaultCity,
        platform: defaultPlatform,
        vehicle_status: '',
        tags: '',
      }
    }
    const firstIsPhone = /^1[3-9]\d{9}$/.test(parts[0].replace(/\D/g, ''))
    return {
      name: firstIsPhone ? parts[1] || '师傅' : parts[0] || '师傅',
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
  const embedded = Boolean(props?.embedded)
  const { showDetails } = useViewMode()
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
  const [driverSearchInput, setDriverSearchInput] = useState<string>('')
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
    const source = list && list.length > 0 ? list : FALLBACK_PRESETS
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
      assertOk(res, `加载模板「${item.name}」失败`)
      created += 1
    }
    setPresetNotice(
      created > 0
        ? `已成功加载 ${created} 套网约车行业外呼模板！`
        : '3 套网约车行业外呼模板已全部就绪。',
    )
    campaignsQ.reload()
    statsQ.reload()
    return true
  })

  // ---------------------------------------------------------------- Tab 1: AI 语音试拨舱
  const [simCampaignId, setSimCampaignId] = useState<string>('')
  const [simDriverId, setSimDriverId] = useState<string>('__custom__')
  const [tempName, setTempName] = useState<string>('李师傅')
  const [tempPhone, setTempPhone] = useState<string>('13800135678')
  const [tempCity, setTempCity] = useState<string>('成都')
  const [tempPlatform, setTempPlatform] = useState<string>('滴滴出行')
  const [tempVehicle, setTempVehicle] = useState<string>('自有油车')

  const [simCallId, setSimCallId] = useState<string>('')
  const [simStatus, setSimStatus] = useState<CallSimStatus>('idle')
  const [simStage, setSimStage] = useState<string>(CALL_STAGES[0].key)
  const [simMessages, setSimMessages] = useState<OutboundTurn[]>([])
  const [simSummary, setSimSummary] = useState<string>('')
  const [simOutcome, setSimOutcome] = useState<string>('')
  const [simPhoneMasked, setSimPhoneMasked] = useState<string>('138****5678')
  const [simElapsed, setSimElapsed] = useState<number>(0)
  const [driverInput, setDriverInput] = useState<string>('')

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
            name: selectedSimDriver.name || '师傅',
            phone: selectedSimDriver.phone_masked || '138****0000',
            city: selectedSimDriver.city || '本地',
            platform: selectedSimDriver.platform || '网约车',
            vehicle_status: selectedSimDriver.vehicle_status || '',
          }
        : {
            name: tempName || '李师傅',
            phone: tempPhone || '13800135678',
            city: tempCity || '成都',
            platform: tempPlatform || '滴滴出行',
            vehicle_status: tempVehicle || '自有油车',
          },
    [selectedSimDriver, tempName, tempPhone, tempCity, tempPlatform, tempVehicle],
  )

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
        utt.lang = 'zh-CN'
        utt.rate = ttsRate
        const voices = window.speechSynthesis.getVoices()
        const zhVoice = voices.find((v) => v.lang.toLowerCase().startsWith('zh'))
        if (zhVoice) utt.voice = zhVoice
        utt.onstart = () => setIsSpeaking(true)
        utt.onend = () => setIsSpeaking(false)
        utt.onerror = () => setIsSpeaking(false)
        window.speechSynthesis.speak(utt)
      } catch {
        setIsSpeaking(false)
      }
    },
    [ttsEnabled, ttsSupported, ttsRate],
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
      setSpeechNotice('当前浏览器不支持原生麦克风语音识别，可使用文字输入或快捷反应按钮测试。')
      return
    }
    setSpeechNotice('')
    try {
      const rec = new Ctor()
      rec.lang = 'zh-CN'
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
        setSpeechNotice(`语音识别异常：${ev.error || '麦克风不可用'}`)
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
      setSpeechNotice('无法启动麦克风语音识别，请检查浏览器麦克风权限。')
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
        const preset = presetsQ.data?.presets?.[0] ?? FALLBACK_PRESETS[0]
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
        assertOk(created, '自动初始化试拨活动失败')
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
      assertOk(res, '发起模拟通话失败')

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
    assertOk(res, '生成 AI 回复失败')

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
    assertOk(res, '结束通话并保存摘要失败')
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
  const [batchText, setBatchText] = useState<string>('')
  const [batchDefaultCity, setBatchDefaultCity] = useState<string>('成都')
  const [batchDefaultPlatform, setBatchDefaultPlatform] = useState<string>('滴滴')

  const [newDriverName, setNewDriverName] = useState<string>('')
  const [newDriverPhone, setNewDriverPhone] = useState<string>('')
  const [newDriverCity, setNewDriverCity] = useState<string>('成都')
  const [newDriverPlatform, setNewDriverPlatform] = useState<string>('滴滴')
  const [newDriverVehicle, setNewDriverVehicle] = useState<string>('纯电合规车 · 双证齐全')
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
      throw new ApiError(401, '控制台鉴权失败 (401)', ['请重新登录或检查控制台 Token'], 'unauthorized')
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
          : `第 ${item.row ?? '?'} 行 (${item.phone ?? ''}): ${item.reason ?? '格式错误'}`,
      )
      throw new ApiError(
        resp.status,
        parsed.error || `文件导入失败 (HTTP ${resp.status})`,
        errMsgs.length ? errMsgs : [parsed.error || text.slice(0, 200)],
      )
    }
    assertOk(parsed, '导入司机文件失败')
    const inserted = parsed.inserted ?? 0
    const updated = parsed.updated ?? 0
    const skipped = parsed.skipped ?? 0
    setImportFeedback(
      `导入完成：新增 ${inserted} 条，去重更新 ${updated} 条${skipped ? `，跳过无效格式 ${skipped} 条` : ''}。`,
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
      throw new ApiError(resp.status, `下载模板失败 (HTTP ${resp.status})`)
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
      assertOk(res, '批量导入司机失败')
      setImportFeedback(
        `批量文本导入完成：新增 ${res.inserted ?? 0} 条，更新 ${res.updated ?? 0} 条，跳过 ${res.skipped ?? 0} 条。`,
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
    assertOk(res, '新增司机失败')
    setImportFeedback(`已新增司机「${newDriverName.trim() || newDriverPhone.trim()}」。`)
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
    assertOk(res, '更新司机状态失败')
    driversQ.reload()
    statsQ.reload()
    return res
  })

  const deleteDriver = useAction(async (driverId: number) => {
    const res = await api.delete<{ ok?: boolean; error?: string }>(
      `/api/outbound/drivers/${driverId}`,
    )
    assertOk(res, '删除司机失败')
    driversQ.reload()
    statsQ.reload()
    return res
  })

  // 普通用户极简视图：快速添加客户 / 从线索雷达一键导入 / 快捷修改手机号
  const [quickName, setQuickName] = useState<string>('')
  const [quickPhone, setQuickPhone] = useState<string>('')
  const [quickCity, setQuickCity] = useState<string>('')
  const [editingPhoneId, setEditingPhoneId] = useState<number | null>(null)
  const [editingPhoneVal, setEditingPhoneVal] = useState<string>('')

  const quickAddDriver = useAction(async () => {
    setImportFeedback('')
    const phone = quickPhone.trim()
    const name = quickName.trim() || '意向客户'
    if (!phone) {
      throw new ApiError(400, '请先输入客户手机号')
    }
    const res = await api.post<{ ok?: boolean; error?: string }>('/api/outbound/drivers', {
      name,
      phone,
      city: quickCity.trim(),
    })
    assertOk(res, '添加客户失败')
    setQuickName('')
    setQuickPhone('')
    setQuickCity('')
    setImportFeedback(`已添加客户「${name}」。`)
    toast.success(`已添加客户「${name}」`)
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
        name: String(item.author_name ?? item.nickname ?? '抖音线索客户').trim() || '抖音线索客户',
        phone,
        city: String(item.peer_ip_label ?? '').trim(),
        platform: '抖音线索',
        notes: content.slice(0, 100),
      })
    }
    if (rows.length === 0) {
      toast.info('线索雷达中暂未发现留有手机号的客户，你可以直接上传表格或在下方手动录入。', {
        title: '暂无可导入手机号',
      })
      return null
    }
    const res = await api.post<ImportResp>('/api/outbound/drivers/import', { rows })
    assertOk(res, '从线索雷达导入失败')
    const msg = `已从线索雷达导入：新增 ${res.inserted ?? 0} 位客户${res.updated ? `，更新 ${res.updated} 位` : ''}。`
    setImportFeedback(msg)
    toast.success(msg)
    driversQ.reload()
    statsQ.reload()
    return res
  })

  const saveDriverPhone = useAction(async (driverId: number, phone: string) => {
    const cleaned = phone.trim()
    if (!cleaned) {
      throw new ApiError(400, '手机号不能为空')
    }
    const res = await api.patch<{ ok?: boolean; error?: string }>(
      `/api/outbound/drivers/${driverId}`,
      { phone: cleaned },
    )
    assertOk(res, '更新手机号失败')
    setEditingPhoneId(null)
    setEditingPhoneVal('')
    toast.success('客户手机号已更新')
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
        `已选定「${driver.name || '该司机'}」作为试拨对象，请先在第 2 步创建并保存外呼活动话术。`,
        { title: '先配置话术活动' },
      )
      setActiveStep('script')
    }
  }

  // ---------------------------------------------------------------- Step 2 & 4: 活动话术配置与通道下发
  const [editingCampaignId, setEditingCampaignId] = useState<string>('')
  const [campName, setCampName] = useState<string>(FALLBACK_PRESETS[0].name)
  const [campMode, setCampMode] = useState<CampaignMode>('simulator')
  const [campOpening, setCampOpening] = useState<string>(FALLBACK_PRESETS[0].opening_template || '')
  const [campReward, setCampReward] = useState<string>(FALLBACK_PRESETS[0].reward_policy || '')
  const [campWechatHook, setCampWechatHook] = useState<string>(FALLBACK_PRESETS[0].wechat_hook || '')
  const [campPersona, setCampPersona] = useState<string>(FALLBACK_PRESETS[0].persona_prompt || '')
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
  const [webhookTestAsr, setWebhookTestAsr] = useState<string>('押金太高怕套路，你们靠谱吗？')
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
    setCampOpening(FALLBACK_PRESETS[0].opening_template || '')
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
    assertOk(res, '保存外呼活动失败')
    setGwToken('')
    if (res.item) fillCampaignForm(res.item)
    const msg = isUpdate
      ? `外呼活动「${res.item?.name || campName.trim()}」话术已保存更新。`
      : `已创建外呼活动「${res.item?.name || campName.trim()}」，可进入第 3 步试拨调教。`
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
          ? '确认切换到「🚀 真实外部外呼网关模式 (webhook)」？\n\n切换后，真实下发队列时将向配置的第三方外呼网关推送真实拨号任务（若未配置网关 URL 可在第 4 步「通道预检与批量下发队列」填写，并可随时先做 Dry Run 预检）。'
          : '确认切换到「🤖 自动外呼」模式？\n\n切换后，点击「开始批量外呼」将自动拨打客户电话（建议先点「试拨检查名单」核对效果）。',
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
      assertOk(res, '切换外呼执行模式失败')
      if (res.item) fillCampaignForm(res.item)
      campaignsQ.reload()
    }
    if (nextMode === 'simulator') {
      setDryRunDispatch(true)
    }
    setLaunchFeedback(
      showDetails
        ? nextMode === 'simulator'
          ? '已切换为「🧪 模拟测试模式」：可在试拨舱无风险试拨对话或演练预览队列。'
          : nextMode === 'manual_assist'
            ? '已切换为「🎧 人工+AI 坐席辅助模式」：将生成待拨话术清单供人工外呼，不触发外部自动电话。'
            : '已切换为「🚀 真实外部外呼网关模式」：关闭 Dry Run 并点击下发时将推送第三方网关真实外呼。'
        : nextMode === 'simulator'
          ? '已切换为「🧪 模拟试拨」：仅模拟检查话术和名单，不会拨打真实电话。'
          : nextMode === 'manual_assist'
            ? '已切换为「📞 人工跟进」：会为每位客户生成开场白清单，方便人工电话联系。'
            : '已切换为「🤖 自动外呼」：确认名单和话术后，点击「开始批量外呼」即可自动拨打。',
    )
    return nextMode
  })

  const launchCampaign = useAction(async (forceDryRun?: boolean) => {
    setLaunchFeedback('')
    const useDryRun = forceDryRun !== undefined ? forceDryRun : dryRunDispatch
    const targetId = editingCampaignId || campaigns[0]?.id
    if (!targetId) {
      throw new ApiError(400, showDetails ? '请先保存或选择一个外呼活动后再生成队列' : '请先在第 2 步保存外呼开场白后再开始外呼')
    }
    if (!useDryRun && campMode === 'webhook') {
      const ok = window.confirm(
        showDetails
          ? '⚠️ 即将向外部外呼网关真实下发拨号请求！确认继续吗？\n（若只需检查名单与话术，请点「🧪 演练预检队列」）'
          : '确认开始批量外呼吗？\n（如果只想先检查名单和开场白，请点「🧪 试拨检查名单」）',
      )
      if (!ok) return null
    }
    const res = await api.post<DispatchResp>(
      `/api/outbound/campaigns/${encodeURIComponent(targetId)}/dispatch`,
      { limit: 20, ignore_window: ignoreWindow, dry_run: useDryRun },
      undefined,
      120000,
    )
    assertOk(res, useDryRun ? (showDetails ? '演练预检外呼队列失败' : '试拨检查名单失败') : (showDetails ? '生成队列并下发外呼失败' : '发起批量外呼失败'))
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
          ? `🧪 演练预检完成：本次将命中 ${res.dispatched ?? 0} 位司机（未真实外呼，跳过勿扰 ${sk.dnc ?? 0} / 已加微 ${sk.wechat_added ?? 0} / 冷却中 ${sk.cooldown ?? 0}）。`
          : `🧪 试拨检查完成：预计拨打 ${res.dispatched ?? 0} 位客户（未拨打真实电话，已自动跳过已加微信 ${sk.wechat_added ?? 0} 人、暂不拨打 ${sk.dnc ?? 0} 人）。`,
      )
    } else {
      setLaunchFeedback(
        showDetails
          ? `🚀 队列真实下发完成：成功 ${res.dispatched ?? 0} 条，失败 ${res.failed ?? 0} 条（跳过勿扰 ${sk.dnc ?? 0} / 已加微 ${sk.wechat_added ?? 0} / 冷却中 ${sk.cooldown ?? 0}）。`
          : `📞 批量外呼已发起：成功加入 ${res.dispatched ?? 0} 位客户${res.failed ? `，未成功 ${res.failed} 位` : ''}，可在下方查看外呼结果。`,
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
      throw new ApiError(400, '请先在第 2 步保存或加载一个外呼活动，再绑定外部网关配置')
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
    assertOk(res, '保存外部网关配置失败')
    setGwToken('')
    if (res.item) {
      setGwHasToken(!!res.item.has_gateway_token)
    }
    setGwSaveFeedback('外部外呼网关配置已加密保存！')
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
    assertOk(res, '清除网关密钥失败')
    setGwHasToken(false)
    setGwSaveFeedback('已清除当前活动的网关 Bearer Token。')
    campaignsQ.reload()
    return res
  })

  const testWebhookTurn = useAction(async () => {
    const cid = editingCampaignId || campaigns[0]?.id
    const res = await api.post<Record<string, unknown>>(
      '/api/outbound/webhook/turn',
      {
        call_id: `webhook_test_${Date.now().toString(36)}`,
        driver_text: webhookTestAsr.trim() || '押金太高怕套路，你们靠谱吗？',
        campaign_id: cid || undefined,
      },
      undefined,
      90000,
    )
    assertOk(res, 'Webhook 测试失败')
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
    assertOk(res, '回填通话结果失败')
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
      label: '姓名',
      shrink: true,
      render: (r) => <strong>{r.name || '未命名司机'}</strong>,
    },
    {
      key: 'phone_masked',
      label: '脱敏手机',
      shrink: true,
      render: (r) => <Mono>{r.phone_masked || '—'}</Mono>,
    },
    {
      key: 'city',
      label: '城市',
      shrink: true,
      render: (r) => <span>{r.city || '—'}</span>,
    },
    {
      key: 'vehicle_status',
      label: '车型 / 双证',
      render: (r) => (
        <span className="hint">
          {r.vehicle_status || '未登记'}
          {r.tags ? ` · ${r.tags}` : ''}
        </span>
      ),
    },
    {
      key: 'platform',
      label: '平台',
      shrink: true,
      render: (r) => <Badge tone="neutral">{r.platform || '网约车'}</Badge>,
    },
    {
      key: 'call_count',
      label: '通话次数',
      num: true,
      shrink: true,
      render: (r) => <span>{r.call_count ?? 0}</span>,
    },
    {
      key: 'status',
      label: '状态',
      shrink: true,
      render: (r) => {
        const meta = driverStatusMeta(r.status)
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'last_summary',
      label: '最近摘要',
      clip: 28,
      render: (r) => (
        <span className="hint clamp-2" title={r.last_summary || r.notes || ''}>
          {r.last_summary || r.notes || '—'}
        </span>
      ),
    },
    {
      key: 'actions',
      label: '操作',
      shrink: true,
      render: (r) => (
        <Row gap={6}>
          <Button size="sm" kind="primary" onClick={() => handleSimDriver(r)}>
            试拨
          </Button>
          <Button
            size="sm"
            disabled={updateDriverStatus.busy || r.status === 'wechat_added'}
            onClick={() => void updateDriverStatus.run(r.id, 'wechat_added')}
          >
            标为已加微
          </Button>
          <Button
            size="sm"
            kind="ghost"
            disabled={updateDriverStatus.busy || r.status === 'dnc'}
            onClick={() => void updateDriverStatus.run(r.id, 'dnc')}
          >
            加入勿扰 DNC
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
      label: '司机',
      shrink: true,
      render: (r) => (
        <div className="stack-sm" style={{ gap: 2 }}>
          <strong>{r.driver_name || '未知司机'}</strong>
          <span className="hint">{r.driver_phone_masked || '—'}</span>
        </div>
      ),
    },
    {
      key: 'campaign_id',
      label: '活动',
      render: (r) => {
        const camp = r.campaign_id ? campaignMap.get(r.campaign_id) : undefined
        return <span className="clamp-1">{camp?.name || r.campaign_id || '—'}</span>
      },
    },
    {
      key: 'mode',
      label: '模式',
      shrink: true,
      render: (r) => {
        const meta = callModeMeta(r.mode)
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'call_status',
      label: '状态',
      shrink: true,
      render: (r) => {
        const meta = callStatusMeta(r.call_status)
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'outcome',
      label: '结果标签',
      shrink: true,
      render: (r) => <Badge tone={outcomeTone(r.outcome)}>{outcomeLabel(r.outcome)}</Badge>,
    },
    {
      key: 'turns_count',
      label: '轮次',
      num: true,
      shrink: true,
      render: (r) => <span>{r.turns_count ?? r.transcript?.length ?? 0}</span>,
    },
    {
      key: 'summary',
      label: 'AI 摘要',
      clip: 32,
      render: (r) => (
        <span className="hint clamp-2" title={r.summary || ''}>
          {r.summary || '—'}
        </span>
      ),
    },
    {
      key: 'started_at',
      label: '时间',
      shrink: true,
      render: (r) => <span className="hint">{ago(r.ended_at || r.started_at)}</span>,
    },
    {
      key: 'actions',
      label: '操作',
      shrink: true,
      render: (r) => (
        <Row gap={6}>
          <Button size="sm" kind="ghost" onClick={() => setDetailCall(r)}>
            {t('common.detail')}
          </Button>
          {r.mode === 'manual_assist' && (
            <>
              <Button size="sm" onClick={() => handleCopyOpening(r)}>
                {copiedCallId === r.id ? '已复制开场白' : '复制专属开场白'}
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
                回填结果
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
      label: '客户姓名',
      shrink: true,
      render: (r) => <strong>{r.name || '意向客户'}</strong>,
    },
    {
      key: 'phone_masked',
      label: '手机号',
      shrink: true,
      render: (r) => <Mono>{r.phone_masked || '未填写'}</Mono>,
    },
    {
      key: 'city',
      label: '城市',
      shrink: true,
      render: (r) => <span>{r.city || '—'}</span>,
    },
    {
      key: 'status',
      label: '跟进状态',
      shrink: true,
      render: (r) => {
        const meta = simpleDriverStatusMeta(r.status)
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'actions',
      label: '操作',
      shrink: true,
      render: (r) => (
        <Row gap={6}>
          <Button
            size="sm"
            kind="primary"
            disabled={updateDriverStatus.busy || r.status === 'wechat_added'}
            onClick={() => void updateDriverStatus.run(r.id, 'wechat_added')}
          >
            {r.status === 'wechat_added' ? '已加微信' : '标为已加微'}
          </Button>
          <Button
            size="sm"
            kind="ghost"
            disabled={deleteDriver.busy}
            onClick={() => void deleteDriver.run(r.id)}
          >
            删除
          </Button>
        </Row>
      ),
    },
  ]

  const simpleConfirmColumns: TableColumn<OutboundDriver>[] = [
    {
      key: 'name',
      label: '客户姓名',
      shrink: true,
      render: (r) => <strong>{r.name || '意向客户'}</strong>,
    },
    {
      key: 'phone_masked',
      label: '手机号',
      render: (r) =>
        editingPhoneId === r.id ? (
          <Row gap={6}>
            <Input
              value={editingPhoneVal}
              onChange={setEditingPhoneVal}
              placeholder="输入 11 位手机号"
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
              保存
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
              取消
            </Button>
          </Row>
        ) : (
          <Row gap={8}>
            <Mono>{r.phone_masked || '未填写'}</Mono>
            <Badge tone={r.phone_masked ? 'ok' : 'warn'}>
              {r.phone_masked ? '可拨打' : '缺号码'}
            </Badge>
          </Row>
        ),
    },
    {
      key: 'status',
      label: '当前状态',
      shrink: true,
      render: (r) => {
        const meta = simpleDriverStatusMeta(r.status)
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'actions',
      label: '快速调整',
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
              ✏️ 改手机号
            </Button>
          )}
          <Button
            size="sm"
            kind={r.status === 'dnc' ? 'default' : 'ghost'}
            disabled={updateDriverStatus.busy}
            onClick={() => void updateDriverStatus.run(r.id, r.status === 'dnc' ? 'pending' : 'dnc')}
          >
            {r.status === 'dnc' ? '恢复拨打' : '暂不拨打'}
          </Button>
        </Row>
      ),
    },
  ]

  const simpleCallColumns: TableColumn<OutboundCall>[] = [
    {
      key: 'driver_name',
      label: '客户',
      shrink: true,
      render: (r) => (
        <div className="stack-sm" style={{ gap: 2 }}>
          <strong>{r.driver_name || '意向客户'}</strong>
          <span className="hint">{r.driver_phone_masked || '—'}</span>
        </div>
      ),
    },
    {
      key: 'outcome',
      label: '外呼结果',
      shrink: true,
      render: (r) => (
        <Badge tone={outcomeTone(r.outcome)}>{simpleOutcomeLabel(r.outcome)}</Badge>
      ),
    },
    {
      key: 'summary',
      label: '沟通摘要',
      clip: 36,
      render: (r) => (
        <span className="hint clamp-2" title={r.summary || ''}>
          {r.summary || '暂无摘要'}
        </span>
      ),
    },
    {
      key: 'started_at',
      label: '时间',
      shrink: true,
      render: (r) => <span className="hint">{ago(r.ended_at || r.started_at)}</span>,
    },
    {
      key: 'actions',
      label: '操作',
      shrink: true,
      render: (r) => (
        <Row gap={6}>
          <Button size="sm" kind="ghost" onClick={() => setDetailCall(r)}>
            查看记录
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
              记录结果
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
          title: '导入意向客户',
          desc: '从线索雷达导入或手动录入客户',
          done: driversDone,
          badge: driverCount > 0 ? `${driverCount} 人` : '待添加',
          lockReason: '请先在第 1 步添加至少 1 位客户',
        },
        {
          id: 'script',
          title: '编写外呼开场白',
          desc: '写好任务名称、开场白和加微信话术',
          unlocked: driversDone,
          done: scriptDone,
          badge: campaigns.length > 0 ? `${campaigns.length} 个任务` : '待填写',
          lockReason: '请先在第 1 步添加至少 1 位客户',
        },
        {
          id: 'sim',
          title: '筛选外呼名单',
          desc: '核对手机号并确认本次要拨打的客户',
          optional: true,
          unlocked: driversDone && scriptDone,
          done: withPhoneCount > 0 || driversDone,
          badge: withPhoneCount > 0 ? `${withPhoneCount} 人有号码` : '去核对',
          lockReason: !driversDone
            ? '请先在第 1 步添加至少 1 位客户'
            : '请先在第 2 步保存外呼开场白',
        },
        {
          id: 'dispatch',
          title: '开始外呼与跟进',
          desc: '试拨检查名单、发起批量外呼并查看结果',
          unlocked: driversDone && scriptDone,
          done: dispatchDone,
          badge: totalCallCount > 0 ? `已呼 ${totalCallCount} 通` : '去外呼',
          lockReason: '请先完成第 1 步导入客户与第 2 步编写开场白',
        },
      ]
    }
    return [
      {
        id: 'drivers',
        title: '导入司机 CRM 名单',
        desc: '上传表格、批量粘贴或新增司机档案',
        done: driversDone,
        badge: driverCount > 0 ? `${driverCount} 人` : '待导入',
        lockReason: '请先在第 1 步导入或新增至少 1 位司机名单',
      },
      {
        id: 'script',
        title: '外呼活动与 AI 话术',
        desc: '开场白模板、奖励政策、异议与加微收口',
        unlocked: driversDone,
        done: scriptDone,
        badge: campaigns.length > 0 ? `${campaigns.length} 活动` : '待创建',
        lockReason: '请先在第 1 步导入或新增至少 1 位司机名单',
      },
      {
        id: 'sim',
        title: 'AI 语音试拨调教',
        desc: '5 阶段拟人语音试拨验证话术（推荐）',
        optional: true,
        unlocked: driversDone && scriptDone,
        done: simDone,
        badge: simDone ? '已试拨' : '建议试拨',
        lockReason: !driversDone
          ? '请先在第 1 步导入或新增至少 1 位司机名单'
          : '请先在第 2 步创建并保存包含开场白的外呼活动',
      },
      {
        id: 'dispatch',
        title: '通道预检与批量下发队列',
        desc: '模式/网关配置、Dry Run 预检与下发',
        unlocked: driversDone && scriptDone,
        done: dispatchDone,
        badge: campMode === 'webhook' ? (gwUrl.trim() ? '通道已配' : '待配通道') : '就绪',
        lockReason: '请先完成第 1 步名单导入与第 2 步活动话术配置',
      },
      {
        id: 'calls',
        title: '通话记录与加微复盘',
        desc: '转录复盘、意向标签与坐席结果回填',
        unlocked: callsUnlocked,
        done: totalCallCount > 0,
        badge: totalCallCount > 0 ? `${totalCallCount} 通` : '待外呼',
        lockReason: '请先完成第 1 步名单导入与第 2 步活动话术配置',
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
  ])

  const previewDriverForScript = useMemo(() => {
    const first = drivers[0]
    if (first) {
      return {
        name: first.name || '李师傅',
        city: first.city || '成都',
        platform: first.platform || '滴滴出行',
      }
    }
    return { name: '李师傅', city: '成都', platform: '滴滴出行' }
  }, [drivers])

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
    ],
  )

  const activeDispatchCampaign = useMemo(
    () => campaigns.find((c) => c.id === editingCampaignId) ?? campaigns[0] ?? null,
    [campaigns, editingCampaignId],
  )

  const handleGoGatewayConfig = () => {
    if (driversDone && scriptDone) {
      setActiveStep('dispatch')
    } else if (!driversDone) {
      toast.info('请先在第 1 步导入或新增至少 1 位司机名单，再前往第 4 步配置外部网关。', {
        title: '需先完成前置步骤',
      })
      setActiveStep('drivers')
    } else {
      toast.info('请先在第 2 步创建并保存包含开场白的外呼活动，再前往第 4 步配置外部网关。', {
        title: '需先完成前置步骤',
      })
      setActiveStep('script')
    }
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
        ⚡ 一键加载网约车模板
      </Button>
    </Row>
  )

  const innerContent = (
      <Stack gap={16}>
        {showDetails ? (
          <>
            {embedded && (
              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                <div className="hstack" style={{ gap: 8 }}>
                  <Badge tone="info">官方插件 · ai.outbound.bot</Badge>
                  <span className="hint">按 5 步顺序引导：导入司机名单 → 配置活动话术 → 语音试拨 → 通道预检下发 → 加微复盘</span>
                </div>
                {headerActions}
              </div>
            )}

            {/* 显眼顶部切换栏：模拟测试 / 人工坐席 / 真实外呼网关 + Dry Run 预检开关 */}
            <div className={`mode-switch-hero ${heroToneClass}`} role="region" aria-label="外呼测试与真实模式切换">
              <div className="mode-switch-info">
                <div className="mode-switch-title-row">
                  <span className="mode-switch-title">
                    {campMode === 'simulator'
                      ? '🧪 当前处于：模拟测试模式（仅网页仿真试拨 · 不拨打任何真实电话）'
                      : dryRunDispatch
                        ? `🧪 当前处于：演练预检模式 (${callModeMeta(campMode).label} + Dry Run · 仅预演不真实外呼)`
                        : campMode === 'manual_assist'
                          ? '🎧 当前处于：人工+AI 坐席模式（生成话术队列供人工联系 · 不自动外呼）'
                          : '🚀 当前处于：真实外呼网关模式（下发将触发外部语音线路真实拨打）'}
                  </span>
                  <Badge tone={isSimOrDry ? 'warn' : campMode === 'manual_assist' ? 'info' : 'bad'}>
                    {campMode === 'simulator'
                      ? 'SIMULATOR · 零消耗测试'
                      : dryRunDispatch
                        ? 'DRY_RUN=ON · 安全预检'
                        : campMode === 'manual_assist'
                          ? 'MANUAL_ASSIST · 人工坐席'
                          : gwUrl
                            ? 'WEBHOOK_LIVE · 实呼就绪'
                            : 'WEBHOOK · 待填网关 URL'}
                  </Badge>
                </div>
                <div className="mode-switch-desc">
                  {campMode === 'simulator'
                    ? '可在第 3 步「AI 语音试拨调教」模拟司机各种刁钻反应打磨话术，也可在第 4 步演练预检司机名单；绝不会向外呼网关发送真实请求。'
                    : dryRunDispatch
                      ? '已开启队列演练保护：点击下发仅预览命中的司机人数与千人千面开场白，不会产生真实外呼队列或触发外部线路。'
                      : campMode === 'manual_assist'
                        ? '系统会自动过滤勿扰/已加微/冷却中司机并生成 AI 个性化开场白队列，由坐席人工致电后在第 5 步回填转化结果。'
                        : gwUrl
                          ? `已绑定网关 ${gwUrl}；开启真实下发后将把合格司机推送到外部线路，并在 /api/outbound/webhook/turn 实时承接 ASR 对话。`
                          : '⚠️ 已选中真实外部外呼网关，但尚未填写 gateway_url；请前往第 4 步「通道预检与批量下发队列」保存网关地址。'}
                </div>
              </div>

              <div className="mode-switch-controls">
                <div className="mode-pill-switch" role="group" aria-label="外呼通道模式切换">
                  <button
                    type="button"
                    className={'mode-pill-btn' + (campMode === 'simulator' ? ' active-test' : '')}
                    disabled={switchOutboundMode.busy}
                    onClick={() => void switchOutboundMode.run('simulator')}
                  >
                    🧪 模拟测试
                  </button>
                  <button
                    type="button"
                    className={'mode-pill-btn' + (campMode === 'manual_assist' ? ' active-assist' : '')}
                    disabled={switchOutboundMode.busy}
                    onClick={() => void switchOutboundMode.run('manual_assist')}
                  >
                    🎧 人工坐席
                  </button>
                  <button
                    type="button"
                    className={'mode-pill-btn' + (campMode === 'webhook' ? ' active-live' : '')}
                    disabled={switchOutboundMode.busy}
                    onClick={() => void switchOutboundMode.run('webhook')}
                  >
                    🚀 真实外呼网关
                  </button>
                </div>

                <div className="mode-gate-row">
                  <Button
                    size="sm"
                    kind={dryRunDispatch ? 'primary' : 'ghost'}
                    onClick={() => setDryRunDispatch((v) => !v)}
                  >
                    {dryRunDispatch ? '🧪 下发演练预检：开启 (安全测试)' : '⚡ 下发模式：允许真实生成/外呼'}
                  </Button>
                  {campMode === 'webhook' && !gwUrl && (
                    <Button size="sm" kind="ghost" onClick={handleGoGatewayConfig}>
                      ⚙️ 去配置网关 URL →
                    </Button>
                  )}
                </div>
              </div>
            </div>
          </>
        ) : (
          <div className="simple-kpi-strip">
            <div className="simple-kpi-item">
              <span>客户总数</span>
              <strong>{fmtNum(statsSummary.totalDrivers)} 人</strong>
            </div>
            <div className="simple-kpi-item">
              <span>有手机号</span>
              <strong>{fmtNum(withPhoneCount)} 人</strong>
            </div>
            <div className="simple-kpi-item">
              <span>外呼任务</span>
              <strong>{fmtNum(campaigns.length)} 个</strong>
            </div>
            <div className="simple-kpi-item">
              <span>已加微信</span>
              <strong>{fmtNum(statsSummary.wechatAdded)} 人</strong>
            </div>
            <div style={{ marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <button
                type="button"
                className={'mode-pill-btn' + (campMode === 'simulator' ? ' active-test' : '')}
                disabled={switchOutboundMode.busy}
                onClick={() => void switchOutboundMode.run('simulator')}
              >
                🧪 模拟试拨
              </button>
              <button
                type="button"
                className={'mode-pill-btn' + (campMode === 'manual_assist' ? ' active-assist' : '')}
                disabled={switchOutboundMode.busy}
                onClick={() => void switchOutboundMode.run('manual_assist')}
              >
                📞 人工跟进
              </button>
              <button
                type="button"
                className={'mode-pill-btn' + (campMode === 'webhook' ? ' active-live' : '')}
                disabled={switchOutboundMode.busy}
                onClick={() => void switchOutboundMode.run('webhook')}
              >
                🤖 自动外呼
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

        {/* 顶部 5 栏精简核心 KPI（仅管理员完整视图显示） */}
        {showDetails && (
          <StatRow min={150}>
            <StatTile
              label="司机资料总数"
              value={fmtNum(statsSummary.totalDrivers)}
              hint="已入库潜在司机池"
            />
            <StatTile
              label="待外呼司机"
              value={fmtNum(statsSummary.pendingDrivers)}
              hint="处于待呼叫队列"
            />
            <StatTile
              label="已拨通通话"
              value={fmtNum(statsSummary.connectedCalls)}
              hint={`共 ${fmtNum(statsSummary.totalCalls)} 通记录`}
            />
            <StatTile
              label="意向+加微转化"
              value={fmtNum(statsSummary.convertedCount)}
              hint={`已加微 ${fmtNum(statsSummary.wechatAdded)} · 高意向 ${fmtNum(statsSummary.interestedDrivers)}`}
            />
            <StatTile
              label="加微转化率"
              value={`${statsSummary.conversionRatePct}%`}
              hint="成功加微 / 司机总池"
            />
          </StatRow>
        )}

        {/* 顺序外呼向导 */}
        <div className="wiz-shell">
          <StepWizardBar
            title={showDetails ? 'AI 语音外呼 · 分步操作向导' : 'AI 外呼操作步骤'}
            steps={wizardSteps}
            activeId={activeStep}
            onChange={setActiveStep}
          />

          <div className="wiz-panel-stage" key={activeStep}>
            {/* ========================================================
                STEP 1: 导入司机 CRM 名单
                ======================================================== */}
            {activeStep === 'drivers' && (
              <>
                <SimpleGuideBox
                  step={1}
                  title="把需要联系的客户加进名单"
                  summary="可以从线索雷达一键导入，或直接在下方填写客户姓名和手机号，加好后点下一步编写开场白。"
                />
                {showDetails && (
                  <StepStageBanner
                    stepNumber={1}
                    title="导入司机 CRM 名单"
                    subtitle="支持拖拽上传 CSV / XLSX、下载标准模板、粘贴批量导入或新增单个司机；所有手机号自动清洗去重与脱敏存储。"
                    actions={
                      <Row gap={8}>
                        <Badge tone={driversDone ? 'ok' : 'warn'}>
                          {driversDone ? `已入库 ${driverCount} 人` : '待导入名单'}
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
                    title="快速添加意向客户"
                    subtitle="从线索雷达一键导入，或手动填姓名和手机号"
                    actions={
                      <Row gap={8}>
                        <Button
                          size="sm"
                          kind="default"
                          busy={importFromRadar.busy}
                          onClick={() => void importFromRadar.run()}
                        >
                          📡 从线索雷达导入
                        </Button>
                        <Button
                          size="sm"
                          kind="ghost"
                          busy={uploadDriverFile.busy}
                          onClick={() => fileInputRef.current?.click()}
                        >
                          📂 上传表格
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
                          <Field label="客户称呼">
                            <Input value={quickName} onChange={setQuickName} placeholder="例如：张师傅" />
                          </Field>
                        </div>
                        <div style={{ flex: '1 1 180px' }}>
                          <Field label="手机号码 *">
                            <Input value={quickPhone} onChange={setQuickPhone} placeholder="13800138000" />
                          </Field>
                        </div>
                        <div style={{ flex: '1 1 120px' }}>
                          <Field label="所在城市（可选）">
                            <Input value={quickCity} onChange={setQuickCity} placeholder="成都" />
                          </Field>
                        </div>
                        <Button
                          kind="primary"
                          size="sm"
                          busy={quickAddDriver.busy}
                          disabled={!quickPhone.trim()}
                          onClick={() => void quickAddDriver.run()}
                        >
                          ➕ 添加到名单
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
                  title={showDetails ? '司机资料库 (CRM)' : `客户名单 (${drivers.length} 人)`}
                  subtitle={showDetails ? '完成至少 1 位司机入库后，将自动解锁第 2 步「创建外呼活动与 AI 话术」' : '核对已添加的客户名单，准备好后点击下方「下一步」'}
                  actions={
                    showDetails ? (
                      <Row gap={8}>
                        <Button
                          size="sm"
                          onClick={() => void downloadTemplate.run()}
                          busy={downloadTemplate.busy}
                        >
                          📥 下载模板 CSV
                        </Button>
                        <Button
                          size="sm"
                          kind="primary"
                          onClick={() => {
                            importDriversText.clear()
                            setImportModalOpen(true)
                          }}
                        >
                          ➕ 粘贴批量导入 / 新增司机
                        </Button>
                      </Row>
                    ) : (
                      <Button size="sm" kind="ghost" onClick={driversQ.reload} busy={driversQ.loading}>
                        🔄 刷新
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
                          <strong>📂 拖拽或点击上传司机名单文件 (.csv / .xlsx)</strong>
                          <span className="hint">
                            自动识别姓名、手机号、城市、车型、平台、标签、备注列，并自动清洗去重与脱敏展示
                          </span>
                        </div>
                        <Button
                          size="sm"
                          busy={uploadDriverFile.busy}
                          onClick={() => fileInputRef.current?.click()}
                        >
                          选择文件导入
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
                            { value: '', label: '全部状态' },
                            { value: 'pending', label: '待外呼' },
                            { value: 'interested', label: '高意向' },
                            { value: 'wechat_intent', label: '意向加微' },
                            { value: 'wechat_added', label: '已加微' },
                            { value: 'callback', label: '待回拨' },
                            { value: 'contacted', label: '已联系' },
                            { value: 'dnc', label: '勿扰 DNC' },
                            { value: 'no_answer', label: '未接通' },
                          ]}
                        />
                        <Input
                          value={driverSearchInput}
                          onChange={setDriverSearchInput}
                          placeholder="搜索姓名 / 城市 / 平台 / 标签 / 尾号…"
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
                          label="还没有添加任何客户"
                          hint="在上方输入姓名和手机号，或从线索雷达一键导入即可开始。"
                        />
                      }
                    />
                  </Stack>
                </Card>

                <StepWizardFooter
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={setActiveStep}
                  pendingHint="请先在第 1 步添加至少 1 位意向客户"
                  readyHint={`已添加 ${driverCount} 位客户，可前往第 2 步编写外呼开场白`}
                />
              </>
            )}

            {/* ========================================================
                STEP 2: 创建外呼活动与 AI 话术
                ======================================================== */}
            {activeStep === 'script' && (
              <>
                <SimpleGuideBox
                  step={2}
                  title="设置 AI 打电话时怎么说"
                  summary="写好任务名称、电话开场白和引导加微信的话术，点「保存」即可；也可以直接点右上角一键套用示例模板。"
                />
                {showDetails ? (
                  <>
                    <StepStageBanner
                      stepNumber={2}
                      title="创建外呼活动与 AI 话术"
                      subtitle="聚焦活动话术打磨：配置千人千面开场白、奖励政策、人设与异议口语约束、加微收口引导（执行通道与批量下发将在第 4 步完成）。"
                      actions={
                        <Row gap={8}>
                          <Button size="sm" onClick={resetCampaignForm}>
                            + 新建活动
                          </Button>
                          <Button
                            size="sm"
                            kind="primary"
                            onClick={() => void loadPresets.run()}
                            busy={loadPresets.busy}
                          >
                            ⚡ 一键加载网约车预设
                          </Button>
                        </Row>
                      }
                    />

                    <div className="growth-split">
                      {/* 左侧栏：实时开场白渲染预览与 5 阶段话术结构 */}
                      <div className="growth-rail">
                        <Card
                          title="千人千面开场白实时预览"
                          subtitle={`按司机「${previewDriverForScript.name} · ${previewDriverForScript.city} · ${previewDriverForScript.platform}」实时渲染`}
                        >
                          <Stack gap={12}>
                            <blockquote className="growth-lead-quote">
                              {liveOpeningPreview || '请在右侧填写开场白模板…'}
                            </blockquote>

                            <div className="growth-risk-box">
                              <div className="growth-risk-title">🎯 5 阶段 AI 外呼话术链路</div>
                              <div className="growth-risk-body">
                                {CALL_STAGES.map((st, idx) => (
                                  <div key={st.key} style={{ marginTop: idx === 0 ? 0 : 4 }}>
                                    <strong>
                                      {idx + 1}. {st.label}：
                                    </strong>
                                    {st.key === 'opening' && '使用固定开场白模板确认接听与身份'}
                                    {st.key === 'pitch' && (campReward.trim() || '介绍核心冲单补贴/低押金政策')}
                                    {st.key === 'objection' &&
                                      (campPersona.trim()
                                        ? '按自定义人设与口语约束拆解押金/有车/忙碌顾虑'
                                        : '自动响应押金、有车、跑单忙等网约车常见异议')}
                                    {st.key === 'wechat_close' &&
                                      (campWechatHook.trim() || '自然过渡到微信发送政策明细')}
                                    {st.key === 'farewell' && '遇拒绝立即礼貌致谢并标记 DNC 挂断'}
                                  </div>
                                ))}
                              </div>
                            </div>

                            {campaigns.length === 0 && (
                              <div className="growth-risk-box warn">
                                <div className="growth-risk-title">💡 还没有外呼活动？</div>
                                <div className="growth-risk-body">
                                  可直接点击右上角「⚡ 一键加载网约车预设」快速生成 3 套行业高转化模板，或填写右侧表单点击保存创建。
                                </div>
                              </div>
                            )}
                          </Stack>
                        </Card>
                      </div>

                      {/* 右侧主区：外呼活动与 AI 话术编辑器 */}
                      <div className="growth-main">
                        <Card
                          title="外呼活动与 AI 话术编辑器"
                          subtitle="支持动态变量自动渲染与网约车口语人设约束"
                          actions={
                            <Badge tone={callModeMeta(campMode).tone}>
                              通道模式：{callModeMeta(campMode).label}
                            </Badge>
                          }
                        >
                          <Stack gap={12}>
                            {campaigns.length > 0 && (
                              <div className="growth-kw-chips">
                                <span className="hint">切换编辑活动：</span>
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

                            <Field label="活动名称 *">
                              <Input
                                value={campName}
                                onChange={setCampName}
                                placeholder="例如：高流水冲单奖励通知"
                              />
                            </Field>

                            <Field
                              label="固定开场白模板 (破冰确认) *"
                              hint="点击下方变量标签可快速插入，外呼时自动按司机档案动态渲染"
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
                                  placeholder="喂您好，{name}吗？我们在{city}推出了{reward_policy}，{wechat_hook}？"
                                />
                              </Stack>
                            </Field>

                            <Field label="核心活动奖励与卖点 ({reward_policy} · 活动介绍)">
                              <Input
                                value={campReward}
                                onChange={setCampReward}
                                placeholder="早晚高峰跑满18单额外奖260元，流水直结不扣点"
                              />
                            </Field>

                            <Field label="AI 人设、异议处理与 FAQ 口语约束 (异议应对)">
                              <Textarea
                                rows={3}
                                value={campPersona}
                                onChange={setCampPersona}
                                placeholder="例如：车队老调度口吻，先问跑单顺不顺，遇到押金担忧优先用透明合同和试跑打消顾虑，遇到跑单忙立即礼貌约定改约..."
                              />
                            </Field>

                            <Field label="加微引导与收口话术 ({wechat_hook} · 加微收口)">
                              <Textarea
                                rows={2}
                                value={campWechatHook}
                                onChange={setCampWechatHook}
                                placeholder="我用这号加您微信把冲单明细发您，您空了看一眼就行"
                              />
                            </Field>

                            <div className="form-grid">
                              <Field label="拨打开始时间">
                                <Input value={campWinStart} onChange={setCampWinStart} placeholder="09:00" />
                              </Field>
                              <Field label="拨打结束时间">
                                <Input value={campWinEnd} onChange={setCampWinEnd} placeholder="20:00" />
                              </Field>
                              <Field label="同司机冷却天数" hint="避免高频骚扰同一司机">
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
                                💾 {editingCampaignId ? '保存活动与话术修改' : '创建并保存外呼活动'}
                              </Button>
                              {editingCampaignId && (
                                <Button size="sm" kind="ghost" onClick={resetCampaignForm}>
                                  重置为新建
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
                    title="外呼开场白与引导话术"
                    subtitle="只需填写 3 项即可保存使用"
                    actions={
                      <Row gap={8}>
                        <Button size="sm" kind="ghost" onClick={resetCampaignForm}>
                          + 新建任务
                        </Button>
                        <Button
                          size="sm"
                          kind="primary"
                          onClick={() => void loadPresets.run()}
                          busy={loadPresets.busy}
                        >
                          ⚡ 套用行业模板
                        </Button>
                      </Row>
                    }
                  >
                    <Stack gap={12}>
                      {campaigns.length > 0 && (
                        <div className="growth-kw-chips">
                          <span className="hint">已保存任务：</span>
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

                      <Field label="任务名称 *">
                        <Input
                          value={campName}
                          onChange={setCampName}
                          placeholder="例如：高流水冲单奖励通知"
                        />
                      </Field>

                      <Field label="开场白（电话接通后 AI 第一句话）*">
                        <Textarea
                          rows={3}
                          value={campOpening}
                          onChange={setCampOpening}
                          placeholder="喂您好，请问是张师傅吗？我们这边有最新的低押金高补贴跑单政策想发给您看看…"
                        />
                      </Field>

                      <Field label="引流加微信话术">
                        <Textarea
                          rows={2}
                          value={campWechatHook}
                          onChange={setCampWechatHook}
                          placeholder="我用这个号加您微信，把详细方案发您，您空了看一眼就行"
                        />
                      </Field>

                      <Row gap={8}>
                        <Button
                          kind="primary"
                          disabled={!campName.trim()}
                          busy={saveCampaign.busy}
                          onClick={() => void saveCampaign.run()}
                        >
                          💾 {editingCampaignId ? '保存修改' : '保存外呼话术'}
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
                  pendingHint="请先在第 2 步填写并保存外呼开场白"
                  readyHint={showDetails ? `已就绪 ${campaigns.length} 个外呼活动且开场白已配置，可进入第 3 步试拨调教（或直接前往第 4 步下发）` : '开场白已保存，可点击下一步核对外呼名单'}
                />
              </>
            )}

            {/* ========================================================
                STEP 3: AI 语音试拨调教（管理员） / 筛选外呼名单（普通用户）
                ======================================================== */}
            {activeStep === 'sim' && (
              <>
                <SimpleGuideBox
                  step={3}
                  title="核对本次要拨打的客户名单"
                  summary="检查哪些客户已经有手机号；有漏填或写错的号码可以直接点「修改号码」补齐，确认无误后进入下一步。"
                />
                {!showDetails ? (
                  <Card
                    title={`待外呼客户确认（共 ${drivers.length} 人 · 有效手机号 ${withPhoneCount} 人）`}
                    subtitle="确认无误后点击下方「下一步」即可开始外呼"
                    actions={
                      <Button size="sm" kind="primary" onClick={() => setActiveStep('dispatch')}>
                        确认名单，去外呼 →
                      </Button>
                    }
                  >
                    <Table
                      columns={simpleConfirmColumns}
                      rows={drivers}
                      rowKey={(r) => String(r.id)}
                      empty={
                        <Empty
                          label="暂无客户名单"
                          hint="请返回第 1 步添加或导入客户。"
                        />
                      }
                    />
                  </Card>
                ) : (
                  <>
                <StepStageBanner
                  stepNumber={3}
                  title="AI 语音试拨调教"
                  subtitle="推荐在批量下发前，先在网页试拨舱跑一遍 5 阶段拟人语音对话（破冰 → 介绍 → 异议 → 加微 → 结束）；若已验证话术，也可直接跳过前往第 4 步。"
                  actions={
                    <Row gap={8}>
                      <Badge tone={simDone ? 'ok' : 'info'}>
                        {simDone ? '已完成试拨验证' : '推荐步骤 · 可跳过'}
                      </Badge>
                      <Button size="sm" kind="ghost" onClick={() => setActiveStep('dispatch')}>
                        跳过试拨，去第 4 步 →
                      </Button>
                    </Row>
                  }
                />

                <div className="growth-split">
                  <div className="growth-rail">
                    <Card
                      title="试拨参数与语音调教"
                      subtitle="选择网约车话术模板与测试司机档案"
                    >
                      <Stack gap={12}>
                        <Field
                          label="外呼活动模板"
                          hint={
                            campaigns.length === 0
                              ? '当前暂无活动模板，点击「开始模拟通话」将自动初始化预设模板，或点击下方按钮一键加载 3 套。'
                              : selectedSimCampaign
                                ? `模式：${callModeMeta(selectedSimCampaign.mode).label} · 奖励：${selectedSimCampaign.reward_policy || '默认政策'}`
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
                                : [{ value: '', label: '自动使用默认网约车模板' }]
                            }
                          />
                        </Field>

                        {campaigns.length === 0 && (
                          <Button
                            size="sm"
                            onClick={() => void loadPresets.run()}
                            busy={loadPresets.busy}
                          >
                            ⚡ 立即加载 3 套网约车预设模板
                          </Button>
                        )}

                        <Field label="测试司机档案">
                          <Select
                            value={simDriverId}
                            onChange={setSimDriverId}
                            disabled={simStatus === 'live' || simStatus === 'ringing'}
                            options={[
                              { value: '__custom__', label: '✏️ 临时填写模拟司机' },
                              ...drivers.map((d) => ({
                                value: String(d.id),
                                label: `${d.name || '师傅'} · ${d.city || '未知城市'} · ${d.phone_masked || ''}`,
                              })),
                            ]}
                          />
                        </Field>

                        {simDriverId === '__custom__' ? (
                          <div className="form-grid">
                            <Field label="司机称呼">
                              <Input
                                value={tempName}
                                onChange={setTempName}
                                placeholder="例如：李师傅"
                                disabled={simStatus === 'live' || simStatus === 'ringing'}
                              />
                            </Field>
                            <Field label="所在城市">
                              <Input
                                value={tempCity}
                                onChange={setTempCity}
                                placeholder="成都"
                                disabled={simStatus === 'live' || simStatus === 'ringing'}
                              />
                            </Field>
                            <Field label="当前跑单平台">
                              <Input
                                value={tempPlatform}
                                onChange={setTempPlatform}
                                placeholder="滴滴 / T3 / 高德"
                                disabled={simStatus === 'live' || simStatus === 'ringing'}
                              />
                            </Field>
                            <Field label="模拟手机号">
                              <Input
                                value={tempPhone}
                                onChange={setTempPhone}
                                placeholder="13800135678"
                                disabled={simStatus === 'live' || simStatus === 'ringing'}
                              />
                            </Field>
                            <div className="full">
                              <Field label="车型 / 双证情况">
                                <Input
                                  value={tempVehicle}
                                  onChange={setTempVehicle}
                                  placeholder="自有油车 / 租用纯电 / 双证齐全"
                                  disabled={simStatus === 'live' || simStatus === 'ringing'}
                                />
                              </Field>
                            </div>
                          </div>
                        ) : (
                          selectedSimDriver && (
                            <div className="growth-risk-box">
                              <div className="growth-risk-title">
                                🚕 已选司机：{selectedSimDriver.name}（{selectedSimDriver.city || '本地'}）
                              </div>
                              <div className="growth-risk-body">
                                平台：{selectedSimDriver.platform || '网约车'} · 车型：
                                {selectedSimDriver.vehicle_status || '未登记'} · 号码：
                                {selectedSimDriver.phone_masked || '—'}
                              </div>
                            </div>
                          )
                        )}

                        <div className="growth-risk-box warn">
                          <div className="growth-risk-title">🗣️ AI 人味儿口语调教提示</div>
                          <div className="growth-risk-body">
                            单轮口语回复严格控制在 15–45 字，模拟老调度同事口吻；遇到押金顾虑先讲合同保障，遇到跑单忙或明确拒绝立即礼貌挂断并归档勿扰。
                          </div>
                        </div>

                        <Stack gap={8}>
                          <Toggle
                            checked={ttsEnabled}
                            onChange={setTtsEnabled}
                            disabled={!ttsSupported}
                            label="浏览器语音朗读 (TTS)"
                            hint={
                              ttsSupported
                                ? isSpeaking
                                  ? '🔊 正在播报 AI 语音回复…'
                                  : 'AI 每轮回复将自动通过浏览器语音念出'
                                : '当前环境不支持 window.speechSynthesis'
                            }
                          />
                          {ttsSupported && (
                            <div className="outbound-range-row">
                              <span>朗读语速</span>
                              <input
                                type="range"
                                min={0.8}
                                max={1.5}
                                step={0.05}
                                value={ttsRate}
                                onChange={(e) => setTtsRate(Number(e.target.value))}
                                aria-label="朗读语速"
                              />
                              <Mono>{ttsRate.toFixed(2)}x</Mono>
                            </div>
                          )}
                          <div className="hint">
                            {sttSupported
                              ? '🎤 已检测到浏览器语音识别，可在通话区点击麦克风口述司机反应。'
                              : '💬 当前浏览器不支持原生 SpeechRecognition，可直接输入文字或点击快捷反应试拨。'}
                          </div>
                        </Stack>

                        <Row gap={8}>
                          <Button
                            kind="primary"
                            disabled={simStatus === 'live' || simStatus === 'ringing'}
                            busy={startSim.busy}
                            onClick={() => void startSim.run()}
                          >
                            📞 开始模拟通话
                          </Button>
                          <Button
                            kind="danger"
                            disabled={simStatus !== 'live'}
                            busy={endSim.busy}
                            onClick={() => void endSim.run()}
                          >
                            结束并保存摘要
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
                            {simStatus === 'idle' && '待拨号'}
                            {simStatus === 'ringing' && '正在接通振铃…'}
                            {simStatus === 'live' && 'AI 语音通话中'}
                            {simStatus === 'ended' && '通话已结束'}
                          </span>
                          <strong>{activeSimDriverInfo.name}</strong>
                          <Mono>{simPhoneMasked}</Mono>
                          <Badge tone="neutral">{activeSimDriverInfo.city}</Badge>
                          <Badge tone="info">{activeSimDriverInfo.platform}</Badge>
                        </div>
                        <Row gap={8}>
                          {isSpeaking && <Badge tone="ok">🔊 播报中</Badge>}
                          <span className="outbound-call-timer" title="模拟通话计时">
                            ⏱ {formatTimer(simElapsed)}
                          </span>
                        </Row>
                      </div>

                      {/* 5 阶段流转条 */}
                      <div className="outbound-stage-bar" aria-label="外呼话术阶段">
                        {CALL_STAGES.map((st, idx) => {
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
                                ? '正在接通模拟线路并生成开场白…'
                                : '点击左侧「📞 开始模拟通话」，体验拟人化网约车外呼对话'
                            }
                            hint={`开场白预览：「${renderOpeningScript(
                              selectedSimCampaign?.opening_template,
                              activeSimDriverInfo,
                              selectedSimCampaign,
                            )}」`}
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
                                  <span className="outbound-avatar">{isAi ? 'AI' : '司'}</span>
                                  <strong>{isAi ? 'AI 外呼坐席' : activeSimDriverInfo.name}</strong>
                                  {msg.stage && isAi && <Badge tone="info">{stageLabel(msg.stage)}</Badge>}
                                  {msg.intent && (
                                    <Badge tone="warn">意图：{intentLabel(msg.intent)}</Badge>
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
                              ✅ 通话已归档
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
                          司机高频反应：
                        </span>
                        {QUICK_DRIVER_REACTIONS.map((phrase) => (
                          <button
                            key={phrase}
                            type="button"
                            className="outbound-quick-chip"
                            disabled={simStatus !== 'live' || sendSimTurn.busy}
                            title={simStatus !== 'live' ? '请先开始模拟通话' : `发送「${phrase}」`}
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
                                ? '点击停止语音识别'
                                : '点击开启麦克风口述司机回复'
                              : '当前浏览器不支持原生 SpeechRecognition'
                          }
                          onClick={toggleListening}
                        >
                          {isListening ? '🔴 聆听中…' : '🎤 语音'}
                        </Button>
                        <Input
                          value={driverInput}
                          onChange={setDriverInput}
                          disabled={simStatus !== 'live' || sendSimTurn.busy}
                          placeholder={
                            simStatus === 'live'
                              ? '模拟司机开口回复（支持回车发送，或点上方快捷反应）…'
                              : '请先点击左侧「开始模拟通话」'
                          }
                        />
                        <Button
                          type="submit"
                          kind="primary"
                          disabled={simStatus !== 'live' || !driverInput.trim()}
                          busy={sendSimTurn.busy}
                        >
                          发送说话
                        </Button>
                        {simStatus === 'live' && (
                          <Button
                            kind="ghost"
                            size="sm"
                            busy={endSim.busy}
                            onClick={() => void endSim.run()}
                          >
                            结束保存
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
                  pendingHint={showDetails ? '建议发起 1 通模拟通话验证 AI 话术；若话术已验证，可直接点击右侧前往第 4 步' : '确认客户手机号无误后，点下一步开始外呼'}
                  readyHint={showDetails ? 'AI 语音试拨已完成，话术验证通过，可进入第 4 步进行通道预检与批量下发' : '名单已确认，可进入下一步发起外呼'}
                />
              </>
            )}

            {/* ========================================================
                STEP 4: 通道预检与批量下发队列（管理员） / 开始外呼与跟进（普通用户）
                ======================================================== */}
            {activeStep === 'dispatch' && (
              <>
                <SimpleGuideBox
                  step={4}
                  title="一键试拨检查并开始批量外呼"
                  summary="先点「🧪 试拨检查名单」预览要拨打的客户和开场白，没问题再点「📞 开始批量外呼」，下方会实时显示拨打记录。"
                />
                {!showDetails ? (
                  <>
                    <Card
                      title="开始批量外呼"
                      subtitle="选择外呼任务，先试拨检查再正式开始"
                    >
                      <Stack gap={12}>
                        {campaigns.length > 0 && (
                          <div className="growth-kw-chips">
                            <span className="hint">选择外呼任务：</span>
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
                            🧪 试拨检查名单
                          </Button>
                          <Button
                            kind="primary"
                            disabled={!editingCampaignId && campaigns.length === 0}
                            busy={launchCampaign.busy}
                            onClick={() => void launchCampaign.run(false)}
                          >
                            📞 开始批量外呼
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
                      title={`近期外呼结果与跟进 (${filteredCalls.length} 通)`}
                      actions={
                        <Button size="sm" kind="ghost" onClick={callsQ.reload} busy={callsQ.loading}>
                          🔄 刷新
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
                            label="还没有外呼记录"
                            hint="点击上方「🧪 试拨检查名单」或「📞 开始批量外呼」即可开始。"
                          />
                        }
                      />
                    </Card>
                  </>
                ) : (
                  <>
                <StepStageBanner
                  stepNumber={4}
                  title="通道预检与批量下发队列"
                  subtitle="选择外呼通道模式、配置并在线联调 SIP / Webhook 网关，先做 Dry Run 演练预检核对命中名单与开场白，再执行真实队列下发。"
                  actions={
                    <Badge tone={campMode === 'webhook' ? (gwUrl.trim() ? 'ok' : 'warn') : 'info'}>
                      {activeDispatchCampaign
                        ? `当前活动：${activeDispatchCampaign.name}`
                        : '未选择活动'}
                    </Badge>
                  }
                />

                <div className="grid equal-2">
                  {/* 左侧：通道模式选择、演练预检与真实队列下发 */}
                  <Card
                    title="外呼通道模式与批量队列下发"
                    subtitle="支持模拟器队列、人工+AI 坐席队列与外部 SIP 网关三种通道"
                    actions={
                      <Button size="sm" kind="ghost" onClick={() => setActiveStep('script')}>
                        ✏️ 返回改话术
                      </Button>
                    }
                  >
                    <Stack gap={12}>
                      {campaigns.length > 0 && (
                        <div className="growth-kw-chips">
                          <span className="hint">选择下发活动：</span>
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
                        label="外呼执行模式"
                        hint="切换将实时同步到当前外呼活动；选择外部网关时请先在右侧配置并保存 URL 与 Token"
                      >
                        <Select
                          value={campMode}
                          disabled={switchOutboundMode.busy}
                          onChange={(v) => void switchOutboundMode.run(v)}
                          options={[
                            { value: 'simulator', label: 'simulator · 模拟调教（零外部消耗）' },
                            { value: 'manual_assist', label: 'manual_assist · 人工+AI 坐席队列' },
                            { value: 'webhook', label: 'webhook · 外部 SIP / Webhook 外呼网关' },
                          ]}
                        />
                      </Field>

                      <div className="growth-risk-box">
                        <div className="growth-risk-title">
                          📋 下发前状态总览
                          <Badge tone={callModeMeta(campMode).tone}>
                            {callModeMeta(campMode).label}
                          </Badge>
                        </div>
                        <div className="growth-risk-body">
                          司机池：{fmtNum(statsSummary.totalDrivers)} 人（待外呼{' '}
                          {fmtNum(statsSummary.pendingDrivers)} 人） · 拨打窗口：{campWinStart || '09:00'}–
                          {campWinEnd || '20:00'} · 同司机冷却：{campCooldown || '3'} 天
                        </div>
                      </div>

                      {campMode === 'webhook' && !gwUrl.trim() && (
                        <div className="growth-risk-box warn">
                          <div className="growth-risk-title">⚠️ 外部外呼网关尚未配置 URL</div>
                          <div className="growth-risk-body">
                            请先在右侧卡片填写并保存「外部外呼网关 URL」后再执行真实推送；当前仍可点击下方「🧪 演练预检队列」预览命中名单。
                          </div>
                        </div>
                      )}

                      <Toggle
                        checked={dryRunDispatch}
                        onChange={setDryRunDispatch}
                        label="默认开启 Dry Run 演练预检保护"
                        hint="开启后顶部状态栏与默认操作优先走演练预检，不产生真实呼叫与外部网关推送"
                      />
                      <Toggle
                        checked={ignoreWindow}
                        onChange={setIgnoreWindow}
                        label="忽略拨打时段校验（非营业时段测试）"
                        hint="跳过允许拨打时段（09:00–20:00）校验，用于随时预演或测试下发"
                      />

                      <Row gap={8}>
                        <Button
                          disabled={!editingCampaignId && campaigns.length === 0}
                          busy={launchCampaign.busy}
                          onClick={() => void launchCampaign.run(true)}
                        >
                          🧪 演练预检队列 (Dry Run)
                        </Button>
                        <Button
                          kind="primary"
                          disabled={!editingCampaignId && campaigns.length === 0}
                          busy={launchCampaign.busy}
                          onClick={() => void launchCampaign.run(false)}
                        >
                          {campMode === 'webhook'
                            ? '🚀 真实推送外部外呼网关'
                            : campMode === 'manual_assist'
                              ? '🎧 真实生成人工坐席队列'
                              : '🎯 生成模拟队列'}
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
                              📋 前往第 5 步查看通话记录与坐席队列 →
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
                    title="外部 SIP / Webhook 网关对接与联调"
                    subtitle="对接阿里云语音 / FreeSWITCH / 第三方 SIP 线路实时对话回调"
                    actions={
                      <Badge tone={gwUrl || gwHasToken ? 'ok' : 'neutral'}>
                        {gwUrl || gwHasToken ? '当前活动已配置网关' : '待配置网关'}
                      </Badge>
                    }
                  >
                    <Stack gap={12}>
                      <Field
                        label="外部外呼网关 URL"
                        hint="支持 SSRF 防护校验；下发 webhook 模式任务时向此 URL 推送拨号请求"
                      >
                        <Input
                          value={gwUrl}
                          onChange={setGwUrl}
                          placeholder="https://sip-gateway.example.com/v1/outbound/dial"
                        />
                      </Field>

                      <Field
                        label="Bearer Token 密钥"
                        hint={
                          gwHasToken
                            ? '当前活动已加密保存密钥；留空提交保持不变，输入新密钥将覆盖'
                            : '密钥经 SecretBox 加密入库，保存后接口永不回显明文'
                        }
                      >
                        <Input
                          type="password"
                          value={gwToken}
                          onChange={setGwToken}
                          placeholder={
                            gwHasToken
                              ? '已加密入库（留空保持不变）'
                              : '输入外部外呼网关 Bearer Token'
                          }
                        />
                      </Field>

                      <div className="growth-risk-box">
                        <div className="growth-risk-title">🔐 凭据安全与 SSRF 防护</div>
                        <div className="growth-risk-body">
                          Token 密钥通过服务端 SecretBox 加密存储且永不回显明文；网关 URL 默认受内网 SSRF 防护拦截（本地调试需在设置中开启 allow_private_base_url）。
                        </div>
                      </div>

                      <Row gap={8}>
                        <Button
                          kind="primary"
                          busy={saveGateway.busy}
                          onClick={() => void saveGateway.run()}
                        >
                          保存网关配置
                        </Button>
                        {gwHasToken && (
                          <Button
                            size="sm"
                            kind="ghost"
                            busy={clearGatewayToken.busy}
                            onClick={() => void clearGatewayToken.run()}
                          >
                            清除已存密钥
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
                        <Field label="在线联调测试 (POST /api/outbound/webhook/turn)">
                          <Row gap={8}>
                            <div style={{ flex: '1 1 200px', minWidth: 0 }}>
                              <Input
                                value={webhookTestAsr}
                                onChange={setWebhookTestAsr}
                                placeholder="输入模拟 ASR 识别文本…"
                              />
                            </div>
                            <Button
                              size="sm"
                              kind="primary"
                              busy={testWebhookTurn.busy}
                              onClick={() => void testWebhookTurn.run()}
                            >
                              🧪 发送测试回调
                            </Button>
                          </Row>
                        </Field>

                        {testWebhookTurn.error && (
                          <ErrorBox error={testWebhookTurn.error} onClose={testWebhookTurn.clear} />
                        )}
                        {webhookTestResp && (
                          <Stack gap={4}>
                            <span className="hint">实时响应结果：</span>
                            <pre className="plain">{webhookTestResp}</pre>
                          </Stack>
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
                              📖 标准实时对话回调 JSON 协议{' '}
                              <Mono>POST /api/outbound/webhook/turn</Mono>
                            </span>
                            <Button
                              size="sm"
                              kind="ghost"
                              onClick={() => setProtocolOpen((v) => !v)}
                            >
                              {protocolOpen ? '收起协议样例 ▲' : '展开协议样例 ▼'}
                            </Button>
                          </div>

                          {protocolOpen && (
                            <div style={{ marginTop: 10 }}>
                              <Stack gap={10}>
                                <Stack gap={6}>
                                  <div className="growth-lead-hd">
                                    <span className="hint">请求体 JSON 样例 (ASR 转写文本上行)</span>
                                    <CopyButton text={SAMPLE_WEBHOOK_REQ} label={t('common.copy')} />
                                  </div>
                                  <pre className="plain">{SAMPLE_WEBHOOK_REQ}</pre>
                                </Stack>

                                <Stack gap={6}>
                                  <div className="growth-lead-hd">
                                    <span className="hint">响应体 JSON 样例 (AI TTS 口语下发)</span>
                                    <CopyButton text={SAMPLE_WEBHOOK_RESP} label={t('common.copy')} />
                                  </div>
                                  <pre className="plain">{SAMPLE_WEBHOOK_RESP}</pre>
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
                  pendingHint={showDetails ? '建议先点击「🧪 演练预检队列」确认命中名单与开场白，再执行下发（也可直接进入第 5 步查看记录）' : '先点「试拨检查名单」确认无误，再点「开始批量外呼」'}
                  readyHint={
                    showDetails
                      ? (launchFeedback
                          ? '外呼队列已就绪，请前往第 5 步查看通话记录、坐席队列与加微复盘'
                          : `已有 ${totalCallCount} 条通话记录，可前往第 5 步复盘对话与加微转化`)
                      : `已记录 ${totalCallCount} 通外呼，可在上方随时查看沟通摘要`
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
                  title="通话记录与加微复盘"
                  subtitle="点击任意通话记录查看完整对话转录、阶段流转与意图标签；manual_assist 坐席队列支持复制专属开场白并一键回填加微转化结果。"
                  actions={
                    <Row gap={8}>
                      <Badge tone={totalCallCount > 0 ? 'ok' : 'neutral'}>
                        {totalCallCount > 0
                          ? `共 ${totalCallCount} 通 · 已加微 ${statsSummary.wechatAdded} 人`
                          : '待产生通话'}
                      </Badge>
                      <Button size="sm" onClick={callsQ.reload} busy={callsQ.loading}>
                        🔄 {t('common.refresh')}
                      </Button>
                    </Row>
                  }
                />

                <Card
                  title="通话记录与人工坐席辅助队列"
                  subtitle="按模式与通话状态快速筛选，复盘高意向司机并回填加微转化"
                >
                  <Stack gap={12}>
                    <div className="growth-filter-bar">
                      <Select
                        value={callModeFilter}
                        onChange={setCallModeFilter}
                        options={[
                          { value: '', label: '全部模式' },
                          { value: 'simulator', label: '模拟调教 (simulator)' },
                          { value: 'manual_assist', label: '人工+AI坐席 (manual_assist)' },
                          { value: 'webhook', label: '外部外呼网关 (webhook)' },
                        ]}
                      />
                      <Select
                        value={callStatusFilter}
                        onChange={setCallStatusFilter}
                        options={[
                          { value: '', label: '全部状态' },
                          { value: 'queued', label: '待坐席外呼 (queued)' },
                          { value: 'in_progress', label: '通话中 (in_progress)' },
                          { value: 'completed', label: '已结束 (completed)' },
                          { value: 'failed', label: '失败 (failed)' },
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
                          label="暂无通话记录或坐席队列"
                          hint="可先在第 3 步「AI 语音试拨调教」发起模拟通话，或在第 4 步「通道预检与批量下发队列」生成外呼队列。"
                        />
                      }
                    />
                  </Stack>
                </Card>

                <StepWizardFooter
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={setActiveStep}
                  pendingHint="暂无通话记录，可返回第 3 步试拨体验或第 4 步批量下发队列"
                  readyHint={`已归档 ${totalCallCount} 通记录，已加微 ${statsSummary.wechatAdded} 人（转化率 ${statsSummary.conversionRatePct}%）`}
                  finishAction={
                    <Row gap={8}>
                      <Button size="sm" kind="ghost" onClick={() => setActiveStep('drivers')}>
                        👥 导入更多司机
                      </Button>
                      <Button size="sm" kind="primary" onClick={() => setActiveStep('dispatch')}>
                        🚀 继续下发新批次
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
        title="导入司机资料"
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
              {importModalMode === 'batch' ? '提交批量导入' : '保存司机资料'}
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
              📋 粘贴文本批量导入
            </button>
            <button
              type="button"
              className={'growth-kw-chip' + (importModalMode === 'single' ? ' active' : '')}
              onClick={() => setImportModalMode('single')}
            >
              👤 新增单个司机
            </button>
          </div>

          {importDriversText.error && (
            <ErrorBox error={importDriversText.error} onClose={importDriversText.clear} />
          )}

          {importModalMode === 'batch' ? (
            <Stack gap={10}>
              <div className="form-grid">
                <Field label="默认城市（无表头粘贴时补全）">
                  <Input value={batchDefaultCity} onChange={setBatchDefaultCity} placeholder="成都" />
                </Field>
                <Field label="默认平台（无表头粘贴时补全）">
                  <Input
                    value={batchDefaultPlatform}
                    onChange={setBatchDefaultPlatform}
                    placeholder="滴滴"
                  />
                </Field>
              </div>
              <Field
                label="批量文本内容"
                hint="支持直接粘贴带表头 CSV，或无表头按行录入（姓名,手机号,城市,平台,车型,标签）"
              >
                <Textarea
                  rows={7}
                  value={batchText}
                  onChange={setBatchText}
                  placeholder={
                    '姓名,手机号,城市,车型,平台,标签,备注\n张师傅,13800138001,成都,自有油车,滴滴,高流水,早高峰常在线\n李师傅,13912345678,杭州,租用纯电,高德,意向换车,下周到期'
                  }
                />
              </Field>
            </Stack>
          ) : (
            <div className="form-grid">
              <Field label="司机姓名">
                <Input
                  value={newDriverName}
                  onChange={setNewDriverName}
                  placeholder="例如：赵师傅"
                  autoFocus
                />
              </Field>
              <Field label="手机号码 *">
                <Input
                  value={newDriverPhone}
                  onChange={setNewDriverPhone}
                  placeholder="11 位大陆手机号或区号座机"
                />
              </Field>
              <Field label="所在城市">
                <Input value={newDriverCity} onChange={setNewDriverCity} placeholder="成都" />
              </Field>
              <Field label="常跑平台">
                <Input value={newDriverPlatform} onChange={setNewDriverPlatform} placeholder="滴滴" />
              </Field>
              <Field label="车型 / 双证情况">
                <Input
                  value={newDriverVehicle}
                  onChange={setNewDriverVehicle}
                  placeholder="纯电合规车 · 双证齐全"
                />
              </Field>
              <Field label="标签">
                <Input value={newDriverTags} onChange={setNewDriverTags} placeholder="高流水;老司机" />
              </Field>
              <div className="full">
                <Field label="备注">
                  <Textarea
                    rows={2}
                    value={newDriverNotes}
                    onChange={setNewDriverNotes}
                    placeholder="例如：之前租过车，关心押金和夜间冲单补贴"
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
            ? `通话详情 · ${detailCall.driver_name || '司机'} (${detailCall.driver_phone_masked || '—'})`
            : '通话详情'
        }
        onClose={() => setDetailCall(null)}
        width={720}
        footer={
          detailCall ? (
            <>
              {detailCall.mode === 'manual_assist' && (
                <>
                  <Button onClick={() => handleCopyOpening(detailCall)}>
                    {copiedCallId === detailCall.id ? '已复制开场白' : '复制专属开场白'}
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
                    回填通话结果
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
                <Badge tone="info">阶段：{stageLabel(detailCall.stage)}</Badge>
              )}
            </Row>

            {detailCall.summary && (
              <div className="growth-risk-box ok">
                <div className="growth-risk-title">📝 AI 通话摘要</div>
                <div className="growth-risk-body">{detailCall.summary}</div>
              </div>
            )}

            {detailCall.mode === 'manual_assist' && (
              <div className="growth-lead-card">
                <div className="growth-lead-hd">
                  <strong>人工坐席专属开场白</strong>
                  <Button size="sm" onClick={() => handleCopyOpening(detailCall)}>
                    {copiedCallId === detailCall.id ? '已复制' : t('common.copy')}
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
                <Empty label="暂无多轮对话转录" hint="人工外呼队列在坐席回填后可记录摘要与结果。" />
              ) : (
                detailCall.transcript.map((turn, idx) => {
                  const isAi = turn.role === 'assistant' || turn.role === 'ai'
                  return (
                    <div
                      key={`${idx}-${turn.role}`}
                      className={'outbound-bubble ' + (isAi ? 'ai' : 'driver')}
                    >
                      <div className="outbound-bubble-meta">
                        <span className="outbound-avatar">{isAi ? 'AI' : '司'}</span>
                        <strong>{isAi ? 'AI 坐席' : detailCall.driver_name || '司机'}</strong>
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
            ? `回填坐席外呼结果 · ${resolveCall.driver_name || '司机'}`
            : '回填外呼结果'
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
          <Field label="通话结果标签">
            <Select
              value={resolveOutcome}
              onChange={setResolveOutcome}
              options={[
                { value: 'wechat_added', label: '✅ 已加微 (wechat_added)' },
                { value: 'wechat_intent', label: '📲 意向加微 (wechat_intent)' },
                { value: 'interested', label: '🔥 高意向待跟进 (interested)' },
                { value: 'callback', label: '🚕 在跑单改约回拨 (callback)' },
                { value: 'no_answer', label: '📵 无人接听 (no_answer)' },
                { value: 'no_intent', label: '✖️ 暂无意向 (no_intent)' },
                { value: 'dnc', label: '⛔ 拒绝并加入勿扰 DNC (dnc)' },
              ]}
            />
          </Field>
          <Field label="坐席跟进摘要">
            <Textarea
              rows={3}
              value={resolveSummary}
              onChange={setResolveSummary}
              placeholder="记录司机车型需求、关注政策或加微进度…"
            />
          </Field>
        </Stack>
      </Modal>

      {/* ========================================================
          MODAL 4: Dry-Run 演练预检结果弹窗
          ======================================================== */}
      <Modal
        open={dispatchPreview.open}
        title="🧪 外呼队列演练预检报告（Dry Run · 未真实拨号）"
        onClose={() => setDispatchPreview((prev) => ({ ...prev, open: false }))}
        width={640}
        footer={
          <Button
            kind="primary"
            onClick={() => setDispatchPreview((prev) => ({ ...prev, open: false }))}
          >
            知道了
          </Button>
        }
      >
        <Stack gap={10}>
          <div className="growth-risk-box">
            <div className="growth-risk-title">
              模式：{callModeMeta(dispatchPreview.mode).label} · 预计命中 {dispatchPreview.items.length} 位司机
            </div>
            <div className="growth-risk-body">
              跳过勿扰 (DNC) {dispatchPreview.skipped.dnc ?? 0} 人 · 已加微{' '}
              {dispatchPreview.skipped.wechat_added ?? 0} 人 · 冷却中{' '}
              {dispatchPreview.skipped.cooldown ?? 0} 人
            </div>
          </div>
          {dispatchPreview.items.length === 0 ? (
            <Empty label="暂无符合条件的待外呼司机" hint="请先在第 1 步「导入司机 CRM 名单」导入或添加待呼司机。" />
          ) : (
            dispatchPreview.items.map((item, idx) => (
              <div
                key={`${item.driver_id ?? idx}`}
                className="card"
                style={{ padding: '10px 12px', background: 'var(--bg3)' }}
              >
                <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 4 }}>
                  <strong>
                    {item.driver_name || '司机'} · {item.phone_masked || ''}
                  </strong>
                  <Badge tone="warn">演练预览</Badge>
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
      title="网约车 AI 外呼与司机转化中心"
      desc="第 1 步导入名单 → 第 2 步配置话术 → 第 3 步语音试拨 → 第 4 步预检下发 → 第 5 步加微复盘"
      actions={headerActions}
    >
      {innerContent}
    </Page>
  )
}
