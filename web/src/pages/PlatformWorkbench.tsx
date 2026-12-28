// 多平台统一工作台（内容解析、账号登录态体检与扩展平台规划视图）。
//
// 面向非抖音平台（小红书 / B站 及任意通过 GET /api/platforms 注册的 active/beta/planned 平台）：
//   * 严格消费 usePlatform() 与 useAccount()（已按当前租户 + 当前平台双重隔离）
//   * 统一调用 POST /api/platforms/{platform}/parse 与 POST /api/platforms/{platform}/check_account
//   * 图片外链统一设置 referrerPolicy="no-referrer"，外部跳转链接严格校验 http(s) 协议

import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { ApiError, api } from '../api'
import { t, useLang } from '../i18n'
import { useAccount } from '../AccountContext'
import { usePageActive } from '../app/PageActivityContext'
import { platformDisplayDesc, platformDisplayName, usePlatform } from '../PlatformContext'
import { platformStatusText } from '../lib/pluginI18n'
import { safeExternalUrl } from '../lib/safeUrl'
import type { PlatformSpec } from '../types'
import { toast } from '../components/Toast'
import XhsStudioPanel from '../components/XhsStudioPanel'
import GenericPlatformPublishFlow from '../components/GenericPlatformPublishFlow'
import ManifestCompilerCard from '../components/ManifestCompilerCard'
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

function getCapabilityLabels(): Record<string, string> {
  return {
    parse: t('pubHub.wb.cap.parse'),
    batch_scrape: t('pubHub.wb.cap.batch'),
    library: t('pubHub.wb.cap.library'),
    my_content: t('pubHub.wb.cap.myContent'),
    live_monitor: t('pubHub.wb.cap.liveMonitor'),
    live_record: t('pubHub.wb.cap.liveRecord'),
    im_bot: t('pubHub.wb.cap.imBot'),
    comment_ai: t('pubHub.wb.cap.commentAi'),
    lead_radar: t('pubHub.wb.cap.leadRadar'),
    analytics: t('pubHub.wb.cap.analytics'),
    publish: t('pubHub.wb.cap.publish'),
    ai_studio: t('pubHub.wb.cap.aiStudio'),
    qrcode_login: t('pubHub.wb.cap.qrLogin'),
    account_check: t('pubHub.wb.cap.acctCheck'),
    user_profile: t('pubHub.wb.cap.userProfile'),
  }
}

function getAuthMethodLabels(): Record<string, string> {
  return {
    cookie: t('pubHub.wb.auth.cookie'),
    qr: t('pubHub.wb.auth.qr'),
    protocol: t('pubHub.wb.auth.protocol'),
    sms: t('pubHub.wb.auth.sms'),
    pc: t('pubHub.wb.auth.pc'),
    oauth: t('pubHub.wb.auth.oauth'),
  }
}

function getContentTypeLabels(): Record<string, string> {
  return {
    video: t('pubHub.wb.ct.video'),
    note: t('pubHub.wb.ct.note'),
    image_text: t('pubHub.wb.ct.note'),
    image: t('pubHub.wb.ct.image'),
    normal: t('pubHub.wb.ct.note'),
    live: t('pubHub.wb.ct.live'),
    article: t('pubHub.wb.ct.article'),
    user: t('pubHub.wb.ct.user'),
  }
}

function statusMeta(status?: string): { label: string; tone: Tone } {
  if (status === 'active') return { label: t('pubHub.wb.statusActive'), tone: 'ok' }
  if (status === 'beta') return { label: platformStatusText(status), tone: 'info' }
  return { label: t('pubHub.wb.statusPlanned'), tone: 'neutral' }
}

function placeholderForPlatform(platformId: string, platformName: string): string {
  if (platformId === 'bilibili') {
    return 'BV1... / av... / https://www.bilibili.com/video/BV... / https://live.bilibili.com/... / b23.tv/...'
  }
  if (platformId === 'xiaohongshu') {
    return t('pubHub.wb.phXhs')
  }
  return t('pubHub.wb.phGeneric', { platform: platformName })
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
      label: t('pubHub.wb.stat.views'),
      value: firstNum(statsObj.views, statsObj.view, statsObj.play, statsObj.plays, src.views),
    },
    {
      key: 'online',
      label: t('pubHub.wb.stat.online'),
      value: firstNum(statsObj.online, src.online),
    },
    {
      key: 'likes',
      label: t('pubHub.wb.stat.likes'),
      value: firstNum(statsObj.likes, statsObj.like, statsObj.liked_count, statsObj.digg_count, src.likes),
    },
    {
      key: 'favorites',
      label: t('pubHub.wb.stat.favorites'),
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
      label: t('pubHub.wb.stat.comments'),
      value: firstNum(statsObj.comments, statsObj.comment, statsObj.comment_count, statsObj.reply, src.comments),
    },
    {
      key: 'coins',
      label: t('pubHub.wb.stat.coins'),
      value: firstNum(statsObj.coins, statsObj.coin),
    },
    {
      key: 'danmaku',
      label: t('pubHub.wb.stat.danmaku'),
      value: firstNum(statsObj.danmaku, statsObj.danmaku_count),
    },
    {
      key: 'shares',
      label: t('pubHub.wb.stat.shares'),
      value: firstNum(statsObj.shares, statsObj.share, statsObj.share_count),
    },
    {
      key: 'attention',
      label: t('pubHub.wb.stat.attention'),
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

function getParseStageSubtitle(s: PlatParseStep): string {
  if (s === 'context') return t('pubHub.wb.sub.context')
  if (s === 'parse') return t('pubHub.wb.sub.parse')
  return t('pubHub.wb.sub.result')
}

function quickHintsForPlatform(platformId: string, platformName: string): string[] {
  if (platformId === 'bilibili') {
    return [t('pubHub.wb.hint.biliBv'), t('pubHub.wb.hint.biliAv'), t('pubHub.wb.hint.biliShort'), t('pubHub.wb.hint.biliLive')]
  }
  return [t('pubHub.wb.hint.genericUrl', { platform: platformName }), t('pubHub.wb.hint.genericShort', { platform: platformName }), t('pubHub.wb.hint.genericId', { platform: platformName })]
}

// ---------------------------------------------------------------- 主页面组件

export default function PlatformWorkbench() {
  const [lang] = useLang()
  const capabilityLabels = getCapabilityLabels()
  const authMethodLabels = getAuthMethodLabels()
  const contentTypeLabels = getContentTypeLabels()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const pageActive = usePageActive()
  const { activePlatform, activePlatformMeta, platforms, setActivePlatform } = usePlatform()
  const { accounts, activeAccount, activeAccountId, setActive, loading: accountsLoading } = useAccount()

  const [wbTab, setWbTab] = useState<'publish' | 'manifest' | 'parse' | 'assets'>('publish')
  const [visitedWbTabs, setVisitedWbTabs] = useState<Record<string, boolean>>({ publish: true })

  useEffect(() => {
    if (!pageActive || activePlatform === 'xiaohongshu') return
    const q = (searchParams.get('tab') || '').trim().toLowerCase()
    const mapped =
      q === 'assets'
        ? 'assets'
        : q === 'manifest'
          ? 'manifest'
          : q === 'parse'
            ? 'parse'
            : q === 'editor' || q === 'publish'
              ? 'publish'
              : null
    if (mapped) {
      setWbTab(mapped)
      setVisitedWbTabs((prev) => (prev[mapped] ? prev : { ...prev, [mapped]: true }))
    }
  }, [pageActive, activePlatform, searchParams])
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
        title: t('pubHub.wb.step1Title'),
        desc: activeAccount
          ? t('pubHub.wb.step1DescAcct', { acct: activeAccount.label || activeAccount.account_id })
          : t('pubHub.wb.step1DescAnon'),
        done: !isPlannedMeta,
        unlocked: true,
        badge: activeAccount ? t('pubHub.wb.badgeBound') : t('pubHub.wb.badgeAnon'),
      },
      {
        id: 'parse',
        title: t('pubHub.wb.step2Title'),
        desc: parsed
          ? t('pubHub.wb.step2DescDone', { title: (parsed.title || parsed.itemId || t('pubHub.wb.targetContent')).slice(0, 16) })
          : t('pubHub.wb.step2DescIdle'),
        done: Boolean(parsed),
        unlocked: !isPlannedMeta,
        lockReason: t('pubHub.wb.plannedLock'),
        badge: parsed ? t('pubHub.wb.badgeParsed') : target.trim() ? t('pubHub.wb.badgePendingParse') : t('pubHub.wb.badgePendingInput'),
      },
      {
        id: 'result',
        title: t('pubHub.wb.step3Title'),
        desc: parsed
          ? parsed.savedToLibrary
            ? t('pubHub.wb.step3DescSaved')
            : t('pubHub.wb.step3DescReady')
          : t('pubHub.wb.step3DescIdle'),
        done: Boolean(parsed),
        unlocked: Boolean(parsed),
        lockReason: t('pubHub.wb.step3Lock'),
        badge: parsed ? (parsed.savedToLibrary ? t('pubHub.wb.badgeArchived') : t('pubHub.wiz.ready')) : t('pubHub.wb.badgePendingParse'),
      },
    ],
    [activeAccount, isPlannedMeta, parsed, target, lang],
  )

  // 兜底：若用户在「全部聚合」或「抖音」作用域直接访问 /platform-hub，提供清晰的平台切换引导
  if (!activePlatformMeta || activePlatform === 'all' || activePlatform === 'douyin') {
    return (
      <Page
        title={t('pubHub.wb.hubTitle')}
        desc={t('pubHub.wb.hubDesc')}
        actions={
          <div className="hstack" style={{ gap: 8 }}>
            <Button size="sm" onClick={() => navigate('/content')}>
              {t('pubHub.wb.goDouyinContent')}
            </Button>
            <Button size="sm" kind="ghost" onClick={() => navigate('/dashboard')}>
              {t('pubHub.wb.backDash')}
            </Button>
          </div>
        }
      >
        <Stack gap={16}>
          <ManifestCompilerCard
            activePlatform={activePlatform}
            platformName={activePlatformMeta ? platformDisplayName(activePlatformMeta) : ''}
          />
          <Card
            title={t('pubHub.wb.pickPlatTitle')}
            subtitle={t('pubHub.wb.pickPlatSub')}
          >
            {nonDouyinPlatforms.length === 0 ? (
              <Empty label={t('pubHub.wb.noExtPlats')} hint={t('pubHub.wb.noExtPlatsHint')} />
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
                          {pl.icon} {platformDisplayName(pl)}
                        </span>
                        <Badge tone={st.tone}>{st.label}</Badge>
                      </div>
                      <div className="muted hint clamp-2" style={{ fontSize: 12.5 }}>
                        {platformDisplayDesc(pl) || platformDisplayName(pl)}
                      </div>
                      <div className="hstack" style={{ justifyContent: 'space-between', fontSize: 12 }}>
                        <span className="muted">{t('pubHub.wb.managedAcctsColon')}<strong>{pl.account_count ?? 0}</strong></span>
                        <span className="muted">{t('pubHub.wb.availPluginsColon')}<strong>{pl.market_plugin_count ?? 0}</strong></span>
                      </div>
                      <div style={{ marginTop: 4 }}>
                        <Button
                          size="sm"
                          kind={pl.status === 'planned' ? 'default' : 'primary'}
                          onClick={() => setActivePlatform(pl.platform_id)}
                        >
                          {t('pubHub.wb.enterWbBtn', { platform: platformDisplayName(pl) })}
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
  const platformName = platformDisplayName(meta)
  const platformNameEn = meta.name_en || platformName
  const isPlanned = meta.status === 'planned'
  const st = statusMeta(meta.status)
  const accentColor = meta.color || '#6366f1'

  const handleParse = async (e?: React.FormEvent) => {
    if (e) e.preventDefault()
    const cleanTarget = target.trim()
    if (!cleanTarget) {
      toast.warn(t('pubHub.wb.needParseTarget'))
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
        const msg = firstStr(res.error, res.message, res.hint, t('pubHub.wb.parseFailed'))
        setParseErr(new ApiError(200, msg, [msg], 'validation', res))
        toast.warn(msg, { title: t('pubHub.wb.parseUnsuccessful', { platform: platformName }) })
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
          ? t('pubHub.wb.parsedOkTitle', { title: `${norm.title.slice(0, 36)}${norm.title.length > 36 ? '…' : ''}` })
          : t('pubHub.wb.parsedOkGeneric', { platform: platformName }),
        { title: norm.savedToLibrary ? t('pubHub.wb.parsedSavedToast') : t('pubHub.wb.parsedDoneToast') },
      )
    } catch (err: unknown) {
      const apiErr =
        err instanceof ApiError
          ? err
          : new ApiError(0, err instanceof Error ? err.message : String(err), undefined, 'validation')
      setParseErr(apiErr)
      toast.error(apiErr.message || t('pubHub.wb.parseErrFallback'), { title: t('pubHub.wb.parseErrTitle', { platform: platformName }) })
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
        const msg = firstStr(res.error, res.message, res.hint, t('pubHub.wb.archiveFailed'))
        toast.warn(msg)
        return
      }
      const norm = normalizeParseResponse(res || {}, activePlatform)
      setParsed({ ...norm, savedToLibrary: true })
      setSaveToLibrary(true)
      toast.success(t('pubHub.wb.archivedToast'))
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : t('pubHub.wb.archiveErr'))
    } finally {
      setArchiveBusy(false)
    }
  }

  const switchWbTab = (next: 'publish' | 'manifest' | 'parse' | 'assets') => {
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
            <span>{t('pubHub.wb.xhsWbTitle')}</span>
            <Badge tone="ok">{t('pubHub.wb.statusActive')}</Badge>
          </span>
        }
        desc={t('pubHub.wb.xhsWbDesc')}
        actions={
          <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
            <Button size="sm" kind="primary" onClick={() => navigate('/plugins')}>
              {t('pubHub.wb.xhsPluginMarket')}
            </Button>
          </div>
        }
      >
        <Stack gap={16}>
          <XhsStudioPanel />
          <ManifestCompilerCard activePlatform="xiaohongshu" platformName={t('pubHub.plat.xhs')} />
        </Stack>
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
          <span>{t('pubHub.wb.platWbTitle', { platform: platformName })}</span>
          <Badge tone={st.tone}>{st.label}</Badge>
        </span>
      }
      desc={platformDisplayDesc(meta) || t('pubHub.wb.platWbDescFallback', { name: platformName, nameEn: platformNameEn })}
      actions={
        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
          <Button size="sm" kind="primary" onClick={() => navigate('/plugins')}>
            {t('pubHub.wb.platPluginMarket')}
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
              {t('pubHub.wb.boundCountPrefix')}<strong>{accounts.length}</strong>{t('pubHub.wb.countUnit')}
            </span>
            {activeAccount ? (
              <span className="muted">
                {t('pubHub.wb.currentAcctPrefix')}<strong style={{ color: 'var(--fg)' }}>{activeAccount.label || activeAccount.account_id}</strong>
              </span>
            ) : (
              <span className="muted">{t('pubHub.wb.anonModeDesc')}</span>
            )}
            <span>
              {t('pubHub.wb.pluginsCountPrefix')}<strong>{meta.market_plugin_count ?? 0}</strong>{t('pubHub.wb.countUnit')}
            </span>
          </div>
          {meta.capabilities && meta.capabilities.length > 0 && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              {meta.capabilities.map((cap) => (
                <Badge key={cap} tone={isPlanned ? 'neutral' : 'info'}>
                  {capabilityLabels[cap] || cap}
                </Badge>
              ))}
            </div>
          )}
        </div>

        {/* 本平台功能切换（与抖音/小红书统一：4 步标准发布 | 内容解析 & 账号体检 | 全平台素材库；切 Tab 保活不清空） */}
        <Tabs
          active={wbTab}
          onChange={(k) => switchWbTab(k as 'publish' | 'manifest' | 'parse' | 'assets')}
          tabs={[
            { key: 'publish', label: t('pubHub.wb.tabPublish') },
            { key: 'manifest', label: t('pubHub.wb.tabManifest') },
            { key: 'assets', label: t('pubHub.wb.tabAssets') },
            { key: 'parse', label: t('pubHub.wb.tabParse') },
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
                      accountsLoading={isCur ? accountsLoading : false}
                      onSelectAccount={setActive}
                    />
                  </div>
                )
              })}
          </div>
        )}

        {(visitedWbTabs.manifest || wbTab === 'manifest') && (
          <div style={{ display: wbTab === 'manifest' ? 'block' : 'none' }}>
            <ManifestCompilerCard activePlatform={meta.platform_id} platformName={platformName} />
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
            title={t('pubHub.wb.plannedTitle', { icon: meta.icon, platform: platformName })}
            subtitle={t('pubHub.wb.plannedSub', { id: meta.platform_id, ns: meta.plugin_namespace || meta.platform_id, prefix: meta.api_prefix || `/api/platforms/${meta.platform_id}` })}
          >
            <Stack gap={14}>
              <div style={{ fontSize: 13, color: 'var(--fg2)', lineHeight: 1.65 }}>
                {t('pubHub.wb.plannedBody', { platform: platformName })}
              </div>

              <Grid min={240}>
                <div className="tile" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div className="tile-lb">{t('pubHub.wb.roadmapTitle')}</div>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    {(meta.capabilities || []).length > 0 ? (
                      (meta.capabilities || []).map((c) => (
                        <Badge key={c} tone="info">{capabilityLabels[c] || c}</Badge>
                      ))
                    ) : (
                      <span className="muted hint">{t('pubHub.wb.extOnDemand')}</span>
                    )}
                  </div>
                </div>

                <div className="tile" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div className="tile-lb">{t('pubHub.wb.cookieSpecTitle')}</div>
                  <div style={{ fontSize: 12.5, display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <div>
                      <span className="muted">{t('pubHub.wb.reqKeys')}</span>
                      {(meta.required_cookies || []).length > 0 ? (
                        <span style={{ display: 'inline-flex', gap: 4, flexWrap: 'wrap' }}>
                          {(meta.required_cookies || []).map((k) => (
                            <Mono key={k}>{k}</Mono>
                          ))}
                        </span>
                      ) : (
                        <span className="muted">{t('pubHub.wb.noReqKeys')}</span>
                      )}
                    </div>
                    <div>
                      <span className="muted">{t('pubHub.wb.optKeys')}</span>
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
                  <div className="tile-lb">{t('pubHub.wb.authMethodsTitle')}</div>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    {(meta.auth_methods || ['cookie']).map((m) => (
                      <Badge key={m} tone="neutral">{authMethodLabels[m] || m}</Badge>
                    ))}
                  </div>
                  <div className="muted hint">
                    {t('pubHub.wb.pluginNs')}<Mono>{meta.plugin_namespace || meta.platform_id}</Mono>
                  </div>
                </div>
              </Grid>

              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind="primary" onClick={() => navigate(`/user/accounts/${encodeURIComponent(meta.platform_id)}`)}>
                  {t('pubHub.wb.goBindPlat', { platform: platformName })}
                </Button>
                <Button size="sm" onClick={() => navigate('/plugins')}>
                  {t('pubHub.wb.installPluginFor', { platform: platformName })}
                </Button>
              </div>
            </Stack>
          </Card>
        ) : (
          <Stack gap={12}>
            <StepWizardBar
              compact
              title={t('pubHub.wb.parseWizTitle', { platform: platformName })}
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
                  ? t('pubHub.wb.pendContext')
                  : parseStep === 'parse'
                    ? t('pubHub.wb.pendParse', { platform: platformName })
                    : t('pubHub.wb.pendResult')
              const parseReadyHint =
                parseStep === 'context'
                  ? t('pubHub.wb.readyContext', { platform: platformName })
                  : parseStep === 'parse'
                    ? t('pubHub.wb.readyParse')
                    : parsed?.savedToLibrary
                      ? t('pubHub.wb.readyResultSaved')
                      : t('pubHub.wb.readyResultUnsaved')
              const quickHints = quickHintsForPlatform(activePlatform, platformName)

              return (
                <>
                  <StepStageBanner
                    stepNumber={activeParseIdx + 1}
                    title={curParseStep.title}
                    subtitle={getParseStageSubtitle(parseStep)}
                    actions={
                      <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <Badge tone={activeAccount ? 'ok' : 'neutral'}>
                          {activeAccount
                            ? t('pubHub.wb.acctColonBadge', { acct: activeAccount.label || activeAccount.account_id })
                            : t('pubHub.wb.anonPublicBadge')}
                        </Badge>
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => navigate(`/user/accounts/${encodeURIComponent(activePlatform)}`)}
                        >
                          {t('pubHub.wb.managePlatAcct', { platform: platformName })}
                        </Button>
                      </div>
                    }
                  />

                  {/* 第 1 步：确认平台与账号状态 */}
                  {parseStep === 'context' && (
                    <Card
                      title={t('pubHub.wb.confirmCardTitle', { icon: meta.icon, platform: platformName })}
                      subtitle={t('pubHub.wb.confirmCardSub')}
                      actions={
                        <Button
                          size="sm"
                          kind="primary"
                          onClick={() => navigate(`/user/accounts/${encodeURIComponent(activePlatform)}`)}
                        >
                          {t('pubHub.wb.goManagedPlat', { platform: platformName })}
                        </Button>
                      }
                    >
                      <Stack gap={12}>
                        <Grid min={240}>
                          <div className="tile" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                            <div className="tile-lb">{t('pubHub.wb.curIdentity')}</div>
                            {activeAccount ? (
                              <Stack gap={6}>
                                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                                  <Badge tone="ok">{t('pubHub.wb.boundOkBadge')}</Badge>
                                  <strong>{activeAccount.label || activeAccount.account_id}</strong>
                                </div>
                                <div className="muted" style={{ fontSize: 12 }}>
                                  {t('pubHub.wb.boundCookieNote')}
                                </div>
                                {accounts.length > 1 && (
                                  <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', marginTop: 2 }}>
                                    <span className="muted" style={{ fontSize: 12 }}>{t('pubHub.wb.quickSwitch')}</span>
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
                                  <Badge tone="info">{t('pubHub.wb.anonApiBadge')}</Badge>
                                  <span style={{ fontSize: 12.5 }}>{t('pubHub.wb.anonNoBindNote')}</span>
                                </div>
                                <div className="muted" style={{ fontSize: 12 }}>
                                  {t('pubHub.wb.anonUpgradeNote', { platform: platformName })}
                                </div>
                              </Stack>
                            )}
                          </div>

                          <div className="tile" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                            <div className="tile-lb">{t('pubHub.wb.enabledCapsTitle', { platform: platformName })}</div>
                            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                              {(meta.capabilities || []).length > 0 ? (
                                (meta.capabilities || []).map((cap) => (
                                  <Badge key={cap} tone="info">
                                    {capabilityLabels[cap] || cap}
                                  </Badge>
                                ))
                              ) : (
                                <Badge tone="info">{t('pubHub.wb.cap.parse')}</Badge>
                              )}
                            </div>
                            <div className="muted hint" style={{ fontSize: 12 }}>
                              {t('pubHub.wb.authMethodsColon')}
                              {(meta.auth_methods || ['cookie'])
                                .map((m) => authMethodLabels[m] || m)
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
                            {t('pubHub.wb.bindCheckAcctBtn', { platform: platformName })}
                          </Button>
                          <Button size="sm" kind="primary" onClick={() => setParseStep('parse')}>
                            {t('pubHub.wb.confirmGoStep2')}
                          </Button>
                        </div>
                      </Stack>
                    </Card>
                  )}

                  {/* 第 2 步：输入链接或 ID 并解析 */}
                  {parseStep === 'parse' && (
                    <Card
                      title={t('pubHub.wb.parseCardTitle', { platform: platformName })}
                      subtitle={
                        activeAccount
                          ? t('pubHub.wb.parseSubAcct', { acct: activeAccount.label || activeAccount.account_id })
                          : t('pubHub.wb.parseSubAnon', { platform: platformName })
                      }
                    >
                      <Stack gap={14}>
                        <form onSubmit={handleParse}>
                          <Stack gap={10}>
                            <Field
                              label={t('pubHub.wb.inputLabel', { platform: platformName })}
                              hint={
                                activePlatform === 'bilibili'
                                  ? t('pubHub.wb.hintBili')
                                  : activePlatform === 'xiaohongshu'
                                    ? t('pubHub.wb.hintXhs')
                                    : t('pubHub.wb.hintGeneric', { platform: platformName })
                              }
                            >
                              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                                <div style={{ flex: '1 1 320px' }}>
                                  <Input
                                    value={target}
                                    onChange={setTarget}
                                    placeholder={placeholderForPlatform(activePlatform, platformName)}
                                    disabled={parseBusy}
                                  />
                                </div>
                                <Button
                                  type="submit"
                                  kind="primary"
                                  busy={parseBusy}
                                  disabled={!target.trim()}
                                >
                                  {t('pubHub.wb.startParse')}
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
                                    {t('pubHub.wb.clear')}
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
                                <span>{t('pubHub.wb.saveToLibCheck')}</span>
                              </label>
                              <span className="muted hint">
                                {t('pubHub.wb.ssrfEnabled')}
                              </span>
                            </div>
                          </Stack>
                        </form>

                        {/* 支持格式快捷提示 */}
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap', fontSize: 12 }}>
                          <span className="muted">{t('pubHub.wb.supportedFormats')}</span>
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
                              {t('pubHub.wb.recentHistory')}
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
                              {t('pubHub.wb.recentlyParsed')}<strong>{parsed.title || parsed.itemId || t('pubHub.wb.targetContent')}</strong>
                            </span>
                            <Button size="sm" kind="primary" onClick={() => setParseStep('result')}>
                              {t('pubHub.wb.viewStep3')}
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
                          <span>{t('pubHub.wb.warnNoParsed')}</span>
                          <Button size="sm" kind="primary" onClick={() => setParseStep('parse')}>
                            {t('pubHub.wb.goStep2Parse')}
                          </Button>
                        </div>
                      ) : (
                        <Card
                          title={t('pubHub.wb.resultCardTitle', { platform: platformName })}
                          subtitle={
                            parsed.savedToLibrary
                              ? t('pubHub.wb.savedLibSub', { id: parsed.libraryId ? ` (#${parsed.libraryId})` : '' })
                              : t('pubHub.wb.unsavedLibSub')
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
                                  {t('pubHub.wb.saveToLibBtn')}
                                </Button>
                              )}
                              <Button size="sm" kind="ghost" onClick={() => setParseStep('parse')}>
                                {t('pubHub.wb.parseOtherBtn')}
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
                              {parsed.cover && (() => {
                                const safeCover = safeExternalUrl(parsed.cover)
                                const coverImg = (
                                  <img
                                    src={safeCover || parsed.cover}
                                    alt={parsed.title || t('pubHub.wb.coverAlt')}
                                    referrerPolicy="no-referrer"
                                    style={{
                                      width: '100%',
                                      height: 132,
                                      objectFit: 'cover',
                                      display: 'block',
                                    }}
                                  />
                                )
                                const wrapStyle = {
                                  flexShrink: 0,
                                  width: 200,
                                  maxWidth: '100%',
                                  borderRadius: 10,
                                  overflow: 'hidden',
                                  border: '1px solid var(--line)',
                                  background: 'var(--bg3)',
                                  display: 'block',
                                } as const
                                return safeCover ? (
                                  <a
                                    href={safeCover}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    title={t('pubHub.wb.clickOrigImg')}
                                    style={wrapStyle}
                                  >
                                    {coverImg}
                                  </a>
                                ) : (
                                  <div style={wrapStyle}>{coverImg}</div>
                                )
                              })()}

                              <div style={{ flex: '1 1 280px', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 8 }}>
                                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                                  <Badge tone="info">
                                    {meta.icon} {contentTypeLabels[parsed.contentType] || parsed.contentType}
                                  </Badge>
                                  {parsed.isLive === true && <Badge tone="ok">{t('pubHub.wb.liveOn')}</Badge>}
                                  {parsed.isLive === false && <Badge tone="neutral">{t('pubHub.wb.liveOff')}</Badge>}
                                  {parsed.categoryLabel && <Badge tone="neutral">{parsed.categoryLabel}</Badge>}
                                  {parsed.durationS !== null && parsed.durationS > 0 && (
                                    <Badge tone="neutral">{t('pubHub.wb.durationBadge', { dur: formatDuration(parsed.durationS) })}</Badge>
                                  )}
                                  {parsed.savedToLibrary && (
                                    <Badge tone="ok">
                                      {t('pubHub.wb.savedBadge', { id: parsed.libraryId ? ` #${parsed.libraryId}` : '' })}
                                    </Badge>
                                  )}
                                </div>

                                <h3 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: 'var(--fg)', lineHeight: 1.4 }}>
                                  {parsed.title || t('pubHub.wb.untitledContent')}
                                </h3>

                                {/* 作者信息 */}
                                {(parsed.author.name || parsed.author.uid) && (
                                  <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 12.5 }}>
                                    {parsed.author.avatar && (
                                      <img
                                        src={parsed.author.avatar}
                                        alt={parsed.author.name || t('pubHub.wb.authorAvatar')}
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
                                      <span className="muted">{t('pubHub.wb.publishedAt', { time: fmtTime(parsed.createdAt) })}</span>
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
                                      {t('pubHub.wb.contentIdColon')}<Mono>{parsed.itemId}</Mono>
                                    </span>
                                  )}
                                  {parsed.itemId && <CopyButton text={parsed.itemId} label={t('pubHub.wb.copyId')} />}
                                  {parsed.title && <CopyButton text={parsed.title} label={t('pubHub.wb.copyTitle')} />}
                                  {parsed.url && <CopyButton text={parsed.url} label={t('pubHub.wb.copyUrl')} />}
                                  {safeExternalUrl(parsed.url) && (
                                    <a
                                      href={safeExternalUrl(parsed.url)}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                      className="btn btn-default btn-sm"
                                    >
                                      {t('pubHub.wb.openOrigUrl')}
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
                                  {t('pubHub.wb.imgGalleryTitle', { n: parsed.images.length })}
                                </div>
                                <div
                                  style={{
                                    display: 'grid',
                                    gridTemplateColumns: 'repeat(auto-fill, minmax(120px, 1fr))',
                                    gap: 8,
                                  }}
                                >
                                  {parsed.images.map((imgUrl, idx) => {
                                    const safeImg = safeExternalUrl(imgUrl)
                                    const tileStyle = {
                                      display: 'block',
                                      borderRadius: 8,
                                      overflow: 'hidden',
                                      border: '1px solid var(--line)',
                                      background: 'var(--bg3)',
                                    } as const
                                    const imgEl = (
                                      <img
                                        src={safeImg || imgUrl}
                                        alt={t('pubHub.wb.imgNAlt', { n: idx + 1 })}
                                        referrerPolicy="no-referrer"
                                        style={{
                                          width: '100%',
                                          height: 110,
                                          objectFit: 'cover',
                                          display: 'block',
                                        }}
                                      />
                                    )
                                    return safeImg ? (
                                      <a
                                        key={`${imgUrl}-${idx}`}
                                        href={safeImg}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        title={t('pubHub.wb.viewOrigImgN', { n: idx + 1 })}
                                        style={tileStyle}
                                      >
                                        {imgEl}
                                      </a>
                                    ) : (
                                      <div key={`${imgUrl}-${idx}`} style={tileStyle}>
                                        {imgEl}
                                      </div>
                                    )
                                  })}
                                </div>
                              </div>
                            )}

                            {/* 原始响应折叠查看 */}
                            <details style={{ fontSize: 12 }}>
                              <summary style={{ cursor: 'pointer', color: 'var(--fg3)' }}>{t('pubHub.wb.viewRawJson')}</summary>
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
                          {t('pubHub.wb.parseNextBtn')}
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
