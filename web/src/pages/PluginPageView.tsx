import { lazy, Suspense, useEffect, useState, type ReactNode } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { api, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import { Page, Button, Confirm, Badge } from '../components/ui'

const AudienceMessengerTab = lazy(() => import('../components/AudienceMessengerTab'))
const LiveCartRanker = lazy(() => import('../components/LiveCartRanker'))
const Analytics = lazy(() => import('./Analytics'))
const Live = lazy(() => import('./Live'))
const LiveRank = lazy(() => import('./LiveRank'))
const Rank = lazy(() => import('./Rank'))
const Recordings = lazy(() => import('./Recordings'))
const Discover = lazy(() => import('./Discover'))
const CommentAI = lazy(() => import('./CommentAI'))
const AIReports = lazy(() => import('./AIReports'))
const DanmakuLotteryView = lazy(() => import('../components/DanmakuLotteryView'))
const LeadGrowthCenter = lazy(() => import('./LeadGrowthCenter'))
const OutboundCenter = lazy(() => import('./OutboundCenter'))
const ClaudeProxyWorkbench = lazy(() => import('./ClaudeProxyWorkbench'))
const MistralProxyWorkbench = lazy(() => import('./MistralProxyWorkbench'))
const DeepSeekProxyWorkbench = lazy(() => import('./DeepSeekProxyWorkbench'))
const PanelViewer = lazy(() => import('./Plugins').then((m) => ({ default: m.PanelViewer })))

function LazySlot({ children }: { children: ReactNode }) {
  return <Suspense fallback={<div className="loading">加载中...</div>}>{children}</Suspense>
}

export interface InstalledPluginRecord {
  plugin_id: string
  name?: string
  version?: string
  author?: string
  description?: string
  enabled?: boolean
  blocked_by_admin?: boolean
  allow_users?: boolean
  policy_note?: string
  ui_panels?: string[]
}

interface LegacyRouteResolution {
  canonicalId: string
  defaultTab: string
}

const LEGACY_ALIAS_MAP: Record<string, LegacyRouteResolution> = {
  // 1. 直播全能运维套件 (5 合 1)
  'live.ops.suite': { canonicalId: 'live.ops.suite', defaultTab: 'push' },
  'live-ops-suite': { canonicalId: 'live.ops.suite', defaultTab: 'push' },
  'live.direct.push': { canonicalId: 'live.ops.suite', defaultTab: 'push' },
  'live-direct-push': { canonicalId: 'live.ops.suite', defaultTab: 'push' },
  'live.recorder': { canonicalId: 'live.ops.suite', defaultTab: 'recorder' },
  'live-recorder': { canonicalId: 'live.ops.suite', defaultTab: 'recorder' },
  'live.rank.cast': { canonicalId: 'live.ops.suite', defaultTab: 'rank' },
  'live-rank-cast': { canonicalId: 'live.ops.suite', defaultTab: 'rank' },
  'danmaku.lottery': { canonicalId: 'live.ops.suite', defaultTab: 'lottery' },
  'danmaku-lottery': { canonicalId: 'live.ops.suite', defaultTab: 'lottery' },
  'live.webhook.bot': { canonicalId: 'live.ops.suite', defaultTab: 'webhook' },
  'live-webhook-bot': { canonicalId: 'live.ops.suite', defaultTab: 'webhook' },

  // 2. 电商带货与数据洞察 (4 合 1)
  'commerce.insights.suite': { canonicalId: 'commerce.insights.suite', defaultTab: 'cart' },
  'commerce-insights-suite': { canonicalId: 'commerce.insights.suite', defaultTab: 'cart' },
  'live.cart.ranker': { canonicalId: 'commerce.insights.suite', defaultTab: 'cart' },
  'live-cart-analytics': { canonicalId: 'commerce.insights.suite', defaultTab: 'cart' },
  'live-cart-ranker': { canonicalId: 'commerce.insights.suite', defaultTab: 'cart' },
  'ai.analytics.report': { canonicalId: 'commerce.insights.suite', defaultTab: 'reports' },
  'ai-analytics-report': { canonicalId: 'commerce.insights.suite', defaultTab: 'reports' },
  'trending.discover': { canonicalId: 'commerce.insights.suite', defaultTab: 'discover' },
  'trending-discover': { canonicalId: 'commerce.insights.suite', defaultTab: 'discover' },
  'merchant.16688': { canonicalId: 'commerce.insights.suite', defaultTab: 'merchant' },
  'merchant-16688': { canonicalId: 'commerce.insights.suite', defaultTab: 'merchant' },

  // 3. 抖音私域互动获客 (2 合 1)
  'douyin.engagement.suite': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'douyin-engagement-suite': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'live.audience.messenger': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'live-audience-messenger': { canonicalId: 'douyin.engagement.suite', defaultTab: 'audience' },
  'comment.ai.bot': { canonicalId: 'douyin.engagement.suite', defaultTab: 'comment' },
  'comment-ai-bot': { canonicalId: 'douyin.engagement.suite', defaultTab: 'comment' },

  // 4. 线索雷达与 AI 外呼中心 (2 合 1)
  'growth.outbound.suite': { canonicalId: 'growth.outbound.suite', defaultTab: 'radar' },
  'growth-outbound-suite': { canonicalId: 'growth.outbound.suite', defaultTab: 'radar' },
  'lead.growth.radar': { canonicalId: 'growth.outbound.suite', defaultTab: 'radar' },
  'lead-growth-radar': { canonicalId: 'growth.outbound.suite', defaultTab: 'radar' },
  'ai.outbound.bot': { canonicalId: 'growth.outbound.suite', defaultTab: 'outbound' },
  'ai-outbound-bot': { canonicalId: 'growth.outbound.suite', defaultTab: 'outbound' },

  // 5. AI 反代网关中心 (3 合 1)
  'ai.proxy.hub': { canonicalId: 'ai.proxy.hub', defaultTab: 'claude' },
  'ai-proxy-hub': { canonicalId: 'ai.proxy.hub', defaultTab: 'claude' },
  'claude.free.proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'claude' },
  'claude-free-proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'claude' },
  'mistral.pool.proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'mistral' },
  'mistral-pool-proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'mistral' },
  'deepseek.web.proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'deepseek' },
  'deepseek-web-proxy': { canonicalId: 'ai.proxy.hub', defaultTab: 'deepseek' },
}

export default function PluginPageView(props: { pluginId: string; initialTab?: string }) {
  const { pluginId, initialTab } = props
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()

  const normalizedKey = pluginId.trim().toLowerCase()
  const resolved = LEGACY_ALIAS_MAP[normalizedKey]
  const canonicalId = resolved?.canonicalId || pluginId
  const queryTab = searchParams.get('tab') || ''
  const preferredTab = queryTab || initialTab || resolved?.defaultTab || 'default'

  const [activeTab, setActiveTab] = useState<string>(preferredTab)
  const [rankSubTab, setRankSubTab] = useState<'live' | 'cross'>('live')
  const [busy, setBusy] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [actionErr, setActionErr] = useState('')

  useEffect(() => {
    setActiveTab(preferredTab)
  }, [canonicalId, preferredTab])

  const q = useQuery<{ plugins?: InstalledPluginRecord[] }>(
    () => api.get<{ plugins?: InstalledPluginRecord[] }>('/api/plugins'),
    [canonicalId],
  )

  const plugin = (q.data?.plugins ?? []).find(
    (p) =>
      p.plugin_id === canonicalId ||
      p.plugin_id === canonicalId.replace(/-/g, '.') ||
      p.plugin_id === canonicalId.replace(/\./g, '-'),
  )

  const notifyChanged = () => {
    window.dispatchEvent(new CustomEvent('plugin:changed'))
    q.reload()
  }

  const toggleEnable = async () => {
    const targetId = plugin?.plugin_id || canonicalId
    setBusy(true)
    setActionErr('')
    try {
      const act = plugin?.enabled ? 'disable' : 'enable'
      await api.post(`/api/plugins/${encodeURIComponent(targetId)}/${act}`)
      notifyChanged()
    } catch (e: any) {
      setActionErr(e?.message || '操作失败')
    } finally {
      setBusy(false)
    }
  }

  const handleUninstall = async () => {
    const targetId = plugin?.plugin_id || canonicalId
    setBusy(true)
    setActionErr('')
    try {
      await api.post(`/api/plugins/${encodeURIComponent(targetId)}/uninstall`, undefined, { remove_files: true })
      setConfirmDelete(false)
      notifyChanged()
      navigate('/plugins')
    } catch (e: any) {
      setActionErr(e?.message || '删除插件失败')
    } finally {
      setBusy(false)
    }
  }

  const handleReinstall = async () => {
    setBusy(true)
    setActionErr('')
    try {
      await api.post('/api/plugins/market/install', {
        plugin_id: canonicalId,
        confirm: true,
      })
      notifyChanged()
    } catch (e: any) {
      setActionErr(e?.message || '安装失败，请前往插件市场检查')
    } finally {
      setBusy(false)
    }
  }

  const switchTab = (next: string) => {
    setActiveTab(next)
    setSearchParams((prev) => {
      const n = new URLSearchParams(prev)
      n.set('tab', next)
      return n
    }, { replace: true })
  }

  const renderStatusBanner = () => {
    if (actionErr) {
      return (
        <div
          style={{
            background: 'rgba(239, 68, 68, 0.1)',
            border: '1px solid rgba(239, 68, 68, 0.3)',
            padding: '10px 16px',
            borderRadius: 8,
            marginBottom: 14,
            fontSize: 13,
            color: '#ef4444',
          }}
        >
          ❌ {actionErr}
        </div>
      )
    }
    if (!q.loading && !plugin) {
      return (
        <div
          style={{
            background: 'var(--bg-warn, rgba(245, 158, 11, 0.1))',
            border: '1px solid var(--border-warn, rgba(245, 158, 11, 0.35))',
            padding: '12px 16px',
            borderRadius: 8,
            marginBottom: 14,
            fontSize: 13,
            color: 'var(--text-warn, #d97706)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 10,
          }}
        >
          <span>
            📦 该插件尚未安装到{isAdmin ? '系统宿主' : '您的个人工作区'}。您可以一键安装或前往插件市场管理。
          </span>
          <div style={{ display: 'flex', gap: 8 }}>
            <Button size="sm" kind="primary" busy={busy} onClick={() => void handleReinstall()}>
              一键安装此插件
            </Button>
            <Button size="sm" kind="ghost" onClick={() => navigate('/plugins')}>
              前往插件市场
            </Button>
          </div>
        </div>
      )
    }
    if (plugin && plugin.blocked_by_admin && !isAdmin) {
      return (
        <div
          style={{
            background: 'rgba(239, 68, 68, 0.1)',
            border: '1px solid rgba(239, 68, 68, 0.3)',
            padding: '10px 16px',
            borderRadius: 8,
            marginBottom: 14,
            fontSize: 13,
            color: '#ef4444',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}
        >
          <span>🚫 系统管理员已在全站停用或限制此插件，普通用户暂不可使用。{plugin.policy_note ? `（说明：${plugin.policy_note}）` : ''}</span>
          <Button size="sm" kind="ghost" onClick={() => navigate('/plugins')}>
            返回插件市场
          </Button>
        </div>
      )
    }
    if (plugin && !plugin.enabled) {
      return (
        <div
          style={{
            background: 'var(--bg-warn, rgba(245, 158, 11, 0.1))',
            border: '1px solid var(--border-warn, rgba(245, 158, 11, 0.35))',
            padding: '10px 16px',
            borderRadius: 8,
            marginBottom: 14,
            fontSize: 13,
            color: 'var(--text-warn, #d97706)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}
        >
          <span>⚠️ 该插件当前处于停用状态。启用后即可正常使用全部功能。</span>
          <Button size="sm" kind="primary" busy={busy} onClick={() => void toggleEnable()}>
            立即启用
          </Button>
        </div>
      )
    }
    return null
  }

  const actionsNode = (
    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
      {plugin ? (
        <>
          <Badge tone={plugin.blocked_by_admin ? 'bad' : plugin.enabled ? 'ok' : 'warn'}>
            {plugin.blocked_by_admin ? '管理员禁用' : plugin.enabled ? '已启用' : '已停用'}
          </Badge>
          {!(plugin.blocked_by_admin && !isAdmin) && (
            <Button
              size="sm"
              kind={plugin.enabled ? 'ghost' : 'primary'}
              busy={busy}
              onClick={() => void toggleEnable()}
            >
              {plugin.enabled ? '停用插件' : '启用插件'}
            </Button>
          )}
          <Button
            size="sm"
            kind="danger"
            disabled={busy}
            onClick={() => setConfirmDelete(true)}
          >
            {isAdmin ? '全局卸载' : '删除插件'}
          </Button>
        </>
      ) : (
        <Button size="sm" kind="primary" busy={busy} onClick={() => void handleReinstall()}>
          重新安装
        </Button>
      )}
      <Button size="sm" kind="ghost" onClick={() => navigate('/plugins')}>
        🛍️ 插件市场
      </Button>
    </div>
  )

  const deleteConfirmModal = (
    <Confirm
      open={confirmDelete}
      danger
      title={isAdmin ? `全局卸载插件 ${canonicalId}` : `删除个人插件 ${canonicalId}`}
      confirmLabel={isAdmin ? '确认全局卸载' : '确认删除'}
      busy={busy}
      onCancel={() => setConfirmDelete(false)}
      onConfirm={() => void handleUninstall()}
      body={
        <p>
          {isAdmin
            ? '全局卸载将从宿主机 installed 目录移除该插件并停止其后台任务，插件仍会完整保留在「插件市场」中，随时可一键重新安装。'
            : '删除后该插件将从您的左侧菜单与个人插件列表移除（不会影响管理员及其他用户），您随时可在「插件市场」中一键重新安装。'}
        </p>
      }
    />
  )

  const renderTabBar = (items: { key: string; label: string }[], curKey: string) => (
    <div
      style={{
        display: 'flex',
        gap: 8,
        flexWrap: 'wrap',
        marginBottom: 16,
        padding: '8px 10px',
        background: 'var(--bg2)',
        borderRadius: 10,
        border: '1px solid var(--line)',
      }}
    >
      {items.map((it) => (
        <Button
          key={it.key}
          size="sm"
          kind={curKey === it.key ? 'primary' : 'ghost'}
          onClick={() => switchTab(it.key)}
        >
          {it.label}
        </Button>
      ))}
    </div>
  )

  // 普通用户尚未安装或已被管理员禁用时，阻止渲染主体并提示安装/返回市场
  const blockedForUser = !isAdmin && (!q.loading && (!plugin || plugin.blocked_by_admin || !plugin.enabled))

  // 1. 🎬 直播全能运维套件 (5 合 1)
  if (canonicalId === 'live.ops.suite') {
    const cur = ['push', 'recorder', 'rank', 'lottery', 'webhook'].includes(activeTab) ? activeTab : 'push'
    return (
      <Page
        fullWidth
        title="🎬 直播全能运维套件"
        desc="五合一整合：直播伴侣推流 · 自动录制切片 · 人气榜投屏与跨房大盘 · 弹幕抽奖守护 · 企微/飞书/TG 告警推送"
        actions={actionsNode}
      >
        {renderStatusBanner()}
        {!blockedForUser && (
          <>
            {renderTabBar(
              [
                { key: 'push', label: '🚀 直播伴侣推流' },
                { key: 'recorder', label: '📹 自动录制切片' },
                { key: 'rank', label: '🏆 人气榜投屏与大盘' },
                { key: 'lottery', label: '🎁 弹幕抽奖与守护' },
                { key: 'webhook', label: '🤖 开播告警推送机器人' },
              ],
              cur,
            )}
            {cur === 'push' && <LazySlot><Live /></LazySlot>}
            {cur === 'recorder' && <LazySlot><Recordings /></LazySlot>}
            {cur === 'rank' && (
              <div>
                <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
                  <Button size="sm" kind={rankSubTab === 'live' ? 'primary' : 'ghost'} onClick={() => setRankSubTab('live')}>
                    实时人气榜与大屏投屏
                  </Button>
                  <Button size="sm" kind={rankSubTab === 'cross' ? 'primary' : 'ghost'} onClick={() => setRankSubTab('cross')}>
                    跨房间横向大盘
                  </Button>
                </div>
                <LazySlot>{rankSubTab === 'cross' ? <Rank /> : <LiveRank />}</LazySlot>
              </div>
            )}
            {cur === 'lottery' && <LazySlot><DanmakuLotteryView /></LazySlot>}
            {cur === 'webhook' && (
              <LazySlot>
                <PanelViewer pluginId="live.ops.suite" panelKey="webhook_bot_overview" />
              </LazySlot>
            )}
          </>
        )}
        {deleteConfirmModal}
      </Page>
    )
  }

  // 2. 📊 电商带货与数据洞察 (4 合 1)
  if (canonicalId === 'commerce.insights.suite') {
    const cur = ['cart', 'analytics', 'reports', 'discover', 'merchant'].includes(activeTab) ? activeTab : 'cart'
    return (
      <Page
        fullWidth
        title="📊 电商带货与数据洞察"
        desc="四合一整合：小黄车全量销量榜单 · 带货运营综合分析 · AI 复盘诊断周报 · 全网热点与创作灵感 · 16688 商家供货对接"
        actions={actionsNode}
      >
        {renderStatusBanner()}
        {!blockedForUser && (
          <>
            {renderTabBar(
              [
                { key: 'cart', label: '🛒 小黄车销量榜单' },
                { key: 'analytics', label: '📈 带货综合分析' },
                { key: 'reports', label: '📊 AI 复盘诊断周报' },
                { key: 'discover', label: '🔥 全网热点与灵感' },
                { key: 'merchant', label: '🏪 16688 自动供货对接' },
              ],
              cur,
            )}
            {cur === 'cart' && <LazySlot><LiveCartRanker /></LazySlot>}
            {cur === 'analytics' && <LazySlot><Analytics /></LazySlot>}
            {cur === 'reports' && <LazySlot><AIReports /></LazySlot>}
            {cur === 'discover' && <LazySlot><Discover /></LazySlot>}
            {cur === 'merchant' && (
              <LazySlot>
                <PanelViewer pluginId="commerce.insights.suite" panelKey="merchant_16688" />
              </LazySlot>
            )}
          </>
        )}
        {deleteConfirmModal}
      </Page>
    )
  }

  // 3. 🎯 抖音私域互动获客 (2 合 1)
  if (canonicalId === 'douyin.engagement.suite') {
    const cur = ['audience', 'comment'].includes(activeTab) ? activeTab : 'audience'
    return (
      <Page
        fullWidth
        title="🎯 抖音私域互动获客"
        desc="二合一整合：直播间 200+ 在线观众采集批量私信触达 · 作品评论区 AI 人设智能回复与防违规草稿审校"
        actions={actionsNode}
      >
        {renderStatusBanner()}
        {!blockedForUser && (
          <>
            {renderTabBar(
              [
                { key: 'audience', label: '🎯 直播间在线观众私信' },
                { key: 'comment', label: '💬 评论区 AI 智能互动' },
              ],
              cur,
            )}
            {cur === 'audience' && <LazySlot><AudienceMessengerTab /></LazySlot>}
            {cur === 'comment' && <LazySlot><CommentAI embedded={true} /></LazySlot>}
          </>
        )}
        {deleteConfirmModal}
      </Page>
    )
  }

  // 4. 📡 线索雷达与 AI 外呼中心 (2 合 1)
  if (canonicalId === 'growth.outbound.suite') {
    const cur = ['radar', 'outbound'].includes(activeTab) ? activeTab : 'radar'
    return (
      <Page
        fullWidth
        title="📡 线索雷达与 AI 外呼中心"
        desc="二合一全链路获客转化：全网视频评论/直播弹幕线索雷达（含测试/真发强显开关）→ 司机 CRM 沉淀 → 5 阶段拟人 AI 语音外呼"
        actions={actionsNode}
      >
        {renderStatusBanner()}
        {!blockedForUser && (
          <>
            {renderTabBar(
              [
                { key: 'radar', label: '📡 网约车线索雷达与私信获客' },
                { key: 'outbound', label: '📞 司机 CRM & AI 语音外呼' },
              ],
              cur,
            )}
            {cur === 'radar' && <LazySlot><LeadGrowthCenter embedded /></LazySlot>}
            {cur === 'outbound' && <LazySlot><OutboundCenter embedded /></LazySlot>}
          </>
        )}
        {deleteConfirmModal}
      </Page>
    )
  }

  // 5. 🤖 AI 反代网关中心 (3 合 1: Claude / Mistral / DeepSeek 各自独立完整多 Tab WebUI)
  if (canonicalId === 'ai.proxy.hub') {
    const cur = ['claude', 'mistral', 'deepseek'].includes(activeTab) ? activeTab : 'claude'
    return (
      <Page
        fullWidth
        title="🤖 AI 反代网关中心"
        desc="三合一多模型反代工作台：Claude / Mistral / DeepSeek 各自保留完整独立多 Tab WebUI、DuckDuckGo 联网搜索与管理员高危特权隔离"
        actions={actionsNode}
      >
        {renderStatusBanner()}
        {!blockedForUser && (
          <>
            {renderTabBar(
              [
                { key: 'claude', label: '🧠 Claude 反代网关' },
                { key: 'mistral', label: '🌪️ Mistral 反代网关' },
                { key: 'deepseek', label: '🐳 DeepSeek 反代网关' },
              ],
              cur,
            )}
            {cur === 'claude' && <LazySlot><ClaudeProxyWorkbench embedded /></LazySlot>}
            {cur === 'mistral' && <LazySlot><MistralProxyWorkbench embedded /></LazySlot>}
            {cur === 'deepseek' && <LazySlot><DeepSeekProxyWorkbench embedded /></LazySlot>}
          </>
        )}
        {deleteConfirmModal}
      </Page>
    )
  }

  // 通用声明式 UI 面板页面（支持第三方导入/自定义插件）
  const panels = plugin?.ui_panels ?? []
  const firstPanel = panels[0] || 'overview'
  return (
    <Page fullWidth title={plugin?.name || canonicalId} actions={actionsNode}>
      {renderStatusBanner()}
      {!blockedForUser && (
        <div className="plugin-workbench-card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <span style={{ fontSize: 22 }}>🧩</span>
              <h2 style={{ margin: 0, fontSize: 18, fontWeight: 800, color: 'var(--fg)' }}>
                {plugin?.name || canonicalId}
              </h2>
              <span className="plugin-tag-pill">
                插件 · {plugin?.plugin_id || canonicalId}
              </span>
            </div>
          </div>
          <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)' }}>
            {plugin?.description || `版本: v${plugin?.version ?? '1.0.0'} · 作者: ${plugin?.author ?? '官方'}`}
          </p>
          <div style={{ borderTop: '1px solid var(--line)', paddingTop: 16 }}>
            <LazySlot>
              <PanelViewer pluginId={plugin?.plugin_id || canonicalId} panelKey={firstPanel} />
            </LazySlot>
          </div>
        </div>
      )}
      {deleteConfirmModal}
    </Page>
  )
}
