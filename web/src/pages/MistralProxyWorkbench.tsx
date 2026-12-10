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

type MistralTab = 'chat' | 'pool' | 'usage' | 'history' | 'admin_register' | 'admin_assets' | 'admin_mcp'
type MistralGuideStep = 'service' | 'pool' | 'chat' | 'usage'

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
    return '账号额度触发限流，正在冷却恢复中'
  }
  if (/\b401\b/.test(text) || lower.includes('unauthorized') || lower.includes('invalid')) {
    return '账号登录凭证已失效，需重新登录或更换'
  }
  if (/\b402\b/.test(text) || lower.includes('budget') || lower.includes('quota') || lower.includes('exhausted')) {
    return '账号配额已耗尽'
  }
  if (/\b403\b/.test(text) || lower.includes('forbidden')) {
    return '账号权限受限或被风控拦截'
  }
  if (/\b(408|502|503|504)\b/.test(text) || lower.includes('timeout')) {
    return '上游服务连接超时或暂不可用'
  }
  if (text.includes('{') || text.includes('}')) {
    return '账号请求异常，请联系管理员查看详情'
  }
  return text.length > 96 ? `${text.slice(0, 96)}…` : text
}

function errMsg(e: unknown): string {
  if (e instanceof Error) return e.message
  return String(e)
}

export default function MistralProxyWorkbench(props: { embedded?: boolean }) {
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()
  const [tab, setTab] = useState<MistralTab>('chat')
  const [guideStep, setGuideStep] = useState<MistralGuideStep>('service')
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
  const [systemPrompt, setSystemPrompt] = useState('')
  const [reasoningEffort, setReasoningEffort] = useState<'' | 'low' | 'medium' | 'high'>('')
  const [imageUrl, setImageUrl] = useState('')
  const [streamOn, setStreamOn] = useState(true)
  const [webSearchOn, setWebSearchOn] = useState(true)
  const [searchQuery, setSearchQuery] = useState('')
  const [searchOut, setSearchOut] = useState('')
  const [busySearch, setBusySearch] = useState(false)
  const [temperature, setTemperature] = useState('0.6')
  const [maxTokens, setMaxTokens] = useState('2048')
  const [promptInput, setPromptInput] = useState('')
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [sending, setSending] = useState(false)
  const abortRef = useRef<AbortController | null>(null)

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
    if (!ready) {
      setGuideStep('service')
    } else if ((status.accounts_count ?? 0) === 0) {
      setGuideStep('pool')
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
      notify(act === 'stop' ? 'Mistral 反代与任务引擎已停止' : `Mistral 双引擎已就绪 (反代:${res.proxy_port} / 引擎:${res.gui_port})`)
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
      notify('已触发 Mistral 反代池热重载')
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
      notify(`已同步至控制台大模型底座 (${res.provider_id})，新增模型 ${(res.added_models || []).length} 个`)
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
      notify(`已迁移本地文件：${(res.copied || []).join(', ') || '无匹配文件'}`)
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
            .map((h, idx) => `[${idx + 1}] ${h.title || ''}\nURL: ${h.url || ''}\n摘要: ${h.snippet || ''}`)
            .join('\n\n')
          effectiveSystem = [
            effectiveSystem,
            '以下是实时联网检索结果（DuckDuckGo 优先，自动兜底），请结合最新检索事实回答并在必要时注明来源链接：',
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
                accText += `\n[错误] ${JSON.stringify(ev.error)}`
              }
              const choice = ((ev.choices as Record<string, unknown>[]) || [])[0]
              const delta = choice?.delta as Record<string, unknown> | undefined
              if (delta?.content) accText += String(delta.content)
              if (delta?.reasoning_content) accReason += String(delta.reasoning_content)
              setMessages((prev) => {
                const copy = [...prev]
                copy[copy.length - 1] = { role: 'assistant', content: accText, reasoning: accReason }
                return copy
              })
            } catch {
              /* ignore */
            }
          }
        }
      }
    } catch (e) {
      if ((e as { name?: string })?.name !== 'AbortError') {
        setErr(e)
        setMessages((prev) => {
          const copy = [...prev]
          copy[copy.length - 1] = { role: 'assistant', content: `[请求失败] ${errMsg(e)}` }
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
      notify(`调度策略已切换为 ${next}`)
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
      notify(`客户端形态已热切换为 ${next === 'desktop' ? 'LeChat-Desktop' : 'Web 浏览器'}`)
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
      notify(generate ? '已随机生成新 API Key 并热生效' : '自定义 API Key 已保存并热生效')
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
      notify(`账号导入成功：新增 ${res.added ?? 0}，更新 ${res.updated ?? 0}，当前总计 ${res.total ?? 0}`)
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
      notify(`已发起内置引擎自动注册任务 (mode=${regMode}, count=${regCount})`)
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
      notify(`已停止注册任务 ${id}`)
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
          setStreamStatus(`连接中断: ${errMsg(e)}`)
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
      notify(`已启动任务 ${runAction} (${res.taskId || ''})`)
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
      notify(`已终止任务 ${id}`)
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
      notify(`配置文件 ${selectedCfgFile} 已保存`)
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
      notify(`卡池已保存：有效 ${res.valid ?? 0} 张，无效 ${res.invalid ?? 0}，去重 ${res.dup ?? 0}`)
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
      notify(`肥猫猫临时邮箱 Token 池已保存：有效 ${res.saved ?? 0} 条`)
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
      notify('临时邮箱 Token 连通性与额度测试完成')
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
        setErr(new Error('MCP 请求超时 (60s)，请检查本地文件 MCP 服务状态'))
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
    else if (nextTab === 'chat') setGuideStep(enginesReady ? 'chat' : 'service')
    else setGuideStep('service')
  }, [enginesReady])

  const handleGuideStepChange = useCallback((step: MistralGuideStep) => {
    userPickedTabRef.current = true
    if (step === 'service') {
      setGuideStep('service')
      if (!enginesReady) {
        heroRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
        notify('请点击上方「▶ 启动双引擎」启动 Mistral 反代与任务引擎')
      } else if (accountsCount === 0) {
        setTab('pool')
        setGuideStep('pool')
      } else if (isAdmin) {
        setTab('admin_register')
      } else {
        setTab('pool')
        setGuideStep('pool')
      }
      return
    }
    setGuideStep(step)
    setTab(step)
  }, [enginesReady, accountsCount, isAdmin, notify])

  const guideSteps = useMemo<WizardStepDef<MistralGuideStep>[]>(() => {
    if (!showDetails) {
      return [
        {
          id: 'service',
          title: '准备服务',
          desc: enginesReady ? '服务已就绪，可直接进入下一步' : '点击一键启动 Mistral 服务',
          done: enginesReady,
          badge: enginesReady ? '已就绪' : '未启动',
        },
        {
          id: 'pool',
          title: '可用账号',
          desc: '确认当前有可用账号即可开始对话',
          done: accountsCount > 0,
          lockReason: '请先在第 1 步启动服务',
          badge: accountsCount > 0 ? `${accountsCount} 个` : '待准备',
        },
        {
          id: 'chat',
          title: '在线对话',
          desc: '选择模型并支持联网搜索实时问答',
          done: messages.length > 0,
          lockReason: '请先启动服务并确认有可用账号',
          badge: messages.length > 0 ? `${messages.length} 条对话` : '去对话',
        },
        {
          id: 'usage',
          title: '使用记录',
          desc: '查看近期对话次数与今日用量',
          done: usageCount > 0,
          lockReason: '请先完成对话体验后再查看使用记录',
          badge: usageCount > 0 ? `${fmtNum(usageCount)} 次` : '暂无',
        },
      ]
    }
    return [
      {
        id: 'service',
        title: '启动双引擎',
        desc: status?.proxy_running && status?.gui_running
          ? `反代:${status.proxy_port} · 引擎:${status.gui_port}`
          : status?.proxy_running
            ? `反代:${status.proxy_port} 已运行`
            : '启动反代服务与任务调度双引擎',
        done: enginesReady,
        badge: status?.proxy_running && status?.gui_running
          ? '双引擎在线'
          : status?.proxy_running
            ? '反代在线'
            : '未启动',
      },
      {
        id: 'pool',
        title: '账号入池',
        desc: '导入账号或自动注册入池并配置轮询策略',
        done: accountsCount > 0,
        lockReason: '请先在第 1 步启动 Mistral 双引擎后再管理账号池',
        badge: accountsCount > 0 ? `${accountsCount} 个` : '待入池',
      },
      {
        id: 'chat',
        title: '对话测试与接入底座',
        desc: '验证多模型流式对话、复制接入密钥并同步大模型底座',
        done: (isAdmin ? Boolean(proxyKey) : true) && messages.length > 0,
        lockReason: '请先让至少 1 个 Mistral 账号入池后再进行对话测试',
        badge: messages.length > 0 ? `${messages.length} 条对话` : '待测试',
      },
      {
        id: 'usage',
        title: '用量与审计',
        desc: '查看持久化请求量、Token 消耗与实时进程用量',
        done: usageCount > 0,
        lockReason: '请先完成对话测试后再查看用量与审计看板',
        badge: usageCount > 0 ? `${fmtNum(usageCount)} 次` : '暂无用量',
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
  ])

  const tabsList = useMemo(() => {
    const base: { key: MistralTab; label: string; count?: number }[] = [
      { key: 'chat', label: '💬 模型与对话测试' },
      { key: 'pool', label: '👥 账号库与调度', count: accountsCount },
      { key: 'usage', label: '📊 用量看板' },
      { key: 'history', label: '📜 历史任务与过程' },
    ]
    if (isAdmin) {
      base.push(
        { key: 'admin_register', label: '🤖 批量注册与流水线' },
        { key: 'admin_assets', label: '💳 卡池与临时邮箱' },
        { key: 'admin_mcp', label: '🧰 本地文件 MCP' },
      )
    }
    return base
  }, [isAdmin, accountsCount])

  const body = (
    <Stack gap={14}>
      {err ? <ErrorBox error={err} onClose={() => setErr(null)} /> : null}
      {toast ? <div className="aip-toast">✅ {toast}</div> : null}

      {/* 服务控制与双引擎状态 Hero */}
      {showDetails ? (
        <div className="aip-hero" ref={heroRef}>
          <div className="aip-hero-top">
            <div className="aip-hero-title">
              <span style={{ fontSize: 22 }}>🌪️</span>
              <h2>Mistral 反代网关与账号池工作台</h2>
              <Badge tone={status?.proxy_running ? 'ok' : 'warn'}>
                反代:{status?.proxy_port || proxyPortInput} {status?.proxy_running ? `运行中 (PID ${status.proxy_pid})` : '未启动'}
              </Badge>
              <Badge tone={status?.gui_running ? 'ok' : 'warn'}>
                任务引擎:{status?.gui_port || guiPortInput} {status?.gui_running ? `运行中 (PID ${status.gui_pid})` : '未启动'}
              </Badge>
              {isAdmin ? <Badge tone="info">管理员全权视图</Badge> : <Badge tone="neutral">反代用户视图</Badge>}
            </div>
            <div className="aip-hero-actions">
              {isAdmin && (
                <>
                  <Input value={proxyPortInput} onChange={setProxyPortInput} placeholder="8799" style={{ width: 78 }} />
                  <Input value={guiPortInput} onChange={setGuiPortInput} placeholder="8790" style={{ width: 78 }} />
                </>
              )}
              {!status?.running ? (
                <Button
                  kind="primary"
                  size="sm"
                  busy={busySvc}
                  disabled={accountsCount === 0}
                  title={accountsCount === 0 ? '未绑定任何账号，请先导入账号或批量注册后再启动反代' : undefined}
                  onClick={() => void controlService('start')}
                >
                  {accountsCount === 0 ? '▶ 启动反代（需先绑号）' : '▶ 启动双引擎'}
                </Button>
              ) : isAdmin ? (
                <>
                  <Button size="sm" busy={busySvc} onClick={() => void controlService('restart')}>🔄 重启</Button>
                  <Button kind="danger" size="sm" busy={busySvc} onClick={() => void controlService('stop')}>⏹ 停止</Button>
                </>
              ) : null}
              {isAdmin && (
                <Button size="sm" onClick={() => void handleReloadPool()}>♻️ 热重载池</Button>
              )}
              <Button size="sm" kind="ghost" onClick={() => void loadStatus()}>刷新</Button>
              <Button size="sm" kind="ghost" onClick={() => setShowLogs((v) => !v)}>
                {showLogs ? '隐藏日志' : '运行日志'}
              </Button>
              {isAdmin && (
                <>
                  <Button size="sm" kind="primary" onClick={() => void handleSyncLlm()}>🔗 接入大模型底座</Button>
                  <Button size="sm" onClick={() => setShowLocalImport(true)}>📂 从本机目录迁移</Button>
                </>
              )}
            </div>
          </div>
          <div className="aip-endpoints">
            <span className="aip-endpoint-chip">
              OpenAI Base: {status?.base_url || `http://127.0.0.1:${proxyPortInput}/v1`}
              <CopyButton text={status?.base_url || `http://127.0.0.1:${proxyPortInput}/v1`} label="复制" />
            </span>
            {isAdmin && proxyKey && (
              <span className="aip-endpoint-chip">
                API Key: {proxyKey.slice(0, 14)}…{proxyKey.slice(-4)}
                <CopyButton text={proxyKey} label="复制 Key" />
              </span>
            )}
            <span className="muted">数据目录：{status?.data_dir || 'console/data/plugins/mistral.pool.proxy'}</span>
          </div>
          {showLogs && (
            <div className="aip-grid-2">
              <div>
                <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>反代进程日志 (reverse_proxy.mjs)</div>
                <div className="aip-terminal">
                  {(status?.proxy_logs_tail || []).join('\n') || '（暂无输出）'}
                </div>
              </div>
              <div>
                <div className="muted" style={{ fontSize: 12, marginBottom: 4 }}>任务引擎日志 (gui.mjs)</div>
                <div className="aip-terminal">
                  {(status?.gui_logs_tail || []).join('\n') || '（暂无输出）'}
                </div>
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="simple-kpi-strip" ref={heroRef}>
          <div className="simple-kpi-item">
            <span>🌪️ Mistral AI 助手</span>
            <strong>{status?.running ? '🟢 已就绪' : '⚪ 未启动'}</strong>
          </div>
          <div className="simple-kpi-item">
            <span>可用账号</span>
            <strong>{accountsCount} 个</strong>
          </div>
          <div style={{ marginLeft: 'auto', display: 'flex', gap: 8, alignItems: 'center' }}>
            {!status?.running && (
              <Button
                kind="primary"
                size="sm"
                busy={busySvc}
                disabled={accountsCount === 0}
                title={accountsCount === 0 ? '未绑定任何账号，禁止启动空反代' : undefined}
                onClick={() => void controlService('start')}
              >
                {accountsCount === 0 ? '需先绑定账号' : '▶ 一键启动服务'}
              </Button>
            )}
            <Button size="sm" kind="ghost" onClick={() => void loadStatus()}>🔄 刷新状态</Button>
          </div>
        </div>
      )}

      {/* 紧凑型上手引导向导条（极简视图下仅保留单层向导，避免与双 Tab 栏重复） */}
      <StepWizardBar
        compact
        title={showDetails ? 'Mistral 反代上手向导' : '使用步骤'}
        steps={guideSteps}
        activeId={guideStep}
        onChange={handleGuideStepChange}
      />

      {showDetails && (
        <Tabs tabs={tabsList} active={tab} onChange={(k) => handleTabChange(k as MistralTab)} />
      )}

      {!status?.running && (
        <Card title={showDetails ? '服务尚未启动' : '准备服务'}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
            <span className="muted">
              {showDetails
                ? '点击上方「▶ 启动双引擎」拉起 Mistral 纯协议反代服务与任务引擎（支持 0 账号空池先启动，再导入或注册账号）。'
                : '点击右侧「▶ 一键启动服务」，等待几秒即可开始使用 Mistral AI 对话，无需复杂配置。'}
            </span>
            <Button kind="primary" busy={busySvc} onClick={() => void controlService('start')}>
              {showDetails ? '▶ 立即启动 Mistral 反代' : '▶ 一键启动服务'}
            </Button>
          </div>
        </Card>
      )}

      {/* ==================== TAB 1: 模型与对话测试 ==================== */}
      {tab === 'chat' && (
        <Stack gap={14}>
          <SimpleGuideBox
            step={3}
            title="选择模型直接开始对话"
            summary="在下方挑一个模型，输入问题点「发送」即可实时体验回复；需要查最新资料时打开「联网搜索」即可。"
          />
          <Card
            title={showDetails ? 'OpenAI 兼容多模型 & 多模态在线测试' : 'Mistral 在线对话体验'}
            subtitle={showDetails ? '覆盖 Mistral Large 4.0 / Medium / Small / ZAI GLM 5.3 / DeepSeek V4.1 Flash，支持流式输出、推理强度与图片 URL 多模态输入' : undefined}
          >
            <Stack gap={12}>
              {showDetails ? (
                <>
                  <div className="aip-grid-3">
                    <Field label="模型">
                      <Select
                        value={selectedModel}
                        onChange={setSelectedModel}
                        options={models.map((m) => ({ value: m, label: m }))}
                      />
                    </Field>
                    <Field label="推理深度 (reasoning_effort)">
                      <Select<'' | 'low' | 'medium' | 'high'>
                        value={reasoningEffort}
                        onChange={setReasoningEffort}
                        options={[
                          { value: '', label: '默认（关闭/自动）' },
                          { value: 'low', label: 'low' },
                          { value: 'medium', label: 'medium' },
                          { value: 'high', label: 'high' },
                        ]}
                      />
                    </Field>
                    <Field label="温度 / 最大 Token">
                      <div style={{ display: 'flex', gap: 8 }}>
                        <Input value={temperature} onChange={setTemperature} placeholder="0.6" />
                        <Input value={maxTokens} onChange={setMaxTokens} placeholder="2048" />
                      </div>
                    </Field>
                  </div>
                  <div className="aip-grid-2">
                    <Field label="System Prompt（可选）">
                      <Input value={systemPrompt} onChange={setSystemPrompt} placeholder="系统人设指令..." />
                    </Field>
                    <Field label="多模态图片 URL（可选，随下条消息发送）">
                      <Input value={imageUrl} onChange={setImageUrl} placeholder="https://... 或 data:image/png;base64,..." />
                    </Field>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                    <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'center' }}>
                      <Toggle checked={streamOn} onChange={setStreamOn} label="启用 SSE 流式响应" />
                      <Toggle checked={webSearchOn} onChange={setWebSearchOn} label="🦆 开启 DuckDuckGo 联网搜索" />
                    </div>
                    <div style={{ display: 'flex', gap: 8 }}>
                      <Button size="sm" onClick={() => void loadModelsAndKey()}>刷新模型</Button>
                      <Button size="sm" kind="ghost" onClick={() => setMessages([])}>清空对话</Button>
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
                    <Toggle checked={webSearchOn} onChange={setWebSearchOn} label="🌐 开启联网搜索" />
                  </div>
                  <Button size="sm" kind="ghost" onClick={() => setMessages([])}>清空对话</Button>
                </div>
              )}

              <div className="aip-chat-box">
                {!messages.length ? (
                  <Empty label="暂无对话" hint="在下方输入问题，立即开始对话体验" />
                ) : (
                  messages.map((m, i) => (
                    <div key={i} className={`aip-msg ${m.role === 'user' ? 'aip-msg-user' : 'aip-msg-assistant'}`}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 4 }}>
                        {m.role === 'user' ? '🧑 你' : `🌪️ ${selectedModel}`}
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
                <Textarea value={promptInput} onChange={setPromptInput} rows={3} placeholder="输入你想问的内容..." style={{ flex: 1 }} />
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <Button kind="primary" busy={sending} onClick={() => void sendChat()}>发送</Button>
                  {sending && (
                    <Button kind="danger" size="sm" onClick={() => abortRef.current?.abort()}>中止</Button>
                  )}
                </div>
              </div>
            </Stack>
          </Card>

          {showDetails && (
            <>
              <Card title="🦆 DuckDuckGo 联网搜索测试" subtitle="支持 DuckDuckGo HTML / Lite / Instant API，节点超时时自动降级公网搜索">
                <Stack gap={8}>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Input value={searchQuery} onChange={setSearchQuery} placeholder="输入联网搜索关键词..." />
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
                      搜索
                    </Button>
                  </div>
                  {searchOut && <div className="aip-terminal">{searchOut}</div>}
                </Stack>
              </Card>

              <Card title="客户端接入配置 (OpenAI 兼容)">
                <div className="aip-code">{`curl -s "${status?.base_url || `http://127.0.0.1:${proxyPortInput}/v1`}/chat/completions" \\
  -H "Authorization: Bearer ${proxyKey || '<你的反代 API Key>'}" \\
  -H "Content-Type: application/json" \\
  -d '{"model":"${selectedModel}","messages":[{"role":"user","content":"你好"}]}'`}</div>
              </Card>
            </>
          )}
        </Stack>
      )}

      {/* ==================== TAB 2: 账号库与调度 ==================== */}
      {tab === 'pool' && (
        <Stack gap={14}>
          <SimpleGuideBox
            step={2}
            title="查看可用账号状态"
            summary="只要上方显示至少 1 个可用账号，就可以直接前往下一步开始对话体验。"
          />
          {showDetails && (
            <>
              <StatRow>
                <StatTile label="账号库总数" value={fmtNum(accounts.length)} />
                <StatTile label="Pro 账号数" value={fmtNum(accounts.filter((a) => a.pro).length)} />
                <StatTile label="有效入池数" value={fmtNum(accounts.filter((a) => a.valid !== false).length)} />
                <StatTile label="调度策略" value={strategy === 'pro-first' ? 'Pro 优先' : '混合轮询'} />
                <StatTile label="客户端形态" value={clientProfile === 'desktop' ? 'LeChat-Desktop' : 'Web'} />
              </StatRow>

              <div className={isAdmin ? 'aip-grid-3' : 'aip-grid-2'}>
                <Card title="账号池调度策略">
                  <Stack gap={10}>
                    <div className="muted" style={{ fontSize: 12 }}>支持实时热切换，429 触发后自动轮换下一个可用号。</div>
                    {isAdmin ? (
                      <div style={{ display: 'flex', gap: 8 }}>
                        <Button
                          size="sm"
                          kind={strategy === 'round-robin' ? 'primary' : 'default'}
                          onClick={() => void handleSaveStrategy('round-robin')}
                        >
                          Pro + Free 混合轮询
                        </Button>
                        <Button
                          size="sm"
                          kind={strategy === 'pro-first' ? 'primary' : 'default'}
                          onClick={() => void handleSaveStrategy('pro-first')}
                        >
                          Pro 优先 / Free 兜底
                        </Button>
                      </div>
                    ) : (
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        <Badge tone="info">
                          当前策略：{strategy === 'pro-first' ? 'Pro 优先 / Free 兜底' : 'Pro + Free 混合轮询'}
                        </Badge>
                        <span className="muted" style={{ fontSize: 12 }}>仅管理员可修改</span>
                      </div>
                    )}
                  </Stack>
                </Card>

                <Card title="客户端形态 (UA 标识)">
                  <Stack gap={10}>
                    <div className="muted" style={{ fontSize: 12 }}>热切换反代上报给上游的客户端形态（写入 client_profile.txt）。</div>
                    {isAdmin ? (
                      <div style={{ display: 'flex', gap: 8 }}>
                        <Button
                          size="sm"
                          kind={clientProfile === 'web' ? 'primary' : 'default'}
                          onClick={() => void handleSaveProfile('web')}
                        >
                          🌐 Web 浏览器形态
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
                          当前形态：{clientProfile === 'desktop' ? '💻 LeChat-Desktop' : '🌐 Web 浏览器形态'}
                        </Badge>
                        <span className="muted" style={{ fontSize: 12 }}>仅管理员可修改</span>
                      </div>
                    )}
                  </Stack>
                </Card>

                {isAdmin && (
                  <Card title="反代 API Key (proxy_key.txt)">
                    <Stack gap={8}>
                      <Input value={customKeyInput} onChange={setCustomKeyInput} placeholder="8-64 位字母数字._-" />
                      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                        <Button size="sm" kind="primary" onClick={() => void handleSaveKey(false)}>保存自定义 Key</Button>
                        <Button size="sm" onClick={() => void handleSaveKey(true)}>🎲 随机生成</Button>
                        {proxyKey && <CopyButton text={proxyKey} label="复制" />}
                      </div>
                    </Stack>
                  </Card>
                )}
              </div>
            </>
          )}

          <Card
            title={showDetails ? 'Mistral 账号库列表（脱敏视图）' : '可用账号列表'}
            actions={
              <div style={{ display: 'flex', gap: 8 }}>
                {isAdmin && showDetails && (
                  <>
                    <Button size="sm" kind="primary" onClick={() => setShowAcctImport(true)}>📥 导入账号 / Cookie</Button>
                    <Button size="sm" onClick={() => void handleReloadPool()}>♻️ 热重载池</Button>
                  </>
                )}
                <Button size="sm" kind="ghost" busy={loadingPool} onClick={() => void loadPoolAndAccounts()}>刷新</Button>
              </div>
            }
          >
            {!accounts.length ? (
              <Empty
                label="账号池为空"
                hint={isAdmin ? '点击「📥 导入账号 / Cookie」粘贴 accounts.json 或 Cookie 行立即入池' : '请联系管理员导入 Mistral 反代账号'}
              />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>邮箱</th>
                      <th>套餐等级</th>
                      <th>状态</th>
                      {showDetails && <th>卡尾号</th>}
                      {showDetails && <th>注册 / 巡检时间</th>}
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
                                      查看原始 JSON（仅管理员）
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
                              {a.valid === false ? '失效' : a.in_pool === false ? '未入池' : '可用'}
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
              <Card title="反代运行时实时池快照 (/admin/pool · 仅管理员)">
                <div className="aip-terminal">
                  {poolSnap ? JSON.stringify(poolSnap, null, 2) : '（反代未启动或暂无池快照）'}
                </div>
              </Card>
              <Card title="Vibe 桌面端登录态 & 账号深度体检报告（仅管理员）">
                <div className="aip-terminal">
                  {JSON.stringify({ vibe: vibeInfo, inspect_report: inspectReport }, null, 2)}
                </div>
              </Card>
            </div>
          ) : (
            <Card title="账号池运行状态摘要">
              <div className="muted" style={{ fontSize: 13 }}>
                当前共收录 {accounts.length} 个账号，有效可用 {accounts.filter((a) => a.valid !== false && a.in_pool !== false).length} 个
                {accounts.some((a) => a.valid === false)
                  ? `，其中 ${accounts.filter((a) => a.valid === false).length} 个存在异常（上方列表已展示具体原因）。`
                  : '，全部运行正常。'}
              </div>
            </Card>
          )}
        </Stack>
      )}

      {/* ==================== TAB 3: 用量看板 ==================== */}
      {tab === 'usage' && (
        <Stack gap={14}>
          <SimpleGuideBox
            step={4}
            title="查看近期使用次数与消耗"
            summary="这里展示你的 Mistral 对话请求次数与今日使用情况。"
          />
          <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
            <Button size="sm" busy={loadingUsage} onClick={() => void loadUsage()}>刷新用量统计</Button>
          </div>
          <StatRow>
            <StatTile
              label="累计请求"
              value={fmtNum(
                (usageData?.file?.total as Record<string, unknown>)?.requests ??
                (usageData?.live?.total as Record<string, unknown>)?.requests ??
                (usageData?.file?.totals as Record<string, unknown>)?.requests ??
                0,
              )}
              hint={
                (usageData?.file?.total as Record<string, unknown>)?.ok != null
                  ? `成功 ${fmtNum((usageData?.file?.total as Record<string, unknown>)?.ok)} 次`
                  : undefined
              }
            />
            <StatTile
              label="累计总 Tokens (估算)"
              value={fmtNum(
                (usageData?.file?.total as Record<string, unknown>)?.estTotalTokens ??
                (usageData?.live?.total as Record<string, unknown>)?.estTotalTokens ??
                (usageData?.file?.totals as Record<string, unknown>)?.total_tokens ??
                0,
              )}
              hint={
                (usageData?.file?.total as Record<string, unknown>)?.estCachedTokens != null
                  ? `缓存命中 ${fmtNum((usageData?.file?.total as Record<string, unknown>)?.estCachedTokens)}`
                  : undefined
              }
            />
            <StatTile
              label="今日请求"
              value={fmtNum(
                (usageData?.file?.today as Record<string, unknown>)?.requests ??
                (usageData?.live?.today as Record<string, unknown>)?.requests ??
                0,
              )}
            />
            <StatTile
              label="今日 Tokens (估算)"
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
              <Card title="持久化用量汇总 (usage_stats.json)">
                <div className="aip-terminal">
                  {usageData?.file ? JSON.stringify(usageData.file, null, 2) : '暂无历史用量数据'}
                </div>
              </Card>
              <Card title="反代进程实时用量 (/admin/usage)">
                <div className="aip-terminal">
                  {usageData?.live ? JSON.stringify(usageData.live, null, 2) : '反代未运行或暂无实时用量'}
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
            <span>🛡️ <strong>系统管理员专属：批量自动注册与任务流水线</strong> — 涵盖内置引擎即时自动注册 (Free/Pro/升Pro) 与全套 CLI 自动化脚本（批量注册、单号流水线、Cookie 登录、Pro 巡检、账号体检、待复测重检、Vibe 注入）。</span>
            <Button size="sm" onClick={() => void loadAdminRegister()}>刷新任务状态</Button>
          </div>

          <div className="aip-grid-2">
            {/* A: Pool-Engine 内置注册 */}
            <Card title="🚀 内置反代引擎实时自动注册 (/admin/register)" subtitle="纯协议自动创建临时邮箱、注册 Mistral、可选自动绑卡升 Pro 并直接热入反代池">
              <Stack gap={10}>
                <div className="aip-grid-3">
                  <Field label="注册模式">
                    <Select<'auto' | 'pro' | 'free' | 'upgrade'>
                      value={regMode}
                      onChange={setRegMode}
                      options={[
                        { value: 'auto', label: 'auto (有卡升Pro/无卡Free)' },
                        { value: 'pro', label: 'pro (强制绑卡升Pro)' },
                        { value: 'free', label: 'free (仅注册Free入池)' },
                        { value: 'upgrade', label: 'upgrade (已有Free升Pro)' },
                      ]}
                    />
                  </Field>
                  <Field label="目标数量">
                    <Input value={regCount} onChange={setRegCount} />
                  </Field>
                  <Field label="并发数">
                    <Input value={regConc} onChange={setRegConc} />
                  </Field>
                </div>
                <Button kind="primary" size="sm" onClick={() => void handleStartPoolRegister()}>
                  立即发起内置自动注册
                </Button>
                {regJobs.length > 0 && (
                  <div className="aip-table-wrap">
                    <table className="aip-table">
                      <thead>
                        <tr>
                          <th>Job ID</th>
                          <th>状态</th>
                          <th>成功/失败</th>
                          <th>操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {regJobs.map((j, idx) => {
                          const jid = String(j.id || idx)
                          return (
                            <tr key={jid}>
                              <td><code>{jid}</code></td>
                              <td><Badge tone={j.status === 'running' ? 'info' : j.status === 'done' ? 'ok' : 'warn'}>{String(j.status || '-')}</Badge></td>
                              <td>{fmtNum(j.succeeded ?? j.success ?? 0)} / {fmtNum(j.failed ?? 0)}</td>
                              <td>
                                {j.status === 'running' && (
                                  <Button size="sm" kind="danger" onClick={() => void handleStopPoolRegister(jid)}>停止</Button>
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
            <Card title="⚙️ CLI 自动化流水线调度 (/api/run)" subtitle="完整封装 batch_register / pipeline / mistral_login / pro_check / account_inspect / retest_pending / vibe_login">
              <Stack gap={10}>
                <div className="aip-grid-2">
                  <Field label="执行脚本">
                    <Select<'batch' | 'pipeline' | 'login' | 'procheck' | 'inspect' | 'retest' | 'vibelogin'>
                      value={runAction}
                      onChange={setRunAction}
                      options={[
                        { value: 'batch', label: 'batch — 批量自动注册 (batch_register.mjs)' },
                        { value: 'pipeline', label: 'pipeline — 单号全流程 (pipeline.mjs)' },
                        { value: 'login', label: 'login — 刷新登录 Cookie (mistral_login.mjs)' },
                        { value: 'procheck', label: 'procheck — Pro 订阅状态巡检 (pro_check.mjs)' },
                        { value: 'inspect', label: 'inspect — 深度体检额度/知识库 (account_inspect.mjs)' },
                        { value: 'retest', label: 'retest — 待复测账号重检 (retest_pending.mjs)' },
                        { value: 'vibelogin', label: 'vibelogin — 同步登录 Vibe 桌面端 (vibe_login.mjs)' },
                      ]}
                    />
                  </Field>
                  <Field label="配置文件（单号脚本用）">
                    <Select
                      value={runConfig}
                      onChange={setRunConfig}
                      options={
                        configs.length
                          ? configs.map((c) => ({ value: c.file, label: c.file }))
                          : [{ value: '', label: '（暂无配置文件）' }]
                      }
                    />
                  </Field>
                </div>
                <div className="aip-grid-3">
                  <Field label="批量数量">
                    <Input value={runCount} onChange={setRunCount} />
                  </Field>
                  <Field label="并发数">
                    <Input value={runConc} onChange={setRunConc} />
                  </Field>
                  <Field label="优惠码 (promo)">
                    <Input value={runPromo} onChange={setRunPromo} />
                  </Field>
                </div>
                <div className="aip-grid-2">
                  <Field label="指定账号邮箱（可选，login/procheck/inspect/vibelogin）">
                    <Input value={runEmail} onChange={setRunEmail} placeholder="留空则按配置或全量执行" />
                  </Field>
                  <Field label="上游 HTTP/SOCKS 代理（可选）">
                    <Input value={runProxy} onChange={setRunProxy} placeholder="http://127.0.0.1:7890" />
                  </Field>
                </div>
                {runAction === 'batch' && (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14 }}>
                    <Toggle checked={runSkipCard} onChange={setRunSkipCard} label="跳过绑卡 (Free)" />
                    <Toggle checked={runSkipAddress} onChange={setRunSkipAddress} label="跳过地址填写" />
                    <Toggle checked={runSkipRedeem} onChange={setRunSkipRedeem} label="跳过兑换优惠码" />
                    <Toggle checked={runDryRun} onChange={setRunDryRun} label="Dry-Run 演练" />
                  </div>
                )}
                <Button kind="primary" size="sm" onClick={() => void handleRunCliTask()}>
                  ▶ 启动脚本任务
                </Button>
              </Stack>
            </Card>
          </div>

          {/* 实时任务列表 + SSE 日志终端 */}
          <div className="aip-grid-2">
            <Card title="任务队列与执行历史">
              {!tasks.length ? (
                <Empty label="暂无执行任务" />
              ) : (
                <div className="aip-table-wrap">
                  <table className="aip-table">
                    <thead>
                      <tr>
                        <th>任务 ID / 动作</th>
                        <th>状态</th>
                        <th>开始时间</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {tasks.map((t) => (
                        <tr key={t.id}>
                          <td>
                            <strong>{t.action}</strong>
                            <div className="muted" style={{ fontSize: 11 }}>{t.id}</div>
                          </td>
                          <td>
                            <Badge tone={t.status === 'running' ? 'info' : t.status === 'done' ? 'ok' : 'bad'}>
                              {t.status}{t.exitCode != null ? ` (${t.exitCode})` : ''}
                            </Badge>
                          </td>
                          <td className="muted" style={{ fontSize: 12 }}>{fmtTime(t.startedAt)}</td>
                          <td>
                            <div className="aip-row-actions">
                              <Button size="sm" kind="ghost" onClick={() => openTaskStream(t.id)}>实时日志</Button>
                              {t.status === 'running' && (
                                <Button size="sm" kind="danger" onClick={() => void handleStopCliTask(t.id)}>终止</Button>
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

            <Card title={`实时 SSE 日志终端 ${streamTaskId ? `(${streamTaskId} · ${streamStatus})` : ''}`}>
              <div className="aip-terminal">
                {streamLines.length ? streamLines.join('\n') : '点击左侧任务的「实时日志」即可订阅实时输出流'}
              </div>
            </Card>
          </div>

          {/* 配置文件编辑 + 批量结果与历史日志 */}
          <div className="aip-grid-2">
            <Card
              title="单号配置文件编辑 (mistral_config / test_*_config.json)"
              actions={<Button size="sm" kind="primary" disabled={!selectedCfgFile} onClick={() => void handleSaveConfig()}>保存配置</Button>}
            >
              <Stack gap={10}>
                <Field label="选择配置文件">
                  <Select
                    value={selectedCfgFile}
                    onChange={setSelectedCfgFile}
                    options={
                      configs.length
                        ? configs.map((c) => ({ value: c.file, label: c.file }))
                        : [{ value: '', label: '（数据目录暂无配置文件，可从本机目录迁移）' }]
                    }
                  />
                </Field>
                <div className="aip-grid-3">
                  <Field label="First Name"><Input value={cfgFirst} onChange={setCfgFirst} /></Field>
                  <Field label="Last Name"><Input value={cfgLast} onChange={setCfgLast} /></Field>
                  <Field label="Promo Code"><Input value={cfgPromo} onChange={setCfgPromo} /></Field>
                </div>
                <div className="aip-grid-2">
                  <Field label="替换卡号（留空保持原卡）"><Input value={cfgCardNum} onChange={setCfgCardNum} placeholder="12-19 位卡号" /></Field>
                  <Field label="月 / 年 / CVC">
                    <div style={{ display: 'flex', gap: 6 }}>
                      <Input value={cfgCardMonth} onChange={setCfgCardMonth} placeholder="MM" />
                      <Input value={cfgCardYear} onChange={setCfgCardYear} placeholder="YY" />
                      <Input value={cfgCardCvc} onChange={setCfgCardCvc} placeholder="CVC" />
                    </div>
                  </Field>
                </div>
              </Stack>
            </Card>

            <Card title="最近批量注册结果 & batch_logs 归档">
              <Stack gap={10}>
                {batchResults && (
                  <div className="aip-code">
                    最近汇总：成功 {String(batchResults.success ?? 0)} / 失败 {String(batchResults.failed ?? 0)}（开始于 {String(batchResults.started_at || '-')}）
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
                  {!batchLogs.length && <span className="muted">暂无 batch_logs 文件</span>}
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
            <span>🛡️ <strong>系统管理员专属：银行卡池 (cards.txt) 与肥猫猫临时邮箱接码 Token 池 (feimao_tokens.txt)</strong> — 仅存放在本插件私有隔离数据目录，不进入代码仓库，普通用户无权查看或写入。</span>
            <Button size="sm" busy={busyAssets} onClick={() => void loadAdminAssets()}>刷新</Button>
          </div>

          <div className="aip-grid-2">
            <Card
              title="💳 银行卡池管理 (cards.txt)"
              subtitle="支持每行 卡号|月|年|CVC（自动执行 Luhn 校验、去重与已用卡跳过）"
              actions={<Button size="sm" kind="primary" busy={busyAssets} onClick={() => void handleSaveCards()}>保存卡池</Button>}
            >
              <Stack gap={10}>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Badge tone="ok">可用卡：{fmtNum(cardsMeta?.pool ?? 0)}</Badge>
                  <Badge tone="neutral">已用跳过：{fmtNum(cardsMeta?.used ?? 0)}</Badge>
                  <Badge tone="info">有效录入：{fmtNum(cardsMeta?.valid ?? 0)}</Badge>
                  {Array.isArray(cardsMeta?.usedCards) && (
                    <Badge tone="neutral">绑卡记录：{fmtNum((cardsMeta?.usedCards as unknown[]).length)}</Badge>
                  )}
                </div>
                <Textarea
                  value={cardsText}
                  onChange={setCardsText}
                  rows={12}
                  placeholder="# 每行一张：卡号|月|年|CVC&#10;4242424242424242|12|29|123"
                />
              </Stack>
            </Card>

            <Card
              title="📧 肥猫猫临时邮箱接码 Token 池 (feimao_tokens.txt)"
              subtitle="每行一个站点登录 Token（# 注释），注册流水线自动轮询并支持实时连通与额度探活"
              actions={
                <div style={{ display: 'flex', gap: 8 }}>
                  <Button size="sm" busy={busyAssets} onClick={() => void handleTestTokens()}>🧪 探活测额</Button>
                  <Button size="sm" kind="primary" busy={busyAssets} onClick={() => void handleSaveTokens()}>保存 Token 池</Button>
                </div>
              }
            >
              <Stack gap={10}>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Badge tone="ok">有效 Token：{fmtNum(tokensMeta?.count ?? 0)}</Badge>
                  <Badge tone="warn">格式无效：{fmtNum(tokensMeta?.invalid ?? 0)}</Badge>
                </div>
                <Textarea
                  value={tokensText}
                  onChange={setTokensText}
                  rows={10}
                  placeholder="# 每行一个肥猫猫邮箱登录 Token"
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
            <span>⚠️ <strong>高危管理员专属：内置本地文件系统 MCP (local-fs-mcp)</strong> — 可通过 JSON-RPC Streamable HTTP 读写宿主机本地文件与目录，仅允许系统管理员在后端 RBAC 校验通过后调用。</span>
          </div>

          <Card
            title="🧰 Streamable HTTP MCP 调试台 (/mcp)"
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
                  1. initialize 握手
                </Button>
                <Button size="sm" kind="primary" busy={busyMcp} onClick={() => void callMcp('tools/list', {})}>
                  2. 枚举工具 (tools/list)
                </Button>
              </div>
            }
          >
            <Stack gap={12}>
              <div className="aip-endpoints">
                <span className="aip-endpoint-chip">
                  MCP Endpoint: {status?.mcp_url || `http://127.0.0.1:${proxyPortInput}/mcp`}
                  <CopyButton text={status?.mcp_url || `http://127.0.0.1:${proxyPortInput}/mcp`} label="复制" />
                </span>
                {mcpSessionId && <Badge tone="ok">Session: {mcpSessionId}</Badge>}
              </div>

              <div className="aip-grid-2">
                <Field label="目标 MCP 工具名 (tools/call)">
                  {mcpTools.length ? (
                    <Select
                      value={mcpSelectedTool}
                      onChange={setMcpSelectedTool}
                      options={mcpTools.map((t) => ({ value: t.name, label: `${t.name}${t.description ? ` — ${t.description.slice(0, 36)}` : ''}` }))}
                    />
                  ) : (
                    <Input value={mcpSelectedTool} onChange={setMcpSelectedTool} placeholder="list_dir / read_file / write_file ..." />
                  )}
                </Field>
                <Field label="调用参数 JSON (arguments)">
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
                      setErr(new Error(`arguments JSON 格式错误: ${errMsg(e)}`))
                    }
                  }}
                >
                  ▶ 执行 tools/call
                </Button>
              </div>

              <div className="aip-terminal">
                {mcpOutput || '点击上方「1. initialize 握手」或「2. 枚举工具」开始调试本地文件 MCP'}
              </div>
            </Stack>
          </Card>
        </Stack>
      )}

      {/* ==================== 弹窗 ==================== */}
      {isAdmin && (
        <Modal open={showAcctImport} title="导入 Mistral 账号或 Cookie" onClose={() => setShowAcctImport(false)}>
          <Stack gap={10}>
            <div className="muted" style={{ fontSize: 12.5 }}>
              支持直接粘贴 <code>accounts.json</code> 完整 JSON 对象/数组，或每行一条 Mistral 网页端 Cookie 字符串；导入后自动触发反代账号池热重载。
            </div>
            <Textarea
              value={importAcctText}
              onChange={setImportAcctText}
              rows={8}
              placeholder='{"user@example.com": {"email": "user@example.com", "pro": true, "session": {"cookies": {...}}}}'
            />
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <Button onClick={() => setShowAcctImport(false)}>取消</Button>
              <Button kind="primary" onClick={() => void handleImportAccounts()}>确认导入并热重载</Button>
            </div>
          </Stack>
        </Modal>
      )}

      {tab === 'history' && (
        <ProxyTaskHistoryPanel
          provider="mistral"
          title="📜 Mistral 反代 · 历史任务与详细过程"
          subtitle="记录所有 Mistral 对话与联网搜索任务，点击可查看逐阶段执行过程、参数与完整响应"
        />
      )}

      {isAdmin && (
        <Modal open={showLocalImport} title="从宿主机目录迁移 Mistral 数据" onClose={() => setShowLocalImport(false)}>
          <Stack gap={10}>
            <div className="muted" style={{ fontSize: 12.5 }}>
              将把源目录中的 <code>accounts.json</code>、<code>cards.txt</code>、<code>feimao_tokens.txt</code>、<code>proxy_key.txt</code>、<code>cookies/</code>、配置文件与用量统计复制到本插件隔离数据目录（自动备份旧文件），不修改源目录。
            </div>
            <Field label="源目录路径">
              <Input value={localImportDir} onChange={setLocalImportDir} placeholder="C:\path\to\mistral-data" />
            </Field>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <Button onClick={() => setShowLocalImport(false)}>取消</Button>
              <Button kind="primary" busy={busyLocalImport} disabled={!localImportDir.trim()} onClick={() => void handleImportLocal()}>开始迁移</Button>
            </div>
          </Stack>
        </Modal>
      )}
    </Stack>
  )

  if (props.embedded) return body
  return (
    <Page fullWidth title="🌪️ Mistral 反代网关" desc="多账号 Pro/Free 轮询池、OpenAI 兼容反代、批量自动注册、卡池邮箱与本地文件 MCP">
      {body}
    </Page>
  )
}
