import { useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ApiError, api } from '../api'
import { usePageActive } from '../app/PageActivityContext'
import { downloadFileToLocal } from '../utils/download'
import { csvEscapeCell } from '../lib/csv'
import { safeExternalUrl } from '../lib/safeUrl'
import { useAccount } from '../AccountContext'
import { useAuth } from '../AuthContext'
import { useViewMode } from '../hooks/useViewMode'
import { getLocaleTag, t, useLang } from '../i18n'
import PageSettings from '../components/settings/PageSettings'
import VIPCompareModal from '../components/VIPCompareModal'
import { HelpTipPopover } from '../components/HelpTip'
import {
  StepWizardBar,
  StepWizardFooter,
  type WizardStepDef,
} from '../components/StepWizard'
import {
  Async,
  Badge,
  Button,
  Card,
  CopyButton,
  Empty,
  Field,
  Grid,
  Input,
  Modal,
  Mono,
  Page,
  Select,
  Stack,
  StatRow,
  StatTile,
  Table,
  Tabs,
  Textarea,
  Toggle,
  fmtNum,
  fmtTime,
} from '../components/ui'

/**
 * 用户主页批量采集。
 *
 * 端点 (console/api.py):
 *   GET /api/user/profile?target=     → {identity, profile, aweme_count}
 *   GET /api/user/posts?target=&with_items=true → {items[], new, done, error}
 *   GET /api/user/favorites?target=&with_items=true&max_items=50&resume=false
 *                                     → {items[], new, total_known, error}
 *   GET /api/user/mixes?target=       → {count, mixes[]}
 *   POST /api/download                → {dir, files[], total_bytes}
 *
 * 为什么单独做一页:
 *   单个用户主页在抖音里看一遍就够了, 但做对标/选号时要一次看几十上百个号,
 *   手工一个个粘进解析页要点 4 次、记 4 个数。这一页把「解析 + 抓全量 + 汇总」
 *   串成一条流水线, 输出可直接进表格。
 *
 * 三个关键取舍:
 *  1. `resume=false`。后端 `_paged` 在 resume=True 时会把「已采完」的游标落库,
 *     第二次采同一个号会直接命中 done 分支返回 **空 items**(只有 total_known)。
 *     批量页每次都是「重新采一次」, 命中缓存会让表格显示 0 作品, 极易被当成
 *     「这个号没作品」。断点续采留给单用户页去用。
 *  2. `with_items=true`。后端在 with_items=False 时会把 items 置空只回统计,
 *     而这里的「查看」要展示作品列表, 所以必须显式要 items。
 *  3. 并发数做成可调而不是写死。抖音风控下 3 并发是稳的, 但网络差时用户
 *     可能需要降到 1 慢慢跑; 调高则是在赌账号权重, 让用户自己权衡。
 *
 * 查看面板 (2026-10 改造):
 *   - 「作品 / 喜欢 / 合集」三个 tab, 各自独立 loading/error/data。
 *   - 喜欢、合集都是**首次切到该 tab 才请求**, 已加载过就复用; 刷新按钮强制重取。
 *   - 每行三个下载按钮 (视频/封面/音频), 各自独立 busy; 成功后展示文件名/大小/路径。
 *   - 点标题打开作品详情弹窗, 可复制/打开播放地址, 同样带三个下载按钮。
 */

/** 单次采集的每类上限。100 条覆盖绝大多数号的可见作品, 再高就是纯烧配额。 */
const MAX_ITEMS = 100

/** 单次导出上限：超过则截断并明确提示总行数（spec 5.4.3.3）。 */
const EXPORT_MAX = 5000

// ---------------------------------------------------------------- 类型

interface AwemeStats {
  digg_count?: number
  comment_count?: number
  collect_count?: number
  share_count?: number
  forward_count?: number
  play_count?: number
}

interface AwemeItem {
  aweme_id?: string
  /** slim_aweme 给的是 video / image_text; 原始 aweme 没有这个字段。 */
  kind?: string
  media_type?: number
  desc?: string
  create_time?: number
  duration_ms?: number
  /** 原始 aweme 用 statistics, 后端 slim_aweme 用 stats —— 两种都兜一下。 */
  statistics?: AwemeStats
  stats?: AwemeStats
  author?: { uid?: string; sec_uid?: string; nickname?: string }
  video?: { cover?: { url_list?: string[] } }
  cover?: string
  images?: unknown[]
  play_url?: string
  share_url?: string
  music?: { title?: string; author?: string; play_url?: string }
}

interface PagedResp {
  items?: AwemeItem[]
  new?: number
  total_known?: number
  pages?: number
  done?: boolean
  resumed?: boolean
  /** ⚠ HTTP 200 也可能带 error (分页中途被风控), 必须自己看这个字段。 */
  error?: string | null
}

interface ProfileResp {
  identity?: { sec_uid?: string; uid?: string; nickname?: string; via?: string }
  profile?: {
    nickname?: string
    display_id?: string
    avatar?: string
    follower_count?: number
    total_favorited?: number
    aweme_count?: number
    ip_location?: string
  }
  aweme_count?: number
}

interface MixItem {
  mix_id?: string
  name?: string
  cover?: string
  video_count?: unknown
}

interface MixesResp {
  count?: number
  mixes?: MixItem[]
  error?: string | null
}

interface DownloadFile {
  kind?: string
  file?: string
  bytes?: number
  path?: string
}

interface DownloadResp {
  dir?: string
  files?: DownloadFile[]
  total_bytes?: number
}

type JobStatus = 'pending' | 'running' | 'done' | 'partial' | 'failed'
type BatchStep = 'resolve' | 'collect' | 'result'

interface ResolvedCreator {
  target: string
  secUid: string
  nickname: string
  displayId?: string
  avatar?: string
  follower?: number
  favorited?: number
  awemeCount?: number
  ipLocation?: string
}

/** 单个分类的三态元数据（服务端判定结果，前端不再自算）。 */
interface UbMeta {
  state?: 'collected' | 'empty' | 'not_collected' | 'failed' | 'unknown'
  count?: number | null
  claimed?: number | null
  done?: boolean | null
  totalKnown?: number | null
  truncated?: boolean
  error?: string | null
  items?: string[]
}

/** `GET/POST /api/user/batch/tasks` 的规范化任务行。 */
interface UbTaskRow {
  task_id: string
  batch_id?: string
  target?: string
  sec_uid?: string | null
  nickname?: string | null
  display_id?: string | null
  state: 'done' | 'partial' | 'failed'
  posts_state?: string | null
  posts_count?: number | null
  posts_claimed?: number | null
  posts_diff?: string | null
  posts_limit_hit?: boolean
  over_claimed?: boolean
  fav_state?: string | null
  fav_count?: number | null
  mix_state?: string | null
  mix_count?: number | null
  mix_truncated?: boolean
  err_posts?: string | null
  err_fav?: string | null
  err_mix?: string | null
  err?: string | null
  elapsed_ms?: number | null
  started_at?: number | null
  finished_at?: number | null
  legacy?: boolean
  legacy_note?: string
}

interface Job {
  id: string
  /** 用户原始输入, 失败时原样回显, 方便他改。 */
  target: string
  status: JobStatus
  secUid?: string
  nickname?: string
  displayId?: string
  follower?: number
  favorited?: number
  /** 主页上标称的作品总数, 用来和「本次采到多少」对照。 */
  awemeCount?: number
  posts?: AwemeItem[]
  postsCount?: number
  favCount?: number
  mixCount?: number
  startedAt?: number
  elapsedMs?: number
  /** 致命错误: 身份没解析出来, 这个目标整体算失败。 */
  error?: string
  /** 非致命问题: posts/favorites/mixes 某一项挂了, 其余数据仍然可用。 */
  warn?: string
  /** 结果可见性 (batch_user_results): 任务标识与三态元数据。 */
  taskId?: string
  batchId?: string
  postsMeta?: UbMeta
  favMeta?: UbMeta
  mixMeta?: UbMeta
  postsDiff?: string | null
  finishedAt?: number
  regError?: string
  errPosts?: string
  errFav?: string
  errMix?: string
}

// ---------------------------------------------------------------- 输入解析

/**
 * 去重键: 只做通用归一 (小写 / 去协议与 www / 去锚点 / 去尾斜杠与尾标点)。
 *
 * 以前这里对 `MS4wLjAB` 做前缀特判, 那是识别逻辑, 不属于切分职责:
 * 同一账号的不同写法由后端 reason_code/matched 判定, 前端只保证
 * 「一个目标一条」, 不做魔法串匹配。
 * query 必须保留 —— `/user?sec_uid=…` 的身份就在 query 里, 去掉会把
 * 不同账号误判成同一目标而丢数据。
 */
function dedupKey(v: string): string {
  return v
    .replace(/[。．.,，;；:：!！?？]+$/g, '')
    .trim()
    .toLowerCase()
    .replace(/^https?:\/\//, '')
    .replace(/^www\./, '')
    .replace(/#.*$/, '')
    .replace(/\/+$/, '')
}

/**
 * 从 textarea 里抽出目标列表。
 *
 * 先按行, 再在行内抓 URL —— 因为用户很可能直接粘抖音分享文案
 * (「7.43 复制打开抖音… https://www.douyin.com/user/MS4wLjAB…」),
 * 文案里的空格会把 URL 切碎, 所以「整行找 URL」优先于「按分隔符切词」。
 */
function extractTargets(raw: string): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  const push = (s: string) => {
    const v = s.replace(/[。．.,，;；:：!！?？]+$/, '').trim()
    if (!v) return
    // 去重键 = 归一后的标识 (见 dedupKey); 切分阶段不解释身份。
    const key = dedupKey(v)
    if (!key || seen.has(key)) return
    seen.add(key)
    out.push(v)
  }

  for (const line of raw.split(/\r?\n/)) {
    const urls = line.match(/https?:\/\/[^\s,，;；'"）)】]+/g)
    if (urls && urls.length) {
      urls.forEach(push)
      continue
    }
    // 没有 URL 的行: 按空白/中英文逗号分号切, 一格一个目标
    for (const piece of line.split(/[\s,，;；]+/)) push(piece)
  }
  return out
}

function errMsg(e: unknown): string {
  // ApiError 的 errors 里已经拼好了 error/hint/kind, 比 message 信息量大
  if (e instanceof ApiError) return e.errors.length ? e.errors.join(' / ') : e.message
  return e instanceof Error ? e.message : String(e)
}

/** 诊断字段可能落在响应的多个层级, 统一按 Record 扁平读取 (后端未返回时为空)。 */
function asDict(v: unknown): Record<string, unknown> {
  return v !== null && typeof v === 'object' ? (v as Record<string, unknown>) : {}
}

function asText(v: unknown): string {
  if (typeof v === 'string') return v
  if (typeof v === 'number' || typeof v === 'boolean') return String(v)
  return ''
}

/** 从后端 detail 文案 (`… reason_code=xxx status_code=418 …`) 里抠字段值。 */
function pickField(text: string, name: string): string {
  const m = new RegExp(`${name}\\s*[=:]\\s*([\\w.-]+)`).exec(text)
  return m ? m[1] : ''
}

/**
 * 身份阶段失败文案: reason_code + upstream_status + 上游原文回显。
 *
 * 以前这里只给一句「没解析出 sec_uid」+ 计数 0, 用户分不清是链接写错、
 * 被风控、还是 cookie 过期; 现在把后端给的证据 (reason_code /
 * upstream_status / 原文) 原样带出来, 便于直接对照 P0-11 的归类表排障。
 */
function identityFailText(pf: unknown, e: unknown): string {
  const top = asDict(pf)
  const ident = asDict(top.identity)
  const det = e instanceof ApiError ? asDict(e.detail) : {}
  const rawText = e ? errMsg(e) : ''
  const na = t('ub.err.diag_unknown')
  const reason = asText(top.reason_code) || asText(ident.reason_code)
    || asText(det.reason_code) || pickField(rawText, 'reason_code')
    || na
  const upstream = asText(top.upstream_status) || asText(ident.upstream_status)
    || asText(det.upstream_status) || pickField(rawText, 'upstream_status')
    || asText(top.status_code) || asText(det.status_code)
    || pickField(rawText, 'status_code') || na
  const raw = asText(top.raw) || asText(ident.raw) || asText(det.raw)
    || asText(det.body) || asText(top.status_msg) || asText(det.status_msg)
    || (e instanceof ApiError && typeof e.detail === 'string' ? e.detail : '')
    || rawText || t('ub.err.upstream_raw_empty')
  const echo = raw.length > 160 ? raw.slice(0, 160) + '…' : raw
  return t('ub.err.identity_failed', { rc: reason, st: upstream, raw: echo })
}

function statusTone(s: JobStatus): 'neutral' | 'info' | 'ok' | 'bad' | 'warn' {
  if (s === 'running') return 'info'
  if (s === 'done') return 'ok'
  if (s === 'partial') return 'warn'
  if (s === 'failed') return 'bad'
  return 'neutral'
}

function statusText(s: JobStatus): string {
  const key = `ub.status.${s}`
  return t(key)
}

/** 计数三态: 未采集/未知不得显示成 0（全文件唯一入口）。 */
function countCell(state: string | null | undefined,
                   count: number | null | undefined): string {
  if (state === 'unknown') return t('ub.state.unknown')
  if (state === 'not_collected') return t('ub.state.not_collected')
  if (state === 'failed') return '—'
  if (!state) return '…'
  return String(count === null || count === undefined ? 0 : count)
}

/** 差额归因文案: 只读服务端 posts_diff, 前端不重算。 */
function diffText(r: UbTaskRow): string {
  const claimed = r.posts_claimed === null || r.posts_claimed === undefined
    ? 0 : r.posts_claimed
  const got = r.posts_count === null || r.posts_count === undefined
    ? 0 : r.posts_count
  const gap = Math.max(0, claimed - got)
  const d = r.posts_diff
  if (!d) return r.over_claimed ? t('ub.diff.over_claimed') : ''
  if (d === 'reached_limit') return t('ub.diff.reached_limit')
  if (d === 'no_more_pages') return t('ub.diff.no_more_pages', { n: gap })
  if (d === 'mid_error') return t('ub.diff.mid_error', { n: gap })
  if (d === 'unexplained') return t('ub.diff.unexplained', { n: gap })
  return t('ub.diff.not_comparable')
}

/** 结果快照行 → 面板可用的 Job（明细走本地端点, 不再复用内存 posts）。 */
function jobFromRow(r: UbTaskRow): Job {
  return {
    id: r.task_id,
    taskId: r.task_id,
    target: r.target || r.sec_uid || '',
    status: r.state === 'done' ? 'done' : r.state === 'partial' ? 'partial' : 'failed',
    secUid: r.sec_uid || undefined,
    nickname: r.nickname || undefined,
    displayId: r.display_id || undefined,
    postsCount: r.posts_count ?? undefined,
    favCount: r.fav_count ?? undefined,
    mixCount: r.mix_count ?? undefined,
    elapsedMs: r.elapsed_ms ?? undefined,
  }
}

function statsOf(a: AwemeItem): AwemeStats {
  return a.statistics || a.stats || {}
}


function coverOf(a: AwemeItem): string {
  if (a.cover) return a.cover
  const fromVideo = a.video?.cover?.url_list?.[0]
  if (fromVideo) return fromVideo
  const firstImage = a.images?.find((x): x is string => typeof x === 'string')
  return firstImage || ''
}

function fmtBytes(n?: number): string {
  if (!n || n < 0) return '—'
  if (n >= 1048576) return (n / 1048576).toFixed(2) + ' MB'
  if (n >= 1024) return (n / 1024).toFixed(1) + ' KB'
  return n + ' B'
}

function fmtDuration(ms?: number): string {
  if (!ms) return '—'
  const s = Math.round(ms / 1000)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

// ---------------------------------------------------------------- 下载

const DL_KINDS = ['video', 'cover', 'audio'] as const
type DlKind = (typeof DL_KINDS)[number]

const DL_LABEL_KEY: Record<DlKind, string> = {
  video: 'ub.dl.video',
  cover: 'ub.dl.cover',
  audio: 'ub.dl.audio',
}

type DlState =
  | { status: 'busy' }
  | { status: 'ok'; files: DownloadFile[] }
  | { status: 'err'; error: string }

function dlKey(id: string, kind: DlKind): string {
  return `${id}:${kind}`
}

/** 一行三个下载按钮 + 各自的结果 (文件名/大小/复制路径)。 */
function DownloadButtons(props: {
  awemeId: string
  states: Record<string, DlState>
  disabled?: boolean
  onDownload: (id: string, kind: DlKind) => void
}) {
  return (
    <div>
      <div className="row" style={{ gap: 4 }}>
        {DL_KINDS.map((kind) => {
          const st = props.states[dlKey(props.awemeId, kind)]
          return (
            <Button
              key={kind}
              size="sm"
              kind="ghost"
              busy={st?.status === 'busy'}
              disabled={props.disabled}
              title={t('ub.dl.title', { label: t(DL_LABEL_KEY[kind]) })}
              onClick={() => props.onDownload(props.awemeId, kind)}
            >
              {t(DL_LABEL_KEY[kind])}
            </Button>
          )
        })}
      </div>
      {DL_KINDS.map((kind) => {
        const st = props.states[dlKey(props.awemeId, kind)]
        if (!st || st.status === 'busy') return null
        if (st.status === 'err') {
          return (
            <div key={kind} style={{ color: 'var(--bad)', fontSize: 11, marginTop: 2 }}>
              {t('ub.dl.failed', { label: t(DL_LABEL_KEY[kind]), err: st.error })}
            </div>
          )
        }
        const f = st.files[0]
        return (
          <div
            key={kind}
            className="muted hint"
            style={{
              fontSize: 11,
              marginTop: 2,
              display: 'flex',
              gap: 4,
              alignItems: 'center',
              flexWrap: 'wrap',
            }}
          >
            <span>
              {t(DL_LABEL_KEY[kind])} ✓ {f?.file || t('ub.done')}
              {f?.bytes !== undefined ? ` · ${fmtBytes(f.bytes)}` : ''}
            </span>
            {f?.path ? <CopyButton text={f.path} label={t('ub.btn.copy_path')} /> : null}
          </div>
        )
      })}
    </div>
  )
}

/** 单条作品的详情面板: 封面 / 文案 / 作者 / 四项互动 / 发布时间 / 播放地址 / 下载。 */
function WorkDetail(props: {
  item: AwemeItem
  nickname?: string
  dlStates: Record<string, DlState>
  dlDisabled: boolean
  onDownload: (id: string, kind: DlKind) => void
}) {
  const item = props.item
  const id = item.aweme_id || ''
  const cover = coverOf(item)
  const st = statsOf(item)
  const isImage =
    item.kind === 'image_text' || item.media_type === 68 || (item.images?.length ?? 0) > 0
  // 列表数据是 slim_aweme, 通常没有直链; 退到 share_url / 抖音作品页, 保证可打开可复制。
  const playUrl =
    item.play_url || item.share_url || (id ? `https://www.douyin.com/video/${id}` : '')
  const author = item.author?.nickname || props.nickname || '—'

  return (
    <div className="grid equal-2 dense" style={{ gap: 16, alignItems: 'start' }}>
      <div style={{ minWidth: 0, maxWidth: 300 }}>
        {cover ? (
          <img
            src={cover}
            alt={t('ub.alt.cover')}
            style={{
              width: '100%',
              display: 'block',
              borderRadius: 8,
              border: '1px solid var(--line)',
            }}
          />
        ) : (
          <Empty label={t('ub.no_cover')} />
        )}
      </div>

      <div style={{ minWidth: 0 }}>
        <div className="row" style={{ gap: 6, marginBottom: 8 }}>
          <Badge tone={isImage ? 'warn' : 'ok'}>{isImage ? t('ub.image_text') : t('ub.video')}</Badge>
          {item.duration_ms ? (
            <Badge tone="neutral">{fmtDuration(item.duration_ms)}</Badge>
          ) : null}
          {id ? <Mono title={id}>{id}</Mono> : null}
        </div>

        <div className="clamp-3" style={{ fontWeight: 600, marginBottom: 6, whiteSpace: 'pre-wrap' }}>
          {item.desc || t('ub.no_desc')}
        </div>

        <div className="muted hint" style={{ marginBottom: 10 }}>
          {t('ub.author')} <strong>{author}</strong>
          {item.author?.uid ? (
            <>
              {' · '}
              uid <Mono>{String(item.author.uid)}</Mono>
            </>
          ) : null}
        </div>

        <StatRow min={100}>
          <StatTile label={t('ub.stat.like')} value={fmtNum(st.digg_count)} />
          <StatTile label={t('ub.stat.comment')} value={fmtNum(st.comment_count)} />
          <StatTile label={t('ub.stat.collect')} value={fmtNum(st.collect_count)} />
          <StatTile label={t('ub.stat.share')} value={fmtNum(st.share_count ?? st.forward_count)} />
        </StatRow>

        <div className="muted hint" style={{ marginTop: 10 }}>
          {t('ub.published_at')} {fmtTime(item.create_time)}
        </div>

        {item.music?.title ? (
          <div className="muted hint" style={{ marginTop: 6 }}>
            {t('ub.music')} {item.music.title}
            {item.music.author ? ` · ${item.music.author}` : ''}
          </div>
        ) : null}

        {playUrl ? (
          <div style={{ marginTop: 12 }}>
            <div className="hint" style={{ marginBottom: 4 }}>
              {t('ub.play_url')}
            </div>
            <div className="row" style={{ gap: 6 }}>
              <Mono title={playUrl}>
                {playUrl.length > 60 ? playUrl.slice(0, 60) + '…' : playUrl}
              </Mono>
              <CopyButton text={playUrl} label={t('ub.btn.copy')} />
              {safeExternalUrl(playUrl) && (
                <a
                  className="btn btn-ghost btn-sm"
                  href={safeExternalUrl(playUrl)}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  {t('ub.btn.open')}
                </a>
              )}
            </div>
            {!item.play_url ? (
              <div className="hint" style={{ marginTop: 4 }}>
                {t('ub.no_direct_link_hint')}
              </div>
            ) : null}
          </div>
        ) : null}

        <div style={{ marginTop: 12 }}>
          <div className="hint" style={{ marginBottom: 4 }}>
            {t('ub.download')}
          </div>
          <DownloadButtons
            awemeId={id}
            states={props.dlStates}
            disabled={props.dlDisabled || !id}
            onDownload={props.onDownload}
          />
        </div>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- tab 数据

interface TabState<T> {
  data: T | null
  loading: boolean
  error: unknown
  loaded: boolean
  /** 后端 HTTP 200 但带 error 时, 作为「备注」展示, 不冒充加载失败。 */
  note: string
}

/**
 * 每个 tab 一份独立状态。
 * - `load` 默认只请求一次 (loaded=true 后直接复用), 刷新时传 force=true。
 * - `inFlight` 是 ref 而不是 state: StrictMode 下 effect 会跑两次, 靠 state 拦不住重复请求。
 */
function useLazyTab<T>(initial: T | null, initialLoaded: boolean) {
  const [state, setState] = useState<TabState<T>>({
    data: initial,
    loading: false,
    error: null,
    loaded: initialLoaded,
    note: '',
  })
  const stateRef = useRef(state)
  stateRef.current = state
  const inFlight = useRef(false)
  const pendingForce = useRef<(() => Promise<{ data: T; note?: string }>) | null>(null)
  const alive = useRef(true)

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  const load = async (
    loader: () => Promise<{ data: T; note?: string }>,
    force = false,
  ): Promise<{ dropped: boolean }> => {
    if (inFlight.current) {
      // 在飞期间的 force 请求不能静默丢掉: 合并为 1 次, 待当前请求结束后补跑。
      if (force) {
        pendingForce.current = loader
        setState((s) => ({ ...s, note: t('ub.lazy.merged_refresh') }))
      }
      return { dropped: true }
    }
    if (stateRef.current.loaded && !force) return { dropped: false }
    inFlight.current = true
    setState((s) => ({ ...s, loading: true, error: null }))
    try {
      const r = await loader()
      if (!alive.current) return { dropped: false }
      setState({
        data: r.data,
        loading: false,
        error: null,
        loaded: true,
        note: r.note ?? '',
      })
    } catch (e) {
      if (!alive.current) return { dropped: false }
      // 出错也算「加载过」: 否则 effect 会因为 loaded=false 反复重试, 把风控打到爆。
      setState((s) => ({ ...s, loading: false, error: e, loaded: true }))
    } finally {
      inFlight.current = false
      const pending = pendingForce.current
      pendingForce.current = null
      if (pending && alive.current) void load(pending, true).catch(() => {})
    }
    return { dropped: false }
  }

  /** 采集流程还在跑时, 父组件会持续更新 job.posts; 用它把新数据同步进来。 */
  const setData = (data: T | null) => {
    setState((s) => ({ ...s, data, loaded: true, error: null }))
  }

  return { state, load, setData }
}

type TabKey = 'posts' | 'favs' | 'mixes'

// ---------------------------------------------------------------- 查看面板

// ---------------------------------------------------------------- 结果快照 API

const UB_TASKS_API = '/api/user/batch/tasks'

interface UbListResp {
  tasks?: UbTaskRow[]
  running_excluded?: number
  legacy?: boolean
  legacy_unscoped?: boolean
  total?: number
  account_scoped?: boolean
}

interface UbUpsertResp {
  tasks?: UbTaskRow[]
  conflicts?: string[]
  skipped?: { task_id: string; reason: string }[]
}

interface UbItemsResp {
  items?: { item_id: string; title?: string | null; payload?: Record<string, unknown> | null }[]
  snapshot_count?: number | null
  total?: number
  missing?: number
  legacy?: boolean
}

function newTaskId(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID()
    }
  } catch {
    /* 非安全上下文降级 */
  }
  return `t-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

function newBatchId(): string {
  return `b-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
}

async function ubPostTasks(tasks: Record<string, unknown>[]): Promise<UbUpsertResp> {
  return api.post<UbUpsertResp>(UB_TASKS_API, { tasks })
}

async function ubGetTasks(params: Record<string, unknown>): Promise<UbListResp> {
  return api.get<UbListResp>(UB_TASKS_API, params)
}

async function ubGetItems(taskId: string, kind: 'post' | 'favorite' | 'mix',
                          limit = 50, offset = 0): Promise<UbItemsResp> {
  return api.get<UbItemsResp>(
    `${UB_TASKS_API}/${encodeURIComponent(taskId)}/items`,
    { kind, limit, offset })
}

/** 明细 404（旧后端 / 任务不可见）统一回显 task_id, 不吞成泛化「请求失败」。 */
async function ubGetItemsOrInvisible(taskId: string,
                                     kind: 'post' | 'favorite' | 'mix',
                                     limit = 50,
                                     offset = 0): Promise<UbItemsResp> {
  try {
    return await ubGetItems(taskId, kind, limit, offset)
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      const msg = `${t('ub.result.task_invisible')} · ${taskId}`
      throw new ApiError(404, msg, [msg], 'not_found')
    }
    throw e
  }
}

/** 采集表行也复用同一归因文案（只读服务端 posts_diff）。 */
function diffTextJob(j: Job): string {
  return diffText({
    task_id: j.taskId || j.id,
    state: 'done',
    posts_diff: j.postsDiff ?? null,
    posts_claimed: j.awemeCount === undefined ? null : j.awemeCount,
    posts_count: j.postsCount === undefined ? null : j.postsCount,
  })
}

/** 明细说明: 存量 / 快照差异 / 正文缺失三类, 同一行位可叠加。 */
function snapshotNote(r: UbItemsResp): string {
  const parts: string[] = []
  if (r.legacy) parts.push(t('ub.detail.note_legacy'))
  const snap = r.snapshot_count
  if (snap !== null && snap !== undefined && r.total !== undefined && r.total !== snap) {
    parts.push(t('ub.detail.note_diff', { snap, total: r.total }))
  }
  if (r.missing) parts.push(t('ub.detail.note_missing', { n: r.missing }))
  return parts.join(' · ')
}

function UserViewPanel(props: { job: Job; taskId?: string; onClose: () => void }) {
  const job = props.job
  const tid = props.taskId || job.taskId || ''
  const [tab, setTab] = useState<TabKey>('posts')
  const [detail, setDetail] = useState<AwemeItem | null>(null)

  const [dlMap, setDlMap] = useState<Record<string, DlState>>({})
  const [dlAll, setDlAll] = useState<{ busy: boolean; done: number; total: number }>({
    busy: false,
    done: 0,
    total: 0,
  })
  const cancelAllRef = useRef(false)
  const aliveRef = useRef(true)
  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
      cancelAllRef.current = true
    }
  }, [])

  // 明细一律读本地任务结果（ADR-5）, 不再依赖内存 posts。
  const posts = useLazyTab<AwemeItem[]>(null, false)
  const fav = useLazyTab<AwemeItem[]>(null, false)
  const mix = useLazyTab<MixItem[]>(null, false)

  async function fetchPosts(): Promise<{ data: AwemeItem[]; note?: string }> {
    const r = await ubGetItemsOrInvisible(tid, 'post', 50, 0)
    const items = (r.items || []).map((x) => (x.payload || {}) as unknown as AwemeItem)
    return { data: items, note: snapshotNote(r) }
  }

  async function fetchFavorites(): Promise<{ data: AwemeItem[]; note?: string }> {
    const r = await ubGetItemsOrInvisible(tid, 'favorite', 50, 0)
    const items = (r.items || []).map((x) => (x.payload || {}) as unknown as AwemeItem)
    return { data: items, note: snapshotNote(r) }
  }

  async function fetchMixes(): Promise<{ data: MixItem[]; note?: string }> {
    const r = await ubGetItemsOrInvisible(tid, 'mix', 50, 0)
    const items = (r.items || []).map((x) => (x.payload || {}) as unknown as MixItem)
    return { data: items, note: snapshotNote(r) }
  }

  // 首次切到某分类才请求本地明细; 已加载过时 useLazyTab 直接复用。
  useEffect(() => {
    if (tab === 'posts') void posts.load(fetchPosts)
    else if (tab === 'favs') void fav.load(fetchFavorites)
    else void mix.load(fetchMixes)
  }, [tab, tid])

  async function runDownload(id: string, kind: DlKind): Promise<void> {
    if (!id) return
    const key = dlKey(id, kind)
    setDlMap((m) => ({ ...m, [key]: { status: 'busy' } }))
    try {
      const r = await api.post<DownloadResp>('/api/download', {
        aweme_id: id,
        kind,
        category: 'user_batch',
      })
      if (!aliveRef.current) return
      for (const item of (r.files || [])) {
        if (item.file) {
          downloadFileToLocal('user_batch', item.file)
        }
      }
      setDlMap((m) => ({ ...m, [key]: { status: 'ok', files: r.files || [] } }))
    } catch (e) {
      if (!aliveRef.current) return
      setDlMap((m) => ({ ...m, [key]: { status: 'err', error: errMsg(e) } }))
    }
  }

  /** 串行下载当前 tab 的作品: 每个作品依次视频/封面/音频, 请求间隔 300ms。 */
  async function downloadAll(items: AwemeItem[]): Promise<void> {
    const list = items.filter((a) => a.aweme_id).slice(0, 50)
    const total = list.length * DL_KINDS.length
    if (!total) return
    cancelAllRef.current = false
    setDlAll({ busy: true, done: 0, total })
    let done = 0
    for (const a of list) {
      const id = a.aweme_id
      if (!id) continue
      for (const kind of DL_KINDS) {
        if (cancelAllRef.current || !aliveRef.current) {
          if (aliveRef.current) setDlAll({ busy: false, done, total })
          return
        }
        await runDownload(id, kind)
        done += 1
        if (aliveRef.current) setDlAll({ busy: true, done, total })
        if (!cancelAllRef.current && aliveRef.current) await sleep(300)
      }
    }
    if (aliveRef.current) setDlAll({ busy: false, done, total })
  }

  // 计数三级回退: 已加载条数 → 快照计数 → 加载中（未加载不得显示 0）。
  const postsCount = posts.state.data?.length ?? job.postsCount
  const favCount = fav.state.data?.length ?? job.favCount
  const mixCount = mix.state.data?.length ?? job.mixCount
  const activeItems: AwemeItem[] =
    tab === 'favs' ? fav.state.data || [] : tab === 'posts' ? posts.state.data || [] : []
  const activeLoading =
    tab === 'posts' ? posts.state.loading : tab === 'favs' ? fav.state.loading : mix.state.loading
  const anyDlBusy = Object.values(dlMap).some((s) => s.status === 'busy')
  const hasDownloadable = activeItems.some((a) => a.aweme_id)

  const refreshActive = () => {
    if (tab === 'posts') {

      void posts.load(fetchPosts, true)
    } else if (tab === 'favs') {
      void fav.load(fetchFavorites, true)
    } else {
      void mix.load(fetchMixes, true)
    }
  }

  const renderAwemeTable = (items: AwemeItem[]) => (
    <>
      {items.length > 50 ? (
        <div className="muted hint" style={{ marginBottom: 6 }}>
          {t('ub.table.only_first_50', { n: items.length })}
        </div>
      ) : null}
      <Table
        rows={items.slice(0, 50)}
        rowKey={(r, i) => String(r.aweme_id || i)}
        empty={t('ub.empty.no_posts')}
        columns={[
          {
            key: 'desc',
            label: t('ub.col.title'),
            clip: 40,
            render: (a) => (
              <div>
                <button
                  type="button"
                  title={t('ub.table.detail_title')}
                  onClick={() => setDetail(a)}
                  style={{
                    background: 'none',
                    border: 'none',
                    padding: 0,
                    margin: 0,
                    color: 'inherit',
                    font: 'inherit',
                    fontSize: 12.5,
                    textAlign: 'left',
                    cursor: 'pointer',
                    whiteSpace: 'pre-wrap',
                    textDecoration: 'underline',
                    textDecorationStyle: 'dotted',
                    textDecorationColor: 'var(--fg3)',
                  }}
                >
                  {a.desc || t('ub.no_desc')}
                </button>
                {a.kind === 'image_text' ? (
                  <>
                    {' '}
                    <Badge tone="warn">{t('ub.image_text')}</Badge>
                  </>
                ) : null}
              </div>
            ),
          },
          {
            key: 'digg',
            label: t('ub.stat.like'),
            width: 64,
            num: true,
            shrink: true,
            render: (a) => <span>{fmtNum(statsOf(a).digg_count)}</span>,
          },
          {
            key: 'comment',
            label: t('ub.stat.comment'),
            width: 64,
            num: true,
            shrink: true,
            render: (a) => <span>{fmtNum(statsOf(a).comment_count)}</span>,
          },
          {
            key: 'collect',
            label: t('ub.stat.collect'),
            width: 64,
            num: true,
            shrink: true,
            render: (a) => <span>{fmtNum(statsOf(a).collect_count)}</span>,
          },
          {
            key: 'share',
            label: t('ub.stat.share'),
            width: 64,
            num: true,
            shrink: true,
            render: (a) => (
              <span>{fmtNum(statsOf(a).share_count ?? statsOf(a).forward_count)}</span>
            ),
          },
          {
            key: 'time',
            label: t('ub.col.published'),
            width: 96,
            shrink: true,
            render: (a) => (
              <span className="muted" style={{ fontSize: 12, whiteSpace: 'nowrap' }}>
                {fmtTime(a.create_time)}
              </span>
            ),
          },
          {
            key: 'dl',
            label: t('ub.col.download'),
            width: 186,
            shrink: true,
            render: (a) =>
              a.aweme_id ? (
                <DownloadButtons
                  awemeId={String(a.aweme_id)}
                  states={dlMap}
                  disabled={dlAll.busy}
                  onDownload={(id, kind) => {
                    void runDownload(id, kind)
                  }}
                />
              ) : (
                <span className="muted">—</span>
              ),
          },
        ]}
      />
    </>
  )

  return (
    <>
      <Modal
        open
        title={t('ub.modal.profile_title', { name: job.nickname || '—' })}
        width={980}
        onClose={() => {
          // 详情弹窗开着时, Esc 只关详情; 否则两层弹窗会被一起关掉。
          if (!detail) props.onClose()
        }}
      >
        <div
          className="row"
          style={{
            justifyContent: 'space-between',
            gap: 8,
            alignItems: 'center',
            flexWrap: 'wrap',
          }}
        >
          <div className="muted hint" style={{ flex: '1 1 300px', wordBreak: 'break-all' }}>
            {t('ub.profile_summary', {
              follower: fmtNum(job.follower),
              liked: fmtNum(job.favorited),
              posts: fmtNum(job.awemeCount),
            })}
            {job.secUid ? (
              <>
                {' · '}
                <Mono title={job.secUid}>
                  {job.secUid.length > 20 ? job.secUid.slice(0, 20) + '…' : job.secUid}
                </Mono>
              </>
            ) : null}
          </div>
          <div className="row" style={{ gap: 8 }}>
            <Button
              size="sm"
              kind={dlAll.busy ? 'danger' : 'primary'}
              disabled={!dlAll.busy && (tab === 'mixes' || !hasDownloadable || anyDlBusy)}
              title={
                tab === 'mixes'
                  ? t('ub.hint.mix_no_download')
                  : undefined
              }
              onClick={() => {
                if (dlAll.busy) cancelAllRef.current = true
                else void downloadAll(activeItems)
              }}
            >
              {dlAll.busy
                ? t('ub.dl.stop', { done: dlAll.done, total: dlAll.total })
                : t('ub.dl.all')}
            </Button>
            <Button
              size="sm"
              kind="ghost"
              busy={activeLoading}
              disabled={dlAll.busy}
              onClick={refreshActive}
            >
              {t('ub.btn.refresh')}
            </Button>
          </div>
        </div>

        {dlAll.total > 0 ? (
          <div className="muted hint" style={{ marginBottom: 8 }}>
            {t('ub.dl.progress', { done: dlAll.done, total: dlAll.total })}
            {dlAll.busy
              ? t('ub.dl.state_running')
              : dlAll.done >= dlAll.total
                ? t('ub.dl.state_done')
                : t('ub.dl.state_stopped')}
          </div>
        ) : null}

        <Tabs
          tabs={[
            { key: 'posts', label: t('ub.tab.posts'), count: postsCount },
            { key: 'favs', label: t('ub.tab.favs'), count: favCount },
            { key: 'mixes', label: t('ub.tab.mixes'), count: mixCount },
          ]}
          active={tab}
          onChange={(k) => setTab(k as TabKey)}
        />

        {tab === 'posts' ? (
          <Stack gap={10}>
            <Async
              loading={posts.state.loading}
              error={posts.state.error}
              data={posts.state.data}
              empty={!posts.state.data?.length}
              emptyLabel={t('ub.empty.posts_none')}
              onRetry={() => {

                void posts.load(fetchPosts, true)
              }}
            >
              {(items) => renderAwemeTable(items)}
            </Async>
            {posts.state.note ? (
              <div className="muted hint">{t('ub.api_note', { note: posts.state.note })}</div>
            ) : null}
          </Stack>
        ) : tab === 'favs' ? (
          <Stack gap={10}>
            <Async
              loading={fav.state.loading || !fav.state.loaded}
              error={fav.state.error}
              data={fav.state.data}
              empty={!fav.state.data?.length}
              emptyLabel={t('ub.empty.favs_none')}
              onRetry={() => void fav.load(fetchFavorites, true)}
            >
              {(items) => renderAwemeTable(items)}
            </Async>
            {fav.state.note ? <div className="muted hint">{t('ub.api_note', { note: fav.state.note })}</div> : null}
          </Stack>
        ) : (
          <Stack gap={10}>
            <Async
              loading={mix.state.loading || !mix.state.loaded}
              error={mix.state.error}
              data={mix.state.data}
              empty={!mix.state.data?.length}
              emptyLabel={t('ub.empty.mixes_none')}
              onRetry={() => void mix.load(fetchMixes, true)}
            >
              {(mixes) => (
                <Grid min={190}>
                  {mixes.map((m, i) => {
                    const mixId = m.mix_id || ''
                    const cover = m.cover || ''
                    return (
                      <div key={mixId || String(i)} className="card">
                        {cover ? (
                          <img
                            src={cover}
                            alt={m.name || t('ub.mix_cover_alt')}
                            loading="lazy"
                            style={{
                              width: '100%',
                              aspectRatio: '16 / 9',
                              objectFit: 'cover',
                              display: 'block',
                              borderBottom: '1px solid var(--line)',
                            }}
                          />
                        ) : (
                          <div
                            className="muted hint"
                            style={{
                              padding: '18px 10px',
                              textAlign: 'center',
                              borderBottom: '1px solid var(--line)',
                            }}
                          >
                            {t('ub.no_cover')}
                          </div>
                        )}
                        <div style={{ padding: '9px 11px' }}>
                          <div
                            style={{
                              fontWeight: 600,
                              fontSize: 13,
                              wordBreak: 'break-word',
                            }}
                          >
                            {m.name || t('ub.mix_unnamed')}
                          </div>
                          <div className="muted hint" style={{ marginTop: 3 }}>
                            {m.video_count === undefined
                              ? '—'
                              : t('ub.mix_count', { n: fmtNum(m.video_count) })}
                          </div>
                          {mixId ? (
                            <div className="row" style={{ gap: 6, marginTop: 6 }}>
                              <Mono title={mixId}>
                                {mixId.length > 16 ? mixId.slice(0, 16) + '…' : mixId}
                              </Mono>
                              <CopyButton text={mixId} label={t('ub.btn.copy_id')} />
                            </div>
                          ) : null}
                        </div>
                      </div>
                    )
                  })}
                </Grid>
              )}
            </Async>
            {mix.state.note ? <div className="muted hint">{t('ub.api_note', { note: mix.state.note })}</div> : null}
          </Stack>
        )}
      </Modal>

      <Modal
        open={!!detail}
        title={t('ub.modal.detail_title', { id: detail?.aweme_id || '' })}
        width={780}
        onClose={() => setDetail(null)}
      >
        {detail ? (
          <WorkDetail
            item={detail}
            nickname={job.nickname}
            dlStates={dlMap}
            dlDisabled={dlAll.busy}
            onDownload={(id, kind) => {
              void runDownload(id, kind)
            }}
          />
        ) : null}
      </Modal>
    </>
  )
}

// ---------------------------------------------------------------- 页面

export default function UserBatch() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  const [lang] = useLang()
  const { user } = useAuth()
  const { showDetails } = useViewMode()
  const isAdmin = user?.role === 'admin'
  const isVip0 = !isAdmin && (user?.vip_level ?? 0) < 1
  const [showVipModal, setShowVipModal] = useState(false)

  const pageActive = usePageActive()
  const { activeAccountId: accountId } = useAccount()
  const [raw, setRaw] = useState('')
  // 分区态与选中态放 URL（使用 ub_tab 避免与 ContentStudio 的 ?tab=user 冲突）: 刷新/返回后仍能恢复（ADR-7）。
  const [params, setParams] = useSearchParams()
  const [cachedParams, setCachedParams] = useState(() => ({
    taskParam: params.get('task') || '',
    rawTab: params.get('ub_tab') || '',
    taskFilter: params.get('task_id') || '',
    secFilter: params.get('sec_uid') || '',
    hoursFilter: params.get('hours') || '',
  }))
  useEffect(() => {
    if (!pageActive) return
    setCachedParams({
      taskParam: params.get('task') || '',
      rawTab: params.get('ub_tab') || '',
      taskFilter: params.get('task_id') || '',
      secFilter: params.get('sec_uid') || '',
      hoursFilter: params.get('hours') || '',
    })
  }, [params, pageActive])
  const taskParam = pageActive ? (params.get('task') || '') : cachedParams.taskParam
  const rawTab = pageActive ? (params.get('ub_tab') || '') : cachedParams.rawTab
  const sec: BatchStep =
    rawTab === 'result' || Boolean(taskParam)
      ? 'result'
      : rawTab === 'collect'
        ? 'collect'
        : 'resolve'
  // 检索条件同样放 URL: 输入即生效, 刷新/切分区后仍保留（spec 5.1.1.4）。
  const taskFilter = pageActive ? (params.get('task_id') || '') : cachedParams.taskFilter
  const secFilter = pageActive ? (params.get('sec_uid') || '') : cachedParams.secFilter
  const hoursFilter = pageActive ? (params.get('hours') || '') : cachedParams.hoursFilter
  const hoursNum = Number(hoursFilter)
  const hoursValue = hoursFilter && Number.isFinite(hoursNum) && hoursNum > 0 ? hoursNum : 0
  const hasFilter = Boolean(taskFilter || secFilter || hoursValue)
  const filterCond = [
    taskFilter ? t('ub.filter.cond_task', { v: taskFilter }) : '',
    secFilter ? t('ub.filter.cond_sec', { v: secFilter }) : '',
    hoursValue ? t('ub.filter.cond_hours', { v: hoursValue }) : '',
  ].filter(Boolean).join(' · ')
  const setFilter = (key: 'task_id' | 'sec_uid' | 'hours', value: string) => {
    if (!pageActive) return
    const next = new URLSearchParams(params)
    const v = value.trim()
    if (v) next.set(key, v)
    else next.delete(key)
    setParams(next, { replace: true })
  }
  const setSec = (k: BatchStep) => {
    if (!pageActive) return
    const next = new URLSearchParams(params)
    next.set('ub_tab', k)
    if (k !== 'result') next.delete('task')
    setParams(next, { replace: true })
  }
  const setTask = (tid: string | null) => {
    if (!pageActive) return
    const next = new URLSearchParams(params)
    if (tid) {
      next.set('ub_tab', 'result')
      next.set('task', tid)
    } else {
      next.delete('task')
    }
    setParams(next, { replace: true })
  }
  const [resolvedProfiles, setResolvedProfiles] = useState<ResolvedCreator[]>([])
  const [resolving, setResolving] = useState(false)
  const [resolveError, setResolveError] = useState('')
  const [batchConfirmed, setBatchConfirmed] = useState(false)
  const [collectPosts, setCollectPosts] = useState(true)
  const [collectFavs, setCollectFavs] = useState(true)
  const [collectMixes, setCollectMixes] = useState(true)
  const [maxItemsLimit, setMaxItemsLimit] = useState(String(MAX_ITEMS))
  const [conc, setConc] = useState('3')
  const [jobs, setJobs] = useState<Job[]>([])
  const [resultRows, setResultRows] = useState<UbTaskRow[]>([])
  const [resultMsg, setResultMsg] = useState('')
  const [legacyFallback, setLegacyFallback] = useState(false)
  const [csvMsg, setCsvMsg] = useState('')
  const [running, setRunning] = useState(false)
  const [stopping, setStopping] = useState(false)

  /** 只用来驱动「进行中」那几行的秒数刷新, 不参与任何计算。 */
  const [, forceTick] = useState(0)

  // 队列必须放在 ref 里: 并发 worker 是 async 的, 靠 state 读会拿到旧快照。
  const jobsRef = useRef<Job[]>([])
  const nextIdxRef = useRef(0)
  const runningRef = useRef(false)
  const stopRef = useRef(false)
  const resolveSeqRef = useRef(0)
  const collectOptsRef = useRef({
    posts: true,
    favs: true,
    mixes: true,
    maxItems: MAX_ITEMS,
  })
  /** 检索请求序号: 只让最后一次响应落到 UI, 避免连输时旧结果回写。 */
  const seqRef = useRef(0)

  /** 结果查询参数: task_id / sec_uid / 时间窗三条件可组合（0 = 不限）。 */
  const resultQuery = (extra?: Record<string, unknown>): Record<string, unknown> => ({
    limit: 100,
    task_id: taskFilter || undefined,
    sec_uid: secFilter || undefined,
    hours: hoursValue || undefined,
    ...extra,
  })

  /** 结果分区唯一数据源: 纯本地只读 (0 上游请求)。 */
  const refreshResults = async (): Promise<void> => {
    const seq = ++seqRef.current
    try {
      let r = await ubGetTasks(resultQuery())
      if (seq !== seqRef.current) return
      let rows = r.tasks || []
      let fallback = false
      // 带账号时后端默认不返回存量派生行; 仅在本账号 0 行时显式降级一次。
      if (!rows.length) {
        const r2 = await ubGetTasks(resultQuery({ include_legacy: 2 }))
        if (seq !== seqRef.current) return
        const rows2 = r2.tasks || []
        if (rows2.length) {
          r = r2
          rows = rows2
          fallback = r2.legacy_unscoped === true
        }
      }
      setResultRows(rows)
      setLegacyFallback(fallback)
      const n = r.running_excluded || 0
      if (n > 0) setResultMsg(t('ub.result.running_excluded', { n }))
      else if (rows.length || hasFilter) setResultMsg('')
      else setResultMsg(t('ub.result.none'))
    } catch {
      if (seq !== seqRef.current) return
      setLegacyFallback(false)
      // 旧后端 / 任务不可见: 回显生效 task_id, 不只给一句泛化失败。
      const tid = taskParam
      setResultMsg([t('ub.result.restore_failed'), tid,
                    t('ub.result.task_invisible')].filter(Boolean).join(' · '))
    }
  }

  /**
   * 上次生效的账号 id。首屏 '' → 真实 id 属于初始化而非切号,
   * 否则会 remove 掉 URL 里的 ?task=, 刷新后明细打不开（T15.3 / ADR-7）。
   */
  const prevAccountRef = useRef('')

  useEffect(() => {
    const prev = prevAccountRef.current
    prevAccountRef.current = accountId
    const accountChanged = Boolean(prev) && prev !== accountId
    stopRef.current = true
    runningRef.current = false
    jobsRef.current = []
    nextIdxRef.current = 0
    resolveSeqRef.current += 1
    setJobs([])
    setRunning(false)
    setStopping(false)
    setResolving(false)
    setResolvedProfiles([])
    setResolveError('')
    setBatchConfirmed(false)
    if (accountChanged) {
      setTask(null)
      setResultRows([])
      setResultMsg('')
      setLegacyFallback(false)
    }
    setCsvMsg('')
    void refreshResults()
  }, [accountId])

  const targets = useMemo(() => extractTargets(raw), [raw])

  const handleRawChange = (v: string) => {
    setRaw(v)
    setBatchConfirmed(false)
    setResolveError('')
    if (!v.trim()) setResolvedProfiles([])
  }

  /** 第 1 步预解析博主主页档案（最多预检前 5 个目标，避免大批量触发风控）。 */
  const resolveTargets = async () => {
    if (resolving) return
    const list = extractTargets(raw)
    if (!list.length) {
      setResolveError(t('opsEx.ub.errEmptyInput'))
      return
    }
    const mySeq = ++resolveSeqRef.current
    setResolving(true)
    setResolveError('')
    const sample = list.slice(0, 5)
    const found: ResolvedCreator[] = []
    const errs: string[] = []
    for (const target of sample) {
      if (mySeq !== resolveSeqRef.current) return
      let pf: ProfileResp | null = null
      let stageErr: unknown = null
      try {
        pf = await api.get<ProfileResp>('/api/user/profile', { target })
      } catch (e) {
        stageErr = e
      }
      if (mySeq !== resolveSeqRef.current) return
      const secUid = pf?.identity?.sec_uid || ''
      if (!secUid) {
        errs.push(`${target.slice(0, 36)}：${identityFailText(pf, stageErr)}`)
        continue
      }
      const p = pf?.profile || {}
      found.push({
        target,
        secUid,
        nickname: p.nickname || pf?.identity?.nickname || t('opsEx.ub.unknownCreator'),
        displayId: p.display_id,
        avatar: p.avatar,
        follower: p.follower_count,
        favorited: p.total_favorited,
        awemeCount: p.aweme_count ?? pf?.aweme_count,
        ipLocation: p.ip_location,
      })
    }
    if (mySeq !== resolveSeqRef.current) return
    setResolvedProfiles(found)
    if (!found.length) {
      setResolveError(errs[0] || t('opsEx.ub.errResolveFail'))
    } else if (errs.length) {
      setResolveError(t('opsEx.ub.errResolvePartial', { ok: found.length, err: errs.length, first: errs[0] }))
    }
    setResolving(false)
  }

  useEffect(() => {
    if (!running) return
    const t = window.setInterval(() => forceTick((n) => n + 1), 500)
    return () => window.clearInterval(t)
  }, [running])

  const patchJob = (id: string, patch: Partial<Job>) => {
    const next = jobsRef.current.map((j) => (j.id === id ? { ...j, ...patch } : j))
    jobsRef.current = next
    setJobs(next)
  }

  useEffect(() => {
    if (sec === 'result') void refreshResults()
  }, [sec, taskFilter, secFilter, hoursValue])

  /** 采一个目标: profile → posts → favorites → mixes, 严格串行, 避免单号瞬间 4 连击。 */
  const collectOne = async (id: string, target: string) => {
    const t0 = Date.now()
    const cur = jobsRef.current.find((j) => j.id === id)
    let taskId = cur?.taskId || newTaskId()
    const batchId = cur?.batchId || ''
    patchJob(id, { status: 'running', startedAt: t0, taskId })

    /** 上报快照; 冲突或瞬时失败时换新 task_id 重试一次。 */
    const report = async (payload: Record<string, unknown>): Promise<UbTaskRow | null> => {
      try {
        const res = await ubPostTasks([{ ...payload, task_id: taskId,
                                         batch_id: batchId, target }])
        const row = res.tasks?.[0]
        if (row) return row
      } catch {
        /* 落到下方重试 */
      }
      try {
        taskId = newTaskId()
        patchJob(id, { taskId })
        const res = await ubPostTasks([{ ...payload, task_id: taskId,
                                         batch_id: batchId, target }])
        patchJob(id, { regError: t('opsEx.ub.regRetry') })
        return res.tasks?.[0] || null
      } catch (e2) {
        patchJob(id, { regError: t('opsEx.ub.regFail', { err: errMsg(e2) }) })
        return null
      }
    }

    // —— 1. 档案。拿不到 sec_uid 就走失败分支, 但必须带上可诊断证据。
    let secUid = ''
    let claimed: number | null = null
    let profileResp: ProfileResp | null = null
    let stageErr: unknown = null
    try {
      profileResp = await api.get<ProfileResp>('/api/user/profile', { target })
      secUid = profileResp.identity?.sec_uid || ''
      const p = profileResp.profile || {}
      claimed = p.aweme_count ?? profileResp.aweme_count ?? null
      if (secUid) {
        patchJob(id, {
          secUid,
          nickname: p.nickname || profileResp.identity?.nickname || '—',
          displayId: p.display_id,
          follower: p.follower_count,
          favorited: p.total_favorited,
          awemeCount: claimed ?? undefined,
        })
      }
    } catch (e) {
      stageErr = e
    }
    if (!secUid) {
      const elapsed = Date.now() - t0
      // 不再只抛「没解析出 sec_uid」: reason_code / upstream_status / 原文一起回显
      const failText = identityFailText(profileResp, stageErr)
      patchJob(id, { status: 'failed', error: failText, elapsedMs: elapsed })
      await report({ state: 'failed', sec_uid: null, started_at: t0 / 1000,
                     elapsed_ms: elapsed, err: failText })
      return
    }

    await report({ state: 'running', sec_uid: secUid, started_at: t0 / 1000 })

    // —— 2~4. 三项数据互相独立, 一项挂不该毁掉整行, 各自 try 并记三态。
    const warns: string[] = []
    const opts = collectOptsRef.current

    let posts: AwemeItem[] = []
    let postsMeta: UbMeta = { state: 'not_collected', count: null, items: [] }
    let favMeta: UbMeta = { state: 'not_collected', count: null, items: [] }
    let mixMeta: UbMeta = { state: 'not_collected', count: null, items: [] }

    if (opts.posts) {
      try {
        const r = await api.get<PagedResp>('/api/user/posts', {
          target,
          max_items: opts.maxItems,
          page_size: 24,
          // 见文件头注释: 批量页要「这次采到的列表」, 不能吃上次的 done 游标
          resume: false,
          with_items: true,
        })
        posts = r.items || []
        postsMeta = {
          state: 'collected', count: posts.length, claimed,
          items: posts.map((a) => String(a.aweme_id || '')).filter(Boolean),
          error: r.error || null,
        }
        if (r.error) warns.push(t('ub.warn.posts', { err: r.error }))
        patchJob(id, { posts, postsCount: r.new ?? posts.length, postsMeta })
      } catch (e) {
        const err = errMsg(e)
        warns.push(t('ub.warn.posts', { err }))
        postsMeta = { state: 'failed', count: null, items: [], error: err, claimed }
        patchJob(id, { postsCount: 0, postsMeta })
      }
    }

    if (opts.favs) {
      try {
        const r = await api.get<PagedResp>('/api/user/favorites', {
          target,
          max_items: opts.maxItems,
          page_size: 18,
          resume: false,
          // 喜欢明细必须落库, 否则结果明细区查不到
          with_items: true,
        })
        const its = r.items || []
        favMeta = {
          state: 'collected', count: its.length,
          items: its.map((a) => String(a.aweme_id || '')).filter(Boolean),
          error: r.error || null,
        }
        if (r.error) warns.push(t('ub.warn.favs', { err: r.error }))
        patchJob(id, { favCount: r.new ?? r.total_known ?? its.length, favMeta })
      } catch (e) {
        const err = errMsg(e)
        warns.push(t('ub.warn.favs', { err }))
        favMeta = { state: 'failed', count: null, items: [], error: err }
        patchJob(id, { favMeta })
      }
    }

    if (opts.mixes) {
      try {
        const r = await api.get<MixesResp>('/api/user/mixes', { target })
        const its = r.mixes || []
        mixMeta = {
          state: 'collected', count: r.count ?? its.length,
          items: its.map((m) => String(m.mix_id || '')).filter(Boolean),
          error: r.error || null,
          truncated: (r.count ?? its.length) >= 20,
        }
        patchJob(id, { mixCount: r.count ?? its.length, mixMeta })
      } catch (e) {
        const err = errMsg(e)
        warns.push(t('ub.warn.mixes', { err }))
        mixMeta = { state: 'failed', count: null, items: [], error: err }
        patchJob(id, { mixMeta })
      }
    }

    const elapsed = Date.now() - t0
    const row = await report({
      state: 'done',
      sec_uid: secUid,
      nickname: jobsRef.current.find((j) => j.id === id)?.nickname || null,
      started_at: t0 / 1000,
      elapsed_ms: elapsed,
      posts: { state: postsMeta.state, count: postsMeta.count, claimed,
               done: true, items: postsMeta.items || [],
               error: postsMeta.error || null },
      favorite: { state: favMeta.state, count: favMeta.count,
                  items: favMeta.items || [], error: favMeta.error || null },
      mix: { state: mixMeta.state, count: mixMeta.count,
             items: mixMeta.items || [], error: mixMeta.error || null,
             truncated: mixMeta.truncated || (mixMeta.count || 0) >= 20 },
    })

    const finalPatch: Partial<Job> = {
      postsMeta, favMeta, mixMeta, elapsedMs: elapsed,
      warn: warns.length ? warns.join(' / ') : undefined,
    }
    if (row) {
      finalPatch.status = row.state
      finalPatch.postsDiff = row.posts_diff ?? null
      const pc = row.posts_count !== null && row.posts_count !== undefined
        ? row.posts_count : postsMeta.count
      finalPatch.postsCount = pc === null || pc === undefined ? 0 : pc
      finalPatch.favCount = row.fav_count ?? undefined
      finalPatch.mixCount = row.mix_count ?? undefined
      finalPatch.finishedAt = row.finished_at ?? undefined
      finalPatch.error = row.err || undefined
      finalPatch.errPosts = row.err_posts || undefined
      finalPatch.errFav = row.err_fav || undefined
      finalPatch.errMix = row.err_mix || undefined
    } else {
      finalPatch.status = 'partial'
    }
    patchJob(id, finalPatch)
  }

  /** 一个 worker 反复从队列里抢下一个下标, 抢不到就退出。 */
  const worker = async () => {
    for (;;) {
      // 停止 = 不再发起新请求; 已经发出去的那一轮让它跑完再落库
      if (stopRef.current) return
      const i = nextIdxRef.current++
      const job = jobsRef.current[i]
      if (!job) return
      await collectOne(job.id, job.target)
    }
  }

  const start = () => {
    if (isVip0) {
      setShowVipModal(true)
      return
    }
    if (runningRef.current) return
    const list = extractTargets(raw)
    if (!list.length) return
    if (!collectPosts && !collectFavs && !collectMixes) return

    collectOptsRef.current = {
      posts: collectPosts,
      favs: collectFavs,
      mixes: collectMixes,
      maxItems: Math.max(1, Number(maxItemsLimit) || MAX_ITEMS),
    }

    const batchId = newBatchId()
    const init: Job[] = list.map((t, i) => ({
      id: `${batchId}:${i}`, target: t, status: 'pending',
      taskId: newTaskId(), batchId,
    }))
    jobsRef.current = init
    setJobs(init)
    setTask(null)
    nextIdxRef.current = 0
    stopRef.current = false
    runningRef.current = true
    setRunning(true)
    setStopping(false)

    const n = Math.max(1, Math.min(8, Number(conc) || 1))
    void (async () => {
      await Promise.all(Array.from({ length: n }, () => worker()))
      runningRef.current = false
      setRunning(false)
      setStopping(false)
      void refreshResults()
    })()
  }

  const stop = () => {
    stopRef.current = true
    setStopping(true)
  }

  // ---------------------------------------------------------------- 汇总

  const doneCount = jobs.filter((j) => j.status === 'done').length
  const failedCount = jobs.filter((j) => j.status === 'failed').length
  const postsSum = jobs.reduce((n, j) => n + (j.postsCount || 0), 0)
  const favSum = jobs.reduce((n, j) => n + (j.favCount || 0), 0)

  const viewJob = jobs.find((j) => j.taskId === taskParam)
    || (resultRows.find((r) => r.task_id === taskParam)
      ? jobFromRow(resultRows.find((r) => r.task_id === taskParam) as UbTaskRow)
      : null)

  // ---------------------------------------------------------------- CSV

  /** 按当前检索条件翻页拉全量（上限 EXPORT_MAX）；行数不超已加载页时直接复用同源快照。 */
  const fetchAllForExport = async (): Promise<{ rows: UbTaskRow[]; total: number }> => {
    let total = resultRows.length
    const first = await ubGetTasks(resultQuery({ limit: 1, offset: 0 }))
    if (typeof first.total === 'number') total = first.total
    if (total <= resultRows.length) return { rows: resultRows, total: resultRows.length }
    const rows: UbTaskRow[] = []
    let offset = 0
    while (offset < total && offset < EXPORT_MAX) {
      const r = await ubGetTasks(resultQuery({ limit: 500, offset }))
      const chunk = r.tasks || []
      if (!chunk.length) break
      rows.push(...chunk)
      offset += chunk.length
    }
    return { rows, total }
  }

  const exportCsv = async (): Promise<void> => {
    if (!resultRows.length) return
    // 与结果分区同源: 数据来自同一份任务快照 (spec 5.4.1)
    let rows = resultRows
    let total = resultRows.length
    try {
      const all = await fetchAllForExport()
      rows = all.rows
      total = all.total
    } catch {
      /* 翻页失败时退回当前页快照, 不静默导出别的数据源 */
    }
    if (!rows.length) return
    const truncated = total > EXPORT_MAX
    const out = rows.length > EXPORT_MAX ? rows.slice(0, EXPORT_MAX) : rows
    setCsvMsg(truncated ? t('ub.csv.exported_first', { n: total, m: out.length }) : '')
    const head = [
      t('ub.csv.task_id'), t('ub.csv.target'), t('ub.csv.sec_uid'),
      t('ub.csv.nickname'), t('ub.csv.status'), t('ub.csv.fetched_posts'),
      t('ub.csv.profile_posts'), t('ub.csv.diff'), t('ub.csv.fav_state'),
      t('ub.csv.fav_count'), t('ub.csv.mix_state'), t('ub.csv.mix_count'),
      t('ub.csv.elapsed'), t('ub.csv.finished_at'), t('ub.csv.note'),
    ]
    const lines = [head.map(csvEscapeCell).join(',')]
    for (const r of out) {
      lines.push([
        r.task_id, r.target, r.sec_uid, r.nickname,
        r.legacy ? t('ub.result.legacy') : statusText(r.state),
        countCell(r.posts_state, r.posts_count), r.posts_claimed, diffText(r),
        countCell(r.fav_state, r.fav_count), r.fav_count,
        countCell(r.mix_state, r.mix_count), r.mix_count,
        r.elapsed_ms === null || r.elapsed_ms === undefined
          ? '' : (r.elapsed_ms / 1000).toFixed(1),
        r.finished_at ? new Date(r.finished_at * 1000).toISOString() : '',
        [r.err_posts, r.err_fav, r.err_mix, r.err].filter(Boolean).join(' / '),
      ].map(csvEscapeCell).join(','))
    }
    // \ufeff: 不加 BOM, Excel 打开中文表头会变乱码
    const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8;' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    // 文件名回显生效条件（task_id/hours），条件与内容一致（spec 5.4.3.2）
    const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')
    const taskIdTag = taskFilter ? `task-${taskFilter.slice(0, 8)}` : ''
    const hoursTag = hoursValue ? `h${hoursValue}` : ''
    const condTag = [taskIdTag, hoursTag].filter(Boolean).join('_')
    a.download = `user_batch_${condTag ? `${condTag}_` : ''}${stamp}.csv`
    a.click()
    // 立刻 revoke 在部分浏览器里会打断下载, 留 1 秒
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  // ---------------------------------------------------------------- 渲染

  const resolvedProfile = resolvedProfiles[0] ?? null
  const step1Done = Boolean(resolvedProfile || batchConfirmed || jobs.some((j) => Boolean(j.secUid)))
  const hasJobsOrResults = jobs.length > 0 || resultRows.length > 0 || Boolean(taskParam)
  const hasResults = resultRows.length > 0 || jobs.some((j) => j.status === 'done' || j.status === 'partial')
  const hasAnyScope = collectPosts || collectFavs || collectMixes

  const wizardSteps = useMemo<WizardStepDef<BatchStep>[]>(() => [
    {
      id: 'resolve',
      title: t('opsEx.ub.s1Title'),
      desc: t('opsEx.ub.s1Desc'),
      done: step1Done,
      badge: resolvedProfile
        ? resolvedProfiles.length > 1
          ? t('opsEx.ub.badgeResolvedN', { n: resolvedProfiles.length })
          : t('opsEx.ub.badgeResolved')
        : batchConfirmed
          ? t('opsEx.ub.badgeConfirmedN', { n: targets.length })
          : t('opsEx.ub.badgeInput'),
    },
    {
      id: 'collect',
      title: t('opsEx.ub.s2Title'),
      desc: t('opsEx.ub.s2Desc'),
      done: hasJobsOrResults,
      lockReason: t('opsEx.ub.s2Lock'),
      badge: running
        ? t('opsEx.ub.badgeCollecting', { done: doneCount, total: jobs.length })
        : jobs.length > 0
          ? t('opsEx.ub.badgeCollected', { done: doneCount, total: jobs.length })
          : resultRows.length > 0
            ? t('opsEx.ub.badgeHistory', { n: resultRows.length })
            : undefined,
    },
    {
      id: 'result',
      title: t('opsEx.ub.s3Title'),
      desc: t('opsEx.ub.s3Desc'),
      unlocked: hasJobsOrResults,
      done: hasResults,
      lockReason: t('opsEx.ub.s3Lock'),
      badge: resultRows.length > 0 ? t('opsEx.ub.badgeRecords', { n: resultRows.length }) : undefined,
    },
  ], [
    step1Done,
    resolvedProfile,
    resolvedProfiles.length,
    batchConfirmed,
    targets.length,
    hasJobsOrResults,
    running,
    doneCount,
    jobs.length,
    resultRows.length,
    hasResults,
    lang,
  ])

  const showElapsed = (j: Job): string => {
    if (j.elapsedMs !== undefined) return `${(j.elapsedMs / 1000).toFixed(1)}s`
    if (j.status === 'running' && j.startedAt) {
      return `${((Date.now() - j.startedAt) / 1000).toFixed(0)}s`
    }
    return '—'
  }

  return (
    <Page
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span>{t('ub.title')}</span>
            <HelpTipPopover
              size="md"
              title={t('opsEx.ub.helpTitle')}
              content={showDetails ? t('ub.desc') : t('opsEx.ub.simpleDesc')}
            />
          </span>
        }
        actions={
          showDetails ? <PageSettings prefixes={['collection.']} /> : undefined
        }
      >
      <Stack gap={10}>
        {isVip0 && (
          <div style={{
            padding: '10px 14px',
            borderRadius: 10,
            background: 'color-mix(in srgb, #f59e0b 12%, var(--bg2))',
            border: '1px solid color-mix(in srgb, #f59e0b 35%, transparent)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 10,
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ fontSize: 18 }}>💎</span>
              <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--fg)' }}>
                {t('opsEx.ub.vipGateTitle')}
              </span>
              <HelpTipPopover
                size="sm"
                title={t('opsEx.ub.vipTipTitle')}
                content={t('opsEx.ub.vipTipContent')}
              />
            </div>
            <button
              type="button"
              onClick={() => setShowVipModal(true)}
              className="btn btn-primary"
              style={{ padding: '6px 14px', fontSize: 12, whiteSpace: 'nowrap' }}
            >
              {t('opsEx.ub.vipUpgrade')}
            </button>
          </div>
        )}

      {/* 3 步顺序向导：解析博主主页 → 选择范围并启动采集 → 查看采集结果与批量下载 */}
      <StepWizardBar
        compact
        title={t('opsEx.ub.wizTitle')}
        steps={wizardSteps}
        activeId={sec}
        onChange={setSec}
      />

      {sec === 'resolve' && (
      <div className="wiz-panel-stage">
        <Card
          title={
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <span>{t('ub.targets.title')}</span>
              <HelpTipPopover
                size="sm"
                title={t('opsEx.ub.inputHelpTitle')}
                items={[
                  t('ub.targets.subtitle', { n: Number(maxItemsLimit) || MAX_ITEMS }),
                  t('opsEx.ub.inputHelpContent'),
                  t('ub.field.targets_hint'),
                ]}
              />
            </span>
          }
          actions={
            resultRows.length > 0 ? (
              <Button size="sm" kind="ghost" onClick={() => setSec('result')}>
                {t('opsEx.ub.viewExisting', { n: resultRows.length })}
              </Button>
            ) : undefined
          }
        >
          <div className="hstack" style={{ gap: 12, alignItems: 'flex-end' }}>
            <div style={{ flex: '1 1 420px', minWidth: 260 }}>
              <Field label={t('ub.field.targets_label')}>
                <div className="scroll" style={{ maxHeight: 220 }}>
                  <Textarea
                    value={raw}
                    onChange={handleRawChange}
                    rows={6}
                    disabled={running || resolving}
                    placeholder={'https://www.douyin.com/user/MS4wLjABAAAA...\nMS4wLjABAAAABBBBB...\nhttps://v.douyin.com/xxxx/'}
                  />
                </div>
              </Field>
            </div>

            <div
              className="hstack"
              style={{ gap: 8, flex: '0 0 auto', paddingBottom: 22, alignItems: 'center', flexWrap: 'wrap' }}
            >
              <Button
                kind="primary"
                busy={resolving}
                disabled={!targets.length || running}
                onClick={() => void resolveTargets()}
              >
                {resolving ? t('opsEx.ub.resolving') : targets.length > 1 ? t('opsEx.ub.resolvePreview', { n: Math.min(targets.length, 5) }) : t('opsEx.ub.resolveSingle')}
              </Button>
              {targets.length > 1 ? (
                <Button
                  kind="ghost"
                  size="sm"
                  disabled={running || resolving}
                  onClick={() => {
                    setBatchConfirmed(true)
                    setSec('collect')
                  }}
                >
                  {t('opsEx.ub.skipPrecheck', { n: targets.length })}
                </Button>
              ) : null}
              <Button
                kind="ghost"
                size="sm"
                disabled={running || resolving || !raw}
                onClick={() => handleRawChange('')}
              >
                {t('ub.btn.clear')}
              </Button>
            </div>
          </div>

          <span className="muted hint">
            {t('ub.detected_before')} <strong>{targets.length}</strong> {t('ub.detected_after')}
            {resolvedProfiles.length ? t('opsEx.ub.resolvedCountSuffix', { n: resolvedProfiles.length }) : ''}
          </span>

          {resolveError ? (
            <div
              style={{
                marginTop: 10,
                padding: '9px 12px',
                borderRadius: 8,
                border: '1px solid color-mix(in srgb, var(--bad, #ef4444) 35%, transparent)',
                background: 'color-mix(in srgb, var(--bad, #ef4444) 8%, var(--bg2))',
                color: 'var(--bad, #ef4444)',
                fontSize: 12.5,
                wordBreak: 'break-word',
              }}
            >
              ⚠️ {resolveError}
            </div>
          ) : null}
        </Card>

        {resolvedProfiles.length > 0 ? (
          <Card
            title={
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <span>{t('opsEx.ub.resolvedProfiles', { n: resolvedProfiles.length, extra: targets.length > resolvedProfiles.length ? ` / ${targets.length}` : '' })}</span>
                <HelpTipPopover
                  size="sm"
                  title={t('opsEx.ub.sampleTipTitle')}
                  content={
                    targets.length > resolvedProfiles.length
                      ? t('opsEx.ub.sampleTipMany', { n: resolvedProfiles.length, rest: targets.length - resolvedProfiles.length })
                      : t('opsEx.ub.sampleTipAll')
                  }
                />
              </span>
            }
            actions={
              <Button size="sm" kind="primary" onClick={() => setSec('collect')}>
                {t('opsEx.ub.nextStep2')}
              </Button>
            }
          >
            <Grid min={280}>
              {resolvedProfiles.map((p) => (
                <div
                  key={p.secUid}
                  className="card"
                  style={{ padding: 12, display: 'flex', flexDirection: 'column', gap: 10 }}
                >
                  <div className="row" style={{ gap: 10, alignItems: 'center' }}>
                    {p.avatar ? (
                      <img
                        src={p.avatar}
                        alt={p.nickname}
                        style={{
                          width: 44,
                          height: 44,
                          borderRadius: '50%',
                          objectFit: 'cover',
                          border: '1px solid var(--line)',
                          flexShrink: 0,
                        }}
                      />
                    ) : (
                      <div
                        style={{
                          width: 44,
                          height: 44,
                          borderRadius: '50%',
                          background: 'var(--bg3)',
                          border: '1px solid var(--line)',
                          display: 'inline-flex',
                          alignItems: 'center',
                          justifyContent: 'center',
                          fontWeight: 700,
                          fontSize: 16,
                          flexShrink: 0,
                        }}
                      >
                        {p.nickname.slice(0, 1)}
                      </div>
                    )}
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ fontWeight: 700, fontSize: 14, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {p.nickname}
                      </div>
                      <div className="muted hint" style={{ fontSize: 11.5 }}>
                        {p.displayId ? t('opsEx.ub.dyId', { id: p.displayId }) : t('opsEx.ub.profileResolved')}
                        {p.ipLocation ? ` · ${p.ipLocation}` : ''}
                      </div>
                    </div>
                    <Badge tone="ok">{t('opsEx.ub.badgeResolved')}</Badge>
                  </div>

                  <StatRow min={72}>
                    <StatTile label={t('opsEx.ub.statFollower')} value={fmtNum(p.follower)} />
                    <StatTile label={t('opsEx.ub.statLiked')} value={fmtNum(p.favorited)} />
                    <StatTile label={t('opsEx.ub.statWorks')} value={fmtNum(p.awemeCount)} />
                  </StatRow>

                  {showDetails && (
                    <div className="row" style={{ gap: 6, alignItems: 'center', justifyContent: 'space-between' }}>
                      <Mono title={p.secUid}>
                        {p.secUid.length > 26 ? `${p.secUid.slice(0, 26)}…` : p.secUid}
                      </Mono>
                      <CopyButton text={p.secUid} label={t('opsEx.ub.copySecUid')} />
                    </div>
                  )}
                </div>
              ))}
            </Grid>
          </Card>
        ) : null}

        <StepWizardFooter
          steps={wizardSteps}
          activeId={sec}
          onChange={setSec}
          pendingHint={t('opsEx.ub.pendStep1')}
          readyHint={
            resolvedProfile
              ? t('opsEx.ub.readyStep1Profile', { name: resolvedProfile.nickname, more: targets.length > 1 ? t('opsEx.ub.readyStep1More', { n: targets.length }) : '' })
              : t('opsEx.ub.readyStep1Targets', { n: targets.length })
          }
        />
      </div>
      )}

      {sec === 'collect' && (
      <div className="wiz-panel-stage">
      <Card
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <span>{t('opsEx.ub.scopeCardTitle')}</span>
            <HelpTipPopover
              size="sm"
              title={t('opsEx.ub.scopeHelpTitle')}
              content={t('opsEx.ub.scopeHelpContent', { n: targets.length, max: Number(maxItemsLimit) || MAX_ITEMS })}
            />
          </span>
        }
        actions={
          <Button size="sm" kind="ghost" disabled={running} onClick={() => setSec('resolve')}>
            {t('opsEx.ub.editList')}
          </Button>
        }
      >
        <Stack gap={12}>
          {resolvedProfiles.length > 0 ? (
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
              <span className="muted hint">{t('opsEx.ub.resolvedTargets')}</span>
              {resolvedProfiles.map((p) => (
                <Badge key={p.secUid} tone="ok">
                  {p.nickname}{p.awemeCount !== undefined ? t('opsEx.ub.worksCount', { n: fmtNum(p.awemeCount) }) : ''}
                </Badge>
              ))}
              {targets.length > resolvedProfiles.length ? (
                <Badge tone="neutral">{t('opsEx.ub.moreBatchResolve', { n: targets.length - resolvedProfiles.length })}</Badge>
              ) : null}
            </div>
          ) : targets.length > 0 ? (
            <div className="muted hint">
              {t('opsEx.ub.pendingTargetsPre')}<strong>{targets.length}</strong>{t('opsEx.ub.pendingTargetsPost')}
            </div>
          ) : (
            <div className="muted hint">
              {t('opsEx.ub.noTargetsHint')}
            </div>
          )}

          <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap', alignItems: 'center' }}>
            <Toggle checked={collectPosts} onChange={setCollectPosts} disabled={running} label={t('opsEx.ub.togglePosts')} />
            <Toggle checked={collectFavs} onChange={setCollectFavs} disabled={running} label={t('opsEx.ub.toggleFavs')} />
            <Toggle checked={collectMixes} onChange={setCollectMixes} disabled={running} label={t('opsEx.ub.toggleMixes')} />
          </div>

          <div
            className="hstack"
            style={{ gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}
          >
            <div style={{ width: 136, flex: '0 0 auto' }}>
              <Field label={t('opsEx.ub.maxItemsLabel')}>
                <Select
                  value={maxItemsLimit}
                  onChange={setMaxItemsLimit}
                  disabled={running}
                  options={[
                    { value: '20', label: t('opsEx.ub.maxN', { n: 20 }) },
                    { value: '50', label: t('opsEx.ub.maxN', { n: 50 }) },
                    { value: '100', label: t('opsEx.ub.maxN', { n: 100 }) },
                    { value: '200', label: t('opsEx.ub.maxN', { n: 200 }) },
                  ]}
                />
              </Field>
            </div>
            {showDetails && (
              <div style={{ width: 116, flex: '0 0 auto' }}>
                <Field label={t('ub.field.concurrency')}>
                  <Select
                    value={conc}
                    onChange={setConc}
                    disabled={running}
                    options={['1', '2', '3', '4', '5', '6', '7', '8'].map((v) => ({
                      value: v,
                      label: t('ub.concurrency_option', { n: v }),
                    }))}
                  />
                </Field>
              </div>
            )}
            <div className="hstack" style={{ gap: 8, paddingBottom: 2 }}>
              <Button kind="primary" onClick={start} disabled={!targets.length || !hasAnyScope || running}>
                {running ? t('ub.btn.collecting') : t('ub.btn.start')}
              </Button>
              {running ? (
                <Button kind="danger" onClick={stop} disabled={stopping}>
                  {stopping ? t('ub.btn.stopping') : t('ub.btn.stop')}
                </Button>
              ) : null}
              <Button kind="ghost" size="sm" disabled={!resultRows.length}
                      onClick={() => void exportCsv()}>
                {t('ub.btn.export_csv')}
              </Button>
            </div>
          </div>

          {!hasAnyScope ? (
            <div style={{ color: 'var(--warn, #d97706)', fontSize: 12 }}>
              {t('opsEx.ub.needOneScope')}
            </div>
          ) : null}

          <span className="muted hint">
            {t('ub.detected_before')} <strong>{targets.length}</strong> {t('ub.detected_after')}
            {jobs.length ? t('ub.queued', { n: jobs.length }) : ''}
            {running ? t('ub.progress_done', { done: doneCount, total: jobs.length }) : ''}
          </span>
        </Stack>
      </Card>

      {jobs.length ? (
        <StatRow min={130}>
          <StatTile label={t('ub.stat.total')} value={jobs.length} />
          <StatTile
            label={t('ub.stat.done')}
            value={doneCount}
            hint={failedCount ? t('ub.stat.failed_n', { n: failedCount }) : undefined}
          />
          <StatTile label={t('ub.stat.failed')} value={failedCount} />
          <StatTile
            label={t('ub.stat.total_posts')}
            value={fmtNum(postsSum)}
            hint={t('ub.stat.actual_this_run')}
          />
          <StatTile label={t('ub.stat.total_favs')} value={fmtNum(favSum)} />
        </StatRow>
      ) : null}

      <Card
        title={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <span>{t('ub.progress.title')}</span>
            <HelpTipPopover
              size="sm"
              title={t('opsEx.ub.queueHelpTitle')}
              content={running ? t('ub.progress.subtitle_running') : t('ub.progress.subtitle_idle')}
            />
          </span>
        }
      >
        {jobs.length === 0 ? (
          <Empty label={t('ub.empty.no_targets')} hint={t('ub.empty.no_targets_hint')} />
        ) : (
          <Table
            rows={jobs}
            rowKey={(r) => r.id}
            empty={t('ub.empty.no_targets')}
            columns={[
              {
                key: 'target',
                label: t('ub.col.target'),
                width: 190,
                clip: 34,
                render: (r) => (
                  <span className="mono" style={{ fontSize: 12, wordBreak: 'break-all' }} title={r.target}>
                    {r.target.length > 42 ? r.target.slice(0, 42) + '…' : r.target}
                  </span>
                ),
              },
              {
                key: 'nickname',
                label: t('ub.col.nickname'),
                width: 140,
                clip: 16,
                render: (r) => (
                  <span>
                    {r.nickname || '—'}
                    {r.displayId ? (
                      <span className="muted hint clamp-1" style={{ display: 'block' }}>
                        {r.displayId}
                      </span>
                    ) : null}
                  </span>
                ),
              },
              {
                key: 'status',
                label: t('ub.col.status'),
                width: 86,
                shrink: true,
                render: (r) => <Badge tone={statusTone(r.status)}>{statusText(r.status)}</Badge>,
              },
              {
                key: 'posts',
                label: t('ub.col.posts_count'),
                width: 96,
                num: true,
                shrink: true,
                render: (r) => (
                  <span title={diffTextJob(r)}>
                    {r.postsCount === undefined ? '—' : fmtNum(r.postsCount)}
                    {r.awemeCount !== undefined ? (
                      <span className="muted hint"> / {fmtNum(r.awemeCount)}</span>
                    ) : null}
                    {r.postsDiff ? (
                      <Badge tone="warn">{t('ub.res.diff')}</Badge>
                    ) : null}
                  </span>
                ),
              },
              {
                key: 'fav',
                label: t('ub.col.fav_count'),
                width: 96,
                num: true,
                shrink: true,
                // 三态口径与结果分区一致: 未加载 … / 未采集 / 失败 — / 数字
                render: (r) => (
                  <span className="num">
                    {countCell(r.favMeta?.state, r.favMeta?.count ?? r.favCount)}
                  </span>
                ),
              },
              {
                key: 'mix',
                label: t('ub.col.mix_count'),
                width: 116,
                num: true,
                shrink: true,
                render: (r) => (
                  <span className="num">
                    {countCell(r.mixMeta?.state, r.mixMeta?.count ?? r.mixCount)}
                    {r.mixMeta?.truncated ? (
                      <span className="muted hint" style={{ display: 'block', fontWeight: 400 }}>
                        {t('ub.mix.truncated')}
                      </span>
                    ) : null}
                  </span>
                ),
              },
              {
                key: 'elapsed',
                label: t('ub.col.elapsed'),
                width: 70,
                shrink: true,
                render: (r) => (
                  <span className="muted" style={{ whiteSpace: 'nowrap' }}>
                    {showElapsed(r)}
                  </span>
                ),
              },
              {
                key: 'err',
                label: t('ub.col.error'),
                render: (r) => {
                  const items: { k: string; v: string }[] = []
                  if (r.errPosts) items.push({ k: 'posts', v: r.errPosts })
                  if (r.errFav) items.push({ k: 'fav', v: r.errFav })
                  if (r.errMix) items.push({ k: 'mix', v: r.errMix })
                  if (items.length) {
                    return (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                        {items.map((it) => (
                          <span
                            key={it.k}
                            className="clip2"
                            style={{ color: 'var(--bad)', fontSize: 12, whiteSpace: 'pre-wrap' }}
                            title={it.v}
                          >
                            <Badge tone="bad">{it.k}</Badge> {it.v}
                          </span>
                        ))}
                      </div>
                    )
                  }
                  return r.error ? (
                    <span
                      className="clip2"
                      style={{ color: 'var(--bad)', fontSize: 12, whiteSpace: 'pre-wrap' }}
                      title={r.error}
                    >
                      {r.error}
                    </span>
                  ) : r.warn ? (
                    <span
                      className="clip2"
                      style={{ color: 'var(--warn)', fontSize: 12, whiteSpace: 'pre-wrap' }}
                      title={r.warn}
                    >
                      {r.warn}
                    </span>
                  ) : (
                    <span className="muted">—</span>
                  )
                },
              },
              {
                key: 'act',
                label: '',
                width: 112,
                shrink: true,
                render: (r) => (
                  <div className="row" style={{ gap: 4 }}>
                    <Button
                      size="sm"
                      kind="ghost"
                      disabled={!r.secUid}
                      onClick={() => setTask(r.taskId || null)}
                    >
                      {t('ub.btn.view')}
                    </Button>
                    {showDetails && r.secUid ? <CopyButton text={r.secUid} label={t('pageUi.secUid')} /> : null}
                  </div>
                ),
              },
            ]}
          />
        )}
      </Card>

      <StepWizardFooter
        steps={wizardSteps}
        activeId={sec}
        onChange={setSec}
        pendingHint={t('opsEx.ub.pendStep2')}
        readyHint={
          running
            ? t('opsEx.ub.badgeCollecting', { done: doneCount, total: jobs.length })
            : t('opsEx.ub.readyStep2')
        }
      />
      </div>
      )}

      {sec === 'result' ? (
      <div className="wiz-panel-stage">
        <Card
          title={
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <span>{t('ub.result.title')}</span>
              <HelpTipPopover
                size="sm"
                title={t('opsEx.ub.resHelpTitle')}
                content={t('opsEx.ub.resHelpContent')}
              />
            </span>
          }
          subtitle={resultMsg || undefined}
          actions={
            <div className="row" style={{ gap: 6 }}>
              <Button
                size="sm"
                kind="ghost"
                disabled={!resultRows.length}
                onClick={() => void exportCsv()}
              >
                {t('ub.btn.export_csv')}
              </Button>
              <Button size="sm" kind="ghost" onClick={() => void refreshResults()}>
                {t('common.refresh')}
              </Button>
            </div>
          }
        >
          {/* 检索区: 仅管理员完整视图显示底层 task_id / sec_uid 筛选 */}
          {showDetails && (
          <div
            className="hstack"
            style={{ gap: 10, flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: 8 }}
          >
            <div style={{ flex: '1 1 200px', minWidth: 150 }}>
              <Field label={t('pageUi.taskId')}>
                <Input
                  value={taskFilter}
                  onChange={(v) => setFilter('task_id', v)}
                  placeholder={t('pageUi.taskId')}
                />
              </Field>
            </div>
            <div style={{ flex: '1 1 200px', minWidth: 150 }}>
              <Field label={t('pageUi.secUid')}>
                <Input
                  value={secFilter}
                  onChange={(v) => setFilter('sec_uid', v)}
                  placeholder="MS4wLjAB…"
                />
              </Field>
            </div>
            <div style={{ width: 132, flex: '0 0 auto' }}>
              <Field label={t('ub.filter.hours')}>
                <Input
                  value={hoursFilter}
                  onChange={(v) => setFilter('hours', v)}
                  placeholder="24"
                />
              </Field>
            </div>
          </div>
          )}
          {hasFilter ? (
            <div className="muted hint" style={{ marginBottom: 8 }}>
              {t('ub.filter.applied', { cond: filterCond })}
            </div>
          ) : null}
          {csvMsg ? (
            <div className="muted hint" style={{ marginBottom: 8 }}>
              {csvMsg}
            </div>
          ) : null}
          {legacyFallback ? (
            <div className="muted hint" style={{ marginBottom: 8 }}>
              {t('ub.result.legacy_fallback')}
            </div>
          ) : null}
          {resultRows.length ? (
            <Table<UbTaskRow>
              rows={resultRows}
              rowKey={(r) => r.task_id}
              onRowClick={(r) => setTask(r.task_id)}
              empty={t('ub.result.none')}
              columns={[
                {
                  key: 'target', label: t('ub.result.col.target'), clip: 28,
                  render: (r) => (
                    <span className="clamp-1" title={r.target || ''}>
                      {r.target || r.sec_uid || '—'}
                    </span>
                  ),
                },
                { key: 'nickname', label: t('ub.result.col.nickname'), clip: 18 },
                {
                  key: 'state', label: t('ub.result.col.status'), width: 96,
                  render: (r) => (
                    <Badge tone={r.legacy ? 'neutral'
                      : r.state === 'done' ? 'ok'
                        : r.state === 'partial' ? 'warn' : 'bad'}>
                      {r.legacy ? t('ub.result.legacy') : statusText(r.state)}
                    </Badge>
                  ),
                },
                {
                  key: 'posts', label: t('ub.res.posts'), width: 118,
                  render: (r) => (
                    <span className="num"
                          title={r.posts_limit_hit ? t('ub.diff.reached_limit') : ''}>
                      {countCell(r.posts_state, r.posts_count)} / {r.posts_claimed ?? '—'}
                      {r.over_claimed ? ' ↑' : ''}
                    </span>
                  ),
                },
                {
                  key: 'fav', label: t('ub.res.fav'), width: 92,
                  render: (r) => (
                    <span className="num">{countCell(r.fav_state, r.fav_count)}</span>
                  ),
                },
                {
                  key: 'mix', label: t('ub.res.mix'), width: 100,
                  render: (r) => (
                    <span className="num">
                      {countCell(r.mix_state, r.mix_count)}
                      {r.mix_truncated ? ' *' : ''}
                    </span>
                  ),
                },
                {
                  key: 'diff', label: t('ub.res.diff'), width: 156,
                  render: (r) => (
                    <span className="muted hint" title={diffText(r)}>
                      {diffText(r) || '—'}
                    </span>
                  ),
                },
                {
                  key: 'finished', label: t('ub.res.finished'), width: 126,
                  render: (r) => (
                    <span className="muted">
                      {r.finished_at ? new Date(r.finished_at * 1000).toLocaleString(getLocaleTag()) : '—'}
                    </span>
                  ),
                },
              ]}
            />
          ) : (
            <Empty
              label={hasFilter && !resultMsg ? t('ub.result.no_match') : (resultMsg || t('ub.result.none'))}
              hint={hasFilter ? t('ub.filter.applied', { cond: filterCond }) : t('ub.result.empty_hint')}
            />
          )}
        </Card>

      {/* 单个用户的多 tab 面板。作品多时只渲染前 50 条, 避免一次挂上千个 DOM 节点。 */}
      {viewJob ? (
        <UserViewPanel key={viewJob.taskId || viewJob.id} job={viewJob} taskId={viewJob.taskId} onClose={() => setTask(null)} />
      ) : null}

      <StepWizardFooter
        steps={wizardSteps}
        activeId={sec}
        onChange={setSec}
        pendingHint={t('opsEx.ub.pendStep3')}
        readyHint={t('opsEx.ub.readyStep3', { n: resultRows.length })}
        finishAction={
          <Button size="sm" kind="primary" onClick={() => setSec('resolve')}>
            {t('opsEx.ub.collectNew')}
          </Button>
        }
      />
      </div>
      ) : null}
      </Stack>

      <VIPCompareModal
        isOpen={showVipModal}
        onClose={() => setShowVipModal(false)}
        currentTier={user?.vip_level ?? 0}
      />
    </Page>
  )
}
