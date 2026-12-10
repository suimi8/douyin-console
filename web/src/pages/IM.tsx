import { useEffect, useMemo, useRef, useState } from 'react'
import { api, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { useViewMode } from '../hooks/useViewMode'
import { t , useLang } from '../i18n'
import PageSettings from '../components/settings/PageSettings'
import ConversationList, { Avatar, convTitle, parseConvId, safeImageUrl } from '../components/ConversationList'
import type { ImConvRow, ImMsgSummary } from '../components/ConversationList'
import MessageThread from '../components/MessageThread'
import type { ImMsgRow } from '../components/MessageThread'
import SendGatePanel from '../components/SendGatePanel'
import AutoReplyPanel from '../components/AutoReplyPanel'
import { toast } from '../components/Toast'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type WizardStepDef,
} from '../components/StepWizard'
import {
  Async,
  Badge,
  Button,
  Card,
  Confirm,
  Empty,
  ErrorBox,
  Input,
  Page,
  Select,
  Stack,
  StatRow,
  StatTile,
  Toggle,
  ago,
  fmtNum,
} from '../components/ui'
import '../styles/im.css'

type ImStepId = 'conv' | 'send' | 'auto' | 'live'

const IM_FLOW_KEY = 'interaction.im'

/** GET /api/im/accounts 的行 = account.public() 的一部分 + store.im_counts()。 */
interface ImAccountRow {
  account_id: string
  label?: string
  uid?: string
  conversations?: number
  messages?: number
  session_health?: {
    tripped?: boolean
    code?: string
    reason?: string
    tripped_at?: number
  }
}
interface ImAccountsResp {
  accounts?: ImAccountRow[]
}

interface ImConvResp {
  account_id?: string
  source?: string
  conversations?: ImConvRow[]
  count?: number
  total?: number
  inactive_days?: number
  hidden_count?: number
}

interface ImMsgsResp {
  messages?: ImMsgRow[]
  count?: number
  /** 账号级总数, 不是本会话的。 */
  total?: number
}

interface ImSyncResp {
  ok?: boolean
  code?: string
  hint?: string
  error?: string
  account_id?: string
  conversations?: number
  has_more?: boolean
  conversations_persisted?: number
  messages?: number
  has_more_messages?: boolean
  messages_persisted?: number
  client_stats?: { calls?: number; ok?: number; err?: number }
  nicknames_resolved?: number
  nicknames_remaining?: number
  nicknames_error?: string
}

interface ImWsStatus {
  running?: boolean
  connected?: number
  frames?: number
  stored?: number
  last_error?: string
  url?: string
}

const CONV_LIMIT = 100
// 只为了给会话列表算"最后一条消息"摘要, 拉一小段最新的即可。
const SUMMARY_LIMIT = 200
const INACTIVE_DAYS_KEY = 'im.inactiveDays.v3'
const DEFAULT_INACTIVE_DAYS = 30

function clampInactiveDays(n: number): number {
  if (!Number.isFinite(n)) return DEFAULT_INACTIVE_DAYS
  return Math.max(0, Math.min(3650, Math.trunc(n)))
}

function readInactiveDays(): number {
  try {
    const raw = localStorage.getItem(INACTIVE_DAYS_KEY)
    if (raw !== null && raw.trim() !== '') {
      return clampInactiveDays(Number(raw))
    }
  } catch {
    /* localStorage 不可用时退回默认值 */
  }
  return DEFAULT_INACTIVE_DAYS
}

/** 摘要用: 压掉换行、截断。优先用后端 parsed (kind/文本), 空内容不再猜。 */
function oneLine(s: unknown, n = 64): string {
  const raw = typeof s === 'string' ? s : String(s ?? '')
  const flat = raw.replace(/\s+/g, ' ').trim()
  return flat.length > n ? flat.slice(0, n) + '…' : flat
}

/** 对方已注销/资料不存在，或会话没有可解析的 peer。群聊永远有效。 */
function isInvalidConv(c: ImConvRow): boolean {
  if (Number(c.conv_type) === 2) return false
  const name = (c.nickname ?? '').trim()
  if (name.includes('用户不存在')) return true
  const ids = parseConvId(c.conversation_id)
  // 0:1:<self>:<self> 是账号和自己的空壳会话，不是真实聊天对象。
  if (ids.self && ids.peer && ids.self === ids.peer) return true
  const peer = (c.peer_uid ?? '').trim() || ids.peer
  return !peer
}

function previewText(m: ImMsgRow): string {
  // /api/im/messages 已按 message_type 解出 parsed (console/im.py::parse_message):
  // 文本/贴纸关键字直接显示, 图片/卡片/语音用类型标签, 不再回退 "(空内容)"。
  const p = m.parsed
  if (p) {
    const txt = oneLine(p.text ?? '', 64)
    if (txt) return txt
    if (p.kind === 'card') {
      const tt = oneLine(p.title ?? '', 40)
      if (tt) return `[${t('im.msg.kind.card')}] ${tt}`
    }
    switch (p.kind) {
      case 'image': return t('im.msg.kind.image')
      case 'sticker': return t('im.msg.kind.sticker')
      case 'card': return t('im.msg.kind.card')
      case 'audio': return t('im.msg.kind.audio')
      case 'system': return t('im.msg.kind.system')
    }
  }
  const txt = oneLine(m.content, 64)
  if (txt) return txt
  // 未解析出可读内容的消息: 诚实标注类型号。
  return m.message_type !== null && m.message_type !== undefined
    ? `[message_type ${m.message_type}]`
    : t('im.msg.empty')
}

const SIMPLE_AVATAR_KEYS = ['avatar', 'avatar_url', 'avatar_thumb', 'avatar_lq'] as const

function simpleAvatarUrl(c: ImConvRow): string {
  const bag = c as Record<string, unknown>
  for (const k of SIMPLE_AVATAR_KEYS) {
    const hit = safeImageUrl(bag[k])
    if (hit) return hit
  }
  return ''
}

function simpleLastActive(c: ImConvRow): number {
  const v = c.last_active_at ?? c.update_time ?? c.create_time ?? c.synced_at
  const n = typeof v === 'number' ? v : Number(v ?? 0)
  return Number.isFinite(n) ? n : 0
}

function cleanSimplePreview(text: string | undefined): string {
  if (!text) return '暂无消息'
  if (/^\[message_type\s+\d+\]$/i.test(text.trim())) return '[消息]'
  return text
}

export default function IM(props?: { embedded?: boolean }) {
  const embedded = !!props?.embedded
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const { isAdmin, showDetails } = useViewMode()
  const { activeAccountId: globalAccountId, setActive } = useAccount()
  const [accountId, setAccountId] = useState(globalAccountId)
  const [flowMode] = useStepFlowMode(IM_FLOW_KEY)
  const [step, setStep] = useState<ImStepId>('conv')
  const [convId, setConvId] = useState('')
  const [search, setSearch] = useState('')
  const [confirmRealDm, setConfirmRealDm] = useState(false)
  const [confirmAutoReply, setConfirmAutoReply] = useState(false)

  interface ImSendGatesResp {
    gates?: Record<string, unknown>
    blocked_reasons?: string[]
    real_dm_send_enabled?: boolean
    auto_reply_enabled?: boolean
    auto_reply_dry_run?: boolean
    auto_reply_real_send_enabled?: boolean
    transport_status?: {
      active_transport?: string
      active_label?: string
      browser_channel?: { available?: boolean; executable_path?: string; reason?: string }
      desktop_im?: { has_state?: boolean; matched_uid?: boolean }
    }
  }
  const gatesQ = useQuery<ImSendGatesResp>(() => api.get<ImSendGatesResp>('/api/im/send/gates'), [], {
    intervalMs: 20000,
  })
  const toggleDmGate = useAction(async (patch: Record<string, unknown>, confirm: boolean, msg: string) => {
    try {
      const r = await api.patch<{
        ok?: boolean
        results?: { path?: string; key?: string; ok?: boolean; error?: string }[]
      }>('/api/settings', { patch, confirm })
      const bad = (r.results ?? []).filter((it) => it.ok === false)
      if (bad.length > 0) {
        const detail = bad
          .map((b) => [b.path || b.key, b.error || '更新失败'].filter(Boolean).join(': '))
          .join('；')
        throw new Error(detail || '私信设置更新失败')
      }
      toast.success(msg, { title: '私信设置已更新' })
      gatesQ.reload()
      return r
    } catch (e: unknown) {
      const errMsg = e instanceof Error ? e.message : String(e || '私信设置更新失败')
      toast.error(errMsg, { title: '私信设置更新失败' })
      throw e
    }
  })
  const [inactiveDays, setInactiveDays] = useState(readInactiveDays)
  const [hideInvalid, setHideInvalid] = useState(true)
  const [hidePinnedOld, setHidePinnedOld] = useState(false)
  const [delConv, setDelConv] = useState<ImConvRow | null>(null)
  const [cleanOpen, setCleanOpen] = useState(false)
  const [historyProgress, setHistoryProgress] = useState<{ done: number; total: number } | null>(null)
  const sessionWarnedRef = useRef('')
  const historyTried = useRef('')
  const historyRunning = useRef(false)
  const [syncTick, setSyncTick] = useState(0)
  const seenGlobal = useRef(globalAccountId)

  useEffect(() => {
    try {
      localStorage.setItem(INACTIVE_DAYS_KEY, String(inactiveDays))
    } catch {
      /* 隐私模式等场景忽略持久化失败 */
    }
  }, [inactiveDays])

  const accountsQ = useQuery(() => api.get<ImAccountsResp>('/api/im/accounts'), [], {
    intervalMs: 30000,
  })

  const accounts = accountsQ.data?.accounts ?? []
  // 重新扫码后账号 id 会变；旧 id（localStorage / 全局上下文）不能继续用，
  // 否则 /api/im/resolve_peers 等显式带 account_id 的接口会 404/500。
  const effAccount = accounts.some((a) => a.account_id === accountId)
    ? accountId
    : (accounts[0]?.account_id || '')

  useEffect(() => {
    if (!accounts.length) return
    if (accountId && !accounts.some((a) => a.account_id === accountId)) {
      setAccountId(accounts[0].account_id)
    }
  }, [accounts, accountId])

  // 侧栏/其他页面切号后同步到 IM；"自动"（本地空值）不被覆盖。
  useEffect(() => {
    if (globalAccountId !== seenGlobal.current) {
      seenGlobal.current = globalAccountId
      if (globalAccountId) setAccountId(globalAccountId)
    }
  }, [globalAccountId])

  // 换账号后旧会话不再属于当前列表，清掉选中态。
  useEffect(() => {
    setConvId('')
  }, [effAccount])

  const pickAccount = (v: string) => {
    setAccountId(v)
    // 选择具体账号时同步全局；"自动"保持全局不动，避免弄坏默认行为。
    if (v) setActive(v)
  }

  const convQ = useQuery(
    () =>
      api.get<ImConvResp>('/api/im/conversations', {
        account_id: effAccount,
        limit: CONV_LIMIT,
        offset: 0,
        source: 'db',
        inactive_days: inactiveDays,
        include_pinned: hidePinnedOld ? 0 : 1,
      }),
    [effAccount, inactiveDays, hidePinnedOld],
    { enabled: !!effAccount, intervalMs: 20000 },
  )

  const sumQ = useQuery(
    () =>
      api.get<ImMsgsResp>('/api/im/messages', {
        account_id: effAccount,
        limit: SUMMARY_LIMIT,
        offset: 0,
        source: 'db',
      }),
    [effAccount],
    { enabled: !!effAccount, intervalMs: 20000 },
  )

  const wsQ = useQuery(
    () => api.get<ImWsStatus>('/api/im/ws/status', { account_id: effAccount }),
    [effAccount],
    { enabled: !!effAccount, intervalMs: 20000 },
  )

  const wsToggle = useAction(async () => {
    const r = wsQ.data?.running
      ? await api.post('/api/im/ws/stop', undefined, { account_id: effAccount })
      : await api.post('/api/im/ws/start', {
        account_id: effAccount,
        channel: 'frontier-im',
      })
    wsQ.reload()
    return r
  })

  // 默认不自动拉起 frontier-im WS（避免与浏览器/抖音客户端/官方浏览器通道互踢掉线），
  // 改为由用户按需点击「开启实时收信」手动启用。
  const currentAcct = accounts.find((a) => a.account_id === effAccount)
  const sessionHealth = currentAcct?.session_health
  useEffect(() => {
    if (!effAccount || !sessionHealth?.tripped) return
    const key = `${effAccount}:${sessionHealth.tripped_at ?? 0}`
    if (sessionWarnedRef.current === key) return
    sessionWarnedRef.current = key
    toast.warn(
      sessionHealth.reason || '当前抖音账号登录态已失效，已自动暂停后台轮询，请前往「个人中心 → 托管抖音号」重新扫码。',
      { title: '账号会话已熔断保护' },
    )
  }, [effAccount, sessionHealth?.tripped, sessionHealth?.tripped_at, sessionHealth?.reason])

  const sync = useAction(() =>
    api.post<ImSyncResp>('/api/im/sync', {
      account_id: effAccount || undefined,
      conversations: 100,
      messages: 50,
      persist: true,
    }),
  )

  const resolvePeers = useAction((force = false) =>
    api.post<{ resolved?: number; failed?: number; remaining?: number }>(
      '/api/im/resolve_peers',
      { account_id: effAccount || undefined, limit: 100, force },
      undefined,
      120000,
    ),
  )

  const pin = useAction((c: ImConvRow, pinned: boolean) =>
    api.post<{ ok: boolean }>('/api/im/conversations/pin', {
      account_id: effAccount,
      conversation_id: c.conversation_id,
      pinned,
    }),
  )

  const onTogglePin = (c: ImConvRow, pinned: boolean) => {
    void pin.run(c, pinned).then((r) => {
      if (!r) return
      convQ.reload()
      sumQ.reload()
    })
  }

  const removeConvs = useAction(async (ids: string[]) =>
    api.post<{ ok?: boolean; conversations?: number; messages?: number }>(
      '/api/im/conversations/delete',
      { account_id: effAccount, conversation_ids: ids, with_messages: true },
    ),
  )

  // R6: 会话列表本地缓存 —— 请求未回来/失败时先展示上次快照 (stale-while-refresh);
  // 数据到手即回写 localStorage (按账号分桶, 只存最近 150 条), 失败不打断页面。
  const readConvCache = (account: string): ImConvRow[] => {
    try {
      const all = JSON.parse(
        localStorage.getItem('im.conv.cache.v1') || '{}',
      ) as Record<string, { rows?: ImConvRow[] }>
      return all[account]?.rows ?? []
    } catch {
      return []
    }
  }
  const writeConvCache = (account: string, rows: ImConvRow[]) => {
    try {
      const raw = localStorage.getItem('im.conv.cache.v1')
      const all = (raw ? JSON.parse(raw) : {}) as Record<string, { rows?: ImConvRow[] }>
      all[account] = { rows: rows.slice(0, 150) }
      localStorage.setItem('im.conv.cache.v1', JSON.stringify(all))
    } catch {
      // 存储不可用 (无痕/超限) 时静默降级; 缓存不是关键路径
    }
  }
  const cachedConvs = useMemo(() => readConvCache(effAccount), [effAccount])
  const conversations = convQ.data?.conversations ?? cachedConvs
  const invalidConversations = useMemo(
    () => conversations.filter((c) => isInvalidConv(c)),
    [conversations],
  )
  const visibleConversations = useMemo(
    () => (hideInvalid
      ? conversations.filter((c) => !isInvalidConv(c))
      : conversations),
    [conversations, hideInvalid],
  )
  const usingCache = convQ.data == null && cachedConvs.length > 0

  /** 后台逐会话拉完整历史（默认每账号 24h 自动跑一次）。 */
  const runFullHistory = async () => {
    if (!effAccount || historyRunning.current) return
    const rows = visibleConversations.filter(
      (c) => !!c.conversation_id && !isInvalidConv(c),
    )
    if (!rows.length) return
    historyRunning.current = true
    let done = 0
    setHistoryProgress({ done, total: rows.length })
    try {
      for (const c of rows) {
        const cid = c.conversation_id ?? ''
        try {
          const r = await api.post<{ ok?: boolean; code?: string }>(
            '/api/im/sync_conversation',
            {
              account_id: effAccount,
              conversation_id: cid,
              limit: 200,
              max_pages: 20,
              persist: true,
            },
            undefined,
            180000,
          )
          if (r?.ok === false && r.code === 'im_session_invalid') break
        } catch {
          // 单个会话失败不阻塞其余会话
        }
        done += 1
        setHistoryProgress({ done, total: rows.length })
        if (done % 5 === 0) {
          convQ.reload()
          sumQ.reload()
          setSyncTick((n) => n + 1)
        }
        await new Promise((resolve) => setTimeout(resolve, 120))
      }
    } finally {
      historyRunning.current = false
      setHistoryProgress(null)
      convQ.reload()
      sumQ.reload()
      setSyncTick((n) => n + 1)
    }
  }

  useEffect(() => {
    if (!effAccount || convQ.data == null) return
    if (historyTried.current === effAccount) return
    historyTried.current = effAccount
    const key = `im.fullHistory.${effAccount}`
    try {
      const last = Number(localStorage.getItem(key) || 0)
      if (Date.now() - last < 24 * 3600 * 1000) return
      localStorage.setItem(key, String(Date.now()))
    } catch {
      // 隐私模式忽略
    }
    void runFullHistory()
  }, [effAccount, convQ.data])
  useEffect(() => {
    const rows = convQ.data?.conversations
    if (rows?.length) writeConvCache(effAccount, rows)
  }, [convQ.data, effAccount])

  // 任务 11: 首次进入且本地库为空时自动同步一轮, 不再停在「没有会话」空态。
  const autoSynced = useRef<Set<string>>(new Set())
  // 进入私信页默认同步当前账号一次（不依赖本地库是否为空），
  // 之后由 20s 轮询 + 实时收信增量刷新。
  useEffect(() => {
    const key = effAccount || 'auto'
    if (!effAccount || autoSynced.current.has(key)) return
    autoSynced.current.add(key)
    void sync.run().then((r) => {
      if (!r) return
      convQ.reload()
      sumQ.reload()
    })
  }, [effAccount])

  const summaries = useMemo(() => {
    const m: Record<string, ImMsgSummary> = {}
    for (const r of sumQ.data?.messages ?? []) {
      const cid = r.conversation_id ?? ''
      if (!cid) continue
      const at = typeof r.create_time === 'number' ? r.create_time : null
      const cur = m[cid]
      if (!cur) {
        m[cid] = { text: previewText(r), at, count: 1 }
      } else {
        cur.count += 1
        // 后端是 DESC, 先命中的是最新; 只在拿到更新的时间戳时才覆盖文本。
        if (at !== null && (cur.at === null || at > cur.at)) {
          cur.text = previewText(r)
          cur.at = at
        }
      }
    }
    return m
  }, [sumQ.data])

  const current = visibleConversations.find((c) => c.conversation_id === convId) ?? null
  // 会话被换账号/过滤掉时不要留一个指向旧会话的选中态。
  const selectedId = current ? (current.conversation_id ?? '') : ''
  const selfUid = parseConvId(selectedId || convId).self
    || accounts.find((x) => x.account_id === effAccount)?.uid
    || ''

  const simpleConversations = useMemo(() => {
    const sorted = visibleConversations
      .map((c, index) => ({
        c,
        index,
        pinned: c.pinned ? 1 : 0,
        active: simpleLastActive(c),
      }))
      .sort((a, b) => b.pinned - a.pinned || b.active - a.active || a.index - b.index)
      .map((x) => x.c)
    const q = search.trim().toLowerCase()
    if (!q) return sorted
    return sorted.filter((c) => convTitle(c, selfUid).toLowerCase().includes(q))
  }, [visibleConversations, search, selfUid])

  const doDeleteConv = () => {
    const c = delConv
    if (!c) return
    const cid = c.conversation_id ?? ''
    void removeConvs.run([cid]).then((r) => {
      if (!r) return
      setDelConv(null)
      if (cid && cid === convId) setConvId('')
      convQ.reload()
      sumQ.reload()
      setSyncTick((n) => n + 1)
    })
  }

  const doCleanInvalid = () => {
    const ids = invalidConversations
      .map((c) => c.conversation_id ?? '')
      .filter(Boolean)
    if (!ids.length) {
      setCleanOpen(false)
      return
    }
    void removeConvs.run(ids).then((r) => {
      if (!r) return
      setCleanOpen(false)
      convQ.reload()
      sumQ.reload()
      setSyncTick((n) => n + 1)
    })
  }

  // 按会话从服务端拉完整历史（全局 sync 只拉最近若干页）。
  const syncConv = useAction(async () => {
    if (!selectedId) return
    const r = await api.post<{
      ok?: boolean
      code?: string
      hint?: string
      error?: string
      fetched?: number
      persisted?: number
      pages?: number
      has_more?: boolean
      source?: string
    }>('/api/im/sync_conversation', {
      account_id: effAccount,
      conversation_id: selectedId,
      limit: 200,
      max_pages: 20,
      persist: true,
    }, undefined, 180000)
    setSyncTick((n) => n + 1)
    convQ.reload()
    sumQ.reload()
    return r
  })

  const cur = accounts.find((a) => a.account_id === effAccount)
  const msgTotal = cur?.messages ?? sumQ.data?.total ?? 0
  const convTotal = convQ.data?.total ?? cur?.conversations ?? 0

  function onSync() {
    sync.clear()
    void sync.run().then((r) => {
      if (!r) return
      // 同步落库后, 会话 / 摘要 / 当前会话的消息都要重新拉。
      // 昵称由后端在 sync 里自动补全（每轮 15 条），这里刷新即可看到。
      convQ.reload()
      sumQ.reload()
      setSyncTick((n) => n + 1)
    })
  }

  const missingNick = visibleConversations.filter(
    (c) => !c.nickname && (c.peer_sec_uid || '').trim(),
  ).length

  // 首次进入发现昵称/头像为空时，自动补一轮（最多 100 条，约 0.4s/条）。
  // 重新扫码会生成新的 account_id，旧的 profile 缓存不会自动跟过来。
  // 用时间戳节流而不是 Set：第一次请求可能因为账号刚切换/风控失败，失败后
  // 60 秒还能自动重试，不会把账号永久标记成“已尝试”。
  const autoResolveAt = useRef<{ account: string; at: number }>({ account: '', at: 0 })
  const forceResolved = useRef<Set<string>>(new Set())
  useEffect(() => {
    if (!convQ.data || !effAccount) return
    const hasRealChats = visibleConversations.some((c) => (c.msg_count ?? 0) > 0)
    if (missingNick <= 0 && (!hasRealChats || forceResolved.current.has(effAccount))) return
    const now = Date.now()
    if (autoResolveAt.current.account === effAccount &&
        now - autoResolveAt.current.at < 60000) return
    autoResolveAt.current = { account: effAccount, at: now }
    const force = !forceResolved.current.has(effAccount)
    void resolvePeers.run(force).then((r) => {
      if (r?.resolved) {
        if (force) forceResolved.current.add(effAccount)
        convQ.reload()
        sumQ.reload()
      }
    })
  }, [convQ.data, effAccount, missingNick])

  function onResolvePeers() {
    resolvePeers.clear()
    void resolvePeers.run(true).then((r) => {
      if (r?.resolved) {
        forceResolved.current.add(effAccount)
        convQ.reload()
        sumQ.reload()
      }
    })
  }
  // 把输入框嵌进翻译句子的 {n} 位置，中英文都不用拆成硬编码片段。
  const inactiveParts = t('im.conv.inactiveDays', { n: '\u0000' }).split('\u0000')

  const gateTitleDetail = gatesQ.data
    ? gatesQ.data.real_dm_send_enabled
      ? `模式: ${String(gatesQ.data.gates?.['im.mode'] ?? '—')} · 协议外发: ${String(gatesQ.data.gates?.['im.allow_protocol_send'] ?? false)} · 自动回复: ${gatesQ.data.auto_reply_enabled ? (gatesQ.data.auto_reply_real_send_enabled ? '已开且真发' : '已开但仅草稿') : '关闭'}`
      : `拦截原因：${(gatesQ.data.blocked_reasons ?? []).join('；') || '未放行'}`
    : ''

  const convReady = Boolean(effAccount) && visibleConversations.length > 0
  const sendGateReady = Boolean(gatesQ.data?.real_dm_send_enabled)
  const autoEnabled = Boolean(gatesQ.data?.auto_reply_enabled)
  const wsRunning = Boolean(wsQ.data?.running)

  const handleStepChange = (next: ImStepId) => {
    setStep(next)
    if (next === 'send' || next === 'auto' || next === 'live') {
      gatesQ.reload()
    }
    if (next === 'live') {
      wsQ.reload()
      accountsQ.reload()
    }
  }

  const wizardSteps = useMemo<WizardStepDef<ImStepId>[]>(() => [
    {
      id: 'conv',
      title: '选择账号并同步会话',
      desc: effAccount
        ? `当前账号已同步 ${visibleConversations.length} 条有效会话，可在左侧选联系人浏览并回复`
        : '选择托管抖音账号并同步私信会话与联系人昵称',
      done: convReady,
      badge: visibleConversations.length > 0
        ? `${visibleConversations.length} 会话`
        : effAccount
          ? '待同步'
          : '待选号',
    },
    {
      id: 'send',
      title: '核验五道发信闸门与演练',
      desc: sendGateReady
        ? '五道发信闸门已全部放行，可安全执行预览演练或真实发信'
        : '核验五道安全闸门状态并执行零风险 dry-run 发信预览演练',
      done: sendGateReady,
      unlocked: convReady,
      lockReason: '请先在第 1 步选择托管账号并同步出至少 1 条会话后再核验发信闸门',
      badge: sendGateReady ? '已放行' : '演练拦截',
    },
    {
      id: 'auto',
      title: '配置 AI 自动回复',
      desc: autoEnabled
        ? (gatesQ.data?.auto_reply_real_send_enabled ? 'AI 自动回复已开启（真实发信）' : 'AI 自动回复已开启（演练/草稿）')
        : '可选配置人设、LLM 引擎、白名单与频控上限，自动回复新私信',
      done: Boolean(autoEnabled || gatesQ.data?.auto_reply_enabled),
      optional: true,
      unlocked: convReady && sendGateReady,
      lockReason: '请先完成前序会话同步与发信闸门核验，或切换顶部「🎛️ 自定义操作」直接配置',
      badge: autoEnabled
        ? (gatesQ.data?.auto_reply_real_send_enabled ? '真发开启' : '演练开启')
        : '可选',
    },
    {
      id: 'live',
      title: '开启实时收信与持续运营',
      desc: wsRunning
        ? `实时监听运行中（已收 ${wsQ.data?.frames ?? 0} 帧 / 入库 ${wsQ.data?.stored ?? 0} 条）`
        : '按需启停 Frontier WebSocket 实时收信，巡检会话健康并随时回到收件箱',
      done: wsRunning,
      optional: true,
      unlocked: convReady && sendGateReady,
      lockReason: '请先完成前序会话同步与发信闸门核验，或切换顶部「🎛️ 自定义操作」自由进入',
      badge: wsRunning ? (wsQ.data?.connected ? '实时在线' : '连接中') : '可选',
    },
  ], [
    effAccount,
    visibleConversations.length,
    convReady,
    sendGateReady,
    autoEnabled,
    gatesQ.data?.auto_reply_enabled,
    gatesQ.data?.auto_reply_real_send_enabled,
    wsRunning,
    wsQ.data?.frames,
    wsQ.data?.stored,
    wsQ.data?.connected,
  ])

  const workspace = (
    <div className="im-workspace">
      <StepWizardBar
        compact
        flowKey={IM_FLOW_KEY}
        title="私信收发与自动化 · 4 步向导"
        steps={wizardSteps}
        activeId={step}
        onChange={handleStepChange}
      />

      {/* 统一单行顶控栏：左侧实时指标与通道态；右侧闸门胶囊 + 双开关 + 参数 + 同步 */}
      <div className="im-control-bar">
        <div className="im-control-left">
          <div className="im-inline-stats">
            <span>
              账号 <strong>{accounts.length}</strong>
            </span>
            <span className="im-stat-sep">·</span>
            <span>
              会话 <strong>{fmtNum(convTotal)}</strong>
            </span>
            <span className="im-stat-sep">·</span>
            <span>
              消息 <strong>{fmtNum(msgTotal)}</strong>
            </span>
            <span className="im-stat-sep">·</span>
            <span>
              同步于 <strong>{conversations.length ? ago(conversations[0]?.synced_at ?? null) : '—'}</strong>
            </span>
            {wsRunning && (
              <>
                <span className="im-stat-sep">·</span>
                <Badge tone={wsQ.data?.connected ? 'ok' : 'warn'}>
                  📡 {wsQ.data?.connected ? '实时收信在线' : '实时收信连接中'}
                </Badge>
              </>
            )}
          </div>
        </div>

        <div className="im-control-right">
          {gatesQ.data && (
            <span
              className={`im-gate-pill ${gatesQ.data.real_dm_send_enabled ? 'is-open' : 'is-blocked'}`}
              title={showDetails ? gateTitleDetail : undefined}
            >
              {showDetails
                ? (gatesQ.data.real_dm_send_enabled ? '🟢 私信真发已放行' : '🛡️ 已拦截')
                : (gatesQ.data.real_dm_send_enabled ? '🟢 私信发送已开启' : '⏸ 私信发送已暂停')}
            </span>
          )}

          {gatesQ.data && (isAdmin ? (
            <div className="im-toggles">
              <Toggle
                checked={!!gatesQ.data.real_dm_send_enabled}
                disabled={toggleDmGate.busy}
                label={showDetails ? '私信真实发送' : '私信发送'}
                onChange={(next) => {
                  if (next) {
                    setConfirmRealDm(true)
                  } else {
                    void toggleDmGate.run(
                      {
                        'im.allow_protocol_send': false,
                        'im.kill_switch': true,
                        'im.auto_reply_dry_run': true,
                      },
                      false,
                      showDetails
                        ? '已立即关闭私信真实发送（已关闭协议外发授权并开启急停与演练保护）'
                        : '已暂停私信发送',
                    )
                  }
                }}
              />
              <Toggle
                checked={!!gatesQ.data.auto_reply_enabled}
                disabled={toggleDmGate.busy}
                label="AI 自动回复"
                onChange={(next) => {
                  if (next) {
                    setConfirmAutoReply(true)
                  } else {
                    void toggleDmGate.run(
                      { 'im.auto_reply_enabled': false },
                      false,
                      showDetails ? '已关闭私信 AI 自动回复' : '已关闭 AI 自动回复',
                    )
                  }
                }}
              />
            </div>
          ) : showDetails ? (
            <Badge tone={gatesQ.data.real_dm_send_enabled ? 'ok' : 'warn'}>
              {gatesQ.data.real_dm_send_enabled ? '真发已开启' : '真发已锁定'}
            </Badge>
          ) : null)}

          {showDetails && (
            <PageSettings prefixes={['im.']} buttonLabel="⚙️ 私信参数" title="私信与自动回复参数设置" />
          )}

          <Button size="sm" kind="primary" busy={sync.busy} disabled={!effAccount} onClick={onSync}>
            🔄 {showDetails ? t('im.btn.sync') : '刷新消息'}
          </Button>
        </div>
      </div>

      {step === 'conv' && (
        <div className="wiz-panel-stage">
          <StepStageBanner
            stepNumber={1}
            title="选择账号并同步会话"
            subtitle={
              effAccount
                ? `当前已选账号「${currentAcct?.label || effAccount}」，同步会话并选中任意联系人即可浏览完整私信记录与回复`
                : '请先在左侧选择或前往账号管理绑定至少 1 个托管抖音号'
            }
            actions={
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                {!effAccount && (
                  <Button
                    size="sm"
                    kind="primary"
                    onClick={() => { window.location.hash = '#/user/accounts' }}
                  >
                    前往绑定抖音账号 →
                  </Button>
                )}
                {missingNick > 0 && (
                  <Button size="sm" kind="ghost" busy={resolvePeers.busy} onClick={onResolvePeers}>
                    补全昵称 ({missingNick})
                  </Button>
                )}
              </div>
            }
          />
          <div className="im-layout">
          <div className="im-left">
            <Card
              className="im-panel-card"
              bodyClass="im-conv-body"
              title={showDetails ? t('im.card.conv') : '联系人'}
              subtitle={
                showDetails
                  ? (usingCache ? t('im.conv.cached') : t('im.card.convSub', { n: visibleConversations.length }))
                  : undefined
              }
              actions={
                <Button
                  size="sm"
                  kind="ghost"
                  busy={convQ.loading}
                  onClick={() => {
                    accountsQ.reload()
                    convQ.reload()
                    sumQ.reload()
                    gatesQ.reload()
                  }}
                >
                  {t('im.btn.refresh')}
                </Button>
              }
            >
              {showDetails ? (
                <>
                  {/* 顶部紧凑账号切换器 + 补全昵称（合并原冗余账号卡片） */}
                  <div className="im-sidebar-acct">
                    {accountsQ.error && (
                      <ErrorBox error={accountsQ.error} onRetry={accountsQ.reload} />
                    )}
                    <div className="im-sidebar-acct-row">
                      <Select
                        value={accountId}
                        onChange={pickAccount}
                        options={[
                          { value: '', label: t('im.acct.auto') },
                          ...accounts.map((a) => ({
                            value: a.account_id,
                            label: t('im.acct.option', {
                              name: a.label || a.account_id,
                              conv: a.conversations ?? 0,
                              msg: a.messages ?? 0,
                            }),
                          })),
                        ]}
                      />
                      {missingNick > 0 && (
                        <Button
                          size="sm"
                          kind="ghost"
                          busy={resolvePeers.busy}
                          title={t('im.badge.missingNick', { n: missingNick })}
                          onClick={onResolvePeers}
                        >
                          补全昵称 ({missingNick})
                        </Button>
                      )}
                    </div>

                    {resolvePeers.error && (
                      <ErrorBox error={resolvePeers.error} onRetry={resolvePeers.clear} />
                    )}
                    {sync.error && <ErrorBox error={sync.error} onRetry={sync.clear} />}
                    {sync.result && (sync.result.ok === false ? (
                      <div className="im-sync-note is-warn">
                        <span>{sync.result.hint || sync.result.error || t('im.sync.sessionInvalid')}</span>
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => { window.location.hash = '#/user/accounts' }}
                        >
                          {t('im.btn.goLogin')}
                        </Button>
                      </div>
                    ) : (
                      <div className="im-sync-note">
                        <span>
                          {t('im.sync.result', {
                            conv: sync.result.conversations ?? 0,
                            convp: sync.result.conversations_persisted ?? 0,
                            msg: sync.result.messages ?? 0,
                            msgp: sync.result.messages_persisted ?? 0,
                          })}
                          {typeof sync.result.nicknames_resolved === 'number' &&
                          sync.result.nicknames_resolved > 0
                            ? t('im.sync.nickAdd', { n: sync.result.nicknames_resolved })
                            : ''}
                          {typeof sync.result.nicknames_remaining === 'number' &&
                          sync.result.nicknames_remaining > 0
                            ? t('im.sync.nickLeft', { n: sync.result.nicknames_remaining })
                            : ''}
                        </span>
                      </div>
                    ))}
                  </div>

                  <div className="conv-filters">
                    <div className="conv-filter">
                      <label
                        className="conv-filter-label"
                        aria-label={t('im.conv.inactiveDays', { n: inactiveDays })}
                      >
                        {inactiveParts[0]}
                        <input
                          type="number"
                          min={0}
                          max={3650}
                          step={1}
                          inputMode="numeric"
                          value={inactiveDays}
                          onChange={(event) => {
                            const raw = event.target.value
                            if (raw === '') {
                              setInactiveDays(0)
                              return
                            }
                            const n = Number(raw)
                            if (Number.isFinite(n)) setInactiveDays(clampInactiveDays(n))
                          }}
                        />
                        {inactiveParts[1] ?? ''}
                      </label>
                      <span className="muted conv-hidden-count">
                        {t('im.conv.hiddenCount', { n: convQ.data?.hidden_count ?? 0 })}
                      </span>
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() => setInactiveDays(0)}
                      >
                        {t('im.btn.showAll')}
                      </Button>
                    </div>
                    <div className="conv-filter">
                      <label className="conv-filter-label">
                        <input
                          type="checkbox"
                          checked={hideInvalid}
                          onChange={(e) => setHideInvalid(e.target.checked)}
                        />
                        {t('im.conv.hideInvalid', { n: invalidConversations.length })}
                      </label>
                      <label className="conv-filter-label">
                        <input
                          type="checkbox"
                          checked={hidePinnedOld}
                          onChange={(e) => setHidePinnedOld(e.target.checked)}
                        />
                        {t('im.conv.hidePinnedOld')}
                      </label>
                      {invalidConversations.length > 0 && (
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => setCleanOpen(true)}
                        >
                          {t('im.btn.cleanInvalid')}
                        </Button>
                      )}
                    </div>
                  </div>

                  {pin.error && (
                    <div className="conv-pin-err" role="alert">
                      {t('im.conv.pinFail')} · {pin.error.message}
                    </div>
                  )}

                  <div className="im-conv-list-wrap">
                    <ConversationList
                      conversations={visibleConversations}
                      selectedId={selectedId}
                      onSelect={(c) => setConvId(c.conversation_id ?? '')}
                      summaries={summaries}
                      search={search}
                      onSearch={setSearch}
                      loading={convQ.loading}
                      error={convQ.error}
                      onRetry={convQ.reload}
                      onTogglePin={onTogglePin}
                      onDelete={(c) => setDelConv(c)}
                    />
                  </div>
                </>
              ) : (
                <>
                  {accounts.length > 1 && (
                    <div className="im-sidebar-acct-row" style={{ marginBottom: 2 }}>
                      <Select
                        value={accountId}
                        onChange={pickAccount}
                        options={accounts.map((a) => ({
                          value: a.account_id,
                          label: a.label || a.account_id,
                        }))}
                      />
                    </div>
                  )}
                  {sync.result?.ok === false && (
                    <div className="im-sync-note is-warn">
                      <span>当前抖音登录已失效，请重新扫码绑定</span>
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() => { window.location.hash = '#/user/accounts' }}
                      >
                        去登录
                      </Button>
                    </div>
                  )}
                  <div style={{ padding: '0 0 6px' }}>
                    <Input
                      value={search}
                      onChange={setSearch}
                      placeholder="搜索联系人昵称..."
                    />
                  </div>
                  <div className="im-conv-list-wrap">
                    <Async
                      loading={convQ.loading && visibleConversations.length === 0}
                      error={visibleConversations.length > 0 ? null : convQ.error}
                      data={visibleConversations}
                      onRetry={convQ.reload}
                      empty={visibleConversations.length === 0}
                      emptyLabel="暂无联系人消息"
                    >
                      {() => (
                        <div className="scroll">
                          {simpleConversations.length === 0 ? (
                            <Empty label="没有找到匹配的联系人" hint="试试换个昵称关键词" />
                          ) : (
                            simpleConversations.map((c) => {
                              const cid = c.conversation_id ?? ''
                              const sel = !!cid && cid === selectedId
                              const sum = summaries[cid]
                              const unreadNum = Number(c.unread_count ?? 0)
                              const hasUnread = Number.isFinite(unreadNum) && unreadNum > 0
                              const name = convTitle(c, selfUid)
                              return (
                                <div
                                  key={cid || `${c.peer_uid ?? ''}-${c.synced_at ?? 0}`}
                                  onClick={() => setConvId(cid)}
                                  className={`conv-row${c.pinned ? ' pinned' : ''}${sel ? ' selected' : ''}`}
                                >
                                  <Avatar url={simpleAvatarUrl(c)} name={name} size={36} />
                                  <div style={{ minWidth: 0, flex: 1 }}>
                                    <div className="conv-topline">
                                      <div className="conv-name">
                                        <span className="clamp-1 conv-title">{name}</span>
                                      </div>
                                      <span className="muted conv-time">
                                        {ago(c.last_active_at ?? c.update_time ?? c.create_time ?? c.synced_at ?? null)}
                                      </span>
                                    </div>
                                    <div className="muted clamp-1 conv-summary">
                                      {cleanSimplePreview(sum?.text)}
                                    </div>
                                  </div>
                                  {hasUnread && (
                                    <span
                                      aria-label={`${unreadNum} 条未读`}
                                      style={{
                                        minWidth: 18,
                                        height: 18,
                                        padding: '0 5px',
                                        borderRadius: 999,
                                        background: '#ef4444',
                                        color: '#fff',
                                        fontSize: 11,
                                        fontWeight: 700,
                                        display: 'inline-flex',
                                        alignItems: 'center',
                                        justifyContent: 'center',
                                        flexShrink: 0,
                                      }}
                                    >
                                      {unreadNum > 99 ? '99+' : unreadNum}
                                    </span>
                                  )}
                                </div>
                              )
                            })
                          )}
                        </div>
                      )}
                    </Async>
                  </div>
                </>
              )}
            </Card>
          </div>

          <div className="im-right">
            <Card
              className="im-panel-card"
              bodyClass="im-msg-body"
              title={
                showDetails
                  ? (current ? t('im.card.msgTitled', { title: convTitle(current) }) : t('im.card.msg'))
                  : (current ? convTitle(current, selfUid) : '私信对话')
              }
              subtitle={
                showDetails
                  ? (selectedId ? (
                      <>
                        <span className="mono">{selectedId}</span>
                        {selfUid ? ` · self_uid ${selfUid}` : ''}
                      </>
                    ) : (
                      t('im.hint.selectConv')
                    ))
                  : undefined
              }
              actions={
                showDetails ? (
                  <>
                    <Button
                      size="sm"
                      kind={wsQ.data?.running ? 'ghost' : 'primary'}
                      busy={wsToggle.busy}
                      disabled={!effAccount}
                      title="默认按需手动开启，避免与本机 Chrome/抖音客户端互踢掉线；使用官方浏览器发信前会自动避让"
                      onClick={() => void wsToggle.run()}
                    >
                      {wsQ.data?.running
                        ? t('im.btn.wsStop')
                        : t('im.btn.wsStart')}
                    </Button>
                    {wsQ.data?.running ? (
                      <Badge tone={wsQ.data.connected ? 'ok' : 'warn'}>
                        {t('im.ws.status', {
                          frames: wsQ.data.frames ?? 0,
                          stored: wsQ.data.stored ?? 0,
                        })}
                      </Badge>
                    ) : null}
                    <Button
                      size="sm"
                      kind="ghost"
                      busy={syncConv.busy}
                      disabled={!selectedId}
                      onClick={() => void syncConv.run()}
                    >
                      {t('im.btn.syncConv')}
                    </Button>
                    <Button
                      size="sm"
                      kind="ghost"
                      busy={!!historyProgress}
                      onClick={() => {
                        try {
                          localStorage.setItem(
                            `im.fullHistory.${effAccount}`, String(Date.now()))
                        } catch {
                          // ignore
                        }
                        historyTried.current = effAccount
                        void runFullHistory()
                      }}
                    >
                      {t('im.btn.fullHistory')}
                    </Button>
                    {historyProgress && (
                      <Badge tone="info">
                        {t('im.history.progress', {
                          done: historyProgress.done,
                          total: historyProgress.total,
                        })}
                      </Badge>
                    )}
                    <Button size="sm" kind="ghost" onClick={() => setSyncTick((n) => n + 1)}>
                      {t('im.btn.refreshMsg')}
                    </Button>
                  </>
                ) : selectedId ? (
                  <Button size="sm" kind="ghost" onClick={() => setSyncTick((n) => n + 1)}>
                    🔄 刷新
                  </Button>
                ) : undefined
              }
            >
              {sessionHealth?.tripped && (
                <div className="im-sync-note is-warn">
                  <span>
                    {showDetails
                      ? `⚠ ${sessionHealth.reason || '当前抖音账号登录态已失效，已自动熔断暂停后台轮询，请重新扫码绑定'}`
                      : '⚠ 当前抖音登录已失效，请重新扫码绑定'}
                  </span>
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => { window.location.hash = '#/user/accounts' }}
                  >
                    前往重新绑定
                  </Button>
                </div>
              )}
              {showDetails && syncConv.error && (
                <ErrorBox error={syncConv.error} onRetry={syncConv.clear} />
              )}
              {showDetails && syncConv.result && (syncConv.result.ok === false ? (
                <div className="im-sync-note is-warn">
                  <span>
                    {syncConv.result.hint || syncConv.result.error || t('im.sync.sessionInvalid')}
                  </span>
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => { window.location.hash = '#/user/accounts' }}
                  >
                    {t('im.btn.goLogin')}
                  </Button>
                </div>
              ) : (
                <div className="im-sync-note">
                  <span>
                    {t('im.syncConv.result', {
                      n: syncConv.result.fetched ?? 0,
                      p: syncConv.result.persisted ?? 0,
                      src: syncConv.result.source ?? 'conversation',
                    })}
                  </span>
                </div>
              ))}
              <div className="im-thread">
                <MessageThread
                  accountId={effAccount}
                  conversationId={selectedId}
                  selfUid={selfUid}
                  peerName={current ? convTitle(current, selfUid) : ''}
                  peerAvatar={current?.avatar ?? ''}
                  peerSecUid={current?.peer_sec_uid ?? ''}
                  refreshTick={syncTick}
                  realDmEnabled={gatesQ.data?.real_dm_send_enabled}
                  blockedReasons={gatesQ.data?.blocked_reasons}
                  transportLabel={gatesQ.data?.transport_status?.active_label}
                />
              </div>
            </Card>
          </div>
          </div>

          <StepWizardFooter
            flowKey={IM_FLOW_KEY}
            steps={wizardSteps}
            activeId={step}
            onChange={handleStepChange}
            pendingHint={
              !effAccount
                ? '请先选择或绑定至少 1 个托管抖音账号'
                : '请点击右上角「🔄 同步会话」拉取联系人列表后再进入第 2 步'
            }
            readyHint={`已同步 ${visibleConversations.length} 条有效会话，可前往第 2 步核验五道发信闸门并做演练`}
          />
        </div>
      )}

      {step === 'send' && (
        <div className="wiz-panel-stage">
          <StepStageBanner
            stepNumber={2}
            title="核验五道发信闸门与演练"
            subtitle="查看后端五道发信安全闸门状态并执行零风险 dry-run 预览演练；全部闸门就绪后即可放行真实发信"
            actions={
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind="ghost" onClick={() => gatesQ.reload()}>
                  🔄 刷新闸门状态
                </Button>
                <Button size="sm" kind="ghost" onClick={() => handleStepChange('conv')}>
                  💬 返回选会话
                </Button>
              </div>
            }
          />

          {!convReady && (
            <div className="im-sync-note is-warn">
              <span>
                ⚠️ {flowMode === 'custom' ? '自定义模式前置提醒：' : ''}当前尚未选定托管账号或会话列表为空，建议先返回第 1 步选择账号并同步会话（选中联系人后演练预览将自动带入目标会话）。
              </span>
              <Button size="sm" kind="primary" onClick={() => handleStepChange('conv')}>
                ← 前往第 1 步同步会话
              </Button>
            </div>
          )}

          <SendGatePanel
            accountId={effAccount}
            conversation={current}
            onGatesChanged={gatesQ.reload}
          />

          <StepWizardFooter
            flowKey={IM_FLOW_KEY}
            steps={wizardSteps}
            activeId={step}
            onChange={handleStepChange}
            pendingHint="请核验五道发信闸门并确认放行（或切换顶部「🎛️ 自定义操作」先配置 AI 自动回复与实时收信）"
            readyHint="五道发信闸门已全部放行，可前往第 3 步配置 AI 自动回复或第 4 步开启实时收信"
          />
        </div>
      )}

      {step === 'auto' && (
        <div className="wiz-panel-stage">
          <StepStageBanner
            stepNumber={3}
            title="配置 AI 自动回复（可选）"
            subtitle="自定义回复人设、LLM 引擎、白名单/全量模式与频控上限；建议先运行演练决策预览再正式开启"
            actions={
              <Button size="sm" kind="ghost" onClick={() => gatesQ.reload()}>
                🔄 同步自动回复状态
              </Button>
            }
          />

          {(!convReady || !sendGateReady) && (
            <div className="im-sync-note is-warn">
              <span>
                ⚠️ {flowMode === 'custom' ? '自定义模式前置提醒：' : ''}
                {!convReady
                  ? '尚未选择托管账号并同步会话，配置完成后需有已同步账号才可处理新私信。'
                  : '当前私信真实发送闸门仍处于拦截态：AI 自动回复可正常生成演练草稿，但真实外发需先在第 2 步放行五道闸门。'}
              </span>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {!convReady && (
                  <Button size="sm" kind="primary" onClick={() => handleStepChange('conv')}>
                    ← 前往第 1 步同步会话
                  </Button>
                )}
                {!sendGateReady && (
                  <Button size="sm" kind="ghost" onClick={() => handleStepChange('send')}>
                    前往第 2 步核验闸门
                  </Button>
                )}
              </div>
            </div>
          )}

          <AutoReplyPanel accountId={effAccount} />

          <StepWizardFooter
            flowKey={IM_FLOW_KEY}
            steps={wizardSteps}
            activeId={step}
            onChange={handleStepChange}
            pendingHint="本步为可选步骤：可按需开启并配置 AI 自动回复，或直接前往第 4 步开启实时收信"
            readyHint="AI 自动回复已启用，可前往第 4 步开启实时收信并持续运营"
          />
        </div>
      )}

      {step === 'live' && (
        <div className="wiz-panel-stage">
          <StepStageBanner
            stepNumber={4}
            title="开启实时收信与持续运营（可选）"
            subtitle="按需手动启停 Frontier WebSocket 实时通道、巡检账号会话熔断状态，并一键返回私信收件箱处理会话"
            actions={
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <Button
                  size="sm"
                  kind={wsRunning ? 'ghost' : 'primary'}
                  busy={wsToggle.busy}
                  disabled={!effAccount}
                  title="默认按需手动开启，避免与本机 Chrome/抖音客户端互踢掉线；使用官方浏览器发信前会自动避让"
                  onClick={() => void wsToggle.run()}
                >
                  {wsRunning ? t('im.btn.wsStop') : t('im.btn.wsStart')}
                </Button>
                <Button size="sm" kind="ghost" onClick={() => handleStepChange('conv')}>
                  💬 返回收件箱
                </Button>
              </div>
            }
          />

          {(!convReady || !sendGateReady) && (
            <div className="im-sync-note is-warn">
              <span>
                ⚠️ {flowMode === 'custom' ? '自定义模式前置提醒：' : ''}
                {!convReady
                  ? '当前未选定托管账号或尚未同步会话，开启实时收信前请先确认第 1 步账号就绪。'
                  : '五道发信闸门暂未全部放行（仅影响真实外发，实时收信监听与消息入库仍可独立运行）。'}
              </span>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {!convReady && (
                  <Button size="sm" kind="primary" onClick={() => handleStepChange('conv')}>
                    ← 前往第 1 步同步会话
                  </Button>
                )}
                {!sendGateReady && (
                  <Button size="sm" kind="ghost" onClick={() => handleStepChange('send')}>
                    前往第 2 步核验闸门
                  </Button>
                )}
              </div>
            </div>
          )}

          <Stack gap={14}>
            <Card
              title="📡 实时 WebSocket 收信通道（Frontier IM）"
              subtitle="默认按需手动启停，避免与本机 Chrome / 抖音客户端互踢掉线；实时推送消息将自动入库并触发界面更新"
              actions={
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Button size="sm" kind="ghost" busy={wsQ.loading} onClick={() => wsQ.reload()}>
                    刷新通道状态
                  </Button>
                  <Button
                    size="sm"
                    kind={wsRunning ? 'danger' : 'primary'}
                    busy={wsToggle.busy}
                    disabled={!effAccount}
                    onClick={() => void wsToggle.run()}
                  >
                    {wsRunning ? t('im.btn.wsStop') : t('im.btn.wsStart')}
                  </Button>
                </div>
              }
            >
              <Stack gap={12}>
                <StatRow>
                  <StatTile
                    label="实时监听状态"
                    value={wsRunning ? (wsQ.data?.connected ? '🟢 已连接' : '🟡 连接中') : '⚪ 未开启'}
                  />
                  <StatTile label="累计接收帧" value={fmtNum(wsQ.data?.frames ?? 0)} />
                  <StatTile label="实时入库消息" value={fmtNum(wsQ.data?.stored ?? 0)} />
                  <StatTile label="当前托管账号" value={currentAcct?.label || effAccount || '未选择'} />
                </StatRow>

                {wsQ.data?.last_error && (
                  <div className="im-sync-note is-warn">
                    <span>最近通道异常：{wsQ.data.last_error}</span>
                  </div>
                )}

                {showDetails && wsQ.data?.url && (
                  <div className="muted" style={{ fontSize: 12, wordBreak: 'break-all' }}>
                    实时端点：<span className="mono">{wsQ.data.url}</span>
                  </div>
                )}
              </Stack>
            </Card>

            <Card
              title="🩺 账号会话健康与运营就绪总览"
              subtitle="实时监控登录态熔断保护、五道发信闸门与 AI 自动回复运行状态"
              actions={
                <Button
                  size="sm"
                  kind="ghost"
                  busy={accountsQ.loading}
                  onClick={() => {
                    accountsQ.reload()
                    gatesQ.reload()
                    wsQ.reload()
                  }}
                >
                  🔄 刷新体检
                </Button>
              }
            >
              <Stack gap={10}>
                {sessionHealth?.tripped ? (
                  <div className="im-sync-note is-warn">
                    <span>
                      ⚠ {sessionHealth.reason || '当前抖音账号登录态已失效，已自动熔断暂停后台轮询，请重新扫码绑定'}
                    </span>
                    <Button
                      size="sm"
                      kind="primary"
                      onClick={() => { window.location.hash = '#/user/accounts' }}
                    >
                      前往重新扫码绑定
                    </Button>
                  </div>
                ) : (
                  <div className="im-sync-note">
                    <span>
                      🟢 当前账号登录会话健康正常（未触发熔断保护） · 会话 {fmtNum(convTotal)} 条 · 消息 {fmtNum(msgTotal)} 条 · 最近同步 {conversations.length ? ago(conversations[0]?.synced_at ?? null) : '—'}
                    </span>
                  </div>
                )}

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                    <div>
                      <div style={{ fontSize: 13, fontWeight: 600 }}>🛡️ 五道发信闸门</div>
                      <div className="muted" style={{ fontSize: 12 }}>
                        {sendGateReady ? '已全部放行，可真实发信' : '当前拦截/演练保护中'}
                      </div>
                    </div>
                    <Button size="sm" kind="ghost" onClick={() => handleStepChange('send')}>
                      核验
                    </Button>
                  </div>

                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                    <div>
                      <div style={{ fontSize: 13, fontWeight: 600 }}>🤖 AI 自动回复</div>
                      <div className="muted" style={{ fontSize: 12 }}>
                        {autoEnabled
                          ? (gatesQ.data?.auto_reply_real_send_enabled ? '已开启（真发模式）' : '已开启（演练草稿模式）')
                          : '当前未开启'}
                      </div>
                    </div>
                    <Button size="sm" kind="ghost" onClick={() => handleStepChange('auto')}>
                      配置
                    </Button>
                  </div>
                </div>
              </Stack>
            </Card>

            <Card
              title="💬 返回私信收件箱与活跃会话线程"
              subtitle={
                current
                  ? `当前已选会话：${convTitle(current, selfUid)}，点击右侧按钮立即切回聊天线程`
                  : '可点击下方最近联系人直接跳回第 1 步打开对应聊天线程'
              }
              actions={
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Button size="sm" kind="ghost" busy={sync.busy} disabled={!effAccount} onClick={onSync}>
                    🔄 立即同步最新消息
                  </Button>
                  <Button size="sm" kind="primary" onClick={() => handleStepChange('conv')}>
                    💬 打开私信收件箱 →
                  </Button>
                </div>
              }
            >
              {visibleConversations.length === 0 ? (
                <Empty label="暂无活跃会话" hint="返回第 1 步同步会话后，即可在此快速定位最近联系人。" />
              ) : (
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {visibleConversations.slice(0, 6).map((c) => {
                    const cid = c.conversation_id ?? ''
                    const name = convTitle(c, selfUid)
                    return (
                      <Button
                        key={cid || `${c.peer_uid ?? ''}-${c.synced_at ?? 0}`}
                        size="sm"
                        kind={cid && cid === selectedId ? 'primary' : 'ghost'}
                        onClick={() => {
                          if (cid) setConvId(cid)
                          handleStepChange('conv')
                        }}
                      >
                        💬 {name}
                      </Button>
                    )
                  })}
                </div>
              )}
            </Card>
          </Stack>

          <StepWizardFooter
            flowKey={IM_FLOW_KEY}
            steps={wizardSteps}
            activeId={step}
            onChange={handleStepChange}
            pendingHint="本步为可选运营步骤：按需开启实时收信后，可随时返回私信收件箱持续回复联系人"
            readyHint="实时收信通道已运行，点击右侧按钮返回私信收件箱查看实时消息与会话线程"
            finishAction={
              <Button size="sm" kind="primary" onClick={() => handleStepChange('conv')}>
                💬 返回私信收件箱 →
              </Button>
            }
          />
        </div>
      )}
    </div>
  )

  return (
    <>
      {embedded ? (
        workspace
      ) : (
        <Page
          title={t('im.title')}
          desc={showDetails ? t('im.desc') : '查看并回复抖音私信，支持开启 AI 自动回复'}
          fullWidth
        >
          {workspace}
        </Page>
      )}

      <Confirm
        open={confirmRealDm}
        danger
        title={showDetails ? '确认开启「私信真实发送」？' : '确认开启私信发送？'}
        confirmLabel={showDetails ? '确认开启真实发私信' : '确认开启'}
        busy={toggleDmGate.busy}
        onCancel={() => setConfirmRealDm(false)}
        onConfirm={() => {
          setConfirmRealDm(false)
          void toggleDmGate.run(
            {
              'security.allow_write': true,
              'im.kill_switch': false,
              'im.auto_reply_dry_run': false,
              'im.require_human_confirm': false,
              'im.allow_protocol_send': true,
              ...(gatesQ.data?.gates?.['im.mode'] === 'draft' ? { 'im.mode': 'auto_full' } : {}),
            },
            true,
            showDetails
              ? '已开启私信真实发送（已同步放行全部五道闸门并授权协议外发）'
              : '已开启私信发送',
          )
        }}
        body={
          showDetails ? (
            <div>
              <p style={{ margin: '0 0 8px' }}>
                开启后将原子更新以下五道后端发送闸门并切出草稿模式：
              </p>
              <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.7 }}>
                <li><code>security.allow_write=true</code>（打开写操作总闸）</li>
                <li><code>im.kill_switch=false</code>（解除私信急停）</li>
                <li><code>im.auto_reply_dry_run=false</code>（关闭自动回复演练保护）</li>
                <li><code>im.require_human_confirm=false</code>（允许会话内直接发送）</li>
                <li><code>im.allow_protocol_send=true</code>（显式授权纯协议发信）</li>
                <li><code>im.mode='auto_full'</code>（若当前为 <code>draft</code> 模式则自动切出）</li>
              </ul>
              <div className="im-confirm-risk">
                ⚠️ 风险提示：抖音 Web 纯协议发信在部分账号或会话上可能触发风控 KICK 掉线，建议先小量测试。随时关闭此开关即可立即恢复后端硬拦截。
              </div>
            </div>
          ) : (
            <p style={{ margin: 0 }}>
              开启后，您可以在私信窗口中直接向联系人发送消息，随时可在顶部开关关闭。
            </p>
          )
        }
      />

      <Confirm
        open={confirmAutoReply}
        danger
        title={showDetails ? '确认开启「私信 AI 自动回复」？' : '确认开启 AI 自动回复？'}
        confirmLabel="确认开启自动回复"
        busy={toggleDmGate.busy}
        onCancel={() => setConfirmAutoReply(false)}
        onConfirm={() => {
          setConfirmAutoReply(false)
          void toggleDmGate.run(
            { 'im.auto_reply_enabled': true },
            true,
            showDetails ? '已开启私信 AI 自动回复' : '已开启 AI 自动回复',
          )
        }}
        body={
          showDetails ? (
            <div>
              <p style={{ margin: '0 0 8px' }}>
                开启 <code>im.auto_reply_enabled=true</code> 属于受保护设置，需要显式二次确认。
              </p>
              <p className="muted" style={{ margin: 0, fontSize: 12.5 }}>
                开启后系统将对新收到的私信自动生成 AI 回复；实际是否真实发出仍受「私信真实发送」五道闸门与 <code>im.auto_reply_dry_run</code> 共同约束。
              </p>
            </div>
          ) : (
            <p style={{ margin: 0 }}>
              开启后，系统将在收到新私信时自动生成智能回复，您可以随时在此关闭。
            </p>
          )
        }
      />

      <Confirm
        open={!!delConv}
        title={t('im.conv.deleteTitle')}
        danger
        busy={removeConvs.busy}
        confirmLabel={t('im.btn.delete')}
        onCancel={() => setDelConv(null)}
        onConfirm={doDeleteConv}
        body={t('im.conv.deleteBody', {
          name: delConv ? convTitle(delConv) : '',
        })}
      />
      <Confirm
        open={cleanOpen}
        title={t('im.conv.cleanTitle')}
        danger
        busy={removeConvs.busy}
        confirmLabel={t('im.btn.clean')}
        onCancel={() => setCleanOpen(false)}
        onConfirm={doCleanInvalid}
        body={t('im.conv.cleanBody', { n: invalidConversations.length })}
      />
    </>
  )
}
