import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react'
import { useAuth } from '../AuthContext'
import { t, useLang } from '../i18n'
import { Button } from './ui'
import { HelpTipPopover } from './HelpTip'
import { toast } from './Toast'
import {
  applyCustomStepOrder,
  deriveFlowKey,
  resolveStepAccess,
  type CustomFlowPref,
  type StepAccessCopy,
  type StepFlowMode,
  type WizardStepDef,
} from '../lib/stepFlow'

const WIZARD_STEP_COPY: StepAccessCopy = {
  stepTag: (n, title) => t('shell.wizard.stepTag', { n, title }),
  lockNeedStep: (step) => t('shell.wizard.lockNeedStep', { step }),
  lockNeedPrev: () => t('shell.wizard.lockNeedPrev'),
}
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

function scopedFlowKey(tenantId: string, flowKey: string): string {
  const scope = (tenantId || 'guest').trim() || 'guest'
  return `${scope}::${flowKey}`
}

function readFlowPref(scopedKey: string, defaultMode: StepFlowMode = 'sequential'): CustomFlowPref {
  const cached = memStore.get(scopedKey)
  if (cached) return cached
  let loaded: CustomFlowPref = { ...DEFAULT_PREF, mode: defaultMode }
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const raw = window.localStorage.getItem(STORAGE_PREFIX + scopedKey)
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
  memStore.set(scopedKey, loaded)
  return loaded
}

function writeFlowPref(scopedKey: string, next: CustomFlowPref): void {
  memStore.set(scopedKey, next)
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(STORAGE_PREFIX + scopedKey, JSON.stringify(next))
    }
  } catch {
    /* ignore storage errors */
  }
  const set = listeners.get(scopedKey)
  if (set) {
    set.forEach((fn) => fn())
  }
}

export function useStepFlowPref(
  flowKey: string,
  defaultMode: StepFlowMode = 'sequential',
): [CustomFlowPref, (updater: CustomFlowPref | ((prev: CustomFlowPref) => CustomFlowPref)) => void] {
  const { user } = useAuth()
  const tenantId = user?.id ? String(user.id) : 'guest'
  const scopedKey = useMemo(() => scopedFlowKey(tenantId, flowKey), [tenantId, flowKey])
  const [pref, setPrefState] = useState<CustomFlowPref>(() => readFlowPref(scopedKey, defaultMode))

  useEffect(() => {
    setPrefState(readFlowPref(scopedKey, defaultMode))
    let set = listeners.get(scopedKey)
    if (!set) {
      set = new Set()
      listeners.set(scopedKey, set)
    }
    const sync = () => setPrefState(readFlowPref(scopedKey, defaultMode))
    set.add(sync)
    return () => {
      set?.delete(sync)
    }
  }, [scopedKey, defaultMode])

  const update = useCallback(
    (updater: CustomFlowPref | ((prev: CustomFlowPref) => CustomFlowPref)) => {
      const cur = readFlowPref(scopedKey, defaultMode)
      const next = typeof updater === 'function' ? updater(cur) : updater
      writeFlowPref(scopedKey, next)
    },
    [scopedKey, defaultMode],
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
    title,
    compact = false,
    allowFreeMode = true,
    allowReorder = true,
    flowKey: explicitFlowKey,
    mode: controlledMode,
    onModeChange,
    defaultMode = 'sequential',
    extra,
  } = props

  const [lang] = useLang()
  const resolvedTitle = title ?? t('shell.wizard.defaultTitle')
  const { user } = useAuth()
  const tenantId = user?.id ? String(user.id) : 'guest'
  const flowKey = useMemo(() => deriveFlowKey(steps, explicitFlowKey), [steps, explicitFlowKey])
  const collapsedKey = `ui.stepFlow.collapsed.${tenantId}.${flowKey}`
  const [pref, setPref] = useStepFlowPref(flowKey, defaultMode)
  const [customizerOpen, setCustomizerOpen] = useState(false)
  const [collapsed, setCollapsed] = useState<boolean>(() => {
    try {
      return typeof window !== 'undefined' && window.localStorage?.getItem(collapsedKey) === '1'
    } catch {
      return false
    }
  })

  useEffect(() => {
    try {
      setCollapsed(typeof window !== 'undefined' && window.localStorage?.getItem(collapsedKey) === '1')
    } catch {
      setCollapsed(false)
    }
  }, [collapsedKey])
  const [lockedNotice, setLockedNotice] = useState<{
    reason: string
    blockingStepId?: T
    fixAction?: { label: string; onClick: () => void }
  } | null>(null)

  const toggleCollapsed = () => {
    setCollapsed((prev) => {
      const next = !prev
      try {
        window.localStorage?.setItem(collapsedKey, next ? '1' : '0')
      } catch {
        /* ignore */
      }
      return next
    })
  }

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
    () => resolveStepAccess(displaySteps, effectiveMode, WIZARD_STEP_COPY),
    [displaySteps, effectiveMode, lang],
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
    toast.success(t('shell.wizard.resetToast'))
  }

  const handleClick = (step: (typeof resolved)[number]) => {
    if (!step.isUnlocked) {
      setLockedNotice({
        reason: step.effectiveLockReason,
        blockingStepId: step.blockingStepId,
        fixAction: step.effectiveFixAction,
      })
      toast.info(step.effectiveLockReason, { title: t('shell.wizard.needPrevTitle') })
      return
    }
    setLockedNotice(null)
    onChange(step.id)
  }

  const activeStep = resolved[activeIdx]

  return (
    <div
      className={`wiz-bar${compact ? ' is-compact' : ''}${effectiveMode === 'custom' ? ' is-custom-mode' : ''}${collapsed ? ' is-collapsed' : ''}`}
      role="navigation"
      aria-label={resolvedTitle}
    >
      <div className="wiz-bar-head">
        <div className="wiz-bar-title">
          <span>{resolvedTitle}</span>
          <span className="wiz-bar-progress">
            {collapsed && activeStep
              ? t('shell.wizard.progressStepCollapsed', { cur: activeIdx + 1, total: resolved.length, title: activeStep.title })
              : t('shell.wizard.progressStep', { cur: activeIdx + 1, total: resolved.length })}
            {' '}{t('shell.wizard.progressDone', { done: doneCount, total: resolved.length })}
          </span>
        </div>
        <div className="wiz-bar-actions">
          {extra}
          {allowFreeMode && (
            // 顺序操作 / 自定义操作 双模式切换
            <div className="wiz-mode-seg" role="group" aria-label={t('shell.wizard.modeGroupAria')}>
              <button
                type="button"
                className={`wiz-mode-btn${effectiveMode === 'sequential' ? ' is-active' : ''}`}
                title={t('shell.wizard.modeSequentialTitle')}
                onClick={() => switchMode('sequential')}
              >
                {t('shell.wizard.modeSequential')}
              </button>
              <button
                type="button"
                className={`wiz-mode-btn${effectiveMode === 'custom' ? ' is-active' : ''}`}
                title={t('shell.wizard.modeCustomTitle')}
                onClick={() => switchMode('custom')}
              >
                {t('shell.wizard.modeCustom')}
              </button>
            </div>
          )}
          {allowFreeMode && allowReorder && effectiveMode === 'custom' && steps.length > 1 && (
            <button
              type="button"
              className={`wiz-free-toggle${customizerOpen || hasCustomLayout ? ' is-on' : ''}`}
              title={t('shell.wizard.reorderTitle')}
              onClick={() => setCustomizerOpen((v) => !v)}
            >
              {hasCustomLayout ? t('shell.wizard.reorderCustomized') : t('shell.wizard.reorder')}
            </button>
          )}
          <button
            type="button"
            className="wiz-free-toggle"
            title={collapsed ? t('shell.wizard.expandTitle') : t('shell.wizard.collapseTitle')}
            aria-expanded={!collapsed}
            onClick={toggleCollapsed}
          >
            {collapsed ? t('shell.wizard.expand') : t('shell.wizard.collapse')}
          </button>
        </div>
      </div>

      {/* 自定义操作提示条 */}
      {effectiveMode === 'custom' && (
        <div className="wiz-custom-banner">
          <span>
            🎛️ <strong>{t('shell.wizard.customBannerLead')}</strong>
            {requiredPendingCount > 0
              ? t('shell.wizard.customBannerPending', { count: requiredPendingCount })
              : t('shell.wizard.customBannerReady')}
          </span>
          {hasCustomLayout && (
            <button type="button" className="wiz-inline-link" onClick={resetCustomLayout}>
              {t('shell.wizard.restoreDefaultOrder')}
            </button>
          )}
        </div>
      )}

      {/* 自定义步骤编排抽屉 */}
      {effectiveMode === 'custom' && customizerOpen && allowReorder && (
        <div className="wiz-customizer">
          <div className="wiz-customizer-head">
            <span>{t('shell.wizard.customizerHeading')}</span>
            <div className="wiz-bar-actions">
              <button type="button" className="wiz-inline-link" onClick={resetCustomLayout}>
                {t('shell.wizard.restoreDefault')}
              </button>
              <button type="button" className="wiz-inline-link" onClick={() => setCustomizerOpen(false)}>
                {t('shell.wizard.collapseShort')}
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
                    {s.optional ? t('shell.wizard.tagOptional') : t('shell.wizard.tagRequired')}
                  </span>
                  <div className="wiz-customizer-ops">
                    <button
                      type="button"
                      className="wiz-mini-btn"
                      disabled={idx === 0}
                      title={t('shell.wizard.moveUp')}
                      onClick={() => moveStep(s.id, -1)}
                    >
                      ↑
                    </button>
                    <button
                      type="button"
                      className="wiz-mini-btn"
                      disabled={idx === customizerSteps.length - 1}
                      title={t('shell.wizard.moveDown')}
                      onClick={() => moveStep(s.id, 1)}
                    >
                      ↓
                    </button>
                    {s.optional && s.id !== activeId && (
                      <button
                        type="button"
                        className="wiz-mini-btn"
                        title={isHidden ? t('shell.wizard.showStepTitle') : t('shell.wizard.skipStepTitle')}
                        onClick={() => toggleOptionalHidden(s.id)}
                      >
                        {isHidden ? t('shell.wizard.showStep') : t('shell.wizard.skipStep')}
                      </button>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {!collapsed && (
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
      )}

      {/* 前置未满足一键修复引导条 */}
      {lockedNotice && (
        <div className="wiz-fix-banner" role="status">
          <span>⚠️ {lockedNotice.reason}</span>
          <div className="wiz-bar-actions">
            {lockedNotice.fixAction ? (
              <Button
                size="sm"
                kind="primary"
                onClick={() => {
                  const fn = lockedNotice.fixAction?.onClick
                  setLockedNotice(null)
                  fn?.()
                }}
              >
                {lockedNotice.fixAction.label}
              </Button>
            ) : lockedNotice.blockingStepId ? (
              <Button
                size="sm"
                kind="primary"
                onClick={() => {
                  const target = lockedNotice.blockingStepId
                  setLockedNotice(null)
                  if (target) onChange(target)
                }}
              >
                {t('shell.wizard.goPrevStep')}
              </Button>
            ) : null}
            <button
              type="button"
              className="wiz-inline-link"
              onClick={() => setLockedNotice(null)}
            >
              {t('shell.wizard.gotIt')}
            </button>
          </div>
        </div>
      )}

      {/* 当前步骤未完成且提供快捷修复入口时的轻量引导 */}
      {!lockedNotice && activeStep && !activeStep.done && activeStep.fixAction && (
        <div className="wiz-fix-banner is-hint" role="status">
          <span>💡 {activeStep.desc || t('shell.wizard.stepIncomplete', { title: activeStep.title })}</span>
          <Button size="sm" kind="primary" onClick={activeStep.fixAction.onClick}>
            {activeStep.fixAction.label}
          </Button>
        </div>
      )}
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

  const [lang] = useLang()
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
    () => resolveStepAccess(ordered, effectiveMode, WIZARD_STEP_COPY),
    [ordered, effectiveMode, lang],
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
            {t('shell.wizard.prevBtn', { title: prev.title })}
          </Button>
        )}
        <span className={`wiz-footer-hint ${cur.done ? 'is-ready' : 'is-waiting'}`}>
          {cur.done
            ? `✓ ${readyHint || t('shell.wizard.readyDefault')}`
            : effectiveMode === 'custom'
              ? t('shell.wizard.customFooterPending', { hint: pendingHint || t('shell.wizard.customPendingDefault') })
              : `⏳ ${pendingHint || (next ? next.effectiveLockReason : t('shell.wizard.waitingDefault'))}`}
        </span>
      </div>
      <div className="wiz-footer-right">
        {next ? (
          <Button
            size="sm"
            kind="primary"
            disabled={!canGoNext}
            title={!canGoNext ? next.effectiveLockReason : t('shell.wizard.nextBtnTitle', { n: idx + 2, title: next.title })}
            onClick={() => {
              if (!canGoNext) {
                toast.info(next.effectiveLockReason, { title: t('shell.wizard.finishCurrentTitle') })
                return
              }
              onChange(next.id)
            }}
          >
            {effectiveMode === 'custom' && !cur.done
              ? t('shell.wizard.freeNextBtn', { title: next.title })
              : t('shell.wizard.nextBtn', { n: idx + 2, title: next.title })}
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
  useLang()
  const hasActions = Boolean(props.actions)
  return (
    <div
      className="wiz-stage-banner"
      style={!hasActions ? { padding: '6px 12px' } : undefined}
    >
      <div className="wiz-stage-banner-title">
        <span>{t('shell.wizard.stageNum', { n: props.stepNumber })}</span>
        <span>·</span>
        <span>{props.title}</span>
        {props.subtitle && (
          <HelpTipPopover
            size="sm"
            title={t('shell.wizard.stepTag', { n: props.stepNumber, title: props.title })}
            content={props.subtitle}
          />
        )}
      </div>
      {props.actions && <div className="wiz-bar-actions">{props.actions}</div>}
    </div>
  )
}

export default StepWizardBar
