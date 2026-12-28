import DanmakuPlayer from '../components/DanmakuPlayer'
import SliderVerifyModal from '../components/SliderVerifyModal'
import { Markdown } from '../components/Markdown'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { ApiError, api } from '../api'
import { useAccount } from '../AccountContext'
import { useAuth, triggerQuotaRefresh } from '../AuthContext'
import { usePageActive } from '../app/PageActivityContext'
import { sendPublishHandoff } from '../lib/handoffStore'
import { clearSessionDraft, readSessionDraft, writeSessionDraft } from '../lib/draftStore'
import { isUnrecognizedInput, isValidDeviceId, maskDeviceId, normalizeDeviceId, shareCommandFailure, shareCommandReasonText } from '../lib/shareCommand'
import { downloadFileToLocal } from '../utils/download'
import AiAnalyzeButton from '../components/AiAnalyzeButton'
import HelpTipPopover from '../components/HelpTip'
import ImageGallery from '../components/ImageGallery'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  type WizardStepDef,
} from '../components/StepWizard'
import { fmtStat, statMetaDictOf, statTitle } from '../lib/statFormat'
import { csvEscapeCell } from '../lib/csv'
import { safeExternalUrl } from '../lib/safeUrl'
import { getLocaleTag, t, useLang } from '../i18n'
import { useViewMode } from '../hooks/useViewMode'
import {
  Async,
  Badge,
  Button,
  Card,
  CopyButton,
  Empty,
  Field,
  Input,
  fmtTime,
  Mono,
  Page,
  Row,
  Stack,
  StatRow,
  StatTile,
  Table,
  Textarea,
} from '../components/ui'

/**
 * 视频 / 图文解析（单条 + 批量）。
 *
 * 端点 (console/api.py):
 *   GET  /api/video/detail?aweme_id=|short_url=   → {aweme, account}
 *   GET  /api/image_text/detail?aweme_id=         → {is_image_text, images[], image_items[], aweme}
 *   POST /api/video/batch_parse  {items[], limit} → {count, ok, failed, results[]}
 *   GET  /api/aweme/comments?aweme_id=&limit=&max_items=&sort=digg&since=
 *                                                 → {total_fetched, count, has_more, newest_time, items[]}
 *     since=秒级时间戳 → 只返回更新的评论（轮询增量用）。
 *   POST /api/download  {aweme_id, kind, category}
 *                                                 → {files[], total_bytes}
 *        kind: auto|video|cover|audio|images|all
 *        「可下载直链」每行单独下载时 category="parse"
 *
 * 三条交互约定:
 *  1. 输入框是多行的。只识别到 1 条时走原来的 GET /api/video/detail（图文再补一次
 *     image_text/detail）；≥2 条走 batch_parse，结果列表点一条即设为当前详情。
 *  2. 评论不再手动点「加载评论」—— 详情一落地就异步拉，不挡详情渲染。
 *     后端 comments 接口没有 offset，只有 limit/max_items，所以「加载更多」=
 *     limit += 20 重新请求（最多 100），返回的是前 N 条而不是增量。
 *     评论页打开后每 30s 用 since 游标增量补拉新评论（cid 去重合并、上限 100），
 *     失败静默跳过等下一轮；「重新加载」按钮仍是整列表重拉。
 *  3. 所有请求都带自增序号（seq / cmtSeq / dlSeq）。回调写 state 前比对序号，
 *     旧请求晚到时直接丢弃 —— 否则快速切换作品会出现「A 的评论盖到 B 上」。
 */

interface ImageItem {
  index?: number
  url: string
  width?: number
  height?: number
  ext?: string
  kind?: string
}

/** 播放候选（design §2.3）：order 0 即 aweme.play_url，其后是降级备用直链。 */
interface PlayCandidate {
  url?: string
  source?: string
  gear?: string | null
  size?: number | null
  order?: number
  validity?: string
  expires_at?: number | null
}

/** 后端给出的失败归类；认不出来一律按 unknown 展示。 */
type PlayErrorReason = 'expired' | 'forbidden' | 'empty' | 'unknown'

/**
 * 播放器状态机（design §2.1.3-2）：
 * playing ──error──> trying（切下一条候选，不消耗预算）
 * trying ──候选耗尽──> refetching（≤2 次、间隔 ≥1s）──> playing / failed
 * failed ──用户点重试──> playing（预算归零）
 */
type PlayPhase = 'playing' | 'trying' | 'refetching' | 'failed'

/** 长文作品（aweme_type 163）的正文；后端 parse_media.article_of() 的输出，正文按 markdown 渲染。 */
interface ArticleBody {
  article_id?: string
  title?: string
  abstract?: string
  markdown?: string
  truncated?: boolean
  read_time?: number | null
}

interface Aweme {
  aweme_id?: string
  desc?: string
  type?: number
  create_time?: number
  author?: { uid?: string; nickname?: string; sec_uid?: string; avatar?: string }
  statistics?: Record<string, number | null>
  /** 统计四态（design §2.7）：五项各自 {state, source}，缺失按 known 渲染。 */
  statistics_meta?: Record<string, unknown> | null
  has_images?: boolean
  play_url?: string
  /** 有序播放候选（P1-05）：旧响应可能缺失，此时回落到 play_url 单候选。 */
  play_candidates?: PlayCandidate[]
  /** 失败归类（/api/video/detail 顶层字段，前端合并进 aweme）。 */
  play_error_reason?: string
  cover?: string
  duration?: number
  video_width?: number
  video_height?: number
  width?: number
  height?: number
  video?: { width?: number; height?: number }
  images?: string[]
  image_items?: ImageItem[]
  music?: { title?: string; author?: string; duration?: number; play_url?: string }
  video_keys?: string[]
  hint?: string
  /** 长文正文；有它就按「文章」展示（不挂播放器，也不把 play_addr 当成视频）。 */
  article?: ArticleBody | null
  /** 抖音口令解析摘要：via=protocol 表示作品是抖音服务端按口令精确翻译出来的。 */
  command?: {
    via?: string
    share_scene?: string
    schema_type?: number | null
    title?: string
    author_name?: string
    cover?: string
    aweme_type?: string | number | null
    media_type?: string | number | null
  } | null
  /** 口令已翻译出作品、但作品详情没取到时的原因；有它时其余字段只是口令给出的最小信息。 */
  detail_error?: string
}

interface VideoResp {
  account?: string
  aweme?: Aweme
  play_error_reason?: string
}

interface ImageResp {
  account?: string
  is_image_text?: boolean
  hint?: string
  images?: string[]
  image_items?: ImageItem[]
  aweme?: Aweme
}

interface BatchItem {
  input?: string
  ok?: boolean
  aweme?: Aweme
  error?: string
  reason_code?: string | null
  hints?: string[]
}

interface BatchResp {
  count?: number
  ok?: number
  failed?: number
  results?: BatchItem[]
}

/** /api/aweme/comments 的 items 是扁平的: user 直接是昵称字符串。 */
interface CommentItem {
  cid?: string
  text?: string
  digg?: number
  user?: string
  reply_count?: number
  create_time?: number
}

interface CommentsResp {
  aweme_id?: string
  total_fetched?: number
  count?: number
  has_more?: boolean
  /** 本次抓取批次里最新的 create_time (后端在按 since 过滤**之前**计算,
   *  契约见 console/api.py::aweme_comments) —— 增量游标以它为准持续推进。 */
  newest_time?: number
  items?: CommentItem[]
}

interface CommentState {
  /** 这份评论属于哪个作品 —— 切作品时靠它判断要不要显示旧数据。 */
  id: string
  /** 后端实际抓到的总条数 (max_items 上限 100)。 */
  total: number
  hasMore: boolean
  items: CommentItem[]
  /** 本次请求用的 limit，加载更多时 +20。 */
  limit: number
  /** 已推进到的增量游标 = max(newest_time, 已合并条目 create_time)。 */
  newest: number
}

interface DownloadFile {
  file?: string
  path?: string
  bytes?: number
  kind?: string
  index?: number
}

interface DownloadResp {
  account?: string
  aweme_id?: string
  dir?: string
  files?: DownloadFile[]
  total_bytes?: number
}

/** 直链表格的行: 每行对应一个可单独下载的媒体。 */
type RowKind = 'video' | 'cover' | 'audio' | 'images'

interface DlRow {
  key: string
  name: string
  url: string
  kind: RowKind
}

/** 单行下载的独立状态 (按 DlRow.key 存)。 */
interface RowDlState {
  busy: boolean
  /** 失败原因, 用 title 展开。 */
  error?: string
  /** 成功后的文件名 (多文件时形如 "a.jpg 等 3 个")。 */
  file?: string
  path?: string
  bytes?: number
}

/** 评论每页 20 条，最多取 100 条（和后端 max_items 上限一致）。 */
const COMMENT_PAGE = 20
const COMMENT_MAX = 100
/** 批量解析一次最多 20 条（后端硬上限 30，留点余量）。 */
const BATCH_LIMIT = 20
/** 评论轮询周期与单次补拉量（小请求，避免多页抓取拖慢后端）。 */
const CMT_POLL_MS = 30000
const CMT_POLL_TAKE = 20
/** 播放失败后重取详情的预算与间隔（design §2.1.3-2：≤2 次、间隔 ≥1s）。 */
const PLAY_REFETCH_MAX = 2
const PLAY_REFETCH_DELAY_MS = 1100

/** 失败归类 → i18n key；未知归类一律 unknown。 */
const PLAY_REASON_KEY: Record<PlayErrorReason, string> = {
  expired: 'parse.play.expired',
  forbidden: 'parse.play.forbidden',
  empty: 'parse.play.empty',
  unknown: 'parse.play.unknown',
}

function normalizePlayReason(raw: unknown): PlayErrorReason {
  if (raw === 'expired' || raw === 'forbidden' || raw === 'empty') return raw
  return 'unknown'
}

type ParseStep = 'parse' | 'detail' | 'comment'

/** 识别结果: id=aweme_id, url=短链, user=主页链接, command=不带链接的分享文案, unknown=认不出来, ''=空。 */
type ParseKind = 'id' | 'url' | 'user' | 'command' | 'unknown' | ''

/**
 * 从用户粘贴的任意文本里抠出可用的解析输入。
 *
 * 只认「明确的」作品口径: 纯数字 aweme_id / 短链 / 链接里的
 * `?vid=` `?modal_id=` `?aweme_id=` / `/video|note|slides/<id>` 路径。
 * 不再用「任意 N 位数字」兜底 —— 那会把主页 uid、评论里的长数字当成
 * 作品 id 送去上游, 结果是一条必然查不到的作品 (或白挨一次风控)。
 * 不带链接的其余文本一律当作抖音口令分享文案 (command) 交给后端判断: 口令的包裹符
 * (##…##、￠￠…￠￠、※※…︽︽、emoji 串、中文口令 …) 和提示语由抖音服务端下发、会变化,
 * 前端不自己枚举, 免得把后端能解析的分享文案当成「认不出来」挡在门外。
 * 后端判定它既不是链接也不像口令分享时回 400 + {code: "INPUT_UNRECOGNIZED"}
 * (不占额度、不外呼), 页面按「没识别出作品」提示。
 * 认不出来的链接 (unknown) 不发请求, 由调用方给可诊断的提示。
 */
function parseInput(raw: string): { kind: ParseKind; value: string } {
  const s = (raw || '').trim()
  if (!s) return { kind: '', value: '' }
  // 纯数字 = aweme_id
  if (/^\d{8,}$/.test(s)) return { kind: 'id', value: s }
  // 短链 v.douyin.com / iesdouyin
  const short = s.match(/https?:\/\/(?:v\.douyin\.com|www\.iesdouyin\.com)\/[^\s，,。]*/i)
  if (short) return { kind: 'url', value: short[0] }
  // 完整链接: ?vid= 与 ?modal_id= 同级 (都是作品 id, 不是主页 uid)，支持 video/note/slides/article
  const mid = s.match(/[?&](?:vid|modal_id|aweme_id)=(\d{8,})/)
    || s.match(/\/(?:video|note|slides|article)\/(\d{8,})/)
  if (mid) return { kind: 'id', value: mid[1] }
  // 用户主页链接: /user/<sec_uid> 或 ?sec_uid= —— 主页不是作品
  if (/\/user\/[\w-]{10,}/.test(s) || /[?&]sec_uid=/.test(s)) {
    return { kind: 'user', value: s }
  }
  // 不带链接的文本 = 抖音 App 的口令分享文案 (Douyin App share text, e.g. ##kQ3zXy9AbCd##
  // without web URL): 包裹符与提示语不在前端枚举, 整段交给后端判断。
  if (!/https?:\/\//i.test(s)) return { kind: 'command', value: s }
  return { kind: 'unknown', value: s }
}

/**
 * 按行切分输入，去空行 + 去重。
 * 分享文案本身带空格/中文标点，所以只按换行切，不按空格切。
 */
function splitInputs(raw: string): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const line of (raw || '').split(/\r?\n/)) {
    const s = line.trim()
    if (!s || seen.has(s)) continue
    seen.add(s)
    out.push(s)
  }
  return out
}

function trunc(s: string, n: number): string {
  return s.length > n ? s.slice(0, n) + '…' : s
}

/**
 * Image rows used to arrive as tuple-shaped values (arrays), which React
 * stringified into broken URLs.  Accept only real HTTP(S) strings here.
 */
function cleanImageUrls(...sources: unknown[]): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  for (const source of sources) {
    if (!Array.isArray(source)) continue
    for (const value of source) {
      if (typeof value !== 'string') continue
      const url = value.trim()
      if (!/^https?:\/\//i.test(url) || seen.has(url)) continue
      seen.add(url)
      out.push(url)
    }
  }
  return out
}

function isImageAweme(aweme: Aweme | null | undefined): boolean {
  if (!aweme) return false
  return Boolean(
    aweme.has_images
      || aweme.type === 68
      || (Array.isArray(aweme.images) && aweme.images.length > 0),
  )
}

function toApiError(e: unknown): ApiError {
  return e instanceof ApiError ? e : new ApiError(0, (e as Error)?.message ?? String(e))
}

function fmtDuration(ms?: number): string {
  if (!ms) return '—'
  const s = Math.round(ms / 1000)
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

function fmtBytes(v?: number): string {
  const n = Number(v || 0)
  if (n >= 1048576) return (n / 1048576).toFixed(2) + ' MB'
  if (n >= 1024) return (n / 1024).toFixed(1) + ' KB'
  return n + ' B'
}

/**
 * 解析接口的报错换成页面文案：
 * - 抖音口令没有解析出作品时，后端回 502 + {code, reason_code, error, hint}（中文说明），
 *   这里换成按 reason_code 取的双语文案；
 * - 不带链接的文本经后端判定既不是作品链接、也不像口令分享时（400 + {code: "INPUT_UNRECOGNIZED"}），
 *   按原来的「没识别出作品」提示展示，并回显这段文本的开头；
 * - 其它错误原样返回。
 */
function localizeShareCommandError(err: ApiError, sample: string): ApiError {
  const failure = shareCommandFailure(err)
  if (failure) {
    return new ApiError(
      err.status,
      failure.message,
      [failure.message, failure.hint],
      err.kind,
      err.detail,
      err.code,
    )
  }
  if (isUnrecognizedInput(err)) {
    const message = t('parse.err.unknown', { v: trunc(sample, 60) })
    return new ApiError(err.status, message, [message], err.kind, err.detail, err.code)
  }
  return err
}

/** 批量结果里失败一条的展示文案：口令原因用双语文案，其余用后端原文。 */
function batchFailureText(it: BatchItem): { shown: string; full: string } {
  const cmd = shareCommandReasonText(it.reason_code)
  if (cmd) return { shown: cmd.message, full: `${cmd.message} ${cmd.hint}` }
  const raw = it.error || t('parse.dl.failFallback')
  return { shown: raw, full: raw }
}

/** 口令已翻译出作品、但详情没取到时，告诉用户哪些信息是可信的。 */
function isPartialAweme(aweme: Aweme | null | undefined): boolean {
  return Boolean(aweme && aweme.detail_error)
}

const CMD_SETTINGS_DRAFT_KEY = 'parse.cmdSettings.form'

/**
 * 管理员设置：口令精确解析用的抖音 App 设备号。
 *
 * 走平台独立配置接口（GET / PATCH /api/platforms/douyin/settings），存在
 * platforms.douyin.command_device_id；这里只回显首尾各 4 位，不把完整设备号铺在页面上。
 */
function ShareCommandSettings({ userId }: { userId?: string }) {
  const [current, setCurrent] = useState('')
  // 输入框里还没保存的设备号按当前登录账号存一份：切换 Tab / 步骤或刷新页面后不丢失，
  // 换账号登录时各用各的，互不串数据。
  const [draft, setDraft] = useState(
    () => readSessionDraft<{ draft?: string }>(userId, CMD_SETTINGS_DRAFT_KEY, {}).draft ?? '',
  )
  const [busy, setBusy] = useState(false)
  const [invalid, setInvalid] = useState(false)
  const [loadFailed, setLoadFailed] = useState(false)
  const [notice, setNotice] = useState<{ bad: boolean; text: string } | null>(null)
  const draftOwnerRef = useRef<string | undefined>(userId)
  const skipDraftWriteRef = useRef(false)
  useEffect(() => {
    if (draftOwnerRef.current === userId) return
    draftOwnerRef.current = userId
    skipDraftWriteRef.current = true
    setDraft(readSessionDraft<{ draft?: string }>(userId, CMD_SETTINGS_DRAFT_KEY, {}).draft ?? '')
  }, [userId])
  useEffect(() => {
    if (skipDraftWriteRef.current) {
      skipDraftWriteRef.current = false
      return
    }
    if (draft) writeSessionDraft(userId, CMD_SETTINGS_DRAFT_KEY, { draft })
    else clearSessionDraft(userId, CMD_SETTINGS_DRAFT_KEY)
  }, [userId, draft])

  const load = useCallback(() => {
    void api
      .get<{ settings?: Record<string, unknown> }>('/api/platforms/douyin/settings')
      .then((res) => {
        setCurrent(String(res?.settings?.command_device_id ?? ''))
        setLoadFailed(false)
      })
      .catch(() => setLoadFailed(true))
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const save = async (value: string) => {
    setBusy(true)
    setNotice(null)
    try {
      const res = await api.patch<{ settings?: Record<string, unknown> }>(
        '/api/platforms/douyin/settings',
        { updates: { command_device_id: value } },
      )
      setCurrent(String(res?.settings?.command_device_id ?? ''))
      setDraft('')
      setInvalid(false)
      setNotice({
        bad: false,
        text: t(value ? 'parse.cmd.settings.saved' : 'parse.cmd.settings.cleared'),
      })
    } catch (e) {
      setNotice({ bad: true, text: toApiError(e).message })
    } finally {
      setBusy(false)
    }
  }

  const submit = () => {
    const value = normalizeDeviceId(draft)
    if (!isValidDeviceId(value)) {
      setInvalid(true)
      return
    }
    void save(value)
  }

  return (
    <div
      style={{
        marginTop: 12,
        padding: '10px 14px',
        borderRadius: 10,
        border: '1px solid var(--line)',
        background: 'var(--bg2)',
      }}
    >
      <div className="parse-card-title-row" style={{ display: 'flex', fontWeight: 700, fontSize: 13 }}>
        <span>{t('parse.cmd.settings.title')}</span>
        <HelpTipPopover
          size="sm"
          title={t('parse.cmd.settings.help.title')}
          items={[
            t('parse.cmd.settings.help.what'),
            t('parse.cmd.settings.help.how'),
            t('parse.cmd.settings.help.only'),
            t('parse.cmd.settings.help.keep'),
          ]}
        />
      </div>
      <div className="muted hint" style={{ marginTop: 4 }}>
        {t('parse.cmd.settings.hint')}
      </div>
      <div className="row" style={{ gap: 8, marginTop: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <Badge tone={current ? 'ok' : 'neutral'}>
          {current
            ? t('parse.cmd.settings.current', { v: maskDeviceId(current) })
            : t('parse.cmd.settings.none')}
        </Badge>
        <Input
          value={draft}
          onChange={(v) => {
            setDraft(v)
            setInvalid(false)
          }}
          placeholder={t('parse.cmd.settings.placeholder')}
          type="password"
          disabled={busy}
          aria-label={t('parse.cmd.settings.placeholder')}
          aria-invalid={invalid || undefined}
          style={{ flex: '1 1 220px', maxWidth: 320 }}
        />
        <Button size="sm" kind="primary" busy={busy} disabled={!normalizeDeviceId(draft)} onClick={submit}>
          {t('common.save')}
        </Button>
        {current ? (
          <Button size="sm" kind="ghost" busy={busy} disabled={busy} onClick={() => void save('')}>
            {t('common.clear')}
          </Button>
        ) : null}
      </div>
      {invalid ? (
        <div style={{ color: 'var(--bad)', fontSize: 12, marginTop: 6 }}>
          {t('parse.cmd.settings.invalid')}
        </div>
      ) : null}
      {loadFailed ? (
        <div style={{ color: 'var(--bad)', fontSize: 12, marginTop: 6 }}>
          {t('parse.cmd.settings.loadFailed')}
        </div>
      ) : null}
      {notice ? (
        <div
          role="status"
          style={{ color: notice.bad ? 'var(--bad)' : 'var(--ok, #10b981)', fontSize: 12, marginTop: 6 }}
        >
          {notice.text}
        </div>
      ) : null}
    </div>
  )
}

export default function Parse() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  const [lang] = useLang()
  const { showDetails } = useViewMode()
  const { activeAccountId: accountId } = useAccount()
  const { user, isAuthenticated } = useAuth()
  const [guestStatus, setGuestStatus] = useState<{ limit: number; remaining: number } | null>(null)

  const fetchGuestStatus = useCallback(() => {
    if (!isAuthenticated) {
      api.get<{ is_guest: boolean; limit: number; remaining: number }>('/api/guest/status')
        .then((res) => {
          if (res && res.is_guest) {
            setGuestStatus({ limit: res.limit, remaining: res.remaining })
          }
        })
        .catch(() => {})
    }
  }, [isAuthenticated])

  useEffect(() => {
    fetchGuestStatus()
    const onQuota = () => fetchGuestStatus()
    window.addEventListener('console:quota_updated', onQuota)
    return () => window.removeEventListener('console:quota_updated', onQuota)
  }, [fetchGuestStatus])
  const isAdminUser = user?.role === 'admin'
  const isUnlimitedQuota = user?.quota_daily_limit === -1 || isAdminUser
  const quotaLimit = user?.quota_daily_limit ?? 20
  const quotaUsed = user?.quota_daily_used ?? 0
  const parseDraftKey = 'parse.form'
  const initParseDraft = useMemo(
    () => readSessionDraft<{ raw?: string; mode?: 'single' | 'batch' }>(user?.id, parseDraftKey, {}),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )
  const [raw, setRaw] = useState(initParseDraft.raw ?? '')
  // 3 步顺序解析向导：提交链接并解析 → 媒体预览与下载 → 评论提取与归档。
  const [sec, setSec] = useState<ParseStep>('parse')
  const [mode, setMode] = useState<'single' | 'batch'>(initParseDraft.mode === 'batch' ? 'batch' : 'single')
  const draftOwnerRef = useRef<string | undefined>(user?.id)
  const skipDraftWriteRef = useRef(false)
  useEffect(() => {
    if (draftOwnerRef.current === user?.id) return
    draftOwnerRef.current = user?.id
    skipDraftWriteRef.current = true
    const next = readSessionDraft<{ raw?: string; mode?: 'single' | 'batch' }>(user?.id, parseDraftKey, {})
    setRaw(next.raw ?? '')
    setMode(next.mode === 'batch' ? 'batch' : 'single')
  }, [user?.id])
  useEffect(() => {
    if (skipDraftWriteRef.current) {
      skipDraftWriteRef.current = false
      return
    }
    writeSessionDraft(user?.id, parseDraftKey, { raw, mode })
  }, [user?.id, raw, mode])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ApiError | null>(null)
  const [sliderOpen, setSliderOpen] = useState(false)
  const [result, setResult] = useState<{ type: 'video' | 'image'; data: Aweme } | null>(null)
  const [batch, setBatch] = useState<BatchResp | null>(null)

  const [cmt, setCmt] = useState<CommentState | null>(null)
  const [cmtBusy, setCmtBusy] = useState(false)
  const [cmtError, setCmtError] = useState<ApiError | null>(null)
  const [commentsDrawerOpen, setCommentsDrawerOpen] = useState(false)
  /** 最近一次评论请求的 limit，用于失败重试时原样重发。 */
  const cmtLimit = useRef(COMMENT_PAGE)
  // 弹幕时序精准映射：按评论真实发布时间 create_time 升序排列，并映射到视频播放轴 [1.0, duration - 2.0]
  const chronologicalDanmaku = useMemo(() => {
    const raw = cmt?.items || []
    if (!raw.length) return []
    const durSec = Math.max(8, Math.floor(((result?.data?.duration) || 60000) / 1000))

    const sorted = [...raw]
      .filter((c) => Boolean(c && c.text))
      .sort((a, b) => (Number(a.create_time) || 0) - (Number(b.create_time) || 0))

    if (!sorted.length) return []
    const minT = Number(sorted[0].create_time) || 0
    const maxT = Number(sorted[sorted.length - 1].create_time) || minT

    return sorted.map((c, idx) => {
      const curT = Number(c.create_time) || minT
      let relSec: number
      if (maxT > minT) {
        const ratio = (curT - minT) / (maxT - minT)
        relSec = Math.round((1.0 + ratio * Math.max(4, durSec - 3.0)) * 10) / 10
      } else {
        relSec = Math.round((1.0 + (idx / Math.max(1, sorted.length)) * Math.max(4, durSec - 3.0)) * 10) / 10
      }

      const digg = Number(c.digg ?? (c as any).digg_count ?? 0)
      return {
        id: c.cid || `cmt_${idx}_${curT}`,
        text: String(c.text || ''),
        time: relSec,
        color: digg >= 100 ? '#facc15' : digg >= 20 ? '#67e8f9' : '#ffffff',
        sender: typeof c.user === 'string' ? c.user : (c.user as any)?.nickname || '',
      }
    })
  }, [cmt?.items, result?.data?.duration])

  /** 轮询回调要在 30s 后读到最新评论态，ref 镜像绕开闭包过期。 */
  const cmtRef = useRef<CommentState | null>(null)
  useEffect(() => {
    cmtRef.current = cmt
  }, [cmt])

  const [dl, setDl] = useState<DownloadResp | null>(null)
  const [dlBusy, setDlBusy] = useState<'auto' | 'all' | null>(null)
  const [dlError, setDlError] = useState<ApiError | null>(null)
  const dlKind = useRef<'auto' | 'all'>('auto')

  // ---- 播放器状态机（design §2.1.3-2）----
  const [playPhase, setPlayPhase] = useState<PlayPhase>('playing')
  const [playReason, setPlayReason] = useState<PlayErrorReason>('unknown')
  /** 当前候选下标；ref 与 state 并行，保证连续 onError 读到最新值。 */
  const [playCand, setPlayCand] = useState(0)
  const playCandRef = useRef(0)
  /** 已消耗的重取预算（≤2）；只在真正发起重取时 +1，候选切换不计。 */

  const playBudgetRef = useRef(0)
  /** 每次候选切换/重取成功 ++，用于强制 <video> 重新加载（同 URL 也能再试）。 */
  const [playNonce, setPlayNonce] = useState(0)
  /** 在途重取/切换的令牌：切作品或手动重试时 ++，晚到的结果直接丢弃。 */
  const playTokenRef = useRef(0)
  const playTimerRef = useRef<number | null>(null)
  /** 最新 aweme 镜像：异步回调里读 play_error_reason，避免闭包过期。 */
  const awRef = useRef<Aweme | null>(null)

  /** 直链表格的单行下载状态, key = DlRow.key。 */
  const [rowDl, setRowDl] = useState<Record<string, RowDlState>>({})
  /** 单行下载的竞态闸门: 每次清空 (切作品) ++ 让在途结果作废。 */
  const rowGen = useRef(0)
  /** 每行自己的请求序号, 用于丢弃该行晚到的旧响应。 */
  const rowSeq = useRef<Record<string, number>>({})
  /** 同步防重复点击 (state 更新是异步的, 挡不住同一帧连点)。 */
  const rowBusy = useRef<Set<string>>(new Set())

  // 竞态闸门: 每次发起请求 ++，回调里比对；不等就丢弃结果。
  const seq = useRef(0)
  const cmtSeq = useRef(0)
  /** 轮询自己的序号: 与 cmtSeq 分开, 静默轮询不再使在途的
   *  「加载更多/重新加载」请求被误判过期而静默丢弃。 */
  const pollSeq = useRef(0)
  const dlSeq = useRef(0)

  /** 清空评论并把在途请求作废。 */
  const resetComments = useCallback(() => {
    cmtSeq.current += 1
    pollSeq.current += 1
    cmtLimit.current = COMMENT_PAGE
    setCmt(null)
    setCmtError(null)
    setCmtBusy(false)
  }, [])

  /** 清空直链表格的下载状态, 并让在途的单行下载结果作废 (切作品时调用)。 */
  const resetRowDownloads = useCallback(() => {
    rowGen.current += 1
    rowSeq.current = {}
    rowBusy.current.clear()
    setRowDl({})
  }, [])

  /**
   * 播放器归零：切作品 / 手动重试时调用。
   * 同时作废在途重取（token++）并清掉待执行的 1s 定时器。
   */
  const resetPlay = useCallback(() => {
    playTokenRef.current += 1
    if (playTimerRef.current !== null) {
      window.clearTimeout(playTimerRef.current)
      playTimerRef.current = null
    }
    playCandRef.current = 0
    playBudgetRef.current = 0
    setPlayCand(0)
    setPlayPhase('playing')
    setPlayReason('unknown')
  }, [])

  /**
   * 单行下载: 按行类型 POST /api/download, 每行独立 busy/结果, 互不影响。
   * category 固定 "parse", 和「下载全部」落在不同子目录, 避免互相覆盖。
   */
  const runRowDownload = useCallback(async (row: DlRow, id: string) => {
    if (!id || rowBusy.current.has(row.key)) return
    const gen = rowGen.current
    const tok = (rowSeq.current[row.key] || 0) + 1
    rowSeq.current[row.key] = tok
    rowBusy.current.add(row.key)
    setRowDl((prev) => ({ ...prev, [row.key]: { busy: true } }))
    const stale = () => gen !== rowGen.current || rowSeq.current[row.key] !== tok
    try {
      const r = await api.post<DownloadResp>('/api/download', {
        aweme_id: id,
        kind: row.kind,
        category: 'parse',
      })
      if (stale()) return
      const files = r.files || []
      const f = files[0]
      if (!f) throw new Error(t('parse.err.noFile'))
      setRowDl((prev) => ({
        ...prev,
        [row.key]: {
          busy: false,
          file: f.file || '',
          path: f.path || '',
          bytes: Number(r.total_bytes ?? f.bytes ?? 0),
        },
      }))
      for (const item of files) {
        if (item.file) {
          downloadFileToLocal('parse', item.file)
        }
      }
    } catch (e) {
      if (stale()) return
      setRowDl((prev) => ({
        ...prev,
        [row.key]: { busy: false, error: toApiError(e).message },
      }))
    } finally {
      if (!stale()) rowBusy.current.delete(row.key)
    }
  }, [])

  /**
   * 拉评论。limit 递增式分页（后端无 offset，只能重新取前 N 条）。
   * 不抛错：错误落到 cmtError 上给卡片自己渲染重试。
   */
  const loadComments = useCallback(async (id: string, limit: number, quiet = false) => {
    const my = ++cmtSeq.current
    const lim = Math.max(COMMENT_PAGE, Math.min(limit, COMMENT_MAX))
    cmtLimit.current = lim
    if (!quiet) setCmtBusy(true)
    if (!quiet) setCmtError(null)
    try {
      const r = await api.get<CommentsResp>('/api/aweme/comments', {
        aweme_id: id,
        limit: lim,
        max_items: COMMENT_MAX,
        sort: 'digg',
      })
      if (my !== cmtSeq.current) return
      const items = r.items ?? []
      const itemNewest = Math.max(
        0,
        ...items.map((x) => Number(x.create_time) || 0),
      )
      setCmt({
        id,
        total: Number(r.total_fetched ?? r.count ?? 0),
        hasMore: !!r.has_more,
        items,
        limit: lim,
        // 游标 = 后端 newest_time (since 过滤前) 与条目最大值的较大者
        newest: Math.max(Number(r.newest_time ?? 0) || 0, itemNewest),
      })
    } catch (e) {
      if (my !== cmtSeq.current) return
      setCmtError(toApiError(e))
    } finally {
      if (my === cmtSeq.current && !quiet) setCmtBusy(false)
    }
  }, [])

  /**
   * 轮询增量：用 since 游标只拉新评论，cid 去重合并进已有列表（上限 100）。
   * 游标优先取后端契约字段 newest_time (按 since 过滤**之前**计算的批次
   * 最新 create_time，见 console/api.py::aweme_comments)，与本地已合并
   * 条目的最大值取大者 —— 比先前"从展示列表反推"多推进、不超过已见。
   * 全程静默：不打 busy、不置 error，失败留给下一轮 —— 面板始终显示最后一份好数据。
   */
  const pollNewComments = useCallback(async (id: string) => {
    const my = ++pollSeq.current
    try {
      const cur = cmtRef.current
      const itemNewest =
        cur && cur.id === id
          ? Math.max(0, ...cur.items.map((x) => Number(x.create_time) || 0))
          : 0
      const since = cur && cur.id === id ? Math.max(cur.newest, itemNewest) : 0
      const r = await api.get<CommentsResp>('/api/aweme/comments', {
        aweme_id: id,
        limit: CMT_POLL_TAKE,
        max_items: CMT_POLL_TAKE,
        sort: 'digg',
        since,
      })
      if (my !== pollSeq.current) return
      const fresh = r.items ?? []
      const batchNewest = Math.max(
        Number(r.newest_time ?? 0) || 0,
        ...fresh.map((x) => Number(x.create_time) || 0),
      )
      if (!fresh.length) {
        // 无新评论也把游标推到批次最新, 防止比它早的重复批固守游标
        if (cur && cur.id === id && batchNewest > cur.newest) {
          setCmt((prev) =>
            prev && prev.id === id ? { ...prev, newest: batchNewest } : prev,
          )
        }
        return
      }
      setCmt((prev) => {
        if (!prev || prev.id !== id) return prev
        const seen = new Set(prev.items.map((x) => String(x.cid ?? '')))
        const add = fresh.filter((x) => x.cid && !seen.has(String(x.cid)))
        if (!add.length) {
          return prev.newest < batchNewest
            ? { ...prev, newest: batchNewest }
            : prev
        }
        const merged = [...prev.items, ...add]
          .sort(
            (a, b) =>
              Number(b.digg || 0) - Number(a.digg || 0) ||
              Number(b.create_time || 0) - Number(a.create_time || 0),
          )
          .slice(0, COMMENT_MAX)
        const mergedNewest = Math.max(
          prev.newest,
          batchNewest,
          ...merged.map((x) => Number(x.create_time) || 0),
        )
        return {
          ...prev,
          items: merged,
          total: Math.max(prev.total, merged.length),
          newest: mergedNewest,
        }
      })
    } catch {
      /* 轮询失败静默跳过，下一轮再补 */
    }
  }, [])

  /** 单条 / 批量统一入口。 */
  const runParse = useCallback(
    async (text: string) => {
      const lines = splitInputs(text)
      if (!lines.length) {
        setError(new ApiError(0, t('parse.err.emptyInput')))
        return
      }
      const my = ++seq.current
      const isBatch = lines.length > 1
      setMode(isBatch ? 'batch' : 'single')
      resetComments()
      resetRowDownloads()
      resetPlay()
      setBusy(true)
      setError(null)
      setResult(null)
      setBatch(null)
      setDl(null)
      setDlError(null)
      try {
        if (!isBatch) {
          const { kind, value } = parseInput(lines[0])
          if (!kind) throw new Error(t('parse.err.emptyInput'))
          // 认不出来的输入不送上游: 明确告诉用户它像什么、该用什么
          if (kind === 'unknown') {
            throw new Error(t('parse.err.unknown', { v: trunc(value, 60) }))
          }
          if (kind === 'user') {
            throw new Error(t('parse.err.userNotAweme', { v: trunc(value, 60) }))
          }
          // 单条: 保持原逻辑 —— video/detail 对视频、图文及抖口令都走后端统一解析
          const v = (kind === 'url' || kind === 'command')
            ? await api.get<VideoResp>('/api/video/detail', { short_url: value })
            : await api.get<VideoResp>('/api/video/detail', { aweme_id: value })
          if (my !== seq.current) return
          // play_error_reason 是 /api/video/detail 的顶层字段（design §2.2.2），
          // 合并进 aweme 供状态机直接读；缺失时前端按 unknown 处理。
          if ((v as any)._guest) {
            setGuestStatus({
              limit: (v as any)._guest.limit || 30,
              remaining: (v as any)._guest.remaining ?? 0
            })
          }
          const aweme: Aweme = v.play_error_reason
            ? { ...(v.aweme || {}), play_error_reason: v.play_error_reason }
            : { ...(v.aweme || {}) }
          if (!aweme.aweme_id) {
            throw new Error(t('parse.err.noAweme'))
          }
          let next: { type: 'video' | 'image'; data: Aweme } = {
            type: isImageAweme(aweme) ? 'image' : 'video',
            data: { ...aweme, images: cleanImageUrls(aweme.images) },
          }
          if (isImageAweme(aweme)) {
            // 图文: 再拉一次拿完整图片 URL 列表
            const im = await api.get<ImageResp>('/api/image_text/detail', {
              aweme_id: String(aweme.aweme_id),
            })
            if (my !== seq.current) return
            let images = cleanImageUrls(im.images)
            if (!images.length) images = cleanImageUrls(aweme.images)
            const items = im.image_items?.length
              ? im.image_items
              : (im.aweme?.image_items ?? aweme.image_items)
            next = {
              type: 'image',
              data: {
                ...aweme,
                ...(im.aweme || {}),
                images,
                ...(items ? { image_items: items } : {}),
              },
            }
          }
          setResult(next)
          // 解析成功直接切到「详情」，否则用户停在解析页会以为图片/视频没出来。
          setSec('detail')
          // 评论不 await: 详情先渲染，评论自己回来
          void loadComments(String(aweme.aweme_id), COMMENT_PAGE)
          triggerQuotaRefresh()
        } else {
          const items = lines.slice(0, BATCH_LIMIT)
          const r = await api.post<BatchResp>('/api/video/batch_parse', {
            items,
            limit: BATCH_LIMIT,
          })
          if (my !== seq.current) return
          setBatch(r)
          triggerQuotaRefresh()
        }
      } catch (e) {
        if (my !== seq.current) return
        setError(localizeShareCommandError(toApiError(e), lines[0] ?? ''))
      } finally {
        if (my === seq.current) setBusy(false)
      }
    },
    [loadComments, resetComments, resetRowDownloads],
  )

  /** 批量结果点选: 设为当前详情 + 清旧评论 + 异步拉新评论。 */
  const selectBatch = useCallback(
    (it: BatchItem) => {
      const aweme = it.aweme
      if (!it.ok || !aweme || !aweme.aweme_id) return
      const id = String(aweme.aweme_id)
      const my = ++seq.current
      const isImage = isImageAweme(aweme)
      const initialImages = cleanImageUrls(aweme.images)
      resetComments()
      resetRowDownloads()
      resetPlay()
      setError(null)
      setDl(null)
      setDlError(null)
      setResult({
        type: isImage ? 'image' : 'video',
        data: { ...aweme, images: initialImages },
      })
      setSec('detail')
      void loadComments(id, COMMENT_PAGE)
      // batch_parse 的 slim 一般已带 images；万一为空再补一次图集
      if (isImage && !initialImages.length) {
        void api
          .get<ImageResp>('/api/image_text/detail', { aweme_id: id })
          .then((im) => {
            if (my !== seq.current) return
            let images = cleanImageUrls(im.images, im.aweme?.images)
            if (!images.length) images = initialImages
            const items = im.image_items?.length
              ? im.image_items
              : (im.aweme?.image_items ?? aweme.image_items)
            setResult((prev) =>
              prev && String(prev.data.aweme_id) === id
                ? {
                    type: 'image',
                    data: {
                      ...prev.data,
                      ...(im.aweme || {}),
                      images,
                      ...(items ? { image_items: items } : {}),
                    },
                  }
                : prev,
            )
          })
          .catch(() => {
            /* 补拉失败就继续用 batch 里的数据，不打扰用户 */
          })
      }
    },
    [loadComments, resetComments, resetRowDownloads, resetPlay],
  )

  const runDownload = useCallback(async (id: string, kind: 'auto' | 'all') => {
    const my = ++dlSeq.current
    dlKind.current = kind
    setDlBusy(kind)
    setDlError(null)
    setDl(null)
    try {
      const r = await api.post<DownloadResp>('/api/download', { aweme_id: id, kind })
      if (my !== dlSeq.current) return
      setDl(r)
      for (const item of (r.files || [])) {
        if (item.file) {
          downloadFileToLocal((r as any).category || 'parse', item.file)
        }
      }
    } catch (e) {
      if (my !== dlSeq.current) return
      setDlError(toApiError(e))
    } finally {
      if (my === dlSeq.current) setDlBusy(null)
    }
  }, [])

  const clearAll = useCallback(() => {
    seq.current += 1
    dlSeq.current += 1
    resetComments()
    resetRowDownloads()
    resetPlay()
    setRaw('')
    setMode('single')
    setBusy(false)
    setError(null)
    setResult(null)
    setBatch(null)
    setDl(null)
    setDlError(null)
    setDlBusy(null)
    setSec('parse')
  }, [resetComments, resetPlay, resetRowDownloads])

  useEffect(() => {
    clearAll()
  }, [accountId, clearAll])

  // 从「内容发现」点「解析」跳过来时，location.state 带 aweme_id，自动解析一次。
  const pageActive = usePageActive()
  const loc = useLocation()
  const navigate = useNavigate()
  const autoRef = useRef('')
  useEffect(() => {
    if (!pageActive) return
    const id = (loc.state as { aweme_id?: string } | null)?.aweme_id
    if (!id || autoRef.current === String(id)) return
    autoRef.current = String(id)
    setRaw(String(id))
    void runParse(String(id))
  }, [loc.state, runParse, pageActive])

  // 私信卡片深链: /#/parse?itemId=xxx (兼容 aweme_id=)。keep-alive 页面常驻,
  // 靠 autoRef 防重复 —— 同一 id 只跑一次, 参数变化(换 id)时重新触发, 置空不动。
  const [sp] = useSearchParams()
  const qId = (sp.get('itemId') || sp.get('aweme_id') || '').trim()
  useEffect(() => {
    if (!pageActive) return
    if (!qId || autoRef.current === qId) return
    autoRef.current = qId
    setRaw(qId)
    void runParse(qId)
  }, [qId, runParse, pageActive])

  const aw = result?.data
  const isImage = result?.type === 'image' || isImageAweme(aw)
  /** 长文作品：展示正文，不走播放器（它的 play_addr 不是正文对应的视频）。 */
  const isArticle = Boolean(aw?.article)
  const currentId = aw?.aweme_id ? String(aw.aweme_id) : ''
  const count = splitInputs(raw).length
  const isBatchInput = count > 1

  // 统计四态（design §2.7 / P1-09）：五项从 statistics_meta 逐项取，
  // 缺哪一项就只有该项按 known 渲染 —— 五项绝不共用同一个 state。
  const statMeta = statMetaDictOf(aw?.statistics_meta)
  const statPlay = statMeta.play
  const statLike = statMeta.digg
  const statComment = statMeta.comment
  const statCollect = statMeta.collect
  const statShare = statMeta.share

  // AI 入口的白名单摘要（design §2.8）：只这 8 项，且仅放行计数/文案，
  // 不含直链原文、封面、music.play_url —— 这些一律不进 prompt。
  const aiDigest = useMemo<Record<string, unknown> | undefined>(() => {
    if (!aw) return undefined
    return {
      aweme_id: aw.aweme_id,
      desc: aw.desc,
      statistics: aw.statistics,
      statistics_meta: aw.statistics_meta ?? undefined,
      duration: aw.duration,
      author_nickname: aw.author?.nickname,
      has_images: isImage,
      has_play_url: !!aw.play_url,
    }
  }, [aw, isImage])

  const aiFieldNames = useMemo<string[]>(() => {
    if (!aiDigest) return []
    return Object.entries(aiDigest)
      .filter(([, v]) => v !== undefined && v !== null && v !== '')
      .map(([k]) => k)
  }, [aiDigest])

  // 可下载直链表格的行; kind 按行名映射: 视频→video、封面→cover、音频→audio、图片→images。
  const dlRows: DlRow[] = []
  if (aw) {
    // 图文作品的 play_addr 是背景音乐 mp3，绝不能当成视频行；长文同理。
    if (!isImage && !isArticle && aw.play_url)
      dlRows.push({
        key: 'video',
        name: t('parse.dl.row.video'),
        url: aw.play_url,
        kind: 'video',
      })
    if (aw.cover)
      dlRows.push({ key: 'cover', name: t('parse.dl.row.cover'), url: aw.cover, kind: 'cover' })
    if (aw.music?.play_url)
      dlRows.push({
        key: 'audio',
        name: isImage ? t('parse.dl.row.backgroundMusic') : t('parse.dl.row.audio'),
        url: aw.music.play_url,
        kind: 'audio',
      })
    for (const [i, u] of cleanImageUrls(aw.images).entries()) {
      dlRows.push({
        key: `image-${i}`,
        name: t('parse.dl.row.image', { n: i + 1 }),
        url: u,
        kind: 'images',
      })
    }
  }

  useEffect(() => {
    if (!cmt || cmt.id !== currentId || sec !== 'comment') return
    const handle = setInterval(() => {
      if (document.visibilityState === 'visible') {
        void pollNewComments(currentId)
      }
    }, CMT_POLL_MS)
    return () => clearInterval(handle)
  }, [cmt, currentId, pollNewComments, sec])

  // ---- 播放器状态机（design §2.1.3-2 / P1-10）----

  /** 失败归类镜像：异步回调里读最新值，避免闭包过期。 */
  useEffect(() => {
    awRef.current = aw ?? null
  }, [aw])

  /** 换作品时整机归零（预算、候选下标、定时器全部重置）。 */
  useEffect(() => {
    resetPlay()
  }, [currentId, resetPlay])

  /** 卸载时清掉待执行的重取定时器。 */
  useEffect(() => {
    return () => {
      if (playTimerRef.current !== null) {
        window.clearTimeout(playTimerRef.current)
        playTimerRef.current = null
      }
    }
  }, [])

  /**
   * 有序候选：优先 use 后端的 play_candidates，旧响应缺失时回落到 play_url
   * 单候选（保住旧作品的播放能力）。只接受 http(s) URL，过滤脏数据。
   */
  const playCandidates = useMemo<PlayCandidate[]>(() => {
    const list = Array.isArray(aw?.play_candidates) ? aw.play_candidates : []
    const usable = list.filter(
      (c) => typeof c.url === 'string' && /^https?:\/\//i.test(c.url),
    )
    if (usable.length) return usable
    return aw?.play_url ? [{ url: aw.play_url }] : []
  }, [aw?.play_candidates, aw?.play_url])

  const playUrl = playCandidates[playCand]?.url ?? ''

  /** 既无候选也没归类：按 empty 归因，不留空白播放器。 */
  const playEffectiveReason: PlayErrorReason =
    playReason === 'unknown' && !playUrl ? 'empty' : playReason
  const playFailed = playPhase === 'failed' || (!playUrl && playPhase !== 'refetching')

  /** 候选耗尽 → GET /api/video/detail 重取（≤2 次、间隔 ≥1s）。 */
  const refetchPlay = useCallback(() => {
    const id = currentId
    if (!id) {
      setPlayPhase('failed')
      setPlayReason(normalizePlayReason(awRef.current?.play_error_reason))
      return
    }
    if (playBudgetRef.current >= PLAY_REFETCH_MAX) {
      setPlayPhase('failed')
      setPlayReason(normalizePlayReason(awRef.current?.play_error_reason))
      return
    }
    // 预算是「发起重取」计数：无论结果如何都消耗，最多 2 次。
    playBudgetRef.current += 1
    setPlayPhase('refetching')
    const token = ++playTokenRef.current
    if (playTimerRef.current !== null) window.clearTimeout(playTimerRef.current)
    playTimerRef.current = window.setTimeout(() => {
      playTimerRef.current = null
      if (token !== playTokenRef.current) return
      void api
        .get<VideoResp>('/api/video/detail', { aweme_id: id })
        .then((v) => {
          if (token !== playTokenRef.current) return
          const next = v.aweme
          if (!next || !next.aweme_id) throw new Error(t('parse.err.noAweme'))
          // 新候选集从 0 开始重试；预算不归零（同一次失败链路累计计数）。
          playCandRef.current = 0
          setPlayCand(0)
          setPlayNonce((n) => n + 1)
          setPlayPhase('playing')
          setResult((prev) =>
            prev && String(prev.data.aweme_id) === id
              ? {
                  type: 'video',
                  data: {
                    ...prev.data,
                    ...next,
                    images: prev.data.images,
                    play_error_reason:
                      v.play_error_reason ?? next.play_error_reason ?? prev.data.play_error_reason,
                  },
                }
              : prev,
          )
        })
        .catch(() => {
          if (token !== playTokenRef.current) return
          // 重取失败即降级（design：Refetching → Failed），不再空耗预算。
          setPlayPhase('failed')
          setPlayReason(normalizePlayReason(awRef.current?.play_error_reason))
        })
    }, PLAY_REFETCH_DELAY_MS)
  }, [currentId])

  /**
   * <video> onError 的唯一入口：
   *  1) 还有候选 → 切下一条（Trying），不消耗重取预算；
   *  2) 候选耗尽 → 重取详情（≤2 次，间隔 ≥1s）；
   *  3) 预算耗尽/重取失败 → Failed（原因 + 重试 + 下载引导）。
   */
  const handlePlayError = useCallback(() => {
    const next = playCandRef.current + 1
    if (next < playCandidates.length) {
      playCandRef.current = next
      setPlayCand(next)
      setPlayNonce((n) => n + 1)
      setPlayPhase('trying')
      return
    }
    refetchPlay()
  }, [playCandidates.length, refetchPlay])

  /** 用户手动重试：预算归零 + 候选回到第 0 条 + 强制重新加载。 */
  const retryPlay = useCallback(() => {
    resetPlay()
    setPlayNonce((n) => n + 1)
  }, [resetPlay])

  /** 导出当前作品已提取评论为 UTF-8 BOM CSV，方便本地归档。 */
  const exportCommentsCsv = useCallback(() => {
    if (!cmt || cmt.id !== currentId || !cmt.items.length) return
    const head = ['cid', t('opsEx.parse.csvUser'), t('opsEx.parse.csvContent'), t('opsEx.parse.csvTime'), t('opsEx.parse.csvLikes'), t('opsEx.parse.csvReplies')]
    const lines = [head.map(csvEscapeCell).join(',')]
    for (const item of cmt.items) {
      lines.push(
        [
          item.cid || '',
          item.user || '',
          item.text || '',
          item.create_time ? new Date(item.create_time * 1000).toISOString() : '',
          item.digg ?? 0,
          item.reply_count ?? 0,
        ]
          .map(csvEscapeCell)
          .join(','),
      )
    }
    const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8;' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `douyin_comments_${currentId || 'aweme'}_${Date.now()}.csv`
    a.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }, [cmt, currentId])

  /** 步骤切换：若刚完成批量解析且尚未点选单条作品，进入第 2/3 步时自动选中首条成功作品。 */
  const handleStepChange = useCallback(
    (next: ParseStep) => {
      if ((next === 'detail' || next === 'comment') && !result && batch?.results?.length) {
        const firstOk = batch.results.find((it) => it.ok && it.aweme?.aweme_id)
        if (firstOk) {
          selectBatch(firstOk)
          if (next === 'comment') setSec('comment')
          return
        }
      }
      setSec(next)
    },
    [result, batch, selectBatch],
  )

  const wizardSteps = useMemo<WizardStepDef<ParseStep>[]>(() => {
    const cmtMatched = Boolean(cmt && cmt.id === currentId)
    if (!showDetails) {
      return [
        {
          id: 'parse',
          title: t('opsEx.parse.s1SimpleTitle'),
          desc: t('opsEx.parse.s1SimpleDesc'),
          done: Boolean(result || batch),
          badge: result ? t('opsEx.parse.badgeParsed') : batch ? t('opsEx.parse.badgeDone') : t('opsEx.parse.badgePaste'),
        },
        {
          id: 'detail',
          title: t('opsEx.parse.s2SimpleTitle'),
          desc: t('opsEx.parse.s2SimpleDesc'),
          done: Boolean(aw || batch),
          lockReason: t('opsEx.parse.s2SimpleLock'),
          badge: aw
            ? isArticle
              ? t('opsEx.parse.badgeArticle')
              : isImage
                ? t('opsEx.parse.badgeImgs', { n: aw.images?.length || 0 })
                : t('opsEx.parse.badgeSaveable')
            : batch
              ? t('opsEx.parse.badgeBatchOk', { n: batch.ok ?? 0 })
              : undefined,
        },
        {
          id: 'comment',
          title: t('opsEx.parse.s3SimpleTitle'),
          desc: t('opsEx.parse.s3SimpleDesc'),
          unlocked: Boolean(result || batch),
          done: Boolean(cmt),
          lockReason: t('opsEx.parse.s3SimpleLock'),
          badge: cmtMatched ? t('opsEx.parse.badgeItems', { n: cmt?.items.length ?? 0 }) : cmtBusy ? t('opsEx.parse.badgeLoading') : undefined,
        },
      ]
    }
    return [
      {
        id: 'parse',
        title: t('opsEx.parse.s1ProTitle'),
        desc: t('opsEx.parse.s1ProDesc'),
        done: Boolean(result || batch),
        badge: result ? t('opsEx.parse.badgeParsed') : batch ? t('opsEx.parse.badgeBatchDone') : t('opsEx.parse.badgeInput'),
      },
      {
        id: 'detail',
        title: t('opsEx.parse.s2ProTitle'),
        desc: t('opsEx.parse.s2ProDesc'),
        done: Boolean(aw || batch),
        lockReason: t('opsEx.parse.s2ProLock'),
        badge: aw
          ? isArticle
            ? t('opsEx.parse.badgeArticle')
            : isImage
              ? t('opsEx.parse.badgeImgs', { n: aw.images?.length || 0 })
              : t('opsEx.parse.badgeVideoReady')
          : batch
            ? t('opsEx.parse.badgeBatchOk', { n: batch.ok ?? 0 })
            : undefined,
      },
      {
        id: 'comment',
        title: t('opsEx.parse.s3ProTitle'),
        desc: t('opsEx.parse.s3ProDesc'),
        unlocked: Boolean(result || batch),
        done: Boolean(cmt),
        lockReason: t('opsEx.parse.s3ProLock'),
        badge: cmtMatched ? t('opsEx.parse.badgeItems', { n: cmt?.items.length ?? 0 }) : cmtBusy ? t('opsEx.parse.badgeFetching') : undefined,
      },
    ]
  }, [lang, showDetails, result, batch, aw, isImage, isArticle, cmt, currentId, cmtBusy])

  return (
    <Page
        title={t('parse.title')}
        desc={t('parse.desc')}
      >
      <Stack>
        <StepWizardBar
          title={t('opsEx.parse.wizTitle')}
          steps={wizardSteps}
          activeId={sec}
          onChange={handleStepChange}
        />

      {sec === 'parse' && (
      <div className="wiz-panel-stage">
      <StepStageBanner
        stepNumber={1}
        title={showDetails ? t('opsEx.parse.s1ProTitle') : t('opsEx.parse.stage1Simple')}
        subtitle={
          showDetails
            ? t('opsEx.parse.stage1ProSub')
            : t('opsEx.parse.stage1SimpleSub')
        }
        actions={
          result || batch ? (
            <Button size="sm" kind="ghost" onClick={clearAll}>
              {t('opsEx.parse.clearReinput')}
            </Button>
          ) : undefined
        }
      />
      <Card
        title={
          <span className="parse-card-title-row">
            <span>{t('parse.card.title')}</span>
            <HelpTipPopover
              size="sm"
              title={t('parse.howto')}
              items={[
                t('parse.howto.1'),
                t('opsEx.parse.cmtAutoTip'),
                t('parse.howto.3'),
                t('parse.howto.4'),
              ]}
            />
          </span>
        }
        subtitle={
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
            <span>
              {isBatchInput ? t('opsEx.parse.batchModeHint', { max: BATCH_LIMIT }) : t('opsEx.parse.singleOrBatch')}
            </span>
            {!isAuthenticated ? (
              <span style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 6,
                fontSize: 12,
                padding: '3px 10px',
                borderRadius: 12,
                background: (guestStatus?.remaining ?? 30) > 0 ? 'rgba(99, 102, 241, 0.12)' : 'rgba(239, 68, 68, 0.12)',
                color: (guestStatus?.remaining ?? 30) > 0 ? '#6366f1' : '#ef4444',
                fontWeight: 700
              }}>
                <span>{t('opsEx.parse.guestBar', { rem: guestStatus?.remaining ?? 30, lim: guestStatus?.limit ?? 30 })}</span>
                <a href="/login" style={{ color: '#4f46e5', marginLeft: 4, textDecoration: 'underline' }}>{t('opsEx.parse.loginUnlock')}</a>
              </span>
            ) : (<span style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 6,
              fontSize: 12,
              padding: '2px 8px',
              borderRadius: 12,
              background: isUnlimitedQuota ? 'rgba(16, 185, 129, 0.12)' : (quotaUsed >= quotaLimit ? 'rgba(239, 68, 68, 0.12)' : 'rgba(59, 130, 246, 0.12)'),
              color: isUnlimitedQuota ? '#10b981' : (quotaUsed >= quotaLimit ? '#ef4444' : '#2563eb'),
              fontWeight: 700
            }}>
              {t('opsEx.parse.quotaBar', { val: isUnlimitedQuota ? t('opsEx.parse.unlimited') : t('opsEx.parse.quotaCount', { used: quotaUsed, lim: quotaLimit }) })}
            </span>)}
          </div>
        }
      >
        <div className="hstack" style={{ gap: 12, alignItems: 'flex-end' }}>
          <div style={{ flex: '1 1 420px', minWidth: 'min(260px, 100%)', maxWidth: '100%' }}>
            <Field
              label={t('parse.field.label')}
              hint={
                isBatchInput
                  ? count > BATCH_LIMIT
                    ? t('parse.field.hint.batchCap', { n: count, max: BATCH_LIMIT })
                    : t('parse.field.hint.batch', { n: count })
                  : undefined
              }
            >
              <div className="scroll" style={{ maxHeight: 200 }}>
                <Textarea
                  value={raw}
                  onChange={setRaw}
                  rows={isBatchInput ? 6 : 3}
                  disabled={busy}
                  placeholder={t('parse.placeholder')}
                />
              </div>
            </Field>
          </div>
          <div className="hstack" style={{ gap: 8, paddingBottom: 20, flex: '0 0 auto' }}>
            <Button
              kind="primary"
              busy={busy}
              disabled={!count}
              onClick={() => void runParse(raw)}
            >
              {isBatchInput
                ? t('parse.btn.batch', { n: Math.min(count, BATCH_LIMIT) })
                : t('parse.btn.single')}
            </Button>
            {raw.trim() ? (
              <Button size="sm" kind="ghost" onClick={clearAll}>
                {t('parse.btn.clear')}
              </Button>
            ) : null}
            <span className="muted hint">
              {t('parse.detected', { n: count })}
            </span>
          </div>
        </div>

        {/* 口令精确解析用的设备号只由管理员配置（仅管理员可见）。 */}
        {isAdminUser ? <ShareCommandSettings userId={user?.id} /> : null}

        {error && error.status === 429 && !isAuthenticated && (
          <div style={{
            marginTop: 12,
            marginBottom: 12,
            padding: '14px 18px',
            borderRadius: 10,
            background: 'rgba(239, 68, 68, 0.08)',
            border: '1px solid rgba(239, 68, 68, 0.25)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 12
          }}>
            <div>
              <div style={{ fontWeight: 700, fontSize: 14, color: '#ef4444' }}>
                {t('opsEx.parse.guestLimitTitle')}
              </div>
              <div style={{ fontSize: 13, color: 'var(--fg2)', marginTop: 4 }}>
                {error.message || t('opsEx.parse.guestLimitMsg', { lim: guestStatus?.limit ?? 30 })}
              </div>
            </div>
            <Button kind="primary" size="sm" onClick={() => navigate('/login')}>
              {t('opsEx.parse.loginRegister')}
            </Button>
          </div>
        )}
        {error ? (
          <div style={{ marginTop: 10 }}>
            <Async loading={false} error={error} data={null} onRetry={() => void runParse(raw)}>
              {() => null}
            </Async>
            {/* 口令没有解析出作品时，重试滑块验证没有意义（原因在口令或设备号，不在人机验证）。 */}
            {!shareCommandFailure(error)
              && !/share_command_/i.test(String(error.message || error.detail || ''))
              && /verify|\u98ce\u63a7|403|2046|1066/i.test(String(error.message || error.detail || '')) && (
              <div style={{ marginTop: 8 }}>
                <Button kind="primary" size="sm" onClick={() => setSliderOpen(true)}>
                  {t('opsEx.parse.sliderRetry')}
                </Button>
              </div>
            )}
          </div>
        ) : null}
      </Card>

      {sec === 'parse' && busy ? (
        <Card
          title={
            mode === 'batch' ? t('parse.busy.batchTitle') : t('parse.busy.singleTitle')
          }
        >
          <div className="muted hint">
            {mode === 'batch'
              ? t('parse.busy.batchHint', { n: BATCH_LIMIT })
              : t('parse.busy.singleHint')}
          </div>
        </Card>
      ) : null}

      {sec === 'parse' && batch ? (
        <>
          <StatRow min={110}>
            <StatTile label={t('parse.stat.submitted')} value={batch.count ?? batch.results?.length ?? 0} />
            <StatTile label={t('parse.stat.ok')} value={batch.ok ?? 0} />
            <StatTile
              label={t('parse.stat.failed')}
              value={batch.failed ?? 0}
              hint={batch.failed ? t('parse.stat.failedHint') : undefined}
            />
          </StatRow>
          <Card title={t('parse.batch.title')} subtitle={t('parse.batch.subtitle')}>
            <Table
              rows={batch.results ?? []}
              rowKey={(_, i) => String(i)}
              empty={t('parse.batch.empty')}
              onRowClick={selectBatch}
              columns={[
                {
                  key: 'cover',
                  label: t('parse.batch.col.cover'),
                  width: 78,
                  shrink: true,
                  render: (r) => {
                    const firstImage = r.aweme?.images?.[0]
                    const u = r.aweme?.cover
                      || (typeof firstImage === 'string' ? firstImage : '')
                    return u ? (
                      <img
                        src={u}
                        alt={t('parse.alt.cover')}
                        style={{
                          width: 64,
                          height: 40,
                          objectFit: 'cover',
                          borderRadius: 4,
                          border: '1px solid var(--line)',
                        }}
                      />
                    ) : (
                      <span className="muted hint">—</span>
                    )
                  },
                },
                {
                  key: 'desc',
                  label: t('parse.batch.col.desc'),
                  render: (r) => (
                    <span className="clip2" title={r.input || ''}>
                      {r.ok ? r.aweme?.desc || t('parse.noDesc') : trunc(r.input || '', 60)}
                    </span>
                  ),
                },
                {
                  key: 'author',
                  label: t('parse.batch.col.author'),
                  width: 116,
                  clip: 12,
                  shrink: true,
                  render: (r) => <span>{r.aweme?.author?.nickname || '—'}</span>,
                },
                {
                  key: 'state',
                  label: t('parse.batch.col.state'),
                  width: 180,
                  shrink: true,
                  render: (r) => {
                    if (r.ok) {
                      return (
                        <span>
                          <Badge tone="ok">{t('parse.badge.ok')}</Badge>
                          {/* 口令已翻译出作品、但详情没取到：只有标题 / 作者 / 封面。 */}
                          {isPartialAweme(r.aweme) ? (
                            <span title={String(r.aweme?.detail_error || '')}>
                              <Badge tone="warn">{t('parse.badge.partial')}</Badge>
                            </span>
                          ) : null}
                          {r.aweme?.aweme_id && String(r.aweme.aweme_id) === currentId ? (
                            <span className="muted hint" style={{ marginLeft: 6 }}>
                              {t('parse.currentDetail')}
                            </span>
                          ) : null}
                        </span>
                      )
                    }
                    const fail = batchFailureText(r)
                    return (
                      <span title={fail.full}>
                        <Badge tone="bad">{t('parse.badge.failed')}</Badge>
                        <span className="muted hint" style={{ marginLeft: 6 }}>
                          {trunc(fail.shown, 60)}
                        </span>
                      </span>
                    )
                  },
                },
              ]}
            />
          </Card>
        </>
      ) : null}

      <StepWizardFooter
        steps={wizardSteps}
        activeId={sec}
        onChange={handleStepChange}
        pendingHint={t('opsEx.parse.pendInput')}
        readyHint={result ? t('opsEx.parse.readyParsed') : t('opsEx.parse.readyBatch', { n: batch?.ok ?? 0 })}
      />
      </div>
      )}

      {sec === 'detail' && (
      <div className="wiz-panel-stage">
      <StepStageBanner
        stepNumber={2}
        title={showDetails ? t('opsEx.parse.s2ProTitle') : t('opsEx.parse.stage2Simple')}
        subtitle={
          showDetails
            ? (aw
                ? t('opsEx.parse.curWorkPro', { author: aw.author?.nickname || t('opsEx.parse.unknownAuthor'), id: aw.aweme_id })
                : t('opsEx.parse.stage2ProSub'))
            : (aw
                ? t('opsEx.parse.curWorkSimple', { author: aw.author?.nickname || t('opsEx.parse.dyCreator') })
                : t('opsEx.parse.stage2SimpleSub'))
        }
        actions={
          <Row gap={6}>
            {aw?.desc ? <CopyButton text={aw.desc} label={t('opsEx.parse.copyCaption')} /> : null}
            {isAuthenticated && user?.id && aw?.desc ? (
              <Button
                size="sm"
                kind="primary"
                onClick={() => {
                  const rawDesc = String(aw.desc || '').trim()
                  const extractedTags = Array.from(rawDesc.matchAll(/#([^\s#]{1,24})/g)).map((m) => m[1])
                  const cleanTitle = rawDesc.replace(/#[^\s#]+/g, '').trim().slice(0, 48)
                  sendPublishHandoff({
                    ownerId: String(user.id),
                    platform: 'douyin',
                    sourceLabel: t('opsEx.parse.handoffSrc'),
                    title: cleanTitle || aw.author?.nickname || t('opsEx.parse.handoffFallback'),
                    desc: rawDesc,
                    tags: extractedTags.slice(0, 8),
                  })
                  navigate('/content?tab=publish')
                }}
              >
                {t('opsEx.parse.bringToPublish')}
              </Button>
            ) : null}
            {batch && (batch.results?.filter((r) => r.ok).length || 0) > 1 ? (
              <Button size="sm" kind="ghost" onClick={() => setSec('parse')}>
                {t('opsEx.parse.switchBatch')}
              </Button>
            ) : null}
          </Row>
        }
      />
      {!aw ? (
        <Card title={t('parse.detail.emptyTitle')}>
          <Empty label={t('parse.detail.emptyLabel')} hint={t('parse.detail.emptyHint')} />
        </Card>
      ) : null}

      {aw ? (
        <>
          <Card
            title={
              isArticle ? (
                <span className="parse-card-title-row">
                  <span>{t('parse.detail.article')}</span>
                  <HelpTipPopover
                    size="sm"
                    title={t('parse.article.help.title')}
                    items={[t('parse.article.help.1'), t('parse.article.help.2')]}
                  />
                </span>
              ) : isImage ? t('parse.detail.image') : t('parse.detail.video')
            }
            subtitle={showDetails ? `aweme_id ${aw.aweme_id}` : (aw.author?.nickname ? t('opsEx.parse.authorPrefix', { name: aw.author.nickname }) : undefined)}
            actions={
              <Row gap={8}>
                {showDetails && !isImage && !isArticle && aw.play_url ? (
                  <CopyButton text={aw.play_url} label={t('parse.btn.copyPlay')} />
                ) : null}
                {showDetails && isImage && aw.music?.play_url ? (
                  <CopyButton
                    text={aw.music.play_url}
                    label={t('parse.btn.copyBackgroundMusic')}
                  />
                ) : null}
                {/* 长文没有可下载的视频，只提供正文；详情没取到时没有可分析 / 可下载的内容。 */}
                {isArticle ? (
                  aw.article?.markdown ? (
                    <CopyButton text={aw.article.markdown} label={t('parse.article.copyBody')} />
                  ) : null
                ) : isPartialAweme(aw) ? null : (
                  <>
                <Button
                  size="sm"
                  kind="primary"
                  busy={dlBusy === 'auto'}
                  disabled={dlBusy !== null && dlBusy !== 'auto'}
                  onClick={() => void runDownload(currentId, 'auto')}
                >
                  {t('parse.btn.downloadMedia')}
                </Button>
                <Button
                  size="sm"
                  kind="ghost"
                  busy={dlBusy === 'all'}
                  disabled={dlBusy !== null && dlBusy !== 'all'}
                  onClick={() => void runDownload(currentId, 'all')}
                >
                  {t('parse.btn.downloadAll')}
                </Button>
                {/* AI 入口（P2-07）：显式点击才发请求；外发白名单与计费说明收进 HelpTipPopover */}
                <div className="parse-ai-action-wrap">
                  <div className="parse-ai-btn-host">
                    <AiAnalyzeButton
                      scene={isImage ? 'image_text' : 'video'}
                      awemeId={aw.aweme_id}
                      digest={aiDigest}
                    />
                  </div>
                  <HelpTipPopover
                    size="sm"
                    title={t('opsEx.parse.aiScopeTitle')}
                    style={{ marginTop: 4 }}
                    items={[
                      t('opsEx.parse.aiScope1'),
                      aiFieldNames.length
                        ? t('opsEx.parse.aiScope2', { n: aiFieldNames.length, fields: aiFieldNames.join(', ') })
                        : t('opsEx.parse.aiScope2Fallback'),
                      t('opsEx.parse.aiScope3'),
                    ]}
                  />
                </div>
                  </>
                )}
              </Row>
            }
          >
            <div
              className={`parse-detail-grid${!isImage && !isArticle && commentsDrawerOpen ? ' has-comments' : ''}`}
              style={
                isArticle
                  ? { gridTemplateColumns: 'minmax(0, 1fr)' }
                  : isImage
                    ? { gridTemplateColumns: 'minmax(0, 1.25fr) minmax(min(100%, 300px), 0.75fr)' }
                    : undefined
              }
            >
              {/* 口令已翻译出作品、但详情没取到：先说清楚下面哪些信息是可信的。 */}
              {isPartialAweme(aw) ? (
                <div
                  role="status"
                  style={{
                    gridColumn: '1 / -1',
                    padding: '10px 14px',
                    borderRadius: 10,
                    border: '1px solid rgba(245, 158, 11, 0.35)',
                    background: 'rgba(245, 158, 11, 0.08)',
                  }}
                >
                  <div style={{ fontWeight: 700, fontSize: 13 }}>{t('parse.detail.partial')}</div>
                  <div className="muted hint" style={{ marginTop: 4 }}>
                    {t('parse.detail.partialHint')} {aw.detail_error}
                  </div>
                </div>
              ) : null}
              {/* 视觉区（P1-11）：视频态只有 <video poster> 一个视觉区域；
                  封面 <img> 仅出现在图文分支或 Failed 占位。 */}
              <div style={{ minWidth: 0 }}>
                {isArticle ? (
                  /* 长文：封面 + 摘要 + 正文（正文是不可信的外部内容，统一走 Markdown 消毒渲染）。 */
                  <div style={{ minWidth: 0 }}>
                    {aw.cover ? (
                      <img
                        src={aw.cover}
                        alt={t('parse.alt.cover')}
                        style={{
                          width: '100%',
                          maxHeight: 360,
                          objectFit: 'cover',
                          borderRadius: 8,
                          border: '1px solid var(--line)',
                          marginBottom: 12,
                        }}
                      />
                    ) : null}
                    {aw.article?.title ? (
                      <div style={{ fontSize: 18, fontWeight: 700, lineHeight: 1.4, marginBottom: 8 }}>
                        {aw.article.title}
                      </div>
                    ) : null}
                    {aw.article?.abstract ? (
                      <div
                        style={{
                          marginBottom: 12,
                          padding: '10px 14px',
                          borderRadius: 8,
                          background: 'var(--bg3)',
                          border: '1px solid var(--line)',
                        }}
                      >
                        <div className="muted hint" style={{ marginBottom: 4 }}>
                          {t('parse.article.abstract')}
                        </div>
                        <div style={{ fontSize: 13, lineHeight: 1.7, whiteSpace: 'pre-wrap' }}>
                          {aw.article.abstract}
                        </div>
                      </div>
                    ) : null}
                    {aw.article?.markdown ? (
                      <Markdown text={aw.article.markdown} />
                    ) : (
                      <div className="state muted">{t('parse.article.empty')}</div>
                    )}
                    {aw.article?.truncated ? (
                      <div className="muted hint" style={{ marginTop: 8 }}>
                        {t('parse.article.truncated', { n: aw.article.markdown?.length ?? 0 })}
                      </div>
                    ) : null}
                  </div>
                ) : isImage ? (
                  <ImageGallery
                    images={aw.images ?? []}
                    items={aw.image_items}
                  />
                ) : playPhase === 'refetching' ? (
                  /* 重取期间给加载态，别让用户对着坏掉的播放器反复点 */
                  <div className="state muted">{t('parse.play.retrying')}</div>
                ) : playFailed ? (
                  <div className="state">
                    {aw.cover ? (
                      <img
                        src={aw.cover}
                        alt={t('parse.alt.cover')}
                        style={{
                          width: '100%',
                          borderRadius: 8,
                          border: '1px solid var(--line)',
                          opacity: 0.5,
                        }}
                      />
                    ) : (
                      <div className="muted hint">{t('parse.noCover')}</div>
                    )}
                    <div style={{ color: 'var(--bad)', marginTop: 8, fontSize: 13 }}>
                      {t(PLAY_REASON_KEY[playEffectiveReason])}
                    </div>
                    <div className="row" style={{ gap: 8, marginTop: 10 }}>
                      <Button size="sm" kind="primary" onClick={retryPlay}>
                        {t('parse.play.retry')}
                      </Button>
                      <Button
                        size="sm"
                        kind="ghost"
                        busy={dlBusy === 'auto'}
                        disabled={dlBusy !== null && dlBusy !== 'auto'}
                        onClick={() => void runDownload(currentId, 'auto')}
                      >
                        {t('parse.btn.downloadMedia')}
                      </Button>
                    </div>
                    <div className="muted hint" style={{ marginTop: 8 }}>
                      {t('parse.play.download_hint')}
                    </div>
                  </div>
                ) : (
                  <DanmakuPlayer
                    key={playNonce}
                    src={playUrl}
                    poster={aw.cover}
                    title={aw.desc || t('opsEx.parse.videoFallbackTitle')}
                    onError={handlePlayError}
                    comments={chronologicalDanmaku}
                    onToggleComments={() => setCommentsDrawerOpen((v) => !v)}
                    commentsCount={cmt?.total || aw.statistics?.comment_count || 0}
                    isCommentsOpen={commentsDrawerOpen}
                    aspectWidth={aw.video_width ?? aw.video?.width ?? aw.width}
                    aspectHeight={aw.video_height ?? aw.video?.height ?? aw.height}
                  />
                )}
              </div>

              {/* 右侧悬浮/吸附式评论抽屉 (触底自动加载下一批) */}
              {!isImage && !isArticle && commentsDrawerOpen && (
                <div
                  className="card"
                  style={{
                    padding: '14px 16px',
                    display: 'flex',
                    flexDirection: 'column',
                    maxHeight: '560px',
                    height: '100%',
                    boxShadow: 'var(--shadow-card)',
                    border: '1px solid var(--line)',
                    borderRadius: 'var(--radius)',
                    background: 'var(--bg2)',
                  }}
                >
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      marginBottom: 10,
                      paddingBottom: 8,
                      borderBottom: '1px solid var(--line)',
                    }}
                  >
                    <div style={{ fontWeight: 700, fontSize: 14, display: 'flex', alignItems: 'center', gap: 6 }}>
                      <span>💬</span>
                      <span>{t('opsEx.parse.allComments')}</span>
                      <span style={{ fontSize: 12, color: 'var(--fg3)', fontWeight: 'normal' }}>
                        ({cmt?.items?.length || 0} / {cmt?.total || aw.statistics?.comment_count || 0})
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => setCommentsDrawerOpen(false)}
                      style={{
                        background: 'transparent',
                        border: 'none',
                        cursor: 'pointer',
                        color: 'var(--fg3)',
                        fontSize: 16,
                        padding: '2px 6px',
                      }}
                      title={t('opsEx.parse.collapseDrawer')}
                    >
                      ✕
                    </button>
                  </div>

                  {/* 评论列表 (支持滚动到底部自动加载) */}
                  <div
                    onScroll={(e) => {
                      const el = e.currentTarget
                      if (el.scrollHeight - el.scrollTop - el.clientHeight < 40 && !cmtBusy && cmt?.hasMore) {
                        if (currentId && cmt.limit < COMMENT_MAX) {
                          void loadComments(currentId, Math.min(cmt.limit + 20, COMMENT_MAX), false)
                        }
                      }
                    }}
                    style={{
                      flex: 1,
                      overflowY: 'auto',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 8,
                      paddingRight: 4,
                    }}
                  >
                    {(cmt?.items || []).length === 0 ? (
                      <div style={{ padding: '40px 0', textAlign: 'center', color: 'var(--fg3)', fontSize: 13 }}>
                        {cmtBusy ? t('opsEx.parse.cmtLoading') : t('opsEx.parse.cmtEmpty')}
                      </div>
                    ) : (
                      (cmt?.items || []).map((c: any, i: number) => (
                        <div
                          key={c.cid || i}
                          style={{
                            padding: '8px 10px',
                            borderRadius: 8,
                            background: 'var(--bg3)',
                            border: '1px solid var(--line)',
                            fontSize: 12,
                          }}
                        >
                          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
                            <span style={{ fontWeight: 600, color: 'var(--fg)' }}>
                              {typeof c.user === 'string' ? c.user : (c.user as any)?.nickname || t('opsEx.parse.dyUser')}
                            </span>
                            <span style={{ fontSize: 11, color: 'var(--fg3)' }}>
                              {c.create_time ? new Date(c.create_time * 1000).toLocaleDateString(getLocaleTag()) : ''}
                            </span>
                          </div>
                          <div style={{ color: 'var(--fg)', lineHeight: 1.4, wordBreak: 'break-word' }}>
                            {c.text}
                          </div>
                          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', marginTop: 4, fontSize: 11, color: 'var(--fg3)', gap: 4 }}>
                            <span>👍</span>
                            <span>{c.digg ?? (c as any).digg_count ?? 0}</span>
                          </div>
                        </div>
                      ))
                    )}
                    {cmtBusy && (
                      <div style={{ textAlign: 'center', padding: '10px 0', fontSize: 12, color: 'var(--primary)' }}>
                        {t('opsEx.parse.loadingMoreCmt')}
                      </div>
                    )}
                    {!cmtBusy && cmt?.hasMore && (
                      <button
                        type="button"
                        className="btn btn-ghost"
                        style={{ width: '100%', fontSize: 12, padding: '6px 0', marginTop: 4 }}
                        onClick={() => {
                          if (currentId) void loadComments(currentId, Math.min((cmt?.limit || 20) + 20, COMMENT_MAX), false)
                        }}
                      >
                        {t('opsEx.parse.loadMoreCmt')}
                      </button>
                    )}
                    {!cmt?.hasMore && (cmt?.items || []).length > 0 && (
                      <div style={{ textAlign: 'center', padding: '6px 0', fontSize: 11, color: 'var(--fg3)' }}>
                        {t('opsEx.parse.allCmtShown')}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* 信息区 */}
              <div style={{ minWidth: 0 }}>
                <div className="row" style={{ gap: 8, marginBottom: 8 }}>
                  {isArticle ? (
                    <Badge tone="info">{t('parse.badge.article')}</Badge>
                  ) : (
                    <Badge tone={isImage ? 'warn' : 'ok'}>
                      {isImage ? t('parse.badge.image') : t('parse.badge.video')}
                    </Badge>
                  )}
                  {/* 口令是抖音服务端精确翻译成作品的（不是按标题猜的）。 */}
                  {aw.command?.via === 'protocol' ? (
                    <Badge tone="info">{t('parse.badge.commandResolved')}</Badge>
                  ) : null}
                  {isPartialAweme(aw) ? (
                    <Badge tone="warn">{t('parse.badge.partial')}</Badge>
                  ) : null}
                  {aw.duration && !isArticle ? <Badge tone="neutral">{fmtDuration(aw.duration)}</Badge> : null}
                  {isArticle && aw.article?.read_time ? (
                    <Badge tone="neutral">{t('parse.article.readTime', { n: aw.article.read_time })}</Badge>
                  ) : null}
                  {showDetails && aw.type !== undefined ? <Badge tone="neutral">{t('pageUi.contentType')} {aw.type}</Badge> : null}
                </div>

                <div className="clamp-3" style={{ fontWeight: 600, marginBottom: 6, whiteSpace: 'pre-wrap' }}>
                  {aw.desc || t('parse.noDesc')}
                </div>

                <div className="muted hint" style={{ marginBottom: 10 }}>
                  {t('parse.label.author')} <strong>{aw.author?.nickname || '—'}</strong>
                  {showDetails && aw.author?.uid ? (
                    <>
                      {' · '}
                      uid <Mono>{String(aw.author.uid)}</Mono>
                    </>
                  ) : null}
                </div>

                <StatRow min={110}>
                  <StatTile
                    label={t('parse.stat.like')}
                    value={<span title={showDetails ? statTitle(statLike) : undefined}>{fmtStat(aw.statistics?.digg_count, statLike, fmt)}</span>}
                  />
                  <StatTile
                    label={t('parse.stat.comment')}
                    value={<span title={showDetails ? statTitle(statComment) : undefined}>{fmtStat(aw.statistics?.comment_count, statComment, fmt)}</span>}
                  />
                  <StatTile
                    label={t('parse.stat.collect')}
                    value={<span title={showDetails ? statTitle(statCollect) : undefined}>{fmtStat(aw.statistics?.collect_count, statCollect, fmt)}</span>}
                  />
                  <StatTile
                    label={t('parse.stat.share')}
                    value={<span title={showDetails ? statTitle(statShare) : undefined}>{fmtStat(aw.statistics?.share_count, statShare, fmt)}</span>}
                  />
                  {showDetails ? (
                    <StatTile
                      label={t('parse.stat.play')}
                      value={<span title={statTitle(statPlay)}>{fmtStat(aw.statistics?.play_count, statPlay, fmt)}</span>}
                    />
                  ) : null}
                </StatRow>

                {aw.music?.title || aw.music?.play_url ? (
                  <div className="muted hint" style={{ marginTop: 10 }}>
                    {isImage ? t('parse.label.backgroundMusic') : t('parse.label.music')}
                    {aw.music.title ? ` ${aw.music.title}` : ''}
                    {aw.music.author ? ` · ${aw.music.author}` : ''}
                    {showDetails && aw.music.play_url ? ' ' : ''}
                    {showDetails && aw.music.play_url ? (
                      <CopyButton
                        text={aw.music.play_url}
                        label={isImage
                          ? t('parse.btn.copyBackgroundMusic')
                          : t('parse.btn.copyAudio')}
                      />
                    ) : null}
                  </div>
                ) : null}
              </div>
            </div>

            {/* 直链表格 —— 管理员保留完整直链与调试列，普通用户展示极简单项保存按钮 */}
            {showDetails ? (
            <div style={{ marginTop: 14 }}>
              <div className="muted hint" style={{ marginBottom: 6 }}>
                {t('parse.dl.title')}
              </div>
              <Table
                rows={dlRows}
                empty={t('parse.dl.empty')}
                rowKey={(r) => r.key}
                columns={[
                  { key: 'name', label: t('parse.dl.col.type'), width: 112, shrink: true },
                  {
                    key: 'url',
                    label: t('parse.dl.col.url'),
                    clip: 60,
                    render: (r) => (
                      <span style={{ wordBreak: 'break-all', fontSize: 12 }}>
                        {r.url.slice(0, 110)}
                        {r.url.length > 110 ? '…' : ''}
                      </span>
                    ),
                  },
                  {
                    key: 'act',
                    label: '',
                    width: 184,
                    shrink: true,
                    render: (r) => {
                      const st = rowDl[r.key]
                      const safeRowUrl = safeExternalUrl(r.url)
                      return (
                        <Row gap={4}>
                          <CopyButton text={r.url} label={t('parse.btn.copy')} />
                          {safeRowUrl && (
                            <a
                              className="btn btn-ghost btn-sm"
                              href={safeRowUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                            >
                              {t('parse.btn.open')}
                            </a>
                          )}
                          <Button
                            size="sm"
                            kind="primary"
                            busy={!!st?.busy}
                            disabled={!currentId || !!st?.busy}
                            title={t('parse.btn.rowDownloadTitle', { name: r.name })}
                            onClick={() => void runRowDownload(r, currentId)}
                          >
                            {t('parse.btn.download')}
                          </Button>
                        </Row>
                      )
                    },
                  },
                  {
                    key: 'dl',
                    label: t('parse.dl.col.result'),
                    width: 190,
                    render: (r) => {
                      const st = rowDl[r.key]
                      if (!st) return <span className="muted hint">—</span>
                      if (st.busy) return <span className="muted hint">{t('parse.dl.busy')}</span>
                      if (st.error) {
                        return (
                          <span
                            style={{ color: 'var(--bad)', fontSize: 12 }}
                            title={st.error}
                          >
                            {t('parse.dl.fail', { e: trunc(st.error, 30) })}
                          </span>
                        )
                      }
                      return (
                        <div className="row" style={{ gap: 6, alignItems: 'center' }}>
                          <span style={{ fontSize: 12, color: 'var(--ok)', fontWeight: 600 }} title={st.path || st.file || ''}>
                            {t('opsEx.parse.savedLocal', { size: fmtBytes(st.bytes) })}
                          </span>
                          {st.file ? (
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              style={{ fontSize: 11, padding: '1px 6px' }}
                              onClick={() => downloadFileToLocal('parse', st.file || '')}
                              title={t('opsEx.parse.redownloadTip')}
                            >
                              {t('opsEx.parse.redownload')}
                            </button>
                          ) : null}
                        </div>
                      )
                    },
                  },
                ]}
              />
            </div>
            ) : dlRows.length > 0 ? (
            <div style={{ marginTop: 12, paddingTop: 10, borderTop: '1px solid var(--line)' }}>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                <span className="muted hint">{t('opsEx.parse.singleSave')}</span>
                {dlRows.map((r) => {
                  const st = rowDl[r.key]
                  return (
                    <div key={r.key} style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                      <Button
                        size="sm"
                        kind={st?.file ? 'ghost' : 'default'}
                        busy={!!st?.busy}
                        disabled={!currentId || !!st?.busy}
                        onClick={() => void runRowDownload(r, currentId)}
                      >
                        {t('opsEx.parse.saveItem', { name: r.name })}
                      </Button>
                      {st?.file ? (
                        <span style={{ fontSize: 11.5, color: 'var(--ok)', fontWeight: 600 }}>
                          ✓ {fmtBytes(st.bytes)}
                        </span>
                      ) : st?.error ? (
                        <span style={{ fontSize: 11.5, color: 'var(--bad)' }} title={st.error}>
                          {t('opsEx.parse.saveFail')}
                        </span>
                      ) : null}
                    </div>
                  )
                })}
              </div>
            </div>
            ) : null}
          </Card>

          {dl ? (
            showDetails ? (
            <Card title={t('parse.dled.title')} subtitle={dl.dir}>
              {/* 下载引导（P1-10）：只给落盘目录 + 复制路径 + 系统播放器提示，
                  不做页面内本地 <video>。 */}
              {dl.dir ? (
                <div className="row" style={{ gap: 8, marginBottom: 8 }}>
                  <Mono>{dl.dir}</Mono>
                  <CopyButton text={dl.dir} label={t('parse.btn.copyPath')} />
                </div>
              ) : null}
              <div className="muted hint" style={{ marginBottom: 8 }}>
                {t('parse.play.download_hint')}
              </div>
              <div className="muted hint" style={{ marginBottom: 8 }}>
                {t('parse.dled.summary', {
                  n: dl.files?.length || 0,
                  mb: ((dl.total_bytes || 0) / 1048576).toFixed(2),
                })}
              </div>
              <div style={{ display: 'grid', gap: 6 }}>
                {(dl.files || []).map((f, i) => (
                  <div
                    key={i}
                    className="row"
                    style={{ gap: 8, justifyContent: 'space-between' }}
                  >
                    <Mono>{f.file}</Mono>
                    <span className="muted hint">
                      {f.kind || 'file'} · {((f.bytes || 0) / 1048576).toFixed(2)} MB
                    </span>
                    <CopyButton text={f.path || ''} label={t('parse.btn.copyPath')} />
                  </div>
                ))}
              </div>
            </Card>
            ) : (
            <Card
              title={t('opsEx.parse.savedCardTitle')}
              subtitle={t('opsEx.parse.savedCardSub', { n: dl.files?.length || 0, size: fmtBytes(dl.total_bytes) })}
            >
              <div className="muted hint" style={{ marginBottom: 8 }}>
                {t('opsEx.parse.savedHint')}
              </div>
              <div style={{ display: 'grid', gap: 6 }}>
                {(dl.files || []).map((f, i) => (
                  <div
                    key={i}
                    className="row"
                    style={{ gap: 8, justifyContent: 'space-between', alignItems: 'center' }}
                  >
                    <span style={{ fontSize: 13 }}>{f.file}</span>
                    <div className="row" style={{ gap: 8, alignItems: 'center' }}>
                      <span className="muted hint">{fmtBytes(f.bytes)}</span>
                      {f.file ? (
                        <Button
                          size="sm"
                          kind="ghost"
                          onClick={() => downloadFileToLocal('parse', f.file || '')}
                        >
                          {t('opsEx.parse.redownload')}
                        </Button>
                      ) : null}
                    </div>
                  </div>
                ))}
              </div>
            </Card>
            )
          ) : null}

          {dlError ? (
            <Card title={t('parse.dled.failTitle')}>
              <Async
                loading={false}
                error={dlError}
                data={null}
                onRetry={() => void runDownload(currentId, dlKind.current)}
              >
                {() => null}
              </Async>
            </Card>
          ) : null}
        </>
      ) : null}

      <StepWizardFooter
        steps={wizardSteps}
        activeId={sec}
        onChange={handleStepChange}
        pendingHint={t('opsEx.parse.pendParse')}
        readyHint={t('opsEx.parse.readyPreview')}
      />
      </div>
      )}

      {sec === 'comment' && (
      <div className="wiz-panel-stage">
      <StepStageBanner
        stepNumber={3}
        title={showDetails ? t('opsEx.parse.s3ProTitle') : t('opsEx.parse.stage3Simple')}
        subtitle={
          showDetails
            ? (cmt && cmt.id === currentId
                ? t('opsEx.parse.stage3ProLoaded', { n: cmt.items.length, total: cmt.total })
                : t('opsEx.parse.stage3ProEmpty'))
            : (cmt && cmt.id === currentId
                ? t('opsEx.parse.stage3SimpleLoaded', { n: cmt.items.length })
                : t('opsEx.parse.stage3SimpleEmpty'))
        }
        actions={
          cmt && cmt.id === currentId && cmt.items.length > 0 ? (
            <Button size="sm" kind="ghost" onClick={exportCommentsCsv}>
              {t('opsEx.parse.exportCsv')}
            </Button>
          ) : undefined
        }
      />
      {!aw ? (
        <Card title={t('parse.cmt.emptyTitle')}>
          <Empty label={t('parse.cmt.emptyLabel')} hint={t('parse.cmt.emptyHint')} />
        </Card>
      ) : null}

      {aw ? (
        <>
          {/* 评论 —— 解析成功即自动加载，切换作品会清空重拉 */}
          <Card
            title={t('parse.cmt.title')}
            subtitle={
              cmt && cmt.id === currentId
                ? t('parse.cmt.sub.loaded', { total: cmt.total, n: cmt.items.length })
                : cmtBusy
                  ? t('parse.cmt.loading')
                  : ''
            }
            actions={
              <Row gap={6}>
                {cmt && cmt.id === currentId && cmt.hasMore ? (
                  <Button
                    size="sm"
                    kind="primary"
                    busy={cmtBusy}
                    onClick={() =>
                      void loadComments(currentId, Math.min(cmt.limit + COMMENT_PAGE, COMMENT_MAX))
                    }
                  >
                    {t('parse.cmt.loadMore')}
                  </Button>
                ) : null}
                <Button
                  size="sm"
                  kind="ghost"
                  busy={cmtBusy}
                  onClick={() => void loadComments(currentId, cmtLimit.current)}
                >
                  {t('parse.cmt.reload')}
                </Button>
              </Row>
            }
          >
            {cmtBusy && !(cmt && cmt.id === currentId) ? (
              <div className="state muted">{t('parse.cmt.loading')}</div>
            ) : (
              <Async
                loading={cmtBusy}
                error={cmtError}
                data={cmt && cmt.id === currentId ? cmt : null}
                onRetry={() => void loadComments(currentId, cmtLimit.current)}
                emptyLabel={t('parse.cmt.noData')}
              >
                {(c) =>
                  c.items.length === 0 ? (
                    <Empty label={t('parse.cmt.none')} hint={t('parse.cmt.noneHint')} />
                  ) : (
                    <Table
                      rows={c.items}
                      rowKey={(_, i) => String(i)}
                      columns={[
                        {
                          key: 'user',
                          label: t('parse.cmt.col.user'),
                          width: 150,
                          clip: 14,
                          render: (x) => <span>{x.user || '—'}</span>,
                        },
                        {
                          key: 'text',
                          label: t('parse.cmt.col.text'),
                          render: (x) => <span style={{ whiteSpace: 'pre-wrap' }}>{x.text || ''}</span>,
                        },
                        {
                          key: 'create_time',
                          label: t('parse.cmt.col.time'),
                          width: 165,
                          shrink: true,
                          render: (x) => (
                            <span className="muted hint" style={{ whiteSpace: 'nowrap' }}>
                              {fmtTime(x.create_time)}
                            </span>
                          ),
                        },
                        {
                          key: 'digg',
                          label: t('parse.cmt.col.like'),
                          width: 80,
                          num: true,
                          shrink: true,
                          render: (x) => <span>{fmt(x.digg)}</span>,
                        },
                        {
                          key: 'reply_count',
                          label: t('parse.cmt.col.reply'),
                          width: 80,
                          num: true,
                          shrink: true,
                          render: (x) => <span>{fmt(x.reply_count)}</span>,
                        },
                      ]}
                    />
                  )
                }
              </Async>
            )}
          </Card>
        </>
      ) : null}

      <StepWizardFooter
        steps={wizardSteps}
        activeId={sec}
        onChange={handleStepChange}
        pendingHint={cmtBusy ? t('opsEx.parse.cmtBusyHint') : t('opsEx.parse.pendCmt')}
        readyHint={t('opsEx.parse.readyCmt', { n: cmt?.items.length ?? 0 })}
        finishAction={
          <Button size="sm" kind="primary" onClick={() => setSec('parse')}>
            {t('opsEx.parse.parseNew')}
          </Button>
        }
      />
      </div>
      )}
      </Stack>
          <SliderVerifyModal
        open={sliderOpen}
        onClose={() => setSliderOpen(false)}
        onSuccess={() => void runParse(raw)}
        scene="parse"
        title={t('opsEx.parse.sliderTitle')}
        hint={t('opsEx.parse.sliderHint')}
      />
    </Page>
  )
}

function fmt(v: unknown): string {
  if (v === null || v === undefined) return '—'
  const n = Number(v)
  if (!Number.isFinite(n)) return String(v)
  if (n >= 100000000) return t('parse.unit.100m', { n: (n / 100000000).toFixed(1) })
  if (n >= 10000) return t('parse.unit.10k', { n: (n / 10000).toFixed(1) })
  return String(n)
}
