// 需求② (R2) + Item 7: 各功能工具页内"本页参数设置"弹层 + 全量 13 域路由/归属元数据。
//
// 每个功能页用 <PageSettings prefixes={[...]} /> 挂一个入口按钮;
// 弹层里只渲染与该页 prefix 匹配的设置项, 读写全部复用现有端点 (不造新协议):
//   GET   /api/settings/panel            -> {revision, categories, danger_flags}
//   PATCH /api/settings {patch,confirm}  -> 保存 (高危路径沿用 SecuritySwitches 的确认流程)
//   POST  /api/settings/reset/{category} -> 恢复默认 (仅整分类全部被本页覆盖时才提供按钮)
//   GET   /api/settings                  -> 保存后回读复核
//
// prefix 匹配: path === p 或 path.startsWith(p)。
// 每项设置均经由 FieldEditor 自动附带悬浮 `?` 详细作用提示。

import { Link } from 'react-router-dom'
import { useEffect, useMemo, useState } from 'react'
import type { CSSProperties, ReactNode } from 'react'
import { ApiError, api, useQuery } from '../../api'
import { getLang, t, useLang } from '../../i18n'
import { patchSettings, riskyPathsOf } from '../SecuritySwitches'
import type { SettingsPanelCategory, SettingsPanelField, SettingsPanelResp } from '../SecuritySwitches'
import { Badge, Button, Confirm, ErrorBox, Modal, Mono } from '../ui'
import type { BtnKind } from '../ui'
import { FieldEditor, ResetDialog, isWideText } from './CategoryPanels'
import { kindOf, pickPaths } from './shared'
import type { Dict, SettingValue } from './shared'
import { usePermissions } from '../../hooks/usePermissions'
import { useViewMode } from '../../hooks/useViewMode'

/**
 * backend settings 全量 13 分类 -> 当前规范页面路由。
 */
export const DOMAIN_ROUTES: Record<string, string> = {
  scheduler: '/admin/settings',
  room: '/live',
  record: '/plugins/live.ops.suite?tab=recorder',
  collection: '/content',
  retention: '/admin/settings',
  ai: '/interaction',
  im: '/interaction',
  comment_ai: '/plugins/douyin.engagement.suite?tab=comment',
  websearch: '/interaction',
  plugins: '/plugins',
  security: '/admin/settings',
  alerts: '/admin/alerts',
  guest: '/admin/users',
}

export interface DomainMeta {
  route: string
  toolName: string
  toolNameEn: string
  desc: string
  descEn: string
  core?: boolean
}

/**
 * 13 个设置域的归属工具页元数据（供 Settings.tsx 分区卡片渲染与导航）。
 * core=true 的 4 项属于全局核心基础设施，其余 9 项已下沉到对应业务工具页。
 */
export const DOMAIN_META: Record<string, DomainMeta> = {
  security: {
    route: '/admin/settings',
    toolName: '系统设置 · 安全边界',
    toolNameEn: 'System Settings · Security Boundaries',
    desc: '全局写库总闸、下单双重锁、全量审计与日志密钥脱敏',
    descEn: 'Global write lock, order dual-lock, full audit & secret redaction',
    core: true,
  },
  scheduler: {
    route: '/admin/settings',
    toolName: '系统设置 · 并发与调度',
    toolNameEn: 'System Settings · Concurrency & Scheduling',
    desc: '房间并发上限、单账号 QPS 限流、任务队列与异常重启退避',
    descEn: 'Room concurrency cap, per-account QPS, queue & restart backoff',
    core: true,
  },
  retention: {
    route: '/admin/settings',
    toolName: '系统设置 · 数据保留（亦可于内容创作资料库调整）',
    toolNameEn: 'System Settings · Data Retention (also in Content Library)',
    desc: '原始明细与聚合统计的 SQLite 留存天数、清理与汇总间隔',
    descEn: 'Raw and aggregate SQLite retention days, prune & rollup intervals',
    core: true,
  },
  guest: {
    route: '/admin/users',
    toolName: '租户与会员管理 · 游客试用模式',
    toolNameEn: 'Users & Tenants · Guest Trial Mode',
    desc: '免登解析试用开关、单日综合/IP/设备指纹限额与防刷级别',
    descEn: 'Guest trial toggle, daily/IP/fingerprint quotas & anti-abuse level',
    core: true,
  },
  room: {
    route: '/live',
    toolName: '直播监控 · 直播间采集',
    toolNameEn: 'Live Monitor · Live Room Collection',
    desc: 'HTTP 轮询间隔、弹幕/WS/礼物/榜单/福袋/点赞开关与自愈超时',
    descEn: 'HTTP polling, danmaku/WS/gift/rank/lottery/like switches & self-healing',
  },
  record: {
    route: '/plugins/live.ops.suite?tab=recorder',
    toolName: '直播全能运维套件 · 自动录制切片',
    toolNameEn: 'Live Ops Suite · Auto Recording & Segments',
    desc: '自动开录、清晰度、分段时长、磁盘低水位保护与自动清理',
    descEn: 'Auto record, quality, segments, low-disk guard & retention cleanup',
  },
  collection: {
    route: '/content',
    toolName: '内容创作 · 用户批量采集',
    toolNameEn: 'Content Studio · Bulk User Collection',
    desc: '单用户最大采集作品数、分页大小、游标续采、本地去重与 UA',
    descEn: 'Max works per user, page size, cursor resume, dedupe & User-Agent',
  },
  ai: {
    route: '/interaction',
    toolName: '智能互动 · AI 助手 & 报告',
    toolNameEn: 'Smart Interaction · AI Assistant & Reports',
    desc: '模型预算、温度/超时、多模型兜底链、DeepSeek 会话池与定时分析',
    descEn: 'Budgets, temperature/timeouts, failover chain, DeepSeek pool & schedules',
  },
  im: {
    route: '/interaction',
    toolName: '智能互动 · 私信自动回复',
    toolNameEn: 'Smart Interaction · DM Auto-Reply',
    desc: '回复模式、频控限额、AI 人设与提示词、白名单、注入防护与演练模式',
    descEn: 'Reply mode, rate limits, persona/prompts, whitelist, guard & dry-run',
  },
  comment_ai: {
    route: '/plugins/douyin.engagement.suite?tab=comment',
    toolName: '抖音私域互动获客 · 评论 AI',
    toolNameEn: 'Douyin Engagement Suite · Comment AI',
    desc: '作品评论巡检频率、人设话术、楼中楼回复、人工审批与跳过词',
    descEn: 'Comment scan cadence, persona, nested replies, approval & skip keywords',
  },
  websearch: {
    route: '/interaction',
    toolName: '智能互动 · AI 助手联网搜索',
    toolNameEn: 'Smart Interaction · AI Web Search',
    desc: '搜索引擎源、地区偏好、结果条数、缓存、正文抓取与安全搜索',
    descEn: 'Search provider, region, max results, cache, page fetch & safe search',
  },
  plugins: {
    route: '/plugins',
    toolName: '插件功能 · 插件市场',
    toolNameEn: 'Plugins · Plugin Marketplace',
    desc: '市场/安装目录、AI 安全研判、子进程沙箱、钩子超时与重启退避',
    descEn: 'Market/install dirs, AI review, subprocess sandbox, hooks & restarts',
  },
  alerts: {
    route: '/admin/alerts',
    toolName: '监控告警',
    toolNameEn: 'Monitoring & Alerts',
    desc: '扫描窗口、Webhook 推送与弹幕/礼物/在线暴涨骤降触发阈值',
    descEn: 'Scan window, Webhook push & danmaku/gift/online anomaly thresholds',
  },
}

function pathMatches(path: string, prefixes: string[]): boolean {
  for (const p of prefixes) {
    if (path === p || path.startsWith(p)) return true
  }
  return false
}

export interface FilteredCategory {
  cat: SettingsPanelCategory
  /** 与 prefix 匹配的字段 (本页实际渲染/可改的)。 */
  fields: SettingsPanelField[]
  /** 分类字段是否被本页全覆盖 (全覆盖才提供"恢复默认")。 */
  full: boolean
}

export function filterCategories(
  categories: SettingsPanelCategory[],
  prefixes: string[],
): FilteredCategory[] {
  const out: FilteredCategory[] = []
  for (const cat of categories) {
    const all = cat.fields ?? []
    const fields = all.filter((f) => {
      // live.* 归 Live 页代理维护; 调用方不显式声明就跳过, 防止以后端新增分类误入各页。
      if (f.path.startsWith('live.') && !prefixes.includes('live.')) return false
      return pathMatches(f.path, prefixes)
    })
    if (fields.length === 0) continue
    out.push({ cat, fields, full: fields.length === all.length })
  }
  return out
}

// ---------------------------------------------------------------- 组件

export default function PageSettings(props: {
  /** 本页拥有的 settings 前缀, 例: ['room.', 'scheduler.']。 */
  prefixes: string[]
  /** 入口按钮文案, 缺省 "⚙️ 本页参数设置"。 */
  buttonLabel?: ReactNode
  /** 按钮样式，缺省 "ghost"。 */
  buttonKind?: BtnKind
  /** 弹层标题, 缺省 "本页设置"。 */
  title?: ReactNode
  /** 可选：保存或重置成功后通知父页面同步刷新。 */
  onSaved?: () => void
}) {
  useLang()
  const en = getLang() === 'en'
  const { isAdmin } = usePermissions()
  const { showDetails } = useViewMode()
  const prefixes = props.prefixes
  const pk = prefixes.join('|')
  const [open, setOpen] = useState(false)

  // enabled=false 时不发请求: 仅管理员且弹窗打开时才拉 panel。
  const panelQ = useQuery<SettingsPanelResp>(
    () => api.get<SettingsPanelResp>('/api/settings/panel'),
    [open, isAdmin],
    { enabled: open && isAdmin },
  )

  const [draft, setDraft] = useState<Record<string, SettingValue>>({})
  const [confirmPatch, setConfirmPatch] = useState<Dict | null>(null)
  const [resetCat, setResetCat] = useState<string | null>(null)
  const [save, setSave] = useState<{ busy: boolean; err: ApiError | null; rej: string[] }>({
    busy: false,
    err: null,
    rej: [],
  })
  const [verifyErr, setVerifyErr] = useState<ApiError | null>(null)
  const [verified, setVerified] = useState<{ revision: number | null; picked: [string, string][] } | null>(null)
  const reset = useReset()

  const groups = useMemo(
    () => filterCategories(panelQ.data?.categories ?? [], pk.split('|')),
    [panelQ.data, pk],
  )
  const serverValues = useMemo(() => {
    const m: Record<string, SettingValue> = {}
    for (const g of groups) for (const f of g.fields) m[f.path] = f.value
    return m
  }, [groups])

  // 与 Settings 页同策略: 面板刷新后, 与服务端一致的草稿自动丢弃, 不挂脏值。
  useEffect(() => {
    if (!panelQ.data) return
    setDraft((prev) => {
      const next: Record<string, SettingValue> = {}
      let changed = false
      for (const [k, v] of Object.entries(prev)) {
        if (JSON.stringify(serverValues[k]) !== JSON.stringify(v)) {
          next[k] = v
          changed = true
        }
      }
      return changed ? next : prev
    })
  }, [panelQ.data, serverValues])

  // 关弹窗 = 丢草稿 + 清反馈, 下次开是干净状态。
  useEffect(() => {
    if (!open) {
      setDraft({})
      setConfirmPatch(null)
      setSave({ busy: false, err: null, rej: [] })
      setVerifyErr(null)
      setVerified(null)
    }
  }, [open])

  if (!isAdmin) return null

  const changedPaths = Object.keys(draft).filter((p) => p in serverValues)
  const risky = riskyPathsOf(draft)

  const doSave = async (patch: Dict, confirm: boolean) => {
    setSave({ busy: true, err: null, rej: [] })
    setVerifyErr(null)
    try {
      const r = await patchSettings(patch, confirm)
      setConfirmPatch(null)
      if (r.rejections.length) {
        // HTTP 200 + 部分拒绝: 必须回读, 且不能当成功。
        setSave({ busy: false, err: null, rej: r.rejections })
        panelQ.reload()
        return
      }
      panelQ.reload()
      props.onSaved?.()
      // 回读 GET /api/settings 复核服务端真值, 避免 "200 却没生效" 被当成功。
      const paths = Object.keys(patch)
      try {
        const back = await api.get<{ revision?: number; values?: Record<string, Dict> }>(
          '/api/settings',
        )
        setVerified({ revision: back.revision ?? null, picked: pickPaths(back.values, paths) })
        setSave({ busy: false, err: null, rej: [] })
      } catch (e) {
        setSave({ busy: false, err: null, rej: [] })
        setVerifyErr(e instanceof ApiError ? e : new ApiError(0, String(e)))
      }
    } catch (e) {
      setSave({ busy: false, err: e instanceof ApiError ? e : new ApiError(0, String(e)), rej: [] })
    }
  }

  const commit = () => {
    if (!changedPaths.length || save.busy) return
    const patch: Dict = {}
    for (const p of changedPaths) patch[p] = draft[p]
    if (risky.length) setConfirmPatch(patch)
    else void doSave(patch, false)
  }

  const pendingStyle: CSSProperties = { marginTop: 8 }

  const defaultButtonContent = en ? '⚙️ Page Settings' : '⚙️ 本页参数设置'
  const buttonContent =
    props.buttonLabel !== undefined
      ? typeof props.buttonLabel === 'string' && /^[\u2699⚙]/.test(props.buttonLabel.trim())
        ? props.buttonLabel
        : (
            <>
              ⚙️ {props.buttonLabel}
            </>
          )
      : defaultButtonContent

  if (!isAdmin || !showDetails) return null

  return (
    <>
      <Button
        size="sm"
        kind={props.buttonKind ?? 'ghost'}
        onClick={() => setOpen(true)}
        title={t('setp.title')}
      >
        {buttonContent}
      </Button>

      <Modal
        open={open}
        title={props.title ?? t('setp.title')}
        onClose={() => {
          if (!save.busy) setOpen(false)
        }}
        width={900}
        footer={
          <>
            {changedPaths.length > 0 && (
              <>
                <strong>{t('set.pending', { n: changedPaths.length })}</strong>
                {risky.length > 0 && (
                  <Badge tone="bad">{t('set.risky_badge', { n: risky.length })}</Badge>
                )}
              </>
            )}
            <div style={{ flex: 1 }} />
            <Button
              kind="ghost"
              size="sm"
              onClick={() => setOpen(false)}
              disabled={save.busy}
            >
              {t('common.close')}
            </Button>
            <Button
              kind="ghost"
              size="sm"
              onClick={() => setDraft({})}
              disabled={save.busy || changedPaths.length === 0}
            >
              {t('set.btn.discard')}
            </Button>
            <Button
              kind="primary"
              size="sm"
              busy={save.busy}
              onClick={commit}
              disabled={changedPaths.length === 0}
            >
              {t('set.btn.save')}
            </Button>
          </>
        }
      >
        <div className="page-settings-scroll">
          <div className="muted hint" style={{ marginBottom: 8 }}>
            {t('setp.hint')}
            {' · '}
            {en
              ? 'Hover any ? icon beside a setting to see its exact effect.'
              : '将鼠标悬停在任意参数旁的 ? 图标上可查看具体修改作用。'}
            <br />
            <Mono>{t('setp.prefixShown', { list: pk || '—' })}</Mono>
          </div>

          {panelQ.error ? (
            <ErrorBox error={panelQ.error} onRetry={panelQ.reload} />
          ) : panelQ.loading && !panelQ.data ? (
            <div className="state muted">{t('set.loading')}</div>
          ) : groups.length === 0 ? (
            <div className="state">
              <div className="muted">{t('setp.empty')}</div>
              <div className="hint">
                <Link to="/admin/settings">{t('setp.emptyHint')}</Link>
              </div>
            </div>
          ) : (
            <>
              {save.err && (
                <ErrorBox error={save.err} onRetry={() => setSave((s) => ({ ...s, err: null }))} />
              )}
              {save.rej.length > 0 && (
                <div className="errbox" role="alert" style={pendingStyle}>
                  <div className="errbox-hd">
                    <strong>{t('set.rejected_title')}</strong>
                  </div>
                  <ul>
                    {save.rej.map((r, i) => (
                      <li key={i}>{r}</li>
                    ))}
                  </ul>
                </div>
              )}
              {verifyErr && (
                <div>
                  <ErrorBox
                    error={verifyErr}
                    onRetry={() => {
                      setVerifyErr(null)
                      panelQ.reload()
                    }}
                  />
                  <div className="muted hint">{t('set.verify_read_failed_hint')}</div>
                </div>
              )}
              {verified && (
                <div className="hstack" style={{ marginBottom: 8 }}>
                  <Badge tone="ok">
                    {t('set.saved_verified', { revision: verified.revision ?? '—' })}
                  </Badge>
                  {verified.picked.slice(0, 6).map(([p, v]) => (
                    <Badge key={p} tone="neutral">
                      {p} = {v}
                    </Badge>
                  ))}
                </div>
              )}

              {groups.map((g) => (
                <GroupCard
                  key={g.cat.key}
                  group={g}
                  draft={draft}
                  setDraft={setDraft}
                  onReset={
                    g.full
                      ? () => {
                          setResetCat(g.cat.key)
                          reset.clear()
                        }
                      : undefined
                  }
                  resetting={reset.busy}
                />
              ))}
            </>
          )}
        </div>
      </Modal>

      <Confirm
        open={!!confirmPatch}
        danger={risky.length > 0}
        busy={save.busy}
        title={t('set.confirm.title')}
        confirmLabel={t('set.confirm.confirm_label')}
        onCancel={() => setConfirmPatch(null)}
        onConfirm={() => confirmPatch && void doSave(confirmPatch, true)}
        body={
          <>
            <p>
              {t('set.confirm.body', { n: risky.length })} <Mono>confirm=true</Mono>{' '}
              {t('set.confirm.by')}:
            </p>
            <ul>
              {risky.map((r) => (
                <li key={r.path}>
                  <Mono>{r.path}</Mono> → <strong>{String(draft[r.path])}</strong>: {r.effect}
                </li>
              ))}
            </ul>
            <p className="muted hint">
              {t('set.confirm.others', { n: changedPaths.length - risky.length })}
            </p>
          </>
        }
      />

      <ResetDialog
        cat={resetCat}
        busy={reset.busy}
        error={reset.err}
        onCancel={() => {
          setResetCat(null)
          reset.clear()
        }}
        onConfirm={() => {
          if (!resetCat) return
          void reset.run(resetCat).then((r) => {
            if (r) {
              setResetCat(null)
              setVerified(null)
              panelQ.reload()
              props.onSaved?.()
            }
          })
        }}
      />
    </>
  )
}

/** 单个分类的精简卡: 只列 prefix 命中的字段; full 时提供恢复默认。 */
function GroupCard(props: {
  group: FilteredCategory
  draft: Record<string, SettingValue>
  setDraft: React.Dispatch<React.SetStateAction<Record<string, SettingValue>>>
  onReset?: () => void
  resetting: boolean
}) {
  const { cat } = props.group
  const en = getLang() === 'en'
  const label = (en ? (cat.label_en ?? cat.label) : cat.label) || cat.key
  const desc = en ? (cat.desc_en ?? cat.desc) : cat.desc
  const dirty = props.group.fields.filter((f) => f.path in props.draft).length
  return (
    <div
      className="settings-group-card"
      style={{
        border: '1px solid var(--line)',
        borderRadius: 'var(--radius)',
        padding: 12,
        marginBottom: 10,
      }}
    >
      <div className="hstack" style={{ marginBottom: 8 }}>
        <strong>{label}</strong>
        {desc ? <span className="muted hint">{desc}</span> : null}
        {dirty > 0 && <Badge tone="warn">{t('set.pending', { n: dirty })}</Badge>}
        <div style={{ flex: 1 }} />
        {props.onReset && (
          <Button size="sm" kind="ghost" busy={props.resetting} onClick={props.onReset}>
            {t('common.reset')}
          </Button>
        )}
      </div>
      <div className="form-grid">
        {props.group.fields.map((f) => {
          const wide = f.type === 'text' || kindOf(f) === 'list' || isWideText(f.value)
          return (
            <div key={f.path} className={wide ? 'full' : undefined}>
              <FieldEditor
                field={f}
                value={f.path in props.draft ? props.draft[f.path] : f.value}
                onChange={(v) => props.setDraft((p) => ({ ...p, [f.path]: v }))}
              />
            </div>
          )
        })}
      </div>
      {!props.group.full && <div className="muted hint">{t('setp.resetPartial')}</div>}
    </div>
  )
}

/** 分类恢复默认 (POST /api/settings/reset/{cat}), 与 Settings 页同语义。 */
function useReset() {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<ApiError | null>(null)
  const run = async (cat: string) => {
    setBusy(true)
    setErr(null)
    try {
      const r = await api.post<{ ok?: boolean; error?: string }>(
        `/api/settings/reset/${encodeURIComponent(cat)}`,
      )
      if (r.ok === false)
        throw new ApiError(200, r.error ?? t('set.reset_failed'), [r.error ?? 'unknown'])
      return r
    } catch (e) {
      setErr(e instanceof ApiError ? e : new ApiError(0, String(e)))
      return undefined
    } finally {
      setBusy(false)
    }
  }
  return { busy, err, run, clear: () => setErr(null) }
}
