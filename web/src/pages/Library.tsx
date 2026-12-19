import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, getConsoleToken, useAction, useQuery } from '../api'
import { downloadFileToLocal } from '../utils/download'
import { useAccount } from '../AccountContext'
import { hasKey, t, useLang } from '../i18n'
import PageSettings from '../components/settings/PageSettings'
import { HelpTipPopover } from '../components/HelpTip'
import {
  Async,
  Badge,
  Button,
  Card,
  CopyButton,
  Empty,
  Field,
  Input,
  Mono,
  Page,
  Row,
  Select,
  Stack,
  StatRow,
  StatTile,
  Table,
  Tabs,
  fmtNum,
  fmtTime,
} from '../components/ui'

/**
 * 本地资料库：把解析/批量采集拿到的数据按类别存进本地 SQLite，
 * 便于跨重启浏览、单条导出、整库迁移（导出/导入 JSON）。
 *
 * 端点：
 *   GET  /api/library?kind=&q=&user=&hours=&limit=20&offset=
 *        → {items, total, count, by_kind, db_path, db_bytes}
 *   GET  /api/library/stats
 *   GET  /api/library/export?kind=
 *   POST /api/library/import
 *   DELETE /api/library/{id}
 *   POST /api/download  (kind=video/cover/audio, category=library)
 *
 * 分页在服务端做：每页 20 条，offset=(page-1)*20；筛选条件一变就回到第 1 页。
 */

interface LibRow {
  id: number
  kind: string
  item_id: string
  title?: string
  payload?: Record<string, unknown>
  source?: string
  created_at?: number
  updated_at?: number
}

interface LibResp {
  count?: number
  items?: LibRow[]
  /** 当前筛选条件下的总条数。 */
  total?: number
  /**
   * 兼容后端若把「筛选后总数」单独命名的情况；
   * 现在的 /api/library 里 `total` 会被 library_stats() 的全局 total 覆盖，
   * 见 _work/agent_notes/V1_discover_library.md。
   */
  filtered_total?: number
  by_kind?: Record<string, number>
  db_path?: string
  db_bytes?: number
}

function kindLabel(k: string): string {
  const key = `lib.kind.${k}`
  return hasKey(key) ? t(key) : k
}

const KINDS = ['', 'video', 'image_text', 'user', 'post', 'favorite', 'mix']

const PAGE_SIZE = 20

type Hours = '0' | '24' | '168' | '720'

function hoursOptions(): { value: Hours; label: string }[] {
  return [
    { value: '0', label: t('lib.hours.all') },
    { value: '24', label: t('lib.hours.d1') },
    { value: '168', label: t('lib.hours.d7') },
    { value: '720', label: t('lib.hours.d30') },
  ]
}

export default function Library() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const { activeAccountId: accountId } = useAccount()
  // 页面内子分类导航（纯布局分区）。
  const [sec, setSec] = useState<'records' | 'overview'>('records')
  const nav = useNavigate()
  const [kind, setKind] = useState('')
  const [q, setQ] = useState('')
  const [submittedQ, setSubmittedQ] = useState('')
  const [user, setUser] = useState('')
  const [submittedUser, setSubmittedUser] = useState('')
  const [hours, setHours] = useState<Hours>('0')
  const [page, setPage] = useState(1)
  const [busyId, setBusyId] = useState<number | null>(null)
  /** 任务 9: 点选集合(本页) + 批量删除/清空 */
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [msg, setMsg] = useState('')
  const fileRef = useRef<HTMLInputElement | null>(null)

  const qy = useQuery(
    () =>
      api.get<LibResp>('/api/library', {
        kind: kind || undefined,
        q: submittedQ || undefined,
        user: submittedUser || undefined,
        hours: Number(hours),
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
        account_id: accountId || undefined,
      }),
    [kind, submittedQ, submittedUser, hours, page, accountId],
  )

  const rows = qy.data?.items || []
  const byKind = qy.data?.by_kind || {}
  // 全库条数：by_kind 是全局统计，sum 出来最可靠（缺字段时退回 total）。
  const allTotal =
    Object.values(byKind).reduce((s, n) => s + (Number(n) || 0), 0) || (qy.data?.total ?? 0)
  const total = qy.data?.filtered_total ?? qy.data?.total ?? rows.length
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const filtered =
    kind !== '' || submittedQ !== '' || submittedUser !== '' || hours !== '0'

  // 删掉本页最后一条 / 后端条数变少时，把页码收回有效范围，避免停在空页。
  useEffect(() => {
    if (qy.data && page > pages) setPage(pages)
  }, [qy.data, page, pages])

  // 换页/换筛选后清空点选, 避免「已选条目已不在本页」的隐形选择。
  useEffect(() => {
    setSelected(new Set())
  }, [page, kind, submittedQ, submittedUser, hours])

  const del = useAction(async (id: number) => {
    setBusyId(id)
    try {
      await api.del(`/api/library/${id}`)
      qy.reload()
    } finally {
      setBusyId(null)
    }
  })

  /** 批量删除/清空: ids=点选, kind+confirm=清空类别, confirm=清空全部 */
  const bulk = useAction(async (body: Record<string, unknown>) => {
    const r = await api.post<{ deleted?: number }>(
      '/api/library/clear',
      body,
      undefined,
      30000,
    )
    const deleted = r.deleted ?? 0
    setMsg(deleted > 0 ? t('lib.msg.deleted', { n: deleted }) : t('lib.msg.delete_none'))
    setSelected(new Set())
    qy.reload()
    return r
  })

  const download = useAction(async (row: LibRow) => {
    const r = await api.post<{ dir?: string; files?: { file?: string; bytes?: number }[] }>(
      '/api/download',
      { aweme_id: row.item_id, kind: 'video', category: 'library' },
    )
    for (const item of (r.files || [])) {
      if (item.file) {
        downloadFileToLocal('library', item.file)
      }
    }
    setMsg(t('opsEx.lib.downloadOk'))
    return r
  })

  const exportAll = async () => {
    setMsg('')
    const token = getConsoleToken()
    const qs = new URLSearchParams()
    if (kind) qs.set('kind', kind)
    if (accountId) qs.set('account_id', accountId)
    const res = await fetch(
      `/api/library/export${qs.toString() ? `?${qs.toString()}` : ''}`,
      { headers: token ? { 'X-Console-Token': token } : {} },
    )
    if (!res.ok) {
      setMsg(t('lib.msg.export_failed', { err: (await res.text()).slice(0, 120) }))
      return
    }
    const blob = await res.blob()
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = 'douyin_library.json'
    a.click()
    URL.revokeObjectURL(a.href)
    setMsg(t('lib.msg.exported'))
  }

  const doImport = async (f: File) => {
    setMsg('')
    try {
      const text = await f.text()
      const obj = JSON.parse(text)
      const r = await api.post<{ imported?: number }>('/api/library/import', {
        items: obj.items || [],
      })
      setMsg(t('lib.msg.imported', { n: r.imported ?? 0 }))
      qy.reload()
    } catch (e) {
      setMsg(t('lib.msg.import_failed', { err: String(e).slice(0, 160) }))
    }
  }

  const applyFilters = () => {
    setSubmittedQ(q.trim())
    setSubmittedUser(user.trim())
    setPage(1)
  }

  const resetFilters = () => {
    setKind('')
    setQ('')
    setSubmittedQ('')
    setUser('')
    setSubmittedUser('')
    setHours('0')
    setPage(1)
  }

  return (
    <Page
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span>{t('lib.title')}</span>
            <HelpTipPopover size="md" title={t('opsEx.lib.helpTitle')} content={t('lib.desc')} />
          </span>
        }

        actions={
          <>
            <PageSettings prefixes={['retention.']} />
            <Button size="sm" onClick={() => void exportAll()}>
              {t('lib.btn.export')}
            </Button>
            <Button size="sm" kind="ghost" onClick={() => fileRef.current?.click()}>
              {t('lib.btn.import')}
            </Button>
            <input
              ref={fileRef}
              type="file"
              accept="application/json,.json"
              style={{ display: 'none' }}
              onChange={(e) => {
                const f = e.target.files?.[0]
                if (f) void doImport(f)
                e.target.value = ''
              }}
            />
          </>
        }
      >
      <Stack gap={10}>
      {/* 页面内子分类导航（纯布局分区；下面卡片内的 Tabs 仍是类别筛选，两者不冲突） */}
      <div className="subnav" role="tablist">
        {(
          [
            ['records', t('lib.nav.records')],
            ['overview', t('lib.nav.overview')],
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

      {sec === 'overview' && (
      <Card
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <span>{t('lib.nav.overview')}</span>
            <HelpTipPopover
              size="sm"
              title={t('opsEx.lib.dbInfoTitle')}
              content={t('lib.db_info', { path: qy.data?.db_path || '—', bytes: fmtNum(qy.data?.db_bytes || 0) })}
            />
          </span>
        }

      >
        <StatRow min={150}>
          <StatTile label={t('lib.stat.total')} value={allTotal} />
          {KINDS.filter(Boolean).map((k) => (
            <StatTile key={k} label={kindLabel(k)} value={byKind[k] ?? 0} />
          ))}
        </StatRow>
        {msg ? <div className="muted hint">{msg}</div> : null}
      </Card>
      )}

      {sec === 'records' && (
      <Card
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <span>{t('lib.nav.records')}</span>
            <HelpTipPopover
              size="sm"
              title={t('opsEx.lib.searchTipTitle')}
              items={[
                t('lib.records_subtitle', { size: PAGE_SIZE, total }),
                t('lib.field.search_hint'),
                t('lib.field.user_hint'),
              ]}
            />
          </span>
        }

        actions={
          <Row gap={8}>
            <Button size="sm" kind="ghost" onClick={() => qy.reload()}>
              {t('lib.btn.refresh')}
            </Button>
            <Button
              size="sm"
              kind="ghost"
              disabled={rows.length === 0 || selected.size === rows.length}
              onClick={() => setSelected(new Set(rows.map((r) => r.id)))}
            >
              {t('lib.btn.select_page')}
            </Button>
            <Button
              size="sm"
              kind="ghost"
              disabled={selected.size === 0}
              busy={bulk.busy}
              onClick={() => void bulk.run({ ids: [...selected] })}
            >
              {t('lib.btn.del_selected', { n: selected.size })}
            </Button>
            {kind !== '' ? (
              <Button
                size="sm"
                kind="ghost"
                disabled={!(byKind[kind] ?? 0)}
                onClick={() => {
                  if (!window.confirm(t('lib.confirm.clear_kind', { kind: kindLabel(kind), n: byKind[kind] ?? 0 }))) return
                  void bulk.run({ kind, confirm: true })
                }}
              >
                {t('lib.btn.clear_kind')}
              </Button>
            ) : null}
            <Button
              size="sm"
              kind="danger"
              disabled={!allTotal}
              onClick={() => {
                if (!window.confirm(t('lib.confirm.clear_all', { n: allTotal }))) return
                void bulk.run({ confirm: true })
              }}
            >
              {t('lib.btn.clear_all')}
            </Button>
          </Row>
        }
      >
        <Stack gap={10}>
          <Tabs
            active={kind}
            onChange={(k) => {
              setKind(k)
              setPage(1)
            }}
            tabs={[
              { key: '', label: t('lib.filter.all'), count: allTotal },
              ...KINDS.filter(Boolean).map((k) => ({
                key: k,
                label: kindLabel(k),
                count: byKind[k] ?? 0,
              })),
            ]}
          />

          <form
            onSubmit={(e) => {
              e.preventDefault()
              applyFilters()
            }}
          >
            <div className="hstack" style={{ gap: 10, alignItems: 'flex-start' }}>
              <div style={{ flex: '0 1 300px', minWidth: 200 }}>
                <Field label={t('lib.field.search')}>
                  <Input value={q} onChange={setQ} placeholder={t('lib.ph.search')} />
                </Field>
              </div>
              <div style={{ flex: '0 1 240px', minWidth: 180 }}>
                <Field label={t('lib.field.user')}>
                  <Input value={user} onChange={setUser} placeholder={t('lib.ph.user')} />
                </Field>
              </div>
              <div style={{ flex: '0 0 150px' }}>
                <Field label={t('lib.field.time')}>
                  <Select
                    value={hours}
                    onChange={(v) => {
                      setHours(v)
                      setPage(1)
                    }}
                    options={hoursOptions()}
                  />
                </Field>
              </div>
              <div className="field" style={{ flex: '0 0 auto' }}>
                <span className="field-lb" aria-hidden="true">&nbsp;</span>
                <div className="hstack" style={{ gap: 6 }}>
                  <Button size="sm" kind="primary" type="submit">
                    {t('lib.btn.apply_filters')}
                  </Button>
                  <Button size="sm" kind="ghost" disabled={!filtered} onClick={resetFilters}>
                    {t('lib.btn.reset')}
                  </Button>
                </div>
              </div>
            </div>
          </form>
        </Stack>

        <Async loading={qy.loading} error={qy.error} data={qy.data} onRetry={qy.reload}>
          {(d) => {
            const list = d.items || []
            if (!list.length)
              return filtered ? (
                <Empty label={t('lib.empty.filtered')} hint={t('lib.empty.filtered_hint')} />
              ) : (
                <Empty label={t('lib.empty.none')} hint={t('lib.empty.none_hint')} />
              )
            return (
              <Table
                rows={list}
                rowKey={(r) => String(r.id)}
                columns={[
                  {
                    key: 'sel',
                    label: t('lib.col.sel'),
                    width: 40,
                    shrink: true,
                    render: (r) => (
                      <input
                        type="checkbox"
                        checked={selected.has(r.id)}
                        onChange={(e) => {
                          const next = new Set(selected)
                          if (e.target.checked) next.add(r.id)
                          else next.delete(r.id)
                          setSelected(next)
                        }}
                      />
                    ),
                  },
                  {
                    key: 'kind',
                    label: t('lib.col.kind'),
                    width: 80,
                    shrink: true,
                    render: (r) => <Badge tone="neutral">{kindLabel(r.kind)}</Badge>,
                  },
                  {
                    key: 'title',
                    label: t('lib.col.title'),
                    clip: 46,
                    render: (r) => {
                      const titleText = r.title || t('lib.no_title')
                      return (
                        <div style={{ minWidth: 0, maxWidth: '100%', paddingRight: 12 }}>
                          <div
                            title={titleText}
                            style={{
                              fontSize: 13,
                              overflow: 'hidden',
                              textOverflow: 'ellipsis',
                              whiteSpace: 'nowrap',
                            }}
                          >
                            {titleText}
                          </div>
                          <div
                            className="muted hint"
                            title={r.item_id}
                            style={{
                              overflow: 'hidden',
                              textOverflow: 'ellipsis',
                              whiteSpace: 'nowrap',
                            }}
                          >
                            <Mono>{r.item_id}</Mono>
                          </div>
                        </div>
                      )
                    },
                  },
                  {
                    key: 'source',
                    label: t('lib.col.source'),
                    width: 96,
                    shrink: true,
                    render: (r) => r.source || '—',
                  },
                  {
                    key: 'time',
                    label: t('lib.col.updated_at'),
                    width: 142,
                    shrink: true,
                    render: (r) => (
                      <span className="muted" style={{ fontSize: 12, whiteSpace: 'nowrap' }}>
                        {fmtTime(r.updated_at)}
                      </span>
                    ),
                  },
                  {
                    key: 'act',
                    label: '',
                    width: 192,
                    shrink: true,
                    render: (r) => (
                      <Row gap={4}>
                        {r.kind === 'video' || r.kind === 'image_text' || r.kind === 'post' ? (
                          <Button
                            size="sm"
                            kind="ghost"
                            onClick={() => nav('/parse', { state: { aweme_id: r.item_id } })}
                          >
                            {t('lib.btn.parse')}
                          </Button>
                        ) : null}
                        {r.kind === 'video' || r.kind === 'post' ? (
                          <Button
                            size="sm"
                            kind="ghost"
                            busy={download.busy}
                            onClick={() => void download.run(r)}
                          >
                            {t('lib.btn.download')}
                          </Button>
                        ) : null}
                        <CopyButton text={r.item_id} label={t('lib.btn.copy_id')} />
                        <Button
                          size="sm"
                          kind="ghost"
                          busy={busyId === r.id}
                          onClick={() => void del.run(r.id)}
                        >
                          {t('lib.btn.delete')}
                        </Button>
                      </Row>
                    ),
                  },
                ]}
              />
            )
          }}
        </Async>

        <div
          className="hstack"
          style={{ gap: 10, marginTop: 12, justifyContent: 'center' }}
        >
          <Button size="sm" kind="ghost" disabled={page <= 1} onClick={() => setPage((p) => Math.max(1, p - 1))}>
            {t('lib.btn.prev')}
          </Button>
          <span className="muted hint">
            {t('lib.pager', { page, pages, total })}
          </span>
          <Button
            size="sm"
            kind="ghost"
            disabled={page >= pages}
            onClick={() => setPage((p) => Math.min(pages, p + 1))}
          >
            {t('lib.btn.next')}
          </Button>
        </div>

        {msg ? <div className="muted hint">{msg}</div> : null}
        {download.error ? (
          <div className="muted hint">
            {t('lib.msg.download_failed', { err: String(download.error).slice(0, 140) })}
          </div>
        ) : null}
        {del.error ? (
          <div className="muted hint">
            {t('lib.msg.delete_failed', { err: String(del.error).slice(0, 140) })}
          </div>
        ) : null}
      </Card>
      )}
      </Stack>
    </Page>
  )
}
