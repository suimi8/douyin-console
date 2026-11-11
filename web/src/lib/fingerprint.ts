/**
 * 客户端轻量级多维设备指纹生成器 (Client-Side Device Fingerprint)
 * 结合 Canvas 2D 渲染、WebGL 显卡信息、屏幕参数、音频哈希及系统属性，
 * 生成稳定的设备指纹标识，用于游客免登试用防刷及综合风控。
 */

const STORAGE_KEY = '_dy_dfp_v1'
let memoryCachedFp: string | null = null

// 快速 32 位 FNV-1a / Murmur 哈希，防非 HTTPS 环境无法调用 crypto.subtle
function fastHash(str: string): string {
  let h1 = 0xdeadbeef ^ 0
  let h2 = 0x41c64e6d ^ 0
  for (let i = 0; i < str.length; i++) {
    const ch = str.charCodeAt(i)
    h1 = Math.imul(h1 ^ ch, 2654435761)
    h2 = Math.imul(h2 ^ ch, 1597334677)
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909)
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909)
  const part1 = (h1 >>> 0).toString(16).padStart(8, '0')
  const part2 = (h2 >>> 0).toString(16).padStart(8, '0')
  return `${part1}${part2}`
}

function getCanvasFingerprint(): string {
  try {
    const canvas = document.createElement('canvas')
    canvas.width = 240
    canvas.height = 60
    const ctx = canvas.getContext('2d')
    if (!ctx) return 'no_canvas_ctx'

    ctx.textBaseline = 'top'
    ctx.font = '14px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif'
    ctx.textBaseline = 'alphabetic'
    ctx.fillStyle = '#f60'
    ctx.fillRect(125, 1, 62, 20)

    ctx.fillStyle = '#069'
    ctx.fillText('DouyinConsole, 游客体验~ 🚀 <canvas> 1.0', 2, 15)
    ctx.fillStyle = 'rgba(102, 204, 0, 0.7)'
    ctx.fillText('DouyinConsole, 游客体验~ 🚀 <canvas> 1.0', 4, 17)

    return canvas.toDataURL()
  } catch {
    return 'canvas_failed'
  }
}

function getWebGLFingerprint(): string {
  try {
    const canvas = document.createElement('canvas')
    const gl =
      canvas.getContext('webgl') ||
      (canvas.getContext('experimental-webgl') as WebGLRenderingContext | null)
    if (!gl) return 'no_webgl'

    const ext = gl.getExtension('WEBGL_debug_renderer_info')
    if (!ext) return 'no_webgl_ext'

    const vendor = gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) || ''
    const renderer = gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) || ''
    return `${vendor}~${renderer}`
  } catch {
    return 'webgl_failed'
  }
}

function getAudioFingerprint(): string {
  try {
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext
    if (!AudioCtx) return 'no_audio'
    const ctx = new AudioCtx()
    const osc = ctx.createOscillator()
    const comp = ctx.createDynamicsCompressor()
    osc.type = 'triangle'
    osc.frequency.setValueAtTime(10000, ctx.currentTime)
    comp.threshold.setValueAtTime(-50, ctx.currentTime)
    comp.knee.setValueAtTime(40, ctx.currentTime)
    comp.ratio.setValueAtTime(12, ctx.currentTime)
    comp.attack.setValueAtTime(0, ctx.currentTime)
    comp.release.setValueAtTime(0.25, ctx.currentTime)
    const val = `${ctx.sampleRate}:${comp.threshold.value}:${comp.ratio.value}`
    ctx.close().catch(() => {})
    return val
  } catch {
    return 'audio_failed'
  }
}

/**
 * 收集硬件与浏览器熵值
 */
function collectBrowserEntropy(): string {
  const parts: string[] = []

  // 1. 屏幕分辨率与显示特性
  if (typeof window !== 'undefined' && window.screen) {
    const s = window.screen
    parts.push(`scr:${s.width}x${s.height}x${s.colorDepth || 24}@${window.devicePixelRatio || 1}`)
    parts.push(`avail:${s.availWidth}x${s.availHeight}`)
  }

  // 2. 语言与时区
  try {
    parts.push(`tz:${Intl.DateTimeFormat().resolvedOptions().timeZone || ''}`)
  } catch {}
  if (typeof navigator !== 'undefined') {
    parts.push(`lang:${navigator.language || ''}`)
    parts.push(`hwc:${navigator.hardwareConcurrency || 4}`)
    parts.push(`mtp:${navigator.maxTouchPoints || 0}`)
    parts.push(`plat:${navigator.platform || ''}`)
  }

  // 3. Canvas 2D 渲染特征
  parts.push(`can:${fastHash(getCanvasFingerprint())}`)

  // 4. WebGL 显卡渲染特征
  parts.push(`gl:${fastHash(getWebGLFingerprint())}`)

  // 5. 音频上下文特征
  parts.push(`aud:${fastHash(getAudioFingerprint())}`)

  return parts.join(';;')
}

/**
 * 生成或获取持久化设备指纹
 */
export function getDeviceFingerprint(): string {
  if (memoryCachedFp) return memoryCachedFp

  // 先尝试从 localStorage 恢复
  try {
    const stored = localStorage.getItem(STORAGE_KEY)
    if (stored && stored.length >= 16) {
      memoryCachedFp = stored
      return stored
    }
  } catch {}

  // 提取熵并哈希
  const entropy = collectBrowserEntropy()
  const hash1 = fastHash(entropy)
  const hash2 = fastHash(entropy + '::dy_salt_2026')
  const finalFp = `dfp_${hash1}${hash2}`

  // 尝试持久化
  try {
    localStorage.setItem(STORAGE_KEY, finalFp)
  } catch {}
  try {
    sessionStorage.setItem(STORAGE_KEY, finalFp)
  } catch {}

  memoryCachedFp = finalFp
  return finalFp
}

/**
 * 异步深度初始化指纹（支持 Web Crypto SHA-256）
 */
export async function initDeviceFingerprint(): Promise<string> {
  const baseFp = getDeviceFingerprint()
  try {
    if (typeof crypto !== 'undefined' && crypto.subtle) {
      const entropy = collectBrowserEntropy()
      const buf = new TextEncoder().encode(entropy)
      const digest = await crypto.subtle.digest('SHA-256', buf)
      const hex = Array.from(new Uint8Array(digest))
        .map((b) => b.toString(16).padStart(2, '0'))
        .join('')
      const fullFp = `dfp_${hex.slice(0, 32)}`
      memoryCachedFp = fullFp
      try {
        localStorage.setItem(STORAGE_KEY, fullFp)
      } catch {}
      return fullFp
    }
  } catch {}
  return baseFp
}
