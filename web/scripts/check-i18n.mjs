#!/usr/bin/env node
// i18n 静态门禁：A 缺键 / B 单侧键 / C1 纯英文标签 / C2 后端字段缺标签 / D 占位符不一致 / E 英文含中文 / F 重复键。
// 可选 --scan-raw-zh：渐进式统计源码裸中文 UI 行数（不阻断退出码）。
// 零第三方依赖；只读；输出顺序稳定（全部 sort）。
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { dirname, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

const WEB_ROOT = resolve(fileURLToPath(new URL('..', import.meta.url)))
const DEFAULT_REPO_ROOT = dirname(WEB_ROOT)

const EXIT_OK = 0
const EXIT_FAIL = 1
const EXIT_ERROR = 2

const EXPECTED_CATEGORIES = 13
const EXPECTED_VISIBLE = 184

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
const HAS_ZH = /[\u4e00-\u9fff]/
const T_CALL = /\bt\(\s*(['"])([^'"{}`]+)\1/g
const PLACEHOLDER = /\{(\w+)\}/g
const RAW_ZH_EXCLUDE_DIRS = new Set(['i18n', '__tests__'])
const RAW_ZH_EXCLUDE_SUFFIXES = [
  'lib/rankCast.ts', // 抖音弹幕匹配口令
  'lib/fingerprint.ts', // Canvas 设备指纹种子
  'components/settings/shared.ts', // C1/C2 专审的 184 项双语字段表
  'i18n.ts', // 缺键占位文案
  'components/LangSwitch.tsx', // 语言切换按钮自称「中文」
  'api.ts', // 后端中文报错正则映射表（localizeApiError）
]

const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0)

function parseArgs(argv) {
  const opts = { json: false, selfTest: false, noD: false, scanRawZh: false, root: null }
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]
    if (arg === '--json') opts.json = true
    else if (arg === '--self-test') opts.selfTest = true
    else if (arg === '--no-d') opts.noD = true
    else if (arg === '--scan-raw-zh') opts.scanRawZh = true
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

// 读取单个或通过 `+` 拼接的多段字符串字面量（如 im.ts 中的 `'...' + '...'`）。
function readStringExpr(text, start) {
  const first = readQuoted(text, start)
  let value = first.value
  let end = first.end
  for (;;) {
    const after = skipTrivia(text, end)
    if (text[after] !== '+') break
    const nextStart = skipTrivia(text, after + 1)
    const nch = text[nextStart]
    if (nch !== "'" && nch !== '"' && nch !== '`') break
    const part = readQuoted(text, nextStart)
    value += part.value
    end = part.end
  }
  return { value, end }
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
          const valueToken = readStringExpr(text, valueStart)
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
  if (dictIdx >= 0) {
    const openZh = text.indexOf('{', dictIdx)
    if (openZh < 0) return null
    const zh = parseObjectAt(text, openZh, lineOf)
    const openEn = text.indexOf('{', zh.end)
    if (openEn < 0) return null
    const en = parseObjectAt(text, openEn, lineOf)
    return { zh: zh.pairs, en: en.pairs }
  }
  const exportMatch = /export\s+const\s+\w+\b[^=]*=\s*\{/.exec(text)
  if (!exportMatch) return null
  const outerOpen = exportMatch.index + exportMatch[0].length - 1
  let i = skipTrivia(text, outerOpen + 1)
  let zhPairs = null
  let enPairs = null
  while (i < text.length && text[i] !== '}') {
    const ch = text[i]
    if (ch === ',' || ch === ';') {
      i = skipTrivia(text, i + 1)
      continue
    }
    let propName = ''
    let propEnd = i
    if (ch === "'" || ch === '"' || ch === '`') {
      const tok = readQuoted(text, i)
      propName = tok.value
      propEnd = tok.end
    } else if (/[A-Za-z_$]/.test(ch)) {
      let j = i
      while (j < text.length && /[A-Za-z0-9_$]/.test(text[j])) j++
      propName = text.slice(i, j)
      propEnd = j
    } else {
      i++
      continue
    }
    const colon = skipTrivia(text, propEnd)
    if (text[colon] !== ':') {
      i = propEnd
      continue
    }
    const valStart = skipTrivia(text, colon + 1)
    if (text[valStart] === '{') {
      const obj = parseObjectAt(text, valStart, lineOf)
      if (propName === 'zh') zhPairs = obj.pairs
      else if (propName === 'en') enPairs = obj.pairs
      i = skipTrivia(text, obj.end)
      continue
    }
    i = valStart + 1
  }
  if (!zhPairs || !enPairs) return null
  return { zh: zhPairs, en: enPairs }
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

function checkEnHasZh(enEntries) {
  return enEntries
    .filter((e) => HAS_ZH.test(e.value))
    .map((e) => ({ key: e.key, value: e.value, file: e.file, line: e.line }))
    .sort((a, b) => cmpStr(a.key, b.key) || cmpStr(a.file, b.file) || a.line - b.line)
}

function checkDupKeys(zhEntries, enEntries) {
  const items = []
  for (const [side, entries] of [
    ['zh', zhEntries],
    ['en', enEntries],
  ]) {
    const seen = new Map()
    for (const e of entries) {
      const first = seen.get(e.key)
      if (first) {
        items.push({
          key: e.key,
          side,
          file: e.file,
          line: e.line,
          firstFile: first.file,
          firstLine: first.line,
        })
      } else {
        seen.set(e.key, e)
      }
    }
  }
  return items.sort(
    (a, b) => cmpStr(a.key, b.key) || cmpStr(a.side, b.side) || cmpStr(a.file, b.file) || a.line - b.line,
  )
}

function stripCommentsKeepLines(text) {
  let out = ''
  let i = 0
  while (i < text.length) {
    const ch = text[i]
    if (ch === "'" || ch === '"') {
      out += ch
      i++
      while (i < text.length) {
        const c = text[i]
        out += c
        i++
        if (c === '\\' && i < text.length) {
          out += text[i]
          i++
          continue
        }
        if (c === ch || c === '\n') break
      }
      continue
    }
    if (ch === '`') {
      out += ch
      i++
      while (i < text.length) {
        const c = text[i]
        out += c
        i++
        if (c === '\\' && i < text.length) {
          out += text[i]
          i++
          continue
        }
        if (c === '`') break
      }
      continue
    }
    if (ch === '/' && text[i + 1] === '/') {
      i += 2
      while (i < text.length && text[i] !== '\n') {
        out += ' '
        i++
      }
      continue
    }
    if (ch === '/' && text[i + 1] === '*') {
      i += 2
      while (i < text.length && !(text[i] === '*' && text[i + 1] === '/')) {
        out += text[i] === '\n' ? '\n' : ' '
        i++
      }
      if (i < text.length) i += 2
      continue
    }
    out += ch
    i++
  }
  return out
}

function isRawZhExcluded(relFromSrc) {
  const firstSeg = relFromSrc.split('/')[0]
  if (RAW_ZH_EXCLUDE_DIRS.has(firstSeg)) return true
  return RAW_ZH_EXCLUDE_SUFFIXES.some((s) => relFromSrc === s || relFromSrc.endsWith('/' + s))
}

function scanRawZh(srcDir, repoRoot) {
  const files = []
  let totalLines = 0
  for (const file of collectSourceFiles(srcDir, []).sort(cmpStr)) {
    const relFromSrc = toRel(file, srcDir)
    if (isRawZhExcluded(relFromSrc)) continue
    const stripped = stripCommentsKeepLines(readFileSync(file, 'utf8'))
    const lines = stripped.split('\n')
    let count = 0
    for (const line of lines) {
      if (HAS_ZH.test(line)) count++
    }
    if (count > 0) {
      totalLines += count
      files.push({ file: toRel(file, repoRoot), lines: count })
    }
  }
  files.sort((a, b) => b.lines - a.lines || cmpStr(a.file, b.file))
  return { totalFiles: files.length, totalLines, files }
}

function runAudit(repoRoot, opts = {}) {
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
  const E = checkEnHasZh(enEntries)
  const F = checkDupKeys(zhEntries, enEntries)
  const rawZh = scanRawZh(srcDir, repoRoot)

  return { A, B, C1, C2, D, E, F, rawZh }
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
  cases.push({
    name: 'E-en-has-zh',
    ok:
      checkEnHasZh([
        { key: 'ok.k', value: 'Clean English', file: 'a.ts', line: 1 },
        { key: 'bad.k', value: 'Mixed 中文 text', file: 'a.ts', line: 2 },
      ]).length === 1,
  })
  cases.push({
    name: 'F-dup-key-same-file',
    ok:
      checkDupKeys(
        [
          { key: 'dup.a', value: '一', file: 'a.ts', line: 1 },
          { key: 'dup.a', value: '二', file: 'a.ts', line: 5 },
        ],
        [
          { key: 'dup.a', value: 'One', file: 'a.ts', line: 10 },
          { key: 'dup.a', value: 'Two', file: 'a.ts', line: 12 },
        ],
      ).length === 2,
  })
  cases.push({
    name: 'F-dup-key-cross-file',
    ok:
      checkDupKeys(
        [
          { key: 'dup.b', value: '一', file: 'a.ts', line: 1 },
          { key: 'dup.b', value: '二', file: 'b.ts', line: 3 },
        ],
        [{ key: 'dup.b', value: 'One', file: 'a.ts', line: 8 }],
      ).length === 1,
  })
  const concatSrc = [
    'export const Y = dict(',
    '  {',
    "    'msg.long': '第一段 ' + '第二段 {n}',",
    '  },',
    '  {',
    "    'msg.long': 'Part 1 '",
    "      + 'Part 2 {n}',",
    '  },',
    ')',
  ].join('\n')
  const concatParsed = parseDictModule(concatSrc)
  cases.push({
    name: 'parse-concat-string',
    ok:
      !!concatParsed &&
      concatParsed.zh.length === 1 &&
      concatParsed.zh[0].value === '第一段 第二段 {n}' &&
      concatParsed.en[0].value === 'Part 1 Part 2 {n}' &&
      checkPlaceholders(concatParsed.zh, concatParsed.en).length === 0,
  })
  const objDictSrc = [
    'export const Z_DICT: Dict = {',
    "  zh: { 'z.k': '测试' },",
    "  en: { 'z.k': 'Test' },",
    '}',
  ].join('\n')
  const objParsed = parseDictModule(objDictSrc)
  cases.push({
    name: 'parse-object-dict',
    ok: !!objParsed && objParsed.zh[0]?.value === '测试' && objParsed.en[0]?.value === 'Test',
  })
  const stripped = stripCommentsKeepLines(
    [
      '// 纯中文注释',
      "/* 多行中文\n   注释 */",
      "const url = 'https://example.com' // 行尾中文注释",
      "const ui = '真实界面中文'",
    ].join('\n'),
  )
  const zhLines = stripped.split('\n').filter((l) => HAS_ZH.test(l))
  cases.push({
    name: 'scan-raw-zh-strip-comments',
    ok: zhLines.length === 1 && zhLines[0].includes('真实界面中文'),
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

function printHuman(result, repoRoot, opts = {}) {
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
  const dItems = opts.noD ? [] : result.D
  lines.push(`D placeholder-mismatch: ${dItems.length}`)
  for (const i of dItems) lines.push(`  ${i.file}:${i.line}  ${i.key}  zh={${i.zh.join(',')}} en={${i.en.join(',')}}`)
  lines.push(`E en-has-zh: ${result.E.length}`)
  for (const i of result.E) lines.push(`  ${i.file}:${i.line}  ${i.key} = ${JSON.stringify(i.value)}`)
  lines.push(`F dup-key: ${result.F.length}`)
  for (const i of result.F) {
    lines.push(`  ${i.file}:${i.line}  ${i.key} (${i.side}, first at ${i.firstFile}:${i.firstLine})`)
  }
  const gLines = result.rawZh ? result.rawZh.totalLines : 0
  lines.push(`G raw-zh: ${gLines}${result.rawZh && gLines > 0 ? ` (${result.rawZh.totalFiles} files)` : ''}`)
  if (result.rawZh && gLines > 0) {
    const top = result.rawZh.files.slice(0, 30)
    for (const f of top) lines.push(`  ${String(f.lines).padStart(5, ' ')}  ${f.file}`)
  }

  const bad =
    result.A.length +
    result.B.length +
    result.C1.length +
    result.C2.missing_zh.length +
    result.C2.missing_en.length +
    dItems.length +
    result.E.length +
    result.F.length +
    gLines
  lines.push(
    `summary: A=${result.A.length} B=${result.B.length} C1=${result.C1.length} C2=${result.C2.missing_zh.length}/${result.C2.missing_en.length} D=${dItems.length} E=${result.E.length} F=${result.F.length} G=${gLines}`,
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
    result = runAudit(repoRoot, opts)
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

  const gLines = result.rawZh ? result.rawZh.totalLines : 0
  const bad =
    result.A.length +
    result.B.length +
    result.C1.length +
    result.C2.missing_zh.length +
    result.C2.missing_en.length +
    (opts.noD ? 0 : result.D.length) +
    result.E.length +
    result.F.length +
    gLines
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
      E: { count: result.E.length, items: result.E },
      F: { count: result.F.length, items: result.F },
      G: { count: gLines, files: result.rawZh ? result.rawZh.files : [] },
    },
    ...(result.rawZh ? { rawZh: result.rawZh } : {}),
  }

  if (opts.json) {
    process.stdout.write(JSON.stringify(payload, null, 2) + '\n')
  } else {
    printHuman(result, repoRoot, opts)
  }
  return exitWith(bad === 0 ? EXIT_OK : EXIT_FAIL)
}

function exitWith(code) {
  process.exitCode = code
  return code
}

main()