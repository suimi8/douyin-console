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
  useLang()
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

  const llm = useMemo(() => llmSummary(llmQ.data, llmQ.error), [llmQ.data, llmQ.error])
  const taskItems = useMemo(
    () => normalizeTasks(tasksQ.data?.tasks, llm),
    [tasksQ.data, llm],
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
        title: '校验模型就绪与选择分析方式',
        desc: llmReady
          ? reportMode === 'preset'
            ? `模型已就绪 (${availableLlmCount}) · 已选预设带货分析任务`
            : `模型已就绪 (${availableLlmCount}) · 已选自由提问定制分析`
          : '请先配置并启用至少 1 个可用 AI 大模型提供商',
        done: step1Done,
        unlocked: true,
        badge: llmReady ? `${availableLlmCount} 个模型` : '未就绪',
      },
      {
        id: 'config',
        title: '配置数据范围与输出格式',
        desc:
          reportMode === 'custom'
            ? cPrompt.trim()
              ? `已填提问 · 范围 ${cScope} · 窗口 ${cMinutes || '1440'} 分钟`
              : '填写自由提问 Prompt、采集范围与时间窗口'
            : '选择预设带货分析任务、输出格式与数据时间窗口',
        done: step2Done,
        unlocked: step1Done,
        lockReason: '请先在第 1 步确认至少有 1 个可用的 AI 模型提供商',
        badge: reportMode === 'custom' ? (cPrompt.trim() ? '已配置' : '待填提问') : '预设任务',
      },
      {
        id: 'run',
        title: '执行 AI 生成报告',
        desc:
          cText || selectedId
            ? '已生成分析结果，可继续生成或进入第 4 步审阅'
            : reportMode === 'custom'
              ? '发起自由提问 AI 分析并实时预览生成内容'
              : '触发预设分析任务落库或配置定时自动分析计划',
        done: step3Done,
        unlocked: step1Done && step2Done,
        lockReason: !step1Done
          ? '请先完成第 1 步：校验模型就绪'
          : '请先完成第 2 步：填写分析提问 (Prompt)',
        badge: runCustom.busy ? '分析中…' : step3Done ? '已生成' : '待执行',
      },
      {
        id: 'review',
        title: '审阅报告与定时计划',
        desc: `查看报告正文、复制导出与管理历史报告 (${allRows.length} 份)`,
        done: step4Done,
        unlocked: step1Done && step2Done && step3Done,
        lockReason: !step1Done
          ? '请先完成第 1 步模型校验（或切换「自定义操作」直接审阅历史报告）'
          : !step2Done
            ? '请先完成第 2 步数据范围与提问配置'
            : '请先在第 3 步执行 AI 分析（或切换「自定义操作」直接查看历史报告）',
        badge: `${allRows.length} 份报告`,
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
    ],
  )

  const activeIdx = Math.max(0, wizardSteps.findIndex((s) => s.id === step))
  const activeStepDef = wizardSteps[activeIdx]

  const stageSubtitles: Record<ReportStepId, string> = {
    mode: '检查当前可用大模型提供商链路，并在「预设带货分析任务」与「自由提问定制分析」之间选择本次分析方式',
    config:
      reportMode === 'custom'
        ? '编写分析问题（或点选快捷模板），并指定上下文采集范围、时间窗口与可选房间号'
        : '选择预设带货分析任务、报告渲染格式（Markdown/HTML/纯文本）及采集窗口参数',
    run:
      reportMode === 'custom'
        ? '核对模型就绪态与提问参数后发起自定义分析调用，并在下方实时预览生成结果'
        : '核对预设任务配置并点击「开始分析」生成落库报告，同时可启停定时自动分析计划',
    review: '按任务与格式筛选历史报告、查阅报告全文与复制导出，或删除不需要的旧报告',
  }

  const pendingHint =
    step === 'mode'
      ? '请先在 AI 模型聚合中心或系统设置中配置并启用至少 1 个大模型提供商'
      : step === 'config'
        ? '请填写自由提问分析 Prompt（也可点击下方快捷提问一键填入）'
        : step === 'run'
          ? reportMode === 'custom'
            ? '请点击「开始分析」执行自由提问并生成结果'
            : '请点击「开始分析」触发预设任务生成报告'
          : '在下方报告列表点选任意报告即可查看全文与导出'

  const readyHint =
    step === 'mode'
      ? `模型链路已就绪（${availableLlmCount} 个可用），可进入第 2 步配置分析范围`
      : step === 'config'
        ? '数据范围与分析参数已配置完成，可进入第 3 步执行生成'
        : step === 'run'
          ? '报告结果已就绪，可进入第 4 步审阅详情、复制导出或管理定时计划'
          : '报告审阅就绪，可随时切换其他历史报告或返回发起新一轮分析'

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
          title="AI 报告分析与审阅向导"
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
                📄 直达历史报告 ({allRows.length})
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
              title="1. 模型链路就绪检查"
              subtitle="确认至少有 1 个可用的大模型提供商，方可发起 AI 生成报告"
              actions={
                <Row gap={8}>
                  <Badge tone={llmReady ? 'ok' : 'bad'}>
                    {llmReady
                      ? t('ai.trigger.llm_ok', { n: availableLlmCount })
                      : t('ai.trigger.llm_missing')}
                  </Badge>
                  <Button size="sm" kind="ghost" busy={llmQ.loading} onClick={llmQ.reload}>
                    重新检测模型
                  </Button>
                </Row>
              }
            >
              {!llmReady ? (
                <div className="errbox" role="alert">
                  <div className="errbox-hd">
                    <strong>当前未检测到可用大模型提供商</strong>
                  </div>
                  <div style={{ marginTop: 4 }}>
                    {llm.reason || t('ai.custom.need_provider')}
                  </div>
                  <div className="hstack" style={{ marginTop: 10, gap: 10, flexWrap: 'wrap' }}>
                    <Link to="/plugins/ai.proxy.hub" className="btn btn-primary btn-sm">
                      🤖 前往 AI 模型聚合中心 (/plugins/ai.proxy.hub)
                    </Link>
                    <Link to="/admin/settings" className="btn btn-default btn-sm">
                      ⚙️ 前往系统设置配置模型 (/admin/settings)
                    </Link>
                  </div>
                  {allRows.length > 0 && (
                    <div className="muted hint" style={{ marginTop: 8 }}>
                      提示：当前已有 {allRows.length} 份历史报告，您可切换上方「🎛️ 自定义操作」直接跳至第 4 步审阅或导出历史报告。
                    </div>
                  )}
                </div>
              ) : (
                <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                  <span style={{ fontSize: 13 }}>
                    ✅ 已检测到 <strong>{availableLlmCount}</strong> 个可用模型链路，可正常执行预设分析或自由提问定制分析。
                  </span>
                  <Link to="/plugins/ai.proxy.hub" className="muted hint">
                    管理模型提供商 →
                  </Link>
                </div>
              )}
            </Card>

            <Card
              title="2. 选择本次 AI 分析方式"
              subtitle="根据业务需要选择标准化预设带货分析，或使用自由提问进行定制化洞察"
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
                    <strong style={{ fontSize: 14 }}>📊 预设带货分析任务</strong>
                    <Badge tone={reportMode === 'preset' ? 'ok' : 'neutral'}>
                      {reportMode === 'preset' ? '当前已选' : '点选'}
                    </Badge>
                  </div>
                  <div className="muted hint" style={{ fontSize: 12.5, lineHeight: 1.5 }}>
                    覆盖综合/直播/作品/用户/私信/告警 6 类内置任务，支持 Markdown/HTML/纯文本多格式落库与定时自动分析计划。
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
                    <strong style={{ fontSize: 14 }}>✨ 自由提问定制分析</strong>
                    <Badge tone={reportMode === 'custom' ? 'ok' : 'neutral'}>
                      {reportMode === 'custom' ? '当前已选' : '点选'}
                    </Badge>
                  </div>
                  <div className="muted hint" style={{ fontSize: 12.5, lineHeight: 1.5 }}>
                    自由输入业务问题或选用快捷模板，按指定数据范围、时间窗口与直播间即时生成定制化分析结论。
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
              ⚠️ 当前尚未检测到可用大模型提供商，请先完成第 1 步模型配置后再执行分析。
            </span>
            <Button size="sm" kind="ghost" onClick={() => setStep('mode')}>
              ← 前往第 1 步校验模型
            </Button>
          </div>
        )}

        {step === 'run' && (!llmReady || (reportMode === 'custom' && !cPrompt.trim())) && (
          <div className="wiz-custom-banner">
            <span>
              ⚠️ 存在未就绪的前置条件：
              {!llmReady ? '【第 1 步 模型链路未就绪】' : ''}
              {reportMode === 'custom' && !cPrompt.trim() ? '【第 2 步 未填写分析提问 Prompt】' : ''}
            </span>
            <Row gap={8}>
              {!llmReady && (
                <Button size="sm" kind="ghost" onClick={() => setStep('mode')}>
                  ← 返回第 1 步
                </Button>
              )}
              {reportMode === 'custom' && !cPrompt.trim() && (
                <Button size="sm" kind="ghost" onClick={() => setStep('config')}>
                  ← 返回第 2 步填写提问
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
                  切换为预设带货分析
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
              subtitle="核对下方提问与采集参数后点击执行，结果将实时展示并同步保留至第 4 步审阅"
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
                          ? '请先在第 2 步填写分析提问'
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
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{Number(cMinutes) || 1440} 分钟</div>
                  </div>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                    <div className="muted hint" style={{ fontSize: 12 }}>{t('ai.custom.room_label')}</div>
                    <div style={{ fontWeight: 600, marginTop: 4 }}>{cRoom.trim() || '全部直播间'}</div>
                  </div>
                </div>

                <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)' }}>
                  <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 4 }}>
                    <span className="muted hint" style={{ fontSize: 12 }}>{t('ai.custom.prompt_label')}</span>
                    <Button size="sm" kind="ghost" onClick={() => setStep('config')}>
                      修改提问与范围
                    </Button>
                  </div>
                  <div style={{ fontSize: 13, whiteSpace: 'pre-wrap', color: cPrompt.trim() ? 'var(--fg)' : 'var(--fg3)' }}>
                    {cPrompt.trim() || '（尚未填写分析提问，请点击右上角「修改提问与范围」）'}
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
                  <strong className="simple-guide-title">预设带货分析配置：</strong>
                  在下方选定任务类型、报告渲染格式与时间窗口后，可点击底部「下一步」进入执行确认，也可直接点「开始分析」。
                </span>
              </div>
              <div className="simple-guide-action">
                <Button size="sm" kind="ghost" onClick={() => setReportMode('custom')}>
                  切换为自由提问定制
                </Button>
              </div>
            </div>
          )}

          {step === 'run' && reportMode === 'preset' && (
            <div className="simple-guide-box">
              <div className="simple-guide-text">
                <span className="simple-guide-icon">🚀</span>
                <span>
                  <strong className="simple-guide-title">执行预设分析与定时计划：</strong>
                  确认下方任务参数无误后点击「开始分析」，生成落库后将自动定位到最新报告并可进入第 4 步审阅。
                </span>
              </div>
              <div className="simple-guide-action">
                {selectedId && (
                  <Button size="sm" kind="primary" onClick={() => setStep('review')}>
                    查看刚生成的报告 →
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
                  💡 当前未配置可用 AI 模型，仍可正常浏览、复制、导出和清理历史报告；如需生成新报告请前往第 1 步配置模型。
                </span>
                <Button size="sm" kind="ghost" onClick={() => setStep('mode')}>
                  ← 前往第 1 步校验模型
                </Button>
              </div>
            )}

            {/* 定时计划状态速览条 */}
            <div className="simple-kpi-strip">
              <div className="simple-kpi-items">
                <span className="simple-kpi-item">
                  历史报告<strong>{fmtNum(allRows.length)}</strong>
                </span>
                <span className="simple-kpi-item">
                  {t('ai.stat.scheduled')}
                  <strong>{scheduler?.config?.enabled ? t('ai.on') : t('ai.off')}</strong>
                </span>
                <span className="simple-kpi-item">
                  调度状态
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
                  调整定时开关 / 触发预设任务
                </Button>
                <Button size="sm" kind="ghost" onClick={refreshAll}>
                  {t('ai.btn.refresh')}
                </Button>
              </Row>
            </div>

            {cText && (
              <Card
                title={`✨ 本次${t('ai.custom.title')}结果`}
                subtitle={cPrompt.trim() ? `提问：${cPrompt.trim().slice(0, 80)}${cPrompt.trim().length > 80 ? '…' : ''}` : undefined}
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
                      继续定制提问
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
              ➕ 发起新一轮 AI 分析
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