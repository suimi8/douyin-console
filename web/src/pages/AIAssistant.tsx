// AI 助手：单会话 Web 聊天。
//
// 会话归属：浏览器本地生成一个 user_key (localStorage: console.ai.user)，
// 后端按 user_key 只保存一条会话 —— 页面本身不创建/切换多会话。
// 后端: POST /api/ai/chat, GET /api/ai/chat/history, POST /api/ai/chat/clear
import { useEffect, useRef, useState } from 'react'
import { api, useAction, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import { t, useLang } from '../i18n'
import { Markdown } from '../components/Markdown'
import PageSettings from '../components/settings/PageSettings'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { safeExternalUrl } from '../lib/safeUrl'
import {
  Badge,
  Button,
  Card,
  Confirm,
  Empty,
  ErrorBox,
  Loading,
  Mono,
  Page,
  Row,
  Stack,
  Toggle,
  ago,
} from '../components/ui'

const USER_KEY_STORAGE = 'console.ai.user'

interface ChatSearchMeta {
  count?: number
  query?: string
  error?: string
}

interface ChatMeta {
  model?: string | null
  provider?: string | null
  latency_ms?: number | null
  total_tokens?: number | null
  search?: ChatSearchMeta | null
  sources?: string[] | null
  blocked?: boolean
  safety?: unknown
}

interface ChatMessage {
  role: string
  content: string
  meta?: ChatMeta | null
  created_at?: number | string | null
}

interface ChatSession {
  title?: string
  created_at?: number
  updated_at?: number
}

interface ChatHistory {
  user_key?: string
  session?: ChatSession | null
  messages?: ChatMessage[]
  stats?: Record<string, number>
}

interface ChatResp {
  ok?: boolean
  content?: string
  user_key?: string
  model?: string | null
  provider?: string | null
  latency_ms?: number | null
  total_tokens?: number | null
  sources?: string[]
  search?: ChatSearchMeta
  safety?: unknown
  blocked?: boolean
}

interface PersonaResp {
  ok?: boolean
  persona_name?: string
  default_persona?: string
  custom_persona?: string
  current_persona?: string
  clause?: string
  values?: string
}

// 模块级缓存：StrictMode 下 useState 初始化器会被调用两次，
// 若每次都生成新 key 并写 localStorage，内存里的 key 会和磁盘上的不一致；
// 同时优先读 localStorage，确保退出登录清除 console.ai.user 后立刻隔离新租户会话。
let cachedUserKey = ''
let storageAvailable = true

function ensureUserKey(): string {
  try {
    const saved = localStorage.getItem(USER_KEY_STORAGE)
    if (saved) {
      cachedUserKey = saved
      return saved
    }
  } catch {
    storageAvailable = false
    if (cachedUserKey) return cachedUserKey
  }
  if (!storageAvailable && cachedUserKey) return cachedUserKey
  let raw = ''
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      raw = crypto.randomUUID()
    }
  } catch {
    /* 旧浏览器没有 randomUUID */
  }
  if (!raw) raw = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`
  const key = 'u_' + raw.replace(/[^a-zA-Z0-9_-]/g, '').slice(0, 40)
  try {
    localStorage.setItem(USER_KEY_STORAGE, key)
  } catch {
    storageAvailable = false
    /* 存不进去时本次会话仍可用 */
  }
  cachedUserKey = key
  return key
}

function MessageBubble(props: { m: ChatMessage }) {
  const m = props.m
  const mine = m.role === 'user'
  const meta = m.meta
  const sources = (meta?.sources ?? [])
    .map((u) => safeExternalUrl(u))
    .filter((u): u is string => Boolean(u))
  const bits: string[] = []
  if (meta?.model) bits.push(String(meta.model))
  if (meta?.latency_ms) bits.push(t('aichat.meta.latency', { n: meta.latency_ms }))
  if (meta?.total_tokens) bits.push(t('aichat.meta.tokens', { n: meta.total_tokens }))
  const hasFoot = !mine && (bits.length > 0 || !!meta?.search || sources.length > 0)

  return (
    <div style={{ display: 'flex', justifyContent: mine ? 'flex-end' : 'flex-start' }}>
      <div
        className="card"
        style={{
          padding: '8px 11px',
          maxWidth: 'min(760px, 92%)',
          background: mine ? 'var(--nav-on-bg)' : 'var(--bg2)',
          borderColor: mine ? 'var(--line-strong)' : 'var(--line)',
        }}
      >
        <div
          className="hint"
          style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 4 }}
        >
          <strong>{mine ? t('aichat.you') : t('aichat.assistant')}</strong>
          {m.created_at ? <span>· {ago(m.created_at)}</span> : null}
          {meta?.blocked ? <Badge tone="bad">{t('aichat.blocked')}</Badge> : null}
        </div>

        {mine ? (
          <div style={{ whiteSpace: 'pre-wrap', fontSize: 14, lineHeight: 1.6 }}>{m.content}</div>
        ) : (
          <Markdown text={m.content} />
        )}

        {hasFoot ? (
          <div
            className="hint"
            style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 3 }}
          >
            {bits.length > 0 ? <div>{bits.join(' · ')}</div> : null}
            {meta?.search?.count ? (
              <div>{t('aichat.search_used', { n: meta.search.count })}</div>
            ) : null}
            {meta?.search?.error ? (
              <div>{t('aichat.search_failed', { err: meta.search.error })}</div>
            ) : null}
            {sources.length > 0 ? (
              <div>
                <div>{t('aichat.sources')}</div>
                {sources.map((u, i) => {
                  const safeHref = safeExternalUrl(u)
                  if (!safeHref) return null
                  return (
                    <a
                      key={i}
                      href={safeHref}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="clamp-1"
                      style={{ display: 'block' }}
                    >
                      {i + 1}. {safeHref}
                    </a>
                  )
                })}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  )
}

function PendingBubble(props: { text: string }) {
  return (
    <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
      <div
        className="card"
        style={{
          padding: '8px 11px',
          maxWidth: 'min(760px, 92%)',
          background: 'var(--nav-on-bg)',
          borderColor: 'var(--line-strong)',
          opacity: 0.75,
        }}
      >
        <div className="hint" style={{ marginBottom: 4 }}>
          <strong>{t('aichat.you')}</strong>
        </div>
        <div style={{ whiteSpace: 'pre-wrap', fontSize: 14, lineHeight: 1.6 }}>{props.text}</div>
      </div>
    </div>
  )
}

export default function AIAssistant(props?: { embedded?: boolean }) {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const { user } = useAuth()
  const [userKey] = useState<string>(() => ensureUserKey())
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [input, setInput] = useState(() =>
    readSessionDraft<string>(user?.id, 'ai.assistant.draft', ''),
  )
  const [search, setSearch] = useState(true)
  const [pending, setPending] = useState<string | null>(null)
  const [confirmClear, setConfirmClear] = useState(false)
  const [flash, setFlash] = useState('')
  const [showPersona, setShowPersona] = useState(false)
  const [draftPersona, setDraftPersona] = useState('')
  const [savingPersona, setSavingPersona] = useState(false)
  const [personaSavedMsg, setPersonaSavedMsg] = useState('')
  const listRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    setInput(readSessionDraft<string>(user?.id, 'ai.assistant.draft', ''))
  }, [user?.id])

  useEffect(() => {
    writeSessionDraft(user?.id, 'ai.assistant.draft', input)
  }, [user?.id, input])

  const histQ = useQuery(
    () => api.get<ChatHistory>('/api/ai/chat/history', { user_key: userKey }),
    [userKey],
    { enabled: !!userKey },
  )
  const personaQ = useQuery(
    () => api.get<PersonaResp>('/api/ai/persona'),
    [],
  )

  useEffect(() => {
    if (personaQ.data) {
      setDraftPersona(personaQ.data.custom_persona || personaQ.data.current_persona || '')
    }
  }, [personaQ.data])

  const handleSavePersona = async () => {
    setSavingPersona(true)
    setPersonaSavedMsg('')
    try {
      await api.post('/api/ai/persona', { persona: draftPersona })
      setPersonaSavedMsg(t('opsEx.asst.personaSaved'))
      personaQ.reload()
      setTimeout(() => setPersonaSavedMsg(''), 4000)
    } catch (e: any) {
      setPersonaSavedMsg(t('opsEx.asst.personaSaveFail', { msg: e?.message || t('opsEx.asst.opError') }))
    } finally {
      setSavingPersona(false)
    }
  }

  const handleResetDefaultPersona = () => {
    if (personaQ.data?.default_persona) {
      setDraftPersona(personaQ.data.default_persona)
    }
  }

  // 历史只在挂载/重新拉取时回填；发送成功后本地追加，不再 reload（否则会重复）。
  useEffect(() => {
    if (!histQ.data) return
    setMessages(
      (histQ.data.messages ?? []).filter((m) => m.role === 'user' || m.role === 'assistant'),
    )
  }, [histQ.data])

  // 新消息/等待回复时自动滚到底部。
  useEffect(() => {
    const el = listRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [messages, pending])

  const sendA = useAction(async (text: string) => {
    // 联网搜索 + 模型生成可能远超默认 20s，单独放宽到 120s。
    return api.post<ChatResp>(
      '/api/ai/chat',
      { message: text, user_key: userKey, search, temperature: 0.6 },
      undefined,
      120000,
    )
  })

  const clearA = useAction(async () => {
    return api.post<{ ok?: boolean; deleted?: number }>(
      '/api/ai/chat/clear',
      undefined,
      { user_key: userKey },
    )
  })

  const submit = async () => {
    const text = input.trim()
    if (!text || sendA.busy) return
    setInput('')
    setFlash('')
    setPending(text)
    const r = await sendA.run(text)
    setPending(null)
    if (!r) {
      // 失败时把内容放回输入框，避免用户重打。
      setInput(text)
      return
    }
    const now = Date.now() / 1000
    const meta: ChatMeta = {
      model: r.model,
      provider: r.provider,
      latency_ms: r.latency_ms,
      total_tokens: r.total_tokens,
      sources: r.sources,
      search: r.search,
      blocked: r.blocked,
    }
    setMessages((prev) => [
      ...prev,
      { role: 'user', content: text, meta: null, created_at: now },
      { role: 'assistant', content: r.content ?? '', meta, created_at: now },
    ])
  }

  const doClear = async () => {
    const r = await clearA.run()
    if (!r) return
    setMessages([])
    setInput('')
    setPending(null)
    setConfirmClear(false)
    setFlash(t('aichat.clear_done'))
    histQ.reload()
  }

  const sessionTitle = histQ.data?.session?.title

  const content = (
    <>
      <Stack>
        <Card
          title={sessionTitle || t('aichat.session_title')}
          subtitle={t('aichat.turn_count', { n: messages.length })}
          actions={
            <Row gap={8}>
              <Badge tone="info">
                {t('aichat.persona_badge', {
                  name: personaQ.data?.persona_name || t('aichat.persona_default_name'),
                })}
              </Badge>
              <Button
                size="sm"
                kind="ghost"
                onClick={() => setShowPersona((v) => !v)}
              >
                {showPersona ? t('aichat.persona_hide') : t('aichat.persona_show')}
              </Button>
              <Toggle checked={search} onChange={setSearch} label={t('aichat.search')} />
              <Button
                size="sm"
                kind="ghost"
                disabled={sendA.busy}
                onClick={() => {
                  clearA.clear()
                  setConfirmClear(true)
                }}
              >
                {t('aichat.new')}
              </Button>
            </Row>
          }
        >
          {showPersona ? (
            <div
              className="card"
              style={{
                padding: 16,
                marginBottom: 14,
                background: 'var(--bg3)',
                border: '1px solid var(--line)',
                borderRadius: 12,
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <strong style={{ fontSize: 14, color: 'var(--fg)' }}>
                    {t('opsEx.asst.personaTitle')}
                  </strong>
                  {personaQ.data?.custom_persona ? (
                    <Badge tone="ok">{t('opsEx.asst.personaCustom')}</Badge>
                  ) : (
                    <Badge tone="info">{t('opsEx.asst.personaDefault')}</Badge>
                  )}
                </div>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <button
                    type="button"
                    onClick={handleResetDefaultPersona}
                    className="btn btn-secondary"
                    style={{ fontSize: 12, padding: '3px 10px' }}
                    title={t('opsEx.asst.resetTitle')}
                  >
                    {t('opsEx.asst.resetBtn')}
                  </button>
                  <button
                    type="button"
                    onClick={handleSavePersona}
                    disabled={savingPersona}
                    className="btn btn-primary"
                    style={{ fontSize: 12, padding: '3px 14px' }}
                  >
                    {savingPersona ? t('opsEx.asst.saving') : t('opsEx.asst.saveBtn')}
                  </button>
                </div>
              </div>

              <textarea
                value={draftPersona}
                onChange={(e) => setDraftPersona(e.target.value)}
                placeholder={t('opsEx.asst.personaPlaceholder')}
                rows={6}
                className="input"
                style={{
                  width: '100%',
                  fontFamily: 'inherit',
                  fontSize: 13,
                  lineHeight: 1.6,
                  resize: 'vertical',
                  minHeight: 110,
                  marginBottom: 8,
                }}
              />

              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12, color: 'var(--fg2)' }}>
                <span>{t('opsEx.asst.personaTip')}</span>
                {personaSavedMsg && (
                  <strong style={{ color: personaSavedMsg.startsWith('✓') ? '#10b981' : '#ef4444' }}>
                    {personaSavedMsg}
                  </strong>
                )}
              </div>
            </div>
          ) : null}
          <div
            ref={listRef}
            style={{
              maxHeight: '58vh',
              overflowY: 'auto',
              display: 'flex',
              flexDirection: 'column',
              gap: 10,
              paddingRight: 4,
            }}
          >
            {histQ.loading && !messages.length ? <Loading /> : null}
            {messages.map((m, i) => (
              <MessageBubble key={i} m={m} />
            ))}
            {pending ? (
              <>
                <PendingBubble text={pending} />
                <div className="hint">{t('aichat.busy_hint')}</div>
              </>
            ) : null}
            {!messages.length && !pending && !histQ.loading && !histQ.error ? (
              <Empty label={t('aichat.empty')} hint={t('aichat.empty_hint')} />
            ) : null}
          </div>

          {histQ.error ? <ErrorBox error={histQ.error} onRetry={histQ.reload} /> : null}
          {sendA.error ? <ErrorBox error={sendA.error} /> : null}
          {flash ? <Badge tone="ok">{flash}</Badge> : null}

          <div
            style={{
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
              borderTop: '1px solid var(--line)',
              paddingTop: 10,
            }}
          >
            <textarea
              className="input"
              rows={3}
              value={input}
              placeholder={t('aichat.placeholder')}
              disabled={sendA.busy || histQ.loading}
              style={{ resize: 'vertical', minHeight: 70 }}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key !== 'Enter' || e.shiftKey) return
                // 中文输入法选词时的 Enter 不能当发送
                if (e.nativeEvent.isComposing) return
                e.preventDefault()
                void submit()
              }}
            />
            <div className="row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
              <span className="hint">
                {t('aichat.enter_hint')}
                {search ? ` · ${t('aichat.search_on')}` : ` · ${t('aichat.search_off')}`}
              </span>
              <Button
                kind="primary"
                busy={sendA.busy}
                disabled={!input.trim() || histQ.loading}
                onClick={() => void submit()}
              >
                {sendA.busy ? t('aichat.sending') : t('aichat.send')}
              </Button>
            </div>
          </div>
        </Card>

        <div className="hint">
          {t('aichat.key_hint')} <Mono>{userKey}</Mono>
        </div>
      </Stack>

      <Confirm
        open={confirmClear}
        title={t('aichat.clear_title')}
        body={
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <div>{t('aichat.clear_body')}</div>
            {clearA.error ? <ErrorBox error={clearA.error} /> : null}
          </div>
        }
        confirmLabel={t('aichat.new')}
        danger
        busy={clearA.busy}
        onConfirm={() => void doClear()}
        onCancel={() => {
          setConfirmClear(false)
          clearA.clear()
        }}
      />
    </>
  )

  if (props?.embedded) {
    return content
  }

  return (
    <Page
      title={t('aichat.title')}
      desc={t('aichat.desc')}
      actions={
        // R2: AI 分析全局域 (ai.*) + 助手用联网搜索 (websearch.*)
        <PageSettings prefixes={['ai.', 'websearch.']} />
      }
    >
      {content}
    </Page>
  )
}
