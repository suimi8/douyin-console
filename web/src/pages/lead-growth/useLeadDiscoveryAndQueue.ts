import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { Dispatch, MutableRefObject, SetStateAction } from 'react'
import { ApiError, api, assertOk, useAction } from '../../api'
import type { Tone } from '../../components/ui'
import { getLocaleTag, t, useLang } from '../../i18n'
import {
  asBool,
  asOptNum,
  asRecord,
  getVideoRelevanceMeta,
  normalizeDiscoveredVideos,
  normalizeLeadItems,
  parseIntInput,
  splitTokens,
} from './helpers'
import type { LeadCampaignFormState } from './useLeadCampaignForm'
import type {
  DiscoverTriggerOpts,
  DiscoverVideosResp,
  DiscoveredVideo,
  LeadViewMode,
  MatchMode,
  RadarStep,
  ScanResp,
  ScanTriggerOpts,
  StatusFilter,
  VideoBrowseMode,
  VideoDiscoverCursor,
  VideoLeadGroup,
  VideoSortBy,
} from './types'

export interface UseLeadDiscoveryParams {
  form: LeadCampaignFormState
  accountId: string | null | undefined
  activeStep: RadarStep
  showDetails: boolean
  setNotice: Dispatch<SetStateAction<{ tone: Tone; text: string } | null>>
  clearAllErrorsRef: MutableRefObject<() => void>
  saveCampaignRef: MutableRefObject<(opts?: { nameOverride?: string; createNew?: boolean; riskOverride?: import('./types').RiskConfig; silent?: boolean }) => Promise<{ id: string } | undefined>>
}

export function useLeadDiscoveryAndQueue({
  form, accountId, activeStep, showDetails, setNotice, clearAllErrorsRef, saveCampaignRef,
}: UseLeadDiscoveryParams) {
  const [lang] = useLang()
  const {
    scope, selectedCampaignId, itemsQ, funnelQ,
    allItems, setExtraLeadItems, setExtraItemsMeta,
    keywordsList, excludeList, targetAwemesList, targetRoomsList,
    selectedSources, searchQuery,
  } = form

  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all')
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


  const ipCounts = useMemo(() => {
    const map = new Map<string, number>()
    for (const it of allItems) {
      const ip = it.peer_ip_label?.trim()
      if (ip) map.set(ip, (map.get(ip) ?? 0) + 1)
    }
    const loc = getLocaleTag()
    return Array.from(map.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], loc))
  }, [allItems, lang])

  const ipFilterOptions = useMemo(
    () => [
      { value: 'all', label: ipCounts.length ? t('leadG.disc.allRegionsCount', { n: allItems.length }) : t('leadG.disc.allRegions') },
      ...ipCounts.map(([ip, cnt]) => ({ value: ip, label: `📍 ${ip} (${cnt})` })),
    ],
    [ipCounts, allItems.length, lang],
  )

  const intentTagCounts = useMemo(() => {
    const map = new Map<string, number>()
    for (const it of allItems) {
      for (const tag of it.intent_tags ?? []) {
        const clean = tag.trim()
        if (clean) map.set(clean, (map.get(clean) ?? 0) + 1)
      }
    }
    const loc = getLocaleTag()
    return Array.from(map.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], loc))
  }, [allItems, lang])

  const intentTagFilterOptions = useMemo(
    () => [
      { value: 'all', label: intentTagCounts.length ? t('leadG.disc.allIntentsCount', { n: allItems.length }) : t('leadG.disc.allIntents') },
      ...intentTagCounts.map(([tag, cnt]) => ({ value: tag, label: `🏷️ ${tag} (${cnt})` })),
    ],
    [intentTagCounts, allItems.length, lang],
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
          ? it.aweme_desc || it.video_title || t('leadG.common.douyinVideo', { id: it.aweme_id })
          : isRoom
            ? it.room_title || t('leadG.common.liveRoom', { id: it.room_id })
            : t('leadG.common.otherSourceLead')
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
  }, [pagedFilteredItems, videoLeadStats, lang])


  const discoverVideosAction = useAction(async (opts?: DiscoverTriggerOpts) => {
    clearAllErrorsRef.current()
    const isAppend = Boolean(opts?.append)
    const effectiveKeywords = priorityKeywords.length ? priorityKeywords : keywordsList
    if (!effectiveKeywords.length && !targetAwemesList.length) {
      setContinuousLoading(false)
      throw new ApiError(400, t('leadG.disc.errNeedKw'))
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
    assertOk(resp, t('leadG.disc.errDiscoverFail'))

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
        text: t('leadG.disc.noticeVerifyCheck', { n: nextPool.length }),
      })
    } else if (!nextHasMore && isAppend) {
      setContinuousLoading(false)
      setNotice({
        tone: 'ok',
        text: t('leadG.disc.noticeAllDone', { total: nextPool.length, high: highCountInPool }),
      })
    } else if (discoverStateRef.current.continuousLoading && nextPool.length >= discoverStateRef.current.continuousCap) {
      setContinuousLoading(false)
      setNotice({
        tone: 'info',
        text: t('leadG.disc.noticeCapPaused', { total: nextPool.length, cap: discoverStateRef.current.continuousCap }),
      })
    } else if (!isAppend) {
      if (nextPool.length > 0) {
        const filtered = resp.filtered_irrelevant
          ? t('leadG.disc.noticeFilteredPart', { n: resp.filtered_irrelevant })
          : ''
        setNotice({
          tone: 'ok',
          text: t('leadG.disc.noticeFoundFirst', { total: nextPool.length, high: highCountInPool, filtered }),
        })
      } else {
        setNotice({
          tone: 'info',
          text: t('leadG.disc.noticeNoneMatched'),
        })
      }
    } else if (addedCount > 0 && !discoverStateRef.current.continuousLoading) {
      setNotice({
        tone: 'ok',
        text: t('leadG.disc.noticeBatchAdded', { batch: nextBatchCount, added: addedCount, total: nextPool.length, high: highCountInPool }),
      })
    } else if (isAppend && addedCount === 0 && !discoverStateRef.current.continuousLoading) {
      setNotice({
        tone: 'info',
        text: t('leadG.disc.noticeBatchNoNew', { batch: nextBatchCount }),
      })
    }

    return resp
  })

  const scanAction = useAction(async (opts?: ScanTriggerOpts) => {
    clearAllErrorsRef.current()
    let cid = selectedCampaignId
    if (!cid) {
      const saved = await saveCampaignRef.current({ createNew: true, silent: true })
      cid = saved?.id ?? ''
    } else {
      await saveCampaignRef.current({ silent: true })
    }
    if (!cid) {
      throw new ApiError(400, t('leadG.disc.errNoCampaignId'))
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
          text: t('leadG.disc.noticeTimeout'),
        })
        throw new ApiError(
          0,
          t('leadG.disc.errTimeoutTitle'),
          [
            err.message,
            t('leadG.disc.errTimeoutTip1'),
            t('leadG.disc.errTimeoutTip2'),
          ],
          'network',
        )
      }
      throw err
    }

    assertOk(resp, t('leadG.disc.errScanFail'))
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
      highInserted !== undefined ? t('leadG.disc.extraHighRel', { n: highInserted }) : '',
      resp.filtered_low_relevance ? t('leadG.disc.extraFilteredLow', { n: resp.filtered_low_relevance }) : '',
      autoDrafted ? t('leadG.disc.extraAutoDraft', { n: autoDrafted }) : '',
    ]
      .filter(Boolean)
      .join(t('leadG.disc.extraSep'))
    const extra = extraParts ? t('leadG.disc.extraWrap', { text: extraParts }) : ''
    const scanVars = {
      videos: resp.scanned_videos ?? targetedVideos.length,
      comments: resp.scanned_comments ?? 0,
      inserted: insertedCnt,
      extra,
    }
    setNotice({
      tone: resp.partial ? 'warn' : 'ok',
      text: resp.partial ? t('leadG.disc.noticeScanPartial', scanVars) : t('leadG.disc.noticeScanDone', scanVars),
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
    setNotice({ tone: 'info', text: t('leadG.disc.noticePickedHigh', { n: highRelVideos.length }) })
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


  const toggleGroupCollapsed = useCallback((groupKey: string) => {
    setCollapsedGroups((prev) => ({ ...prev, [groupKey]: !prev[groupKey] }))
  }, [])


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


  const scanResult = lastScanResult ?? scanAction.result
  const scanTriggeredVerify = Boolean(
    scanResult?.verify_check ||
      scanResult?.nil_info === 'verify_check' ||
      scanResult?.risk_blocked ||
      (scanResult?.warnings ?? []).some((w) => /verify_check|\u6ed1\u5757|\u9a8c\u8bc1\u7801/i.test(w)),
  )


  const simpleVideoCount = discoveredVideos.length > 0 ? discoveredVideos.length : Object.keys(videoLeadStats).length

  return {
    statusFilter, setStatusFilter, ipFilter, setIpFilter, intentTagFilter, setIntentTagFilter,
    onlyHighScoreLeads, setOnlyHighScoreLeads, onlyReplyAndDm, setOnlyReplyAndDm,
    viewMode, setViewMode, leadPage, setLeadPage, leadPageSize, setLeadPageSize,
    collapsedGroups, setCollapsedGroups, selectedLeadIds, setSelectedLeadIds, draftEdits, setDraftEdits,
    discoverKwInput, setDiscoverKwInput, discoverSortBy, setDiscoverSortBy,
    minRelevanceFilter, setMinRelevanceFilter, discoverDays, setDiscoverDays,
    discoverMaxKeywords, setDiscoverMaxKeywords, autoContinuousOnDiscover, setAutoContinuousOnDiscover,
    discoveredVideos, setDiscoveredVideos, discoverCursor, setDiscoverCursor,
    discoverHasMore, setDiscoverHasMore, discoverBatchCount, setDiscoverBatchCount,
    discoverStats, setDiscoverStats, videoPage, setVideoPage, videoPageSize, setVideoPageSize,
    videoBrowseMode, setVideoBrowseMode, continuousLoading, setContinuousLoading,
    continuousCap, setContinuousCap, selectedVideoIds, setSelectedVideoIds,
    hasDiscovered, setHasDiscovered, videoPoolCollapsed, setVideoPoolCollapsed,
    discoverMeta, setDiscoverMeta, brokenCovers, setBrokenCovers,
    matchMode, setMatchMode, commentsPerVideo, setCommentsPerVideo,
    scanIpFilter, setScanIpFilter, onlyHighRelevance, setOnlyHighRelevance,
    autoDraftOnScan, setAutoDraftOnScan, videoCommentCursors, setVideoCommentCursors,
    lastScanResult, setLastScanResult,
    streamSentinelRef,
    priorityKeywords, togglePriorityKeyword, markCoverBroken, videoLeadStats,
    selectedVideosList, selectedVideoCount, highRelVideos, highRelVideoCount,
    totalVideoPages, safeVideoPage, displayedVideos,
    ipCounts, ipFilterOptions, intentTagCounts, intentTagFilterOptions, replyAndDmCount,
    filteredItems, totalLeadPages, safeLeadPage, pagedFilteredItems, groupedLeads,
    discoverVideosAction, scanAction, loadMoreItemsAction,
    clearDiscoveredPool, toggleVideoSelection, selectAllVideos, selectHighRelevanceVideos,
    invertVideoSelection, handleNextVideoPage, handleResumeBeyondCap, toggleGroupCollapsed,
    toggleLeadSelection, selectCurrentPageLeads, clearLeadSelection,
    selectedLeadCount, batchTargetLeads, scanResult, scanTriggeredVerify, simpleVideoCount,
  }
}

export type LeadDiscoveryAndQueueState = ReturnType<typeof useLeadDiscoveryAndQueue>
