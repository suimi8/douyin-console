import { t, useLang } from '../i18n'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Badge, Empty, fmtTime } from './ui'
import type { DanmakuItem } from '../types'

interface Row {
  key: string
  nickname: string
  content: string
  ts: string
  gift: string
}

const DEFAULT_MAX = 200

function giftLabel(g: unknown): string {
  if (typeof g === 'string') return g
  if (g && typeof g === 'object') {
    const o = g as Record<string, unknown>
    const name = o.gift_name ?? o.name ?? o.title
    if (typeof name === 'string' && name) return name
  }
  return ''
}

function rowKey(it: DanmakuItem): string {
  // 不能带下标: 每轮窗口会滑动, 同一条弹幕下标会变, 带下标就等于没去重。
  return `${String(it.ts ?? it.create_time ?? '')}|${String(it.nickname ?? '')}|${String(it.content ?? '')}`
}

function toRow(it: DanmakuItem): Row {
  const nick =
    (typeof it.nickname === 'string' && it.nickname ? it.nickname : '') ||
    (typeof it.user_id === 'string' ? it.user_id : '')
  const content = typeof it.content === 'string' ? it.content : ''
  const ts = it.ts ?? it.create_time ?? ''
  return {
    key: rowKey(it),
    nickname: nick || t('liveStd.k0014'),
    content,
    ts: ts === '' || ts === null || ts === undefined ? '' : fmtTime(ts),
    gift: giftLabel(it.gift),
  }
}

/**
 * 弹幕流。内部自己累积去重, 上层只要把每一轮拉到的 messages 丢进来。
 * 硬上限 200 条 (新的在前), 否则长时间挂页面会把内存吃光。
 * 弹幕内容是不可信外部数据, 只按纯文本渲染, 绝不走 innerHTML。
 */
export default function DanmakuStream(props: {
  messages: DanmakuItem[]
  max?: number
  emptyLabel?: string
}) {
  useLang()
  const max = props.max ?? DEFAULT_MAX
  const [rows, setRows] = useState<Row[]>([])
  const seen = useRef<Set<string>>(new Set())
  const lastRef = useRef<DanmakuItem[] | null>(null)

  useEffect(() => {
    const incoming = props.messages
    if (!incoming.length || incoming === lastRef.current) return
    lastRef.current = incoming
    const fresh: Row[] = []
    for (const it of incoming) {
      const k = rowKey(it)
      if (seen.current.has(k)) continue
      seen.current.add(k)
      fresh.push(toRow(it))
    }
    if (!fresh.length) return
    fresh.reverse() // 后端按时间正序返回, 新的要排在最前
    setRows((prev) => [...fresh, ...prev].slice(0, max))
  }, [props.messages, max])

  // seen 只保留当前在窗口内的 key, 否则长时间运行会无限增长。
  useEffect(() => {
    const keep = new Set(rows.map((r) => r.key))
    for (const k of Array.from(seen.current)) if (!keep.has(k)) seen.current.delete(k)
  }, [rows])

  const count = useMemo(() => rows.length, [rows])
  if (!count) return <Empty label={props.emptyLabel ?? t('liveStd.k0013')} hint={t('liveStd.k0012')} />

  return (
    <div>
      <div className="muted hint" style={{ marginBottom: 6 }}>
        {t('liveStd.k0011')} {count} {t('liveStd.k0010')} {max}{t('liveStd.k0009')}
      </div>
      <ul style={{ listStyle: 'none', margin: 0, padding: 0, maxHeight: 340, overflowY: 'auto' }}>
        {rows.map((r) => (
          <li
            key={r.key}
            style={{ padding: '3px 0', borderBottom: '1px solid #20252f', fontSize: 13 }}
          >
            <span className="muted hint" style={{ marginRight: 6 }}>
              {r.ts}
            </span>
            <Badge tone="info">{r.nickname}</Badge>
            {r.gift && (
              <span style={{ margin: '0 6px' }}>
                <Badge tone="warn">{t('liveStd.k0008')} {r.gift}</Badge>
              </span>
            )}
            <span>{r.content}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}