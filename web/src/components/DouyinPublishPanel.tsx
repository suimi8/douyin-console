// 抖音全量作品发布工作台（视频 / 图文 / 日常 24h）：
//   - 直连 Muse 一键生成图文 & Muse 一键生成视频（自动入全平台素材库并回填编辑器）；
//   - AI 抖音文案生成 + 5 角度爆款标题裂变 + 6 模式 AI 快捷精修 + 广告法/违禁词详细体检；
//   - 全平台素材库互通 + 本地上传（≤200MB 视频）+ 零成本 3:4 文字封面工坊；
//   - 地点 POI、原创声明、评论与保存权限、可见性、定时发布（2h~14d）、草稿箱、发布记录与抖音竖屏手机实时预览。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, KeyboardEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, api, localizeApiError } from '../api'
import { t, useLang } from '../i18n'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { useMediaUpload } from '../MediaUploadContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { consumePublishHandoff, PUBLISH_HANDOFF_EVENT } from '../lib/handoffStore'
import { toast } from './Toast'
import {
  MediaAssetPickerModal,
  MediaAuthPreview,
  fmtBytes,
  type MediaAssetItem,
} from './MediaAssetLibrary'
import MuseOneClickCard from './MuseOneClickCard'
import { HelpTipPopover } from './HelpTip'
import { PublishFlowShell, type PublishFlowStepId } from './PublishFlowWizard'
import { AccountPersonaChip, AdvancedFold, PublishPreflightBar } from './PublishPreflightBar'
import PublishPreflightCard from './PublishPreflightCard'
import XhsCoverMaker from './XhsCoverMaker'
import {
  Badge,
  Button,
  Card,
  CopyButton,
  Empty,
  ErrorBox,
  Field,
  Input,
  Modal,
  Mono,
  Select,
  Stack,
  Textarea,
  fmtTime,
} from './ui'

type PublishType = 'video' | 'image_text' | 'daily'
const VIS_PUBLIC = '\u516c\u5f00\u53ef\u89c1' as const
const VIS_FRIENDS = '\u4ec5\u4e92\u5173\u597d\u53cb\u53ef\u89c1' as const
const VIS_PRIVATE = '\u4ec5\u81ea\u5df1\u53ef\u89c1' as const
type Visibility = typeof VIS_PUBLIC | typeof VIS_FRIENDS | typeof VIS_PRIVATE
function visLabel(v: string): string {
  if (v === VIS_PUBLIC) return t('pubHub.vis.publicText')
  if (v === VIS_FRIENDS) return t('pubHub.vis.friendsText')
  if (v === VIS_PRIVATE) return t('pubHub.vis.privateText')
  return v
}

interface DouyinAccountBrief {
  account_id: string
  name: string
  enabled: boolean
  has_cookie: boolean
}

interface CreatorStatus {
  ok?: boolean
  logged_in: boolean
  nickname?: string
  uid?: string
  short_id?: string
  follower_count?: number
  detail?: string
}

interface DouyinPublishStatusResp {
  ok: boolean
  account_id: string
  accounts: DouyinAccountBrief[]
  creator: CreatorStatus
  copy_styles?: string[]
}

interface ComplianceFinding {
  category: string
  severity: string
  words: string[]
  suggestion: string
}

interface ComplianceReport {
  ok: boolean
  score: number
  level: string
  findings: ComplianceFinding[]
  hit_count: number
}

interface TitleVariant {
  angle: string
  title: string
}

interface DouyinDraftRow {
  id: string
  publish_type: PublishType | string
  title: string
  content: string
  tags: string[]
  media_ids: string[]
  visibility: string
  is_daily: boolean
  schedule_at: string
  meta?: {
    cover_asset_id?: string
    account_id?: string
    location?: string
    is_original?: boolean
    allow_comment?: boolean
    allow_save?: boolean
  }
  updated_at: number
}

interface DouyinHistoryRow {
  id: string
  account_id: string
  publish_type: string
  title: string
  content: string
  tags: string[]
  visibility: string
  is_daily: boolean
  schedule_at: string
  ok: boolean
  aweme_id: string
  share_link: string
  detail: string
  created_at: number
}

function getPublishTypeCards(): Array<{ key: PublishType; icon: string; title: string; hint: string }> {
  return [
    { key: 'video', icon: '🎬', title: t('pubHub.dy.fmtVideo'), hint: t('pubHub.dy.fmtVideoHint') },
    { key: 'image_text', icon: '🖼', title: t('pubHub.dy.fmtImage'), hint: t('pubHub.dy.fmtImageHint') },
    { key: 'daily', icon: '☀️', title: t('pubHub.dy.fmtDaily'), hint: t('pubHub.dy.fmtDailyHint') },
  ]
}

function getVisibilityOptions(): Array<{ value: Visibility; label: string }> {
  return [
    { value: VIS_PUBLIC, label: t('pubHub.vis.publicOpt') },
    { value: VIS_FRIENDS, label: t('pubHub.vis.friendsOpt') },
    { value: VIS_PRIVATE, label: t('pubHub.vis.privateOpt') },
  ]
}

function getDefaultCopyStyles(): string[] {
  return [
    t('pubHub.dy.style.hook'),
    t('pubHub.dy.style.image'),
    t('pubHub.dy.style.daily'),
    t('pubHub.dy.style.emotion'),
    t('pubHub.dy.style.sales'),
    t('pubHub.dy.style.edu'),
  ]
}

function getRewriteActions() {
  return [
    { mode: 'polish', label: t('pubHub.rw.polish') },
    { mode: 'humanize', label: t('pubHub.rw.humanize') },
    { mode: 'expand', label: t('pubHub.rw.expand') },
    { mode: 'shorten', label: t('pubHub.rw.shorten') },
    { mode: 'add_emoji', label: t('pubHub.rw.addEmoji') },
    { mode: 'safe_fix', label: t('pubHub.rw.safeFix') },
  ] as const
}

function toErr(err: unknown, fallback: string): ApiError {
  if (err instanceof ApiError) return err
  const msg = err instanceof Error ? err.message : fallback
  return new ApiError(0, msg, [msg], 'server')
}

function safeHttpUrl(raw: unknown): string {
  const s = typeof raw === 'string' ? raw.trim() : ''
  return /^https?:\/\//i.test(s) ? s : ''
}

function defaultScheduleStr(): string {
  const dt = new Date(Date.now() + 3 * 3600 * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}T${pad(dt.getHours())}:${pad(dt.getMinutes())}`
}

function copyText(text: string, label: string): void {
  if (!text.trim()) {
    toast.warn(t('pubHub.dy.copyEmpty', { label }))
    return
  }
  navigator.clipboard
    .writeText(text)
    .then(() => toast.success(t('pubHub.dy.copied', { label })))
    .catch(() => toast.warn(t('pubHub.dy.clipDenied')))
}

export default function DouyinPublishPanel() {
  const [lang] = useLang()
  const publishTypeCards = getPublishTypeCards()
  const visibilityOptions = getVisibilityOptions()
  const rewriteActions = getRewriteActions()
  const navigate = useNavigate()
  const { user } = useAuth()
  const { activeAccount: globalAccount, allAccounts, loading: globalAccountsLoading } = useAccount()
  const sessionDraft = useMemo(
    () =>
      readSessionDraft<{
        flowStep?: PublishFlowStepId
        publishType?: PublishType
        aiTopic?: string
        aiStyle?: string
        aiExtra?: string
        title?: string
        content?: string
        tags?: string[]
        selectedMedia?: MediaAssetItem[]
        coverAsset?: MediaAssetItem | null
        visibility?: Visibility
        location?: string
        isOriginal?: boolean
        allowComment?: boolean
        allowSave?: boolean
        scheduleEnabled?: boolean
        scheduleAt?: string
      }>(user?.id, 'douyin.publish.editor', {}),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )

  const [flowStep, setFlowStep] = useState<PublishFlowStepId>(sessionDraft.flowStep || 'account')
  const [museVideoRendering, setMuseVideoRendering] = useState(false)
  const [publishType, setPublishType] = useState<PublishType>(sessionDraft.publishType || 'video')
  const [accounts, setAccounts] = useState<DouyinAccountBrief[]>([])
  const [statusLoading, setStatusLoading] = useState(true)
  const [accountId, setAccountId] = useState('')
  const [creator, setCreator] = useState<CreatorStatus | null>(null)
  const [copyStyles, setCopyStyles] = useState<string[]>(() => getDefaultCopyStyles())
  const [err, setErr] = useState<ApiError | null>(null)

  // AI 文案、标题裂变、精修与合规体检
  const [aiTopic, setAiTopic] = useState(sessionDraft.aiTopic ?? '')
  const [aiStyle, setAiStyle] = useState(() => sessionDraft.aiStyle || getDefaultCopyStyles()[0])
  const [aiExtra, setAiExtra] = useState(sessionDraft.aiExtra ?? '')
  const [aiBusy, setAiBusy] = useState(false)
  const [hookTip, setHookTip] = useState('')
  const [compliance, setCompliance] = useState<ComplianceReport | null>(null)
  const [complianceBusy, setComplianceBusy] = useState(false)
  const [titleVariants, setTitleVariants] = useState<TitleVariant[]>([])
  const [titlesBusy, setTitlesBusy] = useState(false)
  const [rewriteBusy, setRewriteBusy] = useState('')

  // 发布表单全量字段
  const [title, setTitle] = useState(sessionDraft.title ?? '')
  const [content, setContent] = useState(sessionDraft.content ?? '')
  const [tags, setTags] = useState<string[]>(Array.isArray(sessionDraft.tags) ? sessionDraft.tags : [])
  const [tagInput, setTagInput] = useState('')
  const [selectedMedia, setSelectedMedia] = useState<MediaAssetItem[]>(
    Array.isArray(sessionDraft.selectedMedia) ? sessionDraft.selectedMedia : [],
  )
  const [previewIdx, setPreviewIdx] = useState(0)
  const [coverAsset, setCoverAsset] = useState<MediaAssetItem | null>(sessionDraft.coverAsset ?? null)
  const [visibility, setVisibility] = useState<Visibility>(sessionDraft.visibility || VIS_PRIVATE)
  const [location, setLocation] = useState(sessionDraft.location ?? '')
  const [isOriginal, setIsOriginal] = useState(Boolean(sessionDraft.isOriginal))
  const [allowComment, setAllowComment] = useState(sessionDraft.allowComment ?? true)
  const [allowSave, setAllowSave] = useState(sessionDraft.allowSave ?? true)
  const [scheduleEnabled, setScheduleEnabled] = useState(Boolean(sessionDraft.scheduleEnabled))
  const [scheduleAt, setScheduleAt] = useState(() => sessionDraft.scheduleAt || defaultScheduleStr())

  // 自动持久化编辑中草稿（按当前租户 userId 隔离，切换 Tab / 刷新页面不丢失）
  useEffect(() => {
    writeSessionDraft(user?.id, 'douyin.publish.editor', {
      flowStep,
      publishType,
      aiTopic,
      aiStyle,
      aiExtra,
      title,
      content,
      tags,
      selectedMedia,
      coverAsset,
      visibility,
      location,
      isOriginal,
      allowComment,
      allowSave,
      scheduleEnabled,
      scheduleAt,
    })
  }, [
    user?.id,
    flowStep,
    publishType,
    aiTopic,
    aiStyle,
    aiExtra,
    title,
    content,
    tags,
    selectedMedia,
    coverAsset,
    visibility,
    location,
    isOriginal,
    allowComment,
    allowSave,
    scheduleEnabled,
    scheduleAt,
  ])

  // 接收来自「视频/图文解析」「博主洞察」或「AI 自动剪辑工坊」的一键流转创作灵感与成片素材
  useEffect(() => {
    let cancelled = false
    const applyHandoff = () => {
      const h = consumePublishHandoff(user?.id, 'douyin')
      if (!h) return
      if (h.title) {
        setTitle(h.title.slice(0, 55))
        setAiTopic((prev) => prev || h.title!.slice(0, 80))
      }
      if (h.desc) setContent(h.desc)
      if (Array.isArray(h.tags) && h.tags.length > 0) {
        setTags((prev) => Array.from(new Set([...prev, ...h.tags!])).slice(0, 10))
      }

      const rawIds = Array.isArray(h.mediaAssetIds)
        ? h.mediaAssetIds.map((x) => String(x || '').trim()).filter(Boolean)
        : []
      const coverId = String(h.coverAssetId || '').trim()

      if (rawIds.length === 0 && !coverId) {
        toast.success(t('pubHub.dy.handoffCopy', { source: h.sourceLabel }))
        return
      }

      const expectedKind: 'video' | 'image' = h.mediaType === 'images' ? 'image' : 'video'
      if (h.mediaType === 'video') setPublishType('video')
      else if (h.mediaType === 'images') setPublishType('image_text')

      const makeFallback = (id: string, kind: 'video' | 'image'): MediaAssetItem => ({
        id,
        kind,
        title: h.title || id,
        tags: [],
        source: h.source || 'auto_edit',
        source_platform: 'douyin',
        mime: kind === 'video' ? 'video/mp4' : 'image/jpeg',
        size_bytes: 0,
        url: `/api/media_assets/${encodeURIComponent(id)}/file`,
        created_at: Math.floor(Date.now() / 1000),
      })

      void api
        .get<{ ok?: boolean; items?: MediaAssetItem[] }>('/api/media_assets', { limit: 200 })
        .then((res) => {
          if (cancelled) return
          const byId = new Map((Array.isArray(res?.items) ? res.items : []).map((it) => [it.id, it]))
          const resolved = rawIds.map((id) => byId.get(id) ?? makeFallback(id, expectedKind))
          const isVideo =
            h.mediaType === 'video' ||
            (h.mediaType !== 'images' && resolved.some((m) => m.kind === 'video'))
          if (isVideo) {
            setPublishType('video')
            if (resolved.length > 0) setSelectedMedia(resolved.slice(0, 1))
            if (coverId) setCoverAsset(byId.get(coverId) ?? makeFallback(coverId, 'image'))
          } else if (resolved.length > 0) {
            setPublishType('image_text')
            setSelectedMedia(resolved.slice(0, 35))
          }
          toast.success(t('pubHub.dy.handoffMedia', { source: h.sourceLabel, mediaKind: isVideo ? t('pubHub.gen.mediaVideo') : t('pubHub.gen.mediaImageText') }))
        })
        .catch(() => {
          if (cancelled) return
          const fallbackList = rawIds.map((id) => makeFallback(id, expectedKind))
          if (expectedKind === 'video') {
            setPublishType('video')
            if (fallbackList.length > 0) setSelectedMedia(fallbackList.slice(0, 1))
            if (coverId) setCoverAsset(makeFallback(coverId, 'image'))
          } else if (fallbackList.length > 0) {
            setPublishType('image_text')
            setSelectedMedia(fallbackList.slice(0, 35))
          }
          toast.success(t('pubHub.dy.handoffGeneric', { source: h.sourceLabel }))
        })
    }
    applyHandoff()
    window.addEventListener(PUBLISH_HANDOFF_EVENT, applyHandoff)
    return () => {
      cancelled = true
      window.removeEventListener(PUBLISH_HANDOFF_EVENT, applyHandoff)
    }
  }, [user?.id])

  // 弹窗与加载状态
  const [pickerOpen, setPickerOpen] = useState(false)
  const [coverPickerOpen, setCoverPickerOpen] = useState(false)
  const [coverMakerOpen, setCoverMakerOpen] = useState(false)
  const { enqueueUploads, activeCount: bgUploadCount, setTrayOpen, setTrayMinimized } = useMediaUpload()
  const [submitBusy, setSubmitBusy] = useState(false)
  const [resumeBusy, setResumeBusy] = useState(false)
  const [lastResult, setLastResult] = useState<{
    ok: boolean
    need_verify?: boolean
    handoff_id?: string
    browser_opened?: boolean
    aweme_id?: string
    share_link?: string
    detail: string
  } | null>(null)

  // 草稿箱与发布记录
  const [activeDraftId, setActiveDraftId] = useState('')
  const [drafts, setDrafts] = useState<DouyinDraftRow[]>([])
  const [draftsOpen, setDraftsOpen] = useState(false)
  const [draftSaveBusy, setDraftSaveBusy] = useState(false)
  const [history, setHistory] = useState<DouyinHistoryRow[]>([])
  const [historyOpen, setHistoryOpen] = useState(false)
  const [historyFilter, setHistoryFilter] = useState('')

  const localFileInputRef = useRef<HTMLInputElement | null>(null)

  const loadStatus = useCallback(async (targetAcctId?: string, liveCheck = false) => {
    try {
      const r = await api.get<DouyinPublishStatusResp>(
        '/api/platforms/douyin/publish/status',
        { account_id: targetAcctId ?? '', live_check: liveCheck ? 'true' : 'false' },
        25000,
      )
      setAccounts(Array.isArray(r.accounts) ? r.accounts : [])
      setCreator(r.creator || null)
      if (Array.isArray(r.copy_styles) && r.copy_styles.length > 0) {
        setCopyStyles(r.copy_styles)
      }
      if (r.account_id) setAccountId(r.account_id)
    } catch (e) {
      setErr(toErr(e, t('pubHub.dy.statusFailed')))
    } finally {
      setStatusLoading(false)
    }
  }, [])

  const selectedFullAccount = useMemo(
    () =>
      allAccounts.find((a) => a.account_id === accountId) ||
      (globalAccount?.platform === 'douyin' ? globalAccount : null),
    [allAccounts, accountId, globalAccount],
  )

  const loadDrafts = useCallback(async () => {
    try {
      const r = await api.get<{ items?: DouyinDraftRow[] }>('/api/platforms/douyin/publish/drafts')
      setDrafts(Array.isArray(r.items) ? r.items : [])
    } catch {}
  }, [])

  const loadHistory = useCallback(async (pt = '') => {
    try {
      const r = await api.get<{ items?: DouyinHistoryRow[] }>('/api/platforms/douyin/publish/history', {
        publish_type: pt,
        limit: 50,
      })
      setHistory(Array.isArray(r.items) ? r.items : [])
    } catch {}
  }, [])

  useEffect(() => {
    const initialAid = globalAccount?.platform === 'douyin' ? globalAccount.account_id : ''
    void loadStatus(initialAid, false)
    void loadDrafts()
    void loadHistory()
  }, [globalAccount?.account_id, globalAccount?.platform, loadStatus, loadDrafts, loadHistory])

  useEffect(() => {
    if (previewIdx >= selectedMedia.length && selectedMedia.length > 0) {
      setPreviewIdx(0)
    }
  }, [selectedMedia.length, previewIdx])

  const handleSwitchType = (next: PublishType) => {
    setPublishType(next)
    setLastResult(null)
    if (next === 'video') {
      setSelectedMedia((prev) => prev.filter((m) => m.kind === 'video').slice(0, 1))
      if (aiStyle === t('pubHub.dy.style.image') || aiStyle === t('pubHub.dy.style.daily')) setAiStyle(t('pubHub.dy.style.hook'))
    } else if (next === 'image_text') {
      setSelectedMedia((prev) => prev.filter((m) => m.kind === 'image').slice(0, 35))
      setCoverAsset(null)
      if (aiStyle === t('pubHub.dy.style.hook') || aiStyle === t('pubHub.dy.style.daily')) setAiStyle(t('pubHub.dy.style.image'))
    } else {
      setSelectedMedia((prev) => {
        const hasVid = prev.some((m) => m.kind === 'video')
        return hasVid ? prev.filter((m) => m.kind === 'video').slice(0, 1) : prev.slice(0, 12)
      })
      setCoverAsset(null)
      if (aiStyle === t('pubHub.dy.style.hook') || aiStyle === t('pubHub.dy.style.image')) setAiStyle(t('pubHub.dy.style.daily'))
    }
  }

  const handleGenerateCopy = async () => {
    const topicTrim = aiTopic.trim()
    if (!topicTrim) {
      toast.warn(t('pubHub.muse.needTopic'))
      return
    }
    setAiBusy(true)
    setErr(null)
    try {
      const r = await api.post<{
        ok: boolean
        used_llm?: boolean
        error?: string
        error_kind?: string
        parsed?: { title?: string; content?: string; tags?: string[]; hook_tip?: string } | null
        compliance?: ComplianceReport | null
        warn?: string
      }>(
        '/api/platforms/douyin/publish/ai_copy',
        {
          topic: topicTrim,
          publish_type: publishType,
          style: aiStyle,
          extra: aiExtra.trim(),
          media_asset_ids: selectedMedia.map((m) => m.id),
        },
        undefined,
        60000,
      )
      if (!r.ok || !r.used_llm || !r.parsed) {
        const msg = r.error || r.warn || t('pubHub.dy.llmUnavailable')
        setErr(new ApiError(503, msg, [msg], 'server'))
        toast.error(msg)
        return
      }
      setTitle(r.parsed.title || '')
      setContent(r.parsed.content || '')
      if (Array.isArray(r.parsed.tags)) setTags(r.parsed.tags.slice(0, 10))
      setHookTip(r.parsed.hook_tip || '')
      if (r.compliance) setCompliance(r.compliance)
      if (r.warn) toast.info(r.warn)
      else toast.success(t('pubHub.dy.copyGenerated'))
    } catch (e) {
      setErr(toErr(e, t('pubHub.dy.copyGenFailed')))
    } finally {
      setAiBusy(false)
    }
  }

  const handleGenTitleVariants = async () => {
    const seed = (aiTopic || title || content.slice(0, 40)).trim()
    if (!seed) {
      toast.warn(t('pubHub.dy.needInputForTitles'))
      return
    }
    setTitlesBusy(true)
    setErr(null)
    try {
      const r = await api.post<{
        ok: boolean
        used_llm?: boolean
        error?: string
        warn?: string
        titles?: TitleVariant[]
      }>(
        '/api/platforms/douyin/publish/titles',
        { topic: seed, publish_type: publishType, current_title: title.trim(), content: content.trim(), count: 5 },
        undefined,
        45000,
      )
      if (!r.ok || !r.used_llm || !Array.isArray(r.titles) || r.titles.length === 0) {
        const msg = r.error || r.warn || t('pubHub.dy.llmUnavailableTitles')
        setErr(new ApiError(503, msg, [msg], 'server'))
        toast.error(msg)
        return
      }
      setTitleVariants(r.titles)
      toast.success(t('pubHub.dy.titlesGenerated', { n: r.titles.length }))
    } catch (e) {
      setErr(toErr(e, t('pubHub.dy.titlesFailed')))
    } finally {
      setTitlesBusy(false)
    }
  }

  const handleRewriteContent = async (mode: string) => {
    if (!content.trim()) {
      toast.warn(t('pubHub.dy.needBodyForRewrite'))
      return
    }
    setRewriteBusy(mode)
    setErr(null)
    try {
      const r = await api.post<{
        ok: boolean
        used_llm?: boolean
        error?: string
        warn?: string
        title?: string
        content?: string
        compliance?: ComplianceReport | null
      }>(
        '/api/platforms/douyin/publish/rewrite',
        { title: title.trim(), content: content.trim(), mode, publish_type: publishType },
        undefined,
        60000,
      )
      if (!r.ok || !r.used_llm || !r.content) {
        const msg = r.error || r.warn || t('pubHub.dy.llmUnavailableRewrite')
        setErr(new ApiError(503, msg, [msg], 'server'))
        toast.error(msg)
        return
      }
      if (r.title) setTitle(r.title)
      setContent(r.content)
      if (r.compliance) setCompliance(r.compliance)
      toast.success(t('pubHub.dy.rewriteDone'))
    } catch (e) {
      setErr(toErr(e, t('pubHub.dy.rewriteFailed')))
    } finally {
      setRewriteBusy('')
    }
  }

  const handleCheckCompliance = async () => {
    if (!title.trim() && !content.trim() && tags.length === 0) {
      toast.warn(t('pubHub.dy.needTextForComp'))
      return
    }
    setComplianceBusy(true)
    try {
      const r = await api.post<ComplianceReport>('/api/platforms/douyin/publish/compliance', {
        title: title.trim(),
        content: content.trim(),
        tags,
      })
      setCompliance(r)
      if (r.level === 'safe') toast.success(t('pubHub.dy.compClean', { score: r.score }))
      else toast.warn(t('pubHub.dy.compHits', { score: r.score, hits: r.hit_count }), { title: t('pubHub.dy.suggestSafeFix') })
    } catch (e) {
      setErr(toErr(e, t('pubHub.gen.compFailed')))
    } finally {
      setComplianceBusy(false)
    }
  }

  const addTag = () => {
    const clean = tagInput.trim().replace(/^#+/, '')
    if (!clean) return
    if (tags.includes(clean)) {
      setTagInput('')
      return
    }
    if (tags.length >= 10) {
      toast.warn(t('pubHub.dy.maxTags'))
      return
    }
    setTags((prev) => [...prev, clean])
    setTagInput('')
  }

  const handleTagKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      addTag()
    }
  }

  const applySelectedAssets = (picked: MediaAssetItem[]) => {
    if (publishType === 'video') {
      const vid = picked.find((x) => x.kind === 'video')
      if (!vid) {
        toast.warn(t('pubHub.dy.videoModeNeedVideo'))
        return
      }
      setSelectedMedia([vid])
      setPreviewIdx(0)
      return
    }
    if (publishType === 'image_text') {
      const imgs = picked.filter((x) => x.kind === 'image')
      setSelectedMedia((prev) => {
        const merged = [...prev]
        for (const it of imgs) {
          if (!merged.some((m) => m.id === it.id)) merged.push(it)
        }
        return merged.slice(0, 35)
      })
      return
    }
    const firstVid = picked.find((x) => x.kind === 'video')
    if (firstVid) {
      setSelectedMedia([firstVid])
      setPreviewIdx(0)
      if (picked.length > 1) toast.info(t('pubHub.dy.dailySingleVideo'))
    } else {
      const imgs = picked.filter((x) => x.kind === 'image')
      setSelectedMedia((prev) => {
        const base = prev.some((m) => m.kind === 'video') ? [] : [...prev]
        for (const it of imgs) {
          if (!base.some((m) => m.id === it.id)) base.push(it)
        }
        return base.slice(0, 12)
      })
    }
  }

  const handleUploadLocal = (e: ChangeEvent<HTMLInputElement>) => {
    // 必须先 Array.from 拷贝，再清空 input.value，否则浏览器实时 FileList 会立即被置空
    const files = Array.from(e.target.files || [])
    e.target.value = ''
    if (files.length === 0) return
    setErr(null)
    enqueueUploads(files, {
      source: 'douyin_upload',
      sourcePlatform: 'douyin',
      tags: [t('pubHub.plat.douyin'), publishType === 'daily' ? t('pubHub.dy.tagDaily') : publishType === 'image_text' ? t('pubHub.disc.typeImageShort') : t('pubHub.disc.typeVideoShort')],
      restrictKind: publishType === 'video' ? 'video' : publishType === 'image_text' ? 'image' : undefined,
      onAssetReady: (asset) => {
        applySelectedAssets([asset])
      },
    })
  }

  const moveMedia = (idx: number, dir: -1 | 1) => {
    const target = idx + dir
    if (target < 0 || target >= selectedMedia.length) return
    setSelectedMedia((prev) => {
      const copy = [...prev]
      const [item] = copy.splice(idx, 1)
      copy.splice(target, 0, item)
      return copy
    })
  }

  const handleExportJson = () => {
    const payload = {
      platform: 'douyin',
      publish_type: publishType,
      title: title.trim(),
      content: content.trim(),
      tags,
      media_asset_ids: selectedMedia.map((m) => m.id),
      cover_asset_id: coverAsset?.id || '',
      visibility,
      location: location.trim(),
      is_original: isOriginal,
      allow_comment: allowComment,
      allow_save: allowSave,
      schedule_at: scheduleEnabled ? scheduleAt : '',
      exported_at: new Date().toISOString(),
    }
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json;charset=utf-8' })
    const u = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = u
    a.download = `douyin_${publishType}_${Date.now()}.json`
    a.click()
    URL.revokeObjectURL(u)
    toast.success(t('pubHub.dy.exportJsonOk'))
  }

  const handleSaveDraft = async () => {
    if (!title.trim() && !content.trim() && selectedMedia.length === 0) {
      toast.warn(t('pubHub.dy.emptyDraft'))
      return
    }
    setDraftSaveBusy(true)
    try {
      const r = await api.post<{ ok: boolean; draft?: DouyinDraftRow }>(
        '/api/platforms/douyin/publish/drafts',
        {
          id: activeDraftId,
          publish_type: publishType,
          title: title.trim() || aiTopic.trim() || t('pubHub.dy.untitledDraftName'),
          content: content.trim(),
          tags,
          media_asset_ids: selectedMedia.map((m) => m.id),
          cover_asset_id: coverAsset?.id || '',
          visibility,
          is_daily: publishType === 'daily',
          schedule_at: scheduleEnabled ? scheduleAt : '',
          account_id: accountId,
          location: location.trim(),
          is_original: isOriginal,
          allow_comment: allowComment,
          allow_save: allowSave,
        },
      )
      if (r.draft?.id) setActiveDraftId(r.draft.id)
      toast.success(activeDraftId ? t('pubHub.dy.draftUpdated') : t('pubHub.dy.draftSaved'))
      void loadDrafts()
    } catch (e) {
      setErr(toErr(e, t('pubHub.dy.draftSaveFailed')))
    } finally {
      setDraftSaveBusy(false)
    }
  }

  const handleLoadDraft = async (d: DouyinDraftRow) => {
    setActiveDraftId(d.id)
    const pt = (['video', 'image_text', 'daily'].includes(d.publish_type) ? d.publish_type : 'video') as PublishType
    setPublishType(pt)
    setTitle(d.title || '')
    setContent(d.content || '')
    setTags(Array.isArray(d.tags) ? d.tags : [])
    if (d.visibility === VIS_PUBLIC || d.visibility === VIS_FRIENDS || d.visibility === VIS_PRIVATE) {
      setVisibility(d.visibility)
    }
    setScheduleEnabled(Boolean(d.schedule_at))
    if (d.schedule_at) setScheduleAt(d.schedule_at.replace(' ', 'T'))
    if (d.meta?.account_id) setAccountId(d.meta.account_id)
    setLocation(d.meta?.location || '')
    setIsOriginal(Boolean(d.meta?.is_original))
    setAllowComment(d.meta?.allow_comment !== false)
    setAllowSave(d.meta?.allow_save !== false)

    if (Array.isArray(d.media_ids) && d.media_ids.length > 0) {
      try {
        const listRes = await api.get<{ items?: MediaAssetItem[] }>('/api/media_assets', { limit: 200 })
        const byId = new Map((listRes.items || []).map((x) => [x.id, x]))
        const restored = d.media_ids
          .map((id) => byId.get(id))
          .filter((x): x is MediaAssetItem => Boolean(x))
        setSelectedMedia(restored)
        const cid = d.meta?.cover_asset_id || ''
        setCoverAsset(cid ? byId.get(cid) || null : null)
      } catch {
        setSelectedMedia([])
        setCoverAsset(null)
      }
    } else {
      setSelectedMedia([])
      setCoverAsset(null)
    }
    setDraftsOpen(false)
    toast.success(t('pubHub.dy.draftLoaded', { title: d.title || t('pubHub.dy.untitled') }))
  }

  const handleDeleteDraft = async (did: string) => {
    try {
      await api.del(`/api/platforms/douyin/publish/drafts/${encodeURIComponent(did)}`)
      setDrafts((prev) => prev.filter((x) => x.id !== did))
      if (activeDraftId === did) setActiveDraftId('')
      toast.success(t('pubHub.dy.draftDeleted'))
    } catch (e) {
      setErr(toErr(e, t('pubHub.dy.draftDeleteFailed')))
    }
  }

  const handleSubmitPublish = async () => {
    if (!accountId) {
      toast.warn(t('pubHub.dy.needAccount'))
      return
    }
    if (selectedMedia.length === 0) {
      toast.warn(t('pubHub.dy.needMedia'))
      return
    }
    setSubmitBusy(true)
    setErr(null)
    setLastResult(null)
    try {
      const r = await api.post<{
        ok: boolean
        need_verify?: boolean
        handoff_id?: string
        browser_opened?: boolean
        aweme_id?: string
        share_link?: string
        detail: string
      }>(
        '/api/platforms/douyin/publish/submit',
        {
          account_id: accountId,
          publish_type: publishType,
          title: title.trim(),
          content: content.trim(),
          tags,
          media_asset_ids: selectedMedia.map((m) => m.id),
          cover_asset_id: publishType === 'video' ? coverAsset?.id || '' : '',
          visibility,
          is_daily: publishType === 'daily',
          schedule_at: scheduleEnabled ? scheduleAt : '',
          location: location.trim(),
          is_original: isOriginal,
          allow_comment: allowComment,
          allow_save: allowSave,
        },
        undefined,
        180000,
      )
      setLastResult(r)
      if (r.ok) toast.success(localizeApiError(r.detail) || t('pubHub.dy.submittedCreator'))
      else if (r.need_verify) toast.warn(r.detail, { title: t('pubHub.dy.needSelfVerify') })
      else toast.warn(localizeApiError(r.detail) || t('pubHub.dy.unconfirmedSubmit'))
      void loadHistory(historyFilter)
    } catch (e) {
      setErr(toErr(e, t('pubHub.dy.submitFailed')))
    } finally {
      setSubmitBusy(false)
    }
  }

  const handleResumeVerify = async () => {
    const hid = String(lastResult?.handoff_id || '').trim()
    if (!hid) return
    setResumeBusy(true)
    setErr(null)
    try {
      const r = await api.post<{
        ok: boolean
        need_verify?: boolean
        handoff_id?: string
        browser_opened?: boolean
        aweme_id?: string
        share_link?: string
        detail: string
      }>('/api/platforms/douyin/publish/resume_verify', {
        handoff_id: hid,
        account_id: accountId,
      })
      setLastResult(r)
      if (r.ok) {
        toast.success(r.detail || t('pubHub.dy.submittedCreator'))
        void loadHistory(historyFilter)
      } else if (r.need_verify) {
        toast.warn(r.detail, { title: t('pubHub.dy.needSelfVerify') })
      } else {
        toast.warn(r.detail || t('pubHub.dy.unconfirmedSubmit'))
      }
    } catch (e) {
      setErr(toErr(e, t('pubHub.dy.submitFailed')))
    } finally {
      setResumeBusy(false)
    }
  }

  const pickerAcceptKind: 'all' | 'image' | 'video' =
    publishType === 'video' ? 'video' : publishType === 'image_text' ? 'image' : 'all'
  const localAccept =
    publishType === 'video'
      ? 'video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm'
      : publishType === 'image_text'
        ? 'image/png,image/jpeg,image/webp,image/gif'
        : 'image/png,image/jpeg,image/webp,image/gif,video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm'

  const fullAccountById = useMemo(() => {
    const m = new Map<string, (typeof allAccounts)[number]>()
    for (const item of allAccounts) m.set(item.account_id, item)
    return m
  }, [allAccounts])

  const accountDisplayName = useCallback(
    (
      a?: {
        account_id: string
        name?: string
        label?: string
        profile?: { nickname?: string }
      } | null,
    ): string => {
      if (!a) return t('pubHub.dy.myAccount')
      const full = fullAccountById.get(a.account_id)
      const nick = (a.profile?.nickname || full?.profile?.nickname || '').trim()
      if (nick) return nick
      const lbl = (a.label || full?.label || '').trim()
      if (lbl && lbl !== a.account_id) return lbl
      const nm = (a.name || '').trim()
      if (nm && nm !== a.account_id) return nm
      return lbl || nm || a.account_id
    },
    [fullAccountById],
  )

  const activeAccountObj = accounts.find((a) => a.account_id === accountId)
  const displayNickname =
    (creator?.nickname || '').trim() ||
    (activeAccountObj
      ? accountDisplayName(activeAccountObj)
      : selectedFullAccount
        ? accountDisplayName(selectedFullAccount)
        : t('pubHub.dy.myAccount'))

  // 严格 4 步前置门禁实时计算（全平台统一标准）
  const dyScheduleCheck = useMemo(() => {
    if (!scheduleEnabled) return { ok: true, msg: '' }
    const ts = Date.parse(scheduleAt)
    if (!scheduleAt || Number.isNaN(ts)) {
      return { ok: false, msg: t('pubHub.gen.schedInvalid') }
    }
    const diff = ts - Date.now()
    if (diff < 2 * 3600 * 1000) return { ok: false, msg: t('pubHub.dy.schedTooSoon') }
    if (diff > 14 * 86400 * 1000) return { ok: false, msg: t('pubHub.dy.schedTooFar') }
    return { ok: true, msg: '' }
  }, [scheduleEnabled, scheduleAt, lang])

  const dyAccountReady = Boolean(activeAccountObj && activeAccountObj.has_cookie)
  const dyMediaReady = useMemo(() => {
    if (museVideoRendering) return false
    if (publishType === 'video') return selectedMedia.length === 1 && selectedMedia[0].kind === 'video'
    if (publishType === 'image_text') {
      return selectedMedia.length >= 1 && selectedMedia.every((m) => m.kind === 'image')
    }
    const hasV = selectedMedia.some((m) => m.kind === 'video')
    const hasI = selectedMedia.some((m) => m.kind === 'image')
    if (hasV && hasI) return false
    if (hasV) return selectedMedia.length === 1
    return selectedMedia.length >= 1 && selectedMedia.length <= 12
  }, [museVideoRendering, publishType, selectedMedia])

  const dyCopyHasText = Boolean(title.trim() || content.trim())
  const dyCopyReady = dyCopyHasText && title.length <= 30 && compliance?.level !== 'danger'
  const dyTypeLabel = publishType === 'video' ? t('pubHub.disc.typeVideoShort') : publishType === 'image_text' ? t('pubHub.disc.typeImageShort') : t('pubHub.dy.typeDaily')

  const dyGate = useMemo(
    () => ({
      platformName: t('pubHub.plat.douyin'),
      publishTypeLabel: dyTypeLabel,
      accountReady: dyAccountReady,
      accountBadge: activeAccountObj ? accountDisplayName(activeAccountObj) : t('pubHub.wiz.ready'),
      accountMissingReason: !activeAccountObj ? t('pubHub.dy.bindAccount') : t('pubHub.dy.missingCookie'),
      mediaReady: dyMediaReady,
      mediaBadge:
        selectedMedia[0]?.kind === 'video'
          ? t('pubHub.gen.videoReady', { cover: coverAsset ? t('pubHub.gen.plusCover') : '' })
          : selectedMedia.length > 0
            ? t('pubHub.gen.imgCount', { n: selectedMedia.length })
            : undefined,
      mediaMissingReason: museVideoRendering
        ? t('pubHub.gen.museRendering')
        : publishType === 'video'
          ? t('pubHub.gen.needVideo')
          : publishType === 'image_text'
            ? t('pubHub.dy.needImageAssets')
            : t('pubHub.dy.needDailyAssets'),
      copyReady: dyCopyReady,
      copyBadge: compliance ? t('pubHub.gen.complianceScore', { score: compliance.score }) : t('pubHub.cover.charsBadge', { n: title.length || content.length }),
      copyMissingReason: !dyCopyHasText
        ? t('pubHub.gen.needCopy')
        : title.length > 30
          ? t('pubHub.dy.titleOver30')
          : t('pubHub.gen.needSafeFix'),
      scheduleReady: dyScheduleCheck.ok,
      scheduleMissingReason: dyScheduleCheck.msg,
    }),
    [
      dyTypeLabel,
      dyAccountReady,
      activeAccountObj,
      accountDisplayName,
      dyMediaReady,
      selectedMedia,
      coverAsset,
      museVideoRendering,
      publishType,
      dyCopyReady,
      compliance,
      title.length,
      content.length,
      dyCopyHasText,
      dyScheduleCheck,
      lang,
    ],
  )

  return (
    <Stack gap={14}>
      {err && <ErrorBox error={err} onClose={() => setErr(null)} />}

      {/* 主 2 列布局：宽屏双栏，窄屏自动换行避免步骤栏与形态卡片被挤压 */}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 16, alignItems: 'flex-start' }}>
        <div style={{ flex: '1 1 460px', minWidth: 0 }}>
        <PublishFlowShell
          gate={dyGate}
          activeStep={flowStep}
          onStepChange={setFlowStep}
          accountsLoading={statusLoading || globalAccountsLoading}
          topExtra={
            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
              <Button
                size="sm"
                kind="ghost"
                onClick={() => {
                  setDraftsOpen(true)
                  void loadDrafts()
                }}
              >
                {t('pubHub.dy.draftBoxBtn', { n: drafts.length })}
              </Button>
              <Button size="sm" kind="ghost" busy={draftSaveBusy} onClick={() => void handleSaveDraft()}>
                💾 {activeDraftId ? t('pubHub.dy.updateDraft') : t('pubHub.dy.saveDraft')}
              </Button>
              <Button
                size="sm"
                kind="ghost"
                onClick={() => {
                  setHistoryOpen(true)
                  void loadHistory(historyFilter)
                }}
              >
                {t('pubHub.dy.historyBtn', { n: history.length })}
              </Button>
            </div>
          }
          preflightPayload={{
            platform: 'douyin',
            publish_type: publishType,
            account_id: accountId,
            media_refs: selectedMedia.map((m) => m.id),
            cover_ref: publishType === 'video' ? coverAsset?.id || '' : '',
            title: title.trim(),
            content: content.trim(),
            tags,
            visibility,
            schedule_at: scheduleEnabled ? scheduleAt : '',
          }}
          finishAction={
            <Button
              size="sm"
              kind="primary"
              busy={submitBusy}
              disabled={!dyAccountReady || !dyMediaReady || !dyCopyReady || !dyScheduleCheck.ok}
              onClick={() => void handleSubmitPublish()}
            >
              {scheduleEnabled && scheduleAt
                ? t('pubHub.dy.schedSubmitBtn', { type: dyTypeLabel })
                : t('pubHub.dy.submitBtn', { type: dyTypeLabel })}
            </Button>
          }
        >
          {/* ==================== 第 1 步：账号与发布形态 ==================== */}
          {flowStep === 'account' && (
            <Stack gap={12}>
              <Card
                title={
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    <span>{t('pubHub.dy.step1AcctTitle')}</span>
                    <HelpTipPopover
                      size="sm"
                      title={t('pubHub.gen.acctHelpTitle')}
                      content={t('pubHub.gen.acctHelpContent')}
                    />
                  </span>
                }
                actions={
                  accounts.length === 0 ? (
                    <Button size="sm" kind="primary" onClick={() => navigate('/user/accounts/douyin')}>
                      {t('pubHub.dy.goBindDy')}
                    </Button>
                  ) : undefined
                }
              >
                <Stack gap={10}>
                  {accounts.length > 0 ? (
                    <div className="hstack" style={{ gap: 10, flexWrap: 'wrap' }}>
                      <div style={{ minWidth: 230 }}>
                        <Select
                          value={accountId}
                          onChange={(v) => {
                            setAccountId(v)
                            void loadStatus(v, false)
                          }}
                          options={accounts.map((a) => ({
                            value: a.account_id,
                            label: `${accountDisplayName(a)}${a.has_cookie ? '' : t('pubHub.dy.noCookieTag')}`,
                          }))}
                        />
                      </div>
                      <Badge tone={dyAccountReady ? 'ok' : 'warn'}>
                        {dyAccountReady ? t('pubHub.dy.acctFmtReady') : t('pubHub.dy.acctNoCookie')}
                      </Badge>
                    </div>
                  ) : (
                    <Empty
                      label={t('pubHub.dy.noAcctTitle')}
                      hint={t('pubHub.dy.noAcctHint')}
                    />
                  )}
                </Stack>
              </Card>

              <Card
                title={
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    <span>{t('pubHub.dy.step1FmtTitle')}</span>
                    <HelpTipPopover
                      size="sm"
                      title={t('pubHub.gen.formatHelpTitle')}
                      content={t('pubHub.dy.fmtRulesHelp')}
                    />
                  </span>
                }
              >
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
                  {publishTypeCards.map((card) => {
                    const active = publishType === card.key
                    return (
                      <button
                        key={card.key}
                        type="button"
                        onClick={() => handleSwitchType(card.key)}
                        style={{
                          textAlign: 'left',
                          padding: '12px 14px',
                          borderRadius: 12,
                          border: active ? '2px solid #fe2c55' : '1px solid var(--line)',
                          background: active ? 'rgba(254, 44, 85, 0.08)' : 'var(--bg2)',
                          color: 'var(--fg)',
                          cursor: 'pointer',
                          display: 'flex',
                          flexDirection: 'column',
                          gap: 4,
                        }}
                      >
                        <div className="hstack" style={{ gap: 6 }}>
                          <span style={{ fontSize: 18 }}>{card.icon}</span>
                          <strong style={{ fontSize: 14 }}>{card.title}</strong>
                          {active && <Badge tone="info">{t('pubHub.gen.current')}</Badge>}
                        </div>
                        <span className="muted" style={{ fontSize: 12 }}>{card.hint}</span>
                      </button>
                    )
                  })}
                </div>
              </Card>
            </Stack>
          )}

          {/* ==================== 第 2 步：准备媒体素材 ==================== */}
          {/* Muse 一键生成卡片常驻挂载（切步/切Tab 不销毁、后台视频渲染轮询不中断） */}
          <div style={{ display: flowStep === 'media' ? 'block' : 'none' }}>
            <MuseOneClickCard
              platform="douyin"
              defaultMode={publishType === 'image_text' ? 'image_text' : 'video'}
              defaultTopic={aiTopic}
              defaultStyle={aiStyle}
              styleOptions={copyStyles.map((s) => ({ value: s, label: s }))}
              onVideoRenderingChange={setMuseVideoRendering}
              onImageTextReady={(bundle) => {
                if (publishType === 'video') setPublishType('image_text')
                setTitle(bundle.title.slice(0, 30))
                setContent(bundle.content.slice(0, 1000))
                setTags(bundle.tags.slice(0, 10))
                if (bundle.hook_tip) setHookTip(bundle.hook_tip)
                if (bundle.compliance) setCompliance(bundle.compliance)
                setSelectedMedia((bundle.assets || []).slice(0, 35))
                setPreviewIdx(0)
              }}
              onVideoStarted={(bundle) => {
                if (publishType === 'image_text') setPublishType('video')
                setTitle(bundle.title.slice(0, 30))
                setContent(bundle.content.slice(0, 1000))
                setTags(bundle.tags.slice(0, 10))
                if (bundle.hook_tip) setHookTip(bundle.hook_tip)
                if (bundle.compliance) setCompliance(bundle.compliance)
                if (bundle.cover_asset) setCoverAsset(bundle.cover_asset)
              }}
              onVideoReady={(asset) => {
                if (publishType === 'image_text') setPublishType('video')
                setSelectedMedia([asset])
                setPreviewIdx(0)
              }}
            />
          </div>

          {flowStep === 'media' && (
            <Stack gap={12}>
              {/* ① 媒体素材区（全平台统一素材库 + 本地直传 + 文字封面工坊） */}
              <Card
                title={
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    <span>
                      {publishType === 'video'
                        ? t('pubHub.gen.videoMediaTitle', { n: selectedMedia.length })
                        : publishType === 'image_text'
                          ? t('pubHub.dy.imgAssetsCount', { n: selectedMedia.length })
                          : t('pubHub.dy.dailyAssetsCount', { n: selectedMedia.length })}
                    </span>
                    <HelpTipPopover
                      size="sm"
                      title={t('pubHub.dy.mediaRulesTitle')}
                      items={[
                        t('pubHub.dy.mediaRuleCommon'),
                        publishType === 'video'
                          ? t('pubHub.dy.mediaRuleVideo')
                          : publishType === 'image_text'
                            ? t('pubHub.dy.mediaRuleImage')
                            : t('pubHub.dy.mediaRuleDaily'),
                      ]}
                    />
                  </span>
                }
                actions={
                  <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                    <input
                      ref={localFileInputRef}
                      type="file"
                      multiple={publishType !== 'video'}
                      accept={localAccept}
                      style={{ display: 'none' }}
                      onChange={handleUploadLocal}
                    />
                    <Button size="sm" kind="primary" onClick={() => setPickerOpen(true)}>
                      {t('pubHub.dy.pickLibBtn')}
                    </Button>
                    <Button size="sm" kind="ghost" onClick={() => setCoverMakerOpen(true)}>
                      {t('pubHub.dy.makeCover34')}
                    </Button>
                    <Button size="sm" kind="ghost" onClick={() => localFileInputRef.current?.click()}>
                      {t('pubHub.gen.uploadLocalAsync')}
                    </Button>
                    {bgUploadCount > 0 && (
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() => {
                          setTrayOpen(true)
                          setTrayMinimized(false)
                        }}
                      >
                        {t('pubHub.gen.bgUploading', { n: bgUploadCount })}
                      </Button>
                    )}
                  </div>
                }
              >
            <Stack gap={10}>
              {selectedMedia.length === 0 ? (
                <div
                  onClick={() => setPickerOpen(true)}
                  style={{
                    cursor: 'pointer',
                    padding: '24px 16px',
                    borderRadius: 10,
                    border: '1.5px dashed var(--line)',
                    textAlign: 'center',
                    color: 'var(--fg3)',
                    fontSize: 13,
                  }}
                >
                  {t('pubHub.dy.emptyMediaBox')}
                </div>
              ) : selectedMedia[0].kind === 'video' ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div style={{ borderRadius: 10, overflow: 'hidden', background: '#000' }}>
                    <MediaAuthPreview
                      kind="video"
                      src={selectedMedia[0].url}
                      signedUrl={selectedMedia[0].signed_url}
                      posterUrl={selectedMedia[0].poster_url}
                      controls
                      style={{ width: '100%', maxHeight: 320, objectFit: 'contain', background: '#000', display: 'block' }}
                    />
                  </div>
                  <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, fontSize: 12.5 }}>
                    <div className="hstack" style={{ gap: 6 }}>
                      <strong>{selectedMedia[0].title || selectedMedia[0].id}</strong>
                      <Badge tone="info">{fmtBytes(selectedMedia[0].size_bytes)}</Badge>
                    </div>
                    <Button size="sm" kind="ghost" onClick={() => setSelectedMedia([])}>
                      {t('pubHub.dy.removeVideo')}
                    </Button>
                  </div>
                </div>
              ) : (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(108px, 1fr))', gap: 8 }}>
                  {selectedMedia.map((m, idx) => (
                    <div
                      key={m.id}
                      onClick={() => setPreviewIdx(idx)}
                      style={{
                        borderRadius: 10,
                        overflow: 'hidden',
                        border: idx === 0 ? '2px solid #fe2c55' : '1px solid var(--line)',
                        background: 'var(--bg2)',
                        display: 'flex',
                        flexDirection: 'column',
                        cursor: 'pointer',
                      }}
                    >
                      <div style={{ position: 'relative', aspectRatio: '3 / 4', background: '#111' }}>
                        <MediaAuthPreview
                          kind="image"
                          src={m.url}
                          signedUrl={m.signed_url}
                          alt={m.title}
                          style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
                        />
                        {idx === 0 && (
                          <span
                            style={{
                              position: 'absolute',
                              top: 4,
                              left: 4,
                              background: '#fe2c55',
                              color: '#fff',
                              fontSize: 10,
                              padding: '1px 6px',
                              borderRadius: 6,
                              fontWeight: 700,
                            }}
                          >
                            {t('pubHub.dy.leadImage')}
                          </span>
                        )}
                      </div>
                      <div
                        className="hstack"
                        style={{ justifyContent: 'space-between', padding: 4, gap: 2 }}
                        onClick={(e) => e.stopPropagation()}
                      >
                        <button
                          type="button"
                          disabled={idx === 0}
                          onClick={() => moveMedia(idx, -1)}
                          style={{ border: 'none', background: 'none', color: 'var(--fg2)', cursor: idx === 0 ? 'default' : 'pointer', fontSize: 11 }}
                        >
                          ◀
                        </button>
                        <button
                          type="button"
                          onClick={() => setSelectedMedia((prev) => prev.filter((_, i) => i !== idx))}
                          style={{ border: 'none', background: 'none', color: '#ef4444', cursor: 'pointer', fontSize: 11 }}
                        >
                          {t('pubHub.dy.delShort')}
                        </button>
                        <button
                          type="button"
                          disabled={idx === selectedMedia.length - 1}
                          onClick={() => moveMedia(idx, 1)}
                          style={{ border: 'none', background: 'none', color: 'var(--fg2)', cursor: idx === selectedMedia.length - 1 ? 'default' : 'pointer', fontSize: 11 }}
                        >
                          ▶
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {/* 视频模式自定义封面 */}
              {publishType === 'video' && (
                <div
                  className="hstack"
                  style={{
                    justifyContent: 'space-between',
                    flexWrap: 'wrap',
                    gap: 8,
                    padding: '8px 10px',
                    borderRadius: 8,
                    background: 'var(--bg2)',
                    border: '1px solid var(--line)',
                  }}
                >
                  <div className="hstack" style={{ gap: 8 }}>
                    <span style={{ fontSize: 12.5 }}>{t('pubHub.dy.vidCoverLabel')}</span>
                    {coverAsset ? (
                      <Badge tone="ok">{coverAsset.title || coverAsset.id}</Badge>
                    ) : (
                      <span className="muted" style={{ fontSize: 12 }}>{t('pubHub.dy.autoFirstFrame')}</span>
                    )}
                  </div>
                  <div className="hstack" style={{ gap: 6 }}>
                    <Button size="sm" kind="ghost" onClick={() => setCoverPickerOpen(true)}>
                      {t('pubHub.dy.pickCoverLib')}
                    </Button>
                    <Button size="sm" kind="ghost" onClick={() => setCoverMakerOpen(true)}>
                      {t('pubHub.dy.makeTextCover')}
                    </Button>
                    {coverAsset && (
                      <Button size="sm" kind="ghost" onClick={() => setCoverAsset(null)}>
                        {t('pubHub.dy.clearCover')}
                      </Button>
                    )}
                  </div>
                </div>
              )}
            </Stack>
          </Card>
            </Stack>
          )}

          {/* ==================== 第 3 步：完善文案与合规 ==================== */}
          {flowStep === 'copy' && (
            <Stack gap={12}>
              {/* AI 抖音文案生成卡片 */}
              <Card
                title={
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    <span>{t('pubHub.dy.aiCardTitle')}</span>
                    <HelpTipPopover
                      size="sm"
                      title={t('pubHub.dy.aiHelpTitle')}
                      content={t('pubHub.dy.aiHelpBody')}
                    />
                  </span>
                }
              >
                <Stack gap={10}>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
                    <Field label={t('pubHub.muse.topicLabel')}>
                      <Input
                        value={aiTopic}
                        onChange={setAiTopic}
                        placeholder={t('pubHub.dy.aiTopicPh')}
                        disabled={aiBusy}
                      />
                    </Field>
                    <Field label={t('pubHub.dy.copyStyleLabel')}>
                      <Select
                        value={aiStyle}
                        onChange={setAiStyle}
                        options={copyStyles.map((s) => ({ value: s, label: s }))}
                        disabled={aiBusy}
                      />
                    </Field>
                    <Field label={t('pubHub.dy.extraLabel')}>
                      <Stack gap={6}>
                        <Input
                          value={aiExtra}
                          onChange={setAiExtra}
                          placeholder={t('pubHub.dy.extraPh')}
                          disabled={aiBusy}
                        />
                        <AccountPersonaChip
                          nickname={displayNickname}
                          desc={selectedFullAccount?.profile?.signature}
                          onApply={(txt) => {
                            setAiExtra(txt)
                            toast.success(t('pubHub.dy.personaApplied'))
                          }}
                        />
                      </Stack>
                    </Field>
                  </div>
                  <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
                      {compliance && (
                        <Badge tone={compliance.level === 'safe' ? 'ok' : compliance.level === 'warn' ? 'warn' : 'bad'}>
                          {t('pubHub.dy.compScoreBadge', { score: compliance.score })}
                        </Badge>
                      )}
                      {hookTip && <span className="muted">💡 {hookTip}</span>}
                    </div>
                    <div className="hstack" style={{ gap: 6 }}>
                      <Button size="sm" kind="ghost" busy={complianceBusy} onClick={() => void handleCheckCompliance()}>
                        {t('pubHub.dy.bannedCheckBtn')}
                      </Button>
                      <Button size="sm" kind="primary" busy={aiBusy} disabled={!aiTopic.trim()} onClick={() => void handleGenerateCopy()}>
                        {t('pubHub.dy.genCopyBtn')}
                      </Button>
                    </div>
                  </div>
                </Stack>
              </Card>

              {/* ② 标题、正文、AI 标题裂变、6 模式精修、合规告警与话题标签 */}
              <Card
                title={
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    <span>{t('pubHub.dy.editorCardTitle')}</span>
                    <HelpTipPopover
                      size="sm"
                      title={t('pubHub.dy.editorHelpTitle')}
                      content={t('pubHub.dy.editorHelpBody')}
                    />
                  </span>
                }
              >
            <Stack gap={12}>
              <Field
                label={
                  <span className="hstack" style={{ justifyContent: 'space-between', width: '100%' }}>
                    <span>{t('pubHub.dy.titleFieldLabel')}</span>
                    <span className="hstack" style={{ gap: 8 }}>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={titlesBusy}
                        disabled={submitBusy}
                        onClick={() => void handleGenTitleVariants()}
                      >
                        {t('pubHub.dy.gen5TitlesBtn')}
                      </Button>
                      <strong style={{ color: title.length > 30 ? '#ef4444' : 'var(--fg3)', fontSize: 12 }}>
                        {title.length} / 30
                      </strong>
                    </span>
                  </span>
                }
              >
                <Stack gap={6}>
                  <Input
                    value={title}
                    onChange={(v) => setTitle(v.slice(0, 30))}
                    placeholder={t('pubHub.dy.titlePh')}
                    disabled={submitBusy}
                  />
                  {titleVariants.length > 0 && (
                    <div
                      style={{
                        padding: 8,
                        borderRadius: 8,
                        background: 'var(--bg2)',
                        border: '1px dashed var(--line)',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 5,
                      }}
                    >
                      <div className="hstack" style={{ justifyContent: 'space-between', fontSize: 11.5 }}>
                        <span className="muted">{t('pubHub.dy.pickTitleHint')}</span>
                        <button
                          type="button"
                          onClick={() => setTitleVariants([])}
                          style={{ border: 'none', background: 'none', color: 'var(--fg3)', cursor: 'pointer', fontSize: 11.5 }}
                        >
                          {t('pubHub.muse.collapse')}
                        </button>
                      </div>
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        {titleVariants.map((tv, i) => (
                          <button
                            key={`${tv.title}-${i}`}
                            type="button"
                            onClick={() => {
                              setTitle(tv.title)
                              toast.success(t('pubHub.dy.titleAdopted'))
                            }}
                            style={{
                              display: 'inline-flex',
                              alignItems: 'center',
                              gap: 5,
                              padding: '4px 9px',
                              borderRadius: 8,
                              border: title === tv.title ? '1.5px solid #fe2c55' : '1px solid var(--line)',
                              background: title === tv.title ? 'rgba(254,44,85,0.09)' : 'var(--bg)',
                              color: 'var(--fg)',
                              fontSize: 12,
                              cursor: 'pointer',
                            }}
                          >
                            <span style={{ fontSize: 10.5, color: '#fe2c55', fontWeight: 700 }}>[{tv.angle}]</span>
                            <span>{tv.title}</span>
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </Stack>
              </Field>

              <Field
                label={
                  <span className="hstack" style={{ justifyContent: 'space-between', width: '100%' }}>
                    <span>{t('pubHub.dy.bodyFieldLabel')}</span>
                    <span className="muted" style={{ fontSize: 12 }}>{t('pubHub.dy.bodyCount', { n: content.length })}</span>
                  </span>
                }
              >
                <Stack gap={6}>
                  <Textarea
                    rows={6}
                    value={content}
                    onChange={(v) => setContent(v.slice(0, 1000))}
                    placeholder={t('pubHub.dy.bodyPh')}
                    disabled={submitBusy}
                  />
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                    <span className="muted" style={{ fontSize: 11.5 }}>{t('pubHub.dy.aiRewriteLabel')}</span>
                    {rewriteActions.map((act) => (
                      <Button
                        key={act.mode}
                        size="sm"
                        kind="ghost"
                        busy={rewriteBusy === act.mode}
                        disabled={submitBusy || Boolean(rewriteBusy && rewriteBusy !== act.mode) || !content.trim()}
                        onClick={() => void handleRewriteContent(act.mode)}
                      >
                        {act.label}
                      </Button>
                    ))}
                  </div>

                  {compliance && compliance.findings.length > 0 && (
                    <div
                      style={{
                        padding: '9px 12px',
                        borderRadius: 9,
                        background: compliance.level === 'danger' ? 'rgba(239,68,68,0.08)' : 'rgba(245,158,11,0.09)',
                        border: `1px solid ${compliance.level === 'danger' ? 'rgba(239,68,68,0.35)' : 'rgba(245,158,11,0.35)'}`,
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 6,
                        fontSize: 12,
                      }}
                    >
                      <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                        <strong>{t('pubHub.dy.riskWarnTitle', { score: compliance.score })}</strong>
                        <Button
                          size="sm"
                          kind="primary"
                          busy={rewriteBusy === 'safe_fix'}
                          disabled={!content.trim()}
                          onClick={() => void handleRewriteContent('safe_fix')}
                        >
                          {t('pubHub.dy.oneClickSafeFix')}
                        </Button>
                      </div>
                      {compliance.findings.map((f, i) => (
                        <div key={`${f.category}-${i}`} style={{ color: 'var(--fg2)', lineHeight: 1.5 }}>
                          <Badge tone={f.severity === 'high' ? 'bad' : f.severity === 'medium' ? 'warn' : 'neutral'}>
                            {f.category}
                          </Badge>{' '}
                          {t('pubHub.dy.hitLabel')}<strong style={{ color: '#dc2626' }}>{f.words.join('、')}</strong>
                          <span className="muted"> — {f.suggestion}</span>
                        </div>
                      ))}
                    </div>
                  )}
                </Stack>
              </Field>

              <Field label={t('pubHub.dy.tagsFieldLabel', { n: tags.length })}>
                <Stack gap={6}>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <input
                      className="input"
                      style={{ flex: 1 }}
                      value={tagInput}
                      disabled={submitBusy}
                      placeholder={t('pubHub.dy.tagsPh')}
                      onChange={(e) => setTagInput(e.target.value)}
                      onKeyDown={handleTagKeyDown}
                    />
                    <Button size="sm" onClick={addTag} disabled={!tagInput.trim() || submitBusy}>
                      {t('pubHub.gen.addBtn')}
                    </Button>
                  </div>
                  {tags.length > 0 && (
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      {tags.map((tg) => (
                        <span
                          key={tg}
                          style={{
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: 4,
                            padding: '3px 9px',
                            borderRadius: 999,
                            background: 'rgba(254,44,85,0.1)',
                            color: '#fe2c55',
                            fontSize: 12,
                          }}
                        >
                          #{tg}
                          <button
                            type="button"
                            onClick={() => setTags((prev) => prev.filter((x) => x !== tg))}
                            style={{ border: 'none', background: 'none', color: 'inherit', cursor: 'pointer', padding: 0 }}
                          >
                            ×
                          </button>
                        </span>
                      ))}
                    </div>
                  )}
                </Stack>
              </Field>
            </Stack>
          </Card>
            </Stack>
          )}

          {/* ==================== 第 4 步：配置选项并发布 ==================== */}
          {flowStep === 'publish' && (
          <Card
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('pubHub.dy.step4Title')}</span>
                <HelpTipPopover
                  size="sm"
                  title={t('pubHub.dy.step4HelpTitle')}
                  items={[
                    t('pubHub.dy.step4Help1'),
                    ...(publishType === 'daily'
                      ? [t('pubHub.dy.step4Help2')]
                      : []),
                  ]}
                />
              </span>
            }
          >
            <Stack gap={12}>
              {/* 发布前一站式绿灯预检 */}
              <PublishPreflightBar
                title={t('pubHub.dy.preflightTitle')}
                checks={[
                  {
                    id: 'account',
                    label: t('pubHub.dy.pfAccount'),
                    status: dyAccountReady ? 'ok' : 'fail',
                    detail: dyAccountReady ? t('pubHub.dy.pfAcctOk', { nick: displayNickname }) : t('pubHub.dy.pfAcctFail'),
                    fixLabel: t('pubHub.dy.pfFixAcct'),
                    onFix: () => setFlowStep('account'),
                  },
                  {
                    id: 'media',
                    label: t('pubHub.dy.pfMedia'),
                    status: selectedMedia.length > 0 ? 'ok' : 'fail',
                    detail: selectedMedia.length > 0 ? t('pubHub.dy.pfMediaOk', { n: selectedMedia.length }) : t('pubHub.dy.pfMediaFail'),
                    fixLabel: t('pubHub.dy.pfFixMedia'),
                    onFix: () => setFlowStep('media'),
                  },
                  {
                    id: 'copy',
                    label: t('pubHub.dy.pfCopy'),
                    status: (title.trim() || content.trim()) ? 'ok' : 'warn',
                    detail: (title.trim() || content.trim())
                      ? t('pubHub.dy.pfCopyOk', { tLen: title.trim().length, cLen: content.trim().length, tags: tags.length })
                      : t('pubHub.dy.pfCopyWarn'),
                    fixLabel: t('pubHub.dy.pfFixCopy'),
                    onFix: () => setFlowStep('copy'),
                  },
                  {
                    id: 'schedule',
                    label: t('pubHub.dy.pfSchedule'),
                    status: !scheduleEnabled || Boolean(scheduleAt) ? 'ok' : 'warn',
                    detail: scheduleEnabled
                      ? (scheduleAt ? t('pubHub.dy.pfSchedAt', { at: scheduleAt }) : t('pubHub.dy.pfSchedUnset'))
                      : t('pubHub.dy.publishNow'),
                  },
                ]}
              />

              {/* 服务端 4 步硬预检 + MP4 Faststart 一键无损修复 + 封面比例提示 */}
              <PublishPreflightCard
                platform="douyin"
                publishType={publishType}
                accountId={accountId}
                mediaRefs={selectedMedia.map((m) => m.id)}
                coverRef={publishType === 'video' ? coverAsset?.id || '' : ''}
                title={title}
                content={content}
                tags={tags}
                visibility={visibility}
                scheduleAt={scheduleEnabled ? scheduleAt : ''}
              />

              {/* 可见性胶囊 */}
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {visibilityOptions.map((opt) => {
                  const active = visibility === opt.value
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      onClick={() => setVisibility(opt.value)}
                      style={{
                        padding: '7px 14px',
                        borderRadius: 999,
                        fontSize: 12.5,
                        fontWeight: active ? 700 : 500,
                        border: active ? '1.5px solid #fe2c55' : '1px solid var(--line)',
                        background: active ? 'rgba(254,44,85,0.1)' : 'var(--bg2)',
                        color: active ? '#fe2c55' : 'var(--fg2)',
                        cursor: 'pointer',
                      }}
                    >
                      {opt.label}
                    </button>
                  )
                })}
              </div>

              <AdvancedFold
                title={t('pubHub.dy.advTitle')}
                summary={[
                  location.trim() ? t('pubHub.dy.locVal', { loc: location.trim() }) : t('pubHub.dy.locUnset'),
                  scheduleEnabled ? (scheduleAt ? t('pubHub.dy.schedVal', { at: scheduleAt }) : t('pubHub.dy.schedPending')) : t('pubHub.dy.publishNow'),
                  isOriginal ? t('pubHub.dy.originalFlag') : t('pubHub.dy.defaultPerm'),
                ].join(' · ')}
                defaultOpen={Boolean(location.trim() || scheduleEnabled || isOriginal || !allowComment || !allowSave)}
              >
                <Stack gap={10}>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 200px), 1fr))', gap: 10 }}>
                    <Field label={t('pubHub.dy.locLabel')}>
                      <Input
                        value={location}
                        onChange={setLocation}
                        placeholder={t('pubHub.dy.locPh')}
                        disabled={submitBusy}
                      />
                    </Field>
                    <Field label={t('pubHub.dy.schedFieldLabel')}>
                      <div className="hstack" style={{ gap: 8 }}>
                        <input
                          type="checkbox"
                          checked={scheduleEnabled}
                          onChange={(e) => setScheduleEnabled(e.target.checked)}
                        />
                        <input
                          type="datetime-local"
                          className="input"
                          style={{ flex: 1 }}
                          disabled={!scheduleEnabled || submitBusy}
                          value={scheduleAt}
                          onChange={(e) => setScheduleAt(e.target.value)}
                        />
                      </div>
                    </Field>
                  </div>

                  {/* 原创 & 互动权限开关 */}
                  <div className="hstack" style={{ gap: 18, flexWrap: 'wrap', fontSize: 13 }}>
                    <label className="hstack" style={{ gap: 6, cursor: 'pointer' }}>
                      <input type="checkbox" checked={isOriginal} onChange={(e) => setIsOriginal(e.target.checked)} />
                      <span>{t('pubHub.dy.originalFlag')}</span>
                    </label>
                    <label className="hstack" style={{ gap: 6, cursor: 'pointer' }}>
                      <input type="checkbox" checked={allowComment} onChange={(e) => setAllowComment(e.target.checked)} />
                      <span>{t('pubHub.dy.allowComment')}</span>
                    </label>
                    <label className="hstack" style={{ gap: 6, cursor: 'pointer' }}>
                      <input type="checkbox" checked={allowSave} onChange={(e) => setAllowSave(e.target.checked)} />
                      <span>{t('pubHub.dy.allowSave')}</span>
                    </label>
                  </div>
                </Stack>
              </AdvancedFold>

              {/* 复制 / 导出 / 一键发布 */}
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: 8,
                  paddingTop: 10,
                  borderTop: '1px solid var(--line)',
                }}
              >
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Button size="sm" kind="ghost" onClick={() => copyText(title, t('pubHub.dy.wordTitle'))}>
                    {t('pubHub.wb.copyTitle')}
                  </Button>
                  <Button size="sm" kind="ghost" onClick={() => copyText(content, t('pubHub.dy.wordBody'))}>
                    {t('pubHub.dy.copyBody')}
                  </Button>
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => {
                      const tagStr = tags.map((x) => `#${x}`).join(' ')
                      copyText([title.trim(), content.trim(), tagStr].filter(Boolean).join('\n\n'), t('pubHub.dy.wordFull'))
                    }}
                  >
                    {t('pubHub.dy.copyFull')}
                  </Button>
                  <Button size="sm" onClick={handleExportJson}>
                    {t('pubHub.dy.exportJson')}
                  </Button>
                </div>

                <Button
                  kind="primary"
                  busy={submitBusy}
                  disabled={!accountId || selectedMedia.length === 0}
                  onClick={() => void handleSubmitPublish()}
                >
                  {scheduleEnabled && scheduleAt
                    ? t('pubHub.dy.schedSubmitBtn', { type: publishType === 'video' ? t('pubHub.disc.typeVideoShort') : publishType === 'image_text' ? t('pubHub.disc.typeImageShort') : t('pubHub.dy.tagDaily') })
                    : t('pubHub.dy.oneClickPub', { type: publishType === 'video' ? t('pubHub.disc.typeVideoShort') : publishType === 'image_text' ? t('pubHub.disc.typeImageShort') : t('pubHub.dy.tagDaily') })}
                </Button>
              </div>

              {lastResult && (
                <div
                  style={{
                    padding: '10px 12px',
                    borderRadius: 10,
                    border: `1px solid ${lastResult.ok ? 'rgba(34,197,94,0.4)' : 'rgba(245,158,11,0.45)'}`,
                    background: lastResult.ok ? 'rgba(34,197,94,0.08)' : 'rgba(245,158,11,0.09)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 6,
                    fontSize: 12.5,
                  }}
                >
                  <div className="hstack" style={{ gap: 6 }}>
                    <Badge tone={lastResult.ok ? 'ok' : lastResult.need_verify ? 'warn' : 'bad'}>
                      {lastResult.ok ? t('pubHub.dy.resSubmitted') : lastResult.need_verify ? t('pubHub.dy.resVerify') : t('pubHub.dy.resCheck')}
                    </Badge>
                    {lastResult.browser_opened && lastResult.need_verify && (
                      <Badge tone="info">{t('pubHub.dy.browserOpenedTag')}</Badge>
                    )}
                    {lastResult.aweme_id && <Mono>{lastResult.aweme_id}</Mono>}
                  </div>
                  <div style={{ color: 'var(--fg2)', lineHeight: 1.5 }}>{lastResult.detail}</div>
                  {lastResult.need_verify && lastResult.handoff_id && (
                    <div className="hstack" style={{ gap: 8, marginTop: 4 }}>
                      <Button
                        size="sm"
                        kind="primary"
                        busy={resumeBusy}
                        onClick={() => void handleResumeVerify()}
                      >
                        {resumeBusy ? t('pubHub.dy.resumeVerifyBusy') : t('pubHub.dy.resumeVerifyBtn')}
                      </Button>
                    </div>
                  )}
                  {safeHttpUrl(lastResult.share_link) && (
                    <a
                      href={safeHttpUrl(lastResult.share_link)}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="btn btn-default btn-sm"
                      style={{ alignSelf: 'flex-start' }}
                    >
                      {t('pubHub.dy.viewPost')}
                    </a>
                  )}
                </div>
              )}
            </Stack>
          </Card>
          )}
        </PublishFlowShell>
        </div>

        {/* 右侧：吸顶 9:16 抖音手机竖屏实时预览 */}
        <div style={{ flex: '0 0 300px', width: 300, maxWidth: '100%', position: 'sticky', top: 68, marginInline: 'auto' }}>
          <div
            style={{
              borderRadius: 28,
              border: '6px solid #0f172a',
              background: '#09090b',
              color: '#fff',
              overflow: 'hidden',
              boxShadow: '0 16px 38px rgba(0, 0, 0, 0.28)',
            }}
          >
            {/* 顶部状态栏 */}
            <div
              style={{
                padding: '10px 20px 6px',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 6,
                fontSize: 11,
                fontWeight: 600,
                whiteSpace: 'nowrap',
                color: 'rgba(255,255,255,0.8)',
              }}
            >
              <span>9:41</span>
              <span>
                {publishType === 'daily' ? t('pubHub.dy.prevDaily') : publishType === 'image_text' ? t('pubHub.dy.prevImage') : t('pubHub.dy.prevRec')}
              </span>
              <span>5G 🔋</span>
            </div>

            {/* 9:16 主媒体舞台 */}
            <div
              style={{
                position: 'relative',
                width: '100%',
                aspectRatio: '9 / 15.5',
                background: selectedMedia[0]?.kind === 'video' ? '#000' : '#111827',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                overflow: 'hidden',
              }}
            >
              {selectedMedia.length > 0 ? (
                selectedMedia[0].kind === 'video' ? (
                  <MediaAuthPreview
                    kind="video"
                    src={selectedMedia[0].url}
                    signedUrl={selectedMedia[0].signed_url}
                    posterUrl={selectedMedia[0].poster_url}
                    controls
                    style={{ width: '100%', height: '100%', objectFit: 'contain', background: '#000', display: 'block' }}
                  />
                ) : (
                  <>
                    <MediaAuthPreview
                      kind="image"
                      src={(selectedMedia[previewIdx] || selectedMedia[0]).url}
                      signedUrl={(selectedMedia[previewIdx] || selectedMedia[0]).signed_url}
                      alt={title || t('pubHub.dy.prevImgAlt')}
                      style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
                    />
                    {selectedMedia.length > 1 && (
                      <>
                        <div
                          style={{
                            position: 'absolute',
                            top: 10,
                            right: 10,
                            background: 'rgba(0,0,0,0.55)',
                            color: '#fff',
                            borderRadius: 999,
                            padding: '2px 8px',
                            fontSize: 11,
                          }}
                        >
                          {previewIdx + 1} / {selectedMedia.length}
                        </div>
                        <button
                          type="button"
                          aria-label={t('pubHub.dy.prevSlide')}
                          onClick={() => setPreviewIdx((i) => (i > 0 ? i - 1 : selectedMedia.length - 1))}
                          style={{
                            position: 'absolute',
                            left: 8,
                            top: '45%',
                            width: 26,
                            height: 26,
                            borderRadius: '50%',
                            border: 'none',
                            background: 'rgba(0,0,0,0.45)',
                            color: '#fff',
                            cursor: 'pointer',
                          }}
                        >
                          ‹
                        </button>
                        <button
                          type="button"
                          aria-label={t('pubHub.dy.nextSlide')}
                          onClick={() => setPreviewIdx((i) => (i + 1) % selectedMedia.length)}
                          style={{
                            position: 'absolute',
                            right: 44,
                            top: '45%',
                            width: 26,
                            height: 26,
                            borderRadius: '50%',
                            border: 'none',
                            background: 'rgba(0,0,0,0.45)',
                            color: '#fff',
                            cursor: 'pointer',
                          }}
                        >
                          ›
                        </button>
                      </>
                    )}
                  </>
                )
              ) : coverAsset ? (
                <MediaAuthPreview
                  kind="image"
                  src={coverAsset.url}
                  signedUrl={coverAsset.signed_url}
                  alt={t('pubHub.dy.videoCoverAlt')}
                  style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block', opacity: 0.85 }}
                />
              ) : (
                <div
                  style={{
                    width: '100%',
                    boxSizing: 'border-box',
                    textAlign: 'center',
                    padding: '0 60px 44px 18px',
                    color: 'rgba(255,255,255,0.65)',
                    fontSize: 12,
                    lineHeight: 1.5,
                  }}
                >
                  <div style={{ fontSize: 32, marginBottom: 8 }}>
                    {publishType === 'video' ? '🎬' : publishType === 'image_text' ? '🖼' : '☀️'}
                  </div>
                  <div style={{ fontWeight: 600, color: '#fff' }}>{t('pubHub.dy.phonePreviewTitle')}</div>
                  <div style={{ marginTop: 4 }}>{t('pubHub.dy.phonePreviewSub')}</div>
                </div>
              )}

              {/* 右侧互动图标栏 */}
              <div
                style={{
                  position: 'absolute',
                  right: 10,
                  bottom: 105,
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  gap: 12,
                  fontSize: 11,
                  textShadow: '0 1px 4px rgba(0,0,0,0.8)',
                  pointerEvents: 'none',
                }}
              >
                <div
                  style={{
                    width: 34,
                    height: 34,
                    borderRadius: '50%',
                    background: 'linear-gradient(135deg, #fe2c55, #25f4ee)',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    fontWeight: 700,
                    fontSize: 13,
                    border: '2px solid #fff',
                  }}
                >
                  {displayNickname.slice(0, 1)}
                </div>
                <div style={{ textAlign: 'center' }}>❤️<br />{t('pubHub.dy.iconLike')}</div>
                <div style={{ textAlign: 'center' }}>💬<br />{t('pubHub.dy.iconComment')}</div>
                <div style={{ textAlign: 'center' }}>⭐<br />{t('pubHub.dy.iconFav')}</div>
                <div style={{ textAlign: 'center' }}>↗<br />{t('pubHub.dy.iconShare')}</div>
              </div>

              {/* 底部文案叠加层 */}
              <div
                style={{
                  position: 'absolute',
                  left: 0,
                  right: 0,
                  bottom: 0,
                  padding: '24px 52px 12px 12px',
                  background: 'linear-gradient(transparent, rgba(0,0,0,0.82) 45%)',
                  pointerEvents: 'none',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4, flexWrap: 'wrap' }}>
                  <strong style={{ fontSize: 13 }}>@{displayNickname}</strong>
                  {publishType === 'daily' && (
                    <span style={{ fontSize: 10, padding: '1px 6px', borderRadius: 6, background: '#2563eb' }}>
                      {t('pubHub.dy.daily24hTag')}
                    </span>
                  )}
                  <span style={{ fontSize: 10, padding: '1px 6px', borderRadius: 6, background: 'rgba(255,255,255,0.18)' }}>
                    {visLabel(visibility)}
                  </span>
                </div>
                {title && (
                  <div style={{ fontSize: 12.5, fontWeight: 700, marginBottom: 3, lineHeight: 1.35 }}>
                    {title}
                  </div>
                )}
                <div
                  style={{
                    fontSize: 11.5,
                    color: 'rgba(255,255,255,0.88)',
                    lineHeight: 1.45,
                    maxHeight: 54,
                    overflow: 'hidden',
                  }}
                >
                  {content || t('pubHub.dy.previewCopyPh')}
                </div>
                {tags.length > 0 && (
                  <div style={{ marginTop: 4, fontSize: 11.5, color: '#93c5fd', fontWeight: 600 }}>
                    {tags.slice(0, 5).map((tg) => `#${tg}`).join(' ')}
                  </div>
                )}
                {location.trim() && (
                  <div style={{ marginTop: 4, fontSize: 10.5, color: 'rgba(255,255,255,0.75)' }}>
                    📍 {location.trim()}
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* 主媒体选择器弹窗 */}
      <MediaAssetPickerModal
        open={pickerOpen}
        acceptKind={pickerAcceptKind}
        multiple={publishType !== 'video'}
        maxSelect={publishType === 'video' ? 1 : publishType === 'image_text' ? 35 : 12}
        sourcePlatform="douyin"
        uploadSource="douyin_upload"
        onClose={() => setPickerOpen(false)}
        onSelect={applySelectedAssets}
      />

      {/* 视频封面选择器弹窗 */}
      <MediaAssetPickerModal
        open={coverPickerOpen}
        acceptKind="image"
        multiple={false}
        maxSelect={1}
        title={t('pubHub.dy.pickCoverModal')}
        sourcePlatform="douyin"
        uploadSource="douyin_upload"
        onClose={() => setCoverPickerOpen(false)}
        onSelect={(picked) => {
          if (picked[0]) setCoverAsset(picked[0])
        }}
      />

      {/* 零成本 3:4 文字封面生成器弹窗 */}
      <XhsCoverMaker
        open={coverMakerOpen}
        targetPlatform="douyin"
        defaultTitle={title || aiTopic}
        defaultSub={content.replace(/\s+/g, ' ').slice(0, 48)}
        defaultTag={tags[0] || aiStyle}
        onClose={() => setCoverMakerOpen(false)}
        onCreatedAsset={(asset) => {
          if (publishType === 'video') {
            setCoverAsset(asset)
          } else {
            setSelectedMedia((prev) => [asset, ...prev.filter((m) => m.kind === 'image')].slice(0, 35))
            setPreviewIdx(0)
          }
        }}
      />

      {/* 草稿箱弹窗 */}
      <Modal open={draftsOpen} title={t('pubHub.dy.draftModalTitle', { n: drafts.length })} onClose={() => setDraftsOpen(false)} width={680}>
        <Stack gap={10}>
          {drafts.length === 0 ? (
            <Empty label={t('pubHub.dy.noDrafts')} hint={t('pubHub.dy.noDraftsHint')} />
          ) : (
            drafts.map((d) => (
              <div
                key={d.id}
                style={{
                  padding: '10px 12px',
                  borderRadius: 10,
                  border: activeDraftId === d.id ? '1.5px solid #fe2c55' : '1px solid var(--line)',
                  background: 'var(--bg2)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 6,
                }}
              >
                <div className="hstack" style={{ justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                  <div className="hstack" style={{ gap: 6 }}>
                    <Badge tone="info">
                      {d.publish_type === 'video' ? t('pubHub.media.badgeVideo') : d.publish_type === 'image_text' ? t('pubHub.dy.prevImage') : t('pubHub.dy.badgeDaily')}
                    </Badge>
                    <strong>{d.title || t('pubHub.dy.untitledDraft')}</strong>
                  </div>
                  <span className="muted" style={{ fontSize: 11.5 }}>{fmtTime(d.updated_at)}</span>
                </div>
                {d.content && <div className="muted" style={{ fontSize: 12 }}>{d.content.slice(0, 90)}</div>}
                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                  <span className="muted" style={{ fontSize: 11.5 }}>
                    {t('pubHub.dy.draftMeta', { n: d.media_ids.length, vis: visLabel(d.visibility) })}
                  </span>
                  <div className="hstack" style={{ gap: 6 }}>
                    <Button size="sm" kind="primary" onClick={() => void handleLoadDraft(d)}>{t('pubHub.dy.loadEdit')}</Button>
                    <Button size="sm" kind="ghost" onClick={() => void handleDeleteDraft(d.id)}>{t('pubHub.media.delete')}</Button>
                  </div>
                </div>
              </div>
            ))
          )}
        </Stack>
      </Modal>

      {/* 发布记录弹窗 */}
      <Modal open={historyOpen} title={t('pubHub.dy.histModalTitle', { n: history.length })} onClose={() => setHistoryOpen(false)} width={760}>
        <Stack gap={10}>
          <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
            {[
              { v: '', l: t('pubHub.dy.filterAll') },
              { v: 'video', l: t('pubHub.media.badgeVideo') },
              { v: 'image_text', l: t('pubHub.dy.prevImage') },
              { v: 'daily', l: t('pubHub.dy.badgeDaily') },
            ].map((f) => (
              <Button
                key={f.v}
                size="sm"
                kind={historyFilter === f.v ? 'primary' : 'ghost'}
                onClick={() => {
                  setHistoryFilter(f.v)
                  void loadHistory(f.v)
                }}
              >
                {f.l}
              </Button>
            ))}
          </div>
          {history.length === 0 ? (
            <Empty label={t('pubHub.dy.noHistory')} hint={t('pubHub.dy.noHistoryHint')} />
          ) : (
            history.map((rec) => (
              <div
                key={rec.id}
                style={{
                  padding: '10px 12px',
                  borderRadius: 10,
                  border: '1px solid var(--line)',
                  background: 'var(--bg2)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 6,
                }}
              >
                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                  <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                    <Badge tone={rec.ok ? 'ok' : 'warn'}>{rec.ok ? t('pubHub.dy.histSubmitted') : t('pubHub.dy.histUnconfirmed')}</Badge>
                    <Badge tone="info">
                      {rec.publish_type === 'video' ? t('pubHub.media.badgeVideo') : rec.publish_type === 'image_text' ? t('pubHub.dy.prevImage') : t('pubHub.dy.badgeDaily')}
                    </Badge>
                    <strong>{rec.title || t('pubHub.dy.untitledParen')}</strong>
                    <Badge tone="neutral">{visLabel(rec.visibility)}</Badge>
                    {rec.schedule_at && <Badge tone="info">⏰ {rec.schedule_at}</Badge>}
                  </div>
                  <span className="muted" style={{ fontSize: 11.5 }}>{fmtTime(rec.created_at)}</span>
                </div>
                <div style={{ fontSize: 12.5, color: 'var(--fg2)' }}>{rec.detail}</div>
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  {rec.aweme_id && (
                    <>
                      <Mono>{rec.aweme_id}</Mono>
                      <CopyButton text={rec.aweme_id} label={t('pubHub.wb.copyId')} />
                    </>
                  )}
                  {safeHttpUrl(rec.share_link) && (
                    <a
                      href={safeHttpUrl(rec.share_link)}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="btn btn-default btn-sm"
                    >
                      {t('pubHub.dy.openPost')}
                    </a>
                  )}
                </div>
              </div>
            ))
          )}
        </Stack>
      </Modal>
    </Stack>
  )
}
