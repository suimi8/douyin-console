// 共享 UI 原语。页面组件一律复用这里的组件, 不要各自造表格/徽标/弹窗。
import type { CSSProperties, ReactNode } from 'react'
import { useEffect, useState } from 'react'
import { ApiError } from '../api'
import { t } from '../i18n'

// ---------------------------------------------------------------- 容器
export function Card(props: {
  title?: ReactNode
  subtitle?: ReactNode
  actions?: ReactNode
  children?: ReactNode
  className?: string
  bodyClass?: string
}) {
  return (
    <section className={'card ' + (props.className ?? '')}>
      {(props.title || props.actions) && (
        <header className="card-hd">
          <div>
            {props.title && <h2>{props.title}</h2>}
            {props.subtitle && <p className="muted">{props.subtitle}</p>}
          </div>
          {props.actions && <div className="card-actions">{props.actions}</div>}
        </header>
      )}
      <div className={'card-bd ' + (props.bodyClass ?? '')}>{props.children}</div>
    </section>
  )
}

/** 页面骨架：统一 max-width 容器 + 纵向节奏。页头右侧可放操作区。 */
export function Page(props: {
  title: ReactNode
  desc?: ReactNode
  actions?: ReactNode
  children?: ReactNode
  fullWidth?: boolean
  className?: string
}) {
  return (
    <div className={`shell ${props.fullWidth ? 'shell-fluid' : ''} ${props.className ?? ''}`.trim()}>
      <div className="page-hd">
        <div>
          <h1>{props.title}</h1>
          {props.desc && <p>{props.desc}</p>}
        </div>
        {props.actions && <div className="card-actions">{props.actions}</div>}
      </div>
      {props.children}
    </div>
  )
}

/** 纵向堆叠容器（页面分区之间统一间距）。 */
export function Stack(props: { children: ReactNode; gap?: number; className?: string }) {
  return (
    <div
      className={'stack ' + (props.className ?? '')}
      style={props.gap !== undefined ? { gap: props.gap + 'px' } : undefined}
    >
      {props.children}
    </div>
  )
}

/** 等宽等高栅格：n 列（响应式在 1400/1024/820 降级）。 */
export function Cols(props: { n: 2 | 3 | 4; children: ReactNode; gap?: number }) {
  return (
    <div
      className={'grid equal-' + props.n + ' dense'}
      style={props.gap !== undefined ? { gap: props.gap + 'px' } : undefined}
    >
      {props.children}
    </div>
  )
}

/** 统计瓦片行：自适应列宽，同一行内等高。 */
export function StatRow(props: { children: ReactNode; min?: number }) {
  return (
    <div
      className={'grid tight stats ' + (props.min ? '' : '')}
      style={props.min ? { '--grid-min': props.min + 'px' } as CSSProperties : undefined}
    >
      {props.children}
    </div>
  )
}

export function Grid(props: { children: ReactNode; min?: number; className?: string }) {
  return (
    <div
      className={'grid ' + (props.className ?? '')}
      style={{ '--grid-min': (props.min ?? 280) + 'px' } as CSSProperties}
    >
      {props.children}
    </div>
  )
}

export function Row(props: { children: ReactNode; gap?: number }) {
  return <div className="row" style={{ gap: (props.gap ?? 8) + 'px' }}>{props.children}</div>
}

// ---------------------------------------------------------------- 状态
export function Loading(props: { label?: string }) {
  return <div className="state muted">{props.label ?? t('common.loading')}</div>
}

export function Empty(props: { label?: string; hint?: ReactNode }) {
  return (
    <div className="state">
      <div className="muted">{props.label ?? t('common.empty')}</div>
      {props.hint && <div className="hint">{props.hint}</div>}
    </div>
  )
}

/** 错误展示。ApiError.errors 全部列出, 不只显示第一行。 */
export function ErrorBox(props: { error: unknown; onRetry?: () => void; onClose?: () => void }) {
  const [closed, setClosed] = useState(false)
  useEffect(() => {
    setClosed(false)
  }, [props.error])
  const err = props.error
  if (!err || closed) return null
  const api = err instanceof ApiError ? err : null
  const rawList = api?.errors?.length ? api.errors : [(err as Error)?.message ?? String(err)]
  // 只有显式标记 kind === 'network' 才是真连不上后端/超时，避免前端校验或本地异常误报「后端不可达」。
  const offline = api?.kind === 'network'
  const isLocalClientError = Boolean(api && api.status === 0 && !offline)
  const heading = offline
    ? `后端不可达 —— ${api?.message ?? ''}`
    : isLocalClientError
      ? (api?.message ? `操作提示 · ${api.message}` : t('common.error'))
      : api
        ? `请求失败 (HTTP ${api.status})`
        : t('common.error')
  // 避免 <strong> 与 <li> 重复展示同一句提示文案
  const list = rawList.filter((item) => {
    const s = String(item ?? '').trim()
    if (!s) return false
    if (isLocalClientError && api?.message && s === api.message.trim()) return false
    if (s === heading.trim()) return false
    return true
  })
  return (
    <div className="errbox" role="alert">
      <div className="errbox-hd">
        <strong>{heading}</strong>
        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 }}>
          {props.onRetry && (
            <button className="btn btn-ghost btn-sm" onClick={props.onRetry}>
              {t('common.retry')}
            </button>
          )}
          <button
            className="btn btn-ghost btn-sm"
            title={t('common.close')}
            aria-label={t('common.close')}
            onClick={() => {
              setClosed(true)
              props.onClose?.()
            }}
          >
            ×
          </button>
        </div>
      </div>
      {list.length > 0 && (
        <ul>
          {list.map((e, i) => (
            <li key={i}>{e}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

/** 统一的 "加载中 / 出错 / 空 / 内容" 分支。 */
export function Async<T>(props: {
  loading: boolean
  error: unknown
  data: T | null
  onRetry?: () => void
  empty?: boolean
  emptyLabel?: string
  children: (d: T) => ReactNode
}) {
  if (props.error) return <ErrorBox error={props.error} onRetry={props.onRetry} />
  if (props.loading && props.data === null) return <Loading />
  if (props.data === null || props.empty) return <Empty label={props.emptyLabel} />
  return <>{props.children(props.data)}</>
}

// ---------------------------------------------------------------- 控件
export type BtnKind = 'primary' | 'default' | 'ghost' | 'danger'

export function Button(props: {
  children: ReactNode
  onClick?: () => void
  kind?: BtnKind
  size?: 'sm' | 'md'
  disabled?: boolean
  busy?: boolean
  title?: string
  type?: 'button' | 'submit'
}) {
  return (
    <button
      type={props.type ?? 'button'}
      className={`btn btn-${props.kind ?? 'default'} btn-${props.size ?? 'md'}`}
      onClick={props.onClick}
      disabled={props.disabled || props.busy}
      title={props.title}
    >
      {props.busy && <span className="spin" aria-hidden />}
      {props.children}
    </button>
  )
}

export function Badge(props: { children: ReactNode; tone?: Tone }) {
  return <span className={`badge tone-${props.tone ?? 'neutral'}`}>{props.children}</span>
}
export type Tone = 'ok' | 'warn' | 'bad' | 'info' | 'neutral'

/** 布尔开关。任何写操作的开关都要能显示"为什么被拦住"。 */
export function Toggle(props: {
  checked: boolean
  onChange: (v: boolean) => void
  disabled?: boolean
  label?: ReactNode
  hint?: ReactNode
  danger?: boolean
}) {
  return (
    <label className={'toggle' + (props.danger ? ' toggle-danger' : '')}>
      <input
        type="checkbox"
        checked={props.checked}
        disabled={props.disabled}
        onChange={(e) => props.onChange(e.target.checked)}
      />
      <span className="toggle-track" aria-hidden>
        <span className="toggle-thumb" />
      </span>
      <span className="toggle-tx">
        {props.label && <span>{props.label}</span>}
        {props.hint && <span className="muted hint">{props.hint}</span>}
      </span>
    </label>
  )
}

export function Field(props: {
  label: ReactNode
  children: ReactNode
  hint?: ReactNode
  danger?: boolean
}) {
  return (
    <label className={'field' + (props.danger ? ' field-danger' : '')}>
      <span className="field-lb">{props.label}</span>
      {props.children}
      {props.hint && <span className="muted hint">{props.hint}</span>}
    </label>
  )
}

export function Input(props: {
  value: string
  onChange: (v: string) => void
  placeholder?: string
  type?: string
  disabled?: boolean
  style?: CSSProperties
  autoFocus?: boolean
}) {
  return (
    <input
      className="input"
      type={props.type ?? 'text'}
      value={props.value}
      placeholder={props.placeholder}
      disabled={props.disabled}
      autoFocus={props.autoFocus}
      style={props.style}
      onChange={(e) => props.onChange(e.target.value)}
    />
  )
}

export function Select<T extends string>(props: {
  value: T
  onChange: (v: T) => void
  options: { value: T; label: string }[]
  disabled?: boolean
}) {
  return (
    <select
      className="input"
      value={props.value}
      disabled={props.disabled}
      onChange={(e) => props.onChange(e.target.value as T)}
    >
      {props.options.map((o) => (
        <option key={o.value} value={o.value}>
          {o.label}
        </option>
      ))}
    </select>
  )
}

export function Textarea(props: {
  value: string
  onChange: (v: string) => void
  rows?: number
  placeholder?: string
  disabled?: boolean
  style?: CSSProperties
}) {
  return (
    <textarea
      className="input"
      rows={props.rows ?? 4}
      value={props.value}
      placeholder={props.placeholder}
      disabled={props.disabled}
      style={props.style}
      onChange={(e) => props.onChange(e.target.value)}
    />
  )
}

export function StatTile(props: { label: ReactNode; value: ReactNode; delta?: number | null; hint?: ReactNode }) {
  const d = props.delta
  return (
    <div className="tile">
      <div className="tile-lb">{props.label}</div>
      <div className="tile-v">{props.value}</div>
      {d !== undefined && d !== null && (
        <div className={'tile-d ' + (d > 0 ? 'up' : d < 0 ? 'down' : '')}>
          {d > 0 ? '▲' : d < 0 ? '▼' : '—'} {Math.abs(d)}
        </div>
      )}
      {props.hint && <div className="muted hint">{props.hint}</div>}
    </div>
  )
}

// ---------------------------------------------------------------- 表格
export interface TableColumn<T> {
  key: string
  label: ReactNode
  render?: (row: T, i: number) => ReactNode
  /** 固定像素宽；配合 shrink 让数字/操作列不参与挤压 */
  width?: number
  /** 收缩列：不随长文本变宽 */
  shrink?: boolean
  /** 数字列右对齐 + 等宽数字 */
  num?: boolean
  /** 长文本截断宽度（ch 单位） */
  clip?: number
}

export function Table<T>(props: {
  columns: TableColumn<T>[]
  rows: T[]
  rowKey: (row: T, i: number) => string
  onRowClick?: (row: T) => void
  empty?: ReactNode
}) {
  if (!props.rows.length) return <>{props.empty ?? <Empty />}</>
  return (
    <div className="tablewrap">
      <table className="tbl">
        <thead>
          <tr>
            {props.columns.map((c) => (
              <th
                key={c.key}
                className={[c.shrink ? 'shrink' : '', c.num ? 'num' : ''].join(' ').trim() || undefined}
                style={c.width ? { width: c.width } : undefined}
              >
                {c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {props.rows.map((r, i) => (
            <tr
              key={props.rowKey(r, i)}
              onClick={props.onRowClick ? () => props.onRowClick!(r) : undefined}
              className={props.onRowClick ? 'clickable' : undefined}
            >
              {props.columns.map((c) => (
                <td
                  key={c.key}
                  className={[c.shrink ? 'shrink' : '', c.num ? 'num' : '', c.clip ? 'clip' : ''].join(' ').trim() || undefined}
                  style={c.clip && !c.render ? { maxWidth: c.clip + 'ch' } : undefined}
                  title={c.clip && typeof (r as Record<string, unknown>)[c.key] === 'string'
                    ? String((r as Record<string, unknown>)[c.key]) : undefined}
                >
                  {c.render
                    ? c.render(r, i)
                    : String((r as Record<string, unknown>)[c.key] ?? '')}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ---------------------------------------------------------------- 弹窗
export function Modal(props: {
  open: boolean
  title: ReactNode
  onClose: () => void
  children: ReactNode
  footer?: ReactNode
  width?: number
}) {
  useEffect(() => {
    if (!props.open) return
    const h = (e: KeyboardEvent) => e.key === 'Escape' && props.onClose()
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [props.open, props.onClose])
  if (!props.open) return null
  return (
    <div className="modal-mask" onClick={props.onClose}>
      <div
        className="modal"
        style={props.width ? { width: props.width } : undefined}
        onClick={(e) => e.stopPropagation()}
      >
        <header className="modal-hd">
          <h3>{props.title}</h3>
          <button className="btn btn-ghost btn-sm" onClick={props.onClose} aria-label={t('common.close')}>
            ✕
          </button>
        </header>
        <div className="modal-bd">{props.children}</div>
        {props.footer && <footer className="modal-ft">{props.footer}</footer>}
      </div>
    </div>
  )
}

/** 需要二次确认的危险操作。 */
export function Confirm(props: {
  open: boolean
  title: ReactNode
  body: ReactNode
  confirmLabel?: string
  danger?: boolean
  busy?: boolean
  onConfirm: () => void
  onCancel: () => void
}) {
  return (
    <Modal
      open={props.open}
      title={props.title}
      onClose={props.onCancel}
      width={460}
      footer={
        <>
          <Button onClick={props.onCancel} disabled={props.busy}>
            取消
          </Button>
          <Button kind={props.danger ? 'danger' : 'primary'} onClick={props.onConfirm} busy={props.busy}>
            {props.confirmLabel ?? t('common.confirm')}
          </Button>
        </>
      }
    >
      {props.body}
    </Modal>
  )
}

/** 本地标签页。 */
export function Tabs(props: {
  tabs: { key: string; label: ReactNode; count?: number }[]
  active: string
  onChange: (k: string) => void
}) {
  return (
    <div className="tabs" role="tablist">
      {props.tabs.map((t) => (
        <button
          key={t.key}
          role="tab"
          aria-selected={props.active === t.key}
          className={'tab' + (props.active === t.key ? ' on' : '')}
          onClick={() => props.onChange(t.key)}
        >
          {t.label}
          {t.count !== undefined && <span className="tab-n">{t.count}</span>}
        </button>
      ))}
    </div>
  )
}

export function CopyButton(props: { text: string; label?: string }) {
  const [done, setDone] = useState(false)
  return (
    <Button
      size="sm"
      kind="ghost"
      onClick={() => {
        void navigator.clipboard?.writeText(props.text).then(() => {
          setDone(true)
          setTimeout(() => setDone(false), 1200)
        })
      }}
    >
      {done ? t('common.copied') : (props.label ?? t('common.copy'))}
    </Button>
  )
}

/** 把 0/1/时间戳 之类的原始值渲染成人话。 */
export function fmtTime(v: unknown): string {
  if (v === null || v === undefined || v === '') return '—'
  let ms: number
  if (typeof v === 'number') ms = v < 1e11 ? v * 1000 : v
  else {
    const t = Date.parse(String(v))
    if (Number.isNaN(t)) return String(v)
    ms = t
  }
  const d = new Date(ms)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

export function fmtNum(v: unknown): string {
  const n = typeof v === 'number' ? v : Number(v)
  if (!Number.isFinite(n)) return String(v ?? '—')
  if (Math.abs(n) >= 1e8) return (n / 1e8).toFixed(2) + ' 亿'
  if (Math.abs(n) >= 1e4) return (n / 1e4).toFixed(2) + ' 万'
  return n.toLocaleString('zh-CN')
}

export function ago(v: unknown): string {
  if (!v) return '—'
  const n = typeof v === 'number' ? (v < 1e11 ? v * 1000 : v) : Date.parse(String(v))
  if (Number.isNaN(n)) return String(v)
  const s = Math.max(0, (Date.now() - n) / 1000)
  if (s < 60) return `${Math.floor(s)} 秒前`
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`
  return `${Math.floor(s / 86400)} 天前`
}

/** 简单复制文本按钮 + 单行省略。 */
export function Mono(props: { children: ReactNode; title?: string }) {
  return (
    <code className="mono" title={props.title}>
      {props.children}
    </code>
  )
}
