import { useMemo, useState } from 'react'
import { Async, Badge, Empty, Input, ago } from './ui'
import { t, useLang } from '../i18n'

/**
 * 会话行 = console/store.py 的 im_conversations 表原始行 (SELECT c.*)。
 * nickname / avatar 由同步流程自动回填 (resolve_peers + im_conversations 表
 * 的容量), 缺失时降级显示 uid, 不伪造。
 */
export interface ImConvRow {
  account_id?: string
  conversation_id?: string
  peer_uid?: string | null
  peer_sec_uid?: string | null
  conversation_short_id?: number | null
  conv_type?: number | null
  ext?: string | null
  create_time?: number | null
  update_time?: number | null
  synced_at?: number | null
  /** 后端聚合：该会话最新消息时间（秒）。列表排序/显示都用它。 */
  last_active_at?: number | null
  msg_count?: number | null
  nickname?: string | null
  avatar?: string | null
  unread_count?: number | null
  /** 置顶（服务端 #51 或控制台本地设置）。 */
  pinned?: number | boolean | null
  /** 置顶时间（秒）。 */
  pinned_at?: number | null
  muted?: number | boolean | null
  favorite?: number | boolean | null
}

/** 从 /api/im/messages 聚合出来的"最后一条消息"预览, 用于列表摘要。 */
export interface ImMsgSummary {
  text: string
  at: number | null
  count: number
}

/**
 * conversation_id 形如 `0:1:<selfUid>:<peerUid>` (im.py::conversation_id),
 * 但实测样本也见过 `1:<self>:<peer>` (IM_FINDINGS.md), 所以按倒数第二/一段取,
 * 不去数前缀个数。
 */
export function parseConvId(cid: string | null | undefined, selfUid?: string): {
  self: string
  peer: string
} {
  const parts = String(cid ?? '')
    .split(':')
    .map((s) => s.trim())
  if (!parts.length) return { self: '', peer: '' }
  if (parts.length >= 4 && parts[0] === '0' && parts[1] === '1') {
    const a = parts[2]
    const b = parts[3]
    if (selfUid) {
      if (a === selfUid) return { self: a, peer: b }
      if (b === selfUid) return { self: b, peer: a }
    }
  }
  return {
    self: parts.length >= 2 ? parts[parts.length - 2] : '',
    peer: parts[parts.length - 1] ?? '',
  }
}

/** 后端没给昵称时用 peer_uid, 再退到 session id。 */
export function convTitle(c: ImConvRow, selfUid?: string): string {
  const n = (c.nickname ?? '').trim()
  if (n) return n
  if (Number(c.conv_type) === 2) {
    return t('opsEx.conv.groupPrefix', { id: String(c.conversation_short_id || c.conversation_id || '') }).trim()
  }
  const ids = parseConvId(c.conversation_id, selfUid)
  // 0:1:<self>:<self> 是账号和自己/系统会话，显示 uid 只会让人误以为是陌生人。
  if (ids.self && ids.peer && ids.self === ids.peer) return t('im.conv.self')
  const p = (c.peer_uid ?? '').trim() || (selfUid && ids.peer === selfUid ? ids.self : ids.peer)
  if (p && (!selfUid || p !== selfUid)) return p
  return c.conversation_id || t('im.conv.unknown')
}

const AVATAR_KEYS = ['avatar', 'avatar_url', 'avatar_thumb', 'avatar_lq'] as const

/** 外部图片 URL: 只放行 http/https 与协议相对地址。 */
export function safeImageUrl(v: unknown): string {
  if (typeof v !== 'string') return ''
  const s = v.trim()
  if (!s) return ''
  if (/^https?:\/\//i.test(s)) return s
  if (s.startsWith('//')) return 'https:' + s
  return ''
}

/** 头像来自外部, 只放行 http/https 与协议相对地址。 */
function avatarUrl(c: ImConvRow): string {
  const bag = c as Record<string, unknown>
  for (const k of AVATAR_KEYS) {
    const hit = safeImageUrl(bag[k])
    if (hit) return hit
  }
  return ''
}

/** 圆形头像: 有 URL 就渲染 <img> (懒加载、失败降级), 没有就用首字母占位。 */
export function Avatar(props: { url: string; name: string; size: number }) {
  const [broken, setBroken] = useState(false)
  const box = {
    width: props.size,
    height: props.size,
    minWidth: props.size,
    borderRadius: '50%',
    overflow: 'hidden',
    background: 'var(--bg3)',
    border: '1px solid var(--line)',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    color: 'var(--fg2)',
    fontSize: Math.round(props.size * 0.45),
  } as const
  if (props.url && !broken) {
    return (
      <img
        src={props.url}
        alt=""
        aria-hidden
        // 外部图: 不带 referrer 防止把会话 id 泄给第三方, 懒加载, 失败降级。
        referrerPolicy="no-referrer"
        loading="lazy"
        decoding="async"
        onError={() => setBroken(true)}
        style={{ ...box, objectFit: 'cover', display: 'block' }}
      />
    )
  }
  return <div style={box}>{Array.from(props.name || '?')[0] ?? '?'}</div>
}

function Badge0(props: { n: unknown }) {
  const n = typeof props.n === 'number' ? props.n : Number(props.n)
  if (!Number.isFinite(n) || n <= 0) return null
  return <Badge tone="info">{n}</Badge>
}

/** 最近活跃时间（秒）。和后端 last_active_at 的优先级保持一致。 */
function lastActive(c: ImConvRow): number {
  const v = c.last_active_at ?? c.update_time ?? c.create_time ?? c.synced_at
  const n = typeof v === 'number' ? v : Number(v ?? 0)
  return Number.isFinite(n) ? n : 0
}

export default function ConversationList(props: {
  conversations: ImConvRow[]
  selectedId: string
  onSelect: (c: ImConvRow) => void
  summaries: Record<string, ImMsgSummary>
  search: string
  onSearch: (v: string) => void
  loading: boolean
  error: unknown
  onRetry: () => void
  onTogglePin?: (c: ImConvRow, pinned: boolean) => void
  onDelete?: (c: ImConvRow) => void
}) {
  const [lang] = useLang()
  const rows = props.conversations

  // R6+ 缺陷修复: 本库有空闲会话时, /conversations 接口临时失败不应把快照列表
  // 整个换成 ErrorBox (那样用户连自己刚同步过的会话都看不见了)。
  // error + 有快照 → 顶部给一条醒目的失败提示 (带重试), 幼行列表照常渲染;
  // error + 无快照 才按老行为整块 ErrorBox。
  const stale = props.error != null && rows.length > 0

  // 置顶优先，其次最近活跃倒序；原始下标兜底保证同键稳定。
  const sorted = useMemo(() => {
    return rows
      .map((c, index) => ({
        c,
        index,
        pinned: c.pinned ? 1 : 0,
        active: lastActive(c),
      }))
      .sort((a, b) =>
        b.pinned - a.pinned ||
        b.active - a.active ||
        a.index - b.index,
      )
      .map((x) => x.c)
  }, [rows])

  const shown = useMemo(() => {
    const q = props.search.trim().toLowerCase()
    if (!q) return sorted
    return sorted.filter((c) => {
      const hay = [
        convTitle(c),
        c.conversation_id ?? '',
        c.peer_uid ?? '',
        c.peer_sec_uid ?? '',
        String(c.conversation_short_id ?? ''),
      ]
        .join(' ')
        .toLowerCase()
      return hay.includes(q)
    })
  }, [sorted, props.search, lang])

  return (
    <>
      <div style={{ padding: '0 0 8px' }}>
        <Input
          value={props.search}
          onChange={props.onSearch}
          placeholder={t('im.conv.searchPlaceholder')}
        />
      </div>
      {stale && (
        <div className="conv-pin-err" role="alert" style={{ marginBottom: 8 }}>
          {t('im.conv.cachedFail')}
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            style={{ marginLeft: 10 }}
            onClick={props.onRetry}
          >
            {t('common.retry')}
          </button>
        </div>
      )}
      <Async
        loading={props.loading && !stale}
        error={stale ? null : props.error}
        data={rows}
        onRetry={props.onRetry}
        empty={rows.length === 0}
        emptyLabel={t('im.conv.emptyLocal')}
      >
        {() => (
          <div className="scroll" style={{ maxHeight: '58vh' }}>
            {shown.length === 0 ? (
              <Empty label={t('im.conv.emptyMatch')} hint={t('im.conv.emptyMatchHint')} />
            ) : (
              shown.map((c) => {
                const cid = c.conversation_id ?? ''
                const sel = !!cid && cid === props.selectedId
                const sum = props.summaries[cid]
                const peer = parseConvId(cid).peer
                const isPinned = !!c.pinned
                const isMuted = !!c.muted
                return (
                  <div
                    key={cid || `${c.peer_uid ?? ''}-${c.synced_at ?? 0}`}
                    onClick={() => props.onSelect(c)}
                    className={`conv-row${isPinned ? ' pinned' : ''}${
                      sel ? ' selected' : ''}`}
                    title={`${cid}\npeer ${peer || '?'} · short_id ${
                      c.conversation_short_id ?? '—'}`}
                  >
                    <Avatar url={avatarUrl(c)} name={convTitle(c)} size={34} />
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div className="conv-topline">
                        <div className="conv-name">
                          <span className="clamp-1 conv-title" title={convTitle(c)}>
                            {convTitle(c)}
                          </span>
                          <span className="conv-badges">
                            {isPinned && (
                              <span className="conv-badge pinned">{t('im.conv.pinned')}</span>
                            )}
                            {Number(c.conv_type) === 2 && (
                              <span className="conv-badge muted">{t('im.conv.groupBadge')}</span>
                            )}
                            {isMuted && (
                              <span className="conv-badge muted">{t('im.conv.muted')}</span>
                            )}
                          </span>
                        </div>
                        <span className="muted conv-time">
                          {ago(c.last_active_at ?? c.update_time ?? c.create_time
                            ?? c.synced_at ?? null)}
                        </span>
                      </div>
                      <div className="muted clamp-1 conv-summary">
                        {sum?.text ? sum.text : t('im.conv.noSummary')}
                      </div>
                    </div>
                    <div className="conv-actions">
                      <Badge0 n={c.unread_count} />
                      <button
                        type="button"
                        className="conv-pin"
                        aria-label={t('im.btn.delete')}
                        title={t('im.btn.delete')}
                        onClick={(event) => {
                          event.stopPropagation()
                          props.onDelete?.(c)
                        }}
                      >
                        🗑
                      </button>
                      <button
                        type="button"
                        className={`conv-pin${isPinned ? ' on' : ''}`}
                        aria-pressed={isPinned}
                        aria-label={t(isPinned ? 'im.conv.unpin' : 'im.conv.pin')}
                        title={t(isPinned ? 'im.conv.unpin' : 'im.conv.pin')}
                        onClick={(event) => {
                          event.stopPropagation()
                          props.onTogglePin?.(c, !isPinned)
                        }}
                      >
                        📌
                      </button>
                    </div>
                  </div>
                )
              })
            )}
          </div>
        )}
      </Async>
    </>
  )
}