import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { t, useLang } from '../i18n'
import { api, getConsoleToken } from '../api'
import { useAuth } from '../AuthContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { getDeviceFingerprint } from '../lib/fingerprint'
import { createRafBatcher } from '../lib/useProxyStream'
import { usePermissions } from '../hooks/usePermissions'
import { useViewMode } from '../hooks/useViewMode'
import { HelpTipPopover } from '../components/HelpTip'
import { toast } from '../components/Toast'
import ProxyTaskHistoryPanel from '../components/ProxyTaskHistoryPanel'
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
  Mono,
  Stack,
  Toggle,
} from '../components/ui'
import '../styles/ai-proxy.css'

export type PoolKey = 'claude' | 'mistral' | 'deepseek' | 'muse'
type ProviderFilter = 'all' | PoolKey
type UnifiedStepId = 'pools' | 'model' | 'chat'

const UNIFIED_FLOW_KEY = 'proxy.unified'

interface PoolStatusItem {
  key: PoolKey
  label: string
  running: boolean
  gui_running?: boolean
  runtime_ready?: boolean
  accounts_count: number
  pro_accounts_count?: number
  port?: number | null
  pid?: number | null
  web_ready?: boolean
  proxy_reachable?: boolean
  proxy_models_count?: number
  auto_startable?: boolean
  last_error?: string
}

interface UnifiedStatusResp {
  ok?: boolean
  is_admin?: boolean
  unified_endpoint?: string
  models_endpoint?: string
  default_outlet_active?: boolean
  registered_models_count?: number
  total_accounts?: number
  online_pools?: number
  total_pools?: number
  pools?: {
    claude?: PoolStatusItem
    mistral?: PoolStatusItem
    deepseek?: PoolStatusItem
    muse?: PoolStatusItem
  }
}

interface UnifiedModelItem {
  id: string
  provider: 'auto' | PoolKey
  provider_label: string
  description?: string
  ready: boolean
  auto_startable: boolean
  live: boolean
  accounts_count: number
  supports_thinking?: boolean
  supports_vision?: boolean
}

interface UnifiedModelsResp {
  object?: string
  data?: UnifiedModelItem[]
  total?: number
  counts_by_provider?: Record<string, number>
}

interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  reasoning?: string
  routedProvider?: string
  routedModel?: string
}

function getProviderMeta(key: 'auto' | PoolKey): { icon: string; name: string } {
  const map: Record<'auto' | PoolKey, { icon: string; name: string }> = {
    auto: { icon: '✨', name: t('aiProxy.s984') },
    claude: { icon: '🧠', name: t('aiProxy.s985') },
    mistral: { icon: '🌪️', name: t('aiProxy.s986') },
    deepseek: { icon: '🐳', name: t('aiProxy.s987') },
    muse: { icon: '🎨', name: t('aiProxy.s988') },
  }
  return map[key]
}

function modelValueKey(m: UnifiedModelItem): string {
  return m.provider === 'auto' ? 'auto' : `${m.provider}/${m.id}`
}

function parseModelValueKey(val: string): { provider?: PoolKey; model: string } {
  if (!val || val === 'auto') return { model: 'auto' }
  const idx = val.indexOf('/')
  if (idx > 0) {
    const head = val.slice(0, idx)
    const rest = val.slice(idx + 1)
    if ((head === 'claude' || head === 'mistral' || head === 'deepseek' || head === 'muse') && rest) {
      return { provider: head, model: rest }
    }
  }
  return { model: val }
}

function modelStateSuffix(m: UnifiedModelItem): string {
  if (m.provider === 'auto') {
    return m.ready ? t('aiProxy.s989') : m.auto_startable ? t('aiProxy.s990') : t('aiProxy.s991')
  }
  if (m.ready) return t('aiProxy.s669')
  if (m.auto_startable) return t('aiProxy.s990')
  if (m.provider === 'deepseek') return t('aiProxy.s81')
  return t('aiProxy.s991')
}

function redactLocalPaths(text: string): string {
  return text
    .replace(/File\s+"[^"]+",\s*line\s+\d+(?:,\s*in\s+[^\r\n]+)?/gi, '')
    .replace(/[A-Za-z]:\\[^\s"'`<>|]+/g, '[local-path]')
    .replace(/\/(?:Users|home|var|opt|srv|root|tmp|app)\/[^\s"'`<>|]+/g, '[local-path]')
}

function summarizeProxyError(raw: string): string {
  const src = String(raw || '').trim()
  if (!src) return ''
  const lower = src.toLowerCase()

  if (lower.includes('chromium did not expose a devtools endpoint') || lower.includes('devtools endpoint')) {
    return t('aiProxy.s357')
  }
  if (lower.includes('eaddrinuse') || lower.includes('address already in use') || lower.includes('winerror 10048')) {
    return t('aiProxy.s358')
  }
  if ((lower.includes('chromium') || lower.includes('chrome')) && (lower.includes('not found') || lower.includes('no such file') || lower.includes('executable'))) {
    return t('aiProxy.s992')
  }
  if (lower.includes('timed out') || lower.includes('timeout')) {
    return t('aiProxy.s993')
  }
  if (/\b401\b/.test(src) || lower.includes('unauthorized') || lower.includes('invalid_session')) {
    return t('aiProxy.s994')
  }
  if (/\b429\b/.test(src) || lower.includes('rate_limit')) {
    return t('aiProxy.s995')
  }

  const lines = src
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => {
      if (!l) return false
      if (/^traceback\s*\(most recent call last\):?$/i.test(l)) return false
      if (/^file\s+"[^"]+",\s*line\s+\d+/i.test(l)) return false
      if (/^[~^]+$/.test(l)) return false
      return true
    })

  const candidate = lines.length > 0 ? lines[lines.length - 1] : src
  const cleaned = redactLocalPaths(candidate)
    .replace(/^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception):\s*/i, '')
    .replace(/\s+/g, ' ')
    .trim()

  if (!cleaned) return t('aiProxy.s996')
  return cleaned.length > 80 ? `${cleaned.slice(0, 79)}…` : cleaned
}

function sanitizeErrorDetail(raw: string): string {
  const cleanedLines = String(raw || '')
    .split(/\r?\n/)
    .map((l) => l.trimEnd())
    .filter((l) => {
      const trimmed = l.trim()
      if (!trimmed) return false
      if (/^[~^]+$/.test(trimmed)) return false
      return true
    })
    .map((l) => redactLocalPaths(l).trim())
    .filter(Boolean)
  const joined = cleanedLines.join('\n').trim()
  return joined.length > 600 ? `${joined.slice(0, 600)}…` : joined
}

export default function UnifiedProxyWorkbench(props: {
  onManagePool?: (pool: PoolKey) => void
}) {
  const { onManagePool } = props
  const lang = useLang()
  const { user } = useAuth()
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()
  const [flowMode] = useStepFlowMode(UNIFIED_FLOW_KEY)
  const [activeStep, setActiveStep] = useState<UnifiedStepId>('pools')

  const [status, setStatus] = useState<UnifiedStatusResp | null>(null)
  const [models, setModels] = useState<UnifiedModelItem[]>([])
  const [countsByProvider, setCountsByProvider] = useState<Record<string, number>>({})
  const [loading, setLoading] = useState(true)
  const [startingAll, setStartingAll] = useState(false)
  const [activating, setActivating] = useState(false)
  const [err, setErr] = useState<unknown>(null)

  const [providerFilter, setProviderFilter] = useState<ProviderFilter>('all')
  const [selectedModelKey, setSelectedModelKey] = useState<string>('auto')
  const [streamMode, setStreamMode] = useState(true)
  const [thinkingMode, setThinkingMode] = useState(false)
  const [webSearchMode, setWebSearchMode] = useState(false)
  const [systemPrompt, setSystemPrompt] = useState(() =>
    readSessionDraft<{ chatInput: string; systemPrompt: string }>(user?.id, 'proxy.unified.draft', {
      chatInput: '',
      systemPrompt: '',
    }).systemPrompt,
  )
  const [temperature, setTemperature] = useState('0.6')
  const [maxTokens, setMaxTokens] = useState('2048')

  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [chatInput, setChatInput] = useState(() =>
    readSessionDraft<{ chatInput: string; systemPrompt: string }>(user?.id, 'proxy.unified.draft', {
      chatInput: '',
      systemPrompt: '',
    }).chatInput,
  )
  const [chatBusy, setChatBusy] = useState(false)
  const chatEndRef = useRef<HTMLDivElement | null>(null)
  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    const saved = readSessionDraft<{ chatInput: string; systemPrompt: string }>(user?.id, 'proxy.unified.draft', {
      chatInput: '',
      systemPrompt: '',
    })
    setChatInput(saved.chatInput)
    setSystemPrompt(saved.systemPrompt)
  }, [user?.id])

  useEffect(() => {
    writeSessionDraft(user?.id, 'proxy.unified.draft', { chatInput, systemPrompt })
  }, [user?.id, chatInput, systemPrompt])

  const loadAll = useCallback(async (liveModels = true) => {
    setLoading(true)
    setErr(null)
    try {
      const [st, md] = await Promise.all([
        api.get<UnifiedStatusResp>('/api/ai_proxies/unified/status'),
        api.get<UnifiedModelsResp>('/api/ai_proxies/unified/v1/models', { live: liveModels }),
      ])
      setStatus(st)
      const list = Array.isArray(md?.data) ? md.data : []
      setModels(list)
      setCountsByProvider(md?.counts_by_provider || {})
    } catch (e) {
      setErr(e)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadAll(true)
  }, [loadAll])

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, chatBusy])

  const groupedModels = useMemo(() => {
    const autoItem = models.find((m) => m.provider === 'auto') || null
    const claude = models.filter((m) => m.provider === 'claude')
    const mistral = models.filter((m) => m.provider === 'mistral')
    const deepseek = models.filter((m) => m.provider === 'deepseek')
    const muse = models.filter((m) => m.provider === 'muse')
    return { autoItem, claude, mistral, deepseek, muse }
  }, [models])

  const selectedModelMeta = useMemo(() => {
    return models.find((m) => modelValueKey(m) === selectedModelKey) || groupedModels.autoItem || models[0] || null
  }, [models, selectedModelKey, groupedModels.autoItem])

  const handleFilterChange = (next: ProviderFilter) => {
    setProviderFilter(next)
    if (next === 'all') return
    const parsed = parseModelValueKey(selectedModelKey)
    if (parsed.provider !== next) {
      const firstInGroup = models.find((m) => m.provider === next)
      if (firstInGroup) {
        setSelectedModelKey(modelValueKey(firstInGroup))
      }
    }
  }

  const handleStartAll = async () => {
    setStartingAll(true)
    setErr(null)
    try {
      const res = await api.post<{
        ok?: boolean
        all_skipped?: boolean
        message?: string
        claude?: { ok?: boolean; skipped?: boolean; reason?: string; error?: string }
        mistral?: { ok?: boolean; skipped?: boolean; reason?: string; error?: string }
        muse?: { ok?: boolean; skipped?: boolean; reason?: string; error?: string }
      }>('/api/ai_proxies/unified/start-all', undefined, undefined, 60000)
      const okParts: string[] = []
      const skipParts: string[] = []
      const failParts: string[] = []
      const checkOne = (name: string, r?: { ok?: boolean; skipped?: boolean; reason?: string; error?: string }) => {
        if (!r) return
        if (r.ok) okParts.push(name)
        else if (r.skipped) skipParts.push(name)
        else if (r.error) failParts.push(`${name}: ${r.error}`)
      }
      checkOne('Claude', res?.claude)
      checkOne('Mistral', res?.mistral)
      checkOne('Muse', res?.muse)
      if (okParts.length > 0) {
        toast.success(
          t('aiProxy.tpl.unifiedStartedPools', { ok: okParts.join(t('aiProxy.tpl.listSep')), skipped: skipParts.length ? t('aiProxy.tpl.unifiedSkippedPools', { pools: skipParts.join(t('aiProxy.tpl.listSep')) }) : '' }),
        )
      } else if (res?.all_skipped || skipParts.length > 0) {
        toast.warn(res?.message || t('aiProxy.tpl.unifiedAllUnbound', { pools: skipParts.join(t('aiProxy.tpl.listSep')) }))
      }
      if (failParts.length > 0) {
        toast.warn(failParts.join('；'))
      }
      await loadAll(true)
    } catch (e) {
      setErr(e)
      toast.error(e instanceof Error ? e.message : t('aiProxy.s997'))
    } finally {
      setStartingAll(false)
    }
  }

  const handleActivateDefault = async () => {
    setActivating(true)
    setErr(null)
    try {
      const res = await api.post<{
        ok?: boolean
        total_enabled_models?: number
        added_models?: string[]
      }>('/api/ai_proxies/unified/admin/activate', { sync_all_models: true }, undefined, 60000)
      toast.success(
        t('aiProxy.tpl.unifiedSetDefaultOk', { count: res?.total_enabled_models ?? 0 }),
      )
      await loadAll(true)
    } catch (e) {
      setErr(e)
      toast.error(e instanceof Error ? e.message : t('aiProxy.s998'))
    } finally {
      setActivating(false)
    }
  }

  const stopChat = () => {
    try {
      abortRef.current?.abort()
    } catch {
      /* ignore */
    }
    abortRef.current = null
    setChatBusy(false)
  }

  const sendChat = async () => {
    const prompt = chatInput.trim()
    if (!prompt || chatBusy) return
    setErr(null)
    setChatInput('')
    setChatBusy(true)

    const parsed = parseModelValueKey(selectedModelKey)
    const nextHistory: ChatMessage[] = [...messages, { role: 'user', content: prompt }]
    const apiMessages: Array<{ role: string; content: string }> = []
    if (showDetails && systemPrompt.trim()) {
      apiMessages.push({ role: 'system', content: systemPrompt.trim() })
    }
    for (const m of nextHistory) {
      apiMessages.push({ role: m.role, content: m.content })
    }

    const reqBody: Record<string, unknown> = {
      model: parsed.model || 'auto',
      messages: apiMessages,
      stream: streamMode,
      thinking: thinkingMode,
      web_search: webSearchMode,
      temperature: Number.isFinite(Number(temperature)) ? Number(temperature) : 0.6,
      max_tokens: Number.isFinite(Number(maxTokens)) ? Number(maxTokens) : 2048,
    }
    if (parsed.provider) {
      reqBody.provider = parsed.provider
    }

    setMessages([
      ...nextHistory,
      {
        role: 'assistant',
        content: '',
        reasoning: '',
        routedProvider: parsed.provider || 'auto',
        routedModel: parsed.model || 'auto',
      },
    ])

    const ac = new AbortController()
    abortRef.current = ac

    try {
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        'X-Device-Fingerprint': getDeviceFingerprint(),
      }
      const token = getConsoleToken()
      if (token) headers.Authorization = `Bearer ${token}`

      const resp = await fetch('/api/ai_proxies/unified/v1/chat/completions', {
        method: 'POST',
        headers,
        body: JSON.stringify(reqBody),
        signal: ac.signal,
      })

      const hdrProv = resp.headers.get('X-Unified-Provider') || parsed.provider || ''
      const hdrModel = resp.headers.get('X-Unified-Model') || parsed.model || ''

      if (!resp.ok) {
        let msg = `HTTP ${resp.status}`
        try {
          const j = await resp.json()
          msg =
            (typeof j?.detail === 'string' && j.detail) ||
            (typeof j?.error?.message === 'string' && j.error.message) ||
            (typeof j?.error === 'string' && j.error) ||
            msg
        } catch {
          try {
            const txt = await resp.text()
            if (txt) msg = txt.slice(0, 300)
          } catch {
            /* ignore */
          }
        }
        throw new Error(msg)
      }

      if (!streamMode) {
        const data = await resp.json()
        const choice = data?.choices?.[0]
        const content = String(choice?.message?.content ?? '')
        const reasoning = String(choice?.message?.reasoning_content ?? '')
        const finalProv = String(data?.unified_provider || hdrProv || '')
        const finalModel = String(data?.unified_model || data?.model || hdrModel || '')
        setMessages((prev) => {
          const copy = [...prev]
          copy[copy.length - 1] = {
            role: 'assistant',
            content: content || t('aiProxy.s999'),
            reasoning,
            routedProvider: finalProv,
            routedModel: finalModel,
          }
          return copy
        })
        return
      }

      // 流式 SSE 解析
      const reader = resp.body?.getReader()
      if (!reader) {
        throw new Error(t('aiProxy.s374'))
      }
      const decoder = new TextDecoder('utf-8')
      let buf = ''
      let accContent = ''
      let accReasoning = ''
      let finalProv = hdrProv
      let finalModel = hdrModel

      const batcher = createRafBatcher<{
        content: string
        reasoning: string
        routedProvider: string
        routedModel: string
      }>((snap) => {
        setMessages((prev) => {
          if (!prev.length) return prev
          const copy = [...prev]
          copy[copy.length - 1] = {
            role: 'assistant',
            content: snap.content,
            reasoning: snap.reasoning,
            routedProvider: snap.routedProvider,
            routedModel: snap.routedModel,
          }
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
                const em = typeof obj.error === 'string' ? obj.error : obj.error?.message || JSON.stringify(obj.error)
                throw new Error(em)
              }
              if (obj?.model && !finalModel) finalModel = String(obj.model)
              const delta = obj?.choices?.[0]?.delta || {}
              if (typeof delta.reasoning_content === 'string' && delta.reasoning_content) {
                accReasoning += delta.reasoning_content
              }
              if (typeof delta.content === 'string' && delta.content) {
                accContent += delta.content
              }
              batcher.schedule({
                content: accContent,
                reasoning: accReasoning,
                routedProvider: finalProv,
                routedModel: finalModel,
              })
            } catch (parseErr) {
              if (parseErr instanceof Error && parseErr.message && !parseErr.message.includes('JSON')) {
                throw parseErr
              }
            }
          }
        }
        if (!accContent && !accReasoning) {
          accContent = t('aiProxy.s1000')
          batcher.schedule({
            content: accContent,
            reasoning: accReasoning,
            routedProvider: finalProv,
            routedModel: finalModel,
          })
        }
        batcher.flushNow()
      } finally {
        batcher.cancel()
      }
    } catch (e: unknown) {
      if ((e as { name?: string })?.name === 'AbortError') {
        toast.info(t('aiProxy.s377'))
        return
      }
      const msg = e instanceof Error ? e.message : String(e || t('aiProxy.s1001'))
      setErr(new Error(msg))
      setMessages((prev) => {
        const copy = [...prev]
        if (copy.length > 0 && copy[copy.length - 1].role === 'assistant' && !copy[copy.length - 1].content) {
          copy[copy.length - 1] = {
            ...copy[copy.length - 1],
            content: t('aiProxy.tpl.callFailedMsg', { msg }),
          }
        }
        return copy
      })
    } finally {
      abortRef.current = null
      setChatBusy(false)
    }
  }

  const pools: PoolStatusItem[] = [
    status?.pools?.claude || { key: 'claude', label: t('aiProxy.s985'), running: false, accounts_count: 0 },
    status?.pools?.mistral || { key: 'mistral', label: t('aiProxy.s986'), running: false, accounts_count: 0 },
    status?.pools?.deepseek || { key: 'deepseek', label: t('aiProxy.s987'), running: false, accounts_count: 0 },
    status?.pools?.muse || { key: 'muse', label: t('aiProxy.s988'), running: false, accounts_count: 0 },
  ]

  const totalModelCount =
    (countsByProvider.claude || groupedModels.claude.length) +
    (countsByProvider.mistral || groupedModels.mistral.length) +
    (countsByProvider.deepseek || groupedModels.deepseek.length) +
    (countsByProvider.muse || groupedModels.muse.length)

  const boundPoolAccounts =
    (status?.pools?.claude?.accounts_count ?? 0) +
    (status?.pools?.mistral?.accounts_count ?? 0) +
    (status?.pools?.muse?.accounts_count ?? 0)

  const statusReady = status !== null
  const selectedModelValue = selectedModelKey.trim()
  const poolsDone = (status?.online_pools ?? 0) > 0 || (status?.total_accounts ?? 0) > 0
  const modelDone = Boolean(selectedModelValue)
  const chatDone = messages.length > 0

  const parsedSelected = useMemo(() => parseModelValueKey(selectedModelValue), [selectedModelValue])
  const unifiedChatEndpoint = status?.unified_endpoint || '/api/ai_proxies/unified/v1/chat/completions'
  const unifiedModelsEndpoint = status?.models_endpoint || '/api/ai_proxies/unified/v1/models'
  const unifiedCurlSnippet = useMemo(() => {
    const bodyObj: Record<string, unknown> = {
      model: parsedSelected.model || 'auto',
      ...(parsedSelected.provider ? { provider: parsedSelected.provider } : {}),
      messages: [{ role: 'user', content: t('aiProxy.s1002') }],
      stream: streamMode,
    }
    const base = typeof window !== 'undefined' && window.location?.origin ? window.location.origin : 'http://127.0.0.1:8000'
    return `curl -X POST "${base}${unifiedChatEndpoint}" \\\n  -H "Content-Type: application/json" \\\n  -H "Authorization: Bearer <CONSOLE_TOKEN>" \\\n  -d '${JSON.stringify(bodyObj)}'`
  }, [parsedSelected.model, parsedSelected.provider, streamMode, unifiedChatEndpoint, lang])

  const wizardSteps = useMemo<WizardStepDef<UnifiedStepId>[]>(() => [
    {
      id: 'pools',
      title: t('aiProxy.s1003'),
      desc: t('aiProxy.s1004'),
      done: poolsDone,
      badge: !statusReady ? t('aiProxy.s1005') : t('aiProxy.tpl.onlinePoolsRatio', { online: status?.online_pools ?? 0, total: status?.total_pools ?? 4 }),
    },
    {
      id: 'model',
      title: t('aiProxy.s1006'),
      desc: t('aiProxy.s1007'),
      done: modelDone,
      unlocked: poolsDone,
      lockReason: t('aiProxy.s1008'),
      badge: selectedModelValue === 'auto' ? t('aiProxy.s1009') : (selectedModelMeta?.id || selectedModelValue || t('aiProxy.s1010')),
    },
    {
      id: 'chat',
      title: t('aiProxy.s1011'),
      desc: t('aiProxy.s1012'),
      done: chatDone,
      unlocked: poolsDone && modelDone,
      lockReason: t('aiProxy.s1013'),
      badge: chatDone ? t('aiProxy.tpl.msgCount', { count: messages.length }) : t('aiProxy.s39'),
    },
  ], [
    poolsDone,
    statusReady,
    status?.online_pools,
    status?.total_pools,
    modelDone,
    selectedModelValue,
    selectedModelMeta?.id,
    chatDone,
    messages.length,
    lang,
  ])

  const handlePickPoolAndAdvance = (poolKey: PoolKey, poolLabel: string) => {
    handleFilterChange(poolKey)
    if (poolsDone || flowMode === 'custom') {
      setActiveStep('model')
    } else {
      toast.info(t('aiProxy.tpl.unifiedPresetFilter', { pool: poolLabel }))
    }
  }

  return (
    <Stack gap={12}>
      {/* 顶部统一聚合出口 Hero —— 零 API Key / 零 Base URL 干扰 */}
      <div className="aip-hero" style={{ padding: '11px 14px', gap: 6, minWidth: 0 }}>
        <div className="aip-hero-top" style={{ gap: 8 }}>
          <div className="aip-hero-title" style={{ gap: 8, minWidth: 0 }}>
            <span style={{ fontSize: 19 }}>🚀</span>
            <h2 style={{ fontSize: 16 }}>{t('aiProxy.s1014')}</h2>
            <HelpTipPopover
              size="sm"
              title={t('aiProxy.s63')}
              items={[
                t('aiProxy.s1015'),
                t('aiProxy.s1016'),
                t('aiProxy.s1017'),
              ]}
            />
            <Badge tone={!statusReady ? 'neutral' : (status?.online_pools ?? 0) > 0 ? 'ok' : 'warn'}>
              {!statusReady ? t('aiProxy.s1018') : t('aiProxy.tpl.onlinePoolsBadge', { online: status?.online_pools ?? 0, total: status?.total_pools ?? 4 })}
            </Badge>
            <Badge tone="info">{t('aiProxy.s1019')} {status?.total_accounts ?? 0} {t('aiProxy.s86')}</Badge>
            <Badge tone="info">{t('aiProxy.s1020')} {totalModelCount} {t('aiProxy.s86')}</Badge>
            {status?.default_outlet_active ? (
              <Badge tone="ok">{t('aiProxy.s1021')}</Badge>
            ) : null}
          </div>

          <div className="aip-hero-actions" style={{ gap: 6 }}>
            {isAdmin && (
              <Button
                size="sm"
                kind="primary"
                busy={startingAll}
                disabled={boundPoolAccounts === 0}
                title={
                  boundPoolAccounts === 0
                    ? t('aiProxy.s1022')
                    : t('aiProxy.s1023')
                }
                onClick={() => void handleStartAll()}
              >
                {startingAll ? t('aiProxy.s1024') : t('aiProxy.s1025')}
              </Button>
            )}
            <Button
              size="sm"
              kind="ghost"
              busy={loading}
              onClick={() => void loadAll(true)}
            >
              {loading ? t('aiProxy.s1026') : t('aiProxy.s1027')}
            </Button>
            {isAdmin && (
              <Button
                size="sm"
                kind={status?.default_outlet_active ? 'ghost' : 'primary'}
                busy={activating}
                onClick={() => void handleActivateDefault()}
              >
                {activating
                  ? t('aiProxy.s1028')
                  : status?.default_outlet_active
                    ? t('aiProxy.s1029')
                    : t('aiProxy.s1030')}
              </Button>
            )}
          </div>
        </div>
      </div>

      {err ? <ErrorBox error={err} onClose={() => setErr(null)} /> : null}

      <StepWizardBar
        compact
        flowKey={UNIFIED_FLOW_KEY}
        title={t('aiProxy.s1031')}
        steps={wizardSteps}
        activeId={activeStep}
        onChange={setActiveStep}
      />

      {/* ==================== 第 1 步：核验号池与启动网关 ==================== */}
      {activeStep === 'pools' && (
        <div className="wiz-panel-stage">
          <StepStageBanner
            stepNumber={1}
            title={t('aiProxy.s1003')}
            subtitle={t('aiProxy.s1032')}
          />

          {statusReady && !poolsDone && (
            <div className="aip-admin-banner">
              <span>
                {t('aiProxy.s1033')}
              </span>
              {onManagePool && (
                <Button size="sm" kind="primary" onClick={() => onManagePool('claude')}>
                  {t('aiProxy.s1034')}
                </Button>
              )}
            </div>
          )}

          {/* 四个独立号池概览卡（等高对齐，.grid.equal-4 消除中屏 3+1 孤儿卡） */}
          <div className="grid equal-4" style={{ gap: 12, alignItems: 'stretch' }}>
            {pools.map((pool) => {
              const meta = getProviderMeta(pool.key)
              const mCount =
                countsByProvider[pool.key] ??
                (pool.key === 'claude'
                  ? groupedModels.claude.length
                  : pool.key === 'mistral'
                    ? groupedModels.mistral.length
                    : pool.key === 'muse'
                      ? groupedModels.muse.length
                      : groupedModels.deepseek.length)
              const statusTone = !statusReady
                ? 'neutral'
                : pool.running
                  ? 'ok'
                  : pool.auto_startable
                    ? 'info'
                    : 'warn'
              const statusLabel = !statusReady
                ? t('aiProxy.s1005')
                : pool.running
                  ? t('aiProxy.s30')
                  : pool.auto_startable
                    ? t('aiProxy.s1035')
                    : pool.accounts_count === 0
                      ? t('aiProxy.s1036')
                      : t('aiProxy.s31')
              const errSummary = pool.last_error ? summarizeProxyError(pool.last_error) : ''
              const errDetail = pool.last_error ? sanitizeErrorDetail(pool.last_error) : ''
              const hasExtraErr = Boolean(errDetail && errDetail !== errSummary)
              return (
                <Card key={pool.key}>
                  <div
                    style={{
                      height: '100%',
                      display: 'flex',
                      flexDirection: 'column',
                      flex: 1,
                      minWidth: 0,
                    }}
                  >
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        flexWrap: 'wrap',
                        rowGap: 6,
                        columnGap: 8,
                        marginBottom: 8,
                        minWidth: 0,
                      }}
                    >
                      <div
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          gap: 6,
                          fontWeight: 700,
                          fontSize: 14,
                          whiteSpace: 'nowrap',
                        }}
                      >
                        <span style={{ fontSize: 17, flexShrink: 0 }}>{meta.icon}</span>
                        <span>{meta.name}</span>
                      </div>
                      <span style={{ flexShrink: 0 }}>
                        <Badge tone={statusTone}>{statusLabel}</Badge>
                      </span>
                    </div>

                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                        fontSize: 12.5,
                        color: 'var(--fg2)',
                        marginBottom: 10,
                        flexWrap: 'wrap',
                      }}
                    >
                      <span>
                        {t('aiProxy.s1037')}<strong style={{ color: 'var(--fg)' }}>{pool.accounts_count}</strong> {t('aiProxy.s86')}
                      </span>
                      <span>
                        {t('aiProxy.s1038')}<strong style={{ color: 'var(--fg)' }}>{mCount}</strong> {t('aiProxy.s86')}
                      </span>
                      {showDetails && pool.port ? <span>{t('aiProxy.s1039')} {pool.port}</span> : null}
                    </div>

                    {errSummary && (
                      <div style={{ marginBottom: 10, minWidth: 0 }}>
                        <div
                          className="aip-err-clamp"
                          title={errSummary}
                          style={{
                            fontSize: 11.5,
                            lineHeight: 1.45,
                            color: '#dc2626',
                            display: '-webkit-box',
                            WebkitLineClamp: 2,
                            WebkitBoxOrient: 'vertical',
                            overflow: 'hidden',
                            wordBreak: 'break-word',
                          }}
                        >
                          {t('aiProxy.s1040')}{errSummary}
                        </div>
                        {hasExtraErr && (
                          <details style={{ marginTop: 4, fontSize: 11.5, color: 'var(--fg2)' }}>
                            <summary style={{ cursor: 'pointer', userSelect: 'none', color: 'var(--fg3)' }}>
                              {t('aiProxy.s1041')}
                            </summary>
                            <pre
                              style={{
                                margin: '4px 0 0',
                                padding: '6px 8px',
                                borderRadius: 6,
                                background: 'var(--bg)',
                                border: '1px solid var(--line)',
                                fontSize: 11,
                                lineHeight: 1.45,
                                maxHeight: 120,
                                overflow: 'auto',
                                whiteSpace: 'pre-wrap',
                                wordBreak: 'break-word',
                                color: 'var(--fg2)',
                              }}
                            >
                              {errDetail}
                            </pre>
                          </details>
                        )}
                      </div>
                    )}

                    <div
                      style={{
                        marginTop: 'auto',
                        paddingTop: 6,
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        gap: 8,
                        flexWrap: 'wrap',
                      }}
                    >
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() => handlePickPoolAndAdvance(pool.key, pool.label)}
                      >
                        {t('aiProxy.s1042')}
                      </Button>
                      {onManagePool && (
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => onManagePool(pool.key)}
                        >
                          {t('aiProxy.s1043')}
                        </Button>
                      )}
                    </div>
                  </div>
                </Card>
              )
            })}
          </div>

          <StepWizardFooter
            flowKey={UNIFIED_FLOW_KEY}
            steps={wizardSteps}
            activeId={activeStep}
            onChange={setActiveStep}
            pendingHint={t('aiProxy.s1044')}
            readyHint={t('aiProxy.tpl.unifiedStep1Ready', { online: status?.online_pools ?? 0, accounts: status?.total_accounts ?? 0 })}
          />
        </div>
      )}

      {/* ==================== 第 2 步：筛选通道与选择模型 ==================== */}
      {activeStep === 'model' && (
        <div className="wiz-panel-stage">
          <StepStageBanner
            stepNumber={2}
            title={t('aiProxy.s1006')}
            subtitle={t('aiProxy.s1045')}
            actions={
              <Button size="sm" kind="ghost" busy={loading} onClick={() => void loadAll(true)}>
                {loading ? t('aiProxy.s1046') : t('aiProxy.s1047')}
              </Button>
            }
          />

          {statusReady && !poolsDone && (
            <div className="aip-admin-banner">
              <span>
                ⚠️ {flowMode === 'custom' ? t('aiProxy.s467') : ''}{t('aiProxy.s1048')}
              </span>
              <Button size="sm" kind="primary" onClick={() => setActiveStep('pools')}>
                {t('aiProxy.s1049')}
              </Button>
            </div>
          )}

          <Card
            title={t('aiProxy.s1050')}
            subtitle={t('aiProxy.s1051')}
            actions={
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {(
                  [
                    { k: 'all', label: t('aiProxy.tpl.allModelsCount', { count: totalModelCount }) },
                    { k: 'claude', label: `🧠 Claude (${countsByProvider.claude ?? groupedModels.claude.length})` },
                    { k: 'mistral', label: `🌪️ Mistral (${countsByProvider.mistral ?? groupedModels.mistral.length})` },
                    { k: 'deepseek', label: `🐳 DeepSeek (${countsByProvider.deepseek ?? groupedModels.deepseek.length})` },
                    { k: 'muse', label: `🎨 Muse (${countsByProvider.muse ?? groupedModels.muse.length})` },
                  ] as Array<{ k: ProviderFilter; label: string }>
                ).map((chip) => (
                  <Button
                    key={chip.k}
                    size="sm"
                    kind={providerFilter === chip.k ? 'primary' : 'ghost'}
                    onClick={() => handleFilterChange(chip.k)}
                  >
                    {chip.label}
                  </Button>
                ))}
              </div>
            }
          >
            <Stack gap={12}>
              {/* 模型选择器与开关行 */}
              <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                <div style={{ flex: '2 1 320px', minWidth: 240 }}>
                  <Field
                    label={t('aiProxy.s1052')}
                    hint={selectedModelMeta?.description || undefined}
                  >
                    <select
                      aria-label={t('aiProxy.s1053')}
                      value={selectedModelKey}
                      onChange={(e) => setSelectedModelKey(e.target.value)}
                      style={{
                        width: '100%',
                        padding: '8px 10px',
                        borderRadius: 8,
                        border: '1px solid var(--line)',
                        background: 'var(--bg)',
                        color: 'var(--fg)',
                        fontSize: 13.5,
                      }}
                    >
                      {(providerFilter === 'all' || !providerFilter) && groupedModels.autoItem && (
                        <option value="auto">
                          {t('aiProxy.s1054')}{modelStateSuffix(groupedModels.autoItem)}]
                        </option>
                      )}

                      {(providerFilter === 'all' || providerFilter === 'claude') &&
                        groupedModels.claude.length > 0 && (
                          <optgroup label={t('aiProxy.tpl.claudeGroupLabel', { count: groupedModels.claude.length })}>
                            {groupedModels.claude.map((m) => (
                              <option key={modelValueKey(m)} value={modelValueKey(m)}>
                                {m.id} · [{modelStateSuffix(m)}]
                              </option>
                            ))}
                          </optgroup>
                        )}

                      {(providerFilter === 'all' || providerFilter === 'mistral') &&
                        groupedModels.mistral.length > 0 && (
                          <optgroup label={t('aiProxy.tpl.mistralGroupLabel', { count: groupedModels.mistral.length })}>
                            {groupedModels.mistral.map((m) => (
                              <option key={modelValueKey(m)} value={modelValueKey(m)}>
                                {m.id} · [{modelStateSuffix(m)}]
                              </option>
                            ))}
                          </optgroup>
                        )}

                      {(providerFilter === 'all' || providerFilter === 'deepseek') &&
                        groupedModels.deepseek.length > 0 && (
                          <optgroup label={t('aiProxy.tpl.deepseekGroupLabel', { count: groupedModels.deepseek.length })}>
                            {groupedModels.deepseek.map((m) => (
                              <option key={modelValueKey(m)} value={modelValueKey(m)}>
                                {m.id} · [{modelStateSuffix(m)}]
                              </option>
                            ))}
                          </optgroup>
                        )}

                      {(providerFilter === 'all' || providerFilter === 'muse') &&
                        groupedModels.muse.length > 0 && (
                          <optgroup label={t('aiProxy.tpl.museGroupLabel', { count: groupedModels.muse.length })}>
                            {groupedModels.muse.map((m) => (
                              <option key={modelValueKey(m)} value={modelValueKey(m)}>
                                {m.id} · [{modelStateSuffix(m)}]
                              </option>
                            ))}
                          </optgroup>
                        )}
                    </select>
                  </Field>
                </div>

                {showDetails && (
                  <>
                    <div style={{ width: 96 }}>
                      <Field label={t('aiProxy.s1055')}>
                        <Input value={temperature} onChange={setTemperature} />
                      </Field>
                    </div>
                    <div style={{ width: 112 }}>
                      <Field label={t('aiProxy.s1056')}>
                        <Input value={maxTokens} onChange={setMaxTokens} />
                      </Field>
                    </div>
                  </>
                )}
              </div>

              {selectedModelMeta && (
                <div className="simple-kpi-strip">
                  <div className="simple-kpi-items">
                    <span className="simple-kpi-item">
                      {t('aiProxy.s1057')}<strong>{getProviderMeta(selectedModelMeta.provider).name}</strong>
                    </span>
                    <span className="simple-kpi-item">
                      {t('aiProxy.s1058')}<strong>{modelStateSuffix(selectedModelMeta)}</strong>
                    </span>
                    <span className="simple-kpi-item">
                      {t('aiProxy.s478')}<strong>{selectedModelMeta.accounts_count} {t('aiProxy.s86')}</strong>
                    </span>
                    {selectedModelMeta.supports_thinking ? <Badge tone="info">{t('aiProxy.s1059')}</Badge> : null}
                    {selectedModelMeta.supports_vision ? <Badge tone="info">{t('aiProxy.s1060')}</Badge> : null}
                  </div>
                </div>
              )}

              {showDetails && (
                <Field label={t('aiProxy.s1061')}>
                  <Input
                    placeholder={t('aiProxy.s1062')}
                    value={systemPrompt}
                    onChange={setSystemPrompt}
                  />
                </Field>
              )}

              {/* 快捷功能开关栏 */}
              <div style={{ display: 'flex', alignItems: 'center', gap: 16, flexWrap: 'wrap' }}>
                <Toggle checked={streamMode} onChange={setStreamMode} label={t('aiProxy.s1063')} />
                <Toggle checked={thinkingMode} onChange={setThinkingMode} label={t('aiProxy.s1064')} />
                <Toggle checked={webSearchMode} onChange={setWebSearchMode} label={t('aiProxy.s101')} />
              </div>
            </Stack>
          </Card>

          <StepWizardFooter
            flowKey={UNIFIED_FLOW_KEY}
            steps={wizardSteps}
            activeId={activeStep}
            onChange={setActiveStep}
            pendingHint={t('aiProxy.s1065')}
            readyHint={t('aiProxy.tpl.unifiedStep2Ready', { model: selectedModelValue })}
          />
        </div>
      )}

      {/* ==================== 第 3 步：在线对话测试与统一接入 ==================== */}
      {activeStep === 'chat' && (
        <div className="wiz-panel-stage">
          <StepStageBanner
            stepNumber={3}
            title={t('aiProxy.s1011')}
            subtitle={t('aiProxy.s1066')}
            actions={
              <div className="hstack" style={{ gap: 8, flexWrap: 'wrap' }}>
                <Badge tone="info">{t('aiProxy.s1067')}{selectedModelValue || 'auto'}</Badge>
                <Button size="sm" kind="ghost" onClick={() => setActiveStep('model')}>
                  {t('aiProxy.s1068')}
                </Button>
              </div>
            }
          />

          {statusReady && (!poolsDone || !modelDone) && (
            <div className="aip-admin-banner">
              <span>
                ⚠️ {flowMode === 'custom' ? t('aiProxy.s467') : ''}
                {!poolsDone
                  ? t('aiProxy.s1069')
                  : t('aiProxy.s1070')}
              </span>
              <Button size="sm" kind="primary" onClick={() => setActiveStep(!poolsDone ? 'pools' : 'model')}>
                {!poolsDone ? t('aiProxy.s1071') : t('aiProxy.s1072')}
              </Button>
            </div>
          )}

          {/* 全模型统一对话测试台 */}
          <Card
            title={t('aiProxy.s1073')}
            subtitle={t('aiProxy.s1074')}
            actions={
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind="ghost" onClick={() => setActiveStep('model')}>
                  {t('aiProxy.s1075')}
                </Button>
                <Button size="sm" kind="ghost" onClick={() => setMessages([])} disabled={chatBusy || messages.length === 0}>
                  {t('aiProxy.s102')}
                </Button>
              </div>
            }
          >
            <Stack gap={12}>
              {/* 快捷功能开关栏 */}
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: 10,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 16, flexWrap: 'wrap' }}>
                  <Toggle checked={streamMode} onChange={setStreamMode} label={t('aiProxy.s1063')} />
                  <Toggle checked={thinkingMode} onChange={setThinkingMode} label={t('aiProxy.s1064')} />
                  <Toggle checked={webSearchMode} onChange={setWebSearchMode} label={t('aiProxy.s101')} />
                </div>
                <span className="muted" style={{ fontSize: 12 }}>
                  {t('aiProxy.s1076')}{selectedModelMeta ? `${getProviderMeta(selectedModelMeta.provider).name} · ${selectedModelMeta.id}` : selectedModelValue}
                </span>
              </div>

              {/* 聊天消息区 */}
              <div className="aip-chat-box">
                {messages.length === 0 ? (
                  <Empty
                    label={t('aiProxy.s1077')}
                    hint={t('aiProxy.s1078')}
                  />
                ) : (
                  messages.map((m, i) => {
                    const pKey = (m.routedProvider as 'auto' | PoolKey) || 'auto'
                    const pMeta = getProviderMeta(pKey) || { icon: '🤖', name: m.routedProvider || t('aiProxy.s1079') }
                    return (
                      <div
                        key={i}
                        className={`aip-msg ${m.role === 'user' ? 'aip-msg-user' : 'aip-msg-assistant'}`}
                      >
                        <div
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            gap: 6,
                            marginBottom: 6,
                            fontSize: 11.5,
                            color: 'var(--fg2)',
                            flexWrap: 'wrap',
                          }}
                        >
                          <strong>{m.role === 'user' ? t('aiProxy.s518') : `${pMeta.icon} ${pMeta.name}`}</strong>
                          {m.role === 'assistant' && m.routedModel ? (
                            <Badge tone="info">{m.routedModel}</Badge>
                          ) : null}
                        </div>
                        {m.reasoning ? (
                          <div className="aip-msg-reasoning">
                            <div style={{ fontWeight: 600, marginBottom: 4 }}>{t('aiProxy.s1080')}</div>
                            <div>{m.reasoning}</div>
                          </div>
                        ) : null}
                        <div>{m.content || (chatBusy && i === messages.length - 1 ? t('aiProxy.s1081') : '')}</div>
                      </div>
                    )
                  })
                )}
                <div ref={chatEndRef} />
              </div>

              {/* 输入与发送栏 */}
              <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end' }}>
                <div style={{ flex: 1 }}>
                  <textarea
                    rows={2}
                    placeholder={t('aiProxy.s1082')}
                    value={chatInput}
                    onChange={(e) => setChatInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && !e.shiftKey) {
                        e.preventDefault()
                        void sendChat()
                      }
                    }}
                    style={{
                      width: '100%',
                      padding: '8px 10px',
                      borderRadius: 8,
                      border: '1px solid var(--line)',
                      background: 'var(--bg)',
                      color: 'var(--fg)',
                      fontSize: 13.5,
                      resize: 'vertical',
                      fontFamily: 'inherit',
                      boxSizing: 'border-box',
                    }}
                  />
                </div>
                {chatBusy ? (
                  <Button kind="danger" onClick={stopChat}>
                    {t('aiProxy.s143')}
                  </Button>
                ) : (
                  <Button kind="primary" disabled={!chatInput.trim()} onClick={() => void sendChat()}>
                    {t('aiProxy.s1083')}
                  </Button>
                )}
              </div>
            </Stack>
          </Card>

          {/* OpenAI 统一聚合端点与 API 复制接入指引 */}
          <Card
            title={t('aiProxy.s1084')}
            subtitle={t('aiProxy.s1085')}
            actions={
              isAdmin ? (
                <Button
                  size="sm"
                  kind={status?.default_outlet_active ? 'ghost' : 'primary'}
                  busy={activating}
                  onClick={() => void handleActivateDefault()}
                >
                  {status?.default_outlet_active
                    ? t('aiProxy.s1029')
                    : t('aiProxy.s1030')}
                </Button>
              ) : undefined
            }
          >
            <Stack gap={10}>
              <div className="aip-endpoints">
                <span className="aip-endpoint-chip">
                  {t('aiProxy.s1086')} <Mono>{unifiedChatEndpoint}</Mono>
                  <CopyButton text={unifiedChatEndpoint} label={t('aiProxy.s128')} />
                </span>
                <span className="aip-endpoint-chip">
                  {t('aiProxy.s1087')} <Mono>{unifiedModelsEndpoint}</Mono>
                  <CopyButton text={unifiedModelsEndpoint} label={t('aiProxy.s128')} />
                </span>
              </div>

              <div>
                <div className="hstack" style={{ justifyContent: 'space-between', marginBottom: 6, gap: 8 }}>
                  <span className="muted" style={{ fontSize: 12 }}>
                    {t('aiProxy.s1088')}<Mono>{selectedModelValue || 'auto'}</Mono>{t('aiProxy.s1089')}
                  </span>
                  <CopyButton text={unifiedCurlSnippet} label={t('aiProxy.s1090')} />
                </div>
                <pre className="aip-code" style={{ margin: 0 }}>{unifiedCurlSnippet}</pre>
              </div>

              {/* 管理员可选折叠说明（不打扰普通用户，无任何杂乱 Key/Base URL 表单） */}
              {showDetails && isAdmin && (
                <details style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 2 }}>
                  <summary style={{ cursor: 'pointer', userSelect: 'none' }}>
                    {t('aiProxy.s1091')}
                  </summary>
                  <div style={{ marginTop: 8, lineHeight: 1.7 }}>
                    <div>{t('aiProxy.s1092')}<code>POST /api/ai_proxies/unified/v1/chat/completions</code>{t('aiProxy.s1093')}</div>
                    <div>{t('aiProxy.s1094')}<code>GET /api/ai_proxies/unified/v1/models</code></div>
                    <div>{t('aiProxy.s1095')}<code>unified_ai_proxy</code>（<code>kind=ai_proxy_hub</code>{t('aiProxy.s1096')}</div>
                  </div>
                </details>
              )}
            </Stack>
          </Card>

          <StepWizardFooter
            flowKey={UNIFIED_FLOW_KEY}
            steps={wizardSteps}
            activeId={activeStep}
            onChange={setActiveStep}
            pendingHint={t('aiProxy.s1097')}
            readyHint={t('aiProxy.s1098')}
            finishAction={
              isAdmin ? (
                <Button
                  size="sm"
                  kind="primary"
                  busy={activating}
                  onClick={() => void handleActivateDefault()}
                >
                  {status?.default_outlet_active
                    ? t('aiProxy.s1029')
                    : t('aiProxy.s1030')}
                </Button>
              ) : (
                <Button size="sm" kind="ghost" onClick={() => setActiveStep('pools')}>
                  {t('aiProxy.s1099')}
                </Button>
              )
            }
          />
        </div>
      )}

      {/* 统一出口历史任务与详细过程（随时展开/查询） */}
      <ProxyTaskHistoryPanel
        provider="unified"
        title={t('aiProxy.s1100')}
        subtitle={t('aiProxy.s1101')}
      />
    </Stack>
  )
}
