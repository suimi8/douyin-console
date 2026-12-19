import { ApiError, api } from '../../api'
import type { Tone } from '../../components/ui'
import { t } from '../../i18n'
import { csvEscapeCell } from '../../lib/csv'
import {
  DEFAULT_RISK_CONFIG,
  RIDE_HAILING_KEYWORDS,
  getRideHailingFallbackPreset,
  getStatusMeta,
  getTopicTokens,
} from './constants'
import type {
  DiscoveredVideo,
  LeadCampaign,
  LeadItem,
  LeadPreset,
  LeadStatus,
} from './types'

export function buildSampleTopicScripts(topic: string): string[] {
  const hasTopic = topic.trim().length > 0
  const tok = getTopicTokens()
  if (hasTopic) {
    return [
      t('leadG.script.has1', { title: tok.title, topic: tok.topic, city: tok.city }),
      t('leadG.script.has2', { nickname: tok.nickname, topic: tok.topic }),
      t('leadG.script.has3', { topic: tok.topic }),
    ]
  }
  return [
    t('leadG.script.no1', { title: tok.title, topic: tok.topic, city: tok.city }),
    t('leadG.script.no2', { nickname: tok.nickname, topic: tok.topic }),
    t('leadG.script.no3', { topic: tok.topic }),
  ]
}

export function splitTokens(raw: string): string[] {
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

export function asRecord(v: unknown): Record<string, unknown> {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {}
}

export function asNum(v: unknown, fallback: number): number {
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? n : fallback
}

export function asOptNum(v: unknown): number | undefined {
  if (v === null || v === undefined || v === '') return undefined
  const n = typeof v === 'number' ? v : Number(v)
  return Number.isFinite(n) ? n : undefined
}

export function asOptStr(v: unknown): string | undefined {
  if (typeof v !== 'string') return undefined
  const trimmed = v.trim()
  return trimmed ? trimmed : undefined
}

export function asBool(v: unknown, fallback: boolean): boolean {
  if (typeof v === 'boolean') return v
  if (v === 'true' || v === 1) return true
  if (v === 'false' || v === 0) return false
  return fallback
}

export function parseIntInput(raw: string, fallback: number, min = 1): number {
  const n = parseInt(raw, 10)
  if (Number.isNaN(n)) return fallback
  return Math.max(min, n)
}

export function toLeadIds(ids: string[]): (string | number)[] {
  return ids.map((id) => (/^\d+$/.test(id) ? Number(id) : id))
}

export function normalizePresets(raw: unknown): LeadPreset[] {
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
        name: String(r.name ?? r.title ?? t('leadG.preset.defaultName')),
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

  return mapped.length ? mapped : [getRideHailingFallbackPreset()]
}

export function normalizeCampaigns(raw: unknown): LeadCampaign[] {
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
      name: String(r.name ?? r.title ?? t('leadG.preset.defaultCampName', { n: idx + 1 })),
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

export function normalizeLeadStatus(raw: string): LeadStatus | string {
  const s = raw.trim().toLowerCase()
  if (s === 'captured') return 'new'
  if (s === 'draft') return 'drafted'
  return s || 'new'
}

export function normalizeDiscoveredVideos(raw: unknown): DiscoveredVideo[] {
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
      desc: asOptStr(r.desc) ?? asOptStr(r.video_title) ?? t('leadG.common.douyinVideo', { id: awemeId }),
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

export function normalizeLeadItems(raw: unknown): LeadItem[] {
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
        ? r.intent_tags.map((tag) => String(tag).trim()).filter(Boolean)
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

export async function patchOrPost<T>(path: string, body: unknown, params?: Record<string, unknown>): Promise<T> {
  try {
    return await api.patch<T>(path, body, params)
  } catch (err) {
    if (err instanceof ApiError && (err.status === 405 || err.status === 404)) {
      return await api.post<T>(path, body, params)
    }
    throw err
  }
}

export function sourceLabel(item: LeadItem): { label: string; tone: Tone } {
  const s = (item.source_type || item.source || '').toLowerCase()
  if (s.includes('live') || s.includes('danmaku') || item.room_id) {
    return { label: t('leadG.mode.srcLive'), tone: 'warn' }
  }
  return { label: t('leadG.mode.srcVideo'), tone: 'info' }
}

export function scoreTone(score: number): Tone {
  if (score >= 80) return 'ok'
  if (score >= 60) return 'info'
  return 'neutral'
}

export function scoreTier(score: number): 'high' | 'mid' | 'low' {
  if (score >= 80) return 'high'
  if (score >= 60) return 'mid'
  return 'low'
}

export function copyText(text: string): void {
  if (!text) return
  void navigator.clipboard?.writeText(text)
}

export function getVideoRelevanceMeta(video: DiscoveredVideo): {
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
  if (tier === 'high') return { score, tier, label: t('leadG.mode.relHigh', { score }), tone: 'ok' }
  if (tier === 'medium') return { score, tier, label: t('leadG.mode.relMed', { score }), tone: 'warn' }
  return { score, tier, label: t('leadG.mode.relLow', { score }), tone: 'neutral' }
}

export function getRecommendedActionMeta(action?: string): { label: string; cls: string } | null {
  if (action === 'reply_and_dm') {
    return { label: t('leadG.mode.actReplyDm'), cls: 'reply-dm' }
  }
  if (action === 'reply') {
    return { label: t('leadG.mode.actReply'), cls: 'reply' }
  }
  if (action === 'observe') {
    return { label: t('leadG.mode.actObserve'), cls: 'observe' }
  }
  return null
}

export function csvCell(v: unknown): string {
  return csvEscapeCell(v)
}

export function exportLeadsCsv(items: LeadItem[], draftEdits: Record<string, string>, campaignName: string): void {
  const headers = [
    t('leadG.csv.nick'),
    t('leadG.csv.profileUrl'),
    t('leadG.csv.ip'),
    t('leadG.csv.comment'),
    t('leadG.csv.score'),
    t('leadG.csv.tags'),
    t('leadG.csv.action'),
    t('leadG.csv.draft'),
    t('leadG.csv.dmOpener'),
    t('leadG.csv.videoTitle'),
    t('leadG.csv.videoUrl'),
    t('leadG.csv.status'),
  ]
  const actionLabelMap: Record<string, string> = {
    reply_and_dm: t('leadG.mode.actReplyDmPlain'),
    reply: t('leadG.mode.actReplyPlain'),
    observe: t('leadG.mode.actObservePlain'),
  }
  const rows = items.map((it) => {
    const draft = (draftEdits[it.id] ?? it.draft_reply ?? it.reply_text ?? '').trim()
    const stLabel = getStatusMeta(it.status).label
    const actLabel = it.recommended_action ? (actionLabelMap[it.recommended_action] ?? it.recommended_action) : ''
    return [
      it.author_name || it.nickname || it.author_uid || t('leadG.common.douyinUser'),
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
  a.download = `${t('leadG.csv.filePrefix')}_${safeName}_${stamp}.csv`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
