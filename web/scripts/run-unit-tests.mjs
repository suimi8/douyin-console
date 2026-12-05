#!/usr/bin/env node
import { execFileSync } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const WEB_ROOT = fileURLToPath(new URL('..', import.meta.url))
const SRC_DIR = join(WEB_ROOT, 'src')
const TEST_TS = join(SRC_DIR, '__tests__', 'querySeq.test.ts')
const LIB_TS = join(SRC_DIR, 'lib', 'querySeq.ts')
const TSC_BIN = join(WEB_ROOT, 'node_modules', 'typescript', 'bin', 'tsc')

let tempDir = ''
try {
  let testMod
  if (typeof Bun !== 'undefined') {
    testMod = await import(pathToFileURL(TEST_TS).href)
  } else {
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
        LIB_TS,
        TEST_TS,
      ],
      { cwd: WEB_ROOT, stdio: 'inherit' },
    )
    const compiledTest = join(tempDir, '__tests__', 'querySeq.test.js')
    testMod = await import(pathToFileURL(compiledTest).href)
  }

  const checkSeqCases = testMod.checkSeqCases ?? testMod.default?.checkSeqCases
  if (typeof checkSeqCases !== 'function') {
    throw new Error('querySeq.test.ts 未导出 checkSeqCases()')
  }

  const passed = checkSeqCases()
  console.log(`unit tests ok: querySeq (${passed} cases passed)`)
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
