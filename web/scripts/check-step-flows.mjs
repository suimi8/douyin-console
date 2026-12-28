#!/usr/bin/env node
/**
 * 全量化分步流程覆盖与双模式（顺序操作 + 自定义操作）合规审计脚本。
 *
 * 校验项：
 *   1. 全站所有核心交互业务与登录模块均已接入统一 StepWizard / PublishFlowShell 分步向导；
 *   2. 任意模块不得硬编码禁用自定义操作（allowFreeMode={false}）；
 *   3. StepWizard.tsx 必须向所有用户开放「顺序操作 / 自定义操作」切换与步骤编排，且 Footer 同步响应；
 *   4. PublishFlowWizard.tsx 必须支持 sequential / custom 双模式并在 custom 模式下解除强跳回退。
 */
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const WEB_ROOT = fileURLToPath(new URL('..', import.meta.url))
const SRC_DIR = join(WEB_ROOT, 'src')

const REQUIRED_WORKFLOWS = [
  // 一、登录与账号绑定（全平台）
  { group: '登录与账号绑定', file: 'pages/Login.tsx', label: 'SaaS 账号登录 / 注册向导', pattern: /StepWizardBar/ },
  { group: '登录与账号绑定', file: 'components/QrLogin.tsx', label: '抖音 APP 扫码登录向导', pattern: /StepWizardBar/ },
  { group: '登录与账号绑定', file: 'components/XhsAccountLoginPanel.tsx', label: '小红书 XYS_ 协议扫码与体检向导', pattern: /StepWizardBar/ },
  { group: '登录与账号绑定', file: 'pages/Accounts.tsx', label: '全平台 Cookie 导入与账号绑定向导', pattern: /StepWizardBar/ },

  // 二、多平台内容发布（5 平台统一 4 步）
  { group: '多平台发布流程', file: 'components/DouyinPublishPanel.tsx', label: '抖音视频/图文/日常发布流程', pattern: /PublishFlowShell/ },
  { group: '多平台发布流程', file: 'components/XhsStudioPanel.tsx', label: '小红书图文/视频笔记发布流程', pattern: /PublishFlowShell/ },
  { group: '多平台发布流程', file: 'components/GenericPlatformPublishFlow.tsx', label: 'B站 / 快手 / 视频号通用发布流程', pattern: /PublishFlowShell/ },

  // 三、AI 反代网关集群（4 通道 + 统一聚合）
  { group: 'AI 反代网关中心', file: 'pages/UnifiedProxyWorkbench.tsx', label: '统一多模型聚合反代工作台', pattern: /StepWizardBar/ },
  { group: 'AI 反代网关中心', file: 'pages/ClaudeProxyWorkbench.tsx', label: 'Claude 反代网关工作台', pattern: /StepWizardBar/ },
  { group: 'AI 反代网关中心', file: 'pages/MistralProxyWorkbench.tsx', label: 'Mistral 反代网关工作台', pattern: /StepWizardBar/ },
  { group: 'AI 反代网关中心', file: 'pages/DeepSeekProxyWorkbench.tsx', label: 'DeepSeek 反代网关工作台', pattern: /StepWizardBar/ },
  { group: 'AI 反代网关中心', file: 'pages/MuseProxyWorkbench.tsx', label: 'Muse 多模态反代网关工作台', pattern: /StepWizardBar/ },

  // 四、内容采集、创作辅助与洞察报告
  { group: '内容创作与解析', file: 'pages/Parse.tsx', label: '抖音视频/图文解析向导', pattern: /StepWizardBar/ },
  { group: '内容创作与解析', file: 'pages/UserBatch.tsx', label: '主页批量采集向导', pattern: /StepWizardBar/ },
  { group: '内容创作与解析', file: 'pages/PlatformWorkbench.tsx', label: '多平台链接解析向导', pattern: /StepWizardBar/ },
  { group: '内容创作与解析', file: 'components/MuseOneClickCard.tsx', label: 'Muse 一键生成图文/视频向导', pattern: /StepWizardBar/ },
  { group: '内容创作与解析', file: 'components/XhsDiscoverTab.tsx', label: '小红书爆文雷达与协议截流向导', pattern: /StepWizardBar/ },
  { group: '内容创作与解析', file: 'components/XhsCoverMaker.tsx', label: '3:4 封面工坊向导', pattern: /StepWizardBar/ },
  { group: '内容创作与解析', file: 'pages/AIReports.tsx', label: 'AI 带货复盘报告生成向导', pattern: /StepWizardBar/ },
  { group: '内容创作与解析', file: 'pages/AutoEditWorkbench.tsx', label: 'AI 自动剪辑工坊', pattern: /StepWizardBar/ },
  { group: '内容创作与解析', file: 'components/AutoEditAutopilotTab.tsx', label: '全自动 AI 剪辑流水线总控台', pattern: /StepWizardBar/ },
  { group: '内容创作与解析', file: 'components/AutoEditMotionTab.tsx', label: 'AI 动效科普视频工厂向导', pattern: /StepWizardBar/ },

  // 五、直播监控、录制与带货互动
  { group: '直播与带货运营', file: 'pages/Rooms.tsx', label: '直播采集房间配置向导', pattern: /StepWizardBar/ },
  { group: '直播与带货运营', file: 'pages/Live.tsx', label: '直播间监控控制台向导', pattern: /StepWizardBar/ },
  { group: '直播与带货运营', file: 'pages/Recordings.tsx', label: '直播自动录制向导', pattern: /StepWizardBar/ },
  { group: '直播与带货运营', file: 'components/LiveCartRanker.tsx', label: '直播小黄车带货排行向导', pattern: /StepWizardBar/ },
  { group: '直播与带货运营', file: 'components/DanmakuLotteryView.tsx', label: '弹幕福袋与主播抽奖向导', pattern: /StepWizardBar/ },

  // 六、私域互动、获客外呼与插件安全安装
  { group: '互动获客与插件', file: 'pages/IM.tsx', label: '私信会话、五道闸门与自动回复向导', pattern: /StepWizardBar/ },
  { group: '互动获客与插件', file: 'pages/CommentAI.tsx', label: '自有视频评论 AI 回复向导', pattern: /StepWizardBar/ },
  { group: '互动获客与插件', file: 'components/OtherVideoCommentFlow.tsx', label: '他人视频批量截流评论向导', pattern: /StepWizardBar/ },
  { group: '互动获客与插件', file: 'components/AudienceMessengerTab.tsx', label: '观众批量私信触达向导', pattern: /StepWizardBar/ },
  { group: '互动获客与插件', file: 'pages/LeadGrowthCenter.tsx', label: '线索雷达获客闭环向导', pattern: /StepWizardBar/ },
  { group: '互动获客与插件', file: 'pages/OutboundCenter.tsx', label: 'AI 语音外呼全流程向导', pattern: /StepWizardBar/ },
  { group: '互动获客与插件', file: 'pages/Plugins.tsx', label: '插件市场安全审计与安装向导', pattern: /StepWizardBar/ },
]

let failed = 0
let covered = 0
let dualModeOk = 0

console.log('=== 全量化分步流程与双模式（顺序 / 自定义）检测 ===')

// 核心引擎自检
const stepWizardSrc = readFileSync(join(SRC_DIR, 'components', 'StepWizard.tsx'), 'utf8')
const publishFlowSrc = readFileSync(join(SRC_DIR, 'components', 'PublishFlowWizard.tsx'), 'utf8')

const engineChecks = [
  {
    name: 'StepWizardBar 开放全员「顺序操作 / 自定义操作」切换（不限管理员）',
    ok:
      stepWizardSrc.includes('顺序操作') &&
      stepWizardSrc.includes('自定义操作') &&
      !stepWizardSrc.includes('effectiveFreeMode = showDetails'),
  },
  {
    name: 'StepWizardBar 支持自定义步骤顺序编排与恢复默认',
    ok: stepWizardSrc.includes('applyCustomStepOrder') && stepWizardSrc.includes('moveStep'),
  },
  {
    name: 'StepWizardFooter 同步响应自定义模式（不硬编码 false）',
    ok: !stepWizardSrc.includes('resolveStepAccess(steps, false)'),
  },
  {
    name: 'PublishFlowShell 支持顺序与自定义双模式（不再硬编码 allowFreeMode={false}）',
    ok:
      !publishFlowSrc.includes('allowFreeMode={false}') &&
      publishFlowSrc.includes("flowMode === 'custom'"),
  },
]

for (const chk of engineChecks) {
  console.log(`${chk.ok ? 'PASS' : 'FAIL'} [核心引擎] ${chk.name}`)
  if (!chk.ok) failed++
}

for (const item of REQUIRED_WORKFLOWS) {
  const full = join(SRC_DIR, item.file)
  if (!existsSync(full)) {
    console.log(`FAIL [${item.group}] ${item.file} 文件不存在`)
    failed++
    continue
  }
  const src = readFileSync(full, 'utf8')
  const hasWizard = item.pattern.test(src)
  const hardDisabledFree = /allowFreeMode\s*=\s*\{\s*false\s*\}/.test(src)
  if (hasWizard) covered++
  if (hasWizard && !hardDisabledFree) dualModeOk++
  const ok = hasWizard && !hardDisabledFree
  if (!ok) failed++
  console.log(
    `${ok ? 'PASS' : 'FAIL'} [${item.group}] ${item.label} (${item.file}) | wizard=${hasWizard} dualMode=${!hardDisabledFree}`,
  )
}

console.log(
  `\nSUMMARY: workflows=${covered}/${REQUIRED_WORKFLOWS.length}, dualMode=${dualModeOk}/${REQUIRED_WORKFLOWS.length}, engine=${engineChecks.filter((c) => c.ok).length}/${engineChecks.length}, failed=${failed}`,
)

if (failed > 0) {
  process.exitCode = 1
}
