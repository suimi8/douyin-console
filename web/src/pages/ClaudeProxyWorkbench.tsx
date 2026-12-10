import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, getConsoleToken } from '../api'
import { getDeviceFingerprint } from '../lib/fingerprint'
import { usePermissions } from '../hooks/usePermissions'
import { useViewMode, SimpleGuideBox } from '../hooks/useViewMode'
import { StepWizardBar, type WizardStepDef } from '../components/StepWizard'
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

type ClaudeTab = 'chat' | 'accounts' | 'keys' | 'usage' | 'history' | 'admin_ops'
type ClaudeGuideStep = 'service' | 'accounts' | 'keys' | 'chat'
type ClaudeSimpleStep = 'ready' | 'chat' | 'connect'
type ProtocolMode = 'chat' | 'responses' | 'messages'

interface ClaudeStatus {
  running: boolean
  pid?: number | null
  host: string
  port: number
  base_url: string
  openai_base_url: string
  anthropic_base_url: string
  data_dir: string
  runtime_ready: boolean
  accounts_count: number
  keys_count: number
  last_error?: string
  logs_tail?: string[]
  is_admin?: boolean
}

interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  reasoning?: string
}

interface AccountRow {
  id: string
  label?: string
  org?: string
  source?: string
  enabled?: boolean
  eligible?: boolean
  available?: boolean
  exhausted?: boolean
  sessionInvalid?: boolean
  auto_disabled?: boolean
  has_cf_clearance?: boolean
  cooldownUntil?: number
  cooldown_remaining_s?: number
  inFlight?: number
  inflight?: number
  ok?: number
  fail?: number
  last_error?: string
  last_error_summary?: string
  last_error_raw?: string
  requests_total?: number
  tokens_total?: number
  quota_5h?: { utilization?: number; resets_at?: number; status?: string }
  quota_7d?: { utilization?: number; resets_at?: number; status?: string }
  quota?: {
    windows?: {
      '5h'?: { utilization?: number; resetsAt?: number }
      '7d'?: { utilization?: number; resetsAt?: number }
    }
    remaining?: number
  }
  stats?: {
    ok?: number
    fail?: number
    lastError?: string
  }
}

interface KeyRow {
  id: string
  name?: string
  role?: string
  key?: string
  key_masked?: string
  masked?: string
  enabled?: boolean
  rpm?: number
  tpm?: number
  models?: string[]
  ipWhitelist?: string[]
  hostedTools?: boolean
  webFetch?: boolean
  quota?: {
    limitTokens?: number
    usedTokens?: number
    limitRequests?: number
    usedRequests?: number
  }
  lastUsedAt?: number | null
}

function summarizeProxyError(raw?: string): string {
  const text = (raw || '').trim()
  if (!text) return ''
  const lower = text.toLowerCase()
  const rm = text.match(/resets_?[Aa]t\\?"?\s*:\s*(\d{10,13})/)
  let resetSuffix = ''
  if (rm) {
    const ms = Number(rm[1]) > 1e12 ? Number(rm[1]) : Number(rm[1]) * 1000
    const d = new Date(ms)
    if (!Number.isNaN(d.getTime())) {
      const hh = String(d.getHours()).padStart(2, '0')
      const mm = String(d.getMinutes()).padStart(2, '0')
      resetSuffix = `（预计 ${hh}:${mm} 恢复）`
    }
  }
  if (/\b429\b/.test(text) || lower.includes('rate_limit') || lower.includes('exceeded_limit')) {
    return `账号额度触发限流${resetSuffix || '（正在冷却恢复中）'}`
  }
  if (lower.includes('cloudflare') || lower.includes('cf_clearance') || lower.includes('just a moment')) {
    return '触发 Cloudflare 安全验证，需管理员过 CF 验证'
  }
  if (/\b401\b/.test(text) || lower.includes('invalid_session') || lower.includes('unauthorized') || lower.includes('authentication_error')) {
    return '账号登录凭证已失效，需重新登录或更换账号'
  }
  if (/\b402\b/.test(text) || lower.includes('exhausted') || lower.includes('quota') || lower.includes('insufficient')) {
    return `账号配额已耗尽${resetSuffix}`
  }
  if (/\b403\b/.test(text) || lower.includes('forbidden') || lower.includes('disabled')) {
    return '账号权限受限或组织不可用'
  }
  if (/\b(408|502|503|504)\b/.test(text) || lower.includes('timeout') || lower.includes('fetch failed') || lower.includes('overloaded')) {
    return '上游服务连接超时或暂时繁忙，请稍后重试'
  }
  if (text.includes('{') || text.includes('}')) {
    return '账号请求异常，请联系管理员排查'
  }
  return text.length > 96 ? `${text.slice(0, 96)}…` : text
}

function prettyProxyErrorJson(raw: string): string {
  const idx = raw.indexOf('{')
  if (idx < 0) return raw
  try {
    const prefix = raw.slice(0, idx).trim()
    const parsed = JSON.parse(raw.slice(idx))
    const formatted = JSON.stringify(parsed, null, 2)
    return prefix ? `${prefix}\n${formatted}` : formatted
  } catch {
    return raw
  }
}

function authStreamHeaders(): Record<string, string> {
  const h: Record<string, string> = { 'Content-Type': 'application/json' }
  const tok = getConsoleToken()
  if (tok) h['X-Console-Token'] = tok
  const dfp = getDeviceFingerprint()
  if (dfp) h['X-Device-Fingerprint'] = dfp
  return h
}

function errMsg(e: unknown): string {
  if (e instanceof Error) return e.message
  return String(e)
}

export default function ClaudeProxyWorkbench(props: { embedded?: boolean }) {
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()
  const [tab, setTab] = useState<ClaudeTab>('chat')
  const [guideStep, setGuideStep] = useState<ClaudeGuideStep>('service')
  const [simpleStep, setSimpleStep] = useState<ClaudeSimpleStep>('ready')
  const initialGuidedRef = useRef(false)
  const simpleInitRef = useRef(false)
  const userPickedTabRef = useRef(false)
  const heroRef = useRef<HTMLDivElement | null>(null)
  const [status, setStatus] = useState<ClaudeStatus | null>(null)
  const [portInput, setPortInput] = useState('8787')
  const [busySvc, setBusySvc] = useState(false)
  const [showLogs, setShowLogs] = useState(false)
  const [err, setErr] = useState<unknown>(null)
  const [toast, setToast] = useState('')

  // Models & Chat playground
  const [models, setModels] = useState<string[]>([
    'claude-sonnet-4-5',
    'claude-opus-4-5',
    'claude-haiku-4-5',
  ])
  const [protocol, setProtocol] = useState<ProtocolMode>('chat')
  const [selectedModel, setSelectedModel] = useState('claude-sonnet-4-5')
  const [systemPrompt, setSystemPrompt] = useState('')
  const [streamOn, setStreamOn] = useState(true)
  const [webSearchOn, setWebSearchOn] = useState(true)
  const [temperature, setTemperature] = useState('0.6')
  const [maxTokens, setMaxTokens] = useState('2048')
  const [promptInput, setPromptInput] = useState('')
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [sending, setSending] = useState(false)
  const [tokenCountRes, setTokenCountRes] = useState('')
  const abortRef = useRef<AbortController | null>(null)

  // Tools Search / Fetch
  const [searchQuery, setSearchQuery] = useState('')
  const [searchOut, setSearchOut] = useState('')
  const [fetchUrl, setFetchUrl] = useState('')
  const [fetchOut, setFetchOut] = useState('')
  const [busyTool, setBusyTool] = useState(false)

  // Accounts & Pool
  const [acctData, setAcctData] = useState<Record<string, unknown> | null>(null)
  const [kycMap, setKycMap] = useState<Record<string, unknown>>({})
  const [poolCfg, setPoolCfg] = useState<Record<string, unknown>>({})
  const [loadingAccts, setLoadingAccts] = useState(false)
  const [acctActionMsg, setAcctActionMsg] = useState('')
  const [showAddAcct, setShowAddAcct] = useState(false)
  const [newAcctLabel, setNewAcctLabel] = useState('')
  const [newAcctSk, setNewAcctSk] = useState('')
  const [newAcctOrg, setNewAcctOrg] = useState('')
  const [newAcctCookie, setNewAcctCookie] = useState('')
  const [showBatchImport, setShowBatchImport] = useState(false)
  const [batchText, setBatchText] = useState('')
  const [batchConflict, setBatchConflict] = useState<'update' | 'skip'>('update')
  const [showLookup, setShowLookup] = useState(false)
  const [lookupSk, setLookupSk] = useState('')
  const [lookupOut, setLookupOut] = useState('')
  const [editAcct, setEditAcct] = useState<AccountRow | null>(null)
  const [editLabel, setEditLabel] = useState('')
  const [editOrg, setEditOrg] = useState('')
  const [editCookie, setEditCookie] = useState('')
  const [editUa, setEditUa] = useState('')

  // Pool form state
  const [pStrategy, setPStrategy] = useState('round-robin')
  const [pConcurrency, setPConcurrency] = useState('2')
  const [pMinQuota, setPMinQuota] = useState('0.05')
  const [pMaxFailover, setPMaxFailover] = useState('3')
  const [pWaitMs, setPWaitMs] = useState('15000')
  const [pAffinity, setPAffinity] = useState(true)
  const [pPruneCtx, setPPruneCtx] = useState(false)
  const [pEffort, setPEffort] = useState('')
  const [pPrice, setPPrice] = useState('0')
  const [pProxyMode, setPProxyMode] = useState('auto')
  const [pProxyUrl, setPProxyUrl] = useState('')
  const [pBlacklist, setPBlacklist] = useState('')

  // Keys
  const [keysList, setKeysList] = useState<KeyRow[]>([])
  const [keysLoaded, setKeysLoaded] = useState(false)
  const [loadingKeys, setLoadingKeys] = useState(false)
  const [newKeyName, setNewKeyName] = useState('')
  const [newKeyRole, setNewKeyRole] = useState<'inference' | 'admin'>('inference')
  const [newKeyRpm, setNewKeyRpm] = useState('0')
  const [newKeyTpm, setNewKeyTpm] = useState('0')
  const [newKeyLimitTok, setNewKeyLimitTok] = useState('0')
  const [newKeyLimitReq, setNewKeyLimitReq] = useState('0')
  const [newKeyModels, setNewKeyModels] = useState('')
  const [newKeyHosted, setNewKeyHosted] = useState(true)
  const [newKeyWebFetch, setNewKeyWebFetch] = useState(true)
  const [createdSecret, setCreatedSecret] = useState('')

  // Usage & Operations
  const [usageRange, setUsageRange] = useState<'today' | '7d' | '30d' | 'all'>('today')
  const [usageSummary, setUsageSummary] = useState<Record<string, unknown> | null>(null)
  const [usageLogs, setUsageLogs] = useState<Record<string, unknown>[]>([])
  const [opLogs, setOpLogs] = useState<Record<string, unknown>[]>([])
  const [loadingUsage, setLoadingUsage] = useState(false)

  // Admin-only: CF Verify + GitHub Hot-Update + Local Import
  const [selectedCfIds, setSelectedCfIds] = useState<string[]>([])
  const [activeFlowId, setActiveFlowId] = useState('')
  const [flowState, setFlowState] = useState<Record<string, unknown> | null>(null)
  const [versionInfo, setVersionInfo] = useState<Record<string, unknown> | null>(null)
  const [busyUpdate, setBusyUpdate] = useState(false)
  const [showImportModal, setShowImportModal] = useState(false)
  const [importDir, setImportDir] = useState('')
  const [busyImport, setBusyImport] = useState(false)

  const notify = useCallback((msg: string) => {
    setToast(msg)
    window.setTimeout(() => setToast((cur) => (cur === msg ? '' : cur)), 4500)
  }, [])

  const loadStatus = useCallback(async () => {
    try {
      const res = await api.get<ClaudeStatus>('/api/ai_proxies/claude/status')
      setStatus(res)
      if (res.port) setPortInput(String(res.port))
    } catch (e) {
      setErr(e)
    }
  }, [])

  const loadModels = useCallback(async () => {
    try {
      const res = await api.get<{ data?: { id: string }[] }>('/api/ai_proxies/claude/v1/models')
      const ids = (res.data || []).map((m) => m.id).filter(Boolean)
      if (ids.length) {
        setModels(ids)
        setSelectedModel((cur) => (ids.includes(cur) ? cur : ids[0]))
      }
    } catch {
      /* 未启动时保留默认模型列表 */
    }
  }, [])

  const loadAccountsAndPool = useCallback(async () => {
    setLoadingAccts(true)
    try {
      const [a, p] = await Promise.all([
        api.get<Record<string, unknown>>('/api/ai_proxies/claude/v1/accounts'),
        api.get<Record<string, unknown>>('/api/ai_proxies/claude/v1/pool'),
      ])
      setAcctData(a)
      setPoolCfg(p)
      if (p.strategy) setPStrategy(String(p.strategy))
      if (p.per_account_concurrency != null) setPConcurrency(String(p.per_account_concurrency))
      if (p.min_quota_remaining != null) setPMinQuota(String(p.min_quota_remaining))
      if (p.max_failover != null) setPMaxFailover(String(p.max_failover))
      if (p.wait_timeout_ms != null) setPWaitMs(String(p.wait_timeout_ms))
      setPAffinity(p.session_affinity !== false)
      setPPruneCtx(Boolean(p.prune_context))
      setPEffort(String(p.default_effort || ''))
      if (p.pricePerMillionTokens != null) setPPrice(String(p.pricePerMillionTokens))
      const up = (p.upstreamProxy || {}) as Record<string, unknown>
      setPProxyMode(String(up.mode || 'auto'))
      setPProxyUrl(String(up.url || ''))
      if (Array.isArray(p.domain_blacklist)) {
        setPBlacklist((p.domain_blacklist as string[]).join('\n'))
      }
      const batch = a.cf_batch as { flowId?: string } | null | undefined
      if (isAdmin && batch?.flowId && !activeFlowId) setActiveFlowId(batch.flowId)
    } catch (e) {
      setErr(e)
    } finally {
      setLoadingAccts(false)
    }
  }, [isAdmin, activeFlowId])

  const loadKeys = useCallback(async () => {
    setLoadingKeys(true)
    try {
      const res = await api.get<{ keys?: KeyRow[] }>('/api/ai_proxies/claude/v1/keys')
      setKeysList(res.keys || [])
      setKeysLoaded(true)
    } catch (e) {
      setErr(e)
    } finally {
      setLoadingKeys(false)
    }
  }, [])

  const loadUsage = useCallback(async () => {
    setLoadingUsage(true)
    try {
      const [u, logs, ops] = await Promise.all([
        api.get<Record<string, unknown>>('/api/ai_proxies/claude/v1/usage', { range: usageRange }),
        api.get<{ logs?: Record<string, unknown>[]; items?: Record<string, unknown>[] }>(
          '/api/ai_proxies/claude/v1/usage/logs',
          { limit: 80 },
        ),
        api.get<{ items?: Record<string, unknown>[]; logs?: Record<string, unknown>[] }>(
          '/api/ai_proxies/claude/v1/operations',
          { limit: 80 },
        ),
      ])
      setUsageSummary(u)
      setUsageLogs(logs.logs || logs.items || [])
      setOpLogs(ops.items || ops.logs || [])
    } catch (e) {
      setErr(e)
    } finally {
      setLoadingUsage(false)
    }
  }, [usageRange])

  const loadVersion = useCallback(async () => {
    if (!isAdmin) return
    try {
      const v = await api.get<Record<string, unknown>>('/api/ai_proxies/claude/admin/version')
      setVersionInfo(v)
    } catch (e) {
      setErr(e)
    }
  }, [isAdmin])

  useEffect(() => {
    void loadStatus()
  }, [loadStatus])

  useEffect(() => {
    if (!showDetails || !status?.running) return
    if (tab === 'chat') void loadModels()
    if (tab === 'accounts') void loadAccountsAndPool()
    if (tab === 'keys') void loadKeys()
    if (tab === 'usage') void loadUsage()
    if (tab === 'admin_ops' && isAdmin) {
      void loadAccountsAndPool()
      void loadVersion()
    }
  }, [showDetails, tab, status?.running, isAdmin, loadModels, loadAccountsAndPool, loadKeys, loadUsage, loadVersion])

  useEffect(() => {
    if (showDetails || !status?.running) return
    if (simpleStep === 'ready') void loadAccountsAndPool()
    if (simpleStep === 'chat') void loadModels()
    if (simpleStep === 'connect') void loadKeys()
  }, [showDetails, simpleStep, status?.running, loadAccountsAndPool, loadModels, loadKeys])

  // Poll CF verify flow when active (admin only)
  useEffect(() => {
    if (!isAdmin || !activeFlowId) return
    let stopped = false
    const poll = async () => {
      try {
        const s = await api.get<Record<string, unknown>>(
          `/api/ai_proxies/claude/admin/cfverify/${encodeURIComponent(activeFlowId)}/state`,
        )
        if (!stopped) {
          setFlowState(s)
          const st = String(s.status || '')
          if (st && !['running', 'pending', 'waiting', 'in_progress'].includes(st)) {
            window.clearInterval(iv)
            void loadAccountsAndPool()
          }
        }
      } catch {
        if (!stopped) window.clearInterval(iv)
      }
    }
    void poll()
    const iv = window.setInterval(poll, 2000)
    return () => {
      stopped = true
      window.clearInterval(iv)
    }
  }, [isAdmin, activeFlowId, loadAccountsAndPool])

  // Non-admin safety: never stay on admin_ops
  useEffect(() => {
    if (!isAdmin && tab === 'admin_ops') setTab('chat')
  }, [isAdmin, tab])

  // 首次状态回填后执行一次性引导高亮：直观标出下一个待完成环节，不劫持用户后续手动切换
  useEffect(() => {
    if (!status || initialGuidedRef.current || userPickedTabRef.current) return
    initialGuidedRef.current = true
    if (!status.running) {
      setGuideStep('service')
    } else if ((status.accounts_count ?? 0) === 0) {
      setGuideStep('accounts')
    } else if ((status.keys_count ?? 0) === 0) {
      setGuideStep('keys')
    } else {
      setGuideStep('chat')
    }
  }, [status])

  useEffect(() => {
    if (!status || simpleInitRef.current) return
    simpleInitRef.current = true
    if (!status.running || (status.accounts_count ?? 0) === 0) {
      setSimpleStep('ready')
    } else {
      setSimpleStep('chat')
    }
  }, [status])

  const controlService = async (act: 'start' | 'stop' | 'restart') => {
    if ((act === 'stop' || act === 'restart') && !isAdmin) return
    setBusySvc(true)
    setErr(null)
    try {
      const payload = act === 'stop' ? {} : isAdmin ? { port: Number(portInput) || 8787 } : {}
      const res = await api.post<ClaudeStatus>(`/api/ai_proxies/claude/${act}`, payload, undefined, 30000)
      setStatus(res)
      notify(
        act === 'stop'
          ? 'Claude 反代服务已停止'
          : showDetails
            ? `Claude 反代服务已就绪 (127.0.0.1:${res.port})`
            : 'Claude 服务已就绪，可以开始对话了',
      )
      if (act !== 'stop') void loadModels()
    } catch (e) {
      setErr(e)
    } finally {
      setBusySvc(false)
    }
  }

  const handleSyncLlm = async () => {
    if (!isAdmin) return
    setErr(null)
    try {
      const res = await api.post<{ provider_id: string; added_models?: string[] }>(
        '/api/ai_proxies/claude/admin/sync-llm',
        {},
      )
      notify(`已同步至控制台大模型底座 (${res.provider_id})，新增模型 ${(res.added_models || []).length} 个`)
    } catch (e) {
      setErr(e)
    }
  }

  const handleImportLocal = async () => {
    if (!isAdmin) return
    setBusyImport(true)
    setErr(null)
    try {
      const res = await api.post<{ copied: string[] }>(
        '/api/ai_proxies/claude/admin/import-local',
        { source_dir: importDir.trim() },
      )
      setShowImportModal(false)
      notify(`已迁移本地数据文件：${(res.copied || []).join(', ') || '无匹配文件'}`)
      void loadStatus()
      if (status?.running) void loadAccountsAndPool()
    } catch (e) {
      setErr(e)
    } finally {
      setBusyImport(false)
    }
  }

  // -------------------- Chat Playground --------------------
  const sendChat = async () => {
    const text = promptInput.trim()
    if (!text || sending) return
    setErr(null)
    const nextHistory: ChatMessage[] = [...messages, { role: 'user', content: text }]
    setMessages([...nextHistory, { role: 'assistant', content: '' }])
    setPromptInput('')
    setSending(true)

    const effectiveProtocol: ProtocolMode = showDetails ? protocol : 'chat'
    const effectiveStream = showDetails ? streamOn : true
    const temp = showDetails ? (Number(temperature) || 0.6) : 0.6
    const maxTok = showDetails ? (Number(maxTokens) || 2048) : 2048

    let effectiveSystem = showDetails ? systemPrompt.trim() : ''
    if (webSearchOn) {
      try {
        const sr = await api.post<{ results?: { title?: string; url?: string; snippet?: string; source?: string }[] }>(
          '/api/ai_proxies/claude/v1/tools/search',
          { query: text, count: 5 },
          undefined,
          45000,
        )
        const hits = sr.results || []
        if (hits.length) {
          const ctxBlock = hits
            .map((h, idx) => `[${idx + 1}] ${h.title || ''}\nURL: ${h.url || ''}\n摘要: ${h.snippet || ''}`)
            .join('\n\n')
          effectiveSystem = [
            effectiveSystem,
            '以下是实时联网检索结果（DuckDuckGo 优先，自动兜底），请优先结合这些最新信息回答并在必要时注明来源链接：',
            ctxBlock,
          ]
            .filter(Boolean)
            .join('\n\n')
        }
      } catch {
        /* 搜索失败不阻断正常对话 */
      }
    }

    let endpoint = '/api/ai_proxies/claude/v1/chat/completions'
    let payload: Record<string, unknown>
    if (effectiveProtocol === 'chat') {
      const msgs = [
        ...(effectiveSystem ? [{ role: 'system', content: effectiveSystem }] : []),
        ...nextHistory.map((m) => ({ role: m.role, content: m.content })),
      ]
      payload = { model: selectedModel, messages: msgs, temperature: temp, max_tokens: maxTok, stream: effectiveStream }
    } else if (effectiveProtocol === 'responses') {
      endpoint = '/api/ai_proxies/claude/v1/responses'
      payload = {
        model: selectedModel,
        instructions: effectiveSystem || undefined,
        input: nextHistory.map((m) => ({ role: m.role, content: m.content })),
        temperature: temp,
        max_output_tokens: maxTok,
        stream: effectiveStream,
      }
    } else {
      endpoint = '/api/ai_proxies/claude/v1/messages'
      payload = {
        model: selectedModel,
        system: effectiveSystem || undefined,
        messages: nextHistory.map((m) => ({ role: m.role, content: m.content })),
        temperature: temp,
        max_tokens: maxTok,
        stream: effectiveStream,
      }
    }

    try {
      if (!effectiveStream) {
        const res = await api.post<Record<string, unknown>>(endpoint, payload, undefined, 240000)
        let reply = ''
        let reasoning = ''
        if (effectiveProtocol === 'chat') {
          const ch = ((res.choices as Record<string, unknown>[]) || [])[0]
          const msg = (ch?.message as Record<string, unknown>) || {}
          reply = String(msg.content || '')
          reasoning = String(msg.reasoning_content || '')
        } else if (effectiveProtocol === 'responses') {
          reply = String(res.output_text || '')
          if (!reply && Array.isArray(res.output)) {
            reply = (res.output as Record<string, unknown>[])
              .flatMap((o) => (Array.isArray(o.content) ? o.content : []))
              .map((c) => String((c as Record<string, unknown>).text || ''))
              .join('')
          }
        } else {
          const blocks = (res.content as Record<string, unknown>[]) || []
          reply = blocks
            .filter((b) => b.type === 'text')
            .map((b) => String(b.text || ''))
            .join('')
          reasoning = blocks
            .filter((b) => b.type === 'thinking')
            .map((b) => String(b.thinking || ''))
            .join('')
        }
        setMessages((prev) => {
          const copy = [...prev]
          copy[copy.length - 1] = { role: 'assistant', content: reply || JSON.stringify(res, null, 2), reasoning }
          return copy
        })
      } else {
        const ctl = new AbortController()
        abortRef.current = ctl
        const resp = await fetch(endpoint, {
          method: 'POST',
          headers: authStreamHeaders(),
          body: JSON.stringify(payload),
          signal: ctl.signal,
        })
        if (!resp.ok || !resp.body) {
          throw new Error(`HTTP ${resp.status}: ${await resp.text()}`)
        }
        const reader = resp.body.getReader()
        const dec = new TextDecoder()
        let buf = ''
        let accText = ''
        let accReason = ''

        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          buf += dec.decode(value, { stream: true })
          const lines = buf.split(/\r?\n/)
          buf = lines.pop() || ''
          for (const line of lines) {
            const trimmed = line.trim()
            if (!trimmed.startsWith('data:')) continue
            const raw = trimmed.slice(5).trim()
            if (!raw || raw === '[DONE]') continue
            try {
              const ev = JSON.parse(raw) as Record<string, unknown>
              if (ev.error) {
                const rawEm = String((ev.error as Record<string, unknown>).message || JSON.stringify(ev.error))
                const em = showDetails ? rawEm : (summarizeProxyError(rawEm) || '请求失败，请稍后重试')
                accText += `\n[错误] ${em}`
              }
              // OpenAI chat delta
              const choice = ((ev.choices as Record<string, unknown>[]) || [])[0]
              const delta = choice?.delta as Record<string, unknown> | undefined
              if (delta?.content) accText += String(delta.content)
              if (delta?.reasoning_content) accReason += String(delta.reasoning_content)
              // OpenAI responses delta
              if (ev.type === 'response.output_text.delta' && ev.delta) accText += String(ev.delta)
              if (ev.type === 'response.reasoning_summary_text.delta' && ev.delta) accReason += String(ev.delta)
              // Anthropic messages delta
              if (ev.type === 'content_block_delta') {
                const ad = ev.delta as Record<string, unknown> | undefined
                if (ad?.type === 'text_delta' && ad.text) accText += String(ad.text)
                if (ad?.type === 'thinking_delta' && ad.thinking) accReason += String(ad.thinking)
              }
              setMessages((prev) => {
                const copy = [...prev]
                copy[copy.length - 1] = { role: 'assistant', content: accText, reasoning: accReason }
                return copy
              })
            } catch {
              /* 忽略非 JSON SSE 行 */
            }
          }
        }
      }
    } catch (e) {
      if ((e as { name?: string })?.name !== 'AbortError') {
        setErr(e)
        setMessages((prev) => {
          const copy = [...prev]
          const friendly = showDetails ? errMsg(e) : (summarizeProxyError(errMsg(e)) || '服务暂时不可用，请稍后重试')
          copy[copy.length - 1] = { role: 'assistant', content: `[请求失败] ${friendly}` }
          return copy
        })
      }
    } finally {
      abortRef.current = null
      setSending(false)
    }
  }

  const handleCountTokens = async () => {
    setErr(null)
    try {
      const res = await api.post<Record<string, unknown>>('/api/ai_proxies/claude/v1/messages/count_tokens', {
        model: selectedModel,
        system: systemPrompt.trim() || undefined,
        messages: [
          ...messages.map((m) => ({ role: m.role, content: m.content })),
          ...(promptInput.trim() ? [{ role: 'user', content: promptInput.trim() }] : []),
        ],
      })
      setTokenCountRes(JSON.stringify(res))
    } catch (e) {
      setErr(e)
    }
  }

  const handleSearchTool = async () => {
    if (!searchQuery.trim()) return
    setBusyTool(true)
    setErr(null)
    try {
      const res = await api.post<unknown>('/api/ai_proxies/claude/v1/tools/search', {
        query: searchQuery.trim(),
        limit: 6,
      }, undefined, 60000)
      setSearchOut(JSON.stringify(res, null, 2))
    } catch (e) {
      setErr(e)
    } finally {
      setBusyTool(false)
    }
  }

  const handleFetchTool = async () => {
    if (!fetchUrl.trim()) return
    setBusyTool(true)
    setErr(null)
    try {
      const res = await api.post<unknown>('/api/ai_proxies/claude/v1/tools/fetch', {
        url: fetchUrl.trim(),
      }, undefined, 60000)
      setFetchOut(JSON.stringify(res, null, 2))
    } catch (e) {
      setErr(e)
    } finally {
      setBusyTool(false)
    }
  }

  // -------------------- Accounts Actions --------------------
  const accountsList = useMemo<AccountRow[]>(() => {
    const raw = acctData?.accounts
    return Array.isArray(raw) ? (raw as AccountRow[]) : []
  }, [acctData])

  const handleAddAccount = async () => {
    if (!isAdmin || !newAcctSk.trim()) return
    setErr(null)
    try {
      await api.post('/api/ai_proxies/claude/v1/accounts', {
        label: newAcctLabel.trim() || undefined,
        sessionKey: newAcctSk.trim(),
        org: newAcctOrg.trim() || undefined,
        cookie: newAcctCookie.trim() || undefined,
      }, undefined, 60000)
      setShowAddAcct(false)
      setNewAcctLabel('')
      setNewAcctSk('')
      setNewAcctOrg('')
      setNewAcctCookie('')
      notify('已成功添加 Claude 账号')
      void loadStatus()
      void loadAccountsAndPool()
    } catch (e) {
      setErr(e)
    }
  }

  const handleBatchImport = async () => {
    if (!isAdmin || !batchText.trim()) return
    setErr(null)
    try {
      const res = await api.post<{ imported?: number; updated?: number; skipped?: number; failed?: number }>(
        '/api/ai_proxies/claude/v1/accounts/batch-import',
        { text: batchText, onConflict: batchConflict },
        undefined,
        180000,
      )
      setShowBatchImport(false)
      setBatchText('')
      notify(`批量导入完成：新增 ${res.imported ?? 0}，更新 ${res.updated ?? 0}，跳过 ${res.skipped ?? 0}，失败 ${res.failed ?? 0}`)
      void loadAccountsAndPool()
    } catch (e) {
      setErr(e)
    }
  }

  const handleLookup = async () => {
    if (!isAdmin || !lookupSk.trim()) return
    setErr(null)
    try {
      const res = await api.post<unknown>('/api/ai_proxies/claude/v1/accounts/lookup', { sessionKey: lookupSk.trim() })
      setLookupOut(JSON.stringify(res, null, 2))
    } catch (e) {
      setErr(e)
    }
  }

  const handleCheckKyc = async (fresh: boolean) => {
    setErr(null)
    setAcctActionMsg('正在探测账号 KYC 状态...')
    try {
      const res = await api.get<{ results?: Record<string, unknown>; checked?: number }>(
        '/api/ai_proxies/claude/v1/kyc',
        fresh ? { fresh: '1' } : undefined,
        90000,
      )
      setKycMap(res.results || {})
      setAcctActionMsg(`KYC 查询完成：实时探测 ${res.checked ?? 0} 个`)
    } catch (e) {
      setErr(e)
      setAcctActionMsg('')
    }
  }

  const handleClearCooldowns = async (force: boolean) => {
    if (!isAdmin) return
    setErr(null)
    try {
      const res = await api.post<{ cleared?: number }>(
        '/api/ai_proxies/claude/v1/accounts/clear-cooldowns',
        { clearExhausted: force, force },
      )
      notify(`已清理 ${res.cleared ?? 0} 个账号冷却状态`)
      void loadAccountsAndPool()
    } catch (e) {
      setErr(e)
    }
  }

  const handlePatchAccount = async (id: string, patch: Record<string, unknown>, msg: string) => {
    if (!isAdmin) return
    setErr(null)
    try {
      await api.patch(`/api/ai_proxies/claude/v1/accounts/${encodeURIComponent(id)}`, patch)
      notify(msg)
      void loadAccountsAndPool()
    } catch (e) {
      setErr(e)
    }
  }

  const handleTestAccount = async (id: string, mode: 'model' | 'org') => {
    setErr(null)
    setAcctActionMsg(`正在对账号 ${id} 执行 ${mode === 'model' ? '真实模型测活' : '组织连通探测'}...`)
    try {
      const res = await api.get<{ ok?: boolean; latency_ms?: number; model?: string; reply?: string; plan?: string }>(
        `/api/ai_proxies/claude/v1/accounts/${encodeURIComponent(id)}/test`,
        { mode },
        90000,
      )
      setAcctActionMsg(
        `测试通过 (${res.latency_ms ?? 0}ms) · ${mode === 'model' ? `模型=${res.model} 回复=${res.reply || '-'}` : `计划=${res.plan || 'free'}`}`,
      )
      void loadAccountsAndPool()
    } catch (e) {
      setErr(e)
      setAcctActionMsg('')
    }
  }

  const handleProbeQuota = async (id: string) => {
    setErr(null)
    setAcctActionMsg(`正在探测账号 ${id} 实时额度...`)
    try {
      const res = await api.post<{ quota?: { remaining?: number } }>(
        `/api/ai_proxies/claude/v1/accounts/${encodeURIComponent(id)}/quota`,
        { force: true },
        undefined,
        90000,
      )
      const rem = res.quota?.remaining != null ? `${Math.round(res.quota.remaining * 100)}%` : '已更新'
      setAcctActionMsg(`账号 ${id} 额度探测完成（剩余：${rem}）`)
      void loadAccountsAndPool()
    } catch (e) {
      setErr(e)
      setAcctActionMsg('')
    }
  }

  const handleDeleteAccount = async (id: string) => {
    if (!isAdmin) return
    setErr(null)
    try {
      await api.del(`/api/ai_proxies/claude/v1/accounts/${encodeURIComponent(id)}`)
      notify(`已删除账号 ${id}`)
      void loadAccountsAndPool()
    } catch (e) {
      setErr(e)
    }
  }

  const handleSavePool = async () => {
    if (!isAdmin) return
    setErr(null)
    try {
      const bl = pBlacklist
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean)
      await api.post('/api/ai_proxies/claude/v1/pool', {
        strategy: pStrategy,
        perAccountConcurrency: Number(pConcurrency) || 2,
        minQuotaRemaining: Number(pMinQuota) || 0,
        maxFailover: Number(pMaxFailover) || 3,
        waitTimeoutMs: Number(pWaitMs) || 15000,
        sessionAffinity: pAffinity,
        pruneContext: pPruneCtx,
        defaultEffort: pEffort,
        domainBlacklist: bl,
        pricePerMillionTokens: Number(pPrice) || 0,
        upstreamProxy: {
          mode: pProxyMode,
          url: pProxyUrl.trim(),
        },
      })
      notify('账号池调度与代理配置已保存并热生效')
      void loadAccountsAndPool()
    } catch (e) {
      setErr(e)
    }
  }

  // -------------------- Keys Actions --------------------
  const handleCreateKey = async () => {
    if (!isAdmin) return
    setErr(null)
    try {
      const payload: Record<string, unknown> = {
        name: newKeyName.trim() || '新调用 Key',
        role: isAdmin ? newKeyRole : 'inference',
        rpm: Number(newKeyRpm) || 0,
        tpm: Number(newKeyTpm) || 0,
        models: newKeyModels
          .split(/[,\n]/)
          .map((s) => s.trim())
          .filter(Boolean),
        quota: {
          limitTokens: Number(newKeyLimitTok) || 0,
          limitRequests: Number(newKeyLimitReq) || 0,
        },
        hostedTools: newKeyHosted,
        webFetch: newKeyWebFetch,
      }
      const res = await api.post<{ secret?: string }>('/api/ai_proxies/claude/v1/keys', payload)
      if (res.secret) setCreatedSecret(res.secret)
      setNewKeyName('')
      notify('API Key 创建成功')
      void loadKeys()
    } catch (e) {
      setErr(e)
    }
  }

  const handlePatchKey = async (id: string, patch: Record<string, unknown>) => {
    if (!isAdmin) return
    setErr(null)
    try {
      await api.patch(`/api/ai_proxies/claude/v1/keys/${encodeURIComponent(id)}`, patch)
      void loadKeys()
    } catch (e) {
      setErr(e)
    }
  }

  const handleResetKey = async (id: string) => {
    if (!isAdmin) return
    setErr(null)
    try {
      await api.post(`/api/ai_proxies/claude/v1/keys/${encodeURIComponent(id)}/reset`, {})
      notify('已清零该 Key 用量')
      void loadKeys()
    } catch (e) {
      setErr(e)
    }
  }

  const handleDeleteKey = async (id: string) => {
    if (!isAdmin) return
    setErr(null)
    try {
      await api.del(`/api/ai_proxies/claude/v1/keys/${encodeURIComponent(id)}`)
      notify('已删除 Key')
      void loadKeys()
    } catch (e) {
      setErr(e)
    }
  }

  // -------------------- Admin Actions (CF Verify & Hot Update) --------------------
  const handleSingleCfVerify = async (accountId: string) => {
    if (!isAdmin) return
    setErr(null)
    try {
      const res = await api.post<{ flowId?: string }>(
        `/api/ai_proxies/claude/admin/accounts/${encodeURIComponent(accountId)}/cf-verify`,
        {},
      )
      if (res.flowId) {
        setActiveFlowId(res.flowId)
        setTab('admin_ops')
      }
      notify(`已为账号 ${accountId} 发起本机浏览器过 CF 验证`)
    } catch (e) {
      setErr(e)
    }
  }

  const handleOpenWeb = async (accountId: string) => {
    if (!isAdmin) return
    setErr(null)
    try {
      const res = await api.post<{ message?: string }>(
        `/api/ai_proxies/claude/admin/accounts/${encodeURIComponent(accountId)}/open-web`,
        {},
      )
      notify(res.message || '已在宿主机浏览器打开官方 Claude 网页端')
    } catch (e) {
      setErr(e)
    }
  }

  const handleBatchCfVerify = async () => {
    if (!isAdmin || !selectedCfIds.length) return
    setErr(null)
    try {
      const res = await api.post<{ flowId?: string; total?: number }>(
        '/api/ai_proxies/claude/admin/cfverify/batch',
        { ids: selectedCfIds },
      )
      if (res.flowId) setActiveFlowId(res.flowId)
      notify(`已发起批量过 CF 验证：共 ${res.total ?? selectedCfIds.length} 个账号`)
    } catch (e) {
      setErr(e)
    }
  }

  const handleCancelCf = async () => {
    if (!isAdmin || !activeFlowId) return
    setErr(null)
    try {
      await api.post(`/api/ai_proxies/claude/admin/cfverify/${encodeURIComponent(activeFlowId)}/cancel`, {})
      notify('已请求取消过 CF 流程')
    } catch (e) {
      setErr(e)
    }
  }

  const handleCheckUpdate = async () => {
    if (!isAdmin) return
    setBusyUpdate(true)
    setErr(null)
    try {
      const res = await api.post<Record<string, unknown>>('/api/ai_proxies/claude/admin/version/check', {}, undefined, 60000)
      setVersionInfo(res)
      notify('GitHub 版本检查完成')
    } catch (e) {
      setErr(e)
    } finally {
      setBusyUpdate(false)
    }
  }

  const handleInstallUpdate = async () => {
    if (!isAdmin) return
    setBusyUpdate(true)
    setErr(null)
    try {
      const res = await api.post<Record<string, unknown>>('/api/ai_proxies/claude/admin/version/install', {}, undefined, 180000)
      setVersionInfo(res)
      notify('热更新指令已执行，正在重新探测 Sidecar 状态')
      window.setTimeout(() => void loadStatus(), 3000)
    } catch (e) {
      setErr(e)
    } finally {
      setBusyUpdate(false)
    }
  }

  const accountsCount = acctData ? accountsList.length : (status?.accounts_count ?? 0)
  const keysCount = keysLoaded ? keysList.length : (status?.keys_count ?? 0)

  const handleTabChange = useCallback((nextTab: ClaudeTab) => {
    userPickedTabRef.current = true
    setTab(nextTab)
    if (nextTab === 'accounts') setGuideStep('accounts')
    else if (nextTab === 'keys') setGuideStep('keys')
    else if (nextTab === 'admin_ops') setGuideStep('service')
    else setGuideStep(status?.running ? 'chat' : 'service')
  }, [status?.running])

  const handleGuideStepChange = useCallback((step: ClaudeGuideStep) => {
    userPickedTabRef.current = true
    if (step === 'service') {
      setGuideStep('service')
      if (!status?.running) {
        heroRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
        notify('请点击上方「▶ 启动服务」拉起 Claude 反代网关')
      } else if (accountsCount === 0) {
        setTab('accounts')
        setGuideStep('accounts')
      } else if (isAdmin) {
        setTab('admin_ops')
      } else {
        setTab('accounts')
        setGuideStep('accounts')
      }
      return
    }
    setGuideStep(step)
    setTab(step)
  }, [status?.running, accountsCount, isAdmin, notify])

  const guideSteps = useMemo<WizardStepDef<ClaudeGuideStep>[]>(() => [
    {
      id: 'service',
      title: '启动反代服务',
      desc: status?.running ? `已运行于 127.0.0.1:${status.port}` : '拉起受管 Claude 反代 Sidecar 服务',
      done: Boolean(status?.running),
      badge: status?.running ? '运行中' : '未启动',
    },
    {
      id: 'accounts',
      title: '接入账号池',
      desc: '录入 sessionKey / Cookie 并探测可用额度',
      done: accountsCount > 0,
      lockReason: '请先启动 Claude 反代服务后再配置账号池',
      badge: accountsCount > 0 ? `${accountsCount} 个` : '待接入',
    },
    {
      id: 'keys',
      title: '创建 API Key',
      desc: '分配客户端调用密钥与限流配额',
      done: keysCount > 0,
      lockReason: '请先接入至少 1 个 Claude 账号后再创建 API Key',
      badge: keysCount > 0 ? `${keysCount} 个` : '待创建',
    },
    {
      id: 'chat',
      title: '对话测试与接入底座',
      desc: '在线测试三协议流式输出并同步控制台大模型底座',
      done: messages.length > 0,
      lockReason: '请先完成前序账号与 Key 准备后再进行对话测试',
      badge: messages.length > 0 ? `${messages.length} 条对话` : '待测试',
    },
  ], [status?.running, status?.port, accountsCount, keysCount, messages.length])

  const simpleGuideSteps = useMemo<WizardStepDef<ClaudeSimpleStep>[]>(() => [
    {
      id: 'ready',
      title: '准备服务',
      desc: status?.running
        ? accountsCount > 0
          ? '服务已就绪，可直接开始对话'
          : '服务已运行，等待可用账号'
        : '点击一键启动 Claude 服务',
      done: Boolean(status?.running),
      badge: status?.running ? '已就绪' : '待启动',
    },
    {
      id: 'chat',
      title: '在线对话体验',
      desc: '选择模型并直接输入问题即可体验对话',
      done: messages.length > 0,
      unlocked: Boolean(status?.running),
      lockReason: '请先在第 1 步点击「▶ 启动服务」后再开始对话',
      badge: messages.length > 0 ? `${messages.length} 条消息` : '去对话',
    },
    {
      id: 'connect',
      title: '获取接入密钥',
      desc: '复制接口地址和密钥，接入其他 AI 工具或本平台助手',
      done: keysCount > 0,
      unlocked: Boolean(status?.running),
      lockReason: '请先在第 1 步启动服务后再查看接入密钥',
      badge: keysCount > 0 ? `${keysCount} 个密钥` : '接入使用',
    },
  ], [status?.running, accountsCount, messages.length, keysCount])

  const displayErr = useMemo(
    () => (!showDetails && err ? new Error(summarizeProxyError(errMsg(err)) || '操作未成功，请稍后重试') : err),
    [showDetails, err],
  )

  const simpleAcctIssues = useMemo(() => {
    return accountsList
      .map((a) => {
        const rawErr = a.last_error_raw || a.last_error || a.stats?.lastError || ''
        const summary = a.last_error_summary || summarizeProxyError(rawErr)
        return summary ? { id: a.id, label: a.label || '账号', summary } : null
      })
      .filter((x): x is { id: string; label: string; summary: string } => Boolean(x))
  }, [accountsList])

  const tabsList = useMemo(() => {
    const base: { key: ClaudeTab; label: string; count?: number }[] = [
      { key: 'chat', label: '💬 模型与对话测试' },
      { key: 'accounts', label: '👥 账号池与调度', count: accountsCount },
      { key: 'keys', label: '🔑 API Keys 与接入', count: keysCount },
      { key: 'usage', label: '📊 用量与审计日志' },
      { key: 'history', label: '📜 历史任务与过程' },
    ]
    if (isAdmin) {
      base.push({ key: 'admin_ops', label: '🛠️ 管理员运维 (CF验证与热更新)' })
    }
    return base
  }, [isAdmin, accountsCount, keysCount])

  const simpleBody = (
    <Stack gap={14}>
      {displayErr ? <ErrorBox error={displayErr} onClose={() => setErr(null)} /> : null}
      {toast ? <div className="aip-toast">✅ {toast}</div> : null}

      {/* 极简顶部状态卡 */}
      <div className="aip-hero" ref={heroRef}>
        <div className="aip-hero-top">
          <div className="aip-hero-title">
            <span style={{ fontSize: 22 }}>🧠</span>
            <h2>Claude AI 助手</h2>
            <Badge tone={status?.running ? 'ok' : 'neutral'}>
              {status?.running ? '🟢 服务已就绪' : '⚪ 服务未启动'}
            </Badge>
          </div>
          <div className="aip-hero-actions">
            {!status?.running ? (
              <Button
                kind="primary"
                size="sm"
                busy={busySvc}
                disabled={accountsCount === 0}
                title={accountsCount === 0 ? '未绑定任何账号，请先导入账号或从本机迁移后再启动反代' : undefined}
                onClick={() => void controlService('start')}
              >
                {accountsCount === 0 ? '▶ 启动服务（需先绑号）' : '▶ 启动服务'}
              </Button>
            ) : isAdmin ? (
              <Button size="sm" kind="primary" onClick={() => void handleSyncLlm()}>
                🔗 一键接入我的 AI 助手
              </Button>
            ) : (
              <Button
                size="sm"
                kind="primary"
                onClick={() => setSimpleStep(simpleStep === 'chat' ? 'connect' : 'chat')}
              >
                {simpleStep === 'chat' ? '🔑 获取接入密钥' : '💬 立即开始对话'}
              </Button>
            )}
          </div>
        </div>
      </div>

      {/* 单一清晰的分步导航（无重复标签栏） */}
      <StepWizardBar
        compact
        title="Claude 使用步骤"
        steps={simpleGuideSteps}
        activeId={simpleStep}
        onChange={setSimpleStep}
      />

      {/* 第 1 步：准备服务 */}
      {simpleStep === 'ready' && (
        <Stack gap={14}>
          <SimpleGuideBox
            title="第 1 步：准备服务"
            tip={
              !status?.running
                ? accountsCount === 0
                  ? '当前 Claude 号池尚未绑定账号（零账号禁止启动空反代），请先由管理员导入账号。'
                  : '点击右侧「▶ 启动服务」，等待几秒即可免费体验 Claude 对话，无需任何复杂配置。'
                : accountsCount > 0
                  ? 'Claude 服务已经准备就绪，点击右侧按钮立即进入在线对话。'
                  : '服务已经启动，但当前还没有可用账号；请先补充账号或联系管理员处理后再对话。'
            }
            action={
              !status?.running ? (
                <Button
                  kind="primary"
                  size="sm"
                  busy={busySvc}
                  disabled={accountsCount === 0}
                  title={accountsCount === 0 ? '未绑定账号，禁止启动空反代' : undefined}
                  onClick={() => void controlService('start')}
                >
                  {accountsCount === 0 ? '需先绑定账号' : '▶ 启动服务'}
                </Button>
              ) : (
                <Button kind="primary" size="sm" onClick={() => setSimpleStep('chat')}>
                  💬 进入在线对话 →
                </Button>
              )
            }
          />

          {!status?.running ? (
            <Card title={accountsCount === 0 ? '尚未绑定 Claude 账号' : '服务准备中'}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
                <span className="muted">
                  {accountsCount === 0
                    ? '当前 Claude 号池无可用账号，不启动空反代；请联系管理员在完整视图中导入账号后再启动。'
                    : '点击「▶ 启动服务」即可开始使用 Claude AI 对话与密钥接入；如无法启动，请联系管理员协助检查。'}
                </span>
                <Button
                  kind="primary"
                  busy={busySvc}
                  disabled={accountsCount === 0}
                  title={accountsCount === 0 ? '未绑定账号，禁止启动空反代' : undefined}
                  onClick={() => void controlService('start')}
                >
                  {accountsCount === 0 ? '需先绑定账号' : '▶ 启动服务'}
                </Button>
              </div>
            </Card>
          ) : (
            <>
              <Card
                title="🟢 服务已就绪"
                actions={
                  <Button
                    size="sm"
                    kind="ghost"
                    busy={loadingAccts}
                    onClick={() => {
                      void loadStatus()
                      void loadAccountsAndPool()
                    }}
                  >
                    刷新检查
                  </Button>
                }
              >
                <Stack gap={12}>
                  <div className="simple-kpi-strip">
                    <div className="simple-kpi-items">
                      <span className="simple-kpi-item">
                        服务状态<strong>🟢 正常运行</strong>
                      </span>
                      <span className="simple-kpi-item">
                        可用账号<strong>{accountsCount} 个</strong>
                      </span>
                      <span className="simple-kpi-item">
                        可用密钥<strong>{keysCount} 个</strong>
                      </span>
                    </div>
                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                      <Button size="sm" kind="primary" onClick={() => setSimpleStep('chat')}>
                        💬 开始在线对话
                      </Button>
                      <Button size="sm" kind="ghost" onClick={() => setSimpleStep('connect')}>
                        🔑 获取接入密钥
                      </Button>
                    </div>
                  </div>
                  {simpleAcctIssues.length > 0 && (
                    <Stack gap={6}>
                      <div className="muted" style={{ fontSize: 12 }}>部分账号当前提示：</div>
                      {simpleAcctIssues.slice(0, 3).map((item) => (
                        <div key={item.id} style={{ fontSize: 12.5, color: '#ef4444' }}>
                          ⚠️ {item.label}：{item.summary}
                        </div>
                      ))}
                    </Stack>
                  )}
                </Stack>
              </Card>

              {accountsCount === 0 && (
                <Card
                  title="绑定我的 Claude 账号"
                  subtitle={
                    isAdmin
                      ? '粘贴你的 Claude sessionKey 即可快速添加到服务中'
                      : '当前暂无可用账号，请联系管理员在后台补充 Claude 账号后刷新页面'
                  }
                >
                  {isAdmin ? (
                    <Stack gap={10}>
                      <div className="aip-grid-2">
                        <Field label="账号备注名（可选）">
                          <Input value={newAcctLabel} onChange={setNewAcctLabel} placeholder="如：我的 Claude 账号" />
                        </Field>
                        <Field label="sessionKey（必填）">
                          <Input value={newAcctSk} onChange={setNewAcctSk} placeholder="sk-ant-sid01-..." />
                        </Field>
                      </div>
                      <div>
                        <Button
                          kind="primary"
                          size="sm"
                          disabled={!newAcctSk.trim()}
                          onClick={() => void handleAddAccount()}
                        >
                          确认绑定账号
                        </Button>
                      </div>
                    </Stack>
                  ) : (
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                      <span className="muted">管理员完成账号配置后，您无需任何额外设置即可直接对话。</span>
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() => {
                          void loadStatus()
                          void loadAccountsAndPool()
                        }}
                      >
                        重新检查
                      </Button>
                    </div>
                  )}
                </Card>
              )}
            </>
          )}
        </Stack>
      )}

      {/* 第 2 步：在线对话体验 */}
      {simpleStep === 'chat' && (
        <Stack gap={14}>
          <SimpleGuideBox
            title="第 2 步：在线对话体验"
            tip="选择你想使用的 Claude 模型，在下方输入框提问即可；需要实时资料时可以打开「联网搜索」。"
            action={
              <Button size="sm" kind="ghost" onClick={() => setSimpleStep('connect')}>
                下一步：获取接入密钥 →
              </Button>
            }
          />

          <Card title="💬 与 Claude 对话">
            <Stack gap={12}>
              <div style={{ display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
                <div style={{ minWidth: 220, flex: '0 1 280px' }}>
                  <Field label="选择模型">
                    <Select
                      value={selectedModel}
                      onChange={setSelectedModel}
                      options={models.map((m) => ({ value: m, label: m }))}
                    />
                  </Field>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap' }}>
                  <Toggle checked={webSearchOn} onChange={setWebSearchOn} label="🌐 联网搜索" />
                  {messages.length > 0 && (
                    <Button size="sm" kind="ghost" onClick={() => setMessages([])}>
                      清空对话
                    </Button>
                  )}
                </div>
              </div>

              <div className="aip-chat-box">
                {!messages.length ? (
                  <Empty label="开始你的第一次对话" hint="在下方输入任何问题，点击「发送」即可与 Claude 交流" />
                ) : (
                  messages.map((m, i) => (
                    <div key={i} className={`aip-msg ${m.role === 'user' ? 'aip-msg-user' : 'aip-msg-assistant'}`}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 4 }}>
                        {m.role === 'user' ? '🧑 你' : `🧠 ${selectedModel}`}
                      </div>
                      {m.reasoning ? (
                        <div className="aip-msg-reasoning">
                          <strong>思考过程：</strong>
                          {m.reasoning}
                        </div>
                      ) : null}
                      <div>{m.content || (sending && i === messages.length - 1 ? '思考中...' : '')}</div>
                    </div>
                  ))
                )}
              </div>

              <div style={{ display: 'flex', gap: 8 }}>
                <Textarea
                  value={promptInput}
                  onChange={setPromptInput}
                  rows={3}
                  placeholder="输入你想问 Claude 的问题..."
                  style={{ flex: 1 }}
                />
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <Button kind="primary" busy={sending} onClick={() => void sendChat()}>
                    发送
                  </Button>
                  {sending && (
                    <Button kind="danger" size="sm" onClick={() => abortRef.current?.abort()}>
                      中止
                    </Button>
                  )}
                </div>
              </div>
            </Stack>
          </Card>
        </Stack>
      )}

      {/* 第 3 步：获取接入密钥 */}
      {simpleStep === 'connect' && (
        <Stack gap={14}>
          <SimpleGuideBox
            title="第 3 步：获取接入密钥"
            tip="复制下方的接口地址与密钥，粘贴到 Cherry Studio、ChatBox、Cursor 等常用 AI 工具即可随时使用。"
            action={
              isAdmin ? (
                <Button size="sm" kind="primary" onClick={() => void handleSyncLlm()}>
                  🔗 接入本平台 AI 助手
                </Button>
              ) : (
                <Button size="sm" kind="ghost" onClick={() => setSimpleStep('chat')}>
                  ← 返回在线对话
                </Button>
              )
            }
          />

          <Card title="🔗 接口地址">
            <Stack gap={10}>
              <div className="aip-endpoints">
                <span className="aip-endpoint-chip">
                  通用接口地址 (OpenAI)：{status?.openai_base_url || `http://127.0.0.1:${portInput}/v1`}
                  <CopyButton text={status?.openai_base_url || `http://127.0.0.1:${portInput}/v1`} label="复制地址" />
                </span>
                <span className="aip-endpoint-chip">
                  Claude 原生地址：{status?.anthropic_base_url || `http://127.0.0.1:${portInput}`}
                  <CopyButton text={status?.anthropic_base_url || `http://127.0.0.1:${portInput}`} label="复制地址" />
                </span>
              </div>
              {isAdmin && (
                <div>
                  <Button size="sm" kind="primary" onClick={() => void handleSyncLlm()}>
                    🔗 一键接入本平台 AI 助手
                  </Button>
                </div>
              )}
            </Stack>
          </Card>

          {isAdmin && createdSecret && (
            <div className="aip-admin-banner">
              <div>
                <strong>🔑 新生成的密钥（请立即复制保存）：</strong>
                <code style={{ marginLeft: 8 }}>{createdSecret}</code>
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <CopyButton text={createdSecret} label="复制密钥" />
                <Button size="sm" kind="ghost" onClick={() => setCreatedSecret('')}>关闭</Button>
              </div>
            </div>
          )}

          <Card
            title="🔑 可用 API 密钥"
            actions={
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                {isAdmin && (
                  <Button size="sm" kind="primary" onClick={() => void handleCreateKey()}>
                    + 一键生成密钥
                  </Button>
                )}
                <Button size="sm" kind="ghost" busy={loadingKeys} onClick={() => void loadKeys()}>
                  刷新
                </Button>
              </div>
            }
          >
            {!keysList.length ? (
              <Empty
                label="暂无可用密钥"
                hint={isAdmin ? '点击右上角「+ 一键生成密钥」即可快速创建' : '请联系管理员为您分配一个调用密钥'}
              />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>名称</th>
                      <th>密钥</th>
                      <th>状态</th>
                      <th>复制</th>
                    </tr>
                  </thead>
                  <tbody>
                    {keysList.map((k) => {
                      const copyVal = k.key || ''
                      return (
                        <tr key={k.id}>
                          <td style={{ fontWeight: 600 }}>{k.name || '默认密钥'}</td>
                          <td><code>{k.key_masked || k.masked || k.key || k.id}</code></td>
                          <td>
                            <Badge tone={k.enabled === false ? 'neutral' : 'ok'}>
                              {k.enabled === false ? '已停用' : '可用'}
                            </Badge>
                          </td>
                          <td>
                            {copyVal ? (
                              <CopyButton text={copyVal} label="复制密钥" />
                            ) : (
                              <span className="muted" style={{ fontSize: 12 }}>仅创建时可复制明文</span>
                            )}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </Stack>
      )}
    </Stack>
  )

  const body = !showDetails ? simpleBody : (
    <Stack gap={14}>
      {err ? <ErrorBox error={err} onClose={() => setErr(null)} /> : null}
      {toast ? <div className="aip-toast">✅ {toast}</div> : null}

      {/* 服务控制与端点总览 */}
      <div className="aip-hero" ref={heroRef}>
        <div className="aip-hero-top">
          <div className="aip-hero-title">
            <span style={{ fontSize: 22 }}>🧠</span>
            <h2>Claude 反代网关工作台</h2>
            <Badge tone={status?.running ? 'ok' : 'warn'}>
              {status?.running ? `运行中 · PID ${status.pid}` : '未启动'}
            </Badge>
            {isAdmin ? <Badge tone="info">管理员全权视图</Badge> : <Badge tone="neutral">反代用户视图</Badge>}
          </div>
          <div className="aip-hero-actions">
            {isAdmin && (
              <Input
                value={portInput}
                onChange={setPortInput}
                placeholder="端口 8787"
                style={{ width: 92 }}
              />
            )}
            {!status?.running ? (
              <Button
                kind="primary"
                size="sm"
                busy={busySvc}
                disabled={accountsCount === 0}
                title={accountsCount === 0 ? '未绑定任何账号，请先导入账号或从本机迁移后再启动反代' : undefined}
                onClick={() => void controlService('start')}
              >
                {accountsCount === 0 ? '▶ 启动服务（需先绑号）' : '▶ 启动服务'}
              </Button>
            ) : isAdmin ? (
              <>
                <Button size="sm" busy={busySvc} onClick={() => void controlService('restart')}>
                  🔄 重启
                </Button>
                <Button kind="danger" size="sm" busy={busySvc} onClick={() => void controlService('stop')}>
                  ⏹ 停止
                </Button>
              </>
            ) : null}
            <Button size="sm" kind="ghost" onClick={() => void loadStatus()}>
              刷新状态
            </Button>
            <Button size="sm" kind="ghost" onClick={() => setShowLogs((v) => !v)}>
              {showLogs ? '隐藏日志' : '运行日志'}
            </Button>
            {isAdmin && (
              <>
                <Button size="sm" kind="primary" onClick={() => void handleSyncLlm()}>
                  🔗 接入大模型底座
                </Button>
                <Button size="sm" onClick={() => setShowImportModal(true)}>
                  📂 从本机目录迁移
                </Button>
              </>
            )}
          </div>
        </div>
        <div className="aip-endpoints">
          <span className="aip-endpoint-chip">
            OpenAI Base: {status?.openai_base_url || `http://127.0.0.1:${portInput}/v1`}
            <CopyButton text={status?.openai_base_url || `http://127.0.0.1:${portInput}/v1`} label="复制" />
          </span>
          <span className="aip-endpoint-chip">
            Anthropic Base: {status?.anthropic_base_url || `http://127.0.0.1:${portInput}`}
            <CopyButton text={status?.anthropic_base_url || `http://127.0.0.1:${portInput}`} label="复制" />
          </span>
          <span className="muted">数据目录：{status?.data_dir || 'console/data/plugins/claude.free.proxy'}</span>
        </div>
        {showLogs && (
          <div className="aip-terminal">
            {(status?.logs_tail || []).length
              ? (status?.logs_tail || []).join('\n')
              : '（暂无子进程输出日志）'}
          </div>
        )}
      </div>

      {/* 紧凑型上手引导向导条（直接映射到下方真实工作台标签页） */}
      <StepWizardBar
        compact
        title="Claude 反代上手向导"
        steps={guideSteps}
        activeId={guideStep}
        onChange={handleGuideStepChange}
      />

      {/* 独立多标签页 */}
      <Tabs tabs={tabsList} active={tab} onChange={(k) => handleTabChange(k as ClaudeTab)} />

      {!status?.running && (
        <Card title={accountsCount === 0 ? '未绑定账号 · 禁止启动空反代' : '服务尚未启动'}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
            <span className="muted">
              {accountsCount === 0
                ? '当前 Claude 号池尚未绑定任何账号，启动空反代无意义。请先在「账号池与调度」导入账号或点上方「📂 从本机目录迁移」。'
                : '点击右侧「▶ 立即启动 Claude 反代」拉起受管 Claude Node Sidecar 后，即可使用模型测试、账号池调度与用量看板。'}
            </span>
            {accountsCount === 0 ? (
              <Button kind="primary" onClick={() => handleTabChange('accounts')}>
                + 去导入 Claude 账号
              </Button>
            ) : (
              <Button kind="primary" busy={busySvc} onClick={() => void controlService('start')}>
                ▶ 立即启动 Claude 反代
              </Button>
            )}
          </div>
        </Card>
      )}

      {/* ==================== TAB 1: 模型与对话测试 ==================== */}
      {tab === 'chat' && (
        <Stack gap={14}>
          <Card
            title="三协议在线对话测试台"
            subtitle="同时支持 OpenAI Chat Completions、OpenAI Responses API 与 Anthropic Messages API 及流式 SSE 输出"
          >
            <Stack gap={12}>
              <div className="aip-grid-3">
                <Field label="接口协议">
                  <Select<ProtocolMode>
                    value={protocol}
                    onChange={setProtocol}
                    options={[
                      { value: 'chat', label: 'OpenAI Chat (/v1/chat/completions)' },
                      { value: 'responses', label: 'OpenAI Responses (/v1/responses)' },
                      { value: 'messages', label: 'Anthropic Messages (/v1/messages)' },
                    ]}
                  />
                </Field>
                <Field label="目标模型">
                  <Select
                    value={selectedModel}
                    onChange={setSelectedModel}
                    options={models.map((m) => ({ value: m, label: m }))}
                  />
                </Field>
                <Field label="温度 / 最大 Token">
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Input value={temperature} onChange={setTemperature} placeholder="0.6" />
                    <Input value={maxTokens} onChange={setMaxTokens} placeholder="2048" />
                  </div>
                </Field>
              </div>
              <Field label="System Prompt（可选）">
                <Input value={systemPrompt} onChange={setSystemPrompt} placeholder="设定角色或回答风格..." />
              </Field>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'center' }}>
                  <Toggle checked={streamOn} onChange={setStreamOn} label="启用 SSE 流式输出" />
                  <Toggle checked={webSearchOn} onChange={setWebSearchOn} label="🦆 开启 DuckDuckGo 联网搜索" />
                </div>
                <div style={{ display: 'flex', gap: 8 }}>
                  <Button size="sm" onClick={() => void loadModels()}>刷新模型列表</Button>
                  <Button size="sm" onClick={() => void handleCountTokens()}>计算 Token (count_tokens)</Button>
                  <Button size="sm" kind="ghost" onClick={() => { setMessages([]); setTokenCountRes('') }}>清空对话</Button>
                </div>
              </div>
              {tokenCountRes && <div className="aip-code">Token 统计结果: {tokenCountRes}</div>}

              <div className="aip-chat-box">
                {!messages.length ? (
                  <Empty label="暂无对话记录" hint="在下方输入问题，立即验证 Claude 反代链路与流式回复" />
                ) : (
                  messages.map((m, i) => (
                    <div key={i} className={`aip-msg ${m.role === 'user' ? 'aip-msg-user' : 'aip-msg-assistant'}`}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 4 }}>
                        {m.role === 'user' ? '🧑 你' : `🤖 ${selectedModel}`}
                      </div>
                      {m.reasoning ? (
                        <div className="aip-msg-reasoning">
                          <strong>思考过程：</strong>
                          {m.reasoning}
                        </div>
                      ) : null}
                      <div>{m.content || (sending && i === messages.length - 1 ? '思考中...' : '')}</div>
                    </div>
                  ))
                )}
              </div>

              <div style={{ display: 'flex', gap: 8 }}>
                <Textarea
                  value={promptInput}
                  onChange={setPromptInput}
                  rows={3}
                  placeholder="输入测试消息..."
                  style={{ flex: 1 }}
                />
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <Button kind="primary" busy={sending} onClick={() => void sendChat()}>
                    发送
                  </Button>
                  {sending && (
                    <Button kind="danger" size="sm" onClick={() => abortRef.current?.abort()}>
                      中止
                    </Button>
                  )}
                </div>
              </div>
            </Stack>
          </Card>

          <Card title="代理内置外部工具测试 (Search / Fetch)" subtitle="内置 DuckDuckGo 检索与公网网页抓取（抓取接口已强制开启 SSRF 内网地址阻断）">
            <div className="aip-grid-2">
              <Stack gap={8}>
                <Field label="联网搜索 (/v1/tools/search)">
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Input value={searchQuery} onChange={setSearchQuery} placeholder="输入搜索关键词..." />
                    <Button size="sm" kind="primary" busy={busyTool} onClick={() => void handleSearchTool()}>
                      搜索
                    </Button>
                  </div>
                </Field>
                {searchOut && <div className="aip-terminal">{searchOut}</div>}
              </Stack>
              <Stack gap={8}>
                <Field label="公网网页抓取 (/v1/tools/fetch)">
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Input value={fetchUrl} onChange={setFetchUrl} placeholder="https://example.com" />
                    <Button size="sm" kind="primary" busy={busyTool} onClick={() => void handleFetchTool()}>
                      抓取
                    </Button>
                  </div>
                </Field>
                {fetchOut && <div className="aip-terminal">{fetchOut}</div>}
              </Stack>
            </div>
          </Card>
        </Stack>
      )}

      {/* ==================== TAB 2: 账号池与调度 ==================== */}
      {tab === 'accounts' && (
        <Stack gap={14}>
          <StatRow>
            <StatTile label="总账号数" value={fmtNum(accountsList.length)} />
            <StatTile label="当前立即可用" value={fmtNum(acctData?.eligible_now ?? 0)} />
            <StatTile label="有效账号池" value={fmtNum(acctData?.valid_pool ?? 0)} />
            <StatTile label="当前调度策略" value={String(acctData?.strategy || pStrategy)} />
            <StatTile
              label="上游退避保护"
              value={String(((acctData?.upstream_backoff as Record<string, unknown>)?.state) || 'open')}
            />
          </StatRow>

          <Card
            title="Claude 账号池管理"
            actions={
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                {isAdmin && (
                  <>
                    <Button size="sm" kind="primary" onClick={() => setShowAddAcct(true)}>+ 添加账号</Button>
                    <Button size="sm" onClick={() => setShowBatchImport(true)}>📥 批量导入</Button>
                    <Button size="sm" onClick={() => setShowLookup(true)}>🔍 凭据反查</Button>
                  </>
                )}
                <Button size="sm" onClick={() => void handleCheckKyc(true)}>🛡️ 刷新 KYC</Button>
                {isAdmin && (
                  <>
                    <Button size="sm" onClick={() => void handleClearCooldowns(false)}>♻️ 清冷却</Button>
                    <Button size="sm" kind="danger" onClick={() => void handleClearCooldowns(true)}>强清受限/耗尽</Button>
                  </>
                )}
                <Button size="sm" kind="ghost" busy={loadingAccts} onClick={() => void loadAccountsAndPool()}>刷新</Button>
              </div>
            }
          >
            {acctActionMsg && <div className="aip-toast" style={{ marginBottom: 10 }}>{acctActionMsg}</div>}
            {!accountsList.length ? (
              <Empty
                label="账号池为空"
                hint={isAdmin ? '点击「+ 添加账号」或「📥 批量导入」录入 sessionKey / cookie' : '请联系管理员在后台添加 Claude 反代账号'}
              />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>名称 / ID</th>
                      <th>状态</th>
                      <th>5h / 7d 额度</th>
                      <th>请求 / Tokens</th>
                      <th>KYC</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {accountsList.map((a) => {
                      const u5 = a.quota_5h?.utilization ?? a.quota?.windows?.['5h']?.utilization
                      const u7 = a.quota_7d?.utilization ?? a.quota?.windows?.['7d']?.utilization
                      const kyc = kycMap[a.id] as { ok?: boolean; status?: string; tier?: string } | undefined
                      const inCooldown = Boolean(
                        (a.cooldown_remaining_s && a.cooldown_remaining_s > 0) ||
                        (a.cooldownUntil && a.cooldownUntil > Date.now()),
                      )
                      const rawErr = a.last_error_raw || a.last_error || a.stats?.lastError || ''
                      const errSummary = a.last_error_summary || summarizeProxyError(rawErr)
                      const hasRawJson = Boolean(isAdmin && rawErr && (rawErr !== errSummary || rawErr.includes('{')))
                      return (
                        <tr key={a.id}>
                          <td>
                            <div style={{ fontWeight: 600 }}>{a.label || a.id}</div>
                            <div className="muted" style={{ fontSize: 11 }}>
                              {a.id} {a.org ? `· org:${a.org.slice(0, 8)}...` : ''}
                              {a.has_cf_clearance ? ' · CF✓' : ''}
                            </div>
                            {errSummary && (
                              <div style={{ marginTop: 4, maxWidth: 320 }}>
                                <div style={{ fontSize: 11, color: '#ef4444', lineHeight: 1.45 }}>
                                  ⚠️ {errSummary}
                                </div>
                                {hasRawJson && (
                                  <details style={{ marginTop: 2 }}>
                                    <summary style={{ fontSize: 11, color: 'var(--fg3)', cursor: 'pointer', userSelect: 'none' }}>
                                      查看原始 JSON（仅管理员）
                                    </summary>
                                    <pre
                                      style={{
                                        margin: '4px 0 0',
                                        padding: '6px 8px',
                                        fontSize: 10.5,
                                        lineHeight: 1.4,
                                        maxHeight: 160,
                                        overflow: 'auto',
                                        whiteSpace: 'pre-wrap',
                                        wordBreak: 'break-all',
                                        background: 'var(--bg2)',
                                        border: '1px solid var(--line)',
                                        borderRadius: 6,
                                        color: 'var(--fg2)',
                                      }}
                                    >
                                      {prettyProxyErrorJson(rawErr)}
                                    </pre>
                                  </details>
                                )}
                              </div>
                            )}
                          </td>
                          <td>
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                              <Badge tone={a.enabled === false || a.auto_disabled ? 'neutral' : a.sessionInvalid ? 'bad' : a.exhausted || inCooldown ? 'warn' : 'ok'}>
                                {a.enabled === false ? '已禁用' : a.auto_disabled ? '自动禁用' : a.sessionInvalid ? '会话失效' : a.exhausted ? '额度耗尽' : inCooldown ? `冷却 ${a.cooldown_remaining_s || ''}s` : '就绪'}
                              </Badge>
                              {inCooldown && a.cooldownUntil && (
                                <span className="muted" style={{ fontSize: 11 }}>解封 {fmtTime(a.cooldownUntil)}</span>
                              )}
                            </div>
                          </td>
                          <td>
                            <div>5h: {u5 != null ? `${Math.round(u5 * 100)}%` : '-'}</div>
                            <div>7d: {u7 != null ? `${Math.round(u7 * 100)}%` : '-'}</div>
                          </td>
                          <td>
                            <div>{fmtNum(a.requests_total ?? a.ok ?? a.stats?.ok ?? 0)} 次</div>
                            <div className="muted" style={{ fontSize: 11 }}>{fmtNum(a.tokens_total ?? 0)} tok</div>
                          </td>
                          <td>
                            {kyc ? (
                              <Badge tone={kyc.ok ? 'ok' : 'warn'}>{kyc.tier || kyc.status || (kyc.ok ? '正常' : '异常')}</Badge>
                            ) : (
                              <span className="muted">-</span>
                            )}
                          </td>
                          <td>
                            <div className="aip-row-actions">
                              {isAdmin && (
                                <Button
                                  size="sm"
                                  kind="ghost"
                                  onClick={() => void handlePatchAccount(a.id, { enabled: a.enabled === false }, a.enabled === false ? '已启用账号' : '已禁用账号')}
                                >
                                  {a.enabled === false ? '启用' : '禁用'}
                                </Button>
                              )}
                              <Button size="sm" kind="ghost" onClick={() => void handleTestAccount(a.id, 'model')}>测活</Button>
                              <Button size="sm" kind="ghost" onClick={() => void handleTestAccount(a.id, 'org')}>探测Org</Button>
                              <Button size="sm" kind="ghost" onClick={() => void handleProbeQuota(a.id)}>查额度</Button>
                              {isAdmin && (
                                <>
                                  {inCooldown && (
                                    <Button size="sm" kind="ghost" onClick={() => void handlePatchAccount(a.id, { cooldownUntil: 0 }, '已清冷却')}>清冷却</Button>
                                  )}
                                  <Button
                                    size="sm"
                                    kind="ghost"
                                    onClick={() => {
                                      setEditAcct(a)
                                      setEditLabel(a.label || '')
                                      setEditOrg(a.org || '')
                                      setEditCookie('')
                                      setEditUa('')
                                    }}
                                  >
                                    编辑
                                  </Button>
                                  <Button size="sm" onClick={() => void handleSingleCfVerify(a.id)}>🛡️ 过CF</Button>
                                  <Button size="sm" onClick={() => void handleOpenWeb(a.id)}>🌐 网页端</Button>
                                  <Button size="sm" kind="danger" onClick={() => void handleDeleteAccount(a.id)}>删除</Button>
                                </>
                              )}
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <Card
            title="账号池调度、上下文裁剪与出站代理配置"
            actions={
              isAdmin ? (
                <Button size="sm" kind="primary" onClick={() => void handleSavePool()}>保存配置</Button>
              ) : (
                <Badge tone="neutral">只读视图（仅管理员可修改）</Badge>
              )
            }
          >
            <Stack gap={12}>
              <div className="aip-grid-3">
                <Field label="调度策略">
                  <Select
                    value={pStrategy}
                    onChange={setPStrategy}
                    disabled={!isAdmin}
                    options={[
                      { value: 'round-robin', label: 'round-robin (轮询)' },
                      { value: 'least-used', label: 'least-used (最少使用)' },
                      { value: 'quota-first', label: 'quota-first (剩余额度优先)' },
                      { value: 'sticky', label: 'sticky (会话粘性优先)' },
                    ]}
                  />
                </Field>
                <Field label="单账号并发上限">
                  <Input value={pConcurrency} onChange={setPConcurrency} disabled={!isAdmin} />
                </Field>
                <Field label="最低剩余额度阈值 (0~1)">
                  <Input value={pMinQuota} onChange={setPMinQuota} disabled={!isAdmin} />
                </Field>
                <Field label="最大故障切换次数 (maxFailover)">
                  <Input value={pMaxFailover} onChange={setPMaxFailover} disabled={!isAdmin} />
                </Field>
                <Field label="排队等待超时 (ms)">
                  <Input value={pWaitMs} onChange={setPWaitMs} disabled={!isAdmin} />
                </Field>
                <Field label="默认推理强度 (defaultEffort)">
                  <Input value={pEffort} onChange={setPEffort} disabled={!isAdmin} placeholder="留空 / low / medium / high" />
                </Field>
                <Field label="出站代理模式">
                  <Select
                    value={pProxyMode}
                    onChange={setPProxyMode}
                    disabled={!isAdmin}
                    options={[
                      { value: 'auto', label: 'auto (跟随系统/环境)' },
                      { value: 'direct', label: 'direct (直连)' },
                      { value: 'custom', label: 'custom (自定义代理 URL)' },
                    ]}
                  />
                </Field>
                <Field label="自定义出站代理 URL">
                  <Input value={pProxyUrl} onChange={setPProxyUrl} disabled={!isAdmin} placeholder="http://127.0.0.1:7890" />
                </Field>
                <Field label="每百万 Token 参考单价 (¥)">
                  <Input value={pPrice} onChange={setPPrice} disabled={!isAdmin} />
                </Field>
              </div>
              <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap' }}>
                <Toggle checked={pAffinity} onChange={setPAffinity} disabled={!isAdmin} label="启用会话亲和性 (sessionAffinity)" />
                <Toggle checked={pPruneCtx} onChange={setPPruneCtx} disabled={!isAdmin} label="启用工具结果上下文裁剪 (pruneContext)" />
              </div>
              <Field label="邮箱域名黑名单（每行一个域名）">
                <Textarea value={pBlacklist} onChange={setPBlacklist} disabled={!isAdmin} rows={2} placeholder="example.com" />
              </Field>
              {Boolean(poolCfg.upstream_proxy_effective) && (
                <div className="muted" style={{ fontSize: 12 }}>
                  当前生效出站代理：{JSON.stringify(poolCfg.upstream_proxy_effective)}
                </div>
              )}
            </Stack>
          </Card>
        </Stack>
      )}

      {/* ==================== TAB 3: API Keys 与客户端接入 ==================== */}
      {tab === 'keys' && (
        <Stack gap={14}>
          {isAdmin && createdSecret && (
            <div className="aip-admin-banner">
              <div>
                <strong>🔑 新创建的 API Key 明文（仅此一次展示，请妥善保存）：</strong>
                <code style={{ marginLeft: 8 }}>{createdSecret}</code>
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <CopyButton text={createdSecret} label="复制密钥" />
                <Button size="sm" kind="ghost" onClick={() => setCreatedSecret('')}>关闭</Button>
              </div>
            </div>
          )}

          {isAdmin && (
            <Card title="新建 API Key">
              <Stack gap={10}>
                <div className="aip-grid-3">
                  <Field label="名称">
                    <Input value={newKeyName} onChange={setNewKeyName} placeholder="如：客户端调用 Key" />
                  </Field>
                  <Field label="Key 角色">
                    <Select<'inference' | 'admin'>
                      value={newKeyRole}
                      onChange={setNewKeyRole}
                      options={[
                        { value: 'inference', label: 'inference (仅推理调用)' },
                        { value: 'admin', label: 'admin (完整管理权限)' },
                      ]}
                    />
                  </Field>
                  <Field label="允许模型（逗号分隔，空=全部）">
                    <Input value={newKeyModels} onChange={setNewKeyModels} placeholder="claude-sonnet-4-5,claude-opus-4-5" />
                  </Field>
                  <Field label="RPM 限流 (0=不限)">
                    <Input value={newKeyRpm} onChange={setNewKeyRpm} />
                  </Field>
                  <Field label="TPM 限流 (0=不限)">
                    <Input value={newKeyTpm} onChange={setNewKeyTpm} />
                  </Field>
                  <Field label="总 Token 配额 / 请求配额 (0=不限)">
                    <div style={{ display: 'flex', gap: 6 }}>
                      <Input value={newKeyLimitTok} onChange={setNewKeyLimitTok} placeholder="Tokens" />
                      <Input value={newKeyLimitReq} onChange={setNewKeyLimitReq} placeholder="Requests" />
                    </div>
                  </Field>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
                  <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap' }}>
                    <Toggle checked={newKeyHosted} onChange={setNewKeyHosted} label="允许托管工具 (hostedTools)" />
                    <Toggle checked={newKeyWebFetch} onChange={setNewKeyWebFetch} label="允许联网抓取 (webFetch)" />
                  </div>
                  <Button kind="primary" size="sm" onClick={() => void handleCreateKey()}>+ 创建 Key</Button>
                </div>
              </Stack>
            </Card>
          )}

          <Card
            title="现有 API Key 列表"
            actions={<Button size="sm" kind="ghost" busy={loadingKeys} onClick={() => void loadKeys()}>刷新</Button>}
          >
            {!keysList.length ? (
              <Empty
                label="暂无可见 API Key"
                hint={isAdmin ? '上方表单创建一个调用 Key 后即可接入任意 OpenAI / Anthropic 客户端' : '请联系管理员分配可用的调用 API Key'}
              />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>名称 / 角色</th>
                      <th>脱敏密钥</th>
                      <th>状态</th>
                      <th>工具权限</th>
                      <th>限流 / 已用量</th>
                      {isAdmin && <th>操作</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {keysList.map((k) => (
                      <tr key={k.id}>
                        <td>
                          <div style={{ fontWeight: 600 }}>{k.name || k.id}</div>
                          <Badge tone={k.role === 'admin' ? 'warn' : 'info'}>{k.role || 'inference'}</Badge>
                        </td>
                        <td><code>{k.key_masked || k.masked || k.key || k.id}</code></td>
                        <td>
                          <Badge tone={k.enabled === false ? 'neutral' : 'ok'}>
                            {k.enabled === false ? '已停用' : '启用'}
                          </Badge>
                        </td>
                        <td>
                          {isAdmin ? (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                              <Toggle
                                checked={Boolean(k.hostedTools)}
                                onChange={(v) => void handlePatchKey(k.id, { hostedTools: v })}
                                label="hostedTools"
                              />
                              <Toggle
                                checked={Boolean(k.webFetch)}
                                onChange={(v) => void handlePatchKey(k.id, { webFetch: v })}
                                label="webFetch"
                              />
                            </div>
                          ) : (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                              <Badge tone={k.hostedTools ? 'ok' : 'neutral'}>
                                hostedTools: {k.hostedTools ? '开' : '关'}
                              </Badge>
                              <Badge tone={k.webFetch ? 'ok' : 'neutral'}>
                                webFetch: {k.webFetch ? '开' : '关'}
                              </Badge>
                            </div>
                          )}
                        </td>
                        <td>
                          <div>RPM:{k.rpm || '∞'} / TPM:{k.tpm || '∞'}</div>
                          <div className="muted" style={{ fontSize: 11 }}>
                            已用 {fmtNum(k.quota?.usedRequests ?? 0)} 次 · {fmtNum(k.quota?.usedTokens ?? 0)} tok
                          </div>
                        </td>
                        {isAdmin && (
                          <td>
                            <div className="aip-row-actions">
                              <Button
                                size="sm"
                                kind="ghost"
                                onClick={() => void handlePatchKey(k.id, { enabled: k.enabled === false })}
                              >
                                {k.enabled === false ? '启用' : '停用'}
                              </Button>
                              <Button size="sm" kind="ghost" onClick={() => void handleResetKey(k.id)}>清零用量</Button>
                              <Button size="sm" kind="danger" onClick={() => void handleDeleteKey(k.id)}>删除</Button>
                            </div>
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <Card title="客户端接入代码片段">
            <div className="aip-code">{`# 1) OpenAI 兼容 (Python / NextChat / Cherry Studio / OpenWebUI)
Base URL: ${status?.openai_base_url || `http://127.0.0.1:${portInput}/v1`}
API Key:  <上面创建的 sk-... 密钥>

# 2) Claude Code / Anthropic SDK 原生协议
export ANTHROPIC_BASE_URL="${status?.anthropic_base_url || `http://127.0.0.1:${portInput}`}"
export ANTHROPIC_API_KEY="<上面创建的 sk-... 密钥>"`}</div>
          </Card>
        </Stack>
      )}

      {/* ==================== TAB 4: 用量统计与审计日志 ==================== */}
      {tab === 'usage' && (
        <Stack gap={14}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
            <div style={{ display: 'flex', gap: 6 }}>
              {(['today', '7d', '30d', 'all'] as const).map((r) => (
                <Button key={r} size="sm" kind={usageRange === r ? 'primary' : 'default'} onClick={() => setUsageRange(r)}>
                  {r === 'today' ? '今日' : r === '7d' ? '近 7 天' : r === '30d' ? '近 30 天' : '全量'}
                </Button>
              ))}
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <Button size="sm" busy={loadingUsage} onClick={() => void loadUsage()}>刷新数据</Button>
              {isAdmin && (
                <Button
                  size="sm"
                  kind="danger"
                  onClick={async () => {
                    if (!isAdmin) return
                    try {
                      await api.post('/api/ai_proxies/claude/v1/operations/clear', {})
                      notify('已清空操作审计日志')
                      void loadUsage()
                    } catch (e) {
                      setErr(e)
                    }
                  }}
                >
                  清空操作日志
                </Button>
              )}
            </div>
          </div>

          <StatRow>
            <StatTile
              label="总请求数"
              value={fmtNum(usageSummary?.total_requests ?? (usageSummary?.totals as Record<string, unknown>)?.requests ?? usageSummary?.requests ?? 0)}
              hint={usageSummary?.ok_requests != null ? `成功 ${fmtNum(usageSummary.ok_requests)} 次` : undefined}
            />
            <StatTile
              label="总 Tokens"
              value={fmtNum(usageSummary?.total_tokens ?? (usageSummary?.totals as Record<string, unknown>)?.total_tokens ?? 0)}
            />
            <StatTile
              label="输入 Tokens"
              value={fmtNum(usageSummary?.total_input_tokens ?? (usageSummary?.totals as Record<string, unknown>)?.input_tokens ?? usageSummary?.input_tokens ?? 0)}
            />
            <StatTile
              label="输出 Tokens"
              value={fmtNum(usageSummary?.total_output_tokens ?? (usageSummary?.totals as Record<string, unknown>)?.output_tokens ?? usageSummary?.output_tokens ?? 0)}
            />
            <StatTile
              label="缓存命中 Tokens"
              value={fmtNum(usageSummary?.cached_tokens ?? (usageSummary?.totals as Record<string, unknown>)?.cached_tokens ?? 0)}
              hint={usageSummary?.cache_hit_rate != null ? `命中率 ${Math.round(Number(usageSummary.cache_hit_rate) * 100)}%` : undefined}
            />
          </StatRow>

          <Card title="最近推理请求流水 (/v1/usage/logs)">
            {!usageLogs.length ? (
              <Empty label="暂无推理请求记录" />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>模型</th>
                      <th>账号</th>
                      <th>状态</th>
                      <th>Tokens (入/出/缓存)</th>
                      <th>耗时</th>
                    </tr>
                  </thead>
                  <tbody>
                    {usageLogs.slice(0, 60).map((row, idx) => (
                      <tr key={idx}>
                        <td>{fmtTime(row.ts || row.timestamp || row.at)}</td>
                        <td><code>{String(row.model || '-')}</code></td>
                        <td>{String(row.account_label || row.account_id || '-')}</td>
                        <td><Badge tone={Number(row.status || 200) < 400 ? 'ok' : 'bad'}>{String(row.status || 'ok')}</Badge></td>
                        <td>{fmtNum(row.input_tokens ?? 0)} / {fmtNum(row.output_tokens ?? 0)} / {fmtNum(row.cached_tokens ?? 0)}</td>
                        <td>{fmtNum(row.latency_ms ?? row.duration_ms ?? 0)} ms</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <Card title="操作审计日志 (/v1/operations)">
            {!opLogs.length ? (
              <Empty label="暂无操作日志" />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>分类 / 动作</th>
                      <th>目标</th>
                      <th>状态</th>
                      <th>详情</th>
                    </tr>
                  </thead>
                  <tbody>
                    {opLogs.slice(0, 60).map((op, idx) => (
                      <tr key={idx}>
                        <td>{fmtTime(op.ts || op.at || op.time)}</td>
                        <td>{String(op.category || '-')} · {String(op.action || '-')}</td>
                        <td>{String(op.target || '-')}</td>
                        <td><Badge tone={op.status === 'failed' ? 'bad' : 'ok'}>{String(op.status || 'success')}</Badge></td>
                        <td style={{ maxWidth: 420 }}>{String(op.detail || '')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </Stack>
      )}

      {/* ==================== TAB 5: 管理员运维 (仅 admin 可见) ==================== */}
      {isAdmin && tab === 'admin_ops' && (
        <Stack gap={14}>
          <div className="aip-admin-banner">
            <span>🛡️ <strong>系统管理员专属运维区</strong>：浏览器过 Cloudflare 验证辅助、GitHub 自动检查与热更新、本机旧目录数据迁移及底座同步均已施加后端 403 ADMIN_REQUIRED 双重门禁，普通用户完全不可见且无法调用。</span>
          </div>

          <Card
            title="🛡️ 浏览器过 CF 验证辅助 (Batch / Single CF Verify)"
            subtitle="在运行反代的宿主机拉起浏览器窗口协助完成 Cloudflare Turnstile 校验并自动回写 cf_clearance 与 UA"
          >
            <Stack gap={10}>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
                <Button
                  size="sm"
                  onClick={() => setSelectedCfIds(accountsList.map((a) => a.id))}
                >
                  全选账号 ({accountsList.length})
                </Button>
                <Button
                  size="sm"
                  onClick={() =>
                    setSelectedCfIds(
                      accountsList
                        .filter((a) => (a.cooldown_remaining_s && a.cooldown_remaining_s > 0) || (a.cooldownUntil && a.cooldownUntil > Date.now()) || a.last_error || a.stats?.lastError || !a.has_cf_clearance)
                        .map((a) => a.id),
                    )
                  }
                >
                  仅选冷却/异常账号
                </Button>
                <Button size="sm" kind="ghost" onClick={() => setSelectedCfIds([])}>清空选择</Button>
                <Button
                  size="sm"
                  kind="primary"
                  disabled={!selectedCfIds.length}
                  onClick={() => void handleBatchCfVerify()}
                >
                  🚀 发起批量过 CF ({selectedCfIds.length})
                </Button>
                {activeFlowId && (
                  <Button size="sm" kind="danger" onClick={() => void handleCancelCf()}>
                    取消当前流程
                  </Button>
                )}
              </div>

              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                {accountsList.map((a) => {
                  const checked = selectedCfIds.includes(a.id)
                  return (
                    <label
                      key={a.id}
                      style={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: 6,
                        padding: '6px 10px',
                        borderRadius: 8,
                        border: `1px solid ${checked ? 'var(--accent, #3b82f6)' : 'var(--line)'}`,
                        cursor: 'pointer',
                        fontSize: 12.5,
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={(e) => {
                          setSelectedCfIds((prev) =>
                            e.target.checked ? [...prev, a.id] : prev.filter((x) => x !== a.id),
                          )
                        }}
                      />
                      <span>{a.label || a.id}</span>
                    </label>
                  )
                })}
              </div>

              {flowState && (
                <div className="aip-terminal">
                  {JSON.stringify(flowState, null, 2)}
                </div>
              )}
            </Stack>
          </Card>

          <Card
            title="⬆️ GitHub 自动检查与热更新 (/v1/version/*)"
            subtitle="直接对接 claude-free-proxy Release 渠道，检测新版本并在宿主机一键热替换重启 Sidecar"
            actions={
              <div style={{ display: 'flex', gap: 8 }}>
                <Button size="sm" busy={busyUpdate} onClick={() => void handleCheckUpdate()}>检查新版本</Button>
                <Button size="sm" kind="primary" busy={busyUpdate} onClick={() => void handleInstallUpdate()}>下载并安装热更新</Button>
              </div>
            }
          >
            <div className="aip-terminal">
              {versionInfo ? JSON.stringify(versionInfo, null, 2) : '点击「检查新版本」拉取当前版本与 GitHub Release 状态'}
            </div>
          </Card>

          <Card title="📂 宿主机历史目录迁移与控制台底座接入">
            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
              <Button size="sm" kind="primary" onClick={() => void handleSyncLlm()}>
                🔗 一键同步至控制台 LLMRegistry
              </Button>
              <Button size="sm" onClick={() => setShowImportModal(true)}>
                📂 从宿主机旧目录迁移 accounts.json / config.json
              </Button>
            </div>
          </Card>
        </Stack>
      )}

      {/* ==================== 弹窗 ==================== */}
      {isAdmin && (
        <>
          <Modal open={showAddAcct} title="添加单个 Claude 账号" onClose={() => setShowAddAcct(false)}>
            <Stack gap={10}>
              <Field label="备注名（可选）">
                <Input value={newAcctLabel} onChange={setNewAcctLabel} placeholder="如：主力 Pro 号" />
              </Field>
              <Field label="sessionKey（必填，sk-ant-sid01-...）">
                <Input value={newAcctSk} onChange={setNewAcctSk} placeholder="sk-ant-sid01-..." />
              </Field>
              <Field label="组织 Org UUID（可选，留空自动发现）">
                <Input value={newAcctOrg} onChange={setNewAcctOrg} placeholder="xxxxxxxx-xxxx-..." />
              </Field>
              <Field label="完整 Cookie（可选，含 cf_clearance）">
                <Textarea value={newAcctCookie} onChange={setNewAcctCookie} rows={3} placeholder="sessionKey=...; cf_clearance=..." />
              </Field>
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <Button onClick={() => setShowAddAcct(false)}>取消</Button>
                <Button kind="primary" onClick={() => void handleAddAccount()}>确认添加</Button>
              </div>
            </Stack>
          </Modal>

          <Modal open={showBatchImport} title="批量导入 Claude 凭据" onClose={() => setShowBatchImport(false)}>
            <Stack gap={10}>
              <Field label="凭据文本（每行一个 sessionKey，支持 label|sessionKey 或完整 Cookie）">
                <Textarea value={batchText} onChange={setBatchText} rows={7} placeholder="sk-ant-sid01-...\n账号2|sk-ant-sid01-..." />
              </Field>
              <Field label="重复账号冲突策略">
                <Select<'update' | 'skip'>
                  value={batchConflict}
                  onChange={setBatchConflict}
                  options={[
                    { value: 'update', label: '覆盖更新 (update)' },
                    { value: 'skip', label: '跳过已有 (skip)' },
                  ]}
                />
              </Field>
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <Button onClick={() => setShowBatchImport(false)}>取消</Button>
                <Button kind="primary" onClick={() => void handleBatchImport()}>开始批量导入</Button>
              </div>
            </Stack>
          </Modal>

          <Modal open={showLookup} title="sessionKey 凭据反查" onClose={() => setShowLookup(false)}>
            <Stack gap={10}>
              <Field label="sessionKey">
                <Input value={lookupSk} onChange={setLookupSk} placeholder="sk-ant-sid01-..." />
              </Field>
              <Button kind="primary" size="sm" onClick={() => void handleLookup()}>立即反查</Button>
              {lookupOut && <div className="aip-terminal">{lookupOut}</div>}
            </Stack>
          </Modal>

          <Modal open={Boolean(editAcct)} title={`编辑账号：${editAcct?.label || editAcct?.id || ''}`} onClose={() => setEditAcct(null)}>
            <Stack gap={10}>
              <Field label="备注名">
                <Input value={editLabel} onChange={setEditLabel} />
              </Field>
              <Field label="Org UUID">
                <Input value={editOrg} onChange={setEditOrg} />
              </Field>
              <Field label="更新 Cookie（留空不变）">
                <Textarea value={editCookie} onChange={setEditCookie} rows={3} />
              </Field>
              <Field label="更新 User-Agent（留空不变）">
                <Input value={editUa} onChange={setEditUa} />
              </Field>
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <Button onClick={() => setEditAcct(null)}>取消</Button>
                <Button
                  kind="primary"
                  onClick={async () => {
                    if (!isAdmin || !editAcct) return
                    const patch: Record<string, unknown> = { label: editLabel, org: editOrg }
                    if (editCookie.trim()) patch.cookie = editCookie.trim()
                    if (editUa.trim()) patch.ua = editUa.trim()
                    await handlePatchAccount(editAcct.id, patch, '账号信息已更新')
                    setEditAcct(null)
                  }}
                >
                  保存
                </Button>
              </div>
            </Stack>
          </Modal>
        </>
      )}

      {tab === 'history' && (
        <ProxyTaskHistoryPanel
          provider="claude"
          title="📜 Claude 反代 · 历史任务与详细过程"
          subtitle="记录所有 Claude Chat / Responses / Messages / 联网搜索与抓取任务，点击可查逐阶段执行过程与原始输出"
        />
      )}

      {isAdmin && (
        <Modal open={showImportModal} title="从宿主机目录迁移 Claude 反代数据" onClose={() => setShowImportModal(false)}>
          <Stack gap={10}>
            <div className="muted" style={{ fontSize: 12.5 }}>
              将把源目录中的 <code>accounts.json</code> 与 <code>config.json</code> 复制到本插件隔离数据目录（自动备份旧文件并确保存在管理 Key），不会改动源目录文件。
            </div>
            <Field label="源目录路径">
              <Input value={importDir} onChange={setImportDir} placeholder="/path/to/claude-free-proxy" />
            </Field>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <Button onClick={() => setShowImportModal(false)}>取消</Button>
              <Button kind="primary" busy={busyImport} disabled={!importDir.trim()} onClick={() => void handleImportLocal()}>开始迁移</Button>
            </div>
          </Stack>
        </Modal>
      )}
    </Stack>
  )

  if (props.embedded) return body
  return (
    <Page
      fullWidth
      title={showDetails ? '🧠 Claude 反代网关' : '🧠 Claude AI 助手'}
      desc={
        showDetails
          ? '多账号池调度、三协议 OpenAI/Responses/Anthropic 反代、API Key 与用量看板'
          : '启动服务即可免费体验 Claude 对话，或复制密钥接入常用 AI 客户端'
      }
    >
      {body}
    </Page>
  )
}
