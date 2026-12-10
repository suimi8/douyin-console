import { Suspense, useEffect, useState, type ReactNode } from 'react'
import { Navigate, useNavigate, useSearchParams } from 'react-router-dom'
import { api, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import { useViewMode } from '../hooks/useViewMode'
import { Page, Button, Confirm, Badge, ErrorBox, Loading } from '../components/ui'
import { lazyWithRetry } from '../lib/lazyRetry'
import { LEGACY_ALIAS_MAP } from '../lib/pluginRegistry'

const AudienceMessengerTab = lazyWithRetry(() => import('../components/AudienceMessengerTab'))
const LiveCartRanker = lazyWithRetry(() => import('../components/LiveCartRanker'))
const Analytics = lazyWithRetry(() => import('./Analytics'))
const Live = lazyWithRetry(() => import('./Live'))
const LiveRank = lazyWithRetry(() => import('./LiveRank'))
const Rank = lazyWithRetry(() => import('./Rank'))
const Recordings = lazyWithRetry(() => import('./Recordings'))
const Discover = lazyWithRetry(() => import('./Discover'))
const CommentAI = lazyWithRetry(() => import('./CommentAI'))
const AIReports = lazyWithRetry(() => import('./AIReports'))
const DanmakuLotteryView = lazyWithRetry(() => import('../components/DanmakuLotteryView'))
const LeadGrowthCenter = lazyWithRetry(() => import('./LeadGrowthCenter'))
const OutboundCenter = lazyWithRetry(() => import('./OutboundCenter'))
const UnifiedProxyWorkbench = lazyWithRetry(() => import('./UnifiedProxyWorkbench'))
const ClaudeProxyWorkbench = lazyWithRetry(() => import('./ClaudeProxyWorkbench'))
const MistralProxyWorkbench = lazyWithRetry(() => import('./MistralProxyWorkbench'))
const DeepSeekProxyWorkbench = lazyWithRetry(() => import('./DeepSeekProxyWorkbench'))
const MuseProxyWorkbench = lazyWithRetry(() => import('./MuseProxyWorkbench'))
const ProxyTaskHistoryPanel = lazyWithRetry(() => import('../components/ProxyTaskHistoryPanel'))
const PanelViewer = lazyWithRetry(() => import('./Plugins').then((m) => ({ default: m.PanelViewer })))

function LazySlot({ children }: { children: ReactNode }) {
  return <Suspense fallback={<div className="loading">加载中...</div>}>{children}</Suspense>
}

export interface InstalledPluginRecord {
  plugin_id: string
  name?: string
  version?: string
  author?: string
  description?: string
  platform?: string
  platforms?: string[]
  enabled?: boolean
  blocked_by_admin?: boolean
  allow_users?: boolean
  policy_note?: string
  ui_panels?: string[]
}

export default function PluginPageView(props: { pluginId: string; initialTab?: string }) {
  const { pluginId, initialTab } = props
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const { showDetails } = useViewMode()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()

  const normalizedKey = pluginId.trim().toLowerCase()
  const resolved = LEGACY_ALIAS_MAP[normalizedKey]
  const canonicalId = resolved?.canonicalId || pluginId
  const shouldRedirect = Boolean(resolved && normalizedKey !== resolved.canonicalId)
  const queryTab = searchParams.get('tab') || ''
  const preferredTab = queryTab || initialTab || resolved?.defaultTab || 'default'

  const [activeTab, setActiveTab] = useState<string>(preferredTab)
  const [visitedTabs, setVisitedTabs] = useState<Record<string, boolean>>(() => ({
    [`${canonicalId}:${preferredTab}`]: true,
  }))
  const [rankSubTab, setRankSubTab] = useState<'live' | 'cross'>('live')
  const [busy, setBusy] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [actionErr, setActionErr] = useState('')

  useEffect(() => {
    setActiveTab(preferredTab)
    setVisitedTabs((prev) => {
      const k = `${canonicalId}:${preferredTab}`
      return prev[k] ? prev : { ...prev, [k]: true }
    })
  }, [canonicalId, preferredTab])

  useEffect(() => {
    setActionErr('')
  }, [canonicalId])

  const q = useQuery<{ plugins?: InstalledPluginRecord[] }>(
    () => api.get<{ plugins?: InstalledPluginRecord[] }>('/api/plugins'),
    [canonicalId],
    { enabled: !shouldRedirect },
  )

  if (shouldRedirect && resolved) {
    return (
      <Navigate
        to={`/plugins/${resolved.canonicalId}?tab=${encodeURIComponent(queryTab || initialTab || resolved.defaultTab)}`}
        replace
      />
    )
  }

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
    setVisitedTabs((prev) => {
      const k = `${canonicalId}:${next}`
      return prev[k] ? prev : { ...prev, [k]: true }
    })
    setSearchParams((prev) => {
      const n = new URLSearchParams(prev)
      n.set('tab', next)
      return n
    }, { replace: true })
  }

  // 保活渲染插件内各子 Tab：首次访问后保持挂载，切换 Tab 仅切换 display，绝不销毁正在生成/编辑的状态
  const keepTab = (tabKey: string, currentKey: string, node: ReactNode) => {
    const fullKey = `${canonicalId}:${tabKey}`
    const isActive = currentKey === tabKey
    if (!isActive && !visitedTabs[fullKey]) return null
    return (
      <div key={fullKey} style={{ display: isActive ? 'block' : 'none' }}>
        {node}
      </div>
    )
  }

  const renderStatusBanner = () => {
    const errNode = actionErr ? (
      <div style={{ marginBottom: 14 }}>
        <ErrorBox error={new Error(actionErr)} onClose={() => setActionErr('')} />
      </div>
    ) : null

    let statusNode: ReactNode = null
    if (!isAdmin && q.loading) {
      statusNode = null
    } else if (!q.loading && !plugin) {
      statusNode = (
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
    } else if (plugin && plugin.blocked_by_admin && !isAdmin) {
      statusNode = (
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
    } else if (plugin && !plugin.enabled) {
      statusNode = (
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

    if (!errNode && !statusNode) return null
    return (
      <>
        {errNode}
        {statusNode}
      </>
    )
  }

  const actionsNode = showDetails ? (
    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
      {q.loading && !plugin ? null : plugin ? (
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
  ) : (
    <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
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

  // 普通用户仍在拉取权限/安装态、尚未安装、停用或已被管理员禁用时，阻止过早挂载子工作台
  const blockedForUser = !isAdmin && (q.loading || !plugin || plugin.blocked_by_admin || !plugin.enabled)
  const renderGuarded = (content: ReactNode) => {
    if (!isAdmin && q.loading) return <Loading />
    if (blockedForUser) return null
    return content
  }

  // 1. 🎬 直播全能运维套件 (5 合 1)
  if (canonicalId === 'live.ops.suite') {
    const cur = ['push', 'recorder', 'rank', 'lottery', 'webhook'].includes(activeTab) ? activeTab : 'push'
    return (
      <Page
        fullWidth
        title="🎬 直播全能运维套件"
        desc={
          showDetails
            ? '五合一整合：直播伴侣推流 · 自动录制切片 · 人气榜投屏与跨房大盘 · 弹幕抽奖守护 · 企微/飞书/TG 告警推送'
            : '按上方功能标签选择：开播推流、自动录屏、实时榜单或弹幕抽奖'
        }
        actions={actionsNode}
      >
        {renderStatusBanner()}
        {renderGuarded(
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
            {keepTab('push', cur, <LazySlot><Live /></LazySlot>)}
            {keepTab('recorder', cur, <LazySlot><Recordings /></LazySlot>)}
            {keepTab(
              'rank',
              cur,
              <div>
                <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
                  <Button size="sm" kind={rankSubTab === 'live' ? 'primary' : 'ghost'} onClick={() => setRankSubTab('live')}>
                    实时人气榜与大屏投屏
                  </Button>
                  <Button size="sm" kind={rankSubTab === 'cross' ? 'primary' : 'ghost'} onClick={() => setRankSubTab('cross')}>
                    跨房间横向大盘
                  </Button>
                </div>
                <LazySlot>{rankSubTab === 'cross' ? <Rank /> : <LiveRank embedded />}</LazySlot>
              </div>,
            )}
            {keepTab('lottery', cur, <LazySlot><DanmakuLotteryView /></LazySlot>)}
            {keepTab(
              'webhook',
              cur,
              <LazySlot>
                <PanelViewer pluginId="live.ops.suite" panelKey="webhook_bot_overview" />
              </LazySlot>,
            )}
          </>,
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
        desc={
          showDetails
            ? '四合一整合：小黄车全量销量榜单 · 带货运营综合分析 · AI 复盘诊断周报 · 全网热点与创作灵感 · 16688 商家供货对接'
            : '查看小黄车热销榜、带货数据分析、AI 复盘报告与热门选题'
        }
        actions={actionsNode}
      >
        {renderStatusBanner()}
        {renderGuarded(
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
            {keepTab('cart', cur, <LazySlot><LiveCartRanker /></LazySlot>)}
            {keepTab('analytics', cur, <LazySlot><Analytics /></LazySlot>)}
            {keepTab('reports', cur, <LazySlot><AIReports /></LazySlot>)}
            {keepTab('discover', cur, <LazySlot><Discover /></LazySlot>)}
            {keepTab(
              'merchant',
              cur,
              <LazySlot>
                <PanelViewer pluginId="commerce.insights.suite" panelKey="merchant_16688" />
              </LazySlot>,
            )}
          </>,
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
        desc={
          showDetails
            ? '二合一整合：直播间 200+ 在线观众采集批量私信触达 · 作品评论区 AI 人设智能回复与防违规草稿审校'
            : '给直播间观众群发问候私信，或开启评论区 AI 自动回复'
        }
        actions={actionsNode}
      >
        {renderStatusBanner()}
        {renderGuarded(
          <>
            {renderTabBar(
              [
                { key: 'audience', label: '🎯 直播间在线观众私信' },
                { key: 'comment', label: '💬 评论区 AI 智能互动' },
              ],
              cur,
            )}
            {keepTab('audience', cur, <LazySlot><AudienceMessengerTab /></LazySlot>)}
            {keepTab('comment', cur, <LazySlot><CommentAI embedded={true} /></LazySlot>)}
          </>,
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
        desc={
          showDetails
            ? '二合一全链路获客转化：全网视频评论/直播弹幕线索雷达（含测试/真发强显开关）→ 司机 CRM 沉淀 → 5 阶段拟人 AI 语音外呼'
            : '按下方步骤引导操作：找目标视频 → 筛高意向客户 → 回复引流或 AI 语音外呼'
        }
        actions={actionsNode}
      >
        {renderStatusBanner()}
        {renderGuarded(
          <>
            {renderTabBar(
              [
                { key: 'radar', label: '📡 网约车线索雷达与私信获客' },
                { key: 'outbound', label: '📞 司机 CRM & AI 语音外呼' },
              ],
              cur,
            )}
            {keepTab('radar', cur, <LazySlot><LeadGrowthCenter embedded /></LazySlot>)}
            {keepTab('outbound', cur, <LazySlot><OutboundCenter embedded /></LazySlot>)}
          </>,
        )}
        {deleteConfirmModal}
      </Page>
    )
  }

  // 5. 🤖 AI 反代网关中心 (统一聚合出口 + Claude / Mistral / DeepSeek / Muse 各自独立号池管理 + 全通道历史任务追踪)
  if (canonicalId === 'ai.proxy.hub') {
    const cur = ['unified', 'claude', 'mistral', 'deepseek', 'muse', 'history'].includes(activeTab) ? activeTab : 'unified'
    return (
      <Page
        fullWidth
        title="🤖 AI 反代网关中心"
        desc={
          showDetails
            ? '统一聚合出口 + 独立号池管理：免 API Key / 免 Base URL 一键聚合 Claude / Mistral / DeepSeek / Muse 全模型，同时保留各自号池独立运维与多模态创作工作台'
            : '免配 Key 与地址：在「统一聚合出口」直接任选全部模型对话，各号池与 Muse 文生图/视频可在对应标签页独立管理'
        }
        actions={actionsNode}
      >
        {renderStatusBanner()}
        {renderGuarded(
          <>
            {renderTabBar(
              [
                { key: 'unified', label: '🚀 统一聚合出口' },
                { key: 'claude', label: '🧠 Claude 号池' },
                { key: 'mistral', label: '🌪️ Mistral 号池' },
                { key: 'deepseek', label: '🐳 DeepSeek 账号' },
                { key: 'muse', label: '🎨 Muse 多模态号池' },
                { key: 'history', label: '📜 全部历史任务' },
              ],
              cur,
            )}
            {keepTab(
              'unified',
              cur,
              <LazySlot>
                <UnifiedProxyWorkbench onManagePool={(pool) => switchTab(pool)} />
              </LazySlot>,
            )}
            {keepTab('claude', cur, <LazySlot><ClaudeProxyWorkbench embedded /></LazySlot>)}
            {keepTab('mistral', cur, <LazySlot><MistralProxyWorkbench embedded /></LazySlot>)}
            {keepTab('deepseek', cur, <LazySlot><DeepSeekProxyWorkbench embedded /></LazySlot>)}
            {keepTab('muse', cur, <LazySlot><MuseProxyWorkbench embedded /></LazySlot>)}
            {keepTab(
              'history',
              cur,
              <LazySlot>
                <ProxyTaskHistoryPanel
                  provider="all"
                  title="📜 全反代通道历史任务与详细过程"
                  subtitle="汇总 Unified / Claude / Mistral / DeepSeek / Muse 的全部调用任务，支持按通道筛选并点击查看逐阶段执行时间线、参数与输出"
                />
              </LazySlot>,
            )}
          </>,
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
      {renderGuarded(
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
        </div>,
      )}
      {deleteConfirmModal}
    </Page>
  )
}
