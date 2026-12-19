// 端到端混合加密 (RSA-OAEP-256 + AES-256-GCM)。
// 使用现代浏览器原生内置硬件加速 Web Crypto API (SubtleCrypto)，
// 零外部 npm 依赖、体积 0 额外开销、加解密耗时 < 0.2ms。

interface ServerPublicKeyResponse {
  ok: boolean
  spki: string
  pem?: string
  algo: string
}

const SPKI_STORAGE_KEY = '__sec_spki__'

let cachedRsaKey: CryptoKey | null = null
let fetchKeyPromise: Promise<CryptoKey | null> | null = null

/** 清除服务端 RSA 公钥的内存与 sessionStorage 缓存 */
export function clearServerPublicKeyCache(): void {
  cachedRsaKey = null
  try {
    sessionStorage.removeItem(SPKI_STORAGE_KEY)
  } catch {}
}

function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer)
  let binary = ''
  for (let i = 0; i < bytes.byteLength; i++) {
    binary += String.fromCharCode(bytes[i])
  }
  return window.btoa(binary)
}

function base64ToArrayBuffer(base64: string): ArrayBuffer {
  const binary = window.atob(base64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i)
  }
  return bytes.buffer
}

/** 获取并缓存服务端 RSA-OAEP 2048 公钥 */
export async function getServerPublicKey(): Promise<CryptoKey | null> {
  if (cachedRsaKey) return cachedRsaKey
  if (fetchKeyPromise) return fetchKeyPromise

  fetchKeyPromise = (async () => {
    try {
      let spki = ''
      try {
        spki = sessionStorage.getItem(SPKI_STORAGE_KEY) || ''
      } catch {}

      if (!spki) {
        const ctl = new AbortController()
        const timer = window.setTimeout(() => ctl.abort(), 8000)
        let res: Response
        try {
          res = await fetch('/api/security/public_key', { signal: ctl.signal })
        } finally {
          window.clearTimeout(timer)
        }
        if (!res.ok) return null
        const data: ServerPublicKeyResponse = await res.json()
        if (!data.spki) return null
        spki = data.spki
        try {
          sessionStorage.setItem(SPKI_STORAGE_KEY, spki)
        } catch {}
      }

      const derBuffer = base64ToArrayBuffer(spki)
      cachedRsaKey = await window.crypto.subtle.importKey(
        'spki',
        derBuffer,
        {
          name: 'RSA-OAEP',
          hash: 'SHA-256',
        },
        false,
        ['encrypt'],
      )
      return cachedRsaKey
    } catch {
      clearServerPublicKeyCache()
      return null
    } finally {
      fetchKeyPromise = null
    }
  })()

  return fetchKeyPromise
}

export interface EncryptedEnvelope {
  _enc: true
  v?: 2 // 信封版本：2 = AES-GCM AAD 绑定 METHOD:PATH:TS
  k: string // RSA-OAEP 加密的单次 AES-GCM Key (Base64)
  iv: string // 12 字节随机 Nonce/IV (Base64)
  d: string // AES-256-GCM 密文 (Base64)
  t: number // 防重放时戳 (秒，整数)
}

export interface EncryptContext {
  method: string
  path: string
}

export interface EncryptedSession {
  aesKey: CryptoKey
  encKeyBase64: string
}

/**
 * 提取与 FastAPI `request.url.path` 对齐的纯路径部分（不含 query / hash，且解码百分号转义）。
 */
export function normalizeRequestPath(rawUrl: string): string {
  let pathname = rawUrl
  try {
    const base =
      typeof window !== 'undefined' && window.location?.origin
        ? window.location.origin
        : 'http://localhost'
    pathname = new URL(rawUrl, base).pathname
  } catch {
    pathname = rawUrl.split('?')[0].split('#')[0]
  }
  try {
    return decodeURIComponent(pathname)
  } catch {
    return pathname
  }
}

/** 为一次请求动态生成单次使用的一过性 AES-256-GCM 密钥，并用 RSA 公钥封装 */
export async function createEncryptedSession(rsaPubKey: CryptoKey): Promise<EncryptedSession> {
  const aesKey = await window.crypto.subtle.generateKey(
    { name: 'AES-GCM', length: 256 },
    true,
    ['encrypt', 'decrypt'],
  )
  const rawAesKey = await window.crypto.subtle.exportKey('raw', aesKey)
  const encKeyBuffer = await window.crypto.subtle.encrypt(
    { name: 'RSA-OAEP' },
    rsaPubKey,
    rawAesKey,
  )
  return {
    aesKey,
    encKeyBase64: arrayBufferToBase64(encKeyBuffer),
  }
}

/** 使用单次 AES-GCM 密钥加密请求载荷（MED-04: v2 信封通过 AAD 绑定 METHOD:PATH:TS） */
export async function encryptPayload(
  session: EncryptedSession,
  data: unknown,
  ctx?: EncryptContext,
): Promise<EncryptedEnvelope> {
  const iv = window.crypto.getRandomValues(new Uint8Array(12))
  const jsonStr = JSON.stringify(data ?? {})
  const encodedData = new TextEncoder().encode(jsonStr)
  const t = Math.floor(Date.now() / 1000)

  const algo: AesGcmParams = { name: 'AES-GCM', iv }
  let version: 2 | undefined
  if (ctx) {
    const pathOnly = normalizeRequestPath(ctx.path)
    const aadStr = `${ctx.method.toUpperCase()}:${pathOnly}:${t}`
    algo.additionalData = new TextEncoder().encode(aadStr)
    version = 2
  }

  const cipherBuffer = await window.crypto.subtle.encrypt(
    algo,
    session.aesKey,
    encodedData,
  )

  return {
    _enc: true,
    ...(version ? { v: version } : {}),
    k: session.encKeyBase64,
    iv: arrayBufferToBase64(iv.buffer),
    d: arrayBufferToBase64(cipherBuffer),
    t,
  }
}

/** 解密服务端返回的密文响应 */
export async function decryptResponse(
  aesKey: CryptoKey,
  encData: { _enc: true; iv: string; d: string },
): Promise<unknown> {
  const ivBuffer = base64ToArrayBuffer(encData.iv)
  const cipherBuffer = base64ToArrayBuffer(encData.d)

  const decryptedBuffer = await window.crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: new Uint8Array(ivBuffer) },
    aesKey,
    cipherBuffer,
  )

  const jsonStr = new TextDecoder().decode(decryptedBuffer)
  return JSON.parse(jsonStr)
}
