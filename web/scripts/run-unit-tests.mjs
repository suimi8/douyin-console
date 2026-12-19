#!/usr/bin/env node
import { execFileSync } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import Module from 'node:module'
import { tmpdir } from 'node:os'
import { delimiter, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const WEB_ROOT = fileURLToPath(new URL('..', import.meta.url))
const WEB_NODE_MODULES = join(WEB_ROOT, 'node_modules')
process.env.NODE_PATH = process.env.NODE_PATH
  ? `${WEB_NODE_MODULES}${delimiter}${process.env.NODE_PATH}`
  : WEB_NODE_MODULES
Module._initPaths()
const SRC_DIR = join(WEB_ROOT, 'src')
const TEST_FILES = [
  { name: 'uiAccessibility', lib: join(SRC_DIR, 'lib', 'uiAccessibility.ts'), test: join(SRC_DIR, '__tests__', 'uiAccessibility.test.ts'), exportFn: 'checkUiAccessibilityCases', relOut: join('__tests__', 'uiAccessibility.test.js') },
  { name: 'pagePolling', lib: join(SRC_DIR, 'lib', 'pagePolling.ts'), test: join(SRC_DIR, '__tests__', 'pagePolling.test.ts'), exportFn: 'checkPagePollingCases', relOut: join('__tests__', 'pagePolling.test.js') },
  { name: 'creatorSample', lib: join(SRC_DIR, 'lib', 'creatorSample.ts'), test: join(SRC_DIR, '__tests__', 'creatorSample.test.ts'), exportFn: 'checkCreatorSampleCases', relOut: join('__tests__', 'creatorSample.test.js') },
  { name: 'querySeq', lib: join(SRC_DIR, 'lib', 'querySeq.ts'), test: join(SRC_DIR, '__tests__', 'querySeq.test.ts'), exportFn: 'checkSeqCases', relOut: join('__tests__', 'querySeq.test.js') },
  { name: 'queryPollGuard', lib: join(SRC_DIR, 'lib', 'queryPollGuard.ts'), test: join(SRC_DIR, '__tests__', 'queryPollGuard.test.ts'), exportFn: 'checkQueryPollGuardCases', relOut: join('__tests__', 'queryPollGuard.test.js') },
  { name: 'keepAliveLru', lib: join(SRC_DIR, 'lib', 'keepAliveLru.ts'), test: join(SRC_DIR, '__tests__', 'keepAliveLru.test.ts'), exportFn: 'checkKeepAliveLruCases', relOut: join('__tests__', 'keepAliveLru.test.js') },
  { name: 'stepFlow', lib: join(SRC_DIR, 'lib', 'stepFlow.ts'), test: join(SRC_DIR, '__tests__', 'stepFlow.test.ts'), exportFn: 'checkStepFlowCases', relOut: join('__tests__', 'stepFlow.test.js') },
  { name: 'apiErrors', lib: join(SRC_DIR, 'api.ts'), test: join(SRC_DIR, '__tests__', 'apiErrors.test.ts'), exportFn: 'checkApiErrorCases', relOut: join('__tests__', 'apiErrors.test.js') },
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
        '--jsx',
        'react-jsx',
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
    const passed = await fn()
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
