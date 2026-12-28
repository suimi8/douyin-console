import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, useQuery } from '../../api'
import { t, useLang } from '../../i18n'
import { readSessionDraft, writeSessionDraft } from '../../lib/draftStore'
import {
  DEFAULT_RISK_CONFIG,
  RIDE_HAILING_EXCLUDE_DEFAULT_TEXT,
  RIDE_HAILING_KEYWORDS,
  getFilterTabs,
  getRideHailingFallbackPreset,
  getSimpleFilterTabs,
} from './constants'
import {
  asBool,
  asNum,
  asOptNum,
  asRecord,
  normalizeCampaigns,
  normalizeLeadItems,
  normalizePresets,
  parseIntInput,
  splitTokens,
} from './helpers'
import type {
  BatchVideoCommentItem,
  BatchVideoCommentResp,
  DiscoveredVideo,
  FunnelStage,
  GateSummary,
  LeadItem,
  QuotaSummary,
  ReplyMode,
  RiskConfig,
  StatusFilter,
} from './types'

export interface UseLeadCampaignFormParams {
  accountId: string | null | undefined
  userId: string | undefined
  showDetails: boolean
}

export function useLeadCampaignForm({ accountId, userId, showDetails }: UseLeadCampaignFormParams) {
  const [lang] = useLang()
  const fallbackPreset = useMemo(() => getRideHailingFallbackPreset(), [lang])
  const leadDraftKey = 'lead_growth.form'
  const initLeadDraft = useMemo(
    () => readSessionDraft<Record<string, unknown>>(userId, leadDraftKey, {}),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )
  const scope = useMemo(() => (accountId ? { account_id: accountId } : undefined), [accountId])
  const [selectedPresetId, setSelectedPresetId] = useState<string>('')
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

  const presets = useMemo(() => normalizePresets(presetsQ.data), [presetsQ.data, lang])
  const ridePreset = useMemo(
    () =>
      presets.find(
        (p) =>
          (p.key ?? p.id).toLowerCase().includes('ride') ||
          p.name.includes('\u7f51\u7ea6\u8f66') ||
          p.name.toLowerCase().includes('ride-hailing'),
      ) ?? presets[0],
    [presets],
  )
  const campaigns = useMemo(() => normalizeCampaigns(campaignsQ.data), [campaignsQ.data, lang])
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
  const [campaignName, setCampaignName] = useState<string>(typeof initLeadDraft.campaignName === 'string' ? initLeadDraft.campaignName : t('leadG.preset.defaultRideCamp'))
  const [keywordsText, setKeywordsText] = useState<string>(typeof initLeadDraft.keywordsText === 'string' ? initLeadDraft.keywordsText : RIDE_HAILING_KEYWORDS.join('\n'))
  const [excludeText, setExcludeText] = useState<string>(typeof initLeadDraft.excludeText === 'string' ? initLeadDraft.excludeText : RIDE_HAILING_EXCLUDE_DEFAULT_TEXT)
  const [sourceSearchComments, setSourceSearchComments] = useState<boolean>(true)
  const [sourceVideoComments, setSourceVideoComments] = useState<boolean>(true)
  const [sourceLiveDanmaku, setSourceLiveDanmaku] = useState<boolean>(false)
  const [targetAwemesText, setTargetAwemesText] = useState<string>(typeof initLeadDraft.targetAwemesText === 'string' ? initLeadDraft.targetAwemesText : '')
  const [targetRoomsText, setTargetRoomsText] = useState<string>(typeof initLeadDraft.targetRoomsText === 'string' ? initLeadDraft.targetRoomsText : '')
  const [persona, setPersona] = useState<string>(typeof initLeadDraft.persona === 'string' ? initLeadDraft.persona : (fallbackPreset.persona ?? ''))
  const [commentTopic, setCommentTopic] = useState<string>(typeof initLeadDraft.commentTopic === 'string' ? initLeadDraft.commentTopic : '')
  const [replyMode, setReplyMode] = useState<ReplyMode>(initLeadDraft.replyMode === 'template_batch' ? 'template_batch' : 'ai_topic')
  const [scriptTemplatesText, setScriptTemplatesText] = useState<string>(typeof initLeadDraft.scriptTemplatesText === 'string' ? initLeadDraft.scriptTemplatesText : '')
  const [showAllKwChips, setShowAllKwChips] = useState<boolean>(false)

  // Batch commenting directly on selected other-users' videos modal state
  const [batchCommentOpen, setBatchCommentOpen] = useState<boolean>(false)
  const [batchCommentVideos, setBatchCommentVideos] = useState<DiscoveredVideo[]>([])
  const [batchPreviewItems, setBatchPreviewItems] = useState<BatchVideoCommentItem[]>([])
  const [batchCustomEdits, setBatchCustomEdits] = useState<Record<string, string>>(
    initLeadDraft.batchCustomEdits && typeof initLeadDraft.batchCustomEdits === 'object'
      ? (initLeadDraft.batchCustomEdits as Record<string, string>)
      : {},
  )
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
  const [hookCity, setHookCity] = useState<string>(fallbackPreset.profile_hook?.city ?? '')
  const [hookHighlights, setHookHighlights] = useState<string>(
    fallbackPreset.profile_hook?.highlights ?? '',
  )
  const [hookContactGuide, setHookContactGuide] = useState<string>(
    fallbackPreset.profile_hook?.contact_guide ?? '',
  )
  const [hookBio, setHookBio] = useState<string>(fallbackPreset.profile_hook?.bio ?? '')
  const [hookPinnedComment, setHookPinnedComment] = useState<string>(
    fallbackPreset.profile_hook?.pinned_comment ?? '',
  )
  const [hookImWelcome, setHookImWelcome] = useState<string>(
    fallbackPreset.profile_hook?.im_welcome ?? '',
  )
  const [imPersonaText, setImPersonaText] = useState<string>(fallbackPreset.im_persona ?? '')

  // Lead filter, pagination & inline editing state

  const [searchQuery, setSearchQuery] = useState<string>(typeof initLeadDraft.searchQuery === 'string' ? initLeadDraft.searchQuery : '')
  const draftOwnerRef = useRef<string | undefined>(userId)
  const skipDraftWriteRef = useRef(false)
  useEffect(() => {
    if (draftOwnerRef.current === userId) return
    draftOwnerRef.current = userId
    skipDraftWriteRef.current = true
    const d = readSessionDraft<Record<string, unknown>>(userId, leadDraftKey, {})
    const fb = getRideHailingFallbackPreset()
    setCampaignName(typeof d.campaignName === 'string' ? d.campaignName : t('leadG.preset.defaultRideCamp'))
    setKeywordsText(typeof d.keywordsText === 'string' ? d.keywordsText : RIDE_HAILING_KEYWORDS.join('\n'))
    setExcludeText(typeof d.excludeText === 'string' ? d.excludeText : RIDE_HAILING_EXCLUDE_DEFAULT_TEXT)
    setTargetAwemesText(typeof d.targetAwemesText === 'string' ? d.targetAwemesText : '')
    setTargetRoomsText(typeof d.targetRoomsText === 'string' ? d.targetRoomsText : '')
    setPersona(typeof d.persona === 'string' ? d.persona : (fb.persona ?? ''))
    setCommentTopic(typeof d.commentTopic === 'string' ? d.commentTopic : '')
    setReplyMode(d.replyMode === 'template_batch' ? 'template_batch' : 'ai_topic')
    setScriptTemplatesText(typeof d.scriptTemplatesText === 'string' ? d.scriptTemplatesText : '')
    setBatchCustomEdits(d.batchCustomEdits && typeof d.batchCustomEdits === 'object' ? (d.batchCustomEdits as Record<string, string>) : {})
    setSearchQuery(typeof d.searchQuery === 'string' ? d.searchQuery : '')
  }, [userId])
  useEffect(() => {
    if (skipDraftWriteRef.current) {
      skipDraftWriteRef.current = false
      return
    }
    writeSessionDraft(userId, leadDraftKey, {
      campaignName, keywordsText, excludeText, targetAwemesText, targetRoomsText,
      persona, commentTopic, replyMode, scriptTemplatesText, batchCustomEdits, searchQuery,
    })
  }, [userId, campaignName, keywordsText, excludeText, targetAwemesText, targetRoomsText, persona, commentTopic, replyMode, scriptTemplatesText, batchCustomEdits, searchQuery])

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

  // Keep editor hydration independent of translated option labels. A language
  // change must not replace unsaved fields, selections, or safety settings.
  const editorCampaigns = useMemo(() => normalizeCampaigns(campaignsQ.data), [campaignsQ.data])
  const editorActiveCampaign = useMemo(
    () => editorCampaigns.find((c) => c.id === selectedCampaignId) ?? null,
    [editorCampaigns, selectedCampaignId],
  )
  const activeCampaign = useMemo(
    () => campaigns.find((c) => c.id === selectedCampaignId) ?? null,
    [campaigns, selectedCampaignId],
  )

  // Populate editor fields when switching selected campaign
  useEffect(() => {
    if (!editorActiveCampaign) return
    setCampaignName(editorActiveCampaign.name)
    if (editorActiveCampaign.keywords.length) {
      setKeywordsText(editorActiveCampaign.keywords.join('\n'))
    }
    if (editorActiveCampaign.exclude_keywords) {
      setExcludeText(editorActiveCampaign.exclude_keywords.join(', '))
    }
    const srcs = editorActiveCampaign.sources ?? ['video_search', 'video_targets']
    setSourceSearchComments(srcs.includes('video_search') || srcs.includes('search_comments') || srcs.includes('search'))
    setSourceVideoComments(srcs.includes('video_targets') || srcs.includes('video_comments') || srcs.includes('aweme'))
    setSourceLiveDanmaku(srcs.includes('live_danmaku') || srcs.includes('live'))
    setTargetAwemesText((editorActiveCampaign.target_awemes ?? []).join('\n'))
    setTargetRoomsText((editorActiveCampaign.target_rooms ?? []).join('\n'))
    if (editorActiveCampaign.persona) setPersona(editorActiveCampaign.persona)
    setCommentTopic(editorActiveCampaign.topic ?? '')
    setReplyMode(editorActiveCampaign.reply_mode === 'template_batch' ? 'template_batch' : 'ai_topic')
    setScriptTemplatesText((editorActiveCampaign.script_templates ?? []).join('\n'))

    if (editorActiveCampaign.risk_config) {
      const nextRisk: RiskConfig = {
        min_interval_s: editorActiveCampaign.risk_config.min_interval_s ?? DEFAULT_RISK_CONFIG.min_interval_s,
        max_interval_s: editorActiveCampaign.risk_config.max_interval_s ?? DEFAULT_RISK_CONFIG.max_interval_s,
        hourly_limit: editorActiveCampaign.risk_config.hourly_limit ?? DEFAULT_RISK_CONFIG.hourly_limit,
        daily_limit: editorActiveCampaign.risk_config.daily_limit ?? DEFAULT_RISK_CONFIG.daily_limit,
        max_per_video: editorActiveCampaign.risk_config.max_per_video ?? DEFAULT_RISK_CONFIG.max_per_video,
        dry_run: editorActiveCampaign.risk_config.dry_run ?? DEFAULT_RISK_CONFIG.dry_run,
      }
      setRiskConfig(nextRisk)
      setMinIntervalInput(String(nextRisk.min_interval_s))
      setMaxIntervalInput(String(nextRisk.max_interval_s))
      setHourlyLimitInput(String(nextRisk.hourly_limit))
      setDailyLimitInput(String(nextRisk.daily_limit))
      setMaxPerVideoInput(String(nextRisk.max_per_video))
    }

    if (editorActiveCampaign.profile_hook) {
      if (editorActiveCampaign.profile_hook.city) setHookCity(editorActiveCampaign.profile_hook.city)
      if (editorActiveCampaign.profile_hook.highlights) setHookHighlights(editorActiveCampaign.profile_hook.highlights)
      if (editorActiveCampaign.profile_hook.contact_guide) setHookContactGuide(editorActiveCampaign.profile_hook.contact_guide)
      if (editorActiveCampaign.profile_hook.bio) setHookBio(editorActiveCampaign.profile_hook.bio)
      if (editorActiveCampaign.profile_hook.pinned_comment) setHookPinnedComment(editorActiveCampaign.profile_hook.pinned_comment)
      if (editorActiveCampaign.profile_hook.im_welcome) setHookImWelcome(editorActiveCampaign.profile_hook.im_welcome)
    }
  }, [editorActiveCampaign])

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
            : t('leadG.form.diggNoteFallback'),
    }
  }, [funnelRaw, itemsRaw, campaignsRaw, riskObj, riskGates, riskConfig.dry_run, lang])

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
          label: String(r.label ?? r.name ?? t('leadG.form.stageFallback', { n: idx + 1 })),
          count: asNum(r.count ?? r.value, 0),
          rate: typeof r.rate === 'number' ? r.rate : undefined,
          hint: typeof r.hint === 'string' ? r.hint : undefined,
        }
      })
    }
    const base = Math.max(1, stats.total)
    const draftedOrMore = allItems.filter((it) => it.status !== 'new' && it.status !== 'skipped').length
    return [
      { key: 'discovered', label: t('leadG.form.stageDiscovered'), count: stats.total, rate: 100, hint: t('leadG.form.stageDiscoveredHint') },
      {
        key: 'drafted',
        label: t('leadG.form.stageDrafted'),
        count: draftedOrMore,
        rate: Math.round((draftedOrMore / base) * 100),
        hint: t('leadG.form.stageDraftedHint'),
      },
      {
        key: 'replied',
        label: t('leadG.form.stageReplied'),
        count: stats.replied,
        rate: Math.round((stats.replied / base) * 100),
        hint: t('leadG.form.stageRepliedHint'),
      },
      {
        key: 'dm_inbound',
        label: t('leadG.form.stageDm'),
        count: stats.dmInbound,
        rate: Math.round((stats.dmInbound / base) * 100),
        hint: t('leadG.form.stageDmHint'),
      },
      {
        key: 'converted',
        label: t('leadG.form.stageConverted'),
        count: stats.converted,
        rate: Math.round((stats.converted / base) * 100),
        hint: t('leadG.form.stageConvertedHint'),
      },
    ]
  }, [funnelRaw.stages, stats, allItems, lang])


  const itemsTotal = extraItemsMeta?.total ?? asOptNum(itemsRaw.total) ?? allItems.length
  const itemsHasMore = extraItemsMeta?.hasMore ?? asBool(itemsRaw.has_more, false)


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


  const visibleKeywordsPreview = showAllKwChips ? keywordsList : keywordsList.slice(0, 14)

  const isTestMode = riskConfig.dry_run
  const isGlobalCommentReady = gates.allow_write && !gates.comment_ai_dry_run
  const isLiveReady = !riskConfig.dry_run && isGlobalCommentReady
  const heroToneClass = isTestMode ? 'is-test' : isLiveReady ? 'is-live' : 'is-locked'
  const dailyRemaining = Math.max(0, quota.daily_limit - quota.daily_used)

  const simplePendingReplyCount = stats.counts.new + stats.counts.drafted
  const activePresetId = selectedPresetId || ridePreset?.id || presets[0]?.id || ''
  const activeFilterTabs = useMemo(
    () => (showDetails ? getFilterTabs() : getSimpleFilterTabs()),
    [showDetails, lang],
  )


  return {
    scope,
    selectedPresetId, setSelectedPresetId,
    presetsQ, campaignsQ, selectedCampaignId, setSelectedCampaignId, itemsQ, funnelQ,
    extraLeadItems, setExtraLeadItems, extraItemsMeta, setExtraItemsMeta,
    presets, ridePreset, campaigns, baseItems, allItems, activeCampaign,
    campaignName, setCampaignName, keywordsText, setKeywordsText, excludeText, setExcludeText,
    sourceSearchComments, setSourceSearchComments, sourceVideoComments, setSourceVideoComments,
    sourceLiveDanmaku, setSourceLiveDanmaku, targetAwemesText, setTargetAwemesText,
    targetRoomsText, setTargetRoomsText, persona, setPersona, commentTopic, setCommentTopic,
    replyMode, setReplyMode, scriptTemplatesText, setScriptTemplatesText,
    showAllKwChips, setShowAllKwChips,
    batchCommentOpen, setBatchCommentOpen, batchCommentVideos, setBatchCommentVideos,
    batchPreviewItems, setBatchPreviewItems, batchCustomEdits, setBatchCustomEdits,
    batchSendReport, setBatchSendReport, batchFormWarn, setBatchFormWarn,
    riskConfig, setRiskConfig, minIntervalInput, setMinIntervalInput, maxIntervalInput, setMaxIntervalInput,
    hourlyLimitInput, setHourlyLimitInput, dailyLimitInput, setDailyLimitInput, maxPerVideoInput, setMaxPerVideoInput,
    hookCity, setHookCity, hookHighlights, setHookHighlights, hookContactGuide, setHookContactGuide,
    hookBio, setHookBio, hookPinnedComment, setHookPinnedComment, hookImWelcome, setHookImWelcome,
    imPersonaText, setImPersonaText, searchQuery, setSearchQuery,
    keywordsList, excludeList, targetAwemesList, targetRoomsList, scriptTemplatesList, selectedSources,
    syncRiskFromInputs, funnelRaw, itemsRaw, campaignsRaw, quota, gates, stats, funnelStages,
    itemsTotal, itemsHasMore, funnelHighlightItems, visibleKeywordsPreview,
    isTestMode, isGlobalCommentReady, isLiveReady, heroToneClass, dailyRemaining,
    simplePendingReplyCount, activePresetId, activeFilterTabs,
  }
}

export type LeadCampaignFormState = ReturnType<typeof useLeadCampaignForm>
