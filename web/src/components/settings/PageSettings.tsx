// 需求② (R2): 全局设置分配到各功能 tab —— 功能页内"本页设置"弹层。
//
// 每个功能页用 <PageSettings prefixes={[...]} /> 挂一个入口按钮;
// 弹层里只渲染与该页 prefix 匹配的设置项, 读写全部复用现有端点 (不造新协议):
//   GET  /api/settings/panel            -> {revision, categories, danger_flags}
//   PATCH /api/settings {patch,confirm} -> 保存 (高危路径沿用 SecuritySwitches 的确认流程)
//   POST /api/settings/reset/{category}  -> 恢复默认 (仅整分类全部被本页覆盖时才提供按钮,
//                                           否则会被本页看不到的字段一起重置)
//   GET  /api/settings                   -> 保存后回读复核
//
// prefix 匹配: path === p 或 path.startsWith(p)。所以
//   'room.'      只命中 room.*      'ai.schedule' 命中 ai.schedule_* (含 schedule_enabled/_task/...)
// 保存语义与 Settings 页完全一致: PATCH 恒 HTTP 200, 拒绝在 results[].ok/.error, 必须回读。
// live.* 域的数据归 Live 页 (另一代理) 维护, 这里默认不显示——除非调用方显式传入 'live.' 前缀。
// 真正的高危开关 (security.allow_write 等 danger 字段) 仍跳转去设置页的安全开关区, 不在此双轨提交。

import { Link } from 'react-router-dom'
import { useEffect, useMemo, useState } from 'react'
import type { CSSProperties, ReactNode } from 'react'
import { ApiError, api, useQuery } from '../../api'
import { getLang, t } from '../../i18n'
import { patchSettings, riskyPathsOf } from '../SecuritySwitches'
import type { SettingsPanelResp } from '../SecuritySwitches'
import { Badge, Button, Confirm, ErrorBox, Modal, Mono } from '../ui'
import { FieldEditor, ResetDialog } from './CategoryPanels'
import type { SettingsPanelCategory, SettingsPanelField } from '../SecuritySwitches'
import { pickPaths } from './shared'
import type { Dict, SettingValue } from './shared'
import { usePermissions } from '../../hooks/usePermissions'

/**
 * backend settings 分类 -> 所属页面路由 (设置页概览的"前往页面"跳转用)。
 * security.* 的开关就在设置页本体, 所以指回 /settings (UI 上会显示为"留在本页")。
 */
export const DOMAIN_ROUTES: Record<string, string> = {
  scheduler: '/rooms',
  room: '/rooms',
  collection: '/user',
  retention: '/library',
  ai: '/assistant',
  im: '/im',
  comment_ai: '/comment-ai',
  websearch: '/assistant',
  plugins: '/plugins',
  security: '/settings',
  alerts: '/alerts',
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
  /** 入口按钮文案, 缺省 "设置"。 */
  buttonLabel?: ReactNode
  /** 弹层标题, 缺省 "本页设置"。 */
  title?: ReactNode
}) {
  const { isAdmin } = usePermissions()
  const prefixes = props.prefixes
  const pk = prefixes.join('|')
  const [open, setOpen] = useState(false)

  if (!isAdmin) return null
  // enabled=false 时不发请求: 弹窗开着才拉 panel。
  const panelQ = useQuery<SettingsPanelResp>(
    () => api.get<SettingsPanelResp>('/api/settings/panel'),
    [open],
    { enabled: open },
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
    // eslint-disable-next-line react-hooks/exhaustive-deps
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
    // eslint-disable-next-line react-hooks/exhaustive-deps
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

  return (
    <>
      <Button
        size="sm"
        kind="ghost"
        onClick={() => setOpen(true)}
        title={t('setp.title')}
      >
        ⚙ {props.buttonLabel ?? t('setp.button')}
      </Button>

      <Modal
        open={open}
        title={props.title ?? t('setp.title')}
        onClose={() => {
          if (!save.busy) setOpen(false)
        }}
        width={880}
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
        <div style={{ maxHeight: '62vh', overflowY: 'auto' }}>
          <div className="muted hint" style={{ marginBottom: 8 }}>
            {t('setp.hint')}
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
                <Link to="/settings">{t('setp.emptyHint')}</Link>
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
      style={{
        border: '1px solid var(--line)',
        borderRadius: 'var(--radius)',
        padding: 10,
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
          return (
            <div key={f.path}>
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
