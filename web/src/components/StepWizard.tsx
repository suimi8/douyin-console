import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react'
import { Button } from './ui'
import { toast } from './Toast'
import {
  applyCustomStepOrder,
  deriveFlowKey,
  resolveStepAccess,
  type CustomFlowPref,
  type StepFlowMode,
  type WizardStepDef,
} from '../lib/stepFlow'
import '../styles/wizard.css'

export {
  applyCustomStepOrder,
  deriveFlowKey,
  resolveStepAccess,
  type CustomFlowPref,
  type StepFlowMode,
  type WizardStepDef,
}

export interface StepWizardProps<T extends string = string> {
  steps: WizardStepDef<T>[]
  activeId: T
  onChange: (id: T) => void
  /** 向导条左上角标题（默认“分步操作向导”） */
  title?: string
  /** 紧凑模式：用于已有主 Tab 的工作台顶部做引导条 */
  compact?: boolean
  /** 是否允许在「顺序操作」与「自定义操作」之间切换（默认 true，所有用户可用） */
  allowFreeMode?: boolean
  /** 在自定义模式下是否允许调整步骤顺序 / 隐藏可选步骤（默认 true） */
  allowReorder?: boolean
  /** 用于同步 Bar / Footer 及持久化偏好的唯一流程标识；缺省时按步骤 ID 序列自动推导 */
  flowKey?: string
  /** 受控流程模式（传入时优先于内部持久化状态） */
  mode?: StepFlowMode
  /** 流程模式切换回调 */
  onModeChange?: (mode: StepFlowMode) => void
  /** 初次进入时的默认流程模式（默认 'sequential'：严格按步推进） */
  defaultMode?: StepFlowMode
  /** 右上角附加操作区 */
  extra?: ReactNode
}

// ---------------- 跨 Bar / Footer 同步的轻量级流程偏好 Store ----------------

const STORAGE_PREFIX = 'ui.stepFlow.v1.'
const DEFAULT_PREF: CustomFlowPref = { mode: 'sequential', order: [], hidden: [] }
const memStore = new Map<string, CustomFlowPref>()
const listeners = new Map<string, Set<() => void>>()

function readFlowPref(flowKey: string, defaultMode: StepFlowMode = 'sequential'): CustomFlowPref {
  const cached = memStore.get(flowKey)
  if (cached) return cached
  let loaded: CustomFlowPref = { ...DEFAULT_PREF, mode: defaultMode }
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const raw = window.localStorage.getItem(STORAGE_PREFIX + flowKey)
      if (raw) {
        const parsed = JSON.parse(raw) as Partial<CustomFlowPref>
        loaded = {
          mode: parsed.mode === 'custom' ? 'custom' : 'sequential',
          order: Array.isArray(parsed.order) ? parsed.order.filter((x): x is string => typeof x === 'string') : [],
          hidden: Array.isArray(parsed.hidden) ? parsed.hidden.filter((x): x is string => typeof x === 'string') : [],
        }
      }
    }
  } catch {
    /* ignore storage errors */
  }
  memStore.set(flowKey, loaded)
  return loaded
}

function writeFlowPref(flowKey: string, next: CustomFlowPref): void {
  memStore.set(flowKey, next)
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(STORAGE_PREFIX + flowKey, JSON.stringify(next))
    }
  } catch {
    /* ignore storage errors */
  }
  const set = listeners.get(flowKey)
  if (set) {
    set.forEach((fn) => fn())
  }
}

export function useStepFlowPref(
  flowKey: string,
  defaultMode: StepFlowMode = 'sequential',
): [CustomFlowPref, (updater: CustomFlowPref | ((prev: CustomFlowPref) => CustomFlowPref)) => void] {
  const [pref, setPrefState] = useState<CustomFlowPref>(() => readFlowPref(flowKey, defaultMode))

  useEffect(() => {
    setPrefState(readFlowPref(flowKey, defaultMode))
    let set = listeners.get(flowKey)
    if (!set) {
      set = new Set()
      listeners.set(flowKey, set)
    }
    const sync = () => setPrefState(readFlowPref(flowKey, defaultMode))
    set.add(sync)
    return () => {
      set?.delete(sync)
    }
  }, [flowKey, defaultMode])

  const update = useCallback(
    (updater: CustomFlowPref | ((prev: CustomFlowPref) => CustomFlowPref)) => {
      const cur = readFlowPref(flowKey, defaultMode)
      const next = typeof updater === 'function' ? updater(cur) : updater
      writeFlowPref(flowKey, next)
    },
    [flowKey, defaultMode],
  )

  return [pref, update]
}

export function useStepFlowMode(
  flowKey: string,
  defaultMode: StepFlowMode = 'sequential',
): [StepFlowMode, (mode: StepFlowMode) => void] {
  const [pref, setPref] = useStepFlowPref(flowKey, defaultMode)
  const setMode = useCallback(
    (mode: StepFlowMode) => {
      setPref((prev) => (prev.mode === mode ? prev : { ...prev, mode }))
    },
    [setPref],
  )
  return [pref.mode, setMode]
}

// ---------------- UI 组件 ----------------

export function StepWizardBar<T extends string = string>(props: StepWizardProps<T>) {
  const {
    steps,
    activeId,
    onChange,
    title = '分步操作向导',
    compact = false,
    allowFreeMode = true,
    allowReorder = true,
    flowKey: explicitFlowKey,
    mode: controlledMode,
    onModeChange,
    defaultMode = 'sequential',
    extra,
  } = props

  const flowKey = useMemo(() => deriveFlowKey(steps, explicitFlowKey), [steps, explicitFlowKey])
  const [pref, setPref] = useStepFlowPref(flowKey, defaultMode)
  const [customizerOpen, setCustomizerOpen] = useState(false)

  const effectiveMode: StepFlowMode = allowFreeMode
    ? (controlledMode ?? pref.mode)
    : 'sequential'

  const effectivePref = useMemo<CustomFlowPref>(
    () => ({ ...pref, mode: effectiveMode }),
    [pref, effectiveMode],
  )

  const displaySteps = useMemo(
    () => applyCustomStepOrder(steps, effectivePref, activeId),
    [steps, effectivePref, activeId],
  )

  const resolved = useMemo(
    () => resolveStepAccess(displaySteps, effectiveMode),
    [displaySteps, effectiveMode],
  )

  // 计算自定义编排面板里的完整步骤顺序（含已隐藏的可选步，方便重新勾选）
  const customizerSteps = useMemo(
    () => applyCustomStepOrder(steps, { ...effectivePref, hidden: [] }, activeId),
    [steps, effectivePref, activeId],
  )

  const doneCount = resolved.filter((s) => s.done && (effectiveMode === 'custom' || s.isUnlocked)).length
  const requiredPendingCount = resolved.filter((s) => !s.optional && !s.done).length
  const activeIdx = Math.max(0, resolved.findIndex((s) => s.id === activeId))
  const hasCustomLayout =
    pref.hidden.length > 0 ||
    (pref.order.length > 0 &&
      pref.order.join('|') !== steps.map((s) => s.id).join('|'))

  const switchMode = (nextMode: StepFlowMode) => {
    if (!allowFreeMode) return
    setPref((prev) => ({ ...prev, mode: nextMode }))
    onModeChange?.(nextMode)
    if (nextMode === 'sequential') {
      setCustomizerOpen(false)
    }
  }

  const moveStep = (id: string, delta: -1 | 1) => {
    const baseOrder = customizerSteps.map((s) => s.id as string)
    const idx = baseOrder.indexOf(id)
    const target = idx + delta
    if (idx < 0 || target < 0 || target >= baseOrder.length) return
    const nextOrder = [...baseOrder]
    const [item] = nextOrder.splice(idx, 1)
    nextOrder.splice(target, 0, item)
    setPref((prev) => ({ ...prev, mode: 'custom', order: nextOrder }))
  }

  const toggleOptionalHidden = (id: string) => {
    setPref((prev) => {
      const exists = prev.hidden.includes(id)
      const nextHidden = exists ? prev.hidden.filter((x) => x !== id) : [...prev.hidden, id]
      return { ...prev, mode: 'custom', hidden: nextHidden }
    })
  }

  const resetCustomLayout = () => {
    setPref((prev) => ({ ...prev, order: [], hidden: [] }))
    toast.success('已恢复默认步骤顺序与全部步骤')
  }

  const handleClick = (step: (typeof resolved)[number]) => {
    if (!step.isUnlocked) {
      toast.info(step.effectiveLockReason, { title: '需先完成前置步骤' })
      return
    }
    onChange(step.id)
  }

  return (
    <div
      className={`wiz-bar${compact ? ' is-compact' : ''}${effectiveMode === 'custom' ? ' is-custom-mode' : ''}`}
      role="navigation"
      aria-label={title}
    >
      <div className="wiz-bar-head">
        <div className="wiz-bar-title">
          <span>{title}</span>
          <span className="wiz-bar-progress">
            · 当前第 {activeIdx + 1}/{resolved.length} 步 · 已完成 {doneCount}/{resolved.length}
          </span>
        </div>
        <div className="wiz-bar-actions">
          {extra}
          {allowFreeMode && (
            <div className="wiz-mode-seg" role="group" aria-label="流程操作模式">
              <button
                type="button"
                className={`wiz-mode-btn${effectiveMode === 'sequential' ? ' is-active' : ''}`}
                title="严格按步骤顺序执行：满足前置条件后依次解锁下一步"
                onClick={() => switchMode('sequential')}
              >
                🔒 顺序操作
              </button>
              <button
                type="button"
                className={`wiz-mode-btn${effectiveMode === 'custom' ? ' is-active' : ''}`}
                title="自定义操作模式：可自由直达任意步骤、调整步骤顺序，并实时展示前置条件就绪态"
                onClick={() => switchMode('custom')}
              >
                🎛️ 自定义操作
              </button>
            </div>
          )}
          {allowFreeMode && allowReorder && effectiveMode === 'custom' && steps.length > 1 && (
            <button
              type="button"
              className={`wiz-free-toggle${customizerOpen || hasCustomLayout ? ' is-on' : ''}`}
              title="自定义步骤执行顺序或隐藏可选步骤"
              onClick={() => setCustomizerOpen((v) => !v)}
            >
              ⚙️ 编排{hasCustomLayout ? ' · 已定制' : ''}
            </button>
          )}
        </div>
      </div>

      {/* 自定义操作提示条 */}
      {effectiveMode === 'custom' && (
        <div className="wiz-custom-banner">
          <span>
            🎛️ <strong>自定义操作模式</strong>：已解锁全部步骤自由直达与按需操作
            {requiredPendingCount > 0
              ? `（当前还有 ${requiredPendingCount} 项必选前置待完善，最终提交前补齐即可）`
              : '（全部必选前置条件已就绪 ✓）'}
          </span>
          {hasCustomLayout && (
            <button type="button" className="wiz-inline-link" onClick={resetCustomLayout}>
              ↺ 恢复默认顺序
            </button>
          )}
        </div>
      )}

      {/* 自定义步骤编排抽屉 */}
      {effectiveMode === 'custom' && customizerOpen && allowReorder && (
        <div className="wiz-customizer">
          <div className="wiz-customizer-head">
            <span>⚙️ 自定义步骤顺序与可选步裁剪（仅作用于当前流程的自定义模式）</span>
            <div className="wiz-bar-actions">
              <button type="button" className="wiz-inline-link" onClick={resetCustomLayout}>
                ↺ 恢复默认
              </button>
              <button type="button" className="wiz-inline-link" onClick={() => setCustomizerOpen(false)}>
                收起
              </button>
            </div>
          </div>
          <div className="wiz-customizer-list">
            {customizerSteps.map((s, idx) => {
              const isHidden = Boolean(s.optional && pref.hidden.includes(s.id))
              return (
                <div key={s.id} className={`wiz-customizer-item${isHidden ? ' is-hidden' : ''}`}>
                  <span className="wiz-customizer-idx">{idx + 1}</span>
                  <span className="wiz-customizer-name">
                    {s.title}
                    {s.done ? ' ✓' : ''}
                  </span>
                  <span className="wiz-customizer-tag">
                    {s.optional ? '可选' : '必需'}
                  </span>
                  <div className="wiz-customizer-ops">
                    <button
                      type="button"
                      className="wiz-mini-btn"
                      disabled={idx === 0}
                      title="上移一步"
                      onClick={() => moveStep(s.id, -1)}
                    >
                      ↑
                    </button>
                    <button
                      type="button"
                      className="wiz-mini-btn"
                      disabled={idx === customizerSteps.length - 1}
                      title="下移一步"
                      onClick={() => moveStep(s.id, 1)}
                    >
                      ↓
                    </button>
                    {s.optional && s.id !== activeId && (
                      <button
                        type="button"
                        className="wiz-mini-btn"
                        title={isHidden ? '恢复显示该可选步骤' : '在自定义流程中跳过该可选步骤'}
                        onClick={() => toggleOptionalHidden(s.id)}
                      >
                        {isHidden ? '显示' : '跳过'}
                      </button>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      )}

      <div className="wiz-track">
        {resolved.map((s, idx) => {
          const isActive = s.id === activeId
          const showDone = s.done && (effectiveMode === 'custom' || s.isUnlocked)
          const showCustomWarn = effectiveMode === 'custom' && !s.done && !s.preconditionsMet
          const cls = [
            'wiz-step',
            isActive ? 'is-active' : '',
            showDone ? 'is-done' : '',
            !s.isUnlocked ? 'is-locked' : '',
            showCustomWarn ? 'is-custom-pending' : '',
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
                  <span className="wiz-step-label">{s.title}</span>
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
  /** 与 StepWizardBar 共享流程模式和自定义步骤顺序（缺省自动匹配步骤 ID） */
  flowKey?: string
  /** 受控流程模式 */
  mode?: StepFlowMode
  /** 当前步未完成时的具体引导说明 */
  pendingHint?: string
  /** 当前步已完成时的提示 */
  readyHint?: string
  /** 末步右侧自定义主操作按钮 */
  finishAction?: ReactNode
}

export function StepWizardFooter<T extends string = string>(props: StepWizardFooterProps<T>) {
  const {
    steps,
    activeId,
    onChange,
    flowKey: explicitFlowKey,
    mode: controlledMode,
    pendingHint,
    readyHint,
    finishAction,
  } = props

  const flowKey = useMemo(() => deriveFlowKey(steps, explicitFlowKey), [steps, explicitFlowKey])
  const [pref] = useStepFlowPref(flowKey)
  const effectiveMode: StepFlowMode = controlledMode ?? pref.mode
  const effectivePref = useMemo<CustomFlowPref>(
    () => ({ ...pref, mode: effectiveMode }),
    [pref, effectiveMode],
  )

  const ordered = useMemo(
    () => applyCustomStepOrder(steps, effectivePref, activeId),
    [steps, effectivePref, activeId],
  )
  const resolved = useMemo(
    () => resolveStepAccess(ordered, effectiveMode),
    [ordered, effectiveMode],
  )

  const idx = resolved.findIndex((s) => s.id === activeId)
  if (idx < 0) return null

  const cur = resolved[idx]
  const prev = idx > 0 ? resolved[idx - 1] : null
  const next = idx < resolved.length - 1 ? resolved[idx + 1] : null
  const canGoNext =
    effectiveMode === 'custom'
      ? Boolean(next)
      : Boolean(next && (next.isUnlocked || cur.done || cur.optional))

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
            : effectiveMode === 'custom'
              ? `🎛️ 自定义模式：本步暂未完成（${pendingHint || '可先跳过稍后补齐'}），可直接推进或自由切换步骤`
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
            {effectiveMode === 'custom' && !cur.done
              ? `自由前往：${next.title} →`
              : `下一步：第${idx + 2}步 · ${next.title} →`}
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
