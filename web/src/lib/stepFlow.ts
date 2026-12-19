export type StepFlowMode = 'sequential' | 'custom'

export interface StepAccessCopy {
  stepTag: (n: number, title: string) => string
  lockNeedStep: (step: string) => string
  lockNeedPrev: () => string
}

function defaultStepAccessCopy(): StepAccessCopy {
  let isEn = false
  try {
    isEn = typeof localStorage !== 'undefined' && localStorage.getItem('console.lang') === 'en'
  } catch {
    isEn = false
  }
  if (isEn) {
    return {
      stepTag: (n, title) => `Step ${n} \u00b7 ${title}`,
      lockNeedStep: (step) => `Please complete "${step}" before continuing to this step`,
      lockNeedPrev: () => 'Please complete the preceding steps before continuing',
    }
  }
  return {
    stepTag: (n, title) => `\u7b2c ${n} \u6b65 \u00b7 ${title}`,
    lockNeedStep: (step) => `\u8bf7\u5148\u5b8c\u6210\u300c${step}\u300d\u540e\u518d\u8fdb\u5165\u6b64\u6b65\u9aa4`,
    lockNeedPrev: () => '\u8bf7\u5148\u5b8c\u6210\u524d\u5e8f\u6b65\u9aa4\u540e\u518d\u8fdb\u5165\u6b64\u6b65\u9aa4',
  }
}

export interface CustomFlowPref {
  mode: StepFlowMode
  /** 自定义模式下的步骤顺序（步骤 id 列表） */
  order: string[]
  /** 自定义模式下隐藏的 optional 步骤 id 列表（必需步骤与当前激活步骤不可隐藏） */
  hidden: string[]
}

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
  /** 若为 true，则该步为可选增强步，不阻塞其后的步骤解锁，且在自定义模式下可隐藏跳过 */
  optional?: boolean
  /** 锁定状态下点击/悬浮时展示的明确提示 */
  lockReason?: string
  /** 右侧精简计数徽章，如 "12 条" / "已就绪" */
  badge?: string | number
  /** 前置未满足或当前步骤未完成时提供的一键修复/直达动作 */
  fixAction?: { label: string; onClick: () => void }
}

export function deriveFlowKey(steps: ReadonlyArray<{ id: string }>, explicitKey?: string): string {
  if (explicitKey && explicitKey.trim()) return explicitKey.trim()
  return `auto:${steps.map((s) => s.id).join('|')}`
}

/**
 * 按当前流程模式应用自定义步骤顺序与可选步过滤：
 * - sequential：始终返回原始严格顺序且展示全部步骤；
 * - custom：按用户自定义 order 排列，允许隐藏 optional 步骤（但永不隐藏必需步骤或当前激活步骤）。
 */
export function applyCustomStepOrder<T extends string>(
  steps: WizardStepDef<T>[],
  pref: CustomFlowPref,
  activeId?: T,
): WizardStepDef<T>[] {
  if (pref.mode !== 'custom') return steps

  let ordered = steps
  if (pref.order.length > 0) {
    const byId = new Map(steps.map((s) => [s.id as string, s]))
    const out: WizardStepDef<T>[] = []
    const seen = new Set<string>()
    for (const id of pref.order) {
      const hit = byId.get(id)
      if (hit && !seen.has(id)) {
        out.push(hit)
        seen.add(id)
      }
    }
    for (const s of steps) {
      if (!seen.has(s.id)) out.push(s)
    }
    ordered = out
  }

  if (pref.hidden.length > 0) {
    const hiddenSet = new Set(pref.hidden)
    const filtered = ordered.filter(
      (s) => !s.optional || s.id === activeId || !hiddenSet.has(s.id),
    )
    if (filtered.length > 0) return filtered
  }
  return ordered
}

/** 计算每个步骤是否解锁、前置条件是否就绪及其锁定提示。 */
export function resolveStepAccess<T extends string>(
  steps: WizardStepDef<T>[],
  modeOrFree: boolean | StepFlowMode,
  copy?: StepAccessCopy,
): Array<
  WizardStepDef<T> & {
    isUnlocked: boolean
    preconditionsMet: boolean
    effectiveLockReason: string
    blockingStepId?: T
    effectiveFixAction?: { label: string; onClick: () => void }
  }
> {
  const fmt = copy ?? defaultStepAccessCopy()
  const isCustom = modeOrFree === true || modeOrFree === 'custom'
  let prevReqDone = true
  let firstUnmetTitle = ''
  let firstUnmetId: T | undefined
  let firstUnmetFix: { label: string; onClick: () => void } | undefined
  return steps.map((s, idx) => {
    const explicit = typeof s.unlocked === 'boolean' ? s.unlocked : undefined
    const preconditionsMet = idx === 0 || prevReqDone
    const seqUnlocked = preconditionsMet || s.done
    const isUnlocked = isCustom ? true : (explicit !== undefined ? explicit : seqUnlocked)
    const effectiveLockReason =
      s.lockReason ||
      (firstUnmetTitle
        ? fmt.lockNeedStep(firstUnmetTitle)
        : fmt.lockNeedPrev())
    const blockingStepId = !isUnlocked ? firstUnmetId : undefined
    const effectiveFixAction = s.fixAction || (!isUnlocked ? firstUnmetFix : undefined)

    if (!s.optional && !s.done && !firstUnmetTitle) {
      firstUnmetTitle = fmt.stepTag(idx + 1, s.title)
      firstUnmetId = s.id
      firstUnmetFix = s.fixAction
    }
    if (!s.optional) {
      prevReqDone = prevReqDone && s.done
    }
    return {
      ...s,
      isUnlocked,
      preconditionsMet,
      effectiveLockReason,
      blockingStepId,
      effectiveFixAction,
    }
  })
}
