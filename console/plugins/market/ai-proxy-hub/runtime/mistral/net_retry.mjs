/**
 * net_retry.mjs — 网络层自动重试（fetch failed / 超时 / 连接重置）。
 *
 * 背景：undici 的 TypeError "fetch failed" 只是外壳，真实原因在 e.cause
 * （ECONNRESET / UND_ERR_CONNECT_TIMEOUT / SocketError…）。高并发经本地代理
 * （Clash 等）时连接易被重置，一次网络抖动不该让整个注册任务失败。
 *
 * 用法:
 *   import { withRetry, errCause } from './net_retry.mjs';
 *   const res = await withRetry(() => fetch(url, init), { label: 'GET /x' });
 *
 * 注意：fn 内部必须每次构造全新的 init（AbortSignal.timeout 用过即废，
 * 复用会导致重试请求立刻被 abort）。
 */

/** 展开错误 cause 链：TypeError: fetch failed ← Connect Timeout Error: ... [UND_ERR_CONNECT_TIMEOUT] */
export function errCause(e) {
  const parts = [];
  let c = e;
  let guard = 0;
  while (c && guard++ < 8) {
    parts.push(`${c.name || 'Error'}: ${c.message}${c.code ? ` [${c.code}]` : ''}`);
    c = c.cause;
  }
  return parts.join(' ← ');
}

// 只匹配网络层/超时类错误；HTTP 状态码错误 fetch 本身不抛，不在此列
const RETRYABLE = /ECONNRESET|ECONNREFUSED|ETIMEDOUT|ENOTFOUND|EAI_AGAIN|EPIPE|UND_ERR_|SocketError|other side closed|socket hang up|fetch failed|The operation was aborted|TimeoutError|AbortError|other side closed/i;

export function isRetryable(e) {
  return RETRYABLE.test(errCause(e));
}

/**
 * 重试执行 fn。
 *   retries   最大重试次数（默认 3，即共最多 4 次尝试）
 *   baseMs    首次重试等待，指数退避：baseMs, 2x, 4x…（+0~400ms 抖动）
 *   label     日志前缀，如 "POST /self-service/..." 
 *   onRetry   自定义重试日志回调；默认 console.log [NET]
 * 全部失败后打印放弃日志并抛出最后一次错误。
 */
export async function withRetry(fn, { retries = 3, baseMs = 1000, label = '', onRetry } = {}) {
  let lastErr;
  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      return await fn();
    } catch (e) {
      lastErr = e;
      if (attempt >= retries || !isRetryable(e)) break;
      const delay = Math.round(baseMs * 2 ** attempt + Math.random() * 400);
      const msg = `${label ? label + ' ' : ''}网络失败(${attempt + 1}/${retries})，${delay}ms 后重试: ${errCause(e)}`;
      if (onRetry) onRetry(msg);
      else console.log(`[NET] ${msg}`);
      await new Promise((r) => setTimeout(r, delay));
    }
  }
  console.log(`[NET] 放弃: ${label ? label + ' ' : ''}${errCause(lastErr)}`);
  throw lastErr;
}
