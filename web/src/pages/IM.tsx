import { useEffect, useMemo, useRef, useState } from 'react'
import { api, useAction, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { t , useLang } from '../i18n'
import ConversationList, { convTitle, parseConvId } from '../components/ConversationList'
import type { ImConvRow, ImMsgSummary } from '../components/ConversationList'
import MessageThread from '../components/MessageThread'
import type { ImMsgRow } from '../components/MessageThread'
import SendGatePanel from '../components/SendGatePanel'
import AutoReplyPanel from '../components/AutoReplyPanel'
import {
  Badge,
  Button,
  Card,
  Confirm,
  ErrorBox,
  Page,
  Select,
  Stack,
  StatRow,
  StatTile,
  ago,
  fmtNum,
} from '../components/ui'
import '../styles/im.css'

/** GET /api/im/accounts 的行 = account.public() 的一部分 + store.im_counts()。 */
interface ImAccountRow {
  account_id: string
  label?: string
  uid?: string
  conversations?: number
  messages?: number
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

export default function IM() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const { activeAccountId: globalAccountId, setActive } = useAccount()
  const [accountId, setAccountId] = useState(globalAccountId)
  // 页面内子分类导航（纯布局分区，不影响任何请求逻辑）。
  const [sec, setSec] = useState<'conv' | 'send' | 'auto'>('conv')
  const [convId, setConvId] = useState('')
  const [search, setSearch] = useState('')
  const [inactiveDays, setInactiveDays] = useState(readInactiveDays)
  const [hideInvalid, setHideInvalid] = useState(true)
  const [hidePinnedOld, setHidePinnedOld] = useState(false)
  const [delConv, setDelConv] = useState<ImConvRow | null>(null)
  const [cleanOpen, setCleanOpen] = useState(false)
  const [historyProgress, setHistoryProgress] = useState<{ done: number; total: number } | null>(null)
  const wsAutoTried = useRef('')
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

  // 私信页默认开启实时收信：每个账号每次页面会话只自动启动一次，
  // 用户手动停止后不会被立刻拉起（刷新页面才会重新启用）。
  useEffect(() => {
    if (!effAccount || wsQ.data == null || wsQ.data.running) return
    if (wsAutoTried.current === effAccount) return
    wsAutoTried.current = effAccount
    void wsToggle.run()
  }, [effAccount, wsQ.data?.running])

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

  return (
    <>
    <Page
      title={t('im.title')}
      desc={t('im.desc')}
      actions={
        <div className="hstack">
          <Button kind="primary" busy={sync.busy} disabled={!effAccount} onClick={onSync}>
            {t('im.btn.sync')}
          </Button>
          <Button
            kind="ghost"
            onClick={() => {
              convQ.reload()
              sumQ.reload()
              setSyncTick((n) => n + 1)
            }}
          >
            {t('im.btn.refresh')}
          </Button>
        </div>
      }
    >
      <Stack>
        <div className="subnav" role="tablist">
          {(
            [
              ['conv', t('im.tab.conv')],
              ['send', t('im.tab.send')],
              ['auto', t('im.tab.auto')],
            ] as const
          ).map(([k, label]) => (
            <button
              key={k}
              role="tab"
              aria-selected={sec === k}
              className={sec === k ? 'on' : ''}
              onClick={() => setSec(k)}
            >
              {label}
            </button>
          ))}
        </div>

        <StatRow>
          <StatTile
            label={t('im.stat.account')}
            value={accounts.length}
            hint={effAccount ? t('im.stat.current', { id: effAccount }) : t('im.stat.noAccount')}
          />
          <StatTile
            label={t('im.stat.convTotal')}
            value={fmtNum(convTotal)}
            hint={t('im.stat.convTotalHint')}
          />
          <StatTile
            label={t('im.stat.msgTotal')}
            value={fmtNum(msgTotal)}
            hint={t('im.stat.msgTotalHint')}
          />
          <StatTile
            label={t('im.stat.lastSync')}
            value={conversations.length ? ago(conversations[0]?.synced_at ?? null) : '—'}
            hint={t('im.stat.lastSyncHint')}
          />
        </StatRow>

        {sec === 'conv' && (
        // 左窄右宽：左边账号 + 会话列表，右边消息 + 发送，消息区不再被挤成 340px
        <div className="im-layout">
          <div className="im-left">
            <Card
              title={t('im.card.account')}
              subtitle={t('im.card.accountSrc')}
              actions={
                <Button size="sm" onClick={accountsQ.reload} busy={accountsQ.loading}>
                  {t('im.btn.refresh')}
                </Button>
              }
            >
              {accountsQ.error && (
                <ErrorBox error={accountsQ.error} onRetry={accountsQ.reload} />
              )}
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
              <div className="hstack">
                <Badge tone="neutral">{t('im.badge.conv', { n: cur?.conversations ?? '—' })}</Badge>
                <Badge tone="neutral">{t('im.badge.msg', { n: cur?.messages ?? '—' })}</Badge>
                {missingNick > 0 && (
                  <Badge tone="warn">{t('im.badge.missingNick', { n: missingNick })}</Badge>
                )}
                {missingNick > 0 && (
                  <Button size="sm" kind="ghost" busy={resolvePeers.busy} onClick={onResolvePeers}>
                    {t('im.btn.resolvePeers')}
                  </Button>
                )}
              </div>
              {resolvePeers.error && (
                <ErrorBox error={resolvePeers.error} onRetry={resolvePeers.clear} />
              )}
              {sync.error && <ErrorBox error={sync.error} onRetry={sync.clear} />}
              {sync.result && (sync.result.ok === false ? (
                <div className="muted hint" style={{ marginBottom: 8 }}>
                  {sync.result.hint || sync.result.error || t('im.sync.sessionInvalid')}
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => { window.location.hash = '#/accounts' }}
                  >
                    {t('im.btn.goLogin')}
                  </Button>
                </div>
              ) : (
                <div className="muted hint">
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
                </div>
              ))}
            </Card>

            <Card
              title={t('im.card.conv')}
              subtitle={
                usingCache ? t('im.conv.cached') : t('im.card.convSub', { n: visibleConversations.length })
              }
              bodyClass="flat"
            >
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
                <span className="conv-filter-hint">{t('im.conv.inactiveHint')}</span>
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
              <div className="conv-filter" style={{ marginTop: 4 }}>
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
              {pin.error && (
                <div className="conv-pin-err" role="alert">
                  {t('im.conv.pinFail')} · {pin.error.message}
                </div>
              )}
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
            </Card>
          </div>

          <div className="im-right">
            {sec === 'conv' && (
            <Card
              title={
                current
                  ? t('im.card.msgTitled', { title: convTitle(current) })
                  : t('im.card.msg')
              }
              subtitle={
                selectedId ? (
                  <>
                    <span className="mono">{selectedId}</span>
                    {selfUid ? ` · self_uid ${selfUid}` : ''}
                  </>
                ) : (
                  t('im.hint.selectConv')
                )
              }
              actions={
                <>
                  <Button
                    size="sm"
                    kind={wsQ.data?.running ? 'ghost' : 'primary'}
                    busy={wsToggle.busy}
                    disabled={!effAccount}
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
              }
            >
              {syncConv.error && (
                <ErrorBox error={syncConv.error} onRetry={syncConv.clear} />
              )}
              {syncConv.result && (syncConv.result.ok === false ? (
                <div className="muted hint" style={{ marginBottom: 8 }}>
                  {syncConv.result.hint || syncConv.result.error
                    || t('im.sync.sessionInvalid')}
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => { window.location.hash = '#/accounts' }}
                  >
                    {t('im.btn.goLogin')}
                  </Button>
                </div>
              ) : (
                <div className="muted hint" style={{ marginBottom: 8 }}>
                  {t('im.syncConv.result', {
                    n: syncConv.result.fetched ?? 0,
                    p: syncConv.result.persisted ?? 0,
                    src: syncConv.result.source ?? 'conversation',
                  })}
                </div>
              ))}
              <div className="im-thread">
                <MessageThread
                  accountId={effAccount}
                  conversationId={selectedId}
                  selfUid={selfUid}
                  peerName={current ? convTitle(current) : ''}
                  peerAvatar={current?.avatar ?? ''}
                  refreshTick={syncTick}
                />
              </div>
            </Card>
            )}
          </div>
        </div>
        )}

        {sec === 'send' && <SendGatePanel accountId={effAccount} conversation={current} />}

        {sec === 'auto' && <AutoReplyPanel accountId={effAccount} />}
      </Stack>
    </Page>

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
