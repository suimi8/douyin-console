import { useEffect, useMemo, useRef, useState } from 'react'
import { api, localizeApiError, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { readSessionDraft, writeSessionDraft } from '../lib/draftStore'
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
import { HelpTipPopover } from '../components/HelpTip'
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
  platform?: string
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
  if (name.includes('\u7528\u6237\u4e0d\u5b58\u5728')) return true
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
  if (!text) return t('opsEx.im.noMsg')
  if (/^\[message_type\s+\d+\]$/i.test(text.trim())) return t('opsEx.im.msgPlaceholder')
  return text
}

function platformPrefix(platform?: string): string {
  const p = String(platform || 'douyin').trim().toLowerCase()
  if (p === 'xiaohongshu' || p === 'xhs') return '📕'
  if (p === 'bilibili' || p === 'bili') return '📺'
  if (p === 'kuaishou' || p === 'ks') return '🎬'
  if (p === 'wechat_channels' || p === 'channels' || p === 'weixin') return '💬'
  if (p === 'weibo') return '🔥'
  return '🎵'
}

export default function IM(props?: { embedded?: boolean }) {
  const embedded = !!props?.embedded
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  const [lang] = useLang()
  const { isAdmin, showDetails } = useViewMode()
  const { user } = useAuth()
  const { activeAccountId: globalAccountId, setActive, allAccounts } = useAccount()
  const accountMetaById = useMemo(
    () => new Map(allAccounts.map((a) => [a.account_id, a])),
    [allAccounts],
  )
  const formatAccountOptionName = (a: ImAccountRow): string => {
    const meta = accountMetaById.get(a.account_id)
    const plat = a.platform || meta?.platform || 'douyin'
    const baseName = (meta?.profile?.nickname || a.label || meta?.label || a.account_id).trim()
    return `${platformPrefix(plat)} ${baseName}`
  }
  const imDraftKey = 'im.form'
  const initImDraft = useMemo(
    () => readSessionDraft<{ step?: ImStepId; convId?: string; search?: string }>(user?.id, imDraftKey, {}),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )
  const validImStep = (v?: string): ImStepId =>
    v === 'send' || v === 'auto' || v === 'live' ? v : 'conv'
  const [accountId, setAccountId] = useState(globalAccountId)
  const [flowMode] = useStepFlowMode(IM_FLOW_KEY)
  const [step, setStep] = useState<ImStepId>(validImStep(initImDraft.step))
  const [convId, setConvId] = useState(initImDraft.convId ?? '')
  const [search, setSearch] = useState(initImDraft.search ?? '')
  const draftOwnerRef = useRef<string | undefined>(user?.id)
  const skipDraftWriteRef = useRef(false)
  useEffect(() => {
    if (draftOwnerRef.current === user?.id) return
    draftOwnerRef.current = user?.id
    skipDraftWriteRef.current = true
    const next = readSessionDraft<{ step?: ImStepId; convId?: string; search?: string }>(user?.id, imDraftKey, {})
    setStep(validImStep(next.step))
    setConvId(next.convId ?? '')
    setSearch(next.search ?? '')
  }, [user?.id])
  useEffect(() => {
    if (skipDraftWriteRef.current) {
      skipDraftWriteRef.current = false
      return
    }
    writeSessionDraft(user?.id, imDraftKey, { step, convId, search })
  }, [user?.id, step, convId, search])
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
          .map((b) => [b.path || b.key, b.error || t('opsEx.im.updateFail')].filter(Boolean).join(': '))
          .join('；')
        throw new Error(detail || t('opsEx.im.settingUpdateFail'))
      }
      toast.success(msg, { title: t('opsEx.im.settingUpdatedTitle') })
      gatesQ.reload()
      return r
    } catch (e: unknown) {
      const errMsg = e instanceof Error ? e.message : String(e || t('opsEx.im.settingUpdateFail'))
      toast.error(errMsg, { title: t('opsEx.im.settingUpdateFail') })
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
      localizeApiError(sessionHealth.reason) || t('opsEx.im.sessionExpiredBody'),
      { title: t('opsEx.im.sessionCircuitTitle') },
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
      ? t('opsEx.im.gateDetailOpen', { mode: String(gatesQ.data.gates?.['im.mode'] ?? '—'), proto: String(gatesQ.data.gates?.['im.allow_protocol_send'] ?? false), auto: gatesQ.data.auto_reply_enabled ? (gatesQ.data.auto_reply_real_send_enabled ? t('opsEx.im.autoLive') : t('opsEx.im.autoDraft')) : t('opsEx.im.autoOff') })
      : t('opsEx.im.gateDetailBlocked', { reasons: (gatesQ.data.blocked_reasons ?? []).join('; ') || t('opsEx.im.notAllowed') })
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
      title: t('opsEx.im.s1Title'),
      desc: effAccount
        ? t('opsEx.im.s1DescSynced', { n: visibleConversations.length })
        : t('opsEx.im.s1DescEmpty'),
      done: convReady,
      badge: visibleConversations.length > 0
        ? t('opsEx.im.badgeConvs', { n: visibleConversations.length })
        : effAccount
          ? t('opsEx.im.badgeToSync')
          : t('opsEx.im.badgePickAcc'),
    },
    {
      id: 'send',
      title: t('opsEx.im.s2Title'),
      desc: sendGateReady ? t('opsEx.im.s2DescOpen') : t('opsEx.im.s2DescClosed'),
      done: sendGateReady,
      unlocked: convReady,
      lockReason: t('opsEx.im.s2Lock'),
      badge: sendGateReady ? t('opsEx.im.badgeGateOpen') : t('opsEx.im.badgeGateDry'),
    },
    {
      id: 'auto',
      title: t('opsEx.im.s3Title'),
      desc: autoEnabled
        ? (gatesQ.data?.auto_reply_real_send_enabled ? t('opsEx.im.s3DescLive') : t('opsEx.im.s3DescDry'))
        : t('opsEx.im.s3DescOff'),
      done: Boolean(autoEnabled || gatesQ.data?.auto_reply_enabled),
      optional: true,
      unlocked: convReady && sendGateReady,
      lockReason: t('opsEx.im.s3Lock'),
      badge: autoEnabled
        ? (gatesQ.data?.auto_reply_real_send_enabled ? t('opsEx.im.badgeAutoLive') : t('opsEx.im.badgeAutoDry'))
        : t('opsEx.im.badgeOptional'),
    },
    {
      id: 'live',
      title: t('opsEx.im.s4Title'),
      desc: wsRunning
        ? t('opsEx.im.s4DescRunning', { frames: wsQ.data?.frames ?? 0, stored: wsQ.data?.stored ?? 0 })
        : t('opsEx.im.s4DescIdle'),
      done: wsRunning,
      optional: true,
      unlocked: convReady && sendGateReady,
      lockReason: t('opsEx.im.s4Lock'),
      badge: wsRunning ? (wsQ.data?.connected ? t('opsEx.im.badgeWsLive') : t('opsEx.im.badgeWsConn')) : t('opsEx.im.badgeOptional'),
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
    lang,
  ])

  const workspace = (
    <div className="im-workspace" style={{ gap: 8 }}>
      <style>{`
        .im-workspace .im-layout {
          height: clamp(460px, calc(100vh - 300px), 780px);
          min-height: 460px;
        }
        @media (max-width: 1180px) {
          .im-workspace .im-layout {
            height: auto;
            min-height: 0;
          }
        }
        .im-conv-list-wrap.im-custom-search > div:first-child {
          display: none;
        }
        .im-conv-filter-row {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 4px 8px;
          flex-wrap: wrap;
        }
        .im-conv-checks {
          display: flex;
          align-items: center;
          gap: 4px 10px;
          flex-wrap: wrap;
        }
        .im-conv-checks .conv-filter-label {
          display: inline-flex;
          align-items: center;
          gap: 5px;
          line-height: 1.35;
          cursor: pointer;
        }
        .im-conv-checks input[type="checkbox"] {
          margin: 0;
          flex-shrink: 0;
        }
      `}</style>
      <StepWizardBar
        compact
        flowKey={IM_FLOW_KEY}
        title={t('opsEx.im.wizTitle')}
        steps={wizardSteps}
        activeId={step}
        onChange={handleStepChange}
      />

      {/* 统一单行顶控栏：左侧实时指标与通道态；右侧闸门胶囊 + 双开关 + 参数 + 同步 */}
      <div className="im-control-bar" style={{ padding: '6px 12px', gap: '6px 10px' }}>
        <div className="im-control-left">
          <div className="im-inline-stats">
            <span>
              {t('opsEx.im.kpiAccounts')} <strong>{accounts.length}</strong>
            </span>
            <span className="im-stat-sep">·</span>
            <span>
              {t('opsEx.im.kpiConvs')} <strong>{fmtNum(convTotal)}</strong>
            </span>
            <span className="im-stat-sep">·</span>
            <span>
              {t('opsEx.im.kpiMsgs')} <strong>{fmtNum(msgTotal)}</strong>
            </span>
            <span className="im-stat-sep">·</span>
            <span>
              {t('opsEx.im.kpiSynced')} <strong>{conversations.length ? ago(conversations[0]?.synced_at ?? null) : '—'}</strong>
            </span>
            {wsRunning && (
              <>
                <span className="im-stat-sep">·</span>
                <Badge tone={wsQ.data?.connected ? 'ok' : 'warn'}>
                  📡 {wsQ.data?.connected ? t('opsEx.im.wsOnline') : t('opsEx.im.wsConnecting')}
                </Badge>
              </>
            )}
          </div>
        </div>

        <div className="im-control-right">
          <HelpTipPopover
            size="sm"
            title={t('opsEx.im.helpTitle')}
            items={[t('opsEx.im.help1'), t('opsEx.im.help2'), t('opsEx.im.help3')]}
          />
          {gatesQ.data && (
            <span
              className={`im-gate-pill ${gatesQ.data.real_dm_send_enabled ? 'is-open' : 'is-blocked'}`}
              title={showDetails ? gateTitleDetail : undefined}
            >
              {showDetails
                ? (gatesQ.data.real_dm_send_enabled ? t('opsEx.im.pillProOpen') : t('opsEx.im.pillProBlocked'))
                : (gatesQ.data.real_dm_send_enabled ? t('opsEx.im.pillSimpleOpen') : t('opsEx.im.pillSimplePaused'))}
            </span>
          )}

          {gatesQ.data && (isAdmin ? (
            <div className="im-toggles">
              <Toggle
                checked={!!gatesQ.data.real_dm_send_enabled}
                disabled={toggleDmGate.busy}
                label={showDetails ? t('opsEx.im.tglDmPro') : t('opsEx.im.tglDmSimple')}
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
                        ? t('opsEx.im.tglDmProOff')
                        : t('opsEx.im.tglDmSimpleOff'),
                    )
                  }
                }}
              />
              <Toggle
                checked={!!gatesQ.data.auto_reply_enabled}
                disabled={toggleDmGate.busy}
                label={t('opsEx.im.tglAuto')}
                onChange={(next) => {
                  if (next) {
                    setConfirmAutoReply(true)
                  } else {
                    void toggleDmGate.run(
                      { 'im.auto_reply_enabled': false },
                      false,
                      showDetails ? t('opsEx.im.tglAutoProOff') : t('opsEx.im.tglAutoSimpleOff'),
                    )
                  }
                }}
              />
            </div>
          ) : showDetails ? (
            <Badge tone={gatesQ.data.real_dm_send_enabled ? 'ok' : 'warn'}>
              {gatesQ.data.real_dm_send_enabled ? t('opsEx.im.badgeLiveOpen') : t('opsEx.im.badgeLiveLocked')}
            </Badge>
          ) : null)}

          {showDetails && (
            <PageSettings prefixes={['im.']} buttonLabel={t('opsEx.im.paramsBtn')} title={t('opsEx.im.paramsTitle')} />
          )}

          <Button size="sm" kind="primary" busy={sync.busy} disabled={!effAccount} onClick={onSync}>
            {sync.busy ? t('opsEx.im.syncing') : t('opsEx.im.syncBtn')}
          </Button>
        </div>
      </div>

      {step === 'conv' && (
        <div className="wiz-panel-stage" style={{ gap: 8 }}>
          {!effAccount && (
            <div className="im-sync-note is-warn">
              <span>{t('opsEx.im.needAccountWarn')}</span>
              <Button
                size="sm"
                kind="primary"
                onClick={() => { window.location.hash = '#/user/accounts' }}
              >
                {t('opsEx.im.goBindAccount')}
              </Button>
            </div>
          )}
          <div className="im-layout">
          <div className="im-left">
            <Card
              className="im-panel-card"
              bodyClass="im-conv-body"
              title={showDetails ? t('im.card.conv') : t('opsEx.im.contacts')}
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
                              name: formatAccountOptionName(a),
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
                          {t('opsEx.im.fillNicks', { n: missingNick })}
                        </Button>
                      )}
                    </div>

                    {resolvePeers.error && (
                      <ErrorBox error={resolvePeers.error} onRetry={resolvePeers.clear} />
                    )}
                    {sync.error && <ErrorBox error={sync.error} onRetry={sync.clear} />}
                    {sync.result && (sync.result.ok === false ? (
                      <div className="im-sync-note is-warn">
                        <span>{localizeApiError(sync.result.hint || sync.result.error || t('im.sync.sessionInvalid'))}</span>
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

                  <div className="conv-filters" style={{ gap: 6 }}>
                    <div className="conv-filter im-conv-filter-row">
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
                      <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, marginLeft: 'auto' }}>
                        <span className="muted" style={{ fontSize: 11, whiteSpace: 'nowrap' }}>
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
                    </div>
                    <div className="conv-filter im-conv-checks">
                      <label className="conv-filter-label">
                        <input
                          type="checkbox"
                          checked={hideInvalid}
                          onChange={(e) => setHideInvalid(e.target.checked)}
                        />
                        <span>{t('im.conv.hideInvalid', { n: invalidConversations.length })}</span>
                      </label>
                      <label className="conv-filter-label">
                        <input
                          type="checkbox"
                          checked={hidePinnedOld}
                          onChange={(e) => setHidePinnedOld(e.target.checked)}
                        />
                        <span>{t('im.conv.hidePinnedOld')}</span>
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

                  <div style={{ flex: '0 0 auto' }}>
                    <Input
                      value={search}
                      onChange={setSearch}
                      placeholder={t('opsEx.im.searchPh')}
                    />
                  </div>

                  <div className="im-conv-list-wrap im-custom-search">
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
                          label: formatAccountOptionName(a),
                        }))}
                      />
                    </div>
                  )}
                  {sync.result?.ok === false && (
                    <div className="im-sync-note is-warn">
                      <span>{t('opsEx.im.expiredSimple')}</span>
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() => { window.location.hash = '#/user/accounts' }}
                      >
                        {t('opsEx.im.goLogin')}
                      </Button>
                    </div>
                  )}
                  <div style={{ padding: '0 0 6px' }}>
                    <Input
                      value={search}
                      onChange={setSearch}
                      placeholder={t('opsEx.im.searchPh')}
                    />
                  </div>
                  <div className="im-conv-list-wrap">
                    <Async
                      loading={convQ.loading && visibleConversations.length === 0}
                      error={visibleConversations.length > 0 ? null : convQ.error}
                      data={visibleConversations}
                      onRetry={convQ.reload}
                      empty={visibleConversations.length === 0}
                      emptyLabel={t('opsEx.im.emptyContacts')}
                    >
                      {() => (
                        <div className="scroll">
                          {simpleConversations.length === 0 ? (
                            <Empty label={t('opsEx.im.noMatchContacts')} hint={t('opsEx.im.noMatchHint')} />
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
                                      aria-label={t('opsEx.im.unreadAria', { n: unreadNum })}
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
                  : (current ? convTitle(current, selfUid) : t('opsEx.im.dmThreadDefault'))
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
                      title={t('opsEx.im.wsOnDemandTip')}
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
                      title={t('opsEx.im.syncCurrTip')}
                      onClick={() => void syncConv.run()}
                    >
                      {t('opsEx.im.syncCurrBtn')}
                    </Button>
                    <Button
                      size="sm"
                      kind="ghost"
                      busy={!!historyProgress}
                      title={t('opsEx.im.syncAllTip')}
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
                      {t('opsEx.im.syncAllBtn')}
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
                    {t('opsEx.im.refreshBtn')}
                  </Button>
                ) : undefined
              }
            >
              {sessionHealth?.tripped && (
                <div className="im-sync-note is-warn">
                  <span>
                    {showDetails
                      ? `⚠ ${localizeApiError(sessionHealth.reason) || t('opsEx.im.expiredPro')}`
                      : `⚠ ${t('opsEx.im.expiredSimple')}`}
                  </span>
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => { window.location.hash = '#/user/accounts' }}
                  >
                    {t('opsEx.im.rebindBtn')}
                  </Button>
                </div>
              )}
              {showDetails && syncConv.error && (
                <ErrorBox error={syncConv.error} onRetry={syncConv.clear} />
              )}
              {showDetails && syncConv.result && (syncConv.result.ok === false ? (
                <div className="im-sync-note is-warn">
                  <span>
                    {localizeApiError(syncConv.result.hint || syncConv.result.error || t('im.sync.sessionInvalid'))}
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
                ? t('opsEx.im.pend1NoAcc')
                : t('opsEx.im.pend1NoConv')
            }
            readyHint={t('opsEx.im.ready1', { n: visibleConversations.length })}
          />
        </div>
      )}

      {step === 'send' && (
        <div className="wiz-panel-stage">
          <StepStageBanner
            stepNumber={2}
            title={t('opsEx.im.s2Title')}
            subtitle={t('opsEx.im.s2Sub')}
            actions={
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <Button size="sm" kind="ghost" onClick={() => gatesQ.reload()}>
                  {t('opsEx.im.refreshGates')}
                </Button>
                <Button size="sm" kind="ghost" onClick={() => handleStepChange('conv')}>
                  {t('opsEx.im.backToConvs')}
                </Button>
              </div>
            }
          />

          {!convReady && (
            <div className="im-sync-note is-warn">
              <span>
                ⚠️ {flowMode === 'custom' ? t('opsEx.im.customModePrefix') : ''}{t('opsEx.im.s2MissingWarn')}
              </span>
              <Button size="sm" kind="primary" onClick={() => handleStepChange('conv')}>
                {t('opsEx.im.backStep1')}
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
            pendingHint={t('opsEx.im.pend2')}
            readyHint={t('opsEx.im.ready2')}
          />
        </div>
      )}

      {step === 'auto' && (
        <div className="wiz-panel-stage">
          <StepStageBanner
            stepNumber={3}
            title={t('opsEx.im.s3OptTitle')}
            subtitle={t('opsEx.im.s3OptSub')}
            actions={
              <Button size="sm" kind="ghost" onClick={() => gatesQ.reload()}>
                {t('opsEx.im.syncAutoBtn')}
              </Button>
            }
          />

          {(!convReady || !sendGateReady) && (
            <div className="im-sync-note is-warn">
              <span>
                ⚠️ {flowMode === 'custom' ? t('opsEx.im.customModePrefix') : ''}
                {!convReady
                  ? t('opsEx.im.s3WarnNoConv')
                  : t('opsEx.im.s3WarnGated')}
              </span>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {!convReady && (
                  <Button size="sm" kind="primary" onClick={() => handleStepChange('conv')}>
                    {t('opsEx.im.backStep1')}
                  </Button>
                )}
                {!sendGateReady && (
                  <Button size="sm" kind="ghost" onClick={() => handleStepChange('send')}>
                    {t('opsEx.im.goStep2')}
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
            pendingHint={t('opsEx.im.pend3')}
            readyHint={t('opsEx.im.ready3')}
          />
        </div>
      )}

      {step === 'live' && (
        <div className="wiz-panel-stage">
          <StepStageBanner
            stepNumber={4}
            title={t('opsEx.im.s4OptTitle')}
            subtitle={t('opsEx.im.s4OptSub')}
            actions={
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <Button
                  size="sm"
                  kind={wsRunning ? 'ghost' : 'primary'}
                  busy={wsToggle.busy}
                  disabled={!effAccount}
                  title={t('opsEx.im.wsOnDemandTip')}
                  onClick={() => void wsToggle.run()}
                >
                  {wsRunning ? t('im.btn.wsStop') : t('im.btn.wsStart')}
                </Button>
                <Button size="sm" kind="ghost" onClick={() => handleStepChange('conv')}>
                  {t('opsEx.im.backInbox')}
                </Button>
              </div>
            }
          />

          {(!convReady || !sendGateReady) && (
            <div className="im-sync-note is-warn">
              <span>
                ⚠️ {flowMode === 'custom' ? t('opsEx.im.customModePrefix') : ''}
                {!convReady
                  ? t('opsEx.im.s4WarnNoConv')
                  : t('opsEx.im.s4WarnGated')}
              </span>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {!convReady && (
                  <Button size="sm" kind="primary" onClick={() => handleStepChange('conv')}>
                    {t('opsEx.im.backStep1')}
                  </Button>
                )}
                {!sendGateReady && (
                  <Button size="sm" kind="ghost" onClick={() => handleStepChange('send')}>
                    {t('opsEx.im.goStep2')}
                  </Button>
                )}
              </div>
            </div>
          )}

          <Stack gap={14}>
            <Card
              title={
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  <span>{t('opsEx.im.wsCardTitle')}</span>
                  <HelpTipPopover
                    size="sm"
                    title={t('opsEx.im.wsHelpTitle')}
                    content={t('opsEx.im.wsHelpContent')}
                  />
                </span>
              }
              actions={
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Button size="sm" kind="ghost" busy={wsQ.loading} onClick={() => wsQ.reload()}>
                    {t('opsEx.im.refreshWs')}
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
                    label={t('opsEx.im.statWs')}
                    value={wsRunning ? (wsQ.data?.connected ? t('opsEx.im.wsConnected') : t('opsEx.im.wsConnectingShort')) : t('opsEx.im.wsStopped')}
                  />
                  <StatTile label={t('opsEx.im.statFrames')} value={fmtNum(wsQ.data?.frames ?? 0)} />
                  <StatTile label={t('opsEx.im.statStored')} value={fmtNum(wsQ.data?.stored ?? 0)} />
                  <StatTile
                    label={t('opsEx.im.statAcc')}
                    value={currentAcct ? formatAccountOptionName(currentAcct) : (effAccount || t('opsEx.im.unselected'))}
                  />
                </StatRow>

                {wsQ.data?.last_error && (
                  <div className="im-sync-note is-warn">
                    <span>{t('opsEx.im.wsLastErr', { err: wsQ.data.last_error })}</span>
                  </div>
                )}

                {showDetails && wsQ.data?.url && (
                  <div className="muted" style={{ fontSize: 12, wordBreak: 'break-all' }}>
                    {t('opsEx.im.wsEndpoint')}<span className="mono">{wsQ.data.url}</span>
                  </div>
                )}
              </Stack>
            </Card>

            <Card
              title={t('opsEx.im.healthTitle')}
              subtitle={t('opsEx.im.healthSub')}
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
                  {t('opsEx.im.refreshHealth')}
                </Button>
              }
            >
              <Stack gap={10}>
                {sessionHealth?.tripped ? (
                  <div className="im-sync-note is-warn">
                    <span>
                      ⚠ {localizeApiError(sessionHealth.reason) || t('opsEx.im.expiredPro')}
                    </span>
                    <Button
                      size="sm"
                      kind="primary"
                      onClick={() => { window.location.hash = '#/user/accounts' }}
                    >
                      {t('opsEx.im.goRebindQr')}
                    </Button>
                  </div>
                ) : (
                  <div className="im-sync-note">
                    <span>
                      {t('opsEx.im.healthOkSummary', { convs: fmtNum(convTotal), msgs: fmtNum(msgTotal), last: conversations.length ? ago(conversations[0]?.synced_at ?? null) : '—' })}
                    </span>
                  </div>
                )}

                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                    <div>
                      <div style={{ fontSize: 13, fontWeight: 600 }}>{t('opsEx.im.gateBoxTitle')}</div>
                      <div className="muted" style={{ fontSize: 12 }}>
                        {sendGateReady ? t('opsEx.im.gateBoxOpen') : t('opsEx.im.gateBoxClosed')}
                      </div>
                    </div>
                    <Button size="sm" kind="ghost" onClick={() => handleStepChange('send')}>
                      {t('opsEx.im.verifyBtn')}
                    </Button>
                  </div>

                  <div style={{ padding: '10px 12px', borderRadius: 8, border: '1px solid var(--line)', background: 'var(--bg2)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                    <div>
                      <div style={{ fontSize: 13, fontWeight: 600 }}>{t('opsEx.im.autoBoxTitle')}</div>
                      <div className="muted" style={{ fontSize: 12 }}>
                        {autoEnabled
                          ? (gatesQ.data?.auto_reply_real_send_enabled ? t('opsEx.im.autoBoxLive') : t('opsEx.im.autoBoxDry'))
                          : t('opsEx.im.autoBoxOff')}
                      </div>
                    </div>
                    <Button size="sm" kind="ghost" onClick={() => handleStepChange('auto')}>
                      {t('opsEx.im.configBtn')}
                    </Button>
                  </div>
                </div>
              </Stack>
            </Card>

            <Card
              title={t('opsEx.im.inboxCardTitle')}
              subtitle={
                current
                  ? t('opsEx.im.inboxSubSelected', { name: convTitle(current, selfUid) })
                  : t('opsEx.im.inboxSubDefault')
              }
              actions={
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Button size="sm" kind="ghost" busy={sync.busy} disabled={!effAccount} onClick={onSync}>
                    {t('opsEx.im.syncBtn')}
                  </Button>
                  <Button size="sm" kind="primary" onClick={() => handleStepChange('conv')}>
                    {t('opsEx.im.openInbox')}
                  </Button>
                </div>
              }
            >
              {visibleConversations.length === 0 ? (
                <Empty label={t('opsEx.im.emptyActive')} hint={t('opsEx.im.emptyActiveHint')} />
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
            pendingHint={t('opsEx.im.pend4')}
            readyHint={t('opsEx.im.ready4')}
            finishAction={
              <Button size="sm" kind="primary" onClick={() => handleStepChange('conv')}>
                {t('opsEx.im.backInboxArrow')}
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
          fullWidth
        >
          {workspace}
        </Page>
      )}

      <Confirm
        open={confirmRealDm}
        danger
        title={showDetails ? t('opsEx.im.cfmRealPro') : t('opsEx.im.cfmRealSimple')}
        confirmLabel={showDetails ? t('opsEx.im.cfmRealProBtn') : t('opsEx.im.cfmRealSimpleBtn')}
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
              ? t('opsEx.im.cfmRealProOk')
              : t('opsEx.im.cfmRealSimpleOk'),
          )
        }}
        body={
          showDetails ? (
            <div>
              <p style={{ margin: '0 0 8px' }}>
                {t('opsEx.im.cfmRealLead')}
              </p>
              <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.7 }}>
                <li><code>security.allow_write=true</code>{t('opsEx.im.cfmGate1')}</li>
                <li><code>im.kill_switch=false</code>{t('opsEx.im.cfmGate2')}</li>
                <li><code>im.auto_reply_dry_run=false</code>{t('opsEx.im.cfmGate3')}</li>
                <li><code>im.require_human_confirm=false</code>{t('opsEx.im.cfmGate4')}</li>
                <li><code>im.allow_protocol_send=true</code>{t('opsEx.im.cfmGate5')}</li>
                <li><code>im.mode='auto_full'</code>{t('opsEx.im.cfmGate6Pre')}<code>draft</code>{t('opsEx.im.cfmGate6Post')}</li>
              </ul>
              <div className="im-confirm-risk">
                {t('opsEx.im.cfmRealRisk')}
              </div>
            </div>
          ) : (
            <p style={{ margin: 0 }}>
              {t('opsEx.im.cfmRealSimpleBody')}
            </p>
          )
        }
      />

      <Confirm
        open={confirmAutoReply}
        danger
        title={showDetails ? t('opsEx.im.cfmAutoPro') : t('opsEx.im.cfmAutoSimple')}
        confirmLabel={t('opsEx.im.cfmAutoBtn')}
        busy={toggleDmGate.busy}
        onCancel={() => setConfirmAutoReply(false)}
        onConfirm={() => {
          setConfirmAutoReply(false)
          void toggleDmGate.run(
            { 'im.auto_reply_enabled': true },
            true,
            showDetails ? t('opsEx.im.cfmAutoProOk') : t('opsEx.im.cfmAutoSimpleOk'),
          )
        }}
        body={
          showDetails ? (
            <div>
              <p style={{ margin: '0 0 8px' }}>
                {t('opsEx.im.cfmAutoLead1')}<code>im.auto_reply_enabled=true</code>{t('opsEx.im.cfmAutoLead2')}
              </p>
              <p className="muted" style={{ margin: 0, fontSize: 12.5 }}>
                {t('opsEx.im.cfmAutoBody1')}<code>im.auto_reply_dry_run</code>{t('opsEx.im.cfmAutoBody2')}
              </p>
            </div>
          ) : (
            <p style={{ margin: 0 }}>
              {t('opsEx.im.cfmAutoSimpleBody')}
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
