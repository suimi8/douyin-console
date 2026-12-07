// 运维面板 · 逆向探针（实时运行时诊断，取代所有历史静态开发笔记）
// 后端数据源：
//   GET  /api/capability/live   -> 实时签名状态、msToken、IM WS、五道发信闸门、通道分工与能力矩阵
//   POST /api/capability/probe  -> 触发一次真实 a_bogus + web_sign + X-Bogus 基准压测并回传实测耗时
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, useQuery } from '../api'
import type { LiveCapabilityItem, LiveCapabilityResp, LiveChannelItem } from '../capability'
import LiveCards from '../components/capability/LiveCards'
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
import { getLang, t, useLang } from '../i18n'
import '../styles/ops.css'

function StatusPill(props: { status: string; en: boolean }) {
  const s = (props.status || 'standby').toLowerCase()
  const meta: Record<string, { cls: string; zh: string; en: string }> = {
    ready: { cls: 'ops-pill-ready', zh: '🟢 已就绪', en: '🟢 Ready' },
    gated: { cls: 'ops-pill-gated', zh: '🛡️ 安全拦截', en: '🛡️ Gated' },
    limited: { cls: 'ops-pill-limited', zh: '⚠️ 平台/授权受限', en: '⚠️ Limited' },
    standby: { cls: 'ops-pill-standby', zh: '⏸️ 待命', en: '⏸️ Standby' },
    degraded: { cls: 'ops-pill-degraded', zh: '🔴 降级', en: '🔴 Degraded' },
  }
  const m = meta[s] ?? meta.standby
  return <span className={`ops-pill ${m.cls}`}>{props.en ? m.en : m.zh}</span>
}

function fmtSizeKb(bytes: number | undefined): string {
  if (!bytes || bytes <= 0) return '—'
  return `${(bytes / 1024).toFixed(1)} KB`
}

export default function Capability() {
  useLang()
  const en = getLang() === 'en'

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
        toast.success(
          en
            ? `Live signing probe passed: bdms v${s.bdms_version} · ${s.latency_ms ?? '—'} ms · ${s.sample_len} chars`
            : `签名自检通过：bdms v${s.bdms_version} · 耗时 ${s.latency_ms ?? '—'} ms · 产出 ${s.sample_len} 字符`,
        )
      } else {
        toast.error(
          s?.error ||
            (en
              ? 'Signing probe finished with degraded bridge (fallback to X-Bogus)'
              : '签名自检完成，但 Node bdms 桥未就绪（已容灾降级至 X-Bogus）'),
        )
      }
    } catch (e) {
      const msg = String((e as Error).message || e)
      toast.error(en ? `Signing probe failed: ${msg}` : `签名自检失败：${msg}`)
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
      const g = item.group || (en ? 'General' : '通用能力')
      const arr = map.get(g) ?? []
      arr.push(item)
      map.set(g, arr)
    }
    return Array.from(map.entries())
  }, [capabilities, en])

  const wsRunning = live?.ws?.running_count ?? 0
  const wsTotal = live?.ws?.clients?.length ?? 0

  return (
    <Page
      title={en ? 'Live Ops Probe & Protocol Diagnostics' : '逆向探针 · 实时运行态诊断'}
      desc={
        en
          ? 'Real-time diagnostics from GET /api/capability/live — honest signing bridge status, send gates, msToken & WS runtime, and endpoint health.'
          : '全部数据实时采样自后端运行态（GET /api/capability/live）：真实签名桥状态、发送闸门、msToken/WS 运行态与通道健康度。'
      }
      actions={
        <div className="hstack" style={{ gap: 8 }}>
          {live?.checked_at ? (
            <Badge tone="neutral">
              {en ? 'Checked' : '探测于'} {fmtTime(live.checked_at)}
            </Badge>
          ) : null}
          <Button size="sm" kind="ghost" busy={liveQ.loading} onClick={handleRefresh}>
            {t('common.refresh')}
          </Button>
          <Button size="sm" kind="primary" busy={probing} onClick={() => void runProbe()}>
            {en ? '⚡ Run Live Signing Probe' : '⚡ 立即执行签名自检'}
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
                  {en ? 'Capabilities Ready' : '已就绪能力'}
                </span>
                <div className="ops-kpi-value">
                  <span>
                    {readyCount} / {totalCaps}
                  </span>
                  <StatusPill
                    status={readyCount === totalCaps ? 'ready' : 'limited'}
                    en={en}
                  />
                </div>
                <span className="ops-kpi-hint">
                  {en
                    ? 'Reflects real gates & platform limits'
                    : '按实时安全闸门与平台边界诚实统计'}
                </span>
              </div>

              <div className="ops-kpi-tile">
                <span className="ops-kpi-label">
                  {en ? 'Signing Bridge (bdms)' : '签名桥 (bdms.js)'}
                </span>
                <div className="ops-kpi-value">
                  <span>v{signing?.bdms_version || '—'}</span>
                  <StatusPill status={signing?.bridge_ok ? 'ready' : 'degraded'} en={en} />
                </div>
                <span className="ops-kpi-hint">
                  {signing?.latency_ms != null
                    ? en
                      ? `Measured ${signing.latency_ms} ms · ${signing.sample_len} chars`
                      : `实测 ${signing.latency_ms} ms · 产出 ${signing.sample_len} 字符`
                    : en
                      ? `${fmtSizeKb(signing?.bdms_size_bytes)} · Click Probe to benchmark`
                      : `${fmtSizeKb(signing?.bdms_size_bytes)} · 点击右上角自检实测耗时`}
                </span>
              </div>

              <div className="ops-kpi-tile">
                <span className="ops-kpi-label">
                  {en ? 'Accounts & IM WS' : '已绑账号 / IM WS 推送'}
                </span>
                <div className="ops-kpi-value">
                  <span>{live.accounts_count ?? 0}</span>
                  <Badge tone={wsRunning > 0 ? 'ok' : 'neutral'}>
                    WS {wsRunning}/{wsTotal}
                  </Badge>
                </div>
                <span className="ops-kpi-hint">
                  {wsRunning > 0
                    ? en
                      ? `${wsRunning} frontier-im push client(s) active`
                      : `${wsRunning} 个 frontier-im 实时推送客户端运行中`
                    : en
                      ? 'WS starts on-demand below to avoid tab kicks'
                      : 'WS 默认按需启动，可在下方实时状态卡一键拉起'}
                </span>
              </div>

              <div className="ops-kpi-tile">
                <span className="ops-kpi-label">
                  {en ? 'Outbound Send Gates' : '实时对外发送闸门'}
                </span>
                <div className="ops-kpi-value">
                  <Badge tone={gates?.allow_write ? 'warn' : 'ok'}>
                    {gates?.allow_write
                      ? en
                        ? 'Write ON'
                        : '写库已开'
                      : en
                        ? 'Read-Only'
                        : '只读保护'}
                  </Badge>
                </div>
                <span className="ops-kpi-hint">
                  {en
                    ? `DM: ${gates?.im_real_send_ready ? 'Live' : 'Blocked'} · Comment: ${gates?.comment_real_send_ready ? 'Live' : 'Draft'}`
                    : `私信：${gates?.im_real_send_ready ? '已放行' : '已拦截'} · 评论：${gates?.comment_real_send_ready ? '已放行' : '仅草稿'}`}
                </span>
              </div>
            </div>

            {/* 2. 实时发送闸门与协议自检总览条 */}
            {gates && (
              <div className="ops-gates-strip">
                <div className="ops-gates-left">
                  <div className="ops-gates-title">
                    <span>
                      {en
                        ? '🛡️ Live Outbound Send Gates & Protocol Authorization'
                        : '🛡️ 实时发送闸门与协议自检总览'}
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
                      <strong>{en ? 'Real DM Send:' : '私信真实发送：'}</strong>
                      <span>
                        {gates.im_real_send_ready
                          ? en
                            ? 'Ready (All 5 Gates Open)'
                            : '已就绪（五道闸门全开）'
                          : en
                            ? 'Blocked'
                            : '已拦截'}
                      </span>
                    </span>

                    <span
                      className={
                        'ops-gate-chip ' +
                        (gates.comment_real_send_ready ? 'is-open' : 'is-locked')
                      }
                    >
                      <span>{gates.comment_real_send_ready ? '🟢' : '🛡️'}</span>
                      <strong>{en ? 'Real Comment Publish:' : '评论真实发布：'}</strong>
                      <span>
                        {gates.comment_real_send_ready
                          ? en
                            ? 'Ready'
                            : '已放行'
                          : en
                            ? 'Draft / Dry-Run Only'
                            : '仅草稿 / 演练'}
                      </span>
                    </span>

                    <span className="ops-gate-chip">
                      <span>🤖</span>
                      <span>
                        {en
                          ? `AI Auto-Reply: DM ${gates.im_auto_reply_enabled ? 'ON' : 'OFF'} · Comment ${gates.comment_ai_enabled ? 'ON' : 'OFF'}`
                          : `AI 自动回复：私信 ${gates.im_auto_reply_enabled ? '开启' : '关闭'} · 评论 ${gates.comment_ai_enabled ? '开启' : '关闭'}`}
                      </span>
                    </span>
                  </div>

                  {gates.im_blockers && gates.im_blockers.length > 0 ? (
                    <div className="ops-gate-blockers">
                      <span>{en ? 'Active DM blockers:' : '当前私信拦截项：'}</span>
                      {gates.im_blockers.map((b) => (
                        <span key={b} className="ops-blocker-tag">
                          {b}
                        </span>
                      ))}
                    </div>
                  ) : (
                    <div className="ops-gate-blockers">
                      <span style={{ color: 'var(--warn)' }}>
                        {en
                          ? '⚠ All DM gates unlocked (including im.allow_protocol_send=true). Watch for Douyin KICK risk on pure-protocol web sends.'
                          : '⚠ 五道私信发信闸门已全部放行（含 im.allow_protocol_send=true），请注意 Web 纯协议发信在部分会话存在 KICK 风险。'}
                      </span>
                    </div>
                  )}
                </div>

                <Link className="btn btn-sm btn-primary" to="/admin/settings?section=safety">
                  {en ? 'Adjust in Safety Controls →' : '前往系统设置调整闸门 →'}
                </Link>
              </div>
            )}

            {/* 3. 实时签名与 a_bogus 诊断卡片 */}
            {signing && (
              <Card
                title={
                  en
                    ? 'Real-Time Signing & a_bogus Diagnostics'
                    : '实时签名与 a_bogus 诊断'
                }
                subtitle={
                  en
                    ? `Live runtime detection of shipped protocol/bdms.js (v${signing.bdms_version}), web_sign, X-Bogus failover & pure-Python desktop signer`
                    : `实时检测本机 protocol/bdms.js（v${signing.bdms_version}）、web_sign 双签、X-Bogus 容灾与桌面端纯 Python 签名器`
                }
                actions={
                  <Button
                    size="sm"
                    kind="primary"
                    busy={probing}
                    onClick={() => void runProbe()}
                  >
                    {en ? '⚡ Run Live Signing Probe' : '⚡ 立即执行签名自检'}
                  </Button>
                }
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
                        en={en}
                      />
                    </div>
                    <div className="ops-sign-item-val">
                      <Mono>v{signing.bdms_version || 'unknown'}</Mono>{' '}
                      <span className="muted" style={{ fontSize: 12, fontWeight: 400 }}>
                        ({fmtSizeKb(signing.bdms_size_bytes)})
                      </span>
                    </div>
                    <div className="ops-sign-item-sub">
                      {en ? 'Node Bridge:' : 'Node 常驻桥：'}{' '}
                      <strong>
                        {signing.node_available
                          ? signing.bridge_ok
                            ? en
                              ? 'Available'
                              : '运行正常'
                            : en
                              ? 'Error'
                              : '未就绪'
                          : en
                            ? 'Node Missing'
                            : '未检测到 Node'}
                      </strong>
                      <br />
                      {signing.latency_ms != null ? (
                        <>
                          {en ? 'Measured:' : '本次实测：'}{' '}
                          <Mono>{signing.latency_ms} ms</Mono> ·{' '}
                          <Mono>{signing.sample_len}</Mono>{' '}
                          {en ? 'chars' : '字符'}
                        </>
                      ) : (
                        <span className="muted">
                          {en
                            ? 'Click "Run Live Signing Probe" to measure latency & sample length'
                            : '点击「立即执行签名自检」执行一次真实签名并测算耗时与长度'}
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
                        en={en}
                      />
                    </div>
                    <div className="ops-sign-item-val">
                      {signing.web_sign_ok
                        ? en
                          ? 'Reversed & In Production'
                          : '已逆向并接入生产'
                        : en
                          ? 'Unavailable'
                          : '探测异常'}
                    </div>
                    <div className="ops-sign-item-sub">
                      {en
                        ? 'Pure-Python web_sign integrated in douyin_client_v5, paired with POST X-MS-STUB & a_bogus double-signing.'
                        : '纯 Python web_sign 已接入 douyin_client_v5 生产链路，支持 POST 收藏 X-MS-STUB + a_bogus 先后双签。'}
                    </div>
                  </div>

                  {/* 3. X-Bogus 自动容灾 */}
                  <div className="ops-sign-item">
                    <div className="ops-sign-item-hd">
                      <span className="ops-sign-item-name">
                        {en ? 'X-Bogus Auto Failover' : 'X-Bogus 自动容灾'}
                      </span>
                      <StatusPill
                        status={signing.xbogus_ok ? 'ready' : 'degraded'}
                        en={en}
                      />
                    </div>
                    <div className="ops-sign-item-val">
                      {signing.xbogus_ok
                        ? en
                          ? 'Standby Ready'
                          : '自动回退就绪'
                        : en
                          ? 'Error'
                          : '探测异常'}
                    </div>
                    <div className="ops-sign-item-sub">
                      {en
                        ? 'Automatically engages if Node is unavailable or endpoints (e.g. likes list) return empty shells under bdms.'
                        : '当 Node 不可用或部分接口（如喜欢列表）遇到 bdms 空壳响应时，自动降级至纯 Python X-Bogus 保障采集可用。'}
                    </div>
                  </div>

                  {/* 4. 桌面端纯 Python a_bogus */}
                  <div className="ops-sign-item">
                    <div className="ops-sign-item-hd">
                      <span className="ops-sign-item-name">
                        {en ? 'Desktop Pure-Python a_bogus' : '桌面端纯 Python a_bogus'}
                      </span>
                      <StatusPill
                        status={signing.desktop_abogus_ok ? 'ready' : 'degraded'}
                        en={en}
                      />
                    </div>
                    <div className="ops-sign-item-val">
                      {signing.desktop_abogus_ok
                        ? en
                          ? 'Loaded (jumpbyte)'
                          : '已加载 (jumpbyte)'
                        : en
                          ? 'Missing'
                          : '未加载'}
                    </div>
                    <div className="ops-sign-item-sub">
                      {en
                        ? 'Zero-Node pure-Python implementation in console/abogus_desktop.py for desktop client protocol endpoints.'
                        : 'console/abogus_desktop.py 无 Node 依赖纯 Python 实现，专供桌面端协议签名通道使用。'}
                    </div>
                  </div>
                </div>

                {signing.error ? (
                  <div className="errbox" role="alert" style={{ marginTop: 10 }}>
                    <strong>{en ? 'Signing Bridge Note: ' : '签名桥提示：'}</strong>
                    {signing.error}
                  </div>
                ) : null}

                {/* 诚实平台边界与限制说明 */}
                <div className="ops-caveat-box">
                  <div className="ops-caveat-title">
                    {en
                      ? '⚠ Honest Runtime Boundaries & Platform Caveats'
                      : '⚠ 诚实边界与平台风控说明'}
                  </div>
                  <ul className="ops-caveat-list">
                    <li>
                      {en
                        ? 'Node.js Runtime Dependency: Web a_bogus executes the genuine black-box bdms.js VM inside a local Node bridge; without Node, requests fall back to X-Bogus.'
                        : 'Node.js 运行时依赖：Web 端 a_bogus 通过本机 Node 常驻桥执行原版黑盒 bdms.js；若本机缺少 Node，将自动降级为 X-Bogus。'}
                    </li>
                    <li>
                      {en
                        ? 'Passport / bd-ticket-guard & Captcha: High-sensitivity passport/login or degraded-cookie endpoints may still enforce bd-ticket-guard proofs or slider verification.'
                        : 'Passport 与风控验证：登录鉴权端点仍受 bd-ticket-guard 校验约束；Cookie 退化或高频请求时，个别详情接口仍可能触发滑块风控。'}
                    </li>
                    <li>
                      {en
                        ? 'Web IM Pure-Protocol KICK Risk: Direct protocol DM sending (im.allow_protocol_send) can trigger Douyin KICK disconnects on certain sessions; stranger first-message (/v2/conversation/create) is blocked upstream.'
                        : 'Web IM 纯协议 KICK 风险：开启 im.allow_protocol_send 进行纯协议发信时，部分会话存在触发抖音 KICK 掉线的风险；陌生人首信 (/v2/conversation/create) 受上游接口拦截。'}
                    </li>
                  </ul>
                </div>
              </Card>
            )}

            {/* 4. msToken 供应链 + IM WS 实时控制 */}
            <LiveCards onChanged={handleRefresh} />

            {/* 5. 实时能力矩阵（直接来自 GET /api/capability/live） */}
            <Card
              title={en ? 'Live Capability Matrix' : '实时能力矩阵'}
              subtitle={
                en
                  ? 'Live status evaluated against current runtime, signing bridge, and security gates — no hardcoded dev assumptions.'
                  : '基于当前运行态、签名桥与安全闸门实时评估，诚实区分已就绪、安全拦截、平台受限与待命状态。'
              }
              actions={
                <Badge tone="neutral">
                  {readyCount}/{totalCaps} {en ? 'Ready' : '就绪'}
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
                    <div className="ops-cap-grid">
                      {items.map((cap) => (
                        <div key={cap.id} className="ops-cap-card">
                          <div className="ops-cap-card-hd">
                            <span className="ops-cap-card-name">{cap.name}</span>
                            <StatusPill status={cap.status} en={en} />
                          </div>
                          <div className="ops-cap-card-summary">{cap.summary}</div>
                          {cap.caveat ? (
                            <div className="ops-cap-card-caveat">{cap.caveat}</div>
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
              title={en ? 'Live Channels & Endpoints' : '通道与端点实时状态'}
              subtitle={
                en
                  ? 'Aligned 100% with active production clients, authentication requirements, and live WS/gate readiness.'
                  : '与当前生产客户端代码、签名鉴权方式及实时闸门/WS 运行态 100% 对齐。'
              }
            >
              <Table<LiveChannelItem>
                rows={channels}
                rowKey={(r) => `${r.host}-${r.protocol}`}
                columns={[
                  {
                    key: 'host',
                    label: en ? 'Host' : '主机',
                    shrink: true,
                    render: (r) => <Mono>{r.host}</Mono>,
                  },
                  {
                    key: 'protocol',
                    label: en ? 'Protocol' : '协议',
                    shrink: true,
                    render: (r) => <Badge tone="info">{r.protocol}</Badge>,
                  },
                  {
                    key: 'role',
                    label: en ? 'Role' : '职责范围',
                    render: (r) => <span>{r.role}</span>,
                  },
                  {
                    key: 'auth',
                    label: en ? 'Auth & Signing' : '鉴权与签名',
                    render: (r) => <span className="muted">{r.auth}</span>,
                  },
                  {
                    key: 'status',
                    label: en ? 'Status' : '实时状态',
                    shrink: true,
                    render: (r) => <StatusPill status={r.status} en={en} />,
                  },
                  {
                    key: 'note',
                    label: en ? 'Notes' : '实时说明',
                    render: (r) => <span className="muted hint">{r.note}</span>,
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
