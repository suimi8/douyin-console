// 设置页外壳: 拉 panel、汇总草稿、一次 PATCH 提交、接安全开关与 LLM/运行时分区。
//
//   GET  /api/settings/panel -> {revision, categories:[{key,label,desc,fields:[...]}], danger_flags}
//        field = {path,key,value,type,min,max,danger}
//   GET  /api/settings       -> {revision, values:{cat:{key:val}}}
//   PATCH /api/settings      body {patch:{path:val}, confirm:bool}
//        恒 HTTP 200; 生效情况在 results[].ok / .error 里, 必须逐条检查。
//   POST /api/settings/reset/{category} -> {ok, category, reset_to}
//
// R2 (2026-10-21): 页面改为"门户概览 + 分级编辑"。
//   顶部 DomainPortal 列出每个设置域 -> 一键「前往页面」跳到该功能页 (各页内有 PageSettings 弹层),
//   或「本页编辑」直达下方对应分类 tab (保留旧的全量编辑能力, 不删任何表单)。
//   域 -> 页面路由表在 components/settings/PageSettings.tsx 的 DOMAIN_ROUTES。

import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { ApiError, api, useQuery } from '../api'
import { getLang, t, useLang } from '../i18n'
import SecuritySwitches, {
  HIGH_RISK,
  patchSettings,
  riskyPathsOf,
} from '../components/SecuritySwitches'
import type { SettingsPanelCategory, SettingsPanelResp } from '../components/SecuritySwitches'
import { Badge, Button, Card, Confirm, ErrorBox, Grid, Mono, Page, Stack, Tabs } from '../components/ui'
import { CategoryCard, ResetDialog } from '../components/settings/CategoryPanels'
import { DOMAIN_ROUTES } from '../components/settings/PageSettings'
import { LlmSection } from '../components/settings/LlmSection'
import { DeepSeekSection } from '../components/settings/DeepSeekSection'
import { RuntimeSection } from '../components/settings/RuntimeSection'
import { TokenSection } from '../components/settings/TokenSection'
import { pickPaths } from '../components/settings/shared'
import type { Dict, SettingValue } from '../components/settings/shared'

// ---------------------------------------------------------------- 页面

export default function Settings() {
  // 订阅语言切换：让 t() 的文案随中/EN 切换重渲染
  useLang()
  const panelQ = useQuery<SettingsPanelResp>(
    () => api.get<SettingsPanelResp>('/api/settings/panel'),
    [],
  )
  const [tab, setTab] = useState('')
  const [draft, setDraft] = useState<Record<string, SettingValue>>({})
  const [confirmPatch, setConfirmPatch] = useState<Dict | null>(null)
  const [resetCat, setResetCat] = useState<string | null>(null)
  const [save, setSave] = useState<{ busy: boolean; err: ApiError | null; rej: string[] }>({
    busy: false,
    err: null,
    rej: [],
  })
  const [verifyErr, setVerifyErr] = useState<ApiError | null>(null)
  const [verified, setVerified] = useState<{ revision: number | null; picked: [string, string][] } | null>(
    null,
  )
  const reset = useReset()

  const categories = panelQ.data?.categories ?? []
  const serverValues = useMemo(() => {
    const m: Record<string, SettingValue> = {}
    for (const c of categories) for (const f of c.fields ?? []) m[f.path] = f.value
    return m
  }, [categories])

  // 面板刷新后, 把已经与服务端一致的草稿丢掉 —— 保存失败时不至于一直挂着脏值。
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

  const activeTab = tab || categories[0]?.key || ''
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
        // HTTP 200 + 部分拒绝: 必须回读, 且不能当成功。
        setSave({ busy: false, err: null, rej: r.rejections })
        panelQ.reload()
        return
      }
      panelQ.reload()
      // 再回 GET /api/settings 复核服务端真值 —— 避免"200 却没生效"被当成成功。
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

  const booleans: Record<string, boolean | undefined> = {}
  for (const d of HIGH_RISK) booleans[d.path] = serverValues[d.path] as boolean | undefined

  return (
    <Page
      title={t('set.title')}
      actions={
        <div className="hstack">
          <Badge tone="neutral">revision {panelQ.data?.revision ?? '—'}</Badge>
          <Badge tone="neutral">{t('set.categories', { n: categories.length })}</Badge>
          {changedPaths.length > 0 && (
            <Badge tone="warn">{t('set.pending', { n: changedPaths.length })}</Badge>
          )}
        </div>
      }
    >
      <Stack>
      {/* ---------------- R2: 设置域门户概览 (每域 -> 功能页 / 本页分类) ---------------- */}
      <DomainPortal categories={categories} onPick={(k) => setTab(k)} />

      {/* ---------------- 控制台鉴权 (阶段1-③) ---------------- */}
      {/* 不依赖 panelQ 数据: 即使后端 401 (Token 未配置), 用户也能在本页粘贴 Token。 */}
      <TokenSection />

      {/* ---------------- 高危安全开关 ---------------- */}
      {panelQ.error ? (
        <ErrorBox error={panelQ.error} onRetry={panelQ.reload} />
      ) : panelQ.loading && !panelQ.data ? (
        <Card title={t('set.security.loading_title')}>
          <div className="state muted">{t('set.loading')}</div>
        </Card>
      ) : (
        <SecuritySwitches
          loading={panelQ.loading}
          error={null}
          onRetry={panelQ.reload}
          values={booleans}
          allowOrderSwitch={booleans['security.allow_order']}
          // danger_flags.allow_order 其实是 order_allowed() = allow_write && allow_order
          orderReady={flags.allow_order as boolean | undefined}
          onApplied={() => {
            setVerified(null)
            panelQ.reload()
          }}
        />
      )}

      {/* ---------------- 保存反馈 ---------------- */}
      {save.err && (
        <ErrorBox error={save.err} onRetry={() => setSave((s) => ({ ...s, err: null }))} />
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
        <div className="hstack">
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

      {/* ---------------- 分类面板 ---------------- */}
      {categories.length > 0 && (
        <div
          style={{
            position: 'sticky',
            top: 0,
            background: 'var(--bg)',
            zIndex: 2,
            paddingBottom: 4,
          }}
        >
          <Tabs
            tabs={categories.map((c) => ({
              key: c.key,
              // 英文模式下优先用后端给的 label_en
              label:
                (getLang() === 'en' ? c.label_en : c.label) || c.key || '',
              count: (c.fields ?? []).filter((f) => f.path in draft).length || undefined,
            }))}
            active={activeTab}
            onChange={setTab}
          />
        </div>
      )}

      {panelQ.error ? null : !panelQ.data ? (
        <Card title={t('set.title')}>
          <div className="state muted">{t('set.loading')}</div>
        </Card>
      ) : (
        (() => {
          const cat = categories.find((c) => c.key === activeTab)
          if (!cat) return <div className="muted">{t('set.no_categories')}</div>
          return (
            <CategoryCard
              cat={cat}
              draft={draft}
              setDraft={setDraft}
              onReset={() => setResetCat(cat.key)}
              resetting={reset.busy}
            />
          )
        })()
      )}

      {/* ---------------- 粘底保存条 ---------------- */}
      {changedPaths.length > 0 && (
        <div
          className="hstack"
          style={{
            position: 'sticky',
            bottom: 0,
            padding: '8px 10px',
            border: '1px solid var(--warn)',
            borderRadius: 'var(--radius)',
          }}
        >
          <strong>{t('set.pending', { n: changedPaths.length })}</strong>
          <span className="muted hint">
            {changedPaths.slice(0, 6).join(' · ')}
            {changedPaths.length > 6 ? ' …' : ''}
          </span>
          {risky.length > 0 && (
            <Badge tone="bad">{t('set.risky_badge', { n: risky.length })}</Badge>
          )}
          <div style={{ flex: 1 }} />
          <Button kind="ghost" size="sm" onClick={() => setDraft({})} disabled={save.busy}>
            {t('set.btn.discard')}
          </Button>
          <Button kind="primary" busy={save.busy} onClick={commit}>
            {t('set.btn.save')}
          </Button>
        </div>
      )}

      {/* ---------------- LLM / 运行时 ---------------- */}
      <LlmSection />
      <DeepSeekSection />
      <RuntimeSection />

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
        throw new ApiError(200, r.error ?? t('set.reset_failed'), [r.error ?? t('set.unknown_error')])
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

/**
 * R2 门户概览: 每个设置域一张小卡。
 * - 有归属页面的域 (DOMAIN_ROUTES): 「前往页面」直达该功能页 (页内 PageSettings 弹层)。
 * - 每个域同时保留「本页编辑」: 切到下方对应分类 tab, 兼容旧的全量编辑习惯。
 * - security.* 的开关就在本页 (SecuritySwitches), 没有外跳按钮, 只标「本页项」。
 * - live.* 若未来后端新增该分类也不在 DOMAIN_ROUTES 里, 只提供本页编辑, 不会有虚假跳转。
 */
function DomainPortal(props: {
  categories: SettingsPanelCategory[]
  onPick: (key: string) => void
}) {
  useLang()
  if (!props.categories.length) return null
  return (
    <Card title={t('setp.portalTitle')} subtitle={t('setp.portalDesc')}>
      <Grid min={240}>
        {props.categories.map((c) => {
          const en = getLang() === 'en'
          const name = (en ? (c.label_en ?? c.label) : c.label) || c.key
          const desc = en ? (c.desc_en ?? c.desc) : c.desc
          const count = (c.fields ?? []).length
          const route = DOMAIN_ROUTES[c.key]
          const hasRoute = !!route && route !== '/settings'
          return (
            <div
              key={c.key}
              style={{
                border: '1px solid var(--line)',
                borderRadius: 'var(--radius)',
                padding: 10,
              }}
            >
              <div className="hstack" style={{ marginBottom: 4 }}>
                <strong>{name}</strong>
                <Badge tone="neutral">{t('setp.fieldsCount', { n: count })}</Badge>
              </div>
              {desc && (
                <div className="muted hint" style={{ marginBottom: 4 }}>
                  {desc}
                </div>
              )}
              <Mono>{c.key}.*</Mono>
              <div className="hstack" style={{ marginTop: 8 }}>
                {hasRoute && (
                  <Link className="btn btn-sm" to={route as string}>
                    {t('setp.gotoPage')}
                  </Link>
                )}
                <Button size="sm" kind={hasRoute ? 'ghost' : 'default'} onClick={() => props.onPick(c.key)}>
                  {t('setp.editHere')}
                </Button>
              </div>
            </div>
          )
        })}
      </Grid>
    </Card>
  )
}
