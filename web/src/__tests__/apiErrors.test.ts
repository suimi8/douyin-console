import { ApiError, assertOk, localizeApiError } from '../api'
import { setLang, t } from '../i18n'

const HAS_CJK = /[\u4e00-\u9fff]/

function assertEq(actual: unknown, expected: unknown, label: string): void {
  if (actual !== expected) {
    throw new Error(`apiErrors test failed [${label}]: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`)
  }
}

export function checkApiErrorCases(): number {
  let count = 0
  const check = (actual: unknown, expected: unknown, label: string) => {
    assertEq(actual, expected, label)
    count++
  }

  try {
    // 1. 中文模式保持原 detail
    setLang('zh')
    check(localizeApiError('额度已用尽', 'QUOTA_EXCEEDED', 429), '额度已用尽', 'zh-keeps-detail')
    const zhErr = new ApiError(403, '无权访问', ['无权访问'], 'blocked', { error_code: 'ADMIN_REQUIRED' })
    check(zhErr.message, '无权访问', 'zh-api-error-keeps-detail')
    check(zhErr.code, 'ADMIN_REQUIRED', 'zh-api-error-extracts-code')

    // 2. 英文模式：按 error_code 精准映射
    setLang('en')
    const patScoped = localizeApiError('PAT 缺少访问该接口所需的权限域: im:write', 'PAT_SCOPE_DENIED', 403)
    check(patScoped, t('apiErr.code.PAT_SCOPE_DENIED_WITH_SCOPE', { scope: 'im:write' }), 'en-pat-scope-with-var')
    check(HAS_CJK.test(patScoped), false, 'en-pat-scope-no-cjk')

    const codeCases: Array<[string, string]> = [
      ['PAT_ENDPOINT_FORBIDDEN', 'apiErr.code.PAT_ENDPOINT_FORBIDDEN'],
      ['FEATURE_LOCKED_BATCH_SCRAPE', 'apiErr.code.FEATURE_LOCKED_BATCH_SCRAPE'],
      ['FEATURE_LOCKED_FUTURE_ITEM', 'apiErr.code.FEATURE_LOCKED'],
      ['QUOTA_EXCEEDED', 'apiErr.code.QUOTA_EXCEEDED'],
      ['TOKEN_EXPIRED', 'apiErr.code.TOKEN_EXPIRED'],
      ['UNAUTHORIZED', 'apiErr.code.UNAUTHORIZED'],
      ['FORBIDDEN', 'apiErr.code.FORBIDDEN'],
      ['RATE_LIMITED', 'apiErr.code.RATE_LIMITED'],
      ['ACCOUNT_OFFLINE', 'apiErr.code.ACCOUNT_OFFLINE'],
      ['ADMIN_REQUIRED', 'apiErr.code.ADMIN_REQUIRED'],
    ]
    for (const [code, key] of codeCases) {
      const got = localizeApiError('原始中文错误', code, 403)
      check(got, t(key), `en-code-${code}`)
      check(HAS_CJK.test(got), false, `en-code-${code}-no-cjk`)
    }

    // 3. 英文模式：按高频中文报错关键词/正则映射
    check(localizeApiError('用户名或密码错误'), t('apiErr.msg.invalidCredentials'), 'en-pattern-creds')
    check(localizeApiError('访问太频繁，请稍后再试'), t('apiErr.code.RATE_LIMITED'), 'en-pattern-rate')
    check(
      localizeApiError('error: 账号 Cookie 已失效，请重新扫码'),
      `error: ${t('apiErr.msg.cookieExpired')}`,
      'en-pattern-labeled',
    )

    // 4. 未命中保留原文，纯英文原样保留
    check(localizeApiError('未知自定义排查码 X-999'), '未知自定义排查码 X-999', 'en-unmatched-preserves')
    check(localizeApiError('Upstream gateway reset'), 'Upstream gateway reset', 'en-english-preserves')

    // 5. ApiError 自动本地化 + assertOk 上下文前缀保留
    const enErr = new ApiError(403, '账号离线', ['账号离线'], 'blocked', { error_code: 'ACCOUNT_OFFLINE' })
    check(enErr.message, t('apiErr.code.ACCOUNT_OFFLINE'), 'en-api-error-auto-localize')
    check(enErr.errors[0], t('apiErr.code.ACCOUNT_OFFLINE'), 'en-api-error-errors-localize')

    let caughtMsg = ''
    let caughtCode = ''
    try {
      assertOk({ ok: false, error: '额度已用尽', error_code: 'QUOTA_EXCEEDED' }, 'Export')
    } catch (e) {
      if (e instanceof ApiError) {
        caughtMsg = e.message
        caughtCode = e.code || ''
      }
    }
    check(caughtMsg, `Export: ${t('apiErr.code.QUOTA_EXCEEDED')}`, 'en-assertOk-preserves-ctx')
    check(caughtCode, 'QUOTA_EXCEEDED', 'en-assertOk-preserves-code')
  } finally {
    setLang('zh')
  }

  return count
}
