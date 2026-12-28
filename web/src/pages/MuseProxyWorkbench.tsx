// Muse 多模态反代网关工作台（muse2api：对话 / 文生图 / 参考图生图 / 文生视频 / Cookie 号池 / 驱动配置）。
//
// 权限边界：
//   - 所有已登录用户：查看脱敏运行态、在线对话（流式/非流式 + 多轮亲和 + DuckDuckGo 联网）、文生图/文生视频创作、接入指引；
//   - 仅系统管理员：启停/重启服务、驱动与代理配置、Cookie 账号池导入/续期/额度探测、Chrome 扩展下载、客户端 Key 发行、一键同步底座与本机迁移。

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { t, useLang } from '../i18n'
import { workbenchDriverLabel, workbenchStatusLabel } from '../i18n/workbenchUi'
import type { ChangeEvent, CSSProperties } from 'react'
import { ApiError, api, getConsoleToken } from '../api'
import { useKeepAlivePin } from '../app/keepAlivePin'
import { useAuth } from '../AuthContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { getDeviceFingerprint } from '../lib/fingerprint'
import { createRafBatcher } from '../lib/useProxyStream'
import { usePermissions } from '../hooks/usePermissions'
import { toast } from '../components/Toast'
import { HelpTipPopover } from '../components/HelpTip'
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

function getImageSizes() {
  return [
    { value: '1:1', label: t('aiProxy.s349') },
    { value: '3:4', label: t('aiProxy.s350') },
    { value: '4:3', label: t('aiProxy.s351') },
    { value: '16:9', label: t('aiProxy.s352') },
    { value: '9:16', label: t('aiProxy.s353') },
  ]
}

function getVideoSizes() {
  return [
    { value: '16:9', label: t('aiProxy.s354') },
    { value: '9:16', label: t('aiProxy.s355') },
    { value: '1:1', label: t('aiProxy.s356') },
  ]
}

function parseOptionalVideoDuration(raw: string): number | undefined {
  const s = (raw || '').trim()
  if (!s) return undefined
  const n = Math.floor(Number(s))
  if (!Number.isFinite(n) || n < 1) return undefined
  return n
}

function summarizeMuseError(raw: string): string {
  const src = String(raw || '').trim()
  if (!src) return ''
  const lower = src.toLowerCase()
  if (lower.includes('chromium did not expose a devtools endpoint') || lower.includes('devtools endpoint')) {
    return t('aiProxy.s357')
  }
  if (lower.includes('eaddrinuse') || lower.includes('address already in use') || lower.includes('winerror 10048')) {
    return t('aiProxy.s358')
  }
  const lines = src
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l && !/^traceback\s*\(most recent call last\):?$/i.test(l) && !/^file\s+"[^"]+",\s*line\s+\d+/i.test(l) && !/^[~^]+$/.test(l))
  const last = (lines[lines.length - 1] || src)
    .replace(/[A-Za-z]:\\[^\s"'`<>|]+/g, '[local-path]')
    .replace(/\s+/g, ' ')
    .trim()
  return last.length > 100 ? `${last.slice(0, 99)}…` : last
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
    reader.onerror = () => reject(new Error(t('aiProxy.tpl.readFileFailed', { name: file.name })))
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
  useLang()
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
        {t('aiProxy.s359')}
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
        {t('aiProxy.s360')}
      </div>
    )
  }
  if (props.kind === 'video') {
    return (
      <video
        src={blobUrl}
        controls
        playsInline
        style={{ width: '100%', objectFit: 'contain', display: 'block', borderRadius: 10, background: '#000', ...props.style }}
      />
    )
  }
  return <img src={blobUrl} alt={props.alt || t('aiProxy.s361')} style={props.style} />
}

export default function MuseProxyWorkbench(props: { embedded?: boolean }) {
  const { embedded = false } = props
  const lang = useLang()
  const { user } = useAuth()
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
  const [systemPrompt, setSystemPrompt] = useState(() =>
    readSessionDraft<{ chatInput: string; systemPrompt: string; imgPrompt: string; vidPrompt: string }>(
      user?.id,
      'proxy.muse.draft',
      { chatInput: '', systemPrompt: '', imgPrompt: '', vidPrompt: '' },
    ).systemPrompt,
  )
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [chatInput, setChatInput] = useState(() =>
    readSessionDraft<{ chatInput: string; systemPrompt: string; imgPrompt: string; vidPrompt: string }>(
      user?.id,
      'proxy.muse.draft',
      { chatInput: '', systemPrompt: '', imgPrompt: '', vidPrompt: '' },
    ).chatInput,
  )
  const [chatBusy, setChatBusy] = useState(false)
  const chatEndRef = useRef<HTMLDivElement | null>(null)
  const abortRef = useRef<AbortController | null>(null)

  // ---------------- 2. 文生图 & 文生视频 ----------------
  const [imgPrompt, setImgPrompt] = useState(() =>
    readSessionDraft<{ chatInput: string; systemPrompt: string; imgPrompt: string; vidPrompt: string }>(
      user?.id,
      'proxy.muse.draft',
      { chatInput: '', systemPrompt: '', imgPrompt: '', vidPrompt: '' },
    ).imgPrompt,
  )
  const [imgSize, setImgSize] = useState('3:4')
  const [imgCount, setImgCount] = useState('1')
  const [imgTransparent, setImgTransparent] = useState(false)
  const [imgAsync, setImgAsync] = useState(false)
  const [imgRefDataUrl, setImgRefDataUrl] = useState('')
  const [imgBusy, setImgBusy] = useState(false)
  const [imgResults, setImgResults] = useState<GeneratedImageItem[]>([])
  const [imgTask, setImgTask] = useState<MuseTaskRow | null>(null)
  const refImgInputRef = useRef<HTMLInputElement | null>(null)

  const [vidPrompt, setVidPrompt] = useState(() =>
    readSessionDraft<{ chatInput: string; systemPrompt: string; imgPrompt: string; vidPrompt: string }>(
      user?.id,
      'proxy.muse.draft',
      { chatInput: '', systemPrompt: '', imgPrompt: '', vidPrompt: '' },
    ).vidPrompt,
  )

  useEffect(() => {
    const saved = readSessionDraft<{
      chatInput: string
      systemPrompt: string
      imgPrompt: string
      vidPrompt: string
    }>(user?.id, 'proxy.muse.draft', { chatInput: '', systemPrompt: '', imgPrompt: '', vidPrompt: '' })
    setChatInput(saved.chatInput)
    setSystemPrompt(saved.systemPrompt)
    setImgPrompt(saved.imgPrompt)
    setVidPrompt(saved.vidPrompt)
  }, [user?.id])

  useEffect(() => {
    writeSessionDraft(user?.id, 'proxy.muse.draft', { chatInput, systemPrompt, imgPrompt, vidPrompt })
  }, [user?.id, chatInput, systemPrompt, imgPrompt, vidPrompt])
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
      setErr(toErr(e, t('aiProxy.s362')))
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
            tags: ['Muse', opts.kind === 'video' ? t('aiProxy.s363') : t('aiProxy.s364')],
          },
          undefined,
          60000,
        )
        setSavedAssetKeys((prev) => ({ ...prev, [key]: true }))
        setAssetsRefreshNonce((n) => n + 1)
        if (!opts.silent) {
          toast.success(t('aiProxy.s365'))
        }
      } catch (e) {
        if (!opts.silent) setErr(toErr(e, t('aiProxy.s366')))
      } finally {
        setAssetSaveBusy((prev) => ({ ...prev, [key]: false }))
      }
    },
    [],
  )

  const imgTaskRunning = Boolean(
    imgTask?.id && !['completed', 'failed', 'cancelled', 'interrupted'].includes(imgTask.status),
  )
  const vidTaskRunning = Boolean(
    vidTask?.id && !['completed', 'failed', 'cancelled', 'interrupted'].includes(vidTask.status),
  )
  // 进行中对话、文生图、文生视频任务期间钉选保活槽位，且轮询在隐藏态不暂停（规则 §6）
  useKeepAlivePin(Boolean(chatBusy || imgBusy || vidBusy || imgTaskRunning || vidTaskRunning), {
    key: 'muse-proxy-active',
  })

  // 轮询异步图片任务
  useEffect(() => {
    if (!imgTask || !imgTask.id || ['completed', 'failed', 'cancelled', 'interrupted'].includes(imgTask.status)) {
      return
    }
    const timer = window.setInterval(() => {
      api
        .get<MuseTaskRow>(`/api/ai_proxies/muse/v1/images/generations/${encodeURIComponent(imgTask.id)}`)
        .then((taskRow) => {
          setImgTask(taskRow)
          if (taskRow.status === 'completed' && Array.isArray(taskRow.result?.data)) {
            setImgResults(taskRow.result.data)
            toast.success(t('aiProxy.s367'))
            if (autoSaveAssets) {
              taskRow.result.data.forEach((im, idx) => {
                const k = `async_img_${taskRow.id}_${idx}`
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
          } else if (taskRow.status === 'failed') {
            toast.warn(typeof taskRow.error === 'string' ? taskRow.error : taskRow.error?.message || t('aiProxy.s368'))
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
        .then((taskRow) => {
          setVidTask(taskRow)
          if (taskRow.status === 'completed') {
            toast.success(t('aiProxy.s369'))
            if (autoSaveAssets && taskRow.result?.url) {
              const k = `vid_${taskRow.id}`
              if (!autoSavedKeysRef.current.has(k)) {
                autoSavedKeysRef.current.add(k)
                void saveMuseMediaToVault(k, {
                  media_url: taskRow.result.url,
                  kind: 'video',
                  prompt: vidPrompt,
                  silent: true,
                })
              }
            }
          } else if (taskRow.status === 'failed') {
            toast.warn(typeof taskRow.error === 'string' ? taskRow.error : taskRow.error?.message || t('aiProxy.s370'))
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
          ? t('aiProxy.s371')
          : t('aiProxy.tpl.museStarted', { port: r.port, driver: r.driver }),
      )
      if (act !== 'stop' && isAdmin) {
        void loadAccounts()
        void loadKeys()
      }
    } catch (e) {
      setErr(toErr(e, t('aiProxy.tpl.museActFailed', { act })))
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
      toast.success(t('aiProxy.tpl.syncedMuseLlm', { providerId: r.provider_id || 'muse_pool_proxy' }))
    } catch (e) {
      setErr(toErr(e, t('aiProxy.s372')))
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
          copy[copy.length - 1] = { role: 'assistant', content: txt || t('aiProxy.s373') }
          return copy
        })
        return
      }

      const reader = resp.body?.getReader()
      if (!reader) throw new Error(t('aiProxy.s374'))
      const decoder = new TextDecoder('utf-8')
      let buf = ''
      let acc = ''
      const batcher = createRafBatcher<string>((content) => {
        setMessages((prev) => {
          if (!prev.length) return prev
          const copy = [...prev]
          copy[copy.length - 1] = { role: 'assistant', content }
          return copy
        })
      })

      try {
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
                throw new Error(typeof obj.error === 'string' ? obj.error : obj.error?.message || t('aiProxy.s375'))
              }
              const delta = obj?.choices?.[0]?.delta?.content
              if (typeof delta === 'string' && delta) {
                acc += delta
                batcher.schedule(acc)
              }
            } catch (pe) {
              if (pe instanceof Error && !pe.message.includes('JSON')) throw pe
            }
          }
        }
        batcher.flushNow()
      } finally {
        batcher.cancel()
      }
      if (!acc) {
        setMessages((prev) => {
          const copy = [...prev]
          copy[copy.length - 1] = { role: 'assistant', content: t('aiProxy.s376') }
          return copy
        })
      }
    } catch (e: unknown) {
      if ((e as { name?: string })?.name === 'AbortError') {
        toast.info(t('aiProxy.s377'))
        return
      }
      const ae = toErr(e, t('aiProxy.s378'))
      setErr(ae)
      setMessages((prev) => {
        const copy = [...prev]
        if (copy.length > 0 && copy[copy.length - 1].role === 'assistant' && !copy[copy.length - 1].content) {
          copy[copy.length - 1] = { role: 'assistant', content: t('aiProxy.tpl.callFailedMsg', { msg: ae.message }) }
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
      toast.warn(t('aiProxy.s379'))
      return
    }
    const du = await readFileAsDataUrl(f)
    setImgRefDataUrl(du)
    toast.success(t('aiProxy.tpl.refImgLoaded', { name: f.name }))
  }

  const handleGenerateImage = async () => {
    const p = imgPrompt.trim()
    if (!p) {
      toast.warn(t('aiProxy.s380'))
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
        toast.success(t('aiProxy.tpl.museImgTaskCreated', { id: r.id }))
      } else if (Array.isArray(r.data)) {
        setImgResults(r.data)
        toast.success(t('aiProxy.tpl.museImgGenerated', { count: r.data.length, suffix: autoSaveAssets ? t('aiProxy.tpl.autoArchivingVault') : '' }))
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
      setErr(toErr(e, t('aiProxy.s381')))
    } finally {
      setImgBusy(false)
    }
  }

  const handleGenerateVideo = async () => {
    const p = vidPrompt.trim()
    if (!p) {
      toast.warn(t('aiProxy.s382'))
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
      toast.success(t('aiProxy.tpl.museVidTaskCreated', { id: r.id }))
    } catch (e) {
      setErr(toErr(e, t('aiProxy.s383')))
    } finally {
      setVidBusy(false)
    }
  }

  // ---------------- 3. 账号池操作 (Admin) ----------------

  const handleAddAccount = async () => {
    const raw = newAcctCookieRaw.trim()
    if (!raw) {
      toast.warn(t('aiProxy.s384'))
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
          throw new Error(t('aiProxy.s385'))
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
        toast.warn(t('aiProxy.tpl.museMissingCookies', { cookies: r.missing_cookies.join(', ') }), { title: t('aiProxy.s386') })
      } else {
        toast.success(t('aiProxy.tpl.museAcctImported', { name: r.account?.label || newAcctLabel }))
      }
      await loadAccounts()
      void loadStatus()
    } catch (e) {
      setErr(toErr(e, t('aiProxy.s387')))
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
        toast.success(t('aiProxy.s388'))
      } else if (act === 'toggle') {
        await api.patch(`/api/ai_proxies/muse/admin/accounts/${encodeURIComponent(aid)}`, { enabled: !enabled })
        toast.success(!enabled ? t('aiProxy.s211') : t('aiProxy.s389'))
      } else if (act === 'reset') {
        await api.post(`/api/ai_proxies/muse/admin/accounts/${encodeURIComponent(aid)}/reset`, {})
        toast.success(t('aiProxy.s390'))
      } else if (act === 'renew') {
        await api.post(`/api/ai_proxies/muse/admin/accounts/${encodeURIComponent(aid)}/renew`, {}, undefined, 60000)
        toast.success(t('aiProxy.s391'))
      } else if (act === 'quota') {
        const q = await api.get<{ quota?: { plan?: string; weekly_pct?: number } }>(
          `/api/ai_proxies/muse/admin/accounts/${encodeURIComponent(aid)}/quota`,
          { refresh: true },
          60000,
        )
        toast.success(t('aiProxy.tpl.museQuotaUpdated', { plan: q.quota?.plan || t('aiProxy.tpl.checkedWord'), pct: q.quota?.weekly_pct != null ? ` (${q.quota.weekly_pct}%)` : '' }))
      }
      await loadAccounts()
      void loadStatus()
    } catch (e) {
      setErr(toErr(e, t('aiProxy.s392')))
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
      toast.success(t('aiProxy.s393'))
    } catch (e) {
      setErr(toErr(e, t('aiProxy.s394')))
    } finally {
      setExtDownloading(false)
    }
  }

  // ---------------- 4. Key 管理 (Admin) ----------------

  const handleCreateKey = async () => {
    const nm = newKeyName.trim()
    if (!nm) {
      toast.warn(t('aiProxy.s395'))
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
      toast.success(t('aiProxy.s396'))
      await loadKeys()
      void loadStatus()
    } catch (e) {
      setErr(toErr(e, t('aiProxy.s397')))
    } finally {
      setKeyCreateBusy(false)
    }
  }

  const handleDeleteKey = async (kid: string) => {
    try {
      await api.del(`/api/ai_proxies/muse/admin/keys/${encodeURIComponent(kid)}`)
      toast.success(t('aiProxy.s398'))
      await loadKeys()
      void loadStatus()
    } catch (e) {
      setErr(toErr(e, t('aiProxy.s399')))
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
      toast.success(r.restarted ? t('aiProxy.s400') : t('aiProxy.s401'))
      await loadStatus()
    } catch (e) {
      setErr(toErr(e, t('aiProxy.s402')))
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
      if (list.length > 0) toast.success(t('aiProxy.tpl.museMigratedFrom', { dir: r.source_dir, files: list.join(', ') }))
      else toast.warn(t('aiProxy.tpl.museMigrateNotFound', { dir: r.source_dir }))
      await loadStatus()
      void loadAccounts()
      void loadKeys()
    } catch (e) {
      setErr(toErr(e, t('aiProxy.s403')))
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
      setTab((cur) => (cur === 'assets' || cur === 'keys' || cur === 'history' || (cur === 'config' && isAdmin) ? cur : 'assets'))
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
      title: t('aiProxy.s404'),
      desc: status?.driver === 'mock'
        ? t('aiProxy.s405')
        : isAdmin
          ? t('aiProxy.s406')
          : t('aiProxy.s407'),
      done: acctReady,
      badge: t('aiProxy.tpl.acctsShort', { count: accountsCount }),
    },
    {
      id: 'service',
      title: t('aiProxy.s408'),
      desc: svcRunning
        ? t('aiProxy.tpl.museRunningDriver', { port: status?.port ?? cfgPort, driver: workbenchDriverLabel(status?.driver || cfgDriver) })
        : t('aiProxy.s409'),
      done: svcRunning,
      unlocked: acctReady || svcRunning,
      lockReason: t('aiProxy.s410'),
      badge: svcRunning ? t('aiProxy.s30') : t('aiProxy.s31'),
    },
    {
      id: 'create',
      title: t('aiProxy.s411'),
      desc: t('aiProxy.s412'),
      done: createDone,
      unlocked: acctReady && svcRunning,
      lockReason: t('aiProxy.s413'),
      badge: createDone
        ? (messages.length > 0 ? t('aiProxy.tpl.chatsShort', { count: messages.length }) : imgResults.length > 0 ? t('aiProxy.tpl.imgsShort', { count: imgResults.length }) : t('aiProxy.s414'))
        : t('aiProxy.s415'),
    },
    {
      id: 'integrate',
      title: t('aiProxy.s416'),
      desc: t('aiProxy.s417'),
      done: integrateDone,
      optional: true,
      unlocked: acctReady && svcRunning && (createDone || integrateDone),
      lockReason: t('aiProxy.s418'),
      badge: savedAssetsCount > 0 ? t('aiProxy.tpl.savedShort', { count: savedAssetsCount }) : keysCount > 0 ? `${keysCount} Key` : t('aiProxy.s419'),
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
    lang,
  ])

  const footerHints = useMemo(() => {
    if (activeStep === 'accounts') {
      return {
        pending: isAdmin
          ? t('aiProxy.s420')
          : t('aiProxy.s421'),
        ready: status?.driver === 'mock'
          ? t('aiProxy.s422')
          : t('aiProxy.tpl.museStep1Ready', { count: accountsCount }),
      }
    }
    if (activeStep === 'service') {
      return {
        pending: needsAccountBeforeStart
          ? t('aiProxy.s423')
          : isAdmin
            ? t('aiProxy.s424')
            : t('aiProxy.s425'),
        ready: t('aiProxy.tpl.museStep2Ready', { port: status?.port ?? cfgPort }),
      }
    }
    if (activeStep === 'create') {
      return {
        pending: svcRunning
          ? t('aiProxy.s426')
          : t('aiProxy.s427'),
        ready: t('aiProxy.s428'),
      }
    }
    return {
      pending: t('aiProxy.s429'),
      ready: t('aiProxy.s430'),
    }
  }, [activeStep, isAdmin, status?.driver, status?.port, accountsCount, needsAccountBeforeStart, cfgPort, svcRunning, lang])

  const body = (
    <Stack gap={10}>
      {/* 紧凑单行服务控制与端点工具栏 */}
      <div className="aip-hero" style={{ padding: '10px 12px', gap: 6, minWidth: 0 }}>
        <div className="aip-hero-top" style={{ gap: 8 }}>
          <div className="aip-hero-title" style={{ gap: 7, minWidth: 0 }}>
            <span style={{ fontSize: 19 }}>🎨</span>
            <h2 style={{ fontSize: 15.5 }}>{t('aiProxy.s431')}</h2>
            <HelpTipPopover
              size="sm"
              title={t('aiProxy.s63')}
              items={[
                t('aiProxy.s432'),
                t('aiProxy.s433'),
                t('aiProxy.s434'),
              ]}
            />
            <Badge tone={status?.running ? 'ok' : 'warn'}>
              {status?.running ? t('aiProxy.tpl.runningPort', { port: status.port }) : t('aiProxy.s31')}
            </Badge>
            <Badge tone="info">{t('aiProxy.s435')} {workbenchDriverLabel(status?.driver || cfgDriver)}</Badge>
            <Badge tone="neutral">{t('aiProxy.s139')} {status?.accounts_count ?? 0}</Badge>
          </div>
          <div className="aip-hero-actions" style={{ gap: 6 }}>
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
                        {t('aiProxy.s436')}
                      </Button>
                      <Button
                        size="sm"
                        kind="ghost"
                        disabled
                        title={t('aiProxy.s437')}
                      >
                        {t('aiProxy.s140')}
                      </Button>
                    </>
                  ) : (
                    <Button size="sm" kind="primary" busy={svcBusy} onClick={() => void handleServiceAction('start')}>
                      {svcBusy ? t('aiProxy.s438') : t('aiProxy.s439')}
                    </Button>
                  )
                ) : (
                  <>
                    <Button size="sm" kind="ghost" busy={svcBusy} onClick={() => void handleServiceAction('restart')}>
                      {svcBusy ? t('aiProxy.s141') : t('aiProxy.s142')}
                    </Button>
                    <Button size="sm" kind="danger" busy={svcBusy} onClick={() => void handleServiceAction('stop')}>
                      {t('aiProxy.s143')}
                    </Button>
                  </>
                )}
                <Button
                  size="sm"
                  kind="ghost"
                  busy={syncBusy}
                  disabled={!status?.running && (status?.accounts_count ?? 0) === 0}
                  title={!status?.running && (status?.accounts_count ?? 0) === 0 ? t('aiProxy.s440') : undefined}
                  onClick={() => void handleSyncToLlm()}
                >
                  {syncBusy ? t('aiProxy.s441') : t('aiProxy.s146')}
                </Button>
              </>
            )}
            <Button size="sm" kind="ghost" busy={statusLoading} onClick={() => void loadStatus()}>
              {statusLoading ? t('aiProxy.s442') : t('aiProxy.s121')}
            </Button>
          </div>
        </div>
        <div className="aip-endpoints" style={{ gap: 6, minWidth: 0 }}>
          <span className="aip-endpoint-chip" style={{ padding: '2px 8px', fontSize: 11.5, maxWidth: '100%', overflowWrap: 'anywhere' }}>
            {t('workbenchUi.endpoint.openai')}{status?.openai_base_url || `http://127.0.0.1:${status?.port ?? cfgPort}/v1`}
            <CopyButton text={status?.openai_base_url || `http://127.0.0.1:${status?.port ?? cfgPort}/v1`} label={t('aiProxy.s128')} />
          </span>
          {isAdmin && status?.data_dir && (
            <details style={{ fontSize: 11.5, color: 'var(--fg3)', display: 'inline-block' }}>
              <summary style={{ cursor: 'pointer', userSelect: 'none' }}>{t('aiProxy.s148')}</summary>
              <div style={{ marginTop: 4, fontSize: 11.5, color: 'var(--fg2)', wordBreak: 'break-all' }}>
                {t('workbenchUi.endpoint.pid')}{status?.pid ?? '—'} {t('aiProxy.s149')}{status.data_dir}
              </div>
            </details>
          )}
        </div>
      </div>

      {err && <ErrorBox error={err} onClose={() => setErr(null)} />}

      {/* 单层紧凑向导 + 常用子面板直达胶囊（消除双 Tab 栏堆叠） */}
      <StepWizardBar
        compact
        flowKey={MUSE_FLOW_KEY}
        title={t('aiProxy.s443')}
        steps={wizardSteps}
        activeId={activeStep}
        onChange={handleStepChange}
        extra={
          <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4, flexWrap: 'wrap' }}>
            <Button
              size="sm"
              kind={activeStep === 'create' && tab === 'media' ? 'primary' : 'ghost'}
              onClick={() => handleTabChange('media')}
            >
              {t('aiProxy.s444')}
            </Button>
            <Button
              size="sm"
              kind={activeStep === 'integrate' && tab === 'assets' ? 'primary' : 'ghost'}
              onClick={() => handleTabChange('assets')}
            >
              {t('aiProxy.s445')}
            </Button>
            <Button
              size="sm"
              kind={tab === 'history' ? 'primary' : 'ghost'}
              onClick={() => handleTabChange('history')}
            >
              {t('aiProxy.s446')}
            </Button>
            {isAdmin && (
              <Button
                size="sm"
                kind={activeStep === 'integrate' && tab === 'config' ? 'primary' : 'ghost'}
                onClick={() => handleTabChange('config')}
              >
                {t('aiProxy.s447')}
              </Button>
            )}
          </div>
        }
      />

      <div className="wiz-panel-stage">
        {/* ==================== STEP 1: 绑定 Muse 账号（非管理员号池状态） ==================== */}
        {activeStep === 'accounts' && !isAdmin && (
          <Stack gap={14}>
            <StepStageBanner
              stepNumber={1}
              title={t('aiProxy.s448')}
              subtitle={t('aiProxy.s449')}
              actions={
                <Button size="sm" kind="ghost" busy={statusLoading} onClick={() => void loadStatus()}>
                  {t('aiProxy.s450')}
                </Button>
              }
            />
            <Card
              title={t('aiProxy.s451')}
              subtitle={t('aiProxy.s452')}
            >
              <Stack gap={12}>
                <StatRow>
                  <StatTile label={t('aiProxy.s453')} value={t('aiProxy.tpl.countGe', { count: accountsCount })} />
                  <StatTile label={t('aiProxy.s454')} value={workbenchDriverLabel(status?.driver || cfgDriver)} />
                  <StatTile label={t('aiProxy.s455')} value={svcRunning ? t('aiProxy.tpl.runningPort', { port: status?.port ?? cfgPort }) : t('aiProxy.s31')} />
                  <StatTile label={t('aiProxy.s456')} value={acctReady ? t('aiProxy.s457') : t('aiProxy.s458')} />
                </StatRow>
                {!acctReady ? (
                  <div className="aip-admin-banner">
                    <span>
                      {t('aiProxy.s459')}
                    </span>
                    <Button size="sm" kind="ghost" busy={statusLoading} onClick={() => void loadStatus()}>
                      {t('aiProxy.s98')}
                    </Button>
                  </div>
                ) : (
                  <div className="aip-toast" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                    <span>
                      ✅ {status?.driver === 'mock' ? t('aiProxy.s460') : t('aiProxy.tpl.museSharedReady', { count: accountsCount })}
                    </span>
                    <Button size="sm" kind="primary" onClick={() => handleStepChange(svcRunning ? 'create' : 'service')}>
                      {svcRunning ? t('aiProxy.s461') : t('aiProxy.s462')}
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
              title={t('aiProxy.s408')}
              subtitle={
                isAdmin
                  ? t('aiProxy.s463')
                  : t('aiProxy.s464')
              }
              actions={
                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                  {isAdmin && (
                    <Button size="sm" kind="ghost" onClick={() => handleTabChange('config')}>
                      {t('aiProxy.s465')}
                    </Button>
                  )}
                  <Button size="sm" kind="ghost" busy={statusLoading} onClick={() => void loadStatus()}>
                    {t('aiProxy.s466')}
                  </Button>
                </div>
              }
            />

            {needsAccountBeforeStart && (
              <div className="aip-admin-banner">
                <span>
                  ⚠️ {flowMode === 'custom' ? t('aiProxy.s467') : ''}{t('aiProxy.s468')}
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
                    ← {isAdmin ? t('aiProxy.s469') : t('aiProxy.s470')}
                  </Button>
                  {isAdmin && (
                    <Button size="sm" kind="ghost" onClick={() => handleTabChange('config')}>
                      {t('aiProxy.s471')}
                    </Button>
                  )}
                </div>
              </div>
            )}

            <Card
              title={t('aiProxy.s472')}
              subtitle={
                status?.chromium_detected
                  ? t('aiProxy.tpl.chromiumReady', { path: status.chromium_detected })
                  : isAdmin
                    ? t('aiProxy.s473')
                    : t('aiProxy.s474')
              }
            >
              <Stack gap={12}>
                <StatRow>
                  <StatTile label={t('aiProxy.s83')} value={svcRunning ? t('aiProxy.s475') : t('aiProxy.s476')} />
                  <StatTile label={t('aiProxy.s477')} value={workbenchDriverLabel(status?.driver || cfgDriver)} />
                  <StatTile label={t('aiProxy.s478')} value={t('aiProxy.tpl.countGe', { count: accountsCount })} />
                  <StatTile
                    label={isAdmin ? t('aiProxy.s479') : t('aiProxy.s480')}
                    value={isAdmin ? `${status?.port ?? cfgPort} / ${status?.cdp_port ?? cfgCdpPort}` : `${status?.port ?? cfgPort}`}
                  />
                </StatRow>

                <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 13 }}>
                  <span className="muted">{t('aiProxy.s481')}</span>
                  <Mono>{status?.openai_base_url || `http://127.0.0.1:${status?.port ?? cfgPort}/v1`}</Mono>
                  <CopyButton
                    text={status?.openai_base_url || `http://127.0.0.1:${status?.port ?? cfgPort}/v1`}
                    label={t('aiProxy.s113')}
                  />
                </div>

                {status?.last_error && (
                  <div style={{ padding: '8px 12px', borderRadius: 8, background: 'rgba(239,68,68,0.08)', border: '1px solid rgba(239,68,68,0.3)', fontSize: 12.5, color: '#dc2626' }}>
                    <div className="aip-err-clamp" style={{ display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden', wordBreak: 'break-word' }}>
                      {t('aiProxy.s482')}{summarizeMuseError(status.last_error)}
                    </div>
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
                          title={needsAccountBeforeStart ? t('aiProxy.s483') : t('aiProxy.s408')}
                          onClick={() => void handleServiceAction('start')}
                        >
                          {needsAccountBeforeStart ? t('aiProxy.s484') : t('aiProxy.s485')}
                        </Button>
                        {needsAccountBeforeStart && (
                          <Button
                            kind="ghost"
                            onClick={() => {
                              handleStepChange('accounts')
                              setAcctModalOpen(true)
                            }}
                          >
                            {t('aiProxy.s486')}
                          </Button>
                        )}
                      </>
                    ) : (
                      <>
                        <Button kind="primary" onClick={() => handleStepChange('create')}>
                          {t('aiProxy.s487')}
                        </Button>
                        <Button kind="ghost" busy={svcBusy} onClick={() => void handleServiceAction('restart')}>
                          {t('aiProxy.s488')}
                        </Button>
                        <Button kind="danger" busy={svcBusy} onClick={() => void handleServiceAction('stop')}>
                          {t('aiProxy.s489')}
                        </Button>
                        <Button kind="ghost" busy={syncBusy} onClick={() => void handleSyncToLlm()}>
                          {t('aiProxy.s490')}
                        </Button>
                      </>
                    )
                  ) : svcRunning ? (
                    <Button kind="primary" onClick={() => handleStepChange('create')}>
                      {t('aiProxy.s491')}
                    </Button>
                  ) : (
                    <span className="muted" style={{ fontSize: 12.5 }}>
                      {t('aiProxy.s492')}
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
              title={t('aiProxy.s411')}
              subtitle={t('aiProxy.s493')}
              actions={
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind={tab !== 'media' ? 'primary' : 'ghost'}
                    onClick={() => handleTabChange('chat')}
                  >
                    {t('aiProxy.s494')}
                  </Button>
                  <Button
                    size="sm"
                    kind={tab === 'media' ? 'primary' : 'ghost'}
                    onClick={() => handleTabChange('media')}
                  >
                    {t('aiProxy.s495')}
                  </Button>
                </div>
              }
            />
            {!svcRunning && (
              <div className="aip-admin-banner">
                <span>
                  ⚠️ {flowMode === 'custom' ? t('aiProxy.s467') : ''}
                  {needsAccountBeforeStart
                    ? t('aiProxy.s496')
                    : t('aiProxy.s497')}
                </span>
                <Button
                  size="sm"
                  kind="primary"
                  onClick={() => handleStepChange(needsAccountBeforeStart ? 'accounts' : 'service')}
                >
                  {needsAccountBeforeStart ? t('aiProxy.s498') : t('aiProxy.s499')}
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
              title={t('aiProxy.s500')}
              subtitle={t('aiProxy.s501')}
              actions={
                <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <Button
                    size="sm"
                    kind={tab === 'assets' ? 'primary' : 'ghost'}
                    onClick={() => handleTabChange('assets')}
                  >
                    {t('aiProxy.s502')}
                  </Button>
                  <Button
                    size="sm"
                    kind={tab === 'keys' ? 'primary' : 'ghost'}
                    onClick={() => handleTabChange('keys')}
                  >
                    {t('aiProxy.s503')}
                  </Button>
                  <Button
                    size="sm"
                    kind={tab === 'history' ? 'primary' : 'ghost'}
                    onClick={() => handleTabChange('history')}
                  >
                    {t('aiProxy.s446')}
                  </Button>
                  {isAdmin && (
                    <Button
                      size="sm"
                      kind={tab === 'config' ? 'primary' : 'ghost'}
                      onClick={() => handleTabChange('config')}
                    >
                      {t('aiProxy.s504')}
                    </Button>
                  )}
                </div>
              }
            />
            {!svcRunning && (
              <div className="aip-admin-banner">
                <span>
                  ⚠️ {flowMode === 'custom' ? t('aiProxy.s467') : ''}
                  {needsAccountBeforeStart
                    ? t('aiProxy.s505')
                    : t('aiProxy.s506')}
                </span>
                <Button
                  size="sm"
                  kind="primary"
                  onClick={() => handleStepChange(needsAccountBeforeStart ? 'accounts' : 'service')}
                >
                  {needsAccountBeforeStart ? t('aiProxy.s498') : t('aiProxy.s499')}
                </Button>
              </div>
            )}
          </>
        )}

        {/* ==================== TAB 1: 💬 在线对话 ==================== */}
        {activeStep === 'create' && tab !== 'media' && (
        <Card
          title={t('aiProxy.s507')}
          subtitle={t('aiProxy.s508')}
        >
          <Stack gap={12}>
            <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'flex-end' }}>
              <div style={{ minWidth: 210 }}>
                <Field label={t('aiProxy.s509')}>
                  <Select
                    value={chatModel}
                    onChange={setChatModel}
                    options={[
                      { value: 'muse-chat', label: t('aiProxy.s510') },
                      { value: 'gpt-4o', label: t('aiProxy.s511') },
                    ]}
                  />
                </Field>
              </div>
              <div style={{ flex: '1 1 260px' }}>
                <Field label={t('aiProxy.s165')}>
                  <Input
                    value={systemPrompt}
                    onChange={setSystemPrompt}
                    placeholder={t('aiProxy.s512')}
                  />
                </Field>
              </div>
            </div>

            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
              <div className="hstack" style={{ gap: 16, flexWrap: 'wrap' }}>
                <Toggle checked={streamMode} onChange={setStreamMode} label={t('aiProxy.s513')} />
                <Toggle checked={keepThread} onChange={setKeepThread} label={t('aiProxy.s514')} />
                <Toggle checked={webSearchMode} onChange={setWebSearchMode} label={t('aiProxy.s515')} />
              </div>
              <Button size="sm" kind="ghost" disabled={chatBusy || messages.length === 0} onClick={() => setMessages([])}>
                {t('aiProxy.s102')}
              </Button>
            </div>

            <div className="aip-chat-box">
              {messages.length === 0 ? (
                <Empty
                  label={t('aiProxy.s516')}
                  hint={t('aiProxy.s517')}
                />
              ) : (
                messages.map((m, i) => (
                  <div key={i} className={`aip-msg ${m.role === 'user' ? 'aip-msg-user' : 'aip-msg-assistant'}`}>
                    <div style={{ fontSize: 11.5, color: 'var(--fg2)', marginBottom: 4 }}>
                      <strong>{m.role === 'user' ? t('aiProxy.s518') : `🎨 Muse (${chatModel})`}</strong>
                    </div>
                    <div>{m.content || (chatBusy && i === messages.length - 1 ? t('aiProxy.s519') : '')}</div>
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
                  placeholder={t('aiProxy.s520')}
                />
              </div>
              {chatBusy ? (
                <Button kind="danger" onClick={stopChat}>{t('aiProxy.s143')}</Button>
              ) : (
                <Button kind="primary" disabled={!chatInput.trim()} onClick={() => void sendChat()}>{t('aiProxy.s109')}</Button>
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
              label={t('aiProxy.s521')}
            />
            <Button size="sm" kind="ghost" onClick={() => handleTabChange('assets')}>
              {t('aiProxy.s522')}
            </Button>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 340px), 1fr))', gap: 14 }}>
            {/* 文生图 / 参考图重绘 */}
            <Card
              title={t('aiProxy.s523')}
              subtitle={t('aiProxy.s524')}
            >
              <Stack gap={10}>
                <Field label={t('aiProxy.s525')}>
                  <Textarea
                    rows={3}
                    value={imgPrompt}
                    onChange={setImgPrompt}
                    placeholder={t('aiProxy.s526')}
                    disabled={imgBusy}
                  />
                </Field>
                <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 90px', gap: 8 }}>
                  <Field label={t('aiProxy.s527')}>
                    <Select value={imgSize} onChange={setImgSize} options={getImageSizes()} disabled={imgBusy} />
                  </Field>
                  <Field label={t('aiProxy.s528')}>
                    <Input value={imgCount} onChange={setImgCount} disabled={imgBusy} />
                  </Field>
                </div>
                <div className="hstack" style={{ gap: 14, flexWrap: 'wrap' }}>
                  <Toggle checked={imgAsync} onChange={setImgAsync} label={t('aiProxy.s529')} />
                  <Toggle checked={imgTransparent} onChange={setImgTransparent} label={t('aiProxy.s530')} />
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
                    {t('aiProxy.s531')}
                  </Button>
                  {imgRefDataUrl && (
                    <>
                      <Badge tone="info">{t('aiProxy.s532')}</Badge>
                      <Button size="sm" kind="ghost" onClick={() => setImgRefDataUrl('')}>{t('aiProxy.s533')}</Button>
                    </>
                  )}
                </div>
                <Button kind="primary" busy={imgBusy} disabled={!imgPrompt.trim()} onClick={() => void handleGenerateImage()}>
                  {t('aiProxy.s534')}
                </Button>

                {imgTask && (
                  <div style={{ padding: 10, borderRadius: 8, background: 'var(--bg2)', fontSize: 12.5 }}>
                    <div className="hstack" style={{ gap: 8 }}>
                      <Badge tone={imgTask.status === 'completed' ? 'ok' : imgTask.status === 'failed' ? 'bad' : 'info'}>
                        {t('aiProxy.s535')} · {workbenchStatusLabel(imgTask.status)}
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
                            alt={im.revised_prompt || t('aiProxy.tpl.imgIndex', { idx: idx + 1 })}
                            style={{ width: '100%', aspectRatio: '3 / 4', objectFit: 'cover', display: 'block' }}
                          />
                          <div style={{ padding: 6, display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 4 }}>
                            <span className="muted" style={{ fontSize: 11 }}>{t('aiProxy.s536')} {idx + 1}</span>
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
                              {savedAssetKeys[saveKey] ? t('aiProxy.s537') : t('aiProxy.s538')}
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
              title={t('aiProxy.s539')}
              subtitle={t('aiProxy.s540')}
            >
              <Stack gap={10}>
                <Field label={t('aiProxy.s541')}>
                  <Textarea
                    rows={3}
                    value={vidPrompt}
                    onChange={setVidPrompt}
                    placeholder={t('aiProxy.s542')}
                    disabled={vidBusy}
                  />
                </Field>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 8 }}>
                  <Field label={t('aiProxy.s543')}>
                    <Select value={vidSize} onChange={setVidSize} options={getVideoSizes()} disabled={vidBusy} />
                  </Field>
                  <Field label={t('aiProxy.s544')}>
                    <Input
                      type="number"
                      value={vidDuration}
                      onChange={setVidDuration}
                      placeholder={t('aiProxy.s545')}
                      disabled={vidBusy}
                    />
                  </Field>
                </div>
                <Button kind="primary" busy={vidBusy} disabled={!vidPrompt.trim()} onClick={() => void handleGenerateVideo()}>
                  {t('aiProxy.s546')}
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
                          {workbenchStatusLabel(vidTask.status)}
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
                            {savedAssetKeys[`manual_vid_${vidTask.id}`] ? t('aiProxy.s547') : t('aiProxy.s548')}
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
              title={t('aiProxy.tpl.museRecentTasks', { count: adminTasks.length })}
              actions={<Button size="sm" kind="ghost" onClick={() => void loadAdminTasksAndStats()}>{t('aiProxy.s121')}</Button>}
            >
              <Stack gap={6}>
                {adminTasks.slice(0, 12).map((taskItem) => (
                  <div
                    key={taskItem.id}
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
                      <Badge tone={taskItem.status === 'completed' ? 'ok' : taskItem.status === 'failed' ? 'bad' : 'info'}>{workbenchStatusLabel(taskItem.status)}</Badge>
                      <Mono>{taskItem.id}</Mono>
                      <span className="muted">{taskItem.model || (taskItem.kind === 'image' ? t('workbenchUi.task.image') : taskItem.kind === 'video' ? t('workbenchUi.task.video') : taskItem.kind || '')}</span>
                      <span className="clamp-1" style={{ maxWidth: 320 }}>
                        {String((taskItem.request as Record<string, unknown> | undefined)?.prompt || '')}
                      </span>
                    </div>
                    {taskItem.created_at && <span className="muted">{fmtTime(taskItem.created_at)}</span>}
                  </div>
                ))}
              </Stack>
            </Card>
          )}
        </Stack>
      )}

      {/* ==================== TAB 2.5: 📦 全平台统一素材库 ==================== */}
      {activeStep === 'integrate' && tab === 'assets' && (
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
            title={t('aiProxy.s404')}
            subtitle={t('aiProxy.s549')}
            actions={
              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind="ghost" onClick={() => handleTabChange('config')}>
                  {t('aiProxy.s550')}
                </Button>
                <Button size="sm" kind="primary" onClick={() => setAcctModalOpen(true)}>
                  {t('aiProxy.s551')}
                </Button>
              </div>
            }
          />
          <Card
            title={t('aiProxy.tpl.musePoolTitle', { count: accounts.length })}
            subtitle={t('aiProxy.s552')}
            actions={
              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind="ghost" busy={extDownloading} onClick={() => void handleDownloadExtension()}>
                  {t('aiProxy.s553')}
                </Button>
                <Button size="sm" kind="ghost" busy={acctsLoading} onClick={() => void loadAccounts()}>
                  {t('aiProxy.s121')}
                </Button>
                <Button size="sm" kind="primary" onClick={() => setAcctModalOpen(true)}>
                  {t('aiProxy.s551')}
                </Button>
              </div>
            }
          >
            {accounts.length === 0 ? (
              <Empty
                label={t('aiProxy.s554')}
                hint={t('aiProxy.s555')}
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
                            {!a.enabled ? t('aiProxy.s130') : workbenchStatusLabel(a.status || 'active')}
                          </Badge>
                          {q?.plan && <Badge tone="info">{q.plan}{q.weekly_pct != null ? t('aiProxy.tpl.usedPct', { pct: q.weekly_pct }) : ''}</Badge>}
                          <span className="muted" style={{ fontSize: 12 }}>
                            {t('workbenchUi.label.cookieCount', { count: a.cookie_names?.length ?? 0 })}
                          </span>
                        </div>
                        <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                          {status?.running && (
                            <>
                              <Button size="sm" kind="ghost" busy={busy} onClick={() => void handleAccountAction(a.id, 'renew')}>
                                {t('aiProxy.s557')}
                              </Button>
                              <Button size="sm" kind="ghost" busy={busy} onClick={() => void handleAccountAction(a.id, 'quota')}>
                                {t('aiProxy.s558')}
                              </Button>
                              <Button size="sm" kind="ghost" busy={busy} onClick={() => void handleAccountAction(a.id, 'reset')}>
                                {t('aiProxy.s559')}
                              </Button>
                            </>
                          )}
                          <Button size="sm" kind="ghost" busy={busy} onClick={() => void handleAccountAction(a.id, 'toggle', a.enabled)}>
                            {a.enabled ? t('aiProxy.s273') : t('aiProxy.s213')}
                          </Button>
                          <Button size="sm" kind="danger" busy={busy} onClick={() => void handleAccountAction(a.id, 'delete')}>
                            {t('aiProxy.s223')}
                          </Button>
                        </div>
                      </div>
                      {a.last_error && (
                        <div style={{ fontSize: 12, color: '#dc2626' }}>{t('aiProxy.s560')}{a.last_error}</div>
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
            title={t('aiProxy.s561')}
            subtitle={t('aiProxy.s562')}
          >
            <Stack gap={10}>
              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap', fontSize: 13 }}>
                <span className="muted">{t('workbenchUi.endpoint.baseUrl')}</span>
                <Mono>{status?.openai_base_url || 'http://127.0.0.1:18610/v1'}</Mono>
                <CopyButton text={status?.openai_base_url || 'http://127.0.0.1:18610/v1'} label={t('aiProxy.s113')} />
              </div>
              <div className="muted" style={{ fontSize: 12.5, lineHeight: 1.7 }}>
                {t('aiProxy.s563')}<Mono>muse-chat</Mono> · {t('workbenchUi.label.protocolAlias', { aliases: 'gpt-4o' })}<br />
                {t('aiProxy.s565')}<Mono>muse-image</Mono> · {t('workbenchUi.label.protocolAlias', { aliases: 'dall-e-3 / gpt-image-1' })}<br />
                {t('aiProxy.s566')}<Mono>muse-video</Mono> · {t('workbenchUi.label.protocolAlias', { aliases: 'sora' })}
              </div>
            </Stack>
          </Card>

          {isAdmin && (
            <Card
              title={t('aiProxy.tpl.museKeysTitle', { count: keys.length })}
              subtitle={t('aiProxy.s567')}
              actions={<Button size="sm" kind="ghost" busy={keysLoading} onClick={() => void loadKeys()}>{t('aiProxy.s121')}</Button>}
            >
              <Stack gap={10}>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                  <div style={{ flex: '1 1 180px' }}>
                    <Field label={t('aiProxy.s568')}>
                      <Input value={newKeyName} onChange={setNewKeyName} placeholder={t('aiProxy.s569')} />
                    </Field>
                  </div>
                  <div style={{ flex: '1 1 200px' }}>
                    <Field label={t('aiProxy.s570')}>
                      <Input value={newKeyNote} onChange={setNewKeyNote} placeholder={t('aiProxy.s571')} />
                    </Field>
                  </div>
                  <Button size="sm" kind="primary" busy={keyCreateBusy} onClick={() => void handleCreateKey()}>
                    {t('aiProxy.s572')}
                  </Button>
                </div>

                {justCreatedKey && (
                  <div style={{ padding: 10, borderRadius: 8, background: 'rgba(16,185,129,0.1)', border: '1px solid rgba(16,185,129,0.35)' }}>
                    <div className="hstack" style={{ justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                      <strong style={{ fontSize: 12.5 }}>{t('aiProxy.s573')}</strong>
                      <div className="hstack" style={{ gap: 6 }}>
                        <Mono>{justCreatedKey}</Mono>
                        <CopyButton text={justCreatedKey} label={t('aiProxy.s574')} />
                      </div>
                    </div>
                  </div>
                )}

                {keys.length === 0 ? (
                  <Empty label={t('aiProxy.s575')} hint={t('aiProxy.s576')} />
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
                          <Badge tone={k.revoked ? 'bad' : 'ok'}>{k.revoked ? t('aiProxy.s577') : t('aiProxy.s578')}</Badge>
                          <span className="muted">{t('aiProxy.s579')} {k.usage?.requests_24h ?? 0}</span>
                        </div>
                        <Button size="sm" kind="danger" onClick={() => void handleDeleteKey(k.id)}>{t('aiProxy.s223')}</Button>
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
              <StatTile label={t('aiProxy.s580')} value={fmtNum(stats.total ?? 0)} />
              <StatTile label={t('aiProxy.s581')} value={fmtNum(stats.errors ?? 0)} />
              <StatTile label={t('aiProxy.s582')} value={`${Math.round(stats.avg_duration_ms ?? 0)} ms`} />
              <StatTile label={t('aiProxy.s583')} value={`${status?.port ?? cfgPort} / ${status?.cdp_port ?? cfgCdpPort}`} />
            </StatRow>
          )}

          <Card
            title={t('aiProxy.s584')}
            subtitle={
              status?.chromium_detected
                ? t('aiProxy.tpl.chromiumDetected', { path: status.chromium_detected })
                : t('aiProxy.s585')
            }
          >
            <Stack gap={10}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
                <Field label={t('aiProxy.s454')}>
                  <Select
                    value={cfgDriver}
                    onChange={setCfgDriver}
                    options={[
                      { value: 'browser', label: t('aiProxy.s586') },
                      { value: 'mock', label: t('aiProxy.s587') },
                    ]}
                  />
                </Field>
                <Field label={t('aiProxy.s588')}>
                  <Select
                    value={cfgPoolStrategy}
                    onChange={setCfgPoolStrategy}
                    options={[
                      { value: 'affinity', label: t('aiProxy.s589') },
                      { value: 'lru', label: t('aiProxy.s590') },
                      { value: 'round_robin', label: t('aiProxy.s591') },
                    ]}
                  />
                </Field>
                <Field label={t('aiProxy.s592')}>
                  <Input value={cfgPort} onChange={setCfgPort} placeholder="18610" />
                </Field>
                <Field label={t('aiProxy.s593')}>
                  <Input value={cfgCdpPort} onChange={setCfgCdpPort} placeholder="19210" />
                </Field>
                <Field label={t('aiProxy.s594')}>
                  <Input value={cfgConcurrency} onChange={setCfgConcurrency} placeholder="2" />
                </Field>
                <Field label={t('aiProxy.s595')}>
                  <Input value={cfgWarmThreads} onChange={setCfgWarmThreads} placeholder="0" />
                </Field>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 10 }}>
                <Field label={t('aiProxy.s596')}>
                  <Input value={cfgChromium} onChange={setCfgChromium} placeholder={t('aiProxy.s597')} />
                </Field>
                <Field label={t('aiProxy.s598')}>
                  <Input value={cfgProxy} onChange={setCfgProxy} placeholder={t('aiProxy.s599')} />
                </Field>
              </div>

              <div className="hstack" style={{ gap: 20, flexWrap: 'wrap' }}>
                <Toggle checked={cfgHeadless} onChange={setCfgHeadless} label={t('aiProxy.s600')} />
                <Toggle checked={cfgKeepalive} onChange={setCfgKeepalive} label={t('aiProxy.s601')} />
              </div>

              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind="primary" busy={cfgSaveBusy} onClick={() => void handleSaveConfig(true)}>
                  {t('aiProxy.s602')}
                </Button>
                <Button size="sm" kind="ghost" busy={cfgSaveBusy} onClick={() => void handleSaveConfig(false)}>
                  {t('aiProxy.s603')}
                </Button>
              </div>
            </Stack>
          </Card>

          <Card
            title={t('aiProxy.s604')}
            subtitle={t('aiProxy.s605')}
          >
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <div style={{ flex: '1 1 280px' }}>
                <Input
                  value={migrateDir}
                  onChange={setMigrateDir}
                  placeholder={t('aiProxy.s606')}
                />
              </div>
              <Button size="sm" kind="primary" busy={migrateBusy} onClick={() => void handleMigrateCompanion()}>
                {t('aiProxy.s607')}
              </Button>
            </div>
          </Card>

          <Card title={t('aiProxy.s608')}>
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
                : t('aiProxy.s609')}
            </pre>
          </Card>
        </Stack>
      )}

        {tab === 'history' && (
          <ProxyTaskHistoryPanel
            provider="muse"
            title={t('aiProxy.s610')}
            subtitle={t('aiProxy.s611')}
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
                title={!svcRunning && accountsCount === 0 ? t('aiProxy.s612') : undefined}
                onClick={() => void handleSyncToLlm()}
              >
                {t('aiProxy.s613')}
              </Button>
            ) : (
              <Button size="sm" kind="primary" onClick={() => handleStepChange('create')}>
                {t('aiProxy.s614')}
              </Button>
            )
          }
        />
      </div>

      {isAdmin && (
        <Modal open={acctModalOpen} title={t('aiProxy.s615')} onClose={() => setAcctModalOpen(false)}>
          <Stack gap={10}>
            <Field label={t('aiProxy.s616')}>
              <Input value={newAcctLabel} onChange={setNewAcctLabel} placeholder={t('aiProxy.s617')} />
            </Field>
            <Field
              label={t('aiProxy.s618')}
              hint={t('aiProxy.s619')}
            >
              <Textarea
                rows={6}
                value={newAcctCookieRaw}
                onChange={setNewAcctCookieRaw}
                placeholder={t('aiProxy.s620')}
              />
            </Field>
            <div className="hstack" style={{ justifyContent: 'flex-end', gap: 8 }}>
              <Button size="sm" kind="ghost" onClick={() => setAcctModalOpen(false)}>{t('aiProxy.s322')}</Button>
              <Button size="sm" kind="primary" busy={acctSaveBusy} onClick={() => void handleAddAccount()}>
                {t('aiProxy.s621')}
              </Button>
            </div>
          </Stack>
        </Modal>
      )}
    </Stack>
  )

  if (embedded) return body
  return (
    <Page fullWidth title={t('aiProxy.s622')} desc={t('aiProxy.s623')}>
      {body}
    </Page>
  )
}
