import { t, useLang } from '../i18n'
import { useState, useEffect, useCallback, useMemo } from 'react'
import { api } from '../api'
import { useAccount } from '../AccountContext'
import { usePageActive } from '../app/PageActivityContext'
import { Button, Card, Badge, Stack, Input, Select } from './ui'
import { HelpTipPopover } from './HelpTip'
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
  const [lang] = useLang()
  const pageActive = usePageActive()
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
  const [keyword, setKeyword] = useState(t('liveStd.k1338'))
  const [prizeName, setPrizeName] = useState(t('liveStd.k1339'))
  const [countdownMinutes, setCountdownMinutes] = useState('5')
  const [sendDanmaku, setSendDanmaku] = useState(true)
  const selectedAccount = activeAccount?.account_id || ''

  // 守护任务列表
  const [guardTasks, setGuardTasks] = useState<GuardTask[]>([])

  // 2. 主播开奖表单与状态
  const [hostKeyword, setHostKeyword] = useState(t('liveStd.k1338'))
  const [hostPrize, setHostPrize] = useState(t('liveStd.k1337'))
  const [hostWinnerCount, setHostWinnerCount] = useState('3')
  const [hostCountdownSeconds, setHostCountdownSeconds] = useState('60')
  const [hostStatus, setHostStatus] = useState<string>('IDLE')
  const [hostRemainingSeconds, setHostRemainingSeconds] = useState(0)
  const [hostParticipantsCount, setHostParticipantsCount] = useState(0)
  const [winnerHistory, setWinnerHistory] = useState<WinnerItem[]>([])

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

  // 定时轮询守护任务与主播倒计时（非激活页或标签页隐藏时自动暂停，避免后台持续请求）
  useEffect(() => {
    if (!pageActive) return
    const tick = () => {
      if (document.hidden) return
      void loadGuardTasks()
      void loadHostState()
    }
    tick()
    const timer = setInterval(tick, 2000)
    const onVis = () => {
      if (!document.hidden) tick()
    }
    document.addEventListener('visibilitychange', onVis)
    return () => {
      clearInterval(timer)
      document.removeEventListener('visibilitychange', onVis)
    }
  }, [loadGuardTasks, loadHostState, pageActive])

  // ------------------------------------------------ 动作：探测房间
  const handleDetectRoom = async () => {
    if (!roomInput.trim()) {
      setErrMsg(t('liveStd.k1334'))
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
          setMsg(t('liveStd.k1336', { v0: res.title, v1: res.anchor_name || t('liveStd.k1179') }))
        }
      } else {
        setErrMsg(res?.error || t('liveStd.k1335'))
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
      setErrMsg(t('liveStd.k1334'))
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
        setMsg(res.message || t('liveStd.k1333'))
        await loadGuardTasks()
        if (step === 'run') setStep('result')
      } else {
        setErrMsg(res?.error || t('liveStd.k1332'))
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
        setMsg(t('liveStd.k1331'))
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
        setMsg(t('liveStd.k1330', { v0: res.winners.length }))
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
        title: t('liveStd.k1329'),
        desc:
          mode === 'host'
            ? t('liveStd.k1328')
            : detectedRoom?.ok
              ? t('liveStd.k1327', { v0: detectedRoom.title || detectedRoom.room_id })
              : t('liveStd.k1326'),
        done: step1Done,
        unlocked: true,
        badge: mode === 'host' ? t('liveStd.k1325') : detectedRoom?.ok ? t('liveStd.k1324') : t('liveStd.k1323'),
      },
      {
        id: 'config',
        title: t('liveStd.k1322'),
        desc:
          mode === 'audience'
            ? step2Done
              ? t('liveStd.k1321', { v0: keyword.trim(), v1: countdownMinutes })
              : t('liveStd.k1320')
            : step2Done
              ? t('liveStd.k1319', { v0: hostKeyword.trim(), v1: hostPrize.trim() })
              : t('liveStd.k1318'),
        done: step2Done,
        unlocked: step1Done,
        lockReason: t('liveStd.k1317'),
        badge: step2Done ? t('liveStd.k1316') : t('liveStd.k1315'),
      },
      {
        id: 'run',
        title: t('liveStd.k1314'),
        desc:
          mode === 'audience'
            ? step3Done
              ? t('liveStd.k1313', { v0: guardTasks.length })
              : t('liveStd.k1312')
            : step3Done
              ? t('liveStd.k1311', { v0: hostParticipantsCount })
              : t('liveStd.k1310'),
        done: step3Done,
        unlocked: step1Done && step2Done,
        lockReason: !step1Done
          ? t('liveStd.k1309')
          : t('liveStd.k1308'),
        badge:
          mode === 'audience'
            ? guardTasks.length > 0
              ? t('liveStd.k1307', { v0: guardTasks.length })
              : t('liveStd.k1306')
            : hostStatus === 'RUNNING'
              ? t('liveStd.k1305')
              : t('liveStd.k0225'),
      },
      {
        id: 'result',
        title: t('liveStd.k1304'),
        desc:
          mode === 'audience'
            ? t('liveStd.k1303', { v0: guardTasks.length })
            : t('liveStd.k1302', { v0: winnerHistory.length }),
        done: step4Done,
        unlocked: step1Done && step2Done && step3Done,
        lockReason: !step1Done
          ? t('liveStd.k1301')
          : !step2Done
            ? t('liveStd.k1300')
            : t('liveStd.k1299'),
        badge:
          mode === 'audience'
            ? t('liveStd.k1298', { v0: guardTasks.length })
            : t('liveStd.k1297', { v0: winnerHistory.length }),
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
     lang],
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
        ? t('liveStd.k1296')
        : t('liveStd.k1295'),
    config:
      mode === 'audience'
        ? t('liveStd.k1294')
        : t('liveStd.k1293'),
    run:
      mode === 'audience'
        ? t('liveStd.k1292')
        : t('liveStd.k1291'),
    result:
      mode === 'audience'
        ? t('liveStd.k1290')
        : t('liveStd.k1289'),
  }

  const pendingHint =
    step === 'room'
      ? t('liveStd.k1288')
      : step === 'config'
        ? mode === 'audience'
          ? t('liveStd.k1287')
          : t('liveStd.k1286')
        : step === 'run'
          ? mode === 'audience'
            ? t('liveStd.k1285')
            : t('liveStd.k1284')
          : mode === 'audience'
            ? t('liveStd.k1283')
            : t('liveStd.k1282')

  const readyHint =
    step === 'room'
      ? mode === 'host'
        ? t('liveStd.k1281')
        : t('liveStd.k1280')
      : step === 'config'
        ? t('liveStd.k1279')
        : step === 'run'
          ? mode === 'audience'
            ? t('liveStd.k1278')
            : t('liveStd.k1277')
          : t('liveStd.k1276')

  const audienceCanJoin = Boolean(detectedRoom?.ok && keyword.trim())
  const hostCanStart = Boolean(hostKeyword.trim() && hostPrize.trim())
  const selectedAccountObj = selectedAccount
    ? accounts.find((a) => a.account_id === selectedAccount)
    : undefined
  const selectedAccountLabel: string = selectedAccount
    ? String(selectedAccountObj?.label || selectedAccountObj?.nickname || selectedAccount)
    : t('liveStd.k1275')

  return (
    <Stack gap={16}>
      {/* 顶部总控概览卡片 */}
      <div className="plugin-workbench-card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: 14 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 22 }}>🎁</span>
              <h2 style={{ margin: 0, fontSize: 17, fontWeight: 800, color: 'var(--fg)' }}>
                {t('liveStd.k1274')}
              </h2>
              <HelpTipPopover
                size="sm"
                title={t('liveStd.k1273')}
                items={[
                  t('liveStd.k1272'),
                  t('liveStd.k1271'),
                  t('liveStd.k1270'),
                ]}
              />
              <span className="plugin-tag-pill">
                {t('liveStd.k1269')}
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
                {t('liveStd.k1268')}
              </span>
            </div>
          </div>

          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <Badge tone="info">
              {mode === 'audience' ? t('liveStd.k1267') : t('liveStd.k1266')}
            </Badge>
            <Badge tone={guardTasks.length > 0 ? 'ok' : 'neutral'}>
              {t('liveStd.k1265')} {guardTasks.length}
            </Badge>
            {hostStatus === 'RUNNING' && (
              <Badge tone="warn">{t('liveStd.k1264')} {formatSeconds(hostRemainingSeconds)}</Badge>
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
        title={t('liveStd.k1263')}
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
              {t('liveStd.k1262')}{mode === 'audience' ? guardTasks.length : winnerHistory.length})
            </Button>
          ) : null
        }
      />

      {/* ======================================================== 第 1 步：选择模式与识别直播间 ======================================================== */}
      {step === 'room' && (
        <div className="wiz-panel-stage">
          <Card title={t('liveStd.k1261')}>
            <Stack gap={12}>
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                <Button
                  size="sm"
                  kind={mode === 'audience' ? 'primary' : 'ghost'}
                  onClick={() => handleModeSwitch('audience')}
                >
                  {t('liveStd.k1260')}
                </Button>
                <Button
                  size="sm"
                  kind={mode === 'host' ? 'primary' : 'ghost'}
                  onClick={() => handleModeSwitch('host')}
                >
                  {t('liveStd.k1259')}
                </Button>
              </div>
            </Stack>
          </Card>

          <Card title={mode === 'audience' ? t('liveStd.k1258') : t('liveStd.k1257')}>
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
                  placeholder={t('liveStd.k1256')}
                  disabled={busy}
                />
                <button
                  type="button"
                  className="plugin-action-btn"
                  disabled={busy || !roomInput.trim()}
                  onClick={handleDetectRoom}
                >
                  {busy ? t('liveStd.k1255') : t('liveStd.k1254')}
                </button>
              </div>

              {/* 快捷指定精选直播间芯片列表 */}
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
                <span style={{ fontWeight: 700, color: 'var(--fg2)' }}>{t('liveStd.k1253')}</span>
                <div
                  onClick={() => {
                    setRoomInput('https://www.douyin.com/root/live/84864309638?anchor_id=4068657889033740')
                    setPrizeName(t('liveStd.k1252'))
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
                  {t('liveStd.k1251')}
                </div>
                <div
                  onClick={() => {
                    setRoomInput('https://live.douyin.com/272138639768?anchor_id=1201081745671688')
                    setPrizeName(t('liveStd.k1250'))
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
                  {t('liveStd.k1249')}
                </div>
              </div>

              {detectedRoom && (
                <div style={{ padding: '12px 14px', background: 'var(--bg-subtle, var(--bg2))', border: '1px solid var(--line)', borderRadius: 8, display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                  <div>
                    <div style={{ fontWeight: 600, fontSize: 14 }}>
                      📺 {detectedRoom.title || t('liveStd.k1246')}
                    </div>
                    <div className="muted hint" style={{ marginTop: 4 }}>
                      {t('liveStd.k1180')}<strong>{detectedRoom.anchor_name || t('liveStd.k1179')}</strong> {t('liveStd.k1245')}<code>{detectedRoom.room_id}</code>
                      {detectedRoom.user_count ? t('liveStd.k1244', { v0: detectedRoom.user_count }) : ''}
                    </div>
                  </div>
                  <Badge tone="ok">{t('liveStd.k1243')}</Badge>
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
                {t('liveStd.k1248')}
              </span>
              <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                {t('liveStd.k1184')}
              </Button>
            </div>
          )}

          {mode === 'audience' ? (
            <Card title={t('liveStd.k1247')}>
              <Stack gap={14}>
                {detectedRoom && (
                  <div style={{ padding: '12px 14px', background: 'var(--bg-subtle, var(--bg2))', border: '1px solid var(--line)', borderRadius: 8, display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                    <div>
                      <div style={{ fontWeight: 600, fontSize: 14 }}>
                        📺 {detectedRoom.title || t('liveStd.k1246')}
                      </div>
                      <div className="muted hint" style={{ marginTop: 4 }}>
                        {t('liveStd.k1180')}<strong>{detectedRoom.anchor_name || t('liveStd.k1179')}</strong> {t('liveStd.k1245')}<code>{detectedRoom.room_id}</code>
                        {detectedRoom.user_count ? t('liveStd.k1244', { v0: detectedRoom.user_count }) : ''}
                      </div>
                    </div>
                    <Badge tone="ok">{t('liveStd.k1243')}</Badge>
                  </div>
                )}

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
                  <div className="field">
                    <span className="field-lb">{t('liveStd.k1242')}</span>
                    <Input value={keyword} onChange={setKeyword} placeholder={t('liveStd.k1227')} />
                  </div>
                  <div className="field">
                    <span className="field-lb">{t('liveStd.k1241')}</span>
                    <Input value={prizeName} onChange={setPrizeName} placeholder={t('liveStd.k1226')} />
                  </div>
                  <div className="field">
                    <span className="field-lb">{t('liveStd.k1240')}</span>
                    <Select
                      value={countdownMinutes}
                      onChange={setCountdownMinutes}
                      options={[
                        { value: '0.5', label: t('liveStd.k1239') },
                        { value: '1', label: t('liveStd.k1238') },
                        { value: '3', label: t('liveStd.k1237') },
                        { value: '5', label: t('liveStd.k1236') },
                        { value: '10', label: t('liveStd.k1235') },
                      ]}
                    />
                  </div>
                  <div className="field">
                    <span className="field-lb">{t('liveStd.k1234')}</span>
                    <div
                      style={{
                        minHeight: 36,
                        padding: '7px 11px',
                        borderRadius: 8,
                        border: '1px solid var(--line)',
                        background: 'var(--bg2)',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                        fontSize: 13,
                      }}
                    >
                      <span style={{ fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {selectedAccountLabel}
                      </span>
                      <Badge tone={selectedAccount ? 'ok' : 'warn'}>
                        {selectedAccount ? t('liveStd.k1233') : t('liveStd.k1232')}
                      </Badge>
                    </div>
                  </div>
                </div>

                {!selectedAccount && accounts.length === 0 && (
                  <div className="muted hint" style={{ fontSize: 12 }}>
                    {t('liveStd.k1231')}
                  </div>
                )}

                <div style={{ paddingTop: 8, borderTop: '1px solid var(--border, var(--line))' }}>
                  <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={sendDanmaku}
                      onChange={(e) => setSendDanmaku(e.target.checked)}
                    />
                    <span>{t('liveStd.k1230')}</span>
                  </label>
                </div>
              </Stack>
            </Card>
          ) : (
            <Card title={t('liveStd.k1229')}>
              <Stack gap={14}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 12 }}>
                  <div className="field">
                    <span className="field-lb">{t('liveStd.k1228')}</span>
                    <Input value={hostKeyword} onChange={setHostKeyword} placeholder={t('liveStd.k1227')} />
                  </div>
                  <div className="field">
                    <span className="field-lb">{t('liveStd.k1197')}</span>
                    <Input value={hostPrize} onChange={setHostPrize} placeholder={t('liveStd.k1226')} />
                  </div>
                  <div className="field">
                    <span className="field-lb">{t('liveStd.k1225')}</span>
                    <Input value={hostWinnerCount} onChange={setHostWinnerCount} placeholder={t('liveStd.k1224')} />
                  </div>
                  <div className="field">
                    <span className="field-lb">{t('liveStd.k1223')}</span>
                    <Input value={hostCountdownSeconds} onChange={setHostCountdownSeconds} placeholder={t('liveStd.k1222')} />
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
                {t('liveStd.k1221')}
                {!step1Done ? t('liveStd.k1220') : ''}
                {!step2Done ? t('liveStd.k1219') : ''}
                {t('liveStd.k1218')}
              </span>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {!step1Done && (
                  <>
                    <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                      {t('liveStd.k0405')}
                    </Button>
                    {mode === 'audience' && roomInput.trim() && (
                      <Button size="sm" kind="primary" busy={busy} onClick={() => void handleDetectRoom()}>
                        {t('liveStd.k1217')}
                      </Button>
                    )}
                  </>
                )}
                {!step2Done && (
                  <Button size="sm" kind="ghost" onClick={() => setStep('config')}>
                    {t('liveStd.k1216')}
                  </Button>
                )}
              </div>
            </div>
          )}

          {mode === 'audience' ? (
            <Card title={t('liveStd.k1215')}>
              <Stack gap={14}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 10 }}>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('liveStd.k1214')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>
                      {detectedRoom?.ok ? `${detectedRoom.title || t('liveStd.k1010')} (${detectedRoom.room_id})` : t('liveStd.k1213')}
                    </div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('liveStd.k1212')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>
                      {keyword.trim() || t('liveStd.k1196')} · {prizeName.trim() || t('liveStd.k1196')}
                    </div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('liveStd.k1211')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>
                      {countdownMinutes} {t('liveStd.k1210')} {sendDanmaku ? t('liveStd.k1209') : t('liveStd.k1208')}
                    </div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('liveStd.k1207')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{selectedAccountLabel}</div>
                  </div>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10, paddingTop: 8, borderTop: '1px solid var(--border, var(--line))' }}>
                  <div className="muted hint" style={{ fontSize: 12.5 }}>
                    {audienceCanJoin
                      ? t('liveStd.k1206')
                      : t('liveStd.k1205')}
                  </div>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                    {guardTasks.length > 0 && (
                      <Button size="sm" kind="ghost" onClick={() => setStep('result')}>
                        {t('liveStd.k1204')} {guardTasks.length} {t('liveStd.k1203')}
                      </Button>
                    )}
                    <Button
                      size="md"
                      kind="primary"
                      busy={busy}
                      disabled={!audienceCanJoin}
                      title={!audienceCanJoin ? t('liveStd.k1202') : t('liveStd.k1201')}
                      onClick={handleJoinLottery}
                    >
                      {t('liveStd.k1200')}
                    </Button>
                  </div>
                </div>
              </Stack>
            </Card>
          ) : (
            <Card title={t('liveStd.k1199')}>
              <Stack gap={14}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 10 }}>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('liveStd.k1198')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{hostKeyword.trim() || t('liveStd.k1196')}</div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('liveStd.k1197')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{hostPrize.trim() || t('liveStd.k1196')}</div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('liveStd.k1195')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{hostWinnerCount || '3'} {t('liveStd.k1194')}</div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('liveStd.k1193')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{hostCountdownSeconds || '60'} {t('liveStd.k1192')}</div>
                  </div>
                </div>

                <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap', paddingTop: 8, borderTop: '1px solid var(--border, var(--line))' }}>
                  {hostStatus !== 'RUNNING' ? (
                    <Button
                      size="md"
                      kind="primary"
                      busy={busy}
                      disabled={!hostCanStart}
                      title={!hostCanStart ? t('liveStd.k1191') : t('liveStd.k1190')}
                      onClick={handleHostTriggerLottery}
                    >
                      {t('liveStd.k1189')}
                    </Button>
                  ) : (
                    <>
                      <Button size="md" kind="danger" busy={busy} onClick={handleHostDrawWinners}>
                        {t('liveStd.k1188')} {formatSeconds(hostRemainingSeconds)})
                      </Button>
                      <span style={{ fontSize: 14, color: 'var(--primary, #1890ff)' }}>
                        {t('liveStd.k1187')} <strong>{hostParticipantsCount}</strong> {t('liveStd.k1186')}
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
                    {t('liveStd.k1185')}
                  </span>
                  <div style={{ display: 'flex', gap: 8 }}>
                    {!step1Done ? (
                      <Button size="sm" kind="ghost" onClick={() => setStep('room')}>
                        {t('liveStd.k1184')}
                      </Button>
                    ) : (
                      <Button size="sm" kind="ghost" onClick={() => setStep('run')}>
                        {t('liveStd.k1183')}
                      </Button>
                    )}
                  </div>
                </div>
              )}

              {/* 守护任务卡片列表 */}
              <Card title={t('liveStd.k1182', { v0: guardTasks.length })}>
                {guardTasks.length === 0 ? (
                  <div style={{ textAlign: 'center', padding: '30px 0', color: 'var(--text-muted, #999)' }}>
                    {t('liveStd.k1181')}
                  </div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                    {guardTasks.map((task) => {
                      const rem = task.remaining_seconds ?? 0
                      const isWaiting = task.status === 'WAITING'
                      const isEntering = task.status === 'ENTERING'
                      const isWon = task.status === 'WON'
                      const isDrawn = task.status === 'DRAWN'

                      return (
                        <div
                          key={task.task_id}
                          style={{
                            padding: '14px 16px',
                            border: isWon ? '2px solid var(--ok, #52c41a)' : '1px solid var(--border, #e8e8e8)',
                            borderRadius: 8,
                            background: isWon ? 'var(--bg-success, #f6ffed)' : 'var(--bg-card, var(--bg))',
                          }}
                        >
                          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8, flexWrap: 'wrap', gap: 8 }}>
                            <div style={{ fontWeight: 600, fontSize: 15 }}>
                              🎁 【{task.title}】
                              <span style={{ fontWeight: 400, fontSize: 13, color: 'var(--text-muted, #666)', marginLeft: 8 }}>
                                {t('liveStd.k1180')}{task.anchor_name || t('liveStd.k1179')}
                              </span>
                            </div>
                            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                              {isWaiting && <Badge tone="neutral">{t('liveStd.k1178')}</Badge>}
                              {isEntering && <Badge tone="warn">{t('liveStd.k1177')}</Badge>}
                              {isWon && <Badge tone="ok">{t('liveStd.k1176')}</Badge>}
                              {isDrawn && <Badge tone="neutral">{t('liveStd.k1175')}</Badge>}
                              {task.status === 'CANCELLED' && <Badge tone="bad">{t('liveStd.k0960')}</Badge>}

                              {(isWaiting || isEntering) && (
                                <span style={{ fontSize: 16, fontWeight: 700, color: 'var(--primary, #1890ff)', fontFamily: 'monospace' }}>
                                  {formatSeconds(rem)}
                                </span>
                              )}
                            </div>
                          </div>

                          <div style={{ fontSize: 13, color: 'var(--text-muted, #666)', marginBottom: 8, display: 'flex', gap: 16, flexWrap: 'wrap' }}>
                            <span>{t('liveStd.k1174')}<strong>{task.keyword}</strong></span>
                            <span>{t('liveStd.k1173')}<strong>{task.prize_name}</strong></span>
                            <span>{t('liveStd.k1172')}<code>{task.account_id}</code></span>
                            <span>{t('liveStd.k1171')}{task.draw_time_str || t('liveStd.k1170')}</span>
                          </div>

                          <div style={{ padding: '8px 12px', background: 'rgba(0,0,0,0.03)', borderRadius: 6, fontSize: 12, color: 'var(--text-subtle, #555)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                            <span>💡 {task.result_msg || t('liveStd.k1169')}</span>
                            <div style={{ display: 'flex', gap: 8 }}>
                              {(isWaiting || isEntering) && (
                                <>
                                  <Button size="sm" kind="ghost" onClick={() => handleTriggerTaskDraw(task.task_id)}>
                                    {t('liveStd.k1168')}
                                  </Button>
                                  <Button size="sm" kind="danger" onClick={() => handleCancelTask(task.task_id)}>
                                    {t('liveStd.k1167')}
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
                    {t('liveStd.k1166')} <strong>{formatSeconds(hostRemainingSeconds)}</strong> {t('liveStd.k1165')} <strong>{hostParticipantsCount}</strong> {t('liveStd.k1164')}
                  </span>
                  <Button size="sm" kind="danger" busy={busy} onClick={handleHostDrawWinners}>
                    {t('liveStd.k1163')}
                  </Button>
                </div>
              ) : winnerHistory.length === 0 ? (
                <div className="wiz-custom-banner">
                  <span>{t('liveStd.k1162')}</span>
                  <Button size="sm" kind="ghost" onClick={() => setStep('run')}>
                    {t('liveStd.k1161')}
                  </Button>
                </div>
              ) : null}

              {/* 历史中奖记录 */}
              <Card title={t('liveStd.k1160')}>
                {winnerHistory.length === 0 ? (
                  <div style={{ textAlign: 'center', padding: '24px 0', color: 'var(--text-muted, #999)' }}>
                    {t('liveStd.k1159')}
                  </div>
                ) : (
                  <div className="tablewrap" style={{ overflowX: 'auto' }}>
                    <table className="tbl">
                      <thead>
                        <tr>
                          <th>{t('liveStd.k1158')}</th>
                          <th>{t('liveStd.k1157')}</th>
                          <th>UID</th>
                          <th>{t('liveStd.k1156')}</th>
                          <th>{t('liveStd.k1155')}</th>
                          <th>{t('liveStd.k1154')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {winnerHistory.map((w, idx) => (
                          <tr key={`${w.user_id}_${idx}`}>
                            <td>
                              <Badge tone={w.rank === 1 ? 'ok' : 'neutral'}>{t('liveStd.k1153')} {w.rank} {t('liveStd.k1152')}</Badge>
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
                  </div>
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
            {t('liveStd.k1151')}
          </Button>
        }
      />
    </Stack>
  )
}
