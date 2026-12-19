// 系统设置工作台（4 顶层工作区 + 参数双栏主从 + 全量 177 项瞬时搜索）：
//   Tab 1 (?section=safety)  : 🛡️ 安全与总控 — 精简 2×2 总控开关 + 折叠底层闸门 + 紧凑鉴权 Token 条
//   Tab 2 (?section=params)  : ⚙️ 参数配置  — 全局瞬时搜索 + 左栏分类导航(核心 4 + 业务 9) + 右栏原地编辑 + 粘底保存条
//   Tab 3 (?section=llm)     : 🧠 模型与密钥 — 仅激活时挂载 LlmSection（避免后台无效轮询）
//   Tab 4 (?section=runtime) : 📊 运行监控  — 仅激活时挂载 RuntimeSection（避免后台无效轮询）
//
// 后端契约:
//   GET  /api/settings/panel             -> {revision, categories:[{key,label,desc,fields:[...]}], danger_flags}
//   GET  /api/settings                   -> {revision, values:{cat:{key:val}}}
//   PATCH /api/settings                  -> body {patch:{path:val}, confirm:bool}; 恒 HTTP 200, 逐条检查 results[]
//   POST /api/settings/reset/{category}  -> {ok, category, reset_to}

import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ApiError, api, useQuery } from '../api'
import { usePageActive } from '../app/PageActivityContext'
import SecuritySwitches, {
  HIGH_RISK,
  patchSettings,
  riskOf,
  riskyPathsOf,
} from '../components/SecuritySwitches'
import type {
  SettingsPanelCategory,
  SettingsPanelField,
  SettingsPanelResp,
} from '../components/SecuritySwitches'
import {
  CategoryCard,
  FieldEditor,
  ResetDialog,
  SettingHelpTip,
  isWideText,
} from '../components/settings/CategoryPanels'
import { LlmSection } from '../components/settings/LlmSection'
import { DOMAIN_META, DOMAIN_ROUTES } from '../components/settings/PageSettings'
import { RuntimeSection } from '../components/settings/RuntimeSection'
import { TokenSection } from '../components/settings/TokenSection'
import {
  FIELD_HINTS,
  FIELD_HINTS_EN,
  FIELD_LABELS,
  FIELD_LABELS_EN,
  fieldLabel,
  fieldTooltip,
  kindOf,
  pickPaths,
} from '../components/settings/shared'
import type { Dict, SettingValue } from '../components/settings/shared'
import { toast } from '../components/Toast'
import { Badge, Button, Card, Confirm, ErrorBox, Field, Mono, Page, Stack } from '../components/ui'
import { getLang, t, useLang } from '../i18n'
import '../styles/ops.css'

type SectionKey = 'safety' | 'params' | 'llm' | 'runtime'
const VALID_SECTIONS = new Set<SectionKey>(['safety', 'params', 'llm', 'runtime'])

/** 核心系统基础设施分类（4 类）。 */
const CORE_CATEGORY_ORDER = ['security', 'scheduler', 'retention', 'guest'] as const
const CORE_CATEGORY_SET = new Set<string>(CORE_CATEGORY_ORDER)

/** 业务工具域分类（9 类）。 */
const BUSINESS_CATEGORY_ORDER = [
  'room',
  'record',
  'collection',
  'ai',
  'im',
  'comment_ai',
  'websearch',
  'plugins',
  'alerts',
] as const

export default function Settings() {
  useLang()
  const pageActive = usePageActive()
  const en = getLang() === 'en'
  const [searchParams, setSearchParams] = useSearchParams()

  const rawSection = searchParams.get('section')
  const [section, setSectionState] = useState<SectionKey>(() =>
    rawSection && VALID_SECTIONS.has(rawSection as SectionKey)
      ? (rawSection as SectionKey)
      : 'safety',
  )

  useEffect(() => {
    if (!pageActive) return
    if (rawSection && VALID_SECTIONS.has(rawSection as SectionKey)) {
      setSectionState(rawSection as SectionKey)
    }
  }, [rawSection, pageActive])

  const setSection = (nextSection: SectionKey) => {
    setSectionState(nextSection)
    if (!pageActive) return
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        next.set('section', nextSection)
        return next
      },
      { replace: true },
    )
  }

  const panelQ = useQuery<SettingsPanelResp>(
    () => api.get<SettingsPanelResp>('/api/settings/panel'),
    [],
  )
  const [selectedCat, setSelectedCat] = useState('security')
  const [search, setSearch] = useState('')
  const [draft, setDraft] = useState<Record<string, SettingValue>>({})
  const [confirmPatch, setConfirmPatch] = useState<Dict | null>(null)
  const [resetCat, setResetCat] = useState<string | null>(null)
  const [save, setSave] = useState<{ busy: boolean; err: ApiError | null; rej: string[] }>({
    busy: false,
    err: null,
    rej: [],
  })
  const [verifyErr, setVerifyErr] = useState<ApiError | null>(null)
  const [verified, setVerified] = useState<{
    revision: number | null
    picked: [string, string][]
  } | null>(null)
  const reset = useReset()

  const categories = panelQ.data?.categories ?? []

  // 核心 4 类
  const coreCategories = useMemo(() => {
    const byKey = new Map(categories.map((c) => [c.key, c]))
    const ordered: SettingsPanelCategory[] = []
    for (const k of CORE_CATEGORY_ORDER) {
      const c = byKey.get(k)
      if (c) ordered.push(c)
    }
    return ordered
  }, [categories])

  // 业务工具 9 类（含任何未来后端新增的非核心分类）
  const businessCategories = useMemo(() => {
    const byKey = new Map(categories.map((c) => [c.key, c]))
    const ordered: SettingsPanelCategory[] = []
    const seen = new Set<string>()
    for (const k of BUSINESS_CATEGORY_ORDER) {
      const c = byKey.get(k)
      if (c) {
        ordered.push(c)
        seen.add(k)
      }
    }
    for (const c of categories) {
      if (!CORE_CATEGORY_SET.has(c.key) && !seen.has(c.key)) {
        ordered.push(c)
      }
    }
    return ordered
  }, [categories])

  const allOrderedCategories = useMemo(
    () => [...coreCategories, ...businessCategories],
    [coreCategories, businessCategories],
  )

  const totalFieldCount = useMemo(
    () => allOrderedCategories.reduce((acc, c) => acc + (c.fields?.length ?? 0), 0),
    [allOrderedCategories],
  )

  const serverValues = useMemo(() => {
    const m: Record<string, SettingValue> = {}
    for (const c of categories) for (const f of c.fields ?? []) m[f.path] = f.value
    return m
  }, [categories])

  // 面板刷新后丢弃已与服务端一致的草稿值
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

  const activeCatKey = useMemo(() => {
    if (selectedCat && allOrderedCategories.some((c) => c.key === selectedCat)) return selectedCat
    return allOrderedCategories[0]?.key || ''
  }, [selectedCat, allOrderedCategories])

  const activeCategory = useMemo(
    () => allOrderedCategories.find((c) => c.key === activeCatKey),
    [allOrderedCategories, activeCatKey],
  )

  // 全局瞬时搜索（支持中文名 / 英文名 / 配置路径 / 悬浮说明 / 分类名，多关键词空格 AND 匹配）
  const searchQuery = search.trim().toLowerCase()
  const searchResults = useMemo(() => {
    if (!searchQuery) return []
    const tokens = searchQuery.split(/\s+/).filter(Boolean)
    const groups: { cat: SettingsPanelCategory; fields: SettingsPanelField[] }[] = []
    for (const cat of allOrderedCategories) {
      const catHay = `${cat.key} ${cat.label ?? ''} ${cat.label_en ?? ''}`.toLowerCase()
      const matched = (cat.fields ?? []).filter((f) => {
        const hay = [
          catHay,
          f.path,
          f.key,
          FIELD_LABELS[f.path] ?? '',
          FIELD_LABELS_EN[f.path] ?? '',
          FIELD_HINTS[f.path] ?? '',
          FIELD_HINTS_EN[f.path] ?? '',
        ]
          .join(' ')
          .toLowerCase()
        return tokens.every((tk) => hay.includes(tk))
      })
      if (matched.length > 0) {
        groups.push({ cat, fields: matched })
      }
    }
    return groups
  }, [allOrderedCategories, searchQuery])

  const searchHitCount = useMemo(
    () => searchResults.reduce((acc, g) => acc + g.fields.length, 0),
    [searchResults],
  )

  const changedPaths = Object.keys(draft).filter((p) => p in serverValues)
  const risky = riskyPathsOf(draft)
  const flags = panelQ.data?.danger_flags ?? {}

  const doSave = async (patch: Dict, confirm: boolean) => {
    setSave({ busy: true, err: null, rej: [] })
    setVerifyErr(null)
    try {
      const r = await patchSettings(patch, confirm)
      setConfirmPatch(null)
      if (r.rejections.length) {
        setSave({ busy: false, err: null, rej: r.rejections })
        toast.error(r.rejections[0])
        panelQ.reload()
        return
      }
      panelQ.reload()
      const paths = Object.keys(patch)
      try {
        const back = await api.get<{ revision?: number; values?: Record<string, Dict> }>(
          '/api/settings',
        )
        setVerified({ revision: back.revision ?? null, picked: pickPaths(back.values, paths) })
        setSave({ busy: false, err: null, rej: [] })
        toast.success(
          en
            ? `Saved & verified ${paths.length} setting(s) (rev ${back.revision ?? '—'})`
            : t('liveStd.k0159', { v0: paths.length, v1: back.revision ?? '—' }),
        )
      } catch (e) {
        setSave({ busy: false, err: null, rej: [] })
        setVerifyErr(e instanceof ApiError ? e : new ApiError(0, String(e)))
      }
    } catch (e) {
      const apiErr = e instanceof ApiError ? e : new ApiError(0, String(e))
      setSave({ busy: false, err: apiErr, rej: [] })
      toast.error(apiErr.message)
    }
  }

  const commit = () => {
    if (!changedPaths.length || save.busy) return
    const patch: Dict = {}
    for (const p of changedPaths) patch[p] = draft[p]
    if (risky.length) setConfirmPatch(patch)
    else void doSave(patch, false)
  }

  const booleans: Record<string, boolean | undefined> = {}
  for (const d of HIGH_RISK) booleans[d.path] = serverValues[d.path] as boolean | undefined

  const catLabel = (c: SettingsPanelCategory) => (en ? (c.label_en ?? c.label) : c.label) || c.key

  const toolLinkFor = (catKey: string) => {
    const route = DOMAIN_ROUTES[catKey] ?? DOMAIN_META[catKey]?.route
    if (!route || route === '/admin/settings') return null
    const meta = DOMAIN_META[catKey]
    const label =
      catKey === 'guest'
        ? (t('liveStd.k0158'))
        : (en ? `Open ${meta?.toolName ?? 'Tool Page'} →` : t('liveStd.k0157'))
    return { route, label, toolName: meta?.toolName ?? route }
  }

  const workspaceTabs: { key: SectionKey; icon: string; label: string; count?: number }[] = [
    { key: 'safety', icon: '🛡️', label: t('liveStd.k0156') },
    {
      key: 'params',
      icon: '⚙️',
      label: t('liveStd.k0155'),
      count: changedPaths.length > 0 ? changedPaths.length : undefined,
    },
    { key: 'llm', icon: '🧠', label: t('liveStd.k0154') },
    { key: 'runtime', icon: '📊', label: t('liveStd.k0153') },
  ]

  const renderNavGroup = (title: string, list: SettingsPanelCategory[], showJump: boolean) => (
    <div className="set-nav-group">
      <div className="set-nav-group-label">{title}</div>
      {list.map((c) => {
        const active = c.key === activeCatKey
        const dirty = (c.fields ?? []).some((f) => f.path in draft)
        const jump = showJump ? toolLinkFor(c.key) : null
        return (
          <div key={c.key} className={'set-nav-row' + (active ? ' is-active' : '')}>
            <button
              type="button"
              className="set-nav-btn"
              onClick={() => setSelectedCat(c.key)}
            >
              <span className="set-nav-btn-left">
                {dirty && <span className="set-nav-dirty" title={t('liveStd.k0152')} />}
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{catLabel(c)}</span>
              </span>
              <span className="set-nav-count">{(c.fields ?? []).length}</span>
            </button>
            {jump && (
              <Link
                to={jump.route}
                className="set-nav-jump"
                title={en ? `Jump to ${jump.toolName}` : t('liveStd.k0151', { v0: jump.toolName })}
                aria-label={jump.toolName}
              >
                ↗
              </Link>
            )}
          </div>
        )
      })}
    </div>
  )

  const renderSettingField = (f: SettingsPanelField) => {
    if (riskOf(f.path)) {
      const hint = fieldTooltip(f.path)
      return (
        <Field
          label={
            <span className="setting-label-row">
              <span>{fieldLabel(f.path, f.key)}</span>
              <SettingHelpTip field={f} hint={hint} />
            </span>
          }
          danger={f.danger}
        >
          <div className="muted hint" style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span>
              {t('liveStd.k0150')}
            </span>
            <Button size="sm" kind="default" onClick={() => setSection('safety')}>
              {t('liveStd.k0149')}
            </Button>
          </div>
        </Field>
      )
    }
    return (
      <FieldEditor
        field={f}
        value={f.path in draft ? draft[f.path] : f.value}
        onChange={(v) => setDraft((p) => ({ ...p, [f.path]: v }))}
      />
    )
  }

  return (
    <Page
      className="settings-page-scope"
      title={t('set.title')}
      desc={
        t('liveStd.k0148')
      }
      actions={
        <div className="hstack" style={{ gap: 8 }}>
          <Badge tone="neutral">revision {panelQ.data?.revision ?? '—'}</Badge>
          {changedPaths.length > 0 && (
            <Badge tone="warn">{t('set.pending', { n: changedPaths.length })}</Badge>
          )}
          <Button size="sm" kind="default" busy={panelQ.loading} onClick={panelQ.reload}>
            {t('common.refresh')}
          </Button>
        </div>
      }
    >
      <style>{`
        .settings-page-scope .card-actions .btn-ghost,
        .settings-page-scope .set-token-bar-actions .btn-ghost {
          border-color: var(--line);
          background: var(--bg3);
          color: var(--fg);
        }
        .settings-page-scope .card-actions .btn-ghost:hover:not(:disabled),
        .settings-page-scope .set-token-bar-actions .btn-ghost:hover:not(:disabled) {
          border-color: var(--line-strong);
          background: var(--bg4);
        }
        .settings-runtime-scope .row {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
          align-items: stretch;
        }
        .settings-runtime-scope .row > .tile {
          height: 100%;
        }
      `}</style>
      <Stack>
        {/* 顶层 4 工作区标签栏（URL 同步 ?section=...） */}
        <nav className="set-workspace-tabs" role="tablist" aria-label={t('set.title')}>
          {workspaceTabs.map((item) => (
            <button
              key={item.key}
              type="button"
              role="tab"
              aria-selected={section === item.key}
              className={'set-ws-tab' + (section === item.key ? ' is-active' : '')}
              onClick={() => setSection(item.key)}
            >
              <span>{item.icon}</span>
              <span>{item.label}</span>
              {item.count !== undefined && (
                <span className="set-ws-tab-badge">{item.count}</span>
              )}
            </button>
          ))}
        </nav>

        {/* ==================== Tab 1: 安全与总控 ==================== */}
        {section === 'safety' && (
          <Stack>
            {panelQ.error ? (
              <>
                <TokenSection forceExpanded onTokenChanged={panelQ.reload} />
                <ErrorBox error={panelQ.error} onRetry={panelQ.reload} />
              </>
            ) : panelQ.loading && !panelQ.data ? (
              <Card title={t('liveStd.k0147')}>
                <div className="state muted">{t('set.loading')}</div>
              </Card>
            ) : (
              <>
                <SecuritySwitches
                  loading={panelQ.loading}
                  error={null}
                  onRetry={panelQ.reload}
                  values={booleans}
                  panel={panelQ.data}
                  allValues={serverValues}
                  allowOrderSwitch={booleans['security.allow_order']}
                  orderReady={flags.allow_order as boolean | undefined}
                  onApplied={() => {
                    setVerified(null)
                    panelQ.reload()
                  }}
                />
                <TokenSection onTokenChanged={panelQ.reload} />
              </>
            )}
          </Stack>
        )}

        {/* ==================== Tab 2: 参数配置 ==================== */}
        {section === 'params' && (
          <Stack>
            {panelQ.error ? (
              <>
                <TokenSection forceExpanded onTokenChanged={panelQ.reload} />
                <ErrorBox error={panelQ.error} onRetry={panelQ.reload} />
              </>
            ) : !panelQ.data ? (
              <Card title={t('set.title')}>
                <div className="state muted">{t('set.loading')}</div>
              </Card>
            ) : (
              <>
                {/* 保存反馈条 */}
                {save.err && (
                  <ErrorBox
                    error={save.err}
                    onRetry={() => setSave((s) => ({ ...s, err: null }))}
                  />
                )}
                {save.rej.length > 0 && (
                  <div className="errbox" role="alert">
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
                  <div className="hstack" style={{ gap: 6, flexWrap: 'wrap' }}>
                    <Badge tone="ok">
                      {t('set.saved_verified', { revision: verified.revision ?? '—' })}
                    </Badge>
                    {verified.picked.map(([p, v]) => (
                      <Badge key={p} tone="neutral">
                        {p} = {v}
                      </Badge>
                    ))}
                  </div>
                )}

                {/* 全局瞬时搜索框 */}
                <div className="set-search-wrap">
                  <span className="set-search-icon" aria-hidden>
                    🔍
                  </span>
                  <input
                    type="text"
                    className="set-search-input"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder={
                      en
                        ? `Search all ${totalFieldCount || 177} parameters (Chinese/English label or path, e.g. qps, dry_run, record)...`
                        : t('liveStd.k0146', { v0: totalFieldCount || 177 })
                    }
                  />
                  {searchQuery && (
                    <>
                      <Badge tone={searchHitCount > 0 ? 'info' : 'warn'}>
                        {en ? `${searchHitCount} hits` : t('liveStd.k0145', { v0: searchHitCount })}
                      </Badge>
                      <button
                        type="button"
                        className="set-search-clear"
                        aria-label={t('liveStd.k0142')}
                        onClick={() => setSearch('')}
                      >
                        ×
                      </button>
                    </>
                  )}
                </div>

                {/* 搜索模式：跨全部 13 类按分类分组原地编辑 */}
                {searchQuery ? (
                  searchResults.length === 0 ? (
                    <div className="set-search-empty">
                      <strong>
                        {en
                          ? `No parameters match "${search.trim()}"`
                          : t('liveStd.k0144', { v0: search.trim() })}
                      </strong>
                      <span className="muted hint">
                        {t('liveStd.k0143')}
                      </span>
                      <Button size="sm" kind="default" onClick={() => setSearch('')}>
                        {t('liveStd.k0142')}
                      </Button>
                    </div>
                  ) : (
                    <div className="set-search-groups">
                      {searchResults.map(({ cat, fields }) => {
                        const link = toolLinkFor(cat.key)
                        return (
                          <Card
                            key={cat.key}
                            className="settings-card"
                            title={
                              <span className="hstack" style={{ gap: 8 }}>
                                <span>{catLabel(cat)}</span>
                                <Badge tone="info">
                                  {en ? `${fields.length} matched` : t('liveStd.k0141', { v0: fields.length })}
                                </Badge>
                              </span>
                            }
                            subtitle={en ? (cat.desc_en ?? cat.desc) : cat.desc}
                            actions={
                              <div className="hstack" style={{ gap: 6 }}>
                                {link && (
                                  <Link className="set-tool-pill" to={link.route}>
                                    {link.label}
                                  </Link>
                                )}
                                <Button
                                  size="sm"
                                  kind="default"
                                  onClick={() => {
                                    setSelectedCat(cat.key)
                                    setSearch('')
                                  }}
                                >
                                  {t('liveStd.k0140')}
                                </Button>
                              </div>
                            }
                          >
                            <div className="form-grid">
                              {fields.map((f) => {
                                const wide =
                                  f.type === 'text' ||
                                  kindOf(f) === 'list' ||
                                  isWideText(f.value)
                                return (
                                  <div key={f.path} className={wide ? 'full' : undefined}>
                                    {renderSettingField(f)}
                                  </div>
                                )
                              })}
                            </div>
                          </Card>
                        )
                      })}
                    </div>
                  )
                ) : (
                  /* 默认模式：2 栏主从布局（左栏核心 4 + 业务 9，右栏选中分类详情） */
                  <div className="set-master-detail">
                    <aside className="set-nav-rail" aria-label={t('liveStd.k0139')}>
                      {renderNavGroup(
                        en
                          ? `Core Infrastructure (${coreCategories.length})`
                          : t('liveStd.k0138', { v0: coreCategories.length }),
                        coreCategories,
                        false,
                      )}
                      {renderNavGroup(
                        en
                          ? `Business Tool Domains (${businessCategories.length})`
                          : t('liveStd.k0137', { v0: businessCategories.length }),
                        businessCategories,
                        true,
                      )}
                    </aside>

                    <div className="set-detail-pane">
                      {activeCategory ? (
                        (activeCategory.fields ?? []).some((f) => Boolean(riskOf(f.path))) ? (
                          (() => {
                            const dirtyCount = (activeCategory.fields ?? []).filter((f) => f.path in draft).length
                            const link = toolLinkFor(activeCategory.key)
                            return (
                              <Card
                                className="settings-card"
                                title={catLabel(activeCategory)}
                                subtitle={en ? (activeCategory.desc_en ?? activeCategory.desc) : activeCategory.desc}
                                actions={
                                  <>
                                    {link && (
                                      <Link className="set-tool-pill" to={link.route}>
                                        {link.label}
                                      </Link>
                                    )}
                                    {dirtyCount > 0 && (
                                      <Badge tone="warn">{t('set.pending', { n: dirtyCount })}</Badge>
                                    )}
                                    <Button
                                      size="sm"
                                      kind="default"
                                      busy={reset.busy}
                                      onClick={() => setResetCat(activeCategory.key)}
                                    >
                                      {t('common.reset')}
                                    </Button>
                                  </>
                                }
                              >
                                <div className="form-grid">
                                  {(activeCategory.fields ?? []).map((f) => {
                                    const wide =
                                      f.type === 'text' ||
                                      kindOf(f) === 'list' ||
                                      isWideText(f.value) ||
                                      Boolean(riskOf(f.path))
                                    return (
                                      <div key={f.path} className={wide ? 'full' : undefined}>
                                        {renderSettingField(f)}
                                      </div>
                                    )
                                  })}
                                </div>
                              </Card>
                            )
                          })()
                        ) : (
                          <CategoryCard
                            cat={activeCategory}
                            draft={draft}
                            setDraft={setDraft}
                            onReset={() => setResetCat(activeCategory.key)}
                            resetting={reset.busy}
                            extraActions={(() => {
                              const link = toolLinkFor(activeCategory.key)
                              return link ? (
                                <Link className="set-tool-pill" to={link.route}>
                                  {link.label}
                                </Link>
                              ) : undefined
                            })()}
                          />
                        )
                      ) : (
                        <div className="muted">{t('set.no_categories')}</div>
                      )}
                    </div>
                  </div>
                )}

                {/* 粘底保存/放弃操作条 */}
                {changedPaths.length > 0 && (
                  <div className="set-sticky-save">
                    <strong>{t('set.pending', { n: changedPaths.length })}</strong>
                    <span className="muted hint">
                      {changedPaths.slice(0, 5).join(' · ')}
                      {changedPaths.length > 5 ? ' …' : ''}
                    </span>
                    {risky.length > 0 && (
                      <Badge tone="bad">{t('set.risky_badge', { n: risky.length })}</Badge>
                    )}
                    <div style={{ flex: 1 }} />
                    <Button
                      kind="default"
                      size="sm"
                      onClick={() => setDraft({})}
                      disabled={save.busy}
                    >
                      {t('set.btn.discard')}
                    </Button>
                    <Button kind="primary" size="sm" busy={save.busy} onClick={commit}>
                      {t('set.btn.save')}
                    </Button>
                  </div>
                )}
              </>
            )}
          </Stack>
        )}

        {/* ==================== Tab 3: 模型与密钥（按需挂载） ==================== */}
        {section === 'llm' && <LlmSection />}

        {/* ==================== Tab 4: 运行监控（按需挂载） ==================== */}
        {section === 'runtime' && (
          <div className="settings-runtime-scope">
            <RuntimeSection />
          </div>
        )}

        {/* 高危参数保存二次确认弹窗 */}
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

        {/* 分类恢复默认弹窗 */}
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
                toast.success(
                  en
                    ? `Category "${resetCat}" reset to defaults`
                    : t('liveStd.k0136', { v0: resetCat }),
                )
                setResetCat(null)
                setVerified(null)
                panelQ.reload()
              }
            })
          }}
        />
      </Stack>
    </Page>
  )
}

/** 分类的"恢复默认"走独立状态, 与保存状态互不干扰。 */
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
        throw new ApiError(200, r.error ?? t('set.reset_failed'), [
          r.error ?? t('set.unknown_error'),
        ])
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
