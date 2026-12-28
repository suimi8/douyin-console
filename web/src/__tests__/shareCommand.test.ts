import assert from 'node:assert/strict'
import { ApiError } from '../api'
import { setLang } from '../i18n'
import {
  isShareCommandReason,
  isUnrecognizedInput,
  isValidDeviceId,
  maskDeviceId,
  normalizeDeviceId,
  shareCommandFailure,
  shareCommandReasonText,
} from '../lib/shareCommand'

const HAS_CJK = /[\u4e00-\u9fff]/
const MISSING = /文案缺失|missing translation/
/** device_id 的边界：15 位与 20 位都合法，再短一位或再长一位都不合法。 */
const MIN_DEVICE_ID = '1'.repeat(15)
const MAX_DEVICE_ID = '2'.repeat(20)
const NOT_COMMAND_REASONS = [
  'unrecognized_input',
  'short_url_unresolved',
  'short_url_redirect',
  'multi_detail_empty',
  'upstream_error',
  'web_login_invalid',
  'COMMAND_INVALID',
  'command_invalid ',
  '',
  null,
  undefined,
  42,
  {},
]

export function checkShareCommandCases(): number {
  let passed = 0

  try {
    // 1. 每个口令原因码在两种语言里都有标题和建议，且都不是缺键占位
    const reasons = ['command_not_found', 'command_not_configured', 'command_invalid',
      'command_device_rejected', 'command_unreachable', 'share_command_unresolved',
      'share_command_search_blocked']
    const seen = new Map<string, { message: string; hint: string }>()
    setLang('zh')
    for (const rc of reasons) {
      assert.equal(isShareCommandReason(rc), true)
      const text = shareCommandReasonText(rc)
      assert.ok(text, `zh text missing for ${rc}`)
      assert.ok(text.message.length > 0 && text.hint.length > 0)
      assert.ok(!MISSING.test(text.message + text.hint), `zh missing key for ${rc}`)
      assert.ok(HAS_CJK.test(text.message), `zh title should be Chinese: ${rc}`)
      seen.set(rc, text)
    }
    passed += reasons.length

    setLang('en')
    for (const rc of reasons) {
      const text = shareCommandReasonText(rc)
      assert.ok(text, `en text missing for ${rc}`)
      assert.ok(!MISSING.test(text.message + text.hint), `en missing key for ${rc}`)
      assert.ok(!HAS_CJK.test(text.message + text.hint), `en text should not contain Chinese: ${rc}`)
      const zh = seen.get(rc)
      assert.ok(zh)
      assert.notEqual(text.message, zh.message)
      assert.notEqual(text.hint, zh.hint)
    }
    passed += reasons.length

    // 2. 不同原因码的标题互不相同（不能都落到同一条兜底文案上）
    const titles = new Set(Array.from(seen.values()).map((x) => x.message))
    assert.equal(titles.size, reasons.length)
    passed++

    // 3. 不是口令原因的码一律不认
    for (const rc of NOT_COMMAND_REASONS) {
      assert.equal(isShareCommandReason(rc), false, `should not be a command reason: ${String(rc)}`)
      assert.equal(shareCommandReasonText(rc), null)
      passed++
    }

    // 4. 从接口错误里取口令失败信息（后端 502 的 detail 是 {code, reason_code, …}）
    setLang('zh')
    const detail = {
      code: 'SHARE_COMMAND_UNRESOLVED',
      reason_code: 'command_not_configured',
      error: '口令精确解析尚未启用',
      hint: '管理员请配置 device_id',
    }
    const err = new ApiError(502, detail.error, ['error: x', 'hint: y'], 'server', detail, 'SHARE_COMMAND_UNRESOLVED')
    const failure = shareCommandFailure(err)
    assert.ok(failure)
    assert.equal(failure.reasonCode, 'command_not_configured')
    assert.equal(failure.message, seen.get('command_not_configured')?.message)
    passed++

    // 英文模式下拿到的是英文文案
    setLang('en')
    const enFailure = shareCommandFailure(err)
    assert.ok(enFailure)
    assert.ok(!HAS_CJK.test(enFailure.message + enFailure.hint))
    passed++

    // code 对但原因码不认识 / code 不对 / 根本不是 ApiError：都不当作口令失败
    const oddDetail = { code: 'SHARE_COMMAND_UNRESOLVED', reason_code: 'something_new' }
    assert.equal(
      shareCommandFailure(new ApiError(502, 'x', [], 'server', oddDetail, 'SHARE_COMMAND_UNRESOLVED')),
      null,
    )
    assert.equal(shareCommandFailure(new ApiError(502, 'x', [], 'server', 'plain text')), null)
    assert.equal(shareCommandFailure(new ApiError(502, 'x', [], 'server', { code: 'OTHER', reason_code: 'command_invalid' }, 'OTHER')), null)
    assert.equal(shareCommandFailure(new Error('boom')), null)
    assert.equal(shareCommandFailure(null), null)
    assert.equal(shareCommandFailure(undefined), null)
    passed += 6

    // 5. device_id：15-20 位数字
    assert.equal(normalizeDeviceId(' 1234 5678 9012 3456 '), '1234567890123456')
    assert.equal(normalizeDeviceId('1234567890123456\n'), '1234567890123456')
    assert.equal(normalizeDeviceId(''), '')
    assert.equal(isValidDeviceId(normalizeDeviceId(' 1234 5678 9012 3456 ')), true)
    assert.equal(isValidDeviceId(MIN_DEVICE_ID), true)
    assert.equal(isValidDeviceId(MAX_DEVICE_ID), true)
    for (const bad of ['1'.repeat(14), '1'.repeat(21), '12345678901234ab', '123456789012345 ', '', '０'.repeat(16), '1234567890123456.0']) {
      assert.equal(isValidDeviceId(bad), false, `should be invalid: ${JSON.stringify(bad)}`)
    }
    passed += 12

    // 6. 后端判定「既不是作品链接、也不像口令分享」的纯文本（400 + {code: "INPUT_UNRECOGNIZED"}）
    const unrecognized = new ApiError(
      400,
      '无法识别作品 ID',
      ['error: 无法识别作品 ID', 'hint: 请粘贴作品链接、分享文案（含口令）或纯数字 aweme_id', 'code=INPUT_UNRECOGNIZED'],
      'validation',
      { code: 'INPUT_UNRECOGNIZED', reason_code: 'unrecognized_input', error: '无法识别作品 ID', hint: '…' },
      'INPUT_UNRECOGNIZED',
    )
    assert.equal(isUnrecognizedInput(unrecognized), true)
    // 其它错误（包括口令失败、同样带 reason_code 的别的错误、普通 Error）都不算
    assert.equal(isUnrecognizedInput(err), false)
    assert.equal(isUnrecognizedInput(new ApiError(400, 'x', [], 'validation', { reason_code: 'unrecognized_input' })), false)
    assert.equal(isUnrecognizedInput(new ApiError(400, 'x', [], 'validation', { code: 'INPUT_UNRECOGNIZED' })), true)
    assert.equal(isUnrecognizedInput(new Error('INPUT_UNRECOGNIZED')), false)
    assert.equal(isUnrecognizedInput(null), false)
    assert.equal(isUnrecognizedInput(undefined), false)
    passed += 7

    // 7. 页面只回显首尾各 4 位
    assert.equal(maskDeviceId('1234567890123456'), '1234…3456')
    assert.equal(maskDeviceId('12345678'), '••••')
    assert.equal(maskDeviceId('123456789'), '1234…6789')
    assert.equal(maskDeviceId(''), '')
    assert.ok(!maskDeviceId(MAX_DEVICE_ID).includes(MAX_DEVICE_ID))
    passed += 5
  } finally {
    setLang('zh')
  }

  return passed
}
