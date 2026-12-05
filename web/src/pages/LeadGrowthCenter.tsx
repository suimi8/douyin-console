import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, api, assertOk, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { usePermissions } from '../hooks/usePermissions'
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorBox,
  Input,
  Modal,
  Page,
  Select,
  Stack,
  StatRow,
  StatTile,
  Table,
  Textarea,
  Toggle,
  ago,
  fmtNum,
} from '../components/ui'
import type { TableColumn, Tone } from '../components/ui'
import '../styles/growth.css'

type GrowthTab = 'radar' | 'hooks' | 'funnel'
type LeadStatus = 'new' | 'drafted' | 'replied' | 'dm_inbound' | 'converted' | 'skipped'
type StatusFilter = 'all' | 'new' | 'drafted' | 'replied' | 'dm_inbound' | 'converted'

interface RiskConfig {
  min_interval_s: number
  max_interval_s: number
  hourly_limit: number
  daily_limit: number
  max_per_video: number
  dry_run: boolean
}

interface ProfileHookData {
  city: string
  highlights: string
  contact_guide: string
  bio: string
  pinned_comment: string
  im_welcome: string
}

interface LeadPreset {
  id: string
  key?: string
  name: string
  description?: string
  keywords: string[]
  exclude_keywords?: string[]
  persona?: string
  im_persona?: string
  profile_hook?: Partial<ProfileHookData>
  risk_config?: Partial<RiskConfig>
}

interface LeadCampaign {
  id: string
  account_id?: string
  name: string
  preset_key?: string
  keywords: string[]
  exclude_keywords?: string[]
  sources?: string[]
  target_awemes?: string[]
  target_rooms?: string[]
  persona?: string
  risk_config?: Partial<RiskConfig>
  profile_hook?: Partial<ProfileHookData>
  updated_at?: number | string
  created_at?: number | string
}

interface LeadItem {
  id: string
  campaign_id?: string
  account_id?: string
  source_type?: string
  source?: string
  aweme_id?: string
  aweme_desc?: string
  video_title?: string
  room_id?: string
  room_title?: string
  comment_id?: string
  cid?: string
  author_uid?: string
  sec_uid?: string
  author_name?: string
  nickname?: string
  content?: string
  comment_text?: string
  matched_keywords?: string[]
  intent_score?: number
  score?: number
  status: LeadStatus | string
  draft_reply?: string
  reply_text?: string
  published_reply?: string
  dm_inbound?: boolean
  error?: string
  created_at?: number | string
  updated_at?: number | string
  replied_at?: number | string
}

interface QuotaSummary {
  hourly_used: number
  hourly_limit: number
  daily_used: number
  daily_limit: number
}

interface GateSummary {
  allow_write: boolean
  dry_run: boolean
  comment_publish_ready: boolean
  comment_digg_supported: boolean
  comment_digg_note?: string
}

interface FunnelStage {
  key: string
  label: string
  count: number
  rate?: number
  hint?: string
}

interface ScanResp {
  ok?: boolean
  campaign_id?: string
  scanned_videos?: number
  scanned_rooms?: number
  scanned_comments?: number
  scanned_danmaku?: number
  matched?: number
  matched_leads?: number
  inserted?: number
  new_leads?: number
  duplicates?: number
  dedup_skipped?: number
  verify_check?: boolean
  nil_info?: string
  risk_blocked?: boolean
  message?: string
  hint?: string
  warnings?: string[]
  errors?: string[]
  error?: string
}

interface GenerateDraftsResp {
  ok?: boolean
  generated?: number
  items?: LeadItem[]
  drafts?: Record<string, string>
  error?: string
}

interface PublishResp {
  ok?: boolean
  dry_run?: boolean
  published?: number
  sent?: number
  dry_run_count?: number
  simulated?: number
  failed?: number
  skipped?: number
  blocked_reason?: string
  results?: {
    id?: string | number
    lead_id?: string | number
    ok?: boolean
    dry_run?: boolean
    status?: string
    reply_text?: string
    draft?: string
    detail?: string
    error?: string
    reason?: string
  }[]
  error?: string
}

interface ProfileHookResp {
  ok?: boolean
  bio?: string
  profile_bio?: string
  pinned_comment?: string
  top_comment?: string
  im_welcome?: string
  dm_greeting?: string
  welcome_message?: string
  im_persona?: string
  hook?: Partial<ProfileHookData>
  error?: string
}

interface SyncImPersonaResp {
  ok?: boolean
  account_id?: string
  updated?: boolean
  message?: string
  error?: string
}

const DEFAULT_RISK_CONFIG: RiskConfig = {
  min_interval_s: 25,
  max_interval_s: 75,
  hourly_limit: 12,
  daily_limit: 50,
  max_per_video: 3,
  dry_run: true,
}

const RIDE_HAILING_KEYWORDS: string[] = [
  '跑滴滴', '网约车司机', '租车跑网约车', '带车加盟', '合规车',
  '网约车资格证', '流水多少', '一天跑多少钱', '月入过万', '换电车型',
  '纯电网约车', '比亚迪秦', 'AION S', '埃安', '荣威Ei5', '几何A',
  '网约车押金', '退押金', '保底流水', '抽成太高', '想转行跑车',
  '双证网约车', '无车租车', '以租代购', '新能源租车', '网约车怎么注册',
  '兼职跑网约车', '全职跑网约车', '特惠单', '一口价', '滴滴青菜拼车',
  '高德打车', 'T3出行', '曹操出行', '享道出行', '花小猪',
  '司机招募', '哪款车省电', '充换电方便吗', '网约车套路',
]

const RIDE_HAILING_FALLBACK_PRESET: LeadPreset = {
  id: 'ride_hailing_driver_recruit',
  key: 'ride_hailing',
  name: '网约车司机招募全网获客方案',
  description: '覆盖纯电车租售、带车加盟、双证办理、流水咨询、押金避坑等 40 个高意向招募词',
  keywords: RIDE_HAILING_KEYWORDS,
  exclude_keywords: ['骗子', '黑中介', '举报', '投诉电话', '乘客端'],
  persona:
    '城市新能源运力直营车队顾问，口吻实在接地气、不画饼不夸大，先共情司机对租金押金和实际流水的顾虑，再简短说明合规车源与透明账单，自然引导点主页看置顶或私信领本地实测流水表。',
  im_persona:
    '你是城市新能源网约车运力招募顾问。收到司机私信后先礼貌打招呼并询问所在城市及是否有网约车双证/驾驶经验；给出透明纯电车型月租与日均充换电成本区间，引导留下微信号或手机号安排车队经理一对一试驾与算账。严禁承诺虚假保底收益。',
  profile_hook: {
    city: '成都 / 杭州 / 武汉',
    highlights: '合规双证纯电SUV · 3分钟极速换电 · 透明账单0套路 · 新手前7天老司机带跑',
    contact_guide: '主页置顶微信号 / 私信回复【城市+领表】',
    bio: '🚗 新能源合规运力直营车队 | 0套路透明账单\n⚡ 3分钟换电少排队 · 老司机7天带跑\n📩 私信发【城市】领本月真实司机流水对照表',
    pinned_comment: '兄弟们问得最多的车型租金、换电成本和各平台实测流水我都整理好了，不方便发长图，点我头像发私信【领表】直接发你本地实测明细（纯免费参考，不套路）👇',
    im_welcome: '你好师傅！欢迎咨询本地新能源网约车运力～请问你在哪个城市跑？目前有车还是考虑租合规纯电车？发个城市我先把近期实测流水与费用明细表发给你对比参考。',
  },
  risk_config: { ...DEFAULT_RISK_CONFIG },
}

const STATUS_META: Record<string, { label: string; tone: Tone }> = {
  new: { label: '新线索', tone: 'info' },
  captured: { label: '新线索', tone: 'info' },
  drafted: { label: '已生成草稿', tone: 'warn' },
  draft: { label: '已生成草稿', tone: 'warn' },
  replied: { label: '已回复触达', tone: 'ok' },
  dm_inbound: { label: '已进私信', tone: 'ok' },
  converted: { label: '已转化留资', tone: 'ok' },
  failed: { label: '发布失败', tone: 'bad' },
  skipped: { label: '已跳过', tone: 'neutral' },
  ignored: { label: '已忽略', tone: 'neutral' },
}

const FILTER_TABS: { key: StatusFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'new', label: 'new (新线索)' },
  { key: 'drafted', label: 'drafted (已拟稿)' },
  { key: 'replied', label: 'replied (已触达)' },
  { key: 'dm_inbound', label: 'dm_inbound (进私信)' },
  { key: 'converted', label: 'converted (已转化)' },
]

function splitTokens(raw: string): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const part of raw.split(/[\n,，;；]+/)) {
    const trimmed = part.trim()
    if (!trimmed || seen.has(trimmed)) continue
    seen.add(trimmed)
    out.push(trimmed)
  }
  return out
}

function asRecord(v: unknown): Record<string, unknown> {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {}
}

function asNum(v: unknown, fallback: number): number {
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? n : fallback
}

function asBool(v: unknown, fallback: boolean): boolean {
  if (typeof v === 'boolean') return v
  if (v === 'true' || v === 1) return true
  if (v === 'false' || v === 0) return false
  return fallback
}

function parseIntInput(raw: string, fallback: number, min = 1): number {
  const n = parseInt(raw, 10)
  if (Number.isNaN(n)) return fallback
  return Math.max(min, n)
}

function toLeadIds(ids: string[]): (string | number)[] {
  return ids.map((id) => (/^\d+$/.test(id) ? Number(id) : id))
}

function normalizePresets(raw: unknown): LeadPreset[] {
  const obj = asRecord(raw)
  const presetsObj = asRecord(obj.presets)
  const listRaw: unknown[] = Array.isArray(raw)
    ? raw
    : Array.isArray(obj.presets)
      ? obj.presets
      : Object.keys(presetsObj).length
        ? Object.values(presetsObj)
        : Array.isArray(obj.items)
          ? obj.items
          : obj.preset
            ? [obj.preset]
            : Object.keys(obj).some((k) => k === 'ride_hailing' || k === 'general')
              ? Object.values(obj)
              : []
  const mapped = listRaw
    .map((entry, idx): LeadPreset | null => {
      const r = asRecord(entry)
      const kws = Array.isArray(r.keywords) ? r.keywords.map((k) => String(k).trim()).filter(Boolean) : []
      if (!r.name && !r.title && !kws.length) return null
      const hookObj = asRecord(r.profile_hook ?? r.hooks)
      const tplList = Array.isArray(r.profile_hook_templates) ? r.profile_hook_templates : []
      const tpl0 = asRecord(tplList[0])
      const stylesList = Array.isArray(r.reply_styles) ? r.reply_styles : []
      const style0 = asRecord(stylesList[0])
      const riskObj = asRecord(r.risk_config ?? r.rate_limit)
      const defaultBio =
        typeof r.default_profile_hook === 'string'
          ? r.default_profile_hook
          : typeof tpl0.profile_bio === 'string'
            ? tpl0.profile_bio
            : typeof hookObj.bio === 'string'
              ? hookObj.bio
              : undefined
      return {
        id: String(r.id ?? r.key ?? `preset_${idx}`),
        key: String(r.key ?? r.id ?? ''),
        name: String(r.name ?? r.title ?? '行业获客方案'),
        description: typeof r.description === 'string' ? r.description : undefined,
        keywords: kws.length ? kws : RIDE_HAILING_KEYWORDS,
        exclude_keywords: Array.isArray(r.exclude_keywords)
          ? r.exclude_keywords.map((x) => String(x).trim()).filter(Boolean)
          : undefined,
        persona:
          typeof r.persona === 'string'
            ? r.persona
            : typeof style0.prompt === 'string'
              ? style0.prompt
              : undefined,
        im_persona: typeof r.im_persona === 'string' ? r.im_persona : undefined,
        profile_hook: {
          city: typeof hookObj.city === 'string' ? hookObj.city : undefined,
          highlights: typeof hookObj.highlights === 'string' ? hookObj.highlights : undefined,
          contact_guide: typeof hookObj.contact_guide === 'string' ? hookObj.contact_guide : undefined,
          bio: defaultBio,
          pinned_comment:
            typeof hookObj.pinned_comment === 'string'
              ? hookObj.pinned_comment
              : typeof tpl0.pinned_comment === 'string'
                ? tpl0.pinned_comment
                : undefined,
          im_welcome:
            typeof hookObj.im_welcome === 'string'
              ? hookObj.im_welcome
              : typeof tpl0.dm_greeting === 'string'
                ? tpl0.dm_greeting
                : undefined,
        },
        risk_config: Object.keys(riskObj).length
          ? {
              min_interval_s: asNum(riskObj.min_interval_s, DEFAULT_RISK_CONFIG.min_interval_s),
              max_interval_s: asNum(riskObj.max_interval_s, DEFAULT_RISK_CONFIG.max_interval_s),
              hourly_limit: asNum(riskObj.hourly_limit, DEFAULT_RISK_CONFIG.hourly_limit),
              daily_limit: asNum(riskObj.daily_limit, DEFAULT_RISK_CONFIG.daily_limit),
              max_per_video: asNum(riskObj.max_per_video, DEFAULT_RISK_CONFIG.max_per_video),
              dry_run: asBool(riskObj.dry_run, DEFAULT_RISK_CONFIG.dry_run),
            }
          : undefined,
      }
    })
    .filter((x): x is LeadPreset => x !== null)

  return mapped.length ? mapped : [RIDE_HAILING_FALLBACK_PRESET]
}

function normalizeCampaigns(raw: unknown): LeadCampaign[] {
  const obj = asRecord(raw)
  const listRaw = Array.isArray(raw)
    ? raw
    : Array.isArray(obj.campaigns)
      ? obj.campaigns
      : Array.isArray(obj.items)
        ? obj.items
        : []
  return listRaw.map((entry, idx) => {
    const r = asRecord(entry)
    const hookObj = asRecord(r.profile_hook)
    const hookStr = typeof r.profile_hook === 'string' ? r.profile_hook : undefined
    const riskObj = asRecord(r.risk_config)
    const rawSources = Array.isArray(r.source_modes)
      ? r.source_modes
      : Array.isArray(r.sources)
        ? r.sources
        : ['video_search', 'video_targets']
    const rawAwemes = Array.isArray(r.target_aweme_ids)
      ? r.target_aweme_ids
      : Array.isArray(r.target_awemes)
        ? r.target_awemes
        : []
    const hasTopRisk =
      r.min_interval_s !== undefined ||
      r.max_interval_s !== undefined ||
      r.max_per_hour !== undefined ||
      r.max_per_day !== undefined ||
      r.max_per_video !== undefined ||
      r.dry_run !== undefined
    return {
      id: String(r.id ?? r.campaign_id ?? `camp_${idx}`),
      account_id: typeof r.account_id === 'string' ? r.account_id : undefined,
      name: String(r.name ?? r.title ?? `获客活动 #${idx + 1}`),
      preset_key: typeof r.preset_key === 'string' ? r.preset_key : typeof r.industry === 'string' ? r.industry : undefined,
      keywords: Array.isArray(r.keywords) ? r.keywords.map((k) => String(k).trim()).filter(Boolean) : [],
      exclude_keywords: Array.isArray(r.exclude_keywords)
        ? r.exclude_keywords.map((k) => String(k).trim()).filter(Boolean)
        : [],
      sources: rawSources.map((s) => String(s)),
      target_awemes: rawAwemes.map((s) => String(s).trim()).filter(Boolean),
      target_rooms: Array.isArray(r.target_rooms)
        ? r.target_rooms.map((s) => String(s).trim()).filter(Boolean)
        : [],
      persona:
        typeof r.persona === 'string'
          ? r.persona
          : typeof r.reply_prompt === 'string'
            ? r.reply_prompt
            : '',
      risk_config:
        Object.keys(riskObj).length || hasTopRisk
          ? {
              min_interval_s: asNum(riskObj.min_interval_s ?? r.min_interval_s, DEFAULT_RISK_CONFIG.min_interval_s),
              max_interval_s: asNum(riskObj.max_interval_s ?? r.max_interval_s, DEFAULT_RISK_CONFIG.max_interval_s),
              hourly_limit: asNum(riskObj.hourly_limit ?? r.max_per_hour, DEFAULT_RISK_CONFIG.hourly_limit),
              daily_limit: asNum(riskObj.daily_limit ?? r.max_per_day, DEFAULT_RISK_CONFIG.daily_limit),
              max_per_video: asNum(riskObj.max_per_video ?? r.max_per_video, DEFAULT_RISK_CONFIG.max_per_video),
              dry_run: asBool(riskObj.dry_run ?? r.dry_run, DEFAULT_RISK_CONFIG.dry_run),
            }
          : undefined,
      profile_hook:
        Object.keys(hookObj).length || hookStr || typeof r.city === 'string'
          ? {
              city: typeof hookObj.city === 'string' ? hookObj.city : typeof r.city === 'string' ? r.city : undefined,
              highlights: typeof hookObj.highlights === 'string' ? hookObj.highlights : undefined,
              contact_guide: typeof hookObj.contact_guide === 'string' ? hookObj.contact_guide : undefined,
              bio: typeof hookObj.bio === 'string' ? hookObj.bio : hookStr,
              pinned_comment: typeof hookObj.pinned_comment === 'string' ? hookObj.pinned_comment : undefined,
              im_welcome: typeof hookObj.im_welcome === 'string' ? hookObj.im_welcome : undefined,
            }
          : undefined,
      updated_at: typeof r.updated_at === 'number' || typeof r.updated_at === 'string' ? r.updated_at : undefined,
      created_at: typeof r.created_at === 'number' || typeof r.created_at === 'string' ? r.created_at : undefined,
    }
  })
}

function normalizeLeadStatus(raw: string): LeadStatus | string {
  const s = raw.trim().toLowerCase()
  if (s === 'captured') return 'new'
  if (s === 'draft') return 'drafted'
  return s || 'new'
}

function normalizeLeadItems(raw: unknown): LeadItem[] {
  const obj = asRecord(raw)
  const listRaw = Array.isArray(raw)
    ? raw
    : Array.isArray(obj.items)
      ? obj.items
      : Array.isArray(obj.leads)
        ? obj.leads
        : []
  return listRaw.map((entry, idx) => {
    const r = asRecord(entry)
    const matched = Array.isArray(r.matched_keywords)
      ? r.matched_keywords.map((k) => String(k).trim()).filter(Boolean)
      : typeof r.matched_keyword === 'string' && r.matched_keyword
        ? [r.matched_keyword]
        : []
    const rawStatus = String(r.reply_status ?? r.status ?? 'captured')
    const status = normalizeLeadStatus(rawStatus)
    const draft = typeof r.draft_reply === 'string' ? r.draft_reply : typeof r.reply_text === 'string' ? r.reply_text : ''
    const publishedReply =
      typeof r.published_reply === 'string'
        ? r.published_reply
        : status === 'replied' && draft
          ? draft
          : undefined
    return {
      id: String(r.id ?? r.lead_id ?? `lead_${idx}`),
      campaign_id: typeof r.campaign_id === 'string' ? r.campaign_id : undefined,
      account_id: typeof r.account_id === 'string' ? r.account_id : undefined,
      source_type: typeof r.source_type === 'string' ? r.source_type : typeof r.source === 'string' ? r.source : 'video_search',
      source: typeof r.source === 'string' ? r.source : undefined,
      aweme_id: typeof r.aweme_id === 'string' ? r.aweme_id : undefined,
      aweme_desc: typeof r.aweme_desc === 'string' ? r.aweme_desc : typeof r.video_title === 'string' ? r.video_title : undefined,
      video_title: typeof r.video_title === 'string' ? r.video_title : undefined,
      room_id: typeof r.room_id === 'string' ? r.room_id : undefined,
      room_title: typeof r.room_title === 'string' ? r.room_title : undefined,
      comment_id: typeof r.comment_id === 'string' ? r.comment_id : typeof r.cid === 'string' ? r.cid : undefined,
      cid: typeof r.cid === 'string' ? r.cid : undefined,
      author_uid:
        typeof r.peer_uid === 'string'
          ? r.peer_uid
          : typeof r.author_uid === 'string'
            ? r.author_uid
            : typeof r.user_id === 'string'
              ? r.user_id
              : undefined,
      sec_uid:
        typeof r.peer_sec_uid === 'string'
          ? r.peer_sec_uid
          : typeof r.sec_uid === 'string'
            ? r.sec_uid
            : undefined,
      author_name:
        typeof r.peer_nickname === 'string'
          ? r.peer_nickname
          : typeof r.author_name === 'string'
            ? r.author_name
            : typeof r.nickname === 'string'
              ? r.nickname
              : undefined,
      nickname: typeof r.nickname === 'string' ? r.nickname : undefined,
      content: typeof r.comment_text === 'string' ? r.comment_text : typeof r.content === 'string' ? r.content : '',
      comment_text: typeof r.comment_text === 'string' ? r.comment_text : undefined,
      matched_keywords: matched,
      intent_score: asNum(r.score ?? r.intent_score, 60),
      status,
      draft_reply: draft,
      reply_text: typeof r.reply_text === 'string' ? r.reply_text : undefined,
      published_reply: publishedReply,
      dm_inbound: Boolean(r.dm_inbound),
      error:
        typeof r.reply_error === 'string' && r.reply_error
          ? r.reply_error
          : typeof r.error === 'string' && r.error
            ? r.error
            : undefined,
      created_at: typeof r.created_at === 'number' || typeof r.created_at === 'string' ? r.created_at : undefined,
      updated_at: typeof r.updated_at === 'number' || typeof r.updated_at === 'string' ? r.updated_at : undefined,
      replied_at: typeof r.replied_at === 'number' || typeof r.replied_at === 'string' ? r.replied_at : undefined,
    }
  })
}

async function patchOrPost<T>(path: string, body: unknown, params?: Record<string, unknown>): Promise<T> {
  try {
    return await api.patch<T>(path, body, params)
  } catch (err) {
    if (err instanceof ApiError && (err.status === 405 || err.status === 404)) {
      return await api.post<T>(path, body, params)
    }
    throw err
  }
}

function sourceLabel(item: LeadItem): { label: string; tone: Tone } {
  const s = (item.source_type || item.source || '').toLowerCase()
  if (s.includes('live') || s.includes('danmaku') || item.room_id) {
    return { label: '直播弹幕', tone: 'warn' }
  }
  return { label: '视频评论', tone: 'info' }
}

function scoreTone(score: number): Tone {
  if (score >= 80) return 'ok'
  if (score >= 60) return 'info'
  return 'neutral'
}

function scoreTier(score: number): 'high' | 'mid' | 'low' {
  if (score >= 80) return 'high'
  if (score >= 60) return 'mid'
  return 'low'
}

function copyText(text: string): void {
  if (!text) return
  void navigator.clipboard?.writeText(text)
}

export default function LeadGrowthCenter(props?: { embedded?: boolean }) {
  const embedded = Boolean(props?.embedded)
  const navigate = useNavigate()
  const { activeAccountId: accountId, activeAccount } = useAccount()
  const { isAdmin } = usePermissions()
  const scope = useMemo(() => (accountId ? { account_id: accountId } : undefined), [accountId])

  const [activeTab, setActiveTab] = useState<GrowthTab>('radar')

  // ---------------- Queries ----------------
  const presetsQ = useQuery(() => api.get<unknown>('/api/leads/presets', scope), [accountId])
  const campaignsQ = useQuery(() => api.get<unknown>('/api/leads/campaigns', scope), [accountId])
  const [selectedCampaignId, setSelectedCampaignId] = useState<string>('')
  const itemsQ = useQuery(
    () =>
      api.get<unknown>('/api/leads/items', {
        ...(scope ?? {}),
        campaign_id: selectedCampaignId || undefined,
      }),
    [accountId, selectedCampaignId],
  )
  const funnelQ = useQuery(
    () =>
      api.get<unknown>('/api/leads/funnel', {
        ...(scope ?? {}),
        campaign_id: selectedCampaignId || undefined,
      }),
    [accountId, selectedCampaignId],
  )

  const presets = useMemo(() => normalizePresets(presetsQ.data), [presetsQ.data])
  const ridePreset = useMemo(
    () =>
      presets.find((p) => (p.key ?? p.id).toLowerCase().includes('ride') || p.name.includes('网约车')) ?? presets[0],
    [presets],
  )
  const campaigns = useMemo(() => normalizeCampaigns(campaignsQ.data), [campaignsQ.data])
  const allItems = useMemo(() => normalizeLeadItems(itemsQ.data), [itemsQ.data])

  // ---------------- Form / Config State ----------------
  const [campaignName, setCampaignName] = useState<string>('网约车司机全网获客')
  const [keywordsText, setKeywordsText] = useState<string>(RIDE_HAILING_KEYWORDS.join('\n'))
  const [excludeText, setExcludeText] = useState<string>('骗子, 黑中介, 举报, 投诉电话')
  const [sourceSearchComments, setSourceSearchComments] = useState<boolean>(true)
  const [sourceVideoComments, setSourceVideoComments] = useState<boolean>(true)
  const [sourceLiveDanmaku, setSourceLiveDanmaku] = useState<boolean>(false)
  const [targetAwemesText, setTargetAwemesText] = useState<string>('')
  const [targetRoomsText, setTargetRoomsText] = useState<string>('')
  const [persona, setPersona] = useState<string>(RIDE_HAILING_FALLBACK_PRESET.persona ?? '')
  const [showAllKwChips, setShowAllKwChips] = useState<boolean>(false)

  // Risk & rate-limit config
  const [riskConfig, setRiskConfig] = useState<RiskConfig>(DEFAULT_RISK_CONFIG)
  const [minIntervalInput, setMinIntervalInput] = useState<string>(String(DEFAULT_RISK_CONFIG.min_interval_s))
  const [maxIntervalInput, setMaxIntervalInput] = useState<string>(String(DEFAULT_RISK_CONFIG.max_interval_s))
  const [hourlyLimitInput, setHourlyLimitInput] = useState<string>(String(DEFAULT_RISK_CONFIG.hourly_limit))
  const [dailyLimitInput, setDailyLimitInput] = useState<string>(String(DEFAULT_RISK_CONFIG.daily_limit))
  const [maxPerVideoInput, setMaxPerVideoInput] = useState<string>(String(DEFAULT_RISK_CONFIG.max_per_video))

  // Profile hook & IM persona sync state
  const [hookCity, setHookCity] = useState<string>(RIDE_HAILING_FALLBACK_PRESET.profile_hook?.city ?? '')
  const [hookHighlights, setHookHighlights] = useState<string>(
    RIDE_HAILING_FALLBACK_PRESET.profile_hook?.highlights ?? '',
  )
  const [hookContactGuide, setHookContactGuide] = useState<string>(
    RIDE_HAILING_FALLBACK_PRESET.profile_hook?.contact_guide ?? '',
  )
  const [hookBio, setHookBio] = useState<string>(RIDE_HAILING_FALLBACK_PRESET.profile_hook?.bio ?? '')
  const [hookPinnedComment, setHookPinnedComment] = useState<string>(
    RIDE_HAILING_FALLBACK_PRESET.profile_hook?.pinned_comment ?? '',
  )
  const [hookImWelcome, setHookImWelcome] = useState<string>(
    RIDE_HAILING_FALLBACK_PRESET.profile_hook?.im_welcome ?? '',
  )
  const [imPersonaText, setImPersonaText] = useState<string>(RIDE_HAILING_FALLBACK_PRESET.im_persona ?? '')

  // Lead filter & inline editing state
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all')
  const [searchQuery, setSearchQuery] = useState<string>('')
  const [selectedLeadIds, setSelectedLeadIds] = useState<Record<string, boolean>>({})
  const [draftEdits, setDraftEdits] = useState<Record<string, string>>({})

  // Modals & transient feedback
  const [newModalOpen, setNewModalOpen] = useState<boolean>(false)
  const [newModalName, setNewModalName] = useState<string>('')
  const [previewModal, setPreviewModal] = useState<{ open: boolean; title: string; items: PublishResp['results']; summary: string }>({
    open: false,
    title: '',
    items: [],
    summary: '',
  })
  const [notice, setNotice] = useState<{ tone: Tone; text: string } | null>(null)
  const [planBusy, setPlanBusy] = useState<boolean>(false)

  // Auto-select first campaign when loaded
  useEffect(() => {
    if (!campaigns.length) {
      setSelectedCampaignId('')
      return
    }
    if (!selectedCampaignId || !campaigns.some((c) => c.id === selectedCampaignId)) {
      setSelectedCampaignId(campaigns[0].id)
    }
  }, [campaigns, selectedCampaignId])

  const activeCampaign = useMemo(
    () => campaigns.find((c) => c.id === selectedCampaignId) ?? null,
    [campaigns, selectedCampaignId],
  )

  // Populate editor fields when switching selected campaign
  useEffect(() => {
    if (!activeCampaign) return
    setCampaignName(activeCampaign.name)
    if (activeCampaign.keywords.length) {
      setKeywordsText(activeCampaign.keywords.join('\n'))
    }
    if (activeCampaign.exclude_keywords) {
      setExcludeText(activeCampaign.exclude_keywords.join(', '))
    }
    const srcs = activeCampaign.sources ?? ['video_search', 'video_targets']
    setSourceSearchComments(srcs.includes('video_search') || srcs.includes('search_comments') || srcs.includes('search'))
    setSourceVideoComments(srcs.includes('video_targets') || srcs.includes('video_comments') || srcs.includes('aweme'))
    setSourceLiveDanmaku(srcs.includes('live_danmaku') || srcs.includes('live'))
    setTargetAwemesText((activeCampaign.target_awemes ?? []).join('\n'))
    setTargetRoomsText((activeCampaign.target_rooms ?? []).join('\n'))
    if (activeCampaign.persona) setPersona(activeCampaign.persona)

    if (activeCampaign.risk_config) {
      const nextRisk: RiskConfig = {
        min_interval_s: activeCampaign.risk_config.min_interval_s ?? DEFAULT_RISK_CONFIG.min_interval_s,
        max_interval_s: activeCampaign.risk_config.max_interval_s ?? DEFAULT_RISK_CONFIG.max_interval_s,
        hourly_limit: activeCampaign.risk_config.hourly_limit ?? DEFAULT_RISK_CONFIG.hourly_limit,
        daily_limit: activeCampaign.risk_config.daily_limit ?? DEFAULT_RISK_CONFIG.daily_limit,
        max_per_video: activeCampaign.risk_config.max_per_video ?? DEFAULT_RISK_CONFIG.max_per_video,
        dry_run: activeCampaign.risk_config.dry_run ?? DEFAULT_RISK_CONFIG.dry_run,
      }
      setRiskConfig(nextRisk)
      setMinIntervalInput(String(nextRisk.min_interval_s))
      setMaxIntervalInput(String(nextRisk.max_interval_s))
      setHourlyLimitInput(String(nextRisk.hourly_limit))
      setDailyLimitInput(String(nextRisk.daily_limit))
      setMaxPerVideoInput(String(nextRisk.max_per_video))
    }

    if (activeCampaign.profile_hook) {
      if (activeCampaign.profile_hook.city) setHookCity(activeCampaign.profile_hook.city)
      if (activeCampaign.profile_hook.highlights) setHookHighlights(activeCampaign.profile_hook.highlights)
      if (activeCampaign.profile_hook.contact_guide) setHookContactGuide(activeCampaign.profile_hook.contact_guide)
      if (activeCampaign.profile_hook.bio) setHookBio(activeCampaign.profile_hook.bio)
      if (activeCampaign.profile_hook.pinned_comment) setHookPinnedComment(activeCampaign.profile_hook.pinned_comment)
      if (activeCampaign.profile_hook.im_welcome) setHookImWelcome(activeCampaign.profile_hook.im_welcome)
    }
  }, [activeCampaign])

  const keywordsList = useMemo(() => splitTokens(keywordsText), [keywordsText])
  const excludeList = useMemo(() => splitTokens(excludeText), [excludeText])
  const targetAwemesList = useMemo(() => splitTokens(targetAwemesText), [targetAwemesText])
  const targetRoomsList = useMemo(() => splitTokens(targetRoomsText), [targetRoomsText])

  const selectedSources = useMemo(() => {
    const arr: string[] = []
    if (sourceSearchComments) arr.push('video_search')
    if (sourceVideoComments) arr.push('video_targets')
    if (sourceLiveDanmaku) arr.push('live_danmaku')
    return arr
  }, [sourceSearchComments, sourceVideoComments, sourceLiveDanmaku])

  const syncRiskFromInputs = useCallback((): RiskConfig => {
    const minI = parseIntInput(minIntervalInput, riskConfig.min_interval_s, 5)
    const maxI = Math.max(minI, parseIntInput(maxIntervalInput, riskConfig.max_interval_s, 10))
    const hourly = parseIntInput(hourlyLimitInput, riskConfig.hourly_limit, 1)
    const daily = Math.max(hourly, parseIntInput(dailyLimitInput, riskConfig.daily_limit, 1))
    const perVideo = parseIntInput(maxPerVideoInput, riskConfig.max_per_video, 1)
    const next: RiskConfig = {
      min_interval_s: minI,
      max_interval_s: maxI,
      hourly_limit: hourly,
      daily_limit: daily,
      max_per_video: perVideo,
      dry_run: riskConfig.dry_run,
    }
    setRiskConfig(next)
    return next
  }, [minIntervalInput, maxIntervalInput, hourlyLimitInput, dailyLimitInput, maxPerVideoInput, riskConfig.dry_run, riskConfig.min_interval_s, riskConfig.max_interval_s, riskConfig.hourly_limit, riskConfig.daily_limit, riskConfig.max_per_video])

  // ---------------- Derived Quota, Gates & Funnel Stats ----------------
  const funnelRaw = asRecord(funnelQ.data)
  const itemsRaw = asRecord(itemsQ.data)
  const campaignsRaw = asRecord(campaignsQ.data)

  const riskObj = asRecord(funnelRaw.risk ?? itemsRaw.risk ?? campaignsRaw.risk)
  const riskUsage = asRecord(riskObj.usage)
  const riskGates = asRecord(riskObj.safety_gates)

  const quota: QuotaSummary = useMemo(() => {
    const qObj = asRecord(funnelRaw.quota ?? itemsRaw.quota ?? campaignsRaw.quota ?? riskUsage)
    return {
      hourly_used: asNum(qObj.hourly_used ?? qObj.hour_used, 0),
      hourly_limit: asNum(qObj.hourly_limit ?? qObj.max_per_hour ?? qObj.hour_limit, riskConfig.hourly_limit),
      daily_used: asNum(qObj.daily_used ?? qObj.day_used, 0),
      daily_limit: asNum(qObj.daily_limit ?? qObj.max_per_day ?? qObj.day_limit, riskConfig.daily_limit),
    }
  }, [funnelRaw, itemsRaw, campaignsRaw, riskUsage, riskConfig.hourly_limit, riskConfig.daily_limit])

  const gates: GateSummary = useMemo(() => {
    const gObj = asRecord(funnelRaw.gates ?? itemsRaw.gates ?? campaignsRaw.gates)
    const capObj = asRecord(funnelRaw.capabilities ?? itemsRaw.capabilities ?? campaignsRaw.capabilities)
    return {
      allow_write: asBool(
        riskGates.security_allow_write ?? gObj.allow_write ?? gObj['security.allow_write'],
        false,
      ),
      dry_run: riskConfig.dry_run,
      comment_publish_ready: asBool(
        riskObj.comment_publish_ready ?? capObj.comment_publish ?? gObj.comment_publish_ready,
        true,
      ),
      comment_digg_supported: asBool(
        riskObj.comment_digg_supported ?? capObj.comment_digg ?? gObj.comment_digg_supported,
        false,
      ),
      comment_digg_note:
        typeof riskObj.comment_digg_explanation === 'string'
          ? riskObj.comment_digg_explanation
          : typeof capObj.comment_digg_note === 'string'
            ? capObj.comment_digg_note
            : 'PC Web 协议栈未开放点赞接口且高风控易触发影子降权，已自动禁用机械刷赞',
    }
  }, [funnelRaw, itemsRaw, campaignsRaw, riskObj, riskGates, riskConfig.dry_run])

  const stats = useMemo(() => {
    const total = allItems.length
    const highIntent = allItems.filter((it) => (it.intent_score ?? 0) >= 75).length
    const replied = allItems.filter((it) => ['replied', 'dm_inbound', 'converted'].includes(it.status)).length
    const dmInbound = allItems.filter((it) => it.status === 'dm_inbound' || it.status === 'converted' || it.dm_inbound).length
    const converted = allItems.filter((it) => it.status === 'converted').length
    const counts: Record<StatusFilter, number> = {
      all: total,
      new: allItems.filter((it) => it.status === 'new').length,
      drafted: allItems.filter((it) => it.status === 'drafted').length,
      replied: allItems.filter((it) => it.status === 'replied').length,
      dm_inbound: allItems.filter((it) => it.status === 'dm_inbound').length,
      converted: converted,
    }
    return { total, highIntent, replied, dmInbound, converted, counts }
  }, [allItems])

  const funnelStages: FunnelStage[] = useMemo(() => {
    const rawStages = Array.isArray(funnelRaw.stages) ? funnelRaw.stages : []
    if (rawStages.length) {
      return rawStages.map((s, idx) => {
        const r = asRecord(s)
        return {
          key: String(r.key ?? `stage_${idx}`),
          label: String(r.label ?? r.name ?? `阶段 ${idx + 1}`),
          count: asNum(r.count ?? r.value, 0),
          rate: typeof r.rate === 'number' ? r.rate : undefined,
          hint: typeof r.hint === 'string' ? r.hint : undefined,
        }
      })
    }
    const base = Math.max(1, stats.total)
    const draftedOrMore = allItems.filter((it) => it.status !== 'new' && it.status !== 'skipped').length
    return [
      { key: 'discovered', label: '雷达捕获线索', count: stats.total, rate: 100, hint: '评论与弹幕命中行业词库' },
      {
        key: 'drafted',
        label: 'AI 拟人生成草稿',
        count: draftedOrMore,
        rate: Math.round((draftedOrMore / base) * 100),
        hint: '结合语境消除机械营销感',
      },
      {
        key: 'replied',
        label: '评论区安全触达',
        count: stats.replied,
        rate: Math.round((stats.replied / base) * 100),
        hint: '随机抖动间隔防封发送',
      },
      {
        key: 'dm_inbound',
        label: '主页钩子进私信',
        count: stats.dmInbound,
        rate: Math.round((stats.dmInbound / base) * 100),
        hint: '用户主动点击主页发私信',
      },
      {
        key: 'converted',
        label: '留资 / 已转化',
        count: stats.converted,
        rate: Math.round((stats.converted / base) * 100),
        hint: '完成加微或转入 AI 外呼',
      },
    ]
  }, [funnelRaw.stages, stats, allItems])

  const filteredItems = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    return allItems.filter((it) => {
      if (statusFilter !== 'all' && it.status !== statusFilter) return false
      if (!q) return true
      const hay = [
        it.author_name,
        it.nickname,
        it.content,
        it.comment_text,
        it.aweme_desc,
        it.video_title,
        it.room_title,
        ...(it.matched_keywords ?? []),
      ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
      return hay.includes(q)
    })
  }, [allItems, statusFilter, searchQuery])

  const funnelHighlightItems = useMemo(
    () =>
      allItems.filter(
        (it) =>
          it.status === 'dm_inbound' ||
          it.status === 'converted' ||
          it.dm_inbound ||
          (it.intent_score ?? 0) >= 75,
      ),
    [allItems],
  )

  const refreshAll = useCallback(() => {
    presetsQ.reload()
    campaignsQ.reload()
    itemsQ.reload()
    funnelQ.reload()
  }, [presetsQ, campaignsQ, itemsQ, funnelQ])

  // ---------------- Actions ----------------
  const saveCampaignAction = useAction(async (opts?: { nameOverride?: string; createNew?: boolean; riskOverride?: RiskConfig }) => {
    const risk = opts?.riskOverride ?? syncRiskFromInputs()
    const modes = selectedSources.length ? selectedSources : ['video_search', 'video_targets']
    const payload = {
      account_id: accountId || undefined,
      name: (opts?.nameOverride ?? campaignName).trim() || '网约车司机全网获客',
      industry: 'ride_hailing',
      preset_key: 'ride_hailing',
      keywords: keywordsList,
      exclude_keywords: excludeList,
      source_modes: modes,
      sources: modes,
      target_aweme_ids: targetAwemesList,
      target_awemes: targetAwemesList,
      target_rooms: targetRoomsList,
      reply_prompt: persona,
      persona,
      city: hookCity,
      profile_hook: hookBio || RIDE_HAILING_FALLBACK_PRESET.profile_hook?.bio || '',
      dry_run: risk.dry_run,
      max_per_hour: risk.hourly_limit,
      max_per_day: risk.daily_limit,
      max_per_video: risk.max_per_video,
      min_interval_s: risk.min_interval_s,
      max_interval_s: risk.max_interval_s,
      risk_config: risk,
    }

    let resp: unknown
    if (!opts?.createNew && selectedCampaignId) {
      resp = await patchOrPost<unknown>(
        `/api/leads/campaigns/${encodeURIComponent(selectedCampaignId)}`,
        payload,
        scope,
      )
    } else {
      resp = await api.post<unknown>('/api/leads/campaigns', payload, scope)
    }
    assertOk(resp, '保存获客任务失败')
    const rec = asRecord(resp)
    const campObj = asRecord(rec.campaign ?? rec)
    const newId = typeof campObj.id === 'string' ? campObj.id : typeof rec.id === 'string' ? rec.id : ''
    if (newId) setSelectedCampaignId(newId)
    campaignsQ.reload()
    setNotice({ tone: 'ok', text: opts?.createNew ? '已创建并切换至新获客任务。' : '获客任务与防封配置已保存。' })
    return { id: newId || selectedCampaignId, raw: resp }
  })

  const switchRunMode = useAction(async (nextDryRun: boolean) => {
    if (!nextDryRun && riskConfig.dry_run) {
      const ok = window.confirm(
        '确认从「测试演练模式」切换为「真实发评模式」？\n\n切换后，点击发布回复按钮将在防封限额与随机间隔内向抖音真实提交公开评论（同时仍受系统全局 allow_write 写开关保护）。',
      )
      if (!ok) return null
    }
    const nextRisk = { ...syncRiskFromInputs(), dry_run: nextDryRun }
    setRiskConfig(nextRisk)
    if (selectedCampaignId) {
      await saveCampaignAction.run({ riskOverride: nextRisk })
      funnelQ.reload()
    } else {
      setNotice({
        tone: nextDryRun ? 'info' : 'warn',
        text: nextDryRun
          ? '已切换为「🧪 测试演练模式」：所有发布操作仅做风控校验与模拟预览，不会真实向抖音发评。'
          : '已切换为「🚀 真实发评模式」：保存或扫描任务后生效，实际发评还需确保全局 allow_write 为开启状态。',
      })
    }
    return nextDryRun
  })

  const toggleGlobalAllowWrite = useAction(async (nextVal: boolean) => {
    if (nextVal) {
      const ok = window.confirm(
        '确认开启系统全局真实写入总闸（security.allow_write=true）？\n\n开启后全站关闭 dry_run 的任务将允许向抖音执行真实发评与写操作。',
      )
      if (!ok) return null
    }
    const r = await api.patch<{
      ok?: boolean
      error?: string
      results?: Array<{ ok?: boolean; error?: string }>
    }>('/api/settings', {
      patch: { 'security.allow_write': nextVal },
      confirm: true,
    })
    assertOk(r, '切换全局写保护总闸失败')
    const failedItem = (r.results ?? []).find((x) => x.ok === false)
    if (failedItem) {
      throw new ApiError(400, failedItem.error || '切换 security.allow_write 未生效')
    }
    funnelQ.reload()
    campaignsQ.reload()
    setNotice({
      tone: nextVal ? 'warn' : 'ok',
      text: nextVal
        ? '已开启全局写保护总闸 (security.allow_write=true)，关闭演练模式即可真实发评。'
        : '已重新锁定全局写保护总闸 (security.allow_write=false)，禁止一切真实发评写入。',
    })
    return nextVal
  })

  const loadPresetLibrary = useAction(async () => {
    let target = ridePreset
    try {
      const resp = await api.get<unknown>('/api/leads/presets', scope)
      const list = normalizePresets(resp)
      target =
        list.find((p) => (p.key ?? p.id).toLowerCase().includes('ride') || p.name.includes('网约车')) ?? list[0]
    } catch {
      target = ridePreset
    }
    const kws = target.keywords.length >= 30 ? target.keywords : RIDE_HAILING_KEYWORDS
    setKeywordsText(kws.join('\n'))
    if (target.exclude_keywords?.length) setExcludeText(target.exclude_keywords.join(', '))
    if (target.persona) setPersona(target.persona)
    if (target.im_persona) setImPersonaText(target.im_persona)
    if (target.profile_hook) {
      if (target.profile_hook.city) setHookCity(target.profile_hook.city)
      if (target.profile_hook.highlights) setHookHighlights(target.profile_hook.highlights)
      if (target.profile_hook.contact_guide) setHookContactGuide(target.profile_hook.contact_guide)
      if (target.profile_hook.bio) setHookBio(target.profile_hook.bio)
      if (target.profile_hook.pinned_comment) setHookPinnedComment(target.profile_hook.pinned_comment)
      if (target.profile_hook.im_welcome) setHookImWelcome(target.profile_hook.im_welcome)
    }
    setNotice({ tone: 'info', text: `已载入网约车行业精准词库（共 ${kws.length} 个招募关键词）与拟人顾问人设。` })
    return target
  })

  const scanAction = useAction(async () => {
    let cid = selectedCampaignId
    if (!cid) {
      const saved = await saveCampaignAction.run({ createNew: true })
      cid = saved?.id ?? ''
    } else {
      await saveCampaignAction.run()
    }
    if (!cid) {
      throw new ApiError(400, '未能创建或识别活动 ID，请先填写任务名称并保存。')
    }
    const modes = selectedSources.length ? selectedSources : ['video_search', 'video_targets']
    const resp = await api.post<ScanResp>(
      `/api/leads/campaigns/${encodeURIComponent(cid)}/scan`,
      {
        account_id: accountId || undefined,
        keywords: keywordsList,
        exclude_keywords: excludeList,
        source_modes: modes,
        sources: modes,
        target_aweme_ids: targetAwemesList,
        target_awemes: targetAwemesList,
        room_id: targetRoomsList[0] || undefined,
        target_rooms: targetRoomsList,
      },
      scope,
      120000,
    )
    assertOk(resp, '线索扫描失败')
    itemsQ.reload()
    funnelQ.reload()
    return resp
  })

  const draftAction = useAction(async (itemIds: string[], rewrite = false) => {
    const resp = await api.post<GenerateDraftsResp>(
      '/api/leads/generate-drafts',
      {
        account_id: accountId || undefined,
        campaign_id: selectedCampaignId || undefined,
        lead_ids: toLeadIds(itemIds),
        item_ids: itemIds,
        persona,
        rewrite,
      },
      scope,
      120000,
    )
    assertOk(resp, 'AI 生成回复草稿失败')
    if (resp.drafts) {
      setDraftEdits((prev) => ({ ...prev, ...resp.drafts }))
    }
    if (Array.isArray(resp.items)) {
      const patch: Record<string, string> = {}
      for (const it of resp.items) {
        if (it.id && (it.draft_reply || it.reply_text)) {
          patch[it.id] = it.draft_reply || it.reply_text || ''
        }
      }
      if (Object.keys(patch).length) setDraftEdits((prev) => ({ ...prev, ...patch }))
    }
    itemsQ.reload()
    funnelQ.reload()
    setNotice({ tone: 'ok', text: `已完成 ${resp.generated ?? itemIds.length} 条拟人回复草稿生成。` })
    return resp
  })

  const publishAction = useAction(async (targetItems: LeadItem[], forceDryRun?: boolean) => {
    const risk = syncRiskFromInputs()
    const dryRun = forceDryRun !== undefined ? forceDryRun : risk.dry_run
    const payloadItems = targetItems.map((it) => ({
      item: it,
      id: it.id,
      reply_text: (draftEdits[it.id] ?? it.draft_reply ?? it.reply_text ?? '').trim(),
    }))
    const validItems = payloadItems.filter((x) => x.reply_text.length > 0)
    if (!validItems.length) {
      throw new ApiError(400, '所选线索尚无回复草稿，请先点击「AI 生成回复」或手动编辑回复内容。')
    }
    for (const entry of validItems) {
      const original = (entry.item.draft_reply ?? entry.item.reply_text ?? '').trim()
      if (entry.reply_text !== original) {
        const nextStatus =
          entry.item.status === 'new' || entry.item.status === 'captured' || entry.item.status === 'drafted'
            ? 'draft'
            : entry.item.status
        await patchOrPost<unknown>(
          `/api/leads/items/${encodeURIComponent(entry.id)}/status`,
          {
            account_id: accountId || undefined,
            status: nextStatus,
            draft_reply: entry.reply_text,
          },
          scope,
        )
      }
    }
    const resp = await api.post<PublishResp>(
      '/api/leads/publish',
      {
        account_id: accountId || undefined,
        campaign_id: selectedCampaignId || undefined,
        lead_ids: toLeadIds(validItems.map((x) => x.id)),
        item_ids: validItems.map((x) => x.id),
        items: validItems.map((x) => ({ id: x.id, reply_text: x.reply_text })),
        dry_run: dryRun,
        dry_run_override: dryRun,
        confirm: !dryRun,
      },
      scope,
      120000,
    )
    assertOk(resp, dryRun ? '演练预览失败' : '安全发布失败')
    itemsQ.reload()
    funnelQ.reload()
    const sentCount = resp.published ?? resp.sent ?? 0
    const simCount = resp.dry_run_count ?? resp.simulated ?? validItems.length
    if (dryRun || resp.dry_run || (Array.isArray(resp.results) && resp.results.length > 0)) {
      setPreviewModal({
        open: true,
        title: dryRun || resp.dry_run ? '🧪 演练预览结果（未真实发评）' : '🚀 评论回复安全发布报告',
        items:
          resp.results ??
          validItems.map((v) => ({ id: v.id, ok: true, dry_run: dryRun, reply_text: v.reply_text })),
        summary: resp.blocked_reason
          ? `安全闸门拦截：${resp.blocked_reason}`
          : dryRun || resp.dry_run
            ? `已模拟校验 ${simCount} 条回复（符合安全间隔 ${risk.min_interval_s}~${risk.max_interval_s}s，未向抖音真实提交）。`
            : `成功发布 ${sentCount} 条回复，失败 ${resp.failed ?? 0} 条，跳过 ${resp.skipped ?? 0} 条。`,
      })
    } else {
      setNotice({
        tone: resp.blocked_reason ? 'warn' : 'ok',
        text: resp.blocked_reason
          ? `安全闸门拦截：${resp.blocked_reason}`
          : `安全发布完成：成功 ${sentCount} 条，跳过 ${resp.skipped ?? 0} 条。`,
      })
    }
    return resp
  })

  const statusAction = useAction(async (itemId: string, status: LeadStatus) => {
    const resp = await patchOrPost<unknown>(
      `/api/leads/items/${encodeURIComponent(itemId)}/status`,
      { account_id: accountId || undefined, status },
      scope,
    )
    assertOk(resp, '更新线索状态失败')
    itemsQ.reload()
    funnelQ.reload()
    setNotice({ tone: 'ok', text: `线索状态已更新为 ${STATUS_META[status]?.label ?? status}。` })
    return resp
  })

  const hookAction = useAction(async () => {
    const resp = await api.post<ProfileHookResp>(
      '/api/leads/profile-hook/generate',
      {
        account_id: accountId || undefined,
        campaign_id: selectedCampaignId || undefined,
        industry: 'ride_hailing',
        city: hookCity,
        advantages: hookHighlights,
        wechat_hint: hookContactGuide,
        highlights: hookHighlights,
        contact_guide: hookContactGuide,
      },
      scope,
      60000,
    )
    assertOk(resp, '生成主页钩子失败')
    const bio = resp.profile_bio ?? resp.bio ?? resp.hook?.bio
    const pinned = resp.pinned_comment ?? resp.top_comment ?? resp.hook?.pinned_comment
    const welcome = resp.dm_greeting ?? resp.im_welcome ?? resp.welcome_message ?? resp.hook?.im_welcome
    if (bio) setHookBio(bio)
    if (pinned) setHookPinnedComment(pinned)
    if (welcome) setHookImWelcome(welcome)
    if (resp.im_persona) setImPersonaText(resp.im_persona)
    setNotice({ tone: 'ok', text: '已生成最新主页签名、置顶评论钩子与私信欢迎语。' })
    return resp
  })

  const syncImAction = useAction(async () => {
    const resp = await api.post<SyncImPersonaResp>(
      '/api/leads/sync-im-persona',
      {
        account_id: accountId || undefined,
        campaign_id: selectedCampaignId || undefined,
        persona: imPersonaText || persona,
        im_welcome: hookImWelcome,
        bio: hookBio,
        pinned_comment: hookPinnedComment,
        enable_auto_reply: true,
      },
      scope,
    )
    assertOk(resp, '同步 IM 自动回复人设失败')
    setNotice({
      tone: 'ok',
      text: resp.message || '已将行业招募人设与首句欢迎语同步至当前账号私信自动回复系统。',
    })
    return resp
  })

  const handleOneClickRideHailingPlan = async () => {
    setPlanBusy(true)
    setNotice(null)
    try {
      const preset = await loadPresetLibrary.run()
      const nextCampaignName = '网约车司机全网招募闭环'
      setCampaignName(nextCampaignName)
      setSourceSearchComments(true)
      setSourceVideoComments(true)
      const saved = await saveCampaignAction.run({
        nameOverride: nextCampaignName,
        createNew: !selectedCampaignId,
        riskOverride: {
          ...DEFAULT_RISK_CONFIG,
          ...(preset?.risk_config ?? {}),
          dry_run: true,
        },
      })
      if (saved?.id) {
        await hookAction.run()
      }
      setActiveTab('radar')
      setNotice({
        tone: 'ok',
        text: '⚡ 已一键生成网约车招募闭环方案（40个精准词库 + 拟人顾问人设 + 主页钩子 + 5道防封演练闸门），可直接点击「🔍 立即抓取线索」！',
      })
    } finally {
      setPlanBusy(false)
    }
  }

  const toggleLeadSelection = (id: string) => {
    setSelectedLeadIds((prev) => ({ ...prev, [id]: !prev[id] }))
  }

  const batchTargetLeads = useMemo(() => {
    const picked = filteredItems.filter((it) => selectedLeadIds[it.id])
    if (picked.length) return picked
    return filteredItems.filter((it) => it.status === 'new' || it.status === 'drafted').slice(0, 10)
  }, [filteredItems, selectedLeadIds])

  const scanResult = scanAction.result
  const scanTriggeredVerify = Boolean(
    scanResult?.verify_check ||
      scanResult?.nil_info === 'verify_check' ||
      scanResult?.risk_blocked ||
      (scanResult?.warnings ?? []).some((w) => /verify_check|滑块|验证码/i.test(w)),
  )

  const funnelColumns: TableColumn<LeadItem>[] = [
    {
      key: 'author',
      label: '潜在司机 / 线索用户',
      width: 150,
      shrink: true,
      render: (r) => (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
          <strong style={{ fontSize: 13 }}>{r.author_name || r.nickname || r.author_uid || '匿名用户'}</strong>
          <Badge tone={sourceLabel(r).tone}>{sourceLabel(r).label}</Badge>
        </div>
      ),
    },
    {
      key: 'intent',
      label: '意向分',
      width: 80,
      shrink: true,
      num: true,
      render: (r) => <Badge tone={scoreTone(r.intent_score ?? 60)}>{r.intent_score ?? 60} 分</Badge>,
    },
    {
      key: 'content',
      label: '原始留言 / 弹幕',
      render: (r) => (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <span className="clamp-2">{r.content || r.comment_text || '—'}</span>
          {r.matched_keywords?.length ? (
            <div className="growth-kw-chips">
              {r.matched_keywords.slice(0, 4).map((kw) => (
                <span key={kw} className="growth-kw-chip">
                  #{kw}
                </span>
              ))}
            </div>
          ) : null}
        </div>
      ),
    },
    {
      key: 'status',
      label: '漏斗阶段',
      width: 110,
      shrink: true,
      render: (r) => {
        const meta = STATUS_META[r.status] ?? { label: r.status || '未知', tone: 'neutral' as Tone }
        return <Badge tone={meta.tone}>{meta.label}</Badge>
      },
    },
    {
      key: 'updated_at',
      label: '更新时间',
      width: 100,
      shrink: true,
      render: (r) => <span className="hint">{ago(r.updated_at || r.replied_at || r.created_at)}</span>,
    },
    {
      key: 'actions',
      label: '承接操作',
      width: 210,
      shrink: true,
      render: (r) => (
        <div className="hstack" style={{ gap: 6 }}>
          <Button
            size="sm"
            kind="primary"
            onClick={() => navigate(`/interaction?tab=im${r.author_uid ? `&peer=${encodeURIComponent(r.author_uid)}` : ''}`)}
          >
            去私信对话
          </Button>
          {r.status !== 'converted' && (
            <Button size="sm" onClick={() => void statusAction.run(r.id, 'converted')} busy={statusAction.busy}>
              标为已转化
            </Button>
          )}
        </div>
      ),
    },
  ]

  const visibleKeywordsPreview = showAllKwChips ? keywordsList : keywordsList.slice(0, 14)

  const isTestMode = riskConfig.dry_run
  const isLiveReady = !riskConfig.dry_run && gates.allow_write
  const heroToneClass = isTestMode ? 'is-test' : isLiveReady ? 'is-live' : 'is-locked'

  const headerActions = (
    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
      {activeAccount ? (
        <Badge tone="info">当前账号：{activeAccount.label || activeAccount.account_id}</Badge>
      ) : (
        <Badge tone="warn">未选择抖音账号</Badge>
      )}
      <Button size="sm" onClick={refreshAll} busy={itemsQ.loading || campaignsQ.loading}>
        🔄 刷新数据
      </Button>
      <Button size="sm" kind="primary" onClick={() => void handleOneClickRideHailingPlan()} busy={planBusy}>
        ⚡ 一键生成网约车招募方案
      </Button>
    </div>
  )

  const innerContent = (
      <Stack>
        {embedded && (
          <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
            <div className="hstack" style={{ gap: 8 }}>
              <Badge tone="info">官方插件 · lead.growth.radar</Badge>
              <span className="hint">可随时切换测试演练与真实发评模式</span>
            </div>
            {headerActions}
          </div>
        )}

        {/* 显眼顶部切换栏：测试演练 vs 真实操作 */}
        <div className={`mode-switch-hero ${heroToneClass}`} role="region" aria-label="测试与真实操作模式切换">
          <div className="mode-switch-info">
            <div className="mode-switch-title-row">
              <span className="mode-switch-title">
                {isTestMode
                  ? '🧪 当前处于：测试演练模式（不会向抖音真实发评）'
                  : isLiveReady
                    ? '🚀 当前处于：真实操作模式（allow_write=ON · 会向抖音真实发评）'
                    : '🔒 已切到真实发评，但系统写保护总闸 allow_write 尚未开启'}
              </span>
              <Badge tone={isTestMode ? 'warn' : isLiveReady ? 'bad' : 'warn'}>
                {isTestMode ? 'DRY_RUN=ON · 安全测试' : isLiveReady ? 'LIVE · 实发就绪' : 'WRITE_LOCKED · 待开总闸'}
              </Badge>
            </div>
            <div className="mode-switch-desc">
              {isTestMode
                ? '抓取线索与 AI 生成草稿均为真实检索分析；点击发布时仅模拟校验 5 道防封规则与流控间隔，不会向抖音提交公开评论。'
                : isLiveReady
                  ? `发布按钮将在随机间隔（${riskConfig.min_interval_s}~${riskConfig.max_interval_s}s）及小时/日安全配额内真实提交抖音公开评论。`
                  : '当前活动已关闭演练保护，但后端全局安全总闸 security.allow_write=false 仍在拦截真实写入；开启总闸后方可真实发评。'}
            </div>
          </div>

          <div className="mode-switch-controls">
            <div className="mode-pill-switch" role="group" aria-label="运行模式切换开关">
              <button
                type="button"
                className={'mode-pill-btn' + (isTestMode ? ' active-test' : '')}
                disabled={switchRunMode.busy || saveCampaignAction.busy}
                onClick={() => {
                  if (!isTestMode) void switchRunMode.run(true)
                }}
              >
                🧪 测试演练模式 (安全试跑)
              </button>
              <button
                type="button"
                className={'mode-pill-btn' + (!isTestMode ? ' active-live' : '')}
                disabled={switchRunMode.busy || saveCampaignAction.busy}
                onClick={() => {
                  if (isTestMode) void switchRunMode.run(false)
                }}
              >
                🚀 真实发评模式 (公开提交)
              </button>
            </div>

            <div className="mode-gate-row">
              <Badge tone={gates.allow_write ? 'ok' : 'neutral'}>
                全局写总闸 allow_write: {gates.allow_write ? '已开启 🟢' : '已锁定 🔒'}
              </Badge>
              {isAdmin ? (
                <Button
                  size="sm"
                  kind={gates.allow_write ? 'ghost' : 'primary'}
                  busy={toggleGlobalAllowWrite.busy}
                  onClick={() => void toggleGlobalAllowWrite.run(!gates.allow_write)}
                >
                  {gates.allow_write ? '🔒 锁定全局写总闸' : '🔓 一键开启全局 allow_write'}
                </Button>
              ) : (
                <span className="hint">全局 allow_write 需由管理员在「系统设置」开启</span>
              )}
            </div>
          </div>
        </div>

        {!accountId && (
          <div className="growth-risk-box warn">
            <div className="hstack" style={{ justifyContent: 'space-between' }}>
              <span className="growth-risk-title">⚠️ 请先在右上角选择托管抖音账号，或在「账号中心」扫码登录后再执行真实抓取与回复。</span>
              <Button size="sm" onClick={() => navigate('/accounts')}>
                前往账号中心
              </Button>
            </div>
          </div>
        )}

        {notice && (
          <div
            className="card"
            style={{
              padding: '10px 14px',
              borderColor:
                notice.tone === 'ok'
                  ? 'var(--ok-line)'
                  : notice.tone === 'warn'
                    ? 'var(--warn-line)'
                    : 'var(--info-line)',
              background:
                notice.tone === 'ok'
                  ? 'var(--ok-bg)'
                  : notice.tone === 'warn'
                    ? 'var(--warn-bg)'
                    : 'var(--info-bg)',
            }}
          >
            <div className="hstack" style={{ justifyContent: 'space-between' }}>
              <span style={{ fontSize: 13, fontWeight: 500 }}>{notice.text}</span>
              <Button size="sm" kind="ghost" onClick={() => setNotice(null)}>
                关闭
              </Button>
            </div>
          </div>
        )}

        <ErrorBox
          error={
            campaignsQ.error ||
            itemsQ.error ||
            saveCampaignAction.error ||
            switchRunMode.error ||
            toggleGlobalAllowWrite.error ||
            scanAction.error ||
            draftAction.error ||
            publishAction.error ||
            statusAction.error ||
            hookAction.error ||
            syncImAction.error
          }
        />

        {/* 顶部 5 项核心指标 KPI */}
        <StatRow min={150}>
          <StatTile label="线索池总数" value={fmtNum(stats.total)} hint="关键词扫描评论与弹幕入库" />
          <StatTile label="高意向线索" value={fmtNum(stats.highIntent)} hint="AI 意向评分 ≥ 75 分" />
          <StatTile label="已回复触达" value={fmtNum(stats.replied)} hint="评论区拟人化安全触达" />
          <StatTile
            label="已引流进私信"
            value={fmtNum(stats.dmInbound)}
            hint={`含已转化留资 ${fmtNum(stats.converted)} 人`}
          />
          <StatTile
            label="本小时·今日安全配额"
            value={`${quota.hourly_used}/${quota.hourly_limit} · ${quota.daily_used}/${quota.daily_limit}`}
            hint={`今日剩余安全余量 ${Math.max(0, quota.daily_limit - quota.daily_used)} 条`}
          />
        </StatRow>

        {/* 3 大工作区切换栏 */}
        <div className="studio-tabs-bar" style={{ width: '100%', justifyContent: 'space-between', padding: '6px 12px' }}>
          <div className="hstack" style={{ gap: 6 }}>
            <button
              type="button"
              className={'studio-tab' + (activeTab === 'radar' ? ' on' : '')}
              onClick={() => setActiveTab('radar')}
            >
              <span>📡 线索雷达与拟人互动</span>
            </button>
            <button
              type="button"
              className={'studio-tab' + (activeTab === 'hooks' ? ' on' : '')}
              onClick={() => setActiveTab('hooks')}
            >
              <span>🧲 主页钩子与防封策略</span>
            </button>
            <button
              type="button"
              className={'studio-tab' + (activeTab === 'funnel' ? ' on' : '')}
              onClick={() => setActiveTab('funnel')}
            >
              <span>🔄 私信承接转化漏斗</span>
            </button>
          </div>

          <div className="hstack" style={{ gap: 8 }}>
            <Badge tone={gates.dry_run ? 'warn' : gates.allow_write ? 'ok' : 'bad'}>
              {gates.dry_run
                ? '🧪 dry_run=true (演练模式)'
                : gates.allow_write
                  ? '🟢 allow_write=true (实发就绪)'
                  : '🔒 allow_write=false (写锁保护)'}
            </Badge>
            <Button size="sm" kind="ghost" onClick={() => navigate('/plugins/ai.outbound.bot')}>
              📞 转入 AI 外呼中心 →
            </Button>
          </div>
        </div>

        {/* ============================================================ TAB 1: 线索雷达与拟人互动 ============================================================ */}
        {activeTab === 'radar' && (
          <div className="growth-split">
            {/* 左侧 360px 活动/词库/风控配置栏 */}
            <div className="growth-rail">
              <Card
                title="🎯 获客任务与关键词词库"
                subtitle="支持批量输入数十个行业热词进行多源雷达检索"
                actions={
                  <Button size="sm" onClick={() => void loadPresetLibrary.run()} busy={loadPresetLibrary.busy}>
                    载入网约车 35+ 行业词库
                  </Button>
                }
              >
                <Stack gap={10}>
                  <div className="field">
                    <span className="field-lb">当前获客任务</span>
                    <div className="hstack" style={{ gap: 6, flexWrap: 'nowrap' }}>
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <Select
                          value={selectedCampaignId}
                          onChange={setSelectedCampaignId}
                          options={
                            campaigns.length
                              ? campaigns.map((c) => ({ value: c.id, label: c.name }))
                              : [{ value: '', label: '暂无已保存任务（将自动新建）' }]
                          }
                        />
                      </div>
                      <Button
                        size="sm"
                        onClick={() => {
                          setNewModalName(campaignName || '网约车司机获客任务')
                          setNewModalOpen(true)
                        }}
                      >
                        新建
                      </Button>
                      <Button
                        size="sm"
                        kind="primary"
                        onClick={() => void saveCampaignAction.run()}
                        busy={saveCampaignAction.busy}
                      >
                        保存任务
                      </Button>
                    </div>
                  </div>

                  <div className="field">
                    <span className="field-lb">任务名称</span>
                    <Input value={campaignName} onChange={setCampaignName} placeholder="例如：成都网约车司机招募" />
                  </div>

                  <div className="field">
                    <div className="hstack" style={{ justifyContent: 'space-between' }}>
                      <span className="field-lb">检索关键词（逗号或换行批量输入）</span>
                      <Badge tone={keywordsList.length >= 35 ? 'ok' : 'info'}>
                        已录入 {keywordsList.length} 个词
                      </Badge>
                    </div>
                    <Textarea
                      rows={5}
                      value={keywordsText}
                      onChange={setKeywordsText}
                      placeholder="跑滴滴, 网约车司机, 租车跑网约车, 带车加盟, 流水多少..."
                    />
                    {keywordsList.length > 0 && (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 4 }}>
                        <div className="growth-kw-chips">
                          {visibleKeywordsPreview.map((kw) => (
                            <span key={kw} className="growth-kw-chip">
                              {kw}
                            </span>
                          ))}
                        </div>
                        {keywordsList.length > 14 && (
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            style={{ alignSelf: 'flex-start' }}
                            onClick={() => setShowAllKwChips((v) => !v)}
                          >
                            {showAllKwChips ? '收起关键词标签' : `展开全部 ${keywordsList.length} 个词`}
                          </button>
                        )}
                      </div>
                    )}
                  </div>

                  <div className="field">
                    <span className="field-lb">排除负向词（命中则自动跳过）</span>
                    <Input
                      value={excludeText}
                      onChange={setExcludeText}
                      placeholder="骗子, 黑中介, 举报, 投诉电话"
                    />
                  </div>

                  <div className="field">
                    <span className="field-lb">抓取渠道复选</span>
                    <div className="stack-sm">
                      <label className="hstack" style={{ cursor: 'pointer', fontSize: 13 }}>
                        <input
                          type="checkbox"
                          checked={sourceSearchComments}
                          onChange={(e) => setSourceSearchComments(e.target.checked)}
                        />
                        <span>关键词搜视频评论</span>
                      </label>
                      <label className="hstack" style={{ cursor: 'pointer', fontSize: 13 }}>
                        <input
                          type="checkbox"
                          checked={sourceVideoComments}
                          onChange={(e) => setSourceVideoComments(e.target.checked)}
                        />
                        <span>指定视频链接</span>
                      </label>
                      <label className="hstack" style={{ cursor: 'pointer', fontSize: 13 }}>
                        <input
                          type="checkbox"
                          checked={sourceLiveDanmaku}
                          onChange={(e) => setSourceLiveDanmaku(e.target.checked)}
                        />
                        <span>直播间实时弹幕</span>
                      </label>
                    </div>
                  </div>

                  {sourceVideoComments && (
                    <div className="field">
                      <span className="field-lb">指定视频链接 / aweme_id（可选，一行一个）</span>
                      <Textarea
                        rows={2}
                        value={targetAwemesText}
                        onChange={setTargetAwemesText}
                        placeholder="https://v.douyin.com/... 或 19 位 aweme_id"
                      />
                    </div>
                  )}

                  {sourceLiveDanmaku && (
                    <div className="field">
                      <span className="field-lb">指定直播间 room_id（可选，一行一个）</span>
                      <Textarea
                        rows={2}
                        value={targetRoomsText}
                        onChange={setTargetRoomsText}
                        placeholder="输入正在采集或监听的直播间 room_id"
                      />
                    </div>
                  )}

                  <Button
                    kind="primary"
                    onClick={() => void scanAction.run()}
                    busy={scanAction.busy}
                    disabled={!keywordsList.length && !targetAwemesList.length && !targetRoomsList.length}
                  >
                    {scanAction.busy ? '⏳ 正在全网雷达抓取线索...' : '🔍 立即抓取线索'}
                  </Button>

                  {scanResult && (
                    <div
                      className="card"
                      style={{
                        padding: '10px 12px',
                        background: scanTriggeredVerify ? 'var(--warn-bg)' : 'var(--ok-bg)',
                        borderColor: scanTriggeredVerify ? 'var(--warn-line)' : 'var(--ok-line)',
                        fontSize: 12.5,
                      }}
                    >
                      <div style={{ fontWeight: 600, marginBottom: 4 }}>
                        {scanTriggeredVerify ? '⚠️ 触发抖音风控安全验证 (verify_check)' : '✅ 线索抓取完成'}
                      </div>
                      <div>
                        扫描视频 {scanResult.scanned_videos ?? 0} 个 · 扫描评论 {scanResult.scanned_comments ?? 0} 条
                        {scanResult.scanned_danmaku ? ` · 扫描弹幕 ${scanResult.scanned_danmaku} 条` : ''} · 新增线索{' '}
                        <strong>
                          {scanResult.inserted ?? scanResult.new_leads ?? scanResult.matched ?? scanResult.matched_leads ?? 0}
                        </strong>{' '}
                        条
                        {(scanResult.duplicates ?? scanResult.dedup_skipped)
                          ? ` · 去重跳过 ${scanResult.duplicates ?? scanResult.dedup_skipped} 条`
                          : ''}
                      </div>
                      {scanTriggeredVerify && (
                        <div style={{ marginTop: 6, color: 'var(--warn)', lineHeight: 1.5 }}>
                          <div>
                            {scanResult.hint ||
                              scanResult.message ||
                              '抖音对关键词搜索接口触发滑块/验证码拦截（verify_check）。建议：前往「账号中心」用交互式登录过一次验证，或改用「指定视频链接 / 直播间实时弹幕」源抓取。'}
                          </div>
                          <div style={{ marginTop: 6 }}>
                            <Button size="sm" onClick={() => navigate('/accounts')}>
                              前往账号中心完成安全验证 →
                            </Button>
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                </Stack>
              </Card>

              {/* 🛡️ 防封风控透明评估卡 */}
              <Card title="🛡️ 防封风控透明评估卡" subtitle="能力边界实测口径与安全余量监控">
                <div className="growth-risk-box warn">
                  <div className="growth-risk-title" style={{ justifyContent: 'space-between', width: '100%' }}>
                    <span>comment_publish (评论回复)</span>
                    <Badge tone={gates.comment_publish_ready ? 'ok' : 'warn'}>
                      {gates.comment_publish_ready ? '已通 ✅' : '待校准 ⚠️'}
                    </Badge>
                  </div>
                  <div className="growth-risk-title" style={{ justifyContent: 'space-between', width: '100%' }}>
                    <span>comment/digg (评论点赞)</span>
                    <Badge tone="warn">PC Web 未开放高风控 ⚠️</Badge>
                  </div>
                  <p className="growth-risk-body" style={{ margin: 0 }}>
                    {gates.comment_digg_note}。建议改用
                    <strong>「低频高价值拟人回复 + 主页钩子 + 私信承接」</strong>
                    组合转化，避免高频机械点赞触发封号或影子降权。
                  </p>
                  <div className="growth-risk-body" style={{ borderTop: '1px dashed var(--line)', paddingTop: 8 }}>
                    <div>
                      • 随机抖动间隔：
                      <strong>
                        {riskConfig.min_interval_s}s ~ {riskConfig.max_interval_s}s
                      </strong>
                    </div>
                    <div>
                      • 本小时安全余量：
                      <strong>
                        {Math.max(0, quota.hourly_limit - quota.hourly_used)} / {quota.hourly_limit} 条
                      </strong>
                    </div>
                    <div>
                      • 今日安全余量：
                      <strong>
                        {Math.max(0, quota.daily_limit - quota.daily_used)} / {quota.daily_limit} 条
                      </strong>
                    </div>
                    <div>
                      • 单视频防刷上限：<strong>{riskConfig.max_per_video} 条</strong>
                    </div>
                  </div>
                </div>
              </Card>
            </div>

            {/* 右侧工作区：筛选工具栏 + 高可读线索卡片列表 */}
            <div className="growth-main">
              <Card
                title={`📋 线索队列与拟人 AI 互动 (${filteredItems.length})`}
                subtitle="先用 AI 拟人生成草稿并人工微调，再在安全流控下演练或发布回复"
              >
                <Stack gap={12}>
                  {/* 筛选与批量操作栏 */}
                  <div className="growth-filter-bar">
                    <div className="hstack" style={{ gap: 6, flex: '1 1 360px' }}>
                      {FILTER_TABS.map((tab) => {
                        const active = statusFilter === tab.key
                        return (
                          <button
                            key={tab.key}
                            type="button"
                            className={'btn btn-sm ' + (active ? 'btn-primary' : 'btn-default')}
                            onClick={() => setStatusFilter(tab.key)}
                          >
                            {tab.label} ({stats.counts[tab.key]})
                          </button>
                        )
                      })}
                    </div>

                    <div className="hstack" style={{ gap: 8, flex: '1 1 280px', justifyContent: 'flex-end' }}>
                      <div style={{ minWidth: 200, flex: '1 1 200px', maxWidth: 280 }}>
                        <Input
                          value={searchQuery}
                          onChange={setSearchQuery}
                          placeholder="搜索昵称 / 留言 / 命中词 / 视频..."
                        />
                      </div>
                      <Button
                        size="sm"
                        onClick={() => void draftAction.run(batchTargetLeads.map((x) => x.id), false)}
                        busy={draftAction.busy}
                        disabled={!batchTargetLeads.length}
                      >
                        ✨ AI 批量生成回复
                      </Button>
                      <Button
                        size="sm"
                        kind="primary"
                        onClick={() => void publishAction.run(batchTargetLeads)}
                        busy={publishAction.busy}
                        disabled={!batchTargetLeads.length}
                      >
                        {riskConfig.dry_run ? '🧪 演练预览批量回复' : '🚀 安全发布批量回复'}
                      </Button>
                    </div>
                  </div>

                  {/* 闸门透明状态条 */}
                  <div
                    className="hstack"
                    style={{
                      padding: '8px 12px',
                      borderRadius: 8,
                      background: 'var(--bg3)',
                      border: '1px solid var(--line)',
                      justifyContent: 'space-between',
                      fontSize: 12,
                    }}
                  >
                    <span>
                      当前发布闸门：
                      <strong>
                        {riskConfig.dry_run
                          ? '演练模式 (dry_run=true · 仅校验不真发)'
                          : gates.allow_write
                            ? '实发就绪 (dry_run=false + allow_write=true)'
                            : '写操作受保护锁定 (dry_run=false 但后端 security.allow_write=false)'}
                      </strong>
                    </span>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={() => setActiveTab('hooks')}
                    >
                      调整五道防封参数 →
                    </button>
                  </div>

                  {/* 线索卡片列表 */}
                  {filteredItems.length === 0 ? (
                    <Empty
                      label="当前筛选条件下暂无线索"
                      hint="可在左侧载入「网约车 35+ 行业词库」或填写目标视频链接后点击「🔍 立即抓取线索」"
                    />
                  ) : (
                    <Stack gap={12}>
                      {filteredItems.map((item) => {
                        const src = sourceLabel(item)
                        const stMeta = STATUS_META[item.status] ?? {
                          label: item.status || '未知',
                          tone: 'neutral' as Tone,
                        }
                        const score = item.intent_score ?? 60
                        const draftVal = draftEdits[item.id] ?? item.draft_reply ?? item.reply_text ?? ''
                        const checked = !!selectedLeadIds[item.id]
                        const displayName = item.author_name || item.nickname || item.author_uid || '抖音用户'
                        const videoTitle = item.aweme_desc || item.video_title || item.room_title || item.aweme_id || '公开内容线索'

                        return (
                          <div key={item.id} className="growth-lead-card">
                            <div className="growth-lead-hd">
                              <div className="growth-lead-meta">
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={() => toggleLeadSelection(item.id)}
                                  aria-label={`选择线索 ${displayName}`}
                                />
                                <strong style={{ fontSize: 14, color: 'var(--fg)' }}>{displayName}</strong>
                                <Badge tone={src.tone}>{src.label}</Badge>
                                <Badge tone={stMeta.tone}>{stMeta.label}</Badge>
                                <span className={`growth-score-pill ${scoreTier(score)}`}>意向 {score} 分</span>
                              </div>
                              <span className="hint">{ago(item.created_at || item.updated_at)}</span>
                            </div>

                            <div className="hint">来源内容：{videoTitle}</div>

                            {item.matched_keywords && item.matched_keywords.length > 0 && (
                              <div className="growth-kw-chips">
                                {item.matched_keywords.map((kw) => (
                                  <span key={kw} className="growth-kw-chip">
                                    命中：{kw}
                                  </span>
                                ))}
                              </div>
                            )}

                            <blockquote className="growth-lead-quote">
                              「{item.content || item.comment_text || '—'}」
                            </blockquote>

                            <div className="growth-lead-draft">
                              <span className="field-lb">拟人化 AI 回复草稿（可人工微调后再发布）</span>
                              <Textarea
                                rows={2}
                                value={draftVal}
                                onChange={(val) => setDraftEdits((prev) => ({ ...prev, [item.id]: val }))}
                                placeholder="点击「AI 重写」生成自然口吻回复，或直接输入回复内容..."
                              />
                            </div>

                            {item.published_reply && (
                              <div className="hint" style={{ color: 'var(--ok)' }}>
                                ✅ 已发回复：{item.published_reply}
                              </div>
                            )}
                            {item.error && (
                              <div className="hint" style={{ color: 'var(--bad)' }}>
                                ❌ 异常：{item.error}
                              </div>
                            )}

                            <div className="growth-lead-ft">
                              <div className="hstack" style={{ gap: 6 }}>
                                <Button
                                  size="sm"
                                  onClick={() => void draftAction.run([item.id], true)}
                                  busy={draftAction.busy}
                                >
                                  ✨ AI 重写
                                </Button>
                                <Button
                                  size="sm"
                                  onClick={() => void publishAction.run([item], true)}
                                  busy={publishAction.busy}
                                  disabled={!draftVal.trim()}
                                >
                                  🧪 演练预览
                                </Button>
                                <Button
                                  size="sm"
                                  kind="primary"
                                  onClick={() => void publishAction.run([item], false)}
                                  busy={publishAction.busy}
                                  disabled={!draftVal.trim()}
                                >
                                  🚀 发布回复
                                </Button>
                              </div>

                              <div className="hstack" style={{ gap: 6 }}>
                                {item.status !== 'converted' && (
                                  <Button
                                    size="sm"
                                    onClick={() => void statusAction.run(item.id, 'converted')}
                                    busy={statusAction.busy}
                                  >
                                    ✅ 标记已转化
                                  </Button>
                                )}
                                {item.status !== 'skipped' && (
                                  <Button
                                    size="sm"
                                    kind="ghost"
                                    onClick={() => void statusAction.run(item.id, 'skipped')}
                                    busy={statusAction.busy}
                                  >
                                    跳过
                                  </Button>
                                )}
                                <Button
                                  size="sm"
                                  onClick={() =>
                                    navigate(
                                      `/interaction?tab=im${item.author_uid ? `&peer=${encodeURIComponent(item.author_uid)}` : ''}`,
                                    )
                                  }
                                >
                                  💬 去私信对话
                                </Button>
                              </div>
                            </div>
                          </div>
                        )
                      })}
                    </Stack>
                  )}
                </Stack>
              </Card>
            </div>
          </div>
        )}

        {/* ============================================================ TAB 2: 主页钩子与防封策略 ============================================================ */}
        {activeTab === 'hooks' && (
          <div className="grid equal-2">
            {/* 左侧：个人主页引流简介 & 置顶评论 AI 生成器 */}
            <Card
              title="🧲 个人主页钩子 & 私信承接话术生成器"
              subtitle="打造「评论共情 → 点进主页看简介/置顶 → 主动私信留资」合规转化闭环"
              actions={
                <Button size="sm" kind="primary" onClick={() => void hookAction.run()} busy={hookAction.busy}>
                  ✨ AI 生成三件套钩子
                </Button>
              }
            >
              <Stack gap={12}>
                <div className="form-grid">
                  <div className="field">
                    <span className="field-lb">运营城市 / 区域</span>
                    <Input value={hookCity} onChange={setHookCity} placeholder="例如：成都 / 杭州 / 武汉" />
                  </div>
                  <div className="field">
                    <span className="field-lb">微信号 / 私信引导方式</span>
                    <Input
                      value={hookContactGuide}
                      onChange={setHookContactGuide}
                      placeholder="例如：私信发【城市+领表】或看主页置顶微信号"
                    />
                  </div>
                </div>

                <div className="field">
                  <span className="field-lb">运力优势与招募亮点</span>
                  <Textarea
                    rows={2}
                    value={hookHighlights}
                    onChange={setHookHighlights}
                    placeholder="合规双证纯电SUV、支持3分钟换电、透明账单无套路、新手老司机带跑..."
                  />
                </div>

                <div className="field">
                  <div className="hstack" style={{ justifyContent: 'space-between' }}>
                    <span className="field-lb">1. 个人主页签名钩子 (Bio Hook)</span>
                    <Button size="sm" kind="ghost" onClick={() => copyText(hookBio)}>
                      复制签名
                    </Button>
                  </div>
                  <Textarea rows={3} value={hookBio} onChange={setHookBio} />
                </div>

                <div className="field">
                  <div className="hstack" style={{ justifyContent: 'space-between' }}>
                    <span className="field-lb">2. 作品置顶评论钩子 (Pinned Comment)</span>
                    <Button size="sm" kind="ghost" onClick={() => copyText(hookPinnedComment)}>
                      复制置顶评论
                    </Button>
                  </div>
                  <Textarea rows={3} value={hookPinnedComment} onChange={setHookPinnedComment} />
                </div>

                <div className="field">
                  <div className="hstack" style={{ justifyContent: 'space-between' }}>
                    <span className="field-lb">3. 私信首句自动欢迎语 (IM Welcome)</span>
                    <Button size="sm" kind="ghost" onClick={() => copyText(hookImWelcome)}>
                      复制欢迎语
                    </Button>
                  </div>
                  <Textarea rows={3} value={hookImWelcome} onChange={setHookImWelcome} />
                </div>

                <div className="field">
                  <span className="field-lb">行业专属 IM 自动回复人设提示词</span>
                  <Textarea rows={3} value={imPersonaText} onChange={setImPersonaText} />
                </div>

                <div className="hstack" style={{ justifyContent: 'space-between', paddingTop: 4 }}>
                  <Button kind="primary" onClick={() => void syncImAction.run()} busy={syncImAction.busy}>
                    🔗 同步行业人设到当前账号私信自动回复
                  </Button>
                  <Button size="sm" kind="ghost" onClick={() => navigate('/interaction?tab=im')}>
                    打开 IM 自动回复配置 →
                  </Button>
                </div>
              </Stack>
            </Card>

            {/* 右侧：五道防封流控参数配置 & 平台防封最佳实践 */}
            <Card
              title="🛡️ 五道防封流控参数与安全实践"
              subtitle="拟人节奏控制 + 多维限额保护，杜绝机械刷评导致的封号/限流风险"
              actions={
                <Button
                  size="sm"
                  kind="primary"
                  onClick={() => void saveCampaignAction.run()}
                  busy={saveCampaignAction.busy}
                >
                  💾 保存防封策略
                </Button>
              }
            >
              <Stack gap={14}>
                <div className="form-grid">
                  <div className="field">
                    <span className="field-lb">1. 最小随机间隔 (秒)</span>
                    <Input
                      type="number"
                      value={minIntervalInput}
                      onChange={setMinIntervalInput}
                      placeholder="25"
                    />
                  </div>
                  <div className="field">
                    <span className="field-lb">2. 最大随机间隔 (秒)</span>
                    <Input
                      type="number"
                      value={maxIntervalInput}
                      onChange={setMaxIntervalInput}
                      placeholder="75"
                    />
                  </div>
                  <div className="field">
                    <span className="field-lb">3. 每小时回复上限 (条)</span>
                    <Input
                      type="number"
                      value={hourlyLimitInput}
                      onChange={setHourlyLimitInput}
                      placeholder="12"
                    />
                  </div>
                  <div className="field">
                    <span className="field-lb">4. 每日回复上限 (条)</span>
                    <Input
                      type="number"
                      value={dailyLimitInput}
                      onChange={setDailyLimitInput}
                      placeholder="50"
                    />
                  </div>
                  <div className="field">
                    <span className="field-lb">5. 单视频最大回复数 (条)</span>
                    <Input
                      type="number"
                      value={maxPerVideoInput}
                      onChange={setMaxPerVideoInput}
                      placeholder="3"
                    />
                  </div>
                </div>

                <Toggle
                  checked={riskConfig.dry_run}
                  onChange={(checked) => setRiskConfig((prev) => ({ ...prev, dry_run: checked }))}
                  danger={!riskConfig.dry_run}
                  label="默认演练模式 (dry_run)"
                  hint="开启时仅做草稿校验与流控演练；关闭且后端 security.allow_write=true 时才允许真实发表评论"
                />

                <div className="growth-risk-box">
                  <div className="growth-risk-title">📌 平台防封最佳实践问答（透明披露）</div>

                  <div className="growth-risk-body">
                    <strong style={{ color: 'var(--fg)' }}>Q1：批量点赞评论（comment/digg）或高频抢评会不会封号？</strong>
                    <div style={{ marginTop: 2 }}>
                      会触发高风控。当前 PC Web 协议栈未开放低风险 <code>comment/digg</code> 端点；高频固定间隔点赞/回复极易触发滑块
                      <code>verify_check</code>、影子封禁（评论仅自己可见）乃至 24 小时禁评。本工作台强制执行随机抖动延迟（推荐
                      25–75 秒）+ 单视频上限（2–3 条）+ 小时/日配额，严禁刷屏。
                    </div>
                  </div>

                  <div className="growth-risk-body">
                    <strong style={{ color: 'var(--fg)' }}>Q2：为什么要采用「评论共情 + 主页钩子」引导司机主动私信？</strong>
                    <div style={{ marginTop: 2 }}>
                      抖音对向陌生人主动发起首条私信（stranger create）存在严格的风控拦截；但用户看到你的高情商共情回复后点进主页查看简介/置顶微信号，并
                      <strong>主动给你发私信</strong>，属于平台鼓励的自然互动路径。一旦对方先发消息，即可立即由 IM 自动回复人设接管留资，再推送至「AI 外呼中心」完成回访转化。
                    </div>
                  </div>
                </div>
              </Stack>
            </Card>
          </div>
        )}

        {/* ============================================================ TAB 3: 私信承接转化漏斗 ============================================================ */}
        {activeTab === 'funnel' && (
          <Stack>
            <Card
              title="🔄 全链路获客与私信承接转化漏斗"
              subtitle="从公域线索雷达捕获到私信回流留资及 AI 外呼跟进的实时转化大盘"
              actions={
                <div className="hstack">
                  <Button size="sm" kind="primary" onClick={() => navigate('/interaction?tab=im')}>
                    💬 进入 IM 私信工作台
                  </Button>
                  <Button size="sm" onClick={() => navigate('/plugins/growth.outbound.suite?tab=outbound')}>
                    📞 进入 AI 外呼中心
                  </Button>
                </div>
              }
            >
              <div className="growth-funnel-grid">
                {funnelStages.map((stage, idx) => {
                  const pct = stage.rate ?? (stats.total > 0 ? Math.round((stage.count / stats.total) * 100) : 0)
                  return (
                    <div key={stage.key} className="growth-funnel-step">
                      <div className="growth-funnel-top">
                        <span>
                          STEP {idx + 1} · {stage.label}
                        </span>
                        <span className="growth-funnel-rate">{pct}%</span>
                      </div>
                      <div className="growth-funnel-val">{fmtNum(stage.count)}</div>
                      <div className="growth-funnel-bar">
                        <div
                          className="growth-funnel-fill"
                          style={{
                            width: `${Math.min(100, Math.max(4, pct))}%`,
                            background: idx >= 3 ? 'var(--ok)' : undefined,
                          }}
                        />
                      </div>
                      <div className="hint">{stage.hint || '持续跟踪转化进度'}</div>
                    </div>
                  )
                })}
              </div>
            </Card>

            <Card
              title={`💬 已回流私信与高意向线索明细 (${funnelHighlightItems.length})`}
              subtitle="优先处理主动进私信（dm_inbound）与高意向得分（≥ 75 分）线索，一键转入 IM 会话承接"
            >
              <Table<LeadItem>
                columns={funnelColumns}
                rows={funnelHighlightItems}
                rowKey={(r, i) => r.id || String(i)}
                empty={
                  <Empty
                    label="暂无回流私信或高意向线索"
                    hint="当线索被回复触达并回流私信、或 AI 评分 ≥ 75 分时会自动聚合到这里"
                  />
                }
              />
            </Card>
          </Stack>
        )}

      {/* 新建任务弹窗 */}
      <Modal
        open={newModalOpen}
        title="新建线索获客任务"
        onClose={() => setNewModalOpen(false)}
        width={460}
        footer={
          <>
            <Button onClick={() => setNewModalOpen(false)}>取消</Button>
            <Button
              kind="primary"
              busy={saveCampaignAction.busy}
              onClick={async () => {
                const res = await saveCampaignAction.run({
                  nameOverride: newModalName || '新获客任务',
                  createNew: true,
                })
                if (res) setNewModalOpen(false)
              }}
            >
              创建并保存
            </Button>
          </>
        }
      >
        <Stack gap={10}>
          <div className="field">
            <span className="field-lb">任务名称</span>
            <Input
              value={newModalName}
              onChange={setNewModalName}
              placeholder="例如：成都网约车司机招募 - 换电车型"
              autoFocus
            />
          </div>
          <p className="hint" style={{ margin: 0 }}>
            将沿用当前编辑区的关键词词库（{keywordsList.length} 个词）、抓取渠道与防封流控参数创建独立活动。
          </p>
        </Stack>
      </Modal>

      {/* 演练预览 / 发布报告弹窗 */}
      <Modal
        open={previewModal.open}
        title={previewModal.title}
        onClose={() => setPreviewModal((prev) => ({ ...prev, open: false }))}
        width={620}
        footer={
          <Button kind="primary" onClick={() => setPreviewModal((prev) => ({ ...prev, open: false }))}>
            知道了
          </Button>
        }
      >
        <Stack gap={10}>
          <div style={{ fontSize: 13, fontWeight: 600 }}>{previewModal.summary}</div>
          {(previewModal.items ?? []).map((res, idx) => {
            const rid = res.lead_id ?? res.id
            const replyText = res.draft ?? res.reply_text
            const detailText = res.detail ?? res.error ?? res.reason
            const failed = res.ok === false || res.status === 'failed'
            const isDry = Boolean(res.dry_run || res.status === 'dry_run')
            return (
              <div
                key={String(rid ?? idx)}
                className="card"
                style={{ padding: '10px 12px', background: 'var(--bg3)' }}
              >
                <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 4 }}>
                  <span className="hint">线索 #{rid ?? idx + 1}</span>
                  <Badge tone={failed ? 'bad' : isDry ? 'warn' : res.status === 'skipped' ? 'neutral' : 'ok'}>
                    {failed ? '拦截/失败' : isDry ? '演练通过' : res.status === 'skipped' ? '已跳过' : '已发布'}
                  </Badge>
                </div>
                {replyText && <div style={{ fontSize: 13 }}>{replyText}</div>}
                {detailText && (
                  <div className="hint" style={{ color: 'var(--warn)', marginTop: 4 }}>
                    {detailText}
                  </div>
                )}
              </div>
            )
          })}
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
      title="全网线索获客与引流闭环"
      desc="关键词检索视频评论与直播弹幕 → 拟人 AI 互动与防封控流控 → 主页挂钩子引导私信自动转化"
      actions={headerActions}
    >
      {innerContent}
    </Page>
  )
}
