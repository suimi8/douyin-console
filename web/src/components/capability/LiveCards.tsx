// 实时状态卡片：msToken 供应链 + IM WS 客户端运行态。
// 数据全部实时来自后端；msToken 只显示长度/来源/保质期，后端已保证不下发明文。
import { useState } from 'react'
import { api, useQuery } from '../../api'
import { getLang, t, useLang } from '../../i18n'
import { toast } from '../Toast'
import { Badge, Button, Card, ErrorBox, Grid, Stack, StatTile } from '../ui'

interface MstStatus {
  cached?: boolean
  has_token?: boolean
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

export default function LiveCards(props: { onChanged?: () => void }) {
  useLang()
  const en = getLang() === 'en'

  const diagQ = useQuery<MstStatus>(() => api.get<MstStatus>('/api/mstoken/status'), [])
  const wsQ = useQuery<{ clients: WsClient[] }>(
    () => api.get<{ clients: WsClient[] }>('/api/im/ws/status', { all_clients: true }),
    [],
  )
  const [refreshing, setRefreshing] = useState(false)
  const [refreshed, setRefreshed] = useState<MstRefresh | null>(null)
  const [refreshErr, setRefreshErr] = useState<string | null>(null)
  const [wsBusy, setWsBusy] = useState<string | null>(null)
  const [wsStartingDefault, setWsStartingDefault] = useState(false)
  const [wsErr, setWsErr] = useState<string | null>(null)

  const mst = diagQ.data
  const clients = wsQ.data?.clients ?? []
  const hasCache = Boolean(mst?.cached || mst?.has_token)

  const reloadBoth = () => {
    diagQ.reload()
    wsQ.reload()
  }

  const refresh = async () => {
    setRefreshing(true)
    setRefreshErr(null)
    try {
      const r = await api.post<MstRefresh>('/api/mstoken/refresh', {})
      setRefreshed(r)
      diagQ.reload()
      props.onChanged?.()
      if (r.ok) {
        toast.success(
          en
            ? `msToken refreshed (${r.source || 'auto'} · ${r.token_len ?? 0} chars)`
            : `msToken 刷新成功（${r.source || '自动'} · ${r.token_len ?? 0} 字符）`,
        )
      } else {
        toast.error(r.error || t('cap.mst.refresh_fail'))
      }
    } catch (e) {
      const msg = String((e as Error).message || e)
      setRefreshErr(msg)
      toast.error(en ? `msToken refresh failed: ${msg}` : `msToken 刷新失败：${msg}`)
    } finally {
      setRefreshing(false)
    }
  }

  const startDefaultWs = async () => {
    setWsStartingDefault(true)
    setWsErr(null)
    try {
      await api.post('/api/im/ws/start', {})
      toast.success(
        en
          ? 'Default account IM WS receiver started'
          : '已启动默认账号 IM WS 实时收信',
      )
      wsQ.reload()
      props.onChanged?.()
    } catch (e) {
      const msg = String((e as Error).message || e)
      setWsErr(msg)
      toast.error(
        en ? `Failed to start IM WS: ${msg}` : `启动默认账号 WS 收信失败：${msg}`,
      )
    } finally {
      setWsStartingDefault(false)
    }
  }

  const wsAct = async (client: WsClient, isStart: boolean) => {
    const key = (client.account_id || '') + '|' + String(client.channel || '')
    setWsBusy(key)
    setWsErr(null)
    try {
      if (isStart) {
        await api.post('/api/im/ws/start', { account_id: client.account_id || undefined })
        toast.success(
          en
            ? `IM WS started (${client.account_id || 'default'})`
            : `已启动 IM WS 收信（${client.account_id || '默认账号'}）`,
        )
      } else {
        await api.post('/api/im/ws/stop', null, { account_id: client.account_id || undefined })
        toast.success(
          en
            ? `IM WS stopped (${client.account_id || 'default'})`
            : `已停止 IM WS 收信（${client.account_id || '默认账号'}）`,
        )
      }
      wsQ.reload()
      props.onChanged?.()
    } catch (e) {
      const msg = String((e as Error).message || e)
      setWsErr(msg)
      toast.error(
        en ? `WS action failed: ${msg}` : `WS 操作失败：${msg}`,
      )
    } finally {
      setWsBusy(null)
    }
  }

  const expiresIn = mst?.expires_in

  return (
    <Card
      title={t('cap.live.title')}
      subtitle={t('cap.live.subtitle')}
      actions={
        <Button
          size="sm"
          kind="ghost"
          busy={diagQ.loading || wsQ.loading}
          onClick={reloadBoth}
        >
          {t('common.refresh')}
        </Button>
      }
    >
      <Stack>
        {/* msToken 供应链 */}
        <Grid min={200}>
          <StatTile
            label={t('cap.mst.cached')}
            value={
              <Badge tone={hasCache ? 'ok' : 'bad'}>
                {hasCache ? t('cap.mst.has') : t('cap.mst.none')}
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

        <div className="hstack" style={{ gap: 8 }}>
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
        <div>
          <h3 className="sub" style={{ marginTop: 4 }}>{t('cap.ws.title')}</h3>
          <p className="muted hint" style={{ margin: '2px 0 8px' }}>
            {t('cap.ws.subtitle')}
          </p>

          {clients.length === 0 ? (
            <div className="ops-ws-empty">
              <div className="ops-ws-empty-text">
                <strong style={{ fontSize: 13 }}>
                  {en
                    ? 'No IM WebSocket client running yet'
                    : '当前尚未启动 IM WS 实时收信实例'}
                </strong>
                <span className="muted hint">
                  {en
                    ? 'Starts on-demand to avoid competing with browser tabs. Click to connect default account to frontier-im push.'
                    : '默认按需启动以避免与浏览器标签互踢；点击右侧按钮即可为默认账号建立 frontier-im 实时推送收信。'}
                </span>
              </div>
              <Button
                size="sm"
                kind="primary"
                busy={wsStartingDefault}
                onClick={() => void startDefaultWs()}
              >
                {en ? '▶ Start Default Account WS Receiver' : '▶ 启动默认账号 WS 实时收信'}
              </Button>
            </div>
          ) : (
            <Stack gap={8}>
              {clients.map((c) => {
                const key = (c.account_id || '') + '|' + String(c.channel || '')
                return (
                  <div key={key} className="ops-ws-client-row">
                    <div style={{ minWidth: 0 }}>
                      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                        <Badge tone={c.running ? 'ok' : 'neutral'}>
                          {c.running ? 'RUN' : 'STOP'}
                        </Badge>
                        <code className="mono clamp-1">{c.account_id || 'default'}</code>
                        {c.channel ? <Badge tone="info">{String(c.channel)}</Badge> : null}
                      </div>
                      <div className="muted hint" style={{ marginTop: 4 }}>
                        {t('cap.ws.frames')} {c.frames ?? 0} · {t('cap.ws.parsed')} {c.parsed ?? 0} ·{' '}
                        {t('cap.ws.stored')} {c.stored ?? 0} · reconnects {c.reconnects ?? 0}
                        {c.last_error ? ` · ${t('cap.ws.err')}: ${c.last_error}` : ''}
                      </div>
                    </div>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <Button
                        size="sm"
                        kind={c.running ? 'ghost' : 'primary'}
                        busy={wsBusy === key}
                        onClick={() => void wsAct(c, !c.running)}
                      >
                        {c.running ? t('cap.ws.stop') : t('cap.ws.start')}
                      </Button>
                    </div>
                  </div>
                )
              })}
            </Stack>
          )}
        </div>

        {wsErr ? <ErrorBox error={new Error(wsErr)} onRetry={() => setWsErr(null)} /> : null}
      </Stack>
    </Card>
  )
}
