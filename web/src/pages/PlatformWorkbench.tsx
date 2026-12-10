// 多平台统一工作台（内容解析、账号登录态体检与扩展平台规划视图）。
//
// 面向非抖音平台（小红书 / B站 及任意通过 GET /api/platforms 注册的 active/beta/planned 平台）：
//   * 严格消费 usePlatform() 与 useAccount()（已按当前租户 + 当前平台双重隔离）
//   * 统一调用 POST /api/platforms/{platform}/parse 与 POST /api/platforms/{platform}/check_account
//   * 图片外链统一设置 referrerPolicy="no-referrer"，外部跳转链接严格校验 http(s) 协议

import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, api } from '../api'
import { useAccount } from '../AccountContext'
import { usePlatform } from '../PlatformContext'
import type { PlatformSpec } from '../types'
import { toast } from '../components/Toast'
import XhsStudioPanel from '../components/XhsStudioPanel'
import GenericPlatformPublishFlow from '../components/GenericPlatformPublishFlow'
import MediaAssetLibrary from '../components/MediaAssetLibrary'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from '../components/StepWizard'
import {
  Badge,
  Button,
  Card,
  CopyButton,
  Empty,
  ErrorBox,
  Field,
  Grid,
  Input,
  Mono,
  Page,
  Stack,
  StatRow,
  StatTile,
  Tabs,
  fmtNum,
  fmtTime,
} from '../components/ui'
import type { Tone } from '../components/ui'

// ---------------------------------------------------------------- 常量与辅助函数

const CAPABILITY_LABELS: Record<string, string> = {
  parse: '内容解析',
  batch_scrape: '批量采集',
  library: '本地资料库',
  my_content: '我的内容',
  live_monitor: '直播监控',
  live_record: '直播录制',
  im_bot: '私信互动',
  comment_ai: '评论 AI',
  lead_radar: '线索雷达',
  analytics: '数据分析',
  publish: '协议发布',
  ai_studio: 'AI 创作工坊',
  qrcode_login: '协议扫码登录',
  account_check: '登录态检测',
  user_profile: '创作者主页',
}

const AUTH_METHOD_LABELS: Record<string, string> = {
  cookie: '浏览器 Cookie',
  qr: '扫码登录',
  protocol: '协议登录',
  sms: '短信验证码',
  pc: '桌面客户端导入',
  oauth: 'OAuth 授权',
}

const CONTENT_TYPE_LABELS: Record<string, string> = {
  video: '视频',
  note: '图文笔记',
  image_text: '图文笔记',
  image: '图文',
  normal: '图文笔记',
  live: '直播间',
  article: '专栏文章',
  user: '创作者主页',
}

function statusMeta(status?: string): { label: string; tone: Tone } {
  if (status === 'active') return { label: '已接入', tone: 'ok' }
  if (status === 'beta') return { label: 'Beta', tone: 'info' }
  return { label: '扩展槽', tone: 'neutral' }
}

function placeholderForPlatform(platformId: string, platformName: string): string {
  if (platformId === 'bilibili') {
    return 'BV1... / av... / https://www.bilibili.com/video/BV... / https://live.bilibili.com/... / b23.tv/...'
  }
  if (platformId === 'xiaohongshu') {
    return 'https://www.xiaohongshu.com/explore/... / https://xhslink.com/... / 笔记 ID'
  }
  return `粘贴 ${platformName} 作品链接、短链或内容 ID...`
}

function safeHttpUrl(raw: unknown): string {
  const s = typeof raw === 'string' ? raw.trim() : ''
  if (!s) return ''
  if (/^https?:\/\//i.test(s)) return s
  if (s.startsWith('//')) return `https:${s}`
  return ''
}

function asRecord(v: unknown): Record<string, unknown> {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {}
}

function firstStr(...vals: unknown[]): string {
  for (const v of vals) {
    if (typeof v === 'string' && v.trim()) return v.trim()
    if (typeof v === 'number' && Number.isFinite(v)) return String(v)
  }
  return ''
}

function firstNum(...vals: unknown[]): number | null {
  for (const v of vals) {
    if (typeof v === 'number' && Number.isFinite(v)) return v
    if (typeof v === 'string' && v.trim() !== '') {
      const n = Number(v)
      if (Number.isFinite(n)) return n
    }
  }
  return null
}

function formatDuration(sec: number | null): string {
  if (sec === null || sec <= 0) return ''
  const total = Math.floor(sec)
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`
}

interface NormalizedParsedContent {
  platform: string
  contentType: string
  itemId: string
  title: string
  desc: string
  cover: string
  images: string[]
  url: string
  durationS: number | null
  createdAt: number | string | null
  categoryLabel: string
  isLive: boolean | null
  savedToLibrary: boolean
  libraryId: string
  hint: string
  author: {
    name: string
    uid: string
    avatar: string
  }
  tags: string[]
  stats: { key: string; label: string; value: number }[]
  raw: Record<string, unknown>
}

function normalizeParseResponse(res: Record<string, unknown>, fallbackPlatform: string): NormalizedParsedContent {
  const nested = asRecord(res.item ?? res.data ?? res.result)
  const src = Object.keys(nested).length > 0 ? { ...res, ...nested } : res
  const authorObj = asRecord(src.author ?? src.user ?? src.owner)
  const statsObj = asRecord(src.stats ?? src.statistics ?? src.interact_info)

  const cover = safeHttpUrl(
    src.cover ?? src.cover_url ?? src.pic ?? src.thumbnail ?? src.user_cover,
  )

  const rawImages = Array.isArray(src.images)
    ? src.images
    : Array.isArray(src.image_list)
      ? src.image_list
      : Array.isArray(src.pics)
        ? src.pics
        : []
  const images: string[] = []
  for (const img of rawImages) {
    let u = ''
    if (typeof img === 'string') {
      u = safeHttpUrl(img)
    } else if (img && typeof img === 'object') {
      const o = img as Record<string, unknown>
      u = safeHttpUrl(o.url ?? o.url_default ?? o.info_list ?? o.src)
    }
    if (u && !images.includes(u)) images.push(u)
  }

  const rawTags = Array.isArray(src.tags)
    ? src.tags
    : Array.isArray(src.tag_list)
      ? src.tag_list
      : []
  const tags: string[] = []
  for (const tg of rawTags) {
    let name = ''
    if (typeof tg === 'string') name = tg.trim()
    else if (tg && typeof tg === 'object') {
      name = firstStr((tg as Record<string, unknown>).name, (tg as Record<string, unknown>).title)
    }
    if (name && !tags.includes(name)) tags.push(name)
  }

  const statCandidates: { key: string; label: string; value: number | null }[] = [
    {
      key: 'views',
      label: '播放 / 浏览',
      value: firstNum(statsObj.views, statsObj.view, statsObj.play, statsObj.plays, src.views),
    },
    {
      key: 'online',
      label: '在线人气',
      value: firstNum(statsObj.online, src.online),
    },
    {
      key: 'likes',
      label: '点赞',
      value: firstNum(statsObj.likes, statsObj.like, statsObj.liked_count, statsObj.digg_count, src.likes),
    },
    {
      key: 'favorites',
      label: '收藏',
      value: firstNum(
        statsObj.favorites,
        statsObj.favorite,
        statsObj.collect,
        statsObj.collects,
        statsObj.collected_count,
        src.favorites,
      ),
    },
    {
      key: 'comments',
      label: '评论',
      value: firstNum(statsObj.comments, statsObj.comment, statsObj.comment_count, statsObj.reply, src.comments),
    },
    {
      key: 'coins',
      label: '投币',
      value: firstNum(statsObj.coins, statsObj.coin),
    },
    {
      key: 'danmaku',
      label: '弹幕',
      value: firstNum(statsObj.danmaku, statsObj.danmaku_count),
    },
    {
      key: 'shares',
      label: '分享',
      value: firstNum(statsObj.shares, statsObj.share, statsObj.share_count),
    },
    {
      key: 'attention',
      label: '主播关注',
      value: firstNum(statsObj.attention, statsObj.followers),
    },
  ]

  const stats = statCandidates
    .filter((s): s is { key: string; label: string; value: number } => s.value !== null)

  const contentType = firstStr(src.content_type, src.type, 'content').toLowerCase()
  const itemId = firstStr(src.item_id, src.content_id, src.bvid, src.note_id, src.room_id, src.id, src.aid)
  const title = firstStr(src.title, src.name)
  const desc = firstStr(src.desc, src.description, src.content)
  const url = safeHttpUrl(src.url ?? src.canonical_url ?? src.share_url ?? src.source_url)
  const durationS = firstNum(src.duration_s, src.duration)
  const rawCreated = src.created_at ?? src.pubdate ?? src.time ?? null
  const createdAt =
    typeof rawCreated === 'number' && rawCreated > 0
      ? rawCreated
      : typeof rawCreated === 'string' && rawCreated.trim()
        ? rawCreated.trim()
        : null

  const catParts = [
    firstStr(src.parent_area_name),
    firstStr(src.area_name),
    firstStr(src.tname),
    firstStr(src.category),
  ].filter(Boolean)
  const categoryLabel = Array.from(new Set(catParts)).join(' · ')

  const isLive =
    typeof src.is_live === 'boolean'
      ? src.is_live
      : typeof src.live_status === 'number'
        ? src.live_status === 1
        : null

  const savedToLibrary = Boolean(
    res.saved === true ||
      res.saved_to_library === true ||
      src.saved === true ||
      src.saved_to_library === true ||
      res.library_id ||
      src.library_id,
  )
  const libraryId = firstStr(res.library_id, src.library_id)

  return {
    platform: firstStr(src.platform, fallbackPlatform),
    contentType,
    itemId,
    title,
    desc,
    cover,
    images,
    url,
    durationS,
    createdAt,
    categoryLabel,
    isLive,
    savedToLibrary,
    libraryId,
    hint: firstStr(src.hint, res.hint),
    author: {
      name: firstStr(authorObj.name, authorObj.nickname, authorObj.uname, src.author_name),
      uid: firstStr(authorObj.uid, authorObj.mid, authorObj.user_id, authorObj.id, src.author_id),
      avatar: safeHttpUrl(authorObj.avatar ?? authorObj.face ?? src.author_avatar),
    },
    tags,
    stats,
    raw: res,
  }
}

type PlatParseStep = 'context' | 'parse' | 'result'

const PARSE_STAGE_SUBTITLES: Record<PlatParseStep, string> = {
  context: '确认本平台已开放能力与托管账号状态；匿名模式即可解析公开内容，绑定账号可解锁需登录资源',
  parse: '粘贴作品链接、短链或内容 ID 发起统一协议解析，成功后自动跳转至第 3 步审阅归档',
  result: '审阅归一化封面、作者、正文、数据指标与多图画廊，一键复制元数据或归档至本地资料库',
}

function quickHintsForPlatform(platformId: string, platformName: string): string[] {
  if (platformId === 'bilibili') {
    return ['BV 号（如 BV1xx411c7mD）', 'av 号（如 av170001）', '视频主页 / b23.tv 短链', 'B站直播间链接']
  }
  return [`${platformName} 作品主页链接`, `${platformName} 分享短链`, `${platformName} 作品 ID`]
}

// ---------------------------------------------------------------- 主页面组件

export default function PlatformWorkbench() {
  const navigate = useNavigate()
  const { activePlatform, activePlatformMeta, platforms, setActivePlatform } = usePlatform()
  const { accounts, activeAccount, activeAccountId, setActive } = useAccount()

  const [wbTab, setWbTab] = useState<'publish' | 'parse' | 'assets'>('publish')
  const [visitedWbTabs, setVisitedWbTabs] = useState<Record<string, boolean>>({ publish: true })
  const [xhsMounted, setXhsMounted] = useState<boolean>(() => activePlatform === 'xiaohongshu')
  const [visitedGenericPlatforms, setVisitedGenericPlatforms] = useState<string[]>(() =>
    activePlatform && activePlatform !== 'douyin' && activePlatform !== 'xiaohongshu' && activePlatform !== 'all'
      ? [activePlatform]
      : [],
  )
  const [target, setTarget] = useState('')
  const [saveToLibrary, setSaveToLibrary] = useState(true)
  const [parseBusy, setParseBusy] = useState(false)
  const [archiveBusy, setArchiveBusy] = useState(false)
  const [parseErr, setParseErr] = useState<ApiError | null>(null)
  const [parsed, setParsed] = useState<NormalizedParsedContent | null>(null)
  const [parseStep, setParseStep] = useState<PlatParseStep>('context')
  const [parseHistory, setParseHistory] = useState<Array<{ target: string; title: string; ts: number }>>([])

  const parseFlowKey = `platform.parse.${activePlatform}`
  const [parseFlowMode, setParseFlowMode] = useStepFlowMode(parseFlowKey, 'sequential')

  // 切换平台时标记小红书及其他通用平台已挂载（保活不卸载，各平台草稿与生成互不干扰）
  useEffect(() => {
    if (activePlatform === 'xiaohongshu') {
      setXhsMounted(true)
    } else if (activePlatform && activePlatform !== 'douyin' && activePlatform !== 'all') {
      setVisitedGenericPlatforms((prev) => (prev.includes(activePlatform) ? prev : [...prev, activePlatform]))
    }
    setParseErr(null)
  }, [activePlatform])

  const nonDouyinPlatforms = useMemo(
    () => platforms.filter((p) => p.platform_id !== 'douyin'),
    [platforms],
  )

  const isPlannedMeta = activePlatformMeta?.status === 'planned'
  const parseSteps = useMemo<WizardStepDef<PlatParseStep>[]>(
    () => [
      {
        id: 'context',
        title: '确认平台与账号状态',
        desc: activeAccount
          ? `当前账号：${activeAccount.label || activeAccount.account_id}`
          : '匿名公开接口可用（也可先绑定托管账号）',
        done: !isPlannedMeta,
        unlocked: true,
        badge: activeAccount ? '已绑号' : '匿名可用',
      },
      {
        id: 'parse',
        title: '输入链接或 ID 并解析',
        desc: parsed
          ? `已解析：${(parsed.title || parsed.itemId || '目标内容').slice(0, 16)}`
          : '输入作品链接、短链或内容 ID 发起解析',
        done: Boolean(parsed),
        unlocked: !isPlannedMeta,
        lockReason: '当前平台尚处于扩展槽规划阶段，暂未开放解析能力',
        badge: parsed ? '已解析' : target.trim() ? '待解析' : '待输入',
      },
      {
        id: 'result',
        title: '审阅解析结果与归档',
        desc: parsed
          ? parsed.savedToLibrary
            ? '已解析并存入本地资料库'
            : '查看结构化元数据、画廊与原始 JSON'
          : '完成第 2 步解析后审阅结果与归档',
        done: Boolean(parsed),
        unlocked: Boolean(parsed),
        lockReason: '请先在第 2 步输入链接或内容 ID 并完成解析',
        badge: parsed ? (parsed.savedToLibrary ? '已归档' : '已就绪') : '待解析',
      },
    ],
    [activeAccount, isPlannedMeta, parsed, target],
  )

  // 兜底：若用户在「全部聚合」或「抖音」作用域直接访问 /platform-hub，提供清晰的平台切换引导
  if (!activePlatformMeta || activePlatform === 'all' || activePlatform === 'douyin') {
    return (
      <Page
        title="多平台内容解析与运维工作台"
        desc="请选择下方任意已接入或扩展槽平台，进入该平台的独立内容解析与账号健康体检工作台"
        actions={
          <div className="hstack" style={{ gap: 8 }}>
            <Button size="sm" onClick={() => navigate('/content')}>
              前往 🎵 抖音内容创作
            </Button>
            <Button size="sm" kind="ghost" onClick={() => navigate('/dashboard')}>
              返回总览
            </Button>
          </div>
        }
      >
        <Stack gap={16}>
          <Card
            title="选择目标平台进入工作台"
            subtitle="抖音主平台请继续使用左侧「内容创作 / 直播监控 / 智能互动」；其余社媒平台统一通过本工作台执行内容解析与登录态检测"
          >
            {nonDouyinPlatforms.length === 0 ? (
              <Empty label="暂无已注册的扩展平台" hint="请联系管理员确认后端平台注册表配置。" />
            ) : (
              <Grid min={240}>
                {nonDouyinPlatforms.map((pl) => {
                  const st = statusMeta(pl.status)
                  return (
                    <div
                      key={pl.platform_id}
                      onClick={() => setActivePlatform(pl.platform_id)}
                      style={{
                        cursor: 'pointer',
                        padding: '14px 16px',
                        borderRadius: 10,
                        border: '1px solid var(--line)',
                        background: 'var(--bg2)',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 8,
                      }}
                    >
                      <div className="hstack" style={{ justifyContent: 'space-between', gap: 8 }}>
                        <span style={{ fontWeight: 700, fontSize: 15, color: 'var(--fg)' }}>
                          {pl.icon} {pl.name}
                        </span>
                        <Badge tone={st.tone}>{st.label}</Badge>
                      </div>
                      <div className="muted hint clamp-2" style={{ fontSize: 12.5 }}>
                        {pl.description || pl.name_en}
                      </div>
                      <div className="hstack" style={{ justifyContent: 'space-between', fontSize: 12 }}>
                        <span className="muted">托管账号: <strong>{pl.account_count ?? 0}</strong></span>
                        <span className="muted">可用插件: <strong>{pl.market_plugin_count ?? 0}</strong></span>
                      </div>
                      <div style={{ marginTop: 4 }}>
                        <Button
                          size="sm"
                          kind={pl.status === 'planned' ? 'default' : 'primary'}
                          onClick={() => setActivePlatform(pl.platform_id)}
                        >
                          进入 {pl.name} 工作台 →
                        </Button>
                      </div>
                    </div>
                  )
                })}
              </Grid>
            )}
          </Card>
        </Stack>
      </Page>
    )
  }

  const meta: PlatformSpec = activePlatformMeta
  const isPlanned = meta.status === 'planned'
  const st = statusMeta(meta.status)
  const accentColor = meta.color || '#6366f1'

  const handleParse = async (e?: React.FormEvent) => {
    if (e) e.preventDefault()
    const cleanTarget = target.trim()
    if (!cleanTarget) {
      toast.warn('请先输入要解析的链接或内容 ID')
      return
    }
    setParseBusy(true)
    setParseErr(null)
    try {
      const res = await api.post<Record<string, unknown>>(
        `/api/platforms/${encodeURIComponent(activePlatform)}/parse`,
        {
          target: cleanTarget,
          account_id: activeAccountId || undefined,
          save_to_library: saveToLibrary,
        },
        undefined,
        30000,
      )
      if (res && res.ok === false) {
        const msg = firstStr(res.error, res.message, res.hint, '解析失败')
        setParseErr(new ApiError(200, msg, [msg], 'validation', res))
        toast.warn(msg, { title: `${meta.name} 解析未成功` })
        return
      }
      const norm = normalizeParseResponse(res || {}, activePlatform)
      setParsed(norm)
      setParseHistory((prev) => {
        const nextItem = {
          target: cleanTarget,
          title: norm.title || norm.itemId || cleanTarget,
          ts: Date.now(),
        }
        return [nextItem, ...prev.filter((x) => x.target !== cleanTarget)].slice(0, 6)
      })
      setParseStep('result')
      toast.success(
        norm.title
          ? `已解析：${norm.title.slice(0, 36)}${norm.title.length > 36 ? '…' : ''}`
          : `${meta.name} 内容解析成功`,
        { title: norm.savedToLibrary ? '解析完成并已写入资料库' : '解析完成' },
      )
    } catch (err: unknown) {
      const apiErr =
        err instanceof ApiError
          ? err
          : new ApiError(0, err instanceof Error ? err.message : String(err), undefined, 'validation')
      setParseErr(apiErr)
      toast.error(apiErr.message || '内容解析失败', { title: `${meta.name} 解析失败` })
    } finally {
      setParseBusy(false)
    }
  }

  const handleSaveParsedToLibrary = async () => {
    if (!parsed) return
    const cleanTarget = target.trim() || parsed.url || parsed.itemId
    if (!cleanTarget) return
    setArchiveBusy(true)
    try {
      const res = await api.post<Record<string, unknown>>(
        `/api/platforms/${encodeURIComponent(activePlatform)}/parse`,
        {
          target: cleanTarget,
          account_id: activeAccountId || undefined,
          save_to_library: true,
        },
        undefined,
        30000,
      )
      if (res && res.ok === false) {
        const msg = firstStr(res.error, res.message, res.hint, '归档失败')
        toast.warn(msg)
        return
      }
      const norm = normalizeParseResponse(res || {}, activePlatform)
      setParsed({ ...norm, savedToLibrary: true })
      setSaveToLibrary(true)
      toast.success('已将该条解析结果归档至本地资料库')
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : '归档至本地资料库失败')
    } finally {
      setArchiveBusy(false)
    }
  }

  const switchWbTab = (next: 'publish' | 'parse' | 'assets') => {
    setWbTab(next)
    setVisitedWbTabs((prev) => (prev[next] ? prev : { ...prev, [next]: true }))
  }

  // 小红书专属完整创作工作台：访问过即保活挂载，切到其他平台再切回绝不清空正在编辑或生成的任务
  const xhsPageNode = xhsMounted ? (
    <div style={{ display: activePlatform === 'xiaohongshu' ? 'block' : 'none' }}>
      <Page
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span>📕</span>
            <span>小红书工作台</span>
            <Badge tone="ok">已接入</Badge>
          </span>
        }
        desc="小红书 AI 选题、图文/视频 4 步发布、Muse 一键图文/视频、手机实时预览与笔记解析"
        actions={
          <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
            <Button size="sm" kind="primary" onClick={() => navigate('/plugins')}>
              小红书插件市场
            </Button>
          </div>
        }
      >
        <XhsStudioPanel />
      </Page>
    </div>
  ) : null

  return (
    <>
      {xhsPageNode}
      {activePlatform !== 'xiaohongshu' && (
    <Page
      title={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span>{meta.icon}</span>
          <span>{meta.name}工作台</span>
          <Badge tone={st.tone}>{st.label}</Badge>
        </span>
      }
      desc={meta.description || `${meta.name} (${meta.name_en}) 独立内容解析、账号登录态检测与插件运维中心`}
      actions={
        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
          <Button size="sm" kind="primary" onClick={() => navigate('/plugins')}>
            本平台插件市场
          </Button>
        </div>
      }
    >
      <Stack gap={16}>
        {/* 1. 本平台紧凑状态条（严格仅展示当前平台信息，绝不展示其他平台） */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 12,
            padding: '12px 16px',
            borderRadius: 12,
            background: `color-mix(in srgb, ${accentColor} 8%, var(--bg2))`,
            border: `1px solid color-mix(in srgb, ${accentColor} 28%, var(--line))`,
          }}
        >
          <div className="hstack" style={{ gap: 14, flexWrap: 'wrap', fontSize: 13 }}>
            <span>
              本平台已绑定账号：<strong>{accounts.length}</strong> 个
            </span>
            {activeAccount ? (
              <span className="muted">
                当前使用账号：<strong style={{ color: 'var(--fg)' }}>{activeAccount.label || activeAccount.account_id}</strong>
              </span>
            ) : (
              <span className="muted">当前模式：匿名公开接口（绑定账号后可解锁需登录能力）</span>
            )}
            <span>
              可用插件：<strong>{meta.market_plugin_count ?? 0}</strong> 个
            </span>
          </div>
          {meta.capabilities && meta.capabilities.length > 0 && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              {meta.capabilities.map((cap) => (
                <Badge key={cap} tone={isPlanned ? 'neutral' : 'info'}>
                  {CAPABILITY_LABELS[cap] || cap}
                </Badge>
              ))}
            </div>
          )}
        </div>

        {/* 本平台功能切换（与抖音/小红书统一：4 步标准发布 | 内容解析 & 账号体检 | 全平台素材库；切 Tab 保活不清空） */}
        <Tabs
          active={wbTab}
          onChange={(k) => switchWbTab(k as 'publish' | 'parse' | 'assets')}
          tabs={[
            { key: 'publish', label: '🚀 作品发布（4 步流程）' },
            { key: 'assets', label: '📦 统一素材库' },
            { key: 'parse', label: '🔍 内容解析' },
          ]}
        />

        {(visitedWbTabs.publish || wbTab === 'publish') && (
          <div style={{ display: wbTab === 'publish' ? 'block' : 'none' }}>
            {Array.from(new Set([...visitedGenericPlatforms, meta.platform_id]))
              .filter((pid) => pid && pid !== 'douyin' && pid !== 'xiaohongshu' && pid !== 'all')
              .map((pid) => {
                const pMeta = platforms.find((p) => p.platform_id === pid) || (pid === meta.platform_id ? meta : null)
                if (!pMeta) return null
                const isCur = pid === meta.platform_id
                return (
                  <div key={pid} style={{ display: isCur ? 'block' : 'none' }}>
                    <GenericPlatformPublishFlow
                      platform={pMeta}
                      accounts={isCur ? accounts : []}
                      activeAccount={isCur ? activeAccount : null}
                      onSelectAccount={setActive}
                    />
                  </div>
                )
              })}
          </div>
        )}

        {(visitedWbTabs.assets || wbTab === 'assets') && (
          <div style={{ display: wbTab === 'assets' ? 'block' : 'none' }}>
            <MediaAssetLibrary sourcePlatform={meta.platform_id} uploadSource="manual" />
          </div>
        )}

        {/* 2. 计划扩展平台兜底卡片 vs 活跃平台统一内容解析卡片 */}
        <div style={{ display: wbTab === 'parse' ? 'block' : 'none' }}>
        <Stack gap={16}>
        {isPlanned ? (
          <Card
            title={`${meta.icon} ${meta.name} 扩展槽规划与接入指南`}
            subtitle={`平台标识: ${meta.platform_id} · 命名空间: ${meta.plugin_namespace || meta.platform_id} · API 前缀: ${meta.api_prefix || `/api/platforms/${meta.platform_id}`}`}
          >
            <Stack gap={14}>
              <div style={{ fontSize: 13, color: 'var(--fg2)', lineHeight: 1.65 }}>
                「{meta.name}」目前处于扩展槽就绪阶段，底层多租户账号加密存储、Cookie 校验规则、事件总线命名空间与平台插件隔离机制均已就绪。您可以提前托管该平台 Cookie 账号，或前往插件市场为「{meta.name}」快速脚手架创建专属插件。
              </div>

              <Grid min={240}>
                <div className="tile" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div className="tile-lb">规划能力路线图</div>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    {(meta.capabilities || []).length > 0 ? (
                      (meta.capabilities || []).map((c) => (
                        <Badge key={c} tone="info">{CAPABILITY_LABELS[c] || c}</Badge>
                      ))
                    ) : (
                      <span className="muted hint">通过平台插件按需扩展</span>
                    )}
                  </div>
                </div>

                <div className="tile" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div className="tile-lb">Cookie 凭据规范</div>
                  <div style={{ fontSize: 12.5, display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <div>
                      <span className="muted">必填键：</span>
                      {(meta.required_cookies || []).length > 0 ? (
                        <span style={{ display: 'inline-flex', gap: 4, flexWrap: 'wrap' }}>
                          {(meta.required_cookies || []).map((k) => (
                            <Mono key={k}>{k}</Mono>
                          ))}
                        </span>
                      ) : (
                        <span className="muted">无强制要求</span>
                      )}
                    </div>
                    <div>
                      <span className="muted">可选键：</span>
                      {(meta.optional_cookies || []).length > 0 ? (
                        <span style={{ display: 'inline-flex', gap: 4, flexWrap: 'wrap' }}>
                          {(meta.optional_cookies || []).map((k) => (
                            <Mono key={k}>{k}</Mono>
                          ))}
                        </span>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </div>
                  </div>
                </div>

                <div className="tile" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div className="tile-lb">认证与接入方式</div>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    {(meta.auth_methods || ['cookie']).map((m) => (
                      <Badge key={m} tone="neutral">{AUTH_METHOD_LABELS[m] || m}</Badge>
                    ))}
                  </div>
                  <div className="muted hint">
                    插件命名空间：<Mono>{meta.plugin_namespace || meta.platform_id}</Mono>
                  </div>
                </div>
              </Grid>

              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind="primary" onClick={() => navigate(`/user/accounts/${encodeURIComponent(meta.platform_id)}`)}>
                  前往个人中心「托管账号 → {meta.name}」绑定 →
                </Button>
                <Button size="sm" onClick={() => navigate('/plugins')}>
                  为 {meta.name} 创建 / 安装插件
                </Button>
              </div>
            </Stack>
          </Card>
        ) : (
          <Stack gap={12}>
            <StepWizardBar
              compact
              title={`${meta.name} 内容解析向导`}
              steps={parseSteps}
              activeId={parseStep}
              onChange={setParseStep}
              flowKey={parseFlowKey}
              mode={parseFlowMode}
              onModeChange={setParseFlowMode}
            />

            {(() => {
              const activeParseIdx = Math.max(
                0,
                parseSteps.findIndex((s) => s.id === parseStep),
              )
              const curParseStep = parseSteps[activeParseIdx] ?? parseSteps[0]
              const parsePendingHint =
                parseStep === 'context'
                  ? '确认平台能力与账号状态后即可进入第 2 步'
                  : parseStep === 'parse'
                    ? `粘贴 ${meta.name} 链接或内容 ID 并点击「开始解析」，成功后自动进入第 3 步`
                    : '请先在第 2 步完成链接解析后再审阅结果'
              const parseReadyHint =
                parseStep === 'context'
                  ? `${meta.name} 解析通道已就绪，点击进入第 2 步输入链接或内容 ID`
                  : parseStep === 'parse'
                    ? '已完成内容解析，点击进入第 3 步审阅结构化元数据与归档'
                    : parsed?.savedToLibrary
                      ? '解析结果已审阅并归档至本地资料库，可继续解析下一条'
                      : '解析结果已就绪，可复制元数据或点击「存入本地资料库」完成归档'
              const quickHints = quickHintsForPlatform(activePlatform, meta.name)

              return (
                <>
                  <StepStageBanner
                    stepNumber={activeParseIdx + 1}
                    title={curParseStep.title}
                    subtitle={PARSE_STAGE_SUBTITLES[parseStep]}
                    actions={
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <Badge tone={activeAccount ? 'ok' : 'neutral'}>
                          {activeAccount
                            ? `账号：${activeAccount.label || activeAccount.account_id}`
                            : '匿名公开模式'}
                        </Badge>
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => navigate(`/user/accounts/${encodeURIComponent(activePlatform)}`)}
                        >
                          管理 {meta.name} 账号 →
                        </Button>
                      </div>
                    }
                  />

                  {/* 第 1 步：确认平台与账号状态 */}
                  {parseStep === 'context' && (
                    <Card
                      title={`${meta.icon} 确认 ${meta.name} 平台能力与账号状态`}
                      subtitle={`统一解析端点：POST /api/platforms/${activePlatform}/parse`}
                      actions={
                        <Button
                          size="sm"
                          kind="primary"
                          onClick={() => navigate(`/user/accounts/${encodeURIComponent(activePlatform)}`)}
                        >
                          前往托管账号 → {meta.name}
                        </Button>
                      }
                    >
                      <Stack gap={12}>
                        <Grid min={240}>
                          <div className="tile" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                            <div className="tile-lb">当前解析身份</div>
                            {activeAccount ? (
                              <Stack gap={6}>
                                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                                  <Badge tone="ok">✓ 已绑定托管账号</Badge>
                                  <strong>{activeAccount.label || activeAccount.account_id}</strong>
                                </div>
                                <div className="muted" style={{ fontSize: 12 }}>
                                  解析时将自动附带该账号的加密 Cookie 与代理配置。
                                </div>
                                {accounts.length > 1 && (
                                  <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', marginTop: 2 }}>
                                    <span className="muted" style={{ fontSize: 12 }}>快速切换：</span>
                                    {accounts.map((acc) => (
                                      <Button
                                        key={acc.account_id}
                                        size="sm"
                                        kind={acc.account_id === activeAccount.account_id ? 'primary' : 'ghost'}
                                        onClick={() => setActive(acc.account_id)}
                                      >
                                        {acc.label || acc.account_id}
                                      </Button>
                                    ))}
                                  </div>
                                )}
                              </Stack>
                            ) : (
                              <Stack gap={6}>
                                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                                  <Badge tone="info">匿名公开接口模式</Badge>
                                  <span style={{ fontSize: 12.5 }}>无需绑号即可直接解析公开作品</span>
                                </div>
                                <div className="muted" style={{ fontSize: 12 }}>
                                  如需解析仅登录可见内容或提升限频配额，可点击右上角一键前往绑定 {meta.name} 账号。
                                </div>
                              </Stack>
                            )}
                          </div>

                          <div className="tile" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                            <div className="tile-lb">{meta.name} 已接入能力</div>
                            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                              {(meta.capabilities || []).length > 0 ? (
                                (meta.capabilities || []).map((cap) => (
                                  <Badge key={cap} tone="info">
                                    {CAPABILITY_LABELS[cap] || cap}
                                  </Badge>
                                ))
                              ) : (
                                <Badge tone="info">内容解析</Badge>
                              )}
                            </div>
                            <div className="muted hint" style={{ fontSize: 12 }}>
                              认证方式：
                              {(meta.auth_methods || ['cookie'])
                                .map((m) => AUTH_METHOD_LABELS[m] || m)
                                .join(' / ')}
                            </div>
                          </div>
                        </Grid>

                        <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                          <Button
                            size="sm"
                            kind="ghost"
                            onClick={() => navigate(`/user/accounts/${encodeURIComponent(activePlatform)}`)}
                          >
                            🔐 绑定 / 体检 {meta.name} 托管账号 →
                          </Button>
                          <Button size="sm" kind="primary" onClick={() => setParseStep('parse')}>
                            确认无误，进入第 2 步输入链接 →
                          </Button>
                        </div>
                      </Stack>
                    </Card>
                  )}

                  {/* 第 2 步：输入链接或 ID 并解析 */}
                  {parseStep === 'parse' && (
                    <Card
                      title={`🔍 ${meta.name} 统一内容解析`}
                      subtitle={
                        activeAccount
                          ? `当前将使用已选账号「${activeAccount.label || activeAccount.account_id}」的 Cookie / 代理发起解析`
                          : `当前未绑定 ${meta.name} 账号，将使用公开匿名模式解析（部分需登录内容可先导入账号 Cookie）`
                      }
                    >
                      <Stack gap={14}>
                        <form onSubmit={handleParse}>
                          <Stack gap={10}>
                            <Field
                              label={`${meta.name} 链接或内容 ID`}
                              hint={
                                activePlatform === 'bilibili'
                                  ? '支持 BV 号、av 号、视频主页链接、直播间链接及 b23.tv 短链（后端内置 SSRF 安全校验）'
                                  : activePlatform === 'xiaohongshu'
                                    ? '支持小红书笔记网页链接、xhslink.com 分享短链或 24 位笔记 ID'
                                    : `粘贴 ${meta.name} 内容链接或作品 ID 即可一键解析结构化元数据`
                              }
                            >
                              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                                <div style={{ flex: '1 1 320px' }}>
                                  <Input
                                    value={target}
                                    onChange={setTarget}
                                    placeholder={placeholderForPlatform(activePlatform, meta.name)}
                                    disabled={parseBusy}
                                  />
                                </div>
                                <Button
                                  type="submit"
                                  kind="primary"
                                  busy={parseBusy}
                                  disabled={!target.trim()}
                                >
                                  开始解析
                                </Button>
                                {(target || parsed || parseErr) && (
                                  <Button
                                    kind="ghost"
                                    disabled={parseBusy}
                                    onClick={() => {
                                      setTarget('')
                                      setParsed(null)
                                      setParseErr(null)
                                    }}
                                  >
                                    清空
                                  </Button>
                                )}
                              </div>
                            </Field>

                            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                              <label
                                style={{
                                  display: 'inline-flex',
                                  alignItems: 'center',
                                  gap: 8,
                                  fontSize: 13,
                                  color: 'var(--fg2)',
                                  cursor: 'pointer',
                                  userSelect: 'none',
                                }}
                              >
                                <input
                                  type="checkbox"
                                  checked={saveToLibrary}
                                  onChange={(e) => setSaveToLibrary(e.target.checked)}
                                  disabled={parseBusy}
                                />
                                <span>解析结果保存到本地资料库</span>
                              </label>
                              <span className="muted hint">
                                接口端点：<Mono>{`POST /api/platforms/${activePlatform}/parse`}</Mono>
                              </span>
                            </div>
                          </Stack>
                        </form>

                        {/* 支持格式快捷提示 */}
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', fontSize: 12 }}>
                          <span className="muted">支持输入格式：</span>
                          {quickHints.map((hint) => (
                            <Badge key={hint} tone="neutral">{hint}</Badge>
                          ))}
                        </div>

                        {/* 本次解析历史记录 */}
                        {parseHistory.length > 0 && (
                          <div
                            style={{
                              padding: '9px 12px',
                              borderRadius: 9,
                              background: 'var(--bg2)',
                              border: '1px solid var(--line)',
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 6,
                            }}
                          >
                            <div className="muted" style={{ fontSize: 12 }}>
                              最近解析记录（点击一键回填输入框）：
                            </div>
                            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                              {parseHistory.map((h) => (
                                <Button
                                  key={h.target}
                                  size="sm"
                                  kind="ghost"
                                  onClick={() => setTarget(h.target)}
                                >
                                  {h.title.slice(0, 22)}{h.title.length > 22 ? '…' : ''}
                                </Button>
                              ))}
                            </div>
                          </div>
                        )}

                        {parseErr && (
                          <ErrorBox error={parseErr} onRetry={() => void handleParse()} onClose={() => setParseErr(null)} />
                        )}

                        {parsed && (
                          <div
                            className="hstack"
                            style={{
                              justifyContent: 'space-between',
                              flexWrap: 'wrap',
                              gap: 8,
                              padding: '9px 12px',
                              borderRadius: 9,
                              background: 'rgba(16,185,129,0.08)',
                              border: '1px solid rgba(16,185,129,0.3)',
                              fontSize: 12.5,
                            }}
                          >
                            <span>
                              ✓ 最近已解析：<strong>{parsed.title || parsed.itemId || '目标内容'}</strong>
                            </span>
                            <Button size="sm" kind="primary" onClick={() => setParseStep('result')}>
                              查看第 3 步解析结果 →
                            </Button>
                          </div>
                        )}
                      </Stack>
                    </Card>
                  )}

                  {/* 第 3 步：审阅解析结果与归档 */}
                  {parseStep === 'result' && (
                    <Stack gap={12}>
                      {!parsed ? (
                        <div
                          className="hstack"
                          style={{
                            justifyContent: 'space-between',
                            flexWrap: 'wrap',
                            gap: 8,
                            padding: '10px 12px',
                            borderRadius: 10,
                            background: 'rgba(245,158,11,0.09)',
                            border: '1px solid rgba(245,158,11,0.35)',
                            fontSize: 12.5,
                          }}
                        >
                          <span>⚠️ 前置提醒：尚未完成链接解析，当前暂无结构化解析结果可供审阅。</span>
                          <Button size="sm" kind="primary" onClick={() => setParseStep('parse')}>
                            前往第 2 步输入链接并解析 →
                          </Button>
                        </div>
                      ) : (
                        <Card
                          title={`📋 ${meta.name} 解析结果审阅与归档`}
                          subtitle={
                            parsed.savedToLibrary
                              ? `已自动写入本地资料库${parsed.libraryId ? ` (#${parsed.libraryId})` : ''}`
                              : '当前解析结果尚未写入本地资料库，可点击右侧按钮一键补存'
                          }
                          actions={
                            <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                              {!parsed.savedToLibrary && (
                                <Button
                                  size="sm"
                                  kind="primary"
                                  busy={archiveBusy}
                                  onClick={() => void handleSaveParsedToLibrary()}
                                >
                                  📥 存入本地资料库
                                </Button>
                              )}
                              <Button size="sm" kind="ghost" onClick={() => setParseStep('parse')}>
                                ↻ 解析其他链接
                              </Button>
                            </div>
                          }
                        >
                          <div
                            style={{
                              borderRadius: 12,
                              border: '1px solid var(--line-strong, var(--line))',
                              background: 'var(--bg2)',
                              padding: 16,
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 14,
                            }}
                          >
                            {/* 顶部：封面 + 标题 + 作者 + 快捷操作 */}
                            <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'flex-start' }}>
                              {parsed.cover && (
                                <a
                                  href={parsed.cover}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  title="点击查看原图"
                                  style={{
                                    flexShrink: 0,
                                    width: 200,
                                    maxWidth: '100%',
                                    borderRadius: 10,
                                    overflow: 'hidden',
                                    border: '1px solid var(--line)',
                                    background: 'var(--bg3)',
                                    display: 'block',
                                  }}
                                >
                                  <img
                                    src={parsed.cover}
                                    alt={parsed.title || '内容封面'}
                                    referrerPolicy="no-referrer"
                                    style={{
                                      width: '100%',
                                      height: 132,
                                      objectFit: 'cover',
                                      display: 'block',
                                    }}
                                  />
                                </a>
                              )}

                              <div style={{ flex: '1 1 280px', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 8 }}>
                                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                                  <Badge tone="info">
                                    {meta.icon} {CONTENT_TYPE_LABELS[parsed.contentType] || parsed.contentType}
                                  </Badge>
                                  {parsed.isLive === true && <Badge tone="ok">● 直播中</Badge>}
                                  {parsed.isLive === false && <Badge tone="neutral">未开播</Badge>}
                                  {parsed.categoryLabel && <Badge tone="neutral">{parsed.categoryLabel}</Badge>}
                                  {parsed.durationS !== null && parsed.durationS > 0 && (
                                    <Badge tone="neutral">时长 {formatDuration(parsed.durationS)}</Badge>
                                  )}
                                  {parsed.savedToLibrary && (
                                    <Badge tone="ok">
                                      ✓ 已存入资料库{parsed.libraryId ? ` #${parsed.libraryId}` : ''}
                                    </Badge>
                                  )}
                                </div>

                                <h3 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: 'var(--fg)', lineHeight: 1.4 }}>
                                  {parsed.title || '（无标题内容）'}
                                </h3>

                                {/* 作者信息 */}
                                {(parsed.author.name || parsed.author.uid) && (
                                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 12.5 }}>
                                    {parsed.author.avatar && (
                                      <img
                                        src={parsed.author.avatar}
                                        alt={parsed.author.name || '作者头像'}
                                        referrerPolicy="no-referrer"
                                        style={{
                                          width: 22,
                                          height: 22,
                                          borderRadius: '50%',
                                          objectFit: 'cover',
                                          border: '1px solid var(--line)',
                                        }}
                                      />
                                    )}
                                    {parsed.author.name && (
                                      <strong style={{ color: 'var(--fg)' }}>{parsed.author.name}</strong>
                                    )}
                                    {parsed.author.uid && (
                                      <span className="muted">
                                        UID: <Mono>{parsed.author.uid}</Mono>
                                      </span>
                                    )}
                                    {parsed.createdAt && (
                                      <span className="muted">· 发布于 {fmtTime(parsed.createdAt)}</span>
                                    )}
                                  </div>
                                )}

                                {/* 简介 / 正文 */}
                                {parsed.desc && (
                                  <div
                                    style={{
                                      fontSize: 13,
                                      color: 'var(--fg2)',
                                      lineHeight: 1.6,
                                      whiteSpace: 'pre-wrap',
                                      wordBreak: 'break-word',
                                      maxHeight: 160,
                                      overflowY: 'auto',
                                      padding: '8px 10px',
                                      borderRadius: 8,
                                      background: 'var(--bg3)',
                                    }}
                                  >
                                    {parsed.desc}
                                  </div>
                                )}

                                {/* 标签 */}
                                {parsed.tags.length > 0 && (
                                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                                    {parsed.tags.map((tag) => (
                                      <Badge key={tag} tone="neutral">#{tag}</Badge>
                                    ))}
                                  </div>
                                )}

                                {parsed.hint && (
                                  <div className="muted hint" style={{ fontSize: 12 }}>
                                    ℹ️ {parsed.hint}
                                  </div>
                                )}

                                {/* 底部 ID、快捷复制与外链操作 */}
                                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', marginTop: 2 }}>
                                  {parsed.itemId && (
                                    <span className="muted" style={{ fontSize: 12 }}>
                                      内容 ID：<Mono>{parsed.itemId}</Mono>
                                    </span>
                                  )}
                                  {parsed.itemId && <CopyButton text={parsed.itemId} label="复制 ID" />}
                                  {parsed.title && <CopyButton text={parsed.title} label="复制标题" />}
                                  {parsed.url && <CopyButton text={parsed.url} label="复制链接" />}
                                  {parsed.url && (
                                    <a
                                      href={parsed.url}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                      className="btn btn-default btn-sm"
                                    >
                                      打开原链接 ↗
                                    </a>
                                  )}
                                </div>
                              </div>
                            </div>

                            {/* 数据指标行 */}
                            {parsed.stats.length > 0 && (
                              <StatRow min={120}>
                                {parsed.stats.map((s) => (
                                  <StatTile key={s.key} label={s.label} value={fmtNum(s.value)} />
                                ))}
                              </StatRow>
                            )}

                            {/* 多图画廊预览（如小红书图文笔记） */}
                            {parsed.images.length > 0 && (
                              <div>
                                <div className="muted" style={{ fontSize: 12, marginBottom: 8 }}>
                                  图片预览（共 {parsed.images.length} 张）
                                </div>
                                <div
                                  style={{
                                    display: 'grid',
                                    gridTemplateColumns: 'repeat(auto-fill, minmax(120px, 1fr))',
                                    gap: 8,
                                  }}
                                >
                                  {parsed.images.map((imgUrl, idx) => (
                                    <a
                                      key={`${imgUrl}-${idx}`}
                                      href={imgUrl}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                      title={`查看第 ${idx + 1} 张原图`}
                                      style={{
                                        display: 'block',
                                        borderRadius: 8,
                                        overflow: 'hidden',
                                        border: '1px solid var(--line)',
                                        background: 'var(--bg3)',
                                      }}
                                    >
                                      <img
                                        src={imgUrl}
                                        alt={`图 ${idx + 1}`}
                                        referrerPolicy="no-referrer"
                                        style={{
                                          width: '100%',
                                          height: 110,
                                          objectFit: 'cover',
                                          display: 'block',
                                        }}
                                      />
                                    </a>
                                  ))}
                                </div>
                              </div>
                            )}

                            {/* 原始响应折叠查看 */}
                            <details style={{ fontSize: 12 }}>
                              <summary style={{ cursor: 'pointer', color: 'var(--fg3)' }}>查看原始解析 JSON</summary>
                              <pre
                                style={{
                                  marginTop: 8,
                                  padding: 10,
                                  borderRadius: 8,
                                  background: 'var(--bg3)',
                                  maxHeight: 240,
                                  overflow: 'auto',
                                  fontSize: 11.5,
                                }}
                              >
                                {JSON.stringify(parsed.raw, null, 2)}
                              </pre>
                            </details>
                          </div>
                        </Card>
                      )}
                    </Stack>
                  )}

                  <StepWizardFooter
                    steps={parseSteps}
                    activeId={parseStep}
                    onChange={setParseStep}
                    flowKey={parseFlowKey}
                    mode={parseFlowMode}
                    pendingHint={parsePendingHint}
                    readyHint={parseReadyHint}
                    finishAction={
                      parsed ? (
                        <Button size="sm" kind="ghost" onClick={() => setParseStep('parse')}>
                          ↻ 解析下一条链接
                        </Button>
                      ) : undefined
                    }
                  />
                </>
              )
            })()}
          </Stack>
        )}
        </Stack>
        </div>
      </Stack>
    </Page>
      )}
    </>
  )
}
