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
  Page,
  Select,
  Stack,
  StatRow,
  StatTile,
  Textarea,
  Toggle,
  ago,
  fmtNum,
} from '../components/ui'
import '../styles/ai-proxy.css'

import ProxyTaskHistoryPanel from '../components/ProxyTaskHistoryPanel'

type DsTab = 'chat' | 'accounts' | 'sessions' | 'history' | 'admin_ops'
type DsGuideStep = 'accounts' | 'chat' | 'sessions' | 'history'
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
  const lang = useLang()
  const { user } = useAuth()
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
  const [systemPrompt, setSystemPrompt] = useState(() =>
    readSessionDraft<{ promptInput: string; systemPrompt: string }>(user?.id, 'proxy.deepseek.draft', {
      promptInput: '',
      systemPrompt: '',
    }).systemPrompt,
  )
  const [streamOn, setStreamOn] = useState(true)
  const [thinkingOn, setThinkingOn] = useState(true)
  const [officialSearchOn, setOfficialSearchOn] = useState(false)
  const [ddgSearchOn, setDdgSearchOn] = useState(true)
  const [persistSession, setPersistSession] = useState(false)
  const [temperature, setTemperature] = useState('0.6')
  const [maxTokens, setMaxTokens] = useState('2048')
  const [promptInput, setPromptInput] = useState(() =>
    readSessionDraft<{ promptInput: string; systemPrompt: string }>(user?.id, 'proxy.deepseek.draft', {
      promptInput: '',
      systemPrompt: '',
    }).promptInput,
  )
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [sending, setSending] = useState(false)
  const abortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    const saved = readSessionDraft<{ promptInput: string; systemPrompt: string }>(user?.id, 'proxy.deepseek.draft', {
      promptInput: '',
      systemPrompt: '',
    })
    setPromptInput(saved.promptInput)
    setSystemPrompt(saved.systemPrompt)
  }, [user?.id])

  useEffect(() => {
    writeSessionDraft(user?.id, 'proxy.deepseek.draft', { promptInput, systemPrompt })
  }, [user?.id, promptInput, systemPrompt])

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
            .map((h, idx) => t('aiProxy.tpl.searchResultItem', { idx: idx + 1, title: h.title || '', url: h.url || '', snippet: h.snippet || '' }))
            .join('\n\n')
          effectiveSystem = [
            effectiveSystem,
            t('aiProxy.s851'),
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
                  const em = (ev.error as Record<string, unknown>).message || JSON.stringify(ev.error)
                  accText += t('aiProxy.tpl.streamErrLine', { msg: String(em) })
                }
                const choice = ((ev.choices as Record<string, unknown>[]) || [])[0]
                const delta = choice?.delta as Record<string, unknown> | undefined
                if (delta?.content) accText += String(delta.content)
                if (delta?.reasoning_content) accReason += String(delta.reasoning_content)
                batcher.schedule({ content: accText, reasoning: accReason })
              } catch {
                /* ignore non-json SSE lines */
              }
            }
          }
          batcher.flushNow()
        } finally {
          batcher.cancel()
        }
      }
      if (persistSession) void loadStatus()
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
        label: tokenLabel.trim() || t('aiProxy.s852'),
        provider_id: 'deepseek_web',
      }, undefined, 45000)
      setTokenInput('')
      setTokenLabel('')
      notify(t('aiProxy.tpl.dsTokenBound', { ms: res.latency_ms ?? 0 }))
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
      notify(t('aiProxy.s853'))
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
      notify(t('aiProxy.s854'))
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
      notify(t('aiProxy.s855'))
      void loadStatus()
    } catch (e) {
      setErr(e)
    } finally {
      setBusyAuth(false)
    }
  }

  const handleProbeCredential = async (cid: string) => {
    setErr(null)
    setProbeMsg(t('aiProxy.tpl.dsProbingCred', { id: cid }))
    try {
      const res = await api.post<{ latency_ms?: number; models?: string[] }>(
        `/api/ai_proxies/deepseek/credentials/${encodeURIComponent(cid)}/probe`,
        {},
        undefined,
        45000,
      )
      setProbeMsg(t('aiProxy.tpl.dsProbeOk', { ms: res.latency_ms ?? 0, models: (res.models || ['default', 'expert', 'vision']).join(', ') }))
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
      notify(t('aiProxy.tpl.dsUnboundCred', { id: cid }))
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
      notify(t('aiProxy.tpl.dsResetSession', { key: userKey }))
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
      notify(t('aiProxy.tpl.dsClearedSessions', { count: res.deleted ?? 0 }))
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
      notify(t('aiProxy.s856'))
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
      notify(t('aiProxy.s857'))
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
    else if (nextTab === 'history') setGuideStep('history')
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
          title: t('aiProxy.s858'),
          desc: t('aiProxy.s859'),
          done: credsCount > 0 || Boolean(proxyCluster?.reachable),
          badge: credsCount > 0 ? t('aiProxy.tpl.boundCount', { count: credsCount }) : proxyCluster?.reachable ? t('aiProxy.s48') : t('aiProxy.s640'),
        },
        {
          id: 'chat',
          title: t('aiProxy.s644'),
          desc: t('aiProxy.s860'),
          done: messages.length > 0,
          lockReason: t('aiProxy.s861'),
          badge: messages.length > 0 ? t('aiProxy.tpl.chatTurns', { count: messages.length }) : t('aiProxy.s53'),
        },
        {
          id: 'sessions',
          title: t('aiProxy.s862'),
          desc: t('aiProxy.s863'),
          done: sessionCount > 0,
          optional: true,
          unlocked: true,
          badge: sessionCount > 0 ? t('aiProxy.tpl.countTiao', { count: sessionCount }) : t('aiProxy.s649'),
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
        id: 'accounts',
        title: t('aiProxy.s864'),
        desc: t('aiProxy.s865'),
        done: credsCount > 0 || Boolean(proxyCluster?.reachable),
        badge: credsCount > 0
          ? t('aiProxy.tpl.credCount', { count: credsCount })
          : proxyCluster?.reachable
            ? t('aiProxy.s866')
            : t('aiProxy.s640'),
      },
      {
        id: 'chat',
        title: t('aiProxy.s867'),
        desc: t('aiProxy.s868'),
        done: messages.length > 0,
        lockReason: t('aiProxy.s869'),
        badge: messages.length > 0 ? t('aiProxy.tpl.chatTurns', { count: messages.length }) : t('aiProxy.s870'),
      },
      {
        id: 'sessions',
        title: t('aiProxy.s871'),
        desc: t('aiProxy.s872'),
        done: sessionCount > 0,
        optional: true,
        unlocked: true,
        badge: sessionCount > 0 ? t('aiProxy.tpl.sessionCountLabel', { count: sessionCount }) : t('aiProxy.s873'),
      },
      {
        id: 'history',
        title: t('aiProxy.s40'),
        desc: t('aiProxy.s41'),
        done: false,
        optional: true,
        unlocked: true,
        badge: t('aiProxy.s59'),
      },
    ]
  }, [showDetails, credsCount, proxyCluster?.reachable, messages.length, sessionCount, lang])

  const body = (
    <Stack gap={10}>
      {err ? <ErrorBox error={err} onClose={() => setErr(null)} /> : null}
      {toast ? <div className="aip-toast">✅ {toast}</div> : null}

      {/* 紧凑单行服务控制与端点工具栏 */}
      {showDetails ? (
        <div className="aip-hero" style={{ padding: '10px 12px', gap: 6, minWidth: 0 }}>
          <div className="aip-hero-top" style={{ gap: 8 }}>
            <div className="aip-hero-title" style={{ gap: 7, minWidth: 0 }}>
              <span style={{ fontSize: 19 }}>🐳</span>
              <h2 style={{ fontSize: 15.5 }}>{t('aiProxy.s874')}</h2>
              <HelpTipPopover
                size="sm"
                title={t('aiProxy.s63')}
                items={[
                  t('aiProxy.s875'),
                  t('aiProxy.s876'),
                  t('aiProxy.s877'),
                ]}
              />
              <Badge tone={status?.adapter_ready ? 'ok' : 'warn'}>
                PoW {status?.adapter_ready ? t('aiProxy.s206') : t('aiProxy.s878')}
              </Badge>
              <Badge tone={proxyCluster?.reachable ? 'ok' : 'neutral'}>
                {t('aiProxy.s879')} {proxyCluster?.reachable ? t('aiProxy.tpl.onlineLatency', { ms: proxyCluster.latency_ms ?? 0 }) : t('aiProxy.s880')}
              </Badge>
              <Badge tone="neutral">{t('aiProxy.s61')} {creds.length} {t('aiProxy.s881')} {sessionRows.length}</Badge>
            </div>
            <div className="aip-hero-actions" style={{ gap: 6 }}>
              <Button size="sm" kind="ghost" busy={loading} onClick={() => void loadStatus()}>
                {loading ? t('aiProxy.s442') : t('aiProxy.s121')}
              </Button>
              {isAdmin && (
                <Button size="sm" kind="primary" busy={busyAdmin} onClick={() => void handleSyncLlm()}>
                  {busyAdmin ? t('aiProxy.s441') : t('aiProxy.s146')}
                </Button>
              )}
            </div>
          </div>
          <div className="aip-endpoints" style={{ gap: 6, minWidth: 0 }}>
            <span className="aip-endpoint-chip" style={{ padding: '2px 8px', fontSize: 11.5, maxWidth: '100%', overflowWrap: 'anywhere' }}>
              {t('aiProxy.s882')}
              <CopyButton text="/api/ai_proxies/deepseek/v1/chat/completions" label={t('aiProxy.s128')} />
            </span>
            <span className="aip-endpoint-chip" style={{ padding: '2px 8px', fontSize: 11.5, maxWidth: '100%', overflowWrap: 'anywhere' }}>
              {t('aiProxy.s883')} {proxyCluster?.base_url || 'http://127.0.0.1:8761/v1'}
              <CopyButton text={proxyCluster?.base_url || 'http://127.0.0.1:8761/v1'} label={t('aiProxy.s128')} />
            </span>
          </div>
        </div>
      ) : (
        <div className="simple-kpi-strip">
          <div className="simple-kpi-item">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <span>{t('aiProxy.s884')}</span>
              <HelpTipPopover
                size="sm"
                title={t('aiProxy.s63')}
                items={[
                  t('aiProxy.s885'),
                  t('aiProxy.s886'),
                ]}
              />
            </span>
            <strong>
              {creds.length > 0 || proxyCluster?.reachable ? t('aiProxy.s682') : t('aiProxy.s887')}
            </strong>
          </div>
          <div className="simple-kpi-item">
            <span>{t('aiProxy.s888')}</span>
            <strong>{creds.length} {t('aiProxy.s86')}</strong>
          </div>
          <div className="simple-kpi-item">
            <span>{t('aiProxy.s862')}</span>
            <strong>{sessionRows.length} {t('aiProxy.s889')}</strong>
          </div>
          <div style={{ marginLeft: 'auto' }}>
            <Button size="sm" kind="ghost" busy={loading} onClick={() => void loadStatus()}>
              {loading ? t('aiProxy.s442') : t('aiProxy.s466')}
            </Button>
          </div>
        </div>
      )}

      {/* 单层紧凑向导 + 管理员集群配置直达胶囊（消除双 Tab 栏堆叠） */}
      <StepWizardBar
        compact
        title={showDetails ? t('aiProxy.s890') : t('aiProxy.s686')}
        steps={guideSteps}
        activeId={guideStep}
        onChange={handleGuideStepChange}
        extra={
          isAdmin && showDetails ? (
            <Button
              size="sm"
              kind={tab === 'admin_ops' ? 'primary' : 'ghost'}
              onClick={() => handleTabChange('admin_ops')}
            >
              {t('aiProxy.s891')}
            </Button>
          ) : undefined
        }
      />

      {/* ==================== TAB 1: 模型与对话测试 ==================== */}
      {tab === 'chat' && (
        <Stack gap={14}>
          <Card
            title={showDetails ? t('aiProxy.s892') : t('aiProxy.s893')}
            subtitle={showDetails ? t('aiProxy.s894') : undefined}
          >
            <Stack gap={12}>
              {showDetails ? (
                <>
                  <div className="aip-grid-3">
                    <Field label={t('aiProxy.s895')}>
                      <Select<DsBackend>
                        value={backend}
                        onChange={setBackend}
                        options={[
                          { value: 'auto', label: t('aiProxy.s896') },
                          { value: 'deepseek_web', label: t('aiProxy.s897') },
                          { value: 'deepseek_proxy', label: t('aiProxy.s898') },
                        ]}
                      />
                    </Field>
                    <Field label={t('aiProxy.s163')}>
                      <Select
                        value={selectedModel}
                        onChange={setSelectedModel}
                        options={[
                          { value: 'default', label: t('aiProxy.s899') },
                          { value: 'expert', label: t('aiProxy.s900') },
                          { value: 'vision', label: t('aiProxy.s901') },
                          { value: 'deepseek-chat', label: t('aiProxy.s902') },
                          { value: 'deepseek-reasoner', label: t('aiProxy.s903') },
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
                  <Field label={t('aiProxy.s165')}>
                    <Input value={systemPrompt} onChange={setSystemPrompt} placeholder={t('aiProxy.s166')} />
                  </Field>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                    <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center' }}>
                      <Toggle checked={streamOn} onChange={setStreamOn} label={t('aiProxy.s904')} />
                      <Toggle checked={thinkingOn} onChange={setThinkingOn} label={t('aiProxy.s905')} />
                      <Toggle checked={officialSearchOn} onChange={setOfficialSearchOn} label={t('aiProxy.s906')} />
                      <Toggle checked={ddgSearchOn} onChange={setDdgSearchOn} label={t('aiProxy.s907')} />
                      <Toggle checked={persistSession} onChange={setPersistSession} label={t('aiProxy.s908')} />
                    </div>
                    <Button size="sm" kind="ghost" onClick={() => setMessages([])}>{t('aiProxy.s102')}</Button>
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
                          { value: 'default', label: t('aiProxy.s909') },
                          { value: 'expert', label: t('aiProxy.s910') },
                          { value: 'vision', label: t('aiProxy.s911') },
                        ]}
                      />
                    </div>
                    <Toggle checked={thinkingOn} onChange={setThinkingOn} label={t('aiProxy.s905')} />
                    <Toggle checked={ddgSearchOn} onChange={setDdgSearchOn} label={t('aiProxy.s101')} />
                  </div>
                  <Button size="sm" kind="ghost" onClick={() => setMessages([])}>{t('aiProxy.s102')}</Button>
                </div>
              )}

              <div className="aip-chat-box">
                {!messages.length ? (
                  <Empty
                    label={t('aiProxy.s172')}
                    hint={
                      creds.length === 0 && !proxyCluster?.reachable
                        ? t('aiProxy.s861')
                        : t('aiProxy.s707')
                    }
                  />
                ) : (
                  messages.map((m, i) => (
                    <div key={i} className={`aip-msg ${m.role === 'user' ? 'aip-msg-user' : 'aip-msg-assistant'}`}>
                      <div style={{ fontSize: 11, color: 'var(--fg2)', marginBottom: 4 }}>
                        {m.role === 'user' ? t('aiProxy.s105') : `🐳 ${selectedModel}`}
                      </div>
                      {m.reasoning ? (
                        <div className="aip-msg-reasoning">
                          <strong>{t('aiProxy.s912')}</strong>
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
            <Card title={t('aiProxy.s709')} subtitle={t('aiProxy.s913')}>
              <Stack gap={8}>
                <div style={{ display: 'flex', gap: 8 }}>
                  <Input value={searchQuery} onChange={setSearchQuery} placeholder={t('aiProxy.s178')} />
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
                    {t('aiProxy.s179')}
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
          <Card
            title={showDetails ? t('aiProxy.s914') : t('aiProxy.s915')}
            subtitle={showDetails ? t('aiProxy.s916') : t('aiProxy.s917')}
          >
            <Stack gap={12}>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind={loginMethod === 'token' ? 'primary' : 'default'} onClick={() => setLoginMethod('token')}>
                  {t('aiProxy.s918')}
                </Button>
                <Button size="sm" kind={loginMethod === 'password' ? 'primary' : 'default'} onClick={() => setLoginMethod('password')}>
                  {t('aiProxy.s919')}
                </Button>
                <Button size="sm" kind={loginMethod === 'sms' ? 'primary' : 'default'} onClick={() => setLoginMethod('sms')}>
                  {t('aiProxy.s920')}
                </Button>
              </div>

              {needCaptchaHint && (
                <div className="aip-admin-banner">
                  <span>{t('aiProxy.s921')} <code>userToken</code> {t('aiProxy.s922')}</span>
                </div>
              )}

              {loginMethod === 'token' && (
                <Stack gap={10}>
                  <div className="aip-grid-2">
                    <Field label={t('aiProxy.s923')}>
                      <Input value={tokenInput} onChange={setTokenInput} placeholder={t('aiProxy.s924')} />
                    </Field>
                    <Field label={t('aiProxy.s93')}>
                      <Input value={tokenLabel} onChange={setTokenLabel} placeholder={t('aiProxy.s925')} />
                    </Field>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                    <Button kind="primary" size="sm" busy={busyAuth} onClick={() => void handleBindToken()}>
                      {t('aiProxy.s926')}
                    </Button>
                    <HelpTipPopover
                      size="sm"
                      label={t('aiProxy.s927')}
                      title={t('aiProxy.s928')}
                      items={[
                        t('aiProxy.s929'),
                        t('aiProxy.s930'),
                        t('aiProxy.s931'),
                        t('aiProxy.s932'),
                      ]}
                    />
                  </div>
                </Stack>
              )}

              {loginMethod === 'password' && (
                <Stack gap={10}>
                  <div className="aip-grid-3">
                    <Field label={t('aiProxy.s933')}><Input value={areaCode} onChange={setAreaCode} placeholder="+86" /></Field>
                    <Field label={t('aiProxy.s934')}><Input value={mobile} onChange={setMobile} placeholder="138xxxxxxxx" /></Field>
                    <Field label={t('aiProxy.s935')}><Input type="password" value={password} onChange={setPassword} placeholder={t('aiProxy.s936')} /></Field>
                  </div>
                  <div>
                    <Button kind="primary" size="sm" busy={busyAuth} onClick={() => void handlePasswordLogin()}>
                      {t('aiProxy.s937')}
                    </Button>
                  </div>
                </Stack>
              )}

              {loginMethod === 'sms' && (
                <Stack gap={10}>
                  <div className="aip-grid-3">
                    <Field label={t('aiProxy.s933')}><Input value={areaCode} onChange={setAreaCode} placeholder="+86" /></Field>
                    <Field label={t('aiProxy.s934')}><Input value={mobile} onChange={setMobile} placeholder="138xxxxxxxx" /></Field>
                    <Field label={t('aiProxy.s938')}><Input value={smsCode} onChange={setSmsCode} placeholder={t('aiProxy.s939')} /></Field>
                  </div>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <Button size="sm" busy={busyAuth} onClick={() => void handleSendSms()}>
                      {smsSent ? t('aiProxy.s940') : t('aiProxy.s941')}
                    </Button>
                    <Button kind="primary" size="sm" busy={busyAuth} disabled={!smsCode.trim()} onClick={() => void handleSmsLogin()}>
                      {t('aiProxy.s942')}
                    </Button>
                  </div>
                </Stack>
              )}
            </Stack>
          </Card>

          <Card
            title={t('aiProxy.s943')}
            actions={<Button size="sm" kind="ghost" busy={loading} onClick={() => void loadStatus()}>{t('aiProxy.s121')}</Button>}
          >
            {probeMsg && <div className="aip-toast" style={{ marginBottom: 10 }}>{probeMsg}</div>}
            {!creds.length ? (
              <Empty label={t('aiProxy.s944')} hint={t('aiProxy.s945')} />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>{t('aiProxy.s946')}</th>
                      <th>{t('aiProxy.s947')}</th>
                      <th>{t('aiProxy.s127')}</th>
                      <th>{t('aiProxy.s948')}</th>
                      <th>{t('aiProxy.s200')}</th>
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
                          <Badge tone={c.state === 'active' ? 'ok' : 'warn'}>{workbenchStatusLabel(c.state || 'active')}</Badge>
                        </td>
                        <td className="muted" style={{ fontSize: 12 }}>
                          {c.last_used_at ? ago(c.last_used_at) : t('aiProxy.s949')}
                        </td>
                        <td>
                          <div className="aip-row-actions">
                            <Button size="sm" kind="ghost" onClick={() => void handleProbeCredential(c.id)}>{t('aiProxy.s950')}</Button>
                            <Button size="sm" kind="danger" onClick={() => void handleDeleteCredential(c.id)}>{t('aiProxy.s951')}</Button>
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
          {showDetails && (
            <>
              <StatRow>
                <StatTile label={t('aiProxy.s952')} value={fmtNum(status?.sessions?.sessions ?? sessionRows.length)} />
                <StatTile label={t('aiProxy.s953')} value={fmtNum(status?.sessions?.calls ?? 0)} hint={t('aiProxy.tpl.okCount', { count: fmtNum(status?.sessions?.ok ?? 0) })} />
                <StatTile label={t('aiProxy.s954')} value={fmtNum(status?.sessions?.turns ?? 0)} />
                <StatTile label={t('aiProxy.s955')} value={fmtNum(status?.sessions?.tokens ?? 0)} />
              </StatRow>

              <Card title={t('aiProxy.s956')}>
                {!models.length ? (
                  <Empty label={t('aiProxy.s957')} hint={t('aiProxy.s958')} />
                ) : (
                  <div className="aip-table-wrap">
                    <table className="aip-table">
                      <thead>
                        <tr>
                          <th>{t('aiProxy.s959')}</th>
                          <th>{t('aiProxy.s960')}</th>
                          <th>{t('aiProxy.s127')}</th>
                          <th>{t('aiProxy.s961')}</th>
                          <th>{t('workbenchUi.label.tokens')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {models.map((m) => (
                          <tr key={m.id || m.model_name}>
                            <td><code>{m.model_name}</code></td>
                            <td>{m.display_name || '-'}</td>
                            <td><Badge tone={m.enabled === false ? 'neutral' : 'ok'}>{workbenchStatusLabel(m.state || (m.enabled === false ? 'disabled' : 'active'))}</Badge></td>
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
            title={showDetails ? t('aiProxy.s962') : t('aiProxy.s963')}
            actions={
              <div style={{ display: 'flex', gap: 8 }}>
                <Button size="sm" kind="ghost" onClick={() => void loadStatus()}>{t('aiProxy.s121')}</Button>
                <Button size="sm" kind="danger" disabled={!sessionRows.length} onClick={() => void handleClearAllSessions()}>
                  {t('aiProxy.s964')}
                </Button>
              </div>
            }
          >
            {!sessionRows.length ? (
              <Empty label={t('aiProxy.s965')} />
            ) : (
              <div className="aip-table-wrap">
                <table className="aip-table">
                  <thead>
                    <tr>
                      <th>{t('aiProxy.s966')}</th>
                      {showDetails && <th>{t('aiProxy.s967')}</th>}
                      <th>{t('aiProxy.s291')}</th>
                      <th>{t('aiProxy.s968')}</th>
                      <th>{t('aiProxy.s969')}</th>
                      <th>{t('aiProxy.s200')}</th>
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
                          <Button size="sm" kind="danger" onClick={() => void handleDeleteSession(s.user_key)}>{t('aiProxy.s970')}</Button>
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
            <span>🛡️ <strong>{t('aiProxy.s971')}</strong> {t('aiProxy.s972')}</span>
          </div>

          <Card
            title={t('aiProxy.s973')}
            actions={
              <div style={{ display: 'flex', gap: 8 }}>
                <Button size="sm" busy={busyAdmin} onClick={() => void handleSyncLlm()}>{t('aiProxy.s974')}</Button>
                <Button size="sm" kind="primary" busy={busyAdmin} onClick={() => void handleSaveProxyCluster()}>{t('aiProxy.s975')}</Button>
              </div>
            }
          >
            <Stack gap={12}>
              <div className="aip-grid-2">
                <Field label={t('aiProxy.s976')}>
                  <Input value={proxyBaseUrl} onChange={setProxyBaseUrl} placeholder="http://127.0.0.1:8761/v1" />
                </Field>
                <Field label={t('aiProxy.s977')}>
                  <Input value={proxyApiKey} onChange={setProxyApiKey} placeholder={t('aiProxy.s978')} />
                </Field>
              </div>
              <Toggle checked={proxyEnabled} onChange={setProxyEnabled} label={t('aiProxy.s979')} />
              <div className="aip-code">{t('aiProxy.tpl.dsClusterSummary', { state: proxyCluster?.reachable ? t('aiProxy.tpl.onlineLatency', { ms: proxyCluster.latency_ms ?? 0 }) : t('aiProxy.tpl.dsClusterNotDetected'), models: (proxyCluster?.models || []).join(', ') || t('aiProxy.tpl.noneParen') })}</div>
            </Stack>
          </Card>
        </Stack>
      )}
      {tab === 'history' && (
        <ProxyTaskHistoryPanel
          provider="deepseek"
          title={t('aiProxy.s980')}
          subtitle={t('aiProxy.s981')}
        />
      )}
    </Stack>
  )

  if (props.embedded) return body
  return (
    <Page fullWidth title={t('aiProxy.s982')} desc={t('aiProxy.s983')}>
      {body}
    </Page>
  )
}
