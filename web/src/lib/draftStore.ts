/**
 * 租户隔离的会话级草稿与进行中任务持久化（sessionStorage）
 *
 * 目标：
 * 1. 所有表单草稿、AI 生成参数、进行中的视频/生图任务 ID 按当前租户 userId 隔离保存；
 * 2. 切换 Tab / 页面 / 步骤，甚至意外刷新页面时，自动恢复未完成内容与后台轮询任务；
 * 3. 登出或切换租户账号时，因为 key 绑定了 userId，不同租户之间绝不串数据。
 */

const PREFIX = 'ui.draft.v1'

function makeKey(userId: string | null | undefined, scopeKey: string): string {
  const uid = (userId || 'guest').trim() || 'guest'
  return `${PREFIX}:${uid}:${scopeKey}`
}

export function readSessionDraft<T>(
  userId: string | null | undefined,
  scopeKey: string,
  fallback: T,
): T {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return fallback
    const raw = window.sessionStorage.getItem(makeKey(userId, scopeKey))
    if (!raw) return fallback
    const parsed = JSON.parse(raw)
    if (parsed === null || parsed === undefined) return fallback
    return parsed as T
  } catch {
    return fallback
  }
}

export function writeSessionDraft<T>(
  userId: string | null | undefined,
  scopeKey: string,
  value: T,
): void {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return
    window.sessionStorage.setItem(makeKey(userId, scopeKey), JSON.stringify(value))
  } catch {
    // 忽略配额溢出或隐私模式异常
  }
}

export function clearSessionDraft(userId: string | null | undefined, scopeKey: string): void {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return
    window.sessionStorage.removeItem(makeKey(userId, scopeKey))
  } catch {
    // 忽略异常
  }
}
