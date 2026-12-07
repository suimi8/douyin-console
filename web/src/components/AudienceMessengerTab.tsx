import { useState, useEffect, useMemo, useCallback } from 'react'
import { api } from '../api'
import { useAccount } from '../AccountContext'
import { useViewMode, SimpleGuideBox } from '../hooks/useViewMode'
import { Button, Card, Badge, Stack, Input, Select, Textarea, Confirm } from './ui'
import { toast } from './Toast'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  type WizardStepDef,
} from './StepWizard'

type AudStep = 'room' | 'select' | 'compose' | 'send'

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

const SIMPLE_SAMPLE_TEMPLATES: Array<{ label: string; text: string }> = [
  {
    label: '👋 热情交友',
    text: '嗨，{nickname}！刚才在直播间看到你也在看，关注交个朋友呀～',
  },
  {
    label: '🎁 粉丝福利',
    text: '你好呀 {nickname}！感谢支持直播间，这边有专属粉丝福利想分享给你～',
  },
  {
    label: '💎 礼貌问候',
    text: '你好 {nickname}，在直播间看到你消费等级好高呀，方便互关交流一下吗？',
  },
]

export default function AudienceMessengerTab() {
  const { accounts, activeAccount } = useAccount()
  const { showDetails } = useViewMode()

  const [step, setStep] = useState<AudStep>('room')
  const [confirmRealSend, setConfirmRealSend] = useState<boolean>(false)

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

  // 同步当前激活账号（若未设置激活账号则兜底取首个可用账号）
  useEffect(() => {
    if (!selectedAccountId) {
      if (activeAccount?.account_id) {
        setSelectedAccountId(activeAccount.account_id)
      } else if (accounts.length > 0) {
        setSelectedAccountId(accounts[0].account_id)
      }
    }
  }, [activeAccount, accounts, selectedAccountId])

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

  // 单独发送指定用户并直接跳往第 3 步编写模板
  const handleSingleSelect = (u: AudienceUser) => {
    setSelectedUserIds(new Set([u.user_id]))
    setStep('compose')
  }

  // 插入宏变量
  const insertMacro = (macro: string) => {
    setTemplate((prev) => prev + macro)
  }

  // 执行批量发送 / 试跑请求
  const executeBatchSend = async () => {
    const targetUsers = audienceList.filter((u) => selectedUserIds.has(u.user_id))
    if (!targetUsers.length) {
      toast.warn('请至少选择一位目标观众！')
      return
    }
    if (!template.trim()) {
      toast.warn('私信模板内容不能为空！')
      return
    }

    const intervalVal = Number(intervalSeconds) || 2.0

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
      toast.error('批量发送任务失败: ' + (err.message || err))
    } finally {
      setIsSending(false)
    }
  }

  // 触发发送前检查（真实发送弹出二次确认弹窗）
  const handleBatchSend = () => {
    const targetUsers = audienceList.filter((u) => selectedUserIds.has(u.user_id))
    if (!targetUsers.length) {
      toast.warn('请至少选择一位目标观众！')
      return
    }
    if (!template.trim()) {
      toast.warn('私信模板内容不能为空！')
      return
    }
    if (!dryRun) {
      setConfirmRealSend(true)
      return
    }
    void executeBatchSend()
  }

  const selectedUsers = useMemo(
    () => audienceList.filter((u) => selectedUserIds.has(u.user_id)),
    [audienceList, selectedUserIds],
  )

  const selectedAccountLabel = useMemo(() => {
    const found = accounts.find((a) => a.account_id === selectedAccountId)
    if (!found) return selectedAccountId || '未选择账号'
    return found.alias ? `${found.alias} (${found.account_id})` : found.account_id
  }, [accounts, selectedAccountId])

  const selectedAccountSimpleLabel = useMemo(() => {
    const found = accounts.find((a) => a.account_id === selectedAccountId)
    if (!found) return selectedAccountId || '未绑定账号'
    return String(found.alias || found.account_id || '')
  }, [accounts, selectedAccountId])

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

  const wizardSteps = useMemo<WizardStepDef<AudStep>[]>(
    () =>
      showDetails
        ? [
            {
              id: 'room',
              title: '选择直播间提取观众',
              desc: '输入直播间链接/房间号或挑选热门开播，抓取真实在线观众',
              done: roomInfo !== null && audienceList.length > 0,
              badge: audienceList.length > 0 ? `已提取 ${audienceList.length} 人` : '待提取',
            },
            {
              id: 'select',
              title: '筛选并勾选目标受众',
              desc: '按消费等级、粉丝团与关键词筛选，批量或单选目标观众',
              done: selectedUserIds.size > 0,
              badge: selectedUserIds.size > 0 ? `已选 ${selectedUserIds.size} 人` : '待勾选',
              lockReason: '请先在第 1 步提取直播间在线观众列表',
            },
            {
              id: 'compose',
              title: '配置发信账号与私信模板',
              desc: '选定发信抖音账号与流控间隔，编写变量模板并预览效果',
              done: Boolean(selectedAccountId) && template.trim().length > 0,
              badge: template.trim() ? '模板就绪' : '待编写',
              lockReason: '请先在第 2 步勾选至少 1 位目标观众',
            },
            {
              id: 'send',
              title: '演练试跑、真实下发与流水',
              desc: '复核受众名单，执行 Dry Run 演练或真实群发并查看明细流水',
              done: dispatchLogs.length > 0 || batchSummary !== null,
              badge: dispatchLogs.length > 0 ? `${dispatchLogs.length} 条流水` : '待执行',
              lockReason: '请先在第 3 步选择发信账号并填写私信模板',
            },
          ]
        : [
            {
              id: 'room',
              title: '选择直播间',
              desc: '粘贴直播间链接或点选热门开播主播',
              done: roomInfo !== null && audienceList.length > 0,
              badge: audienceList.length > 0 ? `已找到 ${audienceList.length} 人` : '待选择',
            },
            {
              id: 'select',
              title: '勾选在线观众',
              desc: '挑选想打招呼的观众，支持按等级和粉丝团筛选',
              done: selectedUserIds.size > 0,
              badge: selectedUserIds.size > 0 ? `已选 ${selectedUserIds.size} 人` : '待勾选',
              lockReason: '请先在第 1 步选择一个直播间',
            },
            {
              id: 'compose',
              title: '编辑问候私信',
              desc: '编写问候语或一键套用推荐话术并预览效果',
              done: Boolean(selectedAccountId) && template.trim().length > 0,
              badge: template.trim() ? '已写好' : '待编写',
              lockReason: '请先在第 2 步勾选至少 1 位在线观众',
            },
            {
              id: 'send',
              title: '开始批量发送',
              desc: '先测试再正式发送，实时查看发送结果',
              done: dispatchLogs.length > 0 || batchSummary !== null,
              badge: dispatchLogs.length > 0 ? `已处理 ${dispatchLogs.length} 人` : '待发送',
              lockReason: '请先在第 3 步编辑好问候私信内容',
            },
          ],
    [
      showDetails,
      roomInfo,
      audienceList.length,
      selectedUserIds.size,
      selectedAccountId,
      template,
      dispatchLogs.length,
      batchSummary,
    ],
  )

  const estimatedSeconds = (
    (selectedUserIds.size * (dryRun ? 0.05 : Number(intervalSeconds) || 2.0)) ||
    0
  ).toFixed(1)

  return (
    <div className="wiz-shell audience-messenger-container" style={{ width: '100%' }}>
      {/* 紧凑顶部功能头 */}
      <div className="plugin-workbench-card" style={{ padding: '14px 18px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 22 }}>🎯</span>
              <h2 style={{ margin: 0, fontSize: 17, fontWeight: 800, color: 'var(--fg)' }}>
                {showDetails ? '直播间在线观众获客与批量私信 (真实数据)' : '直播间观众私信助手'}
              </h2>
              {showDetails && (
                <>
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
                </>
              )}
            </div>
            <p style={{ margin: '6px 0 0', fontSize: 12.5, color: 'var(--fg2)', lineHeight: 1.45 }}>
              {showDetails
                ? '按 4 步顺序完成「提取直播间观众 → 精准筛选受众 → 编写宏变量私信 → 演练/真实群发与流水审计」'
                : '按 4 步轻松完成直播间观众私信：选择直播间 → 勾选在线观众 → 编辑问候私信 → 开始批量发送'}
            </p>
          </div>
          {roomInfo && (
            <Badge tone="info">
              {showDetails
                ? `当前房间：${roomInfo.anchor_name} · ${audienceList.length} 人`
                : `当前直播间：${roomInfo.anchor_name} · ${audienceList.length} 人`}
            </Badge>
          )}
        </div>
      </div>

      {/* 4 步顺序分步向导条 */}
      <StepWizardBar
        title={showDetails ? '直播间观众私信 · 分步触达向导' : '4 步完成观众私信'}
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
      />

      {/* ======================================================== 第 1 步：选择直播间提取观众 ======================================================== */}
      {step === 'room' && (
        <div className="wiz-panel-stage">
          {showDetails ? (
            <StepStageBanner
              stepNumber={1}
              title="选择直播间提取观众"
              subtitle="输入直播间分享链接/19 位 Room ID 或点击下方当前开播热门主播，实时提取在线观众列表"
              actions={
                <Button size="sm" kind="ghost" busy={loadingRooms} onClick={() => void loadActiveRooms()}>
                  🔄 刷新热门开播
                </Button>
              }
            />
          ) : (
            <SimpleGuideBox
              title="第 1 步 · 选择直播间"
              tip="粘贴抖音直播间分享链接点「查找在线观众」，或者直接点击下方正在开播的热门主播卡片，就能自动获取观众列表。"
              action={
                <Button size="sm" kind="ghost" busy={loadingRooms} onClick={() => void loadActiveRooms()}>
                  🔄 刷新推荐主播
                </Button>
              }
            />
          )}

          <Card
            title={showDetails ? '📡 目标直播间抓取' : '📡 选择目标直播间'}
            subtitle={showDetails ? '支持任意开播中直播间链接或 19 位房间号，单次实测提取 200+ 名在线活跃观众' : undefined}
          >
            <Stack gap={14}>
              {/* 全宽交互搜索与抓取条 */}
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', width: '100%' }}>
                <input
                  type="text"
                  className="plugin-search-input"
                  value={roomInput}
                  onChange={(e) => setRoomInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void handleFetchAudience()
                  }}
                  placeholder={
                    showDetails
                      ? '粘贴直播间分享链接 (如 https://live.douyin.com/7705382707588762377) 或输入 19 位 room_id...'
                      : '粘贴抖音直播间分享链接...'
                  }
                  disabled={fetchingAudience}
                />
                <button
                  type="button"
                  className="plugin-action-btn"
                  disabled={fetchingAudience || !roomInput.trim()}
                  onClick={() => void handleFetchAudience()}
                >
                  {fetchingAudience
                    ? (showDetails ? '⏳ 正在提取在线观众...' : '⏳ 正在查找在线观众...')
                    : (showDetails ? '⚡ 提取在线观众 (200人)' : '🔍 查找在线观众')}
                </button>
              </div>

              {errorMsg && (
                <div style={{ padding: '10px 14px', background: 'rgba(239, 68, 68, 0.1)', border: '1px solid rgba(239, 68, 68, 0.25)', borderRadius: 8, color: '#ef4444', fontSize: 13 }}>
                  ❌ {errorMsg}
                </div>
              )}

              {/* 快捷推荐主播房间芯片列表 */}
              {activeRooms.length > 0 && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--fg2)' }}>
                    {showDetails
                      ? `⭐ 当前开播与热门主播 (${activeRooms.length}) — 点击立即提取：`
                      : `⭐ 正在开播的热门主播 (${activeRooms.length}) — 点击直接选用：`}
                  </span>
                  <div style={{ display: 'flex', gap: 10, overflowX: 'auto', paddingBottom: 6 }}>
                    {activeRooms.map((r) => (
                      <div
                        key={r.room_id}
                        onClick={() => {
                          setRoomInput(r.room_id)
                          void handleFetchAudience(r.room_id)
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
                          👥 在线: {r.user_count ? r.user_count.toLocaleString() : '火爆'} 人
                          {showDetails ? ` · 房间号: ${r.room_id.slice(-6)}` : ''}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </Stack>
          </Card>

          {/* 抓取成功后的紧凑房间横幅 */}
          {roomInfo && (
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 16,
                padding: '12px 16px',
                borderRadius: 10,
                background: 'var(--bg2)',
                border: '1px solid color-mix(in srgb, var(--ok, #16a34a) 40%, var(--line))',
                flexWrap: 'wrap',
              }}
            >
              {roomInfo.cover ? (
                <img
                  src={roomInfo.cover}
                  alt="cover"
                  style={{ width: 52, height: 52, borderRadius: 8, objectFit: 'cover' }}
                />
              ) : (
                <div
                  style={{
                    width: 52,
                    height: 52,
                    borderRadius: 8,
                    background: '#6366f1',
                    color: '#fff',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    fontSize: '1.4rem',
                  }}
                >
                  🎙️
                </div>
              )}
              <div style={{ flex: 1, minWidth: 200 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span style={{ fontWeight: 700, fontSize: '1rem' }}>{roomInfo.title}</span>
                  <Badge tone="ok">直播进行中</Badge>
                </div>
                <div style={{ fontSize: '0.83rem', color: 'var(--fg2)', marginTop: 4 }}>
                  主播: <strong style={{ color: 'var(--fg)' }}>{roomInfo.anchor_name}</strong>
                  {showDetails && (
                    <>
                      {' '}· 房间ID: <code>{roomInfo.room_id}</code>
                    </>
                  )}
                  {' '}· 在线人气: {roomInfo.user_count.toLocaleString()}
                  {showDetails ? ` · 提取时间: ${roomInfo.fetched_at}` : ''}
                </div>
              </div>
              <div style={{ textAlign: 'right' }}>
                <div style={{ fontSize: '1.4rem', fontWeight: 700, color: '#6366f1' }}>
                  {audienceList.length} <span style={{ fontSize: '0.85rem', color: 'var(--fg2)' }}>人</span>
                </div>
                <div style={{ fontSize: '0.75rem', color: 'var(--fg3)' }}>
                  {showDetails ? '已捕获真实活跃观众' : '已找到在线观众'}
                </div>
              </div>
            </div>
          )}

          <StepWizardFooter
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
            pendingHint={
              showDetails
                ? '请输入直播间链接/房间号或点击热门主播，提取在线观众后进入第 2 步'
                : '粘贴直播间链接或点选上方热门主播，找到观众后进入下一步'
            }
            readyHint={
              showDetails
                ? `已提取 ${audienceList.length} 位在线观众（已默认预选前 ${Math.min(20, audienceList.length)} 位），可前往第 2 步精细筛选`
                : `已找到 ${audienceList.length} 位在线观众（已默认勾选前 ${Math.min(20, audienceList.length)} 位），点击下一步勾选名单`
            }
          />
        </div>
      )}

      {/* ======================================================== 第 2 步：筛选并勾选目标受众 ======================================================== */}
      {step === 'select' && (
        <div className="wiz-panel-stage">
          {showDetails ? (
            <StepStageBanner
              stepNumber={2}
              title="筛选并勾选目标受众"
              subtitle={
                roomInfo
                  ? `来源直播间：${roomInfo.anchor_name} (${roomInfo.room_id}) · 共提取 ${audienceList.length} 位在线观众`
                  : '按消费等级、粉丝团标签与昵称/UID 精准筛选并勾选需要私信触达的目标观众'
              }
              actions={
                <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                  🔄 更换直播间
                </Button>
              }
            />
          ) : (
            <SimpleGuideBox
              title="第 2 步 · 勾选在线观众"
              tip="勾选你想发私信的观众，也可以点击下方快捷按钮一键挑出消费等级高或已加粉丝团的活跃观众。"
              action={
                <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                  🔄 换个直播间
                </Button>
              }
            />
          )}

          <Card title={showDetails ? '👥 在线观众名册与多维度画像透视' : '👥 在线观众列表'}>
            <Stack gap={14}>
              {/* 统计指标与快捷选择工具栏 */}
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span style={{ fontWeight: 600, fontSize: '0.95rem' }}>
                    已选: <span style={{ color: '#6366f1', fontSize: '1.1rem' }}>{selectedUserIds.size}</span> /{' '}
                    {filteredUsers.length} 人
                  </span>
                  <Badge tone="neutral">{showDetails ? `总提取: ${audienceList.length} 人` : `共 ${audienceList.length} 人`}</Badge>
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
                    placeholder={showDetails ? '搜索昵称或 UID...' : '搜索观众昵称...'}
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
              {audienceList.length === 0 ? (
                <div style={{ padding: 36, textAlign: 'center', color: 'var(--fg2)', fontSize: 13 }}>
                  {showDetails
                    ? '尚未提取直播间在线观众，请先返回第 1 步完成观众抓取。'
                    : '还没有在线观众数据，请先返回第 1 步选择直播间。'}
                </div>
              ) : (
                <div
                  style={{
                    maxHeight: 460,
                    overflowY: 'auto',
                    border: '1px solid var(--border, var(--line))',
                    borderRadius: 8,
                  }}
                >
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.88rem' }}>
                    <thead>
                      <tr
                        style={{
                          background: 'var(--bg-secondary, var(--bg2))',
                          borderBottom: '1px solid var(--border, var(--line))',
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
                        {showDetails && <th style={{ padding: '10px 8px', width: 64 }}>排名</th>}
                        <th style={{ padding: '10px 12px' }}>{showDetails ? '观众信息 (昵称 / UID)' : '观众'}</th>
                        <th style={{ padding: '10px 12px', width: 120 }}>{showDetails ? '消费财富等级' : '消费等级'}</th>
                        <th style={{ padding: '10px 12px', width: 130 }}>粉丝团</th>
                        {showDetails && <th style={{ padding: '10px 12px', width: 90 }}>贡献票数</th>}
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
                              borderBottom: '1px solid var(--border, var(--line))',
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
                            {showDetails && (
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
                                        : 'var(--bg-secondary, var(--bg3))',
                                    color: u.rank <= 3 ? '#fff' : 'var(--text-muted, var(--fg2))',
                                  }}
                                >
                                  #{u.rank}
                                </span>
                              </td>
                            )}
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
                                      background: 'var(--border, var(--bg3))',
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
                                  {showDetails && (
                                    <div style={{ fontSize: '0.75rem', color: 'var(--text-muted, var(--fg3))' }}>
                                      UID: <code>{u.user_id}</code>
                                    </div>
                                  )}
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
                                <span style={{ color: 'var(--text-muted, var(--fg3))', fontSize: '0.78rem' }}>普通观众</span>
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
                                <span style={{ color: 'var(--text-muted, var(--fg3))', fontSize: '0.75rem' }}>未入团</span>
                              )}
                            </td>
                            {showDetails && (
                              <td style={{ padding: '8px 12px', color: 'var(--text-muted, var(--fg2))' }}>
                                {u.ticket_count ? u.ticket_count.toLocaleString() : '—'}
                              </td>
                            )}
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
              )}
            </Stack>
          </Card>

          <StepWizardFooter
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
            pendingHint="请至少勾选 1 位目标观众（可点击上方「选消费≥10级金主」或「全选当前」）"
            readyHint={
              showDetails
                ? `已锁定 ${selectedUserIds.size} 位目标观众，可前往第 3 步配置发信账号与私信模板`
                : `已勾选 ${selectedUserIds.size} 位观众，点击下一步编辑问候私信`
            }
          />
        </div>
      )}

      {/* ======================================================== 第 3 步：配置发信账号与私信模板 ======================================================== */}
      {step === 'compose' && (
        <div className="wiz-panel-stage">
          {showDetails ? (
            <StepStageBanner
              stepNumber={3}
              title="配置发信账号与私信模板"
              subtitle={`已选目标受众 ${selectedUserIds.size} 人 · 选择发信账号与防封间隔，编写带变量替换的个性化话术并实时预览`}
            />
          ) : (
            <SimpleGuideBox
              title="第 3 步 · 编辑问候私信"
              tip="可以直接点下方的推荐话术一键套用，也可以按需要修改文字。系统会自动帮每位观众填上昵称，下方可预览实际效果。"
            />
          )}

          <Card title={showDetails ? '✉️ 发信账号、流控间隔与个性化私信模板' : '✉️ 编辑问候私信内容'}>
            <Stack gap={14}>
              {/* 账号与流控间隔设置 */}
              {showDetails ? (
                <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                  <div style={{ flex: '1 1 240px' }}>
                    <label style={{ fontSize: '0.85rem', fontWeight: 600, display: 'block', marginBottom: 4 }}>
                      发信抖音账号
                    </label>
                    <Select
                      value={selectedAccountId}
                      onChange={(val) => setSelectedAccountId(val)}
                      options={
                        accounts.length > 0
                          ? accounts.map((ac) => ({
                              value: ac.account_id,
                              label: ac.alias ? `${ac.alias} (${ac.account_id})` : ac.account_id,
                            }))
                          : [{ value: '', label: '暂无可用托管账号（请先添加账号）' }]
                      }
                    />
                  </div>

                  <div style={{ width: 200 }}>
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
                </div>
              ) : (
                accounts.length > 1 ? (
                  <div style={{ maxWidth: 320 }}>
                    <label style={{ fontSize: '0.85rem', fontWeight: 600, display: 'block', marginBottom: 4 }}>
                      选择发信抖音号
                    </label>
                    <Select
                      value={selectedAccountId}
                      onChange={(val) => setSelectedAccountId(val)}
                      options={accounts.map((ac) => ({
                        value: ac.account_id,
                        label: String(ac.alias || ac.account_id || ''),
                      }))}
                    />
                  </div>
                ) : accounts.length === 0 ? (
                  <div style={{ padding: '10px 12px', borderRadius: 8, background: 'rgba(245, 158, 11, 0.1)', border: '1px solid rgba(245, 158, 11, 0.3)', fontSize: 13, color: 'var(--warn, #d97706)' }}>
                    ⚠️ 还没有绑定抖音号，请先在「个人中心 → 托管抖音号」完成扫码登录。
                  </div>
                ) : (
                  <div style={{ fontSize: 12.5, color: 'var(--fg2)' }}>
                    发信抖音号：<strong style={{ color: 'var(--fg)' }}>{selectedAccountSimpleLabel}</strong> · 将发送给 <strong style={{ color: '#6366f1' }}>{selectedUserIds.size}</strong> 位观众
                  </div>
                )
              )}

              {/* 极简模式：一键套用推荐话术模板 */}
              {!showDetails && (
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--fg2)' }}>推荐话术一键套用：</span>
                  {SIMPLE_SAMPLE_TEMPLATES.map((tpl) => (
                    <Button
                      key={tpl.label}
                      size="sm"
                      kind="ghost"
                      onClick={() => setTemplate(tpl.text)}
                    >
                      {tpl.label}
                    </Button>
                  ))}
                </div>
              )}

              {/* 模板编辑器与快捷插入 */}
              <div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6, flexWrap: 'wrap', gap: 6 }}>
                  <span style={{ fontSize: '0.85rem', fontWeight: 600 }}>
                    {showDetails ? '个性化私信内容模板 (支持宏变量替换)' : '问候私信内容'}
                  </span>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    <Button size="sm" kind="ghost" onClick={() => insertMacro('{nickname}')}>
                      {showDetails ? '+ 昵称' : '+ 插入对方昵称'}
                    </Button>
                    {showDetails && (
                      <>
                        <Button size="sm" kind="ghost" onClick={() => insertMacro('{pay_level}')}>
                          + 消费等级
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => insertMacro('{fans_club_name}')}>
                          + 粉丝团
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => insertMacro('{rank}')}>
                          + 排名
                        </Button>
                      </>
                    )}
                  </div>
                </div>
                <Textarea
                  rows={4}
                  value={template}
                  onChange={(val) => setTemplate(val)}
                  placeholder={
                    showDetails
                      ? '输入私信内容模板，使用 {nickname}、{pay_level}、{fans_club_name} 动态替换...'
                      : '输入想发送给观众的问候私信内容...'
                  }
                />
              </div>

              {/* 实时渲染预览 */}
              <div
                style={{
                  padding: '12px 14px',
                  borderRadius: 8,
                  background: 'var(--bg-secondary, var(--bg2))',
                  border: '1px dashed var(--border, var(--line))',
                  fontSize: '0.86rem',
                  lineHeight: 1.55,
                }}
              >
                <div style={{ fontWeight: 600, color: 'var(--fg2)', marginBottom: 4 }}>
                  {showDetails ? '👁️ 首位选中观众实际渲染预览' : '👁️ 发送效果预览'}
                  {sampleSelectedUser
                    ? (showDetails
                        ? `（${sampleSelectedUser.nickname} · Lv.${sampleSelectedUser.pay_level}）`
                        : `（发给 ${sampleSelectedUser.nickname}）`)
                    : ''}：
                </div>
                <div style={{ color: '#6366f1', fontWeight: 500 }}>{previewMessage || '（请先填写私信内容）'}</div>
              </div>
            </Stack>
          </Card>

          <StepWizardFooter
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
            pendingHint={
              showDetails
                ? '请先选择发信抖音账号并填写非空的私信内容模板'
                : '请先绑定抖音号并输入私信问候内容'
            }
            readyHint={
              showDetails
                ? '发信账号、防封流控与模板已就绪，可进入第 4 步试跑或真实下发'
                : '问候私信已准备好，点击下一步开始批量发送'
            }
          />
        </div>
      )}

      {/* ======================================================== 第 4 步：演练试跑、真实下发与流水 ======================================================== */}
      {step === 'send' && (
        <div className="wiz-panel-stage">
          {showDetails ? (
            <StepStageBanner
              stepNumber={4}
              title="演练试跑、真实下发与流水"
              subtitle="推荐先在 Dry Run 安全模式下试跑核验渲染与受众，确认无误后再切换真实发送"
            />
          ) : (
            <SimpleGuideBox
              title="第 4 步 · 开始批量发送"
              tip="建议先勾选「模拟测试」跑一遍确认效果（不会真的发出私信），确认无误后再取消勾选正式发送。"
            />
          )}

          {/* 触达总览与下发控制台 */}
          <Card title={showDetails ? '🚀 任务复核与执行下发' : '🚀 确认并开始发送'}>
            <Stack gap={14}>
              {/* 受众与配置摘要 */}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 10 }}>
                <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                  <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? '目标受众人数' : '准备发送人数'}</div>
                  <div style={{ fontSize: 20, fontWeight: 800, color: '#6366f1', marginTop: 2 }}>
                    {selectedUserIds.size} 人
                  </div>
                </div>
                <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                  <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>发信抖音账号</div>
                  <div
                    style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', marginTop: 6, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                    title={showDetails ? selectedAccountLabel : selectedAccountSimpleLabel}
                  >
                    {showDetails ? selectedAccountLabel : selectedAccountSimpleLabel}
                  </div>
                </div>
                {showDetails && (
                  <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>防封流控间隔</div>
                    <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--fg)', marginTop: 4 }}>
                      {intervalSeconds} 秒 / 条
                    </div>
                  </div>
                )}
                <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                  <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? '预计总耗时' : '预计用时'}</div>
                  <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--fg)', marginTop: 4 }}>
                    约 {estimatedSeconds} 秒
                  </div>
                </div>
              </div>

              {/* 选中受众预览标签 */}
              {selectedUsers.length > 0 && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg2)' }}>
                    {showDetails
                      ? `已选目标受众（展示前 ${Math.min(8, selectedUsers.length)} / ${selectedUsers.length} 位）：`
                      : `收件观众（共 ${selectedUsers.length} 位）：`}
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                    {selectedUsers.slice(0, 8).map((u) => (
                      <Badge key={u.user_id} tone={u.pay_level >= 10 ? 'warn' : 'neutral'}>
                        {u.nickname}{u.pay_level > 0 ? ` · Lv.${u.pay_level}` : ''}
                      </Badge>
                    ))}
                    {selectedUsers.length > 8 && (
                      <Badge tone="info">+{selectedUsers.length - 8} 人</Badge>
                    )}
                  </div>
                </div>
              )}

              {/* 发送话术预览 */}
              <div
                style={{
                  padding: '10px 12px',
                  borderRadius: 8,
                  background: 'var(--bg2)',
                  border: '1px dashed var(--line)',
                  fontSize: 12.5,
                }}
              >
                <span style={{ fontWeight: 600, color: 'var(--fg2)', marginRight: 6 }}>
                  {showDetails ? '示例话术预览:' : '发送内容预览：'}
                </span>
                <span style={{ color: '#6366f1', fontWeight: 500 }}>{previewMessage}</span>
              </div>

              {/* Dry Run vs 真实发送切换与执行触发条 */}
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                  gap: 12,
                  padding: '12px 14px',
                  borderRadius: 10,
                  background: dryRun ? 'rgba(16, 185, 129, 0.08)' : 'rgba(245, 158, 11, 0.1)',
                  border: `1px solid ${dryRun ? 'rgba(16, 185, 129, 0.3)' : 'rgba(245, 158, 11, 0.35)'}`,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', fontWeight: 700, fontSize: 13 }}>
                    <input
                      type="checkbox"
                      checked={dryRun}
                      onChange={(e) => setDryRun(e.target.checked)}
                    />
                    <span>{showDetails ? '模拟试跑模式 (Dry Run)' : '先模拟测试（不会真的发出去）'}</span>
                  </label>
                  {dryRun ? (
                    <Badge tone="ok">{showDetails ? '安全模式 · 仅演练协议不消耗风控' : '测试模式 · 仅预览效果'}</Badge>
                  ) : (
                    <Badge tone="warn">{showDetails ? '真实发送 · 将向目标观众下发真实私信' : '正式发送 · 将真实发送私信'}</Badge>
                  )}
                </div>

                <Button
                  kind={dryRun ? 'primary' : 'danger'}
                  size="md"
                  busy={isSending}
                  disabled={selectedUserIds.size === 0 || !template.trim()}
                  onClick={handleBatchSend}
                >
                  {showDetails
                    ? (dryRun
                        ? `🧪 模拟试跑群发 (${selectedUserIds.size}人)`
                        : `🚀 确认真实批量发送 (${selectedUserIds.size}人)`)
                    : (dryRun
                        ? `🧪 开始模拟测试 (${selectedUserIds.size}人)`
                        : `🚀 开始批量发送 (${selectedUserIds.size}人)`)}
                </Button>
              </div>

              {/* 执行进度提示 */}
              {isSending && (
                <div style={{ padding: '10px 14px', borderRadius: 8, background: 'rgba(59, 130, 246, 0.1)', border: '1px solid rgba(59, 130, 246, 0.25)', fontSize: 13, color: '#2563eb' }}>
                  {showDetails
                    ? `⏳ 正在按 ${dryRun ? '模拟试跑' : `${intervalSeconds}s/条 真实流控`} 执行批次任务，请勿关闭页面...`
                    : `⏳ 正在${dryRun ? '模拟测试' : '依次发送私信'}，请稍候并保持页面打开...`}
                </div>
              )}

              {/* 批次汇总结果 */}
              {batchSummary && (
                <div
                  style={{
                    padding: '10px 14px',
                    borderRadius: 8,
                    background: batchSummary.fail === 0 ? 'rgba(34, 197, 94, 0.1)' : 'rgba(234, 179, 8, 0.1)',
                    border: batchSummary.fail === 0 ? '1px solid #22c55e' : '1px solid #eab308',
                    fontSize: '0.88rem',
                    fontWeight: 600,
                  }}
                >
                  {showDetails
                    ? `✅ 本轮批次完成：总数 ${batchSummary.total} 条，成功 ${batchSummary.success} 条，失败 ${batchSummary.fail} 条。`
                    : `✅ ${dryRun ? '模拟测试' : '批量发送'}完成：共 ${batchSummary.total} 人，成功 ${batchSummary.success} 人${batchSummary.fail > 0 ? `，未成功 ${batchSummary.fail} 人` : ''}。`}
                </div>
              )}
            </Stack>
          </Card>

          {/* 触达执行明细流水表 */}
          <Card
            title={showDetails ? `📋 触达执行明细流水 (${dispatchLogs.length} 条记录)` : `📋 发送结果 (${dispatchLogs.length} 人)`}
            subtitle={showDetails ? '实时记录每位观众的试跑/发送状态、最终渲染文案及风控报错原因' : undefined}
          >
            {dispatchLogs.length === 0 ? (
              <div style={{ padding: 28, textAlign: 'center', color: 'var(--fg3)', fontSize: 13 }}>
                {showDetails
                  ? `暂无执行流水，点击上方【${dryRun ? '模拟试跑群发' : '确认真实批量发送'}】开始执行本轮批次。`
                  : `还没有发送记录，点击上方「${dryRun ? '开始模拟测试' : '开始批量发送'}」即可开始。`}
              </div>
            ) : (
              <div
                style={{
                  maxHeight: 340,
                  overflowY: 'auto',
                  border: '1px solid var(--border, var(--line))',
                  borderRadius: 8,
                }}
              >
                <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.82rem' }}>
                  <thead>
                    <tr
                      style={{
                        background: 'var(--bg2)',
                        borderBottom: '1px solid var(--line)',
                        textAlign: 'left',
                        position: 'sticky',
                        top: 0,
                        zIndex: 1,
                      }}
                    >
                      {showDetails && <th style={{ padding: '8px 10px', width: 96 }}>时间</th>}
                      <th style={{ padding: '8px 10px', width: 90 }}>状态</th>
                      <th style={{ padding: '8px 10px', width: 170 }}>{showDetails ? '观众 (昵称 / UID)' : '观众昵称'}</th>
                      <th style={{ padding: '8px 10px' }}>{showDetails ? '实际下发内容' : '发送内容'}</th>
                      <th style={{ padding: '8px 10px', width: 140 }}>{showDetails ? '备注 / 错误' : '说明'}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dispatchLogs.map((log, idx) => (
                      <tr key={idx} style={{ borderBottom: '1px solid var(--line)' }}>
                        {showDetails && (
                          <td style={{ padding: '7px 10px', color: 'var(--fg3)', fontFamily: 'monospace' }}>
                            {log.time}
                          </td>
                        )}
                        <td style={{ padding: '7px 10px' }}>
                          <Badge tone={log.ok ? 'ok' : 'bad'}>
                            {log.status === 'DRY_RUN'
                              ? (showDetails ? '试跑完成' : '测试通过')
                              : log.ok
                              ? '发送成功'
                              : (showDetails ? '失败' : '未成功')}
                          </Badge>
                        </td>
                        <td style={{ padding: '7px 10px' }}>
                          <div style={{ fontWeight: 600 }}>{log.nickname}</div>
                          {showDetails && (
                            <div style={{ fontSize: 11, color: 'var(--fg3)', fontFamily: 'monospace' }}>
                              {log.user_id}
                            </div>
                          )}
                        </td>
                        <td style={{ padding: '7px 10px', color: 'var(--fg)', lineHeight: 1.4 }}>
                          {log.text}
                        </td>
                        <td style={{ padding: '7px 10px', color: log.error ? '#ef4444' : 'var(--fg3)' }}>
                          {log.error || '—'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <StepWizardFooter
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
            pendingHint={
              showDetails
                ? '点击上方「模拟试跑群发」验证渲染效果，或关闭 Dry Run 后执行真实批量下发'
                : '点击上方按钮开始模拟测试或正式批量发送'
            }
            readyHint={
              showDetails
                ? `本轮已生成 ${dispatchLogs.length} 条触达流水记录`
                : `本轮已完成 ${dispatchLogs.length} 位观众的处理`
            }
            finishAction={
              <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                {showDetails ? '🔄 切换新直播间再跑一轮' : '🔄 换个直播间继续'}
              </Button>
            }
          />
        </div>
      )}

      {/* 真实发送二次确认弹窗（始终挂载） */}
      <Confirm
        open={confirmRealSend}
        danger
        title={showDetails ? '确认真实批量发送私信？' : '确认正式批量发送私信？'}
        confirmLabel={showDetails ? '确认立即真实发送' : '确认开始发送'}
        busy={isSending}
        onCancel={() => setConfirmRealSend(false)}
        onConfirm={() => {
          setConfirmRealSend(false)
          void executeBatchSend()
        }}
        body={
          showDetails ? (
            <p>
              即将使用账号 <strong>{selectedAccountLabel}</strong> 向 <strong>{selectedUserIds.size}</strong>{' '}
              位在线观众真实发送私信！当前已开启每条 <strong>{Number(intervalSeconds) || 2.0} 秒</strong>{' '}
              防封流控，确定立即执行吗？
            </p>
          ) : (
            <p>
              即将使用 <strong>{selectedAccountSimpleLabel}</strong> 向 <strong>{selectedUserIds.size}</strong>{' '}
              位在线观众正式发送私信，确认立即开始吗？
            </p>
          )
        }
      />
    </div>
  )
}
