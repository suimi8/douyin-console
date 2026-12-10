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

import { useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { api } from '../api'
import { toast } from './Toast'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from './StepWizard'
import { Badge, Button, Stack } from './ui'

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
      title: '账号与发布形态',
      desc: s1Done ? `${g.publishTypeLabel} · 账号已就绪` : g.accountMissingReason,
      done: s1Done,
      unlocked: true,
      badge: s1Done ? (g.accountBadge || '已就绪') : '待准备',
    },
    {
      id: 'media',
      title: '准备媒体素材',
      desc: s2Done ? (g.mediaBadge || '素材已就绪') : g.mediaMissingReason,
      done: s2Done,
      unlocked: s2Unlocked,
      lockReason: !s1Done ? `请先完成第 1 步：${g.accountMissingReason}` : g.mediaMissingReason,
      badge: s2Done ? (g.mediaBadge || '已就绪') : s2Unlocked ? '待准备' : '待前置',
    },
    {
      id: 'copy',
      title: '完善文案与合规',
      desc: s3Done ? (g.copyBadge || '文案合规已就绪') : g.copyMissingReason,
      done: s3Done,
      unlocked: s3Unlocked,
      lockReason: !s1Done
        ? `请先完成第 1 步：${g.accountMissingReason}`
        : !s2Done
          ? `请先完成第 2 步：${g.mediaMissingReason}`
          : g.copyMissingReason,
      badge: s3Done ? (g.copyBadge || '已就绪') : s3Unlocked ? '待完善' : '待前置',
    },
    {
      id: 'publish',
      title: '配置选项并发布',
      desc: s4Done
        ? '全部前置条件通过，可立即发布'
        : g.scheduleMissingReason || '核对前置清单与发布选项后提交',
      done: s4Done,
      unlocked: s4Unlocked,
      lockReason: !s1Done
        ? `请先完成第 1 步：${g.accountMissingReason}`
        : !s2Done
          ? `请先完成第 2 步：${g.mediaMissingReason}`
          : !s3Done
            ? `请先完成第 3 步：${g.copyMissingReason}`
            : g.scheduleMissingReason || '请检查发布选项',
      badge: s4Done ? '可发布' : s4Unlocked ? '待确认' : '待前置',
    },
  ]
}

const STEP_STAGE_SUBTITLES: Record<PublishFlowStepId, string> = {
  account: '确认本平台发布账号已绑定有效登录态，并选定本次发布形态（顺序模式下未绑定账号不可进入下一步）',
  media: '从全平台统一素材库选用、本地上传或使用 Muse 一键生成所需视频/图片素材',
  copy: '填写或 AI 生成标题、正文与话题标签，并通过广告法违禁词合规体检（高危风险词需清零才可发布）',
  publish: '核对全部前置条件绿勾清单，配置可见性、定时与权限后正式提交发布',
}

export function PublishFlowShell(props: {
  gate: PublishFlowGateInput
  activeStep: PublishFlowStepId
  onStepChange: (step: PublishFlowStepId) => void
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
    flowKey: explicitFlowKey,
    topExtra,
    stageActions,
    finishAction,
    preflightPayload,
    children,
  } = props

  const flowKey = explicitFlowKey || `publish:${preflightPayload?.platform || gate.platformName}`
  const [flowMode, setFlowMode] = useStepFlowMode(flowKey, 'sequential')

  const steps = useMemo(() => buildPublishFlowSteps(gate), [gate])
  const [preflightBusy, setPreflightBusy] = useState(false)
  const [preflightRes, setPreflightRes] = useState<PreflightResponse | null>(null)

  // 顺序模式下自动回退门禁：若用户在中途移除账号/素材/文案，不留在已锁定的后续步骤；
  // 自定义模式下保留用户当前位置，允许自由编辑任意步骤并在顶部核对清单看到缺口。
  const activeDef = steps.find((s) => s.id === activeStep) ?? steps[0]
  const safeStep: PublishFlowStepId = useMemo(() => {
    if (flowMode === 'custom') return activeDef.id
    if (activeDef && activeDef.unlocked !== false) return activeDef.id
    const firstPending = steps.find((s) => !s.done)
    return firstPending ? firstPending.id : 'account'
  }, [activeDef, steps, flowMode])

  useEffect(() => {
    if (safeStep !== activeStep) {
      onStepChange(safeStep)
    }
  }, [safeStep, activeStep, onStepChange])

  // 切离开第 4 步时清空旧的服务端预检结果
  useEffect(() => {
    if (safeStep !== 'publish') setPreflightRes(null)
  }, [safeStep])

  const activeIdx = Math.max(0, steps.findIndex((s) => s.id === safeStep))
  const curStep = steps[activeIdx]

  const pendingHint =
    safeStep === 'account'
      ? gate.accountMissingReason
      : safeStep === 'media'
        ? gate.mediaMissingReason
        : safeStep === 'copy'
          ? gate.copyMissingReason
          : gate.scheduleMissingReason || '请核对发布选项'

  const readyHint =
    safeStep === 'account'
      ? `账号与「${gate.publishTypeLabel}」形态已就绪，点击进入第 2 步准备素材`
      : safeStep === 'media'
        ? '媒体素材已满足要求，点击进入第 3 步完善文案与合规'
        : safeStep === 'copy'
          ? '标题、正文与合规校验已通过，点击进入第 4 步最终发布'
          : '4 项前置条件全部绿灯，可正式提交发布'

  const handleServerPreflight = async () => {
    if (!preflightPayload) return
    setPreflightBusy(true)
    try {
      const r = await api.post<PreflightResponse>('/api/publish/preflight', preflightPayload)
      setPreflightRes(r)
      if (r.can_publish) {
        toast.success('服务端 4 步前置门禁全检通过，可以安全发布！')
      } else {
        const blocker = r.steps.find((s) => !s.done)
        toast.warn(
          blocker?.issues?.[0] || '存在未通过的前置校验项，请按提示完善',
          { title: `第 ${blocker?.index || '?'} 步未通过` },
        )
      }
    } catch (e) {
      toast.warn(e instanceof Error ? e.message : '服务端前置校验请求失败')
    } finally {
      setPreflightBusy(false)
    }
  }

  const showChecklist = safeStep === 'publish' || flowMode === 'custom'

  return (
    <Stack gap={12}>
      <StepWizardBar
        title={`${gate.platformName}发布流程（支持顺序 / 自定义）`}
        steps={steps}
        activeId={safeStep}
        onChange={onStepChange}
        flowKey={flowKey}
        mode={flowMode}
        onModeChange={setFlowMode}
        allowFreeMode
        extra={topExtra}
      />

      <StepStageBanner
        stepNumber={activeIdx + 1}
        title={curStep.title}
        subtitle={STEP_STAGE_SUBTITLES[safeStep]}
        actions={stageActions}
      />

      {/* 第 4 步或自定义模式顶部：4 项前置条件实时汇总核对条 + 服务端全检 */}
      {showChecklist && (
        <div
          style={{
            padding: '10px 14px',
            borderRadius: 12,
            background: 'var(--bg2)',
            border: '1px solid var(--line)',
            display: 'flex',
            flexDirection: 'column',
            gap: 8,
          }}
        >
          <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
            <strong style={{ fontSize: 13 }}>
              ✅ 发布前置条件实时核对清单（点击任意项直达对应步骤）
            </strong>
            {preflightPayload && (
              <Button size="sm" kind="ghost" busy={preflightBusy} onClick={() => void handleServerPreflight()}>
                🔍 执行服务端前置全检
              </Button>
            )}
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {steps.map((st, i) => (
              <button
                key={st.id}
                type="button"
                onClick={() => st.id !== safeStep && onStepChange(st.id)}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 6,
                  padding: '5px 10px',
                  borderRadius: 999,
                  border: '1px solid var(--line)',
                  background: st.done ? 'rgba(16,185,129,0.1)' : 'rgba(245,158,11,0.1)',
                  color: st.done ? '#059669' : '#d97706',
                  fontSize: 12,
                  fontWeight: 600,
                  cursor: st.id !== safeStep ? 'pointer' : 'default',
                }}
              >
                <span>{st.done ? '✓' : '⏳'}</span>
                <span>第{i + 1}步 {st.title}</span>
                {st.badge && <Badge tone={st.done ? 'ok' : 'warn'}>{st.badge}</Badge>}
              </button>
            ))}
          </div>
          {preflightRes && (
            <div style={{ fontSize: 12, color: preflightRes.can_publish ? '#059669' : '#dc2626' }}>
              {preflightRes.can_publish
                ? '✓ 服务端全量校验通过：账号归属、租户素材文件、标题字数、违禁词与定时窗口均合法。'
                : `⚠️ 服务端校验拦截：${
                    preflightRes.steps.find((s) => !s.done)?.issues?.join('；') || '请返回对应步骤修正'
                  }`}
            </div>
          )}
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
