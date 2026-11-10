// 每个账号一张独立任务面板。
//
// 这里的所有请求都显式带该卡片的 account_id，绝不依赖全局当前账号 ——
// 否则在 A 账号的卡片上点「停止全部」会停到当前选中的 B 账号。
// 面板自身 5 秒轮询；开始/停止/同步后立即 reload。

import { useState } from 'react'
import { ApiError, api, assertOk, useAction, useQuery } from '../api'
import { t, useLang } from '../i18n'
import type { AccountTaskSyncResp, AccountTasksResp } from '../types'
import type { AccountRow } from './AccountCard'
import {
  Badge,
  Button,
  Card,
  Confirm,
  ErrorBox,
  Grid,
  Mono,
  Row,
  Select,
  Stack,
  Toggle,
} from './ui'

function accountName(a: AccountRow): string {
  return a.label || a.account_id
}

function materialOf(a: AccountRow): { usable: boolean | null; missing: string[] } {
  const m = (a.material ?? {}) as Record<string, unknown>
  const usable = typeof m.usable === 'boolean' ? m.usable : null
  const missing = Array.isArray(m.missing_required)
    ? m.missing_required.filter((x): x is string => typeof x === 'string')
    : []
  return { usable, missing }
}

export default function AccountTaskPanel(props: {
  account: AccountRow
  accounts: AccountRow[]
}) {
  useLang()
  const a = props.account
  const id = a.account_id
  const [stopAsk, setStopAsk] = useState(false)
  const [syncTargets, setSyncTargets] = useState<string[]>([])
  const [mode, setMode] = useState<'merge' | 'replace'>('merge')

  const q = useQuery<AccountTasksResp>(
    () => api.get<AccountTasksResp>(`/api/accounts/${encodeURIComponent(id)}/tasks`),
    [id],
    { intervalMs: 5000 },
  )

  const startFeed = useAction(async () => {
    const r = await api.post<{ ok?: boolean; added?: number; error?: string }>(
      '/api/collector/start_feed',
      undefined,
      { account_id: id },
    )
    assertOk(r, t('acct.task.startFeed'))
    q.reload()
    return r
  })

  const stopAll = useAction(async () => {
    const r = await api.post<{ ok?: boolean; stopped?: number; error?: string }>(
      '/api/collector/stop_all',
      undefined,
      { account_id: id },
    )
    assertOk(r, t('acct.task.stopAll'))
    q.reload()
    return r
  })

  const sync = useAction(async () => {
    const r = await api.post<AccountTaskSyncResp>(
      `/api/accounts/${encodeURIComponent(id)}/tasks/sync`,
      { target_account_ids: syncTargets, mode },
    )
    assertOk(r, t('acct.task.syncRun'))
    q.reload()
    return r
  })

  const d = q.data
  const collector = d?.collector ?? {}
  const rooms = collector.rooms ?? []
  const activeRooms = collector.active_rooms ?? rooms.length
  const runningRooms = rooms.filter((r) => r.collecting && !r.stopping).length
  const schedule = d?.schedule ?? {}
  const enabled = d?.enabled ?? a.enabled !== false
  const isDefault = d?.default ?? a.is_default === true
  const running = d?.running === true
  const mat = materialOf(a)
  const others = props.accounts.filter((x) => x.account_id !== id)
  const syncErr = sync.error as ApiError | null

  const toggleTarget = (target: string, on: boolean) => {
    setSyncTargets((prev) =>
      on ? (prev.includes(target) ? prev : [...prev, target]) : prev.filter((x) => x !== target),
    )
  }

  return (
    <Card
      title={
        <span>
          {accountName(a)} <span className="muted">·</span> <Mono>{id}</Mono>
        </span>
      }
      subtitle={t('acct.task.subtitleOne')}
      actions={
        <>
          {isDefault && <Badge tone="info">{t('acct.default')}</Badge>}
          <Badge tone={enabled ? 'ok' : 'bad'}>
            {enabled ? t('acct.enabled') : t('acct.disabled')}
          </Badge>
          <Button size="sm" kind="ghost" busy={q.loading} onClick={q.reload}>
            {t('acct.task.refresh')}
          </Button>
        </>
      }
    >
      <Stack>
        <div className="kvlist">
          <div className="kvitem">
            <span className="muted">{t('acct.task.material')}</span>
            <span>
              <Badge tone={mat.usable === true ? 'ok' : mat.usable === false ? 'bad' : 'neutral'}>
                {mat.usable === true
                  ? t('acct.task.bound')
                  : mat.usable === false
                    ? t('acct.task.unbound')
                    : t('acct.matUnknown')}
              </Badge>
              {mat.missing.length > 0 && (
                <span className="muted hint"> {t('acct.task.missing', { list: mat.missing.join(', ') })}</span>
              )}
            </span>
          </div>
          <div className="kvitem">
            <span className="muted">{t('acct.task.state')}</span>
            <span>
              <Badge tone={running ? 'ok' : 'neutral'}>
                {running ? t('acct.task.running') : t('acct.task.idle')}
              </Badge>
            </span>
          </div>
          <div className="kvitem">
            <span className="muted">{t('acct.task.activeRooms')}</span>
            <span>
              {activeRooms}
              {collector.max_rooms !== undefined ? ` / ${collector.max_rooms}` : ''}
              <span className="muted hint"> {t('acct.task.roomsHint', { n: rooms.length })}</span>
            </span>
          </div>
          <div className="kvitem">
            <span className="muted">{t('acct.task.runningRooms')}</span>
            <span>{runningRooms}</span>
          </div>
          <div className="kvitem">
            <span className="muted">{t('acct.task.follow')}</span>
            <span>
              <Badge tone={schedule.follow_enabled ? 'ok' : 'neutral'}>
                {schedule.follow_enabled ? t('acct.task.followOn') : t('acct.task.followOff')}
              </Badge>
              <span className="muted hint">
                {' '}
                {t('acct.task.followCfg', {
                  min: schedule.follow_interval_min ?? '—',
                  limit: schedule.follow_limit ?? '—',
                })}
              </span>
            </span>
          </div>
        </div>

        {q.error && <ErrorBox error={q.error} onRetry={q.reload} />}
        {startFeed.error && <ErrorBox error={startFeed.error} onRetry={startFeed.clear} />}
        {stopAll.error && <ErrorBox error={stopAll.error} onRetry={stopAll.clear} />}
        {startFeed.result && (
          <div className="muted hint">
            {t('acct.task.startOk', { n: startFeed.result.added ?? 0 })}
          </div>
        )}
        {stopAll.result && (
          <div className="muted hint">
            {t('acct.task.stopOk', { n: stopAll.result.stopped ?? 0 })}
          </div>
        )}

        <Row gap={8}>
          <Button
            size="sm"
            kind="primary"
            busy={startFeed.busy}
            disabled={!enabled}
            onClick={() => void startFeed.run()}
          >
            {t('acct.task.startFeed')}
          </Button>
          <Button
            size="sm"
            kind="danger"
            disabled={!enabled}
            onClick={() => setStopAsk(true)}
          >
            {t('acct.task.stopAll')}
          </Button>
        </Row>

        {others.length > 0 && (
          <div style={{ borderTop: '1px solid var(--line)', paddingTop: 8 }}>
            <div className="field-lb">{t('acct.task.syncTitle')}</div>
            <div className="muted hint" style={{ marginBottom: 6 }}>
              {t('acct.task.syncHint')}
            </div>
            <Grid min={180}>
              {others.map((o) => (
                <Toggle
                  key={o.account_id}
                  checked={syncTargets.includes(o.account_id)}
                  onChange={(v) => toggleTarget(o.account_id, v)}
                  label={accountName(o)}
                  hint={o.account_id}
                />
              ))}
            </Grid>
            <Row gap={8}>
              <div style={{ width: 170 }}>
                <Select
                  value={mode}
                  onChange={setMode}
                  options={[
                    { value: 'merge', label: t('acct.task.modeMerge') },
                    { value: 'replace', label: t('acct.task.modeReplace') },
                  ]}
                />
              </div>
              <Button
                size="sm"
                busy={sync.busy}
                disabled={syncTargets.length === 0}
                onClick={() => void sync.run()}
              >
                {t('acct.task.syncRun')}
              </Button>
            </Row>
            {syncErr && <ErrorBox error={syncErr} onRetry={sync.clear} />}
            {sync.result?.targets?.length ? (
              <div className="kvlist" style={{ marginTop: 8 }}>
                {sync.result.targets.map((tg) => (
                  <div className="kvitem" key={tg.account_id}>
                    <span>
                      <Mono>{tg.account_id}</Mono>
                    </span>
                    <span className="hstack" style={{ gap: 6 }}>
                      <Badge tone={tg.ok ? 'ok' : 'bad'}>
                        {tg.ok ? t('acct.task.syncOK') : t('acct.task.syncFail')}
                      </Badge>
                      <span className="muted">
                        {t('acct.task.syncDiff', { added: tg.added ?? 0, removed: tg.removed ?? 0 })}
                      </span>
                      {tg.error ? <span style={{ color: 'var(--bad)' }}>{tg.error}</span> : null}
                    </span>
                  </div>
                ))}
              </div>
            ) : null}
          </div>
        )}
      </Stack>

      <Confirm
        open={stopAsk}
        danger
        busy={stopAll.busy}
        title={t('acct.task.stopConfirmTitle')}
        confirmLabel={t('acct.task.stopAll')}
        body={<div>{t('acct.task.stopConfirmBody', { id })}</div>}
        onCancel={() => setStopAsk(false)}
        onConfirm={() => {
          void stopAll.run().then(() => setStopAsk(false))
        }}
      />
    </Card>
  )
}
