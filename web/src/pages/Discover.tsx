import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, useAction, useQuery } from '../api'
import { usePageActive } from '../app/PageActivityContext'
import { useAccount } from '../AccountContext'
import { t , useLang } from '../i18n'
import PageSettings from '../components/settings/PageSettings'
import SliderVerifyModal from '../components/SliderVerifyModal'
import {
  Async,
  Badge,
  Button,
  Card,
  Empty,
  Field,
  Grid,
  Input,
  Page,
  Row,
  Stack,
  StatRow,
  StatTile,
} from '../components/ui'

/**
 * 内容发现：热榜 / 搜索 / 推荐流。
 *
 * 后端三个端点早就通了，但此前前端一个入口都没有：
 *   GET /api/hot_search          → {items:[{word, hot_value, view_count, ...}]}
 *   GET /api/search?keyword=&n=  → {keyword, count, items:[slim_aweme]}
 *   GET /api/feed?n=             → {count, items:[slim_aweme]}
 *
 * 搜索可能被抖音风控（search_nil_type=verify_check）返回空，后端会带 hint。
 */

interface HotItem {
  word?: string
  hot_value?: number
  view_count?: number
  position?: number
  label?: number
  sentence_id?: string
}

interface Slim {
  aweme_id?: string
  desc?: string
  kind?: string
  cover?: string
  share_url?: string
  duration_ms?: number
  author?: { nickname?: string; uid?: string }
  stats?: Record<string, number | null>
  image_count?: number
}

function fmt(n?: number | null): string {
  if (n === null || n === undefined) return '—'
  if (n >= 100000000) return (n / 100000000).toFixed(1) + t('dsc.unit.hundred_million')
  if (n >= 10000) return (n / 10000).toFixed(1) + t('dsc.unit.ten_thousand')
  return String(n)
}

/** 热榜 / 推荐流的自动刷新周期：5 分钟。 */
const AUTO_MS = 300000
const AUTO_LABEL = () => t('dsc.auto_refresh')

/** 本地时间 HH:MM:SS，用来显示「上次刷新」。 */
function clock(ts: number): string {
  const d = new Date(ts)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

function WorkCard({ a, onOpen }: { a: Slim; onOpen: (id: string) => void }) {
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
          background: 'var(--bg-2, #111)',
          borderRadius: 8,
          overflow: 'hidden',
        }}
      >
        {a.cover ? (
          <img
            src={a.cover}
            alt=""
            loading="lazy"
            style={{ width: '100%', height: '100%', objectFit: 'cover' }}
          />
        ) : (
          <div className="muted hint" style={{ padding: 12 }}>
            {t('dsc.no_cover')}
          </div>
        )}
        {a.kind === 'image' || (a.image_count ?? 0) > 0 ? (
          <Badge tone="warn">
            {t('dsc.image_text_badge')} {a.image_count || ''}
          </Badge>
        ) : null}
      </div>
      <div className="clamp-2" style={{ fontSize: 13, lineHeight: 1.45, minHeight: 38 }}>
        {a.desc || t('dsc.no_desc')}
      </div>
      <div className="row hint" style={{ gap: 8, fontSize: 12, justifyContent: 'space-between' }}>
        <span className="clamp-1" style={{ flex: '1 1 auto', minWidth: 0 }}>
          {a.author?.nickname || '—'}
        </span>
        <span className="shrink">♥ {fmt(a.stats?.digg_count)}</span>
      </div>
      <Row gap={6}>
        <Button size="sm" kind="primary" onClick={() => a.aweme_id && onOpen(String(a.aweme_id))}>
          {t('dsc.btn.parse')}
        </Button>
        {a.aweme_id ? (
          <Button size="sm" kind="ghost" onClick={() => navigator.clipboard?.writeText(String(a.aweme_id))}>
            {t('dsc.btn.copy_id')}
          </Button>
        ) : null}
      </Row>
    </div>
  )
}

export default function Discover() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const { activeAccountId: accountId } = useAccount()
  const scope = accountId ? { account_id: accountId } : undefined
  const nav = useNavigate()
  const [tab, setTab] = useState<'hot' | 'search' | 'feed'>('hot')
  const [kw, setKw] = useState('')
  const [submitted, setSubmitted] = useState('')
  const [sliderOpen, setSliderOpen] = useState(false)

  const hotQ = useQuery(() => api.get<{ items?: HotItem[] }>('/api/hot_search'), [accountId], {
    intervalMs: AUTO_MS,
  })
  const feedQ = useQuery(
    () => api.get<{ items?: Slim[]; rounds?: number }>(
      '/api/feed',
      { n: 16 },
      30000,
    ),
    [accountId],
    { intervalMs: AUTO_MS },
  )
  const searchA = useAction(async (keyword: string) => {
    const r = await api.get<{ keyword?: string; count?: number; items?: Slim[]; hint?: string; nil_info?: string }>(
      '/api/search',
      { keyword, n: 30, ...scope },
      // verify_check 时后端会自动换账号重试 (最多再 2 个), 需要更长的窗口
      60000,
    )
    setSubmitted(keyword)
    return r
  })

  // 记录「上次刷新」的本地时刻：数据换新（自动轮询或手动刷新）时更新。
  const [hotAt, setHotAt] = useState(0)
  const [feedAt, setFeedAt] = useState(0)
  // 只有手动点「刷新」时才显示 busy，自动轮询不闪按钮。
  const [hotBusy, setHotBusy] = useState(false)
  const [feedBusy, setFeedBusy] = useState(false)
  const [feedElapsed, setFeedElapsed] = useState(0)
  const feedStartAtRef = useRef(0)
  const pageActive = usePageActive()

  useEffect(() => {
    if (!feedQ.loading) {
      feedStartAtRef.current = 0
      setFeedElapsed(0)
      return
    }
    if (!feedStartAtRef.current) feedStartAtRef.current = Date.now()
    if (!pageActive) return
    const syncElapsed = () =>
      setFeedElapsed(Math.max(1, Math.floor((Date.now() - feedStartAtRef.current) / 1000)))
    syncElapsed()
    const timer = window.setInterval(syncElapsed, 1000)
    return () => window.clearInterval(timer)
  }, [feedQ.loading, pageActive])
  useEffect(() => {
    if (hotQ.data) setHotAt(Date.now())
  }, [hotQ.data])
  useEffect(() => {
    if (feedQ.data) setFeedAt(Date.now())
  }, [feedQ.data])
  useEffect(() => {
    if (!hotQ.loading) setHotBusy(false)
  }, [hotQ.loading])
  useEffect(() => {
    if (!feedQ.loading) setFeedBusy(false)
  }, [feedQ.loading])

  const open = (id: string) => nav('/parse', { state: { aweme_id: id } })

  const runSearch = () => {
    const k = kw.trim()
    if (!k) return
    searchA.clear()
    void searchA.run(k)
  }

  return (
    <Page
      title={t('dsc.title')}
      desc={t('dsc.desc')}
      actions={
        // R2: 内容发现走联网搜索 (websearch.*)
        <PageSettings prefixes={['websearch.']} />
      }
    >
      <Stack>

      <Card title={t('dsc.entry')} subtitle="GET /api/hot_search · GET /api/search · GET /api/feed">
          <div className="hstack" style={{ gap: 10 }}>
            <Row gap={6}>
              <Button size="sm" kind={tab === 'hot' ? 'primary' : 'ghost'} onClick={() => setTab('hot')}>
                {t('dsc.tab.hot')}
              </Button>
              <Button size="sm" kind={tab === 'search' ? 'primary' : 'ghost'} onClick={() => setTab('search')}>
                {t('dsc.tab.search')}
              </Button>
              <Button size="sm" kind={tab === 'feed' ? 'primary' : 'ghost'} onClick={() => setTab('feed')}>
                {t('dsc.tab.feed')}
              </Button>
            </Row>
            {tab === 'search' ? null : (
              <span className="muted hint" style={{ flex: '1 1 320px' }}>
                {tab === 'hot' ? t('dsc.hint.hot') : t('dsc.hint.feed')}
              </span>
            )}
          </div>

          {tab === 'search' ? (
            <form
              onSubmit={(e) => {
                e.preventDefault()
                runSearch()
              }}
            >
              <div className="row" style={{ gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                <div style={{ flex: '1 1 420px' }}>
                  <Field label={t('dsc.field.keyword')} hint={t('dsc.field.keyword_hint')}>
                    <Input
                      value={kw}
                      onChange={setKw}
                      placeholder={t('dsc.ph.keyword')}
                    />
                  </Field>
                </div>
                <Button type="submit" kind="primary" busy={searchA.busy}>
                  {t('dsc.tab.search')}
                </Button>
              </div>
            </form>
          ) : null}
        </Card>

      {tab === 'hot' ? (
        <Card
          title={t('dsc.tab.hot')}
          subtitle={t('dsc.count', { n: hotQ.data?.items?.length || 0 })}
          actions={
            <Row gap={8}>
              <span className="muted hint">
                {AUTO_LABEL()}
                {hotAt ? t('dsc.last_at', { time: clock(hotAt) }) : ''}
              </span>
              <Button
                size="sm"
                kind="ghost"
                busy={hotBusy}
                onClick={() => {
                  setHotBusy(true)
                  hotQ.reload()
                }}
              >
                {t('dsc.btn.refresh')}
              </Button>
            </Row>
          }
        >
          <Async
            loading={hotQ.loading}
            error={hotQ.error}
            data={hotQ.data}
            onRetry={hotQ.reload}
          >
            {(d) => {
              const items = d.items || []
              if (!items.length)
                return <Empty label={t('dsc.empty.hot')} hint={t('dsc.empty.hint')} />
              return (
                <div className="scroll" style={{ maxHeight: 560, display: 'flex', flexDirection: 'column', gap: 4 }}>
                  {items.slice(0, 50).map((h: HotItem, i: number) => (
                    <div
                      key={(h.sentence_id || '') + i}
                      className="row"
                      style={{
                        gap: 10,
                        padding: '6px 6px',
                        borderRadius: 6,
                        borderBottom: '1px solid var(--line-soft)',
                      }}
                      onMouseEnter={(e) => {
                        e.currentTarget.style.background = 'var(--bg3)'
                      }}
                      onMouseLeave={(e) => {
                        e.currentTarget.style.background = 'transparent'
                      }}
                    >
                      <span className="shrink" style={{ width: 26, textAlign: 'center' }}>
                        <Badge tone={i < 3 ? 'warn' : 'neutral'}>{i + 1}</Badge>
                      </span>
                      <button
                        className="btn btn-ghost btn-sm clamp-1"
                        style={{ textAlign: 'left', flex: '1 1 auto', minWidth: 0 }}
                        onClick={() => {
                          setKw(h.word || '')
                          setTab('search')
                          searchA.clear()
                          void searchA.run(h.word || '')
                        }}
                      >
                        {h.word}
                      </button>
                      <span className="shrink num hint">
                        {t('dsc.heat')} {fmt(h.hot_value)}
                      </span>
                      <span className="shrink num hint">
                        {t('dsc.views')} {fmt(h.view_count)}
                      </span>
                      <Button
                        size="sm"
                        kind="ghost"
                        onClick={() =>
                          nav(`/plugins/video.auto.editor?tab=motion&topic=${encodeURIComponent(h.word || '')}`)
                        }
                      >
                        {t('liveStd.motion.hotBtn')}
                      </Button>
                    </div>
                  ))}
                </div>
              )
            }}
          </Async>
        </Card>
      ) : null}

      {tab === 'search' ? (
        <Card title={submitted ? t('dsc.search_of', { kw: submitted }) : t('dsc.search_result')}>
          <Async
            loading={searchA.busy}
            error={searchA.error}
            data={searchA.result}
            onRetry={() => submitted && void searchA.run(submitted)}
          >
            {(d) => {
              const items = d.items || []
              // verify_check 时提供手动过滑块验证与自动重试
              if (items.length === 0 && (d.nil_info === 'verify_check' || (d as any).verify_check || (d as any).need_verify))
                return (
                  <div style={{ display: 'grid', justifyItems: 'center', rowGap: 14, padding: '24px 16px' }}>
                    <div style={{ fontSize: 40 }}>🛡️</div>
                    <div style={{ fontSize: 17, fontWeight: 700 }}>{t('opsEx.dsc.verifyTitle')}</div>
                    <div className="muted" style={{ maxWidth: 560, textAlign: 'center', fontSize: 13, lineHeight: 1.7 }}>
                      {t('opsEx.dsc.verifyBodyPre')}<strong>{t('opsEx.dsc.verifyFeedStrong')}</strong>{t('opsEx.dsc.verifyAnd')}<strong>{t('opsEx.dsc.verifyHotStrong')}</strong>{t('opsEx.dsc.verifyBodyPost')}
                    </div>
                    <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', justifyContent: 'center' }}>
                      <Button kind="primary" onClick={() => setTab('feed')}>
                        {t('opsEx.dsc.toFeedBtn')}
                      </Button>
                      <Button kind="ghost" onClick={() => setTab('hot')}>
                        {t('opsEx.dsc.toHotBtn')}
                      </Button>
                      <Button kind="ghost" onClick={() => setSliderOpen(true)}>
                        {t('opsEx.dsc.sliderBtn')}
                      </Button>
                      <Button kind="ghost" onClick={() => nav('/user/accounts')}>
                        {t('opsEx.dsc.goAccountsBtn')}
                      </Button>
                    </div>
                  </div>
                )
              if (!items.length)
                return (
                  <Empty
                    label={t('dsc.empty.search')}
                    hint={d.hint || t('dsc.empty.search_hint')}
                  />
                )
              return (
                <Grid min={190}>
                  {items.map((a: Slim, i: number) => (
                    <WorkCard key={(a.aweme_id || '') + i} a={a} onOpen={open} />
                  ))}
                </Grid>
              )
            }}
          </Async>
        </Card>
      ) : null}

      {tab === 'feed' ? (
        <Card
          title={t('dsc.tab.feed')}
          subtitle={t('dsc.count', { n: feedQ.data?.items?.length || 0 })}
          actions={
            <Row gap={8}>
              <span className="muted hint">
                {AUTO_LABEL()}
                {feedAt ? t('dsc.last_at', { time: clock(feedAt) }) : ''}
              </span>
              <Button
                size="sm"
                kind="ghost"
                busy={feedBusy}
                onClick={() => {
                  setFeedBusy(true)
                  feedQ.reload()
                }}
              >
                {t('dsc.btn.refresh')}
              </Button>
            </Row>
          }
        >
          <div className="muted hint" style={{ fontSize: 12, marginBottom: 8 }}>
            {t('dsc.reload_rounds', { n: feedQ.data?.rounds ?? 0 })}
          </div>
          {feedQ.loading ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 10,
                  padding: '12px 16px',
                  borderRadius: 8,
                  background: 'rgba(59, 130, 246, 0.08)',
                  border: '1px solid rgba(59, 130, 246, 0.2)',
                  fontSize: 13,
                  color: 'var(--fg)',
                }}
              >
                <div style={{ display: 'inline-block', animation: 'spin 1.5s linear infinite' }}>⏳</div>
                <div style={{ fontWeight: 600 }}>
                  {t('opsEx.dsc.feedLoading')}
                  {feedElapsed > 0 && <span style={{ color: 'var(--primary)', marginLeft: 8 }}>{t('opsEx.dsc.elapsed', { s: feedElapsed })}</span>}
                </div>
                <div style={{ marginLeft: 'auto', fontSize: 12, color: 'var(--fg3)' }}>
                  {t('opsEx.dsc.feedHint')}
                </div>
              </div>

              {/* Skeleton Cards Grid */}
              <Grid min={190}>
                {[1, 2, 3, 4, 5, 6, 7, 8].map((idx) => (
                  <div
                    key={idx}
                    style={{
                      height: 260,
                      borderRadius: 12,
                      background: 'linear-gradient(90deg, var(--bg3) 25%, var(--bg2) 50%, var(--bg3) 75%)',
                      backgroundSize: '200% 100%',
                      animation: 'shimmer 1.5s infinite',
                      border: '1px solid var(--line)',
                    }}
                  />
                ))}
              </Grid>
            </div>
          ) : (
            <Async
              loading={false}
              error={feedQ.error}
              data={feedQ.data}
              onRetry={feedQ.reload}
            >
              {(d) => {
                const items = d.items || []
                if (!items.length)
                  return <Empty label={t('dsc.empty.feed')} hint={t('dsc.empty.hint')} />
                return (
                  <Grid min={190}>
                    {items.map((a: Slim, i: number) => (
                      <WorkCard key={(a.aweme_id || '') + i} a={a} onOpen={open} />
                    ))}
                  </Grid>
                )
              }}
            </Async>
          )}
        </Card>
      ) : null}

      <Card title={t('dsc.statistics')}>
        <StatRow>
          <StatTile label={t('dsc.stat.hot_count')} value={hotQ.data?.items?.length || 0} />
          <StatTile label={t('dsc.stat.feed_count')} value={feedQ.data?.items?.length || 0} />
          <StatTile label={t('dsc.stat.search_hits')} value={searchA.result?.count || 0} />
        </StatRow>
      </Card>
        <SliderVerifyModal
          open={sliderOpen}
          onClose={() => setSliderOpen(false)}
          onSuccess={() => {
            if (submitted) void searchA.run(submitted)
          }}
          accountId={accountId}
          scene="search"
          title={t('opsEx.dsc.sliderTitle')}
          hint={t('opsEx.dsc.sliderHint')}
        />
      </Stack>
    </Page>
  )
}
