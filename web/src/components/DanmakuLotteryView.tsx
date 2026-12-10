import { useState, useEffect, useCallback, useMemo } from 'react'
import { api } from '../api'
import { useAccount } from '../AccountContext'
import { Button, Card, Badge, Stack, Input, Select } from './ui'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from './StepWizard'

type LotteryStepId = 'room' | 'config' | 'run' | 'result'
const LOTTERY_FLOW_KEY = 'live.danmaku_lottery'

export interface GuardTask {
  task_id: string
  room_id: string
  web_rid?: string
  anchor_id?: string
  anchor_name?: string
  title: string
  account_id: string
  keyword: string
  prize_name: string
  draw_time: number
  countdown_s: number
  created_at: number
  status: 'WAITING' | 'ENTERING' | 'DRAWN' | 'WON' | 'CANCELLED'
  has_sent_danmaku: boolean
  entered_room: boolean
  result_msg: string
  remaining_seconds?: number
  draw_time_str?: string
  created_at_str?: string
}

export interface DetectRoomResult {
  ok: boolean
  room_id: string
  web_rid?: string
  anchor_id?: string
  anchor_name?: string
  title?: string
  user_count?: number
  cover?: string
  official_lottery?: Record<string, unknown>
  suggested_keyword?: string
  error?: string
}

export interface WinnerItem {
  round: number
  rank: number
  nickname: string
  user_id: string
  content: string
  prize: string
  drawn_at: string
}

export default function DanmakuLotteryView() {
  const { accounts, activeAccount } = useAccount()

  const [step, setStep] = useState<LotteryStepId>('room')
  const [flowMode, setFlowMode] = useStepFlowMode(LOTTERY_FLOW_KEY, 'sequential')
  const [mode, setMode] = useState<'audience' | 'host'>('audience')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [errMsg, setErrMsg] = useState('')

  // 1. 观众主动参与表单
  const [roomInput, setRoomInput] = useState('https://www.douyin.com/root/live/84864309638?anchor_id=4068657889033740')
  const [detectedRoom, setDetectedRoom] = useState<DetectRoomResult | null>(null)
  const [keyword, setKeyword] = useState('我要中大奖')
  const [prizeName, setPrizeName] = useState('主播宠粉大礼包')
  const [countdownMinutes, setCountdownMinutes] = useState('5')
  const [sendDanmaku, setSendDanmaku] = useState(true)
  const [selectedAccount, setSelectedAccount] = useState<string>(activeAccount?.account_id || '')

  // 守护任务列表
  const [guardTasks, setGuardTasks] = useState<GuardTask[]>([])

  // 2. 主播开奖表单与状态
  const [hostKeyword, setHostKeyword] = useState('我要中大奖')
  const [hostPrize, setHostPrize] = useState('精选宠粉礼包')
  const [hostWinnerCount, setHostWinnerCount] = useState('3')
  const [hostCountdownSeconds, setHostCountdownSeconds] = useState('60')
  const [hostStatus, setHostStatus] = useState<string>('IDLE')
  const [hostRemainingSeconds, setHostRemainingSeconds] = useState(0)
  const [hostParticipantsCount, setHostParticipantsCount] = useState(0)
  const [winnerHistory, setWinnerHistory] = useState<WinnerItem[]>([])

  useEffect(() => {
    if (activeAccount?.account_id && !selectedAccount) {
      setSelectedAccount(activeAccount.account_id)
    }
  }, [activeAccount, selectedAccount])

  // ------------------------------------------------ 刷新守护任务
  const loadGuardTasks = useCallback(async () => {
    try {
      const res = await api.post<{ ok: boolean; tasks?: GuardTask[] }>(
        '/api/plugins/live.ops.suite/action/list_guard_tasks',
        {},
      )
      if (res?.ok && Array.isArray(res.tasks)) {
        setGuardTasks(res.tasks)
      }
    } catch {
      // 忽略短轮询偶发报错
    }
  }, [])

  // ------------------------------------------------ 刷新主播状态
  const loadHostState = useCallback(async () => {
    try {
      const res = await api.post<{
        ok: boolean
        status?: string
        remaining_seconds?: number
        participants_count?: number
        keyword?: string
        prize?: string
      }>('/api/plugins/live.ops.suite/action/get_state', {})
      if (res?.ok) {
        if (res.status) setHostStatus(res.status)
        if (res.remaining_seconds !== undefined) setHostRemainingSeconds(res.remaining_seconds)
        if (res.participants_count !== undefined) setHostParticipantsCount(res.participants_count)
      }
    } catch {
      // ignore
    }
  }, [])

  // 定时每秒轮询一次守护任务与主播倒计时
  useEffect(() => {
    loadGuardTasks()
    loadHostState()
    const timer = setInterval(() => {
      loadGuardTasks()
      loadHostState()
    }, 2000)
    return () => clearInterval(timer)
  }, [loadGuardTasks, loadHostState])

  // ------------------------------------------------ 动作：探测房间
  const handleDetectRoom = async () => {
    if (!roomInput.trim()) {
      setErrMsg('请输入直播间链接或房间号')
      return
    }
    setBusy(true)
    setErrMsg('')
    setMsg('')
    try {
      const res = await api.post<DetectRoomResult>(
        '/api/plugins/live.ops.suite/action/detect_room',
        { room_input: roomInput.trim(), account_id: selectedAccount },
      )
      if (res?.ok) {
        setDetectedRoom(res)
        if (res.title) {
          setMsg(`成功识别直播间：【${res.title}】（主播：${res.anchor_name || '抖音主播'}）`)
        }
      } else {
        setErrMsg(res?.error || '无法识别该直播间')
      }
    } catch (e: unknown) {
      setErrMsg((e as Error)?.message || String(e))
    } finally {
      setBusy(false)
    }
  }

  // ------------------------------------------------ 动作：主动参加并开启守护
  const handleJoinLottery = async () => {
    if (!roomInput.trim()) {
      setErrMsg('请输入直播间链接或房间号')
      return
    }
    setBusy(true)
    setErrMsg('')
    setMsg('')
    try {
      const seconds = Math.max(10, parseInt(countdownMinutes || '5', 10) * 60)
      const res = await api.post<{ ok: boolean; message?: string; error?: string; task?: GuardTask }>(
        '/api/plugins/live.ops.suite/action/join_lottery',
        {
          room_input: roomInput.trim(),
          keyword: keyword.trim(),
          prize_name: prizeName.trim(),
          countdown_s: seconds,
          account_id: selectedAccount,
          send_danmaku: sendDanmaku,
        },
      )
      if (res?.ok) {
        setMsg(res.message || '已成功参与抽奖并建立开奖守护任务！')
        await loadGuardTasks()
        if (step === 'run') setStep('result')
      } else {
        setErrMsg(res?.error || '参与抽奖失败')
      }
    } catch (e: unknown) {
      setErrMsg((e as Error)?.message || String(e))
    } finally {
      setBusy(false)
    }
  }

  // ------------------------------------------------ 动作：取消守护任务
  const handleCancelTask = async (taskId: string) => {
    setBusy(true)
    try {
      await api.post('/api/plugins/live.ops.suite/action/cancel_guard_task', { task_id: taskId })
      await loadGuardTasks()
    } finally {
      setBusy(false)
    }
  }

  // ------------------------------------------------ 动作：手动结算开奖 (测试)
  const handleTriggerTaskDraw = async (taskId: string) => {
    setBusy(true)
    try {
      await api.post('/api/plugins/live.ops.suite/action/trigger_task_draw', { task_id: taskId })
      await loadGuardTasks()
    } finally {
      setBusy(false)
    }
  }

  // ------------------------------------------------ 动作：主播模式触发开奖
  const handleHostTriggerLottery = async () => {
    setBusy(true)
    setErrMsg('')
    setMsg('')
    try {
      const res = await api.post<{ ok: boolean }>(
        '/api/plugins/live.ops.suite/action/trigger_lottery',
        {
          keyword: hostKeyword.trim(),
          prize: hostPrize.trim(),
          winner_count: parseInt(hostWinnerCount || '3', 10),
          seconds: parseInt(hostCountdownSeconds || '60', 10),
        },
      )
      if (res?.ok) {
        setMsg('主播抽奖已开启！正在实时捕获观众弹幕口令...')
        await loadHostState()
      }
    } catch (e: unknown) {
      setErrMsg((e as Error)?.message || String(e))
    } finally {
      setBusy(false)
    }
  }

  // ------------------------------------------------ 动作：主播开奖摇号
  const handleHostDrawWinners = async () => {
    setBusy(true)
    setErrMsg('')
    setMsg('')
    try {
      const res = await api.post<{ ok: boolean; winners?: WinnerItem[] }>(
        '/api/plugins/live.ops.suite/action/draw_winners',
        {},
      )
      if (res?.ok && Array.isArray(res.winners)) {
        setWinnerHistory((prev) => [...(res.winners || []), ...prev])
        setMsg(`开奖完成！已抽出 ${res.winners.length} 名中奖观众！`)
        await loadHostState()
        if (step === 'run') setStep('result')
      }
    } catch (e: unknown) {
      setErrMsg((e as Error)?.message || String(e))
    } finally {
      setBusy(false)
    }
  }

  // 格式化时间秒数为 mm:ss
  const formatSeconds = (sec?: number) => {
    const s = Math.max(0, sec || 0)
    const m = Math.floor(s / 60)
    const rest = s % 60
    return `${String(m).padStart(2, '0')}:${String(rest).padStart(2, '0')}`
  }

  const step1Done = mode === 'host' || Boolean(detectedRoom?.ok)
  const step2Done =
    mode === 'audience'
      ? Boolean(keyword.trim() && (selectedAccount || accounts.length > 0))
      : Boolean(hostKeyword.trim() && hostPrize.trim())
  const step3Done = mode === 'audience' ? guardTasks.length > 0 : hostStatus === 'RUNNING'
  const step4Done =
    guardTasks.some((t) => t.status === 'WON' || t.status === 'DRAWN') || winnerHistory.length > 0

  const wizardSteps = useMemo<WizardStepDef<LotteryStepId>[]>(
    () => [
      {
        id: 'room',
        title: '选择模式与识别直播间',
        desc:
          mode === 'host'
            ? '已选主播主持模式，无需探测外部直播间'
            : detectedRoom?.ok
              ? `已识别：${detectedRoom.title || detectedRoom.room_id}`
              : '切换观众/主播模式，输入链接识别直播间与福袋',
        done: step1Done,
        unlocked: true,
        badge: mode === 'host' ? '主播模式' : detectedRoom?.ok ? '已识别' : '待识别',
      },
      {
        id: 'config',
        title: '配置口令、账号与倒计时',
        desc:
          mode === 'audience'
            ? step2Done
              ? `口令「${keyword.trim()}」· 倒计时 ${countdownMinutes} 分钟`
              : '填写抽奖口令、奖品、倒计时与参与账号'
            : step2Done
              ? `口令「${hostKeyword.trim()}」· ${hostPrize.trim()}`
              : '配置主播抽奖口令、奖品名、中奖人数与倒计时',
        done: step2Done,
        unlocked: step1Done,
        lockReason: '请先在第 1 步选择角色模式并识别目标直播间',
        badge: step2Done ? '已配置' : '待完善',
      },
      {
        id: 'run',
        title: '提交守护 / 启动主持监听',
        desc:
          mode === 'audience'
            ? step3Done
              ? `已建立 ${guardTasks.length} 个开奖守护任务`
              : '核对前置参数后提交主动参与与开奖守护'
            : step3Done
              ? `监听运行中 · 已捕获 ${hostParticipantsCount} 人`
              : '核对抽奖参数并启动弹幕口令实时监听',
        done: step3Done,
        unlocked: step1Done && step2Done,
        lockReason: !step1Done
          ? '请先完成第 1 步：选择模式与识别直播间'
          : '请先完成第 2 步：配置口令、账号与倒计时',
        badge:
          mode === 'audience'
            ? guardTasks.length > 0
              ? `${guardTasks.length} 个守护`
              : '待提交'
            : hostStatus === 'RUNNING'
              ? '监听中'
              : '待启动',
      },
      {
        id: 'result',
        title: '实时倒计时与中奖核验',
        desc:
          mode === 'audience'
            ? `守护队列 ${guardTasks.length} 条 · 实时倒计时与开奖结果核验`
            : `历史中奖归档 ${winnerHistory.length} 条 · 实时开奖记录`,
        done: step4Done,
        unlocked: step1Done && step2Done && step3Done,
        lockReason: !step1Done
          ? '请先完成第 1 步直播间识别'
          : !step2Done
            ? '请先完成第 2 步口令与参数配置'
            : '请先在第 3 步提交守护任务或启动主持监听',
        badge:
          mode === 'audience'
            ? `${guardTasks.length} 条队列`
            : `${winnerHistory.length} 名中奖`,
      },
    ],
    [
      mode,
      detectedRoom,
      step1Done,
      step2Done,
      step3Done,
      step4Done,
      keyword,
      countdownMinutes,
      hostKeyword,
      hostPrize,
      guardTasks.length,
      hostParticipantsCount,
      hostStatus,
      winnerHistory.length,
    ],
  )

  const handleModeSwitch = (nextMode: 'audience' | 'host') => {
    setMode(nextMode)
    if (flowMode === 'sequential' && nextMode === 'audience' && !detectedRoom?.ok && step !== 'room') {
      setStep('room')
    }
  }

  const activeIdx = Math.max(0, wizardSteps.findIndex((s) => s.id === step))
  const activeStepDef = wizardSteps[activeIdx]

  const stageSubtitles: Record<LotteryStepId, string> = {
    room:
      mode === 'audience'
        ? '选择「观众主动参与」模式并输入直播间链接或房间号，完成直播间状态与福袋识别'
        : '已切换为「主播主持弹幕抽奖」模式，可直接推进至第 2 步配置口令与奖品',
    config:
      mode === 'audience'
        ? '设置参与口令、目标奖品名称、开奖倒计时、执行账号及是否主动发送口令弹幕'
        : '设置直播间抽奖口令、奖品名称、中奖名额与本轮倒计时秒数',
    run:
      mode === 'audience'
        ? '复核已识别直播间与口令配置后，一键提交参与抽奖并建立自动进房开奖守护'
        : '复核主播开奖参数后启动弹幕监听，或对进行中的轮次执行摇号开奖',
    result:
      mode === 'audience'
        ? '查看实时倒计时守护任务队列、执行提前手动结算测试或取消守护'
        : '实时查看历史中奖观众归档，也可对进行中的监听轮次立即摇号开奖',
  }

  const pendingHint =
    step === 'room'
      ? '请输入直播间链接并点击「智能识别房间并提取福袋」（或切换为主播主持模式）'
      : step === 'config'
        ? mode === 'audience'
          ? '请填写抽奖口令并确认已绑定至少一个可用账号'
          : '请填写完整的抽奖口令与奖品名称'
        : step === 'run'
          ? mode === 'audience'
            ? '请点击「主动参加并开启开奖守护」建立守护任务'
            : '请点击「开启新一轮弹幕口令抽奖」启动主持监听'
          : mode === 'audience'
            ? '等待倒计时开奖或点击任务卡片「立即手动开奖」核验结果'
            : '开奖完成后中奖观众将自动归档至此列表'

  const readyHint =
    step === 'room'
      ? mode === 'host'
        ? '已选定主播主持模式，可进入第 2 步配置开奖参数'
        : '直播间已成功识别，可进入第 2 步配置口令与倒计时'
      : step === 'config'
        ? '抽奖口令与参数已配置就绪，可进入第 3 步提交执行'
        : step === 'run'
          ? mode === 'audience'
            ? '开奖守护任务已建立，可前往第 4 步查看实时倒计时与中奖核验'
            : '主持监听已启动，可前往第 4 步查看中奖核验与历史归档'
          : '已有开奖/中奖记录，可继续管理守护队列或发起新一轮'

  const audienceCanJoin = Boolean(detectedRoom?.ok && keyword.trim())
  const hostCanStart = Boolean(hostKeyword.trim() && hostPrize.trim())
  const selectedAccountObj = selectedAccount
    ? accounts.find((a) => a.account_id === selectedAccount)
    : undefined
  const selectedAccountLabel: string = selectedAccount
    ? String(selectedAccountObj?.label || selectedAccountObj?.nickname || selectedAccount)
    : '系统默认可用账号'

  return (
    <Stack gap={16}>
      {/* 顶部总控概览卡片 */}
      <div className="plugin-workbench-card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: 14 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 24 }}>🎁</span>
              <h2 style={{ margin: 0, fontSize: 18, fontWeight: 800, color: 'var(--fg)' }}>
                直播间弹幕抽奖与互动守护 (真实开奖)
              </h2>
              <span className="plugin-tag-pill">
                官方插件 · danmaku.lottery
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
                🟢 倒计时秒级守护运行中
              </span>
            </div>
            <p style={{ margin: 0, fontSize: 13, color: 'var(--fg2)', lineHeight: 1.5 }}>
              全自动秒级识别直播间弹幕抽奖与福袋 · 精确倒计时守护提前自动进房 · 抽奖口令自动发送与中奖实时核验
            </p>
          </div>

          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <Badge tone="info">
              {mode === 'audience' ? '🎯 观众参与与守护' : '🎤 主播主持开奖'}
            </Badge>
            <Badge tone={guardTasks.length > 0 ? 'ok' : 'neutral'}>
              守护队列 {guardTasks.length}
            </Badge>
            {hostStatus === 'RUNNING' && (
              <Badge tone="warn">监听中 · {formatSeconds(hostRemainingSeconds)}</Badge>
            )}
          </div>
        </div>

        {errMsg && (
          <div style={{ padding: '10px 14px', background: 'rgba(239, 68, 68, 0.1)', border: '1px solid rgba(239, 68, 68, 0.25)', borderRadius: 8, color: '#ef4444', fontSize: 13 }}>
            ❌ {errMsg}
          </div>
        )}
        {msg && (
          <div style={{ padding: '10px 14px', background: 'rgba(16, 185, 129, 0.1)', border: '1px solid rgba(16, 185, 129, 0.25)', borderRadius: 8, color: '#059669', fontSize: 13 }}>
            ✅ {msg}
          </div>
        )}
      </div>

      {/* 统一 4 步向导条（支持 🔒 顺序操作 / 🎛️ 自定义操作） */}
      <StepWizardBar
        title="弹幕抽奖与开奖守护向导"
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
        flowKey={LOTTERY_FLOW_KEY}
        mode={flowMode}
        onModeChange={setFlowMode}
        allowFreeMode
      />

      <StepStageBanner
        stepNumber={activeIdx + 1}
        title={activeStepDef.title}
        subtitle={stageSubtitles[step]}
        actions={
          step !== 'result' &&
          (guardTasks.length > 0 || winnerHistory.length > 0) &&
          (flowMode === 'custom' || (step1Done && step2Done && step3Done)) ? (
            <Button size="sm" kind="ghost" onClick={() => setStep('result')}>
              📋 查看守护与开奖结果 ({mode === 'audience' ? guardTasks.length : winnerHistory.length})
            </Button>
          ) : null
        }
      />

      {/* ======================================================== 第 1 步：选择模式与识别直播间 ======================================================== */}
      {step === 'room' && (
        <div className="wiz-panel-stage">
          <Card title="1. 选择互动角色模式">
            <Stack gap={12}>
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                <Button
                  size="sm"
                  kind={mode === 'audience' ? 'primary' : 'ghost'}
                  onClick={() => handleModeSwitch('audience')}
                >
                  🎯 观众主动参与 & 开奖守护
                </Button>
                <Button
                  size="sm"
                  kind={mode === 'host' ? 'primary' : 'ghost'}
                  onClick={() => handleModeSwitch('host')}
                >
                  🎤 主播主持弹幕抽奖
                </Button>
              </div>
              <div className="muted hint" style={{ fontSize: 12.5 }}>
                {mode === 'audience'
                  ? '观众模式：先识别目标直播间获取房间信息与福袋状态，再配置口令、账号与倒计时自动进房守护。'
                  : '主播模式：直接面向当前直播间发起弹幕口令抽奖并实时捕获观众口令，无需先探测外部房间链接。'}
              </div>
            </Stack>
          </Card>

          <Card title={mode === 'audience' ? '2. 识别目标直播间与福袋' : '2. 直播间探测（主播模式可选）'}>
            <Stack gap={14}>
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', width: '100%', flexWrap: 'wrap' }}>
                <input
                  type="text"
                  className="plugin-search-input"
                  value={roomInput}
                  onChange={(e) => setRoomInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void handleDetectRoom()
                  }}
                  placeholder="输入直播间完整链接或 84864309638 / 272138639768..."
                  disabled={busy}
                />
                <button
                  type="button"
                  className="plugin-action-btn"
                  disabled={busy || !roomInput.trim()}
                  onClick={handleDetectRoom}
                >
                  {busy ? '⏳ 正在识别房间...' : '🔍 智能识别房间并提取福袋'}
                </button>
              </div>

              {/* 快捷指定精选直播间芯片列表 */}
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
                <span style={{ fontWeight: 700, color: 'var(--fg2)' }}>📌 快捷指定精选直播间:</span>
                <div
                  onClick={() => {
                    setRoomInput('https://www.douyin.com/root/live/84864309638?anchor_id=4068657889033740')
                    setPrizeName('飞弟Agent笔记粉丝礼包')
                  }}
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                    padding: '4px 10px',
                    borderRadius: 6,
                    background: 'var(--bg3)',
                    border: '1px solid var(--line)',
                    cursor: 'pointer',
                    color: 'var(--accent)',
                    fontWeight: 600,
                  }}
                >
                  📺 飞弟Agent笔记 (日常直播) [84864309638]
                </div>
                <div
                  onClick={() => {
                    setRoomInput('https://live.douyin.com/272138639768?anchor_id=1201081745671688')
                    setPrizeName('雷鸟智能眼镜周边福袋')
                  }}
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                    padding: '4px 10px',
                    borderRadius: 6,
                    background: 'var(--bg3)',
                    border: '1px solid var(--line)',
                    cursor: 'pointer',
                    color: 'var(--accent)',
                    fontWeight: 600,
                  }}
                >
                  🛍️ 雷鸟智能眼镜官方旗舰店 (带货直播) [272138639768]
                </div>
              </div>

              {detectedRoom && (
                <div style={{ padding: '12px 14px', background: 'var(--bg-subtle, var(--bg2))', border: '1px solid var(--line)', borderRadius: 8, display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                  <div>
                    <div style={{ fontWeight: 600, fontSize: 14 }}>
                      📺 {detectedRoom.title || '精选直播间'}
                    </div>
                    <div className="muted hint" style={{ marginTop: 4 }}>
                      主播：<strong>{detectedRoom.anchor_name || '抖音主播'}</strong> · 房间号：<code>{detectedRoom.room_id}</code>
                      {detectedRoom.user_count ? ` · 在线观众：${detectedRoom.user_count} 人` : ''}
                    </div>
                  </div>
                  <Badge tone="ok">直播开播中</Badge>
                </div>
              )}
            </Stack>
          </Card>
        </div>
      )}

      {/* ======================================================== 第 2 步：配置口令、账号与倒计时 ======================================================== */}
      {step === 'config' && (
        <div className="wiz-panel-stage">
          {mode === 'audience' && !step1Done && (
            <div className="wiz-custom-banner">
              <span>
                ⚠️ 尚未完成第 1 步直播间识别（当前未检测到有效直播间状态），建议先识别直播间再提交守护。
              </span>
              <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                ← 前往第 1 步识别直播间
              </Button>
            </div>
          )}

          {mode === 'audience' ? (
            <Card title="🎯 观众主动参与抽奖与参数设置">
              <Stack gap={14}>
                {detectedRoom && (
                  <div style={{ padding: '12px 14px', background: 'var(--bg-subtle, var(--bg2))', border: '1px solid var(--line)', borderRadius: 8, display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                    <div>
                      <div style={{ fontWeight: 600, fontSize: 14 }}>
                        📺 {detectedRoom.title || '精选直播间'}
                      </div>
                      <div className="muted hint" style={{ marginTop: 4 }}>
                        主播：<strong>{detectedRoom.anchor_name || '抖音主播'}</strong> · 房间号：<code>{detectedRoom.room_id}</code>
                        {detectedRoom.user_count ? ` · 在线观众：${detectedRoom.user_count} 人` : ''}
                      </div>
                    </div>
                    <Badge tone="ok">直播开播中</Badge>
                  </div>
                )}

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
                  <div className="form-item">
                    <label className="label">参与抽奖口令 (弹幕内容)</label>
                    <Input value={keyword} onChange={setKeyword} placeholder="例如：我要中大奖" />
                  </div>
                  <div className="form-item">
                    <label className="label">目标奖品名称</label>
                    <Input value={prizeName} onChange={setPrizeName} placeholder="例如：精选宠粉礼包" />
                  </div>
                  <div className="form-item">
                    <label className="label">开奖倒计时 (分钟)</label>
                    <Select
                      value={countdownMinutes}
                      onChange={setCountdownMinutes}
                      options={[
                        { value: '0.5', label: '⚡ 30 秒 (极速测试)' },
                        { value: '1', label: '⏱️ 1 分钟' },
                        { value: '3', label: '⏱️ 3 分钟' },
                        { value: '5', label: '⏱️ 5 分钟 (默认福袋时长)' },
                        { value: '10', label: '⏱️ 10 分钟 (大额福袋)' },
                      ]}
                    />
                  </div>
                  <div className="form-item">
                    <label className="label">使用账号</label>
                    <Select
                      value={selectedAccount}
                      onChange={setSelectedAccount}
                      options={[
                        { value: '', label: '系统默认可用账号' },
                        ...(accounts || []).map((a) => ({
                          value: a.account_id,
                          label: `${a.label || a.nickname || a.account_id} (${a.account_id.slice(0, 8)})`,
                        })),
                      ]}
                    />
                  </div>
                </div>

                {!selectedAccount && accounts.length === 0 && (
                  <div className="muted hint" style={{ fontSize: 12 }}>
                    提示：当前账号列表为空，请先绑定抖音账号后再按顺序推进（或切至自定义操作使用系统默认账号测试）。
                  </div>
                )}

                <div style={{ paddingTop: 8, borderTop: '1px solid var(--border, var(--line))' }}>
                  <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={sendDanmaku}
                      onChange={(e) => setSendDanmaku(e.target.checked)}
                    />
                    <span>主动向直播间发送抽奖口令弹幕 (确认参加资格)</span>
                  </label>
                </div>
              </Stack>
            </Card>
          ) : (
            <Card title="🎤 主播自主发起弹幕口令抽奖参数">
              <Stack gap={14}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 12 }}>
                  <div className="form-item">
                    <label className="label">抽奖口令 (观众发送的内容)</label>
                    <Input value={hostKeyword} onChange={setHostKeyword} placeholder="例如：我要中大奖" />
                  </div>
                  <div className="form-item">
                    <label className="label">奖品名称</label>
                    <Input value={hostPrize} onChange={setHostPrize} placeholder="例如：精选宠粉礼包" />
                  </div>
                  <div className="form-item">
                    <label className="label">中奖名额 (人)</label>
                    <Input value={hostWinnerCount} onChange={setHostWinnerCount} placeholder="例如：3" />
                  </div>
                  <div className="form-item">
                    <label className="label">倒计时 (秒)</label>
                    <Input value={hostCountdownSeconds} onChange={setHostCountdownSeconds} placeholder="例如：60" />
                  </div>
                </div>
              </Stack>
            </Card>
          )}
        </div>
      )}

      {/* ======================================================== 第 3 步：提交守护 / 启动主持监听 ======================================================== */}
      {step === 'run' && (
        <div className="wiz-panel-stage">
          {/* 前置条件核对与快速跳转条 */}
          {(!step1Done || !step2Done) && (
            <div className="wiz-custom-banner">
              <span>
                ⚠️ 存在未完成的前置步骤：
                {!step1Done ? '【第 1 步 识别直播间】' : ''}
                {!step2Done ? '【第 2 步 配置口令与参数】' : ''}
                ，请补齐后再提交。
              </span>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {!step1Done && (
                  <>
                    <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                      ← 返回第 1 步
                    </Button>
                    {mode === 'audience' && roomInput.trim() && (
                      <Button size="sm" kind="primary" busy={busy} onClick={() => void handleDetectRoom()}>
                        🔍 立即识别当前链接
                      </Button>
                    )}
                  </>
                )}
                {!step2Done && (
                  <Button size="sm" kind="ghost" onClick={() => setStep('config')}>
                    ← 返回第 2 步配置
                  </Button>
                )}
              </div>
            </div>
          )}

          {mode === 'audience' ? (
            <Card title="🚀 核对前置参数并提交开奖守护">
              <Stack gap={14}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 10 }}>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>目标直播间</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>
                      {detectedRoom?.ok ? `${detectedRoom.title || '直播间'} (${detectedRoom.room_id})` : '未识别'}
                    </div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>口令与奖品</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>
                      {keyword.trim() || '未填写'} · {prizeName.trim() || '未填写'}
                    </div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>倒计时与弹幕</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>
                      {countdownMinutes} 分钟 · {sendDanmaku ? '发送口令弹幕' : '仅静默守护'}
                    </div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>执行账号</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{selectedAccountLabel}</div>
                  </div>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10, paddingTop: 8, borderTop: '1px solid var(--border, var(--line))' }}>
                  <div className="muted hint" style={{ fontSize: 12.5 }}>
                    {audienceCanJoin
                      ? '全部必要前置条件已就绪，点击下方按钮即可参与并建立秒级倒计时守护。'
                      : '需完成目标直播间识别且抽奖口令非空后方可提交守护。'}
                  </div>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                    {guardTasks.length > 0 && (
                      <Button size="sm" kind="ghost" onClick={() => setStep('result')}>
                        查看已有 {guardTasks.length} 个守护任务 →
                      </Button>
                    )}
                    <Button
                      size="md"
                      kind="primary"
                      busy={busy}
                      disabled={!audienceCanJoin}
                      title={!audienceCanJoin ? '请先在第 1 步识别直播间并在第 2 步填写口令' : '主动参加并开启开奖守护'}
                      onClick={handleJoinLottery}
                    >
                      🚀 主动参加并开启开奖守护
                    </Button>
                  </div>
                </div>
              </Stack>
            </Card>
          ) : (
            <Card title="🎤 核对主持参数并启动弹幕抽奖">
              <Stack gap={14}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 10 }}>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>抽奖口令</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{hostKeyword.trim() || '未填写'}</div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>奖品名称</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{hostPrize.trim() || '未填写'}</div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>中奖名额</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{hostWinnerCount || '3'} 人</div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>倒计时长</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{hostCountdownSeconds || '60'} 秒</div>
                  </div>
                </div>

                <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap', paddingTop: 8, borderTop: '1px solid var(--border, var(--line))' }}>
                  {hostStatus !== 'RUNNING' ? (
                    <Button
                      size="md"
                      kind="primary"
                      busy={busy}
                      disabled={!hostCanStart}
                      title={!hostCanStart ? '请先在第 2 步填写抽奖口令与奖品名称' : '开启新一轮弹幕口令抽奖'}
                      onClick={handleHostTriggerLottery}
                    >
                      ▶ 开启新一轮弹幕口令抽奖
                    </Button>
                  ) : (
                    <>
                      <Button size="md" kind="danger" busy={busy} onClick={handleHostDrawWinners}>
                        🎲 立即摇号开奖 (剩余 {formatSeconds(hostRemainingSeconds)})
                      </Button>
                      <span style={{ fontSize: 14, color: 'var(--primary, #1890ff)' }}>
                        正在监听直播间弹幕... 已捕获 <strong>{hostParticipantsCount}</strong> 名有效观众
                      </span>
                    </>
                  )}
                </div>
              </Stack>
            </Card>
          )}
        </div>
      )}

      {/* ======================================================== 第 4 步：实时倒计时与中奖核验 ======================================================== */}
      {step === 'result' && (
        <div className="wiz-panel-stage">
          {mode === 'audience' ? (
            <>
              {guardTasks.length === 0 && (
                <div className="wiz-custom-banner">
                  <span>
                    💡 当前守护队列为空。完成前置直播间识别与参数配置后，即可在第 3 步一键提交开奖守护。
                  </span>
                  <div style={{ display: 'flex', gap: 8 }}>
                    {!step1Done ? (
                      <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                        ← 前往第 1 步识别直播间
                      </Button>
                    ) : (
                      <Button size="sm" kind="ghost" onClick={() => setStep('run')}>
                        ← 前往第 3 步提交守护
                      </Button>
                    )}
                  </div>
                </div>
              )}

              {/* 守护任务卡片列表 */}
              <Card title={`📋 开奖守护任务队列 (${guardTasks.length})`}>
                {guardTasks.length === 0 ? (
                  <div style={{ textAlign: 'center', padding: '30px 0', color: 'var(--text-muted, #999)' }}>
                    暂无正在守护的开奖任务。完成第 1~3 步并点击【主动参加并开启开奖守护】即可建立！
                  </div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                    {guardTasks.map((t) => {
                      const rem = t.remaining_seconds ?? 0
                      const isWaiting = t.status === 'WAITING'
                      const isEntering = t.status === 'ENTERING'
                      const isWon = t.status === 'WON'
                      const isDrawn = t.status === 'DRAWN'

                      return (
                        <div
                          key={t.task_id}
                          style={{
                            padding: '14px 16px',
                            border: isWon ? '2px solid var(--ok, #52c41a)' : '1px solid var(--border, #e8e8e8)',
                            borderRadius: 8,
                            background: isWon ? 'var(--bg-success, #f6ffed)' : 'var(--bg-card, var(--bg))',
                          }}
                        >
                          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8, flexWrap: 'wrap', gap: 8 }}>
                            <div style={{ fontWeight: 600, fontSize: 15 }}>
                              🎁 【{t.title}】
                              <span style={{ fontWeight: 400, fontSize: 13, color: 'var(--text-muted, #666)', marginLeft: 8 }}>
                                主播：{t.anchor_name || '抖音主播'}
                              </span>
                            </div>
                            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                              {isWaiting && <Badge tone="neutral">⏳ 倒计时中</Badge>}
                              {isEntering && <Badge tone="warn">🚪 已提前进入房间</Badge>}
                              {isWon && <Badge tone="ok">🎉 恭喜中奖！</Badge>}
                              {isDrawn && <Badge tone="neutral">已开奖</Badge>}
                              {t.status === 'CANCELLED' && <Badge tone="bad">已取消</Badge>}

                              {(isWaiting || isEntering) && (
                                <span style={{ fontSize: 16, fontWeight: 700, color: 'var(--primary, #1890ff)', fontFamily: 'monospace' }}>
                                  {formatSeconds(rem)}
                                </span>
                              )}
                            </div>
                          </div>

                          <div style={{ fontSize: 13, color: 'var(--text-muted, #666)', marginBottom: 8, display: 'flex', gap: 16, flexWrap: 'wrap' }}>
                            <span>口令：<strong>{t.keyword}</strong></span>
                            <span>奖品：<strong>{t.prize_name}</strong></span>
                            <span>使用账号：<code>{t.account_id}</code></span>
                            <span>开奖时间：{t.draw_time_str || '计算中'}</span>
                          </div>

                          <div style={{ padding: '8px 12px', background: 'rgba(0,0,0,0.03)', borderRadius: 6, fontSize: 12, color: 'var(--text-subtle, #555)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                            <span>💡 {t.result_msg || '开奖守护中...'}</span>
                            <div style={{ display: 'flex', gap: 8 }}>
                              {(isWaiting || isEntering) && (
                                <>
                                  <Button size="sm" kind="ghost" onClick={() => handleTriggerTaskDraw(t.task_id)}>
                                    立即手动开奖
                                  </Button>
                                  <Button size="sm" kind="danger" onClick={() => handleCancelTask(t.task_id)}>
                                    取消守护
                                  </Button>
                                </>
                              )}
                            </div>
                          </div>
                        </div>
                      )
                    })}
                  </div>
                )}
              </Card>
            </>
          ) : (
            <>
              {hostStatus === 'RUNNING' ? (
                <div className="wiz-custom-banner">
                  <span>
                    🟢 主播抽奖正在监听弹幕（剩余 <strong>{formatSeconds(hostRemainingSeconds)}</strong> · 已捕获 <strong>{hostParticipantsCount}</strong> 名有效观众）
                  </span>
                  <Button size="sm" kind="danger" busy={busy} onClick={handleHostDrawWinners}>
                    🎲 立即摇号开奖
                  </Button>
                </div>
              ) : winnerHistory.length === 0 ? (
                <div className="wiz-custom-banner">
                  <span>💡 当前暂无历史开奖记录，可前往第 3 步开启新一轮弹幕口令抽奖。</span>
                  <Button size="sm" kind="ghost" onClick={() => setStep('run')}>
                    ← 前往第 3 步启动监听
                  </Button>
                </div>
              ) : null}

              {/* 历史中奖记录 */}
              <Card title="🏆 中奖观众历史归档">
                {winnerHistory.length === 0 ? (
                  <div style={{ textAlign: 'center', padding: '24px 0', color: 'var(--text-muted, #999)' }}>
                    暂无历史开奖记录
                  </div>
                ) : (
                  <table className="table" style={{ width: '100%' }}>
                    <thead>
                      <tr>
                        <th>名次</th>
                        <th>中奖观众</th>
                        <th>UID</th>
                        <th>命中弹幕口令</th>
                        <th>奖品</th>
                        <th>中奖时间</th>
                      </tr>
                    </thead>
                    <tbody>
                      {winnerHistory.map((w, idx) => (
                        <tr key={`${w.user_id}_${idx}`}>
                          <td>
                            <Badge tone={w.rank === 1 ? 'ok' : 'neutral'}>第 {w.rank} 名</Badge>
                          </td>
                          <td><strong>{w.nickname}</strong></td>
                          <td><code>{w.user_id}</code></td>
                          <td>{w.content}</td>
                          <td>{w.prize}</td>
                          <td style={{ color: 'var(--text-muted, #888)' }}>{w.drawn_at}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </Card>
            </>
          )}
        </div>
      )}

      {/* 底部推进条 */}
      <StepWizardFooter
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
        flowKey={LOTTERY_FLOW_KEY}
        mode={flowMode}
        pendingHint={pendingHint}
        readyHint={readyHint}
        finishAction={
          <Button
            size="sm"
            kind="primary"
            onClick={() => setStep(mode === 'audience' ? 'room' : 'config')}
          >
            ➕ 发起新一轮抽奖 / 守护
          </Button>
        }
      />
    </Stack>
  )
}
