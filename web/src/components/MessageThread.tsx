import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, api, localizeApiError, useQuery } from '../api'
import { useViewMode } from '../hooks/useViewMode'
import { Async, Badge, Button, Empty } from './ui'
import { toast } from './Toast'
import { getLocaleTag, t, useLang } from '../i18n'
import { Avatar, safeImageUrl } from './ConversationList'
import { safeExternalUrl } from '../lib/safeUrl'

/** 消息行 = console/store.py 的 im_messages 表原始行 (SELECT *)。 */
export interface ImMsgRow {
  account_id?: string
  server_message_id?: string
  conversation_id?: string | null
  conversation_short_id?: number | null
  message_type?: number | null
  sender_uid?: string | null
  sec_sender?: string | null
  content?: string | null
  ext?: string | null
  create_time?: number | null
  msg_version?: number | null
  status?: number | null
  synced_at?: number | null
  /** /api/im/messages 附带: 内容解析产物 (见 console/im.py::parse_message)。 */
  parsed?: ImMsgParsed | null
}

/** 卡片跳转信息 (console/im.py::_card_link 实测键名产出, 后端已做纯数字校验)。 */
export interface ImCardLink {
  card_type?: string
  item_id?: string
  room_id?: string
  web_rid?: string
}

export interface ImMsgParsed {
  kind?: 'text' | 'image' | 'sticker' | 'card' | 'audio' | 'system' | 'unknown' | string
  text?: string | null
  images?: string[]
  emoji?: Record<string, unknown> | null
  /** text 气泡里命中的内联 [表情名]→CDN 直链 (来自官方 emoji/list 映射, 没映射不给) */
  inline_emoji?: { name: string; url: string }[] | null
  url_source?: string
  title?: string | null
  subtitle?: string | null
  image_w?: number | null
  image_h?: number | null
  audio_url?: string | null
  duration_s?: number | null
  note?: string | null
  /** 卡片跳转字典 (mt 8/77/105/21): 有 item_id/room_id 才可点跳转。 */
  link?: ImCardLink | null
  /** kind=text 正文里提取的可点链接 (后端 _text_links 实测产物, 不虚构)。 */
  links?: { url: string }[] | null
}

interface ImMsgsResp {
  account_id?: string
  source?: string
  messages?: ImMsgRow[]
  count?: number
  /** 注意: 是**账号级**消息总数, 不是本会话的 (api.py 直接取 im_counts)。 */
  total?: number
}

const PAGE = 50
const SCROLL_BOTTOM_EPS = 80
const SCROLL_TOP_TRIGGER = 60

/** create_time 来自 protobuf field 10, 单位是**毫秒**; 但库里是 REAL, 统一收成毫秒。 */
function msOf(v: unknown): number | null {
  const n = typeof v === 'number' ? v : Number(v)
  if (!Number.isFinite(n) || n <= 0) return null
  return n < 1e11 ? n * 1000 : n
}

function msgKey(m: ImMsgRow): string {
  // 后端幂等键就是 server_message_id; 个别旧行为空, 用 create_time+type 兜底合并。
  const id = String(m.server_message_id ?? '')
  return id || `no-id-${msOf(m.create_time) ?? '?'}-${String(m.message_type ?? '?')}`
}

function mergeRows(...groups: ImMsgRow[][]): ImMsgRow[] {
  const map = new Map<string, ImMsgRow>()
  for (const g of groups) {
    for (const m of g) {
      const k = msgKey(m)
      if (map.has(k)) continue
      map.set(k, m)
    }
  }
  const list = [...map.values()]
  list.sort((a, b) => {
    const ta = msOf(a.create_time) ?? 0
    const tb = msOf(b.create_time) ?? 0
    if (ta !== tb) return ta - tb
    return String(a.server_message_id ?? '').localeCompare(String(b.server_message_id ?? ''))
  })
  return list
}

function sameMinute(a: number | null, b: number | null): boolean {
  if (a === null || b === null) return false
  return Math.floor(a / 60000) === Math.floor(b / 60000)
}

const SH_TZ = 'Asia/Shanghai'

/** 时间列: 当天 HH:MM; 跨天补日期; 跨年再补年份（固定上海时区，运行时按当前语言动态格式化）。 */
function stampTime(ms: number): string {
  const loc = getLocaleTag()
  const timeFmt = new Intl.DateTimeFormat(loc, {
    timeZone: SH_TZ,
    hour: '2-digit', minute: '2-digit', hour12: false,
  })
  const dayFmt = new Intl.DateTimeFormat(loc, {
    timeZone: SH_TZ, month: 'numeric', day: 'numeric',
  })
  const dayFmtY = new Intl.DateTimeFormat(loc, {
    timeZone: SH_TZ, year: 'numeric', month: 'numeric', day: 'numeric',
  })
  const yearFmt = new Intl.DateTimeFormat(loc, {
    timeZone: SH_TZ, year: 'numeric',
  })
  const now = new Date()
  const d = new Date(ms)
  const time = timeFmt.format(d)
  const sameDay = dayFmtY.format(d) === dayFmtY.format(now)
  if (sameDay) return time
  const sameYear = yearFmt.format(d) === yearFmt.format(now)
  return `${sameYear ? dayFmt.format(d) : dayFmtY.format(d)} ${time}`
}

/** 行头悬浮提示: 保留可追查性 (type / 消息 id / 会话 id)。 */
function rowTitle(m: ImMsgRow): string {
  return t('im.thread.rowTip', {
    t: String(m.message_type ?? '?'),
    id: String(m.server_message_id ?? '—'),
    cid: String(m.conversation_id ?? '—'),
  })
}

/** 系统/控制消息的可读标签 (parsed.text 里是 ctrl:<code> 约定)。 */
function systemLabel(p: ImMsgParsed | null | undefined): string {
  const text = String(p?.text ?? '')
  if (text.startsWith('ctrl:')) {
    const code = text.slice(5)
    if (code === 'read_sync') return t('im.msg.sys.readSync')
    if (code === 'conv_update') return t('im.msg.sys.convUpdate')
    return text === 'ctrl:?' ? t('im.msg.sys.ctrl') : `${t('im.msg.sys.ctrl')} ${code}`
  }
  return text || t('im.msg.sys.ctrl')
}

/** 内联表情名标记 (与后端 console/im_emoji.py 的 _MARK_RE 语义一致)。 */
const EMOJI_MARK_RE = /\[([^\[\]\n]{1,30})\]/g

/** [名] → CDN 直链 (只放后端 inline_emoji 里给过的, 绝不本地造 URL)。 */
function emojiUrlMap(list: { name: string; url: string }[] | null | undefined): Map<string, string> {
  const m = new Map<string, string>()
  for (const e of list ?? []) {
    if (e?.name && e?.url && !m.has(e.name)) {
      // 官方映射每个名字都带两个镜像直链; 这里存第一个, onError 降级字面文本。
      m.set(e.name, e.url)
    }
  }
  return m
}

/** 单个内联表情: 独立 onError —— 挂了退回字面文本, 不破整条消息。 */
function InlineEmojiImg(props: { src: string; name: string }) {
  const [broken, setBroken] = useState(false)
  if (broken) return <>{props.name}</>
  return (
    <img
      src={props.src}
      alt={props.name}
      title={props.name}
      referrerPolicy="no-referrer"
      loading="lazy"
      decoding="async"
      onError={() => setBroken(true)}
      style={{
        display: 'inline-block',
        width: 20,
        height: 20,
        verticalAlign: 'text-bottom',
        margin: '0 1px',
        borderRadius: 3,
      }}
    />
  )
}

/** 文本气泡正文: [名] 命中后端 inline_emoji 映射 → 内联 20px 小图; 未命中 → 字面文本。 */
/** 文本正文渲染: [名] 命中官方映射内联表情; parsed.links (后端按文本本体
 *  实测提取) 渲染成外跳 <a>, 双方逐字比对定位, 链接不在文本里就不出。 */
function InlineEmojiText(props: {
  text: string
  emojiList?: { name: string; url: string }[] | null
  links?: { url: string }[] | null
}) {
  const map = useMemo(() => emojiUrlMap(props.emojiList), [props.emojiList])
  const nodes: ReactNode[] = []
  let k = 0
  // String.split(带捕获组的 regex) 奇数下标 = 标记名 (不含方括号)。
  const renderRich = (str: string): void => {
    if (!str) return
    const parts = str.split(EMOJI_MARK_RE)
    for (let i = 0; i < parts.length; i += 2) {
      if (parts[i]) nodes.push(<span key={`t${k++}`}>{parts[i]}</span>)
      const mark = parts[i + 1]
      if (mark) {
        const name = `[${mark}]`
        const url = map.get(name)
        nodes.push(
          url
            ? <InlineEmojiImg key={`e${k++}`} src={url} name={name} />
            : <span key={`e${k++}`}>{name}</span>,
        )
      }
    }
  }
  if (!props.text) return null
  let pos = 0
  for (const lk of (props.links ?? [])) {
    if (!lk?.url) continue
    const safeLink = safeExternalUrl(lk.url)
    if (!safeLink) continue
    const idx = props.text.indexOf(lk.url, pos)
    if (idx < 0) continue
    renderRich(props.text.slice(pos, idx))
    nodes.push(
      <a
        key={`l${k++}`}
        href={safeLink}
        target="_blank"
        rel="noopener noreferrer"
        style={{ color: 'var(--accent)', wordBreak: 'break-all' }}
      >
        {lk.url}
      </a>,
    )
    pos = idx + lk.url.length
  }
  renderRich(props.text.slice(pos))
  return <>{nodes}</>
}

function kindLabel(kind: string | undefined, type: number | null | undefined): string {
  switch (kind) {
    case 'image': return t('im.msg.kind.image')
    case 'sticker': return t('im.msg.kind.sticker')
    case 'card': return t('im.msg.kind.card')
    case 'audio': return t('im.msg.kind.audio')
    case 'unknown': {
      return type !== null && type !== undefined ? `[message_type ${type}]` : t('im.msg.kind.unknown')
    }
    default: return kind ? `[${kind}]` : t('im.msg.kind.unknown')
  }
}

/** 图片/贴纸: 渲染 <img>; URL 挂了逐个换镜像源; 全挂/无 URL 就诚实降级, 绝不虚构。 */
function MediaImg(props: {
  images: string[]
  kind?: string
  note?: string | null
  msgType?: number | null
}) {
  const [errIdx, setErrIdx] = useState(0)
  const idx = Math.min(errIdx, props.images.length - 1)
  const src = props.images[idx] ?? ''
  if (!src) {
    return (
      <span className="muted" style={{ fontSize: 12 }}>
        {kindLabel(props.kind, props.msgType ?? null)}
        {t('im.msg.noUrl')}
      </span>
    )
  }
  if (errIdx < props.images.length) {
    return (
      <img
        src={src}
        alt=""
        // 外部图: 不带 referrer 防隐私泄漏 (data: URI 不受影响), 懒加载。
        referrerPolicy="no-referrer"
        loading="lazy"
        decoding="async"
        onError={() => setErrIdx((i) => i + 1)}
        style={{
          maxWidth: 220,
          maxHeight: 230,
          borderRadius: 6,
          display: 'block',
          border: '1px solid var(--line)',
          background: 'var(--bg2)',
          objectFit: 'contain',
        }}
      />
    )
  }
  // 全部镜像源都失败: 诚实显示类型 + 直链, 不装不猜。
  const safeSrc = safeExternalUrl(src)
  return (
    <span style={{ fontSize: 12 }}>
      <span className="muted">{kindLabel(props.kind, props.msgType ?? null)}{t('im.msg.imgFail')}</span>{' '}
      {safeSrc && (
        <a href={safeSrc} target="_blank" rel="noopener noreferrer" style={{ fontSize: 12 }}>
          {t('im.msg.openLink')}
        </a>
      )}
    </span>
  )
}

/** 卡片分享: 小封面 + 标题/副标题; 没有封面就诚实标注。 */
function CardBody(props: { p: ImMsgParsed }) {
  const cover = props.p.images?.[0] ?? ''
  return (
    <div style={{ display: 'flex', gap: 8, alignItems: 'center', minWidth: 120, maxWidth: 260 }}>
      {cover ? (
        <ImgOnly src={cover} alt="" size={52} />
      ) : (
        <div
          style={{
            width: 52, height: 52, borderRadius: 6, background: 'var(--bg2)',
            border: '1px solid var(--line)', flex: '0 0 auto',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            color: 'var(--fg3)', fontSize: 18,
          }}
        >
          ▶
        </div>
      )}
      <div style={{ minWidth: 0 }}>
        <div className="clamp-1" style={{ fontWeight: 500, fontSize: 12.5 }}>
          {props.p.title || t('im.msg.kind.card')}
        </div>
        {props.p.subtitle && (
          <div className="muted clamp-1" style={{ fontSize: 11, marginTop: 2 }}>
            {props.p.subtitle}
          </div>
        )}
        {!cover && (
          <div className="muted" style={{ fontSize: 10.5, marginTop: 2 }}>
            {t('im.msg.noUrl')}
          </div>
        )}
      </div>
    </div>
  )
}

/**
 * 可点开的卡片: 整体可点 (进解析页/直播页), hover 高亮 + 「↗」标记。
 * tip/title 只用**实测 id** 拼的官方直链做提示, id 缺失就不给 title, 绝不虚构。
 */
function CardBodyOpenable(props: { p: ImMsgParsed; tip: string; openLabel: string; onOpen: () => void }) {
  const [hover, setHover] = useState(false)
  return (
    <div
      role="button"
      tabIndex={0}
      data-card-open="1"
      title={props.tip || undefined}
      aria-label={props.openLabel}
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault()
          props.onOpen()
        }
      }}
      onClick={props.onOpen}
      style={{
        margin: '-6px -10px',
        padding: '6px 10px',
        cursor: 'pointer',
        borderRadius: 8,
        transition: 'background .12s',
        background: hover ? 'var(--bg2)' : 'transparent',
        outline: hover ? '1px solid var(--line)' : 'none',
      }}
    >
      <CardBody p={props.p} />
      <span
        style={{
          display: 'inline-block',
          marginLeft: 6,
          fontSize: 11,
          color: hover ? 'var(--fg)' : 'var(--fg3)',
        }}
      >
        ↗
      </span>
    </div>
  )
}

/** 独立错误的缩略图 (挂掉 -> 占位块)。 */
function ImgOnly(props: { src: string; alt?: string; size: number }) {
  const [broken, setBroken] = useState(false)
  const box = {
    width: props.size,
    height: props.size,
    minWidth: props.size,
    borderRadius: 6,
    border: '1px solid var(--line)',
    background: 'var(--bg2)',
    objectFit: 'cover',
    display: 'block',
  } as const
  if (broken) {
    return <div style={{ ...box, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--fg3)', fontSize: 16 }}>▣</div>
  }
  return (
    <img src={props.src} alt={props.alt ?? ''} referrerPolicy="no-referrer" loading="lazy" decoding="async" onError={() => setBroken(true)} style={box} />
  )
}

/** 语音条: 显示时长; 音频 URL 是真实可点的直链 (签名地址, 有有效期)。 */
function AudioBody(props: { p: ImMsgParsed }) {
  return (
    <div style={{ fontSize: 12.5 }}>
      <div>
        {t('im.msg.kind.audio')}
        {props.p.duration_s !== null && props.p.duration_s !== undefined
          ? t('im.msg.audioDur', { n: props.p.duration_s })
          : ''}
      </div>
      <div className="muted" style={{ fontSize: 10.5, marginTop: 2 }}>
        {props.p.text ? props.p.text.slice(0, 60) : ''}
      </div>
      {safeExternalUrl(props.p.audio_url) && (
        <a href={safeExternalUrl(props.p.audio_url)} target="_blank" rel="noopener noreferrer" style={{ fontSize: 11 }}>
          {t('im.msg.openLink')}
        </a>
      )}
    </div>
  )
}

/** 从后端 ApiError / 异常对象中提取真实拦截或失败原因。 */
function extractSendError(e: unknown): string {
  const clean = (s: string) => s.replace(/^error:\s*/i, '').trim()
  if (e instanceof ApiError) {
    const d = e.detail && typeof e.detail === 'object'
      ? (e.detail as Record<string, unknown>)
      : null
    const detailReason = typeof d?.reason === 'string' && d.reason.trim()
      ? clean(d.reason)
      : (typeof d?.error === 'string' && d.error.trim() ? clean(d.error) : '')
    if (detailReason) return detailReason
    const errs = Array.isArray(e.errors)
      ? e.errors.map((s) => clean(String(s ?? ''))).filter(Boolean)
      : []
    if (errs.length > 0) return errs.join(' · ')
    if (e.message && e.message.trim()) return clean(e.message)
  }
  if (e && typeof e === 'object') {
    const o = e as { detail?: { reason?: unknown; error?: unknown }; errors?: unknown[]; message?: unknown }
    if (typeof o.detail?.reason === 'string' && o.detail.reason.trim()) {
      return clean(o.detail.reason)
    }
    if (typeof o.detail?.error === 'string' && o.detail.error.trim()) {
      return clean(o.detail.error)
    }
    if (Array.isArray(o.errors) && o.errors.length > 0) {
      const joined = o.errors.map((s) => clean(String(s ?? ''))).filter(Boolean).join(' · ')
      if (joined) return joined
    }
    if (typeof o.message === 'string' && o.message.trim()) {
      return clean(o.message)
    }
  }
  return t('opsEx.msg.sendFail')
}

export default function MessageThread(props: {
  accountId: string
  conversationId: string
  selfUid: string
  /** 当前会话对方的昵称 (来自 im_conversations.nickname)。 */
  peerName?: string
  /** 当前会话对方的头像 URL (来自 im_conversations.avatar)。 */
  peerAvatar?: string
  peerSecUid?: string
  /** 同步完成后自增, 触发重新拉取。 */
  refreshTick: number
  /** 后端 /api/im/send/gates 实时汇总状态：是否已放行真实发送。 */
  realDmEnabled?: boolean
  /** 未放行时的具体拦截原因列表（用于悬浮提示）。 */
  blockedReasons?: string[]
  /** 当前真实发送所走的传输通道说明（防 KICK 官方浏览器/桌面通道）。 */
  transportLabel?: string
}) {
  const navigate = useNavigate()
  useLang()
  const { showDetails } = useViewMode()
  const [showSys, setShowSys] = useState(false)
  // 更早的历史批次 (按 before 逐窗上翻, 与最新窗合并且去重)。
  const [olderRows, setOlderRows] = useState<ImMsgRow[]>([])
  const [olderLoading, setOlderLoading] = useState(false)
  const [draftText, setDraftText] = useState('')
  const [sending, setSending] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)

  const syncComposerHeight = useCallback((el: HTMLTextAreaElement | null) => {
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 128)}px`
  }, [])

  const handleSend = async () => {
    const text = draftText.trim()
    if (!text || !props.conversationId || sending) return
    setSending(true)
    try {
      const resp = await api.post<{ ok?: boolean; error?: string; detail?: string; transport?: string }>('/api/im/send', {
        account_id: props.accountId,
        conversation_id: props.conversationId,
        peer_sec_uid: props.peerSecUid || undefined,
        peer_nickname: props.peerName || undefined,
        text,
        dry_run: false,
        confirm: true,
      })
      if (resp && resp.ok === false) {
        throw new Error(localizeApiError(resp.error || resp.detail || t('opsEx.msg.sendFail')))
      }
      setDraftText('')
      if (textareaRef.current) {
        textareaRef.current.style.height = 'auto'
      }
      const viaMap: Record<string, string> = {
        browser_web_ui: t('opsEx.msg.viaBrowser'),
        desktop: t('opsEx.msg.viaDesktop'),
        cdp: t('opsEx.msg.viaCdp'),
        http: t('opsEx.msg.viaHttp'),
      }
      const via = resp?.transport ? viaMap[resp.transport] || resp.transport : ''
      toast.success(showDetails && via ? t('opsEx.msg.sentVia', { via }) : t('opsEx.msg.sent'))
      q.reload()
    } catch (e: unknown) {
      const fullReason = extractSendError(e)
      toast.error(fullReason, { title: t('opsEx.msg.sendErrTitle') })
    } finally {
      setSending(false)
    }
  }
  const [noOlder, setNoOlder] = useState(false)
  // 有新消息但用户不在底部: 浮标提示, 点击回底。
  const [newBelow, setNewBelow] = useState(false)
  // 最新窗数据只缓存到「它所属的会话」, 换会话期间不展示旧会话残留。
  const [latestCache, setLatestCache] = useState<{ cid: string; rows: ImMsgRow[] }>({ cid: '', rows: [] })
  const enabled = !!props.accountId && !!props.conversationId

  const scrollRef = useRef<HTMLDivElement | null>(null)
  // 首次数据落地: 滚到最底 (最新消息)。
  const firstLoadDoneRef = useRef(false)
  // 用户是否贴着底部 (每帧 scroll 更新), 决定新消息到达时跟不跟。
  const stickBottomRef = useRef(true)
  // 上一帧末尾消息 id, 用于识别「新消息到达」。
  const lastLastIdRef = useRef('')
  // 上翻加载: 点击时记录 scrollHeight, 新旧行渲染后按高度差回锚, 视口不跳。
  const pendingAnchorRef = useRef<number | null>(null)
  // loadOlder 是异步的, 会话可能中途切走 → resolve 时比对当前会话丢弃。
  const convKeyRef = useRef('')
  const convKey = `${props.accountId}::${props.conversationId}`
  useEffect(() => {
    convKeyRef.current = convKey
  })

  // 换账号/换会话: 清掉上翻进度、浮标, 回到「贴底」初始状态。
  useEffect(() => {
    setOlderRows([])
    setOlderLoading(false)
    setNoOlder(false)
    setNewBelow(false)
    setLatestCache({ cid: props.conversationId, rows: [] })
    firstLoadDoneRef.current = false
    stickBottomRef.current = true
    lastLastIdRef.current = ''
    pendingAnchorRef.current = null
  }, [props.accountId, props.conversationId])

  // 只取最新一窗 (limit=PAGE), 12s 轮询; 上翻批次不参与, 翻页进度不被轮询重置。
  const q = useQuery(
    () =>
      api.get<ImMsgsResp>('/api/im/messages', {
        account_id: props.accountId,
        conversation_id: props.conversationId,
        limit: PAGE,
        offset: 0,
        source: 'db',
      }),
    [props.accountId, props.conversationId, props.refreshTick],
    { enabled, intervalMs: 12000 },
  )

  // 最新窗数据缓存到所属会话 (换会话的空窗期里 q.data 可能还是上一个会话的)。
  useEffect(() => {
    if (!enabled) setLatestCache({ cid: props.conversationId, rows: [] })
    else setLatestCache({ cid: props.conversationId, rows: q.data?.messages ?? [] })
  }, [enabled, props.conversationId, q.data])

  const latestRows = latestCache.cid === props.conversationId ? latestCache.rows : []

  // 更早窗 + 最新窗: 按 server_message_id 去重, create_time 正序。
  const ordered = useMemo(
    () => mergeRows(latestRows, olderRows),
    [latestRows, olderRows],
  )

  // 服务端控制/系统信令默认不渲染为气泡 (与官方客户端一致), 可一键展平查看。
  const effectiveShowSys = showDetails && showSys
  const sysRows = ordered.filter((m) => (m.parsed?.kind ?? 'unknown') === 'system')
  const ifHide = (m: ImMsgRow) => !effectiveShowSys && (m.parsed?.kind ?? 'unknown') === 'system'
  const shown = useMemo(() => ordered.filter((m) => !ifHide(m)), [ordered, effectiveShowSys])

  /** 加载更早一窗: 复合键集锚 (create_time, server_message_id) → 后端
   *  「早于该毫秒, 或同毫秒且 smi 更小」; 同毫秒伴行 (50001 已读突发常见)
   *  按编译序续翻不丢不重, 组比页大也不死循环。渲染后按高度差锚定视口。 */
  const loadOlder = useCallback(() => {
    if (olderLoading || noOlder || ordered.length === 0) return
    const edge = ordered[0]
    const edgeMs = msOf(edge.create_time)
    if (edgeMs === null) return
    const before = Math.round(edgeMs)
    const beforeSmi = edge.server_message_id
      ? String(edge.server_message_id)
      : undefined
    const clickedConv = convKeyRef.current
    // 只剔除与点击时视图重复的行: fetch 在途期间新到的消息 (时间上不会撞 before)
    // 也不会与该窗口重叠。
    const idsAtClick = new Set(ordered.map((m) => msgKey(m)))
    const el = scrollRef.current
    pendingAnchorRef.current = el ? el.scrollHeight : null
    setOlderLoading(true)
    api
      .get<ImMsgsResp>('/api/im/messages', {
        account_id: props.accountId,
        conversation_id: props.conversationId,
        limit: PAGE,
        before,
        before_smi: beforeSmi,
        source: 'db',
      })
      .then((d) => {
        if (convKeyRef.current !== clickedConv) return // 会话已切走, 丢弃
        const batchAll = d.messages ?? []
        const batch = batchAll.filter(
          (m) => !idsAtClick.has(msgKey(m)) && msOf(m.create_time) !== null,
        )
        if (batchAll.length < PAGE || batch.length === 0) {
          // 该窗口已无新行: 认为历史见底, 不再触发上翻。
          setNoOlder(true)
          pendingAnchorRef.current = null
        }
        if (batch.length > 0) {
          setOlderRows((prev) => mergeRows(prev, batch))
        }
      })
      .catch(() => {
        // 上翻失败不打断阅读: 静默复位, 按钮仍在, 可重试。
        if (convKeyRef.current === clickedConv) {
          setOlderLoading(false)
          pendingAnchorRef.current = null
        }
      })
      .finally(() => {
        if (convKeyRef.current === clickedConv) setOlderLoading(false)
      })
  }, [olderLoading, noOlder, ordered, props.accountId, props.conversationId])

  // 首次落地滚到最底; 上翻加载完成后按 scrollHeight 差值回锚。
  useEffect(() => {
    const el = scrollRef.current
    if (!el || shown.length === 0) return
    if (!firstLoadDoneRef.current) {
      firstLoadDoneRef.current = true
      el.scrollTop = el.scrollHeight
      return
    }
    if (pendingAnchorRef.current !== null) {
      const anchor = pendingAnchorRef.current
      pendingAnchorRef.current = null
      // React 已提交本次渲染的 DOM, scrollHeight 是含新旧行的高度;
      // scrollTop = 新高 - 记录的旧高 ⇒ 原顶部内容保持在原视口位置。
      const target = el.scrollHeight - (anchor ?? 0)
      el.scrollTop = target > 0 ? target : 0
    }
  }, [shown, props.conversationId])

  // 新消息到达: 贴底就自动跟到底; 没贴底 → 只亮浮标, 不拽走阅读位置。
  useEffect(() => {
    if (shown.length === 0) return
    const lastId = msgKey(shown[shown.length - 1])
    const prev = lastLastIdRef.current
    if (!prev) {
      lastLastIdRef.current = lastId
      return
    }
    if (lastId === prev) return
    lastLastIdRef.current = lastId
    if (!firstLoadDoneRef.current) return
    const el = scrollRef.current
    if (stickBottomRef.current && el) {
      el.scrollTop = el.scrollHeight
    } else {
      setNewBelow(true)
    }
  }, [shown])

  // 内容不足一屏时继续上翻补齐, 直到够一屏或见底 (聊天类页面惯例)。
  useEffect(() => {
    if (!shown.length || olderLoading || noOlder) return
    const el = scrollRef.current
    if (!el || el.scrollHeight > el.clientHeight + 40) return
    loadOlder()
  }, [shown, olderLoading, noOlder, loadOlder])

  const scrollToBottom = useCallback(() => {
    const el = scrollRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
    stickBottomRef.current = true
    setNewBelow(false)
  }, [])

  const onThreadScroll = useCallback(() => {
    const el = scrollRef.current
    if (!el) return
    const nearBottom =
      el.scrollTop + el.clientHeight >= el.scrollHeight - SCROLL_BOTTOM_EPS
    if (nearBottom) {
      stickBottomRef.current = true
      setNewBelow(false)
    } else {
      stickBottomRef.current = false
    }
    if (el.scrollTop <= SCROLL_TOP_TRIGGER) loadOlder()
  }, [loadOlder])

  const hasMsgs = ordered.length > 0

  if (!props.conversationId) {
    return showDetails ? (
      <Empty label={t('im.thread.emptySelect')} hint={t('im.thread.emptySelectHint')} />
    ) : (
      <Empty label={t('opsEx.msg.emptyLabel')} hint={t('opsEx.msg.emptyHint')} />
    )
  }

  return (
    <Async
      loading={q.loading}
      error={q.error}
      data={q.data}
      onRetry={q.reload}
    >
      {() => (
        <>
          {showDetails && (
            <div className="im-thread-toolbar">
              <Badge tone="neutral">{t('im.thread.page', { n: ordered.length })}</Badge>
              <Badge tone="neutral">
                {t('im.thread.total', { n: q.data?.total ?? '—' })}
              </Badge>
              {!showSys && sysRows.length > 0 && (
                <Badge tone="neutral">{t('im.thread.sysHidden', { n: sysRows.length })}</Badge>
              )}
              <Button size="sm" onClick={() => setShowSys((v) => !v)}>
                {showSys ? t('im.sys.hide') : t('im.sys.show')}
              </Button>
              {hasMsgs && !noOlder && (
                <Button size="sm" busy={olderLoading} onClick={loadOlder}>
                  {t('im.thread.loadMore', { n: PAGE })}
                </Button>
              )}
              {hasMsgs && noOlder && (
                <span className="muted hint">{t('im.thread.noOlder')}</span>
              )}
              <span style={{ marginLeft: 'auto' }}>
                <Button size="sm" kind="ghost" onClick={q.reload}>
                  {t('im.btn.refresh')}
                </Button>
              </span>
            </div>
          )}

          <div className="im-thread-stage">
            <div
              className="scroll im-thread-scroll"
              ref={scrollRef}
              onScroll={onThreadScroll}
            >
              {!showDetails && hasMsgs && !noOlder && (
                <div style={{ textAlign: 'center', marginBottom: 10 }}>
                  <Button size="sm" kind="ghost" busy={olderLoading} onClick={loadOlder}>
                    {t('opsEx.msg.loadOlder')}
                  </Button>
                </div>
              )}
              {shown.length === 0 ? (
                <div className="muted hint" style={{ textAlign: 'center', padding: 24 }}>
                  {showDetails
                    ? (sysRows.length > 0
                        ? t('im.sys.allHidden', { n: sysRows.length })
                        : t('im.thread.empty'))
                    : t('opsEx.msg.noHistory')}
                </div>
              ) : null}
              {shown.map((m, i) => {
                const sender = String(m.sender_uid ?? '')
                // 后端没有 is_self 字段, 用会话 id 里的 selfUid 比对 sender_uid。
                const self = !!props.selfUid && !!sender && sender === props.selfUid
                const known = !!props.selfUid && !!sender
                const ts = msOf(m.create_time)
                const prev = i > 0 ? shown[i - 1] : null
                const prevTs = msOf(prev?.create_time)
                const head = i === 0 || !sameMinute(prevTs, ts)
                const p = m.parsed ?? null
                const kind = p?.kind ?? 'unknown'
                const isSystemShape = kind === 'system'
                const peerName = (props.peerName ?? '').trim()
                const peerAvatar = safeImageUrl(props.peerAvatar)
                const dayFmt = new Intl.DateTimeFormat(getLocaleTag(), {
                  timeZone: SH_TZ, year: 'numeric', month: 'numeric', day: 'numeric',
                })
                const dayChanged =
                  ts !== null && prevTs !== null &&
                  dayFmt.format(new Date(ts)) !==
                    dayFmt.format(new Date(prevTs))
                // 卡片跳转: 后端 link 字典的 id 已实测校验 (纯数字);
                // 没有 id 就纯展示, 绝不虚构 URL。
                const cardLink = kind === 'card' ? (p?.link ?? null) : null
                const cardItemId = cardLink?.item_id ?? ''
                const cardRoomId = cardLink?.room_id ?? cardLink?.web_rid ?? ''
                const cardOpenable = !!cardItemId || !!cardRoomId
                const cardTip = cardItemId
                  ? `https://www.douyin.com/video/${cardItemId}`
                  : cardLink?.web_rid
                    ? `https://live.douyin.com/${cardLink.web_rid}`
                    : ''
                const cardOpenLabel = cardItemId
                  ? t('im.msg.cardOpenParse')
                  : t('im.msg.cardOpenLive')
                const openCard = () => {
                  if (cardItemId) navigate(`/parse?itemId=${cardItemId}`)
                  else if (cardRoomId) navigate(`/live?room_id=${cardRoomId}`)
                }

                // ------- 系统/控制信令: 细弱中线, 不占气泡 -------
                if (isSystemShape && !known) {
                  return (
                    <div
                      key={m.server_message_id ?? `${i}`}
                      title={rowTitle(m)}
                      className="muted"
                      style={{ textAlign: 'center', fontSize: 11, marginBottom: 6, opacity: 0.7 }}
                    >
                      {systemLabel(p)}
                      {m.message_type !== null && m.message_type !== undefined && (
                        <span className="mono"> · #{m.message_type}</span>
                      )}
                      {m.status !== null && m.status !== undefined && m.status !== 0 && (
                        <Badge tone="warn">{t('im.thread.statusCode', { code: m.status })}</Badge>
                      )}
                    </div>
                  )
                }

                // ------- 气泡内容按 kind 分派 -------
                let body: ReactNode
                if (kind === 'image' || kind === 'sticker') {
                  body = (
                    <MediaImg
                      images={(p?.images ?? []).filter(Boolean)}
                      kind={kind}
                      note={p?.note}
                      msgType={m.message_type ?? null}
                    />
                  )
                  if (kind === 'sticker' && p?.text) {
                    body = (
                      <>
                        {body}
                        <div style={{ fontSize: 11.5, marginTop: 3 }} className="muted">
                          {p.text}
                        </div>
                      </>
                    )
                  }
                } else if (kind === 'card') {
                  body = cardOpenable ? (
                    <CardBodyOpenable
                      p={p ?? {}}
                      tip={cardTip}
                      openLabel={cardOpenLabel}
                      onOpen={openCard}
                    />
                  ) : (
                    <CardBody p={p ?? {}} />
                  )
                } else if (kind === 'audio') {
                  body = <AudioBody p={p ?? {}} />
                } else if (kind === 'unknown' && !(p?.text ?? '').trim()) {
                  body = showDetails ? (
                    <span style={{ fontSize: 12.5 }}>
                      <span className="mono">[message_type {String(m.message_type ?? '?')}]</span>
                      <span className="muted" style={{ fontSize: 11 }}> · {t('im.msg.unknownNote')}</span>
                    </span>
                  ) : (
                    <span className="muted" style={{ fontSize: 12.5 }}>{t('opsEx.msg.unsupported')}</span>
                  )
                } else {
                  // text (以及任何带 parsed.text 的可读内容): [名] 命中开映射
                  // 就渲染内联表情小图, 其余保持纯文本 (React 转义)。
                  body = (
                    <InlineEmojiText
                      text={(p?.text ?? m.content ?? '').trim()}
                      emojiList={p?.inline_emoji ?? null}
                      links={p?.links ?? null}
                    />
                  )
                }

                const avatarBox = (
                  <Avatar
                    url={self ? '' : peerAvatar}
                    name={self ? t('im.msg.selfName') : (peerName || sender || '?')}
                    size={34}
                  />
                )

                return (
                  <div
                    key={m.server_message_id ?? `${i}`}
                    title={showDetails ? rowTitle(m) : undefined}
                    style={{
                      display: 'flex',
                      gap: 8,
                      marginBottom: 6,
                      flexDirection: known && self ? 'row-reverse' : 'row',
                    }}
                  >
                    {known && avatarBox}
                    <div style={{ display: 'flex', flexDirection: 'column', maxWidth: '82%', minWidth: 60 }}>
                      <div
                        style={{
                          display: 'flex',
                          gap: 6,
                          alignItems: 'baseline',
                          fontSize: 11,
                          color: 'var(--fg3)',
                          marginBottom: 2,
                          justifyContent: known && self ? 'flex-end' : 'flex-start',
                        }}
                      >
                        {showDetails && !known && <Badge tone="warn">{t('im.thread.dirUnknown')}</Badge>}
                        {!known && dayChanged && ts !== null && (
                          <span className="muted">{stampTime(ts)}</span>
                        )}
                        {head && (
                          <span className="muted">
                            {!(known && self) && peerName && (
                              <span style={{ color: 'var(--fg2)' }} className="clamp-1">
                                {peerName} ·{' '}
                              </span>
                            )}
                            {ts !== null ? stampTime(ts) : '—'}
                          </span>
                        )}
                        {showDetails && m.status !== null && m.status !== undefined && m.status !== 0 && (
                          <Badge tone="warn">{t('im.thread.statusCode', { code: m.status })}</Badge>
                        )}
                      </div>
                      {kind === 'system' ? (
                        <div
                          className="muted"
                          style={{
                            fontSize: 11,
                            textAlign: known && self ? 'right' : 'left',
                            padding: '1px 4px',
                          }}
                        >
                          {systemLabel(p)}
                          {showDetails && m.message_type !== null && m.message_type !== undefined && (
                            <span className="mono"> · #{m.message_type}</span>
                          )}
                        </div>
                      ) : (
                        <div
                          style={{
                            padding: '6px 10px',
                            borderRadius: 8,
                            border: '1px solid var(--line)',
                            background: self ? 'var(--bg3)' : 'var(--bg)',
                            // 内容是**不可信外部数据**: 只按纯文本渲染, React 会自动转义,
                            // 绝不用 dangerouslySetInnerHTML。
                            whiteSpace: kind === 'text' ? 'pre-wrap' : 'normal',
                            wordBreak: 'break-word',
                            overflowWrap: 'anywhere',
                            display: 'inline-block',
                            maxWidth: '100%',
                          }}
                        >
                          {body}
                          {showDetails && kind !== 'unknown' && (
                            <span
                              className="mono muted"
                              style={{ fontSize: 9.5, opacity: 0.55, marginLeft: 8 }}
                              title={t('im.thread.rowTip', {
                                t: String(m.message_type ?? '?'),
                                id: String(m.server_message_id ?? '—'),
                                cid: String(m.conversation_id ?? '—'),
                              })}
                            >
                              #{String(m.message_type ?? '?')}
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
            {newBelow && (
              <button
                type="button"
                className="im-new-below-btn"
                onClick={scrollToBottom}
              >
                {t('im.thread.newBelow')}
              </button>
            )}
          </div>

          {/* 底部常驻多行私信输入框 */}
          <div className="im-composer">
            <textarea
              ref={textareaRef}
              rows={2}
              className="im-composer-input"
              value={draftText}
              onChange={(e) => {
                setDraftText(e.target.value)
                syncComposerHeight(e.currentTarget)
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault()
                  void handleSend()
                }
              }}
              placeholder={t('opsEx.msg.inputPh')}
              disabled={sending}
            />
            <div className="im-composer-foot">
              <div className="im-composer-meta">
                {props.realDmEnabled !== undefined && (
                  showDetails ? (
                    <span
                      className={`im-composer-gate ${props.realDmEnabled ? 'is-open' : 'is-blocked'}`}
                      title={
                        props.realDmEnabled
                          ? t('opsEx.msg.gateOpenTip')
                          : ((props.blockedReasons ?? []).join('; ') || t('opsEx.msg.gateBlockedTip'))
                      }
                    >
                      {props.realDmEnabled
                        ? `${t('opsEx.msg.gateReady')}${props.transportLabel ? ` · ${props.transportLabel}` : ''}`
                        : t('opsEx.msg.gateBlocked')}
                    </span>
                  ) : (
                    <span className={`im-composer-gate ${props.realDmEnabled ? 'is-open' : 'is-blocked'}`}>
                      {props.realDmEnabled ? t('opsEx.msg.simpleReady') : t('opsEx.msg.simplePaused')}
                    </span>
                  )
                )}
                {showDetails ? (
                  <span
                    className="im-composer-hint"
                    title={`${t('im.thread.note1')}\n${t('im.thread.note2')}`}
                  >
                    {t('opsEx.msg.enterHint')}
                  </span>
                ) : (
                  <span className="im-composer-hint">
                    {props.realDmEnabled === undefined ? t('opsEx.msg.enterHint') : t('opsEx.msg.shiftEnterHint')}
                  </span>
                )}
              </div>
              <div className="im-composer-actions">
                <Button
                  kind="primary"
                  size="sm"
                  busy={sending}
                  disabled={!draftText.trim() || sending}
                  onClick={() => void handleSend()}
                >
                  {t('opsEx.msg.sendBtn')}
                </Button>
              </div>
            </div>
          </div>
        </>
      )}
    </Async>
  )
}
