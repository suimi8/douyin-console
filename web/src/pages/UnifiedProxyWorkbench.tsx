import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, getConsoleToken } from '../api'
import { getDeviceFingerprint } from '../lib/fingerprint'
import { usePermissions } from '../hooks/usePermissions'
import { useViewMode, SimpleGuideBox } from '../hooks/useViewMode'
import { toast } from '../components/Toast'
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorBox,
  Field,
  Input,
  Stack,
  Toggle,
} from '../components/ui'
import '../styles/ai-proxy.css'

export type PoolKey = 'claude' | 'mistral' | 'deepseek'
type ProviderFilter = 'all' | PoolKey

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

const PROVIDER_META: Record<'auto' | PoolKey, { icon: string; name: string }> = {
  auto: { icon: '✨', name: '自动优选' },
  claude: { icon: '🧠', name: 'Claude 号池' },
  mistral: { icon: '🌪️', name: 'Mistral 号池' },
  deepseek: { icon: '🐳', name: 'DeepSeek 通道' },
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
    if ((head === 'claude' || head === 'mistral' || head === 'deepseek') && rest) {
      return { provider: head, model: rest }
    }
  }
  return { model: val }
}

function modelStateSuffix(m: UnifiedModelItem): string {
  if (m.provider === 'auto') {
    return m.ready ? '在线自动路由' : m.auto_startable ? '发消息自动启动' : '待导入账号'
  }
  if (m.ready) return '在线'
  if (m.auto_startable) return '发消息自动启动'
  if (m.provider === 'deepseek') return '需先绑定账号'
  return '待导入账号'
}

export default function UnifiedProxyWorkbench(props: {
  onManagePool?: (pool: PoolKey) => void
}) {
  const { onManagePool } = props
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()

  const [status, setStatus] = useState<UnifiedStatusResp | null>(null)
  const [models, setModels] = useState<UnifiedModelItem[]>([])
  const [countsByProvider, setCountsByProvider] = useState<Record<string, number>>({})
  const [loading, setLoading] = useState(false)
  const [startingAll, setStartingAll] = useState(false)
  const [activating, setActivating] = useState(false)
  const [err, setErr] = useState<unknown>(null)

  const [providerFilter, setProviderFilter] = useState<ProviderFilter>('all')
  const [selectedModelKey, setSelectedModelKey] = useState<string>('auto')
  const [streamMode, setStreamMode] = useState(true)
  const [thinkingMode, setThinkingMode] = useState(false)
  const [webSearchMode, setWebSearchMode] = useState(false)
  const [systemPrompt, setSystemPrompt] = useState('')
  const [temperature, setTemperature] = useState('0.6')
  const [maxTokens, setMaxTokens] = useState('2048')

  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [chatInput, setChatInput] = useState('')
  const [chatBusy, setChatBusy] = useState(false)
  const chatEndRef = useRef<HTMLDivElement | null>(null)
  const abortRef = useRef<AbortController | null>(null)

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
    return { autoItem, claude, mistral, deepseek }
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
        claude?: { ok?: boolean; error?: string }
        mistral?: { ok?: boolean; error?: string }
      }>('/api/ai_proxies/unified/start-all', undefined, undefined, 60000)
      const okParts: string[] = []
      const failParts: string[] = []
      if (res?.claude?.ok) okParts.push('Claude')
      else if (res?.claude?.error) failParts.push(`Claude: ${res.claude.error}`)
      if (res?.mistral?.ok) okParts.push('Mistral')
      else if (res?.mistral?.error) failParts.push(`Mistral: ${res.mistral.error}`)
      if (okParts.length > 0) {
        toast.success(`已拉起 ${okParts.join('、')} 反代服务，正在刷新全模型列表`)
      }
      if (failParts.length > 0) {
        toast.warn(failParts.join('；'))
      }
      await loadAll(true)
    } catch (e) {
      setErr(e)
      toast.error(e instanceof Error ? e.message : '启动反代服务失败')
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
        `已设为全站默认免 Key AI 出口，共同步 ${res?.total_enabled_models ?? 0} 个聚合模型`,
      )
      await loadAll(true)
    } catch (e) {
      setErr(e)
      toast.error(e instanceof Error ? e.message : '设为默认出口失败')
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
            content: content || '（模型未返回文本内容）',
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
        throw new Error('浏览器未提供流式读取器')
      }
      const decoder = new TextDecoder('utf-8')
      let buf = ''
      let accContent = ''
      let accReasoning = ''
      let finalProv = hdrProv
      let finalModel = hdrModel

      const flushUpdate = () => {
        setMessages((prev) => {
          const copy = [...prev]
          copy[copy.length - 1] = {
            role: 'assistant',
            content: accContent,
            reasoning: accReasoning,
            routedProvider: finalProv,
            routedModel: finalModel,
          }
          return copy
        })
      }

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
            flushUpdate()
          } catch (parseErr) {
            if (parseErr instanceof Error && parseErr.message && !parseErr.message.includes('JSON')) {
              throw parseErr
            }
          }
        }
      }

      if (!accContent && !accReasoning) {
        accContent = '（模型未返回内容，请检查对应号池账号状态或切换其他模型）'
        flushUpdate()
      }
    } catch (e: unknown) {
      if ((e as { name?: string })?.name === 'AbortError') {
        toast.info('已停止本次生成')
        return
      }
      const msg = e instanceof Error ? e.message : String(e || '对话请求失败')
      setErr(new Error(msg))
      setMessages((prev) => {
        const copy = [...prev]
        if (copy.length > 0 && copy[copy.length - 1].role === 'assistant' && !copy[copy.length - 1].content) {
          copy[copy.length - 1] = {
            ...copy[copy.length - 1],
            content: `⚠️ 调用失败：${msg}`,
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
    status?.pools?.claude || { key: 'claude', label: 'Claude 号池', running: false, accounts_count: 0 },
    status?.pools?.mistral || { key: 'mistral', label: 'Mistral 号池', running: false, accounts_count: 0 },
    status?.pools?.deepseek || { key: 'deepseek', label: 'DeepSeek 通道', running: false, accounts_count: 0 },
  ]

  const totalModelCount =
    (countsByProvider.claude || groupedModels.claude.length) +
    (countsByProvider.mistral || groupedModels.mistral.length) +
    (countsByProvider.deepseek || groupedModels.deepseek.length)

  return (
    <Stack gap={14}>
      {/* 顶部统一聚合出口 Hero —— 零 API Key / 零 Base URL 干扰 */}
      <div className="aip-hero">
        <div className="aip-hero-top">
          <div className="aip-hero-title">
            <span style={{ fontSize: 22 }}>🚀</span>
            <h2>AI 反代统一聚合出口</h2>
            <Badge tone={(status?.online_pools ?? 0) > 0 ? 'ok' : 'warn'}>
              在线号池 {status?.online_pools ?? 0} / {status?.total_pools ?? 3}
            </Badge>
            <Badge tone="info">汇总账号 {status?.total_accounts ?? 0} 个</Badge>
            <Badge tone="info">聚合模型 {totalModelCount} 个</Badge>
            {status?.default_outlet_active ? (
              <Badge tone="ok">✅ 已接入全站默认 AI 出口</Badge>
            ) : null}
          </div>

          <div className="aip-hero-actions">
            <Button
              size="sm"
              kind="primary"
              busy={startingAll}
              onClick={() => void handleStartAll()}
            >
              ⚡ 一键启动全部反代
            </Button>
            <Button
              size="sm"
              kind="ghost"
              busy={loading}
              onClick={() => void loadAll(true)}
            >
              🔄 刷新全部模型
            </Button>
            {isAdmin && (
              <Button
                size="sm"
                kind={status?.default_outlet_active ? 'ghost' : 'primary'}
                busy={activating}
                onClick={() => void handleActivateDefault()}
              >
                {status?.default_outlet_active
                  ? '🔗 同步最新模型至全站出口'
                  : '🔗 一键设为全站默认 AI 出口'}
              </Button>
            )}
          </div>
        </div>

        <div style={{ fontSize: 13, color: 'var(--fg2)', lineHeight: 1.55 }}>
          免填 API Key、免配 Base URL：所有反代网关已聚合到这一个出口；选定任意模型直接对话即可自动路由并按需启动对应号池。
          各个号池的账号导入、筛选与维护仍可在上方对应标签页中独立管理。
        </div>
      </div>

      <SimpleGuideBox
        title="免配置直接用，只需 2 步"
        summary="无需填写任何 API Key 或接口地址：1. 在下方下拉框任选 Claude / Mistral / DeepSeek 模型（或直接用「自动优选」）；2. 输入问题发送即可。如需补充账号，点对应号池卡片上的「管理号池」即可。"
      />

      {err ? <ErrorBox error={err} onClose={() => setErr(null)} /> : null}

      {/* 三个独立号池概览卡（各自管理号池，一键直达） */}
      <div className="aip-grid-3">
        {pools.map((pool) => {
          const meta = PROVIDER_META[pool.key]
          const mCount =
            countsByProvider[pool.key] ??
            (pool.key === 'claude'
              ? groupedModels.claude.length
              : pool.key === 'mistral'
                ? groupedModels.mistral.length
                : groupedModels.deepseek.length)
          const statusTone = pool.running ? 'ok' : pool.auto_startable ? 'info' : 'warn'
          const statusLabel = pool.running
            ? '运行中'
            : pool.auto_startable
              ? '按需自动启动'
              : pool.key === 'deepseek'
                ? '待绑定账号'
                : '未启动'
          return (
            <Card key={pool.key}>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 8,
                  marginBottom: 8,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 700, fontSize: 14 }}>
                  <span style={{ fontSize: 18 }}>{meta.icon}</span>
                  <span>{pool.label}</span>
                </div>
                <Badge tone={statusTone}>{statusLabel}</Badge>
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
                  号池账号：<strong style={{ color: 'var(--fg)' }}>{pool.accounts_count}</strong> 个
                </span>
                <span>
                  可用模型：<strong style={{ color: 'var(--fg)' }}>{mCount}</strong> 个
                </span>
                {showDetails && pool.port ? <span>端口 {pool.port}</span> : null}
              </div>

              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                <Button
                  size="sm"
                  kind="ghost"
                  onClick={() => handleFilterChange(pool.key)}
                >
                  选用该号池模型
                </Button>
                {onManagePool && (
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => onManagePool(pool.key)}
                  >
                    管理号池 →
                  </Button>
                )}
              </div>
            </Card>
          )
        })}
      </div>

      {/* 全模型统一对话测试台 */}
      <Card
        title="💬 全模型统一对话测试台"
        subtitle="已聚合 Claude / Mistral / DeepSeek 全部可用模型，无需配置 API Key 与 Base URL，选模型直接开聊"
        actions={
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {(
              [
                { k: 'all', label: `全部模型 (${totalModelCount})` },
                { k: 'claude', label: `🧠 Claude (${countsByProvider.claude ?? groupedModels.claude.length})` },
                { k: 'mistral', label: `🌪️ Mistral (${countsByProvider.mistral ?? groupedModels.mistral.length})` },
                { k: 'deepseek', label: `🐳 DeepSeek (${countsByProvider.deepseek ?? groupedModels.deepseek.length})` },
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
                label="目标模型（支持一键切换全部反代网关模型）"
                hint={selectedModelMeta?.description || undefined}
              >
                <select
                  aria-label="统一聚合模型选择"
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
                      ✨ auto — 智能自动优选（跨号池自动路由）[{modelStateSuffix(groupedModels.autoItem)}]
                    </option>
                  )}

                  {(providerFilter === 'all' || providerFilter === 'claude') &&
                    groupedModels.claude.length > 0 && (
                      <optgroup label={`🧠 Claude 号池（${groupedModels.claude.length} 个模型）`}>
                        {groupedModels.claude.map((m) => (
                          <option key={modelValueKey(m)} value={modelValueKey(m)}>
                            {m.id} · [{modelStateSuffix(m)}]
                          </option>
                        ))}
                      </optgroup>
                    )}

                  {(providerFilter === 'all' || providerFilter === 'mistral') &&
                    groupedModels.mistral.length > 0 && (
                      <optgroup label={`🌪️ Mistral 号池（${groupedModels.mistral.length} 个模型）`}>
                        {groupedModels.mistral.map((m) => (
                          <option key={modelValueKey(m)} value={modelValueKey(m)}>
                            {m.id} · [{modelStateSuffix(m)}]
                          </option>
                        ))}
                      </optgroup>
                    )}

                  {(providerFilter === 'all' || providerFilter === 'deepseek') &&
                    groupedModels.deepseek.length > 0 && (
                      <optgroup label={`🐳 DeepSeek 通道（${groupedModels.deepseek.length} 个模型）`}>
                        {groupedModels.deepseek.map((m) => (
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
                  <Field label="温度">
                    <Input value={temperature} onChange={setTemperature} />
                  </Field>
                </div>
                <div style={{ width: 112 }}>
                  <Field label="最大 Token">
                    <Input value={maxTokens} onChange={setMaxTokens} />
                  </Field>
                </div>
              </>
            )}
          </div>

          {showDetails && (
            <Field label="System Prompt（可选，仅高级视图显示）">
              <Input
                placeholder="例如：你是一位资深抖音运营顾问，回答简洁务实..."
                value={systemPrompt}
                onChange={setSystemPrompt}
              />
            </Field>
          )}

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
              <Toggle checked={streamMode} onChange={setStreamMode} label="流式输出" />
              <Toggle checked={thinkingMode} onChange={setThinkingMode} label="🧠 深度思考" />
              <Toggle checked={webSearchMode} onChange={setWebSearchMode} label="🌐 联网搜索" />
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <Button size="sm" kind="ghost" onClick={() => setMessages([])} disabled={chatBusy || messages.length === 0}>
                清空对话
              </Button>
            </div>
          </div>

          {/* 聊天消息区 */}
          <div className="aip-chat-box">
            {messages.length === 0 ? (
              <Empty
                label="已就绪，选好模型直接开始测试"
                hint="无需配置任何 API Key 或 Base URL。点击下方输入框发一句「你好，请介绍你自己」即可体验统一聚合出口。"
              />
            ) : (
              messages.map((m, i) => {
                const pKey = (m.routedProvider as 'auto' | PoolKey) || 'auto'
                const pMeta = PROVIDER_META[pKey] || { icon: '🤖', name: m.routedProvider || '统一出口' }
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
                      <strong>{m.role === 'user' ? '我' : `${pMeta.icon} ${pMeta.name}`}</strong>
                      {m.role === 'assistant' && m.routedModel ? (
                        <Badge tone="info">{m.routedModel}</Badge>
                      ) : null}
                    </div>
                    {m.reasoning ? (
                      <div className="aip-msg-reasoning">
                        <div style={{ fontWeight: 600, marginBottom: 4 }}>💭 思考过程</div>
                        <div>{m.reasoning}</div>
                      </div>
                    ) : null}
                    <div>{m.content || (chatBusy && i === messages.length - 1 ? '思考生成中...' : '')}</div>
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
                placeholder="输入测试消息（Enter 发送，Shift+Enter 换行）..."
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
                ⏹ 停止
              </Button>
            ) : (
              <Button kind="primary" disabled={!chatInput.trim()} onClick={() => void sendChat()}>
                发送测试
              </Button>
            )}
          </div>

          {/* 管理员可选折叠说明（不打扰普通用户，无任何杂乱 Key/Base URL 表单） */}
          {showDetails && isAdmin && (
            <details style={{ fontSize: 12, color: 'var(--fg2)', marginTop: 4 }}>
              <summary style={{ cursor: 'pointer', userSelect: 'none' }}>
                管理员技术参考（全站已自动内部直连，无需手动复制配置）
              </summary>
              <div style={{ marginTop: 8, lineHeight: 1.7 }}>
                <div>· 控制台内部统一聚合路由：<code>POST /api/ai_proxies/unified/v1/chat/completions</code>（使用当前登录会话鉴权，无需额外 API Key）</div>
                <div>· 聚合全模型列表接口：<code>GET /api/ai_proxies/unified/v1/models</code></div>
                <div>· 平台底座直连 Provider：<code>unified_ai_proxy</code>（<code>kind=ai_proxy_hub</code>，进程内直连，点击上方「一键设为全站默认 AI 出口」后 AI 助手、评论 AI、私信自动回复、线索雷达、AI 外呼自动共享全部号池）</div>
              </div>
            </details>
          )}
        </Stack>
      </Card>
    </Stack>
  )
}
