import { useState, useEffect } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { usePlatform } from '../PlatformContext'
import { usePermissions } from '../hooks/usePermissions'
import { t , useLang } from '../i18n'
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

export default function Dashboard() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const { activeAccountId: accountId } = useAccount()
  const { platforms, activePlatform, activePlatformMeta, setActivePlatform } = usePlatform()
  const scope = accountId ? { account_id: accountId } : undefined
  const nav = useNavigate()
  const { user, refreshUser } = useAuth()
  const { tier, isAdmin, can } = usePermissions()
  const isLoggedIn = Boolean(user)
  const isAllPlatforms = activePlatform === 'all'
  const isDouyin = activePlatform === 'douyin'
  const isXhs = activePlatform === 'xiaohongshu'
  const isDouyinScope = isAllPlatforms || isDouyin
  const isUnlimited = user?.quota_daily_limit === -1 || isAdmin
  const limit = user?.quota_daily_limit ?? 20
  const used = user?.quota_daily_used ?? 0
  const quotaPercent = isUnlimited ? 100 : Math.min(100, Math.round((used / Math.max(1, limit)) * 100))

  const [capTab, setCapTab] = useState<string>('ready')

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
    enabled: isLoggedIn && isDouyinScope,
  })
  const ai = useQuery(() => api.get<AiStatsResp>('/api/ai/stats', scope), [user?.id, accountId], {
    intervalMs: 15000,
    enabled: isLoggedIn && isDouyinScope,
  })
  const xhsOverview = useQuery(
    () => api.get<XhsOverviewResp>('/api/platforms/xiaohongshu/overview'),
    [user?.id, activePlatform],
    { intervalMs: 15000, enabled: isLoggedIn && isXhs },
  )


  const rooms = status.data?.rooms ?? []
  const totalDanmaku = rooms.reduce((a, r) => a + roomStat(r, 'danmaku'), 0)
  const totalGifts = rooms.reduce((a, r) => a + roomStat(r, 'gifts'), 0)
  const sum = feats.data?.summary
  const readyPct = sum?.total ? Math.round(((sum.ready ?? 0) / sum.total) * 100) : null

  const flatFeatures = (feats.data?.categories ?? []).flatMap((c) => c.features ?? [])

  const recentCount = alerts.data?.recent?.length ?? 0

  const countByStatus: Record<string, number> = {}
  for (const t of CAP_TABS) {
    countByStatus[t] = flatFeatures.filter(
      (f) => String(f.status ?? '') === t || (t === 'ready' && String(f.status ?? '') === 'derived'),
    ).length
  }

  const pageTitle = isAllPlatforms
    ? t('dash.title')
    : `${activePlatformMeta?.icon || ''} ${activePlatformMeta?.name || activePlatform}总览`.trim()

  const pageDesc = isAllPlatforms
    ? '多平台聚合总览 · 统一管理所有已接入平台、租户配额与跨平台插件生态'
    : isDouyin
      ? t('dash.desc')
      : isXhs
        ? '小红书独立总览 · 协议扫码登录、AI 选题与图文成稿、生图服务与定时协议发布'
        : activePlatformMeta?.description || `${activePlatformMeta?.name || activePlatform}独立平台总览`

  return (
    <>
      <Page
        title={pageTitle}
        desc={pageDesc}
        actions={
          isLoggedIn ? (
            <div className="hstack">
              {isDouyinScope && can('live_monitor') && (
                <Button size="sm" onClick={() => nav('/rooms')}>
                  {t('nav.rooms')}
                </Button>
              )}
              {isDouyinScope && <PageSettings prefixes={['scheduler.', 'retention.']} />}
              {!isDouyinScope && (
                <Button size="sm" kind="primary" onClick={() => nav('/platform-hub')}>
                  进入 {activePlatformMeta?.name || activePlatform} 工作台 →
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
                <div style={{ fontWeight: 700, fontSize: 15, color: 'var(--fg)', display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span>👋 欢迎体验控制台（游客体验模式）</span>
                  <Badge tone="info">免登直接解析</Badge>
                </div>
                <div style={{ fontSize: 13, color: 'var(--fg2)', marginTop: 6, lineHeight: 1.5 }}>
                  当前处于访客体验状态，系统基于 IP + UA + 设备指纹综合防刷评定，每日支持免登免费解析去水印视频（管理员可在系统设置自定义每日试用限额）。登录后解锁批量采集、直播监控与全部中台能力。
                </div>
              </div>
              <div style={{ display: 'flex', gap: 10 }}>
                <Button kind="primary" onClick={() => nav('/content')}>
                  立即去视频解析
                </Button>
                <Button onClick={() => nav('/login')}>
                  登录 / 注册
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
                  {isAdmin ? '系统主管理员' : user?.vip_badge || `VIP${tier} 会员`}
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
                  {isAdmin ? '无限制特权' : (user?.days_left ? `剩余 ${user.days_left} 天` : '永久体验')}
                </span>
              </div>
              <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 3 }}>
                租户账号: <strong>{user?.username}</strong> · 采集并发性能: <strong>{user?.max_concurrency ?? 1} 线程</strong>
              </div>
            </div>
          </div>

          {/* 中间：解析配额使用情况与总量（带平滑进度条） */}
          <div style={{ flex: '1 1 300px', maxWidth: 440 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12, marginBottom: 6 }}>
              <span style={{ color: 'var(--fg2)', fontWeight: 600 }}>今日视频/图文解析配额</span>
              <strong style={{ color: isUnlimited ? '#10b981' : (quotaPercent >= 90 ? '#ef4444' : '#3b82f6'), fontSize: 14 }}>
                {isUnlimited ? '无限制 (不限次)' : `${used} / ${limit} 次`}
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
              <div style={{ fontSize: 11, color: '#10b981' }}>✔ 享受无限次高速解析特权，不设日调用上限</div>
            )}
          </div>

          {/* 右侧：托管账号使用情况与快捷操作 */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 14 }}>
            <div style={{ textAlign: 'right' }}>
              <div style={{ fontSize: 11, color: 'var(--fg3)' }}>多平台账号托管</div>
              <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--fg)' }}>
                {isAdmin ? '无限制' : `${user?.max_accounts ?? 1} 个上限`}
              </div>
            </div>
            <button
              type="button"
              onClick={() => nav('/user/vip')}
              className="btn btn-primary"
              style={{ fontSize: 12, padding: '6px 14px', borderRadius: 8, whiteSpace: 'nowrap' }}
            >
              {isAdmin ? '会员配置 →' : '会员权益与升级 →'}
            </button>
          </div>
        </div>

        {/* 多平台聚合矩阵卡片：仅在「全部平台聚合」总览视图展示所有平台，各子平台绝不展示其他平台 */}
        {isAllPlatforms && (
        <Card
          title="多平台聚合中台矩阵"
          subtitle="SaaS 租户/会员/配额/大模型与插件引擎全平台共享；点击任意平台进入该平台的独立工作区"
          actions={
            <Button size="sm" kind="ghost" onClick={() => nav('/plugins')}>
              前往平台插件市场 →
            </Button>
          }
        >
          <Grid min={210}>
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
                    gap: 6,
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                    <span style={{ fontWeight: 700, fontSize: 14, color: 'var(--fg)' }}>
                      {pl.icon} {pl.name}
                    </span>
                    <Badge tone={pl.status === 'active' ? 'ok' : pl.status === 'beta' ? 'info' : 'neutral'}>
                      {pl.status === 'active' ? '已接入' : pl.status === 'beta' ? 'Beta' : '扩展槽就绪'}
                    </Badge>
                  </div>
                  <div className="muted hint clamp-2" style={{ fontSize: 12 }}>
                    {pl.description}
                  </div>
                  <div className="hstack" style={{ justifyContent: 'space-between', fontSize: 11.5, marginTop: 2 }}>
                    <span className="muted">托管账号: <strong>{pl.account_count ?? 0}</strong></span>
                    <span className="muted">可用插件: <strong>{pl.market_plugin_count ?? 0}</strong></span>
                  </div>
                </div>
            ))}
          </Grid>
        </Card>
        )}

        {/* 小红书子平台专属总览 KPI 与快捷工作流入口 */}
        {isXhs && (
          <>
            <StatRow>
              <StatTile
                label="小红书托管账号"
                value={fmtNum(xhsOverview.data?.account_count ?? activePlatformMeta?.account_count ?? 0)}
                hint="支持协议扫码与 Cookie 托管"
              />
              <StatTile
                label="AI 选题思路库"
                value={fmtNum(xhsOverview.data?.ideas_count ?? 0)}
                hint={`待采用新思路 ${xhsOverview.data?.ideas_new_count ?? 0} 条`}
              />
              <StatTile
                label="协议发布累计"
                value={fmtNum(xhsOverview.data?.publish_count ?? 0)}
                hint={`发布成功 ${xhsOverview.data?.publish_ok_count ?? 0} 篇`}
              />
              <StatTile
                label="已配生图服务"
                value={fmtNum(xhsOverview.data?.image_service_count ?? 0)}
                hint={xhsOverview.data?.default_image_service ? `默认：${xhsOverview.data.default_image_service}` : '支持 OpenAI / Gemini / SenseNova'}
              />
              <StatTile
                label="小红书可用插件"
                value={fmtNum(activePlatformMeta?.market_plugin_count ?? 0)}
                hint="含小红书专属 + 全平台通用插件"
              />
            </StatRow>

            <Card
              title="📕 小红书创作与协议发布工作流"
              subtitle="所有数据按当前租户严格隔离，直达笔记版式、AI 选题、生图服务与 XYS_ 协议扫码登录"
            >
              <div className="hstack" style={{ flexWrap: 'wrap', gap: 10 }}>
                <Button size="sm" kind="primary" onClick={() => nav('/platform-hub?tab=editor')}>
                  ✍️ 笔记版式与协议发布
                </Button>
                <Button size="sm" onClick={() => nav('/platform-hub?tab=ideas')}>
                  💡 AI 选题思路库
                </Button>
                <Button size="sm" onClick={() => nav('/platform-hub?tab=discover')}>
                  🔥 爆文搜索 &amp; 评论互动
                </Button>
                <Button size="sm" onClick={() => nav('/platform-hub?tab=image')}>
                  🖼 生图服务配置
                </Button>
                <Button size="sm" onClick={() => nav('/platform-hub?tab=qr')}>
                  📱 协议扫码登录 &amp; 通道探测
                </Button>
                <Button size="sm" onClick={() => nav('/platform-hub?tab=parse')}>
                  🔍 笔记链接解析 &amp; 发布记录
                </Button>
                <Button size="sm" kind="ghost" onClick={() => nav('/plugins')}>
                  浏览小红书插件 →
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
                label={`${activePlatformMeta.name}托管账号`}
                value={fmtNum(activePlatformMeta.account_count ?? 0)}
                hint="按租户独立加密存储"
              />
              <StatTile
                label="可用插件"
                value={fmtNum(activePlatformMeta.market_plugin_count ?? 0)}
                hint={`专属插件 ${activePlatformMeta.dedicated_plugin_count ?? 0} 个`}
              />
              <StatTile
                label="接入状态"
                value={activePlatformMeta.status === 'active' ? '已接入' : 'Beta'}
                hint={`命名空间 ${activePlatformMeta.platform_id}`}
              />
            </StatRow>
            <Card
              title={`${activePlatformMeta.icon} ${activePlatformMeta.name} 工作台快捷入口`}
              subtitle={activePlatformMeta.description || `${activePlatformMeta.name}独立内容解析、账号登录态检测与专属插件生态`}
            >
              <div className="hstack" style={{ flexWrap: 'wrap', gap: 8 }}>
                <Button size="sm" kind="primary" onClick={() => nav('/platform-hub')}>
                  进入 {activePlatformMeta.name} 工作台
                </Button>
                <Button size="sm" onClick={() => nav('/plugins')}>
                  浏览 {activePlatformMeta.name} 专属插件
                </Button>
                <Button size="sm" onClick={() => nav('/user/accounts')}>
                  管理 {activePlatformMeta.name} 托管账号
                </Button>
              </div>
            </Card>
          </>
        )}

        {/* 扩展槽子平台：仅展示本平台规划信息与账号/插件入口，绝不显示其他平台 */}
        {activePlatformMeta && !isAllPlatforms && activePlatformMeta.status === 'planned' && (
          <Card
            title={`${activePlatformMeta.icon} ${activePlatformMeta.name} 平台扩展工作区`}
            subtitle={`平台标识: ${activePlatformMeta.platform_id} · 已注册事件命名空间与 Cookie 账号隔离槽位`}
          >
            <Stack gap={10}>
              <div style={{ fontSize: 13, color: 'var(--fg2)', lineHeight: 1.6 }}>
                {activePlatformMeta.description}。当前处于「{activePlatformMeta.name}」独立上下文：顶栏托管账号、左侧业务导航与插件市场已自动隔离为本平台，绝不串用其他平台账号。
              </div>
              <div className="hstack" style={{ flexWrap: 'wrap', gap: 8 }}>
                <Button size="sm" kind="primary" onClick={() => nav('/platform-hub')}>
                  打开 {activePlatformMeta.name} 接入指南
                </Button>
                <Button size="sm" onClick={() => nav('/plugins')}>
                  浏览/新建 {activePlatformMeta.name} 插件
                </Button>
                <Button size="sm" onClick={() => nav('/user/accounts')}>
                  导入 {activePlatformMeta.name} 托管账号
                </Button>
              </div>
            </Stack>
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
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', minWidth: 0 }}>
            <Badge tone="info">新增业务工作台快捷入口</Badge>
            <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--fg)' }}>
              全网评论/弹幕线索获客闭环 &amp; AI 智能外呼回访
            </span>
            <span className="hint">关键词线索雷达 → 拟人防封互动 → 主页钩子引流私信 → AI 语音外呼</span>
          </div>
          <div className="hstack" style={{ gap: 8 }}>
            <Button size="sm" kind="primary" onClick={() => nav('/plugins/growth.outbound.suite?tab=radar')}>
              <RadarIcon size={14} />
              <span>线索获客闭环</span>
            </Button>
            <Button size="sm" onClick={() => nav('/plugins/growth.outbound.suite?tab=outbound')}>
              <PhoneBotIcon size={14} />
              <span>AI 外呼中心</span>
            </Button>
          </div>
        </div>

        <StatRow>
        <StatTile
          label={t('dash.stat.online_rooms')}
          value={fmtNum(status.data?.active_rooms ?? 0)}
          hint={t('dash.stat.max_bound', {
            max: status.data?.max_rooms ?? '—',
            bound: status.data?.bound ? t('common.yes') : t('common.no'),
          })}
        />
        <StatTile label={t('dash.stat.danmaku')} value={fmtNum(totalDanmaku)} hint={t('dash.stat.rooms_total')} />
        <StatTile label={t('dash.stat.gifts')} value={fmtNum(totalGifts)} hint={t('dash.stat.rooms_total')} />
        <StatTile
          label={t('dash.stat.total_alerts')}
          value={fmtNum(alerts.data?.sent ?? 0)}
          hint={t('dash.stat.suppressed_errors', {
            suppressed: alerts.data?.suppressed ?? 0,
            errors: alerts.data?.errors ?? 0,
          })}
        />
        <StatTile
          label={t('dash.stat.recent_alerts')}
          value={fmtNum(recentCount)}
          hint={t('dash.stat.recent20')}
          delta={null}
        />
        <StatTile
          label={t('dash.stat.ready_rate')}
          value={readyPct === null ? '—' : `${readyPct}%`}
          hint={
            sum
              ? t('dash.stat.ready_breakdown', {
                  ready: sum.ready ?? 0,
                  blocked: sum.blocked ?? 0,
                  probe: sum.probe ?? 0,
                  derived: sum.derived ?? 0,
                })
              : t('dash.stat.features_fail')
          }
        />
        <StatTile
          label={t('dash.stat.ai_runs')}
          value={fmtNum(ai.data?.stats?.runs ?? 0)}
          hint={
            ai.data?.stats
              ? t('dash.stat.ai_breakdown', {
                  ok: ai.data.stats.ok ?? 0,
                  failed: ai.data.stats.failed ?? 0,
                  injection: ai.data.stats.injection_flagged ?? 0,
                })
              : '—'
          }
        />
        <StatTile
          label={t('dash.stat.samples')}
          value={fmtNum(rooms.reduce((a, r) => a + roomStat(r, 'samples'), 0))}
          hint={t('dash.stat.samples_hint')}
        />
          </StatRow>
        </>
        )}


      

      

      {isAdmin && isDouyinScope && (
      <Card
        title={t('dash.caps.title')}
        subtitle={t('dash.caps.subtitle')}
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
          loading={feats.loading}
          error={feats.error}
          data={feats.data}
          onRetry={feats.reload}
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
                      {(f.backend || (f.needs && f.needs.length)) && (
                        <div
                          className="hint clamp-2"
                          style={{ color: blocked ? 'var(--bad)' : 'var(--fg3)' }}
                        >
                          {blocked ? t('dash.caps.blocked_prefix') : ''}
                          {(f.needs && f.needs.length ? f.needs.join('；') : '')}
                          {f.backend ? `${f.needs && f.needs.length ? ' · ' : ''}${f.backend}` : ''}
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