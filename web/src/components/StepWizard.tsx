import { type ReactNode, useMemo, useState } from 'react'
import { Button } from './ui'
import { toast } from './Toast'
import { useViewMode } from '../hooks/useViewMode'
import '../styles/wizard.css'

export interface WizardStepDef<T extends string = string> {
  /** 步骤唯一标识 */
  id: T
  /** 简短步骤标题（不含“第一步”前缀，组件自动编号） */
  title: string
  /** 一句话说明该步骤要完成的目标 */
  desc?: string
  /** 当前步骤是否已完成（满足后显示绿色 ✓ 并自动解锁下一步） */
  done: boolean
  /**
   * 是否允许进入此步骤。
   * 省略时默认按顺序门禁：第 1 步永远解锁；第 k 步需所有前置必需步骤 done === true（或本步已 done）。
   */
  unlocked?: boolean
  /** 若为 true，则该步为可选增强步，不阻塞其后的步骤解锁 */
  optional?: boolean
  /** 锁定状态下点击/悬浮时展示的明确提示 */
  lockReason?: string
  /** 右侧精简计数徽章，如 "12 条" / "已就绪" */
  badge?: string | number
}

export interface StepWizardProps<T extends string = string> {
  steps: WizardStepDef<T>[]
  activeId: T
  onChange: (id: T) => void
  /** 向导条左上角标题（默认“分步操作指引”） */
  title?: string
  /** 紧凑模式：用于已有主 Tab 的工作台顶部做引导条 */
  compact?: boolean
  /** 是否允许右上角切换“自由跳转模式”（默认 true，初始默认关闭即严格按步推进） */
  allowFreeMode?: boolean
  /** 右上角附加操作区 */
  extra?: ReactNode
}

/** 计算每个步骤是否解锁及其锁定提示。 */
export function resolveStepAccess<T extends string>(
  steps: WizardStepDef<T>[],
  freeMode: boolean,
): Array<WizardStepDef<T> & { isUnlocked: boolean; effectiveLockReason: string }> {
  let prevReqDone = true
  let firstUnmetTitle = ''
  return steps.map((s, idx) => {
    const explicit = typeof s.unlocked === 'boolean' ? s.unlocked : undefined
    const seqUnlocked = idx === 0 || prevReqDone || s.done
    const isUnlocked = freeMode ? true : (explicit !== undefined ? explicit : seqUnlocked)
    const effectiveLockReason =
      s.lockReason ||
      (firstUnmetTitle
        ? `请先完成「${firstUnmetTitle}」后再进入此步骤`
        : '请先完成前序步骤后再进入此步骤')

    if (!s.optional && !s.done && !firstUnmetTitle) {
      firstUnmetTitle = `第 ${idx + 1} 步 · ${s.title}`
    }
    if (!s.optional) {
      prevReqDone = prevReqDone && s.done
    }
    return { ...s, isUnlocked, effectiveLockReason }
  })
}

export function StepWizardBar<T extends string = string>(props: StepWizardProps<T>) {
  const { steps, activeId, onChange, title = '分步操作向导', compact = false, allowFreeMode = true, extra } = props
  const { showDetails } = useViewMode()
  const [freeMode, setFreeMode] = useState(false)
  const effectiveFreeMode = showDetails ? freeMode : false

  const resolved = useMemo(() => resolveStepAccess(steps, effectiveFreeMode), [steps, effectiveFreeMode])
  const doneCount = resolved.filter((s) => s.done && s.isUnlocked).length
  const activeIdx = Math.max(0, resolved.findIndex((s) => s.id === activeId))

  const handleClick = (step: (typeof resolved)[number]) => {
    if (!step.isUnlocked) {
      toast.info(step.effectiveLockReason, { title: '需先完成前置步骤' })
      return
    }
    onChange(step.id)
  }

  return (
    <div className={`wiz-bar${compact ? ' is-compact' : ''}`} role="navigation" aria-label={title}>
      <div className="wiz-bar-head">
        <div className="wiz-bar-title">
          <span>{title}</span>
          <span className="wiz-bar-progress">
            · 当前第 {activeIdx + 1}/{resolved.length} 步 · 已完成 {doneCount}/{resolved.length}
          </span>
        </div>
        <div className="wiz-bar-actions">
          {extra}
          {allowFreeMode && showDetails && (
            <button
              type="button"
              className={`wiz-free-toggle${freeMode ? ' is-on' : ''}`}
              title={
                freeMode
                  ? '已开启自由跳转：可跳过未完成步骤直接查看任意环节'
                  : '默认按步骤顺序解锁：完成当前步再解锁下一步；点击可临时自由查看任意步'
              }
              onClick={() => setFreeMode((v) => !v)}
            >
              {freeMode ? '🔓 自由浏览中' : '🔒 顺序引导中'}
            </button>
          )}
        </div>
      </div>

      <div className="wiz-track">
        {resolved.map((s, idx) => {
          const isActive = s.id === activeId
          const showDone = s.done && s.isUnlocked
          const cls = [
            'wiz-step',
            isActive ? 'is-active' : '',
            showDone ? 'is-done' : '',
            !s.isUnlocked ? 'is-locked' : '',
          ]
            .filter(Boolean)
            .join(' ')
          return (
            <button
              key={s.id}
              type="button"
              className={cls}
              aria-current={isActive ? 'step' : undefined}
              aria-disabled={!s.isUnlocked}
              title={!s.isUnlocked ? s.effectiveLockReason : (s.desc || s.title)}
              onClick={() => handleClick(s)}
            >
              <span className="wiz-step-num" aria-hidden="true">
                {!s.isUnlocked ? '🔒' : showDone ? '✓' : idx + 1}
              </span>
              <span className="wiz-step-body">
                <span className="wiz-step-head">
                  <span className="wiz-step-label">
                    {s.title}
                  </span>
                  {s.badge !== undefined && s.badge !== '' && (
                    <span className="wiz-step-badge">{s.badge}</span>
                  )}
                </span>
                {s.desc && (
                  <span className="wiz-step-desc">
                    {!s.isUnlocked ? s.effectiveLockReason : s.desc}
                  </span>
                )}
              </span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

export interface StepWizardFooterProps<T extends string = string> {
  steps: WizardStepDef<T>[]
  activeId: T
  onChange: (id: T) => void
  /** 当前步未完成时的具体引导说明 */
  pendingHint?: string
  /** 当前步已完成时的提示 */
  readyHint?: string
  /** 末步右侧自定义主操作按钮 */
  finishAction?: ReactNode
}

export function StepWizardFooter<T extends string = string>(props: StepWizardFooterProps<T>) {
  const { steps, activeId, onChange, pendingHint, readyHint, finishAction } = props
  const resolved = useMemo(() => resolveStepAccess(steps, false), [steps])
  const idx = resolved.findIndex((s) => s.id === activeId)
  if (idx < 0) return null

  const cur = resolved[idx]
  const prev = idx > 0 ? resolved[idx - 1] : null
  const next = idx < resolved.length - 1 ? resolved[idx + 1] : null
  const canGoNext = Boolean(next && (next.isUnlocked || cur.done || cur.optional))

  return (
    <div className="wiz-footer">
      <div className="wiz-footer-left">
        {prev && (
          <Button size="sm" kind="ghost" onClick={() => onChange(prev.id)}>
            ← 上一步：{prev.title}
          </Button>
        )}
        <span className={`wiz-footer-hint ${cur.done ? 'is-ready' : 'is-waiting'}`}>
          {cur.done
            ? `✓ ${readyHint || '当前步骤已完成，可进入下一步'}`
            : `⏳ ${pendingHint || (next ? next.effectiveLockReason : '完成本步操作以推进流程')}`}
        </span>
      </div>
      <div className="wiz-footer-right">
        {next ? (
          <Button
            size="sm"
            kind="primary"
            disabled={!canGoNext}
            title={!canGoNext ? next.effectiveLockReason : `进入第 ${idx + 2} 步：${next.title}`}
            onClick={() => {
              if (!canGoNext) {
                toast.info(next.effectiveLockReason, { title: '请先完成当前步骤' })
                return
              }
              onChange(next.id)
            }}
          >
            下一步：第{idx + 2}步 · {next.title} →
          </Button>
        ) : (
          finishAction ?? null
        )}
      </div>
    </div>
  )
}

export function StepStageBanner(props: {
  stepNumber: number
  title: string
  subtitle?: string
  actions?: ReactNode
}) {
  return (
    <div className="wiz-stage-banner">
      <div>
        <div className="wiz-stage-banner-title">
          <span>第 {props.stepNumber} 步</span>
          <span>·</span>
          <span>{props.title}</span>
        </div>
        {props.subtitle && <div className="wiz-stage-banner-sub">{props.subtitle}</div>}
      </div>
      {props.actions && <div className="wiz-bar-actions">{props.actions}</div>}
    </div>
  )
}

export default StepWizardBar
