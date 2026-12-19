import { getConsoleToken } from '../api'

/**
 * 构造带鉴权头的 fetch 参数: token 只走 ``X-Console-Token`` 请求头。
 * 不再把 token 拼进 URL query —— 凭据进浏览器历史/访问日志零收益
 * (后端 ``_extract_token`` 对这两类路由只认请求头, query token 本就必 401)。
 */
function authHeaders(): Record<string, string> {
  const headers: Record<string, string> = {}
  const token = getConsoleToken()
  if (token) headers['X-Console-Token'] = token
  return headers
}

/**
 * 把 fetch 响应落成 blob 并经 ``a[download]`` 触发浏览器保存到本地下载目录。
 * 仅限同源请求 (本项目所有下载端点均同源), blob URL 用完即回收。
 */
function saveBlobResponse(resp: Response, filename: string): Promise<void> {
  return resp.blob().then((blob) => {
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    a.style.display = 'none'
    document.body.appendChild(a)
    a.click()
    setTimeout(() => {
      try {
        document.body.removeChild(a)
      } catch {}
      URL.revokeObjectURL(url)
    }, 2000)
  })
}

/**
 * 触发浏览器将服务端解析落盘的文件下载到使用者本地计算机 (Downloads 目录)
 */
export function downloadFileToLocal(category: string, filename: string): void {
  if (!filename) return
  const url = `/api/media/download_file?category=${encodeURIComponent(category || 'parse')}&filename=${encodeURIComponent(filename)}`
  fetch(url, { headers: authHeaders(), credentials: 'same-origin' })
    .then((resp) => {
      if (!resp.ok) throw new Error(`download_file HTTP ${resp.status}`)
      return saveBlobResponse(resp, filename)
    })
    .catch((e) => {
      console.error('[download] download_file failed:', e)
    })
}

/**
 * 触发浏览器通过流式代理将上游 CDN 媒体文件直接下载到使用者本地计算机
 */
export function downloadUrlToLocal(mediaUrl: string, filename: string): void {
  if (!mediaUrl) return
  const url = `/api/media/proxy_stream?url=${encodeURIComponent(mediaUrl)}&filename=${encodeURIComponent(filename)}`
  fetch(url, { headers: authHeaders(), credentials: 'same-origin' })
    .then((resp) => {
      if (!resp.ok) throw new Error(`proxy_stream HTTP ${resp.status}`)
      return saveBlobResponse(resp, filename)
    })
    .catch((e) => {
      console.error('[download] proxy_stream failed:', e)
    })
}

/**
 * 审计日志 CSV 导出: 顶级导航 ``window.open`` 无法携带自定义请求头,
 * 曾导致导出按钮必然 401 (P2-4); 统一改走 fetch+blob, token 只进请求头。
 * 文件名沿用服务端口径 ``audit_logs_<时间戳>.csv``。
 */
export function exportAuditCsv(params: URLSearchParams): Promise<void> {
  const stamp = new Date().toISOString().replace(/\D/g, '').slice(0, 14)
  return fetch(`/api/audit/export?${params.toString()}`, {
    headers: { Accept: 'text/csv', ...authHeaders() },
    credentials: 'same-origin',
  })
    .then((resp) => {
      if (!resp.ok) throw new Error(`audit/export HTTP ${resp.status}`)
      return saveBlobResponse(resp, `audit_logs_${stamp}.csv`)
    })
    .catch((e) => {
      console.error('[download] audit export failed:', e)
    })
}
