// 小红书专属创作与协议发布工作台（全方位还原并多租户升级自独立小红书工作台）。
//
// 单行 6 大核心页签（无嵌套双层 Tab，零其他平台冗余入口）：
//   1. ✍️ 笔记版式：10 风格 AI 成稿（受众/Emoji/模型/快捷预设/参考素材）+ 标题裂变 + 正文改写 + 违禁词体检 + 官方话题联想 + 3:4 文字封面工坊 + 草稿箱 + 协议发布 + 手机实时预览；
//   2. 💡 思路获取 & 历史：AI 批量选题与相似度去重 + 按风格/状态/关键词实时检索 + 一键带入版式成稿；
//   3. 🔥 爆文搜索 & 互动：全协议关键词搜爆文 + 11 频道热点发现流 + 一键仿写 + 评论区采集与 AI 高情商回复；
//   4. 🖼 生图服务：多配置加密管理（OpenAI / Gemini / SenseNova）、人物参考图、设为默认与一键测活；
//   5. 📱 协议登录 & 体检：XYS_+mnsv2+x-s-common 引擎体检 + user/me 账号态 + permit 发布通道探测 + 纯本机协议扫码入库；
//   6. 🔍 链接解析 & 发布记录：小红书笔记链接/短链解析（支持一键带入改写）+ 定时状态核验 + 租户隔离发布历史。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, CSSProperties, FormEvent, KeyboardEvent } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { ApiError, api, getConsoleToken, localizeApiError } from '../api'
import { t, useLang } from '../i18n'
import { getDeviceFingerprint } from '../lib/fingerprint'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { usePageActive } from '../app/PageActivityContext'
import { useMediaUpload } from '../MediaUploadContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { consumePublishHandoff, PUBLISH_HANDOFF_EVENT } from '../lib/handoffStore'
import { safeExternalUrl } from '../lib/safeUrl'
import { toast } from './Toast'
import XhsCoverMaker from './XhsCoverMaker'
import XhsDiscoverTab, { type XhsFeedNote } from './XhsDiscoverTab'
import MediaAssetLibrary, {
  MediaAssetPickerModal,
  MediaAuthPreview,
  fmtBytes,
  type MediaAssetItem,
} from './MediaAssetLibrary'
import MuseOneClickCard from './MuseOneClickCard'
import { HelpTipPopover } from './HelpTip'
import { PublishFlowShell, type PublishFlowStepId } from './PublishFlowWizard'
import { AccountPersonaChip, PublishPreflightBar } from './PublishPreflightBar'
import PublishPreflightCard from './PublishPreflightCard'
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
  StatRow,
  StatTile,
  Tabs,
  Textarea,
  fmtNum,
  fmtTime,
} from './ui'

// ---------------------------------------------------------------- 类型定义

type StudioTab = 'editor' | 'assets' | 'ideas' | 'discover' | 'image' | 'parse'
type GenMode = 'both' | 'image' | 'text'
const VIS_PRIVATE = '\u4ec5\u81ea\u5df1\u53ef\u89c1' as const
const VIS_PUBLIC = '\u516c\u5f00\u53ef\u89c1' as const
const VIS_FRIENDS = '\u4ec5\u4e92\u5173\u597d\u53cb\u53ef\u89c1' as const
type Visibility = typeof VIS_PRIVATE | typeof VIS_PUBLIC | typeof VIS_FRIENDS
function visLabel(v: string): string {
  if (v === VIS_PUBLIC) return t('pubHub.vis.publicText')
  if (v === VIS_FRIENDS) return t('pubHub.vis.friendsText')
  if (v === VIS_PRIVATE) return t('pubHub.vis.privateText')
  return v
}

interface ComplianceFinding {
  category: string
  severity: 'high' | 'medium' | 'low' | string
  words: string[]
  suggestion: string
}

interface ComplianceReport {
  ok: boolean
  score: number
  level: 'safe' | 'warn' | 'danger' | string
  findings: ComplianceFinding[]
  hit_count: number
}

interface TitleVariant {
  angle: string
  title: string
}

interface StudioModelItem {
  id: string
  label: string
  provider: string
}

interface XhsDraftItem {
  id: string
  title: string
  content: string
  tags: string[]
  images: (UploadedImageItem | string)[]
  image_prompts: string[]
  visibility: string
  is_original: boolean
  schedule_at: string
  meta?: Record<string, unknown>
  created_at: number
  updated_at: number
}

interface TopicSuggestion {
  id: string
  name: string
  view_num: number
  link?: string
}

interface UploadedImageItem {
  file_id: string
  url: string
  mime?: string
  width?: number
  height?: number
  size_bytes?: number
}

interface XhsIdea {
  id: string
  domain: string
  style: string
  title: string
  hook: string
  points: string[]
  tags: string[]
  status: 'new' | 'used' | 'published' | string
  created_at: number
}

interface XhsImageService {
  id: string
  name: string
  protocol: string
  base_url: string
  api_key_masked: string
  has_api_key: boolean
  model: string
  size: string
  ref_image: string
  is_default: boolean
  created_at: number
  updated_at: number
}

interface XhsPublishRecord {
  id: string
  account_id: string
  title: string
  content: string
  tags: string[]
  images: string[]
  visibility: string
  is_original: boolean
  schedule_at: string
  via: string
  ok: boolean
  note_id: string
  share_link: string
  detail: string
  created_at: number
}

interface NoteStatusResult {
  ok: boolean
  note_id?: string
  scheduled_at?: string
  biz_type?: number | string | null
  title?: string
  privacy_type?: number | null
  detail: string
}

interface ParsedXhsNote {
  itemId: string
  title: string
  desc: string
  cover: string
  url: string
  authorName: string
  authorUid: string
  authorAvatar: string
  tags: string[]
  images: string[]
  likes: number
  favorites: number
  comments: number
  shares: number
  savedToLibrary: boolean
  hint: string
}

const VALID_TABS: StudioTab[] = ['editor', 'assets', 'ideas', 'discover', 'image', 'parse']

function getNoteStyles() {
  return [
    { value: t('pubHub.xhs.st.zhongcao'), label: t('pubHub.xhs.st.zhongcaoL') },
    { value: t('pubHub.xhs.st.clickbait'), label: t('pubHub.xhs.st.clickbaitL') },
    { value: t('pubHub.xhs.st.list'), label: t('pubHub.xhs.st.listL') },
    { value: t('pubHub.xhs.st.story'), label: t('pubHub.xhs.st.storyL') },
    { value: t('pubHub.xhs.st.pitfall'), label: t('pubHub.xhs.st.pitfallL') },
    { value: t('pubHub.xhs.st.compare'), label: t('pubHub.xhs.st.compareL') },
    { value: t('pubHub.xhs.st.tutorial'), label: t('pubHub.xhs.st.tutorialL') },
    { value: t('pubHub.xhs.st.unbox'), label: t('pubHub.xhs.st.unboxL') },
    { value: t('pubHub.xhs.st.bestie'), label: t('pubHub.xhs.st.bestieL') },
    { value: t('pubHub.xhs.st.science'), label: t('pubHub.xhs.st.scienceL') },
  ]
}

function getAudienceOptions() {
  return [
    { value: '', label: t('pubHub.xhs.aud.any') },
    { value: t('pubHub.xhs.aud.worker'), label: t('pubHub.xhs.aud.workerL') },
    { value: t('pubHub.xhs.aud.student'), label: t('pubHub.xhs.aud.studentL') },
    { value: t('pubHub.xhs.aud.solo'), label: t('pubHub.xhs.aud.soloL') },
    { value: t('pubHub.xhs.aud.mom'), label: t('pubHub.xhs.aud.momL') },
    { value: t('pubHub.xhs.aud.beauty'), label: t('pubHub.xhs.aud.beautyL') },
    { value: t('pubHub.xhs.aud.tech'), label: t('pubHub.xhs.aud.techL') },
    { value: t('pubHub.xhs.aud.hustle'), label: t('pubHub.xhs.aud.hustleL') },
  ]
}

function getEmojiLevels() {
  return [
    { value: 'medium', label: t('pubHub.xhs.emoji.med') },
    { value: 'low', label: t('pubHub.xhs.emoji.low') },
    { value: 'rich', label: t('pubHub.xhs.emoji.rich') },
    { value: 'none', label: t('pubHub.xhs.emoji.none') },
  ]
}

function getHotTopicSeeds() {
  return [t('pubHub.xhs.seed1'), t('pubHub.xhs.seed2'), t('pubHub.xhs.seed3'), t('pubHub.xhs.seed4')]
}

function getQuickExtraChips() {
  return [t('pubHub.xhs.chip1'), t('pubHub.xhs.chip2'), t('pubHub.xhs.chip3'), t('pubHub.xhs.chip4'), t('pubHub.xhs.chip5')]
}

const IMG_COUNT_PRESETS = ['0', '3', '6', '9']
const WORD_COUNT_PRESETS = ['150', '300', '600', '1000', '1500']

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

function getIdeaStyles() {
  return [
    { value: t('pubHub.xhs.ideaSt.viral'), label: t('pubHub.xhs.ideaSt.viral') },
    { value: t('pubHub.xhs.ideaSt.guide'), label: t('pubHub.xhs.ideaSt.guide') },
    { value: t('pubHub.xhs.ideaSt.goods'), label: t('pubHub.xhs.ideaSt.goods') },
    { value: t('pubHub.xhs.st.pitfall'), label: t('pubHub.xhs.st.pitfall') },
    { value: t('pubHub.xhs.st.story'), label: t('pubHub.xhs.st.story') },
    { value: t('pubHub.xhs.ideaSt.opinion'), label: t('pubHub.xhs.ideaSt.opinion') },
  ]
}

function getIdeaCounts() {
  return [
    { value: '3', label: t('pubHub.xhs.cnt3') },
    { value: '6', label: t('pubHub.xhs.cnt6') },
    { value: '9', label: t('pubHub.xhs.cnt9') },
    { value: '12', label: t('pubHub.xhs.cnt12') },
  ]
}

function getGenModes(): { value: GenMode; label: string }[] {
  return [
    { value: 'both', label: t('pubHub.xhs.gm.both') },
    { value: 'image', label: t('pubHub.xhs.gm.image') },
    { value: 'text', label: t('pubHub.xhs.gm.text') },
  ]
}

function getImgProtocols() {
  return [
    { value: '', label: t('pubHub.xhs.proto.auto') },
    { value: 'openai', label: t('pubHub.xhs.proto.openai') },
    { value: 'gemini', label: t('pubHub.xhs.proto.gemini') },
    { value: 'sensenova', label: t('pubHub.xhs.proto.sensenova') },
  ]
}

const IMG_MODEL_PRESETS = [
  'gpt-image-1',
  'dall-e-3',
  'gemini-2.5-flash-image',
  'gemini-2.0-flash-preview-image-generation',
  'sensenova-u1.5-lite',
  'sensenova-u1-fast',
]

function safeHttpUrl(raw: unknown): string {
  const s = typeof raw === 'string' ? raw.trim() : ''
  if (!s) return ''
  if (/^https?:\/\//i.test(s)) return s
  if (s.startsWith('//')) return `https:${s}`
  return ''
}

function buildAuthHeaders(): Record<string, string> {
  const h: Record<string, string> = {}
  const tok = getConsoleToken()
  if (tok) h['X-Console-Token'] = tok
  const dfp = getDeviceFingerprint()
  if (dfp) h['X-Device-Fingerprint'] = dfp
  return h
}

function toApiErr(err: unknown, fallback: string): ApiError {
  if (err instanceof ApiError) return err
  const msg = err instanceof Error ? err.message : fallback
  return new ApiError(0, msg, [msg], 'server')
}

function readFileAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const res = typeof reader.result === 'string' ? reader.result : ''
      const comma = res.indexOf(',')
      resolve(comma >= 0 ? res.slice(comma + 1) : res)
    }
    reader.onerror = () => reject(new Error(t('pubHub.xhs.readFileErr', { name: file.name })))
    reader.readAsDataURL(file)
  })
}

function formatDatetimeLocal(dt: Date): string {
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

/** 租户隔离图片安全加载组件：通过认证头拉取图片转 blob URL，绝不在 URL 泄露 Token。 */
function XhsAuthImage(props: { src: string; alt: string; style?: CSSProperties }) {
  useLang()
  const [blobUrl, setBlobUrl] = useState<string>('')
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let active = true
    let created = ''
    setFailed(false)
    setBlobUrl('')
    if (!props.src) return () => {}

    fetch(props.src, {
      method: 'GET',
      headers: buildAuthHeaders(),
      credentials: 'same-origin',
    })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.blob()
      })
      .then((blob) => {
        if (!active) return
        created = URL.createObjectURL(blob)
        setBlobUrl(created)
      })
      .catch(() => {
        if (active) setFailed(true)
      })

    return () => {
      active = false
      if (created) URL.revokeObjectURL(created)
    }
  }, [props.src])

  if (failed) {
    return (
      <div
        style={{
          ...props.style,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: 'var(--bg3)',
          color: 'var(--fg3)',
          fontSize: 11,
        }}
      >
        {t('pubHub.xhs.imgLoadFailed')}
      </div>
    )
  }
  if (!blobUrl) {
    return (
      <div
        style={{
          ...props.style,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: 'var(--bg3)',
          color: 'var(--fg3)',
          fontSize: 11,
        }}
      >
        {t('pubHub.media.loading')}
      </div>
    )
  }
  return <img src={blobUrl} alt={props.alt} style={props.style} />
}

// ---------------------------------------------------------------- 主组件

export default function XhsStudioPanel() {
  const [lang] = useLang()
  const noteStyles = getNoteStyles()
  const audienceOptions = getAudienceOptions()
  const emojiLevels = getEmojiLevels()
  const hotTopicSeeds = getHotTopicSeeds()
  const quickExtraChips = getQuickExtraChips()
  const rewriteActions = getRewriteActions()
  const ideaStyles = getIdeaStyles()
  const ideaCounts = getIdeaCounts()
  const genModes = getGenModes()
  const imgProtocols = getImgProtocols()
  const navigate = useNavigate()
  const { user } = useAuth()
  const pageActive = usePageActive()
  const [searchParams, setSearchParams] = useSearchParams()
  const { accounts, activeAccountId, setActive, loading: accountsLoading } = useAccount()

  const sessionDraft = useMemo(
    () =>
      readSessionDraft<{
        flowStep?: PublishFlowStepId
        noteType?: 'image' | 'video'
        aiTopic?: string
        aiStyle?: string
        aiExtra?: string
        title?: string
        content?: string
        tags?: string[]
        images?: UploadedImageItem[]
        videoAsset?: MediaAssetItem | null
        videoCover?: MediaAssetItem | null
        xhsLocation?: string
        visibility?: Visibility
      }>(user?.id, 'xhs.publish.editor', {}),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )

  const initialTab = (() => {
    const q = (searchParams.get('tab') || '').trim().toLowerCase()
    if (q === 'history') return 'parse'
    return VALID_TABS.includes(q as StudioTab) ? (q as StudioTab) : 'editor'
  })()
  const [tab, setTabState] = useState<StudioTab>(initialTab)
  // 切 Tab 保活：已访问过的子 Tab 常驻挂载（display: none），正在生成/编辑的内容绝不清空
  const [visitedTabs, setVisitedTabs] = useState<Record<string, boolean>>(() => ({ [initialTab]: true }))

  useEffect(() => {
    setVisitedTabs((prev) => (prev[tab] ? prev : { ...prev, [tab]: true }))
  }, [tab])

  useEffect(() => {
    if (!pageActive) return
    const q = (searchParams.get('tab') || '').trim().toLowerCase()
    if (q === 'history') {
      setTabState('parse')
    } else if (VALID_TABS.includes(q as StudioTab)) {
      setTabState(q as StudioTab)
    }
  }, [pageActive, searchParams])

  const setTab = (next: StudioTab) => {
    setTabState(next)
    setSearchParams({ tab: next }, { replace: true })
  }

  // ---------------- 1. 笔记版式 & AI 成稿 & 生图 & 协议发布 ----------------
  const [aiTopic, setAiTopic] = useState(sessionDraft.aiTopic ?? '')
  const [aiStyle, setAiStyle] = useState(() => sessionDraft.aiStyle || t('pubHub.xhs.st.zhongcao'))
  const [aiAudience, setAiAudience] = useState('')
  const [aiEmojiLevel, setAiEmojiLevel] = useState('medium')
  const [aiModelId, setAiModelId] = useState('')
  const [availableModels, setAvailableModels] = useState<StudioModelItem[]>([])
  const [autoGenImages, setAutoGenImages] = useState(false)
  const [aiExtra, setAiExtra] = useState(sessionDraft.aiExtra ?? '')
  const [aiMode, setAiMode] = useState<GenMode>('both')
  const [aiImgCount, setAiImgCount] = useState('6')
  const [aiWords, setAiWords] = useState('300')
  const [aiRefUrl, setAiRefUrl] = useState('')
  const [aiRefText, setAiRefText] = useState('')
  const [aiRefName, setAiRefName] = useState('')
  const [refBoxOpen, setRefBoxOpen] = useState(false)
  const [selectedImgSvcId, setSelectedImgSvcId] = useState('')
  const [genBusy, setGenBusy] = useState(false)
  const [refUploadBusy, setRefUploadBusy] = useState(false)

  // 进阶创作：标题裂变 / 正文改写 / 违禁词体检 / 官方话题联想 / 封面工坊 / 草稿箱
  const [titleVariants, setTitleVariants] = useState<TitleVariant[]>([])
  const [titlesBusy, setTitlesBusy] = useState(false)
  const [rewriteBusy, setRewriteBusy] = useState('')
  const [compliance, setCompliance] = useState<ComplianceReport | null>(null)
  const [complianceBusy, setComplianceBusy] = useState(false)
  const [topicSuggestions, setTopicSuggestions] = useState<TopicSuggestion[]>([])
  const [topicSearchBusy, setTopicSearchBusy] = useState(false)
  const [coverMakerOpen, setCoverMakerOpen] = useState(false)
  const [assetPickerOpen, setAssetPickerOpen] = useState(false)
  const [flowStep, setFlowStep] = useState<PublishFlowStepId>(sessionDraft.flowStep || 'account')
  const [museVideoRendering, setMuseVideoRendering] = useState(false)
  const [noteType, setNoteType] = useState<'image' | 'video'>(sessionDraft.noteType || 'image')
  const [videoAsset, setVideoAsset] = useState<MediaAssetItem | null>(sessionDraft.videoAsset ?? null)
  const [videoCover, setVideoCover] = useState<MediaAssetItem | null>(sessionDraft.videoCover ?? null)
  const [xhsLocation, setXhsLocation] = useState(sessionDraft.xhsLocation ?? '')
  const [videoPickerOpen, setVideoPickerOpen] = useState(false)
  const [videoCoverPickerOpen, setVideoCoverPickerOpen] = useState(false)
  const { enqueueUploads, activeCount: bgUploadCount, setTrayOpen, setTrayMinimized } = useMediaUpload()
  const videoInputRef = useRef<HTMLInputElement | null>(null)
  const [drafts, setDrafts] = useState<XhsDraftItem[]>([])
  const [draftsLoading, setDraftsLoading] = useState(false)
  const [draftsModalOpen, setDraftsModalOpen] = useState(false)
  const [activeDraftId, setActiveDraftId] = useState<string | null>(null)
  const [draftSaveBusy, setDraftSaveBusy] = useState(false)

  const [title, setTitle] = useState(sessionDraft.title ?? '')
  const [content, setContent] = useState(sessionDraft.content ?? '')
  const [tags, setTags] = useState<string[]>(Array.isArray(sessionDraft.tags) ? sessionDraft.tags : [])
  const [tagInput, setTagInput] = useState('')
  const [imagePrompts, setImagePrompts] = useState<string[]>([])
  const [promptGenBusy, setPromptGenBusy] = useState<Record<number, boolean>>({})
  const [batchGenBusy, setBatchGenBusy] = useState(false)
  const [images, setImages] = useState<UploadedImageItem[]>(
    Array.isArray(sessionDraft.images) ? sessionDraft.images : [],
  )

  const [previewIdx, setPreviewIdx] = useState(0)
  const [previewExpanded, setPreviewExpanded] = useState(false)

  const [visibility, setVisibility] = useState<Visibility>(sessionDraft.visibility || VIS_PRIVATE)

  // 自动持久化编辑中笔记草稿（按当前租户 userId 隔离，切换 Tab / 刷新页面不丢失）
  useEffect(() => {
    writeSessionDraft(user?.id, 'xhs.publish.editor', {
      flowStep,
      noteType,
      aiTopic,
      aiStyle,
      aiExtra,
      title,
      content,
      tags,
      images,
      videoAsset,
      videoCover,
      xhsLocation,
      visibility,
    })
  }, [user?.id, flowStep, noteType, aiTopic, aiStyle, aiExtra, title, content, tags, images, videoAsset, videoCover, xhsLocation, visibility])

  // 接收来自「AI 自动剪辑工坊」或其他模块的小红书一键投递交接包
  useEffect(() => {
    let cancelled = false
    const applyHandoff = () => {
      const h = consumePublishHandoff(user?.id, 'xiaohongshu')
      if (!h) return
      setTabState('editor')
      if (h.title) {
        setTitle(h.title.slice(0, 50))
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
        toast.success(t('pubHub.xhs.handoffCopy', { source: h.sourceLabel }))
        return
      }

      const expectedKind: 'video' | 'image' = h.mediaType === 'images' ? 'image' : 'video'
      if (h.mediaType === 'video') setNoteType('video')
      else if (h.mediaType === 'images') setNoteType('image')

      const makeFallback = (id: string, kind: 'video' | 'image'): MediaAssetItem => ({
        id,
        kind,
        title: h.title || id,
        tags: [],
        source: h.source || 'auto_edit',
        source_platform: 'xiaohongshu',
        mime: kind === 'video' ? 'video/mp4' : 'image/jpeg',
        size_bytes: 0,
        url: `/api/media_assets/${encodeURIComponent(id)}/file`,
        created_at: Math.floor(Date.now() / 1000),
      })

      const applyResolved = (resolved: MediaAssetItem[], cover: MediaAssetItem | null) => {
        const isVideo =
          h.mediaType === 'video' ||
          (h.mediaType !== 'images' && resolved.some((m) => m.kind === 'video'))
        if (isVideo) {
          setNoteType('video')
          if (resolved[0]) setVideoAsset(resolved[0])
          if (cover) setVideoCover(cover)
        } else if (resolved.length > 0) {
          setNoteType('image')
          const mapped: UploadedImageItem[] = resolved.slice(0, 18).map((a) => ({
            file_id: a.id,
            url: a.url,
            mime: a.mime,
            width: a.width,
            height: a.height,
            size_bytes: a.size_bytes,
          }))
          setImages(mapped)
          setPreviewIdx(0)
        }
        toast.success(t('pubHub.dy.handoffMedia', { source: h.sourceLabel, mediaKind: isVideo ? t('pubHub.gen.mediaVideo') : t('pubHub.gen.mediaImageText') }))
      }

      void api
        .get<{ ok?: boolean; items?: MediaAssetItem[] }>('/api/media_assets', { limit: 200 })
        .then((res) => {
          if (cancelled) return
          const byId = new Map((Array.isArray(res?.items) ? res.items : []).map((it) => [it.id, it]))
          const resolved = rawIds.map((id) => byId.get(id) ?? makeFallback(id, expectedKind))
          const cover = coverId ? byId.get(coverId) ?? makeFallback(coverId, 'image') : null
          applyResolved(resolved, cover)
        })
        .catch(() => {
          if (cancelled) return
          const fallbackList = rawIds.map((id) => makeFallback(id, expectedKind))
          const cover = coverId ? makeFallback(coverId, 'image') : null
          applyResolved(fallbackList, cover)
        })
    }
    applyHandoff()
    window.addEventListener(PUBLISH_HANDOFF_EVENT, applyHandoff)
    return () => {
      cancelled = true
      window.removeEventListener(PUBLISH_HANDOFF_EVENT, applyHandoff)
    }
  }, [user?.id])
  const [isOriginal, setIsOriginal] = useState(true)
  const [scheduleEnabled, setScheduleEnabled] = useState(false)
  const [scheduleAt, setScheduleAt] = useState('')
  const [pubBusy, setPubBusy] = useState(false)
  const [pubResult, setPubResult] = useState<{
    ok: boolean
    detail: string
    note_id?: string
    share_link?: string
    scheduled_at?: string
  } | null>(null)
  const [editorErr, setEditorErr] = useState<ApiError | null>(null)

  const imgInputRef = useRef<HTMLInputElement | null>(null)
  const refFileInputRef = useRef<HTMLInputElement | null>(null)
  const svcRefImgInputRef = useRef<HTMLInputElement | null>(null)

  // ---------------- 2. 思路获取 & 历史 ----------------
  const [ideaDomain, setIdeaDomain] = useState('')
  const [ideaStyle, setIdeaStyle] = useState(() => t('pubHub.xhs.ideaSt.viral'))
  const [ideaCount, setIdeaCount] = useState('6')
  const [ideaExtra, setIdeaExtra] = useState('')
  const [ideaStatusFilter, setIdeaStatusFilter] = useState<'all' | 'new' | 'used' | 'published'>('all')
  const [ideaStyleFilter, setIdeaStyleFilter] = useState('')
  const [ideaSearch, setIdeaSearch] = useState('')
  const [ideas, setIdeas] = useState<XhsIdea[]>([])
  const [ideasLoading, setIdeasLoading] = useState(false)
  const [ideasGenBusy, setIdeasGenBusy] = useState(false)
  const [ideasErr, setIdeasErr] = useState<ApiError | null>(null)

  // ---------------- 3. 生图服务配置 ----------------
  const [imageServices, setImageServices] = useState<XhsImageService[]>([])
  const [imgSvcLoading, setImgSvcLoading] = useState(false)
  const [imgSvcErr, setImgSvcErr] = useState<ApiError | null>(null)
  const [svcModalOpen, setSvcModalOpen] = useState(false)
  const [svcEditId, setSvcEditId] = useState<string | null>(null)
  const [svcName, setSvcName] = useState('')
  const [svcProtocol, setSvcProtocol] = useState('')
  const [svcBaseUrl, setSvcBaseUrl] = useState('')
  const [svcModel, setSvcModel] = useState('')
  const [svcApiKey, setSvcApiKey] = useState('')
  const [svcSize, setSvcSize] = useState('')
  const [svcRefImage, setSvcRefImage] = useState('')
  const [svcSaveBusy, setSvcSaveBusy] = useState(false)
  const [svcRefUploadBusy, setSvcRefUploadBusy] = useState(false)
  const [svcTestingIds, setSvcTestingIds] = useState<Record<string, boolean>>({})
  const [svcTestResults, setSvcTestResults] = useState<
    Record<string, { ok: boolean; latency_ms: number; size_kb?: number; error?: string }>
  >({})

  // ---------------- 5. 链接解析 & 发布记录 ----------------
  const [parseTarget, setParseTarget] = useState('')
  const [parseSaveLib, setParseSaveLib] = useState(true)
  const [parseBusy, setParseBusy] = useState(false)
  const [parseErr, setParseErr] = useState<ApiError | null>(null)
  const [parsedNote, setParsedNote] = useState<ParsedXhsNote | null>(null)

  const [history, setHistory] = useState<XhsPublishRecord[]>([])
  const [historyLoading, setHistoryLoading] = useState(false)
  const [historyErr, setHistoryErr] = useState<ApiError | null>(null)
  const [checkNoteId, setCheckNoteId] = useState('')
  const [noteStatusBusy, setNoteStatusBusy] = useState(false)
  const [noteStatusRes, setNoteStatusRes] = useState<NoteStatusResult | null>(null)

  const activeAccount =
    accounts.find((a) => a.account_id === activeAccountId) ?? accounts[0] ?? null
  const xhsAccountName = (a?: typeof activeAccount): string => {
    if (!a) return t('pubHub.xhs.myAccount')
    const nick = (a.profile?.nickname || '').trim()
    if (nick) return nick
    const lbl = (a.label || '').trim()
    if (lbl && lbl !== a.account_id) return lbl
    return lbl || a.account_id
  }

  useEffect(() => {
    if (images.length === 0) setPreviewIdx(0)
    else if (previewIdx >= images.length) setPreviewIdx(images.length - 1)
  }, [images.length, previewIdx])

  // 数据加载器
  const loadIdeas = useCallback(async () => {
    setIdeasLoading(true)
    setIdeasErr(null)
    try {
      const res = await api.get<{ ok: boolean; ideas?: XhsIdea[] }>(
        '/api/platforms/xiaohongshu/studio/ideas',
      )
      setIdeas(Array.isArray(res.ideas) ? res.ideas : [])
    } catch (e) {
      setIdeasErr(toApiErr(e, t('pubHub.xhs.loadIdeasErr')))
    } finally {
      setIdeasLoading(false)
    }
  }, [])

  const loadImageServices = useCallback(async () => {
    setImgSvcLoading(true)
    setImgSvcErr(null)
    try {
      const res = await api.get<{ ok: boolean; services?: XhsImageService[] }>(
        '/api/platforms/xiaohongshu/image_services',
      )
      const list = Array.isArray(res.services) ? res.services : []
      setImageServices(list)
      setSelectedImgSvcId((prev) => {
        if (prev && list.some((s) => s.id === prev)) return prev
        return list[0]?.id || ''
      })
    } catch (e) {
      setImgSvcErr(toApiErr(e, t('pubHub.xhs.loadImgSvcErr')))
    } finally {
      setImgSvcLoading(false)
    }
  }, [])

  const loadHistory = useCallback(async () => {
    setHistoryLoading(true)
    setHistoryErr(null)
    try {
      const res = await api.get<{ ok: boolean; records?: XhsPublishRecord[] }>(
        '/api/platforms/xiaohongshu/publish/history',
      )
      setHistory(Array.isArray(res.records) ? res.records : [])
    } catch (e) {
      setHistoryErr(toApiErr(e, t('pubHub.xhs.loadHistErr')))
    } finally {
      setHistoryLoading(false)
    }
  }, [])

  const loadDrafts = useCallback(async () => {
    setDraftsLoading(true)
    try {
      const res = await api.get<{ ok: boolean; drafts?: XhsDraftItem[] }>(
        '/api/platforms/xiaohongshu/studio/drafts',
      )
      setDrafts(Array.isArray(res.drafts) ? res.drafts : [])
    } catch {
      // 草稿箱加载失败不阻塞主编辑流
    } finally {
      setDraftsLoading(false)
    }
  }, [])

  const loadModels = useCallback(async () => {
    try {
      const res = await api.get<{ ok: boolean; models?: StudioModelItem[] }>(
        '/api/platforms/xiaohongshu/studio/models',
      )
      setAvailableModels(Array.isArray(res.models) ? res.models : [])
    } catch {}
  }, [])

  useEffect(() => {
    void loadImageServices()
    void loadDrafts()
    void loadModels()
  }, [loadImageServices, loadDrafts, loadModels])

  useEffect(() => {
    if (tab === 'ideas') void loadIdeas()
    if (tab === 'image') void loadImageServices()
    if (tab === 'parse') void loadHistory()
  }, [tab, loadIdeas, loadImageServices, loadHistory])

  // ---------------- 动作：AI 成稿 & 参考文件上传 ----------------

  const handleUploadRefFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    if (file.size > 3 * 1024 * 1024) {
      toast.warn(t('pubHub.xhs.refTooBig'))
      return
    }
    setRefUploadBusy(true)
    setEditorErr(null)
    try {
      const data_b64 = await readFileAsBase64(file)
      const data = await api.post<{ ok?: boolean; text?: string; name?: string; error?: string }>(
        '/api/platforms/xiaohongshu/studio/upload_ref',
        { filename: file.name, data_b64 },
        undefined,
        30000,
      )
      if (data.ok === false) throw new Error(data.error || t('pubHub.xhs.uploadParseErr'))
      setAiRefText(String(data.text || ''))
      setAiRefName(String(data.name || file.name))
      setRefBoxOpen(true)
      toast.success(t('pubHub.xhs.refParsed', { name: data.name || file.name }))
    } catch (err) {
      setEditorErr(toApiErr(err, t('pubHub.xhs.refParseErr')))
    } finally {
      setRefUploadBusy(false)
    }
  }

  const handleGenerateNote = async () => {
    const topicTrim = aiTopic.trim()
    if (!topicTrim) {
      toast.warn(t('pubHub.xhs.needNoteTopic'))
      return
    }
    const rawImg = aiImgCount.trim() === '' ? 6 : Number(aiImgCount)
    const parsedImgCount = Number.isFinite(rawImg) ? Math.max(0, Math.min(10, Math.trunc(rawImg))) : 6
    const rawWords = aiWords.trim() === '' ? 300 : Number(aiWords)
    const parsedWords = Number.isFinite(rawWords) ? Math.max(50, Math.min(2000, Math.trunc(rawWords))) : 300

    setGenBusy(true)
    setEditorErr(null)
    try {
      const res = await api.post<{
        ok: boolean
        parsed?: { title?: string; content?: string; tags?: string[]; images?: string[] }
        compliance?: ComplianceReport
        used_llm?: boolean
        model?: string
        warn?: string
      }>(
        '/api/platforms/xiaohongshu/studio/generate',
        {
          topic: topicTrim,
          style: aiStyle,
          audience: aiAudience,
          emoji_level: aiEmojiLevel,
          extra: aiExtra.trim(),
          ref_url: aiRefUrl.trim(),
          ref_text: aiRefText.trim(),
          gen_mode: aiMode,
          img_count: parsedImgCount,
          content_words: parsedWords,
          model_id: aiModelId,
        },
        undefined,
        90000,
      )
      const p = res.parsed || {}
      const nextPrompts = Array.isArray(p.images) ? p.images.filter(Boolean).slice(0, 10) : []
      if (p.title) setTitle(p.title)
      if (p.content) setContent(p.content)
      if (Array.isArray(p.tags)) setTags(p.tags.filter(Boolean).slice(0, 10))
      setImagePrompts(nextPrompts)
      setTitleVariants([])
      if (res.compliance) setCompliance(res.compliance)
      if (res.warn) toast.warn(res.warn, { title: t('pubHub.xhs.draftedWithWarn') })
      else {
        toast.success(
          res.used_llm
            ? t('pubHub.xhs.draftedByModel', { model: res.model ? ` (${res.model})` : '' })
            : t('pubHub.xhs.draftedByTpl'),
          { title: t('pubHub.xhs.draftedTitle') },
        )
      }
      if (autoGenImages && aiMode !== 'text' && nextPrompts.length > 0 && imageServices.length > 0) {
        void handleGenAllImages(nextPrompts)
      }
    } catch (err) {
      setEditorErr(toApiErr(err, t('pubHub.xhs.genNoteErr')))
    } finally {
      setGenBusy(false)
    }
  }

  // ---------------- 动作：标题裂变 / 正文改写 / 违禁词体检 / 官方话题联想 / 草稿箱 ----------------

  const handleGenTitleVariants = async () => {
    const seed = aiTopic.trim() || title.trim()
    if (!seed && !content.trim()) {
      toast.warn(t('pubHub.xhs.needInputTitles'))
      return
    }
    setTitlesBusy(true)
    setEditorErr(null)
    try {
      const r = await api.post<{ ok: boolean; titles?: TitleVariant[]; used_llm?: boolean }>(
        '/api/platforms/xiaohongshu/studio/titles',
        { topic: seed, content: content.trim(), style: aiStyle, count: 5 },
        undefined,
        60000,
      )
      const arr = Array.isArray(r.titles) ? r.titles : []
      setTitleVariants(arr)
      if (arr.length) toast.success(t('pubHub.xhs.titlesDone', { n: arr.length }))
    } catch (err) {
      setEditorErr(toApiErr(err, t('pubHub.xhs.titlesErr')))
    } finally {
      setTitlesBusy(false)
    }
  }

  const handleRewriteContent = async (mode: string) => {
    if (!content.trim()) {
      toast.warn(t('pubHub.xhs.needBodyRewrite'))
      return
    }
    setRewriteBusy(mode)
    setEditorErr(null)
    try {
      const r = await api.post<{
        ok: boolean
        content?: string
        compliance?: ComplianceReport
        used_llm?: boolean
      }>(
        '/api/platforms/xiaohongshu/studio/rewrite',
        { title: title.trim(), content: content.trim(), mode },
        undefined,
        90000,
      )
      if (r.content) setContent(r.content)
      if (r.compliance) setCompliance(r.compliance)
      toast.success(t('pubHub.xhs.rewriteOk'))
    } catch (err) {
      setEditorErr(toApiErr(err, t('pubHub.xhs.rewriteErr')))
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
      const r = await api.post<ComplianceReport>(
        '/api/platforms/xiaohongshu/studio/compliance',
        { title: title.trim(), content: content.trim(), tags },
      )
      setCompliance(r)
      if (r.level === 'safe') toast.success(t('pubHub.dy.compClean', { score: r.score }))
      else toast.warn(t('pubHub.xhs.compHits', { score: r.score, hits: r.hit_count }), { title: t('pubHub.xhs.suggestFixSens') })
    } catch (err) {
      setEditorErr(toApiErr(err, t('pubHub.xhs.compErr')))
    } finally {
      setComplianceBusy(false)
    }
  }

  const handleSearchTopics = async () => {
    const kw = (tagInput.trim() || aiTopic.trim() || title.trim()).replace(/^#+/, '').slice(0, 24)
    if (!kw) {
      toast.warn(t('pubHub.xhs.needTagKw'))
      return
    }
    setTopicSearchBusy(true)
    setEditorErr(null)
    try {
      const r = await api.get<{ ok: boolean; topics?: TopicSuggestion[]; error?: string }>(
        '/api/platforms/xiaohongshu/protocol/topics',
        { keyword: kw, account_id: activeAccount?.account_id || '' },
        45000,
      )
      if (r.ok === false) {
        toast.warn(r.error || t('pubHub.xhs.topicSuggestUnavail'))
      } else {
        const list = Array.isArray(r.topics) ? r.topics : []
        setTopicSuggestions(list)
        if (list.length === 0) toast.warn(t('pubHub.xhs.topicSuggestEmpty', { kw }))
        else toast.success(t('pubHub.xhs.topicSuggestOk', { n: list.length }))
      }
    } catch (err) {
      setEditorErr(toApiErr(err, t('pubHub.xhs.topicSuggestErr')))
    } finally {
      setTopicSearchBusy(false)
    }
  }

  const handleSaveDraft = async () => {
    if (!title.trim() && !content.trim() && images.length === 0) {
      toast.warn(t('pubHub.xhs.emptyDraft'))
      return
    }
    setDraftSaveBusy(true)
    try {
      const r = await api.post<{ ok: boolean; draft?: XhsDraftItem }>(
        '/api/platforms/xiaohongshu/studio/drafts',
        {
          id: activeDraftId,
          title: title.trim() || aiTopic.trim() || t('pubHub.xhs.untitledDraftName'),
          content: content.trim(),
          tags,
          images,
          image_prompts: imagePrompts,
          visibility,
          is_original: isOriginal,
          schedule_at: scheduleEnabled ? scheduleAt : '',
          meta: {
            topic: aiTopic,
            style: aiStyle,
            audience: aiAudience,
            emoji_level: aiEmojiLevel,
            gen_mode: aiMode,
            note_type: noteType,
            video_asset: videoAsset,
            video_cover: videoCover,
            location: xhsLocation,
          },
        },
      )
      if (r.draft?.id) setActiveDraftId(r.draft.id)
      toast.success(activeDraftId ? t('pubHub.xhs.draftUpdated') : t('pubHub.xhs.draftSaved'))
      void loadDrafts()
    } catch (err) {
      setEditorErr(toApiErr(err, t('pubHub.dy.draftSaveFailed')))
    } finally {
      setDraftSaveBusy(false)
    }
  }

  const handleLoadDraft = (d: XhsDraftItem) => {
    setActiveDraftId(d.id)
    setTitle(d.title || '')
    setContent(d.content || '')
    setTags(Array.isArray(d.tags) ? d.tags.filter(Boolean).slice(0, 10) : [])
    setImagePrompts(Array.isArray(d.image_prompts) ? d.image_prompts.filter(Boolean).slice(0, 10) : [])
    const normalizedImgs: UploadedImageItem[] = (Array.isArray(d.images) ? d.images : [])
      .map((im) => {
        if (typeof im === 'string') {
          const fid = im.split('/').pop() || im
          return { file_id: fid, url: im }
        }
        return im && typeof im === 'object' && im.url ? im : null
      })
      .filter((x): x is UploadedImageItem => Boolean(x))
    setImages(normalizedImgs)
    if (d.visibility === VIS_PUBLIC || d.visibility === VIS_FRIENDS || d.visibility === VIS_PRIVATE) {
      setVisibility(d.visibility)
    }
    setIsOriginal(Boolean(d.is_original))
    setScheduleEnabled(Boolean(d.schedule_at))
    setScheduleAt(d.schedule_at || '')
    if (d.meta && typeof d.meta === 'object') {
      if (typeof d.meta.topic === 'string' && d.meta.topic) setAiTopic(d.meta.topic)
      if (typeof d.meta.style === 'string' && d.meta.style) setAiStyle(d.meta.style)
      if (typeof d.meta.audience === 'string') setAiAudience(d.meta.audience)
      if (typeof d.meta.emoji_level === 'string' && d.meta.emoji_level) setAiEmojiLevel(d.meta.emoji_level)
      if (d.meta.note_type === 'video' || d.meta.note_type === 'image') setNoteType(d.meta.note_type)
      if (d.meta.video_asset && typeof d.meta.video_asset === 'object') {
        setVideoAsset(d.meta.video_asset as MediaAssetItem)
      } else {
        setVideoAsset(null)
      }
      if (d.meta.video_cover && typeof d.meta.video_cover === 'object') {
        setVideoCover(d.meta.video_cover as MediaAssetItem)
      } else {
        setVideoCover(null)
      }
      if (typeof d.meta.location === 'string') setXhsLocation(d.meta.location)
    }
    setCompliance(null)
    setTitleVariants([])
    setDraftsModalOpen(false)
    toast.success(t('pubHub.dy.draftLoaded', { title: d.title || t('pubHub.dy.untitled') }))
  }

  const handleDeleteDraft = async (did: string) => {
    try {
      await api.del(`/api/platforms/xiaohongshu/studio/drafts/${encodeURIComponent(did)}`)
      setDrafts((prev) => prev.filter((x) => x.id !== did))
      if (activeDraftId === did) setActiveDraftId(null)
      toast.success(t('pubHub.dy.draftDeleted'))
    } catch (err) {
      setEditorErr(toApiErr(err, t('pubHub.dy.draftDeleteFailed')))
    }
  }

  // ---------------- 动作：单张 / 批量 AI 配图生成 ----------------

  const handleGenSingleImage = async (idx: number, promptText: string) => {
    const p = promptText.trim()
    if (!p) return
    if (imageServices.length === 0) {
      toast.warn(t('pubHub.xhs.needImgSvc'))
      setTab('image')
      return
    }
    setPromptGenBusy((prev) => ({ ...prev, [idx]: true }))
    setEditorErr(null)
    try {
      const res = await api.post<{ ok: boolean; item?: UploadedImageItem; model?: string }>(
        '/api/platforms/xiaohongshu/studio/imggen',
        {
          prompt: p,
          image_service_id: selectedImgSvcId,
          ref_image: images[0]?.url || '',
        },
        undefined,
        180000,
      )
      if (res.item) {
        setImages((prev) => [...prev, res.item!].slice(0, 18))
        toast.success(t('pubHub.xhs.imgGenOneOk', { n: idx + 1 }))
      }
    } catch (err) {
      setEditorErr(toApiErr(err, t('pubHub.xhs.imgGenOneErr', { n: idx + 1 })))
    } finally {
      setPromptGenBusy((prev) => ({ ...prev, [idx]: false }))
    }
  }

  const handleGenAllImages = async (overridePrompts?: string[]) => {
    const promptsToRun = overridePrompts ?? imagePrompts
    if (!promptsToRun.length) return
    if (imageServices.length === 0) {
      toast.warn(t('pubHub.xhs.needImgSvc'))
      setTab('image')
      return
    }
    setBatchGenBusy(true)
    setEditorErr(null)
    let okCount = 0
    let firstRef = images[0]?.url || ''
    try {
      for (let i = 0; i < promptsToRun.length; i++) {
        const promptText = promptsToRun[i]?.trim()
        if (!promptText) continue
        setPromptGenBusy((prev) => ({ ...prev, [i]: true }))
        try {
          const res = await api.post<{ ok: boolean; item?: UploadedImageItem }>(
            '/api/platforms/xiaohongshu/studio/imggen',
            {
              prompt: promptText,
              image_service_id: selectedImgSvcId,
              ref_image: firstRef,
            },
            undefined,
            180000,
          )
          if (res.item) {
            okCount += 1
            if (!firstRef) firstRef = res.item.url
            setImages((prev) => [...prev, res.item!].slice(0, 18))
          }
        } catch (err) {
          setEditorErr(toApiErr(err, t('pubHub.xhs.imgGenBatchAbort', { n: i + 1 })))
          break
        } finally {
          setPromptGenBusy((prev) => ({ ...prev, [i]: false }))
        }
      }
      if (okCount > 0) toast.success(t('pubHub.xhs.imgGenBatchOk', { n: okCount }))
    } finally {
      setBatchGenBusy(false)
    }
  }

  // ---------------- 动作：标签、图片、复制导出与协议发布 ----------------

  const addTag = () => {
    const clean = tagInput.trim().replace(/^#+/, '')
    if (!clean) return
    if (tags.includes(clean)) {
      setTagInput('')
      return
    }
    if (tags.length >= 10) {
      toast.warn(t('pubHub.xhs.maxTags'))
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

  const handleUploadImages = (e: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || [])
    e.target.value = ''
    if (!files.length) return
    setEditorErr(null)
    const remaining = Math.max(1, 18 - images.length)
    enqueueUploads(files.slice(0, remaining), {
      source: 'xhs_upload',
      sourcePlatform: 'xiaohongshu',
      tags: [t('pubHub.plat.xhs'), t('pubHub.xhs.tagImgAsset')],
      restrictKind: 'image',
      onAssetReady: (a) => {
        const mapped: UploadedImageItem = {
          file_id: a.id,
          url: a.url,
          mime: a.mime,
          width: a.width,
          height: a.height,
          size_bytes: a.size_bytes,
        }
        setImages((prev) =>
          prev.some((x) => x.file_id === mapped.file_id || x.url === mapped.url)
            ? prev
            : [...prev, mapped].slice(0, 18),
        )
      },
    })
  }

  const moveImage = (idx: number, dir: -1 | 1) => {
    const next = idx + dir
    if (next < 0 || next >= images.length) return
    setImages((prev) => {
      const copy = [...prev]
      const tmp = copy[idx]
      copy[idx] = copy[next]
      copy[next] = tmp
      return copy
    })
    setPreviewIdx(next)
  }

  const removeImage = (idx: number) => {
    const item = images[idx]
    setImages((prev) => prev.filter((_, i) => i !== idx))
    if (item?.file_id && !item.file_id.startsWith('ma_')) {
      void api.del(`/api/platforms/xiaohongshu/media/${encodeURIComponent(item.file_id)}`).catch(() => {})
    }
  }

  const handleExportJson = () => {
    const payload = {
      platform: 'xiaohongshu',
      title: title.trim(),
      content: content.trim(),
      tags,
      images: images.map((i) => i.url),
      image_prompts: imagePrompts,
      visibility,
      is_original: isOriginal,
      schedule_at: scheduleEnabled ? scheduleAt.trim() : '',
      exported_at: new Date().toISOString(),
    }
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `xhs_note_${Date.now()}.json`
    a.click()
    URL.revokeObjectURL(url)
    toast.success(t('pubHub.xhs.exportJsonOk'))
  }

  const handleUploadXhsVideo = (e: ChangeEvent<HTMLInputElement>) => {
    // 必须先拷贝 FileList 再清空 input.value，否则实时 FileList 被置空导致上传无反应
    const files = Array.from(e.target.files || [])
    e.target.value = ''
    if (files.length === 0) return
    setEditorErr(null)
    enqueueUploads(files.slice(0, 1), {
      source: 'xhs_upload',
      sourcePlatform: 'xiaohongshu',
      tags: [t('pubHub.plat.xhs'), t('pubHub.xhs.typeVideoNote')],
      restrictKind: 'video',
      onAssetReady: (asset) => {
        if (asset.kind === 'video') {
          setVideoAsset(asset)
        }
      },
    })
  }

  const handlePublish = async () => {
    setEditorErr(null)
    setPubResult(null)
    if (!title.trim() && !content.trim()) {
      toast.warn(t('pubHub.xhs.needTitleOrBody'))
      return
    }
    if (noteType === 'video') {
      if (!videoAsset) {
        toast.warn(t('pubHub.xhs.needVideoAsset'))
        return
      }
    } else if (images.length === 0) {
      toast.warn(t('pubHub.xhs.needOneImage'))
      return
    }
    if (!activeAccount) {
      toast.warn(t('pubHub.xhs.needBindLogin'))
      navigate('/user/accounts/xiaohongshu')
      return
    }
    setPubBusy(true)
    try {
      const res = await api.post<{
        ok: boolean
        need_verify?: boolean
        detail?: string
        note_id?: string
        share_link?: string
        scheduled_at?: string
      }>(
        '/api/platforms/xiaohongshu/publish',
        {
          account_id: activeAccount.account_id,
          note_type: noteType,
          title: title.trim(),
          content: content.trim(),
          images: noteType === 'image' ? images.map((im) => im.url) : [],
          video: noteType === 'video' ? videoAsset?.url || '' : '',
          cover_image: noteType === 'video' ? videoCover?.url || '' : '',
          location: xhsLocation.trim(),
          tags,
          visibility,
          is_original: isOriginal,
          schedule_at: scheduleEnabled ? scheduleAt.trim() : '',
        },
        undefined,
        180000,
      )
      setPubResult({
        ok: Boolean(res.ok),
        detail: localizeApiError(res.detail) || (res.ok ? t('pubHub.xhs.pubOk') : t('pubHub.xhs.pubFail')),
        note_id: res.note_id || '',
        share_link: res.share_link || '',
        scheduled_at: res.scheduled_at || '',
      })
      if (res.ok) toast.success(localizeApiError(res.detail) || t('pubHub.xhs.xhsPubOk'), { title: t('pubHub.xhs.pubDoneTitle') })
      else toast.warn(localizeApiError(res.detail) || t('pubHub.xhs.pubRejected'), { title: res.need_verify ? t('pubHub.dy.resVerify') : t('pubHub.xhs.pubNotOk') })
    } catch (err) {
      setEditorErr(toApiErr(err, t('pubHub.xhs.pubReqErr')))
    } finally {
      setPubBusy(false)
    }
  }

  // ---------------- 动作：选题思路库 ----------------

  const handleGenerateIdeas = async () => {
    setIdeasGenBusy(true)
    setIdeasErr(null)
    try {
      const res = await api.post<{
        ok: boolean
        ideas?: XhsIdea[]
        filtered?: number
        warn?: string
      }>(
        '/api/platforms/xiaohongshu/studio/ideas',
        {
          domain: ideaDomain.trim(),
          style: ideaStyle,
          count: Math.max(1, Math.min(12, Number(ideaCount) || 6)),
          extra: ideaExtra.trim(),
        },
        undefined,
        90000,
      )
      const added = res.ideas?.length ?? 0
      const filtered = res.filtered ?? 0
      toast.success(
        t('pubHub.xhs.ideasAdded', { added, dedup: filtered > 0 ? t('pubHub.xhs.ideasDedup', { n: filtered }) : '' }),
        { title: t('pubHub.xhs.ideasDoneTitle') },
      )
      if (res.warn) toast.warn(res.warn)
      await loadIdeas()
    } catch (err) {
      setIdeasErr(toApiErr(err, t('pubHub.xhs.ideasErr')))
    } finally {
      setIdeasGenBusy(false)
    }
  }

  const handleUseIdea = async (idea: XhsIdea) => {
    setAiTopic(idea.title)
    const pts = idea.points.length
      ? t('pubHub.xhs.ideaExtraTpl', { hook: idea.hook, points: idea.points.join('\n- ') })
      : idea.hook
    setAiExtra(pts)
    if (idea.tags.length) setTags(idea.tags.slice(0, 10))
    setTab('editor')
    toast.success(t('pubHub.xhs.ideaApplied', { title: idea.title }))
    if (idea.status === 'new') {
      try {
        await api.post(`/api/platforms/xiaohongshu/studio/ideas/${encodeURIComponent(idea.id)}/mark`, {
          status: 'used',
        })
        setIdeas((prev) => prev.map((x) => (x.id === idea.id ? { ...x, status: 'used' } : x)))
      } catch {}
    }
  }

  const handleMarkIdea = async (ideaId: string, status: 'new' | 'used' | 'published') => {
    try {
      await api.post(`/api/platforms/xiaohongshu/studio/ideas/${encodeURIComponent(ideaId)}/mark`, {
        status,
      })
      setIdeas((prev) => prev.map((x) => (x.id === ideaId ? { ...x, status } : x)))
    } catch (err) {
      setIdeasErr(toApiErr(err, t('pubHub.xhs.ideaStatusErr')))
    }
  }

  const handleDeleteIdea = async (ideaId: string) => {
    try {
      await api.del(`/api/platforms/xiaohongshu/studio/ideas/${encodeURIComponent(ideaId)}`)
      setIdeas((prev) => prev.filter((x) => x.id !== ideaId))
      toast.success(t('pubHub.xhs.ideaDeleted'))
    } catch (err) {
      setIdeasErr(toApiErr(err, t('pubHub.xhs.ideaDeleteErr')))
    }
  }

  const filteredIdeas = useMemo(() => {
    const q = ideaSearch.trim().toLowerCase()
    return ideas.filter((it) => {
      if (ideaStatusFilter !== 'all' && it.status !== ideaStatusFilter) return false
      if (ideaStyleFilter && it.style !== ideaStyleFilter) return false
      if (q) {
        const hay = `${it.title} ${it.hook} ${it.domain} ${it.points.join(' ')} ${it.tags.join(' ')}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [ideas, ideaStatusFilter, ideaStyleFilter, ideaSearch])

  // ---------------- 动作：生图服务 CRUD & 测活 ----------------

  const openNewImgSvc = () => {
    setSvcEditId(null)
    setSvcName('')
    setSvcProtocol('')
    setSvcBaseUrl('https://api.openai.com')
    setSvcModel('gpt-image-1')
    setSvcApiKey('')
    setSvcSize('')
    setSvcRefImage('')
    setSvcModalOpen(true)
  }

  const openEditImgSvc = (s: XhsImageService) => {
    setSvcEditId(s.id)
    setSvcName(s.name)
    setSvcProtocol(s.protocol)
    setSvcBaseUrl(s.base_url)
    setSvcModel(s.model)
    setSvcApiKey('')
    setSvcSize(s.size)
    setSvcRefImage(s.ref_image)
    setSvcModalOpen(true)
  }

  const handleUploadSvcRefImg = async (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0]
    e.target.value = ''
    if (!f) return
    if (f.size > 7 * 1024 * 1024) {
      toast.warn(t('pubHub.xhs.refImgLimit'))
      return
    }
    setSvcRefUploadBusy(true)
    try {
      const data_b64 = await readFileAsBase64(f)
      const data = await api.post<{ ok?: boolean; items?: UploadedImageItem[] }>(
        '/api/platforms/xiaohongshu/media/upload',
        { filename: f.name, data_b64 },
        undefined,
        30000,
      )
      if (data.items?.[0]?.url) {
        setSvcRefImage(data.items[0].url)
        toast.success(t('pubHub.xhs.refImgOk'))
      }
    } catch (err) {
      setImgSvcErr(toApiErr(err, t('pubHub.xhs.refImgErr')))
    } finally {
      setSvcRefUploadBusy(false)
    }
  }

  const handleSaveImgSvc = async () => {
    if (!svcBaseUrl.trim() || !svcModel.trim()) {
      toast.warn(t('pubHub.xhs.needUrlModel'))
      return
    }
    setSvcSaveBusy(true)
    setImgSvcErr(null)
    try {
      await api.post('/api/platforms/xiaohongshu/image_services', {
        id: svcEditId,
        name: svcName.trim() || svcModel.trim(),
        protocol: svcProtocol,
        base_url: svcBaseUrl.trim(),
        api_key: svcApiKey.trim(),
        model: svcModel.trim(),
        size: svcSize.trim(),
        ref_image: svcRefImage.trim(),
      })
      setSvcModalOpen(false)
      setSvcApiKey('')
      toast.success(svcEditId ? t('pubHub.xhs.svcUpdated') : t('pubHub.xhs.svcAdded'))
      await loadImageServices()
    } catch (err) {
      setImgSvcErr(toApiErr(err, t('pubHub.xhs.svcSaveErr')))
    } finally {
      setSvcSaveBusy(false)
    }
  }

  const handleSetDefaultImgSvc = async (sid: string) => {
    try {
      await api.post(`/api/platforms/xiaohongshu/image_services/${encodeURIComponent(sid)}/set_default`, {})
      toast.success(t('pubHub.xhs.svcDefaultOk'))
      await loadImageServices()
    } catch (err) {
      setImgSvcErr(toApiErr(err, t('pubHub.xhs.svcDefaultErr')))
    }
  }

  const handleDeleteImgSvc = async (sid: string) => {
    try {
      await api.del(`/api/platforms/xiaohongshu/image_services/${encodeURIComponent(sid)}`)
      toast.success(t('pubHub.xhs.svcDeleted'))
      await loadImageServices()
    } catch (err) {
      setImgSvcErr(toApiErr(err, t('pubHub.xhs.svcDeleteErr')))
    }
  }

  const handleTestImgSvc = async (sid: string) => {
    setSvcTestingIds((prev) => ({ ...prev, [sid]: true }))
    try {
      const r = await api.post<{ ok: boolean; latency_ms: number; size_kb?: number; error?: string }>(
        `/api/platforms/xiaohongshu/image_services/${encodeURIComponent(sid)}/test`,
        {},
        undefined,
        120000,
      )
      setSvcTestResults((prev) => ({ ...prev, [sid]: r }))
      if (r.ok) toast.success(t('pubHub.xhs.svcTestOk', { ms: r.latency_ms, kb: r.size_kb ?? 0 }))
      else toast.warn(r.error || t('pubHub.xhs.svcTestFail'))
    } catch (err) {
      const ae = toApiErr(err, t('pubHub.xhs.svcTestErr'))
      setSvcTestResults((prev) => ({ ...prev, [sid]: { ok: false, latency_ms: 0, error: ae.message } }))
    } finally {
      setSvcTestingIds((prev) => ({ ...prev, [sid]: false }))
    }
  }

  // ---------------- 动作：小红书笔记链接解析 & 定时核验 ----------------

  const handleParseNote = async (e?: FormEvent) => {
    if (e) e.preventDefault()
    const parseTrim = parseTarget.trim()
    if (!parseTrim) return
    setParseBusy(true)
    setParseErr(null)
    try {
      const raw = await api.post<Record<string, unknown>>(
        '/api/platforms/xiaohongshu/parse',
        {
          target: parseTrim,
          account_id: activeAccount?.account_id || undefined,
          save_to_library: parseSaveLib,
        },
        undefined,
        45000,
      )
      if (raw.ok === false) {
        throw new Error(String(raw.error || raw.message || t('pubHub.xhs.noteParseFail')))
      }
      const d = (raw.data && typeof raw.data === 'object' ? raw.data : raw) as Record<string, unknown>
      const author = (d.author && typeof d.author === 'object' ? d.author : {}) as Record<string, unknown>
      const stats = (d.stats && typeof d.stats === 'object' ? d.stats : {}) as Record<string, unknown>
      const imgs = Array.isArray(d.images)
        ? d.images.map((x) => safeHttpUrl(x)).filter(Boolean)
        : []
      const cover = safeHttpUrl(d.cover) || imgs[0] || ''
      setParsedNote({
        itemId: String(d.item_id || d.note_id || ''),
        title: String(d.title || ''),
        desc: String(d.desc || ''),
        cover,
        url: safeHttpUrl(d.url),
        authorName: String(author.name || author.nickname || ''),
        authorUid: String(author.uid || author.user_id || ''),
        authorAvatar: safeHttpUrl(author.avatar),
        tags: Array.isArray(d.tags) ? d.tags.map(String).filter(Boolean) : [],
        images: imgs,
        likes: Number(stats.likes || 0),
        favorites: Number(stats.favorites || 0),
        comments: Number(stats.comments || 0),
        shares: Number(stats.shares || 0),
        savedToLibrary: Boolean(raw.saved_to_library),
        hint: String(d.hint || raw.hint || ''),
      })
      toast.success(t('pubHub.xhs.noteParseOk'))
    } catch (err) {
      setParseErr(toApiErr(err, t('pubHub.xhs.noteParseErr')))
    } finally {
      setParseBusy(false)
    }
  }

  const handleUseParsedAsRef = () => {
    if (!parsedNote) return
    setAiTopic(parsedNote.title || t('pubHub.xhs.viralRemix'))
    setAiRefText(
      t('pubHub.xhs.parsedRefTpl', { title: parsedNote.title, desc: parsedNote.desc, tags: parsedNote.tags.join(', ') }),
    )
    setAiRefName(t('pubHub.xhs.noteRefName', { id: parsedNote.itemId || t('pubHub.xhs.parsedAssetFallback') }))
    setRefBoxOpen(true)
    if (parsedNote.tags.length) setTags(parsedNote.tags.slice(0, 10))
    setTab('editor')
    toast.success(t('pubHub.xhs.parsedLoaded'))
  }

  const handleCheckNoteStatus = async (overrideId?: string) => {
    const nid = (overrideId ?? checkNoteId).trim()
    if (!nid) {
      toast.warn(t('pubHub.xhs.needNoteId'))
      return
    }
    if (!activeAccount) {
      toast.warn(t('pubHub.xhs.needSelectXhsAcct'))
      return
    }
    if (overrideId) setCheckNoteId(overrideId)
    setNoteStatusBusy(true)
    setNoteStatusRes(null)
    setHistoryErr(null)
    try {
      const r = await api.get<NoteStatusResult>(
        '/api/platforms/xiaohongshu/publish/note_status',
        { note_id: nid, account_id: activeAccount.account_id },
        45000,
      )
      setNoteStatusRes(r)
    } catch (err) {
      setHistoryErr(toApiErr(err, t('pubHub.xhs.queryStatusErr')))
    } finally {
      setNoteStatusBusy(false)
    }
  }

  // ---------------------------------------------------------------- 4 步发布门禁计算（全平台统一标准）

  const xhsScheduleCheck = useMemo(() => {
    if (!scheduleEnabled) return { ok: true, msg: '' }
    const ts = Date.parse(scheduleAt)
    if (!scheduleAt || Number.isNaN(ts)) {
      return { ok: false, msg: t('pubHub.gen.schedInvalid') }
    }
    const diff = ts - Date.now()
    if (diff < 1 * 3600 * 1000) return { ok: false, msg: t('pubHub.xhs.schedTooSoon') }
    if (diff > 14 * 86400 * 1000) return { ok: false, msg: t('pubHub.xhs.schedTooFar') }
    return { ok: true, msg: '' }
  }, [scheduleEnabled, scheduleAt, lang])

  const xhsAccountReady = Boolean(activeAccount)
  const xhsMediaReady = museVideoRendering
    ? false
    : noteType === 'video'
      ? Boolean(videoAsset)
      : images.length > 0
  const xhsCopyHasText = Boolean(title.trim() || content.trim())
  const xhsCopyReady = xhsCopyHasText && title.length <= 20 && compliance?.level !== 'danger'
  const xhsTypeLabel = noteType === 'video' ? t('pubHub.xhs.typeVideoNote') : t('pubHub.xhs.typeImageNote')

  const xhsGate = useMemo(
    () => ({
      platformName: t('pubHub.plat.xhs'),
      publishTypeLabel: xhsTypeLabel,
      accountReady: xhsAccountReady,
      accountBadge: activeAccount ? xhsAccountName(activeAccount) : t('pubHub.wiz.ready'),
      accountMissingReason: t('pubHub.xhs.bindAcctReason'),
      mediaReady: xhsMediaReady,
      mediaBadge:
        noteType === 'video'
          ? videoAsset
            ? t('pubHub.gen.videoReady', { cover: videoCover ? t('pubHub.gen.plusCover') : '' })
            : undefined
          : images.length > 0
            ? t('pubHub.xhs.imgBadgeCount', { n: images.length })
            : undefined,
      mediaMissingReason: museVideoRendering
        ? t('pubHub.gen.museRendering')
        : noteType === 'video'
          ? t('pubHub.gen.needVideo')
          : t('pubHub.dy.needImageAssets'),
      copyReady: xhsCopyReady,
      copyBadge: compliance ? t('pubHub.gen.complianceScore', { score: compliance.score }) : t('pubHub.cover.charsBadge', { n: title.length || content.length }),
      copyMissingReason: !xhsCopyHasText
        ? t('pubHub.gen.needCopy')
        : title.length > 20
          ? t('pubHub.xhs.titleOver20')
          : t('pubHub.gen.needSafeFix'),
      scheduleReady: xhsScheduleCheck.ok,
      scheduleMissingReason: xhsScheduleCheck.msg,
    }),
    [
      xhsTypeLabel,
      xhsAccountReady,
      activeAccount,
      xhsMediaReady,
      noteType,
      videoAsset,
      videoCover,
      images.length,
      museVideoRendering,
      xhsCopyReady,
      compliance,
      title.length,
      content.length,
      xhsCopyHasText,
      xhsScheduleCheck,
      lang,
    ],
  )

  // ---------------------------------------------------------------- 渲染

  return (
    <Stack gap={14}>
      {/* 紧凑单行顶栏：唯一 6 大页签 + 当前小红书账号/扫码快捷入口 */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 10,
          padding: '8px 12px',
          borderRadius: 12,
          background: 'var(--bg2)',
          border: '1px solid var(--line)',
        }}
      >
        <Tabs
          active={tab}
          onChange={(k) => setTab(k as StudioTab)}
          tabs={[
            { key: 'editor', label: t('pubHub.xhs.tabEditor') },
            { key: 'assets', label: t('pubHub.xhs.tabAssets') },
            { key: 'ideas', label: t('pubHub.xhs.tabIdeas'), count: ideas.length || undefined },
            { key: 'discover', label: t('pubHub.xhs.tabDiscover') },
            { key: 'image', label: t('pubHub.xhs.tabImage'), count: imageServices.length || undefined },
            { key: 'parse', label: t('pubHub.xhs.tabParse'), count: history.length || undefined },
          ]}
        />

        {accounts.length === 0 && (
          <Button size="sm" kind="ghost" onClick={() => navigate('/user/accounts/xiaohongshu')}>
            {t('pubHub.xhs.goBindXhsTop')}
          </Button>
        )}
      </div>

      {/* ==================== TAB 1: ✍️ 笔记版式与严格 4 步发布 ==================== */}
      {(visitedTabs.editor || tab === 'editor') && (
        <div
          style={{
            display: tab === 'editor' ? 'flex' : 'none',
            flexWrap: 'wrap',
            gap: 16,
            alignItems: 'flex-start',
          }}
        >
          {/* 左侧：严格 4 步前置门禁发布流（宽屏双栏，窄屏自动换行避免挤压） */}
          <div style={{ flex: '1 1 460px', minWidth: 0 }}>
          <PublishFlowShell
            gate={xhsGate}
            activeStep={flowStep}
            onStepChange={setFlowStep}
            accountsLoading={accountsLoading}
            topExtra={
              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                <Button
                  size="sm"
                  kind="ghost"
                  onClick={() => {
                    setDraftsModalOpen(true)
                    void loadDrafts()
                  }}
                >
                  {t('pubHub.xhs.draftsBtn')}{drafts.length > 0 ? ` (${drafts.length})` : ''}
                </Button>
                <Button size="sm" kind="ghost" busy={draftSaveBusy} onClick={() => void handleSaveDraft()}>
                  💾 {activeDraftId ? t('pubHub.dy.updateDraft') : t('pubHub.dy.saveDraft')}
                </Button>
              </div>
            }
            preflightPayload={{
              platform: 'xiaohongshu',
              publish_type: noteType,
              account_id: activeAccount?.account_id || '',
              media_refs: noteType === 'video' ? (videoAsset ? [videoAsset.url] : []) : images.map((i) => i.url),
              cover_ref: noteType === 'video' ? videoCover?.url || '' : '',
              title: title.trim(),
              content: content.trim(),
              tags,
              visibility,
              schedule_at: scheduleEnabled ? scheduleAt.trim() : '',
            }}
            finishAction={
              <Button
                size="sm"
                kind="primary"
                busy={pubBusy}
                disabled={!xhsAccountReady || !xhsMediaReady || !xhsCopyReady || !xhsScheduleCheck.ok}
                onClick={() => void handlePublish()}
              >
                {noteType === 'video'
                  ? scheduleEnabled && scheduleAt
                    ? t('pubHub.xhs.schedVidPub')
                    : t('pubHub.xhs.pubVidBtn')
                  : scheduleEnabled && scheduleAt
                    ? t('pubHub.xhs.schedImgPub')
                    : t('pubHub.xhs.pubImgBtn')}
              </Button>
            }
          >
            {editorErr && <ErrorBox error={editorErr} onClose={() => setEditorErr(null)} />}

            {/* ==================== 第 1 步：账号与发布形态 ==================== */}
            {flowStep === 'account' && (
              <Stack gap={12}>
                <Card
                  title={
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                      <span>{t('pubHub.xhs.step1AcctTitle')}</span>
                      <HelpTipPopover
                        size="sm"
                        title={t('pubHub.gen.acctHelpTitle')}
                        content={t('pubHub.gen.acctHelpContent')}
                      />
                    </span>
                  }
                  actions={
                    accounts.length === 0 ? (
                      <Button size="sm" kind="primary" onClick={() => navigate('/user/accounts/xiaohongshu')}>
                        {t('pubHub.xhs.goBindXhsAcct')}
                      </Button>
                    ) : undefined
                  }
                >
                  {accounts.length > 0 ? (
                    <div className="hstack" style={{ gap: 10, flexWrap: 'wrap' }}>
                      <div style={{ minWidth: 220 }}>
                        <Select
                          value={activeAccount?.account_id || ''}
                          onChange={(v) => setActive(v)}
                          options={accounts.map((a) => ({
                            value: a.account_id,
                            label: `${xhsAccountName(a)}${a.is_default ? t('pubHub.gen.defaultTag') : ''}`,
                          }))}
                        />
                      </div>
                      <Badge tone="ok">{t('pubHub.gen.acctReadyBadge')}</Badge>
                    </div>
                  ) : (
                    <Empty
                      label={t('pubHub.xhs.noAcctTitle')}
                      hint={t('pubHub.xhs.noAcctHint')}
                    />
                  )}
                </Card>

                <Card
                  title={
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                      <span>{t('pubHub.xhs.step1FmtTitle')}</span>
                      <HelpTipPopover
                        size="sm"
                        title={t('pubHub.gen.formatHelpTitle')}
                        content={t('pubHub.xhs.fmtHelpBody')}
                      />
                    </span>
                  }
                >
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
                    {(
                      [
                        {
                          k: 'image' as const,
                          icon: '🖼',
                          t: t('pubHub.xhs.fmtImgTitle'),
                          d: t('pubHub.xhs.fmtImgDesc'),
                        },
                        {
                          k: 'video' as const,
                          icon: '🎬',
                          t: t('pubHub.xhs.fmtVidTitle'),
                          d: t('pubHub.xhs.fmtVidDesc'),
                        },
                      ]
                    ).map((m) => {
                      const active = noteType === m.k
                      return (
                        <button
                          key={m.k}
                          type="button"
                          onClick={() => setNoteType(m.k)}
                          style={{
                            textAlign: 'left',
                            padding: '12px 14px',
                            borderRadius: 12,
                            border: active ? '2px solid #ff2442' : '1px solid var(--line)',
                            background: active ? 'rgba(255,36,66,0.08)' : 'var(--bg2)',
                            color: 'var(--fg)',
                            cursor: 'pointer',
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 3,
                          }}
                        >
                          <div className="hstack" style={{ gap: 6 }}>
                            <span>{m.icon}</span>
                            <strong style={{ fontSize: 13.5 }}>{m.t}</strong>
                            {active && <Badge tone="info">{t('pubHub.gen.current')}</Badge>}
                          </div>
                          <span className="muted" style={{ fontSize: 11.5 }}>{m.d}</span>
                        </button>
                      )
                    })}
                  </div>
                </Card>
              </Stack>
            )}

            {/* ==================== 第 2 步（上）：Muse 一键生成图文 / 视频（常驻挂载保活） ==================== */}
            <div style={{ display: flowStep === 'media' ? 'block' : 'none' }}>
            <MuseOneClickCard
              platform="xiaohongshu"
              defaultMode={noteType === 'video' ? 'video' : 'image_text'}
              defaultTopic={aiTopic}
              defaultStyle={aiStyle}
              styleOptions={noteStyles}
              onVideoRenderingChange={setMuseVideoRendering}
              onImageTextReady={(bundle) => {
                setNoteType('image')
                setTitle(bundle.title)
                setContent(bundle.content)
                setTags(bundle.tags.slice(0, 10))
                if (bundle.image_prompts?.length) setImagePrompts(bundle.image_prompts)
                if (bundle.compliance) setCompliance(bundle.compliance)
                const mapped: UploadedImageItem[] = (bundle.assets || []).map((a) => ({
                  file_id: a.id,
                  url: a.url,
                  mime: a.mime,
                  width: a.width,
                  height: a.height,
                  size_bytes: a.size_bytes,
                }))
                setImages(mapped.slice(0, 18))
                setPreviewIdx(0)
              }}
              onVideoStarted={(bundle) => {
                setNoteType('video')
                setTitle(bundle.title)
                setContent(bundle.content)
                setTags(bundle.tags.slice(0, 10))
                if (bundle.compliance) setCompliance(bundle.compliance)
                if (bundle.cover_asset) setVideoCover(bundle.cover_asset)
              }}
              onVideoReady={(asset) => {
                setNoteType('video')
                setVideoAsset(asset)
              }}
            />
            </div>

            {/* ==================== 第 3 步：完善文案与合规 ==================== */}
            {flowStep === 'copy' && (
            <Stack gap={12}>
            {/* AI 生成笔记卡片（10 风格 + 受众/Emoji/模型 + 快捷字数与图数预设 + 草稿箱 + 参考素材独立区） */}
            <Card
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span>{t('pubHub.xhs.aiCardTitle')}</span>
                  <HelpTipPopover
                    size="sm"
                    title={t('pubHub.xhs.aiHelpTitle')}
                    content={t('pubHub.xhs.aiHelpBody')}
                  />
                </span>
              }
              actions={
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => {
                      setDraftsModalOpen(true)
                      void loadDrafts()
                    }}
                  >
                    {t('pubHub.xhs.draftsBtn')}{drafts.length > 0 ? ` (${drafts.length})` : ''}
                  </Button>
                  <Button
                    size="sm"
                    kind="ghost"
                    busy={draftSaveBusy}
                    onClick={() => void handleSaveDraft()}
                  >
                    💾 {activeDraftId ? t('pubHub.dy.updateDraft') : t('pubHub.dy.saveDraft')}
                  </Button>
                  <Button size="sm" kind="ghost" onClick={() => setRefBoxOpen((v) => !v)}>
                    {refBoxOpen ? t('pubHub.xhs.collapseRef') : t('pubHub.xhs.openRef')}
                    {(aiRefUrl.trim() || aiRefText.trim()) && t('pubHub.xhs.loadedTag')}
                  </Button>
                </div>
              }
            >
              <Stack gap={10}>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
                    gap: 10,
                  }}
                >
                  <Field label={t('pubHub.xhs.topicLabel')}>
                    <Stack gap={5}>
                      <Input
                        value={aiTopic}
                        onChange={setAiTopic}
                        placeholder={t('pubHub.xhs.topicPh')}
                        disabled={genBusy}
                      />
                      <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                        {hotTopicSeeds.map((seed) => (
                          <button
                            key={seed}
                            type="button"
                            disabled={genBusy}
                            onClick={() => setAiTopic(seed)}
                            style={{
                              fontSize: 11,
                              padding: '1px 7px',
                              borderRadius: 999,
                              border: '1px solid var(--line)',
                              background: aiTopic === seed ? 'rgba(255,36,66,0.1)' : 'var(--bg2)',
                              color: aiTopic === seed ? '#ff2442' : 'var(--fg3)',
                              cursor: 'pointer',
                            }}
                          >
                            {seed}
                          </button>
                        ))}
                      </div>
                    </Stack>
                  </Field>
                  <Field label={t('pubHub.xhs.writingStyle')}>
                    <Select
                      value={aiStyle}
                      onChange={setAiStyle}
                      options={noteStyles}
                      disabled={genBusy}
                    />
                  </Field>
                  <Field label={t('pubHub.xhs.genBias')}>
                    <Select
                      value={aiMode}
                      onChange={setAiMode}
                      options={genModes}
                      disabled={genBusy}
                    />
                  </Field>
                </div>

                {/* 受众 / Emoji 密度 / 模型选择 */}
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(155px, 1fr))',
                    gap: 10,
                  }}
                >
                  <Field label={t('pubHub.xhs.audienceLabel')}>
                    <Select
                      value={aiAudience}
                      onChange={setAiAudience}
                      options={audienceOptions}
                      disabled={genBusy}
                    />
                  </Field>
                  <Field label={t('pubHub.xhs.emojiLabel')}>
                    <Select
                      value={aiEmojiLevel}
                      onChange={setAiEmojiLevel}
                      options={emojiLevels}
                      disabled={genBusy}
                    />
                  </Field>
                  <Field label={t('pubHub.xhs.modelLabel')}>
                    <Select
                      value={aiModelId}
                      onChange={setAiModelId}
                      options={[
                        { value: '', label: t('pubHub.xhs.modelAuto') },
                        ...availableModels.map((m) => ({
                          value: m.id,
                          label: m.provider ? `${m.label} (${m.provider})` : m.label,
                        })),
                      ]}
                      disabled={genBusy}
                    />
                  </Field>
                </div>

                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 160px), 1fr))',
                    gap: 10,
                  }}
                >
                  <Field label={t('pubHub.dy.extraLabel')}>
                    <Stack gap={5}>
                      <Input
                        value={aiExtra}
                        onChange={setAiExtra}
                        placeholder={t('pubHub.xhs.extraPh')}
                        disabled={genBusy}
                      />
                      <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', alignItems: 'center' }}>
                        <AccountPersonaChip
                          nickname={String(activeAccount?.profile?.nickname || activeAccount?.name || '')}
                          desc={typeof activeAccount?.profile?.signature === 'string' ? activeAccount.profile.signature : undefined}
                          onApply={(txt) => {
                            setAiExtra(txt)
                            toast.success(t('pubHub.xhs.personaApplied'))
                          }}
                        />
                        {quickExtraChips.map((chip) => {
                          const has = aiExtra.includes(chip)
                          return (
                            <button
                              key={chip}
                              type="button"
                              disabled={genBusy}
                              onClick={() => {
                                if (has) return
                                setAiExtra((prev) => (prev.trim() ? `${prev.trim()}；${chip}` : chip))
                              }}
                              style={{
                                fontSize: 11,
                                padding: '1px 7px',
                                borderRadius: 999,
                                border: '1px solid var(--line)',
                                background: has ? 'rgba(255,36,66,0.1)' : 'var(--bg2)',
                                color: has ? '#ff2442' : 'var(--fg3)',
                                cursor: 'pointer',
                              }}
                            >
                              +{chip}
                            </button>
                          )
                        })}
                      </div>
                    </Stack>
                  </Field>
                  {aiMode !== 'text' && (
                    <Field label={t('pubHub.xhs.imgSuggestLabel')}>
                      <Stack gap={5}>
                        <Input
                          value={aiImgCount}
                          onChange={setAiImgCount}
                          placeholder="6"
                          disabled={genBusy}
                        />
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                          {IMG_COUNT_PRESETS.map((n) => (
                            <button
                              key={n}
                              type="button"
                              disabled={genBusy}
                              onClick={() => setAiImgCount(n)}
                              style={{
                                fontSize: 11,
                                padding: '1px 7px',
                                borderRadius: 6,
                                border: '1px solid var(--line)',
                                background: aiImgCount === n ? 'rgba(255,36,66,0.12)' : 'var(--bg2)',
                                color: aiImgCount === n ? '#ff2442' : 'var(--fg3)',
                                cursor: 'pointer',
                              }}
                            >
                              {t('pubHub.xhs.imgUnit', { n })}
                            </button>
                          ))}
                        </div>
                      </Stack>
                    </Field>
                  )}
                  {aiMode !== 'image' && (
                    <Field label={t('pubHub.xhs.wordCountLabel')}>
                      <Stack gap={5}>
                        <Input
                          value={aiWords}
                          onChange={setAiWords}
                          placeholder="300"
                          disabled={genBusy}
                        />
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                          {WORD_COUNT_PRESETS.map((w) => (
                            <button
                              key={w}
                              type="button"
                              disabled={genBusy}
                              onClick={() => setAiWords(w)}
                              style={{
                                fontSize: 11,
                                padding: '1px 6px',
                                borderRadius: 6,
                                border: '1px solid var(--line)',
                                background: aiWords === w ? 'rgba(255,36,66,0.12)' : 'var(--bg2)',
                                color: aiWords === w ? '#ff2442' : 'var(--fg3)',
                                cursor: 'pointer',
                              }}
                            >
                              {w}
                            </button>
                          ))}
                        </div>
                      </Stack>
                    </Field>
                  )}
                </div>

                {/* 独立的参考素材面板（绝不与补充要求冲突） */}
                {refBoxOpen && (
                  <div
                    style={{
                      padding: 12,
                      borderRadius: 10,
                      background: 'var(--bg2)',
                      border: '1px dashed var(--line)',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 10,
                    }}
                  >
                    <Field label={t('pubHub.xhs.refUrlLabel')}>
                      <Input
                        value={aiRefUrl}
                        onChange={setAiRefUrl}
                        placeholder="https://..."
                        disabled={genBusy}
                      />
                    </Field>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <input
                        ref={refFileInputRef}
                        type="file"
                        accept=".txt,.md,.csv,.pdf,.docx"
                        style={{ display: 'none' }}
                        onChange={(e) => void handleUploadRefFile(e)}
                      />
                      <Button
                        size="sm"
                        busy={refUploadBusy}
                        disabled={genBusy}
                        onClick={() => refFileInputRef.current?.click()}
                      >
                        {t('pubHub.xhs.uploadRefBtn')}
                      </Button>
                      {aiRefName && <Badge tone="info">{t('pubHub.xhs.loadedPrefix', { name: aiRefName })}</Badge>}
                      {(aiRefUrl || aiRefText) && (
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => {
                            setAiRefUrl('')
                            setAiRefText('')
                            setAiRefName('')
                          }}
                        >
                          {t('pubHub.xhs.clearRef')}
                        </Button>
                      )}
                    </div>
                    <Field label={t('pubHub.xhs.refBodyLabel')}>
                      <Textarea
                        rows={3}
                        value={aiRefText}
                        onChange={setAiRefText}
                        placeholder={t('pubHub.xhs.refBodyPh')}
                        disabled={genBusy}
                      />
                    </Field>
                  </div>
                )}

                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                  <div className="hstack" style={{ gap: 8, fontSize: 12, flexWrap: 'wrap' }}>
                    {imageServices.length > 0 ? (
                      <>
                        <span className="muted">{t('pubHub.xhs.imgSvcLabel')}</span>
                        <div style={{ minWidth: 160 }}>
                          <Select
                            value={selectedImgSvcId}
                            onChange={setSelectedImgSvcId}
                            options={imageServices.map((s) => ({
                              value: s.id,
                              label: `${s.name}${s.is_default ? t('pubHub.gen.defaultTag') : ''}`,
                            }))}
                          />
                        </div>
                        {aiMode !== 'text' && (
                          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, cursor: 'pointer' }}>
                            <input
                              type="checkbox"
                              checked={autoGenImages}
                              onChange={(e) => setAutoGenImages(e.target.checked)}
                              disabled={genBusy}
                            />
                            <span className="muted">{t('pubHub.xhs.autoGenImg')}</span>
                          </label>
                        )}
                      </>
                    ) : (
                      <Button size="sm" kind="ghost" onClick={() => setTab('image')}>
                        {t('pubHub.xhs.configImgSvcBtn')}
                      </Button>
                    )}
                  </div>
                  <Button
                    size="sm"
                    kind="primary"
                    busy={genBusy}
                    disabled={!aiTopic.trim()}
                    onClick={() => void handleGenerateNote()}
                  >
                    {t('pubHub.xhs.aiGenAllBtn')}
                  </Button>
                </div>
              </Stack>
            </Card>

            {/* ① 标题 + ② 正文 + ③ 标签（含标题裂变、正文润色、违禁词体检与官方话题联想） */}
            <Card
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span>{t('pubHub.xhs.editorCardTitle')}</span>
                  <HelpTipPopover
                    size="sm"
                    title={t('pubHub.xhs.editorHelpTitle')}
                    content={t('pubHub.xhs.editorHelpBody')}
                  />
                </span>
              }
              actions={
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  {compliance && (
                    <Badge tone={compliance.level === 'safe' ? 'ok' : compliance.level === 'danger' ? 'bad' : 'warn'}>
                      {compliance.level === 'safe'
                        ? t('pubHub.xhs.compOkBadge', { score: compliance.score })
                        : t('pubHub.xhs.compWarnBadge', { score: compliance.score, hits: compliance.hit_count })}
                    </Badge>
                  )}
                  <Button
                    size="sm"
                    kind="ghost"
                    busy={complianceBusy}
                    disabled={pubBusy}
                    onClick={() => void handleCheckCompliance()}
                  >
                    {t('pubHub.dy.bannedCheckBtn')}
                  </Button>
                </div>
              }
            >
              <Stack gap={12}>
                <Field
                  label={
                    <span className="hstack" style={{ justifyContent: 'space-between', width: '100%' }}>
                      <span>{t('pubHub.xhs.titleLabel')}</span>
                      <span className="hstack" style={{ gap: 8 }}>
                        <Button
                          size="sm"
                          kind="ghost"
                          busy={titlesBusy}
                          disabled={pubBusy}
                          onClick={() => void handleGenTitleVariants()}
                        >
                          {t('pubHub.dy.gen5TitlesBtn')}
                        </Button>
                        <strong style={{ color: title.length > 20 ? '#ef4444' : 'var(--fg3)', fontSize: 12 }}>
                          {title.length} / 20
                        </strong>
                      </span>
                    </span>
                  }
                >
                  <Stack gap={6}>
                    <Input
                      value={title}
                      onChange={setTitle}
                      placeholder={t('pubHub.xhs.titlePh')}
                      disabled={pubBusy}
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
                          <span className="muted">{t('pubHub.xhs.pickTitleHint')}</span>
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
                                border: title === tv.title ? '1.5px solid #ff2442' : '1px solid var(--line)',
                                background: title === tv.title ? 'rgba(255,36,66,0.09)' : 'var(--bg)',
                                color: 'var(--fg)',
                                fontSize: 12,
                                cursor: 'pointer',
                              }}
                            >
                              <span style={{ fontSize: 10.5, color: '#ff2442', fontWeight: 700 }}>
                                [{tv.angle}]
                              </span>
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
                      <span>{t('pubHub.xhs.bodyLabel')}</span>
                      <span className="muted" style={{ fontSize: 12 }}>{t('pubHub.xhs.bodyCount', { n: content.length })}</span>
                    </span>
                  }
                >
                  <Stack gap={6}>
                    <Textarea
                      rows={7}
                      value={content}
                      onChange={setContent}
                      placeholder={t('pubHub.xhs.bodyPh')}
                      disabled={pubBusy}
                    />
                    {/* AI 快捷改写工具条 */}
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                      <span className="muted" style={{ fontSize: 11.5 }}>{t('pubHub.dy.aiRewriteLabel')}</span>
                      {rewriteActions.map((act) => (
                        <Button
                          key={act.mode}
                          size="sm"
                          kind="ghost"
                          busy={rewriteBusy === act.mode}
                          disabled={pubBusy || Boolean(rewriteBusy && rewriteBusy !== act.mode) || !content.trim()}
                          onClick={() => void handleRewriteContent(act.mode)}
                        >
                          {act.label}
                        </Button>
                      ))}
                    </div>

                    {/* 违禁词体检详情告警条 */}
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

                <Field label={t('pubHub.xhs.tagsLabel', { n: tags.length })}>
                  <Stack gap={8}>
                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                      <input
                        className="input"
                        style={{ flex: '1 1 200px' }}
                        value={tagInput}
                        disabled={pubBusy}
                        placeholder={t('pubHub.xhs.tagsPh')}
                        onChange={(e) => setTagInput(e.target.value)}
                        onKeyDown={handleTagKeyDown}
                      />
                      <Button size="sm" onClick={addTag} disabled={!tagInput.trim() || pubBusy}>
                        {t('pubHub.gen.addBtn')}
                      </Button>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={topicSearchBusy}
                        disabled={pubBusy}
                        onClick={() => void handleSearchTopics()}
                      >
                        {t('pubHub.xhs.suggestTopicsBtn')}
                      </Button>
                    </div>
                    {topicSuggestions.length > 0 && (
                      <div
                        style={{
                          padding: 8,
                          borderRadius: 8,
                          background: 'var(--bg2)',
                          border: '1px dashed var(--line)',
                          display: 'flex',
                          flexDirection: 'column',
                          gap: 6,
                        }}
                      >
                        <div className="hstack" style={{ justifyContent: 'space-between', fontSize: 11.5 }}>
                          <span className="muted">{t('pubHub.xhs.officialTopicsHint')}</span>
                          <button
                            type="button"
                            onClick={() => setTopicSuggestions([])}
                            style={{ border: 'none', background: 'none', color: 'var(--fg3)', cursor: 'pointer', fontSize: 11.5 }}
                          >
                            {t('pubHub.muse.collapse')}
                          </button>
                        </div>
                        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                          {topicSuggestions.map((tp) => {
                            const added = tags.includes(tp.name)
                            return (
                              <button
                                key={tp.id || tp.name}
                                type="button"
                                disabled={added || tags.length >= 10}
                                onClick={() => {
                                  if (!added && tags.length < 10) {
                                    setTags((prev) => [...prev, tp.name])
                                  }
                                }}
                                style={{
                                  fontSize: 11.5,
                                  padding: '3px 9px',
                                  borderRadius: 999,
                                  border: '1px solid var(--line)',
                                  background: added ? 'rgba(16,185,129,0.12)' : 'var(--bg)',
                                  color: added ? '#059669' : '#2563eb',
                                  cursor: added ? 'default' : 'pointer',
                                }}
                              >
                                #{tp.name}
                                {tp.view_num > 0 ? t('pubHub.xhs.topicViews', { n: fmtNum(tp.view_num) }) : ''}
                              </button>
                            )
                          })}
                        </div>
                      </div>
                    )}
                    {tags.length > 0 && (
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        {tags.map((tg) => (
                          <span
                            key={tg}
                            style={{
                              display: 'inline-flex',
                              alignItems: 'center',
                              gap: 4,
                              padding: '3px 10px',
                              borderRadius: 999,
                              fontSize: 12,
                              background: 'rgba(255, 36, 66, 0.1)',
                              color: '#ff2442',
                              border: '1px solid rgba(255, 36, 66, 0.25)',
                            }}
                          >
                            <span>#{tg}</span>
                            <button
                              type="button"
                              aria-label={t('pubHub.xhs.removeTagAria', { tag: tg })}
                              onClick={() => setTags((prev) => prev.filter((x) => x !== tg))}
                              style={{
                                border: 'none',
                                background: 'transparent',
                                color: 'inherit',
                                cursor: 'pointer',
                                padding: 0,
                                fontSize: 12,
                              }}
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

            {/* ==================== 第 2 步（下）：④ 媒体素材 ==================== */}
            {flowStep === 'media' && (
            noteType === 'video' ? (
              <Card
                title={
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    <span>{t('pubHub.xhs.vidSectionTitle', { count: videoAsset ? '1/1' : '0/1' })}</span>
                    <HelpTipPopover
                      size="sm"
                      title={t('pubHub.xhs.vidRulesTitle')}
                      content={t('pubHub.xhs.vidRulesBody')}
                    />
                  </span>
                }
                actions={
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <input
                      ref={videoInputRef}
                      type="file"
                      accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm"
                      style={{ display: 'none' }}
                      onChange={handleUploadXhsVideo}
                    />
                    <Button size="sm" kind="primary" disabled={pubBusy} onClick={() => setVideoPickerOpen(true)}>
                      {t('pubHub.xhs.pickVidLib')}
                    </Button>
                    <Button
                      size="sm"
                      kind="ghost"
                      disabled={pubBusy}
                      onClick={() => videoInputRef.current?.click()}
                    >
                      {t('pubHub.xhs.uploadVidAsync')}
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
                <Stack gap={12}>
                  {videoAsset ? (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                      <div style={{ borderRadius: 10, overflow: 'hidden', background: '#000' }}>
                        <MediaAuthPreview
                          kind="video"
                          src={videoAsset.url}
                          signedUrl={videoAsset.signed_url}
                          posterUrl={videoAsset.poster_url}
                          controls
                          style={{ width: '100%', maxHeight: 320, objectFit: 'contain', background: '#000', display: 'block' }}
                        />
                      </div>
                      <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, fontSize: 12.5 }}>
                        <div className="hstack" style={{ gap: 6 }}>
                          <strong>{videoAsset.title || videoAsset.id}</strong>
                          <Badge tone="info">{fmtBytes(videoAsset.size_bytes)}</Badge>
                        </div>
                        <Button size="sm" kind="ghost" onClick={() => setVideoAsset(null)}>
                          {t('pubHub.dy.removeVideo')}
                        </Button>
                      </div>
                    </div>
                  ) : (
                    <div
                      onClick={() => setVideoPickerOpen(true)}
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
                      {t('pubHub.xhs.emptyVidBox')}
                    </div>
                  )}

                  {/* 视频封面选择（可选） */}
                  <div
                    className="hstack"
                    style={{
                      justifyContent: 'space-between',
                      flexWrap: 'wrap',
                      gap: 8,
                      padding: '8px 10px',
                      borderRadius: 9,
                      background: 'var(--bg2)',
                      border: '1px solid var(--line)',
                    }}
                  >
                    <div className="hstack" style={{ gap: 8 }}>
                      <span style={{ fontSize: 12.5 }}>{t('pubHub.xhs.vidCoverOpt')}</span>
                      {videoCover ? (
                        <Badge tone="ok">{videoCover.title || videoCover.id}</Badge>
                      ) : (
                        <span className="muted" style={{ fontSize: 12 }}>{t('pubHub.xhs.autoFirstFrame')}</span>
                      )}
                    </div>
                    <div className="hstack" style={{ gap: 6 }}>
                      <Button size="sm" kind="ghost" onClick={() => setVideoCoverPickerOpen(true)}>
                        {t('pubHub.xhs.pickCoverFromLib')}
                      </Button>
                      <Button size="sm" kind="ghost" onClick={() => setCoverMakerOpen(true)}>
                        {t('pubHub.dy.makeCover34')}
                      </Button>
                      {videoCover && (
                        <Button size="sm" kind="ghost" onClick={() => setVideoCover(null)}>
                          {t('pubHub.dy.clearCover')}
                        </Button>
                      )}
                    </div>
                  </div>
                </Stack>
              </Card>
            ) : (
            <Card
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span>{t('pubHub.xhs.imgSectionTitle', { n: images.length })}</span>
                  <HelpTipPopover
                    size="sm"
                    title={t('pubHub.xhs.imgRulesTitle')}
                    content={t('pubHub.xhs.imgRulesBody')}
                  />
                </span>
              }
              actions={
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <input
                    ref={imgInputRef}
                    type="file"
                    multiple
                    accept="image/png,image/jpeg,image/webp,image/gif"
                    style={{ display: 'none' }}
                    onChange={handleUploadImages}
                  />
                  <Button
                    size="sm"
                    disabled={pubBusy}
                    onClick={() => setAssetPickerOpen(true)}
                  >
                    {t('pubHub.xhs.pickImgLib')}
                  </Button>
                  <Button
                    size="sm"
                    disabled={pubBusy}
                    onClick={() => setCoverMakerOpen(true)}
                  >
                    {t('pubHub.dy.makeCover34')}
                  </Button>
                  <Button
                    size="sm"
                    kind="primary"
                    disabled={pubBusy}
                    onClick={() => imgInputRef.current?.click()}
                  >
                    {t('pubHub.xhs.pickLocalImgAsync')}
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
              <Stack gap={12}>
                {/* AI 配图建议 + 逐张/一键 AI 生成 */}
                {imagePrompts.length > 0 && (
                  <div
                    style={{
                      padding: 12,
                      borderRadius: 10,
                      background: 'var(--bg2)',
                      border: '1px dashed var(--line)',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 8,
                    }}
                  >
                    <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                      <strong style={{ fontSize: 13 }}>{t('pubHub.xhs.aiPromptsHeader', { n: imagePrompts.length })}</strong>
                      <div className="hstack" style={{ gap: 6 }}>
                        <Button
                          size="sm"
                          kind="primary"
                          busy={batchGenBusy}
                          onClick={() => void handleGenAllImages()}
                        >
                          {t('pubHub.xhs.genAllImgsBtn')}
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => setImagePrompts([])}>
                          {t('pubHub.wb.clear')}
                        </Button>
                      </div>
                    </div>
                    {imagePrompts.map((p, idx) => (
                      <div key={idx} style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                        <Badge tone="neutral">{t('pubHub.wb.imgNAlt', { n: idx + 1 })}</Badge>
                        <input
                          className="input"
                          style={{ flex: 1, fontSize: 12.5 }}
                          value={p}
                          onChange={(e) => {
                            const val = e.target.value
                            setImagePrompts((prev) => prev.map((x, i) => (i === idx ? val : x)))
                          }}
                        />
                        <Button
                          size="sm"
                          busy={Boolean(promptGenBusy[idx])}
                          disabled={batchGenBusy}
                          onClick={() => void handleGenSingleImage(idx, p)}
                        >
                          {t('pubHub.xhs.genOneImgBtn')}
                        </Button>
                      </div>
                    ))}
                  </div>
                )}

                {images.length === 0 ? (
                  <div
                    onClick={() => imgInputRef.current?.click()}
                    style={{
                      cursor: 'pointer',
                      padding: '22px 16px',
                      borderRadius: 10,
                      border: '1.5px dashed var(--line)',
                      textAlign: 'center',
                      color: 'var(--fg3)',
                      fontSize: 13,
                    }}
                  >
                    {t('pubHub.xhs.emptyImgBox')}
                  </div>
                ) : (
                  <div
                    style={{
                      display: 'grid',
                      gridTemplateColumns: 'repeat(auto-fill, minmax(108px, 1fr))',
                      gap: 10,
                    }}
                  >
                    {images.map((im, idx) => (
                      <div
                        key={im.file_id}
                        style={{
                          borderRadius: 10,
                          border: idx === previewIdx ? '2px solid #ff2442' : '1px solid var(--line)',
                          overflow: 'hidden',
                          background: 'var(--bg2)',
                        }}
                      >
                        <div
                          onClick={() => setPreviewIdx(idx)}
                          style={{ cursor: 'pointer', position: 'relative' }}
                        >
                          <XhsAuthImage
                            src={im.url}
                            alt={t('pubHub.wb.imgNAlt', { n: idx + 1 })}
                            style={{ width: '100%', height: 112, objectFit: 'cover', display: 'block' }}
                          />
                          {idx === 0 && (
                            <span
                              style={{
                                position: 'absolute',
                                top: 5,
                                left: 5,
                                background: '#ff2442',
                                color: '#fff',
                                fontSize: 10,
                                fontWeight: 700,
                                padding: '2px 6px',
                                borderRadius: 4,
                              }}
                            >
                              {t('pubHub.disc.coverAlt')}
                            </span>
                          )}
                        </div>
                        <div
                          className="hstack"
                          style={{ justifyContent: 'space-between', padding: '4px 6px', fontSize: 11 }}
                        >
                          <button
                            type="button"
                            disabled={idx === 0}
                            onClick={() => moveImage(idx, -1)}
                            style={{ cursor: idx === 0 ? 'default' : 'pointer', border: 'none', background: 'none', color: 'var(--fg2)' }}
                            title={t('pubHub.xhs.moveLeft')}
                          >
                            ◀
                          </button>
                          <span className="muted">#{idx + 1}</span>
                          <button
                            type="button"
                            disabled={idx === images.length - 1}
                            onClick={() => moveImage(idx, 1)}
                            style={{ cursor: idx === images.length - 1 ? 'default' : 'pointer', border: 'none', background: 'none', color: 'var(--fg2)' }}
                            title={t('pubHub.xhs.moveRight')}
                          >
                            ▶
                          </button>
                          <button
                            type="button"
                            onClick={() => removeImage(idx)}
                            style={{ cursor: 'pointer', border: 'none', background: 'none', color: '#ef4444' }}
                            title={t('pubHub.media.delete')}
                          >
                            ✕
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </Stack>
            </Card>
            ))}

            {/* ==================== 第 4 步：配置选项并发布 ==================== */}
            {flowStep === 'publish' && (
            <Card
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span>{noteType === 'video' ? t('pubHub.xhs.pubOptVid') : t('pubHub.xhs.pubOptImg')}</span>
                  <HelpTipPopover
                    size="sm"
                    title={t('pubHub.dy.step4HelpTitle')}
                    content={
                      noteType === 'video'
                        ? t('pubHub.xhs.pubHelpVid')
                        : t('pubHub.xhs.pubHelpImg')
                    }
                  />
                </span>
              }
            >
              <Stack gap={12}>
                {/* 发布前一站式绿灯预检 */}
                <PublishPreflightBar
                  title={t('pubHub.xhs.preflightTitle')}
                  checks={[
                    {
                      id: 'account',
                      label: t('pubHub.dy.pfAccount'),
                      status: activeAccount ? 'ok' : 'fail',
                      detail: activeAccount
                        ? t('pubHub.xhs.pfAcctOk', { nick: String(activeAccount.profile?.nickname || activeAccount.name || activeAccount.account_id) })
                        : t('pubHub.xhs.pfAcctFail'),
                      fixLabel: t('pubHub.dy.pfFixAcct'),
                      onFix: () => setFlowStep('account'),
                    },
                    {
                      id: 'media',
                      label: noteType === 'video' ? t('pubHub.media.videoAsset') : t('pubHub.xhs.pfNoteImgs'),
                      status: (noteType === 'video' ? Boolean(videoAsset) : images.length > 0) ? 'ok' : 'fail',
                      detail: noteType === 'video'
                        ? (videoAsset ? t('pubHub.xhs.pfVidPicked', { name: videoAsset.file_name || videoAsset.title || t('pubHub.xhs.selected') }) : t('pubHub.xhs.pfVidMissing'))
                        : (images.length > 0 ? t('pubHub.xhs.pfImgPicked', { n: images.length }) : t('pubHub.xhs.pfImgMissing')),
                      fixLabel: t('pubHub.dy.pfFixMedia'),
                      onFix: () => setFlowStep('media'),
                    },
                    {
                      id: 'copy',
                      label: t('pubHub.xhs.pfTitleBody'),
                      status: (title.trim() && content.trim()) ? 'ok' : (title.trim() || content.trim()) ? 'warn' : 'fail',
                      detail: t('pubHub.xhs.pfCopyStat', { tLen: title.trim().length, cLen: content.trim().length, tags: tags.length }),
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
                  platform="xiaohongshu"
                  publishType={noteType}
                  accountId={activeAccount?.account_id || ''}
                  mediaRefs={noteType === 'video' ? (videoAsset ? [videoAsset.url] : []) : images.map((i) => i.url)}
                  coverRef={noteType === 'video' ? videoCover?.url || '' : ''}
                  title={title}
                  content={content}
                  tags={tags}
                  visibility={visibility}
                  scheduleAt={scheduleEnabled ? scheduleAt.trim() : ''}
                />

                {/* 公开范围三枚胶囊单选 */}
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {(
                    [
                      [VIS_PRIVATE, t('pubHub.vis.privateOpt')],
                      [VIS_PUBLIC, t('pubHub.xhs.visPublicGlobe')],
                      [VIS_FRIENDS, t('pubHub.vis.friendsOpt')],
                    ] as const
                  ).map(([val, label]) => {
                    const active = visibility === val
                    return (
                      <button
                        key={val}
                        type="button"
                        disabled={pubBusy}
                        onClick={() => setVisibility(val)}
                        style={{
                          padding: '7px 14px',
                          borderRadius: 999,
                          fontSize: 12.5,
                          fontWeight: active ? 700 : 500,
                          cursor: 'pointer',
                          border: active ? '1.5px solid #ff2442' : '1px solid var(--line)',
                          background: active ? 'rgba(255, 36, 66, 0.1)' : 'var(--bg2)',
                          color: active ? '#ff2442' : 'var(--fg2)',
                        }}
                      >
                        {label}
                      </button>
                    )
                  })}
                </div>

                {/* 原创 & 定时开关 & 地点位置 */}
                <div className="hstack" style={{ gap: 20, flexWrap: 'wrap', fontSize: 13 }}>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={isOriginal}
                      onChange={(e) => setIsOriginal(e.target.checked)}
                      disabled={pubBusy}
                    />
                    <span>{t('pubHub.dy.originalFlag')}</span>
                  </label>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={scheduleEnabled}
                      onChange={(e) => {
                        const on = e.target.checked
                        setScheduleEnabled(on)
                        if (on && !scheduleAt) {
                          setScheduleAt(formatDatetimeLocal(new Date(Date.now() + 2 * 3600 * 1000)))
                        }
                      }}
                      disabled={pubBusy}
                    />
                    <span>{t('pubHub.xhs.schedToggle')}</span>
                  </label>
                </div>

                {noteType === 'video' && (
                  <Field label={t('pubHub.xhs.locLabel')}>
                    <Input
                      value={xhsLocation}
                      onChange={setXhsLocation}
                      placeholder={t('pubHub.xhs.locPh')}
                      disabled={pubBusy}
                    />
                  </Field>
                )}

                {scheduleEnabled && (
                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                    <input
                      type="datetime-local"
                      className="input"
                      style={{ width: 220 }}
                      value={scheduleAt}
                      disabled={pubBusy}
                      onChange={(e) => setScheduleAt(e.target.value)}
                    />
                    <Button
                      size="sm"
                      kind="ghost"
                      onClick={() => setScheduleAt(formatDatetimeLocal(new Date(Date.now() + 2 * 3600 * 1000)))}
                    >
                      {t('pubHub.xhs.plus2h')}
                    </Button>
                    <Button
                      size="sm"
                      kind="ghost"
                      onClick={() => {
                        const d = new Date()
                        d.setDate(d.getDate() + 1)
                        d.setHours(10, 0, 0, 0)
                        setScheduleAt(formatDatetimeLocal(d))
                      }}
                    >
                      {t('pubHub.xhs.tomorrow10')}
                    </Button>
                  </div>
                )}

                {/* ⑥ 复制 / 导出 / 一键协议发布 */}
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
                      {t('pubHub.xhs.copyFullTags')}
                    </Button>
                    <Button size="sm" onClick={handleExportJson}>
                      {t('pubHub.dy.exportJson')}
                    </Button>
                  </div>
                  <Button
                    size="sm"
                    kind="primary"
                    busy={pubBusy}
                    disabled={
                      (noteType === 'video' ? !videoAsset : images.length === 0) ||
                      (!title.trim() && !content.trim())
                    }
                    onClick={() => void handlePublish()}
                  >
                    {noteType === 'video'
                      ? scheduleEnabled && scheduleAt
                        ? t('pubHub.xhs.schedVidPub')
                        : t('pubHub.xhs.oneClickVid')
                      : scheduleEnabled && scheduleAt
                        ? t('pubHub.xhs.schedImgPub')
                        : t('pubHub.xhs.oneClickImg')}
                  </Button>
                </div>

                {pubResult && (
                  <div
                    style={{
                      padding: '10px 12px',
                      borderRadius: 10,
                      fontSize: 13,
                      background: pubResult.ok ? 'rgba(16, 185, 129, 0.09)' : 'rgba(239, 68, 68, 0.09)',
                      border: `1px solid ${pubResult.ok ? 'rgba(16, 185, 129, 0.35)' : 'rgba(239, 68, 68, 0.35)'}`,
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 6,
                    }}
                  >
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <Badge tone={pubResult.ok ? 'ok' : 'bad'}>
                        {pubResult.ok ? t('pubHub.xhs.resAccepted') : t('pubHub.xhs.resFailed')}
                      </Badge>
                      {pubResult.note_id && (
                        <>
                          <Mono>{pubResult.note_id}</Mono>
                          <CopyButton text={pubResult.note_id} label={t('pubHub.wb.copyId')} />
                        </>
                      )}
                      {safeHttpUrl(pubResult.share_link) && (
                        <a
                          href={safeHttpUrl(pubResult.share_link)}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="btn btn-default btn-sm"
                        >
                          {t('pubHub.xhs.openNote')}
                        </a>
                      )}
                    </div>
                    <div style={{ whiteSpace: 'pre-wrap', color: 'var(--fg2)' }}>{pubResult.detail}</div>
                  </div>
                )}
              </Stack>
            </Card>
            )}
          </PublishFlowShell>
          </div>

          {/* 右侧：吸顶 3:4 小红书手机实时预览 */}
          <div style={{ flex: '0 0 300px', width: 300, maxWidth: '100%', position: 'sticky', top: 68, marginInline: 'auto' }}>
            <div
              style={{
                borderRadius: 28,
                border: '6px solid #1e293b',
                background: 'var(--bg)',
                overflow: 'hidden',
                boxShadow: '0 14px 36px rgba(15, 23, 42, 0.16)',
              }}
            >
              {/* 手机顶部状态栏 */}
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
                  color: 'var(--fg2)',
                }}
              >
                <span>9:41</span>
                <span>📶 5G 🔋</span>
              </div>

              {/* 作者栏 */}
              <div
                style={{
                  padding: '6px 14px 8px',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  borderBottom: '1px solid var(--line)',
                }}
              >
                <div className="hstack" style={{ gap: 8 }}>
                  <div
                    style={{
                      width: 26,
                      height: 26,
                      borderRadius: '50%',
                      background: 'linear-gradient(135deg, #ff2442, #ff6b81)',
                      color: '#fff',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      fontSize: 12,
                      fontWeight: 700,
                    }}
                  >
                    {xhsAccountName(activeAccount).slice(0, 1)}
                  </div>
                  <span style={{ fontSize: 12.5, fontWeight: 600 }}>
                    {xhsAccountName(activeAccount)}
                  </span>
                </div>
                <span
                  style={{
                    color: '#ff2442',
                    border: '1px solid #ff2442',
                    borderRadius: 999,
                    padding: '2px 10px',
                    fontSize: 11,
                    fontWeight: 600,
                  }}
                >
                  {t('pubHub.xhs.follow')}
                </span>
              </div>

              {/* 3:4 封面轮播 / 视频预览区 */}
              <div
                style={{
                  position: 'relative',
                  width: '100%',
                  aspectRatio: '3 / 4',
                  background: noteType === 'video' ? '#000' : 'var(--bg3)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                }}
              >
                {noteType === 'video' ? (
                  videoAsset ? (
                    <MediaAuthPreview
                      kind="video"
                      src={videoAsset.url}
                      signedUrl={videoAsset.signed_url}
                      posterUrl={videoAsset.poster_url}
                      controls
                      style={{ width: '100%', height: '100%', objectFit: 'contain', background: '#000', display: 'block' }}
                    />
                  ) : videoCover ? (
                    <MediaAuthPreview
                      kind="image"
                      src={videoCover.url}
                      signedUrl={videoCover.signed_url}
                      alt={t('pubHub.dy.videoCoverAlt')}
                      style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
                    />
                  ) : (
                    <div className="muted" style={{ textAlign: 'center', padding: 20, fontSize: 12, color: '#cbd5e1' }}>
                      <div style={{ fontSize: 30, marginBottom: 6 }}>🎬</div>
                      <div style={{ fontWeight: 600 }}>{t('pubHub.xhs.prevVidTitle')}</div>
                      <div style={{ marginTop: 4, fontSize: 11 }}>{t('pubHub.xhs.prevVidSub')}</div>
                    </div>
                  )
                ) : images.length > 0 && images[previewIdx] ? (
                  <>
                    <XhsAuthImage
                      src={images[previewIdx].url}
                      alt={t('pubHub.xhs.prevImgN', { n: previewIdx + 1 })}
                      style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
                    />
                    {images.length > 1 && (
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
                          {previewIdx + 1} / {images.length}
                        </div>
                        <button
                          type="button"
                          aria-label={t('pubHub.dy.prevSlide')}
                          onClick={() => setPreviewIdx((i) => (i > 0 ? i - 1 : images.length - 1))}
                          style={{
                            position: 'absolute',
                            left: 8,
                            top: '50%',
                            transform: 'translateY(-50%)',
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
                          onClick={() => setPreviewIdx((i) => (i + 1) % images.length)}
                          style={{
                            position: 'absolute',
                            right: 8,
                            top: '50%',
                            transform: 'translateY(-50%)',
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
                ) : (
                  <div className="muted" style={{ textAlign: 'center', padding: 20, fontSize: 12 }}>
                    <div style={{ fontSize: 30, marginBottom: 6 }}>📷</div>
                    <div style={{ fontWeight: 600 }}>{t('pubHub.xhs.prevCover34')}</div>
                    <div style={{ marginTop: 4, fontSize: 11 }}>{t('pubHub.xhs.prevCoverSub')}</div>
                  </div>
                )}
              </div>

              {/* 轮播指示点 */}
              {images.length > 1 && (
                <div style={{ display: 'flex', justifyContent: 'center', gap: 5, padding: '8px 0 2px' }}>
                  {images.map((_, idx) => (
                    <button
                      key={idx}
                      type="button"
                      aria-label={t('pubHub.xhs.viewSlideN', { n: idx + 1 })}
                      onClick={() => setPreviewIdx(idx)}
                      style={{
                        width: idx === previewIdx ? 14 : 6,
                        height: 6,
                        borderRadius: 999,
                        border: 'none',
                        padding: 0,
                        cursor: 'pointer',
                        background: idx === previewIdx ? '#ff2442' : 'var(--line)',
                      }}
                    />
                  ))}
                </div>
              )}

              {/* 标题、正文与蓝色话题 */}
              <div style={{ padding: '10px 14px 12px', display: 'flex', flexDirection: 'column', gap: 6 }}>
                <div style={{ fontSize: 14.5, fontWeight: 700, lineHeight: 1.4, color: 'var(--fg)' }}>
                  {title.trim() || t('pubHub.xhs.prevTitlePh')}
                </div>
                <div
                  style={{
                    fontSize: 12.5,
                    lineHeight: 1.65,
                    color: 'var(--fg2)',
                    whiteSpace: 'pre-wrap',
                    wordBreak: 'break-word',
                    maxHeight: previewExpanded ? 320 : 120,
                    overflowY: 'auto',
                  }}
                >
                  {content.trim() || t('pubHub.xhs.prevBodyPh')}
                </div>
                {content.length > 120 && (
                  <button
                    type="button"
                    onClick={() => setPreviewExpanded((v) => !v)}
                    style={{
                      alignSelf: 'flex-start',
                      border: 'none',
                      background: 'none',
                      padding: 0,
                      color: '#2563eb',
                      fontSize: 12,
                      cursor: 'pointer',
                    }}
                  >
                    {previewExpanded ? t('pubHub.muse.collapse') : t('pubHub.xhs.expandFull')}
                  </button>
                )}
                {tags.length > 0 && (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5, fontSize: 12, color: '#2563eb' }}>
                    {tags.map((tg) => (
                      <span key={tg}>#{tg}</span>
                    ))}
                  </div>
                )}
                <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>
                  {visLabel(visibility)}
                  {isOriginal ? t('pubHub.xhs.origSuffix') : ''}
                  {scheduleEnabled && scheduleAt ? t('pubHub.xhs.schedSuffix') : ''}
                </div>
              </div>

              {/* 手机底部互动栏 */}
              <div
                style={{
                  padding: '8px 14px 10px',
                  borderTop: '1px solid var(--line)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  fontSize: 11.5,
                  color: 'var(--fg3)',
                }}
              >
                <span
                  style={{
                    flex: 1,
                    marginRight: 10,
                    padding: '4px 10px',
                    borderRadius: 999,
                    background: 'var(--bg2)',
                  }}
                >
                  {t('pubHub.xhs.saySomething')}
                </span>
                <span>{t('pubHub.xhs.phoneActions')}</span>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ==================== TAB 1.5: 📦 全平台统一素材库（小红书内置） ==================== */}
      {(visitedTabs.assets || tab === 'assets') && (
        <div style={{ display: tab === 'assets' ? 'block' : 'none' }}>
          <MediaAssetLibrary sourcePlatform="xiaohongshu" uploadSource="xhs_upload" />
        </div>
      )}

      {/* ==================== TAB 2: 💡 思路获取 & 历史 ==================== */}
      {(visitedTabs.ideas || tab === 'ideas') && (
        <div style={{ display: tab === 'ideas' ? 'block' : 'none' }}>
        <Stack gap={14}>
          {ideasErr && <ErrorBox error={ideasErr} onRetry={() => void loadIdeas()} onClose={() => setIdeasErr(null)} />}

          <Card
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('pubHub.xhs.ideasCardTitle')}</span>
                <HelpTipPopover
                  size="sm"
                  title={t('pubHub.xhs.ideasHelpTitle')}
                  content={t('pubHub.xhs.ideasHelpBody')}
                />
              </span>
            }
          >
            <Stack gap={10}>
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 160px), 1fr))',
                  gap: 10,
                }}
              >
                <Field label={t('pubHub.xhs.domainLabel')}>
                  <Input
                    value={ideaDomain}
                    onChange={setIdeaDomain}
                    placeholder={t('pubHub.xhs.domainPh')}
                    disabled={ideasGenBusy}
                  />
                </Field>
                <Field label={t('pubHub.xhs.styleShort')}>
                  <Select
                    value={ideaStyle}
                    onChange={setIdeaStyle}
                    options={ideaStyles}
                    disabled={ideasGenBusy}
                  />
                </Field>
                <Field label={t('pubHub.xhs.countShort')}>
                  <Select
                    value={ideaCount}
                    onChange={setIdeaCount}
                    options={ideaCounts}
                    disabled={ideasGenBusy}
                  />
                </Field>
              </div>
              <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                <div style={{ flex: '1 1 280px' }}>
                  <Field label={t('pubHub.dy.extraLabel')}>
                    <Input
                      value={ideaExtra}
                      onChange={setIdeaExtra}
                      placeholder={t('pubHub.xhs.ideaExtraPh')}
                      disabled={ideasGenBusy}
                    />
                  </Field>
                </div>
                <Button size="sm" kind="primary" busy={ideasGenBusy} onClick={() => void handleGenerateIdeas()}>
                  {t('pubHub.xhs.getIdeasBtn')}
                </Button>
              </div>
            </Stack>
          </Card>

          <Card
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('pubHub.xhs.ideasHistTitle', { shown: filteredIdeas.length, total: ideas.length })}</span>
                <HelpTipPopover
                  size="sm"
                  title={t('pubHub.xhs.ideasHistHelpTitle')}
                  content={t('pubHub.xhs.ideasHistHelpBody')}
                />
              </span>
            }
            actions={
              <Button size="sm" kind="ghost" busy={ideasLoading} onClick={() => void loadIdeas()}>
                {t('pubHub.media.refresh')}
              </Button>
            }
          >
            <Stack gap={12}>
              {/* 筛选与实时搜索条 */}
              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                <div style={{ minWidth: 130 }}>
                  <Select
                    value={ideaStyleFilter}
                    onChange={setIdeaStyleFilter}
                    options={[{ value: '', label: t('pubHub.xhs.allStyles') }, ...ideaStyles]}
                  />
                </div>
                <div style={{ flex: '1 1 220px' }}>
                  <Input
                    value={ideaSearch}
                    onChange={setIdeaSearch}
                    placeholder={t('pubHub.xhs.ideaSearchPh')}
                  />
                </div>
                <div className="hstack" style={{ gap: 4 }}>
                  {(
                    [
                      ['all', t('pubHub.dy.filterAll')],
                      ['new', t('pubHub.xhs.stNew')],
                      ['used', t('pubHub.xhs.stUsed')],
                      ['published', t('pubHub.xhs.stPublished')],
                    ] as const
                  ).map(([k, lb]) => (
                    <Button
                      key={k}
                      size="sm"
                      kind={ideaStatusFilter === k ? 'primary' : 'ghost'}
                      onClick={() => setIdeaStatusFilter(k)}
                    >
                      {lb}
                    </Button>
                  ))}
                </div>
              </div>

              {filteredIdeas.length === 0 ? (
                <Empty label={t('pubHub.xhs.noIdeas')} hint={t('pubHub.xhs.noIdeasHint')} />
              ) : (
                <Stack gap={10}>
                  {filteredIdeas.map((it) => (
                    <div
                      key={it.id}
                      style={{
                        padding: '12px 14px',
                        borderRadius: 10,
                        border: '1px solid var(--line)',
                        background: 'var(--bg2)',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 8,
                      }}
                    >
                      <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                          <strong style={{ fontSize: 14.5 }}>{it.title}</strong>
                          <Badge tone={it.status === 'published' ? 'ok' : it.status === 'used' ? 'info' : 'neutral'}>
                            {it.status === 'published' ? t('pubHub.xhs.stPublished') : it.status === 'used' ? t('pubHub.xhs.stUsed') : t('pubHub.xhs.stNew')}
                          </Badge>
                          {it.domain && <Badge tone="neutral">{it.domain}</Badge>}
                          {it.style && <Badge tone="neutral">{it.style}</Badge>}
                        </div>
                        <span className="muted hint">{fmtTime(it.created_at)}</span>
                      </div>
                      {it.hook && (
                        <div style={{ fontSize: 13, color: 'var(--fg2)' }}>
                          <strong>{t('pubHub.xhs.hookPrefix')}</strong>
                          {it.hook}
                        </div>
                      )}
                      {it.points.length > 0 && (
                        <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.6 }}>
                          {it.points.map((pt, i) => (
                            <li key={i}>{pt}</li>
                          ))}
                        </ul>
                      )}
                      {it.tags.length > 0 && (
                        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                          {it.tags.map((tg) => (
                            <Badge key={tg} tone="neutral">#{tg}</Badge>
                          ))}
                        </div>
                      )}
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                        <Button size="sm" kind="primary" onClick={() => void handleUseIdea(it)}>
                          {t('pubHub.xhs.adoptToEditor')}
                        </Button>
                        {it.status !== 'published' && (
                          <Button size="sm" kind="ghost" onClick={() => void handleMarkIdea(it.id, 'published')}>
                            {t('pubHub.xhs.markPublished')}
                          </Button>
                        )}
                        <Button size="sm" kind="ghost" onClick={() => void handleDeleteIdea(it.id)}>
                          {t('pubHub.media.delete')}
                        </Button>
                      </div>
                    </div>
                  ))}
                </Stack>
              )}
            </Stack>
          </Card>
        </Stack>
        </div>
      )}

      {/* ==================== TAB 3: 🔥 爆文搜索 & 互动 ==================== */}
      {(visitedTabs.discover || tab === 'discover') && (
        <div style={{ display: tab === 'discover' ? 'block' : 'none' }}>
        <XhsDiscoverTab
          onAdoptNote={(note: XhsFeedNote) => {
            setAiTopic(note.title || t('pubHub.xhs.viralRemix'))
            if (note.url) setAiRefUrl(note.url)
            setAiRefName(note.title || note.note_id)
            setRefBoxOpen(true)
            setTab('editor')
            toast.success(t('pubHub.xhs.viralAdoptedToast'))
          }}
        />
        </div>
      )}

      {/* ==================== TAB 4: 🖼 生图服务配置 ==================== */}
      {(visitedTabs.image || tab === 'image') && (
        <div style={{ display: tab === 'image' ? 'block' : 'none' }}>
        <Stack gap={14}>
          {imgSvcErr && <ErrorBox error={imgSvcErr} onRetry={() => void loadImageServices()} onClose={() => setImgSvcErr(null)} />}

          <Card
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('pubHub.xhs.svcCardTitle', { n: imageServices.length })}</span>
                <HelpTipPopover
                  size="sm"
                  title={t('pubHub.xhs.svcHelpTitle')}
                  content={t('pubHub.xhs.svcHelpBody')}
                />
              </span>
            }
            actions={
              <div className="hstack" style={{ gap: 8 }}>
                <Button size="sm" kind="ghost" busy={imgSvcLoading} onClick={() => void loadImageServices()}>
                  {t('pubHub.media.refresh')}
                </Button>
                <Button size="sm" kind="primary" onClick={openNewImgSvc}>
                  {t('pubHub.xhs.addSvcBtn')}
                </Button>
              </div>
            }
          >
            {imageServices.length === 0 ? (
              <Stack gap={12}>
                <Empty
                  label={t('pubHub.xhs.noSvc')}
                  hint={t('pubHub.xhs.noSvcHint')}
                />
                <div style={{ display: 'flex', justifyContent: 'center' }}>
                  <Button size="sm" kind="primary" onClick={openNewImgSvc}>
                    {t('pubHub.xhs.addFirstSvcBtn')}
                  </Button>
                </div>
              </Stack>
            ) : (
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))',
                  gap: 12,
                }}
              >
                {imageServices.map((s) => {
                  const tr = svcTestResults[s.id]
                  return (
                    <div
                      key={s.id}
                      style={{
                        padding: 14,
                        borderRadius: 12,
                        border: s.is_default ? '1.5px solid #ff2442' : '1px solid var(--line)',
                        background: 'var(--bg2)',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 8,
                      }}
                    >
                      <div className="hstack" style={{ justifyContent: 'space-between', gap: 8 }}>
                        <strong style={{ fontSize: 14.5 }}>{s.name}</strong>
                        <div className="hstack" style={{ gap: 4 }}>
                          {s.is_default && <Badge tone="ok">{t('pubHub.xhs.defaultActive')}</Badge>}
                          <Badge tone="info">{s.protocol || t('pubHub.xhs.autoDetect')}</Badge>
                        </div>
                      </div>
                      <div style={{ fontSize: 12, color: 'var(--fg2)', display: 'flex', flexDirection: 'column', gap: 4 }}>
                        <div>{t('pubHub.xhs.modelColon')}<Mono>{s.model}</Mono></div>
                        <div className="clamp-1">{t('pubHub.xhs.urlColon')}<Mono>{s.base_url}</Mono></div>
                        <div>API Key：<Mono>{s.api_key_masked || (s.has_api_key ? t('pubHub.xhs.encryptedStored') : t('pubHub.xhs.notSet'))}</Mono></div>
                        {s.size && <div>{t('pubHub.xhs.sizeColon')}<Mono>{s.size}</Mono></div>}
                      </div>
                      {s.ref_image && (
                        <div className="hstack" style={{ gap: 8 }}>
                          <XhsAuthImage
                            src={s.ref_image}
                            alt={t('pubHub.xhs.charRefAlt')}
                            style={{ width: 38, height: 50, objectFit: 'cover', borderRadius: 6, border: '1px solid var(--line)' }}
                          />
                          <span className="muted" style={{ fontSize: 11.5 }}>{t('pubHub.xhs.charRefBound')}</span>
                        </div>
                      )}
                      {tr && (
                        <div
                          style={{
                            padding: '6px 8px',
                            borderRadius: 8,
                            fontSize: 12,
                            background: tr.ok ? 'rgba(16,185,129,0.1)' : 'rgba(239,68,68,0.1)',
                            color: tr.ok ? '#059669' : '#dc2626',
                          }}
                        >
                          {tr.ok
                            ? t('pubHub.xhs.testPassDetail', { ms: tr.latency_ms, kb: tr.size_kb ?? 0 })
                            : t('pubHub.xhs.testFailDetail', { err: tr.error || t('pubHub.media.unknownErr') })}
                        </div>
                      )}
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', marginTop: 4 }}>
                        {!s.is_default && (
                          <Button size="sm" kind="primary" onClick={() => void handleSetDefaultImgSvc(s.id)}>
                            {t('pubHub.xhs.setDefaultBtn')}
                          </Button>
                        )}
                        <Button
                          size="sm"
                          busy={Boolean(svcTestingIds[s.id])}
                          onClick={() => void handleTestImgSvc(s.id)}
                        >
                          {t('pubHub.xhs.testPingBtn')}
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => openEditImgSvc(s)}>
                          {t('pubHub.media.edit')}
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => void handleDeleteImgSvc(s.id)}>
                          {t('pubHub.media.delete')}
                        </Button>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </Card>

          <Modal
            open={svcModalOpen}
            title={svcEditId ? t('pubHub.xhs.editSvcTitle') : t('pubHub.xhs.newSvcTitle')}
            onClose={() => setSvcModalOpen(false)}
          >
            <Stack gap={10}>
              <Field label={t('pubHub.xhs.svcNameLabel')}>
                <Input value={svcName} onChange={setSvcName} placeholder={t('pubHub.xhs.svcNamePh')} />
              </Field>
              <Field label={t('pubHub.xhs.svcProtoLabel')}>
                <Select value={svcProtocol} onChange={setSvcProtocol} options={imgProtocols} />
              </Field>
              <Field label={`${t('pageUi.llm.baseUrl')} *`}>
                <Input
                  value={svcBaseUrl}
                  onChange={setSvcBaseUrl}
                  placeholder={t('pubHub.xhs.svcUrlPh')}
                />
              </Field>
              <Field label={t('pubHub.xhs.svcModelLabel')}>
                <Stack gap={6}>
                  <Input value={svcModel} onChange={setSvcModel} placeholder="gpt-image-1 / dall-e-3 / gemini-2.5-flash-image" />
                  <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>
                    {IMG_MODEL_PRESETS.map((m) => (
                      <button
                        key={m}
                        type="button"
                        onClick={() => setSvcModel(m)}
                        style={{
                          fontSize: 11,
                          padding: '2px 7px',
                          borderRadius: 6,
                          border: '1px solid var(--line)',
                          background: svcModel === m ? 'rgba(255,36,66,0.1)' : 'var(--bg2)',
                          color: svcModel === m ? '#ff2442' : 'var(--fg2)',
                          cursor: 'pointer',
                        }}
                      >
                        {m}
                      </button>
                    ))}
                  </div>
                </Stack>
              </Field>
              <Field
                label={svcEditId ? t('pubHub.xhs.svcKeyKeep') : 'API Key *'}
                hint={t('pubHub.xhs.svcKeyPh')}
              >
                <input
                  type="password"
                  className="input"
                  autoComplete="new-password"
                  value={svcApiKey}
                  placeholder="sk-..."
                  onChange={(e) => setSvcApiKey(e.target.value)}
                />
              </Field>
              <Field label={t('pubHub.xhs.svcSizeLabel')}>
                <Input value={svcSize} onChange={setSvcSize} placeholder={t('pubHub.xhs.svcSizePh')} />
              </Field>
              <Field label={t('pubHub.xhs.svcRefLabel')}>
                <div className="hstack" style={{ gap: 8 }}>
                  <input
                    ref={svcRefImgInputRef}
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    style={{ display: 'none' }}
                    onChange={(e) => void handleUploadSvcRefImg(e)}
                  />
                  <Button
                    size="sm"
                    busy={svcRefUploadBusy}
                    onClick={() => svcRefImgInputRef.current?.click()}
                  >
                    {t('pubHub.xhs.uploadRefImgBtn')}
                  </Button>
                  {svcRefImage && (
                    <>
                      <XhsAuthImage
                        src={svcRefImage}
                        alt={t('pubHub.xhs.refPreviewAlt')}
                        style={{ width: 42, height: 56, objectFit: 'cover', borderRadius: 6 }}
                      />
                      <Button size="sm" kind="ghost" onClick={() => setSvcRefImage('')}>
                        {t('pubHub.gen.remove')}
                      </Button>
                    </>
                  )}
                </div>
              </Field>
              <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8, marginTop: 6 }}>
                <Button size="sm" kind="ghost" onClick={() => setSvcModalOpen(false)}>
                  {t('pubHub.cover.cancel')}
                </Button>
                <Button size="sm" kind="primary" busy={svcSaveBusy} onClick={() => void handleSaveImgSvc()}>
                  {t('pubHub.xhs.saveSvcBtn')}
                </Button>
              </div>
            </Stack>
          </Modal>
        </Stack>
        </div>
      )}

      {/* ==================== TAB 5: 🔍 链接解析 & 发布记录 ==================== */}
      {(visitedTabs.parse || tab === 'parse') && (
        <div style={{ display: tab === 'parse' ? 'block' : 'none' }}>
        <Stack gap={14}>
          {/* 小红书笔记链接解析 */}
          <Card
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('pubHub.xhs.parseCardTitle')}</span>
                <HelpTipPopover
                  size="sm"
                  title={t('pubHub.xhs.parseHelpTitle')}
                  content={t('pubHub.xhs.parseHelpBody')}
                />
              </span>
            }
          >
            <Stack gap={12}>
              <form onSubmit={handleParseNote}>
                <Stack gap={8}>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    <div style={{ flex: '1 1 300px' }}>
                      <Input
                        value={parseTarget}
                        onChange={setParseTarget}
                        placeholder={t('pubHub.xhs.parseInputPh')}
                        disabled={parseBusy}
                      />
                    </div>
                    <Button type="submit" size="sm" kind="primary" busy={parseBusy} disabled={!parseTarget.trim()}>
                      {t('pubHub.wb.startParse')}
                    </Button>
                  </div>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12.5, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={parseSaveLib}
                      onChange={(e) => setParseSaveLib(e.target.checked)}
                    />
                    <span className="muted">{t('pubHub.xhs.parseSaveLib')}</span>
                  </label>
                </Stack>
              </form>

              {parseErr && <ErrorBox error={parseErr} onClose={() => setParseErr(null)} />}

              {parsedNote && (
                <div
                  style={{
                    padding: 14,
                    borderRadius: 12,
                    border: '1px solid var(--line)',
                    background: 'var(--bg2)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 12,
                  }}
                >
                  <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'flex-start' }}>
                    {parsedNote.cover && (() => {
                      const safeCover = safeExternalUrl(parsedNote.cover)
                      const coverImg = (
                        <img
                          src={safeCover || parsedNote.cover}
                          alt={parsedNote.title || t('pubHub.disc.coverAlt')}
                          referrerPolicy="no-referrer"
                          style={{ width: 150, height: 185, objectFit: 'cover', borderRadius: 10 }}
                        />
                      )
                      return safeCover ? (
                        <a href={safeCover} target="_blank" rel="noopener noreferrer">
                          {coverImg}
                        </a>
                      ) : (
                        coverImg
                      )
                    })()}
                    <div style={{ flex: '1 1 260px', display: 'flex', flexDirection: 'column', gap: 8 }}>
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <Badge tone="info">{t('pubHub.xhs.xhsNoteBadge')}</Badge>
                        {parsedNote.savedToLibrary && <Badge tone="ok">{t('pubHub.xhs.savedLibBadge')}</Badge>}
                        {parsedNote.itemId && <Mono>{parsedNote.itemId}</Mono>}
                      </div>
                      <h3 style={{ margin: 0, fontSize: 15.5 }}>{parsedNote.title || t('pubHub.dy.untitledParen')}</h3>
                      {parsedNote.authorName && (
                        <div className="hstack" style={{ gap: 6, fontSize: 12.5 }}>
                          {parsedNote.authorAvatar && (
                            <img
                              src={parsedNote.authorAvatar}
                              alt={parsedNote.authorName}
                              referrerPolicy="no-referrer"
                              style={{ width: 20, height: 20, borderRadius: '50%' }}
                            />
                          )}
                          <strong>{parsedNote.authorName}</strong>
                          {parsedNote.authorUid && <span className="muted">UID: <Mono>{parsedNote.authorUid}</Mono></span>}
                        </div>
                      )}
                      {parsedNote.desc && (
                        <div
                          style={{
                            fontSize: 12.5,
                            color: 'var(--fg2)',
                            whiteSpace: 'pre-wrap',
                            maxHeight: 140,
                            overflowY: 'auto',
                            padding: 8,
                            borderRadius: 8,
                            background: 'var(--bg3)',
                          }}
                        >
                          {parsedNote.desc}
                        </div>
                      )}
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                        <Button size="sm" kind="primary" onClick={handleUseParsedAsRef}>
                          {t('pubHub.xhs.loadAsRefBtn')}
                        </Button>
                        {safeExternalUrl(parsedNote.url) && (
                          <a
                            href={safeExternalUrl(parsedNote.url)}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="btn btn-default btn-sm"
                          >
                            {t('pubHub.xhs.openOrigNote')}
                          </a>
                        )}
                      </div>
                    </div>
                  </div>
                  <StatRow min={110}>
                    <StatTile label={t('pubHub.wb.stat.likes')} value={fmtNum(parsedNote.likes)} />
                    <StatTile label={t('pubHub.wb.stat.favorites')} value={fmtNum(parsedNote.favorites)} />
                    <StatTile label={t('pubHub.wb.stat.comments')} value={fmtNum(parsedNote.comments)} />
                    <StatTile label={t('pubHub.wb.stat.shares')} value={fmtNum(parsedNote.shares)} />
                  </StatRow>
                  {parsedNote.images.length > 1 && (
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(100px, 1fr))', gap: 8 }}>
                      {parsedNote.images.map((u, i) => {
                        const safeImg = safeExternalUrl(u)
                        const imgEl = (
                          <img
                            src={safeImg || u}
                            alt={t('pubHub.wb.imgNAlt', { n: i + 1 })}
                            referrerPolicy="no-referrer"
                            style={{ width: '100%', height: 100, objectFit: 'cover', borderRadius: 8 }}
                          />
                        )
                        return safeImg ? (
                          <a key={`${u}-${i}`} href={safeImg} target="_blank" rel="noopener noreferrer">
                            {imgEl}
                          </a>
                        ) : (
                          <span key={`${u}-${i}`}>{imgEl}</span>
                        )
                      })}
                    </div>
                  )}
                </div>
              )}
            </Stack>
          </Card>

          {/* 定时状态核验 */}
          <Card
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('pubHub.xhs.timingCardTitle')}</span>
                <HelpTipPopover
                  size="sm"
                  title={t('pubHub.xhs.timingHelpTitle')}
                  content={t('pubHub.xhs.timingHelpBody')}
                />
              </span>
            }
          >
            <Stack gap={10}>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <div style={{ flex: '1 1 260px' }}>
                  <Input
                    value={checkNoteId}
                    onChange={setCheckNoteId}
                    placeholder={t('pubHub.xhs.timingPh')}
                    disabled={noteStatusBusy}
                  />
                </div>
                <Button
                  size="sm"
                  kind="primary"
                  busy={noteStatusBusy}
                  disabled={!checkNoteId.trim() || !activeAccount}
                  onClick={() => void handleCheckNoteStatus()}
                >
                  {t('pubHub.xhs.checkStatusBtn')}
                </Button>
              </div>
              {noteStatusRes && (
                <div style={{ padding: 10, borderRadius: 8, background: 'var(--bg2)', fontSize: 13 }}>
                  <div className="hstack" style={{ gap: 8, marginBottom: 4 }}>
                    <Badge tone={noteStatusRes.ok ? 'ok' : 'warn'}>{noteStatusRes.ok ? t('pubHub.xhs.queryOk') : t('pubHub.xhs.queryFail')}</Badge>
                    {noteStatusRes.title && <strong>{noteStatusRes.title}</strong>}
                    {noteStatusRes.scheduled_at && <Badge tone="info">⏰ {noteStatusRes.scheduled_at}</Badge>}
                  </div>
                  <div style={{ color: 'var(--fg2)' }}>{noteStatusRes.detail}</div>
                </div>
              )}
            </Stack>
          </Card>

          {/* 发布历史 */}
          {historyErr && <ErrorBox error={historyErr} onRetry={() => void loadHistory()} onClose={() => setHistoryErr(null)} />}
          <Card
            title={t('pubHub.xhs.histCardTitle', { n: history.length })}
            actions={
              <Button size="sm" kind="ghost" busy={historyLoading} onClick={() => void loadHistory()}>
                {t('pubHub.media.refresh')}
              </Button>
            }
          >
            {history.length === 0 ? (
              <Empty label={t('pubHub.xhs.noHist')} hint={t('pubHub.xhs.noHistHint')} />
            ) : (
              <Stack gap={10}>
                {history.map((rec) => (
                  <div
                    key={rec.id}
                    style={{
                      padding: '10px 14px',
                      borderRadius: 10,
                      border: '1px solid var(--line)',
                      background: 'var(--bg2)',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 6,
                    }}
                  >
                    <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                      <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                        <Badge tone={rec.ok ? 'ok' : 'bad'}>{rec.ok ? t('pubHub.xhs.okShort') : t('pubHub.xhs.failShort')}</Badge>
                        <strong>{rec.title || t('pubHub.dy.untitledParen')}</strong>
                        <Badge tone="neutral">{visLabel(rec.visibility)}</Badge>
                        {rec.schedule_at && <Badge tone="info">⏰ {rec.schedule_at}</Badge>}
                      </div>
                      <span className="muted hint">{fmtTime(rec.created_at)}</span>
                    </div>
                    <div style={{ fontSize: 12.5, color: 'var(--fg2)', whiteSpace: 'pre-wrap' }}>{rec.detail}</div>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      {rec.note_id && (
                        <>
                          <Mono>{rec.note_id}</Mono>
                          <CopyButton text={rec.note_id} label={t('pubHub.wb.copyId')} />
                          <Button size="sm" kind="ghost" onClick={() => void handleCheckNoteStatus(rec.note_id)}>
                            {t('pubHub.xhs.checkTimingBtn')}
                          </Button>
                        </>
                      )}
                      {safeHttpUrl(rec.share_link) && (
                        <a
                          href={safeHttpUrl(rec.share_link)}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="btn btn-default btn-sm"
                        >
                          {t('pubHub.xhs.openNote')}
                        </a>
                      )}
                    </div>
                  </div>
                ))}
              </Stack>
            )}
          </Card>
        </Stack>
        </div>
      )}
      {/* 3:4 文字封面生成器弹窗（零 API 成本，自动插入为第 1 张封面或视频封面） */}
      <XhsCoverMaker
        open={coverMakerOpen}
        defaultTitle={title || aiTopic}
        defaultSub={content.replace(/\s+/g, ' ').slice(0, 48)}
        defaultTag={tags[0] || aiStyle}
        onClose={() => setCoverMakerOpen(false)}
        onCreated={(item) => {
          if (noteType === 'video') {
            setVideoCover({
              id: item.asset_id || item.file_id,
              kind: 'image',
              title: title.slice(0, 24) || t('pubHub.xhs.textCoverTitle'),
              tags: [t('pubHub.plat.xhs'), t('pubHub.cover.tagTextCover')],
              source: 'xhs_cover',
              source_platform: 'xiaohongshu',
              mime: item.mime || 'image/png',
              size_bytes: item.size_bytes || 0,
              url: item.asset_url || item.url,
              created_at: Date.now() / 1000,
            })
          } else {
            setImages((prev) => [item, ...prev].slice(0, 18))
            setPreviewIdx(0)
          }
        }}
      />

      {/* 视频笔记：从全平台统一素材库选视频弹窗 */}
      <MediaAssetPickerModal
        open={videoPickerOpen}
        acceptKind="video"
        multiple={false}
        maxSelect={1}
        title={t('pubHub.xhs.pickVidModal')}
        sourcePlatform="xiaohongshu"
        uploadSource="xhs_upload"
        onClose={() => setVideoPickerOpen(false)}
        onSelect={(picked) => {
          if (picked[0]) {
            setVideoAsset(picked[0])
            toast.success(t('pubHub.xhs.vidPickedToast', { name: picked[0].title || picked[0].id }))
          }
        }}
      />

      {/* 视频笔记：从全平台统一素材库选封面图弹窗 */}
      <MediaAssetPickerModal
        open={videoCoverPickerOpen}
        acceptKind="image"
        multiple={false}
        maxSelect={1}
        title={t('pubHub.xhs.pickVidCoverModal')}
        sourcePlatform="xiaohongshu"
        uploadSource="xhs_upload"
        onClose={() => setVideoCoverPickerOpen(false)}
        onSelect={(picked) => {
          if (picked[0]) {
            setVideoCover(picked[0])
            toast.success(t('pubHub.xhs.vidCoverSetToast', { name: picked[0].title || picked[0].id }))
          }
        }}
      />

      {/* 从全平台统一素材库选图弹窗（支持 Muse 生图、小红书历史图、本地上传图） */}
      <MediaAssetPickerModal
        open={assetPickerOpen}
        acceptKind="image"
        multiple
        maxSelect={Math.max(1, 18 - images.length)}
        title={t('pubHub.xhs.pickImgsModal')}
        sourcePlatform="xiaohongshu"
        uploadSource="xhs_upload"
        onClose={() => setAssetPickerOpen(false)}
        onSelect={(picked) => {
          const mapped: UploadedImageItem[] = picked.map((a) => ({
            file_id: a.id,
            url: a.url,
            mime: a.mime,
            width: a.width,
            height: a.height,
            size_bytes: a.size_bytes,
          }))
          setImages((prev) => [...prev, ...mapped].slice(0, 18))
          toast.success(t('pubHub.xhs.imgsAddedToast', { n: mapped.length }))
        }}
      />

      {/* 多租户笔记草稿箱弹窗 */}
      <Modal
        open={draftsModalOpen}
        title={t('pubHub.xhs.draftModalTitle', { n: drafts.length })}
        onClose={() => setDraftsModalOpen(false)}
      >
        <Stack gap={10}>
          <div className="hstack" style={{ justifyContent: 'space-between' }}>
            <span className="muted" style={{ fontSize: 12 }}>
              {t('pubHub.xhs.draftModalSub')}
            </span>
            <Button size="sm" kind="ghost" busy={draftsLoading} onClick={() => void loadDrafts()}>
              {t('pubHub.media.refresh')}
            </Button>
          </div>
          {drafts.length === 0 ? (
            <Empty label={t('pubHub.xhs.noDrafts')} hint={t('pubHub.xhs.noDraftsHint')} />
          ) : (
            <Stack gap={8}>
              {drafts.map((d) => (
                <div
                  key={d.id}
                  style={{
                    padding: '10px 12px',
                    borderRadius: 10,
                    border: activeDraftId === d.id ? '1.5px solid #ff2442' : '1px solid var(--line)',
                    background: 'var(--bg2)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 6,
                  }}
                >
                  <div className="hstack" style={{ justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                    <div className="hstack" style={{ gap: 6 }}>
                      <strong style={{ fontSize: 13.5 }}>{d.title || t('pubHub.dy.untitledDraft')}</strong>
                      {activeDraftId === d.id && <Badge tone="info">{t('pubHub.xhs.editingBadge')}</Badge>}
                    </div>
                    <span className="muted hint">{fmtTime(d.updated_at)}</span>
                  </div>
                  {d.content && (
                    <div className="clamp-2 muted" style={{ fontSize: 12 }}>
                      {d.content}
                    </div>
                  )}
                  <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                    <div className="hstack" style={{ gap: 6, fontSize: 11.5 }}>
                      <Badge tone="neutral">{visLabel(d.visibility)}</Badge>
                      <span className="muted">{t('pubHub.xhs.draftImgsCount', { n: d.images.length })}</span>
                      <span className="muted">{t('pubHub.xhs.draftTagsCount', { n: d.tags.length })}</span>
                    </div>
                    <div className="hstack" style={{ gap: 6 }}>
                      <Button size="sm" kind="primary" onClick={() => handleLoadDraft(d)}>
                        {t('pubHub.dy.loadEdit')}
                      </Button>
                      <Button size="sm" kind="ghost" onClick={() => void handleDeleteDraft(d.id)}>
                        {t('pubHub.media.delete')}
                      </Button>
                    </div>
                  </div>
                </div>
              ))}
            </Stack>
          )}
        </Stack>
      </Modal>
    </Stack>
  )
}
