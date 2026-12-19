import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAccount } from '../../AccountContext'
import { useAuth } from '../../AuthContext'
import { usePermissions } from '../../hooks/usePermissions'
import { useViewMode } from '../../hooks/useViewMode'
import { t, useLang } from '../../i18n'
import type { Tone } from '../../components/ui'
import type { WizardStepDef } from '../../components/StepWizard'
import { useLeadCampaignForm } from './useLeadCampaignForm'
import { useLeadDiscoveryAndQueue } from './useLeadDiscoveryAndQueue'
import { useLeadGrowthActions } from './useLeadGrowthActions'
import type { PublishResp, RadarStep, ReplyExtrasTab, RiskConfig } from './types'

export function useLeadGrowthController(embedded: boolean) {
  const navigate = useNavigate()
  const { activeAccountId: accountId, activeAccount } = useAccount()
  const { user } = useAuth()
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()
  const [lang] = useLang()

  const [activeStep, setActiveStep] = useState<RadarStep>('task')
  const [showHooksRiskPanel, setShowHooksRiskPanel] = useState<boolean>(false)
  const [hooksRiskTab, setHooksRiskTab] = useState<ReplyExtrasTab>('hooks')
  const stageTopRef = useRef<HTMLDivElement | null>(null)
  const hooksRiskRef = useRef<HTMLDivElement | null>(null)
  const batchTopicInputRef = useRef<HTMLInputElement | null>(null)
  const clearAllErrorsRef = useRef<() => void>(() => {})
  const saveCampaignRef = useRef<
    (opts?: { nameOverride?: string; createNew?: boolean; riskOverride?: RiskConfig; silent?: boolean }) => Promise<{ id: string } | undefined>
  >(async () => undefined)

  const [newModalOpen, setNewModalOpen] = useState<boolean>(false)
  const [newModalName, setNewModalName] = useState<string>('')
  const [previewModal, setPreviewModal] = useState<{
    open: boolean
    title: string
    items: PublishResp['results']
    summary: string
  }>({ open: false, title: '', items: [], summary: '' })
  const [notice, setNotice] = useState<{ tone: Tone; text: string } | null>(null)
  const [planBusy, setPlanBusy] = useState<boolean>(false)

  const form = useLeadCampaignForm({ accountId, userId: user?.id, showDetails })
  const discovery = useLeadDiscoveryAndQueue({
    form, accountId, activeStep, showDetails, setNotice, clearAllErrorsRef, saveCampaignRef,
  })
  const actions = useLeadGrowthActions({
    form, discovery, accountId, isAdmin, showDetails, navigate,
    setActiveStep, setShowHooksRiskPanel, setHooksRiskTab,
    setPreviewModal, setNotice, setPlanBusy,
    stageTopRef, hooksRiskRef, batchTopicInputRef,
  })
  saveCampaignRef.current = actions.saveCampaignAction.run

  const {
    presetsQ, campaignsQ, itemsQ, funnelQ, selectedCampaignId, campaigns,
    allItems, keywordsList, targetAwemesList, stats, batchSendReport,
  } = form
  const {
    discoveredVideos, selectedVideoCount, discoverVideosAction, scanAction,
    loadMoreItemsAction, clearDiscoveredPool, setVideoCommentCursors,
    setLastScanResult, setIpFilter, setIntentTagFilter,
    setOnlyHighScoreLeads, setOnlyReplyAndDm, setLeadPage,
  } = discovery
  const {
    saveCampaignAction, switchRunMode, toggleGlobalAllowWrite, loadPresetLibrary,
    draftAction, batchCommentPreviewAction, batchCommentSendAction,
    publishAction, statusAction, hookAction, syncImAction,
  } = actions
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


  const refreshAll = useCallback(() => {
    clearAllErrors()
    presetsQ.reload()
    campaignsQ.reload()
    itemsQ.reload()
    funnelQ.reload()
  }, [clearAllErrors, presetsQ.reload, campaignsQ.reload, itemsQ.reload, funnelQ.reload])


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
        title: showDetails ? t('leadG.wiz.s1TitlePro') : t('leadG.wiz.s1TitleSimple'),
        desc: showDetails ? t('leadG.wiz.s1DescPro') : t('leadG.wiz.s1DescSimple'),
        done: step1Done,
        unlocked: true,
        badge:
          keywordsList.length > 0
            ? t('leadG.wiz.s1BadgeKw', { n: keywordsList.length })
            : targetAwemesList.length > 0
              ? t('leadG.wiz.s1BadgeLink', { n: targetAwemesList.length })
              : t('leadG.wiz.s1BadgeTodo'),
        lockReason: showDetails ? t('leadG.wiz.s1LockPro') : t('leadG.wiz.s1LockSimple'),
      },
      {
        id: 'videos',
        title: showDetails ? t('leadG.wiz.s2TitlePro') : t('leadG.wiz.s2TitleSimple'),
        desc: showDetails ? t('leadG.wiz.s2DescPro') : t('leadG.wiz.s2DescSimple'),
        done: step2Done,
        unlocked: step1Done,
        badge:
          selectedVideoCount > 0
            ? t('leadG.wiz.s2BadgePicked', { n: selectedVideoCount })
            : discoveredVideos.length > 0
              ? t('leadG.wiz.s2BadgeFound', { n: discoveredVideos.length })
              : t('leadG.wiz.s2BadgeTodo'),
        lockReason: showDetails ? t('leadG.wiz.s1LockPro') : t('leadG.wiz.s1LockStepSimple'),
      },
      {
        id: 'leads',
        title: showDetails ? t('leadG.wiz.s3TitlePro') : t('leadG.wiz.s3TitleSimple'),
        desc: showDetails ? t('leadG.wiz.s3DescPro') : t('leadG.wiz.s3DescSimple'),
        done: step3Done,
        unlocked: step1Done && step2Done,
        badge: allItems.length > 0 ? t('leadG.wiz.s3BadgeLeads', { n: allItems.length }) : t('leadG.wiz.s3BadgeTodo'),
        lockReason: !step1Done
          ? showDetails
            ? t('leadG.wiz.s1LockPro')
            : t('leadG.wiz.s1LockStepSimple')
          : showDetails
            ? t('leadG.wiz.s2LockPro')
            : t('leadG.wiz.s2LockSimple'),
      },
      {
        id: 'reply',
        title: showDetails ? t('leadG.wiz.s4TitlePro') : t('leadG.wiz.s4TitleSimple'),
        desc: showDetails ? t('leadG.wiz.s4DescPro') : t('leadG.wiz.s4DescSimple'),
        done: step4Done,
        unlocked: step1Done && step2Done && step3Done,
        badge:
          stats.replied > 0
            ? t('leadG.wiz.s4BadgeReplied', { n: stats.replied })
            : stats.counts.drafted > 0
              ? t('leadG.wiz.s4BadgeDrafted', { n: stats.counts.drafted })
              : t('leadG.wiz.s4BadgeTodo'),
        lockReason: !step1Done
          ? showDetails
            ? t('leadG.wiz.s1LockPro')
            : t('leadG.wiz.s1LockStepSimple')
          : !step2Done
            ? showDetails
              ? t('leadG.wiz.s2LockPro')
              : t('leadG.wiz.s2LockSimple')
            : t('leadG.wiz.s3Lock'),
      },
      {
        id: 'funnel',
        title: showDetails ? t('leadG.wiz.s5TitlePro') : t('leadG.wiz.s5TitleSimple'),
        desc: showDetails ? t('leadG.wiz.s5DescPro') : t('leadG.wiz.s5DescSimple'),
        optional: false,
        unlocked: step1Done && (allItems.length > 0 || stats.dmInbound > 0 || stats.converted > 0),
        done: step5Done,
        badge:
          stats.converted > 0
            ? t('leadG.wiz.s5BadgeConv', { n: stats.converted })
            : stats.dmInbound > 0
              ? t('leadG.wiz.s5BadgeDm', { n: stats.dmInbound })
              : t('leadG.wiz.s5BadgeTodo'),
        lockReason: !step1Done
          ? showDetails
            ? t('leadG.wiz.s1LockPro')
            : t('leadG.wiz.s1LockStepSimple')
          : t('leadG.wiz.s4Lock'),
      },
    ],
    [
      lang,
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


  return {
    embedded, navigate, accountId, activeAccount, isAdmin, showDetails,
    activeStep, setActiveStep, showHooksRiskPanel, setShowHooksRiskPanel,
    hooksRiskTab, setHooksRiskTab, stageTopRef, hooksRiskRef, batchTopicInputRef,
    newModalOpen, setNewModalOpen, newModalName, setNewModalName,
    previewModal, setPreviewModal, notice, setNotice, planBusy, setPlanBusy,
    ...form,
    ...discovery,
    ...actions,
    clearAllErrors, refreshAll, wizardSteps,
    step1Done, step2Done, step3Done, step4Done, step5Done,
  }
}

export type LeadGrowthController = ReturnType<typeof useLeadGrowthController>
