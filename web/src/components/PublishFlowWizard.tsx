// 全平台统一「4 步发布流程」通用组件（抖音 / 小红书 / B站 / 快手 / 视频号完全一致）。
//
// 支持双模式切换：
//   - 🔒 顺序操作（默认）：严格累积门禁，必须满足第 1 → 2 → 3 → 4 步前置条件后依次解锁；
//   - 🎛️ 自定义操作：可自由跳转/自定义步骤顺序（如先写文案再选素材），顶部实时展示 4 项前置条件核对清单；
//     无论处于何种模式，最终「提交发布」与服务端预检始终强制校验全部 4 项前置条件。
//
// 4 步标准：
//   第 1 步 · 账号与发布形态（绑定本平台有效账号并确定发布形态）
//   第 2 步 · 准备媒体素材（视频/图文/日常素材满足类型与数量要求，且渲染已完成）
//   第 3 步 · 完善文案与合规（标题/正文非空、字数合规、无高危违禁词）
//   第 4 步 · 配置选项并发布（前置条件全检绿勾 + 可见性/定时合法 -> 提交发布）

import { useCallback, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { api } from '../api'
import { t, useLang } from '../i18n'
import { toast } from './Toast'
import {
  applyCustomStepOrder,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowPref,
  type StepFlowMode,
  type WizardStepDef,
} from './StepWizard'
import { Badge, Button, Stack } from './ui'
import { HelpTipPopover } from './HelpTip'

export type PublishFlowStepId = 'account' | 'media' | 'copy' | 'publish'

export interface PublishFlowGateInput {
  platformName: string
  publishTypeLabel: string
  accountReady: boolean
  accountBadge?: string
  accountMissingReason: string
  mediaReady: boolean
  mediaBadge?: string
  mediaMissingReason: string
  copyReady: boolean
  copyBadge?: string
  copyMissingReason: string
  scheduleReady: boolean
  scheduleMissingReason?: string
}

export interface PreflightPayload {
  platform: string
  publish_type: string
  account_id: string
  media_refs: string[]
  cover_ref?: string
  title: string
  content: string
  tags: string[]
  visibility: string
  schedule_at: string
}

interface PreflightStepResult {
  id: PublishFlowStepId
  index: number
  title: string
  done: boolean
  unlocked: boolean
  issues: string[]
}

export interface PreflightResponse {
  ok: boolean
  can_publish: boolean
  first_blocking_step: PublishFlowStepId | null
  steps: PreflightStepResult[]
}

/**
 * 计算 4 步定义：
 * - 每步 `done` 反映该步自身是否就绪（自定义模式下先填文案也能独立亮绿勾）；
 * - `unlocked` 保持严格累积门禁链（顺序模式下任意前置未就绪即锁定其后步骤）；
 * - 第 4 步 `done` 要求全部 4 项前置条件同时满足。
 */
export function buildPublishFlowSteps(g: PublishFlowGateInput): WizardStepDef<PublishFlowStepId>[] {
  const s1Done = Boolean(g.accountReady)
  const s2Done = Boolean(g.mediaReady)
  const s3Done = Boolean(g.copyReady)
  const s2Unlocked = s1Done
  const s3Unlocked = s1Done && s2Done
  const s4Unlocked = s1Done && s2Done && s3Done
  const s4Done = s4Unlocked && Boolean(g.scheduleReady)

  return [
    {
      id: 'account',
      title: t('pubHub.wiz.step1Title'),
      desc: s1Done ? t('pubHub.wiz.step1DescDone', { type: g.publishTypeLabel }) : g.accountMissingReason,
      done: s1Done,
      unlocked: true,
      badge: s1Done ? (g.accountBadge || t('pubHub.wiz.ready')) : t('pubHub.wiz.pendingPrep'),
    },
    {
      id: 'media',
      title: t('pubHub.wiz.step2Title'),
      desc: s2Done ? (g.mediaBadge || t('pubHub.wiz.mediaReady')) : g.mediaMissingReason,
      done: s2Done,
      unlocked: s2Unlocked,
      lockReason: !s1Done ? t('pubHub.wiz.completeStep1', { reason: g.accountMissingReason }) : g.mediaMissingReason,
      badge: s2Done ? (g.mediaBadge || t('pubHub.wiz.ready')) : s2Unlocked ? t('pubHub.wiz.pendingPrep') : t('pubHub.wiz.pendingPrereq'),
    },
    {
      id: 'copy',
      title: t('pubHub.wiz.step3Title'),
      desc: s3Done ? (g.copyBadge || t('pubHub.wiz.copyReady')) : g.copyMissingReason,
      done: s3Done,
      unlocked: s3Unlocked,
      lockReason: !s1Done
        ? t('pubHub.wiz.completeStep1', { reason: g.accountMissingReason })
        : !s2Done
          ? t('pubHub.wiz.completeStep2', { reason: g.mediaMissingReason })
          : g.copyMissingReason,
      badge: s3Done ? (g.copyBadge || t('pubHub.wiz.ready')) : s3Unlocked ? t('pubHub.wiz.pendingEdit') : t('pubHub.wiz.pendingPrereq'),
    },
    {
      id: 'publish',
      title: t('pubHub.wiz.step4Title'),
      desc: s4Done
        ? t('pubHub.wiz.step4DescDone')
        : g.scheduleMissingReason || t('pubHub.wiz.step4DescPending'),
      done: s4Done,
      unlocked: s4Unlocked,
      lockReason: !s1Done
        ? t('pubHub.wiz.completeStep1', { reason: g.accountMissingReason })
        : !s2Done
          ? t('pubHub.wiz.completeStep2', { reason: g.mediaMissingReason })
          : !s3Done
            ? t('pubHub.wiz.completeStep3', { reason: g.copyMissingReason })
            : g.scheduleMissingReason || t('pubHub.wiz.checkOptions'),
      badge: s4Done ? t('pubHub.wiz.canPublish') : s4Unlocked ? t('pubHub.wiz.pendingConfirm') : t('pubHub.wiz.pendingPrereq'),
    },
  ]
}

function getStepStageSubtitle(step: PublishFlowStepId): string {
  if (step === 'account') return t('pubHub.wiz.subAccount')
  if (step === 'media') return t('pubHub.wiz.subMedia')
  if (step === 'copy') return t('pubHub.wiz.subCopy')
  return t('pubHub.wiz.subPublish')
}

export function PublishFlowShell(props: {
  gate: PublishFlowGateInput
  activeStep: PublishFlowStepId
  onStepChange: (step: PublishFlowStepId) => void
  /** 账号池尚在初始化加载时为 true，期间禁止强跳回第 1 步（防止刷新页面误弹回） */
  accountsLoading?: boolean
  flowKey?: string
  topExtra?: ReactNode
  stageActions?: ReactNode
  finishAction?: ReactNode
  preflightPayload?: PreflightPayload
  children: ReactNode
}) {
  const {
    gate,
    activeStep,
    onStepChange,
    accountsLoading = false,
    flowKey: explicitFlowKey,
    topExtra,
    stageActions,
    finishAction,
    preflightPayload,
    children,
  } = props

  const [lang] = useLang()
  const flowKey = explicitFlowKey || `publish:${preflightPayload?.platform || gate.platformName}`
  const [flowPref, setFlowPref] = useStepFlowPref(flowKey, 'sequential')
  const flowMode = flowPref.mode
  const setFlowMode = useCallback(
    (mode: StepFlowMode) => {
      setFlowPref((prev) => (prev.mode === mode ? prev : { ...prev, mode }))
    },
    [setFlowPref],
  )

  const steps = useMemo(() => buildPublishFlowSteps(gate), [gate, lang])
  const [preflightBusy, setPreflightBusy] = useState(false)
  const [preflightRes, setPreflightRes] = useState<PreflightResponse | null>(null)

  // 顺序模式下自动回退门禁：若用户在中途移除账号/素材/文案，不留在已锁定的后续步骤；
  // 账号尚在加载时保留当前步骤（防止刷新页面时因短暂空账号误弹回第 1 步）；
  // 自定义模式下保留用户当前位置，允许自由编辑任意步骤并在顶部核对清单看到缺口。
  const activeDef = steps.find((s) => s.id === activeStep) ?? steps[0]
  const safeStep: PublishFlowStepId = useMemo(() => {
    if (flowMode === 'custom') return activeDef.id
    if (accountsLoading) return activeDef.id
    if (activeDef && activeDef.unlocked !== false) return activeDef.id
    const firstPending = steps.find((s) => !s.done)
    return firstPending ? firstPending.id : 'account'
  }, [activeDef, steps, flowMode, accountsLoading])

  useEffect(() => {
    if (safeStep !== activeStep) {
      onStepChange(safeStep)
    }
  }, [safeStep, activeStep, onStepChange])

  // 切离开第 4 步时清空旧的服务端预检结果
  useEffect(() => {
    if (safeStep !== 'publish') setPreflightRes(null)
  }, [safeStep])

  // 按自定义顺序计算当前实际步骤序号，确保自定义编排后 StageBanner 与核对清单序号同步
  const orderedSteps = useMemo(
    () => applyCustomStepOrder(steps, flowPref, safeStep),
    [steps, flowPref, safeStep],
  )
  const activeIdx = Math.max(0, orderedSteps.findIndex((s) => s.id === safeStep))

  const pendingHint =
    safeStep === 'account'
      ? gate.accountMissingReason
      : safeStep === 'media'
        ? gate.mediaMissingReason
        : safeStep === 'copy'
          ? gate.copyMissingReason
          : gate.scheduleMissingReason || t('pubHub.wiz.verifyOptions')

  const readyHint =
    safeStep === 'account'
      ? t('pubHub.wiz.readyStep1', { type: gate.publishTypeLabel })
      : safeStep === 'media'
        ? t('pubHub.wiz.readyStep2')
        : safeStep === 'copy'
          ? t('pubHub.wiz.readyStep3')
          : t('pubHub.wiz.readyStep4')

  const handleServerPreflight = async () => {
    if (!preflightPayload) return
    setPreflightBusy(true)
    try {
      const r = await api.post<PreflightResponse>('/api/publish/preflight', preflightPayload)
      setPreflightRes(r)
      if (r.can_publish) {
        toast.success(t('pubHub.wiz.serverPassToast'))
      } else {
        const blocker = r.steps.find((s) => !s.done)
        toast.warn(
          blocker?.issues?.[0] || t('pubHub.wiz.serverFailFallback'),
          { title: t('pubHub.wiz.stepFailedTitle', { n: blocker?.index || '?' }) },
        )
      }
    } catch (e) {
      toast.warn(e instanceof Error ? e.message : t('pubHub.wiz.serverReqFailed'))
    } finally {
      setPreflightBusy(false)
    }
  }

  const isPublishStep = safeStep === 'publish'

  return (
    <Stack gap={10}>
      <StepWizardBar
        title={t('pubHub.wiz.barTitle', { platform: gate.platformName })}
        steps={steps}
        activeId={safeStep}
        onChange={onStepChange}
        flowKey={flowKey}
        mode={flowMode}
        onModeChange={setFlowMode}
        allowFreeMode
        extra={topExtra}
      />

      {/* 避免与上方 StepWizardBar 叠加 3 层重复步骤条：
          - 第 1~3 步：极简单行阶段栏，将冗长步骤说明收敛进 [第 N 步 · 标题] 旁的醒目感叹号悬浮窗；
          - 第 4 步（最终发布）：合二为一展示 4 项前置核对清单、感叹号说明与服务端全检入口。 */}
      {isPublishStep ? (
        <div className="wiz-checklist">
          <div className="wiz-checklist-hd">
            <div className="wiz-stage-inline-main">
              <strong style={{ fontSize: 12.5 }}>
                {t('pubHub.wiz.checklistTitle')}
              </strong>
              <HelpTipPopover
                size="sm"
                title={t('pubHub.wiz.stepHeading', { n: activeIdx + 1, title: activeDef.title })}
                content={t('pubHub.wiz.publishHelp', { sub: getStepStageSubtitle('publish') })}
              />
            </div>
            <div className="wiz-bar-actions">
              {stageActions}
              {preflightPayload && (
                <Button size="sm" kind="ghost" busy={preflightBusy} onClick={() => void handleServerPreflight()}>
                  {t('pubHub.wiz.runServerPreflight')}
                </Button>
              )}
            </div>
          </div>
          <div className="wiz-checklist-pills">
            {orderedSteps.map((st, i) => (
              <button
                key={st.id}
                type="button"
                onClick={() => st.id !== safeStep && onStepChange(st.id)}
                className={`wiz-checklist-pill${st.done ? ' is-done' : ''}${st.id === safeStep ? ' is-current' : ''}`}
              >
                <span>{st.done ? '✓' : '⏳'}</span>
                <span>{t('pubHub.wiz.stepItem', { n: i + 1, title: st.title })}</span>
                {st.badge && <Badge tone={st.done ? 'ok' : 'warn'}>{st.badge}</Badge>}
              </button>
            ))}
          </div>
          {preflightRes && (
            <div style={{ fontSize: 12, color: preflightRes.can_publish ? 'var(--ok)' : 'var(--bad)' }}>
              {preflightRes.can_publish
                ? t('pubHub.wiz.serverPassDetail')
                : t('pubHub.wiz.serverBlocked', { msg: preflightRes.steps.find((s) => !s.done)?.issues?.join('; ') || t('pubHub.wiz.returnToFix') })}
            </div>
          )}
        </div>
      ) : (
        <div className="wiz-stage-banner is-inline">
          <div className="wiz-stage-inline-main">
            <span className="wiz-stage-pill">{t('pubHub.wiz.stepHeading', { n: activeIdx + 1, title: activeDef.title })}</span>
            <HelpTipPopover
              size="sm"
              title={t('pubHub.wiz.stepHeading', { n: activeIdx + 1, title: activeDef.title })}
              content={getStepStageSubtitle(safeStep)}
            />
          </div>
          {(stageActions || (flowMode === 'custom' && preflightPayload)) && (
            <div className="wiz-bar-actions">
              {stageActions}
              {flowMode === 'custom' && preflightPayload && (
                <Button size="sm" kind="ghost" busy={preflightBusy} onClick={() => void handleServerPreflight()}>
                  {t('pubHub.wiz.serverPreflightShort')}
                </Button>
              )}
            </div>
          )}
        </div>
      )}

      {!isPublishStep && flowMode === 'custom' && preflightRes && (
        <div style={{ fontSize: 12, color: preflightRes.can_publish ? 'var(--ok)' : 'var(--bad)', paddingInline: 4 }}>
          {preflightRes.can_publish
            ? t('pubHub.wiz.serverPassDetail')
            : t('pubHub.wiz.serverBlocked', { msg: preflightRes.steps.find((s) => !s.done)?.issues?.join('; ') || t('pubHub.wiz.returnToFix') })}
        </div>
      )}

      {children}

      <StepWizardFooter
        steps={steps}
        activeId={safeStep}
        onChange={onStepChange}
        flowKey={flowKey}
        mode={flowMode}
        pendingHint={pendingHint}
        readyHint={readyHint}
        finishAction={finishAction}
      />
    </Stack>
  )
}
