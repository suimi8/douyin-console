#!/usr/bin/env node
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const SRC = fileURLToPath(new URL('../src/components/Markdown.tsx', import.meta.url))
const text = readFileSync(SRC, 'utf8')

const problems = []

function must(cond, msg) {
  if (!cond) problems.push(msg)
}

must(/ALLOWED_TAGS\s*=[\s\S]*'img'[\s\S]*?\]/.test(text), "ALLOWED_TAGS 必须放行 'img'")
must(/ALLOWED_ATTR\s*=[\s\S]*'src'/.test(text), "ALLOWED_ATTR 必须包含 'src'")
must(/ALLOWED_ATTR\s*=[\s\S]*'alt'/.test(text), "ALLOWED_ATTR 必须包含 'alt'")
must(/\^https:\\\/\\\//.test(text), 'IMG 协议限制必须为 https://')
must(/tagName === 'IMG'/.test(text), '必须存在 IMG 分支的协议校验')

const forbidden = ['style', 'script', 'iframe', 'object', 'embed', 'form',
  'input', 'link', 'meta']
for (const tag of forbidden) {
  must(new RegExp(`FORBID_TAGS[\\s\\S]*'${tag}'`).test(text),
    `FORBID_TAGS 必须包含 '${tag}'`)
}
must(/on/i.test(text) && /removeAttribute/.test(text),
  '必须显式移除 on* 事件属性')
must(!/@ts-ignore|skipLibCheck/.test(text), '不得用 @ts-ignore/skipLibCheck 掩盖类型问题')

if (problems.length > 0) {
  console.error('Markdown 白名单校验失败：')
  for (const p of problems) console.error(`  - ${p}`)
  process.exit(1)
}

console.log('whitelist ok')