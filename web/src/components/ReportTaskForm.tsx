import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, useAction } from '../api'
import { t, useLang } from '../i18n'
import { useWaitSeconds } from '../lib/useWaitSeconds'
import {
  Badge,
  Button,
  ErrorBox,
  Field,
  Input,
  Row,
  Toggle,
  fmtTime,
} from './ui'
import type { CSSProperties } from 'react'
import { Markdown, PlainText, SafeHtml } from './Markdown'
import type {
  AnalyzeResult,
  LlmSummary,
  ReportFormat,
  SchedulerStatus,
  TaskItem,
} from './ReportApi'
import {
  assertOk,
  fmtDesc,
  fmtLabel,
  fmtMs,
  taskDesc,
  taskLabel,
} from './ReportApi'

const optBase: CSSProperties = {
  display: 'block',
  width: '100%',
  textAlign: 'left',
  padding: '6px 9px',
  marginBottom: 6,
  border: '1px solid var(--line)',
  borderRadius: 'var(--radius)',
  background: 'var(--bg2)',
  color: 'var(--fg)',
  font: 'inherit',
  cursor: 'pointer',
}
const optOn: CSSProperties = { ...optBase, borderColor: 'var(--accent)', background: 'var(--bg3)' }
const optOff: CSSProperties = { ...optBase, opacity: 0.5, cursor: 'not-allowed' }

// 预览样例只是演示"这份格式在前端长什么样", 固定文案不碰任何真实数据。
// 做成函数而非常量: t() 依赖当前语言, 常量在模块加载时就固化了。
const PREVIEW_MD = () =>
  [
    `# ${t('rt.pv.title')}`,
    '',
    `> ${t('rt.pv.generatedAt')}: ${t('rt.pv.sample')}`,
    '',
    `## ${t('rt.pv.conclusion')}`,
    '',
    `${t('rt.pv.recent')} **${t('rt.pv.h24')}** ${t('rt.pv.stable')}`,
    '',
    `| ${t('rt.pv.metric')} | ${t('rt.pv.value')} |`,
    '|---|---|',
    `| ${t('rt.pv.danmaku')} | 1,024 |`,
    '',
    `- ℹ️ **${t('rt.pv.onlineStable')}** — ${t('rt.pv.peak')} 312`,
    `- ⚠️ **${t('rt.pv.giftDown')}** — ${t('rt.pv.mom')} -12%`,
  ].join('\n')

const PREVIEW_HTML = () =>
  `<h1>${t('rt.pv.title')}</h1><h2>${t('rt.pv.conclusion')}</h2>` +
  `<p>${t('rt.pv.recent')} <strong>${t('rt.pv.h24')}</strong> ${t('rt.pv.stable')}</p>` +
  `<table><tr><th>${t('rt.pv.metric')}</th><th>${t('rt.pv.value')}</th></tr>` +
  `<tr><td>${t('rt.pv.danmaku')}</td><td>1,024</td></tr></table>`

const PREVIEW_TEXT = () =>
  [
    t('rt.pv.title'),
    '==================',
    '',
    `【${t('rt.pv.conclusion')}】`,
    `${t('rt.pv.recent')} ${t('rt.pv.h24')} ${t('rt.pv.stable')}`,
    '',
    `【${t('rt.pv.keyMetrics')}】`,
    `- ${t('rt.pv.danmaku')}: 1,024`,
  ].join('\n')

function Preview(props: { format: ReportFormat }) {
  return (
    <div style={{ border: '1px solid var(--line)', borderRadius: 'var(--radius)', padding: 10 }}>
      <div className="muted hint" style={{ marginBottom: 6 }}>
        {t('rt.previewPrefix')} · {fmtLabel(props.format)} · {fmtDesc(props.format)}
      </div>
      {props.format === 'html' ? (
        <SafeHtml html={PREVIEW_HTML()} />
      ) : props.format === 'text' ? (
        <PlainText text={PREVIEW_TEXT()} />
      ) : (
        <Markdown text={PREVIEW_MD()} />
      )}
    </div>
  )
}


export default function ReportTaskForm(props: {
  tasks: TaskItem[]
  formats: ReportFormat[]
  tasksError: unknown
  tasksLoading: boolean
  onTasksRetry: () => void
  llm: LlmSummary
  scheduler: SchedulerStatus | null
  schedulerLoaded: boolean
  onSchedulerChange: () => void
  activeAccountId: string
  /** 分析成功后回传 (请求的任务, 请求的格式, 后端结果)。 */
  onDone: (task: string, format: ReportFormat, res: AnalyzeResult) => void
}) {
  useLang()
  const usable = props.tasks.filter((t) => t.available)
  const [task, setTask] = useState('')
  const [format, setFormat] = useState<ReportFormat>('markdown')
  const [roomId, setRoomId] = useState('')
  const [accountId, setAccountId] = useState(props.activeAccountId)
  const [minutes, setMinutes] = useState('1440')
  const [title, setTitle] = useState('')
  const [useCache, setUseCache] = useState(true)

  useEffect(() => {
    setAccountId(props.activeAccountId)
  }, [props.activeAccountId])

  const picked = task && usable.some((t) => t.key === task) ? task : (usable[0]?.key ?? '')
  const blocked = picked === ''

  const analyze = useAction((body: Record<string, unknown>) =>
    api.post<AnalyzeResult>('/api/ai/analyze', body).then((r) => {
      assertOk(r, t('opsEx.rt.actAnalyze'))
      return r
    }),
  )
  const waited = useWaitSeconds(analyze.busy)

  const schedule = useAction((enabled: boolean) =>
    api.post<SchedulerStatus>('/api/ai/schedule', { enabled }).then((r) => {
      assertOk(r, t('opsEx.rt.actToggle'))
      return r
    }),
  )

  const schedEnabled = props.scheduler?.config?.enabled === true
  const canSubmit = !!picked && !analyze.busy && !schedule.busy

  return (
    <div>
      {/* 任务/格式是可点选的按钮组, 不是 input, 所以不用 Field (它是 label 包裹器)。 */}
      <div className="field">
        <span className="field-lb">{t('rt.task')}</span>
        {props.tasksLoading ? (
          <div className="muted">{t('rt.tasksLoading')}</div>
        ) : props.tasksError ? (
          <ErrorBox error={props.tasksError} onRetry={props.onTasksRetry} />
        ) : props.tasks.length === 0 ? (
          <div className="muted">{t('rt.noTasks')}</div>
        ) : (
          <div>
            {props.tasks.map((task) => (
              <button
                key={task.key}
                type="button"
                disabled={!task.available}
                style={task.key === picked ? optOn : task.available ? optBase : optOff}
                onClick={() => setTask(task.key)}
                title={task.available ? task.label : (task.reason ?? t('common.unavailable'))}
              >
                <Row gap={6}>
                  <Badge tone={task.available ? 'ok' : 'bad'}>{taskLabel(task.key)}</Badge>
                  <code className="mono">{task.key}</code>
                  <span className="muted hint" style={{ marginLeft: 'auto' }}>
                    {task.available ? t('common.available') : t('common.unavailable')}
                  </span>
                </Row>
                <div className="muted hint" style={{ marginTop: 3 }}>
                  {taskDesc(task.key) || task.desc}
                </div>
                {task.available ? null : (
                  <div style={{ color: 'var(--bad)', marginTop: 3 }}>{task.reason}</div>
                )}
              </button>
            ))}
          </div>
        )}
        <span className="muted hint">{t('rt.availHint')}</span>
      </div>

      {!props.llm.ready ? (
        <div className="errbox" role="alert" style={{ marginBottom: 10 }}>
          <div className="errbox-hd">
            <strong>{t('rt.noLlm')}</strong>
          </div>
          <div style={{ marginTop: 4 }}>{props.llm.reason}</div>
          <div style={{ marginTop: 6 }}>
            {t('rt.noLlmHint')} <Link to="/settings">{t('rt.settings')}</Link>{' '}
            {t('rt.noLlmHint2')}
          </div>
        </div>
      ) : null}

      <div className="field">
        <span className="field-lb">{t('rt.format')}</span>
        {/* 格式按钮 + 预览并排, 避免预览把下面的运行按钮顶得很远 */}
        <div className="hstack" style={{ alignItems: 'flex-start', flexWrap: 'nowrap' }}>
          <div style={{ flex: '0 0 auto', minWidth: 0 }}>
            <Row gap={6}>
              {props.formats.map((f) => (
                <button
                  key={f}
                  type="button"
                  style={f === format ? optOn : optBase}
                  onClick={() => setFormat(f)}
                  title={fmtDesc(f)}
                >
                  {fmtLabel(f) ?? f}
                </button>
              ))}
            </Row>
            <div className="muted hint" style={{ marginTop: 6 }}>
              {t('opsEx.rt.fmtHint')}
            </div>
          </div>
          <div style={{ flex: '1 1 320px', minWidth: 0 }}>
            <Preview format={format} />
          </div>
        </div>
      </div>

      <div className="form-grid">
        <Field label={t('pageUi.roomId')} hint={t('rt.roomHint')}>
          <Input value={roomId} onChange={setRoomId} placeholder={t('pageUi.roomId')} disabled={analyze.busy} />
        </Field>
        <Field label={t('pageUi.accountId')} hint={t('rt.acctHint')}>
          <Input
            value={accountId}
            onChange={setAccountId}
            placeholder={t('pageUi.accountId')}
            disabled={analyze.busy}
          />
        </Field>
        <Field label={t('rt.window')} hint={t('rt.windowHint')}>
          <Input value={minutes} onChange={setMinutes} placeholder="1440" disabled={analyze.busy} />
        </Field>
        <Field label={t('rt.title')} hint={t('rt.titleHint')}>
          <Input value={title} onChange={setTitle} placeholder={t('common.optional')} disabled={analyze.busy} />
        </Field>
      </div>

      <div className="hstack" style={{ alignItems: 'flex-start' }}>
        <div style={{ flex: '1 1 260px', minWidth: 0 }}>
          <Toggle
            checked={useCache}
            onChange={setUseCache}
            disabled={analyze.busy}
            label={t('rt.useCache')}
            hint={t('rt.useCacheHint')}
          />
        </div>
        <div className="hstack">
          <Button
            kind="primary"
            busy={analyze.busy}
            disabled={blocked || !canSubmit}
            onClick={() => {
              const mins = Math.max(1, Number(minutes) || 1440)
              void analyze
                .run({
                  task: picked,
                  output_format: format,
                  minutes: mins,
                  room_id: roomId.trim() || null,
                  account_id: accountId.trim() || null,
                  title: title.trim() || null,
                  use_cache: useCache,
                  // 落库开关保持后端默认 true: 分析完要在列表里看到它
                })
                .then((r) => {
                  if (r) props.onDone(picked, format, r)
                })
            }}
          >
            {analyze.busy ? t('opsEx.rt.analyzingWait', { s: waited }) : t('opsEx.rt.startAnalyze')}
          </Button>
          <Button
            size="sm"
            onClick={analyze.clear}
            disabled={!analyze.busy && !analyze.error}
          >
            {t('opsEx.rt.clearErr')}
          </Button>
        </div>
        {analyze.busy ? (
          <div className="muted hint" style={{ marginTop: 5, flex: '1 1 100%' }}>
            {t('opsEx.rt.runningHint')}
          </div>
        ) : null}
      </div>

      {analyze.error ? <ErrorBox error={analyze.error} onRetry={analyze.clear} /> : null}
      {analyze.result ? (
        <div className="muted hint" style={{ marginTop: 6 }}>
          {analyze.result.from_cache ? t('opsEx.rt.cacheHit') : t('opsEx.rt.newCall')} · {t('opsEx.rt.modelPrefix')}{' '}
          {analyze.result.model || t('opsEx.rt.unknown')} · {t('opsEx.rt.elapsedPrefix')} {fmtMs(analyze.result.elapsed_ms ?? null)} · {t('opsEx.rt.batchPrefix')}{' '}
          {analyze.result.report_id || t('opsEx.rt.notReturned')} {t('opsEx.rt.batchNote')}
        </div>
      ) : null}

      <hr style={{ margin: '14px 0 10px', border: 0, borderTop: '1px solid var(--line)' }} />

      <div className="muted" style={{ fontSize: 12.5, marginBottom: 4 }}>
        {t('opsEx.rt.schedTitle')}
        {!props.schedulerLoaded ? t('opsEx.rt.schedLoading') : ''}
        {props.scheduler ? '' : t('opsEx.rt.schedNone')}
      </div>
      <Toggle
        checked={schedEnabled}
        disabled={schedule.busy || !props.scheduler}
        label={schedEnabled ? t('opsEx.rt.schedOn') : t('opsEx.rt.schedOff')}
        hint={
          props.scheduler
            ? t('opsEx.rt.schedDesc', {
                interval: props.scheduler.config?.interval_min ?? '—',
                task: taskLabel(props.scheduler.config?.task ?? 'full'),
                fmt: fmtLabel(props.scheduler.config?.output_format ?? 'markdown'),
                min: props.scheduler.config?.minutes ?? '—',
              })
            : t('opsEx.rt.schedUninit')
        }
        onChange={(v) => {
          void schedule.run(v).then((r) => {
            if (r) props.onSchedulerChange()
          })
        }}
      />
      {props.scheduler ? (
        <div className="muted hint" style={{ marginTop: 4 }}>
          {t('opsEx.rt.schedMeta', {
            state: props.scheduler.running ? t('opsEx.rt.schedRunning') : t('opsEx.rt.schedStopped'),
            runs: props.scheduler.runs ?? 0,
            last: fmtTime(props.scheduler.last_run ?? null),
          })}
          {props.scheduler.last_error ? (
            <span style={{ color: 'var(--bad)' }}>{t('opsEx.rt.schedLastErr', { err: props.scheduler.last_error })}</span>
          ) : null}
        </div>
      ) : null}
      {schedule.error ? <ErrorBox error={schedule.error} onRetry={schedule.clear} /> : null}
    </div>
  )
}