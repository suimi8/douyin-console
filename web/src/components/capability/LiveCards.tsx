// 任务 15: 能力总览 · 实时状态卡片 (msToken 供应链 + IM WS 客户端运行态)。
// 数据全部实时来自后端; msToken 只显示长度/来源/保质期, 后端已保证不下发明文。
import { useState } from 'react'
import { api, useQuery } from '../../api'
import { t } from '../../i18n'
import { Badge, Button, Card, ErrorBox, Grid, Stack, StatTile } from '../ui'

interface MstStatus {
  cached?: boolean
  token_len?: number
  source?: string | null
  expires_in?: number | null
  node_available?: boolean
  node_last_error?: string | null
  body_template?: string
}
interface MstRefresh {
  ok?: boolean
  source?: string | null
  token_len?: number
  expires_at?: number | null
  error?: string | null
}
interface WsClient {
  account_id?: string
  running?: boolean
  channel?: string
  frames?: number
  parsed?: number
  stored?: number
  messages?: number
  reconnects?: number
  last_error?: string | null
  last_frame_at?: string | number | null
  db_total?: number | null
}

export default function LiveCards() {
  const diagQ = useQuery<MstStatus>(() => api.get<MstStatus>('/api/mstoken/status'), [])
  const wsQ = useQuery<{ clients: WsClient[] }>(
    () => api.get<{ clients: WsClient[] }>('/api/im/ws/status', { all_clients: true }),
    [],
  )
  const [refreshing, setRefreshing] = useState(false)
  const [refreshed, setRefreshed] = useState<MstRefresh | null>(null)
  const [refreshErr, setRefreshErr] = useState<string | null>(null)
  const [wsBusy, setWsBusy] = useState<string | null>(null)
  const [wsMsg, setWsMsg] = useState<string | null>(null)
  const [wsErr, setWsErr] = useState<string | null>(null)

  const mst = diagQ.data
  const clients = wsQ.data?.clients ?? []

  const refresh = async () => {
    setRefreshing(true)
    setRefreshErr(null)
    try {
      const r = await api.post<MstRefresh>('/api/mstoken/refresh', {})
      setRefreshed(r)
      diagQ.reload()
    } catch (e) {
      setRefreshErr(String((e as Error).message || e))
    } finally {
      setRefreshing(false)
    }
  }

  const wsAct = async (client: WsClient, isStart: boolean) => {
    const key = (client.account_id || '') + '|' + String(client.channel || '')
    setWsBusy(key)
    setWsErr(null)
    setWsMsg(null)
    try {
      if (isStart) {
        await api.post('/api/im/ws/start', { account_id: client.account_id || undefined })
        setWsMsg(t('cap.ws.started'))
      } else {
        await api.post('/api/im/ws/stop', null, { account_id: client.account_id || undefined })
        setWsMsg(t('cap.ws.stopped'))
      }
      wsQ.reload()
    } catch (e) {
      setWsErr(String((e as Error).message || e))
    } finally {
      setWsBusy(null)
    }
  }

  const expiresIn = mst?.expires_in

  return (
    <Card title={t('cap.live.title')} subtitle={t('cap.live.subtitle')}>
      <Stack>
        {/* msToken 供应链 */}
        <Grid min={260}>
          <StatTile
            label={t('cap.mst.cached')}
            value={
              <Badge tone={mst?.cached ? 'ok' : 'bad'}>
                {mst?.cached ? t('cap.mst.has') : t('cap.mst.none')}
              </Badge>
            }
          />
          <StatTile
            label={t('cap.mst.token_len')}
            value={mst?.token_len ? String(mst.token_len) : '—'}
            hint={mst?.token_len ? t('cap.mst.char') : undefined}
          />
          <StatTile
            label={t('cap.mst.expires_in')}
            value={
              typeof expiresIn === 'number'
                ? expiresIn > 0
                  ? `${Math.round(expiresIn / 3600)}h`
                  : t('cap.mst.expired')
                : t('cap.mst.expired')
            }
          />
          <StatTile
            label={t('cap.mst.source')}
            value={mst?.source ? <Badge tone="info">{mst.source}</Badge> : '—'}
          />
          <StatTile
            label={t('cap.mst.node_available')}
            value={
              <Badge tone={mst?.node_available ? 'ok' : 'warn'}>
                {mst?.node_available ? t('cap.status.done') : t('cap.status.todo')}
              </Badge>
            }
          />
        </Grid>
        {mst?.node_last_error ? (
          <p className="muted hint">
            {t('cap.mst.node_err')}: {mst.node_last_error}
          </p>
        ) : null}
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <Button size="sm" kind="ghost" busy={refreshing} onClick={() => void refresh()}>
            {t('cap.mst.refresh')}
          </Button>
          {refreshed ? (
            refreshed.ok ? (
              <Badge tone="ok">
                {t('cap.mst.refreshed')} · {refreshed.source} · {refreshed.token_len}
              </Badge>
            ) : (
              <span className="muted hint">{refreshed.error || t('cap.mst.refresh_fail')}</span>
            )
          ) : null}
          {refreshErr ? <span className="muted hint">{refreshErr}</span> : null}
        </div>

        {/* IM WS 客户端 */}
        <h3 className="sub">{t('cap.ws.title')}</h3>
        <p className="muted hint clamp-2">{t('cap.ws.subtitle')}</p>
        {clients.length === 0 ? (
          <div className="muted hint">{t('cap.ws.none')}</div>
        ) : (
          <Stack>
            {clients.map((c) => (
              <div
                key={String(c.account_id) + String(c.channel)}
                className="kvitem"
                style={{ display: 'grid', gridTemplateColumns: '1fr auto', rowGap: 4 }}
              >
                <div style={{ minWidth: 0 }}>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                    <Badge tone={c.running ? 'ok' : 'neutral'}>
                      {c.running ? 'RUN' : 'STOP'}
                    </Badge>
                    <code className="mono clamp-1">{c.account_id || '—'}</code>
                    <Badge tone="info">{String(c.channel || '')}</Badge>
                  </div>
                  <div className="muted hint">
                    {t('cap.ws.frames')} {c.frames ?? 0} · {t('cap.ws.parsed')} {c.parsed ?? 0} ·{' '}
                    {t('cap.ws.stored')} {c.stored ?? 0} · reconnects {c.reconnects ?? 0}
                    {c.last_error ? ` · ${t('cap.ws.err')}: ${c.last_error}` : ''}
                  </div>
                </div>
                <div style={{ display: 'flex', gap: 6 }}>
                  <Button
                    size="sm"
                    kind="ghost"
                    busy={wsBusy === (c.account_id || '') + '|' + String(c.channel || '')}
                    onClick={() => void wsAct(c, !c.running)}
                  >
                    {c.running ? t('cap.ws.stop') : t('cap.ws.start')}
                  </Button>
                </div>
              </div>
            ))}
          </Stack>
        )}
        {wsMsg ? <Badge tone="ok">{wsMsg}</Badge> : null}
        {wsErr ? <ErrorBox error={new Error(wsErr)} /> : null}
      </Stack>
    </Card>
  )
}
