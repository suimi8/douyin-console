import { useState, useEffect } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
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
  const scope = accountId ? { account_id: accountId } : undefined
  const nav = useNavigate()
  const { user, refreshUser } = useAuth()
  const { tier, isAdmin, can } = usePermissions()
  const isLoggedIn = Boolean(user)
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
    { intervalMs: 8000, enabled: isLoggedIn },
  )
  const alerts = useQuery(() => api.get<AlerterStatus>('/api/alerts/status', scope), [user?.id, accountId], {
    intervalMs: 8000,
    enabled: isLoggedIn,
  })

  const feats = useQuery(() => api.get<FeaturesResp>('/api/features'), [user?.id], {
    intervalMs: 30000,
    enabled: isLoggedIn,
  })
  const ai = useQuery(() => api.get<AiStatsResp>('/api/ai/stats', scope), [user?.id, accountId], {
    intervalMs: 15000,
    enabled: isLoggedIn,
  })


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

  return (
    <>
      <Page
        title={t('dash.title')}
        desc={t('dash.desc')}
        actions={
          isLoggedIn ? (
            <div className="hstack">
              {can('live_monitor') && (
                <Button size="sm" onClick={() => nav('/rooms')}>
                  {t('nav.rooms')}
                </Button>
              )}
              <PageSettings prefixes={['scheduler.', 'retention.']} />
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
              <div style={{ fontSize: 11, color: 'var(--fg3)' }}>抖音账号托管</div>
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

        {/* 新增业务工作台快捷入口 */}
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


      

      

      {isAdmin && (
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