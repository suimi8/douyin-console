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
import { useNavigate } from 'react-router-dom'
import { ApiError, api, useAction, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import {
  formatPlatformBadge,
  pluginMatchesPlatform,
  usePlatform,
} from '../PlatformContext'
import { t , useLang } from '../i18n'
import { Markdown } from '../components/Markdown'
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
  return { tone: STATE_TONE[s] ?? 'neutral', text: s }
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
  const { platforms, activePlatform } = usePlatform()
  const isAdmin = user?.role === 'admin'
  const [tab, setTab] = useState<'market' | 'installed'>('market')
  const [platformFilter, setPlatformFilter] = useState<string>(activePlatform || 'all')
  const [wizard, setWizard] = useState(false)

  useEffect(() => {
    setPlatformFilter(activePlatform || 'all')
  }, [activePlatform])

  const listQ = useQuery<PluginsListResp>(() => api.get<PluginsListResp>('/api/plugins'), [])
  // catalog 是权限说明的唯一出处, 单独拉一次; 拉不到时退回 /api/plugins 里附的那份。
  const catalogQ = useQuery<Catalog>(() => api.get<Catalog>('/api/plugins/catalog'), [])

  const plugins = listQ.data?.plugins ?? []
  const filteredInstalledPlugins = useMemo(
    () =>
      platformFilter === 'all'
        ? plugins
        : plugins.filter((p) =>
            pluginMatchesPlatform(p, platformFilter, platformFilter === 'global'),
          ),
    [plugins, platformFilter],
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
      title="插件与市场"
      desc={
        isAdmin
          ? '多平台聚合插件治理中心：按平台筛选与管理全局通用插件及各平台专属插件套件，支持放行策略、全局启停、卸载重装与底层导入'
          : '多平台个人插件工作台：按目标平台按需安装、停用、删除或一键重新安装插件（严格按租户与平台隔离，不影响他人）'
      }
      actions={
        <>
          {isAdmin && <PageSettings prefixes={['plugins.']} />}
          {isAdmin && (
            <Button size="sm" onClick={() => setWizard(true)}>
              {t('plugin.btn.new')}
            </Button>
          )}
        </>
      }
    >
      <Stack>
      <div
        style={{
          padding: '10px 14px',
          borderRadius: 10,
          border: '1px solid var(--line)',
          background: isAdmin ? 'rgba(139, 92, 246, 0.08)' : 'rgba(59, 130, 246, 0.08)',
          fontSize: 12.5,
          color: 'var(--fg)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 8,
        }}
      >
        <span>
          {isAdmin
            ? '🛡️ 管理员最高管理权限：您可直接控制插件对普通用户的开放/禁用策略、全局启停、物理卸载与一键重装。'
            : '👤 多租户自定义插件空间：您可以自由决定安装、停用、删除或从市场重新安装插件；被管理员全局禁用的插件将自动锁定。'}
        </span>
        <Badge tone={isAdmin ? 'info' : 'ok'}>
          {isAdmin ? '全局最高权限 (admin)' : '个人自选模式 (user)'}
        </Badge>
      </div>
      <Tabs
        tabs={[
          { key: 'market', label: '🛍️ 插件市场' },
          {
            key: 'installed',
            label: isAdmin ? '🧩 全局插件管理' : '🧩 我的已装插件',
            count: filteredInstalledPlugins.length,
          },
        ]}
        active={tab}
        onChange={(k) => setTab(k as 'market' | 'installed')}
      />

      {/* 多平台筛选胶囊栏：按「全部 / 全平台通用 / 抖音 / 小红书 / B站 / 快手 / 视频号」快速切换插件生态 */}
      <div
        className="hstack"
        style={{
          flexWrap: 'wrap',
          gap: 6,
          padding: '8px 12px',
          borderRadius: 10,
          border: '1px solid var(--line)',
          background: 'var(--bg2)',
        }}
      >
        <span className="muted hint" style={{ fontWeight: 600, marginRight: 4 }}>
          按平台筛选：
        </span>
        <Button
          size="sm"
          kind={platformFilter === 'all' ? 'primary' : 'ghost'}
          onClick={() => setPlatformFilter('all')}
        >
          🌐 全部平台
        </Button>
        <Button
          size="sm"
          kind={platformFilter === 'global' ? 'primary' : 'ghost'}
          onClick={() => setPlatformFilter('global')}
        >
          ✨ 全平台通用
        </Button>
        {platforms.map((pl) => (
          <Button
            key={pl.platform_id}
            size="sm"
            kind={platformFilter === pl.platform_id ? 'primary' : 'ghost'}
            onClick={() => setPlatformFilter(pl.platform_id)}
          >
            {pl.icon} {pl.name}
            {pl.status === 'planned' ? ' (扩展槽)' : ''}
          </Button>
        ))}
      </div>

      {tab === 'market' ? (
        <MarketTab
          isAdmin={isAdmin}
          catalog={catalog}
          installed={plugins}
          platformFilter={platformFilter}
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
      title={t('plugin.imp.title')}
      subtitle={t('plugin.imp.subtitle')}
    >
      <div className="muted hint" style={{ fontSize: 12, marginBottom: 8 }}>
        {t('plugin.imp.enable_note')}
      </div>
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
      <div className="muted hint" style={{ fontSize: 12, marginTop: 6 }}>
        {t('plugin.imp.warn')}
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
  const navigate = useNavigate()
  const { platforms } = usePlatform()
  const plugins = props.plugins ?? []
  const [selected, setSelected] = useState<string | null>(null)
  const [uninstallId, setUninstallId] = useState<string | null>(null)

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
          title="我的工作区插件概览"
          subtitle="仅展示您自己在插件市场安装的插件；停用或删除仅作用于您个人账号"
          actions={
            <Button size="sm" kind="primary" onClick={props.onGoMarket}>
              🛍️ 前往市场挑选安装
            </Button>
          }
        >
          <StatRow>
            <StatTile label="已安装插件" value={plugins.length} />
            <StatTile label="启用中" value={enabledCount} />
            <StatTile label="已停用 / 锁定" value={Math.max(0, plugins.length - enabledCount)} />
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
            <Button size="sm" kind="ghost" busy={props.loading || healthQ.loading} onClick={refresh}>
              {t('plugin.btn.refresh')}
            </Button>
          }
        >
          {props.error ? (
            <ErrorBox error={props.error} onRetry={props.onChanged} />
          ) : (
            <Table<InstalledPlugin>
              rows={plugins}
              rowKey={(p) => p.plugin_id}
              empty={<Empty label={t('plugin.installed.empty_label')} hint={t('plugin.installed.empty_hint')} />}
              columns={[
                {
                  key: 'plugin_id',
                  label: 'plugin_id',
                  shrink: true,
                  clip: 26,
                  render: (p) => <Mono>{p.plugin_id}</Mono>,
                },
                {
                  key: 'name',
                  label: t('plugin.col.name'),
                  clip: 24,
                  render: (p) => {
                    const pb = formatPlatformBadge(p.platform, platforms, p.platforms)
                    return (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
                        <span className="clip2">{p.name || p.plugin_id}</span>
                        <div>
                          <Badge tone={pb.tone}>
                            {pb.icon} {pb.label}
                          </Badge>
                        </div>
                      </div>
                    )
                  },
                },
                {
                  key: 'description',
                  label: t('plugin.col.desc'),
                  clip: 40,
                  render: (p) => (
                    <span className="muted clip2" style={{ fontSize: 12.5 }}>
                      {p.description || t('plugin.no_desc')}
                    </span>
                  ),
                },
                {
                  key: 'version',
                  label: t('plugin.col.version'),
                  shrink: true,
                  clip: 10,
                  render: (p) => <span className="muted">v{p.version ?? '—'}</span>,
                },
                {
                  key: 'permissions',
                  label: t('plugin.col.perms'),
                  shrink: true,
                  clip: 18,
                  render: (p) => {
                    const perms = p.permissions ?? []
                    const danger = perms.filter((n) => isDangerous(props.catalog, n))
                    if (!perms.length) return <span className="muted">{t('plugin.none')}</span>
                    return (
                      <span title={perms.join(', ')}>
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
                      return <Badge tone="bad">管理员禁用</Badge>
                    }
                    const s = stateOf(p)
                    return (
                      <div className="hstack" style={{ gap: 4 }}>
                        <Badge tone={s.tone}>{s.text}</Badge>
                        {props.isAdmin && p.allow_users === false && (
                          <Badge tone="warn">仅管理员</Badge>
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
                      <span className={loopish ? '' : 'muted'} style={loopish ? { color: 'var(--bad)' } : undefined}>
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
                    if (!h) return <span className="muted">—</span>
                    if (h.ok === false)
                      return <Badge tone="bad">{t('plugin.health.unreadable')}</Badge>
                    return h.healthy ? (
                      <Badge tone="ok">{t('plugin.health.ok')}</Badge>
                    ) : (
                      <Badge tone="bad">{t('plugin.health.bad')}</Badge>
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
                      <div className="hstack">
                        <Button
                          size="sm"
                          kind="primary"
                          disabled={blockedUser || !p.enabled}
                          onClick={() => navigate(`/plugins/${encodeURIComponent(id)}`)}
                        >
                          打开
                        </Button>
                        <Button
                          size="sm"
                          busy={busyOf(id, p.enabled ? 'disable' : 'enable')}
                          disabled={blockedUser || (act.busy && !busyOf(id, p.enabled ? 'disable' : 'enable'))}
                          onClick={() => runAct(id, p.enabled ? 'disable' : 'enable')}
                        >
                          {p.enabled ? t('plugin.btn.disable') : t('plugin.btn.enable')}
                        </Button>
                        {props.isAdmin && (
                          <>
                            <Button
                              size="sm"
                              kind="ghost"
                              busy={busyOf(id, 'policy')}
                              disabled={act.busy && !busyOf(id, 'policy')}
                              onClick={() => runAct(id, 'policy', p.allow_users === false)}
                              title="管理员最高权限：控制普通用户是否可安装与使用该插件"
                            >
                              {p.allow_users === false ? '🌐 开放用户' : '🚫 禁普通用户'}
                            </Button>
                            <Button
                              size="sm"
                              busy={busyOf(id, 'reload')}
                              disabled={act.busy && !busyOf(id, 'reload')}
                              onClick={() => runAct(id, 'reload')}
                            >
                              {t('plugin.btn.reload')}
                            </Button>
                            <Button
                              size="sm"
                              kind="ghost"
                              busy={busyOf(id, 'upgrade')}
                              disabled={act.busy && !busyOf(id, 'upgrade')}
                              onClick={() => runAct(id, 'upgrade')}
                              title="从市场检查最新代码并覆盖升级"
                            >
                              ⚡ 升级
                            </Button>
                            <Button
                              size="sm"
                              kind="ghost"
                              onClick={() => setSelected((cur) => (cur === id ? null : id))}
                            >
                              {selected === id ? t('plugin.btn.collapse') : t('plugin.btn.details')}
                            </Button>
                          </>
                        )}
                        <Button
                          size="sm"
                          kind="danger"
                          disabled={act.busy}
                          onClick={() => {
                            act.clear()
                            setUninstallId(id)
                          }}
                        >
                          {props.isAdmin ? t('plugin.btn.uninstall') : '删除'}
                        </Button>
                      </div>
                    )
                  },
                },
              ]}
            />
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
                将从您的个人插件列表中删除 <strong>{uninstallTarget?.name || uninstallTarget?.plugin_id}</strong>（不会删除系统文件或影响其他用户），随时可在「插件市场」一键重新安装。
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
  const p = props.plugin
  const [panelKey, setPanelKey] = useState<string | null>(null)
  const h = props.health
  const perms = p.permissions ?? []
  const dangerous = perms.filter((n) => isDangerous(props.catalog, n))
  const unknown = perms.filter((n) => !findPerm(props.catalog, n))
  const panels = p.ui_panels ?? []
  const loops = h?.restarts ?? 0

  return (
    <Card
      title={`${p.name || p.plugin_id} · v${p.version ?? '—'}`}
      subtitle={t('plugin.detail.subtitle', { author: p.author || t('plugin.unknown_author'), id: p.plugin_id })}
      actions={
        <Button size="sm" kind="ghost" onClick={props.onClose}>
          {t('plugin.btn.collapse')}
        </Button>
      }
    >
      <div className="muted" style={{ fontSize: 13 }}>
        {p.description || t('plugin.no_desc')}
      </div>

      <Row gap={6}>
        <Badge tone={stateOf(p).tone}>{stateOf(p).text}</Badge>
        <Badge tone="neutral">{p.kind ?? 'unknown'}</Badge>
        <Badge tone="neutral">source={p.source ?? '—'}</Badge>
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
            <strong>last_error</strong>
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
              <Badge tone={h.healthy ? 'ok' : 'bad'}>{h.healthy ? 'healthy' : 'not healthy'}</Badge>
              <Badge tone="neutral">task={h.task_state ?? '—'}</Badge>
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
                  {k}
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
    <div
      style={{
        marginTop: 8,
        border: '1px solid var(--line)',
        borderRadius: 'var(--radius)',
        padding: 10,
      }}
    >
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
          const panel = (d.panels ?? []).find((x) => x.panel_key === props.panelKey)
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
          return (
            <div
              className="plugin-themed"
              style={themeStyle(panel.theme)}
            >
              <Row gap={6}>
                <strong>{panel.title || panel.panel_key}</strong>
                <span className="muted hint">
                  {t('plugin.ui.panel_meta', {
                    key: panel.panel_key ?? '',
                    n: (panel.components ?? []).length,
                    id: props.pluginId,
                  })}
                </span>
              </Row>
              {panel.description && <div className="muted hint">{panel.description}</div>}
              <div style={{ marginTop: 8 }}>
                {(panel.components ?? []).map((c) => (
                  <PanelComp key={c.key} c={c} pluginId={props.pluginId} />
                ))}
              </div>
            </div>
          )
        }}
      </Async>
    </div>
  )
}

/** 组件外壳: 标题 + 取数错误 + 具体内容。取数失败只坏一个组件, 不影响同面板其它组件。 */
function PanelComp(props: { c: PanelComponent; pluginId: string }) {
  const c = props.c
  const interval = c.refresh_interval_s ?? 0
  return (
    <div style={{ marginBottom: 12 }}>
      <div className="muted hint">
        <strong>{c.title || c.key}</strong> · {c.type}
        {interval > 0
          ? t('plugin.ui.auto_refresh', { n: interval })
          : t('plugin.ui.manual_only')}
        {c.data_source ? ` · data_source=${c.data_source}` : ''}
      </div>
      {c.description && <div className="muted hint">{c.description}</div>}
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
        <div style={{ marginTop: 4 }}>
          {c.type === 'tabs' ? (
            (c.items ?? []).map((it) => <PanelComp key={it.key} c={it} pluginId={props.pluginId} />)
          ) : (
            <PanelBody c={c} pluginId={props.pluginId} />
          )}
        </div>
      )}
    </div>
  )
}

function PanelBody(props: { c: PanelComponent; pluginId: string }) {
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
          {series[0]?.name ?? 'value'} · max {max}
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

function PanelCard(props: { data: unknown; props?: Record<string, unknown> }) {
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
      label={d.label || (typeof props.props?.label === 'string' ? props.props.label : 'KPI')}
      value={
        <span>
          {shown}
          {d.unit ? ` ${d.unit}` : typeof props.props?.unit === 'string' ? ` ${props.props.unit}` : ''}
        </span>
      }
      delta={typeof d.delta === 'number' ? d.delta : null}
      hint={d.hint || undefined}
    />
  )
}

interface LogData {
  lines?: { ts?: unknown; level?: string; message?: string }[]
}

const LEVEL_TONE: Record<string, Tone> = { debug: 'neutral', info: 'info', warn: 'warn', error: 'bad' }

function PanelLog(props: { data: unknown }) {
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

  return (
    <>
      {fields.map((f) => (
        <div key={f.key} style={{ marginBottom: 6 }}>
          <div className="muted hint">
            {f.label || f.key} <Mono>{f.key}</Mono>
            {f.type ? ` · ${f.type}` : ''}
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
      <Row gap={6}>
        <Button size="sm" kind="primary" busy={save.busy} onClick={() => void save.run()}>
          {d.submit_label || t('plugin.btn.save')}
        </Button>
        <span className="muted hint">
          {t('plugin.ui.save_to')} <Mono>plugin_config.{props.pluginId}</Mono>
          {d.save_key ? ` · save_key=${d.save_key}` : ''}
        </span>
      </Row>
      {save.error && (
        <div style={{ marginTop: 6 }}>
          <ErrorBox error={save.error} onClose={save.clear} />
        </div>
      )}
      {save.result && !save.error && (
        <div className="muted hint" style={{ marginTop: 6 }}>
          {t('plugin.ui.saved', { path: save.result.path ?? '—' })}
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
  const navigate = useNavigate()
  const { platforms } = usePlatform()
  const [flowMode, setFlowMode] = useStepFlowMode(MARKET_INSTALL_FLOW_KEY, 'sequential')
  const [wizardStep, setWizardStep] = useState<MarketInstallStepId>('select')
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
    e.manifest_plugin_id || String(e.manifest?.plugin_id || e.plugin_id)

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
        title: '选择插件与权限检视',
        desc: s1Done
          ? `${entry?.name || sid} · v${entry?.version ?? '—'}${dangerCount > 0 ? ` · 高危权限 ${dangerCount}` : ''}`
          : '点击下方任意插件的「按流程安装 / 审计」检视清单与权限',
        done: s1Done,
        unlocked: true,
        badge: s1Done ? (dangerCount > 0 ? `高危 ${dangerCount}` : '已检视') : '待选择',
      },
      {
        id: 'static_check',
        title: '静态安全检查 (SHA256)',
        desc: s2Done
          ? `校验通过 · SHA256 ${shortSha(chk?.sha256 || entry?.sha256)}`
          : '执行只读 manifest、权限白名单与源码安全检查',
        done: s2Done,
        unlocked: s1Done,
        lockReason: '请先在第 1 步选择清单有效的市场插件',
        badge: chk ? (chk.ok ? '通过' : '未通过') : '待检查',
      },
      {
        id: 'ai_review',
        title: 'AI 安全研判',
        optional: !needAi,
        desc: s3Done
          ? verdict?.text || 'AI 研判已通过'
          : needAi
            ? '当前安全策略要求官方/远端插件安装前完成 AI 安全研判'
            : '可选步骤：调用大模型辅助审阅插件清单与权限风险',
        done: s3Done,
        unlocked: s1Done && s2Done,
        lockReason: !s1Done
          ? '请先在第 1 步选择市场插件'
          : '请先完成第 2 步静态安全检查 (SHA256)',
        badge: verdict ? verdict.text.split(' ')[0] : needAi ? '必选' : '可选',
      },
      {
        id: 'install',
        title: '确认安装、启用并进入',
        desc: s4Done
          ? '插件已安装并启用，可直接进入工作台'
          : installed
            ? '插件已安装，启用后即可进入工作台'
            : '二次确认权限与 SHA256 后安装、启用并进入',
        done: s4Done,
        unlocked: s1Done && s2Done && (!needAi || s3Done),
        lockReason: !s1Done
          ? '请先在第 1 步选择市场插件'
          : !s2Done
            ? '请先完成第 2 步静态安全检查 (SHA256)'
            : '策略要求先完成第 3 步 AI 安全研判后再安装',
        badge: s4Done ? '运行中' : installed ? '待启用' : '待安装',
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
    setActiveId(entry.plugin_id)
    setWizardStep(targetStep)
    scrollToInspect()
  }

  const runCheck = async (id: string) => {
    setActiveId(id)
    setWizardStep('static_check')
    scrollToInspect()
    setCheckBusy(id)
    const r = await checkA.run(id)
    setCheckBusy(null)
    if (r) setChecks((cur) => ({ ...cur, [id]: r }))
  }
  const runAi = async (id: string) => {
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
      <Card
        title={t('plugin.market.title')}
        subtitle={t('plugin.market.subtitle')}
        actions={
          <Button size="sm" kind="ghost" busy={listQ.loading} onClick={listQ.reload}>
            {t('plugin.btn.refresh')}
          </Button>
        }
      >
        <StatRow>
          <StatTile label={t('plugin.market.stat_entries')} value={entries.length} />
          <StatTile
            label={t('plugin.market.stat_valid')}
            value={entries.filter((e) => e.valid).length}
          />
          <StatTile
            label={t('plugin.market.stat_installed')}
            value={entries.filter((e) => isInstalled(e)).length}
          />
          <StatTile
            label={t('plugin.market.danger_filter')}
            value={dangerousEntries}
            hint={t('plugin.market.danger_filter_hint')}
          />
        </StatRow>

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

        {/* 未选中具体插件时，在市场顶部展示精简 4 步向导引导条；选中后展开完整 4 步审计与安装向导 */}
        <div ref={inspectRef} style={{ marginTop: 10, marginBottom: 10 }}>
          {!activeEntry ? (
            <Stack gap={8}>
              <StepWizardBar
                compact
                title="插件安装与装前安全审计向导（支持顺序 / 自定义）"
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
              <div className="muted hint" style={{ fontSize: 12 }}>
                💡 在下方插件市场点击任意卡片的 <strong>「🧭 按流程安装 / 审计」</strong>，即可按 4 步完成权限检视、SHA256 静态检查、AI 安全研判与二次确认安装。
              </div>
            </Stack>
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
              onClose={() => setActiveId(null)}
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
                        {/* 头部: id + 所属平台 + 版本 + 状态 + 管理员策略 */}
                        <div className="hstack" style={{ flexWrap: 'wrap', gap: 6 }}>
                          <strong style={{ minWidth: 0 }} className="clamp-1">
                            {e.name || e.plugin_id}
                          </strong>
                          <Badge tone={pb.tone}>
                            {pb.icon} {pb.label}
                          </Badge>
                          <Mono>{cid}</Mono>
                          <span className="muted hint shrink">v{e.version ?? '—'}</span>
                          <span className="muted hint shrink">sha {shortSha(e.sha256)}</span>
                          {blockedByAdmin ? (
                            <Badge tone="bad">🚫 管理员已全局禁用</Badge>
                          ) : installed ? (
                            <Badge tone={enabled ? 'ok' : 'warn'}>
                              {enabled ? `${t('plugin.market.installed')} · 运行中` : `${t('plugin.market.installed')} · 已停用`}
                            </Badge>
                          ) : e.valid === false ? (
                            <Badge tone="bad">{t('plugin.market.invalid')}</Badge>
                          ) : (
                            <Badge tone="neutral">{t('plugin.market.installable')}</Badge>
                          )}
                          {props.isAdmin && (
                            <Badge tone={e.allow_users === false ? 'warn' : 'info'}>
                              {e.allow_users === false ? '🔒 仅管理员可用' : '🌐 开放普通用户'}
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
                                {tg}
                              </Badge>
                            ))}
                          </div>
                        )}

                        <div className="muted hint clamp-2" style={{ marginTop: 6, fontSize: 12.5 }}>
                          {e.description ||
                            (e.valid === false
                              ? t('plugin.market.manifest_unreadable', {
                                  err: e.error ?? t('plugin.unknown_reason'),
                                })
                              : t('plugin.market.no_desc'))}
                        </div>

                        <div className="hstack" style={{ marginTop: 9, flexWrap: 'wrap', gap: 6 }}>
                          <Button
                            size="sm"
                            kind={isSelectedCard ? 'primary' : 'default'}
                            onClick={() => openWizardFor(e, 'select')}
                          >
                            🧭 按流程安装 / 审计
                          </Button>
                          {installed && enabled && !blockedByAdmin && (
                            <Button
                              size="sm"
                              kind="primary"
                              onClick={() => navigate(`/plugins/${encodeURIComponent(cid)}`)}
                            >
                              打开工作台
                            </Button>
                          )}
                          {installed ? (
                            <>
                              {!blockedByAdmin && (
                                <Button
                                  size="sm"
                                  busy={cardBusyKey === `${cid}:${enabled ? 'disable' : 'enable'}`}
                                  disabled={lifecycleA.busy}
                                  onClick={() =>
                                    void lifecycleA.run({ cid, kind: enabled ? 'disable' : 'enable' })
                                  }
                                >
                                  {enabled ? '停用' : '启用'}
                                </Button>
                              )}
                              <Button
                                size="sm"
                                kind="ghost"
                                disabled={block !== null || blockedByAdmin}
                                title={block ?? '重新安装 / 覆盖更新'}
                                onClick={() => {
                                  installA.clear()
                                  setInstallTarget(e)
                                }}
                              >
                                重新安装
                              </Button>
                              <Button
                                size="sm"
                                kind="danger"
                                disabled={lifecycleA.busy}
                                onClick={() => {
                                  lifecycleA.clear()
                                  setDeleteTarget(e)
                                }}
                              >
                                {props.isAdmin ? '全局卸载' : '删除插件'}
                              </Button>
                            </>
                          ) : (
                            <Button
                              size="sm"
                              kind="primary"
                              disabled={block !== null || blockedByAdmin}
                              title={blockedByAdmin ? '管理员已全局禁用该插件' : (block ?? t('plugin.market.install_title'))}
                              onClick={() => {
                                installA.clear()
                                setInstallTarget(e)
                              }}
                            >
                              {t('plugin.market.btn_install')}
                            </Button>
                          )}

                          {props.isAdmin && (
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
                              {e.allow_users === false ? '🌐 允许普通用户' : '🚫 禁普通用户'}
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
                            <Button
                              size="sm"
                              kind="ghost"
                              busy={aiBusy === e.plugin_id}
                              disabled={aiA.busy && aiBusy !== e.plugin_id}
                              onClick={() => void runAi(e.plugin_id)}
                            >
                              {t('plugin.market.btn_ai_review')}
                            </Button>
                          )}
                          <span className="muted hint">
                            {e.author || t('plugin.unknown_author')}
                          </span>
                          {block ? (
                            <span className="muted hint" style={{ fontSize: 11 }}>
                              {block}
                            </span>
                          ) : null}
                        </div>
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
            ? `全局卸载 ${deleteTarget ? canonicalIdOf(deleteTarget) : ''}`
            : `删除个人插件 ${deleteTarget ? canonicalIdOf(deleteTarget) : ''}`
        }
        confirmLabel={props.isAdmin ? '确认全局卸载' : '确认删除'}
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
                ? '将从宿主机 installed 目录卸载并停止该插件，它仍保留在插件市场中，随时可一键重新安装。'
                : '仅从您个人工作区移除该插件（不影响管理员和其他用户），您随时可以在插件市场一键重新安装。'}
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
  const perms = props.entry.permissions ?? []
  const danger = perms.filter((n) => isDangerous(props.catalog, n))
  const verdict = aiVerdict(props.review?.review)
  const staticOk = Boolean(props.check?.ok)
  const aiOk = Boolean(props.review?.ok)

  return (
    <Stack>
      <StepWizardBar
        compact
        title="安装前 4 步安全审计进度"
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
            ⚠️ 装前审计提示：
            {!staticOk ? '尚未在前端执行静态检查 (SHA256)' : ''}
            {!staticOk && props.needAiReview && !aiOk ? '；' : ''}
            {props.needAiReview && !aiOk ? '当前策略要求完成 AI 安全研判（未研判或变更时后端将拦截）' : ''}
          </span>
          <Row gap={6}>
            {!staticOk && props.onJumpStep && (
              <Button size="sm" kind="ghost" onClick={() => props.onJumpStep?.('static_check')}>
                去做静态检查
              </Button>
            )}
            {props.needAiReview && !aiOk && props.onJumpStep && (
              <Button size="sm" kind="ghost" onClick={() => props.onJumpStep?.('ai_review')}>
                去做 AI 研判
              </Button>
            )}
          </Row>
        </div>
      )}

      <p>
        {t('plugin.market.confirm.copy_before')}{' '}
        <strong>{props.entry.name || props.entry.plugin_id}</strong>{' '}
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
          <span className="muted hint">AI 研判结论：</span>
          <Badge tone={verdict.tone}>{verdict.text}</Badge>
        </div>
      )}

      {props.error ? (
        <div>
          <ErrorBox error={props.error} onClose={props.onCloseError} />
          <div className="muted hint">
            HTTP 428 = 请求缺 confirm (本页只在二次确认后才发 confirm:true, 出现说明请求被中间层改过);
            HTTP 400 = 后端跑了静态校验或 sha256 比对并失败, 文件没有被复制。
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
    select: '核对插件元数据、适用平台、版本指纹以及所有申请的运行时权限与高危权限告警',
    static_check: '只读扫描 manifest 清单、白名单权限、事件订阅与 Python AST，核验 SHA256 文件摘要',
    ai_review: props.needAiReview
      ? '当前策略要求安装前完成 AI 安全研判并绑定 SHA256 存证'
      : '调用大模型辅助审阅插件风险与安全隐患（当前为可选增强步骤，可跳过直达安装）',
    install: '复核安全审计前置状态，执行带二次确认与 SHA256 锁定的安装，并一键启用进入插件工作台',
  }

  const pendingHint =
    props.activeStep === 'select'
      ? '当前所选插件清单存在错误，请更换有效的市场插件'
      : props.activeStep === 'static_check'
        ? '请点击「执行静态安全检查 (SHA256)」完成确定性安全校验'
        : props.activeStep === 'ai_review'
          ? props.needAiReview
            ? '当前策略要求完成 AI 安全研判后方可安装'
            : '可选步骤：可点击执行 AI 安全研判，也可直接进入第 4 步安装'
          : props.installed
            ? '插件已安装，点击「启用插件」后即可进入工作台'
            : '请点击「确认安装插件」完成二次确认安装'

  const readyHint =
    props.activeStep === 'select'
      ? '插件清单与权限已检视，可进入第 2 步执行静态安全检查'
      : props.activeStep === 'static_check'
        ? 'SHA256 静态安全检查已通过，可继续推进'
        : props.activeStep === 'ai_review'
          ? 'AI 安全研判已完成，可进入第 4 步确认安装并启用'
          : '插件已安装并启用，点击右侧按钮直接进入插件工作台'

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
            <strong>🧭 {e.name || e.plugin_id}</strong>
            <Badge tone={props.platformBadge.tone}>
              {props.platformBadge.icon} {props.platformBadge.label}
            </Badge>
            <Mono>{props.canonicalId}</Mono>
            <span className="muted hint">
              v{e.version ?? '—'} · {e.author || t('plugin.unknown_author')}
            </span>
            {e.tier && (
              <Badge tone={e.tier === 'imported' ? 'info' : 'neutral'}>
                {e.tier === 'imported' ? '本地导入 (imported)' : e.tier === 'remote' ? '远端市场 (remote)' : '官方内置 (official)'}
              </Badge>
            )}
          </div>
          <Button size="sm" kind="ghost" onClick={props.onClose}>
            {t('plugin.btn.collapse')}
          </Button>
        </div>

        <StepWizardBar
          compact
          title="装前安全审计与安装流程"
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
            {e.description && (
              <div className="muted" style={{ fontSize: 13 }}>
                {e.description}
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
                  {tg}
                </Badge>
              ))}
            </div>

            {e.valid === false && (
              <div className="errbox" role="alert">
                <div className="errbox-hd">
                  <strong>插件清单校验失败</strong>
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
                <span>⚠️ 当前插件清单无效，请返回第 1 步核查清单错误或选择其他插件。</span>
                <Button size="sm" kind="ghost" onClick={() => props.onStepChange('select')}>
                  ← 返回第 1 步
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
                🔍 {c ? '重新执行静态安全检查' : t('plugin.market.btn_static_check')}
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
                  <Badge tone="neutral">{c.kind ?? 'unknown'}</Badge>
                  <Badge tone="neutral">
                    sha256 <Mono>{shortSha(c.sha256)}</Mono>
                  </Badge>
                  {c.sha256 && <CopyButton text={c.sha256} label={t('plugin.btn.copy_sha')} />}
                </Row>
                {(c.errors ?? []).length > 0 && (
                  <div className="errbox" style={{ marginTop: 6 }} role="alert">
                    <div className="errbox-hd">
                      <strong>errors ({(c.errors ?? []).length})</strong>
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
                  ⚠️ 前置步骤未完成：
                  {!step1Done ? '【第 1 步 插件检视】' : ''}
                  {!step2Done ? '【第 2 步 静态安全检查】' : ''}
                  ，建议先完成静态 SHA256 检查后再进行 AI 研判。
                </span>
                <Row gap={6}>
                  {!step1Done && (
                    <Button size="sm" kind="ghost" onClick={() => props.onStepChange('select')}>
                      ← 返回第 1 步
                    </Button>
                  )}
                  {!step2Done && (
                    <Button size="sm" kind="ghost" onClick={() => props.onStepChange('static_check')}>
                      ← 前往第 2 步静态检查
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
                    ? '当前策略：必选 (require_ai_review)'
                    : '当前策略：可选步骤（不阻塞顺序安装）'}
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
                  🤖 {ai ? '重新执行 AI 安全研判' : t('plugin.market.btn_ai_review')}
                </Button>
              ) : (
                <span className="muted hint">AI 研判仅限系统管理员触发，普通用户可直接前往第 4 步安装</span>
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
                    label="advisory"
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
                  ⚠️ 仍有待完成的装前安全检查：
                  {!step1Done ? '【第 1 步 插件检视】' : ''}
                  {!step2Done ? '【第 2 步 静态安全检查 (SHA256)】' : ''}
                  {props.needAiReview && !step3Done ? '【第 3 步 AI 安全研判】' : ''}
                  （后端安装接口同样会强制校验清单、SHA256 与策略闸门）。
                </span>
                <Row gap={6}>
                  {!step1Done && (
                    <Button size="sm" kind="ghost" onClick={() => props.onStepChange('select')}>
                      去第 1 步
                    </Button>
                  )}
                  {!step2Done && (
                    <Button size="sm" kind="ghost" onClick={() => props.onStepChange('static_check')}>
                      去第 2 步静态检查
                    </Button>
                  )}
                  {props.needAiReview && !step3Done && (
                    <Button size="sm" kind="ghost" onClick={() => props.onStepChange('ai_review')}>
                      去第 3 步 AI 研判
                    </Button>
                  )}
                </Row>
              </div>
            )}

            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <Badge tone={step1Done ? 'ok' : 'warn'}>
                {step1Done ? '✓ 第 1 步 清单与权限有效' : '⏳ 第 1 步 清单未通过'}
              </Badge>
              <Badge tone={step2Done ? 'ok' : 'warn'}>
                {step2Done ? `✓ 第 2 步 SHA256 (${shortSha(c?.sha256 || e.sha256)}) 通过` : '⏳ 第 2 步 静态检查待执行'}
              </Badge>
              <Badge tone={step3Done ? 'ok' : props.needAiReview ? 'warn' : 'neutral'}>
                {step3Done
                  ? `✓ 第 3 步 AI 研判 (${verdict?.text ?? '已完成'})`
                  : props.needAiReview
                    ? '⏳ 第 3 步 AI 研判（策略必选）'
                    : '— 第 3 步 AI 研判（可选）'}
              </Badge>
              <Badge tone={step4Done ? 'ok' : props.installed ? 'warn' : 'neutral'}>
                {step4Done ? '✓ 已安装并运行中' : props.installed ? '已安装 · 待启用' : '待二次确认安装'}
              </Badge>
            </div>

            {props.blockedByAdmin && (
              <div className="errbox" role="alert">
                <div className="errbox-hd">
                  <strong>🚫 管理员已全局禁用该插件</strong>
                </div>
                <div style={{ marginTop: 4 }}>
                  {e.policy_note || '当前普通用户工作区不可安装或启用该插件，请联系系统管理员放行。'}
                </div>
              </div>
            )}

            {props.installBlockReason && (
              <div className="errbox" role="alert">
                <div className="errbox-hd">
                  <strong>安装前安全拦截</strong>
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
                    ? '管理员已全局禁用该插件'
                    : (props.installBlockReason ?? '打开二次确认弹窗并带 confirm:true + SHA256 安装')
                }
                onClick={props.onRequestInstall}
              >
                {props.installed ? '🔄 重新安装 / 覆盖更新 (需二次确认)' : `📥 ${t('plugin.market.btn_install')} (需二次确认)`}
              </Button>

              {props.installed && !props.enabled && !props.blockedByAdmin && (
                <Button
                  size="sm"
                  kind="primary"
                  busy={props.enableBusy}
                  disabled={props.lifecycleBusy}
                  onClick={props.onEnable}
                >
                  ▶ 立即启用插件
                </Button>
              )}

              {props.installed && props.enabled && !props.blockedByAdmin && (
                <Button size="sm" kind="primary" onClick={props.onOpenWorkbench}>
                  🚀 进入插件工作台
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
                🚀 进入插件工作台 →
              </Button>
            ) : props.installed && !props.enabled && !props.blockedByAdmin ? (
              <Button
                size="sm"
                kind="primary"
                busy={props.enableBusy}
                disabled={props.lifecycleBusy}
                onClick={props.onEnable}
              >
                ▶ 立即启用插件
              </Button>
            ) : (
              <Button
                size="sm"
                kind="primary"
                disabled={!canTriggerInstall}
                onClick={props.onRequestInstall}
              >
                📥 二次确认并安装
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
                          label: 'payload',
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
