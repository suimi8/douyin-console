import { useCallback, useEffect, useState } from 'react'
import { api, assertOk } from '../api'
import { useLang } from '../i18n'
import { tEc } from '../i18n/ecommerceSuite'
import { HelpTipPopover } from './HelpTip'
import { Badge, Button, Card, Input, Select, Textarea } from './ui'
import { toast } from './Toast'

interface DoudianProduct {
  id: number
  sku_code: string
  product_id: string
  title: string
  price_yuan: number
  stock: number
  status: 'on_sale' | 'out_of_stock' | 'off_shelf'
  fallback_product_id: string
  shop_name: string
  cart_url: string
}

interface MatchResult {
  matched: boolean
  used_fallback: boolean
  reason: string
  primary: DoudianProduct | null
  effective: DoudianProduct | null
}

interface QuotaResult {
  account_id: string
  followers: number
  follower_tier: string
  tier_label: string
  daily_limit: number
  used_today: number
  remaining: number
  allowed: boolean
  consumed: boolean
  quota_date: string
}

interface QcAccount {
  id: number
  adv_id: string
  name: string
  group_name: string
  status: string
  daily_budget_yuan: number
  note: string
}

interface QcPlan {
  id: number
  adv_id: string
  plan_name: string
  sku_code: string
  plan_group: string
  spend_yuan: number
  gmv_yuan: number
  roi: number
  orders: number
  stat_date: string
  status: string
}

interface CoverageReport {
  total_products: number
  total_on_sale_skus: number
  covered_count: number
  uncovered_count: number
  coverage_rate: number
  uncovered_skus: DoudianProduct[]
  total_plans: number
  total_spend_yuan: number
  total_gmv_yuan: number
  overall_roi: number
  total_orders: number
  groups: Array<{
    plan_group: string
    plan_count: number
    spend_yuan: number
    gmv_yuan: number
    orders: number
    roi: number
  }>
}

interface DiffResult {
  added: Array<{ plan_name: string; sku_code: string; spend_yuan: number; gmv_yuan: number; roi: number }>
  removed: Array<{ plan_name: string; sku_code: string; spend_yuan: number; gmv_yuan: number; roi: number }>
  changed: Array<{
    plan_name: string
    sku_code: string
    spend_a: number
    spend_b: number
    spend_delta: number
    gmv_delta: number
    roi_a: number
    roi_b: number
    roi_delta: number
  }>
  unchanged_count: number
  summary: {
    rows_a: number
    rows_b: number
    spend_delta: number
    gmv_delta: number
    roi_a: number
    roi_b: number
    roi_delta: number
  }
}

function TitleWithHelp(props: {
  lang: string
  titleKey: string
  prefix: string
  size?: 'sm' | 'md'
}) {
  const { lang, titleKey, prefix, size = 'sm' } = props
  const title = tEc(lang, titleKey)
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
      <span>{title}</span>
      <HelpTipPopover
        size={size}
        title={title}
        items={[
          tEc(lang, `${prefix}.helpWhat`),
          tEc(lang, `${prefix}.helpHow`),
          tEc(lang, `${prefix}.helpPrereq`),
          tEc(lang, `${prefix}.helpCaveat`),
        ]}
      />
    </span>
  )
}

export default function DouyinEcommerceSuiteTab() {
  const [lang] = useLang()
  const [activeTab, setActiveTab] = useState<'doudian' | 'qianchuan'>('doudian')
  const [busy, setBusy] = useState(false)

  // Doudian state
  const [products, setProducts] = useState<DoudianProduct[]>([])
  const [prodFilterStatus, setProdFilterStatus] = useState('')
  const [prodSearch, setProdSearch] = useState('')
  const [prodForm, setProdForm] = useState({
    sku_code: '',
    product_id: '',
    title: '',
    price_yuan: '',
    stock: '100',
    status: 'on_sale',
    fallback_product_id: '',
    shop_name: '',
    cart_url: '',
  })
  const [prodCsv, setProdCsv] = useState('')
  const [matchSku, setMatchSku] = useState('')
  const [matchRes, setMatchRes] = useState<MatchResult | null>(null)
  const [quotaAcc, setQuotaAcc] = useState('douyin_main')
  const [quotaFollowers, setQuotaFollowers] = useState('12000')
  const [quotaRes, setQuotaRes] = useState<QuotaResult | null>(null)

  // Qianchuan state
  const [qcAccounts, setQcAccounts] = useState<QcAccount[]>([])
  const [qcPlans, setQcPlans] = useState<QcPlan[]>([])
  const [coverage, setCoverage] = useState<CoverageReport | null>(null)
  const [accForm, setAccForm] = useState({
    adv_id: '',
    name: '',
    group_name: '',
    daily_budget_yuan: '1000',
    note: '',
  })
  const [planForm, setPlanForm] = useState({
    adv_id: '',
    plan_name: '',
    sku_code: '',
    plan_group: '',
    spend_yuan: '',
    gmv_yuan: '',
    orders: '',
    stat_date: '',
  })
  const [planCsv, setPlanCsv] = useState('')
  const [diffCsvA, setDiffCsvA] = useState('')
  const [diffCsvB, setDiffCsvB] = useState('')
  const [diffRes, setDiffRes] = useState<DiffResult | null>(null)

  const loadProducts = useCallback(async () => {
    try {
      const res = assertOk(
        await api.get<{ ok: boolean; items: DoudianProduct[] }>('/api/ecommerce_suite/products', {
          status: prodFilterStatus || undefined,
          q: prodSearch.trim() || undefined,
        }),
      )
      setProducts(res.items || [])
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    }
  }, [prodFilterStatus, prodSearch])

  const loadQianchuan = useCallback(async () => {
    try {
      const [aRes, pRes, cRes] = await Promise.all([
        api.get<{ ok: boolean; items: QcAccount[] }>('/api/ecommerce_suite/qianchuan/accounts'),
        api.get<{ ok: boolean; items: QcPlan[] }>('/api/ecommerce_suite/qianchuan/plans'),
        api.get<{ ok: boolean } & CoverageReport>('/api/ecommerce_suite/qianchuan/coverage'),
      ])
      setQcAccounts(assertOk(aRes).items || [])
      setQcPlans(assertOk(pRes).items || [])
      setCoverage(assertOk(cRes))
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    }
  }, [])

  useEffect(() => {
    void loadProducts()
    void loadQianchuan()
  }, [loadProducts, loadQianchuan])

  const handleSaveProduct = async () => {
    setBusy(true)
    try {
      assertOk(await api.post('/api/ecommerce_suite/products', prodForm))
      toast.success('OK')
      setProdForm((f) => ({ ...f, sku_code: '', product_id: '', title: '', fallback_product_id: '' }))
      await Promise.all([loadProducts(), loadQianchuan()])
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const handleImportProductsCsv = async () => {
    setBusy(true)
    try {
      const res = assertOk(
        await api.post<{ ok: boolean; imported: number; skipped: number }>(
          '/api/ecommerce_suite/products/import_csv',
          { csv_text: prodCsv },
        ),
      )
      toast.success(`CSV: +${res.imported} / skip ${res.skipped}`)
      await Promise.all([loadProducts(), loadQianchuan()])
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const handleDeleteProduct = async (id: number) => {
    try {
      assertOk(await api.delete(`/api/ecommerce_suite/products/${id}`))
      await Promise.all([loadProducts(), loadQianchuan()])
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    }
  }

  const handleMatchSku = async () => {
    setBusy(true)
    try {
      const res = assertOk(
        await api.post<{ ok: boolean } & MatchResult>('/api/ecommerce_suite/products/match', {
          sku_code: matchSku,
        }),
      )
      setMatchRes(res)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const handleCheckQuota = async (consume: boolean) => {
    setBusy(true)
    try {
      const res = assertOk(
        await api.post<{ ok: boolean } & QuotaResult>('/api/ecommerce_suite/cart_quota', {
          account_id: quotaAcc,
          followers: Number(quotaFollowers) || 0,
          consume,
        }),
      )
      setQuotaRes(res)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const handleSaveQcAccount = async () => {
    setBusy(true)
    try {
      assertOk(await api.post('/api/ecommerce_suite/qianchuan/accounts', accForm))
      setAccForm((f) => ({ ...f, adv_id: '', name: '', note: '' }))
      await loadQianchuan()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const handleDeleteQcAccount = async (id: number) => {
    try {
      assertOk(await api.delete(`/api/ecommerce_suite/qianchuan/accounts/${id}`))
      await loadQianchuan()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    }
  }

  const handleSaveQcPlan = async () => {
    setBusy(true)
    try {
      assertOk(await api.post('/api/ecommerce_suite/qianchuan/plans', planForm))
      setPlanForm((f) => ({ ...f, plan_name: '', sku_code: '', spend_yuan: '', gmv_yuan: '', orders: '' }))
      await loadQianchuan()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const handleImportPlansCsv = async () => {
    setBusy(true)
    try {
      const res = assertOk(
        await api.post<{ ok: boolean; imported: number; skipped: number }>(
          '/api/ecommerce_suite/qianchuan/plans/import_csv',
          { csv_text: planCsv },
        ),
      )
      toast.success(`CSV: +${res.imported} / skip ${res.skipped}`)
      await loadQianchuan()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const handleDeleteQcPlan = async (id: number) => {
    try {
      assertOk(await api.delete(`/api/ecommerce_suite/qianchuan/plans/${id}`))
      await loadQianchuan()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    }
  }

  const handleDiffSheets = async () => {
    setBusy(true)
    try {
      const res = assertOk(
        await api.post<{ ok: boolean } & DiffResult>('/api/ecommerce_suite/qianchuan/diff', {
          csv_a: diffCsvA,
          csv_b: diffCsvB,
        }),
      )
      setDiffRes(res)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
        <h2 style={{ margin: 0, fontSize: 18 }}>
          <TitleWithHelp lang={lang} titleKey="ec.page.title" prefix="ec.page" size="md" />
        </h2>
        <div style={{ display: 'flex', gap: 8 }}>
          <Button kind={activeTab === 'doudian' ? 'primary' : 'default'} onClick={() => setActiveTab('doudian')}>
            {tEc(lang, 'ec.tab.doudian')}
          </Button>
          <Button kind={activeTab === 'qianchuan' ? 'primary' : 'default'} onClick={() => setActiveTab('qianchuan')}>
            {tEc(lang, 'ec.tab.qianchuan')}
          </Button>
          <Button onClick={() => { void loadProducts(); void loadQianchuan() }}>
            {tEc(lang, 'ec.common.refresh')}
          </Button>
        </div>
      </div>

      {/* Tab 1: 抖店商品库与挂车规则 (display: none 保活) */}
      <div style={{ display: activeTab === 'doudian' ? 'flex' : 'none', flexDirection: 'column', gap: 16 }}>
        <Card title={<TitleWithHelp lang={lang} titleKey="ec.dd.form.title" prefix="ec.dd.form" />}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(170px, 1fr))', gap: 8 }}>
            <Input placeholder={tEc(lang, 'ec.dd.skuCode')} value={prodForm.sku_code} onChange={(v) => setProdForm({ ...prodForm, sku_code: v })} />
            <Input placeholder={tEc(lang, 'ec.dd.productId')} value={prodForm.product_id} onChange={(v) => setProdForm({ ...prodForm, product_id: v })} />
            <Input placeholder={tEc(lang, 'ec.dd.title')} value={prodForm.title} onChange={(v) => setProdForm({ ...prodForm, title: v })} />
            <Input placeholder={tEc(lang, 'ec.dd.price')} value={prodForm.price_yuan} onChange={(v) => setProdForm({ ...prodForm, price_yuan: v })} />
            <Input placeholder={tEc(lang, 'ec.dd.stock')} value={prodForm.stock} onChange={(v) => setProdForm({ ...prodForm, stock: v })} />
            <Select
              value={prodForm.status}
              onChange={(v) => setProdForm({ ...prodForm, status: v })}
              options={[
                { value: 'on_sale', label: tEc(lang, 'ec.dd.status.on_sale') },
                { value: 'out_of_stock', label: tEc(lang, 'ec.dd.status.out_of_stock') },
                { value: 'off_shelf', label: tEc(lang, 'ec.dd.status.off_shelf') },
              ]}
            />
            <Input placeholder={tEc(lang, 'ec.dd.fallbackId')} value={prodForm.fallback_product_id} onChange={(v) => setProdForm({ ...prodForm, fallback_product_id: v })} />
            <Input placeholder={tEc(lang, 'ec.dd.shopName')} value={prodForm.shop_name} onChange={(v) => setProdForm({ ...prodForm, shop_name: v })} />
            <Button kind="primary" disabled={busy} onClick={handleSaveProduct}>{tEc(lang, 'ec.common.save')}</Button>
          </div>
          <div style={{ marginTop: 12, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <Textarea rows={3} placeholder={tEc(lang, 'ec.dd.csvPlaceholder')} value={prodCsv} onChange={setProdCsv} />
            <div>
              <Button disabled={busy || !prodCsv.trim()} onClick={handleImportProductsCsv}>{tEc(lang, 'ec.common.importCsv')}</Button>
            </div>
          </div>
        </Card>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 16 }}>
          <Card title={<TitleWithHelp lang={lang} titleKey="ec.dd.match.title" prefix="ec.dd.match" />}>
            <div style={{ display: 'flex', gap: 8 }}>
              <Input placeholder={tEc(lang, 'ec.dd.skuCode')} value={matchSku} onChange={setMatchSku} />
              <Button kind="primary" disabled={busy || !matchSku.trim()} onClick={handleMatchSku}>{tEc(lang, 'ec.dd.match.btn')}</Button>
            </div>
            {matchRes && (
              <div style={{ marginTop: 10, fontSize: 13 }}>
                <Badge tone={matchRes.matched ? (matchRes.used_fallback ? 'warn' : 'ok') : 'bad'}>
                  {matchRes.matched
                    ? (matchRes.used_fallback ? tEc(lang, 'ec.dd.match.hitFallback') : tEc(lang, 'ec.dd.match.hitPrimary'))
                    : tEc(lang, 'ec.dd.match.miss')}
                </Badge>
                {matchRes.effective && (
                  <div style={{ marginTop: 6 }}>
                    {matchRes.effective.sku_code} / {matchRes.effective.title} (¥{matchRes.effective.price_yuan}, stock {matchRes.effective.stock})
                  </div>
                )}
              </div>
            )}
          </Card>

          <Card title={<TitleWithHelp lang={lang} titleKey="ec.dd.quota.title" prefix="ec.dd.quota" />}>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <Input placeholder={tEc(lang, 'ec.dd.quota.accountId')} value={quotaAcc} onChange={setQuotaAcc} />
              <Input placeholder={tEc(lang, 'ec.dd.quota.followers')} value={quotaFollowers} onChange={setQuotaFollowers} />
              <Button disabled={busy} onClick={() => handleCheckQuota(false)}>{tEc(lang, 'ec.dd.quota.checkBtn')}</Button>
              <Button kind="primary" disabled={busy} onClick={() => handleCheckQuota(true)}>{tEc(lang, 'ec.dd.quota.consumeBtn')}</Button>
            </div>
            {quotaRes && (
              <div style={{ marginTop: 10, fontSize: 13 }}>
                <Badge tone={quotaRes.allowed ? 'ok' : 'bad'}>{quotaRes.tier_label}</Badge>{' '}
                <span>{quotaRes.used_today} / {quotaRes.daily_limit} (rem: {quotaRes.remaining}, {quotaRes.quota_date})</span>
              </div>
            )}
          </Card>
        </div>

        <Card title={<TitleWithHelp lang={lang} titleKey="ec.dd.table.title" prefix="ec.dd.table" />}>
          <div style={{ display: 'flex', gap: 8, marginBottom: 10, flexWrap: 'wrap' }}>
            <Input placeholder={tEc(lang, 'ec.dd.table.searchPh')} value={prodSearch} onChange={setProdSearch} />
            <Select
              value={prodFilterStatus}
              onChange={setProdFilterStatus}
              options={[
                { value: '', label: tEc(lang, 'ec.dd.table.allStatus') },
                { value: 'on_sale', label: tEc(lang, 'ec.dd.status.on_sale') },
                { value: 'out_of_stock', label: tEc(lang, 'ec.dd.status.out_of_stock') },
                { value: 'off_shelf', label: tEc(lang, 'ec.dd.status.off_shelf') },
              ]}
            />
          </div>
          {products.length === 0 ? (
            <div style={{ fontSize: 13, opacity: 0.7 }}>{tEc(lang, 'ec.common.empty')}</div>
          ) : (
            <div style={{ overflowX: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
                <thead>
                  <tr>
                    <th style={{ textAlign: 'left', padding: 6 }}>SKU</th>
                    <th style={{ textAlign: 'left', padding: 6 }}>{tEc(lang, 'ec.dd.title')}</th>
                    <th style={{ textAlign: 'right', padding: 6 }}>{tEc(lang, 'ec.dd.price')}</th>
                    <th style={{ textAlign: 'right', padding: 6 }}>{tEc(lang, 'ec.dd.stock')}</th>
                    <th style={{ textAlign: 'left', padding: 6 }}>{tEc(lang, 'ec.dd.status')}</th>
                    <th style={{ textAlign: 'left', padding: 6 }}>{tEc(lang, 'ec.dd.fallbackId')}</th>
                    <th style={{ textAlign: 'right', padding: 6 }} />
                  </tr>
                </thead>
                <tbody>
                  {products.map((p) => (
                    <tr key={p.id} style={{ borderTop: '1px solid var(--border, #e5e7eb)' }}>
                      <td style={{ padding: 6 }}>{p.sku_code}</td>
                      <td style={{ padding: 6 }}>{p.title || p.product_id}</td>
                      <td style={{ padding: 6, textAlign: 'right' }}>¥{p.price_yuan}</td>
                      <td style={{ padding: 6, textAlign: 'right' }}>{p.stock}</td>
                      <td style={{ padding: 6 }}>
                        <Badge tone={p.status === 'on_sale' ? 'ok' : p.status === 'out_of_stock' ? 'warn' : 'bad'}>
                          {tEc(lang, `ec.dd.status.${p.status}`)}
                        </Badge>
                      </td>
                      <td style={{ padding: 6 }}>{p.fallback_product_id || '-'}</td>
                      <td style={{ padding: 6, textAlign: 'right' }}>
                        <Button size="sm" onClick={() => handleDeleteProduct(p.id)}>{tEc(lang, 'ec.common.delete')}</Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>

      {/* Tab 2: 巨量千川投流与 ROI 复盘 (display: none 保活) */}
      <div style={{ display: activeTab === 'qianchuan' ? 'flex' : 'none', flexDirection: 'column', gap: 16 }}>
        <Card title={<TitleWithHelp lang={lang} titleKey="ec.qc.acc.title" prefix="ec.qc.acc" />}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(170px, 1fr))', gap: 8 }}>
            <Input placeholder={tEc(lang, 'ec.qc.advId')} value={accForm.adv_id} onChange={(v) => setAccForm({ ...accForm, adv_id: v })} />
            <Input placeholder={tEc(lang, 'ec.qc.accName')} value={accForm.name} onChange={(v) => setAccForm({ ...accForm, name: v })} />
            <Input placeholder={tEc(lang, 'ec.qc.groupName')} value={accForm.group_name} onChange={(v) => setAccForm({ ...accForm, group_name: v })} />
            <Input placeholder={tEc(lang, 'ec.qc.budget')} value={accForm.daily_budget_yuan} onChange={(v) => setAccForm({ ...accForm, daily_budget_yuan: v })} />
            <Input placeholder={tEc(lang, 'ec.qc.note')} value={accForm.note} onChange={(v) => setAccForm({ ...accForm, note: v })} />
            <Button kind="primary" disabled={busy} onClick={handleSaveQcAccount}>{tEc(lang, 'ec.common.save')}</Button>
          </div>
          {qcAccounts.length > 0 && (
            <div style={{ marginTop: 10, display: 'flex', flexWrap: 'wrap', gap: 8 }}>
              {qcAccounts.map((a) => (
                <div key={a.id} style={{ padding: '6px 10px', border: '1px solid var(--border, #e5e7eb)', borderRadius: 6, fontSize: 12, display: 'flex', alignItems: 'center', gap: 8 }}>
                  <strong>{a.name}</strong> ({a.adv_id}) · {a.group_name} · ¥{a.daily_budget_yuan}
                  <Button size="sm" onClick={() => handleDeleteQcAccount(a.id)}>{tEc(lang, 'ec.common.delete')}</Button>
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card title={<TitleWithHelp lang={lang} titleKey="ec.qc.plan.title" prefix="ec.qc.plan" />}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: 8 }}>
            <Input placeholder={tEc(lang, 'ec.qc.advId')} value={planForm.adv_id} onChange={(v) => setPlanForm({ ...planForm, adv_id: v })} />
            <Input placeholder={tEc(lang, 'ec.qc.planName')} value={planForm.plan_name} onChange={(v) => setPlanForm({ ...planForm, plan_name: v })} />
            <Input placeholder={tEc(lang, 'ec.dd.skuCode')} value={planForm.sku_code} onChange={(v) => setPlanForm({ ...planForm, sku_code: v })} />
            <Input placeholder={tEc(lang, 'ec.qc.planGroup')} value={planForm.plan_group} onChange={(v) => setPlanForm({ ...planForm, plan_group: v })} />
            <Input placeholder={tEc(lang, 'ec.qc.spend')} value={planForm.spend_yuan} onChange={(v) => setPlanForm({ ...planForm, spend_yuan: v })} />
            <Input placeholder={tEc(lang, 'ec.qc.gmv')} value={planForm.gmv_yuan} onChange={(v) => setPlanForm({ ...planForm, gmv_yuan: v })} />
            <Input placeholder={tEc(lang, 'ec.qc.orders')} value={planForm.orders} onChange={(v) => setPlanForm({ ...planForm, orders: v })} />
            <Input placeholder={tEc(lang, 'ec.qc.statDate')} value={planForm.stat_date} onChange={(v) => setPlanForm({ ...planForm, stat_date: v })} />
            <Button kind="primary" disabled={busy} onClick={handleSaveQcPlan}>{tEc(lang, 'ec.common.save')}</Button>
          </div>
          <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <Textarea rows={3} placeholder={tEc(lang, 'ec.qc.csvPlaceholder')} value={planCsv} onChange={setPlanCsv} />
            <div>
              <Button disabled={busy || !planCsv.trim()} onClick={handleImportPlansCsv}>{tEc(lang, 'ec.common.importCsv')}</Button>
            </div>
          </div>
          {qcPlans.length > 0 && (
            <div style={{ marginTop: 10, overflowX: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
                <thead>
                  <tr>
                    <th style={{ textAlign: 'left', padding: 6 }}>{tEc(lang, 'ec.qc.planName')}</th>
                    <th style={{ textAlign: 'left', padding: 6 }}>SKU</th>
                    <th style={{ textAlign: 'left', padding: 6 }}>{tEc(lang, 'ec.qc.planGroup')}</th>
                    <th style={{ textAlign: 'right', padding: 6 }}>{tEc(lang, 'ec.qc.spend')}</th>
                    <th style={{ textAlign: 'right', padding: 6 }}>{tEc(lang, 'ec.qc.gmv')}</th>
                    <th style={{ textAlign: 'right', padding: 6 }}>ROI</th>
                    <th style={{ textAlign: 'right', padding: 6 }} />
                  </tr>
                </thead>
                <tbody>
                  {qcPlans.map((pl) => (
                    <tr key={pl.id} style={{ borderTop: '1px solid var(--border, #e5e7eb)' }}>
                      <td style={{ padding: 6 }}>{pl.plan_name}</td>
                      <td style={{ padding: 6 }}>{pl.sku_code || '-'}</td>
                      <td style={{ padding: 6 }}>{pl.plan_group}</td>
                      <td style={{ padding: 6, textAlign: 'right' }}>¥{pl.spend_yuan}</td>
                      <td style={{ padding: 6, textAlign: 'right' }}>¥{pl.gmv_yuan}</td>
                      <td style={{ padding: 6, textAlign: 'right' }}>{pl.roi}</td>
                      <td style={{ padding: 6, textAlign: 'right' }}>
                        <Button size="sm" onClick={() => handleDeleteQcPlan(pl.id)}>{tEc(lang, 'ec.common.delete')}</Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>

        <Card
          title={<TitleWithHelp lang={lang} titleKey="ec.qc.cov.title" prefix="ec.qc.cov" />}
          actions={<Button size="sm" onClick={loadQianchuan}>{tEc(lang, 'ec.qc.cov.refresh')}</Button>}
        >
          {coverage && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, fontSize: 13 }}>
              <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                <Badge tone="ok">{tEc(lang, 'ec.qc.cov.rate')}: {coverage.coverage_rate}% ({coverage.covered_count}/{coverage.total_on_sale_skus})</Badge>
                <Badge tone="info">{tEc(lang, 'ec.qc.spend')}: ¥{coverage.total_spend_yuan}</Badge>
                <Badge tone="info">{tEc(lang, 'ec.qc.gmv')}: ¥{coverage.total_gmv_yuan}</Badge>
                <Badge tone={coverage.overall_roi >= 2 ? 'ok' : 'warn'}>ROI: {coverage.overall_roi}</Badge>
              </div>
              {coverage.uncovered_skus.length > 0 && (
                <div>
                  <strong>{tEc(lang, 'ec.qc.cov.gapTitle')} ({coverage.uncovered_skus.length}): </strong>
                  {coverage.uncovered_skus.map((u) => `${u.sku_code}(${u.title || u.product_id})`).join(', ')}
                </div>
              )}
              {coverage.groups.length > 0 && (
                <div>
                  <strong>{tEc(lang, 'ec.qc.cov.groupTitle')}:</strong>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 6 }}>
                    {coverage.groups.map((g) => (
                      <Badge key={g.plan_group} tone="info">
                        {g.plan_group}: ¥{g.spend_yuan} → ¥{g.gmv_yuan} (ROI {g.roi})
                      </Badge>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </Card>

        <Card title={<TitleWithHelp lang={lang} titleKey="ec.qc.diff.title" prefix="ec.qc.diff" />}>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 10 }}>
            <div>
              <div style={{ fontSize: 12, marginBottom: 4 }}>{tEc(lang, 'ec.qc.diff.sheetA')}</div>
              <Textarea rows={4} placeholder={tEc(lang, 'ec.qc.csvPlaceholder')} value={diffCsvA} onChange={setDiffCsvA} />
            </div>
            <div>
              <div style={{ fontSize: 12, marginBottom: 4 }}>{tEc(lang, 'ec.qc.diff.sheetB')}</div>
              <Textarea rows={4} placeholder={tEc(lang, 'ec.qc.csvPlaceholder')} value={diffCsvB} onChange={setDiffCsvB} />
            </div>
          </div>
          <div style={{ marginTop: 8 }}>
            <Button kind="primary" disabled={busy || (!diffCsvA.trim() && !diffCsvB.trim())} onClick={handleDiffSheets}>
              {tEc(lang, 'ec.qc.diff.runBtn')}
            </Button>
          </div>
          {diffRes && (
            <div style={{ marginTop: 12, fontSize: 13, display: 'flex', flexDirection: 'column', gap: 8 }}>
              <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                <Badge tone="ok">{tEc(lang, 'ec.qc.diff.added')}: {diffRes.added.length}</Badge>
                <Badge tone="bad">{tEc(lang, 'ec.qc.diff.removed')}: {diffRes.removed.length}</Badge>
                <Badge tone="warn">{tEc(lang, 'ec.qc.diff.changed')}: {diffRes.changed.length}</Badge>
                <Badge tone="info">ΔSpend: ¥{diffRes.summary.spend_delta}</Badge>
                <Badge tone="info">ΔGMV: ¥{diffRes.summary.gmv_delta}</Badge>
                <Badge tone={diffRes.summary.roi_delta >= 0 ? 'ok' : 'bad'}>ΔROI: {diffRes.summary.roi_delta}</Badge>
              </div>
              {diffRes.changed.length > 0 && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                  {diffRes.changed.map((c, idx) => (
                    <div key={`${c.plan_name}-${idx}`}>
                      <strong>{c.plan_name}</strong> ({c.sku_code || '-'}): Spend ¥{c.spend_a}→¥{c.spend_b} ({c.spend_delta >= 0 ? '+' : ''}{c.spend_delta}), ROI {c.roi_a}→{c.roi_b} ({c.roi_delta >= 0 ? '+' : ''}{c.roi_delta})
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </Card>
      </div>
    </div>
  )
}
