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
import { ApiError, api, getConsoleToken } from '../api'
import { getDeviceFingerprint } from '../lib/fingerprint'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { useMediaUpload } from '../MediaUploadContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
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
import { PublishFlowShell, type PublishFlowStepId } from './PublishFlowWizard'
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
type Visibility = '仅自己可见' | '公开可见' | '仅互关好友可见'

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

const NOTE_STYLES = [
  { value: '种草干货', label: '种草干货（方法+高信息密度）' },
  { value: '爆款标题党', label: '爆款标题党（强钩子+引导互动）' },
  { value: '清单合集', label: '清单合集（编号罗列+高收藏）' },
  { value: '故事经历', label: '故事经历（第一人称+强共鸣）' },
  { value: '避雷拔草', label: '避雷拔草（直白指坑+高讨论）' },
  { value: '测评对比', label: '测评对比（优缺点拆解+适用人群）' },
  { value: '保姆级教程', label: '保姆级教程（Step1/2/3+避坑）' },
  { value: '好物开箱', label: '好物开箱（细节体验+性价比）' },
  { value: '闺蜜安利', label: '闺蜜安利（聊天口吻+高转化）' },
  { value: '专业科普', label: '专业科普（通俗类比+消除误区）' },
]

const AUDIENCE_OPTIONS = [
  { value: '', label: '不限受众（默认通用）' },
  { value: '职场打工人', label: '职场打工人（效率/省时/通勤）' },
  { value: '学生党', label: '学生党（高性价比/平价/宿舍）' },
  { value: '独居青年', label: '独居青年（租房/极简/生活仪式感）' },
  { value: '精致宝妈', label: '精致宝妈（育儿/家居/省心好物）' },
  { value: '美妆护肤党', label: '美妆护肤党（成分/实测/肤质适配）' },
  { value: '数码极客', label: '数码极客（参数对比/真实体验）' },
  { value: '副业创业者', label: '副业创业者（变现/工具/复盘）' },
]

const EMOJI_LEVELS = [
  { value: 'medium', label: '适中自然（推荐）' },
  { value: 'low', label: '克制偏少' },
  { value: 'rich', label: '丰富活泼' },
  { value: 'none', label: '纯文字无 Emoji' },
]

const HOT_TOPIC_SEEDS = [
  '独居10平出租屋低成本改造',
  '打工人一周高效带饭清单',
  '零基础AI效率工具实测',
  '新手避坑省钱攻略',
]

const QUICK_EXTRA_CHIPS = [
  '结尾引导评论互动',
  '口语化去AI味',
  '分点编号方便收藏',
  '加入真实避坑细节',
  '带成本与数据对比',
]

const IMG_COUNT_PRESETS = ['0', '3', '6', '9']
const WORD_COUNT_PRESETS = ['150', '300', '600', '1000', '1500']

const REWRITE_ACTIONS = [
  { mode: 'polish', label: '✨ 润色' },
  { mode: 'humanize', label: '去 AI 味' },
  { mode: 'expand', label: '扩写细节' },
  { mode: 'shorten', label: '精简提炼' },
  { mode: 'add_emoji', label: '补 Emoji' },
  { mode: 'safe_fix', label: '🛡 安全替词' },
] as const

const IDEA_STYLES = [
  { value: '通用爆款', label: '通用爆款' },
  { value: '干货教程', label: '干货教程' },
  { value: '种草好物', label: '种草好物' },
  { value: '避雷拔草', label: '避雷拔草' },
  { value: '故事经历', label: '故事经历' },
  { value: '观点输出', label: '观点输出' },
]

const IDEA_COUNTS = [
  { value: '3', label: '3 条' },
  { value: '6', label: '6 条（推荐）' },
  { value: '9', label: '9 条' },
  { value: '12', label: '12 条' },
]

const GEN_MODES: { value: GenMode; label: string }[] = [
  { value: 'both', label: '图文兼顾（配图+正文）' },
  { value: 'image', label: '偏向多图（正文精简≤150字）' },
  { value: 'text', label: '偏向长文（深度文字不生图）' },
]

const IMG_PROTOCOLS = [
  { value: '', label: '自动识别（按模型/域名）' },
  { value: 'openai', label: 'OpenAI 兼容（dall-e-3 / gpt-image-1 / Grok）' },
  { value: 'gemini', label: 'Gemini 生图（gemini-2.5-flash-image）' },
  { value: 'sensenova', label: 'SenseNova 商汤（支持人物参考图编辑）' },
]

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
    reader.onerror = () => reject(new Error(`读取文件失败：${file.name}`))
    reader.readAsDataURL(file)
  })
}

function formatDatetimeLocal(dt: Date): string {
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

/** 租户隔离图片安全加载组件：通过认证头拉取图片转 blob URL，绝不在 URL 泄露 Token。 */
function XhsAuthImage(props: { src: string; alt: string; style?: CSSProperties }) {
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
        图片加载失败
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
        加载中…
      </div>
    )
  }
  return <img src={blobUrl} alt={props.alt} style={props.style} />
}

// ---------------------------------------------------------------- 主组件

export default function XhsStudioPanel() {
  const navigate = useNavigate()
  const { user } = useAuth()
  const [searchParams, setSearchParams] = useSearchParams()
  const { accounts, activeAccountId, setActive } = useAccount()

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
    const q = (searchParams.get('tab') || '').trim().toLowerCase()
    if (q === 'history') {
      setTabState('parse')
    } else if (VALID_TABS.includes(q as StudioTab)) {
      setTabState(q as StudioTab)
    }
  }, [searchParams])

  const setTab = (next: StudioTab) => {
    setTabState(next)
    setSearchParams({ tab: next }, { replace: true })
  }

  // ---------------- 1. 笔记版式 & AI 成稿 & 生图 & 协议发布 ----------------
  const [aiTopic, setAiTopic] = useState(sessionDraft.aiTopic ?? '')
  const [aiStyle, setAiStyle] = useState(sessionDraft.aiStyle || '种草干货')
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
    })
  }, [user?.id, flowStep, noteType, aiTopic, aiStyle, aiExtra, title, content, tags, images, videoAsset, videoCover, xhsLocation])
  const [previewIdx, setPreviewIdx] = useState(0)
  const [previewExpanded, setPreviewExpanded] = useState(false)

  const [visibility, setVisibility] = useState<Visibility>('仅自己可见')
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
  const [ideaStyle, setIdeaStyle] = useState('通用爆款')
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
      setIdeasErr(toApiErr(e, '加载选题库失败'))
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
      setImgSvcErr(toApiErr(e, '加载生图服务失败'))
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
      setHistoryErr(toApiErr(e, '加载发布记录失败'))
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
      toast.warn('参考文档超过 3MB 上限')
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
      if (data.ok === false) throw new Error(data.error || '上传解析失败')
      setAiRefText(String(data.text || ''))
      setAiRefName(String(data.name || file.name))
      setRefBoxOpen(true)
      toast.success(`已解析参考文档：${data.name || file.name}`)
    } catch (err) {
      setEditorErr(toApiErr(err, '参考文件解析失败'))
    } finally {
      setRefUploadBusy(false)
    }
  }

  const handleGenerateNote = async () => {
    const t = aiTopic.trim()
    if (!t) {
      toast.warn('请先输入笔记主题或关键词')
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
          topic: t,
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
      if (res.warn) toast.warn(res.warn, { title: '已成稿（含降级提示）' })
      else {
        toast.success(
          res.used_llm
            ? `已由模型${res.model ? ` (${res.model})` : ''}完成小红书成稿`
            : '已使用小红书模板生成草稿',
          { title: '成稿完成' },
        )
      }
      if (autoGenImages && aiMode !== 'text' && nextPrompts.length > 0 && imageServices.length > 0) {
        void handleGenAllImages(nextPrompts)
      }
    } catch (err) {
      setEditorErr(toApiErr(err, 'AI 生成笔记失败'))
    } finally {
      setGenBusy(false)
    }
  }

  // ---------------- 动作：标题裂变 / 正文改写 / 违禁词体检 / 官方话题联想 / 草稿箱 ----------------

  const handleGenTitleVariants = async () => {
    const seed = aiTopic.trim() || title.trim()
    if (!seed && !content.trim()) {
      toast.warn('请先填写主题、标题或正文再裂变标题')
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
      if (arr.length) toast.success(`已裂变 ${arr.length} 个不同点击钩子标题，点击即可替换`)
    } catch (err) {
      setEditorErr(toApiErr(err, '标题裂变失败'))
    } finally {
      setTitlesBusy(false)
    }
  }

  const handleRewriteContent = async (mode: string) => {
    if (!content.trim()) {
      toast.warn('请先填写或生成正文内容')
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
      toast.success('正文改写完成')
    } catch (err) {
      setEditorErr(toApiErr(err, '正文改写失败'))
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
      const r = await api.post<ComplianceReport>(
        '/api/platforms/xiaohongshu/studio/compliance',
        { title: title.trim(), content: content.trim(), tags },
      )
      setCompliance(r)
      if (r.level === 'safe') toast.success(`合规体检满分 (${r.score} 分)，未检出限流/违禁词`)
      else toast.warn(`合规分 ${r.score} 分，检出 ${r.hit_count} 处待优化词`, { title: '建议先替换敏感词' })
    } catch (err) {
      setEditorErr(toApiErr(err, '违禁词体检失败'))
    } finally {
      setComplianceBusy(false)
    }
  }

  const handleSearchTopics = async () => {
    const kw = (tagInput.trim() || aiTopic.trim() || title.trim()).replace(/^#+/, '').slice(0, 24)
    if (!kw) {
      toast.warn('请先在标签框或主题中输入关键词')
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
        toast.warn(r.error || '联想官方话题暂不可用（可先扫码登录小红书账号）')
      } else {
        const list = Array.isArray(r.topics) ? r.topics : []
        setTopicSuggestions(list)
        if (list.length === 0) toast.warn(`未找到「${kw}」对应的官方话题，可换更短词重试`)
        else toast.success(`联想出 ${list.length} 个官方真实话题，点击即可加入标签`)
      }
    } catch (err) {
      setEditorErr(toApiErr(err, '官方话题联想失败'))
    } finally {
      setTopicSearchBusy(false)
    }
  }

  const handleSaveDraft = async () => {
    if (!title.trim() && !content.trim() && images.length === 0) {
      toast.warn('当前笔记内容为空，无需保存草稿')
      return
    }
    setDraftSaveBusy(true)
    try {
      const r = await api.post<{ ok: boolean; draft?: XhsDraftItem }>(
        '/api/platforms/xiaohongshu/studio/drafts',
        {
          id: activeDraftId,
          title: title.trim() || aiTopic.trim() || '未命名笔记草稿',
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
      toast.success(activeDraftId ? '已更新当前笔记草稿' : '已保存到我的草稿箱')
      void loadDrafts()
    } catch (err) {
      setEditorErr(toApiErr(err, '保存草稿失败'))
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
    if (d.visibility === '公开可见' || d.visibility === '仅互关好友可见' || d.visibility === '仅自己可见') {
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
    toast.success(`已载入草稿「${d.title || '未命名'}」`)
  }

  const handleDeleteDraft = async (did: string) => {
    try {
      await api.del(`/api/platforms/xiaohongshu/studio/drafts/${encodeURIComponent(did)}`)
      setDrafts((prev) => prev.filter((x) => x.id !== did))
      if (activeDraftId === did) setActiveDraftId(null)
      toast.success('已删除草稿')
    } catch (err) {
      setEditorErr(toApiErr(err, '删除草稿失败'))
    }
  }

  // ---------------- 动作：单张 / 批量 AI 配图生成 ----------------

  const handleGenSingleImage = async (idx: number, promptText: string) => {
    const p = promptText.trim()
    if (!p) return
    if (imageServices.length === 0) {
      toast.warn('请先在「🖼 生图服务」页签新增一个生图服务配置')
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
        toast.success(`第 ${idx + 1} 张配图已生成并加入图集`)
      }
    } catch (err) {
      setEditorErr(toApiErr(err, `第 ${idx + 1} 张 AI 配图生成失败`))
    } finally {
      setPromptGenBusy((prev) => ({ ...prev, [idx]: false }))
    }
  }

  const handleGenAllImages = async (overridePrompts?: string[]) => {
    const promptsToRun = overridePrompts ?? imagePrompts
    if (!promptsToRun.length) return
    if (imageServices.length === 0) {
      toast.warn('请先在「🖼 生图服务」页签新增一个生图服务配置')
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
          setEditorErr(toApiErr(err, `第 ${i + 1} 张配图生成失败，已中断`))
          break
        } finally {
          setPromptGenBusy((prev) => ({ ...prev, [i]: false }))
        }
      }
      if (okCount > 0) toast.success(`已批量生成 ${okCount} 张配图并写入图集`)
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
      toast.warn('小红书单篇最多添加 10 个话题标签')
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
      tags: ['小红书', '图文配图'],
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
    toast.success('已导出小红书笔记发布 JSON')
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
      tags: ['小红书', '视频笔记'],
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
      toast.warn('请先填写笔记标题或正文')
      return
    }
    if (noteType === 'video') {
      if (!videoAsset) {
        toast.warn('小红书视频笔记请先选择或上传 1 个视频素材（支持 Muse 一键生成）')
        return
      }
    } else if (images.length === 0) {
      toast.warn('小红书图文发布至少需要 1 张图片')
      return
    }
    if (!activeAccount) {
      toast.warn('请先前往「个人管理面板 → 托管账号 → 小红书」完成扫码登录或导入 Cookie')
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
        detail: res.detail || (res.ok ? '发布成功' : '发布失败'),
        note_id: res.note_id || '',
        share_link: res.share_link || '',
        scheduled_at: res.scheduled_at || '',
      })
      if (res.ok) toast.success(res.detail || '小红书发布成功', { title: '发布完成' })
      else toast.warn(res.detail || '发布未通过', { title: res.need_verify ? '需本人验证' : '发布未成功' })
    } catch (err) {
      setEditorErr(toApiErr(err, '小红书发布请求失败'))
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
        `新增 ${added} 条爆款思路${filtered > 0 ? `（已自动去重 ${filtered} 条）` : ''}`,
        { title: '思路获取完成' },
      )
      if (res.warn) toast.warn(res.warn)
      await loadIdeas()
    } catch (err) {
      setIdeasErr(toApiErr(err, '生成选题失败'))
    } finally {
      setIdeasGenBusy(false)
    }
  }

  const handleUseIdea = async (idea: XhsIdea) => {
    setAiTopic(idea.title)
    const pts = idea.points.length
      ? `开篇钩子：${idea.hook}\n正文要点：\n- ${idea.points.join('\n- ')}`
      : idea.hook
    setAiExtra(pts)
    if (idea.tags.length) setTags(idea.tags.slice(0, 10))
    setTab('editor')
    toast.success(`已带入选题「${idea.title}」，点击「✨ AI 一键成稿」即可产出全文`)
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
      setIdeasErr(toApiErr(err, '更新选题状态失败'))
    }
  }

  const handleDeleteIdea = async (ideaId: string) => {
    try {
      await api.del(`/api/platforms/xiaohongshu/studio/ideas/${encodeURIComponent(ideaId)}`)
      setIdeas((prev) => prev.filter((x) => x.id !== ideaId))
      toast.success('已删除选题')
    } catch (err) {
      setIdeasErr(toApiErr(err, '删除选题失败'))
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
      toast.warn('参考图不能超过 7MB')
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
        toast.success('已上传人物参考图')
      }
    } catch (err) {
      setImgSvcErr(toApiErr(err, '参考图上传失败'))
    } finally {
      setSvcRefUploadBusy(false)
    }
  }

  const handleSaveImgSvc = async () => {
    if (!svcBaseUrl.trim() || !svcModel.trim()) {
      toast.warn('请填写 Base URL 与生图模型')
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
      toast.success(svcEditId ? '已更新生图服务配置' : '已新增生图服务并设为默认')
      await loadImageServices()
    } catch (err) {
      setImgSvcErr(toApiErr(err, '保存生图服务失败'))
    } finally {
      setSvcSaveBusy(false)
    }
  }

  const handleSetDefaultImgSvc = async (sid: string) => {
    try {
      await api.post(`/api/platforms/xiaohongshu/image_services/${encodeURIComponent(sid)}/set_default`, {})
      toast.success('已切换默认生图服务')
      await loadImageServices()
    } catch (err) {
      setImgSvcErr(toApiErr(err, '切换默认服务失败'))
    }
  }

  const handleDeleteImgSvc = async (sid: string) => {
    try {
      await api.del(`/api/platforms/xiaohongshu/image_services/${encodeURIComponent(sid)}`)
      toast.success('已删除生图服务')
      await loadImageServices()
    } catch (err) {
      setImgSvcErr(toApiErr(err, '删除生图服务失败'))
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
      if (r.ok) toast.success(`生图测活通过（${r.latency_ms}ms · ${r.size_kb ?? 0}KB）`)
      else toast.warn(r.error || '生图测活失败')
    } catch (err) {
      const ae = toApiErr(err, '生图测活异常')
      setSvcTestResults((prev) => ({ ...prev, [sid]: { ok: false, latency_ms: 0, error: ae.message } }))
    } finally {
      setSvcTestingIds((prev) => ({ ...prev, [sid]: false }))
    }
  }

  // ---------------- 动作：小红书笔记链接解析 & 定时核验 ----------------

  const handleParseNote = async (e?: FormEvent) => {
    if (e) e.preventDefault()
    const t = parseTarget.trim()
    if (!t) return
    setParseBusy(true)
    setParseErr(null)
    try {
      const raw = await api.post<Record<string, unknown>>(
        '/api/platforms/xiaohongshu/parse',
        {
          target: t,
          account_id: activeAccount?.account_id || undefined,
          save_to_library: parseSaveLib,
        },
        undefined,
        45000,
      )
      if (raw.ok === false) {
        throw new Error(String(raw.error || raw.message || '笔记解析失败'))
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
      toast.success('笔记解析成功')
    } catch (err) {
      setParseErr(toApiErr(err, '小红书笔记解析失败'))
    } finally {
      setParseBusy(false)
    }
  }

  const handleUseParsedAsRef = () => {
    if (!parsedNote) return
    setAiTopic(parsedNote.title || '小红书爆文二创')
    setAiRefText(
      `【原笔记标题】${parsedNote.title}\n【原笔记正文】\n${parsedNote.desc}\n【原标签】${parsedNote.tags.join('、')}`,
    )
    setAiRefName(`笔记 ${parsedNote.itemId || '解析素材'}`)
    setRefBoxOpen(true)
    if (parsedNote.tags.length) setTags(parsedNote.tags.slice(0, 10))
    setTab('editor')
    toast.success('已将解析笔记载入为参考素材，可直接点「✨ AI 一键成稿」改写')
  }

  const handleCheckNoteStatus = async (overrideId?: string) => {
    const nid = (overrideId ?? checkNoteId).trim()
    if (!nid) {
      toast.warn('请输入 note_id')
      return
    }
    if (!activeAccount) {
      toast.warn('请先绑定或选择一个小红书账号')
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
      setHistoryErr(toApiErr(err, '查询笔记状态失败'))
    } finally {
      setNoteStatusBusy(false)
    }
  }

  // ---------------------------------------------------------------- 4 步发布门禁计算（全平台统一标准）

  const xhsScheduleCheck = useMemo(() => {
    if (!scheduleEnabled) return { ok: true, msg: '' }
    const ts = Date.parse(scheduleAt)
    if (!scheduleAt || Number.isNaN(ts)) {
      return { ok: false, msg: '请选择合法的定时发布时间' }
    }
    const diff = ts - Date.now()
    if (diff < 1 * 3600 * 1000) return { ok: false, msg: '小红书定时发布时间须至少在当前时间 1 小时之后' }
    if (diff > 14 * 86400 * 1000) return { ok: false, msg: '小红书定时发布时间不能超过 14 天' }
    return { ok: true, msg: '' }
  }, [scheduleEnabled, scheduleAt])

  const xhsAccountReady = Boolean(activeAccount)
  const xhsMediaReady = museVideoRendering
    ? false
    : noteType === 'video'
      ? Boolean(videoAsset)
      : images.length > 0
  const xhsCopyHasText = Boolean(title.trim() || content.trim())
  const xhsCopyReady = xhsCopyHasText && title.length <= 20 && compliance?.level !== 'danger'
  const xhsTypeLabel = noteType === 'video' ? '视频笔记' : '图文笔记'

  const xhsGate = useMemo(
    () => ({
      platformName: '小红书',
      publishTypeLabel: xhsTypeLabel,
      accountReady: xhsAccountReady,
      accountBadge: activeAccount?.label || activeAccount?.account_id || '已就绪',
      accountMissingReason: '尚未绑定小红书账号，请前往「个人管理面板 → 托管账号 → 小红书」完成登录',
      mediaReady: xhsMediaReady,
      mediaBadge:
        noteType === 'video'
          ? videoAsset
            ? `视频已就绪${videoCover ? ' + 封面' : ''}`
            : undefined
          : images.length > 0
            ? `${images.length} 张配图`
            : undefined,
      mediaMissingReason: museVideoRendering
        ? 'Muse 正在渲染视频，请等待渲染完成后自动进入下一步'
        : noteType === 'video'
          ? '请先准备 1 段视频素材（素材库 / 本地上传 / Muse 一键生视频）'
          : '请至少准备 1 张配图（素材库 / 本地上传 / 文字封面 / Muse 一键图文）',
      copyReady: xhsCopyReady,
      copyBadge: compliance ? `合规 ${compliance.score}分` : `${title.length || content.length}字`,
      copyMissingReason: !xhsCopyHasText
        ? '请填写笔记标题或正文（支持 AI 10 风格一键成稿）'
        : title.length > 20
          ? '小红书标题不可超过 20 字'
          : '文案检出高危违禁词，请点击「一键安全替词」消除风险后再进入下一步',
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
            { key: 'editor', label: '✍️ 笔记版式' },
            { key: 'assets', label: '📦 素材库' },
            { key: 'ideas', label: '💡 思路获取 & 历史', count: ideas.length || undefined },
            { key: 'discover', label: '🔥 爆文搜索 & 互动' },
            { key: 'image', label: '🖼 生图服务', count: imageServices.length || undefined },
            { key: 'parse', label: '🔍 链接解析 & 记录', count: history.length || undefined },
          ]}
        />

        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
          {accounts.length > 0 ? (
            <div className="hstack" style={{ gap: 6, fontSize: 12.5 }}>
              <span className="muted">当前发布号：</span>
              <div style={{ minWidth: 165 }}>
                <Select
                  value={activeAccount?.account_id || ''}
                  onChange={(v) => setActive(v)}
                  options={accounts.map((a) => ({
                    value: a.account_id,
                    label: `${a.label || a.account_id}${a.is_default ? ' (默认)' : ''}`,
                  }))}
                />
              </div>
            </div>
          ) : (
            <Button size="sm" kind="ghost" onClick={() => navigate('/user/accounts/xiaohongshu')}>
              前往个人中心绑定小红书号 →
            </Button>
          )}
        </div>
      </div>

      {/* ==================== TAB 1: ✍️ 笔记版式与严格 4 步发布 ==================== */}
      {(visitedTabs.editor || tab === 'editor') && (
        <div
          style={{
            display: tab === 'editor' ? 'grid' : 'none',
            gridTemplateColumns: 'minmax(0, 1.45fr) 332px',
            gap: 16,
            alignItems: 'start',
          }}
        >
          {/* 左侧：严格 4 步前置门禁发布流（与抖音/全平台完全一致） */}
          <PublishFlowShell
            gate={xhsGate}
            activeStep={flowStep}
            onStepChange={setFlowStep}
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
                  📂 草稿箱{drafts.length > 0 ? ` (${drafts.length})` : ''}
                </Button>
                <Button size="sm" kind="ghost" busy={draftSaveBusy} onClick={() => void handleSaveDraft()}>
                  💾 {activeDraftId ? '更新草稿' : '存草稿'}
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
                    ? '⏰ 提交定时视频笔记发布'
                    : '🚀 正式发布视频笔记'
                  : scheduleEnabled && scheduleAt
                    ? '⏰ 提交定时协议发布'
                    : '🚀 正式协议发布图文'}
              </Button>
            }
          >
            {editorErr && <ErrorBox error={editorErr} onClose={() => setEditorErr(null)} />}

            {/* ==================== 第 1 步：账号与发布形态 ==================== */}
            {flowStep === 'account' && (
              <Stack gap={12}>
                <Card
                  title="① 选择小红书发布账号"
                  subtitle="所有平台账号登录与管理统一位于「个人管理面板 → 托管账号」，此处仅选择已绑定账号"
                  actions={
                    accounts.length === 0 ? (
                      <Button size="sm" kind="primary" onClick={() => navigate('/user/accounts/xiaohongshu')}>
                        前往个人中心「托管账号 → 小红书」登录 →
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
                            label: `${a.label || a.account_id}${a.is_default ? ' (默认)' : ''}`,
                          }))}
                        />
                      </div>
                      <Badge tone="ok">✓ 已选中小红书账号，选择发布形态后即可进入第 2 步</Badge>
                    </div>
                  ) : (
                    <Empty
                      label="尚未绑定任何小红书账号"
                      hint="请点击右上角前往「个人管理面板 → 托管账号 → 小红书」完成扫码或 Cookie 登录，绑定后返回自动解锁第 2 步。"
                    />
                  )}
                </Card>

                <Card title="② 选择小红书笔记发布形态" subtitle="图文笔记走高速 XYS 纯协议链路；视频笔记走创作平台视频流，支持自定义封面">
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
                    {(
                      [
                        {
                          k: 'image' as const,
                          icon: '🖼',
                          t: '图文笔记（纯协议极速发布）',
                          d: '1~18 张配图 · 走 XYS 协议直连发布 + 定时 + 官方话题绑定',
                        },
                        {
                          k: 'video' as const,
                          icon: '🎬',
                          t: '视频笔记（支持 Muse 一键生视频）',
                          d: '单段 MP4/MOV/WebM（≤200MB）+ 自定义 3:4 封面 + 定时发布',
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
                            {active && <Badge tone="info">当前</Badge>}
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
              styleOptions={NOTE_STYLES}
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
              title="✨ AI 一键生成小红书笔记"
              subtitle="复用 SaaS 统一大模型路由；支持 10 种爆款风格、目标受众、Emoji 密度、参考链接/文档原创改写与合规体检"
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
                    📂 草稿箱{drafts.length > 0 ? ` (${drafts.length})` : ''}
                  </Button>
                  <Button
                    size="sm"
                    kind="ghost"
                    busy={draftSaveBusy}
                    onClick={() => void handleSaveDraft()}
                  >
                    💾 {activeDraftId ? '更新草稿' : '存草稿'}
                  </Button>
                  <Button size="sm" kind="ghost" onClick={() => setRefBoxOpen((v) => !v)}>
                    {refBoxOpen ? '收起参考素材' : '📎 参考链接/文档'}
                    {(aiRefUrl.trim() || aiRefText.trim()) && ' · 已载入'}
                  </Button>
                </div>
              }
            >
              <Stack gap={10}>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'minmax(200px, 1.4fr) minmax(150px, 1fr) minmax(150px, 1fr)',
                    gap: 10,
                  }}
                >
                  <Field label="主题 / 关键词 *">
                    <Stack gap={5}>
                      <Input
                        value={aiTopic}
                        onChange={setAiTopic}
                        placeholder="如：独居女生10平出租屋低成本改造"
                        disabled={genBusy}
                      />
                      <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                        {HOT_TOPIC_SEEDS.map((seed) => (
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
                  <Field label="写作风格">
                    <Select
                      value={aiStyle}
                      onChange={setAiStyle}
                      options={NOTE_STYLES}
                      disabled={genBusy}
                    />
                  </Field>
                  <Field label="生成偏向">
                    <Select
                      value={aiMode}
                      onChange={setAiMode}
                      options={GEN_MODES}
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
                  <Field label="目标受众 / 人设（可选）">
                    <Select
                      value={aiAudience}
                      onChange={setAiAudience}
                      options={AUDIENCE_OPTIONS}
                      disabled={genBusy}
                    />
                  </Field>
                  <Field label="Emoji 密度">
                    <Select
                      value={aiEmojiLevel}
                      onChange={setAiEmojiLevel}
                      options={EMOJI_LEVELS}
                      disabled={genBusy}
                    />
                  </Field>
                  <Field label="文本模型（留空自动路由）">
                    <Select
                      value={aiModelId}
                      onChange={setAiModelId}
                      options={[
                        { value: '', label: '自动选择 SaaS 默认大模型' },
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
                    gridTemplateColumns: 'minmax(180px, 1.55fr) repeat(auto-fit, minmax(135px, 1fr))',
                    gap: 10,
                  }}
                >
                  <Field label="补充要求（可选）">
                    <Stack gap={5}>
                      <Input
                        value={aiExtra}
                        onChange={setAiExtra}
                        placeholder="如：面向新手、口语化、突出省钱细节..."
                        disabled={genBusy}
                      />
                      <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                        {QUICK_EXTRA_CHIPS.map((chip) => {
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
                    <Field label="配图建议 (0~10 张)">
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
                              {n}张
                            </button>
                          ))}
                        </div>
                      </Stack>
                    </Field>
                  )}
                  {aiMode !== 'image' && (
                    <Field label="正文字数 (50~2000)">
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
                    <Field label="参考网页链接（内置 SSRF 校验，留空忽略）">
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
                        📎 上传参考文件（txt/md/csv/pdf/docx）
                      </Button>
                      {aiRefName && <Badge tone="info">已载入：{aiRefName}</Badge>}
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
                          清除参考素材
                        </Button>
                      )}
                    </div>
                    <Field label="参考正文内容（支持直接粘贴或文件自动提取）">
                      <Textarea
                        rows={3}
                        value={aiRefText}
                        onChange={setAiRefText}
                        placeholder="粘贴文章要点或上传文件自动提取，AI 将结合主题原创重写..."
                        disabled={genBusy}
                      />
                    </Field>
                  </div>
                )}

                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                  <div className="hstack" style={{ gap: 8, fontSize: 12, flexWrap: 'wrap' }}>
                    {imageServices.length > 0 ? (
                      <>
                        <span className="muted">配图生图服务：</span>
                        <div style={{ minWidth: 160 }}>
                          <Select
                            value={selectedImgSvcId}
                            onChange={setSelectedImgSvcId}
                            options={imageServices.map((s) => ({
                              value: s.id,
                              label: `${s.name}${s.is_default ? ' (默认)' : ''}`,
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
                            <span className="muted">成稿后自动 AI 生图</span>
                          </label>
                        )}
                      </>
                    ) : (
                      <Button size="sm" kind="ghost" onClick={() => setTab('image')}>
                        + 配置 AI 生图服务（解锁一键生成配图）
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
                    ✨ AI 生成标题 + 正文 + 标签
                  </Button>
                </div>
              </Stack>
            </Card>

            {/* ① 标题 + ② 正文 + ③ 标签（含标题裂变、正文润色、违禁词体检与官方话题联想） */}
            <Card
              title="① 标题 · ② 正文 · ③ 话题标签"
              subtitle="右侧手机实时预览同步更新 · 支持 AI 标题裂变、多模式改写与小红书违禁词实时体检"
              actions={
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  {compliance && (
                    <Badge tone={compliance.level === 'safe' ? 'ok' : compliance.level === 'danger' ? 'bad' : 'warn'}>
                      {compliance.level === 'safe'
                        ? `✓ 合规 ${compliance.score} 分`
                        : `⚠ 合规 ${compliance.score} 分 (${compliance.hit_count} 处)`}
                    </Badge>
                  )}
                  <Button
                    size="sm"
                    kind="ghost"
                    busy={complianceBusy}
                    disabled={pubBusy}
                    onClick={() => void handleCheckCompliance()}
                  >
                    🛡 违禁词体检
                  </Button>
                </div>
              }
            >
              <Stack gap={12}>
                <Field
                  label={
                    <span className="hstack" style={{ justifyContent: 'space-between', width: '100%' }}>
                      <span>① 标题（建议 ≤ 20 字，不含 Emoji）</span>
                      <span className="hstack" style={{ gap: 8 }}>
                        <Button
                          size="sm"
                          kind="ghost"
                          busy={titlesBusy}
                          disabled={pubBusy}
                          onClick={() => void handleGenTitleVariants()}
                        >
                          🎯 裂变 5 个爆款标题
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
                      placeholder="输入吸睛标题..."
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
                          <span className="muted">点击任意备选标题直接替换：</span>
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
                      <span>② 正文</span>
                      <span className="muted" style={{ fontSize: 12 }}>{content.length} / 2000 字</span>
                    </span>
                  }
                >
                  <Stack gap={6}>
                    <Textarea
                      rows={7}
                      value={content}
                      onChange={setContent}
                      placeholder="分段写出干货、真实体验与互动引导，支持 Emoji 表情..."
                      disabled={pubBusy}
                    />
                    {/* AI 快捷改写工具条 */}
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                      <span className="muted" style={{ fontSize: 11.5 }}>AI 快捷精修：</span>
                      {REWRITE_ACTIONS.map((act) => (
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

                <Field label={`③ 标签（输入后按回车添加，最多 10 个，当前 ${tags.length}/10）`}>
                  <Stack gap={8}>
                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                      <input
                        className="input"
                        style={{ flex: '1 1 200px' }}
                        value={tagInput}
                        disabled={pubBusy}
                        placeholder="输入标签后按 Enter 添加，如：租房改造"
                        onChange={(e) => setTagInput(e.target.value)}
                        onKeyDown={handleTagKeyDown}
                      />
                      <Button size="sm" onClick={addTag} disabled={!tagInput.trim() || pubBusy}>
                        + 添加
                      </Button>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={topicSearchBusy}
                        disabled={pubBusy}
                        onClick={() => void handleSearchTopics()}
                      >
                        🔎 联想官方话题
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
                          <span className="muted">小红书官方实时话题（点击添加到标签，发布时自动绑定官方话题 ID）：</span>
                          <button
                            type="button"
                            onClick={() => setTopicSuggestions([])}
                            style={{ border: 'none', background: 'none', color: 'var(--fg3)', cursor: 'pointer', fontSize: 11.5 }}
                          >
                            收起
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
                                {tp.view_num > 0 ? ` · ${fmtNum(tp.view_num)}浏览` : ''}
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
                              aria-label={`移除标签 ${tg}`}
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
                title={`④ 视频笔记素材（${videoAsset ? '已就绪 1 段视频' : '待选择视频'} · 支持最高 200MB）`}
                subtitle="可直接从全平台统一素材库选用 Muse 一键生成的视频，或上传本地 MP4 / MOV / WebM 视频并自动入库"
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
                      📦 从素材库选视频
                    </Button>
                    <Button
                      size="sm"
                      kind="ghost"
                      disabled={pubBusy}
                      onClick={() => videoInputRef.current?.click()}
                    >
                      📤 上传本地视频（后台异步）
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
                <Stack gap={12}>
                  {videoAsset ? (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                      <div style={{ borderRadius: 10, overflow: 'hidden', background: '#000' }}>
                        <MediaAuthPreview
                          kind="video"
                          src={videoAsset.url}
                          controls
                          style={{ width: '100%', maxHeight: 320, display: 'block' }}
                        />
                      </div>
                      <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, fontSize: 12.5 }}>
                        <div className="hstack" style={{ gap: 6 }}>
                          <strong>{videoAsset.title || videoAsset.id}</strong>
                          <Badge tone="info">{fmtBytes(videoAsset.size_bytes)}</Badge>
                        </div>
                        <Button size="sm" kind="ghost" onClick={() => setVideoAsset(null)}>
                          移除视频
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
                      🎬 点击从全平台素材库选用视频（支持 Muse 一键生视频），或点击右上角上传本地 MP4/MOV 视频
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
                      <span style={{ fontSize: 12.5 }}>🖼 视频封面（可选，建议 3:4）：</span>
                      {videoCover ? (
                        <Badge tone="ok">{videoCover.title || videoCover.id}</Badge>
                      ) : (
                        <span className="muted" style={{ fontSize: 12 }}>未指定时由小红书自动截取视频首帧</span>
                      )}
                    </div>
                    <div className="hstack" style={{ gap: 6 }}>
                      <Button size="sm" kind="ghost" onClick={() => setVideoCoverPickerOpen(true)}>
                        📦 从素材库选封面
                      </Button>
                      <Button size="sm" kind="ghost" onClick={() => setCoverMakerOpen(true)}>
                        🎨 做文字封面 (3:4)
                      </Button>
                      {videoCover && (
                        <Button size="sm" kind="ghost" onClick={() => setVideoCover(null)}>
                          清除
                        </Button>
                      )}
                    </div>
                  </div>
                </Stack>
              </Card>
            ) : (
            <Card
              title={`④ 图片（已就绪 ${images.length} 张 · 第 1 张为封面，建议 3:4 竖图）`}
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
                    📦 从素材库选图
                  </Button>
                  <Button
                    size="sm"
                    disabled={pubBusy}
                    onClick={() => setCoverMakerOpen(true)}
                  >
                    🎨 做文字封面 (3:4)
                  </Button>
                  <Button
                    size="sm"
                    kind="primary"
                    disabled={pubBusy}
                    onClick={() => imgInputRef.current?.click()}
                  >
                    📷 选择本地图片（后台异步）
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
                      <strong style={{ fontSize: 13 }}>🎨 AI 配图建议（共 {imagePrompts.length} 张，可直接逐张或批量生图）</strong>
                      <div className="hstack" style={{ gap: 6 }}>
                        <Button
                          size="sm"
                          kind="primary"
                          busy={batchGenBusy}
                          onClick={() => void handleGenAllImages()}
                        >
                          🎨 一键生成全部配图
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => setImagePrompts([])}>
                          清空
                        </Button>
                      </div>
                    </div>
                    {imagePrompts.map((p, idx) => (
                      <div key={idx} style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                        <Badge tone="neutral">图 {idx + 1}</Badge>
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
                          🎨 生图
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
                    📷 点击上传本地配图（支持多选 PNG / JPG / WebP，单张 ≤ 7MB），或使用上方 AI 一键生图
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
                            alt={`图 ${idx + 1}`}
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
                              封面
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
                            title="前移"
                          >
                            ◀
                          </button>
                          <span className="muted">#{idx + 1}</span>
                          <button
                            type="button"
                            disabled={idx === images.length - 1}
                            onClick={() => moveImage(idx, 1)}
                            style={{ cursor: idx === images.length - 1 ? 'default' : 'pointer', border: 'none', background: 'none', color: 'var(--fg2)' }}
                            title="后移"
                          >
                            ▶
                          </button>
                          <button
                            type="button"
                            onClick={() => removeImage(idx)}
                            style={{ cursor: 'pointer', border: 'none', background: 'none', color: '#ef4444' }}
                            title="删除"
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
              title={noteType === 'video' ? '发布选项 · 视频笔记提交' : '发布选项 · 协议发布提交'}
              subtitle={
                noteType === 'video'
                  ? '通过小红书创作平台视频流提交，支持自定义封面、地点位置、定时与可见性控制'
                  : '走纯协议链路（permit → COS 上传 → POST /web_api/sns/v2/note），支持定时与可见性控制'
              }
            >
              <Stack gap={12}>
                {/* 公开范围三枚胶囊单选 */}
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {(
                    [
                      ['仅自己可见', '🔒 仅自己可见（推荐先自测）'],
                      ['公开可见', '🌍 公开可见'],
                      ['仅互关好友可见', '👥 仅互关好友可见'],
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
                    <span>声明原创（ORIGINAL_STATEMENT）</span>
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
                    <span>定时发布（北京时间 · 1 小时 ~ 14 天内）</span>
                  </label>
                </div>

                {noteType === 'video' && (
                  <Field label="📍 地点 / POI 标记（可选）">
                    <Input
                      value={xhsLocation}
                      onChange={setXhsLocation}
                      placeholder="如：上海 · 安福路 / 杭州西湖..."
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
                      +2 小时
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
                      明早 10:00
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
                      复制全文(含#标签)
                    </Button>
                    <Button size="sm" onClick={handleExportJson}>
                      ⬇ 导出 JSON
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
                        ? '⏰ 提交定时视频笔记发布'
                        : '🚀 一键发布视频笔记'
                      : scheduleEnabled && scheduleAt
                        ? '⏰ 提交定时协议发布'
                        : '🚀 一键协议发布图文'}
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
                        {pubResult.ok ? '✓ 发布已受理' : '✕ 发布失败'}
                      </Badge>
                      {pubResult.note_id && (
                        <>
                          <Mono>{pubResult.note_id}</Mono>
                          <CopyButton text={pubResult.note_id} label="复制 ID" />
                        </>
                      )}
                      {safeHttpUrl(pubResult.share_link) && (
                        <a
                          href={safeHttpUrl(pubResult.share_link)}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="btn btn-default btn-sm"
                        >
                          打开笔记 ↗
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

          {/* 右侧：吸顶 3:4 小红书手机实时预览 */}
          <div style={{ position: 'sticky', top: 16 }}>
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
                  padding: '6px 16px 4px',
                  display: 'flex',
                  justifyContent: 'space-between',
                  fontSize: 11,
                  fontWeight: 600,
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
                    {(activeAccount?.label || '红').slice(0, 1)}
                  </div>
                  <span style={{ fontSize: 12.5, fontWeight: 600 }}>
                    {activeAccount?.label || '我的小红书号'}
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
                  关注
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
                      controls
                      style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
                    />
                  ) : videoCover ? (
                    <MediaAuthPreview
                      kind="image"
                      src={videoCover.url}
                      alt="视频封面"
                      style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
                    />
                  ) : (
                    <div className="muted" style={{ textAlign: 'center', padding: 20, fontSize: 12, color: '#cbd5e1' }}>
                      <div style={{ fontSize: 30, marginBottom: 6 }}>🎬</div>
                      <div style={{ fontWeight: 600 }}>小红书视频笔记预览</div>
                      <div style={{ marginTop: 4, fontSize: 11 }}>选用或 Muse 一键生成视频后在此预览播放</div>
                    </div>
                  )
                ) : images.length > 0 && images[previewIdx] ? (
                  <>
                    <XhsAuthImage
                      src={images[previewIdx].url}
                      alt={`预览图 ${previewIdx + 1}`}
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
                          aria-label="上一张"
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
                          aria-label="下一张"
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
                    <div style={{ fontWeight: 600 }}>封面 · 3:4</div>
                    <div style={{ marginTop: 4, fontSize: 11 }}>上传或 AI 生成配图后实时预览</div>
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
                      aria-label={`查看第 ${idx + 1} 张`}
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
                  {title.trim() || '笔记标题实时预览'}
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
                  {content.trim() || '正文内容将在此同步预览，支持分段、清单与 Emoji 表情…'}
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
                    {previewExpanded ? '收起' : '展开全文'}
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
                  {visibility}
                  {isOriginal ? ' · 原创声明' : ''}
                  {scheduleEnabled && scheduleAt ? ` · ⏰ 定时` : ''}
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
                  说点什么…
                </span>
                <span>♡ 赞 &nbsp; ☆ 藏 &nbsp; 💬 评</span>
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
            title="💡 思路获取 · AI 选题灵感"
            subtitle="留空「领域/关键词」将由 AI 自动挑选当前热门方向，产出后自动与历史库相似度去重并持久化"
          >
            <Stack gap={10}>
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'minmax(200px, 1.5fr) minmax(140px, 1fr) minmax(110px, 0.7fr)',
                  gap: 10,
                }}
              >
                <Field label="领域 / 关键词（留空自动选题）">
                  <Input
                    value={ideaDomain}
                    onChange={setIdeaDomain}
                    placeholder="如：AI 效率工具 / 租房改造 / 减脂餐"
                    disabled={ideasGenBusy}
                  />
                </Field>
                <Field label="风格">
                  <Select
                    value={ideaStyle}
                    onChange={setIdeaStyle}
                    options={IDEA_STYLES}
                    disabled={ideasGenBusy}
                  />
                </Field>
                <Field label="数量">
                  <Select
                    value={ideaCount}
                    onChange={setIdeaCount}
                    options={IDEA_COUNTS}
                    disabled={ideasGenBusy}
                  />
                </Field>
              </div>
              <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                <div style={{ flex: '1 1 280px' }}>
                  <Field label="补充要求（可选）">
                    <Input
                      value={ideaExtra}
                      onChange={setIdeaExtra}
                      placeholder="例如：面向新手、高收藏、带对比案例..."
                      disabled={ideasGenBusy}
                    />
                  </Field>
                </div>
                <Button size="sm" kind="primary" busy={ideasGenBusy} onClick={() => void handleGenerateIdeas()}>
                  ✨ 获取选题思路
                </Button>
              </div>
            </Stack>
          </Card>

          <Card
            title={`📚 思路历史（共 ${filteredIdeas.length} / ${ideas.length} 条）`}
            subtitle="按租户隔离持久化 · 最新在前 · 雷同自动过滤"
            actions={
              <Button size="sm" kind="ghost" busy={ideasLoading} onClick={() => void loadIdeas()}>
                刷新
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
                    options={[{ value: '', label: '全部风格' }, ...IDEA_STYLES]}
                  />
                </div>
                <div style={{ flex: '1 1 220px' }}>
                  <Input
                    value={ideaSearch}
                    onChange={setIdeaSearch}
                    placeholder="🔍 搜索标题 / 钩子 / 标签 / 要点..."
                  />
                </div>
                <div className="hstack" style={{ gap: 4 }}>
                  {(
                    [
                      ['all', '全部'],
                      ['new', '新思路'],
                      ['used', '已采用'],
                      ['published', '已发布'],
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
                <Empty label="暂无匹配选题" hint="点击上方「✨ 获取选题思路」批量产出小红书爆款选题。" />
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
                            {it.status === 'published' ? '已发布' : it.status === 'used' ? '已采用' : '新思路'}
                          </Badge>
                          {it.domain && <Badge tone="neutral">{it.domain}</Badge>}
                          {it.style && <Badge tone="neutral">{it.style}</Badge>}
                        </div>
                        <span className="muted hint">{fmtTime(it.created_at)}</span>
                      </div>
                      {it.hook && (
                        <div style={{ fontSize: 13, color: 'var(--fg2)' }}>
                          <strong>钩子：</strong>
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
                          → 带入版式成稿
                        </Button>
                        {it.status !== 'published' && (
                          <Button size="sm" kind="ghost" onClick={() => void handleMarkIdea(it.id, 'published')}>
                            标为已发布
                          </Button>
                        )}
                        <Button size="sm" kind="ghost" onClick={() => void handleDeleteIdea(it.id)}>
                          删除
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
            setAiTopic(note.title || '小红书爆文二创')
            if (note.url) setAiRefUrl(note.url)
            setAiRefName(note.title || note.note_id)
            setRefBoxOpen(true)
            setTab('editor')
            toast.success('已载入爆文标题与链接，点击「✨ AI 生成」即可原创仿写')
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
            title={`🖼 AI 生图服务管理（共 ${imageServices.length} 个 · 默认服务用于笔记配图一键生图）`}
            subtitle="支持 OpenAI (dall-e-3 / gpt-image-1 / Grok)、Gemini 与 SenseNova 商汤；API Key 经 SecretBox 加密存储，列表仅脱敏展示"
            actions={
              <div className="hstack" style={{ gap: 8 }}>
                <Button size="sm" kind="ghost" busy={imgSvcLoading} onClick={() => void loadImageServices()}>
                  刷新
                </Button>
                <Button size="sm" kind="primary" onClick={openNewImgSvc}>
                  + 新增生图服务
                </Button>
              </div>
            }
          >
            {imageServices.length === 0 ? (
              <Stack gap={12}>
                <Empty
                  label="尚未配置 AI 生图服务"
                  hint="添加一个 OpenAI / Gemini / SenseNova 生图网关后，即可在「✍️ 笔记版式」一键把 AI 配图建议渲染为小红书 3:4 竖图。"
                />
                <div style={{ display: 'flex', justifyContent: 'center' }}>
                  <Button size="sm" kind="primary" onClick={openNewImgSvc}>
                    + 立即新增第一个生图服务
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
                          {s.is_default && <Badge tone="ok">默认生效</Badge>}
                          <Badge tone="info">{s.protocol || '自动识别'}</Badge>
                        </div>
                      </div>
                      <div style={{ fontSize: 12, color: 'var(--fg2)', display: 'flex', flexDirection: 'column', gap: 4 }}>
                        <div>模型：<Mono>{s.model}</Mono></div>
                        <div className="clamp-1">地址：<Mono>{s.base_url}</Mono></div>
                        <div>API Key：<Mono>{s.api_key_masked || (s.has_api_key ? '已加密存储' : '未设置')}</Mono></div>
                        {s.size && <div>尺寸：<Mono>{s.size}</Mono></div>}
                      </div>
                      {s.ref_image && (
                        <div className="hstack" style={{ gap: 8 }}>
                          <XhsAuthImage
                            src={s.ref_image}
                            alt="人物参考图"
                            style={{ width: 38, height: 50, objectFit: 'cover', borderRadius: 6, border: '1px solid var(--line)' }}
                          />
                          <span className="muted" style={{ fontSize: 11.5 }}>已绑定人物参考图（生图保持人物形象一致）</span>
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
                            ? `✓ 测活通过 · ${tr.latency_ms}ms · ${tr.size_kb ?? 0}KB`
                            : `✕ 测活失败：${tr.error || '未知错误'}`}
                        </div>
                      )}
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', marginTop: 4 }}>
                        {!s.is_default && (
                          <Button size="sm" kind="primary" onClick={() => void handleSetDefaultImgSvc(s.id)}>
                            设为默认
                          </Button>
                        )}
                        <Button
                          size="sm"
                          busy={Boolean(svcTestingIds[s.id])}
                          onClick={() => void handleTestImgSvc(s.id)}
                        >
                          ⚡ 测活
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => openEditImgSvc(s)}>
                          编辑
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => void handleDeleteImgSvc(s.id)}>
                          删除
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
            title={svcEditId ? '编辑生图服务' : '新增生图服务'}
            onClose={() => setSvcModalOpen(false)}
          >
            <Stack gap={10}>
              <Field label="名称">
                <Input value={svcName} onChange={setSvcName} placeholder="如：OpenAI 竖图 / Gemini 生图" />
              </Field>
              <Field label="接口协议">
                <Select value={svcProtocol} onChange={setSvcProtocol} options={IMG_PROTOCOLS} />
              </Field>
              <Field label="Base URL *">
                <Input
                  value={svcBaseUrl}
                  onChange={setSvcBaseUrl}
                  placeholder="https://api.openai.com 或 https://generativelanguage.googleapis.com"
                />
              </Field>
              <Field label="生图模型 *">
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
                label={svcEditId ? 'API Key（留空保持原密文不变）' : 'API Key *'}
                hint="通过 SecretBox 加密存储，不回显明文"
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
              <Field label="图片尺寸（可选，留空自动按小红书竖图 2:3 适配）">
                <Input value={svcSize} onChange={setSvcSize} placeholder="如：1024x1536 / 1024x1792 / 1664x2496" />
              </Field>
              <Field label="人物参考图（可选 · 生图时保持人物形象一致）">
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
                    📷 上传参考图
                  </Button>
                  {svcRefImage && (
                    <>
                      <XhsAuthImage
                        src={svcRefImage}
                        alt="参考图预览"
                        style={{ width: 42, height: 56, objectFit: 'cover', borderRadius: 6 }}
                      />
                      <Button size="sm" kind="ghost" onClick={() => setSvcRefImage('')}>
                        移除
                      </Button>
                    </>
                  )}
                </div>
              </Field>
              <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8, marginTop: 6 }}>
                <Button size="sm" kind="ghost" onClick={() => setSvcModalOpen(false)}>
                  取消
                </Button>
                <Button size="sm" kind="primary" busy={svcSaveBusy} onClick={() => void handleSaveImgSvc()}>
                  保存服务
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
            title="🔍 小红书笔记链接解析（支持一键转入参考素材二创）"
            subtitle="支持 explore / discovery/item / xhslink.com 分享短链及 24 位笔记 ID（内置 SSRF 防护与 OpenGraph 平滑降级）"
          >
            <Stack gap={12}>
              <form onSubmit={handleParseNote}>
                <Stack gap={8}>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    <div style={{ flex: '1 1 300px' }}>
                      <Input
                        value={parseTarget}
                        onChange={setParseTarget}
                        placeholder="粘贴小红书笔记链接 / https://xhslink.com/... / 24 位笔记 ID"
                        disabled={parseBusy}
                      />
                    </div>
                    <Button type="submit" size="sm" kind="primary" busy={parseBusy} disabled={!parseTarget.trim()}>
                      开始解析
                    </Button>
                  </div>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12.5, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={parseSaveLib}
                      onChange={(e) => setParseSaveLib(e.target.checked)}
                    />
                    <span className="muted">解析结果同步保存到本地资料库</span>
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
                    {parsedNote.cover && (
                      <a href={parsedNote.cover} target="_blank" rel="noopener noreferrer">
                        <img
                          src={parsedNote.cover}
                          alt={parsedNote.title || '封面'}
                          referrerPolicy="no-referrer"
                          style={{ width: 150, height: 185, objectFit: 'cover', borderRadius: 10 }}
                        />
                      </a>
                    )}
                    <div style={{ flex: '1 1 260px', display: 'flex', flexDirection: 'column', gap: 8 }}>
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <Badge tone="info">📕 小红书笔记</Badge>
                        {parsedNote.savedToLibrary && <Badge tone="ok">✓ 已入资料库</Badge>}
                        {parsedNote.itemId && <Mono>{parsedNote.itemId}</Mono>}
                      </div>
                      <h3 style={{ margin: 0, fontSize: 15.5 }}>{parsedNote.title || '（无标题）'}</h3>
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
                          ✨ 载入为参考素材二创
                        </Button>
                        {parsedNote.url && (
                          <a
                            href={parsedNote.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="btn btn-default btn-sm"
                          >
                            打开原笔记 ↗
                          </a>
                        )}
                      </div>
                    </div>
                  </div>
                  <StatRow min={110}>
                    <StatTile label="点赞" value={fmtNum(parsedNote.likes)} />
                    <StatTile label="收藏" value={fmtNum(parsedNote.favorites)} />
                    <StatTile label="评论" value={fmtNum(parsedNote.comments)} />
                    <StatTile label="分享" value={fmtNum(parsedNote.shares)} />
                  </StatRow>
                  {parsedNote.images.length > 1 && (
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(100px, 1fr))', gap: 8 }}>
                      {parsedNote.images.map((u, i) => (
                        <a key={`${u}-${i}`} href={u} target="_blank" rel="noopener noreferrer">
                          <img
                            src={u}
                            alt={`图 ${i + 1}`}
                            referrerPolicy="no-referrer"
                            style={{ width: '100%', height: 100, objectFit: 'cover', borderRadius: 8 }}
                          />
                        </a>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </Stack>
          </Card>

          {/* 定时状态核验 */}
          <Card
            title="⏰ 笔记定时发布状态查验 (notePostTiming)"
            subtitle="直接查询小红书创作平台 business_binds 确认定时发布是否生效"
          >
            <Stack gap={10}>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <div style={{ flex: '1 1 260px' }}>
                  <Input
                    value={checkNoteId}
                    onChange={setCheckNoteId}
                    placeholder="输入 24 位 note_id..."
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
                  查验状态
                </Button>
              </div>
              {noteStatusRes && (
                <div style={{ padding: 10, borderRadius: 8, background: 'var(--bg2)', fontSize: 13 }}>
                  <div className="hstack" style={{ gap: 8, marginBottom: 4 }}>
                    <Badge tone={noteStatusRes.ok ? 'ok' : 'warn'}>{noteStatusRes.ok ? '查询成功' : '查询失败'}</Badge>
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
            title={`📋 我的小红书协议发布记录（共 ${history.length} 条）`}
            actions={
              <Button size="sm" kind="ghost" busy={historyLoading} onClick={() => void loadHistory()}>
                刷新
              </Button>
            }
          >
            {history.length === 0 ? (
              <Empty label="暂无发布记录" hint="在「✍️ 笔记版式」完成协议发布后记录将显示在此处。" />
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
                        <Badge tone={rec.ok ? 'ok' : 'bad'}>{rec.ok ? '成功' : '失败'}</Badge>
                        <strong>{rec.title || '（无标题）'}</strong>
                        <Badge tone="neutral">{rec.visibility}</Badge>
                        {rec.schedule_at && <Badge tone="info">⏰ {rec.schedule_at}</Badge>}
                      </div>
                      <span className="muted hint">{fmtTime(rec.created_at)}</span>
                    </div>
                    <div style={{ fontSize: 12.5, color: 'var(--fg2)', whiteSpace: 'pre-wrap' }}>{rec.detail}</div>
                    <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                      {rec.note_id && (
                        <>
                          <Mono>{rec.note_id}</Mono>
                          <CopyButton text={rec.note_id} label="复制 ID" />
                          <Button size="sm" kind="ghost" onClick={() => void handleCheckNoteStatus(rec.note_id)}>
                            查验定时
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
                          打开笔记 ↗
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
              title: title.slice(0, 24) || '小红书文字封面',
              tags: ['小红书', '文字封面'],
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
        title="🎬 从全平台素材库选取小红书视频素材（支持 Muse AI 视频）"
        sourcePlatform="xiaohongshu"
        uploadSource="xhs_upload"
        onClose={() => setVideoPickerOpen(false)}
        onSelect={(picked) => {
          if (picked[0]) {
            setVideoAsset(picked[0])
            toast.success(`已选入视频「${picked[0].title || picked[0].id}」`)
          }
        }}
      />

      {/* 视频笔记：从全平台统一素材库选封面图弹窗 */}
      <MediaAssetPickerModal
        open={videoCoverPickerOpen}
        acceptKind="image"
        multiple={false}
        maxSelect={1}
        title="🖼 从全平台素材库选取小红书视频封面"
        sourcePlatform="xiaohongshu"
        uploadSource="xhs_upload"
        onClose={() => setVideoCoverPickerOpen(false)}
        onSelect={(picked) => {
          if (picked[0]) {
            setVideoCover(picked[0])
            toast.success(`已设置视频封面「${picked[0].title || picked[0].id}」`)
          }
        }}
      />

      {/* 从全平台统一素材库选图弹窗（支持 Muse 生图、小红书历史图、本地上传图） */}
      <MediaAssetPickerModal
        open={assetPickerOpen}
        acceptKind="image"
        multiple
        maxSelect={Math.max(1, 18 - images.length)}
        title="📦 从全平台素材库选取小红书配图（支持 Muse 生图与历史素材）"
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
          toast.success(`已从统一素材库加入 ${mapped.length} 张配图`)
        }}
      />

      {/* 多租户笔记草稿箱弹窗 */}
      <Modal
        open={draftsModalOpen}
        title={`📂 我的小红书笔记草稿箱（共 ${drafts.length} 篇）`}
        onClose={() => setDraftsModalOpen(false)}
      >
        <Stack gap={10}>
          <div className="hstack" style={{ justifyContent: 'space-between' }}>
            <span className="muted" style={{ fontSize: 12 }}>
              按当前登录账号严格隔离，支持随时载入继续编辑与协议发布
            </span>
            <Button size="sm" kind="ghost" busy={draftsLoading} onClick={() => void loadDrafts()}>
              刷新
            </Button>
          </div>
          {drafts.length === 0 ? (
            <Empty label="暂无已保存草稿" hint="编辑完笔记后点击右上角「💾 存草稿」即可保存至此处。" />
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
                      <strong style={{ fontSize: 13.5 }}>{d.title || '（无标题草稿）'}</strong>
                      {activeDraftId === d.id && <Badge tone="info">编辑中</Badge>}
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
                      <Badge tone="neutral">{d.visibility}</Badge>
                      <span className="muted">配图 {d.images.length} 张</span>
                      <span className="muted">标签 {d.tags.length} 个</span>
                    </div>
                    <div className="hstack" style={{ gap: 6 }}>
                      <Button size="sm" kind="primary" onClick={() => handleLoadDraft(d)}>
                        载入编辑
                      </Button>
                      <Button size="sm" kind="ghost" onClick={() => void handleDeleteDraft(d.id)}>
                        删除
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
