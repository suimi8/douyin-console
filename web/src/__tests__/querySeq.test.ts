// 说明: 仓库当前未接入 vitest (见 tasks.md T3-02), 且 tsconfig.app.json 的 `types` 为空,
// 直接 `import { describe, it } from 'vitest'` 会让 typecheck 失败。
// 因此本文件先以「零依赖用例表 + 自校验函数」的形式存在, 不接入任何 runner;
// T3-02 建好 vitest 后, 把 seqCases 逐条映射成 it() 即可, 被测函数无需改动。
import { isStale } from '../lib/querySeq'

export interface SeqCase {
  /** 用例意图 */
  name: string
  /** 该请求发起时捕获的局部序号 */
  seq: number
  /** 判定时刻的当前序号 (seqRef.current) */
  current: number
  /** 期望 isStale 的返回值 */
  stale: boolean
}

export const seqCases: SeqCase[] = [
  { name: '唯一在飞请求不算过期', seq: 3, current: 3, stale: false },
  { name: '后发先到: 旧请求响应过期', seq: 2, current: 3, stale: true },
  { name: '先发后到: 旧请求响应过期', seq: 1, current: 3, stale: true },
  { name: '先发先到: 期间未发起新请求则不过期', seq: 4, current: 4, stale: false },
  { name: '轮询叠加: 上一轮响应过期', seq: 10, current: 11, stale: true },
  { name: 'keep-alive 切回补刷: 切走前的响应过期', seq: 7, current: 8, stale: true },
  { name: '初始序号 0 被视为过期(已被首请求取代)', seq: 0, current: 1, stale: true },
  { name: '序号回退属于过期', seq: 5, current: 4, stale: true },
]

/** 逐条比对用例表, 失败即抛出; 返回通过的用例数。 */
export function checkSeqCases(): number {
  for (const c of seqCases) {
    const actual = isStale(c.seq, c.current)
    if (actual !== c.stale) {
      throw new Error(`querySeq 用例失败: ${c.name} (seq=${c.seq}, current=${c.current}) 期望 ${c.stale} 实际 ${actual}`)
    }
  }
  return seqCases.length
}