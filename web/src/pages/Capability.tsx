// 运维面板 · 逆向探针（实时运行时诊断，取代所有历史静态开发笔记）
// 后端数据源：
//   GET  /api/capability/live   -> 实时签名状态、msToken、IM WS、五道发信闸门、通道分工与能力矩阵
//   POST /api/capability/probe  -> 触发一次真实 a_bogus + web_sign + X-Bogus 基准压测并回传实测耗时
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, useQuery } from '../api'
import type { LiveCapabilityItem, LiveCapabilityResp, LiveChannelItem } from '../capability'
import LiveCards from '../components/capability/LiveCards'
import { HelpTipPopover } from '../components/HelpTip'
import { toast } from '../components/Toast'
import {
  Badge,
  Button,
  Card,
  ErrorBox,
  Loading,
  Mono,
  Page,
  Stack,
  Table,
  fmtTime,
} from '../components/ui'
import { t, useLang } from '../i18n'
import '../styles/ops.css'

function StatusPill(props: { status: string }) {
  const s = (props.status || 'standby').toLowerCase()
  const meta: Record<string, { cls: string; key: string }> = {
    ready: { cls: 'ops-pill-ready', key: 'opsEx.capPage.stReady' },
    gated: { cls: 'ops-pill-gated', key: 'opsEx.capPage.stGated' },
    limited: { cls: 'ops-pill-limited', key: 'opsEx.capPage.stLimited' },
    standby: { cls: 'ops-pill-standby', key: 'opsEx.capPage.stStandby' },
    degraded: { cls: 'ops-pill-degraded', key: 'opsEx.capPage.stDegraded' },
  }
  const m = meta[s] ?? meta.standby
  return <span className={`ops-pill ${m.cls}`}>{t(m.key)}</span>
}

function fmtSizeKb(bytes: number | undefined): string {
  if (!bytes || bytes <= 0) return '—'
  return `${(bytes / 1024).toFixed(1)} KB`
}

function normalizeDiagnosticText(text: string | undefined | null): string {
  if (!text) return ''
  return text.replace(/unexepcted session length/gi, 'unexpected session length')
}

export default function Capability() {
  const [lang] = useLang()

  const liveQ = useQuery<LiveCapabilityResp>(
    () => api.get<LiveCapabilityResp>('/api/capability/live'),
    [],
  )
  const [probed, setProbed] = useState<LiveCapabilityResp | null>(null)
  const [probing, setProbing] = useState(false)

  const live = probed ?? liveQ.data

  const handleRefresh = () => {
    setProbed(null)
    liveQ.reload()
  }

  const runProbe = async () => {
    setProbing(true)
    try {
      const res = await api.post<LiveCapabilityResp>('/api/capability/probe', {})
      setProbed(res)
      const s = res.signing
      if (s?.bridge_ok) {
        toast.success(t('opsEx.capPage.probeOk', { ver: s.bdms_version, ms: s.latency_ms ?? '—', len: s.sample_len }))
      } else {
        toast.error(normalizeDiagnosticText(s?.error) || t('opsEx.capPage.probeDegraded'))
      }
    } catch (e) {
      const msg = normalizeDiagnosticText(String((e as Error).message || e))
      toast.error(t('opsEx.capPage.probeFail', { msg }))
    } finally {
      setProbing(false)
    }
  }

  const capabilities = live?.capabilities ?? []
  const channels = live?.channels ?? []
  const signing = live?.signing
  const gates = live?.gates

  const readyCount = capabilities.filter((c) => c.status === 'ready').length
  const totalCaps = capabilities.length

  const groupedCaps = useMemo(() => {
    const map = new Map<string, LiveCapabilityItem[]>()
    for (const item of capabilities) {
      const g = item.group || t('opsEx.capPage.groupGeneral')
      const arr = map.get(g) ?? []
      arr.push(item)
      map.set(g, arr)
    }
    return Array.from(map.entries())
  }, [capabilities, lang])

  const wsRunning = live?.ws?.running_count ?? 0
  const wsTotal = live?.ws?.clients?.length ?? 0

  return (
    <Page
      title={t('opsEx.capPage.title')}
      desc={t('opsEx.capPage.desc')}
      actions={
        <div className="hstack" style={{ gap: 8 }}>
          <HelpTipPopover
            label={t('opsEx.capPage.boundLabel')}
            title={t('opsEx.capPage.boundTitle')}
            items={[t('opsEx.capPage.bound1'), t('opsEx.capPage.bound2'), t('opsEx.capPage.bound3')]}
          />
          {live?.checked_at ? (
            <Badge tone="neutral">
              {t('opsEx.capPage.checked')} {fmtTime(live.checked_at)}
            </Badge>
          ) : null}
          <Button size="sm" kind="default" busy={liveQ.loading} onClick={handleRefresh}>
            {t('common.refresh')}
          </Button>
          <Button size="sm" kind="primary" busy={probing} onClick={() => void runProbe()}>
            {t('opsEx.capPage.runProbe')}
          </Button>
        </div>
      }
    >
      <Stack>
        {liveQ.error ? (
          <ErrorBox error={liveQ.error} onRetry={handleRefresh} />
        ) : !live ? (
          <Card>
            <Loading label={t('common.loading')} />
          </Card>
        ) : (
          <>
            {/* 1. 顶部实时 KPI 概览 */}
            <div className="ops-kpi-grid">
              <div className="ops-kpi-tile">
                <span className="ops-kpi-label">
                  {t('opsEx.capPage.kpiCaps')}
                </span>
                <div className="ops-kpi-value">
                  <span>
                    {readyCount} / {totalCaps}
                  </span>
                  <StatusPill
                    status={readyCount === totalCaps ? 'ready' : 'limited'}
                  />
                </div>
                <span className="ops-kpi-hint">
                  {t('opsEx.capPage.kpiCapsHint')}
                </span>
              </div>

              <div className="ops-kpi-tile">
                <span className="ops-kpi-label">
                  {t('opsEx.capPage.kpiBridge')}
                </span>
                <div className="ops-kpi-value">
                  <span>v{signing?.bdms_version || '—'}</span>
                  <StatusPill status={signing?.bridge_ok ? 'ready' : 'degraded'} />
                </div>
                <span className="ops-kpi-hint">
                  {signing?.latency_ms != null
                    ? t('opsEx.capPage.kpiBridgeMeasured', { ms: signing.latency_ms, len: signing.sample_len })
                    : t('opsEx.capPage.kpiBridgeIdle', { size: fmtSizeKb(signing?.bdms_size_bytes) })}
                </span>
              </div>

              <div className="ops-kpi-tile">
                <span className="ops-kpi-label">
                  {t('opsEx.capPage.kpiAccWs')}
                </span>
                <div className="ops-kpi-value">
                  <span>{live.accounts_count ?? 0}</span>
                  <Badge tone={wsRunning > 0 ? 'ok' : 'neutral'}>
                    WS {wsRunning}/{wsTotal}
                  </Badge>
                </div>
                <span className="ops-kpi-hint">
                  {wsRunning > 0 ? t('opsEx.capPage.kpiWsActive', { n: wsRunning }) : t('opsEx.capPage.kpiWsIdle')}
                </span>
              </div>

              <div className="ops-kpi-tile">
                <span className="ops-kpi-label">
                  {t('opsEx.capPage.kpiGates')}
                </span>
                <div className="ops-kpi-value">
                  <Badge tone={gates?.allow_write ? 'warn' : 'ok'}>
                    {gates?.allow_write ? t('opsEx.capPage.writeOn') : t('opsEx.capPage.readOnly')}
                  </Badge>
                </div>
                <span className="ops-kpi-hint">
                  {t('opsEx.capPage.kpiGatesHint', { dm: gates?.im_real_send_ready ? t('opsEx.capPage.dmLive') : t('opsEx.capPage.dmBlocked'), cm: gates?.comment_real_send_ready ? t('opsEx.capPage.dmLive') : t('opsEx.capPage.cmDraft') })}
                </span>
              </div>
            </div>

            {/* 2. 实时发送闸门与协议自检总览条 */}
            {gates && (
              <div className="ops-gates-strip">
                <div className="ops-gates-left">
                  <div className="ops-gates-title">
                    <span>
                      {t('opsEx.capPage.gatesTitle')}
                    </span>
                    <Badge tone={gates.im_allow_protocol_send ? 'warn' : 'neutral'}>
                      im.allow_protocol_send = {String(gates.im_allow_protocol_send)}
                    </Badge>
                    <Badge tone="neutral">im.mode = {gates.im_mode}</Badge>
                  </div>

                  <div className="ops-gates-row">
                    <span
                      className={
                        'ops-gate-chip ' + (gates.im_real_send_ready ? 'is-open' : 'is-locked')
                      }
                    >
                      <span>{gates.im_real_send_ready ? '🟢' : '🛡️'}</span>
                      <strong>{t('opsEx.capPage.realDm')}</strong>
                      <span>
                        {gates.im_real_send_ready ? t('opsEx.capPage.realDmReady') : t('opsEx.capPage.dmBlocked')}
                      </span>
                    </span>

                    <span
                      className={
                        'ops-gate-chip ' +
                        (gates.comment_real_send_ready ? 'is-open' : 'is-locked')
                      }
                    >
                      <span>{gates.comment_real_send_ready ? '🟢' : '🛡️'}</span>
                      <strong>{t('opsEx.capPage.realCm')}</strong>
                      <span>
                        {gates.comment_real_send_ready ? t('opsEx.capPage.realCmReady') : t('opsEx.capPage.realCmDraft')}
                      </span>
                    </span>

                    <span className="ops-gate-chip">
                      <span>🤖</span>
                      <span>
                        {t('opsEx.capPage.aiAutoReply', { dm: gates.im_auto_reply_enabled ? t('opsEx.capPage.on') : t('opsEx.capPage.off'), cm: gates.comment_ai_enabled ? t('opsEx.capPage.on') : t('opsEx.capPage.off') })}
                      </span>
                    </span>
                  </div>

                  {gates.im_blockers && gates.im_blockers.length > 0 ? (
                    <div className="ops-gate-blockers">
                      <span>{t('opsEx.capPage.dmBlockers')}</span>
                      {gates.im_blockers.map((b) => (
                        <span key={b} className="ops-blocker-tag">
                          {b}
                        </span>
                      ))}
                    </div>
                  ) : (
                    <div className="ops-gate-blockers">
                      <span style={{ color: 'var(--warn)' }}>
                        {t('opsEx.capPage.allGatesWarn')}
                      </span>
                    </div>
                  )}
                </div>

                <Link className="btn btn-sm btn-primary" to="/admin/settings?section=safety">
                  {t('opsEx.capPage.adjustGates')}
                </Link>
              </div>
            )}

            {/* 3. 实时签名与 a_bogus 诊断卡片 */}
            {signing && (
              <Card
                title={t('opsEx.capPage.signTitle')}
                subtitle={t('opsEx.capPage.signSub', { ver: signing.bdms_version })}
              >
                <div className="ops-sign-grid">
                  {/* 1. bdms.js + Node 签名桥 */}
                  <div className="ops-sign-item">
                    <div className="ops-sign-item-hd">
                      <span className="ops-sign-item-name">
                        Web a_bogus (bdms.js)
                      </span>
                      <StatusPill
                        status={signing.bridge_ok ? 'ready' : 'degraded'}
                      />
                    </div>
                    <div className="ops-sign-item-val">
                      <Mono>v{signing.bdms_version || 'unknown'}</Mono>{' '}
                      <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
                        ({fmtSizeKb(signing.bdms_size_bytes)})
                      </span>
                    </div>
                    <div className="ops-sign-item-sub">
                      {t('opsEx.capPage.nodeBridge')}{' '}
                      <strong>
                        {signing.node_available
                          ? signing.bridge_ok ? t('opsEx.capPage.nodeOk') : t('opsEx.capPage.nodeErr')
                          : t('opsEx.capPage.nodeMissing')}
                      </strong>
                      <br />
                      {signing.latency_ms != null ? (
                        <>
                          {t('opsEx.capPage.measured')}{' '}
                          <Mono>{signing.latency_ms} ms</Mono> ·{' '}
                          <Mono>{signing.sample_len}</Mono>{' '}
                          {t('opsEx.capPage.chars')}
                        </>
                      ) : (
                        <span className="muted">
                          {t('opsEx.capPage.clickProbe')}
                        </span>
                      )}
                    </div>
                  </div>

                  {/* 2. x-secsdk-web-signature (web_sign) */}
                  <div className="ops-sign-item">
                    <div className="ops-sign-item-hd">
                      <span className="ops-sign-item-name">
                        x-secsdk-web-signature
                      </span>
                      <StatusPill
                        status={signing.web_sign_ok ? 'ready' : 'degraded'}
                      />
                    </div>
                    <div className="ops-sign-item-val">
                      {signing.web_sign_ok ? t('opsEx.capPage.wsOk') : t('opsEx.capPage.probeErr')}
                    </div>
                    <div className="ops-sign-item-sub">
                      {t('opsEx.capPage.wsDesc')}
                    </div>
                  </div>

                  {/* 3. X-Bogus 自动容灾 */}
                  <div className="ops-sign-item">
                    <div className="ops-sign-item-hd">
                      <span className="ops-sign-item-name">
                        {t('opsEx.capPage.xbName')}
                      </span>
                      <StatusPill
                        status={signing.xbogus_ok ? 'ready' : 'degraded'}
                      />
                    </div>
                    <div className="ops-sign-item-val">
                      {signing.xbogus_ok ? t('opsEx.capPage.xbOk') : t('opsEx.capPage.probeErr')}
                    </div>
                    <div className="ops-sign-item-sub">
                      {t('opsEx.capPage.xbDesc')}
                    </div>
                  </div>

                  {/* 4. 桌面端纯 Python a_bogus */}
                  <div className="ops-sign-item">
                    <div className="ops-sign-item-hd">
                      <span className="ops-sign-item-name">
                        {t('opsEx.capPage.deskName')}
                      </span>
                      <StatusPill
                        status={signing.desktop_abogus_ok ? 'ready' : 'degraded'}
                      />
                    </div>
                    <div className="ops-sign-item-val">
                      {signing.desktop_abogus_ok ? t('opsEx.capPage.deskOk') : t('opsEx.capPage.deskMissing')}
                    </div>
                    <div className="ops-sign-item-sub">
                      {t('opsEx.capPage.deskDesc')}
                    </div>
                  </div>
                </div>

                {signing.error ? (
                  <div className="errbox" role="alert" style={{ marginTop: 10 }}>
                    <strong>{t('opsEx.capPage.signNote')}</strong>
                    {normalizeDiagnosticText(signing.error)}
                  </div>
                ) : null}
              </Card>
            )}

            {/* 4. msToken 供应链 + IM WS 实时控制（5 项指标在桌面排满单行，消除 4+1 孤儿行） */}
            <div className="cap-live-cards-wrap">
              <style>{`
                .cap-live-cards-wrap .grid {
                  grid-template-columns: repeat(5, minmax(0, 1fr));
                  gap: 10px;
                }
                @media (max-width: 1120px) {
                  .cap-live-cards-wrap .grid {
                    grid-template-columns: repeat(3, minmax(0, 1fr));
                  }
                }
                @media (max-width: 680px) {
                  .cap-live-cards-wrap .grid {
                    grid-template-columns: repeat(2, minmax(0, 1fr));
                  }
                }
              `}</style>
              <LiveCards onChanged={handleRefresh} />
            </div>

            {/* 5. 实时能力矩阵（直接来自 GET /api/capability/live） */}
            <Card
              title={t('opsEx.capPage.matTitle')}
              subtitle={t('opsEx.capPage.matSub')}
              actions={
                <Badge tone="neutral">
                  {readyCount}/{totalCaps} {t('opsEx.capPage.readySuffix')}
                </Badge>
              }
            >
              <div className="ops-cap-groups">
                {groupedCaps.map(([group, items]) => (
                  <div key={group}>
                    <div className="ops-cap-group-hd">
                      <span>{group}</span>
                      <span className="ops-cap-group-line" />
                    </div>
                    <div
                      className="ops-cap-grid"
                      style={items.length === 1 ? { gridTemplateColumns: 'minmax(0, 1fr)' } : undefined}
                    >
                      {items.map((cap) => (
                        <div key={cap.id} className="ops-cap-card">
                          <div className="ops-cap-card-hd">
                            <span className="ops-cap-card-name">{cap.name}</span>
                            <StatusPill status={cap.status} />
                          </div>
                          <div className="ops-cap-card-summary">{normalizeDiagnosticText(cap.summary)}</div>
                          {cap.caveat ? (
                            <div className="ops-cap-card-caveat">{normalizeDiagnosticText(cap.caveat)}</div>
                          ) : null}
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </Card>

            {/* 6. 通道与端点实时分工表（直接来自 GET /api/capability/live） */}
            <Card
              title={t('opsEx.capPage.chTitle')}
              subtitle={t('opsEx.capPage.chSub')}
            >
              <Table<LiveChannelItem>
                rows={channels}
                rowKey={(r) => `${r.host}-${r.protocol}`}
                columns={[
                  {
                    key: 'host',
                    label: <span style={{ whiteSpace: 'nowrap' }}>{t('opsEx.capPage.colHost')}</span>,
                    render: (r) => (
                      <div
                        style={{ maxWidth: 150, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                        title={r.host}
                      >
                        <Mono>{r.host}</Mono>
                      </div>
                    ),
                  },
                  {
                    key: 'protocol',
                    label: <span style={{ whiteSpace: 'nowrap' }}>{t('opsEx.capPage.colProto')}</span>,
                    render: (r) => (
                      <Badge tone="info">
                        <span
                          style={{
                            display: 'inline-block',
                            maxWidth: 96,
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                            verticalAlign: 'bottom',
                          }}
                          title={r.protocol}
                        >
                          {r.protocol}
                        </span>
                      </Badge>
                    ),
                  },
                  {
                    key: 'role',
                    label: <span style={{ whiteSpace: 'nowrap' }}>{t('opsEx.capPage.colRole')}</span>,
                    render: (r) => {
                      const text = normalizeDiagnosticText(r.role)
                      return (
                        <div
                          style={{ maxWidth: 130, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                          title={text}
                        >
                          {text}
                        </div>
                      )
                    },
                  },
                  {
                    key: 'auth',
                    label: <span style={{ whiteSpace: 'nowrap' }}>{t('opsEx.capPage.colAuth')}</span>,
                    render: (r) => {
                      const text = normalizeDiagnosticText(r.auth)
                      return (
                        <div
                          className="muted"
                          style={{ maxWidth: 130, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                          title={text}
                        >
                          {text}
                        </div>
                      )
                    },
                  },
                  {
                    key: 'status',
                    label: <span style={{ whiteSpace: 'nowrap' }}>{t('opsEx.capPage.colStatus')}</span>,
                    shrink: true,
                    render: (r) => <StatusPill status={r.status} />,
                  },
                  {
                    key: 'note',
                    label: <span style={{ whiteSpace: 'nowrap' }}>{t('opsEx.capPage.colNotes')}</span>,
                    render: (r) => {
                      const text = normalizeDiagnosticText(r.note)
                      return (
                        <div
                          className="muted hint"
                          style={{ maxWidth: 145, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                          title={text}
                        >
                          {text}
                        </div>
                      )
                    },
                  },
                ]}
              />
            </Card>
          </>
        )}
      </Stack>
    </Page>
  )
}
