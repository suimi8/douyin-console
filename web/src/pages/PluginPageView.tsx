import { useState } from 'react'
import { api, useQuery } from '../api'
import { Page, Button } from '../components/ui'
import AudienceMessengerTab from '../components/AudienceMessengerTab'
import LiveCartRanker from '../components/LiveCartRanker'
import Analytics from './Analytics'
import Live from './Live'
import LiveRank from './LiveRank'
import Rank from './Rank'
import Recordings from './Recordings'
import Discover from './Discover'
import CommentAI from './CommentAI'
import AIReports from './AIReports'
import DanmakuLotteryView from '../components/DanmakuLotteryView'
import { PanelViewer } from './Plugins'

export interface InstalledPluginRecord {
  plugin_id: string
  name?: string
  version?: string
  author?: string
  description?: string
  enabled?: boolean
  ui_panels?: string[]
}

export default function PluginPageView(props: { pluginId: string }) {
  const { pluginId } = props
  const [busy, setBusy] = useState(false)
  const [activeTab, setActiveTab] = useState<string>('default')

  const q = useQuery<{ plugins?: InstalledPluginRecord[] }>(
    () => api.get<{ plugins?: InstalledPluginRecord[] }>('/api/plugins'),
    [pluginId],
  )

  const plugin = (q.data?.plugins ?? []).find(
    (p) =>
      p.plugin_id === pluginId ||
      p.plugin_id === pluginId.replace(/-/g, '.') ||
      p.plugin_id === pluginId.replace(/\./g, '-'),
  )

  const toggleEnable = async () => {
    const targetId = plugin?.plugin_id || pluginId
    setBusy(true)
    try {
      const act = plugin?.enabled ? 'disable' : 'enable'
      await api.post(`/api/plugins/${encodeURIComponent(targetId)}/${act}`)
      window.dispatchEvent(new CustomEvent('plugin:changed'))
      q.reload()
    } finally {
      setBusy(false)
    }
  }

  const pId = pluginId.toLowerCase()
  const isAudienceMessenger = pId.includes('audience') || pId.includes('messenger')
  const isCartRanker = pId.includes('cart') || pId.includes('ranker')
  const isLiveRankCast = (pId.includes('rank') && pId.includes('cast')) || pId === 'live.rank.cast' || pId === 'live-rank-cast'
  const isLiveRecorder = pId.includes('recorder')
  const isLiveDirectPush = pId.includes('push') || pId.includes('direct')
  const isTrendingDiscover = pId.includes('discover') || pId.includes('trending')
  const isCommentAI = pId.includes('comment')
  const isAIReports = (pId.includes('analytics') && pId.includes('report')) || pId === 'ai.analytics.report' || pId === 'ai-analytics-report'
  const isDanmakuLottery = pId.includes('lottery') || pId.includes('danmaku') || pId === 'danmaku.lottery' || pId === 'danmaku-lottery'

  const panels = plugin?.ui_panels ?? []
  const firstPanel = panels[0] || 'overview'

  const renderDisabledBanner = () => {
    if (plugin && !plugin.enabled) {
      return (
        <div
          style={{
            background: 'var(--bg-warn, #fffbe6)',
            border: '1px solid var(--border-warn, #ffe58f)',
            padding: '10px 16px',
            borderRadius: 8,
            marginBottom: 14,
            fontSize: 13,
            color: 'var(--text-warn, #d48806)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}
        >
          <span>⚠️ 该插件当前处于停用状态。启用后即可正常使用其所有功能。</span>
          <Button size="sm" kind="primary" busy={busy} onClick={toggleEnable}>
            立即启用
          </Button>
        </div>
      )
    }
    return null
  }

  const actionsNode = plugin && (
    <Button
      size="sm"
      kind={plugin.enabled ? 'ghost' : 'primary'}
      busy={busy}
      onClick={toggleEnable}
    >
      {plugin.enabled ? '停用此插件' : '立即启用'}
    </Button>
  )

  // 1. 直播间获客群发专属独立工作台
  if (isAudienceMessenger) {
    return (
      <Page fullWidth title="🎯 直播间在线观众获客与批量私信" actions={actionsNode}>
        {renderDisabledBanner()}
        <AudienceMessengerTab />
      </Page>
    )
  }

  // 2. 直播小黄车全量商品销量排行与带货分析专属工作台
  if (isCartRanker) {
    return (
      <Page fullWidth title="🛒 直播小黄车全量商品销量与排行榜" actions={actionsNode}>
        {renderDisabledBanner()}
        <div style={{ display: 'flex', gap: 8, marginBottom: 14 }}>
          <Button
            size="sm"
            kind={activeTab === 'analytics' ? 'ghost' : 'primary'}
            onClick={() => setActiveTab('default')}
          >
            小黄车销量榜单
          </Button>
          <Button
            size="sm"
            kind={activeTab === 'analytics' ? 'primary' : 'ghost'}
            onClick={() => setActiveTab('analytics')}
          >
            带货运营综合分析
          </Button>
        </div>
        {activeTab === 'analytics' ? <Analytics /> : <LiveCartRanker />}
      </Page>
    )
  }

  // 3. 直播人气榜投屏与 TTS 播报专属工作台
  if (isLiveRankCast) {
    return (
      <Page fullWidth title="🏆 直播人气榜投屏与 TTS 播报" actions={actionsNode}>
        {renderDisabledBanner()}
        <div style={{ display: 'flex', gap: 8, marginBottom: 14 }}>
          <Button
            size="sm"
            kind={activeTab === 'cross' ? 'ghost' : 'primary'}
            onClick={() => setActiveTab('default')}
          >
            实时人气榜与大屏投屏
          </Button>
          <Button
            size="sm"
            kind={activeTab === 'cross' ? 'primary' : 'ghost'}
            onClick={() => setActiveTab('cross')}
          >
            跨房间横向大盘
          </Button>
        </div>
        {activeTab === 'cross' ? <Rank /> : <LiveRank />}
      </Page>
    )
  }

  // 4. 直播全自动录制与切片归档专属工作台
  if (isLiveRecorder) {
    return (
      <Page fullWidth title="📹 直播全自动录制与切片归档" actions={actionsNode}>
        {renderDisabledBanner()}
        <Recordings />
      </Page>
    )
  }

  // 5. 直播伴侣推流与一键开播专属工作台
  if (isLiveDirectPush) {
    return (
      <Page fullWidth title="🚀 直播伴侣推流与一键开播" actions={actionsNode}>
        {renderDisabledBanner()}
        <Live />
      </Page>
    )
  }

  // 6. 全网热点与爆款创作雷达专属工作台
  if (isTrendingDiscover) {
    return (
      <Page fullWidth title="🔥 全网热点与爆款创作雷达" actions={actionsNode}>
        {renderDisabledBanner()}
        <Discover />
      </Page>
    )
  }

  // 7. 评论区 AI 智能获客与自动回复专属工作台
  if (isCommentAI) {
    return (
      <Page fullWidth title="💬 评论区 AI 智能获客与自动回复" actions={actionsNode}>
        {renderDisabledBanner()}
        <CommentAI embedded={true} />
      </Page>
    )
  }

  // 8. AI 直播带货全维复盘周报专属工作台
  if (isAIReports) {
    return (
      <Page fullWidth title="📊 AI 直播带货全维复盘周报" actions={actionsNode}>
        {renderDisabledBanner()}
        <AIReports />
      </Page>
    )
  }

  // 9. 直播间弹幕抽奖与互动竞猜专属独立工作台
  if (isDanmakuLottery) {
    return (
      <Page fullWidth title="🎁 直播间弹幕抽奖与开奖守护" actions={actionsNode}>
        {renderDisabledBanner()}
        <DanmakuLotteryView />
      </Page>
    )
  }

  // 9. 通用声明式 UI 面板页面（支持 16688 商家对接、弹幕抽奖助手、Webhook机器人等）
  return (
    <Page fullWidth title={plugin?.name || pluginId} actions={actionsNode}>
      {renderDisabledBanner()}
      <div className="plugin-workbench-card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span style={{ fontSize: 22 }}>🧩</span>
            <h2 style={{ margin: 0, fontSize: 18, fontWeight: 800, color: 'var(--fg)' }}>
              {plugin?.name || pluginId}
            </h2>
            <span className="plugin-tag-pill">
              官方插件 · {plugin?.plugin_id || pluginId}
            </span>
          </div>
        </div>
        <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)' }}>
          {plugin?.description || `版本: v${plugin?.version ?? '1.0.0'} · 作者: ${plugin?.author ?? '官方'}`}
        </p>
        <div style={{ borderTop: '1px solid var(--line)', paddingTop: 16 }}>
          <PanelViewer pluginId={plugin?.plugin_id || pluginId} panelKey={firstPanel} />
        </div>
      </div>
    </Page>
  )
}
