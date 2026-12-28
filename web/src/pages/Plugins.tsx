// 插件页: 「已安装」/「市场」两个标签 + 底部可折叠事件日志。
//
// 为什么整页只放两个标签:
//   原来的三个标签把「事件」和「插件管理」平级, 但事件日志是**排查辅助**,
//   不是并列的业务对象 —— 它被收到页面底部做成可折叠区, 两个主标签只留
//   「我装了什么」和「我还能装什么」。
//
// 数据来源全部走后端真实路由, 不在前端推断字段:
//   GET  /api/plugins                          已装插件 + 宿主状态 + 权限白名单
//   GET  /api/plugins/catalog                  权限白名单 / UI 组件能力表
//   GET  /api/plugins/{id}/health              崩溃 / 重启 / 健康 / 运行时订阅
//   GET  /api/plugins/{id}/ui                  声明式面板 + 实际数据
//   GET  /api/plugins/events                   事件登记表 / 最近事件 / 订阅关系
//   GET  /api/plugins/market                   市场索引 (本地目录 + zip 扫描)
//   POST /api/plugins/market/{id}/check        静态检查 (只读 manifest, 不执行代码)
//   POST /api/plugins/market/{id}/ai_review    AI 研判 (结论落库, 绑 sha256)
//   POST /api/plugins/market/install           安装 (必须 confirm=true)
//
// 安全上的取舍 (与后端刻意保持一致, 不在这里包装成"更安全"):
//   * 静态检查 + sha256 比对是**确定性**放行闸; AI 研判是概率性研判 (模型可能
//     被投毒), 但 2026-10-18 起按用户「装前审」要求, plugins.require_ai_review=true
//     (默认) 时 official/remote 条目必须有未推翻的研判结论才放行; imported
//     层级视为人工导入显式确认, 不强制。判定字段 advisory=false 参与强制。
//   * 安装前一定要 Confirm 并把申请的权限(尤其高危)摊开给用户看。
//   * 卸载一定会删本机安装目录, 必须 Confirm 且写明后果。

import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate } from 'react-router-dom'
import { ApiError, api, useAction, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import {
  formatPlatformBadge,
  platformDisplayName,
  pluginMatchesPlatform,
  usePlatform,
} from '../PlatformContext'
import { t, useLang } from '../i18n'
import { localizePluginPanel, pluginDisplayDescription, pluginDisplayName, pluginMetadataId, pluginPanelTitle, pluginStatusText, pluginUiText } from '../lib/pluginI18n'
import { Markdown } from '../components/Markdown'
import { HelpTipPopover } from '../components/HelpTip'
import PluginWizard from '../components/PluginWizard'
import PageSettings from '../components/settings/PageSettings'
import {
  StepStageBanner,
  StepWizardBar,
  StepWizardFooter,
  useStepFlowMode,
  type StepFlowMode,
  type WizardStepDef,
} from '../components/StepWizard'
import {
  Async,
  Badge,
  Button,
  Card,
  Confirm,
  CopyButton,
  Empty,
  ErrorBox,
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
  Textarea,
  ago,
} from '../components/ui'
import type { Tone } from '../components/ui'

// ================================================================= 真实类型
//
// 全部对照 console/plugin_host.py / plugin_market.py / plugin_ui.py 核实过。
// 拿不准的一律可选或 unknown: 宁可少显示一个字段, 也不要编造一个不存在的字段。

/** console/plugin_manifest.py permission_catalog() 的一行 */
interface PermissionInfo {
  name: string
  desc?: string
  group?: string
  dangerous?: boolean
}

interface ComponentTypeRow {
  type: string
  label?: string
  desc?: string
}

/** GET /api/plugins/catalog */
interface Catalog {
  permissions?: PermissionInfo[]
  ui?: { components?: ComponentTypeRow[] }
  platform_version?: string
}

/** console/plugin_host.py PluginRecord.public() —— 状态字段叫 state, 不是 status */
interface InstalledPlugin {
  plugin_id: string
  name?: string
  version?: string
  author?: string
  description?: string
  platform?: string
  platforms?: string[]
  permissions?: string[]
  event_subscriptions?: string[]
  /** public() 只给面板 key 列表, 不含 schema */
  ui_panels?: string[]
  requires?: { platform?: string; plugins?: string[] }
  kind?: string
  source?: string
  state?: string
  enabled?: boolean
  user_enabled?: boolean
  host_enabled?: boolean
  allow_users?: boolean
  blocked_by_admin?: boolean
  policy_note?: string
  scope?: 'global' | 'user'
  loaded_at?: number | null
  enabled_at?: number | null
  last_error?: string | null
  last_error_at?: number | null
  /** 列表里的崩溃次数是 crashes; restarts 只在 /health */
  crashes?: number
  handler_errors?: number
  unhandled_events?: Record<string, number>
  subscriptions?: number
}

interface SubRow {
  event: string
  plugin_id?: string | null
  handler?: string
  delivered?: number
  errors?: number
  last_error?: string | null
}

/** console/plugin_host.py PluginManager.health() */
interface Health {
  ok?: boolean
  error?: string
  plugin_id?: string
  state?: string
  enabled?: boolean
  healthy?: boolean
  crashes?: number
  handler_errors?: number
  restarts?: number
  task_state?: string | null
  uptime_s?: number | null
  last_error?: string | null
  last_error_at?: number | null
  has_run_hook?: boolean
  subscriptions?: SubRow[]
  unhandled_events?: Record<string, number>
  validation?: { ok?: boolean; errors?: string[]; warnings?: string[] }
  context?: { permissions?: string[]; denied?: number; full_trust?: boolean }
  full_trust?: boolean
}

interface BusStatus {
  subscriptions?: number
  by_plugin?: Record<string, number>
  buffered?: number
  in_flight?: number
  record_unwatched?: boolean
  stats?: { published?: number; delivered?: number; errors?: number; unwatched?: number }
}

interface HostStatus {
  enabled?: boolean
  full_trust?: boolean
  install_dir?: string
  install_dir_exists?: boolean
  plugins?: number
  by_state?: Record<string, number>
  bus?: BusStatus
}

/** GET /api/plugins */
interface PluginsListResp {
  plugins?: InstalledPlugin[]
  host?: HostStatus
  catalog?: Catalog
}

/** console/plugin_market.py 的市场条目。manifest 解析失败时这些字段是**缺失**的。 */
interface MarketEntry {
  plugin_id: string
  manifest_plugin_id?: string
  manifest?: Record<string, any>
  source?: string
  tier?: string
  kind?: string
  path?: string
  sha256?: string
  size?: number
  zip_files?: number
  name?: string
  version?: string
  author?: string
  description?: string
  platform?: string
  platforms?: string[]
  tags?: string[]
  permissions?: string[]
  event_subscriptions?: string[]
  ui?: unknown[]
  valid?: boolean
  error?: string
  remote_only?: boolean
  categories?: string[]
  license?: string
  homepage?: string
  installed?: boolean
  enabled?: boolean
  user_enabled?: boolean
  host_installed?: boolean
  host_enabled?: boolean
  allow_users?: boolean
  blocked_by_admin?: boolean
  policy_note?: string
}

/** console/plugin_market.py static_check() */
interface StaticCheck {
  ok?: boolean
  plugin_id?: string
  sha256?: string
  kind?: string
  permissions?: string[]
  dangerous_permissions?: string[]
  events?: string[]
  errors?: string[]
  warnings?: string[]
}

/** 模型只被要求输出这几个字段, 类型/存在性都不可信, 一律按 unknown 收窄。 */
interface AiReviewBody {
  risk?: string
  summary?: string
  concerns?: unknown
  recommendation?: string
}

/** POST /api/plugins/market/{id}/ai_review (失败时后端转成 HTTP 409) */
interface AiReviewResp {
  plugin_id?: string
  ok?: boolean
  advisory?: boolean
  review?: AiReviewBody
  error?: string
}

/** console/plugin_ui.py build_component() 的输出 */
interface PanelComponent {
  key: string
  type: string
  title?: string
  description?: string
  props?: Record<string, unknown>
  data_source?: string | null
  refresh_interval_s?: number | null
  /** 不同类型: table/chart/card/markdown/form/log 各自整形后的结构 */
  data?: unknown
  error?: string | null
  chart_type?: string | null
  /** 只有 tabs 有 */
  items?: PanelComponent[]
}

interface Panel {
  ok?: boolean
  plugin_id?: string
  panel_key?: string
  title?: string
  description?: string
  components?: PanelComponent[]
  error?: string | null
  errors?: string[]
  generated_at?: number
  /**
   * 插件声明的主题覆盖（scoped 到本面板容器）。
   * 只放行白名单 CSS 变量 + 颜色值，防 CSS 注入。
   */
  theme?: Record<string, string>
}

/** 插件主题覆盖 → 容器内联 CSS 变量。键/值白名单校验。 */
const THEME_VARS = new Set([
  '--bg', '--bg2', '--bg3', '--fg', '--fg2', '--fg3',
  '--accent', '--accent-solid', '--line', '--line-soft',
])

function themeStyle(theme?: Record<string, string>): React.CSSProperties | undefined {
  if (!theme || typeof theme !== 'object') return undefined
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(theme)) {
    if (!THEME_VARS.has(k)) continue
    if (typeof v !== 'string' || v.length > 64) continue
    // 颜色值：#hex / rgb() / 命名色 —— 拒绝 url(、expression 等注入
    if (!/^(#[0-9a-fA-F]{3,8}|rgb\(|hsl\(|[a-zA-Z]+\$)/.test(v) && !/^[a-zA-Z]+$/.test(v)) continue
    if (/url\(|expression|;|\{|\}/i.test(v)) continue
    out[k] = v
  }
  return Object.keys(out).length ? (out as React.CSSProperties) : undefined
}

interface PanelsResp {
  ok?: boolean
  plugin_id?: string
  title?: string
  error?: string | null
  panels?: Panel[]
  schemas?: unknown[]
}

interface RecentEvent {
  name: string
  ts?: number
  source?: string
  account_id?: string | null
  room_id?: string | null
  payload?: Record<string, unknown>
}

interface EventsResp {
  registry?: unknown[]
  recent?: RecentEvent[]
  bus?: BusStatus | null
  subscriptions?: SubRow[]
}

/** 宿主写操作的返回体: HTTP 200 也可能带 ok:false。 */
interface WriteResult {
  ok?: boolean
  plugin_id?: string
  message?: string
  error?: string
  errors?: string[]
  installed_to?: string
  sha256?: string
}

// ================================================================= 小工具

const STATE_TONE: Record<string, Tone> = {
  enabled: 'ok',
  loaded: 'info',
  done: 'ok',
  unloaded: 'neutral',
  disabled: 'neutral',
  discovered: 'neutral',
  broken: 'bad',
  crashed: 'bad',
}

/** 崩溃次数超过这个值就提示"可能陷入崩溃循环"。 */
const CRASH_LOOP_HINT = 5

function stateOf(p: InstalledPlugin): { tone: Tone; text: string } {
  const s = p.state ?? 'unknown'
  return { tone: STATE_TONE[s] ?? 'neutral', text: pluginStatusText(s) }
}

/** 权限元数据只来自 /api/plugins/catalog, 不在前端硬编码。 */
function findPerm(catalog: Catalog | undefined, name: string): PermissionInfo | undefined {
  return catalog?.permissions?.find((p) => p.name === name)
}

/** 不在白名单里的权限用 warn: 它不可能被真正授予。 */
function permTone(catalog: Catalog | undefined, name: string): Tone {
  const info = findPerm(catalog, name)
  if (!info) return 'warn'
  return info.dangerous ? 'bad' : 'neutral'
}

function isDangerous(catalog: Catalog | undefined, name: string): boolean {
  return findPerm(catalog, name)?.dangerous === true
}

/**
 * 宿主的写操作约定: HTTP 200 不等于成功。
 * ok:false / errors[] 必须当失败处理, 否则 UI 会显示"成功"但实际没生效。
 */
function writeProblem(r: unknown): string | null {
  if (!r || typeof r !== 'object') return null
  const o = r as WriteResult
  if (Array.isArray(o.errors) && o.errors.length) return o.errors.map(String).join('; ')
  if (o.ok === false) return o.message ?? o.error ?? t('plugin.err.ok_false')
  return null
}

function shortSha(s: string | undefined | null): string {
  return s ? s.slice(0, 12) : '—'
}

function strList(v: unknown): string[] {
  return Array.isArray(v) ? v.map((x) => String(x)) : []
}

/** 模型返回的 risk/recommendation 都不保证存在, 统一收窄成可渲染结论。 */
function aiVerdict(body: AiReviewBody | undefined): { tone: Tone; text: string } | null {
  if (!body) return null
  switch (String(body.recommendation ?? '').toLowerCase()) {
    case 'install':
      return { tone: 'ok', text: t('plugin.ai.pass_install') }
    case 'review':
      return { tone: 'warn', text: t('plugin.ai.needs_review') }
    case 'reject':
      return { tone: 'bad', text: t('plugin.ai.fail_reject') }
    default:
      break
  }
  switch (String(body.risk ?? '').toLowerCase()) {
    case 'low':
      return { tone: 'ok', text: t('plugin.ai.low_no_reco') }
    case 'medium':
      return { tone: 'warn', text: t('plugin.ai.med_no_reco') }
    case 'high':
      return { tone: 'bad', text: t('plugin.ai.high_no_reco') }
    default:
      return { tone: 'neutral', text: t('plugin.ai.missing') }
  }
}

const RISK_TONE: Record<string, Tone> = { low: 'ok', medium: 'warn', high: 'bad' }

/**
 * 安装拦截原因 (null = 可安装)。
 *
 * 注意顺序: 先本地事实 (已装/清单非法/静态检查失败), 再看 AI 结论。
 * AI 只做辅助拦截 —— 后端的放行闸门仍然只有静态校验 + sha256。
 */
function installBlock(
  entry: MarketEntry,
  check: StaticCheck | undefined,
  review: AiReviewResp | undefined,
): string | null {
  if (entry.valid !== true) return t('plugin.block.manifest_invalid')
  if (check && check.ok === false) return t('plugin.block.check_failed')
  const reco = String(review?.review?.recommendation ?? '').toLowerCase()
  if (reco === 'reject') return t('plugin.block.ai_reject')
  if (!reco && String(review?.review?.risk ?? '').toLowerCase() === 'high') {
    return t('plugin.block.ai_high_noreco')
  }
  return null
}

// ================================================================= 页面

export default function Plugins() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const { user } = useAuth()
  const { platforms, activePlatform, activePlatformMeta } = usePlatform()
  const isAdmin = user?.role === 'admin'
  const [tab, setTab] = useState<'market' | 'installed'>('market')
  const [platformFilter, setPlatformFilter] = useState<string>(activePlatform || 'all')
  const [wizard, setWizard] = useState(false)

  useEffect(() => {
    setPlatformFilter(activePlatform || 'all')
  }, [activePlatform])

  // 子平台视图下严格锁定仅允许当前平台或「全平台通用」，绝不泄露其他无关平台插件
  const effectivePlatformFilter =
    activePlatform !== 'all' && platformFilter !== 'global' && platformFilter !== activePlatform
      ? activePlatform
      : platformFilter

  const listQ = useQuery<PluginsListResp>(() => api.get<PluginsListResp>('/api/plugins'), [])
  // catalog 是权限说明的唯一出处, 单独拉一次; 拉不到时退回 /api/plugins 里附的那份。
  const catalogQ = useQuery<Catalog>(() => api.get<Catalog>('/api/plugins/catalog'), [])

  const plugins = listQ.data?.plugins ?? []
  const filteredInstalledPlugins = useMemo(
    () =>
      effectivePlatformFilter === 'all'
        ? plugins
        : plugins.filter((p) =>
            pluginMatchesPlatform(p, effectivePlatformFilter, effectivePlatformFilter === 'global'),
          ),
    [plugins, effectivePlatformFilter],
  )
  const catalog = catalogQ.data?.permissions ? catalogQ.data : listQ.data?.catalog
  const host = listQ.data?.host

  const refreshAll = () => {
    listQ.reload()
    catalogQ.reload()
    window.dispatchEvent(new CustomEvent('plugin:changed'))
  }

  return (
    <Page
      title={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <span>{t('liveStd.k0529')}</span>
          <Badge tone={isAdmin ? 'info' : 'ok'}>
            {isAdmin ? t('liveStd.k0528') : t('liveStd.k0527')}
          </Badge>
          <HelpTipPopover
            size="sm"
            title={isAdmin ? t('liveStd.k0526') : t('liveStd.k0525')}
            items={
              isAdmin
                ? [
                    t('liveStd.k0524'),
                    t('liveStd.k0523'),
                  ]
                : [
                    t('liveStd.k0522'),
                    t('liveStd.k0521'),
                  ]
            }
          />
        </span>
      }
      actions={
        <>
          {isAdmin && <PageSettings prefixes={['plugins.']} buttonKind="default" />}
          {isAdmin && (
            <Button size="sm" onClick={() => setWizard(true)}>
              {t('plugin.btn.new')}
            </Button>
          )}
        </>
      }
    >
      <Stack gap={10}>
      <Tabs
        tabs={[
          { key: 'market', label: t('liveStd.k0346') },
          {
            key: 'installed',
            label: isAdmin ? t('liveStd.k0520') : t('liveStd.k0519'),
            count: filteredInstalledPlugins.length,
          },
        ]}
        active={tab}
        onChange={(k) => setTab(k as 'market' | 'installed')}
      />

      {/* 多平台筛选胶囊栏：全平台聚合视图展示全部平台；具体子平台视图严格隔离，仅显示当前平台与全平台通用 */}
      <div
        className="hstack"
        style={{
          flexWrap: 'wrap',
          gap: 6,
          padding: '6px 10px',
          borderRadius: 8,
          border: '1px solid var(--line)',
          background: 'var(--bg2)',
        }}
      >
        <span className="muted hint" style={{ fontWeight: 600, marginRight: 4 }}>
          {t('liveStd.k0518')}
        </span>
        {activePlatform === 'all' ? (
          <>
            <Button
              size="sm"
              kind={effectivePlatformFilter === 'all' ? 'primary' : 'ghost'}
              onClick={() => setPlatformFilter('all')}
            >
              {t('liveStd.k0517')}
            </Button>
            <Button
              size="sm"
              kind={effectivePlatformFilter === 'global' ? 'primary' : 'ghost'}
              onClick={() => setPlatformFilter('global')}
            >
              {t('liveStd.k0515')}
            </Button>
            {platforms.map((pl) => (
              <Button
                key={pl.platform_id}
                size="sm"
                kind={effectivePlatformFilter === pl.platform_id ? 'primary' : 'ghost'}
                onClick={() => setPlatformFilter(pl.platform_id)}
              >
                {pl.icon} {platformDisplayName(pl)}
                {pl.status === 'planned' ? t('liveStd.k0516') : ''}
              </Button>
            ))}
          </>
        ) : (
          <>
            <Button
              size="sm"
              kind={effectivePlatformFilter === activePlatform ? 'primary' : 'ghost'}
              onClick={() => setPlatformFilter(activePlatform)}
            >
              {activePlatformMeta?.icon || '🧩'} {activePlatformMeta ? platformDisplayName(activePlatformMeta) : activePlatform}
              {activePlatformMeta?.status === 'planned' ? t('liveStd.k0516') : ''}
            </Button>
            <Button
              size="sm"
              kind={effectivePlatformFilter === 'global' ? 'primary' : 'ghost'}
              onClick={() => setPlatformFilter('global')}
            >
              {t('liveStd.k0515')}
            </Button>
          </>
        )}
      </div>

      {tab === 'market' ? (
        <MarketTab
          isAdmin={isAdmin}
          catalog={catalog}
          installed={plugins}
          platformFilter={effectivePlatformFilter}
          onInstalled={refreshAll}
        />
      ) : (
        <InstalledTab
          isAdmin={isAdmin}
          loading={listQ.loading}
          error={listQ.error}
          plugins={listQ.data ? filteredInstalledPlugins : null}
          catalog={catalog}
          catalogBroken={!!catalogQ.error && !catalog}
          host={host}
          onChanged={refreshAll}
          onGoMarket={() => setTab('market')}
        />
      )}

      {isAdmin && <EventLogSection />}

      {isAdmin && (
        <PluginWizard
          open={wizard}
          onClose={() => setWizard(false)}
          onCreated={refreshAll}
        />
      )}
      </Stack>
    </Page>
  )
}

// ================================================================= 导入 (本地 / GitHub)

/** 任务 12: 本地路径或 GitHub 仓库一键导插件 (后端统一走校验+安全解包管线)。 */
function ImportCard(props: { onInstalled: () => void }) {
  useLang()
  const [localPath, setLocalPath] = useState('')
  const [ghRepo, setGhRepo] = useState('')
  const [ghSubdir, setGhSubdir] = useState('')
  const [msg, setMsg] = useState<string | null>(null)
  const local = useAction(async (path: string) => {
    const r = await api.post<{ plugin_id?: string }>(
      '/api/plugins/import/local', { path, confirm: true, enable: false })
    setMsg(t('plugin.imp.done', { id: r.plugin_id ?? '' }))
    props.onInstalled()
    return r
  })
  const gh = useAction(async (repo: string, subdir: string) => {
    const r = await api.post<{ plugin_id?: string }>(
      '/api/plugins/import/github',
      { repo, subdir: subdir.trim() || undefined, confirm: true, enable: false },
      undefined,
      120000,
    )
    setMsg(t('plugin.imp.done', { id: r.plugin_id ?? '' }))
    props.onInstalled()
    return r
  })

  const okLocal = () => {
    const p = localPath.trim()
    if (!p) return
    if (!window.confirm(t('plugin.imp.warn'))) return
    setMsg(null)
    void local.run(p)
  }
  const okGh = () => {
    const repo = ghRepo.trim()
    if (!repo) return
    if (!window.confirm(t('plugin.imp.warn'))) return
    setMsg(null)
    void gh.run(repo, ghSubdir)
  }

  return (
    <Card
      title={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <span>{t('plugin.imp.title')}</span>
          <HelpTipPopover
            size="sm"
            title={t('liveStd.k0514')}
            items={[t('plugin.imp.subtitle'), t('plugin.imp.enable_note'), t('plugin.imp.warn')]}
          />
        </span>
      }
    >
      <div className="hstack" style={{ gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
        <div style={{ flex: '1 1 260px', minWidth: 200 }}>
          <Field label={t('plugin.imp.local_label')}>
            <Input value={localPath} onChange={setLocalPath} placeholder={t('plugin.imp.local_ph')} />
          </Field>
        </div>
        <Button size="sm" kind="primary" busy={local.busy} onClick={okLocal}>
          {t('plugin.imp.btn_local')}
        </Button>
      </div>
      <div className="hstack" style={{ gap: 10, alignItems: 'flex-end', flexWrap: 'wrap', marginTop: 10 }}>
        <div style={{ flex: '1 1 260px', minWidth: 200 }}>
          <Field label={t('plugin.imp.gh_label')}>
            <Input value={ghRepo} onChange={setGhRepo} placeholder={t('plugin.imp.gh_ph')} />
          </Field>
        </div>
        <div style={{ flex: '1 1 180px', minWidth: 160 }}>
          <Field label={t('plugin.imp.subdir_label')}>
            <Input value={ghSubdir} onChange={setGhSubdir} placeholder={t('plugin.imp.subdir_ph')} />
          </Field>
        </div>
        <Button size="sm" busy={gh.busy} onClick={okGh}>
          {t('plugin.imp.btn_gh')}
        </Button>
      </div>
      {(local.error || gh.error) ? (
        <ErrorBox
          error={local.error ?? gh.error}
          onClose={() => {
            local.clear()
            gh.clear()
          }}
        />
      ) : null}
      {msg ? <div className="muted hint">{msg}</div> : null}
    </Card>
  )
}

// ================================================================= 已安装

function InstalledTab(props: {
  isAdmin: boolean
  loading: boolean
  error: unknown
  plugins: InstalledPlugin[] | null
  catalog?: Catalog
  catalogBroken: boolean
  host?: HostStatus
  onChanged: () => void
  onGoMarket: () => void
}) {
  useLang()
  const navigate = useNavigate()
  const { platforms } = usePlatform()
  const plugins = props.plugins ?? []
  const [selected, setSelected] = useState<string | null>(null)
  const [uninstallId, setUninstallId] = useState<string | null>(null)
  const [rowMenu, setRowMenu] = useState<{ plugin: InstalledPlugin; top: number; left: number; openUp: boolean } | null>(null)

  const openRowMenu = (p: InstalledPlugin, anchorEl: HTMLButtonElement) => {
    if (rowMenu?.plugin.plugin_id === p.plugin_id) {
      setRowMenu(null)
      return
    }
    const rect = anchorEl.getBoundingClientRect()
    const menuWidth = 156
    const menuHeight = 196
    const openUp = rect.bottom + menuHeight + 12 > window.innerHeight && rect.top > menuHeight + 12
    const left = Math.max(8, Math.min(rect.right - menuWidth, window.innerWidth - menuWidth - 8))
    const top = openUp ? rect.top - 6 : rect.bottom + 6
    setRowMenu({ plugin: p, top, left, openUp })
  }

  useEffect(() => {
    if (!rowMenu) return
    const close = () => setRowMenu(null)
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null
      if (target?.closest('[data-plugin-action-menu="true"]')) return
      setRowMenu(null)
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setRowMenu(null)
    }
    window.addEventListener('mousedown', onPointerDown)
    window.addEventListener('keydown', onKeyDown)
    window.addEventListener('resize', close)
    window.addEventListener('scroll', close, true)
    return () => {
      window.removeEventListener('mousedown', onPointerDown)
      window.removeEventListener('keydown', onKeyDown)
      window.removeEventListener('resize', close)
      window.removeEventListener('scroll', close, true)
    }
  }, [rowMenu])

  // 列表里没有"重启次数"和"是否健康", 只有 /health 有 —— 为每行各拉一次。
  // 单个插件 health 失败不该让整张表变红, 所以逐个 catch 后置 null。
  const ids = plugins.map((p) => p.plugin_id)
  const idsKey = ids.join('|')
  const healthQ = useQuery<Record<string, Health | null>>(
    async () => {
      const pairs = await Promise.all(
        ids.map(async (id): Promise<[string, Health | null]> => {
          try {
            return [id, await api.get<Health>(`/api/plugins/${encodeURIComponent(id)}/health`)]
          } catch {
            return [id, null]
          }
        }),
      )
      return Object.fromEntries(pairs)
    },
    [idsKey],
    { intervalMs: 15000 },
  )
  const healths = healthQ.data ?? {}

  const refresh = () => {
    props.onChanged()
    healthQ.reload()
  }

  // 动作只用一个 useAction: 行内按钮把目标 id 记在 pending 里, 避免每行都建 hooks。
  const [pending, setPending] = useState('')
  const act = useAction(
    async (arg: {
      id: string
      action: 'enable' | 'disable' | 'reload' | 'uninstall' | 'upgrade' | 'policy'
      allowUsers?: boolean
    }) => {
      let r: WriteResult
      if (arg.action === 'policy') {
        r = await api.post<WriteResult>(`/api/plugins/${encodeURIComponent(arg.id)}/admin/policy`, {
          allow_users: Boolean(arg.allowUsers),
        })
      } else {
        r = await api.post<WriteResult>(
          `/api/plugins/${encodeURIComponent(arg.id)}/${arg.action}`,
          undefined,
          arg.action === 'uninstall' ? { remove_files: true } : undefined,
        )
      }
      const bad = writeProblem(r)
      // 200 + ok:false 也是失败, 必须抛出来, 否则 UI 会当成成功。
      if (bad)
        throw new ApiError(200, t('plugin.err.action_failed', { action: arg.action, err: bad }), [bad], 'validation', r)
      refresh()
      return r
    },
  )

  const runAct = (
    id: string,
    action: 'enable' | 'disable' | 'reload' | 'uninstall' | 'upgrade' | 'policy',
    allowUsers?: boolean,
  ) => {
    setPending(`${id}:${action}`)
    void act.run({ id, action, allowUsers })
  }
  const busyOf = (id: string, action: string) => act.busy && pending === `${id}:${action}`

  const enabledCount = plugins.filter((p) => p.enabled).length
  const brokenCount = plugins.filter((p) => p.state === 'broken' || p.state === 'crashed').length
  const selectedPlugin = plugins.find((p) => p.plugin_id === selected) ?? null
  const uninstallTarget = plugins.find((p) => p.plugin_id === uninstallId) ?? null

  return (
    <>
      {props.isAdmin && <ImportCard onInstalled={props.onChanged} />}
      {props.isAdmin ? (
        <Card title={t('plugin.host.title')} subtitle={t('plugin.host.subtitle')}>
          <Async
            loading={props.loading && !props.host}
            error={props.error}
            data={props.host ?? null}
            onRetry={props.onChanged}
          >
            {(h) => (
              <StatRow>
                <StatTile label={t('plugin.host.stat_installed')} value={plugins.length} />
                <StatTile label={t('plugin.host.stat_enabled')} value={enabledCount} />
                <StatTile label={t('plugin.host.stat_broken')} value={brokenCount} />
                <StatTile label={t('plugin.host.stat_bus_errors')} value={h.bus?.stats?.errors ?? 0} />
                <StatTile
                  label="full_trust"
                  value={<Mono>{String(h.full_trust ?? false)}</Mono>}
                  hint={t('plugin.host.full_trust_hint')}
                />
                <StatTile
                  label={t('plugin.host.platform')}
                  value={<Mono>{props.catalog?.platform_version ?? '—'}</Mono>}
                />
              </StatRow>
            )}
          </Async>
          <div className="muted hint">
            {t('plugin.host.install_dir')}{' '}
            <Mono>{props.host?.install_dir ?? '—'}</Mono>
            {props.host?.install_dir_exists === false ? t('plugin.host.not_exists') : ''}
          </div>
        </Card>
      ) : (
        <Card
          title={t('liveStd.k0513')}
          subtitle={t('liveStd.k0512')}
          actions={
            <Button size="sm" kind="primary" onClick={props.onGoMarket}>
              {t('liveStd.k0511')}
            </Button>
          }
        >
          <StatRow>
            <StatTile label={t('liveStd.k0510')} value={plugins.length} />
            <StatTile label={t('liveStd.k0509')} value={enabledCount} />
            <StatTile label={t('liveStd.k0508')} value={Math.max(0, plugins.length - enabledCount)} />
          </StatRow>
        </Card>
      )}

      {props.catalogBroken && (
        <div className="errbox" style={{ marginTop: 10 }} role="alert">
          <div className="errbox-hd">
            <strong>{t('plugin.host.catalog_failed_title')}</strong>
          </div>
          <ul>
            <li>
              {t('plugin.host.catalog_failed_hint')}
            </li>
          </ul>
        </div>
      )}

      <div style={{ marginTop: 12 }}>
        <Card
          title={t('plugin.installed.title')}
          subtitle={t('plugin.installed.subtitle')}
          actions={
            <Button size="sm" kind="default" busy={props.loading || healthQ.loading} onClick={refresh}>
              {t('plugin.btn.refresh')}
            </Button>
          }
        >
          {props.error ? (
            <ErrorBox error={props.error} onRetry={props.onChanged} />
          ) : (
            <div style={{ overflowX: 'auto', width: '100%' }}>
              <Table<InstalledPlugin>
                rows={plugins}
                rowKey={(p) => p.plugin_id}
                empty={<Empty label={t('plugin.installed.empty_label')} hint={t('plugin.installed.empty_hint')} />}
                columns={[
                  {
                    key: 'name',
                    label: t('plugin.col.name'),
                    render: (p) => {
                      const pb = formatPlatformBadge(p.platform, platforms, p.platforms)
                      const displayName = pluginDisplayName(p)
                      return (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 3, maxWidth: 180, minWidth: 140 }}>
                          <span className="clamp-1" style={{ fontWeight: 600 }} title={displayName}>
                            {displayName}
                          </span>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                            <Badge tone={pb.tone}>
                              {pb.icon} {pb.label}
                            </Badge>
                            <span
                              style={{
                                fontSize: 11,
                                color: 'var(--fg3)',
                                maxWidth: 120,
                                overflow: 'hidden',
                                textOverflow: 'ellipsis',
                                whiteSpace: 'nowrap',
                              }}
                              title={p.plugin_id}
                            >
                              <Mono>{p.plugin_id}</Mono>
                            </span>
                          </div>
                        </div>
                      )
                    },
                  },
                  {
                    key: 'description',
                    label: t('plugin.col.desc'),
                    render: (p) => {
                      const desc = pluginDisplayDescription(p) || t('plugin.no_desc')
                      return (
                        <div
                          className="muted"
                          style={{
                            fontSize: 12.5,
                            maxWidth: 180,
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                          }}
                          title={desc}
                        >
                          {desc}
                        </div>
                      )
                    },
                  },
                  {
                    key: 'version',
                    label: t('plugin.col.version'),
                    shrink: true,
                    render: (p) => (
                      <span className="muted" style={{ whiteSpace: 'nowrap' }}>
                        v{p.version ?? '—'}
                      </span>
                    ),
                  },
                  {
                    key: 'permissions',
                    label: t('plugin.col.perms'),
                    shrink: true,
                    render: (p) => {
                      const perms = p.permissions ?? []
                      const danger = perms.filter((n) => isDangerous(props.catalog, n))
                      if (!perms.length) {
                        return (
                          <span className="muted" style={{ whiteSpace: 'nowrap' }}>
                            {t('plugin.none')}
                          </span>
                        )
                      }
                      return (
                        <span style={{ whiteSpace: 'nowrap' }} title={perms.join(', ')}>
                          {t('plugin.n_items', { n: perms.length })}
                          {danger.length > 0 && (
                            <span style={{ color: 'var(--bad)' }}>
                              {' '}
                              {t('plugin.danger_n', { n: danger.length })}
                            </span>
                          )}
                        </span>
                      )
                    },
                  },
                  {
                    key: 'state',
                    label: t('plugin.col.state'),
                    shrink: true,
                    render: (p) => {
                      if (p.blocked_by_admin && !props.isAdmin) {
                        return (
                          <span style={{ whiteSpace: 'nowrap' }}>
                            <Badge tone="bad">{t('liveStd.k0355')}</Badge>
                          </span>
                        )
                      }
                      const s = stateOf(p)
                      return (
                        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4, whiteSpace: 'nowrap' }}>
                          <Badge tone={s.tone}>{s.text}</Badge>
                          {props.isAdmin && p.allow_users === false && (
                            <Badge tone="warn">{t('liveStd.k0507')}</Badge>
                          )}
                        </div>
                      )
                    },
                  },
                  {
                    key: 'crashes',
                    label: t('plugin.col.crash_restart'),
                    shrink: true,
                    num: true,
                    render: (p) => {
                      const h = healths[p.plugin_id]
                      const crashes = p.crashes ?? 0
                      const restarts = h?.restarts ?? 0
                      const loopish = crashes > CRASH_LOOP_HINT || restarts > CRASH_LOOP_HINT
                      return (
                        <span
                          className={loopish ? '' : 'muted'}
                          style={{ whiteSpace: 'nowrap', ...(loopish ? { color: 'var(--bad)' } : {}) }}
                        >
                          {crashes} / {h ? restarts : '—'}
                        </span>
                      )
                    },
                  },
                  {
                    key: 'health',
                    label: t('plugin.col.health'),
                    shrink: true,
                    render: (p) => {
                      const h = healths[p.plugin_id]
                      if (!h) return <span className="muted" style={{ whiteSpace: 'nowrap' }}>—</span>
                      if (h.ok === false)
                        return (
                          <span style={{ whiteSpace: 'nowrap' }}>
                            <Badge tone="bad">{t('plugin.health.unreadable')}</Badge>
                          </span>
                        )
                      return (
                        <span style={{ whiteSpace: 'nowrap' }}>
                          {h.healthy ? (
                            <Badge tone="ok">{t('plugin.health.ok')}</Badge>
                          ) : (
                            <Badge tone="bad">{t('plugin.health.bad')}</Badge>
                          )}
                        </span>
                      )
                    },
                  },
                  {
                    key: 'act',
                    label: t('plugin.col.actions'),
                    shrink: true,
                    render: (p) => {
                      const id = p.plugin_id
                      const blockedUser = !props.isAdmin && Boolean(p.blocked_by_admin)
                      return (
                        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'nowrap', whiteSpace: 'nowrap' }}>
                          <Button
                            size="sm"
                            kind="primary"
                            disabled={blockedUser || !p.enabled}
                            onClick={() => navigate(`/plugins/${encodeURIComponent(id)}`)}
                          >
                            {t('liveStd.k0506')}
                          </Button>
                          <Button
                            size="sm"
                            busy={busyOf(id, p.enabled ? 'disable' : 'enable')}
                            disabled={blockedUser || (act.busy && !busyOf(id, p.enabled ? 'disable' : 'enable'))}
                            onClick={() => runAct(id, p.enabled ? 'disable' : 'enable')}
                          >
                            {p.enabled ? t('plugin.btn.disable') : t('plugin.btn.enable')}
                          </Button>
                          {props.isAdmin ? (
                            <button
                              type="button"
                              data-plugin-action-menu="true"
                              aria-haspopup="menu"
                              aria-expanded={rowMenu?.plugin.plugin_id === id}
                              className="btn ui-button btn-default btn-sm"
                              onClick={(e) => openRowMenu(p, e.currentTarget)}
                              title={t('liveStd.k0505')}
                            >
                              {t('liveStd.k0504')}
                            </button>
                          ) : (
                            <Button
                              size="sm"
                              kind="danger"
                              disabled={act.busy}
                              onClick={() => {
                                act.clear()
                                setUninstallId(id)
                              }}
                            >
                              {t('liveStd.k0503')}
                            </Button>
                          )}
                        </div>
                      )
                    },
                  },
                ]}
              />
            </div>
          )}

          {rowMenu && createPortal(
            <div
              data-plugin-action-menu="true"
              role="menu"
              style={{
                position: 'fixed',
                top: rowMenu.top,
                left: rowMenu.left,
                transform: rowMenu.openUp ? 'translateY(-100%)' : undefined,
                width: 156,
                zIndex: 'var(--z-popover)',
                background: 'var(--bg2)',
                border: '1px solid var(--line-strong, var(--line))',
                borderRadius: 8,
                boxShadow: '0 10px 28px rgba(0, 0, 0, 0.28)',
                padding: 4,
                display: 'flex',
                flexDirection: 'column',
                gap: 2,
              }}
            >
              <button
                type="button"
                role="menuitem"
                className="btn btn-ghost btn-sm"
                style={{ width: '100%', justifyContent: 'flex-start', padding: '6px 10px', fontSize: 12 }}
                disabled={act.busy && !busyOf(rowMenu.plugin.plugin_id, 'policy')}
                onClick={() => {
                  const target = rowMenu.plugin
                  setRowMenu(null)
                  runAct(target.plugin_id, 'policy', target.allow_users === false)
                }}
              >
                {rowMenu.plugin.allow_users === false ? t('liveStd.k0502') : t('liveStd.k0442')}
              </button>
              <button
                type="button"
                role="menuitem"
                className="btn btn-ghost btn-sm"
                style={{ width: '100%', justifyContent: 'flex-start', padding: '6px 10px', fontSize: 12 }}
                disabled={act.busy && !busyOf(rowMenu.plugin.plugin_id, 'reload')}
                onClick={() => {
                  const id = rowMenu.plugin.plugin_id
                  setRowMenu(null)
                  runAct(id, 'reload')
                }}
              >
                🔄 {t('plugin.btn.reload')}
              </button>
              <button
                type="button"
                role="menuitem"
                className="btn btn-ghost btn-sm"
                style={{ width: '100%', justifyContent: 'flex-start', padding: '6px 10px', fontSize: 12 }}
                disabled={act.busy && !busyOf(rowMenu.plugin.plugin_id, 'upgrade')}
                onClick={() => {
                  const id = rowMenu.plugin.plugin_id
                  setRowMenu(null)
                  runAct(id, 'upgrade')
                }}
              >
                {t('liveStd.k0501')}
              </button>
              <button
                type="button"
                role="menuitem"
                className="btn btn-ghost btn-sm"
                style={{ width: '100%', justifyContent: 'flex-start', padding: '6px 10px', fontSize: 12 }}
                onClick={() => {
                  const id = rowMenu.plugin.plugin_id
                  setRowMenu(null)
                  setSelected((cur) => (cur === id ? null : id))
                }}
              >
                📋 {selected === rowMenu.plugin.plugin_id ? t('plugin.btn.collapse') : t('plugin.btn.details')}
              </button>
              <div style={{ height: 1, background: 'var(--line)', margin: '3px 6px' }} />
              <button
                type="button"
                role="menuitem"
                className="btn btn-ghost btn-sm"
                style={{ width: '100%', justifyContent: 'flex-start', padding: '6px 10px', fontSize: 12, color: '#ef4444' }}
                disabled={act.busy}
                onClick={() => {
                  const id = rowMenu.plugin.plugin_id
                  setRowMenu(null)
                  act.clear()
                  setUninstallId(id)
                }}
              >
                🗑️ {t('plugin.btn.uninstall')}
              </button>
            </div>,
            document.body,
          )}

          {act.error && (
            <div style={{ marginTop: 8 }}>
              <ErrorBox error={act.error} onClose={act.clear} />
            </div>
          )}
        </Card>
      </div>

      {selectedPlugin && (
        <div style={{ marginTop: 12 }}>
          <PluginDetail
            key={selectedPlugin.plugin_id}
            plugin={selectedPlugin}
            catalog={props.catalog}
            health={healths[selectedPlugin.plugin_id] ?? null}
            onClose={() => setSelected(null)}
          />
        </div>
      )}

      {/* 卸载: 会删本机安装目录, 文案必须把后果说清 */}
      <Confirm
        open={uninstallTarget !== null}
        danger
        title={t('plugin.uninstall.title', { id: uninstallTarget?.plugin_id ?? '' })}
        confirmLabel={t('plugin.uninstall.confirm')}
        busy={act.busy}
        onCancel={() => setUninstallId(null)}
        onConfirm={() => {
          if (!uninstallTarget) return
          const id = uninstallTarget.plugin_id
          void (async () => {
            const r = await act.run({ id, action: 'uninstall' })
            if (r) {
              if (selected === id) setSelected(null)
              setUninstallId(null)
            }
          })()
        }}
        body={
          <>
            {props.isAdmin ? (
              <>
                <p>
                  {t('plugin.uninstall.step_1')}{' '}
                  <Mono>plugins</Mono> {t('plugin.uninstall.step_2')}{' '}
                  <strong>{t('plugin.uninstall.step_3')}</strong>
                </p>
                <p className="muted">
                  {t('plugin.uninstall.market_note_before')}{' '}
                  <Mono>plugins.market_dir</Mono> {t('plugin.uninstall.market_note_after')}
                </p>
              </>
            ) : (
              <p>
                {t('liveStd.k0500')} <strong>{uninstallTarget ? pluginDisplayName(uninstallTarget) : ''}</strong>{t('liveStd.k0499')}
              </p>
            )}
            {(uninstallTarget?.permissions ?? []).length > 0 && (
              <div style={{ marginTop: 6 }}>
                <div className="muted hint">{t('plugin.uninstall.former_perms')}</div>
                <Row gap={4}>
                  {(uninstallTarget?.permissions ?? []).map((n) => (
                    <Badge key={n} tone={permTone(props.catalog, n)}>
                      {n}
                    </Badge>
                  ))}
                </Row>
              </div>
            )}
            {act.error && (
              <div style={{ marginTop: 8 }}>
                <ErrorBox error={act.error} onClose={act.clear} />
              </div>
            )}
          </>
        }
      />
    </>
  )
}

// ------------------------------------------------------------ 单插件详情

function PluginDetail(props: {
  plugin: InstalledPlugin
  catalog?: Catalog
  health: Health | null
  onClose: () => void
}) {
  useLang()
  const p = props.plugin
  const [panelKey, setPanelKey] = useState<string | null>(null)
  const h = props.health
  const perms = p.permissions ?? []
  const dangerous = perms.filter((n) => isDangerous(props.catalog, n))
  const unknown = perms.filter((n) => !findPerm(props.catalog, n))
  const panels = p.ui_panels ?? []
  const displayName = pluginDisplayName(p)
  const displayDescription = pluginDisplayDescription(p)
  const loops = h?.restarts ?? 0

  return (
    <Card
      title={`${displayName} · v${p.version ?? '—'}`}
      subtitle={t('plugin.detail.subtitle', { author: p.author || t('plugin.unknown_author'), id: p.plugin_id })}
      actions={
        <Button size="sm" kind="ghost" onClick={props.onClose}>
          {t('plugin.btn.collapse')}
        </Button>
      }
    >
      <div className="muted" style={{ fontSize: 13 }}>
        {displayDescription || t('plugin.no_desc')}
      </div>

      <Row gap={6}>
        <Badge tone={stateOf(p).tone}>{stateOf(p).text}</Badge>
        <Badge tone="neutral">{pluginStatusText(p.kind ?? 'unknown')}</Badge>
        <Badge tone="neutral">source={pluginStatusText(p.source ?? '—')}</Badge>
        <Badge tone="neutral">
          {t('plugin.detail.subs', { n: p.subscriptions ?? 0 })}
        </Badge>
        <Badge tone={loops > CRASH_LOOP_HINT ? 'bad' : 'neutral'}>
          {t('plugin.detail.restarts', { n: h ? loops : '—' })}
        </Badge>
        {(p.handler_errors ?? 0) > 0 && (
          <Badge tone="warn">
            {t('plugin.detail.handler_errors', { n: p.handler_errors ?? 0 })}
          </Badge>
        )}
        {p.requires?.platform && (
          <Badge tone="warn">
            {t('plugin.detail.requires_platform', { v: p.requires.platform })}
          </Badge>
        )}
      </Row>

      {p.last_error && (
        <div className="errbox" style={{ marginTop: 8 }} role="alert">
          <div className="errbox-hd">
            <strong>{t('pluginUi.common.lastError')}</strong>
            <span className="muted hint">{ago(p.last_error_at ?? null)}</span>
          </div>
          <ul>
            <li>{p.last_error}</li>
          </ul>
        </div>
      )}

      {/* ---------------- 权限 ---------------- */}
      <div style={{ marginTop: 10 }}>
        <div className="muted hint">
          {t('plugin.detail.perms_title', { n: perms.length })}
          {dangerous.length > 0 && (
            <>
              {' · '}
              <span style={{ color: 'var(--bad)' }}>
                {t('plugin.danger_n', { n: dangerous.length })}
              </span>
            </>
          )}
        </div>
        <Row gap={4}>
          {perms.length === 0 ? (
            <span className="muted hint">{t('plugin.detail.no_perms')}</span>
          ) : (
            perms.map((n) => (
              <span key={n} title={findPerm(props.catalog, n)?.desc ?? t('plugin.detail.not_in_allowlist')}>
                <Badge tone={permTone(props.catalog, n)}>
                  {isDangerous(props.catalog, n) ? '⚠ ' : ''}
                  {n}
                </Badge>
              </span>
            ))
          )}
        </Row>
        {unknown.length > 0 && (
          <div className="muted hint" style={{ marginTop: 4, color: 'var(--warn)' }}>
            {t('plugin.detail.unknown_perms', { n: unknown.length, names: unknown.join(', ') })}
          </div>
        )}
        <div className="muted hint" style={{ marginTop: 4 }}>
          {t('plugin.detail.danger_note_1')}
          {t('plugin.detail.danger_note_2')}
        </div>
      </div>

      {/* ---------------- 事件订阅 ---------------- */}
      <div style={{ marginTop: 10 }}>
        <div className="muted hint">
          {t('plugin.detail.events_title', { n: (p.event_subscriptions ?? []).length })}
        </div>
        <Row gap={4}>
          {(p.event_subscriptions ?? []).length === 0 ? (
            <span className="muted hint">{t('plugin.none')}</span>
          ) : (
            (p.event_subscriptions ?? []).map((e) => <Mono key={e}>{e}</Mono>)
          )}
        </Row>
      </div>

      {/* ---------------- 健康 ---------------- */}
      <div style={{ marginTop: 10 }}>
        <div className="muted hint">{t('plugin.detail.health_title')}</div>
        {!h ? (
          <div className="state muted">{t('plugin.detail.health_unavailable')}</div>
        ) : h.ok === false ? (
          <div className="muted" style={{ color: 'var(--bad)' }}>
            {h.error ?? t('plugin.detail.health_ok_false')}
          </div>
        ) : (
          <>
            <Row gap={6}>
              <Badge tone={h.healthy ? 'ok' : 'bad'}>{pluginStatusText(h.healthy ? 'healthy' : 'not healthy')}</Badge>
              <Badge tone="neutral">task={pluginStatusText(h.task_state ?? '—')}</Badge>
              <Badge tone={(h.handler_errors ?? 0) > 0 ? 'warn' : 'neutral'}>
                {t('plugin.detail.handler_errors', { n: h.handler_errors ?? 0 })}
              </Badge>
              <Badge tone={h.has_run_hook ? 'info' : 'neutral'}>
                {h.has_run_hook ? t('plugin.detail.has_run') : t('plugin.detail.no_run')}
              </Badge>
              {typeof h.uptime_s === 'number' && (
                <span className="muted hint">
                  {t('plugin.detail.uptime', { n: Math.round(h.uptime_s) })}
                </span>
              )}
              <span className="muted hint">
                {t('plugin.detail.runtime_ctx', {
                  trust: String(h.full_trust ?? false),
                  denied: h.context?.denied ?? 0,
                })}
              </span>
            </Row>
            {(h.validation?.errors?.length || h.validation?.warnings?.length) ? (
              <ul className="muted" style={{ margin: '6px 0 0', paddingLeft: 18 }}>
                {(h.validation?.errors ?? []).map((e, i) => (
                  <li key={`e${i}`} style={{ color: 'var(--bad)' }}>{e}</li>
                ))}
                {(h.validation?.warnings ?? []).map((e, i) => (
                  <li key={`w${i}`} style={{ color: 'var(--warn)' }}>{e}</li>
                ))}
              </ul>
            ) : null}
            {(h.subscriptions ?? []).length > 0 && (
              <div className="muted hint" style={{ marginTop: 4 }}>
                {t('plugin.detail.runtime_subs', { n: (h.subscriptions ?? []).length })}
                {(h.subscriptions ?? []).slice(0, 5).map((s) => (
                  <span key={s.event + (s.handler ?? '')}>
                    {' · '}
                    <Mono>{s.event}</Mono>→{s.handler ?? '?'}{' '}
                    {t('plugin.detail.sub_stat', {
                      delivered: s.delivered ?? 0,
                      errors: s.errors ?? 0,
                    })}
                  </span>
                ))}
              </div>
            )}
            {h.unhandled_events && Object.keys(h.unhandled_events).length > 0 && (
              <div className="muted hint" style={{ marginTop: 4 }}>
                {t('plugin.detail.unhandled', {
                  list: Object.entries(h.unhandled_events)
                    .map(([k, v]) => `${k}×${v}`)
                    .join(', '),
                })}
              </div>
            )}
          </>
        )}
      </div>

      {/* ---------------- UI 面板 ---------------- */}
      <div style={{ marginTop: 12, borderTop: '1px solid var(--line)', paddingTop: 8 }}>
        <div className="muted hint">
          {t('plugin.detail.panels_title', { n: panels.length })}
        </div>
        {panels.length === 0 ? (
          <div className="muted hint">{t('plugin.detail.no_panels')}</div>
        ) : (
          <>
            <Row gap={5}>
              {panels.map((k) => (
                <Button
                  key={k}
                  size="sm"
                  kind={panelKey === k ? 'primary' : 'default'}
                  onClick={() => setPanelKey((cur) => (cur === k ? null : k))}
                >
                  {pluginPanelTitle(p.plugin_id, k)}
                </Button>
              ))}
            </Row>
            {panelKey && <PanelViewer pluginId={p.plugin_id} panelKey={panelKey} />}
          </>
        )}
      </div>
    </Card>
  )
}

// ------------------------------------------------------------ 面板渲染

export function PanelViewer(props: { pluginId: string; panelKey: string }) {
  useLang()
  const [intervalMs, setIntervalMs] = useState(30000)
  const q = useQuery<PanelsResp>(
    () => api.get<PanelsResp>(`/api/plugins/${encodeURIComponent(props.pluginId)}/ui`),
    [props.pluginId, props.panelKey],
    // 面板数据由插件自己取; 取该面板所有组件声明的最小刷新间隔,
    // 没有声明时才退回 30s 兜底。
    { intervalMs },
  )
  useEffect(() => {
    const panel = (q.data?.panels ?? []).find((x) => x.panel_key === props.panelKey)
    const declared = (panel?.components ?? [])
      .map((c) => Number(c.refresh_interval_s ?? 0))
      .filter((n) => Number.isFinite(n) && n > 0)
    setIntervalMs(declared.length
      ? Math.max(5, Math.min(...declared)) * 1000
      : 30000)
  }, [q.data, props.panelKey])

  return (
    <div style={{ marginTop: 4 }}>
      <Async loading={q.loading} error={q.error} data={q.data} onRetry={q.reload}>
        {(d) => {
          if (d.ok === false) {
            return (
              <ErrorBox
                error={
                  new ApiError(
                    200,
                    d.error ?? t('plugin.ui.assemble_failed'),
                    [d.error ?? t('plugin.ui.no_reason')],
                    'validation',
                    d,
                  )
                }
              />
            )
          }
          const rawPanel = (d.panels ?? []).find((x) => x.panel_key === props.panelKey)
          const panel = rawPanel ? localizePluginPanel(props.pluginId, rawPanel) : undefined
          if (!panel) {
            return (
              <Empty
                label={t('plugin.ui.no_panel', { key: props.panelKey })}
                hint={t('plugin.ui.no_panel_hint')}
              />
            )
          }
          if (panel.ok === false) {
            return (
              <div className="errbox" role="alert">
                <div className="errbox-hd">
                  <strong>{t('plugin.ui.invalid_decl')}</strong>
                </div>
                <ul>
                  {(panel.errors ?? [panel.error ?? t('plugin.ui.no_reason')])
                    .slice(0, 8)
                    .map((e, i) => (
                    <li key={i}>{String(e)}</li>
                  ))}
                </ul>
              </div>
            )
          }
          const components = panel.components ?? []
          const panelDebugMeta = t('plugin.ui.panel_meta', {
            key: panel.panel_key ?? '',
            n: components.length,
            id: props.pluginId,
          })
          return (
            <div
              className="plugin-themed"
              style={themeStyle(panel.theme)}
            >
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: '6px 12px',
                  marginBottom: 12,
                  paddingBottom: 10,
                  borderBottom: '1px solid var(--line)',
                }}
              >
                <div style={{ minWidth: 0, flex: '1 1 240px' }}>
                  <div
                    style={{ fontSize: 15, fontWeight: 700, color: 'var(--fg)', lineHeight: 1.3 }}
                    title={panelDebugMeta}
                  >
                    {pluginPanelTitle(props.pluginId, panel.panel_key || '', panel.title || panel.panel_key)}
                  </div>
                  {panel.description && (
                    <div className="muted" style={{ fontSize: 12.5, marginTop: 3 }}>
                      {panel.description}
                    </div>
                  )}
                </div>
                <Button
                  size="sm"
                  kind="ghost"
                  busy={q.loading}
                  title={panelDebugMeta}
                  onClick={q.reload}
                >
                  {t('plugin.btn.refresh')}
                </Button>
              </div>
              <div>{renderPanelComponents(components, props.pluginId)}</div>
            </div>
          )
        }}
      </Async>
    </div>
  )
}

function buildCompDebugMeta(c: PanelComponent): string {
  const interval = c.refresh_interval_s ?? 0
  return [
    c.key,
    c.type,
    interval > 0 ? t('plugin.ui.auto_refresh', { n: interval }).replace(/^\s*·\s*/, '') : t('plugin.ui.manual_only').replace(/^\s*·\s*/, ''),
    c.data_source ? `data_source=${c.data_source}` : '',
  ]
    .filter(Boolean)
    .join(' · ')
}

/** 自动将连续的 card 型数值 KPI 组件合并为响应式横向多列网格，其余组件保持独立区块 */
function renderPanelComponents(components: PanelComponent[], pluginId: string) {
  const nodes: React.ReactNode[] = []
  let i = 0
  while (i < components.length) {
    if (components[i].type === 'card') {
      const cardRun: PanelComponent[] = []
      while (i < components.length && components[i].type === 'card') {
        cardRun.push(components[i])
        i++
      }
      nodes.push(
        <div
          key={`kpi-grid-${cardRun.map((x) => x.key).join('|')}`}
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 220px), 1fr))',
            gap: 14,
            marginBottom: 14,
          }}
        >
          {cardRun.map((c) => (
            <PanelKpiCard key={c.key} c={c} />
          ))}
        </div>,
      )
      continue
    }
    const comp = components[i]
    nodes.push(<PanelComp key={comp.key} c={comp} pluginId={pluginId} />)
    i++
  }
  return nodes
}

function PanelKpiCard(props: { c: PanelComponent }) {
  const c = props.c
  const debugMeta = buildCompDebugMeta(c)
  if (c.error) {
    return (
      <div
        className="errbox"
        role="alert"
        title={debugMeta}
        style={{ margin: 0, height: '100%' }}
      >
        <div className="errbox-hd">
          <strong>{c.title || c.key}</strong>
        </div>
        <ul>
          <li>{c.error}</li>
        </ul>
      </div>
    )
  }
  return (
    <div title={debugMeta} style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      <PanelCard
        data={c.data}
        props={c.props}
        fallbackLabel={c.title || c.key}
        fallbackHint={c.description}
      />
    </div>
  )
}

/** 组件外壳: 标题 + 取数错误 + 具体内容。取数失败只坏一个组件, 不影响同面板其它组件。 */
function PanelComp(props: { c: PanelComponent; pluginId: string }) {
  useLang()
  const c = props.c
  const interval = c.refresh_interval_s ?? 0
  const debugMeta = buildCompDebugMeta(c)
  return (
    <div
      style={{
        marginBottom: 14,
        padding: '12px 14px',
        borderRadius: 'var(--radius)',
        border: '1px solid var(--line)',
        background: 'var(--bg2)',
      }}
    >
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '4px 10px',
          marginBottom: c.description ? 3 : 8,
        }}
      >
        <strong
          style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--fg)' }}
          title={debugMeta}
        >
          {c.title || c.key}
        </strong>
        {interval > 0 && (
          <span className="muted hint" style={{ fontSize: 11 }} title={debugMeta}>
            {t('liveStd.k0498')} {interval}{t('liveStd.k0497')}
          </span>
        )}
      </div>
      {c.description && (
        <div className="muted hint" style={{ fontSize: 12, marginBottom: 8 }}>
          {c.description}
        </div>
      )}
      {c.error ? (
        <div className="errbox" role="alert">
          <div className="errbox-hd">
            <strong>{t('plugin.ui.fetch_failed')}</strong>
          </div>
          <ul>
            <li>{c.error}</li>
            <li className="muted">{t('plugin.ui.fetch_failed_hint')}</li>
          </ul>
        </div>
      ) : (
        <div>
          {c.type === 'tabs' ? (
            renderPanelComponents(c.items ?? [], props.pluginId)
          ) : (
            <PanelBody c={c} pluginId={props.pluginId} />
          )}
        </div>
      )}
    </div>
  )
}

function PanelBody(props: { c: PanelComponent; pluginId: string }) {
  useLang()
  const c = props.c
  switch (c.type) {
    case 'table':
      return <PanelTable data={c.data} />
    case 'chart':
      return <MiniChart data={c.data} chartType={c.chart_type} />
    case 'card':
      return <PanelCard data={c.data} props={c.props} />
    case 'markdown': {
      const md = (c.data ?? {}) as { markdown?: unknown }
      const text = typeof md.markdown === 'string' ? md.markdown : ''
      return text ? (
        <Markdown text={text} />
      ) : (
        <div className="state muted">{t('plugin.ui.empty_text')}</div>
      )
    }
    case 'log':
      return <PanelLog data={c.data} />
    case 'form':
      return <PanelForm pluginId={props.pluginId} data={c.data} />
    default:
      return (
        <div className="muted hint">
          {t('plugin.ui.unsupported', { type: c.type })}
        </div>
      )
  }
}

interface PanelTableData {
  columns?: { key: string; label?: string; type?: string }[]
  rows?: Record<string, unknown>[]
  total?: number
}

function cellText(v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

function PanelTable(props: { data: unknown }) {
  useLang()
  const d = (props.data ?? {}) as PanelTableData
  const cols = d.columns ?? []
  const rows = d.rows ?? []
  if (!rows.length) return <Empty label={t('plugin.ui.no_rows')} />
  return (
    <>
      <Table<Record<string, unknown>>
        rows={rows}
        rowKey={(_r, i) => String(i)}
        empty={<Empty label={t('plugin.ui.no_rows')} />}
        columns={cols.map((col) => ({
          key: col.key,
          label: col.label ?? col.key,
          render: (r: Record<string, unknown>) => (
            <span title={cellText(r[col.key])}>{cellText(r[col.key])}</span>
          ),
        }))}
      />
      <div className="muted hint">
        {t('plugin.ui.rows_total', { n: d.total ?? rows.length })}
        {cols.length === 0 ? t('plugin.ui.no_cols') : ''}
      </div>
    </>
  )
}

interface ChartData {
  labels?: unknown[]
  series?: { name?: string; data?: unknown[] }[]
}

/**
 * 不引入图表库 (不允许加依赖), 只画最必要的东西:
 * line/bar 用一段 SVG 折线/柱, pie 用百分比条。够看清趋势即可。
 */
function MiniChart(props: { data: unknown; chartType?: string | null }) {
  useLang()
  const d = (props.data ?? {}) as ChartData
  const labels = (d.labels ?? []).map((x) => String(x ?? ''))
  const series = d.series ?? []
  const nums = (series[0]?.data ?? []).map((v) => {
    const n = typeof v === 'number' ? v : Number(v)
    return Number.isFinite(n) ? n : 0
  })
  if (!nums.length) return <Empty label={t('plugin.ui.no_chart_data')} />
  const max = Math.max(...nums, 1)
  const kind = props.chartType ?? 'line'

  if (kind === 'pie') {
    const total = nums.reduce((a, b) => a + Math.abs(b), 0) || 1
    return (
      <div>
        {nums.map((v, i) => (
          <div key={i} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
            <span className="muted" style={{ width: 110, overflow: 'hidden', textOverflow: 'ellipsis' }}>
              {labels[i] ?? i}
            </span>
            <span style={{ flex: 1, background: 'var(--bg3)', height: 8, borderRadius: 4 }}>
              <span
                style={{
                  display: 'block',
                  width: `${(Math.abs(v) / total) * 100}%`,
                  background: 'var(--accent)',
                  height: 8,
                  borderRadius: 4,
                }}
              />
            </span>
            <span className="num" style={{ width: 90, textAlign: 'right' }}>
              {v} ({((Math.abs(v) / total) * 100).toFixed(1)}%)
            </span>
          </div>
        ))}
      </div>
    )
  }

  const W = 560
  const H = 120
  const step = nums.length > 1 ? W / (nums.length - 1) : W
  const y = (v: number) => H - (v / max) * (H - 10) - 5

  return (
    <div>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" height={H} preserveAspectRatio="none" role="img">
        {kind === 'bar' ? (
          nums.map((v, i) => {
            const bw = (W / nums.length) * 0.6
            const x = (W / nums.length) * i + (W / nums.length - bw) / 2
            return (
              <rect
                key={i}
                x={x}
                y={y(v)}
                width={bw}
                height={Math.max(1, H - y(v) - 5)}
                fill="var(--accent)"
                opacity={0.75}
              />
            )
          })
        ) : (
          <polyline
            points={nums.map((v, i) => `${i * step},${y(v)}`).join(' ')}
            fill="none"
            stroke="var(--accent)"
            strokeWidth={1.6}
            vectorEffect="non-scaling-stroke"
          />
        )}
      </svg>
      <div className="muted hint" style={{ display: 'flex', justifyContent: 'space-between' }}>
        <span>{labels[0] ?? ''}</span>
        <span>
          {t('pluginUi.common.chartMaximum', { name: series[0]?.name ?? t('pluginUi.common.chartValue'), max })}
          {series.length > 1
            ? t('plugin.ui.first_series_only', { n: series.length })
            : ''}
        </span>
        <span>{labels[labels.length - 1] ?? ''}</span>
      </div>
    </div>
  )
}

interface CardData {
  value?: unknown
  label?: string
  unit?: string
  hint?: string
  delta?: number | null
}

function PanelCard(props: {
  data: unknown
  props?: Record<string, unknown>
  fallbackLabel?: string
  fallbackHint?: string
}) {
  useLang()
  const d = (props.data ?? {}) as CardData
  const fmt = typeof props.props?.format === 'string' ? props.props.format : ''
  let shown: string
  if (typeof d.value === 'number') {
    shown =
      fmt === 'percent'
        ? `${(d.value * 100).toFixed(1)}%`
        : fmt === 'int'
          ? String(Math.round(d.value))
          : fmt === 'float'
            ? d.value.toFixed(2)
            : String(d.value)
  } else {
    shown = cellText(d.value)
  }
  return (
    <StatTile
      label={d.label || (typeof props.props?.label === 'string' ? props.props.label : props.fallbackLabel || t('liveStd.k0496'))}
      value={
        <span>
          {shown}
          {d.unit ? ` ${d.unit}` : typeof props.props?.unit === 'string' ? ` ${props.props.unit}` : ''}
        </span>
      }
      delta={typeof d.delta === 'number' ? d.delta : null}
      hint={d.hint || props.fallbackHint || undefined}
    />
  )
}

interface LogData {
  lines?: { ts?: unknown; level?: string; message?: string }[]
}

const LEVEL_TONE: Record<string, Tone> = { debug: 'neutral', info: 'info', warn: 'warn', error: 'bad' }

function PanelLog(props: { data: unknown }) {
  useLang()
  const d = (props.data ?? {}) as LogData
  const lines = d.lines ?? []
  if (!lines.length) return <Empty label={t('plugin.ui.no_log_lines')} />
  return (
    <div className="tablewrap" style={{ maxHeight: 260, overflow: 'auto' }}>
      <table className="tbl">
        <tbody>
          {lines.map((l, i) => (
            <tr key={i}>
              <td className="muted" style={{ width: 92, fontSize: 12 }}>{ago(l.ts ?? null)}</td>
              <td style={{ width: 60 }}>
                <Badge tone={LEVEL_TONE[l.level ?? 'info'] ?? 'neutral'}>{l.level ?? 'info'}</Badge>
              </td>
              <td style={{ fontSize: 12 }}>{l.message ?? ''}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ------------------------------------------------------------ 表单组件

interface FormField {
  key: string
  label?: string
  type?: string
  options?: unknown
  default?: unknown
}

interface FormData {
  fields?: FormField[]
  values?: Record<string, unknown>
  save_key?: string | null
  submit_label?: string
}

function normalizeOptions(v: unknown): { value: string; label: string }[] {
  if (!Array.isArray(v)) return []
  return v.map((o) => {
    if (o && typeof o === 'object') {
      const r = o as { value?: unknown; label?: unknown }
      const val = String(r.value ?? r.label ?? '')
      return { value: val, label: String(r.label ?? val) }
    }
    return { value: String(o), label: String(o) }
  })
}

function initValues(fields: FormField[], values: Record<string, unknown> | undefined): Record<string, string> {
  const out: Record<string, string> = {}
  for (const f of fields) {
    const v = values?.[f.key] ?? f.default
    out[f.key] = v === null || v === undefined ? '' : String(v)
  }
  return out
}

/** 按声明的字段类型把字符串输入还原成后端期望的类型。 */
function parseValues(fields: FormField[], raw: Record<string, string>): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const f of fields) {
    const v = raw[f.key] ?? ''
    if (f.type === 'number') {
      const n = Number(v)
      out[f.key] = v.trim() !== '' && Number.isFinite(n) ? n : v
    } else if (f.type === 'bool') {
      out[f.key] = v === 'true'
    } else {
      out[f.key] = v
    }
  }
  return out
}

function PanelForm(props: { pluginId: string; data: unknown }) {
  useLang()
  const d = (props.data ?? {}) as FormData
  const fields = d.fields ?? []
  const [values, setValues] = useState<Record<string, string>>(() => initValues(fields, d.values))

  // 用户点保存 = 宿主代写 plugin_config.<plugin_id>, 不走插件自己的 settings:write 权限。
  const save = useAction(async () => {
    const r = await api.post<{ ok?: boolean; path?: string }>(
      `/api/plugins/${encodeURIComponent(props.pluginId)}/config`,
      { values: parseValues(fields, values), save_key: d.save_key ?? null },
    )
    if (r && r.ok === false) {
      throw new ApiError(
        200,
        t('plugin.ui.save_rejected'),
        [t('plugin.ui.ok_false')],
        'validation',
        r,
      )
    }
    return r
  })

  const set = (k: string, v: string) => setValues((cur) => ({ ...cur, [k]: v }))

  const saveDebugMeta = `${t('plugin.ui.save_to')} plugin_config.${props.pluginId}${d.save_key ? ` · save_key=${d.save_key}` : ''}`

  return (
    <>
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 240px), 1fr))',
          gap: 12,
          marginBottom: 12,
        }}
      >
        {fields.map((f) => (
          <div
            key={f.key}
            style={f.type === 'textarea' ? { gridColumn: '1 / -1', minWidth: 0 } : { minWidth: 0 }}
          >
            <div
              style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--fg)', marginBottom: 5 }}
              title={`${f.key}${f.type ? ` · ${f.type}` : ''}`}
            >
              {f.label || f.key}
            </div>
            {f.type === 'select' ? (
              <Select
                value={values[f.key] ?? ''}
                options={normalizeOptions(f.options)}
                onChange={(v) => set(f.key, v)}
              />
            ) : f.type === 'bool' ? (
              <Select
                value={values[f.key] === 'true' ? 'true' : 'false'}
                options={[
                  { value: 'true', label: t('plugin.ui.yes') },
                  { value: 'false', label: t('plugin.ui.no') },
                ]}
                onChange={(v) => set(f.key, v)}
              />
            ) : f.type === 'textarea' ? (
              <Textarea value={values[f.key] ?? ''} onChange={(v) => set(f.key, v)} rows={3} />
            ) : (
              <Input
                value={values[f.key] ?? ''}
                onChange={(v) => set(f.key, v)}
                type={f.type === 'number' ? 'number' : f.type === 'password' ? 'password' : 'text'}
              />
            )}
          </div>
        ))}
      </div>
      <Row gap={8}>
        <Button
          size="sm"
          kind="primary"
          busy={save.busy}
          title={saveDebugMeta}
          onClick={() => void save.run()}
        >
          {d.submit_label || t('plugin.btn.save')}
        </Button>
        {save.result && !save.error && (
          <span
            className="muted hint"
            style={{ color: 'var(--ok)', fontSize: 12 }}
            title={save.result.path ?? saveDebugMeta}
          >
            {t('liveStd.k0495')}
          </span>
        )}
      </Row>
      {save.error && (
        <div style={{ marginTop: 8 }}>
          <ErrorBox error={save.error} onClose={save.clear} />
        </div>
      )}
    </>
  )
}

// ================================================================= 市场

type MarketInstallStepId = 'select' | 'static_check' | 'ai_review' | 'install'
const MARKET_INSTALL_FLOW_KEY = 'plugins.market_install'

function MarketTab(props: {
  isAdmin: boolean
  catalog?: Catalog
  installed: InstalledPlugin[]
  platformFilter: string
  onInstalled: () => void
}) {
  useLang()
  const navigate = useNavigate()
  const { platforms } = usePlatform()
  const [flowMode, setFlowMode] = useStepFlowMode(MARKET_INSTALL_FLOW_KEY, 'sequential')
  const [wizardStep, setWizardStep] = useState<MarketInstallStepId>('select')
  const [wizardExpanded, setWizardExpanded] = useState(false)
  const inspectRef = useRef<HTMLDivElement | null>(null)
  const [q, setQ] = useState('')
  const [query, setQuery] = useState('')
  const [activeId, setActiveId] = useState<string | null>(null)
  const [checks, setChecks] = useState<Record<string, StaticCheck>>({})
  const [reviews, setReviews] = useState<Record<string, AiReviewResp>>({})
  const [aiErrors, setAiErrors] = useState<Record<string, string>>({})
  const [checkBusy, setCheckBusy] = useState<string | null>(null)
  const [aiBusy, setAiBusy] = useState<string | null>(null)
  const [installTarget, setInstallTarget] = useState<MarketEntry | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<MarketEntry | null>(null)
  const [cardBusyKey, setCardBusyKey] = useState<string | null>(null)
  const [openManageId, setOpenManageId] = useState<string | null>(null)

  const listQ = useQuery<{ entries?: MarketEntry[] }>(
    () =>
      api.get<{ entries?: MarketEntry[] }>('/api/plugins/market', {
        q: query,
        limit: 200,
        platform: props.platformFilter === 'all' ? undefined : props.platformFilter,
        strict_platform: props.platformFilter === 'global' ? 1 : undefined,
      }),
    [query, props.platformFilter],
  )
  // 仅管理员查询 plugins.require_ai_review 策略，用来判断第 3 步 AI 研判是必选还是可选
  const pluginSettingsQ = useQuery<{ values?: Record<string, unknown> }>(
    () => api.get<{ values?: Record<string, unknown> }>('/api/settings', { category: 'plugins' }),
    [props.isAdmin],
    { enabled: props.isAdmin },
  )
  const policyRequireAiReview = Boolean(
    pluginSettingsQ.data?.values?.require_ai_review ??
      pluginSettingsQ.data?.values?.['plugins.require_ai_review'] ??
      false,
  )
  const entries = listQ.data?.entries ?? []
  const installedById = useMemo(() => {
    const m = new Map<string, InstalledPlugin>()
    for (const p of props.installed) {
      if (p.plugin_id) {
        m.set(p.plugin_id, p)
        m.set(p.plugin_id.replace(/\./g, '-'), p)
        m.set(p.plugin_id.replace(/-/g, '.'), p)
      }
    }
    return m
  }, [props.installed])

  const canonicalIdOf = (e: MarketEntry): string =>
    pluginMetadataId(e) || e.plugin_id

  const installedRecordOf = (e: MarketEntry): InstalledPlugin | undefined => {
    const cid = canonicalIdOf(e)
    return installedById.get(cid) || installedById.get(e.plugin_id) || installedById.get(e.plugin_id.replace(/-/g, '.'))
  }

  const isInstalled = (e: MarketEntry): boolean => {
    if (typeof e.installed === 'boolean') return e.installed
    return Boolean(installedRecordOf(e))
  }

  const isEnabledEntry = (e: MarketEntry): boolean => {
    if (typeof e.enabled === 'boolean') return e.enabled
    return Boolean(installedRecordOf(e)?.enabled)
  }

  const needAiReviewFor = (entry: MarketEntry | null): boolean => {
    if (!props.isAdmin || !entry) return false
    const isImported = entry.tier === 'imported' || entry.source === 'imported'
    if (isImported) return false
    const rev = reviews[entry.plugin_id]
    if (rev && rev.advisory === false) return true
    return policyRequireAiReview
  }

  const buildWizardSteps = (entry: MarketEntry | null): WizardStepDef<MarketInstallStepId>[] => {
    const sid = entry?.plugin_id ?? null
    const chk = sid ? checks[sid] : undefined
    const rev = sid ? reviews[sid] : undefined
    const verdict = aiVerdict(rev?.review)
    const needAi = needAiReviewFor(entry)
    const perms = entry?.permissions ?? []
    const dangerCount = perms.filter((n) => isDangerous(props.catalog, n)).length
    const installed = entry ? isInstalled(entry) : false
    const enabled = entry ? isEnabledEntry(entry) : false

    const s1Done = Boolean(entry && entry.valid !== false)
    const s2Done = Boolean(sid && chk?.ok)
    const s3Done = Boolean(sid && rev?.ok)
    const s4Done = Boolean(entry && installed && enabled)

    return [
      {
        id: 'select',
        title: t('liveStd.k0494'),
        desc: s1Done
          ? `${entry ? pluginDisplayName(entry) : sid} · v${entry?.version ?? '—'}${dangerCount > 0 ? t('liveStd.k0493', { v0: dangerCount }) : ''}`
          : t('liveStd.k0492'),
        done: s1Done,
        unlocked: true,
        badge: s1Done ? (dangerCount > 0 ? t('liveStd.k0491', { v0: dangerCount }) : t('liveStd.k0490')) : t('liveStd.k0236'),
      },
      {
        id: 'static_check',
        title: t('liveStd.k0489'),
        desc: s2Done
          ? t('liveStd.k0488', { v0: shortSha(chk?.sha256 || entry?.sha256) })
          : t('liveStd.k0487'),
        done: s2Done,
        unlocked: s1Done,
        lockReason: t('liveStd.k0486'),
        badge: chk ? (chk.ok ? t('liveStd.k0485') : t('liveStd.k0484')) : t('liveStd.k0483'),
      },
      {
        id: 'ai_review',
        title: t('liveStd.k0482'),
        optional: !needAi,
        desc: s3Done
          ? verdict?.text || t('liveStd.k0481')
          : needAi
            ? t('liveStd.k0480')
            : t('liveStd.k0479'),
        done: s3Done,
        unlocked: s1Done && s2Done,
        lockReason: !s1Done
          ? t('liveStd.k0472')
          : t('liveStd.k0471'),
        badge: verdict ? verdict.text.split(' ')[0] : needAi ? t('liveStd.k0478') : t('liveStd.k0477'),
      },
      {
        id: 'install',
        title: t('liveStd.k0476'),
        desc: s4Done
          ? t('liveStd.k0475')
          : installed
            ? t('liveStd.k0474')
            : t('liveStd.k0473'),
        done: s4Done,
        unlocked: s1Done && s2Done && (!needAi || s3Done),
        lockReason: !s1Done
          ? t('liveStd.k0472')
          : !s2Done
            ? t('liveStd.k0471')
            : t('liveStd.k0470'),
        badge: s4Done ? t('liveStd.k0469') : installed ? t('liveStd.k0468') : t('liveStd.k0467'),
      },
    ]
  }

  const lifecycleA = useAction(
    async (arg: { cid: string; kind: 'enable' | 'disable' | 'uninstall' | 'policy'; allowUsers?: boolean }) => {
      setCardBusyKey(`${arg.cid}:${arg.kind}`)
      try {
        let r: WriteResult
        if (arg.kind === 'policy') {
          r = await api.post<WriteResult>(`/api/plugins/${encodeURIComponent(arg.cid)}/admin/policy`, {
            allow_users: Boolean(arg.allowUsers),
          })
        } else {
          r = await api.post<WriteResult>(
            `/api/plugins/${encodeURIComponent(arg.cid)}/${arg.kind}`,
            undefined,
            arg.kind === 'uninstall' ? { remove_files: true } : undefined,
          )
        }
        const bad = writeProblem(r)
        if (bad) throw new ApiError(200, bad, [bad], 'validation', r)
        setDeleteTarget(null)
        props.onInstalled()
        listQ.reload()
        return r
      } finally {
        setCardBusyKey(null)
      }
    },
  )

  const checkA = useAction(async (id: string) => {
    if (props.isAdmin) {
      return api.post<StaticCheck>(`/api/plugins/market/${encodeURIComponent(id)}/check`)
    }
    const detail = await api.get<{ entry?: MarketEntry; check?: StaticCheck }>(
      `/api/plugins/market/${encodeURIComponent(id)}`,
    )
    return detail.check ?? { ok: true, plugin_id: id }
  })
  const aiA = useAction(async (id: string) => {
    try {
      const r = await api.post<AiReviewResp>(
        `/api/plugins/market/${encodeURIComponent(id)}/ai_review`,
        undefined,
        undefined,
        120000,
      )
      setReviews((cur) => ({ ...cur, [id]: r }))
      setAiErrors((cur) => {
        const next = { ...cur }
        delete next[id]
        return next
      })
      return r
    } catch (e) {
      // 409 = 研判请求本身失败 (LLM 不可用 / plugins.ai_review 关闭), 属于
      // "可选能力缺失": 只影响本页研判面板展示。安装的强制与否由后端
      // install_from_market 的 require_ai_review 闸把守 (无结论/reject/sha 变更
      // 一律 400 + errors), 前端不重复该闸。
      const msg =
        e instanceof ApiError
          ? [e.message, ...e.errors].filter(Boolean).join(' / ')
          : String(e)
      setAiErrors((cur) => ({ ...cur, [id]: msg }))
      return undefined
    }
  })
  const installA = useAction(async (entry: MarketEntry) => {
    // 只有用户点过 Confirm 才会走到这里: confirm=true 是后端第一道硬闸门,
    // expect_sha256 是第二道 (确认期间条目被替换 -> 安装失败)。
    const r = await api.post<WriteResult>('/api/plugins/market/install', {
      plugin_id: entry.plugin_id,
      confirm: true,
      expect_sha256: entry.sha256 ?? '',
    })
    const bad = writeProblem(r)
    if (bad) throw new ApiError(200, t('plugin.market.install_failed', { err: bad }), [bad], 'validation', r)
    setInstallTarget(null)
    props.onInstalled()
    listQ.reload()
    return r
  })

  const scrollToInspect = () => {
    window.setTimeout(() => {
      inspectRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    }, 30)
  }

  const openWizardFor = (entry: MarketEntry, targetStep: MarketInstallStepId = 'select') => {
    setWizardExpanded(true)
    setActiveId(entry.plugin_id)
    setWizardStep(targetStep)
    scrollToInspect()
  }

  const runCheck = async (id: string) => {
    setWizardExpanded(true)
    setActiveId(id)
    setWizardStep('static_check')
    scrollToInspect()
    setCheckBusy(id)
    const r = await checkA.run(id)
    setCheckBusy(null)
    if (r) setChecks((cur) => ({ ...cur, [id]: r }))
  }
  const runAi = async (id: string) => {
    setWizardExpanded(true)
    setActiveId(id)
    setWizardStep('ai_review')
    scrollToInspect()
    setAiBusy(id)
    await aiA.run(id)
    setAiBusy(null)
  }

  const activeEntry = entries.find((e) => e.plugin_id === activeId) ?? null
  const activeWizardSteps = buildWizardSteps(activeEntry)
  const dangerousEntries = entries.filter((e) =>
    (e.permissions ?? []).some((n) => isDangerous(props.catalog, n)),
  ).length

  return (
    <>
      <Card>
        {/* 紧凑单行 KPI 摘要条（替代过高的 4 列大磁贴，节省首屏纵向空间） */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: '6px 16px',
            padding: '7px 12px',
            minHeight: 36,
            borderRadius: 8,
            background: 'var(--bg3)',
            border: '1px solid var(--line)',
            fontSize: 12.5,
            marginBottom: 8,
          }}
        >
          <span className="hstack" style={{ gap: 6 }}>
            <span className="muted">{t('plugin.market.stat_entries')}</span>
            <strong style={{ fontSize: 14, color: 'var(--fg)', fontVariantNumeric: 'tabular-nums' }}>
              {entries.length}
            </strong>
          </span>
          <span style={{ color: 'var(--line)' }} aria-hidden>|</span>
          <span className="hstack" style={{ gap: 6 }}>
            <span className="muted">{t('plugin.market.stat_valid')}</span>
            <strong style={{ fontSize: 14, color: 'var(--ok)', fontVariantNumeric: 'tabular-nums' }}>
              {entries.filter((e) => e.valid).length}
            </strong>
          </span>
          <span style={{ color: 'var(--line)' }} aria-hidden>|</span>
          <span className="hstack" style={{ gap: 6 }}>
            <span className="muted">{t('plugin.market.stat_installed')}</span>
            <strong style={{ fontSize: 14, color: 'var(--accent)', fontVariantNumeric: 'tabular-nums' }}>
              {entries.filter((e) => isInstalled(e)).length}
            </strong>
          </span>
          <span style={{ color: 'var(--line)' }} aria-hidden>|</span>
          <span className="hstack" style={{ gap: 6 }} title={t('plugin.market.danger_filter_hint')}>
            <span className="muted">{t('plugin.market.danger_filter')}</span>
            <strong
              style={{
                fontSize: 14,
                color: dangerousEntries > 0 ? 'var(--bad)' : 'var(--fg)',
                fontVariantNumeric: 'tabular-nums',
              }}
            >
              {dangerousEntries}
            </strong>
          </span>
        </div>

        {/* 搜索 + 刷新同一行: 条目多时不必滚动回顶 */}
        <div className="hstack">
          <div style={{ flex: '1 1 240px', minWidth: 0 }}>
            <Input
              value={q}
              onChange={(v) => {
                setQ(v)
                setQuery(v.trim())
              }}
              placeholder={t('plugin.market.ph_search')}
            />
          </div>
          <Button size="sm" busy={listQ.loading} onClick={listQ.reload}>
            {t('plugin.btn.refresh')}
          </Button>
          <span className="muted hint">{t('plugin.market.count', { n: entries.length })}</span>
        </div>

        {/* 未选中具体插件时默认折叠为紧凑单行提示条，一键可展开 4 步向导；选中插件后自动展开并定位 */}
        <div ref={inspectRef} style={{ marginTop: 8, marginBottom: 8 }}>
          {!activeEntry ? (
            !wizardExpanded ? (
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  flexWrap: 'wrap',
                  gap: '6px 12px',
                  padding: '7px 12px',
                  borderRadius: 8,
                  background: 'var(--bg3)',
                  border: '1px solid var(--line)',
                  fontSize: 12,
                  color: 'var(--fg2)',
                }}
              >
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
                  <span>🧭 <strong style={{ color: 'var(--fg)' }}>{t('liveStd.k0466')}</strong></span>
                  <HelpTipPopover
                    size="sm"
                    title={t('liveStd.k0465')}
                    content={t('liveStd.k0464')}
                  />
                </span>
                <Button size="sm" kind="ghost" onClick={() => setWizardExpanded(true)}>
                  {t('liveStd.k0463')}
                </Button>
              </div>
            ) : (
              <Stack gap={6}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                  <span className="muted hint" style={{ fontSize: 12 }}>
                    {t('liveStd.k0462')} <strong>{t('liveStd.k0461')}</strong> {t('liveStd.k0460')}
                  </span>
                  <Button size="sm" kind="ghost" onClick={() => setWizardExpanded(false)}>
                    {t('liveStd.k0459')}
                  </Button>
                </div>
                <StepWizardBar
                  compact
                  title={t('liveStd.k0458')}
                  steps={activeWizardSteps}
                  activeId="select"
                  onChange={() => {
                    if (entries[0]) openWizardFor(entries[0], 'select')
                  }}
                  flowKey={MARKET_INSTALL_FLOW_KEY}
                  mode={flowMode}
                  onModeChange={setFlowMode}
                  allowFreeMode
                />
              </Stack>
            )
          ) : (
            <MarketInspect
              key={activeEntry.plugin_id}
              entry={activeEntry}
              canonicalId={canonicalIdOf(activeEntry)}
              isAdmin={props.isAdmin}
              installed={isInstalled(activeEntry)}
              enabled={isEnabledEntry(activeEntry)}
              blockedByAdmin={!props.isAdmin && Boolean(activeEntry.blocked_by_admin)}
              installBlockReason={installBlock(
                activeEntry,
                checks[activeEntry.plugin_id],
                reviews[activeEntry.plugin_id],
              )}
              needAiReview={needAiReviewFor(activeEntry)}
              steps={activeWizardSteps}
              activeStep={wizardStep}
              onStepChange={setWizardStep}
              flowMode={flowMode}
              onFlowModeChange={setFlowMode}
              platformBadge={formatPlatformBadge(activeEntry.platform, platforms, activeEntry.platforms)}
              catalog={props.catalog}
              check={checks[activeEntry.plugin_id]}
              checkBusy={checkBusy === activeEntry.plugin_id}
              checkDisabled={checkA.busy && checkBusy !== activeEntry.plugin_id}
              checkError={checkA.error}
              onClearCheckError={checkA.clear}
              onRunCheck={() => void runCheck(activeEntry.plugin_id)}
              review={reviews[activeEntry.plugin_id]}
              aiBusy={aiBusy === activeEntry.plugin_id}
              aiDisabled={aiA.busy && aiBusy !== activeEntry.plugin_id}
              aiError={aiErrors[activeEntry.plugin_id]}
              onRunAi={() => void runAi(activeEntry.plugin_id)}
              onRequestInstall={() => {
                installA.clear()
                setInstallTarget(activeEntry)
              }}
              enableBusy={cardBusyKey === `${canonicalIdOf(activeEntry)}:enable`}
              lifecycleBusy={lifecycleA.busy}
              onEnable={() =>
                void lifecycleA.run({ cid: canonicalIdOf(activeEntry), kind: 'enable' })
              }
              onOpenWorkbench={() =>
                navigate(`/plugins/${encodeURIComponent(canonicalIdOf(activeEntry))}`)
              }
              onClose={() => {
                setActiveId(null)
                setWizardExpanded(false)
              }}
            />
          )}
        </div>

        <Async
            loading={listQ.loading}
            error={listQ.error}
            data={listQ.data}
            onRetry={listQ.reload}
            empty={!entries.length}
            emptyLabel={query ? t('plugin.market.empty_search') : t('plugin.market.empty')}
          >
            {() => (
              <div className="scroll" style={{ maxHeight: 560 }}>
                <div className="stack-sm">
                  {entries.map((e) => {
                    const cid = canonicalIdOf(e)
                    const displayName = pluginDisplayName(e)
                    const displayDescription = pluginDisplayDescription(e)
                    const installed = isInstalled(e)
                    const enabled = isEnabledEntry(e)
                    const blockedByAdmin = !props.isAdmin && Boolean(e.blocked_by_admin)
                    const block = installBlock(
                      e,
                      checks[e.plugin_id],
                      reviews[e.plugin_id],
                    )
                    const verdict = aiVerdict(reviews[e.plugin_id]?.review)
                    const perms = e.permissions ?? []
                    const danger = perms.filter((n) => isDangerous(props.catalog, n))
                    const tags = Array.isArray(e.tags) ? e.tags : []
                    const pb = formatPlatformBadge(e.platform, platforms, e.platforms)
                    const isSelectedCard = activeId === e.plugin_id
                    return (
                      <div
                        key={e.plugin_id}
                        style={{
                          border: isSelectedCard ? '1.5px solid var(--accent)' : '1px solid var(--line)',
                          borderRadius: 'var(--radius)',
                          padding: '12px 14px',
                          background: isSelectedCard ? 'color-mix(in srgb, var(--accent) 4%, var(--bg))' : undefined,
                        }}
                      >
                        {/* 头部: id + 所属平台 + 版本 + 作者 + 状态 + 管理员策略 */}
                        <div className="hstack" style={{ flexWrap: 'wrap', gap: 6 }}>
                          <strong style={{ minWidth: 0 }} className="clamp-1">
                            {displayName}
                          </strong>
                          <Badge tone={pb.tone}>
                            {pb.icon} {pb.label}
                          </Badge>
                          <Mono>{cid}</Mono>
                          <span className="muted hint shrink">v{e.version ?? '—'}</span>
                          <span className="muted hint shrink">· {e.author || t('plugin.unknown_author')}</span>
                          <span className="muted hint shrink">· sha {shortSha(e.sha256)}</span>
                          {blockedByAdmin ? (
                            <Badge tone="bad">{t('liveStd.k0457')}</Badge>
                          ) : installed ? (
                            <Badge tone={enabled ? 'ok' : 'warn'}>
                              {enabled ? t('liveStd.k0456', { v0: t('plugin.market.installed') }) : t('liveStd.k0455', { v0: t('plugin.market.installed') })}
                            </Badge>
                          ) : e.valid === false ? (
                            <Badge tone="bad">{t('plugin.market.invalid')}</Badge>
                          ) : (
                            <Badge tone="neutral">{t('plugin.market.installable')}</Badge>
                          )}
                          {props.isAdmin && (
                            <Badge tone={e.allow_users === false ? 'warn' : 'info'}>
                              {e.allow_users === false ? t('liveStd.k0454') : t('liveStd.k0453')}
                            </Badge>
                          )}
                          {verdict && <Badge tone={verdict.tone}>AI {verdict.text.split(' ')[0]}</Badge>}
                          {danger.length > 0 && (
                            <Badge tone="bad">{t('plugin.danger_n', { n: danger.length })}</Badge>
                          )}
                        </div>

                        {tags.length > 0 && (
                          <div className="hstack" style={{ marginTop: 6, gap: 4, flexWrap: 'wrap' }}>
                            {tags.map((tg) => (
                              <Badge key={tg} tone="neutral">
                                {pluginUiText(pluginMetadataId(e), tg)}
                              </Badge>
                            ))}
                          </div>
                        )}

                        <div className="muted hint clamp-2" style={{ marginTop: 6, fontSize: 12.5 }}>
                          {displayDescription ||
                            (e.valid === false
                              ? t('plugin.market.manifest_unreadable', {
                                  err: e.error ?? t('plugin.unknown_reason'),
                                })
                              : t('plugin.market.no_desc'))}
                        </div>

                        {block ? (
                          <div className="muted hint" style={{ marginTop: 6, fontSize: 11.5, color: 'var(--warn)' }}>
                            ⚠️ {block}
                          </div>
                        ) : null}

                        {/* 卡片底栏：左侧主操作，右侧收拢二次运维与治理操作 */}
                        <div
                          style={{
                            marginTop: 10,
                            paddingTop: 9,
                            borderTop: '1px solid var(--line)',
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'space-between',
                            flexWrap: 'wrap',
                            gap: 8,
                          }}
                        >
                          <div className="hstack" style={{ flexWrap: 'wrap', gap: 6 }}>
                            {installed && enabled && !blockedByAdmin && (
                              <Button
                                size="sm"
                                kind="primary"
                                onClick={() => navigate(`/plugins/${encodeURIComponent(cid)}`)}
                              >
                                {t('liveStd.k0452')}
                              </Button>
                            )}
                            <Button
                              size="sm"
                              kind={isSelectedCard ? 'primary' : 'default'}
                              onClick={() => openWizardFor(e, 'select')}
                            >
                              {t('liveStd.k0451')}
                            </Button>
                            {installed ? (
                              !blockedByAdmin && (
                                <Button
                                  size="sm"
                                  busy={cardBusyKey === `${cid}:${enabled ? 'disable' : 'enable'}`}
                                  disabled={lifecycleA.busy}
                                  onClick={() =>
                                    void lifecycleA.run({ cid, kind: enabled ? 'disable' : 'enable' })
                                  }
                                >
                                  {enabled ? t('liveStd.k0450') : t('liveStd.k0449')}
                                </Button>
                              )
                            ) : (
                              <Button
                                size="sm"
                                kind="primary"
                                disabled={block !== null || blockedByAdmin}
                                title={blockedByAdmin ? t('liveStd.k0377') : (block ?? t('plugin.market.install_title'))}
                                onClick={() => {
                                  installA.clear()
                                  setInstallTarget(e)
                                }}
                              >
                                {t('plugin.market.btn_install')}
                              </Button>
                            )}
                          </div>

                          <Button
                            size="sm"
                            kind="ghost"
                            onClick={() =>
                              setOpenManageId((cur) => (cur === e.plugin_id ? null : e.plugin_id))
                            }
                          >
                            {openManageId === e.plugin_id
                              ? t('liveStd.k0448')
                              : props.isAdmin
                                ? t('liveStd.k0447')
                                : t('liveStd.k0446')}
                          </Button>
                        </div>

                        {openManageId === e.plugin_id && (
                          <div
                            className="hstack"
                            style={{
                              marginTop: 8,
                              padding: '8px 10px',
                              borderRadius: 8,
                              background: 'var(--bg2)',
                              border: '1px solid var(--line)',
                              justifyContent: 'space-between',
                              flexWrap: 'wrap',
                              gap: 6,
                            }}
                          >
                            <div className="hstack" style={{ flexWrap: 'wrap', gap: 6 }}>
                              {installed && (
                                <Button
                                  size="sm"
                                  kind="ghost"
                                  disabled={block !== null || blockedByAdmin}
                                  title={block ?? t('liveStd.k0445')}
                                  onClick={() => {
                                    installA.clear()
                                    setInstallTarget(e)
                                  }}
                                >
                                  {t('liveStd.k0444')}
                                </Button>
                              )}
                              <Button
                                size="sm"
                                kind="ghost"
                                busy={checkBusy === e.plugin_id}
                                disabled={checkA.busy && checkBusy !== e.plugin_id}
                                onClick={() => void runCheck(e.plugin_id)}
                              >
                                {t('plugin.market.btn_static_check')}
                              </Button>
                              {props.isAdmin && (
                                <>
                                  <Button
                                    size="sm"
                                    kind="ghost"
                                    busy={aiBusy === e.plugin_id}
                                    disabled={aiA.busy && aiBusy !== e.plugin_id}
                                    onClick={() => void runAi(e.plugin_id)}
                                  >
                                    {t('plugin.market.btn_ai_review')}
                                  </Button>
                                  <Button
                                    size="sm"
                                    kind="ghost"
                                    busy={cardBusyKey === `${cid}:policy`}
                                    disabled={lifecycleA.busy}
                                    onClick={() =>
                                      void lifecycleA.run({
                                        cid,
                                        kind: 'policy',
                                        allowUsers: e.allow_users === false,
                                      })
                                    }
                                  >
                                    {e.allow_users === false ? t('liveStd.k0443') : t('liveStd.k0442')}
                                  </Button>
                                </>
                              )}
                            </div>

                            {installed && (
                              <Button
                                size="sm"
                                kind="danger"
                                disabled={lifecycleA.busy}
                                onClick={() => {
                                  lifecycleA.clear()
                                  setDeleteTarget(e)
                                }}
                              >
                                {props.isAdmin ? t('liveStd.k0349') : t('liveStd.k0348')}
                              </Button>
                            )}
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              </div>
            )}
          </Async>

        {lifecycleA.error && (
          <div style={{ marginTop: 8 }}>
            <ErrorBox error={lifecycleA.error} onClose={lifecycleA.clear} />
          </div>
        )}

        {checkA.error && !activeEntry && (
          <div style={{ marginTop: 8 }}>
            <ErrorBox error={checkA.error} onClose={checkA.clear} />
            <div className="muted hint">
              {t('plugin.market.static_req_failed')}
            </div>
          </div>
        )}
      </Card>

      {/* 安装二次确认: 把申请的权限逐条摊开, 高危单独标红 */}
      <Confirm
        open={installTarget !== null}
        danger
        title={t('plugin.market.confirm.title', { id: installTarget?.plugin_id ?? '' })}
        confirmLabel={t('plugin.market.confirm.confirm_label')}
        busy={installA.busy}
        onCancel={() => setInstallTarget(null)}
        onConfirm={() => {
          if (!installTarget) return
          void installA.run(installTarget)
        }}
        body={
          installTarget ? (
            <InstallConfirmBody
              entry={installTarget}
              catalog={props.catalog}
              check={checks[installTarget.plugin_id]}
              review={reviews[installTarget.plugin_id]}
              needAiReview={needAiReviewFor(installTarget)}
              steps={buildWizardSteps(installTarget)}
              flowMode={flowMode}
              onFlowModeChange={setFlowMode}
              onJumpStep={(targetStep) => {
                const target = installTarget
                setInstallTarget(null)
                openWizardFor(target, targetStep)
              }}
              error={installA.error}
              onCloseError={installA.clear}
            />
          ) : null
        }
      />
      <Confirm
        open={deleteTarget !== null}
        danger
        title={
          props.isAdmin
            ? t('liveStd.k0441', { v0: deleteTarget ? canonicalIdOf(deleteTarget) : '' })
            : t('liveStd.k0344', { v0: deleteTarget ? canonicalIdOf(deleteTarget) : '' })
        }
        confirmLabel={props.isAdmin ? t('liveStd.k0343') : t('liveStd.k0342')}
        busy={lifecycleA.busy}
        onCancel={() => setDeleteTarget(null)}
        onConfirm={() => {
          if (!deleteTarget) return
          void lifecycleA.run({ cid: canonicalIdOf(deleteTarget), kind: 'uninstall' })
        }}
        body={
          <>
            <p>
              {props.isAdmin
                ? t('liveStd.k0440')
                : t('liveStd.k0439')}
            </p>
            {lifecycleA.error && (
              <div style={{ marginTop: 8 }}>
                <ErrorBox error={lifecycleA.error} onClose={lifecycleA.clear} />
              </div>
            )}
          </>
        }
      />
    </>
  )
}

/**
 * 安装弹窗内容。
 *
 * 失败原因必须显示在弹窗里 (而不是页面别处): 用户点完"确认安装"后如果弹窗被关掉、
 * 错误却出现在页面底部, 会以为装成功了。所以错误作为 body 的一部分传进来。
 */
function InstallConfirmBody(props: {
  entry: MarketEntry
  catalog?: Catalog
  check?: StaticCheck
  review?: AiReviewResp
  needAiReview: boolean
  steps: WizardStepDef<MarketInstallStepId>[]
  flowMode: StepFlowMode
  onFlowModeChange: (m: StepFlowMode) => void
  onJumpStep?: (step: MarketInstallStepId) => void
  error: unknown
  onCloseError?: () => void
}) {
  useLang()
  const perms = props.entry.permissions ?? []
  const danger = perms.filter((n) => isDangerous(props.catalog, n))
  const verdict = aiVerdict(props.review?.review)
  const staticOk = Boolean(props.check?.ok)
  const aiOk = Boolean(props.review?.ok)

  return (
    <Stack>
      <StepWizardBar
        compact
        title={t('liveStd.k0438')}
        steps={props.steps}
        activeId="install"
        onChange={(target) => {
          if (target !== 'install') props.onJumpStep?.(target)
        }}
        flowKey={MARKET_INSTALL_FLOW_KEY}
        mode={props.flowMode}
        onModeChange={props.onFlowModeChange}
        allowFreeMode
      />

      {(!staticOk || (props.needAiReview && !aiOk)) && (
        <div className="wiz-custom-banner">
          <span>
            {t('liveStd.k0437')}
            {!staticOk ? t('liveStd.k0436') : ''}
            {!staticOk && props.needAiReview && !aiOk ? '；' : ''}
            {props.needAiReview && !aiOk ? t('liveStd.k0435') : ''}
          </span>
          <Row gap={6}>
            {!staticOk && props.onJumpStep && (
              <Button size="sm" kind="ghost" onClick={() => props.onJumpStep?.('static_check')}>
                {t('liveStd.k0434')}
              </Button>
            )}
            {props.needAiReview && !aiOk && props.onJumpStep && (
              <Button size="sm" kind="ghost" onClick={() => props.onJumpStep?.('ai_review')}>
                {t('liveStd.k0433')}
              </Button>
            )}
          </Row>
        </div>
      )}

      <p>
        {t('plugin.market.confirm.copy_before')}{' '}
        <strong>{pluginDisplayName(props.entry)}</strong>{' '}
        {t('plugin.market.confirm.copy_after')}{' '}
        <Mono>plugins.install_dir</Mono>{' '}
        {t('plugin.market.confirm.not_auto_enable')}
      </p>
      <div className="muted hint">
        {t('plugin.market.confirm.sha_before')} <Mono>{shortSha(props.entry.sha256)}</Mono>{' '}
        {t('plugin.market.confirm.sha_after')}
      </div>

      <div>
        <div className="muted hint">
          {t('plugin.market.confirm.perms_title', { n: perms.length })}
        </div>
        {perms.length === 0 ? (
          <div className="muted">{t('plugin.detail.no_perms')}</div>
        ) : (
          <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
            {perms.map((n) => (
              <li key={n}>
                <Badge tone={permTone(props.catalog, n)}>{n}</Badge>{' '}
                <span className="muted">
                  {findPerm(props.catalog, n)?.desc ?? t('plugin.detail.not_in_allowlist_paren')}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {danger.length > 0 && (
        <div className="errbox" role="alert">
          <div className="errbox-hd">
            <strong>{t('plugin.market.confirm.danger_title', { n: danger.length })}</strong>
          </div>
          <ul>
            {danger.map((n) => (
              <li key={n}>
                <Mono>{n}</Mono> —{' '}
                {findPerm(props.catalog, n)?.desc ?? t('plugin.market.confirm.no_desc')}
              </li>
            ))}
          </ul>
        </div>
      )}

      {props.check && (
        <div className="muted hint">
          {t('plugin.market.confirm.last_check', {
            state: props.check.ok ? t('plugin.market.pass') : t('plugin.market.fail'),
          })}
        </div>
      )}

      {verdict && (
        <div className="hstack" style={{ gap: 6 }}>
          <span className="muted hint">{t('liveStd.k0432')}</span>
          <Badge tone={verdict.tone}>{verdict.text}</Badge>
        </div>
      )}

      {props.error ? (
        <div>
          <ErrorBox error={props.error} onClose={props.onCloseError} />
          <div className="muted hint">
            {t('liveStd.k0431')}
          </div>
        </div>
      ) : null}
    </Stack>
  )
}

// ------------------------------------------------------------ 市场条目 4 步安全审计与安装向导

function MarketInspect(props: {
  entry: MarketEntry
  canonicalId: string
  isAdmin: boolean
  installed: boolean
  enabled: boolean
  blockedByAdmin: boolean
  installBlockReason: string | null
  needAiReview: boolean
  steps: WizardStepDef<MarketInstallStepId>[]
  activeStep: MarketInstallStepId
  onStepChange: (s: MarketInstallStepId) => void
  flowMode: StepFlowMode
  onFlowModeChange: (m: StepFlowMode) => void
  platformBadge: { icon: string; label: string; tone: Tone }
  catalog?: Catalog
  check?: StaticCheck
  checkBusy: boolean
  checkDisabled: boolean
  checkError?: unknown
  onClearCheckError?: () => void
  onRunCheck: () => void
  review?: AiReviewResp
  aiBusy: boolean
  aiDisabled: boolean
  aiError?: string
  onRunAi: () => void
  onRequestInstall: () => void
  enableBusy: boolean
  lifecycleBusy: boolean
  onEnable: () => void
  onOpenWorkbench: () => void
  onClose: () => void
}) {
  useLang()
  const e = props.entry
  const c = props.check
  const ai = props.review?.review
  const verdict = aiVerdict(ai)
  const concerns = strList(ai?.concerns)
  const perms = e.permissions ?? []
  const dangerous = (c?.dangerous_permissions ?? []).length
    ? c?.dangerous_permissions ?? []
    : perms.filter((n) => isDangerous(props.catalog, n))
  const tags = Array.isArray(e.tags) ? e.tags : []

  const step1Done = Boolean(e && e.valid !== false)
  const step2Done = Boolean(c?.ok)
  const step3Done = Boolean(props.review?.ok)
  const step4Done = Boolean(props.installed && props.enabled)

  const activeIdx = Math.max(0, props.steps.findIndex((s) => s.id === props.activeStep))
  const curStep = props.steps[activeIdx]

  const stageSubtitles: Record<MarketInstallStepId, string> = {
    select: t('liveStd.k0430'),
    static_check: t('liveStd.k0429'),
    ai_review: props.needAiReview
      ? t('liveStd.k0428')
      : t('liveStd.k0427'),
    install: t('liveStd.k0426'),
  }

  const pendingHint =
    props.activeStep === 'select'
      ? t('liveStd.k0425')
      : props.activeStep === 'static_check'
        ? t('liveStd.k0424')
        : props.activeStep === 'ai_review'
          ? props.needAiReview
            ? t('liveStd.k0423')
            : t('liveStd.k0422')
          : props.installed
            ? t('liveStd.k0421')
            : t('liveStd.k0420')

  const readyHint =
    props.activeStep === 'select'
      ? t('liveStd.k0419')
      : props.activeStep === 'static_check'
        ? t('liveStd.k0418')
        : props.activeStep === 'ai_review'
          ? t('liveStd.k0417')
          : t('liveStd.k0416')

  const canTriggerInstall = !props.blockedByAdmin && props.installBlockReason === null && step1Done

  return (
    <div
      style={{
        border: '1px solid color-mix(in srgb, var(--accent) 35%, var(--line))',
        borderRadius: 12,
        padding: 14,
        background: 'var(--bg)',
      }}
    >
      <Stack gap={12}>
        <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
          <div className="hstack" style={{ flexWrap: 'wrap', gap: 6 }}>
            <strong>🧭 {pluginDisplayName(e)}</strong>
            <Badge tone={props.platformBadge.tone}>
              {props.platformBadge.icon} {props.platformBadge.label}
            </Badge>
            <Mono>{props.canonicalId}</Mono>
            <span className="muted hint">
              v{e.version ?? '—'} · {e.author || t('plugin.unknown_author')}
            </span>
            {e.tier && (
              <Badge tone={e.tier === 'imported' ? 'info' : 'neutral'}>
                {e.tier === 'imported' ? t('liveStd.k0415') : e.tier === 'remote' ? t('liveStd.k0414') : t('liveStd.k0413')}
              </Badge>
            )}
          </div>
          <Button size="sm" kind="ghost" onClick={props.onClose}>
            {t('plugin.btn.collapse')}
          </Button>
        </div>

        <StepWizardBar
          compact
          title={t('liveStd.k0412')}
          steps={props.steps}
          activeId={props.activeStep}
          onChange={props.onStepChange}
          flowKey={MARKET_INSTALL_FLOW_KEY}
          mode={props.flowMode}
          onModeChange={props.onFlowModeChange}
          allowFreeMode
        />

        <StepStageBanner
          stepNumber={activeIdx + 1}
          title={curStep.title}
          subtitle={stageSubtitles[props.activeStep]}
        />

        {/* ==================== 第 1 步：选择插件与权限检视 ==================== */}
        {props.activeStep === 'select' && (
          <div className="wiz-panel-stage">
            {pluginDisplayDescription(e) && (
              <div className="muted" style={{ fontSize: 13 }}>
                {pluginDisplayDescription(e)}
              </div>
            )}

            <div className="hstack" style={{ flexWrap: 'wrap', gap: 8 }}>
              <Badge tone={e.valid === false ? 'bad' : 'ok'}>
                {e.valid === false ? t('plugin.market.invalid') : t('plugin.market.installable')}
              </Badge>
              <Badge tone="neutral">
                sha256 <Mono>{shortSha(e.sha256)}</Mono>
              </Badge>
              {e.sha256 && <CopyButton text={e.sha256} label={t('plugin.btn.copy_sha')} />}
              {tags.map((tg) => (
                <Badge key={tg} tone="neutral">
                  {pluginUiText(pluginMetadataId(e), tg)}
                </Badge>
              ))}
            </div>

            {e.valid === false && (
              <div className="errbox" role="alert">
                <div className="errbox-hd">
                  <strong>{t('liveStd.k0411')}</strong>
                </div>
                <div style={{ marginTop: 4 }}>
                  {t('plugin.market.manifest_unreadable', {
                    err: e.error ?? t('plugin.unknown_reason'),
                  })}
                </div>
              </div>
            )}

            <div>
              <div className="muted hint" style={{ marginBottom: 4 }}>
                {t('plugin.market.confirm.perms_title', { n: perms.length })}
              </div>
              {perms.length === 0 ? (
                <div className="muted">{t('plugin.detail.no_perms')}</div>
              ) : (
                <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                  {perms.map((n) => (
                    <li key={n}>
                      <Badge tone={permTone(props.catalog, n)}>{n}</Badge>{' '}
                      <span className="muted">
                        {findPerm(props.catalog, n)?.desc ?? t('plugin.detail.not_in_allowlist_paren')}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {dangerous.length > 0 && (
              <div className="errbox" role="alert">
                <div className="errbox-hd">
                  <strong>{t('plugin.market.confirm.danger_title', { n: dangerous.length })}</strong>
                </div>
                <ul>
                  {dangerous.map((n) => (
                    <li key={n}>
                      <Mono>{n}</Mono> —{' '}
                      {findPerm(props.catalog, n)?.desc ?? t('plugin.market.confirm.no_desc')}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}

        {/* ==================== 第 2 步：静态安全检查 (SHA256) ==================== */}
        {props.activeStep === 'static_check' && (
          <div className="wiz-panel-stage">
            {!step1Done && (
              <div className="wiz-custom-banner">
                <span>{t('liveStd.k0410')}</span>
                <Button size="sm" kind="ghost" onClick={() => props.onStepChange('select')}>
                  {t('liveStd.k0405')}
                </Button>
              </div>
            )}

            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
              <div className="muted hint">{t('plugin.review.static_title')}</div>
              <Button
                size="sm"
                kind="primary"
                busy={props.checkBusy}
                disabled={props.checkDisabled}
                onClick={props.onRunCheck}
              >
                🔍 {c ? t('liveStd.k0409') : t('plugin.market.btn_static_check')}
              </Button>
            </div>

            {props.checkError ? (
              <div>
                <ErrorBox error={props.checkError} onClose={props.onClearCheckError} />
                <div className="muted hint">{t('plugin.market.static_req_failed')}</div>
              </div>
            ) : null}

            {!c ? (
              <div className="muted hint">{t('plugin.review.static_none')}</div>
            ) : (
              <>
                <Row gap={6}>
                  <Badge tone={c.ok ? 'ok' : 'bad'}>
                    {c.ok ? t('plugin.review.static_pass') : t('plugin.review.static_fail')}
                  </Badge>
                  <Badge tone="neutral">{c.kind || t('common.unknown')}</Badge>
                  <Badge tone="neutral">
                    sha256 <Mono>{shortSha(c.sha256)}</Mono>
                  </Badge>
                  {c.sha256 && <CopyButton text={c.sha256} label={t('plugin.btn.copy_sha')} />}
                </Row>
                {(c.errors ?? []).length > 0 && (
                  <div className="errbox" style={{ marginTop: 6 }} role="alert">
                    <div className="errbox-hd">
                      <strong>{t('pluginUi.common.errorsCount', { n: (c.errors ?? []).length })}</strong>
                    </div>
                    <ul>
                      {(c.errors ?? []).map((x, i) => (
                        <li key={i}>{x}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {(c.warnings ?? []).length > 0 && (
                  <ul className="muted" style={{ margin: '6px 0 0', paddingLeft: 18 }}>
                    {(c.warnings ?? []).map((x, i) => (
                      <li key={i} style={{ color: 'var(--warn)' }}>
                        {x}
                      </li>
                    ))}
                  </ul>
                )}
                <div className="muted hint" style={{ marginTop: 4 }}>
                  {t('plugin.review.static_meta', {
                    perms: (c.permissions ?? []).length,
                    danger: dangerous.length,
                    events: (c.events ?? []).length,
                  })}
                </div>
              </>
            )}
          </div>
        )}

        {/* ==================== 第 3 步：AI 安全研判 ==================== */}
        {props.activeStep === 'ai_review' && (
          <div className="wiz-panel-stage">
            {(!step1Done || !step2Done) && (
              <div className="wiz-custom-banner">
                <span>
                  {t('liveStd.k0408')}
                  {!step1Done ? t('liveStd.k0398') : ''}
                  {!step2Done ? t('liveStd.k0407') : ''}
                  {t('liveStd.k0406')}
                </span>
                <Row gap={6}>
                  {!step1Done && (
                    <Button size="sm" kind="ghost" onClick={() => props.onStepChange('select')}>
                      {t('liveStd.k0405')}
                    </Button>
                  )}
                  {!step2Done && (
                    <Button size="sm" kind="ghost" onClick={() => props.onStepChange('static_check')}>
                      {t('liveStd.k0404')}
                    </Button>
                  )}
                </Row>
              </div>
            )}

            <div className="hstack" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
              <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                <span className="muted hint">{t('plugin.review.ai_title')}</span>
                <Badge tone={props.needAiReview ? 'warn' : 'info'}>
                  {props.needAiReview
                    ? t('liveStd.k0403')
                    : t('liveStd.k0402')}
                </Badge>
              </div>
              {props.isAdmin ? (
                <Button
                  size="sm"
                  kind="primary"
                  busy={props.aiBusy}
                  disabled={props.aiDisabled}
                  onClick={props.onRunAi}
                >
                  🤖 {ai ? t('liveStd.k0401') : t('plugin.market.btn_ai_review')}
                </Button>
              ) : (
                <span className="muted hint">{t('liveStd.k0400')}</span>
              )}
            </div>

            {props.aiError ? (
              <div className="errbox" role="alert">
                <div className="errbox-hd">
                  <strong>{t('plugin.review.ai_unavailable')}</strong>
                </div>
                <ul>
                  <li>{props.aiError}</li>
                  <li className="muted">{t('plugin.review.ai_unavailable_hint')}</li>
                </ul>
              </div>
            ) : !ai ? (
              <div className="muted hint">{t('plugin.review.ai_none')}</div>
            ) : (
              <>
                <StatRow>
                  <StatTile
                    label={t('plugin.review.verdict')}
                    value={verdict ? <Badge tone={verdict.tone}>{verdict.text}</Badge> : '—'}
                  />
                  <StatTile
                    label={t('plugin.review.risk')}
                    value={
                      <Badge tone={RISK_TONE[String(ai.risk ?? '').toLowerCase()] ?? 'neutral'}>
                        {String(ai.risk ?? t('plugin.unknown'))}
                      </Badge>
                    }
                    hint={t('plugin.review.risk_hint')}
                  />
                  <StatTile
                    label={t('plugin.review.score')}
                    value="—"
                    hint={t('plugin.review.score_hint')}
                  />
                  <StatTile label={t('plugin.review.concerns')} value={concerns.length} />
                  <StatTile
                    label={t('plugin.review.advisory')}
                    value={String(props.review?.advisory ?? false)}
                    hint={t('plugin.review.advisory_hint')}
                  />
                </StatRow>

                {typeof ai.summary === 'string' && ai.summary ? (
                  <p style={{ marginTop: 6 }}>{ai.summary}</p>
                ) : (
                  <p className="muted hint" style={{ marginTop: 6 }}>
                    {t('plugin.review.no_summary')}
                  </p>
                )}

                {concerns.length > 0 && (
                  <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                    {concerns.map((x, i) => (
                      <li key={i} style={{ color: 'var(--warn)' }}>
                        {x}
                      </li>
                    ))}
                  </ul>
                )}

                <details style={{ marginTop: 8 }}>
                  <summary className="muted hint" style={{ cursor: 'pointer' }}>
                    {t('plugin.review.raw_json')}
                  </summary>
                  <pre className="plain" style={{ marginTop: 6 }}>
                    {JSON.stringify(props.review ?? null, null, 2)}
                  </pre>
                </details>
              </>
            )}

            <div className="muted hint">
              {t('plugin.review.advice_1')}
              {t('plugin.review.advice_2')}
            </div>
          </div>
        )}

        {/* ==================== 第 4 步：确认安装、启用并进入 ==================== */}
        {props.activeStep === 'install' && (
          <div className="wiz-panel-stage">
            {(!step1Done || !step2Done || (props.needAiReview && !step3Done)) && (
              <div className="wiz-custom-banner">
                <span>
                  {t('liveStd.k0399')}
                  {!step1Done ? t('liveStd.k0398') : ''}
                  {!step2Done ? t('liveStd.k0397') : ''}
                  {props.needAiReview && !step3Done ? t('liveStd.k0396') : ''}
                  {t('liveStd.k0395')}
                </span>
                <Row gap={6}>
                  {!step1Done && (
                    <Button size="sm" kind="ghost" onClick={() => props.onStepChange('select')}>
                      {t('liveStd.k0394')}
                    </Button>
                  )}
                  {!step2Done && (
                    <Button size="sm" kind="ghost" onClick={() => props.onStepChange('static_check')}>
                      {t('liveStd.k0393')}
                    </Button>
                  )}
                  {props.needAiReview && !step3Done && (
                    <Button size="sm" kind="ghost" onClick={() => props.onStepChange('ai_review')}>
                      {t('liveStd.k0392')}
                    </Button>
                  )}
                </Row>
              </div>
            )}

            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <Badge tone={step1Done ? 'ok' : 'warn'}>
                {step1Done ? t('liveStd.k0391') : t('liveStd.k0390')}
              </Badge>
              <Badge tone={step2Done ? 'ok' : 'warn'}>
                {step2Done ? t('liveStd.k0389', { v0: shortSha(c?.sha256 || e.sha256) }) : t('liveStd.k0388')}
              </Badge>
              <Badge tone={step3Done ? 'ok' : props.needAiReview ? 'warn' : 'neutral'}>
                {step3Done
                  ? t('liveStd.k0386', { v0: verdict?.text ?? t('liveStd.k0387') })
                  : props.needAiReview
                    ? t('liveStd.k0385')
                    : t('liveStd.k0384')}
              </Badge>
              <Badge tone={step4Done ? 'ok' : props.installed ? 'warn' : 'neutral'}>
                {step4Done ? t('liveStd.k0383') : props.installed ? t('liveStd.k0382') : t('liveStd.k0381')}
              </Badge>
            </div>

            {props.blockedByAdmin && (
              <div className="errbox" role="alert">
                <div className="errbox-hd">
                  <strong>{t('liveStd.k0380')}</strong>
                </div>
                <div style={{ marginTop: 4 }}>
                  {e.policy_note || t('liveStd.k0379')}
                </div>
              </div>
            )}

            {props.installBlockReason && (
              <div className="errbox" role="alert">
                <div className="errbox-hd">
                  <strong>{t('liveStd.k0378')}</strong>
                </div>
                <div style={{ marginTop: 4 }}>{props.installBlockReason}</div>
              </div>
            )}

            <div className="hstack" style={{ flexWrap: 'wrap', gap: 8 }}>
              <Button
                size="sm"
                kind={props.installed ? 'default' : 'primary'}
                disabled={!canTriggerInstall}
                title={
                  props.blockedByAdmin
                    ? t('liveStd.k0377')
                    : (props.installBlockReason ?? t('liveStd.k0376'))
                }
                onClick={props.onRequestInstall}
              >
                {props.installed ? t('liveStd.k0375') : t('liveStd.k0374', { v0: t('plugin.market.btn_install') })}
              </Button>

              {props.installed && !props.enabled && !props.blockedByAdmin && (
                <Button
                  size="sm"
                  kind="primary"
                  busy={props.enableBusy}
                  disabled={props.lifecycleBusy}
                  onClick={props.onEnable}
                >
                  {t('liveStd.k0371')}
                </Button>
              )}

              {props.installed && props.enabled && !props.blockedByAdmin && (
                <Button size="sm" kind="primary" onClick={props.onOpenWorkbench}>
                  {t('liveStd.k0373')}
                </Button>
              )}
            </div>
          </div>
        )}

        <StepWizardFooter
          steps={props.steps}
          activeId={props.activeStep}
          onChange={props.onStepChange}
          flowKey={MARKET_INSTALL_FLOW_KEY}
          mode={props.flowMode}
          pendingHint={pendingHint}
          readyHint={readyHint}
          finishAction={
            props.installed && props.enabled && !props.blockedByAdmin ? (
              <Button size="sm" kind="primary" onClick={props.onOpenWorkbench}>
                {t('liveStd.k0372')}
              </Button>
            ) : props.installed && !props.enabled && !props.blockedByAdmin ? (
              <Button
                size="sm"
                kind="primary"
                busy={props.enableBusy}
                disabled={props.lifecycleBusy}
                onClick={props.onEnable}
              >
                {t('liveStd.k0371')}
              </Button>
            ) : (
              <Button
                size="sm"
                kind="primary"
                disabled={!canTriggerInstall}
                onClick={props.onRequestInstall}
              >
                {t('liveStd.k0370')}
              </Button>
            )
          }
        />
      </Stack>
    </div>
  )
}

// ================================================================= 事件日志

function EventLogSection() {
  useLang()
  const [open, setOpen] = useState(false)
  const q = useQuery<EventsResp>(
    () => api.get<EventsResp>('/api/plugins/events', { limit: 100 }),
    [open],
    { intervalMs: open ? 5000 : 0, enabled: open },
  )
  const recent = q.data?.recent ?? []

  return (
    <div style={{ marginTop: 12 }}>
      <Card
        title={t('plugin.events.title')}
        subtitle={t('plugin.events.subtitle')}
        actions={
          <Button size="sm" kind="ghost" onClick={() => setOpen((v) => !v)}>
            {open ? t('plugin.btn.collapse') : t('plugin.btn.expand')}
          </Button>
        }
      >
        {!open ? (
          <div className="muted hint">
            {t('plugin.events.collapsed_hint')}
          </div>
        ) : (
          <Async loading={q.loading} error={q.error} data={q.data} onRetry={q.reload}>
            {(d) => {
              const b = d.bus
              return (
                <>
                  {!b ? (
                    <Badge tone="warn">{t('plugin.events.bus_null')}</Badge>
                  ) : (
                    <Row gap={8}>
                      <StatTile label={t('plugin.events.stat_subs')} value={b.subscriptions ?? 0} />
                      <StatTile label={t('plugin.events.stat_published')} value={b.stats?.published ?? 0} />
                      <StatTile label={t('plugin.events.stat_delivered')} value={b.stats?.delivered ?? 0} />
                      <StatTile label={t('plugin.events.stat_unwatched')} value={b.stats?.unwatched ?? 0} />
                      <StatTile label={t('plugin.events.stat_errors')} value={b.stats?.errors ?? 0} />
                      <StatTile label={t('plugin.events.stat_buffered')} value={b.buffered ?? 0} />
                    </Row>
                  )}
                  <div style={{ marginTop: 10 }}>
                    <div className="muted hint">
                      {t('plugin.events.recent', { n: recent.length })}
                    </div>
                    <Table<RecentEvent>
                      rows={recent}
                      rowKey={(_r, i) => String(i)}
                      empty={
                        <Empty
                          label={t('plugin.events.empty')}
                          hint={t('plugin.events.empty_hint')}
                        />
                      }
                      columns={[
                        {
                          key: 'ts',
                          label: t('plugin.events.col.time'),
                          width: 90,
                          render: (e) => <span className="muted">{ago(e.ts ?? null)}</span>,
                        },
                        { key: 'name', label: t('plugin.events.col.event'), width: 180, render: (e) => <Mono>{e.name}</Mono> },
                        {
                          key: 'source',
                          label: t('plugin.events.col.source'),
                          width: 120,
                          render: (e) => <span className="muted">{e.source ?? '—'}</span>,
                        },
                        {
                          key: 'room',
                          label: t('plugin.events.col.room'),
                          width: 110,
                          render: (e) => <span className="muted">{e.room_id ?? '—'}</span>,
                        },
                        {
                          key: 'payload',
                          label: t('plugin.events.col.payload'),
                          render: (e) => {
                            // payload 是外部数据, 只当纯文本展示, 不拼 HTML。
                            const text = JSON.stringify(e.payload ?? {})
                            const short = text.length > 200 ? text.slice(0, 200) + '…' : text
                            return (
                              <span className="muted" style={{ fontSize: 12 }} title={text}>
                                {text === '{}' ? '—' : short}
                              </span>
                            )
                          },
                        },
                      ]}
                    />
                  </div>
                </>
              )
            }}
          </Async>
        )}
      </Card>
    </div>
  )
}
