import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { safeExternalUrl } from '../lib/safeUrl'
import { Button, Row } from './ui'

export interface SliderVerifyModalProps {
  open: boolean
  onClose: () => void
  onSuccess?: (fp: string) => void
  accountId?: string
  scene?: string
  title?: string
  hint?: string
}

export default function SliderVerifyModal({
  open,
  onClose,
  onSuccess,
  accountId,
  scene = 'search',
  title = '抖音安全验证 (手动过滑块)',
  hint = '请在下方窗口中拖动滑块完成拼图，验证通过后系统将自动解除风控限制并恢复操作。',
}: SliderVerifyModalProps) {
  const [loading, setLoading] = useState(false)
  const [url, setUrl] = useState('')
  const [token, setToken] = useState('')
  const [verified, setVerified] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const iframeRef = useRef<HTMLIFrameElement>(null)

  // 启动滑块验证会话
  const startSession = async () => {
    setLoading(true)
    setError(null)
    setVerified(false)
    setUrl('')
    setToken('')

    try {
      const res = await api.post<{ ok: boolean; token: string; url: string; account_id?: string }>(
        '/api/verify/slider/start',
        { account_id: accountId, scene },
      )
      if (res && res.token && res.url) {
        setToken(res.token)
        setUrl(res.url)
      } else {
        throw new Error('未获取到验证会话地址')
      }
    } catch (e: any) {
      setError(e?.message || '启动安全验证失败，请重试')
    } finally {
      setLoading(false)
    }
  }

  // 打开时初始化
  useEffect(() => {
    if (open) {
      void startSession()
    } else {
      setUrl('')
      setToken('')
      setVerified(false)
      setError(null)
    }
  }, [open, accountId, scene])

  // 监听来自 iframe 的 postMessage (DOUYIN_VERIFY_SUCCESS)
  useEffect(() => {
    if (!open) return

    // fp 设备指纹白名单: 非空、8~128 位、仅字母/数字/下划线/连字符。
    // 与账号指纹硬性规则一致 (非空、不含空白/换行), 观测格式 verify_ 前缀即此字符集;
    // 不匹配则忽略该消息 (后续轮询兜底仍会走后端真实状态)。
    const FP_RE = /^[A-Za-z0-9_-]{8,128}$/

    const handleMessage = (event: MessageEvent) => {
      // 来源双校验 (P2-3): 仅接受同源、且确实来自本 modal 验证 iframe 的消息,
      // 页面内其它脚本/iframe 伪造的验证成功消息一律丢弃 (参照 whaleBridge 收包校验)。
      if (event.origin !== window.location.origin) return
      if (!iframeRef.current || event.source !== iframeRef.current.contentWindow) return
      const data = event.data
      if (data && data.type === 'DOUYIN_VERIFY_SUCCESS') {
        const fp = String(data.fp || '')
        // fp 必须过白名单; 消息携带的会话 token 必须与当前会话一致, 进一步防伪造
        if (!FP_RE.test(fp) || String(data.token || '') !== token) return
        setVerified(true)
        if (onSuccess) {
          onSuccess(fp)
        }
        setTimeout(() => {
          onClose()
        }, 1200)
      }
    }

    window.addEventListener('message', handleMessage)
    return () => {
      window.removeEventListener('message', handleMessage)
    }
  }, [open, token, onClose, onSuccess])

  // 后台轮询兜底 (防止 postMessage 被浏览器跨源拦截)
  useEffect(() => {
    if (!open || !token || verified) return

    const timer = setInterval(async () => {
      try {
        const snap = await api.get<{ ok: boolean; status: string; fp?: string; error?: string }>(
          `/api/verify/slider/poll?token=${encodeURIComponent(token)}`,
        )
        if (snap.status === 'success') {
          clearInterval(timer)
          setVerified(true)
          if (onSuccess) {
            onSuccess(snap.fp || '')
          }
          setTimeout(() => {
            onClose()
          }, 1200)
        } else if (snap.status === 'failed' || snap.status === 'expired') {
          clearInterval(timer)
          setError(snap.error || '验证失败或已过期')
        }
      } catch (_) {}
    }, 1200)

    return () => {
      clearInterval(timer)
    }
  }, [open, token, verified, onClose, onSuccess])

  if (!open) return null

  return (
    <div
      style={{
        position: 'fixed',
        top: 0,
        left: 0,
        right: 0,
        bottom: 0,
        backgroundColor: 'rgba(0, 0, 0, 0.65)',
        backdropFilter: 'blur(4px)',
        zIndex: 9999,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '16px',
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose()
        }
      }}
    >
      <div
        style={{
          width: 'min(480px, 96vw)',
          backgroundColor: '#18181f',
          color: '#f3f4f6',
          borderRadius: '16px',
          boxShadow: '0 20px 60px rgba(0, 0, 0, 0.6)',
          border: '1px solid rgba(255, 255, 255, 0.12)',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
        }}
      >
        {/* 顶部标题栏 */}
        <div
          style={{
            padding: '16px 20px',
            borderBottom: '1px solid rgba(255, 255, 255, 0.08)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span style={{ fontSize: '18px' }}>🧩</span>
            <div>
              <div style={{ fontWeight: 600, fontSize: '15px' }}>{title}</div>
              <div style={{ fontSize: '12px', color: '#9ca3af' }}>{hint}</div>
            </div>
          </div>
          <button
            onClick={onClose}
            style={{
              background: 'transparent',
              border: 'none',
              color: '#9ca3af',
              fontSize: '20px',
              cursor: 'pointer',
              padding: '4px 8px',
              borderRadius: '6px',
            }}
          >
            ✕
          </button>
        </div>

        {/* 内容区 */}
        <div style={{ padding: '16px 20px', display: 'flex', flexDirection: 'column', gap: '14px' }}>
          {verified ? (
            <div
              style={{
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
                padding: '40px 16px',
                textAlign: 'center',
                backgroundColor: 'rgba(16, 185, 129, 0.1)',
                border: '1px solid rgba(16, 185, 129, 0.3)',
                borderRadius: '12px',
              }}
            >
              <div style={{ fontSize: '48px', color: '#10b981', marginBottom: '12px' }}>✓</div>
              <div style={{ fontSize: '17px', fontWeight: 600, color: '#10b981', marginBottom: '6px' }}>
                滑块验证通过！
              </div>
              <div style={{ fontSize: '13px', color: '#d1fae5' }}>
                设备安全指纹与凭据已同步更新，系统将自动恢复原操作…
              </div>
            </div>
          ) : loading ? (
            <div
              style={{
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
                height: '320px',
                color: '#9ca3af',
                gap: '12px',
              }}
            >
              <div
                style={{
                  width: '32px',
                  height: '32px',
                  border: '3px solid rgba(255,255,255,0.15)',
                  borderTopColor: '#3b82f6',
                  borderRadius: '50%',
                  animation: 'spin 1s linear infinite',
                }}
              />
              <span style={{ fontSize: '13px' }}>正在准备安全验证组件…</span>
            </div>
          ) : error ? (
            <div
              style={{
                padding: '24px 16px',
                backgroundColor: 'rgba(239, 68, 68, 0.1)',
                border: '1px solid rgba(239, 68, 68, 0.3)',
                borderRadius: '12px',
                textAlign: 'center',
              }}
            >
              <div style={{ fontSize: '15px', color: '#ef4444', marginBottom: '12px' }}>{error}</div>
              <Button kind="primary" size="sm" onClick={() => void startSession()}>
                重新拉起验证
              </Button>
            </div>
          ) : url ? (
            <div style={{ position: 'relative', width: '100%', borderRadius: '12px', overflow: 'hidden' }}>
              <iframe
                ref={iframeRef}
                src={url}
                title="Douyin Slider Verification"
                style={{
                  width: '100%',
                  height: '380px',
                  border: 'none',
                  backgroundColor: '#181922',
                  display: 'block',
                }}
              />
            </div>
          ) : null}

          {/* 辅助工具栏 */}
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              paddingTop: '6px',
              fontSize: '12px',
              color: '#9ca3af',
            }}
          >
            <span>提示：拖动滑块对准缺口松开即可完成校验</span>
            <Row gap={8}>
              {safeExternalUrl(url) && !verified && (
                <button
                  className="btn btn-ghost btn-xs"
                  onClick={() => {
                    const safe = safeExternalUrl(url)
                    if (safe) window.open(safe, '_blank', 'width=460,height=540,noopener,noreferrer')
                  }}
                  title="在独立弹出窗口中打开验证页"
                >
                  ↗ 独立窗口
                </button>
              )}
              <button
                className="btn btn-ghost btn-xs"
                onClick={() => void startSession()}
                disabled={loading || verified}
              >
                ↻ 刷新
              </button>
            </Row>
          </div>
        </div>
      </div>
    </div>
  )
}
