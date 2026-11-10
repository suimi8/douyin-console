#!/usr/bin/env node
// i18n 静态门禁：A 缺键 / B 单侧键 / C1 纯英文标签 / C2 后端字段缺标签 / D 占位符不一致。
// 零第三方依赖；只读；输出顺序稳定（全部 sort）。
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { dirname, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

const WEB_ROOT = resolve(fileURLToPath(new URL('..', import.meta.url)))
const DEFAULT_REPO_ROOT = dirname(WEB_ROOT)

const EXIT_OK = 0
const EXIT_FAIL = 1
const EXIT_ERROR = 2

const EXPECTED_CATEGORIES = 12
const EXPECTED_VISIBLE = 171

// C1 品牌 / 单位 / 技术常量白名单（整值命中时豁免，不含任何中文标签）。
const C1_ALLOW = new Set([
  'AI',
  'DeepSeek',
  'FULL_HD1',
  'GB',
  'HD1',
  'JSON',
  'MB',
  'PII',
  'QPS',
  'SD1',
  'SD2',
  'SSRF',
  'URL',
  'User-Agent',
  'Web',
  'WebSocket',
  'hook',
  'prompt',
  'provider',
  'tokens',
  'uid',
])

const C1_PURE_EN = /^[A-Za-z0-9_ .()\-,/%-]+$/
const T_CALL = /\bt\(\s*(['"])([^'"{}`]+)\1/g
const PLACEHOLDER = /\{(\w+)\}/g

const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0)

function parseArgs(argv) {
  const opts = { json: false, selfTest: false, noD: false, root: null }
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]
    if (arg === '--json') opts.json = true
    else if (arg === '--self-test') opts.selfTest = true
    else if (arg === '--no-d') opts.noD = true
    else if (arg === '--root') {
      opts.root = argv[i + 1]
      i++
    } else if (arg.startsWith('--root=')) {
      opts.root = arg.slice('--root='.length)
    }
  }
  return opts
}

function makeLineIndex(text) {
  const starts = [0]
  for (let i = 0; i < text.length; i++) if (text[i] === '\n') starts.push(i + 1)
  return (idx) => {
    let lo = 0
    let hi = starts.length - 1
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1
      if (starts[mid] <= idx) lo = mid
      else hi = mid - 1
    }
    return lo + 1
  }
}

function readQuoted(text, start) {
  const quote = text[start]
  let i = start + 1
  let out = ''
  while (i < text.length) {
    const ch = text[i]
    if (ch === '\\') {
      out += text[i + 1] ?? ''
      i += 2
      continue
    }
    if (ch === quote) return { value: out, end: i + 1 }
    out += ch
    i++
  }
  return { value: out, end: i }
}

// 跳过空白 / JS 注释 / Python `#` 注释，返回下一个有效字符下标。
function skipTrivia(text, i) {
  for (;;) {
    while (i < text.length && /\s/.test(text[i])) i++
    if (text[i] === '/' && text[i + 1] === '/') {
      while (i < text.length && text[i] !== '\n') i++
      continue
    }
    if (text[i] === '/' && text[i + 1] === '*') {
      i += 2
      while (i < text.length && !(text[i] === '*' && text[i + 1] === '/')) i++
      i += 2
      continue
    }
    if (text[i] === '#') {
      while (i < text.length && text[i] !== '\n') i++
      continue
    }
    return i
  }
}

// 解析 `dict(zh, en)` 式对象：只收集当前对象顶层（depth==1）的键值对。
function parseObjectAt(text, openIdx, lineOf) {
  const pairs = []
  let i = openIdx
  let depth = 0
  while (i < text.length) {
    const ch = text[i]
    if (ch === '/' || ch === '#') {
      const next = skipTrivia(text, i)
      if (next !== i) {
        i = next
        continue
      }
    }
    if (ch === '{' || ch === '[') {
      depth++
      i++
      continue
    }
    if (ch === '}' || ch === ']') {
      depth--
      i++
      if (depth === 0) return { pairs, end: i }
      continue
    }
    if (ch === "'" || ch === '"' || ch === '`') {
      const keyToken = readQuoted(text, i)
      const line = lineOf(i)
      const after = skipTrivia(text, keyToken.end)
      if (text[after] === ':') {
        const valueStart = skipTrivia(text, after + 1)
        const vch = text[valueStart]
        if (depth === 1 && (vch === "'" || vch === '"' || vch === '`')) {
          const valueToken = readQuoted(text, valueStart)
          pairs.push({ key: keyToken.value, value: valueToken.value, line })
          i = valueToken.end
          continue
        }
      }
      i = keyToken.end
      continue
    }
    i++
  }
  return { pairs, end: i }
}

function parseDictModule(text) {
  const lineOf = makeLineIndex(text)
  const dictIdx = text.indexOf('dict(')
  if (dictIdx < 0) return null
  const openZh = text.indexOf('{', dictIdx)
  if (openZh < 0) return null
  const zh = parseObjectAt(text, openZh, lineOf)
  const openEn = text.indexOf('{', zh.end)
  if (openEn < 0) return null
  const en = parseObjectAt(text, openEn, lineOf)
  return { zh: zh.pairs, en: en.pairs }
}

function parseLabelSection(text) {
  const lineOf = makeLineIndex(text)
  const marker = /export\s+const\s+(FIELD_LABELS|FIELD_LABELS_EN)\b[^=]*=\s*\{/g
  const out = { FIELD_LABELS: [], FIELD_LABELS_EN: [] }
  let m
  while ((m = marker.exec(text)) !== null) {
    const openIdx = m.index + m[0].length - 1
    out[m[1]] = parseObjectAt(text, openIdx, lineOf).pairs
  }
  return out
}

function parsePythonCategories(text) {
  const lineOf = makeLineIndex(text)
  const head = /^CATEGORIES\b[^\n]*=\s*\[/m.exec(text)
  if (!head) return []
  const rest = text.slice(head.index)
  const close = rest.indexOf('\n]')
  const block = close < 0 ? rest : rest.slice(0, close)
  const re = /"key"\s*:\s*"([^"]+)"/g
  const items = []
  let m
  while ((m = re.exec(block)) !== null) {
    items.push({ key: m[1], line: lineOf(head.index + m.index) })
  }
  return items
}

function parsePythonDefaults(text) {
  const lineOf = makeLineIndex(text)
  const head = /^DEFAULTS\b[^\n]*=\s*\{/m.exec(text)
  if (!head) return []
  const openIdx = head.index + head[0].length - 1
  const categories = []
  let current = null
  let depth = 0
  let i = openIdx
  while (i < text.length) {
    const ch = text[i]
    if (ch === '/' || ch === '#') {
      const next = skipTrivia(text, i)
      if (next !== i) {
        i = next
        continue
      }
    }
    if (ch === '{' || ch === '[') {
      depth++
      i++
      continue
    }
    if (ch === '}' || ch === ']') {
      depth--
      i++
      if (depth === 0) break
      continue
    }
    if (ch === "'" || ch === '"') {
      const keyToken = readQuoted(text, i)
      const line = lineOf(i)
      const after = skipTrivia(text, keyToken.end)
      if (text[after] === ':') {
        const valueStart = skipTrivia(text, after + 1)
        if (depth === 1) {
          current = { key: keyToken.value, line, fields: [] }
          categories.push(current)
          i = keyToken.end
          continue
        }
        if (depth === 2 && current) {
          // 与 as_panel 同规则：dict 值不是面板字段；列表 / 标量都是。
          if (text[valueStart] !== '{') current.fields.push({ key: keyToken.value, line })
          i = keyToken.end
          continue
        }
      }
      i = keyToken.end
      continue
    }
    i++
  }
  return categories
}

function collectSourceFiles(dir, out) {
  for (const name of readdirSync(dir).sort(cmpStr)) {
    if (name === 'node_modules' || name === 'dist' || name.startsWith('.')) continue
    const full = join(dir, name)
    if (statSync(full).isDirectory()) {
      collectSourceFiles(full, out)
      continue
    }
    if (name.endsWith('.ts') || name.endsWith('.tsx')) out.push(full)
  }
  return out
}

function toRel(abs, base) {
  return relative(base, abs).split(sep).join('/')
}

function placeholdersOf(value) {
  const set = new Set()
  let m
  PLACEHOLDER.lastIndex = 0
  while ((m = PLACEHOLDER.exec(value)) !== null) set.add(m[1])
  return [...set].sort(cmpStr)
}

function checkMissingKeys(sources, zhKeys, enKeys) {
  return sources
    .filter((s) => !zhKeys.has(s.key) && !enKeys.has(s.key))
    .sort((a, b) => cmpStr(a.key, b.key) || cmpStr(a.file, b.file) || a.line - b.line)
}

function checkOneSided(zhEntries, enEntries) {
  const zhMap = new Map()
  const enMap = new Map()
  for (const e of zhEntries) if (!zhMap.has(e.key)) zhMap.set(e.key, e)
  for (const e of enEntries) if (!enMap.has(e.key)) enMap.set(e.key, e)
  const items = []
  for (const [key, e] of zhMap) {
    if (!enMap.has(key)) items.push({ key, side: 'zh', file: e.file, line: e.line })
  }
  for (const [key, e] of enMap) {
    if (!zhMap.has(key)) items.push({ key, side: 'en', file: e.file, line: e.line })
  }
  return items.sort((a, b) => cmpStr(a.key, b.key) || cmpStr(a.side, b.side) || cmpStr(a.file, b.file) || a.line - b.line)
}

function checkPureEnglishLabels(entries) {
  return entries
    .filter((e) => C1_PURE_EN.test(e.value) && !C1_ALLOW.has(e.value.trim()))
    .map((e) => ({ key: e.key, value: e.value, file: e.file, line: e.line }))
    .sort((a, b) => cmpStr(a.key, b.key) || a.line - b.line)
}

function checkPlaceholders(zhEntries, enEntries) {
  const zhMap = new Map()
  const enMap = new Map()
  for (const e of zhEntries) if (!zhMap.has(e.key)) zhMap.set(e.key, e)
  for (const e of enEntries) if (!enMap.has(e.key)) enMap.set(e.key, e)
  const items = []
  for (const [key, zh] of zhMap) {
    const en = enMap.get(key)
    if (!en) continue
    const zhPh = placeholdersOf(zh.value)
    const enPh = placeholdersOf(en.value)
    if (zhPh.join('|') !== enPh.join('|')) {
      items.push({ key, zh: zhPh, en: enPh, file: zh.file, line: zh.line })
    }
  }
  return items.sort((a, b) => cmpStr(a.key, b.key))
}

function runAudit(repoRoot) {
  const webRoot = join(repoRoot, 'web')
  const srcDir = join(webRoot, 'src')
  const i18nDir = join(srcDir, 'i18n')
  const settingsPy = join(repoRoot, 'console', 'settings.py')
  const sharedTs = join(srcDir, 'components', 'settings', 'shared.ts')

  for (const [label, p] of [
    ['web/src', srcDir],
    ['web/src/i18n', i18nDir],
    ['console/settings.py', settingsPy],
  ]) {
    if (!existsSync(p)) {
      return { error: `E_MISSING_INPUT: ${label} not found under ${repoRoot}` }
    }
  }

  const zhEntries = []
  const enEntries = []
  for (const name of readdirSync(i18nDir).sort(cmpStr)) {
    if (!name.endsWith('.ts')) continue
    const file = join(i18nDir, name)
    const text = readFileSync(file, 'utf8')
    const parsed = parseDictModule(text)
    if (!parsed) continue
    const rel = toRel(file, repoRoot)
    for (const p of parsed.zh) zhEntries.push({ key: p.key, value: p.value, file: rel, line: p.line })
    for (const p of parsed.en) enEntries.push({ key: p.key, value: p.value, file: rel, line: p.line })
  }

  const zhKeys = new Set(zhEntries.map((e) => e.key))
  const enKeys = new Set(enEntries.map((e) => e.key))

  const sources = []
  for (const file of collectSourceFiles(srcDir, []).sort(cmpStr)) {
    const text = readFileSync(file, 'utf8')
    const lineOf = makeLineIndex(text)
    const rel = toRel(file, repoRoot)
    let m
    T_CALL.lastIndex = 0
    while ((m = T_CALL.exec(text)) !== null) {
      sources.push({ key: m[2], file: rel, line: lineOf(m.index) })
    }
  }

  const labels = existsSync(sharedTs) ? parseLabelSection(readFileSync(sharedTs, 'utf8')) : { FIELD_LABELS: [], FIELD_LABELS_EN: [] }
  const sharedRel = toRel(sharedTs, repoRoot)
  const addFile = (entries) => entries.map((e) => ({ ...e, file: sharedRel }))
  const zhLabels = addFile(labels.FIELD_LABELS)
  const enLabels = addFile(labels.FIELD_LABELS_EN)

  const pyText = readFileSync(settingsPy, 'utf8')
  const catDefs = parsePythonCategories(pyText)
  const defaultCats = parsePythonDefaults(pyText)
  const catKeys = catDefs.map((c) => c.key)
  const catSet = new Set(catKeys)
  const settingsRel = toRel(settingsPy, repoRoot)
  const visible = []
  for (const cat of defaultCats) {
    if (!catSet.has(cat.key)) continue
    for (const f of cat.fields) visible.push({ path: `${cat.key}.${f.key}`, file: settingsRel, line: f.line })
  }
  visible.sort((a, b) => cmpStr(a.path, b.path))
  const visiblePaths = new Set(visible.map((v) => v.path))
  const zhLabelKeys = new Set(zhLabels.map((e) => e.key))
  const enLabelKeys = new Set(enLabels.map((e) => e.key))
  const missingZh = visible.filter((v) => !zhLabelKeys.has(v.path))
  const missingEn = visible.filter((v) => !enLabelKeys.has(v.path))

  const A = checkMissingKeys(sources, zhKeys, enKeys)
  const B = checkOneSided(zhEntries, enEntries)
  const C1 = checkPureEnglishLabels(zhLabels)
  const C2 = {
    categories: catKeys.length,
    visible: visiblePaths.size,
    missing_zh: missingZh,
    missing_en: missingEn,
  }
  const D = checkPlaceholders(zhEntries, enEntries)

  return { A, B, C1, C2, D }
}


function runSelfTest() {
  const cases = []

  const dictSrc = [
    'export const X = dict(',
    '  {',
    "    'nav.a': '导航 {n}',",
    '  },',
    '  {',
    "    'nav.a': 'Nav {n}',",
    '  },',
    ')',
  ].join('\n')
  const parsed = parseDictModule(dictSrc)
  cases.push({
    name: 'A-missing-key',
    ok: !!parsed && checkMissingKeys([{ key: 'no.such', file: 'x.ts', line: 3 }], new Set(parsed.zh.map((p) => p.key)), new Set(parsed.en.map((p) => p.key))).length === 1,
  })
  cases.push({
    name: 'B-one-sided-key',
    ok: !!parsed && checkOneSided([{ key: 'nav.a', value: 'x', file: 'x.ts', line: 2 }], []).length === 1,
  })
  cases.push({
    name: 'C1-pure-english-label',
    ok: checkPureEnglishLabels([{ key: 'record.auto', value: 'Auto Record', file: 's.ts', line: 1 }]).length === 1,
  })
  cases.push({
    name: 'D-placeholder-mismatch',
    ok:
      checkPlaceholders(
        [{ key: 'x', value: '共 {n} 条', file: 'x.ts', line: 1 }],
        [{ key: 'x', value: 'Total {count}', file: 'x.ts', line: 2 }],
      ).length === 1,
  })

  const failed = cases.filter((c) => !c.ok)
  if (failed.length > 0) {
    console.error(`self-test: ${cases.length - failed.length}/${cases.length} passed`)
    for (const c of failed) console.error(`  FAIL ${c.name}`)
    return EXIT_FAIL
  }
  console.log(`self-test: ${cases.length}/${cases.length} passed`)
  return EXIT_OK
}

function printHuman(result, repoRoot) {
  const lines = []
  lines.push(`i18n audit @ ${repoRoot}`)
  lines.push(`A t-missing: ${result.A.length}`)
  for (const i of result.A) lines.push(`  ${i.file}:${i.line}  ${i.key}`)
  lines.push(`B one-side: ${result.B.length}`)
  for (const i of result.B) lines.push(`  ${i.file}:${i.line}  ${i.key} (${i.side} only)`)
  lines.push(`C1 label-pure-en: ${result.C1.length}`)
  for (const i of result.C1) lines.push(`  ${i.file}:${i.line}  ${i.key} = ${JSON.stringify(i.value)}`)
  lines.push(
    `C2 label-missing: ${result.C2.missing_zh.length}/${result.C2.missing_en.length} (missing_zh=${result.C2.missing_zh.length}, missing_en=${result.C2.missing_en.length}, visible=${result.C2.visible}, categories=${result.C2.categories})`,
  )
  for (const i of result.C2.missing_zh) lines.push(`  ${i.file}:${i.line}  ${i.path}  (zh)`)
  for (const i of result.C2.missing_en) lines.push(`  ${i.file}:${i.line}  ${i.path}  (en)`)
  lines.push(`D placeholder-mismatch: ${result.D.length}`)
  for (const i of result.D) lines.push(`  ${i.file}:${i.line}  ${i.key}  zh={${i.zh.join(',')}} en={${i.en.join(',')}}`)

  const bad = result.A.length + result.B.length + result.C1.length + result.C2.missing_zh.length + result.C2.missing_en.length + result.D.length
  lines.push(
    `summary: A=${result.A.length} B=${result.B.length} C1=${result.C1.length} C2=${result.C2.missing_zh.length}/${result.C2.missing_en.length} D=${result.D.length}`,
  )
  lines.push(bad > 0 ? 'i18n audit FAILED (exit 1)' : 'i18n audit OK (exit 0)')
  console.log(lines.join('\n'))
}

function main() {
  const opts = parseArgs(process.argv.slice(2))
  if (opts.selfTest) return exitWith(runSelfTest())

  const repoRoot = opts.root ? resolve(opts.root) : DEFAULT_REPO_ROOT
  let result
  try {
    result = runAudit(repoRoot)
  } catch (err) {
    console.error(`E_INTERNAL: ${err && err.message ? err.message : String(err)}`)
    return exitWith(EXIT_ERROR)
  }
  if (result.error) {
    console.error(result.error)
    return exitWith(EXIT_ERROR)
  }

  if (result.C2.categories !== EXPECTED_CATEGORIES || result.C2.visible !== EXPECTED_VISIBLE) {
    console.error(
      `E_PARSE_DEGRADED: categories=${result.C2.categories} (expect ${EXPECTED_CATEGORIES}), visible=${result.C2.visible} (expect ${EXPECTED_VISIBLE})`,
    )
    return exitWith(EXIT_ERROR)
  }

  const bad =
    result.A.length +
    result.B.length +
    result.C1.length +
    result.C2.missing_zh.length +
    result.C2.missing_en.length +
    (opts.noD ? 0 : result.D.length)
  const payload = {
    root: repoRoot,
    ok: bad === 0,
    checks: {
      A: { count: result.A.length, items: result.A },
      B: { count: result.B.length, items: result.B },
      C1: { count: result.C1.length, items: result.C1 },
      C2: {
        categories: result.C2.categories,
        visible: result.C2.visible,
        missing_zh: result.C2.missing_zh,
        missing_en: result.C2.missing_en,
      },
      D: { count: opts.noD ? 0 : result.D.length, items: opts.noD ? [] : result.D },
    },
  }

  if (opts.json) {
    process.stdout.write(JSON.stringify(payload, null, 2) + '\n')
  } else {
    printHuman(result, repoRoot)
  }
  return exitWith(bad === 0 ? EXIT_OK : EXIT_FAIL)
}

function exitWith(code) {
  process.exitCode = code
  return code
}

main()