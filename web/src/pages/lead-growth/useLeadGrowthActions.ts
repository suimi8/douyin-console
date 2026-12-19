import { useCallback } from 'react'
import type { Dispatch, MutableRefObject, SetStateAction } from 'react'
import type { NavigateFunction } from 'react-router-dom'
import { ApiError, api, assertOk, useAction } from '../../api'
import { toast } from '../../components/Toast'
import type { Tone } from '../../components/ui'
import { t } from '../../i18n'
import {
  DEFAULT_RISK_CONFIG,
  RIDE_HAILING_KEYWORDS,
  getRideHailingFallbackPreset,
  getStatusMeta,
  getTopicTokens,
} from './constants'
import {
  asRecord,
  buildSampleTopicScripts,
  copyText,
  exportLeadsCsv,
  normalizePresets,
  patchOrPost,
  toLeadIds,
} from './helpers'
import type { LeadCampaignFormState } from './useLeadCampaignForm'
import type { LeadDiscoveryAndQueueState } from './useLeadDiscoveryAndQueue'
import type {
  BatchVideoCommentResp,
  DiscoveredVideo,
  GenerateDraftsResp,
  LeadItem,
  LeadPreset,
  LeadStatus,
  ProfileHookResp,
  PublishResp,
  RadarStep,
  ReplyExtrasTab,
  RiskConfig,
  SyncImPersonaResp,
} from './types'

export interface UseLeadGrowthActionsParams {
  form: LeadCampaignFormState
  discovery: LeadDiscoveryAndQueueState
  accountId: string | null | undefined
  isAdmin: boolean
  showDetails: boolean
  navigate: NavigateFunction
  setActiveStep: Dispatch<SetStateAction<RadarStep>>
  setShowHooksRiskPanel: Dispatch<SetStateAction<boolean>>
  setHooksRiskTab: Dispatch<SetStateAction<ReplyExtrasTab>>
  setPreviewModal: Dispatch<SetStateAction<{ open: boolean; title: string; items: PublishResp['results']; summary: string }>>
  setNotice: Dispatch<SetStateAction<{ tone: Tone; text: string } | null>>
  setPlanBusy: Dispatch<SetStateAction<boolean>>
  stageTopRef: MutableRefObject<HTMLDivElement | null>
  hooksRiskRef: MutableRefObject<HTMLDivElement | null>
  batchTopicInputRef: MutableRefObject<HTMLInputElement | null>
}

export function useLeadGrowthActions(p: UseLeadGrowthActionsParams) {
  const {
    form, discovery, accountId, isAdmin, showDetails, navigate,
    setActiveStep, setShowHooksRiskPanel, setHooksRiskTab,
    setPreviewModal, setNotice, setPlanBusy,
    stageTopRef, hooksRiskRef, batchTopicInputRef,
  } = p
  const {
    scope, selectedCampaignId, setSelectedCampaignId,
    campaignsQ, itemsQ, funnelQ, ridePreset,
    campaignName, setCampaignName, setKeywordsText, setExcludeText,
    setSourceSearchComments, setSourceVideoComments,
    keywordsList, excludeList, targetAwemesList, targetRoomsList,
    selectedSources, persona, setPersona, commentTopic,
    replyMode, setScriptTemplatesText,
    scriptTemplatesList, setBatchCommentOpen, batchCommentVideos, setBatchCommentVideos,
    setBatchPreviewItems, batchCustomEdits, setBatchCustomEdits,
    setBatchSendReport, setBatchFormWarn,
    riskConfig, setRiskConfig,
    hookCity, setHookCity, hookHighlights, setHookHighlights,
    hookContactGuide, setHookContactGuide, hookBio, setHookBio,
    hookPinnedComment, setHookPinnedComment, hookImWelcome, setHookImWelcome,
    imPersonaText, setImPersonaText, syncRiskFromInputs, gates,
  } = form
  const {
    filteredItems, draftEdits, setDraftEdits,
  } = discovery
  const saveCampaignAction = useAction(async (opts?: { nameOverride?: string; createNew?: boolean; riskOverride?: RiskConfig; silent?: boolean }) => {
    const risk = opts?.riskOverride ?? syncRiskFromInputs()
    const modes = selectedSources.length ? selectedSources : ['video_search', 'video_targets']
    const payload = {
      account_id: accountId || undefined,
      name: (opts?.nameOverride ?? campaignName).trim() || t('leadG.preset.defaultRideCamp'),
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
      profile_hook: hookBio || getRideHailingFallbackPreset().profile_hook?.bio || '',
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
    assertOk(resp, t('leadG.act.errSaveCamp'))
    const rec = asRecord(resp)
    const campObj = asRecord(rec.campaign ?? rec)
    const newId = typeof campObj.id === 'string' ? campObj.id : typeof rec.id === 'string' ? rec.id : ''
    if (newId) setSelectedCampaignId(newId)
    campaignsQ.reload()
    if (!opts?.silent) {
      setNotice({ tone: 'ok', text: opts?.createNew ? t('leadG.act.noticeCampCreated') : t('leadG.act.noticeCampSaved') })
    }
    return { id: newId || selectedCampaignId, raw: resp }
  })

  const switchRunMode = useAction(async (nextDryRun: boolean) => {
    if (!nextDryRun && riskConfig.dry_run) {
      const ok = window.confirm(
        !showDetails
          ? t('leadG.act.confirmLiveSimple')
          : isAdmin
            ? t('leadG.act.confirmLiveAdmin')
            : t('leadG.act.confirmLiveUser'),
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
      assertOk(r, t('leadG.act.errSwitchGate'))
      const failedItem = (r.results ?? []).find((x) => x.ok === false)
      if (failedItem) {
        throw new ApiError(400, failedItem.error || t('leadG.act.errSwitchGateNoEffect'))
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
          ? t('leadG.act.noticeDrySimple')
          : isAdmin
            ? t('leadG.act.noticeDryAdmin')
            : t('leadG.act.noticeDryUser'),
      })
    } else if (isAdmin) {
      setNotice({
        tone: 'warn',
        text: !showDetails
          ? t('leadG.act.noticeLiveSimple')
          : t('leadG.act.noticeLiveAdmin'),
      })
    } else if (!gates.comment_real_send_enabled) {
      setNotice({
        tone: 'warn',
        text: !showDetails
          ? t('leadG.act.noticeLivePendingSimple')
          : t('leadG.act.noticeLivePendingPro'),
      })
    } else {
      setNotice({
        tone: 'warn',
        text: !showDetails
          ? t('leadG.act.noticeLiveSimple')
          : t('leadG.act.noticeLiveUser'),
      })
    }
    return nextDryRun
  })

  const toggleGlobalAllowWrite = useAction(async (nextVal: boolean) => {
    if (nextVal) {
      const ok = window.confirm(t('leadG.act.confirmGlobalGate'))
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
    assertOk(r, t('leadG.act.errGlobalGate'))
    const failedItem = (r.results ?? []).find((x) => x.ok === false)
    if (failedItem) {
      throw new ApiError(400, failedItem.error || t('leadG.act.errGlobalGateNoEffect'))
    }
    funnelQ.reload()
    campaignsQ.reload()
    setNotice({
      tone: nextVal ? 'warn' : 'ok',
      text: nextVal ? t('leadG.act.noticeGlobalOn') : t('leadG.act.noticeGlobalOff'),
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
    setNotice({ tone: 'info', text: t('leadG.act.noticePresetApplied', { name: target.name, n: kws.length }) })
  }, [])

  const loadPresetLibrary = useAction(async () => {
    let target = ridePreset
    try {
      const resp = await api.get<unknown>('/api/leads/presets', scope)
      const list = normalizePresets(resp)
      target =
        list.find(
          (p) =>
            (p.key ?? p.id).toLowerCase().includes('ride') ||
            p.name.includes('\u7f51\u7ea6\u8f66') ||
            p.name.toLowerCase().includes('ride-hailing'),
        ) ?? list[0]
    } catch {
      target = ridePreset
    }
    const kws = target.keywords.length >= 30 ? target.keywords : RIDE_HAILING_KEYWORDS
    applyPresetConfig({ ...target, keywords: kws })
    setNotice({ tone: 'info', text: t('leadG.act.noticeRideLibLoaded', { n: kws.length }) })
    return target
  })


  const draftAction = useAction(async (itemIds: string[], rewrite = false) => {
    if (replyMode === 'template_batch' && scriptTemplatesList.length === 0) {
      throw new ApiError(400, t('leadG.act.errNeedTemplate'))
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
    assertOk(resp, replyMode === 'template_batch' ? t('leadG.act.errDraftTplFail') : t('leadG.act.errDraftAiFail'))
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
    const topicPart = commentTopic.trim() ? t('leadG.act.topicPart', { topic: commentTopic.trim() }) : ''
    setNotice({
      tone: 'ok',
      text:
        replyMode === 'template_batch'
          ? t('leadG.act.noticeDraftTplDone', { n: resp.generated ?? itemIds.length })
          : t('leadG.act.noticeDraftAiDone', { n: resp.generated ?? itemIds.length, topicPart }),
    })
    return resp
  })

  const batchCommentPreviewAction = useAction(async (targetVideos: DiscoveredVideo[]) => {
    if (!targetVideos.length) {
      throw new ApiError(400, t('leadG.act.errNeedVideo'))
    }
    const topicTrim = commentTopic.trim()
    if (replyMode === 'template_batch' && scriptTemplatesList.length === 0) {
      throw new ApiError(400, t('leadG.act.errNeedTplPreview'))
    }
    if (replyMode === 'ai_topic' && !topicTrim) {
      throw new ApiError(400, t('leadG.act.errNeedTopicAi'))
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
    assertOk(resp, t('leadG.act.errBatchPreviewFail'))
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
      text: t('leadG.act.noticeBatchPreviewDone', { n: list.length }),
    })
    return resp
  })

  const batchCommentSendAction = useAction(async (targetVideos: DiscoveredVideo[]) => {
    if (!targetVideos.length) {
      throw new ApiError(400, t('leadG.act.errNeedVideo'))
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
        throw new ApiError(400, t('leadG.act.errNeedTplOrPreview'))
      }
      if (replyMode === 'ai_topic' && !topicTrim) {
        throw new ApiError(400, t('leadG.act.errNeedTopicSend'))
      }
    }
    const risk = syncRiskFromInputs()
    const ok = window.confirm(
      !showDetails
        ? t('leadG.act.confirmBatchSimple', {
            n: targetVideos.length,
            topic: topicTrim || t('leadG.act.topicCustomSimple'),
          })
        : t('leadG.act.confirmBatchPro', {
            n: targetVideos.length,
            topic: topicTrim || t('leadG.act.topicCustomPro'),
            mode: replyMode === 'template_batch' ? t('leadG.act.modeTplName') : t('leadG.act.modeAiName'),
            min: risk.min_interval_s,
            max: risk.max_interval_s,
          }),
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
    assertOk(resp, t('leadG.act.errBatchSendFail'))
    setBatchSendReport(resp)
    funnelQ.reload()
    campaignsQ.reload()
    const sentCnt = resp.sent ?? resp.published ?? 0
    setNotice({
      tone: (resp.failed ?? 0) > 0 ? 'warn' : 'ok',
      text: t('leadG.act.noticeBatchSendDone', { sent: sentCnt, skipped: resp.skipped ?? 0, failed: resp.failed ?? 0 }),
    })
    return resp
  })

  const validateBatchCommentBeforeRun = useCallback(
    (forSend: boolean): boolean => {
      batchCommentPreviewAction.clear()
      batchCommentSendAction.clear()
      if (!batchCommentVideos.length) {
        const msg = t('leadG.act.errNeedVideo')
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
        const msg = t('leadG.act.warnNeedTopic')
        setBatchFormWarn(msg)
        toast.warn(msg)
        batchTopicInputRef.current?.focus()
        return false
      }
      if (replyMode === 'template_batch' && scriptTemplatesList.length === 0) {
        const msg = !topicTrim ? t('leadG.act.warnNeedTopicOrTpl') : t('leadG.act.warnNeedTpl')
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
      text: t('leadG.act.noticeSamplesLoaded', {
        n: samples.length,
        topic: commentTopic.trim() || getTopicTokens().topic,
      }),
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
      throw new ApiError(400, t('leadG.act.errNoDrafts'))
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
    assertOk(resp, dryRun ? t('leadG.act.errDryRunFail') : t('leadG.act.errPublishFail'))
    itemsQ.reload()
    funnelQ.reload()
    const sentCount = resp.published ?? resp.sent ?? 0
    const simCount = resp.dry_run_count ?? resp.simulated ?? validItems.length
    if (dryRun || resp.dry_run || (Array.isArray(resp.results) && resp.results.length > 0)) {
      setPreviewModal({
        open: true,
        title: dryRun || resp.dry_run ? t('leadG.act.modalDryRunTitle') : t('leadG.act.modalPublishTitle'),
        items:
          resp.results ??
          validItems.map((v) => ({ id: v.id, ok: true, dry_run: dryRun, reply_text: v.reply_text })),
        summary: resp.blocked_reason
          ? t('leadG.act.gateBlocked', { reason: resp.blocked_reason })
          : dryRun || resp.dry_run
            ? t('leadG.act.dryRunSummary', { n: simCount, min: risk.min_interval_s, max: risk.max_interval_s })
            : t('leadG.act.publishSummary', { sent: sentCount, failed: resp.failed ?? 0, skipped: resp.skipped ?? 0 }),
      })
    } else {
      setNotice({
        tone: resp.blocked_reason ? 'warn' : 'ok',
        text: resp.blocked_reason
          ? t('leadG.act.gateBlocked', { reason: resp.blocked_reason })
          : t('leadG.act.publishNoticeOk', { sent: sentCount, skipped: resp.skipped ?? 0 }),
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
    assertOk(resp, t('leadG.act.errUpdateStatus'))
    itemsQ.reload()
    funnelQ.reload()
    setNotice({ tone: 'ok', text: t('leadG.act.noticeStatusUpdated', { status: getStatusMeta(status).label }) })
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
    assertOk(resp, t('leadG.act.errGenHook'))
    const bio = resp.profile_bio ?? resp.bio ?? resp.hook?.bio
    const pinned = resp.pinned_comment ?? resp.top_comment ?? resp.hook?.pinned_comment
    const welcome = resp.dm_greeting ?? resp.im_welcome ?? resp.welcome_message ?? resp.hook?.im_welcome
    if (bio) setHookBio(bio)
    if (pinned) setHookPinnedComment(pinned)
    if (welcome) setHookImWelcome(welcome)
    if (resp.im_persona) setImPersonaText(resp.im_persona)
    setNotice({ tone: 'ok', text: t('leadG.act.noticeHookDone') })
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
    assertOk(resp, t('leadG.act.errSyncIm'))
    setNotice({
      tone: 'ok',
      text: resp.message || t('leadG.act.noticeSyncImDone'),
    })
    return resp
  })


  const handleCopyDmOpener = useCallback((opener: string) => {
    if (!opener) return
    copyText(opener)
    setNotice({ tone: 'ok', text: t('leadG.act.noticeCopyDm') })
  }, [])

  const handleExportCsv = useCallback(() => {
    if (!filteredItems.length) return
    exportLeadsCsv(filteredItems, draftEdits, campaignName)
    setNotice({
      tone: 'ok',
      text: t('leadG.act.noticeExportCsv', { n: filteredItems.length }),
    })
  }, [filteredItems, draftEdits, campaignName])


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
      const nextCampaignName = t('leadG.preset.defaultRideLoop')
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
        text: accountId ? t('leadG.act.noticeOneClickWithAcc') : t('leadG.act.noticeOneClickNoAcc'),
      })
    } finally {
      setPlanBusy(false)
    }
  }


  const runDraftSafely = useCallback(
    (itemIds: string[], rewrite = false) => {
      if (replyMode === 'template_batch' && scriptTemplatesList.length === 0) {
        const msg = t('leadG.act.warnNeedFixedTpl')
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
        toast.success(t('leadG.act.toastCopyDmOpen'))
      }
      navigate(`/interaction?tab=im${item.author_uid ? `&peer=${encodeURIComponent(item.author_uid)}` : ''}`)
    },
    [navigate],
  )


  return {
    saveCampaignAction, switchRunMode, toggleGlobalAllowWrite,
    applyPresetConfig, loadPresetLibrary,
    draftAction, batchCommentPreviewAction, batchCommentSendAction,
    validateBatchCommentBeforeRun, openBatchCommentModal,
    insertTemplatePlaceholder, fillSampleTopicScripts,
    publishAction, statusAction, hookAction, syncImAction,
    handleCopyDmOpener, handleExportCsv, handleStepChange,
    openAntiBanPanel, openHooksPanel, handleOneClickRideHailingPlan,
    runDraftSafely, handleOpenSimpleDm,
  }
}

export type LeadGrowthActionsState = ReturnType<typeof useLeadGrowthActions>
