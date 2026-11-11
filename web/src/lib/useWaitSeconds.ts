// 等待秒数: AI 分析会真的调 LLM, 可能跑几十秒 —— 用一个计时器告诉用户在等什么。
//
// 抽成共享 hook 的原因: 报告任务表单与三处 AI 入口都要显示「已等待 Ns」,
// 各写一份计时器会出现三套不同的归零/清理时机 (切页面、busy 抖动时行为不一致)。

import { useEffect, useState } from 'react'

/**
 * busy 变 true 起每秒 +1, 变 false 立即归零。
 * @param busy 是否在等待
 * @returns 已等待秒数 (非 busy 时恒为 0)
 */
export function useWaitSeconds(busy: boolean): number {
  const [sec, setSec] = useState(0)
  useEffect(() => {
    if (!busy) {
      setSec(0)
      return
    }
    setSec(0)
    const timer = setInterval(() => setSec((n) => n + 1), 1000)
    return () => clearInterval(timer)
  }, [busy])
  return sec
}