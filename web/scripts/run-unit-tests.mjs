#!/usr/bin/env node
import { execFileSync } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const WEB_ROOT = fileURLToPath(new URL('..', import.meta.url))
const SRC_DIR = join(WEB_ROOT, 'src')
const TEST_FILES = [
  { name: 'querySeq', lib: join(SRC_DIR, 'lib', 'querySeq.ts'), test: join(SRC_DIR, '__tests__', 'querySeq.test.ts'), exportFn: 'checkSeqCases', relOut: join('__tests__', 'querySeq.test.js') },
  { name: 'stepFlow', lib: join(SRC_DIR, 'lib', 'stepFlow.ts'), test: join(SRC_DIR, '__tests__', 'stepFlow.test.ts'), exportFn: 'checkStepFlowCases', relOut: join('__tests__', 'stepFlow.test.js') },
]
const TSC_BIN = join(WEB_ROOT, 'node_modules', 'typescript', 'bin', 'tsc')

let tempDir = ''
try {
  if (typeof Bun === 'undefined') {
    if (!existsSync(TSC_BIN)) {
      throw new Error(`找不到 TypeScript 编译器: ${TSC_BIN}，请先安装依赖 (npm ci)`)
    }
    tempDir = mkdtempSync(join(tmpdir(), 'dy-unit-tests-'))
    // 写入 commonjs 标记，使 Node 能直接加载 tsc 输出的无扩展名相对导入
    writeFileSync(join(tempDir, 'package.json'), '{"type":"commonjs"}\n', 'utf8')
    execFileSync(
      process.execPath,
      [
        TSC_BIN,
        '--outDir',
        tempDir,
        '--rootDir',
        SRC_DIR,
        '--module',
        'commonjs',
        '--target',
        'ES2022',
        '--moduleResolution',
        'node',
        '--esModuleInterop',
        '--strict',
        '--skipLibCheck',
        ...TEST_FILES.flatMap((f) => [f.lib, f.test]),
      ],
      { cwd: WEB_ROOT, stdio: 'inherit' },
    )
  }

  for (const item of TEST_FILES) {
    const targetPath = typeof Bun !== 'undefined' ? item.test : join(tempDir, item.relOut)
    const testMod = await import(pathToFileURL(targetPath).href)
    const fn = testMod[item.exportFn] ?? testMod.default?.[item.exportFn]
    if (typeof fn !== 'function') {
      throw new Error(`${item.name} 测试文件未导出 ${item.exportFn}()`)
    }
    const passed = fn()
    console.log(`unit tests ok: ${item.name} (${passed} cases passed)`)
  }
} catch (err) {
  console.error('单元测试失败：', err instanceof Error ? err.message : err)
  process.exitCode = 1
} finally {
  if (tempDir) {
    try {
      rmSync(tempDir, { recursive: true, force: true })
    } catch {
      /* ignore cleanup errors */
    }
  }
}
