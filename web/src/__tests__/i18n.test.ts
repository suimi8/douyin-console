import { getLang, hasKey, MERGED, setLang, t } from '../i18n'

function assertEq(actual: unknown, expected: unknown, label: string): void {
  if (actual !== expected) {
    throw new Error(`i18n test failed [${label}]: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`)
  }
}

export function checkI18nCases(): number {
  const originalLang = getLang()
  const templateKey = '__i18n_regression_template__'
  let count = 0
  const check = (actual: unknown, expected: unknown, label: string) => {
    assertEq(actual, expected, label)
    count++
  }

  try {
    for (const lang of ['zh', 'en'] as const) {
      setLang(lang)
      check(getLang(), lang, `${lang}-snapshot`)
      check(t('common.refresh'), MERGED[lang]['common.refresh'], `${lang}-translation`)
      check(hasKey('common.refresh'), true, `${lang}-registered-key`)
      check(t('im.thread.statusCode', { code: 0 }), MERGED[lang]['im.thread.statusCode'].replace('{code}', '0'), `${lang}-zero-value`)

      const literal = "$&-$`-$'-{other}"
      check(t('im.thread.statusCode', { code: literal }), MERGED[lang]['im.thread.statusCode'].replace('{code}', () => literal), `${lang}-literal-replacement`)
      check(
        t(templateKey, { first: '{second}', second: '$&', zero: 0, none: null }, '{first}/{second}/{first}/{zero}/{none}/{unset}'),
        '{second}/$&/{second}/0//{unset}',
        `${lang}-single-pass-placeholders`,
      )
      check(t(templateKey, undefined, 'Fallback {untouched}'), 'Fallback {untouched}', `${lang}-fallback`)
      check(t(templateKey, { code: undefined }, '[{code}]'), '[]', `${lang}-undefined-value`)

      const inherited: Record<string, string> = Object.create({ inherited: 'must not be inserted' })
      inherited.own = 'literal'
      check(t(templateKey, inherited, '{own}/{inherited}'), 'literal/{inherited}', `${lang}-own-variables-only`)
      for (const key of ['toString', 'constructor', '__proto__']) {
        check(hasKey(key), false, `${lang}-no-prototype-key-${key}`)
        check(t(key, undefined, 'Safe fallback'), 'Safe fallback', `${lang}-prototype-fallback-${key}`)
      }
    }
    check(
      JSON.stringify(Object.keys(MERGED.zh).sort()),
      JSON.stringify(Object.keys(MERGED.en).sort()),
      'merged-dictionaries-have-both-languages',
    )
  } finally {
    setLang(originalLang)
  }
  return count
}
