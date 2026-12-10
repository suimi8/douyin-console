// Muse 多模态反代网关工作台（muse2api：对话 / 文生图 / 参考图生图 / 文生视频 / Cookie 号池 / 驱动配置）。
//
// 权限边界：
//   - 所有已登录用户：查看脱敏运行态、在线对话（流式/非流式 + 多轮亲和 + DuckDuckGo 联网）、文生图/文生视频创作、接入指引；
//   - 仅系统管理员：启停/重启服务、驱动与代理配置、Cookie 账号池导入/续期/额度探测、Chrome 扩展下载、客户端 Key 发行、一键同步底座与本机迁移。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ChangeEvent, CSSProperties } from 'react'
import { ApiError, api, getConsoleToken } from '../api'
import { getDeviceFingerprint } from '../lib/fingerprint'
import { usePermissions } from '../hooks/usePermissions'
import { toast } from '../components/Toast'
import MediaAssetLibrary from '../components/MediaAssetLibrary'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from '../components/StepWizard'
import {
  Badge,
  Button,
  Card,
  CopyButton,
  Empty,
  ErrorBox,
  Field,
  Input,
  Modal,
  Mono,
  Page,
  Select,
  Stack,
  StatRow,
  StatTile,
  Tabs,
  Textarea,
  Toggle,
  fmtNum,
  fmtTime,
} from '../components/ui'
import '../styles/ai-proxy.css'

import ProxyTaskHistoryPanel from '../components/ProxyTaskHistoryPanel'

type MuseTab = 'chat' | 'media' | 'assets' | 'history' | 'accounts' | 'keys' | 'config'
type MuseStepId = 'accounts' | 'service' | 'create' | 'integrate'

const MUSE_FLOW_KEY = 'proxy.muse'

interface MuseConfig {
  driver: 'browser' | 'mock' | 'http' | string
  headless: boolean
  chromium_path: string
  chromium_detected?: string
  browser_proxy: string
  warm_threads: number
  account_max_concurrency: number
  pool_strategy: 'affinity' | 'lru' | 'round_robin' | string
  keepalive_enabled: boolean
  media_retention_days: number
  request_log_retention_days: number
  port: number
  cdp_port: number
}

interface MuseStatus {
  running: boolean
  pid?: number | null
  host: string
  port: number
  cdp_port?: number
  driver: string
  headless?: boolean
  chromium_detected?: string
  base_url: string
  openai_base_url: string
  data_dir?: string
  runtime_ready: boolean
  accounts_count: number
  keys_count: number
  last_error?: string
  logs_tail?: string[]
  config?: MuseConfig
  is_admin?: boolean
}

interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
}

interface GeneratedImageItem {
  url?: string
  b64_json?: string
  revised_prompt?: string
}

interface MuseTaskRow {
  id: string
  kind?: string
  object?: string
  status: string
  progress?: number
  created_at?: number
  model?: string
  request?: Record<string, unknown>
  result?: { url?: string; mime?: string; data?: GeneratedImageItem[]; width?: number; height?: number } | null
  error?: { message?: string } | string | null
}

interface MuseAccountRow {
  id: string
  label?: string
  status?: string
  enabled?: boolean
  in_flight?: number
  inflight?: number
  cooldown_until?: number
  last_error?: string | null
  cookie_names?: string[]
  meta?: {
    quota?: {
      plan?: string
      weekly_pct?: number
      resets_in?: string
      extra_credits?: string
      checked_at?: number
    }
    [k: string]: unknown
  }
}

interface MuseKeyRow {
  id: string
  name?: string
  prefix?: string
  note?: string
  revoked?: boolean
  created_at?: number
  last_used_at?: number | null
  usage?: { total?: number; requests_24h?: number; errors_24h?: number }
}

interface MuseStatsResp {
  window?: string
  total?: number
  errors?: number
  avg_duration_ms?: number
  by_path?: Array<{ path: string; count: number; errors?: number }>
}

const IMAGE_SIZES = [
  { value: '1:1', label: '1:1 方形' },
  { value: '3:4', label: '3:4 小红书竖图' },
  { value: '4:3', label: '4:3 横图' },
  { value: '16:9', label: '16:9 宽屏' },
  { value: '9:16', label: '9:16 竖屏封面' },
]

const VIDEO_SIZES = [
  { value: '16:9', label: '16:9 横屏视频' },
  { value: '9:16', label: '9:16 竖屏短视频' },
  { value: '1:1', label: '1:1 方形视频' },
]

function parseOptionalVideoDuration(raw: string): number | undefined {
  const s = (raw || '').trim()
  if (!s) return undefined
  const n = Math.floor(Number(s))
  if (!Number.isFinite(n) || n < 1) return undefined
  return n
}

function authHeaders(json = true): Record<string, string> {
  const h: Record<string, string> = {}
  if (json) h['Content-Type'] = 'application/json'
  const tok = getConsoleToken()
  if (tok) {
    h['X-Console-Token'] = tok
    h.Authorization = `Bearer ${tok}`
  }
  const dfp = getDeviceFingerprint()
  if (dfp) h['X-Device-Fingerprint'] = dfp
  return h
}

function toErr(err: unknown, fallback: string): ApiError {
  if (err instanceof ApiError) return err
  const msg = err instanceof Error ? err.message : fallback
  return new ApiError(0, msg, [msg], 'server')
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '')
    reader.onerror = () => reject(new Error(`读取文件失败：${file.name}`))
    reader.readAsDataURL(file)
  })
}

/** 鉴权媒体展示组件：用 Header 拉取受保护的 /api/ai_proxies/muse/v1/media/... 转 Blob URL，绝不在 URL 中泄露 Token。 */
function MuseAuthMedia(props: {
  kind: 'image' | 'video'
  src: string
  alt?: string
  style?: CSSProperties
}) {
  const [blobUrl, setBlobUrl] = useState('')
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let active = true
    let created = ''
    setFailed(false)
    setBlobUrl('')
    if (!props.src) return () => {}
    if (props.src.startsWith('data:')) {
      setBlobUrl(props.src)
      return () => {}
    }

    fetch(props.src, {
      method: 'GET',
      headers: authHeaders(false),
      credentials: 'same-origin',
    })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.blob()
      })
      .then((blob) => {
        if (!active) return
        created = URL.createObjectURL(blob)
        setBlobUrl(created)
      })
      .catch(() => {
        if (active) setFailed(true)
      })

    return () => {
      active = false
      if (created) URL.revokeObjectURL(created)
    }
  }, [props.src])

  if (failed) {
    return (
      <div
        style={{
          ...props.style,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: 'var(--bg3)',
          color: 'var(--fg3)',
          fontSize: 12,
          minHeight: 120,
        }}
      >
        媒体加载失败（可能已过期或服务未运行）
      </div>
    )
  }
  if (!blobUrl) {
    return (
      <div
        style={{
          ...props.style,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: 'var(--bg3)',
          color: 'var(--fg3)',
          fontSize: 12,
          minHeight: 120,
        }}
      >
        加载中…
      </div>
    )
  }
  if (props.kind === 'video') {
    return (
      <video
        src={blobUrl}
        controls
        playsInline
        style={{ width: '100%', borderRadius: 10, background: '#000', ...props.style }}
      />
    )
  }
  return <img src={blobUrl} alt={props.alt || 'Muse 生成图'} style={props.style} />
}

export default function MuseProxyWorkbench(props: { embedded?: boolean }) {
  const { embedded = false } = props
  const { isAdmin } = usePermissions()
  const [flowMode] = useStepFlowMode(MUSE_FLOW_KEY)

  const [tab, setTab] = useState<MuseTab>('chat')
  const [activeStep, setActiveStep] = useState<MuseStepId>('accounts')
  const initialGuidedRef = useRef(false)
  const userPickedRef = useRef(false)
  const [status, setStatus] = useState<MuseStatus | null>(null)
  const [statusLoading, setStatusLoading] = useState(false)
  const [svcBusy, setSvcBusy] = useState(false)
  const [syncBusy, setSyncBusy] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)

  // ---------------- 1. 在线对话 ----------------
  const [chatModel, setChatModel] = useState('muse-chat')
  const [streamMode, setStreamMode] = useState(true)
  const [webSearchMode, setWebSearchMode] = useState(false)
  const [keepThread, setKeepThread] = useState(true)
  const [sessionId] = useState(() => `sess_${Math.random().toString(36).slice(2, 8)}`)
  const [systemPrompt, setSystemPrompt] = useState('')
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [chatInput, setChatInput] = useState('')
  const [chatBusy, setChatBusy] = useState(false)
  const chatEndRef = useRef<HTMLDivElement | null>(null)
  const abortRef = useRef<AbortController | null>(null)

  // ---------------- 2. 文生图 & 文生视频 ----------------
  const [imgPrompt, setImgPrompt] = useState('')
  const [imgSize, setImgSize] = useState('3:4')
  const [imgCount, setImgCount] = useState('1')
  const [imgTransparent, setImgTransparent] = useState(false)
  const [imgAsync, setImgAsync] = useState(false)
  const [imgRefDataUrl, setImgRefDataUrl] = useState('')
  const [imgBusy, setImgBusy] = useState(false)
  const [imgResults, setImgResults] = useState<GeneratedImageItem[]>([])
  const [imgTask, setImgTask] = useState<MuseTaskRow | null>(null)
  const refImgInputRef = useRef<HTMLInputElement | null>(null)

  const [vidPrompt, setVidPrompt] = useState('')
  const [vidSize, setVidSize] = useState('16:9')
  const [vidDuration, setVidDuration] = useState('')
  const [vidBusy, setVidBusy] = useState(false)
  const [vidTask, setVidTask] = useState<MuseTaskRow | null>(null)
  const [adminTasks, setAdminTasks] = useState<MuseTaskRow[]>([])
  const [autoSaveAssets, setAutoSaveAssets] = useState(true)
  const [assetSaveBusy, setAssetSaveBusy] = useState<Record<string, boolean>>({})
  const [savedAssetKeys, setSavedAssetKeys] = useState<Record<string, boolean>>({})
  const [assetsRefreshNonce, setAssetsRefreshNonce] = useState(0)
  const autoSavedKeysRef = useRef<Set<string>>(new Set())

  // ---------------- 3. 账号池 (Admin) ----------------
  const [accounts, setAccounts] = useState<MuseAccountRow[]>([])
  const [acctsLoading, setAcctsLoading] = useState(false)
  const [acctModalOpen, setAcctModalOpen] = useState(false)
  const [newAcctLabel, setNewAcctLabel] = useState('muse')
  const [newAcctCookieRaw, setNewAcctCookieRaw] = useState('')
  const [acctSaveBusy, setAcctSaveBusy] = useState(false)
  const [acctOpBusy, setAcctOpBusy] = useState<Record<string, boolean>>({})
  const [extDownloading, setExtDownloading] = useState(false)

  // ---------------- 4. 客户端 Key (Admin) ----------------
  const [keys, setKeys] = useState<MuseKeyRow[]>([])
  const [keysLoaded, setKeysLoaded] = useState(false)
  const [keysLoading, setKeysLoading] = useState(false)
  const [newKeyName, setNewKeyName] = useState('')
  const [newKeyNote, setNewKeyNote] = useState('')
  const [keyCreateBusy, setKeyCreateBusy] = useState(false)
  const [justCreatedKey, setJustCreatedKey] = useState('')

  // ---------------- 5. 引擎配置 & 日志 (Admin) ----------------
  const [cfgDriver, setCfgDriver] = useState('browser')
  const [cfgHeadless, setCfgHeadless] = useState(true)
  const [cfgChromium, setCfgChromium] = useState('')
  const [cfgProxy, setCfgProxy] = useState('')
  const [cfgPort, setCfgPort] = useState('18610')
  const [cfgCdpPort, setCfgCdpPort] = useState('19210')
  const [cfgWarmThreads, setCfgWarmThreads] = useState('0')
  const [cfgConcurrency, setCfgConcurrency] = useState('2')
  const [cfgPoolStrategy, setCfgPoolStrategy] = useState('affinity')
  const [cfgKeepalive, setCfgKeepalive] = useState(true)
  const [cfgSaveBusy, setCfgSaveBusy] = useState(false)
  const [migrateDir, setMigrateDir] = useState('')
  const [migrateBusy, setMigrateBusy] = useState(false)
  const [stats, setStats] = useState<MuseStatsResp | null>(null)

  const loadStatus = useCallback(async () => {
    setStatusLoading(true)
    try {
      const st = await api.get<MuseStatus>('/api/ai_proxies/muse/status')
      setStatus(st)
      if (st.config) {
        setCfgDriver(st.config.driver || 'browser')
        setCfgHeadless(Boolean(st.config.headless))
        setCfgChromium(st.config.chromium_path || '')
        setCfgProxy(st.config.browser_proxy || '')
        setCfgPort(String(st.config.port || 18610))
        setCfgCdpPort(String(st.config.cdp_port || 19210))
        setCfgWarmThreads(String(st.config.warm_threads ?? 0))
        setCfgConcurrency(String(st.config.account_max_concurrency ?? 2))
        setCfgPoolStrategy(st.config.pool_strategy || 'affinity')
        setCfgKeepalive(Boolean(st.config.keepalive_enabled ?? true))
      }
    } catch (e) {
      setErr(toErr(e, '获取 Muse 反代状态失败'))
    } finally {
      setStatusLoading(false)
    }
  }, [])

  const loadAccounts = useCallback(async () => {
    if (!isAdmin) return
    setAcctsLoading(true)
    try {
      const r = await api.get<{ data?: MuseAccountRow[] }>('/api/ai_proxies/muse/admin/accounts')
      setAccounts(Array.isArray(r?.data) ? r.data : [])
    } catch {
      setAccounts([])
    } finally {
      setAcctsLoading(false)
    }
  }, [isAdmin])

  const loadKeys = useCallback(async () => {
    if (!isAdmin) return
    setKeysLoading(true)
    try {
      const r = await api.get<{ data?: MuseKeyRow[] }>('/api/ai_proxies/muse/admin/keys')
      setKeys(Array.isArray(r?.data) ? r.data : [])
      setKeysLoaded(true)
    } catch {
      setKeys([])
    } finally {
      setKeysLoading(false)
    }
  }, [isAdmin])

  const loadAdminTasksAndStats = useCallback(async () => {
    if (!isAdmin) return
    try {
      const [tRes, sRes] = await Promise.all([
        api.get<{ data?: MuseTaskRow[] }>('/api/ai_proxies/muse/admin/tasks', { limit: 40 }),
        api.get<MuseStatsResp>('/api/ai_proxies/muse/admin/stats', { window: '24h' }),
      ])
      setAdminTasks(Array.isArray(tRes?.data) ? tRes.data : [])
      setStats(sRes || null)
    } catch {}
  }, [isAdmin])

  useEffect(() => {
    void loadStatus()
  }, [loadStatus])

  useEffect(() => {
    if ((tab === 'accounts' || activeStep === 'accounts') && isAdmin) void loadAccounts()
    if (!status?.running) return
    if (tab === 'keys' && isAdmin) void loadKeys()
    if ((tab === 'media' || tab === 'config') && isAdmin) void loadAdminTasksAndStats()
  }, [tab, activeStep, status?.running, isAdmin, loadAccounts, loadKeys, loadAdminTasksAndStats])

  // 首次状态加载后自动定位到首个待完成步骤，不劫持用户后续手动切换
  useEffect(() => {
    if (!status || initialGuidedRef.current || userPickedRef.current) return
    initialGuidedRef.current = true
    const hasAccountOrMock = (status.accounts_count ?? 0) > 0 || status.driver === 'mock'
    if (!hasAccountOrMock) {
      setActiveStep('accounts')
      if (isAdmin) setTab('accounts')
    } else if (!status.running) {
      setActiveStep('service')
    } else {
      setActiveStep('create')
      setTab('chat')
    }
  }, [status, isAdmin])

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, chatBusy])

  const saveMuseMediaToVault = useCallback(
    async (
      key: string,
      opts: { media_url?: string; b64_json?: string; kind: 'image' | 'video'; prompt?: string; silent?: boolean },
    ) => {
      if (!opts.media_url && !opts.b64_json) return
      setAssetSaveBusy((prev) => ({ ...prev, [key]: true }))
      try {
        await api.post(
          '/api/media_assets/import_from_muse',
          {
            media_url: opts.media_url || '',
            b64_json: opts.b64_json || '',
            kind: opts.kind,
            prompt: opts.prompt || '',
            tags: ['Muse', opts.kind === 'video' ? 'AI视频' : 'AI配图'],
          },
          undefined,
          60000,
        )
        setSavedAssetKeys((prev) => ({ ...prev, [key]: true }))
        setAssetsRefreshNonce((n) => n + 1)
        if (!opts.silent) {
          toast.success(`已永久存入全平台素材库（小红书 / 抖音均可直接选用）`)
        }
      } catch (e) {
        if (!opts.silent) setErr(toErr(e, '存入统一素材库失败'))
      } finally {
        setAssetSaveBusy((prev) => ({ ...prev, [key]: false }))
      }
    },
    [],
  )

  // 轮询异步图片任务
  useEffect(() => {
    if (!imgTask || !imgTask.id || ['completed', 'failed', 'cancelled', 'interrupted'].includes(imgTask.status)) {
      return
    }
    const timer = window.setInterval(() => {
      api
        .get<MuseTaskRow>(`/api/ai_proxies/muse/v1/images/generations/${encodeURIComponent(imgTask.id)}`)
        .then((t) => {
          setImgTask(t)
          if (t.status === 'completed' && Array.isArray(t.result?.data)) {
            setImgResults(t.result.data)
            toast.success('异步文生图已完成')
            if (autoSaveAssets) {
              t.result.data.forEach((im, idx) => {
                const k = `async_img_${t.id}_${idx}`
                if (autoSavedKeysRef.current.has(k)) return
                autoSavedKeysRef.current.add(k)
                void saveMuseMediaToVault(k, {
                  media_url: im.url,
                  b64_json: im.b64_json,
                  kind: 'image',
                  prompt: im.revised_prompt || imgPrompt,
                  silent: true,
                })
              })
            }
          } else if (t.status === 'failed') {
            toast.warn(typeof t.error === 'string' ? t.error : t.error?.message || '文生图任务失败')
          }
        })
        .catch(() => {})
    }, 3000)
    return () => window.clearInterval(timer)
  }, [imgTask, autoSaveAssets, imgPrompt, saveMuseMediaToVault])

  // 轮询异步视频任务
  useEffect(() => {
    if (!vidTask || !vidTask.id || ['completed', 'failed', 'cancelled', 'interrupted'].includes(vidTask.status)) {
      return
    }
    const timer = window.setInterval(() => {
      api
        .get<MuseTaskRow>(`/api/ai_proxies/muse/v1/videos/${encodeURIComponent(vidTask.id)}`)
        .then((t) => {
          setVidTask(t)
          if (t.status === 'completed') {
            toast.success('Muse 文生视频渲染完成！')
            if (autoSaveAssets && t.result?.url) {
              const k = `vid_${t.id}`
              if (!autoSavedKeysRef.current.has(k)) {
                autoSavedKeysRef.current.add(k)
                void saveMuseMediaToVault(k, {
                  media_url: t.result.url,
                  kind: 'video',
                  prompt: vidPrompt,
                  silent: true,
                })
              }
            }
          } else if (t.status === 'failed') {
            toast.warn(typeof t.error === 'string' ? t.error : t.error?.message || '视频生成任务失败')
          }
        })
        .catch(() => {})
    }, 3500)
    return () => window.clearInterval(timer)
  }, [vidTask, autoSaveAssets, vidPrompt, saveMuseMediaToVault])

  // ---------------- 服务启停与底座同步 (Admin) ----------------

  const handleServiceAction = async (act: 'start' | 'stop' | 'restart', overrideDriver?: string) => {
    setSvcBusy(true)
    setErr(null)
    try {
      const payload = overrideDriver ? { driver: overrideDriver } : {}
      const r = await api.post<MuseStatus>(`/api/ai_proxies/muse/${act}`, payload, undefined, 45000)
      setStatus(r)
      toast.success(
        act === 'stop'
          ? 'Muse 反代服务已停止'
          : `Muse 反代服务已启动（:${r.port} · ${r.driver} 模式）`,
      )
      if (act !== 'stop' && isAdmin) {
        void loadAccounts()
        void loadKeys()
      }
    } catch (e) {
      setErr(toErr(e, `Muse 服务 ${act} 失败`))
    } finally {
      setSvcBusy(false)
    }
  }

  const handleSyncToLlm = async () => {
    setSyncBusy(true)
    setErr(null)
    try {
      const r = await api.post<{ ok?: boolean; provider_id?: string; added_models?: string[] }>(
        '/api/ai_proxies/muse/admin/sync-llm',
        {},
        undefined,
        45000,
      )
      toast.success(`已同步至全站大模型底座 (${r.provider_id || 'muse_pool_proxy'})`)
    } catch (e) {
      setErr(toErr(e, '同步至大模型底座失败'))
    } finally {
      setSyncBusy(false)
    }
  }

  // ---------------- 1. 对话发送 ----------------

  const stopChat = () => {
    try {
      abortRef.current?.abort()
    } catch {}
    abortRef.current = null
    setChatBusy(false)
  }

  const sendChat = async () => {
    const prompt = chatInput.trim()
    if (!prompt || chatBusy) return
    setErr(null)
    setChatInput('')
    setChatBusy(true)

    const nextHistory: ChatMessage[] = [...messages, { role: 'user', content: prompt }]
    const apiMsgs: Array<{ role: string; content: string }> = []
    if (systemPrompt.trim()) apiMsgs.push({ role: 'system', content: systemPrompt.trim() })
    for (const m of nextHistory) apiMsgs.push({ role: m.role, content: m.content })

    const reqBody: Record<string, unknown> = {
      model: chatModel,
      messages: apiMsgs,
      stream: streamMode,
      web_search: webSearchMode,
    }
    if (keepThread) reqBody.user = sessionId

    setMessages([...nextHistory, { role: 'assistant', content: '' }])
    const ac = new AbortController()
    abortRef.current = ac

    try {
      const resp = await fetch('/api/ai_proxies/muse/v1/chat/completions', {
        method: 'POST',
        headers: authHeaders(true),
        body: JSON.stringify(reqBody),
        signal: ac.signal,
      })
      if (!resp.ok) {
        let msg = `HTTP ${resp.status}`
        try {
          const j = await resp.json()
          msg = j?.detail || j?.error?.message || msg
        } catch {}
        throw new Error(msg)
      }

      if (!streamMode) {
        const data = await resp.json()
        const txt = String(data?.choices?.[0]?.message?.content ?? '')
        setMessages((prev) => {
          const copy = [...prev]
          copy[copy.length - 1] = { role: 'assistant', content: txt || '（未返回文本内容）' }
          return copy
        })
        return
      }

      const reader = resp.body?.getReader()
      if (!reader) throw new Error('浏览器未提供流式读取器')
      const decoder = new TextDecoder('utf-8')
      let buf = ''
      let acc = ''

      while (true) {
        const { value, done } = await reader.read()
        if (done) break
        buf += decoder.decode(value, { stream: true })
        const lines = buf.split(/\r?\n/)
        buf = lines.pop() ?? ''
        for (const rawLine of lines) {
          const line = rawLine.trim()
          if (!line.startsWith('data:')) continue
          const payload = line.slice(5).trim()
          if (!payload || payload === '[DONE]') continue
          try {
            const obj = JSON.parse(payload)
            if (obj?.error) {
              throw new Error(typeof obj.error === 'string' ? obj.error : obj.error?.message || '流式错误')
            }
            const delta = obj?.choices?.[0]?.delta?.content
            if (typeof delta === 'string' && delta) {
              acc += delta
              setMessages((prev) => {
                const copy = [...prev]
                copy[copy.length - 1] = { role: 'assistant', content: acc }
                return copy
              })
            }
          } catch (pe) {
            if (pe instanceof Error && !pe.message.includes('JSON')) throw pe
          }
        }
      }
      if (!acc) {
        setMessages((prev) => {
          const copy = [...prev]
          copy[copy.length - 1] = { role: 'assistant', content: '（模型未返回内容，请检查 Muse 账号池或驱动模式）' }
          return copy
        })
      }
    } catch (e: unknown) {
      if ((e as { name?: string })?.name === 'AbortError') {
        toast.info('已停止本次生成')
        return
      }
      const ae = toErr(e, 'Muse 对话失败')
      setErr(ae)
      setMessages((prev) => {
        const copy = [...prev]
        if (copy.length > 0 && copy[copy.length - 1].role === 'assistant' && !copy[copy.length - 1].content) {
          copy[copy.length - 1] = { role: 'assistant', content: `⚠️ 调用失败：${ae.message}` }
        }
        return copy
      })
    } finally {
      abortRef.current = null
      setChatBusy(false)
    }
  }

  // ---------------- 2. 文生图 & 文生视频 ----------------

  const handleSelectRefImg = async (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0]
    e.target.value = ''
    if (!f) return
    if (f.size > 6 * 1024 * 1024) {
      toast.warn('参考图不能超过 6MB')
      return
    }
    const du = await readFileAsDataUrl(f)
    setImgRefDataUrl(du)
    toast.success(`已载入参考图：${f.name}`)
  }

  const handleGenerateImage = async () => {
    const p = imgPrompt.trim()
    if (!p) {
      toast.warn('请先输入图片提示词')
      return
    }
    setImgBusy(true)
    setErr(null)
    setImgTask(null)
    try {
      const payload: Record<string, unknown> = {
        model: 'muse-image',
        prompt: p,
        size: imgSize,
        n: Math.max(1, Math.min(4, Number(imgCount) || 1)),
        response_format: 'url',
        async: imgAsync,
      }
      if (imgTransparent) payload.background = 'transparent'
      if (imgRefDataUrl) payload.image = imgRefDataUrl

      const r = await api.post<MuseTaskRow & { data?: GeneratedImageItem[] }>(
        '/api/ai_proxies/muse/v1/images/generations',
        payload,
        undefined,
        240000,
      )
      if (imgAsync && r.id) {
        setImgTask(r)
        toast.success(`已创建异步生图任务 ${r.id}，正在自动轮询…`)
      } else if (Array.isArray(r.data)) {
        setImgResults(r.data)
        toast.success(`已生成 ${r.data.length} 张 Muse 图片${autoSaveAssets ? '，正在自动归档至素材库' : ''}`)
        if (autoSaveAssets) {
          r.data.forEach((im, idx) => {
            const k = `img_${Date.now()}_${idx}`
            void saveMuseMediaToVault(k, {
              media_url: im.url,
              b64_json: im.b64_json,
              kind: 'image',
              prompt: im.revised_prompt || p,
              silent: true,
            })
          })
        }
      }
    } catch (e) {
      setErr(toErr(e, 'Muse 文生图失败'))
    } finally {
      setImgBusy(false)
    }
  }

  const handleGenerateVideo = async () => {
    const p = vidPrompt.trim()
    if (!p) {
      toast.warn('请先输入视频提示词')
      return
    }
    setVidBusy(true)
    setErr(null)
    try {
      const parsedDur = parseOptionalVideoDuration(vidDuration)
      const body: Record<string, unknown> = {
        model: 'muse-video',
        prompt: p,
        size: vidSize,
      }
      if (parsedDur !== undefined) {
        body.duration = parsedDur
      }
      const r = await api.post<MuseTaskRow>(
        '/api/ai_proxies/muse/v1/videos',
        body,
        undefined,
        60000,
      )
      setVidTask(r)
      toast.success(`已提交文生视频任务 ${r.id}，正在自动轮询渲染进度…`)
    } catch (e) {
      setErr(toErr(e, '创建文生视频任务失败'))
    } finally {
      setVidBusy(false)
    }
  }

  // ---------------- 3. 账号池操作 (Admin) ----------------

  const handleAddAccount = async () => {
    const raw = newAcctCookieRaw.trim()
    if (!raw) {
      toast.warn('请粘贴 muse.ai 的 Cookie（支持原始 Cookie 头 / EditThisCookie JSON / 字典）')
      return
    }
    setAcctSaveBusy(true)
    setErr(null)
    try {
      let parsedCookies: unknown = raw
      if (raw.startsWith('{') || raw.startsWith('[')) {
        try {
          parsedCookies = JSON.parse(raw)
        } catch {
          throw new Error('JSON 格式有误，请检查后重试（或直接粘贴浏览器原始 Cookie 请求头）')
        }
      }
      const r = await api.post<{ account?: MuseAccountRow; missing_cookies?: string[] }>(
        '/api/ai_proxies/muse/admin/accounts',
        {
          label: newAcctLabel.trim() || 'muse',
          cookies: parsedCookies,
          enabled: true,
        },
        undefined,
        30000,
      )
      setNewAcctCookieRaw('')
      setAcctModalOpen(false)
      if (r.missing_cookies && r.missing_cookies.length > 0) {
        toast.warn(`账号已导入，但缺少关键 Cookie：${r.missing_cookies.join(', ')}`, { title: '请补齐 Cookie' })
      } else {
        toast.success(`Muse 账号「${r.account?.label || newAcctLabel}」已导入账号池`)
      }
      await loadAccounts()
      void loadStatus()
    } catch (e) {
      setErr(toErr(e, '导入 Muse 账号失败'))
    } finally {
      setAcctSaveBusy(false)
    }
  }

  const handleAccountAction = async (aid: string, act: 'renew' | 'reset' | 'quota' | 'toggle' | 'delete', enabled?: boolean) => {
    setAcctOpBusy((prev) => ({ ...prev, [aid]: true }))
    setErr(null)
    try {
      if (act === 'delete') {
        await api.del(`/api/ai_proxies/muse/admin/accounts/${encodeURIComponent(aid)}`)
        toast.success('已移除账号')
      } else if (act === 'toggle') {
        await api.patch(`/api/ai_proxies/muse/admin/accounts/${encodeURIComponent(aid)}`, { enabled: !enabled })
        toast.success(!enabled ? '已启用账号' : '已停用账号')
      } else if (act === 'reset') {
        await api.post(`/api/ai_proxies/muse/admin/accounts/${encodeURIComponent(aid)}/reset`, {})
        toast.success('已重置账号状态与冷却')
      } else if (act === 'renew') {
        await api.post(`/api/ai_proxies/muse/admin/accounts/${encodeURIComponent(aid)}/renew`, {}, undefined, 60000)
        toast.success('会话续期 & VM 唤醒已执行')
      } else if (act === 'quota') {
        const q = await api.get<{ quota?: { plan?: string; weekly_pct?: number } }>(
          `/api/ai_proxies/muse/admin/accounts/${encodeURIComponent(aid)}/quota`,
          { refresh: true },
          60000,
        )
        toast.success(`额度快照已更新：${q.quota?.plan || '已查询'}${q.quota?.weekly_pct != null ? ` (${q.quota.weekly_pct}%)` : ''}`)
      }
      await loadAccounts()
      void loadStatus()
    } catch (e) {
      setErr(toErr(e, '账号操作失败'))
    } finally {
      setAcctOpBusy((prev) => ({ ...prev, [aid]: false }))
    }
  }

  const handleDownloadExtension = async () => {
    setExtDownloading(true)
    try {
      const resp = await fetch('/api/ai_proxies/muse/admin/extension.zip', {
        method: 'GET',
        headers: authHeaders(false),
        credentials: 'same-origin',
      })
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
      const blob = await resp.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = 'muse2api-extension.zip'
      a.click()
      URL.revokeObjectURL(url)
      toast.success('已下载 Muse Chrome Cookie 导入扩展压缩包')
    } catch (e) {
      setErr(toErr(e, '下载扩展失败（请先启动 Muse 服务）'))
    } finally {
      setExtDownloading(false)
    }
  }

  // ---------------- 4. Key 管理 (Admin) ----------------

  const handleCreateKey = async () => {
    const nm = newKeyName.trim()
    if (!nm) {
      toast.warn('请输入 Key 名称')
      return
    }
    setKeyCreateBusy(true)
    setErr(null)
    try {
      const r = await api.post<{ api_key?: string; key?: MuseKeyRow }>(
        '/api/ai_proxies/muse/admin/keys',
        { name: nm, note: newKeyNote.trim() },
      )
      setNewKeyName('')
      setNewKeyNote('')
      if (r.api_key) setJustCreatedKey(r.api_key)
      toast.success('已签发新 Muse 客户端 API Key（仅展示一次，请妥善保存）')
      await loadKeys()
      void loadStatus()
    } catch (e) {
      setErr(toErr(e, '创建 API Key 失败'))
    } finally {
      setKeyCreateBusy(false)
    }
  }

  const handleDeleteKey = async (kid: string) => {
    try {
      await api.del(`/api/ai_proxies/muse/admin/keys/${encodeURIComponent(kid)}`)
      toast.success('已删除 API Key')
      await loadKeys()
      void loadStatus()
    } catch (e) {
      setErr(toErr(e, '删除 API Key 失败'))
    }
  }

  // ---------------- 5. 引擎配置与本地迁移 (Admin) ----------------

  const handleSaveConfig = async (restartAfter: boolean) => {
    setCfgSaveBusy(true)
    setErr(null)
    try {
      const r = await api.post<{ ok?: boolean; restarted?: boolean }>(
        '/api/ai_proxies/muse/admin/config',
        {
          driver: cfgDriver,
          headless: cfgHeadless,
          chromium_path: cfgChromium.trim(),
          browser_proxy: cfgProxy.trim(),
          port: Number(cfgPort) || 18610,
          cdp_port: Number(cfgCdpPort) || 19210,
          warm_threads: Math.max(0, Number(cfgWarmThreads) || 0),
          account_max_concurrency: Math.max(1, Number(cfgConcurrency) || 2),
          pool_strategy: cfgPoolStrategy,
          keepalive_enabled: cfgKeepalive,
          restart: restartAfter,
        },
        undefined,
        45000,
      )
      toast.success(r.restarted ? '配置已保存并自动重启 Muse 引擎' : '配置已保存（重启服务后生效）')
      await loadStatus()
    } catch (e) {
      setErr(toErr(e, '保存引擎配置失败'))
    } finally {
      setCfgSaveBusy(false)
    }
  }

  const handleMigrateCompanion = async () => {
    setMigrateBusy(true)
    setErr(null)
    try {
      const r = await api.post<{ copied?: string[]; source_dir?: string }>(
        '/api/ai_proxies/muse/admin/import-local',
        { source_dir: migrateDir.trim() },
        undefined,
        45000,
      )
      const list = r.copied || []
      if (list.length > 0) toast.success(`已从 ${r.source_dir} 迁移：${list.join(', ')}`)
      else toast.warn(`目录 ${r.source_dir} 中未找到 accounts.json 或 keys.json`)
      await loadStatus()
      void loadAccounts()
      void loadKeys()
    } catch (e) {
      setErr(toErr(e, '从本机目录迁移失败'))
    } finally {
      setMigrateBusy(false)
    }
  }

  const accountsCount = status?.accounts_count ?? 0
  const keysCount = keysLoaded ? keys.length : (status?.keys_count ?? 0)
  const acctReady = accountsCount > 0 || status?.driver === 'mock'
  const needsAccountBeforeStart = accountsCount === 0 && status?.driver !== 'mock'
  const svcRunning = Boolean(status?.running)
  const createDone = messages.length > 0 || imgResults.length > 0 || Boolean(vidTask?.result?.url)
  const savedAssetsCount = Object.keys(savedAssetKeys).length
  const integrateDone = savedAssetsCount > 0 || keysCount > 0

  const handleStepChange = useCallback((nextStep: MuseStepId) => {
    userPickedRef.current = true
    setActiveStep(nextStep)
    if (nextStep === 'accounts') {
      if (isAdmin) setTab('accounts')
    } else if (nextStep === 'create') {
      setTab((cur) => (cur === 'chat' || cur === 'media' ? cur : 'chat'))
    } else if (nextStep === 'integrate') {
      setTab((cur) => (cur === 'assets' || cur === 'keys' || (cur === 'config' && isAdmin) ? cur : 'assets'))
    }
  }, [isAdmin])

  const handleTabChange = useCallback((nextTab: MuseTab) => {
    userPickedRef.current = true
    setTab(nextTab)
    if (nextTab === 'accounts') {
      setActiveStep('accounts')
    } else if (nextTab === 'chat' || nextTab === 'media') {
      setActiveStep('create')
    } else {
      setActiveStep('integrate')
    }
  }, [])

  const wizardSteps = useMemo<WizardStepDef<MuseStepId>[]>(() => [
    {
      id: 'accounts',
      title: '绑定 Muse 账号',
      desc: status?.driver === 'mock'
        ? 'Mock 离线调试模式已就绪（免账号）'
        : isAdmin
          ? '导入 muse.ai Cookie 或从本机目录一键迁移账号'
          : '核验共享 Muse 号池的账号绑定与可用状态',
      done: acctReady,
      badge: `${accountsCount} 账号`,
    },
    {
      id: 'service',
      title: '启动 Muse 多模态网关',
      desc: svcRunning
        ? `已运行于 :${status?.port ?? cfgPort}（${status?.driver || cfgDriver} 模式）`
        : '账号就绪后启动 muse2api Sidecar 网关',
      done: svcRunning,
      unlocked: acctReady || svcRunning,
      lockReason: '请先在第 1 步绑定至少 1 个 Muse 账号（或切换 Mock 驱动）后再启动网关',
      badge: svcRunning ? '运行中' : '未启动',
    },
    {
      id: 'create',
      title: '在线对话与图/视频创作',
      desc: '体验 muse-chat 流式对话、文生图 / 参考图重绘与文生视频',
      done: createDone,
      unlocked: acctReady && svcRunning,
      lockReason: '请先在第 2 步启动 Muse 多模态网关后再开始对话与创作',
      badge: createDone
        ? (messages.length > 0 ? `${messages.length} 对话` : imgResults.length > 0 ? `${imgResults.length} 图` : '视频已成')
        : '待创作',
    },
    {
      id: 'integrate',
      title: '素材入库与 API Key 接入',
      desc: '浏览共享素材库、复制 OpenAI 接入地址或管理客户端 Key',
      done: integrateDone,
      optional: true,
      unlocked: acctReady && svcRunning && (createDone || integrateDone),
      lockReason: '请先完成网关启动与对话/创作体验，或切换顶部「🎛️ 自定义操作」自由直达',
      badge: savedAssetsCount > 0 ? `入库 ${savedAssetsCount}` : keysCount > 0 ? `${keysCount} Key` : '可选',
    },
  ], [
    status?.driver,
    status?.port,
    isAdmin,
    acctReady,
    accountsCount,
    svcRunning,
    cfgPort,
    cfgDriver,
    createDone,
    messages.length,
    imgResults.length,
    integrateDone,
    savedAssetsCount,
    keysCount,
  ])

  const footerHints = useMemo(() => {
    if (activeStep === 'accounts') {
      return {
        pending: isAdmin
          ? '请先点击「+ 导入 Muse 账号」绑定至少 1 个 muse.ai Cookie（或前往引擎配置启用 Mock 驱动）'
          : '当前共享号池尚未绑定 Muse 账号，请联系管理员完成导入后刷新状态',
        ready: status?.driver === 'mock'
          ? 'Mock 离线调试驱动已就绪，可前往第 2 步启动 Muse 网关'
          : `已绑定 ${accountsCount} 个 Muse 账号，可前往第 2 步启动 Muse 多模态网关`,
      }
    }
    if (activeStep === 'service') {
      return {
        pending: needsAccountBeforeStart
          ? '零账号禁止启动空反代，请先返回第 1 步绑定 Muse 账号'
          : isAdmin
            ? '点击上方「▶ 启动 Muse 网关」拉起多模态 Sidecar 服务'
            : 'Muse 网关尚未启动，请等待管理员启动后点击刷新状态',
        ready: `Muse 多模态网关已运行于 :${status?.port ?? cfgPort}，可前往第 3 步开始对话与图/视频创作`,
      }
    }
    if (activeStep === 'create') {
      return {
        pending: svcRunning
          ? '发送一句对话或生成一张图 / 一段视频即可标记本步完成（也可随时进入第 4 步查看素材库与接入指引）'
          : '请先启动 Muse 多模态网关后再执行在线对话或图/视频创作',
        ready: '已完成对话或图/视频创作验证，可前往第 4 步查看共享素材库或配置 API Key 接入',
      }
    }
    return {
      pending: '本步为可选步骤：可浏览全平台共享素材库、复制 OpenAI Base URL 或签发独立客户端 Key',
      ready: '素材入库与 API Key 接入均已就绪，可将 Muse 网关同步至全站大模型底座',
    }
  }, [activeStep, isAdmin, status?.driver, status?.port, accountsCount, needsAccountBeforeStart, cfgPort, svcRunning])

  const tabsList = [
    { key: 'chat', label: '💬 在线对话' },
    { key: 'media', label: '🎨 文生图 & 文生视频' },
    { key: 'assets', label: '📦 素材库（全平台共享）' },
    { key: 'history', label: '📜 历史任务与过程' },
    ...(isAdmin ? [{ key: 'accounts', label: '👥 Muse 账号池', count: status?.accounts_count || undefined }] : []),
    { key: 'keys', label: '🔑 Key & 接入指引' },
    ...(isAdmin ? [{ key: 'config', label: '⚙️ 引擎配置 & 日志' }] : []),
  ]

  const activeTabForBar =
    activeStep === 'service' || (activeStep === 'accounts' && !isAdmin) ? '' : tab

  const body = (
    <Stack gap={14}>
      {/* 顶部 Hero 状态条 */}
      <div className="aip-hero">
        <div className="aip-hero-top">
          <div className="aip-hero-title">
            <span style={{ fontSize: 22 }}>🎨</span>
            <h2>Muse 多模态反代网关 (muse2api)</h2>
            <Badge tone={status?.running ? 'ok' : 'warn'}>
              {status?.running ? `运行中 :${status.port}` : '未启动'}
            </Badge>
            <Badge tone="info">驱动: {status?.driver || cfgDriver}</Badge>
            <Badge tone="neutral">号池账号 {status?.accounts_count ?? 0} 个</Badge>
          </div>
          <div className="aip-hero-actions">
            {isAdmin && (
              <>
                {!status?.running ? (
                  needsAccountBeforeStart ? (
                    <>
                      <Button
                        size="sm"
                        kind="primary"
                        onClick={() => {
                          userPickedRef.current = true
                          setActiveStep('accounts')
                          setTab('accounts')
                          setAcctModalOpen(true)
                        }}
                      >
                        + 先绑定 Muse 账号
                      </Button>
                      <Button
                        size="sm"
                        kind="ghost"
                        disabled
                        title="未绑定任何账号，禁止启动空反代（或切换 Mock 驱动）"
                      >
                        ▶ 启动 Muse 网关（需先绑号）
                      </Button>
                    </>
                  ) : (
                    <Button size="sm" kind="primary" busy={svcBusy} onClick={() => void handleServiceAction('start')}>
                      ▶ 启动 Muse 网关
                    </Button>
                  )
                ) : (
                  <>
                    <Button size="sm" kind="ghost" busy={svcBusy} onClick={() => void handleServiceAction('restart')}>
                      🔄 重启
                    </Button>
                    <Button size="sm" kind="danger" busy={svcBusy} onClick={() => void handleServiceAction('stop')}>
                      ⏹ 停止
                    </Button>
                  </>
                )}
                <Button
                  size="sm"
                  kind="ghost"
                  busy={syncBusy}
                  disabled={!status?.running && (status?.accounts_count ?? 0) === 0}
                  title={!status?.running && (status?.accounts_count ?? 0) === 0 ? '请先绑定账号后再同步' : undefined}
                  onClick={() => void handleSyncToLlm()}
                >
                  🔗 同步至大模型底座
                </Button>
              </>
            )}
            <Button size="sm" kind="ghost" busy={statusLoading} onClick={() => void loadStatus()}>
              刷新状态
            </Button>
          </div>
        </div>
        <div style={{ fontSize: 13, color: 'var(--fg2)', lineHeight: 1.55 }}>
          将 <strong>muse.ai</strong> 的多轮对话（<Mono>muse-chat</Mono>）、文生图/参考图重绘（<Mono>muse-image</Mono>）与文生视频（<Mono>muse-video</Mono>）封装为标准 OpenAI 兼容网关，支持 Chromium CDP 真实号池与 Mock 离线调试双驱动。
        </div>
      </div>

      {err && <ErrorBox error={err} onClose={() => setErr(null)} />}

      <StepWizardBar
        compact
        flowKey={MUSE_FLOW_KEY}
        title="Muse 多模态网关 · 4 步向导"
        steps={wizardSteps}
        activeId={activeStep}
        onChange={handleStepChange}
      />

      <Tabs active={activeTabForBar} onChange={(k) => handleTabChange(k as MuseTab)} tabs={tabsList} />

      <div className="wiz-panel-stage">
        {/* ==================== STEP 1: 绑定 Muse 账号（非管理员号池状态） ==================== */}
        {activeStep === 'accounts' && !isAdmin && (
          <Stack gap={14}>
            <StepStageBanner
              stepNumber={1}
              title="绑定 Muse 账号（共享号池状态）"
              subtitle="当前为成员视图：Muse 账号池由系统管理员统一导入维护，就绪后即可直接使用"
              actions={
                <Button size="sm" kind="ghost" busy={statusLoading} onClick={() => void loadStatus()}>
                  🔄 刷新号池状态
                </Button>
              }
            />
            <Card
              title="👥 共享 Muse 号池就绪状态"
              subtitle="系统管理员在账号池导入 muse.ai Cookie（或开启 Mock 驱动）后，全员免配可用"
            >
              <Stack gap={12}>
                <StatRow>
                  <StatTile label="绑定账号数" value={`${accountsCount} 个`} />
                  <StatTile label="上游驱动模式" value={status?.driver || cfgDriver} />
                  <StatTile label="网关状态" value={svcRunning ? `运行中 :${status?.port ?? cfgPort}` : '未启动'} />
                  <StatTile label="本步结论" value={acctReady ? '✅ 已就绪' : '⏳ 待管理员绑号'} />
                </StatRow>
                {!acctReady ? (
                  <div className="aip-admin-banner">
                    <span>
                      ⚠️ 当前共享号池暂未绑定 Muse 账号（0 账号），请联系管理员在账号池导入 muse.ai Cookie 或开启 Mock 体验模式。
                    </span>
                    <Button size="sm" kind="ghost" busy={statusLoading} onClick={() => void loadStatus()}>
                      重新检查
                    </Button>
                  </div>
                ) : (
                  <div className="aip-toast" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                    <span>
                      ✅ {status?.driver === 'mock' ? 'Mock 离线体验驱动已启用，可直接继续。' : `共享号池已就绪（共 ${accountsCount} 个 Muse 账号），可继续核验并进入创作。`}
                    </span>
                    <Button size="sm" kind="primary" onClick={() => handleStepChange(svcRunning ? 'create' : 'service')}>
                      {svcRunning ? '💬 直达第 3 步开始对话与创作 →' : '前往第 2 步查看网关状态 →'}
                    </Button>
                  </div>
                )}
              </Stack>
            </Card>
          </Stack>
        )}

        {/* ==================== STEP 2: 启动 Muse 多模态网关 ==================== */}
        {activeStep === 'service' && (
          <Stack gap={14}>
            <StepStageBanner
              stepNumber={2}
              title="启动 Muse 多模态网关"
              subtitle="核验账号池与驱动配置后启动 muse2api Sidecar，监听标准 OpenAI 兼容端点"
              actions={
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  {isAdmin && (
                    <Button size="sm" kind="ghost" onClick={() => handleTabChange('config')}>
                      ⚙️ 驱动与端口配置
                    </Button>
                  )}
                  <Button size="sm" kind="ghost" busy={statusLoading} onClick={() => void loadStatus()}>
                    🔄 刷新状态
                  </Button>
                </div>
              }
            />

            {needsAccountBeforeStart && (
              <div className="aip-admin-banner">
                <span>
                  ⚠️ {flowMode === 'custom' ? '自定义模式前置提醒：' : ''}当前 Muse 账号池为 0 个账号且非 Mock 模式，受零账号启动守卫保护，需先绑定账号后才能启动网关。
                </span>
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => {
                      handleStepChange('accounts')
                      if (isAdmin) setAcctModalOpen(true)
                    }}
                  >
                    ← {isAdmin ? '前往第 1 步导入 Muse 账号' : '返回第 1 步查看号池状态'}
                  </Button>
                  {isAdmin && (
                    <Button size="sm" kind="ghost" onClick={() => handleTabChange('config')}>
                      切换 Mock 离线驱动
                    </Button>
                  )}
                </div>
              </div>
            )}

            <Card
              title="🚀 Muse 多模态网关服务控制台"
              subtitle={
                status?.chromium_detected
                  ? `本机浏览器已就绪：${status.chromium_detected}`
                  : '支持 Chromium CDP 真实号池驱动与 Mock 离线联调驱动'
              }
            >
              <Stack gap={12}>
                <StatRow>
                  <StatTile label="服务状态" value={svcRunning ? '🟢 运行中' : '⚪ 未启动'} />
                  <StatTile label="驱动模式" value={status?.driver || cfgDriver} />
                  <StatTile label="号池账号" value={`${accountsCount} 个`} />
                  <StatTile label="监听端口 / CDP" value={`${status?.port ?? cfgPort} / ${status?.cdp_port ?? cfgCdpPort}`} />
                </StatRow>

                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 13 }}>
                  <span className="muted">OpenAI 兼容地址：</span>
                  <Mono>{status?.openai_base_url || `http://127.0.0.1:${status?.port ?? cfgPort}/v1`}</Mono>
                  <CopyButton
                    text={status?.openai_base_url || `http://127.0.0.1:${status?.port ?? cfgPort}/v1`}
                    label="复制地址"
                  />
                </div>

                {status?.last_error && (
                  <div style={{ padding: '8px 12px', borderRadius: 8, background: 'rgba(239,68,68,0.08)', border: '1px solid rgba(239,68,68,0.3)', fontSize: 12.5, color: '#dc2626' }}>
                    最近运行异常：{status.last_error}
                  </div>
                )}

                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  {isAdmin ? (
                    !svcRunning ? (
                      <>
                        <Button
                          kind="primary"
                          busy={svcBusy}
                          disabled={needsAccountBeforeStart}
                          title={needsAccountBeforeStart ? '未绑定任何账号，禁止启动空反代（请先在第 1 步绑号或切换 Mock 驱动）' : '启动 Muse 多模态网关'}
                          onClick={() => void handleServiceAction('start')}
                        >
                          {needsAccountBeforeStart ? '▶ 启动 Muse 网关（需先绑号）' : '▶ 启动 Muse 网关'}
                        </Button>
                        {needsAccountBeforeStart && (
                          <Button
                            kind="ghost"
                            onClick={() => {
                              handleStepChange('accounts')
                              setAcctModalOpen(true)
                            }}
                          >
                            + 前往第 1 步绑定 Muse 账号
                          </Button>
                        )}
                      </>
                    ) : (
                      <>
                        <Button kind="primary" onClick={() => handleStepChange('create')}>
                          💬 进入第 3 步：对话与图/视频创作 →
                        </Button>
                        <Button kind="ghost" busy={svcBusy} onClick={() => void handleServiceAction('restart')}>
                          🔄 重启网关
                        </Button>
                        <Button kind="danger" busy={svcBusy} onClick={() => void handleServiceAction('stop')}>
                          ⏹ 停止网关
                        </Button>
                        <Button kind="ghost" busy={syncBusy} onClick={() => void handleSyncToLlm()}>
                          🔗 同步至大模型底座
                        </Button>
                      </>
                    )
                  ) : svcRunning ? (
                    <Button kind="primary" onClick={() => handleStepChange('create')}>
                      💬 网关已运行，前往第 3 步开始对话与创作 →
                    </Button>
                  ) : (
                    <span className="muted" style={{ fontSize: 12.5 }}>
                      当前 Muse 多模态网关尚未启动，请联系系统管理员启动服务后点击右上角「🔄 刷新状态」。
                    </span>
                  )}
                </div>
              </Stack>
            </Card>
          </Stack>
        )}

        {/* ==================== STEP 3 HEADER: 💬 在线对话 & 🎨 文生图/视频 ==================== */}
        {activeStep === 'create' && (
          <>
            <StepStageBanner
              stepNumber={3}
              title="在线对话与图/视频创作"
              subtitle="在 muse-chat 多轮流式对话与 muse-image / muse-video 多模态创作间自由切换"
              actions={
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind={tab !== 'media' ? 'primary' : 'ghost'}
                    onClick={() => handleTabChange('chat')}
                  >
                    💬 在线对话
                  </Button>
                  <Button
                    size="sm"
                    kind={tab === 'media' ? 'primary' : 'ghost'}
                    onClick={() => handleTabChange('media')}
                  >
                    🎨 文生图 & 文生视频
                  </Button>
                </div>
              }
            />
            {!svcRunning && (
              <div className="aip-admin-banner">
                <span>
                  ⚠️ {flowMode === 'custom' ? '自定义模式前置提醒：' : ''}
                  {needsAccountBeforeStart
                    ? '当前尚未绑定 Muse 账号且网关未启动，发送对话或生成图/视频前请先完成前序准备。'
                    : 'Muse 多模态网关尚未启动，请先启动网关后再发送对话或文生图/视频请求。'}
                </span>
                <Button
                  size="sm"
                  kind="primary"
                  onClick={() => handleStepChange(needsAccountBeforeStart ? 'accounts' : 'service')}
                >
                  {needsAccountBeforeStart ? '← 前往第 1 步绑定账号' : '← 前往第 2 步启动网关'}
                </Button>
              </div>
            )}
          </>
        )}

        {/* ==================== STEP 4 HEADER: 📦 素材库 / 🔑 Key / ⚙️ 引擎配置 ==================== */}
        {activeStep === 'integrate' && (
          <>
            <StepStageBanner
              stepNumber={4}
              title="素材入库与 API Key 接入（可选）"
              subtitle="管理全平台共享素材库、复制 OpenAI 兼容接入地址；管理员可签发客户端 Key 与调整驱动配置"
              actions={
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind={tab === 'assets' ? 'primary' : 'ghost'}
                    onClick={() => handleTabChange('assets')}
                  >
                    📦 共享素材库
                  </Button>
                  <Button
                    size="sm"
                    kind={tab === 'keys' ? 'primary' : 'ghost'}
                    onClick={() => handleTabChange('keys')}
                  >
                    🔑 Key & 接入指引
                  </Button>
                  {isAdmin && (
                    <Button
                      size="sm"
                      kind={tab === 'config' ? 'primary' : 'ghost'}
                      onClick={() => handleTabChange('config')}
                    >
                      ⚙️ 引擎配置 & 日志
                    </Button>
                  )}
                </div>
              }
            />
            {!svcRunning && (
              <div className="aip-admin-banner">
                <span>
                  ⚠️ {flowMode === 'custom' ? '自定义模式前置提醒：' : ''}
                  {needsAccountBeforeStart
                    ? 'Muse 号池暂未绑定账号且网关未运行（素材库可正常浏览，外部 API 与 Key 签发需先启动网关）。'
                    : 'Muse 网关当前未启动（素材库可正常浏览，签发客户端 Key 与外部 OpenAI 接入需先启动网关）。'}
                </span>
                <Button
                  size="sm"
                  kind="primary"
                  onClick={() => handleStepChange(needsAccountBeforeStart ? 'accounts' : 'service')}
                >
                  {needsAccountBeforeStart ? '← 前往第 1 步绑定账号' : '← 前往第 2 步启动网关'}
                </Button>
              </div>
            )}
          </>
        )}

        {/* ==================== TAB 1: 💬 在线对话 ==================== */}
        {activeStep === 'create' && tab !== 'media' && (
        <Card
          title="💬 Muse 在线对话测试台"
          subtitle="支持流式 SSE、同会话上下文亲和与 DuckDuckGo 联网增强；无需手动填写 API Key"
        >
          <Stack gap={12}>
            <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'flex-end' }}>
              <div style={{ minWidth: 210 }}>
                <Field label="对话模型">
                  <Select
                    value={chatModel}
                    onChange={setChatModel}
                    options={[
                      { value: 'muse-chat', label: 'muse-chat（默认 muse.ai 助手）' },
                      { value: 'gpt-4o', label: 'gpt-4o（别名路由至 muse-chat）' },
                    ]}
                  />
                </Field>
              </div>
              <div style={{ flex: '1 1 260px' }}>
                <Field label="System Prompt（可选）">
                  <Input
                    value={systemPrompt}
                    onChange={setSystemPrompt}
                    placeholder="如：请用简洁中文回答并分点列出建议..."
                  />
                </Field>
              </div>
            </div>

            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
              <div className="hstack" style={{ gap: 16, flexWrap: 'wrap' }}>
                <Toggle checked={streamMode} onChange={setStreamMode} label="流式 SSE 输出" />
                <Toggle checked={keepThread} onChange={setKeepThread} label="保留同一对话线程（更快）" />
                <Toggle checked={webSearchMode} onChange={setWebSearchMode} label="🌐 DuckDuckGo 联网" />
              </div>
              <Button size="sm" kind="ghost" disabled={chatBusy || messages.length === 0} onClick={() => setMessages([])}>
                清空对话
              </Button>
            </div>

            <div className="aip-chat-box">
              {messages.length === 0 ? (
                <Empty
                  label="Muse 对话测试台已就绪"
                  hint="在 browser 模式下导入 muse.ai Cookie 即可真实对话；或由管理员点「🧪 Mock 离线体验」立即测试全链路。"
                />
              ) : (
                messages.map((m, i) => (
                  <div key={i} className={`aip-msg ${m.role === 'user' ? 'aip-msg-user' : 'aip-msg-assistant'}`}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg2)', marginBottom: 4 }}>
                      <strong>{m.role === 'user' ? '我' : `🎨 Muse (${chatModel})`}</strong>
                    </div>
                    <div>{m.content || (chatBusy && i === messages.length - 1 ? '生成中…' : '')}</div>
                  </div>
                ))
              )}
              <div ref={chatEndRef} />
            </div>

            <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end' }}>
              <div style={{ flex: 1 }}>
                <Textarea
                  rows={2}
                  value={chatInput}
                  onChange={setChatInput}
                  placeholder="输入对话内容..."
                />
              </div>
              {chatBusy ? (
                <Button kind="danger" onClick={stopChat}>⏹ 停止</Button>
              ) : (
                <Button kind="primary" disabled={!chatInput.trim()} onClick={() => void sendChat()}>发送</Button>
              )}
            </div>
          </Stack>
        </Card>
      )}

      {/* ==================== TAB 2: 🎨 文生图 & 文生视频 ==================== */}
      {activeStep === 'create' && tab === 'media' && (
        <Stack gap={14}>
          <div
            className="hstack"
            style={{
              justifyContent: 'space-between',
              flexWrap: 'wrap',
              gap: 10,
              padding: '10px 14px',
              borderRadius: 10,
              background: 'var(--bg2)',
              border: '1px solid var(--line)',
            }}
          >
            <Toggle
              checked={autoSaveAssets}
              onChange={setAutoSaveAssets}
              label="💾 自动将生成的图片与视频永久归档到全平台素材库（小红书 / 抖音发布可直接选用）"
            />
            <Button size="sm" kind="ghost" onClick={() => handleTabChange('assets')}>
              📦 打开素材库 →
            </Button>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))', gap: 14 }}>
            {/* 文生图 / 参考图重绘 */}
            <Card
              title="🖼 Muse 文生图 / 参考图生图 (muse-image)"
              subtitle="兼容 /v1/images/generations，支持参考图、透明抠图与异步任务轮询"
            >
              <Stack gap={10}>
                <Field label="画面提示词 *">
                  <Textarea
                    rows={3}
                    value={imgPrompt}
                    onChange={setImgPrompt}
                    placeholder="如：赛博朋克雨夜东京霓虹街头，电影感，高细节 8k..."
                    disabled={imgBusy}
                  />
                </Field>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 90px', gap: 8 }}>
                  <Field label="画面比例">
                    <Select value={imgSize} onChange={setImgSize} options={IMAGE_SIZES} disabled={imgBusy} />
                  </Field>
                  <Field label="张数 (1~4)">
                    <Input value={imgCount} onChange={setImgCount} disabled={imgBusy} />
                  </Field>
                </div>
                <div className="hstack" style={{ gap: 14, flexWrap: 'wrap' }}>
                  <Toggle checked={imgAsync} onChange={setImgAsync} label="异步任务模式（防超时）" />
                  <Toggle checked={imgTransparent} onChange={setImgTransparent} label="透明背景抠图" />
                </div>
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <input
                    ref={refImgInputRef}
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    style={{ display: 'none' }}
                    onChange={(e) => void handleSelectRefImg(e)}
                  />
                  <Button size="sm" kind="ghost" onClick={() => refImgInputRef.current?.click()}>
                    📎 上传参考图（可选）
                  </Button>
                  {imgRefDataUrl && (
                    <>
                      <Badge tone="info">已载入参考图</Badge>
                      <Button size="sm" kind="ghost" onClick={() => setImgRefDataUrl('')}>清除</Button>
                    </>
                  )}
                </div>
                <Button kind="primary" busy={imgBusy} disabled={!imgPrompt.trim()} onClick={() => void handleGenerateImage()}>
                  🎨 立即生成图片
                </Button>

                {imgTask && (
                  <div style={{ padding: 10, borderRadius: 8, background: 'var(--bg2)', fontSize: 12.5 }}>
                    <div className="hstack" style={{ gap: 8 }}>
                      <Badge tone={imgTask.status === 'completed' ? 'ok' : imgTask.status === 'failed' ? 'bad' : 'info'}>
                        任务 {imgTask.status}
                      </Badge>
                      <Mono>{imgTask.id}</Mono>
                    </div>
                  </div>
                )}

                {imgResults.length > 0 && (
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(160px, 1fr))', gap: 10 }}>
                    {imgResults.map((im, idx) => {
                      const src = im.url || (im.b64_json ? `data:image/png;base64,${im.b64_json}` : '')
                      const saveKey = `manual_img_${idx}_${im.url || 'b64'}`
                      return (
                        <div key={idx} style={{ borderRadius: 10, overflow: 'hidden', border: '1px solid var(--line)', background: 'var(--bg2)', display: 'flex', flexDirection: 'column' }}>
                          <MuseAuthMedia
                            kind="image"
                            src={src}
                            alt={im.revised_prompt || `图 ${idx + 1}`}
                            style={{ width: '100%', aspectRatio: '3 / 4', objectFit: 'cover', display: 'block' }}
                          />
                          <div style={{ padding: 6, display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 4 }}>
                            <span className="muted" style={{ fontSize: 11 }}>图 {idx + 1}</span>
                            <Button
                              size="sm"
                              kind={savedAssetKeys[saveKey] ? 'ghost' : 'primary'}
                              busy={Boolean(assetSaveBusy[saveKey])}
                              onClick={() =>
                                void saveMuseMediaToVault(saveKey, {
                                  media_url: im.url,
                                  b64_json: im.b64_json,
                                  kind: 'image',
                                  prompt: im.revised_prompt || imgPrompt,
                                })
                              }
                            >
                              {savedAssetKeys[saveKey] ? '✓ 已入库' : '💾 存入素材库'}
                            </Button>
                          </div>
                        </div>
                      )
                    })}
                  </div>
                )}
              </Stack>
            </Card>

            {/* 文生视频 */}
            <Card
              title="🎬 Muse 文生视频 (muse-video)"
              subtitle="兼容 /v1/videos 异步渲染任务，提交后自动每 3.5 秒轮询进度并内嵌播放"
            >
              <Stack gap={10}>
                <Field label="视频分镜提示词 *">
                  <Textarea
                    rows={3}
                    value={vidPrompt}
                    onChange={setVidPrompt}
                    placeholder="如：秋日微风中飘落的红色枫叶，电影级浅景深慢镜头..."
                    disabled={vidBusy}
                  />
                </Field>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                  <Field label="视频比例">
                    <Select value={vidSize} onChange={setVidSize} options={VIDEO_SIZES} disabled={vidBusy} />
                  </Field>
                  <Field label="目标时长（可选，秒）">
                    <Input
                      type="number"
                      value={vidDuration}
                      onChange={setVidDuration}
                      placeholder="留空：按内容自动决定长度"
                      disabled={vidBusy}
                    />
                  </Field>
                </div>
                <Button kind="primary" busy={vidBusy} disabled={!vidPrompt.trim()} onClick={() => void handleGenerateVideo()}>
                  🎬 提交文生视频任务
                </Button>

                {vidTask && (
                  <div
                    style={{
                      padding: 12,
                      borderRadius: 10,
                      border: '1px solid var(--line)',
                      background: 'var(--bg2)',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 8,
                    }}
                  >
                    <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                      <div className="hstack" style={{ gap: 6 }}>
                        <Badge tone={vidTask.status === 'completed' ? 'ok' : vidTask.status === 'failed' ? 'bad' : 'info'}>
                          {vidTask.status}
                        </Badge>
                        <Mono>{vidTask.id}</Mono>
                      </div>
                      {typeof vidTask.progress === 'number' && (
                        <span className="muted" style={{ fontSize: 12 }}>{Math.round(vidTask.progress * 100)}%</span>
                      )}
                    </div>
                    {vidTask.result?.url && (
                      <>
                        <MuseAuthMedia kind="video" src={vidTask.result.url} style={{ maxHeight: 320 }} />
                        <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8 }}>
                          <Button
                            size="sm"
                            kind={savedAssetKeys[`manual_vid_${vidTask.id}`] ? 'ghost' : 'primary'}
                            busy={Boolean(assetSaveBusy[`manual_vid_${vidTask.id}`])}
                            onClick={() =>
                              void saveMuseMediaToVault(`manual_vid_${vidTask.id}`, {
                                media_url: vidTask.result?.url,
                                kind: 'video',
                                prompt: vidPrompt,
                              })
                            }
                          >
                            {savedAssetKeys[`manual_vid_${vidTask.id}`] ? '✓ 已存入素材库' : '💾 永久存入素材库'}
                          </Button>
                        </div>
                      </>
                    )}
                    {vidTask.error && (
                      <div style={{ color: '#ef4444', fontSize: 12 }}>
                        {typeof vidTask.error === 'string' ? vidTask.error : vidTask.error?.message}
                      </div>
                    )}
                  </div>
                )}
              </Stack>
            </Card>
          </div>

          {isAdmin && adminTasks.length > 0 && (
            <Card
              title={`📋 最近异步渲染任务（共 ${adminTasks.length} 条）`}
              actions={<Button size="sm" kind="ghost" onClick={() => void loadAdminTasksAndStats()}>刷新</Button>}
            >
              <Stack gap={6}>
                {adminTasks.slice(0, 12).map((t) => (
                  <div
                    key={t.id}
                    className="hstack"
                    style={{
                      justifyContent: 'space-between',
                      padding: '7px 10px',
                      borderRadius: 8,
                      background: 'var(--bg2)',
                      fontSize: 12.5,
                      flexWrap: 'wrap',
                      gap: 8,
                    }}
                  >
                    <div className="hstack" style={{ gap: 8 }}>
                      <Badge tone={t.status === 'completed' ? 'ok' : t.status === 'failed' ? 'bad' : 'info'}>{t.status}</Badge>
                      <Mono>{t.id}</Mono>
                      <span className="muted">{t.model || t.kind || ''}</span>
                      <span className="clamp-1" style={{ maxWidth: 320 }}>
                        {String((t.request as Record<string, unknown> | undefined)?.prompt || '')}
                      </span>
                    </div>
                    {t.created_at && <span className="muted">{fmtTime(t.created_at)}</span>}
                  </div>
                ))}
              </Stack>
            </Card>
          )}
        </Stack>
      )}

      {/* ==================== TAB 2.5: 📦 全平台统一素材库 ==================== */}
      {activeStep === 'integrate' && tab !== 'keys' && !(tab === 'config' && isAdmin) && (
        <MediaAssetLibrary
          sourcePlatform="muse"
          uploadSource="manual"
          refreshNonce={assetsRefreshNonce}
        />
      )}

      {/* ==================== TAB 3: 👥 Muse 账号池 (Admin) ==================== */}
      {activeStep === 'accounts' && isAdmin && (
        <Stack gap={14}>
          <StepStageBanner
            stepNumber={1}
            title="绑定 Muse 账号"
            subtitle="导入 muse.ai Cookie（支持原始头 / EditThisCookie JSON / 字典）或前往引擎配置一键迁移本地账号"
            actions={
              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind="ghost" onClick={() => handleTabChange('config')}>
                  📥 本机迁移 / Mock 配置
                </Button>
                <Button size="sm" kind="primary" onClick={() => setAcctModalOpen(true)}>
                  + 导入 Muse 账号
                </Button>
              </div>
            }
          />
          <Card
            title={`👥 Muse 账号池管理（共 ${accounts.length} 个账号）`}
            subtitle="支持原始 Cookie 请求头、EditThisCookie JSON 与字典三种导入格式（必需 hatch_sess 与 hatch_native_auth_device）"
            actions={
              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind="ghost" busy={extDownloading} onClick={() => void handleDownloadExtension()}>
                  📦 下载 Chrome 导 Cookie 插件 (.zip)
                </Button>
                <Button size="sm" kind="ghost" busy={acctsLoading} onClick={() => void loadAccounts()}>
                  刷新
                </Button>
                <Button size="sm" kind="primary" onClick={() => setAcctModalOpen(true)}>
                  + 导入 Muse 账号
                </Button>
              </div>
            }
          >
            {accounts.length === 0 ? (
              <Empty
                label="账号池为空（未绑定账号前禁止启动反代）"
                hint="无需启动服务，直接点击右上角「+ 导入 Muse 账号」导入 Cookie，或在「⚙️ 引擎配置」从本机 muse2api-companion 目录一键迁移；绑号后即可启动反代。"
              />
            ) : (
              <Stack gap={8}>
                {accounts.map((a) => {
                  const busy = Boolean(acctOpBusy[a.id])
                  const q = a.meta?.quota
                  return (
                    <div
                      key={a.id}
                      style={{
                        padding: '10px 12px',
                        borderRadius: 10,
                        border: '1px solid var(--line)',
                        background: 'var(--bg2)',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 6,
                      }}
                    >
                      <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                          <strong>{a.label || a.id}</strong>
                          <Mono>{a.id}</Mono>
                          <Badge tone={a.status === 'active' && a.enabled ? 'ok' : a.status === 'invalid' ? 'bad' : 'warn'}>
                            {!a.enabled ? '已停用' : a.status || 'active'}
                          </Badge>
                          {q?.plan && <Badge tone="info">{q.plan}{q.weekly_pct != null ? ` · 已用 ${q.weekly_pct}%` : ''}</Badge>}
                          <span className="muted" style={{ fontSize: 12 }}>
                            Cookie {a.cookie_names?.length ?? 0} 项
                          </span>
                        </div>
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                          {status?.running && (
                            <>
                              <Button size="sm" kind="ghost" busy={busy} onClick={() => void handleAccountAction(a.id, 'renew')}>
                                ⚡ 续期/唤醒 VM
                              </Button>
                              <Button size="sm" kind="ghost" busy={busy} onClick={() => void handleAccountAction(a.id, 'quota')}>
                                📊 查额度
                              </Button>
                              <Button size="sm" kind="ghost" busy={busy} onClick={() => void handleAccountAction(a.id, 'reset')}>
                                重置冷却
                              </Button>
                            </>
                          )}
                          <Button size="sm" kind="ghost" busy={busy} onClick={() => void handleAccountAction(a.id, 'toggle', a.enabled)}>
                            {a.enabled ? '停用' : '启用'}
                          </Button>
                          <Button size="sm" kind="danger" busy={busy} onClick={() => void handleAccountAction(a.id, 'delete')}>
                            删除
                          </Button>
                        </div>
                      </div>
                      {a.last_error && (
                        <div style={{ fontSize: 12, color: '#dc2626' }}>最近错误：{a.last_error}</div>
                      )}
                    </div>
                  )
                })}
              </Stack>
            )}
          </Card>
        </Stack>
      )}

      {/* ==================== TAB 4: 🔑 Key & 接入指引 ==================== */}
      {activeStep === 'integrate' && tab === 'keys' && (
        <Stack gap={14}>
          <Card
            title="🔌 OpenAI 兼容接入信息（AI Canvas / Cherry Studio / OpenAI SDK）"
            subtitle="本机回环监听，支持标准 /v1/chat/completions、/v1/images/generations 与 /v1/videos"
          >
            <Stack gap={10}>
              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 13 }}>
                <span className="muted">Base URL：</span>
                <Mono>{status?.openai_base_url || 'http://127.0.0.1:18610/v1'}</Mono>
                <CopyButton text={status?.openai_base_url || 'http://127.0.0.1:18610/v1'} label="复制地址" />
              </div>
              <div className="muted" style={{ fontSize: 12.5, lineHeight: 1.7 }}>
                · 对话模型：<Mono>muse-chat</Mono>（或兼容别名 <Mono>gpt-4o</Mono>）<br />
                · 文生图模型：<Mono>muse-image</Mono>（或兼容别名 <Mono>dall-e-3</Mono> / <Mono>gpt-image-1</Mono>）<br />
                · 文生视频模型：<Mono>muse-video</Mono>（或兼容别名 <Mono>sora</Mono>）
              </div>
            </Stack>
          </Card>

          {isAdmin && (
            <Card
              title={`🔑 Muse 客户端 API Key 管理（共 ${keys.length} 把）`}
              subtitle="可为 AI Canvas、Cherry Studio 等外部工具签发独立可吊销 Key"
              actions={<Button size="sm" kind="ghost" busy={keysLoading} onClick={() => void loadKeys()}>刷新</Button>}
            >
              <Stack gap={10}>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                  <div style={{ flex: '1 1 180px' }}>
                    <Field label="Key 名称">
                      <Input value={newKeyName} onChange={setNewKeyName} placeholder="如：AI-Canvas-本机" />
                    </Field>
                  </div>
                  <div style={{ flex: '1 1 200px' }}>
                    <Field label="备注（可选）">
                      <Input value={newKeyNote} onChange={setNewKeyNote} placeholder="用途说明" />
                    </Field>
                  </div>
                  <Button size="sm" kind="primary" busy={keyCreateBusy} onClick={() => void handleCreateKey()}>
                    + 签发新 Key
                  </Button>
                </div>

                {justCreatedKey && (
                  <div style={{ padding: 10, borderRadius: 8, background: 'rgba(16,185,129,0.1)', border: '1px solid rgba(16,185,129,0.35)' }}>
                    <div className="hstack" style={{ justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <strong style={{ fontSize: 12.5 }}>新 Key（仅显示一次，请立即复制）：</strong>
                      <div className="hstack" style={{ gap: 6 }}>
                        <Mono>{justCreatedKey}</Mono>
                        <CopyButton text={justCreatedKey} label="复制 Key" />
                      </div>
                    </div>
                  </div>
                )}

                {keys.length === 0 ? (
                  <Empty label="尚未签发独立客户端 Key" hint="外部客户端连接时可在此签发专用 Key，随时单独统计或吊销。" />
                ) : (
                  <Stack gap={6}>
                    {keys.map((k) => (
                      <div
                        key={k.id}
                        className="hstack"
                        style={{
                          justifyContent: 'space-between',
                          padding: '8px 10px',
                          borderRadius: 8,
                          background: 'var(--bg2)',
                          fontSize: 12.5,
                          flexWrap: 'wrap',
                          gap: 8,
                        }}
                      >
                        <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                          <strong>{k.name || k.id}</strong>
                          {k.prefix && <Mono>{k.prefix}…</Mono>}
                          <Badge tone={k.revoked ? 'bad' : 'ok'}>{k.revoked ? '已吊销' : '生效中'}</Badge>
                          <span className="muted">24h 请求 {k.usage?.requests_24h ?? 0}</span>
                        </div>
                        <Button size="sm" kind="danger" onClick={() => void handleDeleteKey(k.id)}>删除</Button>
                      </div>
                    ))}
                  </Stack>
                )}
              </Stack>
            </Card>
          )}
        </Stack>
      )}

      {/* ==================== TAB 5: ⚙️ 引擎配置 & 日志 (Admin) ==================== */}
      {activeStep === 'integrate' && tab === 'config' && isAdmin && (
        <Stack gap={14}>
          {stats && (
            <StatRow>
              <StatTile label="24h 总请求" value={fmtNum(stats.total ?? 0)} />
              <StatTile label="24h 异常数" value={fmtNum(stats.errors ?? 0)} />
              <StatTile label="平均耗时" value={`${Math.round(stats.avg_duration_ms ?? 0)} ms`} />
              <StatTile label="端口 / CDP" value={`${status?.port ?? cfgPort} / ${status?.cdp_port ?? cfgCdpPort}`} />
            </StatRow>
          )}

          <Card
            title="⚙️ Muse 引擎驱动与网络配置"
            subtitle={
              status?.chromium_detected
                ? `已自动探测到本机浏览器：${status.chromium_detected}`
                : '未自动探测到 Chrome/Chromium，请手工填写路径或切换 mock 离线模式'
            }
          >
            <Stack gap={10}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
                <Field label="上游驱动模式">
                  <Select
                    value={cfgDriver}
                    onChange={setCfgDriver}
                    options={[
                      { value: 'browser', label: 'browser（Chromium CDP 真实 muse.ai）' },
                      { value: 'mock', label: 'mock（免账号离线联调模式）' },
                    ]}
                  />
                </Field>
                <Field label="账号池调度策略">
                  <Select
                    value={cfgPoolStrategy}
                    onChange={setCfgPoolStrategy}
                    options={[
                      { value: 'affinity', label: 'affinity（同会话亲和 · 推荐）' },
                      { value: 'lru', label: 'lru（最少最近使用）' },
                      { value: 'round_robin', label: 'round_robin（轮询）' },
                    ]}
                  />
                </Field>
                <Field label="反代端口">
                  <Input value={cfgPort} onChange={setCfgPort} placeholder="18610" />
                </Field>
                <Field label="Chromium CDP 端口">
                  <Input value={cfgCdpPort} onChange={setCfgCdpPort} placeholder="19210" />
                </Field>
                <Field label="单账号并发标签 (1~16)">
                  <Input value={cfgConcurrency} onChange={setCfgConcurrency} placeholder="2" />
                </Field>
                <Field label="预热线程数 (0=关闭省额度)">
                  <Input value={cfgWarmThreads} onChange={setCfgWarmThreads} placeholder="0" />
                </Field>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 10 }}>
                <Field label="Chromium / Chrome 路径（留空自动探测）">
                  <Input value={cfgChromium} onChange={setCfgChromium} placeholder="留空自动探测本机 Chrome / Edge / Playwright" />
                </Field>
                <Field label="浏览器专用代理（可选，如 http://127.0.0.1:7897）">
                  <Input value={cfgProxy} onChange={setCfgProxy} placeholder="http://127.0.0.1:7897 或 socks5://127.0.0.1:10808" />
                </Field>
              </div>

              <div className="hstack" style={{ gap: 20, flexWrap: 'wrap' }}>
                <Toggle checked={cfgHeadless} onChange={setCfgHeadless} label="无头模式（排查登录问题时可关闭以显示窗口）" />
                <Toggle checked={cfgKeepalive} onChange={setCfgKeepalive} label="后台自动保活与 VM 唤醒（每 10 分钟）" />
              </div>

              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind="primary" busy={cfgSaveBusy} onClick={() => void handleSaveConfig(true)}>
                  💾 保存配置并重启生效
                </Button>
                <Button size="sm" kind="ghost" busy={cfgSaveBusy} onClick={() => void handleSaveConfig(false)}>
                  仅保存配置
                </Button>
              </div>
            </Stack>
          </Card>

          <Card
            title="📥 从原 muse2api-companion 一键迁移账号数据"
            subtitle="留空将默认读取 %LOCALAPPDATA%\\muse2api-companion\\data 中的 accounts.json 与 keys.json（自动备份并加固权限）"
          >
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <div style={{ flex: '1 1 280px' }}>
                <Input
                  value={migrateDir}
                  onChange={setMigrateDir}
                  placeholder="留空自动读取 %LOCALAPPDATA%\\muse2api-companion\\data"
                />
              </div>
              <Button size="sm" kind="primary" busy={migrateBusy} onClick={() => void handleMigrateCompanion()}>
                一键迁移数据
              </Button>
            </div>
          </Card>

          <Card title="📜 Sidecar 实时运行日志（最近 50 行）">
            <pre
              style={{
                margin: 0,
                padding: 10,
                borderRadius: 8,
                background: 'var(--bg2)',
                fontSize: 11.5,
                maxHeight: 260,
                overflow: 'auto',
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-all',
              }}
            >
              {(status?.logs_tail && status.logs_tail.length > 0)
                ? status.logs_tail.join('\n')
                : '（暂无日志输出，启动服务后将实时记录）'}
            </pre>
          </Card>
        </Stack>
      )}

        {tab === 'history' && (
          <ProxyTaskHistoryPanel
            provider="muse"
            title="📜 Muse 多模态反代 · 历史任务与详细过程"
            subtitle="记录所有 Muse 对话、文生图、文生视频以及抖音/小红书一键生成任务的逐阶段过程、轮询进度与上游报错明细"
          />
        )}

        <StepWizardFooter
          flowKey={MUSE_FLOW_KEY}
          steps={wizardSteps}
          activeId={activeStep}
          onChange={handleStepChange}
          pendingHint={footerHints.pending}
          readyHint={footerHints.ready}
          finishAction={
            isAdmin ? (
              <Button
                size="sm"
                kind="primary"
                busy={syncBusy}
                disabled={!svcRunning && accountsCount === 0}
                title={!svcRunning && accountsCount === 0 ? '请先绑定账号并启动网关后再同步' : undefined}
                onClick={() => void handleSyncToLlm()}
              >
                🔗 同步至全站大模型底座
              </Button>
            ) : (
              <Button size="sm" kind="primary" onClick={() => handleStepChange('create')}>
                💬 返回对话与图/视频创作
              </Button>
            )
          }
        />
      </div>

      {isAdmin && (
        <Modal open={acctModalOpen} title="导入 Muse 账号 Cookie" onClose={() => setAcctModalOpen(false)}>
          <Stack gap={10}>
            <Field label="账号标签">
              <Input value={newAcctLabel} onChange={setNewAcctLabel} placeholder="如：muse-主号" />
            </Field>
            <Field
              label="Cookie 内容 *"
              hint="在浏览器登录 https://muse.ai 后，F12 复制请求头 Cookie 整行，或粘贴 EditThisCookie 导出的 JSON 数组（需含 hatch_sess 与 hatch_native_auth_device）"
            >
              <Textarea
                rows={6}
                value={newAcctCookieRaw}
                onChange={setNewAcctCookieRaw}
                placeholder="hatch_sess=...; hatch_native_auth_device=...  或  [{&quot;name&quot;:&quot;hatch_sess&quot;,...}]"
              />
            </Field>
            <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8 }}>
              <Button size="sm" kind="ghost" onClick={() => setAcctModalOpen(false)}>取消</Button>
              <Button size="sm" kind="primary" busy={acctSaveBusy} onClick={() => void handleAddAccount()}>
                确认导入
              </Button>
            </div>
          </Stack>
        </Modal>
      )}
    </Stack>
  )

  if (embedded) return body
  return (
    <Page fullWidth title="🎨 Muse 多模态反代网关 (muse2api)" desc="muse.ai 对话 / 文生图 / 文生视频统一 OpenAI 反代工作台">
      {body}
    </Page>
  )
}
