// 取数竞态序号: 每次发起请求时自增并捕获局部序号, 回调里用它和当前序号比对,
// 只有「最新一次请求」的响应才允许写入状态。
// 先发后到 / 后发先到 / 轮询叠加 / keep-alive 切回补刷共用同一份判定, 不要在各处重复实现。

/**
 * 一次响应是否已过期。
 * @param seq 发起该请求时捕获的局部序号
 * @param current 当前最新序号 (`seqRef.current`)
 * @returns 为 true 时调用方必须直接返回, 不得写任何状态
 */
export function isStale(seq: number, current: number): boolean {
  return seq !== current
}