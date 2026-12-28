import { useState, useEffect, useMemo, useCallback } from 'react'
import { api } from '../api'
import { useAccount } from '../AccountContext'
import { useViewMode } from '../hooks/useViewMode'
import { HelpTipPopover } from './HelpTip'
import { Button, Card, Badge, Stack, Input, Select, Textarea, Confirm } from './ui'
import { toast } from './Toast'
import { getLocaleTag, t, useLang } from '../i18n'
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
  { get label() { return t('opsEx.aud.tpl1Lbl') }, get text() { return t('opsEx.aud.tpl1Txt') } },
  { get label() { return t('opsEx.aud.tpl2Lbl') }, get text() { return t('opsEx.aud.tpl2Txt') } },
  { get label() { return t('opsEx.aud.tpl3Lbl') }, get text() { return t('opsEx.aud.tpl3Txt') } },
]

export default function AudienceMessengerTab() {
  const [lang] = useLang()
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
  const [template, setTemplate] = useState<string>(() => t('opsEx.aud.defaultTpl'))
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
      console.warn('[AudienceMessenger] failed to fetch active rooms:', err)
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
      setErrorMsg(t('opsEx.aud.errNoRoom'))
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
        throw new Error(res.error || t('opsEx.aud.errExtract'))
      }

      const users = res.data.users || []
      setRoomInfo(res.data.room || null)
      setAudienceList(users)

      // 默认全选前 20 位观众
      const initialSelected = new Set<string>()
      users.slice(0, 20).forEach((u) => initialSelected.add(u.user_id))
      setSelectedUserIds(initialSelected)
    } catch (err: any) {
      setErrorMsg(err.message || t('opsEx.aud.errFetch'))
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
      toast.warn(t('opsEx.aud.warnNoUser'))
      return
    }
    if (!template.trim()) {
      toast.warn(t('opsEx.aud.warnNoTpl'))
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
        throw new Error(res.error || t('opsEx.aud.errDispatch'))
      }

      setDispatchLogs(res.data.logs || [])
      setBatchSummary({
        total: res.data.total,
        success: res.data.success_count,
        fail: res.data.fail_count,
      })
    } catch (err: any) {
      toast.error(t('opsEx.aud.errDispatchFail', { err: String(err.message || err) }))
    } finally {
      setIsSending(false)
    }
  }

  // 触发发送前检查（真实发送弹出二次确认弹窗）
  const handleBatchSend = () => {
    const targetUsers = audienceList.filter((u) => selectedUserIds.has(u.user_id))
    if (!targetUsers.length) {
      toast.warn(t('opsEx.aud.warnNoUser'))
      return
    }
    if (!template.trim()) {
      toast.warn(t('opsEx.aud.warnNoTpl'))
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
    if (!found) return selectedAccountId || t('opsEx.aud.noAccSelected')
    return found.alias ? `${found.alias} (${found.account_id})` : found.account_id
  }, [accounts, selectedAccountId, lang])

  const selectedAccountSimpleLabel = useMemo(() => {
    const found = accounts.find((a) => a.account_id === selectedAccountId)
    if (!found) return selectedAccountId || t('opsEx.aud.noAccBound')
    return String(found.alias || found.account_id || '')
  }, [accounts, selectedAccountId, lang])

  // 预览第一位选中用户的宏替换结果
  const sampleSelectedUser = useMemo(() => {
    return audienceList.find((u) => selectedUserIds.has(u.user_id)) || audienceList[0]
  }, [audienceList, selectedUserIds])

  const previewMessage = useMemo(() => {
    if (!sampleSelectedUser) return template
    return template
      .replace('{nickname}', sampleSelectedUser.nickname)
      .replace('{\u6635\u79f0}', sampleSelectedUser.nickname)
      .replace('{uid}', sampleSelectedUser.user_id)
      .replace('{pay_level}', String(sampleSelectedUser.pay_level))
      .replace('{\u6d88\u8d39\u7b49\u7ea7}', String(sampleSelectedUser.pay_level))
      .replace('{fans_club_name}', sampleSelectedUser.fans_club_name || t('opsEx.aud.fansClub'))
      .replace('{\u7c89\u4e1d\u56e2}', sampleSelectedUser.fans_club_name || t('opsEx.aud.fansClub'))
      .replace('{rank}', String(sampleSelectedUser.rank))
      .replace('{\u699c\u5355\u6392\u540d}', String(sampleSelectedUser.rank))
  }, [template, sampleSelectedUser, lang])

  const wizardSteps = useMemo<WizardStepDef<AudStep>[]>(
    () =>
      showDetails
        ? [
            {
              id: 'room',
              title: t('opsEx.aud.s1ProTitle'),
              desc: t('opsEx.aud.s1ProDesc'),
              done: roomInfo !== null && audienceList.length > 0,
              badge: audienceList.length > 0 ? t('opsEx.aud.s1ProBadge', { n: audienceList.length }) : t('opsEx.aud.badgeExtractWait'),
            },
            {
              id: 'select',
              title: t('opsEx.aud.s2ProTitle'),
              desc: t('opsEx.aud.s2ProDesc'),
              done: selectedUserIds.size > 0,
              badge: selectedUserIds.size > 0 ? t('opsEx.aud.badgeSelected', { n: selectedUserIds.size }) : t('opsEx.aud.badgePickWait'),
              lockReason: t('opsEx.aud.s2ProLock'),
            },
            {
              id: 'compose',
              title: t('opsEx.aud.s3ProTitle'),
              desc: t('opsEx.aud.s3ProDesc'),
              done: Boolean(selectedAccountId) && template.trim().length > 0,
              badge: template.trim() ? t('opsEx.aud.badgeTplReady') : t('opsEx.aud.badgeComposeWait'),
              lockReason: t('opsEx.aud.s3ProLock'),
            },
            {
              id: 'send',
              title: t('opsEx.aud.s4ProTitle'),
              desc: t('opsEx.aud.s4ProDesc'),
              done: dispatchLogs.length > 0 || batchSummary !== null,
              badge: dispatchLogs.length > 0 ? t('opsEx.aud.badgeLogs', { n: dispatchLogs.length }) : t('opsEx.aud.badgeExecWait'),
              lockReason: t('opsEx.aud.s4ProLock'),
            },
          ]
        : [
            {
              id: 'room',
              title: t('opsEx.aud.s1SimpleTitle'),
              desc: t('opsEx.aud.s1SimpleDesc'),
              done: roomInfo !== null && audienceList.length > 0,
              badge: audienceList.length > 0 ? t('opsEx.aud.s1SimpleBadge', { n: audienceList.length }) : t('opsEx.aud.badgeSelectWait'),
            },
            {
              id: 'select',
              title: t('opsEx.aud.s2SimpleTitle'),
              desc: t('opsEx.aud.s2SimpleDesc'),
              done: selectedUserIds.size > 0,
              badge: selectedUserIds.size > 0 ? t('opsEx.aud.badgeSelected', { n: selectedUserIds.size }) : t('opsEx.aud.badgePickWait'),
              lockReason: t('opsEx.aud.s2SimpleLock'),
            },
            {
              id: 'compose',
              title: t('opsEx.aud.s3SimpleTitle'),
              desc: t('opsEx.aud.s3SimpleDesc'),
              done: Boolean(selectedAccountId) && template.trim().length > 0,
              badge: template.trim() ? t('opsEx.aud.badgeWritten') : t('opsEx.aud.badgeComposeWait'),
              lockReason: t('opsEx.aud.s3SimpleLock'),
            },
            {
              id: 'send',
              title: t('opsEx.aud.s4SimpleTitle'),
              desc: t('opsEx.aud.s4SimpleDesc'),
              done: dispatchLogs.length > 0 || batchSummary !== null,
              badge: dispatchLogs.length > 0 ? t('opsEx.aud.s4SimpleBadge', { n: dispatchLogs.length }) : t('opsEx.aud.badgeSendWait'),
              lockReason: t('opsEx.aud.s4SimpleLock'),
            },
          ],
    [
      lang,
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
                {showDetails ? t('opsEx.aud.hdrPro') : t('opsEx.aud.hdrSimple')}
              </h2>
              <HelpTipPopover
                size="sm"
                title={t('opsEx.aud.helpTitle')}
                items={[t('opsEx.aud.help1'), t('opsEx.aud.help2'), t('opsEx.aud.help3'), t('opsEx.aud.help4')]}
              />
              {showDetails && (
                <>
                  <span className="plugin-tag-pill">
                    {t('opsEx.aud.pluginBadge')}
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
                    {t('opsEx.aud.liveChannelBadge')}
                  </span>
                </>
              )}
            </div>
          </div>
          {roomInfo && (
            <Badge tone="info">
              {showDetails
                ? t('opsEx.aud.curRoomPro', { name: roomInfo.anchor_name, n: audienceList.length })
                : t('opsEx.aud.curRoomSimple', { name: roomInfo.anchor_name, n: audienceList.length })}
            </Badge>
          )}
        </div>
      </div>

      {/* 4 步顺序分步向导条 */}
      <StepWizardBar
        title={showDetails ? t('opsEx.aud.wizPro') : t('opsEx.aud.wizSimple')}
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
      />

      {/* ======================================================== 第 1 步：选择直播间提取观众 ======================================================== */}
      {step === 'room' && (
        <div className="wiz-panel-stage">
          {showDetails && (
            <StepStageBanner
              stepNumber={1}
              title={t('opsEx.aud.s1ProTitle')}
              subtitle={t('opsEx.aud.s1Sub')}
              actions={
                <Button size="sm" kind="ghost" busy={loadingRooms} onClick={() => void loadActiveRooms()}>
                  {t('opsEx.aud.refreshHot')}
                </Button>
              }
            />
          )}

          <Card
            title={showDetails ? t('opsEx.aud.roomCardPro') : t('opsEx.aud.roomCardSimple')}
            subtitle={showDetails ? t('opsEx.aud.roomCardSub') : undefined}
            actions={
              !showDetails ? (
                <Button size="sm" kind="ghost" busy={loadingRooms} onClick={() => void loadActiveRooms()}>
                  {t('opsEx.aud.refreshRec')}
                </Button>
              ) : undefined
            }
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
                      ? t('opsEx.aud.roomPhPro')
                      : t('opsEx.aud.roomPhSimple')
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
                    ? (showDetails ? t('opsEx.aud.extractBusyPro') : t('opsEx.aud.extractBusySimple'))
                    : (showDetails ? t('opsEx.aud.extractBtnPro') : t('opsEx.aud.extractBtnSimple'))}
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
                      ? t('opsEx.aud.hotTitlePro', { n: activeRooms.length })
                      : t('opsEx.aud.hotTitleSimple', { n: activeRooms.length })}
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
                            {r.category || t('opsEx.aud.liveCatDefault')}
                          </span>
                        </div>
                        <div style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 4, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {r.title}
                        </div>
                        <div style={{ fontSize: 11, color: 'var(--fg3)', marginTop: 4 }}>
                          {t('opsEx.aud.onlineCount', { val: r.user_count ? r.user_count.toLocaleString(getLocaleTag()) : t('opsEx.aud.onlineHot') })}
                          {showDetails ? t('opsEx.aud.roomIdShort', { id: r.room_id.slice(-6) }) : ''}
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
                  alt={t('growthUi.audience.coverAlt')}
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
                  <Badge tone="ok">{t('opsEx.aud.liveBadge')}</Badge>
                </div>
                <div style={{ fontSize: '0.83rem', color: 'var(--fg2)', marginTop: 4 }}>
                  {t('opsEx.aud.anchorPrefix')}<strong style={{ color: 'var(--fg)' }}>{roomInfo.anchor_name}</strong>
                  {showDetails && (
                    <>
                      {t('opsEx.aud.roomIdPrefix')}<code>{roomInfo.room_id}</code>
                    </>
                  )}
                  {t('opsEx.aud.popPrefix', { n: roomInfo.user_count.toLocaleString(getLocaleTag()) })}
                  {showDetails ? t('opsEx.aud.fetchedAt', { t: roomInfo.fetched_at }) : ''}
                </div>
              </div>
              <div style={{ textAlign: 'right' }}>
                <div style={{ fontSize: '1.4rem', fontWeight: 700, color: '#6366f1' }}>
                  {audienceList.length} <span style={{ fontSize: '0.85rem', color: 'var(--fg2)' }}>{t('opsEx.aud.unitPerson')}</span>
                </div>
                <div style={{ fontSize: '0.75rem', color: 'var(--fg3)' }}>
                  {showDetails ? t('opsEx.aud.capturedPro') : t('opsEx.aud.capturedSimple')}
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
                ? t('opsEx.aud.pend1Pro')
                : t('opsEx.aud.pend1Simple')
            }
            readyHint={
              showDetails
                ? t('opsEx.aud.ready1Pro', { total: audienceList.length, pre: Math.min(20, audienceList.length) })
                : t('opsEx.aud.ready1Simple', { total: audienceList.length, pre: Math.min(20, audienceList.length) })
            }
          />
        </div>
      )}

      {/* ======================================================== 第 2 步：筛选并勾选目标受众 ======================================================== */}
      {step === 'select' && (
        <div className="wiz-panel-stage">
          {showDetails && (
            <StepStageBanner
              stepNumber={2}
              title={t('opsEx.aud.s2ProTitle')}
              subtitle={
                roomInfo
                  ? t('opsEx.aud.s2SubRoom', { name: roomInfo.anchor_name, id: roomInfo.room_id, n: audienceList.length })
                  : t('opsEx.aud.s2SubDefault')
              }
              actions={
                <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                  {t('opsEx.aud.changeRoomPro')}
                </Button>
              }
            />
          )}

          <Card
            title={showDetails ? t('opsEx.aud.listCardPro') : t('opsEx.aud.listCardSimple')}
            actions={
              !showDetails ? (
                <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                  {t('opsEx.aud.changeRoomSimple')}
                </Button>
              ) : undefined
            }
          >
            <Stack gap={14}>
              {/* 统计指标与快捷选择工具栏 */}
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span style={{ fontWeight: 600, fontSize: '0.95rem' }}>
                    {t('growthUi.audience.selectedCount', { selected: selectedUserIds.size, total: filteredUsers.length })}
                  </span>
                  <Badge tone="neutral">{showDetails ? t('opsEx.aud.totalExtracted', { n: audienceList.length }) : t('opsEx.aud.totalSimple', { n: audienceList.length })}</Badge>
                  <Badge tone="warn">{t('opsEx.aud.highValBadge', { n: audienceList.filter((u) => u.pay_level >= 10).length })}</Badge>
                  <Badge tone="info">{t('opsEx.aud.fansBadge', { n: audienceList.filter((u) => u.fans_club_name).length })}</Badge>
                </div>

                {/* 快捷批量选择按钮组 */}
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  <Button size="sm" kind="ghost" onClick={handleSelectAll}>
                    {t('opsEx.aud.selAll')}
                  </Button>
                  <Button size="sm" kind="ghost" onClick={handleInvertSelect}>
                    {t('opsEx.aud.selInvert')}
                  </Button>
                  <Button size="sm" kind="ghost" onClick={handleClearSelect}>
                    {t('opsEx.aud.selClear')}
                  </Button>
                  <Button size="sm" kind="default" onClick={handleSelectHighValueOnly}>
                    {t('opsEx.aud.selVip')}
                  </Button>
                  <Button size="sm" kind="default" onClick={handleSelectFansOnly}>
                    {t('opsEx.aud.selFans')}
                  </Button>
                </div>
              </div>

              {/* 筛选与搜索 */}
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                <div style={{ flex: '1 1 200px' }}>
                  <Input
                    placeholder={showDetails ? t('opsEx.aud.searchPhPro') : t('opsEx.aud.searchPhSimple')}
                    value={filterKeyword}
                    onChange={(val) => setFilterKeyword(val)}
                  />
                </div>
                <div style={{ width: 170 }}>
                  <Select
                    value={minPayLevel}
                    onChange={(val) => setMinPayLevel(val)}
                    options={[
                      { value: '0', label: t('opsEx.aud.lvAny') },
                      { value: '5', label: t('opsEx.aud.lv5') },
                      { value: '10', label: t('opsEx.aud.lv10') },
                      { value: '20', label: t('opsEx.aud.lv20') },
                      { value: '30', label: t('opsEx.aud.lv30') },
                    ]}
                  />
                </div>
                <Button
                  size="sm"
                  kind={fansOnly ? 'primary' : 'ghost'}
                  onClick={() => setFansOnly(!fansOnly)}
                >
                  {fansOnly ? t('opsEx.aud.fansOnlyOn') : t('opsEx.aud.fansOnlyOff')}
                </Button>
              </div>

              {/* 观众数据表格 */}
              {audienceList.length === 0 ? (
                <div style={{ padding: 36, textAlign: 'center', color: 'var(--fg2)', fontSize: 13 }}>
                  {showDetails
                    ? t('opsEx.aud.emptyUsersPro')
                    : t('opsEx.aud.emptyUsersSimple')}
                </div>
              ) : (
                <div
                  style={{
                    maxHeight: 460,
                    overflowY: 'auto',
                    overflowX: 'auto',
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
                        {showDetails && <th style={{ padding: '10px 8px', width: 64 }}>{t('opsEx.aud.colRank')}</th>}
                        <th style={{ padding: '10px 12px' }}>{showDetails ? t('opsEx.aud.colUserPro') : t('opsEx.aud.colUserSimple')}</th>
                        <th style={{ padding: '10px 12px', width: 120 }}>{showDetails ? t('opsEx.aud.colLvPro') : t('opsEx.aud.colLvSimple')}</th>
                        <th style={{ padding: '10px 12px', width: 130 }}>{t('opsEx.aud.fansClub')}</th>
                        {showDetails && <th style={{ padding: '10px 12px', width: 90 }}>{t('opsEx.aud.colTicket')}</th>}
                        <th style={{ padding: '10px 12px', width: 80, textAlign: 'center' }}>{t('opsEx.aud.colAction')}</th>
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
                                    alt={t('growthUi.audience.avatarAlt', { name: u.nickname })}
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
                                      {t('growthUi.audience.userId')}<code>{u.user_id}</code>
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
                                  💎 {t('growthUi.audience.spendLevel', { n: u.pay_level })}
                                </span>
                              ) : (
                                <span style={{ color: 'var(--text-muted, var(--fg3))', fontSize: '0.78rem' }}>{t('opsEx.aud.normalViewer')}</span>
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
                                  💖 {u.fans_club_name} {u.fans_level ? t('growthUi.audience.fanClubLevel', { n: u.fans_level }) : ''}
                                </span>
                              ) : (
                                <span style={{ color: 'var(--text-muted, var(--fg3))', fontSize: '0.75rem' }}>{t('opsEx.aud.noClub')}</span>
                              )}
                            </td>
                            {showDetails && (
                              <td style={{ padding: '8px 12px', color: 'var(--text-muted, var(--fg2))' }}>
                                {u.ticket_count ? u.ticket_count.toLocaleString(getLocaleTag()) : '—'}
                              </td>
                            )}
                            <td style={{ padding: '8px 12px', textAlign: 'center' }} onClick={(e) => e.stopPropagation()}>
                              <Button size="sm" kind="ghost" onClick={() => handleSingleSelect(u)}>
                                {t('opsEx.aud.sendBtn')}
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
            pendingHint={t('opsEx.aud.pend2')}
            readyHint={
              showDetails
                ? t('opsEx.aud.ready2Pro', { n: selectedUserIds.size })
                : t('opsEx.aud.ready2Simple', { n: selectedUserIds.size })
            }
          />
        </div>
      )}

      {/* ======================================================== 第 3 步：配置发信账号与私信模板 ======================================================== */}
      {step === 'compose' && (
        <div className="wiz-panel-stage">
          {showDetails && (
            <StepStageBanner
              stepNumber={3}
              title={t('opsEx.aud.s3ProTitle')}
              subtitle={t('opsEx.aud.s3Sub', { n: selectedUserIds.size })}
            />
          )}

          <Card title={showDetails ? t('opsEx.aud.cfgCardPro') : t('opsEx.aud.cfgCardSimple')}>
            <Stack gap={14}>
              {/* 账号与流控间隔设置 */}
              {showDetails ? (
                <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                  <div style={{ flex: '1 1 240px' }}>
                    <label style={{ fontSize: '0.85rem', fontWeight: 600, display: 'block', marginBottom: 4 }}>
                      {t('opsEx.aud.senderAccLbl')}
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
                          : [{ value: '', label: t('opsEx.aud.noHostedAcc') }]
                      }
                    />
                  </div>

                  <div style={{ width: 200 }}>
                    <label style={{ fontSize: '0.85rem', fontWeight: 600, display: 'block', marginBottom: 4 }}>
                      {t('opsEx.aud.intervalLbl')}
                    </label>
                    <Select
                      value={intervalSeconds}
                      onChange={(val) => setIntervalSeconds(val)}
                      options={[
                        { value: '1.0', label: t('opsEx.aud.int1') },
                        { value: '2.0', label: t('opsEx.aud.int2') },
                        { value: '3.0', label: t('opsEx.aud.int3') },
                        { value: '5.0', label: t('opsEx.aud.int5') },
                      ]}
                    />
                  </div>
                </div>
              ) : (
                accounts.length > 1 ? (
                  <div style={{ maxWidth: 320 }}>
                    <label style={{ fontSize: '0.85rem', fontWeight: 600, display: 'block', marginBottom: 4 }}>
                      {t('opsEx.aud.pickSenderSimple')}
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
                    {t('opsEx.aud.noBoundWarn')}
                  </div>
                ) : (
                  <div style={{ fontSize: 12.5, color: 'var(--fg2)' }}>
                    {t('growthUi.audience.senderSummary', { account: selectedAccountSimpleLabel, n: selectedUserIds.size })}
                  </div>
                )
              )}

              {/* 极简模式：一键套用推荐话术模板 */}
              {!showDetails && (
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--fg2)' }}>{t('opsEx.aud.quickTplLbl')}</span>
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
                    {showDetails ? t('opsEx.aud.tplLblPro') : t('opsEx.aud.tplLblSimple')}
                  </span>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    <Button size="sm" kind="ghost" onClick={() => insertMacro('{nickname}')}>
                      {showDetails ? t('opsEx.aud.insNickPro') : t('opsEx.aud.insNickSimple')}
                    </Button>
                    {showDetails && (
                      <>
                        <Button size="sm" kind="ghost" onClick={() => insertMacro('{pay_level}')}>
                          {t('opsEx.aud.insLv')}
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => insertMacro('{fans_club_name}')}>
                          {t('opsEx.aud.insClub')}
                        </Button>
                        <Button size="sm" kind="ghost" onClick={() => insertMacro('{rank}')}>
                          {t('opsEx.aud.insRank')}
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
                      ? t('opsEx.aud.tplPhPro')
                      : t('opsEx.aud.tplPhSimple')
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
                  {sampleSelectedUser
                    ? showDetails
                      ? t('growthUi.audience.previewDetailed', {
                          label: t('opsEx.aud.prevLblPro'),
                          name: sampleSelectedUser.nickname,
                          level: sampleSelectedUser.pay_level,
                        })
                      : t('growthUi.audience.previewRecipient', {
                          label: t('opsEx.aud.prevLblSimple'),
                          name: sampleSelectedUser.nickname,
                        })
                    : t('growthUi.audience.previewLabel', {
                        label: showDetails ? t('opsEx.aud.prevLblPro') : t('opsEx.aud.prevLblSimple'),
                      })}
                </div>
                <div style={{ color: '#6366f1', fontWeight: 500 }}>{previewMessage || t('opsEx.aud.prevEmpty')}</div>
              </div>
            </Stack>
          </Card>

          <StepWizardFooter
            steps={wizardSteps}
            activeId={step}
            onChange={setStep}
            pendingHint={
              showDetails
                ? t('opsEx.aud.pend3Pro')
                : t('opsEx.aud.pend3Simple')
            }
            readyHint={
              showDetails
                ? t('opsEx.aud.ready3Pro')
                : t('opsEx.aud.ready3Simple')
            }
          />
        </div>
      )}

      {/* ======================================================== 第 4 步：演练试跑、真实下发与流水 ======================================================== */}
      {step === 'send' && (
        <div className="wiz-panel-stage">
          {showDetails && (
            <StepStageBanner
              stepNumber={4}
              title={t('opsEx.aud.s4ProTitle')}
              subtitle={t('opsEx.aud.s4Sub')}
            />
          )}

          {/* 触达总览与下发控制台 */}
          <Card title={showDetails ? t('opsEx.aud.execCardPro') : t('opsEx.aud.execCardSimple')}>
            <Stack gap={14}>
              {/* 受众与配置摘要 */}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 10 }}>
                <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                  <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? t('opsEx.aud.statRecipPro') : t('opsEx.aud.statRecipSimple')}</div>
                  <div style={{ fontSize: 20, fontWeight: 800, color: '#6366f1', marginTop: 2 }}>
                    {selectedUserIds.size} {t('opsEx.aud.unitPerson')}
                  </div>
                </div>
                <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                  <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{t('opsEx.aud.senderAccLbl')}</div>
                  <div
                    style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)', marginTop: 6, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                    title={showDetails ? selectedAccountLabel : selectedAccountSimpleLabel}
                  >
                    {showDetails ? selectedAccountLabel : selectedAccountSimpleLabel}
                  </div>
                </div>
                {showDetails && (
                  <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{t('opsEx.aud.statPacing')}</div>
                    <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--fg)', marginTop: 4 }}>
                      {t('opsEx.aud.pacingVal', { s: intervalSeconds })}
                    </div>
                  </div>
                )}
                <div style={{ padding: '10px 12px', borderRadius: 8, background: 'var(--bg2)', border: '1px solid var(--line)' }}>
                  <div style={{ fontSize: 11.5, color: 'var(--fg3)' }}>{showDetails ? t('opsEx.aud.statEtaPro') : t('opsEx.aud.statEtaSimple')}</div>
                  <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--fg)', marginTop: 4 }}>
                    {t('opsEx.aud.etaVal', { s: estimatedSeconds })}
                  </div>
                </div>
              </div>

              {/* 选中受众预览标签 */}
              {selectedUsers.length > 0 && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--fg2)' }}>
                    {showDetails
                      ? t('opsEx.aud.recipListPro', { shown: Math.min(8, selectedUsers.length), total: selectedUsers.length })
                      : t('opsEx.aud.recipListSimple', { total: selectedUsers.length })}
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                    {selectedUsers.slice(0, 8).map((u) => (
                      <Badge key={u.user_id} tone={u.pay_level >= 10 ? 'warn' : 'neutral'}>
                        {u.nickname}{u.pay_level > 0 ? ` · Lv.${u.pay_level}` : ''}
                      </Badge>
                    ))}
                    {selectedUsers.length > 8 && (
                      <Badge tone="info">{t('opsEx.aud.moreRecips', { n: selectedUsers.length - 8 })}</Badge>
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
                  {showDetails ? t('opsEx.aud.samplePrevPro') : t('opsEx.aud.samplePrevSimple')}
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
                    <span>{showDetails ? t('opsEx.aud.dryTogglePro') : t('opsEx.aud.dryToggleSimple')}</span>
                  </label>
                  {dryRun ? (
                    <Badge tone="ok">{showDetails ? t('opsEx.aud.dryBadgePro') : t('opsEx.aud.dryBadgeSimple')}</Badge>
                  ) : (
                    <Badge tone="warn">{showDetails ? t('opsEx.aud.liveBadgePro') : t('opsEx.aud.liveBadgeSimple')}</Badge>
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
                        ? t('opsEx.aud.btnDryPro', { n: selectedUserIds.size })
                        : t('opsEx.aud.btnLivePro', { n: selectedUserIds.size }))
                    : (dryRun
                        ? t('opsEx.aud.btnDrySimple', { n: selectedUserIds.size })
                        : t('opsEx.aud.btnLiveSimple', { n: selectedUserIds.size }))}
                </Button>
              </div>

              {/* 执行进度提示 */}
              {isSending && (
                <div style={{ padding: '10px 14px', borderRadius: 8, background: 'rgba(59, 130, 246, 0.1)', border: '1px solid rgba(59, 130, 246, 0.25)', fontSize: 13, color: '#2563eb' }}>
                  {showDetails
                    ? t('opsEx.aud.runningPro', { mode: dryRun ? t('opsEx.aud.modeDry') : t('opsEx.aud.modeLive', { s: intervalSeconds }) })
                    : t('opsEx.aud.runningSimple', { act: dryRun ? t('opsEx.aud.actDry') : t('opsEx.aud.actLive') })}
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
                    ? t('opsEx.aud.summaryPro', { total: batchSummary.total, ok: batchSummary.success, fail: batchSummary.fail })
                    : t('opsEx.aud.summarySimple', { act: dryRun ? t('opsEx.aud.actDry') : t('opsEx.aud.actBatch'), total: batchSummary.total, ok: batchSummary.success, failPart: batchSummary.fail > 0 ? t('opsEx.aud.failPartSimple', { n: batchSummary.fail }) : '' })}
                </div>
              )}
            </Stack>
          </Card>

          {/* 触达执行明细流水表 */}
          <Card
            title={showDetails ? t('opsEx.aud.logTitlePro', { n: dispatchLogs.length }) : t('opsEx.aud.logTitleSimple', { n: dispatchLogs.length })}
            subtitle={showDetails ? t('opsEx.aud.logSubPro') : undefined}
          >
            {dispatchLogs.length === 0 ? (
              <div style={{ padding: 28, textAlign: 'center', color: 'var(--fg3)', fontSize: 13 }}>
                {showDetails
                  ? t('opsEx.aud.logEmptyPro', { btn: dryRun ? t('opsEx.aud.btnShortDryPro') : t('opsEx.aud.btnShortLivePro') })
                  : t('opsEx.aud.logEmptySimple', { btn: dryRun ? t('opsEx.aud.btnShortDrySimple') : t('opsEx.aud.btnShortLiveSimple') })}
              </div>
            ) : (
              <div
                style={{
                  maxHeight: 340,
                  overflowY: 'auto',
                  overflowX: 'auto',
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
                      {showDetails && <th style={{ padding: '8px 10px', width: 96 }}>{t('opsEx.aud.colTime')}</th>}
                      <th style={{ padding: '8px 10px', width: 90 }}>{t('opsEx.aud.colStatus')}</th>
                      <th style={{ padding: '8px 10px', width: 170 }}>{showDetails ? t('opsEx.aud.colRecipPro') : t('opsEx.aud.colRecipSimple')}</th>
                      <th style={{ padding: '8px 10px' }}>{showDetails ? t('opsEx.aud.colMsgPro') : t('opsEx.aud.colMsgSimple')}</th>
                      <th style={{ padding: '8px 10px', width: 140 }}>{showDetails ? t('opsEx.aud.colNotePro') : t('opsEx.aud.colNoteSimple')}</th>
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
                              ? (showDetails ? t('opsEx.aud.stDryPro') : t('opsEx.aud.stDrySimple'))
                              : log.ok
                              ? t('opsEx.aud.stSent')
                              : (showDetails ? t('opsEx.aud.stFailPro') : t('opsEx.aud.stFailSimple'))}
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
                ? t('opsEx.aud.pend4Pro')
                : t('opsEx.aud.pend4Simple')
            }
            readyHint={
              showDetails
                ? t('opsEx.aud.ready4Pro', { n: dispatchLogs.length })
                : t('opsEx.aud.ready4Simple', { n: dispatchLogs.length })
            }
            finishAction={
              <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                {showDetails ? t('opsEx.aud.nextRoomPro') : t('opsEx.aud.nextRoomSimple')}
              </Button>
            }
          />
        </div>
      )}

      {/* 真实发送二次确认弹窗（始终挂载） */}
      <Confirm
        open={confirmRealSend}
        danger
        title={showDetails ? t('opsEx.aud.cfmTitlePro') : t('opsEx.aud.cfmTitleSimple')}
        confirmLabel={showDetails ? t('opsEx.aud.cfmBtnPro') : t('opsEx.aud.cfmBtnSimple')}
        busy={isSending}
        onCancel={() => setConfirmRealSend(false)}
        onConfirm={() => {
          setConfirmRealSend(false)
          void executeBatchSend()
        }}
        body={
          showDetails ? (
            <p>
              {t('growthUi.audience.confirmDetailed', {
                account: selectedAccountLabel,
                n: selectedUserIds.size,
                seconds: Number(intervalSeconds) || 2.0,
              })}
            </p>
          ) : (
            <p>
              {t('growthUi.audience.confirmSimple', {
                account: selectedAccountSimpleLabel,
                n: selectedUserIds.size,
              })}
            </p>
          )
        }
      />
    </div>
  )
}
