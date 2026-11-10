import { useCallback, useMemo, useState } from 'react'
import { api, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { t , useLang } from '../i18n'
import PageSettings from '../components/settings/PageSettings'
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

export default function AIReports() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const { activeAccountId: accountId } = useAccount()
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
        if (hit) setSelectedId(hit.id)
        else setFlash(t('ai.flash.not_found', { base }))
      } catch (e) {
        setFlash(t('ai.flash.locate_failed', { base, err: errorText(e) }))
      }
    },
    [reloadList, reloadStats],
  )

  const stats = statsQ.data?.stats ?? {}
  const statKeys = Object.keys(stats)
  const llmReady =
    (llmQ.data?.stats?.chain_length ?? llmQ.data?.chain?.length ?? 0) > 0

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
      {/* ==================== 自定义分析（自由 prompt） ==================== */}
      <Card
          title={t('ai.custom.title')}
          subtitle={t('ai.custom.subtitle')}
          actions={
            <Row gap={8}>
              <Button
                size="sm"
                kind="primary"
                busy={runCustom.busy}
                disabled={!llmReady}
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
                value={llm.ready ? fmtNum(llm.usable) : '0'}
                hint={llm.ready ? t('ai.stat.llm_hint') : (llm.reason ?? '')}
              />
            </StatRow>
          )}
        </Async>

      {flash ? (
        <div className="hstack" style={{ justifyContent: 'space-between' }}>
          <span className="muted">{flash}</span>
          <Button size="sm" kind="ghost" onClick={() => setFlash(null)}>
            {t('ai.got_it')}
          </Button>
        </div>
      ) : null}

      {/* 报告详情与自定义结果并排: 中等屏自动降为单列 (grid.equal-2 的断点行为) */}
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

        <Stack>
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

          <ReportViewer
            // 换报告时重挂载: useQuery 取新详情期间不会把上一份内容留在屏幕上, tab 也回到正文。
            key={selectedId ?? 'none'}
            detail={detailQ.data}
            loading={detailQ.loading}
            error={detailQ.error}
            onRetry={detailQ.reload}
            onDelete={setDelTarget}
          />
        </Stack>
      </Cols>

      {llmQ.error ? <ErrorBox error={llmQ.error} onRetry={llmQ.reload} /> : null}
      {tasksQ.error ? <ErrorBox error={tasksQ.error} onRetry={tasksQ.reload} /> : null}
      {del.error ? <ErrorBox error={del.error} onRetry={del.clear} /> : null}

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