import { useEffect, useState } from 'react'
import { api, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { t , useLang } from '../i18n'
import {
  Async,
  Badge,
  Button,
  Card,
  ErrorBox,
  Field,
  Input,
  Page,
  Row,
  Stack,
  StatRow,
  Table,
  Toggle,
  ago,
  fmtNum,
} from '../components/ui'
import PageSettings from '../components/settings/PageSettings'
import { HelpTipPopover } from '../components/HelpTip'
import type { Tone } from '../components/ui'

// 后端 alerting.py rules_public() 的真实形状 (types.ts 里的 AlertRule 是旧假设)。
interface RuleDef {
  key: string
  label: string
  severity: string
  threshold: number
  window_s: number
  cooldown_s: number
  comparator: string
  unit: string
  metric: string
  custom?: boolean
}

interface RulesResp {
  rules?: RuleDef[]
  active?: boolean
  valid_metrics?: string[]
}

interface AlertItem {
  id?: string | number
  key?: string
  label?: string
  severity?: string
  metric?: string
  value?: number
  threshold?: number
  unit?: string
  room_id?: string
  ts?: number
  window_s?: number
  cooldown_s?: number
}

interface ScanResult {
  scanned?: number
  matched?: number
  sent?: number
  suppressed?: number
  errors?: number
  items?: AlertItem[]
  hint?: string
}

interface WebhookTestResult {
  ok?: boolean
  channel?: string
  status_code?: number
  latency_ms?: number
  fallback_used?: boolean
  detail?: string
}

interface PanelField {
  path?: string
  key?: string
  value?: unknown
  type?: string
  danger?: boolean
}
interface PanelCategory {
  key?: string
  label?: string
  fields?: PanelField[]
}

const SEV_TONE: Record<string, Tone> = {
  critical: 'bad',
  bad: 'bad',
  error: 'bad',
  warn: 'warn',
  info: 'info',
  ok: 'ok',
}
const CMP: Record<string, string> = {
  gt: '>',
  gte: '≥',
  lt: '<',
  pct_change: 'alert.rule.cmp_pct',
}
const SEV_LABEL: Record<string, string> = {
  critical: 'pageUi.alert.severity.critical',
  bad: 'pageUi.alert.severity.bad',
  error: 'pageUi.alert.severity.error',
  warn: 'pageUi.alert.severity.warn',
  info: 'pageUi.alert.severity.info',
  ok: 'pageUi.alert.severity.ok',
}

function sevLabel(s: unknown): string {
  const value = String(s ?? 'info')
  return SEV_LABEL[value] ? t(SEV_LABEL[value]) : value
}

function sevTone(s: unknown): Tone {
  return SEV_TONE[String(s ?? '').toLowerCase()] ?? 'neutral'
}

export default function Alerts() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const { activeAccountId: accountId } = useAccount()
  const scope = accountId ? { account_id: accountId } : undefined
  const [scanMin, setScanMin] = useState('5')
  const [roomIds, setRoomIds] = useState('')
  const [pending, setPending] = useState<Record<string, boolean>>({})
  const [optError, setOptError] = useState<unknown>(null)
  const [scanOk, setScanOk] = useState<string | null>(null)
  const [webhookUrl, setWebhookUrl] = useState('')
  const [webhookTitle, setWebhookTitle] = useState('')
  const [webhookContent, setWebhookContent] = useState('')

  const rulesQ = useQuery(() => api.get<RulesResp>('/api/alerts/rules'), [accountId], {
    intervalMs: 20000,
  })
  const statusQ = useQuery(
    () => api.get<{ sent?: number; suppressed?: number; errors?: number; webhook?: boolean; cooldown_keys?: number; recent?: AlertItem[] }>(
      '/api/alerts/status',
    ),
    [accountId],
    { intervalMs: 8000 },
  )
  const recentQ = useQuery(
    () => api.get<{ items?: AlertItem[] }>('/api/alerts/recent', { limit: 50 }),
    [accountId],
    { intervalMs: 8000 },
  )
  const panelQ = useQuery(
    () => api.get<{ revision?: number; categories?: PanelCategory[] }>('/api/settings/panel'),
    [],
    { intervalMs: 20000 },
  )

  const scan = useAction(() =>
    api.post<ScanResult>('/api/alerts/scan', undefined, {
      minutes: Math.max(1, Math.min(Number(scanMin) || 5, 240)),
      room_ids: roomIds.trim() || undefined,
      ...scope,
    }),
  )
  const syncDefaults = useAction(() => api.post<{ count?: number; rules?: RuleDef[] }>('/api/alerts/sync_defaults'))
  const saveRules = useAction((rules: RuleDef[]) => api.put<{ count?: number }>('/api/alerts/rules', { rules }))
  const patchSettings = useAction((patch: Record<string, unknown>) =>
    api.patch<{ applied?: number; rejected?: number; results?: { ok?: boolean; path?: string; error?: string }[] }>(
      '/api/settings',
      { patch },
    ),
  )
  const testWebhook = useAction(() =>
    api.post<WebhookTestResult>('/api/alerts/test-webhook', {
      url: webhookUrl.trim() || undefined,
      title: webhookTitle.trim() || undefined,
      content: webhookContent.trim() || undefined,
    }),
  )

  const rules = rulesQ.data?.rules ?? []
  const alertsCat = (panelQ.data?.categories ?? []).find((c) => c.key === 'alerts')
  const scanOnCycle = alertsCat?.fields?.find((f) => f.key === 'scan_on_cycle')
  const alertsEnabled = alertsCat?.fields?.find((f) => f.key === 'enabled')

  // 关闭 = 从生效规则集里移除 (后端 set_rules 只接受生效中的规则)。
  // 被移除的规则定义留在本地, 才能再次打开。
  const [known, setKnown] = useState<RuleDef[]>([])
  // 阈值/级别也可能被 sync_defaults 改掉, 所以整份规则都进签名。
  const rulesSig = JSON.stringify(rules)
  useEffect(() => {
    if (!rules.length) return
    setKnown((prev) => {
      const map = new Map(prev.map((r) => [r.key, r]))
      for (const r of rules) map.set(r.key, r)
      return Array.from(map.values())
    })
    // rules 每次渲染都是新数组, 只能靠序列化签名做依赖。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rulesSig])

  const liveKeys = new Set(rules.map((r) => r.key))
  const listed = known.filter((r) => liveKeys.has(r.key))
  const off = known.filter((r) => !liveKeys.has(r.key))

  async function toggleRule(rule: RuleDef, want: boolean) {
    setPending((p) => ({ ...p, [rule.key]: true }))
    setOptError(null)
    const next = want ? [...rules, rule] : rules.filter((r) => r.key !== rule.key)
    const r = await saveRules.run(next)
    setPending((p) => {
      const q = { ...p }
      delete q[rule.key]
      return q
    })
    if (!r) {
      // 失败时 UI 已经乐观改过, 这里不手工回滚, 而是直接用后端真值重画。
      rulesQ.reload()
      return
    }
    setKnown((prev) => (want ? [...prev.filter((x) => x.key !== rule.key), rule] : prev))
    rulesQ.reload()
    statusQ.reload()
  }

  async function toggleScanOnCycle(v: boolean) {
    setOptError(null)
    const r = await patchSettings.run({ 'alerts.scan_on_cycle': v })
    if (r && r.rejected) {
      setOptError(new Error((r.results ?? []).map((x) => x.error ?? x.path ?? t('alert.scan.unknown')).join('; ')))
      panelQ.reload()
      return
    }
    panelQ.reload()
  }

  const recentItems = recentQ.data?.items ?? []

  return (
    <Page
      title={t('alert.title')}
      desc={t('alert.desc')}
      actions={
        <div className="hstack" style={{ gap: 8 }}>
          <HelpTipPopover
            label={t('opsEx.alerts.helpBtn')}
            title={t('opsEx.alerts.helpTitle')}
            content={t('alert.explain.main')}
          />
          <PageSettings prefixes={['alerts.']} buttonKind="default" />
        </div>
      }
    >
      <Stack>
      <StatRow min={150}>
        <Tile label={t('alert.k.sent')} v={fmtNum(statusQ.data?.sent ?? 0)} hint={t('alert.k.sent_hint')} />
        <Tile label={t('alert.k.suppressed')} v={fmtNum(statusQ.data?.suppressed ?? 0)} hint={t('alert.k.suppressed_hint')} />
        <Tile label={t('alert.k.errors')} v={fmtNum(statusQ.data?.errors ?? 0)} hint={t('alert.k.errors_hint')} />
        <Tile
          label={t('alert.k.webhook')}
          v={statusQ.data?.webhook ? t('alert.webhook.set') : t('alert.webhook.unset')}
          hint={t('alert.webhook.hint')}
        />
      </StatRow>
      {statusQ.error && <ErrorBox error={statusQ.error} onRetry={statusQ.reload} />}

      <Card
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <span>{t('opsEx.alerts.whCardTitle')}</span>
            <Badge tone={statusQ.data?.webhook ? 'ok' : 'warn'}>
              {statusQ.data?.webhook ? t('opsEx.alerts.whSaved') : t('opsEx.alerts.whUnsaved')}
            </Badge>
            <HelpTipPopover
              size="sm"
              title={t('opsEx.alerts.whTipTitle')}
              content={t('opsEx.alerts.whTipContent')}
            />
          </span>
        }
        subtitle={t('opsEx.alerts.whSubtitle')}
        actions={
          <Button
            size="sm"
            kind="primary"
            busy={testWebhook.busy}
            onClick={() => void testWebhook.run().then(() => statusQ.reload())}
          >
            {t('opsEx.alerts.whSendBtn')}
          </Button>
        }
      >
        <Stack gap={10}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
            <Field label={t('opsEx.alerts.whUrlLabel')}>
              <Input
                value={webhookUrl}
                onChange={setWebhookUrl}
                placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."
              />
            </Field>
            <Field label={t('opsEx.alerts.whTitleLabel')}>
              <Input
                value={webhookTitle}
                onChange={setWebhookTitle}
                placeholder={t('opsEx.alerts.whTitlePh')}
              />
            </Field>
            <Field label={t('opsEx.alerts.whBodyLabel')}>
              <Input
                value={webhookContent}
                onChange={setWebhookContent}
                placeholder={t('opsEx.alerts.whBodyPh')}
              />
            </Field>
          </div>
          {testWebhook.error && <ErrorBox error={testWebhook.error} onClose={testWebhook.clear} />}
          {testWebhook.result && (
            <div
              style={{
                padding: '9px 12px',
                borderRadius: 9,
                border: `1px solid ${testWebhook.result.ok ? 'color-mix(in srgb, var(--ok, #10b981) 42%, var(--line))' : 'color-mix(in srgb, var(--bad, #ef4444) 42%, var(--line))'}`,
                background: testWebhook.result.ok
                  ? 'color-mix(in srgb, var(--ok, #10b981) 7%, var(--bg2))'
                  : 'color-mix(in srgb, var(--bad, #ef4444) 7%, var(--bg2))',
                display: 'flex',
                flexDirection: 'column',
                gap: 6,
                fontSize: 12,
              }}
            >
              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                <Badge tone={testWebhook.result.ok ? 'ok' : 'bad'}>
                  {testWebhook.result.ok ? t('opsEx.alerts.whOk') : t('opsEx.alerts.whFail')}
                </Badge>
                {testWebhook.result.channel && <Badge tone="info">{t('opsEx.alerts.whChannel', { ch: testWebhook.result.channel })}</Badge>}
                {typeof testWebhook.result.status_code === 'number' && (
                  <Badge tone={testWebhook.result.status_code >= 200 && testWebhook.result.status_code < 300 ? 'ok' : 'warn'}>
                    HTTP {testWebhook.result.status_code}
                  </Badge>
                )}
                {typeof testWebhook.result.latency_ms === 'number' && (
                  <Badge tone="neutral">{testWebhook.result.latency_ms} ms</Badge>
                )}
                {testWebhook.result.fallback_used && <Badge tone="warn">{t('opsEx.alerts.whFallback')}</Badge>}
              </div>
              {testWebhook.result.detail && (
                <div style={{ color: 'var(--fg2)', lineHeight: 1.45 }}>{testWebhook.result.detail}</div>
              )}
            </div>
          )}
        </Stack>
      </Card>

      <Card title={t('alert.scan.title')} subtitle={t('alert.scan.subtitle')}>
        <div className="hstack">
          <div style={{ flex: '0 1 180px', minWidth: 140 }}>
            <Field label={t('alert.scan.window')}>
              <Input value={scanMin} onChange={setScanMin} />
            </Field>
          </div>
          <div style={{ flex: '1 1 260px', minWidth: 200 }}>
            <Field label={t('alert.scan.rooms')}>
              <Input value={roomIds} onChange={setRoomIds} placeholder="123,456" />
            </Field>
          </div>
          <div className="hstack" style={{ marginTop: 22 }}>
            <Button
              size="sm"
              kind="primary"
              busy={scan.busy}
              onClick={() =>
                void scan.run().then((r) => {
                  if (r) {
                    setScanOk(
                      t('alert.scan.result', {
                        scanned: r.scanned ?? 0,
                        matched: r.matched ?? 0,
                        sent: r.sent ?? 0,
                        suppressed: r.suppressed ?? 0,
                        errors: r.errors ?? 0,
                      }),
                    )
                    recentQ.reload()
                    statusQ.reload()
                  }
                })
              }
            >
              {t('alert.scan.run')}
            </Button>
            <Button
              size="sm"
              busy={syncDefaults.busy}
              onClick={() => {
                if (
                  !window.confirm(
                    t('alert.scan.sync_confirm'),
                  )
                )
                  return
                void syncDefaults.run().then(() => rulesQ.reload())
              }}
            >
              {t('alert.scan.sync')}
            </Button>
          </div>
        </div>
        {scan.error && <ErrorBox error={scan.error} onRetry={scan.clear} />}
        {scan.result?.hint && <div className="muted">{scan.result.hint}</div>}
        {scanOk && <div className="muted">{scanOk}</div>}
        {syncDefaults.error && <ErrorBox error={syncDefaults.error} onRetry={syncDefaults.clear} />}
        {(scan.result?.items?.length ?? 0) > 0 && (
          <div className="muted">
            {t('alert.scan.hits', { items: (scan.result?.items ?? []).map((i) => i.label ?? i.key).join(', ') })}
          </div>
        )}
      </Card>

      <Card
        title={t('alert.cycle.title')}
        subtitle={t('alert.cycle.subtitle')}
        actions={patchSettings.busy ? <Badge tone="info">{t('alert.cycle.saving')}</Badge> : undefined}
      >
        {panelQ.error && <ErrorBox error={panelQ.error} onRetry={panelQ.reload} />}
        {optError ? <ErrorBox error={optError} /> : null}
        {alertsCat && (
          <Row gap={16}>
            <Toggle
              checked={scanOnCycle?.value === true}
              onChange={(v) => void toggleScanOnCycle(v)}
              disabled={patchSettings.busy || !scanOnCycle}
              label={t('alert.cycle.on_cycle')}
              hint={t('alert.cycle.on_cycle_hint')}
            />
            <Toggle
              checked={alertsEnabled?.value === true}
              onChange={(v) => void patchSettings.run({ 'alerts.enabled': v }).then(() => panelQ.reload())}
              disabled={patchSettings.busy || !alertsEnabled}
              label={t('alert.cycle.enabled')}
              hint={t('alert.cycle.enabled_hint')}
            />
          </Row>
        )}
        {patchSettings.error && <ErrorBox error={patchSettings.error} onRetry={patchSettings.clear} />}
        {!alertsCat && !panelQ.loading && <div className="muted">{t('alert.cycle.no_cat')}</div>}
      </Card>

      <Card
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <span>{t('alert.rule.title')}</span>
            <HelpTipPopover
              size="sm"
              title={t('opsEx.alerts.rulesHelpTitle')}
              items={[t('alert.rule.hint'), t('alert.rule.metric_hint')]}
            />
          </span>
        }
        subtitle={t('alert.rule.subtitle', { on: listed.length, off: off.length })}
        actions={<Button size="sm" kind="default" onClick={rulesQ.reload}>{t('common.refresh')}</Button>}
      >
        {rulesQ.error && <ErrorBox error={rulesQ.error} onRetry={rulesQ.reload} />}
        {saveRules.error && <ErrorBox error={saveRules.error} onRetry={saveRules.clear} />}
        {rulesQ.loading && !rules.length && <div className="state muted">{t('common.loading')}</div>}
        {!rulesQ.loading && !rules.length && !rulesQ.error && (
          <div className="state muted">{t('alert.rule.inactive')}</div>
        )}
        {(listed.length > 0 || off.length > 0) && (
          <Table<RuleDef>
            rows={[...listed, ...off]}
            rowKey={(r) => r.key}
            columns={[
              {
                key: 'label',
                label: t('alert.rule.col.rule'),
                render: (r) => (
                  <div>
                    <div className="clamp-1">
                      {r.label} {r.custom && <Badge tone="info">{t('alert.rule.custom')}</Badge>}
                    </div>
                    <div className="muted hint clamp-1" title={r.key}>
                      {r.key}
                    </div>
                  </div>
                ),
              },
              {
                key: 'severity',
                label: t('alert.rule.col.severity'),
                width: 84,
                shrink: true,
                render: (r) => <Badge tone={sevTone(r.severity)}>{sevLabel(r.severity)}</Badge>,
              },
              {
                key: 'metric',
                label: t('alert.rule.col.metric'),
                width: 150,
                shrink: true,
                render: (r) => <span className="mono clamp-1" title={r.metric}>{r.metric || '—'}</span>,
              },
              {
                key: 'threshold',
                label: t('alert.rule.col.threshold'),
                width: 110,
                shrink: true,
                num: true,
                render: (r) => (
                  <span className="num">
                    {CMP[r.comparator] === '>' || CMP[r.comparator] === '≥' || CMP[r.comparator] === '<'
                      ? CMP[r.comparator]
                      : t(CMP[r.comparator] ?? r.comparator)} {fmtNum(r.threshold)} {r.unit}
                  </span>
                ),
              },
              {
                key: 'window_s',
                label: t('alert.rule.col.window'),
                width: 82,
                shrink: true,
                num: true,
                render: (r) => <span className="num">{r.window_s}s</span>,
              },
              {
                key: 'cooldown_s',
                label: t('alert.rule.col.cooldown'),
                width: 82,
                shrink: true,
                num: true,
                render: (r) => <span className="num">{r.cooldown_s}s</span>,
              },
              {
                key: 'on',
                label: t('alert.rule.col.on'),
                width: 96,
                shrink: true,
                render: (r) => (
                  <Toggle
                    checked={liveKeys.has(r.key)}
                    onChange={(v) => void toggleRule(r, v)}
                    disabled={!!pending[r.key] || saveRules.busy}
                  />
                ),
              },
            ]}
          />
        )}
      </Card>

      <Card title={t('alert.recent.title')} subtitle={t('alert.recent.subtitle')}>
        <Async
          loading={recentQ.loading}
          error={recentQ.error}
          data={recentQ.data}
          onRetry={recentQ.reload}
          empty={recentItems.length === 0}
          emptyLabel={t('alert.recent.empty')}
        >
          {() => (
            <Table<AlertItem>
              rows={recentItems}
              rowKey={(r, i) => String(r.id ?? `${r.key}-${r.ts ?? i}`)}
              columns={[
                {
                  key: 'severity',
                  label: t('alert.rule.col.severity'),
                  width: 78,
                  shrink: true,
                  render: (r) => <Badge tone={sevTone(r.severity)}>{sevLabel(r.severity)}</Badge>,
                },
                {
                  key: 'label',
                  label: t('alert.recent.col.rule'),
                  render: (r) => <span className="clamp-1">{r.label ?? r.key ?? '—'}</span>,
                },
                {
                  key: 'room_id',
                  label: t('alert.recent.col.room'),
                  width: 130,
                  shrink: true,
                  render: (r) => <span className="muted clamp-1">{r.room_id ?? '—'}</span>,
                },
                {
                  key: 'value',
                  label: t('alert.recent.col.value'),
                  width: 140,
                  shrink: true,
                  num: true,
                  render: (r) => (
                    <span className="num">
                      {fmtNum(r.value ?? 0)}
                      {r.unit ?? ''} / {fmtNum(r.threshold ?? 0)}
                    </span>
                  ),
                },
                {
                  key: 'ts',
                  label: t('alert.recent.col.ts'),
                  width: 96,
                  shrink: true,
                  render: (r) => <span className="muted">{ago(r.ts)}</span>,
                },
              ]}
            />
          )}
        </Async>
      </Card>
      </Stack>
    </Page>
  )
}

function Tile(props: { label: string; v: string; hint?: string }) {
  return (
    <div className="tile">
      <div className="tile-lb">{props.label}</div>
      <div className="tile-v">{props.v}</div>
      {props.hint && <div className="muted hint">{props.hint}</div>}
    </div>
  )
}