import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
const dir = fileURLToPath(new URL('../src/i18n/', import.meta.url))
const cjk = /[㐀-鿿豈-﫿　-〿＀-￯]/
for (const f of readdirSync(dir)) {
  if (!f.endsWith('.ts')) continue
  const lines = readFileSync(dir + f, 'utf8').split('\n')
  // find every dict( occurrence; first { after it is zh object start,
  // its matching } is zh end. Track brace depth.
  let i = 0
  while (i < lines.length) {
    if (!/dict\s*\(/.test(lines[i])) { i++; continue }
    // find first '{' line
    let depth = 0, started = false, j = i
    for (; j < lines.length; j++) {
      for (const ch of lines[j]) {
        if (ch === '{') { depth++; started = true }
        else if (ch === '}') depth--
      }
      if (started && depth === 0) break
    }
    // lines i+1..j-1 are the zh section body (approx)
    for (let k = i + 1; k < j; k++) {
      const m = lines[k].match(/^\s*["']([^"']+)["']\s*:\s*["']((?:[^"'\\]|\\.)*)['"]/)
      if (m && !cjk.test(m[2])) console.log(`${f}:${k + 1}  ${m[1]}  =>  ${m[2].slice(0, 100)}`)
    }
    i = j + 1
  }
}
