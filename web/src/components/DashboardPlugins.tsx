import { t, useLang } from '../i18n'
import { api, useQuery } from '../api'
import { useAuth } from '../AuthContext'
import { pluginMatchesPlatform, usePlatform } from '../PlatformContext'
import { Badge, Card, Grid, StatTile, Table } from './ui'

/**
 * L2 插槽：把已启用插件声明的面板卡片注入总览页。
 *
 * 数据全部来自后端：
 *   GET /api/plugins              → 已装插件 + ui_panels
 *   GET /api/plugins/{id}/ui      → 面板 schema + data_source 取到的数据
 *
 * 这里只渲染 card / markdown / log / table 四类；chart 交给插件页的完整面板。
 */

interface PluginRow {
  plugin_id?: string
  name?: string
  enabled?: boolean
  state?: string
  ui_panels?: string[]
  version?: string
  platform?: string
  platforms?: string[]
  manifest?: Record<string, unknown>
}

interface Comp {
  key?: string
  type?: string
  title?: string
  description?: string
  props?: Record<string, unknown>
  data?: Record<string, unknown> | null
  error?: string | null
  chart_type?: string | null
}

interface Panel {
  panel_key?: string
  title?: string
  description?: string
  components?: Comp[]
}

function formatPluginLogLine(raw: string): string {
  return raw
    .replace(/\s*\(on_enable\)/g, t('chrome.dashPlugin.logEnabled'))
    .replace(/\s*\(on_load\)/g, t('chrome.dashPlugin.logLoaded'))
    .replace(/\s*\(on_disable\)/g, t('chrome.dashPlugin.logDisabled'))
    .replace(/\s*\(on_unload\)/g, t('chrome.dashPlugin.logUnloaded'))
}

function CompView({ c }: { c: Comp }) {
  if (c.error) return <div className="muted hint">{c.title}: {c.error}</div>
  const d = (c.data || {}) as Record<string, unknown>
  if (c.type === 'card') {
    const label = String(d.label ?? c.props?.label ?? c.title ?? '')
    const unit = String(d.unit ?? c.props?.unit ?? '')
    const hint = d.hint ? String(d.hint) : c.description || ''
    const rawValue = String(d.value ?? '—') + (unit ? ' ' + unit : '')
    const isCompactText = rawValue.length > 7 || rawValue.includes('/') || rawValue.includes('(')
    const valueNode = isCompactText ? (
      <span
        title={rawValue}
        style={{
          display: 'block',
          fontSize: rawValue.includes('/') ? 15 : 17,
          lineHeight: 1.35,
          whiteSpace: 'nowrap',
          overflow: 'hidden',
          textOverflow: 'ellipsis',
        }}
      >
        {rawValue}
      </span>
    ) : (
      rawValue
    )
    return <StatTile label={label} value={valueNode} hint={hint} />
  }
  if (c.type === 'markdown') {
    return (
      <div className="muted" style={{ whiteSpace: 'pre-wrap', fontSize: 12, lineHeight: 1.55, wordBreak: 'normal', overflowWrap: 'break-word' }}>
        {String(d.markdown ?? d.text ?? c.props?.text ?? '')}
      </div>
    )
  }
  if (c.type === 'log') {
    const lines = (d.lines || d.items || []) as Array<Record<string, unknown> | string>
    return (
      <div
        className="mono"
        style={{
          fontSize: 11.5,
          lineHeight: 1.55,
          maxHeight: 180,
          overflow: 'auto',
          wordBreak: 'normal',
          overflowWrap: 'break-word',
        }}
      >
        {lines.slice(0, 20).map((l, i) => {
          const text = formatPluginLogLine(typeof l === 'string' ? l : String(l.message ?? l.text ?? JSON.stringify(l)))
          return (
            <div key={i} style={{ marginBottom: 2 }}>
              {text}
            </div>
          )
        })}
      </div>
    )
  }
  if (c.type === 'table') {
    const rows = (d.rows || d.items || []) as Array<Record<string, unknown>>
    const cols = ((c.props?.columns || []) as Array<{ key: string; label: string }>)
    // 插件自带表格的列全是字符串，若不约束列宽，长文本列会把其余列挤成竖排。
    const makeCols = (list: { key: string; label: string }[]) =>
      list.map((col, idx) => ({
        key: col.key,
        label: col.label,
        clip: idx === 0 ? undefined : 30,
        shrink: idx === list.length - 1,
        render: (r: Record<string, unknown>) => (
          <div className="clamp-2" title={String(r[col.key] ?? '—')}>
            {String(r[col.key] ?? '—')}
          </div>
        ),
      }))
    return (
      <Table
        rows={rows.slice(0, 10)}
        rowKey={(_r, i) => String(i)}
        empty={t('common.empty')}
        columns={
          cols.length
            ? makeCols(cols)
            : makeCols(Object.keys(rows[0] || {}).slice(0, 4).map((k) => ({ key: k, label: k })))
        }
      />
    )
  }
  return null
}

function PluginPanel({ p }: { p: PluginRow }) {
  const q = useQuery(
    () => api.get<{ panels?: Panel[] }>(
      `/api/plugins/${encodeURIComponent(p.plugin_id || '')}/ui`),
    [p.plugin_id],
    { intervalMs: 30000, enabled: !!p.plugin_id },
  )
  const panel = (q.data?.panels || [])[0]
  if (!panel) return null
  return (
    <Card
      title={panel.title || p.name || p.plugin_id || t('dash.plugin.panel')}
      subtitle={t('chrome.dashPlugin.panelSubtitle', {
        id: p.plugin_id || '',
        version: p.version || '?',
        panel: panel.panel_key || '',
      })}
      actions={<Badge tone="ok">{t('dash.plugin.badge')}</Badge>}
    >
      <Grid min={200}>
        {(panel.components || []).slice(0, 6).map((c, i) => (
          <CompView key={c.key || String(i)} c={c} />
        ))}
      </Grid>
    </Card>
  )
}

export default function DashboardPlugins() {
  useLang()
  const { isAuthenticated, user } = useAuth()
  const { activePlatform } = usePlatform()
  const q = useQuery(() => api.get<{ plugins?: PluginRow[] }>('/api/plugins'), [user?.id], {
    intervalMs: 30000,
    enabled: isAuthenticated,
  })
  if (!isAuthenticated) return null
  // 严格按当前选中平台过滤插件概览卡片：选择具体子平台时绝不展示其他无关平台的插件概览
  const list = (q.data?.plugins || []).filter(
    (p) => p.enabled && (p.ui_panels || []).length && pluginMatchesPlatform(p, activePlatform),
  )
  if (!list.length) return null
  return (
    <>
      {list.map((p) => (
        <PluginPanel key={p.plugin_id} p={p} />
      ))}
    </>
  )
}
