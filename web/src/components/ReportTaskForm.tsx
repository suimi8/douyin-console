import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, useAction } from '../api'
import { t } from '../i18n'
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
      assertOk(r, 'AI 分析')
      return r
    }),
  )
  const waited = useWaitSeconds(analyze.busy)

  const schedule = useAction((enabled: boolean) =>
    api.post<SchedulerStatus>('/api/ai/schedule', { enabled }).then((r) => {
      assertOk(r, '切换定时分析')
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
              决定前端用哪种渲染器展示这份报告
            </div>
          </div>
          <div style={{ flex: '1 1 320px', minWidth: 0 }}>
            <Preview format={format} />
          </div>
        </div>
      </div>

      <div className="form-grid">
        <Field label="room_id" hint={t('rt.roomHint')}>
          <Input value={roomId} onChange={setRoomId} placeholder="room_id" disabled={analyze.busy} />
        </Field>
        <Field label="account_id" hint={t('rt.acctHint')}>
          <Input
            value={accountId}
            onChange={setAccountId}
            placeholder="account_id"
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
            {analyze.busy ? `分析中… 已等待 ${waited}s` : '开始分析'}
          </Button>
          <Button
            size="sm"
            onClick={analyze.clear}
            disabled={!analyze.busy && !analyze.error}
          >
            清除错误
          </Button>
        </div>
        {analyze.busy ? (
          <div className="muted hint" style={{ marginTop: 5, flex: '1 1 100%' }}>
            正在采集上下文并调用 LLM, 可能要几十秒; 结果缓存命中时很快返回。
          </div>
        ) : null}
      </div>

      {analyze.error ? <ErrorBox error={analyze.error} onRetry={analyze.clear} /> : null}
      {analyze.result ? (
        <div className="muted hint" style={{ marginTop: 6 }}>
          {analyze.result.from_cache ? '命中缓存' : '新调用'} · 模型{' '}
          {analyze.result.model || '未知'} · 耗时 {fmtMs(analyze.result.elapsed_ms ?? null)} · 落库批次{' '}
          {analyze.result.report_id || '未返回'} (三种格式各存一行, 详情要按行 id 查)
        </div>
      ) : null}

      <hr style={{ margin: '14px 0 10px', border: 0, borderTop: '1px solid var(--line)' }} />

      <div className="muted" style={{ fontSize: 12.5, marginBottom: 4 }}>
        定时自动分析
        {!props.schedulerLoaded ? ' · 状态加载中…' : ''}
        {props.scheduler ? '' : ' · 后端未返回调度器状态'}
      </div>
      <Toggle
        checked={schedEnabled}
        disabled={schedule.busy || !props.scheduler}
        label={schedEnabled ? '已开启' : '已关闭'}
        hint={
          props.scheduler
            ? `每 ${props.scheduler.config?.interval_min ?? '—'} 分钟跑一次 ${
                taskLabel(props.scheduler.config?.task ?? 'full')
              } / ${fmtLabel(props.scheduler.config?.output_format ?? 'markdown')} · 窗口 ${
                props.scheduler.config?.minutes ?? '—'
              } 分钟`
            : '后端没有调度器, 无法切换 (ai_scheduler 未初始化)'
        }
        onChange={(v) => {
          void schedule.run(v).then((r) => {
            if (r) props.onSchedulerChange()
          })
        }}
      />
      {props.scheduler ? (
        <div className="muted hint" style={{ marginTop: 4 }}>
          调度器 {props.scheduler.running ? '运行中' : '已停止'} · 累计执行{' '}
          {props.scheduler.runs ?? 0} 次 · 上次 {fmtTime(props.scheduler.last_run ?? null)}
          {props.scheduler.last_error ? (
            <span style={{ color: 'var(--bad)' }}> · 上次错误: {props.scheduler.last_error}</span>
          ) : null}
        </div>
      ) : null}
      {schedule.error ? <ErrorBox error={schedule.error} onRetry={schedule.clear} /> : null}
    </div>
  )
}