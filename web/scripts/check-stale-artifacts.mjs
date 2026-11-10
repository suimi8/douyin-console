#!/usr/bin/env node
import { existsSync, readdirSync, statSync } from 'node:fs'
import { extname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const WEB_ROOT = fileURLToPath(new URL('..', import.meta.url))
const SKIP_DIRS = new Set(['node_modules', 'dist', '.git'])
const TS_EXTS = ['.ts', '.tsx']

const stale = new Set()

function scan(dir) {
  for (const name of readdirSync(dir)) {
    if (SKIP_DIRS.has(name)) continue
    const full = join(dir, name)
    const stat = statSync(full)
    if (stat.isDirectory()) {
      scan(full)
      continue
    }
    if (name === 'vite.config.js') {
      stale.add(full)
      continue
    }
    const ext = extname(name)
    if (ext !== '.js' && ext !== '.jsx') continue
    const base = name.slice(0, -ext.length)
    if (TS_EXTS.some((tsExt) => existsSync(join(dir, base + tsExt)))) {
      stale.add(full)
    }
  }
}

scan(WEB_ROOT)

if (stale.size > 0) {
  const rel = [...stale].map((p) => p.slice(WEB_ROOT.length + 1)).sort()
  console.error(`发现 ${rel.length} 个可能盖住 TS 源的陈旧产物：`)
  for (const item of rel) console.error(`  - ${item}`)
  console.error('请删除上述文件，源码目录只能保留 .ts/.tsx；构建产物应落到 ../console/static')
  process.exit(1)
}

console.log('0 stale artifacts')