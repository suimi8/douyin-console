import React, { useCallback, useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../api'
import { useLang } from '../i18n'
import { tNO } from '../i18n/notifyOvernight'
import { HelpTipPopover } from './HelpTip'

export interface ConsoleNotificationItem {
  id: string
  level: 'info' | 'success' | 'warn' | 'error'
  category: string
  title: string
  message: string
  is_read: boolean
  created_at: number
}

export interface NotifyChannelItem {
  id: string
  channel_type: 'wecom' | 'dingtalk' | 'feishu' | 'webhook'
  name: string
  webhook_url: string
  enabled: boolean
  events: string[]
  min_level?: 'info' | 'warn' | 'error'
}

const DEFAULT_CATEGORIES = [
  'publish',
  'risk_control',
  'auto_edit',
  'live',
  'parse_collect',
  'engagement',
  'growth_outbound',
  'ecommerce',
  'ai_proxy',
  'analytics',
  'media_assets',
  'account_system',
  'system',
] as const

export const NotificationCenterDrawer: React.FC = () => {
  const [lang] = useLang()
  const tr = (k: string) => tNO(lang, k)

  const [open, setOpen] = useState(false)
  const [tab, setTab] = useState<'feed' | 'channels'>('feed')
  const [unreadOnly, setUnreadOnly] = useState(false)
  const [filterCategory, setFilterCategory] = useState('')
  const [filterLevel, setFilterLevel] = useState('')
  const [categories, setCategories] = useState<string[]>([...DEFAULT_CATEGORIES])
  const [items, setItems] = useState<ConsoleNotificationItem[]>([])
  const [unreadCount, setUnreadCount] = useState(0)
  const [channels, setChannels] = useState<NotifyChannelItem[]>([])
  const [statusMsg, setStatusMsg] = useState('')
  const [loading, setLoading] = useState(false)

  const [chType, setChType] = useState<'wecom' | 'dingtalk' | 'feishu' | 'webhook'>('wecom')
  const [chName, setChName] = useState('')
  const [chUrl, setChUrl] = useState('')
  const [chMinLevel, setChMinLevel] = useState<'info' | 'warn' | 'error'>('info')
  const [chSelectedCategories, setChSelectedCategories] = useState<string[]>([])
  const [chEnabled, setChEnabled] = useState(true)

  const loadFeed = useCallback(async () => {
    try {
      const params: Record<string, any> = { unread_only: unreadOnly, limit: 50 }
      if (filterCategory) params.category = filterCategory
      if (filterLevel) params.level = filterLevel
      const res = await api.get<{ ok: boolean; items: ConsoleNotificationItem[]; unread_count: number }>(
        '/api/notifications',
        params,
      )
      setItems(Array.isArray(res?.items) ? res.items : [])
      setUnreadCount(Number(res?.unread_count || 0))
    } catch {
      // ignore unauthenticated or transient errors
    }
  }, [unreadOnly, filterCategory, filterLevel])

  const loadCategories = useCallback(async () => {
    try {
      const res = await api.get<{ ok: boolean; categories?: Array<{ key: string }> }>('/api/notifications/categories')
      if (Array.isArray(res?.categories) && res.categories.length > 0) {
        setCategories(res.categories.map((c) => c.key).filter(Boolean))
      }
    } catch {
      // fallback to DEFAULT_CATEGORIES
    }
  }, [])

  const loadChannels = useCallback(async () => {
    try {
      const res = await api.get<{ ok: boolean; items: NotifyChannelItem[] }>('/api/notifications/channels')
      setChannels(Array.isArray(res?.items) ? res.items : [])
    } catch {
      // ignore
    }
  }, [])

  useEffect(() => {
    void loadFeed()
  }, [loadFeed])

  useEffect(() => {
    if (open) {
      void loadFeed()
      void loadChannels()
      void loadCategories()
    }
  }, [open, loadFeed, loadChannels, loadCategories])

  const toggleCategory = (cat: string) => {
    setChSelectedCategories((prev) =>
      prev.includes(cat) ? prev.filter((c) => c !== cat) : [...prev, cat],
    )
  }

  const handleMarkRead = async (notificationId?: string) => {
    setLoading(true)
    try {
      const res = await api.post<{ ok: boolean; unread_count: number }>('/api/notifications/read', {
        notification_id: notificationId ?? null,
      })
      setUnreadCount(Number(res?.unread_count || 0))
      await loadFeed()
    } catch (e: any) {
      setStatusMsg(String(e?.message || e))
    } finally {
      setLoading(false)
    }
  }

  const handleSaveChannel = async (e: React.FormEvent) => {
    e.preventDefault()
    setLoading(true)
    setStatusMsg('')
    try {
      await api.post('/api/notifications/channels', {
        channel_type: chType,
        name: chName.trim() || `${chType}-bot`,
        webhook_url: chUrl.trim(),
        enabled: chEnabled,
        events: chSelectedCategories,
        min_level: chMinLevel,
      })
      setChName('')
      setChUrl('')
      setChSelectedCategories([])
      setChMinLevel('info')
      setStatusMsg('OK')
      await loadChannels()
    } catch (err: any) {
      setStatusMsg(String(err?.message || err))
    } finally {
      setLoading(false)
    }
  }

  const handleTestChannel = async (id: string) => {
    setLoading(true)
    setStatusMsg('')
    try {
      const res = await api.post<{ ok: boolean; detail?: string }>(`/api/notifications/channels/${id}/test`, {})
      setStatusMsg(res?.ok ? `OK: ${res?.detail || 'sent'}` : `ERR: ${res?.detail || 'failed'}`)
    } catch (err: any) {
      setStatusMsg(String(err?.message || err))
    } finally {
      setLoading(false)
    }
  }

  const handleDeleteChannel = async (id: string) => {
    setLoading(true)
    try {
      await api.del(`/api/notifications/channels/${id}`)
      await loadChannels()
    } catch (err: any) {
      setStatusMsg(String(err?.message || err))
    } finally {
      setLoading(false)
    }
  }

  return (
    <>
      <button
        type="button"
        className="topbar-btn"
        title={tr('notifyHub.drawerTitle')}
        aria-label={tr('notifyHub.bellAria')}
        onClick={() => setOpen(true)}
        style={{ position: 'relative', display: 'inline-flex', alignItems: 'center', gap: 4 }}
      >
        <span aria-hidden="true">🔔</span>
        {unreadCount > 0 && (
          <span style={{ position: 'absolute', top: -4, right: -4, background: '#e11d48', color: '#fff', borderRadius: 999, padding: '0 5px', fontSize: 10, fontWeight: 700, lineHeight: '16px', minWidth: 16, textAlign: 'center' }}>
            {unreadCount > 99 ? '99+' : unreadCount}
          </span>
        )}
      </button>
      {open && typeof document !== 'undefined' && createPortal(
        <div
          style={{ position: 'fixed', inset: 0, zIndex: 1200, background: 'rgba(15, 23, 42, 0.42)', backdropFilter: 'blur(2px)', display: 'flex', justifyContent: 'flex-end' }}
          onClick={() => setOpen(false)}
        >
          <aside
            style={{
              width: 'min(480px, 94vw)',
              height: '100vh',
              background: 'var(--surface, var(--card, #ffffff))',
              color: 'var(--text, #0f172a)',
              borderLeft: '1px solid var(--border, rgba(148, 163, 184, 0.28))',
              boxShadow: '-8px 0 32px rgba(15, 23, 42, 0.18)',
              padding: 18,
              overflowY: 'auto',
              display: 'flex',
              flexDirection: 'column',
              gap: 12,
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 700, fontSize: 16 }}>
                <span>{tr('notifyHub.drawerTitle')}</span>
                <HelpTipPopover
                  size="md"
                  title={tr('notifyHub.help.drawerTitle')}
                  items={[
                    tr('notifyHub.help.drawerWhat'),
                    tr('notifyHub.help.drawerHow'),
                    tr('notifyHub.help.drawerPre'),
                    tr('notifyHub.help.drawerNote'),
                  ]}
                />
              </div>
              <button type="button" onClick={() => setOpen(false)}>{tr('notifyHub.close')}</button>
            </div>

            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" onClick={() => setTab('feed')} style={{ fontWeight: tab === 'feed' ? 700 : 400 }}>
                {tr('notifyHub.tabFeed')} ({unreadCount})
              </button>
              <button type="button" onClick={() => setTab('channels')} style={{ fontWeight: tab === 'channels' ? 700 : 400 }}>
                {tr('notifyHub.tabChannels')} ({channels.length})
              </button>
            </div>

            {statusMsg && <div style={{ fontSize: 12, opacity: 0.9 }}>{statusMsg}</div>}

            {tab === 'feed' ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                  <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 600 }}>
                    <span>{tr('notifyHub.feedTitle')}</span>
                    <HelpTipPopover
                      size="sm"
                      title={tr('notifyHub.help.feedTitle')}
                      items={[
                        tr('notifyHub.help.feedWhat'),
                        tr('notifyHub.help.feedHow'),
                        tr('notifyHub.help.feedPre'),
                        tr('notifyHub.help.feedNote'),
                      ]}
                    />
                  </div>
                  <div style={{ display: 'flex', gap: 6 }}>
                    <button type="button" onClick={() => setUnreadOnly((v) => !v)}>
                      {unreadOnly ? tr('notifyHub.filterUnread') : tr('notifyHub.filterAll')}
                    </button>
                    <button type="button" disabled={loading || unreadCount === 0} onClick={() => void handleMarkRead()}>
                      {tr('notifyHub.markAllRead')}
                    </button>
                  </div>
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <label style={{ fontSize: 12, flex: 1, minWidth: 140 }}>
                    {tr('notifyHub.filterCategory')}
                    <select
                      aria-label={tr('notifyHub.filterCategory')}
                      value={filterCategory}
                      onChange={(e) => setFilterCategory(e.target.value)}
                      style={{ width: '100%' }}
                    >
                      <option value="">{tr('notifyHub.cat.all')}</option>
                      {categories.map((cat) => (
                        <option key={cat} value={cat}>{tr(`notifyHub.cat.${cat}`)}</option>
                      ))}
                    </select>
                  </label>
                  <label style={{ fontSize: 12, flex: 1, minWidth: 120 }}>
                    {tr('notifyHub.filterLevel')}
                    <select
                      aria-label={tr('notifyHub.filterLevel')}
                      value={filterLevel}
                      onChange={(e) => setFilterLevel(e.target.value)}
                      style={{ width: '100%' }}
                    >
                      <option value="">{tr('notifyHub.level.all')}</option>
                      <option value="info">{tr('notifyHub.level.info')}</option>
                      <option value="success">{tr('notifyHub.level.success')}</option>
                      <option value="warn">{tr('notifyHub.level.warn')}</option>
                      <option value="error">{tr('notifyHub.level.error')}</option>
                    </select>
                  </label>
                </div>
                {items.length === 0 ? (
                  <div style={{ opacity: 0.7, fontSize: 13 }}>{tr('notifyHub.emptyFeed')}</div>
                ) : (
                  items.map((item) => (
                    <div key={item.id} style={{ border: '1px solid rgba(148,163,184,0.25)', borderRadius: 8, padding: 10, opacity: item.is_read ? 0.7 : 1 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 13, fontWeight: 600 }}>
                        <span>[{item.level.toUpperCase()}] [{tr(`notifyHub.cat.${item.category}`)}] {item.title}</span>
                        {!item.is_read && (
                          <button type="button" onClick={() => void handleMarkRead(item.id)}>{tr('notifyHub.markRead')}</button>
                        )}
                      </div>
                      <div style={{ fontSize: 12, marginTop: 4, opacity: 0.9 }}>{item.message}</div>
                    </div>
                  ))
                )}
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 600 }}>
                  <span>{tr('notifyHub.channelsTitle')}</span>
                  <HelpTipPopover
                    size="sm"
                    title={tr('notifyHub.help.channelsTitle')}
                    items={[
                      tr('notifyHub.help.channelsWhat'),
                      tr('notifyHub.help.channelsHow'),
                      tr('notifyHub.help.channelsPre'),
                      tr('notifyHub.help.channelsNote'),
                    ]}
                  />
                </div>
                <form onSubmit={(e) => void handleSaveChannel(e)} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <label style={{ fontSize: 12 }}>
                    {tr('notifyHub.channelType')}
                    <select value={chType} onChange={(e) => setChType(e.target.value as any)} style={{ width: '100%' }}>
                      <option value="wecom">{tr('notifyHub.type.wecom')}</option>
                      <option value="dingtalk">{tr('notifyHub.type.dingtalk')}</option>
                      <option value="feishu">{tr('notifyHub.type.feishu')}</option>
                      <option value="webhook">{tr('notifyHub.type.webhook')}</option>
                    </select>
                  </label>
                  <label style={{ fontSize: 12 }}>
                    {tr('notifyHub.channelName')}
                    <input value={chName} onChange={(e) => setChName(e.target.value)} style={{ width: '100%' }} />
                  </label>
                  <label style={{ fontSize: 12 }}>
                    {tr('notifyHub.channelUrl')}
                    <input value={chUrl} onChange={(e) => setChUrl(e.target.value)} required style={{ width: '100%' }} placeholder="https://..." />
                  </label>
                  <div style={{ border: '1px solid rgba(148,163,184,0.25)', borderRadius: 8, padding: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, fontWeight: 600 }}>
                      <span>{tr('notifyHub.channelSubFilterTitle')}</span>
                      <HelpTipPopover
                        size="sm"
                        title={tr('notifyHub.help.subFilterTitle')}
                        items={[
                          tr('notifyHub.help.subFilterWhat'),
                          tr('notifyHub.help.subFilterHow'),
                          tr('notifyHub.help.subFilterPre'),
                          tr('notifyHub.help.subFilterNote'),
                        ]}
                      />
                    </div>
                    <label style={{ fontSize: 12 }}>
                      {tr('notifyHub.channelMinLevel')}
                      <select
                        aria-label={tr('notifyHub.channelMinLevel')}
                        value={chMinLevel}
                        onChange={(e) => setChMinLevel(e.target.value as 'info' | 'warn' | 'error')}
                        style={{ width: '100%' }}
                      >
                        <option value="info">{tr('notifyHub.level.info')}</option>
                        <option value="warn">{tr('notifyHub.level.warn')}</option>
                        <option value="error">{tr('notifyHub.level.error')}</option>
                      </select>
                    </label>
                    <div style={{ fontSize: 11, opacity: 0.75 }}>{tr('notifyHub.channelAllCategories')}</div>
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 4 }}>
                      {categories.map((cat) => (
                        <label key={cat} style={{ fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                          <input
                            type="checkbox"
                            checked={chSelectedCategories.includes(cat)}
                            onChange={() => toggleCategory(cat)}
                          />
                          <span>{tr(`notifyHub.cat.${cat}`)}</span>
                        </label>
                      ))}
                    </div>
                  </div>
                  <label style={{ fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                    <input type="checkbox" checked={chEnabled} onChange={(e) => setChEnabled(e.target.checked)} />
                    <span>{tr('notifyHub.channelEnabled')}</span>
                  </label>
                  <button type="submit" disabled={loading}>{tr('notifyHub.saveChannel')}</button>
                </form>

                {channels.length === 0 ? (
                  <div style={{ opacity: 0.7, fontSize: 13 }}>{tr('notifyHub.emptyChannels')}</div>
                ) : (
                  channels.map((ch) => (
                    <div key={ch.id} style={{ border: '1px solid rgba(148,163,184,0.25)', borderRadius: 8, padding: 10 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                        <strong style={{ fontSize: 13 }}>[{ch.channel_type}] {ch.name}</strong>
                        <div style={{ display: 'flex', gap: 6 }}>
                          <button type="button" disabled={loading} onClick={() => void handleTestChannel(ch.id)}>
                            {tr('notifyHub.testChannel')}
                          </button>
                          <button type="button" disabled={loading} onClick={() => void handleDeleteChannel(ch.id)}>
                            {tr('notifyHub.deleteChannel')}
                          </button>
                        </div>
                      </div>
                      <div style={{ fontSize: 11, opacity: 0.75, wordBreak: 'break-all', marginTop: 4 }}>{ch.webhook_url}</div>
                      <div style={{ fontSize: 11, opacity: 0.85, marginTop: 4 }}>
                        {tr('notifyHub.channelMinLevelBadge')}: {(ch.min_level || 'info').toUpperCase()} ·{' '}
                        {ch.events && ch.events.length > 0
                          ? ch.events.map((ev) => tr(`notifyHub.cat.${ev}`)).join(', ')
                          : tr('notifyHub.channelAllBadge')}
                      </div>
                    </div>
                  ))
                )}
              </div>
            )}
          </aside>
        </div>,
        document.body,
      )}
    </>
  )
}

export default NotificationCenterDrawer
