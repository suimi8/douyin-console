import { Suspense, useEffect, useRef, useState, type ReactNode } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { api, assertOk } from '../api'
import { useAuth } from '../AuthContext'
import { useViewMode } from '../hooks/useViewMode'
import { Button, Confirm, Badge, ErrorBox } from '../components/ui'
import { lazyWithRetry } from '../lib/lazyRetry'
import { panelKeys, resolvePluginRoute } from '../lib/pluginRegistry'
import { pluginDisplayDescription, pluginDisplayName, pluginPanelTitle } from '../lib/pluginI18n'
import { t, useLang } from '../i18n'
import KeepAliveTab from '../components/KeepAliveTab'

const AudienceMessengerTab = lazyWithRetry(() => import('../components/AudienceMessengerTab'))
const LiveCartRanker = lazyWithRetry(() => import('../components/LiveCartRanker'))
const Analytics = lazyWithRetry(() => import('./Analytics'))
const Live = lazyWithRetry(() => import('./Live'))
const Rooms = lazyWithRetry(() => import('./Rooms'))
const LiveRank = lazyWithRetry(() => import('./LiveRank'))
const Rank = lazyWithRetry(() => import('./Rank'))
const Recordings = lazyWithRetry(() => import('./Recordings'))
const Discover = lazyWithRetry(() => import('./Discover'))
const CreatorInsights = lazyWithRetry(() => import('./CreatorInsights'))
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
const AutoEditWorkbench = lazyWithRetry(() => import('./AutoEditWorkbench'))
const AutoEditAutopilotTab = lazyWithRetry(() => import('../components/AutoEditAutopilotTab'))
const AutoEditProjectsTab = lazyWithRetry(() => import('../components/AutoEditProjectsTab'))
const AutoEditMotionTab = lazyWithRetry(() => import('../components/AutoEditMotionTab'))
const ImageToolkitWorkbench = lazyWithRetry(() => import('../components/ImageToolkitWorkbench'))
const DouyinEcommerceSuiteTab = lazyWithRetry(() => import('../components/DouyinEcommerceSuiteTab'))
const PanelViewer = lazyWithRetry(() => import('./Plugins').then((m) => ({ default: m.PanelViewer })))

function LazySlot({ children }: { children: ReactNode }) {
  useLang()
  return <Suspense fallback={<div className="loading">{t('common.loading')}</div>}>{children}</Suspense>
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

export default function PluginPageView(props: { pluginId: string; plugin?: InstalledPluginRecord }) {
  useLang()
  const { pluginId: canonicalId, plugin } = props
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const { showDetails } = useViewMode()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()

  const { pathname } = useLocation()
  const visible = pathname === `/plugins/${canonicalId}`
  const { defaultTab } = resolvePluginRoute(canonicalId)
  const preferredTab = searchParams.get('tab') || defaultTab || 'default'
  const onPage = useRef(false)
  useEffect(() => {
    onPage.current = visible
    return () => { onPage.current = false }
  }, [visible])

  const [activeTab, setActiveTab] = useState<string>(preferredTab)
  const [visitedTabs, setVisitedTabs] = useState<Record<string, boolean>>(() => ({
    [`${canonicalId}:${preferredTab}`]: true,
  }))
  const [rankSubTab, setRankSubTab] = useState<'live' | 'cross'>('live')
  const [visitedRankSubTabs, setVisitedRankSubTabs] = useState<{ live: boolean; cross: boolean }>({
    live: true,
    cross: false,
  })
  const switchRankSubTab = (next: 'live' | 'cross') => {
    setRankSubTab(next)
    setVisitedRankSubTabs((prev) => (prev[next] ? prev : { ...prev, [next]: true }))
  }
  const [busy, setBusy] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [actionErr, setActionErr] = useState('')
  const [selectedProjectId, setSelectedProjectId] = useState<string | undefined>(undefined)
  const [projectLoadNonce, setProjectLoadNonce] = useState(0)

  // 租户切换或登出时清空当前选中的剪辑工程 ID，杜绝跨租户串工程
  useEffect(() => {
    setSelectedProjectId(undefined)
    setProjectLoadNonce(0)
  }, [user?.id])

  useEffect(() => {
    if (!visible || canonicalId !== 'video.auto.editor') return
    const qPid = searchParams.get('project_id')
    if (qPid) {
      setSelectedProjectId(qPid)
      setProjectLoadNonce((n) => n + 1)
    }
  }, [canonicalId, searchParams, visible])

  useEffect(() => {
    if (!visible) return
    setActiveTab(preferredTab)
    setVisitedTabs((prev) => {
      const k = `${canonicalId}:${preferredTab}`
      return prev[k] ? prev : { ...prev, [k]: true }
    })
  }, [canonicalId, preferredTab, visible])

  useEffect(() => {
    setActionErr('')
  }, [canonicalId])

  const notifyChanged = () => {
    window.dispatchEvent(new CustomEvent('plugin:changed'))
  }

  const toggleEnable = async () => {
    const targetId = plugin?.plugin_id || canonicalId
    setBusy(true)
    setActionErr('')
    try {
      const act = plugin?.enabled ? 'disable' : 'enable'
      assertOk(await api.post(`/api/plugins/${encodeURIComponent(targetId)}/${act}`))
      notifyChanged()
    } catch (e: any) {
      setActionErr(e?.message || t('liveStd.k0369'))
    } finally {
      setBusy(false)
    }
  }

  const handleUninstall = async () => {
    const targetId = plugin?.plugin_id || canonicalId
    setBusy(true)
    setActionErr('')
    try {
      assertOk(await api.post(`/api/plugins/${encodeURIComponent(targetId)}/uninstall`, undefined, { remove_files: true }))
      setConfirmDelete(false)
      notifyChanged()
      if (onPage.current) navigate('/plugins')
    } catch (e: any) {
      setActionErr(e?.message || t('liveStd.k0368'))
    } finally {
      setBusy(false)
    }
  }

  const handleReinstall = async () => {
    setBusy(true)
    setActionErr('')
    try {
      assertOk(await api.post('/api/plugins/market/install', {
        plugin_id: canonicalId,
        confirm: true,
      }))
      notifyChanged()
    } catch (e: any) {
      setActionErr(e?.message || t('liveStd.k0367'))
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
      <KeepAliveTab key={fullKey} active={isActive}>
        {node}
      </KeepAliveTab>
    )
  }

  const renderStatusBanner = () => {
    const errNode = actionErr ? (
      <div style={{ marginBottom: 14 }}>
        <ErrorBox error={new Error(actionErr)} onClose={() => setActionErr('')} />
      </div>
    ) : null

    let statusNode: ReactNode = null
    if (!plugin) {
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
            {t('liveStd.k0366')}{isAdmin ? t('liveStd.k0365') : t('liveStd.k0364')}{t('liveStd.k0363')}
          </span>
          <div style={{ display: 'flex', gap: 8 }}>
            <Button size="sm" kind="primary" busy={busy} onClick={() => void handleReinstall()}>
              {t('liveStd.k0362')}
            </Button>
            <Button size="sm" kind="ghost" onClick={() => navigate('/plugins')}>
              {t('liveStd.k0361')}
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
          <span>{t('liveStd.k0360')}{plugin.policy_note ? t('liveStd.k0359', { v0: plugin.policy_note }) : ''}</span>
          <Button size="sm" kind="ghost" onClick={() => navigate('/plugins')}>
            {t('liveStd.k0358')}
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
          <span>{t('liveStd.k0357')}</span>
          <Button size="sm" kind="primary" busy={busy} onClick={() => void toggleEnable()}>
            {t('liveStd.k0356')}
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

  const statusBadgeNode = plugin ? (
    <Badge tone={plugin.blocked_by_admin ? 'bad' : plugin.enabled ? 'ok' : 'warn'}>
      {plugin.blocked_by_admin ? t('liveStd.k0355') : plugin.enabled ? t('liveStd.k0354') : t('liveStd.k0353')}
    </Badge>
  ) : (
    <Badge tone="warn">{t('liveStd.k0352')}</Badge>
  )

  const actionsNode = showDetails ? (
    <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
      {plugin ? (
        <>
          {!(plugin.blocked_by_admin && !isAdmin) && (
            <Button
              size="sm"
              kind={plugin.enabled ? 'ghost' : 'primary'}
              busy={busy}
              onClick={() => void toggleEnable()}
            >
              {plugin.enabled ? t('liveStd.k0351') : t('liveStd.k0350')}
            </Button>
          )}
          <Button
            size="sm"
            kind="danger"
            disabled={busy}
            onClick={() => setConfirmDelete(true)}
          >
            {isAdmin ? t('liveStd.k0349') : t('liveStd.k0348')}
          </Button>
        </>
      ) : (
        <Button size="sm" kind="primary" busy={busy} onClick={() => void handleReinstall()}>
          {t('liveStd.k0347')}
        </Button>
      )}
      <Button size="sm" kind="ghost" onClick={() => navigate('/plugins')}>
        {t('liveStd.k0346')}
      </Button>
    </div>
  ) : (
    <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
      <Button size="sm" kind="ghost" onClick={() => navigate('/plugins')}>
        {t('liveStd.k0346')}
      </Button>
    </div>
  )

  const renderSuiteShell = (title: ReactNode, desc: string | undefined, children: ReactNode) => (
    <div className="shell shell-fluid plugin-embedded-suite" style={{ gap: 8 }}>
      <div
        className="plugin-suite-hd"
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '4px 12px',
          minWidth: 0,
          paddingBottom: 2,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', minWidth: 0, flex: '1 1 280px' }}>
          <h1 style={{ margin: 0, fontSize: 16, fontWeight: 700, lineHeight: 1.25, letterSpacing: '-0.015em', color: 'var(--fg)', minWidth: 0, maxWidth: '100%', overflowWrap: 'anywhere' }}>
            {title}
          </h1>
          {statusBadgeNode}
          {desc && (
            <span
              className="clamp-1"
              title={desc}
              style={{ fontSize: 12, color: 'var(--fg2)', lineHeight: 1.35, minWidth: 0, flex: '1 1 200px' }}
            >
              {desc}
            </span>
          )}
        </div>
        <div style={{ flexShrink: 1, minWidth: 0, maxWidth: '100%' }}>{actionsNode}</div>
      </div>
      {renderStatusBanner()}
      {children}
      {deleteConfirmModal}
    </div>
  )

  const deleteConfirmModal = (
    <Confirm
      open={confirmDelete}
      danger
      title={isAdmin ? t('liveStd.k0345', { v0: canonicalId }) : t('liveStd.k0344', { v0: canonicalId })}
      confirmLabel={isAdmin ? t('liveStd.k0343') : t('liveStd.k0342')}
      busy={busy}
      onCancel={() => setConfirmDelete(false)}
      onConfirm={() => void handleUninstall()}
      body={
        <p>
          {isAdmin
            ? t('liveStd.k0341')
            : t('liveStd.k0340')}
        </p>
      }
    />
  )

  const renderTabBar = (items: { key: string; label: string }[], curKey: string) => (
    <div
      style={{
        display: 'flex',
        gap: 5,
        flexWrap: 'wrap',
        marginBottom: 4,
        padding: '4px 6px',
        background: 'var(--bg2)',
        borderRadius: 9,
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

  // 安装状态由 App 的已校验目录提供。管理员也不能在安装或启用前挂载工作台。
  const renderGuarded = (content: ReactNode) =>
    plugin?.enabled && (isAdmin || !plugin.blocked_by_admin) ? content : null

  // 1. 🎬 直播全能运维套件 (6 合 1 · 全部直播能力统一聚合入口)
  if (canonicalId === 'live.ops.suite') {
    const cur = ['monitor', 'push', 'recorder', 'rank', 'lottery', 'webhook'].includes(activeTab) ? activeTab : 'monitor'
    return renderSuiteShell(
      t('liveStd.k0339'),
      t('liveStd.k0338'),
      renderGuarded(
        <>
          {renderTabBar(
            [
              { key: 'monitor', label: t('liveStd.k0337') },
              { key: 'push', label: t('liveStd.k0336') },
              { key: 'recorder', label: t('liveStd.k0335') },
              { key: 'rank', label: t('liveStd.k0334') },
              { key: 'lottery', label: t('liveStd.k0333') },
              { key: 'webhook', label: t('liveStd.k0332') },
            ],
            cur,
          )}
          {keepTab('monitor', cur, <LazySlot><Rooms /></LazySlot>)}
          {keepTab('push', cur, <LazySlot><Live /></LazySlot>)}
          {keepTab('recorder', cur, <LazySlot><Recordings /></LazySlot>)}
          {keepTab(
            'rank',
            cur,
            <div>
              <div style={{ display: 'flex', gap: 8, marginBottom: 10 }}>
                <Button size="sm" kind={rankSubTab === 'live' ? 'primary' : 'ghost'} onClick={() => switchRankSubTab('live')}>
                  {t('liveStd.k0331')}
                </Button>
                <Button size="sm" kind={rankSubTab === 'cross' ? 'primary' : 'ghost'} onClick={() => switchRankSubTab('cross')}>
                  {t('liveStd.k0330')}
                </Button>
              </div>
              {visitedRankSubTabs.live && (
                <KeepAliveTab active={rankSubTab === 'live'}>
                  <LiveRank embedded />
                </KeepAliveTab>
              )}
              {visitedRankSubTabs.cross && (
                <KeepAliveTab active={rankSubTab === 'cross'}>
                  <Rank />
                </KeepAliveTab>
              )}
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
      ),
    )
  }

  // 2. 📊 电商带货与数据洞察 (6 合 1)
  if (canonicalId === 'commerce.insights.suite') {
    const cur = ['cart', 'analytics', 'creator', 'reports', 'discover', 'merchant'].includes(activeTab) ? activeTab : 'cart'
    return renderSuiteShell(
      t('liveStd.k0329'),
      t('liveStd.k0328'),
      renderGuarded(
        <>
          {renderTabBar(
            [
              { key: 'cart', label: t('liveStd.k0327') },
              { key: 'analytics', label: t('liveStd.k0326') },
              { key: 'creator', label: t('liveStd.k0325') },
              { key: 'reports', label: t('liveStd.k0324') },
              { key: 'discover', label: t('liveStd.k0323') },
              { key: 'merchant', label: t('liveStd.k0322') },
            ],
            cur,
          )}
          {keepTab('cart', cur, <LazySlot><LiveCartRanker /></LazySlot>)}
          {keepTab('analytics', cur, <LazySlot><Analytics /></LazySlot>)}
          {keepTab('creator', cur, <LazySlot><CreatorInsights /></LazySlot>)}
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
      ),
    )
  }

  // 3. 🎯 抖音私域互动获客 (2 合 1)
  if (canonicalId === 'douyin.engagement.suite') {
    const cur = ['audience', 'comment'].includes(activeTab) ? activeTab : 'audience'
    return renderSuiteShell(
      t('liveStd.k0321'),
      t('liveStd.k0320'),
      renderGuarded(
        <>
          {renderTabBar(
            [
              { key: 'audience', label: t('liveStd.k0319') },
              { key: 'comment', label: t('liveStd.k0318') },
            ],
            cur,
          )}
          {keepTab('audience', cur, <LazySlot><AudienceMessengerTab /></LazySlot>)}
          {keepTab('comment', cur, <LazySlot><CommentAI embedded={true} /></LazySlot>)}
        </>,
      ),
    )
  }

  // 4. 📡 线索雷达与 AI 外呼中心 (2 合 1)
  if (canonicalId === 'growth.outbound.suite') {
    const cur = ['radar', 'outbound'].includes(activeTab) ? activeTab : 'radar'
    return renderSuiteShell(
      t('liveStd.k0317'),
      t('liveStd.k0316'),
      renderGuarded(
        <>
          {renderTabBar(
            [
              { key: 'radar', label: t('liveStd.k0315') },
              { key: 'outbound', label: t('liveStd.k0314') },
            ],
            cur,
          )}
          {keepTab('radar', cur, <LazySlot><LeadGrowthCenter embedded /></LazySlot>)}
          {keepTab('outbound', cur, <LazySlot><OutboundCenter embedded /></LazySlot>)}
        </>,
      ),
    )
  }

  // 5. 🤖 AI 反代网关中心 (统一聚合出口 + Claude / Mistral / DeepSeek / Muse 各自独立号池管理 + 全通道历史任务追踪)
  if (canonicalId === 'ai.proxy.hub') {
    const cur = ['unified', 'claude', 'mistral', 'deepseek', 'muse', 'history'].includes(activeTab) ? activeTab : 'unified'
    return renderSuiteShell(
      t('liveStd.k0313'),
      t('liveStd.k0312'),
      renderGuarded(
        <>
          {renderTabBar(
            [
              { key: 'unified', label: t('liveStd.k0311') },
              { key: 'claude', label: t('liveStd.k0310') },
              { key: 'mistral', label: t('liveStd.k0309') },
              { key: 'deepseek', label: t('liveStd.k0308') },
              { key: 'muse', label: t('liveStd.k0307') },
              { key: 'history', label: t('liveStd.k0306') },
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
                title={t('liveStd.k0305')}
                subtitle={t('liveStd.k0304')}
              />
            </LazySlot>,
          )}
        </>,
      ),
    )
  }

  // 6. 🎬 AI 自动剪辑工坊 (全平台 3 合 1：智能剪辑工作台 + 直播无人值守全自动 + 工程与渲染历史)
  if (canonicalId === 'video.auto.editor') {
    const cur = ['autopilot', 'studio', 'motion', 'projects'].includes(activeTab) ? activeTab : 'autopilot'
    const openInStudio = (pid: string) => {
      setSelectedProjectId(pid)
      setProjectLoadNonce((n) => n + 1)
      setActiveTab('studio')
      setVisitedTabs((prev) => {
        const k = `${canonicalId}:studio`
        return prev[k] ? prev : { ...prev, [k]: true }
      })
      setSearchParams((prev) => {
        const n = new URLSearchParams(prev)
        n.set('tab', 'studio')
        if (pid) n.set('project_id', pid)
        else n.delete('project_id')
        return n
      }, { replace: true })
    }
    return renderSuiteShell(
      t('liveStd.k0303'),
      t('liveStd.k0302'),
      renderGuarded(
        <>
          {renderTabBar(
            [
              { key: 'studio', label: t('liveStd.k0301') },
              { key: 'motion', label: t('liveStd.motion.tab') },
              { key: 'autopilot', label: t('liveStd.k0300') },
              { key: 'projects', label: t('liveStd.k0299') },
            ],
            cur,
          )}
          {keepTab(
            'studio',
            cur,
            <LazySlot>
              <AutoEditWorkbench
                embedded
                projectIdToLoad={selectedProjectId}
                loadNonce={projectLoadNonce}
              />
            </LazySlot>,
          )}
          {keepTab('motion', cur, <LazySlot><AutoEditMotionTab /></LazySlot>)}
          {keepTab(
            'autopilot',
            cur,
            <LazySlot>
              <AutoEditAutopilotTab onOpenProject={openInStudio} />
            </LazySlot>,
          )}
          {keepTab(
            'projects',
            cur,
            <LazySlot>
              <AutoEditProjectsTab onOpenProject={openInStudio} />
            </LazySlot>,
          )}
        </>,
      ),
    )
  }

  // 7. 🖼️ 商品图片批处理工坊 (全平台通用插件：智能压缩/体积预估/批量水印/调色)
  if (canonicalId === 'media.image.toolkit') {
    return renderSuiteShell(
      pluginDisplayName(plugin || { plugin_id: 'media.image.toolkit' }),
      pluginDisplayDescription(plugin || { plugin_id: 'media.image.toolkit' }),
      renderGuarded(
        <LazySlot>
          <ImageToolkitWorkbench />
        </LazySlot>,
      ),
    )
  }

  // 8. 🛍️ 抖音抖店与千川投流套件 (抖音专属插件：抖店商品库挂车规则 + 千川投流与 ROI 复盘)
  if (canonicalId === 'douyin.ecommerce.suite') {
    return renderSuiteShell(
      pluginDisplayName(plugin || { plugin_id: 'douyin.ecommerce.suite' }),
      pluginDisplayDescription(plugin || { plugin_id: 'douyin.ecommerce.suite' }),
      renderGuarded(
        <LazySlot>
          <DouyinEcommerceSuiteTab />
        </LazySlot>,
      ),
    )
  }

  // 通用声明式 UI 面板页面（支持第三方导入/自定义插件）
  const panels = panelKeys(plugin?.ui_panels)
  const selectedPanel = panels.includes(activeTab) ? activeTab : panels[0]
  return renderSuiteShell(
    pluginDisplayName(plugin || { plugin_id: canonicalId }),
    pluginDisplayDescription(plugin || { plugin_id: canonicalId }) || t('liveStd.k0297', { v0: plugin?.version ?? '1.0.0', v1: plugin?.author ?? t('liveStd.k0298') }),
    renderGuarded(
      <div className="plugin-workbench-card" style={{ padding: 16, gap: 12 }}>
        {panels.length > 1 && renderTabBar(panels.map((key) => ({ key, label: pluginPanelTitle(canonicalId, key) })), selectedPanel)}
        {selectedPanel ? (
          <LazySlot>
            <PanelViewer key={selectedPanel} pluginId={plugin?.plugin_id || canonicalId} panelKey={selectedPanel} />
          </LazySlot>
        ) : <div className="muted hint">{t('plugin.detail.no_panels')}</div>}
      </div>,
    ),
  )
}
