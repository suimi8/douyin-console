// 抖音口令（App「分享 → 复制口令」）解析的前端纯函数。
//
// 后端把口令交给抖音服务端精确翻译成作品（console/platforms/douyin_command.py）。
// 两条通道都没有解析出作品时，/api/video/detail 返回 502，detail 形如
//   {code: "SHARE_COMMAND_UNRESOLVED", reason_code: "command_not_configured", error, hint}
// error / hint 是后端的中文说明；这里按 reason_code 给出中 / 英双语文案。
// 解析页把所有不带链接的文本都当作分享文案送给这个接口；后端判定它既不是链接、也不像
// 口令分享时返回 400 + {code: "INPUT_UNRECOGNIZED"}（见 isUnrecognizedInput）。
// 设备号只由管理员在解析页配置（平台独立配置 platforms.douyin.command_device_id）。

import { t } from '../i18n'

/** reason_code → [标题键, 建议键...]；顺序即展示顺序。 */
const REASON_TEXT: Record<string, [string, ...string[]]> = {
  command_not_found: ['parse.cmd.err.notFound', 'parse.cmd.hint.copyAgain'],
  command_not_configured: ['parse.cmd.err.notConfigured', 'parse.cmd.hint.admin'],
  command_invalid: ['parse.cmd.err.invalid', 'parse.cmd.hint.copyAgain'],
  command_device_rejected: ['parse.cmd.err.deviceRejected', 'parse.cmd.hint.replaceDevice'],
  command_unreachable: ['parse.cmd.err.unreachable', 'parse.cmd.hint.retry'],
  // 没有配置设备号或接口不可达时，后端会退回按标题搜索反查；下面两种是反查也没有结果。
  share_command_unresolved: [
    'parse.cmd.err.unresolved',
    'parse.cmd.hint.copyAgain',
    'parse.cmd.hint.admin',
  ],
  share_command_search_blocked: [
    'parse.cmd.err.searchBlocked',
    'parse.cmd.hint.retry',
    'parse.cmd.hint.admin',
  ],
}

/** 这个原因码是否属于「口令没有解析出作品」。 */
export function isShareCommandReason(reasonCode: unknown): boolean {
  return typeof reasonCode === 'string' && Object.prototype.hasOwnProperty.call(REASON_TEXT, reasonCode)
}

/** 口令失败的标题与建议（按当前语言）；不是口令原因时返回 null。 */
export function shareCommandReasonText(
  reasonCode: unknown,
): { message: string; hint: string } | null {
  if (!isShareCommandReason(reasonCode)) return null
  const [titleKey, ...hintKeys] = REASON_TEXT[reasonCode as string]
  const hint = hintKeys.map((key) => t(key)).filter(Boolean).join(' ')
  return { message: t(titleKey), hint }
}

/** 从 ApiError 里取口令失败信息；不是口令失败（或后端没给原因码）时返回 null。 */
export function shareCommandFailure(
  error: unknown,
): { reasonCode: string; message: string; hint: string } | null {
  const code = (error as { code?: unknown } | null)?.code
  if (code !== 'SHARE_COMMAND_UNRESOLVED') return null
  const reasonCode = (error as { detail?: { reason_code?: unknown } | null } | null)?.detail
    ?.reason_code
  const text = shareCommandReasonText(reasonCode)
  return text ? { reasonCode: String(reasonCode), ...text } : null
}

/**
 * 后端判定这段文本既不是作品链接、也不像口令分享（400 + {code: "INPUT_UNRECOGNIZED"}）。
 *
 * 解析页把所有不带链接的文本都交给后端判断是不是口令分享（包裹符与提示语由抖音服务端
 * 下发、会变化，前端不自己枚举），所以需要认下这个判定，按「没识别出作品」提示。
 */
export function isUnrecognizedInput(error: unknown): boolean {
  return (error as { code?: unknown } | null)?.code === 'INPUT_UNRECOGNIZED'
}

/** 用户输入的设备号：去掉首尾空白与分隔用空白，其余字符原样保留以便校验时报错。 */
export function normalizeDeviceId(raw: string): string {
  return String(raw ?? '').replace(/\s+/g, '')
}

/** 抖音 App 的 device_id：15-20 位数字。 */
export function isValidDeviceId(value: string): boolean {
  return /^\d{15,20}$/.test(value)
}

/** 页面上只回显首尾各 4 位；更短的值完全不回显。 */
export function maskDeviceId(value: string): string {
  const v = String(value ?? '')
  if (v.length <= 8) return v ? '••••' : ''
  return `${v.slice(0, 4)}…${v.slice(-4)}`
}
