import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { t, useLang } from '../i18n'
import { workbenchStatusLabel } from '../i18n/workbenchUi'
import { api, getConsoleToken } from '../api'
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

type MistralTab = 'chat' | 'pool' | 'usage' | 'history' | 'admin_register' | 'admin_assets' | 'admin_mcp'
type MistralGuideStep = 'pool' | 'service' | 'chat' | 'usage' | 'history'

interface MistralStatus {
  running: boolean
  proxy_running: boolean
  gui_running: boolean
  proxy_pid?: number | null
  gui_pid?: number | null
  host: string
  proxy_port: number
  gui_port: number
  base_url: string
  mcp_url: string
  data_dir: string
  runtime_ready: boolean
  accounts_count: number
  pro_accounts_count: number
  proxy_last_error?: string
  gui_last_error?: string
  proxy_logs_tail?: string[]
  gui_logs_tail?: string[]
  is_admin?: boolean
}

interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  reasoning?: string
}

interface MistralAccount {
  email: string
  pro?: boolean
  pro_plan?: string
  valid?: boolean
  in_pool?: boolean
  card_last4?: string
  cardLast4?: string | null
  registered_at?: string
  pro_checked_at?: string
  last_error?: string
  last_error_summary?: string
  last_error_raw?: string
  status?: string
  budget?: { usage_percentage?: number; initial_budget?: number; currency?: string } | null
}

interface TaskItem {
  id: string
  action: string
  status: string
  exitCode?: number | null
  startedAt?: string
  endedAt?: string | null
}

function authStreamHeaders(): Record<string, string> {
  const h: Record<string, string> = { 'Content-Type': 'application/json' }
  const tok = getConsoleToken()
  if (tok) h['X-Console-Token'] = tok
  const dfp = getDeviceFingerprint()
  if (dfp) h['X-Device-Fingerprint'] = dfp
  return h
}

function summarizeMistralError(raw?: string): string {
  const text = (raw || '').trim()
  if (!text) return ''
  const lower = text.toLowerCase()
  if (/\b429\b/.test(text) || lower.includes('rate_limit') || lower.includes('exceeded')) {
    return t('aiProxy.s624')
  }
  if (/\b401\b/.test(text) || lower.includes('unauthorized') || lower.includes('invalid')) {
    return t('aiProxy.s625')
  }
  if (/\b402\b/.test(text) || lower.includes('budget') || lower.includes('quota') || lower.includes('exhausted')) {
    return t('aiProxy.s626')
  }
  if (/\b403\b/.test(text) || lower.includes('forbidden')) {
    return t('aiProxy.s627')
  }
  if (/\b(408|502|503|504)\b/.test(text) || lower.includes('timeout')) {
    return t('aiProxy.s628')
  }
  if (text.includes('{') || text.includes('}')) {
    return t('aiProxy.s629')
  }
  return text.length > 96 ? `${text.slice(0, 96)}…` : text
}

function errMsg(e: unknown): string {
  if (e instanceof Error) return e.message
  return String(e)
}

function cliActionLabel(action: string): string {
  switch (action) {
    case 'batch': return t('aiProxy.s778')
    case 'pipeline': return t('aiProxy.s779')
    case 'login': return t('aiProxy.s780')
    case 'procheck': return t('aiProxy.s781')
    case 'inspect': return t('aiProxy.s782')
    case 'retest': return t('aiProxy.s783')
    case 'vibelogin': return t('aiProxy.s784')
    default: return action
  }
}

export default function MistralProxyWorkbench(props: { embedded?: boolean }) {
  const lang = useLang()
  const { user } = useAuth()
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()
  const [tab, setTab] = useState<MistralTab>('chat')
  const [guideStep, setGuideStep] = useState<MistralGuideStep>('pool')
  const initialGuidedRef = useRef(false)
  const userPickedTabRef = useRef(false)
  const heroRef = useRef<HTMLDivElement | null>(null)
  const [status, setStatus] = useState<MistralStatus | null>(null)
  const [proxyPortInput, setProxyPortInput] = useState('8799')
  const [guiPortInput, setGuiPortInput] = useState('8790')
  const [busySvc, setBusySvc] = useState(false)
  const [showLogs, setShowLogs] = useState(false)
  const [err, setErr] = useState<unknown>(null)
  const [toast, setToast] = useState('')

  // Models & Chat playground
  const [models, setModels] = useState<string[]>([
    'mistral-large-4-0',
    'mistral-medium-latest',
    'mistral-small-latest',
    'zai-glm-5-3',
    'deepseek-v4.1-flash',
  ])
  const [selectedModel, setSelectedModel] = useState('mistral-large-4-0')
  const [systemPrompt, setSystemPrompt] = useState(() =>
    readSessionDraft<{ promptInput: string; systemPrompt: string }>(user?.id, 'proxy.mistral.draft', {
      promptInput: '',
      systemPrompt: '',
    }).systemPrompt,
  )
  const [reasoningEffort, setReasoningEffort] = useState<'' | 'low' | 'medium' | 'high'>('')
  const [imageUrl, setImageUrl] = useState('')
  const [streamOn, setStreamOn] = useState(true)
  const [webSearchOn, setWebSearchOn] = useState(true)
  const [searchQuery, setSearchQuery] = useState('')
  const [searchOut, setSearchOut] = useState('')
  const [busySearch, setBusySearch] = useState(false)
  const [temperature, setTemperature] = useState('0.6')
  const [maxTokens, setMaxTokens] = useState('2048')
  const [promptInput, setPromptInput] = useState(() =>
    readSessionDraft<{ promptInput: string; systemPrompt: string }>(user?.id, 'proxy.mistral.draft', {
      promptInput: '',
      systemPrompt: '',
    }).promptInput,
  )
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [sending, setSending] = useState(false)
  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    const saved = readSessionDraft<{ promptInput: string; systemPrompt: string }>(user?.id, 'proxy.mistral.draft', {
      promptInput: '',
      systemPrompt: '',
    })
    setPromptInput(saved.promptInput)
    setSystemPrompt(saved.systemPrompt)
  }, [user?.id])

  useEffect(() => {
    writeSessionDraft(user?.id, 'proxy.mistral.draft', { promptInput, systemPrompt })
  }, [user?.id, promptInput, systemPrompt])

  // Pool, Accounts, Key, Profile, Vibe, Inspect
  const [accounts, setAccounts] = useState<MistralAccount[]>([])
  const [poolLoaded, setPoolLoaded] = useState(false)
  const [poolSnap, setPoolSnap] = useState<Record<string, unknown> | null>(null)
  const [strategy, setStrategy] = useState<'round-robin' | 'pro-first'>('round-robin')
  const [clientProfile, setClientProfile] = useState<'web' | 'desktop'>('web')
  const [proxyKey, setProxyKey] = useState('')
  const [customKeyInput, setCustomKeyInput] = useState('')
  const [vibeInfo, setVibeInfo] = useState<Record<string, unknown> | null>(null)
  const [inspectReport, setInspectReport] = useState<Record<string, unknown> | null>(null)
  const [loadingPool, setLoadingPool] = useState(false)
  const [showAcctImport, setShowAcctImport] = useState(false)
  const [importAcctText, setImportAcctText] = useState('')

  // Usage
  const [usageData, setUsageData] = useState<{ file?: Record<string, unknown>; live?: Record<string, unknown> } | null>(null)
  const [loadingUsage, setLoadingUsage] = useState(false)

  // Admin: Register & Pipeline & Tasks & Configs & Logs
  const [regMode, setRegMode] = useState<'auto' | 'pro' | 'free' | 'upgrade'>('auto')
  const [regCount, setRegCount] = useState('1')
  const [regConc, setRegConc] = useState('1')
  const [regJobs, setRegJobs] = useState<Record<string, unknown>[]>([])

  const [runAction, setRunAction] = useState<'batch' | 'pipeline' | 'login' | 'procheck' | 'inspect' | 'retest' | 'vibelogin'>('batch')
  const [runCount, setRunCount] = useState('3')
  const [runConc, setRunConc] = useState('2')
  const [runPromo, setRunPromo] = useState('MISTRALVIBE')
  const [runProxy, setRunProxy] = useState('')
  const [runSkipCard, setRunSkipCard] = useState(false)
  const [runSkipAddress, setRunSkipAddress] = useState(false)
  const [runSkipRedeem, setRunSkipRedeem] = useState(false)
  const [runDryRun, setRunDryRun] = useState(false)
  const [runEmail, setRunEmail] = useState('')
  const [runConfig, setRunConfig] = useState('')
  const [tasks, setTasks] = useState<TaskItem[]>([])
  const [streamTaskId, setStreamTaskId] = useState('')
  const [streamLines, setStreamLines] = useState<string[]>([])
  const [streamStatus, setStreamStatus] = useState('')
  const taskStreamAbortRef = useRef<AbortController | null>(null)

  const [configs, setConfigs] = useState<{ file: string; email?: string }[]>([])
  const [selectedCfgFile, setSelectedCfgFile] = useState('')
  const [cfgFirst, setCfgFirst] = useState('')
  const [cfgLast, setCfgLast] = useState('')
  const [cfgPromo, setCfgPromo] = useState('MISTRALVIBE')
  const [cfgCardNum, setCfgCardNum] = useState('')
  const [cfgCardMonth, setCfgCardMonth] = useState('')
  const [cfgCardYear, setCfgCardYear] = useState('')
  const [cfgCardCvc, setCfgCardCvc] = useState('')

  const [batchResults, setBatchResults] = useState<Record<string, unknown> | null>(null)
  const [batchLogs, setBatchLogs] = useState<{ name: string; size: number; mtime: string }[]>([])
  const [logContent, setLogContent] = useState('')
  const [activeLogName, setActiveLogName] = useState('')

  // Admin: Cards & Temp Mail Tokens
  const [cardsText, setCardsText] = useState('')
  const [cardsMeta, setCardsMeta] = useState<Record<string, unknown> | null>(null)
  const [tokensText, setTokensText] = useState('')
  const [tokensMeta, setTokensMeta] = useState<Record<string, unknown> | null>(null)
  const [tokensTestOut, setTokensTestOut] = useState('')
  const [busyAssets, setBusyAssets] = useState(false)

  // Admin: Local FS MCP
  const [mcpSessionId, setMcpSessionId] = useState('')
  const [mcpTools, setMcpTools] = useState<{ name: string; description?: string; inputSchema?: unknown }[]>([])
  const [mcpSelectedTool, setMcpSelectedTool] = useState('list_dir')
  const [mcpArgsJson, setMcpArgsJson] = useState('{"path": "."}')
  const [mcpOutput, setMcpOutput] = useState('')
  const [busyMcp, setBusyMcp] = useState(false)

  // Admin: Local import modal
  const [showLocalImport, setShowLocalImport] = useState(false)
  const [localImportDir, setLocalImportDir] = useState('')
  const [busyLocalImport, setBusyLocalImport] = useState(false)

  const notify = useCallback((msg: string) => {
    setToast(msg)
    window.setTimeout(() => setToast((cur) => (cur === msg ? '' : cur)), 4500)
  }, [])

  const loadStatus = useCallback(async () => {
    try {
      const res = await api.get<MistralStatus>('/api/ai_proxies/mistral/status')
      setStatus(res)
      if (res.proxy_port) setProxyPortInput(String(res.proxy_port))
      if (res.gui_port) setGuiPortInput(String(res.gui_port))
    } catch (e) {
      setErr(e)
    }
  }, [])

  const loadModelsAndKey = useCallback(async () => {
    try {
      const [m, k] = await Promise.all([
        api.get<{ data?: { id: string }[] }>('/api/ai_proxies/mistral/v1/models').catch(() => null),
        isAdmin
          ? api.get<{ key?: string }>('/api/ai_proxies/mistral/proxy/key').catch(() => null)
          : Promise.resolve(null),
      ])
      if (m?.data?.length) {
        const ids = m.data.map((x) => x.id).filter(Boolean)
        if (ids.length) {
          setModels(ids)
          setSelectedModel((cur) => (ids.includes(cur) ? cur : ids[0]))
        }
      }
      if (isAdmin && k?.key) {
        setProxyKey(k.key)
        setCustomKeyInput(k.key)
      }
    } catch {
      /* ignore when stopped */
    }
  }, [isAdmin])

  const loadPoolAndAccounts = useCallback(async () => {
    setLoadingPool(true)
    try {
      const [ac, pl, st, pr, ky, vb, ir] = await Promise.all([
        api.get<{ accounts?: MistralAccount[] }>('/api/ai_proxies/mistral/accounts'),
        api.get<Record<string, unknown>>('/api/ai_proxies/mistral/pool').catch(() => null),
        api.get<{ strategy?: string }>('/api/ai_proxies/mistral/pool/strategy').catch(() => null),
        api.get<{ profile?: string }>('/api/ai_proxies/mistral/proxy/profile').catch(() => null),
        isAdmin
          ? api.get<{ key?: string }>('/api/ai_proxies/mistral/proxy/key').catch(() => null)
          : Promise.resolve(null),
        isAdmin
          ? api.get<Record<string, unknown>>('/api/ai_proxies/mistral/vibe').catch(() => null)
          : Promise.resolve(null),
        api.get<{ data?: Record<string, unknown> }>('/api/ai_proxies/mistral/inspect/report').catch(() => null),
      ])
      setAccounts(ac.accounts || [])
      setPoolLoaded(true)
      setPoolSnap(pl)
      if (st?.strategy === 'pro-first' || st?.strategy === 'round-robin') setStrategy(st.strategy)
      if (pr?.profile === 'desktop' || pr?.profile === 'web') setClientProfile(pr.profile)
      if (isAdmin && ky?.key) {
        setProxyKey(ky.key)
        setCustomKeyInput(ky.key)
      }
      setVibeInfo(isAdmin ? vb : null)
      setInspectReport(ir?.data || null)
    } catch (e) {
      setErr(e)
    } finally {
      setLoadingPool(false)
    }
  }, [isAdmin])

  const loadUsage = useCallback(async () => {
    setLoadingUsage(true)
    try {
      const res = await api.get<{ file?: Record<string, unknown>; live?: Record<string, unknown> }>('/api/ai_proxies/mistral/usage')
      setUsageData(res)
    } catch (e) {
      setErr(e)
    } finally {
      setLoadingUsage(false)
    }
  }, [])

  const loadAdminRegister = useCallback(async () => {
    if (!isAdmin) return
    try {
      const [rj, tk, cf, rs, lg] = await Promise.all([
        api.get<{ jobs?: Record<string, unknown>[] }>('/api/ai_proxies/mistral/admin/register').catch(() => ({ jobs: [] })),
        api.get<{ tasks?: TaskItem[] }>('/api/ai_proxies/mistral/admin/tasks').catch(() => ({ tasks: [] })),
        api.get<{ configs?: { file: string; email?: string }[] }>('/api/ai_proxies/mistral/admin/configs').catch(() => ({ configs: [] })),
        api.get<{ data?: Record<string, unknown> }>('/api/ai_proxies/mistral/admin/results').catch(() => ({ data: undefined })),
        api.get<{ logs?: { name: string; size: number; mtime: string }[] }>('/api/ai_proxies/mistral/admin/logs').catch(() => ({ logs: [] })),
      ])
      setRegJobs(rj.jobs || [])
      setTasks(tk.tasks || [])
      const list = cf.configs || []
      setConfigs(list)
      if (list.length && !runConfig) setRunConfig(list[0].file)
      if (list.length && !selectedCfgFile) setSelectedCfgFile(list[0].file)
      setBatchResults(rs.data || null)
      setBatchLogs(lg.logs || [])
    } catch (e) {
      setErr(e)
    }
  }, [isAdmin, runConfig, selectedCfgFile])

  const loadAdminAssets = useCallback(async () => {
    if (!isAdmin) return
    setBusyAssets(true)
    try {
      const [c, t] = await Promise.all([
        api.get<Record<string, unknown>>('/api/ai_proxies/mistral/admin/cards'),
        api.get<Record<string, unknown>>('/api/ai_proxies/mistral/admin/mail/tokens'),
      ])
      setCardsMeta(c)
      setCardsText(String(c.content || ''))
      setTokensMeta(t)
      setTokensText(String(t.content || ''))
    } catch (e) {
      setErr(e)
    } finally {
      setBusyAssets(false)
    }
  }, [isAdmin])

  useEffect(() => {
    void loadStatus()
  }, [loadStatus])

  useEffect(() => {
    if (!status?.running) return
    if (tab === 'chat') void loadModelsAndKey()
    if (tab === 'pool') void loadPoolAndAccounts()
    if (tab === 'usage') void loadUsage()
    if (tab === 'admin_register' && isAdmin) void loadAdminRegister()
    if (tab === 'admin_assets' && isAdmin) void loadAdminAssets()
  }, [tab, status?.running, isAdmin, loadModelsAndKey, loadPoolAndAccounts, loadUsage, loadAdminRegister, loadAdminAssets])

  // Non-admin or Simple View safety: never stay on admin tabs
  useEffect(() => {
    if ((!isAdmin || !showDetails) && (tab === 'admin_register' || tab === 'admin_assets' || tab === 'admin_mcp')) {
      setTab('chat')
    }
  }, [isAdmin, showDetails, tab])

  // 首次状态加载后一次性高亮下一步待完成环节，不劫持用户后续手动切换
  useEffect(() => {
    if (!status || initialGuidedRef.current || userPickedTabRef.current) return
    initialGuidedRef.current = true
    const ready = Boolean((status.proxy_running && status.gui_running) || status.proxy_running)
    if ((status.accounts_count ?? 0) === 0) {
      setGuideStep('pool')
      setTab('pool')
    } else if (!ready) {
      setGuideStep('service')
    } else {
      setGuideStep('chat')
    }
  }, [status])

  // Load config detail when selectedCfgFile changes
  useEffect(() => {
    if (!isAdmin || !selectedCfgFile || !status?.gui_running) return
    void api
      .get<{ config?: { first?: string; last?: string; promo_code?: string; card?: { number?: string; exp_month?: string; exp_year?: string; cvc?: string } } }>(
        '/api/ai_proxies/mistral/admin/config/detail',
        { file: selectedCfgFile },
      )
      .then((res) => {
        const c = res.config || {}
        setCfgFirst(c.first || '')
        setCfgLast(c.last || '')
        setCfgPromo(c.promo_code || 'MISTRALVIBE')
        setCfgCardNum('')
        setCfgCardMonth(c.card?.exp_month || '')
        setCfgCardYear(c.card?.exp_year || '')
        setCfgCardCvc(c.card?.cvc || '')
      })
      .catch(() => {})
  }, [isAdmin, selectedCfgFile, status?.gui_running])

  const controlService = async (act: 'start' | 'stop' | 'restart') => {
    if ((act === 'stop' || act === 'restart') && !isAdmin) return
    setBusySvc(true)
    setErr(null)
    try {
      const payload =
        act === 'stop' || !isAdmin
          ? {}
          : {
              proxy_port: Number(proxyPortInput) || 8799,
              gui_port: Number(guiPortInput) || 8790,
            }
      const res = await api.post<MistralStatus>(`/api/ai_proxies/mistral/${act}`, payload, undefined, 35000)
      setStatus(res)
      notify(act === 'stop' ? t('aiProxy.s630') : t('aiProxy.tpl.mistralDualReady', { proxyPort: res.proxy_port, guiPort: res.gui_port }))
      if (act !== 'stop') void loadModelsAndKey()
    } catch (e) {
      setErr(e)
    } finally {
      setBusySvc(false)
    }
  }

  const handleReloadPool = async () => {
    if (!isAdmin) return
    setErr(null)
    try {
      await api.post('/api/ai_proxies/mistral/pool/reload', {})
      notify(t('aiProxy.s631'))
      void loadPoolAndAccounts()
    } catch (e) {
      setErr(e)
    }
  }

  const handleSyncLlm = async () => {
    if (!isAdmin) return
    setErr(null)
    try {
      const res = await api.post<{ provider_id: string; added_models?: string[] }>(
        '/api/ai_proxies/mistral/admin/sync-llm',
        {},
      )
      notify(t('aiProxy.tpl.syncedLlmAdded', { providerId: res.provider_id, count: (res.added_models || []).length }))
    } catch (e) {
      setErr(e)
    }
  }

  const handleImportLocal = async () => {
    if (!isAdmin) return
    setBusyLocalImport(true)
    setErr(null)
    try {
      const res = await api.post<{ copied: string[] }>(
        '/api/ai_proxies/mistral/admin/import-local',
        { source_dir: localImportDir.trim() },
      )
      setShowLocalImport(false)
      notify(t('aiProxy.tpl.migratedFiles', { files: (res.copied || []).join(', ') || t('aiProxy.tpl.noMatchedFiles') }))
      void loadStatus()
      if (status?.running) void loadPoolAndAccounts()
    } catch (e) {
      setErr(e)
    } finally {
      setBusyLocalImport(false)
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

    let effectiveSystem = systemPrompt.trim()
    if (webSearchOn) {
      try {
        const sr = await api.post<{ results?: { title?: string; url?: string; snippet?: string }[] }>(
          '/api/ai_proxies/mistral/v1/tools/search',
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
            t('aiProxy.s632'),
            ctxBlock,
          ]
            .filter(Boolean)
            .join('\n\n')
        }
      } catch {
        /* 联网失败不阻断普通对话 */
      }
    }

    const apiMessages: Record<string, unknown>[] = []
    if (effectiveSystem) apiMessages.push({ role: 'system', content: effectiveSystem })
    for (let i = 0; i < nextHistory.length; i++) {
      const m = nextHistory[i]
      if (i === nextHistory.length - 1 && imageUrl.trim()) {
        apiMessages.push({
          role: 'user',
          content: [
            { type: 'text', text: m.content },
            { type: 'image_url', image_url: { url: imageUrl.trim() } },
          ],
        })
      } else {
        apiMessages.push({ role: m.role, content: m.content })
      }
    }

    const payload: Record<string, unknown> = {
      model: selectedModel,
      messages: apiMessages,
      temperature: Number(temperature) || 0.6,
      max_tokens: Number(maxTokens) || 2048,
      stream: streamOn,
    }
    if (reasoningEffort) payload.reasoning_effort = reasoningEffort

    try {
      if (!streamOn) {
        const res = await api.post<Record<string, unknown>>(
          '/api/ai_proxies/mistral/v1/chat/completions',
          payload,
          undefined,
          240000,
        )
        const ch = ((res.choices as Record<string, unknown>[]) || [])[0]
        const msg = (ch?.message as Record<string, unknown>) || {}
        setMessages((prev) => {
          const copy = [...prev]
          copy[copy.length - 1] = {
            role: 'assistant',
            content: String(msg.content || JSON.stringify(res, null, 2)),
            reasoning: String(msg.reasoning_content || ''),
          }
          return copy
        })
      } else {
        const ctl = new AbortController()
        abortRef.current = ctl
        const resp = await fetch('/api/ai_proxies/mistral/v1/chat/completions', {
          method: 'POST',
          headers: authStreamHeaders(),
          body: JSON.stringify(payload),
          signal: ctl.signal,
        })
        if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}: ${await resp.text()}`)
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
                  accText += t('aiProxy.tpl.streamErrLine', { msg: JSON.stringify(ev.error) })
                }
                const choice = ((ev.choices as Record<string, unknown>[]) || [])[0]
                const delta = choice?.delta as Record<string, unknown> | undefined
                if (delta?.content) accText += String(delta.content)
                if (delta?.reasoning_content) accReason += String(delta.reasoning_content)
                batcher.schedule({ content: accText, reasoning: accReason })
              } catch {
                /* ignore */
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
          copy[copy.length - 1] = { role: 'assistant', content: t('aiProxy.tpl.reqFailedMsg', { msg: errMsg(e) }) }
          return copy
        })
      }
    } finally {
      abortRef.current = null
      setSending(false)
    }
  }

  // -------------------- Pool & Key & Profile Actions --------------------
  const handleSaveStrategy = async (next: 'round-robin' | 'pro-first') => {
    if (!isAdmin) return
    setErr(null)
    try {
      await api.post('/api/ai_proxies/mistral/pool/strategy', { strategy: next })
      setStrategy(next)
      notify(t('aiProxy.tpl.strategySwitched', { strategy: next }))
      void loadPoolAndAccounts()
    } catch (e) {
      setErr(e)
    }
  }

  const handleSaveProfile = async (next: 'web' | 'desktop') => {
    if (!isAdmin) return
    setErr(null)
    try {
      await api.post('/api/ai_proxies/mistral/proxy/profile', { profile: next })
      setClientProfile(next)
      notify(t('aiProxy.tpl.profileSwitched', { profile: next === 'desktop' ? 'LeChat-Desktop' : t('aiProxy.tpl.webBrowser') }))
    } catch (e) {
      setErr(e)
    }
  }

  const handleSaveKey = async (generate: boolean) => {
    if (!isAdmin) return
    setErr(null)
    try {
      const res = await api.post<{ key?: string }>('/api/ai_proxies/mistral/proxy/key', {
        key: generate ? '' : customKeyInput.trim(),
        generate,
      })
      if (res.key) {
        setProxyKey(res.key)
        setCustomKeyInput(res.key)
      }
      notify(generate ? t('aiProxy.s633') : t('aiProxy.s634'))
    } catch (e) {
      setErr(e)
    }
  }

  const handleImportAccounts = async () => {
    if (!isAdmin || !importAcctText.trim()) return
    setErr(null)
    try {
      const res = await api.post<{ added?: number; updated?: number; total?: number }>(
        '/api/ai_proxies/mistral/accounts/import',
        { text: importAcctText },
      )
      setShowAcctImport(false)
      setImportAcctText('')
      notify(t('aiProxy.tpl.mistralImportDone', { added: res.added ?? 0, updated: res.updated ?? 0, total: res.total ?? 0 }))
      void loadPoolAndAccounts()
    } catch (e) {
      setErr(e)
    }
  }

  // -------------------- Admin: Register & Tasks & Stream --------------------
  const handleStartPoolRegister = async () => {
    if (!isAdmin) return
    setErr(null)
    try {
      await api.post(
        '/api/ai_proxies/mistral/admin/register',
        {
          mode: regMode,
          count: Number(regCount) || 1,
          concurrency: Number(regConc) || 1,
        },
        undefined,
        60000,
      )
      notify(t('aiProxy.tpl.autoRegStarted', { mode: regMode, count: regCount }))
      void loadAdminRegister()
    } catch (e) {
      setErr(e)
    }
  }

  const handleStopPoolRegister = async (id: string) => {
    if (!isAdmin) return
    setErr(null)
    try {
      await api.post(`/api/ai_proxies/mistral/admin/register/${encodeURIComponent(id)}/stop`, {})
      notify(t('aiProxy.tpl.autoRegStopped', { id }))
      void loadAdminRegister()
    } catch (e) {
      setErr(e)
    }
  }

  const openTaskStream = useCallback((taskId: string) => {
    if (!isAdmin) return
    taskStreamAbortRef.current?.abort()
    setStreamTaskId(taskId)
    setStreamLines([])
    setStreamStatus('connecting')
    const ctl = new AbortController()
    taskStreamAbortRef.current = ctl

    void (async () => {
      try {
        const headers: Record<string, string> = {}
        const tok = getConsoleToken()
        if (tok) headers['X-Console-Token'] = tok
        const dfp = getDeviceFingerprint()
        if (dfp) headers['X-Device-Fingerprint'] = dfp
        const resp = await fetch(`/api/ai_proxies/mistral/admin/tasks/${encodeURIComponent(taskId)}/stream`, {
          method: 'GET',
          headers,
          signal: ctl.signal,
        })
        if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`)
        const reader = resp.body.getReader()
        const dec = new TextDecoder()
        let buf = ''
        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          buf += dec.decode(value, { stream: true })
          const lines = buf.split(/\r?\n/)
          buf = lines.pop() || ''
          for (const line of lines) {
            if (!line.startsWith('data:')) continue
            const raw = line.slice(5).trim()
            if (!raw) continue
            try {
              const ev = JSON.parse(raw) as { type?: string; lines?: string[]; text?: string; status?: string }
              if (ev.type === 'init') {
                setStreamLines(ev.lines || [])
                setStreamStatus(ev.status || 'running')
              } else if (ev.type === 'line' && ev.text !== undefined) {
                setStreamLines((prev) => [...prev.slice(-1500), ev.text!])
              } else if (ev.type === 'status') {
                setStreamStatus(ev.status || 'done')
                void loadAdminRegister()
              }
            } catch {
              /* ignore */
            }
          }
        }
      } catch (e) {
        if ((e as { name?: string })?.name !== 'AbortError') {
          setStreamStatus(t('aiProxy.tpl.connDropped', { msg: errMsg(e) }))
        }
      }
    })()
  }, [isAdmin, loadAdminRegister])

  useEffect(() => () => { taskStreamAbortRef.current?.abort() }, [])

  const handleRunCliTask = async () => {
    if (!isAdmin) return
    setErr(null)
    try {
      const params: Record<string, unknown> = {
        count: Number(runCount) || 3,
        concurrency: Number(runConc) || 2,
        promo: runPromo.trim() || 'MISTRALVIBE',
        proxy: runProxy.trim() || undefined,
        skipCard: runSkipCard,
        skipAddress: runSkipAddress,
        skipRedeem: runSkipRedeem,
        dryRun: runDryRun,
        email: runEmail.trim() || undefined,
        config: runConfig || undefined,
        scope: runEmail.trim() ? 'account' : 'all',
      }
      const res = await api.post<{ taskId?: string }>('/api/ai_proxies/mistral/admin/run', {
        action: runAction,
        params,
      })
      notify(t('aiProxy.tpl.cliTaskStarted', { action: runAction, taskId: res.taskId || '' }))
      void loadAdminRegister()
      if (res.taskId) openTaskStream(res.taskId)
    } catch (e) {
      setErr(e)
    }
  }

  const handleStopCliTask = async (id: string) => {
    if (!isAdmin) return
    setErr(null)
    try {
      await api.post(`/api/ai_proxies/mistral/admin/tasks/${encodeURIComponent(id)}/stop`, {})
      notify(t('aiProxy.tpl.cliTaskStopped', { id }))
      void loadAdminRegister()
    } catch (e) {
      setErr(e)
    }
  }

  const handleSaveConfig = async () => {
    if (!isAdmin || !selectedCfgFile) return
    setErr(null)
    try {
      const patch: Record<string, unknown> = {
        first: cfgFirst,
        last: cfgLast,
        promo_code: cfgPromo,
      }
      if (cfgCardNum.trim()) {
        patch.card = {
          number: cfgCardNum.trim(),
          exp_month: cfgCardMonth.trim(),
          exp_year: cfgCardYear.trim(),
          cvc: cfgCardCvc.trim(),
        }
      }
      await api.post('/api/ai_proxies/mistral/admin/config/save', { file: selectedCfgFile, patch })
      notify(t('aiProxy.tpl.cfgFileSaved', { file: selectedCfgFile }))
    } catch (e) {
      setErr(e)
    }
  }

  const handleOpenBatchLog = async (name: string) => {
    if (!isAdmin) return
    setErr(null)
    try {
      const res = await api.get<{ content?: string }>(`/api/ai_proxies/mistral/admin/logs/${encodeURIComponent(name)}`)
      setActiveLogName(name)
      setLogContent(res.content || '')
    } catch (e) {
      setErr(e)
    }
  }

  // -------------------- Admin: Cards & Mail Tokens --------------------
  const handleSaveCards = async () => {
    if (!isAdmin) return
    setBusyAssets(true)
    setErr(null)
    try {
      const res = await api.post<{ valid?: number; invalid?: number; dup?: number; content?: string }>(
        '/api/ai_proxies/mistral/admin/cards',
        { text: cardsText },
      )
      if (res.content !== undefined) setCardsText(res.content)
      notify(t('aiProxy.tpl.cardsSaved', { valid: res.valid ?? 0, invalid: res.invalid ?? 0, dup: res.dup ?? 0 }))
      void loadAdminAssets()
    } catch (e) {
      setErr(e)
    } finally {
      setBusyAssets(false)
    }
  }

  const handleSaveTokens = async () => {
    if (!isAdmin) return
    setBusyAssets(true)
    setErr(null)
    try {
      const res = await api.post<{ saved?: number; content?: string }>(
        '/api/ai_proxies/mistral/admin/mail/tokens',
        { content: tokensText },
      )
      if (res.content !== undefined) setTokensText(res.content)
      notify(t('aiProxy.tpl.feimaoSaved', { count: res.saved ?? 0 }))
      void loadAdminAssets()
    } catch (e) {
      setErr(e)
    } finally {
      setBusyAssets(false)
    }
  }

  const handleTestTokens = async () => {
    if (!isAdmin) return
    setBusyAssets(true)
    setErr(null)
    try {
      const res = await api.post<unknown>('/api/ai_proxies/mistral/admin/mail/tokens/test', {}, undefined, 60000)
      setTokensTestOut(JSON.stringify(res, null, 2))
      notify(t('aiProxy.s635'))
    } catch (e) {
      setErr(e)
    } finally {
      setBusyAssets(false)
    }
  }

  // -------------------- Admin: Local FS MCP --------------------
  const callMcp = async (method: string, params: Record<string, unknown>) => {
    if (!isAdmin) return
    setBusyMcp(true)
    setErr(null)
    const ctl = new AbortController()
    const timer = window.setTimeout(() => ctl.abort(), 60000)
    try {
      const headers = authStreamHeaders()
      headers.Accept = 'application/json, text/event-stream'
      if (mcpSessionId) headers['Mcp-Session-Id'] = mcpSessionId
      const resp = await fetch('/api/ai_proxies/mistral/admin/mcp', {
        method: 'POST',
        headers,
        body: JSON.stringify({
          jsonrpc: '2.0',
          id: Date.now(),
          method,
          params,
        }),
        signal: ctl.signal,
      })
      const sid = resp.headers.get('mcp-session-id')
      if (sid) setMcpSessionId(sid)
      const txt = await resp.text()
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}: ${txt.slice(0, 300) || resp.statusText}`)
      }
      setMcpOutput(txt)
      if (method === 'tools/list') {
        try {
          const parsed = JSON.parse(txt) as { result?: { tools?: { name: string; description?: string; inputSchema?: unknown }[] } }
          const list = parsed.result?.tools || []
          if (list.length) {
            setMcpTools(list)
            setMcpSelectedTool(list[0].name)
          }
        } catch {
          /* ignore */
        }
      }
    } catch (e) {
      if ((e as { name?: string })?.name === 'AbortError') {
        setErr(new Error(t('aiProxy.s636')))
      } else {
        setErr(e)
      }
    } finally {
      window.clearTimeout(timer)
      setBusyMcp(false)
    }
  }

  const enginesReady = Boolean((status?.proxy_running && status?.gui_running) || status?.proxy_running)
  const accountsCount = poolLoaded ? accounts.length : (status?.accounts_count ?? 0)
  const usageCount = useMemo(() => {
    const fileTotal = usageData?.file?.total as Record<string, unknown> | undefined
    const liveTotal = usageData?.live?.total as Record<string, unknown> | undefined
    const fileTotals = usageData?.file?.totals as Record<string, unknown> | undefined
    const fileToday = usageData?.file?.today as Record<string, unknown> | undefined
    const liveToday = usageData?.live?.today as Record<string, unknown> | undefined
    return Number(
      fileTotal?.requests ??
      liveTotal?.requests ??
      fileTotals?.requests ??
      fileToday?.requests ??
      liveToday?.requests ??
      0,
    )
  }, [usageData])

  const handleTabChange = useCallback((nextTab: MistralTab) => {
    userPickedTabRef.current = true
    setTab(nextTab)
    if (nextTab === 'pool') setGuideStep('pool')
    else if (nextTab === 'usage') setGuideStep('usage')
    else if (nextTab === 'history') setGuideStep('history')
    else if (nextTab === 'chat') setGuideStep(enginesReady ? 'chat' : (accountsCount > 0 ? 'service' : 'pool'))
    else setGuideStep('pool')
  }, [enginesReady, accountsCount])

  const handleGuideStepChange = useCallback((step: MistralGuideStep) => {
    userPickedTabRef.current = true
    if (step === 'service') {
      setGuideStep('service')
      if (accountsCount === 0) {
        setTab('pool')
        setGuideStep('pool')
        notify(t('aiProxy.s637'))
      } else if (!enginesReady) {
        heroRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
        notify(t('aiProxy.s638'))
      } else {
        setTab('chat')
      }
      return
    }
    setGuideStep(step)
    setTab(step)
  }, [enginesReady, accountsCount, notify])

  const guideSteps = useMemo<WizardStepDef<MistralGuideStep>[]>(() => {
    if (!showDetails) {
      return [
        {
          id: 'pool',
          title: t('aiProxy.s24'),
          desc: accountsCount > 0 ? t('aiProxy.tpl.readyAcctsDesc', { count: accountsCount }) : t('aiProxy.s639'),
          done: accountsCount > 0,
          badge: accountsCount > 0 ? t('aiProxy.tpl.countGe', { count: accountsCount }) : t('aiProxy.s640'),
        },
        {
          id: 'service',
          title: t('aiProxy.s27'),
          desc: enginesReady ? t('aiProxy.s641') : t('aiProxy.s642'),
          done: enginesReady,
          unlocked: accountsCount > 0,
          lockReason: t('aiProxy.s643'),
          badge: enginesReady ? t('aiProxy.s48') : t('aiProxy.s31'),
        },
        {
          id: 'chat',
          title: t('aiProxy.s644'),
          desc: t('aiProxy.s645'),
          done: messages.length > 0,
          lockReason: t('aiProxy.s646'),
          badge: messages.length > 0 ? t('aiProxy.tpl.chatTurns', { count: messages.length }) : t('aiProxy.s53'),
        },
        {
          id: 'usage',
          title: t('aiProxy.s647'),
          desc: t('aiProxy.s648'),
          done: usageCount > 0,
          optional: true,
          unlocked: true,
          badge: usageCount > 0 ? t('aiProxy.tpl.timesCount', { count: fmtNum(usageCount) }) : t('aiProxy.s649'),
        },
        {
          id: 'history',
          title: t('aiProxy.s650'),
          desc: t('aiProxy.s651'),
          done: false,
          optional: true,
          unlocked: true,
          badge: t('aiProxy.s42'),
        },
      ]
    }
    return [
      {
        id: 'pool',
        title: t('aiProxy.s24'),
        desc: t('aiProxy.s652'),
        done: accountsCount > 0,
        badge: accountsCount > 0 ? t('aiProxy.tpl.countGe', { count: accountsCount }) : t('aiProxy.s653'),
      },
      {
        id: 'service',
        title: t('aiProxy.s654'),
        desc: status?.proxy_running && status?.gui_running
          ? t('aiProxy.tpl.mistralDualPorts', { proxyPort: status.proxy_port, guiPort: status.gui_port })
          : status?.proxy_running
            ? t('aiProxy.tpl.mistralProxyRunning', { port: status.proxy_port })
            : t('aiProxy.s655'),
        done: enginesReady,
        unlocked: accountsCount > 0,
        lockReason: t('aiProxy.s643'),
        badge: status?.proxy_running && status?.gui_running
          ? t('aiProxy.s656')
          : status?.proxy_running
            ? t('aiProxy.s657')
            : t('aiProxy.s31'),
      },
      {
        id: 'chat',
        title: t('aiProxy.s36'),
        desc: t('aiProxy.s658'),
        done: (isAdmin ? Boolean(proxyKey) : true) && messages.length > 0,
        lockReason: t('aiProxy.s659'),
        badge: messages.length > 0 ? t('aiProxy.tpl.chatTurns', { count: messages.length }) : t('aiProxy.s39'),
      },
      {
        id: 'usage',
        title: t('aiProxy.s660'),
        desc: t('aiProxy.s661'),
        done: usageCount > 0,
        optional: true,
        unlocked: true,
        badge: usageCount > 0 ? t('aiProxy.tpl.timesCount', { count: fmtNum(usageCount) }) : t('aiProxy.s662'),
      },
      {
        id: 'history',
        title: t('aiProxy.s40'),
        desc: t('aiProxy.s663'),
        done: false,
        optional: true,
        unlocked: true,
        badge: t('aiProxy.s59'),
      },
    ]
  }, [
    showDetails,
    status?.proxy_running,
    status?.gui_running,
    status?.proxy_port,
    status?.gui_port,
    enginesReady,
    accountsCount,
    isAdmin,
    proxyKey,
    messages.length,
    usageCount,
    lang,
  ])

  const body = (
    <Stack gap={10}>
      {err ? <ErrorBox error={err} onClose={() => setErr(null)} /> : null}
      {toast ? <div className="aip-toast">✅ {toast}</div> : null}

      {/* 紧凑单行服务控制与双引擎工具栏 */}
      {showDetails ? (
        <div className="aip-hero" ref={heroRef} style={{ padding: '10px 12px', gap: 6, minWidth: 0 }}>
          <div className="aip-hero-top" style={{ gap: 8 }}>
            <div className="aip-hero-title" style={{ gap: 7, minWidth: 0 }}>
              <span style={{ fontSize: 19 }}>🌪️</span>
              <h2 style={{ fontSize: 15.5 }}>{t('aiProxy.s664')}</h2>
              <HelpTipPopover
                size="sm"
                title={t('aiProxy.s63')}
                items={[
                  t('aiProxy.s665'),
                  t('aiProxy.s666'),
                  t('aiProxy.s667'),
                ]}
              />
              <Badge tone={status?.proxy_running ? 'ok' : 'warn'}>
                {t('aiProxy.s668')}{status?.proxy_port || proxyPortInput} {status?.proxy_running ? t('aiProxy.s669') : t('aiProxy.s31')}
              </Badge>
              <Badge tone={status?.gui_running ? 'ok' : 'warn'}>
                {t('aiProxy.s670')}{status?.gui_port || guiPortInput} {status?.gui_running ? t('aiProxy.s669') : t('aiProxy.s31')}
              </Badge>
              <Badge tone="neutral">{t('aiProxy.s139')} {accountsCount}</Badge>
              {isAdmin && (
                <>
                  <Input
                    value={proxyPortInput}
                    onChange={setProxyPortInput}
                    placeholder="8799"
                    style={{ width: 64, padding: '3px 6px', fontSize: 12 }}
                  />
                  <Input
                    value={guiPortInput}
                    onChange={setGuiPortInput}
                    placeholder="8790"
                    style={{ width: 64, padding: '3px 6px', fontSize: 12 }}
                  />
                </>
              )}
            </div>
            <div className="aip-hero-actions" style={{ gap: 6 }}>
              {!status?.running ? (
                <Button
                  kind="primary"
                  size="sm"
                  busy={busySvc}
                  disabled={accountsCount === 0}
                  title={accountsCount === 0 ? t('aiProxy.s671') : undefined}
                  onClick={() => void controlService('start')}
                >
                  {accountsCount === 0 ? t('aiProxy.s140') : t('aiProxy.s672')}
                </Button>
              ) : isAdmin ? (
                <>
                  <Button size="sm" busy={busySvc} onClick={() => void controlService('restart')}>
                    {busySvc ? t('aiProxy.s141') : t('aiProxy.s142')}
                  </Button>
                  <Button kind="danger" size="sm" busy={busySvc} onClick={() => void controlService('stop')}>{t('aiProxy.s143')}</Button>
                </>
              ) : null}
              {isAdmin && (
                <Button size="sm" kind="ghost" onClick={() => void handleReloadPool()}>{t('aiProxy.s673')}</Button>
              )}
              <Button size="sm" kind="ghost" onClick={() => void loadStatus()}>{t('aiProxy.s121')}</Button>
              <Button size="sm" kind="ghost" onClick={() => setShowLogs((v) => !v)}>
                {showLogs ? t('aiProxy.s144') : t('aiProxy.s145')}
              </Button>
              {isAdmin && (
                <>
                  <Button size="sm" kind="primary" onClick={() => void handleSyncLlm()}>{t('aiProxy.s146')}</Button>
                  <Button size="sm" kind="ghost" onClick={() => setShowLocalImport(true)}>{t('aiProxy.s147')}</Button>
                </>
              )}
            </div>
          </div>
          <div className="aip-endpoints" style={{ gap: 6, minWidth: 0 }}>
            <span className="aip-endpoint-chip" style={{ padding: '2px 8px', fontSize: 11.5, maxWidth: '100%', overflowWrap: 'anywhere' }}>
              {t('workbenchUi.endpoint.openai')}{status?.base_url || `http://127.0.0.1:${proxyPortInput}/v1`}
              <CopyButton text={status?.base_url || `http://127.0.0.1:${proxyPortInput}/v1`} label={t('aiProxy.s128')} />
            </span>
            {isAdmin && proxyKey && (
              <span className="aip-endpoint-chip" style={{ padding: '2px 8px', fontSize: 11.5, maxWidth: '100%', overflowWrap: 'anywhere' }}>
                {t('workbenchUi.label.apiKey')}{proxyKey.slice(0, 14)}…{proxyKey.slice(-4)}
                <CopyButton text={proxyKey} label={t('aiProxy.s128')} />
              </span>
            )}
            {isAdmin && (
              <details style={{ fontSize: 11.5, color: 'var(--fg3)', display: 'inline-block' }}>
                <summary style={{ cursor: 'pointer', userSelect: 'none' }}>{t('aiProxy.s148')}</summary>
                <div style={{ marginTop: 4, fontSize: 11.5, color: 'var(--fg2)', wordBreak: 'break-all' }}>
                  {t('aiProxy.s674')} {status?.proxy_pid ?? '—'} {t('aiProxy.s675')} {status?.gui_pid ?? '—'} {t('aiProxy.s149')}{status?.data_dir || 'console/data/plugins/mistral.pool.proxy'}
                </div>
              </details>
            )}
          </div>
          {showLogs && (
            <div className="aip-grid-2">
              <div>
                <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>{t('aiProxy.s676')}</div>
                <div className="aip-terminal">
                  {(status?.proxy_logs_tail || []).join('\n') || t('aiProxy.s677')}
                </div>
              </div>
              <div>
                <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>{t('aiProxy.s678')}</div>
                <div className="aip-terminal">
                  {(status?.gui_logs_tail || []).join('\n') || t('aiProxy.s677')}
                </div>
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="simple-kpi-strip" ref={heroRef}>
          <div className="simple-kpi-item">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <span>{t('aiProxy.s679')}</span>
              <HelpTipPopover
                size="sm"
                title={t('aiProxy.s63')}
                items={[
                  t('aiProxy.s680'),
                  t('aiProxy.s681'),
                ]}
              />
            </span>
            <strong>{status?.running ? t('aiProxy.s682') : t('aiProxy.s476')}</strong>
          </div>
          <div className="simple-kpi-item">
            <span>{t('aiProxy.s85')}</span>
            <strong>{accountsCount} {t('aiProxy.s86')}</strong>
          </div>
          <div style={{ marginLeft: 'auto', display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            {!status?.running && (
              <Button
                kind="primary"
                size="sm"
                busy={busySvc}
                disabled={accountsCount === 0}
                title={accountsCount === 0 ? t('aiProxy.s683') : undefined}
                onClick={() => void controlService('start')}
              >
                {accountsCount === 0 ? t('aiProxy.s81') : t('aiProxy.s684')}
              </Button>
            )}
            <Button size="sm" kind="ghost" onClick={() => void loadStatus()}>{t('aiProxy.s466')}</Button>
          </div>
        </div>
      )}

      {/* 单层紧凑向导 + 管理员扩展工具直达胶囊（消除双 Tab 栏堆叠） */}
      <StepWizardBar
        compact
        title={showDetails ? t('aiProxy.s685') : t('aiProxy.s686')}
        steps={guideSteps}
        activeId={guideStep}
        onChange={handleGuideStepChange}
        extra={
          isAdmin && showDetails ? (
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4, flexWrap: 'wrap' }}>
              <Button
                size="sm"
                kind={tab === 'admin_register' ? 'primary' : 'ghost'}
                onClick={() => handleTabChange('admin_register')}
              >
                {t('aiProxy.s687')}
              </Button>
              <Button
                size="sm"
                kind={tab === 'admin_assets' ? 'primary' : 'ghost'}
                onClick={() => handleTabChange('admin_assets')}
              >
                {t('aiProxy.s688')}
              </Button>
              <Button
                size="sm"
                kind={tab === 'admin_mcp' ? 'primary' : 'ghost'}
                onClick={() => handleTabChange('admin_mcp')}
              >
                {t('aiProxy.s689')}
              </Button>
            </div>
          ) : undefined
        }
      />

      {!status?.running && (
        <Card title={showDetails ? t('aiProxy.s155') : t('aiProxy.s43')}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
            <span className="muted">
              {accountsCount === 0
                ? t('aiProxy.s690')
                : showDetails
                  ? t('aiProxy.s691')
                  : t('aiProxy.s692')}
            </span>
            <Button
              kind="primary"
              busy={busySvc}
              disabled={accountsCount === 0}
              title={accountsCount === 0 ? t('aiProxy.s637') : undefined}
              onClick={() => void controlService('start')}
            >
              {accountsCount === 0
                ? t('aiProxy.s693')
                : showDetails
                  ? t('aiProxy.s694')
                  : t('aiProxy.s684')}
            </Button>
          </div>
        </Card>
      )}

      {/* ==================== TAB 1: 模型与对话测试 ==================== */}
      {tab === 'chat' && (
        <Stack gap={14}>
          <Card
            title={showDetails ? t('aiProxy.s695') : t('aiProxy.s696')}
            subtitle={showDetails ? t('aiProxy.s697') : undefined}
          >
            <Stack gap={12}>
              {showDetails ? (
                <>
                  <div className="aip-grid-3">
                    <Field label={t('aiProxy.s291')}>
                      <Select
                        value={selectedModel}
                        onChange={setSelectedModel}
                        options={models.map((m) => ({ value: m, label: m }))}
                      />
                    </Field>
                    <Field label={t('aiProxy.s698')}>
                      <Select<'' | 'low' | 'medium' | 'high'>
                        value={reasoningEffort}
                        onChange={setReasoningEffort}
                        options={[
                          { value: '', label: t('aiProxy.s699') },
                          { value: 'low', label: 'low' },
                          { value: 'medium', label: 'medium' },
                          { value: 'high', label: 'high' },
                        ]}
                      />
                    </Field>
                    <Field label={t('aiProxy.s164')}>
                      <div style={{ display: 'flex', gap: 8 }}>
                        <Input value={temperature} onChange={setTemperature} placeholder="0.6" />
                        <Input value={maxTokens} onChange={setMaxTokens} placeholder="2048" />
                      </div>
                    </Field>
                  </div>
                  <div className="aip-grid-2">
                    <Field label={t('aiProxy.s165')}>
                      <Input value={systemPrompt} onChange={setSystemPrompt} placeholder={t('aiProxy.s700')} />
                    </Field>
                    <Field label={t('aiProxy.s701')}>
                      <Input value={imageUrl} onChange={setImageUrl} placeholder={t('aiProxy.s702')} />
                    </Field>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                    <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'center' }}>
                      <Toggle checked={streamOn} onChange={setStreamOn} label={t('aiProxy.s703')} />
                      <Toggle checked={webSearchOn} onChange={setWebSearchOn} label={t('aiProxy.s168')} />
                    </div>
                    <div style={{ display: 'flex', gap: 8 }}>
                      <Button size="sm" onClick={() => void loadModelsAndKey()}>{t('aiProxy.s704')}</Button>
                      <Button size="sm" kind="ghost" onClick={() => setMessages([])}>{t('aiProxy.s102')}</Button>
                    </div>
                  </div>
                </>
              ) : (
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                    <div style={{ minWidth: 220 }}>
                      <Select
                        value={selectedModel}
                        onChange={setSelectedModel}
                        options={models.map((m) => ({ value: m, label: m }))}
                      />
                    </div>
                    <Toggle checked={webSearchOn} onChange={setWebSearchOn} label={t('aiProxy.s705')} />
                  </div>
                  <Button size="sm" kind="ghost" onClick={() => setMessages([])}>{t('aiProxy.s102')}</Button>
                </div>
              )}

              <div className="aip-chat-box">
                {!messages.length ? (
                  <Empty label={t('aiProxy.s706')} hint={t('aiProxy.s707')} />
                ) : (
                  messages.map((m, i) => (
                    <div key={i} className={`aip-msg ${m.role === 'user' ? 'aip-msg-user' : 'aip-msg-assistant'}`}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 4 }}>
                        {m.role === 'user' ? t('aiProxy.s105') : `🌪️ ${selectedModel}`}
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
                <Textarea value={promptInput} onChange={setPromptInput} rows={3} placeholder={t('aiProxy.s708')} style={{ flex: 1 }} />
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <Button kind="primary" busy={sending} onClick={() => void sendChat()}>{t('aiProxy.s109')}</Button>
                  {sending && (
                    <Button kind="danger" size="sm" onClick={() => abortRef.current?.abort()}>{t('aiProxy.s110')}</Button>
                  )}
                </div>
              </div>
            </Stack>
          </Card>

          {showDetails && (
            <>
              <Card title={t('aiProxy.s709')} subtitle={t('aiProxy.s710')}>
                <Stack gap={8}>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Input value={searchQuery} onChange={setSearchQuery} placeholder={t('aiProxy.s711')} />
                    <Button
                      size="sm"
                      kind="primary"
                      busy={busySearch}
                      onClick={async () => {
                        if (!searchQuery.trim()) return
                        setBusySearch(true)
                        setErr(null)
                        try {
                          const res = await api.post<unknown>('/api/ai_proxies/mistral/v1/tools/search', {
                            query: searchQuery.trim(),
                            count: 6,
                          }, undefined, 60000)
                          setSearchOut(JSON.stringify(res, null, 2))
                        } catch (e) {
                          setErr(e)
                        } finally {
                          setBusySearch(false)
                        }
                      }}
                    >
                      {t('aiProxy.s179')}
                    </Button>
                  </div>
                  {searchOut && <div className="aip-terminal">{searchOut}</div>}
                </Stack>
              </Card>

              <Card title={t('aiProxy.s712')}>
                <div className="aip-code">{t('aiProxy.tpl.mistralCurl', { baseUrl: status?.base_url || `http://127.0.0.1:${proxyPortInput}/v1`, apiKey: proxyKey || t('aiProxy.tpl.mistralKeyPlaceholder'), model: selectedModel })}</div>
              </Card>
            </>
          )}
        </Stack>
      )}

      {/* ==================== TAB 2: 账号库与调度 ==================== */}
      {tab === 'pool' && (
        <Stack gap={14}>
          {showDetails && (
            <>
              <StatRow>
                <StatTile label={t('aiProxy.s713')} value={fmtNum(accounts.length)} />
                <StatTile label={t('aiProxy.s714')} value={fmtNum(accounts.filter((a) => a.pro).length)} />
                <StatTile label={t('aiProxy.s715')} value={fmtNum(accounts.filter((a) => a.valid !== false).length)} />
                <StatTile label={t('aiProxy.s227')} value={strategy === 'pro-first' ? t('aiProxy.s716') : t('aiProxy.s717')} />
                <StatTile label={t('aiProxy.s718')} value={clientProfile === 'desktop' ? 'LeChat-Desktop' : 'Web'} />
              </StatRow>

              <div className={isAdmin ? 'aip-grid-3' : 'aip-grid-2'}>
                <Card title={t('aiProxy.s588')}>
                  <Stack gap={10}>
                    <div className="muted" style={{ fontSize: 12 }}>{t('aiProxy.s719')}</div>
                    {isAdmin ? (
                      <div style={{ display: 'flex', gap: 8 }}>
                        <Button
                          size="sm"
                          kind={strategy === 'round-robin' ? 'primary' : 'default'}
                          onClick={() => void handleSaveStrategy('round-robin')}
                        >
                          {t('aiProxy.s720')}
                        </Button>
                        <Button
                          size="sm"
                          kind={strategy === 'pro-first' ? 'primary' : 'default'}
                          onClick={() => void handleSaveStrategy('pro-first')}
                        >
                          {t('aiProxy.s721')}
                        </Button>
                      </div>
                    ) : (
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        <Badge tone="info">
                          {t('aiProxy.s722')}{strategy === 'pro-first' ? t('aiProxy.s721') : t('aiProxy.s720')}
                        </Badge>
                        <span className="muted" style={{ fontSize: 12 }}>{t('aiProxy.s723')}</span>
                      </div>
                    )}
                  </Stack>
                </Card>

                <Card title={t('aiProxy.s724')}>
                  <Stack gap={10}>
                    <div className="muted" style={{ fontSize: 12 }}>{t('aiProxy.s725')}</div>
                    {isAdmin ? (
                      <div style={{ display: 'flex', gap: 8 }}>
                        <Button
                          size="sm"
                          kind={clientProfile === 'web' ? 'primary' : 'default'}
                          onClick={() => void handleSaveProfile('web')}
                        >
                          {t('aiProxy.s726')}
                        </Button>
                        <Button
                          size="sm"
                          kind={clientProfile === 'desktop' ? 'primary' : 'default'}
                          onClick={() => void handleSaveProfile('desktop')}
                        >
                          💻 LeChat-Desktop
                        </Button>
                      </div>
                    ) : (
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        <Badge tone="info">
                          {t('aiProxy.s727')}{clientProfile === 'desktop' ? '💻 LeChat-Desktop' : t('aiProxy.s726')}
                        </Badge>
                        <span className="muted" style={{ fontSize: 12 }}>{t('aiProxy.s723')}</span>
                      </div>
                    )}
                  </Stack>
                </Card>

                {isAdmin && (
                  <Card title={t('aiProxy.s728')}>
                    <Stack gap={8}>
                      <Input value={customKeyInput} onChange={setCustomKeyInput} placeholder={t('aiProxy.s729')} />
                      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                        <Button size="sm" kind="primary" onClick={() => void handleSaveKey(false)}>{t('aiProxy.s730')}</Button>
                        <Button size="sm" onClick={() => void handleSaveKey(true)}>{t('aiProxy.s731')}</Button>
                        {proxyKey && <CopyButton text={proxyKey} label={t('aiProxy.s128')} />}
                      </div>
                    </Stack>
                  </Card>
                )}
              </div>
            </>
          )}

          <Card
            title={showDetails ? t('aiProxy.s732') : t('aiProxy.s733')}
            actions={
              <div style={{ display: 'flex', gap: 8 }}>
                {isAdmin && showDetails && (
                  <>
                    <Button size="sm" kind="primary" onClick={() => setShowAcctImport(true)}>{t('aiProxy.s734')}</Button>
                    <Button size="sm" onClick={() => void handleReloadPool()}>{t('aiProxy.s735')}</Button>
                  </>
                )}
                <Button size="sm" kind="ghost" busy={loadingPool} onClick={() => void loadPoolAndAccounts()}>{t('aiProxy.s121')}</Button>
              </div>
            }
          >
            {!accounts.length ? (
              <Empty
                label={t('aiProxy.s194')}
                hint={isAdmin ? t('aiProxy.s736') : t('aiProxy.s737')}
              />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>{t('aiProxy.s738')}</th>
                      <th>{t('aiProxy.s739')}</th>
                      <th>{t('aiProxy.s127')}</th>
                      {showDetails && <th>{t('aiProxy.s740')}</th>}
                      {showDetails && <th>{t('aiProxy.s741')}</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {accounts.map((a) => {
                      const rawErr = a.last_error_raw || a.last_error || ''
                      const errSummary = a.last_error_summary || summarizeMistralError(rawErr)
                      const hasRawJson = Boolean(isAdmin && showDetails && rawErr && (rawErr !== errSummary || rawErr.includes('{')))
                      return (
                        <tr key={a.email}>
                          <td>
                            <code>{a.email}</code>
                            {errSummary && (
                              <div style={{ marginTop: 4, maxWidth: 300 }}>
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
                                        maxHeight: 150,
                                        overflow: 'auto',
                                        whiteSpace: 'pre-wrap',
                                        wordBreak: 'break-all',
                                        background: 'var(--bg2)',
                                        border: '1px solid var(--line)',
                                        borderRadius: 6,
                                        color: 'var(--fg2)',
                                      }}
                                    >
                                      {rawErr}
                                    </pre>
                                  </details>
                                )}
                              </div>
                            )}
                          </td>
                          <td><Badge tone={a.pro ? 'ok' : 'neutral'}>{a.pro ? (a.pro_plan || 'Pro') : 'Free'}</Badge></td>
                          <td>
                            <Badge tone={a.valid === false ? 'bad' : 'ok'}>
                              {a.valid === false ? t('aiProxy.s742') : a.in_pool === false ? t('aiProxy.s743') : t('aiProxy.s131')}
                            </Badge>
                          </td>
                          {showDetails && <td>{(a.cardLast4 || a.card_last4) ? `**** ${a.cardLast4 || a.card_last4}` : '-'}</td>}
                          {showDetails && (
                            <td className="muted" style={{ fontSize: 12 }}>
                              {a.registered_at ? fmtTime(a.registered_at) : '-'}
                            </td>
                          )}
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          {isAdmin && showDetails ? (
            <div className="aip-grid-2">
              <Card title={t('aiProxy.s744')}>
                <div className="aip-terminal">
                  {poolSnap ? JSON.stringify(poolSnap, null, 2) : t('aiProxy.s745')}
                </div>
              </Card>
              <Card title={t('aiProxy.s746')}>
                <div className="aip-terminal">
                  {JSON.stringify({ vibe: vibeInfo, inspect_report: inspectReport }, null, 2)}
                </div>
              </Card>
            </div>
          ) : (
            <Card title={t('aiProxy.s747')}>
              <div className="muted" style={{ fontSize: 13 }}>
                {t('aiProxy.s748')} {accounts.length} {t('aiProxy.s749')} {accounts.filter((a) => a.valid !== false && a.in_pool !== false).length} {t('aiProxy.s86')}
                {accounts.some((a) => a.valid === false)
                  ? t('aiProxy.tpl.mistralInvalidSummary', { count: accounts.filter((a) => a.valid === false).length })
                  : t('aiProxy.s750')}
              </div>
            </Card>
          )}
        </Stack>
      )}

      {/* ==================== TAB 3: 用量看板 ==================== */}
      {tab === 'usage' && (
        <Stack gap={14}>
          <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
            <Button size="sm" busy={loadingUsage} onClick={() => void loadUsage()}>{t('aiProxy.s751')}</Button>
          </div>
          <StatRow>
            <StatTile
              label={t('aiProxy.s752')}
              value={fmtNum(
                (usageData?.file?.total as Record<string, unknown>)?.requests ??
                (usageData?.live?.total as Record<string, unknown>)?.requests ??
                (usageData?.file?.totals as Record<string, unknown>)?.requests ??
                0,
              )}
              hint={
                (usageData?.file?.total as Record<string, unknown>)?.ok != null
                  ? t('aiProxy.tpl.okTimes', { count: fmtNum((usageData?.file?.total as Record<string, unknown>)?.ok) })
                  : undefined
              }
            />
            <StatTile
              label={t('aiProxy.s753')}
              value={fmtNum(
                (usageData?.file?.total as Record<string, unknown>)?.estTotalTokens ??
                (usageData?.live?.total as Record<string, unknown>)?.estTotalTokens ??
                (usageData?.file?.totals as Record<string, unknown>)?.total_tokens ??
                0,
              )}
              hint={
                (usageData?.file?.total as Record<string, unknown>)?.estCachedTokens != null
                  ? t('aiProxy.tpl.cachedHits', { count: fmtNum((usageData?.file?.total as Record<string, unknown>)?.estCachedTokens) })
                  : undefined
              }
            />
            <StatTile
              label={t('aiProxy.s754')}
              value={fmtNum(
                (usageData?.file?.today as Record<string, unknown>)?.requests ??
                (usageData?.live?.today as Record<string, unknown>)?.requests ??
                0,
              )}
            />
            <StatTile
              label={t('aiProxy.s755')}
              value={fmtNum(
                (usageData?.file?.today as Record<string, unknown>)?.estTotalTokens ??
                (usageData?.live?.today as Record<string, unknown>)?.estTotalTokens ??
                (usageData?.file?.today as Record<string, unknown>)?.total_tokens ??
                0,
              )}
            />
          </StatRow>
          {showDetails && (
            <div className="aip-grid-2">
              <Card title={t('aiProxy.s756')}>
                <div className="aip-terminal">
                  {usageData?.file ? JSON.stringify(usageData.file, null, 2) : t('aiProxy.s757')}
                </div>
              </Card>
              <Card title={t('aiProxy.s758')}>
                <div className="aip-terminal">
                  {usageData?.live ? JSON.stringify(usageData.live, null, 2) : t('aiProxy.s759')}
                </div>
              </Card>
            </div>
          )}
        </Stack>
      )}

      {/* ==================== TAB 4 (ADMIN ONLY): 批量注册与流水线 ==================== */}
      {isAdmin && tab === 'admin_register' && (
        <Stack gap={14}>
          <div className="aip-admin-banner">
            <span>🛡️ <strong>{t('aiProxy.s760')}</strong> {t('aiProxy.s761')}</span>
            <Button size="sm" onClick={() => void loadAdminRegister()}>{t('aiProxy.s762')}</Button>
          </div>

          <div className="aip-grid-2">
            {/* A: Pool-Engine 内置注册 */}
            <Card title={t('aiProxy.s763')} subtitle={t('aiProxy.s764')}>
              <Stack gap={10}>
                <div className="aip-grid-3">
                  <Field label={t('aiProxy.s765')}>
                    <Select<'auto' | 'pro' | 'free' | 'upgrade'>
                      value={regMode}
                      onChange={setRegMode}
                      options={[
                        { value: 'auto', label: t('aiProxy.s766') },
                        { value: 'pro', label: t('aiProxy.s767') },
                        { value: 'free', label: t('aiProxy.s768') },
                        { value: 'upgrade', label: t('aiProxy.s769') },
                      ]}
                    />
                  </Field>
                  <Field label={t('aiProxy.s770')}>
                    <Input value={regCount} onChange={setRegCount} />
                  </Field>
                  <Field label={t('aiProxy.s771')}>
                    <Input value={regConc} onChange={setRegConc} />
                  </Field>
                </div>
                <Button kind="primary" size="sm" onClick={() => void handleStartPoolRegister()}>
                  {t('aiProxy.s772')}
                </Button>
                {regJobs.length > 0 && (
                  <div className="aip-table-wrap">
                    <table className="aip-table">
                      <thead>
                        <tr>
                          <th>{t('workbenchUi.label.jobId')}</th>
                          <th>{t('aiProxy.s127')}</th>
                          <th>{t('aiProxy.s773')}</th>
                          <th>{t('aiProxy.s200')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {regJobs.map((j, idx) => {
                          const jid = String(j.id || idx)
                          return (
                            <tr key={jid}>
                              <td><code>{jid}</code></td>
                              <td><Badge tone={j.status === 'running' ? 'info' : j.status === 'done' ? 'ok' : 'warn'}>{workbenchStatusLabel(j.status)}</Badge></td>
                              <td>{fmtNum(j.succeeded ?? j.success ?? 0)} / {fmtNum(j.failed ?? 0)}</td>
                              <td>
                                {j.status === 'running' && (
                                  <Button size="sm" kind="danger" onClick={() => void handleStopPoolRegister(jid)}>{t('aiProxy.s774')}</Button>
                                )}
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </Stack>
            </Card>

            {/* B: CLI 流水线任务调度 */}
            <Card title={t('aiProxy.s775')} subtitle={t('aiProxy.s776')}>
              <Stack gap={10}>
                <div className="aip-grid-2">
                  <Field label={t('aiProxy.s777')}>
                    <Select<'batch' | 'pipeline' | 'login' | 'procheck' | 'inspect' | 'retest' | 'vibelogin'>
                      value={runAction}
                      onChange={setRunAction}
                      options={[
                        { value: 'batch', label: t('aiProxy.s778') },
                        { value: 'pipeline', label: t('aiProxy.s779') },
                        { value: 'login', label: t('aiProxy.s780') },
                        { value: 'procheck', label: t('aiProxy.s781') },
                        { value: 'inspect', label: t('aiProxy.s782') },
                        { value: 'retest', label: t('aiProxy.s783') },
                        { value: 'vibelogin', label: t('aiProxy.s784') },
                      ]}
                    />
                  </Field>
                  <Field label={t('aiProxy.s785')}>
                    <Select
                      value={runConfig}
                      onChange={setRunConfig}
                      options={
                        configs.length
                          ? configs.map((c) => ({ value: c.file, label: c.file }))
                          : [{ value: '', label: t('aiProxy.s786') }]
                      }
                    />
                  </Field>
                </div>
                <div className="aip-grid-3">
                  <Field label={t('aiProxy.s787')}>
                    <Input value={runCount} onChange={setRunCount} />
                  </Field>
                  <Field label={t('aiProxy.s771')}>
                    <Input value={runConc} onChange={setRunConc} />
                  </Field>
                  <Field label={t('aiProxy.s788')}>
                    <Input value={runPromo} onChange={setRunPromo} />
                  </Field>
                </div>
                <div className="aip-grid-2">
                  <Field label={t('aiProxy.s789')}>
                    <Input value={runEmail} onChange={setRunEmail} placeholder={t('aiProxy.s790')} />
                  </Field>
                  <Field label={t('aiProxy.s791')}>
                    <Input value={runProxy} onChange={setRunProxy} placeholder="http://127.0.0.1:7890" />
                  </Field>
                </div>
                {runAction === 'batch' && (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14 }}>
                    <Toggle checked={runSkipCard} onChange={setRunSkipCard} label={t('aiProxy.s792')} />
                    <Toggle checked={runSkipAddress} onChange={setRunSkipAddress} label={t('aiProxy.s793')} />
                    <Toggle checked={runSkipRedeem} onChange={setRunSkipRedeem} label={t('aiProxy.s794')} />
                    <Toggle checked={runDryRun} onChange={setRunDryRun} label={t('aiProxy.s795')} />
                  </div>
                )}
                <Button kind="primary" size="sm" onClick={() => void handleRunCliTask()}>
                  {t('aiProxy.s796')}
                </Button>
              </Stack>
            </Card>
          </div>

          {/* 实时任务列表 + SSE 日志终端 */}
          <div className="aip-grid-2">
            <Card title={t('aiProxy.s797')}>
              {!tasks.length ? (
                <Empty label={t('aiProxy.s798')} />
              ) : (
                <div className="aip-table-wrap">
                  <table className="aip-table">
                    <thead>
                      <tr>
                        <th>{t('aiProxy.s799')}</th>
                        <th>{t('aiProxy.s127')}</th>
                        <th>{t('aiProxy.s800')}</th>
                        <th>{t('aiProxy.s200')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {tasks.map((taskItem) => (
                        <tr key={taskItem.id}>
                          <td>
                            <strong>{cliActionLabel(taskItem.action)}</strong>
                            <div className="muted" style={{ fontSize: 11 }}>{taskItem.id}</div>
                          </td>
                          <td>
                            <Badge tone={taskItem.status === 'running' ? 'info' : taskItem.status === 'done' ? 'ok' : 'bad'}>
                              {workbenchStatusLabel(taskItem.status)}{taskItem.exitCode != null ? ` (${taskItem.exitCode})` : ''}
                            </Badge>
                          </td>
                          <td className="muted" style={{ fontSize: 12 }}>{fmtTime(taskItem.startedAt)}</td>
                          <td>
                            <div className="aip-row-actions">
                              <Button size="sm" kind="ghost" onClick={() => openTaskStream(taskItem.id)}>{t('aiProxy.s801')}</Button>
                              {taskItem.status === 'running' && (
                                <Button size="sm" kind="danger" onClick={() => void handleStopCliTask(taskItem.id)}>{t('aiProxy.s802')}</Button>
                              )}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>

            <Card title={t('aiProxy.tpl.sseLogTerm', { info: streamTaskId ? `(${streamTaskId} · ${workbenchStatusLabel(streamStatus)})` : '' })}>
              <div className="aip-terminal">
                {streamLines.length ? streamLines.join('\n') : t('aiProxy.s803')}
              </div>
            </Card>
          </div>

          {/* 配置文件编辑 + 批量结果与历史日志 */}
          <div className="aip-grid-2">
            <Card
              title={t('aiProxy.s804')}
              actions={<Button size="sm" kind="primary" disabled={!selectedCfgFile} onClick={() => void handleSaveConfig()}>{t('aiProxy.s225')}</Button>}
            >
              <Stack gap={10}>
                <Field label={t('aiProxy.s805')}>
                  <Select
                    value={selectedCfgFile}
                    onChange={setSelectedCfgFile}
                    options={
                      configs.length
                        ? configs.map((c) => ({ value: c.file, label: c.file }))
                        : [{ value: '', label: t('aiProxy.s806') }]
                    }
                  />
                </Field>
                <div className="aip-grid-3">
                  <Field label={t('workbenchUi.label.firstName')}><Input value={cfgFirst} onChange={setCfgFirst} /></Field>
                  <Field label={t('workbenchUi.label.lastName')}><Input value={cfgLast} onChange={setCfgLast} /></Field>
                  <Field label={t('workbenchUi.label.promoCode')}><Input value={cfgPromo} onChange={setCfgPromo} /></Field>
                </div>
                <div className="aip-grid-2">
                  <Field label={t('aiProxy.s807')}><Input value={cfgCardNum} onChange={setCfgCardNum} placeholder={t('aiProxy.s808')} /></Field>
                  <Field label={t('aiProxy.s809')}>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <Input value={cfgCardMonth} onChange={setCfgCardMonth} placeholder="MM" aria-label={t('workbenchUi.label.month')} />
                      <Input value={cfgCardYear} onChange={setCfgCardYear} placeholder="YY" aria-label={t('workbenchUi.label.year')} />
                      <Input value={cfgCardCvc} onChange={setCfgCardCvc} placeholder="CVC" aria-label={t('workbenchUi.label.cvc')} />
                    </div>
                  </Field>
                </div>
              </Stack>
            </Card>

            <Card title={t('aiProxy.s810')}>
              <Stack gap={10}>
                {batchResults && (
                  <div className="aip-code">
                    {t('workbenchUi.label.batchSummary', { success: String(batchResults.success ?? 0), failed: String(batchResults.failed ?? 0), started: String(batchResults.started_at || '-') })}
                  </div>
                )}
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                  {batchLogs.slice(0, 16).map((lg) => (
                    <Button
                      key={lg.name}
                      size="sm"
                      kind={activeLogName === lg.name ? 'primary' : 'ghost'}
                      onClick={() => void handleOpenBatchLog(lg.name)}
                    >
                      {lg.name}
                    </Button>
                  ))}
                  {!batchLogs.length && <span className="muted">{t('aiProxy.s814')}</span>}
                </div>
                {logContent && <div className="aip-terminal">{logContent}</div>}
              </Stack>
            </Card>
          </div>
        </Stack>
      )}

      {/* ==================== TAB 5 (ADMIN ONLY): 卡池与临时邮箱 ==================== */}
      {isAdmin && tab === 'admin_assets' && (
        <Stack gap={14}>
          <div className="aip-admin-banner">
            <span>🛡️ <strong>{t('aiProxy.s815')}</strong> {t('aiProxy.s816')}</span>
            <Button size="sm" busy={busyAssets} onClick={() => void loadAdminAssets()}>{t('aiProxy.s121')}</Button>
          </div>

          <div className="aip-grid-2">
            <Card
              title={t('aiProxy.s817')}
              subtitle={t('aiProxy.s818')}
              actions={<Button size="sm" kind="primary" busy={busyAssets} onClick={() => void handleSaveCards()}>{t('aiProxy.s819')}</Button>}
            >
              <Stack gap={10}>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Badge tone="ok">{t('aiProxy.s820')}{fmtNum(cardsMeta?.pool ?? 0)}</Badge>
                  <Badge tone="neutral">{t('aiProxy.s821')}{fmtNum(cardsMeta?.used ?? 0)}</Badge>
                  <Badge tone="info">{t('aiProxy.s822')}{fmtNum(cardsMeta?.valid ?? 0)}</Badge>
                  {Array.isArray(cardsMeta?.usedCards) && (
                    <Badge tone="neutral">{t('aiProxy.s823')}{fmtNum((cardsMeta?.usedCards as unknown[]).length)}</Badge>
                  )}
                </div>
                <Textarea
                  value={cardsText}
                  onChange={setCardsText}
                  rows={12}
                  placeholder={t('aiProxy.s824')}
                />
              </Stack>
            </Card>

            <Card
              title={t('aiProxy.s825')}
              subtitle={t('aiProxy.s826')}
              actions={
                <div style={{ display: 'flex', gap: 8 }}>
                  <Button size="sm" busy={busyAssets} onClick={() => void handleTestTokens()}>{t('aiProxy.s827')}</Button>
                  <Button size="sm" kind="primary" busy={busyAssets} onClick={() => void handleSaveTokens()}>{t('aiProxy.s828')}</Button>
                </div>
              }
            >
              <Stack gap={10}>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Badge tone="ok">{t('aiProxy.s829')}{fmtNum(tokensMeta?.count ?? 0)}</Badge>
                  <Badge tone="warn">{t('aiProxy.s830')}{fmtNum(tokensMeta?.invalid ?? 0)}</Badge>
                </div>
                <Textarea
                  value={tokensText}
                  onChange={setTokensText}
                  rows={10}
                  placeholder={t('aiProxy.s831')}
                />
                {tokensTestOut && <div className="aip-terminal">{tokensTestOut}</div>}
              </Stack>
            </Card>
          </div>
        </Stack>
      )}

      {/* ==================== TAB 6 (ADMIN ONLY): 本地文件 MCP ==================== */}
      {isAdmin && tab === 'admin_mcp' && (
        <Stack gap={14}>
          <div className="aip-admin-banner">
            <span>⚠️ <strong>{t('aiProxy.s832')}</strong> {t('aiProxy.s833')}</span>
          </div>

          <Card
            title={t('aiProxy.s834')}
            actions={
              <div style={{ display: 'flex', gap: 8 }}>
                <Button
                  size="sm"
                  busy={busyMcp}
                  onClick={() =>
                    void callMcp('initialize', {
                      protocolVersion: '2025-03-26',
                      capabilities: {},
                      clientInfo: { name: 'douyin-console-admin', version: '1.0.0' },
                    })
                  }
                >
                  {t('aiProxy.s835')}
                </Button>
                <Button size="sm" kind="primary" busy={busyMcp} onClick={() => void callMcp('tools/list', {})}>
                  {t('aiProxy.s836')}
                </Button>
              </div>
            }
          >
            <Stack gap={12}>
              <div className="aip-endpoints">
                <span className="aip-endpoint-chip">
                  MCP Endpoint: {status?.mcp_url || `http://127.0.0.1:${proxyPortInput}/mcp`}
                  <CopyButton text={status?.mcp_url || `http://127.0.0.1:${proxyPortInput}/mcp`} label={t('aiProxy.s128')} />
                </span>
                {mcpSessionId && <Badge tone="ok">Session: {mcpSessionId}</Badge>}
              </div>

              <div className="aip-grid-2">
                <Field label={t('aiProxy.s837')}>
                  {mcpTools.length ? (
                    <Select
                      value={mcpSelectedTool}
                      onChange={setMcpSelectedTool}
                      options={mcpTools.map((toolItem) => ({ value: toolItem.name, label: `${toolItem.name}${toolItem.description ? ` — ${toolItem.description.slice(0, 36)}` : ''}` }))}
                    />
                  ) : (
                    <Input value={mcpSelectedTool} onChange={setMcpSelectedTool} placeholder="list_dir / read_file / write_file ..." />
                  )}
                </Field>
                <Field label={t('aiProxy.s838')}>
                  <Input value={mcpArgsJson} onChange={setMcpArgsJson} placeholder='{"path": "."}' />
                </Field>
              </div>

              <div>
                <Button
                  size="sm"
                  kind="primary"
                  busy={busyMcp}
                  onClick={() => {
                    try {
                      const args = JSON.parse(mcpArgsJson || '{}') as Record<string, unknown>
                      void callMcp('tools/call', { name: mcpSelectedTool, arguments: args })
                    } catch (e) {
                      setErr(new Error(t('aiProxy.tpl.argsJsonErr', { msg: errMsg(e) })))
                    }
                  }}
                >
                  {t('aiProxy.s839')}
                </Button>
              </div>

              <div className="aip-terminal">
                {mcpOutput || t('aiProxy.s840')}
              </div>
            </Stack>
          </Card>
        </Stack>
      )}

      {/* ==================== 弹窗 ==================== */}
      {isAdmin && (
        <Modal open={showAcctImport} title={t('aiProxy.s841')} onClose={() => setShowAcctImport(false)}>
          <Stack gap={10}>
            <div className="muted" style={{ fontSize: 12.5 }}>
              {t('aiProxy.s842')} <code>accounts.json</code> {t('aiProxy.s843')}
            </div>
            <Textarea
              value={importAcctText}
              onChange={setImportAcctText}
              rows={8}
              placeholder='{"user@example.com": {"email": "user@example.com", "pro": true, "session": {"cookies": {...}}}}'
            />
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <Button onClick={() => setShowAcctImport(false)}>{t('aiProxy.s322')}</Button>
              <Button kind="primary" onClick={() => void handleImportAccounts()}>{t('aiProxy.s844')}</Button>
            </div>
          </Stack>
        </Modal>
      )}

      {tab === 'history' && (
        <ProxyTaskHistoryPanel
          provider="mistral"
          title={t('aiProxy.s845')}
          subtitle={t('aiProxy.s846')}
        />
      )}

      {isAdmin && (
        <Modal open={showLocalImport} title={t('aiProxy.s847')} onClose={() => setShowLocalImport(false)}>
          <Stack gap={10}>
            <div className="muted" style={{ fontSize: 12.5 }}>
              {t('aiProxy.s340')} <code>accounts.json</code>、<code>cards.txt</code>、<code>feimao_tokens.txt</code>、<code>proxy_key.txt</code>、<code>cookies/</code>{t('aiProxy.s848')}
            </div>
            <Field label={t('aiProxy.s343')}>
              <Input value={localImportDir} onChange={setLocalImportDir} placeholder="C:\path\to\mistral-data" />
            </Field>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <Button onClick={() => setShowLocalImport(false)}>{t('aiProxy.s322')}</Button>
              <Button kind="primary" busy={busyLocalImport} disabled={!localImportDir.trim()} onClick={() => void handleImportLocal()}>{t('aiProxy.s344')}</Button>
            </div>
          </Stack>
        </Modal>
      )}
    </Stack>
  )

  if (props.embedded) return body
  return (
    <Page fullWidth title={t('aiProxy.s849')} desc={t('aiProxy.s850')}>
      {body}
    </Page>
  )
}
