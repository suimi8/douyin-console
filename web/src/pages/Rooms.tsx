import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { t , useLang } from '../i18n'
import AccountSwitcher from '../components/AccountSwitcher'
import PageSettings from '../components/settings/PageSettings'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  type WizardStepDef,
} from '../components/StepWizard'
import {
  Async,
  Badge,
  Button,
  Card,
  Confirm,
  ErrorBox,
  Field,
  Input,
  Modal,
  Mono,
  Page,
  Row,

  Stack,
  Textarea,
  Toggle,
} from '../components/ui'
import RoomTable from '../components/RoomTable'
import type { CollectorRoom } from '../components/RoomTable'

import { ExportButton } from '../components/ExportButton'
import { usePermissions } from '../hooks/usePermissions'
import { useViewMode, SimpleGuideBox } from '../hooks/useViewMode'

interface AddRoomResult {
  ok?: boolean
  room_id?: string
  error?: string
  active_rooms?: number
}

interface FeedResult {
  candidates?: number
  added?: number
  active_rooms?: number
  errors?: { room_id?: string; error?: string }[]
}

interface DefaultRoomsResp {
  ok?: boolean
  room_ids?: string[]
  count?: number
  applied?: boolean
  note?: string
  added?: string[]
  removed?: string[]
  skipped_offline?: string[]
  errors?: string[]
  active_rooms?: number
}

interface HealthCheckItem {
  room_id?: string
  ok?: boolean
  status?: number | null
  title?: string | null
  latency_ms?: number
  health?: string
  error?: string | null
}

interface HealthCheckResp {
  ok?: boolean
  checked?: number
  items?: HealthCheckItem[]
  ts?: number
}

type RoomStep = 'rooms' | 'ops' | 'monitor'

export default function Rooms() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const navigate = useNavigate()
  const { activeAccountId: accountId } = useAccount()
  const { can } = usePermissions()
  const { showDetails } = useViewMode()
  const canRecord = can('live_record')
  // 显式带上账号；没有账号时不写空参数，交给 api.ts 的自动注入。
  const scope = accountId ? { account_id: accountId } : undefined
  const [addOpen, setAddOpen] = useState(false)
  // 3 步顺序向导步骤
  const [step, setStep] = useState<RoomStep>('rooms')
  const [roomId, setRoomId] = useState('')
  const [delTarget, setDelTarget] = useState<CollectorRoom | null>(null)
  const [stopAsk, setStopAsk] = useState(false)
  const [purgeAsk, setPurgeAsk] = useState(false)
  const [feedLimit, setFeedLimit] = useState('')

  const [rec, setRec] = useState<{
    auto?: boolean
    running?: number
    max_concurrent?: number
    disk_free_gb?: number
    ffmpeg_ok?: boolean
    sessions?: { room_id?: string; status?: string }[]
  } | null>(null)

  const [followOn, setFollowOn] = useState(false)
  const [followMin, setFollowMin] = useState('30')
  const [followLimit, setFollowLimit] = useState('0')
  const [defaultText, setDefaultText] = useState('')

  const schedQ = useQuery(
    () => api.get<{
      follow_enabled?: boolean
      follow_interval_min?: number
      follow_limit?: number
      last_run?: number | null
      last_result?: { ts?: number; candidates?: number; added?: number; active_rooms?: number } | null
      last_error?: string | null
    }>('/api/schedule', scope),
    [accountId],
    { intervalMs: 30000 },
  )
  useEffect(() => {
    const d = schedQ.data
    if (!d) return
    setFollowOn(!!d.follow_enabled)
    setFollowMin(String(d.follow_interval_min ?? 30))
    setFollowLimit(String(d.follow_limit ?? 0))
  }, [schedQ.data])

  const saveSched = useAction(async () => {
    const r = await api.patch(
      '/api/schedule',
      {
        follow_enabled: followOn,
        follow_interval_min: Number(followMin) || 30,
        follow_limit: Number(followLimit) || 0,
      },
      scope,
    )
    schedQ.reload()
    return r
  })
  const runSched = useAction(async () => {
    const r = await api.post('/api/schedule/run_now', undefined, scope)
    schedQ.reload()
    return r
  })

  const roomsQ = useQuery(
    () => api.get<{ rooms?: CollectorRoom[]; active_rooms?: number }>('/api/collector/rooms', scope),
    [accountId],
    { intervalMs: 5000 },
  )
  const rooms = roomsQ.data?.rooms ?? []

  // 默认监控列表: 只在挂载/保存后拉取, 不做轮询 —— 否则用户正在输入时
  // 定时刷新会用服务端值把 textarea 覆盖掉。
  const defaultsQ = useQuery(
    () => api.get<DefaultRoomsResp>('/api/collector/default_rooms', scope),
    [accountId],
  )
  useEffect(() => {
    const ids = defaultsQ.data?.room_ids
    if (Array.isArray(ids)) setDefaultText(ids.join('\n'))
  }, [defaultsQ.data])

  // 顶部健康汇总 (旧后端没有 health 字段时按 offline 兜底)
  const healthCounts = rooms.reduce(
    (acc, r) => {
      const h =
        r.health === 'degraded'
          ? 'degraded'
          : r.health === 'down'
            ? 'down'
            : r.health === 'ok'
              ? 'ok'
              : r.offline
                ? 'down'
                : 'ok'
      acc[h] += 1
      return acc
    },
    { ok: 0, degraded: 0, down: 0 } as Record<'ok' | 'degraded' | 'down', number>,
  )

  // 录像状态: 5 秒轮询 (与「直播间」页一致)。
  const refreshRec = async (): Promise<void> => {
    try {
      const r = await api.get<{
        auto?: boolean
        running?: number
        max_concurrent?: number
        disk_free_gb?: number
        ffmpeg_ok?: boolean
        sessions?: { room_id?: string; status?: string }[]
      }>('/api/live/record/status',
        accountId ? { account_id: accountId } : undefined)
      setRec(r)
    } catch {
      /* 录像器未初始化时保持 null */
    }
  }
  useEffect(() => {
    let alive = true
    const tick = (): void => {
      if (alive) void refreshRec()
    }
    tick()
    const timer = window.setInterval(tick, 5000)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [accountId])

  const addRoom = useAction((id: string) =>
    api.post<AddRoomResult>('/api/collector/rooms', { room_id: id }, scope),
  )
  const delRoom = useAction((id: string) =>
    api.del<AddRoomResult>(`/api/collector/rooms/${id}`, scope),
  )
  const startFeed = useAction((limit: number) =>
    api.post<FeedResult>('/api/collector/start_feed', undefined, { limit, ...scope }),
  )
  const stopAll = useAction(() =>
    api.post<{ stopped?: number }>('/api/collector/stop_all', undefined, scope),
  )
  // 只把「已下播 / 连续 3 轮离线」的房间从采集器摘掉, 历史数据不动。
  const purgeOffline = useAction(() =>
    api.post<{ removed?: number; active_rooms?: number }>(
      '/api/collector/purge_offline',
      undefined,
      scope,
    ),
  )

  const reload = () => roomsQ.reload()

  // 自检: 后端对每个在采房间打一次轻量 room_info, 返回 status/title/延迟。
  const healthcheck = useAction(() =>
    api.post<HealthCheckResp>('/api/collector/healthcheck', undefined, scope),
  )

  const saveDefaults = useAction(async () => {
    const ids = defaultText
      .split(/[\s,，;；]+/)
      .map((s) => s.trim())
      .filter(Boolean)
    const r = await api.put<DefaultRoomsResp>(
      '/api/collector/default_rooms',
      { room_ids: ids },
      scope,
    )
    defaultsQ.reload()
    reload()
    return r
  })

  // 把当前在采房间整体存为默认列表 (保存后立即生效, 不会停掉任何在采房间)。
  const saveCurrentAsDefault = useAction(async () => {
    const ids = rooms.filter((r) => !r.stopping).map((r) => r.room_id)
    setDefaultText(ids.join('\n'))
    const r = await api.put<DefaultRoomsResp>(
      '/api/collector/default_rooms',
      { room_ids: ids },
      scope,
    )
    defaultsQ.reload()
    reload()
    return r
  })

  const lastDefaultResult = saveDefaults.result ?? saveCurrentAsDefault.result

  const defaultRoomCount = useMemo(
    () =>
      defaultText
        .split(/[\s,，;；]+/)
        .map((s) => s.trim())
        .filter(Boolean).length,
    [defaultText],
  )

  const opsConfigCount =
    (followOn ? 1 : 0) + (defaultRoomCount > 0 ? 1 : 0) + (rec?.auto ? 1 : 0)

  const wizardSteps = useMemo<WizardStepDef<RoomStep>[]>(
    () => [
      {
        id: 'rooms',
        title: '添加并管理监控直播间',
        desc: '选定托管账号，手动添加房间号或一键导入关注流在播直播间',
        done: rooms.length > 0,
        badge: rooms.length > 0 ? `${rooms.length} 房间` : '待添加',
      },
      {
        id: 'ops',
        title: '自动巡检、常驻与录制策略',
        desc: '配置常驻默认房间、关注定时巡检、房间自检与自动录制参数',
        unlocked: rooms.length > 0 || followOn || Boolean(defaultText.trim()),
        done: followOn || Boolean(defaultText.trim()) || Boolean(rec?.auto),
        optional: true,
        lockReason: '请先在第 1 步添加或导入至少 1 个监控直播间',
        badge: opsConfigCount > 0 ? `已配 ${opsConfigCount} 项` : '可选配置',
      },
      {
        id: 'monitor',
        title: '进入实时弹幕 / 大屏监控',
        desc: '查看监控健康总览，一键进入多房实时弹幕看板或自动录制中心',
        unlocked: rooms.length > 0,
        done: healthCounts.ok > 0 || (rec?.running ?? 0) > 0,
        lockReason: '请先在第 1 步添加或导入至少 1 个监控直播间',
        badge:
          healthCounts.ok > 0
            ? `${healthCounts.ok} 在线`
            : rooms.length > 0
              ? '已就绪'
              : '待添加',
      },
    ],
    [
      rooms.length,
      followOn,
      defaultText,
      rec?.auto,
      rec?.running,
      opsConfigCount,
      healthCounts.ok,
    ],
  )

  const healthcheckCard =
    healthcheck.result || healthcheck.error ? (
      <Card
        title={t('rooms.hc.title')}
        subtitle={t('rooms.hc.subtitle', { n: healthcheck.result?.checked ?? 0 })}
        actions={
          <Button size="sm" kind="ghost" onClick={healthcheck.clear}>
            {t('rooms.hc.clear')}
          </Button>
        }
      >
        {healthcheck.error && (
          <ErrorBox error={healthcheck.error} onRetry={() => void healthcheck.run()} />
        )}
        {healthcheck.result?.items?.length ? (
          <div>
            {(healthcheck.result.items ?? []).map((it, i) => (
              <div
                key={it.room_id ?? i}
                className="hstack"
                style={{
                  gap: 8,
                  flexWrap: 'wrap',
                  alignItems: 'center',
                  padding: '5px 0',
                  borderBottom: '1px solid var(--line)',
                }}
              >
                <Badge tone={it.ok ? 'ok' : 'bad'}>
                  {it.ok ? t('rooms.hc.ok') : t('rooms.hc.fail')}
                </Badge>
                <Mono>{it.room_id ?? '?'}</Mono>
                <span className="muted">
                  {it.status === 2
                    ? t('rooms.hc.live')
                    : it.status === 4
                      ? t('rooms.hc.offline')
                      : t('rooms.hc.unknown')}
                </span>
                <span className="muted">{it.latency_ms ?? '—'} ms</span>
                <span
                  className="clamp-1"
                  style={{ flex: '1 1 200px' }}
                  title={it.title || it.error || ''}
                >
                  {it.title || it.error || '—'}
                </span>
              </div>
            ))}
          </div>
        ) : (
          <div className="muted">{t('rooms.hc.empty')}</div>
        )}
      </Card>
    ) : null

  return (
    <Page
      title={t('rooms.title')}
      desc={t('rooms.desc')}
      actions={
        <div className="hstack">
          <Button size="sm" kind="primary" onClick={() => setAddOpen(true)}>
            {t('rooms.btn.add')}
          </Button>
          <Button size="sm" kind="ghost" onClick={reload}>
            {t('common.refresh')}
          </Button>
        </div>
      }
    >
      <Stack>
      <StepWizardBar
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
        title="直播监控配置向导"
      />

      {step === 'rooms' && (
      <div className="wiz-panel-stage">
      <SimpleGuideBox
        step={1}
        title="添加你要盯盘的直播间"
        summary="点「添加房间」粘贴主播直播间链接，或点「从关注开播导入」一键批量添加。"
      />
      {showDetails && (
      <StepStageBanner
        stepNumber={1}
        title="添加并管理监控直播间"
        subtitle="先确认托管账号，再手动添加房间号或从关注流一键导入在播直播间"
        actions={
          <>
            <select
              className="input"
              style={{ width: 92 }}
              value={feedLimit}
              onChange={(e) => setFeedLimit(e.target.value)}
              title={t('rooms.limit_title')}
            >
              <option value="">{t('dash.quick.limit_all')}</option>
              <option value="5">{t('dash.quick.limit_5')}</option>
              <option value="10">{t('dash.quick.limit_10')}</option>
              <option value="20">{t('dash.quick.limit_20')}</option>
            </select>
            <Button
              size="sm"
              kind="primary"
              busy={startFeed.busy}
              onClick={() => void startFeed.run(Number(feedLimit) || 0).then(reload)}
            >
              {t('rooms.btn.start_feed')}
            </Button>
            <Button size="sm" onClick={() => setAddOpen(true)}>
              {t('rooms.btn.add')}
            </Button>
          </>
        }
      />
      )}

      {showDetails ? (
        <div className="hstack" style={{ flexWrap: 'wrap', gap: 10, alignItems: 'center' }}>
          <span className="muted" style={{ fontSize: 12.5 }}>
            {t('rooms.account')}
          </span>
          <div style={{ width: 260, maxWidth: '100%' }}>
            <AccountSwitcher compact />
          </div>
          <span style={{ flex: '1 1 auto' }} />
          <Badge tone="ok">{t('rooms.health.ok', { n: healthCounts.ok })}</Badge>
          <Badge tone="warn">{t('rooms.health.degraded', { n: healthCounts.degraded })}</Badge>
          <Badge tone="bad">{t('rooms.health.down', { n: healthCounts.down })}</Badge>
          <span className="muted hint">
            {t('rooms.health.summary', { n: rooms.length })}
          </span>
        </div>
      ) : (
        <div className="simple-kpi-strip">
          <div className="simple-kpi-item">
            <span>监控中</span>
            <strong>{rooms.length} 个直播间</strong>
          </div>
          <div className="simple-kpi-item">
            <span>在线中</span>
            <strong>{healthCounts.ok} 个</strong>
          </div>
          <div style={{ marginLeft: 'auto', display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <Button
              size="sm"
              kind="primary"
              busy={startFeed.busy}
              onClick={() => void startFeed.run(Number(feedLimit) || 0).then(reload)}
            >
              {t('rooms.btn.start_feed')}
            </Button>
            <Button size="sm" onClick={() => setAddOpen(true)}>
              {t('rooms.btn.add')}
            </Button>
          </div>
        </div>
      )}

      {canRecord && showDetails && (
        <div className="hstack" style={{ flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
          <Badge tone={rec?.running ? 'ok' : 'neutral'}>
            录像 {rec?.running ?? 0}/{rec?.max_concurrent ?? '—'}
          </Badge>
          <span className="muted hint">
            原画 · 10 分钟分段 · 盘余 {rec?.disk_free_gb ?? '—'}GB
          </span>
          <Button size="sm" kind="ghost" onClick={() => navigate('/recordings')}>
            {t('nav.recordings')}
          </Button>
          {rec && rec.ffmpeg_ok === false ? <Badge tone="bad">缺 ffmpeg</Badge> : null}
        </div>
      )}

      <Card
        title={t('rooms.list.title')}
        subtitle={t('rooms.list.subtitle', { n: roomsQ.data?.active_rooms ?? 0 })}
        actions={
          <div className="hstack" style={{ flexWrap: 'wrap', gap: 6 }}>
            <Button size="sm" kind="ghost" busy={purgeOffline.busy} onClick={() => setPurgeAsk(true)}>
              {t('rooms.btn.purge')}
            </Button>
            <Button size="sm" kind="danger" disabled={rooms.length === 0} onClick={() => setStopAsk(true)}>
              {t('common.stopAll')}
            </Button>
            <ExportButton kind="rooms" label={t('rooms.export.csv')} />
            <ExportButton kind="rooms" fmt="xlsx" label={t('rooms.export.xlsx')} />
          </div>
        }
      >
        {startFeed.error && <ErrorBox error={startFeed.error} />}
        {startFeed.result && (
          <div className="muted">
            {t('rooms.list.feed_result', {
              candidates: startFeed.result.candidates ?? 0,
              added: startFeed.result.added ?? 0,
            })}
            {(startFeed.result.errors?.length ?? 0) > 0 && (
              <ul style={{ margin: '6px 0 0', paddingLeft: 18, color: 'var(--bad)' }}>
                {(startFeed.result.errors ?? []).map((e, i) => (
                  <li key={i}>
                    {e.room_id ?? '?'}: {e.error ?? t('rooms.list.unknown_error')}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
        {stopAll.error && <ErrorBox error={stopAll.error} />}
        {stopAll.result && <div className="muted">{t('rooms.list.stopped', { n: stopAll.result.stopped ?? 0 })}</div>}
        {purgeOffline.error && <ErrorBox error={purgeOffline.error} />}
        {purgeOffline.result && (
          <div className="muted">
            {t('rooms.list.purged', {
              removed: purgeOffline.result.removed ?? 0,
              active: purgeOffline.result.active_rooms ?? 0,
            })}
          </div>
        )}
        {roomsQ.data && (roomsQ.data.active_rooms ?? 0) === 0 && (
          <div className="muted hint" style={{ marginBottom: 8 }}>
            {t('rooms.list.hint_empty')}
          </div>
        )}
        <Async
          loading={roomsQ.loading}
          error={roomsQ.error}
          data={roomsQ.data}
          onRetry={reload}
          empty={rooms.length === 0}
          emptyLabel={t('rooms.list.empty')}
        >
          {() => (
            <RoomTable
              rooms={rooms}
              onDelete={(r) => setDelTarget(r)}
            />
          )}
        </Async>
      </Card>

      <StepWizardFooter
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
        pendingHint="请先点击「添加房间」或「从关注开播导入」加入至少 1 个监控直播间"
        readyHint={`已监控 ${rooms.length} 个直播间，可进入下一步配置巡检与录制策略`}
      />
      </div>
      )}

      {step === 'ops' && (
      <div className="wiz-panel-stage">
      <SimpleGuideBox
        step={2}
        title="设置自动巡检与常驻房间（可选）"
        summary="想让系统定时自动发现关注主播开播，或固定监控某几个直播间，在这里配置保存即可；不需要可直接点下一步。"
      />
      {showDetails && (
      <StepStageBanner
        stepNumber={2}
        title="自动巡检、常驻与录制策略"
        subtitle="配置重启常驻默认房间、定时扫描关注流、执行房间健康自检并调整自动录制参数"
        actions={
          <>
            <Button
              size="sm"
              kind="ghost"
              busy={healthcheck.busy}
              disabled={rooms.length === 0}
              onClick={() => void healthcheck.run().then(reload)}
            >
              {t('rooms.btn.healthcheck')}
            </Button>
            <PageSettings prefixes={['room.', 'record.', 'scheduler.']} />
          </>
        }
      />
      )}

      {canRecord && showDetails && (
        <Card
          title="自动录制与系统参数联动"
          subtitle="录像并发数、分段时长与自动录制开关可在右上角参数设置中统一调整"
          actions={
            <Button size="sm" kind="ghost" onClick={() => navigate('/recordings')}>
              {t('nav.recordings')}
            </Button>
          }
        >
          <div className="hstack" style={{ flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
            <Badge tone={rec?.auto ? 'ok' : 'neutral'}>
              自动录制：{rec?.auto ? '已开启' : '手动模式'}
            </Badge>
            <Badge tone={rec?.running ? 'ok' : 'neutral'}>
              当前录像 {rec?.running ?? 0}/{rec?.max_concurrent ?? '—'}
            </Badge>
            <Badge tone={rec?.ffmpeg_ok === false ? 'bad' : 'ok'}>
              FFmpeg {rec?.ffmpeg_ok === false ? '缺失' : '就绪'}
            </Badge>
            <span className="muted hint">
              原画 · 10 分钟分段 · 磁盘剩余 {rec?.disk_free_gb ?? '—'} GB
            </span>
          </div>
        </Card>
      )}

      <Card
        title={t('rooms.defaults.title')}
        subtitle={t('rooms.defaults.subtitle')}
        actions={
          <Row gap={8}>
            <Button
              size="sm"
              kind="ghost"
              busy={saveCurrentAsDefault.busy}
              disabled={rooms.length === 0}
              onClick={() => void saveCurrentAsDefault.run()}
            >
              {t('rooms.defaults.save_current')}
            </Button>
            <Button
              size="sm"
              kind="primary"
              busy={saveDefaults.busy}
              onClick={() => void saveDefaults.run()}
            >
              {t('common.save')}
            </Button>
          </Row>
        }
      >
        <Field
          label={t('rooms.defaults.field')}
          hint={t('rooms.defaults.field_hint')}
        >
          <Textarea
            value={defaultText}
            onChange={setDefaultText}
            rows={5}
            placeholder={t('rooms.defaults.placeholder')}
          />
        </Field>
        {defaultsQ.error && <ErrorBox error={defaultsQ.error} onRetry={defaultsQ.reload} />}
        {saveDefaults.error && <ErrorBox error={saveDefaults.error} />}
        {saveCurrentAsDefault.error && <ErrorBox error={saveCurrentAsDefault.error} />}
        {lastDefaultResult && (
          <div className="muted" style={{ marginTop: 8 }}>
            {t('rooms.defaults.saved', { n: lastDefaultResult.room_ids?.length ?? 0 })}
            {lastDefaultResult.applied === false
              ? t('rooms.defaults.not_applied', {
                  note: lastDefaultResult.note ?? t('rooms.defaults.fallback_note'),
                })
              : t('rooms.defaults.diff', {
                  added: lastDefaultResult.added?.length ?? 0,
                  removed: lastDefaultResult.removed?.length ?? 0,
                })}
            {(lastDefaultResult.skipped_offline?.length ?? 0) > 0
              ? t('rooms.defaults.skipped', { n: lastDefaultResult.skipped_offline?.length ?? 0 })
              : ''}
            {(lastDefaultResult.errors?.length ?? 0) > 0 && (
              <span style={{ color: 'var(--bad)' }}>
                {t('rooms.defaults.errors', { errors: (lastDefaultResult.errors ?? []).join('; ') })}
              </span>
            )}
          </div>
        )}
      </Card>

      {showDetails && healthcheckCard}

      <Card
        title={t('rooms.follow.title')}
        subtitle={t('rooms.follow.subtitle')}
        actions={
          <Row gap={8}>
            <Toggle checked={followOn} onChange={setFollowOn} label={t('rooms.follow.enable')} />
            <Button size="sm" kind="primary" busy={saveSched.busy} onClick={() => void saveSched.run()}>
              {t('common.save')}
            </Button>
          </Row>
        }
      >
        {saveSched.error && <ErrorBox error={saveSched.error} />}
        <Row gap={10}>
          <Field label={t('rooms.follow.interval')}>
            <Input value={followMin} onChange={setFollowMin} type="number" />
          </Field>
          <Field label={t('rooms.follow.limit')}>
            <Input value={followLimit} onChange={setFollowLimit} type="number" />
          </Field>
          <Button size="sm" kind="ghost" busy={runSched.busy} onClick={() => void runSched.run()}>
            {t('rooms.follow.run')}
          </Button>
        </Row>
        <div className="muted hint">
          {schedQ.data?.last_run
            ? t('rooms.follow.last', {
                time: new Date(schedQ.data.last_run * 1000).toLocaleString(),
                candidates: schedQ.data.last_result?.candidates ?? 0,
                added: schedQ.data.last_result?.added ?? 0,
              })
            : t('rooms.follow.never')}
          {schedQ.data?.last_error ? t('rooms.follow.error', { err: schedQ.data.last_error }) : ''}
        </div>
      </Card>

      <StepWizardFooter
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
        pendingHint="本步为可选增强配置：可配置常驻房间或定时关注巡检，也可直接进入下一步"
        readyHint="巡检与常驻策略已配置完成，可前往第 3 步进入实时弹幕 / 大屏监控"
      />
      </div>
      )}

      {step === 'monitor' && (
      <div className="wiz-panel-stage">
      <SimpleGuideBox
        step={3}
        title="打开实时弹幕看板或自动录屏"
        summary="监控已准备就绪，点右侧「进入多房实时监控看板」即可同步观看弹幕、人气与录制画面。"
      />
      {showDetails && (
      <StepStageBanner
        stepNumber={3}
        title="进入实时弹幕 / 大屏监控"
        subtitle="监控采集已准备就绪，查看房间实时状态并一键跳转至多房弹幕大屏、推流伴侣或自动录制"
        actions={
          <Button
            size="sm"
            kind="primary"
            onClick={() => navigate('/plugins/live.ops.suite?tab=push')}
          >
            打开多房实时监控 / 推流看板 →
          </Button>
        }
      />
      )}

      <Card
        title="监控运行态势总览"
        subtitle={`当前监控 ${rooms.length} 个房间 · 正常 ${healthCounts.ok} · 降级 ${healthCounts.degraded} · 离线 ${healthCounts.down}`}
        actions={
          <div className="hstack" style={{ flexWrap: 'wrap', gap: 6 }}>
            <Button
              size="sm"
              kind="ghost"
              busy={healthcheck.busy}
              disabled={rooms.length === 0}
              onClick={() => void healthcheck.run().then(reload)}
            >
              {t('rooms.btn.healthcheck')}
            </Button>
            {canRecord && (
              <Button size="sm" kind="default" onClick={() => navigate('/recordings')}>
                {t('nav.recordings')}
              </Button>
            )}
            <Button
              size="sm"
              kind="primary"
              onClick={() => navigate('/plugins/live.ops.suite?tab=push')}
            >
              进入多房实时监控看板
            </Button>
          </div>
        }
      >
        <div className="hstack" style={{ flexWrap: 'wrap', gap: 8, marginBottom: 12 }}>
          <Badge tone="ok">{t('rooms.health.ok', { n: healthCounts.ok })}</Badge>
          <Badge tone="warn">{t('rooms.health.degraded', { n: healthCounts.degraded })}</Badge>
          <Badge tone="bad">{t('rooms.health.down', { n: healthCounts.down })}</Badge>
          <Badge tone={followOn ? 'ok' : 'neutral'}>
            定时关注巡检：{followOn ? `每 ${followMin} 分钟` : '未开启'}
          </Badge>
          <Badge tone={defaultRoomCount > 0 ? 'ok' : 'neutral'}>
            常驻默认房间：{defaultRoomCount} 个
          </Badge>
          {canRecord && (
            <Badge tone={rec?.running ? 'ok' : 'neutral'}>
              录像任务：{rec?.running ?? 0}/{rec?.max_concurrent ?? '—'}
            </Badge>
          )}
        </div>

        {rooms.length > 0 ? (
          <div className="scroll" style={{ maxHeight: 320, overflowY: 'auto' }}>
            {rooms.map((r) => {
              const isDown = r.health === 'down' || r.offline
              const isDegraded = r.health === 'degraded'
              return (
                <div
                  key={r.room_id}
                  className="hstack"
                  style={{
                    gap: 8,
                    flexWrap: 'wrap',
                    alignItems: 'center',
                    padding: '6px 0',
                    borderBottom: '1px solid var(--line)',
                  }}
                >
                  <Badge tone={isDown ? 'bad' : isDegraded ? 'warn' : 'ok'}>
                    {isDown ? '离线' : isDegraded ? '降级' : '在线'}
                  </Badge>
                  <Mono>{r.room_id}</Mono>
                  <span
                    className="clamp-1"
                    style={{ flex: '1 1 200px' }}
                    title={r.title || r.room_id}
                  >
                    {r.title || t('rooms.confirm.no_title')}
                  </span>
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() =>
                      navigate(
                        `/plugins/live.ops.suite?tab=push&room_id=${encodeURIComponent(r.room_id)}`,
                      )
                    }
                  >
                    打开实时看板
                  </Button>
                </div>
              )
            })}
          </div>
        ) : (
          <div className="muted hint">{t('rooms.list.hint_empty')}</div>
        )}
      </Card>

      {showDetails && healthcheckCard}

      <StepWizardFooter
        steps={wizardSteps}
        activeId={step}
        onChange={setStep}
        pendingHint="当前尚无在线直播间，可返回第 1 步添加房间或直接进入实时监控看板"
        readyHint="直播间采集状态良好，可一键进入多房实时弹幕与推流工作台"
        finishAction={
          <Button
            size="sm"
            kind="primary"
            onClick={() => navigate('/plugins/live.ops.suite?tab=push')}
          >
            前往多房实时监控 / 推流看板 →
          </Button>
        }
      />
      </div>
      )}


      <Modal
        open={addOpen}
        title={t('rooms.modal.title')}
        onClose={() => setAddOpen(false)}
        footer={
          <>
            <Button onClick={() => setAddOpen(false)} disabled={addRoom.busy}>
              {t('common.cancel')}
            </Button>
            <Button
              kind="primary"
              busy={addRoom.busy}
              disabled={!roomId.trim()}
              onClick={() => {
                void addRoom.run(roomId.trim()).then((r) => {
                  // 后端在"房间已在采集中/超上限"时返回 HTTP 200 + ok:false, 必须自己看 body。
                  if (r && r.ok) {
                    setAddOpen(false)
                    setRoomId('')
                    reload()
                  }
                })
              }}
            >
              {t('rooms.modal.confirm')}
            </Button>
          </>
        }
      >
        <Field label="room_id" hint={t('rooms.modal.room_id_hint')}>
          <Input value={roomId} onChange={setRoomId} placeholder="room_id" />
        </Field>
        <Field
          label={t('rooms.modal.title_field')}
          hint={t('rooms.modal.title_hint')}
        >
          <Input value="" onChange={() => {}} disabled placeholder={t('rooms.modal.title_ph')} />
        </Field>
        {addRoom.error && <ErrorBox error={addRoom.error} onRetry={addRoom.clear} />}
        {addRoom.result && addRoom.result.ok === false && (
          <div style={{ color: 'var(--bad)' }}>{addRoom.result.error ?? t('rooms.modal.fail')}</div>
        )}
        {addRoom.result?.ok && (
          <div className="muted">{t('rooms.modal.added', { rid: addRoom.result.room_id ?? roomId })}</div>
        )}
      </Modal>

      <Confirm
        open={!!delTarget}
        title={t('rooms.confirm.del_title')}
        danger
        confirmLabel={t('common.stop')}
        busy={delRoom.busy}
        body={
          <div>
            {t('rooms.confirm.del_body', {
              rid: delTarget?.room_id ?? '',
              title: delTarget?.title || t('rooms.confirm.no_title'),
            })}
          </div>
        }
        onCancel={() => setDelTarget(null)}
        onConfirm={() => {
          if (!delTarget) return
          void delRoom.run(delTarget.room_id).then(() => {
            setDelTarget(null)
            reload()
          })
        }}
      />
      {delRoom.error && <ErrorBox error={delRoom.error} />}

      <Confirm
        open={stopAsk}
        title={t('dash.confirm.stop_title')}
        danger
        confirmLabel={t('dash.confirm.stop_label')}
        busy={stopAll.busy}
        body={<div>{t('rooms.confirm.stop_body', { n: rooms.length })}</div>}
        onCancel={() => setStopAsk(false)}
        onConfirm={() => {
          void stopAll.run().then(() => {
            setStopAsk(false)
            reload()
          })
        }}
      />

      <Confirm
        open={purgeAsk}
        title={t('rooms.confirm.purge_title')}
        confirmLabel={t('rooms.confirm.purge_label')}
        busy={purgeOffline.busy}
        body={
          <div>
            {t('rooms.confirm.purge_body')}
          </div>
        }
        onCancel={() => setPurgeAsk(false)}
        onConfirm={() => {
          void purgeOffline.run().then(() => {
            setPurgeAsk(false)
            reload()
          })
        }}
      />
      </Stack>
    </Page>
  )
}