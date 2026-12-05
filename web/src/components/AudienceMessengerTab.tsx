import { useState, useEffect, useMemo, useCallback } from 'react'
import { api } from '../api'
import { useAccount } from '../AccountContext'
import { Button, Card, Badge, Stack, Input, Select, Textarea } from './ui'

export interface AudienceUser {
  rank: number
  user_id: string
  sec_uid: string
  nickname: string
  avatar_thumb: string
  display_id: string
  pay_level: number
  fans_club_name: string
  fans_level: number
  is_follower: boolean
  is_following: boolean
  ticket_count: number
  score: number
}

export interface RoomInfo {
  room_id: string
  anchor_id: string
  anchor_name: string
  title: string
  user_count: number
  cover: string
  audience_fetched: number
  fetched_at: string
}

export interface ActiveRoom {
  room_id: string
  web_rid?: string
  title: string
  anchor_id: string
  anchor_name: string
  avatar?: string
  cover?: string
  user_count: number
  category?: string
}

export interface DispatchLog {
  user_id: string
  nickname: string
  text: string
  status: 'SUCCESS' | 'DRY_RUN' | 'FAILED'
  ok: boolean
  error: string
  time: string
}

export default function AudienceMessengerTab() {
  const { accounts, activeAccount } = useAccount()

  // 1. 直播间输入与推荐
  const [roomInput, setRoomInput] = useState<string>('7705382707588762377')
  const [activeRooms, setActiveRooms] = useState<ActiveRoom[]>([])
  const [loadingRooms, setLoadingRooms] = useState<boolean>(false)

  // 2. 观众列表与房间元数据
  const [fetchingAudience, setFetchingAudience] = useState<boolean>(false)
  const [roomInfo, setRoomInfo] = useState<RoomInfo | null>(null)
  const [audienceList, setAudienceList] = useState<AudienceUser[]>([])
  const [errorMsg, setErrorMsg] = useState<string>('')

  // 3. 选择与过滤状态
  const [selectedUserIds, setSelectedUserIds] = useState<Set<string>>(new Set())
  const [filterKeyword, setFilterKeyword] = useState<string>('')
  const [minPayLevel, setMinPayLevel] = useState<string>('0')
  const [fansOnly, setFansOnly] = useState<boolean>(false)

  // 4. 私信群发配置
  const [template, setTemplate] = useState<string>(
    '嗨，{nickname}！在直播间看到你也是主播粉丝，你消费等级都 Lv.{pay_level} 啦好厉害，关注交个朋友呀！'
  )
  const [selectedAccountId, setSelectedAccountId] = useState<string>(activeAccount?.account_id || '')
  const [intervalSeconds, setIntervalSeconds] = useState<string>('2.0')
  const [dryRun, setDryRun] = useState<boolean>(true)

  // 5. 发送进度与审计流水
  const [isSending, setIsSending] = useState<boolean>(false)
  const [dispatchLogs, setDispatchLogs] = useState<DispatchLog[]>([])
  const [batchSummary, setBatchSummary] = useState<{ total: number; success: number; fail: number } | null>(null)

  // 同步当前激活账号
  useEffect(() => {
    if (activeAccount?.account_id && !selectedAccountId) {
      setSelectedAccountId(activeAccount.account_id)
    }
  }, [activeAccount, selectedAccountId])

  // 拉取当前活跃开播房间
  const loadActiveRooms = useCallback(async () => {
    setLoadingRooms(true)
    try {
      const res = await api.post<{ ok: boolean; data?: { rooms?: ActiveRoom[] } }>(
        '/api/plugins/douyin.engagement.suite/action/get_active_rooms',
        {}
      )
      const list = res.data?.rooms || []
      setActiveRooms(list)
    } catch (err: any) {
      console.warn('获取活跃房间失败:', err)
    } finally {
      setLoadingRooms(false)
    }
  }, [])

  useEffect(() => {
    loadActiveRooms()
  }, [loadActiveRooms])

  // 执行抓取观众
  const handleFetchAudience = async (targetRoomId?: string) => {
    const inputVal = targetRoomId || roomInput
    if (!inputVal.trim()) {
      setErrorMsg('请输入直播间完整链接或房间号')
      return
    }
    setErrorMsg('')
    setFetchingAudience(true)
    try {
      const res = await api.post<{
        ok: boolean
        error?: string
        data?: {
          room?: RoomInfo
          users?: AudienceUser[]
        }
      }>('/api/plugins/douyin.engagement.suite/action/fetch_audience', {
        room_input: inputVal.trim(),
        account_id: selectedAccountId || undefined,
      })

      if (!res.ok || !res.data) {
        throw new Error(res.error || '提取观众失败，请核验房间号并重试')
      }

      const users = res.data.users || []
      setRoomInfo(res.data.room || null)
      setAudienceList(users)

      // 默认全选前 20 位观众
      const initialSelected = new Set<string>()
      users.slice(0, 20).forEach((u) => initialSelected.add(u.user_id))
      setSelectedUserIds(initialSelected)
    } catch (err: any) {
      setErrorMsg(err.message || '抓取直播间在线观众失败，请检查网络或主播开播状态')
    } finally {
      setFetchingAudience(false)
    }
  }

  // 过滤后的用户列表
  const filteredUsers = useMemo(() => {
    const minLevel = Number(minPayLevel) || 0
    return audienceList.filter((u) => {
      if (filterKeyword) {
        const kw = filterKeyword.toLowerCase()
        const matchNick = u.nickname.toLowerCase().includes(kw)
        const matchUid = u.user_id.toLowerCase().includes(kw)
        if (!matchNick && !matchUid) return false
      }
      if (minLevel > 0 && u.pay_level < minLevel) {
        return false
      }
      if (fansOnly && !u.fans_club_name) {
        return false
      }
      return true
    })
  }, [audienceList, filterKeyword, minPayLevel, fansOnly])

  // 快捷选择控制
  const handleSelectAll = () => {
    const next = new Set<string>(selectedUserIds)
    filteredUsers.forEach((u) => next.add(u.user_id))
    setSelectedUserIds(next)
  }

  const handleInvertSelect = () => {
    const next = new Set<string>()
    filteredUsers.forEach((u) => {
      if (!selectedUserIds.has(u.user_id)) {
        next.add(u.user_id)
      }
    })
    setSelectedUserIds(next)
  }

  const handleClearSelect = () => {
    setSelectedUserIds(new Set())
  }

  const handleSelectHighValueOnly = () => {
    const next = new Set<string>()
    audienceList.forEach((u) => {
      if (u.pay_level >= 10) next.add(u.user_id)
    })
    setSelectedUserIds(next)
  }

  const handleSelectFansOnly = () => {
    const next = new Set<string>()
    audienceList.forEach((u) => {
      if (u.fans_club_name) next.add(u.user_id)
    })
    setSelectedUserIds(next)
  }

  // 点选单个观众行
  const toggleUserSelect = (uid: string) => {
    const next = new Set(selectedUserIds)
    if (next.has(uid)) {
      next.delete(uid)
    } else {
      next.add(uid)
    }
    setSelectedUserIds(next)
  }

  // 单独发送指定用户
  const handleSingleSelect = (u: AudienceUser) => {
    setSelectedUserIds(new Set([u.user_id]))
    const el = document.getElementById('messenger-dispatch-card')
    if (el) el.scrollIntoView({ behavior: 'smooth' })
  }

  // 插入宏变量
  const insertMacro = (macro: string) => {
    setTemplate((prev) => prev + macro)
  }

  // 批量发送 / 试跑
  const handleBatchSend = async () => {
    const targetUsers = audienceList.filter((u) => selectedUserIds.has(u.user_id))
    if (!targetUsers.length) {
      alert('请至少选择一位目标观众！')
      return
    }
    if (!template.trim()) {
      alert('私信模板内容不能为空！')
      return
    }

    const intervalVal = Number(intervalSeconds) || 2.0

    if (!dryRun) {
      const ok = window.confirm(
        `【真实发送警告】\n即将向 ${targetUsers.length} 位在线观众真实发送私信！\n已开启每条 ${intervalVal} 秒流控。\n确定立即执行吗？`
      )
      if (!ok) return
    }

    setIsSending(true)
    setBatchSummary(null)

    try {
      const res = await api.post<{
        ok: boolean
        error?: string
        data?: {
          dry_run: boolean
          total: number
          success_count: number
          fail_count: number
          logs: DispatchLog[]
        }
      }>('/api/plugins/douyin.engagement.suite/action/send_batch', {
        users: targetUsers,
        template,
        account_id: selectedAccountId || undefined,
        interval_s: intervalVal,
        dry_run: dryRun,
      })

      if (!res.ok || !res.data) {
        throw new Error(res.error || '批量发送任务响应异常')
      }

      setDispatchLogs(res.data.logs || [])
      setBatchSummary({
        total: res.data.total,
        success: res.data.success_count,
        fail: res.data.fail_count,
      })
    } catch (err: any) {
      alert('批量发送任务失败: ' + (err.message || err))
    } finally {
      setIsSending(false)
    }
  }

  // 预览第一位选中用户的宏替换结果
  const sampleSelectedUser = useMemo(() => {
    return audienceList.find((u) => selectedUserIds.has(u.user_id)) || audienceList[0]
  }, [audienceList, selectedUserIds])

  const previewMessage = useMemo(() => {
    if (!sampleSelectedUser) return template
    return template
      .replace('{nickname}', sampleSelectedUser.nickname)
      .replace('{昵称}', sampleSelectedUser.nickname)
      .replace('{uid}', sampleSelectedUser.user_id)
      .replace('{pay_level}', String(sampleSelectedUser.pay_level))
      .replace('{消费等级}', String(sampleSelectedUser.pay_level))
      .replace('{fans_club_name}', sampleSelectedUser.fans_club_name || '粉丝团')
      .replace('{粉丝团}', sampleSelectedUser.fans_club_name || '粉丝团')
      .replace('{rank}', String(sampleSelectedUser.rank))
      .replace('{榜单排名}', String(sampleSelectedUser.rank))
  }, [template, sampleSelectedUser])

  return (
    <Stack gap={16} className="audience-messenger-container">
      {/* 顶部总控卡片 (Figure 2 统一规范) */}
      <div className="plugin-workbench-card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: 14 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 24 }}>🎯</span>
              <h2 style={{ margin: 0, fontSize: 18, fontWeight: 800, color: 'var(--fg)' }}>
                直播间在线观众获客与批量私信 (真实数据)
              </h2>
              <span className="plugin-tag-pill">
                官方认证插件 · live.audience.messenger
              </span>
              <span style={{
                padding: '2px 10px',
                borderRadius: 6,
                fontSize: 12,
                fontWeight: 600,
                background: 'rgba(16, 185, 129, 0.15)',
                color: '#059669',
                border: '1px solid rgba(16, 185, 129, 0.3)',
              }}>
                🟢 在线观众真实通道 (实测支持 200+ 人)
              </span>
            </div>
            <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)', lineHeight: 1.5 }}>
              实时抓取抖音直播间全量在线观众榜单 · 多维度透视消费等级与粉丝团 · 智能筛选高价值用户 · 支持模板变量替换与模拟试跑安全批量触达
            </p>
          </div>

          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <button
              type="button"
              className="btn btn-secondary"
              disabled={loadingRooms}
              onClick={loadActiveRooms}
              style={{ fontSize: 12, padding: '7px 14px' }}
            >
              🔄 刷新热门开播
            </button>
          </div>
        </div>

        {/* 全宽交互搜索与抓取条 (Figure 2 标准) */}
        <div style={{
          marginTop: 4,
          paddingTop: 16,
          borderTop: '1px solid var(--line)',
          display: 'flex',
          gap: 10,
          alignItems: 'center',
          width: '100%',
        }}>
          <input
            type="text"
            className="plugin-search-input"
            value={roomInput}
            onChange={(e) => setRoomInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') void handleFetchAudience()
            }}
            placeholder="粘贴直播间分享链接 (如 https://live.douyin.com/7705382707588762377) 或输入 19 位 room_id..."
            disabled={fetchingAudience}
          />
          <button
            type="button"
            className="plugin-action-btn"
            disabled={fetchingAudience || !roomInput.trim()}
            onClick={() => handleFetchAudience()}
          >
            {fetchingAudience ? '⏳ 正在提取在线观众...' : '⚡ 提取在线观众 (200人)'}
          </button>
        </div>

        {/* 快捷推荐主播房间芯片列表 */}
        {activeRooms.length > 0 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 4 }}>
            <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--fg2)' }}>
              ⭐ 当前开播与热门主播 ({activeRooms.length}):
            </span>
            <div style={{ display: 'flex', gap: 10, overflowX: 'auto', paddingBottom: 6 }}>
              {activeRooms.map((r) => (
                <div
                  key={r.room_id}
                  onClick={() => {
                    setRoomInput(r.room_id)
                    handleFetchAudience(r.room_id)
                  }}
                  style={{
                    flex: '0 0 240px',
                    padding: '10px 12px',
                    borderRadius: 8,
                    background: roomInput === r.room_id ? 'rgba(59, 130, 246, 0.12)' : 'var(--bg3)',
                    border: roomInput === r.room_id ? '1px solid var(--accent)' : '1px solid var(--line)',
                    cursor: 'pointer',
                    transition: 'all 0.15s ease',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span
                      style={{
                        width: 8,
                        height: 8,
                        borderRadius: '50%',
                        background: '#22c55e',
                        boxShadow: '0 0 6px #22c55e',
                        display: 'inline-block',
                      }}
                    />
                    <strong style={{ fontSize: 13, color: 'var(--fg)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {r.anchor_name}
                    </strong>
                    <span style={{ fontSize: 11, color: 'var(--accent)', marginLeft: 'auto' }}>
                      {r.category || '直播中'}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 4, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {r.title}
                  </div>
                  <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                    👥 在线: {r.user_count ? r.user_count.toLocaleString() : '火爆'} 人 · 房间号: {r.room_id.slice(-6)}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {errorMsg && (
          <div style={{ padding: '10px 14px', background: 'rgba(239, 68, 68, 0.1)', border: '1px solid rgba(239, 68, 68, 0.25)', borderRadius: 8, color: '#ef4444', fontSize: 13 }}>
            ❌ {errorMsg}
          </div>
        )}
      </div>

      {/* 房间信息展示横幅 */}
          {roomInfo && (
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 16,
                padding: '12px 16px',
                borderRadius: 8,
                background: 'var(--bg-secondary)',
                border: '1px solid var(--border)',
              }}
            >
              {roomInfo.cover ? (
                <img
                  src={roomInfo.cover}
                  alt="cover"
                  style={{ width: 56, height: 56, borderRadius: 8, objectFit: 'cover' }}
                />
              ) : (
                <div
                  style={{
                    width: 56,
                    height: 56,
                    borderRadius: 8,
                    background: '#6366f1',
                    color: '#fff',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    fontSize: '1.5rem',
                  }}
                >
                  🎙️
                </div>
              )}
              <div style={{ flex: 1 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span style={{ fontWeight: 700, fontSize: '1.05rem' }}>{roomInfo.title}</span>
                  <Badge tone="ok">直播进行中</Badge>
                </div>
                <div style={{ fontSize: '0.85rem', color: 'var(--text-muted)', marginTop: 4 }}>
                  主播: <strong style={{ color: 'var(--text)' }}>{roomInfo.anchor_name}</strong> · 房间ID:{' '}
                  <code>{roomInfo.room_id}</code> · 在线人气: {roomInfo.user_count.toLocaleString()} · 提取时间:{' '}
                  {roomInfo.fetched_at}
                </div>
              </div>
              <div style={{ textAlign: 'right' }}>
                <div style={{ fontSize: '1.5rem', fontWeight: 700, color: '#6366f1' }}>
                  {audienceList.length} <span style={{ fontSize: '0.9rem', color: 'var(--text-muted)' }}>人</span>
                </div>
                <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>捕获真实活跃观众</div>
              </div>
            </div>
          )}

      {/* 观众数据透视与表格交互 */}
      {audienceList.length > 0 && (
        <Card title="👥 在线观众名册与多维度画像透视">
          <Stack gap={14}>
            {/* 统计指标与选择工具栏 */}
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <span style={{ fontWeight: 600, fontSize: '0.95rem' }}>
                  已选: <span style={{ color: '#6366f1', fontSize: '1.1rem' }}>{selectedUserIds.size}</span> /{' '}
                  {filteredUsers.length} 人
                </span>
                <Badge tone="neutral">总提取: {audienceList.length} 人</Badge>
                <Badge tone="warn">高净值 (Lv.10+): {audienceList.filter((u) => u.pay_level >= 10).length} 人</Badge>
                <Badge tone="info">粉丝团: {audienceList.filter((u) => u.fans_club_name).length} 人</Badge>
              </div>

              {/* 快捷批量选择按钮组 */}
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                <Button size="sm" kind="ghost" onClick={handleSelectAll}>
                  全选当前
                </Button>
                <Button size="sm" kind="ghost" onClick={handleInvertSelect}>
                  反选
                </Button>
                <Button size="sm" kind="ghost" onClick={handleClearSelect}>
                  清空
                </Button>
                <Button size="sm" kind="default" onClick={handleSelectHighValueOnly}>
                  💰 选消费≥10级金主
                </Button>
                <Button size="sm" kind="default" onClick={handleSelectFansOnly}>
                  🎖️ 选粉丝团成员
                </Button>
              </div>
            </div>

            {/* 筛选与搜索 */}
            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
              <div style={{ flex: '1 1 200px' }}>
                <Input
                  placeholder="搜索昵称或 UID..."
                  value={filterKeyword}
                  onChange={(val) => setFilterKeyword(val)}
                />
              </div>
              <div style={{ width: 170 }}>
                <Select
                  value={minPayLevel}
                  onChange={(val) => setMinPayLevel(val)}
                  options={[
                    { value: '0', label: '消费等级: 不限' },
                    { value: '5', label: '消费等级 ≥ 5 级' },
                    { value: '10', label: '消费等级 ≥ 10 级 (金主)' },
                    { value: '20', label: '消费等级 ≥ 20 级 (大户)' },
                    { value: '30', label: '消费等级 ≥ 30 级 (神豪)' },
                  ]}
                />
              </div>
              <Button
                size="sm"
                kind={fansOnly ? 'primary' : 'ghost'}
                onClick={() => setFansOnly(!fansOnly)}
              >
                {fansOnly ? '✓ 仅看粉丝团' : '过滤粉丝团'}
              </Button>
            </div>

            {/* 观众数据表格 */}
            <div
              style={{
                maxHeight: 460,
                overflowY: 'auto',
                border: '1px solid var(--border)',
                borderRadius: 8,
              }}
            >
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.88rem' }}>
                <thead>
                  <tr
                    style={{
                      background: 'var(--bg-secondary)',
                      borderBottom: '1px solid var(--border)',
                      textAlign: 'left',
                      position: 'sticky',
                      top: 0,
                      zIndex: 2,
                    }}
                  >
                    <th style={{ padding: '10px 12px', width: 44 }}>
                      <input
                        type="checkbox"
                        checked={
                          filteredUsers.length > 0 &&
                          filteredUsers.every((u) => selectedUserIds.has(u.user_id))
                        }
                        onChange={(e) => {
                          if (e.target.checked) handleSelectAll()
                          else handleClearSelect()
                        }}
                      />
                    </th>
                    <th style={{ padding: '10px 8px', width: 64 }}>排名</th>
                    <th style={{ padding: '10px 12px' }}>观众信息 (昵称 / UID)</th>
                    <th style={{ padding: '10px 12px', width: 120 }}>消费财富等级</th>
                    <th style={{ padding: '10px 12px', width: 130 }}>粉丝团</th>
                    <th style={{ padding: '10px 12px', width: 90 }}>贡献票数</th>
                    <th style={{ padding: '10px 12px', width: 80, textAlign: 'center' }}>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredUsers.map((u) => {
                    const isSelected = selectedUserIds.has(u.user_id)
                    return (
                      <tr
                        key={u.user_id}
                        onClick={() => toggleUserSelect(u.user_id)}
                        style={{
                          borderBottom: '1px solid var(--border)',
                          background: isSelected ? 'rgba(99, 102, 241, 0.08)' : 'transparent',
                          cursor: 'pointer',
                          transition: 'background 0.1s ease',
                        }}
                      >
                        <td style={{ padding: '8px 12px' }} onClick={(e) => e.stopPropagation()}>
                          <input
                            type="checkbox"
                            checked={isSelected}
                            onChange={() => toggleUserSelect(u.user_id)}
                          />
                        </td>
                        <td style={{ padding: '8px 8px' }}>
                          <span
                            style={{
                              display: 'inline-block',
                              minWidth: 26,
                              textAlign: 'center',
                              padding: '2px 6px',
                              borderRadius: 4,
                              fontWeight: 700,
                              fontSize: '0.78rem',
                              background:
                                u.rank === 1
                                  ? 'linear-gradient(135deg, #ffd700, #ff8c00)'
                                  : u.rank === 2
                                  ? 'linear-gradient(135deg, #e2e8f0, #94a3b8)'
                                  : u.rank === 3
                                  ? 'linear-gradient(135deg, #fed7aa, #f97316)'
                                  : 'var(--bg-secondary)',
                              color: u.rank <= 3 ? '#fff' : 'var(--text-muted)',
                            }}
                          >
                            #{u.rank}
                          </span>
                        </td>
                        <td style={{ padding: '8px 12px' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                            {u.avatar_thumb ? (
                              <img
                                src={u.avatar_thumb}
                                alt="avatar"
                                style={{ width: 32, height: 32, borderRadius: '50%', objectFit: 'cover' }}
                              />
                            ) : (
                              <div
                                style={{
                                  width: 32,
                                  height: 32,
                                  borderRadius: '50%',
                                  background: 'var(--border)',
                                  display: 'flex',
                                  alignItems: 'center',
                                  justifyContent: 'center',
                                  fontSize: '0.75rem',
                                }}
                              >
                                👤
                              </div>
                            )}
                            <div>
                              <div style={{ fontWeight: 600 }}>{u.nickname}</div>
                              <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>
                                UID: <code>{u.user_id}</code>
                              </div>
                            </div>
                          </div>
                        </td>
                        <td style={{ padding: '8px 12px' }}>
                          {u.pay_level > 0 ? (
                            <span
                              style={{
                                display: 'inline-flex',
                                alignItems: 'center',
                                gap: 4,
                                padding: '2px 8px',
                                borderRadius: 12,
                                fontSize: '0.78rem',
                                fontWeight: 700,
                                background:
                                  u.pay_level >= 30
                                    ? 'linear-gradient(135deg, #f59e0b, #ef4444)'
                                    : u.pay_level >= 10
                                    ? 'linear-gradient(135deg, #8b5cf6, #3b82f6)'
                                    : 'rgba(99, 102, 241, 0.15)',
                                color: u.pay_level >= 10 ? '#fff' : '#6366f1',
                              }}
                            >
                              💎 Lv.{u.pay_level}
                            </span>
                          ) : (
                            <span style={{ color: 'var(--text-muted)', fontSize: '0.78rem' }}>普通观众</span>
                          )}
                        </td>
                        <td style={{ padding: '8px 12px' }}>
                          {u.fans_club_name ? (
                            <span
                              style={{
                                display: 'inline-block',
                                padding: '2px 6px',
                                borderRadius: 4,
                                fontSize: '0.75rem',
                                background: 'rgba(236, 72, 153, 0.12)',
                                color: '#ec4899',
                                fontWeight: 600,
                              }}
                            >
                              💖 {u.fans_club_name} {u.fans_level ? `Lv.${u.fans_level}` : ''}
                            </span>
                          ) : (
                            <span style={{ color: 'var(--text-muted)', fontSize: '0.75rem' }}>未入团</span>
                          )}
                        </td>
                        <td style={{ padding: '8px 12px', color: 'var(--text-muted)' }}>
                          {u.ticket_count ? u.ticket_count.toLocaleString() : '—'}
                        </td>
                        <td style={{ padding: '8px 12px', textAlign: 'center' }} onClick={(e) => e.stopPropagation()}>
                          <Button size="sm" kind="ghost" onClick={() => handleSingleSelect(u)}>
                            发信
                          </Button>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </Stack>
        </Card>
      )}

      {/* 批量发信与个性化模板控制台 */}
      <div id="messenger-dispatch-card">
        <Card title="✉️ 个性化私信群发与触达工作台">
          <Stack gap={14}>
            {/* 发送设置栏 */}
            <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
              <div style={{ flex: '1 1 200px' }}>
                <label style={{ fontSize: '0.85rem', fontWeight: 600, display: 'block', marginBottom: 4 }}>
                  发信抖音账号
                </label>
                <Select
                  value={selectedAccountId}
                  onChange={(val) => setSelectedAccountId(val)}
                  options={accounts.map((ac) => ({
                    value: ac.account_id,
                    label: ac.alias ? `${ac.alias} (${ac.account_id})` : ac.account_id,
                  }))}
                />
              </div>

              <div style={{ width: 160 }}>
                <label style={{ fontSize: '0.85rem', fontWeight: 600, display: 'block', marginBottom: 4 }}>
                  发送间隔 (防封流控)
                </label>
                <Select
                  value={intervalSeconds}
                  onChange={(val) => setIntervalSeconds(val)}
                  options={[
                    { value: '1.0', label: '1.0 秒 / 条' },
                    { value: '2.0', label: '2.0 秒 / 条 (推荐)' },
                    { value: '3.0', label: '3.0 秒 / 条 (稳健)' },
                    { value: '5.0', label: '5.0 秒 / 条 (高敏)' },
                  ]}
                />
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: 8, paddingTop: 20 }}>
                <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', fontWeight: 600 }}>
                  <input
                    type="checkbox"
                    checked={dryRun}
                    onChange={(e) => setDryRun(e.target.checked)}
                  />
                  <span>模拟试跑模式 (Dry Run)</span>
                </label>
                {dryRun ? (
                  <Badge tone="ok">安全模式 · 仅演练协议不消耗风控</Badge>
                ) : (
                  <Badge tone="warn">真实发送 · 请遵守平台合规要求</Badge>
                )}
              </div>
            </div>

            {/* 模板编辑器与快捷插入宏 */}
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                <span style={{ fontSize: '0.85rem', fontWeight: 600 }}>
                  个性化私信内容模板 (支持宏变量替换)
                </span>
                <div style={{ display: 'flex', gap: 6 }}>
                  <Button size="sm" kind="ghost" onClick={() => insertMacro('{nickname}')}>
                    + 昵称
                  </Button>
                  <Button size="sm" kind="ghost" onClick={() => insertMacro('{pay_level}')}>
                    + 消费等级
                  </Button>
                  <Button size="sm" kind="ghost" onClick={() => insertMacro('{fans_club_name}')}>
                    + 粉丝团
                  </Button>
                  <Button size="sm" kind="ghost" onClick={() => insertMacro('{rank}')}>
                    + 排名
                  </Button>
                </div>
              </div>
              <Textarea
                rows={3}
                value={template}
                onChange={(val) => setTemplate(val)}
                placeholder="输入私信内容模板，使用 {nickname}、{pay_level}、{fans_club_name} 动态替换..."
              />
            </div>

            {/* 实时渲染预览 */}
            <div
              style={{
                padding: '10px 12px',
                borderRadius: 6,
                background: 'var(--bg-secondary)',
                border: '1px dashed var(--border)',
                fontSize: '0.85rem',
              }}
            >
              <span style={{ fontWeight: 600, color: 'var(--text-muted)', marginRight: 8 }}>
                首位选中观众实际预览效果:
              </span>
              <span style={{ color: '#6366f1', fontWeight: 500 }}>{previewMessage}</span>
            </div>

            {/* 发送按钮与进度状态 */}
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
              <div style={{ fontSize: '0.88rem', color: 'var(--text-muted)' }}>
                目标受众: <strong>{selectedUserIds.size}</strong> 位观众 · 预计耗时:{' '}
                {((selectedUserIds.size * (dryRun ? 0.05 : Number(intervalSeconds) || 2.0)) || 0).toFixed(1)} 秒
              </div>
              <Button
                kind="primary"
                size="md"
                busy={isSending}
                disabled={selectedUserIds.size === 0}
                onClick={handleBatchSend}
              >
                {dryRun
                  ? `🧪 模拟试跑群发 (${selectedUserIds.size}人)`
                  : `🚀 确认真实批量发送 (${selectedUserIds.size}人)`}
              </Button>
            </div>

            {/* 批次汇总结果 */}
            {batchSummary && (
              <div
                style={{
                  padding: '10px 14px',
                  borderRadius: 6,
                  background: batchSummary.fail === 0 ? 'rgba(34, 197, 94, 0.1)' : 'rgba(234, 179, 8, 0.1)',
                  border: batchSummary.fail === 0 ? '1px solid #22c55e' : '1px solid #eab308',
                  fontSize: '0.88rem',
                }}
              >
                本轮批次完成：总数 {batchSummary.total} 条，成功 {batchSummary.success} 条，失败{' '}
                {batchSummary.fail} 条。
              </div>
            )}

            {/* 实时发信日志瀑布流 */}
            {dispatchLogs.length > 0 && (
              <div style={{ marginTop: 8 }}>
                <div style={{ fontWeight: 600, fontSize: '0.88rem', marginBottom: 6 }}>
                  触达执行明细流水 ({dispatchLogs.length} 条记录):
                </div>
                <div
                  style={{
                    maxHeight: 240,
                    overflowY: 'auto',
                    border: '1px solid var(--border)',
                    borderRadius: 6,
                    background: 'var(--bg-secondary)',
                    padding: '8px 12px',
                    fontFamily: 'monospace',
                    fontSize: '0.82rem',
                  }}
                >
                  {dispatchLogs.map((log, idx) => (
                    <div
                      key={idx}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: 8,
                        padding: '4px 0',
                        borderBottom: '1px solid var(--border)',
                      }}
                    >
                      <span style={{ color: 'var(--text-muted)' }}>[{log.time}]</span>
                      <Badge tone={log.ok ? 'ok' : 'bad'}>
                        {log.status === 'DRY_RUN' ? '试跑完成' : log.ok ? '发送成功' : '失败'}
                      </Badge>
                      <strong style={{ minWidth: 100 }}>{log.nickname}</strong>
                      <span style={{ color: 'var(--text-muted)' }}>({log.user_id})</span>
                      <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {log.text}
                      </span>
                      {log.error && <span style={{ color: '#ef4444' }}>({log.error})</span>}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </Stack>
        </Card>
      </div>
    </Stack>
  )
}
