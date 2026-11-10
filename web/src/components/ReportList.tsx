import { useMemo } from 'react'
import type { CSSProperties } from 'react'
import { Async, Badge, Button, Card, Empty, Row, Select, ago } from './ui'
import { t } from '../i18n'
import type { ReportRow } from './ReportApi'
import { fmtLabel, reportTitle, taskLabel } from './ReportApi'

// 列表项没有专用 CSS 类 (styles.css 是共享的不能改), 这里内联一份轻量样式。
const itemBase: CSSProperties = {
  display: 'block',
  width: '100%',
  textAlign: 'left',
  padding: '7px 9px',
  marginBottom: 6,
  border: '1px solid var(--line)',
  borderRadius: 'var(--radius)',
  background: 'var(--bg2)',
  color: 'var(--fg)',
  font: 'inherit',
  cursor: 'pointer',
}
const itemOn: CSSProperties = { ...itemBase, borderColor: 'var(--accent)', background: 'var(--bg3)' }

const groupHead: CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 6,
  margin: '10px 0 6px',
  font: 'inherit',
}

function formatTone(f: string | null | undefined): 'info' | 'warn' | 'neutral' {
  if (f === 'markdown') return 'info'
  if (f === 'html') return 'warn'
  return 'neutral'
}

export default function ReportList(props: {
  rows: ReportRow[]
  loading: boolean
  error: unknown
  onRetry: () => void
  selectedId: string | null
  onSelect: (r: ReportRow) => void
  taskOptions: { value: string; label: string }[]
  formatOptions: { value: string; label: string }[]
  taskFilter: string
  onTaskFilter: (v: string) => void
  formatFilter: string
  onFormatFilter: (v: string) => void
  limit: number
  onLimit: (n: number) => void
  /** 已加载条数是否顶到后端 limit —— 等于就说明还能加载更多。 */
  mayHaveMore: boolean
}) {
  // 任务 10 分类管理: 未选任务时按 task 分组渲染 (组头带条数, 点击组头即筛选)。
  const groups = useMemo(() => {
    if (props.taskFilter) return null
    const by = new Map<string, ReportRow[]>()
    for (const r of props.rows) {
      const k = r.task || 'other'
      if (!by.has(k)) by.set(k, [])
      by.get(k)!.push(r)
    }
    // 组顺序: 按 ANALYZE_TASKS 固定序, 其它类排最后
    const known = props.taskOptions.map((o) => o.value)
    const keys = [...known.filter((k) => by.has(k)), ...[...by.keys()].filter((k) => !known.includes(k))]
    return keys.map((k) => ({ key: k, rows: by.get(k)! }))
  }, [props.rows, props.taskFilter, props.taskOptions])

  const renderItem = (r: ReportRow) => (
    <button
      key={r.id}
      type="button"
      style={r.id === props.selectedId ? itemOn : itemBase}
      onClick={() => props.onSelect(r)}
      title={r.id}
    >
      <div className="clamp-2" style={{ fontSize: 13, marginBottom: 3 }}>
        {reportTitle(r)}
      </div>
      <Row gap={5}>
        <Badge tone={r.task === 'alerts' ? 'bad' : 'ok'}>
          {taskLabel(r.task ?? 'unknown')}
        </Badge>
        <Badge tone={formatTone(r.output_format)}>
          {fmtLabel(r.output_format ?? '')}
        </Badge>
        <span className="muted hint clamp-1">
          {r.model || t('ai.rl.unknown_model')}
        </span>
        <span className="muted hint num" style={{ marginLeft: 'auto', flex: '0 0 auto' }}>
          {ago(r.created_at)}
        </span>
      </Row>
    </button>
  )

  return (
    <Card
      title={t('ai.report.list')}
      subtitle={t('ai.rl.subtitle', { n: props.rows.length, extra: '' })}
      actions={
        <Button size="sm" kind="ghost" onClick={props.onRetry}>
          {t('common.refresh')}
        </Button>
      }
    >
      <div className="hstack">
          <div style={{ flex: '1 1 140px', minWidth: 0 }}>
            <Select
              value={props.taskFilter}
              onChange={props.onTaskFilter}
              options={[
                { value: '', label: t('ai.rl.all_tasks', { n: props.rows.length }) },
                ...props.taskOptions,
              ]}
            />
          </div>
          <div style={{ flex: '1 1 120px', minWidth: 0 }}>
            <Select
              value={props.formatFilter}
              onChange={props.onFormatFilter}
              options={[{ value: '', label: t('ai.rl.all_formats') }, ...props.formatOptions]}
            />
          </div>
        </div>

      <Async
        loading={props.loading}
        error={props.error}
        data={props.rows}
        onRetry={props.onRetry}
      >
        {() =>
          props.rows.length === 0 ? (
            <Empty
              label={t('rl.empty')}
              hint={t('rl.emptyHint')}
            />
          ) : (
            <>
            <div className="scroll" style={{ maxHeight: 420 }}>
              {groups
                ? groups.map((g) => (
                    <div key={g.key}>
                      <button
                        type="button"
                        style={{ ...groupHead, border: 'none', background: 'transparent', padding: 0, cursor: 'pointer' }}
                        title={t('ai.rl.group_all')}
                        onClick={() => props.onTaskFilter(g.key)}
                      >
                        <Badge tone={g.key === 'alerts' ? 'bad' : 'neutral'}>
                          {taskLabel(g.key)} · {t('ai.rl.count', { n: g.rows.length })}
                        </Badge>
                      </button>
                      {g.rows.map(renderItem)}
                    </div>
                  ))
                : props.rows.map(renderItem)}
            </div>

              <div>
                {props.mayHaveMore ? (
                  <Button size="sm" onClick={() => props.onLimit(props.limit * 2)}>
                    {t('ai.rl.load_more', { n: props.limit })}
                  </Button>
                ) : (
                  <span className="muted hint">{t('ai.rl.load_limit', { n: props.limit })}</span>
                )}
              </div>
            </>
          )
        }
      </Async>

      <div className="muted hint" style={{ marginTop: 6 }}>
        {t('ai.rl.formats_note')}
      </div>
    </Card>
  )
}
