import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, api, assertOk, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { usePermissions } from '../hooks/usePermissions'
import { SimpleGuideBox, useViewMode } from '../hooks/useViewMode'
import { toast } from '../components/Toast'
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
import { StepStageBanner, StepWizardBar, StepWizardFooter } from '../components/StepWizard'
import type { WizardStepDef } from '../components/StepWizard'
import { csvEscapeCell } from '../lib/csv'
import { safeExternalUrl } from '../lib/safeUrl'
import '../styles/growth.css'

type RadarStep = 'task' | 'videos' | 'leads' | 'reply' | 'funnel'
type ReplyExtrasTab = 'hooks' | 'risk'
type LeadStatus = 'new' | 'drafted' | 'replied' | 'dm_inbound' | 'converted' | 'skipped'
type StatusFilter = 'all' | 'new' | 'drafted' | 'replied' | 'dm_inbound' | 'converted'
type VideoSortBy = 'relevance' | 'comments' | 'diggs' | 'newest'
type VideoBrowseMode = 'paged' | 'stream'
type MatchMode = 'intent' | 'keyword' | 'all'
type LeadViewMode = 'grouped' | 'list'
type RecommendedAction = 'reply_and_dm' | 'reply' | 'observe'
type ReplyMode = 'ai_topic' | 'template_batch'

interface VideoDiscoverCursor {
  kw_offsets?: Record<string, number>
  exhausted_kws?: string[]
  kw_round_index?: number
  seen_aweme_ids?: string[]
  page?: number
}

interface DiscoveredVideo {
  aweme_id: string
  desc: string
  author_name?: string
  author_uid?: string
  author_sec_uid?: string
  author_url?: string
  video_url?: string
  cover?: string
  create_time?: number
  comment_count: number
  digg_count: number
  share_count?: number
  collect_count?: number
  matched_keywords?: string[]
  source_type?: string
  captured_count?: number
  replied_count?: number
  relevance_score?: number
  relevance_tier?: 'high' | 'medium' | 'low'
  is_relevant?: boolean
  relevance_reason?: string
  relevance_matched_keywords?: string[]
}

interface DiscoverVideosResp {
  ok?: boolean
  count?: number
  keywords_tried?: string[]
  videos?: DiscoveredVideo[]
  verify_check?: boolean
  warnings?: string[]
  errors?: string[]
  error?: string
  page?: number
  page_size?: number
  has_more?: boolean
  next_cursor?: VideoDiscoverCursor | null
  total_keywords?: number
  exhausted_keywords_count?: number
  high_relevance_count?: number
  filtered_irrelevant?: number
}

interface ScanTriggerOpts {
  selectedVideos?: DiscoveredVideo[]
  legacy?: boolean
  commentCursors?: Record<string, number>
}

interface DiscoverTriggerOpts {
  append?: boolean
  autoStartContinuous?: boolean
  targetPageAfterLoad?: number
}

interface VideoLeadGroup {
  key: string
  awemeId?: string
  roomId?: string
  title: string
  authorName?: string
  authorUrl?: string
  videoUrl?: string
  cover?: string
  commentCount?: number
  diggCount?: number
  items: LeadItem[]
  repliedCount: number
}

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
  topic?: string
  reply_mode?: ReplyMode
  script_templates?: string[]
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
  aweme_author?: string
  aweme_author_sec_uid?: string
  aweme_cover?: string
  aweme_create_time?: number | string
  aweme_comment_count?: number
  aweme_digg_count?: number
  video_url?: string
  author_url?: string
  peer_url?: string
  peer_ip_label?: string
  comment_digg_count?: number
  comment_create_time?: number | string
  intent_reason?: string
  intent_tags?: string[]
  recommended_action?: RecommendedAction | string
  relevance_level?: 'high' | 'medium' | 'normal' | string
  video_relevance_score?: number
  dm_opener?: string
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
  comment_ai_dry_run: boolean
  comment_real_send_enabled: boolean
  dry_run: boolean
  comment_publish_ready: boolean
  comment_digg_supported: boolean
  comment_digg_note?: string
}

interface BatchVideoCommentItem {
  aweme_id: string
  title?: string
  author_name?: string
  comment_text?: string
  mode?: string
  model?: string
  ok?: boolean
  dry_run?: boolean
  status?: string
  reply_cid?: string
  error?: string
  reason?: string
}

interface BatchVideoCommentResp {
  ok?: boolean
  blocked?: boolean
  blocked_reason?: string
  dry_run?: boolean
  topic?: string
  reply_mode?: ReplyMode | string
  sent?: number
  published?: number
  dry_run_count?: number
  skipped?: number
  failed?: number
  items?: BatchVideoCommentItem[]
  results?: BatchVideoCommentItem[]
  error?: string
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
  match_mode?: MatchMode | string
  partial?: boolean
  elapsed_s?: number
  ip_filtered?: number
  high_relevance_inserted?: number
  filtered_low_relevance?: number
  comment_cursors?: Record<string, { next_cursor: number; has_more: boolean }>
  auto_drafted?: number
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

const SIMPLE_FILTER_TABS: { key: StatusFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'new', label: '新线索' },
  { key: 'drafted', label: '待发送' },
  { key: 'replied', label: '已回复' },
  { key: 'converted', label: '已转化' },
]

const MATCH_MODE_LABELS: Record<string, string> = {
  intent: '意向问句模式',
  keyword: '严格行业词模式',
  all: '全部热评模式',
}

const TOPIC_TEMPLATE_VARS: { token: string; desc: string }[] = [
  { token: '{主题}', desc: '当前评论主题' },
  { token: '{昵称}', desc: '视频作者/评论者昵称' },
  { token: '{城市}', desc: '运营城市' },
  { token: '{关键词}', desc: '命中关键词' },
  { token: '{视频标题}', desc: '目标视频标题' },
]

function buildSampleTopicScripts(topic: string): string[] {
  const hasTopic = topic.trim().length > 0
  if (hasTopic) {
    return [
      '看这条关于{视频标题}的分享挺实在，最近也在整理「{主题}」的实操经验，{城市}这边情况差别挺大，同关注的欢迎交流',
      '{昵称}说到点子上了！关于「{主题}」新手最容易忽略隐形成本，先把核心细节核对清楚最稳妥，主页有整理对照清单',
      '同关注「{主题}」这块！不同城市和场景差异不小，我把近期实测避坑要点放在主页简介里了，有具体疑问欢迎私信聊',
    ]
  }
  return [
    '这条关于{视频标题}的分享挺实在，最近也在关注{主题}这块，{城市}这边实际体验差别挺大的，同关注的欢迎交流下',
    '{昵称}讲到点子上了！{主题}新手最容易忽略细节成本，先把关键条款核对清楚最稳妥，主页有整理避坑笔记',
    '看到大家在聊{主题}，结合近期实测总结了几条实用经验放在主页简介里了，想对照看看的可以直接私信聊',
  ]
}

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

function asOptNum(v: unknown): number | undefined {
  if (v === null || v === undefined || v === '') return undefined
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? n : undefined
}

function asOptStr(v: unknown): string | undefined {
  if (typeof v !== 'string') return undefined
  const trimmed = v.trim()
  return trimmed ? trimmed : undefined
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
      topic: typeof r.topic === 'string' ? r.topic : '',
      reply_mode: r.reply_mode === 'template_batch' ? 'template_batch' : 'ai_topic',
      script_templates: Array.isArray(r.script_templates)
        ? r.script_templates.map((s) => String(s).trim()).filter(Boolean)
        : [],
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

function normalizeDiscoveredVideos(raw: unknown): DiscoveredVideo[] {
  const listRaw = Array.isArray(raw) ? raw : []
  const seen = new Set<string>()
  const out: DiscoveredVideo[] = []
  for (const entry of listRaw) {
    const r = asRecord(entry)
    const awemeId = asOptStr(r.aweme_id) ?? (typeof r.aweme_id === 'number' ? String(r.aweme_id) : undefined)
    if (!awemeId || seen.has(awemeId)) continue
    seen.add(awemeId)
    const authorSecUid = asOptStr(r.author_sec_uid)
    const videoUrl = asOptStr(r.video_url) ?? `https://www.douyin.com/video/${awemeId}`
    const authorUrl =
      asOptStr(r.author_url) ?? (authorSecUid ? `https://www.douyin.com/user/${authorSecUid}` : undefined)
    const matched = Array.isArray(r.matched_keywords)
      ? r.matched_keywords.map((k) => String(k).trim()).filter(Boolean)
      : []
    const relMatched = Array.isArray(r.relevance_matched_keywords)
      ? r.relevance_matched_keywords.map((k) => String(k).trim()).filter(Boolean)
      : []
    const relScore = asOptNum(r.relevance_score)
    const rawTier = asOptStr(r.relevance_tier)?.toLowerCase()
    const relTier: 'high' | 'medium' | 'low' | undefined =
      rawTier === 'high' || rawTier === 'medium' || rawTier === 'low'
        ? rawTier
        : relScore !== undefined
          ? relScore >= 70
            ? 'high'
            : relScore >= 45
              ? 'medium'
              : 'low'
          : undefined
    out.push({
      aweme_id: awemeId,
      desc: asOptStr(r.desc) ?? asOptStr(r.video_title) ?? `抖音视频 ${awemeId}`,
      author_name: asOptStr(r.author_name),
      author_uid: asOptStr(r.author_uid),
      author_sec_uid: authorSecUid,
      author_url: authorUrl,
      video_url: videoUrl,
      cover: asOptStr(r.cover),
      create_time: asOptNum(r.create_time),
      comment_count: asNum(r.comment_count, 0),
      digg_count: asNum(r.digg_count, 0),
      share_count: asOptNum(r.share_count),
      collect_count: asOptNum(r.collect_count),
      matched_keywords: matched,
      source_type: asOptStr(r.source_type),
      captured_count: asOptNum(r.captured_count),
      replied_count: asOptNum(r.replied_count),
      relevance_score: relScore,
      relevance_tier: relTier,
      is_relevant: typeof r.is_relevant === 'boolean' ? r.is_relevant : undefined,
      relevance_reason: asOptStr(r.relevance_reason),
      relevance_matched_keywords: relMatched,
    })
  }
  return out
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
    const awemeId = asOptStr(r.aweme_id) ?? (typeof r.aweme_id === 'number' ? String(r.aweme_id) : undefined)
    const secUid = asOptStr(r.peer_sec_uid) ?? asOptStr(r.sec_uid)
    const awemeAuthorSecUid = asOptStr(r.aweme_author_sec_uid)
    const videoUrl = asOptStr(r.video_url) ?? (awemeId ? `https://www.douyin.com/video/${awemeId}` : undefined)
    const authorUrl =
      asOptStr(r.author_url) ?? (awemeAuthorSecUid ? `https://www.douyin.com/user/${awemeAuthorSecUid}` : undefined)
    const peerUrl = asOptStr(r.peer_url) ?? (secUid ? `https://www.douyin.com/user/${secUid}` : undefined)
    return {
      id: String(r.id ?? r.lead_id ?? `lead_${idx}`),
      campaign_id: typeof r.campaign_id === 'string' ? r.campaign_id : undefined,
      account_id: typeof r.account_id === 'string' ? r.account_id : undefined,
      source_type: typeof r.source_type === 'string' ? r.source_type : typeof r.source === 'string' ? r.source : 'video_search',
      source: typeof r.source === 'string' ? r.source : undefined,
      aweme_id: awemeId,
      aweme_desc: typeof r.aweme_desc === 'string' ? r.aweme_desc : typeof r.video_title === 'string' ? r.video_title : undefined,
      video_title: typeof r.video_title === 'string' ? r.video_title : undefined,
      aweme_author: asOptStr(r.aweme_author),
      aweme_author_sec_uid: awemeAuthorSecUid,
      aweme_cover: asOptStr(r.aweme_cover),
      aweme_create_time:
        typeof r.aweme_create_time === 'number' || typeof r.aweme_create_time === 'string'
          ? r.aweme_create_time
          : undefined,
      aweme_comment_count: asOptNum(r.aweme_comment_count),
      aweme_digg_count: asOptNum(r.aweme_digg_count),
      video_url: videoUrl,
      author_url: authorUrl,
      peer_url: peerUrl,
      peer_ip_label: asOptStr(r.peer_ip_label ?? r.ip_label),
      comment_digg_count: asOptNum(r.comment_digg_count ?? r.digg_count),
      comment_create_time:
        typeof r.comment_create_time === 'number' || typeof r.comment_create_time === 'string'
          ? r.comment_create_time
          : undefined,
      intent_reason: asOptStr(r.intent_reason),
      intent_tags: Array.isArray(r.intent_tags)
        ? r.intent_tags.map((t) => String(t).trim()).filter(Boolean)
        : [],
      recommended_action: asOptStr(r.recommended_action),
      relevance_level: asOptStr(r.relevance_level),
      video_relevance_score: asOptNum(r.video_relevance_score),
      dm_opener: asOptStr(r.dm_opener),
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
      sec_uid: secUid,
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

function getVideoRelevanceMeta(video: DiscoveredVideo): {
  score: number
  tier: 'high' | 'medium' | 'low'
  label: string
  tone: Tone
} {
  const score = Math.round(
    video.relevance_score ?? (video.relevance_tier === 'high' ? 80 : video.relevance_tier === 'medium' ? 55 : 50),
  )
  const tier: 'high' | 'medium' | 'low' =
    video.relevance_tier === 'high' || score >= 70
      ? 'high'
      : video.relevance_tier === 'medium' || score >= 45
        ? 'medium'
        : 'low'
  if (tier === 'high') return { score, tier, label: `🟢 高相关 ${score}分`, tone: 'ok' }
  if (tier === 'medium') return { score, tier, label: `🟡 中相关 ${score}分`, tone: 'warn' }
  return { score, tier, label: `⚪ 低相关 ${score}分`, tone: 'neutral' }
}

function getRecommendedActionMeta(action?: string): { label: string; cls: string } | null {
  if (action === 'reply_and_dm') {
    return { label: '💌 优先留言引私信', cls: 'reply-dm' }
  }
  if (action === 'reply') {
    return { label: '💬 适合留言答疑', cls: 'reply' }
  }
  if (action === 'observe') {
    return { label: '👀 观察跟进', cls: 'observe' }
  }
  return null
}

function csvCell(v: unknown): string {
  return csvEscapeCell(v)
}

function exportLeadsCsv(items: LeadItem[], draftEdits: Record<string, string>, campaignName: string): void {
  const headers = [
    '昵称',
    '主页链接',
    'IP属地',
    '评论正文',
    '意图分',
    '意图标签',
    '推荐动作',
    'AI回复草稿',
    '私信破冰话术',
    '来源视频标题',
    '原视频链接',
    '状态',
  ]
  const actionLabelMap: Record<string, string> = {
    reply_and_dm: '优先留言引私信',
    reply: '适合留言答疑',
    observe: '观察跟进',
  }
  const rows = items.map((it) => {
    const draft = (draftEdits[it.id] ?? it.draft_reply ?? it.reply_text ?? '').trim()
    const stLabel = STATUS_META[it.status]?.label ?? it.status
    const actLabel = it.recommended_action ? (actionLabelMap[it.recommended_action] ?? it.recommended_action) : ''
    return [
      it.author_name || it.nickname || it.author_uid || '抖音用户',
      it.peer_url || '',
      it.peer_ip_label || '',
      it.content || it.comment_text || '',
      it.intent_score ?? 60,
      (it.intent_tags ?? []).join(' / '),
      actLabel,
      draft,
      it.dm_opener || '',
      it.aweme_desc || it.video_title || it.room_title || '',
      it.video_url || '',
      stLabel,
    ]
      .map(csvCell)
      .join(',')
  })
  const csv = '\uFEFF' + [headers.map(csvCell).join(','), ...rows].join('\r\n')
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const safeName = (campaignName || 'leads').replace(/[\\/:*?"<>|\s]+/g, '_').slice(0, 32)
  const d = new Date()
  const stamp = `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, '0')}${String(d.getDate()).padStart(2, '0')}_${String(d.getHours()).padStart(2, '0')}${String(d.getMinutes()).padStart(2, '0')}`
  const a = document.createElement('a')
  a.href = url
  a.download = `高相关线索_${safeName}_${stamp}.csv`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export default function LeadGrowthCenter(props?: { embedded?: boolean }) {
  const embedded = Boolean(props?.embedded)
  const navigate = useNavigate()
  const { activeAccountId: accountId, activeAccount } = useAccount()
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()
  const scope = useMemo(() => (accountId ? { account_id: accountId } : undefined), [accountId])

  const [activeStep, setActiveStep] = useState<RadarStep>('task')
  const [selectedPresetId, setSelectedPresetId] = useState<string>('')
  const [showHooksRiskPanel, setShowHooksRiskPanel] = useState<boolean>(false)
  const [hooksRiskTab, setHooksRiskTab] = useState<ReplyExtrasTab>('hooks')
  const stageTopRef = useRef<HTMLDivElement | null>(null)
  const hooksRiskRef = useRef<HTMLDivElement | null>(null)
  const batchTopicInputRef = useRef<HTMLInputElement | null>(null)

  // ---------------- Queries ----------------
  const presetsQ = useQuery(() => api.get<unknown>('/api/leads/presets', scope), [accountId])
  const campaignsQ = useQuery(() => api.get<unknown>('/api/leads/campaigns', scope), [accountId])
  const [selectedCampaignId, setSelectedCampaignId] = useState<string>('')
  const itemsQ = useQuery(
    () =>
      api.get<unknown>('/api/leads/items', {
        ...(scope ?? {}),
        campaign_id: selectedCampaignId || undefined,
        limit: 200,
        offset: 0,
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

  const [extraLeadItems, setExtraLeadItems] = useState<LeadItem[]>([])
  const [extraItemsMeta, setExtraItemsMeta] = useState<{ total?: number; hasMore?: boolean } | null>(null)

  useEffect(() => {
    setExtraLeadItems([])
    setExtraItemsMeta(null)
  }, [itemsQ.data])

  const presets = useMemo(() => normalizePresets(presetsQ.data), [presetsQ.data])
  const ridePreset = useMemo(
    () =>
      presets.find((p) => (p.key ?? p.id).toLowerCase().includes('ride') || p.name.includes('网约车')) ?? presets[0],
    [presets],
  )
  const campaigns = useMemo(() => normalizeCampaigns(campaignsQ.data), [campaignsQ.data])
  const baseItems = useMemo(() => normalizeLeadItems(itemsQ.data), [itemsQ.data])
  const allItems = useMemo(() => {
    if (!extraLeadItems.length) return baseItems
    const seen = new Set(baseItems.map((x) => x.id))
    const merged = [...baseItems]
    for (const it of extraLeadItems) {
      if (!seen.has(it.id)) {
        seen.add(it.id)
        merged.push(it)
      }
    }
    return merged
  }, [baseItems, extraLeadItems])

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
  const [commentTopic, setCommentTopic] = useState<string>('')
  const [replyMode, setReplyMode] = useState<ReplyMode>('ai_topic')
  const [scriptTemplatesText, setScriptTemplatesText] = useState<string>('')
  const [showAllKwChips, setShowAllKwChips] = useState<boolean>(false)

  // Batch commenting directly on selected other-users' videos modal state
  const [batchCommentOpen, setBatchCommentOpen] = useState<boolean>(false)
  const [batchCommentVideos, setBatchCommentVideos] = useState<DiscoveredVideo[]>([])
  const [batchPreviewItems, setBatchPreviewItems] = useState<BatchVideoCommentItem[]>([])
  const [batchCustomEdits, setBatchCustomEdits] = useState<Record<string, string>>({})
  const [batchSendReport, setBatchSendReport] = useState<BatchVideoCommentResp | null>(null)
  const [batchFormWarn, setBatchFormWarn] = useState<string>('')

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

  // Lead filter, pagination & inline editing state
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all')
  const [searchQuery, setSearchQuery] = useState<string>('')
  const [ipFilter, setIpFilter] = useState<string>('all')
  const [intentTagFilter, setIntentTagFilter] = useState<string>('all')
  const [onlyHighScoreLeads, setOnlyHighScoreLeads] = useState<boolean>(false)
  const [onlyReplyAndDm, setOnlyReplyAndDm] = useState<boolean>(false)
  const [viewMode, setViewMode] = useState<LeadViewMode>('grouped')
  const [leadPage, setLeadPage] = useState<number>(1)
  const [leadPageSize, setLeadPageSize] = useState<number>(20)
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({})
  const [selectedLeadIds, setSelectedLeadIds] = useState<Record<string, boolean>>({})
  const [draftEdits, setDraftEdits] = useState<Record<string, string>>({})

  // Video-first two-stage discovery, relevance, continuous loading & comment pagination state
  const [discoverKwInput, setDiscoverKwInput] = useState<string>('')
  const [discoverSortBy, setDiscoverSortBy] = useState<VideoSortBy>('relevance')
  const [minRelevanceFilter, setMinRelevanceFilter] = useState<string>('45')
  const [discoverDays, setDiscoverDays] = useState<string>('0')
  const [discoverMaxKeywords, setDiscoverMaxKeywords] = useState<string>('4')
  const [autoContinuousOnDiscover, setAutoContinuousOnDiscover] = useState<boolean>(false)
  const [discoveredVideos, setDiscoveredVideos] = useState<DiscoveredVideo[]>([])
  const [discoverCursor, setDiscoverCursor] = useState<VideoDiscoverCursor | null>(null)
  const [discoverHasMore, setDiscoverHasMore] = useState<boolean>(false)
  const [discoverBatchCount, setDiscoverBatchCount] = useState<number>(0)
  const [discoverStats, setDiscoverStats] = useState<{
    totalKeywords: number
    exhaustedKeywords: number
    filteredIrrelevant: number
  }>({ totalKeywords: 0, exhaustedKeywords: 0, filteredIrrelevant: 0 })
  const [videoPage, setVideoPage] = useState<number>(1)
  const [videoPageSize, setVideoPageSize] = useState<number>(12)
  const [videoBrowseMode, setVideoBrowseMode] = useState<VideoBrowseMode>('paged')
  const [continuousLoading, setContinuousLoading] = useState<boolean>(false)
  const [continuousCap, setContinuousCap] = useState<number>(200)
  const [selectedVideoIds, setSelectedVideoIds] = useState<Record<string, boolean>>({})
  const [hasDiscovered, setHasDiscovered] = useState<boolean>(false)
  const [videoPoolCollapsed, setVideoPoolCollapsed] = useState<boolean>(false)
  const [discoverMeta, setDiscoverMeta] = useState<{
    keywordsTried: string[]
    verifyCheck: boolean
    warnings: string[]
  } | null>(null)
  const [brokenCovers, setBrokenCovers] = useState<Record<string, boolean>>({})
  const [matchMode, setMatchMode] = useState<MatchMode>('intent')
  const [commentsPerVideo, setCommentsPerVideo] = useState<string>('60')
  const [scanIpFilter, setScanIpFilter] = useState<string>('')
  const [onlyHighRelevance, setOnlyHighRelevance] = useState<boolean>(true)
  const [autoDraftOnScan, setAutoDraftOnScan] = useState<boolean>(false)
  const [videoCommentCursors, setVideoCommentCursors] = useState<
    Record<string, { next_cursor: number; has_more: boolean }>
  >({})
  const [lastScanResult, setLastScanResult] = useState<ScanResp | null>(null)

  const clearAllErrorsRef = useRef<() => void>(() => {})
  const discoverGenerationRef = useRef<number>(0)
  const streamSentinelRef = useRef<HTMLDivElement | null>(null)
  const lastStreamTriggerRef = useRef<number>(0)
  const discoverStateRef = useRef<{
    videos: DiscoveredVideo[]
    cursor: VideoDiscoverCursor | null
    hasMore: boolean
    batchCount: number
    busy: boolean
    continuousLoading: boolean
    continuousCap: number
    verifyCheck: boolean
  }>({
    videos: [],
    cursor: null,
    hasMore: false,
    batchCount: 0,
    busy: false,
    continuousLoading: false,
    continuousCap: 200,
    verifyCheck: false,
  })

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
    setCommentTopic(activeCampaign.topic ?? '')
    setReplyMode(activeCampaign.reply_mode === 'template_batch' ? 'template_batch' : 'ai_topic')
    setScriptTemplatesText((activeCampaign.script_templates ?? []).join('\n'))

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
  const scriptTemplatesList = useMemo(
    () =>
      scriptTemplatesText
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean),
    [scriptTemplatesText],
  )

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
    const allowWrite = asBool(
      riskGates.security_allow_write ?? gObj.allow_write ?? gObj['security.allow_write'],
      false,
    )
    const commentAiDryRun = asBool(
      riskGates.comment_ai_dry_run ?? riskObj.comment_ai_dry_run ?? gObj.comment_ai_dry_run,
      !allowWrite,
    )
    const commentRealSendEnabled = asBool(
      riskGates.comment_real_send_enabled ?? riskObj.comment_real_send_enabled,
      allowWrite && !commentAiDryRun,
    )
    return {
      allow_write: allowWrite,
      comment_ai_dry_run: commentAiDryRun,
      comment_real_send_enabled: commentRealSendEnabled,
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

  const priorityKeywords = useMemo(() => splitTokens(discoverKwInput), [discoverKwInput])

  const togglePriorityKeyword = useCallback((kw: string) => {
    setDiscoverKwInput((prev) => {
      const curr = splitTokens(prev)
      if (curr.includes(kw)) {
        return curr.filter((x) => x !== kw).join(', ')
      }
      return [...curr, kw].join(', ')
    })
  }, [])

  const markCoverBroken = useCallback((key: string) => {
    setBrokenCovers((prev) => (prev[key] ? prev : { ...prev, [key]: true }))
  }, [])

  const videoLeadStats = useMemo(() => {
    const map: Record<string, { captured: number; replied: number }> = {}
    for (const it of allItems) {
      if (!it.aweme_id) continue
      const cur = map[it.aweme_id] ?? { captured: 0, replied: 0 }
      cur.captured += 1
      if (['replied', 'dm_inbound', 'converted'].includes(it.status)) {
        cur.replied += 1
      }
      map[it.aweme_id] = cur
    }
    return map
  }, [allItems])

  const selectedVideosList = useMemo(
    () => discoveredVideos.filter((v) => selectedVideoIds[v.aweme_id]),
    [discoveredVideos, selectedVideoIds],
  )
  const selectedVideoCount = selectedVideosList.length

  const highRelVideos = useMemo(
    () => discoveredVideos.filter((v) => getVideoRelevanceMeta(v).tier === 'high'),
    [discoveredVideos],
  )
  const highRelVideoCount = highRelVideos.length
  const totalVideoPages = Math.max(1, Math.ceil(discoveredVideos.length / videoPageSize))
  const safeVideoPage = Math.min(videoPage, totalVideoPages)
  const displayedVideos = useMemo(() => {
    if (videoBrowseMode === 'stream') return discoveredVideos
    const start = (safeVideoPage - 1) * videoPageSize
    return discoveredVideos.slice(start, start + videoPageSize)
  }, [discoveredVideos, videoBrowseMode, safeVideoPage, videoPageSize])

  const itemsTotal = extraItemsMeta?.total ?? asOptNum(itemsRaw.total) ?? allItems.length
  const itemsHasMore = extraItemsMeta?.hasMore ?? asBool(itemsRaw.has_more, false)

  const ipCounts = useMemo(() => {
    const map = new Map<string, number>()
    for (const it of allItems) {
      const ip = it.peer_ip_label?.trim()
      if (ip) map.set(ip, (map.get(ip) ?? 0) + 1)
    }
    return Array.from(map.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'))
  }, [allItems])

  const ipFilterOptions = useMemo(
    () => [
      { value: 'all', label: ipCounts.length ? `全部地区 (${allItems.length})` : '全部地区' },
      ...ipCounts.map(([ip, cnt]) => ({ value: ip, label: `📍 ${ip} (${cnt})` })),
    ],
    [ipCounts, allItems.length],
  )

  const intentTagCounts = useMemo(() => {
    const map = new Map<string, number>()
    for (const it of allItems) {
      for (const tag of it.intent_tags ?? []) {
        const clean = tag.trim()
        if (clean) map.set(clean, (map.get(clean) ?? 0) + 1)
      }
    }
    return Array.from(map.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'))
  }, [allItems])

  const intentTagFilterOptions = useMemo(
    () => [
      { value: 'all', label: intentTagCounts.length ? `全部意图 (${allItems.length})` : '全部意图' },
      ...intentTagCounts.map(([tag, cnt]) => ({ value: tag, label: `🏷️ ${tag} (${cnt})` })),
    ],
    [intentTagCounts, allItems.length],
  )

  const replyAndDmCount = useMemo(
    () => allItems.filter((it) => it.recommended_action === 'reply_and_dm').length,
    [allItems],
  )

  useEffect(() => {
    if (ipFilter !== 'all' && !ipCounts.some(([ip]) => ip === ipFilter)) {
      setIpFilter('all')
    }
  }, [ipFilter, ipCounts])

  useEffect(() => {
    if (intentTagFilter !== 'all' && !intentTagCounts.some(([tag]) => tag === intentTagFilter)) {
      setIntentTagFilter('all')
    }
  }, [intentTagFilter, intentTagCounts])

  const filteredItems = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    return allItems.filter((it) => {
      if (statusFilter !== 'all' && it.status !== statusFilter) return false
      if (ipFilter !== 'all' && (it.peer_ip_label?.trim() ?? '') !== ipFilter) return false
      if (intentTagFilter !== 'all' && !(it.intent_tags ?? []).includes(intentTagFilter)) return false
      if (onlyHighScoreLeads && (it.intent_score ?? 0) < 75 && it.relevance_level !== 'high') return false
      if (onlyReplyAndDm && it.recommended_action !== 'reply_and_dm') return false
      if (!q) return true
      const hay = [
        it.author_name,
        it.nickname,
        it.content,
        it.comment_text,
        it.aweme_desc,
        it.video_title,
        it.aweme_author,
        it.room_title,
        it.peer_ip_label,
        it.intent_reason,
        it.recommended_action,
        ...(it.intent_tags ?? []),
        ...(it.matched_keywords ?? []),
      ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
      return hay.includes(q)
    })
  }, [allItems, statusFilter, ipFilter, intentTagFilter, onlyHighScoreLeads, onlyReplyAndDm, searchQuery])

  useEffect(() => {
    setLeadPage(1)
  }, [statusFilter, ipFilter, intentTagFilter, onlyHighScoreLeads, onlyReplyAndDm, searchQuery, viewMode, selectedCampaignId])

  const totalLeadPages = Math.max(1, Math.ceil(filteredItems.length / leadPageSize))
  const safeLeadPage = Math.min(leadPage, totalLeadPages)
  const pagedFilteredItems = useMemo(() => {
    const start = (safeLeadPage - 1) * leadPageSize
    return filteredItems.slice(start, start + leadPageSize)
  }, [filteredItems, safeLeadPage, leadPageSize])

  const groupedLeads: VideoLeadGroup[] = useMemo(() => {
    const groupMap = new Map<string, VideoLeadGroup>()
    const groupOrder: string[] = []
    for (const it of pagedFilteredItems) {
      const key = it.aweme_id || (it.room_id ? `room:${it.room_id}` : 'other')
      let g = groupMap.get(key)
      if (!g) {
        const isRoom = !it.aweme_id && Boolean(it.room_id)
        const title = it.aweme_id
          ? it.aweme_desc || it.video_title || `抖音视频 ${it.aweme_id}`
          : isRoom
            ? it.room_title || `直播间 ${it.room_id}`
            : '其他来源线索'
        g = {
          key,
          awemeId: it.aweme_id,
          roomId: it.room_id,
          title,
          authorName: it.aweme_author,
          authorUrl: it.author_url,
          videoUrl: it.video_url,
          cover: it.aweme_cover,
          commentCount: it.aweme_comment_count,
          diggCount: it.aweme_digg_count,
          items: [],
          repliedCount: it.aweme_id ? (videoLeadStats[it.aweme_id]?.replied ?? 0) : 0,
        }
        groupMap.set(key, g)
        groupOrder.push(key)
      } else {
        if (!g.authorName && it.aweme_author) g.authorName = it.aweme_author
        if (!g.authorUrl && it.author_url) g.authorUrl = it.author_url
        if (!g.videoUrl && it.video_url) g.videoUrl = it.video_url
        if (!g.cover && it.aweme_cover) g.cover = it.aweme_cover
        if (g.commentCount === undefined && it.aweme_comment_count !== undefined) g.commentCount = it.aweme_comment_count
        if (g.diggCount === undefined && it.aweme_digg_count !== undefined) g.diggCount = it.aweme_digg_count
      }
      g.items.push(it)
      if (!it.aweme_id && ['replied', 'dm_inbound', 'converted'].includes(it.status)) {
        g.repliedCount += 1
      }
    }
    return groupOrder.map((k) => groupMap.get(k)!)
  }, [pagedFilteredItems, videoLeadStats])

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

  // ---------------- Actions ----------------
  const saveCampaignAction = useAction(async (opts?: { nameOverride?: string; createNew?: boolean; riskOverride?: RiskConfig; silent?: boolean }) => {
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
      topic: commentTopic.trim(),
      reply_mode: replyMode,
      script_templates: scriptTemplatesList,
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
    if (!opts?.silent) {
      setNotice({ tone: 'ok', text: opts?.createNew ? '已创建并切换至新获客任务。' : '获客任务与防封配置已保存。' })
    }
    return { id: newId || selectedCampaignId, raw: resp }
  })

  const switchRunMode = useAction(async (nextDryRun: boolean) => {
    if (!nextDryRun && riskConfig.dry_run) {
      const ok = window.confirm(
        !showDetails
          ? '确认切换为「正式发布模式」？\n\n切换后，点击发布按钮将按安全节奏向抖音真实发表评论。'
          : isAdmin
            ? '确认从「测试演练模式」切换为「真实发评模式」？\n\n确认后将同步开启全局写总闸 (security.allow_write=true) 与评论真实发送总开关 (comment_ai.dry_run=false)，并将当前任务切换为真实发评模式。点击发布按钮将在防封限额与随机间隔内向抖音真实提交公开评论。'
            : '确认从「测试演练模式」切换为「真实发评模式」？\n\n切换后，当前任务将尝试提交真实评论（仍需管理员开启系统全局写总闸与评论真实发送总开关方可真发）。',
      )
      if (!ok) return null
    }
    const nextRisk = { ...syncRiskFromInputs(), dry_run: nextDryRun }
    if (isAdmin) {
      const r = await api.patch<{
        ok?: boolean
        error?: string
        results?: Array<{ ok?: boolean; error?: string }>
      }>('/api/settings', {
        patch: {
          'security.allow_write': !nextDryRun,
          'comment_ai.dry_run': nextDryRun,
        },
        confirm: true,
      })
      assertOk(r, '切换全局评论发送总闸失败')
      const failedItem = (r.results ?? []).find((x) => x.ok === false)
      if (failedItem) {
        throw new ApiError(400, failedItem.error || '切换全局评论发送开关未生效')
      }
    }
    setRiskConfig(nextRisk)
    if (selectedCampaignId) {
      await saveCampaignAction.run({ riskOverride: nextRisk, silent: true })
    }
    funnelQ.reload()
    campaignsQ.reload()
    if (nextDryRun) {
      setNotice({
        tone: 'info',
        text: !showDetails
          ? '已切回「🧪 演练预览模式」：发布操作仅做预览检查，不会向抖音真实发评。'
          : isAdmin
            ? '已切回「🧪 测试演练模式」：已同步关闭真实发评总开关 (comment_ai.dry_run=true, allow_write=false) 并开启任务演练保护。'
            : '已切换为「🧪 测试演练模式」：所有发布操作仅做风控校验与模拟预览，不会真实向抖音发评。',
      })
    } else if (isAdmin) {
      setNotice({
        tone: 'warn',
        text: !showDetails
          ? '已开启「🚀 正式发布模式」：点击发布后将按安全节奏向抖音真实发表评论。'
          : '已开启「🚀 真实发评模式」：全局写总闸 (allow_write=true) 与评论真发总开关 (comment_ai.dry_run=false) 已同步生效，将按防封节奏真实提交评论。',
      })
    } else if (!gates.comment_real_send_enabled) {
      setNotice({
        tone: 'warn',
        text: !showDetails
          ? '当前已切至正式发布状态，但真实发评权限需管理员开启后方可生效。'
          : '当前任务已关闭演练标记，但系统全局评论真实发送总开关仍由管理员锁定，需管理员开启后方可真实发评。',
      })
    } else {
      setNotice({
        tone: 'warn',
        text: !showDetails
          ? '已开启「🚀 正式发布模式」：点击发布后将按安全节奏向抖音真实发表评论。'
          : '已切换为「🚀 真实发评模式」：点击发布将在防封配额与随机间隔内真实提交公开评论。',
      })
    }
    return nextDryRun
  })

  const toggleGlobalAllowWrite = useAction(async (nextVal: boolean) => {
    if (nextVal) {
      const ok = window.confirm(
        '确认开启系统全局真实发评总闸（security.allow_write=true 且 comment_ai.dry_run=false）？\n\n开启后关闭演练模式的任务与批量发评操作将允许向抖音执行真实发评。',
      )
      if (!ok) return null
    }
    const r = await api.patch<{
      ok?: boolean
      error?: string
      results?: Array<{ ok?: boolean; error?: string }>
    }>('/api/settings', {
      patch: {
        'security.allow_write': nextVal,
        'comment_ai.dry_run': !nextVal,
      },
      confirm: true,
    })
    assertOk(r, '切换全局评论真实发送总闸失败')
    const failedItem = (r.results ?? []).find((x) => x.ok === false)
    if (failedItem) {
      throw new ApiError(400, failedItem.error || '切换全局评论真实发送开关未生效')
    }
    funnelQ.reload()
    campaignsQ.reload()
    setNotice({
      tone: nextVal ? 'warn' : 'ok',
      text: nextVal
        ? '已开启全局真实发评总闸 (allow_write=true, comment_ai.dry_run=false)，关闭任务演练模式即可真实发评。'
        : '已重新锁定全局真实发评总闸 (allow_write=false, comment_ai.dry_run=true)，全面拦截真实发评写入。',
    })
    return nextVal
  })

  const applyPresetConfig = useCallback((target: LeadPreset) => {
    const kws = target.keywords.length > 0 ? target.keywords : RIDE_HAILING_KEYWORDS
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
    setNotice({ tone: 'info', text: `已套用「${target.name}」预设（共 ${kws.length} 个关键词）。` })
  }, [])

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
    applyPresetConfig({ ...target, keywords: kws })
    setNotice({ tone: 'info', text: `已载入网约车行业精准词库（共 ${kws.length} 个招募关键词）与拟人顾问人设。` })
    return target
  })

  const discoverVideosAction = useAction(async (opts?: DiscoverTriggerOpts) => {
    clearAllErrorsRef.current()
    const isAppend = Boolean(opts?.append)
    const effectiveKeywords = priorityKeywords.length ? priorityKeywords : keywordsList
    if (!effectiveKeywords.length && !targetAwemesList.length) {
      setContinuousLoading(false)
      throw new ApiError(400, '请先填写检索关键词或指定视频链接后再搜索相关视频。')
    }

    let gen = discoverGenerationRef.current
    if (!isAppend) {
      gen = ++discoverGenerationRef.current
      setHasDiscovered(true)
      setVideoPoolCollapsed(false)
      setVideoPage(1)
      setContinuousCap(200)
      setDiscoverBatchCount(0)
      setDiscoverCursor(null)
      const shouldStartLoop = opts?.autoStartContinuous ?? autoContinuousOnDiscover
      setContinuousLoading(shouldStartLoop)
    }

    const st = discoverStateRef.current
    const maxKw = parseIntInput(discoverMaxKeywords, 4, 1)
    const daysVal = parseIntInput(discoverDays, 0, 0)
    const minRelVal = parseIntInput(minRelevanceFilter, 45, 0)
    const pageToSend = isAppend ? st.batchCount + 1 : 1
    const cursorToSend = isAppend ? st.cursor : null
    const seenIdsToSend = isAppend ? st.videos.map((v) => v.aweme_id) : []

    let resp: DiscoverVideosResp
    try {
      resp = await api.post<DiscoverVideosResp>(
        '/api/leads/videos/discover',
        {
          account_id: accountId || undefined,
          campaign_id: selectedCampaignId || undefined,
          keywords: effectiveKeywords.length ? effectiveKeywords : undefined,
          target_aweme_ids: targetAwemesList.length ? targetAwemesList : undefined,
          max_keywords: maxKw,
          max_videos_per_kw: 10,
          sort_by: discoverSortBy,
          min_comments: 0,
          days: daysVal,
          min_relevance: minRelVal,
          page: pageToSend,
          page_size: videoPageSize,
          cursor: cursorToSend,
          seen_aweme_ids: seenIdsToSend.length ? seenIdsToSend : undefined,
        },
        scope,
        45000,
      )
    } catch (err) {
      setContinuousLoading(false)
      throw err
    }

    if (gen !== discoverGenerationRef.current) return null
    assertOk(resp, '搜索相关视频失败')

    const incoming = normalizeDiscoveredVideos(resp.videos)
    let nextPool: DiscoveredVideo[]
    let addedCount = incoming.length
    if (!isAppend) {
      nextPool = incoming
    } else {
      const existingIds = new Set(st.videos.map((v) => v.aweme_id))
      const fresh = incoming.filter((v) => !existingIds.has(v.aweme_id))
      addedCount = fresh.length
      nextPool = [...st.videos, ...fresh]
    }

    const nextHasMore = Boolean(resp.has_more)
    const nextCursor = resp.next_cursor ?? null
    const nextBatchCount = isAppend ? st.batchCount + 1 : 1
    const highCountInPool = nextPool.filter((v) => getVideoRelevanceMeta(v).tier === 'high').length

    setDiscoveredVideos(nextPool)
    setDiscoverCursor(nextCursor)
    setDiscoverHasMore(nextHasMore)
    setDiscoverBatchCount(nextBatchCount)
    setDiscoverStats((prev) => ({
      totalKeywords: resp.total_keywords ?? (effectiveKeywords.length || prev.totalKeywords),
      exhaustedKeywords: resp.exhausted_keywords_count ?? (nextCursor?.exhausted_kws?.length ?? prev.exhaustedKeywords),
      filteredIrrelevant: isAppend
        ? prev.filteredIrrelevant + (resp.filtered_irrelevant ?? 0)
        : (resp.filtered_irrelevant ?? 0),
    }))
    setDiscoverMeta((prev) => {
      const prevKws = isAppend && prev ? prev.keywordsTried : []
      const mergedKws = [...new Set([...prevKws, ...(Array.isArray(resp.keywords_tried) ? resp.keywords_tried : [])])]
      return {
        keywordsTried: mergedKws,
        verifyCheck: Boolean(resp.verify_check),
        warnings: Array.isArray(resp.warnings) ? resp.warnings : [],
      }
    })

    if (!isAppend) {
      const autoPick: Record<string, boolean> = {}
      const preferred = [
        ...nextPool.filter((v) => getVideoRelevanceMeta(v).tier === 'high'),
        ...nextPool.filter((v) => getVideoRelevanceMeta(v).tier !== 'high'),
      ]
      const pickCount = Math.min(3, preferred.length)
      for (let i = 0; i < pickCount; i++) {
        autoPick[preferred[i].aweme_id] = true
      }
      setSelectedVideoIds(autoPick)
    }

    if (opts?.targetPageAfterLoad) {
      const nextTotalPages = Math.max(1, Math.ceil(nextPool.length / videoPageSize))
      setVideoPage(Math.min(opts.targetPageAfterLoad, nextTotalPages))
    }

    if (resp.verify_check) {
      setContinuousLoading(false)
      setNotice({
        tone: 'warn',
        text: `已累计发现 ${nextPool.length} 个视频，但搜索接口触发了抖音安全验证 (verify_check)，已自动暂停加载；建议前往「账号中心」验证或使用指定视频链接。`,
      })
    } else if (!nextHasMore && isAppend) {
      setContinuousLoading(false)
      setNotice({
        tone: 'ok',
        text: `全部关键词已加载完毕：共累计发现 ${nextPool.length} 个相关视频（高相关 ${highCountInPool} 个），可直接勾选高相关视频提取评论。`,
      })
    } else if (discoverStateRef.current.continuousLoading && nextPool.length >= discoverStateRef.current.continuousCap) {
      setContinuousLoading(false)
      setNotice({
        tone: 'info',
        text: `已累计加载 ${nextPool.length} 个视频（达到单次安全展示上限 ${discoverStateRef.current.continuousCap} 个并自动暂停）；如需继续翻页加载，可点击「继续加载更多」。`,
      })
    } else if (!isAppend) {
      if (nextPool.length > 0) {
        setNotice({
          tone: 'ok',
          text: `已发现 ${nextPool.length} 个候选视频（高相关 ${highCountInPool} 个${resp.filtered_irrelevant ? `，已过滤低相关 ${resp.filtered_irrelevant} 个` : ''}）；支持翻页与持续动态加载，核实关联性后点击底部提取评论。`,
        })
      } else {
        setNotice({
          tone: 'info',
          text: '本批暂未匹配到符合关联度阈值的视频，可放宽关联度过滤（如切为「全部视频」）或点击「加载更多视频」继续检索后续关键词。',
        })
      }
    } else if (addedCount > 0 && !discoverStateRef.current.continuousLoading) {
      setNotice({
        tone: 'ok',
        text: `已加载第 ${nextBatchCount} 批，新增 ${addedCount} 个视频（累计 ${nextPool.length} 个，其中高相关 ${highCountInPool} 个）。`,
      })
    } else if (isAppend && addedCount === 0 && !discoverStateRef.current.continuousLoading) {
      setNotice({
        tone: 'info',
        text: `第 ${nextBatchCount} 批暂未新增视频（均为重复或低于当前关联度阈值），游标已推进，可继续加载或放宽关联度过滤。`,
      })
    }

    return resp
  })

  const scanAction = useAction(async (opts?: ScanTriggerOpts) => {
    clearAllErrorsRef.current()
    let cid = selectedCampaignId
    if (!cid) {
      const saved = await saveCampaignAction.run({ createNew: true, silent: true })
      cid = saved?.id ?? ''
    } else {
      await saveCampaignAction.run({ silent: true })
    }
    if (!cid) {
      throw new ApiError(400, '未能创建或识别活动 ID，请先填写任务名称并保存。')
    }

    const targetedVideos = opts?.selectedVideos?.filter((v) => Boolean(v.aweme_id)) ?? []
    const isTargeted = targetedVideos.length > 0
    const commentsLimit = parseIntInput(commentsPerVideo, 60, 10)
    const ipFilterVal = scanIpFilter.trim() || undefined

    const commonEnhancements = {
      match_mode: matchMode,
      comments_per_video: commentsLimit,
      ip_filter: ipFilterVal,
      time_budget_s: 75,
      only_high_relevance: onlyHighRelevance,
      min_relevance_score: onlyHighRelevance ? 65 : 0,
      comment_cursors: opts?.commentCursors,
      auto_generate_drafts: autoDraftOnScan,
    }

    let payload: Record<string, unknown>
    if (isTargeted) {
      const selected_aweme_ids = targetedVideos.map((v) => v.aweme_id)
      const video_meta: Record<
        string,
        {
          desc?: string
          author_name?: string
          author_sec_uid?: string
          cover?: string
          create_time?: number
          comment_count?: number
          digg_count?: number
          source_type?: string
          relevance_score?: number
        }
      > = {}
      for (const v of targetedVideos) {
        video_meta[v.aweme_id] = {
          desc: v.desc || undefined,
          author_name: v.author_name || undefined,
          author_sec_uid: v.author_sec_uid || undefined,
          cover: v.cover || undefined,
          create_time: v.create_time,
          comment_count: v.comment_count,
          digg_count: v.digg_count,
          source_type: v.source_type || 'video_search',
          relevance_score: v.relevance_score,
        }
      }
      payload = {
        account_id: accountId || undefined,
        selected_aweme_ids,
        video_meta,
        keywords: keywordsList,
        exclude_keywords: excludeList,
        ...commonEnhancements,
      }
    } else {
      const modes = selectedSources.length ? selectedSources : ['video_search', 'video_targets']
      payload = {
        account_id: accountId || undefined,
        keywords: keywordsList,
        exclude_keywords: excludeList,
        source_modes: modes,
        sources: modes,
        target_aweme_ids: targetAwemesList,
        target_awemes: targetAwemesList,
        room_id: targetRoomsList[0] || undefined,
        target_rooms: targetRoomsList,
        ...commonEnhancements,
      }
    }

    let resp: ScanResp
    try {
      resp = await api.post<ScanResp>(
        `/api/leads/campaigns/${encodeURIComponent(cid)}/scan`,
        payload,
        scope,
        120000,
      )
    } catch (err) {
      if (err instanceof ApiError && err.status === 0) {
        itemsQ.reload()
        funnelQ.reload()
        setNotice({
          tone: 'warn',
          text: '本次抓取请求超时或连接中断，但中断前已写入数据库的线索均已自动保留并刷新，请查看下方线索队列；如需继续深挖，建议减少单次勾选视频数后重试。',
        })
        throw new ApiError(
          0,
          '抓取等待超时或连接中断（已捕获线索已自动保留并刷新）',
          [
            err.message,
            '中断前已经入库的线索不会丢失，线索列表已自动触发刷新。',
            '建议每次勾选 2~4 个视频、单视频拉取 30~60 条评论以获得更稳定的响应速度。',
          ],
          'network',
        )
      }
      throw err
    }

    assertOk(resp, '线索扫描失败')
    if (resp.comment_cursors && typeof resp.comment_cursors === 'object') {
      setVideoCommentCursors((prev) => ({ ...prev, ...resp.comment_cursors }))
    }
    setLastScanResult(resp)
    itemsQ.reload()
    funnelQ.reload()
    const insertedCnt = resp.inserted ?? resp.new_leads ?? resp.matched ?? resp.matched_leads ?? 0
    const highInserted = resp.high_relevance_inserted
    const autoDrafted = resp.auto_drafted
    const extraParts = [
      highInserted !== undefined ? `其中高相关 ${highInserted} 条` : '',
      resp.filtered_low_relevance ? `过滤低相关 ${resp.filtered_low_relevance} 条` : '',
      autoDrafted ? `已自动生成 AI 草稿 ${autoDrafted} 条` : '',
    ]
      .filter(Boolean)
      .join('，')
    setNotice({
      tone: resp.partial ? 'warn' : 'ok',
      text: resp.partial
        ? `已完成部分深挖（触发安全时间预算提前返回）：扫描 ${resp.scanned_videos ?? targetedVideos.length} 个视频、${resp.scanned_comments ?? 0} 条评论，新增 ${insertedCnt} 条线索${extraParts ? `（${extraParts}）` : ''}，均已入库。`
        : `评论提取完成：扫描 ${resp.scanned_videos ?? targetedVideos.length} 个视频、${resp.scanned_comments ?? 0} 条评论，新增线索 ${insertedCnt} 条${extraParts ? `（${extraParts}）` : ''}。`,
    })
    return resp
  })

  const loadMoreItemsAction = useAction(async () => {
    const resp = await api.get<unknown>('/api/leads/items', {
      ...(scope ?? {}),
      campaign_id: selectedCampaignId || undefined,
      limit: 200,
      offset: allItems.length,
    })
    const rec = asRecord(resp)
    const more = normalizeLeadItems(resp)
    setExtraLeadItems((prev) => {
      const seen = new Set(prev.map((x) => x.id))
      const merged = [...prev]
      for (const it of more) {
        if (!seen.has(it.id)) {
          seen.add(it.id)
          merged.push(it)
        }
      }
      return merged
    })
    setExtraItemsMeta({
      total: asOptNum(rec.total),
      hasMore: asBool(rec.has_more, false),
    })
    return more
  })

  const draftAction = useAction(async (itemIds: string[], rewrite = false) => {
    if (replyMode === 'template_batch' && scriptTemplatesList.length === 0) {
      throw new ApiError(
        400,
        '请先为该主题配置至少 1 条话术模板（可点击「✨ 按主题载入示例话术」快速填充）。',
      )
    }
    const resp = await api.post<GenerateDraftsResp>(
      '/api/leads/generate-drafts',
      {
        account_id: accountId || undefined,
        campaign_id: selectedCampaignId || undefined,
        lead_ids: toLeadIds(itemIds),
        item_ids: itemIds,
        persona,
        topic: commentTopic.trim() || undefined,
        reply_mode: replyMode,
        script_templates: scriptTemplatesList,
        rewrite,
      },
      scope,
      120000,
    )
    assertOk(resp, replyMode === 'template_batch' ? '按主题话术填充草稿失败' : 'AI 生成回复草稿失败')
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
    setNotice({
      tone: 'ok',
      text:
        replyMode === 'template_batch'
          ? `已按主题话术库轮播填充 ${resp.generated ?? itemIds.length} 条回复草稿。`
          : `已完成 ${resp.generated ?? itemIds.length} 条${commentTopic.trim() ? `「${commentTopic.trim()}」主题 ` : ''}拟人回复草稿生成。`,
    })
    return resp
  })

  const batchCommentPreviewAction = useAction(async (targetVideos: DiscoveredVideo[]) => {
    if (!targetVideos.length) {
      throw new ApiError(400, '请先勾选至少 1 个目标视频。')
    }
    const topicTrim = commentTopic.trim()
    if (replyMode === 'template_batch' && scriptTemplatesList.length === 0) {
      throw new ApiError(400, '请先为该主题配置至少 1 条话术模板，再生成演练预览。')
    }
    if (replyMode === 'ai_topic' && !topicTrim) {
      throw new ApiError(400, '使用「主题 AI 自动生成」评论他人视频时，请先填写评论主题。')
    }
    setBatchSendReport(null)
    const resp = await api.post<BatchVideoCommentResp>(
      '/api/leads/videos/batch-comment',
      {
        account_id: accountId || undefined,
        campaign_id: selectedCampaignId || undefined,
        videos: targetVideos.map((v) => ({
          aweme_id: v.aweme_id,
          desc: v.desc,
          title: v.desc,
          author_name: v.author_name || '',
          matched_keywords: v.matched_keywords ?? [],
        })),
        topic: topicTrim,
        reply_mode: replyMode,
        script_templates: scriptTemplatesList,
        dry_run: true,
        confirm: false,
        pace_sleep: false,
      },
      scope,
      120000,
    )
    assertOk(resp, '生成批量评论演练预览失败')
    const list = Array.isArray(resp.items) ? resp.items : Array.isArray(resp.results) ? resp.results : []
    setBatchPreviewItems(list)
    const edits: Record<string, string> = {}
    for (const it of list) {
      if (it.aweme_id && it.comment_text) {
        edits[it.aweme_id] = it.comment_text
      }
    }
    setBatchCustomEdits(edits)
    setNotice({
      tone: 'info',
      text: `已为 ${list.length} 个他人视频生成演练预览评论（未向抖音真实提交），可逐条微调后再批量发送。`,
    })
    return resp
  })

  const batchCommentSendAction = useAction(async (targetVideos: DiscoveredVideo[]) => {
    if (!targetVideos.length) {
      throw new ApiError(400, '请先勾选至少 1 个目标视频。')
    }
    const topicTrim = commentTopic.trim()
    const customTexts: Record<string, string> = {}
    for (const v of targetVideos) {
      const edited = (batchCustomEdits[v.aweme_id] ?? '').trim()
      if (edited) customTexts[v.aweme_id] = edited
    }
    const allHaveCustom = targetVideos.every((v) => Boolean(customTexts[v.aweme_id]))
    if (!allHaveCustom) {
      if (replyMode === 'template_batch' && scriptTemplatesList.length === 0) {
        throw new ApiError(400, '请先为该主题配置至少 1 条话术模板或先生成演练预览。')
      }
      if (replyMode === 'ai_topic' && !topicTrim) {
        throw new ApiError(400, '请先填写评论主题后再执行批量发送。')
      }
    }
    const risk = syncRiskFromInputs()
    const ok = window.confirm(
      !showDetails
        ? `确认向选中的 ${targetVideos.length} 个视频发表公开评论？\n\n主题：${topicTrim || '（按自定义内容）'}\n系统将按安全间隔逐条发送。`
        : `确认向选中的 ${targetVideos.length} 个他人视频真实批量发表公开评论？\n\n` +
            `主题：${topicTrim || '（按自定义话术）'}\n` +
            `模式：${replyMode === 'template_batch' ? '主题话术库轮播' : '主题 AI 自动生成'}\n` +
            `防封节奏：随机间隔 ${risk.min_interval_s}~${risk.max_interval_s}s，受全局写总闸与评论真发总开关保护。`,
    )
    if (!ok) return null
    const timeoutMs = Math.min(
      900000,
      Math.max(120000, targetVideos.length * (Math.min(120, risk.max_interval_s) + 15) * 1000),
    )
    const resp = await api.post<BatchVideoCommentResp>(
      '/api/leads/videos/batch-comment',
      {
        account_id: accountId || undefined,
        campaign_id: selectedCampaignId || undefined,
        videos: targetVideos.map((v) => ({
          aweme_id: v.aweme_id,
          desc: v.desc,
          title: v.desc,
          author_name: v.author_name || '',
          matched_keywords: v.matched_keywords ?? [],
        })),
        topic: topicTrim,
        reply_mode: replyMode,
        script_templates: scriptTemplatesList,
        dry_run: false,
        confirm: true,
        pace_sleep: true,
        custom_texts: Object.keys(customTexts).length ? customTexts : undefined,
      },
      scope,
      timeoutMs,
    )
    assertOk(resp, '批量发送视频评论失败')
    setBatchSendReport(resp)
    funnelQ.reload()
    campaignsQ.reload()
    const sentCnt = resp.sent ?? resp.published ?? 0
    setNotice({
      tone: (resp.failed ?? 0) > 0 ? 'warn' : 'ok',
      text: `批量给他人视频发评完成：成功 ${sentCnt} 条，跳过 ${resp.skipped ?? 0} 条，失败 ${resp.failed ?? 0} 条。`,
    })
    return resp
  })

  const validateBatchCommentBeforeRun = useCallback(
    (forSend: boolean): boolean => {
      batchCommentPreviewAction.clear()
      batchCommentSendAction.clear()
      if (!batchCommentVideos.length) {
        const msg = '请先勾选至少 1 个目标视频。'
        setBatchFormWarn(msg)
        toast.warn(msg)
        return false
      }
      const topicTrim = commentTopic.trim()
      if (forSend) {
        const allHaveCustom = batchCommentVideos.every((v) => Boolean((batchCustomEdits[v.aweme_id] ?? '').trim()))
        if (allHaveCustom) {
          setBatchFormWarn('')
          return true
        }
      }
      if (replyMode === 'ai_topic' && !topicTrim) {
        const msg = '请先在上方填写「评论主题」，例如：网约车租车避坑指南'
        setBatchFormWarn(msg)
        toast.warn(msg)
        batchTopicInputRef.current?.focus()
        return false
      }
      if (replyMode === 'template_batch' && scriptTemplatesList.length === 0) {
        const msg = !topicTrim
          ? '请先在上方填写「评论主题」或添加至少 1 条话术模板（可点击「载入示例话术」）'
          : '请先添加至少 1 条话术模板（可点击下方「✨ 按主题载入示例话术」快速填充）'
        setBatchFormWarn(msg)
        toast.warn(msg)
        if (!topicTrim) batchTopicInputRef.current?.focus()
        return false
      }
      setBatchFormWarn('')
      return true
    },
    [
      batchCommentPreviewAction.clear,
      batchCommentSendAction.clear,
      batchCommentVideos,
      batchCustomEdits,
      commentTopic,
      replyMode,
      scriptTemplatesList.length,
    ],
  )

  const openBatchCommentModal = useCallback(
    (videos: DiscoveredVideo[]) => {
      if (!videos.length) return
      batchCommentPreviewAction.clear()
      batchCommentSendAction.clear()
      setBatchFormWarn('')
      setBatchCommentVideos(videos)
      setBatchPreviewItems([])
      setBatchCustomEdits({})
      setBatchSendReport(null)
      setBatchCommentOpen(true)
    },
    [batchCommentPreviewAction.clear, batchCommentSendAction.clear],
  )

  const insertTemplatePlaceholder = useCallback((token: string) => {
    setBatchFormWarn('')
    setScriptTemplatesText((prev) => {
      if (!prev.trim()) return token
      return prev.endsWith('\n') || prev.endsWith(' ') ? `${prev}${token}` : `${prev}${token}`
    })
  }, [])

  const fillSampleTopicScripts = useCallback(() => {
    const samples = buildSampleTopicScripts(commentTopic)
    setScriptTemplatesText(samples.join('\n'))
    setBatchFormWarn('')
    batchCommentPreviewAction.clear()
    batchCommentSendAction.clear()
    setNotice({
      tone: 'info',
      text: `已载入 ${samples.length} 条围绕「${commentTopic.trim() || '{主题}'}」的合规自然示例话术，可直接微调后轮播批量发送。`,
    })
  }, [commentTopic, batchCommentPreviewAction.clear, batchCommentSendAction.clear])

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
    const publishTimeoutMs = dryRun
      ? 60000
      : Math.min(
          900000,
          Math.max(120000, validItems.length * (Math.min(120, risk.max_interval_s) + 10) * 1000),
        )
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
      publishTimeoutMs,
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

  discoverStateRef.current = {
    videos: discoveredVideos,
    cursor: discoverCursor,
    hasMore: discoverHasMore,
    batchCount: discoverBatchCount,
    busy: discoverVideosAction.busy,
    continuousLoading,
    continuousCap,
    verifyCheck: Boolean(discoverMeta?.verifyCheck),
  }

  const clearAllErrors = useCallback(() => {
    saveCampaignAction.clear()
    switchRunMode.clear()
    toggleGlobalAllowWrite.clear()
    loadPresetLibrary.clear()
    discoverVideosAction.clear()
    scanAction.clear()
    loadMoreItemsAction.clear()
    draftAction.clear()
    batchCommentPreviewAction.clear()
    batchCommentSendAction.clear()
    publishAction.clear()
    statusAction.clear()
    hookAction.clear()
    syncImAction.clear()
  }, [
    saveCampaignAction.clear,
    switchRunMode.clear,
    toggleGlobalAllowWrite.clear,
    loadPresetLibrary.clear,
    discoverVideosAction.clear,
    scanAction.clear,
    loadMoreItemsAction.clear,
    draftAction.clear,
    batchCommentPreviewAction.clear,
    batchCommentSendAction.clear,
    publishAction.clear,
    statusAction.clear,
    hookAction.clear,
    syncImAction.clear,
  ])
  clearAllErrorsRef.current = clearAllErrors

  const clearDiscoveredPool = useCallback(() => {
    discoverGenerationRef.current += 1
    lastStreamTriggerRef.current = 0
    setContinuousLoading(false)
    setDiscoveredVideos([])
    setDiscoverCursor(null)
    setDiscoverHasMore(false)
    setDiscoverBatchCount(0)
    setDiscoverStats({ totalKeywords: 0, exhaustedKeywords: 0, filteredIrrelevant: 0 })
    setVideoPage(1)
    setContinuousCap(200)
    setSelectedVideoIds({})
    setHasDiscovered(false)
    setDiscoverMeta(null)
    setVideoPoolCollapsed(false)
  }, [])

  useEffect(() => {
    clearDiscoveredPool()
    setVideoCommentCursors({})
    clearAllErrors()
    setLastScanResult(null)
    setIpFilter('all')
    setIntentTagFilter('all')
    setOnlyHighScoreLeads(false)
    setOnlyReplyAndDm(false)
    setLeadPage(1)
  }, [selectedCampaignId, accountId, clearAllErrors, clearDiscoveredPool])

  // 持续动态加载循环（安全 2.8s 节奏，异常/验证/触顶/卸载自动清理）
  useEffect(() => {
    if (!continuousLoading) return
    if (!discoverHasMore || discoverMeta?.verifyCheck || discoveredVideos.length >= continuousCap) {
      setContinuousLoading(false)
      return
    }
    if (discoverVideosAction.busy || discoverVideosAction.error) return

    const timer = window.setTimeout(() => {
      void discoverVideosAction.run({ append: true })
    }, 2800)
    return () => window.clearTimeout(timer)
  }, [
    continuousLoading,
    discoverHasMore,
    discoverMeta?.verifyCheck,
    discoveredVideos.length,
    continuousCap,
    discoverVideosAction.busy,
    discoverVideosAction.error,
    discoverVideosAction.run,
  ])

  // 瀑布流连续浏览模式：底部哨兵自动触发下一页加载（持续加载运行中交由定时器接管；1800ms 冷却防 0ms 连发）
  useEffect(() => {
    if (activeStep !== 'videos' || videoBrowseMode !== 'stream' || videoPoolCollapsed || !hasDiscovered) return
    const el = streamSentinelRef.current
    if (!el || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((e) => e.isIntersecting)) return
        const st = discoverStateRef.current
        if (
          st.continuousLoading ||
          st.busy ||
          !st.hasMore ||
          st.verifyCheck ||
          st.videos.length >= st.continuousCap
        ) {
          return
        }
        const now = Date.now()
        if (now - lastStreamTriggerRef.current < 1800) return
        lastStreamTriggerRef.current = now
        void discoverVideosAction.run({ append: true }).finally(() => {
          lastStreamTriggerRef.current = Date.now()
        })
      },
      { rootMargin: '160px' },
    )
    observer.observe(el)
    return () => observer.disconnect()
  }, [
    activeStep,
    videoBrowseMode,
    videoPoolCollapsed,
    hasDiscovered,
    discoveredVideos.length,
    discoverHasMore,
    discoverVideosAction.run,
  ])

  const refreshAll = useCallback(() => {
    clearAllErrors()
    presetsQ.reload()
    campaignsQ.reload()
    itemsQ.reload()
    funnelQ.reload()
  }, [clearAllErrors, presetsQ.reload, campaignsQ.reload, itemsQ.reload, funnelQ.reload])

  const toggleVideoSelection = useCallback((awemeId: string) => {
    setSelectedVideoIds((prev) => ({ ...prev, [awemeId]: !prev[awemeId] }))
  }, [])

  const selectAllVideos = useCallback(() => {
    const next: Record<string, boolean> = {}
    for (const v of discoveredVideos) next[v.aweme_id] = true
    setSelectedVideoIds(next)
  }, [discoveredVideos])

  const selectHighRelevanceVideos = useCallback(() => {
    const next: Record<string, boolean> = {}
    for (const v of highRelVideos) next[v.aweme_id] = true
    setSelectedVideoIds(next)
    setNotice({ tone: 'info', text: `已精准选中全部 ${highRelVideos.length} 个高相关视频（≥70分）。` })
  }, [highRelVideos])

  const invertVideoSelection = useCallback(() => {
    setSelectedVideoIds((prev) => {
      const next: Record<string, boolean> = {}
      for (const v of discoveredVideos) next[v.aweme_id] = !prev[v.aweme_id]
      return next
    })
  }, [discoveredVideos])

  const handleNextVideoPage = useCallback(() => {
    if (safeVideoPage < totalVideoPages) {
      setVideoPage((p) => Math.min(totalVideoPages, p + 1))
      return
    }
    if (discoverHasMore && !discoverVideosAction.busy) {
      void discoverVideosAction.run({ append: true, targetPageAfterLoad: safeVideoPage + 1 })
    }
  }, [safeVideoPage, totalVideoPages, discoverHasMore, discoverVideosAction.busy, discoverVideosAction.run])

  const handleResumeBeyondCap = useCallback(() => {
    setContinuousCap((prev) => prev + 200)
    setContinuousLoading(true)
  }, [])

  const handleCopyDmOpener = useCallback((opener: string) => {
    if (!opener) return
    copyText(opener)
    setNotice({ tone: 'ok', text: '已复制私信破冰话术，可直接前往私信窗口发送。' })
  }, [])

  const handleExportCsv = useCallback(() => {
    if (!filteredItems.length) return
    exportLeadsCsv(filteredItems, draftEdits, campaignName)
    setNotice({
      tone: 'ok',
      text: `已导出 ${filteredItems.length} 条筛选线索为 UTF-8 CSV 文件（可直接用 Excel 打开跟进）。`,
    })
  }, [filteredItems, draftEdits, campaignName])

  const toggleGroupCollapsed = useCallback((groupKey: string) => {
    setCollapsedGroups((prev) => ({ ...prev, [groupKey]: !prev[groupKey] }))
  }, [])

  const handleStepChange = useCallback((next: RadarStep) => {
    setActiveStep(next)
    window.setTimeout(() => {
      const el = stageTopRef.current
      if (!el) return
      const rect = el.getBoundingClientRect()
      if (rect.top < 0) {
        el.scrollIntoView({ behavior: 'smooth', block: 'start' })
      }
    }, 40)
  }, [])

  const openAntiBanPanel = useCallback(() => {
    setActiveStep('reply')
    setHooksRiskTab('risk')
    setShowHooksRiskPanel(true)
    window.setTimeout(() => {
      hooksRiskRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    }, 80)
  }, [])

  const openHooksPanel = useCallback(() => {
    setActiveStep('reply')
    setHooksRiskTab('hooks')
    setShowHooksRiskPanel(true)
    window.setTimeout(() => {
      hooksRiskRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    }, 80)
  }, [])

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
      setActiveStep(accountId ? 'videos' : 'task')
      setNotice({
        tone: 'ok',
        text: accountId
          ? '⚡ 已一键生成网约车招募闭环方案（40个精准词库 + 拟人顾问人设 + 主页钩子 + 5道防封演练闸门），已进入第 2 步，可直接搜索并勾选高相关目标视频！'
          : '⚡ 已一键生成网约车招募闭环方案（40个精准词库 + 拟人顾问人设 + 主页钩子 + 5道防封演练闸门），请先在右上角选择托管抖音账号以解锁第 2 步！',
      })
    } finally {
      setPlanBusy(false)
    }
  }

  const toggleLeadSelection = (id: string) => {
    setSelectedLeadIds((prev) => ({ ...prev, [id]: !prev[id] }))
  }

  const selectCurrentPageLeads = useCallback(() => {
    setSelectedLeadIds((prev) => {
      const next = { ...prev }
      for (const it of pagedFilteredItems) next[it.id] = true
      return next
    })
  }, [pagedFilteredItems])

  const clearLeadSelection = useCallback(() => {
    setSelectedLeadIds({})
  }, [])

  const selectedLeadCount = useMemo(
    () => filteredItems.filter((it) => selectedLeadIds[it.id]).length,
    [filteredItems, selectedLeadIds],
  )

  const batchTargetLeads = useMemo(() => {
    const picked = filteredItems.filter((it) => selectedLeadIds[it.id])
    if (picked.length) return picked
    return filteredItems.filter((it) => it.status === 'new' || it.status === 'drafted').slice(0, 10)
  }, [filteredItems, selectedLeadIds])

  useEffect(() => {
    if (!showDetails && statusFilter === 'dm_inbound') {
      setStatusFilter('all')
    }
  }, [showDetails, statusFilter])

  const step1Done =
    Boolean(accountId) &&
    (Boolean(selectedCampaignId) || campaigns.length > 0) &&
    (keywordsList.length > 0 || targetAwemesList.length > 0)
  const step2Done = (discoveredVideos.length > 0 && selectedVideoCount > 0) || allItems.length > 0
  const step3Done = allItems.length > 0
  const step4Done = stats.counts.drafted > 0 || stats.replied > 0 || (batchSendReport?.sent ?? 0) > 0
  const step5Done = stats.dmInbound > 0 || stats.converted > 0

  const wizardSteps = useMemo<WizardStepDef<RadarStep>[]>(
    () => [
      {
        id: 'task',
        title: showDetails ? '配置获客任务与词库' : '设置行业与关键词',
        desc: showDetails ? '选账号、存任务、配行业词库' : '选行业或填 2~5 个关键词',
        done: step1Done,
        unlocked: true,
        badge:
          keywordsList.length > 0
            ? `${keywordsList.length} 词`
            : targetAwemesList.length > 0
              ? `${targetAwemesList.length} 链接`
              : '待配置',
        lockReason: showDetails
          ? '请先选择托管账号、保存获客任务并录入至少 1 个关键词或目标视频链接'
          : '请先选择抖音账号并填写关键词后保存',
      },
      {
        id: 'videos',
        title: showDetails ? '动态检索并确认目标视频' : '找目标视频',
        desc: showDetails ? '检索相关视频并勾选高相关目标' : '搜索并勾选精准视频',
        done: step2Done,
        unlocked: step1Done,
        badge:
          selectedVideoCount > 0
            ? `已选 ${selectedVideoCount} 条`
            : discoveredVideos.length > 0
              ? `已找 ${discoveredVideos.length} 条`
              : '待搜索',
        lockReason: showDetails
          ? '请先选择托管账号、保存获客任务并录入至少 1 个关键词或目标视频链接'
          : '请先在第 1 步选择抖音账号并保存关键词',
      },
      {
        id: 'leads',
        title: showDetails ? '深挖高相关评论线索' : '筛选意向客户',
        desc: showDetails ? '提取评论并筛选高意向线索' : '挖评论并挑出高意向客户',
        done: step3Done,
        unlocked: step1Done && step2Done,
        badge: allItems.length > 0 ? `${allItems.length} 线索` : '待提取',
        lockReason: !step1Done
          ? showDetails
            ? '请先选择托管账号、保存获客任务并录入至少 1 个关键词或目标视频链接'
            : '请先在第 1 步选择抖音账号并保存关键词'
          : showDetails
            ? '请先在第 2 步检索视频并勾选至少 1 条高相关目标视频'
            : '请先在第 2 步搜索并勾选至少 1 个目标视频',
      },
      {
        id: 'reply',
        title: showDetails ? '主题话术、主页钩子与安全发评' : '生成回复并发布',
        desc: showDetails ? '配话术与防封参数并安全发布' : '填主题，AI 写好回复一键发',
        done: step4Done,
        unlocked: step1Done && step2Done && step3Done,
        badge:
          stats.replied > 0
            ? `已回复 ${stats.replied}`
            : stats.counts.drafted > 0
              ? `待发送 ${stats.counts.drafted}`
              : '待生成',
        lockReason: !step1Done
          ? showDetails
            ? '请先选择托管账号、保存获客任务并录入至少 1 个关键词或目标视频链接'
            : '请先在第 1 步选择抖音账号并保存关键词'
          : !step2Done
            ? showDetails
              ? '请先在第 2 步检索视频并勾选至少 1 条高相关目标视频'
              : '请先在第 2 步搜索并勾选至少 1 个目标视频'
            : '请先在第 3 步提取出至少 1 条客户评论线索',
      },
      {
        id: 'funnel',
        title: showDetails ? '私信承接与外呼转化' : '私信跟进与转化',
        desc: showDetails ? '追踪私信回流并移交外呼转化' : '查看回流客户并去私信或外呼',
        optional: false,
        unlocked: step1Done && (allItems.length > 0 || stats.dmInbound > 0 || stats.converted > 0),
        done: step5Done,
        badge:
          stats.converted > 0
            ? `转化 ${stats.converted}`
            : stats.dmInbound > 0
              ? `私信 ${stats.dmInbound}`
              : '待转化',
        lockReason: !step1Done
          ? showDetails
            ? '请先选择托管账号、保存获客任务并录入至少 1 个关键词或目标视频链接'
            : '请先在第 1 步选择抖音账号并保存关键词'
          : '请先在第 4 步生成或发布至少 1 条回复',
      },
    ],
    [
      showDetails,
      step1Done,
      step2Done,
      step3Done,
      step4Done,
      step5Done,
      keywordsList.length,
      targetAwemesList.length,
      selectedVideoCount,
      discoveredVideos.length,
      allItems.length,
      stats.replied,
      stats.counts.drafted,
      stats.converted,
      stats.dmInbound,
    ],
  )

  const scanResult = lastScanResult ?? scanAction.result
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
      width: 170,
      shrink: true,
      render: (r) => {
        const name = r.author_name || r.nickname || r.author_uid || '匿名用户'
        const safePeerUrl = safeExternalUrl(r.peer_url)
        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            {safePeerUrl ? (
              <a
                href={safePeerUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="growth-source-link"
                style={{ fontSize: 13 }}
              >
                {name} ↗
              </a>
            ) : (
              <strong style={{ fontSize: 13 }}>{name}</strong>
            )}
            <div className="hstack" style={{ gap: 4, flexWrap: 'wrap' }}>
              {showDetails && <Badge tone={sourceLabel(r).tone}>{sourceLabel(r).label}</Badge>}
              {r.peer_ip_label && <span className="growth-ip-pill">📍 {r.peer_ip_label}</span>}
            </div>
          </div>
        )
      },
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
          {safeExternalUrl(r.video_url) && (
            <div>
              <a
                href={safeExternalUrl(r.video_url)}
                target="_blank"
                rel="noopener noreferrer"
                className="growth-author-link"
                style={{ fontSize: 11.5 }}
              >
                🎬 {r.aweme_desc || r.video_title || r.aweme_id || '查看原视频'} ↗
              </a>
            </div>
          )}
          {showDetails && r.matched_keywords?.length ? (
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
  const isGlobalCommentReady = gates.allow_write && !gates.comment_ai_dry_run
  const isLiveReady = !riskConfig.dry_run && isGlobalCommentReady
  const heroToneClass = isTestMode ? 'is-test' : isLiveReady ? 'is-live' : 'is-locked'
  const dailyRemaining = Math.max(0, quota.daily_limit - quota.daily_used)
  const simpleVideoCount = discoveredVideos.length > 0 ? discoveredVideos.length : Object.keys(videoLeadStats).length
  const simplePendingReplyCount = stats.counts.new + stats.counts.drafted
  const activePresetId = selectedPresetId || ridePreset?.id || presets[0]?.id || ''
  const activeFilterTabs = showDetails ? FILTER_TABS : SIMPLE_FILTER_TABS

  const runDraftSafely = useCallback(
    (itemIds: string[], rewrite = false) => {
      if (replyMode === 'template_batch' && scriptTemplatesList.length === 0) {
        const msg = '请先填写至少 1 条固定话术模板（可点击「✨ 载入示例」快速填充）'
        toast.warn(msg)
        setNotice({ tone: 'warn', text: msg })
        return
      }
      void draftAction.run(itemIds, rewrite)
    },
    [replyMode, scriptTemplatesList.length, draftAction.run],
  )

  const handleOpenSimpleDm = useCallback(
    (item: LeadItem, dmOpenerText: string) => {
      if (dmOpenerText) {
        copyText(dmOpenerText)
        toast.success('已自动复制破冰私信话术，正在打开私信窗口…')
      }
      navigate(`/interaction?tab=im${item.author_uid ? `&peer=${encodeURIComponent(item.author_uid)}` : ''}`)
    },
    [navigate],
  )

  const headerActions = (
    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
      {activeAccount ? (
        <Badge tone="info">当前账号：{activeAccount.label || activeAccount.account_id}</Badge>
      ) : (
        <Badge tone="warn">未选择抖音账号</Badge>
      )}
      <Button size="sm" onClick={refreshAll} busy={itemsQ.loading || campaignsQ.loading}>
        🔄 {showDetails ? '刷新数据' : '刷新'}
      </Button>
      <Button size="sm" kind="primary" onClick={() => void handleOneClickRideHailingPlan()} busy={planBusy}>
        ⚡ {showDetails ? '一键生成网约车招募方案' : '一键套用网约车方案'}
      </Button>
    </div>
  )

  const renderLeadCard = (item: LeadItem, opts?: { inGroup?: boolean; mode?: 'inspect' | 'reply' }) => {
    const mode = opts?.mode ?? 'reply'
    const inGroup = Boolean(opts?.inGroup)
    const src = sourceLabel(item)
    const stMeta = STATUS_META[item.status] ?? {
      label: item.status || '未知',
      tone: 'neutral' as Tone,
    }
    const simpleStatusLabel =
      item.status === 'drafted'
        ? '待发送'
        : item.status === 'replied'
          ? '已回复'
          : item.status === 'converted'
            ? '已转化'
            : item.status === 'dm_inbound'
              ? '已私信'
              : item.status === 'skipped'
                ? '已跳过'
                : '新线索'
    const score = item.intent_score ?? 60
    const draftVal = draftEdits[item.id] ?? item.draft_reply ?? item.reply_text ?? ''
    const checked = !!selectedLeadIds[item.id]
    const displayName = item.author_name || item.nickname || item.author_uid || '抖音用户'
    const videoTitle = item.aweme_desc || item.video_title || item.room_title || item.aweme_id || '公开内容线索'
    const commentTime = item.comment_create_time || item.created_at || item.updated_at
    const actionMeta = getRecommendedActionMeta(item.recommended_action)
    const dmOpenerText = (item.dm_opener || hookImWelcome || '').trim()

    if (!showDetails) {
      return (
        <div key={item.id} className="simple-lead-card">
          <div className="simple-lead-head">
            <div className="simple-lead-author">
              <input
                type="checkbox"
                checked={checked}
                onChange={() => toggleLeadSelection(item.id)}
                aria-label={`选择客户 ${displayName}`}
              />
              {safeExternalUrl(item.peer_url) ? (
                <a
                  href={safeExternalUrl(item.peer_url)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="growth-peer-link"
                  title="查看客户抖音主页"
                >
                  <span>{displayName}</span>
                  <span aria-hidden="true" style={{ fontSize: 11, opacity: 0.72 }}>
                    ↗
                  </span>
                </a>
              ) : (
                <span>{displayName}</span>
              )}
              {item.peer_ip_label && <span className="growth-ip-pill">📍 {item.peer_ip_label}</span>}
              {mode === 'inspect' ? (
                <span className={`growth-score-pill ${scoreTier(score)}`}>
                  {score >= 75 ? `高意向 ${score}分` : score >= 60 ? '中意向' : '一般意向'}
                </span>
              ) : (
                <Badge tone={stMeta.tone}>{simpleStatusLabel}</Badge>
              )}
            </div>
            <span className="hint">{ago(commentTime)}</span>
          </div>

          {/* 仅在列表平铺视图下显示精简来源视频链接，按视频分组时绝不重复 */}
          {!inGroup && safeExternalUrl(item.video_url) && (
            <div style={{ fontSize: 12, color: 'var(--fg2)' }}>
              来自视频：
              <a
                href={safeExternalUrl(item.video_url)}
                target="_blank"
                rel="noopener noreferrer"
                className="growth-author-link"
                title={videoTitle}
              >
                {videoTitle.length > 42 ? `${videoTitle.slice(0, 42)}…` : videoTitle} ↗
              </a>
            </div>
          )}

          <div className="simple-lead-comment">{item.content || item.comment_text || '—'}</div>

          {mode === 'reply' ? (
            <div className="growth-lead-draft">
              <span className="field-lb">回复内容（可直接修改）</span>
              <Textarea
                rows={2}
                value={draftVal}
                onChange={(val) => setDraftEdits((prev) => ({ ...prev, [item.id]: val }))}
                placeholder="点击「重新生成」让 AI 帮你写回复，或直接输入..."
              />
            </div>
          ) : (
            draftVal.trim() && (
              <div className="hint" style={{ color: 'var(--fg2)' }}>
                📝 已有草稿：{draftVal.trim()}
              </div>
            )
          )}

          {item.published_reply && (
            <div className="hint" style={{ color: 'var(--ok)' }}>
              ✅ 已发送：{item.published_reply}
            </div>
          )}
          {item.error && (
            <div className="hint" style={{ color: 'var(--bad)' }}>
              ❌ 发送未成功：{item.error}
            </div>
          )}

          <div className="simple-lead-actions">
            {mode === 'reply' ? (
              <>
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => void publishAction.run([item])}
                    busy={publishAction.busy}
                    disabled={!draftVal.trim()}
                  >
                    {isTestMode ? '🧪 预览此条' : '🚀 发送此条'}
                  </Button>
                  <Button size="sm" onClick={() => runDraftSafely([item.id], true)} busy={draftAction.busy}>
                    🔄 重新生成
                  </Button>
                </div>
                {item.status !== 'skipped' && (
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => void statusAction.run(item.id, 'skipped')}
                    busy={statusAction.busy}
                  >
                    删除
                  </Button>
                )}
              </>
            ) : (
              <>
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => {
                      setSelectedLeadIds((prev) => ({ ...prev, [item.id]: true }))
                      handleStepChange('reply')
                    }}
                  >
                    ✍️ 去回复
                  </Button>
                  <Button
                    size="sm"
                    title={dmOpenerText ? '自动复制破冰话术并打开私信窗口' : '打开私信窗口'}
                    onClick={() => handleOpenSimpleDm(item, dmOpenerText)}
                  >
                    💬 去私信
                  </Button>
                </div>
                <div className="hstack" style={{ gap: 4, flexWrap: 'wrap' }}>
                  {item.status !== 'converted' && (
                    <Button
                      size="sm"
                      kind="ghost"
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
                </div>
              </>
            )}
          </div>
        </div>
      )
    }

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
            {safeExternalUrl(item.peer_url) ? (
              <a
                href={safeExternalUrl(item.peer_url)}
                target="_blank"
                rel="noopener noreferrer"
                className="growth-peer-link"
                title="查看评论者抖音主页"
              >
                <span>{displayName}</span>
                <span aria-hidden="true" style={{ fontSize: 11, opacity: 0.78 }}>
                  ↗
                </span>
              </a>
            ) : (
              <strong style={{ fontSize: 14, color: 'var(--fg)' }}>{displayName}</strong>
            )}
            {item.peer_ip_label && (
              <span className="growth-ip-pill" title={`评论者 IP 属地：${item.peer_ip_label}`}>
                📍 {item.peer_ip_label}
              </span>
            )}
            <Badge tone={src.tone}>{src.label}</Badge>
            <Badge tone={stMeta.tone}>{stMeta.label}</Badge>
            <span className={`growth-score-pill ${scoreTier(score)}`}>意向 {score} 分</span>
            {actionMeta && <span className={`growth-action-pill ${actionMeta.cls}`}>{actionMeta.label}</span>}
            {item.comment_digg_count !== undefined && item.comment_digg_count > 0 && (
              <span className="growth-metric-chip" title="评论获赞数">
                👍 {fmtNum(item.comment_digg_count)}
              </span>
            )}
          </div>
          <span className="hint" title="评论或入库时间">
            {ago(commentTime)}
          </span>
        </div>

        {/* 仅在列表平铺视图下渲染视频来源溯源条；按视频分组时组头已展示，不再每条重复 */}
        {!inGroup && (
          <div className="growth-source-bar">
            <div className="growth-source-main">
              <span aria-hidden="true">{item.room_id && !item.aweme_id ? '📺' : '🎬'}</span>
              {safeExternalUrl(item.video_url) ? (
                <a
                  href={safeExternalUrl(item.video_url)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="growth-source-link"
                  title={videoTitle}
                >
                  {videoTitle}
                </a>
              ) : (
                <span style={{ color: 'var(--fg)', fontWeight: 500 }}>{videoTitle}</span>
              )}
              {item.aweme_author &&
                (safeExternalUrl(item.author_url) ? (
                  <a
                    href={safeExternalUrl(item.author_url)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="growth-author-link"
                    title="查看视频作者抖音主页"
                  >
                    @{item.aweme_author} ↗
                  </a>
                ) : (
                  <span className="growth-author-link">@{item.aweme_author}</span>
                ))}
              {item.video_relevance_score !== undefined && (
                <span className="growth-metric-chip" title="来源视频与行业词库的关联度评分">
                  视频关联 {Math.round(item.video_relevance_score)}分
                </span>
              )}
              {(item.aweme_comment_count !== undefined || item.aweme_digg_count !== undefined) && (
                <span className="hint" style={{ fontVariantNumeric: 'tabular-nums' }}>
                  {item.aweme_comment_count !== undefined ? `💬 ${fmtNum(item.aweme_comment_count)}` : ''}
                  {item.aweme_comment_count !== undefined && item.aweme_digg_count !== undefined ? ' · ' : ''}
                  {item.aweme_digg_count !== undefined ? `❤️ ${fmtNum(item.aweme_digg_count)}` : ''}
                </span>
              )}
            </div>
            {safeExternalUrl(item.video_url) && (
              <a
                href={safeExternalUrl(item.video_url)}
                target="_blank"
                rel="noopener noreferrer"
                className="growth-source-pill"
                title="在抖音网页版打开原视频核实评论"
              >
                🔗 打开原视频 ↗
              </a>
            )}
          </div>
        )}

        {((item.intent_tags && item.intent_tags.length > 0) ||
          (item.matched_keywords && item.matched_keywords.length > 0) ||
          item.intent_reason) && (
          <div className="growth-kw-chips">
            {item.intent_tags?.map((tag) => (
              <button
                key={tag}
                type="button"
                className="growth-intent-tag"
                title={`点击按意图标签「${tag}」筛选`}
                onClick={() => setIntentTagFilter((cur) => (cur === tag ? 'all' : tag))}
              >
                🏷️ {tag}
              </button>
            ))}
            {item.matched_keywords?.map((kw) => (
              <span key={kw} className="growth-kw-chip">
                命中：{kw}
              </span>
            ))}
            {item.intent_reason && (
              <span className="growth-intent-reason" title="AI / 规则意向命中依据">
                💡 {item.intent_reason}
              </span>
            )}
          </div>
        )}

        <blockquote className="growth-lead-quote">「{item.content || item.comment_text || '—'}」</blockquote>

        {mode === 'reply' ? (
          <div className="growth-lead-draft">
            <span className="field-lb">拟人化 AI 回复草稿（可人工微调后再发布）</span>
            <Textarea
              rows={2}
              value={draftVal}
              onChange={(val) => setDraftEdits((prev) => ({ ...prev, [item.id]: val }))}
              placeholder="点击「AI 重写」生成自然口吻回复，或直接输入回复内容..."
            />
          </div>
        ) : (
          draftVal.trim() && (
            <div className="hint" style={{ color: 'var(--fg2)' }}>
              📝 已有拟稿：{draftVal.trim()}
            </div>
          )
        )}

        {item.dm_opener && (
          <div className="growth-dm-opener">
            <span style={{ flex: '1 1 260px', minWidth: 0 }}>
              <strong>💌 推荐私信破冰：</strong>
              {item.dm_opener}
            </span>
            <Button size="sm" kind="ghost" onClick={() => handleCopyDmOpener(item.dm_opener!)}>
              📋 一键复制
            </Button>
          </div>
        )}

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
          {mode === 'reply' ? (
            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
              <Button size="sm" onClick={() => runDraftSafely([item.id], true)} busy={draftAction.busy}>
                {replyMode === 'template_batch' ? '📝 话术填充' : '✨ AI 重写'}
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
          ) : (
            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
              <Button
                size="sm"
                kind="primary"
                onClick={() => {
                  setSelectedLeadIds((prev) => ({ ...prev, [item.id]: true }))
                  handleStepChange('reply')
                }}
              >
                ✍️ 去第 4 步拟稿/发评
              </Button>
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
            </div>
          )}

          <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
            {mode === 'reply' && item.status !== 'converted' && (
              <Button
                size="sm"
                onClick={() => void statusAction.run(item.id, 'converted')}
                busy={statusAction.busy}
              >
                ✅ 标记已转化
              </Button>
            )}
            {mode === 'reply' && item.status !== 'skipped' && (
              <Button
                size="sm"
                kind="ghost"
                onClick={() => void statusAction.run(item.id, 'skipped')}
                busy={statusAction.busy}
              >
                跳过
              </Button>
            )}
            {!item.dm_opener && dmOpenerText && (
              <Button
                size="sm"
                title={`复制私信破冰话术：${dmOpenerText}`}
                onClick={() => handleCopyDmOpener(dmOpenerText)}
              >
                📋 复制私信破冰话术
              </Button>
            )}
            <Button
              size="sm"
              onClick={() =>
                navigate(`/interaction?tab=im${item.author_uid ? `&peer=${encodeURIComponent(item.author_uid)}` : ''}`)
              }
            >
              💬 去私信对话
            </Button>
          </div>
        </div>
      </div>
    )
  }

  const renderLeadQueueList = (mode: 'inspect' | 'reply') => (
    <>
      {filteredItems.length === 0 ? (
        <Empty
          label="当前筛选条件下暂无线索"
          hint={
            mode === 'inspect'
              ? showDetails
                ? '请点击上方「🔍 从已选视频深挖评论」提取线索，或清除筛选条件查看全部历史线索'
                : '请先提取视频评论，或切换上方的状态标签查看全部客户'
              : showDetails
                ? '可调整状态/关键词筛选，或返回第 3 步深挖更多高相关评论线索'
                : '可切换筛选条件，或返回第 3 步提取更多意向客户'
          }
        />
      ) : viewMode === 'grouped' ? (
        <Stack gap={12}>
          {groupedLeads.map((group) => {
            const isCollapsed = Boolean(collapsedGroups[group.key])
            const groupCoverBroken = Boolean(brokenCovers[`grp:${group.key}`])
            const nearOrAtLimit =
              group.repliedCount >= riskConfig.max_per_video ||
              (riskConfig.max_per_video >= 2 &&
                group.repliedCount >= riskConfig.max_per_video - 1 &&
                group.repliedCount > 0)
            const draftableIds = group.items
              .filter((x) => x.status === 'new' || x.status === 'drafted')
              .map((x) => x.id)
            const targetGroupDraftIds = draftableIds.length ? draftableIds : group.items.map((x) => x.id)
            const groupCursor = group.awemeId ? videoCommentCursors[group.awemeId] : undefined
            const groupAllPicked = group.items.length > 0 && group.items.every((it) => Boolean(selectedLeadIds[it.id]))

            return (
              <div key={group.key} className="growth-video-group">
                <div className={'growth-video-group-hd' + (isCollapsed ? ' collapsed' : '')}>
                  <div className="growth-video-group-left">
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={() => toggleGroupCollapsed(group.key)}
                      aria-label={isCollapsed ? '展开该视频线索' : '收起该视频线索'}
                      style={{ padding: '4px 7px' }}
                    >
                      {isCollapsed ? '▸' : '▾'}
                    </button>

                    <div className="growth-video-group-thumb">
                      {group.cover && !groupCoverBroken ? (
                        <img
                          src={group.cover}
                          alt=""
                          referrerPolicy="no-referrer"
                          onError={() => markCoverBroken(`grp:${group.key}`)}
                        />
                      ) : (
                        <span aria-hidden="true">{group.roomId && !group.awemeId ? '📺' : '🎬'}</span>
                      )}
                    </div>

                    <div className="growth-video-group-info">
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        {safeExternalUrl(group.videoUrl) ? (
                          <a
                            href={safeExternalUrl(group.videoUrl)}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="growth-source-link"
                            title={group.title}
                            style={{ fontSize: 13.5 }}
                          >
                            {group.title}
                          </a>
                        ) : (
                          <strong style={{ fontSize: 13.5, color: 'var(--fg)' }}>{group.title}</strong>
                        )}
                      </div>

                      <div className="growth-video-sub">
                        {group.authorName &&
                          (safeExternalUrl(group.authorUrl) ? (
                            <a
                              href={safeExternalUrl(group.authorUrl)}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="growth-author-link"
                            >
                              @{group.authorName} ↗
                            </a>
                          ) : (
                            <span>@{group.authorName}</span>
                          ))}
                        {group.commentCount !== undefined && <span>💬 {fmtNum(group.commentCount)} 评论</span>}
                        {group.diggCount !== undefined && <span>❤️ {fmtNum(group.diggCount)} 点赞</span>}
                      </div>
                    </div>
                  </div>

                  <div className="growth-video-group-right">
                    <Badge tone="info">{showDetails ? `线索 ${group.items.length} 条` : `${group.items.length} 位客户`}</Badge>
                    {showDetails && (
                      <Badge tone={nearOrAtLimit ? 'warn' : 'neutral'}>
                        已回复 {group.repliedCount} / {riskConfig.max_per_video}
                      </Badge>
                    )}
                    {safeExternalUrl(group.videoUrl) && (
                      <a
                        href={safeExternalUrl(group.videoUrl)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="growth-source-pill"
                      >
                        🔗 {showDetails ? '查看抖音原视频 ↗' : '查看原视频 ↗'}
                      </a>
                    )}
                    {showDetails && mode === 'inspect' && group.awemeId && groupCursor?.has_more && (
                      <Button
                        size="sm"
                        kind="primary"
                        busy={scanAction.busy}
                        onClick={() =>
                          void scanAction.run({
                            selectedVideos: [
                              {
                                aweme_id: group.awemeId!,
                                desc: group.title,
                                author_name: group.authorName,
                                cover: group.cover,
                                comment_count: group.commentCount ?? 0,
                                digg_count: group.diggCount ?? 0,
                              },
                            ],
                            commentCursors: { [group.awemeId!]: groupCursor.next_cursor },
                          })
                        }
                      >
                        📄 续挖下一页评论
                      </Button>
                    )}
                    {mode === 'inspect' ? (
                      <Button
                        size="sm"
                        onClick={() =>
                          setSelectedLeadIds((prev) => {
                            const next = { ...prev }
                            for (const it of group.items) next[it.id] = !groupAllPicked
                            return next
                          })
                        }
                      >
                        {groupAllPicked ? '取消勾选本组' : showDetails ? '勾选本组线索' : '全选本组'}
                      </Button>
                    ) : (
                      <Button
                        size="sm"
                        busy={draftAction.busy}
                        disabled={!targetGroupDraftIds.length}
                        onClick={() => runDraftSafely(targetGroupDraftIds, false)}
                      >
                        ✨ {showDetails ? '批量生成本视频草稿' : '生成本组回复'}
                      </Button>
                    )}
                    {showDetails && (
                      <Button size="sm" kind="ghost" onClick={() => toggleGroupCollapsed(group.key)}>
                        {isCollapsed ? '展开' : '收起'}
                      </Button>
                    )}
                  </div>
                </div>

                {!isCollapsed && (
                  <div className="growth-video-group-bd">
                    {group.items.map((item) => renderLeadCard(item, { inGroup: true, mode }))}
                  </div>
                )}
              </div>
            )
          })}
        </Stack>
      ) : (
        <Stack gap={12}>{pagedFilteredItems.map((item) => renderLeadCard(item, { inGroup: false, mode }))}</Stack>
      )}

      {/* 线索队列翻页控制条 & 服务端历史加载更多 */}
      {(filteredItems.length > leadPageSize || itemsHasMore) && (
        <div className="growth-pagination-bar">
          <div>
            当前展示第{' '}
            <strong>
              {filteredItems.length === 0 ? 0 : (safeLeadPage - 1) * leadPageSize + 1}–
              {Math.min(safeLeadPage * leadPageSize, filteredItems.length)}
            </strong>{' '}
            条，筛选结果共 <strong>{filteredItems.length}</strong> 条
            {itemsTotal > allItems.length ? `（已载入 ${allItems.length} / 历史库共 ${itemsTotal} 条）` : ''}
          </div>

          <div className="growth-pagination-controls">
            {filteredItems.length > leadPageSize && (
              <>
                <Button
                  size="sm"
                  disabled={safeLeadPage <= 1}
                  onClick={() => setLeadPage((p) => Math.max(1, p - 1))}
                >
                  ◀ 上一页
                </Button>
                <span className="growth-page-indicator">
                  第 {safeLeadPage} / {totalLeadPages} 页
                </span>
                <Button
                  size="sm"
                  disabled={safeLeadPage >= totalLeadPages}
                  onClick={() => setLeadPage((p) => Math.min(totalLeadPages, p + 1))}
                >
                  下一页 ▶
                </Button>
                <div style={{ width: 108 }}>
                  <Select
                    value={String(leadPageSize)}
                    onChange={(v) => {
                      setLeadPageSize(parseIntInput(v, 20, 5))
                      setLeadPage(1)
                    }}
                    options={[
                      { value: '10', label: '每页 10 条' },
                      { value: '20', label: '每页 20 条' },
                      { value: '50', label: '每页 50 条' },
                    ]}
                  />
                </div>
              </>
            )}
            {itemsHasMore && (
              <Button
                size="sm"
                kind="primary"
                busy={loadMoreItemsAction.busy}
                onClick={() => void loadMoreItemsAction.run()}
              >
                📥 加载更多历史线索 (已显示 {allItems.length} / 共 {itemsTotal} 条)
              </Button>
            )}
          </div>
        </div>
      )}
    </>
  )

  const innerContent = (
      <Stack>
        {embedded && (
          <div className="hstack" style={{ justifyContent: showDetails ? 'space-between' : 'flex-end', flexWrap: 'wrap', gap: 10 }}>
            {showDetails && (
              <div className="hstack" style={{ gap: 8 }}>
                <Badge tone="info">官方插件 · lead.growth.radar</Badge>
                <span className="hint">可随时切换测试演练与真实发评模式</span>
              </div>
            )}
            {headerActions}
          </div>
        )}

        {/* 管理员：完整运行模式横幅；普通用户：极简一行指标与发布模式切换胶囊 */}
        {showDetails ? (
          <div className={`mode-switch-hero ${heroToneClass}`} role="region" aria-label="测试与真实操作模式切换">
            <div className="mode-switch-info">
              <div className="mode-switch-title-row">
                <span className="mode-switch-title">
                  {isTestMode
                    ? '🧪 当前处于：测试演练模式（不会向抖音真实发评）'
                    : isLiveReady
                      ? '🚀 当前处于：真实发评模式（全局写总闸与评论真发总开关均已开启 · 会向抖音真实发评）'
                      : !gates.allow_write
                        ? '🔒 已切到真实发评，但系统写保护总闸 allow_write 尚未开启'
                        : '🔒 已切到真实发评，但全局评论真实发送总开关 (comment_ai.dry_run=true) 仍处于演练锁定'}
                </span>
                <Badge tone={isTestMode ? 'warn' : isLiveReady ? 'bad' : 'warn'}>
                  {isTestMode
                    ? 'DRY_RUN=ON · 安全测试'
                    : isLiveReady
                      ? 'LIVE · 实发就绪'
                      : !gates.allow_write
                        ? 'WRITE_LOCKED · 写总闸未开'
                        : 'COMMENT_DRY_RUN · 评论总闸未开'}
                </Badge>
              </div>
              <div className="mode-switch-desc">
                {isTestMode
                  ? '抓取线索、主题 AI 生成草稿与演练预览均为真实分析；点击发布时仅模拟校验防封规则与流控间隔，不会向抖音提交公开评论。'
                  : isLiveReady
                    ? `发布回复与批量给他人视频发主题评论将在随机间隔（${riskConfig.min_interval_s}~${riskConfig.max_interval_s}s）及小时/日安全配额内真实提交抖音公开评论。`
                    : !gates.allow_write
                      ? '当前任务已关闭演练保护，但后端全局写总闸 security.allow_write=false 仍在拦截真实写入；开启全局真实发评总闸后方可真发。'
                      : '当前任务已关闭演练保护且 allow_write=true，但全局评论真发总开关仍为演练模式（comment_ai.dry_run=true），真实发评会被后端严格拦截。'}
              </div>
            </div>

            <div className="mode-switch-controls">
              <div className="mode-pill-switch" role="group" aria-label="运行模式切换开关">
                <button
                  type="button"
                  className={'mode-pill-btn' + (isTestMode ? ' active-test' : '')}
                  disabled={switchRunMode.busy || saveCampaignAction.busy}
                  onClick={() => {
                    if (!isTestMode || (isAdmin && isGlobalCommentReady)) void switchRunMode.run(true)
                  }}
                >
                  🧪 切回测试演练 (安全试跑)
                </button>
                <button
                  type="button"
                  className={'mode-pill-btn' + (!isTestMode ? ' active-live' : '')}
                  disabled={switchRunMode.busy || saveCampaignAction.busy}
                  onClick={() => {
                    if (isTestMode || (isAdmin && !isGlobalCommentReady)) void switchRunMode.run(false)
                  }}
                >
                  🚀 开启真实发评 (公开提交)
                </button>
              </div>

              <div className="mode-gate-row">
                <Badge tone={gates.allow_write ? 'ok' : 'neutral'}>
                  写总闸 allow_write: {gates.allow_write ? '已开启 🟢' : '已锁定 🔒'}
                </Badge>
                <Badge tone={!gates.comment_ai_dry_run ? 'ok' : 'warn'}>
                  评论真发总开关: {!gates.comment_ai_dry_run ? '已开启 🟢' : '演练锁定 🔒'}
                </Badge>
                {isAdmin ? (
                  <Button
                    size="sm"
                    kind={isGlobalCommentReady ? 'ghost' : 'primary'}
                    busy={toggleGlobalAllowWrite.busy}
                    onClick={() => void toggleGlobalAllowWrite.run(!isGlobalCommentReady)}
                  >
                    {isGlobalCommentReady ? '🔒 锁定全局发评总闸' : '🔓 一键开启全局真实发评总闸'}
                  </Button>
                ) : (
                  <span className="hint">
                    {isGlobalCommentReady
                      ? '管理员已开启全局真实发评总闸'
                      : '全局真实发评总开关当前由管理员锁定，需管理员开启后方可真实发评'}
                  </span>
                )}
              </div>
            </div>
          </div>
        ) : (
          <div className="simple-kpi-strip" role="region" aria-label="核心进度与发布模式">
            <div className="simple-kpi-items">
              <span className="simple-kpi-item">
                视频数<strong>{fmtNum(simpleVideoCount)}</strong>
              </span>
              <span className="simple-kpi-item">
                高意向线索<strong>{fmtNum(stats.highIntent)}</strong>
              </span>
              <span className="simple-kpi-item">
                待回复<strong>{fmtNum(simplePendingReplyCount)}</strong>
              </span>
              <span className="simple-kpi-item">
                已回复<strong>{fmtNum(stats.replied)}</strong>
              </span>
            </div>
            <button
              type="button"
              className={'mode-pill-btn ' + (isTestMode ? 'active-test' : isLiveReady ? 'active-live' : 'active-test')}
              disabled={switchRunMode.busy || saveCampaignAction.busy}
              title={isTestMode ? '点击切换为正式发布模式（真发评论）' : '点击切回演练预览模式（不真发）'}
              onClick={() => {
                if (isTestMode) {
                  void switchRunMode.run(false)
                } else if (isAdmin && !isGlobalCommentReady) {
                  void switchRunMode.run(false)
                } else {
                  void switchRunMode.run(true)
                }
              }}
            >
              {isTestMode
                ? '🧪 演练预览模式（不真发）'
                : isLiveReady
                  ? '🚀 正式发布模式（真发评论）'
                  : '🧪 演练预览模式（待管理员开启真发）'}
            </button>
          </div>
        )}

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
            funnelQ.error ||
            saveCampaignAction.error ||
            switchRunMode.error ||
            toggleGlobalAllowWrite.error ||
            loadPresetLibrary.error ||
            discoverVideosAction.error ||
            scanAction.error ||
            loadMoreItemsAction.error ||
            draftAction.error ||
            publishAction.error ||
            statusAction.error ||
            hookAction.error ||
            syncImAction.error
          }
          onRetry={refreshAll}
          onClose={clearAllErrors}
        />

        {/* 顶部 5 项核心指标 KPI（仅管理员专业视图展示；普通用户已由上方 .simple-kpi-strip 承载） */}
        {showDetails && (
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
              hint={`今日剩余安全余量 ${dailyRemaining} 条`}
            />
          </StatRow>
        )}

        {/* 分步获客向导主控条 + 单步工作台 */}
        <div ref={stageTopRef} className="wiz-shell">
          <StepWizardBar<RadarStep>
            title={showDetails ? '线索雷达 · 分步获客向导' : '客户获取向导'}
            steps={wizardSteps}
            activeId={activeStep}
            onChange={handleStepChange}
            extra={
              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                {showDetails && (
                  <Badge tone={gates.dry_run ? 'warn' : isGlobalCommentReady ? 'ok' : 'bad'}>
                    {gates.dry_run
                      ? '🧪 dry_run=true (演练)'
                      : isGlobalCommentReady
                        ? '🟢 实发就绪'
                        : !gates.allow_write
                          ? '🔒 写锁保护'
                          : '🔒 评论演练锁'}
                  </Badge>
                )}
                <Button size="sm" kind="ghost" onClick={() => navigate('/plugins/growth.outbound.suite?tab=outbound')}>
                  📞 AI 外呼中心 →
                </Button>
              </div>
            }
          />

          <div className="wiz-panel-stage">
            {/* ============================================================ STEP 1: 配置获客任务与词库 ============================================================ */}
            {activeStep === 'task' && (
              <>
                {showDetails ? (
                  <>
                    <StepStageBanner
                      stepNumber={1}
                      title="配置获客任务与词库"
                      subtitle="选择托管抖音账号、创建或切换获客任务，录入行业精准词库与目标视频/直播间渠道"
                      actions={
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                          <Button size="sm" onClick={() => void loadPresetLibrary.run()} busy={loadPresetLibrary.busy}>
                            📚 载入网约车 40 词库
                          </Button>
                          <Button
                            size="sm"
                            kind="primary"
                            onClick={() => void saveCampaignAction.run()}
                            busy={saveCampaignAction.busy}
                          >
                            💾 保存任务
                          </Button>
                        </div>
                      }
                    />

                    <div className="growth-split">
                      {/* 左侧：任务准备度与安全配额概览 */}
                      <div className="growth-rail">
                        <Card title="🧭 第 1 步解锁条件检查" subtitle="完成以下 3 项即可解锁第 2 步检索目标视频">
                          <Stack gap={8}>
                            <div className="growth-quota-cell" style={{ gap: 6 }}>
                              <div className="hstack" style={{ justifyContent: 'space-between', gap: 8 }}>
                                <span style={{ fontSize: 12.5, fontWeight: 600 }}>
                                  {accountId ? '✅ 1. 已选择托管抖音账号' : '⏳ 1. 请先选择托管抖音账号'}
                                </span>
                                {!accountId && (
                                  <Button size="sm" onClick={() => navigate('/accounts')}>
                                    去账号中心
                                  </Button>
                                )}
                              </div>
                              <span className="hint">
                                {activeAccount ? activeAccount.label || activeAccount.account_id : '请在右上角切换或扫码登录'}
                              </span>
                            </div>

                            <div className="growth-quota-cell" style={{ gap: 6 }}>
                              <div className="hstack" style={{ justifyContent: 'space-between', gap: 8 }}>
                                <span style={{ fontSize: 12.5, fontWeight: 600 }}>
                                  {selectedCampaignId || campaigns.length > 0
                                    ? '✅ 2. 获客任务已保存'
                                    : '⏳ 2. 请保存或新建获客任务'}
                                </span>
                                {!selectedCampaignId && campaigns.length === 0 && (
                                  <Button
                                    size="sm"
                                    kind="primary"
                                    onClick={() => void saveCampaignAction.run({ createNew: true })}
                                    busy={saveCampaignAction.busy}
                                  >
                                    立即保存
                                  </Button>
                                )}
                              </div>
                              <span className="hint">
                                {activeCampaign?.name || (campaigns.length > 0 ? `共 ${campaigns.length} 个已存任务` : '保存后即可持久化线索与配额')}
                              </span>
                            </div>

                            <div className="growth-quota-cell" style={{ gap: 6 }}>
                              <span style={{ fontSize: 12.5, fontWeight: 600 }}>
                                {keywordsList.length > 0 || targetAwemesList.length > 0
                                  ? '✅ 3. 词库或目标视频链接已就绪'
                                  : '⏳ 3. 请录入至少 1 个关键词或目标视频链接'}
                              </span>
                              <span className="hint">
                                当前已录入 {keywordsList.length} 个检索词 · {targetAwemesList.length} 个指定视频链接
                              </span>
                            </div>
                          </Stack>
                        </Card>

                        {/* 🛡️ 防封配额监控（冷静、客观、无报警感） */}
                        <Card
                          title="🛡️ 防封配额概览"
                          subtitle="实时安全余量与当前拟人节奏（可在第 4 步微调五道防封参数）"
                        >
                          <div className="growth-quota-grid">
                            <div className="growth-quota-cell">
                              <span className="growth-quota-lb">发评通道</span>
                              <div style={{ marginTop: 2 }}>
                                <Badge tone={gates.comment_publish_ready ? 'ok' : 'neutral'}>
                                  {gates.comment_publish_ready ? '✅ 就绪' : '待校准'}
                                </Badge>
                              </div>
                            </div>
                            <div className="growth-quota-cell">
                              <span className="growth-quota-lb">单视频上限</span>
                              <span className="growth-quota-val">{riskConfig.max_per_video} 条</span>
                            </div>
                            <div className="growth-quota-cell">
                              <span className="growth-quota-lb">本小时余量</span>
                              <span className="growth-quota-val">
                                {Math.max(0, quota.hourly_limit - quota.hourly_used)} / {quota.hourly_limit}
                              </span>
                            </div>
                            <div className="growth-quota-cell">
                              <span className="growth-quota-lb">今日余量</span>
                              <span className="growth-quota-val">
                                {dailyRemaining} / {quota.daily_limit}
                              </span>
                            </div>
                            <div className="growth-quota-cell span-2">
                              <span className="growth-quota-lb">随机间隔</span>
                              <span className="growth-quota-val">
                                {riskConfig.min_interval_s}s ~ {riskConfig.max_interval_s}s
                              </span>
                            </div>
                          </div>

                          <details className="growth-boundary-details">
                            <summary>ℹ️ 平台能力边界说明（为什么不批量点赞/首信）</summary>
                            <div className="growth-boundary-body">
                              <div>
                                <strong style={{ color: 'var(--fg)' }}>• 不做批量评论点赞（comment/digg）：</strong>
                                {gates.comment_digg_note}。工作台默认聚焦低频、高价值的拟人化评论互动，保护账号健康度。
                              </div>
                              <div>
                                <strong style={{ color: 'var(--fg)' }}>• 不对陌生人强发首条私信：</strong>
                                抖音对陌生人主动首信有严格风控；推荐采用「评论共情回复 → 主页简介/置顶钩子 → 引导对方主动私信 → IM 自动回复承接」的自然转化路径。
                              </div>
                            </div>
                          </details>
                        </Card>
                      </div>

                      {/* 右侧：主任务编辑与行业 40 词库 */}
                      <div className="growth-main">
                        <Card
                          title="🎯 获客任务、词库与抓取源配置"
                          subtitle="配置当前任务的行业词库、排除负向词与定向视频/直播间渠道"
                          actions={
                            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                              <Button size="sm" onClick={() => void loadPresetLibrary.run()} busy={loadPresetLibrary.busy}>
                                载入网约车 40 词库
                              </Button>
                              <Button
                                size="sm"
                                kind="primary"
                                onClick={() => void handleOneClickRideHailingPlan()}
                                busy={planBusy}
                              >
                                ⚡ 一键生成网约车方案
                              </Button>
                            </div>
                          }
                        >
                          <Stack gap={12}>
                            <div className="form-grid">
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
                                          : [{ value: '', label: '暂无已保存任务（点击保存将自动新建）' }]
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
                                <Input
                                  value={campaignName}
                                  onChange={setCampaignName}
                                  placeholder="例如：成都网约车司机招募"
                                />
                              </div>
                            </div>

                            <div className="field">
                              <div className="hstack" style={{ justifyContent: 'space-between' }}>
                                <span className="field-lb">检索关键词（支持换行/逗号分隔；点击词签可标记为第 2 步优先搜词）</span>
                                <Badge tone={keywordsList.length >= 35 ? 'ok' : 'info'}>
                                  已录入 {keywordsList.length} 个词
                                </Badge>
                              </div>
                              <Textarea
                                rows={4}
                                value={keywordsText}
                                onChange={setKeywordsText}
                                placeholder="跑滴滴, 网约车司机, 租车跑网约车, 带车加盟, 流水多少..."
                              />
                              {keywordsList.length > 0 && (
                                <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 4 }}>
                                  <div className="growth-kw-chips">
                                    {visibleKeywordsPreview.map((kw) => {
                                      const isPriority = priorityKeywords.includes(kw)
                                      return (
                                        <button
                                          key={kw}
                                          type="button"
                                          className={'growth-kw-chip' + (isPriority ? ' active' : '')}
                                          onClick={() => togglePriorityKeyword(kw)}
                                          title={
                                            isPriority
                                              ? '点击从第 2 步优先搜词中移除'
                                              : '点击设为第 2 步搜视频的优先关键词'
                                          }
                                        >
                                          {isPriority ? `✓ ${kw}` : kw}
                                        </button>
                                      )
                                    })}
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

                            <div className="form-grid">
                              <div className="field">
                                <span className="field-lb">指定视频链接 / aweme_id（可选，一行一个）</span>
                                <Textarea
                                  rows={2}
                                  value={targetAwemesText}
                                  onChange={setTargetAwemesText}
                                  placeholder="https://v.douyin.com/... 或 19 位 aweme_id"
                                />
                              </div>
                              <div className="field">
                                <span className="field-lb">直播间 room_id（可选，一行一个）</span>
                                <Textarea
                                  rows={2}
                                  value={targetRoomsText}
                                  onChange={setTargetRoomsText}
                                  placeholder="输入正在采集或监听的直播间 room_id"
                                />
                              </div>
                            </div>

                            <div className="field">
                              <span className="field-lb">线索抓取来源渠道</span>
                              <div className="hstack" style={{ gap: 16, flexWrap: 'wrap' }}>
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
                          </Stack>
                        </Card>
                      </div>
                    </div>
                  </>
                ) : (
                  <>
                    <SimpleGuideBox
                      title="第 1 步 · 告诉系统你想找哪类客户"
                      tip="选好行业预设或输入 2~5 个关键词，点击「保存并开始找视频」即可进入下一步。"
                    />

                    <Card
                      title="🎯 设置行业与目标客户"
                      actions={
                        <Button size="sm" onClick={() => void handleOneClickRideHailingPlan()} busy={planBusy}>
                          ⚡ 一键套用网约车方案
                        </Button>
                      }
                    >
                      <Stack gap={14}>
                        <div className="form-grid">
                          <div className="field">
                            <span className="field-lb">行业预设方案</span>
                            <div className="hstack" style={{ gap: 6, flexWrap: 'nowrap' }}>
                              <div style={{ flex: 1, minWidth: 0 }}>
                                <Select
                                  value={activePresetId}
                                  onChange={(val) => {
                                    setSelectedPresetId(val)
                                    const picked = presets.find((p) => p.id === val)
                                    if (picked) applyPresetConfig(picked)
                                  }}
                                  options={presets.map((p) => ({ value: p.id, label: p.name }))}
                                />
                              </div>
                              <Button
                                size="sm"
                                onClick={() => {
                                  const picked = presets.find((p) => p.id === activePresetId) ?? ridePreset
                                  if (picked) applyPresetConfig(picked)
                                }}
                              >
                                套用词库
                              </Button>
                            </div>
                          </div>

                          <div className="field">
                            <span className="field-lb">目标城市（选填）</span>
                            <Input
                              value={hookCity}
                              onChange={setHookCity}
                              placeholder="例如：成都 / 杭州 / 武汉"
                            />
                          </div>
                        </div>

                        {campaigns.length > 0 && (
                          <div className="form-grid">
                            <div className="field">
                              <span className="field-lb">当前任务</span>
                              <div className="hstack" style={{ gap: 6, flexWrap: 'nowrap' }}>
                                <div style={{ flex: 1, minWidth: 0 }}>
                                  <Select
                                    value={selectedCampaignId}
                                    onChange={setSelectedCampaignId}
                                    options={campaigns.map((c) => ({ value: c.id, label: c.name }))}
                                  />
                                </div>
                                <Button
                                  size="sm"
                                  onClick={() => {
                                    setNewModalName(campaignName || '新获客任务')
                                    setNewModalOpen(true)
                                  }}
                                >
                                  新建
                                </Button>
                              </div>
                            </div>
                            <div className="field">
                              <span className="field-lb">任务名称</span>
                              <Input
                                value={campaignName}
                                onChange={setCampaignName}
                                placeholder="例如：成都网约车司机招募"
                              />
                            </div>
                          </div>
                        )}

                        <div className="field">
                          <div className="hstack" style={{ justifyContent: 'space-between' }}>
                            <span className="field-lb">客户搜索关键词（每行或用逗号隔开，建议填写 2~5 个以上）</span>
                            <Badge tone={keywordsList.length > 0 ? 'ok' : 'warn'}>
                              已填 {keywordsList.length} 个词
                            </Badge>
                          </div>
                          <Textarea
                            rows={4}
                            value={keywordsText}
                            onChange={setKeywordsText}
                            placeholder="例如：跑滴滴, 网约车租车, 带车加盟, 新能源网约车, 流水多少..."
                          />
                        </div>

                        <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8, flexWrap: 'wrap' }}>
                          <Button
                            kind="primary"
                            busy={saveCampaignAction.busy}
                            disabled={keywordsList.length === 0 && targetAwemesList.length === 0}
                            onClick={async () => {
                              const saved = await saveCampaignAction.run()
                              if (saved && accountId) {
                                handleStepChange('videos')
                              }
                            }}
                          >
                            💾 保存并开始找视频 →
                          </Button>
                        </div>
                      </Stack>
                    </Card>
                  </>
                )}

                <StepWizardFooter<RadarStep>
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={handleStepChange}
                  pendingHint={
                    showDetails
                      ? '请先选择托管账号、保存获客任务并录入至少 1 个关键词或目标视频链接'
                      : '请先选择抖音账号并填写关键词，然后点击「保存并开始找视频」'
                  }
                  readyHint={
                    showDetails
                      ? '任务与词库已就绪，可进入第 2 步动态检索并确认目标视频'
                      : '设置已就绪，可进入第 2 步搜索目标视频'
                  }
                />
              </>
            )}

            {/* ============================================================ STEP 2: 动态检索并确认目标视频 ============================================================ */}
            {activeStep === 'videos' && (
              <>
                {showDetails ? (
                  <StepStageBanner
                    stepNumber={2}
                    title="动态检索并确认目标视频"
                    subtitle="按行业词库与关联度阈值检索抖音高意向视频，勾选确认目标视频后进入第 3 步深挖评论"
                    actions={
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                        <Badge tone={selectedVideoCount > 0 ? 'ok' : 'neutral'}>
                          已确认 {selectedVideoCount} 条目标视频
                        </Badge>
                        {selectedVideoCount > 0 && (
                          <Button size="sm" onClick={() => openBatchCommentModal(selectedVideosList)}>
                            💬 批量给选中视频发主题评论 ({selectedVideoCount})
                          </Button>
                        )}
                      </div>
                    }
                  />
                ) : (
                  <SimpleGuideBox
                    title="第 2 步 · 选出精准视频，一键挖出评论区意向客户"
                    tip="先搜索视频，勾选你想跟进的视频后，点击「深挖评论区线索」或「批量发主题评论」。"
                  />
                )}

                {/* 视频检索条件与启动控制条 */}
                {showDetails ? (
                  <Card
                    title="🔎 视频检索参数与动态加载控制"
                    subtitle={`当前词库共 ${keywordsList.length} 个词${targetAwemesList.length > 0 ? ` · 另含 ${targetAwemesList.length} 个指定视频链接` : ''}`}
                    actions={
                      <Button
                        size="sm"
                        kind="primary"
                        onClick={() => void discoverVideosAction.run({ append: false })}
                        busy={discoverVideosAction.busy && discoverBatchCount === 0}
                        disabled={
                          discoverVideosAction.busy ||
                          (!priorityKeywords.length && !keywordsList.length && !targetAwemesList.length)
                        }
                      >
                        {discoverVideosAction.busy && discoverBatchCount === 0
                          ? '⏳ 正在搜索并评估关联度...'
                          : '🎬 搜索相关视频（含关联度评估）'}
                      </Button>
                    }
                  >
                    <div className="growth-discover-box">
                      <div className="field">
                        <div className="hstack" style={{ justifyContent: 'space-between' }}>
                          <span className="field-lb">本次搜视频优先词（可选，点击下方词签快速切换）</span>
                          {discoverKwInput.trim() && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              onClick={() => setDiscoverKwInput('')}
                            >
                              清空
                            </button>
                          )}
                        </div>
                        <Input
                          value={discoverKwInput}
                          onChange={setDiscoverKwInput}
                          placeholder={`留空则自动用前 ${discoverMaxKeywords} 个任务词`}
                        />
                        {keywordsList.length > 0 && (
                          <div className="growth-kw-chips" style={{ marginTop: 4 }}>
                            {keywordsList.slice(0, 12).map((kw) => {
                              const isPriority = priorityKeywords.includes(kw)
                              return (
                                <button
                                  key={kw}
                                  type="button"
                                  className={'growth-kw-chip' + (isPriority ? ' active' : '')}
                                  onClick={() => togglePriorityKeyword(kw)}
                                >
                                  {isPriority ? `✓ ${kw}` : kw}
                                </button>
                              )
                            })}
                          </div>
                        )}
                      </div>

                      <div className="form-grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))' }}>
                        <div className="field">
                          <span className="field-lb">排序方式</span>
                          <Select<VideoSortBy>
                            value={discoverSortBy}
                            onChange={setDiscoverSortBy}
                            options={[
                              { value: 'relevance', label: '按关联度最高（推荐）' },
                              { value: 'comments', label: '按评论最多' },
                              { value: 'diggs', label: '按点赞最多' },
                              { value: 'newest', label: '最新发布' },
                            ]}
                          />
                        </div>
                        <div className="field">
                          <span className="field-lb">关联度过滤</span>
                          <Select
                            value={minRelevanceFilter}
                            onChange={setMinRelevanceFilter}
                            options={[
                              { value: '0', label: '全部视频（展示关联度评分）' },
                              { value: '45', label: '仅中高相关 (≥45分·推荐)' },
                              { value: '70', label: '仅高相关 (≥70分·精准)' },
                            ]}
                          />
                        </div>
                        <div className="field">
                          <span className="field-lb">发布时间</span>
                          <Select
                            value={discoverDays}
                            onChange={setDiscoverDays}
                            options={[
                              { value: '0', label: '全部' },
                              { value: '7', label: '近7天' },
                              { value: '30', label: '近30天' },
                              { value: '90', label: '近90天' },
                            ]}
                          />
                        </div>
                        <div className="field">
                          <span className="field-lb">每次搜词数</span>
                          <Select
                            value={discoverMaxKeywords}
                            onChange={setDiscoverMaxKeywords}
                            options={[
                              { value: '2', label: '2 个词' },
                              { value: '4', label: '4 个词' },
                              { value: '6', label: '6 个词' },
                            ]}
                          />
                        </div>
                      </div>

                      <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                        <label className="growth-mining-check-lb" style={{ fontSize: 12.5 }}>
                          <input
                            type="checkbox"
                            checked={autoContinuousOnDiscover}
                            onChange={(e) => setAutoContinuousOnDiscover(e.target.checked)}
                          />
                          <span>🔄 搜索后自动持续动态加载（边浏览边一直加载更多视频）</span>
                        </label>
                        <Button
                          kind="primary"
                          onClick={() => void discoverVideosAction.run({ append: false })}
                          busy={discoverVideosAction.busy && discoverBatchCount === 0}
                          disabled={
                            discoverVideosAction.busy ||
                            (!priorityKeywords.length && !keywordsList.length && !targetAwemesList.length)
                          }
                        >
                          {discoverVideosAction.busy && discoverBatchCount === 0
                            ? '⏳ 正在搜索并评估关联度...'
                            : '🎬 立即搜索相关视频'}
                        </Button>
                      </div>
                    </div>
                  </Card>
                ) : (
                  <Card title="🔎 搜索目标视频">
                    <div className="hstack" style={{ gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                      <div className="field" style={{ flex: '2 1 240px', minWidth: 200 }}>
                        <span className="field-lb">搜索关键词（留空则自动按第 1 步关键词搜索）</span>
                        <Input
                          value={discoverKwInput}
                          onChange={setDiscoverKwInput}
                          placeholder="输入想找的视频关键词，例如：跑滴滴 租车"
                        />
                      </div>
                      <div className="field" style={{ flex: '0 1 150px', minWidth: 130 }}>
                        <span className="field-lb">排序</span>
                        <Select<VideoSortBy>
                          value={discoverSortBy}
                          onChange={setDiscoverSortBy}
                          options={[
                            { value: 'relevance', label: '综合推荐' },
                            { value: 'comments', label: '评论最多' },
                            { value: 'diggs', label: '点赞最多' },
                            { value: 'newest', label: '最新发布' },
                          ]}
                        />
                      </div>
                      <div className="field" style={{ flex: '0 1 120px', minWidth: 110 }}>
                        <span className="field-lb">时间范围</span>
                        <Select
                          value={discoverDays}
                          onChange={setDiscoverDays}
                          options={[
                            { value: '0', label: '全部时间' },
                            { value: '7', label: '近 7 天' },
                            { value: '30', label: '近 30 天' },
                            { value: '90', label: '近 90 天' },
                          ]}
                        />
                      </div>
                      <Button
                        kind="primary"
                        onClick={() => void discoverVideosAction.run({ append: false })}
                        busy={discoverVideosAction.busy && discoverBatchCount === 0}
                        disabled={
                          discoverVideosAction.busy ||
                          (!priorityKeywords.length && !keywordsList.length && !targetAwemesList.length)
                        }
                      >
                        {discoverVideosAction.busy && discoverBatchCount === 0 ? '⏳ 搜索中...' : '🎬 搜索相关视频'}
                      </Button>
                    </div>
                  </Card>
                )}

                {/* Panel 1: 相关视频候选池 */}
                {!hasDiscovered && discoveredVideos.length === 0 && !discoverVideosAction.busy ? (
                  <div className="growth-onboarding-banner">
                    <div style={{ flex: '1 1 320px', minWidth: 0 }}>
                      <strong>🎬 {showDetails ? '动态检索与关联度确认：' : '开始找视频：'}</strong>
                      {showDetails
                        ? '点击上方「🎬 立即搜索相关视频」检索候选视频并支持翻页/持续加载，勾选高相关视频后即可进入第 3 步深挖评论。'
                        : '点击右侧按钮搜索目标视频，勾选感兴趣的视频后即可提取评论区意向客户。'}
                      {allItems.length > 0 && (
                        <span>（当前已有 {allItems.length} 条历史线索，也可直接点击下方进入第 3 步查看。）</span>
                      )}
                    </div>
                    <Button
                      size="sm"
                      kind="primary"
                      onClick={() => void discoverVideosAction.run({ append: false })}
                      busy={discoverVideosAction.busy}
                      disabled={!priorityKeywords.length && !keywordsList.length && !targetAwemesList.length}
                    >
                      🎬 立即搜索视频
                    </Button>
                  </div>
                ) : (
                <Card
                  title={
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <span>{showDetails ? `🎬 相关视频候选池 (${discoveredVideos.length})` : `🎬 找到的视频 (${discoveredVideos.length})`}</span>
                      {discoveredVideos.length > 0 && (
                        <>
                          {showDetails && <Badge tone="ok">🟢 高相关 {highRelVideoCount} 个</Badge>}
                          <Badge tone={selectedVideoCount > 0 ? 'info' : 'neutral'}>
                            已选 {selectedVideoCount} / {discoveredVideos.length} 个
                          </Badge>
                        </>
                      )}
                    </div>
                  }
                  subtitle={
                    showDetails
                      ? discoverMeta?.keywordsTried?.length
                        ? `已检索词：${discoverMeta.keywordsTried.slice(0, 8).join('、')}${discoverMeta.keywordsTried.length > 8 ? ` 等 ${discoverMeta.keywordsTried.length} 个词` : ''} · 核实关联度评分与原因后勾选提取高相关评论`
                        : '核实每个视频的关联度评分与原因后勾选，在底部提取高相关评论'
                      : '勾选你想跟进的目标视频，可单条或批量提取评论线索 / 发主题评论'
                  }
                  actions={
                    <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                      {discoveredVideos.length > 0 && (
                        <>
                          {showDetails && (
                            <Button
                              size="sm"
                              kind={highRelVideoCount > 0 ? 'primary' : 'default'}
                              disabled={highRelVideoCount === 0}
                              onClick={selectHighRelevanceVideos}
                            >
                              ⭐ 全选高相关 ({highRelVideoCount})
                            </Button>
                          )}
                          <Button size="sm" kind="ghost" onClick={selectAllVideos}>
                            全选
                          </Button>
                          <Button size="sm" kind="ghost" onClick={invertVideoSelection}>
                            反选
                          </Button>
                          <Button size="sm" kind="ghost" onClick={clearDiscoveredPool}>
                            清空
                          </Button>
                          {showDetails && (
                            <>
                              <Button
                                size="sm"
                                kind={continuousLoading ? 'danger' : 'default'}
                                disabled={!continuousLoading && (!discoverHasMore || Boolean(discoverMeta?.verifyCheck))}
                                onClick={() => {
                                  if (continuousLoading) {
                                    setContinuousLoading(false)
                                  } else {
                                    if (discoveredVideos.length >= continuousCap) {
                                      setContinuousCap((prev) => prev + 200)
                                    }
                                    setContinuousLoading(true)
                                  }
                                }}
                              >
                                {continuousLoading ? '⏸ 暂停持续加载' : '🔄 开启持续加载（一直加载）'}
                              </Button>
                              <div className="growth-view-switch" role="group" aria-label="视频候选池浏览方式">
                                <button
                                  type="button"
                                  className={'growth-view-btn' + (videoBrowseMode === 'paged' ? ' on' : '')}
                                  onClick={() => setVideoBrowseMode('paged')}
                                >
                                  📄 翻页浏览
                                </button>
                                <button
                                  type="button"
                                  className={'growth-view-btn' + (videoBrowseMode === 'stream' ? ' on' : '')}
                                  onClick={() => setVideoBrowseMode('stream')}
                                >
                                  🌊 瀑布流连续浏览
                                </button>
                              </div>
                            </>
                          )}
                        </>
                      )}
                      {showDetails && (
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => setVideoPoolCollapsed((v) => !v)}
                        >
                          {videoPoolCollapsed ? '展开候选池 ▾' : '收起 ▴'}
                        </Button>
                      )}
                    </div>
                  }
                >
                  {(!showDetails || !videoPoolCollapsed) && (
                    <Stack gap={12}>
                      {/* 持续动态加载实时状态条 */}
                      {showDetails && continuousLoading && (
                        <div className="growth-continuous-banner">
                          <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                            <span className="growth-continuous-dot" aria-hidden="true" />
                            <span>
                              🔄 正在持续动态加载中… 已拉取第 <strong>{discoverBatchCount}</strong> 批 · 累计{' '}
                              <strong>{discoveredVideos.length}</strong> 个视频（高相关{' '}
                              <strong>{highRelVideoCount}</strong> 个）· 已遍历{' '}
                              <strong>
                                {discoverStats.exhaustedKeywords}/{discoverStats.totalKeywords || keywordsList.length}
                              </strong>{' '}
                              词
                              {discoverVideosAction.busy ? ' · 正在获取下一批…' : ''}
                            </span>
                          </div>
                          <Button size="sm" kind="danger" onClick={() => setContinuousLoading(false)}>
                            ⏸ 暂停加载
                          </Button>
                        </div>
                      )}

                      {showDetails && !continuousLoading && discoverHasMore && discoveredVideos.length >= continuousCap && (
                        <div className="growth-risk-box">
                          <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                            <span className="growth-risk-title">
                              已累计加载 {discoveredVideos.length} 个视频（触达单次展示上限 {continuousCap} 个并自动暂停）
                            </span>
                            <Button size="sm" kind="primary" onClick={handleResumeBeyondCap}>
                              🔄 继续加载更多 (+200 个)
                            </Button>
                          </div>
                        </div>
                      )}

                      {discoverVideosAction.busy && discoveredVideos.length === 0 && (
                        <div className="growth-risk-box">
                          <span className="growth-risk-title">
                            {showDetails
                              ? '⏳ 正在检索抖音相关视频并计算关联度评分（通常 3~8 秒）...'
                              : '⏳ 正在为您搜索相关抖音视频，请稍候几秒...'}
                          </span>
                          {showDetails && (
                            <span className="growth-risk-body">
                              当前排序：「
                              {discoverSortBy === 'relevance'
                                ? '关联度最高'
                                : discoverSortBy === 'comments'
                                  ? '评论最多'
                                  : discoverSortBy === 'diggs'
                                    ? '点赞最多'
                                    : '最新发布'}
                              」，过滤阈值 ≥ {minRelevanceFilter} 分。
                            </span>
                          )}
                        </div>
                      )}

                      {discoverMeta?.verifyCheck && (
                        <div className="growth-risk-box warn">
                          <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                            <span className="growth-risk-title">
                              {showDetails
                                ? '⚠️ 搜索接口触发抖音安全验证 (verify_check)，已自动暂停加载，部分关键词可能未返回结果'
                                : '⚠️ 抖音触发了安全验证，请前往「账号中心」完成验证后继续搜索'}
                            </span>
                            <Button size="sm" onClick={() => navigate('/accounts')}>
                              前往账号中心验证 →
                            </Button>
                          </div>
                        </div>
                      )}

                      {showDetails && discoverMeta?.warnings && discoverMeta.warnings.length > 0 && (
                        <div className="hint" style={{ color: 'var(--warn)' }}>
                          提示：{discoverMeta.warnings.join('；')}
                        </div>
                      )}

                      {!discoverVideosAction.busy && discoveredVideos.length === 0 ? (
                        <Empty
                          label="暂未搜到相关视频"
                          hint={
                            showDetails
                              ? '可将上方「关联度过滤」调为「全部视频」，或点击下方「加载更多视频」继续遍历更多关键词。'
                              : '可以换一个关键词重新搜索，或点击下方「加载更多视频」试试。'
                          }
                        />
                      ) : (
                        <>
                          <div
                            className={
                              'growth-video-grid' + (showDetails && videoBrowseMode === 'stream' ? ' is-stream' : '')
                            }
                          >
                            {displayedVideos.map((video) => {
                              const isSelected = Boolean(selectedVideoIds[video.aweme_id])
                              const localStats = videoLeadStats[video.aweme_id]
                              const capturedCnt = Math.max(video.captured_count ?? 0, localStats?.captured ?? 0)
                              const repliedCnt = Math.max(video.replied_count ?? 0, localStats?.replied ?? 0)
                              const atReplyLimit = repliedCnt >= riskConfig.max_per_video
                              const videoUrl =
                                video.video_url || `https://www.douyin.com/video/${video.aweme_id}`
                              const coverBroken = Boolean(brokenCovers[`vid:${video.aweme_id}`])
                              const relMeta = getVideoRelevanceMeta(video)
                              const commentCursorInfo = videoCommentCursors[video.aweme_id]
                              const displayKeywords =
                                video.relevance_matched_keywords && video.relevance_matched_keywords.length > 0
                                  ? video.relevance_matched_keywords
                                  : video.matched_keywords ?? []

                              return (
                                <div
                                  key={video.aweme_id}
                                  className={'growth-video-card' + (isSelected ? ' selected' : '')}
                                >
                                  <input
                                    type="checkbox"
                                    className="growth-video-check"
                                    checked={isSelected}
                                    onChange={() => toggleVideoSelection(video.aweme_id)}
                                    aria-label={`选择视频 ${video.desc}`}
                                  />

                                  <div className="growth-video-thumb">
                                    {video.cover && !coverBroken ? (
                                      <img
                                        src={video.cover}
                                        alt=""
                                        referrerPolicy="no-referrer"
                                        onError={() => markCoverBroken(`vid:${video.aweme_id}`)}
                                      />
                                    ) : (
                                      <span aria-hidden="true">🎬</span>
                                    )}
                                  </div>

                                  <div className="growth-video-body">
                                    {showDetails && (
                                      <div className="growth-relevance-row">
                                        <span className={`growth-relevance-pill ${relMeta.tier}`}>
                                          {relMeta.label}
                                        </span>
                                        {video.is_relevant === false && (
                                          <Badge tone="neutral">疑似弱相关</Badge>
                                        )}
                                      </div>
                                    )}

                                    <div
                                      className="growth-video-title"
                                      title={video.desc}
                                      onClick={() => toggleVideoSelection(video.aweme_id)}
                                    >
                                      {video.desc}
                                    </div>

                                    {showDetails && video.relevance_reason && (
                                      <div className="growth-relevance-reason" title={video.relevance_reason}>
                                        🧭 关联依据：{video.relevance_reason}
                                      </div>
                                    )}

                                    <div className="growth-video-sub">
                                      {video.author_name &&
                                        (safeExternalUrl(video.author_url) ? (
                                          <a
                                            href={safeExternalUrl(video.author_url)}
                                            target="_blank"
                                            rel="noopener noreferrer"
                                            className="growth-author-link"
                                          >
                                            @{video.author_name} ↗
                                          </a>
                                        ) : (
                                          <span>@{video.author_name}</span>
                                        ))}
                                      {video.create_time ? <span>{ago(video.create_time)}</span> : null}
                                    </div>

                                    <div className="growth-video-metrics">
                                      <span className="growth-metric-chip">
                                        💬 {fmtNum(video.comment_count)} 评论
                                      </span>
                                      <span className="growth-metric-chip">
                                        ❤️ {fmtNum(video.digg_count)} 点赞
                                      </span>
                                      {(showDetails || capturedCnt > 0) && (
                                        <span className={'growth-metric-chip' + (capturedCnt > 0 ? ' is-ok' : '')}>
                                          {showDetails ? `已入库 ${capturedCnt}` : `已挖 ${capturedCnt} 条`}
                                        </span>
                                      )}
                                      {showDetails && (
                                        <span className={'growth-metric-chip' + (atReplyLimit ? ' is-warn' : '')}>
                                          本视频已回 {repliedCnt}/{riskConfig.max_per_video}
                                        </span>
                                      )}
                                    </div>

                                    {showDetails && displayKeywords.length > 0 && (
                                      <div className="growth-kw-chips">
                                        {displayKeywords.slice(0, 4).map((kw) => (
                                          <span key={kw} className="growth-kw-chip" style={{ padding: '2px 7px', fontSize: 11 }}>
                                            #{kw}
                                          </span>
                                        ))}
                                      </div>
                                    )}

                                    <div className="growth-video-actions">
                                      {safeExternalUrl(videoUrl) && (
                                        <a
                                          href={safeExternalUrl(videoUrl)}
                                          target="_blank"
                                          rel="noopener noreferrer"
                                          className="growth-source-pill"
                                        >
                                          🔗 {showDetails ? '查看原视频 ↗' : '原视频 ↗'}
                                        </a>
                                      )}
                                      <Button
                                        size="sm"
                                        busy={scanAction.busy}
                                        onClick={async () => {
                                          setSelectedVideoIds((prev) => ({ ...prev, [video.aweme_id]: true }))
                                          const res = await scanAction.run({ selectedVideos: [video] })
                                          if (!showDetails && res) {
                                            handleStepChange('leads')
                                          }
                                        }}
                                      >
                                        {showDetails ? '🔍 只挖此视频' : '🔍 挖评论线索'}
                                      </Button>
                                      <Button
                                        size="sm"
                                        kind="ghost"
                                        onClick={() => openBatchCommentModal([video])}
                                      >
                                        {showDetails ? '💬 评此视频' : '💬 发主题评论'}
                                      </Button>
                                      {showDetails && commentCursorInfo?.has_more && (
                                        <Button
                                          size="sm"
                                          kind="primary"
                                          busy={scanAction.busy}
                                          onClick={() =>
                                            void scanAction.run({
                                              selectedVideos: [video],
                                              commentCursors: { [video.aweme_id]: commentCursorInfo.next_cursor },
                                            })
                                          }
                                        >
                                          📄 续挖下一页评论
                                        </Button>
                                      )}
                                    </div>
                                  </div>
                                </div>
                              )
                            })}

                            {/* 瀑布流模式底部自动加载哨兵 */}
                            {showDetails && videoBrowseMode === 'stream' && (
                              <div ref={streamSentinelRef} className="growth-stream-sentinel">
                                {discoverVideosAction.busy ? (
                                  <span>⏳ 正在动态加载下一批相关视频…</span>
                                ) : discoverHasMore ? (
                                  <>
                                    <span>
                                      已展示 {discoveredVideos.length} 个视频（高相关 {highRelVideoCount} 个）· 向下滚动将自动继续加载
                                    </span>
                                    <Button
                                      size="sm"
                                      onClick={() => void discoverVideosAction.run({ append: true })}
                                      busy={discoverVideosAction.busy}
                                    >
                                      📥 立即加载更多视频
                                    </Button>
                                  </>
                                ) : (
                                  <span>
                                    ✅ 已加载全部 {discoveredVideos.length} 个候选视频（其中高相关 {highRelVideoCount} 个）
                                  </span>
                                )}
                              </div>
                            )}
                          </div>

                          {/* 翻页控制栏（支持客户端翻页 + 末尾自动拉取服务端下一页） */}
                          {(!showDetails || videoBrowseMode === 'paged') && (
                            <div className="growth-pagination-bar">
                              <div>
                                {showDetails ? (
                                  <>
                                    已累计发现 <strong>{discoveredVideos.length}</strong> 个视频，其中高相关{' '}
                                    <strong>{highRelVideoCount}</strong> 个
                                    {discoverStats.filteredIrrelevant > 0
                                      ? `（已过滤低相关 ${discoverStats.filteredIrrelevant} 个）`
                                      : ''}
                                    {discoverStats.totalKeywords > 0
                                      ? ` · 词库进度 ${discoverStats.exhaustedKeywords}/${discoverStats.totalKeywords}`
                                      : ''}
                                  </>
                                ) : (
                                  <>
                                    共找到 <strong>{discoveredVideos.length}</strong> 个视频
                                  </>
                                )}
                              </div>

                              <div className="growth-pagination-controls">
                                <Button
                                  size="sm"
                                  disabled={safeVideoPage <= 1}
                                  onClick={() => setVideoPage((p) => Math.max(1, p - 1))}
                                >
                                  ◀ 上一页
                                </Button>
                                <span className="growth-page-indicator">
                                  第 {safeVideoPage} / {totalVideoPages} 页{discoverHasMore ? '+' : ''}
                                </span>
                                <Button
                                  size="sm"
                                  busy={discoverVideosAction.busy && safeVideoPage >= totalVideoPages}
                                  disabled={safeVideoPage >= totalVideoPages && !discoverHasMore}
                                  onClick={handleNextVideoPage}
                                >
                                  {safeVideoPage >= totalVideoPages && discoverHasMore ? '下一页 (加载更多) ▶' : '下一页 ▶'}
                                </Button>
                                {showDetails && (
                                  <div style={{ width: 108 }}>
                                    <Select
                                      value={String(videoPageSize)}
                                      onChange={(v) => {
                                        setVideoPageSize(parseIntInput(v, 12, 4))
                                        setVideoPage(1)
                                      }}
                                      options={[
                                        { value: '8', label: '每页 8 条' },
                                        { value: '12', label: '每页 12 条' },
                                        { value: '20', label: '每页 20 条' },
                                      ]}
                                    />
                                  </div>
                                )}
                                {discoverHasMore && (
                                  <Button
                                    size="sm"
                                    kind="primary"
                                    busy={discoverVideosAction.busy}
                                    onClick={() => void discoverVideosAction.run({ append: true })}
                                  >
                                    📥 加载更多视频
                                  </Button>
                                )}
                              </div>
                            </div>
                          )}

                          {/* 目标视频确认与快捷批量操作条 */}
                          <div className="growth-video-mining-bar">
                            <div className="hstack" style={{ gap: 10, flexWrap: 'wrap', flex: '1 1 280px' }}>
                              <Badge tone={selectedVideoCount > 0 ? 'ok' : 'warn'}>
                                已勾选 {selectedVideoCount} / {discoveredVideos.length} 个视频
                              </Badge>
                              <span className="hint">
                                {selectedVideoCount > 0
                                  ? showDetails
                                    ? '已确认目标视频，可直接进入第 3 步深挖高相关评论，或批量给选中视频发主题评论'
                                    : '点击右侧按钮直接挖评论区线索，或批量给选中视频发主题评论'
                                  : '请先勾选至少 1 个目标视频'}
                              </span>
                            </div>

                            <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                              <Button
                                disabled={selectedVideoCount === 0}
                                onClick={() => openBatchCommentModal(selectedVideosList)}
                              >
                                💬 {showDetails ? `批量给选中视频发主题评论 (${selectedVideoCount})` : `批量发主题评论 (${selectedVideoCount})`}
                              </Button>
                              {showDetails ? (
                                <Button
                                  kind="primary"
                                  disabled={!step2Done}
                                  onClick={() => handleStepChange('leads')}
                                >
                                  ✅ 确认视频，进入第 3 步深挖评论 →
                                </Button>
                              ) : (
                                <Button
                                  kind="primary"
                                  busy={scanAction.busy}
                                  disabled={selectedVideoCount === 0}
                                  onClick={async () => {
                                    const res = await scanAction.run({ selectedVideos: selectedVideosList })
                                    if (res) handleStepChange('leads')
                                  }}
                                >
                                  {scanAction.busy ? '⏳ 正在挖评论线索...' : `🔍 深挖评论区线索 (${selectedVideoCount}) →`}
                                </Button>
                              )}
                            </div>
                          </div>
                        </>
                      )}

                      {discoveredVideos.length === 0 && discoverHasMore && !discoverVideosAction.busy && (
                        <div className="hstack" style={{ justifyContent: 'center' }}>
                          <Button
                            size="sm"
                            kind="primary"
                            onClick={() => void discoverVideosAction.run({ append: true })}
                          >
                            📥 继续加载更多视频
                          </Button>
                        </div>
                      )}
                    </Stack>
                  )}
                </Card>
                )}

                <StepWizardFooter<RadarStep>
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={handleStepChange}
                  pendingHint={
                    showDetails
                      ? '请先在第 2 步检索视频并勾选至少 1 条高相关目标视频'
                      : '请先搜索并勾选至少 1 个目标视频'
                  }
                  readyHint={
                    selectedVideoCount > 0
                      ? `已选 ${selectedVideoCount} 个目标视频，可进入第 3 步查看和筛选客户线索`
                      : `当前已有 ${allItems.length} 条历史线索，可直接进入第 3 步查看`
                  }
                />
              </>
            )}

            {/* ============================================================ STEP 3: 深挖高相关评论线索 ============================================================ */}
            {activeStep === 'leads' && (
              <>
                {showDetails ? (
                  <StepStageBanner
                    stepNumber={3}
                    title="深挖高相关评论线索"
                    subtitle="从已确认的目标视频提取高意向评论，按意向分、地区与标签精准筛选后进入第 4 步发评触达"
                    actions={
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <Button size="sm" kind="ghost" onClick={() => handleStepChange('videos')}>
                          ← 返回重选视频
                        </Button>
                        <Button size="sm" disabled={filteredItems.length === 0} onClick={handleExportCsv}>
                          📥 导出高相关线索 CSV
                        </Button>
                      </div>
                    }
                  />
                ) : (
                  <SimpleGuideBox
                    title="第 3 步 · 挑出高意向客户，准备去回复或私信"
                    tip="浏览客户留言，勾选你想跟进的客户后点下方「进入下一步生成回复」，或直接点「去私信」。"
                  />
                )}

                {/* 评论深挖触发栏 */}
                {showDetails ? (
                  <Card
                    title="🔍 评论深挖触发栏"
                    subtitle={
                      selectedVideoCount > 0
                        ? `已锁定第 2 步确认的 ${selectedVideoCount} 条目标视频，支持按意向问句/行业词/IP属地深度提取`
                        : '当前未勾选新视频，可返回第 2 步挑选视频，或使用下方「一键直扫」按任务词库与指定链接提取'
                    }
                    actions={
                      <Button size="sm" kind="ghost" onClick={() => handleStepChange('videos')}>
                        🎬 管理已选视频 ({selectedVideoCount})
                      </Button>
                    }
                  >
                    <Stack gap={12}>
                      {selectedVideoCount > 0 && (
                        <div className="growth-kw-chips">
                          <span className="hint" style={{ fontSize: 12 }}>已选目标视频：</span>
                          {selectedVideosList.slice(0, 4).map((v) => (
                            <span key={v.aweme_id} className="growth-kw-chip active" title={v.desc}>
                              🎬 {v.desc.length > 22 ? `${v.desc.slice(0, 22)}…` : v.desc}
                            </span>
                          ))}
                          {selectedVideoCount > 4 && (
                            <Badge tone="info">+{selectedVideoCount - 4} 条视频</Badge>
                          )}
                        </div>
                      )}

                      <div className="growth-video-mining-bar" style={{ position: 'static' }}>
                        <div className="growth-mining-controls">
                          <div className="growth-mining-field mode">
                            <span className="field-lb">评论筛选模式</span>
                            <Select<MatchMode>
                              value={matchMode}
                              onChange={setMatchMode}
                              options={[
                                {
                                  value: 'intent',
                                  label: '🎯 意向问句模式（推荐·不漏「怎么租/多少钱/押金」等真意向）',
                                },
                                {
                                  value: 'keyword',
                                  label: '🔑 严格行业词模式（仅保留评论含关键词）',
                                },
                                {
                                  value: 'all',
                                  label: '💬 全部热评模式（保留全部评论供人工挑选）',
                                },
                              ]}
                            />
                          </div>

                          <div className="growth-mining-field limit">
                            <span className="field-lb">单视频拉取</span>
                            <Select
                              value={commentsPerVideo}
                              onChange={setCommentsPerVideo}
                              options={[
                                { value: '30', label: '30 条' },
                                { value: '60', label: '60 条' },
                                { value: '100', label: '100 条' },
                                { value: '200', label: '200 条' },
                              ]}
                            />
                          </div>

                          <div className="growth-mining-field ip">
                            <span className="field-lb">IP 地区筛选（可选）</span>
                            <Input
                              value={scanIpFilter}
                              onChange={setScanIpFilter}
                              placeholder="如：成都 / 四川 / 浙江（留空不限）"
                            />
                          </div>
                        </div>

                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                          <Button
                            kind="primary"
                            busy={scanAction.busy}
                            disabled={selectedVideoCount === 0}
                            onClick={() => void scanAction.run({ selectedVideos: selectedVideosList })}
                          >
                            {scanAction.busy
                              ? '⏳ 正在深挖已选视频评论...'
                              : `🔍 从已选 ${selectedVideoCount} 个视频深挖评论`}
                          </Button>
                          <Button
                            onClick={() => void scanAction.run({ legacy: true })}
                            busy={scanAction.busy}
                            disabled={!keywordsList.length && !targetAwemesList.length && !targetRoomsList.length}
                          >
                            {scanAction.busy ? '⏳ 正在深挖评论线索...' : '⚡ 一键直扫（兼容旧模式）'}
                          </Button>
                        </div>

                        <div className="growth-mining-checks">
                          <label className="growth-mining-check-lb">
                            <input
                              type="checkbox"
                              checked={onlyHighRelevance}
                              onChange={(e) => setOnlyHighRelevance(e.target.checked)}
                            />
                            <span>🎯 仅提取高相关评论 (≥65分)</span>
                          </label>
                          <label className="growth-mining-check-lb">
                            <input
                              type="checkbox"
                              checked={autoDraftOnScan}
                              onChange={(e) => setAutoDraftOnScan(e.target.checked)}
                            />
                            <span>✨ 提取后自动生成 AI 拟人留言草稿</span>
                          </label>
                        </div>
                      </div>
                    </Stack>
                  </Card>
                ) : (
                  <div
                    className="card"
                    style={{
                      padding: '10px 14px',
                      display: 'flex',
                      flexDirection: 'row',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 10,
                      flexWrap: 'wrap',
                    }}
                  >
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                      <Badge tone={selectedVideoCount > 0 ? 'info' : 'neutral'}>
                        {selectedVideoCount > 0 ? `已选 ${selectedVideoCount} 个目标视频` : '未勾选新视频'}
                      </Badge>
                      <div style={{ width: 230 }}>
                        <Input
                          value={scanIpFilter}
                          onChange={setScanIpFilter}
                          placeholder="按地区筛选（如：成都，可选）"
                        />
                      </div>
                    </div>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <Button size="sm" kind="ghost" onClick={() => handleStepChange('videos')}>
                        ← 返回选视频
                      </Button>
                      <Button
                        size="sm"
                        kind="primary"
                        busy={scanAction.busy}
                        disabled={selectedVideoCount === 0 && !keywordsList.length && !targetAwemesList.length}
                        onClick={() =>
                          void scanAction.run(
                            selectedVideoCount > 0 ? { selectedVideos: selectedVideosList } : { legacy: true },
                          )
                        }
                      >
                        {scanAction.busy
                          ? '⏳ 正在提取评论...'
                          : selectedVideoCount > 0
                            ? `🔍 提取已选 ${selectedVideoCount} 个视频评论`
                            : '🔍 一键提取意向评论'}
                      </Button>
                    </div>
                  </div>
                )}

                {/* 本次深挖 / 扫描结果摘要 */}
                {scanResult && (
                  <div
                    className="card"
                    style={{
                      padding: '10px 14px',
                      background: scanTriggeredVerify || scanResult.partial ? 'var(--warn-bg)' : 'var(--ok-bg)',
                      borderColor: scanTriggeredVerify || scanResult.partial ? 'var(--warn-line)' : 'var(--ok-line)',
                      fontSize: 12.5,
                    }}
                  >
                    <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 4, flexWrap: 'wrap', gap: 8 }}>
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                        <strong style={{ fontSize: 13 }}>
                          {scanTriggeredVerify
                            ? showDetails
                              ? '⚠️ 触发抖音风控安全验证 (verify_check)'
                              : '⚠️ 抖音触发了安全验证，请验证后重试'
                            : scanResult.partial
                              ? '⏱️ 已提取部分评论线索'
                              : '✅ 评论提取完成'}
                        </strong>
                        {showDetails && scanResult.match_mode && (
                          <Badge tone="info">
                            {MATCH_MODE_LABELS[scanResult.match_mode] ?? scanResult.match_mode}
                          </Badge>
                        )}
                        {showDetails && scanResult.elapsed_s !== undefined && (
                          <span className="hint">耗时 {Number(scanResult.elapsed_s).toFixed(1)}s</span>
                        )}
                      </div>
                      <Button size="sm" kind="ghost" onClick={() => setLastScanResult(null)}>
                        收起
                      </Button>
                    </div>
                    {showDetails ? (
                      <div>
                        扫描视频 <strong>{scanResult.scanned_videos ?? 0}</strong> 个 · 扫描评论{' '}
                        <strong>{scanResult.scanned_comments ?? 0}</strong> 条
                        {scanResult.scanned_danmaku ? ` · 扫描弹幕 ${scanResult.scanned_danmaku} 条` : ''} · 新增线索{' '}
                        <strong>
                          {scanResult.inserted ?? scanResult.new_leads ?? scanResult.matched ?? scanResult.matched_leads ?? 0}
                        </strong>{' '}
                        条
                        {scanResult.high_relevance_inserted !== undefined
                          ? `（高相关 ${scanResult.high_relevance_inserted} 条）`
                          : ''}
                        {scanResult.filtered_low_relevance && scanResult.filtered_low_relevance > 0
                          ? ` · 过滤低相关 ${scanResult.filtered_low_relevance} 条`
                          : ''}
                        {scanResult.auto_drafted && scanResult.auto_drafted > 0
                          ? ` · 自动生成 AI 草稿 ${scanResult.auto_drafted} 条`
                          : ''}
                        {(scanResult.duplicates ?? scanResult.dedup_skipped)
                          ? ` · 去重跳过 ${scanResult.duplicates ?? scanResult.dedup_skipped} 条`
                          : ''}
                        {scanResult.ip_filtered && scanResult.ip_filtered > 0
                          ? ` · IP 地区过滤 ${scanResult.ip_filtered} 条`
                          : ''}
                      </div>
                    ) : (
                      <div>
                        已从 <strong>{scanResult.scanned_videos ?? 0}</strong> 个视频中新增{' '}
                        <strong>
                          {scanResult.inserted ?? scanResult.new_leads ?? scanResult.matched ?? scanResult.matched_leads ?? 0}
                        </strong>{' '}
                        位意向客户，均已加入下方列表。
                      </div>
                    )}
                    {showDetails && scanResult.partial && (
                      <div style={{ marginTop: 4, color: 'var(--fg2)', lineHeight: 1.5 }}>
                        已扫描到的线索均已安全保存至下方列表；如需继续深挖剩余视频，可返回第 2 步取消已挖视频后分批点击深挖。
                      </div>
                    )}
                    {scanTriggeredVerify && (
                      <div style={{ marginTop: 6, color: 'var(--warn)', lineHeight: 1.5 }}>
                        <div>
                          {showDetails
                            ? scanResult.hint ||
                              scanResult.message ||
                              '抖音对搜索/评论接口触发滑块验证（verify_check）。建议前往「账号中心」用交互式登录过一次验证，或改用「指定视频链接 / 直播间实时弹幕」。'
                            : '请前往「账号中心」完成一次安全验证后，再回来提取评论。'}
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

                {/* 线索队列检视与筛选（聚焦人工挑客） */}
                <Card
                  title={
                    showDetails
                      ? `📋 高相关评论线索池 (${filteredItems.length}${itemsTotal > allItems.length ? ` / 库中共 ${itemsTotal}` : ''})`
                      : `👥 意向客户列表 (${filteredItems.length})`
                  }
                  subtitle={
                    showDetails
                      ? '按来源视频溯源核实评论内容、勾选高意向线索或标记转化/跳过，选好后进入第 4 步统一拟稿与安全发评'
                      : undefined
                  }
                  actions={
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <Button size="sm" disabled={filteredItems.length === 0} onClick={handleExportCsv}>
                        📥 {showDetails ? '导出 CSV' : '导出表格'}
                      </Button>
                      <div className="growth-view-switch" role="group" aria-label="线索展示视图切换">
                        <button
                          type="button"
                          className={'growth-view-btn' + (viewMode === 'grouped' ? ' on' : '')}
                          onClick={() => setViewMode('grouped')}
                        >
                          📂 {showDetails ? '按来源视频分组' : '按视频分组'}
                        </button>
                        <button
                          type="button"
                          className={'growth-view-btn' + (viewMode === 'list' ? ' on' : '')}
                          onClick={() => setViewMode('list')}
                        >
                          📃 {showDetails ? '列表平铺' : '全部列表'}
                        </button>
                      </div>
                    </div>
                  }
                >
                  <Stack gap={12}>
                    {/* 高意向 / 推荐私信快捷筛选胶囊（仅管理员专业视图展示） */}
                    {showDetails && (
                      <div className="growth-quick-pills">
                        <button
                          type="button"
                          className={'growth-quick-pill' + (onlyHighScoreLeads ? ' on' : '')}
                          onClick={() => setOnlyHighScoreLeads((v) => !v)}
                        >
                          🔥 仅看高相关 (≥75分 · {stats.highIntent})
                        </button>
                        <button
                          type="button"
                          className={'growth-quick-pill is-dm' + (onlyReplyAndDm ? ' on' : '')}
                          onClick={() => setOnlyReplyAndDm((v) => !v)}
                        >
                          💌 推荐留言+私信 ({replyAndDmCount})
                        </button>
                        {(onlyHighScoreLeads ||
                          onlyReplyAndDm ||
                          intentTagFilter !== 'all' ||
                          ipFilter !== 'all' ||
                          statusFilter !== 'all' ||
                          searchQuery.trim() !== '') && (
                          <Button
                            size="sm"
                            kind="ghost"
                            onClick={() => {
                              setOnlyHighScoreLeads(false)
                              setOnlyReplyAndDm(false)
                              setIntentTagFilter('all')
                              setIpFilter('all')
                              setStatusFilter('all')
                              setSearchQuery('')
                            }}
                          >
                            清除全部筛选
                          </Button>
                        )}
                      </div>
                    )}

                    {/* 状态胶囊 + 多维筛选栏 */}
                    <div className="growth-filter-bar">
                      <div className="hstack" style={{ gap: 6, flex: '1 1 360px', flexWrap: 'wrap' }}>
                        {activeFilterTabs.map((tab) => {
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

                      <div className="hstack" style={{ gap: 8, flex: '1 1 320px', justifyContent: 'flex-end', flexWrap: 'wrap' }}>
                        {showDetails && (
                          <div style={{ minWidth: 140, flex: '0 1 175px' }}>
                            <Select
                              value={intentTagFilter}
                              onChange={setIntentTagFilter}
                              options={intentTagFilterOptions}
                            />
                          </div>
                        )}
                        {(showDetails || ipCounts.length > 0) && (
                          <div style={{ minWidth: 132, flex: '0 1 165px' }}>
                            <Select value={ipFilter} onChange={setIpFilter} options={ipFilterOptions} />
                          </div>
                        )}
                        <div style={{ minWidth: 170, flex: '1 1 180px', maxWidth: 250 }}>
                          <Input
                            value={searchQuery}
                            onChange={setSearchQuery}
                            placeholder={showDetails ? '搜索昵称 / 地区 / 意图 / 留言 / 视频...' : '搜索客户昵称或留言内容...'}
                          />
                        </div>
                      </div>
                    </div>

                    {/* 选中线索与直达第 4 步快捷条 */}
                    {filteredItems.length > 0 && (
                      <div
                        className="hstack"
                        style={{
                          padding: '8px 12px',
                          borderRadius: 8,
                          background: 'var(--bg3)',
                          border: '1px solid var(--line)',
                          justifyContent: 'space-between',
                          fontSize: 12,
                          flexWrap: 'wrap',
                          gap: 8,
                        }}
                      >
                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                          <span>
                            已勾选 <strong>{selectedLeadCount}</strong> {showDetails ? '条线索' : '位客户'}
                            {selectedLeadCount === 0
                              ? showDetails
                                ? '（未勾选时第 4 步将默认取前 10 条待处理线索）'
                                : '（未勾选时将默认处理前 10 位新客户）'
                              : ''}
                          </span>
                          <Button size="sm" kind="ghost" onClick={selectCurrentPageLeads}>
                            全选本页 ({pagedFilteredItems.length})
                          </Button>
                          {selectedLeadCount > 0 && (
                            <Button size="sm" kind="ghost" onClick={clearLeadSelection}>
                              清空勾选
                            </Button>
                          )}
                        </div>
                        <Button
                          size="sm"
                          kind="primary"
                          disabled={allItems.length === 0}
                          onClick={() => handleStepChange('reply')}
                        >
                          {showDetails ? '✍️ 带所选线索进入第 4 步拟稿与发评 →' : '✍️ 进入下一步生成回复 →'}
                        </Button>
                      </div>
                    )}

                    {renderLeadQueueList('inspect')}
                  </Stack>
                </Card>

                <StepWizardFooter<RadarStep>
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={handleStepChange}
                  pendingHint={
                    showDetails
                      ? '请先在第 3 步从已确认视频中提取出至少 1 条评论线索'
                      : '请先提取至少 1 条客户评论线索'
                  }
                  readyHint={
                    showDetails
                      ? `已入库 ${allItems.length} 条评论线索，可进入第 4 步配置主题话术与安全发评`
                      : `已找到 ${allItems.length} 位客户，可进入第 4 步生成回复并发布`
                  }
                />
              </>
            )}

            {/* ============================================================ STEP 4: 主题话术、主页钩子与安全发评 ============================================================ */}
            {activeStep === 'reply' && (
              <>
                {showDetails ? (
                  <>
                    <StepStageBanner
                      stepNumber={4}
                      title="主题话术、主页钩子与安全发评"
                      subtitle="配置评论主题与话术轮播，完善主页钩子与五道防封参数，完成 AI 拟稿、演练校验与安全发布"
                      actions={
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                          {selectedVideoCount > 0 && (
                            <Button size="sm" onClick={() => openBatchCommentModal(selectedVideosList)}>
                              💬 批量给选中视频发评 ({selectedVideoCount})
                            </Button>
                          )}
                          <Button
                            size="sm"
                            kind="primary"
                            onClick={() => void saveCampaignAction.run()}
                            busy={saveCampaignAction.busy}
                          >
                            💾 保存主题与防封配置
                          </Button>
                        </div>
                      }
                    />

                    {/* Panel 0: 评论主题与话术模式 */}
                    <Card
                      title={
                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                          <span>🎯 他人视频评论主题与话术模式</span>
                          {commentTopic.trim() ? (
                            <Badge tone="ok">
                              主题：{commentTopic.trim().slice(0, 26)}
                              {commentTopic.trim().length > 26 ? '…' : ''}
                            </Badge>
                          ) : (
                            <Badge tone="warn">未填写评论主题</Badge>
                          )}
                          <Badge tone={replyMode === 'template_batch' ? 'info' : 'neutral'}>
                            {replyMode === 'template_batch'
                              ? `📝 话术库轮播 (${scriptTemplatesList.length} 条)`
                              : '🤖 主题 AI 自动生成'}
                          </Badge>
                        </div>
                      }
                      subtitle="评论他人视频作品或批量回复他人视频评论区时，先给定主题并选择「主题 AI 自动生成」或「配置主题话术库轮播批量发送」"
                      actions={
                        <Button
                          size="sm"
                          kind="primary"
                          onClick={() => void saveCampaignAction.run()}
                          busy={saveCampaignAction.busy}
                        >
                          💾 保存主题与话术
                        </Button>
                      }
                    >
                      <div className="growth-topic-panel">
                        <div className="growth-topic-top">
                          <div className="field growth-topic-input-wrap">
                            <span className="field-lb">评论核心主题（评论他人视频与 AI 拟稿时紧扣该主题）</span>
                            <Input
                              value={commentTopic}
                              onChange={setCommentTopic}
                              placeholder="输入评论主题（例如：杭州网约车合规租车避坑指南 / 摄影补光技巧）"
                            />
                          </div>

                          <div className="field growth-topic-mode-wrap">
                            <span className="field-lb">回复 / 发评模式</span>
                            <div className="growth-mode-switch" role="radiogroup" aria-label="主题回复与发评模式">
                              <button
                                type="button"
                                role="radio"
                                aria-checked={replyMode === 'ai_topic'}
                                className={'growth-mode-card' + (replyMode === 'ai_topic' ? ' on' : '')}
                                onClick={() => setReplyMode('ai_topic')}
                              >
                                <span className="growth-mode-card-title">🤖 主题 AI 自动生成</span>
                                <span className="growth-mode-card-desc">AI 围绕设定主题 + 评论原文/视频内容自然拟人生成</span>
                              </button>
                              <button
                                type="button"
                                role="radio"
                                aria-checked={replyMode === 'template_batch'}
                                className={'growth-mode-card' + (replyMode === 'template_batch' ? ' on' : '')}
                                onClick={() => setReplyMode('template_batch')}
                              >
                                <span className="growth-mode-card-title">📝 主题话术库轮播批量发送</span>
                                <span className="growth-mode-card-desc">按配置的主题话术逐条轮播并自动替换变量</span>
                              </button>
                            </div>
                          </div>
                        </div>

                        {replyMode === 'template_batch' ? (
                          <div className="growth-script-box">
                            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                                <span className="field-lb" style={{ margin: 0 }}>
                                  主题话术库（每行 1 条，批量发送时自动轮播防相邻重复）
                                </span>
                                <Badge tone={scriptTemplatesList.length > 0 ? 'ok' : 'warn'}>
                                  已配置 {scriptTemplatesList.length} 条话术
                                </Badge>
                              </div>
                              <Button size="sm" kind="ghost" onClick={fillSampleTopicScripts}>
                                ✨ 按主题载入示例话术
                              </Button>
                            </div>

                            <div className="growth-var-chips" aria-label="可插入话术变量">
                              <span className="hint" style={{ fontSize: 11.5 }}>点击插入变量：</span>
                              {TOPIC_TEMPLATE_VARS.map((v) => (
                                <button
                                  key={v.token}
                                  type="button"
                                  className="growth-var-chip"
                                  title={`插入 ${v.token}（${v.desc}）`}
                                  onClick={() => insertTemplatePlaceholder(v.token)}
                                >
                                  + {v.token}
                                </button>
                              ))}
                            </div>

                            <Textarea
                              rows={4}
                              value={scriptTemplatesText}
                              onChange={setScriptTemplatesText}
                              placeholder={
                                '每行输入一条主题话术，支持变量 {主题} {昵称} {城市} {关键词} {视频标题}\n' +
                                '示例：这条关于{视频标题}的分享挺实在，最近也在整理「{主题}」避坑经验，欢迎交流'
                              }
                            />
                          </div>
                        ) : (
                          <details className="growth-advanced-details">
                            <summary>
                              <span>📝 备用主题话术库配置（当前为「主题 AI 自动生成」，也可提前配置话术模板）</span>
                              <Badge tone={scriptTemplatesList.length > 0 ? 'info' : 'neutral'}>
                                已存 {scriptTemplatesList.length} 条
                              </Badge>
                            </summary>
                            <div className="growth-advanced-body">
                              <div className="growth-var-chips">
                                <span className="hint" style={{ fontSize: 11.5 }}>点击插入变量：</span>
                                {TOPIC_TEMPLATE_VARS.map((v) => (
                                  <button
                                    key={v.token}
                                    type="button"
                                    className="growth-var-chip"
                                    title={`插入 ${v.token}（${v.desc}）`}
                                    onClick={() => insertTemplatePlaceholder(v.token)}
                                  >
                                    + {v.token}
                                  </button>
                                ))}
                                <Button size="sm" kind="ghost" onClick={fillSampleTopicScripts}>
                                  ✨ 按主题载入示例话术
                                </Button>
                              </div>
                              <Textarea
                                rows={3}
                                value={scriptTemplatesText}
                                onChange={setScriptTemplatesText}
                                placeholder="每行一条主题话术，切至「📝 主题话术库轮播批量发送」时自动轮播替换变量..."
                              />
                            </div>
                          </details>
                        )}

                        <details className="growth-advanced-details">
                          <summary>
                            <span>🤖 AI 拟人顾问人设提示词（影响评论区共情风格与引流自然度）</span>
                            <Badge tone="neutral">{persona.trim().length} 字</Badge>
                          </summary>
                          <div className="growth-advanced-body">
                            <Textarea
                              rows={2}
                              value={persona}
                              onChange={setPersona}
                              placeholder="描述 AI 回复的口吻、角色立场与合规引流原则..."
                            />
                          </div>
                        </details>
                      </div>
                    </Card>

                    {/* 折叠/切换区：主页钩子 & 五道防封参数（收起时仅展示摘要 + 1 个展开按钮，子标签仅在展开抽屉内呈现） */}
                    <div ref={hooksRiskRef}>
                      <Card
                        title={
                          <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                            <span>🧲 主页钩子 &amp; 🛡️ 五道防封参数</span>
                            <Badge tone="neutral">
                              间隔 {riskConfig.min_interval_s}~{riskConfig.max_interval_s}s · 时限 {riskConfig.hourly_limit} · 日限{' '}
                              {riskConfig.daily_limit} · 单视频 {riskConfig.max_per_video}
                            </Badge>
                            <Badge tone={hookBio.trim() ? 'ok' : 'warn'}>
                              {hookBio.trim() ? '主页钩子已就绪' : '钩子待生成'}
                            </Badge>
                          </div>
                        }
                        subtitle="发评前建议配齐个人主页签名/置顶钩子，并核对随机间隔与小时/日安全配额"
                        actions={
                          <Button
                            size="sm"
                            kind={showHooksRiskPanel ? 'ghost' : 'default'}
                            onClick={() => setShowHooksRiskPanel((v) => !v)}
                          >
                            {showHooksRiskPanel ? '收起高级配置 ▴' : '展开高级配置 ▾'}
                          </Button>
                        }
                      >
                        {!showHooksRiskPanel ? (
                          <span className="hint" style={{ fontSize: 12.5 }}>
                            当前策略：{riskConfig.dry_run ? '🧪 演练模式 (dry_run=true)' : '🚀 真实发评模式'} · 运营城市：
                            {hookCity || '未填'} · 点击右上角「展开高级配置」可生成主页三件套钩子、同步 IM 自动回复或微调五道防封限额。
                          </span>
                        ) : (
                          <Stack gap={14}>
                            <div className="growth-view-switch" role="tablist" aria-label="主页钩子与防封参数切换" style={{ alignSelf: 'flex-start' }}>
                              <button
                                type="button"
                                role="tab"
                                aria-selected={hooksRiskTab === 'hooks'}
                                className={'growth-view-btn' + (hooksRiskTab === 'hooks' ? ' on' : '')}
                                onClick={() => setHooksRiskTab('hooks')}
                              >
                                🧲 主页钩子与私信人设
                              </button>
                              <button
                                type="button"
                                role="tab"
                                aria-selected={hooksRiskTab === 'risk'}
                                className={'growth-view-btn' + (hooksRiskTab === 'risk' ? ' on' : '')}
                                onClick={() => setHooksRiskTab('risk')}
                              >
                                🛡️ 五道防封参数
                              </button>
                            </div>

                            {hooksRiskTab === 'hooks' ? (
                              <Stack gap={12}>
                                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                                  <span className="hint">
                                    打造「评论共情 → 点进主页看简介/置顶 → 主动私信留资」合规转化闭环
                                  </span>
                                  <Button size="sm" kind="primary" onClick={() => void hookAction.run()} busy={hookAction.busy}>
                                    ✨ AI 生成三件套钩子
                                  </Button>
                                </div>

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

                                <div className="grid equal-2">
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
                                </div>

                                <div className="grid equal-2">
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
                                </div>

                                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                                  <Button kind="primary" onClick={() => void syncImAction.run()} busy={syncImAction.busy}>
                                    🔗 同步行业人设到当前账号私信自动回复
                                  </Button>
                                  <div className="hstack" style={{ gap: 6 }}>
                                    <Button size="sm" kind="ghost" onClick={() => handleStepChange('funnel')}>
                                      查看私信承接漏斗 →
                                    </Button>
                                    <Button size="sm" kind="ghost" onClick={() => navigate('/interaction?tab=im')}>
                                      打开 IM 自动回复配置 →
                                    </Button>
                                  </div>
                                </div>
                              </Stack>
                            ) : (
                              <Stack gap={14}>
                                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                                  <span className="hint">
                                    拟人节奏控制 + 多维限额保护，杜绝机械刷评导致的封号/限流风险
                                  </span>
                                  <Button
                                    size="sm"
                                    kind="primary"
                                    onClick={() => void saveCampaignAction.run()}
                                    busy={saveCampaignAction.busy}
                                  >
                                    💾 保存防封策略
                                  </Button>
                                </div>

                                <div className="form-grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))' }}>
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
                            )}
                          </Stack>
                        )}
                      </Card>
                    </div>
                  </>
                ) : (
                  <>
                    <SimpleGuideBox
                      title="第 4 步 · 输入回复主题，让 AI 帮你写好回复并发布"
                      tip="填好你要聊的主题，点击「一键生成回复」，检查满意后一键发送即可。"
                    />

                    <Card
                      title={
                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                          <span>✨ 设置回复主题与方式</span>
                          <Badge tone="info">今日还可发 {dailyRemaining} 条</Badge>
                        </div>
                      }
                      actions={
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                          {selectedVideoCount > 0 && (
                            <Button size="sm" kind="ghost" onClick={() => openBatchCommentModal(selectedVideosList)}>
                              💬 给选中视频发评论 ({selectedVideoCount})
                            </Button>
                          )}
                          <Button size="sm" kind="ghost" onClick={() => void saveCampaignAction.run()} busy={saveCampaignAction.busy}>
                            💾 保存主题
                          </Button>
                        </div>
                      }
                    >
                      <Stack gap={12}>
                        <div className="field">
                          <span className="field-lb">本次回复主题</span>
                          <Input
                            value={commentTopic}
                            onChange={setCommentTopic}
                            placeholder="例如：网约车租车避坑指南 / 成都合规纯电车型介绍"
                          />
                        </div>

                        <div className="growth-mode-switch" role="radiogroup" aria-label="回复方式">
                          <button
                            type="button"
                            role="radio"
                            aria-checked={replyMode === 'ai_topic'}
                            className={'growth-mode-card' + (replyMode === 'ai_topic' ? ' on' : '')}
                            onClick={() => setReplyMode('ai_topic')}
                          >
                            <span className="growth-mode-card-title">🤖 AI 自动写回复</span>
                            <span className="growth-mode-card-desc">根据客户留言和你的主题，自动生成自然回复</span>
                          </button>
                          <button
                            type="button"
                            role="radio"
                            aria-checked={replyMode === 'template_batch'}
                            className={'growth-mode-card' + (replyMode === 'template_batch' ? ' on' : '')}
                            onClick={() => setReplyMode('template_batch')}
                          >
                            <span className="growth-mode-card-title">📋 使用固定话术模板</span>
                            <span className="growth-mode-card-desc">按你提前写好的几条话术轮流回复</span>
                          </button>
                        </div>

                        {replyMode === 'template_batch' && (
                          <div className="growth-script-box">
                            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                              <span className="field-lb" style={{ margin: 0 }}>
                                固定话术模板（每行写 1 条，当前 {scriptTemplatesList.length} 条）
                              </span>
                              <Button size="sm" kind="ghost" onClick={fillSampleTopicScripts}>
                                ✨ 载入示例
                              </Button>
                            </div>
                            <Textarea
                              rows={3}
                              value={scriptTemplatesText}
                              onChange={setScriptTemplatesText}
                              placeholder="每行输入一条回复话术，例如：同关注这块！不同城市政策差别挺大，有疑问欢迎私信交流"
                            />
                          </div>
                        )}

                        <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8, flexWrap: 'wrap' }}>
                          <Button
                            onClick={() => runDraftSafely(batchTargetLeads.map((x) => x.id), false)}
                            busy={draftAction.busy}
                            disabled={!batchTargetLeads.length}
                          >
                            ✨ 一键生成回复 ({batchTargetLeads.length})
                          </Button>
                          <Button
                            kind="primary"
                            onClick={() => void publishAction.run(batchTargetLeads)}
                            busy={publishAction.busy}
                            disabled={!batchTargetLeads.length}
                          >
                            {isTestMode
                              ? `🧪 预览发送效果 (${batchTargetLeads.length})`
                              : `🚀 确认发布 (${batchTargetLeads.length})`}
                          </Button>
                        </div>
                      </Stack>
                    </Card>
                  </>
                )}

                {/* 最近一次批量给视频发主题评论的执行报告 */}
                {batchSendReport && (
                  <div className={'growth-risk-box ' + ((batchSendReport.failed ?? 0) > 0 ? 'warn' : 'ok')}>
                    <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                      <span className="growth-risk-title">
                        🚀 最近批量给他人视频发主题评论报告：成功{' '}
                        {batchSendReport.sent ?? batchSendReport.published ?? 0} 条 · 跳过{' '}
                        {batchSendReport.skipped ?? 0} 条 · 失败 {batchSendReport.failed ?? 0} 条
                      </span>
                      <div className="hstack" style={{ gap: 6 }}>
                        {batchCommentVideos.length > 0 && (
                          <Button size="sm" onClick={() => setBatchCommentOpen(true)}>
                            查看完整报告
                          </Button>
                        )}
                        <Button size="sm" kind="ghost" onClick={() => setBatchSendReport(null)}>
                          收起
                        </Button>
                      </div>
                    </div>
                  </div>
                )}

                {/* 线索 AI 拟稿、演练校验与安全发布主控卡 */}
                <Card
                  title={
                    showDetails ? (
                      `🚀 拟人 AI 拟稿与安全发评工作台 (${filteredItems.length} 条线索)`
                    ) : (
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                        <span>💬 待发送回复列表 ({filteredItems.length})</span>
                        <Badge tone="info">今日还可发 {dailyRemaining} 条</Badge>
                      </div>
                    )
                  }
                  subtitle={
                    showDetails
                      ? '支持批量 AI 生成草稿 / 话术轮播填充、逐条人工微调、演练校验以及按防封节奏安全发布'
                      : undefined
                  }
                  actions={
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      {showDetails && selectedVideoCount > 0 && (
                        <Button size="sm" onClick={() => openBatchCommentModal(selectedVideosList)}>
                          💬 批量评选中视频 ({selectedVideoCount})
                        </Button>
                      )}
                      <div className="growth-view-switch" role="group" aria-label="线索展示视图切换">
                        <button
                          type="button"
                          className={'growth-view-btn' + (viewMode === 'grouped' ? ' on' : '')}
                          onClick={() => setViewMode('grouped')}
                        >
                          📂 {showDetails ? '按来源视频分组' : '按视频分组'}
                        </button>
                        <button
                          type="button"
                          className={'growth-view-btn' + (viewMode === 'list' ? ' on' : '')}
                          onClick={() => setViewMode('list')}
                        >
                          📃 {showDetails ? '列表平铺' : '全部列表'}
                        </button>
                      </div>
                    </div>
                  }
                >
                  <Stack gap={12}>
                    {/* 闸门透明状态条（仅管理员专业视图显示；普通用户已用上方「今日还可发 N 条」小徽章替代） */}
                    {showDetails && (
                      <div
                        className="hstack"
                        style={{
                          padding: '8px 12px',
                          borderRadius: 8,
                          background: 'var(--bg3)',
                          border: '1px solid var(--line)',
                          justifyContent: 'space-between',
                          fontSize: 12,
                          flexWrap: 'wrap',
                          gap: 8,
                        }}
                      >
                        <span>
                          当前发布闸门：
                          <strong>
                            {riskConfig.dry_run
                              ? '演练模式 (dry_run=true · 仅校验不真发)'
                              : isGlobalCommentReady
                                ? '实发就绪 (dry_run=false + allow_write=true + 评论真发总开关=ON)'
                                : !gates.allow_write
                                  ? '写操作受保护锁定 (dry_run=false 但后端 security.allow_write=false)'
                                  : '评论真发受保护锁定 (dry_run=false 但全局 comment_ai.dry_run=true)'}
                          </strong>
                        </span>
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          onClick={openAntiBanPanel}
                        >
                          调整五道防封参数 →
                        </button>
                      </div>
                    )}

                    {/* 筛选 + 批量拟稿/演练/发布控制条 */}
                    <div className="growth-filter-bar">
                      <div className="hstack" style={{ gap: 6, flex: '1 1 320px', flexWrap: 'wrap' }}>
                        {activeFilterTabs.map((tab) => {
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

                      <div className="hstack" style={{ gap: 8, flex: '1 1 320px', justifyContent: 'flex-end', flexWrap: 'wrap' }}>
                        <div style={{ minWidth: 160, flex: '1 1 180px', maxWidth: 230 }}>
                          <Input
                            value={searchQuery}
                            onChange={setSearchQuery}
                            placeholder={showDetails ? '搜索昵称 / 留言 / 视频...' : '搜索客户昵称或留言...'}
                          />
                        </div>
                        {showDetails && (
                          <>
                            <Button
                              size="sm"
                              onClick={() => runDraftSafely(batchTargetLeads.map((x) => x.id), false)}
                              busy={draftAction.busy}
                              disabled={!batchTargetLeads.length}
                            >
                              {replyMode === 'template_batch'
                                ? `📝 按主题话术填充 (${batchTargetLeads.length})`
                                : `✨ 主题 AI 批量生成 (${batchTargetLeads.length})`}
                            </Button>
                            <Button
                              size="sm"
                              onClick={() => void publishAction.run(batchTargetLeads, true)}
                              busy={publishAction.busy}
                              disabled={!batchTargetLeads.length}
                            >
                              🧪 演练预览 ({batchTargetLeads.length})
                            </Button>
                            <Button
                              size="sm"
                              kind="primary"
                              onClick={() => void publishAction.run(batchTargetLeads)}
                              busy={publishAction.busy}
                              disabled={!batchTargetLeads.length}
                            >
                              {riskConfig.dry_run
                                ? `🧪 演练批量发布 (${batchTargetLeads.length})`
                                : `🚀 安全批量发布 (${batchTargetLeads.length})`}
                            </Button>
                          </>
                        )}
                      </div>
                    </div>

                    {renderLeadQueueList('reply')}
                  </Stack>
                </Card>

                <StepWizardFooter<RadarStep>
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={handleStepChange}
                  pendingHint={
                    showDetails
                      ? '请先在第 4 步配置回复主题/话术并生成或发布至少 1 条回复'
                      : '请先生成或发布至少 1 条客户回复'
                  }
                  readyHint={
                    showDetails
                      ? '已完成话术拟稿或评论触达，可进入第 5 步追踪私信承接与外呼转化'
                      : '已完成回复准备，可进入第 5 步跟进私信与高意向客户'
                  }
                />
              </>
            )}

            {/* ============================================================ STEP 5: 私信承接与外呼转化 ============================================================ */}
            {activeStep === 'funnel' && (
              <>
                {showDetails ? (
                  <StepStageBanner
                    stepNumber={5}
                    title="私信承接与外呼转化"
                    subtitle="实时监控公域评论引流至私信（dm_inbound）与留资转化漏斗，一键交接至私信工作台或 AI 语音外呼"
                    actions={
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <Button size="sm" kind="ghost" onClick={openHooksPanel}>
                          🧲 优化主页钩子与私信欢迎语
                        </Button>
                        <Button size="sm" kind="primary" onClick={() => navigate('/interaction?tab=im')}>
                          💬 进入 IM 私信工作台
                        </Button>
                        <Button size="sm" onClick={() => navigate('/plugins/growth.outbound.suite?tab=outbound')}>
                          📞 进入 AI 外呼中心
                        </Button>
                      </div>
                    }
                  />
                ) : (
                  <SimpleGuideBox
                    title="第 5 步 · 跟进私信回流与高意向客户"
                    tip="这里自动汇总了主动发来私信和高意向的客户，点「去私信对话」可直接沟通，或一键转入 AI 外呼。"
                  />
                )}

                <Stack>
                  <Card
                    title={showDetails ? '🔄 全链路获客与私信承接转化漏斗' : '📊 获客转化进度'}
                    subtitle={
                      showDetails
                        ? '从公域线索雷达捕获到私信回流留资及 AI 外呼跟进的实时转化大盘'
                        : undefined
                    }
                    actions={
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <Button size="sm" kind="primary" onClick={() => navigate('/interaction?tab=im')}>
                          💬 {showDetails ? '进入 IM 私信工作台' : '去私信工作台'}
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
                                {showDetails ? `STEP ${idx + 1} · ${stage.label}` : stage.label}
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
                            {showDetails && <div className="hint">{stage.hint || '持续跟踪转化进度'}</div>}
                          </div>
                        )
                      })}
                    </div>
                  </Card>

                  <Card
                    title={
                      showDetails
                        ? `💬 已回流私信与高意向线索明细 (${funnelHighlightItems.length})`
                        : `💬 重点跟进客户 (${funnelHighlightItems.length})`
                    }
                    subtitle={
                      showDetails
                        ? '优先处理主动进私信（dm_inbound）与高意向得分（≥ 75 分）线索，一键转入 IM 会话承接'
                        : '已主动私信或高意向客户会自动汇总在这里，可直接点「去私信对话」跟进'
                    }
                  >
                    <Table<LeadItem>
                      columns={funnelColumns}
                      rows={funnelHighlightItems}
                      rowKey={(r, i) => r.id || String(i)}
                      empty={
                        <Empty
                          label={showDetails ? '暂无回流私信或高意向线索' : '暂时还没有重点跟进客户'}
                          hint="当客户发来私信或被评为高意向时，会自动汇总到这里"
                        />
                      }
                    />
                  </Card>
                </Stack>

                <StepWizardFooter<RadarStep>
                  steps={wizardSteps}
                  activeId={activeStep}
                  onChange={handleStepChange}
                  pendingHint="完成发评触达后，主动回流私信或高意向客户将汇聚于此等待跟进"
                  readyHint={`已有 ${stats.dmInbound} 位私信回流 / ${stats.converted} 位已转化客户，可一键移交跟进`}
                  finishAction={
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <Button size="sm" onClick={() => navigate('/interaction?tab=im')}>
                        {showDetails ? '💬 前往私信互动 (/interaction)' : '💬 前往私信对话'}
                      </Button>
                      <Button
                        size="sm"
                        kind="primary"
                        onClick={() => navigate('/plugins/growth.outbound.suite?tab=outbound')}
                      >
                        📞 转入 AI 语音外呼 →
                      </Button>
                    </div>
                  }
                />
              </>
            )}
          </div>
        </div>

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
            {showDetails
              ? `将沿用当前编辑区的关键词词库（${keywordsList.length} 个词）、抓取渠道与防封流控参数创建独立活动。`
              : `将使用当前已填的 ${keywordsList.length} 个关键词创建新的获客任务。`}
          </p>
        </Stack>
      </Modal>

      {/* 批量给选中他人视频发主题评论弹窗 */}
      <Modal
        open={batchCommentOpen}
        title={`💬 批量给他人视频发主题评论（已选 ${batchCommentVideos.length} 个视频）`}
        onClose={() => {
          if (!batchCommentSendAction.busy) {
            setBatchFormWarn('')
            setBatchCommentOpen(false)
          }
        }}
        width={760}
        footer={
          <div className="hstack" style={{ justifyContent: 'space-between', width: '100%', flexWrap: 'wrap', gap: 8 }}>
            <Button
              kind="ghost"
              disabled={batchCommentSendAction.busy}
              onClick={() => {
                setBatchFormWarn('')
                setBatchCommentOpen(false)
              }}
            >
              关闭
            </Button>
            <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
              <Button
                busy={batchCommentPreviewAction.busy}
                disabled={batchCommentSendAction.busy || batchCommentVideos.length === 0}
                onClick={() => {
                  if (!validateBatchCommentBeforeRun(false)) return
                  void batchCommentPreviewAction.run(batchCommentVideos)
                }}
              >
                {batchCommentPreviewAction.busy ? '⏳ 正在生成预览...' : '🧪 先生成演练预览'}
              </Button>
              <Button
                kind="primary"
                busy={batchCommentSendAction.busy}
                disabled={batchCommentPreviewAction.busy || batchCommentVideos.length === 0}
                onClick={() => {
                  if (!validateBatchCommentBeforeRun(true)) return
                  void batchCommentSendAction.run(batchCommentVideos)
                }}
              >
                {batchCommentSendAction.busy
                  ? '⏳ 正在安全节流批量发送...'
                  : `🚀 安全批量发送评论 (${batchCommentVideos.length} 条)`}
              </Button>
            </div>
          </div>
        }
      >
        <Stack gap={12}>
          {/* 安全闸门状态条 */}
          <div className={'growth-risk-box' + (isGlobalCommentReady ? ' ok' : ' warn')}>
            {showDetails ? (
              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                <span className="growth-risk-title">
                  {isGlobalCommentReady
                    ? '🟢 全局真实发评总闸已开启：演练预览后可直接向选中的他人视频发表公开评论'
                    : '🔒 全局真实发评总闸当前未开启：可先点「🧪 先生成演练预览」核对内容，真实发送将被安全闸门拦截'}
                </span>
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Badge tone={gates.allow_write ? 'ok' : 'neutral'}>
                    allow_write: {gates.allow_write ? 'ON' : 'OFF'}
                  </Badge>
                  <Badge tone={!gates.comment_ai_dry_run ? 'ok' : 'warn'}>
                    评论真发: {!gates.comment_ai_dry_run ? 'ON' : '演练锁'}
                  </Badge>
                  <Badge tone="info">
                    今日余量 {dailyRemaining}/{quota.daily_limit}
                  </Badge>
                </div>
              </div>
            ) : (
              <span className="growth-risk-title">
                {isGlobalCommentReady
                  ? `🟢 已开启真实发表 · 今日还可发 ${dailyRemaining}/${quota.daily_limit} 条`
                  : '🧪 当前为演练预览模式 · 不会真实发评'}
              </span>
            )}
          </div>

          {batchFormWarn && (
            <div className="growth-risk-box warn" role="status">
              <div className="hstack" style={{ justifyContent: 'space-between', gap: 8 }}>
                <span className="growth-risk-title">⚠️ {batchFormWarn}</span>
                <Button size="sm" kind="ghost" onClick={() => setBatchFormWarn('')}>
                  知道了
                </Button>
              </div>
            </div>
          )}

          <ErrorBox
            error={batchCommentPreviewAction.error || batchCommentSendAction.error}
            onClose={() => {
              batchCommentPreviewAction.clear()
              batchCommentSendAction.clear()
            }}
          />

          {/* 主题与模式配置（与主工作台双向同步） */}
          <div className="field">
            <span className="field-lb">评论主题（必填或配置主题话术）</span>
            <input
              ref={batchTopicInputRef}
              className="input"
              type="text"
              value={commentTopic}
              onChange={(e) => {
                setCommentTopic(e.target.value)
                if (batchFormWarn) setBatchFormWarn('')
                if (batchCommentPreviewAction.error) batchCommentPreviewAction.clear()
                if (batchCommentSendAction.error) batchCommentSendAction.clear()
              }}
              placeholder="例如：杭州网约车合规租车避坑指南 / 摄影补光技巧"
              style={
                batchFormWarn
                  ? {
                      borderColor: 'var(--warn)',
                      boxShadow: '0 0 0 2px color-mix(in srgb, var(--warn) 25%, transparent)',
                    }
                  : undefined
              }
            />
          </div>

          <div className="growth-mode-switch" role="radiogroup" aria-label="批量发评模式">
            <button
              type="button"
              role="radio"
              aria-checked={replyMode === 'ai_topic'}
              className={'growth-mode-card' + (replyMode === 'ai_topic' ? ' on' : '')}
              onClick={() => {
                setReplyMode('ai_topic')
                setBatchFormWarn('')
                batchCommentPreviewAction.clear()
                batchCommentSendAction.clear()
              }}
            >
              <span className="growth-mode-card-title">🤖 主题 AI 自动生成</span>
              <span className="growth-mode-card-desc">结合每个视频标题与主题生成差异化自然评论</span>
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={replyMode === 'template_batch'}
              className={'growth-mode-card' + (replyMode === 'template_batch' ? ' on' : '')}
              onClick={() => {
                setReplyMode('template_batch')
                setBatchFormWarn('')
                batchCommentPreviewAction.clear()
                batchCommentSendAction.clear()
              }}
            >
              <span className="growth-mode-card-title">📝 主题话术库轮播 ({scriptTemplatesList.length} 条)</span>
              <span className="growth-mode-card-desc">按配置话术逐条轮播并自动替换变量</span>
            </button>
          </div>

          {replyMode === 'template_batch' && (
            <div className="growth-script-box">
              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                <span className="field-lb" style={{ margin: 0 }}>
                  主题话术库（每行 1 条，当前 {scriptTemplatesList.length} 条）
                </span>
                <Button size="sm" kind="ghost" onClick={fillSampleTopicScripts}>
                  ✨ 按主题载入示例话术
                </Button>
              </div>
              {showDetails && (
                <div className="growth-var-chips">
                  {TOPIC_TEMPLATE_VARS.map((v) => (
                    <button
                      key={v.token}
                      type="button"
                      className="growth-var-chip"
                      onClick={() => insertTemplatePlaceholder(v.token)}
                    >
                      + {v.token}
                    </button>
                  ))}
                </div>
              )}
              <Textarea
                rows={3}
                value={scriptTemplatesText}
                onChange={(val) => {
                  setScriptTemplatesText(val)
                  if (batchFormWarn) setBatchFormWarn('')
                  if (batchCommentPreviewAction.error) batchCommentPreviewAction.clear()
                  if (batchCommentSendAction.error) batchCommentSendAction.clear()
                }}
                placeholder={
                  showDetails
                    ? '每行输入 1 条主题话术，支持 {主题} {昵称} {城市} {关键词} {视频标题}...'
                    : '每行输入 1 条评论话术，可点击上方「✨ 按主题载入示例话术」快速填充...'
                }
              />
            </div>
          )}

          {/* 演练预览可编辑卡片区 */}
          {batchPreviewItems.length > 0 && !batchSendReport && (
            <div className="growth-batch-list">
              <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                <strong style={{ fontSize: 13 }}>
                  🧪 演练预览列表（{batchPreviewItems.length} 条 · 可人工逐条微调后再真实发送）
                </strong>
                <span className="hint">发送时将优先使用您微调后的评论正文</span>
              </div>
              {batchPreviewItems.map((it, idx) => {
                const textVal = batchCustomEdits[it.aweme_id] ?? it.comment_text ?? ''
                const modeLabel =
                  it.mode === 'template_batch'
                    ? '📝 主题话术'
                    : it.mode === 'custom'
                      ? '✏️ 自定义'
                      : '🤖 主题 AI'
                return (
                  <div key={it.aweme_id || idx} className="growth-batch-card">
                    <div className="hstack" style={{ justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <div className="hstack" style={{ gap: 6, minWidth: 0, flex: '1 1 260px' }}>
                        <strong style={{ fontSize: 12.5 }} className="clamp-1" title={it.title}>
                          {idx + 1}. {it.title || `抖音视频 ${it.aweme_id}`}
                        </strong>
                        {it.author_name && <span className="hint">@{it.author_name}</span>}
                      </div>
                      <div className="hstack" style={{ gap: 6 }}>
                        <Badge tone="info">{modeLabel}</Badge>
                        <Badge tone={it.ok === false ? 'bad' : 'warn'}>
                          {it.ok === false ? '待修正' : '演练通过'}
                        </Badge>
                      </div>
                    </div>
                    <Textarea
                      rows={2}
                      value={textVal}
                      onChange={(val) =>
                        setBatchCustomEdits((prev) => ({ ...prev, [it.aweme_id]: val }))
                      }
                      placeholder="输入要发表在该视频下的公开评论..."
                    />
                    <div
                      className="hstack"
                      style={{ justifyContent: showDetails ? 'space-between' : 'flex-end', fontSize: 11.5 }}
                    >
                      {showDetails && <span className="hint">aweme_id: {it.aweme_id}</span>}
                      <span className="hint" style={{ color: textVal.length > 120 ? 'var(--bad)' : undefined }}>
                        {textVal.length} / 120 字
                      </span>
                    </div>
                    {it.error && (
                      <div className="hint" style={{ color: 'var(--bad)' }}>
                        ❌ {it.error}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}

          {/* 真实发送执行结果报告 */}
          {batchSendReport && (
            <div className="growth-batch-list">
              <div
                className={
                  'growth-risk-box ' + ((batchSendReport.failed ?? 0) > 0 ? 'warn' : 'ok')
                }
              >
                <span className="growth-risk-title">
                  🚀 批量发评完成：成功 {batchSendReport.sent ?? batchSendReport.published ?? 0} 条 · 跳过{' '}
                  {batchSendReport.skipped ?? 0} 条 · 失败 {batchSendReport.failed ?? 0} 条
                </span>
              </div>
              {(batchSendReport.items ?? batchSendReport.results ?? []).map((it, idx) => {
                const isSent = it.ok === true && it.status === 'sent'
                const isSkipped = it.status === 'skipped'
                const detail = it.error || it.reason
                return (
                  <div key={it.aweme_id || idx} className="growth-batch-card">
                    <div className="hstack" style={{ justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <strong style={{ fontSize: 12.5 }}>
                        {idx + 1}. {it.title || `抖音视频 ${it.aweme_id}`}
                      </strong>
                      <Badge tone={isSent ? 'ok' : isSkipped ? 'neutral' : 'bad'}>
                        {isSent ? '✅ 已发送' : isSkipped ? '已跳过' : '❌ 失败'}
                      </Badge>
                    </div>
                    {it.comment_text && <div style={{ fontSize: 12.5 }}>{it.comment_text}</div>}
                    {showDetails && it.reply_cid && (
                      <div className="hint" style={{ color: 'var(--ok)' }}>
                        评论 ID：{it.reply_cid}
                      </div>
                    )}
                    {detail && (
                      <div className="hint" style={{ color: 'var(--warn)' }}>
                        说明：{detail}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}

          {/* 未生成预览前展示目标视频清单 */}
          {batchPreviewItems.length === 0 && !batchSendReport && (
            <div className="growth-batch-list">
              <span className="field-lb">待评论目标视频（{batchCommentVideos.length} 个）</span>
              {batchCommentVideos.slice(0, 12).map((v, idx) => (
                <div key={v.aweme_id} className="growth-batch-target-row">
                  <span style={{ fontWeight: 600, minWidth: 0, flex: 1 }} className="clamp-1" title={v.desc}>
                    {idx + 1}. {v.desc}
                  </span>
                  {v.author_name && <span className="hint">@{v.author_name}</span>}
                  <span className="hint">💬 {fmtNum(v.comment_count)}</span>
                </div>
              ))}
              {batchCommentVideos.length > 12 && (
                <span className="hint">另有 {batchCommentVideos.length - 12} 个选中视频已包含在本次批次中…</span>
              )}
            </div>
          )}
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
                  <span className="hint">{showDetails ? `线索 #${rid ?? idx + 1}` : `第 ${idx + 1} 条`}</span>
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
      title={showDetails ? '全网线索获客与引流闭环' : '客户线索获客中心'}
      desc={
        showDetails
          ? '关键词检索视频评论与直播弹幕 → 拟人 AI 互动与防封控流控 → 主页挂钩子引导私信自动转化'
          : '按步骤找目标视频、筛选意向客户、AI 生成回复并一键发送与私信跟进'
      }
      actions={headerActions}
    >
      {innerContent}
    </Page>
  )
}
