import { useState, useEffect, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { usePageActive } from '../app/PageActivityContext'
import { useAuth } from '../AuthContext'
import { platformDisplayDesc, platformDisplayName, usePlatform } from '../PlatformContext'
import { usePermissions } from '../hooks/usePermissions'
import { useViewMode } from '../hooks/useViewMode'
import { openCommandPalette } from '../components/CommandPalette'
import { t , useLang } from '../i18n'
import { localizeVipBadge } from '../lib/vipI18n'
import type { Json } from '../types'
import PageSettings from '../components/settings/PageSettings'
import {
  Async,
  Badge,
  Button,
  Card,

  Grid,
  Page,
  Stack,
  StatRow,
  StatTile,

  Tabs,
  fmtNum,
} from '../components/ui'
import type { Tone } from '../components/ui'
import { roomStat } from '../components/RoomTable'
import type { CollectorRoom } from '../components/RoomTable'
import DashboardPlugins from '../components/DashboardPlugins'
import DemoSandboxBanner from '../components/DemoSandboxBanner'
import InsightsCalendarPanel from '../components/InsightsCalendarPanel'
import ManifestCompilerCard from '../components/ManifestCompilerCard'
import { HelpTipPopover } from '../components/HelpTip'
import { RadarIcon, PhoneBotIcon } from '../components/Icons'

// 后端真实形状, 与 types.ts 里的旧假设不一致 (见报告)。
interface CollectorStatusResp {
  bound?: boolean
  active_rooms?: number
  max_rooms?: number
  poll_interval_s?: number
  chat_window_s?: number
  gift_catalog_cached?: boolean
  rooms?: CollectorRoom[]
}

interface FeatureItem {
  id?: string
  name?: string
  category?: string
  desc?: string
  backend?: string
  status?: string
  status_label?: string
  needs?: string[]
}

interface FeaturesResp {
  categories?: { key?: string; name?: string; features?: FeatureItem[] }[]
  summary?: { total?: number; ready?: number; probe?: number; blocked?: number; derived?: number }
}

interface AlerterStatus {
  active?: boolean
  sent?: number
  suppressed?: number
  errors?: number
  webhook?: boolean
  cooldown_keys?: number
  recent?: Json[]
}

interface AiStatsResp {
  stats?: { runs?: number; ok?: number; failed?: number; cache_hit?: number; injection_flagged?: number }
}

interface XhsOverviewResp {
  ok?: boolean
  account_count?: number
  ideas_count?: number
  ideas_new_count?: number
  publish_count?: number
  publish_ok_count?: number
  image_service_count?: number
  default_image_service?: string
}

interface OverviewSummary {
  accounts_total?: number
  accounts_enabled?: number
  publish_jobs_total?: number
  publish_jobs_active?: number
  publish_jobs_scheduled?: number
  publish_jobs_published?: number
  publish_jobs_failed?: number
  pending_handoffs_total?: number
  upcoming_preflight_total?: number
  recent_tasks_total?: number
}

interface OverviewResp {
  ok?: boolean
  platform?: string
  platform_label?: string
  summary?: OverviewSummary
  platforms?: Record<string, OverviewSummary & { platform?: string; label?: string }>
}



// 页签只展示三类: 派生项归入「可用」, 不单开一个只有几行的页签。
const CAP_TABS = ['ready', 'probe', 'blocked'] as const
const STATUS_LABEL: Record<string, string> = {
  ready: 'dash.caps.ready',
  probe: 'dash.caps.probe',
  blocked: 'dash.caps.blocked',
  derived: 'dash.caps.derived',
}
const STATUS_TONE: Record<string, Tone> = {
  ready: 'ok',
  probe: 'warn',
  blocked: 'bad',
  derived: 'info',
}
const FEATURE_TITLE_OVERRIDES: Record<string, string> = {
  live_online_count: 'dash2.feat.live_online_count',
  live_audience_rank: 'dash2.feat.live_audience_rank',
}

export default function Dashboard() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  const [lang] = useLang()
  const { activeAccountId: accountId, allAccounts } = useAccount()
  const pageActive = usePageActive()
  const { platforms, activePlatform, activePlatformMeta, setActivePlatform } = usePlatform()
  const scope = accountId ? { account_id: accountId } : undefined
  const nav = useNavigate()
  const { user, refreshUser } = useAuth()
  const { tier, isAdmin, can } = usePermissions()
  const { previewAsUser } = useViewMode()
  const isOpsView = isAdmin && !previewAsUser
  const isLoggedIn = Boolean(user)
  const isAllPlatforms = activePlatform === 'all'
  const isDouyin = activePlatform === 'douyin'
  const isXhs = activePlatform === 'xiaohongshu'
  const activePlatformLabel = platformDisplayName(activePlatformMeta) || activePlatform
  const activePlatformDescription = platformDisplayDesc(activePlatformMeta)
  const isDouyinScope = isAllPlatforms || isDouyin
  const isUnlimited = user?.quota_daily_limit === -1 || isAdmin
  const limit = user?.quota_daily_limit ?? 20
  const used = user?.quota_daily_used ?? 0
  const quotaPercent = isUnlimited ? 100 : Math.min(100, Math.round((used / Math.max(1, limit)) * 100))

  const [capTab, setCapTab] = useState<string>('ready')
  const [compilerOpen, setCompilerOpen] = useState(false)
  const [compilerMounted, setCompilerMounted] = useState(false)

  useEffect(() => {
    void refreshUser()
  }, [refreshUser])

  const status = useQuery(
    () => api.get<CollectorStatusResp>('/api/collector/status', scope),
    [user?.id, accountId],
    { intervalMs: 8000, enabled: isLoggedIn && isDouyinScope },
  )
  const alerts = useQuery(() => api.get<AlerterStatus>('/api/alerts/status', scope), [user?.id, accountId], {
    intervalMs: 8000,
    enabled: isLoggedIn && isDouyinScope,
  })

  const feats = useQuery(() => api.get<FeaturesResp>('/api/features'), [user?.id], {
    intervalMs: 30000,
    enabled: isLoggedIn && isOpsView && isDouyinScope,
  })
  const [featsRetried, setFeatsRetried] = useState(false)
  const [featsRetrying, setFeatsRetrying] = useState(false)

  useEffect(() => {
    setFeatsRetried(false)
    setFeatsRetrying(false)
  }, [user?.id])

  useEffect(() => {
    if (feats.data) {
      setFeatsRetried(false)
      setFeatsRetrying(false)
      return
    }
    if (feats.error && !featsRetried && isLoggedIn && isOpsView && isDouyinScope) {
      setFeatsRetried(true)
      setFeatsRetrying(true)
      const timer = window.setTimeout(() => {
        setFeatsRetrying(false)
        feats.reload()
      }, 800)
      return () => window.clearTimeout(timer)
    }
  }, [feats.data, feats.error, featsRetried, feats.reload, isLoggedIn, isOpsView, isDouyinScope])

  const featsPending =
    feats.loading ||
    featsRetrying ||
    (Boolean(feats.error) && !featsRetried && isLoggedIn && isOpsView && isDouyinScope)
  const featsVisibleError = featsPending ? null : feats.error

  const ai = useQuery(() => api.get<AiStatsResp>('/api/ai/stats', scope), [user?.id, accountId], {
    intervalMs: 15000,
    enabled: isLoggedIn && isDouyinScope,
  })
  const xhsOverview = useQuery(
    () => api.get<XhsOverviewResp>('/api/platforms/xiaohongshu/overview'),
    [user?.id, activePlatform],
    { intervalMs: 15000, enabled: isLoggedIn && isXhs },
  )
  const overview = useQuery(
    () => api.get<OverviewResp>('/api/overview', { platform: activePlatform }),
    [user?.id, activePlatform],
    { intervalMs: 15000, enabled: isLoggedIn && pageActive },
  )
  const ovSummary = overview.data?.summary
  const scopedAccountCount = useMemo(
    () =>
      isAllPlatforms
        ? allAccounts.length
        : allAccounts.filter((a) => String(a.platform || 'douyin').toLowerCase() === activePlatform).length,
    [isAllPlatforms, allAccounts, activePlatform],
  )


  const rooms = status.data?.rooms ?? []
  const totalDanmaku = rooms.reduce((a, r) => a + roomStat(r, 'danmaku'), 0)
  const totalGifts = rooms.reduce((a, r) => a + roomStat(r, 'gifts'), 0)
  const sum = feats.data?.summary
  const readyPct = sum?.total ? Math.round(((sum.ready ?? 0) / sum.total) * 100) : null

  const flatFeatures = useMemo(() => {
    const raw = (feats.data?.categories ?? []).flatMap((c) => c.features ?? [])
    const seen = new Set<string>()
    const unique: FeatureItem[] = []
    for (const f of raw) {
      const dedupKey = f.id ? `id:${f.id}` : `nd:${f.name ?? ''}::${f.desc ?? ''}`
      if (seen.has(dedupKey)) continue
      seen.add(dedupKey)
      const overriddenName = f.id && FEATURE_TITLE_OVERRIDES[f.id] ? t(FEATURE_TITLE_OVERRIDES[f.id]) : f.name
      unique.push(overriddenName !== f.name ? { ...f, name: overriddenName } : f)
    }
    const nameCounts = new Map<string, number>()
    for (const f of unique) {
      const n = (f.name ?? '').trim()
      if (n) nameCounts.set(n, (nameCounts.get(n) ?? 0) + 1)
    }
    return unique.map((f) => {
      const n = (f.name ?? '').trim()
      if (n && (nameCounts.get(n) ?? 0) > 1 && f.id) {
        return { ...f, name: `${n} (${f.id})` }
      }
      return f
    })
  }, [feats.data, lang])

  const recentCount = alerts.data?.recent?.length ?? 0

  const countByStatus: Record<string, number> = {}
  for (const t of CAP_TABS) {
    countByStatus[t] = flatFeatures.filter(
      (f) => String(f.status ?? '') === t || (t === 'ready' && String(f.status ?? '') === 'derived'),
    ).length
  }

  // 智能行动建议：严格按当前平台上下文动态生成下一步最核心动作（严禁泄露无关平台信息）
  const smartActions = useMemo(() => {
    if (!isLoggedIn) return []
    const list: Array<{
      id: string
      title: string
      desc: string
      cta: string
      to: string
      priority?: boolean
      badge?: string
    }> = []

    const scopedAccountCount = isAllPlatforms
      ? allAccounts.length
      : allAccounts.filter((a) => String(a.platform || 'douyin').toLowerCase() === activePlatform).length

    if (scopedAccountCount === 0) {
      const targetName = isAllPlatforms ? t('dash2.act.first_platform') : (activePlatformLabel)
      list.push({
        id: 'bind-account',
        title: t('dash2.act.bind_title', { name: targetName }),
        desc: t('dash2.act.bind_desc'),
        cta: t('dash2.act.bind_cta'),
        to: isAllPlatforms ? '/user/accounts' : `/user/accounts/${activePlatform}`,
        priority: true,
        badge: t('dash2.act.badge_priority'),
      })
    }

    if (!isUnlimited && quotaPercent >= 85) {
      list.push({
        id: 'quota-low',
        title: t('dash2.act.quota_title', { pct: quotaPercent }),
        desc: t('dash2.act.quota_desc', { used, limit }),
        cta: t('dash2.act.quota_cta'),
        to: '/user/vip',
        priority: true,
        badge: t('dash2.act.badge_quota'),
      })
    }

    if (isXhs) {
      list.push(
        {
          id: 'xhs-publish',
          title: t('dash2.act.xhs_pub_title'),
          desc: t('dash2.act.xhs_pub_desc'),
          cta: t('dash2.act.xhs_pub_cta'),
          to: '/platform-hub?tab=editor',
          badge: t('dash2.act.badge_hot'),
        },
        {
          id: 'xhs-discover',
          title: t('dash2.act.xhs_disc_title'),
          desc: t('dash2.act.xhs_disc_desc'),
          cta: t('dash2.act.xhs_disc_cta'),
          to: '/platform-hub?tab=discover',
        },
      )
    } else if (isDouyinScope) {
      list.push(
        {
          id: 'dy-publish',
          title: t('dash2.act.dy_pub_title'),
          desc: t('dash2.act.dy_pub_desc'),
          cta: t('dash2.act.dy_pub_cta'),
          to: '/content?tab=publish',
          badge: t('dash2.act.badge_hot'),
        },
        {
          id: 'dy-parse',
          title: t('dash2.act.dy_parse_title'),
          desc: t('dash2.act.dy_parse_desc'),
          cta: t('dash2.act.dy_parse_cta'),
          to: '/content?tab=parse',
        },
      )
      if (can('live_monitor') && (status.data?.active_rooms ?? 0) === 0 && list.length < 3) {
        list.push({
          id: 'dy-live',
          title: t('dash2.act.dy_live_title'),
          desc: t('dash2.act.dy_live_desc'),
          cta: t('dash2.act.dy_live_cta'),
          to: '/live',
        })
      }
    } else if (activePlatformMeta) {
      list.push(
        {
          id: 'sub-hub',
          title: t('dash2.act.sub_hub_title', { name: activePlatformLabel }),
          desc: activePlatformDescription || t('dash2.act.sub_hub_desc', { name: activePlatformLabel }),
          cta: t('dash2.act.sub_hub_cta'),
          to: '/platform-hub',
          badge: t('dash2.act.badge_dedicated'),
        },
        {
          id: 'sub-plugins',
          title: t('dash2.act.sub_plugins_title', { name: activePlatformLabel }),
          desc: t('dash2.act.sub_plugins_desc'),
          cta: t('dash2.act.sub_plugins_cta'),
          to: '/plugins',
        },
      )
    }

    return list.slice(0, 3)
  }, [
    isLoggedIn,
    isAllPlatforms,
    allAccounts,
    activePlatform,
    activePlatformMeta,
    activePlatformLabel,
    activePlatformDescription,
    isUnlimited,
    quotaPercent,
    used,
    limit,
    isXhs,
    isDouyinScope,
    can,
    status.data?.active_rooms,
    lang,
  ])

  const pageTitle = isAllPlatforms
    ? t('dash.title')
    : `${activePlatformMeta?.icon || ''} ${t('dash2.title.platform', { name: activePlatformLabel })}`.trim()

  const pageDesc = isAllPlatforms
    ? t('dash2.desc.all')
    : isDouyin
      ? t('dash.desc')
      : isXhs
        ? t('dash2.desc.xhs')
        : activePlatformDescription || t('dash2.desc.platform_fallback', { name: activePlatformLabel })

  return (
    <>
      <Page
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span>{pageTitle}</span>
            <HelpTipPopover
              size="md"
              title={isAllPlatforms ? t('dash2.help.all') : t('dash2.help.platform', { name: activePlatformLabel })}
              content={pageDesc}
            />
          </span>
        }
        actions={
          isLoggedIn ? (
            <div className="hstack" style={{ gap: 8 }}>
              {isDouyinScope && can('live_monitor') && (
                <Button size="sm" kind="default" onClick={() => nav('/rooms')}>
                  {t('nav.rooms')}
                </Button>
              )}
              {isDouyinScope && <PageSettings prefixes={['scheduler.', 'retention.']} buttonKind="default" />}
              {!isDouyinScope && (
                <Button size="sm" kind="primary" onClick={() => nav('/platform-hub')}>
                  {t('dash2.action.enter_hub', { name: activePlatformLabel })}
                </Button>
              )}
            </div>
          ) : undefined
        }
      >
        <Stack>
        {/* 游客模式专属欢迎提示横幅 */}
        {!user && (
          <div style={{
            background: 'linear-gradient(135deg, rgba(99, 102, 241, 0.08), rgba(168, 85, 247, 0.08))',
            border: '1px solid rgba(99, 102, 241, 0.25)',
            borderRadius: 8,
            padding: '16px 20px',
            marginBottom: 12
          }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 14 }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: 15, color: 'var(--fg)', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span>{t('dash2.guest.welcome')}</span>
                  <Badge tone="info">{t('dash2.guest.badge')}</Badge>
                  <HelpTipPopover
                    size="sm"
                    title={t('dash2.guest.help_title')}
                    content={t('dash2.guest.help_content')}
                  />
                </div>
              </div>
              <div style={{ display: 'flex', gap: 10 }}>
                <Button kind="primary" onClick={() => nav('/content')}>
                  {t('dash2.guest.parse_btn')}
                </Button>
                <Button onClick={() => nav('/login')}>
                  {t('dash2.guest.login_btn')}
                </Button>
              </div>
            </div>
          </div>
        )}

        {/* 创作者工作台：当前会员组、配额使用情况与总量动态大屏（仅登录后展示） */}
        {isLoggedIn && (
        <>
        <div
          className="card"
          style={{
            padding: '16px 22px',
            background: 'var(--bg2)',
            borderRadius: 14,
            border: '1px solid var(--line-strong, var(--line))',
            boxShadow: 'var(--shadow-card)',
            display: 'flex',
            flexDirection: 'row',
            alignItems: 'center',
            minHeight: 'auto',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 16,
          }}
        >
          {/* 左侧：会员组身份与等级 */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 14 }}>
            <div
              style={{
                width: 44,
                height: 44,
                borderRadius: 12,
                background: isAdmin
                  ? 'linear-gradient(135deg, #8b5cf6, #6366f1)'
                  : (tier >= 2
                  ? 'linear-gradient(135deg, #f59e0b, #d97706)'
                  : 'linear-gradient(135deg, #3b82f6, #2563eb)'),
                color: '#fff',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                fontSize: 20,
                boxShadow: '0 2px 8px rgba(0,0,0,0.15)',
              }}
            >
              {isAdmin ? '👑' : (tier >= 2 ? '💎' : (tier === 1 ? '⭐' : '🌱'))}
            </div>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span style={{ fontSize: 16, fontWeight: 800, color: 'var(--fg)' }}>
                  {isAdmin ? t('dash2.vip.admin_role') : localizeVipBadge(tier, user?.vip_badge, isAdmin)}
                </span>
                <span
                  style={{
                    fontSize: 11,
                    padding: '2px 8px',
                    borderRadius: 12,
                    fontWeight: 700,
                    background: isAdmin
                      ? 'rgba(139, 92, 246, 0.15)'
                      : (tier >= 2
                      ? 'rgba(245, 158, 11, 0.15)'
                      : 'rgba(59, 130, 246, 0.15)'),
                    color: isAdmin ? '#8b5cf6' : (tier >= 2 ? '#d97706' : '#2563eb'),
                  }}
                >
                  {isAdmin ? t('dash2.vip.unlimited_priv') : (user?.days_left ? t('dash2.vip.days_left', { days: user.days_left }) : t('dash2.vip.permanent_trial'))}
                </span>
              </div>
              <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 3 }}>
                {t('dash2.vip.tenant_account')} <strong>{user?.username}</strong> · {t('dash2.vip.concurrency')} <strong>{isAdmin ? t('dash2.vip.unlimited') : t('dash2.vip.channels', { n: user?.max_concurrency ?? 1 })}</strong>
              </div>
            </div>
          </div>

          {/* 中间：解析配额使用情况与总量（带平滑进度条） */}
          <div style={isUnlimited ? { flex: '0 1 auto', minWidth: 220 } : { flex: '1 1 260px', maxWidth: 380 }}>
            <div
              style={{
                display: 'flex',
                justifyContent: isUnlimited ? 'flex-start' : 'space-between',
                alignItems: 'center',
                gap: 10,
                fontSize: 12,
                marginBottom: isUnlimited ? 4 : 6,
              }}
            >
              <span style={{ color: 'var(--fg2)', fontWeight: 600 }}>{t('dash2.vip.quota_label')}</span>
              <strong style={{ color: isUnlimited ? '#10b981' : (quotaPercent >= 90 ? '#ef4444' : '#3b82f6'), fontSize: 13.5 }}>
                {isUnlimited ? t('dash2.vip.quota_unlimited') : t('dash2.vip.quota_used', { used, limit })}
                {!isUnlimited && <span style={{ fontSize: 11, color: 'var(--fg3)', marginLeft: 6 }}>({quotaPercent}%)</span>}
              </strong>
            </div>
            {!isUnlimited ? (
              <div style={{ width: '100%', height: 6, borderRadius: 3, background: 'var(--line)', overflow: 'hidden' }}>
                <div
                  style={{
                    width: `${quotaPercent}%`,
                    height: '100%',
                    background: quotaPercent >= 90 ? '#ef4444' : 'linear-gradient(90deg, #3b82f6, #60a5fa)',
                    transition: 'width 0.4s ease',
                  }}
                />
              </div>
            ) : (
              <div style={{ fontSize: 11.5, color: '#10b981' }}>{t('dash2.vip.quota_unlimited_hint')}</div>
            )}
          </div>

          {/* 右侧：托管账号使用情况与快捷操作 */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 14 }}>
            <div style={{ textAlign: 'right' }}>
              <div style={{ fontSize: 11, color: 'var(--fg3)' }}>{t('dash2.vip.managed_accounts')}</div>
              <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)' }}>
                {isAdmin ? t('dash2.vip.unlimited') : t('dash2.vip.max_accounts', { n: user?.max_accounts ?? 1 })}
              </div>
            </div>
            <Button size="sm" kind="primary" onClick={() => nav('/user/vip')}>
              {isAdmin ? t('dash2.vip.admin_cfg_btn') : t('dash2.vip.upgrade_btn')}
            </Button>
          </div>
        </div>

        {/* 零账号隔离演示沙箱入口（严格按当前平台隔离，无账号或演示态显示） */}
        <DemoSandboxBanner
          activePlatform={activePlatform}
          platformName={activePlatformLabel}
          scopedAccountCount={scopedAccountCount}
          onSandboxChanged={() => overview.reload()}
        />

        {/* 统一单接口 L1 运行总览（GET /api/overview?platform=，隐藏态自动冻结轮询） */}
        <Card
          title={
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <span>
                {isAllPlatforms
                  ? t('dash2.l1.title_all')
                  : t('dash2.l1.title_plat', { name: activePlatformLabel })}
              </span>
              <Badge tone="info">{isAllPlatforms
                ? overview.data?.platform_label || t('dash2.l1.badge_all')
                : platformDisplayName({ platform_id: overview.data?.platform || activePlatform, name: overview.data?.platform_label || activePlatformMeta?.name }) || activePlatformLabel}</Badge>
            </span>
          }
          actions={
            <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
              <Button
                size="sm"
                kind={compilerOpen ? 'default' : 'primary'}
                onClick={() => {
                  setCompilerMounted(true)
                  setCompilerOpen((v) => !v)
                }}
              >
                {compilerOpen ? t('dash2.l1.compiler_close') : isAllPlatforms ? t('dash2.l1.compiler_all') : t('dash2.l1.compiler_single')}
              </Button>
              <Button size="sm" kind="ghost" onClick={() => overview.reload()} busy={overview.loading}>
                {t('dash2.l1.refresh')}
              </Button>
            </div>
          }
        >
          <div className="grid equal-4 dense" style={{ gap: 10 }}>
            <StatTile
              label={isAllPlatforms ? t('dash2.l1.acct_all') : t('dash2.l1.acct_plat', { name: activePlatformLabel })}
              value={`${fmtNum(ovSummary?.accounts_enabled ?? 0)} / ${fmtNum(ovSummary?.accounts_total ?? scopedAccountCount)}`}
              hint={isAllPlatforms ? t('dash2.l1.acct_hint_all') : t('dash2.l1.acct_hint_plat')}
            />
            <StatTile
              label={t('dash2.l1.jobs_label')}
              value={fmtNum(ovSummary?.publish_jobs_total ?? 0)}
              hint={t('dash2.l1.jobs_hint', {
                active: ovSummary?.publish_jobs_active ?? 0,
                sched: ovSummary?.publish_jobs_scheduled ?? 0,
                pub: ovSummary?.publish_jobs_published ?? 0,
                fail: ovSummary?.publish_jobs_failed ?? 0,
              })}
            />
            <StatTile
              label={t('dash2.l1.handoffs_label')}
              value={fmtNum(ovSummary?.pending_handoffs_total ?? 0)}
              hint={ovSummary?.pending_handoffs_total ? t('dash2.l1.handoffs_hint_some') : t('dash2.l1.handoffs_hint_none')}
            />
            <StatTile
              label={t('dash2.l1.preflight_label')}
              value={fmtNum(ovSummary?.upcoming_preflight_total ?? 0)}
              hint={ovSummary?.upcoming_preflight_total ? t('dash2.l1.preflight_hint_some') : t('dash2.l1.preflight_hint_none')}
            />
          </div>
        </Card>

        {compilerMounted && (
          <div style={{ display: compilerOpen ? 'block' : 'none' }}>
            <ManifestCompilerCard
              activePlatform={activePlatform}
              platformName={activePlatformLabel}
              onQueued={() => overview.reload()}
            />
          </div>
        )}

        {/* 智能行动清单：根据当前平台与账号健康度，主动规划下一步最核心动作 */}
        {smartActions.length > 0 && (
          <section className="smart-action-card" aria-label={t('dash2.smart.title')}>
            <div className="smart-action-head">
              <div className="smart-action-title">
                <span aria-hidden="true">🧭</span>
                <span>{t('dash2.smart.title')}</span>
                <Badge tone="info">
                  {isAllPlatforms ? t('dash2.smart.badge_all') : t('dash2.smart.badge_plat', { name: activePlatformLabel })}
                </Badge>
                <HelpTipPopover
                  size="sm"
                  title={t('dash2.smart.help_title')}
                  content={t('dash2.smart.help_content')}
                />
              </div>
              <Button size="sm" kind="ghost" onClick={() => openCommandPalette()}>
                {t('dash2.smart.cmdk')}
              </Button>
            </div>
            <div className="smart-action-grid">
              {smartActions.map((act) => (
                <div
                  key={act.id}
                  className={`smart-action-item${act.priority ? ' is-priority' : ''}`}
                >
                  <div className="smart-action-item-top">
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                      <span className="smart-action-item-name">{act.title}</span>
                      <HelpTipPopover size="sm" title={act.title} content={act.desc} />
                    </span>
                    {act.badge && (
                      <Badge tone={act.priority ? 'warn' : 'neutral'}>{act.badge}</Badge>
                    )}
                  </div>
                  <div>
                    <Button
                      size="sm"
                      kind={act.priority ? 'primary' : 'ghost'}
                      onClick={() => nav(act.to)}
                    >
                      {act.cta}
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {/* 智能运营结论 + 21 天分发排期日历（按当前平台严格隔离） */}
        <InsightsCalendarPanel activePlatform={activePlatform} onNavigate={(route) => nav(route)} />

        {/* 多平台聚合矩阵卡片：仅在「全部平台聚合」总览视图展示所有平台，各子平台绝不展示其他平台 */}
        {isAllPlatforms && (
        <Card
          title={
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <span>{t('dash2.matrix.title')}</span>
              <HelpTipPopover
                size="sm"
                title={t('dash2.matrix.help_title')}
                content={t('dash2.matrix.help_content')}
              />
            </span>
          }
          actions={
            <Button size="sm" kind="ghost" onClick={() => nav('/plugins')}>
              {t('dash2.matrix.market_btn')}
            </Button>
          }
        >
          <div
            className="grid equal-5"
            style={{
              gap: 12,
              alignItems: 'stretch',
            }}
          >
            {platforms.map((pl) => (
                <div
                  key={pl.platform_id}
                  onClick={() => {
                    setActivePlatform(pl.platform_id)
                    if (pl.platform_id !== 'douyin') nav('/platform-hub')
                  }}
                  style={{
                    cursor: 'pointer',
                    padding: '12px 14px',
                    borderRadius: 10,
                    border: '1px solid var(--line)',
                    background: 'var(--bg2)',
                    display: 'flex',
                    flexDirection: 'column',
                    height: '100%',
                    boxSizing: 'border-box',
                    gap: 6,
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                    <span style={{ fontWeight: 700, fontSize: 14, color: 'var(--fg)' }}>
                      {pl.icon} {platformDisplayName(pl)}
                    </span>
                    <Badge tone={pl.status === 'active' ? 'ok' : pl.status === 'beta' ? 'info' : 'neutral'}>
                      {pl.status === 'active' ? t('dash2.matrix.status_active') : pl.status === 'beta' ? t('dash2.matrix.status_beta') : t('dash2.matrix.status_planned')}
                    </Badge>
                  </div>
                  <div className="muted hint clamp-2" style={{ fontSize: 12 }}>
                    {platformDisplayDesc(pl)}
                  </div>
                  <div className="hstack" style={{ justifyContent: 'space-between', fontSize: 11.5, marginTop: 'auto', paddingTop: 4 }}>
                    <span className="muted">{t('dash2.matrix.accounts')} <strong>{pl.account_count ?? 0}</strong></span>
                    <span className="muted">{t('dash2.matrix.plugins')} <strong>{pl.market_plugin_count ?? 0}</strong></span>
                  </div>
                </div>
            ))}
          </div>
        </Card>
        )}

        {/* 小红书子平台专属总览 KPI 与快捷工作流入口 */}
        {isXhs && (
          <>
            <div
              className="grid equal-5 dense"
              style={{
                gap: 10,
              }}
            >
              <StatTile
                label={t('dash2.xhs.stat_accounts')}
                value={fmtNum(xhsOverview.data?.account_count ?? activePlatformMeta?.account_count ?? 0)}
                hint={t('dash2.xhs.stat_accounts_hint')}
              />
              <StatTile
                label={t('dash2.xhs.stat_ideas')}
                value={fmtNum(xhsOverview.data?.ideas_count ?? 0)}
                hint={t('dash2.xhs.stat_ideas_hint', { n: xhsOverview.data?.ideas_new_count ?? 0 })}
              />
              <StatTile
                label={t('dash2.xhs.stat_pub')}
                value={fmtNum(xhsOverview.data?.publish_count ?? 0)}
                hint={t('dash2.xhs.stat_pub_hint', { n: xhsOverview.data?.publish_ok_count ?? 0 })}
              />
              <StatTile
                label={t('dash2.xhs.stat_img')}
                value={fmtNum(xhsOverview.data?.image_service_count ?? 0)}
                hint={xhsOverview.data?.default_image_service ? t('dash2.xhs.stat_img_default', { name: xhsOverview.data.default_image_service }) : 'OpenAI / Gemini / SenseNova'}
              />
              <StatTile
                label={t('dash2.xhs.stat_plugins')}
                value={fmtNum(activePlatformMeta?.market_plugin_count ?? 0)}
                hint={t('dash2.xhs.stat_plugins_hint')}
              />
            </div>

            <Card
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span>{t('dash2.xhs.wf_title')}</span>
                  <HelpTipPopover
                    size="sm"
                    title={t('dash2.xhs.wf_help_title')}
                    content={t('dash2.xhs.wf_help_content')}
                  />
                </span>
              }
            >
              <div className="hstack" style={{ flexWrap: 'wrap', gap: 10 }}>
                <Button size="sm" kind="primary" onClick={() => nav('/platform-hub?tab=editor')}>
                  {t('dash2.xhs.btn_editor')}
                </Button>
                <Button size="sm" onClick={() => nav('/platform-hub?tab=ideas')}>
                  {t('dash2.xhs.btn_ideas')}
                </Button>
                <Button size="sm" onClick={() => nav('/platform-hub?tab=discover')}>
                  {t('dash2.xhs.btn_discover')}
                </Button>
                <Button size="sm" onClick={() => nav('/platform-hub?tab=image')}>
                  {t('dash2.xhs.btn_image')}
                </Button>
                <Button size="sm" onClick={() => nav('/user/accounts/xiaohongshu')}>
                  {t('dash2.xhs.btn_accounts')}
                </Button>
                <Button size="sm" onClick={() => nav('/platform-hub?tab=parse')}>
                  {t('dash2.xhs.btn_parse')}
                </Button>
                <Button size="sm" kind="ghost" onClick={() => nav('/plugins')}>
                  {t('dash2.xhs.btn_plugins')}
                </Button>
              </div>
            </Card>
          </>
        )}

        {/* 其他已接入 / Beta 的非抖音子平台（如 B站）：仅展示本平台统计与工作台入口，绝不展示其他平台 */}
        {activePlatformMeta && !isDouyinScope && !isXhs && activePlatformMeta.status !== 'planned' && (
          <>
            <StatRow>
              <StatTile
                label={t('dash2.sub.stat_accounts', { name: activePlatformLabel })}
                value={fmtNum(activePlatformMeta.account_count ?? 0)}
                hint={t('dash2.sub.stat_accounts_hint')}
              />
              <StatTile
                label={t('dash2.sub.stat_plugins')}
                value={fmtNum(activePlatformMeta.market_plugin_count ?? 0)}
                hint={t('dash2.sub.stat_plugins_hint', { n: activePlatformMeta.dedicated_plugin_count ?? 0 })}
              />
              <StatTile
                label={t('dash2.sub.stat_status')}
                value={activePlatformMeta.status === 'active' ? t('dash2.matrix.status_active') : t('dash2.matrix.status_beta')}
                hint={t('dash2.sub.stat_ns', { id: activePlatformMeta.platform_id })}
              />
            </StatRow>
            <Card
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span>{t('dash2.sub.wf_title', { icon: activePlatformMeta.icon, name: activePlatformLabel })}</span>
                  <HelpTipPopover
                    size="sm"
                    title={t('dash2.sub.wf_help_title', { name: activePlatformLabel })}
                    content={platformDisplayDesc(activePlatformMeta) || t('dash2.sub.wf_help_fallback', { name: activePlatformLabel })}
                  />
                </span>
              }
            >
              <div className="hstack" style={{ flexWrap: 'wrap', gap: 8 }}>
                <Button size="sm" kind="primary" onClick={() => nav('/platform-hub')}>
                  {t('dash2.sub.btn_hub', { name: activePlatformLabel })}
                </Button>
                <Button size="sm" onClick={() => nav('/plugins')}>
                  {t('dash2.sub.btn_plugins', { name: activePlatformLabel })}
                </Button>
                <Button size="sm" onClick={() => nav(`/user/accounts/${encodeURIComponent(activePlatformMeta.platform_id)}`)}>
                  {t('dash2.sub.btn_accounts', { name: activePlatformLabel })}
                </Button>
              </div>
            </Card>
          </>
        )}

        {/* 扩展槽子平台：仅展示本平台规划信息与账号/插件入口，绝不显示其他平台 */}
        {activePlatformMeta && !isAllPlatforms && activePlatformMeta.status === 'planned' && (
          <Card
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('dash2.planned.title', { icon: activePlatformMeta.icon, name: activePlatformLabel })}</span>
                <HelpTipPopover
                  size="sm"
                  title={t('dash2.planned.help_title', { name: activePlatformLabel })}
                  items={[
                    t('dash2.planned.help_item1', { id: activePlatformMeta.platform_id }),
                    t('dash2.planned.help_item2', { desc: platformDisplayDesc(activePlatformMeta) || '', name: activePlatformLabel }),
                  ]}
                />
              </span>
            }
          >
            <div className="hstack" style={{ flexWrap: 'wrap', gap: 8 }}>
              <Button size="sm" kind="primary" onClick={() => nav('/platform-hub')}>
                {t('dash2.planned.btn_guide', { name: activePlatformLabel })}
              </Button>
              <Button size="sm" onClick={() => nav('/plugins')}>
                {t('dash2.planned.btn_plugins', { name: activePlatformLabel })}
              </Button>
              <Button size="sm" onClick={() => nav(`/user/accounts/${encodeURIComponent(activePlatformMeta.platform_id)}`)}>
                {t('dash2.planned.btn_accounts', { name: activePlatformLabel })}
              </Button>
            </div>
          </Card>
        )}

        {/* 新增业务工作台快捷入口（仅抖音或全平台聚合视图显示） */}
        {isDouyinScope && (
        <>
        <div
          className="card"
          style={{
            padding: '12px 18px',
            display: 'flex',
            flexDirection: 'row',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 12,
            borderColor: 'color-mix(in srgb, var(--accent) 28%, var(--line))',
            background: 'linear-gradient(135deg, color-mix(in srgb, var(--accent) 6%, var(--bg2)), var(--bg2))',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', minWidth: 0 }}>
            <Badge tone="info">{t('dash2.growth.badge')}</Badge>
            <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--fg)' }}>
              {t('dash2.growth.title')}
            </span>
            <HelpTipPopover
              size="sm"
              title={t('dash2.growth.help_title')}
              content={t('dash2.growth.help_content')}
            />
          </div>
          <div className="hstack" style={{ gap: 8 }}>
            <Button size="sm" kind="primary" onClick={() => nav('/plugins/growth.outbound.suite?tab=radar')}>
              <RadarIcon size={14} />
              <span>{t('dash2.growth.btn_radar')}</span>
            </Button>
            <Button size="sm" onClick={() => nav('/plugins/growth.outbound.suite?tab=outbound')}>
              <PhoneBotIcon size={14} />
              <span>{t('dash2.growth.btn_outbound')}</span>
            </Button>
          </div>
        </div>

        <div className="grid tight dash-kpi-grid">
        <StatTile
          label={t('dash.stat.online_rooms')}
          value={fmtNum(status.data?.active_rooms ?? 0)}
          hint={t('dash2.dy.rooms_hint', {
            max: status.data?.max_rooms ?? '—',
            bound: status.data?.bound ? t('dash2.dy.bound') : t('dash2.dy.unbound'),
          })}
        />
        <StatTile label={t('dash.stat.danmaku')} value={fmtNum(totalDanmaku)} hint={t('dash.stat.rooms_total')} />
        <StatTile label={t('dash.stat.gifts')} value={fmtNum(totalGifts)} hint={t('dash.stat.rooms_total')} />
        <StatTile
          label={t('dash.stat.total_alerts')}
          value={fmtNum(alerts.data?.sent ?? 0)}
          hint={t('dash2.dy.alerts_hint', { sup: alerts.data?.suppressed ?? 0, err: alerts.data?.errors ?? 0 })}
        />
        <StatTile
          label={t('dash.stat.recent_alerts')}
          value={fmtNum(recentCount)}
          hint={t('dash.stat.recent20')}
          delta={null}
        />
        {isOpsView && (
        <StatTile
          label={t('dash.stat.ready_rate')}
          value={readyPct === null ? '—' : `${readyPct}%`}
          hint={
            sum
              ? t('dash2.dy.ready_hint', { ready: sum.ready ?? 0, blocked: sum.blocked ?? 0, probe: sum.probe ?? 0 })
              : featsPending
                ? t('common.loading')
                : featsVisibleError
                  ? t('dash.stat.features_fail')
                  : '—'
          }
        />
        )}
        <StatTile
          label={t('dash.stat.ai_runs')}
          value={fmtNum(ai.data?.stats?.runs ?? 0)}
          hint={
            ai.data?.stats
              ? t('dash2.dy.ai_hint', {
                  ok: ai.data.stats.ok ?? 0,
                  fail: ai.data.stats.failed ?? 0,
                  flagged: ai.data.stats.injection_flagged ?? 0,
                })
              : '—'
          }
        />
        {isOpsView && (
        <StatTile
          label={t('dash.stat.samples')}
          value={fmtNum(rooms.reduce((a, r) => a + roomStat(r, 'samples'), 0))}
          hint={t('dash.stat.samples_hint')}
        />
        )}
          </div>
        </>
        )}


      

      

      {isOpsView && isDouyinScope && (
      <Card
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <span>{t('dash.caps.title')}</span>
            <HelpTipPopover size="sm" title={t('dash2.caps.help_title')} content={t('dash.caps.subtitle')} />
          </span>
        }
        bodyClass="flat"
      >
        <div style={{ padding: '0 var(--pad-x)' }}>
          <Tabs
            tabs={CAP_TABS.map((k) => ({ key: k, label: t(STATUS_LABEL[k]), count: countByStatus[k] }))}
            active={capTab}
            onChange={setCapTab}
          />
        </div>
        <Async
          loading={featsPending}
          error={featsVisibleError}
          data={feats.data}
          onRetry={() => {
            setFeatsRetried(true)
            feats.reload()
          }}
          empty={flatFeatures.length === 0}
          emptyLabel={t('dash.caps.empty')}
        >
          {() => {
            const items = flatFeatures.filter(
              (f) =>
                String(f.status ?? '') === capTab ||
                (capTab === 'ready' && String(f.status ?? '') === 'derived'),
            )
            if (!items.length) {
              return (
                <div className="state muted" style={{ padding: '14px' }}>
                  {t('dash.caps.none')}
                </div>
              )
            }
            const blocked = capTab === 'blocked'
            return (
              <div style={{ padding: 'var(--pad-x)' }}>
                <Grid min={300}>
                  {items.map((f, i) => (
                    <div
                      key={f.id ?? String(i)}
                      className="tile"
                      style={{ display: 'flex', flexDirection: 'column', gap: 4 }}
                    >
                      <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                        <span className="clamp-1" style={{ fontWeight: 500 }} title={f.name ?? f.id ?? ''}>
                          {f.name ?? f.id ?? '—'}
                        </span>
                        <Badge tone={STATUS_TONE[capTab]}>{t(STATUS_LABEL[capTab])}</Badge>
                      </div>
                      {f.desc && <div className="muted hint clamp-2">{f.desc}</div>}
                      {f.needs && f.needs.length > 0 && (
                        <div
                          className="hint clamp-2"
                          style={{ color: blocked ? 'var(--bad)' : 'var(--fg3)' }}
                        >
                          {blocked ? t('dash.caps.blocked_prefix') : ''}
                          {f.needs.join(t('dash2.sep'))}
                        </div>
                      )}
                    </div>
                  ))}
                </Grid>
              </div>
            )
          }}
        </Async>
      </Card>
      )}

          <DashboardPlugins />
        </>
        )}
        </Stack>
      </Page>

    </>
  )
}