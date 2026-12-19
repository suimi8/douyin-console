import {
  KEEP_ALIVE_PROTECTED_PATHS,
  MAX_INACTIVE_PAGES,
  reconcileKeepAliveCache,
} from '../lib/keepAliveLru'

function assert(cond: unknown, msg: string): void {
  if (!cond) throw new Error(`keepAliveLru: ${msg}`)
}

export function checkKeepAliveLruCases(): number {
  let passed = 0

  assert(MAX_INACTIVE_PAGES === 10, '默认非活跃页上限应为 10')
  assert(
    KEEP_ALIVE_PROTECTED_PATHS.has('/dashboard') &&
      KEEP_ALIVE_PROTECTED_PATHS.has('/content') &&
      KEEP_ALIVE_PROTECTED_PATHS.has('/plugins/ai.proxy.hub'),
    '核心工作台必须列入永久免回收白名单',
  )
  passed += 1

  // 1. 超过上限时仅淘汰最久未访问的可回收页面
  let cache: Record<string, string> = {}
  const visit = (path: string, pinned = new Set<string>(), maxInactive = 3) => {
    cache = reconcileKeepAliveCache(cache, {
      activeSlotKey: path,
      activeSlotScope: 'shared',
      mountActive: true,
      currentScope: 'acc-1',
      maxInactivePages: maxInactive,
      isPinned: (p) => pinned.has(p),
    })
  }
  for (const p of ['/p1', '/p2', '/p3', '/p4']) visit(p)
  assert(Object.keys(cache).join(',') === '/p1,/p2,/p3,/p4', '3 个非活跃页未超限不淘汰')
  passed += 1

  // 访问 /p1 将其刷新为 MRU，再访问 /p5 时应淘汰 /p2 而非 /p1
  visit('/p1')
  visit('/p5')
  assert(!Object.hasOwn(cache, '/p2'), '最久未访问的 /p2 应被淘汰')
  assert(Object.hasOwn(cache, '/p1') && Object.hasOwn(cache, '/p5'), '近期访问的 /p1 和当前页 /p5 应保留')
  passed += 1

  // 2. 钉选页面永久豁免淘汰
  cache = {}
  const pinned = new Set<string>(['/r1'])
  for (const p of ['/r1', '/r2', '/r3', '/r4', '/r5']) visit(p, pinned, 3)
  assert(Object.hasOwn(cache, '/r1'), '已钉选的 /r1 必须豁免淘汰')
  assert(!Object.hasOwn(cache, '/r2'), '应跳过已钉选页淘汰下一个最旧只读页 /r2')
  passed += 1

  // 3. 核心工作台即使全部超限也永不淘汰
  cache = {}
  for (const p of ['/dashboard', '/content', '/plugins/ai.proxy.hub', '/ro1', '/ro2']) {
    visit(p, new Set(), 2)
  }
  assert(
    Object.hasOwn(cache, '/dashboard') &&
      Object.hasOwn(cache, '/content') &&
      Object.hasOwn(cache, '/plugins/ai.proxy.hub'),
    '核心工作台在任何情况下均不可被淘汰',
  )
  assert(!Object.hasOwn(cache, '/ro1'), '非保护只读页 /ro1 应优先被淘汰')
  passed += 1

  // 4. 重复访问当前已在末尾的页面返回同一引用（避免无效重渲染）
  const before = cache
  visit('/ro2', new Set(), 2)
  assert(cache === before, '访问已在 MRU 末尾的页面应保持原引用')
  passed += 1

  return passed
}
