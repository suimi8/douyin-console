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
  Page,
  Select,
  Stack,
  StatRow,
  StatTile,
  Tabs,
  Textarea,
  Toggle,
  ago,
  fmtNum,
} from '../components/ui'
import '../styles/ai-proxy.css'

import ProxyTaskHistoryPanel from '../components/ProxyTaskHistoryPanel'

type DsTab = 'chat' | 'accounts' | 'sessions' | 'history' | 'admin_ops'
type DsGuideStep = 'accounts' | 'chat' | 'sessions'
type DsBackend = 'auto' | 'deepseek_web' | 'deepseek_proxy'
type LoginMethod = 'token' | 'password' | 'sms'

interface DsCredential {
  id: string
  label?: string
  display_label?: string
  state?: string
  secret_masked?: string
  secret_tail?: string
  is_mine?: boolean
  last_used_at?: number | string | null
}

interface DsModel {
  id?: string
  model_name: string
  display_name?: string
  enabled?: boolean
  state?: string
  calls?: number
  ok?: number
  failed?: number
  tokens?: number
}

interface DsSessionRow {
  provider_id?: string
  user_key: string
  client_key?: string
  credential_id?: string
  chat_session_id?: string
  title?: string
  model?: string
  sent_user_count?: number
  is_mine?: boolean
  created_at?: number
  updated_at?: number
}

interface DsStatusResp {
  ok?: boolean
  is_admin?: boolean
  adapter_ready?: boolean
  configured?: boolean
  provider_id?: string
  has_bound_account?: boolean
  bound_count?: number
  credentials?: DsCredential[]
  models?: DsModel[]
  sessions?: {
    sessions?: number
    turns?: number
    calls?: number
    ok?: number
    failed?: number
    resets?: number
    oneshot?: number
    tokens?: number
  }
  session_rows?: DsSessionRow[]
  proxy_cluster?: {
    configured?: boolean
    enabled?: boolean
    provider_id?: string
    base_url?: string
    reachable?: boolean
    latency_ms?: number | null
    models?: string[]
  }
}

interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  reasoning?: string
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

export default function DeepSeekProxyWorkbench(props: { embedded?: boolean }) {
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()
  const [tab, setTab] = useState<DsTab>('chat')
  const [guideStep, setGuideStep] = useState<DsGuideStep>('accounts')
  const initialGuidedRef = useRef(false)
  const userPickedTabRef = useRef(false)
  const [status, setStatus] = useState<DsStatusResp | null>(null)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState<unknown>(null)
  const [toast, setToast] = useState('')

  // Chat Playground
  const [backend, setBackend] = useState<DsBackend>('auto')
  const [selectedModel, setSelectedModel] = useState('default')
  const [systemPrompt, setSystemPrompt] = useState('')
  const [streamOn, setStreamOn] = useState(true)
  const [thinkingOn, setThinkingOn] = useState(true)
  const [officialSearchOn, setOfficialSearchOn] = useState(false)
  const [ddgSearchOn, setDdgSearchOn] = useState(true)
  const [persistSession, setPersistSession] = useState(false)
  const [temperature, setTemperature] = useState('0.6')
  const [maxTokens, setMaxTokens] = useState('2048')
  const [promptInput, setPromptInput] = useState('')
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [sending, setSending] = useState(false)
  const abortRef = useRef<AbortController | null>(null)

  // Standalone DuckDuckGo search tester
  const [searchQuery, setSearchQuery] = useState('')
  const [searchOut, setSearchOut] = useState('')
  const [busySearch, setBusySearch] = useState(false)

  // Account binding (3 modes: token / password / sms)
  const [loginMethod, setLoginMethod] = useState<LoginMethod>('token')
  const [tokenInput, setTokenInput] = useState('')
  const [tokenLabel, setTokenLabel] = useState('')
  const [areaCode, setAreaCode] = useState('+86')
  const [mobile, setMobile] = useState('')
  const [password, setPassword] = useState('')
  const [smsCode, setSmsCode] = useState('')
  const [smsSent, setSmsSent] = useState(false)
  const [busyAuth, setBusyAuth] = useState(false)
  const [needCaptchaHint, setNeedCaptchaHint] = useState(false)
  const [probeMsg, setProbeMsg] = useState('')

  // Admin: local deepseek_proxy cluster config
  const [proxyBaseUrl, setProxyBaseUrl] = useState('http://127.0.0.1:8761/v1')
  const [proxyApiKey, setProxyApiKey] = useState('')
  const [proxyEnabled, setProxyEnabled] = useState(true)
  const [busyAdmin, setBusyAdmin] = useState(false)

  const notify = useCallback((msg: string) => {
    setToast(msg)
    window.setTimeout(() => setToast((cur) => (cur === msg ? '' : cur)), 4500)
  }, [])

  const loadStatus = useCallback(async () => {
    setLoading(true)
    try {
      const res = await api.get<DsStatusResp>('/api/ai_proxies/deepseek/status')
      setStatus(res)
      if (res.proxy_cluster?.base_url) setProxyBaseUrl(res.proxy_cluster.base_url)
      if (res.proxy_cluster?.enabled !== undefined) setProxyEnabled(Boolean(res.proxy_cluster.enabled))
    } catch (e) {
      setErr(e)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadStatus()
  }, [loadStatus])

  useEffect(() => {
    if ((!isAdmin || !showDetails) && tab === 'admin_ops') setTab('chat')
  }, [isAdmin, showDetails, tab])

  useEffect(() => {
    if (!showDetails && guideStep === 'accounts' && tab === 'chat' && !userPickedTabRef.current) {
      setTab('accounts')
    }
  }, [showDetails, guideStep, tab])

  // 首次状态加载后一次性高亮下一步待完成环节，不劫持用户后续手动切换
  useEffect(() => {
    if (!status || initialGuidedRef.current || userPickedTabRef.current) return
    initialGuidedRef.current = true
    const hasChannel = (status.credentials?.length ?? 0) > 0 || Boolean(status.proxy_cluster?.reachable)
    if (!hasChannel) {
      setGuideStep('accounts')
      if (!showDetails) setTab('accounts')
    } else {
      setGuideStep('chat')
      setTab('chat')
    }
  }, [status, showDetails])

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
    if (ddgSearchOn) {
      try {
        const sr = await api.post<{ results?: { title?: string; url?: string; snippet?: string }[] }>(
          '/api/ai_proxies/deepseek/v1/tools/search',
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
            '以下是实时联网检索结果（DuckDuckGo 优先，自动兜底），请优先结合最新检索事实回答并在必要时注明来源链接：',
            ctxBlock,
          ]
            .filter(Boolean)
            .join('\n\n')
        }
      } catch {
        /* 联网检索失败不阻断正常对话 */
      }
    }

    const apiMessages = [
      ...(effectiveSystem ? [{ role: 'system', content: effectiveSystem }] : []),
      ...nextHistory.map((m) => ({ role: m.role, content: m.content })),
    ]

    const payload: Record<string, unknown> = {
      model: selectedModel,
      backend,
      messages: apiMessages,
      temperature: Number(temperature) || 0.6,
      max_tokens: Number(maxTokens) || 2048,
      thinking: thinkingOn,
      search: officialSearchOn,
      persist_session: persistSession,
      stream: streamOn,
    }

    try {
      if (!streamOn) {
        const res = await api.post<Record<string, unknown>>(
          '/api/ai_proxies/deepseek/v1/chat/completions',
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
        const resp = await fetch('/api/ai_proxies/deepseek/v1/chat/completions', {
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
                const em = (ev.error as Record<string, unknown>).message || JSON.stringify(ev.error)
                accText += `\n[错误] ${em}`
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
              /* ignore non-json SSE lines */
            }
          }
        }
      }
      if (persistSession) void loadStatus()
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

  // -------------------- Accounts Binding Actions --------------------
  const handleBindToken = async () => {
    const cleanToken = tokenInput.trim().replace(/^Bearer\s+/i, '').trim()
    if (!cleanToken) return
    setBusyAuth(true)
    setErr(null)
    setNeedCaptchaHint(false)
    try {
      const res = await api.post<{ latency_ms?: number; models?: unknown[] }>('/api/llm/deepseek/token', {
        token: cleanToken,
        label: tokenLabel.trim() || '我的 DeepSeek 账号',
        provider_id: 'deepseek_web',
      }, undefined, 45000)
      setTokenInput('')
      setTokenLabel('')
      notify(`DeepSeek Token 校验并绑定成功 (延迟 ${res.latency_ms ?? 0}ms)`)
      void loadStatus()
    } catch (e) {
      setErr(e)
    } finally {
      setBusyAuth(false)
    }
  }

  const handlePasswordLogin = async () => {
    if (!mobile.trim() || !password) return
    setBusyAuth(true)
    setErr(null)
    setNeedCaptchaHint(false)
    try {
      await api.post('/api/llm/deepseek/login', {
        mobile: mobile.trim(),
        password,
        area_code: areaCode.trim() || '+86',
        provider_id: 'deepseek_web',
      }, undefined, 45000)
      setPassword('')
      notify('DeepSeek 手机号密码登录并绑定成功')
      void loadStatus()
    } catch (e) {
      const detail = (e as { detail?: { need_captcha?: boolean } })?.detail
      if (detail && detail.need_captcha) setNeedCaptchaHint(true)
      setErr(e)
    } finally {
      setBusyAuth(false)
    }
  }

  const handleSendSms = async () => {
    if (!mobile.trim()) return
    setBusyAuth(true)
    setErr(null)
    setNeedCaptchaHint(false)
    try {
      await api.post('/api/llm/deepseek/sms/send', {
        mobile: mobile.trim(),
        area_code: areaCode.trim() || '+86',
        provider_id: 'deepseek_web',
      }, undefined, 30000)
      setSmsSent(true)
      notify('验证码已发送至手机，请查收')
    } catch (e) {
      const detail = (e as { detail?: { need_captcha?: boolean } })?.detail
      if (detail && detail.need_captcha) setNeedCaptchaHint(true)
      setErr(e)
    } finally {
      setBusyAuth(false)
    }
  }

  const handleSmsLogin = async () => {
    if (!mobile.trim() || !smsCode.trim()) return
    setBusyAuth(true)
    setErr(null)
    try {
      await api.post('/api/llm/deepseek/sms/login', {
        mobile: mobile.trim(),
        code: smsCode.trim(),
        area_code: areaCode.trim() || '+86',
        provider_id: 'deepseek_web',
      }, undefined, 45000)
      setSmsCode('')
      notify('DeepSeek 短信验证码登录并绑定成功')
      void loadStatus()
    } catch (e) {
      setErr(e)
    } finally {
      setBusyAuth(false)
    }
  }

  const handleProbeCredential = async (cid: string) => {
    setErr(null)
    setProbeMsg(`正在探活凭据 ${cid}...`)
    try {
      const res = await api.post<{ latency_ms?: number; models?: string[] }>(
        `/api/ai_proxies/deepseek/credentials/${encodeURIComponent(cid)}/probe`,
        {},
        undefined,
        45000,
      )
      setProbeMsg(`✅ 探活通过 (${res.latency_ms ?? 0}ms)，可用模型：${(res.models || ['default', 'expert', 'vision']).join(', ')}`)
      void loadStatus()
    } catch (e) {
      setProbeMsg('')
      setErr(e)
    }
  }

  const handleDeleteCredential = async (cid: string) => {
    setErr(null)
    try {
      await api.del(`/api/ai_proxies/deepseek/credentials/${encodeURIComponent(cid)}`)
      notify(`已解绑 DeepSeek 凭据 ${cid}`)
      void loadStatus()
    } catch (e) {
      setErr(e)
    }
  }

  // -------------------- Sessions Actions --------------------
  const handleDeleteSession = async (userKey: string) => {
    setErr(null)
    try {
      await api.del('/api/llm/deepseek/sessions', { provider_id: 'deepseek_web', user_key: userKey })
      notify(`已重置上游会话 ${userKey}`)
      void loadStatus()
    } catch (e) {
      setErr(e)
    }
  }

  const handleClearAllSessions = async () => {
    setErr(null)
    try {
      const res = await api.del<{ deleted?: number }>('/api/llm/deepseek/sessions', {
        provider_id: 'deepseek_web',
        all: true,
      })
      notify(`已清理 ${res.deleted ?? 0} 个上游 DeepSeek 会话树`)
      void loadStatus()
    } catch (e) {
      setErr(e)
    }
  }

  // -------------------- Admin Actions --------------------
  const handleSaveProxyCluster = async () => {
    if (!isAdmin) return
    setBusyAdmin(true)
    setErr(null)
    try {
      await api.post('/api/ai_proxies/deepseek/admin/proxy-config', {
        base_url: proxyBaseUrl.trim(),
        api_key: proxyApiKey.trim() || undefined,
        enabled: proxyEnabled,
      })
      setProxyApiKey('')
      notify('本地 DeepSeek 反代集群配置已保存并热生效')
      void loadStatus()
    } catch (e) {
      setErr(e)
    } finally {
      setBusyAdmin(false)
    }
  }

  const handleSyncLlm = async () => {
    if (!isAdmin) return
    setBusyAdmin(true)
    setErr(null)
    try {
      await api.post('/api/ai_proxies/deepseek/admin/sync-llm', {})
      notify('DeepSeek 网页端与本地反代模型已同步至控制台大模型底座')
      void loadStatus()
    } catch (e) {
      setErr(e)
    } finally {
      setBusyAdmin(false)
    }
  }

  const creds = status?.credentials || []
  const models = status?.models || []
  const sessionRows = status?.session_rows || []
  const proxyCluster = status?.proxy_cluster
  const credsCount = creds.length
  const sessionCount = Number(status?.sessions?.sessions ?? sessionRows.length ?? 0)

  const handleTabChange = useCallback((nextTab: DsTab) => {
    userPickedTabRef.current = true
    setTab(nextTab)
    if (nextTab === 'accounts' || nextTab === 'admin_ops') setGuideStep('accounts')
    else if (nextTab === 'sessions') setGuideStep('sessions')
    else setGuideStep('chat')
  }, [])

  const handleGuideStepChange = useCallback((step: DsGuideStep) => {
    userPickedTabRef.current = true
    setGuideStep(step)
    setTab(step)
  }, [])

  const guideSteps = useMemo<WizardStepDef<DsGuideStep>[]>(() => {
    if (!showDetails) {
      return [
        {
          id: 'accounts',
          title: '绑定账号',
          desc: '手机登录或粘贴 Token 绑定你的 DeepSeek 账号',
          done: credsCount > 0 || Boolean(proxyCluster?.reachable),
          badge: credsCount > 0 ? `已绑 ${credsCount} 个` : proxyCluster?.reachable ? '已就绪' : '待绑定',
        },
        {
          id: 'chat',
          title: '在线对话',
          desc: '支持深度思考 (R1) 与联网搜索问答',
          done: messages.length > 0,
          lockReason: '请先在第 1 步绑定你的 DeepSeek 账号',
          badge: messages.length > 0 ? `${messages.length} 条对话` : '去对话',
        },
        {
          id: 'sessions',
          title: '历史会话',
          desc: '查看或清理你近期保存的对话记录',
          done: sessionCount > 0,
          lockReason: '请先完成对话后再管理历史会话',
          badge: sessionCount > 0 ? `${sessionCount} 条` : '暂无',
        },
      ]
    }
    return [
      {
        id: 'accounts',
        title: '绑定凭据 / 检测集群',
        desc: '导入个人 userToken / 手机登录，或确认本地 8761 集群在线',
        done: credsCount > 0 || Boolean(proxyCluster?.reachable),
        badge: credsCount > 0
          ? `${credsCount} 个凭据`
          : proxyCluster?.reachable
            ? '集群在线'
            : '待绑定',
      },
      {
        id: 'chat',
        title: '对话验证与接入底座',
        desc: '测试深度思考 R1 / 联网检索流式对话并同步大模型底座',
        done: messages.length > 0,
        lockReason: '请先在第 1 步绑定 DeepSeek 凭据或确保本地反代集群在线',
        badge: messages.length > 0 ? `${messages.length} 条对话` : '待验证',
      },
      {
        id: 'sessions',
        title: '会话树管理',
        desc: '查看模型调用统计与多租户隔离的上游对话会话树',
        done: sessionCount > 0,
        lockReason: '请先完成对话验证或产生上游会话后再管理会话树',
        badge: sessionCount > 0 ? `${sessionCount} 条会话` : '暂无会话',
      },
    ]
  }, [showDetails, credsCount, proxyCluster?.reachable, messages.length, sessionCount])

  const tabsList = useMemo(() => {
    const base: { key: DsTab; label: string; count?: number }[] = [
      { key: 'chat', label: '💬 模型与对话测试' },
      { key: 'accounts', label: '🔑 账号接入与凭据', count: creds.length },
      { key: 'sessions', label: '🧵 会话树与模型监控', count: sessionRows.length },
      { key: 'history', label: '📜 历史任务与过程' },
    ]
    if (isAdmin) {
      base.push({ key: 'admin_ops', label: '🛠️ 管理员集群配置' })
    }
    return base
  }, [isAdmin, creds.length, sessionRows.length])

  const body = (
    <Stack gap={14}>
      {err ? <ErrorBox error={err} onClose={() => setErr(null)} /> : null}
      {toast ? <div className="aip-toast">✅ {toast}</div> : null}

      {/* Hero 总览 */}
      {showDetails ? (
        <div className="aip-hero">
          <div className="aip-hero-top">
            <div className="aip-hero-title">
              <span style={{ fontSize: 22 }}>🐳</span>
              <h2>DeepSeek 反代网关工作台</h2>
              <Badge tone={status?.adapter_ready ? 'ok' : 'warn'}>
                网页端 PoW 适配器 {status?.adapter_ready ? '已就绪' : '未就绪'}
              </Badge>
              <Badge tone={proxyCluster?.reachable ? 'ok' : 'neutral'}>
                本地集群 {proxyCluster?.reachable ? `在线 (${proxyCluster.latency_ms ?? 0}ms)` : '未连接'}
              </Badge>
              {isAdmin ? <Badge tone="info">管理员全权视图</Badge> : <Badge tone="neutral">多租户隔离视图</Badge>}
            </div>
            <div className="aip-hero-actions">
              <Button size="sm" kind="ghost" busy={loading} onClick={() => void loadStatus()}>
                刷新状态
              </Button>
              {isAdmin && (
                <Button size="sm" kind="primary" busy={busyAdmin} onClick={() => void handleSyncLlm()}>
                  🔗 同步大模型底座
                </Button>
              )}
            </div>
          </div>
          <div className="aip-endpoints">
            <span className="aip-endpoint-chip">
              插件兼容接口: /api/ai_proxies/deepseek/v1/chat/completions
              <CopyButton text="/api/ai_proxies/deepseek/v1/chat/completions" label="复制" />
            </span>
            <span className="aip-endpoint-chip">
              本地集群: {proxyCluster?.base_url || 'http://127.0.0.1:8761/v1'}
              <CopyButton text={proxyCluster?.base_url || 'http://127.0.0.1:8761/v1'} label="复制" />
            </span>
            <span className="muted">
              已绑账号：{creds.length} 个 · 活跃会话：{sessionRows.length} 条
            </span>
          </div>
        </div>
      ) : (
        <div className="simple-kpi-strip">
          <div className="simple-kpi-item">
            <span>🐳 DeepSeek AI 助手</span>
            <strong>
              {creds.length > 0 || proxyCluster?.reachable ? '🟢 已就绪' : '⚪ 待绑定账号'}
            </strong>
          </div>
          <div className="simple-kpi-item">
            <span>已绑账号</span>
            <strong>{creds.length} 个</strong>
          </div>
          <div className="simple-kpi-item">
            <span>历史会话</span>
            <strong>{sessionRows.length} 条</strong>
          </div>
          <div style={{ marginLeft: 'auto' }}>
            <Button size="sm" kind="ghost" busy={loading} onClick={() => void loadStatus()}>
              🔄 刷新状态
            </Button>
          </div>
        </div>
      )}

      {/* 紧凑型上手引导向导条（极简视图下隐藏重复 Tab 栏） */}
      <StepWizardBar
        compact
        title={showDetails ? 'DeepSeek 反代上手向导' : '使用步骤'}
        steps={guideSteps}
        activeId={guideStep}
        onChange={handleGuideStepChange}
      />

      {showDetails && (
        <Tabs tabs={tabsList} active={tab} onChange={(k) => handleTabChange(k as DsTab)} />
      )}

      {/* ==================== TAB 1: 模型与对话测试 ==================== */}
      {tab === 'chat' && (
        <Stack gap={14}>
          <SimpleGuideBox
            step={2}
            title="直接和 DeepSeek 对话"
            summary="选好模式（可开启深度思考或联网搜索），输入问题点「发送」即可体验回答。"
          />
          <Card
            title={showDetails ? 'DeepSeek 在线对话与思考测试台' : 'DeepSeek 在线对话'}
            subtitle={showDetails ? '自动路由优先走你绑定的 DeepSeek 网页端 PoW 通道，无个人账号时回退至本地反代集群 (:8761)' : undefined}
          >
            <Stack gap={12}>
              {showDetails ? (
                <>
                  <div className="aip-grid-3">
                    <Field label="路由通道">
                      <Select<DsBackend>
                        value={backend}
                        onChange={setBackend}
                        options={[
                          { value: 'auto', label: '自动优选（有绑号走网页端，否则走本地集群）' },
                          { value: 'deepseek_web', label: '强制走 DeepSeek 网页端 (PoW WASM)' },
                          { value: 'deepseek_proxy', label: '强制走本地反代集群 (:8761)' },
                        ]}
                      />
                    </Field>
                    <Field label="目标模型">
                      <Select
                        value={selectedModel}
                        onChange={setSelectedModel}
                        options={[
                          { value: 'default', label: 'default — DeepSeek 快速（支持思考/联网）' },
                          { value: 'expert', label: 'expert — DeepSeek 专家（R1 深度思考）' },
                          { value: 'vision', label: 'vision — DeepSeek 识图' },
                          { value: 'deepseek-chat', label: 'deepseek-chat — 本地反代主模型' },
                          { value: 'deepseek-reasoner', label: 'deepseek-reasoner — 深度思考映射' },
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
                  <Field label="System Prompt（可选）">
                    <Input value={systemPrompt} onChange={setSystemPrompt} placeholder="设定角色或回答风格..." />
                  </Field>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                    <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center' }}>
                      <Toggle checked={streamOn} onChange={setStreamOn} label="SSE 流式" />
                      <Toggle checked={thinkingOn} onChange={setThinkingOn} label="深度思考 (R1)" />
                      <Toggle checked={officialSearchOn} onChange={setOfficialSearchOn} label="DeepSeek 官方联网" />
                      <Toggle checked={ddgSearchOn} onChange={setDdgSearchOn} label="🦆 DuckDuckGo 联网增强" />
                      <Toggle checked={persistSession} onChange={setPersistSession} label="复用上游会话树" />
                    </div>
                    <Button size="sm" kind="ghost" onClick={() => setMessages([])}>清空对话</Button>
                  </div>
                </>
              ) : (
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                    <div style={{ minWidth: 210 }}>
                      <Select
                        value={selectedModel}
                        onChange={setSelectedModel}
                        options={[
                          { value: 'default', label: 'DeepSeek 快速回答' },
                          { value: 'expert', label: 'DeepSeek 深度思考 (R1)' },
                          { value: 'vision', label: 'DeepSeek 识图理解' },
                        ]}
                      />
                    </div>
                    <Toggle checked={thinkingOn} onChange={setThinkingOn} label="深度思考 (R1)" />
                    <Toggle checked={ddgSearchOn} onChange={setDdgSearchOn} label="🌐 联网搜索" />
                  </div>
                  <Button size="sm" kind="ghost" onClick={() => setMessages([])}>清空对话</Button>
                </div>
              )}

              <div className="aip-chat-box">
                {!messages.length ? (
                  <Empty
                    label="暂无对话记录"
                    hint={
                      creds.length === 0 && !proxyCluster?.reachable
                        ? '请先在第 1 步绑定你的 DeepSeek 账号'
                        : '在下方输入问题，立即开始对话体验'
                    }
                  />
                ) : (
                  messages.map((m, i) => (
                    <div key={i} className={`aip-msg ${m.role === 'user' ? 'aip-msg-user' : 'aip-msg-assistant'}`}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 4 }}>
                        {m.role === 'user' ? '🧑 你' : `🐳 ${selectedModel}`}
                      </div>
                      {m.reasoning ? (
                        <div className="aip-msg-reasoning">
                          <strong>深度思考过程：</strong>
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
            <Card title="🦆 DuckDuckGo 联网搜索测试" subtitle="优先 DuckDuckGo 三端点并行竞速，自动降级公网搜索">
              <Stack gap={8}>
                <div style={{ display: 'flex', gap: 8 }}>
                  <Input value={searchQuery} onChange={setSearchQuery} placeholder="输入搜索关键词..." />
                  <Button
                    size="sm"
                    kind="primary"
                    busy={busySearch}
                    onClick={async () => {
                      if (!searchQuery.trim()) return
                      setBusySearch(true)
                      setErr(null)
                      try {
                        const res = await api.post<unknown>('/api/ai_proxies/deepseek/v1/tools/search', {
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
          )}
        </Stack>
      )}

      {/* ==================== TAB 2: 账号接入与凭据 ==================== */}
      {tab === 'accounts' && (
        <Stack gap={14}>
          <SimpleGuideBox
            step={1}
            title="绑定你的 DeepSeek 账号"
            summary="选择用手机登录或粘贴 Token 绑定账号，绑定成功后即可进入第 2 步开始对话。"
          />
          <Card
            title={showDetails ? '绑定 DeepSeek 网页端账号（多租户加密隔离）' : '绑定我的 DeepSeek 账号'}
            subtitle={showDetails ? '支持 3 种方式：浏览器 DevTools 导入 userToken、手机号+密码登录、手机号+短信验证码登录；凭据仅加密保存在本机后端' : '支持粘贴登录凭证或使用手机号直接登录，仅限你本人使用'}
          >
            <Stack gap={12}>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind={loginMethod === 'token' ? 'primary' : 'default'} onClick={() => setLoginMethod('token')}>
                  🔑 导入 userToken（推荐）
                </Button>
                <Button size="sm" kind={loginMethod === 'password' ? 'primary' : 'default'} onClick={() => setLoginMethod('password')}>
                  📱 手机号 + 密码登录
                </Button>
                <Button size="sm" kind={loginMethod === 'sms' ? 'primary' : 'default'} onClick={() => setLoginMethod('sms')}>
                  ✉️ 手机短信验证码登录
                </Button>
              </div>

              {needCaptchaHint && (
                <div className="aip-admin-banner">
                  <span>⚠️ DeepSeek 登录接口触发了数美图形验证码，建议直接切换上方「🔑 导入 userToken（推荐）」：在浏览器登录 chat.deepseek.com 后按 F12 → Application → Local Storage → 复制 <code>userToken</code> 中的 value 粘贴即可。</span>
                </div>
              )}

              {loginMethod === 'token' && (
                <Stack gap={10}>
                  <div className="aip-grid-2">
                    <Field label="DeepSeek User Token（必填）">
                      <Input value={tokenInput} onChange={setTokenInput} placeholder="粘贴 chat.deepseek.com localStorage.userToken..." />
                    </Field>
                    <Field label="账号备注名（可选）">
                      <Input value={tokenLabel} onChange={setTokenLabel} placeholder="如：主力 DeepSeek 账号" />
                    </Field>
                  </div>
                  <div>
                    <Button kind="primary" size="sm" busy={busyAuth} onClick={() => void handleBindToken()}>
                      验证并绑定 Token
                    </Button>
                  </div>
                  <div className="aip-code">{`📖 如何 10 秒获取 DeepSeek User Token（免滑块 / 免验证码）：
1. 浏览器访问 https://chat.deepseek.com 并登录您的 DeepSeek 账号；
2. 按 F12 打开开发者工具 → Application (应用) → Storage → Local Storage → https://chat.deepseek.com；
3. 复制键名 userToken 对应的 value 值（或 Network 请求头 Authorization: Bearer <token>），直接粘贴到上方输入框即可。
🛡️ 多租户 4 层物理隔离：您绑定的凭据与上游会话树均强制隔离在个人租户命名空间内，绝不与其他用户串号。`}</div>
                </Stack>
              )}

              {loginMethod === 'password' && (
                <Stack gap={10}>
                  <div className="aip-grid-3">
                    <Field label="区号"><Input value={areaCode} onChange={setAreaCode} placeholder="+86" /></Field>
                    <Field label="手机号"><Input value={mobile} onChange={setMobile} placeholder="138xxxxxxxx" /></Field>
                    <Field label="登录密码"><Input type="password" value={password} onChange={setPassword} placeholder="输入密码" /></Field>
                  </div>
                  <div>
                    <Button kind="primary" size="sm" busy={busyAuth} onClick={() => void handlePasswordLogin()}>
                      登录并自动绑定
                    </Button>
                  </div>
                </Stack>
              )}

              {loginMethod === 'sms' && (
                <Stack gap={10}>
                  <div className="aip-grid-3">
                    <Field label="区号"><Input value={areaCode} onChange={setAreaCode} placeholder="+86" /></Field>
                    <Field label="手机号"><Input value={mobile} onChange={setMobile} placeholder="138xxxxxxxx" /></Field>
                    <Field label="短信验证码"><Input value={smsCode} onChange={setSmsCode} placeholder="6 位验证码" /></Field>
                  </div>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Button size="sm" busy={busyAuth} onClick={() => void handleSendSms()}>
                      {smsSent ? '重新发送验证码' : '发送短信验证码'}
                    </Button>
                    <Button kind="primary" size="sm" busy={busyAuth} disabled={!smsCode.trim()} onClick={() => void handleSmsLogin()}>
                      验证码登录并绑定
                    </Button>
                  </div>
                </Stack>
              )}
            </Stack>
          </Card>

          <Card
            title="已绑定 DeepSeek 凭据列表"
            actions={<Button size="sm" kind="ghost" busy={loading} onClick={() => void loadStatus()}>刷新</Button>}
          >
            {probeMsg && <div className="aip-toast" style={{ marginBottom: 10 }}>{probeMsg}</div>}
            {!creds.length ? (
              <Empty label="尚未绑定个人 DeepSeek 账号" hint="未绑定个人账号时，系统会自动使用管理员配置的本地反代集群（若在线）" />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>备注 / 归属</th>
                      <th>脱敏凭据</th>
                      <th>状态</th>
                      <th>最近使用</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {creds.map((c) => (
                      <tr key={c.id}>
                        <td>
                          <div style={{ fontWeight: 600 }}>{c.display_label || c.label || c.id}</div>
                          <div className="muted" style={{ fontSize: 11 }}>{c.id}</div>
                        </td>
                        <td><code>{c.secret_masked || `****${c.secret_tail || ''}`}</code></td>
                        <td>
                          <Badge tone={c.state === 'active' ? 'ok' : 'warn'}>{c.state || 'active'}</Badge>
                        </td>
                        <td className="muted" style={{ fontSize: 12 }}>
                          {c.last_used_at ? ago(c.last_used_at) : '未使用'}
                        </td>
                        <td>
                          <div className="aip-row-actions">
                            <Button size="sm" kind="ghost" onClick={() => void handleProbeCredential(c.id)}>连通测活</Button>
                            <Button size="sm" kind="danger" onClick={() => void handleDeleteCredential(c.id)}>解绑删除</Button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </Stack>
      )}

      {/* ==================== TAB 3: 会话树与模型监控 ==================== */}
      {tab === 'sessions' && (
        <Stack gap={14}>
          <SimpleGuideBox
            step={3}
            title="管理历史对话记录"
            summary="查看或清理你近期保存的 DeepSeek 会话记录。"
          />
          {showDetails && (
            <>
              <StatRow>
                <StatTile label="活跃上游会话" value={fmtNum(status?.sessions?.sessions ?? sessionRows.length)} />
                <StatTile label="累计调用次数" value={fmtNum(status?.sessions?.calls ?? 0)} hint={`成功 ${fmtNum(status?.sessions?.ok ?? 0)}`} />
                <StatTile label="累计轮次" value={fmtNum(status?.sessions?.turns ?? 0)} />
                <StatTile label="累计估算 Tokens" value={fmtNum(status?.sessions?.tokens ?? 0)} />
              </StatRow>

              <Card title="DeepSeek 模型统计">
                {!models.length ? (
                  <Empty label="暂无模型记录" hint="绑定账号或管理员同步大模型底座后将自动登记 default / expert / vision 模型" />
                ) : (
                  <div className="aip-table-wrap">
                    <table className="aip-table">
                      <thead>
                        <tr>
                          <th>模型名</th>
                          <th>展示名称</th>
                          <th>状态</th>
                          <th>调用 / 成功 / 失败</th>
                          <th>Tokens</th>
                        </tr>
                      </thead>
                      <tbody>
                        {models.map((m) => (
                          <tr key={m.id || m.model_name}>
                            <td><code>{m.model_name}</code></td>
                            <td>{m.display_name || '-'}</td>
                            <td><Badge tone={m.enabled === false ? 'neutral' : 'ok'}>{m.state || (m.enabled === false ? '停用' : '启用')}</Badge></td>
                            <td>{fmtNum(m.calls ?? 0)} / {fmtNum(m.ok ?? 0)} / {fmtNum(m.failed ?? 0)}</td>
                            <td>{fmtNum(m.tokens ?? 0)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>
            </>
          )}

          <Card
            title={showDetails ? '上游 DeepSeek 对话会话树（多租户隔离）' : '我的对话历史记录'}
            actions={
              <div style={{ display: 'flex', gap: 8 }}>
                <Button size="sm" kind="ghost" onClick={() => void loadStatus()}>刷新</Button>
                <Button size="sm" kind="danger" disabled={!sessionRows.length} onClick={() => void handleClearAllSessions()}>
                  一键清空全部会话
                </Button>
              </div>
            }
          >
            {!sessionRows.length ? (
              <Empty label="暂无保存的历史会话" />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>标题</th>
                      {showDetails && <th>租户会话 Key</th>}
                      <th>模型</th>
                      <th>已发轮次</th>
                      <th>最近更新</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sessionRows.map((s) => (
                      <tr key={s.user_key}>
                        <td>{s.title || '—'}</td>
                        {showDetails && <td><code>{s.client_key || s.user_key}</code></td>}
                        <td><Badge tone="info">{s.model || 'default'}</Badge></td>
                        <td>{fmtNum(s.sent_user_count ?? 0)}</td>
                        <td className="muted" style={{ fontSize: 12 }}>{s.updated_at ? ago(s.updated_at) : '-'}</td>
                        <td>
                          <Button size="sm" kind="danger" onClick={() => void handleDeleteSession(s.user_key)}>重置删除</Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </Stack>
      )}

      {/* ==================== TAB 4 (ADMIN ONLY): 本地反代集群与底座运维 ==================== */}
      {isAdmin && tab === 'admin_ops' && (
        <Stack gap={14}>
          <div className="aip-admin-banner">
            <span>🛡️ <strong>系统管理员专属：本地 DeepSeek 反代集群配置 (`deepseek_proxy`)</strong> — 管理全站公共反代节点地址与 API Key，并同步到控制台 `LLMRegistry` 供所有登录用户使用。</span>
          </div>

          <Card
            title="本地 DeepSeek 反代集群接入配置 (OpenAI 兼容)"
            actions={
              <div style={{ display: 'flex', gap: 8 }}>
                <Button size="sm" busy={busyAdmin} onClick={() => void handleSyncLlm()}>🔗 同步模型至底座</Button>
                <Button size="sm" kind="primary" busy={busyAdmin} onClick={() => void handleSaveProxyCluster()}>保存集群配置</Button>
              </div>
            }
          >
            <Stack gap={12}>
              <div className="aip-grid-2">
                <Field label="反代集群 Base URL">
                  <Input value={proxyBaseUrl} onChange={setProxyBaseUrl} placeholder="http://127.0.0.1:8761/v1" />
                </Field>
                <Field label="访问 API Key（留空保持原值）">
                  <Input value={proxyApiKey} onChange={setProxyApiKey} placeholder="如 minsheng-ds-local" />
                </Field>
              </div>
              <Toggle checked={proxyEnabled} onChange={setProxyEnabled} label="启用本地 DeepSeek 反代集群 (deepseek_proxy)" />
              <div className="aip-code">{`当前状态：${proxyCluster?.reachable ? `在线 (${proxyCluster.latency_ms ?? 0}ms)` : '未检测到本地 8761 反代进程'}
已发现模型：${(proxyCluster?.models || []).join(', ') || '（无）'}`}</div>
            </Stack>
          </Card>
        </Stack>
      )}
      {tab === 'history' && (
        <ProxyTaskHistoryPanel
          provider="deepseek"
          title="📜 DeepSeek 反代 · 历史任务与详细过程"
          subtitle="记录所有 DeepSeek 网页端 PoW 与本地反代集群对话及联网搜索任务，含深度思考链与耗时追踪"
        />
      )}
    </Stack>
  )

  if (props.embedded) return body
  return (
    <Page fullWidth title="🐳 DeepSeek 反代网关" desc="DeepSeek 网页端 PoW 适配器、多租户账号绑定与本地反代集群工作台">
      {body}
    </Page>
  )
}
