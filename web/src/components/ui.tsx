// 共享 UI 原语。页面组件一律复用这里的组件, 不要各自造表格/徽标/弹窗。
import type { AriaAttributes, CSSProperties, ReactElement, ReactNode } from 'react'
import { Children, cloneElement, Fragment, isValidElement, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ApiError } from '../api'
import { getLang, getLocaleTag, t, useLang } from '../i18n'
import { nextModalOrder, registerModal } from '../lib/uiAccessibility'
import { usePageActive } from '../app/PageActivityContext'
import { HelpTipPopover } from './HelpTip'
import '../styles/ui-accessibility.css'

const CARD_GUIDANCE_RE =
  /(?:GET|POST|PATCH|PUT|DELETE)\s+\/api\/|\u652f\u6301|\u70b9\u51fb|\u8bf7\u5728|\u8bf7\u5148|\u7528\u4e8e|\u786e\u8ba4|\u7cfb\u7edf\u5c06|\u6240\u6709\u5e73\u53f0|\u53ef\u5728\u6b64|\u7c98\u8d34|\u63a8\u8350\u4f7f\u7528|\u4f7f\u7528\u624b\u673a|\u76f4\u8fde|\u65e0\u9700|\b(?:supports?|click|please|paste|confirm|recommended|use\s+your)\b/i

function isCardGuidanceSubtitle(subtitle: ReactNode): subtitle is string {
  if (typeof subtitle !== 'string') return false
  const text = subtitle.trim()
  if (!text) return false
  if (text.length >= 22) return true
  return CARD_GUIDANCE_RE.test(text)
}

// ---------------------------------------------------------------- 容器
export function Card(props: {
  title?: ReactNode
  subtitle?: ReactNode
  help?: ReactNode
  helpTitle?: string
  actions?: ReactNode
  children?: ReactNode
  className?: string
  bodyClass?: string
}) {
  useLang()
  const collapseSubtitle = isCardGuidanceSubtitle(props.subtitle)
  const inlineSubtitle = collapseSubtitle ? null : props.subtitle
  const helpNodes = [
    props.help,
    collapseSubtitle ? props.subtitle : null,
  ].filter(Boolean)
  const helpContent =
    helpNodes.length === 0
      ? null
      : helpNodes.length === 1
        ? helpNodes[0]
        : (
          <div className="stack-sm">
            {helpNodes.map((node, idx) => (
              <div key={idx}>{node}</div>
            ))}
          </div>
        )
  const titleStr = typeof props.title === 'string' ? props.title.trim() : ''
  const helpTitle = props.helpTitle || (titleStr ? t('shell.card.helpTitle', { title: titleStr }) : t('shell.help.defaultTitle'))
  const showHeader = Boolean(props.title || props.actions || props.help)

  return (
    <section className={'card ' + (props.className ?? '')}>
      {showHeader && (
        <header className="card-hd">
          <div>
            {(props.title || helpContent) && (
              <div className="card-hd-title-row">
                {props.title && <h2>{props.title}</h2>}
                {helpContent && (
                  <HelpTipPopover
                    size="sm"
                    title={helpTitle}
                    content={helpContent}
                  />
                )}
              </div>
            )}
            {inlineSubtitle && <p className="muted">{inlineSubtitle}</p>}
          </div>
          {props.actions && <div className="card-actions">{props.actions}</div>}
        </header>
      )}
      <div className={'card-bd ' + (props.bodyClass ?? '')}>{props.children}</div>
    </section>
  )
}

/** 页面骨架：统一 max-width 容器 + 纵向节奏。页头右侧可放操作区，页面说明自动收敛至标题旁感叹号悬浮窗。 */
export function Page(props: {
  title: ReactNode
  desc?: ReactNode
  subtitle?: ReactNode
  help?: ReactNode
  helpTitle?: string
  actions?: ReactNode
  children?: ReactNode
  fullWidth?: boolean
  className?: string
}) {
  useLang()
  const helpNodes = [props.desc, props.subtitle, props.help].filter(Boolean)
  const helpContent =
    helpNodes.length === 0
      ? null
      : helpNodes.length === 1
        ? helpNodes[0]
        : (
          <div className="stack-sm">
            {helpNodes.map((node, idx) => (
              <div key={idx}>{node}</div>
            ))}
          </div>
        )
  const titleStr = typeof props.title === 'string' ? props.title.trim() : ''
  const helpTitle = props.helpTitle || (titleStr ? t('shell.page.helpTitle', { title: titleStr }) : t('shell.page.defaultHelpTitle'))

  return (
    <div className={`shell ${props.fullWidth ? 'shell-fluid' : ''} ${props.className ?? ''}`.trim()}>
      <div className="page-hd">
        <div className="page-hd-title-row">
          <h1>{props.title}</h1>
          {helpContent && (
            <HelpTipPopover
              size="md"
              title={helpTitle}
              content={helpContent}
            />
          )}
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

/** 等宽等高栅格：n 列（响应式在 1180/1024/820/680/560/420 降级）。 */
export function Cols(props: { n: 2 | 3 | 4 | 5; children: ReactNode; gap?: number }) {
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
      className="grid tight stats"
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
  useLang()
  return <div className="state muted" role="status" aria-live="polite" aria-atomic="true">{props.label ?? t('common.loading')}</div>
}

export function Empty(props: { label?: string; hint?: ReactNode }) {
  useLang()
  return (
    <div className="state">
      <div className="muted">{props.label ?? t('common.empty')}</div>
      {props.hint && <div className="hint">{props.hint}</div>}
    </div>
  )
}

/** 错误展示。ApiError.errors 全部列出, 不只显示第一行。 */
export function ErrorBox(props: { error: unknown; onRetry?: () => void; onClose?: () => void }) {
  useLang()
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
    ? (api?.message ? t('shell.error.offline', { message: api.message }) : t('shell.error.offlineBare'))
    : isLocalClientError
      ? (api?.message ? t('shell.error.clientTip', { message: api.message }) : t('common.error'))
      : api
        ? t('shell.error.httpFailed', { status: api.status })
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
            <button type="button" className="btn btn-ghost btn-sm" onClick={props.onRetry}>
              {t('common.retry')}
            </button>
          )}
          <button
            type="button"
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
  ariaLabel?: string
}) {
  return (
    <button
      type={props.type ?? 'button'}
      className={`btn ui-button btn-${props.kind ?? 'default'} btn-${props.size ?? 'md'}`}
      onClick={props.onClick}
      disabled={props.disabled || props.busy}
      aria-busy={props.busy || undefined}
      aria-label={props.ariaLabel}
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
  const hintId = useId()
  return (
    <label className={'toggle ui-toggle' + (props.danger ? ' toggle-danger' : '')}>
      <input
        type="checkbox"
        aria-describedby={props.hint ? hintId : undefined}
        checked={props.checked}
        disabled={props.disabled}
        onChange={(e) => props.onChange(e.target.checked)}
      />
      <span className="toggle-track" aria-hidden>
        <span className="toggle-thumb" />
      </span>
      <span className="toggle-tx">
        {props.label && <span>{props.label}</span>}
        {props.hint && <span id={hintId} className="muted hint">{props.hint}</span>}
      </span>
    </label>
  )
}

type FieldControlProps = AriaAttributes & { id?: string; type?: string; children?: ReactNode }

// Only walk transparent containers. Never guess whether an opaque custom component
// forwards IDs to a real control (or label an action button as the field's input).
function mapFieldControls(children: ReactNode, map: (child: ReactElement<FieldControlProps>) => ReactNode): ReactNode {
  return Children.map(children, (child) => {
    if (!isValidElement<FieldControlProps>(child)) return child
    const type = child.type
    if ((type === 'input' && child.props.type !== 'hidden') || type === 'select' || type === 'textarea'
      || type === Input || type === Select || type === Textarea) return map(child)
    if (type === Fragment || type === Stack || type === Row || type === Grid || type === Cols
      || (typeof type === 'string' && ['div', 'span', 'section', 'p'].includes(type))) {
      return cloneElement(child, {}, mapFieldControls(child.props.children, map))
    }
    return child
  })
}

function hasInteractiveLabel(children: ReactNode): boolean {
  return Children.toArray(children).some((child) => isValidElement<{ children?: ReactNode }>(child)
    && (typeof child.type !== 'string' || ['a', 'button', 'input', 'select', 'textarea', 'label'].includes(child.type)
      || hasInteractiveLabel(child.props.children)))
}

export function Field(props: {
  label: ReactNode
  children: ReactNode
  hint?: ReactNode
  danger?: boolean
  /** For an opaque custom control that explicitly forwards this ID. */
  htmlFor?: string
}) {
  const id = useId()
  const labelId = `${id}-label`
  const hintId = `${id}-hint`
  const controls: ReactElement<FieldControlProps>[] = []
  mapFieldControls(props.children, (child) => { controls.push(child); return child })
  const single = controls.length === 1 ? controls[0] : undefined
  const controlId = props.htmlFor ?? (single ? single.props.id ?? `${id}-control` : undefined)
  const interactiveLabel = hasInteractiveLabel(props.label)
  const children = mapFieldControls(props.children, (child) => {
    if (child !== single || (props.htmlFor && child.props.id !== props.htmlFor)) return child
    return cloneElement(child, {
      id: controlId,
      'aria-labelledby': child.props['aria-labelledby'] ?? (interactiveLabel && !child.props['aria-label'] ? labelId : undefined),
      'aria-describedby': [child.props['aria-describedby'], props.hint ? hintId : undefined].filter(Boolean).join(' ') || undefined,
    })
  })
  const grouped = !controlId
  return (
    <div className={'field' + (props.danger ? ' field-danger' : '')}
      role={grouped ? 'group' : undefined}
      aria-labelledby={grouped ? labelId : undefined}
      aria-describedby={grouped && props.hint ? hintId : undefined}
    >
      {controlId && !interactiveLabel
        ? <label id={labelId} className="field-lb" htmlFor={controlId}>{props.label}</label>
        : <div id={labelId} className="field-lb">{props.label}</div>}
      {children}
      {props.hint && <span id={hintId} className="muted hint">{props.hint}</span>}
    </div>
  )
}

interface ControlAccessibilityProps extends AriaAttributes {
  id?: string
  name?: string
  required?: boolean
}

export function Input(props: ControlAccessibilityProps & {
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
      {...props}
      className="input ui-input"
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

export function Select<T extends string>(props: ControlAccessibilityProps & {
  value: T
  onChange: (v: T) => void
  options: { value: T; label: string }[]
  disabled?: boolean
  ariaLabel?: string
}) {
  const { options, ariaLabel, onChange, ...controlProps } = props
  return (
    <select
      {...controlProps}
      aria-label={props['aria-label'] ?? ariaLabel}
      className="input ui-input"
      value={props.value}
      disabled={props.disabled}
      onChange={(e) => onChange(e.target.value as T)}
    >
      {options.map((o) => (
        <option key={o.value} value={o.value}>
          {o.label}
        </option>
      ))}
    </select>
  )
}

export function Textarea(props: ControlAccessibilityProps & {
  value: string
  onChange: (v: string) => void
  rows?: number
  placeholder?: string
  disabled?: boolean
  style?: CSSProperties
}) {
  return (
    <textarea
      {...props}
      className="input ui-input"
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
  ariaLabel?: string
}) {
  const wrapRef = useRef<HTMLDivElement>(null)
  const [overflowing, setOverflowing] = useState(false)
  useEffect(() => {
    const wrap = wrapRef.current
    if (!wrap) return
    const measure = () => setOverflowing(wrap.scrollWidth > wrap.clientWidth + 1)
    measure()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    observer?.observe(wrap)
    if (wrap.firstElementChild) observer?.observe(wrap.firstElementChild)
    window.addEventListener('resize', measure)
    return () => { observer?.disconnect(); window.removeEventListener('resize', measure) }
  }, [props.rows, props.columns])
  if (!props.rows.length) return <>{props.empty ?? <Empty />}</>
  return (
    <div ref={wrapRef} className="tablewrap ui-tablewrap" tabIndex={overflowing ? 0 : undefined}
      role={overflowing && props.ariaLabel ? 'region' : undefined}
      aria-label={overflowing ? props.ariaLabel : undefined}
    >
      <table className="tbl" aria-label={props.ariaLabel}>
        <thead>
          <tr>
            {props.columns.map((c) => (
              <th
                scope="col"
                key={c.key}
                className={[c.shrink ? 'shrink' : '', c.num ? 'num' : ''].join(' ').trim() || undefined}
                style={c.width ? { width: c.width, minWidth: c.width } : undefined}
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
              tabIndex={props.onRowClick ? 0 : undefined}
              onKeyDown={props.onRowClick ? (event) => {
                // Nested links/buttons retain their own keyboard behavior.
                if (event.target !== event.currentTarget || event.repeat) return
                if (event.key === 'Enter' || event.key === ' ') {
                  event.preventDefault()
                  props.onRowClick!(r)
                }
              } : undefined}
              className={props.onRowClick ? 'clickable' : undefined}
            >
              {props.columns.map((c) => {
                const tdStyle: CSSProperties | undefined =
                  c.width || c.clip
                    ? {
                        ...(c.width ? { width: c.width, minWidth: c.width } : null),
                        ...(c.clip ? { maxWidth: c.clip + 'ch' } : null),
                      }
                    : undefined
                return (
                  <td
                    key={c.key}
                    className={[c.shrink ? 'shrink' : '', c.num ? 'num' : '', c.clip ? 'clip' : ''].join(' ').trim() || undefined}
                    style={tdStyle}
                    title={c.clip && typeof (r as Record<string, unknown>)[c.key] === 'string'
                      ? String((r as Record<string, unknown>)[c.key]) : undefined}
                  >
                    {c.render
                      ? c.render(r, i)
                      : String((r as Record<string, unknown>)[c.key] ?? '')}
                  </td>
                )
              })}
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
  useLang()
  const pageActive = usePageActive()
  const open = props.open && pageActive
  const titleId = useId()
  const dialogRef = useRef<HTMLDivElement>(null)
  const maskRef = useRef<HTMLDivElement>(null)
  const closeRef = useRef(props.onClose)
  const activationRef = useRef<{ open: boolean; opener: HTMLElement | null; order: number }>({ open: false, opener: null, order: 0 })
  if (activationRef.current.open !== open) {
    // Capture before commit: a child's React autoFocus runs before modal layout effects.
    activationRef.current = { open, opener: open && document.activeElement instanceof HTMLElement ? document.activeElement : null, order: nextModalOrder() }
  }
  useLayoutEffect(() => { closeRef.current = props.onClose })
  useLayoutEffect(() => {
    if (!open || !dialogRef.current || !maskRef.current) return
    return registerModal(dialogRef.current, maskRef.current, () => closeRef.current(), activationRef.current.opener, activationRef.current.order)
  }, [open])
  if (!open) return null
  // A body portal avoids clipping/stacking contexts and the mobile menu's inert main.
  return createPortal(
    <div ref={maskRef} className="modal-mask ui-modal-mask" onClick={(event) => {
      event.stopPropagation()
      if (event.target === event.currentTarget) props.onClose()
    }}>
      <div
        ref={dialogRef}
        className="modal ui-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        style={props.width ? { width: props.width, maxWidth: '100%' } : undefined}
        onClick={(e) => e.stopPropagation()}
      >
        <header className="modal-hd">
          <h3 id={titleId}>{props.title}</h3>
          <button type="button" className="btn btn-ghost btn-sm" onClick={props.onClose} aria-label={t('common.close')}>
            ✕
          </button>
        </header>
        <div className="modal-bd">{props.children}</div>
        {props.footer && <footer className="modal-ft">{props.footer}</footer>}
      </div>
    </div>,
    document.body,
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
  useLang()
  return (
    <Modal
      open={props.open}
      title={props.title}
      onClose={props.onCancel}
      width={460}
      footer={
        <>
          <Button onClick={props.onCancel} disabled={props.busy}>
            {t('common.cancel')}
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
          type="button"
          role="tab"
          aria-selected={props.active === t.key}
          className={'tab' + (props.active === t.key ? ' on' : '')}
          onClick={() => props.onChange(t.key)}
        >
          <span className="ui-tab-label">{t.label}</span>
          {t.count !== undefined && <span className="tab-n">{t.count}</span>}
        </button>
      ))}
    </div>
  )
}

export function CopyButton(props: { text: string; label?: string }) {
  useLang()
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
  const abs = Math.abs(n)
  if (getLang() === 'en') {
    if (abs >= 1e9) return t('shell.num.b', { n: (n / 1e9).toFixed(1) })
    if (abs >= 1e6) return t('shell.num.m', { n: (n / 1e6).toFixed(1) })
    if (abs >= 1e3) return t('shell.num.k', { n: (n / 1e3).toFixed(1) })
    return n.toLocaleString(getLocaleTag())
  }
  if (abs >= 1e8) return t('shell.num.yi', { n: (n / 1e8).toFixed(2) })
  if (abs >= 1e4) return t('shell.num.wan', { n: (n / 1e4).toFixed(2) })
  return n.toLocaleString(getLocaleTag())
}

export function ago(v: unknown): string {
  if (!v) return '—'
  const n = typeof v === 'number' ? (v < 1e11 ? v * 1000 : v) : Date.parse(String(v))
  if (Number.isNaN(n)) return String(v)
  const s = Math.max(0, (Date.now() - n) / 1000)
  if (s < 60) return t('shell.time.secAgo', { n: Math.floor(s) })
  if (s < 3600) return t('shell.time.minAgo', { n: Math.floor(s / 60) })
  if (s < 86400) return t('shell.time.hourAgo', { n: Math.floor(s / 3600) })
  return t('shell.time.dayAgo', { n: Math.floor(s / 86400) })
}

/** 简单复制文本按钮 + 单行省略。 */
export function Mono(props: { children: ReactNode; title?: string }) {
  return (
    <code className="mono" title={props.title}>
      {props.children}
    </code>
  )
}
