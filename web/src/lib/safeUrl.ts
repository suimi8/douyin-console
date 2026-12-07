/**
 * 校验并规范化外部或站内跳转 URL，阻断 javascript: / data: / vbscript: / 协议相对 (//) 等危险地址。
 *
 * 仅允许:
 * - 绝对 `http://` 或 `https://` URL
 * - 安全站内相对路径（以单 `/` 开头，禁止 `//` 协议相对路径及 `/\` 变体）
 *
 * 含 ASCII 控制字符 (U+0000–U+001F, U+007F) 或非法格式一律返回 `undefined`。
 */

// eslint-disable-next-line no-control-regex
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/

export function safeExternalUrl(raw: unknown): string | undefined {
  if (typeof raw !== 'string') return undefined
  const trimmed = raw.trim()
  if (!trimmed) return undefined
  if (CONTROL_CHAR_RE.test(trimmed)) return undefined

  // 安全站内相对路径：以单 `/` 开头，拒绝 `//` (协议相对) 与 `/\` (部分浏览器归一化为 //)
  if (trimmed.startsWith('/')) {
    if (trimmed.startsWith('//') || trimmed.startsWith('/\\')) return undefined
    return trimmed
  }

  // 仅允许 http:// 或 https:// 绝对 URL
  if (!/^https?:\/\//i.test(trimmed)) return undefined
  try {
    const parsed = new URL(trimmed)
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return undefined
    }
    return trimmed
  } catch {
    return undefined
  }
}

/**
 * 校验站内 Hash 路由（如 `#/promote`），拒绝控制字符与协议相对变体（如 `#//evil.com`）。
 */
export function safeHashRoute(raw: unknown): string | undefined {
  if (typeof raw !== 'string') return undefined
  const trimmed = raw.trim()
  if (!trimmed || !trimmed.startsWith('#')) return undefined
  if (CONTROL_CHAR_RE.test(trimmed)) return undefined
  const rest = trimmed.slice(1)
  if (!rest || rest.startsWith('//') || rest.startsWith('/\\')) return undefined
  if (!rest.startsWith('/')) return undefined
  return trimmed
}
