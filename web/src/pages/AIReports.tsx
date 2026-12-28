import { useCallback, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { t , useLang } from '../i18n'
import PageSettings from '../components/settings/PageSettings'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from '../components/StepWizard'
import {
  Async,
  Badge,
  Button,
  Card,
  Cols,
  Confirm,
  CopyButton,
  ErrorBox,
  Field,
  Input,
  Page,
  Row,
  Select,
  Stack,
  StatRow,
  StatTile,
  Textarea,
  ago,
  fmtNum,
} from '../components/ui'
import ReportList from '../components/ReportList'
import ReportViewer from '../components/ReportViewer'
import ReportTaskForm from '../components/ReportTaskForm'
import type {
  AnalyzeResult,
  ReportDetail,
  ReportFormat,
  ReportRow,
  SchedulerStatus,
} from '../components/ReportApi'
import {
  ANALYZE_TASKS,
  REPORT_FORMATS,
  statLabel,
  assertOk,
  errorText,
  llmSummary,
  normalizeFormats,
  normalizeTasks,
  pickCreated,
  taskLabel,
  fmtLabel,
} from '../components/ReportApi'

interface TasksResp {
  tasks?: unknown[]
  output_formats?: string[]
  scheduler?: SchedulerStatus | null
}
interface StatsResp {
  stats?: Record<string, unknown>
  scheduler?: SchedulerStatus | null
}
interface LlmResp {
  chain?: unknown[]
  providers?: unknown[]
  stats?: { chain_length?: number; providers?: number }
}

const PAGE = 50
const AI_REPORTS_FLOW_KEY = 'insights.ai_reports'
type ReportStepId = 'mode' | 'config' | 'run' | 'review'
type ReportMode = 'preset' | 'custom'

export default function AIReports() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  const [lang] = useLang()
  const { activeAccountId: accountId } = useAccount()
  const [step, setStep] = useState<ReportStepId>('mode')
  const [reportMode, setReportMode] = useState<ReportMode>('preset')
  const [flowMode, setFlowMode] = useStepFlowMode(AI_REPORTS_FLOW_KEY, 'sequential')
  const [taskFilter, setTaskFilter] = useState('')
  const [formatFilter, setFormatFilter] = useState('')
  const [limit, setLimit] = useState(PAGE)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [delTarget, setDelTarget] = useState<ReportDetail | null>(null)
  const [flash, setFlash] = useState<string | null>(null)

  // ---- 自定义分析（自由 prompt）----
  const [cPrompt, setCPrompt] = useState('')
  const [cScope, setCScope] = useState('full')
  const [cMinutes, setCMinutes] = useState('1440')
  const [cRoom, setCRoom] = useState('')
  const [cText, setCText] = useState<string | null>(null)
  const [cMeta, setCMeta] = useState<
    { model?: string; elapsed_ms?: number; injection_flags?: string[] } | null
  >(null)

  const tasksQ = useQuery(() => api.get<TasksResp>('/api/ai/analyze/tasks'), [accountId])
  // LLM 就绪状态只能从 registry 的 chain_preview 拿 —— analyze/tasks 只返回字符串数组。
  const llmQ = useQuery(() => api.get<LlmResp>('/api/llm/providers'), [])
  const statsQ = useQuery(() => api.get<StatsResp>('/api/ai/stats'), [accountId], {
    intervalMs: 15000,
  })

  // 后端只有 task/limit 两个参数, format 过滤只能在前端做。
  const listQ = useQuery(
    () =>
      api
        .get<{ reports?: ReportRow[] }>('/api/ai/reports', {
          task: taskFilter || undefined,
          limit,
          account_id: accountId || undefined,
        })
        .then((r) => {
          assertOk(r, t('ai.msg.load_list'))
          return r
        }),
    [taskFilter, limit, accountId],
  )

  const detailQ = useQuery(
    () =>
      api
        .get<ReportDetail>(`/api/ai/reports/${encodeURIComponent(selectedId ?? '')}`)
        .then((r) => {
          assertOk(r, t('ai.msg.load_detail'))
          return r
        }),
    [selectedId, accountId],
    { enabled: !!selectedId },
  )

  const runCustom = useAction(async () => {
    const r = await api.post<{
      text?: string
      model?: string
      elapsed_ms?: number
      injection_flags?: string[]
      report_id?: string
    }>('/api/ai/analyze/custom', {
      prompt: cPrompt,
      scope: cScope,
      minutes: Number(cMinutes) || 1440,
      room_id: cRoom.trim() || undefined,
    })
    setCText(r.text || t('ai.custom.empty_result'))
    setCMeta({
      model: r.model,
      elapsed_ms: r.elapsed_ms,
      injection_flags: r.injection_flags,
    })
    return r
  })

  const del = useAction((id: string) =>
    api.del<{ ok?: boolean }>(`/api/ai/reports/${encodeURIComponent(id)}`).then((r) => {
      assertOk(r, t('ai.msg.delete'))
      return r
    }),
  )

  const allRows = useMemo(() => listQ.data?.reports ?? [], [listQ.data])
  const rows = useMemo(
    () => (formatFilter ? allRows.filter((r) => r.output_format === formatFilter) : allRows),
    [allRows, formatFilter],
  )

  const llm = useMemo(() => llmSummary(llmQ.data, llmQ.error), [llmQ.data, llmQ.error, lang])
  const taskItems = useMemo(
    () => normalizeTasks(tasksQ.data?.tasks, llm),
    [tasksQ.data, llm, lang],
  )
  const formats = useMemo(() => normalizeFormats(tasksQ.data?.output_formats), [tasksQ.data])
  const scheduler = tasksQ.data?.scheduler ?? statsQ.data?.scheduler ?? null

  // useQuery 每次渲染都返回新对象, 只把稳定的 reload 取出来, 免得回调每次重建。
  const reloadList = listQ.reload
  const reloadStats = statsQ.reload
  const reloadTasks = tasksQ.reload

  const refreshAll = useCallback(() => {
    reloadList()
    reloadStats()
    reloadTasks()
  }, [reloadList, reloadStats, reloadTasks])

  const onAnalyzed = useCallback(
    async (task: string, format: ReportFormat, res: AnalyzeResult) => {
      reloadList()
      reloadStats()
      const base = t('ai.flash.done', {
        task: taskLabel(task),
        cache: res.from_cache ? t('ai.flash.cached') : '',
        model: res.model || t('ai.unknown'),
      })
      setFlash(base)
      // 分析返回的 report_id 不带格式后缀, 落库的行 id 带后缀, 直接查详情会 404,
      // 所以自己再拉一次列表, 按 task+format 找到刚写入的那行。
      try {
        const r = await api.get<{ reports?: ReportRow[] }>('/api/ai/reports', {
          task,
          limit: 20,
        })
        assertOk(r, t('ai.msg.load_list'))
        const hit = pickCreated(r.reports ?? [], task, format)
        if (hit) {
          setSelectedId(hit.id)
          setStep('review')
        } else {
          setFlash(t('ai.flash.not_found', { base }))
        }
      } catch (e) {
        setFlash(t('ai.flash.locate_failed', { base, err: errorText(e) }))
      }
    },
    [reloadList, reloadStats],
  )

  const stats = statsQ.data?.stats ?? {}
  const statKeys = Object.keys(stats)
  const llmReady =
    llm.ready || (llmQ.data?.stats?.chain_length ?? llmQ.data?.chain?.length ?? 0) > 0
  const availableLlmCount =
    llm.usable || (llmQ.data?.stats?.chain_length ?? llmQ.data?.chain?.length ?? 0)

  const step1Done = llmReady
  const step2Done = reportMode === 'custom' ? Boolean(cPrompt.trim()) : true
  const step3Done = Boolean(cText || selectedId)
  const step4Done = Boolean(selectedId || cText)

  const wizardSteps = useMemo<WizardStepDef<ReportStepId>[]>(
    () => [
      {
        id: 'mode',
        title: t('opsEx.air.s1Title'),
        desc: llmReady
          ? reportMode === 'preset'
            ? t('opsEx.air.s1DescPreset', { n: availableLlmCount })
            : t('opsEx.air.s1DescCustom', { n: availableLlmCount })
          : t('opsEx.air.s1DescNeed'),
        done: step1Done,
        unlocked: true,
        badge: llmReady ? t('opsEx.air.s1BadgeOk', { n: availableLlmCount }) : t('opsEx.air.s1BadgeWait'),
      },
      {
        id: 'config',
        title: t('opsEx.air.s2Title'),
        desc:
          reportMode === 'custom'
            ? cPrompt.trim()
              ? t('opsEx.air.s2DescCustomOk', { scope: cScope, min: cMinutes || '1440' })
              : t('opsEx.air.s2DescCustomWait')
            : t('opsEx.air.s2DescPreset'),
        done: step2Done,
        unlocked: step1Done,
        lockReason: t('opsEx.air.s2Lock'),
        badge: reportMode === 'custom' ? (cPrompt.trim() ? t('opsEx.air.s2BadgeCfg') : t('opsEx.air.s2BadgePrompt')) : t('opsEx.air.s2BadgePreset'),
      },
      {
        id: 'run',
        title: t('opsEx.air.s3Title'),
        desc:
          cText || selectedId
            ? t('opsEx.air.s3DescDone')
            : reportMode === 'custom'
              ? t('opsEx.air.s3DescCustom')
              : t('opsEx.air.s3DescPreset'),
        done: step3Done,
        unlocked: step1Done && step2Done,
        lockReason: !step1Done ? t('opsEx.air.s3Lock1') : t('opsEx.air.s3Lock2'),
        badge: runCustom.busy ? t('opsEx.air.s3BadgeBusy') : step3Done ? t('opsEx.air.s3BadgeDone') : t('opsEx.air.s3BadgeWait'),
      },
      {
        id: 'review',
        title: t('opsEx.air.s4Title'),
        desc: t('opsEx.air.s4Desc', { n: allRows.length }),
        done: step4Done,
        unlocked: step1Done && step2Done && step3Done,
        lockReason: !step1Done
          ? t('opsEx.air.s4Lock1')
          : !step2Done
            ? t('opsEx.air.s4Lock2')
            : t('opsEx.air.s4Lock3'),
        badge: t('opsEx.air.s4Badge', { n: allRows.length }),
      },
    ],
    [
      llmReady,
      availableLlmCount,
      reportMode,
      step1Done,
      step2Done,
      step3Done,
      step4Done,
      cPrompt,
      cScope,
      cMinutes,
      cText,
      selectedId,
      runCustom.busy,
      allRows.length,
      lang,
    ],
  )

  const activeIdx = Math.max(0, wizardSteps.findIndex((s) => s.id === step))
  const activeStepDef = wizardSteps[activeIdx]

  const stageSubtitles: Record<ReportStepId, string> = {
    mode: t('opsEx.air.subMode'),
    config: reportMode === 'custom' ? t('opsEx.air.subCfgCustom') : t('opsEx.air.subCfgPreset'),
    run: reportMode === 'custom' ? t('opsEx.air.subRunCustom') : t('opsEx.air.subRunPreset'),
    review: t('opsEx.air.subReview'),
  }

  const pendingHint =
    step === 'mode'
      ? t('opsEx.air.pend1')
      : step === 'config'
        ? t('opsEx.air.pend2')
        : step === 'run'
          ? reportMode === 'custom' ? t('opsEx.air.pend3Custom') : t('opsEx.air.pend3Preset')
          : t('opsEx.air.pend4')

  const readyHint =
    step === 'mode'
      ? t('opsEx.air.ready1', { n: availableLlmCount })
      : step === 'config'
        ? t('opsEx.air.ready2')
        : step === 'run'
          ? t('opsEx.air.ready3')
          : t('opsEx.air.ready4')

  const scopeLabels: Record<string, string> = {
    full: t('ai.scope.full'),
    live: t('ai.scope.live'),
    works: t('ai.scope.works'),
    users: t('ai.scope.users'),
    im: t('ai.scope.im'),
    alerts: t('ai.scope.alerts'),
  }

  const showPresetForm = reportMode === 'preset' && (step === 'config' || step === 'run')

  return (
    <Page
      title={t('ai.title')}
      desc={t('ai.desc')}
      actions={
        // R2: 定时分析 (ai.schedule_*) 决定报告的自动产出节奏
        <PageSettings prefixes={['ai.schedule']} />
      }
    >
      <Stack>
        {/* 统一 4 步 AI 报告向导条（支持 🔒 顺序操作 / 🎛️ 自定义操作） */}
        <StepWizardBar
          title={t('opsEx.air.wizTitle')}
          steps={wizardSteps}
          activeId={step}
          onChange={setStep}
          flowKey={AI_REPORTS_FLOW_KEY}
          mode={flowMode}
          onModeChange={setFlowMode}
          allowFreeMode
          extra={
            <Button size="sm" kind="ghost" onClick={refreshAll}>
              {t('ai.btn.refresh')}
            </Button>
          }
        />

        <StepStageBanner
          stepNumber={activeIdx + 1}
          title={activeStepDef.title}
          subtitle={stageSubtitles[step]}
          actions={
            step !== 'review' && allRows.length > 0 && (flowMode === 'custom' || (step1Done && step2Done && step3Done)) ? (
              <Button size="sm" kind="ghost" onClick={() => setStep('review')}>
                {t('opsEx.air.jumpHistory', { n: allRows.length })}
              </Button>
            ) : null
          }
        />

        {flash ? (
          <div className="hstack" style={{ justifyContent: 'space-between' }}>
            <span className="muted">{flash}</span>
            <Button size="sm" kind="ghost" onClick={() => setFlash(null)}>
              {t('ai.got_it')}
            </Button>
          </div>
        ) : null}

        {/* ==================== 第 1 步：校验模型就绪与选择分析方式 ==================== */}
        {step === 'mode' && (
          <div className="wiz-panel-stage">
            <Card
              title={t('opsEx.air.card1Title')}
              subtitle={t('opsEx.air.card1Sub')}
              actions={
                <Row gap={8}>
                  <Badge tone={llmReady ? 'ok' : 'bad'}>
                    {llmReady
                      ? t('ai.trigger.llm_ok', { n: availableLlmCount })
                      : t('ai.trigger.llm_missing')}
                  </Badge>
                  <Button size="sm" kind="ghost" busy={llmQ.loading} onClick={llmQ.reload}>
                    {t('opsEx.air.recheckLlm')}
                  </Button>
                </Row>
              }
            >
              {!llmReady ? (
                <div className="errbox" role="alert">
                  <div className="errbox-hd">
                    <strong>{t('opsEx.air.noLlmTitle')}</strong>
                  </div>
                  <div style={{ marginTop: 4 }}>
                    {llm.reason || t('ai.custom.need_provider')}
                  </div>
                  <div className="hstack" style={{ marginTop: 10, gap: 10, flexWrap: 'wrap' }}>
                    <Link to="/plugins/ai.proxy.hub" className="btn btn-primary btn-sm">
                      {t('opsEx.air.goProxyHub')}
                    </Link>
                    <Link to="/admin/settings" className="btn btn-default btn-sm">
                      {t('opsEx.air.goSettings')}
                    </Link>
                  </div>
                  {allRows.length > 0 && (
                    <div className="muted hint" style={{ marginTop: 8 }}>
                      {t('opsEx.air.noLlmHistTip', { n: allRows.length })}
                    </div>
                  )}
                </div>
              ) : (
                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                  <span style={{ fontSize: 13 }}>
                    {t('opsEx.air.llmOkPre')}<strong>{availableLlmCount}</strong>{t('opsEx.air.llmOkPost')}
                  </span>
                  <Link to="/plugins/ai.proxy.hub" className="muted hint">
                    {t('opsEx.air.manageLlm')}
                  </Link>
                </div>
              )}
            </Card>

            <Card
              title={t('opsEx.air.card2Title')}
              subtitle={t('opsEx.air.card2Sub')}
            >
              <Cols n={2}>
                <button
                  type="button"
                  onClick={() => setReportMode('preset')}
                  style={{
                    textAlign: 'left',
                    padding: '14px 16px',
                    borderRadius: 10,
                    border: reportMode === 'preset' ? '2px solid var(--accent)' : '1px solid var(--line)',
                    background: reportMode === 'preset' ? 'color-mix(in srgb, var(--accent) 8%, var(--bg2))' : 'var(--bg2)',
                    color: 'var(--fg)',
                    cursor: 'pointer',
                    font: 'inherit',
                  }}
                >
                  <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
                    <strong style={{ fontSize: 14 }}>{t('opsEx.air.presetTitle')}</strong>
                    <Badge tone={reportMode === 'preset' ? 'ok' : 'neutral'}>
                      {reportMode === 'preset' ? t('opsEx.air.selected') : t('opsEx.air.pick')}
                    </Badge>
                  </div>
                  <div className="muted hint" style={{ fontSize: 12.5, lineHeight: 1.5 }}>
                    {t('opsEx.air.presetDesc')}
                  </div>
                </button>

                <button
                  type="button"
                  onClick={() => setReportMode('custom')}
                  style={{
                    textAlign: 'left',
                    padding: '14px 16px',
                    borderRadius: 10,
                    border: reportMode === 'custom' ? '2px solid var(--accent)' : '1px solid var(--line)',
                    background: reportMode === 'custom' ? 'color-mix(in srgb, var(--accent) 8%, var(--bg2))' : 'var(--bg2)',
                    color: 'var(--fg)',
                    cursor: 'pointer',
                    font: 'inherit',
                  }}
                >
                  <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
                    <strong style={{ fontSize: 14 }}>{t('opsEx.air.customTitle')}</strong>
                    <Badge tone={reportMode === 'custom' ? 'ok' : 'neutral'}>
                      {reportMode === 'custom' ? t('opsEx.air.selected') : t('opsEx.air.pick')}
                    </Badge>
                  </div>
                  <div className="muted hint" style={{ fontSize: 12.5, lineHeight: 1.5 }}>
                    {t('opsEx.air.customDesc')}
                  </div>
                </button>
              </Cols>
            </Card>

            <Async loading={statsQ.loading} error={statsQ.error} data={statsQ.data} onRetry={statsQ.reload}>
              {() => (
                <StatRow>
                  <StatTile
                    label={t('ai.stat.loaded')}
                    value={fmtNum(allRows.length)}
                    hint={
                      allRows.length >= limit
                        ? t('ai.stat.limit_hit', { limit })
                        : t('ai.stat.limit_all', { limit })
                    }
                  />
                  {statKeys.map((k) => (
                    <StatTile
                      key={k}
                      label={statLabel(k)}
                      value={
                        typeof stats[k] === 'number'
                          ? fmtNum(stats[k])
                          : String(stats[k] ?? '—')
                      }
                    />
                  ))}
                  <StatTile
                    label={t('ai.stat.scheduled')}
                    value={
                      scheduler?.config?.enabled ? t('ai.on') : t('ai.off')
                    }
                    hint={
                      scheduler
                        ? t('ai.stat.sched_hint', {
                            state: scheduler.running
                              ? t('ai.stat.sched_running')
                              : t('ai.stat.sched_stopped'),
                            runs: scheduler.runs ?? 0,
                          })
                        : t('ai.stat.sched_none')
                    }
                  />
                  <StatTile
                    label={t('ai.stat.llm_models')}
                    value={llmReady ? fmtNum(availableLlmCount) : '0'}
                    hint={llmReady ? t('ai.stat.llm_hint') : (llm.reason ?? '')}
                  />
                </StatRow>
              )}
            </Async>
          </div>
        )}

        {/* ==================== 第 2 步 / 第 3 步前置提示条 ==================== */}
        {step === 'config' && !llmReady && (
          <div className="wiz-custom-banner">
            <span>
              {t('opsEx.air.warnNoLlm')}
            </span>
            <Button size="sm" kind="ghost" onClick={() => setStep('mode')}>
              {t('opsEx.air.goStep1')}
            </Button>
          </div>
        )}

        {step === 'run' && (!llmReady || (reportMode === 'custom' && !cPrompt.trim())) && (
          <div className="wiz-custom-banner">
            <span>
              {t('opsEx.air.warnPrecond')}
              {!llmReady ? t('opsEx.air.warnMiss1') : ''}
              {reportMode === 'custom' && !cPrompt.trim() ? t('opsEx.air.warnMiss2') : ''}
            </span>
            <Row gap={8}>
              {!llmReady && (
                <Button size="sm" kind="ghost" onClick={() => setStep('mode')}>
                  {t('opsEx.air.backStep1')}
                </Button>
              )}
              {reportMode === 'custom' && !cPrompt.trim() && (
                <Button size="sm" kind="ghost" onClick={() => setStep('config')}>
                  {t('opsEx.air.backStep2')}
                </Button>
              )}
            </Row>
          </div>
        )}

        {/* ==================== 第 2 步（自由提问模式）：配置数据范围与 Prompt ==================== */}
        {step === 'config' && reportMode === 'custom' && (
          <div className="wiz-panel-stage">
            <Card
              title={t('ai.custom.title')}
              subtitle={t('ai.custom.subtitle')}
              actions={
                <Button size="sm" kind="ghost" onClick={() => setReportMode('preset')}>
                  {t('opsEx.air.switchPreset')}
                </Button>
              }
            >
              {/* 说明 + prompt 输入 + 范围参数 + 快捷 prompt 全部走同一套 hstack/栅格节奏 */}
              <div className="form-grid">
                <div className="full">
                  <div className="muted hint">
                    {t('ai.custom.help_1')}
                    <br />
                    {t('ai.custom.help_2')}
                  </div>
                </div>

                <div className="full">
                  <Field label={t('ai.custom.prompt_label')} hint={t('ai.custom.prompt_hint')}>
                    <Textarea
                      value={cPrompt}
                      onChange={setCPrompt}
                      rows={4}
                      placeholder={t('ai.custom.prompt_ph')}
                    />
                  </Field>
                </div>

                <Field label={t('ai.custom.scope_label')}>
                  <Select
                    value={cScope}
                    onChange={setCScope}
                    options={[
                      { value: 'full', label: t('ai.scope.full') },
                      { value: 'live', label: t('ai.scope.live') },
                      { value: 'works', label: t('ai.scope.works') },
                      { value: 'users', label: t('ai.scope.users') },
                      { value: 'im', label: t('ai.scope.im') },
                      { value: 'alerts', label: t('ai.scope.alerts') },
                    ]}
                  />
                </Field>
                <Field label={t('ai.custom.minutes_label')}>
                  <Input value={cMinutes} onChange={setCMinutes} placeholder="1440" />
                </Field>
                <Field label={t('ai.custom.room_label')}>
                  <Input
                    value={cRoom}
                    onChange={setCRoom}
                    placeholder={t('ai.custom.room_ph')}
                  />
                </Field>

                {/* 快捷 prompt —— 降低上手门槛 */}
                <div className="full">
                  <div className="hstack">
                    {(
                      [
                        ['ai.quick.price', t('ai.quick.price')],
                        ['ai.quick.active', t('ai.quick.active')],
                        ['ai.quick.topic', t('ai.quick.topic')],
                        ['ai.quick.rate', t('ai.quick.rate')],
                      ] as const
                    ).map(([key, text]) => (
                      <Button
                        key={key}
                        size="sm"
                        kind="ghost"
                        onClick={() => setCPrompt(text)}
                      >
                        {t(key)}
                      </Button>
                    ))}
                  </div>
                </div>
              </div>
            </Card>
          </div>
        )}

        {/* ==================== 第 3 步（自由提问模式）：执行 AI 生成报告 ==================== */}
        {step === 'run' && reportMode === 'custom' && (
          <div className="wiz-panel-stage">
            <Card
              title={t('ai.custom.title')}
              subtitle={t('opsEx.air.customRunSub')}
              actions={
                <Row gap={8}>
                  <Button
                    size="sm"
                    kind="primary"
                    busy={runCustom.busy}
                    disabled={!llmReady || !cPrompt.trim()}
                    title={
                      !llmReady
                        ? t('ai.custom.need_provider')
                        : !cPrompt.trim()
                          ? t('opsEx.air.needPromptTip')
                          : t('ai.custom.run')
                    }
                    onClick={() => {
                      runCustom.clear()
                      setCText(null)
                      setCMeta(null)
                      void runCustom.run()
                    }}
                  >
                    {t('ai.custom.run')}
                  </Button>
                  {!llmReady ? (
                    <span className="muted hint">{t('ai.custom.need_provider')}</span>
                  ) : null}
                  {cText ? <CopyButton text={cText} label={t('ai.custom.copy')} /> : null}
                </Row>
              }
            >
              <Stack gap={12}>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('ai.custom.scope_label')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{scopeLabels[cScope] ?? cScope}</div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('ai.custom.minutes_label')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{t('opsEx.air.minutesVal', { m: Number(cMinutes) || 1440 })}</div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('ai.custom.room_label')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{cRoom.trim() || t('opsEx.air.allRooms')}</div>
                  </div>
                </div>

                <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                  <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 4 }}>
                    <span className="muted hint" style={{ fontSize: 12 }}>{t('ai.custom.prompt_label')}</span>
                    <Button size="sm" kind="ghost" onClick={() => setStep('config')}>
                      {t('opsEx.air.editPromptBtn')}
                    </Button>
                  </div>
                  <div style={{ fontSize: 13, whiteSpace: 'pre-wrap', color: cPrompt.trim() ? 'var(--fg)' : 'var(--fg3)' }}>
                    {cPrompt.trim() || t('opsEx.air.noPromptYet')}
                  </div>
                </div>

                {runCustom.error ? <ErrorBox error={runCustom.error} onRetry={() => void runCustom.run()} /> : null}

                {cMeta ? (
                  <div className="hstack">
                    {cMeta.model ? <Badge tone="neutral">{cMeta.model}</Badge> : null}
                    {cMeta.elapsed_ms ? (
                      <Badge tone="neutral">{(cMeta.elapsed_ms / 1000).toFixed(1)}s</Badge>
                    ) : null}
                    {cMeta.injection_flags?.length ? (
                      <Badge tone="warn">
                        {t('ai.custom.injection', { n: cMeta.injection_flags.length })}
                      </Badge>
                    ) : null}
                  </div>
                ) : null}

                {cText ? (
                  <div
                    className="scroll"
                    style={{
                      whiteSpace: 'pre-wrap',
                      lineHeight: 1.75,
                      fontSize: 13,
                      border: '1px solid var(--line)',
                      borderRadius: 8,
                      padding: 12,
                      maxHeight: 640,
                    }}
                  >
                    {cText}
                  </div>
                ) : null}
              </Stack>
            </Card>
          </div>
        )}

        {/* ==================== 预设任务表单（跨第 2 步配置与第 3 步执行保持同一实例，避免丢失状态） ==================== */}
        <div style={{ display: showPresetForm ? undefined : 'none' }} className="wiz-panel-stage">
          {step === 'config' && reportMode === 'preset' && (
            <div className="simple-guide-box">
              <div className="simple-guide-text">
                <span className="simple-guide-icon">🛠️</span>
                <span>
                  <strong className="simple-guide-title">{t('opsEx.air.presetCfgLead')}</strong>
                  {t('opsEx.air.presetCfgBody')}
                </span>
              </div>
              <div className="simple-guide-action">
                <Button size="sm" kind="ghost" onClick={() => setReportMode('custom')}>
                  {t('opsEx.air.switchCustom')}
                </Button>
              </div>
            </div>
          )}

          {step === 'run' && reportMode === 'preset' && (
            <div className="simple-guide-box">
              <div className="simple-guide-text">
                <span className="simple-guide-icon">🚀</span>
                <span>
                  <strong className="simple-guide-title">{t('opsEx.air.presetRunLead')}</strong>
                  {t('opsEx.air.presetRunBody')}
                </span>
              </div>
              <div className="simple-guide-action">
                {selectedId && (
                  <Button size="sm" kind="primary" onClick={() => setStep('review')}>
                    {t('opsEx.air.viewNewReport')}
                  </Button>
                )}
              </div>
            </div>
          )}

          <Card
            title={t('ai.trigger.title')}
            subtitle={t('ai.trigger.subtitle')}
            actions={
              <div className="hstack">
                <Badge tone={llm.ready ? 'ok' : 'bad'}>
                  {llm.ready
                    ? t('ai.trigger.llm_ok', { n: llm.usable })
                    : t('ai.trigger.llm_missing')}
                </Badge>
                <Button size="sm" kind="ghost" onClick={refreshAll}>
                  {t('ai.btn.refresh')}
                </Button>
              </div>
            }
          >
            <ReportTaskForm
              tasks={taskItems}
              formats={formats}
              tasksError={tasksQ.error}
              tasksLoading={tasksQ.loading}
              onTasksRetry={tasksQ.reload}
              llm={llm}
              scheduler={scheduler}
              schedulerLoaded={!tasksQ.loading && !tasksQ.error}
              onSchedulerChange={refreshAll}
              activeAccountId={accountId}
              onDone={onAnalyzed}
            />
          </Card>
        </div>

        {/* ==================== 第 4 步：审阅报告与定时计划 ==================== */}
        {step === 'review' && (
          <div className="wiz-panel-stage">
            {!llmReady && (
              <div className="wiz-custom-banner">
                <span>
                  {t('opsEx.air.reviewNoLlm')}
                </span>
                <Button size="sm" kind="ghost" onClick={() => setStep('mode')}>
                  {t('opsEx.air.goStep1')}
                </Button>
              </div>
            )}

            {/* 定时计划状态速览条 */}
            <div className="simple-kpi-strip">
              <div className="simple-kpi-items">
                <span className="simple-kpi-item">
                  {t('opsEx.air.histCountLabel')}<strong>{fmtNum(allRows.length)}</strong>
                </span>
                <span className="simple-kpi-item">
                  {t('ai.stat.scheduled')}
                  <strong>{scheduler?.config?.enabled ? t('ai.on') : t('ai.off')}</strong>
                </span>
                <span className="simple-kpi-item">
                  {t('opsEx.air.schedStateLabel')}
                  <strong>
                    {scheduler
                      ? t('ai.stat.sched_hint', {
                          state: scheduler.running
                            ? t('ai.stat.sched_running')
                            : t('ai.stat.sched_stopped'),
                          runs: scheduler.runs ?? 0,
                        })
                      : t('ai.stat.sched_none')}
                  </strong>
                </span>
              </div>
              <Row gap={8}>
                <Button
                  size="sm"
                  kind="ghost"
                  onClick={() => {
                    setReportMode('preset')
                    setStep('run')
                  }}
                >
                  {t('opsEx.air.adjustSchedBtn')}
                </Button>
                <Button size="sm" kind="ghost" onClick={refreshAll}>
                  {t('ai.btn.refresh')}
                </Button>
              </Row>
            </div>

            {cText && (
              <Card
                title={t('opsEx.air.customResultTitle', { title: t('ai.custom.title') })}
                subtitle={cPrompt.trim() ? t('opsEx.air.promptPrefix', { q: `${cPrompt.trim().slice(0, 80)}${cPrompt.trim().length > 80 ? '…' : ''}` }) : undefined}
                actions={
                  <Row gap={8}>
                    <CopyButton text={cText} label={t('ai.custom.copy')} />
                    <Button
                      size="sm"
                      kind="ghost"
                      onClick={() => {
                        setReportMode('custom')
                        setStep('config')
                      }}
                    >
                      {t('opsEx.air.continueCustom')}
                    </Button>
                  </Row>
                }
              >
                {cMeta ? (
                  <div className="hstack" style={{ marginBottom: 8 }}>
                    {cMeta.model ? <Badge tone="neutral">{cMeta.model}</Badge> : null}
                    {cMeta.elapsed_ms ? (
                      <Badge tone="neutral">{(cMeta.elapsed_ms / 1000).toFixed(1)}s</Badge>
                    ) : null}
                    {cMeta.injection_flags?.length ? (
                      <Badge tone="warn">
                        {t('ai.custom.injection', { n: cMeta.injection_flags.length })}
                      </Badge>
                    ) : null}
                  </div>
                ) : null}
                <div
                  className="scroll"
                  style={{
                    whiteSpace: 'pre-wrap',
                    lineHeight: 1.75,
                    fontSize: 13,
                    border: '1px solid var(--line)',
                    borderRadius: 8,
                    padding: 12,
                    maxHeight: 420,
                  }}
                >
                  {cText}
                </div>
              </Card>
            )}

            {/* 历史报告列表与正文审阅并排 */}
            <Cols n={2}>
              <ReportList
                rows={rows}
                loading={listQ.loading}
                error={listQ.error}
                onRetry={listQ.reload}
                selectedId={selectedId}
                onSelect={(r) => setSelectedId(r.id)}
                taskOptions={ANALYZE_TASKS.map((tk) => ({ value: tk, label: taskLabel(tk) }))}
                formatOptions={REPORT_FORMATS.map((f) => ({
                  value: f,
                  label: fmtLabel(f),
                }))}
                taskFilter={taskFilter}
                onTaskFilter={setTaskFilter}
                formatFilter={formatFilter}
                onFormatFilter={setFormatFilter}
                limit={limit}
                onLimit={setLimit}
                mayHaveMore={allRows.length >= limit}
              />

              <ReportViewer
                // 换报告时重挂载: useQuery 取新详情期间不会把上一份内容留在屏幕上, tab 也回到正文。
                key={selectedId ?? 'none'}
                detail={detailQ.data}
                loading={detailQ.loading}
                error={detailQ.error}
                onRetry={detailQ.reload}
                onDelete={setDelTarget}
              />
            </Cols>
          </div>
        )}

        {llmQ.error ? <ErrorBox error={llmQ.error} onRetry={llmQ.reload} /> : null}
        {tasksQ.error ? <ErrorBox error={tasksQ.error} onRetry={tasksQ.reload} /> : null}
        {del.error ? <ErrorBox error={del.error} onRetry={del.clear} /> : null}

        {/* 底部向导推进条 */}
        <StepWizardFooter
          steps={wizardSteps}
          activeId={step}
          onChange={setStep}
          flowKey={AI_REPORTS_FLOW_KEY}
          mode={flowMode}
          pendingHint={pendingHint}
          readyHint={readyHint}
          finishAction={
            <Button size="sm" kind="primary" onClick={() => setStep('mode')}>
              {t('opsEx.air.newRunBtn')}
            </Button>
          }
        />

        <Confirm
          open={!!delTarget}
          title={t('ai.confirm.delete_title')}
          danger
          confirmLabel={t('ai.btn.delete')}
          busy={del.busy}
          body={
            <div>
              {t('ai.confirm.will_delete')}{' '}
              <code className="mono">{delTarget?.id}</code> (
              {taskLabel(delTarget?.task ?? '')} /{' '}
              {fmtLabel(delTarget?.output_format ?? '')}
              {t('ai.confirm.tail')}
              <div className="muted hint" style={{ marginTop: 4 }}>
                {t('ai.confirm.created_ago', { ago: ago(delTarget?.created_at) })}
              </div>
              {del.error ? (
                <div style={{ marginTop: 6, color: 'var(--bad)' }}>{errorText(del.error)}</div>
              ) : null}
            </div>
          }
          onCancel={() => setDelTarget(null)}
          onConfirm={() => {
            const id = delTarget?.id
            if (!id) return
            void del.run(id).then((r) => {
              setDelTarget(null)
              if (r) {
                if (selectedId === id) setSelectedId(null)
                listQ.reload()
                statsQ.reload()
              }
            })
          }}
        />
      </Stack>
    </Page>
  )
}