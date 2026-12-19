export type RadarStep = 'task' | 'videos' | 'leads' | 'reply' | 'funnel'
export type ReplyExtrasTab = 'hooks' | 'risk'
export type LeadStatus = 'new' | 'drafted' | 'replied' | 'dm_inbound' | 'converted' | 'skipped'
export type StatusFilter = 'all' | 'new' | 'drafted' | 'replied' | 'dm_inbound' | 'converted'
export type VideoSortBy = 'relevance' | 'comments' | 'diggs' | 'newest'
export type VideoBrowseMode = 'paged' | 'stream'
export type MatchMode = 'intent' | 'keyword' | 'all'
export type LeadViewMode = 'grouped' | 'list'
export type RecommendedAction = 'reply_and_dm' | 'reply' | 'observe'
export type ReplyMode = 'ai_topic' | 'template_batch'

export interface VideoDiscoverCursor {
  kw_offsets?: Record<string, number>
  exhausted_kws?: string[]
  kw_round_index?: number
  seen_aweme_ids?: string[]
  page?: number
}

export interface DiscoveredVideo {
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

export interface DiscoverVideosResp {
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

export interface ScanTriggerOpts {
  selectedVideos?: DiscoveredVideo[]
  legacy?: boolean
  commentCursors?: Record<string, number>
}

export interface DiscoverTriggerOpts {
  append?: boolean
  autoStartContinuous?: boolean
  targetPageAfterLoad?: number
}

export interface VideoLeadGroup {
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

export interface RiskConfig {
  min_interval_s: number
  max_interval_s: number
  hourly_limit: number
  daily_limit: number
  max_per_video: number
  dry_run: boolean
}

export interface ProfileHookData {
  city: string
  highlights: string
  contact_guide: string
  bio: string
  pinned_comment: string
  im_welcome: string
}

export interface LeadPreset {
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

export interface LeadCampaign {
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

export interface LeadItem {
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

export interface QuotaSummary {
  hourly_used: number
  hourly_limit: number
  daily_used: number
  daily_limit: number
}

export interface GateSummary {
  allow_write: boolean
  comment_ai_dry_run: boolean
  comment_real_send_enabled: boolean
  dry_run: boolean
  comment_publish_ready: boolean
  comment_digg_supported: boolean
  comment_digg_note?: string
}

export interface BatchVideoCommentItem {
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

export interface BatchVideoCommentResp {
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

export interface FunnelStage {
  key: string
  label: string
  count: number
  rate?: number
  hint?: string
}

export interface ScanResp {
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

export interface GenerateDraftsResp {
  ok?: boolean
  generated?: number
  items?: LeadItem[]
  drafts?: Record<string, string>
  error?: string
}

export interface PublishResp {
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

export interface ProfileHookResp {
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

export interface SyncImPersonaResp {
  ok?: boolean
  account_id?: string
  updated?: boolean
  message?: string
  error?: string
}

