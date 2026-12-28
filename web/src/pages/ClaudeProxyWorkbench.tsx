import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { t, useLang } from '../i18n'
import { workbenchStatusLabel, workbenchStrategyLabel } from '../i18n/workbenchUi'
import { api, getConsoleToken } from '../api'
import { useKeepAlivePin } from '../app/keepAlivePin'
import { useAuth } from '../AuthContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { getDeviceFingerprint } from '../lib/fingerprint'
import { createRafBatcher } from '../lib/useProxyStream'
import { usePermissions } from '../hooks/usePermissions'
import { useViewMode } from '../hooks/useViewMode'
import { HelpTipPopover } from '../components/HelpTip'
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
  Textarea,
  Toggle,
  fmtNum,
  fmtTime,
} from '../components/ui'
import '../styles/ai-proxy.css'

import ProxyTaskHistoryPanel from '../components/ProxyTaskHistoryPanel'

type ClaudeTab = 'chat' | 'accounts' | 'keys' | 'usage' | 'history' | 'admin_ops'
type ClaudeGuideStep = 'accounts' | 'service' | 'keys' | 'chat' | 'history'
type ClaudeSimpleStep = 'ready' | 'chat' | 'connect' | 'history'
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

function backoffStateLabel(raw: unknown): string {
  switch (String(raw).toLowerCase()) {
    case 'open': return t('workbenchUi.backoff.open')
    case 'closed': return t('workbenchUi.backoff.closed')
    case 'half_open':
    case 'half-open': return t('workbenchUi.backoff.halfOpen')
    default: return workbenchStatusLabel(raw)
  }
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
      resetSuffix = t('aiProxy.tpl.resetAt', { hh, mm })
    }
  }
  if (/\b429\b/.test(text) || lower.includes('rate_limit') || lower.includes('exceeded_limit')) {
    return t('aiProxy.tpl.rateLimited', { suffix: resetSuffix || t('aiProxy.tpl.coolingDown') })
  }
  if (lower.includes('cloudflare') || lower.includes('cf_clearance') || lower.includes('just a moment')) {
    return t('aiProxy.s0')
  }
  if (/\b401\b/.test(text) || lower.includes('invalid_session') || lower.includes('unauthorized') || lower.includes('authentication_error')) {
    return t('aiProxy.s1')
  }
  if (/\b402\b/.test(text) || lower.includes('exhausted') || lower.includes('quota') || lower.includes('insufficient')) {
    return t('aiProxy.tpl.quotaExhaustedSuffix', { suffix: resetSuffix })
  }
  if (/\b403\b/.test(text) || lower.includes('forbidden') || lower.includes('disabled')) {
    return t('aiProxy.s2')
  }
  if (/\b(408|502|503|504)\b/.test(text) || lower.includes('timeout') || lower.includes('fetch failed') || lower.includes('overloaded')) {
    return t('aiProxy.s3')
  }
  if (text.includes('{') || text.includes('}')) {
    return t('aiProxy.s4')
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
  const lang = useLang()
  const { user } = useAuth()
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()
  const [tab, setTab] = useState<ClaudeTab>('chat')
  const [guideStep, setGuideStep] = useState<ClaudeGuideStep>('accounts')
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
  const [systemPrompt, setSystemPrompt] = useState(() =>
    readSessionDraft<{ promptInput: string; systemPrompt: string }>(user?.id, 'proxy.claude.draft', {
      promptInput: '',
      systemPrompt: '',
    }).systemPrompt,
  )
  const [streamOn, setStreamOn] = useState(true)
  const [webSearchOn, setWebSearchOn] = useState(true)
  const [temperature, setTemperature] = useState('0.6')
  const [maxTokens, setMaxTokens] = useState('2048')
  const [promptInput, setPromptInput] = useState(() =>
    readSessionDraft<{ promptInput: string; systemPrompt: string }>(user?.id, 'proxy.claude.draft', {
      promptInput: '',
      systemPrompt: '',
    }).promptInput,
  )
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [sending, setSending] = useState(false)
  const [tokenCountRes, setTokenCountRes] = useState('')
  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    const saved = readSessionDraft<{ promptInput: string; systemPrompt: string }>(user?.id, 'proxy.claude.draft', {
      promptInput: '',
      systemPrompt: '',
    })
    setPromptInput(saved.promptInput)
    setSystemPrompt(saved.systemPrompt)
  }, [user?.id])

  useEffect(() => {
    writeSessionDraft(user?.id, 'proxy.claude.draft', { promptInput, systemPrompt })
  }, [user?.id, promptInput, systemPrompt])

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

  // 进行中流式对话、工具调用或 CF 验证流程期间钉选保活槽位，绝不被 LRU 回收（规则 §6）
  useKeepAlivePin(Boolean(activeFlowId || sending || busyTool), { key: 'claude-proxy-active' })

  // Poll CF verify flow when active (admin only; 进行中验证任务隐藏态不暂停)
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
    if ((status.accounts_count ?? 0) === 0) {
      setGuideStep('accounts')
      setTab('accounts')
    } else if (!status.running) {
      setGuideStep('service')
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
          ? t('aiProxy.s5')
          : showDetails
            ? t('aiProxy.tpl.claudeReadyPort', { port: res.port })
            : t('aiProxy.s6'),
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
      notify(t('aiProxy.tpl.syncedLlmAdded', { providerId: res.provider_id, count: (res.added_models || []).length }))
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
      notify(t('aiProxy.tpl.migratedDataFiles', { files: (res.copied || []).join(', ') || t('aiProxy.tpl.noMatchedFiles') }))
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
            .map((h, idx) => t('aiProxy.tpl.searchResultItem', { idx: idx + 1, title: h.title || '', url: h.url || '', snippet: h.snippet || '' }))
            .join('\n\n')
          effectiveSystem = [
            effectiveSystem,
            t('aiProxy.s7'),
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
        const batcher = createRafBatcher<{ content: string; reasoning: string }>((snap) => {
          setMessages((prev) => {
            if (!prev.length) return prev
            const copy = [...prev]
            copy[copy.length - 1] = { role: 'assistant', content: snap.content, reasoning: snap.reasoning }
            return copy
          })
        })

        try {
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
                  const em = showDetails ? rawEm : (summarizeProxyError(rawEm) || t('aiProxy.s8'))
                  accText += t('aiProxy.tpl.streamErrLine', { msg: em })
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
                batcher.schedule({ content: accText, reasoning: accReason })
              } catch {
                /* 忽略非 JSON SSE 行 */
              }
            }
          }
          batcher.flushNow()
        } finally {
          batcher.cancel()
        }
      }
    } catch (e) {
      if ((e as { name?: string })?.name !== 'AbortError') {
        setErr(e)
        setMessages((prev) => {
          const copy = [...prev]
          const friendly = showDetails ? errMsg(e) : (summarizeProxyError(errMsg(e)) || t('aiProxy.s9'))
          copy[copy.length - 1] = { role: 'assistant', content: t('aiProxy.tpl.reqFailedMsg', { msg: friendly }) }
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
      notify(t('aiProxy.s10'))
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
      notify(t('aiProxy.tpl.batchImportDone', { imported: res.imported ?? 0, updated: res.updated ?? 0, skipped: res.skipped ?? 0, failed: res.failed ?? 0 }))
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
    setAcctActionMsg(t('aiProxy.s11'))
    try {
      const res = await api.get<{ results?: Record<string, unknown>; checked?: number }>(
        '/api/ai_proxies/claude/v1/kyc',
        fresh ? { fresh: '1' } : undefined,
        90000,
      )
      setKycMap(res.results || {})
      setAcctActionMsg(t('aiProxy.tpl.kycDone', { count: res.checked ?? 0 }))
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
      notify(t('aiProxy.tpl.cooldownClearedCount', { count: res.cleared ?? 0 }))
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
    setAcctActionMsg(t('aiProxy.tpl.probingAcct', { id, mode: mode === 'model' ? t('aiProxy.tpl.probeModeModel') : t('aiProxy.tpl.probeModeOrg') }))
    try {
      const res = await api.get<{ ok?: boolean; latency_ms?: number; model?: string; reply?: string; plan?: string }>(
        `/api/ai_proxies/claude/v1/accounts/${encodeURIComponent(id)}/test`,
        { mode },
        90000,
      )
      setAcctActionMsg(
        t('aiProxy.tpl.probePassed', { ms: res.latency_ms ?? 0, detail: mode === 'model' ? t('aiProxy.tpl.probeModelDetail', { model: res.model, reply: res.reply || '-' }) : t('aiProxy.tpl.probePlanDetail', { plan: res.plan || 'free' }) }),
      )
      void loadAccountsAndPool()
    } catch (e) {
      setErr(e)
      setAcctActionMsg('')
    }
  }

  const handleProbeQuota = async (id: string) => {
    setErr(null)
    setAcctActionMsg(t('aiProxy.tpl.probingQuota', { id }))
    try {
      const res = await api.post<{ quota?: { remaining?: number } }>(
        `/api/ai_proxies/claude/v1/accounts/${encodeURIComponent(id)}/quota`,
        { force: true },
        undefined,
        90000,
      )
      const rem = res.quota?.remaining != null ? `${Math.round(res.quota.remaining * 100)}%` : t('aiProxy.s12')
      setAcctActionMsg(t('aiProxy.tpl.quotaProbeDone', { id, rem }))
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
      notify(t('aiProxy.tpl.deletedAcct', { id }))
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
      notify(t('aiProxy.s13'))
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
        name: newKeyName.trim() || t('aiProxy.s14'),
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
      notify(t('aiProxy.s15'))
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
      notify(t('aiProxy.s16'))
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
      notify(t('aiProxy.s17'))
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
      notify(t('aiProxy.tpl.startedCfSingle', { id: accountId }))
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
      notify(res.message || t('aiProxy.s18'))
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
      notify(t('aiProxy.tpl.startedCfBatch', { count: res.total ?? selectedCfIds.length }))
    } catch (e) {
      setErr(e)
    }
  }

  const handleCancelCf = async () => {
    if (!isAdmin || !activeFlowId) return
    setErr(null)
    try {
      await api.post(`/api/ai_proxies/claude/admin/cfverify/${encodeURIComponent(activeFlowId)}/cancel`, {})
      notify(t('aiProxy.s19'))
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
      notify(t('aiProxy.s20'))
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
      notify(t('aiProxy.s21'))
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
    else if (nextTab === 'history') setGuideStep('history')
    else if (nextTab === 'admin_ops') setGuideStep('service')
    else setGuideStep(status?.running ? 'chat' : (accountsCount > 0 ? 'service' : 'accounts'))
  }, [status?.running, accountsCount])

  const handleGuideStepChange = useCallback((step: ClaudeGuideStep) => {
    userPickedTabRef.current = true
    if (step === 'service') {
      setGuideStep('service')
      if (accountsCount === 0) {
        setTab('accounts')
        setGuideStep('accounts')
        notify(t('aiProxy.s22'))
      } else if (!status?.running) {
        heroRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
        notify(t('aiProxy.s23'))
      } else if (isAdmin) {
        setTab('admin_ops')
      } else {
        setTab('chat')
      }
      return
    }
    setGuideStep(step)
    setTab(step)
  }, [status?.running, accountsCount, isAdmin, notify])

  const guideSteps = useMemo<WizardStepDef<ClaudeGuideStep>[]>(() => [
    {
      id: 'accounts',
      title: t('aiProxy.s24'),
      desc: t('aiProxy.s25'),
      done: accountsCount > 0,
      badge: accountsCount > 0 ? t('aiProxy.tpl.countGe', { count: accountsCount }) : t('aiProxy.s26'),
    },
    {
      id: 'service',
      title: t('aiProxy.s27'),
      desc: status?.running ? t('aiProxy.tpl.runningOnLocalPort', { port: status.port }) : t('aiProxy.s28'),
      done: Boolean(status?.running),
      unlocked: accountsCount > 0,
      lockReason: t('aiProxy.s29'),
      badge: status?.running ? t('aiProxy.s30') : t('aiProxy.s31'),
    },
    {
      id: 'keys',
      title: t('aiProxy.s32'),
      desc: t('aiProxy.s33'),
      done: keysCount > 0,
      lockReason: t('aiProxy.s34'),
      badge: keysCount > 0 ? t('aiProxy.tpl.countGe', { count: keysCount }) : t('aiProxy.s35'),
    },
    {
      id: 'chat',
      title: t('aiProxy.s36'),
      desc: t('aiProxy.s37'),
      done: messages.length > 0,
      lockReason: t('aiProxy.s38'),
      badge: messages.length > 0 ? t('aiProxy.tpl.chatTurns', { count: messages.length }) : t('aiProxy.s39'),
    },
    {
      id: 'history',
      title: t('aiProxy.s40'),
      desc: t('aiProxy.s41'),
      done: false,
      optional: true,
      unlocked: true,
      badge: t('aiProxy.s42'),
    },
  ], [status?.running, status?.port, accountsCount, keysCount, messages.length, lang])

  const simpleGuideSteps = useMemo<WizardStepDef<ClaudeSimpleStep>[]>(() => [
    {
      id: 'ready',
      title: t('aiProxy.s43'),
      desc: status?.running
        ? accountsCount > 0
          ? t('aiProxy.s44')
          : t('aiProxy.s45')
        : accountsCount > 0
          ? t('aiProxy.s46')
          : t('aiProxy.s47'),
      done: Boolean(status?.running),
      badge: status?.running ? t('aiProxy.s48') : t('aiProxy.s49'),
    },
    {
      id: 'chat',
      title: t('aiProxy.s50'),
      desc: t('aiProxy.s51'),
      done: messages.length > 0,
      unlocked: Boolean(status?.running),
      lockReason: t('aiProxy.s52'),
      badge: messages.length > 0 ? t('aiProxy.tpl.msgCount', { count: messages.length }) : t('aiProxy.s53'),
    },
    {
      id: 'connect',
      title: t('aiProxy.s54'),
      desc: t('aiProxy.s55'),
      done: keysCount > 0,
      unlocked: Boolean(status?.running),
      lockReason: t('aiProxy.s56'),
      badge: keysCount > 0 ? t('aiProxy.tpl.keyCount', { count: keysCount }) : t('aiProxy.s57'),
    },
    {
      id: 'history',
      title: t('aiProxy.s40'),
      desc: t('aiProxy.s58'),
      done: false,
      optional: true,
      unlocked: true,
      badge: t('aiProxy.s59'),
    },
  ], [status?.running, accountsCount, messages.length, keysCount, lang])

  const displayErr = useMemo(
    () => (!showDetails && err ? new Error(summarizeProxyError(errMsg(err)) || t('aiProxy.s60')) : err),
    [showDetails, err, lang],
  )

  const simpleAcctIssues = useMemo(() => {
    return accountsList
      .map((a) => {
        const rawErr = a.last_error_raw || a.last_error || a.stats?.lastError || ''
        const summary = a.last_error_summary || summarizeProxyError(rawErr)
        return summary ? { id: a.id, label: a.label || t('aiProxy.s61'), summary } : null
      })
      .filter((x): x is { id: string; label: string; summary: string } => Boolean(x))
  }, [accountsList, lang])

  const simpleBody = (
    <Stack gap={14}>
      {displayErr ? <ErrorBox error={displayErr} onClose={() => setErr(null)} /> : null}
      {toast ? <div className="aip-toast">✅ {toast}</div> : null}

      {/* 极简顶部状态卡 */}
      <div className="aip-hero" ref={heroRef} style={{ padding: '10px 12px', gap: 6, minWidth: 0 }}>
        <div className="aip-hero-top" style={{ gap: 8 }}>
          <div className="aip-hero-title" style={{ gap: 8, minWidth: 0 }}>
            <span style={{ fontSize: 19 }}>🧠</span>
            <h2 style={{ fontSize: 15.5 }}>{t('aiProxy.s62')}</h2>
            <HelpTipPopover
              size="sm"
              title={t('aiProxy.s63')}
              items={[
                t('aiProxy.s64'),
                t('aiProxy.s65'),
                t('aiProxy.s66'),
              ]}
            />
            <Badge tone={status?.running ? 'ok' : 'neutral'}>
              {status?.running ? t('aiProxy.s67') : t('aiProxy.s68')}
            </Badge>
          </div>
          <div className="aip-hero-actions" style={{ gap: 6 }}>
            {!status?.running ? (
              <Button
                kind="primary"
                size="sm"
                busy={busySvc}
                disabled={accountsCount === 0}
                title={accountsCount === 0 ? t('aiProxy.s69') : undefined}
                onClick={() => void controlService('start')}
              >
                {accountsCount === 0 ? t('aiProxy.s70') : t('aiProxy.s71')}
              </Button>
            ) : isAdmin ? (
              <Button size="sm" kind="primary" onClick={() => void handleSyncLlm()}>
                {t('aiProxy.s72')}
              </Button>
            ) : (
              <Button
                size="sm"
                kind="primary"
                onClick={() => setSimpleStep(simpleStep === 'chat' ? 'connect' : 'chat')}
              >
                {simpleStep === 'chat' ? t('aiProxy.s73') : t('aiProxy.s74')}
              </Button>
            )}
          </div>
        </div>
      </div>

      {/* 单一清晰的分步导航（无重复标签栏） */}
      <StepWizardBar
        compact
        title={t('aiProxy.s75')}
        steps={simpleGuideSteps}
        activeId={simpleStep}
        onChange={setSimpleStep}
      />

      {/* 第 1 步：准备服务 */}
      {simpleStep === 'ready' && (
        <Stack gap={14}>
          {!status?.running ? (
            <Card title={accountsCount === 0 ? t('aiProxy.s76') : t('aiProxy.s77')}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
                <span className="muted">
                  {accountsCount === 0
                    ? t('aiProxy.s78')
                    : t('aiProxy.s79')}
                </span>
                <Button
                  kind="primary"
                  busy={busySvc}
                  disabled={accountsCount === 0}
                  title={accountsCount === 0 ? t('aiProxy.s80') : undefined}
                  onClick={() => void controlService('start')}
                >
                  {accountsCount === 0 ? t('aiProxy.s81') : t('aiProxy.s71')}
                </Button>
              </div>
            </Card>
          ) : (
            <>
              <Card
                title={t('aiProxy.s67')}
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
                    {t('aiProxy.s82')}
                  </Button>
                }
              >
                <Stack gap={12}>
                  <div className="simple-kpi-strip">
                    <div className="simple-kpi-items">
                      <span className="simple-kpi-item">
                        {t('aiProxy.s83')}<strong>{t('aiProxy.s84')}</strong>
                      </span>
                      <span className="simple-kpi-item">
                        {t('aiProxy.s85')}<strong>{accountsCount} {t('aiProxy.s86')}</strong>
                      </span>
                      <span className="simple-kpi-item">
                        {t('aiProxy.s87')}<strong>{keysCount} {t('aiProxy.s86')}</strong>
                      </span>
                    </div>
                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                      <Button size="sm" kind="primary" onClick={() => setSimpleStep('chat')}>
                        {t('aiProxy.s88')}
                      </Button>
                      <Button size="sm" kind="ghost" onClick={() => setSimpleStep('connect')}>
                        {t('aiProxy.s73')}
                      </Button>
                    </div>
                  </div>
                  {simpleAcctIssues.length > 0 && (
                    <Stack gap={6}>
                      <div className="muted" style={{ fontSize: 12 }}>{t('aiProxy.s89')}</div>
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
                  title={t('aiProxy.s90')}
                  subtitle={
                    isAdmin
                      ? t('aiProxy.s91')
                      : t('aiProxy.s92')
                  }
                >
                  {isAdmin ? (
                    <Stack gap={10}>
                      <div className="aip-grid-2">
                        <Field label={t('aiProxy.s93')}>
                          <Input value={newAcctLabel} onChange={setNewAcctLabel} placeholder={t('aiProxy.s94')} />
                        </Field>
                        <Field label={t('aiProxy.s95')}>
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
                          {t('aiProxy.s96')}
                        </Button>
                      </div>
                    </Stack>
                  ) : (
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                      <span className="muted">{t('aiProxy.s97')}</span>
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() => {
                          void loadStatus()
                          void loadAccountsAndPool()
                        }}
                      >
                        {t('aiProxy.s98')}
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
          <Card title={t('aiProxy.s99')}>
            <Stack gap={12}>
              <div style={{ display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
                <div style={{ minWidth: 220, flex: '0 1 280px' }}>
                  <Field label={t('aiProxy.s100')}>
                    <Select
                      value={selectedModel}
                      onChange={setSelectedModel}
                      options={models.map((m) => ({ value: m, label: m }))}
                    />
                  </Field>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap' }}>
                  <Toggle checked={webSearchOn} onChange={setWebSearchOn} label={t('aiProxy.s101')} />
                  {messages.length > 0 && (
                    <Button size="sm" kind="ghost" onClick={() => setMessages([])}>
                      {t('aiProxy.s102')}
                    </Button>
                  )}
                </div>
              </div>

              <div className="aip-chat-box">
                {!messages.length ? (
                  <Empty label={t('aiProxy.s103')} hint={t('aiProxy.s104')} />
                ) : (
                  messages.map((m, i) => (
                    <div key={i} className={`aip-msg ${m.role === 'user' ? 'aip-msg-user' : 'aip-msg-assistant'}`}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 4 }}>
                        {m.role === 'user' ? t('aiProxy.s105') : `🧠 ${selectedModel}`}
                      </div>
                      {m.reasoning ? (
                        <div className="aip-msg-reasoning">
                          <strong>{t('aiProxy.s106')}</strong>
                          {m.reasoning}
                        </div>
                      ) : null}
                      <div>{m.content || (sending && i === messages.length - 1 ? t('aiProxy.s107') : '')}</div>
                    </div>
                  ))
                )}
              </div>

              <div style={{ display: 'flex', gap: 8 }}>
                <Textarea
                  value={promptInput}
                  onChange={setPromptInput}
                  rows={3}
                  placeholder={t('aiProxy.s108')}
                  style={{ flex: 1 }}
                />
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <Button kind="primary" busy={sending} onClick={() => void sendChat()}>
                    {t('aiProxy.s109')}
                  </Button>
                  {sending && (
                    <Button kind="danger" size="sm" onClick={() => abortRef.current?.abort()}>
                      {t('aiProxy.s110')}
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
          <Card title={t('aiProxy.s111')}>
            <Stack gap={10}>
              <div className="aip-endpoints">
                <span className="aip-endpoint-chip">
                  {t('aiProxy.s112')}{status?.openai_base_url || `http://127.0.0.1:${portInput}/v1`}
                  <CopyButton text={status?.openai_base_url || `http://127.0.0.1:${portInput}/v1`} label={t('aiProxy.s113')} />
                </span>
                <span className="aip-endpoint-chip">
                  {t('aiProxy.s114')}{status?.anthropic_base_url || `http://127.0.0.1:${portInput}`}
                  <CopyButton text={status?.anthropic_base_url || `http://127.0.0.1:${portInput}`} label={t('aiProxy.s113')} />
                </span>
              </div>
              {isAdmin && (
                <div>
                  <Button size="sm" kind="primary" onClick={() => void handleSyncLlm()}>
                    {t('aiProxy.s115')}
                  </Button>
                </div>
              )}
            </Stack>
          </Card>

          {isAdmin && createdSecret && (
            <div className="aip-admin-banner">
              <div>
                <strong>{t('aiProxy.s116')}</strong>
                <code style={{ marginLeft: 8 }}>{createdSecret}</code>
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <CopyButton text={createdSecret} label={t('aiProxy.s117')} />
                <Button size="sm" kind="ghost" onClick={() => setCreatedSecret('')}>{t('aiProxy.s118')}</Button>
              </div>
            </div>
          )}

          <Card
            title={t('aiProxy.s119')}
            actions={
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                {isAdmin && (
                  <Button size="sm" kind="primary" onClick={() => void handleCreateKey()}>
                    {t('aiProxy.s120')}
                  </Button>
                )}
                <Button size="sm" kind="ghost" busy={loadingKeys} onClick={() => void loadKeys()}>
                  {t('aiProxy.s121')}
                </Button>
              </div>
            }
          >
            {!keysList.length ? (
              <Empty
                label={t('aiProxy.s122')}
                hint={isAdmin ? t('aiProxy.s123') : t('aiProxy.s124')}
              />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>{t('aiProxy.s125')}</th>
                      <th>{t('aiProxy.s126')}</th>
                      <th>{t('aiProxy.s127')}</th>
                      <th>{t('aiProxy.s128')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {keysList.map((k) => {
                      const copyVal = k.key || ''
                      return (
                        <tr key={k.id}>
                          <td style={{ fontWeight: 600 }}>{k.name || t('aiProxy.s129')}</td>
                          <td><code>{k.key_masked || k.masked || k.key || k.id}</code></td>
                          <td>
                            <Badge tone={k.enabled === false ? 'neutral' : 'ok'}>
                              {k.enabled === false ? t('aiProxy.s130') : t('aiProxy.s131')}
                            </Badge>
                          </td>
                          <td>
                            {copyVal ? (
                              <CopyButton text={copyVal} label={t('aiProxy.s117')} />
                            ) : (
                              <span className="muted" style={{ fontSize: 12 }}>{t('aiProxy.s132')}</span>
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

      {/* 第 4 步：历史任务与过程 */}
      {simpleStep === 'history' && (
        <ProxyTaskHistoryPanel
          provider="claude"
          title={t('aiProxy.s133')}
          subtitle={t('aiProxy.s134')}
        />
      )}
    </Stack>
  )

  const body = !showDetails ? simpleBody : (
    <Stack gap={10}>
      {err ? <ErrorBox error={err} onClose={() => setErr(null)} /> : null}
      {toast ? <div className="aip-toast">✅ {toast}</div> : null}

      {/* 紧凑单行服务控制与端点工具栏 */}
      <div className="aip-hero" ref={heroRef} style={{ padding: '10px 12px', gap: 6, minWidth: 0 }}>
        <div className="aip-hero-top" style={{ gap: 8 }}>
          <div className="aip-hero-title" style={{ gap: 7, minWidth: 0 }}>
            <span style={{ fontSize: 19 }}>🧠</span>
            <h2 style={{ fontSize: 15.5 }}>{t('aiProxy.s135')}</h2>
            <HelpTipPopover
              size="sm"
              title={t('aiProxy.s63')}
              items={[
                t('aiProxy.s136'),
                t('aiProxy.s137'),
                t('aiProxy.s138'),
              ]}
            />
            <Badge tone={status?.running ? 'ok' : 'warn'}>
              {status?.running ? t('aiProxy.tpl.runningPort', { port: status.port }) : t('aiProxy.s31')}
            </Badge>
            <Badge tone="neutral">{t('aiProxy.s139')} {accountsCount}</Badge>
            {isAdmin && (
              <Input
                value={portInput}
                onChange={setPortInput}
                placeholder="8787"
                style={{ width: 68, padding: '3px 7px', fontSize: 12 }}
              />
            )}
          </div>
          <div className="aip-hero-actions" style={{ gap: 6 }}>
            {!status?.running ? (
              <Button
                kind="primary"
                size="sm"
                busy={busySvc}
                disabled={accountsCount === 0}
                title={accountsCount === 0 ? t('aiProxy.s69') : undefined}
                onClick={() => void controlService('start')}
              >
                {accountsCount === 0 ? t('aiProxy.s140') : t('aiProxy.s71')}
              </Button>
            ) : isAdmin ? (
              <>
                <Button size="sm" busy={busySvc} onClick={() => void controlService('restart')}>
                  {busySvc ? t('aiProxy.s141') : t('aiProxy.s142')}
                </Button>
                <Button kind="danger" size="sm" busy={busySvc} onClick={() => void controlService('stop')}>
                  {t('aiProxy.s143')}
                </Button>
              </>
            ) : null}
            <Button size="sm" kind="ghost" onClick={() => void loadStatus()}>
              {t('aiProxy.s121')}
            </Button>
            <Button size="sm" kind="ghost" onClick={() => setShowLogs((v) => !v)}>
              {showLogs ? t('aiProxy.s144') : t('aiProxy.s145')}
            </Button>
            {isAdmin && (
              <>
                <Button size="sm" kind="primary" onClick={() => void handleSyncLlm()}>
                  {t('aiProxy.s146')}
                </Button>
                <Button size="sm" kind="ghost" onClick={() => setShowImportModal(true)}>
                  {t('aiProxy.s147')}
                </Button>
              </>
            )}
          </div>
        </div>
        <div className="aip-endpoints" style={{ gap: 6, minWidth: 0 }}>
          <span className="aip-endpoint-chip" style={{ padding: '2px 8px', fontSize: 11.5, maxWidth: '100%', overflowWrap: 'anywhere' }}>
            {t('workbenchUi.endpoint.openai')}{status?.openai_base_url || `http://127.0.0.1:${portInput}/v1`}
            <CopyButton text={status?.openai_base_url || `http://127.0.0.1:${portInput}/v1`} label={t('aiProxy.s128')} />
          </span>
          <span className="aip-endpoint-chip" style={{ padding: '2px 8px', fontSize: 11.5, maxWidth: '100%', overflowWrap: 'anywhere' }}>
            Anthropic: {status?.anthropic_base_url || `http://127.0.0.1:${portInput}`}
            <CopyButton text={status?.anthropic_base_url || `http://127.0.0.1:${portInput}`} label={t('aiProxy.s128')} />
          </span>
          {isAdmin && (
            <details style={{ fontSize: 11.5, color: 'var(--fg3)', display: 'inline-block' }}>
              <summary style={{ cursor: 'pointer', userSelect: 'none' }}>{t('aiProxy.s148')}</summary>
              <div style={{ marginTop: 4, fontSize: 11.5, color: 'var(--fg2)', wordBreak: 'break-all' }}>
                {t('workbenchUi.endpoint.pid')}{status?.pid ?? '—'} {t('aiProxy.s149')}{status?.data_dir || 'console/data/plugins/claude.free.proxy'}
              </div>
            </details>
          )}
        </div>
        {showLogs && (
          <div className="aip-terminal">
            {(status?.logs_tail || []).length
              ? (status?.logs_tail || []).join('\n')
              : t('aiProxy.s150')}
          </div>
        )}
      </div>

      {/* 单层紧凑向导 + 扩展功能直达胶囊（消除双导航栏堆叠） */}
      <StepWizardBar
        compact
        title={t('aiProxy.s151')}
        steps={guideSteps}
        activeId={guideStep}
        onChange={handleGuideStepChange}
        extra={
          <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4, flexWrap: 'wrap' }}>
            <Button
              size="sm"
              kind={tab === 'usage' ? 'primary' : 'ghost'}
              onClick={() => handleTabChange('usage')}
            >
              {t('aiProxy.s152')}
            </Button>
            {isAdmin && (
              <Button
                size="sm"
                kind={tab === 'admin_ops' ? 'primary' : 'ghost'}
                onClick={() => handleTabChange('admin_ops')}
              >
                {t('aiProxy.s153')}
              </Button>
            )}
          </div>
        }
      />

      {!status?.running && (
        <Card title={accountsCount === 0 ? t('aiProxy.s154') : t('aiProxy.s155')}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
            <span className="muted">
              {accountsCount === 0
                ? t('aiProxy.s156')
                : t('aiProxy.s157')}
            </span>
            {accountsCount === 0 ? (
              <Button kind="primary" onClick={() => handleTabChange('accounts')}>
                {t('aiProxy.s158')}
              </Button>
            ) : (
              <Button kind="primary" busy={busySvc} onClick={() => void controlService('start')}>
                {t('aiProxy.s159')}
              </Button>
            )}
          </div>
        </Card>
      )}

      {/* ==================== TAB 1: 模型与对话测试 ==================== */}
      {tab === 'chat' && (
        <Stack gap={14}>
          <Card
            title={t('aiProxy.s160')}
            subtitle={t('aiProxy.s161')}
          >
            <Stack gap={12}>
              <div className="aip-grid-3">
                <Field label={t('aiProxy.s162')}>
                  <Select<ProtocolMode>
                    value={protocol}
                    onChange={setProtocol}
                    options={[
                      { value: 'chat', label: t('workbenchUi.protocol.openaiChat') },
                      { value: 'responses', label: t('workbenchUi.protocol.openaiResponses') },
                      { value: 'messages', label: t('workbenchUi.protocol.anthropicMessages') },
                    ]}
                  />
                </Field>
                <Field label={t('aiProxy.s163')}>
                  <Select
                    value={selectedModel}
                    onChange={setSelectedModel}
                    options={models.map((m) => ({ value: m, label: m }))}
                  />
                </Field>
                <Field label={t('aiProxy.s164')}>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Input value={temperature} onChange={setTemperature} placeholder="0.6" />
                    <Input value={maxTokens} onChange={setMaxTokens} placeholder="2048" />
                  </div>
                </Field>
              </div>
              <Field label={t('aiProxy.s165')}>
                <Input value={systemPrompt} onChange={setSystemPrompt} placeholder={t('aiProxy.s166')} />
              </Field>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'center' }}>
                  <Toggle checked={streamOn} onChange={setStreamOn} label={t('aiProxy.s167')} />
                  <Toggle checked={webSearchOn} onChange={setWebSearchOn} label={t('aiProxy.s168')} />
                </div>
                <div style={{ display: 'flex', gap: 8 }}>
                  <Button size="sm" onClick={() => void loadModels()}>{t('aiProxy.s169')}</Button>
                  <Button size="sm" onClick={() => void handleCountTokens()}>{t('aiProxy.s170')}</Button>
                  <Button size="sm" kind="ghost" onClick={() => { setMessages([]); setTokenCountRes('') }}>{t('aiProxy.s102')}</Button>
                </div>
              </div>
              {tokenCountRes && <div className="aip-code">{t('aiProxy.s171')} {tokenCountRes}</div>}

              <div className="aip-chat-box">
                {!messages.length ? (
                  <Empty label={t('aiProxy.s172')} hint={t('aiProxy.s173')} />
                ) : (
                  messages.map((m, i) => (
                    <div key={i} className={`aip-msg ${m.role === 'user' ? 'aip-msg-user' : 'aip-msg-assistant'}`}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 4 }}>
                        {m.role === 'user' ? t('aiProxy.s105') : `🤖 ${selectedModel}`}
                      </div>
                      {m.reasoning ? (
                        <div className="aip-msg-reasoning">
                          <strong>{t('aiProxy.s106')}</strong>
                          {m.reasoning}
                        </div>
                      ) : null}
                      <div>{m.content || (sending && i === messages.length - 1 ? t('aiProxy.s107') : '')}</div>
                    </div>
                  ))
                )}
              </div>

              <div style={{ display: 'flex', gap: 8 }}>
                <Textarea
                  value={promptInput}
                  onChange={setPromptInput}
                  rows={3}
                  placeholder={t('aiProxy.s174')}
                  style={{ flex: 1 }}
                />
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <Button kind="primary" busy={sending} onClick={() => void sendChat()}>
                    {t('aiProxy.s109')}
                  </Button>
                  {sending && (
                    <Button kind="danger" size="sm" onClick={() => abortRef.current?.abort()}>
                      {t('aiProxy.s110')}
                    </Button>
                  )}
                </div>
              </div>
            </Stack>
          </Card>

          <Card title={t('aiProxy.s175')} subtitle={t('aiProxy.s176')}>
            <div className="aip-grid-2">
              <Stack gap={8}>
                <Field label={t('aiProxy.s177')}>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Input value={searchQuery} onChange={setSearchQuery} placeholder={t('aiProxy.s178')} />
                    <Button size="sm" kind="primary" busy={busyTool} onClick={() => void handleSearchTool()}>
                      {t('aiProxy.s179')}
                    </Button>
                  </div>
                </Field>
                {searchOut && <div className="aip-terminal">{searchOut}</div>}
              </Stack>
              <Stack gap={8}>
                <Field label={t('aiProxy.s180')}>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Input value={fetchUrl} onChange={setFetchUrl} placeholder="https://example.com" />
                    <Button size="sm" kind="primary" busy={busyTool} onClick={() => void handleFetchTool()}>
                      {t('aiProxy.s181')}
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
            <StatTile label={t('aiProxy.s182')} value={fmtNum(accountsList.length)} />
            <StatTile label={t('aiProxy.s183')} value={fmtNum(acctData?.eligible_now ?? 0)} />
            <StatTile label={t('aiProxy.s184')} value={fmtNum(acctData?.valid_pool ?? 0)} />
            <StatTile label={t('aiProxy.s185')} value={workbenchStrategyLabel(acctData?.strategy || pStrategy)} />
            <StatTile
              label={t('aiProxy.s186')}
              value={backoffStateLabel((acctData?.upstream_backoff as Record<string, unknown>)?.state || 'open')}
            />
          </StatRow>

          <Card
            title={t('aiProxy.s187')}
            actions={
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                {isAdmin && (
                  <>
                    <Button size="sm" kind="primary" onClick={() => setShowAddAcct(true)}>{t('aiProxy.s188')}</Button>
                    <Button size="sm" onClick={() => setShowBatchImport(true)}>{t('aiProxy.s189')}</Button>
                    <Button size="sm" onClick={() => setShowLookup(true)}>{t('aiProxy.s190')}</Button>
                  </>
                )}
                <Button size="sm" onClick={() => void handleCheckKyc(true)}>{t('aiProxy.s191')}</Button>
                {isAdmin && (
                  <>
                    <Button size="sm" onClick={() => void handleClearCooldowns(false)}>{t('aiProxy.s192')}</Button>
                    <Button size="sm" kind="danger" onClick={() => void handleClearCooldowns(true)}>{t('aiProxy.s193')}</Button>
                  </>
                )}
                <Button size="sm" kind="ghost" busy={loadingAccts} onClick={() => void loadAccountsAndPool()}>{t('aiProxy.s121')}</Button>
              </div>
            }
          >
            {acctActionMsg && <div className="aip-toast" style={{ marginBottom: 10 }}>{acctActionMsg}</div>}
            {!accountsList.length ? (
              <Empty
                label={t('aiProxy.s194')}
                hint={isAdmin ? t('aiProxy.s195') : t('aiProxy.s196')}
              />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>{t('aiProxy.s197')}</th>
                      <th>{t('aiProxy.s127')}</th>
                      <th>{t('aiProxy.s198')}</th>
                      <th>{t('aiProxy.s199')}</th>
                      <th>{t('workbenchUi.label.kyc')}</th>
                      <th>{t('aiProxy.s200')}</th>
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
                                      {t('aiProxy.s201')}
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
                                {a.enabled === false ? t('aiProxy.s202') : a.auto_disabled ? t('aiProxy.s203') : a.sessionInvalid ? t('aiProxy.s204') : a.exhausted ? t('aiProxy.s205') : inCooldown ? t('aiProxy.tpl.cooldownSec', { sec: a.cooldown_remaining_s || '' }) : t('aiProxy.s206')}
                              </Badge>
                              {inCooldown && a.cooldownUntil && (
                                <span className="muted" style={{ fontSize: 11 }}>{t('aiProxy.s207')} {fmtTime(a.cooldownUntil)}</span>
                              )}
                            </div>
                          </td>
                          <td>
                            <div>5h: {u5 != null ? `${Math.round(u5 * 100)}%` : '-'}</div>
                            <div>7d: {u7 != null ? `${Math.round(u7 * 100)}%` : '-'}</div>
                          </td>
                          <td>
                            <div>{fmtNum(a.requests_total ?? a.ok ?? a.stats?.ok ?? 0)} {t('aiProxy.s208')}</div>
                            <div className="muted" style={{ fontSize: 11 }}>{fmtNum(a.tokens_total ?? 0)} tok</div>
                          </td>
                          <td>
                            {kyc ? (
                              <Badge tone={kyc.ok ? 'ok' : 'warn'}>{workbenchStatusLabel(kyc.tier || kyc.status || (kyc.ok ? 'verified' : 'unverified'))}</Badge>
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
                                  onClick={() => void handlePatchAccount(a.id, { enabled: a.enabled === false }, a.enabled === false ? t('aiProxy.s211') : t('aiProxy.s212'))}
                                >
                                  {a.enabled === false ? t('aiProxy.s213') : t('aiProxy.s214')}
                                </Button>
                              )}
                              <Button size="sm" kind="ghost" onClick={() => void handleTestAccount(a.id, 'model')}>{t('aiProxy.s215')}</Button>
                              <Button size="sm" kind="ghost" onClick={() => void handleTestAccount(a.id, 'org')}>{t('aiProxy.s216')}</Button>
                              <Button size="sm" kind="ghost" onClick={() => void handleProbeQuota(a.id)}>{t('aiProxy.s217')}</Button>
                              {isAdmin && (
                                <>
                                  {inCooldown && (
                                    <Button size="sm" kind="ghost" onClick={() => void handlePatchAccount(a.id, { cooldownUntil: 0 }, t('aiProxy.s218'))}>{t('aiProxy.s219')}</Button>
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
                                    {t('aiProxy.s220')}
                                  </Button>
                                  <Button size="sm" onClick={() => void handleSingleCfVerify(a.id)}>{t('aiProxy.s221')}</Button>
                                  <Button size="sm" onClick={() => void handleOpenWeb(a.id)}>{t('aiProxy.s222')}</Button>
                                  <Button size="sm" kind="danger" onClick={() => void handleDeleteAccount(a.id)}>{t('aiProxy.s223')}</Button>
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
            title={t('aiProxy.s224')}
            actions={
              isAdmin ? (
                <Button size="sm" kind="primary" onClick={() => void handleSavePool()}>{t('aiProxy.s225')}</Button>
              ) : (
                <Badge tone="neutral">{t('aiProxy.s226')}</Badge>
              )
            }
          >
            <Stack gap={12}>
              <div className="aip-grid-3">
                <Field label={t('aiProxy.s227')}>
                  <Select
                    value={pStrategy}
                    onChange={setPStrategy}
                    disabled={!isAdmin}
                    options={[
                      { value: 'round-robin', label: t('aiProxy.s228') },
                      { value: 'least-used', label: t('aiProxy.s229') },
                      { value: 'quota-first', label: t('aiProxy.s230') },
                      { value: 'sticky', label: t('aiProxy.s231') },
                    ]}
                  />
                </Field>
                <Field label={t('aiProxy.s232')}>
                  <Input value={pConcurrency} onChange={setPConcurrency} disabled={!isAdmin} />
                </Field>
                <Field label={t('aiProxy.s233')}>
                  <Input value={pMinQuota} onChange={setPMinQuota} disabled={!isAdmin} />
                </Field>
                <Field label={t('aiProxy.s234')}>
                  <Input value={pMaxFailover} onChange={setPMaxFailover} disabled={!isAdmin} />
                </Field>
                <Field label={t('aiProxy.s235')}>
                  <Input value={pWaitMs} onChange={setPWaitMs} disabled={!isAdmin} />
                </Field>
                <Field label={t('aiProxy.s236')}>
                  <Input value={pEffort} onChange={setPEffort} disabled={!isAdmin} placeholder={t('aiProxy.s237')} />
                </Field>
                <Field label={t('aiProxy.s238')}>
                  <Select
                    value={pProxyMode}
                    onChange={setPProxyMode}
                    disabled={!isAdmin}
                    options={[
                      { value: 'auto', label: t('aiProxy.s239') },
                      { value: 'direct', label: t('aiProxy.s240') },
                      { value: 'custom', label: t('aiProxy.s241') },
                    ]}
                  />
                </Field>
                <Field label={t('aiProxy.s242')}>
                  <Input value={pProxyUrl} onChange={setPProxyUrl} disabled={!isAdmin} placeholder="http://127.0.0.1:7890" />
                </Field>
                <Field label={t('aiProxy.s243')}>
                  <Input value={pPrice} onChange={setPPrice} disabled={!isAdmin} />
                </Field>
              </div>
              <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap' }}>
                <Toggle checked={pAffinity} onChange={setPAffinity} disabled={!isAdmin} label={t('aiProxy.s244')} />
                <Toggle checked={pPruneCtx} onChange={setPPruneCtx} disabled={!isAdmin} label={t('aiProxy.s245')} />
              </div>
              <Field label={t('aiProxy.s246')}>
                <Textarea value={pBlacklist} onChange={setPBlacklist} disabled={!isAdmin} rows={2} placeholder="example.com" />
              </Field>
              {Boolean(poolCfg.upstream_proxy_effective) && (
                <div className="muted" style={{ fontSize: 12 }}>
                  {t('aiProxy.s247')}{JSON.stringify(poolCfg.upstream_proxy_effective)}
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
                <strong>{t('aiProxy.s248')}</strong>
                <code style={{ marginLeft: 8 }}>{createdSecret}</code>
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <CopyButton text={createdSecret} label={t('aiProxy.s117')} />
                <Button size="sm" kind="ghost" onClick={() => setCreatedSecret('')}>{t('aiProxy.s118')}</Button>
              </div>
            </div>
          )}

          {isAdmin && (
            <Card title={t('aiProxy.s249')}>
              <Stack gap={10}>
                <div className="aip-grid-3">
                  <Field label={t('aiProxy.s125')}>
                    <Input value={newKeyName} onChange={setNewKeyName} placeholder={t('aiProxy.s250')} />
                  </Field>
                  <Field label={t('aiProxy.s251')}>
                    <Select<'inference' | 'admin'>
                      value={newKeyRole}
                      onChange={setNewKeyRole}
                      options={[
                        { value: 'inference', label: t('aiProxy.s252') },
                        { value: 'admin', label: t('aiProxy.s253') },
                      ]}
                    />
                  </Field>
                  <Field label={t('aiProxy.s254')}>
                    <Input value={newKeyModels} onChange={setNewKeyModels} placeholder="claude-sonnet-4-5,claude-opus-4-5" />
                  </Field>
                  <Field label={t('aiProxy.s255')}>
                    <Input value={newKeyRpm} onChange={setNewKeyRpm} />
                  </Field>
                  <Field label={t('aiProxy.s256')}>
                    <Input value={newKeyTpm} onChange={setNewKeyTpm} />
                  </Field>
                  <Field label={t('aiProxy.s257')}>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <Input value={newKeyLimitTok} onChange={setNewKeyLimitTok} placeholder={t('workbenchUi.label.tokens')} aria-label={t('workbenchUi.label.tokens')} />
                      <Input value={newKeyLimitReq} onChange={setNewKeyLimitReq} placeholder={t('workbenchUi.label.requests')} aria-label={t('workbenchUi.label.requests')} />
                    </div>
                  </Field>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
                  <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap' }}>
                    <Toggle checked={newKeyHosted} onChange={setNewKeyHosted} label={t('aiProxy.s258')} />
                    <Toggle checked={newKeyWebFetch} onChange={setNewKeyWebFetch} label={t('aiProxy.s259')} />
                  </div>
                  <Button kind="primary" size="sm" onClick={() => void handleCreateKey()}>{t('aiProxy.s260')}</Button>
                </div>
              </Stack>
            </Card>
          )}

          <Card
            title={t('aiProxy.s261')}
            actions={<Button size="sm" kind="ghost" busy={loadingKeys} onClick={() => void loadKeys()}>{t('aiProxy.s121')}</Button>}
          >
            {!keysList.length ? (
              <Empty
                label={t('aiProxy.s262')}
                hint={isAdmin ? t('aiProxy.s263') : t('aiProxy.s264')}
              />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>{t('aiProxy.s265')}</th>
                      <th>{t('aiProxy.s266')}</th>
                      <th>{t('aiProxy.s127')}</th>
                      <th>{t('aiProxy.s267')}</th>
                      <th>{t('aiProxy.s268')}</th>
                      {isAdmin && <th>{t('aiProxy.s200')}</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {keysList.map((k) => (
                      <tr key={k.id}>
                        <td>
                          <div style={{ fontWeight: 600 }}>{k.name || k.id}</div>
                          <Badge tone={k.role === 'admin' ? 'warn' : 'info'}>{k.role === 'admin' ? t('workbenchUi.role.admin') : !k.role || k.role === 'inference' ? t('workbenchUi.role.inference') : k.role}</Badge>
                        </td>
                        <td><code>{k.key_masked || k.masked || k.key || k.id}</code></td>
                        <td>
                          <Badge tone={k.enabled === false ? 'neutral' : 'ok'}>
                            {k.enabled === false ? t('aiProxy.s130') : t('aiProxy.s213')}
                          </Badge>
                        </td>
                        <td>
                          {isAdmin ? (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                              <Toggle
                                checked={Boolean(k.hostedTools)}
                                onChange={(v) => void handlePatchKey(k.id, { hostedTools: v })}
                                label={t('workbenchUi.label.hostedTools')}
                              />
                              <Toggle
                                checked={Boolean(k.webFetch)}
                                onChange={(v) => void handlePatchKey(k.id, { webFetch: v })}
                                label={t('workbenchUi.label.webFetch')}
                              />
                            </div>
                          ) : (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                              <Badge tone={k.hostedTools ? 'ok' : 'neutral'}>
                                hostedTools: {k.hostedTools ? t('aiProxy.s269') : t('aiProxy.s270')}
                              </Badge>
                              <Badge tone={k.webFetch ? 'ok' : 'neutral'}>
                                webFetch: {k.webFetch ? t('aiProxy.s269') : t('aiProxy.s270')}
                              </Badge>
                            </div>
                          )}
                        </td>
                        <td>
                          <div>RPM:{k.rpm || '∞'} / TPM:{k.tpm || '∞'}</div>
                          <div className="muted" style={{ fontSize: 11 }}>
                            {t('aiProxy.s271')} {fmtNum(k.quota?.usedRequests ?? 0)} {t('aiProxy.s272')} {fmtNum(k.quota?.usedTokens ?? 0)} tok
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
                                {k.enabled === false ? t('aiProxy.s213') : t('aiProxy.s273')}
                              </Button>
                              <Button size="sm" kind="ghost" onClick={() => void handleResetKey(k.id)}>{t('aiProxy.s274')}</Button>
                              <Button size="sm" kind="danger" onClick={() => void handleDeleteKey(k.id)}>{t('aiProxy.s223')}</Button>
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

          <Card title={t('aiProxy.s275')}>
            <div className="aip-code">{t('aiProxy.tpl.claudeClientSnippet', { openaiUrl: status?.openai_base_url || `http://127.0.0.1:${portInput}/v1`, anthropicUrl: status?.anthropic_base_url || `http://127.0.0.1:${portInput}` })}</div>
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
                  {r === 'today' ? t('aiProxy.s276') : r === '7d' ? t('aiProxy.s277') : r === '30d' ? t('aiProxy.s278') : t('aiProxy.s279')}
                </Button>
              ))}
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <Button size="sm" busy={loadingUsage} onClick={() => void loadUsage()}>{t('aiProxy.s280')}</Button>
              {isAdmin && (
                <Button
                  size="sm"
                  kind="danger"
                  onClick={async () => {
                    if (!isAdmin) return
                    try {
                      await api.post('/api/ai_proxies/claude/v1/operations/clear', {})
                      notify(t('aiProxy.s281'))
                      void loadUsage()
                    } catch (e) {
                      setErr(e)
                    }
                  }}
                >
                  {t('aiProxy.s282')}
                </Button>
              )}
            </div>
          </div>

          <StatRow>
            <StatTile
              label={t('aiProxy.s283')}
              value={fmtNum(usageSummary?.total_requests ?? (usageSummary?.totals as Record<string, unknown>)?.requests ?? usageSummary?.requests ?? 0)}
              hint={usageSummary?.ok_requests != null ? t('aiProxy.tpl.okTimes', { count: fmtNum(usageSummary.ok_requests) }) : undefined}
            />
            <StatTile
              label={t('aiProxy.s284')}
              value={fmtNum(usageSummary?.total_tokens ?? (usageSummary?.totals as Record<string, unknown>)?.total_tokens ?? 0)}
            />
            <StatTile
              label={t('aiProxy.s285')}
              value={fmtNum(usageSummary?.total_input_tokens ?? (usageSummary?.totals as Record<string, unknown>)?.input_tokens ?? usageSummary?.input_tokens ?? 0)}
            />
            <StatTile
              label={t('aiProxy.s286')}
              value={fmtNum(usageSummary?.total_output_tokens ?? (usageSummary?.totals as Record<string, unknown>)?.output_tokens ?? usageSummary?.output_tokens ?? 0)}
            />
            <StatTile
              label={t('aiProxy.s287')}
              value={fmtNum(usageSummary?.cached_tokens ?? (usageSummary?.totals as Record<string, unknown>)?.cached_tokens ?? 0)}
              hint={usageSummary?.cache_hit_rate != null ? t('aiProxy.tpl.cacheHitRate', { pct: Math.round(Number(usageSummary.cache_hit_rate) * 100) }) : undefined}
            />
          </StatRow>

          <Card title={t('aiProxy.s288')}>
            {!usageLogs.length ? (
              <Empty label={t('aiProxy.s289')} />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>{t('aiProxy.s290')}</th>
                      <th>{t('aiProxy.s291')}</th>
                      <th>{t('aiProxy.s61')}</th>
                      <th>{t('aiProxy.s127')}</th>
                      <th>{t('aiProxy.s292')}</th>
                      <th>{t('aiProxy.s293')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {usageLogs.slice(0, 60).map((row, idx) => (
                      <tr key={idx}>
                        <td>{fmtTime(row.ts || row.timestamp || row.at)}</td>
                        <td><code>{String(row.model || '-')}</code></td>
                        <td>{String(row.account_label || row.account_id || '-')}</td>
                        <td><Badge tone={Number(row.status || 200) < 400 ? 'ok' : 'bad'}>{workbenchStatusLabel(row.status || 'ok')}</Badge></td>
                        <td>{fmtNum(row.input_tokens ?? 0)} / {fmtNum(row.output_tokens ?? 0)} / {fmtNum(row.cached_tokens ?? 0)}</td>
                        <td>{fmtNum(row.latency_ms ?? row.duration_ms ?? 0)} ms</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <Card title={t('aiProxy.s294')}>
            {!opLogs.length ? (
              <Empty label={t('aiProxy.s295')} />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>{t('aiProxy.s290')}</th>
                      <th>{t('aiProxy.s296')}</th>
                      <th>{t('aiProxy.s297')}</th>
                      <th>{t('aiProxy.s127')}</th>
                      <th>{t('aiProxy.s298')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {opLogs.slice(0, 60).map((op, idx) => (
                      <tr key={idx}>
                        <td>{fmtTime(op.ts || op.at || op.time)}</td>
                        <td>{String(op.category || '-')} · {String(op.action || '-')}</td>
                        <td>{String(op.target || '-')}</td>
                        <td><Badge tone={op.status === 'failed' ? 'bad' : 'ok'}>{workbenchStatusLabel(op.status || 'success')}</Badge></td>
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
            <span>🛡️ <strong>{t('aiProxy.s299')}</strong>{t('aiProxy.s300')}</span>
          </div>

          <Card
            title={t('aiProxy.s301')}
            subtitle={t('aiProxy.s302')}
          >
            <Stack gap={10}>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
                <Button
                  size="sm"
                  onClick={() => setSelectedCfIds(accountsList.map((a) => a.id))}
                >
                  {t('aiProxy.s303')}{accountsList.length})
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
                  {t('aiProxy.s304')}
                </Button>
                <Button size="sm" kind="ghost" onClick={() => setSelectedCfIds([])}>{t('aiProxy.s305')}</Button>
                <Button
                  size="sm"
                  kind="primary"
                  disabled={!selectedCfIds.length}
                  onClick={() => void handleBatchCfVerify()}
                >
                  {t('aiProxy.s306')}{selectedCfIds.length})
                </Button>
                {activeFlowId && (
                  <Button size="sm" kind="danger" onClick={() => void handleCancelCf()}>
                    {t('aiProxy.s307')}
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
            title={t('aiProxy.s308')}
            subtitle={t('aiProxy.s309')}
            actions={
              <div style={{ display: 'flex', gap: 8 }}>
                <Button size="sm" busy={busyUpdate} onClick={() => void handleCheckUpdate()}>{t('aiProxy.s310')}</Button>
                <Button size="sm" kind="primary" busy={busyUpdate} onClick={() => void handleInstallUpdate()}>{t('aiProxy.s311')}</Button>
              </div>
            }
          >
            <div className="aip-terminal">
              {versionInfo ? JSON.stringify(versionInfo, null, 2) : t('aiProxy.s312')}
            </div>
          </Card>

          <Card title={t('aiProxy.s313')}>
            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
              <Button size="sm" kind="primary" onClick={() => void handleSyncLlm()}>
                {t('aiProxy.s314')}
              </Button>
              <Button size="sm" onClick={() => setShowImportModal(true)}>
                {t('aiProxy.s315')}
              </Button>
            </div>
          </Card>
        </Stack>
      )}

      {/* ==================== 弹窗 ==================== */}
      {isAdmin && (
        <>
          <Modal open={showAddAcct} title={t('aiProxy.s316')} onClose={() => setShowAddAcct(false)}>
            <Stack gap={10}>
              <Field label={t('aiProxy.s317')}>
                <Input value={newAcctLabel} onChange={setNewAcctLabel} placeholder={t('aiProxy.s318')} />
              </Field>
              <Field label={t('aiProxy.s319')}>
                <Input value={newAcctSk} onChange={setNewAcctSk} placeholder="sk-ant-sid01-..." />
              </Field>
              <Field label={t('aiProxy.s320')}>
                <Input value={newAcctOrg} onChange={setNewAcctOrg} placeholder="xxxxxxxx-xxxx-..." />
              </Field>
              <Field label={t('aiProxy.s321')}>
                <Textarea value={newAcctCookie} onChange={setNewAcctCookie} rows={3} placeholder="sessionKey=...; cf_clearance=..." />
              </Field>
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <Button onClick={() => setShowAddAcct(false)}>{t('aiProxy.s322')}</Button>
                <Button kind="primary" onClick={() => void handleAddAccount()}>{t('aiProxy.s323')}</Button>
              </div>
            </Stack>
          </Modal>

          <Modal open={showBatchImport} title={t('aiProxy.s324')} onClose={() => setShowBatchImport(false)}>
            <Stack gap={10}>
              <Field label={t('aiProxy.s325')}>
                <Textarea value={batchText} onChange={setBatchText} rows={7} placeholder={t('aiProxy.s326')} />
              </Field>
              <Field label={t('aiProxy.s327')}>
                <Select<'update' | 'skip'>
                  value={batchConflict}
                  onChange={setBatchConflict}
                  options={[
                    { value: 'update', label: t('aiProxy.s328') },
                    { value: 'skip', label: t('aiProxy.s329') },
                  ]}
                />
              </Field>
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <Button onClick={() => setShowBatchImport(false)}>{t('aiProxy.s322')}</Button>
                <Button kind="primary" onClick={() => void handleBatchImport()}>{t('aiProxy.s330')}</Button>
              </div>
            </Stack>
          </Modal>

          <Modal open={showLookup} title={t('aiProxy.s331')} onClose={() => setShowLookup(false)}>
            <Stack gap={10}>
              <Field label="sessionKey">
                <Input value={lookupSk} onChange={setLookupSk} placeholder="sk-ant-sid01-..." />
              </Field>
              <Button kind="primary" size="sm" onClick={() => void handleLookup()}>{t('aiProxy.s332')}</Button>
              {lookupOut && <div className="aip-terminal">{lookupOut}</div>}
            </Stack>
          </Modal>

          <Modal open={Boolean(editAcct)} title={t('aiProxy.tpl.editAcctTitle', { name: editAcct?.label || editAcct?.id || '' })} onClose={() => setEditAcct(null)}>
            <Stack gap={10}>
              <Field label={t('aiProxy.s333')}>
                <Input value={editLabel} onChange={setEditLabel} />
              </Field>
              <Field label={t('workbenchUi.label.orgUuid')}>
                <Input value={editOrg} onChange={setEditOrg} />
              </Field>
              <Field label={t('aiProxy.s334')}>
                <Textarea value={editCookie} onChange={setEditCookie} rows={3} />
              </Field>
              <Field label={t('aiProxy.s335')}>
                <Input value={editUa} onChange={setEditUa} />
              </Field>
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <Button onClick={() => setEditAcct(null)}>{t('aiProxy.s322')}</Button>
                <Button
                  kind="primary"
                  onClick={async () => {
                    if (!isAdmin || !editAcct) return
                    const patch: Record<string, unknown> = { label: editLabel, org: editOrg }
                    if (editCookie.trim()) patch.cookie = editCookie.trim()
                    if (editUa.trim()) patch.ua = editUa.trim()
                    await handlePatchAccount(editAcct.id, patch, t('aiProxy.s336'))
                    setEditAcct(null)
                  }}
                >
                  {t('aiProxy.s337')}
                </Button>
              </div>
            </Stack>
          </Modal>
        </>
      )}

      {tab === 'history' && (
        <ProxyTaskHistoryPanel
          provider="claude"
          title={t('aiProxy.s133')}
          subtitle={t('aiProxy.s338')}
        />
      )}

      {isAdmin && (
        <Modal open={showImportModal} title={t('aiProxy.s339')} onClose={() => setShowImportModal(false)}>
          <Stack gap={10}>
            <div className="muted" style={{ fontSize: 12.5 }}>
              {t('aiProxy.s340')} <code>accounts.json</code> {t('aiProxy.s341')} <code>config.json</code> {t('aiProxy.s342')}
            </div>
            <Field label={t('aiProxy.s343')}>
              <Input value={importDir} onChange={setImportDir} placeholder="/path/to/claude-free-proxy" />
            </Field>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <Button onClick={() => setShowImportModal(false)}>{t('aiProxy.s322')}</Button>
              <Button kind="primary" busy={busyImport} disabled={!importDir.trim()} onClick={() => void handleImportLocal()}>{t('aiProxy.s344')}</Button>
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
      title={showDetails ? t('aiProxy.s345') : t('aiProxy.s346')}
      desc={
        showDetails
          ? t('aiProxy.s347')
          : t('aiProxy.s348')
      }
    >
      {body}
    </Page>
  )
}
