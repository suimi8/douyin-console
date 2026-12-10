// 抖音全量作品发布工作台（视频 / 图文 / 日常 24h）：
//   - 直连 Muse 一键生成图文 & Muse 一键生成视频（自动入全平台素材库并回填编辑器）；
//   - AI 抖音文案生成 + 5 角度爆款标题裂变 + 6 模式 AI 快捷精修 + 广告法/违禁词详细体检；
//   - 全平台素材库互通 + 本地上传（≤200MB 视频）+ 零成本 3:4 文字封面工坊；
//   - 地点 POI、原创声明、评论与保存权限、可见性、定时发布（2h~14d）、草稿箱、发布记录与抖音竖屏手机实时预览。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, KeyboardEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, api } from '../api'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { useMediaUpload } from '../MediaUploadContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { toast } from './Toast'
import {
  MediaAssetPickerModal,
  MediaAuthPreview,
  fmtBytes,
  type MediaAssetItem,
} from './MediaAssetLibrary'
import MuseOneClickCard from './MuseOneClickCard'
import { PublishFlowShell, type PublishFlowStepId } from './PublishFlowWizard'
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
type Visibility = '公开可见' | '仅互关好友可见' | '仅自己可见'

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

const PUBLISH_TYPE_CARDS: Array<{
  key: PublishType
  icon: string
  title: string
  hint: string
}> = [
  { key: 'video', icon: '🎬', title: '发布视频', hint: '单段 MP4/MOV/WebM（≤200MB）+ 自定义封面' },
  { key: 'image_text', icon: '🖼', title: '发布图文', hint: '1~35 张高清图片，支持左右滑图集' },
  { key: 'daily', icon: '☀️', title: '发布日常 (24h)', hint: '1~12 张图片或 1 段短视频，轻松分享生活' },
]

const VISIBILITY_OPTIONS: Array<{ value: Visibility; label: string }> = [
  { value: '公开可见', label: '🌐 公开可见' },
  { value: '仅互关好友可见', label: '👥 仅互关好友可见' },
  { value: '仅自己可见', label: '🔒 仅自己可见（推荐先自测）' },
]

const DEFAULT_COPY_STYLES = [
  '爆款短视频钩子',
  '图文种草干货',
  '轻松日常随拍',
  '口播情绪共鸣',
  '带货转化卖点',
  '知识科普拆解',
]

const REWRITE_ACTIONS = [
  { mode: 'polish', label: '✨ 润色' },
  { mode: 'humanize', label: '去 AI 味' },
  { mode: 'expand', label: '扩写细节' },
  { mode: 'shorten', label: '精简提炼' },
  { mode: 'add_emoji', label: '补 Emoji' },
  { mode: 'safe_fix', label: '🛡 安全替词' },
] as const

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
    toast.warn(`${label}为空`)
    return
  }
  navigator.clipboard
    .writeText(text)
    .then(() => toast.success(`已复制${label}`))
    .catch(() => toast.warn('浏览器未授权剪贴板写入'))
}

export default function DouyinPublishPanel() {
  const navigate = useNavigate()
  const { user } = useAuth()
  const { activeAccount: globalAccount } = useAccount()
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
      }>(user?.id, 'douyin.publish.editor', {}),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )

  const [flowStep, setFlowStep] = useState<PublishFlowStepId>(sessionDraft.flowStep || 'account')
  const [museVideoRendering, setMuseVideoRendering] = useState(false)
  const [publishType, setPublishType] = useState<PublishType>(sessionDraft.publishType || 'video')
  const [accounts, setAccounts] = useState<DouyinAccountBrief[]>([])
  const [accountId, setAccountId] = useState('')
  const [creator, setCreator] = useState<CreatorStatus | null>(null)
  const [copyStyles, setCopyStyles] = useState<string[]>(DEFAULT_COPY_STYLES)
  const [err, setErr] = useState<ApiError | null>(null)

  // AI 文案、标题裂变、精修与合规体检
  const [aiTopic, setAiTopic] = useState(sessionDraft.aiTopic ?? '')
  const [aiStyle, setAiStyle] = useState(sessionDraft.aiStyle || DEFAULT_COPY_STYLES[0])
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
  const [visibility, setVisibility] = useState<Visibility>(sessionDraft.visibility || '仅自己可见')
  const [location, setLocation] = useState(sessionDraft.location ?? '')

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
    })
  }, [user?.id, flowStep, publishType, aiTopic, aiStyle, aiExtra, title, content, tags, selectedMedia, coverAsset, visibility, location])
  const [isOriginal, setIsOriginal] = useState(false)
  const [allowComment, setAllowComment] = useState(true)
  const [allowSave, setAllowSave] = useState(true)
  const [scheduleEnabled, setScheduleEnabled] = useState(false)
  const [scheduleAt, setScheduleAt] = useState(() => defaultScheduleStr())

  // 弹窗与加载状态
  const [pickerOpen, setPickerOpen] = useState(false)
  const [coverPickerOpen, setCoverPickerOpen] = useState(false)
  const [coverMakerOpen, setCoverMakerOpen] = useState(false)
  const { enqueueUploads, activeCount: bgUploadCount, setTrayOpen, setTrayMinimized } = useMediaUpload()
  const [submitBusy, setSubmitBusy] = useState(false)
  const [lastResult, setLastResult] = useState<{
    ok: boolean
    need_verify?: boolean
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
      setErr(toErr(e, '获取抖音发布状态失败'))
    }
  }, [])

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
      if (aiStyle === '图文种草干货' || aiStyle === '轻松日常随拍') setAiStyle('爆款短视频钩子')
    } else if (next === 'image_text') {
      setSelectedMedia((prev) => prev.filter((m) => m.kind === 'image').slice(0, 35))
      setCoverAsset(null)
      if (aiStyle === '爆款短视频钩子' || aiStyle === '轻松日常随拍') setAiStyle('图文种草干货')
    } else {
      setSelectedMedia((prev) => {
        const hasVid = prev.some((m) => m.kind === 'video')
        return hasVid ? prev.filter((m) => m.kind === 'video').slice(0, 1) : prev.slice(0, 12)
      })
      setCoverAsset(null)
      if (aiStyle === '爆款短视频钩子' || aiStyle === '图文种草干货') setAiStyle('轻松日常随拍')
    }
  }

  const handleGenerateCopy = async () => {
    const t = aiTopic.trim()
    if (!t) {
      toast.warn('请先输入创作主题或关键词')
      return
    }
    setAiBusy(true)
    setErr(null)
    try {
      const r = await api.post<{
        ok: boolean
        parsed?: { title?: string; content?: string; tags?: string[]; hook_tip?: string }
        compliance?: ComplianceReport
        warn?: string
      }>(
        '/api/platforms/douyin/publish/ai_copy',
        { topic: t, publish_type: publishType, style: aiStyle, extra: aiExtra.trim() },
        undefined,
        60000,
      )
      if (r.parsed) {
        setTitle(r.parsed.title || '')
        setContent(r.parsed.content || '')
        if (Array.isArray(r.parsed.tags)) setTags(r.parsed.tags.slice(0, 10))
        setHookTip(r.parsed.hook_tip || '')
      }
      if (r.compliance) setCompliance(r.compliance)
      if (r.warn) toast.info(r.warn)
      else toast.success('已生成抖音专属标题、正文与话题标签')
    } catch (e) {
      setErr(toErr(e, 'AI 生成抖音文案失败'))
    } finally {
      setAiBusy(false)
    }
  }

  const handleGenTitleVariants = async () => {
    const seed = (aiTopic || title || content.slice(0, 40)).trim()
    if (!seed) {
      toast.warn('请先填写主题、标题或正文后再裂变标题')
      return
    }
    setTitlesBusy(true)
    setErr(null)
    try {
      const r = await api.post<{ ok: boolean; titles?: TitleVariant[] }>(
        '/api/platforms/douyin/publish/titles',
        { topic: seed, publish_type: publishType, current_title: title.trim(), content: content.trim(), count: 5 },
        undefined,
        45000,
      )
      setTitleVariants(Array.isArray(r.titles) ? r.titles : [])
      toast.success(`已裂变 ${r.titles?.length || 0} 个抖音爆款标题，点击即可替换`)
    } catch (e) {
      setErr(toErr(e, '裂变标题失败'))
    } finally {
      setTitlesBusy(false)
    }
  }

  const handleRewriteContent = async (mode: string) => {
    if (!content.trim()) {
      toast.warn('请先输入正文后再使用 AI 精修')
      return
    }
    setRewriteBusy(mode)
    setErr(null)
    try {
      const r = await api.post<{ ok: boolean; title?: string; content?: string; compliance?: ComplianceReport }>(
        '/api/platforms/douyin/publish/rewrite',
        { title: title.trim(), content: content.trim(), mode, publish_type: publishType },
        undefined,
        60000,
      )
      if (r.title) setTitle(r.title)
      if (r.content) setContent(r.content)
      if (r.compliance) setCompliance(r.compliance)
      toast.success('已完成抖音文案 AI 精修')
    } catch (e) {
      setErr(toErr(e, '文案精修失败'))
    } finally {
      setRewriteBusy('')
    }
  }

  const handleCheckCompliance = async () => {
    if (!title.trim() && !content.trim() && tags.length === 0) {
      toast.warn('请先输入标题、正文或标签后再体检')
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
      if (r.level === 'safe') toast.success(`合规体检满分 (${r.score} 分)，未检出限流/违禁词`)
      else toast.warn(`合规分 ${r.score} 分，检出 ${r.hit_count} 处风险词`, { title: '建议一键安全替词' })
    } catch (e) {
      setErr(toErr(e, '合规体检失败'))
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
      toast.warn('单条作品最多添加 10 个话题标签')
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
        toast.warn('视频发布模式请选择视频素材')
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
      if (picked.length > 1) toast.info('日常视频模式每次仅支持 1 段短视频，已自动选用首个视频')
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
      tags: ['抖音', publishType === 'daily' ? '日常' : publishType === 'image_text' ? '图文' : '视频'],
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
    toast.success('已导出抖音作品 JSON')
  }

  const handleSaveDraft = async () => {
    if (!title.trim() && !content.trim() && selectedMedia.length === 0) {
      toast.warn('当前内容为空，无需保存草稿')
      return
    }
    setDraftSaveBusy(true)
    try {
      const r = await api.post<{ ok: boolean; draft?: DouyinDraftRow }>(
        '/api/platforms/douyin/publish/drafts',
        {
          id: activeDraftId,
          publish_type: publishType,
          title: title.trim() || aiTopic.trim() || '未命名抖音草稿',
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
      toast.success(activeDraftId ? '已更新抖音草稿' : '已保存到抖音草稿箱')
      void loadDrafts()
    } catch (e) {
      setErr(toErr(e, '保存草稿失败'))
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
    if (d.visibility === '公开可见' || d.visibility === '仅互关好友可见' || d.visibility === '仅自己可见') {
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
    toast.success(`已载入草稿「${d.title || '未命名'}」`)
  }

  const handleDeleteDraft = async (did: string) => {
    try {
      await api.del(`/api/platforms/douyin/publish/drafts/${encodeURIComponent(did)}`)
      setDrafts((prev) => prev.filter((x) => x.id !== did))
      if (activeDraftId === did) setActiveDraftId('')
      toast.success('已删除草稿')
    } catch (e) {
      setErr(toErr(e, '删除草稿失败'))
    }
  }

  const handleSubmitPublish = async () => {
    if (!accountId) {
      toast.warn('请先绑定并选择一个抖音托管账号')
      return
    }
    if (selectedMedia.length === 0) {
      toast.warn('请先从全平台素材库选用、上传或使用 Muse 一键生成至少 1 个媒体素材')
      return
    }
    setSubmitBusy(true)
    setErr(null)
    setLastResult(null)
    try {
      const r = await api.post<{
        ok: boolean
        need_verify?: boolean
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
      if (r.ok) toast.success(r.detail || '已提交抖音创作者中心发布')
      else if (r.need_verify) toast.warn(r.detail, { title: '需要完成本人安全校验' })
      else toast.warn(r.detail || '发布未确认完成，请核对创作者中心状态')
      void loadHistory(historyFilter)
    } catch (e) {
      setErr(toErr(e, '提交抖音发布失败'))
    } finally {
      setSubmitBusy(false)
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

  const activeAccountObj = accounts.find((a) => a.account_id === accountId)
  const displayNickname = creator?.nickname || activeAccountObj?.name || '我的抖音号'

  // 严格 4 步前置门禁实时计算（全平台统一标准）
  const dyScheduleCheck = useMemo(() => {
    if (!scheduleEnabled) return { ok: true, msg: '' }
    const ts = Date.parse(scheduleAt)
    if (!scheduleAt || Number.isNaN(ts)) {
      return { ok: false, msg: '请选择合法的定时发布时间' }
    }
    const diff = ts - Date.now()
    if (diff < 2 * 3600 * 1000) return { ok: false, msg: '抖音定时发布时间须至少在当前时间 2 小时之后' }
    if (diff > 14 * 86400 * 1000) return { ok: false, msg: '抖音定时发布时间不能超过 14 天' }
    return { ok: true, msg: '' }
  }, [scheduleEnabled, scheduleAt])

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
  const dyTypeLabel = publishType === 'video' ? '视频' : publishType === 'image_text' ? '图文' : '日常 (24h)'

  const dyGate = useMemo(
    () => ({
      platformName: '抖音',
      publishTypeLabel: dyTypeLabel,
      accountReady: dyAccountReady,
      accountBadge: activeAccountObj?.name || '已就绪',
      accountMissingReason: !activeAccountObj
        ? '尚未绑定抖音账号，请前往「个人管理面板 → 托管账号 → 抖音」登录'
        : '所选抖音账号缺少有效 Cookie，请前往「个人管理面板 → 托管账号 → 抖音」续期',
      mediaReady: dyMediaReady,
      mediaBadge:
        selectedMedia[0]?.kind === 'video'
          ? `视频已就绪${coverAsset ? ' + 封面' : ''}`
          : selectedMedia.length > 0
            ? `${selectedMedia.length} 张图`
            : undefined,
      mediaMissingReason: museVideoRendering
        ? 'Muse 正在渲染视频，请等待渲染完成后自动进入下一步'
        : publishType === 'video'
          ? '请先准备 1 段视频素材（素材库 / 本地上传 / Muse 一键生视频）'
          : publishType === 'image_text'
            ? '请至少准备 1 张图文配图（素材库 / 本地上传 / 文字封面 / Muse 一键图文）'
            : '请准备 1 段短视频或 1~12 张图片（不可混选）',
      copyReady: dyCopyReady,
      copyBadge: compliance ? `合规 ${compliance.score}分` : `${title.length || content.length}字`,
      copyMissingReason: !dyCopyHasText
        ? '请填写作品标题或正文（支持 AI 成稿与标题裂变）'
        : title.length > 30
          ? '抖音标题不能超过 30 字'
          : '文案检出高危违禁词，请点击「一键安全替词」消除风险后再进入下一步',
      scheduleReady: dyScheduleCheck.ok,
      scheduleMissingReason: dyScheduleCheck.msg,
    }),
    [
      dyTypeLabel,
      dyAccountReady,
      activeAccountObj,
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
    ],
  )

  return (
    <Stack gap={14}>
      {err && <ErrorBox error={err} onClose={() => setErr(null)} />}

      {/* 主 2 列布局：左侧严格 4 步发布流 + 右侧吸顶抖音手机竖屏实时预览 */}
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1.55fr) 320px', gap: 16, alignItems: 'start' }}>
        <PublishFlowShell
          gate={dyGate}
          activeStep={flowStep}
          onStepChange={setFlowStep}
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
                📂 草稿箱 ({drafts.length})
              </Button>
              <Button size="sm" kind="ghost" busy={draftSaveBusy} onClick={() => void handleSaveDraft()}>
                💾 {activeDraftId ? '更新草稿' : '存草稿'}
              </Button>
              <Button
                size="sm"
                kind="ghost"
                onClick={() => {
                  setHistoryOpen(true)
                  void loadHistory(historyFilter)
                }}
              >
                📋 记录 ({history.length})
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
                ? `⏰ 定时发布到抖音（${dyTypeLabel}）`
                : `🚀 正式提交发布到抖音（${dyTypeLabel}）`}
            </Button>
          }
        >
          {/* ==================== 第 1 步：账号与发布形态 ==================== */}
          {flowStep === 'account' && (
            <Stack gap={12}>
              <Card
                title="① 选择抖音发布账号"
                subtitle="所有平台账号登录与管理统一位于「个人管理面板 → 托管账号」，此处仅选择已绑定账号"
                actions={
                  accounts.length === 0 ? (
                    <Button size="sm" kind="primary" onClick={() => navigate('/user/accounts/douyin')}>
                      前往个人中心「托管账号 → 抖音」登录 →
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
                            label: `${a.name || a.account_id}${a.has_cookie ? '' : ' (无Cookie)'}`,
                          }))}
                        />
                      </div>
                      <Badge tone={dyAccountReady ? 'ok' : 'warn'}>
                        {dyAccountReady ? '✓ 已选中抖音账号，可选择发布形态后进入第 2 步' : '⚠ 该账号缺少 Cookie，请前往个人中心续期'}
                      </Badge>
                    </div>
                  ) : (
                    <Empty
                      label="尚未绑定抖音托管账号"
                      hint="请前往「个人管理面板 → 托管账号 → 抖音」完成扫码或 Cookie 登录后返回，即可自动解锁第 2 步。"
                    />
                  )}
                </Stack>
              </Card>

              <Card title="② 选择本次抖音发布形态" subtitle="系统将按所选形态在后续步骤中自动校验素材类型、张数与封面规则">
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10 }}>
                  {PUBLISH_TYPE_CARDS.map((card) => {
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
                          {active && <Badge tone="info">当前</Badge>}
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
                  publishType === 'video'
                    ? `视频素材（${selectedMedia.length}/1 · 支持最高 200MB）`
                    : publishType === 'image_text'
                      ? `图文配图（已选 ${selectedMedia.length}/35 张 · 第 1 张为首图）`
                      : `日常素材（1 段短视频或 1~12 张图片，已选 ${selectedMedia.length}）`
                }
                subtitle="无缝调用 Muse 一键生成的视频/图片、小红书历史封面与本地上传素材；就绪后自动解锁第 3 步"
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
                      📦 从素材库选用
                    </Button>
                    <Button size="sm" kind="ghost" onClick={() => setCoverMakerOpen(true)}>
                      🎨 做文字封面 (3:4)
                    </Button>
                    <Button size="sm" kind="ghost" onClick={() => localFileInputRef.current?.click()}>
                      📤 本地上传（后台异步）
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
                        ⏳ 后台上传中 ({bgUploadCount})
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
                  📦 点击从「全平台素材库」选用素材，或使用上方「🎨 Muse 一键生成图文 / 视频」直接产出并填入
                </div>
              ) : selectedMedia[0].kind === 'video' ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div style={{ borderRadius: 10, overflow: 'hidden', background: '#000' }}>
                    <MediaAuthPreview
                      kind="video"
                      src={selectedMedia[0].url}
                      controls
                      style={{ width: '100%', maxHeight: 320, display: 'block' }}
                    />
                  </div>
                  <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, fontSize: 12.5 }}>
                    <div className="hstack" style={{ gap: 6 }}>
                      <strong>{selectedMedia[0].title || selectedMedia[0].id}</strong>
                      <Badge tone="info">{fmtBytes(selectedMedia[0].size_bytes)}</Badge>
                    </div>
                    <Button size="sm" kind="ghost" onClick={() => setSelectedMedia([])}>
                      移除视频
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
                            首图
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
                          删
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
                    <span style={{ fontSize: 12.5 }}>🖼 视频封面（可选）：</span>
                    {coverAsset ? (
                      <Badge tone="ok">{coverAsset.title || coverAsset.id}</Badge>
                    ) : (
                      <span className="muted" style={{ fontSize: 12 }}>未指定时由抖音自动截取视频首帧</span>
                    )}
                  </div>
                  <div className="hstack" style={{ gap: 6 }}>
                    <Button size="sm" kind="ghost" onClick={() => setCoverPickerOpen(true)}>
                      📦 素材库选封面
                    </Button>
                    <Button size="sm" kind="ghost" onClick={() => setCoverMakerOpen(true)}>
                      🎨 做文字封面
                    </Button>
                    {coverAsset && (
                      <Button size="sm" kind="ghost" onClick={() => setCoverAsset(null)}>
                        清除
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
                title="✨ AI 一键生成抖音文案（SaaS 统一大模型路由）"
                subtitle="按「视频 / 图文 / 日常」形态定制标题、正文与热搜话题，并附带广告法合规体检"
              >
                <Stack gap={10}>
                  <div style={{ display: 'grid', gridTemplateColumns: 'minmax(180px, 1.4fr) minmax(150px, 1fr) minmax(160px, 1fr)', gap: 10 }}>
                    <Field label="创作主题 / 关键词 *">
                      <Input
                        value={aiTopic}
                        onChange={setAiTopic}
                        placeholder="如：秋季显瘦穿搭、周末露营随拍、高效效率工具实测..."
                        disabled={aiBusy}
                      />
                    </Field>
                    <Field label="文案风格">
                      <Select
                        value={aiStyle}
                        onChange={setAiStyle}
                        options={copyStyles.map((s) => ({ value: s, label: s }))}
                        disabled={aiBusy}
                      />
                    </Field>
                    <Field label="补充要求（可选）">
                      <Input
                        value={aiExtra}
                        onChange={setAiExtra}
                        placeholder="如：突出真实反差、结尾引导评论..."
                        disabled={aiBusy}
                      />
                    </Field>
                  </div>
                  <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
                      {compliance && (
                        <Badge tone={compliance.level === 'safe' ? 'ok' : compliance.level === 'warn' ? 'warn' : 'bad'}>
                          合规分 {compliance.score}
                        </Badge>
                      )}
                      {hookTip && <span className="muted">💡 {hookTip}</span>}
                    </div>
                    <div className="hstack" style={{ gap: 6 }}>
                      <Button size="sm" kind="ghost" busy={complianceBusy} onClick={() => void handleCheckCompliance()}>
                        🛡 违禁词体检
                      </Button>
                      <Button size="sm" kind="primary" busy={aiBusy} disabled={!aiTopic.trim()} onClick={() => void handleGenerateCopy()}>
                        ✨ AI 生成抖音文案
                      </Button>
                    </div>
                  </div>
                </Stack>
              </Card>

              {/* ② 标题、正文、AI 标题裂变、6 模式精修、合规告警与话题标签 */}
              <Card title="作品标题、正文与话题标签">
            <Stack gap={12}>
              <Field
                label={
                  <span className="hstack" style={{ justifyContent: 'space-between', width: '100%' }}>
                    <span>作品标题（建议 ≤ 30 字）</span>
                    <span className="hstack" style={{ gap: 8 }}>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={titlesBusy}
                        disabled={submitBusy}
                        onClick={() => void handleGenTitleVariants()}
                      >
                        🎯 裂变 5 个爆款标题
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
                    placeholder="填写吸引点击的作品标题..."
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
                        <span className="muted">点击任意备选标题直接采用：</span>
                        <button
                          type="button"
                          onClick={() => setTitleVariants([])}
                          style={{ border: 'none', background: 'none', color: 'var(--fg3)', cursor: 'pointer', fontSize: 11.5 }}
                        >
                          收起
                        </button>
                      </div>
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        {titleVariants.map((tv, i) => (
                          <button
                            key={`${tv.title}-${i}`}
                            type="button"
                            onClick={() => {
                              setTitle(tv.title)
                              toast.success('已采用备选标题')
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
                    <span>作品正文</span>
                    <span className="muted" style={{ fontSize: 12 }}>{content.length} / 1000 字</span>
                  </span>
                }
              >
                <Stack gap={6}>
                  <Textarea
                    rows={6}
                    value={content}
                    onChange={(v) => setContent(v.slice(0, 1000))}
                    placeholder="输入作品描述、看点摘要或结尾互动引导..."
                    disabled={submitBusy}
                  />
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                    <span className="muted" style={{ fontSize: 11.5 }}>AI 快捷精修：</span>
                    {REWRITE_ACTIONS.map((act) => (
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
                        <strong>🛡 违禁 / 限流风险提示（当前 {compliance.score} 分）</strong>
                        <Button
                          size="sm"
                          kind="primary"
                          busy={rewriteBusy === 'safe_fix'}
                          disabled={!content.trim()}
                          onClick={() => void handleRewriteContent('safe_fix')}
                        >
                          一键安全替词
                        </Button>
                      </div>
                      {compliance.findings.map((f, i) => (
                        <div key={`${f.category}-${i}`} style={{ color: 'var(--fg2)', lineHeight: 1.5 }}>
                          <Badge tone={f.severity === 'high' ? 'bad' : f.severity === 'medium' ? 'warn' : 'neutral'}>
                            {f.category}
                          </Badge>{' '}
                          命中：<strong style={{ color: '#dc2626' }}>{f.words.join('、')}</strong>
                          <span className="muted"> — {f.suggestion}</span>
                        </div>
                      ))}
                    </div>
                  )}
                </Stack>
              </Field>

              <Field label={`话题标签（按回车添加，当前 ${tags.length}/10）`}>
                <Stack gap={6}>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <input
                      className="input"
                      style={{ flex: 1 }}
                      value={tagInput}
                      disabled={submitBusy}
                      placeholder="输入话题后按 Enter，如：生活日常"
                      onChange={(e) => setTagInput(e.target.value)}
                      onKeyDown={handleTagKeyDown}
                    />
                    <Button size="sm" onClick={addTag} disabled={!tagInput.trim() || submitBusy}>
                      + 添加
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
          <Card title="发布选项、权限与一键提交" subtitle="默认「仅自己可见」便于先自测，支持定时发布、地点 POI 与互动权限">
            <Stack gap={12}>
              {/* 可见性胶囊 */}
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {VISIBILITY_OPTIONS.map((opt) => {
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

              <div style={{ display: 'grid', gridTemplateColumns: 'minmax(200px, 1fr) minmax(200px, 1fr)', gap: 10 }}>
                <Field label="📍 添加地点 / POI（可选）">
                  <Input
                    value={location}
                    onChange={setLocation}
                    placeholder="如：北京 · 三里屯 / 成都太古里..."
                    disabled={submitBusy}
                  />
                </Field>
                <Field label="⏰ 定时发布（北京时间 2 小时后 ~ 14 天内）">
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
                  <span>声明原创</span>
                </label>
                <label className="hstack" style={{ gap: 6, cursor: 'pointer' }}>
                  <input type="checkbox" checked={allowComment} onChange={(e) => setAllowComment(e.target.checked)} />
                  <span>允许评论</span>
                </label>
                <label className="hstack" style={{ gap: 6, cursor: 'pointer' }}>
                  <input type="checkbox" checked={allowSave} onChange={(e) => setAllowSave(e.target.checked)} />
                  <span>允许他人保存</span>
                </label>
              </div>

              {publishType === 'daily' && (
                <div
                  style={{
                    padding: '8px 10px',
                    borderRadius: 8,
                    background: 'rgba(59,130,246,0.08)',
                    border: '1px solid rgba(59,130,246,0.25)',
                    fontSize: 12,
                    color: 'var(--fg2)',
                  }}
                >
                  ☀️ 日常模式会自动附加 <strong>#日常</strong> 话题并优先勾选创作者中心 24h 日常开关。
                </div>
              )}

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
                  <Button size="sm" kind="ghost" onClick={() => copyText(title, '标题')}>
                    复制标题
                  </Button>
                  <Button size="sm" kind="ghost" onClick={() => copyText(content, '正文')}>
                    复制正文
                  </Button>
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => {
                      const tagStr = tags.map((x) => `#${x}`).join(' ')
                      copyText([title.trim(), content.trim(), tagStr].filter(Boolean).join('\n\n'), '全文')
                    }}
                  >
                    复制全文(含#话题)
                  </Button>
                  <Button size="sm" onClick={handleExportJson}>
                    ⬇ 导出 JSON
                  </Button>
                </div>

                <Button
                  kind="primary"
                  busy={submitBusy}
                  disabled={!accountId || selectedMedia.length === 0}
                  onClick={() => void handleSubmitPublish()}
                >
                  {scheduleEnabled && scheduleAt
                    ? `⏰ 定时发布到抖音（${publishType === 'video' ? '视频' : publishType === 'image_text' ? '图文' : '日常'}）`
                    : `🚀 一键发布到抖音（${publishType === 'video' ? '视频' : publishType === 'image_text' ? '图文' : '日常'}）`}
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
                      {lastResult.ok ? '提交成功' : lastResult.need_verify ? '需本人验证' : '待核对'}
                    </Badge>
                    {lastResult.aweme_id && <Mono>{lastResult.aweme_id}</Mono>}
                  </div>
                  <div style={{ color: 'var(--fg2)', lineHeight: 1.5 }}>{lastResult.detail}</div>
                  {safeHttpUrl(lastResult.share_link) && (
                    <a
                      href={safeHttpUrl(lastResult.share_link)}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="btn btn-default btn-sm"
                      style={{ alignSelf: 'flex-start' }}
                    >
                      查看抖音作品 ↗
                    </a>
                  )}
                </div>
              )}
            </Stack>
          </Card>
          )}
        </PublishFlowShell>

        {/* 右侧：吸顶 9:16 抖音手机竖屏实时预览 */}
        <div style={{ position: 'sticky', top: 16 }}>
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
                padding: '7px 16px 5px',
                display: 'flex',
                justifyContent: 'space-between',
                fontSize: 11,
                fontWeight: 600,
                color: 'rgba(255,255,255,0.8)',
              }}
            >
              <span>9:41</span>
              <span>
                {publishType === 'daily' ? '☀️ 日常 · 24h' : publishType === 'image_text' ? '🖼 图文' : '🎬 推荐'}
              </span>
              <span>5G 🔋</span>
            </div>

            {/* 9:16 主媒体舞台 */}
            <div
              style={{
                position: 'relative',
                width: '100%',
                aspectRatio: '9 / 15.5',
                background: '#111827',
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
                    controls
                    style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
                  />
                ) : (
                  <>
                    <MediaAuthPreview
                      kind="image"
                      src={(selectedMedia[previewIdx] || selectedMedia[0]).url}
                      alt={title || '抖音图文预览'}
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
                          aria-label="上一张"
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
                          aria-label="下一张"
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
                  alt="视频封面"
                  style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block', opacity: 0.85 }}
                />
              ) : (
                <div style={{ textAlign: 'center', padding: 24, color: 'rgba(255,255,255,0.6)', fontSize: 12 }}>
                  <div style={{ fontSize: 32, marginBottom: 8 }}>
                    {publishType === 'video' ? '🎬' : publishType === 'image_text' ? '🖼' : '☀️'}
                  </div>
                  <div style={{ fontWeight: 600, color: '#fff' }}>抖音竖屏实时预览</div>
                  <div style={{ marginTop: 4 }}>选入素材或使用 Muse 一键生成后实时预览</div>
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
                <div style={{ textAlign: 'center' }}>❤️<br />赞</div>
                <div style={{ textAlign: 'center' }}>💬<br />评</div>
                <div style={{ textAlign: 'center' }}>⭐<br />藏</div>
                <div style={{ textAlign: 'center' }}>↗<br />转</div>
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
                      24h 日常
                    </span>
                  )}
                  <span style={{ fontSize: 10, padding: '1px 6px', borderRadius: 6, background: 'rgba(255,255,255,0.18)' }}>
                    {visibility}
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
                  {content || '正文与话题将在此同步预览…'}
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
        title="🖼 从全平台素材库选取抖音视频封面"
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
      <Modal open={draftsOpen} title={`📂 我的抖音发布草稿箱（${drafts.length}）`} onClose={() => setDraftsOpen(false)} width={680}>
        <Stack gap={10}>
          {drafts.length === 0 ? (
            <Empty label="暂无抖音发布草稿" hint="编辑好作品后点击右上角「💾 存草稿」即可保存至当前账号草稿箱。" />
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
                      {d.publish_type === 'video' ? '🎬 视频' : d.publish_type === 'image_text' ? '🖼 图文' : '☀️ 日常'}
                    </Badge>
                    <strong>{d.title || '（无标题草稿）'}</strong>
                  </div>
                  <span className="muted" style={{ fontSize: 11.5 }}>{fmtTime(d.updated_at)}</span>
                </div>
                {d.content && <div className="muted" style={{ fontSize: 12 }}>{d.content.slice(0, 90)}</div>}
                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                  <span className="muted" style={{ fontSize: 11.5 }}>
                    素材 {d.media_ids.length} 个 · {d.visibility}
                  </span>
                  <div className="hstack" style={{ gap: 6 }}>
                    <Button size="sm" kind="primary" onClick={() => void handleLoadDraft(d)}>载入编辑</Button>
                    <Button size="sm" kind="ghost" onClick={() => void handleDeleteDraft(d.id)}>删除</Button>
                  </div>
                </div>
              </div>
            ))
          )}
        </Stack>
      </Modal>

      {/* 发布记录弹窗 */}
      <Modal open={historyOpen} title={`📋 抖音发布记录（${history.length}）`} onClose={() => setHistoryOpen(false)} width={760}>
        <Stack gap={10}>
          <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
            {[
              { v: '', l: '全部' },
              { v: 'video', l: '🎬 视频' },
              { v: 'image_text', l: '🖼 图文' },
              { v: 'daily', l: '☀️ 日常' },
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
            <Empty label="暂无抖音发布记录" hint="提交视频、图文或日常发布后，历史记录会按当前账号归档于此。" />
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
                    <Badge tone={rec.ok ? 'ok' : 'warn'}>{rec.ok ? '已提交' : '未确认'}</Badge>
                    <Badge tone="info">
                      {rec.publish_type === 'video' ? '🎬 视频' : rec.publish_type === 'image_text' ? '🖼 图文' : '☀️ 日常'}
                    </Badge>
                    <strong>{rec.title || '（无标题）'}</strong>
                    <Badge tone="neutral">{rec.visibility}</Badge>
                    {rec.schedule_at && <Badge tone="info">⏰ {rec.schedule_at}</Badge>}
                  </div>
                  <span className="muted" style={{ fontSize: 11.5 }}>{fmtTime(rec.created_at)}</span>
                </div>
                <div style={{ fontSize: 12.5, color: 'var(--fg2)' }}>{rec.detail}</div>
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  {rec.aweme_id && (
                    <>
                      <Mono>{rec.aweme_id}</Mono>
                      <CopyButton text={rec.aweme_id} label="复制 ID" />
                    </>
                  )}
                  {safeHttpUrl(rec.share_link) && (
                    <a
                      href={safeHttpUrl(rec.share_link)}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="btn btn-default btn-sm"
                    >
                      打开作品 ↗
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
