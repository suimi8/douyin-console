// 我的内容：当前登录账号的 作品 / 日常 / 推荐 / 收藏 / 喜欢 / 足迹。
//
// 后端: GET /api/me/identity + GET /api/me/content?kind=...
// 全部按当前账号隔离 (api.ts 会自动注入 account_id, 这里仍显式传一份便于阅读)。
import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, useQuery } from '../api'
import { useAccount } from '../AccountContext'
import { t, useLang } from '../i18n'
import PageSettings from '../components/settings/PageSettings'
import { toast } from '../components/Toast'
import { HelpTipPopover } from '../components/HelpTip'
import {
  Async,
  Badge,
  Button,
  Card,
  CopyButton,
  Empty,
  Grid,
  Mono,
  Page,
  Row,
  Stack,
  Tabs,
  ago,
  fmtNum,
} from '../components/ui'

type MeKind = 'posts' | 'daily' | 'recommend' | 'favorites' | 'likes' | 'history'

interface MeIdentity {
  uid?: string
  sec_uid?: string
  nickname?: string
  avatar?: string
  aweme_count?: number
  follower_count?: number
  following_count?: number
  collect_count?: number
  watchlater_count?: number
}

interface MeIdentityResp {
  ok?: boolean
  account_id?: string
  profile?: MeIdentity
  collect_count?: number
  watchlater_count?: number
  status_code?: number
  status_msg?: string
  hint?: string
}

interface SlimStats {
  digg_count?: number
  comment_count?: number
  share_count?: number
  collect_count?: number
  play_count?: number
  download_count?: number
  forward_count?: number
}

interface SlimAweme {
  aweme_id?: string
  kind?: string
  desc?: string
  create_time?: number
  duration_ms?: number
  author?: { uid?: string; sec_uid?: string; nickname?: string }
  stats?: SlimStats
  image_count?: number
  cover?: string
  share_url?: string
  history_time?: number
}

interface MeContentResp {
  ok?: boolean
  kind?: string
  identity?: MeIdentity
  count?: number
  items?: SlimAweme[]
  pages?: number
  done?: boolean
  unsupported?: boolean
  cached?: boolean
  hint?: string
  error?: string
  reason_code?: string
  status_code?: number
  status_msg?: string
  signed?: boolean
  rounds?: number
}

const TABS: { key: MeKind; label: string }[] = [
  { key: 'posts', label: 'me.tab.posts' },
  { key: 'daily', label: 'me.tab.daily' },
  { key: 'recommend', label: 'me.tab.recommend' },
  { key: 'favorites', label: 'me.tab.favorites' },
  { key: 'likes', label: 'me.tab.likes' },
  { key: 'history', label: 'me.tab.history' },
]

const EMPTY_KEY: Record<MeKind, string> = {
  posts: 'me.empty.posts',
  daily: 'me.empty.daily',
  recommend: 'me.empty.recommend',
  favorites: 'me.empty.favorites',
  likes: 'me.empty.likes',
  history: 'me.empty.history',
}

function emptyHint(kind: MeKind, d: MeContentResp): string {
  if (kind === 'daily') return d.hint || t('me.hint.daily')
  if (kind === 'favorites') return d.hint || d.status_msg || t('me.hint.favorites')
  if (kind === 'likes') return d.hint || d.status_msg || t('me.empty.hint')
  if (kind === 'history') return d.hint || d.status_msg || t('me.hint.history')
  return d.hint || d.status_msg || t('me.empty.hint')
}

/** 毫秒时长 -> m:ss。 */
function fmtDuration(ms?: number): string {
  const total = Math.round((ms ?? 0) / 1000)
  if (!total) return ''
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

function WorkCard(props: {
  item: SlimAweme
  onParse: (id: string) => void
  onCommentAI: () => void
}) {
  const a = props.item
  const id = a.aweme_id ? String(a.aweme_id) : ''
  const images = a.image_count ?? 0
  const isImage = a.kind === 'image_text' || images > 0
  const s = a.stats ?? {}
  const dur = fmtDuration(a.duration_ms)

  return (
    <div
      className="card"
      style={{ padding: 10, display: 'flex', flexDirection: 'column', gap: 8 }}
    >
      <div
        style={{
          position: 'relative',
          width: '100%',
          aspectRatio: '3 / 4',
          background: 'var(--bg-3, var(--bg3))',
          borderRadius: 8,
          overflow: 'hidden',
        }}
      >
        {a.cover ? (
          <img
            src={a.cover}
            alt=""
            loading="lazy"
            referrerPolicy="no-referrer"
            style={{ width: '100%', height: '100%', objectFit: 'cover' }}
          />
        ) : (
          <div className="muted hint" style={{ padding: 12 }}>
            {t('me.no_cover')}
          </div>
        )}

        <div style={{ position: 'absolute', top: 6, left: 6, display: 'flex', gap: 4 }}>
          <Badge tone={isImage ? 'warn' : 'neutral'}>
            {isImage ? t('me.badge.image_text') : t('me.badge.video')}
          </Badge>
          {images > 1 ? <Badge tone="neutral">{t('me.badge.images', { n: images })}</Badge> : null}
        </div>

        {dur ? (
          <span
            className="mono"
            style={{
              position: 'absolute',
              right: 6,
              bottom: 6,
              background: 'rgba(0,0,0,.62)',
              color: '#fff',
              border: 'none',
              padding: '1px 5px',
            }}
          >
            {dur}
          </span>
        ) : null}
      </div>

      <div className="clamp-2" style={{ fontSize: 13, lineHeight: 1.45, minHeight: 38 }}>
        {a.desc || t('me.no_desc')}
      </div>

      <div className="row hint" style={{ gap: 8, fontSize: 12, justifyContent: 'space-between' }}>
        <span className="clamp-1" style={{ flex: '1 1 auto', minWidth: 0 }}>
          {a.author?.nickname || '—'}
        </span>
        <span className="shrink">
          {a.history_time
            ? t('me.history_time', { time: ago(a.history_time) })
            : a.create_time
              ? ago(a.create_time)
              : ''}
        </span>
      </div>

      <div className="row hint" style={{ gap: 10, fontSize: 11.5 }}>
        <span title={t('me.stat.digg')}>♥ {fmtNum(s.digg_count)}</span>
        <span title={t('me.stat.comment')}>💬 {fmtNum(s.comment_count)}</span>
        <span title={t('me.stat.share')}>↗ {fmtNum(s.share_count)}</span>
        <span title={t('me.stat.collect')}>★ {fmtNum(s.collect_count)}</span>
        <span title={t('me.stat.play')}>▶ {fmtNum(s.play_count)}</span>
      </div>

      <Row gap={6}>
        <Button
          size="sm"
          kind="primary"
          disabled={!id}
          onClick={() => id && props.onParse(id)}
        >
          {t('me.btn.parse')}
        </Button>
        {id ? <CopyButton text={id} label={t('me.btn.copy_id')} /> : null}
        <Button size="sm" kind="ghost" onClick={props.onCommentAI}>
          {t('me.btn.comment_ai')}
        </Button>
      </Row>
    </div>
  )
}

export default function MyContent() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const { activeAccountId: accountId, activeAccount } = useAccount()
  const nav = useNavigate()
  const [kind, setKind] = useState<MeKind>('posts')
  const [tabCounts, setTabCounts] = useState<Partial<Record<MeKind, number>>>({})
  const manualRefreshRef = useRef<MeKind | null>(null)

  const scope = accountId ? { account_id: accountId } : undefined
  const idQ = useQuery(
    () => api.get<MeIdentityResp>('/api/me/identity', scope),
    [accountId],
    { enabled: !!accountId },
  )
  const contentQ = useQuery(
    () =>
      api.get<MeContentResp>('/api/me/content', {
        kind,
        max_items: 60,
        page_size: 18,
        ...scope,
      }),
    [accountId, kind],
    { enabled: !!accountId },
  )

  useEffect(() => {
    setTabCounts({})
    manualRefreshRef.current = null
  }, [accountId])

  // useQuery 在切 tab 时会保留上一份 data；只认 kind 匹配的响应，
  // 否则新 tab 会先闪一下旧 tab 的内容。
  const content =
    contentQ.data && (!contentQ.data.kind || contentQ.data.kind === kind) ? contentQ.data : null

  useEffect(() => {
    if (!content) return
    const n = typeof content.count === 'number' ? content.count : (content.items?.length ?? 0)
    setTabCounts((prev) => (prev[kind] === n ? prev : { ...prev, [kind]: n }))
  }, [content, kind])

  useEffect(() => {
    if (manualRefreshRef.current !== kind || contentQ.loading) return
    manualRefreshRef.current = null
    const tabLabel = t(TABS.find((x) => x.key === kind)?.label ?? 'me.title')
    if (contentQ.error) {
      toast.error(contentQ.error.message || t('opsEx.me.refreshFail'), { title: t('opsEx.me.refreshFailTitle', { tab: tabLabel }) })
    } else if (content) {
      if (content.error) {
        toast.warn(content.error, { title: t('opsEx.me.upstreamErrTitle', { tab: tabLabel }) })
      } else if (content.cached) {
        toast.warn(content.hint || t('me.cached_hint'), { title: t('opsEx.me.cachedTitle', { tab: tabLabel }) })
      } else {
        const n = typeof content.count === 'number' ? content.count : (content.items?.length ?? 0)
        toast.success(t('opsEx.me.refreshed', { tab: tabLabel, n }))
      }
    }
  }, [contentQ.loading, contentQ.error, content, kind])

  const refreshContent = (alsoIdentity = false) => {
    manualRefreshRef.current = kind
    contentQ.reload()
    if (alsoIdentity) idQ.reload()
  }

  const openParse = (id: string) => nav('/parse', { state: { aweme_id: id } })
  const openCommentAI = () => nav('/comment-ai')

  const tabs = TABS.map((tb) => ({
    key: tb.key,
    label: t(tb.label),
    count: tabCounts[tb.key],
  }))

  if (!accountId) {
    return (
      <Page
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span>{t('me.title')}</span>
            <HelpTipPopover size="md" title={t('opsEx.me.helpTitle')} content={t('me.desc')} />
          </span>
        }
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10, alignItems: 'flex-start' }}>
          <Empty label={t('me.no_account')} hint={t('me.no_account_hint')} />
          <Button size="sm" kind="primary" onClick={() => nav('/user/accounts')}>
            {t('opsEx.me.goAccounts')}
          </Button>
        </div>
      </Page>
    )
  }

  return (
    <Page
      title={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <span>{t('me.title')}</span>
          <HelpTipPopover size="md" title={t('opsEx.me.helpTitle')} content={t('me.desc')} />
        </span>
      }
      actions={
        <Row gap={8}>
          <PageSettings prefixes={['collection.']} />
          <Button
            size="sm"
            kind="ghost"
            busy={contentQ.loading}
            onClick={() => refreshContent(true)}
          >
            {t('me.btn.refresh')}
          </Button>
          <Button size="sm" kind="primary" onClick={openCommentAI}>
            {t('me.btn.comment_ai')}
          </Button>
        </Row>
      }
    >
      <Stack gap={10}>
        <div className="card" style={{ padding: '10px 14px' }}>
          <Async loading={idQ.loading} error={idQ.error} data={idQ.data} onRetry={idQ.reload}>
            {(d) => {
              const p = d.profile
              if (!d.ok || !p) {
                return (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <Empty
                      label={t('me.identity.failed')}
                      hint={d.hint || t('me.identity.failed_hint')}
                    />
                    <Row gap={8}>
                      <Button size="sm" kind="primary" onClick={() => nav('/user/accounts')}>
                        {t('me.relogin')}
                      </Button>
                      <Button size="sm" onClick={idQ.reload}>
                        {t('me.btn.refresh')}
                      </Button>
                    </Row>
                  </div>
                )
              }
              const collect = d.collect_count ?? p.collect_count
              const watchlater = d.watchlater_count ?? p.watchlater_count
              const metrics = [
                { label: t('me.identity.works'), value: fmtNum(p.aweme_count) },
                { label: t('me.identity.following'), value: fmtNum(p.following_count) },
                { label: t('me.identity.followers'), value: fmtNum(p.follower_count) },
                { label: t('me.identity.collect'), value: fmtNum(collect) },
                { label: t('me.identity.watchlater'), value: fmtNum(watchlater) },
              ]
              return (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      flexWrap: 'wrap',
                      gap: '10px 16px',
                    }}
                  >
                    <div className="row" style={{ gap: 10, alignItems: 'center', minWidth: 0 }}>
                      <div
                        style={{
                          width: 40,
                          height: 40,
                          borderRadius: '50%',
                          overflow: 'hidden',
                          background: 'var(--bg3)',
                          flex: '0 0 40px',
                        }}
                      >
                        {p.avatar ? (
                          <img
                            src={p.avatar}
                            alt=""
                            referrerPolicy="no-referrer"
                            style={{ width: '100%', height: '100%', objectFit: 'cover' }}
                          />
                        ) : null}
                      </div>
                      <div style={{ minWidth: 0 }}>
                        <div className="row" style={{ gap: 6, alignItems: 'center' }}>
                          <span className="clamp-1" style={{ fontWeight: 600, fontSize: 14 }}>
                            {p.nickname || '—'}
                          </span>
                          <Badge tone={d.ok ? 'ok' : 'warn'}>
                            {activeAccount?.label || d.account_id || accountId}
                          </Badge>
                        </div>
                        <div className="hint" style={{ fontSize: 11.5 }}>
                          {t('me.identity.uid')}: <Mono>{p.uid || '—'}</Mono>
                        </div>
                      </div>
                    </div>
                    <div
                      style={{
                        display: 'flex',
                        flexWrap: 'wrap',
                        alignItems: 'center',
                        gap: '6px 14px',
                      }}
                    >
                      {metrics.map((m) => (
                        <div
                          key={m.label}
                          style={{
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 1,
                            minWidth: 52,
                          }}
                        >
                          <span className="muted" style={{ fontSize: 11 }}>{m.label}</span>
                          <strong style={{ fontSize: 15, fontVariantNumeric: 'tabular-nums', lineHeight: 1.2 }}>
                            {m.value}
                          </strong>
                        </div>
                      ))}
                    </div>
                  </div>
                  {d.status_code !== undefined && d.status_code !== 0 ? (
                    <div className="hint">
                      {t('me.status.code', { code: d.status_code })}
                      {d.status_msg ? ` · ${d.status_msg}` : ''}
                    </div>
                  ) : null}
                </div>
              )
            }}
          </Async>
        </div>

        <Card>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 10,
              flexWrap: 'wrap',
              marginBottom: 10,
            }}
          >
            <Tabs tabs={tabs} active={kind} onChange={(k) => setKind(k as MeKind)} />
            <div className="row" style={{ gap: 8 }}>
              <span className="muted hint">
                {t('me.count', { n: content?.count ?? tabCounts[kind] ?? 0 })}
              </span>
              <Button
                size="sm"
                kind="ghost"
                busy={contentQ.loading}
                onClick={() => refreshContent(false)}
              >
                {t('me.btn.refresh')}
              </Button>
            </div>
          </div>
          <Async
            loading={contentQ.loading}
            error={contentQ.error}
            data={content}
            onRetry={() => refreshContent(false)}
          >
            {(d) => {
              const items = d.items ?? []
              const upstreamErr = (d.error ?? '').trim()
              const meta = (
                <Row gap={8}>
                  {typeof d.pages === 'number' ? (
                    <span className="muted hint">{t('me.meta.pages', { n: d.pages })}</span>
                  ) : null}
                  {d.done ? <span className="muted hint">{t('me.meta.done')}</span> : null}
                  {d.unsupported === true ? <Badge tone="warn">{t('me.unsupported')}</Badge> : null}
                  {d.cached ? <Badge tone="warn">{t('me.cached')}</Badge> : null}
                  {d.cached ? (
                    <span className="hint">{d.hint || t('me.cached_hint')}</span>
                  ) : null}
                  {d.signed !== undefined ? (
                    <span className="muted hint">{t('me.meta.signed', { state: String(d.signed) })}</span>
                  ) : null}
                  {typeof d.status_code === 'number' && d.status_code !== 0 ? (
                    <Badge tone="warn">{t('me.status.code', { code: d.status_code })}</Badge>
                  ) : null}
                  {d.reason_code ? (
                    <Badge tone="warn">{d.reason_code}</Badge>
                  ) : null}
                  {d.status_msg ? <span className="muted hint">{d.status_msg}</span> : null}
                </Row>
              )

              const errorNotice = upstreamErr ? (
                <div className="errbox" role="alert">
                  <div className="errbox-hd">
                    <strong>{t('opsEx.me.upstreamErr')}</strong>
                    <Row gap={6}>
                      <Button
                        size="sm"
                        kind="primary"
                        busy={contentQ.loading}
                        onClick={() => refreshContent(false)}
                      >
                        {t('opsEx.me.retry')}
                      </Button>
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() => nav('/user/accounts')}
                      >
                        {t('me.relogin')}
                      </Button>
                    </Row>
                  </div>
                  <ul>
                    <li>{upstreamErr}</li>
                    {d.hint && d.hint !== upstreamErr ? <li>{d.hint}</li> : null}
                    {d.status_msg && d.status_msg !== upstreamErr && d.status_msg !== d.hint ? (
                      <li>{d.status_msg}</li>
                    ) : null}
                  </ul>
                </div>
              ) : null

              if (!items.length) {
                return (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                    {meta}
                    {errorNotice ?? (
                      <Empty label={t(EMPTY_KEY[kind])} hint={emptyHint(kind, d)} />
                    )}
                  </div>
                )
              }

              return (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                  {meta}
                  {errorNotice}
                  <Grid min={220}>
                    {items.map((a, i) => (
                      <WorkCard
                        key={(a.aweme_id || '') + i}
                        item={a}
                        onParse={openParse}
                        onCommentAI={openCommentAI}
                      />
                    ))}
                  </Grid>
                </div>
              )
            }}
          </Async>
        </Card>
      </Stack>
    </Page>
  )
}
